"""Theme support: OS appearance detection, dark / high-contrast light palettes, manual override.

Detection order (first answer wins):
  1. Qt itself (``QStyleHints.colorScheme()``, Qt >= 6.5). On Linux Qt reads the
     xdg-desktop-portal setting, on Windows and macOS the native preference.
  2. Platform probes for the cases Qt reports "unknown": the Windows registry,
     ``defaults read -g AppleInterfaceStyle`` on macOS, and on Linux the
     freedesktop portal (via ``gdbus``), ``gsettings`` and ``GTK_THEME``.
  3. Lightness of the palette the application started with.

The manager follows live OS changes (Qt signal) while the mode is "system", and
the manual choice is persisted through any object offering ``get(key, default)``
and ``set(key, value)`` (the vault's ``PrefRepository``), so it is wiped with the vault.
"""
from __future__ import annotations

import logging
import os
import shutil
import subprocess
import sys
from dataclasses import asdict, dataclass
from string import Template
from typing import Optional

from qt_compat import QtCore, QtGui, Signal

log = logging.getLogger("v0gis.theme")

PREF_KEY = "ui.theme"
MODES = ("system", "dark", "light", "tactical")
_PROBE_TIMEOUT_S = 1.0


@dataclass(frozen=True)
class ThemePalette:
    name: str
    bg: str
    surface: str
    surface_hover: str
    border: str
    text: str
    text_muted: str
    text_faint: str
    input_bg: str
    accent: str
    primary: str
    primary_hover: str
    cancel: str
    danger: str
    danger_hover: str
    on_color: str          # text on primary / cancel / danger / accent fills
    map_bg: str
    console_bg: str
    level_debug: str
    level_info: str
    level_warning: str
    level_error: str
    detect: str            # overlay colour for AI detections
    change: str            # overlay colour for change-detection results


DARK = ThemePalette(
    name="dark",
    bg="#111816", surface="#1c2723", surface_hover="#27352f", border="#34443d",
    text="#e5eee9", text_muted="#a5b2ab", text_faint="#77867e",
    input_bg="#0d1411", accent="#16785e",
    primary="#14735c", primary_hover="#1d8d71",
    cancel="#8a5a00", danger="#a72e32", danger_hover="#c43b40", on_color="#ffffff",
    map_bg="#101a17", console_bg="#0c120f",
    level_debug="#77867e", level_info="#a5b2ab", level_warning="#e2b64a", level_error="#ff7168",
    detect="#ff765f", change="#f2c14e",
)

# High-contrast light: near-black text on white, 4.5:1+ for every text/background pair.
LIGHT = ThemePalette(
    name="light",
    bg="#f3f6f3", surface="#ffffff", surface_hover="#e8efeb", border="#cbd6d0",
    text="#17231d", text_muted="#4d5e54", text_faint="#66776c",
    input_bg="#ffffff", accent="#087d64",
    primary="#136b53", primary_hover="#0c5844",
    cancel="#8a5a00", danger="#a40e26", danger_hover="#82071e", on_color="#ffffff",
    map_bg="#e4e9e5", console_bg="#f9fbfa",
    level_debug="#66776c", level_info="#4d5e54", level_warning="#7d4e00", level_error="#b4151f",
    detect="#bd362c", change="#8c6000",
)


# Tactical HUD: deep olive / charcoal with amber + phosphor accents
TACTICAL = ThemePalette(
    name="tactical",
    bg="#0b1210", surface="#121a17", surface_hover="#1a2420", border="#2a3a32",
    text="#e8f0ea", text_muted="#9aaca2", text_faint="#6e8076",
    input_bg="#0a100e", accent="#3dffa8",
    primary="#1f6b4f", primary_hover="#2a8a66",
    cancel="#c48a14", danger="#d64545", danger_hover="#f05555", on_color="#0b1210",
    map_bg="#0a0f0d", console_bg="#080c0a",
    level_debug="#6e8076", level_info="#9aaca2", level_warning="#f0b429", level_error="#ff6b6b",
    detect="#f0b429", change="#3dffa8",
)

PALETTES = {"dark": DARK, "light": LIGHT, "tactical": TACTICAL}

_STYLE_TEMPLATE = Template("""
QWidget {
  background: $bg; color: $text; font-size: 13px;
    font-family: "Noto Sans", "Ubuntu", sans-serif;
}
QLabel, QCheckBox { background: transparent; }
QMainWindow { background: $bg; }
QSplitter { background: transparent; }
QSplitter::handle { background: $border; width: 3px; height: 3px; }
QWidget#commandBar, QWidget#activityPanel { background: $surface; }
QWidget#commandBar { background: $surface_glass; border-bottom: 1px solid $border; }
QWidget#resultsPanel { background: $surface; border-left: 1px solid $border; }
QWidget#activityPanel { border-top: 1px solid $border; }
QWidget#activityHeader { background: transparent; }

QPushButton {
    background: $surface_hover; border: 1px solid $border; border-radius: $radius;
    padding: 7px 13px; min-height: 24px; font-weight: 600;
}
QPushButton:hover { background: $surface; border-color: $accent; }
QPushButton:pressed { background: $surface; }
QPushButton:disabled { color: $text_faint; background: $bg; border-color: $border; }
QPushButton[checkable="true"]:checked { background: $accent; border-color: $accent; color: $on_color; }
QPushButton::menu-indicator { subcontrol-position: right center; right: 8px; }
QPushButton#primary {
  background: $primary; border-color: $primary_hover; color: $on_color;
  font-weight: 600; border-radius: $radius;
}
QPushButton#primary:hover { background: $primary_hover; }
QPushButton#primary:disabled { background: $surface; border-color: $border; color: $text_faint; }
QPushButton#cancel { background: $cancel; border-color: $cancel; color: $on_color; font-weight: 600; border-radius: $radius; }
QPushButton#danger { background: $danger; border-color: $danger_hover; color: $on_color; font-weight: 600; border-radius: $radius; }
QPushButton#danger:hover { background: $danger_hover; }
QPushButton#danger:disabled { background: $surface; border-color: $border; color: $text_faint; }

QComboBox, QLineEdit, QDoubleSpinBox, QSpinBox {
  background: $input_bg; border: 1px solid $border; border-radius: $radius;
        padding: 5px 9px; min-height: 24px; selection-background-color: $accent; selection-color: $on_color;
}
QLineEdit, QDoubleSpinBox, QSpinBox {
  selection-background-color: $accent; selection-color: $on_color;
}
QComboBox:hover, QLineEdit:hover, QDoubleSpinBox:hover, QSpinBox:hover { border-color: $accent; }
QComboBox:focus, QLineEdit:focus, QDoubleSpinBox:focus, QSpinBox:focus { border: 1px solid $accent; }
QComboBox::drop-down { border: none; width: 22px; }
QComboBox QAbstractItemView {
    background: $surface; border: 1px solid $border; border-radius: 4px;
    selection-background-color: $accent; selection-color: $on_color; outline: 0; padding: 3px;
}

QMenu {
    background: $surface; border: 1px solid $border; border-radius: 6px; padding: 4px;
}
QMenu::item { padding: 7px 16px; border-radius: 3px; }
QMenu::item:selected { background: $accent; color: $on_color; }
QMenu::item:disabled { color: $text_faint; }
QMenu::separator { height: 1px; background: $border; margin: 4px 10px; }

QTabWidget::pane {
    border: none; border-top: 1px solid $border; background: $bg; top: -1px;
}
QTabBar::tab {
    background: transparent; color: $text_muted; padding: 9px 14px; margin-right: 2px;
    border: none; border-bottom: 2px solid transparent;
}
QTabBar::tab:selected {
    background: transparent; color: $text; font-weight: 600;
    border-bottom: 2px solid $accent;
}
QTabBar::tab:hover:!selected { color: $text; background: $surface_hover; }

QListWidget, QTreeWidget {
    background: $console_bg; border: 1px solid $border; border-radius: 6px; color: $text; outline: 0; padding: 3px;
}
QListWidget::item { padding: 7px 9px; border-radius: 3px; margin: 1px; }
QListWidget::item:selected { background: $accent; color: $on_color; }
QListWidget::item:hover:!selected { background: $surface_hover; }

QLabel#panelTitle { font-size: 11px; font-weight: 700; color: $text_muted; padding: 3px 1px; }
QLabel#sectionLabel { font-size: 10px; font-weight: 700; color: $text_faint; }
QLabel#hint { color: $text_muted; font-size: 11px; }

QPlainTextEdit, QTextEdit {
    background: $console_bg; color: $text; border: 1px solid $border; border-radius: 6px;
  font-family: Consolas, Menlo, "DejaVu Sans Mono", monospace; font-size: 12px; padding: 6px;
  selection-background-color: $accent; selection-color: $on_color;
}
QTableWidget, QTableView {
    background: $console_bg; alternate-background-color: $surface; color: $text; gridline-color: transparent;
    border: 1px solid $border; border-radius: 6px; outline: 0;
  selection-background-color: $accent; selection-color: $on_color;
}
QTableWidget::item, QTableView::item { padding: 5px; border: none; }
QTableWidget::item:selected, QTableView::item:selected {
  background: $accent; color: $on_color;
}
QHeaderView::section {
  background: $surface; color: $text_muted; border: none;
    border-bottom: 1px solid $border; padding: 7px 6px; font-size: 11px; font-weight: 600;
}

QProgressBar {
    background: $bg; border: 1px solid $border; border-radius: 4px;
    text-align: center; height: 18px; color: $text_muted;
}
QProgressBar::chunk {
    background: $accent; border-radius: 3px;
}

QScrollBar:vertical { background: transparent; width: 9px; margin: 2px; }
QScrollBar::handle:vertical { background: $border; border-radius: 4px; min-height: 24px; }
QScrollBar::handle:vertical:hover { background: $text_faint; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QScrollBar:horizontal { background: transparent; height: 9px; margin: 2px; }
QScrollBar::handle:horizontal { background: $border; border-radius: 4px; min-width: 24px; }
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal { width: 0; }

QStatusBar { background: $surface; color: $text_muted; border-top: 1px solid $border; }
QStatusBar::item { border: none; }
QGraphicsView { border: none; background: $map_bg; }
QToolTip {
    background: $surface; color: $text; border: 1px solid $border; border-radius: 4px; padding: 5px 8px;
}
QFrame#missionBar {
    background: $surface_glass; border: none; border-bottom: 1px solid $border; margin: 0;
}
QGroupBox {
  border: 1px solid $border; border-radius: 10px; margin-top: 14px;
  padding: 16px 12px 12px 12px; background: $surface; font-weight: 600;
}
QGroupBox::title { subcontrol-origin: margin; left: 10px; padding: 0 5px; color: $text; }
QCheckBox { spacing: 8px; }
QCheckBox::indicator {
    width: 15px; height: 15px; border-radius: 3px; border: 1px solid $border; background: $input_bg;
}
QCheckBox::indicator:checked { background: $accent; border-color: $accent; }
QSlider::groove:horizontal { height: 6px; background: $surface; border-radius: 3px; }
QSlider::handle:horizontal {
    width: 15px; height: 15px; margin: -5px 0; border-radius: 7px;
  background: $accent; border: 2px solid $on_color;
}
""")


def _hex_to_rgb(h: str) -> tuple[int, int, int]:
    h = h.lstrip("#")
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def build_stylesheet(p: ThemePalette, radius: int = 6, glass: float = 0.82) -> str:
    """Build QSS. glass=1 solid surface; lower = more translucent tint (lightweight glass)."""
    d = asdict(p)
    d["radius"] = f"{max(4, min(12, int(radius)))}px"
    r, g, b = _hex_to_rgb(p.surface)
    a = max(0.55, min(1.0, float(glass)))
    d["surface_glass"] = f"rgba({r},{g},{b},{a:.2f})"
    return _STYLE_TEMPLATE.substitute(d)


# --------------------------------------------------------------------------- #
# OS appearance probes (each returns "dark", "light" or None)
# --------------------------------------------------------------------------- #
def _run(cmd: list[str]) -> Optional[subprocess.CompletedProcess]:
    if shutil.which(cmd[0]) is None:
        return None
    try:
        return subprocess.run(
            cmd, capture_output=True, text=True, timeout=_PROBE_TIMEOUT_S, check=False,
            stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError):
        return None


def _probe_windows() -> Optional[str]:
    if sys.platform != "win32":
        return None
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"
        ) as key:
            value, _ = winreg.QueryValueEx(key, "AppsUseLightTheme")
        return "light" if int(value) else "dark"
    except (OSError, ImportError, ValueError):
        return None


def _probe_macos() -> Optional[str]:
    if sys.platform != "darwin":
        return None
    proc = _run(["defaults", "read", "-g", "AppleInterfaceStyle"])
    if proc is None:
        return None
    if proc.returncode == 0 and "dark" in proc.stdout.lower():
        return "dark"
    # the key is absent while the light appearance is active
    return "light" if proc.returncode != 0 else None


def _probe_linux_portal() -> Optional[str]:
    proc = _run([
        "gdbus", "call", "--session", "--dest", "org.freedesktop.portal.Desktop",
        "--object-path", "/org/freedesktop/portal/desktop",
        "--method", "org.freedesktop.portal.Settings.Read", "org.freedesktop.appearance", "color-scheme",
    ])
    if proc is None or proc.returncode != 0:
        return None
    out = proc.stdout
    if "uint32 1" in out:
        return "dark"
    if "uint32 2" in out:
        return "light"
    return None  # 0 = no preference


def _probe_linux_gsettings() -> Optional[str]:
    proc = _run(["gsettings", "get", "org.gnome.desktop.interface", "color-scheme"])
    if proc is not None and proc.returncode == 0:
        value = proc.stdout.strip().strip("'").lower()
        if value == "prefer-dark":
            return "dark"
        if value == "prefer-light":
            return "light"
    proc = _run(["gsettings", "get", "org.gnome.desktop.interface", "gtk-theme"])
    if proc is not None and proc.returncode == 0 and proc.stdout.strip():
        return "dark" if "dark" in proc.stdout.lower() else "light"
    return None


def _probe_linux_env() -> Optional[str]:
    gtk = os.environ.get("GTK_THEME", "")
    if gtk:
        return "dark" if "dark" in gtk.lower() else "light"
    return None


def _probe_linux() -> Optional[str]:
    if not sys.platform.startswith("linux"):
        return None
    for probe in (_probe_linux_portal, _probe_linux_gsettings, _probe_linux_env):
        result = probe()
        if result:
            return result
    return None


def detect_system_scheme(app: QtCore.QCoreApplication, system_palette: Optional[QtGui.QPalette] = None) -> str:
    """Return "dark" or "light" for the current OS appearance."""
    try:
        scheme = app.styleHints().colorScheme()
        if scheme == QtCore.Qt.ColorScheme.Dark:
            return "dark"
        if scheme == QtCore.Qt.ColorScheme.Light:
            return "light"
    except AttributeError:  # Qt < 6.5 has no colorScheme()
        pass
    for probe in (_probe_windows, _probe_macos, _probe_linux):
        result = probe()
        if result:
            return result
    pal = system_palette or QtGui.QGuiApplication.palette()
    return "dark" if pal.color(QtGui.QPalette.ColorRole.Window).lightness() < 128 else "light"


# --------------------------------------------------------------------------- #
# Manager
# --------------------------------------------------------------------------- #
class ThemeManager(QtCore.QObject):
    """Resolves the effective theme, applies the QPalette and notifies the UI."""

    changed = Signal(str)  # effective theme name: "dark" | "light"

    def __init__(self, app: QtCore.QCoreApplication, prefs=None):
        super().__init__(app)
        self._app = app
        self._prefs = prefs
        self._system_palette = QtGui.QPalette(app.palette())  # captured before we override it
        saved = None
        if prefs is not None:
            try:
                saved = prefs.get(PREF_KEY)
            except Exception:
                saved = None
        self._mode = saved if saved in MODES else "system"
        self._radius = 6
        self._glass = 0.82
        self._use_qss = True
        if prefs is not None:
            try:
                self._radius = max(4, min(12, int(prefs.get("ui.radius") or 6)))
            except Exception:
                self._radius = 6
            try:
                self._glass = max(0.55, min(1.0, float(prefs.get("ui.glass") or 0.82)))
            except Exception:
                self._glass = 0.82
        self._effective = self._resolve()
        signal = getattr(app.styleHints(), "colorSchemeChanged", None)
        if signal is not None:
            signal.connect(self._on_system_changed)
        self.apply_to_app()
        log.info("theme: mode=%s effective=%s radius=%s glass=%.2f", self._mode, self._effective, self._radius, self._glass)

    @property
    def mode(self) -> str:
        return self._mode

    @property
    def effective(self) -> str:
        return self._effective

    @property
    def palette(self) -> ThemePalette:
        return PALETTES[self._effective]

    def stylesheet(self) -> str:
        return build_stylesheet(self.palette, radius=self.radius, glass=self.glass)

    def apply_to_app(self) -> None:
        """Push palette + QSS to the QApplication (no-op if chrome disables QSS)."""
        self._apply_qpalette()
        if getattr(self, "_use_qss", True):
            self._app.setStyleSheet(self.stylesheet())
        else:
            self._app.setStyleSheet("")

    # visual prefs (persisted)
    @property
    def radius(self) -> int:
        return int(getattr(self, "_radius", 6))

    @property
    def glass(self) -> float:
        return float(getattr(self, "_glass", 0.82))

    def set_visuals(self, radius: int | None = None, glass: float | None = None) -> None:
        if radius is not None:
            self._radius = max(4, min(12, int(radius)))
            if self._prefs is not None:
                try:
                    self._prefs.set("ui.radius", str(self._radius))
                except Exception:
                    pass
        if glass is not None:
            self._glass = max(0.55, min(1.0, float(glass)))
            if self._prefs is not None:
                try:
                    self._prefs.set("ui.glass", f"{self._glass:.2f}")
                except Exception:
                    pass
        self.apply_to_app()
        self.changed.emit(self._effective)

    def set_mode(self, mode: str) -> None:
        if mode not in MODES:
            raise ValueError(f"unknown theme mode {mode!r}")
        self._mode = mode
        if self._prefs is not None:
            try:
                self._prefs.set(PREF_KEY, mode)
            except Exception as exc:  # vault closed or wiped
                log.debug("theme preference not saved: %s", exc)
        self._refresh()

    def _resolve(self) -> str:
        if self._mode in PALETTES:
            return self._mode
        return detect_system_scheme(self._app, self._system_palette)

    def _refresh(self) -> None:
        self._effective = self._resolve()
        self.apply_to_app()
        self.changed.emit(self._effective)

    def _on_system_changed(self, *_args) -> None:  # undecorated: the Qt signal carries one argument
        if self._mode == "system":
            self._refresh()

    def _apply_qpalette(self) -> None:
        """Palette for native widgets and dialogs that ignore the stylesheet."""
        p = self.palette
        pal = QtGui.QPalette()
        role = QtGui.QPalette.ColorRole
        for r, colour in (
            (role.Window, p.bg), (role.WindowText, p.text), (role.Base, p.input_bg),
            (role.AlternateBase, p.surface), (role.Text, p.text), (role.Button, p.surface),
            (role.ButtonText, p.text), (role.ToolTipBase, p.surface), (role.ToolTipText, p.text),
            (role.Highlight, p.accent), (role.HighlightedText, p.on_color),
            (role.PlaceholderText, p.text_faint), (role.Link, p.accent),
        ):
            pal.setColor(r, QtGui.QColor(colour))
        for r in (role.WindowText, role.Text, role.ButtonText):
            pal.setColor(QtGui.QPalette.ColorGroup.Disabled, r, QtGui.QColor(p.text_faint))
        self._app.setPalette(pal)
