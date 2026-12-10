"""Export detections to GeoJSON, KML and a simple HTML report."""
from __future__ import annotations

import html
import json
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, Optional


def _det_iter(detections: Iterable) -> list[dict]:
    rows = []
    for d in detections:
        if hasattr(d, "as_row"):
            rows.append(d.as_row())
        elif isinstance(d, dict):
            rows.append(d)
        else:
            rows.append({
                "label": getattr(d, "label", "?"),
                "confidence": float(getattr(d, "confidence", 0)),
                "lat": float(getattr(d, "lat", 0)),
                "lon": float(getattr(d, "lon", 0)),
                "utm_easting": getattr(d, "utm_easting", None),
                "utm_northing": getattr(d, "utm_northing", None),
                "utm_zone": getattr(d, "utm_zone", None),
            })
    return rows


def export_geojson(detections: Iterable, path: str | Path, source: Optional[str] = None) -> Path:
    path = Path(path)
    features = []
    for r in _det_iter(detections):
        lon, lat = r.get("lon"), r.get("lat")
        if lon is None or lat is None:
            continue
        props = {
            "label": r.get("label"),
            "confidence": r.get("confidence"),
            "utm_easting": r.get("utm_easting"),
            "utm_northing": r.get("utm_northing"),
            "utm_zone": r.get("utm_zone"),
            "class_id": r.get("class_id"),
        }
        features.append({
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [lon, lat]},
            "properties": props,
        })
    doc = {
        "type": "FeatureCollection",
        "features": features,
        "properties": {
            "generated": datetime.now(timezone.utc).isoformat(),
            "source": source,
            "count": len(features),
        },
    }
    path.write_text(json.dumps(doc, indent=2), encoding="utf-8")
    return path


def export_kml(detections: Iterable, path: str | Path, source: Optional[str] = None) -> Path:
    path = Path(path)
    rows = _det_iter(detections)
    parts = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<kml xmlns="http://www.opengis.net/kml/2.2">',
        "<Document>",
        f"<name>VectorZero export ({len(rows)})</name>",
    ]
    if source:
        parts.append(f"<description>{html.escape(str(source))}</description>")
    for r in rows:
        lon, lat = r.get("lon"), r.get("lat")
        if lon is None or lat is None:
            continue
        name = html.escape(str(r.get("label", "obj")))
        conf = r.get("confidence")
        desc = f"confidence={conf}" if conf is not None else ""
        parts += [
            "<Placemark>",
            f"<name>{name}</name>",
            f"<description>{html.escape(desc)}</description>",
            "<Point>",
            f"<coordinates>{lon},{lat},0</coordinates>",
            "</Point>",
            "</Placemark>",
        ]
    parts += ["</Document>", "</kml>"]
    path.write_text("\n".join(parts), encoding="utf-8")
    return path


def export_html_report(
    detections: Iterable,
    path: str | Path,
    source: Optional[str] = None,
    title: str = "VectorZero Scan Report",
) -> Path:
    path = Path(path)
    rows = _det_iter(detections)
    trs = []
    markers_js = []
    for i, r in enumerate(rows, 1):
        lab = html.escape(str(r.get("label", "")))
        conf = float(r.get("confidence") or 0)
        lat, lon = r.get("lat"), r.get("lon")
        trs.append(
            "<tr>"
            f"<td>{i}</td><td>{lab}</td><td>{conf:.3f}</td>"
            f"<td>{lat}</td><td>{lon}</td>"
            f"<td>{html.escape(str(r.get('utm_zone') or ''))} "
            f"{r.get('utm_easting') or ''} {r.get('utm_northing') or ''}</td>"
            "</tr>"
        )
        if lat is not None and lon is not None:
            markers_js.append(
                f"L.marker([{lat}, {lon}]).addTo(map).bindPopup("
                f"{json.dumps(str(r.get('label','')) + ' ' + f'{conf:.2f}')});"
            )
    center = "[20, 0]"
    zoom = 2
    if rows:
        try:
            center = f"[{float(rows[0]['lat'])}, {float(rows[0]['lon'])}]"
            zoom = 15
        except Exception:
            pass
    body = f"""<!DOCTYPE html>
<html><head><meta charset="utf-8"/>
<title>{html.escape(title)}</title>
<link rel="stylesheet" href="https://unpkg.com/leaflet@1.9.4/dist/leaflet.css"/>
<script src="https://unpkg.com/leaflet@1.9.4/dist/leaflet.js"></script>
<style>
body{{font-family:system-ui,sans-serif;margin:16px;background:#0d1117;color:#e6edf3}}
table{{border-collapse:collapse;width:100%;margin-top:12px}}
th,td{{border:1px solid #30363d;padding:6px 8px;text-align:left}}
th{{background:#161b22}}
#map{{height:420px;border-radius:8px;margin:12px 0;border:1px solid #30363d}}
.meta{{color:#8b949e;font-size:13px}}
</style></head><body>
<h1>{html.escape(title)}</h1>
<p class="meta">Objects: {len(rows)} · Source: {html.escape(str(source or '—'))} ·
Generated: {datetime.now(timezone.utc).isoformat()}</p>
<div id="map"></div>
<table><thead><tr><th>#</th><th>Label</th><th>Conf</th><th>Lat</th><th>Lon</th><th>UTM</th></tr></thead>
<tbody>{''.join(trs) if trs else '<tr><td colspan="6">No detections</td></tr>'}</tbody></table>
<script>
const map = L.map('map').setView({center}, {zoom});
L.tileLayer('https://{{s}}.tile.openstreetmap.org/{{z}}/{{x}}/{{y}}.png', {{
  maxZoom: 19, attribution: '&copy; OpenStreetMap'
}}).addTo(map);
{chr(10).join(markers_js)}
</script>
</body></html>
"""
    path.write_text(body, encoding="utf-8")
    return path



def export_package(detections, out_dir, source=None, title="VectorZero Scan Report"):
    """Write GeoJSON + KML + HTML into a folder and zip it. Returns zip path."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    base = out_dir / f"vectorzero_{stamp}"
    base.mkdir(parents=True, exist_ok=True)
    rows = _det_iter(detections)
    export_geojson(rows, base / "detections.geojson", source=source)
    export_kml(rows, base / "detections.kml", source=source)
    export_html_report(rows, base / "report.html", source=source, title=title)
    (base / "meta.json").write_text(json.dumps({"source": source, "count": len(rows), "generated": stamp}, indent=2), encoding="utf-8")
    zip_path = out_dir / f"vectorzero_{stamp}.zip"
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for f in base.iterdir():
            zf.write(f, arcname=f.name)
    return zip_path
