#!/usr/bin/env bash
set -euo pipefail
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
EOF
cp "$ROOT/LICENSE" "$STAGE/usr/share/doc/vectorzero/copyright"
INSTALLED_SIZE=$(du -sk "$STAGE/usr" | cut -f1)
cat > "$STAGE/DEBIAN/control" << EOF
Package: vectorzero
Version: $VERSION
Section: science
Priority: optional
Architecture: $ARCH
Installed-Size: $INSTALLED_SIZE
Maintainer: VectorZero contributors <noreply@users.noreply.github.com>
Depends: libc6
Description: Offline-first desktop geospatial object detection
 VectorZero (V0-GIS) local ONNX detection with Qt map workspace. GPL-3.0-or-later.
EOF
dpkg-deb --build "$STAGE" "$ROOT/dist/VectorZero-${VERSION}-linux-${ARCH}.deb"
echo "Wrote dist/VectorZero-${VERSION}-linux-${ARCH}.deb"
