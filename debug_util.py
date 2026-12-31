"""Structured debug / diagnostics for VectorZero.

Enable with env VECTORZERO_DEBUG=1 or Settings → Debug mode.
Logs to console + ~/.v0gis/debug.log (rotating-ish, capped).
"""
from __future__ import annotations

from secure_vault import default_root

import logging
import os
import time
import traceback
from pathlib import Path
from typing import Any, Optional

_LOG = logging.getLogger("v0gis.debug")
_ENABLED = os.environ.get("VECTORZERO_DEBUG", "").strip().lower() in ("1", "true", "yes")
_START = time.perf_counter()


def set_enabled(on: bool) -> None:
    global _ENABLED
    _ENABLED = bool(on)
    os.environ["VECTORZERO_DEBUG"] = "1" if on else "0"
    _LOG.info("debug %s", "ON" if on else "OFF")


def enabled() -> bool:
    return _ENABLED


def setup_file_log(vault_root: Optional[Path] = None) -> None:
    root = Path(vault_root) if vault_root else default_root()
    root.mkdir(parents=True, exist_ok=True)
    path = root / "debug.log"
    try:
        fh = logging.FileHandler(path, encoding="utf-8")
        fh.setLevel(logging.DEBUG)
        fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
        logging.getLogger("v0gis").addHandler(fh)
        logging.getLogger("v0gis").setLevel(logging.DEBUG if _ENABLED else logging.INFO)
    except Exception as e:
        _LOG.warning("debug file log failed: %s", e)


def span(name: str, **fields: Any):
    """Context manager for timing blocks."""
    class _Span:
        def __enter__(self):
            self.t0 = time.perf_counter()
            if _ENABLED:
                extra = " ".join(f"{k}={v}" for k, v in fields.items())
                _LOG.debug("BEGIN %s %s", name, extra)
            return self

        def __exit__(self, exc_type, exc, tb):
            dt = (time.perf_counter() - self.t0) * 1000
            if exc:
                _LOG.error("FAIL %s after %.1fms: %s", name, dt, exc)
                if _ENABLED:
                    _LOG.debug("%s", "".join(traceback.format_exception(exc_type, exc, tb)))
            elif _ENABLED:
                _LOG.debug("END %s %.1fms", name, dt)
            return False

    return _Span()


def note(msg: str, **fields: Any) -> None:
    if not _ENABLED:
        return
    extra = " ".join(f"{k}={v}" for k, v in fields.items())
    _LOG.debug("%s %s", msg, extra)


def uptime_s() -> float:
    return time.perf_counter() - _START
