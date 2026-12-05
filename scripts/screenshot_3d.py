"""Screenshots and timings of 3D Plot (headless QGIS + headless Chromium).

Uses the 10 km mock-up data (a 1 m LiDAR-style DEM and a 5 m flood
surface, built by mockup_10km.py if missing), reads a 3 km area around the
river into the 3D view, and saves the browser view and the 3D options
dialog.
Needs Node.js with the playwright package for the browser part.

Usage:  QT_QPA_PLATFORM=offscreen python3 scripts/screenshot_3d.py OUT_DIR
"""

import json
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "tests", "qgis"))
sys.path.insert(0, HERE)

import harness as H  # noqa: E402


def main():
    out = sys.argv[1]
    os.makedirs(out, exist_ok=True)
    app = H.app()
    from qgis.core import QgsPointXY, QgsProject, QgsRasterLayer, QgsRectangle
    import mockup_10km as M

    p_dem, p_wse = M.make_data(os.path.join(out, "data"))
    dem = QgsRasterLayer(p_dem, "LiDAR DEM 1 m", "gdal")
    wse = QgsRasterLayer(p_wse, "1% AEP WSE", "gdal")
    for lyr in (dem, wse):
        QgsProject.instance().addMapLayer(lyr)
    iface = H.FakeIface()
    H.setup_canvas(iface, QgsRectangle(M.OX, M.OY - M.HGT, M.OX + M.W, M.OY))
    from profile_plot import classFactory
    from profile_plot.ui import surface3d
    plugin = classFactory(iface)
    plugin.initGui()
    plugin.run()
    dock = plugin.dock
    dock.session.add_layers([dem, wse])
    dock.resize(1000, 340)
    dock.show()
    app.processEvents()

    # The 3D options dialog, as the first 3D Plot shows it (terrain picked)
    rasters = dock.session.rasters
    dlg = surface3d.OptionsDialog(rasters, rasters[0].uid, set(), dock, first_time=True)
    dlg.show()
    app.processEvents()
    dlg.grab().save(os.path.join(out, "3d_options.png"))
    dlg.reject()

    # An area around the river, read in the background, then the browser
    urls = []
    surface3d.open_url = lambda u: urls.append(u) or True
    dock._surface3d().terrain_uid = rasters[0].uid       # as set in 3D options
    dock.act_3d.trigger()
    corners = [(2300, 500), (5600, 650), (5700, 2150), (3900, 2350), (2200, 1900)]
    area = [QgsPointXY(M.OX + x, M.OY - y) for x, y in corners]
    t = time.perf_counter()
    dock._surface.exit_tool()
    dock._surface.plot_area(area, rasters)
    while not urls:
        app.processEvents()
        time.sleep(0.002)
    meta = json.loads(dock._surface.server._scene_json)
    print("read %d x %d grid (%.2f m cells), %d surfaces, in %.0f ms" % (
        meta["nx"], meta["ny"], max(meta["dx"], meta["dy"]), len(meta["surfaces"]),
        1000 * (time.perf_counter() - t)))
    check = os.path.join(HERE, "..", "tests", "browser", "check_viewer.js")
    p = subprocess.Popen(["node", check, urls[0], os.path.join(out, "3d_plot.png")],
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    while p.poll() is None:
        app.processEvents()
        time.sleep(0.002)
    result, err = p.communicate()
    print(result.strip() or err)
    plugin.unload()
    print("saved to", out)


if __name__ == "__main__":
    main()
