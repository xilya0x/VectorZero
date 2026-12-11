# Changelog

All notable changes are listed here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and versions follow [Semantic Versioning](https://semver.org/).

## [Unreleased]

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

[Unreleased]: https://github.com/xilya0x/VectorZero/compare/v1.0.1...HEAD
[1.0.1]: https://github.com/xilya0x/VectorZero/compare/v1.0.0...v1.0.1
[1.0.0]: https://github.com/xilya0x/VectorZero/releases/tag/v1.0.0
