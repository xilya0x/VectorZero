"""Map the Phase A class list onto whatever labels a loaded model actually has."""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Optional

_PATH = Path(__file__).resolve().parent / "models" / "classes.json"
_DISPLAY_NAMES = {
    "broccoli": "Tree",
    "pizza": "Tree / crater",
    "clock": "Tree",
    "keyboard": "Building",
    "carrot": "Building",
    "hot dog": "Building",
    "sandwich": "Building",
    "oven": "Road / open terrain",
    "bench": "Road / runway",
    "person": "Container",
    "traffic light": "Container",
}
_AERIAL_DEFAULT = frozenset({
    "airplane", "helicopter", "ship", "boat", "vehicle", "car", "truck", "bus",
    "train", "motorcycle", "bicycle", "storage_tank", "bridge", "harbor", "harbour",
    "runway", "hangar", "building", "building_large", "chimney_stack", "cooling_tower",
    "baseball_diamond", "basketball_court", "ground_track_field", "tennis_court",
    "person", "traffic light", "bench", "potted plant", "broccoli", "pizza", "clock",
    "carrot", "hot dog", "sandwich", "keyboard", "oven",
})


@lru_cache(maxsize=1)
def _catalog() -> dict:
    return json.loads(_PATH.read_text(encoding="utf-8"))


def _alias_index() -> dict[str, str]:
    out: dict[str, str] = {}
    for obj in _catalog()["objects"]:
        oid = obj["id"]
        out[oid.lower()] = oid
        for alias in obj.get("aliases", []):
            out[str(alias).strip().lower()] = oid
    return out


def canonical(label: str) -> Optional[str]:
    return _alias_index().get((label or "").strip().lower())


def display_label(label: str) -> str:
    """Return a user-facing correction for noisy COCO class names."""
    raw = (label or "").strip()
    return _DISPLAY_NAMES.get(raw.lower(), raw)


def labels_for_group(group_id: str, model_labels: list[str]) -> list[str]:
    wanted = set()
    direct_labels = set()
    for g in _catalog()["groups"]:
        if g["id"] == group_id:
            wanted = set(g.get("objects", []))
            direct_labels = {str(label).strip().lower() for label in g.get("labels", [])}
            break
    if not wanted and not direct_labels:
        return []
    hit = []
    for lab in model_labels:
        if canonical(lab) in wanted or lab.strip().lower() in direct_labels:
            hit.append(lab)
    return hit


def combo_entries(model_labels: list[str]) -> list[tuple[str, object]]:
    """(display text, item data) for the target combo."""
    entries: list[tuple[str, object]] = [
        ("Aerial targets", ("aerial", None)),
        ("All classes", None),
    ]
    for g in _catalog()["groups"]:
        if labels_for_group(g["id"], model_labels):
            entries.append((g["label"], ("group", g["id"])))

    grouped: dict[str, list[str]] = {}
    for lab in model_labels:
        if lab.strip().lower() not in _AERIAL_DEFAULT:
            continue
        display = display_label(lab)
        if display != lab:
            grouped.setdefault(display, []).append(lab)
        else:
            entries.append((display, ("class", lab)))
    for display, labels in sorted(grouped.items()):
        entries.append((display, ("classes", tuple(labels))))
    return entries


def targets_from_data(data, model_labels: list[str]) -> Optional[frozenset]:
    """None means scan every class the model knows."""
    if not data:
        return None
    kind, key = data
    if kind == "aerial":
        return frozenset(
            label.lower() for label in model_labels
            if label.strip().lower() in _AERIAL_DEFAULT
        )
    if kind == "class":
        return frozenset({str(key).lower()})
    if kind == "classes":
        return frozenset(str(label).lower() for label in key)
    if kind == "group":
        labs = labels_for_group(str(key), model_labels)
        if not labs:
            return None
        return frozenset(x.lower() for x in labs)
    return None


def labels_matching_targets(targets: Optional[frozenset], model_labels: list[str]) -> Optional[frozenset]:
    """Match a selected target set to a model using known class aliases."""
    if not targets:
        return None
    wanted = {str(label).strip().lower() for label in targets}
    canonical_wanted = {canonical(label) for label in wanted}
    canonical_wanted.discard(None)
    return frozenset(
        label.lower() for label in model_labels
        if label.strip().lower() in wanted or canonical(label) in canonical_wanted
    )
