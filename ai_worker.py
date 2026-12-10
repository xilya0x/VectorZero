"""Edge-AI anomaly engine: ONNX Runtime (CPU, INT8) YOLOv8-nano + sliding-window scan.

Model preparation (one-off, outside the app; full guide in models/README.md):
    yolo export model=yolov8n.pt format=onnx imgsz=640 simplify=True opset=17
    python main.py --quantize yolov8n.onnx models/yolov8n_int8.onnx
For best accuracy use calibrated *static* INT8 quantisation (QDQ) instead of the
dynamic helper below; the detector handles float32/float16/uint8 model inputs.
Class names are read from the model metadata ("names") or, failing that, from a
``<model>.names.json`` sidecar next to the model file.
"""
from __future__ import annotations

import ast
import itertools
import json
import logging
import os
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

import cv2
import numpy as np
import onnxruntime as ort

from gis_engine import (
    BoundingBox, CoordinateConverter, RasterSource, count_tiles, iter_grid, open_source,
)
from qt_compat import QtCore, Signal, Slot
from secure_vault import Vault

log = logging.getLogger("v0gis.ai")


# --------------------------------------------------------------------------- #
# Data types
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class Detection:
    class_id: int
    label: str
    confidence: float
    x1: float
    y1: float
    x2: float
    y2: float
    lat: float
    lon: float
    utm_easting: float
    utm_northing: float
    utm_zone: str
    note: str = ""
    # optional geographic footprint (NW / SE corners)
    lat_nw: float = 0.0
    lon_nw: float = 0.0
    lat_se: float = 0.0
    lon_se: float = 0.0

    def as_row(self) -> dict:
        return {
            "class_id": self.class_id, "label": self.label, "confidence": self.confidence,
            "lat": self.lat, "lon": self.lon,
            "utm_easting": self.utm_easting, "utm_northing": self.utm_northing, "utm_zone": self.utm_zone,
            "px_x1": self.x1, "px_y1": self.y1, "px_x2": self.x2, "px_y2": self.y2,
        }


@dataclass(frozen=True)
class ScanParams:
    source_path: str
    model_path: str
    targets: Optional[frozenset] = None  # lower-case labels; None = all classes
    conf: float = 0.22
    iou: float = 0.5
    tile_size: int = 0
    overlap: float = 0.0
    bbox: Optional[BoundingBox] = None  # lon/lat region of interest
    profile: str = "balanced"           # eco | balanced | performance
    inter_tile_delay_ms: int = 0        # override; 0 = use profile default


@dataclass
class ScanResult:
    detections: list
    tiles_scanned: int
    tiles_total: int
    cancelled: bool


# --------------------------------------------------------------------------- #
# NMS
# --------------------------------------------------------------------------- #
def nms_indices(
    boxes: np.ndarray, scores: np.ndarray, class_ids: np.ndarray,
    iou_thr: float = 0.5, contain_thr: Optional[float] = 0.85,
) -> np.ndarray:
    """Class-aware greedy NMS. ``contain_thr`` also drops boxes mostly inside a
    higher-scoring one (partial objects cut by tile borders)."""
    if len(boxes) == 0:
        return np.empty(0, np.int64)
    b = boxes.astype(np.float64)
    span = float(b.max() - b.min()) + 1.0
    b = b + class_ids.astype(np.float64)[:, None] * span  # separate classes spatially
    x1, y1, x2, y2 = b[:, 0], b[:, 1], b[:, 2], b[:, 3]
    areas = np.clip(x2 - x1, 0, None) * np.clip(y2 - y1, 0, None)
    order = scores.argsort()[::-1]
    keep: list[int] = []
    while order.size:
        i = order[0]
        keep.append(int(i))
        if order.size == 1:
            break
        rest = order[1:]
        iw = np.clip(np.minimum(x2[i], x2[rest]) - np.maximum(x1[i], x1[rest]), 0, None)
        ih = np.clip(np.minimum(y2[i], y2[rest]) - np.maximum(y1[i], y1[rest]), 0, None)
        inter = iw * ih
        iou = inter / np.maximum(areas[i] + areas[rest] - inter, 1e-9)
        suppress = iou > iou_thr
        if contain_thr:
            suppress |= inter / np.maximum(np.minimum(areas[i], areas[rest]), 1e-9) > contain_thr
        order = rest[~suppress]
    return np.asarray(keep, np.int64)


# --------------------------------------------------------------------------- #
# ONNX detector
# --------------------------------------------------------------------------- #
def _names_from_object(parsed: object) -> dict[int, str]:
    """Normalise a dict ({0: 'a'} / {"0": "a"}) or list (['a', 'b']) of class names."""
    if isinstance(parsed, dict):
        return {int(k): str(v) for k, v in parsed.items()}
    if isinstance(parsed, (list, tuple)):
        return {i: str(v) for i, v in enumerate(parsed)}
    return {}


def _parse_names(raw: str) -> dict[int, str]:
    """Parse the ``names`` metadata Ultralytics embeds (a Python-literal dict string)."""
    try:
        return _names_from_object(ast.literal_eval(raw))
    except (ValueError, SyntaxError, TypeError):
        return {}


def names_sidecar_path(model_path: str | Path) -> Path:
    """models/yolov8n_int8.onnx -> models/yolov8n_int8.names.json"""
    return Path(model_path).with_suffix(".names.json")


def _load_names(session: ort.InferenceSession, model_path: Path) -> dict[int, str]:
    names: dict[int, str] = {}
    raw = session.get_modelmeta().custom_metadata_map.get("names")
    if raw:
        names = _parse_names(raw)
    if not names:
        sidecar = names_sidecar_path(model_path)
        if sidecar.is_file():
            try:
                names = _names_from_object(json.loads(sidecar.read_text(encoding="utf-8")))
            except (ValueError, OSError) as exc:
                log.warning("ignoring unreadable names sidecar %s: %s", sidecar.name, exc)
    if not names:
        dims = [d for d in session.get_outputs()[0].shape[1:] if isinstance(d, int)]
        nc = max(1, (min(dims) - 4) if dims else 80)
        names = {i: f"class_{i}" for i in range(nc)}
    return names


def probe_model_labels(model_path: str) -> list[str]:
    """Cheaply read class labels from a model (used to fill the target filter)."""
    so = ort.SessionOptions()
    so.graph_optimization_level = ort.GraphOptimizationLevel.ORT_DISABLE_ALL
    so.log_severity_level = 3
    sess = ort.InferenceSession(model_path, sess_options=so, providers=["CPUExecutionProvider"])
    names = _load_names(sess, Path(model_path))
    return [names[i] for i in sorted(names)]


def quantize_to_int8(src: str, dst: str) -> None:
    """Dynamic INT8 weight quantisation of an exported YOLOv8n ONNX model.

    Needs the ``onnx`` package (requirements-build.txt). Class names of the source model are
    kept: they are re-embedded in the INT8 model if quantisation dropped them, and a
    ``<dst>.names.json`` sidecar is written next to it."""
    from onnxruntime.quantization import QuantType, quantize_dynamic

    Path(dst).parent.mkdir(parents=True, exist_ok=True)
    quantize_dynamic(src, dst, weight_type=QuantType.QUInt8)
    _preserve_class_names(src, dst)


def _preserve_class_names(src: str, dst: str) -> None:
    import onnx

    raw = {p.key: p.value for p in onnx.load(src, load_external_data=False).metadata_props}.get("names")
    names = _parse_names(raw) if raw else {}
    if not names:
        log.warning("source model has no class names; create %s by hand (see models/README.md)",
                    names_sidecar_path(dst).name)
        return
    quantized = onnx.load(dst)
    if not any(p.key == "names" for p in quantized.metadata_props):
        entry = quantized.metadata_props.add()
        entry.key, entry.value = "names", raw
        onnx.save(quantized, dst)
    sidecar = names_sidecar_path(dst)
    sidecar.write_text(json.dumps({str(i): n for i, n in sorted(names.items())}, indent=2), encoding="utf-8")
    log.info("class names (%d) kept; sidecar written to %s", len(names), sidecar)


class OnnxDetector:
    """YOLOv8 inference on the CPU execution provider (INT8-friendly)."""

    _DTYPES = {"tensor(float)": np.float32, "tensor(float16)": np.float16, "tensor(uint8)": np.uint8}

    def __init__(self, model_path: str, default_size: int = 640, threads: Optional[int] = None):
        path = Path(model_path)
        if not path.is_file():
            raise FileNotFoundError(f"model not found: {path}")
        so = ort.SessionOptions()
        so.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        so.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
        # leave one core free so the UI thread never starves
        # VECTORZERO_LOW_END=1 → single-thread inference (gentler on weak CPUs / low RAM)
        low_end = os.environ.get("VECTORZERO_LOW_END", "").strip() in ("1", "true", "yes")
        if threads is not None:
            so.intra_op_num_threads = max(1, threads)
        elif low_end:
            so.intra_op_num_threads = 1
        else:
            so.intra_op_num_threads = max(1, (os.cpu_count() or 2) - 1)
        so.inter_op_num_threads = 1
        so.enable_cpu_mem_arena = not low_end
        so.enable_mem_pattern = not low_end
        so.log_severity_level = 3
        try:
            so.add_session_config_entry("session.intra_op.allow_spinning", "0")
        except Exception:  # older runtimes
            pass
        self._session = ort.InferenceSession(str(path), sess_options=so, providers=["CPUExecutionProvider"])
        inp = self._session.get_inputs()[0]
        self._input_name = inp.name
        self._dtype = self._DTYPES.get(inp.type, np.float32)
        h, w = inp.shape[2], inp.shape[3]
        self.input_h = h if isinstance(h, int) else default_size
        self.input_w = w if isinstance(w, int) else default_size
        self.names = _load_names(self._session, path)
        self._name_to_id = {n.lower(): i for i, n in self.names.items()}
        if not low_end:
            try:
                self._session.run(None, {self._input_name: self._blank()})
            except Exception as exc:
                log.debug("warmup skipped: %s", exc)
        log.info("model %s ready (%dx%d, %d classes, dtype=%s, threads=%s)",
                 path.name, self.input_w, self.input_h, len(self.names),
                 np.dtype(self._dtype).name, so.intra_op_num_threads)

    def _blank(self) -> np.ndarray:
        return np.zeros((1, 3, self.input_h, self.input_w), self._dtype)

    def ids_for_labels(self, labels: Optional[frozenset]) -> Optional[np.ndarray]:
        if not labels:
            return None
        ids = [self._name_to_id[l.lower()] for l in labels if l.lower() in self._name_to_id]
        return np.asarray(ids, np.int64)

    def _preprocess(self, rgb: np.ndarray) -> tuple[np.ndarray, float, int, int]:
        h, w = rgb.shape[:2]
        scale = min(self.input_h / h, self.input_w / w)
        nw, nh = max(1, int(round(w * scale))), max(1, int(round(h * scale)))
        resized = rgb if (nw, nh) == (w, h) else cv2.resize(rgb, (nw, nh), interpolation=cv2.INTER_LINEAR)
        canvas = np.full((self.input_h, self.input_w, 3), 114, np.uint8)
        pad_x, pad_y = (self.input_w - nw) // 2, (self.input_h - nh) // 2
        canvas[pad_y:pad_y + nh, pad_x:pad_x + nw] = resized
        chw = np.transpose(canvas, (2, 0, 1))
        if self._dtype == np.uint8:
            blob = np.ascontiguousarray(chw)[None]
        else:
            blob = (np.ascontiguousarray(chw, dtype=np.float32) / 255.0).astype(self._dtype)[None]
        return blob, scale, pad_x, pad_y

    def detect(
        self, rgb: np.ndarray, conf: float = 0.20, iou: float = 0.5,
        allowed_ids: Optional[np.ndarray] = None,
    ) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """Return (boxes xyxy in image pixels, scores, class ids)."""
        empty = (np.zeros((0, 4), np.float32), np.zeros(0, np.float32), np.zeros(0, np.int64))
        blob, scale, pad_x, pad_y = self._preprocess(rgb)
        out = self._session.run(None, {self._input_name: blob})[0]
        pred = np.asarray(out[0], dtype=np.float32)
        if pred.shape[0] < pred.shape[1]:  # (4+nc, N) -> (N, 4+nc)
            pred = pred.T
        class_scores = pred[:, 4:]
        cls = class_scores.argmax(axis=1)
        scores = class_scores[np.arange(len(cls)), cls]
        keep = scores >= conf
        if allowed_ids is not None:
            keep &= np.isin(cls, allowed_ids)
        if not keep.any():
            return empty
        pred, cls, scores = pred[keep], cls[keep], scores[keep]
        cx, cy, bw, bh = pred[:, 0], pred[:, 1], pred[:, 2], pred[:, 3]
        boxes = np.stack([cx - bw / 2, cy - bh / 2, cx + bw / 2, cy + bh / 2], axis=1)
        boxes[:, [0, 2]] = (boxes[:, [0, 2]] - pad_x) / scale
        boxes[:, [1, 3]] = (boxes[:, [1, 3]] - pad_y) / scale
        h, w = rgb.shape[:2]
        boxes[:, [0, 2]] = boxes[:, [0, 2]].clip(0, w)
        boxes[:, [1, 3]] = boxes[:, [1, 3]].clip(0, h)
        idx = nms_indices(boxes, scores, cls, iou_thr=iou, contain_thr=None)
        return boxes[idx].astype(np.float32), scores[idx], cls[idx].astype(np.int64)


# --------------------------------------------------------------------------- #
# Sliding-window scanner
# --------------------------------------------------------------------------- #
class GridScanner:
    def __init__(self, detector: OnnxDetector, tile_size: int = 640, overlap: float = 0.2,
                 conf: float = 0.20, iou: float = 0.5, inter_tile_delay_ms: int = 0):
        self.detector = detector
        self.tile_size = tile_size
        self.overlap = overlap
        self.conf = conf
        self.iou = iou
        self.inter_tile_delay_ms = max(0, int(inter_tile_delay_ms))

    def scan(
        self,
        source: RasterSource,
        converter: CoordinateConverter,
        region: Optional[tuple[int, int, int, int]] = None,
        allowed_ids: Optional[np.ndarray] = None,
        progress: Optional[Callable[[int, int], None]] = None,
        cancel: Optional[threading.Event] = None,
    ) -> ScanResult:
        import time

        rx, ry, rw, rh = region or (0, 0, source.meta.width, source.meta.height)
        total = count_tiles(rw, rh, self.tile_size, self.overlap)
        all_boxes: list[np.ndarray] = []
        all_scores: list[np.ndarray] = []
        all_cls: list[np.ndarray] = []
        scanned = 0
        cancelled = False

        for tile in iter_grid(rw, rh, self.tile_size, self.overlap, origin=(rx, ry)):
            if cancel is not None and cancel.is_set():
                cancelled = True
                break
            img = source.read_window(tile.x, tile.y, tile.w, tile.h)
            if img.any():  # skip empty / no-data tiles
                img = self._enhance(img)
                boxes, scores, cls = self.detector.detect(img, self.conf, self.iou, allowed_ids)
                # Multi-scale + flip: recovers small / low-contrast aircraft and ships
                import cv2 as _cv
                h0, w0 = img.shape[:2]
                scales = [1.25, 0.85] if self.conf <= 0.28 else ([1.2] if self.conf <= 0.35 else [])
                for sc in scales:
                    img2 = _cv.resize(img, (max(32, int(w0 * sc)), max(32, int(h0 * sc))),
                                      interpolation=_cv.INTER_CUBIC if sc > 1 else _cv.INTER_AREA)
                    b2, s2, c2 = self.detector.detect(
                        img2, max(0.07, self.conf * 0.88), self.iou, allowed_ids)
                    if len(b2):
                        b2 = b2 / sc
                        if len(boxes):
                            boxes = np.concatenate([boxes, b2], axis=0)
                            scores = np.concatenate([scores, s2], axis=0)
                            cls = np.concatenate([cls, c2], axis=0)
                        else:
                            boxes, scores, cls = b2, s2, c2
                if self.conf <= 0.22:
                    flip = _cv.flip(img, 1)
                    bf, sf, cf = self.detector.detect(
                        flip, max(0.07, self.conf * 0.9), self.iou, allowed_ids)
                    if len(bf):
                        bf = bf.copy()
                        # mirror x back
                        x1 = w0 - bf[:, 2]
                        x2 = w0 - bf[:, 0]
                        bf[:, 0], bf[:, 2] = x1, x2
                        if len(boxes):
                            boxes = np.concatenate([boxes, bf], axis=0)
                            scores = np.concatenate([scores, sf], axis=0)
                            cls = np.concatenate([cls, cf], axis=0)
                        else:
                            boxes, scores, cls = bf, sf, cf
                if len(scores):
                    boxes = boxes.copy()
                    boxes[:, [0, 2]] += tile.x
                    boxes[:, [1, 3]] += tile.y
                    all_boxes.append(boxes)
                    all_scores.append(scores)
                    all_cls.append(cls)
            scanned += 1
            if progress:
                progress(scanned, total)
            # Eco mode: yield CPU between tiles so the machine stays responsive
            if self.inter_tile_delay_ms > 0 and scanned < total:
                if cancel is not None and cancel.is_set():
                    cancelled = True
                    break
                time.sleep(self.inter_tile_delay_ms / 1000.0)

        detections: list[Detection] = []
        if all_boxes:
            boxes = np.concatenate(all_boxes)
            scores = np.concatenate(all_scores)
            cls = np.concatenate(all_cls)
            keep = nms_indices(boxes, scores, cls, iou_thr=self.iou, contain_thr=0.85)
            for i in keep[np.argsort(-scores[keep])]:
                x1, y1, x2, y2 = (float(v) for v in boxes[i])
                det = self._georeference(source, converter, int(cls[i]), float(scores[i]), x1, y1, x2, y2)
                if det is not None:
                    detections.append(det)
        return ScanResult(detections, scanned, total, cancelled)

    @staticmethod
    def _enhance(rgb: np.ndarray) -> np.ndarray:
        """Lightweight CLAHE on luminance — helps faint aircraft/ships on satellite tiles."""
        try:
            import cv2
            if rgb.ndim != 3 or rgb.shape[2] < 3:
                return rgb
            lab = cv2.cvtColor(rgb, cv2.COLOR_RGB2LAB)
            l, a, b = cv2.split(lab)
            clahe = cv2.createCLAHE(clipLimit=3.0, tileGridSize=(8, 8))
            l2 = clahe.apply(l)
            return cv2.cvtColor(cv2.merge([l2, a, b]), cv2.COLOR_LAB2RGB)
        except Exception:
            return rgb

    def _georeference(self, source: RasterSource, conv: CoordinateConverter, class_id: int,
                      score: float, x1: float, y1: float, x2: float, y2: float) -> Optional[Detection]:
        cx, cy = (x1 + x2) / 2.0, (y1 + y2) / 2.0
        try:
            lon, lat = conv.to_wgs84(*source.meta.pixel_to_crs(cx, cy))
            easting, northing, zone = conv.to_utm(lon, lat)
        except Exception as exc:  # projection failure for a single point
            log.debug("georeferencing failed: %s", exc)
            return None
        if not all(np.isfinite(v) for v in (lon, lat, easting, northing)):
            return None
        label = self.detector.names.get(class_id, f"class_{class_id}")
        lat_nw = lon_nw = lat_se = lon_se = 0.0
        try:
            lon_nw, lat_nw = conv.to_wgs84(*source.meta.pixel_to_crs(x1, y1))
            lon_se, lat_se = conv.to_wgs84(*source.meta.pixel_to_crs(x2, y2))
        except Exception:
            pass
        return Detection(
            class_id, label, score, x1, y1, x2, y2, lat, lon, easting, northing, zone, "",
            float(lat_nw), float(lon_nw), float(lat_se), float(lon_se),
        )


# --------------------------------------------------------------------------- #
# Qt workers (all heavy work off the UI thread)
# --------------------------------------------------------------------------- #
class ScanWorker(QtCore.QObject):
    progress = Signal(int, int)
    log = Signal(str, str)          # level, message
    detections = Signal(object)     # list[Detection]
    failed = Signal(str)
    done = Signal(int, int, bool)   # scan_id, detection_count, cancelled

    def __init__(self, params: ScanParams, vault: Vault):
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
            pass  # vault may have been wiped mid-scan

    @Slot()
    def run(self) -> None:
        p = self._params
        count = 0
        cancelled = False
        source: Optional[RasterSource] = None
        try:
            from performance import get_profile, profile_for_model

            prof = profile_for_model(p.profile, p.model_path)
            tile_size = p.tile_size or prof.tile_size
            overlap = p.overlap if p.overlap > 0 else prof.overlap
            delay = p.inter_tile_delay_ms if p.inter_tile_delay_ms > 0 else prof.inter_tile_delay_ms
            threads = None if prof.onnx_threads == 0 else prof.onnx_threads

            self._scan_id = self._vault.scans.create(
                p.source_path, p.model_path, ",".join(sorted(p.targets)) if p.targets else "*",
                {"conf": p.conf, "iou": p.iou, "tile": tile_size, "overlap": overlap,
                 "profile": prof.name, "delay_ms": delay,
                 "bbox": None if p.bbox is None else (p.bbox.min_x, p.bbox.min_y, p.bbox.max_x, p.bbox.max_y)},
            )
            self._emit("INFO", f"scan #{self._scan_id} started  profile={prof.name} delay={delay}ms")
            detector = OnnxDetector(p.model_path, default_size=tile_size, threads=threads)
            allowed = detector.ids_for_labels(p.targets)
            if p.targets and (allowed is None or len(allowed) == 0):
                raise ValueError("none of the selected targets exist in this model")
            source = open_source(p.source_path)
            converter = source.meta.converter()
            region = source.window_for_bbox(p.bbox) if p.bbox else None
            rw, rh = (region[2], region[3]) if region else (source.meta.width, source.meta.height)
            total = count_tiles(rw, rh, tile_size, overlap)
            self._emit("INFO", f"scanning {rw}x{rh}px in {total} tile(s), conf>={p.conf:.2f}")

            step = max(1, total // 10)

            def on_progress(done: int, tot: int) -> None:
                self.progress.emit(done, tot)
                if done % step == 0 and done != tot:
                    self._emit("INFO", f"{done}/{tot} tiles ({100 * done // tot}%)")

            scanner = GridScanner(detector, tile_size, overlap, p.conf, p.iou, inter_tile_delay_ms=delay)
            result = scanner.scan(source, converter, region, allowed, on_progress, self._cancel)
            count = len(result.detections)
            cancelled = result.cancelled
            self._vault.detections.add_many(self._scan_id, (d.as_row() for d in result.detections))
            self._vault.scans.finish(
                self._scan_id, "cancelled" if cancelled else "completed", result.tiles_scanned, count
            )
            self.detections.emit(result.detections)
            for d in result.detections[:25]:
                self._emit(
                    "INFO",
                    f"{d.label} {d.confidence:.2f}  lat {d.lat:.6f} lon {d.lon:.6f}  "
                    f"UTM {d.utm_zone} {d.utm_easting:.1f}E {d.utm_northing:.1f}N",
                )
            if count > 25:
                self._emit("INFO", f"... {count - 25} more detection(s) stored in the vault")
            self._emit("INFO", f"scan #{self._scan_id} {'cancelled' if cancelled else 'finished'}: {count} detection(s)")
        except Exception as exc:
            msg = f"{type(exc).__name__}: {exc}"
            self._emit("ERROR", f"scan failed - {msg}")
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


class _TaskSignals(QtCore.QObject):
    result = Signal(int, object)
    error = Signal(int, str)


class BackgroundTask(QtCore.QRunnable):
    """Run a callable on the global thread pool; report back via signals."""

    _ids = itertools.count(1)

    def __init__(self, fn: Callable, *args):
        super().__init__()
        self.setAutoDelete(False)  # the UI keeps the reference until the result arrives
        self.task_id = next(self._ids)
        self.signals = _TaskSignals()
        self._fn = fn
        self._args = args

    def run(self) -> None:
        try:
            value = self._fn(*self._args)
        except Exception as exc:
            self.signals.error.emit(self.task_id, f"{type(exc).__name__}: {exc}")
        else:
            self.signals.result.emit(self.task_id, value)
