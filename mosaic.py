"""Download a lon/lat ROI from an XYZ tile provider and write a georeferenced GeoTIFF.

Used by «Scan live ROI»: Explorer rectangle → mosaic → local scan pipeline.
Cross-platform (Windows / macOS / Linux). Network errors raise MosaicError with
a clear message; partial downloads are cleaned up.
"""
from __future__ import annotations

from secure_vault import default_root

import hashlib
import concurrent.futures
import logging
import math
import os
import tempfile
import time
import urllib.request
from pathlib import Path
from typing import Callable, Optional

log = logging.getLogger("v0gis.mosaic")

_MAX_LAT = 85.05112878
_USER_AGENT = "VectorZero/1.2 (desktop GIS; +local)"
MAX_ROI_TILES = 2000


class MosaicError(Exception):
    """User-facing mosaic / download failure."""


def _clamp_lat(lat: float) -> float:
    return max(min(lat, _MAX_LAT), -_MAX_LAT)


def lonlat_to_tile(lon: float, lat: float, z: int) -> tuple[float, float]:
    lat = _clamp_lat(lat)
    n = 1 << z
    x = (lon + 180.0) / 360.0 * n
    r = math.radians(lat)
    y = (1.0 - math.log(math.tan(r) + 1.0 / math.cos(r)) / math.pi) / 2.0 * n
    return x, y


def tile_bounds(z: int, x: int, y: int) -> tuple[float, float, float, float]:
    """Return (west, south, east, north) in WGS84 for tile x/y/z."""
    n = 1 << z

    def lon(tx: int) -> float:
        return tx / n * 360.0 - 180.0

    def lat(ty: int) -> float:
        t = math.pi * (1 - 2 * ty / n)
        return math.degrees(math.atan(math.sinh(t)))

    return lon(x), lat(y + 1), lon(x + 1), lat(y)


def _fetch(url: str, timeout: float = 15.0) -> bytes:
    cache_dir = default_root() / "tile_cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    cache = cache_dir / f"{hashlib.sha256(url.encode('utf-8')).hexdigest()}.img"
    if cache.is_file() and cache.stat().st_size > 200:
        return cache.read_bytes()

    last_error: Optional[Exception] = None
    for attempt in range(3):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": _USER_AGENT})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = resp.read()
            if len(data) > 200:
                cache.write_bytes(data)
            return data
        except Exception as exc:
            last_error = exc
            if attempt < 2:
                time.sleep(0.35 * (attempt + 1))
    if last_error is not None:
        raise last_error
    raise MosaicError("tile download failed")


def _decode_rgb(data: bytes) -> "Optional[object]":
    import numpy as np
    try:
        import cv2
        arr = np.frombuffer(data, dtype=np.uint8)
        img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
        if img is None:
            return None
        return cv2.cvtColor(img, cv2.COLOR_BGR2RGB)
    except Exception:
        return None


def build_roi_geotiff(
    provider_url_template: str,
    west: float,
    south: float,
    east: float,
    north: float,
    z: int = 16,
    max_tiles: int = 100,
    out_path: Optional[Path] = None,
    progress: Optional[Callable[[int, int], None]] = None,
    tile_size: int = 256,
    pause_s: float = 0.05,
    tile_url_builder: Optional[Callable[[int, int, int], str]] = None,
) -> Path:
    """Download tiles covering the ROI and write a WGS84-aligned GeoTIFF.

    Returns path to the GeoTIFF. Raises MosaicError on failure.
    """
    import numpy as np

    try:
        import rasterio
        from rasterio.transform import from_bounds
    except ImportError as e:
        raise MosaicError("rasterio is required to build the live ROI mosaic") from e

    if east <= west or north <= south:
        raise MosaicError("invalid ROI (east/west or north/south ordered wrong)")

    z = int(max(1, min(z, 19)))
    x0f, y0f = lonlat_to_tile(west, north, z)   # north → smaller y
    x1f, y1f = lonlat_to_tile(east, south, z)
    tx0, tx1 = int(math.floor(x0f)), int(math.floor(x1f))
    ty0, ty1 = int(math.floor(y0f)), int(math.floor(y1f))
    if tx1 < tx0:
        tx0, tx1 = tx1, tx0
    if ty1 < ty0:
        ty0, ty1 = ty1, ty0

    ntiles_x = tx1 - tx0 + 1
    ntiles_y = ty1 - ty0 + 1
    total = ntiles_x * ntiles_y
    if total <= 0:
        raise MosaicError("ROI produced zero tiles")
    if total > max_tiles:
        raise MosaicError(
            f"ROI needs {total} tiles at zoom {z} (max {max_tiles}). "
            "Zoom out in Explorer or draw a smaller rectangle."
        )

    canvas_shape = (ntiles_y * tile_size, ntiles_x * tile_size, 3)
    canvas_fd, canvas_name = tempfile.mkstemp(prefix="v0gis_canvas_", suffix=".rgb")
    os.close(canvas_fd)
    canvas_path = Path(canvas_name)
    canvas = np.memmap(canvas_path, mode="w+", dtype=np.uint8, shape=canvas_shape)
    jobs: list[tuple[int, int, int, int, str]] = []
    for iy, ty in enumerate(range(ty0, ty1 + 1)):
        for ix, tx in enumerate(range(tx0, tx1 + 1)):
            url = (
                tile_url_builder(z, tx, ty)
                if tile_url_builder else provider_url_template.format(z=z, x=tx, y=ty)
            )
            jobs.append((ix, iy, tx, ty, url))

    done = 0
    errors = 0

    def _download(job: tuple[int, int, int, int, str]) -> tuple[int, int, object, Optional[Exception]]:
        ix, iy, tx, ty, url = job
        try:
            data = _fetch(url)
            rgb = _decode_rgb(data)
            if rgb is None:
                return ix, iy, None, MosaicError("invalid tile image")
            return ix, iy, rgb, None
        except Exception as exc:
            log.debug("tile %s/%s/%s: %s", z, tx, ty, exc)
            return ix, iy, None, exc

    workers = min(2, max(1, len(jobs)))
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(_download, job) for job in jobs}
        for future in concurrent.futures.as_completed(futures):
            futures.discard(future)
            ix, iy, rgb, error = future.result()
            if error is not None:
                errors += 1
            elif rgb is not None:
                h, w = rgb.shape[:2]
                canvas[iy * tile_size:iy * tile_size + h, ix * tile_size:ix * tile_size + w] = rgb[:tile_size, :tile_size]
            done += 1
            step = max(1, total // 40)
            if progress and (done == 1 or done == total or done % step == 0):
                progress(done, total)
            if pause_s > 0:
                time.sleep(pause_s)

    if errors == total:
        del canvas
        canvas_path.unlink(missing_ok=True)
        raise MosaicError("could not download any tiles — check network / map provider")
    if errors:
        del canvas
        canvas_path.unlink(missing_ok=True)
        raise MosaicError(
            f"ROI download incomplete: {errors} of {total} tiles failed. "
            "Network cache was not trusted; retry the scan."
        )

    # exact geographic bounds of the tile grid
    wgs_w, _, _, wgs_n = tile_bounds(z, tx0, ty0)
    _, wgs_s, wgs_e, _ = tile_bounds(z, tx1, ty1)

    if out_path is None:
        fd, name = tempfile.mkstemp(prefix="v0gis_roi_", suffix=".tif")
        os.close(fd)
        out_path = Path(name)
    else:
        out_path = Path(out_path)
        out_path.parent.mkdir(parents=True, exist_ok=True)

    transform = from_bounds(wgs_w, wgs_s, wgs_e, wgs_n, canvas.shape[1], canvas.shape[0])
    try:
        canvas.flush()
        with rasterio.open(
            out_path,
            "w",
            driver="GTiff",
            height=canvas.shape[0],
            width=canvas.shape[1],
            count=3,
            dtype="uint8",
            crs="EPSG:4326",
            transform=transform,
            compress="deflate",
        ) as dst:
            for i in range(3):
                dst.write(canvas[:, :, i], i + 1)
    except Exception as e:
        try:
            out_path.unlink(missing_ok=True)
        except Exception:
            pass
        raise MosaicError(f"failed to write GeoTIFF: {e}") from e
    finally:
        del canvas
        canvas_path.unlink(missing_ok=True)

    log.info("mosaic written %s (%dx%d, z=%d, tiles=%d, errors=%d)",
             out_path, canvas_shape[1], canvas_shape[0], z, total, errors)
    return out_path
