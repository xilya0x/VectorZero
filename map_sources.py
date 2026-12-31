"""Public map / imagery tile sources.

Hybrid design:
  - Local GeoTIFF / MBTiles remain primary (offline-first AI).
  - Optional online basemaps for viewing and for exporting a region to a
    temporary GeoTIFF that the scanner can analyse.

Providers are ordered by typical freshness for satellite-style imagery.
"Auto (newest)" picks the first healthy provider from that order.

No API keys required for the default set. Attribution must be shown in the UI.
"""
from __future__ import annotations

from secure_vault import default_root

import json
import logging
import time
import urllib.request
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import urlencode

log = logging.getLogger("v0gis.maps")


@dataclass(frozen=True)
class MapProvider:
    id: str
    name: str
    kind: str              # "street" | "satellite" | "hybrid" | "topo"
    url_template: str      # {z}/{x}/{y}
    attribution: str
    max_zoom: int = 19
    tile_size: int = 256
    # higher = preferred when user chooses "auto newest" for that kind
    freshness_rank: int = 50


# Public, key-free providers. Satellite-first ordering for "auto".
PROVIDERS: list[MapProvider] = [
    MapProvider(
        id="esri_world_imagery",
        name="Esri World Imagery",
        kind="satellite",
        url_template="https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}",
        attribution="Tiles © Esri — Source: Esri, Maxar, Earthstar Geographics, and the GIS User Community",
        max_zoom=20,
        freshness_rank=100,
    ),
    MapProvider(
        id="esri_clarity",
        name="Esri Clarity (cleaner)",
        kind="satellite",
        url_template="https://clarity.maptiles.arcgis.com/arcgis/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}",
        attribution="Tiles © Esri Clarity",
        max_zoom=19,
        freshness_rank=90,
    ),
    MapProvider(
        id="usgs_naip",
        name="USGS NAIP (US aerial, public domain)",
        kind="satellite",
        url_template="https://imagery.nationalmap.gov/arcgis/rest/services/USGSNAIPImagery/ImageServer",
        attribution="USGS, USDA, The National Map: Orthoimagery",
        max_zoom=20,
        freshness_rank=80,
    ),
    MapProvider(
        id="osm",
        name="OpenStreetMap",
        kind="street",
        url_template="https://tile.openstreetmap.org/{z}/{x}/{y}.png",
        attribution="© OpenStreetMap contributors",
        max_zoom=19,
        freshness_rank=40,
    ),
    MapProvider(
        id="opentopomap",
        name="OpenTopoMap",
        kind="topo",
        url_template="https://tile.opentopomap.org/{z}/{x}/{y}.png",
        attribution="© OpenTopoMap / OpenStreetMap / SRTM",
        max_zoom=17,
        freshness_rank=30,
    ),
    MapProvider(
        id="carto_dark",
        name="Carto Dark",
        kind="street",
        url_template="https://basemaps.cartocdn.com/dark_all/{z}/{x}/{y}.png",
        attribution="© OpenStreetMap, © CARTO",
        max_zoom=20,
        freshness_rank=20,
    ),
]

_BY_ID = {p.id: p for p in PROVIDERS}


def list_providers(kind: Optional[str] = None) -> list[MapProvider]:
    if not kind:
        return list(PROVIDERS)
    return [p for p in PROVIDERS if p.kind == kind]


def get_provider(provider_id: str, probe: bool = False) -> MapProvider:
    """Resolve provider. Auto uses Esri instantly (no network probe) unless probe=True."""
    if provider_id in ("auto", "auto_newest"):
        if probe:
            return pick_auto_newest()
        for p in PROVIDERS:
            if p.id == "esri_world_imagery":
                return p
        return PROVIDERS[0]
    if provider_id not in _BY_ID:
        raise KeyError(f"unknown map provider: {provider_id}")
    return _BY_ID[provider_id]


def refresh_providers(timeout_s: float = 2.0) -> list[tuple[MapProvider, bool]]:
    """Probe all providers; return (provider, healthy) sorted by freshness rank."""
    ranked = sorted(PROVIDERS, key=lambda p: p.freshness_rank, reverse=True)
    return [(p, _probe(p, timeout_s=timeout_s)) for p in ranked]


def pick_auto_newest(kind: str = "satellite", timeout_s: float = 2.5) -> MapProvider:
    """Pick the highest-ranked healthy provider of the given kind."""
    candidates = sorted(
        [p for p in PROVIDERS if p.kind == kind],
        key=lambda p: p.freshness_rank,
        reverse=True,
    )
    if not candidates:
        candidates = sorted(PROVIDERS, key=lambda p: p.freshness_rank, reverse=True)

    for p in candidates:
        if _probe(p, timeout_s=timeout_s):
            log.info("auto map provider → %s", p.id)
            return p
    # last resort: first satellite or first overall
    return candidates[0]


def _probe(provider: MapProvider, timeout_s: float = 2.5) -> bool:
    """Fetch a single mid-zoom tile to see if the endpoint answers."""
    # z=3 x=3 y=2 is ocean/land mix for most global grids
    z, x, y = (6, 16, 25) if provider.id == "usgs_naip" else (3, 3, 2)
    url = tile_url(provider, z, x, y)
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "VectorZero/1.0 (desktop GIS)"})
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            return 200 <= getattr(resp, "status", 200) < 300
    except Exception as e:
        log.debug("probe failed for %s: %s", provider.id, e)
        return False


def tile_url(provider: MapProvider, z: int, x: int, y: int) -> str:
    z = max(0, min(z, provider.max_zoom))
    if provider.id == "usgs_naip":
        half = 20037508.342789244
        span = 2.0 * half / (1 << z)
        xmin = -half + x * span
        ymax = half - y * span
        params = urlencode({
            "bbox": f"{xmin},{ymax - span},{xmin + span},{ymax}",
            "bboxSR": "3857",
            "imageSR": "3857",
            "size": f"{provider.tile_size},{provider.tile_size}",
            "format": "jpgpng",
            "bandIds": "0,1,2",
            "f": "image",
        })
        return f"{provider.url_template}/exportImage?{params}"
    return provider.url_template.format(z=z, x=x, y=y)


def imagery_source_at(provider_id: str, lon: float, lat: float, timeout_s: float = 6.0) -> Optional[dict]:
    """Return source capture date and resolution when the provider exposes them."""
    if provider_id == "esri_world_imagery":
        endpoint = "https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/0/query"
        out_fields = "SRC_DATE,SRC_DATE2,SRC_RES,SRC_ACC,SRC_DESC,NICE_NAME,NICE_DESC,DrawOrder"
    elif provider_id == "usgs_naip":
        endpoint = "https://imagery.nationalmap.gov/arcgis/rest/services/USGSNAIPImagery/ImageServer/query"
        out_fields = "acquisition_date,Year,Name,resolution_value,vendor,Category"
    else:
        return None
    params = urlencode({
        "where": "Category=1" if provider_id == "usgs_naip" else "1=1",
        "geometry": f"{lon:.8f},{lat:.8f}",
        "geometryType": "esriGeometryPoint",
        "inSR": "4326",
        "spatialRel": "esriSpatialRelIntersects",
        "outFields": out_fields,
        "returnGeometry": "false",
        "orderByFields": "DrawOrder DESC" if provider_id == "esri_world_imagery" else "acquisition_date DESC",
        "f": "json",
    })
    url = f"{endpoint}?{params}"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "VectorZero/1.0 (desktop GIS)"})
        with urllib.request.urlopen(req, timeout=timeout_s) as response:
            payload = json.loads(response.read().decode("utf-8"))
        features = payload.get("features") or []
        if not features:
            return None
        attrs = features[0].get("attributes") or {}
        captured = None
        if provider_id == "usgs_naip" and attrs.get("acquisition_date"):
            captured = datetime.fromtimestamp(
                float(attrs["acquisition_date"]) / 1000.0, tz=timezone.utc
            ).date()
        elif attrs.get("SRC_DATE"):
            captured = datetime.strptime(str(attrs["SRC_DATE"]), "%Y%m%d").date()
        elif attrs.get("SRC_DATE2"):
            captured = datetime.fromtimestamp(float(attrs["SRC_DATE2"]) / 1000.0, tz=timezone.utc).date()
        if captured is None:
            return None
        source_keys = (
            ("vendor", "Name") if provider_id == "usgs_naip"
            else ("NICE_NAME", "NICE_DESC", "SRC_DESC")
        )
        source = next((attrs.get(key) for key in source_keys if attrs.get(key)), provider_id)
        resolution = attrs.get("resolution_value") if provider_id == "usgs_naip" else attrs.get("SRC_RES")
        return {
            "source": str(source),
            "captured": captured.isoformat(),
            "days_old": max(0, (datetime.now(timezone.utc).date() - captured).days),
            "resolution_m": float(resolution) if resolution else None,
            "accuracy_m": float(attrs["SRC_ACC"]) if attrs.get("SRC_ACC") else None,
        }
    except Exception as exc:
        log.debug("imagery metadata unavailable for %s: %s", provider_id, exc)
        return None


def pick_auto_imagery(lon: float, lat: float) -> MapProvider:
    """Choose the latest date-verified satellite source at this location."""
    dated: list[tuple[date, int, MapProvider]] = []
    for provider in list_providers("satellite"):
        info = imagery_source_at(provider.id, lon, lat)
        if info:
            captured = date.fromisoformat(info["captured"])
            dated.append((captured, provider.freshness_rank, provider))
    if dated:
        return max(dated, key=lambda row: (row[0], row[1]))[2]
    return pick_auto_newest("satellite")


# --------------------------------------------------------------------------- #
# Optional: download a small mosaic for offline scan (bbox in lon/lat WGS84)
# --------------------------------------------------------------------------- #
def estimate_tiles(z: int, west: float, south: float, east: float, north: float) -> int:
    import math

    def lon2x(lon: float, zoom: int) -> int:
        return int((lon + 180.0) / 360.0 * (1 << zoom))

    def lat2y(lat: float, zoom: int) -> int:
        lat = max(min(lat, 85.05112878), -85.05112878)
        r = math.radians(lat)
        return int((1.0 - math.log(math.tan(r) + 1.0 / math.cos(r)) / math.pi) / 2.0 * (1 << zoom))

    x0, x1 = lon2x(west, z), lon2x(east, z)
    y0, y1 = lat2y(north, z), lat2y(south, z)
    return max(0, (x1 - x0 + 1) * (y1 - y0 + 1))


def download_region_preview(
    provider: MapProvider,
    west: float,
    south: float,
    east: float,
    north: float,
    z: int = 15,
    out_dir: Optional[Path] = None,
    progress: Optional[Callable[[int, int], None]] = None,
    max_tiles: int = 256,
) -> Path:
    """Download tiles for a bbox into a folder (PNG/JPG tiles). Returns folder path.

    For full GeoTIFF assembly the caller can stitch tiles; this function only
    fetches them with polite rate limiting so weak links stay stable.
    """
    import math

    out_dir = Path(out_dir or default_root() / "tile_cache" / provider.id)
    out_dir.mkdir(parents=True, exist_ok=True)

    def lon2x(lon: float, zoom: int) -> int:
        return int((lon + 180.0) / 360.0 * (1 << zoom))

    def lat2y(lat: float, zoom: int) -> int:
        lat = max(min(lat, 85.05112878), -85.05112878)
        r = math.radians(lat)
        return int((1.0 - math.log(math.tan(r) + 1.0 / math.cos(r)) / math.pi) / 2.0 * (1 << zoom))

    z = max(0, min(z, provider.max_zoom))
    x0, x1 = lon2x(west, z), lon2x(east, z)
    y0, y1 = lat2y(north, z), lat2y(south, z)
    if x1 < x0:
        x0, x1 = x1, x0
    if y1 < y0:
        y0, y1 = y1, y0

    coords = [(x, y) for x in range(x0, x1 + 1) for y in range(y0, y1 + 1)]
    if len(coords) > max_tiles:
        raise ValueError(f"region needs {len(coords)} tiles at z={z}; max allowed is {max_tiles}. Zoom out or shrink bbox.")

    meta = {
        "provider": provider.id,
        "z": z,
        "bbox": [west, south, east, north],
        "x_range": [x0, x1],
        "y_range": [y0, y1],
        "attribution": provider.attribution,
    }
    (out_dir / "region.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")

    total = len(coords)
    for i, (x, y) in enumerate(coords):
        path = out_dir / f"{z}_{x}_{y}.jpg"
        if not path.is_file():
            url = tile_url(provider, z, x, y)
            req = urllib.request.Request(url, headers={"User-Agent": "VectorZero/1.0 (desktop GIS)"})
            with urllib.request.urlopen(req, timeout=15) as resp:
                path.write_bytes(resp.read())
            time.sleep(0.08)  # polite
        if progress:
            progress(i + 1, total)
    return out_dir
