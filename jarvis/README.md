# jarvis: semantic window control over rift

Typed, voice and hand-gesture intents become **semantic rift commands** (`rift-cli execute ...`, Mach IPC). It never
synthesizes mouse or keyboard input. The shape mirrors z0live's phone stack (`desktop/z0live_desktop/phone_control.py`):
a deterministic tier-0 grammar over the live window list, then Jev's action chooser (hermes-jev `jevkit`) choosing only
among windows rift listed. Both fail closed, and if neither is confident the owner is asked.

| Piece | File |
|---|---|
| Pipeline, safety, latency log | `jarvisctl.py` |
| Gesture classifier for the Avatar game's `HandSource` frames (pinch-drag, open-palm swipe, point) | `gestures/GestureClassifier.js` |
| Loopback bridge, browser to pipeline (fixed gesture vocabulary) | `gesture_bridge.py` |
| Proofs (dry-run) | `tests/typed_demo.py`, `tests/gesture_replay.mjs`, `tests/gesture_bridge_demo.py` |

Safety (poteto, card t_4f95b1a9):
- Dry-run is the default. Live needs `--live` **and** `jarvisctl.py --arm SECONDS`.
- `jarvisctl.py --kill` is the global kill switch: the `KILL` file blocks everything until `--unkill`.
- Gestures can only emit `focus <dir>` / `move window <dir>`.
- When tracking is lost mid-pinch, the grab is cancelled.
- Everything is logged with per-stage latency to `~/.local/state/jarvis-wm/actions.jsonl`.

Running rift live needs macOS Accessibility for the rift binary. Grant it yourself in System Settings: Privacy &
Security > Accessibility. Nothing here requests or grants it.

Possible later input: Muse EEG (focus/attention) as an arming or mode signal. Not built.
