# Profile Plot

**Fast raster profiles for QGIS.** Press one shortcut, click a line on the map, and the
profile of every raster you picked appears straight away: LiDAR DEMs, flood water surfaces,
design surfaces and so on. It updates live while you draw, and the finished profile is at each
raster's native resolution.

![Profile Plot: a creek cross-section with LiDAR terrain and two flood surfaces](docs/images/window_crosshair.png)

**A 10 km profile across a 1 m LiDAR DEM with a flood surface.** In the build container the
plot appeared about 65 ms after the line was set and was complete, all 10,432 native cells,
in about 90 ms:

![A 10 km DEM profile](docs/images/mockup_10km.png)

**Zoom in on the same profile: the line passes through every 1 m cell value:**

![Native 1 m cells at the river crossing](docs/images/mockup_10km_zoom.png)

The profile is drawn as a smooth elevation line through the raster cell values. If you prefer
to see each cell as a flat step, choose *Profile line: Steps* in Settings.

---

## Contents

1. [Features](#features)
2. [Install](#install)
3. [Quick start](#quick-start)
4. [Assign your shortcut](#assign-your-shortcut)
5. [Drawing a line](#drawing-a-line)
6. [The dock, part by part](#the-dock-part-by-part)
7. [Snapping](#snapping)
8. [Reading the plot](#reading-the-plot)
9. [Measuring in the plot](#measuring-in-the-plot)
10. [3D Plot](#3d-plot)
11. [Sampling modes](#sampling-modes)
12. [Length, ΔZ and average slope](#length-δz-and-average-slope)
13. [Table and CSV export](#table-and-csv-export)
14. [Exporting the line and the plot](#exporting-the-line-and-the-plot)
15. [Settings](#settings)
16. [Rasters, CRSs and accuracy](#rasters-crss-and-accuracy)
17. [Speed](#speed)
18. [Troubleshooting](#troubleshooting)
19. [Development](#development)

---

## Features

* **One action, one shortcut.** The toolbar icon and the shortcut you assign open the dock and
  start drawing. If the dock is already open, they start a new line.
* **Live while drawing.** The plot follows the mouse, including the segment from the last vertex
  to the cursor.
* **Stays in draw mode.** After you finish a line, the next click starts a new profile.
* **Any number of rasters on one chainage.** DEMs and water surfaces in any CRS and at any
  resolution share one chainage axis.
* **Native-cell sampling.** Every cell the line crosses is kept, including a short diagonal clip
  through a narrow kerb or embankment. Optional 1 cm stations, with or without bilinear
  interpolation.
* **Hover and crosshair inspection.** Hover shows a vertical guide with every plot's value;
  double-click to leave as many numbered markers as you like, which also appear on the map.
  Crosshair always sits on a plotted line and shows its chainage and elevation.
  A yellow dot marks the same station on the map.
* **Measure in the plot.** Click points on the plot to read Total Length, Δ Distance,
  Δ Elevation and Slope. A crosshair moves freely and snaps onto a curve when you are close.
* **3D Plot.** Draw an area on the map and see the DEM, and any water surfaces, inside it in
  3D in your web browser: pan, rotate, zoom and vertical exaggeration. Choose the terrain once
  in 3D options. Tick **Map** to lay your QGIS map (a street map, aerial photo, cadastre,
  whatever is showing) on the ground. It works offline, apart from online map layers.
* **Your rasters stay.** Closing the dock clears the plot but keeps the raster list until you
  close the project (optional in Settings).
* **Optional slope layer.** Live length, ΔZ and average slope, in % or m/m.
* **Exports.** A table tab with CSV export, the line as a temporary layer, and the plot as PNG,
  JPEG, SVG or clipboard.
* **No extra installs.** It uses only what ships with QGIS (Qt, numpy, GDAL) and works offline.

## Install

**Requirements:** QGIS 3.34 or newer, including QGIS 4 (Qt6).

The repository root *is* the plugin (`__init__.py`, `plugin.py`, `metadata.txt`, `icon.svg`,
`core/`, `ui/`, `icons/`), so any of these work:

| Method | Steps |
|---|---|
| Plugin ZIP (recommended) | `python3 scripts/package.py` writes `dist/profile_plot-1.1.zip` (top folder `profile_plot`, without tests and docs). In QGIS: *Plugins ▸ Manage and Install Plugins ▸ Install from ZIP*, choose it, then *Install Plugin*. |
| GitHub *Download ZIP* | *Code ▸ Download ZIP* on GitHub, then *Install from ZIP* as above. QGIS installs it as `profile-plot-main`. |
| Git clone | Clone into your plugins folder as `profile_plot`: `git clone https://github.com/irenejaya/profile-plot.git profile_plot`. Find the plugins folder with *Settings ▸ User Profiles ▸ Open Active Profile Folder*, then `python/plugins`. Enable **Profile Plot** in the Plugin Manager. |

Use one method only. Installing a second way adds a second copy (for example `profile_plot`
and `profile-plot-main`), so uninstall the first one before switching.

After installing, the **Profile Plot** icon appears on its own **Profile Plot** toolbar (show
or hide it under *View ▸ Toolbars*) and under *Raster ▸ Profile Plot*.

## Quick start

1. **Open:** click the Profile Plot icon on the Profile Plot toolbar. The dock opens at the
   bottom of the window.
2. **Add rasters:** select your raster(s) in the Layers panel and click the green **+**. They
   are added straight away, with no dialog. You can also drag layers into the dock from the
   Layers panel or the Browser. With no raster selected, **+** opens a list of the project's
   rasters plus *Browse files…*.
3. **Draw:** click the icon again (or press your shortcut, or click **Draw line**). Click
   points on the map, then right-click to finish.

The profile is ready as soon as you finish, usually within a fraction of a second. To check
another spot, just click on the map again.

**Closing the dock clears the plot:** the line, the plot, the table, markers and measurement
are cleared, so the next time you open it you draw a new line. The raster list, the slope layer
and 3D options stay until you close the project (or open another one). To have the dock start
completely empty each time, untick *Keep the rasters when the dock is closed* in
[Settings](#settings). Your Settings are always kept.

## Assign your shortcut

The toolbar icon and **Draw line** share one action, **Profile Plot**. It has **no default
key**, so it never clashes with your existing shortcuts.

1. Open *Settings ▸ Keyboard Shortcuts*.
2. Search for **Profile Plot**.
3. Click *Change*, press your keys (for example `Ctrl+Alt+L`), then *OK*. QGIS warns you if
   the keys are already in use.

What the shortcut does:

| Dock state | Shortcut / icon does |
|---|---|
| closed | opens the dock and starts drawing |
| open | starts a new line |
| open, no rasters yet | keeps the dock open and points you to **+** |

The assigned keys are shown in the icon's and the **Draw line** button's tooltips.

## Drawing a line

| Action | How |
|---|---|
| Add a vertex | left-click. Clicks go exactly where you click unless the dock's **Snapping** icon is on, see [Snapping](#snapping). |
| Undo the last vertex | Backspace (or Delete) |
| Finish | right-click (or Enter) |
| Cancel the line in progress | Esc |
| Leave the tool | Esc with no line in progress, or pick another map tool |
| New profile after finishing | just click again: the tool stays active |
| Profile an existing line | click **Plot selected line**, then click a line feature on the map |
| Clear the plotted line | right-click the plot ▸ *Clear plot* (your rasters stay) |

While you draw, the finished part of the line is solid magenta and the moving part is dashed.
By default only the line is drawn. To mark the start (**A**, chainage 0) and the end (**B**),
tick *Show A / B labels on the map line* in Settings. The line stays on the map until you start
a new line or close the dock.

## The dock, part by part

![Dock with crosshair](docs/images/dock_hover.png)

### Toolbar (left to right)

| Button | What it does |
|---|---|
| ☰ Rasters | Shows or hides the raster list (compact layout). |
| **Draw line** | Starts line capture. Same action as the plugin icon and your shortcut. |
| **Plot selected line** | Click it, then click a line feature on the map to plot it. The button stays pressed so you can click more lines; Esc or another map tool stops. Picks the nearest line within QGIS's search radius, from the active layer first, then any visible line layer. Layer selections are not changed. Curved lines are segmentised; for a multipart line the first part is used. |
| **3D Plot** | Draw an area on the map straight away; the rasters inside it open in 3D in your web browser. See [3D Plot](#3d-plot). |
| 3D options (mountain and gear icon) | Which raster is the terrain (DEM surface) and which others 3D Plot shows. Set once; every area you draw uses it. See [3D options](#3d-options). |
| **Hover** / **Crosshair** / **Measure** | What the pointer does in the plot, see [Reading the plot](#reading-the-plot) and [Measuring in the plot](#measuring-in-the-plot). Hover is the default; Hover or Crosshair is remembered, Measure is not. |
| Snapping (QGIS magnet icon) | Snaps the profile line's clicks while drawing. Off each time the dock opens. See [Snapping](#snapping). |
| Zoom full | Fits the whole profile. |
| Export line to temporary layer (scratch-layer icon) | Adds a temporary layer *Profile alignment* with the original vertices, direction and CRS. Enabled once a line is finished. |
| Export plot image ▾ | Click the icon to save a PNG. The arrow offers PNG, JPEG, SVG (vector) or *Copy to clipboard*. |
| Settings (gear) | Legend, units and slope unit, see [Settings](#settings). |

### Raster table

| Column | Meaning |
|---|---|
| **Name** (tick, colour, name) | Tick to show or hide the curve. Click the colour box to choose any colour with the QGIS colour picker. |
| **Δx** | Resolution (cell size) of the raster, in its CRS units. |

* **Add:** select raster(s) in the Layers panel and click **+**; they are added at once.
  With nothing selected, **+** opens a list of project rasters and *Browse files…*. You can
  also drag layers from the Layers panel or Browser.
* **Reorder:** drag rows. The table and CSV follow this order.
* **Row menu (right-click):** *Band* (for multi-band rasters), *Move up/down*,
  *Change colour…*, *Remove*.
* **Preset colours**, in the order you add rasters:

  | Raster | Colour |
  |---|---|
  | 1st (DEM) | brown |
  | 2nd–6th (water levels) | blue, cyan, violet, orange, green |
  | 7th onwards | red |

  You can change any of them.
* The list stays when you close the dock and is cleared when you close the project (see
  *Keep the rasters when the dock is closed* in [Settings](#settings)). The panel
  keeps the width you give it: long names end in "…", and hovering over a name shows it in full.
  Drag the divider beside the plot to widen the panel.

### Slope layer

Below the raster table, choose which raster drives ΔZ and the average slope, or leave it as
**(none)**. When the raster list is hidden, the selector moves into the footer next to the
grade.

### Footer

`Length 100.00   ΔZ −1.45   Average slope −1.45% (1 in 69 falling)   …   Sampling [Native cells]`

ΔZ and the slope show only when a slope layer is selected and its curve is visible. See
[Length, ΔZ and average slope](#length-δz-and-average-slope).

![Compact layout](docs/images/dock_compact.png)

## Snapping

The **Snapping** icon (QGIS's magnet) in the dock toolbar controls snapping for drawing the
profile line only. It is **off** each time the dock opens.

| Icon | Clicks while drawing a profile line |
|---|---|
| off | go exactly where you click, even if QGIS snapping is on for editing |
| on | snap using your project's snapping setup (layers, vertex/segment type, tolerance from *Project ▸ Snapping Options*), even if QGIS's own snapping button is off |

The icon never changes QGIS's own snapping, so your editing is not affected.

## Reading the plot

| Mode | Tooltip | Shown |
|---|---|---|
| **Crosshair** | `x[50.00], y[78.50]` on translucent white. The crosshair always sits on a plotted line: at the pointer's chainage, the line nearest the mouse vertically, so moving up and down hops between the DEM and the water surfaces. A ring in that line's colour marks the point. Where no raster has data, only the vertical guide and `y[NoData]` show. | while the pointer is in the plot, then stays where you left it |
| **Hover** | A dashed vertical guide at the pointer. A box at the top lists the value of each plot at that chainage: a coloured dot and the value, highest first, no names. The chainage itself shows in a dark label on the X axis. **Double-click** to leave a marker there (see [Markers](#markers)). | while the pointer is in the plot, then stays where you left it |

* **Stays where you leave it:** move the pointer off the plot, for example to the map or the
  table, and the hover or crosshair stays at the last spot, values included. It keeps that
  chainage when you zoom or pan, and follows the pointer again as soon as it is back over the
  plot. Esc (click the plot first) removes it, and so do Measure, a new line, Clear plot and
  closing the dock.
* **Map marker:** in both modes a yellow dot marks the same station on the map line, even on a
  line you are still drawing. It stays with the hover or crosshair when the pointer leaves the
  plot.
* **Legend** (off by default; turn on in Settings): a corner box listing each raster and its
  value at the pointer.
* **Line:** a smooth line through the raster cell values (default), or flat steps, one per cell
  (Settings ▸ Profile line). Zoomed out, the drawing is simplified to a few points per screen
  column. The kept points stay at their true chainage, so the line looks the same as at full
  resolution and narrow spikes are not lost. The tooltip and legend show the cell's own value,
  so they match the table and CSV.
* **Grid:** labelled lines, plus a light minor grid (every 1 m where it is legible, otherwise a
  regular subdivision).
* **Gaps:** NoData breaks a curve. Gaps stay visible at every zoom level.
* **Preview label:** *Preview from overview — refining…* appears while full-resolution values
  are still loading. See [Speed](#speed).

| Navigation | Effect |
|---|---|
| mouse wheel | zoom around the pointer |
| Ctrl + wheel | zoom chainage only |
| Shift + wheel | zoom elevation only |
| drag | pan |
| double-click | Hover: add a marker. Crosshair: fit the whole profile. Measure: finish the measurement. |
| Home or Zoom full | fit the whole profile |
| right-click | *Zoom full*, *Remove marker N* (on a marker), *Clear markers*, *Clear measurement* (when there is one), *Clear plot* and the image export options |

**Clear plot** removes the plotted line from the plot and the map, along with the table, markers
and measurement. Your rasters stay in the list, ready for the next line.

### Markers

To remember a station, double-click in **Hover** mode. A marker stays there:

* a solid vertical line in the plot, with the same values box Hover showed (one coloured dot and
  value per raster) and a numbered chainage label, e.g. `2 · 50.00`;
* a matching numbered dot on the profile line on the map.

Add as many markers as you like. Their values are read from the current profiles, so they
update if the profile changes (sampling mode, a raster added or hidden). Markers can only be
added in Hover mode, but they stay visible in Crosshair and Measure.

| Remove | How |
|---|---|
| one marker | right-click on its line ▸ *Remove marker N* (the others are renumbered) |
| all markers | right-click ▸ *Clear markers* |

A new profile line, or closing the dock, also clears the markers. Markers are part of the
cached plot image, so even many of them don't slow down pointer moves.

![Markers in the plot and on the map](docs/images/window_markers.png)

## Measuring in the plot

Pick **Measure** (QGIS's ruler icon) next to Hover and Crosshair, then:

| Action | How |
|---|---|
| Aim | a red dashed crosshair follows the pointer freely. Within a few pixels of a curve (in any direction, so steep banks too) it snaps onto the curve and a ring in the curve's colour shows it; the tooltip gives the point's chainage and elevation. Hold **Shift** to keep it free. |
| Add a point | click in the plot: the point goes exactly where the crosshair is. |
| Finish | right-click, double-click or Enter |
| Undo the last point | Backspace |
| Clear | Esc, or right-click ▸ *Clear measurement* |
| New measurement | click again after finishing |
| Pan while measuring | drag (a drag never adds a point) |

A box beside the line shows the measurement and updates live as you move the mouse:

| Value | Meaning |
|---|---|
| Total Length | Length along the measured line: √(Δchainage² + Δelevation²) summed over its segments |
| Δ Distance | Horizontal distance between the first and last point (chainage) |
| Δ Elevation | Rise from the first to the last point along increasing chainage (negative = falling) |
| Slope | Δ Elevation ÷ Δ Distance, in % or m/m (Settings ▸ Slope unit) |

The measurement stays on the plot when you switch back to Hover or Crosshair. It is cleared by
Esc, by a new profile line, or by closing the dock.

![Measuring in the plot](docs/images/dock_measure.png)

![Legend switched on](docs/images/dock_legend.png)

## 3D Plot

See the rasters inside an area in 3D: the ground with the water surfaces over it.

![3D Plot: a 1 m LiDAR DEM with a flood surface, in the web browser](docs/images/3d_plot.png)

1. Click **3D Plot** (next to *Plot selected line*). The first time, [3D options](#3d-options)
   opens: choose which raster is the terrain and click OK. Nothing is chosen for you.
2. Draw the area on the map: **click** to add corners, **right-click** (or Enter) to finish,
   **Backspace** to undo the last corner, **Esc** to cancel. At least three corners are needed.
   Afterwards the map tool you had before comes back. The message bar names the terrain raster
   it will use.
3. QGIS reads the rasters in the background (progress shows in the QGIS task bar and QGIS stays
   usable), then the 3D view opens in a new tab of your default web browser.
4. Draw another area whenever you like: click **3D Plot** again. It goes straight to drawing,
   with the same [3D options](#3d-options).

### 3D options

The icon-only button right after **3D Plot** opens *3D options*. The first 3D Plot opens it
too:

![3D options](docs/images/3d_options.png)

* **Terrain (DEM surface):** the raster drawn as the ground, shaded by height. It starts as
  *Choose a raster…*, and OK waits until you pick one. If the terrain raster is later removed
  from Profile Plot, the next 3D Plot asks again.
* **Also show:** the other rasters (for example water levels), drawn see-through in their
  Profile Plot colours over the terrain. Untick the ones you don't want. Rasters added later are
  shown until you untick them.

3D Plot uses these for every area you draw, until you change them or close the project
(or close the dock with *Keep the rasters when the dock is closed* off).

In the browser:

| Do | To |
|---|---|
| left-drag | pan |
| right-drag | rotate |
| scroll | zoom (towards the pointer) |
| double-click, **Home**, or the corner button | zoom to the whole area, keeping the viewing angle |
| *Vertical exaggeration* slider | stretch heights 1× to 10× (starts at 4.5×) |
| *Overlay opacity* slider | how see-through the surfaces after the first are |
| ticks in the panel | show or hide each surface |
| *Map* tick box | lay the QGIS map on the ground (see [Map on the surface](#map-on-the-surface)) |
| *Reset view* | back to looking north from the south |

What to know:

* **What is read:** only the cells inside the area. Each raster is read once, in one go, and
  GDAL does the reading and resampling. A raster in another CRS is reprojected on the fly.
  Where a raster has no data, or is outside the area, nothing is drawn.
* **Point cap and resampling:** each surface has at most about 300,000 points. A small area is
  shown at the raster's own resolution. A large area over a fine DEM is resampled to a coarser
  grid automatically, so the 3D view stays smooth on laptop graphics. The panel shows the grid
  and cell size used.
* **Units:** the 3D view is in metres: in the terrain raster's CRS when it is projected in metres,
  otherwise in your map's CRS, or a local transverse Mercator when that is geographic.
* **Light:** nothing for 3D is loaded until you click **3D Plot** or **3D options**, and no map is
  drawn until you tick **Map**. Drawing happens in the browser, outside QGIS, and only when
  something changes, so it can't freeze QGIS.
* **Nothing saved:** only the latest surface, and its map if you ticked **Map**, is kept, in
  memory, and nothing is written to disk or cached. Closing the dock drops it; a browser tab that
  is already open keeps what it shows.
* **Offline and private:** QGIS serves the page itself on `127.0.0.1` only, with a random key in
  the address, and the 3D library is included with the plugin, so no internet is needed and no
  other page or program can read it. **Map** uses your QGIS layers, so online ones such as
  OpenStreetMap need internet, as they do in QGIS; QGIS fetches their tiles as it does for its own
  map, and nothing else leaves your computer.
* **Browser:** any current Chrome, Edge or Firefox with WebGL.

### Map on the surface

Tick **Map** in the 3D panel and QGIS draws the layers showing on its map canvas over the
surface's area, for example an OpenStreetMap or other XYZ layer, aerial photos, cadastre or
roads. The viewer lays that image on the terrain in place of the height colours. Hills still
show through the shading.

* The rasters shown in 3D (the terrain and the others ticked in [3D options](#3d-options)) are
  left out, because the 3D view draws those itself. Profile Plot's line and markers on the map
  are not layers, so they aren't in it either; an exported *Profile alignment* layer is, like
  any other layer you have showing.
* The image is drawn north up in the 3D view's CRS (see *Units* above), at up to 4096 pixels
  across and never finer than 0.1 m per pixel. That's about 0.25 m per pixel for a 1 km wide
  area and 2.5 m for 10 km, so a large area's map is coarser. Labels and line widths come out
  the size they are on the QGIS map zoomed to the area.
* Drawing takes a second or a few, longer the first time an online layer fetches its tiles.
  The panel says *QGIS is drawing the map…* meanwhile.
* The map is a snapshot. Every tick of **Map** has QGIS draw it again, so after you turn layers
  on or off in QGIS, untick and tick **Map** to update it. The previous map stays up while the
  new one is drawn.
* The map lies on the terrain only. The other surfaces stay see-through over it, and *Overlay
  opacity* still sets how see-through they are. Ticking **Map** shows the terrain again if you
  had hidden it.
* **Map** is off each time the page opens. If no layer is left to draw, it unticks and says so.

## Sampling modes

Choose in the footer's **Sampling** box. Your choice is remembered.

| Mode | What you get | Use it for |
|---|---|---|
| **Native cells** (default) | Every cell the line crosses over a positive distance, with its entry and exit chainage. Corner-only touches are ignored. Drawn as a smooth line through the cell values, or as steps (Settings). | Checking the DEM as it really is, without interpolation. |
| **1 cm stations** | A value every 0.01 m (0.00, 0.01, 0.02, …) plus the end station, taken from the cell under each station. A 100 m line gives 10,001 stations. | Fixed-interval output for other software. |
| **1 cm bilinear** | The same stations, bilinearly interpolated between cell centres. Labelled *(bilinear)* and drawn dashed. | Smooth surfaces; interpolated values are always labelled. |

Cell edges are half-open: a point exactly on an edge belongs to the cell on its right or
below.

## Length, ΔZ and average slope

* **Length:** horizontal chainage length, measured along every bend of the line.
* **ΔZ:** the elevation difference along the line on the slope layer, end value − start value
  (B − A). `ΔZ −1.02` means B is 1.02 m lower than A.
* **Average slope:** signed net grade, (end − start) ÷ length, over the whole line, in % or m/m
  (see Settings).

| Example | Result |
|---|---|
| 82.00 → 80.55 over 100 m | `−1.45% (1 in 69 falling)` or `−0.0145 m/m` |
| same line drawn the other way | `1.45% (1 in 69 rising)` |
| flat | `0.00%` |
| an end outside the raster, or on NoData | *unavailable* |
| valid ends, NoData in between | value plus *endpoint grade across gap, coverage 87%* |
| values still loading | value plus *(preview)*. A preview grade is never shown as final. |

## Table and CSV export

![Table tab](docs/images/dock_table.png)

The **Table** tab is a plain X / Y table:

* **X:** the chainage. Its heading follows your X-axis title (Settings), default *Chainage*.
* **Y columns:** one per visible raster, named after it, in raster-table order.

| Sampling | Rows |
|---|---|
| Native cells | Chainage 0, then the centre of every stretch where no raster changes cell (the points the plot line goes through), then the end of the line |
| 1 cm modes | one row per station (0.00, 0.01, … and the end) |

Gaps show as `NoData`. When units are on, headings carry them, for example `Chainage (m)` and
`LiDAR DEM (m AHD)`.

**Copying** (pastes straight into Excel as cells: tab-separated, with headings, values at the
full precision of the source raster):

| Action | Copies |
|---|---|
| **Copy** button (left of Export CSV) | the whole table |
| **Ctrl+C** | the selected cells. Click and Shift+click a block, click a heading for a column, Ctrl+click to add more. A single cell copies just its value. |
| **Ctrl+A** then **Ctrl+C** | the whole table |
| right-click | *Copy selection*, *Copy whole table*, *Select all* |

**Export CSV** writes every row with the same columns. Copy and Export CSV are enabled once all
values are final.

## Exporting the line and the plot

| Export | Result |
|---|---|
| Export line to temporary layer | Memory layer *Profile alignment*: original vertices, direction and CRS, plus `length_m` and `vertices` fields. |
| Save as PNG / JPEG | The plot at 2× screen resolution, without the pointer overlay. |
| Save as SVG | Vector image for reports; editable in Inkscape or Illustrator. |
| Copy to clipboard | Paste straight into email, Word or PowerPoint. |

Images match what you see, including markers and the legend if it's on. The live
pointer readout and a measurement are not included.

![Export menu](docs/images/export_menu.png)

## Settings

![Settings](docs/images/settings.png)

| Setting | Default | Effect |
|---|---|---|
| Show legend | off | Corner box with each raster and its value at the pointer. |
| Show A / B labels on the map line | off | Marks the start (A) and end (B) of the line on the map. Off: only the line. |
| Profile line | Smooth line | *Smooth line* through the cell values, or *Steps (native cells)*. |
| X-axis title | Chainage | Title under the plot. Leave it empty to return to the default. |
| Y-axis title | Elevation | Title beside the plot. Leave it empty to return to the default. |
| Show units | off | Adds `m` to the X axis and your elevation unit to the Y axis, plus units in the tooltips, footer, table and CSV headings. |
| Elevation unit | `m` | Label used when units are shown, e.g. `m AHD`, `ft`. |
| Slope unit | % | Average slope in % or m/m. |
| Keep the rasters when the dock is closed | on | On: closing the dock clears the plot but keeps the raster list, the slope layer and 3D options until the project is closed. Off: closing the dock clears everything, so it reopens empty. |

Settings, the inspection mode and the sampling mode are remembered between sessions. The line
and the plot are not: closing the dock clears them. The raster list is kept while the project
is open (see above), never saved in the project or between QGIS sessions.

## Rasters, CRSs and accuracy

* **Supported data:** any raster QGIS can open. Files GDAL reads directly are fastest: GeoTIFF
  and COG, VRT, ESRI ASCII, `.flt`, ECW, NetCDF and so on, on local disks or network drives.
  Other sources (WCS, databases) are read through QGIS.
* **Chainage CRS:** distances are measured in a local projected CRS in metres:
  * your map CRS when it's projected in metres (e.g. MGA / UTM);
  * otherwise (geographic or Web Mercator) a transverse Mercator centred on the line.
* **Mixed CRSs:** each raster is sampled in its own CRS. The line is densified wherever the
  transformation bends it (within 0.05 pixel), and cell crossings are mapped back to the common
  chainage.
* **Grids:** rotated and rectangular pixels are handled through the full geotransform.
* **Values honoured:** band scale and offset, masks, source NoData, and QGIS's
  *use source NoData* / *additional NoData* settings for each layer.
* **File changes:** if a raster file is rewritten (e.g. you re-run a flood model), the next line
  picks up the new values.

## Speed

How Profile Plot keeps the plot instant:

* **Reads only what's needed.** Only the raster tiles the line touches are read, aligned to the
  file's internal blocks, and decoded tiles are cached (384 MB cap). Worker threads do the
  reading; interactive work goes first, and long lines are split so all cores help.
* **Samples incrementally.** Finished segments are cached, and only the moving segment is
  resampled.
  * Very long moving segments show a labelled preview (from overviews, or sparse samples) and
    refine to full resolution when the mouse rests.
  * After a click, the preview stays on screen until full resolution arrives, so the plot never
    flashes empty.
* **Never shows stale data.** A late result from an older line is never displayed.
* **Repaints cheaply.** Axes and curves are cached as an image, so moving the pointer only
  repaints the tooltip, crosshair and readout. Zoomed out, each screen column keeps the first,
  min, max and last values of each continuous run, so spikes survive.

**Benchmark** (`scripts/benchmark.py`): two 1 km × 10 m rasters at 1 cm, i.e. 100,000 ×
1,024 px, tiled and compressed. Measured in the build container (4-core Xeon 2.1 GHz, QGIS
3.34, headless), not a desktop, so your numbers will differ:

| Measure (target) | p50 | p95 |
|---|---|---|
| Pointer → station guide (≤ 16 ms) | 0.8 ms | 1.2 ms |
| Map edit → first preview, tail up to 1 km (≤ 100 ms) | 37 ms | 51 ms |
| 1 km, two 1 cm grids → final values, warm (≤ 1 s) | 208 ms | 269 ms |
| 1 km, two 1 cm grids → final values, cold cache | 582 ms | 715 ms |

The 10 km mock-up above (1 m DEM plus a 5 m flood surface) took about 65 ms to the first plot
and 90 ms to all native values.

**3D Plot** on the same 1 m DEM (10.4 km × 2.6 km, 27 million cells), measured the same way:

| Area | Grid | Reading (first time / again) |
|---|---|---|
| 300 m × 200 m | 300 × 200 at 1 m (the DEM's own cells) | 11 ms again (the very first read includes opening the file) |
| 9 km × 2.4 km, concave | 1,061 × 283 at 8.5 m (300,000-point cap) | 200 ms / 13 ms |
| the screenshot above: DEM and flood surface, 3 km | 754 × 399 at 4.6 m | 309 ms / 47 ms |

The browser drew that screenshot (255,778 points, about 600,000 triangles) in 0.7 s with
software rendering and no graphics card; a laptop GPU is faster.

**Map** in the test area (two local vector layers): QGIS drew the 499 × 300 px map in about
0.02 s, and it showed in the browser about 0.7 s after the tick, most of that the viewer's
half-second wait before asking again. Online layers take longer, mostly fetching tiles.

## Troubleshooting

| You see | Why / what to do |
|---|---|
| What is ΔZ in the footer? | End minus start elevation of the slope layer (B − A). Shown only when a slope layer is selected. |
| How do I see which end is chainage 0? | Tick *Show A / B labels on the map line* in Settings: A is the start (chainage 0), B the end. |
| *Average slope unavailable* | An end of the line is outside the slope raster or on NoData. Move the ends onto data. |
| *endpoint grade across gap, coverage …* | The ends are valid but the line crosses NoData. The grade uses the two ends. |
| *Preview from overview — refining…* | Full-resolution values are still loading (large rasters, network drives). It disappears when done; Export CSV waits for it. |
| No ΔZ or slope in the footer | No slope layer is selected, or its curve is hidden. |
| The icon only opens the dock | No rasters are added yet. Click **+** first. |
| *Cannot read this raster* | The source isn't readable. Check the file path or connection in the layer's properties. |
| Shortcut does nothing | Assign it first (see [Assign your shortcut](#assign-your-shortcut)), or check for a clash in *Keyboard Shortcuts*. |
| `Couldn't load plugin 'profile-plot/profile_plot'` / `No module named 'profile-plot/profile_plot'` | An older copy of this repository, from when the plugin sat in a subfolder, was installed. Close QGIS and delete the folder `profile-plot` from `…\QGIS3\profiles\default\python\plugins`. Then install again using one of the methods in [Install](#install). |
| 3D Plot: the browser does not open | QGIS shows the address in the message bar: copy it into your browser. |
| 3D Plot: *could not start 3D graphics (WebGL)* | Use a current Chrome, Edge or Firefox, with hardware acceleration on. |
| 3D Plot: *Could not load the 3D surface from QGIS* after reloading the tab | The dock was closed, or QGIS restarted. Draw the area again. |
| 3D Plot: long raster names | The panel in the browser shows each name in full, wrapped over two lines if needed. |
| 3D Plot, Map: *No layers are shown on the QGIS map apart from the rasters in this 3D view* | Map draws your other layers only. Turn on a street map, aerial photo or other layer in QGIS, then tick **Map** again. |
| 3D Plot, Map: a layer I just turned on is missing | The map is a snapshot. Untick and tick **Map** to have QGIS draw it again. |
| 3D Plot, Map: *This 3D view is out of date* | You drew a newer area since this tab opened. Reload the tab. |
| 3D Plot, Map: *Could not reach QGIS* | The dock was closed, or QGIS was closed. Draw the area again. |
| 3D Plot, Map: the map is blurry | A large area gets coarser map pixels (at most 4096 across). Draw a smaller area. |
| 3D Plot looks coarse | A large area is resampled to keep about 300,000 points per surface. Draw a smaller area to see finer detail. |
| Plugin Manager says the version is older | You installed a test build with a higher number. Uninstall Profile Plot, then install the ZIP. Your settings are kept. |

## Development

```bash
# unit tests (tests/) + headless QGIS tests (tests/qgis/, needs the QGIS Python bindings);
# the 3D browser test also needs Node.js with the playwright package, otherwise it is skipped
QT_QPA_PLATFORM=offscreen python3 -m pytest tests

# speed benchmark (writes ~1 GB of 1 cm test rasters to OUT_DIR)
QT_QPA_PLATFORM=offscreen python3 scripts/benchmark.py /tmp/pp-bench

# screenshots for this README
QT_QPA_PLATFORM=offscreen python3 scripts/screenshot.py /tmp/pp-shots
QT_QPA_PLATFORM=offscreen python3 scripts/mockup_10km.py /tmp/pp-10km
QT_QPA_PLATFORM=offscreen python3 scripts/screenshot_3d.py /tmp/pp-10km   # needs Node + playwright

# installable ZIP in dist/
python3 scripts/package.py
```

### Project layout

The layout follows the usual QGIS plugin repository shape: the root is the plugin package.

| Path | Role |
|---|---|
| `__init__.py` | QGIS entry point (`classFactory`) |
| `plugin.py` | The shared action, the Profile Plot toolbar and the Raster menu entry |
| `metadata.txt`, `icon.svg` | Plugin metadata and icon |
| `core/sampling.py` | Pure-numpy kernels: grid traversal, stations, bilinear, grade |
| `core/readers.py` | GDAL / QGIS tile reading, tile cache, dataset pool |
| `core/engine.py` | Worker threads with priorities and cancellation |
| `core/session.py` | Rasters, the line, background jobs, profile assembly, reset |
| `core/assembly.py` | Joins pieces into profiles; grade; table rows |
| `core/geometry.py` | CRS choice, chainage, densified pixel-space pieces |
| `core/export.py` | Temporary layer export and the CSV writer |
| `core/surface.py` | 3D Plot: reads the rasters inside the area onto one grid (point cap, polygon mask, float32) and lays out the Map image |
| `core/settings.py` | Stored preferences |
| `core/compat.py` | Small helpers so one code base runs on Qt5 and Qt6 |
| `ui/dock.py` | The dock: toolbar, raster panel, plot, footer, table tab |
| `ui/plot_widget.py` | QPainter chart: cache, simplification, hover / crosshair, export |
| `ui/map_tool.py` | Line capture tool and the map overlay (line, A/B, marker) |
| `ui/raster_list.py` | Raster table, colour boxes, slope selector, Add raster dialog |
| `ui/table_view.py` | Table tab |
| `ui/settings_dialog.py` | The settings dialog |
| `ui/surface3d.py` | 3D Plot: 3D options dialog, area tool, background task, opening the browser, drawing the Map image |
| `ui/viewer_server.py` | The tiny local web server for the 3D view and its Map image (127.0.0.1, random key, no threads) |
| `viewer/` | The 3D page (`index.html`, `viewer.js`) and three.js in `viewer/lib/three/` |
| `ui/icons.py`, `icons/` | Icons (QGIS theme icons where available) |
| `scripts/` | `package.py` (plugin ZIP), `benchmark.py`, `screenshot.py`, `mockup_10km.py`, `screenshot_3d.py` |
| `tests/` | Unit tests; `tests/qgis/` holds the headless QGIS tests and their harness; `tests/browser/` the 3D browser checks |
| `docs/images/` | Screenshots used in this README |

### What the tests cover

* Native-cell traversal against hand-built grids: a diagonal crest, the grid edge, a rotated
  grid, a NoData hole, offset water-surface cells, and a raster in another CRS.
* The −1.45 % grade example, including its sign flip.
* Agreement between the inspection readout and the CSV.
* Rapid redraws never restoring an older line.
* The shortcut tooltips.
* Exported vertices, direction and CRS.
* Settings, colours, tooltips, image export and the map marker, driven by real mouse events.
* Snapping with a real layer and project snapping setup, on and off independently of QGIS's own
  snapping button.
* Measuring with real mouse and keyboard events: curve snap, Shift, finish, undo, clear, pan;
  the measure crosshair (free, snapped to the nearest point of a curve on a steep bank, Shift,
  the guides drawn, a click adding exactly the crosshair's point).
* Crosshair always on a line, Hover markers in the plot and on the map (add, renumber on remove, clear,
  export, cleared by a new line and by closing the dock), and pointer moves staying under 16 ms
  with 50 markers.
* Hover and crosshair staying where the pointer left the plot, through zooms, and cleared by Esc,
  Measure and a new line.
* 3D Plot: the grid size and point cap, the polygon mask (concave, holes, partly outside the
  raster) against a point-by-point check, no-data, packing; 3D options (terrain drop-down,
  terrain read first for every area, cancel keeps the choice, rasters added later shown); the
  real flow straight to the area tool (undo, too few corners, Esc, previous tool restored) and
  the background read;
  a DEM in another CRS with a no-data hole; the local server's routes and refusals; closing the
  dock mid-read; and the page itself in headless Chromium (loads, no errors, starts at 4.5×,
  zoom to full extent keeps every corner on screen).
* 3D Map: the image layout (square pixels covering the mesh, the 4096 px cap, the 0.1 m floor);
  the map route (nothing drawn until asked, 202 while drawing, the JPEG, out-of-date, no-layer
  and closed-dock replies); a red street drawn on the QGIS map lying on the DEM's kerb in the
  image, in the heights and seen from above in the browser, also with the DEM in another CRS;
  and the tick box in headless Chromium (tick, untick, no layers, the last map at once then the
  new one, rapid toggling, an out-of-date tab, the dock closed while QGIS draws).
* The plugin ZIP layout, the own toolbar, closing the dock (rasters, slope layer and 3D options
  kept by default, everything cleared with the setting off) and closing the project.

## License

GPL-3.0, see [LICENSE](LICENSE).

The 3D view uses [three.js](https://threejs.org) 0.186.1, included unmodified in
`viewer/lib/three/` under the MIT licence (`viewer/lib/three/LICENSE`).
