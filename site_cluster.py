"""Cluster raw detections into higher-level site hypotheses.

The onboard YOLO models only know object classes (airplane, ship, storage_tank…).
They cannot label "airport" or "military base". Clustering nearby objects of the
same family is the practical way to surface airfields, ports and tank farms.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from typing import Iterable, Optional


@dataclass(frozen=True)
class SiteHypothesis:
    kind: str          # airfield | port | tank_farm | vehicle_yard | mixed
    label: str
    confidence: float
    lat: float
    lon: float
    count: int
    member_labels: tuple[str, ...]
    radius_m: float


# object label → site family
_FAMILY = {
    "airplane": "air",
    "plane": "air",
    "helicopter": "air",
    "ship": "sea",
    "boat": "sea",
    "harbor": "sea",
    "harbour": "sea",
    "storage_tank": "tank",
    "storage tank": "tank",
    "vehicle": "veh",
    "car": "veh",
    "truck": "veh",
    "bus": "veh",
    "large-vehicle": "veh",
    "small-vehicle": "veh",
}

_SITE_NAME = {
    "air": ("airfield_candidate", "Possible airfield / aircraft concentration"),
    "sea": ("port_candidate", "Possible port / ship concentration"),
    "tank": ("tank_farm_candidate", "Possible storage-tank farm"),
    "veh": ("vehicle_yard_candidate", "Possible vehicle concentration"),
    "mixed": ("site_candidate", "Mixed object concentration"),
}


def _family(label: str) -> Optional[str]:
    return _FAMILY.get((label or "").strip().lower())


def _haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    from math import radians, sin, cos, asin, sqrt

    r = 6371000.0
    p1, p2 = radians(lat1), radians(lat2)
    dphi = radians(lat2 - lat1)
    dl = radians(lon2 - lon1)
    a = sin(dphi / 2) ** 2 + cos(p1) * cos(p2) * sin(dl / 2) ** 2
    return 2 * r * asin(min(1.0, sqrt(a)))


def cluster_sites(
    detections: Iterable,
    *,
    radius_m: float = 400.0,
    min_count: int = 3,
) -> list[SiteHypothesis]:
    """Greedy clustering of detections into site hypotheses."""
    items = []
    for d in detections:
        lat = float(getattr(d, "lat", 0) or 0)
        lon = float(getattr(d, "lon", 0) or 0)
        label = str(getattr(d, "label", "") or "")
        conf = float(getattr(d, "confidence", 0) or 0)
        fam = _family(label)
        if fam is None:
            continue
        if abs(lat) < 1e-8 and abs(lon) < 1e-8:
            continue
        items.append((fam, label, conf, lat, lon))

    if not items:
        return []

    used = [False] * len(items)
    sites: list[SiteHypothesis] = []

    for i, (fam_i, lab_i, conf_i, lat_i, lon_i) in enumerate(items):
        if used[i]:
            continue
        members = [(lab_i, conf_i, lat_i, lon_i)]
        used[i] = True
        for j in range(i + 1, len(items)):
            if used[j]:
                continue
            fam_j, lab_j, conf_j, lat_j, lon_j = items[j]
            # same family, or air+veh near each other (airfield apron)
            if fam_j != fam_i and not ({fam_i, fam_j} <= {"air", "veh"}):
                continue
            if _haversine_m(lat_i, lon_i, lat_j, lon_j) <= radius_m:
                used[j] = True
                members.append((lab_j, conf_j, lat_j, lon_j))

        if len(members) < min_count:
            continue

        lats = [m[2] for m in members]
        lons = [m[3] for m in members]
        confs = [m[1] for m in members]
        labels = tuple(sorted({m[0] for m in members}))
        # dominant family among members
        counts: dict[str, int] = defaultdict(int)
        for lab, *_ in members:
            f = _family(lab) or "mixed"
            counts[f] += 1
        dom = max(counts, key=counts.get)
        kind, title = _SITE_NAME.get(dom, _SITE_NAME["mixed"])
        sites.append(
            SiteHypothesis(
                kind=kind,
                label=f"{title} ({len(members)} objects)",
                confidence=float(sum(confs) / len(confs)),
                lat=float(sum(lats) / len(lats)),
                lon=float(sum(lons) / len(lons)),
                count=len(members),
                member_labels=labels,
                radius_m=radius_m,
            )
        )

    sites.sort(key=lambda s: (-s.count, -s.confidence))
    return sites
