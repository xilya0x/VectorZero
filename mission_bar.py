"""Mission status strip — operational summary under the toolbar."""
from __future__ import annotations

from qt_compat import QtCore, QtWidgets


class MissionBar(QtWidgets.QFrame):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("missionBar")
        lay = QtWidgets.QHBoxLayout(self)
        lay.setContentsMargins(12, 6, 12, 6)
        lay.setSpacing(16)

        def chip(title: str, min_width: int) -> tuple[QtWidgets.QLabel, QtWidgets.QLabel]:
            box = QtWidgets.QVBoxLayout()
            box.setSpacing(0)
            h = QtWidgets.QLabel(title)
            h.setObjectName("hint")
            v = QtWidgets.QLabel("—")
            v.setObjectName("panelTitle")
            box.addWidget(h)
            box.addWidget(v)
            w = QtWidgets.QWidget()
            w.setMinimumWidth(min_width)
            w.setLayout(box)
            lay.addWidget(w)
            return h, v

        _, self.lbl_model = chip("Model", 120)
        _, self.lbl_map = chip("Map", 90)
        _, self.lbl_profile = chip("Profile", 90)
        _, self.lbl_targets = chip("Detections", 96)
        _, self.lbl_status = chip("Status", 88)
        lay.addStretch(1)
        self.lbl_alert = QtWidgets.QLabel("")
        self.lbl_alert.setObjectName("hint")
        lay.addWidget(self.lbl_alert)

    def update_mission(
        self,
        model: str = "—",
        map_name: str = "—",
        profile: str = "—",
        detections: int | str = "—",
        status: str = "idle",
        alert: str = "",
    ) -> None:
        values = (
            (self.lbl_model, model, 18),
            (self.lbl_map, map_name, 18),
            (self.lbl_profile, profile, 18),
            (self.lbl_targets, detections, 12),
            (self.lbl_status, status, 16),
            (self.lbl_alert, alert, 32),
        )
        for label, value, limit in values:
            full_text = str(value)
            label.setText(full_text if len(full_text) <= limit else full_text[:limit - 3] + "...")
            label.setToolTip(full_text)
