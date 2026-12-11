# Contributing to VectorZero

Thanks for helping. Small, focused pull requests are easiest to review.

## Set up

```bash
git clone https://github.com/xilya0x/VectorZero.git
cd VectorZero
python -m venv .venv && source .venv/bin/activate    # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python main.py
```

Debug logging: `VECTORZERO_DEBUG=1 python main.py` (log file in `~/.v0gis/debug.log`).

## Before you open a pull request

```bash
python -m compileall -q .
python main.py --version
```

CI runs the same checks, plus ShellCheck on the packaging scripts. Please keep the app **offline-first**: no new network calls without a visible setting and a note in the README.

## Building the packages locally

```bash
pip install -r requirements.txt pyinstaller
pyinstaller --noconfirm --clean packaging/pyinstaller/v0gis.spec   # -> dist/VectorZero/

bash packaging/linux/build_deb.sh        # needs dpkg-deb
bash packaging/linux/build_rpm.sh        # needs rpmbuild
bash packaging/linux/build_appimage.sh   # needs appimagetool (APPIMAGETOOL=/path)
bash packaging/macos/build_dmg.sh        # macOS only
iscc /DAppVersion=1.0.0 /DAppNumeric=1.0.0 packaging\windows\vectorzero.iss   # Windows, Inno Setup 6
```

The version comes from `VERSION` in `main.py`. Everything else (packages, installer, app bundle, AppStream metadata) reads it from there or from the release tag.

## Releasing (maintainers)

1. Bump `VERSION` in `main.py` and move the changelog entries from *Unreleased* to the new version.
2. Merge to `main`.
3. `git tag vX.Y.Z && git push origin vX.Y.Z`. The *Release* workflow builds, tests and publishes. A tag with a suffix (`v1.1.0-rc1`) is published as a pre-release.

## License

By contributing you agree that your work is licensed under **GPL-3.0-or-later**, the same as the project.
