"""Scan history browser — vault-backed projects/timeline."""
from __future__ import annotations

from typing import Optional

from qt_compat import QtCore, QtWidgets, Signal


class HistoryPage(QtWidgets.QWidget):
    open_scan_requested = Signal(int)  # scan_id

    def __init__(self, vault, parent=None):
        super().__init__(parent)
        self._vault = vault
        self._build()

    def _build(self) -> None:
        W = QtWidgets
        lay = W.QVBoxLayout(self)
        lay.setContentsMargins(12, 12, 12, 12)
        title = W.QLabel("Mission history")
        title.setObjectName("panelTitle")
        hint = W.QLabel("Recent scans stored in the local vault (offline).")
        hint.setObjectName("hint")
        lay.addWidget(title)
        lay.addWidget(hint)

        self.table = W.QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["ID", "Status", "Detections", "Source", "Started"])
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.setSelectionBehavior(W.QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(W.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        lay.addWidget(self.table, 1)

        row = W.QHBoxLayout()
        self.btn_refresh = W.QPushButton("Refresh")
        self.btn_load = W.QPushButton("Load detections")
        self.btn_load.setObjectName("primary")
        row.addWidget(self.btn_refresh)
        row.addStretch(1)
        row.addWidget(self.btn_load)
        lay.addLayout(row)

        self.btn_refresh.clicked.connect(self.refresh)
        self.btn_load.clicked.connect(self._load_selected)

    def refresh(self) -> None:
        self.table.setRowCount(0)
        try:
            rows = self._vault.scans.recent(80)
        except Exception:
            return
        for r in rows:
            i = self.table.rowCount()
            self.table.insertRow(i)
            vals = [
                str(r.get("id", "")),
                str(r.get("status", "")),
                str(r.get("detection_count", r.get("detections", ""))),
                str(r.get("source_path", r.get("source", "")))[-60:],
                str(r.get("started_at", r.get("created_at", "")))[:19],
            ]
            for c, v in enumerate(vals):
                self.table.setItem(i, c, QtWidgets.QTableWidgetItem(v))

    def _load_selected(self) -> None:
        items = self.table.selectedItems()
        if not items:
            return
        row = items[0].row()
        id_item = self.table.item(row, 0)
        if not id_item:
            return
        try:
            sid = int(id_item.text())
        except ValueError:
            return
        self.open_scan_requested.emit(sid)
