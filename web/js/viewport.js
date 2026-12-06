// 3D viewport: scene, camera (turntable, Z up), GPU id-buffer picking, highlights, view cube, captures.
import * as THREE from 'three';
import { LineSegments2 } from 'three/lines/LineSegments2.js';
import { LineSegmentsGeometry } from 'three/lines/LineSegmentsGeometry.js';
import { LineMaterial } from 'three/lines/LineMaterial.js';
import { getBinary } from './api.js';

const DEG = Math.PI / 180;
export const VIEWS = {
  iso: [-45, 35.264], front: [-90, 0], back: [90, 0], right: [0, 0], left: [180, 0], top: [-90, 90], bottom: [-90, -90],
  iso2: [45, 35.264], iso3: [135, 35.264], iso4: [-135, 35.264],
};
const css = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();

function idColor(id, out, o) { out[o] = (id & 255); out[o + 1] = (id >> 8) & 255; out[o + 2] = (id >> 16) & 255; out[o + 3] = 255; }

const PICK_FACE_MAT = new THREE.ShaderMaterial({
  vertexShader: 'attribute vec4 pid; varying vec4 v; void main(){ v = pid; gl_Position = projectionMatrix * modelViewMatrix * vec4(position,1.0); }',
  fragmentShader: 'varying vec4 v; void main(){ gl_FragColor = v; }',
  polygonOffset: true, polygonOffsetFactor: 2, polygonOffsetUnits: 2, side: THREE.DoubleSide,
});
const PICK_POINT_MAT = new THREE.ShaderMaterial({
  uniforms: { size: { value: 11 } },
  vertexShader: 'attribute vec4 pid; varying vec4 v; uniform float size; void main(){ v = pid; gl_Position = projectionMatrix * modelViewMatrix * vec4(position,1.0); gl_Position.z -= 0.0004 * gl_Position.w; gl_PointSize = size; }',
  fragmentShader: 'varying vec4 v; void main(){ vec2 c = gl_PointCoord - 0.5; if (dot(c,c) > 0.25) discard; gl_FragColor = v; }',
});
const DOT_MAT = (color, size) => new THREE.ShaderMaterial({
  uniforms: { color: { value: new THREE.Color(color) }, size: { value: size } }, transparent: true, depthTest: false,
  vertexShader: 'uniform float size; void main(){ gl_Position = projectionMatrix * modelViewMatrix * vec4(position,1.0); gl_PointSize = size; }',
  fragmentShader: 'uniform vec3 color; void main(){ vec2 c = gl_PointCoord - 0.5; float d = dot(c,c); if (d > 0.25) discard; gl_FragColor = vec4(d > 0.16 ? vec3(1.0) : color, 1.0); }',
});

// Silhouette outline: back faces pushed outward by a pixel in screen space ("inverted hull"), so curved faces get the
// dark contour line every CAD system draws.  Sharp edges are drawn separately from the B-rep edges.
const OUTLINE_MAT = () => new THREE.ShaderMaterial({
  uniforms: { color: { value: new THREE.Color(0x14171b) }, res: { value: new THREE.Vector2(1, 1) }, width: { value: 1.3 } },
  vertexShader: `uniform vec2 res; uniform float width;
    #include <clipping_planes_pars_vertex>
    void main(){
      vec4 mvPosition = modelViewMatrix * vec4(position, 1.0);
      #include <clipping_planes_vertex>
      vec4 p = projectionMatrix * mvPosition;
      vec2 n = (normalMatrix * normal).xy; float l = length(n);
      if (l > 1e-4) p.xy += n / l * (2.0 * width / res) * p.w * smoothstep(0.02, 0.2, l);
      gl_Position = p; }`,
  fragmentShader: `uniform vec3 color;
    #include <clipping_planes_pars_fragment>
    void main(){
      #include <clipping_planes_fragment>
      gl_FragColor = vec4(color, 1.0); }`,
  side: THREE.BackSide, clipping: true,
});
export const DISPLAY_MODES = [['shaded-edges', 'Shaded with edges'], ['shaded', 'Shaded'], ['hidden', 'Hidden lines removed'], ['wire', 'Wireframe'], ['translucent', 'Translucent']];

export class Viewport {
  constructor(app, canvas) {
    this.app = app; this.canvas = canvas;
    this.renderer = new THREE.WebGLRenderer({ canvas, antialias: true, alpha: true, preserveDrawingBuffer: false });
    this.renderer.setPixelRatio(window.devicePixelRatio || 1);
    this.renderer.localClippingEnabled = true;
    this.scene = new THREE.Scene();
    this.pickScene = new THREE.Scene();
    this.pickPlanes = new THREE.Scene();
    this.camera = new THREE.OrthographicCamera(-1, 1, 1, -1, 0.1, 1e5);
    this.camera.up.set(0, 0, 1);
    this.target = new THREE.Vector3(0, 0, 0);
    this.yaw = VIEWS.iso[0] * DEG; this.pitch = VIEWS.iso[1] * DEG; this.zoom = 4;   // px per mm
    this.radius = 100;                                // model bounding radius (for clip planes)
    this.w = 1; this.h = 1;
    this.dirty = true; this.pickDirty = true;
    this.pickRT = new THREE.WebGLRenderTarget(1, 1, { depthBuffer: true });
    this.pickRT2 = new THREE.WebGLRenderTarget(1, 1, { depthBuffer: true });
    this.pickRanges = [];                             // [{base, count, hit(i)}]
    this.bodies = new Map(); this.sketchViews = new Map(); this.planeViews = new Map();
    this.groups = { bodies: new THREE.Group(), sketches: new THREE.Group(), planes: new THREE.Group(), hl: new THREE.Group(), extra: new THREE.Group(), debug: new THREE.Group() };
    for (const g of Object.values(this.groups)) this.scene.add(g);
    this.showPlanes = true; this.showEdges = true; this.section = null;
    this.displayMode = localStorage.getItem('anvil-display') || 'shaded-edges'; this.planeVis = {}; this.planeLabels = new Map();
    this.tool = null; this.hover = null; this.selected = []; this.allow = null;
    this.hiddenSketchOverride = null;                 // sketch id being edited (drawn by the sketcher instead)
    this._lights(); this._events(); this._viewcube(); this._axes();
    new ResizeObserver(() => this.resize()).observe(canvas.parentElement);
    this.resize();
    const loop = () => { requestAnimationFrame(loop); this._frame(); };
    loop();
  }

  // ------------------------------------------------------------------ setup
  _lights() {
    // "Drafting" light, fixed to the viewer so it reads the same from every direction: a key light from the upper left
    // and a fill from the right, over an even ambient.  The three faces you see of a block come out at about 100 %,
    // 80 % and 60 % of the part colour, so neighbouring faces never share a tone; nothing is glossy.
    this.scene.add(new THREE.AmbientLight(0xffffff, 1.26));
    this.headlight = new THREE.DirectionalLight(0xffffff, 2.2);
    this.scene.add(this.headlight); this.scene.add(this.headlight.target);
    this.fill = new THREE.DirectionalLight(0xffffff, 0.72);
    this.scene.add(this.fill); this.scene.add(this.fill.target);
  }

  _axes() {
    // origin triad: also pickable as the X / Y / Z axes
    const g = new THREE.Group(); this.axesGroup = g; this.scene.add(g);
    const cols = { x: 0xe5484d, y: 0x46a758, z: 0x3e7bfa };
    this.axisLines = {};
    for (const [k, d] of [['x', [1, 0, 0]], ['y', [0, 1, 0]], ['z', [0, 0, 1]]]) {
      const geo = new LineSegmentsGeometry().setPositions([0, 0, 0, ...d]);
      const m = new LineMaterial({ color: cols[k], linewidth: 1.6, depthTest: false, transparent: true, opacity: 0.95 });
      const l = new LineSegments2(geo, m); l.renderOrder = 5; g.add(l); this.axisLines[k] = l;
    }
    const og = new THREE.BufferGeometry().setAttribute('position', new THREE.Float32BufferAttribute([0, 0, 0], 3));
    const o = new THREE.Points(og, DOT_MAT('#2b2f36', 6 * (window.devicePixelRatio || 1))); o.renderOrder = 6; g.add(o);
  }

  _viewcube() {
    const host = document.getElementById('viewcube');
    host.innerHTML = '<div class="cube"></div>';
    const cube = host.firstChild; this.cubeEl = cube;
    const h = 32;
    const faces = [['Top', 'top', [1, 0, 0], [0, -1, 0], [0, 0, 1]], ['Bottom', 'bottom', [1, 0, 0], [0, 1, 0], [0, 0, -1]],
      ['Front', 'front', [1, 0, 0], [0, 0, -1], [0, -1, 0]], ['Back', 'back', [-1, 0, 0], [0, 0, -1], [0, 1, 0]],
      ['Right', 'right', [0, 1, 0], [0, 0, -1], [1, 0, 0]], ['Left', 'left', [0, -1, 0], [0, 0, -1], [-1, 0, 0]]];
    for (const [label, view, u, v, n] of faces) {
      const f = document.createElement('div'); f.className = 'f'; f.textContent = label;
      const c = n.map((x) => x * h);
      f.style.transform = `matrix3d(${u[0]},${u[1]},${u[2]},0, ${v[0]},${v[1]},${v[2]},0, ${n[0]},${n[1]},${n[2]},0, ${c[0]},${c[1]},${c[2]},1)`;
      f.onclick = (e) => { e.stopPropagation(); this.setView(view); };
      cube.appendChild(f);
    }
    host.ondblclick = () => this.setView('iso');
    host.title = 'Click a face for that view. Double-click for isometric.';
  }

  _events() {
    const c = this.canvas;
    c.tabIndex = 0;
    c.addEventListener('contextmenu', (e) => e.preventDefault());
    c.addEventListener('pointerdown', (e) => this._down(e));
    c.addEventListener('pointermove', (e) => this._move(e));
    c.addEventListener('pointerup', (e) => this._up(e));
    c.addEventListener('pointerleave', () => { if (!this.drag) this._setHover(null); });
    c.addEventListener('wheel', (e) => this._wheel(e), { passive: false });
    c.addEventListener('dblclick', (e) => {
      const p = this._xy(e);
      if (this.tool?.dblclick?.(e, p)) return;
      const hit = this.pick(p.x, p.y);
      this.app.onDblClick?.(hit, e);
    });
  }

  resize() {
    const r = this.canvas.parentElement.getBoundingClientRect();
    this.w = Math.max(1, Math.floor(r.width)); this.h = Math.max(1, Math.floor(r.height));
    this.renderer.setSize(this.w, this.h, false);
    this.pickRT.setSize(this.w, this.h); this.pickRT2.setSize(this.w, this.h);
    this._res();
    this.dirty = this.pickDirty = true;
  }

  _res() {
    const set = (o) => o.traverse((x) => { if (x.material?.isLineMaterial) x.material.resolution.set(this.w, this.h); else if (x.material?.uniforms?.res) x.material.uniforms.res.value.set(this.w, this.h); });
    set(this.scene); set(this.pickScene);
  }

  requestRender() { this.dirty = true; }
  invalidatePick() { this.pickDirty = true; this.dirty = true; }

  // ------------------------------------------------------------------ camera
  basis(yaw = this.yaw, pitch = this.pitch) {
    const cp = Math.cos(pitch), sp = Math.sin(pitch), cy = Math.cos(yaw), sy = Math.sin(yaw);
    const back = new THREE.Vector3(cp * cy, cp * sy, sp);
    const up = new THREE.Vector3(-sp * cy, -sp * sy, cp);
    const right = new THREE.Vector3().crossVectors(up, back);
    return { back, up, right };
  }

  _applyCamera(cam = this.camera, w = this.w, h = this.h, zoom = this.zoom, target = this.target, yaw = this.yaw, pitch = this.pitch) {
    const { back, up } = this.basis(yaw, pitch);
    const D = this.radius * 4 + target.length() + 1000;
    cam.left = -w / 2; cam.right = w / 2; cam.top = h / 2; cam.bottom = -h / 2;
    cam.zoom = zoom;
    cam.position.copy(target).addScaledVector(back, D);
    cam.up.copy(up);
    cam.lookAt(target);
    cam.near = 1; cam.far = 2 * D + this.radius * 4;
    cam.updateProjectionMatrix(); cam.updateMatrixWorld(true);
  }

  setView(view, animate = true) {
    let yaw, pitch;
    if (typeof view === 'string') { [yaw, pitch] = VIEWS[view] || VIEWS.iso; yaw *= DEG; pitch *= DEG; }
    else if (view.dir) {                       // look along -dir (camera sits toward +dir)
      const d = new THREE.Vector3(...view.dir).normalize();
      pitch = Math.asin(Math.max(-1, Math.min(1, d.z)));
      yaw = Math.abs(d.z) > 0.9999 ? -90 * DEG : Math.atan2(d.y, d.x);
    } else { yaw = view.yaw; pitch = view.pitch; }
    this._animateTo({ yaw, pitch }, animate ? 220 : 0);
  }

  lookAtPlane(plane, animate = true) {
    this.setView({ dir: plane.normal }, animate);
  }

  _animateTo(to, ms = 220) {
    const from = { yaw: this.yaw, pitch: this.pitch, zoom: this.zoom, target: this.target.clone() };
    const dst = { yaw: to.yaw ?? this.yaw, pitch: to.pitch ?? this.pitch, zoom: to.zoom ?? this.zoom, target: to.target ?? this.target.clone() };
    // shortest way round in yaw
    let dy = dst.yaw - from.yaw; while (dy > Math.PI) dy -= 2 * Math.PI; while (dy < -Math.PI) dy += 2 * Math.PI;
    if (ms <= 0) { this.yaw = from.yaw + dy; this.pitch = dst.pitch; this.zoom = dst.zoom; this.target.copy(dst.target); this.invalidatePick(); return; }
    const t0 = performance.now();
    this.anim = () => {
      let k = Math.min(1, (performance.now() - t0) / ms); k = k * k * (3 - 2 * k);
      this.yaw = from.yaw + dy * k; this.pitch = from.pitch + (dst.pitch - from.pitch) * k;
      this.zoom = from.zoom * Math.pow(dst.zoom / from.zoom, k);
      this.target.lerpVectors(from.target, dst.target, k);
      this.invalidatePick();
      if (k >= 1) this.anim = null;
    };
  }

  bounds(onlyVisible = true) {
    const box = new THREE.Box3();
    for (const b of this.bodies.values()) {
      if (onlyVisible && !b.group.visible) continue;
      const bb = b.header.bbox;
      box.union(new THREE.Box3(new THREE.Vector3(...bb[0]), new THREE.Vector3(...bb[1])).applyMatrix4(b.M));
    }
    for (const s of this.sketchViews.values()) if (s.box && (s.group.visible || s.id === this.hiddenSketchOverride)) box.union(s.box);
    for (const o of this.groups.extra.children) { if (o.visible && o.geometry) { o.geometry.computeBoundingBox(); box.union(o.geometry.boundingBox.clone().applyMatrix4(o.matrixWorld)); } }
    return box;
  }

  fit(animate = true, margin = 1.25) {
    const box = this.bounds();
    if (box.isEmpty()) { box.set(new THREE.Vector3(-40, -40, -40), new THREE.Vector3(40, 40, 40)); }
    const c = box.getCenter(new THREE.Vector3());
    const { right, up } = this.basis();
    let ex = 0, ey = 0;
    for (let i = 0; i < 8; i++) {
      const p = new THREE.Vector3(i & 1 ? box.max.x : box.min.x, i & 2 ? box.max.y : box.min.y, i & 4 ? box.max.z : box.min.z).sub(c);
      ex = Math.max(ex, Math.abs(p.dot(right))); ey = Math.max(ey, Math.abs(p.dot(up)));
    }
    const zoom = Math.min(this.w / (2 * ex * margin + 1e-9), this.h / (2 * ey * margin + 1e-9));
    this._animateTo({ zoom: Math.min(zoom, 400), target: c }, animate ? 220 : 0);
  }

  _updateRadius() {
    const box = this.bounds(false);
    this.radius = box.isEmpty() ? 100 : Math.max(50, box.getSize(new THREE.Vector3()).length() / 2 + box.getCenter(new THREE.Vector3()).length());
  }

  // screen <-> world
  _xy(e) { const r = this.canvas.getBoundingClientRect(); return { x: e.clientX - r.left, y: e.clientY - r.top }; }

  ray(x, y) {
    // orthographic: origin on the plane through the target, direction = view direction
    const { back, up, right } = this.basis();
    const o = this.target.clone().addScaledVector(right, (x - this.w / 2) / this.zoom).addScaledVector(up, -(y - this.h / 2) / this.zoom).addScaledVector(back, this.radius * 4 + 1000);
    return { origin: o, dir: back.clone().negate() };
  }

  worldToScreen(p) {
    const { up, right } = this.basis();
    const d = new THREE.Vector3(p[0] ?? p.x, p[1] ?? p.y, p[2] ?? p.z).sub(this.target);
    return [this.w / 2 + d.dot(right) * this.zoom, this.h / 2 - d.dot(up) * this.zoom];
  }

  /** Sketch-plane coordinates under a screen point. plane = {origin, x, normal}. */
  screenToPlane(x, y, plane) {
    const { origin, dir } = this.ray(x, y);
    const n = new THREE.Vector3(...plane.normal), o = new THREE.Vector3(...plane.origin);
    const den = dir.dot(n);
    if (Math.abs(den) < 1e-9) return null;
    const t = o.clone().sub(origin).dot(n) / den;
    const p = origin.clone().addScaledVector(dir, t).sub(o);
    const px = new THREE.Vector3(...plane.x), py = new THREE.Vector3().crossVectors(n, px);
    return [p.dot(px), p.dot(py)];
  }

  planeToWorld(plane, u, v, w = 0) {
    const n = new THREE.Vector3(...plane.normal), px = new THREE.Vector3(...plane.x), py = new THREE.Vector3().crossVectors(n, px);
    return new THREE.Vector3(...plane.origin).addScaledVector(px, u).addScaledVector(py, v).addScaledVector(n, w);
  }

  planeToScreen(plane, u, v) { return this.worldToScreen(this.planeToWorld(plane, u, v)); }

  planeMatrix(plane) {
    const n = new THREE.Vector3(...plane.normal), px = new THREE.Vector3(...plane.x), py = new THREE.Vector3().crossVectors(n, px);
    return new THREE.Matrix4().makeBasis(px, py, n).setPosition(new THREE.Vector3(...plane.origin));
  }

  // ------------------------------------------------------------------ pointer handling
  _down(e) {
    this.canvas.focus();
    const p = this._xy(e);
    this.canvas.setPointerCapture(e.pointerId);
    this.drag = { x: p.x, y: p.y, x0: p.x, y0: p.y, button: e.button, moved: false, mode: null, shift: e.shiftKey, ctrl: e.ctrlKey || e.metaKey };
    if (e.button === 0 && this.app.handles?.pointerdown(e, p)) { this.drag.mode = 'handle'; return; }
    if (e.button === 0 && this.tool?.pointerdown?.(e, p)) { this.drag.mode = 'tool'; return; }
    if (e.button === 1 || (e.button === 2 && (e.ctrlKey || e.shiftKey)) || (e.button === 0 && e.altKey && e.shiftKey)) this.drag.mode = 'pan';
    else if (e.button === 2 || (e.button === 0 && e.altKey)) this.drag.mode = 'orbit';
    else if (e.button === 0) { this.drag.mode = 'click'; this.drag.hit = this.pick(p.x, p.y); }
    if (this.drag.mode === 'orbit' || this.drag.mode === 'click') this.drag.pivot = this._pivot(p.x, p.y);
  }

  _pivot(x, y) {
    const hit = this.pick(x, y, null, true);
    if (hit?.point) return new THREE.Vector3(...hit.point);
    const box = this.bounds();
    return box.isEmpty() ? this.target.clone() : box.getCenter(new THREE.Vector3());
  }

  _move(e) {
    const p = this._xy(e);
    this.mouse = p;
    const d = this.drag;
    if (!d) {
      if (this.app.handles?.hover(p)) { this._setHover(null); return; }
      if (this.tool?.pointermove?.(e, p)) return;
      this._setHover(this.pick(p.x, p.y));
      return;
    }
    if (d.mode === 'handle') { this.app.handles.pointermove(e, p); return; }
    if (d.mode === 'appdrag') { d.x = p.x; d.y = p.y; this.app.dragMove?.(e, p); return; }
    const dx = p.x - d.x, dy = p.y - d.y;
    if (!d.moved && Math.hypot(p.x - d.x0, p.y - d.y0) > 4) {
      d.moved = true;
      if (d.mode === 'click') d.mode = (d.hit && !this.tool && this.app.dragStart?.(d.hit, e, { x: d.x0, y: d.y0 })) ? 'appdrag' : 'orbit';
    }
    d.x = p.x; d.y = p.y;
    if (d.mode === 'tool') { this.tool?.pointermove?.(e, p); return; }
    if (!d.moved) return;
    if (d.mode === 'orbit') {
      const q0 = this._quat(this.yaw, this.pitch);
      this.yaw -= dx * 0.0085;
      this.pitch = Math.max(-Math.PI / 2, Math.min(Math.PI / 2, this.pitch + dy * 0.0085));
      const q1 = this._quat(this.yaw, this.pitch);
      const rot = q1.multiply(q0.invert());
      this.target.sub(d.pivot).applyQuaternion(rot).add(d.pivot);
      this.invalidatePick();
    } else if (d.mode === 'pan') {
      const { up, right } = this.basis();
      this.target.addScaledVector(right, -dx / this.zoom).addScaledVector(up, dy / this.zoom);
      this.invalidatePick();
    }
  }

  _quat(yaw, pitch) {
    const { back, up, right } = this.basis(yaw, pitch);
    return new THREE.Quaternion().setFromRotationMatrix(new THREE.Matrix4().makeBasis(right, up, back));
  }

  _up(e) {
    const d = this.drag; this.drag = null;
    try { this.canvas.releasePointerCapture(e.pointerId); } catch { /* not captured */ }
    if (!d) return;
    const p = this._xy(e);
    if (d.mode === 'handle') { this.app.handles.pointerup(e, p); return; }
    if (d.mode === 'appdrag') { this.app.dragEnd?.(e, p); return; }
    if (d.mode === 'tool') { this.tool?.pointerup?.(e, p); return; }
    if (!d.moved) {
      if (d.button === 0) this.app.onPick?.(d.hit, e, p);
      else if (d.button === 2) this.app.onContext?.(this.pick(p.x, p.y), e, p);
    }
  }

  _wheel(e) {
    e.preventDefault();
    const p = this._xy(e);
    if (e.shiftKey && !e.ctrlKey) {            // touchpad-friendly orbit
      this.yaw -= e.deltaX * 0.004 + (e.deltaY * 0.004);
      this.invalidatePick(); return;
    }
    const k = Math.exp(-e.deltaY * (e.ctrlKey ? 0.012 : 0.0016) * (e.deltaMode === 1 ? 18 : 1));
    const z1 = Math.max(0.002, Math.min(4000, this.zoom * k));
    const { up, right } = this.basis();
    const sx = p.x - this.w / 2, sy = -(p.y - this.h / 2);
    // keep the world point under the cursor fixed
    this.target.addScaledVector(right, sx / this.zoom - sx / z1).addScaledVector(up, sy / this.zoom - sy / z1);
    this.zoom = z1;
    this.invalidatePick();
    this.app.onZoom?.();
  }

  setTool(tool) { this.tool = tool; this.canvas.style.cursor = tool?.cursor || 'default'; this._setHover(null); }

  // ------------------------------------------------------------------ scene sync
  async sync(state) {
    const want = new Map(state.bodies.map((b) => [b.id, b]));
    for (const [id, bv] of this.bodies) if (!want.has(id)) { this._dropBody(bv); this.bodies.delete(id); }
    const loads = [];
    for (const b of state.bodies) {
      const bv = this.bodies.get(b.id);
      if (!bv || bv.rev !== b.rev) loads.push(this._loadBody(b));
      else this._styleBody(bv, b);
    }
    await Promise.all(loads);
    this._syncSketches(state); this._syncPlanes(state);
    this._updateRadius(); this._rebuildPick(); this._applySection();
    this.refreshHighlights(); this._res();
    this.invalidatePick();
  }

  async _loadBody(b) {
    // one download per geometry revision: the instances of one part in an assembly (sixty screws) share the same mesh data
    const cache = (this._meshByRev ||= new Map());
    if (!cache.has(b.rev)) { if (cache.size > 400) cache.clear(); const p = getBinary(`/api/mesh/${encodeURIComponent(b.id)}?rev=${b.rev}`); cache.set(b.rev, p); p.catch(() => cache.delete(b.rev)); }
    const { header, arrays } = await cache.get(b.rev);
    const old = this.bodies.get(b.id);
    if (old) this._dropBody(old);
    const geo = new THREE.BufferGeometry();
    geo.setAttribute('position', new THREE.BufferAttribute(arrays.positions, 3));
    geo.setAttribute('normal', new THREE.BufferAttribute(arrays.normals, 3));
    geo.setIndex(new THREE.BufferAttribute(arrays.indices, 1));
    const mat = new THREE.MeshLambertMaterial({ color: b.color, polygonOffset: true, polygonOffsetFactor: 1, polygonOffsetUnits: 1, side: THREE.DoubleSide });
    const mesh = new THREE.Mesh(geo, mat);
    const dark = css('--text') === '#e6e9ee';
    // edges as screen-space lines of a fixed width in CSS pixels, so they look the same on a HiDPI laptop panel and on a
    // desktop monitor (plain GL lines are one device pixel: hairlines at 2x).  Very large imports fall back to GL lines.
    const nseg = arrays.edge_positions.length / 6; let egeo, edges;
    if (nseg > 0 && nseg < 300000) {
      egeo = new LineSegmentsGeometry().setPositions(arrays.edge_positions);
      edges = new LineSegments2(egeo, new LineMaterial({ color: dark ? 0x060708 : 0x14171b, linewidth: 1.3 }));
    } else {
      egeo = new THREE.BufferGeometry(); egeo.setAttribute('position', new THREE.BufferAttribute(arrays.edge_positions, 3));
      edges = new THREE.LineSegments(egeo, new THREE.LineBasicMaterial({ color: dark ? 0x0b0c0e : 0x20242a, transparent: true, opacity: 0.9 }));
    }
    const outline = new THREE.Mesh(geo, OUTLINE_MAT()); outline.material.uniforms.color.value.set(dark ? 0x060708 : 0x14171b);
    const group = new THREE.Group(); group.add(mesh); group.add(outline); group.add(edges);
    this.groups.bodies.add(group);
    group.matrixAutoUpdate = false;
    const bv = { id: b.id, rev: b.rev, header, arrays, group, mesh, edges, outline, geo, egeo, info: b, M: new THREE.Matrix4() };
    this.bodies.set(b.id, bv);
    this._styleBody(bv, b);
  }

  _styleBody(bv, b) {
    bv.info = b;
    // a part instance in an assembly carries its placement: 16 numbers, row-major
    if (b.matrix) bv.M.set(...b.matrix); else bv.M.identity();
    bv.group.matrix.copy(bv.M); bv.group.matrixWorldNeedsUpdate = true;
    for (const o of bv.pickObjs || []) { o.matrixAutoUpdate = false; o.matrix.copy(bv.M); o.matrixWorldNeedsUpdate = true; }
    const mode = this.displayMode, m = bv.mesh.material;
    const dark = css('--text') === '#e6e9ee';
    if (mode === 'hidden') m.color.set(dark ? '#3b3e44' : '#fbfbfc'); else m.color.set(b.color);
    const op = mode === 'translucent' ? Math.min(b.opacity ?? 1, 0.35) : (b.opacity ?? 1);
    m.transparent = op < 1; m.opacity = op; m.depthWrite = op >= 1;
    bv.mesh.visible = mode !== 'wire';
    bv.group.visible = b.visible !== false && !this.hideBodies;
    bv.edges.visible = this.showEdges && mode !== 'shaded';
    bv.outline.visible = op >= 1 && mode !== 'wire' && !this.section;
    if (m.emissive) m.emissive.set(mode === 'hidden' ? (dark ? '#3b3e44' : '#fbfbfc') : '#000000');
    if (mode === 'hidden') m.emissiveIntensity = 0.75; else m.emissiveIntensity = 1;
  }

  /** Move one drawn body without a round trip to the server (dragging parts in an assembly). m: 16 numbers, row-major. */
  setBodyMatrix(id, m) {
    const bv = this.bodies.get(id); if (!bv) return;
    bv.info = { ...bv.info, matrix: Array.from(m) }; this._styleBody(bv, bv.info);
    this.pickScene.updateMatrixWorld(true); this.refreshHighlights(); this.invalidatePick();
  }

  setDisplayMode(mode) {
    this.displayMode = mode; localStorage.setItem('anvil-display', mode);
    for (const bv of this.bodies.values()) this._styleBody(bv, bv.info);
    this.dirty = true;
  }

  _dropBody(bv) {
    this.groups.bodies.remove(bv.group); bv.geo.dispose(); bv.egeo.dispose(); bv.mesh.material.dispose(); bv.edges.material.dispose(); bv.outline.material.dispose();
    for (const o of bv.pickObjs || []) { this.pickScene.remove(o); o.geometry.dispose(); }
  }

  _syncSketches(state) {
    for (const [id, sv] of this.sketchViews) { this.groups.sketches.remove(sv.group); for (const o of sv.pickObjs) this.pickScene.remove(o); }
    this.sketchViews.clear();
    const rolled = new Set(Object.entries(state.results).filter(([, r]) => r.status === 'rolled_back').map(([k]) => k));
    for (const [fid, sk] of Object.entries(state.sketches)) {
      if (rolled.has(fid)) continue;
      const sv = this._buildSketch(fid, sk);
      sv.group.visible = sk.visible !== false && fid !== this.hiddenSketchOverride;
      this.sketchViews.set(fid, sv); this.groups.sketches.add(sv.group);
    }
  }

  /** Polyline (plane coords) for a sketch curve. */
  static curvePoints(e, E, polylines, id) {
    const P = (k) => [E[k].x, E[k].y];
    if (e.type === 'line') return [P(e.a), P(e.b)];
    if (e.type === 'circle') { const [cx, cy] = P(e.c); const out = []; for (let i = 0; i <= 72; i++) { const a = i / 72 * 2 * Math.PI; out.push([cx + e.r * Math.cos(a), cy + e.r * Math.sin(a)]); } return out; }
    if (e.type === 'arc') {
      const [cx, cy] = P(e.c), [ax, ay] = P(e.a), [bx, by] = P(e.b);
      const r = Math.hypot(ax - cx, ay - cy), a0 = Math.atan2(ay - cy, ax - cx);
      let sw = (Math.atan2(by - cy, bx - cx) - a0) % (2 * Math.PI); if (sw <= 1e-9) sw += 2 * Math.PI;
      const n = Math.max(6, Math.ceil(sw / (Math.PI / 36))); const out = [];
      for (let i = 0; i <= n; i++) { const a = a0 + sw * i / n; out.push([cx + r * Math.cos(a), cy + r * Math.sin(a)]); }
      return out;
    }
    if (e.type === 'spline') return polylines?.[id] || e.pts.map(P);
    return polylines?.[id] || [];          // other curve types (ellipse): the server's polyline
  }

  _buildSketch(fid, sk) {
    const group = new THREE.Group(); const M = this.planeMatrix(sk.plane); group.matrixAutoUpdate = false; group.matrix.copy(M);
    const E = sk.entities; const seg = [], cseg = [], pts = [], ptIds = [], curveIds = [], curveRanges = [];
    for (const [id, e] of Object.entries(E)) {
      if (e.type === 'point') { if (!e.hidden) { pts.push(e.x, e.y, 0); ptIds.push(id); } continue; }
      const pl = Viewport.curvePoints(e, E, sk.polylines, id); const dst = e.construction ? cseg : seg; const start = dst.length / 6;
      for (let i = 0; i + 1 < pl.length; i++) dst.push(pl[i][0], pl[i][1], 0, pl[i + 1][0], pl[i + 1][1], 0);
      curveIds.push(id); curveRanges.push([e.construction ? 1 : 0, start, dst.length / 6 - start]);
    }
    const mk = (arr, color, dashed) => {
      const g = new LineSegmentsGeometry().setPositions(arr.length ? arr : [0, 0, 0, 0, 0, 0]);
      const m = new LineMaterial({ color, linewidth: 1.3, dashed, dashSize: 2.2, gapSize: 1.6, depthTest: true, transparent: true, opacity: arr.length ? 1 : 0 });
      const l = new LineSegments2(g, m); if (dashed) l.computeLineDistances(); return l;
    };
    const col = css('--text') === '#e6e9ee' ? 0xaab6c5 : 0x3d4a5c;
    const lines = mk(seg, col, false), clines = mk(cseg, col, true);
    lines.renderOrder = 2; clines.renderOrder = 2; group.add(lines); group.add(clines);
    const pg = new THREE.BufferGeometry().setAttribute('position', new THREE.Float32BufferAttribute(pts, 3));
    const points = new THREE.Points(pg, DOT_MAT(col, 4 * (window.devicePixelRatio || 1))); points.renderOrder = 3; group.add(points);
    // regions (pick + hover fill)
    const regions = sk.regions.map((r) => {
      const g = new THREE.BufferGeometry();
      g.setAttribute('position', new THREE.Float32BufferAttribute(r.positions, 3)); g.setIndex(r.indices);
      return { key: r.key, c: r.c, geo: g };
    });
    const box = new THREE.Box3();
    for (let i = 0; i < pts.length; i += 3) box.expandByPoint(new THREE.Vector3(pts[i], pts[i + 1], 0).applyMatrix4(M));
    for (const a of [seg, cseg]) for (let i = 0; i < a.length; i += 3) box.expandByPoint(new THREE.Vector3(a[i], a[i + 1], 0).applyMatrix4(M));
    return { id: fid, group, sk, M, seg, cseg, pts, ptIds, curveIds, curveRanges, regions, pickObjs: [], box: box.isEmpty() ? null : box };
  }

  /** Is this construction plane shown?  (the master switch, the per-plane choice saved in the document, and never while a sketch is open) */
  planeShown(id) { return this.showPlanes && !this.hiddenSketchOverride && (this.planeVis[id] !== false || !!this.allow?.includes('plane')); }
  _planeKey() { return `${this.hiddenSketchOverride}|${!!this.allow?.includes('plane')}`; }

  _syncPlanes(state) {
    for (const pv of this.planeViews.values()) { this.groups.planes.remove(pv.group); this.pickPlanes.remove(pv.pick); }
    this.planeViews.clear();
    this.planeVis = state.doc?.plane_vis || {};
    const std = this.app.defs?.std_planes || {};
    const all = { ...std, ...state.planes };
    const box = this.bounds(false);
    const size = box.isEmpty() ? 60 : Math.max(40, Math.min(box.getSize(new THREE.Vector3()).length() * 0.55, 400));
    const dark = css('--text') === '#e6e9ee'; const col = dark ? 0x8d97a5 : 0x7d8794;
    const names = { top: 'Top', front: 'Front', right: 'Right' };
    for (const [id, pl] of Object.entries(all)) {
      const M = this.planeMatrix(pl); const s = size / 2;
      const g = new THREE.Group(); g.matrixAutoUpdate = false; g.matrix.copy(M);
      const quad = new THREE.Mesh(new THREE.PlaneGeometry(size, size), new THREE.MeshBasicMaterial({ color: col, transparent: true, opacity: 0.035, side: THREE.DoubleSide, depthWrite: false }));
      const border = new THREE.LineLoop(new THREE.BufferGeometry().setAttribute('position', new THREE.Float32BufferAttribute([-s, -s, 0, s, -s, 0, s, s, 0, -s, s, 0], 3)),
        new THREE.LineBasicMaterial({ color: col, transparent: true, opacity: 0.6 }));
      g.add(quad); g.add(border);
      const pick = new THREE.Mesh(quad.geometry, PICK_FACE_MAT); pick.matrixAutoUpdate = false; pick.matrix.copy(M);
      g.visible = pick.visible = this.planeShown(id);
      this.groups.planes.add(g); this.planeViews.set(id, { id, group: g, quad, border, pick, plane: pl, size, name: names[id] || pl.name || id });
    }
    this.axesGroup.visible = this.planeVis.origin !== false;
    this._syncPlaneLabels();
  }

  _syncPlaneLabels() {
    const host = document.getElementById('overlay');
    for (const [id, elx] of this.planeLabels) if (!this.planeViews.has(id)) { elx.remove(); this.planeLabels.delete(id); }
    for (const pv of this.planeViews.values()) {
      let e = this.planeLabels.get(pv.id);
      if (!e) { e = document.createElement('div'); e.className = 'plane-label'; host.appendChild(e); this.planeLabels.set(pv.id, e); }
      e.textContent = pv.name;
    }
  }

  _placePlaneLabels() {
    for (const pv of this.planeViews.values()) {
      const e = this.planeLabels.get(pv.id); if (!e) continue;
      const hv = this.hover || this.extHover;
      if (!pv.group.visible || (this.bodies.size && !(hv?.kind === 'plane' && hv.id === pv.id))) { e.style.display = 'none'; continue; }
      // the corner that is highest on screen (ties: leftmost) carries the name
      const s = pv.size / 2; let best = null;
      for (const [u, v] of [[-s, s], [s, s], [s, -s], [-s, -s]]) { const p = this.planeToScreen(pv.plane, u, v); if (!best || p[1] < best[1] - 0.5 || (Math.abs(p[1] - best[1]) <= 0.5 && p[0] < best[0])) best = p; }
      e.style.display = ''; e.style.left = `${best[0]}px`; e.style.top = `${best[1]}px`;
    }
  }

  // ------------------------------------------------------------------ picking
  _rebuildPick() {
    for (const o of [...this.pickScene.children]) this.pickScene.remove(o);
    for (const o of [...this.pickPlanes.children]) this.pickPlanes.remove(o);
    this.pickRanges = []; let next = 1;
    const alloc = (count, fn) => { const base = next; next += count; this.pickRanges.push({ base, count, hit: fn }); return base; };
    const dpr = 1;
    for (const bv of this.bodies.values()) {
      const h = bv.header, A = bv.arrays; const nF = h.faces.length, nE = h.edges.length, nV = A.vertices.length / 3;
      const nVert = A.positions.length / 3;
      // faces: id per vertex (vertices are not shared between faces)
      const fb = alloc(nF, (i) => ({ kind: 'face', body: bv.id, index: i }));
      const pid = new Uint8Array(nVert * 4); const idx = A.indices;
      for (let f = 0; f < nF; f++) { const [s, c] = h.face_ranges[f]; for (let t = s * 3; t < (s + c) * 3; t++) idColor(fb + f, pid, idx[t] * 4); }
      const g = new THREE.BufferGeometry(); g.setAttribute('position', bv.geo.getAttribute('position')); g.setIndex(bv.geo.getIndex());
      g.setAttribute('pid', new THREE.BufferAttribute(pid, 4, true));
      const fm = new THREE.Mesh(g, PICK_FACE_MAT);
      // edges
      const eb = alloc(nE, (i) => ({ kind: 'edge', body: bv.id, index: i }));
      const nSeg = A.edge_positions.length / 6; const ecol = new Float32Array(nSeg * 6); const tmp = new Uint8Array(4);
      for (let e = 0; e < nE; e++) { const [s, c] = h.edge_ranges[e]; idColor(eb + e, tmp, 0); for (let k = s; k < s + c; k++) for (let j = 0; j < 2; j++) { ecol[k * 6 + j * 3] = tmp[0] / 255; ecol[k * 6 + j * 3 + 1] = tmp[1] / 255; ecol[k * 6 + j * 3 + 2] = tmp[2] / 255; } }
      const lg = new LineSegmentsGeometry(); lg.setPositions(A.edge_positions.length ? A.edge_positions : new Float32Array(6)); lg.setColors(ecol.length ? ecol : new Float32Array(6));
      const em = new LineSegments2(lg, new LineMaterial({ vertexColors: true, linewidth: 9 * dpr, toneMapped: false }));
      // vertices
      const vb = alloc(nV, (i) => ({ kind: 'vertex', body: bv.id, index: i }));
      const vpid = new Uint8Array(nV * 4); for (let v = 0; v < nV; v++) idColor(vb + v, vpid, v * 4);
      const vg = new THREE.BufferGeometry(); vg.setAttribute('position', new THREE.BufferAttribute(A.vertices, 3)); vg.setAttribute('pid', new THREE.BufferAttribute(vpid, 4, true));
      const vm = new THREE.Points(vg, PICK_POINT_MAT);
      bv.pickObjs = [fm, em, vm]; bv.pick = { faces: fm, edges: em, verts: vm };
      for (const o of bv.pickObjs) { o.visible = bv.group.visible; o.matrixAutoUpdate = false; o.matrix.copy(bv.M); this.pickScene.add(o); }
    }
    for (const sv of this.sketchViews.values()) {
      sv.pickObjs = [];
      const vis = sv.group.visible;
      sv.regions.forEach((r) => {
        const base = alloc(1, () => ({ kind: 'region', sketch: sv.id, key: r.key, c: r.c }));
        const n = r.geo.getAttribute('position').count; const pid = new Uint8Array(n * 4); for (let i = 0; i < n; i++) idColor(base, pid, i * 4);
        r.geo.setAttribute('pid', new THREE.BufferAttribute(pid, 4, true));
        const m = new THREE.Mesh(r.geo, PICK_FACE_MAT); m.visible = vis; sv.pickObjs.push(m); this.pickScene.add(m);
      });
      const cb = alloc(sv.curveIds.length, (i) => ({ kind: 'skedge', sketch: sv.id, id: sv.curveIds[i] }));
      const all = [], cols = []; const tmp = new Uint8Array(4);
      sv.curveRanges.forEach(([which, s, c], i) => {
        const src = which ? sv.cseg : sv.seg; idColor(cb + i, tmp, 0);
        for (let k = s * 6; k < (s + c) * 6; k++) all.push(src[k]);
        for (let k = 0; k < c * 2; k++) cols.push(tmp[0] / 255, tmp[1] / 255, tmp[2] / 255);
      });
      if (all.length) {
        const lg = new LineSegmentsGeometry(); lg.setPositions(all); lg.setColors(cols);
        const lm = new LineSegments2(lg, new LineMaterial({ vertexColors: true, linewidth: 9, toneMapped: false }));
        lm.matrixAutoUpdate = false; lm.matrix.copy(sv.M); lm.visible = vis; sv.pickObjs.push(lm); this.pickScene.add(lm);
      }
      const pb = alloc(sv.ptIds.length, (i) => ({ kind: 'skpoint', sketch: sv.id, id: sv.ptIds[i] }));
      if (sv.ptIds.length) {
        const vpid = new Uint8Array(sv.ptIds.length * 4); for (let v = 0; v < sv.ptIds.length; v++) idColor(pb + v, vpid, v * 4);
        const vg = new THREE.BufferGeometry(); vg.setAttribute('position', new THREE.Float32BufferAttribute(sv.pts, 3)); vg.setAttribute('pid', new THREE.BufferAttribute(vpid, 4, true));
        const vm = new THREE.Points(vg, PICK_POINT_MAT); vm.matrixAutoUpdate = false; vm.matrix.copy(sv.M); vm.visible = vis; sv.pickObjs.push(vm); this.pickScene.add(vm);
      }
      for (const m of sv.pickObjs) if (m.isMesh) { m.matrixAutoUpdate = false; m.matrix.identity(); }
    }
    // origin axes
    const ab = alloc(3, (i) => ({ kind: 'axis', id: 'xyz'[i] }));
    const L = this.axisLen || 10; const apos = [0, 0, 0, L, 0, 0, 0, 0, 0, 0, L, 0, 0, 0, 0, 0, 0, L]; const acol = []; const tmp = new Uint8Array(4);
    for (let i = 0; i < 3; i++) { idColor(ab + i, tmp, 0); for (let j = 0; j < 2; j++) acol.push(tmp[0] / 255, tmp[1] / 255, tmp[2] / 255); }
    const ag = new LineSegmentsGeometry(); ag.setPositions(apos); ag.setColors(acol);
    this.pickAxes = new LineSegments2(ag, new LineMaterial({ vertexColors: true, linewidth: 9, toneMapped: false }));
    this.pickScene.add(this.pickAxes);
    // planes: a second buffer, only consulted when nothing else is under the cursor
    for (const pv of this.planeViews.values()) {
      const base = alloc(1, () => ({ kind: 'plane', id: pv.id }));
      const g = pv.quad.geometry.clone(); const n = g.getAttribute('position').count; const pid = new Uint8Array(n * 4); for (let i = 0; i < n; i++) idColor(base, pid, i * 4);
      g.setAttribute('pid', new THREE.BufferAttribute(pid, 4, true));
      pv.pick = new THREE.Mesh(g, PICK_FACE_MAT); pv.pick.matrixAutoUpdate = false; pv.pick.matrix.copy(pv.group.matrix); pv.pick.visible = this.planeShown(pv.id);
      this.pickPlanes.add(pv.pick);
    }
    this.pickScene.updateMatrixWorld(true); this.pickPlanes.updateMatrixWorld(true);
  }

  _renderPick() {
    const r = this.renderer; const old = r.getRenderTarget(); const cc = r.getClearColor(new THREE.Color()); const ca = r.getClearAlpha();
    this._applyCamera();
    PICK_POINT_MAT.uniforms.size.value = 13;
    this.pickAxes.scale.setScalar(1); this.pickAxes.geometry.setPositions([0, 0, 0, this.axisLen, 0, 0, 0, 0, 0, 0, this.axisLen, 0, 0, 0, 0, 0, 0, this.axisLen]);
    for (const [sc, rt] of [[this.pickScene, this.pickRT], [this.pickPlanes, this.pickRT2]]) {
      sc.traverse((x) => { if (x.material?.isLineMaterial) x.material.resolution.set(this.w, this.h); });
      r.setRenderTarget(rt); r.setClearColor(0x000000, 0); r.clear(); r.render(sc, this.camera);
    }
    r.setRenderTarget(old); r.setClearColor(cc, ca);
    this.pickDirty = false;
  }

  _decode(id) {
    for (const rg of this.pickRanges) if (id >= rg.base && id < rg.base + rg.count) return rg.hit(id - rg.base);
    return null;
  }

  /** Entity under a screen point. allow = array of kinds (null = whatever the app currently allows). */
  pick(x, y, allow = undefined, wantPoint = false) {
    if (x < 0 || y < 0 || x >= this.w || y >= this.h) return null;
    if (this.pickDirty) this._renderPick();
    if (allow === undefined) allow = this.allow;
    const R = 6, n = 2 * R + 1; const buf = new Uint8Array(n * n * 4);
    const px = Math.round(x), py = Math.round(this.h - y);
    let best = null, bestScore = 1e9;
    const read = (rt) => {
      this.renderer.readRenderTargetPixels(rt, px - R, py - R, n, n, buf);
      for (let j = 0; j < n; j++) for (let i = 0; i < n; i++) {
        const o = (j * n + i) * 4; if (!buf[o + 3]) continue;
        const id = buf[o] | (buf[o + 1] << 8) | (buf[o + 2] << 16); if (!id) continue;
        const d = Math.hypot(i - R, j - R); if (d > R) continue;
        const hit = this._decode(id); if (!hit) continue;
        const k = this.app.pickKind ? this.app.pickKind(hit, allow) : (allow && !allow.includes(hit.kind) ? null : hit.kind);
        if (!k) continue;
        const surf = hit.kind === 'face' || hit.kind === 'region' || hit.kind === 'plane';
        // points and curves win near the cursor; surfaces only count right under it
        const score = surf ? (d < 1.5 ? 100 : 1e6) : d + (hit.kind === 'vertex' || hit.kind === 'skpoint' ? 0 : 3);
        if (score < bestScore) { bestScore = score; best = hit; }
      }
    };
    read(this.pickRT);
    if (!best) read(this.pickRT2);
    if (best && (wantPoint || best.kind === 'face' || best.kind === 'region' || best.kind === 'plane')) best.point = this._hitPoint(best, x, y);
    return best;
  }

  _hitPoint(hit, x, y) {
    const { origin, dir } = this.ray(x, y);
    if (hit.kind === 'face') {
      const bv = this.bodies.get(hit.body); if (!bv) return null;
      const [s, c] = bv.header.face_ranges[hit.index]; const P = bv.arrays.positions, I = bv.arrays.indices;
      const a = new THREE.Vector3(), b = new THREE.Vector3(), cc = new THREE.Vector3(), out = new THREE.Vector3();
      const inv = bv.M.clone().invert(); const ray = new THREE.Ray(origin.clone(), dir.clone()).applyMatrix4(inv); origin.copy(ray.origin);
      let bestT = Infinity, res = null;
      for (let t = s; t < s + c; t++) {
        a.fromArray(P, I[t * 3] * 3); b.fromArray(P, I[t * 3 + 1] * 3); cc.fromArray(P, I[t * 3 + 2] * 3);
        if (ray.intersectTriangle(a, b, cc, false, out)) { const d = out.distanceTo(origin); if (d < bestT) { bestT = d; res = out.clone().applyMatrix4(bv.M).toArray(); } }
      }
      return res;
    }
    if (hit.kind === 'vertex') { const bv = this.bodies.get(hit.body); return bv ? new THREE.Vector3().fromArray(bv.arrays.vertices, hit.index * 3).applyMatrix4(bv.M).toArray() : null; }
    if (hit.kind === 'edge') { const bv = this.bodies.get(hit.body); return bv ? new THREE.Vector3(...bv.header.edges[hit.index].c).applyMatrix4(bv.M).toArray() : null; }
    let plane = null;
    if (hit.kind === 'plane') plane = this.planeViews.get(hit.id)?.plane;
    if (hit.kind === 'region' || hit.kind === 'skedge' || hit.kind === 'skpoint') plane = this.sketchViews.get(hit.sketch)?.sk.plane;
    if (plane) { const uv = this.screenToPlane(x, y, plane); return uv ? this.planeToWorld(plane, uv[0], uv[1]).toArray() : null; }
    return null;
  }

  // ------------------------------------------------------------------ highlights
  static key(h) { return h ? `${h.kind}:${h.body ?? h.sketch ?? ''}:${h.index ?? h.id ?? h.key}` : ''; }

  _setHover(hit) {
    if (Viewport.key(hit) === Viewport.key(this.hover)) return;
    this.hover = hit; this.refreshHighlights(); this.app.onHover?.(hit);
  }

  setSelected(hits) { this.selected = hits || []; this.refreshHighlights(); }
  setExternalHover(hit) { this.extHover = hit; this.refreshHighlights(); }

  refreshHighlights() {
    const g = this.groups.hl;
    for (const o of [...g.children]) { g.remove(o); if (o.userData.own) o.geometry.dispose(); o.material.dispose?.(); }
    const selCol = new THREE.Color(css('--sel') || '#f59f00');
    const add = (hit, hover) => {
      const o = this._hlObject(hit, selCol, hover); if (!o) return;
      const bv = ['face', 'edge', 'vertex', 'body'].includes(hit.kind) ? this.bodies.get(hit.body ?? hit.id) : null;
      for (const x of [].concat(o)) { if (bv) { x.matrixAutoUpdate = false; x.matrix.copy(bv.M); } g.add(x); }
    };
    for (const h of this.selected) add(h, false);
    const hv = this.hover || this.extHover;
    if (hv && !this.selected.some((s) => Viewport.key(s) === Viewport.key(hv))) add(hv, true);
    else if (hv) add(hv, true);
    this._res(); this.dirty = true;
  }

  _hlObject(hit, color, hover) {
    const faceMat = () => new THREE.MeshBasicMaterial({ color, transparent: true, opacity: hover ? 0.28 : 0.5, depthWrite: false, polygonOffset: true, polygonOffsetFactor: -1, polygonOffsetUnits: -1, side: THREE.DoubleSide });
    const lineMat = (w) => new LineMaterial({ color, linewidth: w, depthTest: false, transparent: true, opacity: hover ? 0.75 : 1 });
    if (hit.kind === 'face') {
      const bv = this.bodies.get(hit.body); if (!bv || !bv.header.face_ranges[hit.index]) return null;
      const [s, c] = bv.header.face_ranges[hit.index];
      const geo = new THREE.BufferGeometry(); geo.setAttribute('position', bv.geo.getAttribute('position')); geo.setIndex(bv.geo.getIndex()); geo.setDrawRange(s * 3, c * 3);
      const m = new THREE.Mesh(geo, faceMat()); m.userData.own = true; m.renderOrder = 4; m.visible = bv.group.visible; return m;
    }
    if (hit.kind === 'body') {
      const bv = this.bodies.get(hit.id ?? hit.body); if (!bv) return null;
      const m = new THREE.Mesh(bv.geo, faceMat()); m.renderOrder = 4; return m;
    }
    if (hit.kind === 'edge') {
      const bv = this.bodies.get(hit.body); if (!bv || !bv.header.edge_ranges[hit.index]) return null;
      const [s, c] = bv.header.edge_ranges[hit.index]; if (!c) return null;
      const geo = new LineSegmentsGeometry().setPositions(bv.arrays.edge_positions.subarray(s * 6, (s + c) * 6));
      const l = new LineSegments2(geo, lineMat(hover ? 3 : 3.5)); l.userData.own = true; l.renderOrder = 8; return l;
    }
    if (hit.kind === 'vertex') {
      const bv = this.bodies.get(hit.body); if (!bv) return null;
      const geo = new THREE.BufferGeometry().setAttribute('position', new THREE.BufferAttribute(bv.arrays.vertices.slice(hit.index * 3, hit.index * 3 + 3), 3));
      const p = new THREE.Points(geo, DOT_MAT(color, (hover ? 9 : 10) * (window.devicePixelRatio || 1))); p.userData.own = true; p.renderOrder = 9; return p;
    }
    const sv = this.sketchViews.get(hit.sketch);
    if (hit.kind === 'region' && sv) {
      const r = sv.regions.find((x) => x.key === hit.key); if (!r) return null;
      const m = new THREE.Mesh(r.geo, faceMat()); m.renderOrder = 4; return m;
    }
    if (hit.kind === 'sketch') {
      const s2 = this.sketchViews.get(hit.id); if (!s2) return null;
      return s2.regions.map((r) => { const m = new THREE.Mesh(r.geo, faceMat()); m.renderOrder = 4; return m; })
        .concat(s2.seg.length ? [(() => { const l = new LineSegments2(new LineSegmentsGeometry().setPositions(s2.seg), lineMat(2.6)); l.matrixAutoUpdate = false; l.matrix.copy(s2.M); l.userData.own = true; l.renderOrder = 8; return l; })()] : []);
    }
    if (hit.kind === 'skedge' && sv) {
      const i = sv.curveIds.indexOf(hit.id); if (i < 0) return null;
      const [which, s, c] = sv.curveRanges[i]; const src = which ? sv.cseg : sv.seg; if (!c) return null;
      const l = new LineSegments2(new LineSegmentsGeometry().setPositions(src.slice(s * 6, (s + c) * 6)), lineMat(3.5));
      l.matrixAutoUpdate = false; l.matrix.copy(sv.M); l.userData.own = true; l.renderOrder = 8; return l;
    }
    if (hit.kind === 'skpoint' && sv) {
      const i = sv.ptIds.indexOf(hit.id); if (i < 0) return null;
      const geo = new THREE.BufferGeometry().setAttribute('position', new THREE.Float32BufferAttribute(sv.pts.slice(i * 3, i * 3 + 3), 3));
      const p = new THREE.Points(geo, DOT_MAT(color, 10 * (window.devicePixelRatio || 1))); p.matrixAutoUpdate = false; p.matrix.copy(sv.M); p.userData.own = true; p.renderOrder = 9; return p;
    }
    if (hit.kind === 'plane') {
      const pv = this.planeViews.get(hit.id); if (!pv) return null;
      const m = new THREE.Mesh(pv.quad.geometry, faceMat()); m.matrixAutoUpdate = false; m.matrix.copy(pv.group.matrix); m.renderOrder = 4; return m;
    }
    if (hit.kind === 'axis') {
      const d = { x: [1, 0, 0], y: [0, 1, 0], z: [0, 0, 1] }[hit.id]; if (!d) return null;
      const L = this.axisLen * 1.6;
      const l = new LineSegments2(new LineSegmentsGeometry().setPositions([0, 0, 0, d[0] * L, d[1] * L, d[2] * L]), lineMat(4)); l.userData.own = true; l.renderOrder = 8; return l;
    }
    return null;
  }

  // ------------------------------------------------------------------ display options
  setShowPlanes(v) { this.showPlanes = v; this.refreshPlanes(); }
  refreshPlanes() { for (const pv of this.planeViews.values()) { const on = this.planeShown(pv.id); pv.group.visible = on; pv.pick.visible = on; } this._planesFor = this._planeKey(); this.invalidatePick(); }
  setShowEdges(v) { this.showEdges = v; for (const bv of this.bodies.values()) this._styleBody(bv, bv.info); this.dirty = true; }
  setBodiesHidden(v) { this.hideBodies = v; for (const bv of this.bodies.values()) { bv.group.visible = bv.info.visible !== false && !v; for (const o of bv.pickObjs || []) o.visible = bv.group.visible; } this.invalidatePick(); }

  /** Section view: plane = {origin, normal} or null. Back faces are drawn flat so the cut looks capped. */
  setSection(plane) { this.section = plane; this._applySection(); this.invalidatePick(); }

  _applySection() {
    const planes = this.section ? [new THREE.Plane().setFromNormalAndCoplanarPoint(new THREE.Vector3(...this.section.normal).negate(), new THREE.Vector3(...this.section.origin))] : [];
    for (const bv of this.bodies.values()) {
      bv.mesh.material.clippingPlanes = planes; bv.edges.material.clippingPlanes = planes; bv.outline.material.clippingPlanes = planes; this._styleBody(bv, bv.info);
      bv.mesh.material.side = planes.length ? THREE.FrontSide : THREE.DoubleSide; bv.mesh.material.needsUpdate = true;
      if (bv.cap) { bv.group.remove(bv.cap); bv.cap.material.dispose(); bv.cap = null; }
      if (planes.length) {
        const col = new THREE.Color(bv.info.color).multiplyScalar(0.55);
        bv.cap = new THREE.Mesh(bv.geo, new THREE.MeshBasicMaterial({ color: col, side: THREE.BackSide, clippingPlanes: planes }));
        bv.group.add(bv.cap);
      }
    }
    PICK_FACE_MAT.clippingPlanes = planes; PICK_FACE_MAT.needsUpdate = true;
  }

  // ------------------------------------------------------------------ frame
  _frame() {
    if (this.anim) this.anim();
    if (!this.dirty) return;
    this.dirty = false;
    this._applyCamera();
    const { back, up, right } = this.basis();
    const D = this.camera.position.distanceTo(this.target);
    this.headlight.position.copy(this.target).addScaledVector(back, D).addScaledVector(right, -D * 0.75).addScaledVector(up, D * 0.7);
    this.headlight.target.position.copy(this.target);
    this.fill.position.copy(this.target).addScaledVector(back, D).addScaledVector(right, D * 1.0).addScaledVector(up, D * 0.1);
    this.fill.target.position.copy(this.target);
    // origin triad: constant size on screen
    if (this._planesFor !== this._planeKey()) this.refreshPlanes();      // planes step aside while a sketch is open, and all show while one is being picked
    this.axisLen = 38 / this.zoom;
    this.axesGroup.scale.setScalar(this.axisLen);
    this.axesGroup.children[3].scale.setScalar(1);
    this.renderer.setRenderTarget(null);
    this.renderer.render(this.scene, this.camera);
    // view cube follows the camera
    if (this.cubeEl) {
      const r = right, u = up, b = back;
      this.cubeEl.style.transform = `matrix3d(${r.x},${-u.x},${b.x},0, ${r.y},${-u.y},${b.y},0, ${r.z},${-u.z},${b.z},0, 0,0,0,1)`;
    }
    this._placePlaneLabels();
    this.app.handles?.frame();
    this.app.onRender?.();
  }

  /** PNG data URL of the model. opts: {view, width, height, fit, background, yaw, pitch, zoom, target} */
  capture(opts = {}) {
    const w = opts.width || 1280, h = opts.height || 860;
    const save = { yaw: this.yaw, pitch: this.pitch, zoom: this.zoom, target: this.target.clone(), w: this.w, h: this.h };
    const hlVisible = this.groups.hl.visible;
    try {
      if (opts.view && opts.view !== 'current') {
        if (typeof opts.view === 'string') { const v = VIEWS[opts.view] || VIEWS.iso; this.yaw = v[0] * DEG; this.pitch = v[1] * DEG; }
        else if (opts.view.dir) { const d = new THREE.Vector3(...opts.view.dir).normalize(); this.pitch = Math.asin(d.z); this.yaw = Math.abs(d.z) > 0.9999 ? -90 * DEG : Math.atan2(d.y, d.x); }
      }
      if (opts.yaw !== undefined) this.yaw = opts.yaw * DEG;
      if (opts.pitch !== undefined) this.pitch = opts.pitch * DEG;
      this.w = w; this.h = h;
      if (opts.fit !== false || opts.view) {
        const box = opts.box ? new THREE.Box3(new THREE.Vector3(...opts.box[0]), new THREE.Vector3(...opts.box[1])) : this.bounds();
        if (box.isEmpty()) box.set(new THREE.Vector3(-40, -40, -40), new THREE.Vector3(40, 40, 40));
        const c = box.getCenter(new THREE.Vector3()); const { right, up } = this.basis(); let ex = 1e-6, ey = 1e-6;
        for (let i = 0; i < 8; i++) { const p = new THREE.Vector3(i & 1 ? box.max.x : box.min.x, i & 2 ? box.max.y : box.min.y, i & 4 ? box.max.z : box.min.z).sub(c); ex = Math.max(ex, Math.abs(p.dot(right))); ey = Math.max(ey, Math.abs(p.dot(up))); }
        this.zoom = Math.min(w / (2 * ex * 1.18), h / (2 * ey * 1.18)) * (opts.zoom_factor || 1); this.target.copy(c);
      }
      if (opts.hide_highlights) this.groups.hl.visible = false;
      const rt = new THREE.WebGLRenderTarget(w, h, { samples: 4, depthBuffer: true });
      const cam = new THREE.OrthographicCamera(); this._applyCamera(cam, w, h);
      this.scene.traverse((x) => { if (x.material?.isLineMaterial) x.material.resolution.set(w, h); else if (x.material?.uniforms?.res) x.material.uniforms.res.value.set(w, h); });
      this.axesGroup.scale.setScalar(38 / this.zoom);
      const bg = this.scene.background; this.scene.background = new THREE.Color(opts.background || (css('--text') === '#e6e9ee' ? '#2c2e32' : '#f1f2f4'));
      const r = this.renderer; r.setRenderTarget(rt); r.clear(); r.render(this.scene, cam);
      const px = new Uint8Array(w * h * 4); r.readRenderTargetPixels(rt, 0, 0, w, h, px); r.setRenderTarget(null);
      this.scene.background = bg; rt.dispose();
      const cv = document.createElement('canvas'); cv.width = w; cv.height = h; const ctx = cv.getContext('2d'); const img = ctx.createImageData(w, h);
      for (let y = 0; y < h; y++) img.data.set(px.subarray((h - 1 - y) * w * 4, (h - y) * w * 4), y * w * 4);
      // render targets hold linear colour; convert to sRGB for the PNG
      const dta = img.data; for (let i = 0; i < dta.length; i += 4) { for (let k = 0; k < 3; k++) { const v = dta[i + k] / 255; dta[i + k] = Math.round(255 * (v <= 0.0031308 ? 12.92 * v : 1.055 * Math.pow(v, 1 / 2.4) - 0.055)); } dta[i + 3] = 255; }
      ctx.putImageData(img, 0, 0);
      opts._draw?.(ctx, w, h, this);
      return cv.toDataURL('image/png');
    } finally {
      this.yaw = save.yaw; this.pitch = save.pitch; this.zoom = save.zoom; this.target.copy(save.target); this.w = save.w; this.h = save.h;
      this.groups.hl.visible = hlVisible; this._res(); this.invalidatePick();
    }
  }
}
