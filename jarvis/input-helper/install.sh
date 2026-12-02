#!/bin/bash
# Build, sign, install the LaunchAgent and (re)load it. No sudo. Run from the Studio.
# Undo: launchctl bootout gui/$(id -u)/com.kvn.jarvis-input; rm ~/Library/LaunchAgents/com.kvn.jarvis-input.plist
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
bin=/Users/kvn/workspace/sandbox/repos/rift/bin-local/jarvis-input
bash "$here/build.sh" "$bin"
mkdir -p ~/.local/state/jarvis-wm
chmod 700 ~/.local/state/jarvis-wm
cp "$here/com.kvn.jarvis-input.plist" ~/Library/LaunchAgents/com.kvn.jarvis-input.plist
plutil -lint ~/Library/LaunchAgents/com.kvn.jarvis-input.plist
launchctl bootout "gui/$(id -u)/com.kvn.jarvis-input" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" ~/Library/LaunchAgents/com.kvn.jarvis-input.plist
sleep 1
launchctl print "gui/$(id -u)/com.kvn.jarvis-input" | grep -E 'state|pid|last exit'
shasum -a 256 "$bin"
codesign -dv -r- "$bin" 2>&1
