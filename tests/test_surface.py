"""Unit tests for the 3D Plot surface reader (core/surface.py) with fake
providers: grid maths, the polygon mask, no-data, packing.

Run with:  python3 -m pytest tests   (QGIS is not required)
"""

import math
import os
import sys

import numpy as np
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from core import surface  # noqa: E402
from core.surface import SurfaceError, SurfaceSource  # noqa: E402


# ---------------------------------------------------------------------------
# fakes
# ---------------------------------------------------------------------------

class FakeBlock:
    """Stub with the QgsRasterBlock calls the reader uses (cell by cell)."""

    def __init__(self, values, nodata=None):
        self.values = values
        self.nodata = nodata

    def isValid(self):
        return True

    def isNoData(self, r, c):
        v = self.values[r, c]
        return (self.nodata is not None and v == self.nodata) or not math.isfinite(v)

    def value(self, r, c):
        return float(self.values[r, c])


class FakeProvider:
    """Samples ``fn(x, y)`` at the centre of each requested cell, like a
    resampled ``block()`` read.  Remembers the requests."""

    def __init__(self, fn, nodata=None, valid=True):
        self.fn = fn
        self.nodata = nodata
        self.valid = valid
        self.calls = []

    def block(self, band, rect, nx, ny):
        self.calls.append((band, rect, nx, ny))
        if not self.valid:
            return None
        xmin, ymin, xmax, ymax = rect
        dx, dy = (xmax - xmin) / nx, (ymax - ymin) / ny
        xs = xmin + (np.arange(nx) + 0.5) * dx
        ys = ymax - (np.arange(ny) + 0.5) * dy
        xx, yy = np.meshgrid(xs, ys)
        return FakeBlock(self.fn(xx, yy).astype(np.float64), self.nodata)


def rect(xmin, ymin, xmax, ymax):
    return (xmin, ymin, xmax, ymax)


def plane(xx, yy):
    return 100.0 + 0.01 * (xx % 10000) - 0.02 * (yy % 10000)


def inside_brute(ring, x, y):
    """Even-odd point in polygon, one point at a time (the slow reference)."""
    n = len(ring)
    inside = False
    for i in range(n):
        x1, y1 = ring[i]
        x2, y2 = ring[(i + 1) % n]
        if (y1 > y) != (y2 > y):
            if x < x1 + (y - y1) * (x2 - x1) / (y2 - y1):
                inside = not inside
    return inside


def read(sources, ring, **kw):
    return surface.read_surfaces(sources, [ring], make_rect=rect, **kw)


# ---------------------------------------------------------------------------
# grid maths
# ---------------------------------------------------------------------------

def test_grid_capped_by_points_not_resolution():
    # 5 km x 2 km over a 1 m DEM: 10 M native cells, resampled to <= 300k
    nx, ny, dx, dy = surface.grid_shape(5000.0, 2000.0, 1.0)
    assert nx * ny <= surface.MAX_POINTS * 1.01
    assert nx * ny > surface.MAX_POINTS * 0.98
    assert dx == pytest.approx(5000.0 / nx) and dy == pytest.approx(2000.0 / ny)
    assert dx == pytest.approx(dy, rel=0.01)       # square-ish cells


def test_grid_never_finer_than_the_raster():
    nx, ny, dx, dy = surface.grid_shape(40.0, 20.0, 2.0)
    assert (nx, ny) == (20, 10)
    assert dx == pytest.approx(2.0) and dy == pytest.approx(2.0)
    nx, ny, _, _ = surface.grid_shape(1.0, 0.5, 2.0)
    assert (nx, ny) == (2, 2)                        # at least 2 x 2


# ---------------------------------------------------------------------------
# polygon mask
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("ring", [
    # concave U shape
    [(0, 0), (10, 0), (10, 10), (7, 10), (7, 3), (3, 3), (3, 10), (0, 10)],
    # star (self-touching spikes, concave)
    [(5, 0), (6.5, 3.5), (10, 4), (7.3, 6.5), (8, 10), (5, 8), (2, 10), (2.7, 6.5),
     (0, 4), (3.5, 3.5)],
    # triangle with a vertex exactly on a row centre line
    [(0.3, 0.25), (9.7, 5.25), (0.3, 9.75)],
])
def test_mask_matches_point_in_polygon(ring):
    nx, ny, dx, dy = 37, 29, 10.0 / 37, 10.0 / 29
    mask = surface.polygon_mask([ring], 0.0, 10.0, dx, dy, nx, ny)
    for r in range(ny):
        for c in range(nx):
            x = (c + 0.5) * dx
            y = 10.0 - (r + 0.5) * dy
            assert mask[r, c] == inside_brute(ring, x, y), (r, c)


def test_mask_with_hole_and_polygon_beyond_grid():
    outer = [(-5, -5), (15, -5), (15, 15), (-5, 15)]      # bigger than the grid
    hole = [(3, 3), (7, 3), (7, 7), (3, 7)]
    mask = surface.polygon_mask([outer, hole], 0.0, 10.0, 1.0, 1.0, 10, 10)
    assert mask.sum() == 100 - 16
    assert not mask[3:7, 3:7].any()


# ---------------------------------------------------------------------------
# read_surfaces
# ---------------------------------------------------------------------------

def test_read_one_surface_inside_polygon():
    ring = [(1000, 6250000), (1100, 6250000), (1100, 6250080), (1050, 6250030),
            (1000, 6250080)]                               # concave
    prov = FakeProvider(plane)
    src = SurfaceSource("DEM", "#8b5a2b", prov, 1, (0, 6249000, 5000, 6251000), 1.0)
    meta, data = read([src], ring, title="t")
    nx, ny = meta["nx"], meta["ny"]
    assert (nx, ny) == (100, 80)                            # native 1 m, small area
    band, r, bx, by = prov.calls[0]
    assert band == 1 and (bx, by) == (nx, ny)
    assert r == (1000, 6250000, 1100, 6250080)               # bbox, once
    assert len(prov.calls) == 1
    h = np.frombuffer(data, dtype="<f4").reshape(ny, nx)
    ox, oy, oz = meta["origin"]
    assert (ox, oy) == (1050.0, 6250040.0)
    assert oz == math.floor(np.nanmin(h))
    # positions relative to the origin are small (float32 safe)
    assert abs(meta["x0"]) < 100 and abs(meta["y0"]) < 100
    assert meta["x0"] == pytest.approx(1000 + 0.5 - ox)
    assert meta["y0"] == pytest.approx(6250080 - 0.5 - oy)
    # the notch of the concave polygon is NaN, the rest the plane
    for (r_, c_) in [(10, 50), (79, 10), (79, 90), (5, 5)]:
        x = ox + meta["x0"] + c_ * meta["dx"]
        y = oy + meta["y0"] - r_ * meta["dy"]
        expect = inside_brute(ring, x, y)
        assert np.isfinite(h[r_, c_]) == expect
        if expect:
            assert h[r_, c_] == pytest.approx(plane(x, y), abs=1e-3)
    s = meta["surfaces"][0]
    assert s["name"] == "DEM" and s["color"] == "#8b5a2b"
    assert s["cells"] == int(np.isfinite(h).sum()) == meta["inside"]


def test_polygon_partly_outside_the_raster():
    prov = FakeProvider(plane)
    src = SurfaceSource("DEM", "#000", prov, 1, (0, 0, 100, 100), 1.0)
    meta, data = read([src], [(50, 50), (150, 50), (150, 150), (50, 150)])
    _, r, nx, ny = prov.calls[0]
    assert r == (50, 50, 100, 100)                           # clipped to the raster
    assert (nx, ny) == (50, 50)
    assert meta["inside"] == 2500


def test_area_outside_or_too_small():
    src = SurfaceSource("DEM", "#000", FakeProvider(plane), 1, (0, 0, 100, 100), 1.0)
    with pytest.raises(SurfaceError, match="outside"):
        read([src], [(200, 200), (300, 200), (300, 300)])
    with pytest.raises(SurfaceError, match="too small or too thin"):
        read([src], [(10, 10), (50, 10), (90, 10)])           # flat: all in a row
    with pytest.raises(SurfaceError, match="too small or too thin"):
        sq = [(10, 10), (90, 10), (90, 90), (10, 90)]
        surface.read_surfaces([src], [sq, sq], make_rect=rect)   # hole = outline
    with pytest.raises(SurfaceError, match="three corners"):
        read([src], [(10, 10), (90, 10)])


def test_nodata_and_values_are_nan():
    def fn(xx, yy):
        v = plane(xx, yy)
        v[xx < 30] = -9999.0                   # a no-data strip
        return v
    src = SurfaceSource("DEM", "#000", FakeProvider(fn, nodata=-9999.0), 1, (0, 0, 100, 100), 1.0)
    meta, data = read([src], [(0, 0), (100, 0), (100, 100), (0, 100)])
    h = np.frombuffer(data, dtype="<f4").reshape(meta["ny"], meta["nx"])
    assert np.isnan(h[:, :30]).all() and np.isfinite(h[:, 30:]).all()
    assert meta["surfaces"][0]["low"] > 0                  # -9999 never counts


def test_several_surfaces_share_one_grid():
    dem = FakeProvider(plane)
    wse = FakeProvider(lambda xx, yy: np.where(xx > 60, 101.0, np.nan))   # wet on the right
    dry = FakeProvider(lambda xx, yy: np.full(xx.shape, np.nan))
    srcs = [SurfaceSource("DEM", "#8b5a2b", dem, 1, (0, 0, 100, 100), 1.0),
            SurfaceSource("WSE", "#1f45e0", wse, 2, (0, 0, 100, 100), 5.0),
            SurfaceSource("Dry", "#00ff00", dry, 1, (0, 0, 100, 100), 5.0)]
    meta, data = read(srcs, [(0, 0), (100, 0), (100, 100), (0, 100)])
    assert [s["name"] for s in meta["surfaces"]] == ["DEM", "WSE"]
    assert meta["notes"] == ["Dry: no data inside the area."]
    assert len(data) == 2 * meta["nx"] * meta["ny"] * 4
    assert dem.calls[0][2:] == wse.calls[0][2:]             # same nx, ny
    assert wse.calls[0][0] == 2                             # its own band
    assert (meta["nx"], meta["ny"]) == (100, 100)           # finest cell wins


def test_unreadable_everything_raises():
    src = SurfaceSource("DEM", "#000", FakeProvider(plane, valid=False), 1, (0, 0, 10, 10), 1.0)
    with pytest.raises(SurfaceError, match="could not be read"):
        read([src], [(0, 0), (10, 0), (10, 10)])


def test_cancel_and_progress():
    src = SurfaceSource("DEM", "#000", FakeProvider(plane), 1, (0, 0, 100, 100), 1.0)
    ring = [(0, 0), (100, 0), (100, 100)]
    assert read([src], ring, is_canceled=lambda: True) is None
    seen = []
    read([src], ring, progress=seen.append)
    assert seen[-1] == 100 and seen == sorted(seen)


def test_heights_are_little_endian_float32():
    src = SurfaceSource("DEM", "#000", FakeProvider(lambda xx, yy: np.full(xx.shape, 12.5)),
                        1, (0, 0, 4, 4), 1.0)
    meta, data = read([src], [(0, 0), (4, 0), (4, 4), (0, 4)])
    assert data[:4] == np.float32(12.5).astype("<f4").tobytes()
    assert meta["origin"][2] == 12.0


def test_numpy_fast_path_matches_cell_reads():
    """With a real QgsRasterBlock the data is taken in one numpy step;
    it must equal reading cell by cell, no-data included."""
    qgis_core = pytest.importorskip("qgis.core")
    Qgis, QgsRasterBlock = qgis_core.Qgis, qgis_core.QgsRasterBlock
    vals = np.arange(12, dtype=np.float32).reshape(3, 4) + 0.25
    vals[1, 2] = -9999.0
    for dt, npt in ((Qgis.DataType.Float32, np.float32), (Qgis.DataType.Int16, np.int16),
                    (Qgis.DataType.Float64, np.float64)):
        block = QgsRasterBlock(dt, 4, 3)
        block.setNoDataValue(-9999.0)
        for r in range(3):
            for c in range(4):
                block.setValue(r, c, float(vals[r, c]))
        fast = surface.block_to_array(block, 4, 3)
        slow = np.array([[np.nan if block.isNoData(r, c) else block.value(r, c)
                          for c in range(4)] for r in range(3)], dtype=np.float32)
        np.testing.assert_array_equal(fast, slow)
        assert np.isnan(fast[1, 2])
        assert fast.dtype == np.float32
    # no no-data value at all: values pass straight through
    block = QgsRasterBlock(Qgis.DataType.Byte, 2, 2)
    for r in range(2):
        for c in range(2):
            block.setValue(r, c, r * 2 + c)
    np.testing.assert_array_equal(surface.block_to_array(block, 2, 2), [[0, 1], [2, 3]])


# ---------------------------------------------------------------------------
# the QGIS map laid on the ground (Map)
# ---------------------------------------------------------------------------

def _mesh_extent(grid):
    west, north = grid["x0"], grid["y0"]
    return (west, north - (grid["ny"] - 1) * grid["dy"],
            west + (grid["nx"] - 1) * grid["dx"], north)


@pytest.mark.parametrize("grid", [
    {"nx": 50, "ny": 40, "dx": 1.0, "dy": 1.0, "x0": 1000.5, "y0": 6250079.5},
    {"nx": 548, "ny": 548, "dx": 18.25, "dy": 18.25, "x0": 320000.0, "y0": 5810000.0},
    {"nx": 731, "ny": 410, "dx": 1.37, "dy": 1.37, "x0": 467300.7, "y0": 6946239.3},
    {"nx": 3, "ny": 900, "dx": 0.5, "dy": 0.5, "x0": 0.25, "y0": 449.75},
    {"nx": 1, "ny": 1, "dx": 1.0, "dy": 1.0, "x0": 10.0, "y0": 20.0},
])
def test_map_image_covers_the_mesh_with_square_pixels(grid):
    (xmin, ymin, xmax, ymax), w, h = surface.map_image_layout(grid)
    west, south, east, north = _mesh_extent(grid)
    px, py = (xmax - xmin) / w, (ymax - ymin) / h
    assert px == pytest.approx(py, rel=1e-9)                       # square pixels
    assert max(w, h) <= surface.MAP_MAX_PIXELS
    assert px >= surface.MAP_MIN_PIXEL - 1e-12
    # covers the mesh, overhanging it by under a pixel on every side
    for over in (west - xmin, xmax - east, south - ymin, ymax - north):
        assert -1e-6 <= over < px
    assert (xmin + xmax) / 2 == pytest.approx((west + east) / 2)
    assert (ymin + ymax) / 2 == pytest.approx((south + north) / 2)


def test_map_image_sizes():
    # 50 x 40 cells of 1 m: 49 x 39 m between the first and last centres,
    # at the finest 0.1 m per pixel
    grid = {"nx": 50, "ny": 40, "dx": 1.0, "dy": 1.0, "x0": 0.5, "y0": 39.5}
    (xmin, ymin, xmax, ymax), w, h = surface.map_image_layout(grid)
    assert (w, h) == (490, 390)
    assert (xmax - xmin) / w == pytest.approx(0.1)
    # a large area reaches the 4096 pixel cap on its long side
    grid = {"nx": 548, "ny": 300, "dx": 18.25, "dy": 18.25, "x0": 0.0, "y0": 0.0}
    _, w, h = surface.map_image_layout(grid)
    assert w == surface.MAP_MAX_PIXELS and h < w
    # about 0.25 m per pixel for 1 km across, 2.5 m for 10 km
    for span, pixel in ((1000.0, 1000.0 / 4096), (10000.0, 10000.0 / 4096)):
        grid = {"nx": 501, "ny": 501, "dx": span / 500, "dy": span / 500, "x0": 0.0, "y0": 0.0}
        (xmin, _, xmax, _), w, _ = surface.map_image_layout(grid)
        assert (xmax - xmin) / w == pytest.approx(pixel)


def test_scene_map_extent_is_the_layout_minus_the_origin():
    ring = [(1000, 6250000), (1100, 6250000), (1100, 6250080), (1000, 6250080)]
    src = SurfaceSource("DEM", "#8b5a2b", FakeProvider(plane), 1, (0, 6249000, 5000, 6251000), 1.0)
    meta, _ = read([src], ring)
    ox, oy, _ = meta["origin"]
    extent, w, h = surface.map_image_layout(
        {"nx": meta["nx"], "ny": meta["ny"], "dx": meta["dx"], "dy": meta["dy"],
         "x0": meta["x0"] + ox, "y0": meta["y0"] + oy})
    assert meta["map"] == pytest.approx([extent[0] - ox, extent[1] - oy,
                                         extent[2] - ox, extent[3] - oy], abs=5e-4)
    assert all(round(v, 3) == v for v in meta["map"])                # 3 decimals
    assert meta["mapSize"] == [w, h] == [990, 790]
