"""Online place search (Nominatim / optional Google Geocoding)."""
from __future__ import annotations

import json
import urllib.parse
import urllib.request
from typing import Optional

USER_AGENT = "VectorZero (desktop geospatial app; https://github.com/xilya0x/VectorZero)"


def search_place(
    query: str,
    *,
    google_key: Optional[str] = None,
    limit: int = 5,
    timeout: float = 12.0,
) -> list[dict]:
    """Return list of {name, lat, lon, display}.

    Tries Google Geocoding when *google_key* is set; otherwise OpenStreetMap
    Nominatim (free, no key). Requires network.
    """
    q = (query or "").strip()
    if not q:
        return []
    if google_key:
        hits = _google(q, google_key, timeout=timeout)
        if hits:
            return hits[:limit]
    return _nominatim(q, limit=limit, timeout=timeout)


def _nominatim(query: str, limit: int = 5, timeout: float = 12.0) -> list[dict]:
    params = urllib.parse.urlencode({
        "q": query,
        "format": "json",
        "limit": str(limit),
        "addressdetails": "0",
    })
    url = f"https://nominatim.openstreetmap.org/search?{params}"
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    out = []
    for row in data or []:
        try:
            lat = float(row["lat"])
            lon = float(row["lon"])
        except Exception:
            continue
        name = str(row.get("display_name") or query)
        out.append({"name": name, "lat": lat, "lon": lon, "display": name})
    return out


def _google(query: str, key: str, timeout: float = 12.0) -> list[dict]:
    params = urllib.parse.urlencode({"address": query, "key": key})
    url = f"https://maps.googleapis.com/maps/api/geocode/json?{params}"
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    if data.get("status") != "OK":
        return []
    out = []
    for row in data.get("results") or []:
        loc = (row.get("geometry") or {}).get("location") or {}
        try:
            lat = float(loc["lat"])
            lon = float(loc["lng"])
        except Exception:
            continue
        name = str(row.get("formatted_address") or query)
        out.append({"name": name, "lat": lat, "lon": lon, "display": name})
    return out
