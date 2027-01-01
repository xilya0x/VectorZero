# Changelog

All notable changes are listed here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and versions follow [Semantic Versioning](https://semver.org/).

## [Unreleased]

## [1.2.0] - 2027-01-02

### Added
- Linux ARM64 packages, a native Windows ARM64 installer and an Intel macOS dmg

## [1.1.1] - 2026-12-31

### Fixed
- Coordinates written with N/S/E/W letters (`13.58N, 144.92E`) or degree signs were read as a different place, and west longitudes as east
- With `--vault-dir` (or `V0GIS_HOME`), tile caches and logs now stay inside that vault, so the Kill-Switch removes them
- `--wipe` no longer opens a log file inside the vault before wiping it

## [1.1.0] - 2026-12-12

### Added
- In-app update notice: a banner tells you when a newer release exists, with *What's new*, *Skip this version* and *Later*. It makes one anonymous request to GitHub at most once a day, never downloads or installs anything, and can be turned off in Settings → Updates (or with `VECTORZERO_NO_UPDATE_CHECK=1`). *Check now* is available in Settings
- Unit tests for the update check, run in CI

### Changed
- Removed unused imports found in a debugging pass
- The map-search request now identifies itself without a stale version number

## [1.0.1] - 2026-12-11

### Changed
- New minimal app icon with a transparent background, used everywhere: executable, installer, `.deb`, `.rpm`, AppImage, macOS app and the running window / taskbar
- The window title now shows the real version number

### Fixed
- Linux: the running window is now tied to the installed desktop entry, so the launcher icon is used

## [1.0.0] - 2026-12-11

First public release.

### Added
- Offline desktop app: live map explorer, ROI scan, multi-model voting, change detection, depth estimates
- Exports to GeoJSON, KML, HTML report and ZIP
- Eco / Balanced / Performance profiles, System / Dark / Light / Tactical themes
- Local vault with kill-switch
- Release builds: Windows installer and portable zip, Linux `.deb`, `.rpm`, AppImage and portable tarball, macOS `.dmg`
- `SHA256SUMS` and build provenance attestations for every release

### License
- GPL-3.0-or-later

[Unreleased]: https://github.com/xilya0x/VectorZero/compare/v1.2.0...HEAD
[1.2.0]: https://github.com/xilya0x/VectorZero/compare/v1.1.1...v1.2.0
[1.1.1]: https://github.com/xilya0x/VectorZero/compare/v1.1.0...v1.1.1
[1.1.0]: https://github.com/xilya0x/VectorZero/compare/v1.0.1...v1.1.0
[1.0.1]: https://github.com/xilya0x/VectorZero/compare/v1.0.0...v1.0.1
[1.0.0]: https://github.com/xilya0x/VectorZero/releases/tag/v1.0.0
