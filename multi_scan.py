"""Multi-model scan: run several ONNX detectors and merge with NMS.

Models are listed in models_registry / models/*.onnx. Empty list → single default model.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Optional

import numpy as np

from ai_worker import Detection, GridScanner, OnnxDetector, ScanParams, ScanResult, nms_indices
from gis_engine import open_source
from models_registry import list_available
from target_classes import labels_matching_targets

log = logging.getLogger("v0gis.multi")


@dataclass
class ModelSlot:
    path: str
    label: str
    enabled: bool = True


def discover_models() -> list[ModelSlot]:
    slots = []
    for prof, path in list_available():
        slots.append(ModelSlot(path=str(path), label=prof.label, enabled=True))
    return slots



# Canonical families for cross-model label voting
_FAMILY = {
    "airplane": "aircraft", "plane": "aircraft", "aircraft": "aircraft", "helicopter": "aircraft",
    "ship": "ship", "boat": "ship", "harbor": "ship", "harbour": "ship",
    "storage_tank": "tank", "storage tank": "tank",
    "vehicle": "vehicle", "car": "vehicle", "truck": "vehicle", "bus": "vehicle",
    "large-vehicle": "vehicle", "small-vehicle": "vehicle",
    "bridge": "bridge",
}

# Prefer aerial-specific labels over COCO confusions (plane misread as car)
_FAMILY_PRIORITY = {
    "aircraft": 120,
    "ship": 90,
    "tank": 80,
    "bridge": 70,
    "vehicle": 25,
}

_DISPLAY = {
    "aircraft": "airplane",
    "ship": "ship",
    "tank": "storage_tank",
    "vehicle": "vehicle",
    "bridge": "bridge",
}


def _family(label: str) -> str:
    return _FAMILY.get((label or "").strip().lower(), (label or "").strip().lower() or "object")


def _iou_box(a, b) -> float:
    x1 = max(a[0], b[0]); y1 = max(a[1], b[1])
    x2 = min(a[2], b[2]); y2 = min(a[3], b[3])
    iw = max(0.0, x2 - x1); ih = max(0.0, y2 - y1)
    inter = iw * ih
    if inter <= 0:
        return 0.0
    area_a = max(0.0, a[2] - a[0]) * max(0.0, a[3] - a[1])
    area_b = max(0.0, b[2] - b[0]) * max(0.0, b[3] - b[1])
    union = area_a + area_b - inter
    return inter / union if union > 0 else 0.0


def merge_detections(
    groups: list[list[Detection]],
    iou: float = 0.42,
) -> list[Detection]:
    """Soft-vote overlapping boxes from several models.

    When one model says *car* and another says *airplane* on the same spot,
    the higher-priority family (aircraft) wins if any voter supports it;
    confidence rises when several models agree.
    """
    flat: list[Detection] = []
    for g in groups:
        flat.extend(g)
    if not flat:
        return []
    if len(flat) == 1:
        return flat

    used = [False] * len(flat)
    out: list[Detection] = []

    # Sort by confidence descending so strong detections seed clusters
    order = sorted(range(len(flat)), key=lambda i: flat[i].confidence, reverse=True)

    for i in order:
        if used[i]:
            continue
        seed = flat[i]
        cluster = [seed]
        used[i] = True
        sb = (seed.x1, seed.y1, seed.x2, seed.y2)
        for j in order:
            if used[j]:
                continue
            d = flat[j]
            if _iou_box(sb, (d.x1, d.y1, d.x2, d.y2)) >= iou:
                used[j] = True
                cluster.append(d)

        # Vote by family
        votes: dict[str, float] = {}
        for d in cluster:
            fam = _family(d.label)
            # weight by confidence; priority acts as a tie-break multiplier
            pri = 1.0 + 0.01 * _FAMILY_PRIORITY.get(fam, 10)
            votes[fam] = votes.get(fam, 0.0) + d.confidence * pri

        # Prefer high-priority family if it has any real support (conf sum)
        best_fam = max(votes, key=lambda f: (votes[f], _FAMILY_PRIORITY.get(f, 0)))
        # If vehicle won but any aircraft voter exists with conf>=0.15, upgrade
        if best_fam == "vehicle":
            air_support = sum(d.confidence for d in cluster if _family(d.label) == "aircraft")
            if air_support >= 0.15:
                best_fam = "aircraft"

        members = [d for d in cluster if _family(d.label) == best_fam] or cluster
        # Geometric mean-ish combined confidence + agreement boost
        confs = [d.confidence for d in members]
        base = float(sum(confs) / len(confs))
        agree = len(cluster)
        combined = min(0.99, base * (1.0 + 0.16 * (agree - 1)))

        # Box = confidence-weighted average of member boxes
        wsum = sum(confs) or 1.0
        x1 = sum(d.x1 * d.confidence for d in members) / wsum
        y1 = sum(d.y1 * d.confidence for d in members) / wsum
        x2 = sum(d.x2 * d.confidence for d in members) / wsum
        y2 = sum(d.y2 * d.confidence for d in members) / wsum
        # geo from best member
        best = max(members, key=lambda d: d.confidence)
        label = _DISPLAY.get(best_fam, best.label)

        out.append(
            Detection(
                class_id=best.class_id,
                label=label,
                confidence=combined,
                x1=x1, y1=y1, x2=x2, y2=y2,
                lat=best.lat, lon=best.lon,
                utm_easting=best.utm_easting, utm_northing=best.utm_northing,
                utm_zone=best.utm_zone,
            )
        )

    out.sort(key=lambda d: d.confidence, reverse=True)
    return out




def run_multi_scan(
    params: ScanParams,
    model_paths: Iterable[str],
    progress=None,
    cancel=None,
) -> ScanResult:
    """Scan one raster with one or more models; merge results."""
    paths = [p for p in model_paths if p and Path(p).is_file()]
    if not paths:
        paths = [params.model_path]

    source = open_source(params.source_path)
    try:
        converter = source.meta.converter()
        region = source.window_for_bbox(params.bbox) if params.bbox else None
        all_groups: list[list[Detection]] = []
        tiles_scanned = 0
        tiles_total = 0
        cancelled = False

        for mi, mpath in enumerate(paths):
            if cancel is not None and cancel.is_set():
                cancelled = True
                break
            from performance import get_profile

            prof = get_profile(params.profile)
            tile_size = params.tile_size or prof.tile_size
            overlap = params.overlap if params.overlap > 0 else prof.overlap
            delay = params.inter_tile_delay_ms if params.inter_tile_delay_ms > 0 else prof.inter_tile_delay_ms
            threads = None if prof.onnx_threads == 0 else prof.onnx_threads
            log.info("multi-scan model %d/%d: %s threads=%s delay=%sms",
                     mi + 1, len(paths), Path(mpath).name, threads or "auto", delay)
            det = OnnxDetector(mpath, default_size=tile_size, threads=threads)
            model_targets = labels_matching_targets(params.targets, list(det.names.values()))
            if params.targets and not model_targets:
                log.info("multi-scan skipping %s: none of the selected classes are available", Path(mpath).name)
                all_groups.append([])
                continue
            allowed = det.ids_for_labels(model_targets)
            scanner = GridScanner(
                det, tile_size, overlap, params.conf, params.iou,
                inter_tile_delay_ms=delay,
            )

            def _prog(done, tot, base=mi, n=len(paths)):
                if progress:
                    # map to global 0..100 style progress
                    progress(base * tot + done, n * max(tot, 1))

            result = scanner.scan(source, converter, region, allowed, _prog, cancel)
            all_groups.append(result.detections)
            tiles_scanned = max(tiles_scanned, result.tiles_scanned)
            tiles_total = max(tiles_total, result.tiles_total)
            cancelled = cancelled or result.cancelled
            if cancelled:
                break

        merged = merge_detections(all_groups, iou=params.iou)
        return ScanResult(
            detections=merged,
            tiles_scanned=tiles_scanned,
            tiles_total=tiles_total,
            cancelled=cancelled,
        )
    finally:
        source.close()
