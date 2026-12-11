#!/usr/bin/env bash
# Builds dist/VectorZero-<version>-linux-<arch>.AppImage from dist/VectorZero/.
# Needs: `appimagetool` on PATH (or APPIMAGETOOL=/path/to/appimagetool).
# In CI (no FUSE) export APPIMAGE_EXTRACT_AND_RUN=1 so appimagetool unpacks itself before running.
set -euo pipefail
# shellcheck source=packaging/linux/lib.sh
. "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
require_dist

ARCH="${ARCH:-$(uname -m)}"
TOOL="${APPIMAGETOOL:-appimagetool}"
command -v "$TOOL" >/dev/null || { echo "appimagetool not found (set APPIMAGETOOL)" >&2; exit 1; }

APPDIR="$ROOT/build/AppDir"
rm -rf "$APPDIR"
install -d "$APPDIR/usr/lib/v0gis"
cp -a "$ROOT/dist/VectorZero/." "$APPDIR/usr/lib/v0gis/"
install -m 755 "$HERE/AppRun" "$APPDIR/AppRun"
install_shared_files "$APPDIR"

# top-level entries appimagetool looks for
ln -sf "usr/share/applications/$APP_ID.desktop" "$APPDIR/$APP_ID.desktop"
cp "$ROOT/assets/icon-512.png" "$APPDIR/$APP_ID.png"
ln -sf "$APP_ID.png" "$APPDIR/.DirIcon"

mkdir -p "$ROOT/dist"
OUT="$ROOT/dist/VectorZero-${VERSION}-linux-${ARCH}.AppImage"
ARCH="$ARCH" "$TOOL" --no-appstream "$APPDIR" "$OUT"
chmod +x "$OUT"
echo "Wrote $OUT"
