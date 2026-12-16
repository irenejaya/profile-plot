"""Surfaces for the 3D Plot: the chosen rasters inside a drawn polygon,
read onto one shared grid.

Every raster is read once with a single resampled ``block()`` call, so GDAL
does the reading and resampling in C.  The grid is capped by point count
(``MAX_POINTS``), not by the raster resolution: a 1 m DEM under a large
polygon is resampled to a coarser grid, which keeps the browser mesh smooth
on laptop graphics.  Cells whose centre is outside the polygon become NaN
(scanline even-odd fill), as do no-data cells.

Heights leave here as little-endian float32 bytes, one ``nx * ny`` block per
surface, rows from the north edge.  Positions are relative to a rounded
origin near the centre: WebGL works in float32, which at a northing of
6,250,000 m only resolves 0.5 m.

Nothing here touches layers or widgets: the caller passes plain values and
cloned providers, so :func:`read_surfaces` can run in a background task.
"""

import math

import numpy as np

MAX_POINTS = 300_000
MAP_MAX_PIXELS = 4096  # longest side of the QGIS map image; every laptop GPU takes a 4096 texture
MAP_MIN_PIXEL = 0.1    # metres per pixel at the finest, so a small area fetches no more tiles than it needs


class SurfaceError(Exception):
    """A message for the user (the area is empty, nothing could be read...)."""


class SurfaceSource:
    """One raster to read, prepared on the main thread.

    ``provider`` is the layer's cloned data provider, or a raster projector
    wrapping it when the layer is in another CRS than the grid; ``keep``
    holds anything that must stay alive with it.  ``extent`` and ``cell`` are
    in grid CRS units."""

    __slots__ = ("name", "color", "provider", "band", "extent", "cell", "keep")

    def __init__(self, name, color, provider, band, extent, cell, keep=None):
        self.name = name
        self.color = color
        self.provider = provider
        self.band = band
        self.extent = tuple(float(v) for v in extent)   # xmin, ymin, xmax, ymax
        self.cell = float(cell or 0.0)
        self.keep = keep


def grid_shape(width, height, native_cell, max_points=MAX_POINTS):
    """``(nx, ny, dx, dy)`` for an area ``width`` x ``height``: at most about
    ``max_points`` points and never finer than ``native_cell``."""
    cell = max(float(native_cell or 0.0), math.sqrt(width * height / float(max_points)))
    nx = max(2, int(math.ceil(width / cell)))
    ny = max(2, int(math.ceil(height / cell)))
    return nx, ny, width / nx, height / ny


def polygon_mask(rings, xmin, ymax, dx, dy, nx, ny):
    """Boolean ``(ny, nx)`` array, True where the cell centre is inside the
    polygon (even-odd rule, so concave shapes, holes and self-crossings all
    work).  ``rings`` is a list of ``[(x, y), ...]`` vertex lists.

    Scanline fill: for each row's centre line, the crossings with the
    polygon's edges are sorted and the cells between each pair are kept.
    O(rows x edges) with numpy, never a point-in-polygon test per cell."""
    xs, ys, xe, ye = [], [], [], []
    for ring in rings:
        pts = np.asarray(ring, dtype=float).reshape(-1, 2)
        if len(pts) < 3:
            continue
        nxt = np.roll(pts, -1, axis=0)
        xs.append(pts[:, 0])
        ys.append(pts[:, 1])
        xe.append(nxt[:, 0])
        ye.append(nxt[:, 1])
    if not xs:
        return np.zeros((ny, nx), dtype=bool)
    x1, y1 = np.concatenate(xs)[:, None], np.concatenate(ys)[:, None]
    x2, y2 = np.concatenate(xe)[:, None], np.concatenate(ye)[:, None]
    yc = (ymax - (np.arange(ny) + 0.5) * dy)[None, :]            # row centres
    # Half-open rule: an edge counts when the row centre is in [ymin, ymax)
    # of the edge, so a vertex on the line is counted once, never twice.
    crosses = (y1 > yc) != (y2 > yc)                                # (edges, rows)
    with np.errstate(divide="ignore", invalid="ignore"):
        t = (yc - y1) / (y2 - y1)
    cx = np.where(crosses, x1 + t * (x2 - x1), np.inf)
    cx.sort(axis=0)                                                 # crossings left to right
    counts = crosses.sum(axis=0)
    xmin = float(xmin)
    # +1 where an inside run starts and -1 where it ends; the running sum
    # along each row is then 1 inside and 0 outside.  Columns whose centre
    # is in [a, b) are ceil((a - xmin) / dx - 0.5) .. ceil((b - xmin) / dx - 0.5).
    edges = np.zeros((ny, nx + 1), dtype=np.int32)
    for k in range(0, int(counts.max(initial=0)) - 1, 2):
        rows = np.nonzero(counts > k + 1)[0]
        c0 = np.clip(np.ceil((cx[k, rows] - xmin) / dx - 0.5), 0, nx).astype(np.int64)
        c1 = np.clip(np.ceil((cx[k + 1, rows] - xmin) / dx - 0.5), 0, nx).astype(np.int64)
        np.add.at(edges, (rows, c0), 1)
        np.add.at(edges, (rows, c1), -1)
    return np.cumsum(edges[:, :nx], axis=1) > 0


def _numpy_dtype(block):
    """numpy dtype of a QgsRasterBlock's data, or None when unknown."""
    try:
        from qgis.core import Qgis
        types = Qgis.DataType
    except (ImportError, AttributeError):
        return None
    table = {"Byte": np.uint8, "Int8": np.int8, "UInt16": np.uint16, "Int16": np.int16,
             "UInt32": np.uint32, "Int32": np.int32, "Float32": np.float32,
             "Float64": np.float64}
    kind = block.dataType()
    for name, dtype in table.items():
        if getattr(types, name, None) is not None and kind == getattr(types, name):
            return np.dtype(dtype)
    return None


def block_to_array(block, nx, ny, is_canceled=None):
    """float32 ``(ny, nx)`` heights from a QgsRasterBlock, NaN for no data.

    The data is taken in one go with numpy where the block's type is known;
    otherwise, or when no-data cells are marked by a bitmap instead of a
    value, the cells are read one by one (fine for 300,000 cells)."""
    out = None
    dtype = _numpy_dtype(block) if hasattr(block, "dataType") else None
    if dtype is not None and hasattr(block, "data"):
        raw = block.data()
        raw = raw.data() if hasattr(raw, "data") else bytes(raw)
        if len(raw) == nx * ny * dtype.itemsize:
            native = np.frombuffer(raw, dtype=dtype).reshape(ny, nx)
            out = native.astype(np.float32)
            if block.hasNoDataValue():
                nodata = block.noDataValue()
                bad = native == nodata
                if dtype.kind == "f":
                    bad |= native == dtype.type(nodata)
                    bad |= ~np.isfinite(native)
                out[bad] = np.nan
            elif not _may_have_bitmap(block):
                if dtype.kind == "f":
                    out[~np.isfinite(out)] = np.nan
                return out
            else:
                out = _mark_nodata_cells(block, out, nx, ny, is_canceled)
            return out
    # Slow but general path
    out = np.empty((ny, nx), dtype=np.float32)
    nan = float("nan")
    for r in range(ny):
        if is_canceled is not None and is_canceled():
            return None
        row = out[r]
        for c in range(nx):
            row[c] = nan if block.isNoData(r, c) else block.value(r, c)
    return out


def _may_have_bitmap(block):
    try:
        return bool(block.hasNoData())
    except AttributeError:
        return True


def _mark_nodata_cells(block, out, nx, ny, is_canceled):
    for r in range(ny):
        if is_canceled is not None and is_canceled():
            return None
        row = out[r]
        for c in range(nx):
            if block.isNoData(r, c):
                row[c] = np.nan
    return out


def _make_rect(xmin, ymin, xmax, ymax):
    from qgis.core import QgsRectangle
    return QgsRectangle(xmin, ymin, xmax, ymax)


def map_image_layout(grid, max_pixels=MAP_MAX_PIXELS, min_pixel=MAP_MIN_PIXEL):
    """Return ``((xmin, ymin, xmax, ymax), width, height)`` for the QGIS map
    image laid on the 3D ground (the Map tick box).

    ``grid`` holds ``nx, ny, dx, dy`` and ``x0, y0``, the north-west cell
    centre in absolute grid-CRS coordinates.  The ground mesh runs from the
    first sample centre to the last, so the image covers that, with square
    pixels: the extent is widened by under a pixel to fit whole pixels."""
    west, north = grid["x0"], grid["y0"]
    east = west + (grid["nx"] - 1) * grid["dx"]
    south = north - (grid["ny"] - 1) * grid["dy"]
    span_x, span_y = east - west, north - south
    pixel = max(max(span_x, span_y) / max_pixels, min_pixel)
    width = max(1, min(max_pixels, math.ceil(span_x / pixel - 1e-9)))
    height = max(1, min(max_pixels, math.ceil(span_y / pixel - 1e-9)))
    cx, cy = (west + east) / 2.0, (south + north) / 2.0
    half_x, half_y = width * pixel / 2.0, height * pixel / 2.0
    return (cx - half_x, cy - half_y, cx + half_x, cy + half_y), width, height


def read_surfaces(sources, rings, title="", max_points=MAX_POINTS, progress=None,
                  is_canceled=None, make_rect=_make_rect):
    """Read ``sources`` inside the polygon ``rings`` (grid CRS) onto one grid.

    Returns ``(meta, heights_bytes)``, or ``None`` when cancelled.  Raises
    :class:`SurfaceError` with a message for the user when there is nothing
    to show.  ``meta`` holds ``nx, ny, dx, dy``, the centre of the north-west
    cell relative to the origin (``x0, y0``), the ``origin`` (x, y, z), one
    entry per surface (``name, color, low, high, cells``) and where the QGIS
    map image would lie (``map``: west, south, east, north relative to the
    origin; ``mapSize``: its width and height in pixels)."""
    def cancelled():
        return is_canceled is not None and is_canceled()

    def report(percent):
        if progress is not None:
            progress(float(percent))

    pts = np.concatenate([np.asarray(r, dtype=float).reshape(-1, 2) for r in rings]) \
        if rings else np.empty((0, 2))
    if len(pts) < 3:
        raise SurfaceError("Draw an area with at least three corners.")
    if not sources:
        raise SurfaceError("Choose at least one raster.")
    if not (np.ptp(pts[:, 0]) > 0 and np.ptp(pts[:, 1]) > 0):
        raise SurfaceError("The area is too small or too thin to show.")
    exts = np.array([s.extent for s in sources], dtype=float)
    xmin = max(pts[:, 0].min(), exts[:, 0].min())
    ymin = max(pts[:, 1].min(), exts[:, 1].min())
    xmax = min(pts[:, 0].max(), exts[:, 2].max())
    ymax = min(pts[:, 1].max(), exts[:, 3].max())
    width, height = xmax - xmin, ymax - ymin
    if not (width > 0 and height > 0):
        raise SurfaceError("The area is outside the chosen rasters.")
    cells = [s.cell for s in sources if s.cell > 0]
    nx, ny, dx, dy = grid_shape(width, height, min(cells) if cells else 0.0, max_points)
    mask = polygon_mask(rings, xmin, ymax, dx, dy, nx, ny)
    inside = int(mask.sum())
    if inside == 0:
        raise SurfaceError("The area is too small or too thin to show.")
    report(5)

    rect = make_rect(xmin, ymin, xmax, ymax)
    arrays, surfaces, notes = [], [], []
    step = 90.0 / len(sources)
    for i, src in enumerate(sources):
        if cancelled():
            return None
        block = src.provider.block(src.band, rect, nx, ny)
        if block is None or not block.isValid():
            notes.append("{}: could not be read.".format(src.name))
            continue
        heights = block_to_array(block, nx, ny, is_canceled)
        if heights is None:
            return None
        heights[~mask] = np.nan
        finite = np.isfinite(heights)
        count = int(finite.sum())
        if count == 0:
            notes.append("{}: no data inside the area.".format(src.name))
            continue
        arrays.append(heights)
        surfaces.append({"name": src.name, "color": src.color,
                         "low": float(heights[finite].min()),
                         "high": float(heights[finite].max()), "cells": count})
        report(5 + step * (i + 1))
    if not arrays:
        raise SurfaceError(" ".join(notes) or "No data inside the area.")

    ox = float(round((xmin + xmax) / 2.0))
    oy = float(round((ymin + ymax) / 2.0))
    oz = float(math.floor(min(s["low"] for s in surfaces)))
    # Where the QGIS map image lies, if the viewer asks for it (Map).
    extent, map_w, map_h = map_image_layout(
        {"nx": nx, "ny": ny, "dx": dx, "dy": dy, "x0": xmin + dx / 2.0, "y0": ymax - dy / 2.0})
    meta = {
        "nx": nx, "ny": ny, "dx": dx, "dy": dy,
        "x0": xmin + dx / 2.0 - ox, "y0": ymax - dy / 2.0 - oy,
        "origin": [ox, oy, oz],
        "map": [round(extent[0] - ox, 3), round(extent[1] - oy, 3),
                round(extent[2] - ox, 3), round(extent[3] - oy, 3)],
        "mapSize": [map_w, map_h],
        "title": title,
        "surfaces": surfaces,
        "inside": inside,
        "notes": notes,
    }
    # Heights stay absolute; the viewer subtracts origin z.
    data = np.concatenate([a.ravel() for a in arrays]).astype("<f4").tobytes()
    report(100)
    return meta, data
