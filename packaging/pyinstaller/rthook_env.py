"""PyInstaller runtime hook: make the frozen app self-contained and strictly offline.

Runs before main.py. It points PROJ / GDAL at the data bundled by the spec file
(rasterio and pyproj ship their own copies inside the wheels), registers the
bundled DLL folders on Windows, and switches off every network feature of the
geospatial stack so nothing can ever reach out from a frozen build.
"""
import os
import sys


def _first_existing(*paths):
    for path in paths:
        if os.path.isdir(path):
            return path
    return None


def _configure_bundle(base):
    proj = _first_existing(
        os.path.join(base, "pyproj", "proj_dir", "share", "proj"),
        os.path.join(base, "rasterio", "proj_data"),
        os.path.join(base, "proj"),
    )
    gdal = _first_existing(
        os.path.join(base, "rasterio", "gdal_data"),
        os.path.join(base, "gdal_data"),
    )
    if proj:
        os.environ["PROJ_DATA"] = proj
        os.environ["PROJ_LIB"] = proj  # older PROJ versions read this name
    if gdal:
        os.environ["GDAL_DATA"] = gdal
    add_dll_directory = getattr(os, "add_dll_directory", None)  # Windows only
    if add_dll_directory is not None:
        for name in ("", "rasterio.libs", "pyproj.libs", "onnxruntime", os.path.join("onnxruntime", "capi")):
            folder = os.path.join(base, name) if name else base
            if os.path.isdir(folder):
                try:
                    add_dll_directory(folder)
                except OSError:
                    pass


if getattr(sys, "frozen", False):
    _configure_bundle(getattr(sys, "_MEIPASS", os.path.dirname(sys.executable)))

# zero-network guarantees for the geospatial stack
os.environ.setdefault("PROJ_NETWORK", "OFF")
os.environ.setdefault("GDAL_HTTP_TIMEOUT", "1")
os.environ.setdefault("CPL_VSIL_CURL_ALLOWED_EXTENSIONS", ".none")
# low-end hardware: no busy-waiting thread pools competing with the UI thread
os.environ.setdefault("OMP_WAIT_POLICY", "PASSIVE")
os.environ.setdefault("OMP_NUM_THREADS", str(max(1, (os.cpu_count() or 2) - 1)))
os.environ.setdefault("OPENCV_LOG_LEVEL", "ERROR")
os.environ.setdefault("QT_ENABLE_HIGHDPI_SCALING", "1")
