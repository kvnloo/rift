#!/bin/bash
# Build, sign, install the LaunchAgent and (re)load it. No sudo.
# Paths come from the environment or a gitignored .env.local at the repo root:
#   JARVIS_INPUT_BIN  where the signed helper binary lives (default ~/.local/share/jarvis-wm/bin/jarvis-input)
#   JARVIS_WM_STATE   state dir for the socket and logs   (default ~/.local/state/jarvis-wm)
# Undo: launchctl bootout gui/$(id -u)/com.kvn.jarvis-input; rm ~/Library/LaunchAgents/com.kvn.jarvis-input.plist
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
root="$(cd "$here/../.." && pwd)"
# Real environment variables win over .env.local.
_in_bin="${JARVIS_INPUT_BIN:-}"; _in_state="${JARVIS_WM_STATE:-}"
if [ -f "$root/.env.local" ]; then set -a; . "$root/.env.local"; set +a; fi
bin="${_in_bin:-${JARVIS_INPUT_BIN:-$HOME/.local/share/jarvis-wm/bin/jarvis-input}}"
state="${_in_state:-${JARVIS_WM_STATE:-$HOME/.local/state/jarvis-wm}}"
agent="$HOME/Library/LaunchAgents/com.kvn.jarvis-input.plist"
mkdir -p "$(dirname "$bin")" "$state" "$HOME/Library/LaunchAgents"
bash "$here/build.sh" "$bin"
chmod 700 "$state"
# launchd plists cannot read env vars, so render the template with the resolved paths.
sed -e "s#@JARVIS_INPUT_BIN@#$bin#g" -e "s#@JARVIS_WM_STATE@#$state#g" \
  "$here/com.kvn.jarvis-input.plist.template" > "$agent"
plutil -lint "$agent"
launchctl bootout "gui/$(id -u)/com.kvn.jarvis-input" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$agent"
sleep 1
launchctl print "gui/$(id -u)/com.kvn.jarvis-input" | grep -E 'state|pid|last exit'
shasum -a 256 "$bin"
codesign -dv -r- "$bin" 2>&1
