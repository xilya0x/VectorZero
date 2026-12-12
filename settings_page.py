"""Settings tab — clean vertical layout (no overlapping form rows)."""
from __future__ import annotations

import os

from performance import PROFILES
from qt_compat import QtCore, QtWidgets, Signal
from theme import MODES
from ui_chrome import available_chrome_options, detect_desktop


def _labeled_row(label: str, widget: QtWidgets.QWidget) -> QtWidgets.QWidget:
    w = QtWidgets.QWidget()
    lay = QtWidgets.QHBoxLayout(w)
    lay.setContentsMargins(0, 4, 0, 4)
    lay.setSpacing(12)
    lab = QtWidgets.QLabel(label)
    lab.setMinimumWidth(120)
    lab.setObjectName("hint")
    lay.addWidget(lab, 0)
    lay.addWidget(widget, 1)
    return w


class SettingsPage(QtWidgets.QWidget):
    chrome_changed = Signal(str)
    theme_mode_changed = Signal(str)
    visuals_changed = Signal(int, float)
    opengl_changed = Signal(bool)
    profile_changed = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._build()

    def _build(self) -> None:
        W = QtWidgets
        scroll = W.QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(W.QFrame.Shape.NoFrame)
        body = W.QWidget()
        root = W.QVBoxLayout(body)
        root.setContentsMargins(20, 16, 20, 16)
        root.setSpacing(14)

        desk = detect_desktop()
        title = W.QLabel("Settings")
        title.setObjectName("panelTitle")
        hint = W.QLabel(f"Desktop: {desk}  ·  changes apply immediately")
        hint.setObjectName("hint")
        root.addWidget(title)
        root.addWidget(hint)

        # Appearance
        g1 = W.QGroupBox("Appearance")
        v1 = W.QVBoxLayout(g1)
        v1.setSpacing(8)
        self.combo_theme = W.QComboBox()
        _theme_labels = {"system": "System", "dark": "Dark", "light": "Light", "tactical": "Tactical"}
        for m in MODES:
            self.combo_theme.addItem(_theme_labels.get(m, m.capitalize()), m)
        v1.addWidget(_labeled_row("Color mode", self.combo_theme))
        self.combo_chrome = W.QComboBox()
        for opt in available_chrome_options():
            self.combo_chrome.addItem(opt.label, opt.id)
            self.combo_chrome.setItemData(
                self.combo_chrome.count() - 1, opt.description, QtCore.Qt.ItemDataRole.ToolTipRole
            )
        v1.addWidget(_labeled_row("UI style", self.combo_chrome))
        chrome_hint = W.QLabel(
            "Use Classic or Qt Fusion. Native GTK is disabled when the platform plugin is unstable."
            if desk == "gnome"
            else "Classic = VectorZero look. Other entries use installed Qt styles."
        )
        chrome_hint.setObjectName("hint")
        chrome_hint.setWordWrap(True)
        v1.addWidget(chrome_hint)
        root.addWidget(g1)

        # Rendering
        g2 = W.QGroupBox("Rendering")
        v2 = W.QVBoxLayout(g2)
        v2.setSpacing(8)
        self.slider_radius = W.QSlider(QtCore.Qt.Orientation.Horizontal)
        self.slider_radius.setRange(4, 12)
        self.slider_radius.setValue(6)
        self.lbl_radius = W.QLabel("6 px")
        row_r = W.QWidget()
        hr = W.QHBoxLayout(row_r)
        hr.setContentsMargins(0, 0, 0, 0)
        hr.addWidget(self.slider_radius, 1)
        hr.addWidget(self.lbl_radius)
        v2.addWidget(_labeled_row("Corner radius", row_r))

        self.slider_glass = W.QSlider(QtCore.Qt.Orientation.Horizontal)
        self.slider_glass.setRange(55, 100)
        self.slider_glass.setValue(82)
        self.lbl_glass = W.QLabel("82%")
        row_g = W.QWidget()
        hg = W.QHBoxLayout(row_g)
        hg.setContentsMargins(0, 0, 0, 0)
        hg.addWidget(self.slider_glass, 1)
        hg.addWidget(self.lbl_glass)
        v2.addWidget(_labeled_row("Glass", row_g))

        self.chk_gl = W.QCheckBox("OpenGL map viewport (leave off on Intel iGPU)")
        self.chk_gl.setChecked(os.environ.get("VECTORZERO_OPENGL", "").lower() in ("1", "true", "yes"))
        v2.addWidget(self.chk_gl)
        self.chk_debug = W.QCheckBox("Advanced debug log")
        v2.addWidget(self.chk_debug)
        root.addWidget(g2)

        # Cloud
        g_cloud = W.QGroupBox("Cloud AI (optional)")
        vc = W.QVBoxLayout(g_cloud)
        vc.setSpacing(8)
        self.chk_cloud = W.QCheckBox("Enable Hugging Face second-opinion after local scan")
        vc.addWidget(self.chk_cloud)
        self.edit_hf_token = W.QLineEdit()
        self.edit_hf_token.setEchoMode(W.QLineEdit.EchoMode.Password)
        self.edit_hf_token.setPlaceholderText("HF token (hf_...) — local vault only")
        vc.addWidget(_labeled_row("HF token", self.edit_hf_token))
        self.edit_hf_model = W.QLineEdit("facebook/detr-resnet-50")
        vc.addWidget(_labeled_row("HF model", self.edit_hf_model))
        hint_c = W.QLabel("Offline-first: local ONNX always runs. Cloud needs internet + token.")
        hint_c.setObjectName("hint")
        hint_c.setWordWrap(True)
        vc.addWidget(hint_c)
        root.addWidget(g_cloud)

        # Analysis
        g3 = W.QGroupBox("Analysis")
        v3 = W.QVBoxLayout(g3)
        self.combo_profile = W.QComboBox()
        for key, prof in PROFILES.items():
            self.combo_profile.addItem(prof.label, key)
        v3.addWidget(_labeled_row("Scan profile", self.combo_profile))
        tip = W.QLabel(
            "Eco = weak laptop, slow but stable. Performance = strong CPU.\n"
            "Models detect objects (plane, ship, tank…), not named bases."
        )
        tip.setObjectName("hint")
        tip.setWordWrap(True)
        v3.addWidget(tip)
        root.addWidget(g3)

        # Updates
        g_up = W.QGroupBox("Updates")
        vu = W.QVBoxLayout(g_up)
        vu.setSpacing(8)
        self.chk_updates = W.QCheckBox("Tell me when a new version is available")
        self.chk_updates.setChecked(True)
        vu.addWidget(self.chk_updates)
        row_u = W.QHBoxLayout()
        self.btn_check_updates = W.QPushButton("Check now")
        self.lbl_update_status = W.QLabel("")
        self.lbl_update_status.setObjectName("hint")
        self.lbl_update_status.setWordWrap(True)
        row_u.addWidget(self.btn_check_updates)
        row_u.addWidget(self.lbl_update_status, 1)
        vu.addLayout(row_u)
        hint_u = W.QLabel(
            "One anonymous request to GitHub per day. Nothing is downloaded or installed "
            "automatically. Turn this off to stay fully offline."
        )
        hint_u.setObjectName("hint")
        hint_u.setWordWrap(True)
        vu.addWidget(hint_u)
        root.addWidget(g_up)

        root.addStretch(1)
        scroll.setWidget(body)
        outer = W.QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(scroll)

        self.combo_theme.currentIndexChanged.connect(self._emit_theme)
        self.combo_chrome.currentIndexChanged.connect(self._emit_chrome)
        self.slider_radius.valueChanged.connect(self._emit_visuals)
        self.slider_glass.valueChanged.connect(self._emit_visuals)
        self.chk_gl.toggled.connect(self.opengl_changed.emit)
        self.chk_debug.toggled.connect(lambda on: __import__("debug_util").set_enabled(on))
        self.combo_profile.currentIndexChanged.connect(self._emit_profile)

    def _emit_theme(self) -> None:
        self.theme_mode_changed.emit(str(self.combo_theme.currentData()))

    def _emit_chrome(self) -> None:
        self.chrome_changed.emit(str(self.combo_chrome.currentData()))

    def _emit_visuals(self) -> None:
        r = int(self.slider_radius.value())
        g = int(self.slider_glass.value()) / 100.0
        self.lbl_radius.setText(f"{r} px")
        self.lbl_glass.setText(f"{int(self.slider_glass.value())}%")
        self.visuals_changed.emit(r, g)

    def _emit_profile(self) -> None:
        self.profile_changed.emit(str(self.combo_profile.currentData()))

    def load_values(
        self,
        theme_mode: str = "system",
        chrome_id: str = "classic",
        radius: int = 6,
        glass: float = 0.82,
        opengl: bool = False,
        profile: str = "balanced",
    ) -> None:
        def _set_combo(combo: QtWidgets.QComboBox, data) -> None:
            for i in range(combo.count()):
                if combo.itemData(i) == data:
                    combo.setCurrentIndex(i)
                    return

        self.blockSignals(True)
        _set_combo(self.combo_theme, theme_mode)
        _set_combo(self.combo_chrome, chrome_id)
        self.slider_radius.setValue(max(4, min(12, int(radius))))
        self.slider_glass.setValue(int(round(float(glass) * 100)))
        self.lbl_radius.setText(f"{self.slider_radius.value()} px")
        self.lbl_glass.setText(f"{int(round(float(glass) * 100))}%")
        self.chk_gl.setChecked(bool(opengl))
        _set_combo(self.combo_profile, profile)
        self.blockSignals(False)


def persist_cloud_prefs(prefs, enabled: bool, token: str, model: str) -> None:
    if prefs is None:
        return
    try:
        prefs.set("cloud.enabled", "1" if enabled else "0")
        if token:
            prefs.set("cloud.hf_token", token.strip())
        if model:
            prefs.set("cloud.hf_model", model.strip())
    except Exception:
        pass
