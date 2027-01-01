<div align="center">

<img src="assets/icon-512.png" alt="VectorZero icon" width="112">

# VectorZero

### Offline-first desktop geospatial intelligence

**Detect · Locate · Export** — satellite & aerial objects on your machine

[![License: GPL v3](https://img.shields.io/badge/License-GPLv3-blue.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)](https://www.python.org/)
[![Platform](https://img.shields.io/badge/platform-Windows%20%7C%20Linux%20%7C%20macOS-lightgrey.svg)](#install)
[![Release](https://img.shields.io/github/v/release/xilya0x/VectorZero?include_prereleases)](https://github.com/xilya0x/VectorZero/releases)
[![CI](https://github.com/xilya0x/VectorZero/actions/workflows/ci.yml/badge.svg)](https://github.com/xilya0x/VectorZero/actions/workflows/ci.yml)
[![Downloads](https://img.shields.io/github/downloads/xilya0x/VectorZero/total)](https://github.com/xilya0x/VectorZero/releases)

**[⬇ Download the latest release](https://github.com/xilya0x/VectorZero/releases/latest)**

[Features](#features) · [Install](#install) · [Quick start](#quick-start) · [Releases](#releases) · [Layout](#project-layout) · [Contributing](CONTRIBUTING.md) · [License](#license)

</div>

---

## Get it in 30 seconds

```bash
# Ubuntu / Debian
sudo apt install ./VectorZero-1.2.0-linux-amd64.deb

# Fedora / RHEL
sudo dnf install ./VectorZero-1.2.0-linux-x86_64.rpm
```

**Windows 10 / 11:** run `VectorZero-1.2.0-windows-x64-setup.exe`. **Any Linux:** use the AppImage. **macOS (Apple Silicon):** open the `.dmg`. All files are on the [Releases page](https://github.com/xilya0x/VectorZero/releases/latest), details in [Install](#install).

## Why VectorZero

Most remote-sensing demos need a cloud GPU and a browser tab. **VectorZero** is a **local desktop** app: map explorer, ROI scan, multi-model voting, and exports — no account, no server of yours required for core detection.

| Pillar | What you get |
|--------|----------------|
| **Local-first** | ONNX Runtime on CPU; models live under `models/` |
| **Map workspace** | Live explorer + local GeoTIFF / tiles |
| **Honest labels** | Aerial + COCO ensemble, heuristics, hover captions |
| **Easy to install** | Windows installer, `.deb`, `.rpm`, AppImage and macOS `.dmg`, all built by CI |

> Detection is statistical. Always verify on the imagery. Not a military targeting system.

## Features

- **Live Explorer** — basemaps, online place search, draw ROI, scan
- **Smart pack** — aerial VHR-style classes + COCO helper, multi-model soft vote
- **Adaptive profiles** — Eco / Balanced / Performance
- **Change detection** — raster vs raster
- **Export** — GeoJSON, KML, HTML report, ZIP
- **Themes** — System, Dark, Light, **Tactical**
- **Local vault** — history & preferences on disk

## Install

Grab the file for your system from the [latest release](https://github.com/xilya0x/VectorZero/releases/latest).

| Platform | File | Install | Remove |
|----------|------|---------|--------|
| **Windows 10 / 11** (x64) | `VectorZero-*-windows-x64-setup.exe` | Run the installer (per-user, no admin needed) | Settings → Apps |
| Windows, no install | `VectorZero-*-windows-x64-portable.zip` | Unzip, run `VectorZero.exe` | Delete the folder |
| **Ubuntu / Debian** | `VectorZero-*-linux-amd64.deb` | `sudo apt install ./VectorZero-*-linux-amd64.deb` | `sudo apt remove vectorzero` |
| **Fedora / RHEL** | `VectorZero-*-linux-x86_64.rpm` | `sudo dnf install ./VectorZero-*-linux-x86_64.rpm` | `sudo dnf remove vectorzero` |
| **Any Linux** | `VectorZero-*-linux-x86_64.AppImage` | `chmod +x` and run (needs `libfuse2`, or use `--appimage-extract-and-run`) | Delete the file |
| Linux, no install | `VectorZero-*-linux-x86_64-portable.tar.gz` | Unpack, run `VectorZero/VectorZero` | Delete the folder |
| **macOS** (Apple Silicon; Intel: `x86_64`) | `VectorZero-*-macos-arm64.dmg` | Drag to Applications, first launch: right-click → Open | Drag to the Bin |

Notes:

- Builds are **not code-signed**. Windows SmartScreen may say "Unknown publisher" (More info → Run anyway).
- The macOS build is best effort and is attached a few minutes after the others. Files for ARM machines are named `arm64` / `aarch64`; Intel Macs use the `x86_64` dmg.
- Settings and history live in `~/.v0gis` (Windows: `%USERPROFILE%\.v0gis`) and are kept when you uninstall. Run `vectorzero --wipe` first if you want them gone.
- Verify a download: `sha256sum --ignore-missing -c SHA256SUMS`, and `gh attestation verify <file> --repo xilya0x/VectorZero` for build provenance.

### From source (all platforms)

```bash
git clone https://github.com/xilya0x/VectorZero.git
cd VectorZero
python -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python main.py
```

Then **Get model → Smart pack** inside the app (or place your own `.onnx` under `models/`).

## Update notice and privacy

VectorZero works fully offline. The only optional network features are map tiles / place search (when you use them) and a **once-a-day update check**: one anonymous request to GitHub's public releases API. If a newer version exists you see a banner; nothing is downloaded or installed for you. Turn it off in **Settings → Updates**, or set `VECTORZERO_NO_UPDATE_CHECK=1`.

## Quick start

1. Launch `python main.py` (or the installed app)
2. **Get model → Smart pack**
3. Enable **Multi-model scan**
4. Explorer → search / coordinates → ROI → **Scan live ROI**
5. Export GeoJSON / HTML / ZIP

### Shortcuts

| Key | Action |
|-----|--------|
| Ctrl+O | Open map |
| Ctrl+R | Scan local map |
| Ctrl+Shift+R | Scan live ROI |
| Ctrl+E | Export |
| F1 | Help |
| Ctrl+Shift+K | Kill-switch |

## Releases

Pushing a version tag builds and publishes everything with GitHub Actions ([`release.yml`](.github/workflows/release.yml)):

- Linux `.deb`, `.rpm`, AppImage and a portable tarball
- Windows installer and portable zip
- macOS `.dmg` (best effort, added after the rest)
- `SHA256SUMS` and build provenance attestations

Every Linux package is installed and removed inside the pipeline, and the Windows installer is installed and uninstalled silently, before anything is published. See [CHANGELOG.md](CHANGELOG.md) and the [Releases page](https://github.com/xilya0x/VectorZero/releases).

To cut a release, bump `VERSION` in `main.py`, update the changelog, then:

```bash
git tag v1.2.0 && git push origin v1.2.0
```

The workflow refuses to run if the tag and `VERSION` disagree. You can also start it by hand from the **Actions** tab and tick *publish*.

## Project layout

```
main.py                 entry point, CLI flags, platform bootstrap
qt_compat.py            PySide6 / PyQt6 shim (all Qt imports go through it)
ui_window.py            main window, map canvas, scan controls, log console
ui_chrome.py  theme.py  style presets and themes (System, Dark, Light, Tactical)
settings_page.py        settings tab
history_page.py         scan history browser
mission_bar.py          status strip under the toolbar
tile_map.py             live XYZ tile map
map_sources.py          public imagery / basemap tile sources
mosaic.py               download an ROI from a tile provider into a GeoTIFF
gis_engine.py           low-RAM raster access, bbox parsing, grid tiling
ai_worker.py            ONNX Runtime detector with sliding-window scan
multi_scan.py           run several detectors and merge with NMS
models_registry.py      detector model profiles
model_fetch.py          download and prepare a detector model
target_classes.py       map target classes onto a model's labels
interpret.py            scene-level label fixes
site_cluster.py         group detections into site hypotheses
change_detector.py      change detection between two rasters
depth_worker.py         monocular depth / height estimate
cloud_detect.py         optional cloud second opinion
export_util.py          GeoJSON, KML, HTML report, ZIP export
geocode.py              place search (Nominatim, optional Google)
performance.py          Eco / Balanced / Performance profiles
secure_vault.py         local vault and kill-switch
session.py  debug_util.py   UI state, diagnostics
models/                 class lists; ONNX weights are downloaded, not committed
scripts/                model preparation helper
assets/                 app icon (svg, png, ico, icns)
packaging/              PyInstaller spec, deb / rpm / AppImage / dmg / Windows installer, Flatpak
```

## Development

```bash
pip install -r requirements.txt
python main.py
# debug logging: VECTORZERO_DEBUG=1 python main.py
```

Build tools for packaging are listed in `requirements-build.txt`. See [CONTRIBUTING.md](CONTRIBUTING.md) for the full workflow, including how to build the packages locally.

## License

Copyright © 2026 VectorZero contributors.

Licensed under the **GNU General Public License v3.0 or later** (`GPL-3.0-or-later`). See [LICENSE](LICENSE).

You may use, study and modify this software freely. If you distribute it, or a modified version, you must make the corresponding source available under the same license.

## Disclaimer

Model outputs can be wrong. Image resolution and zoom matter. Use as analysis aid only.
