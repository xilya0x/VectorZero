"""Thin Qt binding shim: prefers PySide6, falls back to PyQt6.

All other modules import Qt exclusively from here, so the application runs
unchanged on either binding. Only scoped enums (Qt6 style) are used.
"""
from __future__ import annotations

try:
    from PySide6 import QtCore, QtGui, QtWidgets
    from PySide6.QtCore import Signal, Slot

    BINDING = "PySide6"
except ImportError:  # pragma: no cover - depends on the environment
    from PyQt6 import QtCore, QtGui, QtWidgets
    from PyQt6.QtCore import pyqtSignal as Signal, pyqtSlot as Slot

    BINDING = "PyQt6"

try:
    if BINDING == "PySide6":
        from PySide6.QtOpenGLWidgets import QOpenGLWidget
    else:
        from PyQt6.QtOpenGLWidgets import QOpenGLWidget
except ImportError:  # pragma: no cover
    QOpenGLWidget = None

__all__ = ["QtCore", "QtGui", "QtWidgets", "Signal", "Slot", "QOpenGLWidget", "BINDING"]
