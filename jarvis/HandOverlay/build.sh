#!/bin/bash
# Build ~/Applications/JarvisHandOverlay.app (click-through Vision Pro–style full-screen hand HUD).
# Needs NO macOS Accessibility or Screen Recording permissions.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
app="${JARVIS_HAND_OVERLAY_APP:-$HOME/Applications/JarvisHandOverlay.app}"
mkdir -p "$app/Contents/MacOS"
swiftc -O -o "$app/Contents/MacOS/JarvisHandOverlay" "$here/main.swift" \
  -framework AppKit -framework CoreGraphics -framework Foundation
cat > "$app/Contents/Info.plist" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>CFBundleIdentifier</key><string>com.kvnloo.jarvishandoverlay</string>
  <key>CFBundleName</key><string>JarvisHandOverlay</string>
  <key>CFBundleExecutable</key><string>JarvisHandOverlay</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleShortVersionString</key><string>0.1</string>
  <key>LSUIElement</key><true/>
  <key>NSAppTransportSecurity</key><dict><key>NSAllowsLocalNetworking</key><true/></dict>
</dict></plist>
PLIST
codesign --force --sign - --identifier com.kvnloo.jarvishandoverlay "$app"
echo "built $app"
