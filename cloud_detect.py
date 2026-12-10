"""Optional public cloud second-opinion for detection.

Offline-first: cloud is NEVER required. When enabled and a token is set,
small ROI crops (or a downscaled mosaic) can be sent to a public Inference API.

Supported backends:
  - huggingface  (free tier with HF token)  default model: facebook/detr-resnet-50
  - custom URL   (OpenAI-compatible vision is NOT auto-wired; POST raw image bytes)

Env:
  VECTORZERO_CLOUD=1
  VECTORZERO_HF_TOKEN=hf_xxx
  VECTORZERO_HF_MODEL=facebook/detr-resnet-50
"""
from __future__ import annotations

import io
import logging
import os
from dataclasses import dataclass
from typing import Optional

import numpy as np

log = logging.getLogger("v0gis.cloud")


@dataclass
class CloudBox:
    label: str
    confidence: float
    x1: float
    y1: float
    x2: float
    y2: float


def cloud_enabled(prefs=None) -> bool:
    env = os.environ.get("VECTORZERO_CLOUD", "").strip().lower() in ("1", "true", "yes")
    if env:
        return True
    if prefs is not None:
        try:
            return (prefs.get("cloud.enabled") or "") in ("1", "true", "yes")
        except Exception:
            return False
    return False


def hf_token(prefs=None) -> Optional[str]:
    t = os.environ.get("VECTORZERO_HF_TOKEN", "").strip()
    if t:
        return t
    if prefs is not None:
        try:
            return (prefs.get("cloud.hf_token") or "").strip() or None
        except Exception:
            return None
    return None


def hf_model(prefs=None) -> str:
    m = os.environ.get("VECTORZERO_HF_MODEL", "").strip()
    if m:
        return m
    if prefs is not None:
        try:
            return (prefs.get("cloud.hf_model") or "").strip() or "facebook/detr-resnet-50"
        except Exception:
            pass
    return "facebook/detr-resnet-50"


def _rgb_to_jpeg_bytes(rgb: np.ndarray, max_side: int = 1280, quality: int = 85) -> bytes:
    import cv2

    h, w = rgb.shape[:2]
    scale = min(1.0, max_side / max(h, w))
    if scale < 1.0:
        rgb = cv2.resize(rgb, (int(w * scale), int(h * scale)), interpolation=cv2.INTER_AREA)
    bgr = cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)
    ok, buf = cv2.imencode(".jpg", bgr, [int(cv2.IMWRITE_JPEG_QUALITY), quality])
    if not ok:
        raise RuntimeError("jpeg encode failed")
    return bytes(buf)


def detect_hf(
    rgb: np.ndarray,
    token: str,
    model_id: str = "facebook/detr-resnet-50",
    conf: float = 0.25,
    timeout: float = 60.0,
) -> list[CloudBox]:
    """Run Hugging Face Inference API object-detection on one RGB image."""
    import urllib.request
    import json

    payload = _rgb_to_jpeg_bytes(rgb)
    url = f"https://api-inference.huggingface.co/models/{model_id}"
    req = urllib.request.Request(
        url,
        data=payload,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "image/jpeg",
            "Accept": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except Exception as exc:
        log.warning("HF inference failed: %s", exc)
        raise

    # HF object-detection returns list of {label, score, box:{xmin,ymin,xmax,ymax}}
    out: list[CloudBox] = []
    if isinstance(data, dict) and "error" in data:
        raise RuntimeError(data.get("error") or str(data))
    if not isinstance(data, list):
        return out
    h, w = rgb.shape[:2]
    for item in data:
        try:
            score = float(item.get("score", 0))
            if score < conf:
                continue
            box = item.get("box") or item.get("bounding_box") or {}
            x1 = float(box.get("xmin", box.get("x1", 0)))
            y1 = float(box.get("ymin", box.get("y1", 0)))
            x2 = float(box.get("xmax", box.get("x2", 0)))
            y2 = float(box.get("ymax", box.get("y2", 0)))
            # some APIs return normalized 0..1
            if 0 <= x1 <= 1 and 0 <= x2 <= 1 and w > 1:
                x1, x2 = x1 * w, x2 * w
                y1, y2 = y1 * h, y2 * h
            label = str(item.get("label") or "object")
            out.append(CloudBox(label, score, x1, y1, x2, y2))
        except Exception:
            continue
    return out


def cloud_second_opinion(
    rgb: np.ndarray,
    prefs=None,
    conf: float = 0.25,
) -> list[CloudBox]:
    """Entry point used by the UI / scan pipeline. Returns [] if disabled or offline."""
    if not cloud_enabled(prefs):
        return []
    token = hf_token(prefs)
    if not token:
        log.info("cloud enabled but no HF token — skip")
        return []
    model = hf_model(prefs)
    log.info("cloud second-opinion via HF model=%s", model)
    return detect_hf(rgb, token, model_id=model, conf=conf)
