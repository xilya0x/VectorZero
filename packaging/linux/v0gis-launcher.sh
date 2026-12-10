#!/bin/sh
# Launcher installed as /app/bin/v0gis by the Flatpak manifest (also usable from a source checkout:
# V0GIS_APP_DIR=/path/to/checkout packaging/linux/v0gis-launcher.sh).
# The vault lives in the per-app XDG data directory, which is the only writable place in a sandbox.
set -eu
APP_DIR="${V0GIS_APP_DIR:-/app/lib/v0gis}"
export V0GIS_HOME="${V0GIS_HOME:-${XDG_DATA_HOME:-$HOME/.local/share}/v0gis}"
export PROJ_NETWORK=OFF
export OMP_WAIT_POLICY=PASSIVE
exec python3 "$APP_DIR/main.py" "$@"
