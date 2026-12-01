#!/bin/bash
# Build ~/Applications/JarvisCam.app (ad-hoc signed). NOTE: an Accessibility grant is tied to the
# signature; rebuilding after Kevin grants it means toggling JarvisCam off/on in that pane once.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
app="${JARVISCAM_APP:-$HOME/Applications/JarvisCam.app}"
mkdir -p "$app/Contents/MacOS"
swiftc -O -o "$app/Contents/MacOS/JarvisCam" "$here/main.swift" \
  -framework AppKit -framework ApplicationServices -framework Carbon -framework Network -framework WebKit
cat > "$app/Contents/Info.plist" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>CFBundleIdentifier</key><string>com.kvnloo.jarviscam</string>
  <key>CFBundleName</key><string>JarvisCam</string>
  <key>CFBundleExecutable</key><string>JarvisCam</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleShortVersionString</key><string>0.1</string>
  <key>LSUIElement</key><true/>
  <key>NSAppTransportSecurity</key><dict><key>NSAllowsLocalNetworking</key><true/></dict>
</dict></plist>
PLIST
codesign --force --sign - --identifier com.kvnloo.jarviscam "$app"
echo "built $app"
