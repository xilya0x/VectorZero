"""Qt binding compatibility (PySide6 preferred)."""
from __future__ import annotations

try:
    from PySide6 import QtCore, QtGui, QtWidgets
    from PySide6.QtCore import Signal, Slot, Qt
except ImportError as e:  # pragma: no cover
    raise ImportError("Install PySide6: pip install PySide6") from e

__all__ = ["QtCore", "QtGui", "QtWidgets", "Signal", "Slot", "Qt"]
