"""V2: multi-temporal change detection between two georeferenced rasters.

Pipeline (all chunked, so RAM stays at a few chunk-sized arrays):
  1. The "after" raster defines the reference pixel grid; the "before" raster is
     resampled onto it chunk by chunk through a 4-corner perspective warp that
     is derived from the georeferencing (so different CRS, resolution and
     GeoTIFF/MBTiles mixes all work).
  2. Residual mis-registration is removed per chunk by sub-pixel phase correlation.
  3. The "before" chunk is radiometrically matched to the "after" chunk
     (per-channel mean/std), then a score map combines colour difference and
     gradient (structural) difference.
  4. A robust threshold (user sensitivity, floored by median + k*MAD of the
     chunk), morphology and connected components give candidate regions that are
     filtered by minimum real-world area and merged across chunk borders.
  5. Each region is returned with its pixel box, WGS84 / UTM position, area in
     m^2, score and the acquisition timestamps of both rasters.
"""
from __future__ import annotations

import logging
import math
import sqlite3
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional

import cv2
import numpy as np
import rasterio

from gis_engine import (
    BoundingBox, CoordinateConverter, GeoMeta, GISError, RasterSource, count_tiles, iter_grid, open_source,
)
from qt_compat import QtCore, Signal, Slot
from secure_vault import Vault

log = logging.getLogger("v0gis.change")

_TIME_TAGS = (
    "TIFFTAG_DATETIME", "ACQUISITIONDATETIME", "ACQUISITION_DATE", "DATETIME", "EXIF_DateTimeOriginal",
    "EXIF_DateTimeDigitized", "DATE_ACQUIRED", "SENSING_TIME",
)
_MBTILES_TIME_KEYS = ("timestamp", "acquisition_date", "datetime", "date", "created", "updated")
_TIME_FORMATS = (
    "%Y:%m:%d %H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M:%S.%f",
    "%Y-%m-%d", "%Y:%m:%d", "%Y%m%d", "%Y%m%dT%H%M%S",
)


# --------------------------------------------------------------------------- #
# Data types
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class ChangeParams:
    before_path: str
    after_path: str                      # also the reference grid shown in the UI
    sensitivity: float = 0.5             # 0..1, higher = more (and weaker) changes
    min_area_m2: float = 25.0
    chunk: int = 1024                    # core size in reference pixels
    margin: int = 24                     # context around each chunk
    max_shift_px: float = 12.0           # largest residual shift that is corrected
    align: bool = True
    bbox: Optional[BoundingBox] = None   # lon/lat region of interest


@dataclass(frozen=True)
class Change:
    x1: float
    y1: float
    x2: float
    y2: float
    score: float
    area_m2: float
    lat: float
    lon: float
    utm_easting: float
    utm_northing: float
    utm_zone: str
    t_before: str
    t_after: str

    def as_row(self) -> dict:
        """Row compatible with ``DetectionRepository.add_many``."""
        return {
            "class_id": -1, "label": "change", "confidence": self.score,
            "lat": self.lat, "lon": self.lon,
            "utm_easting": self.utm_easting, "utm_northing": self.utm_northing, "utm_zone": self.utm_zone,
            "px_x1": self.x1, "px_y1": self.y1, "px_x2": self.x2, "px_y2": self.y2,
        }


@dataclass
class ChangeResult:
    changes: list
    tiles_scanned: int
    tiles_total: int
    cancelled: bool
    t_before: str
    t_after: str
    time_warning: str = ""


# --------------------------------------------------------------------------- #
# Timestamps
# --------------------------------------------------------------------------- #
def _parse_time(text: str) -> Optional[datetime]:
    text = (text or "").strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        dt = None
        for fmt in _TIME_FORMATS:
            try:
                dt = datetime.strptime(text, fmt)
                break
            except ValueError:
                continue
    if dt is None:
        return None
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def read_acquisition_time(path: str | Path) -> tuple[str, str]:
    """Return (ISO-8601 UTC timestamp, origin). Origin is "metadata" or "file-mtime"."""
    p = Path(path)
    found: Optional[datetime] = None
    try:
        if p.suffix.lower() == ".mbtiles":
            conn = sqlite3.connect(p.resolve().as_uri() + "?mode=ro", uri=True)
            try:
                meta = dict(conn.execute("SELECT name, value FROM metadata").fetchall())
            finally:
                conn.close()
            for key in _MBTILES_TIME_KEYS:
                found = _parse_time(str(meta.get(key, "")))
                if found:
                    break
        else:
            with rasterio.open(p) as ds:
                tags = {k.upper(): v for k, v in ds.tags().items()}
            for key in _TIME_TAGS:
                found = _parse_time(str(tags.get(key.upper(), "")))
                if found:
                    break
    except Exception as exc:
        log.debug("no acquisition metadata in %s: %s", p.name, exc)
    if found:
        return found.isoformat(timespec="seconds"), "metadata"
    mtime = datetime.fromtimestamp(p.stat().st_mtime, tz=timezone.utc)
    return mtime.isoformat(timespec="seconds"), "file-mtime"


# --------------------------------------------------------------------------- #
# Geometry helpers
# --------------------------------------------------------------------------- #
def pixel_size_m(meta: GeoMeta, conv: CoordinateConverter, x: float, y: float) -> tuple[float, float]:
    """Ground size in metres of one pixel (width, height) around pixel (x, y)."""
    pts = []
    for dx, dy in ((0.0, 0.0), (1.0, 0.0), (0.0, 1.0)):
        lon, lat = conv.to_wgs84(*meta.pixel_to_crs(x + dx, y + dy))
        pts.append(conv.to_utm(lon, lat))
    (e0, n0, z0), (e1, n1, z1), (e2, n2, z2) = pts
    if not (z0 == z1 == z2):  # straddling a zone boundary: fall back to a spherical estimate
        lat0 = math.radians(conv.to_wgs84(*meta.pixel_to_crs(x, y))[1])
        lon0, _ = conv.to_wgs84(*meta.pixel_to_crs(x, y))
        lon1, lat1 = conv.to_wgs84(*meta.pixel_to_crs(x + 1, y))
        lon2, lat2 = conv.to_wgs84(*meta.pixel_to_crs(x, y + 1))
        k = 111320.0
        return (
            math.hypot((lon1 - lon0) * k * math.cos(lat0), (lat1 - math.degrees(lat0)) * k),
            math.hypot((lon2 - lon0) * k * math.cos(lat0), (lat2 - math.degrees(lat0)) * k),
        )
    return math.hypot(e1 - e0, n1 - n0), math.hypot(e2 - e0, n2 - n0)


class _Resampler:
    """Reads the "before" raster onto windows of the reference grid."""

    def __init__(self, ref: RasterSource, other: RasterSource):
        self.ref, self.other = ref, other
        self._same_crs = ref.meta.crs == other.meta.crs
        self._ref_conv = ref.meta.converter()
        self._other_conv = other.meta.converter()

    def _to_other(self, px: float, py: float) -> tuple[float, float]:
        x, y = self.ref.meta.pixel_to_crs(px, py)
        if not self._same_crs:
            lon, lat = self._ref_conv.to_wgs84(x, y)
            x, y = self._other_conv.from_wgs84(lon, lat)
        return self.other.meta.crs_to_pixel(x, y)

    def scale_probe(self, x: int, y: int, w: int, h: int) -> float:
        """How many "other" pixels cover one reference pixel (linear ratio)."""
        a, b = self._to_other(x, y), self._to_other(x + w, y + h)
        return max(abs(b[0] - a[0]) / max(w, 1), abs(b[1] - a[1]) / max(h, 1), 1e-6)

    def read(self, x: int, y: int, w: int, h: int) -> tuple[np.ndarray, np.ndarray]:
        """Return (other resampled to the w x h window, coverage mask uint8)."""
        corners = [(x, y), (x + w, y), (x + w, y + h), (x, y + h)]
        mapped = [self._to_other(cx, cy) for cx, cy in corners]
        if not all(math.isfinite(v) for p in mapped for v in p):
            raise GISError("window cannot be projected into the other raster")
        meta = self.other.meta
        bx0 = max(0, int(math.floor(min(p[0] for p in mapped))) - 2)
        by0 = max(0, int(math.floor(min(p[1] for p in mapped))) - 2)
        bx1 = min(meta.width, int(math.ceil(max(p[0] for p in mapped))) + 2)
        by1 = min(meta.height, int(math.ceil(max(p[1] for p in mapped))) + 2)
        if bx1 <= bx0 or by1 <= by0:
            return np.zeros((h, w, 3), np.uint8), np.zeros((h, w), np.uint8)
        win = self.other.read_window(bx0, by0, bx1 - bx0, by1 - by0)
        src = np.array([(px - bx0, py - by0) for px, py in mapped], np.float32)
        ds = max(win.shape[1] / w, win.shape[0] / h)
        if ds > 1.5:  # shrink first so the warp does not alias
            nw, nh = max(1, int(round(win.shape[1] / ds))), max(1, int(round(win.shape[0] / ds)))
            win = cv2.resize(win, (nw, nh), interpolation=cv2.INTER_AREA)
            src *= np.array([nw / (bx1 - bx0), nh / (by1 - by0)], np.float32)
        dst = np.array([(0, 0), (w, 0), (w, h), (0, h)], np.float32)
        M = cv2.getPerspectiveTransform(src, dst)
        out = cv2.warpPerspective(win, M, (w, h), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT)
        cover = cv2.warpPerspective(
            np.full(win.shape[:2], 255, np.uint8), M, (w, h), flags=cv2.INTER_NEAREST,
            borderMode=cv2.BORDER_CONSTANT,
        )
        return out, cover


# --------------------------------------------------------------------------- #
# Core image analysis (pure functions, unit-testable)
# --------------------------------------------------------------------------- #
def estimate_shift(a_gray: np.ndarray, b_gray: np.ndarray) -> tuple[float, float, float]:
    """Sub-pixel translation (dx, dy) such that shifting ``b`` by (-dx, -dy) matches ``a``,
    plus the phase-correlation response (0..1)."""
    h, w = a_gray.shape
    if h < 32 or w < 32:
        return 0.0, 0.0, 0.0
    window = cv2.createHanningWindow((w, h), cv2.CV_32F)
    (dx, dy), response = cv2.phaseCorrelate(a_gray.astype(np.float32), b_gray.astype(np.float32), window)
    return float(dx), float(dy), float(response)


def align_translation(a: np.ndarray, b: np.ndarray, valid: np.ndarray, max_shift: float) -> tuple[np.ndarray, float, float]:
    """Return b translated onto a (when a reliable small shift is found) and the shift used."""
    ga = cv2.cvtColor(a, cv2.COLOR_RGB2GRAY)
    gb = cv2.cvtColor(b, cv2.COLOR_RGB2GRAY)
    if not valid.any() or float(ga[valid].std()) < 2.0 or float(gb[valid].std()) < 2.0:
        return b, 0.0, 0.0
    dx, dy, response = estimate_shift(ga, gb)
    if response < 0.05 or math.hypot(dx, dy) > max_shift or math.hypot(dx, dy) < 0.15:
        return b, 0.0, 0.0
    M = np.array([[1.0, 0.0, -dx], [0.0, 1.0, -dy]], np.float32)
    h, w = b.shape[:2]
    return cv2.warpAffine(b, M, (w, h), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE), dx, dy


def score_map(a: np.ndarray, b: np.ndarray, valid: np.ndarray) -> np.ndarray:
    """Change score in [0, 255] per pixel (colour + gradient difference)."""
    af = cv2.GaussianBlur(a, (5, 5), 0).astype(np.float32)
    bf = cv2.GaussianBlur(b, (5, 5), 0).astype(np.float32)
    if int(valid.sum()) < 256:
        return np.zeros(a.shape[:2], np.float32)
    for c in range(3):  # radiometric matching of "before" to "after"
        av, bv = af[..., c][valid], bf[..., c][valid]
        sb = float(bv.std())
        gain = float(av.std()) / sb if sb > 1e-3 else 1.0
        bf[..., c] = (bf[..., c] - float(bv.mean())) * np.clip(gain, 0.25, 4.0) + float(av.mean())
    color = np.abs(af - bf).mean(axis=2)
    ga = cv2.cvtColor(af.astype(np.uint8), cv2.COLOR_RGB2GRAY).astype(np.float32)
    gb = cv2.cvtColor(np.clip(bf, 0, 255).astype(np.uint8), cv2.COLOR_RGB2GRAY).astype(np.float32)
    mag_a = cv2.magnitude(cv2.Sobel(ga, cv2.CV_32F, 1, 0, ksize=3), cv2.Sobel(ga, cv2.CV_32F, 0, 1, ksize=3))
    mag_b = cv2.magnitude(cv2.Sobel(gb, cv2.CV_32F, 1, 0, ksize=3), cv2.Sobel(gb, cv2.CV_32F, 0, 1, ksize=3))
    grad = np.clip(np.abs(mag_a - mag_b) / 4.0, 0, 255)
    score = 0.65 * color + 0.35 * grad
    score[~valid] = 0.0
    return score.astype(np.float32)


def segment_changes(
    score: np.ndarray, valid: np.ndarray, sensitivity: float, min_area_px: float,
) -> list[tuple[int, int, int, int, float, int]]:
    """Threshold + morphology + connected components.

    Returns (x1, y1, x2, y2, mean_score, pixel_area) tuples in chunk coordinates."""
    vals = score[valid]
    if vals.size < 256:
        return []
    median = float(np.median(vals))
    mad = float(np.median(np.abs(vals - median)))
    thr = max(75.0 - 55.0 * float(np.clip(sensitivity, 0.0, 1.0)), median + 5.0 * 1.4826 * mad)
    mask = ((score >= thr) & valid).astype(np.uint8) * 255
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3)))
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (7, 7)))
    n, _labels, stats, _centroids = cv2.connectedComponentsWithStats(mask, connectivity=8)
    comps = []
    for i in range(1, n):
        x, y, w, h, area = (int(v) for v in stats[i])
        if area < min_area_px:
            continue
        sel = _labels[y:y + h, x:x + w] == i
        comps.append((x, y, x + w, y + h, float(score[y:y + h, x:x + w][sel].mean()), area))
    return comps


def merge_boxes(boxes: list[list[float]], pad: float = 2.0) -> list[list[float]]:
    """Union boxes that overlap or lie within ``pad`` pixels (chunk-border duplicates).

    Each box is [x1, y1, x2, y2, score_sum, pixel_area]; score_sum is area-weighted."""
    boxes = [list(b) for b in boxes]
    merged = True
    while merged:
        merged = False
        out: list[list[float]] = []
        for b in boxes:
            for o in out:
                if b[0] <= o[2] + pad and o[0] <= b[2] + pad and b[1] <= o[3] + pad and o[1] <= b[3] + pad:
                    o[0], o[1] = min(o[0], b[0]), min(o[1], b[1])
                    o[2], o[3] = max(o[2], b[2]), max(o[3], b[3])
                    o[4] += b[4]
                    o[5] += b[5]
                    merged = True
                    break
            else:
                out.append(b)
        boxes = out
    return boxes


# --------------------------------------------------------------------------- #
# Detector
# --------------------------------------------------------------------------- #
class ChangeDetector:
    def __init__(self, params: ChangeParams):
        self.p = params

    def run(
        self,
        before: RasterSource,
        after: RasterSource,
        t_before: str,
        t_after: str,
        progress: Optional[Callable[[int, int], None]] = None,
        cancel: Optional[threading.Event] = None,
    ) -> ChangeResult:
        p = self.p
        ref_meta = after.meta
        conv = ref_meta.converter()
        region = after.window_for_bbox(p.bbox) if p.bbox else (0, 0, ref_meta.width, ref_meta.height)
        rx, ry, rw, rh = region
        resampler = _Resampler(after, before)

        ratio = resampler.scale_probe(rx + rw // 2, ry + rh // 2, min(256, rw), min(256, rh))
        chunk = int(np.clip(p.chunk / max(1.0, ratio), 256, p.chunk))  # bound the "before" window size
        total = count_tiles(rw, rh, chunk, 0.0)
        gsd_x, gsd_y = pixel_size_m(ref_meta, conv, rx + rw / 2, ry + rh / 2)
        min_area_px = max(4.0, p.min_area_m2 / max(gsd_x * gsd_y, 1e-9))
        log.info("change scan: %d tile(s) of %d px, gsd %.3fx%.3f m, min area %.0f px", total, chunk, gsd_x, gsd_y, min_area_px)

        boxes: list[list[float]] = []
        scanned = 0
        cancelled = False
        for tile in iter_grid(rw, rh, chunk, 0.0, origin=(rx, ry)):
            if cancel is not None and cancel.is_set():
                cancelled = True
                break
            wx0, wy0 = max(0, tile.x - p.margin), max(0, tile.y - p.margin)
            wx1 = min(ref_meta.width, tile.x + tile.w + p.margin)
            wy1 = min(ref_meta.height, tile.y + tile.h + p.margin)
            ww, wh = wx1 - wx0, wy1 - wy0
            a = after.read_window(wx0, wy0, ww, wh)
            b, cover = resampler.read(wx0, wy0, ww, wh)
            valid = (cover > 0) & a.any(axis=2) & b.any(axis=2)
            valid = cv2.erode(valid.astype(np.uint8), np.ones((5, 5), np.uint8)).astype(bool)
            if valid.sum() >= 256:
                if p.align:
                    b, _dx, _dy = align_translation(a, b, valid, p.max_shift_px)
                score = score_map(a, b, valid)
                for x1, y1, x2, y2, mean_score, area in segment_changes(score, valid, p.sensitivity, min_area_px):
                    cx, cy = (x1 + x2) / 2 + wx0, (y1 + y2) / 2 + wy0
                    if not (tile.x <= cx < tile.x + tile.w and tile.y <= cy < tile.y + tile.h):
                        continue  # owned by the neighbouring chunk (margin only gives context)
                    boxes.append([x1 + wx0, y1 + wy0, x2 + wx0, y2 + wy0, mean_score * area, float(area)])
            scanned += 1
            if progress:
                progress(scanned, total)

        changes: list[Change] = []
        for x1, y1, x2, y2, score_sum, area in sorted(merge_boxes(boxes), key=lambda b: -b[4]):
            cx, cy = (x1 + x2) / 2.0, (y1 + y2) / 2.0
            try:
                lon, lat = conv.to_wgs84(*ref_meta.pixel_to_crs(cx, cy))
                e, n, zone = conv.to_utm(lon, lat)
            except Exception as exc:
                log.debug("georeferencing failed: %s", exc)
                continue
            if not all(math.isfinite(v) for v in (lon, lat, e, n)):
                continue
            changes.append(Change(
                float(x1), float(y1), float(x2), float(y2), float(score_sum / max(area, 1.0)),
                float(area * gsd_x * gsd_y), lat, lon, e, n, zone, t_before, t_after,
            ))
        return ChangeResult(changes, scanned, total, cancelled, t_before, t_after)


# --------------------------------------------------------------------------- #
# Qt worker (runs off the UI thread; same signal contract as ScanWorker)
# --------------------------------------------------------------------------- #
class ChangeWorker(QtCore.QObject):
    progress = Signal(int, int)
    log = Signal(str, str)          # level, message
    result = Signal(object)         # list[Change]
    failed = Signal(str)
    done = Signal(int, int, bool)   # scan_id, change_count, cancelled

    def __init__(self, params: ChangeParams, vault: Vault):
        super().__init__()
        self._params = params
        self._vault = vault
        self._cancel = threading.Event()
        self._scan_id: Optional[int] = None

    def cancel(self) -> None:
        self._cancel.set()

    def _emit(self, level: str, message: str) -> None:
        self.log.emit(level, message)
        try:
            self._vault.logs.add(self._scan_id, level, message)
        except Exception:
            pass  # vault may have been wiped mid-run

    @Slot()
    def run(self) -> None:
        p = self._params
        count = 0
        cancelled = False
        before: Optional[RasterSource] = None
        after: Optional[RasterSource] = None
        try:
            t_before, o_before = read_acquisition_time(p.before_path)
            t_after, o_after = read_acquisition_time(p.after_path)
            self._scan_id = self._vault.scans.create(
                p.after_path, "change-detector", "change",
                {"before": p.before_path, "t_before": t_before, "t_after": t_after,
                 "time_origin": [o_before, o_after], "sensitivity": p.sensitivity,
                 "min_area_m2": p.min_area_m2, "align": p.align,
                 "bbox": None if p.bbox is None else (p.bbox.min_x, p.bbox.min_y, p.bbox.max_x, p.bbox.max_y)},
            )
            self._emit("INFO", f"change scan #{self._scan_id}: before {t_before} ({o_before}), after {t_after} ({o_after})")
            if t_before >= t_after:
                self._emit("WARNING", "the 'before' raster is not older than the 'after' raster; results are still valid but reversed in time")
            before, after = open_source(p.before_path), open_source(p.after_path)
            step_state = {"last": -1}

            def on_progress(done: int, total: int) -> None:
                self.progress.emit(done, total)
                pct = 100 * done // max(1, total)
                if pct // 20 != step_state["last"] and done != total:
                    step_state["last"] = pct // 20
                    self._emit("INFO", f"{done}/{total} chunks ({pct}%)")

            res = ChangeDetector(p).run(before, after, t_before, t_after, on_progress, self._cancel)
            count, cancelled = len(res.changes), res.cancelled
            self._vault.detections.add_many(self._scan_id, (c.as_row() for c in res.changes))
            self._vault.scans.finish(self._scan_id, "cancelled" if cancelled else "completed", res.tiles_scanned, count)
            self.result.emit(res.changes)
            for c in res.changes[:25]:
                self._emit("INFO", f"change score {c.score:.0f}  {c.area_m2:.0f} m2  lat {c.lat:.6f} lon {c.lon:.6f}  "
                                   f"UTM {c.utm_zone} {c.utm_easting:.1f}E {c.utm_northing:.1f}N")
            if count > 25:
                self._emit("INFO", f"... {count - 25} more change(s) stored in the vault")
            self._emit("INFO", f"change scan #{self._scan_id} {'cancelled' if cancelled else 'finished'}: {count} region(s)")
        except Exception as exc:
            msg = f"{type(exc).__name__}: {exc}"
            self._emit("ERROR", f"change detection failed - {msg}")
            try:
                if self._scan_id is not None:
                    self._vault.scans.finish(self._scan_id, "failed", 0, 0)
            except Exception:
                pass
            self.failed.emit(msg)
        finally:
            for src in (before, after):
                if src is not None:
                    src.close()
            self.done.emit(self._scan_id or 0, count, cancelled)
