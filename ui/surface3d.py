"""3D Plot: draw an area, see the rasters inside it in 3D in the web
browser.  3D options sets which raster is the terrain (the DEM surface)
and which others are drawn over it.

Nothing here is imported until 3D Plot or 3D options is used.  The rasters are
read in a background ``QgsTask`` (one resampled ``block()`` call each, see
``core/surface.py``), then handed to a tiny local HTTP server and opened in
the default web browser, where three.js draws them.  Drawing happens in the
browser's own process, so it can't freeze QGIS.  Only the latest surface is
kept, in memory; nothing is written to disk.

Ticking Map in the viewer asks QGIS to draw the layers showing on its map
canvas over the surface (``QgsMapRendererParallelJob``, on QGIS's own
threads); the JPEG is kept in memory and laid on the ground by the viewer.
"""

import json
import logging
import math
import os

from qgis.core import (
    Qgis,
    QgsApplication,
    QgsCoordinateTransform,
    QgsCsException,
    QgsGeometry,
    QgsMapRendererParallelJob,
    QgsMapSettings,
    QgsPointXY,
    QgsProject,
    QgsRasterProjector,
    QgsRectangle,
    QgsTask,
)
from qgis.gui import QgsMapTool, QgsRubberBand
from qgis.PyQt.QtCore import (
    QBuffer,
    QByteArray,
    QIODevice,
    QObject,
    QSize,
    Qt,
    QUrl,
    pyqtSignal,
)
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
MAP_JPEG_QUALITY = 85                 # the QGIS map laid on the 3D ground


def open_url(url):
    """Open ``url`` in the default web browser (replaced in tests)."""
    return QDesktopServices.openUrl(QUrl(url))


# ---------------------------------------------------------------------------
# choosing the rasters
# ---------------------------------------------------------------------------

class OptionsDialog(QDialog):
    """3D options: which raster is the terrain (the DEM surface) and which
    of the others are drawn over it.  3D Plot then uses these every time.
    Nothing is chosen for the user: until a terrain is picked, OK stays
    disabled."""

    def __init__(self, entries, terrain_uid, hidden_uids, parent=None, first_time=False):
        super().__init__(parent)
        self.setWindowTitle("3D options")
        lay = QVBoxLayout(self)
        if first_time:
            intro = QLabel("Set up 3D Plot first: choose which raster is the terrain. "
                           "Change it later with 3D options, next to 3D Plot.")
            intro.setWordWrap(True)
            lay.addWidget(intro)
            lay.addSpacing(4)
        lay.addWidget(QLabel("Terrain (DEM surface):"))
        self.terrain = QComboBox()
        if not any(e.uid == terrain_uid for e in entries):
            # nothing chosen yet (a combo's own placeholder text is not drawn in Qt 5)
            self.terrain.addItem("Choose a raster\u2026", None)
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
        self.list.setMinimumHeight(self.list.sizeHintForRow(0) * 3 + 6 if entries else 60)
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
        self.ok = self.buttons.button(QDialogButtonBox.StandardButton.Ok)
        self.terrain.currentIndexChanged.connect(self._sync_list)
        self.terrain.setCurrentIndex(max(0, self.terrain.findData(terrain_uid)))
        self._sync_list()
        width = max(360, self.sizeHint().width())
        self.resize(width, max(300, lay.totalHeightForWidth(width)))

    def _sync_list(self, *_):
        """The terrain is not offered again in the list below it; OK needs
        a terrain."""
        uid = self.terrain_uid()
        self.ok.setEnabled(uid is not None)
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
        if terrain is None:
            return []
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
        # The surface being served: its id (sceneId in scene.json, so a tab
        # left open from an older one is told it is out of date), its grid
        # CRS, the rasters it shows, and where the QGIS map image lies.
        self.surface_id = 0
        self.surface_crs = None
        self.surface_layer_ids = set()
        self.map_extent = None    # (xmin, ymin, xmax, ymax) in the grid CRS
        self.map_size = None      # (width, height) in pixels
        # The QGIS map laid on the ground, drawn when the viewer asks for it.
        self._map_job = None      # QgsMapRendererParallelJob drawing it now
        self._map_redraw = False  # draw again when that job finishes
        self._map_image = None    # (surface id, JPEG bytes)
        self._map_error = None
        # 3D options: the terrain raster and the other rasters left out.
        # Nothing is chosen automatically: the first 3D Plot asks.
        self.terrain_uid = None
        self.hidden_uids = set()
        self._prev_tool = None
        self.last_area = []       # corners of the last area drawn (canvas CRS)

    # -- the button ---------------------------------------------------------------

    def configured(self):
        """True once a terrain is chosen and still in the raster list."""
        return any(e.uid == self.terrain_uid for e in self.dock.session.rasters)

    def plot_entries(self):
        """The rasters 3D Plot reads: the terrain first, then the others
        (empty until a terrain is chosen in 3D options)."""
        rasters = list(self.dock.session.rasters)
        terrain = next((e for e in rasters if e.uid == self.terrain_uid), None)
        if terrain is None:
            return []
        return [terrain] + [e for e in rasters
                            if e is not terrain and e.uid not in self.hidden_uids]

    def edit_options(self, first_time=False):
        """The 3D options dialog.  Returns True when it was accepted."""
        rasters = list(self.dock.session.rasters)
        if not rasters:
            return False
        terrain = self.terrain_uid if self.configured() else None
        dlg = OptionsDialog(rasters, terrain, self.hidden_uids, self.dock, first_time)
        if not dlg.exec() or dlg.terrain_uid() is None:
            return False
        self.terrain_uid = dlg.terrain_uid()
        self.hidden_uids = dlg.hidden_uids()
        return True

    def start(self):
        """Switch straight to drawing the area with the rasters from 3D
        options; the first time (or when the terrain raster was removed)
        3D options opens first.  Returns False when nothing will be drawn."""
        if not self.dock.session.rasters:
            return False
        if not self.configured() and not self.edit_options(first_time=True):
            return False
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
        entries = self.plot_entries()
        if not entries:
            self.last_area = list(points)
            self._message("The terrain raster was removed from Profile Plot: choose one in "
                          "3D options.", Qgis.MessageLevel.Warning)
            return
        self.plot_area(points, entries)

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
            crs, ring, sources = prepare_sources(entries, canvas_crs, points)
        except (QgsCsException, RuntimeError, IndexError) as exc:
            self._message("Cannot use this area: {}".format(exc), Qgis.MessageLevel.Warning)
            return False
        self.cancel()
        self.generation += 1
        gen = self.generation
        title = ", ".join(s.name for s in sources)
        # Kept for Map: the grid CRS and the rasters the 3D view draws itself.
        shown = {"crs": crs, "layer_ids": {e.layer_id for e in entries}}
        task = QgsTask.fromFunction(
            "Profile Plot: reading the 3D surface", _read_task, sources, [ring], title,
            on_finished=lambda exception, result=None, g=gen, shown=shown: self._on_done(
                g, exception, result, shown))
        self.task = task
        QgsApplication.taskManager().addTask(task)
        return True

    def _on_done(self, gen, exception, result, shown=None):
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
        self._serve(meta, data, shown or {})
        if not open_url(server.url()):
            self._message("Open {} in your web browser to see the 3D view.".format(server.url()),
                          Qgis.MessageLevel.Warning, 0)
            return
        text = "3D Plot opened in your web browser."
        if meta.get("notes"):
            text += " " + " ".join(meta["notes"])
        self._message(text, Qgis.MessageLevel.Success if not meta.get("notes")
                      else Qgis.MessageLevel.Info)

    def _serve(self, meta, data, shown):
        """Hand a new surface to the server, with a new id; a map drawn for
        the previous one no longer applies."""
        self.surface_id += 1
        meta["sceneId"] = self.surface_id
        self.surface_crs = shown.get("crs")
        self.surface_layer_ids = set(shown.get("layer_ids", ()))
        extent, size = meta.get("map"), meta.get("mapSize")
        if extent and size and self.surface_crs is not None:
            ox, oy = meta["origin"][0], meta["origin"][1]
            self.map_extent = (extent[0] + ox, extent[1] + oy, extent[2] + ox, extent[3] + oy)
            self.map_size = (int(size[0]), int(size[1]))
        else:
            self.map_extent = self.map_size = None
        self._map_image = None
        self._map_error = None
        self._map_redraw = False  # a redraw asked for by the previous surface
        self.server.set_scene(meta, data)

    # -- the QGIS map on the ground (Map in the viewer) ------------------------------

    def _on_viewer_map(self, query):
        """The viewer wants the QGIS map to lay on its ground.

        ``draw=1`` (sent when Map is ticked) starts drawing it afresh, so it
        matches the QGIS map as it is now.  Until the image is ready the reply
        is 202 and the viewer asks again; then it is the image, as a JPEG."""
        if self.surface_id == 0 or query.get("scene") != str(self.surface_id):
            return self._map_reply(409, "This 3D view is out of date. Reload the page to see "
                                        "the latest one from QGIS.")
        if self.map_extent is None:
            return self._map_reply(404, "There is no surface to lay the map on.")
        if query.get("draw"):
            self._map_image = None
            self._map_error = None
            if self._map_job is None:
                self._draw_map()
            else:
                self._map_redraw = True  # the running one may predate a change in QGIS
        if self._map_job is not None:
            return 202, b"{}", "application/json"
        if self._map_image is not None and self._map_image[0] == self.surface_id:
            return 200, self._map_image[1], "image/jpeg"
        return self._map_reply(404, self._map_error or "The map has not been drawn. Tick Map again.")

    @staticmethod
    def _map_reply(status, message):
        return status, json.dumps({"message": message}).encode("utf-8"), "application/json"

    def _map_layers(self):
        """The layers shown on the QGIS map, top first, less the rasters in
        this 3D view: it draws those itself (the terrain as the ground)."""
        skip = self.surface_layer_ids
        return [layer for layer in self.canvas.layers() if layer.id() not in skip]

    def _draw_map(self):
        """Draw the QGIS map over the surface's extent, in the background.

        It looks as the map canvas would zoomed to the area (same layers,
        styles and background, labels and lines the same size relative to the
        map) but sharper: up to 4096 pixels across, north up, in the grid CRS.
        QGIS draws it on its own threads; ``_on_map_drawn`` picks it up."""
        if self.map_extent is None or self.surface_crs is None:
            return
        layers = self._map_layers()
        if not layers:
            self._map_error = ("No layers are shown on the QGIS map apart from the rasters in "
                               "this 3D view. Turn on a street map or aerial layer, then tick "
                               "Map again.")
            return
        settings = QgsMapSettings(self.canvas.mapSettings())  # a copy
        settings.setLayers(layers)
        settings.setDestinationCrs(self.surface_crs)          # the CRS the grid is in
        settings.setRotation(0)                               # north up
        # The image has several times the canvas's pixels, so it gets several
        # times its DPI, or labels would shrink to specks in the 3D view.
        canvas_pixels = max(self.canvas.width(), self.canvas.height(), 1)
        sharper = max(1.0, max(self.map_size) / canvas_pixels)
        settings.setDevicePixelRatio(1)
        settings.setOutputDpi(settings.outputDpi() * sharper)
        settings.setOutputSize(QSize(*self.map_size))
        settings.setExtent(QgsRectangle(*self.map_extent))
        background = settings.backgroundColor()
        background.setAlpha(255)                              # a JPEG has no see-through
        settings.setBackgroundColor(background)

        job = QgsMapRendererParallelJob(settings)
        surface_id = self.surface_id
        job.finished.connect(lambda: self._on_map_drawn(job, surface_id))
        self._map_job = job
        job.start()

    def _on_map_drawn(self, job, surface_id):
        try:
            job.finished.disconnect()   # frees the lambda, and with it the job
        except (TypeError, RuntimeError):
            pass
        if job is not self._map_job:
            return                      # cancelled
        self._map_job = None
        if self._map_redraw:
            self._map_redraw = False
            self._draw_map()
            return
        data = QByteArray()
        buffer = QBuffer(data)
        buffer.open(QIODevice.OpenModeFlag.WriteOnly)
        job.renderedImage().save(buffer, "JPG", MAP_JPEG_QUALITY)
        buffer.close()
        self._map_image = (surface_id, data.data())  # bytes in Qt5 and Qt6

    def _cancel_map(self):
        """Stop a map being drawn and forget the last one."""
        job, self._map_job = self._map_job, None
        self._map_redraw = False
        if job is not None:
            job.cancel()                # waits for its drawing threads to stop
        self._map_image = None
        self._map_error = None

    def _ensure_server(self):
        if self.server is None:
            self.server = ViewerServer(VIEWER_DIR, self)
            self.server.set_map_handler(self._on_viewer_map)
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

    def reset(self, keep_options=False):
        """The dock was closed: stop drawing and reading and drop the
        surface (the next 3D Plot starts a fresh server; an open browser
        tab keeps what it shows).  3D options stay with ``keep_options``
        (the rasters are kept too)."""
        self.cancel()
        self.exit_tool()
        self.tool.clear()
        if not keep_options:
            self.terrain_uid = None
            self.hidden_uids = set()
        self._cancel_map()
        self.map_extent = self.map_size = None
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
