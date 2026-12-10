"""V2: lightweight ONNX monocular depth and height / dimension estimation.

Works with Depth-Anything-V2 style exports (small / base, ViT-S is the "nano"
class for CPU): input ``1x3xHxW`` float32 with ImageNet normalisation and H, W
multiples of 14, output ``1xHxW`` (or ``1x1xHxW``) depth map.

* Relative models (Depth Anything V2 default) output affine-invariant inverse
  depth: larger = closer to the camera. For nadir imagery "closer" means
  "higher", so an object's height index is its elevated signal minus the ground
  level taken from a ring around it, normalised by the tile's robust range.
  Metres follow from ``relief_ratio`` (fraction of the crop's ground extent that
  the full relief range represents). That scale is a heuristic: calibrate it
  with ``fit_relief_ratio`` from a few objects of known height, otherwise treat
  heights as order-of-magnitude values (the result is flagged ``calibrated=False``
  and its confidence is reduced).
* Metric models (output in metres from the camera, smaller = higher) give
  heights directly as ground depth minus roof depth.

Footprint length / width come from the pixel size of the source raster and, when
the elevated region is clear, from its minimum-area rotated rectangle.
"""
from __future__ import annotations

import logging
import math
import os
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional, Sequence

import cv2
import numpy as np
import onnxruntime as ort

from ai_worker import Detection
from change_detector import pixel_size_m
from gis_engine import RasterSource, open_source
from qt_compat import QtCore, Signal, Slot
from secure_vault import Vault

log = logging.getLogger("v0gis.depth")

PATCH = 14
IMAGENET_MEAN = np.array([0.485, 0.456, 0.406], np.float32)
IMAGENET_STD = np.array([0.229, 0.224, 0.225], np.float32)
DEFAULT_RELIEF_RATIO = 0.08


def solar_elevation_degrees(lat: float, lon: float, capture_time: datetime) -> float:
    """Approximate solar elevation for a UTC capture time using NOAA's solar equations."""
    if not -90.0 <= lat <= 90.0 or not -180.0 <= lon <= 180.0:
        raise ValueError("latitude/longitude out of range")
    if capture_time.tzinfo is None:
        raise ValueError("capture time must include a UTC offset")
    utc = capture_time.astimezone(timezone.utc)
    fractional_hour = utc.hour + utc.minute / 60.0 + utc.second / 3600.0
    gamma = 2.0 * math.pi / 365.0 * (utc.timetuple().tm_yday - 1 + (fractional_hour - 12.0) / 24.0)
    equation_minutes = 229.18 * (
        0.000075 + 0.001868 * math.cos(gamma) - 0.032077 * math.sin(gamma)
        - 0.014615 * math.cos(2.0 * gamma) - 0.040849 * math.sin(2.0 * gamma)
    )
    declination = (
        0.006918 - 0.399912 * math.cos(gamma) + 0.070257 * math.sin(gamma)
        - 0.006758 * math.cos(2.0 * gamma) + 0.000907 * math.sin(2.0 * gamma)
        - 0.002697 * math.cos(3.0 * gamma) + 0.00148 * math.sin(3.0 * gamma)
    )
    solar_minutes = (fractional_hour * 60.0 + equation_minutes + 4.0 * lon) % 1440.0
    hour_angle = math.radians(solar_minutes / 4.0 - 180.0)
    latitude = math.radians(lat)
    sin_elevation = (
        math.sin(latitude) * math.sin(declination)
        + math.cos(latitude) * math.cos(declination) * math.cos(hour_angle)
    )
    return math.degrees(math.asin(max(-1.0, min(1.0, sin_elevation))))


def height_from_shadow(shadow_length_m: float, lat: float, lon: float, capture_time: datetime) -> tuple[float, float]:
    """Estimate object height from measured ground shadow length and sun elevation."""
    if not math.isfinite(shadow_length_m) or shadow_length_m <= 0:
        raise ValueError("shadow length must be positive")
    sun_elevation = solar_elevation_degrees(lat, lon, capture_time)
    if not 5.0 <= sun_elevation <= 85.0:
        raise ValueError(f"sun elevation {sun_elevation:.1f}° is unsuitable for a stable shadow estimate")
    height_m = shadow_length_m * math.tan(math.radians(sun_elevation))
    return height_m, sun_elevation


# --------------------------------------------------------------------------- #
# Data types
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class HeightParams:
    source_path: str
    model_path: str
    detections: tuple                       # tuple[Detection, ...]
    context: float = 3.0                    # crop size = box size * context
    min_crop: int = 224
    max_crop: int = 1036
    relief_ratio: float = DEFAULT_RELIEF_RATIO
    metric: Optional[bool] = None           # None = auto-detect from model metadata / name
    max_items: int = 150


@dataclass(frozen=True)
class HeightEstimate:
    index: int                              # position in HeightParams.detections
    label: str
    det_confidence: float
    lat: float
    lon: float
    x1: float
    y1: float
    x2: float
    y2: float
    length_m: float
    width_m: float
    footprint_m2: float
    height_m: float
    rel_height: float                       # normalised height index (relative models) or metres
    extent_m: float                         # ground extent of the depth crop (calibration input)
    confidence: float
    calibrated: bool
    method: str                             # "relative" | "metric"

    def as_row(self) -> dict:
        """Row for ``MeasurementRepository.add_many``."""
        return {
            "kind": "height", "label": self.label, "lat": self.lat, "lon": self.lon,
            "length_m": self.length_m, "width_m": self.width_m, "height_m": self.height_m,
            "confidence": self.confidence,
            "data": {"method": self.method, "calibrated": self.calibrated, "rel_height": self.rel_height,
                     "extent_m": self.extent_m, "footprint_m2": self.footprint_m2,
                     "det_confidence": self.det_confidence,
                     "px_box": [self.x1, self.y1, self.x2, self.y2]},
        }

    def describe(self) -> str:
        tag = "" if self.calibrated or self.method == "metric" else " (uncalibrated)"
        return (f"{self.label}: ~{self.height_m:.1f} m high{tag}, {self.length_m:.1f} x {self.width_m:.1f} m "
                f"footprint, conf {self.confidence:.2f}")


def fit_relief_ratio(estimates: Sequence[HeightEstimate], known_heights_m: Sequence[float]) -> float:
    """Median relief ratio that maps the relative height indices to the known heights."""
    ratios = [
        h / (e.rel_height * e.extent_m)
        for e, h in zip(estimates, known_heights_m)
        if e.method == "relative" and e.rel_height > 1e-3 and e.extent_m > 0 and h > 0
    ]
    if not ratios:
        raise ValueError("no usable (estimate, known height) pairs for calibration")
    return float(np.median(ratios))


# --------------------------------------------------------------------------- #
# Depth model
# --------------------------------------------------------------------------- #
class DepthEstimator:
    """ONNX Runtime (CPU) depth inference with aspect-preserving, patch-aligned input."""

    _DTYPES = {"tensor(float)": np.float32, "tensor(float16)": np.float16}

    def __init__(self, model_path: str, default_size: int = 518, metric: Optional[bool] = None,
                 threads: Optional[int] = None):
        path = Path(model_path)
        if not path.is_file():
            raise FileNotFoundError(f"depth model not found: {path}")
        so = ort.SessionOptions()
        so.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        so.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
        so.intra_op_num_threads = threads or max(1, (os.cpu_count() or 2) - 1)
        so.inter_op_num_threads = 1
        so.enable_cpu_mem_arena = False  # keep peak RAM low on 4 GB machines
        so.log_severity_level = 3
        self._session = ort.InferenceSession(str(path), sess_options=so, providers=["CPUExecutionProvider"])
        inp = self._session.get_inputs()[0]
        self._input_name = inp.name
        self._dtype = self._DTYPES.get(inp.type, np.float32)
        h, w = inp.shape[2], inp.shape[3]
        self._fixed = (h, w) if isinstance(h, int) and isinstance(w, int) else None
        self._size = default_size
        meta = self._session.get_modelmeta().custom_metadata_map
        if metric is None:
            metric = str(meta.get("metric", "")).lower() in ("1", "true", "yes") or "metric" in path.stem.lower()
        self.metric = bool(metric)
        log.info("depth model %s ready (%s, %s)", path.name, "metric" if self.metric else "relative",
                 f"fixed {self._fixed}" if self._fixed else f"dynamic, long side {self._size}")

    def _target_size(self, h: int, w: int) -> tuple[int, int]:
        if self._fixed:
            return self._fixed
        scale = self._size / max(h, w)
        th = max(PATCH, int(round(h * scale / PATCH)) * PATCH)
        tw = max(PATCH, int(round(w * scale / PATCH)) * PATCH)
        return th, tw

    def predict(self, rgb: np.ndarray) -> np.ndarray:
        """Depth map (float32, same height/width as ``rgb``)."""
        h, w = rgb.shape[:2]
        th, tw = self._target_size(h, w)
        resized = cv2.resize(rgb, (tw, th), interpolation=cv2.INTER_CUBIC)
        blob = ((resized.astype(np.float32) / 255.0 - IMAGENET_MEAN) / IMAGENET_STD).transpose(2, 0, 1)[None]
        out = self._session.run(None, {self._input_name: np.ascontiguousarray(blob, dtype=self._dtype)})[0]
        depth = np.squeeze(np.asarray(out, dtype=np.float32))
        if depth.ndim == 3:
            depth = depth[0]
        if depth.ndim != 2:
            raise ValueError(f"unexpected depth output shape {out.shape}")
        if depth.shape != (h, w):
            depth = cv2.resize(depth, (w, h), interpolation=cv2.INTER_CUBIC)
        return depth


# --------------------------------------------------------------------------- #
# Height / dimension logic (pure functions, unit-testable)
# --------------------------------------------------------------------------- #
def elevation_field(depth: np.ndarray, metric: bool) -> tuple[np.ndarray, float]:
    """Map a depth output to an "elevation" signal (bigger = higher) and its robust range.

    Metric depth is distance from the camera, so elevation is its negative (metres).
    Relative inverse depth is already bigger = closer = higher; it is normalised by
    the robust (p0.05..p99.95) range so the signal is ~0..1 per crop. The range must be
    wide enough to include small objects (a tight p2..p98 range would collapse whenever
    the object covers less than 2 % of the crop and inflate its height)."""
    if metric:
        return -depth, 1.0
    lo, hi = np.percentile(depth, (0.05, 99.95))
    rng = float(hi - lo)
    if rng < 1e-6:
        return np.zeros_like(depth), 1.0
    return (depth - float(lo)) / rng, rng


def object_height(elev: np.ndarray, box: tuple[int, int, int, int]) -> tuple[float, float, np.ndarray]:
    """Return (height in elevation units, ground noise (MAD), elevated mask inside the box).

    ``box`` = (x1, y1, x2, y2) in crop pixels. Top = 90th percentile inside the box,
    ground = 25th percentile of a ring around it (avoids neighbouring roofs)."""
    h, w = elev.shape
    x1, y1, x2, y2 = (int(round(v)) for v in box)
    x1, y1, x2, y2 = max(0, x1), max(0, y1), min(w, x2), min(h, y2)
    if x2 - x1 < 2 or y2 - y1 < 2:
        return 0.0, 1.0, np.zeros((0, 0), bool)
    pad = max(4, int(0.5 * max(x2 - x1, y2 - y1)))
    ox1, oy1, ox2, oy2 = max(0, x1 - pad), max(0, y1 - pad), min(w, x2 + pad), min(h, y2 + pad)
    ring_mask = np.ones((oy2 - oy1, ox2 - ox1), bool)
    ring_mask[y1 - oy1:y2 - oy1, x1 - ox1:x2 - ox1] = False
    ring = elev[oy1:oy2, ox1:ox2][ring_mask]
    inside = elev[y1:y2, x1:x2]
    if ring.size < 16:  # box fills the crop: use the crop minimum band as ground
        ground, noise = float(np.percentile(elev, 10)), float(np.median(np.abs(elev - np.median(elev))))
    else:
        ground = float(np.percentile(ring, 25))
        noise = float(np.median(np.abs(ring - np.median(ring))))
    top = float(np.percentile(inside, 90))
    height = max(0.0, top - ground)
    mask = inside > ground + 0.5 * height if height > 0 else np.zeros_like(inside, bool)
    return height, noise, mask


def oriented_footprint(mask: np.ndarray, gsd_x: float, gsd_y: float, box_w_px: float, box_h_px: float) -> tuple[float, float]:
    """(length_m, width_m): rotated min-area rectangle of the elevated mask, else the box."""
    if mask.size and int(mask.sum()) >= 30 and mask.mean() >= 0.12:
        opened = cv2.morphologyEx(mask.astype(np.uint8), cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
        contours, _ = cv2.findContours(opened, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        if contours:
            blob = max(contours, key=cv2.contourArea)
            if cv2.contourArea(blob) >= 20:
                (_cx, _cy), (rw, rh), angle = cv2.minAreaRect(blob)
                theta = math.radians(angle)
                # convert the rectangle sides to metres, accounting for anisotropic pixels
                side_a = math.hypot(rw * math.cos(theta) * gsd_x, rw * math.sin(theta) * gsd_y)
                side_b = math.hypot(rh * math.sin(theta) * gsd_x, rh * math.cos(theta) * gsd_y)
                if side_a > 0 and side_b > 0:
                    return max(side_a, side_b), min(side_a, side_b)
    a, b = box_w_px * gsd_x, box_h_px * gsd_y
    return max(a, b), min(a, b)


def estimate_from_depth(
    depth: np.ndarray, metric: bool, box: tuple[float, float, float, float],
    gsd_x: float, gsd_y: float, relief_ratio: float,
) -> dict:
    """All per-object numbers derived from one depth crop."""
    elev, _rng = elevation_field(depth, metric)
    height_units, noise, mask = object_height(elev, tuple(int(round(v)) for v in box))
    h, w = depth.shape
    extent_m = max(h * gsd_y, w * gsd_x)
    if metric:
        height_m = height_units
    else:
        height_m = height_units * relief_ratio * extent_m
    sigma = 1.4826 * noise + (1e-3 if not metric else 0.05)
    # heights below ~2 sigma of the ground noise are indistinguishable from a flat, noisy scene
    snr = max(0.0, height_units - 2.0 * sigma) / sigma
    confidence = float(1.0 - math.exp(-snr / 3.0))
    length_m, width_m = oriented_footprint(mask, gsd_x, gsd_y, box[2] - box[0], box[3] - box[1])
    return {
        "height_m": float(height_m), "rel_height": float(height_units), "extent_m": float(extent_m),
        "confidence": float(np.clip(confidence, 0.0, 1.0)), "length_m": float(length_m), "width_m": float(width_m),
    }


# --------------------------------------------------------------------------- #
# Estimation driver
# --------------------------------------------------------------------------- #
def crop_window(det: Detection, src_w: int, src_h: int, context: float, min_crop: int, max_crop: int) -> tuple[int, int, int, int]:
    """Square-ish crop around a detection, clamped to the raster. Returns (x, y, w, h)."""
    cx, cy = (det.x1 + det.x2) / 2.0, (det.y1 + det.y2) / 2.0
    side = int(np.clip(max(det.x2 - det.x1, det.y2 - det.y1) * context, min_crop, max_crop))
    side = min(side, src_w, src_h)
    x = int(np.clip(round(cx - side / 2), 0, src_w - side))
    y = int(np.clip(round(cy - side / 2), 0, src_h - side))
    return x, y, side, side


class HeightEstimator:
    def __init__(self, estimator: DepthEstimator, params: HeightParams):
        self.est = estimator
        self.p = params

    def run(self, source: RasterSource, progress=None, cancel: Optional[threading.Event] = None) -> tuple[list, bool]:
        p = self.p
        meta = source.meta
        conv = meta.converter()
        order = sorted(range(len(p.detections)), key=lambda i: -p.detections[i].confidence)[: p.max_items]
        out: list[HeightEstimate] = []
        cancelled = False
        for n, idx in enumerate(order, start=1):
            if cancel is not None and cancel.is_set():
                cancelled = True
                break
            det = p.detections[idx]
            x, y, w, h = crop_window(det, meta.width, meta.height, p.context, p.min_crop, p.max_crop)
            rgb = source.read_window(x, y, w, h)
            if rgb.any():
                depth = self.est.predict(rgb)
                gsd_x, gsd_y = pixel_size_m(meta, conv, x + w / 2, y + h / 2)
                box = (det.x1 - x, det.y1 - y, det.x2 - x, det.y2 - y)
                r = estimate_from_depth(depth, self.est.metric, box, gsd_x, gsd_y, p.relief_ratio)
                calibrated = self.est.metric or abs(p.relief_ratio - DEFAULT_RELIEF_RATIO) > 1e-9
                conf = r["confidence"] * (1.0 if calibrated else 0.6)
                out.append(HeightEstimate(
                    idx, det.label, det.confidence, det.lat, det.lon, det.x1, det.y1, det.x2, det.y2,
                    r["length_m"], r["width_m"], r["length_m"] * r["width_m"], r["height_m"], r["rel_height"],
                    r["extent_m"], conf, calibrated, "metric" if self.est.metric else "relative",
                ))
            if progress:
                progress(n, len(order))
        return out, cancelled


# --------------------------------------------------------------------------- #
# Qt worker (runs off the UI thread; same signal contract as ScanWorker)
# --------------------------------------------------------------------------- #
class DepthWorker(QtCore.QObject):
    progress = Signal(int, int)
    log = Signal(str, str)          # level, message
    result = Signal(object)         # list[HeightEstimate]
    failed = Signal(str)
    done = Signal(int, int, bool)   # scan_id, estimate_count, cancelled

    def __init__(self, params: HeightParams, vault: Vault):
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
        source: Optional[RasterSource] = None
        try:
            self._scan_id = self._vault.scans.create(
                p.source_path, p.model_path, "height",
                {"detections": len(p.detections), "context": p.context, "relief_ratio": p.relief_ratio,
                 "metric": p.metric, "max_items": p.max_items},
            )
            self._emit("INFO", f"height estimation #{self._scan_id} started ({len(p.detections)} detection(s))")
            if len(p.detections) > p.max_items:
                self._emit("WARNING", f"limiting to the {p.max_items} most confident detections")
            estimator = DepthEstimator(p.model_path, metric=p.metric)
            source = open_source(p.source_path)
            runner = HeightEstimator(estimator, p)
            estimates, cancelled = runner.run(source, lambda d, t: self.progress.emit(d, t), self._cancel)
            count = len(estimates)
            self._vault.measurements.add_many(self._scan_id, (e.as_row() for e in estimates))
            self._vault.scans.finish(self._scan_id, "cancelled" if cancelled else "completed", count, count)
            self.result.emit(estimates)
            for e in estimates[:25]:
                self._emit("INFO", e.describe())
            if count > 25:
                self._emit("INFO", f"... {count - 25} more estimate(s) stored in the vault")
            if not estimator.metric and not any(e.calibrated for e in estimates):
                self._emit("WARNING", "relative depth model with default scale: heights are approximate (see fit_relief_ratio)")
            self._emit("INFO", f"height estimation #{self._scan_id} {'cancelled' if cancelled else 'finished'}: {count} estimate(s)")
        except Exception as exc:
            msg = f"{type(exc).__name__}: {exc}"
            self._emit("ERROR", f"height estimation failed - {msg}")
            try:
                if self._scan_id is not None:
                    self._vault.scans.finish(self._scan_id, "failed", 0, 0)
            except Exception:
                pass
            self.failed.emit(msg)
        finally:
            if source is not None:
                source.close()
            self.done.emit(self._scan_id or 0, count, cancelled)
