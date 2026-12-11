# shellcheck disable=SC2034
# shellcheck shell=bash
# Shared helpers for build_deb.sh, build_rpm.sh and build_appimage.sh.
# All of them expect the PyInstaller output in dist/VectorZero/ (run PyInstaller first).

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
APP_ID="org.vectorzero.V0GIS"
HERE="$ROOT/packaging/linux"
HOMEPAGE="https://github.com/xilya0x/VectorZero"

# Version: $VERSION (a tag such as v1.2.3 or 1.2.3-rc1 is fine), else VERSION in main.py.
VERSION="${VERSION:-$(sed -n 's/^VERSION = "\(.*\)"/\1/p' "$ROOT/main.py" | head -n1)}"
VERSION="${VERSION#v}"
RELEASE_DATE="${RELEASE_DATE:-$(date -u +%F)}"

require_dist() {
  if [ ! -x "$ROOT/dist/VectorZero/VectorZero" ]; then
    echo "dist/VectorZero/VectorZero not found. Run: pyinstaller --noconfirm --clean packaging/pyinstaller/v0gis.spec" >&2
    exit 1
  fi
}

# Writes the desktop entry, icons and AppStream metadata for the given root.
#   install_shared_files <dest-root> <usr-prefix-inside-dest>
install_shared_files() {
  local dest="$1"
  install -d "$dest/usr/share/applications" "$dest/usr/share/metainfo" \
    "$dest/usr/share/icons/hicolor/scalable/apps" "$dest/usr/share/icons/hicolor/512x512/apps"
  # the Flatpak recipe launches `v0gis`; native packages and the AppImage launch `vectorzero`
  sed -E 's/^Exec=.*/Exec=vectorzero/' "$HERE/$APP_ID.desktop" > "$dest/usr/share/applications/$APP_ID.desktop"
  sed -E "s#<release version=\"[^\"]*\" date=\"[^\"]*\"/>#<release version=\"$VERSION\" date=\"$RELEASE_DATE\"/>#" \
    "$HERE/$APP_ID.metainfo.xml" > "$dest/usr/share/metainfo/$APP_ID.metainfo.xml"
  install -m 644 "$ROOT/assets/icon.svg" "$dest/usr/share/icons/hicolor/scalable/apps/$APP_ID.svg"
  install -m 644 "$ROOT/assets/icon-512.png" "$dest/usr/share/icons/hicolor/512x512/apps/$APP_ID.png"
  chmod 644 "$dest/usr/share/applications/$APP_ID.desktop" "$dest/usr/share/metainfo/$APP_ID.metainfo.xml"
}

# Command wrappers for deb / rpm: /usr/bin/vectorzero (+ v0gis alias).
install_launchers() {
  local dest="$1"
  install -d "$dest/usr/bin"
  printf '#!/bin/sh\nexec /usr/lib/vectorzero/VectorZero "$@"\n' > "$dest/usr/bin/vectorzero"
  chmod 755 "$dest/usr/bin/vectorzero"
  ln -sf vectorzero "$dest/usr/bin/v0gis"
}
