# -*- mode: python ; coding: utf-8 -*-
from pathlib import Path
block_cipher = None
root = Path(SPECPATH).resolve().parent  # SPECPATH is packaging/, repo root is one level up
a = Analysis(
    [str(root / 'main.py')],
    pathex=[str(root)],
    binaries=[],
    datas=[
        (str(root / 'models'), 'models'),
    ],
    hiddenimports=['PySide6', 'onnxruntime', 'cv2', 'rasterio', 'pyproj', 'affine'],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)
pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)
exe = EXE(
    pyz, a.scripts, [],
    exclude_binaries=True,
    name='VectorZero',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
)
coll = COLLECT(
    exe, a.binaries, a.zipfiles, a.datas,
    strip=False, upx=True, upx_exclude=[],
    name='VectorZero',
)
