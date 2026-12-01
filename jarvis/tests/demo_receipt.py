#!/usr/bin/env python3
"""Run live_demo through the running tracker and write a timestamped receipt:
before/after visible Chrome tab (CDP), before/after frontmost app (JarvisCam), the actions.jsonl
lines the run produced, CDP screenshots of the visible tab, and a JarvisCam self-capture of the
pinned panels with the window-server stack. No screencapture.

    demo_receipt.py [--out DIR] [--cdp 9222]
"""
from __future__ import annotations

import argparse
import base64
import json
import sys
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import actions  # noqa: E402
import live_demo  # noqa: E402


def visible_tab(port: int) -> dict:
    for t in actions.cdp_pages(port):
        if actions._ws_eval(t["webSocketDebuggerUrl"], "document.visibilityState") == "visible":
            return t
    return {}


def shot(port: int, path: Path) -> str:
    t = visible_tab(port)
    if not t:
        return ""
    r = actions._ws_call(t["webSocketDebuggerUrl"], "Page.captureScreenshot", {"format": "png"}, timeout=5)
    path.write_bytes(base64.b64decode(r["data"]))
    return str(path)


def front() -> dict:
    return actions.exec_status().get("front", {})


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(Path.home() / ".local/state/jarvis-wm/demo"))
    ap.add_argument("--cdp", type=int, default=9222)
    a = ap.parse_args()
    out = Path(a.out) / datetime.now().strftime("%Y%m%d-%H%M%S")
    out.mkdir(parents=True, exist_ok=True)
    rec: dict = {"started": actions.now_iso()}
    log_off = actions.LOG.stat().st_size if actions.LOG.exists() else 0
    rec["before"] = {"tab": visible_tab(a.cdp).get("title"), "front_app": front().get("name"),
                     "screenshot": shot(a.cdp, out / "before-tab.png")}
    rec["replay_results"] = None
    import io, contextlib  # noqa: E401
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        live_demo.main()
    rec["replay_http"] = buf.getvalue()[:4000]
    time.sleep(0.5)
    rec["after"] = {"tab": visible_tab(a.cdp).get("title"), "front_app": front().get("name"),
                    "screenshot": shot(a.cdp, out / "after-tab.png")}
    with actions.LOG.open() as f:
        f.seek(log_off)
        rec["actions_jsonl"] = [json.loads(line) for line in f if line.strip()]
    code, snap = actions.executor("GET", "/snapshot")
    rec["pinned_panels"] = snap
    rec["finished"] = actions.now_iso()
    (out / "receipt.json").write_text(json.dumps(rec, indent=1))
    print(out / "receipt.json")
    print(json.dumps({k: rec[k] for k in ("started", "before", "after", "finished")}, indent=1))
    for r in rec["actions_jsonl"]:
        print(r.get("ts"), r.get("src"), r.get("gesture"), "->", r.get("command"), "|", r.get("route", ""), r.get("result"),
              r.get("from", ""), ">", r.get("to", r.get("detail", {}).get("activated", "") if isinstance(r.get("detail"), dict) else ""))


if __name__ == "__main__":
    main()
