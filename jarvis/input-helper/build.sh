#!/bin/bash
# Build + ad-hoc sign jarvis-input with a stable identifier.
# usage: build.sh [OUT]   (default OUT: <repo>/bin-local/jarvis-input)
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
out="${1:-$here/../../bin-local/jarvis-input}"
mkdir -p "$(dirname "$out")"
swiftc -O -swift-version 5 -o "$out" "$here/main.swift"
# Identifier-only designated requirement: the default ad-hoc DR is the cdhash, which changes on
# every rebuild and silently drops the Accessibility grant. With this DR a rebuilt binary at the
# same path keeps the grant. (No signer is bound; see README.)
codesign -s - -i com.kvn.jarvis-input -r='designated => identifier "com.kvn.jarvis-input"' -f "$out"
echo "built $out"
