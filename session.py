"""Persist last-used UI state across runs (cross-platform).

Stored as JSON under the vault root (or ~/.v0gis) so Kill-Switch wipes it too.
"""
from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Optional

log = logging.getLogger("v0gis.session")

SESSION_NAME = "session.json"
DEFAULTS = {
    "map_path": None,
    "model_path": None,
    "profile": "balanced",
    "theme": "system",
    "map_provider": "auto_newest",
    "roi": "",
    "conf": 0.35,
    "target": "Aerial targets",
    "window": None,  # [x, y, w, h]
}


def session_path(vault_root: Optional[Path] = None) -> Path:
    if vault_root is not None:
        return Path(vault_root) / SESSION_NAME
    env = __import__("os").environ.get("V0GIS_HOME")
    root = Path(env) if env else Path.home() / ".v0gis"
    root.mkdir(parents=True, exist_ok=True)
    return root / SESSION_NAME


def load_session(vault_root: Optional[Path] = None) -> dict[str, Any]:
    path = session_path(vault_root)
    data = dict(DEFAULTS)
    if not path.is_file():
        return data
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            data.update({k: raw.get(k, data[k]) for k in data})
    except Exception as e:
        log.warning("session load failed: %s", e)
    return data


def save_session(state: dict[str, Any], vault_root: Optional[Path] = None) -> None:
    path = session_path(vault_root)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        merged = dict(DEFAULTS)
        merged.update(state)
        path.write_text(json.dumps(merged, indent=2), encoding="utf-8")
    except Exception as e:
        log.warning("session save failed: %s", e)
