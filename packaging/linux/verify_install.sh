#!/bin/sh
# Runs INSIDE a clean distro container (see .github/workflows/release.yml, job verify-linux).
# Proves the package installs with only its declared dependencies, starts, and removes cleanly.
#   /pkgs holds the built packages; VERSION is the expected app version.
set -eu

: "${VERSION:?VERSION must be set}"
BASE="${VERSION%%-*}"

if command -v apt-get >/dev/null 2>&1; then
  export DEBIAN_FRONTEND=noninteractive
  apt-get update -qq
  apt-get install -y --no-install-recommends /pkgs/*.deb
  GUI_DEPS="xvfb xauth"
  install_tools() { apt-get install -y --no-install-recommends $GUI_DEPS; }
  remove_pkg() { apt-get remove -y vectorzero; }
elif command -v dnf >/dev/null 2>&1; then
  dnf install -y /pkgs/*.rpm
  install_tools() { dnf install -y xorg-x11-server-Xvfb xauth; }
  remove_pkg() { dnf remove -y vectorzero; }
else
  echo "no supported package manager" >&2; exit 1
fi

echo "== installed, checking the command"
out="$(vectorzero --version)"
echo "$out"
[ "$out" = "VectorZero $BASE" ] || { echo "unexpected version output" >&2; exit 1; }
v0gis --version >/dev/null

echo "== desktop entry and icon"
test -f /usr/share/applications/org.vectorzero.V0GIS.desktop
test -f /usr/share/icons/hicolor/scalable/apps/org.vectorzero.V0GIS.svg

echo "== starting the GUI under Xvfb (only the declared dependencies are installed)"
install_tools
set +e
xvfb-run -a timeout 20 vectorzero > /tmp/gui.log 2>&1
code=$?
set -e
cat /tmp/gui.log
# 124 = still running when the timeout hit: the window came up and stayed up
if [ "$code" -ne 124 ]; then
  echo "GUI exited early with code $code" >&2
  exit 1
fi

echo "== removing"
remove_pkg
if command -v vectorzero >/dev/null 2>&1 || [ -e /usr/lib/vectorzero ]; then
  echo "files left behind after removal" >&2; exit 1
fi
echo "OK"
