"""Scene-level label fix for weak detectors. English only.

Rewrites labels using shape, size relative to the scene, and neighbor context.
Also lightly adjusts confidence when geometry strongly supports the new class.
"""
from __future__ import annotations

from dataclasses import replace
from math import asin, cos, radians, sin, sqrt
from statistics import median

from target_classes import display_label

_VEH = {
    "car", "vehicle", "truck", "bus", "large_vehicle", "small_vehicle",
    "large-vehicle", "small-vehicle",
}
_AIR = {"airplane", "plane", "aircraft", "helicopter"}
_TANK = {"storage_tank", "storagetank", "storage tank"}
_SHIP = {"ship", "boat", "harbor", "harbour"}

_NAMES = {
    "airplane": "airplane",
    "plane": "airplane",
    "aircraft": "airplane",
    "helicopter": "helicopter",
    "ship": "ship",
    "boat": "boat",
    "storage_tank": "fuel tank",
    "storagetank": "fuel tank",
    "harbor": "harbor",
    "harbour": "harbor",
    "bridge": "bridge",
    "vehicle": "vehicle",
    "car": "vehicle",
    "truck": "truck",
    "bus": "bus",
    "large_vehicle": "large vehicle",
    "small_vehicle": "small vehicle",
}


def _key(label: str) -> str:
    return (label or "").strip().lower().replace("-", "_").replace(" ", "_")


def _metrics(d) -> tuple[float, float, float, float, float, float]:
    w = abs(float(d.x2) - float(d.x1))
    h = abs(float(d.y2) - float(d.y1))
    short = min(w, h) or 1.0
    long = max(w, h)
    aspect = long / short
    area = max(w, 1.0) * max(h, 1.0)
    cx = (float(d.x1) + float(d.x2)) * 0.5
    cy = (float(d.y1) + float(d.y2)) * 0.5
    orient = 0.0 if h >= w else 1.0  # 0=tall, 1=wide
    return aspect, area, cx, cy, long, orient


def _near(a, b, scale_px: float = 1.0) -> bool:
    _aa, _ara, ax, ay, diag_a, _oa = _metrics(a)
    _ab, _arb, bx, by, diag_b, _ob = _metrics(b)
    dist = ((ax - bx) ** 2 + (ay - by) ** 2) ** 0.5
    if dist <= max(56.0 * scale_px, 2.4 * max(diag_a, diag_b)):
        return True
    try:
        lat1, lon1 = float(a.lat), float(a.lon)
        lat2, lon2 = float(b.lat), float(b.lon)
    except Exception:
        return False
    if abs(lat1) < 1e-6 and abs(lon1) < 1e-6:
        return False
    r = 6371000.0
    p1, p2 = radians(lat1), radians(lat2)
    dphi = radians(lat2 - lat1)
    dl = radians(lon2 - lon1)
    h = sin(dphi / 2) ** 2 + cos(p1) * cos(p2) * sin(dl / 2) ** 2
    meters = 2 * r * asin(min(1.0, sqrt(h)))
    return meters <= 320.0


def refine_detections(dets: list) -> list:
    """Rewrite weak labels using shape, relative size, and neighbors."""
    items = list(dets or [])
    if not items:
        return []

    keys = [_key(getattr(d, "label", "")) for d in items]
    mets = [_metrics(d) for d in items]
    aspects = [m[0] for m in mets]
    areas = [m[1] for m in mets]
    orients = [m[5] for m in mets]
    med_area = median(areas) if areas else 1.0
    # scene scale: larger median => denser/closer imagery
    scale_px = max(0.7, min(1.6, (med_area ** 0.5) / 40.0))

    out = []
    for i, d in enumerate(items):
        key = keys[i]
        aspect = aspects[i]
        area = areas[i]
        conf = float(getattr(d, "confidence", 0) or 0)
        note = getattr(d, "note", "") or ""
        rel = area / med_area if med_area > 0 else 1.0

        # Already a strong aerial class — only normalize name
        if key in _AIR or key in _TANK or key in _SHIP or key == "bridge":
            new_label = getattr(d, "label", "") or ""
            if key in _TANK:
                new_label = "storage_tank"
            elif key in {"plane", "aircraft"}:
                new_label = "airplane"
            elif key == "boat":
                # lone boat near several ship-like long boxes -> ship
                new_label = "boat"
            elif key in {"harbor", "harbour"}:
                new_label = "harbor"
            out.append(replace(d, label=new_label, note=note) if hasattr(d, "note") else d)
            continue

        if key not in _VEH:
            out.append(d)
            continue

        # Drop tiny noisy vehicle blobs with weak conf
        if rel < 0.18 and conf < 0.28 and aspect < 1.4:
            continue

        neighbors = [j for j in range(len(items)) if j != i and _near(d, items[j], scale_px)]
        air_near = any(keys[j] in _AIR or aspects[j] >= 1.5 for j in neighbors)
        long_near = [
            j for j in neighbors
            if aspects[j] >= 1.48 and keys[j] in _VEH | _AIR
        ]
        same_orient_long = sum(
            1 for j in long_near if abs(orients[j] - orients[i]) < 0.01 or aspects[j] >= 1.8
        )
        round_near = [
            j for j in neighbors
            if aspects[j] <= 1.32
            and keys[j] in _VEH | _TANK
            and 0.4 <= (areas[j] / max(area, 1.0)) <= 2.5
        ]
        ship_near = any(keys[j] in _SHIP for j in neighbors)

        # --- airplane ---
        # very elongated, or medium-long with air context / parallel neighbors
        if aspect >= 1.95 and rel >= 0.25:
            out.append(replace(d, label="airplane", confidence=min(0.95, conf + 0.06),
                               note=f"model said: {d.label}"))
            continue
        if aspect >= 1.48 and (air_near or len(long_near) >= 1 or same_orient_long >= 1):
            boost = 0.08 if air_near or same_orient_long >= 2 else 0.04
            out.append(replace(d, label="airplane", confidence=min(0.95, conf + boost),
                               note=f"model said: {d.label}"))
            continue
        # large elongated vehicle alone on apron-like spacing
        if aspect >= 1.65 and rel >= 0.9 and conf >= 0.22:
            out.append(replace(d, label="airplane", confidence=min(0.92, conf + 0.03),
                               note=f"model said: {d.label}"))
            continue

        # --- fuel tank farm ---
        if aspect <= 1.30 and len(round_near) >= 2 and rel >= 0.2:
            out.append(replace(d, label="storage_tank", confidence=min(0.93, conf + 0.05),
                               note=f"model said: {d.label}"))
            continue
        if aspect <= 1.22 and len(round_near) >= 1 and rel >= 0.5 and conf >= 0.25:
            # two similar discs often enough on sparse farms
            out.append(replace(d, label="storage_tank", confidence=min(0.9, conf + 0.03),
                               note=f"model said: {d.label}"))
            continue

        # --- ship (very long, neighbor harbor/ship) ---
        if aspect >= 2.4 and ship_near:
            out.append(replace(d, label="ship", confidence=min(0.92, conf + 0.04),
                               note=f"model said: {d.label}"))
            continue

        out.append(d)
    return out


def hover_caption(det) -> tuple[str, str]:
    """English name plus tooltip. Uses the label after refine_detections."""
    raw = str(getattr(det, "label", "") or "?").strip()
    key = _key(raw)
    shown = _NAMES.get(key, display_label(raw).replace("_", " "))
    note = str(getattr(det, "note", "") or "")
    conf = float(getattr(det, "confidence", 0) or 0)
    lines = [shown]
    if note:
        lines.append(note)
    lines.append(f"{conf:.2f}")
    lat = getattr(det, "lat", None)
    lon = getattr(det, "lon", None)
    if lat is not None and lon is not None:
        try:
            lines.append(f"{float(lat):.5f}, {float(lon):.5f}")
        except Exception:
            pass
    return shown, "\n".join(lines)
