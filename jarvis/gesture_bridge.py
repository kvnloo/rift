#!/usr/bin/env python3
"""Loopback bridge: the browser gesture classifier POSTs {gesture, command} here and the
command runs through jarvisctl's pipeline (grammar -> rift IPC), with the same dry-run /
arming / kill-switch gates as typed and voice input. Binds 127.0.0.1 only.

    python3 gesture_bridge.py [--port 8791x] [--live]
    curl -s -X POST 127.0.0.1:18799/gesture -d '{"gesture":"swipe_left","command":"focus left"}'
"""
from __future__ import annotations

import argparse
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import jarvisctl

ALLOWED = {"focus left", "focus right", "focus up", "focus down",
           "move window left", "move window right", "move window up", "move window down"}


def handle(payload: dict, live: bool) -> dict:
    cmd = str(payload.get("command", "")).strip().lower()
    if cmd not in ALLOWED:   # gestures may only emit this fixed semantic vocabulary
        return {"result": "rejected", "why": f"command {cmd!r} not in gesture vocabulary"}
    rec = jarvisctl.run(cmd, live=live, source=f"gesture:{payload.get('gesture', '?')}")
    return rec


class H(BaseHTTPRequestHandler):
    live = False

    def do_POST(self):  # noqa: N802
        if self.path != "/gesture":
            self.send_error(404); return
        n = int(self.headers.get("content-length", 0) or 0)
        try:
            payload = json.loads(self.rfile.read(n) or b"{}")
        except ValueError:
            self.send_error(400); return
        body = json.dumps(handle(payload, self.live)).encode()
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("access-control-allow-origin", "http://127.0.0.1:5180")
        self.end_headers(); self.wfile.write(body)

    def log_message(self, *a):
        pass


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=18799)
    ap.add_argument("--live", action="store_true")
    a = ap.parse_args()
    H.live = a.live
    ThreadingHTTPServer(("127.0.0.1", a.port), H).serve_forever()


if __name__ == "__main__":
    main()
