#!/usr/bin/env python3
"""OS actions for the gesture layer, behind the same gates as jarvisctl (ARM file, KILL file).

Vocabulary (the only things a gesture can do):
  tab next | tab prev                 Chrome tab switch: keystroke Ctrl(+Shift)+Tab when JarvisCam has
                                      Accessibility, else Chrome DevTools (CDP) on JARVIS_CDP_PORTS.
  window move <left|right|up|down>    rift `layout move-node <dir>` (via jarvisctl); also accepts
  move window <left|right|up|down>    `move window <dir>`. Fails closed if rift is unavailable.
  window focus <left|right|up|down>   rift `window focus <dir>` (via jarvisctl).
  window next | window prev           rift `window focus right/left` (via jarvisctl) when rift is up,
                                      else JarvisCam activates the next/previous app (no permission).
  focus <app>                         JarvisCam activates the named app.
  scroll <dy> [dx]                    JarvisCam CGEvent scroll (Accessibility).
  click                               JarvisCam CGEvent click at the cursor (Accessibility).
  move <x> <y>                        JarvisCam CGEvent cursor move (Accessibility).

Every call is logged to ~/.local/state/jarvis-wm/actions.jsonl with an ISO timestamp, the gesture,
the route taken and the latency.
"""
from __future__ import annotations

import base64
import http.client
import json
import os
import socket
import struct
import sys
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import jarvisctl  # noqa: E402  (shared ARM/KILL state + rift pipeline)

STATE = jarvisctl.STATE
LOG = STATE / "actions.jsonl"
EXEC_PORT = int(os.environ.get("JARVISCAM_PORT", "18792"))
CDP_PORTS = [int(p) for p in os.environ.get("JARVIS_CDP_PORTS", "9333,9222").split(",") if p.strip()]
ARM_SECONDS = 20
_RIFT_RETRY_S = 5.0
_last_move_fail_log = 0.0
_rift_down_until = 0.0


def _rift_try(text: str, gesture: str) -> dict:
    global _rift_down_until
    if time.time() < _rift_down_until:     # rift known down: avoid paying IPC timeout every gesture
        return {"result": f"skipped (rift down, rechecked every {int(_RIFT_RETRY_S)} s)"}
    rift_rec = jarvisctl.run(text, live=True, source=f"gesture:{gesture}")
    if rift_rec.get("result") != "ok":
        _rift_down_until = time.time() + _RIFT_RETRY_S
    return rift_rec


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="milliseconds")


def log(rec: dict) -> dict:
    rec.setdefault("ts", now_iso())
    rec.setdefault("t", time.time())
    STATE.mkdir(parents=True, exist_ok=True)
    with LOG.open("a") as f:
        f.write(json.dumps(rec) + "\n")
    return rec

# ------------------------------------------------------------ JarvisCam executor


def _token() -> str:
    try:
        return (STATE / "input.token").read_text().strip()
    except OSError:
        return ""


def executor(method: str, path: str, body: dict | None = None, timeout: float = 1.5) -> tuple[int, dict]:
    try:
        c = http.client.HTTPConnection("127.0.0.1", EXEC_PORT, timeout=timeout)
        data = json.dumps({**(body or {}), "token": _token()}).encode() if body is not None else None
        c.request(method, path, body=data, headers={"content-type": "application/json"} if data else {})
        r = c.getresponse()
        return r.status, json.loads(r.read() or b"{}")
    except (OSError, ValueError) as exc:
        return 599, {"ok": False, "why": f"JarvisCam executor unreachable: {exc}"}


def exec_status() -> dict:
    code, st = executor("GET", "/status")
    return st if code == 200 else {"ax": False, "error": st.get("why")}

# ------------------------------------------------------------ CDP (no permission needed)


def _ws_eval(ws_url: str, expr: str, timeout: float = 1.0):
    res = _ws_call(ws_url, "Runtime.evaluate", {"expression": expr, "returnByValue": True}, timeout)
    return (res or {}).get("result", {}).get("value")


def _ws_call(ws_url: str, method: str, params: dict, timeout: float = 1.0):
    """Minimal RFC6455 client: one CDP call, returns its result dict."""
    assert ws_url.startswith("ws://")
    hostport, _, path = ws_url[5:].partition("/")
    host, _, port = hostport.partition(":")
    s = socket.create_connection((host, int(port or 80)), timeout=timeout)
    try:
        key = base64.b64encode(os.urandom(16)).decode()
        s.sendall((f"GET /{path} HTTP/1.1\r\nHost: {hostport}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                   f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
        hdr = b""
        while b"\r\n\r\n" not in hdr:
            chunk = s.recv(4096)
            if not chunk:
                raise ConnectionError("ws handshake closed")
            hdr += chunk
        rest = hdr.split(b"\r\n\r\n", 1)[1]
        payload = json.dumps({"id": 1, "method": method, "params": params}).encode()
        mask = os.urandom(4)
        n = len(payload)
        head = bytes([0x81]) + (bytes([0x80 | n]) if n < 126 else bytes([0x80 | 126]) + struct.pack(">H", n))
        s.sendall(head + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(payload)))
        buf = rest
        while True:
            while len(buf) < 2:
                buf += s.recv(65536)
            ln = buf[1] & 0x7F
            off = 2
            if ln == 126:
                while len(buf) < 4:
                    buf += s.recv(65536)
                ln = struct.unpack(">H", buf[2:4])[0]; off = 4
            elif ln == 127:
                while len(buf) < 10:
                    buf += s.recv(65536)
                ln = struct.unpack(">Q", buf[2:10])[0]; off = 10
            while len(buf) < off + ln:
                buf += s.recv(65536)
            msg, buf = buf[off:off + ln], buf[off + ln:]
            try:
                o = json.loads(msg)
            except ValueError:
                continue
            if o.get("id") == 1:
                return o.get("result", {})
    finally:
        s.close()


def cdp_pages(port: int) -> list[dict]:
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=0.6)
    c.request("GET", "/json/list")
    r = c.getresponse()
    return [t for t in json.loads(r.read()) if t.get("type") == "page" and not t.get("url", "").startswith("devtools://")]


def cdp_tab_step(step: int) -> dict:
    for port in CDP_PORTS:
        try:
            pages = cdp_pages(port)
        except (OSError, ValueError):
            continue
        if len(pages) < 2:
            continue
        pages.sort(key=lambda t: t["id"])   # stable order (CDP has no tab-strip index)
        vis = []
        for t in pages:
            try:
                vis.append(_ws_eval(t["webSocketDebuggerUrl"], "document.visibilityState") == "visible")
            except Exception:  # noqa: BLE001
                vis.append(False)
        cur = vis.index(True) if True in vis else 0
        nxt = pages[(cur + step) % len(pages)]
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=1.0)
        c.request("GET", f"/json/activate/{nxt['id']}")
        ok = c.getresponse().status == 200
        return {"ok": ok, "route": f"cdp:{port}", "from": pages[cur].get("title", "")[:60], "to": nxt.get("title", "")[:60]}
    return {"ok": False, "route": "cdp", "why": f"no CDP Chrome with 2+ tabs on {CDP_PORTS}"}

# ------------------------------------------------------------ dispatcher


def armed() -> tuple[bool, str]:
    return jarvisctl.armed()


def arm(seconds: int = ARM_SECONDS) -> None:
    if not jarvisctl.KILL.exists():
        jarvisctl.arm(seconds)


def disarm() -> None:
    jarvisctl.disarm()


def arm_left() -> float:
    try:
        return max(0.0, float(jarvisctl.ARM.read_text().strip()) - time.time())
    except (OSError, ValueError):
        return 0.0


def dispatch(command: str, gesture: str = "?", source: str = "gesture", live: bool = True, t_frame: float | None = None) -> dict:
    t0 = time.perf_counter()
    cmd = command.strip().lower()
    parts = cmd.split()
    rec: dict = {"src": source, "gesture": gesture, "command": cmd}
    if t_frame:
        rec["frame_ts"] = datetime.fromtimestamp(t_frame).astimezone().isoformat(timespec="milliseconds")
    ok, why = armed()
    if not ok:
        rec.update(result=f"blocked ({why})")
        return log(rec)
    if not live:
        rec.update(result="dry-run")
        return log(rec)
    st = None
    if parts[:1] == ["tab"] and len(parts) == 2 and parts[1] in ("next", "prev"):
        step = 1 if parts[1] == "next" else -1
        st = exec_status()
        front = (st.get("front") or {}).get("bundle", "")
        if st.get("ax") and front.startswith("com.google.Chrome"):
            code, r = executor("POST", "/input", {"op": "key", "code": 48, "ctrl": True, "shift": step < 0})
            rec.update(route="keystroke ctrl+tab", ok=code == 200, detail=r)
        else:
            rec.update(cdp_tab_step(step))
    elif (
        (parts[:2] == ["window", "move"] or parts[:2] == ["move", "window"])
        and len(parts) == 3
        and parts[2] in jarvisctl.DIRS
    ):
        d = parts[2]
        rift_rec = _rift_try(f"move window {d}", gesture)
        if rift_rec.get("result") == "ok":
            rec.update(route="rift layout move-node", ok=True, rift=rift_rec.get("plan"))
        else:
            rec.update(route="rift layout move-node", ok=False, rift_unavailable=rift_rec.get("result"))
    elif parts[:2] == ["window", "focus"] and len(parts) == 3 and parts[2] in jarvisctl.DIRS:
        d = parts[2]
        rift_rec = _rift_try(f"focus {d}", gesture)
        if rift_rec.get("result") == "ok":
            rec.update(route="rift window focus", ok=True, rift=rift_rec.get("plan"))
        else:
            rec.update(route="rift window focus", ok=False, rift_unavailable=rift_rec.get("result"))
    elif parts[:1] == ["window"] and len(parts) == 2 and parts[1] in ("next", "prev"):
        d = "right" if parts[1] == "next" else "left"
        rift_rec = _rift_try(f"focus {d}", gesture)
        if rift_rec.get("result") == "ok":
            rec.update(route="rift window focus", ok=True, rift=rift_rec.get("plan"))
        else:
            code, r = executor("POST", "/input", {"op": "activate-next" if d == "right" else "activate-prev"})
            rec.update(route="jarviscam activate", ok=code == 200, detail=r, rift_unavailable=rift_rec.get("result"))
    elif parts[:1] == ["focus"] and len(parts) >= 2:
        code, r = executor("POST", "/input", {"op": "activate", "name": " ".join(parts[1:])})
        rec.update(route="jarviscam activate", ok=code == 200, detail=r)
    elif parts[:1] == ["scroll"] and len(parts) in (2, 3):
        code, r = executor("POST", "/input", {"op": "scroll", "dy": float(parts[1]), "dx": float(parts[2]) if len(parts) == 3 else 0.0})
        rec.update(route="jarviscam cgevent", ok=code == 200, detail=r)
    elif cmd == "click":
        code, r = executor("POST", "/input", {"op": "click"})
        rec.update(route="jarviscam cgevent", ok=code == 200, detail=r)
    elif parts[:1] == ["move"] and len(parts) == 3:
        code, r = executor("POST", "/input", {"op": "move", "x": float(parts[1]), "y": float(parts[2])})
        rec.update(route="jarviscam cgevent", ok=code == 200, detail=r)
        if code == 200:
            arm(ARM_SECONDS)
        global _last_move_fail_log
        if code == 200 or time.time() - _last_move_fail_log < 10:
            return rec    # cursor moves are ~30/s: never log successes, log a failure at most every 10 s
        _last_move_fail_log = time.time()
    else:
        rec.update(result="rejected", why="not in gesture vocabulary")
        return log(rec)
    rec["result"] = "ok" if rec.get("ok") else "failed"
    rec["ms"] = round((time.perf_counter() - t0) * 1000, 1)
    if t_frame:
        rec["ms_from_frame"] = round((time.time() - t_frame) * 1000, 1)
    if rec.get("ok"):
        arm(ARM_SECONDS)   # activity keeps it armed
    return log(rec)


if __name__ == "__main__":
    print(json.dumps(dispatch(" ".join(sys.argv[1:]), gesture="cli", source="cli"), indent=1))
