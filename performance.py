"""Adaptive performance profiles for weak and strong hardware.

Profiles control ONNX threads, inter-tile delay, tile size and overlap so the
same binary runs gently on a low-end laptop and at full speed on a high-end CPU.

Environment override:
  VECTORZERO_PROFILE=eco|balanced|performance
  VECTORZERO_LOW_END=1   → forces eco
"""
from __future__ import annotations

import os
from pathlib import Path
from dataclasses import dataclass
from typing import Literal

ProfileName = Literal["eco", "balanced", "performance"]


@dataclass(frozen=True)
class PerformanceProfile:
    name: ProfileName
    label: str
    description: str
    onnx_threads: int          # 0 = auto (cpu_count - 1)
    inter_tile_delay_ms: int   # sleep between tiles (0 = none)
    tile_size: int
    overlap: float
    conf_default: float
    enable_mem_arena: bool
    prefetch_tiles: int        # how many tiles to keep warm (1 = strict sequential)


PROFILES: dict[str, PerformanceProfile] = {
    "eco": PerformanceProfile(
        name="eco",
        label="Eco (weak hardware)",
        description="Heavy models OK: 1 thread, long pause, smaller tiles, sequential only. Any laptop.",
        onnx_threads=1,
        inter_tile_delay_ms=220,
        tile_size=512,
        overlap=0.25,
        conf_default=0.22,
        enable_mem_arena=False,
        prefetch_tiles=1,
    ),
    "balanced": PerformanceProfile(
        name="balanced",
        label="Balanced",
        description="Good speed without saturating the machine. Default for most desktops.",
        onnx_threads=0,  # auto
        inter_tile_delay_ms=40,
        tile_size=640,
        overlap=0.22,
        conf_default=0.20,
        enable_mem_arena=True,
        prefetch_tiles=2,
    ),
    "performance": PerformanceProfile(
        name="performance",
        label="Performance (strong hardware)",
        description="Max throughput + multi-scale tiles. High-end CPUs / workstations.",
        onnx_threads=0,  # auto → cpu_count - 1
        inter_tile_delay_ms=0,
        tile_size=640,
        overlap=0.25,
        conf_default=0.18,
        enable_mem_arena=True,
        prefetch_tiles=4,
    ),
}


def detect_default_profile() -> ProfileName:
    env = os.environ.get("VECTORZERO_PROFILE", "").strip().lower()
    if env in PROFILES:
        return env  # type: ignore[return-value]
    if os.environ.get("VECTORZERO_LOW_END", "").strip().lower() in ("1", "true", "yes"):
        return "eco"
    cores = os.cpu_count() or 2
    # rough RAM hint via /proc if available
    ram_gb = _approx_ram_gb()
    if cores <= 4 or (ram_gb is not None and ram_gb < 8):
        return "eco"
    if cores >= 12 and (ram_gb is None or ram_gb >= 16):
        return "performance"
    return "balanced"


def _approx_ram_gb() -> float | None:
    try:
        with open("/proc/meminfo", "r", encoding="utf-8") as f:
            for line in f:
                if line.startswith("MemTotal:"):
                    kb = int(line.split()[1])
                    return kb / (1024 * 1024)
    except Exception:
        return None
    return None


def get_profile(name: str | None = None) -> PerformanceProfile:
    key = (name or detect_default_profile()).lower()
    return PROFILES.get(key, PROFILES["balanced"])


def profile_for_model(profile_name: str, model_path: str | None = None) -> PerformanceProfile:
    """If the ONNX file is large and user picked balanced, nudge toward eco tiling."""
    base = get_profile(profile_name)
    if not model_path:
        return base
    try:
        size_mb = Path(model_path).stat().st_size / (1024 * 1024)
    except Exception:
        return base
    # > 25 MB → treat as "heavy": force sequential + delay unless explicit performance
    if size_mb >= 25 and base.name != "performance":
        return PerformanceProfile(
            name=base.name,
            label=base.label + " (heavy model)",
            description=base.description,
            onnx_threads=1 if base.name == "eco" else base.onnx_threads,
            inter_tile_delay_ms=max(base.inter_tile_delay_ms, 150),
            tile_size=min(base.tile_size, 512) if base.name == "eco" else base.tile_size,
            overlap=max(base.overlap, 0.22),
            conf_default=base.conf_default,
            enable_mem_arena=False if base.name == "eco" else base.enable_mem_arena,
            prefetch_tiles=1,
        )
    return base
