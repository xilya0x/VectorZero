"""Main window: themed, minimal, GPU-composited map canvas + scan controls + log console.

The UI thread only draws and handles input. Map loading, model probing, the
anomaly scan, change detection and height estimation all run in background
threads and report through Qt signals. Colours come from ``theme.ThemeManager``,
which follows the OS appearance (dark / high-contrast light) unless overridden.
"""
from __future__ import annotations

from secure_vault import default_root

import html
import logging
import math
import os
import time
from collections import deque
from pathlib import Path
from typing import Callable, Optional

import numpy as np

from ai_worker import BackgroundTask, Detection, ScanParams, ScanWorker, probe_model_labels
from change_detector import ChangeParams, ChangeWorker
from depth_worker import DEFAULT_RELIEF_RATIO, DepthWorker, HeightParams, height_from_shadow
from export_util import export_geojson, export_html_report, export_kml, export_package
from geocode import search_place
from gis_engine import CoordinateConverter, GeoMeta, GISError, load_map_preview, parse_bbox, parse_location
from map_sources import get_provider, refresh_providers, tile_url
from model_fetch import missing_packages, prepare_model, prepare_smart_pack
from models_registry import list_available
from target_classes import combo_entries, targets_from_data
from mosaic import MAX_ROI_TILES, build_roi_geotiff, lonlat_to_tile
from qt_compat import BINDING, QOpenGLWidget, QtCore, QtGui, QtWidgets, Signal, Slot
from secure_vault import Vault
from session import load_session, save_session
from theme import MODES, ThemeManager, ThemePalette
from settings_page import SettingsPage, persist_cloud_prefs
from debug_util import setup_file_log, span
from history_page import HistoryPage
from update_check import CHECK_INTERVAL_S, UpdateInfo, check_for_update
from mission_bar import MissionBar
from multi_scan import discover_models, run_multi_scan
from site_cluster import cluster_sites
from interpret import hover_caption, refine_detections
from cloud_detect import cloud_enabled, cloud_second_opinion, hf_token
from tile_map import LiveMapView
from ui_chrome import apply_chrome

log = logging.getLogger("v0gis.ui")

ALL_TARGETS = "All targets"
MAX_RESULT_ROWS = 5000
MAX_MAP_DETECTIONS = 2500
PREVIEW_MAX_DIM = 4096
LOG_LINES = 2000
PREF_DEPTH_MODEL = "depth.model"
PREF_RELIEF_RATIO = "depth.relief_ratio"


def ndarray_to_qimage(arr: np.ndarray) -> QtGui.QImage:
    arr = np.ascontiguousarray(arr)
    h, w, _ = arr.shape
    data = arr.tobytes()
    return QtGui.QImage(data, w, h, 3 * w, QtGui.QImage.Format.Format_RGB888).copy()


class _LogEmitter(QtCore.QObject):
    message = Signal(str, str)


class QtLogHandler(logging.Handler):
    """Bridges the Python logging module into the on-screen console (thread-safe)."""

    def __init__(self) -> None:
        super().__init__(logging.INFO)
        self.emitter = _LogEmitter()
        self.setFormatter(logging.Formatter("%(name)s: %(message)s"))

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self.emitter.message.emit(record.levelname, self.format(record))
        except Exception:
            self.handleError(record)


class MapView(QtWidgets.QGraphicsView):
    """Pan/zoom map canvas, composited on the GPU through a QOpenGLWidget viewport."""

    cursor_moved = Signal(float, float)
    box_hovered = Signal(str)

    def __init__(self, palette: ThemePalette) -> None:
        super().__init__()
        self._palette = palette
        self._scene = QtWidgets.QGraphicsScene(self)
        self.setScene(self._scene)
        self._overlays: list[tuple[QtWidgets.QGraphicsRectItem, str]] = []
        self._placeholder: Optional[QtWidgets.QGraphicsSimpleTextItem] = None
        # Software viewport by default (stable on Intel iGPU / GNOME). Opt-in: VECTORZERO_OPENGL=1
        self.gpu = False
        wayland = bool(os.environ.get("WAYLAND_DISPLAY"))
        opengl_enabled = os.environ.get("VECTORZERO_OPENGL", "").strip().lower() in ("1", "true", "yes")
        if wayland:
            opengl_enabled = False
        if QOpenGLWidget is not None and opengl_enabled:
            try:
                self.setViewport(QOpenGLWidget())
                self.gpu = True
            except Exception:
                self.gpu = False
        self.setViewportUpdateMode(QtWidgets.QGraphicsView.ViewportUpdateMode.FullViewportUpdate)
        self.setRenderHint(QtGui.QPainter.RenderHint.SmoothPixmapTransform, False)
        self.setDragMode(QtWidgets.QGraphicsView.DragMode.ScrollHandDrag)
        self.setTransformationAnchor(QtWidgets.QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.setResizeAnchor(QtWidgets.QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.setBackgroundBrush(QtGui.QColor(palette.map_bg))
        self.setMouseTracking(True)
        self.show_placeholder()

    # ---------------------------------------------------------------- theme --
    def set_theme(self, palette: ThemePalette) -> None:
        self._palette = palette
        self.setBackgroundBrush(QtGui.QColor(palette.map_bg))
        if self._placeholder is not None:
            self._placeholder.setBrush(QtGui.QColor(palette.text_faint))
        for item, kind in self._overlays:
            self._style_box(item, kind)
        self.viewport().update()

    def _kind_color(self, kind: str) -> QtGui.QColor:
        return QtGui.QColor(self._palette.change if kind == "change" else self._palette.detect)

    def _style_box(self, item: QtWidgets.QGraphicsRectItem, kind: str) -> None:
        colour = self._kind_color(kind)
        pen = QtGui.QPen(colour, 1.6)
        pen.setCosmetic(True)
        fill = QtGui.QColor(colour)
        fill.setAlpha(45)
        item.setPen(pen)
        item.setBrush(QtGui.QBrush(fill))

    # ---------------------------------------------------------------- scene --
    def show_placeholder(self) -> None:
        self._scene.clear()
        self._overlays.clear()
        item = self._scene.addSimpleText("Open a GeoTIFF or MBTiles map to begin  (Ctrl+O)")
        item.setBrush(QtGui.QColor(self._palette.text_faint))
        font = item.font()
        font.setPointSize(16)
        item.setFont(font)
        self._placeholder = item
        self._scene.setSceneRect(item.boundingRect().adjusted(-200, -120, 200, 120))
        self.resetTransform()
        self.centerOn(item)

    def set_image(self, image: QtGui.QImage) -> None:
        self._scene.clear()
        self._overlays.clear()
        self._placeholder = None
        item = self._scene.addPixmap(QtGui.QPixmap.fromImage(image))
        item.setTransformationMode(QtCore.Qt.TransformationMode.FastTransformation)
        rect = item.boundingRect()
        self._scene.setSceneRect(rect)
        self.resetTransform()
        self.centerOn(rect.center())

    def clear_overlays(self, kind: Optional[str] = None) -> None:
        keep: list[tuple[QtWidgets.QGraphicsRectItem, str]] = []
        for item, k in self._overlays:
            if kind is None or k == kind:
                self._scene.removeItem(item)
            else:
                keep.append((item, k))
        self._overlays = keep

    def add_box(self, rect: QtCore.QRectF, tooltip: str, kind: str = "detect") -> QtWidgets.QGraphicsRectItem:
        item = self._scene.addRect(rect)
        self._style_box(item, kind)
        item.setToolTip(tooltip)
        item.setData(0, tooltip)
        item.setAcceptHoverEvents(True)
        item.setZValue(10)
        self._overlays.append((item, kind))
        return item

    def wheelEvent(self, event: QtGui.QWheelEvent) -> None:
        delta = event.angleDelta().y()
        if delta:
            factor = 1.25 ** (delta / 120.0)
            self.scale(factor, factor)

    def mouseMoveEvent(self, event: QtGui.QMouseEvent) -> None:
        pos = self.mapToScene(event.position().toPoint())
        self.cursor_moved.emit(pos.x(), pos.y())
        tip = ""
        for it in self.items(event.position().toPoint()):
            data = it.data(0)
            if isinstance(data, str) and data:
                tip = data
                break
        self.box_hovered.emit(tip)
        super().mouseMoveEvent(event)


def _det_tooltip(d: Detection) -> str:
    _name, text = hover_caption(d)
    return text


class MainWindow(QtWidgets.QMainWindow):
    def __init__(self, vault: Vault, default_model: Optional[str] = None, theme: Optional[ThemeManager] = None):
        super().__init__()
        self._vault = vault
        self._model_path: Optional[str] = None
        self._model_labels: list[str] = []
        self._map_path: Optional[str] = None
        self._src_meta: Optional[GeoMeta] = None
        self._prev_meta: Optional[GeoMeta] = None
        self._prev_conv: Optional[CoordinateConverter] = None
        self._thread: Optional[QtCore.QThread] = None
        self._worker: Optional[QtCore.QObject] = None
        self._app_version: Optional[str] = None
        self._update_busy = False
        self._update_info: Optional[UpdateInfo] = None
        self._scan_after_map_load = False
        self._job_label = "scan"
        self._tasks: dict[int, tuple[BackgroundTask, Callable, Callable]] = {}
        self._last_dets: list[Detection] = []
        self._det_items: list[QtWidgets.QGraphicsRectItem] = []
        self._log_entries: deque[tuple[str, str, str]] = deque(maxlen=LOG_LINES)
        self._wiped = False

        self.theme = theme or ThemeManager(QtWidgets.QApplication.instance(), vault.prefs)

        self.setWindowTitle("VectorZero  ·  V0-GIS")
        self.setMinimumSize(800, 520)
        self.resize(1280, 820)
        self._build_ui()
        try:
            setup_file_log(getattr(self._vault, "root", None))
        except Exception:
            pass
        self.theme.changed.connect(self._apply_theme)
        self._apply_theme(self.theme.effective)
        self._wire_logging()
        self._log("INFO", f"Qt binding: {BINDING} | map rendering: {'OpenGL (GPU)' if self.map_view.gpu else 'software'}")
        self._log("INFO", f"theme: {self.theme.mode} -> {self.theme.effective}")
        self._log("INFO", f"vault: {vault.root}")
        try:
            from performance import detect_default_profile
            self._log("INFO", f"auto hardware profile → {detect_default_profile()}")
        except Exception:
            pass
        if default_model and Path(default_model).is_file():
            self._load_model(default_model)
        else:
            self._log("WARNING", "no model file next to the app — open Models and download Aerial")

    # ------------------------------------------------------------------ UI --
    def _build_ui(self) -> None:
        W = QtWidgets
        from performance import PROFILES, detect_default_profile
        from map_sources import PROVIDERS

        self.btn_open = W.QPushButton("Open map")
        self.btn_model = W.QPushButton("Models")
        self.btn_model.setToolTip("Pick, switch, or download a detector — no terminal")
        self.btn_get_model = W.QPushButton("Get model")
        self.btn_get_model.setObjectName("primary")
        self.btn_get_model.setToolTip("Download Smart pack (aerial + COCO ensemble) or a single model")
        self.combo_target = W.QComboBox()
        self.combo_target.addItem(ALL_TARGETS)
        self.combo_target.setMinimumWidth(175)
        self.combo_target.setToolTip("Choose all classes, a target group, or one class for the next scan")
        self.lbl_target = W.QLabel("Scan target")
        self.lbl_target.setObjectName("hint")
        self.combo_sens = W.QComboBox()
        self.combo_sens.setToolTip("Detection sensitivity. Sensitive finds more (more false positives).")
        for label, val in (
            ("Very sensitive (0.10)", 0.10),
            ("Sensitive (0.15)", 0.15),
            ("Balanced (0.22)", 0.22),
            ("Strict (0.35)", 0.35),
            ("Custom…", -1.0),
        ):
            self.combo_sens.addItem(label, val)
        self.combo_sens.setCurrentIndex(2)  # Balanced
        self.spin_conf = W.QDoubleSpinBox()
        self.spin_conf.setRange(0.05, 0.95)
        self.spin_conf.setSingleStep(0.01)
        self.spin_conf.setDecimals(2)
        self.spin_conf.setValue(0.22)
        self.spin_conf.setPrefix("conf ")
        self.spin_conf.setEnabled(False)
        self.spin_conf.setToolTip("Fine confidence threshold (only when Custom is selected)")
        self.edit_bbox = W.QLineEdit()
        self.edit_bbox.setPlaceholderText("ROI bounds (optional)")
        self.edit_bbox.setToolTip("Enter min longitude, min latitude, max longitude, max latitude")
        self.edit_bbox.setMinimumWidth(220)
        self.edit_goto = W.QLineEdit()
        self.edit_goto.setPlaceholderText("Place name or 13.58, 144.92")
        self.edit_goto.setToolTip("Place name (online search) or coordinates (decimal / DMS)")
        self.edit_goto.setMinimumWidth(260)
        self.btn_goto = W.QPushButton("Go")
        self.btn_goto.setToolTip("Center map on this location")
        self.btn_scan = W.QPushButton("Run scan")
        self.btn_scan.setObjectName("primary")
        self.btn_scan.setEnabled(False)

        # Adaptive power: Eco (weak) ↔ Performance (strong)
        self.combo_profile = W.QComboBox()
        default_prof = detect_default_profile()
        for key, prof in PROFILES.items():
            self.combo_profile.addItem(prof.label, key)
        self.combo_profile.setCurrentIndex(list(PROFILES.keys()).index(default_prof))
        self.combo_profile.setToolTip(
            "Eco = gentle on weak CPUs (slower).\n"
            "Balanced = default.\n"
            "Performance = max speed on strong hardware."
        )

        # Public basemap source (view / optional download). Local files still primary.
        self.combo_map = W.QComboBox()
        self.combo_map.addItem("Auto satellite", "auto_newest")
        for p in PROVIDERS:
            self.combo_map.addItem(f"{p.name} [{p.kind}]", p.id)
        self.combo_map.setMinimumWidth(150)
        self.combo_map.setToolTip(
            "Online basemap for reference.\n"
            "Auto prefers the highest-ranked reachable satellite source. Capture age is reported only when provider metadata exists.\n"
            "AI scan still uses your local GeoTIFF/MBTiles file."
        )

        self.btn_tools = W.QPushButton("Tools")
        menu = W.QMenu(self.btn_tools)
        self.act_change = menu.addAction("Change detection vs. earlier map...")
        self.act_heights = menu.addAction("Estimate heights of last scan...")
        self.act_shadow_height = menu.addAction("Estimate selected height from shadow...")
        menu.addSeparator()
        self.act_depth = menu.addAction("Select depth model...")
        menu.addSeparator()
        self.act_export_geojson = menu.addAction("Export detections → GeoJSON...")
        self.act_export_kml = menu.addAction("Export detections → KML...")
        self.act_export_html = menu.addAction("Export detections → HTML report...")
        self.act_export_pack = menu.addAction("Export full package (ZIP)...")
        menu.addSeparator()
        self.act_refresh_maps = menu.addAction("Refresh map providers...")
        self.act_help = menu.addAction("Keyboard shortcuts & help...")
        self.btn_tools.setMenu(menu)
        self.act_change.setEnabled(False)
        self.act_heights.setEnabled(False)
        self.act_shadow_height.setEnabled(False)
        self.act_export_geojson.setEnabled(False)
        self.act_export_kml.setEnabled(False)
        self.act_export_html.setEnabled(False)
        self.act_export_pack.setEnabled(False)

        self.btn_kill = W.QPushButton("Wipe vault")
        self.btn_kill.setObjectName("danger")
        self.btn_kill.setToolTip("Securely wipe the database, logs and caches (Ctrl+Shift+K)")

        # Two rows so a laptop window does not clip Scan / ROI off the right edge.
        row1 = W.QHBoxLayout()
        row1.setContentsMargins(8, 8, 8, 0)
        row1.setSpacing(8)
        for w in (self.btn_open, self.btn_model, self.btn_get_model, self.combo_map, self.combo_profile):
            row1.addWidget(w)
        row1.addStretch(1)
        row1.addWidget(self.btn_kill)
        row2 = W.QHBoxLayout()
        row2.setContentsMargins(8, 4, 8, 4)
        row2.setSpacing(8)
        for w in (self.lbl_target, self.combo_target, self.combo_sens, self.spin_conf, self.edit_bbox, self.edit_goto, self.btn_goto, self.btn_scan, self.btn_tools):
            row2.addWidget(w)
        row2.addStretch(1)
        top = W.QWidget()
        top.setObjectName("commandBar")
        bar = W.QVBoxLayout(top)
        bar.setContentsMargins(0, 0, 0, 0)
        bar.setSpacing(0)
        bar.addLayout(row1)
        bar.addLayout(row2)

        # Tabs: live explorer (online tiles) + local raster canvas
        self.live_map = LiveMapView()
        self.map_view = MapView(self.theme.palette)
        self.tabs = W.QTabWidget()
        self.tabs.addTab(self.live_map, "Explorer")
        self.tabs.addTab(self.map_view, "Local map")
        self.settings_page = SettingsPage()
        self.tabs.addTab(self.settings_page, "Settings")
        self.history_page = HistoryPage(self._vault)
        self.tabs.addTab(self.history_page, "History")
        self.tabs.setDocumentMode(True)
        self.tabs.setMovable(False)

        # Results panel — table + filter + layers (consistent with Settings chrome)
        self.edit_filter = W.QLineEdit()
        self.edit_filter.setPlaceholderText("Filter label, confidence, or location…")
        self.combo_class_filter = W.QComboBox()
        self.combo_class_filter.addItem("All classes", "")
        self.combo_class_filter.setToolTip("Show only one detected class")
        self.lbl_result_count = W.QLabel("0 results")
        self.lbl_result_count.setObjectName("hint")
        self.spin_min_conf = W.QDoubleSpinBox()
        self.spin_min_conf.setRange(0.0, 0.95)
        self.spin_min_conf.setSingleStep(0.05)
        self.spin_min_conf.setValue(0.0)
        self.spin_min_conf.setPrefix("min ")
        self.spin_min_conf.setToolTip("Hide detections below this confidence")
        self.table_dets = W.QTableWidget(0, 4)
        self.table_dets.setHorizontalHeaderLabels(["Label", "Conf", "Lat", "Lon"])
        self.table_dets.horizontalHeader().setStretchLastSection(True)
        self.table_dets.setSelectionBehavior(W.QAbstractItemView.SelectionBehavior.SelectRows)
        self.table_dets.setEditTriggers(W.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table_dets.setShowGrid(False)
        self.table_dets.setAlternatingRowColors(True)
        self.table_dets.verticalHeader().setVisible(False)
        self.table_dets.setMinimumWidth(200)
        header = self.table_dets.horizontalHeader()
        header.setSectionResizeMode(0, W.QHeaderView.ResizeMode.Stretch)
        for column in range(1, self.table_dets.columnCount()):
            header.setSectionResizeMode(column, W.QHeaderView.ResizeMode.ResizeToContents)
        header.setStretchLastSection(False)
        self.list_dets = W.QListWidget()  # kept for filter compatibility
        self.list_dets.hide()
        self.chk_layer_det = W.QCheckBox("Show detections")
        self.chk_layer_det.setChecked(True)
        self.chk_layer_change = W.QCheckBox("Show changes")
        self.chk_layer_change.setChecked(True)
        self.chk_multi = W.QCheckBox("Multi-model scan")
        self.chk_multi.setToolTip("Run all ticked models and soft-vote labels (airplane beats car on overlap)")
        self.btn_scan_live = W.QPushButton("Scan live ROI")
        self.btn_scan_live.setObjectName("primary")
        self.btn_scan_live.setToolTip("Download Explorer ROI as GeoTIFF and run AI scan")
        self.btn_change = W.QPushButton("Compare maps")
        self.btn_change.setToolTip("Change detection: pick an earlier map of the same area")
        right = W.QWidget()
        right.setObjectName("resultsPanel")
        right.setMinimumWidth(220)
        rv = W.QVBoxLayout(right)
        rv.setContentsMargins(12, 8, 12, 8)
        rv.setSpacing(10)
        lbl = W.QLabel("DETECTIONS")
        lbl.setObjectName("panelTitle")
        rv.addWidget(lbl)
        self.lbl_model_scope = W.QLabel("No detector loaded")
        self.lbl_model_scope.setObjectName("hint")
        self.lbl_model_scope.setWordWrap(True)
        rv.addWidget(self.lbl_model_scope)
        rv.addWidget(self.lbl_result_count)
        rv.addWidget(self.edit_filter)
        fr = W.QHBoxLayout()
        fr.addWidget(self.combo_class_filter, 1)
        fr.addWidget(self.spin_min_conf)
        rv.addLayout(fr)
        rv.addWidget(self.table_dets, 1)
        rv.addWidget(self.chk_layer_det)
        rv.addWidget(self.chk_layer_change)
        rv.addWidget(self.chk_multi)
        rv.addWidget(self.btn_scan_live)
        rv.addWidget(self.btn_change)

        mid = W.QSplitter(QtCore.Qt.Orientation.Horizontal)
        mid.addWidget(self.tabs)
        mid.addWidget(right)
        mid.setCollapsible(1, True)
        mid.setStretchFactor(0, 5)
        mid.setStretchFactor(1, 1)
        mid.setSizes([900, 240])
        self.results_panel = right
        self.workspace_splitter = mid

        self.progress = W.QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.setFormat("idle")
        # QTextEdit, not QPlainTextEdit: appendHtml on the plain editor corrupts
        # the document so Ctrl+C copies nothing (or freezes once the block cap hits).
        self.console = W.QTextEdit()
        self.console.setReadOnly(True)
        self.console.setAcceptRichText(True)
        self.console.setUndoRedoEnabled(False)
        self.console.hide()

        lower = W.QWidget()
        lower.setObjectName("activityPanel")
        lv = W.QVBoxLayout(lower)
        lv.setContentsMargins(8, 4, 8, 8)
        lv.setSpacing(6)
        lv.addWidget(self.progress)
        activity_header = W.QWidget()
        activity_header.setObjectName("activityHeader")
        activity_layout = W.QHBoxLayout(activity_header)
        activity_layout.setContentsMargins(2, 0, 2, 0)
        activity_layout.setSpacing(8)
        activity_label = W.QLabel("ACTIVITY")
        activity_label.setObjectName("sectionLabel")
        self.btn_log_toggle = W.QPushButton("Show log")
        self.btn_log_toggle.setCheckable(True)
        self.btn_log_toggle.setToolTip("Show or hide the application activity log")
        activity_layout.addWidget(activity_label)
        activity_layout.addStretch(1)
        activity_layout.addWidget(self.btn_log_toggle)
        lv.addWidget(activity_header)
        lv.addWidget(self.console)
        self.btn_log_toggle.toggled.connect(self._toggle_activity_log)

        split = W.QSplitter(QtCore.Qt.Orientation.Vertical)
        split.addWidget(mid)
        split.addWidget(lower)
        split.setStretchFactor(0, 4)
        split.setStretchFactor(1, 1)
        split.setCollapsible(0, False)
        split.setCollapsible(1, True)
        split.setSizes([680, 64])
        self.workspace_v_splitter = split

        central = W.QWidget()
        cv = W.QVBoxLayout(central)
        cv.setContentsMargins(0, 0, 0, 0)
        cv.setSpacing(0)
        self.mission_bar = MissionBar()
        cv.addWidget(self._build_update_banner())
        cv.addWidget(top)
        cv.addWidget(self.mission_bar)
        cv.addWidget(split, 1)
        self.setCentralWidget(central)
        self.tabs.currentChanged.connect(self._workspace_tab_changed)
        self._workspace_tab_changed(self.tabs.currentIndex())

        self.lbl_coords = W.QLabel("lat/lon: -")
        self.statusBar().addPermanentWidget(self.lbl_coords)
        self.statusBar().showMessage("ready · right-drag on Explorer to draw ROI")

        self.btn_open.clicked.connect(self.open_map)
        self.btn_model.clicked.connect(self.manage_models)
        self.btn_get_model.clicked.connect(self.download_model)
        self._wire_copy()
        self.btn_scan.clicked.connect(self._scan_clicked)
        self.combo_sens.currentIndexChanged.connect(self._sens_changed)
        self._sens_changed()
        self.btn_goto.clicked.connect(self.goto_location)
        self.edit_goto.returnPressed.connect(self.goto_location)
        self.btn_scan_live.clicked.connect(self.scan_live_roi)
        self.btn_change.clicked.connect(self.start_change_detection)
        self.history_page.open_scan_requested.connect(self._history_open_scan)
        self.chk_layer_det.toggled.connect(lambda on: self._toggle_overlay_kind("detect", on))
        self.chk_layer_change.toggled.connect(lambda on: self._toggle_overlay_kind("change", on))
        self.table_dets.cellClicked.connect(self._result_row_clicked)
        try:
            self.history_page.refresh()
        except Exception:
            pass
        self._update_mission_idle()

        self.btn_kill.clicked.connect(self.kill_switch)
        self.act_change.triggered.connect(self.start_change_detection)
        self.act_shadow_height.triggered.connect(self.start_shadow_height_estimation)
        self.act_heights.triggered.connect(self.start_height_estimation)
        self.act_depth.triggered.connect(self.choose_depth_model)
        self.act_export_geojson.triggered.connect(lambda: self._export("geojson"))
        self.act_export_kml.triggered.connect(lambda: self._export("kml"))
        self.act_export_html.triggered.connect(lambda: self._export("html"))
        self.act_export_pack.triggered.connect(lambda: self._export("pack"))
        self.act_refresh_maps.triggered.connect(self.refresh_map_providers)
        self.act_help.triggered.connect(self.show_help)
        self.combo_class_filter.currentIndexChanged.connect(lambda *_: self._filter_detections(self.edit_filter.text()))
        self.spin_min_conf.valueChanged.connect(lambda *_: self._filter_detections(self.edit_filter.text()))
        self._filter_timer = QtCore.QTimer(self)
        self._filter_timer.setSingleShot(True)
        self._filter_timer.setInterval(180)
        self._filter_timer.timeout.connect(self._filter_detections)
        self.edit_filter.textChanged.connect(lambda *_: self._filter_timer.start())
        sp = self.settings_page
        sp.theme_mode_changed.connect(self._settings_theme)
        sp.chrome_changed.connect(self._settings_chrome)
        sp.visuals_changed.connect(self._settings_visuals)
        sp.opengl_changed.connect(self._settings_opengl)
        sp.profile_changed.connect(self._settings_profile)
        self.combo_profile.currentIndexChanged.connect(self._sync_profile_controls)
        # sync settings form with current state
        try:
            chrome = self._pref("ui.chrome") or "classic"
            gl = (self._pref("ui.opengl") or "0") in ("1", "true", "yes")
            prof = self.combo_profile.currentData() or "balanced"
            sp.load_values(
                theme_mode=self.theme.mode,
                chrome_id=str(chrome),
                radius=self.theme.radius,
                glass=self.theme.glass,
                opengl=gl,
                profile=str(prof),
            )
            # restore cloud prefs into form
            try:
                sp.chk_cloud.setChecked((self._pref("cloud.enabled") or "") in ("1", "true", "yes"))
                sp.edit_hf_token.setText(self._pref("cloud.hf_token") or "")
                sp.edit_hf_model.setText(self._pref("cloud.hf_model") or "facebook/detr-resnet-50")
            except Exception:
                pass
            def _cloud_save():
                try:
                    persist_cloud_prefs(
                        self._vault.prefs,
                        sp.chk_cloud.isChecked(),
                        sp.edit_hf_token.text(),
                        sp.edit_hf_model.text() or "facebook/detr-resnet-50",
                    )
                except Exception:
                    pass
            try:
                sp.chk_cloud.toggled.connect(lambda _=None: _cloud_save())
                sp.edit_hf_token.editingFinished.connect(_cloud_save)
                sp.edit_hf_model.editingFinished.connect(_cloud_save)
            except Exception:
                pass
        except Exception:
            pass
        # update notice: preference + "Check now"
        try:
            sp.chk_updates.setChecked((self._pref("updates.check") or "1") in ("1", "true", "yes"))
            sp.chk_updates.toggled.connect(
                lambda on: self._set_pref("updates.check", "1" if on else "0")
            )
            sp.btn_check_updates.clicked.connect(lambda: self.check_for_updates(manual=True))
        except Exception:
            pass
        self.combo_map.currentIndexChanged.connect(self._map_provider_selected)
        self.map_view.cursor_moved.connect(self._on_cursor)
        self.map_view.box_hovered.connect(self._on_box_hover)
        self.live_map.status.connect(lambda s: self.statusBar().showMessage(s, 4000))
        self.live_map.roi_changed.connect(self._on_live_roi)
        for seq, fn in (
            ("Ctrl+O", self.open_map),
            ("Ctrl+R", self._scan_clicked),
            ("Ctrl+Shift+R", self.scan_live_roi),
            ("Ctrl+Shift+K", self.kill_switch),
            ("Ctrl+E", lambda: self._export("pack")),
            ("F1", self.show_help),
        ):
            QtGui.QShortcut(QtGui.QKeySequence(seq), self).activated.connect(fn)
        self._map_provider_selected(self.combo_map.currentIndex())
        self._restore_session()
        self._sync_profile_controls(self.combo_profile.currentIndex())

    @Slot(int)
    def _sync_profile_controls(self, index: int) -> None:
        profile = self.combo_profile.itemData(index)
        combo = self.settings_page.combo_profile
        for option_index in range(combo.count()):
            if combo.itemData(option_index) == profile:
                combo.blockSignals(True)
                combo.setCurrentIndex(option_index)
                combo.blockSignals(False)
                return

    def _workspace_tab_changed(self, index: int) -> None:
        show_results = index < 2
        self.results_panel.setVisible(show_results)
        self.workspace_splitter.setSizes([900, 240] if show_results else [self.width(), 0])

    def _toggle_activity_log(self, visible: bool) -> None:
        self.console.setVisible(visible)
        self.btn_log_toggle.setText("Hide log" if visible else "Show log")
        sizes = self.workspace_v_splitter.sizes()
        total = sum(sizes) or self.workspace_v_splitter.height()
        activity_height = min(260, max(64, total // 3)) if visible else 64
        self.workspace_v_splitter.setSizes([max(1, total - activity_height), activity_height])

    def _wire_logging(self) -> None:
        self._log_handler = QtLogHandler()
        self._log_handler.emitter.message.connect(self._log)
        logging.getLogger("v0gis").addHandler(self._log_handler)
        logging.getLogger("v0gis").setLevel(logging.INFO)

    # --------------------------------------------------------------- theme --
    @Slot(str)
    def _apply_theme(self, _name: str) -> None:
        if getattr(self.theme, "_use_qss", True):
            self.setStyleSheet(self.theme.stylesheet())
        else:
            self.setStyleSheet("")
        self.map_view.set_theme(self.theme.palette)
        self._render_log()
        combo = self.settings_page.combo_theme
        combo.blockSignals(True)
        combo.setCurrentIndex(MODES.index(self.theme.mode))
        combo.blockSignals(False)

    # ------------------------------------------------------------- console --
    def _format_log(self, entry: tuple[str, str, str]) -> str:
        stamp, level, message = entry
        p = self.theme.palette
        colour = {"DEBUG": p.level_debug, "WARNING": p.level_warning, "ERROR": p.level_error,
                  "CRITICAL": p.level_error}.get(level, p.level_info)
        return (
            f'<span style="color:{p.text_faint}">{stamp}</span> '
            f'<span style="color:{colour}">[{html.escape(level)}] {html.escape(message)}</span>'
        )

    def _render_log(self) -> None:
        self.console.setUpdatesEnabled(False)
        self.console.clear()
        for entry in self._log_entries:
            self.console.append(self._format_log(entry))
        self._trim_console()
        self.console.setUpdatesEnabled(True)
        bar = self.console.verticalScrollBar()
        bar.setValue(bar.maximum())

    def _trim_console(self) -> None:
        doc = self.console.document()
        extra = doc.blockCount() - LOG_LINES
        if extra <= 0:
            return
        cursor = QtGui.QTextCursor(doc)
        cursor.beginEditBlock()
        cursor.movePosition(QtGui.QTextCursor.MoveOperation.Start)
        cursor.movePosition(
            QtGui.QTextCursor.MoveOperation.Down,
            QtGui.QTextCursor.MoveMode.KeepAnchor,
            extra,
        )
        cursor.removeSelectedText()
        cursor.endEditBlock()

    @Slot(str, str)
    def _log(self, level: str, message: str) -> None:
        entry = (QtCore.QTime.currentTime().toString("HH:mm:ss"), level.upper(), message)
        self._log_entries.append(entry)
        self.console.append(self._format_log(entry))
        self._trim_console()

    # --------------------------------------------------- background tasks ----
    def _submit(self, fn: Callable, args: tuple, on_result: Callable, on_error: Callable) -> None:
        task = BackgroundTask(fn, *args)
        self._tasks[task.task_id] = (task, on_result, on_error)
        task.signals.result.connect(self._task_result)
        task.signals.error.connect(self._task_error)
        QtCore.QThreadPool.globalInstance().start(task)

    @Slot(int, object)
    def _task_result(self, task_id: int, payload: object) -> None:
        entry = self._tasks.pop(task_id, None)
        if entry:
            entry[1](payload)

    @Slot(int, str)
    def _task_error(self, task_id: int, message: str) -> None:
        entry = self._tasks.pop(task_id, None)
        if entry:
            entry[2](message)

    # ------------------------------------------------------------- updates --
    def _build_update_banner(self) -> QtWidgets.QFrame:
        W = QtWidgets
        bar = W.QFrame()
        bar.setObjectName("updateBanner")
        bar.setStyleSheet(
            "#updateBanner{background:#1f6feb;}"
            "#updateBanner QLabel{color:white;font-weight:600;}"
            "#updateBanner QPushButton{color:white;background:transparent;"
            "border:1px solid rgba(255,255,255,150);border-radius:4px;padding:3px 10px;}"
            "#updateBanner QPushButton:hover{background:rgba(255,255,255,45);}"
        )
        lay = W.QHBoxLayout(bar)
        lay.setContentsMargins(12, 6, 12, 6)
        lay.setSpacing(8)
        self.lbl_update = W.QLabel("")
        btn_open = W.QPushButton("What's new")
        btn_skip = W.QPushButton("Skip this version")
        btn_later = W.QPushButton("Later")
        btn_open.clicked.connect(self._open_update_page)
        btn_skip.clicked.connect(self._skip_update)
        btn_later.clicked.connect(bar.hide)
        for w in (self.lbl_update,):
            lay.addWidget(w, 1)
        for w in (btn_open, btn_skip, btn_later):
            lay.addWidget(w)
        bar.hide()
        self.update_banner = bar
        return bar

    def start_update_check(self, current_version: str) -> None:
        """Called once after the window is shown. Honours the setting and checks at most once a day."""
        self._app_version = current_version
        if os.environ.get("VECTORZERO_NO_UPDATE_CHECK") == "1":
            return
        if (self._pref("updates.check") or "1") not in ("1", "true", "yes"):
            return
        try:
            last = float(self._pref("updates.last_check") or 0)
        except ValueError:
            last = 0.0
        if time.time() - last < CHECK_INTERVAL_S:
            return
        self.check_for_updates(manual=False)

    def check_for_updates(self, manual: bool = False) -> None:
        version = self._app_version
        status = self.settings_page.lbl_update_status
        if not version or self._update_busy:
            return
        self._update_busy = True
        if manual:
            status.setText("Checking…")

        def _ok(info) -> None:
            self._update_busy = False
            self._set_pref("updates.last_check", str(int(time.time())))
            self._update_result(info, manual)

        def _err(message: str) -> None:
            self._update_busy = False
            log.info("update check failed: %s", message)
            if manual:
                status.setText("Could not check for updates (offline?).")

        self._submit(check_for_update, (version,), _ok, _err)

    def _update_result(self, info: Optional[UpdateInfo], manual: bool) -> None:
        status = self.settings_page.lbl_update_status
        if info is None:
            if manual:
                status.setText(f"You have the latest version ({self._app_version}).")
            return
        self._update_info = info
        status.setText(f"Version {info.version} is available.")
        self._log("info", f"Update available: {info.version}  {info.url}")
        if not manual and self._pref("updates.skip") == info.version:
            return  # the user chose to skip this one; a manual check still shows it
        self.lbl_update.setText(f"VectorZero {info.version} is available. You have {self._app_version}.")
        self.update_banner.show()
        self.statusBar().showMessage(f"Update available: VectorZero {info.version}", 10000)

    def _open_update_page(self) -> None:
        if self._update_info is not None:
            QtGui.QDesktopServices.openUrl(QtCore.QUrl(self._update_info.url))

    def _skip_update(self) -> None:
        if self._update_info is not None:
            self._set_pref("updates.skip", self._update_info.version)
        self.update_banner.hide()

    def _pref(self, key: str, default: Optional[str] = None) -> Optional[str]:
        try:
            return self._vault.prefs.get(key, default)
        except Exception:
            return default

    def _set_pref(self, key: str, value: str) -> None:
        try:
            self._vault.prefs.set(key, value)
        except Exception as exc:
            log.debug("preference %s not saved: %s", key, exc)

    # ----------------------------------------------------------- map/model --
    def open_map(self) -> None:
        self._choose_map(scan_after_load=False)

    def _choose_map(self, scan_after_load: bool) -> None:
        if self._thread is not None or self._wiped:
            return
        path, _ = QtWidgets.QFileDialog.getOpenFileName(
            self, "Open map", "", "Geospatial rasters (*.tif *.tiff *.mbtiles);;All files (*)"
        )
        if not path:
            return
        self._scan_after_map_load = scan_after_load
        self._log("INFO", f"loading {path} ...")
        self.statusBar().showMessage("loading map...")
        self.btn_open.setEnabled(False)
        self._submit(load_map_preview, (path, PREVIEW_MAX_DIM),
                     lambda r, p=path: self._map_loaded(p, r), self._map_failed)

    def _debug_phase(self, phase: str) -> None:
        try:
            log.info("mosaic debug: %s", phase)
            with open(str(default_root() / "mosaic_debug.log"), "a", encoding="utf-8") as f:
                import datetime
                f.write(f"{datetime.datetime.now().isoformat()} {phase}\n")
        except Exception:
            pass

    def _map_loaded(self, path: str, result: tuple) -> None:
        self._debug_phase("mosaic preview loaded")
        src_meta, img, prev_meta = result
        self._map_path = path
        self._src_meta, self._prev_meta = src_meta, prev_meta
        self._last_dets, self._det_items = [], []
        try:
            self._prev_conv = prev_meta.converter()
        except Exception as exc:
            self._prev_conv = None
            self._log("WARNING", f"cursor coordinates unavailable: {exc}")
        self.map_view.set_image(ndarray_to_qimage(img))
        self.btn_open.setEnabled(True)
        self._log("INFO", f"map ready: {src_meta.width}x{src_meta.height}px, {src_meta.driver}, {src_meta.crs[:40]}")
        self.statusBar().showMessage(f"{Path(path).name} loaded")
        self._update_scan_enabled()
        self._update_mission_idle()
        if self._scan_after_map_load:
            self._scan_after_map_load = False
            QtCore.QTimer.singleShot(50, self._start_scan_on_current)

    def _map_failed(self, message: str) -> None:
        self._scan_after_map_load = False
        self.btn_open.setEnabled(True)
        self._log("ERROR", f"map load failed - {message}")
        self.statusBar().showMessage("map load failed")

    def _wire_copy(self) -> None:
        """Ctrl+C on the results table copies rows. The log is a real text editor."""
        copy_sc = QtGui.QShortcut(QtGui.QKeySequence.StandardKey.Copy, self.table_dets)
        copy_sc.setContext(QtCore.Qt.ShortcutContext.WidgetShortcut)
        copy_sc.activated.connect(self._copy_results)
        self.table_dets.setContextMenuPolicy(QtCore.Qt.ContextMenuPolicy.ActionsContextMenu)
        act = QtGui.QAction("Copy rows", self.table_dets)
        act.triggered.connect(self._copy_results)
        self.table_dets.addAction(act)
        act_all = QtGui.QAction("Copy all visible rows", self.table_dets)
        act_all.triggered.connect(lambda: self._copy_results(all_visible=True))
        self.table_dets.addAction(act_all)
        self.lbl_coords.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        self.lbl_coords.setCursor(QtCore.Qt.CursorShape.IBeamCursor)

    def _copy_results(self, all_visible: bool = False) -> None:
        table = self.table_dets
        if all_visible:
            rows = [r for r in range(table.rowCount()) if not table.isRowHidden(r)]
        else:
            rows = sorted({i.row() for i in table.selectedIndexes()})
            if not rows and table.currentRow() >= 0:
                rows = [table.currentRow()]
        if not rows:
            return
        lines = []
        for r in rows:
            cells = []
            for c in range(table.columnCount()):
                item = table.item(r, c)
                cells.append(item.text() if item is not None else "")
            lines.append("\t".join(cells))
        text = "\n".join(lines)
        QtWidgets.QApplication.clipboard().setText(text)
        self.statusBar().showMessage(f"copied {len(lines)} row(s)", 2500)



    def _sens_changed(self) -> None:
        data = self.combo_sens.currentData()
        custom = data is None or float(data) < 0
        self.spin_conf.setEnabled(custom)
        if not custom:
            self.spin_conf.setValue(float(data))

    def _effective_conf(self) -> float:
        data = self.combo_sens.currentData()
        if data is None or float(data) < 0:
            return float(self.spin_conf.value())
        return float(data)

    def goto_location(self) -> None:
        text = (self.edit_goto.text() or "").strip()
        if not text:
            self.statusBar().showMessage("Enter coordinates or a place name", 3000)
            return
        lon = lat = None
        try:
            lon, lat = parse_location(text)
        except Exception:
            lon = lat = None
        if lon is None:
            self.statusBar().showMessage("Searching online…", 2000)
            self.btn_goto.setEnabled(False)
            try:
                key = None
                try:
                    key = self._vault.prefs.get("google_geocode_key") or None
                except Exception:
                    key = None

                def _place_search_done(hits):
                    self.btn_goto.setEnabled(True)
                    if not hits:
                        QtWidgets.QMessageBox.information(self, "Place search", "No results for that query.")
                        return
                    if len(hits) == 1:
                        h = hits[0]
                    else:
                        labels = [h["display"] for h in hits]
                        choice, ok = QtWidgets.QInputDialog.getItem(
                            self, "Choose place", "Results:", labels, 0, False)
                        if not ok:
                            return
                        h = hits[labels.index(choice)]
                    lat, lon = h["lat"], h["lon"]
                    self.edit_goto.setText(h["display"])
                    try:
                        for i in range(self.tabs.count()):
                            if self.tabs.tabText(i).lower().startswith("explorer"):
                                self.tabs.setCurrentIndex(i)
                                break
                    except Exception:
                        pass
                    self.live_map.go_to(float(lon), float(lat), zoom=15)
                    self.lbl_coords.setText(f"lat {float(lat):.6f}   lon {float(lon):.6f}")
                    self.statusBar().showMessage(f"centered on {float(lat):.6f}, {float(lon):.6f}", 4000)
                    self._log("INFO", f"go to {float(lat):.6f},{float(lon):.6f}")

                def _place_search_failed(message):
                    self.btn_goto.setEnabled(True)
                    QtWidgets.QMessageBox.warning(
                        self, "Place search",
                        f"Online search failed.\n{message}\n\nTip: check network, or paste coordinates.",
                    )

                self._submit(
                    lambda: search_place(text, google_key=key or None, limit=6),
                    (),
                    _place_search_done,
                    _place_search_failed,
                )
            except Exception as exc:
                self.btn_goto.setEnabled(True)
                QtWidgets.QMessageBox.warning(
                    self, "Place search",
                    f"Online search failed.\n{exc}\n\nTip: check network, or paste coordinates.",
                )
            return
        try:
            for i in range(self.tabs.count()):
                if self.tabs.tabText(i).lower().startswith("explorer"):
                    self.tabs.setCurrentIndex(i)
                    break
        except Exception:
            pass
        z = 15 if getattr(self.live_map, "_z", 3) < 12 else None
        self.live_map.go_to(float(lon), float(lat), zoom=z)
        self.lbl_coords.setText(f"lat {float(lat):.6f}   lon {float(lon):.6f}")
        self.statusBar().showMessage(f"centered on {float(lat):.6f}, {float(lon):.6f}", 4000)
        self._log("INFO", f"go to {float(lat):.6f}, {float(lon):.6f}")


    def manage_models(self) -> None:
        if self._thread is not None or self._wiped or getattr(self, "_model_fetching", False):
            return
        W = QtWidgets
        dlg = W.QDialog(self)
        dlg.setWindowTitle("Models · ensemble")
        dlg.resize(560, 420)
        lay = W.QVBoxLayout(dlg)
        title = W.QLabel("Installed detectors")
        title.setObjectName("panelTitle")
        lay.addWidget(title)
        hint = W.QLabel(
            "Select one model to Use, or tick several and enable Multi-model scan "
            "so they vote together (fixes airplane↔car confusions)."
        )
        hint.setObjectName("hint")
        hint.setWordWrap(True)
        lay.addWidget(hint)

        lst = W.QListWidget()
        lst.setSelectionMode(W.QAbstractItemView.SelectionMode.ExtendedSelection)
        rows = list_available()
        for prof, path in rows:
            item = W.QListWidgetItem(f"{prof.label}\n{path.name}  ·  {prof.specialty}")
            item.setData(QtCore.Qt.ItemDataRole.UserRole, str(path))
            item.setToolTip(prof.description)
            item.setFlags(item.flags() | QtCore.Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(QtCore.Qt.CheckState.Checked if prof.specialty == "aerial" else QtCore.Qt.CheckState.Unchecked)
            lst.addItem(item)
            if self._model_path and Path(self._model_path).resolve() == path.resolve():
                lst.setCurrentItem(item)
        if lst.count() == 0:
            empty = W.QListWidgetItem("No models yet — download Aerial first")
            empty.setFlags(QtCore.Qt.ItemFlag.NoItemFlags)
            lst.addItem(empty)
        lay.addWidget(lst, 1)

        row = W.QHBoxLayout()
        btn_use = W.QPushButton("Use selected")
        btn_use.setObjectName("primary")
        btn_vote = W.QPushButton("Vote with checked")
        btn_air = W.QPushButton("Download aerial")
        btn_coco = W.QPushButton("Download COCO")
        btn_file = W.QPushButton("Browse…")
        btn_close = W.QPushButton("Close")
        for b in (btn_use, btn_vote, btn_air, btn_coco, btn_file, btn_close):
            row.addWidget(b)
        lay.addLayout(row)

        def _use() -> None:
            item = lst.currentItem()
            path = item.data(QtCore.Qt.ItemDataRole.UserRole) if item else None
            if not path:
                return
            dlg.accept()
            self._load_model(str(path))

        def _vote() -> None:
            paths = []
            for i in range(lst.count()):
                it = lst.item(i)
                if it.checkState() == QtCore.Qt.CheckState.Checked:
                    p = it.data(QtCore.Qt.ItemDataRole.UserRole)
                    if p:
                        paths.append(str(p))
            if not paths:
                W.QMessageBox.information(dlg, "Ensemble", "Tick at least one model.")
                return
            # primary = first checked or current
            primary = paths[0]
            cur = lst.currentItem()
            if cur and cur.data(QtCore.Qt.ItemDataRole.UserRole):
                primary = str(cur.data(QtCore.Qt.ItemDataRole.UserRole))
            self._ensemble_paths = paths
            if hasattr(self, "chk_multi"):
                self.chk_multi.setChecked(True)
            dlg.accept()
            self._load_model(primary)
            self._log("INFO", f"ensemble voting with {len(paths)} model(s)")

        def _file() -> None:
            path, _ = W.QFileDialog.getOpenFileName(dlg, "Select ONNX model", "", "ONNX models (*.onnx)")
            if path:
                dlg.accept()
                self._load_model(path)

        def _dl(coco: bool) -> None:
            dlg.accept()
            self._start_model_download(coco)

        btn_use.clicked.connect(_use)
        btn_vote.clicked.connect(_vote)
        btn_file.clicked.connect(_file)
        btn_air.clicked.connect(lambda: _dl(False))
        btn_coco.clicked.connect(lambda: _dl(True))
        btn_close.clicked.connect(dlg.reject)
        lst.itemDoubleClicked.connect(lambda _item: _use())
        dlg.exec()


    def download_model(self) -> None:
        if self._thread is not None or self._wiped or getattr(self, "_model_fetching", False):
            return
        box = QtWidgets.QMessageBox(self)
        box.setWindowTitle("Download model")
        box.setIcon(QtWidgets.QMessageBox.Icon.Question)
        box.setText(
            "Choose a detector pack.\n\n"
            "Smart pack (recommended): aerial satellite model + COCO helper, "
            "multi-model voting ON, lower confidence — best real-world accuracy.\n\n"
            "Aerial only: VHR-10 classes (airplane, ship, tank, harbor…).\n"
            "Aerial FP32: same, slightly more accurate, heavier.\n"
            "COCO: general fallback."
        )
        smart = box.addButton("Smart pack", QtWidgets.QMessageBox.ButtonRole.AcceptRole)
        aerial = box.addButton("Aerial only", QtWidgets.QMessageBox.ButtonRole.ActionRole)
        aerial_fp = box.addButton("Aerial FP32", QtWidgets.QMessageBox.ButtonRole.ActionRole)
        coco = box.addButton("COCO fallback", QtWidgets.QMessageBox.ButtonRole.ActionRole)
        box.addButton(QtWidgets.QMessageBox.StandardButton.Cancel)
        box.exec()
        clicked = box.clickedButton()
        if clicked is smart:
            self._start_smart_pack(prefer_fp32=False)
        elif clicked is aerial:
            self._start_model_download(False, skip_quant=False)
        elif clicked is aerial_fp:
            self._start_model_download(False, skip_quant=True)
        elif clicked is coco:
            self._start_model_download(True, skip_quant=False)

    def _start_model_download(self, use_coco: bool, skip_quant: bool = False) -> None:
        install = False
        missing = missing_packages(use_coco)
        if missing:
            answer = QtWidgets.QMessageBox.question(
                self,
                "Install model tools",
                "These packages are needed to download and export the model:\n\n"
                + ", ".join(missing)
                + "\n\nInstall them now with pip?",
            )
            if answer != QtWidgets.QMessageBox.StandardButton.Yes:
                return
            install = True
        self._model_fetching = True
        self.btn_get_model.setEnabled(False)
        self.progress.setRange(0, 0)
        self.progress.setFormat("preparing model…")
        self._log("INFO", "model download started" + (" (COCO)" if use_coco else " (aerial)"))
        self._submit(
            lambda: str(prepare_model(coco=use_coco, install_deps=install, skip_quant=skip_quant)),
            (),
            self._model_downloaded,
            self._model_download_failed,
        )

    def _start_smart_pack(self, prefer_fp32: bool = False) -> None:
        install = False
        missing = missing_packages(False)
        if missing:
            answer = QtWidgets.QMessageBox.question(
                self,
                "Install model tools",
                "These packages are needed:\n\n" + ", ".join(missing) + "\n\nInstall with pip?",
            )
            if answer != QtWidgets.QMessageBox.StandardButton.Yes:
                return
            install = True
        self._model_fetching = True
        self.btn_get_model.setEnabled(False)
        self.progress.setRange(0, 0)
        self.progress.setFormat("smart pack…")
        self._log("INFO", "smart pack download started")
        self._submit(
            lambda: [str(p) for p in prepare_smart_pack(install_deps=install, prefer_fp32=prefer_fp32)],
            (),
            self._smart_pack_done,
            self._model_download_failed,
        )

    def _smart_pack_done(self, paths) -> None:
        self._model_fetching = False
        self.btn_get_model.setEnabled(True)
        self.progress.setRange(0, 100)
        self.progress.setValue(100)
        self.progress.setFormat("smart pack ready")
        paths = list(paths or [])
        self._log("INFO", f"smart pack: {paths}")
        if paths:
            self._load_model(paths[0])
        try:
            self.chk_multi.setChecked(True)
        except Exception:
            pass
        try:
            if hasattr(self, "spin_conf"):
                self.spin_conf.setValue(0.18)
            elif hasattr(self, "combo_sens"):
                for i in range(self.combo_sens.count()):
                    if "sensitive" in self.combo_sens.itemText(i).lower():
                        self.combo_sens.setCurrentIndex(i)
                        break
        except Exception:
            pass
        self.statusBar().showMessage(
            "Smart pack ready — Multi-model ON. Scan an ROI.", 8000)

    def _model_downloaded(self, path: str) -> None:
        self._model_fetching = False
        self.btn_get_model.setEnabled(True)
        self.progress.setRange(0, 100)
        self.progress.setValue(100)
        self.progress.setFormat("model ready")
        self._log("INFO", f"downloaded {path}")
        self._load_model(path)

    def _model_download_failed(self, message: str) -> None:
        self._model_fetching = False
        self.btn_get_model.setEnabled(True)
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.setFormat("model download failed")
        self._log("ERROR", f"model download failed — {message}")
        QtWidgets.QMessageBox.warning(self, "Model download failed", message)

    def choose_model(self) -> None:
        if self._thread is not None or self._wiped:
            return
        path, _ = QtWidgets.QFileDialog.getOpenFileName(self, "Select ONNX model", "", "ONNX models (*.onnx)")
        if path:
            self._load_model(path)

    def _load_model(self, path: str) -> None:
        self._log("INFO", f"probing model {Path(path).name} ...")
        self._submit(probe_model_labels, (path,),
                     lambda labels, p=path: self._model_probed(p, labels),
                     lambda m: self._log("ERROR", f"model load failed - {m}"))

    def _model_probed(self, path: str, labels: list) -> None:
        self._model_path = path
        self._model_labels = list(labels)
        self.lbl_model_scope.setText(f"{Path(path).name} · {len(labels)} classes")
        self.lbl_model_scope.setToolTip("Available classes:\n" + "\n".join(labels))
        self.combo_target.clear()
        for text, data in combo_entries(list(labels)):
            self.combo_target.addItem(text, data)
        self._log("INFO", f"model ready: {Path(path).name} ({len(labels)} classes)")
        self._log("INFO", "classes: " + ", ".join(sorted(labels)[:20]) + ("…" if len(labels) > 20 else ""))
        aerial_keys = {"airplane", "ship", "storage_tank", "harbor", "bridge", "vehicle", "plane"}
        if aerial_keys & {x.lower() for x in labels}:
            self._log(
                "INFO",
                "tip: this model detects OBJECTS (planes/ships/tanks), not named bases. "
                "Airfields appear as airplane clusters; ports as ship clusters.",
            )

        self._update_scan_enabled()

    def choose_depth_model(self) -> Optional[str]:
        if self._thread is not None or self._wiped:
            return None
        path, _ = QtWidgets.QFileDialog.getOpenFileName(
            self, "Select ONNX depth model (Depth Anything V2 style)", "", "ONNX models (*.onnx)"
        )
        if path:
            self._set_pref(PREF_DEPTH_MODEL, path)
            self._log("INFO", f"depth model: {Path(path).name}")
            self._update_scan_enabled()
            return path
        return None

    def _update_scan_enabled(self) -> None:
        idle = self._thread is None and not self._wiped
        self.btn_scan.setEnabled(bool(self._model_path) and idle)
        if not self._model_path:
            self.btn_scan.setToolTip("Select or download an ONNX model before scanning.")
        elif not self._map_path:
            self.btn_scan.setToolTip("Choose a GeoTIFF or MBTiles map; scanning starts after it loads.")
        else:
            self.btn_scan.setToolTip("Scan the loaded local map.")
        if hasattr(self, "btn_scan_live"):
            self.btn_scan_live.setEnabled(bool(self._model_path) and idle)
        self.act_change.setEnabled(bool(self._map_path) and idle)
        self.act_heights.setEnabled(bool(self._map_path and self._last_dets) and idle)

    # ---------------------------------------------------------------- jobs --
    def _start_job(self, worker: QtCore.QObject, result_signal, on_result: Callable, label: str, cancel_text: str) -> None:
        """Run ``worker.run`` on its own thread; all feedback arrives through queued signals."""
        self._job_label = label
        self._thread = QtCore.QThread(self)
        self._worker = worker
        worker.moveToThread(self._thread)
        self._thread.started.connect(worker.run)
        worker.progress.connect(self._on_progress)
        worker.log.connect(self._log)
        result_signal.connect(on_result)
        worker.failed.connect(self._on_failed)
        worker.done.connect(self._on_done)
        worker.done.connect(self._thread.quit)
        self._thread.finished.connect(self._thread_finished)
        self.progress.setValue(0)
        self.progress.setFormat("%p%")
        self.btn_scan.setText(cancel_text)
        self.btn_scan.setObjectName("cancel")
        self.btn_scan.style().unpolish(self.btn_scan)
        self.btn_scan.style().polish(self.btn_scan)
        self.btn_scan.setEnabled(True)
        for b in (self.btn_open, self.btn_model, self.btn_get_model, self.btn_tools):
            b.setEnabled(False)
        self.act_change.setEnabled(False)
        self.act_heights.setEnabled(False)
        self.statusBar().showMessage(f"{label}...")
        self._thread.start()

    def _parse_roi(self) -> tuple[bool, Optional[object]]:
        text = self.edit_bbox.text().strip()
        if not text:
            return True, None
        try:
            return True, parse_bbox(text)
        except GISError as exc:
            self._log("ERROR", f"invalid ROI bbox: {exc}")
            return False, None

    # ---------------------------------------------------------------- scan --
    def _scan_clicked(self) -> None:
        if getattr(self, "_multi_busy", False):
            self._log("WARNING", "a multi-model scan is already running")
            return
        if self._thread is not None:
            if self._worker is not None and hasattr(self._worker, "cancel"):
                self._worker.cancel()
                self._log("WARNING", "cancelling after the current step ...")
                self.btn_scan.setEnabled(False)
            return
        if not self._model_path:
            self.statusBar().showMessage("Choose or download a model before scanning.", 5000)
            self._log("WARNING", "scan not started: no model loaded")
            return
        if not self._map_path:
            self._choose_map(scan_after_load=True)
            return
        self._start_scan_on_current()

    @Slot(int, int)
    def _on_progress(self, done: int, total: int) -> None:
        self.progress.setValue(int(100 * done / max(1, total)))

    def _to_preview_rect(self, x1: float, y1: float, x2: float, y2: float) -> QtCore.QRectF:
        assert self._src_meta is not None and self._prev_meta is not None
        px1, py1 = self._src_meta.map_pixel_to(self._prev_meta, x1, y1)
        px2, py2 = self._src_meta.map_pixel_to(self._prev_meta, x2, y2)
        return QtCore.QRectF(QtCore.QPointF(px1, py1), QtCore.QPointF(px2, py2)).normalized()

    @Slot(object)
    def _on_detections(self, dets: list) -> None:
        dets = refine_detections(list(dets))
        self._last_dets = dets
        self._det_items = []
        self.list_dets.clear()
        self._fill_results_table(dets)
        for d in dets:
            conf = getattr(d, "confidence", 0)
            label = getattr(d, "label", "?")
            lat = getattr(d, "lat", 0)
            lon = getattr(d, "lon", 0)
            self.list_dets.addItem(f"{label}  {conf:.2f}  ({lat:.4f}, {lon:.4f})")
        try:
            self.mission_bar.update_mission(
                model=Path(self._model_path).name if self._model_path else "—",
                map_name=Path(self._map_path).name if self._map_path else "—",
                profile=str(self.combo_profile.currentData() or "—"),
                detections=len(dets),
                status="complete",
                alert=(f"{len(dets)} found" if dets else "No matches"),
            )
        except Exception:
            pass
        if not dets:
            self.statusBar().showMessage(
                "Scan complete: no matches. Check model classes, image resolution, and confidence threshold.",
                10000,
            )
        for act in (
            self.act_export_geojson, self.act_export_kml, self.act_export_html,
            self.act_export_pack, self.act_heights,
        ):
            act.setEnabled(bool(dets) and not self._wiped)
        # Higher-level site hypotheses (airfield / port / tank farm) from clusters
        try:
            sites = cluster_sites(dets, radius_m=450.0, min_count=3)
            self._last_sites = sites
            if sites:
                self._log("INFO", f"site hypotheses: {len(sites)}")
                for s in sites[:12]:
                    self._log(
                        "WARNING" if s.count >= 5 else "INFO",
                        f"SITE {s.kind}: {s.label} @ {s.lat:.5f},{s.lon:.5f} conf={s.confidence:.2f}",
                    )
                    # also put in results table as synthetic rows
                    if hasattr(self, "table_dets"):
                        r = self.table_dets.rowCount()
                        self.table_dets.insertRow(r)
                        for c, val in enumerate([
                            f"SITE:{s.kind}", f"{s.confidence:.3f}", f"{s.lat:.6f}", f"{s.lon:.6f}",
                        ]):
                            self.table_dets.setItem(r, c, QtWidgets.QTableWidgetItem(val))
                alert = f"{len(sites)} site hypothesis(es)"
                try:
                    self.mission_bar.update_mission(
                        detections=len(dets), status="complete", alert=alert,
                    )
                except Exception:
                    pass
            else:
                self._last_sites = []
        except Exception as exc:
            self._log("DEBUG", f"site cluster skipped: {exc}")

        # Optional cloud second-opinion (public HF API) — never blocks offline use
        try:
            if cloud_enabled(self._vault.prefs) and hf_token(self._vault.prefs):
                self._log("INFO", "cloud second-opinion starting (HF)...")
                from gis_engine import load_map_preview
                rgb = None
                if self._map_path:
                    _meta, arr, _prev_meta = load_map_preview(self._map_path, 1280)
                    rgb = arr
                if rgb is not None and hasattr(rgb, "shape"):
                    import numpy as np
                    if not isinstance(rgb, np.ndarray):
                        rgb = np.asarray(rgb)
                    boxes = cloud_second_opinion(rgb, self._vault.prefs, conf=self._effective_conf())
                    self._log("INFO", f"cloud returned {len(boxes)} box(es)")
                    for b in boxes[:40]:
                        self._log("INFO", f"CLOUD {b.label} {b.confidence:.2f}")
                        if hasattr(self, "table_dets"):
                            r = self.table_dets.rowCount()
                            self.table_dets.insertRow(r)
                            for c, val in enumerate([f"CLOUD:{b.label}", f"{b.confidence:.3f}", "—", "—"]):
                                self.table_dets.setItem(r, c, QtWidgets.QTableWidgetItem(val))
                else:
                    self._log("WARNING", "cloud skip: no preview rgb")
        except Exception as exc:
            self._log("WARNING", f"cloud second-opinion failed: {exc}")
        if not (self._src_meta and self._prev_meta):
            return
        for d in dets:
            self._det_items.append(self.map_view.add_box(self._to_preview_rect(d.x1, d.y1, d.x2, d.y2), _det_tooltip(d)))

    @Slot(object)
    def _on_changes(self, changes: list) -> None:
        if not (self._src_meta and self._prev_meta):
            return
        for c in changes:
            tip = (f"change  score {c.score:.0f}  {c.area_m2:.0f} m2\n{c.lat:.6f}, {c.lon:.6f}\n"
                   f"UTM {c.utm_zone} {c.utm_easting:.0f}E {c.utm_northing:.0f}N\n{c.t_before}  ->  {c.t_after}")
            self.map_view.add_box(self._to_preview_rect(c.x1, c.y1, c.x2, c.y2), tip, kind="change")

    @Slot(object)
    def _on_heights(self, estimates: list) -> None:
        for e in estimates:
            if 0 <= e.index < len(self._det_items) and e.index < len(self._last_dets):
                self._det_items[e.index].setToolTip(_det_tooltip(self._last_dets[e.index]) + "\n" + e.describe())

    @Slot(str)
    def _on_failed(self, message: str) -> None:
        label = getattr(self, "_job_label", "job")
        self.statusBar().showMessage(f"{label} failed: {message}", 15000)
        self._log("ERROR", f"{label} failed - {message}")
        self.btn_log_toggle.setChecked(True)
        self.progress.setFormat("failed")

    @Slot(int, int, bool)
    def _on_done(self, scan_id: int, count: int, cancelled: bool) -> None:
        self.progress.setFormat("cancelled" if cancelled else "done")
        self.statusBar().showMessage(f"{self._job_label} #{scan_id}: {count} result(s)")

    @Slot()
    def _thread_finished(self) -> None:
        if self._worker:
            self._worker.deleteLater()
        if self._thread:
            self._thread.deleteLater()
        self._worker = None
        self._thread = None
        self.btn_scan.setText("Run Anomaly Scan")
        self.btn_scan.setObjectName("primary")
        self.btn_scan.style().unpolish(self.btn_scan)
        self.btn_scan.style().polish(self.btn_scan)
        for b in (self.btn_open, self.btn_model, self.btn_get_model, self.btn_tools):
            b.setEnabled(not self._wiped)
        self._update_scan_enabled()

    # ------------------------------------------------------- V2: change ------
    def start_change_detection(self) -> None:
        if self._thread is not None or self._wiped or not self._map_path:
            return
        path, _ = QtWidgets.QFileDialog.getOpenFileName(
            self, "Select the EARLIER map of the same region (the open map is the later one)", "",
            "Geospatial rasters (*.tif *.tiff *.mbtiles);;All files (*)",
        )
        if not path:
            return
        if Path(path).resolve() == Path(self._map_path).resolve():
            self._log("ERROR", "choose a different file than the open map")
            return
        ok, bbox = self._parse_roi()
        if not ok:
            return
        sens, ok1 = QtWidgets.QInputDialog.getDouble(
            self, "Change detection", "Sensitivity (higher = more changes):", 0.45, 0.1, 0.9, 2)
        if not ok1:
            return
        area, ok2 = QtWidgets.QInputDialog.getDouble(
            self, "Change detection", "Minimum changed area (m2):", 25.0, 1.0, 1_000_000.0, 0)
        if not ok2:
            return
        params = ChangeParams(before_path=path, after_path=self._map_path, sensitivity=sens, min_area_m2=area, bbox=bbox)
        self.map_view.clear_overlays("change")
        worker = ChangeWorker(params, self._vault)
        self._start_job(worker, worker.result, self._on_changes, "change detection", "Cancel Job")

    # ------------------------------------------------------- V2: heights ------
    def start_height_estimation(self) -> None:
        if self._thread is not None or self._wiped or not (self._map_path and self._last_dets):
            return
        model = self._pref(PREF_DEPTH_MODEL)
        if not model or not Path(model).is_file():
            model = self.choose_depth_model()
            if not model:
                return
        try:
            ratio = float(self._pref(PREF_RELIEF_RATIO, str(DEFAULT_RELIEF_RATIO)))
        except (TypeError, ValueError):
            ratio = DEFAULT_RELIEF_RATIO
        params = HeightParams(
            source_path=self._map_path, model_path=model, detections=tuple(self._last_dets), relief_ratio=ratio,
        )
        worker = DepthWorker(params, self._vault)
        self._start_job(worker, worker.result, self._on_heights, "height estimation", "Cancel Job")

    def start_shadow_height_estimation(self) -> None:
        row = self.table_dets.currentRow()
        detections = getattr(self, "_visible_table_dets", [])
        if row < 0 or row >= len(detections):
            QtWidgets.QMessageBox.information(
                self, "Shadow height", "Select a detection row first."
            )
            return
        det = detections[row]
        lat, lon = float(det.lat), float(det.lon)
        imagery_info = getattr(self, "_imagery_metadata", None) or {}
        capture_day = imagery_info.get("captured", "")
        default_capture = ""
        if capture_day:
            from datetime import date, datetime, time, timedelta, timezone

            solar_noon_utc = 12.0 - lon / 15.0
            default_time = datetime.combine(
                date.fromisoformat(capture_day), time.min, tzinfo=timezone.utc,
            ) + timedelta(hours=solar_noon_utc)
            default_capture = default_time.isoformat(timespec="minutes").replace("+00:00", "Z")

        capture_text, ok = QtWidgets.QInputDialog.getText(
            self,
            "Shadow height",
            "Image capture time in UTC (YYYY-MM-DDTHH:MMZ). The source provides date only; default time is local solar noon.",
            QtWidgets.QLineEdit.EchoMode.Normal,
            default_capture,
        )
        if not ok or not capture_text.strip():
            return
        try:
            from datetime import datetime, timezone

            capture_time = datetime.fromisoformat(capture_text.strip().replace("Z", "+00:00"))
            if capture_time.tzinfo is None:
                capture_time = capture_time.replace(tzinfo=timezone.utc)
        except ValueError:
            QtWidgets.QMessageBox.warning(
                self, "Shadow height", "Enter a valid UTC time, for example 2025-02-02T18:00Z."
            )
            return

        shadow_length, ok = QtWidgets.QInputDialog.getDouble(
            self, "Shadow length", "Ground shadow length from object base to tip (metres):",
            10.0, 0.1, 10000.0, 1,
        )
        if not ok:
            return
        try:
            height, sun_elevation = height_from_shadow(shadow_length, lat, lon, capture_time)
        except ValueError as exc:
            QtWidgets.QMessageBox.warning(self, "Shadow height", str(exc))
            return

        shown, _tip = hover_caption(det)
        source_date = f"imagery date {capture_day}; " if capture_day else ""
        message = (
            f"{shown}: approximately {height:.1f} m high\n"
            f"Sun elevation {sun_elevation:.1f}° · shadow {shadow_length:.1f} m\n"
            f"{source_date}UTC time {capture_time.astimezone(timezone.utc).isoformat(timespec='minutes')}\n"
            "Estimate assumes level ground and a correctly measured shadow tip."
        )
        self._log("INFO", "shadow height: " + message.replace("\n", " · "))
        self.statusBar().showMessage(f"{shown} height ≈ {height:.1f} m (shadow estimate)", 15000)
        QtWidgets.QMessageBox.information(self, "Approximate shadow height", message)

    @Slot(float, float)
    def _on_cursor(self, x: float, y: float) -> None:
        if self._prev_meta is None or self._prev_conv is None:
            return
        try:
            lon, lat = self._prev_conv.to_wgs84(*self._prev_meta.pixel_to_crs(x, y))
            self.lbl_coords.setText(f"lat {lat:.6f}   lon {lon:.6f}")
        except Exception:
            self.lbl_coords.setText("lat/lon: -")

    def _on_box_hover(self, text: str) -> None:
        if text:
            self.statusBar().showMessage(text.replace("\n", "  ·  "), 2500)

    def _map_provider_selected(self, index: int) -> None:
        pid = self.combo_map.itemData(index)
        if not pid:
            return
        try:
            self.live_map.set_provider_id(str(pid))
        except Exception as e:
            self._log("WARNING", f"basemap: {e}")

    @Slot(object)
    def _on_live_roi(self, roi) -> None:
        if roi is None:
            self.edit_bbox.clear()
            return
        # fill ROI field so a subsequent local scan can reuse the same geographic window
        text = f"{roi.west:.6f},{roi.south:.6f},{roi.east:.6f},{roi.north:.6f}"
        self.edit_bbox.setText(text)
        self._log("INFO", f"Explorer ROI → {text}")

    def _export(self, kind: str) -> None:
        if not self._last_dets:
            self._log("WARNING", "no detections to export")
            return
        src = self._map_path or "unknown"
        try:
            if kind == "pack":
                folder = QtWidgets.QFileDialog.getExistingDirectory(self, "Export package folder", str(Path.home()))
                if not folder:
                    return
                out = export_package(self._last_dets, folder, source=src)
            else:
                filters = {
                    "geojson": "GeoJSON (*.geojson)",
                    "kml": "KML (*.kml)",
                    "html": "HTML report (*.html)",
                }
                ext = "geojson" if kind == "geojson" else kind
                path, _ = QtWidgets.QFileDialog.getSaveFileName(
                    self, "Export detections", str(Path.home() / f"vectorzero_export.{ext}"),
                    filters.get(kind, "All (*.*)"),
                )
                if not path:
                    return
                if kind == "geojson":
                    out = export_geojson(self._last_dets, path, source=src)
                elif kind == "kml":
                    out = export_kml(self._last_dets, path, source=src)
                else:
                    out = export_html_report(self._last_dets, path, source=src)
            self._log("INFO", f"exported {len(self._last_dets)} detection(s) → {out}")
            self.statusBar().showMessage(f"exported → {out}", 5000)
        except Exception as e:
            self._log("ERROR", f"export failed: {e}")
            QtWidgets.QMessageBox.warning(self, "Export failed", str(e))

    def show_help(self) -> None:
        QtWidgets.QMessageBox.information(
            self,
            "VectorZero — Help",
            "Explorer (live map)\n"
            "  Drag — pan\n"
            "  Wheel — zoom\n"
            "  Right-drag — draw ROI\n"
            "  Scan live ROI — download ROI + AI scan\n\n"
            "Local map file\n"
            "  Ctrl+O — open GeoTIFF / MBTiles\n"
            "  Ctrl+R — run anomaly scan\n\n"
            "General\n"
            "  Ctrl+Shift+R — scan live ROI\n"
            "  Ctrl+E — export full ZIP package\n"
            "  Ctrl+C — copy the selected result rows or log text\n"
            "  Download model — fetch a detector without a terminal\n"
            "  Ctrl+Shift+K — Kill-Switch\n"
            "  F1 — this help\n\n"
            "Profiles: Eco (weak CPU) · Balanced · Performance (strong CPU)\n"
            "Session (map, model, profile, theme, ROI) is restored on next launch.",
        )

    def refresh_map_providers(self) -> None:
        self.statusBar().showMessage("probing map providers...")
        self._log("INFO", "refreshing map providers...")
        try:
            results = refresh_providers(timeout_s=2.0)
        except Exception as e:
            self._log("ERROR", f"provider refresh failed: {e}")
            return
        cur = self.combo_map.currentData()
        self.combo_map.blockSignals(True)
        self.combo_map.clear()
        self.combo_map.addItem("Auto (newest satellite)", "auto_newest")
        healthy = 0
        for prov, ok in results:
            mark = "✓" if ok else "✗"
            self.combo_map.addItem(f"{mark} {prov.name} [{prov.kind}]", prov.id)
            if ok:
                healthy += 1
        # restore selection if possible
        idx = 0
        for i in range(self.combo_map.count()):
            if self.combo_map.itemData(i) == cur:
                idx = i
                break
        self.combo_map.setCurrentIndex(idx)
        self.combo_map.blockSignals(False)
        self._map_provider_selected(self.combo_map.currentIndex())
        self._log("INFO", f"providers: {healthy}/{len(results)} healthy")
        self.statusBar().showMessage(f"map providers: {healthy}/{len(results)} healthy", 5000)

    def scan_live_roi(self) -> None:
        """Download Explorer ROI → GeoTIFF → run the same scan pipeline."""
        if self._thread is not None or self._wiped:
            return
        if not self._model_path:
            QtWidgets.QMessageBox.warning(self, "No model", "Choose or prepare an ONNX model first.")
            return
        roi = self.live_map.current_roi()
        if roi is None:
            QtWidgets.QMessageBox.information(
                self, "No ROI",
                "Right-drag on the Explorer map to draw a region, then try again.",
            )
            return
        # pick provider URL
        try:
            pid = self.combo_map.currentData() or "auto_newest"
            provider = get_provider(str(pid))
        except Exception as e:
            QtWidgets.QMessageBox.warning(self, "Map provider", str(e))
            return
        auto_imagery = str(pid) in ("auto", "auto_newest")

        provider_label = "Auto (newest catalog date)" if auto_imagery else provider.name
        self._log("INFO", f"live ROI scan via {provider_label}: "
                          f"{roi.west:.4f},{roi.south:.4f} → {roi.east:.4f},{roi.north:.4f}")
        self.progress.setFormat("downloading tiles...")
        self.progress.setValue(0)
        self.btn_scan_live.setEnabled(False)
        self.btn_scan.setEnabled(False)

        def work(progress_cb):
            def prog(done, total):
                progress_cb(done, total)
            selected_provider = provider
            if auto_imagery:
                from map_sources import pick_auto_imagery
                selected_provider = pick_auto_imagery(
                    (roi.west + roi.east) / 2.0, (roi.south + roi.north) / 2.0,
                )
            download_zoom = selected_provider.max_zoom
            download_tiles = 0
            for candidate_zoom in range(selected_provider.max_zoom, 0, -1):
                cx0, cy0 = lonlat_to_tile(roi.west, roi.north, candidate_zoom)
                cx1, cy1 = lonlat_to_tile(roi.east, roi.south, candidate_zoom)
                estimated = (int(math.floor(cx1)) - int(math.floor(cx0)) + 1) * (int(math.floor(cy1)) - int(math.floor(cy0)) + 1)
                if estimated <= MAX_ROI_TILES:
                    download_zoom = candidate_zoom
                    download_tiles = estimated
                    break
            path = build_roi_geotiff(
                selected_provider.url_template,
                roi.west, roi.south, roi.east, roi.north,
                z=download_zoom,
                max_tiles=MAX_ROI_TILES,
                progress=prog,
                tile_size=selected_provider.tile_size,
                pause_s=0,
                tile_url_builder=lambda z, x, y: tile_url(selected_provider, z, x, y),
            )
            from map_sources import imagery_source_at
            imagery_info = imagery_source_at(
                selected_provider.id,
                (roi.west + roi.east) / 2.0, (roi.south + roi.north) / 2.0,
            )
            return str(path), imagery_info, selected_provider.id, download_zoom, download_tiles

        class _MosaicJob(QtCore.QObject):
            finished_ok = Signal(object)
            finished_err = Signal(str)
            progress_update = Signal(int, int)

            def __init__(self, fn):
                super().__init__()
                self._fn = fn

            @Slot()
            def run(self):
                try:
                    self.finished_ok.emit(self._fn(self.progress_update.emit))
                except Exception as e:
                    self.finished_err.emit(str(e))

        class _MosaicUiBridge(QtCore.QObject):
            def __init__(self, on_ok, on_err, on_progress):
                super().__init__()
                self._on_ok = on_ok
                self._on_err = on_err
                self._on_progress = on_progress

            @Slot(object)
            def completed(self, result: object) -> None:
                self._on_ok(result)

            @Slot(str)
            def failed(self, message: str) -> None:
                self._on_err(message)

            @Slot(int, int)
            def progress(self, done: int, total: int) -> None:
                self._on_progress(done, total)

        job = _MosaicJob(work)
        thread = QtCore.QThread(self)
        job.moveToThread(thread)
        thread.started.connect(job.run)

        def ok(result):
            path, imagery_info, selected_provider_id, download_zoom, download_tiles = result
            selected_provider = get_provider(selected_provider_id)
            self._debug_phase("mosaic download complete")
            self._debug_phase("mosaic callback complete")
            thread.quit()
            self.btn_scan_live.setEnabled(True)
            self._log("INFO", f"mosaic provider selected: {selected_provider.name}")
            self._log("INFO", f"mosaic detail: zoom {download_zoom}, {download_tiles} tiles")
            self._log("INFO", f"mosaic ready: {path}")
            self._imagery_metadata = imagery_info
            if imagery_info:
                resolution = imagery_info.get("resolution_m")
                resolution_text = f", {resolution:.2f} m/pixel" if resolution else ""
                summary = (
                    f"Imagery: {imagery_info['source']} · captured {imagery_info['captured']} "
                    f"({imagery_info['days_old']} days ago){resolution_text}"
                )
                self._log("INFO", summary)
                self.statusBar().showMessage(summary, 20000)
            else:
                self._log("INFO", "imagery capture date unavailable for this provider/location")
            self._map_path = path
            self.edit_bbox.clear()  # full mosaic is the ROI
            # Defer the scan until preview loading has finished and the UI
            # has left the map paint cycle.
            self._scan_after_map_load = True
            try:
                self.tabs.setCurrentWidget(self.map_view)
            except Exception:
                pass
            self._debug_phase("mosaic preview load start")
            try:
                self._load_map_path(path)
            except Exception as e:
                self._scan_after_map_load = False
                self._log("WARNING", f"preview: {e}")
            thread.wait(3000)

        def err(msg: str):
            thread.quit()
            self.btn_scan_live.setEnabled(True)
            self._update_scan_enabled()
            self.progress.setFormat("idle")
            self._log("ERROR", f"live ROI failed: {msg}")
            QtWidgets.QMessageBox.warning(self, "Live ROI scan failed", msg)
            thread.wait(3000)

        def on_mosaic_progress(done: int, total: int):
            self.progress.setRange(0, max(1, total))
            self.progress.setValue(done)
            self.progress.setFormat(f"downloading tiles... {done}/{total}")

        bridge = _MosaicUiBridge(ok, err, on_mosaic_progress)
        job.progress_update.connect(bridge.progress)
        job.finished_ok.connect(bridge.completed)
        job.finished_err.connect(bridge.failed)
        self._mosaic_thread = thread
        self._mosaic_job = job
        self._mosaic_bridge = bridge
        self._debug_phase("mosaic download start")
        thread.start()

    def _store_detections(self, params: ScanParams, dets: list, cancelled: bool = False) -> None:
        try:
            sid = self._vault.scans.create(
                params.source_path, params.model_path,
                ",".join(sorted(params.targets)) if params.targets else "*",
                {"conf": params.conf, "profile": params.profile, "multi": True},
            )
            rows = [d.as_row() for d in dets if hasattr(d, "as_row")]
            self._vault.detections.add_many(sid, rows)
            self._vault.scans.finish(sid, "cancelled" if cancelled else "completed", 0, len(rows))
        except Exception as exc:
            self._log("WARNING", f"could not store scan: {exc}")

    def _start_scan_on_current(self) -> None:
        if not (self._map_path and self._model_path) or self._wiped:
            self._update_scan_enabled()
            return
        ok, bbox = self._parse_roi()
        if not ok:
            return
        use_multi = bool(getattr(self, "chk_multi", None) and self.chk_multi.isChecked())
        target_data = self.combo_target.currentData()
        profile = self.combo_profile.currentData() or "balanced"
        params = ScanParams(
            source_path=self._map_path, model_path=self._model_path,
            targets=targets_from_data(target_data, self._model_labels),
            conf=self._effective_conf(), bbox=bbox,
            profile=str(profile),
        )
        self.map_view.clear_overlays("detect")
        self._last_dets, self._det_items = [], []
        try:
            self.mission_bar.update_mission(status="scanning...")
        except Exception:
            pass
        if use_multi:
            from performance import get_profile

            prof = get_profile(str(profile))
            params = ScanParams(
                source_path=params.source_path, model_path=params.model_path,
                targets=params.targets, conf=params.conf, iou=params.iou,
                tile_size=params.tile_size, overlap=params.overlap, bbox=params.bbox,
                profile=str(profile),
                inter_tile_delay_ms=prof.inter_tile_delay_ms,
            )
            if getattr(self, "_ensemble_paths", None):
                paths = [p for p in self._ensemble_paths if Path(p).is_file()]
            else:
                paths = [s.path for s in discover_models()]
            if not paths:
                paths = [self._model_path] if self._model_path else []
            self._log("INFO", f"multi-model vote: {len(paths)} model(s) profile={prof.name}")
            self._job_label = "multi-scan"
            self._multi_busy = True
            self.progress.setFormat("multi-scan...")
            self.btn_scan.setEnabled(False)
            self.btn_scan_live.setEnabled(False)

            def _work(p=params, model_paths=list(paths)):
                with span("multi_scan", models=len(model_paths)):
                    return run_multi_scan(p, model_paths)

            def _ok(res):
                self._multi_busy = False
                self._store_detections(params, res.detections, cancelled=res.cancelled)
                self._on_detections(res.detections)
                self.progress.setFormat("done" if not res.cancelled else "cancelled")
                self._update_scan_enabled()
                self._update_mission_idle()

            def _err(message: str):
                self._multi_busy = False
                self._on_failed(message)
                self._update_scan_enabled()

            self._submit(_work, (), _ok, _err)
            return
        worker = ScanWorker(params, self._vault)
        self._start_job(worker, worker.detections, self._on_detections, "scan", "Cancel Scan")

    def _load_map_path(self, path: str) -> None:
        """Load a raster path into the local map view (used after live mosaic)."""
        self._log("INFO", f"loading mosaic {path} ...")
        self.statusBar().showMessage("loading mosaic...")
        self._submit(
            load_map_preview, (path, PREVIEW_MAX_DIM),
            lambda r, p=path: self._map_loaded(p, r),
            self._map_failed,
        )

    def _restore_session(self) -> None:
        try:
            root = getattr(self._vault, "root", None)
            st = load_session(Path(root) if root else None)
        except Exception:
            return
        try:
            if st.get("profile"):
                keys = [self.combo_profile.itemData(i) for i in range(self.combo_profile.count())]
                if st["profile"] in keys:
                    self.combo_profile.setCurrentIndex(keys.index(st["profile"]))
            if st.get("map_provider"):
                for i in range(self.combo_map.count()):
                    if self.combo_map.itemData(i) == st["map_provider"]:
                        self.combo_map.setCurrentIndex(i)
                        break
            if st.get("roi"):
                self.edit_bbox.setText(str(st["roi"]))
            if st.get("conf") is not None:
                c = float(st["conf"])
                self.spin_conf.setValue(c)
                matched = False
                for i in range(self.combo_sens.count()):
                    d = self.combo_sens.itemData(i)
                    if d is not None and float(d) >= 0 and abs(float(d) - c) < 0.005:
                        self.combo_sens.setCurrentIndex(i)
                        matched = True
                        break
                if not matched:
                    # Custom
                    for i in range(self.combo_sens.count()):
                        if float(self.combo_sens.itemData(i) or 0) < 0:
                            self.combo_sens.setCurrentIndex(i)
                            break
                self._sens_changed()
            if st.get("model_path") and Path(st["model_path"]).is_file():
                self._load_model(st["model_path"])
            if st.get("map_path") and Path(st["map_path"]).is_file():
                self._map_path = st["map_path"]
                self._log("INFO", f"session restored map: {st['map_path']}")
            self._pending_window = st.get("window")
            self._log("INFO", "session restored")
        except Exception as e:
            self._log("WARNING", f"session restore: {e}")

    def showEvent(self, event: QtGui.QShowEvent) -> None:
        super().showEvent(event)
        if getattr(self, "_window_placed", False):
            return
        self._window_placed = True
        self._place_window(getattr(self, "_pending_window", None))

    def _place_window(self, saved) -> None:
        """Keep the window on a visible screen. A saved rect from another monitor
        used to open the app off-screen."""
        screen = self.screen() or QtWidgets.QApplication.primaryScreen()
        if screen is None:
            return
        avail = screen.availableGeometry()
        if not saved or not isinstance(saved, (list, tuple)) or len(saved) != 4:
            self.resize(min(1280, avail.width()), min(820, avail.height()))
            return
        try:
            x, y, w, h = (int(v) for v in saved)
        except (TypeError, ValueError):
            return
        w = max(self.minimumWidth(), min(w, avail.width()))
        h = max(self.minimumHeight(), min(h, avail.height()))
        target = QtCore.QPoint(x + w // 2, y + 40)
        host = QtWidgets.QApplication.screenAt(target)
        if host is None:
            x = avail.left() + max(0, (avail.width() - w) // 2)
            y = avail.top() + max(0, (avail.height() - h) // 2)
        else:
            area = host.availableGeometry()
            x = min(max(x, area.left()), area.right() - w + 1)
            y = min(max(y, area.top()), area.bottom() - h + 1)
        self.setGeometry(x, y, w, h)

    def _save_session(self) -> None:
        try:
            root = getattr(self._vault, "root", None)
            geo = self.geometry()
            save_session({
                "map_path": self._map_path,
                "model_path": self._model_path,
                "profile": self.combo_profile.currentData(),
                "theme": self.theme.mode,
                "map_provider": self.combo_map.currentData(),
                "roi": self.edit_bbox.text().strip(),
                "conf": self._effective_conf(),
                "target": self.combo_target.currentText(),
                "window": [geo.x(), geo.y(), geo.width(), geo.height()],
            }, Path(root) if root else None)
        except Exception as e:
            log.warning("session save: %s", e)

    def closeEvent(self, event: QtGui.QCloseEvent) -> None:
        try:
            self.live_map.shutdown()
        except Exception:
            pass
        try:
            self._save_session()
        except Exception:
            pass
        self._stop_scan_blocking()
        try:
            if getattr(self, "_mosaic_thread", None) is not None:
                self._mosaic_thread.quit()
                self._mosaic_thread.wait(3000)
        except Exception:
            pass
        try:
            QtCore.QThreadPool.globalInstance().waitForDone(3000)
        except Exception:
            pass
        if not self._wiped:
            try:
                self._vault.close()
            except Exception:
                pass
        try:
            logging.getLogger("v0gis").removeHandler(self._log_handler)
        except Exception:
            pass
        super().closeEvent(event)



    def _fill_results_table(self, dets: list) -> None:
        selected = self.combo_class_filter.currentData()
        signals_blocked = self.combo_class_filter.blockSignals(True)
        self.combo_class_filter.clear()
        self.combo_class_filter.addItem("All classes", "")
        for label in sorted({hover_caption(d)[0] for d in dets}, key=str.casefold):
            self.combo_class_filter.addItem(label, label.casefold())
        index = self.combo_class_filter.findData(selected)
        self.combo_class_filter.setCurrentIndex(index if index >= 0 else 0)
        self.combo_class_filter.blockSignals(signals_blocked)
        self._filter_detections()

    def _filter_detections(self, text: str = "") -> None:
        text = (text or self.edit_filter.text()).strip().casefold()
        class_key = str(self.combo_class_filter.currentData() or "").casefold()
        min_conf = float(self.spin_min_conf.value())
        visible = []
        for det in self._last_dets:
            shown, _tip = hover_caption(det)
            raw = str(getattr(det, "label", "?"))
            conf = float(getattr(det, "confidence", 0) or 0)
            lat = float(getattr(det, "lat", 0) or 0)
            lon = float(getattr(det, "lon", 0) or 0)
            if class_key and shown.casefold() != class_key:
                continue
            if conf < min_conf:
                continue
            searchable = f"{shown} {raw} {conf:.3f} {lat:.6f} {lon:.6f}".casefold()
            if text and text not in searchable:
                continue
            visible.append(det)

        self.table_dets.setRowCount(0)
        self._visible_table_dets = visible[:MAX_RESULT_ROWS]
        self.act_shadow_height.setEnabled(bool(self._visible_table_dets))
        self.list_dets.clear()
        for det in self._visible_table_dets:
            shown, tip = hover_caption(det)
            conf = float(getattr(det, "confidence", 0) or 0)
            lat = float(getattr(det, "lat", 0) or 0)
            lon = float(getattr(det, "lon", 0) or 0)
            r = self.table_dets.rowCount()
            self.table_dets.insertRow(r)
            for c, val in enumerate((shown, f"{conf:.3f}", f"{lat:.6f}", f"{lon:.6f}")):
                item = QtWidgets.QTableWidgetItem(val)
                item.setToolTip(tip)
                self.table_dets.setItem(r, c, item)
            self.list_dets.addItem(f"{shown}  {conf:.2f}  ({lat:.4f}, {lon:.4f})")

        count = len(visible)
        details = [f"{count:,} matching"]
        if count > MAX_RESULT_ROWS:
            details.append(f"table capped at {MAX_RESULT_ROWS:,}")
        if count > MAX_MAP_DETECTIONS:
            details.append(f"map capped at {MAX_MAP_DETECTIONS:,}")
        self.lbl_result_count.setText(" · ".join(details))
        if hasattr(self, "live_map"):
            mapped = visible[:MAX_MAP_DETECTIONS]
            if not self.chk_layer_det.isChecked():
                mapped = []
            self.live_map.show_detections(mapped)

    def _update_mission_idle(self) -> None:
        try:
            self.mission_bar.update_mission(
                model=Path(self._model_path).name if self._model_path else "—",
                map_name=Path(self._map_path).name if self._map_path else "—",
                profile=str(self.combo_profile.currentData() or "—"),
                detections=len(self._last_dets or []),
                status="ready" if (self._map_path and self._model_path) else "idle",
            )
        except Exception:
            pass


    def _history_open_scan(self, scan_id: int) -> None:
        try:
            rows = self._vault.detections.for_scan(scan_id)
        except Exception as e:
            self._log("ERROR", f"history load: {e}")
            return
        self._log("INFO", f"history scan #{scan_id}: {len(rows)} detection(s)")
        # show as table only (no pixel overlays without map meta)
        class _D:
            def __init__(self, r):
                self.label = r.get("label", "?")
                self.confidence = float(r.get("confidence") or 0)
                self.lat = float(r.get("lat") or 0)
                self.lon = float(r.get("lon") or 0)
                self.x1 = self.y1 = self.x2 = self.y2 = 0
        dets = [_D(r) for r in rows]
        self._last_dets = dets
        self._fill_results_table(dets)
        # Higher-level site hypotheses (airfield / port / tank farm) from clusters
        try:
            sites = cluster_sites(dets, radius_m=450.0, min_count=3)
            self._last_sites = sites
            if sites:
                self._log("INFO", f"site hypotheses: {len(sites)}")
                for s in sites[:12]:
                    self._log(
                        "WARNING" if s.count >= 5 else "INFO",
                        f"SITE {s.kind}: {s.label} @ {s.lat:.5f},{s.lon:.5f} conf={s.confidence:.2f}",
                    )
                    # also put in results table as synthetic rows
                    if hasattr(self, "table_dets"):
                        r = self.table_dets.rowCount()
                        self.table_dets.insertRow(r)
                        for c, val in enumerate([
                            f"SITE:{s.kind}", f"{s.confidence:.3f}", f"{s.lat:.6f}", f"{s.lon:.6f}",
                        ]):
                            self.table_dets.setItem(r, c, QtWidgets.QTableWidgetItem(val))
                alert = f"{len(sites)} site hypothesis(es)"
                try:
                    self.mission_bar.update_mission(
                        detections=len(dets), status="complete", alert=alert,
                    )
                except Exception:
                    pass
            else:
                self._last_sites = []
        except Exception as exc:
            self._log("DEBUG", f"site cluster skipped: {exc}")

        # Optional cloud second-opinion (public HF API) — never blocks offline use
        try:
            if cloud_enabled(self._vault.prefs) and hf_token(self._vault.prefs):
                self._log("INFO", "cloud second-opinion starting (HF)...")
                from gis_engine import load_map_preview
                rgb = None
                if self._map_path:
                    _meta, arr, _prev_meta = load_map_preview(self._map_path, 1280)
                    rgb = arr
                if rgb is not None and hasattr(rgb, "shape"):
                    import numpy as np
                    if not isinstance(rgb, np.ndarray):
                        rgb = np.asarray(rgb)
                    boxes = cloud_second_opinion(rgb, self._vault.prefs, conf=self._effective_conf())
                    self._log("INFO", f"cloud returned {len(boxes)} box(es)")
                    for b in boxes[:40]:
                        self._log("INFO", f"CLOUD {b.label} {b.confidence:.2f}")
                        if hasattr(self, "table_dets"):
                            r = self.table_dets.rowCount()
                            self.table_dets.insertRow(r)
                            for c, val in enumerate([f"CLOUD:{b.label}", f"{b.confidence:.3f}", "—", "—"]):
                                self.table_dets.setItem(r, c, QtWidgets.QTableWidgetItem(val))
                else:
                    self._log("WARNING", "cloud skip: no preview rgb")
        except Exception as exc:
            self._log("WARNING", f"cloud second-opinion failed: {exc}")
        self.mission_bar.update_mission(detections=len(dets), status=f"history #{scan_id}")

    def _toggle_overlay_kind(self, kind: str, visible: bool) -> None:
        # MapView overlays stored as (item, kind)
        for item, k in getattr(self.map_view, "_overlays", []):
            if k == kind:
                item.setVisible(visible)
        if kind == "detect":
            if visible:
                self._filter_detections()
            else:
                self.live_map.clear_detections()

    def _result_row_clicked(self, row: int, col: int) -> None:
        dets = getattr(self, "_visible_table_dets", self._last_dets)
        if row < 0 or row >= len(dets):
            return
        d = dets[row]
        lat = getattr(d, "lat", None)
        lon = getattr(d, "lon", None)
        if lat is not None and lon is not None:
            self.statusBar().showMessage(f"target {getattr(d, 'label', '')} @ {lat:.5f}, {lon:.5f}", 4000)
            self.lbl_coords.setText(f"lat {lat:.6f}   lon {lon:.6f}")

    def _settings_theme(self, mode: str) -> None:
        if mode in MODES:
            self.theme.set_mode(mode)

    def _settings_chrome(self, chrome_id: str) -> None:
        from qt_compat import QtWidgets
        app = QtWidgets.QApplication.instance()
        if app is None:
            return
        def qss():
            return self.theme.stylesheet()
        opt = apply_chrome(app, chrome_id, qss)
        self.theme._use_qss = opt.use_app_qss
        self.theme.apply_to_app()
        self._apply_theme(self.theme.effective)
        self._set_pref("ui.chrome", chrome_id)
        self._log("INFO", f"UI chrome → {opt.label}")
        self.statusBar().showMessage(f"UI chrome: {opt.label}", 3000)

    def _settings_visuals(self, radius: int, glass: float) -> None:
        self.theme.set_visuals(radius=radius, glass=glass)

    def _settings_opengl(self, enabled: bool) -> None:
        self._set_pref("ui.opengl", "1" if enabled else "0")
        os.environ["VECTORZERO_OPENGL"] = "1" if enabled else "0"
        self._log("INFO", "OpenGL map: %s (applies to new map views / restart for full effect)" %
                  ("on" if enabled else "off"))

    def _settings_profile(self, profile: str) -> None:
        for i in range(self.combo_profile.count()):
            if self.combo_profile.itemData(i) == profile:
                self.combo_profile.setCurrentIndex(i)
                break
        self._log("INFO", f"scan profile → {profile}")

    # ---------------------------------------------------------- kill-switch --

    def _stop_scan_blocking(self) -> None:
        if self._worker is not None and hasattr(self._worker, "cancel"):
            self._worker.cancel()
        if self._thread:
            self._thread.quit()
            self._thread.wait(15000)

    def kill_switch(self) -> None:
        if self._wiped:
            return
        text, ok = QtWidgets.QInputDialog.getText(
            self, "KILL-SWITCH",
            "This irreversibly destroys the local database, scan logs and caches,\n"
            "then closes the application.\n\nType WIPE to confirm:",
        )
        if not ok or text.strip() != "WIPE":
            self._log("INFO", "kill-switch aborted")
            return
        self._wiped = True
        for b in (self.btn_scan, self.btn_open, self.btn_model, self.btn_get_model, self.btn_tools, self.btn_kill):
            b.setEnabled(False)
        self._stop_scan_blocking()
        self.map_view.show_placeholder()
        self._src_meta = self._prev_meta = self._prev_conv = None
        self._last_dets, self._det_items = [], []
        self._log_entries.clear()
        self.console.clear()
        report = self._vault.wipe()
        logging.getLogger("v0gis").removeHandler(self._log_handler)
        box = QtWidgets.QMessageBox.warning if not report.clean else QtWidgets.QMessageBox.information
        box(self, "Kill-Switch", "Vault wiped.\n" + report.summary() + ("\n\n" + "\n".join(report.errors[:5]) if report.errors else ""))
        QtWidgets.QApplication.quit()

    # ---------------------------------------------------------------- close --
    # closeEvent is defined once above (saves session, stops scan, closes vault).
