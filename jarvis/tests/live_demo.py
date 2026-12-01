#!/usr/bin/env python3
"""Live demo through the running tracker (POST /replay): synthetic MediaPipe-shaped hand landmarks
go through the exact classifier + dispatcher + gates the camera path uses, with source="replay".

Sequence: open palm held still (ARM) -> open-palm swipe left (tab next) -> pinch-drag right
(window next) -> fist held (DISARM) -> swipe while disarmed (must be blocked).
Prints the tracker's results; full records land in ~/.local/state/jarvis-wm/actions.jsonl.
"""
from __future__ import annotations

import http.client
import json
from pathlib import Path

TOKEN = (Path.home() / ".local/state/jarvis-wm/input.token").read_text().strip()
FINGERS = {"index": (5, -0.30), "middle": (9, -0.10), "ring": (13, 0.10), "pinky": (17, 0.30)}


def hand(pose: str, cx: float, cy: float, s: float = 0.10) -> list[list[float]]:
    p = [[0.0, 0.0, 0.0] for _ in range(21)]
    p[0] = [cx, cy + s, 0]
    thumb = [(-0.5, 0.6), (-0.7, 0.4), (-0.85, 0.2), (-0.95, 0.05)]
    for i, (dx, dy) in enumerate(thumb, start=1):
        p[i] = [cx + dx * s, cy + dy * s, 0]
    for name, (mcp, ox) in FINGERS.items():
        x = cx + ox * s
        up = pose == "open" or (pose == "point" and name == "index")
        if up:
            ys = [0.0, -0.4, -0.65, -0.85]
        else:   # curled toward the palm
            ys = [0.0, -0.35, -0.2, 0.1]
        for j, dy in enumerate(ys):
            p[mcp + j] = [x, cy + dy * s, 0]
    if pose == "pinch":
        p[8] = [cx - 0.30 * s, cy - 0.30 * s, 0]       # index tip forward
        p[4] = [p[8][0] + 0.02 * s, p[8][1] + 0.02 * s, 0]  # thumb tip touching it
    return p


def frames() -> list[dict]:
    f = []
    add = lambda pose, cx, n=1, dt=33: f.extend({"dt": dt, "points": hand(pose, cx, 0.5)} for _ in range(n))  # noqa: E731
    add("open", 0.40, 32)                                     # hold still ~1 s -> ARM
    for k in range(10):                                       # swipe user-left = raw x increases
        add("open", 0.40 + 0.035 * (k + 1))
    add("other" if False else "open", 0.75, 30)               # settle (cooldown)
    add("open", 0.60, 1); f.append({"dt": 33, "points": []})  # brief loss resets the trail
    for _ in range(25):
        f.append({"dt": 33, "points": []})
    add("pinch", 0.60, 6)                                     # grab
    for k in range(8):                                        # drag user-right = raw x decreases
        add("pinch", 0.60 - 0.035 * (k + 1))
    add("point", 0.32, 4)                                     # release -> window next (3-frame debounce)
    for _ in range(30):
        f.append({"dt": 33, "points": []})
    add("fist", 0.5, 30)                                      # hold fist ~1 s -> DISARM
    for _ in range(10):
        f.append({"dt": 33, "points": []})
    for k in range(10):                                       # swipe while disarmed -> must do nothing
        add("open", 0.40 + 0.035 * (k + 1))
    return f


def main() -> None:
    body = json.dumps({"token": TOKEN, "frames": frames()})
    c = http.client.HTTPConnection("127.0.0.1", 18791, timeout=60)
    c.request("POST", "/replay", body=body, headers={"content-type": "application/json"})
    r = c.getresponse()
    print(r.status, json.dumps(json.loads(r.read()), indent=1))


if __name__ == "__main__":
    main()
