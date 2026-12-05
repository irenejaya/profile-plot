"""3D Plot in headless QGIS: the buttons, 3D options, the area tool,
the background read, the local server and (when Node + Playwright are
installed) the browser viewer itself.

Run with:  QT_QPA_PLATFORM=offscreen python3 -m pytest tests
"""

import json
import math
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

import numpy as np
import pytest

import harness as H
from osgeo import gdal
from qgis.core import QgsProject
from qgis.PyQt.QtCore import QEvent, Qt
from qgis.PyQt.QtGui import QKeyEvent

X0, Y0 = H.ORIGIN_X, H.ORIGIN_Y
BROWSER_CHECK = os.path.join(H.ROOT, "tests", "browser", "check_viewer.js")


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    app = H.app()
    from qgis.core import QgsSettings
    QgsSettings().remove("ProfilePlot")
    folder = str(tmp_path_factory.mktemp("rasters3d"))
    paths = H.make_creek_rasters(folder)
    QgsProject.instance().removeAllMapLayers()
    layers = H.load_layers(paths, ["LiDAR DEM", "1% AEP WSE", "5% AEP WSE"])
    iface = H.FakeIface()
    H.setup_canvas(iface)
    from profile_plot import classFactory
    plugin = classFactory(iface)
    plugin.initGui()
    yield {"app": app, "iface": iface, "plugin": plugin, "layers": layers,
           "folder": folder, "paths": paths}
    plugin.unload()
    QgsProject.instance().removeAllMapLayers()


@pytest.fixture
def browser_urls(monkeypatch):
    """Capture the URL 3D Plot would open in the web browser."""
    from profile_plot.ui import surface3d
    urls = []
    monkeypatch.setattr(surface3d, "open_url", lambda u: urls.append(u) or True)
    return urls


@pytest.fixture(autouse=True)
def no_dialogs(monkeypatch):
    """Fail (instead of hanging) if a dialog is shown modally; tests that
    expect one patch its class's exec."""
    from qgis.PyQt.QtWidgets import QDialog

    def boom(self):
        raise AssertionError("a dialog was shown: " + self.windowTitle())
    monkeypatch.setattr(QDialog, "exec", boom)


def _set_terrain(dock, index=0):
    """As if the terrain had been chosen in 3D options."""
    sur = dock._surface3d()
    sur.terrain_uid = dock.session.rasters[index].uid
    sur.hidden_uids = set()
    return sur


def _dock(env, layers=None):
    plugin = env["plugin"]
    plugin.run()
    dock = plugin.dock
    s = dock.session
    if layers is None:
        layers = env["layers"]
    if not s.rasters:
        s.add_layers(layers)
    env["app"].processEvents()
    return dock


def _key(tool, key):
    tool.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, key, Qt.KeyboardModifier.NoModifier))


def _draw_area(env, dock, pts, finish=True):
    tool = dock._surface.tool
    canvas = env["iface"].canvas
    for x, y in pts:
        H.mouse(tool, canvas, "move", x, y)
        H.mouse(tool, canvas, "press", x, y)
    if finish:
        H.mouse(tool, canvas, "press", pts[-1][0], pts[-1][1], Qt.MouseButton.RightButton)
    return tool


def _wait_for(cond, timeout=20.0):
    app = H.app()
    t0 = time.perf_counter()
    while time.perf_counter() - t0 < timeout:
        app.processEvents()
        if cond():
            return time.perf_counter() - t0
        time.sleep(0.002)
    raise TimeoutError("condition not met")


def _in_thread(fn):
    """Run a blocking client call while Qt's loop keeps serving."""
    box = {}

    def run():
        try:
            box["value"] = fn()
        except Exception as exc:      # noqa: BLE001
            box["error"] = exc
    t = threading.Thread(target=run)
    t.start()
    _wait_for(lambda: not t.is_alive())
    if "error" in box:
        raise box["error"]
    return box["value"]


def _http(url, method="GET", data=None):
    def call():
        req = urllib.request.Request(url, method=method, data=data)
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, dict(r.headers), r.read()
        except urllib.error.HTTPError as e:
            return e.code, dict(e.headers), e.read()
    return _in_thread(call)


def _scene(dock):
    srv = dock._surface.server
    return json.loads(srv._scene_json), srv._heights


def _inside(ring, x, y):
    inside = False
    n = len(ring)
    for i in range(n):
        x1, y1 = ring[i]
        x2, y2 = ring[(i + 1) % n]
        if (y1 > y) != (y2 > y) and x < x1 + (y - y1) * (x2 - x1) / (y2 - y1):
            inside = not inside
    return inside


def _gdal_value(path, x, y):
    ds = gdal.Open(path)
    gt = ds.GetGeoTransform()
    b = ds.GetRasterBand(1)
    c = int(math.floor((x - gt[0]) / gt[1]))
    r = int(math.floor((y - gt[3]) / gt[5]))
    if not (0 <= c < ds.RasterXSize and 0 <= r < ds.RasterYSize):
        return float("nan")
    v = float(b.ReadAsArray(c, r, 1, 1)[0, 0])
    nd = b.GetNoDataValue()
    return float("nan") if nd is not None and v == nd else v


# ---------------------------------------------------------------------------

def test_nothing_3d_is_loaded_until_used(env):
    dock = _dock(env)
    assert "profile_plot.ui.surface3d" not in sys.modules
    assert "profile_plot.core.surface" not in sys.modules
    assert dock._surface is None
    # "3D Plot" sits right after "Plot selected line", then the icon-only
    # "3D options"
    bar = dock.tabs.widget(0).layout().itemAt(0).layout()
    buttons = [bar.itemAt(i).widget() for i in range(bar.count())
               if bar.itemAt(i).widget() is not None
               and hasattr(bar.itemAt(i).widget(), "defaultAction")
               and bar.itemAt(i).widget().defaultAction() is not None]
    actions = [b.defaultAction() for b in buttons]
    i = actions.index(dock.act_select)
    assert actions[i + 1] is dock.act_3d and actions[i + 2] is dock.act_3d_options
    assert dock.act_3d.text() == "3D Plot" and dock.act_3d.iconText() == "Plot"
    assert not dock.act_3d.icon().isNull()
    opt = buttons[i + 2]
    assert opt.toolButtonStyle() == Qt.ToolButtonStyle.ToolButtonIconOnly
    assert not dock.act_3d_options.icon().isNull()
    assert opt.accessibleName() == "3D options"
    assert "terrain" in dock.act_3d_options.toolTip().lower()
    assert "profile_plot.ui.surface3d" not in sys.modules


def test_text_icon_sits_level():
    from profile_plot.ui import icons
    from qgis.PyQt.QtWidgets import QWidget
    w = QWidget()
    img = icons.text_icon("3D", w, 22, 18).pixmap(22, 18).toImage()
    rows = [y for y in range(img.height()) for x in range(img.width())
            if (img.pixel(x, y) >> 24) & 0xFF > 60]
    cols = [x for y in range(img.height()) for x in range(img.width())
            if (img.pixel(x, y) >> 24) & 0xFF > 60]
    assert rows and cols
    assert abs((min(rows) + max(rows)) / 2 - (img.height() - 1) / 2) <= 1.0
    assert abs((min(cols) + max(cols)) / 2 - (img.width() - 1) / 2) <= 1.0
    assert max(cols) - min(cols) <= 21


def test_options_dialog_picks_the_terrain(env):
    dock = _dock(env)
    from profile_plot.ui.surface3d import OptionsDialog
    rasters = dock.session.rasters
    a, b, c = (e.uid for e in rasters)
    dlg = OptionsDialog(rasters, None, set(), first_time=True)
    # nothing is chosen for the user: OK waits for a terrain
    assert dlg.terrain.currentText() == "Choose a raster\u2026"
    assert dlg.terrain_uid() is None and not dlg.ok.isEnabled()
    assert dlg.shown_uids() == []
    assert [dlg.terrain.itemText(i) for i in range(1, dlg.terrain.count())] == \
        [e.name for e in rasters]
    assert not any(dlg.list.item(i).isHidden() for i in range(3))
    dlg.terrain.setCurrentIndex(dlg.terrain.findData(a))
    assert dlg.terrain_uid() == a and dlg.ok.isEnabled()
    # the terrain is not offered again in the list of others
    shown = [dlg.list.item(i).text() for i in range(dlg.list.count())
             if not dlg.list.item(i).isHidden()]
    assert shown == ["1% AEP WSE", "5% AEP WSE"]
    assert dlg.shown_uids() == [a, b, c] and dlg.hidden_uids() == set()
    # pick a water surface as the terrain: the DEM moves into the list
    dlg.terrain.setCurrentIndex(dlg.terrain.findData(b))
    assert dlg.terrain_uid() == b
    assert dlg.list.item(1).isHidden() and not dlg.list.item(0).isHidden()
    assert dlg.shown_uids() == [b, a, c]
    dlg.list.item(2).setCheckState(Qt.CheckState.Unchecked)
    assert dlg.hidden_uids() == {c} and dlg.shown_uids() == [b, a]
    dlg.list.item(2).setCheckState(Qt.CheckState.Checked)
    # the starting state comes from the saved options (no "Choose" entry then)
    dlg = OptionsDialog(rasters, c, {a})
    assert dlg.terrain_uid() == c and dlg.hidden_uids() == {a}
    assert dlg.shown_uids() == [c, b] and dlg.terrain.count() == 3
    # only one raster: just the terrain, and a note instead of the list
    dlg = OptionsDialog(rasters[:1], a, set())
    dlg.show()
    assert dlg.terrain_uid() == a and dlg.shown_uids() == [a]
    assert dlg.list.isHidden() and not dlg.empty.isHidden()
    dlg.close()


def test_first_3d_plot_asks_for_the_terrain(env, browser_urls, monkeypatch):
    """Nothing is set up automatically: the first 3D Plot opens 3D options;
    Cancel draws nothing; OK goes on to drawing the area."""
    from profile_plot.ui import surface3d
    dock = _dock(env)
    canvas = env["iface"].canvas
    sur = dock._surface3d()
    sur.terrain_uid, sur.hidden_uids = None, set()
    assert not sur.configured() and sur.plot_entries() == []
    shown = []

    def cancel(self):
        shown.append((self.terrain_uid(), self.ok.isEnabled()))
        return 0
    monkeypatch.setattr(surface3d.OptionsDialog, "exec", cancel)
    before = canvas.mapTool()
    dock.act_3d.trigger()
    assert shown == [(None, False)]
    assert canvas.mapTool() is before and not dock.act_3d.isChecked()
    assert sur.terrain_uid is None

    def accept(self):
        self.terrain.setCurrentIndex(self.terrain.findData(dock.session.rasters[0].uid))
        return 1
    monkeypatch.setattr(surface3d.OptionsDialog, "exec", accept)
    dock.act_3d.trigger()
    assert sur.configured() and canvas.mapTool() is sur.tool and dock.act_3d.isChecked()
    sur.exit_tool()
    # from now on, straight to drawing
    monkeypatch.setattr(surface3d.OptionsDialog, "exec", cancel)
    dock.act_3d.trigger()
    assert canvas.mapTool() is sur.tool and len(shown) == 1
    sur.exit_tool()
    # the terrain raster removed: the next 3D Plot asks again
    sur.terrain_uid = "gone"
    assert not sur.configured() and sur.plot_entries() == []
    dock.act_3d.trigger()
    assert len(shown) == 2 and canvas.mapTool() is not sur.tool
    _set_terrain(dock)


def test_options_are_used_for_every_area(env, browser_urls, monkeypatch):
    """3D options: set the terrain once, then 3D Plot goes straight to
    drawing and always reads the terrain first, the other rasters after."""
    from profile_plot.ui import surface3d
    dock = _dock(env)
    rasters = dock.session.rasters
    a, b, c = (e.uid for e in rasters)

    def accept(self):
        self.terrain.setCurrentIndex(self.terrain.findData(b))
        self.list.item(2).setCheckState(Qt.CheckState.Unchecked)       # 5% AEP WSE
        return 1
    monkeypatch.setattr(surface3d.OptionsDialog, "exec", accept)
    dock.act_3d_options.trigger()
    sur = dock._surface
    assert sur.terrain_uid == b and sur.hidden_uids == {c}
    assert [e.name for e in sur.plot_entries()] == ["1% AEP WSE", "LiDAR DEM"]
    # cancelling the dialog keeps the earlier choice
    monkeypatch.setattr(surface3d.OptionsDialog, "exec", lambda self: 0)
    dock.act_3d_options.trigger()
    assert sur.terrain_uid == b and sur.hidden_uids == {c}
    # 3D Plot opens no dialog, it goes straight to the area
    monkeypatch.setattr(surface3d.OptionsDialog, "exec",
                        lambda self: pytest.fail("a dialog was shown"))
    dock.act_3d.trigger()
    assert env["iface"].canvas.mapTool() is sur.tool
    assert "Terrain: 1% AEP WSE, plus 1 other raster." in env["iface"].messages[-1]
    for k in range(2):                                       # two areas, same options
        browser_urls.clear()
        if k:
            dock.act_3d.trigger()
        _draw_area(env, dock, [(X0 + 5, Y0 - 5), (X0 + 60 + 10 * k, Y0 - 5),
                               (X0 + 60, Y0 - 35)])
        _wait_for(lambda: browser_urls)
        meta, _ = _scene(dock)
        assert [s["name"] for s in meta["surfaces"]] == ["1% AEP WSE", "LiDAR DEM"]
    # a raster added later is shown (it was never unticked)
    dock.session.remove_entry(c)
    assert [e.name for e in sur.plot_entries()] == ["1% AEP WSE", "LiDAR DEM"]
    dock.session.add_layers([env["layers"][2]])
    assert [e.name for e in sur.plot_entries()] == ["1% AEP WSE", "LiDAR DEM", "5% AEP WSE"]
    # the terrain raster removed from the list: nothing until it is set again
    dock.session.remove_entry(b)
    assert not sur.configured() and sur.plot_entries() == []
    dock.session.add_layers([env["layers"][1]])
    names = [e.name for e in dock.session.rasters]
    for lyr in env["layers"]:                                # back to the usual order
        dock.session.move_entry(next(e.uid for e in dock.session.rasters
                                     if e.layer is lyr), len(dock.session.rasters))
    assert sorted(names) == sorted(e.name for e in dock.session.rasters)
    assert [e.name for e in dock.session.rasters] == ["LiDAR DEM", "1% AEP WSE", "5% AEP WSE"]
    _set_terrain(dock)


def test_options_without_rasters_shows_a_hint(env):
    plugin = env["plugin"]
    plugin.run()
    dock = plugin.dock
    dock.session.reset()
    env["iface"].bar.clearWidgets()
    n = len(env["iface"].messages)
    dock.act_3d_options.trigger()
    assert "Add a raster first" in env["iface"].messages[n]


def test_3d_flow_reads_inside_the_area_and_serves_it(env, browser_urls):
    dock = _dock(env)
    _set_terrain(dock)
    canvas = env["iface"].canvas
    canvas.unsetMapTool(canvas.mapTool()) if canvas.mapTool() else None
    dock.act_3d.trigger()
    sur = dock._surface
    assert "profile_plot.ui.surface3d" in sys.modules
    assert canvas.mapTool() is sur.tool and dock.act_3d.isChecked()
    # concave area; Backspace removes the extra corner; too few corners waits
    ring = [(X0 + 5, Y0 - 5), (X0 + 95, Y0 - 8), (X0 + 90, Y0 - 38),
            (X0 + 50, Y0 - 20), (X0 + 8, Y0 - 36)]
    tool = _draw_area(env, dock, ring[:2], finish=False)
    H.mouse(tool, canvas, "press", X0 + 10, Y0 - 10, Qt.MouseButton.RightButton)
    assert canvas.mapTool() is tool                       # only 2 corners: keep drawing
    assert "at least three corners" in env["iface"].messages[-1]
    for x, y in ring[2:]:
        H.mouse(tool, canvas, "press", x, y)
    H.mouse(tool, canvas, "press", X0 + 70, Y0 - 40)      # a mistake...
    _key(tool, Qt.Key.Key_Backspace)                      # ...undone
    assert len(tool.points) == 5
    H.mouse(tool, canvas, "press", X0 + 8, Y0 - 36, Qt.MouseButton.RightButton)
    assert canvas.mapTool() is not tool and not dock.act_3d.isChecked()
    _wait_for(lambda: browser_urls)
    meta, data = _scene(dock)
    assert [s["name"] for s in meta["surfaces"]] == ["LiDAR DEM", "1% AEP WSE", "5% AEP WSE"]
    assert meta["surfaces"][1]["color"] == dock.session.rasters[1].color.name()
    nx, ny = meta["nx"], meta["ny"]
    assert nx * ny <= 300_000 * 1.01
    h = np.frombuffer(data, dtype="<f4").reshape(3, ny, nx)
    ox, oy, oz = meta["origin"]
    assert oz == math.floor(np.nanmin(h))
    # the clicked corners snap to screen pixels: use the tool's real corners
    corners = [(p.x(), p.y()) for p in sur.last_area]
    rng = np.random.default_rng(3)
    checked = 0
    for r, c in zip(rng.integers(0, ny, 400), rng.integers(0, nx, 400)):
        x = ox + meta["x0"] + c * meta["dx"]
        y = oy + meta["y0"] - r * meta["dy"]
        inside = _inside(corners, x, y)
        if abs(x - X0 - 50) > 49.9 or not inside:
            if not inside:
                assert np.isnan(h[:, r, c]).all()
            continue
        dem = _gdal_value(env["paths"][0], x, y)
        assert h[0, r, c] == pytest.approx(dem, abs=1e-4)
        checked += 1
    assert checked > 100
    # the server: page, data, safety
    url = browser_urls[-1]
    base = url.rsplit("/", 1)[0]
    status, headers, body = _http(url)
    assert status == 200 and b"importmap" in body
    assert headers["Cache-Control"] == "no-store"
    assert headers["X-Content-Type-Options"] == "nosniff"
    assert url.startswith("http://127.0.0.1:")
    assert _http(base + "/scene.json")[2] == dock._surface.server._scene_json
    status, _, body = _http(base + "/heights.bin")
    assert status == 200 and body == data
    status, headers, body = _http(base + "/lib/three/three.module.js", method="HEAD")
    assert status == 200 and body == b"" and int(headers["Content-Length"]) > 100_000
    port = url.split(":")[2].split("/")[0]
    assert _http("http://127.0.0.1:{}/wrongtoken/index.html".format(port))[0] == 404
    assert _http(base + "/../metadata.txt")[0] == 404
    assert _http(base + "/%2e%2e/metadata.txt")[0] == 404
    assert _http(base + "/scene.json", method="POST", data=b"x")[0] == 405

    def huge():
        s = socket.create_connection(("127.0.0.1", int(port)), timeout=10)
        s.sendall(b"GET /" + b"a" * 20000 + b" HTTP/1.1\r\n")
        reply = s.recv(100)
        s.close()
        return reply
    assert _in_thread(huge).startswith(b"HTTP/1.1 431")


def test_other_crs_partly_outside_and_nodata(env, browser_urls, tmp_path):
    """A DEM in geographic coordinates (the grid is then in the map's metric
    CRS), an area partly outside it and a no-data hole."""
    from qgis.core import QgsRasterLayer
    src = env["paths"][0]
    holed = str(tmp_path / "dem_hole.tif")
    ds = gdal.Translate(holed, src)
    b = ds.GetRasterBand(1)
    arr = b.ReadAsArray()
    b.SetNoDataValue(-9999.0)
    arr[100:200, 300:400] = -9999.0                       # 10 m x 10 m hole
    b.WriteArray(arr)
    gt = ds.GetGeoTransform()
    ds = None
    geo = str(tmp_path / "dem_geo.tif")
    gdal.Warp(geo, holed, dstSRS="EPSG:4326", srcNodata=-9999.0, dstNodata=-9999.0,
              resampleAlg="near")
    lyr = QgsRasterLayer(geo, "DEM lat/lon", "gdal")
    assert lyr.isValid() and lyr.crs().isGeographic()
    QgsProject.instance().addMapLayer(lyr)
    plugin = env["plugin"]
    plugin.run()
    dock = plugin.dock
    dock.session.reset()
    dock.session.add_layers([lyr])
    _set_terrain(dock)
    dock.act_3d.trigger()
    # from 20 m west of the DEM (outside) to the middle, around the hole
    hole_x = gt[0] + 350 * gt[1]
    hole_y = gt[3] + 150 * gt[5]
    ring = [(X0 - 20, Y0 - 2), (hole_x + 15, Y0 - 2), (hole_x + 15, Y0 - 40), (X0 - 20, Y0 - 40)]
    _draw_area(env, dock, ring)
    _wait_for(lambda: browser_urls)
    meta, data = _scene(dock)
    nx, ny = meta["nx"], meta["ny"]
    h = np.frombuffer(data, dtype="<f4").reshape(ny, nx)
    ox, oy, oz = meta["origin"]
    xs = ox + meta["x0"] + np.arange(nx) * meta["dx"]
    ys = oy + meta["y0"] - np.arange(ny) * meta["dy"]
    # the grid is in the map's projected CRS (metres), not degrees
    assert abs(ox - X0) < 200 and abs(oy - Y0) < 200
    assert meta["dx"] < 1.0
    # the area starts 20 m west of the DEM, the grid only at the DEM's edge
    west_edge = ox + meta["x0"] - meta["dx"] / 2
    assert X0 - 1.0 < west_edge < X0 + 0.5
    assert np.isnan(h[:, xs < X0]).all()
    # the hole is empty, around it there is ground matching the source DEM
    hc = np.argmin(np.abs(xs - hole_x))
    hr = np.argmin(np.abs(ys - hole_y))
    assert np.isnan(h[hr, hc])
    inner = (xs > X0 + 3) & (xs < hole_x - 8)
    vals = h[:, inner]
    assert np.isfinite(vals).mean() > 0.95
    r, c = ny // 2, int(np.nonzero(inner)[0][5])
    assert h[r, c] == pytest.approx(_gdal_value(src, xs[c], ys[r]), abs=0.15)
    dock.session.reset()
    QgsProject.instance().removeMapLayer(lyr.id())


def test_esc_cancels_and_restores_the_previous_tool(env, browser_urls):
    dock = _dock(env)
    _set_terrain(dock)
    canvas = env["iface"].canvas
    dock.start_drawing()                                  # Draw line is active
    assert canvas.mapTool() is dock.map_tool
    dock.act_3d.trigger()
    tool = dock._surface.tool
    assert canvas.mapTool() is tool
    _draw_area(env, dock, [(X0 + 10, Y0 - 10), (X0 + 40, Y0 - 10)], finish=False)
    _key(tool, Qt.Key.Key_Escape)
    assert canvas.mapTool() is dock.map_tool              # back to drawing profiles
    assert tool.points == [] and not dock.act_3d.isChecked()
    # clicking the button again while drawing the area also stops it
    dock.act_3d.trigger()
    assert canvas.mapTool() is tool
    dock.act_3d.trigger()
    assert canvas.mapTool() is dock.map_tool
    dock._exit_tool()
    assert not browser_urls


def test_no_rasters_shows_a_hint(env):
    plugin = env["plugin"]
    plugin.run()
    dock = plugin.dock
    dock.session.reset()
    env["iface"].bar.clearWidgets()          # the bar skips a repeat of the shown message
    n = len(env["iface"].messages)
    dock.act_3d.trigger()
    assert not dock.act_3d.isChecked()
    assert "Add a raster first" in env["iface"].messages[n]


def test_closing_the_dock_drops_a_read_in_progress(env, browser_urls):
    """Closing the dock stops a read; the rasters and 3D options stay (Keep
    the rasters, the default) until the project is closed."""
    dock = _dock(env)
    terrain = _set_terrain(dock, 1).terrain_uid
    dock.act_3d.trigger()
    _draw_area(env, dock, [(X0 + 5, Y0 - 5), (X0 + 95, Y0 - 5), (X0 + 95, Y0 - 38)])
    sur = dock._surface
    assert sur.task is not None or browser_urls
    dock.close()
    env["app"].processEvents()
    assert not dock._surface.server or not dock._surface.server.is_listening()
    time.sleep(0.3)
    env["app"].processEvents()
    assert not browser_urls                    # the result was ignored
    assert sur.task is None and sur.terrain_uid == terrain and sur.configured()
    env["plugin"].run()
    # closing the project drops them
    QgsProject.instance().cleared.emit()
    assert sur.terrain_uid is None and not dock.session.rasters
    # with "Keep the rasters" off, closing the dock drops them too
    from profile_plot.core import settings
    settings.set("keepRasters", False)
    try:
        dock = _dock(env)
        _set_terrain(dock)
        dock.close()
        env["app"].processEvents()
        assert sur.terrain_uid is None and not dock.session.rasters
    finally:
        settings.set("keepRasters", True)
    env["plugin"].run()


@pytest.mark.skipif(shutil.which("node") is None, reason="needs Node.js")
def test_browser_viewer_draws_and_zooms_to_extent(env, browser_urls, tmp_path):
    """The real page in headless Chromium (software WebGL): it loads, the
    overlay clears, no console errors, and zoom to full extent keeps every
    corner of the surface on screen."""
    probe = subprocess.run(["node", "-e", "require('playwright')"], capture_output=True)
    if probe.returncode != 0:
        pytest.skip("needs the playwright Node package")
    dock = _dock(env)
    _set_terrain(dock)
    long_name = "BacchusMarsh_LiDAR_Merged_2017_2025_with_a_very_long_name_v2"
    old_name = env["layers"][0].name()
    env["layers"][0].setName(long_name)
    dock.act_3d.trigger()
    _draw_area(env, dock, [(X0 + 5, Y0 - 5), (X0 + 95, Y0 - 8), (X0 + 90, Y0 - 38),
                           (X0 + 50, Y0 - 20), (X0 + 8, Y0 - 36)])
    _wait_for(lambda: browser_urls)
    env["layers"][0].setName(old_name)
    p = subprocess.Popen(["node", BROWSER_CHECK, browser_urls[-1], str(tmp_path / "v.png")],
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    _wait_for(lambda: p.poll() is not None, timeout=90)
    out, err = p.communicate()
    result = json.loads(out.strip().splitlines()[-1])
    assert result["ok"], (result, err)
    assert result["errors"] == []
    assert result["overlay"] is None
    assert [s["name"] for s in result["surfaces"]] == [long_name, "1% AEP WSE", "5% AEP WSE"]
    # long names are shown in full, wrapped, and the panel does not scroll sideways
    assert result["panelNames"] == [long_name, "1% AEP WSE", "5% AEP WSE"]
    assert not result["panelScrollsSideways"]
    assert result["panelHeading"] == "3D Plot"
    assert result["surfaces"][0]["ground"] and result["surfaces"][0]["triangles"] > 1000
    assert result["startOnScreen"] and result["homeOnScreen"] and result["dblclickOnScreen"]
    assert not result["zoomedOnScreen"]        # it really had zoomed in before Home
    assert result["startExag"] == 4.5 and result["startExagText"] == "4.5×"
    assert result["exag"] == 6
    assert (tmp_path / "v.png").stat().st_size > 10_000
