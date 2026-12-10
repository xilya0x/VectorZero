<div align="center">

# VectorZero

### Offline-first desktop geospatial intelligence

**Detect · Locate · Export** — satellite & aerial objects on your machine

[![License: GPL v3](https://img.shields.io/badge/License-GPLv3-blue.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)](https://www.python.org/)
[![Platform](https://img.shields.io/badge/platform-Linux%20%7C%20Windows%20%7C%20macOS-lightgrey.svg)](#)
[![Release](https://img.shields.io/github/v/release/xilya0x/VectorZero?include_prereleases)](https://github.com/xilya0x/VectorZero/releases)

</div>

---

## Why VectorZero

**VectorZero** is a **local desktop** app: map explorer, ROI scan, multi-model voting, and exports — no account required for core detection.

| Pillar | What you get |
|--------|----------------|
| **Local-first** | ONNX Runtime on CPU; models under `models/` |
| **Map workspace** | Live explorer + local GeoTIFF / tiles |
| **Honest labels** | Aerial + COCO ensemble, heuristics |
| **Shipable** | Linux `.deb` / portable + Windows zip from CI |

> Detection is statistical. Always verify on the imagery.

## Features

- Live Explorer — basemaps, place search, ROI scan
- Smart pack — multi-model soft vote
- Adaptive profiles — Eco / Balanced / Performance
- Change detection, export (GeoJSON / KML / HTML / ZIP)
- Themes — System, Dark, Light, **Tactical**

## Install

```bash
git clone https://github.com/xilya0x/VectorZero.git
cd VectorZero
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python main.py
```

Then **Get model → Smart pack** in the app.

### Linux packages

From [Releases](https://github.com/xilya0x/VectorZero/releases):

- `*-linux-amd64.deb` — Debian/Ubuntu
- `*-linux-x86_64-portable.tar.gz` — portable
- `*-windows-x64.zip` — Windows portable

```bash
sudo apt install ./VectorZero-*-linux-amd64.deb
```

## License

**GNU GPL v3.0** — if you distribute this software or a modified version, you must provide corresponding source under GPL-3.0. Closed proprietary forks are not permitted.

## Disclaimer

Model outputs can be wrong. Use as analysis aid only.
