#!/usr/bin/env bash
# Builds dist/VectorZero-<version>-linux-amd64.deb from dist/VectorZero/.
# Needs: dpkg-deb (package dpkg-dev), fakeroot optional.
set -euo pipefail
# shellcheck source=packaging/linux/lib.sh
. "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
require_dist

ARCH="${ARCH:-amd64}"
DEB_VERSION="${VERSION/-/\~}"          # 1.0.0-rc1 -> 1.0.0~rc1 (sorts before 1.0.0)
STAGE="$ROOT/build/deb-root"
OUT="$ROOT/dist/VectorZero-${VERSION}-linux-${ARCH}.deb"

rm -rf "$STAGE"
install -d "$STAGE/usr/lib/vectorzero" "$STAGE/usr/share/doc/vectorzero" "$STAGE/DEBIAN"
cp -a "$ROOT/dist/VectorZero/." "$STAGE/usr/lib/vectorzero/"
install_launchers "$STAGE"
install_shared_files "$STAGE"

cat > "$STAGE/usr/share/doc/vectorzero/copyright" <<COPY
Format: https://www.debian.org/doc/packaging-manuals/copyright-format/1.0/
Upstream-Name: VectorZero
Source: $HOMEPAGE

Files: *
Copyright: 2026 VectorZero contributors
License: GPL-3.0-or-later
 This program is free software: you can redistribute it and/or modify it under
 the terms of the GNU General Public License as published by the Free Software
 Foundation, either version 3 of the License, or (at your option) any later
 version. On Debian systems the full text is in /usr/share/common-licenses/GPL-3.
COPY
printf 'vectorzero (%s) stable; urgency=medium\n\n  * Release %s. See %s/releases\n\n -- VectorZero contributors <noreply@users.noreply.github.com>  %s\n' \
  "$DEB_VERSION" "$VERSION" "$HOMEPAGE" "$(date -uR)" | gzip -9n > "$STAGE/usr/share/doc/vectorzero/changelog.gz"

# normalise permissions: directories 755, regular files 644 unless already executable
find "$STAGE" -type d -exec chmod 755 {} +
find "$STAGE" -type f ! -perm -u+x -exec chmod 644 {} +

INSTALLED_SIZE=$(du -sk "$STAGE/usr" | cut -f1)
cat > "$STAGE/DEBIAN/control" <<CTRL
Package: vectorzero
Version: $DEB_VERSION
Section: science
Priority: optional
Architecture: $ARCH
Installed-Size: $INSTALLED_SIZE
Maintainer: VectorZero contributors <noreply@users.noreply.github.com>
Homepage: $HOMEPAGE
Depends: libc6, libgl1, libegl1, libopengl0, libglib2.0-0 | libglib2.0-0t64, libdbus-1-3, libfontconfig1, libxkbcommon0, libxkbcommon-x11-0, libxcb-cursor0, libxcb-icccm4, libxcb-image0, libxcb-keysyms1, libxcb-randr0, libxcb-render-util0, libxcb-shape0, libxcb-xinerama0
Description: Offline-first desktop geospatial object detection
 VectorZero (V0-GIS) runs local ONNX object detection on satellite and aerial
 imagery with a Qt map workspace: multi-model scan, change detection, depth
 estimates and GeoJSON / KML / HTML exports. Core detection needs no account
 and no server. Licensed under GPL-3.0-or-later.
CTRL

mkdir -p "$ROOT/dist"
dpkg-deb --root-owner-group -Zxz -z6 --build "$STAGE" "$OUT"
echo "Wrote $OUT"
