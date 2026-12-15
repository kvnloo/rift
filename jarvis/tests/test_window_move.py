#!/usr/bin/env python3
"""Unit tests for 4-way pinch-drag window movement and 3-finger window focus gestures."""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import actions  # noqa: E402
import jarvisctl  # noqa: E402
import tracker  # noqa: E402


def make_hand(cx: float, cy: float, pose: str, size: float = 0.1) -> list[list[float]]:
    pts = [[cx, cy, 0.0] for _ in range(21)]
    pts[0] = [cx, cy, 0.0]
    pts[9] = [cx, cy - size, 0.0]

    def finger(tip: int, pip: int, dx: float, extended: bool) -> None:
        pts[pip] = [cx + dx, cy - size * 1.1, 0.0]
        pts[tip] = [cx + dx, cy - (size * 1.8 if extended else size * 0.7), 0.0]

    ext_map = {
        "open": (True, True, True, True),
        "fist": (False, False, False, False),
        "point": (True, False, False, False),
        "vee": (True, True, False, False),
        "three": (True, True, True, False),
        "pinch": (True, False, False, False),
    }[pose]
    for (tip, pip, dx), is_ext in zip(
        [(8, 6, -0.02), (12, 10, 0.0), (16, 14, 0.02), (20, 18, 0.04)],
        ext_map,
    ):
        finger(tip, pip, dx, is_ext)
    if pose == "pinch":
        pts[4] = [pts[8][0] + size * 0.1, pts[8][1], 0.0]
    else:
        pts[4] = [cx - size * 0.8, cy - size * 0.3, 0.0]
    return pts


class TestWindowMoveGestures(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.state = Path(self.tmp.name)
        self.patches = [
            mock.patch.object(jarvisctl, "STATE", self.state),
            mock.patch.object(jarvisctl, "ARM", self.state / "armed"),
            mock.patch.object(jarvisctl, "KILL", self.state / "KILL"),
            mock.patch.object(jarvisctl, "LOG", self.state / "actions.jsonl"),
            mock.patch.object(actions, "STATE", self.state),
            mock.patch.object(actions, "LOG", self.state / "actions.jsonl"),
            mock.patch.object(actions, "_rift_down_until", 0.0),
        ]
        for p in self.patches:
            p.start()

    def tearDown(self) -> None:
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def test_pose_recognition(self) -> None:
        for expected in ("pinch", "open", "fist", "point", "vee", "three"):
            got, _ = tracker.pose_of(make_hand(0.5, 0.5, expected))
            self.assertEqual(got, expected)

    def test_pinch_drag_four_directions_dispatches_window_move(self) -> None:
        cases = [
            ("right", -0.25, 0.0),   # mirrored camera: image-left == user-right
            ("left", 0.25, 0.0),
            ("down", 0.0, 0.25),
            ("up", 0.0, -0.25),
        ]
        for direction, dx_img, dy_img in cases:
            with self.subTest(direction=direction):
                actions.arm(30)
                cls = tracker.Classifier(mirror=True, live=False)
                t = 100.0
                for _ in range(4):
                    cls.push([make_hand(0.5, 0.5, "pinch")], t)
                    t += 0.04
                for step in range(1, 5):
                    frac = step / 4.0
                    cls.push([make_hand(0.5 + dx_img * frac, 0.5 + dy_img * frac, "pinch")], t)
                    t += 0.04
                res = None
                for _ in range(4):
                    r = cls.push([make_hand(0.5 + dx_img, 0.5 + dy_img, "open")], t)
                    if r:
                        res = r
                    t += 0.04
                self.assertIsNotNone(res)
                self.assertEqual(res["gesture"], f"pinch_drag_{direction}")
                self.assertEqual(res["command"], f"window move {direction}")

    def test_three_finger_swipe_switches_window_focus(self) -> None:
        actions.arm(30)
        cls = tracker.Classifier(mirror=True, live=False)
        t = 200.0
        res = None
        # user swipes left => image x increases (mirror=True)
        for i in range(8):
            r = cls.push([make_hand(0.35 + i * 0.045, 0.5, "three")], t)
            if r:
                res = r
            t += 0.04
        self.assertIsNotNone(res)
        self.assertEqual(res["gesture"], "three_swipe_left")
        self.assertEqual(res["command"], "window next")

    def test_actions_dispatch_window_move_routes_to_rift_layout_move_node(self) -> None:
        actions.arm(30)
        with mock.patch.object(jarvisctl, "rift", side_effect=[(0, "[]", 1.0), (0, "", 2.0)]) as mock_rift:
            rec = actions.dispatch("window move right", gesture="pinch_drag_right", source="test", live=True)
        self.assertEqual(rec["result"], "ok")
        self.assertEqual(rec["route"], "rift layout move-node")
        self.assertEqual(mock_rift.call_args_list[-1].args, ("execute", "layout", "move-node", "right"))

    def test_actions_dispatch_window_move_blocked_when_killed(self) -> None:
        actions.arm(30)
        jarvisctl.kill()
        rec = actions.dispatch("window move left", gesture="pinch_drag_left", source="test", live=True)
        self.assertIn("blocked", rec["result"])


if __name__ == "__main__":
    unittest.main()
