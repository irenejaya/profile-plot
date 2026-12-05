"""The Profile Plot dock widget."""

import logging
import os

from qgis.core import (
    Qgis,
    QgsCoordinateTransform,
    QgsCsException,
    QgsGeometry,
    QgsPointXY,
    QgsProject,
    QgsRasterLayer,
)
from qgis.gui import QgsDockWidget
from qgis.PyQt.QtCore import QSize, Qt, QTimer
from qgis.PyQt.QtWidgets import (
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QSizePolicy,
    QSplitter,
    QTabWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from ..core import settings
from ..core.compat import QAction, QActionGroup
from ..core.export import export_alignment, write_csv
from ..core.sampling import grade_ratio_text
from ..core.session import ProfileSession
from . import icons
from .map_tool import LinePickTool, ProfileCanvasItem, ProfileMapTool
from .plot_widget import ProfilePlotWidget, SeriesView
from .raster_list import AddRasterDialog, RasterPanel, layers_from_mime, mime_has_rasters
from .table_view import TablePanel

_log = logging.getLogger(__name__)

MINUS = "−"

SAMPLING_MODES = [
    ("native", "Native cells", "Every raster cell crossed by the line, drawn as steps (default)"),
    ("station", "1 cm stations", "A value every 0.01 m plus the end station (cell value)"),
    ("bilinear", "1 cm bilinear", "A value every 0.01 m, bilinear interpolation (labelled)"),
]


def _num(v, decimals=2):
    s = "{:.{}f}".format(v, decimals)
    return s.replace("-", MINUS)


def _tool_button(action, text_beside=False):
    b = QToolButton()
    b.setDefaultAction(action)
    b.setAutoRaise(True)
    b.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon if text_beside
                         else Qt.ToolButtonStyle.ToolButtonIconOnly)
    b.setIconSize(QSize(18, 18))
    return b


def _separator():
    f = QFrame()
    f.setFrameShape(QFrame.Shape.VLine)
    f.setFrameShadow(QFrame.Shadow.Sunken)
    return f


class ProfileDock(QgsDockWidget):

    def __init__(self, iface, main_action, parent=None):
        super().__init__("Profile Plot", parent or iface.mainWindow())
        self.setObjectName("ProfilePlotDock")
        self.iface = iface
        self.canvas = iface.mapCanvas()
        self.main_action = main_action
        self.session = ProfileSession(self.canvas, self)
        self.map_tool = ProfileMapTool(self.canvas)
        self.map_tool.setAction(main_action)
        self.pick_tool = LinePickTool(self.canvas)
        self._prev_tool = None
        self._surface = None       # 3D Plot, created the first time it is used
        self.canvas_item = None
        self._display_xf = None
        self._display_xf_key = None
        self._mapper_rev = None
        self._compact = False
        self.slope_unit = settings.slope_unit()

        self._build_ui()
        self._connect()
        self._apply_settings()
        self._update_placeholder()
        self._update_footer()
        self._update_actions()

    # ------------------------------------------------------------------
    # UI
    # ------------------------------------------------------------------

    def _build_ui(self):
        root = QWidget()
        root.setAcceptDrops(True)
        root.dragEnterEvent = self._drag_enter
        root.dragMoveEvent = self._drag_enter
        root.dropEvent = self._drop
        outer = QVBoxLayout(root)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        outer.addWidget(self.tabs)

        # --- Profile tab -------------------------------------------------
        prof = QWidget()
        pl = QVBoxLayout(prof)
        pl.setContentsMargins(4, 2, 4, 0)
        pl.setSpacing(2)

        bar = QHBoxLayout()
        bar.setSpacing(2)
        self.act_rasters = QAction(icons.icon("rasters"), "Rasters", self)
        self.act_rasters.setCheckable(True)
        self.act_rasters.setChecked(not settings.get("rastersCollapsed", False, bool))
        self.act_rasters.setToolTip("Show or hide the raster list")
        bar.addWidget(_tool_button(self.act_rasters))
        bar.addWidget(_separator())

        self.act_draw = QAction(icons.icon("draw_line"), "Draw line", self)
        self.act_select = QAction(icons.icon("use_selected"), "Plot selected line", self)
        self.act_select.setCheckable(True)
        self.act_select.setToolTip(
            "Plot selected line\n"
            "Click this, then click a line feature on the map to plot its profile.\n"
            "Keep clicking lines to plot others; Esc or another map tool to stop.")
        self.act_snap = QAction(icons.icon("snapping"), "Snapping", self)
        self.act_snap.setCheckable(True)
        self.act_snap.setChecked(False)
        self.act_snap.setToolTip(
            "Snapping while drawing the profile line\n"
            "On: clicks snap using the project's snapping settings (layers, type, tolerance).\n"
            "Off: the line goes exactly where you click.\n"
            "Independent of the QGIS snapping button. Off each time the dock opens.")
        self.act_3d = QAction(icons.text_icon("3D", self, 22, 18), "3D Plot", self)
        self.act_3d.setIconText("Plot")     # the button reads "3D Plot": bold 3D icon + Plot
        self.act_3d.setCheckable(True)
        self.act_3d.setToolTip(
            "3D Plot\n"
            "Draw an area on the map: the rasters inside it open in 3D in your web browser.\n"
            "Click to add corners, right-click to finish, Backspace to undo, Esc to cancel.\n"
            "The first time, 3D options asks which raster is the terrain; change it "
            "there later (the next button).")
        self.act_3d_options = QAction(icons.icon("options_3d"), "3D options", self)
        self.act_3d_options.setToolTip(
            "3D options\n"
            "Choose the terrain (DEM surface) and the other rasters 3D Plot shows.")
        bar.addWidget(_tool_button(self.act_draw, True))
        bar.addWidget(_tool_button(self.act_select, True))
        b_3d = _tool_button(self.act_3d, True)
        b_3d.setIconSize(QSize(22, 18))
        b_3d.setAccessibleName("3D Plot")
        bar.addWidget(b_3d)
        b_3d_options = _tool_button(self.act_3d_options)
        b_3d_options.setAccessibleName("3D options")
        bar.addWidget(b_3d_options)
        bar.addWidget(_separator())

        self.act_hover = QAction(icons.icon("hover"), "Hover", self)
        self.act_hover.setCheckable(True)
        self.act_hover.setToolTip("Hover: point at a line to read its chainage and elevation")
        self.act_cross = QAction(icons.icon("crosshair"), "Crosshair", self)
        self.act_cross.setCheckable(True)
        self.act_cross.setToolTip("Crosshair: read chainage and elevation anywhere in the plot")
        self.act_measure = QAction(icons.icon("measure"), "Measure", self)
        self.act_measure.setCheckable(True)
        self.act_measure.setToolTip(
            "Measure in the plot\n"
            "Click to add points, right-click or double-click to finish, Backspace to undo\n"
            "the last point, Esc to clear. Points snap to a curve when close (hold Shift to\n"
            "place freely). Drag to pan.")
        self.inspect_group = QActionGroup(self)
        self.inspect_group.setExclusive(True)
        for act in (self.act_hover, self.act_cross, self.act_measure):
            self.inspect_group.addAction(act)
        mode = settings.get("inspectMode", "hover", str)
        (self.act_cross if mode == "crosshair" else self.act_hover).setChecked(True)
        bar.addWidget(_tool_button(self.act_hover, True))
        bar.addWidget(_tool_button(self.act_cross, True))
        bar.addWidget(_tool_button(self.act_measure, True))
        bar.addWidget(_separator())

        self.act_zoom = QAction(icons.icon("zoom_full"), "Zoom full", self)
        self.act_zoom.setToolTip("Zoom full (fit the whole profile)")
        b_zoom = _tool_button(self.act_zoom)
        b_zoom.setAccessibleName("Zoom full")
        # Snapping sits with Zoom full, right after the Hover/Crosshair/Measure group
        b_snap = _tool_button(self.act_snap)
        b_snap.setAccessibleName("Snapping while drawing")
        bar.addWidget(b_snap)
        bar.addWidget(b_zoom)
        bar.addWidget(_separator())
        self.act_export = QAction(icons.icon("temporary"), "Export line to temporary layer", self)
        self.act_export.setToolTip("Export line to temporary layer")
        b_export = _tool_button(self.act_export)
        b_export.setAccessibleName("Export line to temporary layer")
        bar.addWidget(b_export)
        self.image_button = QToolButton()
        self.image_button.setIcon(icons.icon("export"))
        self.image_button.setIconSize(QSize(18, 18))
        self.image_button.setAutoRaise(True)
        self.image_button.setToolTip("Export plot image\nClick: save as PNG\n"
                                     "Arrow: PNG, JPEG, SVG (vector) or copy to clipboard")
        self.image_button.setAccessibleName("Export plot image")
        self.image_button.setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup)
        self.image_menu = QMenu(self.image_button)
        self.image_button.setMenu(self.image_menu)
        bar.addWidget(self.image_button)
        bar.addStretch(1)
        self.act_settings = QAction(icons.icon("settings"), "Settings", self)
        self.act_settings.setToolTip("Profile Plot settings (legend, A/B labels, line, axis "
                                     "titles, units, slope unit)")
        b_set = _tool_button(self.act_settings)
        b_set.setAccessibleName("Profile Plot settings")
        bar.addWidget(b_set)
        pl.addLayout(bar)

        self.splitter = QSplitter(Qt.Orientation.Horizontal)
        self.splitter.setChildrenCollapsible(True)
        self.raster_panel = RasterPanel(self.session)
        self.raster_panel.setMinimumWidth(150)
        self.plot = ProfilePlotWidget()
        self.splitter.addWidget(self.raster_panel)
        self.splitter.addWidget(self.plot)
        self.splitter.setStretchFactor(0, 0)
        self.splitter.setStretchFactor(1, 1)
        state = settings.get("splitter")
        if state is not None:
            try:
                self.splitter.restoreState(state)
            except TypeError:
                pass
        else:
            self.splitter.setSizes([235, 600])
        pl.addWidget(self.splitter, 1)

        # footer
        self.footer = QWidget()
        fl = QHBoxLayout(self.footer)
        fl.setContentsMargins(4, 3, 4, 3)
        fl.setSpacing(14)
        self.lbl_length = QLabel()
        self.lbl_dz = QLabel()
        self.lbl_slope = QLabel()
        self.lbl_slope.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        for w in (self.lbl_length, self.lbl_dz, self.lbl_slope):
            fl.addWidget(w)
        self.footer_slope_slot = QHBoxLayout()
        self.footer_slope_slot.setContentsMargins(0, 0, 0, 0)
        fl.addLayout(self.footer_slope_slot)
        fl.addStretch(1)
        fl.addWidget(QLabel("Sampling"))
        self.sampling_combo = QComboBox()
        for key, label, tip in SAMPLING_MODES:
            self.sampling_combo.addItem(label, key)
            self.sampling_combo.setItemData(self.sampling_combo.count() - 1, tip,
                                            Qt.ItemDataRole.ToolTipRole)
        mode = settings.get("samplingMode", "native", str)
        idx = self.sampling_combo.findData(mode)
        self.sampling_combo.setCurrentIndex(max(0, idx))
        self.session.set_mode(self.sampling_combo.currentData())
        fl.addWidget(self.sampling_combo)
        self.footer.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        pl.addWidget(self.footer)
        self.tabs.addTab(prof, "Profile")

        # --- Table tab -----------------------------------------------------
        self.table_panel = TablePanel()
        self.tabs.addTab(self.table_panel, "Table")
        self.setWidget(root)
        self._set_compact(not self.act_rasters.isChecked())

    def _connect(self):
        s = self.session
        s.profilesChanged.connect(self._on_profiles)
        s.lineChanged.connect(self._sync_canvas_item)
        s.rastersChanged.connect(self._on_rasters_changed)
        s.message.connect(self._message)
        self.act_draw.triggered.connect(self.start_drawing)
        self.act_select.triggered.connect(self.start_picking)
        self.act_3d.triggered.connect(self.start_3d)
        self.act_3d_options.triggered.connect(self.open_3d_options)
        self.pick_tool.setAction(self.act_select)
        self.pick_tool.picked.connect(self.plot_line_feature)
        self.pick_tool.missed.connect(self._pick_missed)
        self.pick_tool.exitRequested.connect(self._exit_tool)
        self.act_snap.toggled.connect(self.map_tool.set_snapping)
        self.inspect_group.triggered.connect(self._on_inspect_action)
        self.act_zoom.triggered.connect(self.plot.zoom_full)
        self.act_export.triggered.connect(self.export_line)
        self.act_settings.triggered.connect(self.open_settings)
        self.act_rasters.toggled.connect(self._on_rasters_toggled)
        self.sampling_combo.currentIndexChanged.connect(self._on_sampling)
        self.raster_panel.addRequested.connect(self.add_rasters)
        self.raster_panel.tree.layersDropped.connect(self._layers_dropped)
        self.splitter.splitterMoved.connect(self._on_splitter_moved)
        self.plot.cursorChainage.connect(self._on_plot_cursor)
        self.plot.markersChanged.connect(self._on_markers_changed)
        self.plot.clearPlotRequested.connect(self.clear_plot)
        self.plot.add_export_actions(self.image_menu)
        self.image_button.clicked.connect(lambda: self.plot.save_image("png"))
        s.colorChanged.connect(lambda *_: self._on_profiles())
        self.plot.set_mode(self.current_inspect_mode())
        self.tabs.currentChanged.connect(lambda _i: self._refresh_table())
        self.table_panel.export_button.clicked.connect(self.export_csv)
        self.table_panel.copied.connect(self._on_table_copied)
        self.closedStateChanged.connect(self._on_closed_state)
        QgsProject.instance().cleared.connect(self._on_project_cleared)
        t = self.map_tool
        t.startRequested.connect(self._tool_start)
        t.vertexRequested.connect(self._tool_vertex)
        t.tailMoved.connect(self._tool_tail)
        t.finishRequested.connect(self._tool_finish)
        t.undoRequested.connect(self._tool_undo)
        t.cancelRequested.connect(self._tool_cancel)
        t.exitRequested.connect(self._exit_tool)
        self.canvas.destinationCrsChanged.connect(self._sync_canvas_item)
        self.main_action.changed.connect(self._update_shortcut_tooltips)
        self._update_shortcut_tooltips()
        self._table_timer = QTimer(self)
        self._table_timer.setSingleShot(True)
        self._table_timer.setInterval(150)
        self._table_timer.timeout.connect(self._refresh_table)

    # ------------------------------------------------------------------
    # shortcut / tooltips
    # ------------------------------------------------------------------

    def shortcut_text(self):
        try:
            from qgis.PyQt.QtGui import QKeySequence
            fmt = QKeySequence.SequenceFormat.NativeText
        except Exception:
            fmt = None
        sc = self.main_action.shortcut()
        if sc.isEmpty():
            return ""
        return sc.toString(fmt) if fmt is not None else sc.toString()

    def _update_shortcut_tooltips(self):
        sc = self.shortcut_text()
        how = ("Click to add vertices, Backspace to undo, right-click to finish, "
               "Esc to cancel.")
        if sc:
            self.act_draw.setToolTip("Draw line ({})\n{}".format(sc, how))
        else:
            self.act_draw.setToolTip(
                "Draw line\n{}\nTip: assign a shortcut in Settings ▸ Keyboard Shortcuts "
                "(search “Profile Plot”).".format(how))
        self._update_placeholder()

    # ------------------------------------------------------------------
    # drawing
    # ------------------------------------------------------------------

    def start_drawing(self):
        """Activate line capture.  Returns False when there is nothing to
        plot yet (no raster)."""
        if not self.session.rasters:
            self.raster_panel.add_button.setFocus()
            self._update_placeholder()
            self.iface.messageBar().pushMessage(
                "Profile Plot", "Add a raster first (Add raster, or drag layers into the dock).",
                Qgis.MessageLevel.Info, 3)
            return False
        self._activate(self.map_tool)
        self.main_action.setChecked(True)
        return True

    def _own_tools(self):
        tools = [self.map_tool, self.pick_tool]
        if self._surface is not None:
            tools.append(self._surface.tool)
        return tools

    def _activate(self, tool):
        current = self.canvas.mapTool()
        if current is not tool:
            if current not in self._own_tools():
                self._prev_tool = current
            self.canvas.setMapTool(tool)
        self.canvas.setFocus()

    def start_picking(self, checked=True):
        """Plot selected line: click the button, then click a line feature."""
        if not checked:                      # button clicked again: stop picking
            self._exit_tool()
            return
        if not self.session.rasters:
            self.act_select.setChecked(False)
            self.start_drawing()             # shows the "add a raster" hint
            if self.canvas.mapTool() is self.map_tool:
                self._exit_tool()
            return
        self._activate(self.pick_tool)
        self.act_select.setChecked(True)

    def _surface3d(self):
        """The 3D Plot controller, created (and its module loaded) on first use."""
        if self._surface is None:
            from .surface3d import Surface3D
            self._surface = Surface3D(self)
        return self._surface

    def _need_rasters(self):
        if self.session.rasters:
            return False
        self.raster_panel.add_button.setFocus()
        self.iface.messageBar().pushMessage(
            "Profile Plot", "Add a raster first (Add raster, or drag layers into the dock).",
            Qgis.MessageLevel.Info, 3)
        return True

    def start_3d(self, checked=True):
        """3D Plot: straight to drawing an area on the map (the terrain and
        other rasters come from 3D options)."""
        if not checked:                      # button clicked again: stop drawing the area
            if self._surface is not None:
                self._surface.exit_tool()
            return
        if self._need_rasters():
            self.act_3d.setChecked(False)
            return
        surface = self._surface3d()
        if not surface.start():
            self.act_3d.setChecked(self.canvas.mapTool() is surface.tool)

    def open_3d_options(self):
        """3D options: which raster is the terrain, which others to show."""
        if self._need_rasters():
            return
        self._surface3d().edit_options()

    def _pick_missed(self):
        self.iface.messageBar().pushMessage(
            "Profile Plot", "No line feature there. Click on a line in a visible line layer.",
            Qgis.MessageLevel.Info, 3)

    def _exit_tool(self):
        tool = self.canvas.mapTool()
        if tool is self.map_tool or tool is self.pick_tool:
            prev = self._prev_tool
            self._prev_tool = None
            try:
                if prev is not None:
                    self.canvas.setMapTool(prev)
                else:
                    self.canvas.unsetMapTool(tool)
                    self.iface.actionPan().trigger()
            except RuntimeError:
                self.iface.actionPan().trigger()

    def _canvas_crs(self):
        return self.canvas.mapSettings().destinationCrs()

    def _tool_start(self, point):
        self.plot.reset_view()
        self.plot.clear_annotations()
        self.session.start_line(point, self._canvas_crs())

    def _tool_vertex(self, point):
        self.session.add_vertex(point)

    def _tool_tail(self, point):
        self.session.set_tail(point)
        item = self._ensure_canvas_item()
        item.set_tail(self._to_display(point))

    def _tool_finish(self):
        self.session.finish_line()
        self._update_actions()

    def _tool_undo(self):
        self.session.remove_last_vertex()
        if not self.session.has_line:
            self.map_tool.drawing = False

    def _tool_cancel(self):
        self.session.clear_line()
        self._update_actions()

    # ------------------------------------------------------------------
    # canvas item
    # ------------------------------------------------------------------

    def _ensure_canvas_item(self):
        if self.canvas_item is None:
            self.canvas_item = ProfileCanvasItem(self.canvas)
            self.canvas_item.set_show_ab(settings.show_ab())
        return self.canvas_item

    def _display_transform(self):
        src = self.session.line_crs
        dst = self._canvas_crs()
        key = (src.authid() + src.toWkt()[:64] if src else "", dst.authid() + dst.toWkt()[:64])
        if key != self._display_xf_key:
            self._display_xf_key = key
            self._display_xf = (None if (src is None or src == dst)
                                else QgsCoordinateTransform(src, dst, QgsProject.instance()))
        return self._display_xf

    def _to_display(self, p):
        xf = self._display_transform()
        if xf is None or p is None:
            return p
        try:
            return xf.transform(p)
        except QgsCsException:
            return p

    def _sync_canvas_item(self, *args):
        s = self.session
        if not s.has_line:
            if self.canvas_item is not None:
                self.canvas_item.clear()
            self._update_actions()
            return
        item = self._ensure_canvas_item()
        pts = [self._to_display(p) for p in s.line_points]
        tail = self._to_display(s.tail_point) if s.tail_point is not None else None
        item.set_line(pts, tail, s.finished)
        item.setVisible(True)
        if self.plot.markers:
            self._on_markers_changed()      # e.g. the map CRS changed
        self._update_actions()

    def _mapper(self):
        """Chainage -> map point, rebuilt when the line or the map CRS
        changes."""
        key = (self.session.revision, self.session.tail_ch, self._display_xf_key)
        if self._mapper_rev != key or self.session.mapper is None:
            self.session.update_mapper(self._canvas_crs())
            self._mapper_rev = key
        return self.session.mapper

    def _on_plot_cursor(self, chainage):
        if self.canvas_item is None or not self.session.has_line:
            return
        if chainage is None:
            self.canvas_item.set_marker(None)
            return
        self.canvas_item.set_marker(self._mapper().point_at(chainage))

    def _on_markers_changed(self, chainages=None):
        """Numbered map markers that match the plot's markers."""
        if chainages is None:
            chainages = self.plot.markers
        if not self.session.has_line:
            if self.canvas_item is not None:
                self.canvas_item.set_pins([])
            return
        mapper = self._mapper()
        self._ensure_canvas_item().set_pins([mapper.point_at(c) for c in chainages])

    # ------------------------------------------------------------------
    # selected line
    # ------------------------------------------------------------------

    def plot_line_feature(self, layer, geom):
        """Profile a picked line feature (geometry in the layer's CRS)."""
        g = QgsGeometry(geom)
        if g.constGet() is not None and g.constGet().hasCurvedSegments():
            g = QgsGeometry(g.constGet().segmentize())
        note = ""
        if g.isMultipart():
            merged = g.mergeLines()
            if merged is not None and not merged.isEmpty():
                g = merged
        if g.isMultipart():
            parts = g.asMultiPolyline()
            pts = parts[0] if parts else []
            note = " (multipart line: first part used)"
        else:
            pts = g.asPolyline()
        pts = [QgsPointXY(p) for p in pts]
        if len(pts) < 2 or not self.session.set_line(pts, layer.crs()):
            self.iface.messageBar().pushMessage(
                "Profile Plot", "That line has fewer than two distinct vertices.",
                Qgis.MessageLevel.Warning, 3)
            return
        self.map_tool.drawing = False
        self.plot.reset_view()
        self.plot.clear_annotations()
        if note:
            self.iface.messageBar().pushMessage("Profile Plot", "Plotting line" + note,
                                                Qgis.MessageLevel.Info, 3)

    # ------------------------------------------------------------------
    # rasters
    # ------------------------------------------------------------------

    def _selected_rasters(self):
        """Raster layers selected in the Layers panel (or the active layer
        when it is a raster), in panel order."""
        layers = []
        try:
            view = self.iface.layerTreeView()
            if view is not None:
                layers = [lyr for lyr in view.selectedLayers() if isinstance(lyr, QgsRasterLayer)]
        except Exception:
            layers = []
        if not layers:
            active = self.iface.activeLayer()
            if isinstance(active, QgsRasterLayer):
                layers = [active]
        return layers

    def add_rasters(self):
        """The + button.  Rasters selected in the Layers panel are added
        straight away, no dialog.  With no raster selected, a dialog lets
        you pick project rasters or browse for files."""
        selected = self._selected_rasters()
        if selected:
            new = [lyr for lyr in selected if not self.session.has_layer(lyr.id())]
            if new:
                self.session.add_layers(new)
            else:
                names = ", ".join(lyr.name() for lyr in selected)
                self.iface.messageBar().pushMessage(
                    "Profile Plot", "Already in the list: {}".format(names),
                    Qgis.MessageLevel.Info, 3)
            return
        dlg = AddRasterDialog(self.session, set(), self)
        if not dlg.exec():
            return
        self.session.add_layers(dlg.selected_layers())
        new = []
        for path in dlg.files:
            lyr = QgsRasterLayer(path, os.path.splitext(os.path.basename(path))[0], "gdal")
            if lyr.isValid():
                new.append(lyr)
            else:
                self._message("Cannot open raster: {}".format(path), 1)
        if new:
            self.session.add_layers(new, owned=True)

    def _layers_dropped(self, project_layers, new_layers):
        if project_layers:
            self.session.add_layers(project_layers)
        if new_layers:
            self.session.add_layers(new_layers, owned=True)

    def _drag_enter(self, event):
        if mime_has_rasters(event.mimeData()):
            event.acceptProposedAction()
        else:
            event.ignore()

    def _drop(self, event):
        proj, new = layers_from_mime(event.mimeData())
        if proj or new:
            event.acceptProposedAction()
            self._layers_dropped(proj, new)

    def _on_rasters_changed(self):
        self._update_placeholder()
        self._on_profiles()

    # ------------------------------------------------------------------
    # profile updates
    # ------------------------------------------------------------------

    def _on_profiles(self):
        s = self.session
        series = []
        any_preview = False
        for e in s.rasters:
            if not e.visible:
                continue
            p = s.profiles.get(e.uid)
            if p is None:
                continue
            any_preview |= p.preview
            series.append(SeriesView(e.uid, e.name, e.color, p))
        status = "Preview from overview — refining…" if any_preview else ""
        self.plot.set_series(series, s.total_length() if s.has_line else 0.0, status)
        self.image_button.setEnabled(bool(series))
        self._update_placeholder()
        self._update_footer()
        if self.tabs.currentWidget() is self.table_panel:
            self._table_timer.start()

    def _update_placeholder(self):
        s = self.session
        if not s.rasters:
            text = "Add rasters with “Add raster” or drag layers here,\nthen press Draw line."
        elif not any(e.visible for e in s.rasters):
            text = "All rasters are hidden."
        elif not s.has_line:
            sc = self.shortcut_text()
            text = "Press Draw line{} and click on the map.\nRight-click to finish.".format(
                " ({})".format(sc) if sc else "")
        else:
            text = ""
        self.plot.set_placeholder(text)

    def _update_footer(self):
        s = self.session
        cu = " m" if self.plot.show_units else ""
        vu = (" " + self.plot.unit) if self.plot.show_units else ""
        length = s.total_length() if s.has_line else 0.0
        self.lbl_length.setText("Length  {}{}".format(_num(length), cu))
        info = s.grade()
        if info is None:
            self.lbl_dz.hide()
            self.lbl_slope.hide()
            return
        self.lbl_dz.show()
        self.lbl_slope.show()
        if info.grade is None:
            self.lbl_dz.setText("ΔZ  –")
            self.lbl_slope.setText("Average slope  unavailable" if s.has_line else
                                   "Average slope  –")
            return
        self.lbl_dz.setText("ΔZ  {}{}".format(_num(info.dz), vu))
        if self.slope_unit == "m/m":
            text = "Average slope  {} m/m".format(_num(info.grade / 100.0, 4))
        else:
            text = "Average slope  {}%".format(_num(info.grade))
        ratio = grade_ratio_text(info.grade)
        if ratio and ratio != "flat":
            text += "  ({})".format(ratio)
        if info.across_gap:
            text += "  · endpoint grade across gap, coverage {:.0f}%".format(
                100 * info.coverage)
        if info.preview:
            text += "  (preview)"
        self.lbl_slope.setText(text)

    def _update_actions(self):
        s = self.session
        self.act_export.setEnabled(s.finished and s.distinct_vertex_count() >= 2)

    def _refresh_table(self):
        if self.tabs.currentWidget() is not self.table_panel:
            return
        s = self.session
        table = s.table() if s.profiles else None
        self.table_panel.set_table(table, self.plot.show_units, self.plot.unit, s.is_final(),
                                   settings.x_title())

    # ------------------------------------------------------------------
    # actions
    # ------------------------------------------------------------------

    def current_inspect_mode(self):
        if self.act_measure.isChecked():
            return "measure"
        return "crosshair" if self.act_cross.isChecked() else "hover"

    def _on_inspect_action(self, _action=None):
        mode = self.current_inspect_mode()
        self.plot.set_mode(mode)
        if mode != "measure":           # Measure is a temporary tool, not remembered
            settings.set("inspectMode", mode)

    def _on_sampling(self, index):
        mode = self.sampling_combo.itemData(index)
        settings.set("samplingMode", mode)
        self.session.set_mode(mode)

    def export_line(self):
        s = self.session
        if not (s.finished and s.distinct_vertex_count() >= 2):
            return
        export_alignment(s.line_points, s.line_crs, s.fixed_length())

    def export_csv(self):
        s = self.session
        if not s.is_final():
            return
        table = s.table()
        if table.row_count == 0:
            return
        path = TablePanel.ask_path(self)
        if not path:
            return
        try:
            n = write_csv(path, table, self.plot.show_units, self.plot.unit,
                          x_title=settings.x_title())
        except OSError as exc:
            self._message("Cannot write {}: {}".format(path, exc), 2)
            return
        self.iface.messageBar().pushMessage(
            "Profile Plot", "Exported {:,} rows to {}".format(n, path), Qgis.MessageLevel.Success, 4)

    def clear_plot(self):
        """Right-click > Clear plot: forget the plotted line (map line,
        curves, table, markers, measurement); the rasters stay."""
        self.map_tool.drawing = False
        self.plot.clear_annotations()
        self.session.clear_line()
        self.plot.reset_view()
        if self.canvas_item is not None:
            self.canvas_item.clear()
        self._update_placeholder()
        self._refresh_table()

    def _on_table_copied(self, rows):
        self.iface.messageBar().pushMessage(
            "Profile Plot", "Copied {:,} row{} to the clipboard".format(rows, "" if rows == 1 else "s"),
            Qgis.MessageLevel.Info, 3)

    def open_settings(self):
        from .settings_dialog import SettingsDialog
        dlg = SettingsDialog(self)
        if dlg.exec():
            self._apply_settings()

    def _apply_settings(self):
        show = settings.show_units()
        unit = settings.unit_label()
        self.slope_unit = settings.slope_unit()
        self.plot.set_units(show, unit)
        self.plot.set_show_legend(settings.show_legend())
        self.plot.set_line_style(settings.line_style())
        self.plot.set_axis_titles(settings.x_title(), settings.y_title())
        self.plot.set_slope_unit(self.slope_unit)
        if self.canvas_item is not None:
            self.canvas_item.set_show_ab(settings.show_ab())
        self.raster_panel.set_show_units(show)
        self._update_footer()
        self._refresh_table()

    # ------------------------------------------------------------------
    # compact layout
    # ------------------------------------------------------------------

    def _on_rasters_toggled(self, shown):
        settings.set("rastersCollapsed", not shown)
        if shown and self.splitter.sizes()[0] == 0:
            self.splitter.setSizes([235, max(200, self.splitter.width() - 235)])
        self._set_compact(not shown)

    def _on_splitter_moved(self, *_):
        settings.set("splitter", self.splitter.saveState())
        collapsed = self.splitter.sizes()[0] == 0
        if collapsed != self._compact:
            self.act_rasters.blockSignals(True)
            self.act_rasters.setChecked(not collapsed)
            self.act_rasters.blockSignals(False)
            self._set_compact(collapsed)

    def _set_compact(self, compact):
        """Collapsed raster list: the slope selector moves beside the grade."""
        self._compact = compact
        self.raster_panel.setVisible(not compact)
        if compact:
            box = self.raster_panel.take_slope_box()
            box.setParent(self.footer)
            self.footer_slope_slot.addWidget(box)
            box.show()
        else:
            self.footer_slope_slot.removeWidget(self.raster_panel.slope_box)
            self.raster_panel.restore_slope_box()

    # ------------------------------------------------------------------
    # misc
    # ------------------------------------------------------------------

    def _message(self, text, level=0):
        levels = {0: Qgis.MessageLevel.Info, 1: Qgis.MessageLevel.Warning,
                  2: Qgis.MessageLevel.Critical}
        self.iface.messageBar().pushMessage("Profile Plot", text,
                                            levels.get(level, Qgis.MessageLevel.Info), 5)

    def _on_closed_state(self, closed):
        """Closing the dock resets the tool: nothing that was plotted is
        kept, so it reopens with an empty plot.  The raster list, slope
        layer and 3D options stay when "Keep the rasters" is on (the
        default) until the project is closed.  Settings are preferences
        and always stay."""
        if closed:
            self._reset(keep_rasters=settings.keep_rasters())
            if self.canvas_item is not None:
                self.canvas_item.setVisible(False)
            self.tabs.setCurrentIndex(0)
        elif self.canvas_item is not None:
            self.canvas_item.setVisible(True)

    def _on_project_cleared(self):
        """The project was closed (or another one is opening): the whole
        Profile Plot set-up goes, rasters included."""
        self._reset(keep_rasters=False)

    def _reset(self, keep_rasters):
        self._exit_tool()
        if self._surface is not None:
            self._surface.reset(keep_options=keep_rasters)
        self.map_tool.drawing = False
        self.act_snap.setChecked(False)
        if keep_rasters:
            self.session.clear_plot_keep_rasters()
        else:
            self.session.reset()
        self.plot.reset_view()
        self.plot.clear_annotations()
        if self.canvas_item is not None:
            self.canvas_item.clear()
        self._update_placeholder()
        self._refresh_table()

    def cleanup(self):
        """Called when the plugin unloads."""
        try:
            self._exit_tool()
        except Exception:
            _log.debug("Exiting map tool during cleanup failed", exc_info=True)
        if self._surface is not None:
            try:
                self._surface.shutdown()
            except Exception:
                _log.debug("Stopping 3D Plot during cleanup failed", exc_info=True)
            self._surface = None
        try:
            self.canvas.destinationCrsChanged.disconnect(self._sync_canvas_item)
        except (TypeError, RuntimeError):
            pass
        try:
            QgsProject.instance().cleared.disconnect(self._on_project_cleared)
        except (TypeError, RuntimeError):
            pass
        try:
            self.main_action.changed.disconnect(self._update_shortcut_tooltips)
        except (TypeError, RuntimeError):
            pass
        if self.canvas_item is not None:
            scene = self.canvas.scene()
            if scene is not None:
                scene.removeItem(self.canvas_item)
            self.canvas_item = None
        self.session.shutdown()
