"""Specialized detector model profiles.

The app can load different ONNX models for different target domains.
Each profile points at a file under models/ and lists the classes it is
good at. The UI model dropdown is filled from this registry + whatever
.onnx files are present.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

ROOT = Path(__file__).resolve().parent
MODELS_DIR = ROOT / "models"


@dataclass(frozen=True)
class ModelProfile:
    id: str
    label: str
    filename: str
    description: str
    specialty: str          # aerial | ships | aircraft | infrastructure | general
    recommended_conf: float
    names_hint: tuple[str, ...]


# Built-in profiles (files may or may not exist yet — prepare_model fills them)
PROFILES: list[ModelProfile] = [
    ModelProfile(
        id="aerial_vhr10",
        label="Aerial / Satellite (VHR-10)",
        filename="yolov8n_int8.onnx",
        description="General overhead: aircraft, ships, tanks, harbor, bridge, vehicles",
        specialty="aerial",
        recommended_conf=0.22,
        names_hint=("airplane", "ship", "storage_tank", "harbor", "bridge", "vehicle"),
    ),
    ModelProfile(
        id="aerial_vhr10_fp32",
        label="Aerial / Satellite FP32",
        filename="yolov8n_fp32.onnx",
        description="Same as VHR-10 but float32 (slightly more accurate, slower)",
        specialty="aerial",
        recommended_conf=0.32,
        names_hint=("airplane", "ship", "storage_tank", "harbor", "bridge", "vehicle"),
    ),
    ModelProfile(
        id="coco_general",
        label="General COCO (fallback)",
        filename="yolov8n_coco_int8.onnx",
        description="Stock COCO classes — weaker on pure satellite, OK for mixed photos",
        specialty="general",
        recommended_conf=0.40,
        names_hint=("airplane", "boat", "truck", "car", "bus", "train"),
    ),
]


def models_dir() -> Path:
    MODELS_DIR.mkdir(parents=True, exist_ok=True)
    return MODELS_DIR


def resolve_path(filename: str) -> Path:
    return models_dir() / filename


def list_available() -> list[tuple[ModelProfile, Path]]:
    """Profiles whose weight file exists on disk."""
    out = []
    for p in PROFILES:
        path = resolve_path(p.filename)
        if path.is_file():
            out.append((p, path))
    # also pick up any extra .onnx not in registry
    known = {p.filename for p in PROFILES}
    for path in sorted(models_dir().glob("*.onnx")):
        if path.name not in known:
            synthetic = ModelProfile(
                id=path.stem,
                label=path.stem,
                filename=path.name,
                description="Custom ONNX model",
                specialty="custom",
                recommended_conf=0.35,
                names_hint=(),
            )
            out.append((synthetic, path))
    return out


def default_model_path() -> Optional[Path]:
    avail = list_available()
    if not avail:
        # conventional default path even if missing
        p = resolve_path("yolov8n_int8.onnx")
        return p if p.is_file() else None
    # prefer aerial specialty
    for prof, path in avail:
        if prof.specialty == "aerial":
            return path
    return avail[0][1]


def save_names_sidecar(onnx_path: Path, names: list[str]) -> Path:
    side = onnx_path.with_suffix(onnx_path.suffix + ".names.json")
    side.write_text(json.dumps(dict(enumerate(names)), indent=2), encoding="utf-8")
    return side
