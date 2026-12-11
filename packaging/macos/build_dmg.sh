#!/usr/bin/env bash
# Builds dist/VectorZero-<version>-macos-<arch>.dmg from dist/VectorZero.app (PyInstaller output on macOS).
# The app is ad-hoc signed only (no Apple Developer ID), so Gatekeeper asks the user to confirm the first launch.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
VERSION="${VERSION:-$(sed -n 's/^VERSION = "\(.*\)"/\1/p' "$ROOT/main.py" | head -n1)}"
VERSION="${VERSION#v}"
ARCH="${ARCH:-$(uname -m)}"
APP="$ROOT/dist/VectorZero.app"
[ -d "$APP" ] || { echo "dist/VectorZero.app not found" >&2; exit 1; }

codesign --force --deep --sign - "$APP"

STAGE="$ROOT/build/dmg"
rm -rf "$STAGE"
mkdir -p "$STAGE"
cp -R "$APP" "$STAGE/"
ln -s /Applications "$STAGE/Applications"
cp "$ROOT/LICENSE" "$STAGE/LICENSE"

OUT="$ROOT/dist/VectorZero-${VERSION}-macos-${ARCH}.dmg"
hdiutil create -volname "VectorZero $VERSION" -srcfolder "$STAGE" -ov -format UDZO "$OUT"
echo "Wrote $OUT"
