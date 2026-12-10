#!/usr/bin/env bash
# Builds dist/VectorZero-<arch>.AppImage from the PyInstaller onedir output.
# Requires: python with requirements.txt + requirements-build.txt installed, and `appimagetool` on PATH.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
APP_ID="org.vectorzero.V0GIS"
ARCH="${ARCH:-$(uname -m)}"
APPDIR="$ROOT/build/AppDir"

command -v appimagetool >/dev/null || { echo "appimagetool not found on PATH" >&2; exit 1; }

cd "$ROOT"
python3 -m PyInstaller --noconfirm --clean packaging/pyinstaller/v0gis.spec

rm -rf "$APPDIR"
mkdir -p "$APPDIR/usr/lib/v0gis" "$APPDIR/usr/share/applications" \
         "$APPDIR/usr/share/metainfo" "$APPDIR/usr/share/icons/hicolor/scalable/apps"
cp -a dist/VectorZero/. "$APPDIR/usr/lib/v0gis/"
install -m 755 packaging/linux/AppRun "$APPDIR/AppRun"
install -m 644 "packaging/linux/$APP_ID.desktop" "$APPDIR/usr/share/applications/$APP_ID.desktop"
install -m 644 "packaging/linux/$APP_ID.metainfo.xml" "$APPDIR/usr/share/metainfo/$APP_ID.metainfo.xml"
install -m 644 "packaging/linux/$APP_ID.svg" "$APPDIR/usr/share/icons/hicolor/scalable/apps/$APP_ID.svg"
ln -sf "usr/share/applications/$APP_ID.desktop" "$APPDIR/$APP_ID.desktop"
ln -sf "usr/share/icons/hicolor/scalable/apps/$APP_ID.svg" "$APPDIR/$APP_ID.svg"

ARCH="$ARCH" appimagetool "$APPDIR" "dist/VectorZero-$ARCH.AppImage"
echo "built dist/VectorZero-$ARCH.AppImage"
