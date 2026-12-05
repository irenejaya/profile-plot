// Drives the Map tick box of the 3D Plot viewer in headless Chromium
// (software WebGL) against the plugin's real server, and reports what
// happened as one line of JSON. Used by tests/qgis/test_surface3d.py.
//
//   node tests/browser/check_map.js URL CONTROL_DIR POINTS_JSON [align-only]
//
// POINTS_JSON is {"on": [[x, y], ...], "off": [[x, y], ...]}: points on a red
// street line of the QGIS map and points beside it, relative to the scene
// origin. Steps that need QGIS to change something (hide layers, draw a new
// area, close the dock) are asked for through CONTROL_DIR: this script writes
// cmd-N, the test does it in QGIS and writes ack-N.

const fs = require('fs');
const path = require('path');
const { chromium } = require('playwright');

const [url, dir, pointsJson, mode] = process.argv.slice(2);
const points = JSON.parse(pointsJson);
const sleep = (ms) => new Promise((resolve) => { setTimeout(resolve, ms); });
let step = 0;

async function ask(command) {
  step += 1;
  fs.writeFileSync(path.join(dir, `cmd-${step}`), command);
  const ack = path.join(dir, `ack-${step}`);
  for (let t = 0; t < 600; t++) {
    if (fs.existsSync(ack)) return fs.readFileSync(ack, 'utf8');
    await sleep(50);
  }
  throw new Error(`QGIS did not answer "${command}"`);
}

(async () => {
  const out = { errors: [], ok: false };
  const browser = await chromium.launch({
    args: ['--use-angle=swiftshader', '--enable-unsafe-swiftshader', '--ignore-gpu-blocklist'],
  });
  try {
    const page = await browser.newPage({ viewport: { width: 1000, height: 700 } });
    // The browser logs every 404/409 reply as a failed resource; those
    // replies are expected in the error steps, so they are counted apart.
    out.failedRequests = 0;
    page.on('console', (msg) => {
      if (msg.type() !== 'error') return;
      if (msg.text().startsWith('Failed to load resource')) out.failedRequests += 1;
      else out.errors.push(msg.text());
    });
    page.on('pageerror', (err) => out.errors.push(String(err)));

    const open = async () => {
      await page.goto(url);
      await page.waitForFunction(() => window.__viewer, null, { timeout: 30000 });
    };
    const state = () => page.evaluate(() => {
      const box = document.getElementById('show-map');
      const m = window.__viewer.ground.mesh.material;
      return {
        checked: box.checked,
        disabled: box.disabled,
        status: document.getElementById('map-status').textContent,
        map: m.map ? [m.map.image.width, m.map.image.height] : null,
        mapId: m.map ? m.map.uuid : null,
        vertexColors: m.vertexColors,
        tint: m.color.r,
        groundShown: window.__viewer.ground.mesh.visible,
      };
    });
    const mapReady = () => page.waitForFunction(() => {
      const m = window.__viewer.ground.mesh.material;
      return document.getElementById('map-status').textContent === '' && m.map;
    }, null, { timeout: 30000 });
    const setMap = async (on) => {
      if ((await state()).checked !== on) await page.click('#show-map');
    };
    const mapFailed = () => page.waitForFunction(() => {
      const box = document.getElementById('show-map');
      return !box.checked && document.getElementById('map-status').textContent !== '';
    }, null, { timeout: 30000 });

    await open();
    out.start = await state();
    out.size = await page.evaluate(() => window.__viewer.data.mapSize);

    // Tick: QGIS draws the map, which replaces the height colours. The
    // ground is hidden first: ticking Map shows it again.
    await page.evaluate(() => {
      const g = window.__viewer.ground;
      g.box.click();
    });
    out.groundHiddenBefore = !(await state()).groundShown;
    await page.click('#show-map');
    out.drawing = await state();
    let t0 = Date.now();
    await mapReady();
    out.firstMapMs = Date.now() - t0;
    out.ticked = await state();

    // Looking straight down: the red street lies where the QGIS map has it.
    out.align = await page.evaluate((pts) => {
      const v = window.__viewer;
      const { THREE, camera, renderer, scene, group } = v;
      const k = group.scale.z;
      const cx = pts.on.reduce((a, p) => a + p[0], 0) / pts.on.length;
      const cy = pts.on.reduce((a, p) => a + p[1], 0) / pts.on.length;
      const top = v.bounds.max.z * k;
      camera.up.set(0, 1, 0);
      camera.position.set(cx, cy, top + 60);
      camera.lookAt(cx, cy, 0);
      camera.updateMatrixWorld();
      group.updateMatrixWorld(true);
      renderer.render(scene, camera);
      const gl = renderer.getContext();
      const w = gl.drawingBufferWidth;
      const h = gl.drawingBufferHeight;
      const ray = new THREE.Raycaster();
      const down = new THREE.Vector3(0, 0, -1);
      const sample = ([x, y]) => {
        ray.set(new THREE.Vector3(x, y, top + 1000), down);
        const hit = ray.intersectObject(v.ground.mesh)[0];
        if (!hit) return null;
        const p = hit.point.clone().project(camera);
        const buf = new Uint8Array(4);
        gl.readPixels(Math.round((p.x + 1) / 2 * w), Math.round((p.y + 1) / 2 * h), 1, 1,
          gl.RGBA, gl.UNSIGNED_BYTE, buf);
        return [buf[0], buf[1], buf[2]];
      };
      const result = { on: pts.on.map(sample), off: pts.off.map(sample) };
      // the same at 1x, nearly flat: reported only, to judge MAP_TINT by
      group.scale.z = 1;
      group.updateMatrixWorld(true);
      renderer.render(scene, camera);
      result.offFlat = pts.off.map(sample);
      group.scale.z = k;
      group.updateMatrixWorld(true);
      return result;
    }, points);
    await page.evaluate(() => {
      window.__viewer.camera.up.set(0, 0, 1);
      document.getElementById('reset').click();
    });

    if (mode !== 'align-only') {
      // Untick: straight back to the height colours.
      await page.click('#show-map');
      out.unticked = await state();

      // No layers left to draw: the box unticks and says so.
      await ask('hide-basemap');
      await page.click('#show-map');
      await mapFailed();
      out.noLayers = await state();

      // Layers back, tick: the last map shows at once, then the new one.
      await ask('show-basemap');
      const before = out.ticked.mapId;
      await page.click('#show-map');
      out.retickAtOnce = await state();
      out.retickAtOnce.sameAsBefore = out.retickAtOnce.mapId === before;
      await mapReady();
      out.retick = await state();
      out.retick.newMap = out.retick.mapId !== before;

      // Rapid toggling ends in a clean state: 7 clicks from ticked end
      // unticked (nothing shows up later), 7 more end ticked with a map.
      for (let i = 0; i < 7; i++) await page.click('#show-map');
      await sleep(1500);
      out.rapidOff = await state();
      for (let i = 0; i < 7; i++) await page.click('#show-map');
      await mapReady();
      out.rapid = await state();

      // A new surface: this tab is out of date.
      await setMap(false);
      await ask('new-surface');
      await setMap(true);
      await mapFailed();
      out.stale = await state();

      // The new surface, then the dock closed while QGIS draws the map.
      await open();
      out.second = await state();
      fs.writeFileSync(path.join(dir, 'close-when-drawing'), '1');
      await setMap(true);
      await mapFailed();
      out.closed = await state();
    }
    out.ok = true;
  } catch (err) {
    out.errors.push(String(err && err.stack || err));
  } finally {
    await browser.close();
  }
  console.log(JSON.stringify(out));
})();
