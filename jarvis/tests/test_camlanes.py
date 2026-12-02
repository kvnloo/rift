#!/usr/bin/env python3
"""Isolated fault cases for camlanes: a fake adb/dns-sd, no phone, no camhub, no live feed touched.

    python3 jarvis/tests/test_camlanes.py
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ["CAMLANES_STATE"] = tempfile.mkdtemp(prefix="camlanes-test-")
import camlanes as cl  # noqa: E402

LABEL = "droidcam-s22-jarvis"
GOOD_FLAGS_INFO = "FLAG_TRUSTED, FLAG_OWN_DISPLAY_GROUP, FLAG_ALWAYS_UNLOCKED, FLAG_OWN_FOCUS"


def display_dump(did=37, state="ON", steal=True, label=LABEL):
    dev = f'DisplayDeviceInfo{{"{label}": uniqueId="virtual:x", FLAG_OWN_FOCUS' + (", FLAG_STEAL_TOP_FOCUS_DISABLED" if steal else "") + "}"
    info = f'mBaseDisplayInfo=DisplayInfo{{"{label}", displayId {did}, {GOOD_FLAGS_INFO}, real 1080 x 2340, state {state}, type VIRTUAL}}'
    return 'DisplayInfo{"Built-in Screen", displayId 0, FLAG_SECURE, state ON}\n' + dev + "\n" + info + "\n"


ACT_BEFORE = "Display #0 (activities)\n  topResumedActivity=ActivityRecord{1 u0 com.owner/.Main t1}\n"
ACT_ON37 = ACT_BEFORE + "Display #37 (activities)\n  topResumedActivity=ActivityRecord{2 u0 com.dev47apps.obsdroidcam/.MainActivity t9}\n"
TCP_NONE = "  sl  local_address rem_address   st\n"
TCP_LISTEN = TCP_NONE + "   0: 00000000000000000000000000000000:128B 00000000000000000000000000000000:0000 0A 0\n"


class FakePhone:
    """Answers the exact adb/dns-sd calls camlanes makes; records every mutating call."""

    def __init__(self, **kw):
        self.serial = kw.get("serial", "RFCTA1RZAQY")
        self.devices = kw.get("devices", ["RFCTA1RZAQY"])
        self.wake = kw.get("wake", "Awake")
        self.focus = kw.get("focus", 0)
        self.disp = kw.get("disp", display_dump())
        self.act_after = kw.get("act_after", ACT_ON37)
        self.forwards = kw.get("forwards", "")
        self.adverts = kw.get("adverts", {})  # instance -> (host, port, serial)
        self.launched = False
        self.calls: list[list[str]] = []

    def sh(self, addr, cmd, timeout=15):
        self.calls.append(["shell", addr, cmd])
        if cmd.startswith("getprop ro.serialno"):
            for inst, (h, p, s) in self.adverts.items():
                if addr == f"{h}:{p}":
                    return s + "\n"
            return self.serial + "\n"
        if "mWakefulness" in cmd:
            return f"  mWakefulness={self.wake}\n"
        if "mTopFocusedDisplayId" in cmd:
            return f"  mTopFocusedDisplayId={self.focus}\n"
        if cmd == "dumpsys activity activities":
            return self.act_after if self.launched else ACT_BEFORE
        if cmd == "dumpsys display":
            return self.disp
        if cmd.startswith("cat /proc/net"):
            return TCP_LISTEN if self.launched else TCP_NONE
        if cmd.startswith("am start"):
            self.launched = True
            return "Starting: Intent"
        return ""

    def run(self, args, timeout=15):
        self.calls.append(list(args))
        if args[1:] == ["devices"]:
            return "List of devices attached\n" + "".join(f"{d}\tdevice\n" for d in self.devices)
        if args[1:3] == ["forward", "--list"]:
            return self.forwards
        if "dns-sd" in args and "-B" in args:
            return "".join(f" 3:00:00.000  Add  2  8 local. _adb-tls-connect._tcp. {i}\n" for i in self.adverts)
        if "dns-sd" in args and "-L" in args:
            h, p, _ = self.adverts[args[args.index("-L") + 1]]
            return f"{args[args.index('-L') + 1]}._adb-tls-connect._tcp.local. can be reached at {h}.:{p} (interface 8)\n"
        if args[1] == "connect":
            self.devices.append(args[2])
            return f"connected to {args[2]}"
        return ""


def install(fake, camhub_state="retrying"):
    cl.sh, cl.run = fake.sh, fake.run
    cl.camhub_lane = lambda name: {"state": camhub_state, "fps": 15.0 if camhub_state.startswith("streaming") else 0}
    cl.time.sleep = lambda s: None


def mutations(fake):
    return [c for c in fake.calls if (c[0] == "shell" and c[2].startswith("am start")) or
            (c[0] != "shell" and len(c) > 1 and c[1] in ("forward", "-s", "connect", "disconnect") and "--list" not in c)]


class FailClosed(unittest.TestCase):
    def go(self, fake, lane="s22", **kw):
        install(fake, **kw)
        cl.start_holder = lambda *a: self.fail("holder must not start")  # display present in these cases
        return cl.recover(lane, dry=False)

    def test_healthy_lane_is_not_touched(self):
        f = FakePhone()
        r = self.go(f, camhub_state="streaming from 127.0.0.1:14757")
        self.assertTrue(r["ok"]) and self.assertEqual(f.calls, [])
        self.assertEqual(f.calls, [])

    def test_wrong_phone_on_usb(self):
        f = FakePhone(serial="SOMEONEELSE")
        r = self.go(f)
        self.assertIn("not attached", r["blocked"]); self.assertEqual(mutations(f), [])

    def test_owner_focus_not_on_display0(self):
        f = FakePhone(focus=5)
        r = self.go(f)
        self.assertIn("owner focus", r["blocked"]); self.assertEqual(mutations(f), [])

    def test_phone_asleep_is_not_woken(self):
        f = FakePhone(wake="Asleep")
        r = self.go(f)
        self.assertIn("not waking", r["blocked"]); self.assertEqual(mutations(f), [])
        self.assertFalse(any("keyevent" in " ".join(c) for c in f.calls))

    def test_label_on_display0(self):
        f = FakePhone(disp=display_dump(did=0))
        self.assertIn("display 0", self.go(f)["blocked"]); self.assertEqual(mutations(f), [])

    def test_display_without_no_steal_flag(self):
        f = FakePhone(disp=display_dump(steal=False))
        self.assertIn("STEAL_TOP_FOCUS_DISABLED", self.go(f)["blocked"]); self.assertEqual(mutations(f), [])

    def test_dozing_display(self):
        f = FakePhone(disp=display_dump(state="DOZE"))
        self.assertIn("DOZE", self.go(f)["blocked"]); self.assertEqual(mutations(f), [])

    def test_app_landing_on_display0_stops_before_forward(self):
        f = FakePhone(act_after=ACT_BEFORE.replace("com.owner/.Main", "com.dev47apps.obsdroidcam/.MainActivity"))
        r = self.go(f)
        self.assertFalse(r["ok"]); self.assertIn("display 0", r["blocked"])
        self.assertFalse(any(c[1:2] == ["-s"] and "forward" in c for c in f.calls if c[0] != "shell"))

    def test_good_path_rebinds_only_own_port(self):
        f = FakePhone(forwards="10.0.0.9:5555 tcp:14757 tcp:4747\nR5CY93G2WNH tcp:14748 tcp:4747\n")
        r = self.go(f, camhub_state="retrying")
        fw = [c for c in f.calls if c[0] != "shell" and "forward" in c and "--list" not in c]
        self.assertEqual(fw, [[cl.ADB, "forward", "--remove", "tcp:14757"],
                              [cl.ADB, "-s", "RFCTA1RZAQY", "forward", "tcp:14757", "tcp:4747"]])
        self.assertFalse(any("--remove-all" in c for c in f.calls))
        self.assertEqual(r["display"]["id"], 37)

    def test_s25_rediscovers_port_and_verifies_serial(self):
        f = FakePhone(devices=["RFCTA1RZAQY"], adverts={"adb-AAA-x": ("tab.local", 38977, "HVA5TTYB"),
                                                        "adb-zzz-y": ("s25.local", 40111, "R5CY93G2WNH")},
                      disp=display_dump(label="droidcam-s25-jarvis"))
        f.serial = "RFCTA1RZAQY"
        install(f)
        log: list = []
        addr = cl.find_transport(cl.LANES["s25"], connect=True, log=log)
        self.assertEqual(addr, "s25.local:40111")
        self.assertIn([cl.ADB, "disconnect", "tab.local:38977"], f.calls)  # wrong phone: own connect undone

    def test_s25_serial_named_advert_tried_first(self):
        f = FakePhone(devices=["RFCTA1RZAQY"], adverts={"adb-AAA-x": ("tab.local", 38977, "HVA5TTYB"),
                                                        "adb-R5CY93G2WNH-q": ("s25.local", 41000, "R5CY93G2WNH")})
        install(f)
        self.assertEqual(cl.find_transport(cl.LANES["s25"], connect=True, log=[]), "s25.local:41000")
        self.assertNotIn([cl.ADB, "connect", "tab.local:38977"], f.calls)

    def test_s25_no_advert_fails_closed(self):
        f = FakePhone(devices=["RFCTA1RZAQY"], adverts={})
        r = self.go(f, lane="s25")
        self.assertIn("wireless debugging off", r["blocked"]); self.assertEqual(mutations(f), [])


class Parsers(unittest.TestCase):
    def test_sections_split_per_display(self):
        s = cl.display_sections(ACT_ON37)
        self.assertEqual(cl.top_resumed(s[0]), "com.owner/.Main")
        self.assertIn("obsdroidcam", s[37]); self.assertNotIn("obsdroidcam", s[0])

    def test_listening_needs_state_0A(self):
        self.assertTrue(cl.listening(TCP_LISTEN))
        self.assertFalse(cl.listening(TCP_LISTEN.replace(" 0A ", " 01 ")))


if __name__ == "__main__":
    unittest.main(verbosity=2)
