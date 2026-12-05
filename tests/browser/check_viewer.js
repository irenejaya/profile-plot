// Loads the 3D Plot viewer in headless Chromium (software WebGL) and reports
// what happened as one line of JSON. Used by tests/qgis/test_surface3d.py.
//
//   node tests/browser/check_viewer.js URL [screenshot.png]
//
// Checks: the page loads, the loading overlay clears, no console errors,
// and "zoom to full extent" keeps every corner of the surface on screen
// (after rotating and zooming in, and with more exaggeration).

const { chromium } = require('playwright');

(async () => {
  const [url, shot] = process.argv.slice(2);
  const out = { errors: [], ok: false };
  const browser = await chromium.launch({
    args: ['--use-angle=swiftshader', '--enable-unsafe-swiftshader', '--ignore-gpu-blocklist'],
  });
  try {
    const page = await browser.newPage({ viewport: { width: 1100, height: 700 } });
    page.on('console', (msg) => { if (msg.type() === 'error') out.errors.push(msg.text()); });
    page.on('pageerror', (err) => out.errors.push(String(err)));
    const t0 = Date.now();
    await page.goto(url);
    await page.waitForFunction(() => window.__viewer || !document.getElementById('overlay').hidden &&
      document.getElementById('overlay').classList.contains('error'), null, { timeout: 30000 });
    out.overlay = await page.evaluate(() => {
      const o = document.getElementById('overlay');
      return o.hidden ? null : o.textContent;
    });
    if (out.overlay) {
      console.log(JSON.stringify(out));
      return;
    }
    // one frame drawn
    await page.evaluate(() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r))));
    out.loadMs = Date.now() - t0;
    out.stats = await page.evaluate(() => document.getElementById('stats').textContent);
    out.title = await page.evaluate(() => document.title);
    out.surfaces = await page.evaluate(() => window.__viewer.surfaces.map(
      (s) => ({ name: s.info.name, triangles: s.triangles, ground: s.ground })));
    const corners = () => page.evaluate(() => {
      const v = window.__viewer;
      const b = v.bounds;
      const k = v.group.scale.z;
      v.camera.updateMatrixWorld();
      const pts = [];
      for (let i = 0; i < 8; i++) {
        const p = v.camera.position.clone().set(i & 1 ? b.max.x : b.min.x, i & 2 ? b.max.y : b.min.y,
          (i & 4 ? b.max.z : b.min.z) * k).project(v.camera);
        pts.push([p.x, p.y]);
      }
      return pts;
    });
    const allOnScreen = (pts) => pts.every(([x, y]) => Math.abs(x) <= 1.0001 && Math.abs(y) <= 1.0001);
    out.startOnScreen = allOnScreen(await corners());
    out.startExag = await page.evaluate(() => window.__viewer.group.scale.z);
    Object.assign(out, await page.evaluate(() => {
      const panel = document.getElementById('controls');
      return {
        panelHeading: document.getElementById('title').textContent,
        panelNames: [...document.querySelectorAll('#surfaces .name')].map((n) => n.textContent),
        panelScrollsSideways: panel.scrollWidth > panel.clientWidth + 1,
      };
    }));
    out.startExagText = await page.evaluate(() => document.getElementById('exag-value').textContent);
    if (shot) await page.screenshot({ path: shot });
    // rotate + zoom in, raise the exaggeration, then Home = zoom to full extent
    await page.mouse.move(550, 350);
    await page.mouse.wheel(0, -1500);
    await page.mouse.down({ button: 'right' });
    await page.mouse.move(700, 300, { steps: 8 });
    await page.mouse.up({ button: 'right' });
    await page.evaluate(() => {
      const s = document.getElementById('exag');
      s.value = '6';
      s.dispatchEvent(new Event('input'));
    });
    out.zoomedOnScreen = allOnScreen(await corners());
    await page.keyboard.press('Home');
    out.homeOnScreen = allOnScreen(await corners());
    out.exag = await page.evaluate(() => window.__viewer.group.scale.z);
    await page.mouse.dblclick(550, 350);
    out.dblclickOnScreen = allOnScreen(await corners());
    out.ok = true;
  } catch (err) {
    out.errors.push(String(err));
  } finally {
    await browser.close();
  }
  console.log(JSON.stringify(out));
})();
