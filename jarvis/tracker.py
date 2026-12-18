#!/usr/bin/env python3
"""Headless hand tracker -> gestures -> actions.dispatch (always on, launchd).

Camera: camhub MJPEG (default S22, http://127.0.0.1:18790/s22). Model: MediaPipe HandLandmarker
(the same hand_landmarker.task the bending game's HandSource uses), VIDEO mode, 2 hands.

Gestures (user's point of view; the camera faces the user, so user-right = image-left):
  ARM      open palm raised above the shoulders, held still 0.8 s -> armed 20 s (each action re-arms)
  DISARM   fist held 0.7 s                        -> disarmed
  KILL     ~/.local/state/jarvis-wm/KILL (Ctrl+Opt+Cmd+K in JarvisCam, or jarvisctl --kill) blocks all
  armed:
    pinch, drag left / right / up / down, release -> window move <dir> (rift `layout move-node`)
    three-finger swipe left / right               -> window next / window prev (rift focus, else app switch)
    open-palm swipe left / right                  -> tab next / tab prev
    quick pinch + release in place                -> click (at the cursor)
    point (index only)                            -> cursor follows the fingertip (freezes while pinching)
    vee (index+middle) moving up / down           -> scroll

State for the HUD: GET http://127.0.0.1:18791/state
Test/demo input: POST /replay {"frames":[{"dt":ms,"points":[[x,y,z]*21]}...]} (token = input.token),
which runs the exact classifier and dispatcher with source="replay".
"""
from __future__ import annotations

import argparse
import http.client
import json
import math
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import actions  # noqa: E402

TIP = {"thumb": 4, "index": 8, "middle": 12, "ring": 16, "pinky": 20}
PIP = {"index": 6, "middle": 10, "ring": 14, "pinky": 18}
WRIST, MIDDLE_MCP = 0, 9


def d(a, b):
    return math.hypot(a[0] - b[0], a[1] - b[1])


def pose_of(p) -> tuple[str, dict]:
    size = d(p[WRIST], p[MIDDLE_MCP]) or 1e-6
    ext = {f: d(p[TIP[f]], p[WRIST]) > d(p[PIP[f]], p[WRIST]) * 1.15 for f in PIP}
    pinch = d(p[TIP["thumb"]], p[TIP["index"]]) / size < 0.35
    if pinch:
        return "pinch", ext
    if all(ext.values()):
        return "open", ext
    if not any(ext.values()):
        return "fist", ext
    if ext["index"] and not ext["middle"] and not ext["ring"] and not ext["pinky"]:
        return "point", ext
    if ext["index"] and ext["middle"] and not ext["ring"] and not ext["pinky"]:
        return "vee", ext
    if ext["index"] and ext["middle"] and ext["ring"] and not ext["pinky"]:
        return "three", ext
    return "other", ext


def desk_owner(now):
    lease = actions.STATE / "desk.lease"
    try:
        if 0 <= now - lease.stat().st_mtime < 0.30:
            owner = lease.read_text()
            if len(owner) == 32 and all(c in "0123456789abcdef" for c in owner):
                return owner
    except OSError:
        pass
    return ""


class Classifier:
    desk = ""
    captured = 0.0
    wait_release = False
    def __init__(self, mirror: bool = True, live: bool = True):
        self.mirror = mirror          # user-right == image-left
        self.live = live
        self.pose = ""
        self.pose_since = 0.0
        self.pose_anchor = None
        self.trail: list[tuple[float, float]] = []
        self.three_trail: list[tuple[float, float]] = []
        self.pinch = None
        self.last_fire = 0.0
        self.cursor = None
        self.scroll_y = None
        self.last_move = 0.0
        self.last_action = ""
        self.screen = None
        self.size = None
        self.raw_last, self.raw_n = "", 0
        self.body = None             # pose landmarks (normalized), set by the tracker per frame
        self.finger = None
        self.last_cursor = None
        self.arm_progress = 0.0      # 0..1 while holding raised open palm to arm

    def ux(self, x: float) -> float:
        return 1 - x if self.mirror else x

    def fire(self, at: float, gesture: str, command: str, source: str, t_frame: float, cooldown: float = 0.7):
        if at - self.last_fire < cooldown:
            return None
        self.last_fire = at
        self.trail = []
        self.three_trail = []
        rec = actions.dispatch(command, gesture=gesture, source=source, live=self.live, t_frame=t_frame)
        self.last_action = f"{time.strftime('%H:%M:%S')} {gesture} -> {command}: {rec.get('result')}"
        return rec

    def push(self, hands: list, at: float, source: str = "camera", t_frame: float | None = None):
        t_frame = t_frame or time.time()
        self.captured = t_frame if source == "camera" else 0
        self.desk = desk_owner(time.time()) if source == "camera" and self.live else ""
        if not hands:
            # Tracking loss is not a pinch release. Wait for a visible release.
            self.pinch = None; self.trail = []; self.three_trail = []; self.pose = ""; self.scroll_y = None
            self.raw_last, self.raw_n = "", 0
            self.arm_progress = 0.0
            return None
        # largest hand
        p = max(hands, key=lambda h: d(h[WRIST], h[MIDDLE_MCP]))
        raw, _ = pose_of(p)
        # debounce: a pose only counts after 3 consecutive frames (~100 ms), so detector jitter
        # (eating, scratching, a half-seen hand) can't flip open/pinch/point and fire actions
        self.raw_n = self.raw_n + 1 if raw == self.raw_last else 1
        self.raw_last = raw
        pose = raw if self.raw_n >= 3 else (self.pose or "other")
        if pose != self.pose:
            self.pose, self.pose_since, self.pose_anchor = pose, at, (p[WRIST][0], p[WRIST][1])
        held = at - self.pose_since
        # every distance threshold is in hand-size units (wrist->middle knuckle), so gestures
        # mean the same thing at arm's length (size ~0.1 of the frame) and from the couch (~0.03)
        hs = d(p[WRIST], p[MIDDLE_MCP]) or 0.05
        self.size = hs if not getattr(self, "size", None) else self.size * 0.8 + hs * 0.2
        u = self.size
        still = d(p[WRIST], self.pose_anchor) < 0.5 * u if self.pose_anchor else False
        is_armed, _ = actions.armed()

        # arming / disarming (work whether armed or not; KILL blocks arming inside actions.arm)
        # raised = wrist above both shoulders when the body is visible (deliberate "hand up")
        raised = True
        if self.body:
            raised = p[WRIST][1] < min(self.body[11][1], self.body[12][1])
        if pose == "open" and still and raised and not is_armed and held >= 0:
            self.arm_progress = min(1.0, max(0.0, held / 0.8))
        else:
            self.arm_progress = 0.0
        if pose == "open" and still and raised and held >= 0.8 and not is_armed:
            actions.arm()
            self.pose_since = at + 10   # don't re-trigger until the pose changes
            self.arm_progress = 0.0
            self.last_action = f"{time.strftime('%H:%M:%S')} ARMED"
            actions.log({"src": source, "gesture": "open_hold", "command": "arm", "result": "armed" if actions.armed()[0] else "blocked (kill)"})
            return "arm"
        if pose == "fist" and held >= 0.7 and is_armed:
            actions.disarm()
            self.pose_since = at + 10
            self.last_action = f"{time.strftime('%H:%M:%S')} DISARMED"
            actions.log({"src": source, "gesture": "fist_hold", "command": "disarm", "result": "disarmed"})
            return "disarm"
        if self.desk or not is_armed or self.wait_release:
            # A pinch begun in the desk must never end as a native click.
            self.wait_release = pose == "pinch" or any(pose_of(h)[0] == "pinch" for h in hands)
            self.cursor = self.scroll_y = self.finger = None
            self.pinch = None; self.trail = []; self.three_trail = []
            return None

        # pinch: drag -> move window in rift (4-way), tap -> click
        if pose == "pinch":
            if not self.pinch:
                self.pinch = {"x": self.ux(p[TIP["index"]][0]), "y": p[TIP["index"]][1], "at": at}
            return None
        if self.pinch:
            pz, self.pinch = self.pinch, None
            dx, dy = self.ux(p[TIP["index"]][0]) - pz["x"], p[TIP["index"]][1] - pz["y"]
            dur = at - pz["at"]
            if max(abs(dx), abs(dy)) > 1.3 * u:
                if abs(dx) >= abs(dy):
                    direction = "right" if dx > 0 else "left"
                else:
                    direction = "down" if dy > 0 else "up"
                return self.fire(at, f"pinch_drag_{direction}", f"window move {direction}", source, t_frame)
            if max(abs(dx), abs(dy)) < 0.4 * u and 0.05 < dur < 0.6:
                return self.fire(at, "pinch_tap", "click", source, t_frame, cooldown=0.35)
            return None

        # three-finger swipe: user swipes left -> next window/app, right -> previous window/app
        if pose == "three":
            self.three_trail.append((at, self.ux(p[WRIST][0])))
            self.three_trail = [s for s in self.three_trail if at - s[0] <= 0.45]
            if len(self.three_trail) >= 3:
                dx = self.three_trail[-1][1] - self.three_trail[0][1]
                if abs(dx) > 1.8 * u:
                    return self.fire(at, f"three_swipe_{'left' if dx < 0 else 'right'}", "window next" if dx < 0 else "window prev", source, t_frame)
        else:
            self.three_trail = []

        # open-palm swipe: user swipes left -> next tab, right -> previous tab
        if pose == "open":
            self.trail.append((at, self.ux(p[WRIST][0])))
            self.trail = [s for s in self.trail if at - s[0] <= 0.45]
            if len(self.trail) >= 3:
                dx = self.trail[-1][1] - self.trail[0][1]
                if abs(dx) > 2.0 * u:
                    return self.fire(at, f"swipe_{'left' if dx < 0 else 'right'}", "tab next" if dx < 0 else "tab prev", source, t_frame)
        else:
            self.trail = []

        # point: relative air-mouse. Fingertip travel of 5 hand-sizes spans the screen width;
        # the cursor starts from wherever it is when pointing begins. Smoothed (EMA).
        if pose == "point":
            if self.screen is None:
                st = actions.exec_status()
                self.screen = (st.get("screen") or {"w": 1920, "h": 1080})
            fx, fy = self.ux(p[TIP["index"]][0]), p[TIP["index"]][1]
            if self.cursor is None:
                self.cursor = (self.screen["w"] / 2, self.screen["h"] / 2) if self.last_cursor is None else self.last_cursor
                self.finger = (fx, fy)
            gain = self.screen["w"] / (5 * u)
            tx = min(max(self.cursor[0] + (fx - self.finger[0]) * gain, 0), self.screen["w"] - 1)
            ty = min(max(self.cursor[1] + (fy - self.finger[1]) * gain, 0), self.screen["h"] - 1)
            self.finger = (fx, fy)
            self.cursor = (self.cursor[0] * 0.5 + tx * 0.5, self.cursor[1] * 0.5 + ty * 0.5)
            self.last_cursor = self.cursor
            if at - self.last_move > 1 / 30:
                self.last_move = at
                actions.dispatch(f"move {self.cursor[0]:.0f} {self.cursor[1]:.0f}", gesture="point", source=source, live=self.live)
            return None
        self.cursor = None

        # vee: scroll with vertical hand motion
        if pose == "vee":
            y = (p[TIP["index"]][1] + p[TIP["middle"]][1]) / 2
            if self.scroll_y is not None:
                dy = y - self.scroll_y
                if abs(dy) > 0.1 * u:
                    self.scroll_y = y
                    self.last_fire = at
                    return actions.dispatch(f"scroll {-dy / u * 250:.0f}", gesture="vee_scroll", source=source, live=self.live, t_frame=t_frame)
            else:
                self.scroll_y = y
            return None
        self.scroll_y = None
        return None


# ------------------------------------------------------------------ camera + model

class Tracker:
    def __init__(self, url: str, model: str, live: bool, mirror: bool):
        self.url, self.model, self.live = url, model, live
        self.cls = Classifier(mirror=mirror, live=live)
        self.lock = threading.Lock()
        self.hands: list = []
        self.fps = 0.0
        self.cam_state = "starting"
        self.frames = 0
        self.replaying = False
        self.pose_model = os.environ.get("JARVIS_POSE_MODEL", "/Volumes/storage/agents/tek/jarvis-wm/pose_landmarker_lite.task")
        self.body = None
        self.via = "none"

    def run(self):
        import mediapipe as mp
        import numpy as np
        from PIL import Image
        import io
        opts = mp.tasks.vision.HandLandmarkerOptions(
            base_options=mp.tasks.BaseOptions(model_asset_path=self.model),
            running_mode=mp.tasks.vision.RunningMode.VIDEO, num_hands=2,
            min_hand_detection_confidence=0.5, min_hand_presence_confidence=0.5, min_tracking_confidence=0.5)
        lm = mp.tasks.vision.HandLandmarker.create_from_options(opts)
        # From the couch (~3 m) hands are ~30 px in a 1280x720 frame: too small for the palm
        # detector. Body pose finds the wrists; the hand model then runs on a zoomed wrist crop.
        crop_lm = mp.tasks.vision.HandLandmarker.create_from_options(mp.tasks.vision.HandLandmarkerOptions(
            base_options=mp.tasks.BaseOptions(model_asset_path=self.model),
            running_mode=mp.tasks.vision.RunningMode.IMAGE, num_hands=1,
            min_hand_detection_confidence=0.4, min_hand_presence_confidence=0.4))
        pose_lm = None
        if Path(self.pose_model).is_file():
            pose_lm = mp.tasks.vision.PoseLandmarker.create_from_options(mp.tasks.vision.PoseLandmarkerOptions(
                base_options=mp.tasks.BaseOptions(model_asset_path=self.pose_model),
                running_mode=mp.tasks.vision.RunningMode.VIDEO, num_poses=1))

        def body_of(small, ts):
            if pose_lm is None:
                return None
            pr = pose_lm.detect_for_video(mp.Image(image_format=mp.ImageFormat.SRGB, data=np.asarray(small)), ts)
            return pr.pose_landmarks[0] if pr.pose_landmarks else None

        def crop_hands(full, pl):
            """Pose wrists -> zoomed crops -> hand landmarks in full-frame normalized coords."""
            if pl is None:
                return []
            W, H = full.size
            out = []
            for el_i, wr_i in ((13, 15), (14, 16)):       # left/right elbow -> wrist
                el, wr = pl[el_i], pl[wr_i]
                if (getattr(wr, "visibility", 1) or 0) < 0.3:
                    continue
                ex, ey, wx, wy = el.x * W, el.y * H, wr.x * W, wr.y * H
                forearm = max(math.hypot(wx - ex, wy - ey), 20.0)
                cx, cy = wx + (wx - ex) * 0.45, wy + (wy - ey) * 0.45   # hand sits past the wrist
                side = max(forearm * 1.6, 72.0)
                x0, y0 = int(max(cx - side / 2, 0)), int(max(cy - side / 2, 0))
                x1, y1 = int(min(cx + side / 2, W)), int(min(cy + side / 2, H))
                if x1 - x0 < 24 or y1 - y0 < 24:
                    continue
                crop = full.crop((x0, y0, x1, y1)).resize((256, 256))
                hr = crop_lm.detect(mp.Image(image_format=mp.ImageFormat.SRGB, data=np.asarray(crop)))
                for h in (hr.hand_landmarks or []):
                    out.append([[(x0 + q.x * (x1 - x0)) / W, (y0 + q.y * (y1 - y0)) / H, q.z] for q in h])
            return out

        last_ts = 0
        win: list[float] = []
        while True:
            try:
                u = self.url.split("//", 1)[1]
                hostport, _, path = u.partition("/")
                host, _, port = hostport.partition(":")
                c = http.client.HTTPConnection(host, int(port or 80), timeout=5)
                c.request("GET", "/" + path)
                r = c.getresponse()
                self.cam_state = "streaming"
                buf = b""
                while True:
                    chunk = r.read1(65536)
                    if not chunk:
                        raise ConnectionError("camera stream closed")
                    buf += chunk
                    e = buf.rfind(b"\xff\xd9")
                    if e < 0:
                        continue
                    s = buf.rfind(b"\xff\xd8", 0, e)
                    if s < 0:
                        buf = buf[e + 2:]; continue
                    jpg, buf = buf[s:e + 2], buf[e + 2:]    # newest complete frame only (drop backlog)
                    t_frame = time.time()
                    full = Image.open(io.BytesIO(jpg)).convert("RGB")
                    img = full.resize((640, int(full.height * 640 / full.width))) if full.width > 640 else full
                    ts = max(int(t_frame * 1000), last_ts + 1); last_ts = ts
                    res = lm.detect_for_video(mp.Image(image_format=mp.ImageFormat.SRGB, data=np.asarray(img)), ts)
                    hands = [[[q.x, q.y, q.z] for q in h] for h in (res.hand_landmarks or [])]
                    pl = body_of(img, ts)
                    self.body = [[round(q.x, 4), round(q.y, 4)] for q in pl] if pl else None
                    self.via = "full"
                    if not hands:
                        hands = crop_hands(full, pl)
                        self.via = "pose-crop" if hands else ("pose" if self.body else "none")
                    now = time.time()
                    win = [x for x in win if now - x < 2] + [now]
                    with self.lock:
                        self.fps = len(win) / 2
                        self.frames += 1
                        if not self.replaying:      # a replay owns the classifier while it runs
                            self.hands = hands
                            self.cls.body = self.body
                            self.cls.push(hands, now, "camera", t_frame)
            except Exception as exc:  # noqa: BLE001
                self.cam_state = f"retrying: {type(exc).__name__}: {str(exc)[:60]}"
                with self.lock:
                    self.hands = []
                    self.cls.push([], time.time())
                time.sleep(1.0)

    def replay(self, frames: list[dict]) -> list:
        out = []
        self.replaying = True
        live_cls = self.cls
        self.cls = Classifier(mirror=live_cls.mirror, live=live_cls.live)   # replay never inherits camera state
        try:
            for f in frames:
                time.sleep(max(0.0, f.get("dt", 33)) / 1000)
                with self.lock:
                    self.hands = [f["points"]] if f.get("points") else []
                    self.cls.body = None   # replay frames carry hands only
                    r = self.cls.push(self.hands, time.time(), "replay", time.time())
                if r:
                    out.append(r)
        finally:
            with self.lock:
                live_cls.last_action = self.cls.last_action or live_cls.last_action
                self.cls = live_cls
            self.replaying = False
        return out


TRK: Tracker | None = None


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):  # noqa: D401
        pass

    def _send(self, code: int, obj):
        b = json.dumps(obj).encode()
        self.send_response(code); self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(b))); self.end_headers(); self.wfile.write(b)

    def do_GET(self):  # noqa: N802
        if self.path.split("?")[0] != "/state":
            return self._send(404, {})
        ok, why = actions.armed()
        with TRK.lock:
            pz = TRK.cls.pinch
            owner = TRK.cls.desk if ok and not TRK.replaying else ""
            self._send(200, {"armed": ok, "state": why, "armed_left": round(actions.arm_left(), 1),
                             "arm_progress": round(TRK.cls.arm_progress, 3),
                             "pinch_origin": [round(pz["x"], 4), round(pz["y"], 4)] if pz else None,
                             "hand_size": round(TRK.cls.size or 0.08, 4),
                             "mirror": TRK.cls.mirror,
                             "kill": actions.jarvisctl.KILL.exists(), "pose": TRK.cls.pose, "fps": round(TRK.fps, 1),
                             "camera": TRK.cam_state, "frames": TRK.frames,
                             "desk": owner, "captured": TRK.cls.captured,
                             "points": TRK.hands if owner else [],
                             "hands": [] if owner else [[[round(v, 4) for v in pt[:2]] for pt in h] for h in TRK.hands],
                             "last_action": TRK.cls.last_action, "live": TRK.live, "via": TRK.via,
                             "body_seen": TRK.body is not None})

    def do_POST(self):  # noqa: N802
        n = int(self.headers.get("content-length", 0) or 0)
        try:
            o = json.loads(self.rfile.read(n) or b"{}")
        except ValueError:
            return self._send(400, {})
        if self.path != "/replay" or o.get("token") != actions._token():
            return self._send(401 if self.path == "/replay" else 404, {"ok": False})
        self._send(200, {"ok": True, "results": TRK.replay(o.get("frames", []))})


def main():
    global TRK
    ap = argparse.ArgumentParser()
    ap.add_argument("--camera", default=os.environ.get("JARVIS_CAMERA", "http://127.0.0.1:18790/s22"))
    ap.add_argument("--model", default=os.environ.get("JARVIS_HAND_MODEL", "/Volumes/storage/agents/tek/jarvis-wm/hand_landmarker.task"))
    ap.add_argument("--port", type=int, default=18791)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--no-mirror", action="store_true")
    ap.add_argument("--no-camera", action="store_true", help="replay-only (tests)")
    a = ap.parse_args()
    TRK = Tracker(a.camera, a.model, live=not a.dry_run, mirror=not a.no_mirror)
    if not a.no_camera:
        threading.Thread(target=TRK.run, daemon=True).start()
    ThreadingHTTPServer(("127.0.0.1", a.port), H).serve_forever()


if __name__ == "__main__":
    main()
