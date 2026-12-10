<div align="center">

# VectorZero

### Offline-first desktop geospatial intelligence

**Detect · Locate · Export** — satellite & aerial objects on your machine

[![License: GPL v3](https://img.shields.io/badge/License-GPLv3-blue.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)](https://www.python.org/)
[![Platform](https://img.shields.io/badge/platform-Linux%20%7C%20Windows%20%7C%20macOS-lightgrey.svg)](#)
[![Release](https://img.shields.io/github/v/release/xilya0x/VectorZero?include_prereleases)](https://github.com/xilya0x/VectorZero/releases)

[Features](#features) · [Install](#install) · [Quick start](#quick-start) · [Builds](#release-artifacts) · [License](#license)

</div>

---

## Why VectorZero

Most remote-sensing demos need a cloud GPU and a browser tab. **VectorZero** is a **local desktop** app: map explorer, ROI scan, multi-model voting, and exports — no account, no server of yours required for core detection.

| Pillar | What you get |
|--------|----------------|
| **Local-first** | ONNX Runtime on CPU; models live under `models/` |
| **Map workspace** | Live explorer + local GeoTIFF / tiles |
| **Honest labels** | Aerial + COCO ensemble, heuristics, hover captions |
| **Shipable** | Linux `.deb` / AppImage, Windows zip — from CI |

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

### Linux packages (Release)

Download from [Releases](https://github.com/xilya0x/VectorZero/releases):

| Artifact | Notes |
|----------|--------|
| `VectorZero-*-linux-amd64.deb` | Debian/Ubuntu install |
| `VectorZero-*-linux-x86_64.AppImage` | Portable, chmod +x, run |
| `VectorZero-*-windows-x64.zip` | Portable folder + `.exe` |

```bash
# Debian / Ubuntu
sudo apt install ./VectorZero-*-linux-amd64.deb

# AppImage
chmod +x VectorZero-*-linux-x86_64.AppImage
./VectorZero-*-linux-x86_64.AppImage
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

- Linux **`.deb`** + **AppImage**
- Windows **portable zip**
- `SHA256SUMS`

## Development

```bash
pip install -r requirements.txt
python main.py
# optional packaging tools: see packaging/
```

## License

**GNU GPL v3.0** — see [LICENSE](LICENSE).

If you distribute this software (or a modified version), you must provide the corresponding source under GPL-3.0. Proprietary closed forks of GPL-covered code are not permitted.

## Disclaimer

Model outputs can be wrong. Image resolution and zoom matter. Use as analysis aid only.
