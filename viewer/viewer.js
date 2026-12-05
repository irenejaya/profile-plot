// 3D Plot: the surfaces chosen in Profile Plot inside a drawn area, served
// by the QGIS plugin from 127.0.0.1.
//
// The plugin sends scene.json (grid layout, origin, one entry per surface)
// and heights.bin (float32 heights, nx * ny per surface, rows from the north
// edge, NaN outside the area or where a raster has no data). Positions are
// relative to scene.origin, with z up. Each surface is one triangle mesh;
// triangles touching a NaN corner are left out, which removes both no-data
// holes and everything outside the area. The first surface is shaded like
// ground; the others (for example water levels) are see-through in their
// Profile Plot colours. Frames are drawn only when something changes.

import * as THREE from 'three';
import { MapControls } from 'three/addons/controls/MapControls.js';

THREE.Object3D.DEFAULT_UP.set(0, 0, 1);

const COLORS = { groundLow: 0x9fae84, groundHigh: 0xcbb08a };

const $ = (id) => document.getElementById(id);

function showOverlay(message, isError = false) {
  const overlay = $('overlay');
  overlay.textContent = message;
  overlay.classList.toggle('error', isError);
  overlay.hidden = false;
}

async function loadScene() {
  const response = await fetch('scene.json', { cache: 'no-store' });
  if (!response.ok) throw new Error(`scene.json: HTTP ${response.status}`);
  const data = await response.json();
  const bin = await fetch('heights.bin', { cache: 'no-store' });
  if (!bin.ok) throw new Error(`heights.bin: HTTP ${bin.status}`);
  const heights = new Float32Array(await bin.arrayBuffer());
  if (heights.length !== data.nx * data.ny * data.surfaces.length) {
    throw new Error('the heights do not match the grid');
  }
  return { data, heights };
}

// One surface as a triangle mesh; ``ground`` colours it by elevation.
function buildSurface(data, heights, index, ground) {
  const { nx, ny, dx, dy, x0, y0 } = data;
  const originZ = data.origin[2];
  const info = data.surfaces[index];
  const n = nx * ny;
  const h = heights.subarray(index * n, (index + 1) * n);
  const positions = new Float32Array(n * 3);
  const colors = ground ? new Float32Array(n * 3) : null;
  const span = Math.max(info.high - info.low, 1e-6);
  const lowColor = new THREE.Color(COLORS.groundLow);
  const highColor = new THREE.Color(COLORS.groundHigh);
  const color = new THREE.Color();

  for (let r = 0; r < ny; r++) {
    for (let c = 0; c < nx; c++) {
      const i = r * nx + c;
      const v = h[i];
      const valid = Number.isFinite(v);
      positions[i * 3] = x0 + c * dx;
      positions[i * 3 + 1] = y0 - r * dy;
      positions[i * 3 + 2] = valid ? v - originZ : 0;
      if (colors) {
        color.lerpColors(lowColor, highColor, valid ? (v - info.low) / span : 0);
        color.toArray(colors, i * 3);
      }
    }
  }

  // Two triangles per cell, each dropped where a corner has no data.
  const tri = new Uint32Array((nx - 1) * (ny - 1) * 6);
  let k = 0;
  for (let r = 0; r < ny - 1; r++) {
    for (let c = 0; c < nx - 1; c++) {
      const nw = r * nx + c;
      const ne = nw + 1;
      const sw = nw + nx;
      const se = sw + 1;
      const okNw = Number.isFinite(h[nw]);
      const okNe = Number.isFinite(h[ne]);
      const okSw = Number.isFinite(h[sw]);
      const okSe = Number.isFinite(h[se]);
      if (okNw && okSw && okNe) { tri[k++] = nw; tri[k++] = sw; tri[k++] = ne; }
      if (okNe && okSw && okSe) { tri[k++] = ne; tri[k++] = sw; tri[k++] = se; }
    }
  }
  if (!k) return null;

  const geometry = new THREE.BufferGeometry();
  geometry.setAttribute('position', new THREE.BufferAttribute(positions, 3));
  if (colors) geometry.setAttribute('color', new THREE.BufferAttribute(colors, 3));
  geometry.setIndex(new THREE.BufferAttribute(tri.slice(0, k), 1));
  geometry.computeVertexNormals();

  const material = ground
    ? new THREE.MeshLambertMaterial({ vertexColors: true, side: THREE.DoubleSide })
    : new THREE.MeshLambertMaterial({
      color: new THREE.Color(info.color), side: THREE.DoubleSide,
      transparent: true, depthWrite: false,
    });
  const mesh = new THREE.Mesh(geometry, material);
  mesh.renderOrder = index;
  return { mesh, info, ground, triangles: k / 3 };
}

function setOverlayOpacity(surfaces, percent) {
  for (const s of surfaces) {
    if (s.ground) continue;
    const material = s.mesh.material;
    material.opacity = percent / 100;
    const transparent = percent < 100;
    if (material.transparent !== transparent) material.needsUpdate = true;
    material.transparent = transparent;
    material.depthWrite = !transparent;
  }
}

function fmt(v) {
  return v.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}

// Put `text` in `el` with line-break chances after _ - . (raster file
// names often have no spaces); CSS breaks anywhere as a last resort.
function breakable(el, text) {
  for (const part of String(text).split(/(?<=[_\-.])/)) {
    if (el.childNodes.length) el.append(document.createElement('wbr'));
    el.append(part);
  }
}

// ------------------------------------------------------------------- main
async function main() {
  let loaded;
  try {
    loaded = await loadScene();
  } catch (error) {
    showOverlay(`Could not load the 3D surface from QGIS (${error.message}). ` +
      'Draw the area again with 3D Plot in Profile Plot.', true);
    return;
  }
  const { data, heights } = loaded;

  let renderer;
  try {
    renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true, logarithmicDepthBuffer: true });
  } catch (error) {
    showOverlay('This browser could not start 3D graphics (WebGL). ' +
      'Try a current version of Chrome, Edge or Firefox.', true);
    return;
  }
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
  renderer.setSize(window.innerWidth, window.innerHeight);
  renderer.setClearColor(0x000000, 0);
  $('view').appendChild(renderer.domElement);

  const scene = new THREE.Scene();
  // The surfaces are stretched by group.scale.z, the vertical exaggeration.
  const group = new THREE.Group();
  group.scale.z = Number($('exag').value);
  $('exag-value').textContent = `${group.scale.z}×`;
  scene.add(group);
  scene.add(new THREE.HemisphereLight(0xffffff, 0x8c7b68, 1.8));
  const sun = new THREE.DirectionalLight(0xffffff, 2.2);
  sun.position.set(-1, 1, 1.5);  // from the north-west, like a hillshade
  scene.add(sun);

  const surfaces = [];
  data.surfaces.forEach((_, i) => {
    const s = buildSurface(data, heights, i, i === 0);
    if (s) { surfaces.push(s); group.add(s.mesh); }
  });
  if (!surfaces.length) {
    showOverlay('There is nothing to draw inside this area.', true);
    return;
  }
  setOverlayOpacity(surfaces, Number($('opacity').value));

  // ---- camera and controls
  const originZ = data.origin[2];
  const low = Math.min(...data.surfaces.map((s) => s.low)) - originZ;
  const high = Math.max(...data.surfaces.map((s) => s.high)) - originZ;
  const bounds = new THREE.Box3(
    new THREE.Vector3(data.x0 - data.dx / 2, data.y0 - (data.ny - 0.5) * data.dy, low),
    new THREE.Vector3(data.x0 + (data.nx - 0.5) * data.dx, data.y0 + data.dy / 2, high));
  const planSize = Math.max(bounds.max.x - bounds.min.x, bounds.max.y - bounds.min.y, 1);

  const camera = new THREE.PerspectiveCamera(45, window.innerWidth / window.innerHeight, 0.05,
    planSize * 50 + 2000);
  const controls = new MapControls(camera, renderer.domElement);
  controls.zoomToCursor = true;
  controls.maxDistance = planSize * 10;
  // Keep the view centre within one area width of the surface, so a fast
  // pan can't lose it. ``fitView`` sets ``controls.cursor`` to its centre.
  controls.maxTargetRadius = planSize;

  const corner = new THREE.Vector3();
  const back = new THREE.Vector3();
  const right = new THREE.Vector3();
  const up = new THREE.Vector3();
  const viewDirection = new THREE.Vector3();
  // Look from ``direction`` (from the surface towards the camera), as close
  // as possible with all 8 corners of the exaggerated box on screen.
  function fitView(direction) {
    const k = group.scale.z;
    const centre = bounds.getCenter(new THREE.Vector3());
    centre.z *= k;
    controls.cursor.copy(centre);
    back.copy(direction).normalize();
    camera.position.copy(centre).add(back);
    camera.lookAt(centre);
    camera.updateMatrixWorld();
    right.setFromMatrixColumn(camera.matrixWorld, 0);
    up.setFromMatrixColumn(camera.matrixWorld, 1);
    const tanV = Math.tan(THREE.MathUtils.degToRad(camera.fov / 2));
    const tanH = tanV * camera.aspect;
    let distance = 0;
    for (let i = 0; i < 8; i++) {
      corner.set(i & 1 ? bounds.max.x : bounds.min.x, i & 2 ? bounds.max.y : bounds.min.y,
        (i & 4 ? bounds.max.z : bounds.min.z) * k).sub(centre);
      const toward = corner.dot(back);
      distance = Math.max(distance,
        toward + Math.abs(corner.dot(right)) / tanH,
        toward + Math.abs(corner.dot(up)) / tanV);
    }
    controls.target.copy(centre);
    camera.position.copy(centre).addScaledVector(back, distance * 1.08);
    controls.update();
  }

  // The starting view: looking north from the south, 50° above the horizon.
  function resetView() {
    const elevation = THREE.MathUtils.degToRad(50);
    fitView(viewDirection.set(0, -Math.cos(elevation), Math.sin(elevation)));
  }

  // The whole area on screen, keeping the current viewing angle.
  function zoomToExtent() {
    fitView(viewDirection.subVectors(camera.position, controls.target));
  }

  // ---- render on demand (no animation loop: easy on laptop batteries)
  let frameQueued = false;
  const north = $('north-arrow');
  const northA = new THREE.Vector3();
  const northB = new THREE.Vector3();
  function render() {
    frameQueued = false;
    renderer.render(scene, camera);
    // Rotate the north arrow to where map north points on screen.
    northA.copy(controls.target).project(camera);
    northB.copy(controls.target).add(new THREE.Vector3(0, planSize * 0.01, 0)).project(camera);
    const angle = Math.atan2(northB.x - northA.x, (northB.y - northA.y) / camera.aspect);
    north.setAttribute('transform', `rotate(${THREE.MathUtils.radToDeg(angle)})`);
  }
  function requestRender() {
    if (!frameQueued) { frameQueued = true; requestAnimationFrame(render); }
  }
  controls.addEventListener('change', requestRender);
  window.addEventListener('resize', () => {
    camera.aspect = window.innerWidth / window.innerHeight;
    camera.updateProjectionMatrix();
    renderer.setSize(window.innerWidth, window.innerHeight);
    requestRender();
  });

  // ---- panel (the raster names are listed once, in full, under the heading)
  document.title = data.title ? `3D: ${data.title}` : '3D Plot';
  const cell = Math.max(data.dx, data.dy);
  $('stats').textContent = `${data.nx.toLocaleString()} × ${data.ny.toLocaleString()} grid, ` +
    `${cell < 10 ? cell.toFixed(2) : cell.toFixed(1)} m cells, ${data.inside.toLocaleString()} points inside`;
  if (data.notes && data.notes.length) {
    $('notes').textContent = data.notes.join(' ');
    $('notes').hidden = false;
  }
  const list = $('surfaces');
  for (const s of surfaces) {
    const label = document.createElement('label');
    const box = document.createElement('input');
    box.type = 'checkbox';
    box.checked = true;
    box.autocomplete = 'off';
    box.addEventListener('change', () => { s.mesh.visible = box.checked; requestRender(); });
    const swatch = document.createElement('span');
    swatch.className = 'swatch';
    swatch.style.background = s.ground
      ? `linear-gradient(90deg, #${COLORS.groundLow.toString(16)}, #${COLORS.groundHigh.toString(16)})`
      : s.info.color;
    const name = document.createElement('span');
    name.className = 'name';
    breakable(name, s.info.name);
    label.title = s.info.name;
    const range = document.createElement('span');
    range.className = 'range';
    range.textContent = `${fmt(s.info.low)} – ${fmt(s.info.high)}`;
    label.append(box, swatch, name, range);
    list.append(label);
  }
  $('opacity-box').hidden = surfaces.length < 2;

  $('exag').addEventListener('input', (event) => {
    const k = Number(event.target.value);
    const ratio = k / group.scale.z;
    group.scale.z = k;
    group.updateMatrixWorld(true);
    controls.target.z *= ratio;
    controls.cursor.z *= ratio;
    camera.position.z *= ratio;
    controls.update();
    $('exag-value').textContent = `${k}×`;
    requestRender();
  });
  $('opacity').addEventListener('input', (event) => {
    $('opacity-value').textContent = `${event.target.value}%`;
    setOverlayOpacity(surfaces, Number(event.target.value));
    requestRender();
  });
  $('opacity-value').textContent = `${$('opacity').value}%`;
  $('reset').addEventListener('click', () => { resetView(); requestRender(); });
  $('zoom-full').addEventListener('click', () => { zoomToExtent(); requestRender(); });
  window.addEventListener('keydown', (event) => {
    if (event.key === 'Home') {
      event.preventDefault();  // or a focused slider jumps to its minimum
      zoomToExtent();
      requestRender();
    }
  });
  renderer.domElement.addEventListener('dblclick', () => { zoomToExtent(); requestRender(); });

  // ---- go
  resetView();
  for (const id of ['controls', 'help', 'north', 'zoom-full']) $(id).hidden = false;
  $('overlay').hidden = true;
  requestRender();
  window.__viewer = { camera, controls, scene, requestRender, bounds, group, surfaces };  // for tests
}

main();
