#!/usr/bin/env bash
set -euo pipefail
# Expects dist/VectorZero/ from PyInstaller onedir
VERSION="${VERSION:-1.0.0}"
ARCH="${ARCH:-amd64}"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
DIST="$ROOT/dist/VectorZero"
STAGE="$ROOT/dist/deb-root"
rm -rf "$STAGE"
mkdir -p "$STAGE/usr/lib/vectorzero" "$STAGE/usr/bin" "$STAGE/usr/share/applications" \
  "$STAGE/usr/share/doc/vectorzero" "$STAGE/DEBIAN"

cp -a "$DIST/." "$STAGE/usr/lib/vectorzero/"
cat > "$STAGE/usr/bin/vectorzero" << 'EOF'
#!/bin/sh
exec /usr/lib/vectorzero/VectorZero "$@"
EOF
chmod 755 "$STAGE/usr/bin/vectorzero"

cat > "$STAGE/usr/share/applications/vectorzero.desktop" << EOF
[Desktop Entry]
Name=VectorZero
Comment=Offline geospatial object detection
Exec=vectorzero
Terminal=false
Type=Application
Categories=Science;Education;Geography;
Keywords=gis;map;detection;satellite;
EOF

cp "$ROOT/LICENSE" "$STAGE/usr/share/doc/vectorzero/copyright"
echo "VectorZero $VERSION" > "$STAGE/usr/share/doc/vectorzero/changelog"
gzip -9n "$STAGE/usr/share/doc/vectorzero/changelog" || true

INSTALLED_SIZE=$(du -sk "$STAGE/usr" | cut -f1)
cat > "$STAGE/DEBIAN/control" << EOF
Package: vectorzero
Version: $VERSION
Section: science
Priority: optional
Architecture: $ARCH
Installed-Size: $INSTALLED_SIZE
Maintainer: VectorZero contributors <noreply@users.noreply.github.com>
Depends: libc6, libgl1, libglib2.0-0, libdbus-1-3, libxkbcommon0, libxkbcommon-x11-0, libxcb-cursor0, libxcb-icccm4, libxcb-image0, libxcb-keysyms1, libxcb-randr0, libxcb-render-util0, libxcb-shape0, libxcb-xinerama0
Description: Offline-first desktop geospatial object detection
 VectorZero (V0-GIS) runs local ONNX detection on satellite/aerial imagery
 with a Qt map workspace. GPL-3.0-or-later.
EOF

dpkg-deb --build "$STAGE" "$ROOT/dist/VectorZero-${VERSION}-linux-${ARCH}.deb"
echo "Wrote dist/VectorZero-${VERSION}-linux-${ARCH}.deb"
