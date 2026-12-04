"""3D Plot: choose rasters, draw an area, see the surfaces in 3D in the
web browser.

Nothing here is imported until the 3D Plot button is used.  The rasters are
read in a background ``QgsTask`` (one resampled ``block()`` call each, see
``core/surface.py``), then handed to a tiny local HTTP server and opened in
the default web browser, where three.js draws them.  Drawing happens in the
browser's own process, so it can't freeze QGIS.  Only the latest surface is
kept, in memory; nothing is written to disk.
"""

import logging
import math
import os

from qgis.core import (
    Qgis,
    QgsApplication,
    QgsCoordinateTransform,
    QgsCsException,
    QgsGeometry,
    QgsPointXY,
    QgsProject,
    QgsRasterProjector,
    QgsTask,
)
from qgis.gui import QgsMapTool, QgsRubberBand
from qgis.PyQt.QtCore import QObject, Qt, QUrl, pyqtSignal
from qgis.PyQt.QtGui import QColor, QDesktopServices
from qgis.PyQt.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QVBoxLayout,
)

from ..core.geometry import choose_measure_crs, is_good_measure_crs
from ..core.surface import SurfaceError, SurfaceSource, read_surfaces
from . import icons
from .viewer_server import ViewerServer

_log = logging.getLogger(__name__)

TAG = "Profile Plot"
VIEWER_DIR = os.path.join(icons.PLUGIN_DIR, "viewer")
AREA_COLOR = QColor("#e815e8")        # same as the profile line


def open_url(url):
    """Open ``url`` in the default web browser (replaced in tests)."""
    return QDesktopServices.openUrl(QUrl(url))


# ---------------------------------------------------------------------------
# choosing the rasters
# ---------------------------------------------------------------------------

class SurfaceDialog(QDialog):
    """Asks which of the added rasters to show in 3D."""

    def __init__(self, entries, checked_uids, parent=None):
        super().__init__(parent)
        self.setWindowTitle("3D Plot")
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel("Rasters to show in 3D:"))
        self.list = QListWidget()
        for entry in entries:
            it = QListWidgetItem(icons.color_swatch(entry.color), entry.name)
            it.setData(Qt.ItemDataRole.UserRole, entry.uid)
            it.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable)
            it.setCheckState(Qt.CheckState.Checked if entry.uid in checked_uids
                             else Qt.CheckState.Unchecked)
            self.list.addItem(it)
        self.list.itemChanged.connect(self._update_ok)
        self.list.itemDoubleClicked.connect(self._toggle)
        lay.addWidget(self.list, 1)
        hint = QLabel("The first one ticked is drawn as the ground, the others see-through "
                      "in their colours.\n\nNext, draw the area on the map: click to add "
                      "corners, right-click to finish, Backspace to undo, Esc to cancel.")
        hint.setWordWrap(True)
        lay.addWidget(hint)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok |
                                        QDialogButtonBox.StandardButton.Cancel)
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Draw area")
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        lay.addWidget(self.buttons)
        self._update_ok()
        self.resize(360, 320)

    def _toggle(self, item):
        item.setCheckState(Qt.CheckState.Unchecked if item.checkState() == Qt.CheckState.Checked
                           else Qt.CheckState.Checked)

    def _update_ok(self, *_):
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(bool(self.chosen()))

    def chosen(self):
        """uids of the ticked rasters, in list order."""
        out = []
        for i in range(self.list.count()):
            it = self.list.item(i)
            if it.checkState() == Qt.CheckState.Checked:
                out.append(it.data(Qt.ItemDataRole.UserRole))
        return out


# ---------------------------------------------------------------------------
# drawing the area
# ---------------------------------------------------------------------------

class SurfaceAreaTool(QgsMapTool):
    """Click to add corners, right-click (or Enter) to finish, Backspace
    to undo the last corner, Esc to cancel."""

    finished = pyqtSignal(list)   # QgsPointXY corners in the canvas CRS
    canceled = pyqtSignal()
    tooFew = pyqtSignal()

    def __init__(self, canvas):
        super().__init__(canvas)
        self.points = []
        self._moving = None
        self._band = None
        try:
            self.setCursor(QgsApplication.getThemeCursor(QgsApplication.Cursor.CapturePoint))
        except Exception:
            self.setCursor(Qt.CursorShape.CrossCursor)

    def _ensure_band(self):
        if self._band is None:
            band = QgsRubberBand(self.canvas(), Qgis.GeometryType.Polygon)
            band.setStrokeColor(AREA_COLOR)
            fill = QColor(AREA_COLOR)
            fill.setAlpha(40)
            band.setFillColor(fill)
            band.setWidth(2)
            self._band = band
        return self._band

    def _redraw(self):
        band = self._ensure_band()
        band.reset(Qgis.GeometryType.Polygon)
        pts = list(self.points)
        if self._moving is not None and pts:
            pts.append(self._moving)
        for i, p in enumerate(pts):
            band.addPoint(p, i == len(pts) - 1)

    def clear(self):
        self.points = []
        self._moving = None
        if self._band is not None:
            self._band.reset(Qgis.GeometryType.Polygon)

    def distinct_points(self):
        out = []
        for p in self.points:
            if not out or out[-1] != p:
                out.append(p)
        if len(out) > 1 and out[0] == out[-1]:
            out.pop()
        return out

    def canvasPressEvent(self, event):  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self.points.append(QgsPointXY(event.mapPoint()))
            self._redraw()
        elif event.button() == Qt.MouseButton.RightButton:
            self.finish()

    def canvasMoveEvent(self, event):  # noqa: N802
        if self.points:
            self._moving = QgsPointXY(event.mapPoint())
            self._redraw()

    def keyPressEvent(self, event):  # noqa: N802
        key = event.key()
        if key in (Qt.Key.Key_Backspace, Qt.Key.Key_Delete) and self.points:
            self.points.pop()
            self._redraw()
            event.accept()
            return
        if key == Qt.Key.Key_Escape:
            self.clear()
            self.canceled.emit()
            event.accept()
            return
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.finish()
            event.accept()
            return
        event.ignore()

    def finish(self):
        pts = self.distinct_points()
        if len(pts) < 3:
            self.tooFew.emit()
            return
        self.clear()
        self.finished.emit(pts)

    def deactivate(self):
        self.clear()
        super().deactivate()

    def remove_band(self):
        if self._band is not None:
            scene = self.canvas().scene()
            if scene is not None:
                scene.removeItem(self._band)
            self._band = None


# ---------------------------------------------------------------------------
# reading in the background, then the browser
# ---------------------------------------------------------------------------

def _read_task(task, sources, rings, title):
    return read_surfaces(sources, rings, title, progress=task.setProgress,
                         is_canceled=task.isCanceled)


def prepare_sources(entries, canvas_crs, points):
    """Main-thread set-up for the background read: the grid CRS, the area's
    corners in it, and one :class:`SurfaceSource` per raster (a cloned
    provider, wrapped in a projector when the raster is in another CRS).

    The grid is in the first raster's CRS when that is projected in metres,
    otherwise in the map's CRS or a local transverse Mercator, so the 3D
    view is always in metres."""
    project = QgsProject.instance()
    ctx = project.transformContext()
    first = entries[0].layer
    if is_good_measure_crs(first.crs()):
        grid_crs = first.crs()
    else:
        c = QgsGeometry.fromPolygonXY([points]).centroid().asPoint()
        grid_crs = choose_measure_crs(canvas_crs, QgsPointXY(c))
    area = QgsGeometry.fromPolygonXY([list(points)])
    if canvas_crs != grid_crs:
        area = area.densifyByCount(16)      # edges may bend in the grid CRS
        area.transform(QgsCoordinateTransform(canvas_crs, grid_crs, project))
    ring = [(p.x(), p.y()) for p in area.asPolygon()[0][:-1]]
    sources = []
    for entry in entries:
        layer = entry.layer
        provider = layer.dataProvider().clone()
        if layer.crs() == grid_crs:
            ext = layer.extent()
            cell = max(layer.rasterUnitsPerPixelX(), layer.rasterUnitsPerPixelY())
            source_provider, keep = provider, None
        else:
            projector = QgsRasterProjector()
            projector.setCrs(layer.crs(), grid_crs, ctx)
            projector.setInput(provider)
            ext = QgsCoordinateTransform(layer.crs(), grid_crs, project).transformBoundingBox(
                layer.extent())
            cell = math.sqrt(max(ext.width() * ext.height(), 0.0)
                             / max(layer.width() * layer.height(), 1))
            source_provider, keep = projector, provider
        sources.append(SurfaceSource(
            entry.name, QColor(entry.color).name(), source_provider, entry.band,
            (ext.xMinimum(), ext.yMinimum(), ext.xMaximum(), ext.yMaximum()), cell, keep))
    return grid_crs, ring, sources


class Surface3D(QObject):
    """The 3D Plot button's work, owned by the dock."""

    def __init__(self, dock):
        super().__init__(dock)
        self.dock = dock
        self.iface = dock.iface
        self.canvas = dock.canvas
        self.tool = SurfaceAreaTool(self.canvas)
        self.tool.setAction(dock.act_3d)
        self.tool.finished.connect(self._on_area)
        self.tool.canceled.connect(self.exit_tool)
        self.tool.tooFew.connect(lambda: self._message(
            "Click at least three corners, then right-click to finish.", Qgis.MessageLevel.Info))
        self.server = None
        self.task = None
        self.generation = 0
        self._entries = []
        self._last_uids = None
        self._prev_tool = None
        self.last_area = []       # corners of the last area drawn (canvas CRS)

    # -- the button ---------------------------------------------------------------

    def start(self):
        """Ask which rasters to show, then switch to drawing the area.
        Returns False when the dialog was cancelled."""
        rasters = list(self.dock.session.rasters)
        if not rasters:
            return False
        uids = {e.uid for e in rasters}
        checked = ({u for u in self._last_uids if u in uids} if self._last_uids else set())
        if not checked:
            checked = {e.uid for e in rasters if e.visible} or {rasters[0].uid}
        dlg = SurfaceDialog(rasters, checked, self.dock)
        if not dlg.exec():
            return False
        chosen = dlg.chosen()
        self._last_uids = chosen
        by_uid = {e.uid: e for e in rasters}
        self._entries = [by_uid[u] for u in chosen if u in by_uid]
        if not self._entries:
            return False
        current = self.canvas.mapTool()
        if current is not self.tool:
            self._prev_tool = current
            self.canvas.setMapTool(self.tool)
        self.canvas.setFocus()
        self._message("Draw the area for 3D Plot: click to add corners, right-click to "
                      "finish, Backspace to undo, Esc to cancel.", Qgis.MessageLevel.Info, 4)
        return True

    def exit_tool(self):
        """Back to the map tool that was active before 3D Plot."""
        if self.canvas.mapTool() is not self.tool:
            return
        prev, self._prev_tool = self._prev_tool, None
        try:
            if prev is not None:
                self.canvas.setMapTool(prev)
                return
        except RuntimeError:
            pass
        self.canvas.unsetMapTool(self.tool)
        self.iface.actionPan().trigger()

    # -- reading ---------------------------------------------------------------------

    def _on_area(self, points):
        self.exit_tool()
        self.plot_area(points, self._entries)

    def plot_area(self, points, entries):
        """Read ``entries`` inside the polygon ``points`` (canvas CRS) in
        the background; the browser opens when it is ready."""
        self.last_area = list(points)
        entries = [e for e in entries if e in self.dock.session.rasters]
        if not entries:
            self._message("The chosen rasters were removed from Profile Plot.",
                          Qgis.MessageLevel.Warning)
            return False
        canvas_crs = self.canvas.mapSettings().destinationCrs()
        try:
            _crs, ring, sources = prepare_sources(entries, canvas_crs, points)
        except (QgsCsException, RuntimeError, IndexError) as exc:
            self._message("Cannot use this area: {}".format(exc), Qgis.MessageLevel.Warning)
            return False
        self.cancel()
        self.generation += 1
        gen = self.generation
        title = ", ".join(s.name for s in sources)
        task = QgsTask.fromFunction(
            "Profile Plot: reading the 3D surface", _read_task, sources, [ring], title,
            on_finished=lambda exception, result=None, g=gen: self._on_done(g, exception, result))
        self.task = task
        QgsApplication.taskManager().addTask(task)
        return True

    def _on_done(self, gen, exception, result):
        if gen != self.generation:
            return                      # an older area, or the dock was closed
        self.task = None
        if exception is not None:
            if isinstance(exception, SurfaceError):
                self._message(str(exception), Qgis.MessageLevel.Warning)
            elif str(exception) != "Task canceled":
                _log.warning("3D Plot read failed", exc_info=exception)
                self._message("3D Plot could not read the rasters: {}".format(exception),
                              Qgis.MessageLevel.Critical)
            return
        if not result:
            return                      # cancelled
        meta, data = result
        server = self._ensure_server()
        if server is None:
            return
        server.set_scene(meta, data)
        if not open_url(server.url()):
            self._message("Open {} in your web browser to see the 3D view.".format(server.url()),
                          Qgis.MessageLevel.Warning, 0)
            return
        text = "3D Plot opened in your web browser."
        if meta.get("notes"):
            text += " " + " ".join(meta["notes"])
        self._message(text, Qgis.MessageLevel.Success if not meta.get("notes")
                      else Qgis.MessageLevel.Info)

    def _ensure_server(self):
        if self.server is None:
            self.server = ViewerServer(VIEWER_DIR, self)
        if not self.server.start():
            self._message("3D Plot could not start its local viewer: {}".format(
                self.server.error_text()), Qgis.MessageLevel.Critical)
            return None
        return self.server

    # -- life cycle ---------------------------------------------------------------

    def cancel(self):
        """Stop a read in progress; its result will be ignored."""
        self.generation += 1
        if self.task is not None:
            try:
                self.task.cancel()
            except RuntimeError:
                pass
            self.task = None

    def reset(self):
        """The dock was closed: drop everything (the next 3D Plot starts a
        fresh server; an open browser tab keeps what it shows)."""
        self.cancel()
        self.exit_tool()
        self.tool.clear()
        self._entries = []
        self._last_uids = None
        if self.server is not None:
            self.server.stop()

    def shutdown(self):
        self.reset()
        self.tool.remove_band()
        if self.server is not None:
            self.server.deleteLater()
            self.server = None

    def _message(self, text, level=Qgis.MessageLevel.Info, duration=5):
        self.iface.messageBar().pushMessage(TAG, text, level, duration)
