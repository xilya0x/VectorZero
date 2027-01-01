## VectorZero @TAG@

**ARM and Intel:** Linux files also come as `arm64` / `aarch64`, Windows as `arm64`, and macOS as `x86_64` for Intel Macs. Mobile is not supported.

Offline-first desktop geospatial object detection for satellite and aerial imagery. Local ONNX inference, a Qt map workspace, and exports to GeoJSON, KML, HTML and ZIP.

### Downloads

| Platform | File | Install | Remove |
|----------|------|---------|--------|
| **Windows 10 / 11** (x64) | `VectorZero-@VERSION@-windows-x64-setup.exe` | Run the installer. Per-user by default, no admin rights needed. | Settings → Apps → VectorZero |
| Windows, no install | `VectorZero-@VERSION@-windows-x64-portable.zip` | Unzip anywhere, run `VectorZero.exe`. | Delete the folder |
| **Ubuntu / Debian** (amd64) | `VectorZero-@VERSION@-linux-amd64.deb` | `sudo apt install ./VectorZero-@VERSION@-linux-amd64.deb` | `sudo apt remove vectorzero` |
| **Fedora / RHEL** (x86_64) | `VectorZero-@VERSION@-linux-x86_64.rpm` | `sudo dnf install ./VectorZero-@VERSION@-linux-x86_64.rpm` | `sudo dnf remove vectorzero` |
| **Any Linux** (x86_64) | `VectorZero-@VERSION@-linux-x86_64.AppImage` | `chmod +x` the file and run it. Needs FUSE 2 (`libfuse2`), or run it with `--appimage-extract-and-run`. | Delete the file |
| Linux, no install | `VectorZero-@VERSION@-linux-x86_64-portable.tar.gz` | Unpack, run `VectorZero/VectorZero`. | Delete the folder |
| **macOS** (Apple Silicon; Intel: `x86_64`) | `VectorZero-@VERSION@-macos-arm64.dmg` | Drag VectorZero to Applications. First launch: right-click → Open. | Drag the app to the Bin |

The macOS build is added a few minutes after the others, and is best effort.

### First run

Open the app, then **Get model → Smart pack** to fetch the detector weights. Models are not bundled.

### Verify your download

```bash
sha256sum --ignore-missing -c SHA256SUMS
gh attestation verify <file> --repo xilya0x/VectorZero    # build provenance
```

### Good to know

- These builds are **not code-signed**. Windows SmartScreen may show "Unknown publisher" (More info → Run anyway). macOS asks you to confirm the first launch.
- Settings and history live in your user folder (`~/.v0gis`, on Windows `%USERPROFILE%\.v0gis`, in the AppImage `~/.local/share/v0gis`) and are kept when you uninstall.
- Detection is statistical. Always verify on the imagery.
- Licensed under **GPL-3.0-or-later**. Source: https://github.com/xilya0x/VectorZero/tree/@TAG@

---

