"""Desktop chrome / style presets — cross-platform, lightweight.

Classic (default): Fusion + VectorZero modern QSS (rounded, glass-tint).
Other options map to native Qt styles or platform themes when available.
"""
from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from typing import Optional

from qt_compat import QtWidgets


@dataclass(frozen=True)
class ChromeOption:
    id: str
    label: str
    description: str
    qt_style: Optional[str]  # QStyleFactory key, or None = Fusion
    use_app_qss: bool        # apply VectorZero stylesheet


def _keys() -> set[str]:
    try:
        return {k.lower() for k in QtWidgets.QStyleFactory.keys()}
    except Exception:
        return {"fusion", "windows"}


def detect_desktop() -> str:
    if sys.platform == "win32":
        return "windows"
    if sys.platform == "darwin":
        return "macos"
    de = (os.environ.get("XDG_CURRENT_DESKTOP") or os.environ.get("DESKTOP_SESSION") or "").lower()
    if "gnome" in de:
        return "gnome"
    if "kde" in de or "plasma" in de:
        return "kde"
    if "xfce" in de:
        return "xfce"
    if "cinnamon" in de:
        return "cinnamon"
    if "mate" in de:
        return "mate"
    if "unity" in de:
        return "gnome"
    return "linux"


def available_chrome_options() -> list[ChromeOption]:
    """Options relevant to the current OS / DE. Classic always first (default)."""
    keys = _keys()
    desk = detect_desktop()
    out: list[ChromeOption] = [
        ChromeOption(
            "classic",
            "Classic (VectorZero)",
            "Modern rounded UI with light glass tint — default, works everywhere",
            qt_style="Fusion",
            use_app_qss=True,
        ),
        ChromeOption(
            "fusion",
            "Qt Fusion",
            "Plain cross-platform Qt style, minimal custom styling",
            qt_style="Fusion",
            use_app_qss=False,
        ),
    ]

    if desk == "kde":
        for name in ("breeze", "oxygen", "fusion"):
            if name in keys:
                out.append(ChromeOption(
                    f"kde_{name}", f"KDE ({name})",
                    "Native-ish KDE style when the Qt plugin is installed",
                    qt_style=name if name in keys else "Fusion",
                    use_app_qss=False,
                ))
                break
        out.append(ChromeOption(
            "kde_classic", "KDE + VectorZero",
            "Fusion base with VectorZero modern sheet",
            qt_style="Fusion", use_app_qss=True,
        ))
    if desk == "windows":
        for key, label in (
            ("windows11", "Windows 11"),
            ("windowsvista", "Windows Vista/10"),
            ("windows", "Windows Classic"),
        ):
            if key in keys:
                out.append(ChromeOption(
                    key, label, f"Native Qt «{key}» style",
                    qt_style=key, use_app_qss=False,
                ))
        out.append(ChromeOption(
            "win_modern", "Windows + VectorZero",
            "Fusion with modern rounded VectorZero sheet",
            qt_style="Fusion", use_app_qss=True,
        ))

    if desk == "macos":
        for key in ("macos", "macintosh"):
            if key in keys:
                out.append(ChromeOption(
                    "macos_native", "macOS native",
                    "Native Aqua / macOS Qt style",
                    qt_style=key, use_app_qss=False,
                ))
                break
        out.append(ChromeOption(
            "mac_modern", "macOS + VectorZero",
            "Fusion with modern rounded VectorZero sheet",
            qt_style="Fusion", use_app_qss=True,
        ))

    # de-dupe by id
    seen = set()
    uniq = []
    for o in out:
        if o.id not in seen:
            seen.add(o.id)
            uniq.append(o)
    return uniq


def apply_chrome(app: QtWidgets.QApplication, option_id: str, build_qss) -> ChromeOption:
    """Apply chrome option. build_qss() -> stylesheet str when use_app_qss."""
    opts = {o.id: o for o in available_chrome_options()}
    opt = opts.get(option_id) or opts["classic"]

    style_name = opt.qt_style or "Fusion"
    keys = _keys()
    if style_name.lower() not in keys:
        style_name = "Fusion"
    app.setStyle(style_name)

    if opt.use_app_qss:
        try:
            app.setStyleSheet(build_qss())
        except Exception:
            app.setStyleSheet("")
    else:
        app.setStyleSheet("")

    return opt
