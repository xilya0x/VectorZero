#!/usr/bin/env bash
# Builds dist/VectorZero-<version>-linux-x86_64.rpm from dist/VectorZero/.
# Needs: rpmbuild (package `rpm` on Debian/Ubuntu, `rpm-build` on Fedora).
set -euo pipefail
# shellcheck source=packaging/linux/lib.sh
. "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
require_dist
command -v rpmbuild >/dev/null || { echo "rpmbuild not found" >&2; exit 1; }

# RPM versions cannot contain '-': 1.0.0-rc1 -> Version 1.0.0, Release 0.rc1 (sorts before 1.0.0-1)
RPM_VERSION="${VERSION%%-*}"
if [ "$VERSION" = "$RPM_VERSION" ]; then RPM_RELEASE="1"; else RPM_RELEASE="0.$(printf '%s' "${VERSION#*-}" | tr '-' '.')"; fi

TOP="$ROOT/build/rpm"
STAGE="$ROOT/build/rpm-stage"
rm -rf "$TOP" "$STAGE"
mkdir -p "$TOP"/{BUILD,RPMS,SOURCES,SPECS,SRPMS} "$STAGE"
install_launchers "$STAGE"
install_shared_files "$STAGE"

rpmbuild -bb "$HERE/vectorzero.spec" \
  --define "_topdir $TOP" \
  --define "app_version $RPM_VERSION" \
  --define "app_release $RPM_RELEASE" \
  --define "src_root $ROOT" \
  --define "stage_root $STAGE"

mkdir -p "$ROOT/dist"
OUT="$ROOT/dist/VectorZero-${VERSION}-linux-x86_64.rpm"
cp "$TOP"/RPMS/x86_64/vectorzero-*.rpm "$OUT"
echo "Wrote $OUT"
