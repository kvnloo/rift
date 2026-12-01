#!/bin/bash
# Remove the jarvis LaunchAgents and give the S22's camera back to the bending game directly.
set -u
uid=$(id -u)
for l in com.kvnloo.jarvis.tracker com.kvnloo.jarvis.cam com.kvnloo.jarvis.camhub; do
  launchctl bootout "gui/$uid/$l" 2>/dev/null; rm -f "$HOME/Library/LaunchAgents/$l.plist"
done
adb -s RFCTA1RZAQY forward --remove tcp:14757 2>/dev/null
adb -s RFCTA1RZAQY forward tcp:14747 tcp:4747
echo uninstalled
