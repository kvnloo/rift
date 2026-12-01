#!/bin/bash
# Install the always-on gesture/camera layer as LaunchAgents (KeepAlive + RunAtLoad):
#   com.kvnloo.jarvis.camhub   camhub.py  :18790 (+ alias :14747 -> s22 for the bending game)
#   com.kvnloo.jarvis.cam      JarvisCam.app (pinned camera panels, HUD, kill hotkey, executor :18792)
#   com.kvnloo.jarvis.tracker  tracker.py :18791 (MediaPipe hands -> gestures -> actions)
# Undo: ./uninstall.sh  (also restores the plain adb forward tcp:14747 -> S22 tcp:4747)
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
la="$HOME/Library/LaunchAgents"
logs="$HOME/.local/state/jarvis-wm/logs"
venv=/Volumes/storage/agents/tek/jarvis-wm/venv/bin/python
s22=RFCTA1RZAQY
uid=$(id -u)
labels=(com.kvnloo.jarvis.camhub com.kvnloo.jarvis.cam com.kvnloo.jarvis.tracker)


mkdir -p "$la" "$logs"
plist() { # label, then program args
  local label=$1; shift
  {
    echo '<?xml version="1.0" encoding="UTF-8"?>'
    echo '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">'
    echo '<plist version="1.0"><dict>'
    echo "  <key>Label</key><string>$label</string>"
    echo '  <key>ProgramArguments</key><array>'
    for a in "$@"; do echo "    <string>$a</string>"; done
    echo '  </array>'
    echo '  <key>RunAtLoad</key><true/><key>KeepAlive</key><true/><key>ThrottleInterval</key><integer>5</integer>'
    echo '  <key>ProcessType</key><string>Interactive</string>'
    echo "  <key>EnvironmentVariables</key><dict><key>RIFT_CLI</key><string>$HOME/workspace/repos/rift/bin-local/rift-cli</string><key>PYTHONUNBUFFERED</key><string>1</string></dict>"
    echo "  <key>StandardOutPath</key><string>$logs/$label.log</string><key>StandardErrorPath</key><string>$logs/$label.log</string>"
    echo '</dict></plist>'
  } > "$la/$label.plist"
  plutil -lint "$la/$label.plist" >/dev/null
  if launchctl print "gui/$uid/$label" >/dev/null 2>&1; then launchctl kickstart -k "gui/$uid/$label"
  else launchctl bootstrap "gui/$uid" "$la/$label.plist"; fi
}

# camhub owns the S22's single DroidCam slot via a private forward; the game keeps its URL via the alias.
adb -s $s22 forward tcp:14757 tcp:4747
# If a phone is mounted upside down, add --rotate s25:180 (camhub turns it upright for every reader).
plist com.kvnloo.jarvis.camhub /usr/bin/python3 "$here/camhub.py" --port 18790 --alias 14747:s22
adb -s $s22 forward --remove tcp:14747 2>/dev/null || true
plist com.kvnloo.jarvis.cam "$HOME/Applications/JarvisCam.app/Contents/MacOS/JarvisCam"
plist com.kvnloo.jarvis.tracker "$venv" "$here/tracker.py"
echo installed
