# jarvis: gesture control of the whole Mac, plus pinned phone cameras

Kevin's ask (t_82a65619, 2026-12-01): pin both camera views on screen at all times, and control the
whole computer with gestures. Hand gestures seen by the S22 camera switch Chrome tabs, switch
windows/apps, move the cursor, click and scroll. The S22 and S25 camera views stay pinned on top of
every app and Space. Window control goes through rift (semantic IPC) when rift is running, with a
no-permission app switch as the fallback. Kevin explicitly asked for click and scroll, which need
synthetic input (CGEvent). That supersedes the earlier semantic-only rule from t_4f95b1a9; the
arming, kill-switch and logging guardrails still apply.

| Piece | File | Runs as |
|---|---|---|
| Camera fan-out: one reader per DroidCam phone, many local clients (`:18790/s22`, `/s25`, `/status`); alias `:14747` keeps the bending game's URL | `camhub.py` | LaunchAgent `com.kvnloo.jarvis.camhub` |
| Phone-lane recovery: serial-verified transport (S25 port rediscovered via DNS-SD), owned FocusSafe display, DroidCam via `am start --display N`, the lane's own forward; fails closed, never touches display 0 (`camlanes.py status` / `recover`) | `camlanes.py` | run on demand (no timer) |
| Pinned camera panels (always on top, every Space, draggable, resizable, position remembered), gesture HUD, **kill hotkey Ctrl+Opt+Cmd+K**, input executor `:18792`, `/snapshot` self-capture | `JarvisCam/main.swift` → `~/Applications/JarvisCam.app` | LaunchAgent `com.kvnloo.jarvis.cam` |
| Headless hand tracker (MediaPipe HandLandmarker, the same model as the game's HandSource; PoseLandmarker finds the wrists and zooms in when you're far away) → gestures | `tracker.py` (`:18791/state`, `/replay`) | LaunchAgent `com.kvnloo.jarvis.tracker` |
| Gated dispatcher: ARM/KILL gates, rift then fallback, Chrome tabs by keystroke or CDP, every action logged | `actions.py` → `~/.local/state/jarvis-wm/actions.jsonl` | library |
| rift semantic window pipeline (typed/voice/gesture; tier-0 grammar, then the Jev chooser, failing closed) | `jarvisctl.py` | CLI |
| Loopback bridge for the browser classifier (rift verbs plus the OS verbs above) | `gesture_bridge.py`, `gestures/GestureClassifier.js` | manual |
| Demo with receipts (CDP tab screenshots plus JarvisCam self-capture, no screencapture) | `tests/demo_receipt.py`, `tests/live_demo.py` | manual |
| Older dry-run proofs | `tests/typed_demo.py`, `tests/gesture_replay.mjs`, `tests/gesture_bridge_demo.py` | manual |

## Gestures (from where you sit; the camera faces you)

| Gesture | Action |
|---|---|
| Raise an open palm above your shoulders and hold it still for about 1 s | **ARM** for 20 s (each action re-arms; the panel border turns green) |
| Make a fist and hold for about 1 s | **DISARM** |
| Open-palm swipe left / right | next / previous Chrome tab |
| Pinch, drag right / left, release | next / previous window (rift `window focus right/left`; fallback: next/previous app) |
| Quick pinch and release in place | click at the cursor |
| Point with the index finger | the cursor follows the fingertip (relative, like a trackpad) |
| Index and middle finger (a V) moving up / down | scroll |

Distances are measured in hand sizes, so the same motion works up close and from the couch.
A pose must hold for 3 frames before it counts (debounce).

## Safety

- Nothing acts unless armed, and arming needs the raised, still open palm.
- **Global kill switch:** Ctrl+Opt+Cmd+K toggles it, or use `jarvisctl.py --kill` / `--unkill`. Both use
  `~/.local/state/jarvis-wm/KILL`. While that file exists, arming is refused and the executor rejects every op.
- Losing the hand cancels any pinch in progress.
- The executor binds 127.0.0.1 and requires the token in `~/.local/state/jarvis-wm/input.token` (0600).

## Permissions (only Kevin can grant them)

System Settings → Privacy & Security → **Accessibility**:
- `/Users/kvn/Applications/JarvisCam.app` for cursor, click, scroll and the Ctrl+Tab keystroke in any Chrome.
  Without it, tab switching still works in any Chrome started with `--remote-debugging-port` 9222 or 9333,
  and window/app switching works with no permission.
- `/Users/kvn/workspace/sandbox/repos/rift/bin-local/rift` for rift window focus and move.

JarvisCam is ad-hoc signed. After a rebuild (`JarvisCam/build.sh`), toggle it off and on once in that pane.

## Install / undo

    jarvis/JarvisCam/build.sh && jarvis/install.sh
    jarvis/uninstall.sh     # removes the agents and gives the S22 back to the game (adb forward tcp:14747)

Possible later input: Muse EEG (focus/attention) as an arming or mode signal. Not built.
