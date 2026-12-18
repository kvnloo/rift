#!/usr/bin/env python3
"""Jarvis window control: typed/voice/gesture intent -> semantic rift commands.

Mirrors z0live's phone stack (desktop/z0live_desktop/phone_control.py):
  tier 0  deterministic grammar over the live window list (sub-millisecond)
  tier 2  Jev's action chooser via the hermes-jev jevkit, choosing ONLY among
          candidates rift already listed; fails closed when jevkit/key is missing
  else    abstain and ask the owner.

Safety (poteto's guardrails, card t_4f95b1a9):
  * semantic window commands only (rift IPC via rift-cli); never synthesizes
    mouse/keyboard input (no CGEvent, no AppleScript keystrokes);
  * dry-run is the default; executing needs --live AND an unexpired arm token;
  * global kill switch: if KILL exists nothing executes, even when armed;
  * every decision is logged with per-stage latency to actions.jsonl.
"""
from __future__ import annotations

import argparse
import importlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

STATE = Path(os.environ.get("JARVIS_WM_STATE", Path.home() / ".local/state/jarvis-wm"))
ARM = STATE / "armed"            # contains an expiry epoch
KILL = STATE / "KILL"            # presence blocks every action
LOG = STATE / "actions.jsonl"
def _find_rift_cli() -> str:
    env = os.environ.get("RIFT_CLI")
    if env:
        return env
    found = shutil.which("rift-cli")
    if found:
        return found
    for candidate in (
        Path(__file__).resolve().parents[1] / "bin-local" / "rift-cli",
        Path.home() / "workspace/repos/rift/bin-local/rift-cli",
    ):
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return ""


RIFT_CLI = _find_rift_cli()
DIRS = {"left", "right", "up", "down"}
WORDNUM = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9}

# ---------------------------------------------------------------- safety


def armed() -> tuple[bool, str]:
    if KILL.exists():
        return False, "kill switch engaged"
    try:
        exp = float(ARM.read_text().strip())
    except (OSError, ValueError):
        return False, "not armed"
    return (time.time() < exp, "armed" if time.time() < exp else "arm expired")


def arm(seconds: int) -> None:
    STATE.mkdir(parents=True, exist_ok=True)
    ARM.write_text(str(time.time() + seconds))


def disarm() -> None:
    ARM.unlink(missing_ok=True)


def kill() -> None:
    STATE.mkdir(parents=True, exist_ok=True)
    KILL.write_text(str(time.time()))
    disarm()

# ---------------------------------------------------------------- observation


def rift(*args: str, timeout: float = 2.0) -> tuple[int, str, float]:
    """Run rift-cli. Any failure (missing, timeout, OS error) returns a non-zero rc: fail closed."""
    if not RIFT_CLI:
        return 127, "rift-cli not found", 0.0
    t = time.perf_counter()
    try:
        p = subprocess.run([RIFT_CLI, *args], capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return 124, f"rift-cli timed out after {timeout}s (is rift running?)", (time.perf_counter() - t) * 1000
    except OSError as exc:
        return 126, f"rift-cli failed to start: {exc}", (time.perf_counter() - t) * 1000
    return p.returncode, (p.stdout or p.stderr).strip(), (time.perf_counter() - t) * 1000


def observe() -> tuple[list[dict], float, str]:
    """Live window list from rift (IPC). Returns ([], ms, error) when rift is not running."""
    rc, out, ms = rift("query", "windows", timeout=float(os.environ.get("JARVIS_OBSERVE_TIMEOUT", "0.5")))
    if rc != 0:
        return [], ms, out[:200]
    try:
        data = json.loads(out)
    except ValueError:
        return [], ms, "unparseable window list"
    wins = data if isinstance(data, list) else data.get("windows", [])
    norm = []
    for w in wins:
        norm.append({"id": str(w.get("id") or w.get("window_id")), "app": str(w.get("app_name") or w.get("app") or ""),
                     "title": str(w.get("title") or "")[:80], "focused": bool(w.get("is_focused") or w.get("focused"))})
    return norm, ms, ""

# ---------------------------------------------------------------- tier 0: grammar


def tier0(text: str, windows: list[dict]) -> dict | None:
    t = re.sub(r"^\W*(?:(?:hey )?jarvis[, ]+)?(?:please\s+)?(?:can you\s+)?", "", text.lower()).strip(" .!?")
    for w, n in WORDNUM.items():
        t = re.sub(rf"\b{w}\b", str(n), t)
    m = re.match(r"(?:focus|go|look)\s+(?:to\s+the\s+)?(left|right|up|down)$", t)
    if m:
        return {"intent": "focus", "args": ["execute", "window", "focus", m[1]], "why": "grammar:focus-dir"}
    m = re.match(r"(?:move|push|throw|send)\s+(?:this|the)?\s*(?:window\s+)?(?:to\s+the\s+)?(left|right|up|down)$", t)
    if m:
        return {"intent": "move", "args": ["execute", "layout", "move-node", m[1]], "why": "grammar:move-dir"}
    m = re.match(r"(?:switch|go)\s+to\s+(?:workspace|desktop|space)\s+(\d+)$|^(?:workspace|desktop)\s+(\d+)$", t)
    if m:
        n = m[1] or m[2]
        return {"intent": "workspace", "args": ["execute", "workspace", "switch", str(int(n) - 1)], "why": "grammar:workspace"}
    m = re.match(r"(?:move|send)\s+(?:this|the)?\s*(?:window\s+)?to\s+(?:workspace|desktop|space)\s+(\d+)$", t)
    if m:
        return {"intent": "move-to-workspace", "args": ["execute", "workspace", "move-window", str(int(m[1]) - 1)],
                "why": "grammar:move-ws"}
    if re.match(r"(?:toggle\s+)?float(?:ing)?(?:\s+this)?$|make (?:this|it) float(?:ing)?$", t):
        return {"intent": "float", "args": ["execute", "window", "toggle-float"], "why": "grammar:float"}
    if re.match(r"(?:full ?screen|maximi[sz]e)(?:\s+this)?$", t):
        return {"intent": "fullscreen", "args": ["execute", "window", "toggle-fullscreen"], "why": "grammar:fullscreen"}
    if re.match(r"balance(?:\s+(?:the\s+)?windows)?$|even (?:them|it) out$", t):
        return {"intent": "balance", "args": ["execute", "layout", "balance"], "why": "grammar:balance"}
    m = re.match(r"(?:focus|switch to|show|open|go to)\s+(?:the\s+)?(.+?)(?:\s+window)?$", t)
    if m and windows:
        name = m[1].strip()
        hits = [w for w in windows if name and (name in w["app"].lower() or name in w["title"].lower())]
        if len(hits) == 1:
            return {"intent": "focus-window", "args": ["execute", "window", "focus", "--window-id", hits[0]["id"]],
                    "why": f"grammar:lexical '{name}' -> {hits[0]['app']}", "target": hits[0]}
        if len(hits) > 1:
            return {"intent": "choose", "candidates": hits, "goal": text, "why": f"ambiguous: {len(hits)} windows match"}
    return None

# ---------------------------------------------------------------- tier 2: Jev


def load_jevkit():
    roots = [os.environ.get("JARVIS_JEVKIT", ""), str(Path.home() / ".hermes/profiles/clean/plugins/hermes-jev/jevkit"),
             str(Path.home() / ".hermes/plugins/hermes-jev/jevkit")]
    for root in roots:
        init = Path(root) / "__init__.py" if root else None
        if not init or not init.is_file():
            continue
        spec = importlib.util.spec_from_file_location("jarvis_jevkit", init, submodule_search_locations=[root])
        if not spec or not spec.loader:
            continue
        mod = importlib.util.module_from_spec(spec)
        sys.modules["jarvis_jevkit"] = mod
        spec.loader.exec_module(mod)
        return importlib.import_module("jarvis_jevkit.choose")
    return None


def tier2(goal: str, cands: list[dict], timeout: float = 3.0) -> dict:
    """Jev picks one listed window or abstains. Fail-closed: no jevkit -> no id."""
    t = time.perf_counter()
    choose = load_jevkit()
    if choose is None:
        return {"tier": "jev", "id": None, "error": "jevkit_missing", "ms": 0.0}
    req = {"schema": "jev.action_choice_request_v1", "goal": goal[:2000],
           "regions": [{"id": "r" + c["id"], "role": "window", "label": f"{c['app']}: {c['title']}"[:60],
                        "interactive": True} for c in cands],
           "candidates": [{"id": c["id"], "description": f"Focus {c['app']} '{c['title'][:40]}'"} for c in cands]
           + [{"id": "abstain", "description": "None of these fits; ask the owner"}]}
    try:
        reply = choose.choose(req, timeout=timeout)
    except Exception as exc:  # noqa: BLE001 - fail closed on any chooser error
        return {"tier": "jev", "id": None, "error": str(exc)[:80], "ms": (time.perf_counter() - t) * 1000}
    pick = reply.get("selected_id")
    ok = pick in {c["id"] for c in cands} and float(reply.get("confidence") or 0) >= getattr(choose, "MIN_CONFIDENCE", 0.65)
    return {"tier": "jev", "id": pick if ok else None, "confidence": reply.get("confidence"),
            "ms": (time.perf_counter() - t) * 1000}

# ---------------------------------------------------------------- pipeline


def decide(text: str, source: str = "typed") -> dict:
    t0 = time.perf_counter()
    windows, obs_ms, obs_err = observe()
    t1 = time.perf_counter()
    plan = tier0(text, windows)
    t2 = time.perf_counter()
    rec = {"t": time.time(), "source": source, "text": text, "windows_seen": len(windows), "observe_error": obs_err,
           "ms": {"observe": round(obs_ms, 2), "tier0": round((t2 - t1) * 1000, 3)}}
    if plan and plan["intent"] == "choose":
        j = tier2(plan["goal"], plan["candidates"])
        rec["ms"]["jev"] = round(j.get("ms", 0.0), 1)
        if j.get("id"):
            plan = {"intent": "focus-window", "args": ["execute", "window", "focus", "--window-id", j["id"]],
                    "why": "jev pick"}
        else:
            plan = {"intent": "ask", "why": f"jev abstained/failed closed ({j.get('error', 'low confidence')})"}
    rec["plan"] = plan or {"intent": "ask", "why": "no grammar match; not guessing"}
    rec["ms"]["decide_total"] = round((time.perf_counter() - t0) * 1000, 2)
    return rec


def run(text: str, live: bool, source: str = "typed") -> dict:
    rec = decide(text, source)
    args = rec["plan"].get("args")
    ok, why = armed()
    if not args:
        rec["result"] = "asked"
    elif not live:
        rec["result"] = "dry-run"
        rec["would_run"] = ["rift-cli", *args]
    elif not ok:
        rec["result"] = f"blocked ({why})"
    else:
        rc, out, ms = rift(*args)
        rec["ms"]["execute"] = round(ms, 2)
        rec["result"] = "ok" if rc == 0 else f"rift error rc={rc}: {out[:160]}"
    STATE.mkdir(parents=True, exist_ok=True)
    with LOG.open("a") as f:
        f.write(json.dumps(rec) + "\n")
    return rec


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("text", nargs="*", help="command, e.g. 'focus left', 'move window right', 'switch to safari'")
    ap.add_argument("--live", action="store_true", help="execute (requires arming); default is dry-run")
    ap.add_argument("--arm", type=int, metavar="SECONDS", help="arm live execution for N seconds")
    ap.add_argument("--disarm", action="store_true")
    ap.add_argument("--kill", action="store_true", help="engage global kill switch")
    ap.add_argument("--unkill", action="store_true", help="release kill switch")
    ap.add_argument("--status", action="store_true")
    a = ap.parse_args(argv)
    if a.kill:
        kill(); print("KILL engaged: nothing will execute"); return 0
    if a.unkill:
        KILL.unlink(missing_ok=True); print("kill switch released (still disarmed)"); return 0
    if a.disarm:
        disarm(); print("disarmed"); return 0
    if a.arm:
        arm(a.arm); print(f"armed for {a.arm}s"); return 0
    if a.status or not a.text:
        ok, why = armed()
        print(json.dumps({"armed": ok, "state": why, "rift_cli": RIFT_CLI or None, "jevkit": bool(load_jevkit())}))
        return 0
    print(json.dumps(run(" ".join(a.text), a.live), indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
