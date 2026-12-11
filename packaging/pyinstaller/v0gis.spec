# -*- mode: python ; coding: utf-8 -*-
# Build:  pip install -r requirements.txt -r requirements-build.txt
#         pyinstaller --noconfirm --clean packaging/pyinstaller/v0gis.spec
# Output: dist/VectorZero/  (Windows, Linux)   dist/VectorZero.app  (macOS)
import re
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs, collect_submodules

SPEC_DIR = Path(SPECPATH).resolve()
ROOT = SPEC_DIR.parents[1]

# single source of truth for the version: VERSION in main.py
VERSION = re.search(r'^VERSION\s*=\s*"([^"]+)"', (ROOT / "main.py").read_text(encoding="utf-8"), re.M).group(1)
ICON_DIR = ROOT / "assets"
ICON = {"win32": ICON_DIR / "icon.ico", "darwin": ICON_DIR / "icon.icns"}.get(sys.platform)

hiddenimports = collect_submodules("rasterio") + ["affine", "rasterio.sample", "rasterio._shim"]
datas = collect_data_files("rasterio") + collect_data_files("pyproj")
# window / taskbar icon, loaded by main.py
datas.append((str(ICON_DIR / "icon-512.png"), "assets"))
binaries = collect_dynamic_libs("rasterio") + collect_dynamic_libs("pyproj") + collect_dynamic_libs("onnxruntime")

models_dir = ROOT / "models"
if models_dir.is_dir():
    datas.append((str(models_dir), "models"))

excludes = [
    "tkinter", "matplotlib", "scipy", "pandas", "IPython", "PyQt5", "PyQt6",
    "PySide6.QtWebEngineCore", "PySide6.QtWebEngineWidgets", "PySide6.QtQml", "PySide6.QtQuick",
    "PySide6.Qt3DCore", "PySide6.QtMultimedia", "PySide6.QtCharts", "PySide6.QtDataVisualization",
    "PySide6.QtPdf", "PySide6.QtSql",
]

a = Analysis(
    [str(ROOT / "main.py")],
    pathex=[str(ROOT)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    runtime_hooks=[str(SPEC_DIR / "rthook_env.py")],
    excludes=excludes,
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="VectorZero",
    console=False,
    upx=False,
    strip=False,
    icon=str(ICON) if ICON and ICON.is_file() else None,
)

coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name="VectorZero")

if sys.platform == "darwin":
    app = BUNDLE(
        coll,
        name="VectorZero.app",
        icon=str(ICON) if ICON and ICON.is_file() else None,
        bundle_identifier="org.vectorzero.V0GIS",
        info_plist={
            "CFBundleName": "VectorZero",
            "CFBundleDisplayName": "VectorZero",
            "CFBundleShortVersionString": VERSION,
            "CFBundleVersion": VERSION,
            "LSMinimumSystemVersion": "11.0",
            "NSHighResolutionCapable": True,
            "NSRequiresAquaSystemAppearance": False,  # let the OS dark/light mode reach the app
        },
    )
