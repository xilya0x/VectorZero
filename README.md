<div align="center">

# VectorZero

### Offline-first desktop geospatial intelligence

**Detect · Locate · Export** — satellite & aerial objects on your machine

[![License: GPL v3](https://img.shields.io/badge/License-GPLv3-blue.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)](https://www.python.org/)
[![Platform](https://img.shields.io/badge/platform-Linux%20%7C%20Windows%20%7C%20macOS%20(source)-lightgrey.svg)](#install)
[![Release](https://img.shields.io/github/v/release/xilya0x/VectorZero?include_prereleases)](https://github.com/xilya0x/VectorZero/releases)

[Features](#features) · [Install](#install) · [Quick start](#quick-start) · [Layout](#project-layout) · [Releases](#release-artifacts) · [License](#license)

</div>

---

## Why VectorZero

Most remote-sensing demos need a cloud GPU and a browser tab. **VectorZero** is a **local desktop** app: map explorer, ROI scan, multi-model voting, and exports — no account, no server of yours required for core detection.

| Pillar | What you get |
|--------|----------------|
| **Local-first** | ONNX Runtime on CPU; models live under `models/` |
| **Map workspace** | Live explorer + local GeoTIFF / tiles |
| **Honest labels** | Aerial + COCO ensemble, heuristics, hover captions |
| **Shippable** | Linux `.deb` + portable tarball, Windows zip, all built by CI |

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

### Release downloads

Download from [Releases](https://github.com/xilya0x/VectorZero/releases):

| Artifact | Notes |
|----------|--------|
| `VectorZero-*-linux-amd64.deb` | Debian / Ubuntu install |
| `VectorZero-*-linux-x86_64-portable.tar.gz` | Linux portable folder, unpack and run |
| `VectorZero-*-windows-x64.zip` | Windows portable folder + `.exe` |
| `SHA256SUMS` | Checksums for every file above |

```bash
# Debian / Ubuntu
sudo apt install ./VectorZero-*-linux-amd64.deb

# Portable tarball
tar -xzf VectorZero-*-linux-x86_64-portable.tar.gz
./VectorZero/VectorZero
```

## Quick start

1. Launch `python main.py` (or the installed binary)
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

## Release artifacts

GitHub Actions builds on every version tag (`v*`):

- Linux **`.deb`** and **portable `.tar.gz`**
- Windows **portable zip**
- `SHA256SUMS`

Packaging recipes for AppImage, Flatpak and PyInstaller live under `packaging/`. They are not part of the release workflow yet.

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
packaging/              .deb, PyInstaller, AppImage, Flatpak recipes
```

## Development

```bash
pip install -r requirements.txt
python main.py
# debug logging: VECTORZERO_DEBUG=1 python main.py
```

Build tools for packaging are listed in `requirements-build.txt`.

## License

Copyright © 2026 VectorZero contributors.

Licensed under the **GNU General Public License v3.0 or later** (`GPL-3.0-or-later`). See [LICENSE](LICENSE).

You may use, study and modify this software freely. If you distribute it, or a modified version, you must make the corresponding source available under the same license.

## Disclaimer

Model outputs can be wrong. Image resolution and zoom matter. Use as analysis aid only.
