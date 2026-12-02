#!/usr/bin/env python3
"""camlanes: focus-safe recovery for the two DroidCam phone lanes that feed camhub.

    camlanes.py status [s22|s25 ...]            read-only JSON per lane
    camlanes.py recover [s22|s25 ...] [--dry-run]

Each lane owns: one phone (verified by ro.serialno), one FocusSafe virtual display named
LABEL (never display 0), the DroidCam activity on that display, and one adb forward
127.0.0.1:PORT -> phone tcp:4747 (the port camhub reads). Recovery repairs only what is
missing, in order, and stops (fails closed) the moment anything can't be verified:

  1. transport  phone present with the expected serial. S25 is wireless: if it is not attached,
                rediscover its current port from macOS DNS-SD (_adb-tls-connect._tcp, `adb mdns`
                is often empty) and `adb connect` it; never a pinned port.
  2. safety     phone Awake, owner focus on display 0 (mTopFocusedDisplayId=0). Never wakes or
                drives display 0.
  3. display    the lane's own display LABEL exists, id != 0, state ON, OWN_FOCUS +
                STEAL_TOP_FOCUS_DISABLED flags. If missing, start a detached holder
                (FocusSafeDisplay over `adb shell`, stdin on a FIFO) and verify the new display.
  4. app        DroidCam listening on phone :4747; else `am start --display N -n COMPONENT`,
                then re-check owner focus stayed 0 and display 0's top activity is unchanged.
  5. forward    only this lane's own PORT; a stale forward on that port (old wireless address)
                is removed by port, nothing else is touched (no --remove-all).
  6. readback   camhub /status shows the lane streaming.

Holder lifetime: the virtual display lives exactly as long as its `adb shell` session. It is lost
on Studio reboot, adb server restart, USB unplug / wireless-debugging drop, or phone reboot; the
next `recover` recreates it. Nothing here installs a timer or restarts a service.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ADB = os.environ.get("ADB", "/Users/kvn/.local/bin/adb")
STATE = Path(os.environ.get("CAMLANES_STATE", Path.home() / ".local/state/jarvis-wm/camlanes"))
CAMHUB = "http://127.0.0.1:18790/status"
JARS = "/data/local/tmp/fsd-scrcpy.jar:/data/local/tmp/focus-safe-2.jar"
DROIDCAM_PORT = 4747
LANES: dict[str, dict] = {
    "s22": dict(serial="RFCTA1RZAQY", port=14757, wireless=False,
                component="com.dev47apps.obsdroidcam/.MainActivity", label="droidcam-s22-jarvis"),
    "s25": dict(serial="R5CY93G2WNH", port=14748, wireless=True,
                component="com.dev47apps.droidcam/.DroidCam", label="droidcam-s25-jarvis"),
}
# Flag names dumpsys prints for a FocusSafe display (created with 0x1ddc9).
REQUIRED_FLAGS = ("FLAG_OWN_FOCUS", "FLAG_STEAL_TOP_FOCUS_DISABLED")


class Unsafe(Exception):
    """A check failed: stop this lane, change nothing further."""


def run(args: list[str], timeout: float = 15) -> str:
    p = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
    return p.stdout + (p.stderr if p.returncode else "")


def sh(addr: str, cmd: str, timeout: float = 15) -> str:
    return run([ADB, "-s", addr, "shell", cmd], timeout)


# ---------- parsers (pure; covered by tests/test_camlanes.py) ----------

def parse_devices(text: str) -> list[str]:
    return [ln.split()[0] for ln in text.splitlines()[1:] if re.search(r"\sdevice(\s|$)", ln)]


def parse_display(dumpsys: str, label: str) -> dict | None:
    """The logical display named `label`: id, state, flags. None if absent.
    Flags are unioned over the label's logical and device lines: STEAL_TOP_FOCUS_DISABLED is only
    printed on the DisplayDeviceInfo line."""
    found, flags = None, set()
    for line in dumpsys.splitlines():
        if f'"{label}"' not in line:
            continue
        flags |= set(re.findall(r"FLAG_[A-Z_]+", line))
        m = re.search(r'DisplayInfo\{"' + re.escape(label) + r'", displayId (\d+)', line)
        if m and found is None:
            st = re.search(r"\bstate (\w+)", line)
            found = {"id": int(m.group(1)), "state": st.group(1) if st else "?"}
    if found is not None:
        found["flags"] = sorted(flags)
    return found


def parse_focus(window_dump: str) -> int | None:
    m = re.search(r"mTopFocusedDisplayId=(-?\d+)", window_dump)
    return int(m.group(1)) if m else None


def display_sections(activities: str) -> dict[int, str]:
    """Split `dumpsys activity activities` per `Display #N` section (a cross-section regex lies)."""
    out: dict[int, str] = {}
    parts = re.split(r"^\s*Display #(\d+)", activities, flags=re.M)
    for i in range(1, len(parts) - 1, 2):
        out[int(parts[i])] = out.get(int(parts[i]), "") + parts[i + 1]
    return out


def top_resumed(section: str) -> str | None:
    m = re.search(r"(?:topResumedActivity|mResumedActivity|ResumedActivity)[:=]\s*ActivityRecord\{\S+ \S+ (\S+)", section)
    return m.group(1) if m else None


def listening(proc_net: str, port: int = DROIDCAM_PORT) -> bool:
    hexport = f":{port:04X} "
    return any(hexport in ln and ln.split()[3] == "0A" for ln in proc_net.splitlines()[1:] if len(ln.split()) > 3)


def parse_dnssd_browse(text: str) -> list[str]:
    return sorted({ln.split()[-1] for ln in text.splitlines() if " Add " in ln and "_adb-tls-connect" in ln})


def parse_dnssd_resolve(text: str) -> tuple[str, int] | None:
    m = re.search(r"can be reached at (\S+?)\.?:(\d+)", text)
    return (m.group(1), int(m.group(2))) if m else None


def parse_forwards(text: str) -> list[tuple[str, str, str]]:
    return [tuple(ln.split()[:3]) for ln in text.splitlines() if len(ln.split()) >= 3]


# ---------- lane steps ----------

def serial_of(addr: str) -> str:
    return sh(addr, "getprop ro.serialno", 8).strip()


def find_transport(lane: dict, connect: bool, log: list) -> str:
    others = set()
    for addr in parse_devices(run([ADB, "devices"])):
        s = serial_of(addr)
        if s == lane["serial"]:
            return addr
        others.add(s)
    if not lane["wireless"]:
        raise Unsafe(f"{lane['serial']} not attached over USB")
    browse = run(["timeout", "6", "dns-sd", "-B", "_adb-tls-connect._tcp", "local."], 10)
    # Instance names usually embed the serial (adb-<serial>-<rand>); try those first, then the rest.
    instances = sorted(parse_dnssd_browse(browse), key=lambda i: lane["serial"] not in i)
    log.append(f"dns-sd instances: {instances}")
    for inst in instances:
        if any(s and s in inst for s in others):
            continue  # an advert from another phone that is already attached (e.g. the tablet)
        res = parse_dnssd_resolve(run(["timeout", "4", "dns-sd", "-L", inst, "_adb-tls-connect._tcp", "local."], 8))
        if not res:
            continue
        addr = f"{res[0]}:{res[1]}"
        if addr in parse_devices(run([ADB, "devices"])):
            continue  # attached already and not ours (checked above)
        if not connect:
            log.append(f"would try adb connect {addr}")
            continue
        out = run([ADB, "connect", addr], 12)
        log.append(f"adb connect {addr}: {out.strip()}")
        if serial_of(addr) == lane["serial"]:
            return addr
        run([ADB, "disconnect", addr])  # not this phone: undo only our own connect
    raise Unsafe(f"{lane['serial']} not attached and no matching _adb-tls-connect advert "
                 "(wireless debugging off on the phone, or it is off the LAN)")


def safety(addr: str) -> dict:
    power = sh(addr, "dumpsys power | grep -m1 mWakefulness=")
    wake = power.strip().split("=")[-1] if "=" in power else "?"
    focus = parse_focus(sh(addr, "dumpsys window | grep -m1 mTopFocusedDisplayId"))
    d0 = top_resumed(display_sections(sh(addr, "dumpsys activity activities")).get(0, ""))
    if wake != "Awake":
        raise Unsafe(f"phone {wake}: an owned display would DOZE; not waking it")
    if focus != 0:
        raise Unsafe(f"owner focus on display {focus}, not 0: not touching anything")
    return {"wakefulness": wake, "top_focused_display": focus, "display0_top": d0}


def lane_dir(name: str) -> Path:
    d = STATE / name
    d.mkdir(parents=True, exist_ok=True, mode=0o700)
    return d


def holder_pid(name: str) -> int | None:
    try:
        pid = int((lane_dir(name) / "holder.pid").read_text())
        os.kill(pid, 0)
        return pid
    except (OSError, ValueError):
        return None


def check_display(disp: dict | None, label: str) -> dict:
    if disp is None:
        raise Unsafe(f"display {label} missing")
    if disp["id"] == 0:
        raise Unsafe("label resolved to display 0")
    missing = [f for f in REQUIRED_FLAGS if f not in disp["flags"]]
    if missing:
        raise Unsafe(f"display {disp['id']} lacks {missing}")
    if disp["state"] != "ON":
        raise Unsafe(f"display {disp['id']} state {disp['state']} (phone dozing?)")
    return disp


def start_holder(name: str, lane: dict, addr: str, log: list) -> None:
    d = lane_dir(name)
    size = re.findall(r"(\d+)x(\d+)", sh(addr, "wm size"))
    dens = re.findall(r"(\d+)", sh(addr, "wm density"))
    if not size or not dens:
        raise Unsafe("can't read display-0 geometry")
    (w, h), dpi = size[-1], dens[-1]  # last = override if set
    fifo = d / "holder.fifo"
    if not fifo.exists():
        os.mkfifo(fifo, 0o600)
    fd = os.open(fifo, os.O_RDWR)
    logf = open(d / "holder.log", "w")
    cmd = f"CLASSPATH={JARS} app_process / FocusSafeDisplay {lane['label']} {w} {h} {dpi} 0"
    p = subprocess.Popen([ADB, "-s", addr, "shell", "-T", cmd], stdin=fd, stdout=logf,
                         stderr=subprocess.STDOUT, start_new_session=True)
    os.close(fd)
    (d / "holder.pid").write_text(str(p.pid))
    log.append(f"holder pid {p.pid}: FocusSafeDisplay {lane['label']} {w}x{h}/{dpi}")
    for _ in range(30):
        time.sleep(0.5)
        txt = (d / "holder.log").read_text()
        if "DISPLAY" in txt or p.poll() is not None:
            break
    log.append(f"holder says: {(d / 'holder.log').read_text().strip()[:200]}")
    if p.poll() is not None:
        raise Unsafe(f"holder exited rc={p.returncode}")


def camhub_lane(name: str) -> dict:
    try:
        return json.load(urllib.request.urlopen(CAMHUB, timeout=3)).get(name, {})
    except OSError as e:
        return {"state": f"camhub unreachable: {e}"}


def lane_status(name: str) -> dict:
    lane, log = LANES[name], []
    out = {"lane": name, "serial": lane["serial"], "port": lane["port"], "camhub": camhub_lane(name),
           "holder_pid": holder_pid(name)}
    try:
        addr = find_transport(lane, connect=False, log=log)
        out["transport"] = addr
        out["display"] = parse_display(sh(addr, "dumpsys display"), lane["label"])
        out["focus"] = parse_focus(sh(addr, "dumpsys window | grep -m1 mTopFocusedDisplayId"))
        out["listening_4747"] = listening(sh(addr, "cat /proc/net/tcp6 /proc/net/tcp"))
        out["forward"] = [f for f in parse_forwards(run([ADB, "forward", "--list"])) if f[1] == f"tcp:{lane['port']}"]
    except Unsafe as e:
        out["blocked"] = str(e)
    out["log"] = log
    return out


def recover(name: str, dry: bool) -> dict:
    lane, log = LANES[name], []
    out = {"lane": name, "log": log, "dry_run": dry}
    try:
        cam = camhub_lane(name)
        if str(cam.get("state", "")).startswith("streaming"):
            out.update(ok=True, note="already streaming; nothing touched", camhub=cam)
            return out
        addr = find_transport(lane, connect=not dry, log=log)
        out["transport"] = addr
        out["before"] = before = safety(addr)
        disp = parse_display(sh(addr, "dumpsys display"), lane["label"])
        if disp is None:
            if dry:
                log.append("would start holder")
                return out
            start_holder(name, lane, addr, log)
            disp = parse_display(sh(addr, "dumpsys display"), lane["label"])
        out["display"] = check_display(disp, lane["label"])
        if not listening(sh(addr, "cat /proc/net/tcp6 /proc/net/tcp")):
            cmd = f"am start --display {disp['id']} -n {lane['component']}"
            if dry:
                log.append(f"would run {cmd}")
            else:
                safety(addr)  # re-verify immediately before the launch
                log.append(f"{cmd}: {sh(addr, cmd).strip()[:160]}")
                time.sleep(3)
                after = safety(addr)
                sec = display_sections(sh(addr, "dumpsys activity activities"))
                pkg = lane["component"].split("/")[0]
                if pkg in sec.get(0, "") and pkg not in (before["display0_top"] or ""):
                    raise Unsafe(f"{pkg} appeared on display 0 after launch")
                if after["display0_top"] != before["display0_top"]:
                    raise Unsafe(f"display 0 top changed: {before['display0_top']} -> {after['display0_top']}")
                if pkg not in sec.get(disp["id"], ""):
                    raise Unsafe(f"{pkg} not on display {disp['id']} after launch")
                out["after"] = after
                for _ in range(10):
                    if listening(sh(addr, "cat /proc/net/tcp6 /proc/net/tcp")):
                        break
                    time.sleep(1)
                else:
                    raise Unsafe("DroidCam not listening on :4747 after launch")
        fwds = parse_forwards(run([ADB, "forward", "--list"]))
        mine = [f for f in fwds if f[1] == f"tcp:{lane['port']}"]
        if mine != [(addr, f"tcp:{lane['port']}", f"tcp:{DROIDCAM_PORT}")]:
            if dry:
                log.append(f"would set forward tcp:{lane['port']} (now {mine})")
            else:
                if mine:
                    run([ADB, "forward", "--remove", f"tcp:{lane['port']}"])
                log.append(run([ADB, "-s", addr, "forward", f"tcp:{lane['port']}", f"tcp:{DROIDCAM_PORT}"]).strip() or "forward set")
        if not dry:
            for _ in range(15):
                cam = camhub_lane(name)
                if str(cam.get("state", "")).startswith("streaming") and cam.get("fps", 0) > 0:
                    break
                time.sleep(1)
            out["camhub"] = cam
            out["ok"] = str(cam.get("state", "")).startswith("streaming")
    except Unsafe as e:
        out.update(ok=False, blocked=str(e))
    except subprocess.TimeoutExpired as e:
        out.update(ok=False, blocked=f"adb timeout: {e.cmd[:4]}")
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["status", "recover"])
    ap.add_argument("lanes", nargs="*", default=list(LANES))
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    res = [lane_status(n) if a.cmd == "status" else recover(n, a.dry_run) for n in a.lanes]
    stamp = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    doc = {"at": stamp, "cmd": a.cmd, "lanes": res}
    print(json.dumps(doc, indent=1))
    if a.cmd == "recover" and not a.dry_run:
        with open(STATE / "receipts.jsonl", "a") as f:
            f.write(json.dumps(doc) + "\n")
    return 0 if all(r.get("ok", "blocked" not in r) for r in res) else 1


if __name__ == "__main__":
    sys.exit(main())
