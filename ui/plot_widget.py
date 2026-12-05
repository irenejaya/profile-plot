"""QPainter profile chart.

* The axes, grid and curves are rendered into a cached pixmap that is only
  rebuilt when data, view, size or theme change.  Pointer moves repaint
  just the overlay (crosshair, tooltip, readout) on top of it.
* Zoomed out, each continuous run keeps the first, minimum, maximum and
  last value per screen column in chainage order, so spikes and gaps
  survive; zoomed in, native cells are drawn as exact steps.
"""

import math

import numpy as np
from qgis.PyQt.QtCore import QEvent, QPointF, QRectF, QSize, Qt, pyqtSignal
from qgis.PyQt.QtGui import (
    QColor,
    QFont,
    QFontMetricsF,
    QGuiApplication,
    QImage,
    QPainter,
    QPalette,
    QPen,
    QPixmap,
    QPolygonF,
)
from qgis.PyQt.QtWidgets import QApplication, QFileDialog, QMenu, QSizePolicy, QWidget

from ..core.compat import flag_int

# Tooltip background opacity (about 70 %).
TOOLTIP_ALPHA = 179
# Exported raster images are rendered at this multiple of screen resolution.
EXPORT_SCALE = 2.0
# Crosshair: within this many pixels of a curve, lock onto it.
CURVE_SNAP_PX = 6.0
# Measure: the crosshair and clicks lock onto the nearest point of a curve
# within this many pixels in any direction (Shift: free).
MEASURE_SNAP_PX = 8.0
# Markers (Hover mode, double-click)
MARKER_COLOR = QColor(55, 71, 79)
# A press that moves less than this is a click (adds a point), more pans.
CLICK_SLOP_PX = 4.0
MEASURE_COLOR = QColor("#e03131")
MINUS = "\u2212"
_CLAMP = 1e5


# ---------------------------------------------------------------------------
# numpy -> Qt helpers
# ---------------------------------------------------------------------------

def _qpolygon_fast(pts):
    n = len(pts)
    poly = QPolygonF()
    if hasattr(poly, "resize"):
        poly.resize(n)
    else:
        poly.fill(QPointF(), n)
    ptr = poly.data()
    ptr.setsize(16 * n)
    buf = np.frombuffer(ptr, dtype=np.float64, count=2 * n)
    buf[:] = pts.ravel()
    return poly


def _qpolygon_slow(pts):
    return QPolygonF([QPointF(float(x), float(y)) for x, y in pts])


_qpolygon_impl = None


def qpolygon(pts):
    """QPolygonF from an (N, 2) float64 array, without a Python loop when
    the binding allows writing into the polygon's buffer."""
    global _qpolygon_impl
    pts = np.ascontiguousarray(pts, dtype=np.float64)
    if _qpolygon_impl is None:
        try:
            probe = np.array([[1.5, 2.5], [3.5, 4.5]])
            p = _qpolygon_fast(probe)
            ok = (p.size() == 2 and p.at(1).x() == 3.5 and p.at(1).y() == 4.5)
            _qpolygon_impl = _qpolygon_fast if ok else _qpolygon_slow
        except Exception:
            _qpolygon_impl = _qpolygon_slow
    return _qpolygon_impl(pts)


def nice_step(span, target):
    if span <= 0 or not math.isfinite(span):
        return 1.0
    raw = span / max(target, 1)
    mag = 10 ** math.floor(math.log10(raw))
    for m in (1, 2, 2.5, 5, 10):
        if raw <= m * mag:
            return m * mag
    return 10 * mag


def ticks(lo, hi, target):
    step = nice_step(hi - lo, target)
    start = math.ceil(lo / step - 1e-9) * step
    out = []
    v = start
    while v <= hi + step * 1e-9 and len(out) < 200:
        out.append(0.0 if abs(v) < step * 1e-9 else v)
        v += step
    return out, step


# Minor grid: preferred spacing (1 m) and the smallest gap between minor
# lines on screen, in pixels.
MINOR_PREFERRED = 1.0
MINOR_MIN_PX = 7.0


def minor_step(major, px_per_unit, preferred=MINOR_PREFERRED, min_px=MINOR_MIN_PX):
    """Spacing of the light minor grid between labelled (major) ticks.

    Every ``preferred`` units (1 m) when that divides the major step and is
    at least ``min_px`` apart on screen; otherwise the finest of major/10,
    /5, /4, /2 that is legible.  ``None`` when even major/2 is too dense.
    """
    if major <= 0 or px_per_unit <= 0:
        return None
    candidates = []
    n = major / preferred
    if n > 1.5 and abs(n - round(n)) < 1e-6:
        candidates.append(preferred)
    candidates += [major / d for d in (10, 5, 4, 2)]
    for c in candidates:
        if c * px_per_unit >= min_px:
            return c
    return None


def minor_ticks(lo, hi, major, minor):
    """Minor tick positions in [lo, hi] that are not on a major tick."""
    if minor is None:
        return []
    out = []
    k = math.ceil(lo / minor - 1e-9)
    v = k * minor
    count = 0
    while v <= hi + minor * 1e-9 and count < 2000:
        r = v / major
        if abs(r - round(r)) > 1e-6:
            out.append(v)
        k += 1
        v = k * minor
        count += 1
    return out


def tick_decimals(step):
    text = "{:.10f}".format(step).rstrip("0")
    return len(text.split(".")[1]) if "." in text else 0


# ---------------------------------------------------------------------------
# polyline construction
# ---------------------------------------------------------------------------

def _runs(finite):
    f = np.concatenate(([0], finite.astype(np.int8), [0]))
    d = np.diff(f)
    return np.flatnonzero(d == 1), np.flatnonzero(d == -1)


def _decimate(xpix, vals, run_ids, width):
    """Keep the first, minimum, maximum and last point of every (run,
    screen column), in chainage order and at their true chainage.

    Drawing the kept points gives the same picture as drawing every point,
    so long slopes stay smooth and narrow spikes are not lost.
    Returns (points (4G, 2) as [x_pixel, value], group_run_ids)."""
    col = np.clip(np.floor(xpix), -1, width + 1).astype(np.int64)
    key = run_ids * (width + 4) + (col + 1)
    gs = np.concatenate(([0], np.flatnonzero(key[1:] != key[:-1]) + 1))
    ge = np.concatenate((gs[1:], [key.size]))
    mn = np.minimum.reduceat(vals, gs)
    mx = np.maximum.reduceat(vals, gs)
    counts = ge - gs
    idx = np.arange(vals.size)
    big = vals.size + 1
    i_min = np.minimum.reduceat(np.where(vals == np.repeat(mn, counts), idx, big), gs)
    i_max = np.minimum.reduceat(np.where(vals == np.repeat(mx, counts), idx, big), gs)
    i_a = np.minimum(i_min, i_max)
    i_b = np.maximum(i_min, i_max)
    order = np.stack((gs, i_a, i_b, ge - 1), axis=1).reshape(-1)
    pts = np.empty((order.size, 2))
    pts[:, 0] = xpix[order]
    pts[:, 1] = vals[order]
    return pts, run_ids[gs]


def series_polylines(profile, xmin, xmax, ymin, ymax, rect, style="smooth"):
    """Pixel-space polylines (list of (k, 2) arrays) for one profile.

    Native cells are drawn as a smooth line through the cell values
    (``style="smooth"``) or as horizontal steps (``style="steps"``)."""
    left, top, w, h = rect.left(), rect.top(), rect.width(), rect.height()
    if w <= 1 or h <= 1 or xmax <= xmin or ymax <= ymin:
        return []
    sx = w / (xmax - xmin)
    sy = h / (ymax - ymin)
    width = int(math.ceil(w))
    if profile.kind == "steps":
        x0, x1, v = profile.x0, profile.x1, profile.v
        i0 = int(np.searchsorted(x1, xmin, side="right"))
        i1 = int(np.searchsorted(x0, xmax, side="left"))
        if i1 <= i0:
            return []
        x0 = x0[i0:i1]
        x1 = x1[i0:i1]
        v = v[i0:i1]
        finite = np.isfinite(v)
        # A discontinuity in chainage also breaks the run.
        if x0.size > 1:
            jump = np.concatenate(([False], np.abs(x0[1:] - x1[:-1]) > 1e-9))
            starts_extra = jump & finite & np.concatenate(([False], finite[:-1]))
        else:
            starts_extra = None
        n_finite = int(finite.sum())
        if n_finite == 0:
            return []
        if n_finite <= 2 * width:
            X0 = np.clip(left + (x0 - xmin) * sx, left - _CLAMP, left + w + _CLAMP)
            X1 = np.clip(left + (x1 - xmin) * sx, left - _CLAMP, left + w + _CLAMP)
            Y = np.clip(top + (ymax - v) * sy, top - _CLAMP, top + h + _CLAMP)
            if style == "steps":
                pts = np.empty((x0.size * 2, 2))
                pts[0::2, 0] = X0
                pts[1::2, 0] = X1
                pts[0::2, 1] = Y
                pts[1::2, 1] = Y
            else:
                XM = 0.5 * (X0 + X1)
            rs, re = _runs(finite)
            out = []
            for s, e in zip(rs, re):
                if starts_extra is not None:
                    cuts = np.flatnonzero(starts_extra[s + 1:e]) + s + 1
                    bounds = [s] + cuts.tolist() + [e]
                else:
                    bounds = [s, e]
                for bs, be in zip(bounds[:-1], bounds[1:]):
                    if style == "steps":
                        out.append(pts[2 * bs:2 * be])
                    else:
                        # through the cell centres, flat over the first and
                        # last half-cell so the line spans the whole run
                        n = be - bs
                        seg = np.empty((n + 2, 2))
                        seg[0] = (X0[bs], Y[bs])
                        seg[1:-1, 0] = XM[bs:be]
                        seg[1:-1, 1] = Y[bs:be]
                        seg[-1] = (X1[be - 1], Y[be - 1])
                        out.append(seg)
            return out
        xm = 0.5 * (x0 + x1)
        xpix = (xm - xmin) * sx
    else:
        x, v = profile.x0, profile.v
        i0 = max(0, int(np.searchsorted(x, xmin, side="left")) - 1)
        i1 = min(x.size, int(np.searchsorted(x, xmax, side="right")) + 1)
        if i1 <= i0:
            return []
        x = x[i0:i1]
        v = v[i0:i1]
        finite = np.isfinite(v)
        starts_extra = None
        n_finite = int(finite.sum())
        if n_finite == 0:
            return []
        if n_finite <= 2 * width:
            X = np.clip(left + (x - xmin) * sx, left - _CLAMP, left + w + _CLAMP)
            Y = np.clip(top + (ymax - v) * sy, top - _CLAMP, top + h + _CLAMP)
            pts = np.column_stack((X, Y))
            rs, re = _runs(finite)
            return [pts[s:e] for s, e in zip(rs, re)]
        xpix = (x - xmin) * sx

    # Decimated path
    run_start = finite & ~np.concatenate(([False], finite[:-1]))
    if starts_extra is not None:
        run_start |= starts_extra
    run_ids = np.cumsum(run_start)[finite]
    pts, gr = _decimate(xpix[finite], v[finite], run_ids, width)
    pts[:, 0] = np.clip(pts[:, 0] + left, left - _CLAMP, left + w + _CLAMP)
    pts[:, 1] = np.clip(top + (ymax - pts[:, 1]) * sy, top - _CLAMP, top + h + _CLAMP)
    cut = np.flatnonzero(gr[1:] != gr[:-1]) + 1
    bounds = np.concatenate(([0], cut, [gr.size]))
    return [pts[4 * s:4 * e] for s, e in zip(bounds[:-1], bounds[1:])]


# ---------------------------------------------------------------------------
# widget
# ---------------------------------------------------------------------------

class SeriesView:
    __slots__ = ("uid", "name", "color", "profile")

    def __init__(self, uid, name, color, profile):
        self.uid = uid
        self.name = name
        self.color = QColor(color)
        self.profile = profile


class ProfilePlotWidget(QWidget):
    """Elevation vs chainage chart."""

    cursorChainage = pyqtSignal(object)   # float or None
    markersChanged = pyqtSignal(list)     # chainages of the markers, in number order
    clearPlotRequested = pyqtSignal()
    viewChanged = pyqtSignal()

    MODE_HOVER = "hover"
    MODE_CROSSHAIR = "crosshair"
    MODE_MEASURE = "measure"

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setMinimumSize(160, 120)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)
        self.series = []
        self.length = 0.0
        self.mode = self.MODE_HOVER
        self.show_units = False
        self.unit = "m"
        self.placeholder = ""
        self.status_text = ""
        self.show_legend = False
        self.line_style = "smooth"
        self.x_title = "Chainage"
        self.y_title = "Elevation"
        self.auto_view = True
        self.view = (0.0, 1.0, 0.0, 1.0)
        self._cache = None
        self._dirty = True
        self._plot_rect = QRectF()
        self._cursor = None
        # Where the pointer last was over the plot, in data coordinates
        # (chainage, value): Hover/Crosshair stay there after the pointer
        # leaves, and follow zooms, pans and resizes.
        self._held = None
        self._drag_origin = None
        self._drag_view = None
        self.render_count = 0
        self._ystep = 1.0
        self._press_pos = None
        self._panning = False
        # measurement in data coordinates (chainage, elevation)
        self.measure_pts = []
        self.measure_done = False
        self.markers = []          # chainages; marker number = index + 1
        self.slope_unit = "%"
        self._mids_cache = {}

    # -- configuration ------------------------------------------------------

    def sizeHint(self):
        return QSize(520, 260)

    def set_series(self, series, length, status_text=""):
        self.series = series
        self._mids_cache = {}
        self.length = float(length)
        self.status_text = status_text
        if self.auto_view:
            self._fit()
        self._invalidate()

    def set_mode(self, mode):
        self.mode = mode
        if mode == self.MODE_MEASURE:
            self.setCursor(Qt.CursorShape.CrossCursor)
            self.clear_hold()
        else:
            self.unsetCursor()
            if self.measure_pts and not self.measure_done:
                self.finish_measure()
        self.update()

    def set_slope_unit(self, unit):
        self.slope_unit = "m/m" if unit == "m/m" else "%"
        self.update()

    # -- measuring ------------------------------------------------------------------

    def clear_measure(self):
        self.measure_pts = []
        self.measure_done = False
        self.update()

    # -- markers (Hover mode) ----------------------------------------------------------

    def add_marker(self, chainage):
        """Leave a vertical marker at ``chainage`` (Hover mode)."""
        chainage = min(max(float(chainage), 0.0), max(self.length, 0.0))
        self.markers.append(chainage)
        self._invalidate()
        self.markersChanged.emit(list(self.markers))

    def remove_marker(self, index):
        if 0 <= index < len(self.markers):
            del self.markers[index]
            self._invalidate()
            self.markersChanged.emit(list(self.markers))

    def clear_markers(self):
        if self.markers:
            self.markers = []
            self._invalidate()
            self.markersChanged.emit([])

    def clear_annotations(self):
        """Markers, measurement and the held hover, e.g. when a new
        profile is drawn."""
        self.clear_measure()
        self.clear_markers()
        self.clear_hold()

    # -- hover/crosshair left behind ----------------------------------------------------

    def held_chainage(self):
        """Chainage of the hover/crosshair left on the plot after the
        pointer moved away (None when there is none)."""
        if self._held is None or self.length <= 0 or self.mode == self.MODE_MEASURE:
            return None
        return min(max(self._held[0], 0.0), self.length)

    def clear_hold(self):
        """Remove the hover/crosshair left on the plot (Esc)."""
        if self._held is None:
            return
        self._held = None
        self.update()
        if self._cursor is None or not self._plot_rect.contains(self._cursor):
            self.cursorChainage.emit(None)

    def inspect_point(self):
        """Where Hover/Crosshair is drawn: at the pointer while it is over
        the plot, otherwise where it was left (None when that is out of
        view or there is nothing to show)."""
        rect = self._plot_rect
        cur = self._cursor
        if cur is not None and rect.contains(cur):
            return cur
        if self._held is None or self.mode == self.MODE_MEASURE or self.length <= 0:
            return None
        x, y = self._to_px(*self._held)
        pt = QPointF(x, min(max(y, rect.top() + 1.0), rect.bottom() - 1.0))
        return pt if rect.contains(pt) else None

    def marker_near(self, px, tol=CURVE_SNAP_PX):
        """Index of the marker whose line is within ``tol`` pixels of x."""
        best = None
        for i, ch in enumerate(self.markers):
            d = abs(self._to_px(ch, 0.0)[0] - px)
            if d <= tol and (best is None or d < best[0]):
                best = (d, i)
        return None if best is None else best[1]

    def marker_label(self, index):
        return "{} \u00b7 {}".format(index + 1, self.hover_chainage_text(self.markers[index]))

    def finish_measure(self):
        if len(self.measure_pts) < 2:
            self.measure_pts = []
        self.measure_done = bool(self.measure_pts)
        self.update()

    def measuring(self):
        """True while a measurement is being drawn (not finished)."""
        return bool(self.measure_pts) and not self.measure_done

    def _mids(self, profile):
        key = id(profile)
        mids = self._mids_cache.get(key)
        if mids is None:
            mids = 0.5 * (profile.x0 + profile.x1)
            self._mids_cache[key] = mids
        return mids

    def curve_value(self, profile, chainage):
        """Elevation of the drawn curve at ``chainage`` (through the cell
        values for the smooth line, the cell value for steps)."""
        if profile.kind == "steps" and self.line_style == "steps":
            return profile.value_at(chainage)
        if profile.kind == "steps":
            xs = self._mids(profile)
        else:
            xs = profile.x0
        v = profile.v
        n = xs.size
        if n == 0:
            return float("nan")
        i = int(np.searchsorted(xs, chainage))
        if i <= 0 or i >= n:
            return profile.value_at(chainage)
        a, b = i - 1, i
        va, vb = v[a], v[b]
        if not (math.isfinite(va) and math.isfinite(vb)):
            return profile.value_at(chainage)
        if profile.kind == "steps" and abs(profile.x0[b] - profile.x1[a]) > 1e-9:
            return profile.value_at(chainage)       # a gap between the cells
        t = (chainage - xs[a]) / (xs[b] - xs[a]) if xs[b] > xs[a] else 0.0
        return float(va + t * (vb - va))

    def snap_to_curve(self, px, py, snap=True, tolerance=CURVE_SNAP_PX):
        """(chainage, elevation, series) for pixel (px, py).  When a drawn
        curve is within ``tolerance`` pixels vertically, the elevation is
        that curve's value and ``series`` is the curve; otherwise the point
        is free (``series`` is None).  One lookup per curve: cheap enough
        for every mouse move."""
        ch, y = self._to_data(px, py)
        best = None
        if snap:
            for series in self.series:
                if series.profile is None:
                    continue
                v = self.curve_value(series.profile, ch)
                if not math.isfinite(v):
                    continue
                _, vy = self._to_px(ch, v)
                d = abs(vy - py)
                if d <= tolerance and (best is None or d < best[0]):
                    best = (d, v, series)
        if best is not None:
            return ch, best[1], best[2]
        return ch, y, None

    def crosshair_point(self, px, py):
        """The crosshair always sits on a plotted line: at the pointer's
        chainage, the line nearest to the pointer vertically.  Returns
        (chainage, elevation, series); series is None (elevation NaN) only
        where no raster has a value at that chainage."""
        ch, y, series = self.snap_to_curve(px, py, True, math.inf)
        if series is None:
            return ch, float("nan"), None
        return ch, y, series

    def nearest_on_curves(self, px, py, radius=MEASURE_SNAP_PX):
        """The nearest point of a drawn curve to pixel (px, py), within
        ``radius`` pixels in any direction (so steep banks snap too):
        (chainage, elevation, series), or None.  Each curve is sampled at
        the pixel columns around the pointer (a few dozen lookups)."""
        offsets = np.arange(-math.ceil(radius), math.ceil(radius) + 1, dtype=float)
        best = None
        for series in self.series:
            if series.profile is None:
                continue
            pts = []
            for k in offsets:
                ch = self._to_data(px + k, py)[0]
                v = self.curve_value(series.profile, ch)
                pts.append((px + k, self._to_px(ch, v)[1]) if math.isfinite(v) else None)
            for i, a in enumerate(pts):
                if a is None:
                    continue
                b = pts[i + 1] if i + 1 < len(pts) else None
                if b is None:                     # a lone sample
                    qx, qy = a
                else:                             # nearest on the piece a-b
                    ax, ay = a
                    bx, by = b
                    vx, vy = bx - ax, by - ay
                    nn = vx * vx + vy * vy
                    t = ((px - ax) * vx + (py - ay) * vy) / nn if nn > 1e-12 else 0.0
                    t = min(max(t, 0.0), 1.0)
                    qx, qy = ax + t * vx, ay + t * vy
                d = math.hypot(qx - px, qy - py)
                if d <= radius and (best is None or d < best[0]):
                    best = (d, qx, series)
        if best is None:
            return None
        _, qx, series = best
        ch = self._to_data(qx, py)[0]
        v = self.curve_value(series.profile, ch)
        if not math.isfinite(v):
            return None
        return ch, v, series

    def measure_target(self, px, py, snap=True):
        """Where the Measure crosshair and a click at pixel (px, py) go:
        (chainage, elevation, series).  On the nearest curve when one is
        within MEASURE_SNAP_PX, otherwise free where the pointer is
        (series None)."""
        if snap:
            hit = self.nearest_on_curves(px, py)
            if hit is not None:
                return hit
        ch, y = self._to_data(px, py)
        return ch, y, None

    def measure_point(self, px, py, snap=True):
        """Data point for a click at pixel (px, py), see measure_target."""
        ch, y, _ = self.measure_target(px, py, snap)
        return (ch, y)

    def add_measure_point(self, px, py, snap=True):
        if self.measure_done:
            self.measure_pts = []
            self.measure_done = False
        self.measure_pts.append(self.measure_point(px, py, snap))
        self.update()

    @staticmethod
    def measure_stats(points):
        """Total Length (along the line, sloped), Delta Distance (horizontal,
        along increasing chainage), Delta Elevation (rise along increasing
        chainage) and slope (Delta Elevation / Delta Distance, or None when
        vertical).  ``None`` for fewer than two points."""
        if len(points) < 2:
            return None
        total = 0.0
        for (x0, y0), (x1, y1) in zip(points[:-1], points[1:]):
            total += math.hypot(x1 - x0, y1 - y0)
        dx = points[-1][0] - points[0][0]
        dy = points[-1][1] - points[0][1]
        ddist = abs(dx)
        delev = dy if dx >= 0 else -dy
        slope = delev / ddist if ddist > 1e-12 else None
        return {"total": total, "ddist": ddist, "delev": delev, "slope": slope}

    def measure_rows(self, stats):
        """Rows of the measurement box: (label, value text)."""
        def signed(text):
            return text.replace("-", MINUS)
        cu = " m" if self.show_units else ""
        vu = (" " + self.unit) if self.show_units else ""
        if stats["slope"] is None:
            slope = "\u2014"
        elif self.slope_unit == "m/m":
            slope = signed("{:.4f} m/m".format(stats["slope"]))
        else:
            slope = signed("{:.2f}%".format(100.0 * stats["slope"]))
        return [
            ("Total Length", "{:.2f}{}".format(stats["total"], cu)),
            ("\u0394 Distance", "{:.2f}{}".format(stats["ddist"], cu)),
            ("\u0394 Elevation", signed("{:.2f}{}".format(stats["delev"], vu))),
            ("Slope", slope),
        ]

    def _paint_measure(self, p, rect, fm):
        pts = list(self.measure_pts)
        cur = self._cursor
        live = (self.mode == self.MODE_MEASURE and not self.measure_done and pts
                and cur is not None and rect.contains(cur))
        if live:
            pts.append(self.measure_point(cur.x(), cur.y(), not self._shift_down()))
        if not pts:
            return
        px = [QPointF(*self._to_px(x, y)) for x, y in pts]
        p.save()
        p.setClipRect(rect.adjusted(-1, -1, 1, 1))
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        pen = QPen(MEASURE_COLOR, 1.8)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        fixed = px[:-1] if live else px
        p.setPen(pen)
        for a, b in zip(fixed[:-1], fixed[1:]):
            p.drawLine(a, b)
        if live and len(px) >= 2:
            dash = QPen(pen)
            dash.setStyle(Qt.PenStyle.DashLine)
            p.setPen(dash)
            p.drawLine(px[-2], px[-1])
        p.setPen(QPen(MEASURE_COLOR, 1.5))
        p.setBrush(QColor("#ffffff"))
        for q in fixed:
            p.drawEllipse(q, 3.5, 3.5)
        p.setClipping(False)
        stats = self.measure_stats(pts)
        if stats is not None:
            rows = self.measure_rows(stats)
            pad = 7.0
            gap = 12.0
            line_h = fm.height() + 3
            lw = max(fm.horizontalAdvance(r[0]) for r in rows)
            vw = max(fm.horizontalAdvance(r[1]) for r in rows)
            w = pad + lw + gap + vw + pad
            h = pad + line_h * len(rows) + pad - 3
            anchor = px[-1]
            bx = anchor.x() + 12
            by = anchor.y() - h - 10
            if bx + w > rect.right() - 2:
                bx = anchor.x() - 12 - w
            bx = min(max(bx, rect.left() + 2), rect.right() - w - 2)
            if by < rect.top() + 2:
                by = anchor.y() + 12
            by = min(max(by, rect.top() + 2), rect.bottom() - h - 2)
            box = QRectF(bx, by, w, h)
            p.setPen(QPen(QColor(0, 0, 0, 70), 1.0))
            p.setBrush(QColor(255, 255, 255, TOOLTIP_ALPHA))
            p.drawRoundedRect(box, 3, 3)
            p.setPen(QPen(QColor("#000000")))
            y = box.top() + pad - 1
            for label, value in rows:
                p.drawText(QRectF(bx + pad, y, lw, line_h),
                           flag_int(Qt.AlignmentFlag.AlignLeft, Qt.AlignmentFlag.AlignVCenter),
                           label)
                p.drawText(QRectF(bx + pad + lw + gap, y, vw, line_h),
                           flag_int(Qt.AlignmentFlag.AlignRight, Qt.AlignmentFlag.AlignVCenter),
                           value)
                y += line_h
        p.restore()

    @staticmethod
    def _shift_down():
        try:
            mods = QGuiApplication.keyboardModifiers()
            return bool(mods & Qt.KeyboardModifier.ShiftModifier)
        except Exception:
            return False

    def set_units(self, show, unit):
        self.show_units = bool(show)
        self.unit = unit or "m"
        self._invalidate()

    def set_line_style(self, style):
        style = "steps" if style == "steps" else "smooth"
        if style != self.line_style:
            self.line_style = style
            self._invalidate()

    def set_axis_titles(self, x_title, y_title):
        x_title = (x_title or "").strip() or "Chainage"
        y_title = (y_title or "").strip() or "Elevation"
        if (x_title, y_title) != (self.x_title, self.y_title):
            self.x_title, self.y_title = x_title, y_title
            self._invalidate()

    def set_show_legend(self, show):
        self.show_legend = bool(show)
        self.update()

    def set_placeholder(self, text):
        if text != self.placeholder:
            self.placeholder = text
            self._invalidate()

    def unit_suffix(self, chainage=False):
        if not self.show_units:
            return ""
        return " m" if chainage else " " + self.unit

    def zoom_full(self):
        self.auto_view = True
        self._fit()
        self._invalidate()
        self.viewChanged.emit()

    def reset_view(self):
        self.auto_view = True

    def _data_y_range(self):
        lo, hi = math.inf, -math.inf
        for s in self.series:
            p = s.profile
            if p is None or p.vmin is None:
                continue
            lo = min(lo, p.vmin)
            hi = max(hi, p.vmax)
        if not math.isfinite(lo):
            return None
        return lo, hi

    def _fit(self):
        xr = self.length if self.length > 0 else 1.0
        yr = self._data_y_range()
        if yr is None:
            ymin, ymax = 0.0, 1.0
        else:
            ymin, ymax = yr
            span = ymax - ymin
            if span < 1e-6:
                pad = max(0.5, abs(ymax) * 0.001)
            else:
                pad = span * 0.06
            ymin -= pad
            ymax += pad
        self.view = (0.0, xr, ymin, ymax)

    def _invalidate(self):
        self._dirty = True
        self.update()

    # -- geometry -------------------------------------------------------------

    def _layout(self, width=None, height=None):
        width = self.width() if width is None else width
        height = self.height() if height is None else height
        fm = QFontMetricsF(self.font())
        xmin, xmax, ymin, ymax = self.view
        h_est = max(60.0, height - 3.2 * fm.height() - 12)
        yt, ystep = ticks(ymin, ymax, max(3, int(h_est / (fm.height() * 1.5))))
        ydec = tick_decimals(ystep)
        ylabels = ["{:.{}f}".format(v, ydec) for v in yt]
        label_w = max([fm.horizontalAdvance(t) for t in ylabels] + [fm.horizontalAdvance("0")])
        left = 6 + fm.height() + 6 + label_w + 6
        bottom = fm.height() * 2 + 12
        top = 10
        right = 14
        rect = QRectF(left, top, max(10.0, width - left - right),
                      max(10.0, height - top - bottom))
        self._ystep = ystep
        return rect, yt, ylabels, fm

    def _to_px(self, x, y):
        r = self._plot_rect
        xmin, xmax, ymin, ymax = self.view
        return (r.left() + (x - xmin) / (xmax - xmin) * r.width(),
                r.top() + (ymax - y) / (ymax - ymin) * r.height())

    def _to_data(self, px, py):
        r = self._plot_rect
        xmin, xmax, ymin, ymax = self.view
        return (xmin + (px - r.left()) / r.width() * (xmax - xmin),
                ymax - (py - r.top()) / r.height() * (ymax - ymin))

    # -- colours ----------------------------------------------------------------

    def _colors(self):
        pal = self.palette()
        bg = pal.color(QPalette.ColorRole.Base)
        fg = pal.color(QPalette.ColorRole.Text)

        def mix(a, b, t):
            return QColor(int(a.red() * (1 - t) + b.red() * t),
                          int(a.green() * (1 - t) + b.green() * t),
                          int(a.blue() * (1 - t) + b.blue() * t))
        return {
            "bg": bg,
            "fg": fg,
            "grid": mix(bg, fg, 0.14),
            "grid_minor": mix(bg, fg, 0.06),
            "axis": mix(bg, fg, 0.55),
            "muted": mix(bg, fg, 0.6),
            "window": pal.color(QPalette.ColorRole.Window),
        }

    # -- static rendering -----------------------------------------------------------

    def _render_static(self):
        dpr = self.devicePixelRatioF()
        size = self.size()
        pm = QPixmap(max(1, int(size.width() * dpr)), max(1, int(size.height() * dpr)))
        pm.setDevicePixelRatio(dpr)
        pm.fill(self._colors()["bg"])
        p = QPainter(pm)
        try:
            self._paint_static(p, size.width(), size.height())
        finally:
            p.end()
        self._cache = pm
        self._dirty = False
        self.render_count += 1

    def _paint_static(self, p, width, height, export=False):
        """Axes, grid, curves and labels.  With ``export`` the legend is
        included (when shown) and the interactive state is left alone."""
        colors = self._colors()
        rect, yt, ylabels, fm = self._layout(width, height)
        self._plot_rect = rect
        xmin, xmax, ymin, ymax = self.view
        p.setFont(self.font())
        # minor grid (light, every 1 m where legible)
        xt, xstep = ticks(xmin, xmax, max(2, int(rect.width() / 80)))
        ystep = self._ystep
        minor_pen = QPen(colors["grid_minor"])
        minor_pen.setWidthF(1.0)
        p.setPen(minor_pen)
        mx = minor_step(xstep, rect.width() / (xmax - xmin))
        for v in minor_ticks(xmin, xmax, xstep, mx):
            x, _ = self._to_px(v, ymin)
            p.drawLine(QPointF(x, rect.top()), QPointF(x, rect.bottom()))
        my = minor_step(ystep, rect.height() / (ymax - ymin))
        for v in minor_ticks(ymin, ymax, ystep, my):
            _, y = self._to_px(xmin, v)
            p.drawLine(QPointF(rect.left(), y), QPointF(rect.right(), y))
        # major grid + y ticks
        grid_pen = QPen(colors["grid"])
        grid_pen.setWidthF(1.0)
        text_pen = QPen(colors["fg"])
        for v, lab in zip(yt, ylabels):
            _, y = self._to_px(xmin, v)
            p.setPen(grid_pen)
            p.drawLine(QPointF(rect.left(), y), QPointF(rect.right(), y))
            p.setPen(text_pen)
            tr = QRectF(0, y - fm.height() / 2, rect.left() - 6, fm.height())
            p.drawText(tr, flag_int(Qt.AlignmentFlag.AlignRight, Qt.AlignmentFlag.AlignVCenter), lab)
        xdec = tick_decimals(xstep)
        for v in xt:
            x, _ = self._to_px(v, ymin)
            p.setPen(grid_pen)
            p.drawLine(QPointF(x, rect.top()), QPointF(x, rect.bottom()))
            p.setPen(text_pen)
            lab = "{:.{}f}".format(v, xdec)
            tw = fm.horizontalAdvance(lab)
            # keep end labels (e.g. 10000) inside the widget
            tx = min(max(x - tw / 2, 2.0), width - tw - 2.0)
            p.drawText(QPointF(tx, rect.bottom() + fm.ascent() + 4), lab)
        # axes frame
        p.setPen(QPen(colors["axis"]))
        p.drawRect(rect)
        # titles
        p.setPen(text_pen)
        xtitle = self.x_title + (" (m)" if self.show_units else "")
        ytitle = self.y_title + (" ({})".format(self.unit) if self.show_units else "")
        tw = fm.horizontalAdvance(xtitle)
        p.drawText(QPointF(rect.center().x() - tw / 2,
                           rect.bottom() + fm.height() + fm.ascent() + 6), xtitle)
        p.save()
        p.translate(4 + fm.ascent(), rect.center().y())
        p.rotate(-90)
        tw = fm.horizontalAdvance(ytitle)
        p.drawText(QPointF(-tw / 2, 0), ytitle)
        p.restore()

        # curves
        p.setClipRect(rect.adjusted(-1, -1, 1, 1))
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        any_data = False
        for s in self.series:
            prof = s.profile
            if prof is None:
                continue
            lines = series_polylines(prof, xmin, xmax, ymin, ymax, rect, self.line_style)
            pen = QPen(s.color)
            pen.setWidthF(1.6)
            if self.line_style == "steps":
                pen.setCapStyle(Qt.PenCapStyle.FlatCap)
                pen.setJoinStyle(Qt.PenJoinStyle.MiterJoin)
            else:
                pen.setCapStyle(Qt.PenCapStyle.RoundCap)
                pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            if prof.interpolated:
                pen.setStyle(Qt.PenStyle.DashLine)
            p.setPen(pen)
            for pts in lines:
                if pts.shape[0] == 1:
                    p.drawPoint(QPointF(pts[0, 0], pts[0, 1]))
                else:
                    p.drawPolyline(qpolygon(pts))
                any_data = True
        p.setClipping(False)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, False)

        if not any_data and self.placeholder:
            p.setPen(QPen(colors["muted"]))
            p.drawText(rect, flag_int(Qt.AlignmentFlag.AlignCenter, Qt.TextFlag.TextWordWrap),
                       self.placeholder)
        if self.status_text and not export:
            f = QFont(self.font())
            f.setItalic(True)
            p.setFont(f)
            p.setPen(QPen(colors["muted"]))
            p.drawText(QPointF(rect.left() + 6, rect.top() + fm.ascent() + 4),
                       self.status_text)
            p.setFont(self.font())
        if self.markers:
            # Part of the cached layer: pointer moves never redraw markers.
            self._paint_markers(p, rect, fm)
        if export and self.show_legend:
            visible = [s for s in self.series if s.profile is not None]
            if visible:
                self._paint_readout(p, visible, None, fm, colors)

    # -- painting ---------------------------------------------------------------------

    def paintEvent(self, event):
        if self._dirty or self._cache is None or self._cache.size() != QSize(
                int(self.width() * self.devicePixelRatioF()),
                int(self.height() * self.devicePixelRatioF())):
            self._render_static()
        p = QPainter(self)
        try:
            p.drawPixmap(0, 0, self._cache)
            self._paint_overlay(p)
        finally:
            p.end()

    def _format(self, v, chainage=False):
        if v is None or not math.isfinite(v):
            return "NoData"
        return "{:.2f}{}".format(v, self.unit_suffix(chainage))

    def _paint_overlay(self, p):
        cur = self.inspect_point()
        rect = self._plot_rect
        colors = self._colors()
        fm = QFontMetricsF(self.font())
        visible = [s for s in self.series if s.profile is not None]
        ch = None
        if cur is not None and rect.contains(cur) and self.length > 0:
            ch, ye = self._to_data(cur.x(), cur.y())
            if self.mode == self.MODE_CROSSHAIR:
                # Always on a line: the one nearest the pointer at this chainage
                ch, ye, snapped = self.crosshair_point(cur.x(), cur.y())
                hy = self._to_px(ch, ye)[1] if snapped is not None else cur.y()
                pen = QPen(colors["axis"])
                pen.setStyle(Qt.PenStyle.DashLine)
                p.setPen(pen)
                p.drawLine(QPointF(cur.x(), rect.top()), QPointF(cur.x(), rect.bottom()))
                if snapped is not None:
                    p.drawLine(QPointF(rect.left(), hy), QPointF(rect.right(), hy))
                if snapped is not None:
                    p.save()
                    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
                    p.setPen(QPen(snapped.color, 2.0))
                    p.setBrush(QColor(255, 255, 255, 200))
                    p.drawEllipse(QPointF(cur.x(), hy), 4.5, 4.5)
                    p.restore()
                bg = QColor(255, 255, 255, TOOLTIP_ALPHA)
                self._tooltip(p, QPointF(cur.x(), hy), self.crosshair_text(ch, ye), bg,
                              QColor("#000000"), QColor(0, 0, 0, 70))
            elif self.mode == self.MODE_HOVER:
                self._paint_hover(p, cur.x(), ch, rect, colors, fm)
        target = None
        if (self.mode == self.MODE_MEASURE and self._cursor is not None
                and rect.contains(self._cursor) and self.length > 0):
            target = self.measure_target(self._cursor.x(), self._cursor.y(),
                                         not self._shift_down())
            ch = target[0]
            self._paint_measure_guides(p, rect, target)
        if self.measure_pts:
            self._paint_measure(p, rect, fm)
        if target is not None:
            hx, hy = self._to_px(target[0], target[1])
            self._tooltip(p, QPointF(hx, hy), self.crosshair_text(target[0], target[1]),
                          QColor(255, 255, 255, TOOLTIP_ALPHA), QColor("#000000"),
                          QColor(0, 0, 0, 70))
        if visible and self.show_legend:
            self._paint_readout(p, visible, ch, fm, colors)

    def _paint_measure_guides(self, p, rect, target):
        """Measure crosshair: dashed lines through the point a click would
        add; a ring in the curve's colour when it is snapped to a curve."""
        ch, ye, snapped = target
        x, y = self._to_px(ch, ye)
        guide = QColor(MEASURE_COLOR)
        guide.setAlpha(150)
        pen = QPen(guide)
        pen.setStyle(Qt.PenStyle.DashLine)
        p.save()
        p.setClipRect(rect)
        p.setPen(pen)
        p.drawLine(QPointF(x, rect.top()), QPointF(x, rect.bottom()))
        p.drawLine(QPointF(rect.left(), y), QPointF(rect.right(), y))
        if snapped is not None:
            p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            p.setPen(QPen(snapped.color, 2.0))
            p.setBrush(QColor(255, 255, 255, 200))
            p.drawEllipse(QPointF(x, y), 4.5, 4.5)
        p.restore()

    def crosshair_text(self, chainage, elevation):
        """Crosshair tooltip, e.g. ``x[50.00], y[78.50]``."""
        return "x[{}], y[{}]".format(self._format(chainage, True), self._format(elevation))

    def hover_rows(self, chainage):
        """Hover box rows: (colour, value text) for every plotted raster with
        a value at ``chainage``, highest value first (the rows then stack in
        the same order as the curves).  Just the values, no names."""
        rows = []
        for series in self.series:
            if series.profile is None:
                continue
            v = series.profile.value_at(chainage)
            if math.isfinite(v):
                rows.append((v, series.color))
        rows.sort(key=lambda r: -r[0])
        return [(QColor(color), self._format(v)) for v, color in rows]

    def hover_chainage_text(self, chainage):
        """Chainage label shown on the X axis under the hover guide."""
        return self._format(chainage, True)

    def _values_box(self, p, x, rows, rect, fm, top=None):
        """Box of coloured dots + values centred on x near the top of the
        plot; returns its rectangle (None when there are no rows)."""
        if not rows:
            return None
        dot = 9.0
        pad = 7.0
        gap = 6.0
        line_h = fm.height() + 3
        text_w = max(fm.horizontalAdvance(t) for _, t in rows)
        w = pad + dot + gap + text_w + pad
        h = pad + line_h * len(rows) + pad - 3
        bx = min(max(x - w / 2, rect.left() + 2), rect.right() - w - 2)
        by = rect.top() + 4 if top is None else top
        box = QRectF(bx, by, w, h)
        if p is None:
            return box
        p.setPen(QPen(QColor(0, 0, 0, 70), 1.0))
        p.setBrush(QColor(255, 255, 255, TOOLTIP_ALPHA))
        p.drawRoundedRect(box, 3, 3)
        y = box.top() + pad - 1
        for color, text in rows:
            mid = y + line_h / 2
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(color)
            p.drawEllipse(QPointF(bx + pad + dot / 2, mid), dot / 2, dot / 2)
            p.setPen(QPen(QColor("#000000")))
            p.drawText(QRectF(bx + pad + dot + gap, y, text_w + 2, line_h),
                       flag_int(Qt.AlignmentFlag.AlignLeft, Qt.AlignmentFlag.AlignVCenter),
                       text)
            y += line_h
        return box

    def _axis_label(self, p, x, text, rect, fm, color=None):
        """Dark label with a small pointer on the X axis at x."""
        lw = fm.horizontalAdvance(text) + 12
        lh = fm.height() + 6
        lx = min(max(x - lw / 2, 1.0), self.width() - lw - 1)
        ly = rect.bottom() + 5
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(color if color is not None else QColor(33, 33, 33, 240))
        p.drawPolygon(QPolygonF([QPointF(x - 5, ly + 0.5), QPointF(x + 5, ly + 0.5),
                                 QPointF(x, ly - 4.5)]))
        p.drawRoundedRect(QRectF(lx, ly, lw, lh), 2, 2)
        p.setPen(QPen(QColor("#ffffff")))
        p.drawText(QRectF(lx, ly, lw, lh), flag_int(Qt.AlignmentFlag.AlignCenter), text)

    def _paint_hover(self, p, x, ch, rect, colors, fm):
        """Hover: a dashed vertical guide at the pointer, a box with the
        value of each plot (coloured dot + value) at the top of the guide,
        and the chainage in a dark label on the X axis."""
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        guide = QPen(colors["axis"])
        guide.setStyle(Qt.PenStyle.DashLine)
        p.setPen(guide)
        p.drawLine(QPointF(x, rect.top()), QPointF(x, rect.bottom()))
        self._values_box(p, x, self.hover_rows(ch), rect, fm)
        self._axis_label(p, x, self.hover_chainage_text(ch), rect, fm)
        p.restore()

    def _paint_markers(self, p, rect, fm):
        """Markers: a solid vertical line, the values box and a numbered
        chainage label, like a hover that stays.  Drawn into the cached
        layer, which is re-rendered whenever the profiles, the view or the
        markers change, so the values follow live updates while pointer
        moves stay as cheap as with no markers.  Boxes that would overlap
        are stacked downwards."""
        if not self.markers:
            return
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        placed = []
        for i, ch in enumerate(self.markers):
            x, _ = self._to_px(ch, 0.0)
            if x < rect.left() - 1 or x > rect.right() + 1:
                continue                       # scrolled out of view
            p.setPen(QPen(MARKER_COLOR, 1.4))
            p.drawLine(QPointF(x, rect.top()), QPointF(x, rect.bottom()))
            rows = self.hover_rows(ch)
            box = self._values_box(None, x, rows, rect, fm)
            if box is not None:
                top = box.top()
                moved = True
                while moved:
                    moved = False
                    for other in placed:
                        if other.intersects(QRectF(box.left(), top, box.width(), box.height())):
                            top = other.bottom() + 3
                            moved = True
                top = min(top, max(rect.top() + 2, rect.bottom() - box.height() - 2))
                box = self._values_box(p, x, rows, rect, fm, top)
                placed.append(box)
            self._axis_label(p, x, self.marker_label(i), rect, fm, MARKER_COLOR)
        p.restore()

    def _tooltip(self, p, cur, text, bg, fg, border=None):
        fm = QFontMetricsF(self.font())
        w = fm.horizontalAdvance(text) + 12
        h = fm.height() + 6
        x = cur.x() + 14
        y = cur.y() + 14
        r = self._plot_rect
        if x + w > r.right():
            x = cur.x() - 14 - w
        if y + h > r.bottom():
            y = cur.y() - 14 - h
        box = QRectF(x, y, w, h)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        if border is not None:
            p.setPen(QPen(border, 1.0))
        else:
            p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(bg)
        p.drawRoundedRect(box, 3, 3)
        p.setPen(QPen(fg))
        p.drawText(box, flag_int(Qt.AlignmentFlag.AlignCenter), text)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, False)

    def _paint_readout(self, p, visible, ch, fm, colors):
        """Legend box: one row per raster with its value at the pointer's
        chainage (the chainage itself is in the hover/crosshair tooltip)."""
        rows = []
        for s in visible:
            val = s.profile.value_at(ch) if ch is not None else None
            label = s.name + (" (bilinear)" if s.profile.interpolated else "")
            rows.append((s, label, self._format(val) if ch is not None else ""))
        name_w = max(fm.horizontalAdvance(r[1]) for r in rows)
        val_w = max([fm.horizontalAdvance(r[2]) for r in rows] + [0])
        swatch = 18
        w = 8 + swatch + 6 + name_w + (14 + val_w if val_w else 0) + 8
        line_h = fm.height() + 2
        h = 6 + line_h * len(rows) + 4
        r = self._plot_rect
        w = min(w, r.width() - 8)
        box = QRectF(r.right() - w - 6, r.top() + 6, w, h)
        bg = QColor(colors["bg"])
        bg.setAlpha(225)
        p.setPen(QPen(colors["grid"]))
        p.setBrush(bg)
        p.drawRect(box)
        y = box.top() + 5
        for s, label, val in rows:
            mid = y + line_h / 2
            pen = QPen(s.color)
            pen.setWidthF(2.0)
            if s.profile.interpolated:
                pen.setStyle(Qt.PenStyle.DashLine)
            p.setPen(pen)
            p.drawLine(QPointF(box.left() + 8, mid), QPointF(box.left() + 8 + swatch, mid))
            p.setPen(QPen(colors["fg"]))
            name_rect = QRectF(box.left() + 8 + swatch + 6, y,
                               box.width() - swatch - 22 - (val_w + 14 if val_w else 0), line_h)
            p.drawText(name_rect, flag_int(Qt.AlignmentFlag.AlignLeft, Qt.AlignmentFlag.AlignVCenter),
                       fm.elidedText(label, Qt.TextElideMode.ElideRight, name_rect.width()))
            if val:
                p.drawText(QRectF(box.right() - 8 - val_w, y, val_w, line_h),
                           flag_int(Qt.AlignmentFlag.AlignRight, Qt.AlignmentFlag.AlignVCenter), val)
            y += line_h

    # -- interaction ----------------------------------------------------------------------

    def _event_pos(self, event):
        """Pointer position with sub-pixel precision (Qt6 position(),
        Qt5 localPos() for mouse events)."""
        if hasattr(event, "position"):
            return QPointF(event.position())
        if hasattr(event, "localPos"):
            return QPointF(event.localPos())
        if hasattr(event, "posF"):  # Qt5 wheel events
            return QPointF(event.posF())
        return QPointF(event.pos())

    def mouseMoveEvent(self, event):
        pos = self._event_pos(event)
        if self._drag_origin is not None and not self._panning:
            moved = math.hypot(pos.x() - self._drag_origin.x(), pos.y() - self._drag_origin.y())
            if moved > CLICK_SLOP_PX:
                self._panning = True
                self.setCursor(Qt.CursorShape.ClosedHandCursor)
        if self._drag_origin is not None and self._panning:
            dx = pos.x() - self._drag_origin.x()
            dy = pos.y() - self._drag_origin.y()
            xmin, xmax, ymin, ymax = self._drag_view
            r = self._plot_rect
            ux = (xmax - xmin) / max(r.width(), 1)
            uy = (ymax - ymin) / max(r.height(), 1)
            self.view = (xmin - dx * ux, xmax - dx * ux, ymin + dy * uy, ymax + dy * uy)
            self.auto_view = False
            self._invalidate()
        self._cursor = pos
        self.update()
        if self._plot_rect.contains(pos) and self.length > 0:
            ch, val = self._to_data(pos.x(), pos.y())
            if self.mode != self.MODE_MEASURE:
                self._held = (ch, val)
            self.cursorChainage.emit(min(max(ch, 0.0), self.length))
        else:
            self.cursorChainage.emit(self.held_chainage())

    def leaveEvent(self, event):
        # Hover/Crosshair stay where the pointer left the plot
        self._cursor = None
        self.update()
        self.cursorChainage.emit(self.held_chainage())
        super().leaveEvent(event)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_origin = self._event_pos(event)
            self._drag_view = self.view
            self._panning = False
            self.setFocus()
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self._drag_origin is not None:
            pos = self._event_pos(event)
            was_panning = self._panning
            self._drag_origin = None
            self._panning = False
            self.set_mode(self.mode)            # restore the mode's cursor
            if was_panning:
                self.viewChanged.emit()
            elif (self.mode == self.MODE_MEASURE and self._plot_rect.contains(pos)
                  and self.length > 0):
                shift = bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
                self.add_measure_point(pos.x(), pos.y(), snap=not shift)
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton:
            return
        if self.mode == self.MODE_MEASURE:
            # The first click of the double-click already added the point.
            if self.measuring():
                self.finish_measure()
            return
        if self.mode == self.MODE_HOVER:
            pos = self._event_pos(event)
            if self._plot_rect.contains(pos) and self.length > 0:
                self.add_marker(self._to_data(pos.x(), pos.y())[0])
            return
        self.zoom_full()

    def wheelEvent(self, event):
        delta = event.angleDelta().y()
        if delta == 0:
            return
        pos = self._event_pos(event)
        cx, cy = self._to_data(pos.x(), pos.y())
        f = 0.8 ** (delta / 120.0)
        mods = event.modifiers()
        zoom_x = not (mods & Qt.KeyboardModifier.ShiftModifier)
        zoom_y = not (mods & Qt.KeyboardModifier.ControlModifier)
        xmin, xmax, ymin, ymax = self.view
        if zoom_x:
            xmin = cx - (cx - xmin) * f
            xmax = cx + (xmax - cx) * f
        if zoom_y:
            ymin = cy - (cy - ymin) * f
            ymax = cy + (ymax - cy) * f
        if xmax - xmin < 1e-6 or ymax - ymin < 1e-6:
            return
        self.view = (xmin, xmax, ymin, ymax)
        self.auto_view = False
        self._invalidate()
        self.viewChanged.emit()
        event.accept()

    def keyReleaseEvent(self, event):
        if event.key() == Qt.Key.Key_Shift:
            self.update()
        super().keyReleaseEvent(event)

    def keyPressEvent(self, event):
        key = event.key()
        if key == Qt.Key.Key_Shift:
            self.update()
        if key in (Qt.Key.Key_Home, Qt.Key.Key_0):
            self.zoom_full()
            return
        if key == Qt.Key.Key_Escape and self.measure_pts:
            self.clear_measure()
            return
        if key == Qt.Key.Key_Escape and self._held is not None:
            self.clear_hold()
            return
        if key in (Qt.Key.Key_Backspace, Qt.Key.Key_Delete) and self.measuring():
            self.measure_pts.pop()
            self.update()
            return
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and self.measuring():
            self.finish_measure()
            return
        super().keyPressEvent(event)

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() in (QEvent.Type.PaletteChange, QEvent.Type.StyleChange,
                            QEvent.Type.FontChange):
            self._invalidate()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._dirty = True

    def contextMenuEvent(self, event):
        if self.mode == self.MODE_MEASURE and self.measuring():
            self.finish_measure()              # right-click finishes a measurement
            return
        menu = self.build_context_menu(self._event_pos(event))
        menu.exec(event.globalPos())

    def build_context_menu(self, pos):
        menu = QMenu(self)
        menu.addAction("Zoom full", self.zoom_full)
        near = self.marker_near(pos.x()) if pos is not None else None
        if near is not None:
            menu.addAction("Remove marker {}".format(self.marker_label(near)),
                           lambda i=near: self.remove_marker(i))
        if self.markers:
            menu.addAction("Clear markers ({})".format(len(self.markers)), self.clear_markers)
        if self.measure_pts:
            menu.addAction("Clear measurement", self.clear_measure)
        if self.series or self.length > 0:
            menu.addAction("Clear plot", self.clearPlotRequested.emit)
        menu.addSeparator()
        self.add_export_actions(menu)
        return menu

    # -- export -----------------------------------------------------------------------

    def add_export_actions(self, menu):
        """Image export entries, shared by the dock's export button and the
        plot's context menu."""
        from . import icons
        menu.addAction(icons.icon("image"), "Save as PNG…", lambda: self.save_image("png"))
        menu.addAction(icons.icon("image"), "Save as JPEG…", lambda: self.save_image("jpg"))
        menu.addAction(icons.icon("svg"), "Save as SVG (vector)…", lambda: self.save_image("svg"))
        menu.addSeparator()
        menu.addAction(icons.icon("copy"), "Copy to clipboard", self.copy_image)

    def render_image(self, scale=EXPORT_SCALE, opaque=False):
        """The plot (without pointer overlay) as a QImage, ``scale`` times
        the on-screen resolution."""
        w, h = self.width(), self.height()
        fmt = QImage.Format.Format_RGB32 if opaque else QImage.Format.Format_ARGB32_Premultiplied
        img = QImage(max(1, int(w * scale)), max(1, int(h * scale)), fmt)
        img.setDevicePixelRatio(scale)
        img.fill(self._colors()["bg"])
        p = QPainter(img)
        try:
            self._paint_static(p, w, h, export=True)
        finally:
            p.end()
        self._dirty = True  # the on-screen cache keeps its own polylines
        return img

    def save_svg(self, path):
        from qgis.PyQt.QtSvg import QSvgGenerator
        gen = QSvgGenerator()
        gen.setFileName(path)
        gen.setSize(self.size())
        gen.setViewBox(QRectF(0, 0, self.width(), self.height()))
        gen.setTitle("Profile Plot")
        p = QPainter(gen)
        try:
            p.fillRect(QRectF(0, 0, self.width(), self.height()), self._colors()["bg"])
            self._paint_static(p, self.width(), self.height(), export=True)
        finally:
            p.end()
        self._dirty = True
        self.update()
        return True

    def export_to(self, path, fmt):
        fmt = fmt.lower()
        if fmt == "svg":
            return self.save_svg(path)
        if fmt in ("jpg", "jpeg"):
            return self.render_image(opaque=True).save(path, "JPG", 95)
        return self.render_image().save(path, "PNG")

    def save_image(self, fmt="png"):
        filters = {"png": "PNG image (*.png)", "jpg": "JPEG image (*.jpg *.jpeg)",
                   "svg": "SVG vector image (*.svg)"}
        path, _ = QFileDialog.getSaveFileName(self, "Export plot image", "profile." + fmt,
                                              filters[fmt])
        if not path:
            return False
        exts = {"png": (".png",), "jpg": (".jpg", ".jpeg"), "svg": (".svg",)}[fmt]
        if not path.lower().endswith(exts):
            path += exts[0]
        return self.export_to(path, fmt)

    def copy_image(self):
        (QGuiApplication.clipboard() or QApplication.clipboard()).setImage(self.render_image())
