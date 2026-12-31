"""Live XYZ tile map — optimised for weak laptops (HP ProBook class).

Changes vs first version:
  - debounced tile requests (no storm while panning)
  - in-flight de-duplication
    - bounded download queue, short timeouts
  - no blocking provider probe on startup
  - lighter placeholders; drop off-screen tile items when zoom changes
"""
from __future__ import annotations

from secure_vault import default_root

import logging
import math
import threading
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from typing import Optional

from qt_compat import QtCore, QtGui, QtWidgets, Signal, Slot
from map_sources import MapProvider, PROVIDERS, get_provider, tile_url

log = logging.getLogger("v0gis.tilemap")
_MAX_LAT = 85.05112878
_MIN_ROI_SIZE = 1.0


def lonlat_to_pixel(lon: float, lat: float, z: int, tile_size: int = 256) -> tuple[float, float]:
    lat = max(min(lat, _MAX_LAT), -_MAX_LAT)
    n = tile_size * (1 << z)
    x = (lon + 180.0) / 360.0 * n
    r = math.radians(lat)
    y = (1.0 - math.log(math.tan(r) + 1.0 / math.cos(r)) / math.pi) / 2.0 * n
    return x, y


def pixel_to_lonlat(x: float, y: float, z: int, tile_size: int = 256) -> tuple[float, float]:
    n = tile_size * (1 << z)
    lon = x / n * 360.0 - 180.0
    lat_rad = math.atan(math.sinh(math.pi * (1 - 2 * y / n)))
    return lon, math.degrees(lat_rad)


@dataclass
class LonLatROI:
    west: float
    south: float
    east: float
    north: float


class TileLoader(QtCore.QObject):
    tile_ready = Signal(int, int, int, QtGui.QImage)
    _MAX_PENDING = 32

    def __init__(self, parent=None):
        super().__init__(parent)
        self._pool = ThreadPoolExecutor(max_workers=2)
        self._provider: Optional[MapProvider] = None
        self._cache_dir = default_root() / "tile_cache"
        self._cache_dir.mkdir(parents=True, exist_ok=True)
        self._inflight: set[tuple[str, int, int, int]] = set()
        self._futures: dict[tuple[str, int, int, int], Future] = {}
        self._lock = threading.Lock()

    def set_provider(self, provider: MapProvider) -> None:
        self._provider = provider

    def shutdown(self) -> None:
        try:
            self._pool.shutdown(wait=False, cancel_futures=True)
        except Exception:
            pass

    def request(self, z: int, x: int, y: int) -> None:
        if not self._provider:
            return
        key = (self._provider.id, z, x, y)
        with self._lock:
            if key in self._futures or len(self._futures) >= self._MAX_PENDING:
                return
            self._inflight.add(key)
            try:
                future = self._pool.submit(self._fetch, self._provider, z, x, y, key)
            except RuntimeError:
                self._inflight.discard(key)
                return
            self._futures[key] = future
        future.add_done_callback(lambda _future, request_key=key: self._forget(request_key))

    def retain(self, needed: set[tuple[int, int, int]]) -> None:
        provider_id = self._provider.id if self._provider else ""
        keep = {(provider_id, z, x, y) for z, x, y in needed}
        with self._lock:
            stale = [(key, future) for key, future in self._futures.items() if key not in keep]
        for key, future in stale:
            if future.cancel():
                self._forget(key)

    def _forget(self, key: tuple[str, int, int, int]) -> None:
        with self._lock:
            self._futures.pop(key, None)
            self._inflight.discard(key)

    def _fetch(self, provider: MapProvider, z: int, x: int, y: int, key: tuple) -> None:
        import urllib.request

        cache = self._cache_dir / provider.id / f"{z}_{x}_{y}.img"
        cache.parent.mkdir(parents=True, exist_ok=True)
        try:
            if cache.is_file() and cache.stat().st_size > 200:
                data = cache.read_bytes()
            else:
                url = tile_url(provider, z, x, y)
                req = urllib.request.Request(url, headers={"User-Agent": "VectorZero/1.3"})
                with urllib.request.urlopen(req, timeout=8) as resp:
                    data = resp.read()
                if len(data) > 200:
                    cache.write_bytes(data)
            img = QtGui.QImage.fromData(data)
            if not img.isNull():
                self.tile_ready.emit(z, x, y, img)
        except Exception as e:
            log.debug("tile %s/%s/%s: %s", z, x, y, e)
        finally:
            with self._lock:
                self._inflight.discard(key)


class LiveMapView(QtWidgets.QGraphicsView):
    roi_changed = Signal(object)
    status = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setRenderHint(QtGui.QPainter.RenderHint.SmoothPixmapTransform, False)
        self.setDragMode(QtWidgets.QGraphicsView.DragMode.ScrollHandDrag)
        self.setTransformationAnchor(QtWidgets.QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.setResizeAnchor(QtWidgets.QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setViewportUpdateMode(QtWidgets.QGraphicsView.ViewportUpdateMode.MinimalViewportUpdate)
        self.setBackgroundBrush(QtGui.QBrush(QtGui.QColor("#010409")))
        self.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)

        self._scene = QtWidgets.QGraphicsScene(self)
        self.setScene(self._scene)
        self._provider = get_provider("esri_world_imagery")
        self._z = 3
        self._tile_size = 256
        self._tiles: dict[tuple[int, int, int], QtWidgets.QGraphicsPixmapItem] = {}
        self._loader = TileLoader()
        self._loader.tile_ready.connect(self._on_tile)
        self._loader.set_provider(self._provider)

        self._roi_item: Optional[QtWidgets.QGraphicsRectItem] = None
        self._roi_start: Optional[QtCore.QPointF] = None
        self._drawing_roi = False
        self._suspend_tile_updates = False
        self._closed = False
        self._det_items: list[QtWidgets.QGraphicsItem] = []

        self._debounce = QtCore.QTimer(self)
        self._debounce.setSingleShot(True)
        self._debounce.setInterval(80)
        self._debounce.timeout.connect(self._request_visible)
        self._pending_tiles: dict[tuple[int, int, int], QtGui.QImage] = {}
        self._tile_paint_timer = QtCore.QTimer(self)
        self._tile_paint_timer.setSingleShot(True)
        self._tile_paint_timer.setInterval(50)
        self._tile_paint_timer.timeout.connect(self._apply_pending_tiles)

        self._reset_scene_rect()
        self.centerOn(*lonlat_to_pixel(50.0, 32.0, self._z, self._tile_size))
        QtCore.QTimer.singleShot(1000, self._request_visible)

    def set_provider_id(self, provider_id: str) -> None:
        self._pending_tiles.clear()
        try:
            self._provider = get_provider(provider_id, probe=False)
        except Exception:
            self._provider = PROVIDERS[0]
        self._loader.set_provider(self._provider)
        self._clear_tiles()
        self._reset_scene_rect()
        self._debounce.start()
        self.status.emit(f"basemap: {self._provider.name}")

    def go_to(self, lon: float, lat: float, zoom: Optional[int] = None) -> None:
        """Center the explorer on WGS84 lon/lat, optionally at a zoom level."""
        self._pending_tiles.clear()
        if zoom is not None:
            self._z = max(1, min(19, int(zoom)))
            self._clear_tiles()
            self._reset_scene_rect()
        self.centerOn(*lonlat_to_pixel(float(lon), float(lat), self._z, self._tile_size))
        self._debounce.start()
        self.status.emit(f"go to {lat:.6f}, {lon:.6f}  z={self._z}")


    def current_roi(self) -> Optional[LonLatROI]:
        if not self._roi_item:
            return None
        r = self._roi_item.rect()
        if r.width() < _MIN_ROI_SIZE or r.height() < _MIN_ROI_SIZE:
            return None
        lon1, lat1 = pixel_to_lonlat(r.left(), r.top(), self._z, self._tile_size)
        lon2, lat2 = pixel_to_lonlat(r.right(), r.bottom(), self._z, self._tile_size)
        return LonLatROI(west=min(lon1, lon2), south=min(lat1, lat2),
                         east=max(lon1, lon2), north=max(lat1, lat2))

    def _apply_pending_tiles(self) -> None:
        if getattr(self, "_closed", False) or getattr(self, "_drawing_roi", False):
            return
        pending = list(self._pending_tiles.items())
        self._pending_tiles.clear()
        for (z, x, y), img in pending:
            if z != self._z:
                continue
            item = self._tiles.get((z, x, y))
            if item is not None:
                item.setPixmap(QtGui.QPixmap.fromImage(img))

    def shutdown(self) -> None:
        self._closed = True
        self._drawing_roi = False
        self._suspend_tile_updates = True
        try:
            self._debounce.stop()
            self._tile_paint_timer.stop()
        except Exception:
            pass
        try:
            self._loader.shutdown()
        except Exception:
            pass

    def clear_roi(self) -> None:
        self._drawing_roi = False
        self._suspend_tile_updates = False
        if self._roi_item:
            self._scene.removeItem(self._roi_item)
            self._roi_item = None
        self.roi_changed.emit(None)

    def show_detections(self, dets: list) -> None:
        self.clear_detections()
        pen = QtGui.QPen(QtGui.QColor("#ff4d4f"))
        pen.setWidth(2)
        pen.setCosmetic(True)
        fill = QtGui.QColor(255, 77, 79, 40)
        for d in dets:
            lon = getattr(d, "lon", None) or (d.get("lon") if isinstance(d, dict) else None)
            lat = getattr(d, "lat", None) or (d.get("lat") if isinstance(d, dict) else None)
            if lon is None or lat is None:
                continue
            try:
                from interpret import hover_caption
                _name, tip = hover_caption(d)
            except Exception:
                tip = str(getattr(d, "label", ""))
            lat_nw = float(getattr(d, "lat_nw", 0) or 0)
            lon_nw = float(getattr(d, "lon_nw", 0) or 0)
            lat_se = float(getattr(d, "lat_se", 0) or 0)
            lon_se = float(getattr(d, "lon_se", 0) or 0)
            if lat_nw and lon_nw and lat_se and lon_se and abs(lat_nw - lat_se) > 1e-8:
                x1, y1 = lonlat_to_pixel(lon_nw, lat_nw, self._z, self._tile_size)
                x2, y2 = lonlat_to_pixel(lon_se, lat_se, self._z, self._tile_size)
                rect = QtCore.QRectF(QtCore.QPointF(x1, y1), QtCore.QPointF(x2, y2)).normalized()
                # clamp tiny boxes so they stay visible
                if rect.width() < 6:
                    rect.setWidth(6)
                if rect.height() < 6:
                    rect.setHeight(6)
                item = self._scene.addRect(rect, pen, QtGui.QBrush(fill))
            else:
                x, y = lonlat_to_pixel(float(lon), float(lat), self._z, self._tile_size)
                # approximate 25 m box when footprint missing
                half = max(6.0, (1 << max(0, 15 - self._z)) * 0.4)
                item = self._scene.addRect(x - half, y - half, half * 2, half * 2, pen, QtGui.QBrush(fill))
            item.setZValue(20)
            item.setAcceptHoverEvents(True)
            item.setToolTip(tip)
            item.setData(0, tip)
            self._det_items.append(item)

    def clear_detections(self) -> None:
        for it in self._det_items:
            self._scene.removeItem(it)
        self._det_items.clear()

    def _reset_scene_rect(self) -> None:
        n = self._tile_size * (1 << self._z)
        self._scene.setSceneRect(0, 0, n, n)

    def _clear_tiles(self) -> None:
        for item in self._tiles.values():
            self._scene.removeItem(item)
        self._tiles.clear()

    def _request_visible(self) -> None:
        if not self._provider:
            return
        if getattr(self, "_closed", False):
            return
        vr = self.mapToScene(self.viewport().rect()).boundingRect()
        ts = self._tile_size
        z = self._z
        max_t = 1 << z
        # small margin only
        x0 = max(0, int(vr.left() // ts) - 1)
        y0 = max(0, int(vr.top() // ts) - 1)
        x1 = min(max_t - 1, int(vr.right() // ts) + 1)
        y1 = min(max_t - 1, int(vr.bottom() // ts) + 1)
        # hard cap tiles per refresh (weak CPU / slow net)
        cols = x1 - x0 + 1
        rows = y1 - y0 + 1
        if cols * rows > 24:
            # shrink to center
            cx = (x0 + x1) // 2
            cy = (y0 + y1) // 2
            x0, x1 = max(0, cx - 3), min(max_t - 1, cx + 3)
            y0, y1 = max(0, cy - 2), min(max_t - 1, cy + 2)

        needed = {
            (z, x, y)
            for x in range(x0, x1 + 1)
            for y in range(y0, y1 + 1)
        }
        for key, item in list(self._tiles.items()):
            if key not in needed:
                self._scene.removeItem(item)
                del self._tiles[key]
        self._pending_tiles = {
            key: img for key, img in self._pending_tiles.items() if key in needed
        }
        self._loader.retain(needed)

        for x in range(x0, x1 + 1):
            for y in range(y0, y1 + 1):
                key = (z, x, y)
                if key not in self._tiles:
                    pix = QtGui.QPixmap(ts, ts)
                    pix.fill(QtGui.QColor("#161b22"))
                    item = self._scene.addPixmap(pix)
                    item.setPos(x * ts, y * ts)
                    item.setZValue(0)
                    self._tiles[key] = item
                    self._loader.request(z, x, y)

    @Slot(int, int, int, QtGui.QImage)
    def _on_tile(self, z: int, x: int, y: int, img: QtGui.QImage) -> None:
        if getattr(self, "_closed", False) or getattr(self, "_drawing_roi", False) or getattr(self, "_suspend_tile_updates", False):
            return
        if z != self._z:
            return
        if (z, x, y) not in self._tiles:
            return
        self._pending_tiles[(z, x, y)] = img
        if not self._tile_paint_timer.isActive():
            self._tile_paint_timer.start()

    def wheelEvent(self, event: QtGui.QWheelEvent) -> None:
        delta = event.angleDelta().y()
        old_z = self._z
        if delta > 0 and self._z < min(self._provider.max_zoom, 20):
            self._z += 1
        elif delta < 0 and self._z > 2:
            self._z -= 1
        else:
            return
        center = self.mapToScene(self.viewport().rect().center())
        lon, lat = pixel_to_lonlat(center.x(), center.y(), old_z, self._tile_size)
        self._clear_tiles()
        self._reset_scene_rect()
        self.centerOn(*lonlat_to_pixel(lon, lat, self._z, self._tile_size))
        self._debounce.start()
        self.status.emit(f"zoom z={self._z} · {self._provider.name}")

    def _resume_tile_updates(self) -> None:
        if getattr(self, "_closed", False):
            return
        self._suspend_tile_updates = False
        self.viewport().update()
        self._debounce.start()

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:
        if event.button() == QtCore.Qt.MouseButton.RightButton:
            self._drawing_roi = True
            self._suspend_tile_updates = True
            self._debounce.stop()
            self._roi_start = self.mapToScene(event.position().toPoint())
            if self._roi_item:
                self._scene.removeItem(self._roi_item)
            pen = QtGui.QPen(QtGui.QColor("#2f81f7"))
            pen.setWidth(2)
            pen.setStyle(QtCore.Qt.PenStyle.DashLine)
            self._roi_item = self._scene.addRect(
                QtCore.QRectF(self._roi_start, self._roi_start), pen,
                QtGui.QBrush(QtGui.QColor(47, 129, 247, 40)),
            )
            self._roi_item.setZValue(10)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QtGui.QMouseEvent) -> None:
        if self._drawing_roi and self._roi_start is not None and self._roi_item:
            cur = self.mapToScene(event.position().toPoint())
            self._roi_item.setRect(QtCore.QRectF(self._roi_start, cur).normalized())
            event.accept()
            return
        super().mouseMoveEvent(event)
        tip = ""
        for it in self.items(event.position().toPoint()):
            data = it.data(0)
            if isinstance(data, str) and data:
                tip = data
                break
        if tip:
            self.status.emit(tip.replace("\n", "  ·  "))

    def mouseReleaseEvent(self, event: QtGui.QMouseEvent) -> None:
        if event.button() == QtCore.Qt.MouseButton.RightButton and self._drawing_roi:
            self._drawing_roi = False
            roi = self.current_roi()
            if roi is None:
                self.clear_roi()
                self.status.emit("ROI too small. Right-drag a rectangle over the area to scan.")
                event.accept()
                return
            self.viewport().update()
            QtCore.QTimer.singleShot(120, self._resume_tile_updates)
            QtCore.QTimer.singleShot(0, lambda: self.roi_changed.emit(roi))
            self.status.emit(f"ROI {roi.west:.4f},{roi.south:.4f} → {roi.east:.4f},{roi.north:.4f}")
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def resizeEvent(self, event: QtGui.QResizeEvent) -> None:
        super().resizeEvent(event)
        self._debounce.start()

    def scrollContentsBy(self, dx: int, dy: int) -> None:
        super().scrollContentsBy(dx, dy)
        self._debounce.start()
