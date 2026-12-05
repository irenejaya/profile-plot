"""3D Plot: draw an area, see the rasters inside it in 3D in the web
browser.  3D options sets which raster is the terrain (the DEM surface)
and which others are drawn over it.

Nothing here is imported until 3D Plot or 3D options is used.  The rasters are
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
    QComboBox,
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

class OptionsDialog(QDialog):
    """3D options: which raster is the terrain (the DEM surface) and which
    of the others are drawn over it.  3D Plot then uses these every time."""

    def __init__(self, entries, terrain_uid, hidden_uids, parent=None):
        super().__init__(parent)
        self.setWindowTitle("3D options")
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel("Terrain (DEM surface):"))
        self.terrain = QComboBox()
        for entry in entries:
            self.terrain.addItem(icons.color_swatch(entry.color), entry.name, entry.uid)
        self.terrain.setToolTip("Drawn as the ground, shaded by height")
        lay.addWidget(self.terrain)
        lay.addSpacing(6)
        lay.addWidget(QLabel("Also show, see-through in their colours:"))
        self.list = QListWidget()
        for entry in entries:
            it = QListWidgetItem(icons.color_swatch(entry.color), entry.name)
            it.setData(Qt.ItemDataRole.UserRole, entry.uid)
            it.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable)
            it.setCheckState(Qt.CheckState.Unchecked if entry.uid in hidden_uids
                             else Qt.CheckState.Checked)
            self.list.addItem(it)
        self.list.itemDoubleClicked.connect(self._toggle)
        lay.addWidget(self.list, 1)
        self.empty = QLabel("No other rasters added.")
        self.empty.setEnabled(False)
        lay.addWidget(self.empty)
        hint = QLabel("3D Plot uses these each time you draw an area.")
        hint.setWordWrap(True)
        lay.addWidget(hint)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok |
                                        QDialogButtonBox.StandardButton.Cancel)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        lay.addWidget(self.buttons)
        self.terrain.currentIndexChanged.connect(self._sync_list)
        idx = self.terrain.findData(terrain_uid)
        self.terrain.setCurrentIndex(idx if idx >= 0 else 0)
        self._sync_list()
        self.resize(340, 320)

    def _sync_list(self, *_):
        """The terrain is not offered again in the list below it."""
        uid = self.terrain_uid()
        visible = 0
        for i in range(self.list.count()):
            it = self.list.item(i)
            hide = it.data(Qt.ItemDataRole.UserRole) == uid
            it.setHidden(hide)
            visible += not hide
        self.list.setVisible(visible > 0)
        self.empty.setVisible(visible == 0)

    def _toggle(self, item):
        item.setCheckState(Qt.CheckState.Unchecked if item.checkState() == Qt.CheckState.Checked
                           else Qt.CheckState.Checked)

    def terrain_uid(self):
        return self.terrain.currentData()

    def hidden_uids(self):
        """The other rasters left unticked (rasters added later are shown)."""
        terrain = self.terrain_uid()
        out = set()
        for i in range(self.list.count()):
            it = self.list.item(i)
            uid = it.data(Qt.ItemDataRole.UserRole)
            if uid != terrain and it.checkState() != Qt.CheckState.Checked:
                out.add(uid)
        return out

    def shown_uids(self):
        """uids 3D Plot will read: the terrain first, then the ticked others."""
        terrain = self.terrain_uid()
        hidden = self.hidden_uids()
        others = [self.list.item(i).data(Qt.ItemDataRole.UserRole)
                  for i in range(self.list.count())]
        return [terrain] + [u for u in others if u != terrain and u not in hidden]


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
        # 3D options: the terrain raster and the other rasters left out.
        # Unset, the terrain is the first raster in the list and every
        # other raster is shown.
        self.terrain_uid = None
        self.hidden_uids = set()
        self._prev_tool = None
        self.last_area = []       # corners of the last area drawn (canvas CRS)

    # -- the button ---------------------------------------------------------------

    def plot_entries(self):
        """The rasters 3D Plot reads: the terrain first, then the others."""
        rasters = list(self.dock.session.rasters)
        if not rasters:
            return []
        terrain = next((e for e in rasters if e.uid == self.terrain_uid), rasters[0])
        return [terrain] + [e for e in rasters
                            if e is not terrain and e.uid not in self.hidden_uids]

    def edit_options(self):
        """The 3D options dialog.  Returns True when it was accepted."""
        rasters = list(self.dock.session.rasters)
        if not rasters:
            return False
        dlg = OptionsDialog(rasters, self.plot_entries()[0].uid, self.hidden_uids, self.dock)
        if not dlg.exec():
            return False
        self.terrain_uid = dlg.terrain_uid()
        self.hidden_uids = dlg.hidden_uids()
        return True

    def start(self):
        """Switch straight to drawing the area (the rasters come from
        3D options).  Returns False when there is nothing to show."""
        entries = self.plot_entries()
        if not entries:
            return False
        current = self.canvas.mapTool()
        if current is not self.tool:
            self._prev_tool = current
            self.canvas.setMapTool(self.tool)
        self.canvas.setFocus()
        more = len(entries) - 1
        self._message("3D Plot: draw the area (click corners, right-click to finish, Backspace "
                      "to undo, Esc to cancel). Terrain: {}{}.".format(
                          entries[0].name,
                          ", plus {} other raster{}".format(more, "" if more == 1 else "s")
                          if more else ""),
                      Qgis.MessageLevel.Info, 4)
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
        self.plot_area(points, self.plot_entries())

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
        self.terrain_uid = None
        self.hidden_uids = set()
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
