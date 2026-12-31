"""Local GIS engine: low-RAM raster access, bbox parsing and grid tiling.

Memory strategy
---------------
* GeoTIFF: opened through Rasterio/GDAL with ``GTIFF_VIRTUAL_MEM_IO=YES`` so GDAL
  memory-maps uncompressed files (the OS pages data in on demand). Compressed
  files transparently fall back to GDAL's normal windowed I/O. Only the window
  being scanned is ever materialised as a NumPy array.
* MBTiles: opened read-only through SQLite with ``PRAGMA mmap_size`` so the tile
  table is memory-mapped; tiles are decoded one at a time.

Both sources expose the same interface (``RasterSource``): a georeferenced pixel
grid that can be read window-by-window as RGB uint8 arrays.
"""
from __future__ import annotations

import logging
import math
import re
import sqlite3
from abc import ABC, abstractmethod
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator, Optional

import cv2
import numpy as np
import rasterio
from affine import Affine
from pyproj import CRS, Transformer
from rasterio.enums import Resampling
from rasterio.windows import Window

log = logging.getLogger("v0gis.gis")

GDAL_OPTIONS = {
    "GTIFF_VIRTUAL_MEM_IO": "YES",
    "GDAL_CACHEMAX": 128,  # MB
    "GDAL_DISABLE_READDIR_ON_OPEN": "EMPTY_DIR",
    "GDAL_NUM_THREADS": "1",
}
SQLITE_MMAP_BYTES = 256 * 1024 * 1024
TILE_PX = 256
MERCATOR_HALF = 20037508.342789244


class GISError(Exception):
    """Raised for unreadable, unsupported or invalid geospatial input."""


# --------------------------------------------------------------------------- #
# Bounding boxes
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class BoundingBox:
    min_x: float
    min_y: float
    max_x: float
    max_y: float

    def __post_init__(self) -> None:
        vals = (self.min_x, self.min_y, self.max_x, self.max_y)
        if not all(math.isfinite(v) for v in vals):
            raise GISError("bounding box contains non-finite values")
        if self.max_x <= self.min_x or self.max_y <= self.min_y:
            raise GISError("bounding box has zero or negative extent")

    @property
    def width(self) -> float:
        return self.max_x - self.min_x

    @property
    def height(self) -> float:
        return self.max_y - self.min_y


_NUMBER = re.compile(r"[-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?")


def parse_bbox(text: str, geographic: bool = True) -> BoundingBox:
    """Parse ``"minX,minY,maxX,maxY"`` (comma/space/semicolon separated).

    With ``geographic=True`` values are validated as lon/lat degrees.
    Swapped min/max values are normalised.
    """
    nums = _NUMBER.findall(text or "")
    if len(nums) != 4:
        raise GISError("bbox needs four numbers: minX,minY,maxX,maxY")
    a, b, c, d = (float(n) for n in nums)
    min_x, max_x = sorted((a, c))
    min_y, max_y = sorted((b, d))
    if geographic and not (-180 <= min_x and max_x <= 180 and -90 <= min_y and max_y <= 90):
        raise GISError("bbox out of range: lon must be within [-180,180], lat within [-90,90]")
    return BoundingBox(min_x, min_y, max_x, max_y)



def parse_location(text: str) -> tuple[float, float]:
    """Parse a single point into (lon, lat).

    Accepts decimal or DMS, with or without N/S/E/W, e.g.
    13.5876, 144.9244
    13.5876N, 144.9244E
    13°35'15.2"N 144°55'27.9"E
    """
    s = (text or "").strip()
    if not s:
        raise GISError("empty location")
    s = s.replace("\u2033", '"').replace("\u2032", "'").replace("\u2019", "'").replace("\u201d", '"').upper()

    if _HEMI.search(s) or "\u00b0" in s:
        for pattern in _DMS_PAIRS:
            m = pattern.fullmatch(s)
            if m:
                return _from_pair(m)
        raise GISError(
            "could not read location, e.g. 13.58N 144.92E or 13\u00b035'15.2\"N 144\u00b055'27.9\"E"
        )

    nums = _NUMBER.findall(s)
    if len(nums) != 2:
        raise GISError(
            "location needs lat/lon (decimal or DMS), "
            "e.g. 13.58,144.92 or 13\u00b035'15.2\"N 144\u00b055'27.9\"E"
        )
    a, b = float(nums[0]), float(nums[1])
    if abs(a) <= 90 and abs(b) <= 180:
        lat, lon = a, b
    elif abs(b) <= 90 and abs(a) <= 180:
        lon, lat = a, b
    else:
        raise GISError("coordinates out of range")
    return lon, lat


_HEMI = re.compile(r"[NSEW]")


def _angle(i: int) -> str:
    """Degrees, then optional minutes and seconds, as named groups."""
    return (
        rf"(?P<sign{i}>[-+])?(?P<d{i}>\d{{1,3}}(?:\.\d+)?)\s*\u00b0?"
        rf"(?:\s*(?P<m{i}>\d{{1,2}}(?:\.\d+)?)\s*'?"
        rf"(?:\s*(?P<s{i}>\d{{1,2}}(?:\.\d+)?)\s*\"?)?)?"
    )


_SEP = r"\s*[,;/]?\s*"
_DMS_PAIRS = tuple(re.compile(p) for p in (
    rf"{_angle(1)}\s*(?P<h1>[NSEW]){_SEP}{_angle(2)}\s*(?P<h2>[NSEW])",  # 13N 144E
    rf"(?P<h1>[NSEW])\s*{_angle(1)}{_SEP}(?P<h2>[NSEW])\s*{_angle(2)}",  # N13 E144
    # degree signs without hemisphere letters: latitude first
    rf"(?=[^\u00b0]*\u00b0[^\u00b0]*\u00b0){_angle(1)}(?:\s*[,;/]\s*|\s+){_angle(2)}",
))


def _from_pair(m: "re.Match[str]") -> tuple[float, float]:
    values, axes = [], []
    groups = m.groupdict()
    for i in (1, 2):
        minutes, seconds = float(groups[f"m{i}"] or 0), float(groups[f"s{i}"] or 0)
        if minutes >= 60 or seconds >= 60:
            raise GISError("minutes and seconds must be below 60")
        value = float(groups[f"d{i}"]) + minutes / 60.0 + seconds / 3600.0
        hemi = groups.get(f"h{i}")
        if groups[f"sign{i}"] == "-" or hemi in ("S", "W"):
            value = -value
        values.append(value)
        axes.append(("lat" if hemi in ("N", "S") else "lon") if hemi else ("lat", "lon")[i - 1])
    if sorted(axes) != ["lat", "lon"]:
        raise GISError("location needs one latitude (N/S) and one longitude (E/W)")
    lat, lon = values if axes[0] == "lat" else values[::-1]
    if abs(lat) > 90:
        raise GISError(f"latitude out of range: {lat}")
    if abs(lon) > 180:
        raise GISError(f"longitude out of range: {lon}")
    return lon, lat



# --------------------------------------------------------------------------- #
# Coordinates
# --------------------------------------------------------------------------- #
class CoordinateConverter:
    """Source CRS <-> WGS84 <-> UTM conversions (cached pyproj transformers)."""

    def __init__(self, source_crs: str):
        self._src = CRS.from_user_input(source_crs)
        self._to_wgs = Transformer.from_crs(self._src, "EPSG:4326", always_xy=True)
        self._from_wgs = Transformer.from_crs("EPSG:4326", self._src, always_xy=True)
        self._utm: dict[int, Transformer] = {}

    def to_wgs84(self, x: float, y: float) -> tuple[float, float]:
        lon, lat = self._to_wgs.transform(x, y)
        return float(lon), float(lat)

    def from_wgs84(self, lon: float, lat: float) -> tuple[float, float]:
        x, y = self._from_wgs.transform(lon, lat)
        return float(x), float(y)

    @staticmethod
    def utm_zone(lon: float, lat: float) -> int:
        zone = int(math.floor((lon + 180.0) / 6.0)) % 60 + 1
        if 56.0 <= lat < 64.0 and 3.0 <= lon < 12.0:
            return 32  # Norway exception
        if 72.0 <= lat < 84.0:  # Svalbard exceptions
            for lo, hi, z in ((0, 9, 31), (9, 21, 33), (21, 33, 35), (33, 42, 37)):
                if lo <= lon < hi:
                    return z
        return zone

    def to_utm(self, lon: float, lat: float) -> tuple[float, float, str]:
        zone = self.utm_zone(lon, lat)
        epsg = (32600 if lat >= 0 else 32700) + zone
        tr = self._utm.get(epsg)
        if tr is None:
            tr = Transformer.from_crs("EPSG:4326", f"EPSG:{epsg}", always_xy=True)
            self._utm[epsg] = tr
        e, n = tr.transform(lon, lat)
        return float(e), float(n), f"{zone}{'N' if lat >= 0 else 'S'}"


@dataclass(frozen=True)
class GeoMeta:
    """Georeferencing of a pixel grid (picklable, safe to hand to the UI)."""

    width: int
    height: int
    crs: str
    affine: Affine
    driver: str
    bands: int = 3

    def pixel_to_crs(self, px: float, py: float) -> tuple[float, float]:
        x, y = self.affine * (px, py)
        return float(x), float(y)

    def crs_to_pixel(self, x: float, y: float) -> tuple[float, float]:
        px, py = ~self.affine * (x, y)
        return float(px), float(py)

    def map_pixel_to(self, other: "GeoMeta", px: float, py: float) -> tuple[float, float]:
        """Map a pixel of this grid onto ``other`` (both in the same CRS)."""
        x, y = self.pixel_to_crs(px, py)
        return other.crs_to_pixel(x, y)

    def converter(self) -> CoordinateConverter:
        return CoordinateConverter(self.crs)


# --------------------------------------------------------------------------- #
# Grid tiling
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class Tile:
    col: int
    row: int
    x: int
    y: int
    w: int
    h: int


def _axis_positions(length: int, size: int, stride: int) -> list[tuple[int, int]]:
    if length <= size:
        return [(0, length)]
    out: list[tuple[int, int]] = []
    pos = 0
    while True:
        if pos + size >= length:
            out.append((length - size, size))  # last tile snapped to the edge
            break
        out.append((pos, size))
        pos += stride
    return out


def _stride(tile_size: int, overlap: float) -> int:
    if tile_size <= 0:
        raise ValueError("tile_size must be positive")
    if not 0.0 <= overlap < 0.9:
        raise ValueError("overlap must be in [0, 0.9)")
    return max(1, int(tile_size * (1.0 - overlap)))


def count_tiles(width: int, height: int, tile_size: int, overlap: float = 0.2) -> int:
    stride = _stride(tile_size, overlap)
    return len(_axis_positions(width, tile_size, stride)) * len(_axis_positions(height, tile_size, stride))


def iter_grid(
    width: int,
    height: int,
    tile_size: int,
    overlap: float = 0.2,
    origin: tuple[int, int] = (0, 0),
) -> Iterator[Tile]:
    """Yield overlapping tiles covering a ``width`` x ``height`` area at ``origin``."""
    stride = _stride(tile_size, overlap)
    xs = _axis_positions(width, tile_size, stride)
    ys = _axis_positions(height, tile_size, stride)
    ox, oy = origin
    for r, (y, h) in enumerate(ys):
        for c, (x, w) in enumerate(xs):
            yield Tile(c, r, ox + x, oy + y, w, h)


# --------------------------------------------------------------------------- #
# Raster sources
# --------------------------------------------------------------------------- #
class RasterSource(ABC):
    meta: GeoMeta

    @abstractmethod
    def read_window(self, x: int, y: int, w: int, h: int) -> np.ndarray:
        """Return an (h, w, 3) uint8 RGB array for the pixel window."""

    @abstractmethod
    def preview(self, max_dim: int) -> tuple[np.ndarray, GeoMeta]:
        """Return a reduced-resolution RGB overview and its own georeferencing."""

    @abstractmethod
    def close(self) -> None: ...

    def __enter__(self) -> "RasterSource":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def _clamp(self, x: int, y: int, w: int, h: int) -> tuple[int, int, int, int]:
        x0, y0 = max(0, int(x)), max(0, int(y))
        x1 = min(self.meta.width, int(x) + int(w))
        y1 = min(self.meta.height, int(y) + int(h))
        if x1 <= x0 or y1 <= y0:
            raise GISError("requested window lies outside the raster")
        return x0, y0, x1 - x0, y1 - y0

    def window_for_bbox(self, bbox: BoundingBox) -> tuple[int, int, int, int]:
        """Convert a lon/lat bbox to a clamped pixel window (x, y, w, h)."""
        conv = self.meta.converter()
        corners = (
            (bbox.min_x, bbox.min_y), (bbox.min_x, bbox.max_y),
            (bbox.max_x, bbox.min_y), (bbox.max_x, bbox.max_y),
        )
        xs: list[float] = []
        ys: list[float] = []
        for lon, lat in corners:
            px, py = self.meta.crs_to_pixel(*conv.from_wgs84(lon, lat))
            if not (math.isfinite(px) and math.isfinite(py)):
                raise GISError("bbox cannot be projected into the raster CRS")
            xs.append(px)
            ys.append(py)
        x0 = max(0, int(math.floor(min(xs))))
        y0 = max(0, int(math.floor(min(ys))))
        x1 = min(self.meta.width, int(math.ceil(max(xs))))
        y1 = min(self.meta.height, int(math.ceil(max(ys))))
        if x1 <= x0 or y1 <= y0:
            raise GISError("bbox does not intersect the raster")
        return x0, y0, x1 - x0, y1 - y0


class GeoTiffSource(RasterSource):
    """GeoTIFF via Rasterio/GDAL with memory-mapped I/O where the file allows it."""

    def __init__(self, path: Path | str):
        self.path = Path(path)
        self._stack = ExitStack()
        try:
            self._stack.enter_context(rasterio.Env(**GDAL_OPTIONS))
            self._ds = self._stack.enter_context(rasterio.open(self.path))
        except Exception as exc:
            self._stack.close()
            raise GISError(f"cannot open {self.path.name}: {exc}") from exc
        ds = self._ds
        if ds.crs is None or ds.transform.is_identity:
            self._stack.close()
            raise GISError(f"{self.path.name} is not georeferenced (missing CRS/transform)")
        self._bands = [1, 2, 3] if ds.count >= 3 else [1]
        self._stretch: Optional[tuple[np.ndarray, np.ndarray]] = None
        self.meta = GeoMeta(ds.width, ds.height, ds.crs.to_string(), ds.transform, "GTiff", ds.count)
        log.info("opened GeoTIFF %s (%dx%d, %d band(s), %s)", self.path.name, ds.width, ds.height, ds.count, ds.dtypes[0])

    def _get_stretch(self) -> tuple[np.ndarray, np.ndarray]:
        if self._stretch is None:
            ds = self._ds
            scale = min(1.0, 1024.0 / max(ds.width, ds.height))
            ow, oh = max(1, round(ds.width * scale)), max(1, round(ds.height * scale))
            sample = ds.read(self._bands, out_shape=(len(self._bands), oh, ow), resampling=Resampling.nearest)
            sample = sample.astype(np.float32)
            lo = np.zeros(len(self._bands), np.float32)
            hi = np.ones(len(self._bands), np.float32)
            for i in range(len(self._bands)):
                band = sample[i]
                vals = band[band > 0] if (band > 0).any() else band.ravel()
                lo[i], hi[i] = np.percentile(vals, (2, 98))
                if hi[i] <= lo[i]:
                    hi[i] = lo[i] + 1.0
            self._stretch = (lo, hi)
        return self._stretch

    def _to_rgb8(self, arr: np.ndarray) -> np.ndarray:
        if arr.dtype != np.uint8:
            lo, hi = self._get_stretch()
            scaled = (arr.astype(np.float32) - lo[:, None, None]) / (hi - lo)[:, None, None]
            arr = np.clip(scaled * 255.0, 0, 255).astype(np.uint8)
        if arr.shape[0] == 1:
            arr = np.repeat(arr, 3, axis=0)
        return np.ascontiguousarray(np.moveaxis(arr, 0, -1))

    def read_window(self, x: int, y: int, w: int, h: int) -> np.ndarray:
        x, y, w, h = self._clamp(x, y, w, h)
        arr = self._ds.read(self._bands, window=Window(x, y, w, h))
        return self._to_rgb8(arr)

    def preview(self, max_dim: int) -> tuple[np.ndarray, GeoMeta]:
        m = self.meta
        scale = min(1.0, max_dim / max(m.width, m.height))
        ow, oh = max(1, round(m.width * scale)), max(1, round(m.height * scale))
        arr = self._ds.read(
            self._bands, out_shape=(len(self._bands), oh, ow), resampling=Resampling.average
        )
        pmeta = GeoMeta(ow, oh, m.crs, m.affine * Affine.scale(m.width / ow, m.height / oh), m.driver, m.bands)
        return self._to_rgb8(arr), pmeta

    def close(self) -> None:
        self._stack.close()


class MBTilesSource(RasterSource):
    """Raster MBTiles (PNG/JPEG) exposed as a Web-Mercator pixel grid at one zoom."""

    def __init__(self, path: Path | str, zoom: Optional[int] = None):
        self.path = Path(path)
        try:
            uri = self.path.resolve().as_uri() + "?mode=ro"
            self._conn = sqlite3.connect(uri, uri=True, check_same_thread=False)
            self._conn.execute(f"PRAGMA mmap_size={SQLITE_MMAP_BYTES}")
            self._conn.execute("PRAGMA query_only=ON")
            self._zooms = [r[0] for r in self._conn.execute("SELECT DISTINCT zoom_level FROM tiles ORDER BY zoom_level")]
            fmt_row = self._conn.execute("SELECT value FROM metadata WHERE name='format'").fetchone()
        except sqlite3.Error as exc:
            raise GISError(f"cannot open {self.path.name} as MBTiles: {exc}") from exc
        if not self._zooms:
            self._conn.close()
            raise GISError("MBTiles file contains no tiles")
        if fmt_row and str(fmt_row[0]).lower() in ("pbf", "mvt"):
            self._conn.close()
            raise GISError("vector (pbf) MBTiles are not supported; a raster tileset is required")

        self.zoom = self._zooms[-1] if zoom is None else zoom
        if self.zoom not in self._zooms:
            self._conn.close()
            raise GISError(f"zoom level {zoom} not present in {self.path.name}")
        cmin, cmax, rmin, rmax = self._extent(self.zoom)
        self._n = 1 << self.zoom
        self._col0 = cmin
        self._row0 = self._n - 1 - rmax  # XYZ row of the top-most tile
        res = 2.0 * MERCATOR_HALF / (TILE_PX * self._n)
        affine = Affine(
            res, 0.0, -MERCATOR_HALF + cmin * TILE_PX * res,
            0.0, -res, MERCATOR_HALF - self._row0 * TILE_PX * res,
        )
        self.meta = GeoMeta((cmax - cmin + 1) * TILE_PX, (rmax - rmin + 1) * TILE_PX, "EPSG:3857", affine, "MBTiles", 3)
        log.info("opened MBTiles %s (z%d, %dx%d px)", self.path.name, self.zoom, self.meta.width, self.meta.height)

    def _extent(self, zoom: int) -> tuple[int, int, int, int]:
        row = self._conn.execute(
            "SELECT MIN(tile_column), MAX(tile_column), MIN(tile_row), MAX(tile_row) "
            "FROM tiles WHERE zoom_level=?", (zoom,)
        ).fetchone()
        if row is None or row[0] is None:
            raise GISError(f"no tiles at zoom {zoom}")
        return int(row[0]), int(row[1]), int(row[2]), int(row[3])

    @staticmethod
    def _decode(blob: bytes) -> Optional[np.ndarray]:
        img = cv2.imdecode(np.frombuffer(blob, np.uint8), cv2.IMREAD_COLOR)
        if img is None:
            return None
        if img.shape[:2] != (TILE_PX, TILE_PX):
            img = cv2.resize(img, (TILE_PX, TILE_PX), interpolation=cv2.INTER_AREA)
        return cv2.cvtColor(img, cv2.COLOR_BGR2RGB)

    def read_window(self, x: int, y: int, w: int, h: int) -> np.ndarray:
        x, y, w, h = self._clamp(x, y, w, h)
        out = np.zeros((h, w, 3), np.uint8)
        tx0, tx1 = x // TILE_PX, (x + w - 1) // TILE_PX
        ty0, ty1 = y // TILE_PX, (y + h - 1) // TILE_PX
        tms_hi = self._n - 1 - (self._row0 + ty0)
        tms_lo = self._n - 1 - (self._row0 + ty1)
        cur = self._conn.execute(
            "SELECT tile_column, tile_row, tile_data FROM tiles WHERE zoom_level=? "
            "AND tile_column BETWEEN ? AND ? AND tile_row BETWEEN ? AND ?",
            (self.zoom, self._col0 + tx0, self._col0 + tx1, tms_lo, tms_hi),
        )
        for col, tms_row, blob in cur:
            img = self._decode(blob)
            if img is None:
                continue
            gx0 = (col - self._col0) * TILE_PX
            gy0 = (self._n - 1 - tms_row - self._row0) * TILE_PX
            ix0, iy0 = max(x, gx0), max(y, gy0)
            ix1, iy1 = min(x + w, gx0 + TILE_PX), min(y + h, gy0 + TILE_PX)
            if ix1 <= ix0 or iy1 <= iy0:
                continue
            out[iy0 - y:iy1 - y, ix0 - x:ix1 - x] = img[iy0 - gy0:iy1 - gy0, ix0 - gx0:ix1 - gx0]
        return out

    def _render_reduced(self, out_w: int, out_h: int) -> np.ndarray:
        """Compose the whole extent at reduced size, one decoded tile at a time."""
        sx, sy = out_w / self.meta.width, out_h / self.meta.height
        canvas = np.zeros((out_h, out_w, 3), np.uint8)
        cur = self._conn.execute(
            "SELECT tile_column, tile_row, tile_data FROM tiles WHERE zoom_level=?", (self.zoom,)
        )
        for col, tms_row, blob in cur:
            img = self._decode(blob)
            if img is None:
                continue
            gx0 = (col - self._col0) * TILE_PX
            gy0 = (self._n - 1 - tms_row - self._row0) * TILE_PX
            dx0, dx1 = round(gx0 * sx), min(out_w, round((gx0 + TILE_PX) * sx))
            dy0, dy1 = round(gy0 * sy), min(out_h, round((gy0 + TILE_PX) * sy))
            if dx1 <= dx0 or dy1 <= dy0:
                continue
            canvas[dy0:dy1, dx0:dx1] = cv2.resize(img, (dx1 - dx0, dy1 - dy0), interpolation=cv2.INTER_AREA)
        return canvas

    def preview(self, max_dim: int) -> tuple[np.ndarray, GeoMeta]:
        best = self._zooms[0]
        for z in self._zooms:  # highest zoom whose full extent stays modest
            c0, c1, r0, r1 = self._extent(z)
            if max(c1 - c0 + 1, r1 - r0 + 1) * TILE_PX <= max_dim * 2:
                best = z
        src: MBTilesSource = self if best == self.zoom else MBTilesSource(self.path, best)
        try:
            m = src.meta
            scale = min(1.0, max_dim / max(m.width, m.height))
            ow, oh = max(1, round(m.width * scale)), max(1, round(m.height * scale))
            img = src._render_reduced(ow, oh)
            pmeta = GeoMeta(ow, oh, m.crs, m.affine * Affine.scale(m.width / ow, m.height / oh), m.driver, 3)
        finally:
            if src is not self:
                src.close()
        return img, pmeta

    def close(self) -> None:
        try:
            self._conn.close()
        except sqlite3.Error:
            pass


# --------------------------------------------------------------------------- #
# Factory helpers
# --------------------------------------------------------------------------- #
def open_source(path: Path | str) -> RasterSource:
    p = Path(path)
    if not p.is_file():
        raise GISError(f"file not found: {p}")
    suffix = p.suffix.lower()
    if suffix == ".mbtiles":
        return MBTilesSource(p)
    return GeoTiffSource(p)  # .tif/.tiff/.gtiff/.vrt and anything else GDAL can read


def load_map_preview(path: str, max_dim: int = 3072) -> tuple[GeoMeta, np.ndarray, GeoMeta]:
    """Open a map, build an overview, close it. Safe to run in a worker thread."""
    with open_source(path) as src:
        img, pmeta = src.preview(max_dim)
        return src.meta, img, pmeta
