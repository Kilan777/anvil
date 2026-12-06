// Assembly workspace (the UI of an Assembly tab): insert parts and sub-assemblies, mate them, drag them, measure them.
// The app calls these hooks while an Assembly tab is showing (app.mode === 'asm'); state.assembly and state.bodies come
// from anvil/assembly snapshot().  Data model, operations and the solver: docs/assembly.md.
import * as THREE from 'three';
import * as api from './api.js';
import { icon as baseIcon, hasIcon } from './icons.js';
import ASM_ICONS from './icons_assembly.js';
import { el, esc, menu, modal, promptModal, toast, fmt, closeMenus } from './ui.js';

if (!document.querySelector('link[href*="assembly.css"]')) {       // until index.html links it
  document.head.appendChild(el('link', { rel: 'stylesheet', href: '/css/assembly.css' }));
}

/** Shortcuts of the assembly workspace: one table, resolved through commandFor() (and the app's own table when it has one). */
export const ASSEMBLY_SHORTCUTS = [
  { id: 'asm.insert', label: 'Insert parts and assemblies', key: 'I' },
  { id: 'asm.mate.fastened', label: 'Fastened mate', key: 'M' },
  { id: 'asm.mate.revolute', label: 'Revolute mate', key: 'Q' },
  { id: 'asm.mate.slider', label: 'Slider mate', key: 'L' },
  { id: 'asm.mate.planar', label: 'Planar mate', key: 'Shift+P' },
  { id: 'asm.mate.cylindrical', label: 'Cylindrical mate', key: 'Y' },
  { id: 'asm.mate.ball', label: 'Ball mate', key: 'B' },
  { id: 'asm.mate.parallel', label: 'Parallel mate', key: '' },
  { id: 'asm.mate.pin_slot', label: 'Pin slot mate', key: '' },
  { id: 'asm.mate.tangent', label: 'Tangent mate', key: '' },
  { id: 'asm.mate.width', label: 'Width mate', key: '' },
  { id: 'asm.relation.gear', label: 'Gear relation', key: '' },
  { id: 'asm.relation.rack_pinion', label: 'Rack and pinion relation', key: '' },
  { id: 'asm.relation.screw', label: 'Screw relation', key: '' },
  { id: 'asm.relation.linear', label: 'Linear relation', key: '' },
  { id: 'asm.connector', label: 'Mate connector', key: '' },
  { id: 'asm.connectors.toggle', label: 'Hide / show mate connectors', key: 'J' },
  { id: 'asm.group', label: 'Group', key: 'G' },
  { id: 'asm.fix', label: 'Fix / unfix', key: 'Shift+X' },
  { id: 'asm.pattern.linear', label: 'Linear pattern of instances', key: '' },
  { id: 'asm.pattern.circular', label: 'Circular pattern of instances', key: '' },
  { id: 'asm.replicate', label: 'Replicate', key: '' },
  { id: 'asm.positions', label: 'Named positions', key: '' },
  { id: 'asm.explode', label: 'Exploded views', key: '' },
  { id: 'asm.bom', label: 'Bill of materials', key: '' },
  { id: 'asm.section', label: 'Section view of the assembly', key: '' },
  { id: 'asm.interference', label: 'Interference check', key: '' },
  { id: 'asm.mass', label: 'Mass properties of the assembly', key: '' },
  { id: 'asm.hide', label: 'Hide selected', key: 'Shift+H' },
  { id: 'asm.showall', label: 'Show all', key: 'Shift+A' },
  { id: 'asm.delete', label: 'Delete selected', key: 'Delete' },
];

/** The command id a key press stands for in an assembly, or null. */
export function commandFor(e, app) {
  const viaApp = app?.keys?.lookup?.(e, 'assembly');
  if (viaApp) return viaApp;
  if (e.ctrlKey || e.metaKey || e.altKey) return null;
  let k = e.key.length === 1 ? e.key.toUpperCase() : e.key;
  if (k === 'Backspace') k = 'Delete';
  const want = (e.shiftKey && e.key.length === 1 ? 'Shift+' : '') + k;
  return ASSEMBLY_SHORTCUTS.find((s) => s.key && s.key === want)?.id || null;
}

// mate types: what each one locks ([tx, ty, tz, rx, ry, rz] of the moving connector in the reference connector's frame)
const MATES = {
  fastened: { label: 'Fastened', icon: 'mate_fastened', rows: [1, 1, 1, 1, 1, 1], tip: 'No motion: the two connectors coincide.' },
  revolute: { label: 'Revolute', icon: 'mate_revolute', rows: [1, 1, 1, 1, 1, 0], value: 'Angle', unit: 'deg', tip: 'Rotation about the connector Z axis.' },
  slider: { label: 'Slider', icon: 'mate_slider', rows: [1, 1, 0, 1, 1, 1], value: 'Distance', unit: 'len', tip: 'Translation along the connector Z axis.' },
  planar: { label: 'Planar', icon: 'mate_planar', rows: [0, 0, 1, 1, 1, 0], tip: 'Sliding and turning in the connector XY plane.' },
  cylindrical: { label: 'Cylindrical', icon: 'mate_cylindrical', rows: [1, 1, 0, 1, 1, 0], value: 'Distance', unit: 'len', tip: 'Rotation about and translation along the Z axis.' },
  ball: { label: 'Ball', icon: 'mate_ball', rows: [1, 1, 1, 0, 0, 0], tip: 'The two points coincide; any rotation.' },
  parallel: { label: 'Parallel', icon: 'mate_parallel', rows: [0, 0, 0, 1, 1, 0], tip: 'The two Z axes stay parallel.' },
  pin_slot: { label: 'Pin slot', icon: 'mate_pin_slot', rows: [0, 1, 1, 1, 1, 0], value: 'Distance', unit: 'len', tip: 'Rotation about Z and translation along the X axis of the second connector (the slot).' },
  tangent: { label: 'Tangent', icon: 'mate_tangent', rows: [0, 0, 0, 0, 0, 0], pick: 'face', tip: 'Two faces touch: flat, cylindrical or spherical.' },
  width: { label: 'Width', icon: 'mate_width', rows: [0, 0, 1, 1, 1, 0], pick: 'faces2', tip: 'A tab centred in a slot: the plane half-way between two faces of one part on that of the other.' },
};
const MAIN_MATES = ['fastened', 'revolute', 'slider', 'planar', 'cylindrical'];
const MORE_MATES = ['ball', 'parallel', 'pin_slot', 'tangent', 'width'];
const JOINTS = ['fastened', 'revolute', 'slider', 'planar', 'cylindrical', 'ball', 'parallel', 'pin_slot'];
const RELATIONS = {
  gear: { label: 'Gear', icon: 'rel_gear', n: 2, field: 'ratio', flabel: 'Ratio (turns of the second per turn of the first)', dflt: '1', tip: 'Two mates that turn: the second turns ratio times as far as the first.', needs: ['rz', 'rz'] },
  rack_pinion: { label: 'Rack and pinion', icon: 'rel_rack_pinion', n: 2, field: 'travel', flabel: 'Travel per turn', dflt: '', tip: 'A revolute and a slider: the slider moves this far for every turn.', needs: ['rz', 'len'] },
  screw: { label: 'Screw', icon: 'rel_screw', n: 1, field: 'pitch', flabel: 'Pitch (travel per turn)', dflt: '', tip: 'A cylindrical mate whose travel follows its rotation.', needs: ['cyl'] },
  linear: { label: 'Linear', icon: 'rel_linear', n: 2, field: 'ratio', flabel: 'Ratio (travel of the second per travel of the first)', dflt: '1', tip: 'Two sliders: the second moves ratio times as far as the first.', needs: ['len', 'len'] },
};
const PATTERNS = { linear_pattern: { label: 'Linear pattern', icon: 'asm_pattern_linear' }, circular_pattern: { label: 'Circular pattern', icon: 'asm_pattern_circular' } };
const OFFSETS = [['x', 'Offset X', 0, 'len'], ['y', 'Offset Y', 1, 'len'], ['z', 'Offset Z', 2, 'len'], ['rz', 'Rotation about Z', 5, 'deg']];
const MOVES = [['x', 'Move X', 'len'], ['y', 'Move Y', 'len'], ['z', 'Move Z', 'len'], ['rx', 'Turn about X', 'deg'], ['ry', 'Turn about Y', 'deg'], ['rz', 'Turn about Z', 'deg']];
const COMP = { x: { label: 'X', unit: 'len' }, y: { label: 'Y', unit: 'len' }, z: { label: 'Distance', unit: 'len' }, rz: { label: 'Angle', unit: 'deg' } };
const UNIT_MM = { mm: 1, cm: 10, m: 1000, in: 25.4, ft: 304.8 };
const ORIGIN = {                           // connectors on the assembly origin: the point itself and the three default planes
  origin: { label: 'Origin', z: [0, 0, 1], x: [1, 0, 0], at: [0, 0, 0] },
  top: { label: 'Top plane', z: [0, 0, 1], x: [1, 0, 0], at: [1, 1, 0] },
  front: { label: 'Front plane', z: [0, -1, 0], x: [1, 0, 0], at: [1, 0, 1] },
  right: { label: 'Right plane', z: [1, 0, 0], x: [0, 1, 0], at: [0, 1, 1] },
};
const AXES = { x: [1, 0, 0], y: [0, 1, 0], z: [0, 0, 1], '-x': [-1, 0, 0], '-y': [0, -1, 0], '-z': [0, 0, -1] };

const svg = (d) => `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round">${d}</svg>`;
const ic = (name, fallback = 'part') => (ASM_ICONS[name] ? svg(ASM_ICONS[name]) : baseIcon(hasIcon(name) ? name : fallback));
const mi = (name, fallback) => (hasIcon(name) ? name : fallback);      // icon name for ui.js menus (falls back until the table is merged)

// small vector helpers on [x, y, z]
const sub = (a, b) => [a[0] - b[0], a[1] - b[1], a[2] - b[2]];
const add = (a, b) => [a[0] + b[0], a[1] + b[1], a[2] + b[2]];
const mul = (a, s) => [a[0] * s, a[1] * s, a[2] * s];
const dot = (a, b) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
const cross = (a, b) => [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]];
const len = (a) => Math.hypot(a[0], a[1], a[2]);
const unit = (a) => { const l = len(a) || 1; return [a[0] / l, a[1] / l, a[2] / l]; };
/** The same repeatable X for a Z as the server uses (anvil/assembly/connectors.py canonical_x). */
function canonicalX(z) {
  let x = Math.abs(z[2]) > 0.999 ? [1, 0, 0] : cross([0, 0, 1], z);
  x = sub(x, mul(z, dot(x, z)));
  return unit(x);
}
const cap = (s) => (s ? s[0].toUpperCase() + s.slice(1) : s);
const plural = (n, word) => `${n} ${word}${n === 1 ? '' : 's'}`;

export class Assembly {
  constructor(app) {
    this.app = app;
    this.sel = [];                 // [{kind: 'inst' | 'mate' | 'conn', id} | {kind: 'geo', id: 'face:i1:3', hit}]
    this.dlg = null;               // open mate dialog
    this.ins = null;               // open insert dialog
    this.anim = null;              // open animate panel
    this.side = null;              // any other open side dialog: {kind, close()}
    this.hover = null;             // {cands, best} under the cursor while picking a connector
    this.hoverMate = null;         // mate id under the mouse in the list
    this.hoverConn = null;
    this.drag = null;
    this.explode = null;           // exploded view being shown: {auto: factor} | {steps, t}
    this.open = { inst: true, conns: true, mates: true, subs: {} };
    this.active = false;
    this.tbBtns = {};
    this.showConns = localStorage.getItem('anvil-asm-connectors') !== '0';
    this.liveClash = localStorage.getItem('anvil-asm-clash') === '1';
    this.clash = new Set();
    this._cands = new Map();
    this._render = () => { this._prevRender?.(); this.drawOverlay(); };
    this.pickTool = { cursor: 'crosshair', pointermove: (e, p) => { this.hoverAt(p, e); return true; } };
  }

  // ------------------------------------------------------------------ data
  get asm() { return this.app.state?.assembly || { instances: [], mates: [], connectors: [], positions: [], explodes: [] }; }
  inst(id) { return this.asm.instances.find((i) => i.id === id); }
  mate(id) { return this.asm.mates.find((m) => m.id === id); }
  conn(id) { return (this.asm.connectors || []).find((c) => c.id === id); }
  /** The top-level instance a drawn body (or a row of the tree) belongs to. */
  topOf(bodyId) { return bodyId === null || bodyId === undefined ? null : String(bodyId).split('.')[0]; }
  topInst(bodyId) { return this.inst(this.topOf(bodyId)); }
  bodiesOf(instId) { return (this.app.state?.bodies || []).filter((b) => (b.inst || b.id) === instId).map((b) => b.id); }
  /** The body a connector summary ({inst, leaf}) sits on. */
  bodyOfConn(c) { return c && c.inst ? (c.leaf ? `${c.inst}.${c.leaf}` : c.inst) : null; }
  partName(bodyId) { return this.app.body?.(bodyId)?.name || this.topInst(bodyId)?.name || bodyId; }
  selected(kind) { return this.sel.filter((s) => s.kind === kind).map((s) => s.id); }
  /** Instances the selection stands for: whole instances picked in the list, and the instances of picked geometry. */
  selectedInsts() { return [...new Set(this.sel.filter((s) => s.kind === 'inst' || s.kind === 'geo').map((s) => (s.kind === 'inst' ? s.id : this.topOf(s.hit.body))))].filter((id) => this.inst(id)); }
  get vp() { return this.app.viewport; }
  lenUnit() { return this.app.state?.units || 'mm'; }
  fmtLen(mm) { return `${+(mm / (UNIT_MM[this.lenUnit()] || 1)).toFixed(3)} ${this.lenUnit()}`; }
  fmtComp(comp, v) { return v === null || v === undefined ? '' : (comp === 'rz' ? `${+v.toFixed(2)}°` : this.fmtLen(v)); }
  fmtValue(m) { return m.value === null || m.value === undefined ? '' : (m.unit === 'deg' ? `${+m.value.toFixed(2)}°` : this.fmtLen(m.value)); }
  query(body) { return api.post('/api/assembly', { tab: this.asm.id, ...body }); }
  hud(text) { const h = document.getElementById('hud'); if (h) h.textContent = text || ''; }

  // ------------------------------------------------------------------ app hooks: activation, state
  setActive(on) {
    if (on === this.active) return;
    this.active = on;
    const host = document.getElementById('overlay');
    const app = this.app;
    if (on) {
      this.ov = document.createElementNS('http://www.w3.org/2000/svg', 'svg'); this.ov.setAttribute('class', 'asm-ov'); host.appendChild(this.ov);
      this._prevRender = app.onRender; app.onRender = this._render;
      this._planes = this.vp.showPlanes; this.vp.setShowPlanes(false);          // an assembly shows parts, not the Part Studio planes
      // the bottom bar (hover readout, measure) and the section button are the Part Studio's: they do not know instances
      this._appHover = Object.getOwnPropertyDescriptor(app, 'onHover'); app.onHover = (hit) => this.onHover(hit);
      this._appSection = Object.getOwnPropertyDescriptor(app, 'toggleSection'); app.toggleSection = () => this.toggleSection();
      this._keyUp = (e) => { if (e.key === 'Shift' && this.dlg && this.mouse) this.hoverAt(this.mouse, e); };
      this._keyDown = (e) => { if (e.key === 'Shift' && this.dlg && this.mouse && !e.repeat) this.hoverAt(this.mouse, e); };
      window.addEventListener('keyup', this._keyUp); window.addEventListener('keydown', this._keyDown);
      // connector points are for the part under the cursor: none while the cursor is off the view
      this._leave = () => { if (this.hover && this.vp.tool === this.pickTool) { this.hover = null; this.mouse = null; this.vp.setExternalHover(null); this.hud(''); this.vp.requestRender(); } };
      this.vp.canvas.addEventListener('pointerleave', this._leave);
    } else {
      this.closeDialogs(); this.cancelDrag();
      this.ov?.remove(); this.ov = null;
      if (app.onRender === this._render) app.onRender = this._prevRender || null;
      this._prevRender = null;
      if (this._appHover) Object.defineProperty(app, 'onHover', this._appHover); else delete app.onHover;
      if (this._appSection) Object.defineProperty(app, 'toggleSection', this._appSection); else delete app.toggleSection;
      window.removeEventListener('keyup', this._keyUp); window.removeEventListener('keydown', this._keyDown);
      this.vp.canvas.removeEventListener('pointerleave', this._leave);
      if (this.vp.section) this.vp.setSection(null);
      this.sel = []; this.hover = null; this.explode = null;
      document.getElementById('asm-empty')?.remove();
      const out = document.getElementById('status-measure'); if (out) out.innerHTML = '';
      this.vp.setTool(null);
      if (this._planes !== undefined) { this.vp.setShowPlanes(this._planes); this._planes = undefined; }
    }
  }

  onState(st) {
    if (!this.active || !st.assembly) return;
    if (this.app.onRender !== this._render) { this._prevRender = this.app.onRender; this.app.onRender = this._render; }
    const ids = new Set([...st.assembly.instances.map((i) => i.id), ...st.assembly.mates.map((m) => m.id), ...(st.assembly.connectors || []).map((c) => c.id)]);
    const bodies = new Map(st.bodies.map((b) => [b.id, b]));
    this.sel = this.sel.filter((s) => (s.kind === 'geo' ? bodies.has(s.hit.body) && bodies.get(s.hit.body).rev === s.rev : ids.has(s.id)));
    if (this.dlg?.id && !this.mate(this.dlg.id)) this.closeMateDialog();          // the mate was undone
    else if (this.dlg) this.syncMateDialog();
    if (this.anim && !this.mate(this.anim.id)) this.closeAnimate();
    this.side?.onState?.();
    if (this.explode) this.applyExplode();
    this.applySelection();
    this.emptyHint();
    this.vp.requestRender();
  }

  emptyHint() {
    let h = document.getElementById('asm-empty');
    const show = this.active && !this.asm.instances.length && !this.ins;
    if (!show) { h?.remove(); return; }
    if (h) return;
    h = el('div', { id: 'asm-empty', class: 'asm-empty', html: '<b>Empty assembly</b><span><a>Insert parts</a> (I) from the Part Studios of this document, then mate them.</span>' });
    h.querySelector('a').onclick = () => this.openInsert();
    document.getElementById('view').appendChild(h);
  }

  // ------------------------------------------------------------------ toolbar
  buildToolbar(tb) {
    this.tbBtns = {};
    const tool = (id, label, iconName, title, fn, cls = '') => {
      const b = el('button', { class: `tool ${cls}`, title, html: `${ic(iconName)}<span class="lbl">${label}</span>`, onclick: fn });
      this.tbBtns[id] = b; tb.appendChild(b); return b;
    };
    const key = (id) => { const k = ASSEMBLY_SHORTCUTS.find((s) => s.id === id)?.key; return k ? ` (${k})` : ''; };
    const skey = (id) => ASSEMBLY_SHORTCUTS.find((s) => s.id === id)?.key || '';
    const sep = () => tb.appendChild(el('div', { class: 'tb-sep' }));
    const drop = (id, label, iconName, title, items) => {
      const b = el('button', { class: 'tool', title, html: `${ic(iconName)}<span class="lbl">${label}</span><span class="car">${baseIcon('chevron')}</span>` });
      b.onclick = () => menu(b, items());
      this.tbBtns[id] = b; tb.appendChild(b); return b;
    };
    tool('insert', 'Insert', 'asm_insert', `Insert parts and assemblies${key('asm.insert')}`, () => this.openInsert(), 'primary');
    sep();
    for (const t of MAIN_MATES) tool(`mate.${t}`, MATES[t].label, MATES[t].icon, `${MATES[t].label} mate${key(`asm.mate.${t}`)}\n${MATES[t].tip}`, () => this.openMate(t));
    drop('more', 'More', 'mate_ball', 'More mates: ball, parallel, pin slot, tangent, width', () => MORE_MATES.map((t) => ({ label: `${MATES[t].label} mate`, icon: mi(MATES[t].icon, 'coincident'), key: skey(`asm.mate.${t}`), fn: () => this.openMate(t) })));
    drop('rel', 'Relations', 'rel_gear', 'Relations between mates: gear, rack and pinion, screw, linear', () => Object.entries(RELATIONS).map(([t, r]) => ({ label: `${r.label} relation`, icon: mi(r.icon, 'pattern'), key: skey(`asm.relation.${t}`), fn: () => this.openRelation(t) })));
    sep();
    tool('connector', 'Connector', 'asm_connector', `Mate connector: a named point with axes on a part or on the origin, to mate to${key('asm.connector')}`, () => this.openConnector());
    tool('group', 'Group', 'asm_group', `Group: lock the selected instances together as they are${key('asm.group')}`, () => this.groupSelected());
    tool('fix', 'Fix', 'asm_fix', `Fix / unfix the selected instances in space${key('asm.fix')}`, () => this.fixSelected());
    sep();
    drop('pattern', 'Pattern', 'asm_pattern_linear', 'Patterns of instances, Replicate', () => [
      { label: 'Linear pattern…', icon: mi('asm_pattern_linear', 'pattern'), fn: () => this.openPattern('linear_pattern') },
      { label: 'Circular pattern…', icon: mi('asm_pattern_circular', 'pattern'), fn: () => this.openPattern('circular_pattern') },
      '-',
      { label: 'Replicate…', icon: mi('asm_replicate', 'pattern'), fn: () => this.openReplicate() },
    ]);
    drop('tools', 'Tools', 'asm_interference', 'Interference, mass, bill of materials, positions, exploded and section views, export', () => [
      { label: 'Interference check', icon: mi('asm_interference', 'boolean'), fn: () => this.interference() },
      { label: 'Show interference while dragging', icon: mi('asm_interference', 'boolean'), check: this.liveClash, fn: () => { this.liveClash = !this.liveClash; localStorage.setItem('anvil-asm-clash', this.liveClash ? '1' : '0'); toast(this.liveClash ? 'Parts that run into each other while you drag turn red' : 'Interference while dragging is off'); } },
      { label: 'Mass properties', icon: mi('asm_mass', 'info'), fn: () => this.massProps() },
      { label: 'Bill of materials…', icon: mi('asm_bom', 'table'), fn: () => this.openBom() },
      '-',
      { label: 'Named positions…', icon: mi('asm_position', 'history'), fn: () => this.openPositions() },
      { label: 'Exploded views…', icon: mi('asm_explode', 'transform'), fn: () => this.openExplode() },
      { label: 'Section view…', icon: mi('asm_section', 'section'), fn: () => this.openSection() },
      { label: this.showConns ? 'Hide mate connectors' : 'Show mate connectors', icon: mi('asm_connector', 'eye'), key: skey('asm.connectors.toggle'), fn: () => this.toggleConnectors() },
      '-',
      { head: 'Export the assembly' },
      { label: 'STEP', icon: 'export', fn: () => this.exportAsm('step') },
      { label: 'STL', icon: 'export', fn: () => this.exportAsm('stl') },
    ]);
    this.markTools();
  }

  markTools() {
    for (const [id, b] of Object.entries(this.tbBtns)) {
      const on = (this.dlg && id === `mate.${this.dlg.type}`) || (this.ins && id === 'insert') || (this.dlg && id === 'more' && MORE_MATES.includes(this.dlg.type))
        || (this.side?.kind === 'connector' && id === 'connector') || (this.side?.kind === 'relation' && id === 'rel') || (this.side?.kind === 'pattern' && id === 'pattern');
      b.classList.toggle('on', !!on);
    }
  }

  // ------------------------------------------------------------------ left panel
  renderPanel(host) {
    this.host = host;
    const a = this.asm;
    const head = (title, key, actions = []) => {
      const h = el('div', { class: 'sec-h' });
      const chev = el('button', { html: baseIcon('chevron'), title: 'Collapse', style: this.open[key] ? '' : 'transform:rotate(-90deg)' });
      chev.onclick = () => { this.open[key] = !this.open[key]; this.app.tree.render(); };
      h.appendChild(chev); h.appendChild(el('span', { html: title })); h.appendChild(el('span', { class: 'fill' }));
      for (const x of actions) h.appendChild(el('button', { html: x.html, title: x.title, onclick: x.fn }));
      return h;
    };
    host.appendChild(head(`Instances <span class="cnt">(${a.instances.length})</span>`, 'inst', [{ html: baseIcon('plus'), title: 'Insert parts and assemblies (I)', fn: () => this.openInsert() }]));
    if (this.open.inst) {
      host.appendChild(this.originRow());
      if (!a.instances.length) host.appendChild(el('div', { class: 'empty', text: 'No parts yet. Insert parts from a Part Studio.' }));
      for (const i of a.instances) this.instRows(host, i, 0);
    }
    const conns = a.connectors || [];
    if (conns.length) {
      host.appendChild(head(`Mate connectors <span class="cnt">(${conns.length})</span>`, 'conns', [
        { html: baseIcon(this.showConns ? 'eye' : 'eyeoff'), title: this.showConns ? 'Hide mate connectors in the view (J)' : 'Show mate connectors in the view (J)', fn: () => this.toggleConnectors() },
        { html: baseIcon('plus'), title: 'Mate connector', fn: () => this.openConnector() }]));
      if (this.open.conns) for (const c of conns) host.appendChild(this.connRow(c));
    }
    host.appendChild(head(`Mate features <span class="cnt">(${a.mates.length})</span>`, 'mates'));
    if (this.open.mates) {
      if (!a.mates.length) host.appendChild(el('div', { class: 'empty', text: a.instances.length > 1 ? 'Pick a mate type, then a point on each of two parts.' : 'Mates position parts relative to each other.' }));
      for (const m of a.mates) host.appendChild(this.mateRow(m));
    }
    if (a.instances.length) {
      const errs = a.mates.filter((m) => m.status === 'error').length + a.instances.filter((i) => i.missing).length;
      const free = a.dof || 0;
      const grounded = a.instances.some((i) => i.fixed) || a.mates.some((m) => m.kind === 'mate' && !m.suppressed && ((m.a && !m.a.inst) || (m.b && !m.b.inst)));
      host.appendChild(el('div', { class: 'asm-status' + (errs ? ' err' : ''), title: `Solved in ${a.solve_ms} ms (${a.iterations} iterations)`,
        html: (errs ? `<b>${errs} problem${errs > 1 ? 's' : ''}</b> · ` : '') + (free ? `${free} degree${free > 1 ? 's' : ''} of freedom` : 'Fully constrained') + (grounded || !free ? '' : ' · nothing is fixed') }));
    }
    this.markRows();
  }

  /** The assembly origin: a row that can be picked as a mate connector (the point, or one of the three default planes). */
  originRow() {
    const row = el('div', { class: 'row asm-origin' });
    row.appendChild(el('span', { class: 'ico', html: ic('asm_origin', 'origin') }));
    row.appendChild(el('span', { class: 'name', text: 'Origin' }));
    for (const k of ['top', 'front', 'right']) {
      row.appendChild(el('button', { class: 'act keep asm-pl', text: cap(k), title: `${ORIGIN[k].label}: click while picking a mate connector to mate to it`,
        onclick: (e) => { e.stopPropagation(); this.pickOrigin(k); }, onmouseenter: () => { this.hoverOrigin = k; this.vp.requestRender(); }, onmouseleave: () => { this.hoverOrigin = null; this.vp.requestRender(); } }));
    }
    row.title = 'The origin of the assembly. While picking a mate connector, click here (or on the origin in the view) to mate a part to it.';
    row.onclick = () => this.pickOrigin('origin');
    row.onmouseenter = () => { this.hoverOrigin = 'origin'; this.vp.requestRender(); };
    row.onmouseleave = () => { this.hoverOrigin = null; this.vp.requestRender(); };
    return row;
  }

  pickOrigin(k) {
    const picking = (this.dlg && this.dlg.active !== null && !MATES[this.dlg.type].pick) || (this.side?.kind === 'connector' && this.side.picking);
    if (!picking) { toast('The origin can be picked while a mate dialog asks for a connector'); return; }
    this.pickConnector(this.originCand(k));
  }

  instRows(host, i, depth) {
    host.appendChild(this.instRow(i, depth));
    if (i.kind === 'assembly' && this.open.subs[i.id]) for (const c of i.children || []) this.instRows(host, c, depth + 1);
  }

  instRow(i, depth = 0) {
    const app = this.app;
    const top = depth === 0;
    const topId = this.topOf(i.id);
    const row = el('div', { class: 'row asm-inst' + (depth ? ' sub' : '') + (i.visible ? '' : ' hidden-item') + (i.missing ? ' err-row' : ''), style: depth > 1 ? `padding-left:${12 + depth * 14}px` : '' });
    if (top) row.dataset.iid = i.id; else row.dataset.sub = i.id;
    if (i.kind === 'assembly') {
      const tw = el('span', { class: 'twist', style: this.open.subs[i.id] ? '' : 'transform:rotate(-90deg)', html: baseIcon('chevron'), title: 'Show the instances inside' });
      tw.onclick = (e) => { e.stopPropagation(); this.open.subs[i.id] = !this.open.subs[i.id]; app.tree.render(); };
      row.appendChild(tw);
      row.appendChild(el('span', { class: 'ico', html: ic(i.flexible ? 'asm_flexible' : 'asm_subasm', 'assembly'), title: i.flexible ? 'Flexible sub-assembly: its mates move in this assembly' : 'Rigid sub-assembly' }));
    } else row.appendChild(el('span', { class: 'swatch', style: `background:${i.color}` }));
    const from = i.kind === 'assembly' ? `the assembly ${i.part}` : `${i.part} from ${i.studio}`;
    row.appendChild(el('span', { class: 'name', text: i.name, title: i.missing ? `${i.name}: ${i.message}` : `${i.name}  ·  ${from}${i.config_name ? `, configuration ${i.config_name}` : ''}${i.pattern ? `  ·  made by ${this.mate(i.pattern)?.name || 'a pattern'}` : ''}` }));
    if (i.config_name) row.appendChild(el('span', { class: 'ms asm-cfg', text: i.config_name, title: `Configuration: ${i.config_name}` }));
    if (i.missing) row.appendChild(el('span', { class: 'dot error', title: i.message }));
    else if (i.pattern) row.appendChild(el('span', { class: 'ms', text: 'copy', title: `Placed by ${this.mate(i.pattern)?.name || 'a pattern'}: it moves with its seed` }));
    else if (!i.fixed && i.dof > 0 && (top || this.inst(topId)?.flexible)) row.appendChild(el('span', { class: 'ms', text: `${i.dof} DOF`, title: `${plural(i.dof, 'degree')} of freedom of its own (what its mates leave it against the parts it is mated to)` }));
    if (top) {
      row.appendChild(el('button', { class: 'act' + (i.visible ? '' : ' keep'), html: baseIcon(i.visible ? 'eye' : 'eyeoff'), title: i.visible ? 'Hide' : 'Show',
        onclick: (e) => { e.stopPropagation(); app.op('asm_update_instance', { id: i.id, visible: !i.visible, live: true }); } }));
      row.appendChild(el('button', { class: 'act' + (i.fixed ? ' keep on' : ''), html: ic('asm_pin', 'fix'), title: i.fixed ? 'Fixed in space (click to release)' : 'Fix in space',
        onclick: (e) => { e.stopPropagation(); app.op('asm_update_instance', { id: i.id, fixed: !i.fixed }); } }));
      row.ondblclick = () => this.renameRow(row, i.name, (name) => app.op('asm_update_instance', { id: i.id, name }));
    } else if (i.fixed) row.appendChild(el('span', { class: 'ms', text: 'fixed', title: 'Fixed in its own assembly' }));
    row.onclick = (e) => this.toggleSel('inst', topId, e);
    row.oncontextmenu = (e) => { e.preventDefault(); const t = this.inst(topId); if (t) menu({ x: e.clientX, y: e.clientY }, this.instMenu(t)); };
    row.onmouseenter = () => { if (i.missing) return; const ids = top ? this.bodiesOf(i.id) : (this.app.state.bodies || []).filter((b) => b.id === i.id || b.id.startsWith(`${i.id}.`)).map((b) => b.id); this.rowHover = ids; this.vp.setExternalHover(ids.length === 1 ? { kind: 'body', id: ids[0] } : null); this.vp.requestRender(); };
    row.onmouseleave = () => { this.rowHover = null; this.vp.setExternalHover(null); this.vp.requestRender(); };
    return row;
  }

  connRow(c) {
    const app = this.app;
    const owner = c.inst ? (this.inst(c.inst)?.name || c.inst) : 'the origin';
    const shown = !c.hidden;
    const row = el('div', { class: 'row asm-conn' + (shown ? '' : ' hidden-item') + (c.status === 'error' ? ' err-row' : '') }); row.dataset.cid = c.id;
    row.appendChild(el('span', { class: 'ico', html: ic('asm_connector', 'point') }));
    row.appendChild(el('span', { class: 'name', text: c.name, title: `${c.name}  ·  on ${owner}` }));
    row.appendChild(el('button', { class: 'act' + (shown ? '' : ' keep'), html: baseIcon(shown ? 'eye' : 'eyeoff'), title: shown ? 'Hide in the view' : 'Show in the view',
      onclick: (e) => { e.stopPropagation(); app.op('asm_update_connector', { id: c.id, hidden: shown, live: true }); } }));
    row.onclick = (e) => {
      const picking = (this.dlg && this.dlg.active !== null && !MATES[this.dlg.type].pick);
      if (picking) this.pickConnector(this.connCand(c)); else this.toggleSel('conn', c.id, e);
    };
    row.ondblclick = () => this.openConnector(c.id);
    row.oncontextmenu = (e) => { e.preventDefault(); menu({ x: e.clientX, y: e.clientY }, this.connMenu(c)); };
    row.onmouseenter = () => { this.hoverConn = c.id; this.vp.requestRender(); };
    row.onmouseleave = () => { if (this.hoverConn === c.id) this.hoverConn = null; this.vp.requestRender(); };
    return row;
  }

  connMenu(c) {
    const app = this.app;
    return [
      { head: c.name },
      { label: 'Edit…', icon: 'rename', fn: () => this.openConnector(c.id) },
      { label: 'Rename', icon: 'rename', fn: () => { const row = this.host?.querySelector(`.row[data-cid="${c.id}"]`); if (row) this.renameRow(row, c.name, (name) => app.op('asm_update_connector', { id: c.id, name })); } },
      { label: c.hidden ? 'Show' : 'Hide', icon: c.hidden ? 'eye' : 'eyeoff', fn: () => app.op('asm_update_connector', { id: c.id, hidden: !c.hidden, live: true }) },
      { label: 'Flip primary axis', icon: mi('asm_flip', 'mirror'), fn: () => app.op('asm_update_connector', { id: c.id, flip: !c.flip }) },
      '-',
      { label: 'Delete mate connector', icon: 'delete', danger: true, key: 'Del', fn: () => app.op('asm_delete', { ids: [c.id] }) },
    ];
  }

  mateRow(m) {
    const kind = m.kind || (m.type === 'group' ? 'group' : 'mate');
    const def = MATES[m.type];
    const iconName = kind === 'group' ? 'mate_group' : kind === 'relation' ? RELATIONS[m.type]?.icon : kind === 'pattern' ? PATTERNS[m.type]?.icon : def?.icon;
    const row = el('div', { class: 'row asm-mate' + (m.suppressed ? ' suppressed' : '') + (m.status === 'error' ? ' err-row' : '') }); row.dataset.mid = m.id;
    row.appendChild(el('span', { class: 'ico', html: ic(iconName) }));
    const nm = (c) => (c?.ref ? (this.conn(c.ref)?.name || 'a connector') : c?.inst ? (this.inst(c.inst)?.name || '?') : 'the origin');
    const who = kind === 'group' ? (m.instances || []).map((id) => this.inst(id)?.name || id).join(', ')
      : kind === 'relation' ? (m.mates || []).map((id) => this.mate(id)?.name || id).join(' and ') + this.relText(m)
        : kind === 'pattern' ? `${(m.seeds || []).map((id) => this.inst(id)?.name || id).join(', ')}: ${plural((m.copies || []).length, 'copy').replace('copys', 'copies')}`
          : `${nm(m.a)} to ${nm(m.b)}`;
    row.appendChild(el('span', { class: 'name', text: m.name, title: m.message ? `${m.name}: ${m.message}` : `${m.name}  ·  ${who}` }));
    if (m.status === 'error' || m.status === 'warn') row.appendChild(el('span', { class: 'dot ' + (m.status === 'error' ? 'error' : 'warn'), title: m.message }));
    else if (kind === 'mate' && !m.suppressed && def?.value && m.value !== null && m.value !== undefined) {
      row.appendChild(el('span', { class: 'ms asm-val', text: this.fmtValue(m), title: `${def.value}: click to type an exact value`, onclick: (e) => { e.stopPropagation(); this.setValue(m); } }));
    } else if (kind === 'relation' && !m.suppressed) row.appendChild(el('span', { class: 'ms', text: this.relText(m).replace(/^, /, '') }));
    else if (kind === 'pattern' && !m.suppressed) row.appendChild(el('span', { class: 'ms', text: `×${m.count}${m.type === 'linear_pattern' && m.dir2 ? `×${m.count2 || 1}` : ''}` }));
    row.appendChild(el('button', { class: 'act', html: baseIcon('dots'), title: 'More', onclick: (e) => { e.stopPropagation(); menu(e.currentTarget, this.mateMenu(m)); } }));
    row.onclick = (e) => { if (this.side?.pickMate?.(m)) return; this.toggleSel('mate', m.id, e); };
    row.ondblclick = () => this.editMate(m, row);
    row.oncontextmenu = (e) => { e.preventDefault(); menu({ x: e.clientX, y: e.clientY }, this.mateMenu(m)); };
    row.onmouseenter = () => { this.hoverMate = m.id; this.vp.requestRender(); };
    row.onmouseleave = () => { if (this.hoverMate === m.id) this.hoverMate = null; this.vp.requestRender(); };
    return row;
  }

  relText(m) { const r = RELATIONS[m.type]; if (!r) return ''; const v = m[r.field]; return v === undefined ? '' : `, ${r.field} ${v}${m.reverse ? ' (reversed)' : ''}`; }

  editMate(m, row) {
    const kind = m.kind || (m.type === 'group' ? 'group' : 'mate');
    if (kind === 'group') return this.renameRow(row || this.host?.querySelector(`.row[data-mid="${m.id}"]`), m.name, (name) => this.app.op('asm_update_mate', { id: m.id, name }));
    if (kind === 'relation') return this.openRelation(m.type, m.id);
    if (kind === 'pattern') return this.openPattern(m.type, m.id);
    return this.openMate(m.type, m.id);
  }

  renameRow(row, current, commit) {
    const name = row?.querySelector('.name'); if (!name) return;
    const inp = el('input', { class: 'rename', value: current });
    name.replaceWith(inp); inp.focus(); inp.select();
    let finished = false;
    const done = (ok) => { if (finished) return; finished = true; if (ok && inp.value.trim() && inp.value.trim() !== current) commit(inp.value.trim()); else this.app.tree.render(); };
    inp.onkeydown = (e) => { e.stopPropagation(); if (e.key === 'Enter') done(true); if (e.key === 'Escape') done(false); };
    inp.onclick = (e) => e.stopPropagation(); inp.ondblclick = (e) => e.stopPropagation();
    inp.onblur = () => done(true);
  }

  markRows() {
    if (!this.host) return;
    const on = new Set(this.sel.filter((s) => s.kind !== 'geo').map((s) => s.id));
    const soft = new Set(this.sel.filter((s) => s.kind === 'geo').map((s) => this.topOf(s.hit.body)));
    for (const row of this.host.querySelectorAll('.row')) {
      const id = row.dataset.iid || row.dataset.mid || row.dataset.cid;
      row.classList.toggle('asm-sel', on.has(id));
      row.classList.toggle('asm-sel-soft', !on.has(id) && !!row.dataset.iid && soft.has(id));
    }
  }

  // ------------------------------------------------------------------ selection, measuring, hover readout
  toggleSel(kind, id, e) {
    const i = this.sel.findIndex((s) => s.id === id && s.kind === kind);
    if (i >= 0) this.sel.splice(i, 1); else this.sel.push({ kind, id });
    this.applySelection();
  }

  toggleGeo(hit) {
    const id = `${hit.kind}:${hit.body}:${hit.index}`;
    const i = this.sel.findIndex((s) => s.id === id);
    if (i >= 0) this.sel.splice(i, 1); else this.sel.push({ kind: 'geo', id, hit: { kind: hit.kind, body: hit.body, index: hit.index }, rev: this.vp.bodies.get(hit.body)?.rev });
    this.applySelection();
  }

  clearSel() { this.sel = []; this.applySelection(); }

  applySelection() {
    const hits = [];
    const whole = (iid) => { for (const id of this.bodiesOf(iid)) hits.push({ kind: 'body', id }); };
    for (const s of this.sel) {
      if (s.kind === 'geo') hits.push(s.hit);
      else if (s.kind === 'inst') whole(s.id);
      else if (s.kind === 'mate') { const m = this.mate(s.id); if (m?.type === 'group') for (const id of m.instances || []) whole(id); if (m?.kind === 'pattern') for (const id of m.copies || []) whole(id); }
    }
    this.vp.setSelected(hits.filter((h) => this.vp.bodies.has(h.body ?? h.id)));
    this.markRows();
    this.measure();
    this.side?.onSelection?.();
    this.vp.requestRender();
  }

  /** The bottom bar's measure readout for what is selected, in assembly coordinates (same form as the Part Studio's). */
  async measure() {
    const out = document.getElementById('status-measure'); if (!out) return;
    const items = [];
    for (const s of this.sel) {
      if (s.kind === 'geo') items.push({ body: s.hit.body, kind: s.hit.kind, index: s.hit.index });
      else if (s.kind === 'inst') { const ids = this.bodiesOf(s.id); if (ids.length === 1) items.push({ body: ids[0], kind: 'body' }); }
    }
    const seq = (this._mseq = (this._mseq || 0) + 1);
    if (!items.length || this.dlg || this.ins) { out.innerHTML = ''; return; }
    try {
      const m = await this.query({ action: 'measure', items });
      if (seq !== this._mseq) return;
      const U = this.lenUnit(), uf = UNIT_MM[U] || 1;
      const parts = []; const put = (k, v, u = 'mm') => {          // lengths, areas and volumes are shown in the document's unit
        const pw = { mm: 1, 'mm²': 2, 'mm³': 3 }[u] || 0;
        parts.push(`<span class="m"><span class="k">${k}</span><b>${fmt(pw ? v / uf ** pw : v)}</b> ${pw ? U + ['', '', '²', '³'][pw] : u}</span>`);
      };
      if (m.items.length === 1) {
        const i = m.items[0];
        if (i.length !== undefined) put('Length', i.length);
        if (i.diameter !== undefined) { put('Ø', i.diameter); put('R', i.radius); }
        if (i.kind === 'face') put('Area', i.area, 'mm²');
        if (i.kind === 'part') { put('Volume', i.volume, 'mm³'); put('Area', i.area, 'mm²'); }
        if (i.point) parts.push(`<span class="m"><span class="k">XYZ</span><b>${i.point.map((x) => fmt(x / uf)).join(', ')}</b></span>`);
      } else {
        if (m.distance !== undefined) put('Distance', m.distance);
        if (m.delta && m.distance > 1e-9) parts.push(`<span class="m"><span class="k">ΔXYZ</span><b>${m.delta.map((x) => fmt(Math.abs(x) / uf)).join(', ')}</b></span>`);
        if (m.center_distance !== undefined) put('Centres', m.center_distance);
        if (m.angle !== undefined) put('Angle', m.angle, '°');
        if (m.total_length) put('Total length', m.total_length);
        if (m.total_area) put('Total area', m.total_area, 'mm²');
      }
      out.innerHTML = parts.join('');
    } catch { if (seq === this._mseq) out.innerHTML = ''; }
  }

  /** What is under the cursor, in the corner of the view (the Part Studio's readout does not know instances). */
  onHover(hit) {
    if (this.dlg && this.dlg.active !== null) return;
    if (!hit || !hit.body) { this.hud(''); return; }
    const bv = this.vp.bodies.get(hit.body); const name = this.partName(hit.body);
    const app = this.app; const U = this.lenUnit(), uf = UNIT_MM[U] || 1;
    let t = '';
    if (hit.kind === 'face') { const m = bv?.header.faces[hit.index]; if (m) t = `${cap(m.type)} face · ${fmt(m.area / uf ** 2)} ${U}²${m.r ? ` · R ${app.fmtLen(m.r, false)}` : ''} · ${name}`; }
    else if (hit.kind === 'edge') { const m = bv?.header.edges[hit.index]; if (m) t = `${cap(m.type)} edge · ${app.fmtLen(m.len)}${m.r ? ` · R ${app.fmtLen(m.r, false)}` : ''} · ${name}`; }
    else if (hit.kind === 'vertex') { const v = bv?.arrays.vertices; if (v) { const p = new THREE.Vector3().fromArray(v, hit.index * 3).applyMatrix4(bv.M).toArray(); t = `Vertex (${p.map((x) => app.fmtLen(x, false)).join(', ')}) · ${name}`; } }
    this.hud(t);
  }

  // ------------------------------------------------------------------ menus
  instMenu(i) {
    const app = this.app;
    const cur = this.selectedInsts();
    const ids = cur.includes(i.id) ? cur : [i.id];
    const many = ids.length > 1;
    const hidden = this.asm.instances.filter((x) => !x.visible);
    const sub = i.kind === 'assembly';
    const cfgs = !sub && !many ? this.asm.configs?.[`${i.source?.doc || ''}|${i.source?.tab}`] : null;
    const items = [
      { head: many ? `${ids.length} instances` : i.name },
      { label: i.fixed ? 'Unfix' : 'Fix', icon: mi('asm_fix', 'fixture'), key: 'Shift+X', fn: () => app.op('asm_update_instance', { ids, fixed: !i.fixed }) },
      { label: i.visible ? 'Hide' : 'Show', icon: i.visible ? 'eyeoff' : 'eye', fn: () => app.op('asm_update_instance', { ids, visible: !i.visible, live: true }) },
      { label: 'Hide other instances', icon: 'eyeoff', fn: () => app.op('asm_update_instance', { ids: this.asm.instances.filter((x) => !ids.includes(x.id)).map((x) => x.id), visible: false, live: true }) },
      hidden.length ? { label: 'Show all', icon: 'eye', key: 'Shift+A', fn: () => this.showAll() } : null,
      many ? { label: 'Group', icon: mi('asm_group', 'boolean'), key: 'G', fn: () => app.op('asm_group', { instances: ids }) } : { label: 'Rename', icon: 'rename', fn: () => { const row = this.host?.querySelector(`.row[data-iid="${i.id}"]`); if (row) this.renameRow(row, i.name, (name) => app.op('asm_update_instance', { id: i.id, name })); } },
      i.name !== `${i.part} <${(i.name.match(/<(\d+)>$/) || [])[1]}>` && !many ? { label: 'Reset name', icon: 'rename', fn: () => app.op('asm_update_instance', { id: i.id, name: '' }) } : null,
      { label: many ? 'Duplicate' : 'Add another instance', icon: 'plus', fn: () => app.op('asm_duplicate', { ids }) },
      !many ? { label: 'Replicate…', icon: mi('asm_replicate', 'pattern'), fn: () => { this.sel = [{ kind: 'inst', id: i.id }]; this.applySelection(); this.openReplicate(); } } : null,
      { label: 'Linear pattern…', icon: mi('asm_pattern_linear', 'pattern'), fn: () => { this.sel = ids.map((id) => ({ kind: 'inst', id })); this.applySelection(); this.openPattern('linear_pattern'); } },
      { label: 'Circular pattern…', icon: mi('asm_pattern_circular', 'pattern'), fn: () => { this.sel = ids.map((id) => ({ kind: 'inst', id })); this.applySelection(); this.openPattern('circular_pattern'); } },
    ];
    if (sub && !many) {
      items.push('-');
      items.push({ label: i.flexible ? 'Make rigid' : 'Make flexible', icon: mi(i.flexible ? 'asm_subasm' : 'asm_flexible', 'assembly'), fn: () => app.op('asm_update_instance', { id: i.id, flexible: !i.flexible }) });
      if (i.source?.asm) items.push({ label: `Open ${i.part}`, icon: 'assembly', fn: () => app.tabOp('activate_tab', { id: i.source.asm }) });
    } else if (!many && !i.source?.doc && i.source?.tab) items.push({ label: `Open ${i.studio}`, icon: 'part', fn: () => app.tabOp('activate_tab', { id: i.source.tab }) });
    if (cfgs) {
      items.push('-', { head: 'Configuration' });
      const now = i.config || cfgs[0].id;
      for (const r of cfgs) items.push({ label: r.name, icon: mi('asm_config', 'table'), check: r.id === now, fn: () => { if (r.id !== now) app.op('asm_update_instance', { id: i.id, config: r.id }); } });
    }
    items.push('-', { label: many ? 'Delete instances' : 'Delete instance', icon: 'delete', danger: true, key: 'Del', fn: () => app.op('asm_delete', { ids }) });
    return items;
  }

  mateMenu(m) {
    const app = this.app; const def = MATES[m.type];
    const kind = m.kind || (m.type === 'group' ? 'group' : 'mate');
    const rename = { label: 'Rename', icon: 'rename', fn: () => { const row = this.host?.querySelector(`.row[data-mid="${m.id}"]`); if (row) this.renameRow(row, m.name, (name) => app.op('asm_update_mate', { id: m.id, name })); } };
    const suppress = { label: m.suppressed ? 'Unsuppress' : 'Suppress', icon: 'suppress', fn: () => app.op('asm_update_mate', { id: m.id, suppressed: !m.suppressed }) };
    if (kind === 'group') return [{ head: m.name }, rename, suppress, '-', { label: 'Ungroup', icon: 'delete', danger: true, fn: () => app.op('asm_delete', { ids: [m.id] }) }];
    if (kind === 'relation' || kind === 'pattern') return [
      { head: m.name },
      { label: 'Edit…', icon: 'rename', fn: () => this.editMate(m) }, rename, suppress,
      kind === 'relation' ? { label: m.reverse ? 'Same direction' : 'Reverse direction', icon: mi('asm_flip', 'mirror'), fn: () => app.op('asm_update_mate', { id: m.id, reverse: !m.reverse }) } : null,
      '-',
      { label: kind === 'pattern' ? 'Delete pattern (and its copies)' : 'Delete relation', icon: 'delete', danger: true, key: 'Del', fn: () => app.op('asm_delete', { ids: [m.id] }) },
    ];
    const free = m.free || [];
    const rel = (t) => ({ label: `${RELATIONS[t].label} relation…`, icon: mi(RELATIONS[t].icon, 'pattern'), fn: () => { this.sel = [{ kind: 'mate', id: m.id }]; this.openRelation(t); } });
    return [
      { head: m.name },
      { label: 'Edit…', icon: 'rename', fn: () => this.openMate(m.type, m.id) }, rename, suppress,
      def?.value && !m.suppressed ? { label: `Set ${def.value.toLowerCase()}…`, icon: 'dimension', fn: () => this.setValue(m) } : null,
      free.length > 1 && !m.suppressed ? { label: `Set ${COMP[free[1]].label.toLowerCase()}…`, icon: 'dimension', fn: () => this.setValue(m, free[1]) } : null,
      def?.value && !m.suppressed ? { label: 'Animate…', icon: mi('asm_animate', 'play'), fn: () => this.openAnimate(m) } : null,
      { label: m.type === 'tangent' ? 'Flip: touch from the other side' : 'Flip primary axis', icon: mi('asm_flip', 'mirror'), fn: () => app.op('asm_update_mate', { id: m.id, flip: !m.flip }) },
      free.includes('rz') && m.type !== 'screw' && !m.suppressed ? rel('gear') : null,
      m.type === 'cylindrical' && !m.suppressed ? rel('screw') : null,
      '-',
      { label: 'Delete mate', icon: 'delete', danger: true, key: 'Del', fn: () => app.op('asm_delete', { ids: [m.id] }) },
    ];
  }

  showAll() { return this.app.op('asm_update_instance', { ids: this.asm.instances.filter((x) => !x.visible).map((x) => x.id), visible: true, live: true }); }

  toggleConnectors() {
    this.showConns = !this.showConns; localStorage.setItem('anvil-asm-connectors', this.showConns ? '1' : '0');
    this.app.tree?.render(); this.vp.requestRender();
    if ((this.asm.connectors || []).length === 0) toast(this.showConns ? 'Mate connectors are shown (there are none yet)' : 'Mate connectors are hidden');
  }

  // ------------------------------------------------------------------ app hooks: pointer
  canvasXY(e) { const r = this.vp.canvas.getBoundingClientRect(); return { x: e.clientX - r.left, y: e.clientY - r.top }; }

  /** The explicit connector drawn under a point of the view (within a few pixels of its origin), or null. */
  connAt(p) {
    if (!this.showConns) return null;
    let best = null, bd = 11;
    for (const c of this.asm.connectors || []) {
      if (c.hidden || !c.frame) continue;
      const s = this.vp.worldToScreen(this.connFrame(c).o); const d = Math.hypot(s[0] - p.x, s[1] - p.y);
      if (d < bd) { bd = d; best = c; }
    }
    return best;
  }

  onPick(hit, e) {
    closeMenus();
    const p = this.canvasXY(e);
    if (this.dlg && this.dlg.active !== null) {
      this.hoverAt(p, e);
      if (MATES[this.dlg.type].pick) { if (this.hover?.face) this.pickFace(this.hover.face); } else if (this.hover?.best) this.pickConnector(this.hover.best);
      return true;
    }
    if (this.side?.onPick?.(hit, e, p)) return true;
    if (this.ins) { if (this.ins.picked.size) this.insertPicked(this.clickPoint(hit, e)); return true; }
    const c = this.connAt(p);
    if (c) { this.toggleSel('conn', c.id, e); return true; }
    if (!hit?.body || !this.topInst(hit.body)) { if (!e.shiftKey && !e.ctrlKey) this.clearSel(); return true; }
    this.toggleGeo(hit);
    return true;
  }

  onContext(hit, e) {
    const items = [];
    const c = this.connAt(this.canvasXY(e));
    const i = hit?.body ? this.topInst(hit.body) : null;
    if (c) items.push(...this.connMenu(c), '-');
    else if (i) {
      items.push(...this.instMenu(i), '-');
      const mates = this.asm.mates.filter((m) => m.kind === 'mate' && (m.a?.inst === i.id || m.b?.inst === i.id));
      if (mates.length) { items.push({ head: 'Mates' }); for (const m of mates.slice(0, 8)) items.push({ label: m.name, icon: mi(MATES[m.type]?.icon, 'coincident'), fn: () => this.openMate(m.type, m.id) }); items.push('-'); }
      if (hit.kind === 'face' && this.vp.bodies.get(hit.body)?.header.faces[hit.index]?.type === 'plane') {
        items.push({ label: 'Section view through this face', icon: mi('asm_section', 'section'), fn: () => this.openSection(this.facePlane(hit)) });
        items.push({ label: 'View normal to', icon: 'fit', fn: () => this.vp.setView({ dir: this.facePlane(hit).normal }) }, '-');
      }
    } else {
      items.push({ label: 'Insert parts…', icon: mi('asm_insert', 'plus'), key: 'I', fn: () => this.openInsert() });
      if (this.asm.instances.some((x) => !x.visible)) items.push({ label: 'Show all', icon: 'eye', fn: () => this.showAll() });
      items.push('-');
    }
    items.push({ label: 'Zoom to fit', icon: 'fit', key: 'F', fn: () => this.vp.fit() });
    items.push({ label: 'Isometric view', icon: 'box', key: 'Shift+7', fn: () => this.vp.setView('iso') });
    menu({ x: e.clientX, y: e.clientY }, items);
    return true;
  }

  onDblClick(hit, e) {
    const c = this.connAt(this.canvasXY(e));
    if (c && !this.dlg && !this.ins && !this.side) { this.openConnector(c.id); return true; }
    const i = hit?.body ? this.topInst(hit.body) : null;
    if (!i || this.dlg || this.ins) return false;
    const row = this.host?.querySelector(`.row[data-iid="${i.id}"]`);
    if (row) { row.scrollIntoView({ block: 'nearest' }); this.sel = [{ kind: 'inst', id: i.id }]; this.applySelection(); }
    return true;
  }

  key(e) {
    if (e.key === 'Escape') {
      if (this.dlg) { this.cancelMate(); return true; }
      if (this.ins) { this.closeInsert(); return true; }
      if (this.anim) { this.closeAnimate(); return true; }
      if (this.side) { this.side.cancel ? this.side.cancel() : this.closeSide(); return true; }
      if (this.sel.length) { this.clearSel(); return true; }
      return false;
    }
    if (e.key === 'Enter') {
      if (this.dlg) { this.acceptMate(); return true; }
      if (this.ins) { this.acceptInsert(); return true; }
      if (this.side?.accept) { this.side.accept(); return true; }
      return false;
    }
    const cmd = commandFor(e, this.app);
    if (cmd) { e.preventDefault(); this.run(cmd); return true; }
    // Everything else goes back to the app: its shortcut table only offers Part Studio commands outside an assembly, so
    // view keys, undo / redo, search, planes and the Shortcuts dialog keep working here.
    return false;
  }

  run(cmd) {
    if (cmd === 'asm.insert') return this.openInsert();
    if (cmd.startsWith('asm.mate.')) return this.openMate(cmd.slice(9));
    if (cmd.startsWith('asm.relation.')) return this.openRelation(cmd.slice(13));
    if (cmd === 'asm.pattern.linear') return this.openPattern('linear_pattern');
    if (cmd === 'asm.pattern.circular') return this.openPattern('circular_pattern');
    if (cmd === 'asm.replicate') return this.openReplicate();
    if (cmd === 'asm.connector') return this.openConnector();
    if (cmd === 'asm.connectors.toggle') return this.toggleConnectors();
    if (cmd === 'asm.positions') return this.openPositions();
    if (cmd === 'asm.explode') return this.openExplode();
    if (cmd === 'asm.bom') return this.openBom();
    if (cmd === 'asm.section') return this.openSection();
    if (cmd === 'asm.interference') return this.interference();
    if (cmd === 'asm.mass') return this.massProps();
    if (cmd === 'asm.group') return this.groupSelected();
    if (cmd === 'asm.fix') return this.fixSelected();
    if (cmd === 'asm.showall') return this.showAll();
    if (cmd === 'asm.hide') { const ids = this.selectedInsts(); if (ids.length) this.app.op('asm_update_instance', { ids, visible: false, live: true }); return null; }
    if (cmd === 'asm.delete') {
      if (this.sel.length && !this.dlg && !this.side) { const ids = [...new Set(this.sel.map((s) => (s.kind === 'geo' ? this.topOf(s.hit.body) : s.id)))]; this.sel = []; this.app.op('asm_delete', { ids }); }
      return null;
    }
    return null;
  }

  groupSelected() {
    const ids = this.selectedInsts();
    if (ids.length < 2) { toast('Select two or more instances, then Group'); return; }
    this.app.op('asm_group', { instances: ids });
  }

  fixSelected() {
    const ids = this.selectedInsts();
    if (!ids.length) { toast('Select an instance, then Fix'); return; }
    const allFixed = ids.every((id) => this.inst(id)?.fixed);
    this.app.op('asm_update_instance', { ids, fixed: !allFixed });
  }

  // ------------------------------------------------------------------ dragging parts (the solver pulls the grabbed point)
  dragStart(hit, e, p) {
    if (this.ins || this.anim || this.side?.noDrag || (this.dlg && this.dlg.active !== null)) return false;
    const i = hit?.body ? this.topInst(hit.body) : null; const bv = i && this.vp.bodies.get(hit.body);
    if (!bv) return false;
    let point = hit.point;
    if (!point) {
      const v = hit.kind === 'vertex' ? new THREE.Vector3().fromArray(bv.arrays.vertices, hit.index * 3) : new THREE.Vector3(...(hit.kind === 'edge' ? bv.header.edges[hit.index].c : bv.header.faces[hit.index].c));
      point = v.applyMatrix4(bv.M).toArray();
    }
    if (this.explode) { this.explode = null; this.restorePoses(); }            // a drag works on the real positions
    const d = this.drag = { id: i.id, body: hit.body, busy: false, pending: null, moved: false, grab: point, seq: 0, clashAt: 0 };
    d.ready = this.query({ action: 'drag_start', inst: hit.body, point }).then((r) => {
      d.movable = r.movable;
      if (!r.movable && this.drag === d) toast(`${i.name} is ${r.reason}`);
    }).catch((err) => { d.movable = false; toast(err.message, 'err'); });
    this.vp.canvas.style.cursor = 'grabbing';
    return true;
  }

  dragMove(e, p) {
    const d = this.drag; if (!d) return;
    const r = this.vp.ray(p.x, p.y);
    d.pending = { origin: r.origin.toArray(), dir: r.dir.toArray() };
    this.pumpDrag(d);
  }

  /** One request in flight at a time; the newest cursor position always wins. */
  async pumpDrag(d) {
    if (d.busy) return;
    d.busy = true;
    try {
      await d.ready;
      while (d.pending && d.movable && this.drag === d) {
        const ray = d.pending; d.pending = null;
        const wantClash = this.liveClash && performance.now() - d.clashAt > 120;
        const r = await this.query({ action: 'drag', ...ray, seq: ++d.seq, interference: wantClash || undefined });
        if (this.drag !== d) break;
        for (const [id, m] of Object.entries(r.T || {})) this.vp.setBodyMatrix(id, m);
        d.moved = true; d.ms = r.ms; d.values = r.values;
        if (wantClash) { d.clashAt = performance.now(); this.clash = new Set((r.interference || []).flatMap((x) => [x.a_part, x.b_part])); d.clashText = (r.interference || []).length ? `Interference: ${r.interference.slice(0, 3).map((x) => `${x.a_name} and ${x.b_name}`).join('; ')}` : ''; this.hud(d.clashText); }
        if (this.liveClash) this.paintClash();
        this.liveValues(r.values);
      }
    } catch (err) { toast(err.message, 'err'); } finally { d.busy = false; d.idle?.(); }
  }

  /** Tint the parts that interfere right now (the viewport resets the tint whenever it restyles a body). */
  paintClash() {
    for (const [id, bv] of this.vp.bodies) {
      const m = bv.mesh.material; if (!m.emissive) continue;
      if (this.clash.has(id)) { m.emissive.set('#c81e1e'); m.emissiveIntensity = 0.55; } else if (this.vp.displayMode !== 'hidden') m.emissive.set('#000000');
    }
    this.vp.requestRender();
  }

  async dragEnd(e, p) {
    const d = this.drag; if (!d) return;
    this.vp.canvas.style.cursor = this.vp.tool?.cursor || 'default';
    if (p) { const r = this.vp.ray(p.x, p.y); d.pending = { origin: r.origin.toArray(), dir: r.dir.toArray() }; }
    this.pumpDrag(d);
    if (d.busy) await new Promise((res) => { d.idle = res; });
    this.drag = null;
    const clashed = this.clash.size > 0;
    if (clashed) { toast(d.clashText || 'Parts interfere here', 'err'); }
    this.clash = new Set(); if (this.liveClash) { this.paintClash(); this.hud(''); }
    if (d.moved) await this.app.op('asm_drag_commit');
    else this.query({ action: 'drag_cancel' }).catch(() => {});
  }

  cancelDrag() { if (this.drag) { this.drag = null; this.clash = new Set(); this.query({ action: 'drag_cancel' }).catch(() => {}); } }

  /** Show mate values in the list while parts move (drag, animate) without a state round trip. */
  liveValues(values) {
    if (!values || !this.host) return;
    for (const [id, v] of Object.entries(values)) {
      if (id === '_all') continue;
      const m = this.mate(id); const cell = this.host.querySelector(`.row[data-mid="${id}"] .asm-val`);
      if (m && cell) cell.textContent = this.fmtValue({ ...m, value: v });
    }
    const d = this.dlg; if (!d?.id || !d.valueInputs) return;
    const m = this.mate(d.id); if (!m) return;
    const all = values._all?.[d.id] || {}; const free = m.free || [];
    for (const [comp, inp] of Object.entries(d.valueInputs)) {
      const v = all[comp] !== undefined ? all[comp] : (comp === free[0] ? values[d.id] : undefined);
      if (v !== undefined && document.activeElement !== inp) inp.value = this.compText(comp, v);
    }
  }

  // ------------------------------------------------------------------ mate connectors: candidates on the face under the cursor
  /** Implicit mate connectors of one face: its centre, the centres of circular edges (holes), edge midpoints, vertices.
   *  All in the part's own coordinates; the server recomputes the frame from the same picks (connectors.py). */
  candidates(bodyId, faceIndex) {
    const bv = this.vp.bodies.get(bodyId); const f = bv?.header.faces[faceIndex]; if (!f) return [];
    const H = bv.header; const out = [];
    const bb = H.bbox; const scale = Math.max(1e-6, len(sub(bb[1], bb[0])));
    const tol = 1e-5 * scale + 1e-6;
    const push = (c) => { if (!out.some((o) => len(sub(o.o, c.o)) < tol * 10)) out.push({ inst: bodyId, face: faceIndex, ...c }); };
    const edges = H.edges.map((e, i) => [e, i]).filter(([e]) => (e.faces || []).includes(f.name));
    if (f.type === 'plane') {
      const z = unit(f.n); const on = (p) => Math.abs(dot(z, sub(p, f.c))) < tol * 10;
      push({ at: 'centroid', o: f.c, z, label: 'face centre' });
      const mine = edges.filter(([e]) => on(e.a) && on(e.b) && on(e.type === 'circle' ? e.center : e.c));
      for (const [e, i] of mine) if (e.type === 'circle') push({ at: 'edge', edge: i, o: e.center, z, label: 'circle centre' });
      const V = bv.arrays.vertices; const seen = new Set();
      for (const [e] of mine) for (const p of [e.a, e.b]) {
        if (e.type === 'circle' && len(sub(e.a, e.b)) < tol) continue;                 // a full circle has no corner
        let best = -1, bd = tol * 100;
        for (let k = 0; k < V.length / 3; k++) { const dd = Math.hypot(V[k * 3] - p[0], V[k * 3 + 1] - p[1], V[k * 3 + 2] - p[2]); if (dd < bd) { bd = dd; best = k; } }
        if (best >= 0 && !seen.has(best)) { seen.add(best); push({ at: 'vertex', vertex: best, o: [V[best * 3], V[best * 3 + 1], V[best * 3 + 2]], z, label: 'vertex' }); }
      }
      for (const [e, i] of mine) if (e.type === 'line') push({ at: 'edge', edge: i, o: mul(add(e.a, e.b), 0.5), z, label: 'edge midpoint' });
    } else if (f.axis) {                         // cylinder, cone, torus
      const z = unit(f.axis.dir); const a0 = f.axis.origin;
      push({ at: 'centroid', o: add(a0, mul(z, dot(sub(f.c, a0), z))), z, label: 'axis' });
      for (const [e, i] of edges) {
        if (e.type !== 'circle') continue;
        const off = sub(e.center, a0); const radial = len(sub(off, mul(z, dot(off, z))));
        if (radial < tol * 10) push({ at: 'edge', edge: i, o: e.center, z, label: 'end of axis' });
      }
    } else if (f.center) {
      push({ at: 'centroid', o: f.center, z: f.n ? unit(f.n) : [0, 0, 1], label: 'sphere centre' });
    } else {
      push({ at: 'centroid', o: f.c, z: f.n ? unit(f.n) : [0, 0, 1], label: 'face centre' });
    }
    for (const c of out) c.x = canonicalX(c.z);
    return out;
  }

  /** Every implicit connector of a part (all its faces), for picking with Shift held.  Cached per geometry. */
  partCandidates(bodyId) {
    const bv = this.vp.bodies.get(bodyId); if (!bv) return [];
    const key = `${bodyId}|${bv.rev}`;
    let hit = this._cands.get(key);
    if (!hit) {
      if (this._cands.size > 60) this._cands.clear();
      const n = bv.header.faces.length; hit = [];
      // a very large part offers the centres of its faces and holes only (corners and edge midpoints would be thousands)
      for (let f = 0; f < n; f++) for (const c of this.candidates(bodyId, f)) if (n < 400 || c.at === 'centroid' || c.label === 'circle centre') hit.push(c);
      this._cands.set(key, hit);
    }
    return hit.map((c) => ({ ...c }));
  }

  /** World frame {o, x, y, z} of a connector given in the part's coordinates. */
  worldFrame(c) {
    if (c.fixed || !c.o) return c.w || null;
    const bv = this.vp.bodies.get(c.inst); if (!bv) return c.w || null;
    const o = new THREE.Vector3(...c.o).applyMatrix4(bv.M).toArray();
    const z = new THREE.Vector3(...c.z).transformDirection(bv.M).toArray();
    const x = new THREE.Vector3(...c.x).transformDirection(bv.M).toArray();
    return { o, x, y: cross(z, x), z };
  }

  frameOf(m16) { return { o: [m16[3], m16[7], m16[11]], x: [m16[0], m16[4], m16[8]], y: [m16[1], m16[5], m16[9]], z: [m16[2], m16[6], m16[10]] }; }

  /** A frame that came with the state, carried along with its part while that part is being moved locally (drag, animate, explode). */
  carried(f, bodyId) {
    const b = bodyId && this.app.body(bodyId); const bv = bodyId && this.vp.bodies.get(bodyId);
    if (!b || !bv) return f;
    const delta = bv.M.clone().multiply(new THREE.Matrix4().set(...b.matrix).invert());
    const pt = (p) => new THREE.Vector3(...p).applyMatrix4(delta).toArray(); const dir = (p) => new THREE.Vector3(...p).transformDirection(delta).toArray();
    return { o: pt(f.o), x: dir(f.x), y: dir(f.y), z: dir(f.z) };
  }

  /** World frame of an explicit connector as drawn now. */
  connFrame(c) { return this.carried(this.frameOf(c.frame), c.inst ? (c.leaf ? `${c.inst}.${c.leaf}` : (this.bodiesOf(c.inst)[0] || c.inst)) : null); }

  originCand(k) {
    const o = ORIGIN[k]; const L = 46 / this.vp.zoom;
    const w = { o: [0, 0, 0], z: o.z, x: o.x, y: cross(o.z, o.x) };
    return { inst: null, plane: k, label: o.label, w, handle: k === 'origin' ? [0, 0, 0] : mul(o.at, L), fixed: true };
  }

  connCand(c) { return { inst: c.inst || null, ref: c.id, label: c.name, w: this.connFrame(c), fixed: true, owner: c.inst || null }; }

  /** Connectors that are always on offer while picking: the origin with its planes, and the explicit connectors. */
  fixedCandidates(withConns = true) {
    const out = Object.keys(ORIGIN).map((k) => this.originCand(k));
    if (withConns && this.showConns) for (const c of this.asm.connectors || []) if (!c.hidden && c.frame) out.push(this.connCand(c));
    return out;
  }

  /** What the cursor is over while a dialog asks for a connector (or a face). */
  hoverAt(p, e) {
    this.mouse = p;
    const d = this.dlg; const side = this.side?.kind === 'connector' && this.side.picking ? this.side : null;
    if ((!d || d.active === null) && !side && !this.side?.pickDir) { this.hover = null; return; }
    const hit = this.vp.pick(p.x, p.y, ['face']);
    const mode = d && d.active !== null ? (MATES[d.type].pick || 'conn') : 'conn';
    if (mode !== 'conn') {                                                    // tangent and width mates are picked on faces
      const other = d.sel[1 - d.active]; const mine = d.sel[d.active];
      const f = hit?.body && this.topInst(hit.body) ? this.vp.bodies.get(hit.body)?.header.faces[hit.index] : null;
      let why = '';
      if (f) {
        if (other && other.inst === hit.body) why = 'Pick the other face on another instance';
        else if (mode === 'faces2' && f.type !== 'plane') why = 'A width mate needs flat faces';
        else if (mode === 'faces2' && mine && mine.face2 === undefined && mine.inst !== hit.body) why = `Pick the second face on ${this.partName(mine.inst)} too`;
        else if (mode === 'face' && !['plane', 'cylinder', 'sphere'].includes(f.type)) why = 'A tangent mate needs a flat, cylindrical or spherical face';
      }
      this.hover = { cands: [], best: null, face: f && !why ? hit : null };
      this.vp.setExternalHover(f && !why ? { kind: 'face', body: hit.body, index: hit.index } : null);
      this.hud(why || (f ? `${cap(f.type)} face of ${this.partName(hit.body)}` : ''));
      this.vp.requestRender();
      return;
    }
    const shift = !!e?.shiftKey;
    let cands = [], best = null, blocked = false, bd = 1e9;
    const otherSel = d && d.active !== null ? d.sel[1 - d.active] : null;
    const hitBody = hit?.body && this.topInst(hit.body) ? hit.body : null;
    // Shift: every connector point of the part, whichever face the cursor is on (and it stays while Shift is held)
    const lockBody = shift ? (hitBody || this.hover?.lockBody || null) : null;
    if (lockBody) cands = this.partCandidates(lockBody);
    else if (hitBody) cands = this.candidates(hitBody, hit.index);
    const body = lockBody || hitBody;
    if (body && otherSel && otherSel.inst === body) { blocked = true; }
    for (const c of cands) {
      const w = this.worldFrame(c); if (!w) continue;
      c.w = w; const s = this.vp.worldToScreen(w.o); c.s = s;
      const dd = Math.hypot(s[0] - p.x, s[1] - p.y);
      if (dd < bd) { bd = dd; best = c; }
    }
    if (blocked) best = null;
    // the origin, its planes and the explicit connectors win when the cursor is right on them
    let fixedBest = null, fd = 13;
    for (const c of this.fixedCandidates(!side)) {
      const s = this.vp.worldToScreen(c.handle || c.w.o); c.s = s;
      const dd = Math.hypot(s[0] - p.x, s[1] - p.y);
      if (dd < fd) { fd = dd; fixedBest = c; }
    }
    if (fixedBest) {
      const sameSide = otherSel && ((otherSel.ref && otherSel.ref === fixedBest.ref) || (!fixedBest.inst && otherSel.inst === null) || (fixedBest.inst && this.topOf(otherSel.inst) === fixedBest.inst && !fixedBest.ref));
      if (!sameSide) { best = fixedBest; blocked = false; }
    }
    this.hover = { cands, best, blocked, face: hit, lockBody, whole: !!lockBody };
    this.vp.setExternalHover(hitBody && !blocked && !fixedBest ? (lockBody ? { kind: 'body', id: lockBody } : { kind: 'face', body: hit.body, index: hit.index }) : null);
    this.hud(blocked ? 'Pick the second connector on another instance'
      : best ? `Mate connector: ${best.fixed ? best.label : `${best.label} of ${this.partName(best.inst)}`}${lockBody ? '  ·  every point of the part (Shift)' : (hitBody && !best.fixed ? '  ·  hold Shift for every point of the part' : '')}` : '');
    this.vp.requestRender();
  }

  // ------------------------------------------------------------------ mate dialog
  freeOf(type) {
    const rows = MATES[type]?.rows; if (!rows || MATES[type].pick === 'face') return [];
    let out = ['x', 'y', 'z', 'rz'].filter((c) => !rows[{ x: 0, y: 1, z: 2, rz: 5 }[c]]);
    if (type === 'ball' || type === 'parallel') out = out.filter((c) => c !== 'rz');
    const main = { revolute: 'rz', slider: 'z', cylindrical: 'z', pin_slot: 'x' }[type];
    return main ? [main, ...out.filter((c) => c !== main)] : out;
  }

  async openMate(type, id = null) {
    if (!MATES[type]) return;
    if (this.dlg) { if (this.dlg.id === id && id) return; await this.acceptMate(); }
    this.closeInsert(); this.closeAnimate(); this.closeSide();
    const m = id ? this.mate(id) : null;
    if (id && !m) return;
    if (!id && !this.asm.instances.filter((i) => !i.missing).length) { toast('Insert a part first'); return; }
    const d = this.dlg = { type: m?.type || type, id, isNew: !id, made: false, active: id ? null : 0, sel: [null, null], name: m?.name || '', busy: Promise.resolve() };
    if (m) d.sel = [m.a, m.b].map((c) => ({ inst: this.bodyOfConn(c), at: c.at, ref: c.ref, stored: true }));
    this.sel = id ? [{ kind: 'mate', id }] : [];
    this.buildMateDialog();
    this.setPickTool();
    this.applySelection(); this.markTools();
  }

  buildMateDialog() {
    const d = this.dlg; const host = document.getElementById('dialog-host'); host.innerHTML = '';
    const m = d.id ? this.mate(d.id) : null; const def = MATES[d.type];
    const dlg = el('div', { class: 'dlg asm-dlg' });
    const title = el('input', { class: 'title', value: m?.name || d.name || `${def.label} mate`, spellcheck: false });
    title.onkeydown = (e) => { e.stopPropagation(); if (e.key === 'Enter') title.blur(); };
    title.onchange = () => { d.name = title.value.trim(); if (d.id && d.name) this.mateOp({ name: d.name }); };
    d.titleInput = title;
    dlg.appendChild(el('div', { class: 'dlg-h' }, [el('span', { class: 'ico', html: ic(def.icon) }), title,
      el('button', { class: 'ok', title: 'Accept (Enter)', html: baseIcon('check'), onclick: () => this.acceptMate() }),
      el('button', { class: 'cancel', title: 'Cancel (Esc)', html: baseIcon('x'), onclick: () => this.cancelMate() })]));
    const body = el('div', { class: 'dlg-b' }); dlg.appendChild(body);
    // type (a tangent or width mate is picked on faces and stays what it is)
    if (!def.pick) {
      const typeSel = el('select', {}, JOINTS.map((k) => el('option', { value: k, text: MATES[k].label })));
      typeSel.value = d.type;
      typeSel.onchange = () => { d.type = typeSel.value; if (d.id) this.mateOp({ type: d.type }).then(() => this.buildMateDialog()); else this.buildMateDialog(); this.markTools(); };
      typeSel.onkeydown = (e) => e.stopPropagation();
      body.appendChild(el('div', { class: 'fld' }, [el('label', { text: 'Mate type' }), typeSel]));
    }
    // connectors
    const boxes = el('div', { class: 'fld' }, [el('label', { text: def.pick === 'face' ? 'Faces' : def.pick === 'faces2' ? 'Tab faces, then width faces' : 'Mate connectors' })]);
    d.boxes = [0, 1].map((k) => {
      const b = el('div', { class: 'selbox' });
      b.onclick = () => { d.active = d.active === k ? null : k; if (d.active === k && def.pick === 'faces2' && d.sel[k]?.face2 !== undefined) d.sel[k] = null; this.setPickTool(); this.paintMateBoxes(); };
      boxes.appendChild(b); return b;
    });
    body.appendChild(boxes);
    // orientation
    const flip = el('button', { class: 'btn sm asm-ibtn', title: def.pick === 'face' ? 'Flip: touch the face from its other side (round faces: inside / outside)' : 'Flip primary axis: turn the first part over (Z axes opposed / aligned)', html: `${ic('asm_flip', 'mirror')}<span>Flip</span>`, onclick: () => this.mateOp({ flip: !this.mate(d.id)?.flip }) });
    const reo = el('button', { class: 'btn sm asm-ibtn', title: 'Reorient secondary axis: turn the first part a quarter turn about Z', html: `${ic('asm_reorient', 'history')}<span>Reorient</span>`, onclick: () => this.mateOp({ reorient: ((this.mate(d.id)?.reorient || 0) + 1) % 4 }) });
    d.needMate = def.pick === 'face' ? [flip] : [flip, reo];
    body.appendChild(el('div', { class: 'asm-btns' }, d.needMate.slice()));
    // exact values of the free motion
    const free = m?.free || this.freeOf(d.type);
    d.valueInputs = {};
    if (free.length && d.type !== 'width' && d.type !== 'planar') {
      const grid = el('div', { class: free.length > 1 ? 'asm-grid' : '' });
      for (const comp of free) {
        const inp = el('input', { type: 'text', class: 'expr', spellcheck: false, value: m ? this.compText(comp, m.values?.[comp]) : '', placeholder: COMP[comp].unit === 'deg' ? 'deg' : this.lenUnit() });
        inp.onkeydown = (e) => { e.stopPropagation(); if (e.key === 'Enter') { inp.blur(); } if (e.key === 'Escape') { inp.value = this.compText(comp, this.mate(d.id)?.values?.[comp]); inp.blur(); } };
        inp.onchange = () => { if (d.id && inp.value.trim() !== '') this.mateOp(null, { op: 'asm_set_value', args: { id: d.id, value: inp.value.trim(), component: comp } }); };
        d.valueInputs[comp] = inp; d.needMate.push(inp);
        grid.appendChild(el('div', { class: 'fld', title: 'Move the parts to an exact position of this mate (it stays free to move)' }, [el('label', { text: `${COMP[comp].label} now` }), inp]));
      }
      body.appendChild(grid);
    }
    // offset
    const offs = def.pick ? [] : OFFSETS.filter(([, , row]) => def.rows[row]);
    d.offInputs = {};
    if (offs.length) {
      const g = el('div', { class: 'grp' + (m?.offset || d.openOffset ? '' : ' closed') });
      const h = el('div', { class: 'grp-h', html: `${baseIcon('chevron')}<span>Offset</span>` });
      h.onclick = () => { g.classList.toggle('closed'); d.openOffset = !g.classList.contains('closed'); };
      g.appendChild(h);
      const grid = el('div', { class: 'asm-grid' });
      for (const [key, label, , kind] of offs) {
        const inp = el('input', { type: 'text', class: 'expr', spellcheck: false, value: m?.offset?.[key] ?? '', placeholder: kind === 'deg' ? '0 deg' : `0 ${this.lenUnit()}` });
        inp.onkeydown = (e) => { e.stopPropagation(); if (e.key === 'Enter') inp.blur(); };
        inp.onchange = () => this.mateOp({ offset: this.readOffset() });
        d.offInputs[key] = inp; d.needMate.push(inp);
        grid.appendChild(el('div', { class: 'fld' }, [el('label', { text: label }), inp]));
      }
      g.appendChild(grid); body.appendChild(g);
    }
    // limits: a minimum and a maximum for every free value
    d.limInputs = null;
    if (free.length && d.type !== 'width') {
      const has = !!m?.limits;
      const g = el('div', { class: 'grp' + (has || d.openLimits ? '' : ' closed') });
      const h = el('div', { class: 'grp-h', html: `${baseIcon('chevron')}<span>Limits</span>` });
      h.onclick = () => { g.classList.toggle('closed'); d.openLimits = !g.classList.contains('closed'); };
      g.appendChild(h);
      const grid = el('div', { class: 'asm-grid' });
      d.limInputs = {};
      for (const comp of free) {
        const ph = COMP[comp].unit === 'deg' ? 'deg' : this.lenUnit();
        const cur = comp === free[0] ? m?.limits : m?.limits?.[comp];
        for (const [key, label] of [['min', 'min'], ['max', 'max']]) {
          const inp = el('input', { type: 'text', class: 'expr', spellcheck: false, value: cur?.[key] ?? '', placeholder: `none (${ph})` });
          inp.onkeydown = (e) => { e.stopPropagation(); if (e.key === 'Enter') inp.blur(); };
          inp.onchange = () => this.mateOp({ limits: this.readLimits(free) });
          d.limInputs[`${comp}.${key}`] = inp; d.needMate.push(inp);
          grid.appendChild(el('div', { class: 'fld' }, [el('label', { text: `${COMP[comp].label} ${label}` }), inp]));
        }
      }
      g.appendChild(grid); body.appendChild(g);
    }
    d.err = el('div', { class: 'dlg-err hint' }); dlg.appendChild(d.err);
    host.appendChild(dlg); d.el = dlg;
    this.paintMateBoxes(); this.syncMateDialog();
  }

  compText(comp, v) {
    if (v === null || v === undefined) return '';
    return comp === 'rz' ? `${+v.toFixed(4)} deg` : `${+(v / (UNIT_MM[this.lenUnit()] || 1)).toFixed(5)} ${this.lenUnit()}`;
  }

  valueText(m, v) { return m ? this.compText(MATES[m.type]?.unit === 'deg' ? 'rz' : 'z', v) : ''; }

  readOffset() { const out = {}; for (const [k, inp] of Object.entries(this.dlg.offInputs)) if (inp.value.trim()) out[k] = inp.value.trim(); return out; }

  readLimits(free) {
    const L = this.dlg.limInputs; const out = {};
    free.forEach((comp, k) => {
      const mn = L[`${comp}.min`].value.trim(), mx = L[`${comp}.max`].value.trim();
      if (k === 0) { out.min = mn; out.max = mx; } else if (mn || mx) out[comp] = { min: mn, max: mx };
    });
    return out;
  }

  connLabel(s) {
    if (s.ref) return this.conn(s.ref)?.name || 'Mate connector';
    if (s.plane) return ORIGIN[s.plane].label;
    if (!s.inst) return 'Origin';
    const where = s.label || ({ centroid: 'face centre', edge: 'edge', vertex: 'vertex', frame: 'point', mid: 'mid-plane' })[s.at] || s.at || 'face';
    return `${cap(where)} of ${this.partName(s.inst)}`;
  }

  paintMateBoxes() {
    const d = this.dlg; if (!d?.boxes) return;
    const pick = MATES[d.type].pick;
    const ph = pick === 'face' ? ['Pick a face of the part that moves', 'Pick a face of the other part']
      : pick === 'faces2' ? ['Pick the two faces of the tab (one part)', 'Pick the two faces it sits between (the other part)']
        : ['Pick a point on the part that moves', 'Pick a point on the other part (or the origin)'];
    d.boxes.forEach((b, k) => {
      b.classList.toggle('active', d.active === k);
      b.innerHTML = '';
      const s = d.sel[k];
      if (s) b.appendChild(el('span', { class: 'chip' }, [el('span', { text: pick === 'faces2' && !s.stored ? `${s.face2 === undefined ? 'First face' : 'Two faces'} of ${this.partName(s.inst)}` : this.connLabel(s) })]));
      else b.appendChild(el('span', { class: 'ph', text: ph[k] }));
    });
  }

  /** Bring the open dialog in line with the document (after every state). */
  syncMateDialog() {
    const d = this.dlg; if (!d?.el) return;
    const m = d.id ? this.mate(d.id) : null;
    for (const x of d.needMate || []) x.disabled = !m;
    if (m) {
      const free = m.free || [];
      if (document.activeElement !== d.titleInput) d.titleInput.value = m.name;
      for (const [comp, inp] of Object.entries(d.valueInputs || {})) if (document.activeElement !== inp) inp.value = this.compText(comp, m.values?.[comp]);
      for (const [k, inp] of Object.entries(d.offInputs || {})) if (document.activeElement !== inp) inp.value = m.offset?.[k] ?? '';
      for (const [k, inp] of Object.entries(d.limInputs || {})) {
        const [comp, key] = k.split('.'); const cur = comp === free[0] ? m.limits : m.limits?.[comp];
        if (document.activeElement !== inp) inp.value = cur?.[key] ?? '';
      }
    }
    const e = d.err; const pick = MATES[d.type].pick;
    if (m && (m.status === 'error' || m.status === 'warn')) { e.className = 'dlg-err' + (m.status === 'warn' ? ' warn' : ''); e.textContent = m.message; }
    else {
      e.className = 'dlg-err hint';
      e.textContent = pick ? (d.active !== null ? (pick === 'face' ? 'Click a flat, cylindrical or spherical face.' : 'Click two flat, parallel faces of one part.') : m ? `${MATES[m.type].tip} Enter to accept.` : 'Pick the faces.')
        : d.active === 0 ? 'Hover a face of the part that should move: its connector points appear (Shift: every point of the part). Click one.'
          : d.active === 1 ? 'Now click a connector point on the other part, a mate connector, or the origin.'
            : m ? `${MATES[m.type].tip} Drag a part to try it; Enter to accept.` : 'Pick two mate connectors.';
    }
  }

  setPickTool() {
    const picking = (!!this.dlg && this.dlg.active !== null) || (this.side?.kind === 'connector' && this.side.picking) || !!this.side?.pickDir;
    this.vp.setTool(picking ? this.pickTool : null);
    if (!picking) { this.hover = null; this.vp.setExternalHover(null); this.hud(''); }
    this.vp.requestRender();
  }

  /** Chain document operations of the dialog so they never overlap; the first one is the undo step, the rest are live. */
  mateOp(patch, other = null) {
    const d = this.dlg; if (!d) return Promise.resolve();
    d.busy = d.busy.then(async () => {
      if (this.dlg !== d || !d.id) return;
      const live = d.made;
      try {
        if (other) await this.app.op(other.op, { ...other.args, live });
        else await this.app.op('asm_update_mate', { id: d.id, ...patch, live });
        d.made = true;
      } catch { /* the toast has said why */ }
    });
    return d.busy;
  }

  specOf(c) {
    if (c.ref) return { ref: c.ref };
    if (c.plane) return c.plane;
    const s = { inst: c.inst, face: c.face, at: c.at };
    if (c.at === 'edge') s.edge = c.edge;
    if (c.at === 'vertex') s.vertex = c.vertex;
    if (c.face2 !== undefined) { s.face2 = c.face2; s.at = 'mid'; }
    return s;
  }

  pickConnector(c) {
    if (this.side?.onConn) { this.side.onConn(c); return; }
    const d = this.dlg; if (!d || d.active === null) return;
    const k = d.active;
    d.sel[k] = { ...c };
    this.afterPick(k);
  }

  /** A face clicked for a tangent mate (one per side) or a width mate (two per side, on one part). */
  pickFace(hit) {
    const d = this.dlg; if (!d || d.active === null) return;
    const k = d.active; const f = this.vp.bodies.get(hit.body).header.faces[hit.index];
    if (MATES[d.type].pick === 'faces2') {
      const cur = d.sel[k];
      if (cur && cur.inst === hit.body && cur.face2 === undefined && !cur.stored) {
        if (cur.face === hit.index) return;
        if (Math.abs(Math.abs(dot(unit(f.n), unit(this.vp.bodies.get(hit.body).header.faces[cur.face].n))) - 1) > 1e-6) { toast('The two faces must be parallel'); return; }
        cur.face2 = hit.index;
      } else { d.sel[k] = { inst: hit.body, face: hit.index }; this.paintMateBoxes(); this.vp.requestRender(); return; }
    } else d.sel[k] = { inst: hit.body, face: hit.index, at: 'centroid', label: `${f.type} face` };
    this.afterPick(k);
  }

  afterPick(k) {
    const d = this.dlg;
    const done = (s) => s && (MATES[d.type].pick !== 'faces2' || s.face2 !== undefined || s.stored);
    if (d.id) {                                   // replacing a connector of an existing mate
      d.active = null;
      this.mateOp({ [k === 0 ? 'a' : 'b']: this.specOf(d.sel[k]) });
    } else if (done(d.sel[0]) && done(d.sel[1])) {
      d.active = null;
      const args = { type: d.type, a: this.specOf(d.sel[0]), b: this.specOf(d.sel[1]) };
      if (d.name) args.name = d.name;
      d.busy = d.busy.then(async () => {
        try {
          const r = await this.app.op('asm_add_mate', args);
          if (this.dlg !== d) return;
          d.id = r.id; d.made = true; this.sel = [{ kind: 'mate', id: r.id }];
          this.buildMateDialog(); this.applySelection();
        } catch { if (this.dlg === d) { d.sel[1] = null; d.active = 1; this.paintMateBoxes(); this.setPickTool(); } }
      });
    } else d.active = done(d.sel[0]) ? 1 : 0;
    this.paintMateBoxes(); this.syncMateDialog(); this.setPickTool();
  }

  async acceptMate() {
    const d = this.dlg; if (!d) return;
    if (document.activeElement && d.el?.contains(document.activeElement)) document.activeElement.blur();     // commit a pending field
    await d.busy;
    this.closeMateDialog();
  }

  async cancelMate() {
    const d = this.dlg; if (!d) return;
    await d.busy;
    this.closeMateDialog();
    if (d.made) await this.app.op('undo');
  }

  closeMateDialog() {
    if (!this.dlg) return;
    this.dlg = null; this.hover = null;
    document.getElementById('dialog-host').innerHTML = '';
    this.vp.setTool(null); this.vp.setExternalHover(null);
    this.hud('');
    this.sel = this.sel.filter((s) => s.kind !== 'mate');
    this.applySelection(); this.markTools();
  }

  closeDialogs() { this.closeMateDialog(); this.closeInsert(); this.closeAnimate(); this.closeSide(); }

  async setValue(m, comp = null) {
    const free = m.free || []; comp = comp || free[0]; if (!comp) return;
    const label = COMP[comp].label;
    const v = await promptModal(`${m.name}: ${label.toLowerCase()}`, [{ id: 'v', label, value: this.compText(comp, m.values?.[comp]) }], 'Move');
    if (v && v.v.trim() !== '') this.app.op('asm_set_value', { id: m.id, value: v.v.trim(), component: comp });
  }

  // ------------------------------------------------------------------ insert dialog
  async openInsert() {
    if (this.ins) return;
    if (this.dlg) await this.acceptMate();
    this.closeAnimate(); this.closeSide();
    const d = this.ins = { doc: null, data: null, picked: new Map(), count: 0, cfg: {} };
    const host = document.getElementById('dialog-host'); host.innerHTML = '';
    const dlg = el('div', { class: 'dlg asm-dlg' });
    dlg.appendChild(el('div', { class: 'dlg-h' }, [el('span', { class: 'ico', html: ic('asm_insert') }), el('span', { class: 'asm-title', text: 'Insert parts and assemblies' }),
      el('button', { class: 'ok', title: 'Insert what is selected where it is in its Part Studio, and close (Enter)', html: baseIcon('check'), onclick: () => this.acceptInsert() }),
      el('button', { class: 'cancel', title: 'Close (Esc)', html: baseIcon('x'), onclick: () => this.closeInsert() })]));
    const body = el('div', { class: 'dlg-b' }); dlg.appendChild(body);
    const docSel = el('select', {}, [el('option', { value: '', text: 'This document' })]);
    docSel.onkeydown = (e) => e.stopPropagation();
    docSel.onchange = () => { d.doc = docSel.value || null; d.picked.clear(); d.cfg = {}; this.loadSources(); };
    body.appendChild(el('div', { class: 'fld' }, [el('label', { text: 'From' }), docSel]));
    d.list = el('div', { class: 'asm-src-list' }); body.appendChild(d.list);
    d.err = el('div', { class: 'dlg-err hint' }); dlg.appendChild(d.err);
    host.appendChild(dlg); d.el = dlg;
    this.markTools(); this.emptyHint(); this.measure();
    api.get('/api/docs').then((r) => { for (const x of r.docs) if (x.path !== r.current) docSel.appendChild(el('option', { value: x.path, text: x.name })); }).catch(() => {});
    await this.loadSources();
  }

  async loadSources() {
    const d = this.ins; if (!d) return;
    try { d.data = await api.post('/api/assembly', { action: 'sources', doc: d.doc, tab: this.asm.id }); } catch (e) { d.data = { studios: [] }; toast(e.message, 'err'); }
    if (this.ins === d) this.paintSources();
  }

  paintSources() {
    const d = this.ins; if (!d?.data) return;
    d.list.innerHTML = '';
    const studios = d.data.studios || []; const asms = d.data.assemblies || [];
    if (!studios.some((s) => s.parts.length) && !asms.length) d.list.appendChild(el('div', { class: 'empty', text: 'No parts here yet. Model a part in a Part Studio first.' }));
    for (const s of studios) {
      if (!s.parts.length) continue;
      const cfg = s.configs ? (d.cfg[s.tab] || s.active) : null;
      const keys = s.parts.map((p) => `${s.tab}|${p.body}`);
      const all = keys.every((k) => d.picked.has(k));
      const h = el('div', { class: 'asm-src-h' + (all ? ' on' : ''), title: 'Click to select every part of this Part Studio', html: `${baseIcon('part')}<span>${esc(s.name)}</span><span class="cnt">${s.parts.length} part${s.parts.length > 1 ? 's' : ''}</span>` });
      h.onclick = () => { for (let k = 0; k < keys.length; k++) { if (all) d.picked.delete(keys[k]); else d.picked.set(keys[k], this.srcOf(s, s.parts[k])); } this.paintSources(); };
      d.list.appendChild(h);
      if (s.configs) {
        // each instance keeps the configuration it is inserted with
        const sel = el('select', { class: 'asm-cfg-sel', title: 'The configuration of the Part Studio to insert the parts in' }, s.configs.map((r) => el('option', { value: r.id, text: r.name })));
        sel.value = cfg; sel.onkeydown = (e) => e.stopPropagation(); sel.onclick = (e) => e.stopPropagation();
        sel.onchange = () => { d.cfg[s.tab] = sel.value; for (const [k, v] of d.picked) if (v.tab === s.tab) d.picked.set(k, { ...v, config: sel.value }); this.paintSources(); };
        d.list.appendChild(el('div', { class: 'asm-src asm-src-cfg' }, [el('span', { class: 'ico', html: ic('asm_config', 'table') }), el('span', { class: 'name', text: 'Configuration' }), sel]));
      }
      s.parts.forEach((p, k) => {
        const row = el('div', { class: 'asm-src' + (d.picked.has(keys[k]) ? ' on' : ''), title: 'Click to select; double-click to insert right away', html: `<span class="swatch" style="background:${p.color}"></span><span class="name">${esc(p.name)}</span>${p.material ? `<span class="ms">${esc(p.material.split(' ')[0])}</span>` : ''}` });
        row.onclick = () => { if (d.picked.has(keys[k])) d.picked.delete(keys[k]); else d.picked.set(keys[k], this.srcOf(s, p)); this.paintSources(); };
        row.ondblclick = () => { d.picked.set(keys[k], this.srcOf(s, p)); this.insertPicked(null, [this.srcOf(s, p)]); };
        d.list.appendChild(row);
      });
    }
    if (asms.length) {
      d.list.appendChild(el('div', { class: 'asm-src-h', html: `${ic('asm_subasm', 'assembly')}<span>Assemblies</span><span class="cnt">as sub-assemblies</span>` }));
      for (const a of asms) {
        const key = `asm|${a.tab}`;
        const row = el('div', { class: 'asm-src' + (d.picked.has(key) ? ' on' : '') + (a.ok ? '' : ' dis'), title: a.ok ? 'Click to select; double-click to insert right away. It goes in as one rigid body; right-click the instance to make it flexible.' : `Cannot be inserted: ${a.why}`,
          html: `<span class="ico">${ic('asm_subasm', 'assembly')}</span><span class="name">${esc(a.name)}</span><span class="ms">${a.ok ? plural(a.count, 'instance') : esc(a.why)}</span>` });
        if (a.ok) {
          row.onclick = () => { if (d.picked.has(key)) d.picked.delete(key); else d.picked.set(key, { asm: a.tab }); this.paintSources(); };
          row.ondblclick = () => { d.picked.set(key, { asm: a.tab }); this.insertPicked(null, [{ asm: a.tab }]); };
        }
        d.list.appendChild(row);
      }
    }
    const n = d.picked.size;
    d.err.textContent = n ? `${n} selected: click in the view to place ${n > 1 ? 'them' : 'it'} there, or accept to keep the Part Studio position.`
      : (d.count ? `${d.count} inserted. Select more, or close.` : 'Select parts (or a whole Part Studio, or an assembly), then click in the view or accept.');
  }

  srcOf(s, p) {
    const src = { tab: s.tab, body: p.body }; if (this.ins?.doc) src.doc = this.ins.doc;
    if (s.configs) src.config = this.ins.cfg[s.tab] || s.active;
    return src;
  }

  /** Where a click lands in space: on the face under it, else on the plane through the view centre facing the camera. */
  clickPoint(hit, e) {
    if (hit?.point) return hit.point;
    const p = this.canvasXY(e); const r = this.vp.ray(p.x, p.y);
    const t = this.vp.target.clone().sub(r.origin).dot(r.dir);
    return r.origin.clone().addScaledVector(r.dir, t).toArray();
  }

  async insertPicked(at, parts = null) {
    const d = this.ins; if (!d) return;
    parts = parts || [...d.picked.values()]; if (!parts.length) return;
    const args = { parts }; if (at) args.at = at;
    const empty = !this.asm.instances.length;
    try {
      const r = await this.app.op('asm_insert', args);
      d.count += r.ids.length;
      if (empty) this.vp.fit();
      if (this.ins === d) this.paintSources();
    } catch { /* toast shown */ }
  }

  async acceptInsert() {
    const d = this.ins; if (!d) return;
    if (d.picked.size) await this.insertPicked(null);
    this.closeInsert();
  }

  closeInsert() {
    if (!this.ins) return;
    this.ins = null; document.getElementById('dialog-host').innerHTML = '';
    this.markTools(); this.emptyHint(); this.measure();
  }

  // ------------------------------------------------------------------ animate a mate
  openAnimate(m) {
    const def = MATES[m.type]; if (!def?.value) return;
    this.closeDialogs();
    const isAng = def.unit === 'deg'; const u = isAng ? 1 : (UNIT_MM[this.lenUnit()] || 1);
    const cur = (m.value || 0) / u;
    const lim = (k, fallback) => { const v = parseFloat(m.limits?.[k]); return Number.isFinite(v) ? v : fallback; };
    const a = this.anim = { id: m.id, u, from: lim('min', isAng ? 0 : cur), to: lim('max', isAng ? 360 : cur + 20 / u), period: 3, playing: false, busy: false, want: null, t0: 0 };
    const host = document.getElementById('dialog-host'); host.innerHTML = '';
    const dlg = el('div', { class: 'dlg asm-dlg' });
    dlg.appendChild(el('div', { class: 'dlg-h' }, [el('span', { class: 'ico', html: ic('asm_animate', 'play') }), el('span', { class: 'asm-title', text: `Animate ${m.name}` }),
      el('button', { class: 'cancel', title: 'Close: the parts go back to where they were (Esc)', html: baseIcon('x'), onclick: () => this.closeAnimate() })]));
    const body = el('div', { class: 'dlg-b' }); dlg.appendChild(body);
    const num = (label, key) => { const inp = el('input', { type: 'text', class: 'expr', value: String(+a[key].toFixed(4)) }); inp.onkeydown = (e) => e.stopPropagation(); inp.onchange = () => { const v = parseFloat(inp.value); if (Number.isFinite(v)) a[key] = v; }; return el('div', { class: 'fld' }, [el('label', { text: label }), inp]); };
    const unitName = isAng ? 'deg' : this.lenUnit();
    body.appendChild(el('div', { class: 'asm-grid' }, [num(`Start (${unitName})`, 'from'), num(`End (${unitName})`, 'to')]));
    const slider = el('input', { type: 'range', min: 0, max: 1000, value: 0, class: 'asm-range', onchange: (e) => e.target.blur() });
    slider.oninput = () => { a.playing = false; play.innerHTML = `${baseIcon('play')}<span>Play</span>`; this.driveTo(a.from + (a.to - a.from) * slider.value / 1000); };
    const play = el('button', { class: 'btn sm asm-ibtn', html: `${baseIcon('play')}<span>Play</span>` });
    play.onclick = () => {
      a.playing = !a.playing; play.innerHTML = a.playing ? `${baseIcon('stop')}<span>Stop</span>` : `${baseIcon('play')}<span>Play</span>`;
      if (a.playing) { a.t0 = performance.now() - (slider.value / 1000) * a.period * 500; const tick = () => { if (this.anim !== a || !a.playing) return; const ph = ((performance.now() - a.t0) / (a.period * 1000)) % 1; const k = ph < 0.5 ? ph * 2 : 2 - ph * 2; slider.value = Math.round(k * 1000); this.driveTo(a.from + (a.to - a.from) * k); requestAnimationFrame(tick); }; requestAnimationFrame(tick); }
    };
    a.readout = el('span', { class: 'asm-readout' });
    body.appendChild(slider); body.appendChild(el('div', { class: 'asm-btns' }, [play, a.readout]));
    const keep = el('button', { class: 'btn sm', text: 'Keep this position', title: 'Leave the parts where they are now', onclick: async () => { const v = a.last; this.closeAnimate(false); if (v !== undefined) await this.app.op('asm_set_value', { id: m.id, value: `${v} ${isAng ? 'deg' : this.lenUnit()}` }); } });
    body.appendChild(keep);
    host.appendChild(dlg);
    this.driveTo(a.from, true);
  }

  /** Show the animated mate at a value (deg, or document length units); requests never overlap, the newest wins. */
  async driveTo(v, reset = false) {
    const a = this.anim; if (!a) return;
    a.want = { v, reset: reset || a.want?.reset };
    if (a.busy) return;
    a.busy = true;
    try {
      while (a.want && this.anim === a) {
        const w = a.want; a.want = null;
        const r = await this.query({ action: 'drive', mate: a.id, value: w.v * a.u, reset: !!w.reset });
        if (this.anim !== a) break;
        for (const [id, m] of Object.entries(r.T || {})) this.vp.setBodyMatrix(id, m);
        a.last = +w.v.toFixed(5); a.readout.textContent = `${+w.v.toFixed(2)}${a.u === 1 && MATES[this.mate(a.id)?.type]?.unit === 'deg' ? '°' : ' ' + this.lenUnit()}${r.ok ? '' : '  (cannot reach)'}`;
        this.liveValues(r.values);
      }
    } catch (e) { toast(e.message, 'err'); a.playing = false; } finally { a.busy = false; }
  }

  closeAnimate(restore = true) {
    if (!this.anim) return;
    this.anim = null; document.getElementById('dialog-host').innerHTML = '';
    this.query({ action: 'drag_cancel' }).catch(() => {});
    if (restore) this.restorePoses();
  }

  restorePoses() { for (const b of this.app.state.bodies) this.vp.setBodyMatrix(b.id, b.matrix); if (this.app.tree) this.app.tree.render(); }

  // ------------------------------------------------------------------ side dialogs (connector, relation, pattern, positions, views)
  /** A dialog in the dialog column.  Returns its state object; opts: {accept, cancel, noOk, noDrag}. */
  openSide(kind, title, iconName, opts = {}) {
    this.closeMateDialog(); this.closeInsert(); this.closeAnimate(); this.closeSide();
    const host = document.getElementById('dialog-host'); host.innerHTML = '';
    const s = this.side = { kind, busy: Promise.resolve(), made: false, ...opts };
    const dlg = el('div', { class: 'dlg asm-dlg' });
    s.title = opts.editable ? el('input', { class: 'title', value: title, spellcheck: false }) : el('span', { class: 'asm-title', text: title });
    if (opts.editable) s.title.onkeydown = (e) => { e.stopPropagation(); if (e.key === 'Enter') s.title.blur(); };
    const head = [el('span', { class: 'ico', html: ic(iconName) }), s.title];
    if (!opts.noOk) head.push(el('button', { class: 'ok', title: 'Accept (Enter)', html: baseIcon('check'), onclick: () => (s.accept ? s.accept() : this.closeSide()) }));
    head.push(el('button', { class: 'cancel', title: opts.noOk ? 'Close (Esc)' : 'Cancel (Esc)', html: baseIcon('x'), onclick: () => (s.cancel ? s.cancel() : this.closeSide()) }));
    dlg.appendChild(el('div', { class: 'dlg-h' }, head));
    s.body = el('div', { class: 'dlg-b' }); dlg.appendChild(s.body);
    s.err = el('div', { class: 'dlg-err hint' }); dlg.appendChild(s.err);
    host.appendChild(dlg); s.el = dlg;
    this.markTools(); this.measure();
    return s;
  }

  closeSide() {
    const s = this.side; if (!s) return;
    this.side = null;
    s.onClose?.();
    document.getElementById('dialog-host').innerHTML = '';
    this.vp.setTool(null); this.vp.setExternalHover(null); this.hover = null; this.hud('');
    this.markTools(); this.vp.requestRender();
  }

  /** Chain the document operations of a side dialog: the first is the undo step, the rest are live edits of it. */
  sideOp(fn) {
    const s = this.side; if (!s) return Promise.resolve();
    s.busy = s.busy.then(async () => {
      if (this.side !== s) return;
      try { await fn(s.made); s.made = true; } catch { /* the toast has said why */ }
    });
    return s.busy;
  }

  async sideAccept() { const s = this.side; if (!s) return; if (document.activeElement && s.el.contains(document.activeElement)) document.activeElement.blur(); await s.busy; if (this.side === s) this.closeSide(); }
  async sideCancel() { const s = this.side; if (!s) return; await s.busy; if (this.side === s) this.closeSide(); if (s.made) await this.app.op('undo'); }

  field(label, value, onchange, placeholder = '', title = '') {
    const inp = el('input', { type: 'text', class: 'expr', spellcheck: false, value: value ?? '', placeholder });
    inp.onkeydown = (e) => { e.stopPropagation(); if (e.key === 'Enter') inp.blur(); };
    inp.onchange = () => onchange(inp.value.trim());
    const f = el('div', { class: 'fld', title }, [el('label', { text: label }), inp]); f.input = inp;
    return f;
  }

  choice(label, options, value, onchange, title = '') {
    const sel = el('select', {}, options.map((o) => el('option', { value: o[0], text: o[1] })));
    sel.value = value; sel.onkeydown = (e) => e.stopPropagation(); sel.onchange = () => onchange(sel.value);
    const f = el('div', { class: 'fld', title }, [el('label', { text: label }), sel]); f.input = sel;
    return f;
  }

  /** Take the connector point under the cursor (a click while a side dialog asks for one). */
  pickBest(p, e) { this.hoverAt(p, e); if (this.hover?.best) this.pickConnector(this.hover.best); return true; }

  // ---- explicit mate connectors
  async openConnector(id = null) {
    const c0 = id ? this.conn(id) : null; if (id && !c0) return;
    if (this.dlg) await this.acceptMate();
    const s = this.openSide('connector', c0?.name || 'Mate connector', 'asm_connector', { editable: true, accept: () => this.sideAccept(), cancel: () => this.sideCancel() });
    s.id = id; s.picking = !id;
    s.title.onchange = () => { const name = s.title.value.trim(); if (s.id && name) this.sideOp((live) => this.app.op('asm_update_connector', { id: s.id, name, live })); };
    const box = el('div', { class: 'selbox' });
    box.onclick = () => { s.picking = !s.picking; this.setPickTool(); paint(); };
    s.body.appendChild(el('div', { class: 'fld' }, [el('label', { text: 'Location' }), box]));
    const upd = (patch) => this.sideOp((live) => this.app.op('asm_update_connector', { id: s.id, ...patch, live }));
    const flip = el('button', { class: 'btn sm asm-ibtn', title: 'Flip primary axis: turn the connector over', html: `${ic('asm_flip', 'mirror')}<span>Flip</span>`, onclick: () => upd({ flip: !this.conn(s.id)?.flip }) });
    const reo = el('button', { class: 'btn sm asm-ibtn', title: 'Reorient secondary axis: a quarter turn about Z', html: `${ic('asm_reorient', 'history')}<span>Reorient</span>`, onclick: () => upd({ reorient: ((this.conn(s.id)?.reorient || 0) + 1) % 4 }) });
    s.body.appendChild(el('div', { class: 'asm-btns' }, [flip, reo]));
    const g = el('div', { class: 'grp' }); g.appendChild(el('div', { class: 'grp-h', html: `${baseIcon('chevron')}<span>Move</span>`, onclick: () => g.classList.toggle('closed') }));
    const grid = el('div', { class: 'asm-grid' }); const inputs = {};
    const readMove = () => { const out = {}; for (const [k, inp] of Object.entries(inputs)) if (inp.value.trim()) out[k] = inp.value.trim(); return out; };
    for (const [key, label, kind] of MOVES) { const f = this.field(label, c0?.move?.[key] ?? '', () => upd({ move: readMove() }), kind === 'deg' ? '0 deg' : `0 ${this.lenUnit()}`, 'In the connector\'s own axes'); inputs[key] = f.input; grid.appendChild(f); }
    g.appendChild(grid); s.body.appendChild(g);
    const need = [flip, reo, ...Object.values(inputs)];
    const paint = () => {
      const c = s.id ? this.conn(s.id) : null;
      box.classList.toggle('active', s.picking); box.innerHTML = '';
      if (c) box.appendChild(el('span', { class: 'chip' }, [el('span', { text: `${c.at === 'frame' && !c.inst ? 'Origin' : cap(({ centroid: 'face centre', edge: 'edge', vertex: 'vertex', frame: 'point' })[c.at] || 'point')} ${c.inst ? `of ${this.inst(c.inst)?.name || c.inst}` : ''}` })]));
      else box.appendChild(el('span', { class: 'ph', text: 'Pick a point on a part, or the origin' }));
      for (const x of need) x.disabled = !c;
      if (c) { if (document.activeElement !== s.title) s.title.value = c.name; for (const [k, inp] of Object.entries(inputs)) if (document.activeElement !== inp) inp.value = c.move?.[k] ?? ''; }
      s.err.textContent = s.picking ? 'Hover a face: its points appear (Shift: every point of the part). Click one, or click the origin.' : 'Mates can be picked on this connector. Move, flip or turn it here; Enter to accept.';
    };
    s.onConn = (cand) => {
      if (cand.ref) { toast('Pick a point of a part or the origin, not another connector'); return; }
      const spec = this.specOf(cand);
      s.picking = false; this.setPickTool();
      if (!s.id) {
        s.busy = s.busy.then(async () => { try { const name = s.title.value.trim(); const r = await this.app.op('asm_add_connector', { conn: spec, name: name && name !== 'Mate connector' ? name : undefined }); if (this.side !== s) return; s.id = r.id; s.made = true; this.sel = [{ kind: 'conn', id: r.id }]; this.applySelection(); paint(); } catch { s.picking = true; this.setPickTool(); paint(); } });
      } else upd({ conn: spec });
      paint();
    };
    s.onPick = (hit, e, p) => (s.picking ? this.pickBest(p, e) : false);
    s.onState = () => { if (s.id && !this.conn(s.id)) this.closeSide(); else paint(); };
    if (id) { this.sel = [{ kind: 'conn', id }]; this.applySelection(); }
    paint(); this.setPickTool();
  }

  // ---- relations between mates
  eligible(type, k) {
    const need = RELATIONS[type].needs[Math.min(k, RELATIONS[type].needs.length - 1)];
    const sliding = (m) => ['slider', 'cylindrical', 'pin_slot'].includes(m.type);
    return this.asm.mates.filter((m) => m.kind === 'mate' && (type === 'rack_pinion' ? ((m.free || []).includes('rz') || sliding(m)) : need === 'rz' ? (m.free || []).includes('rz') : need === 'cyl' ? m.type === 'cylindrical' : sliding(m)));
  }

  async openRelation(type, id = null) {
    const def = RELATIONS[type]; if (!def) return;
    const r0 = id ? this.mate(id) : null; if (id && !r0) return;
    const pre = this.selected('mate');
    if (this.dlg) await this.acceptMate();
    const s = this.openSide('relation', r0?.name || `${def.label} relation`, def.icon, { editable: true, accept: () => this.sideAccept(), cancel: () => this.sideCancel() });
    s.id = id; s.type = type;
    s.mates = r0 ? [...r0.mates] : pre.filter((x, k) => this.eligible(type, k).some((m) => m.id === x)).slice(0, def.n);
    while (s.mates.length < def.n) s.mates.push('');
    s.title.onchange = () => { const name = s.title.value.trim(); if (s.id && name) this.sideOp((live) => this.app.op('asm_update_mate', { id: s.id, name, live })); };
    const dflt = def.field === 'ratio' ? def.dflt : `${type === 'screw' ? 1 : 10} mm`;
    let value = r0?.[def.field] ?? dflt; let reverse = !!r0?.reverse;
    const apply = (patch = {}) => {
      if (s.mates.some((x) => !x)) { paint(); return; }
      if (!s.id) {
        s.busy = s.busy.then(async () => { try { const name = s.title.value.trim(); const r = await this.app.op('asm_add_relation', { type, mates: s.mates, [def.field]: value, reverse, name: name && name !== `${def.label} relation` ? name : undefined }); if (this.side !== s) return; s.id = r.id; s.made = true; this.sel = [{ kind: 'mate', id: r.id }]; this.applySelection(); paint(); } catch { /* toast */ } });
      } else this.sideOp((live) => this.app.op('asm_update_mate', { id: s.id, ...patch, live })).then(paint);
    };
    const sels = [];
    for (let k = 0; k < def.n; k++) {
      const opts = [['', 'Choose a mate…'], ...this.eligible(type, k).map((m) => [m.id, m.name])];
      const label = def.n === 1 ? 'Cylindrical mate' : type === 'rack_pinion' ? (k === 0 ? 'Revolute (the pinion)' : 'Slider (the rack)') : (k === 0 ? 'First mate' : 'Second mate');
      const f = this.choice(label, opts, s.mates[k] || '', (v) => { s.mates[k] = v; apply({ mates: s.mates }); }, 'Or click the mate in the list');
      f.input.onfocus = () => { s.slot = k; };
      sels.push(f.input); s.body.appendChild(f);
    }
    const fv = this.field(def.flabel, value, (v) => { value = v || dflt; apply({ [def.field]: value }); }, dflt);
    s.body.appendChild(fv);
    const rev = el('input', { type: 'checkbox', checked: reverse }); rev.onchange = () => { reverse = rev.checked; apply({ reverse }); };
    s.body.appendChild(el('label', { class: 'asm-check' }, [rev, el('span', { text: 'Reverse direction' })]));
    const paint = () => {
      const r = s.id ? this.mate(s.id) : null;
      if (r) { r.mates.forEach((x, k) => { if (sels[k]) sels[k].value = x; }); if (document.activeElement !== fv.input) fv.input.value = r[def.field] ?? value; rev.checked = !!r.reverse; if (document.activeElement !== s.title) s.title.value = r.name; }
      const bad = r && r.status === 'error';
      s.err.className = 'dlg-err' + (bad ? '' : ' hint');
      s.err.textContent = bad ? r.message : r ? `${def.tip} Drag a part to try it; Enter to accept.` : `${def.tip} Choose ${def.n === 1 ? 'the mate' : 'the two mates'} (or click them in the list).`;
    };
    s.pickMate = (m) => {                                    // a click on a mate row fills the next empty box
      const k = s.mates.findIndex((x) => !x); const slot = k >= 0 ? k : (s.slot ?? 0);
      if (!this.eligible(type, slot).some((x) => x.id === m.id) || s.mates.includes(m.id)) return false;
      s.mates[slot] = m.id; sels[slot].value = m.id; apply({ mates: s.mates }); return true;
    };
    s.onState = () => { if (s.id && !this.mate(s.id)) this.closeSide(); else paint(); };
    paint();
    if (!id && s.mates.every((x) => x)) apply();
  }

  // ---- patterns of instances
  async openPattern(type, id = null) {
    const def = PATTERNS[type]; if (!def) return;
    const p0 = id ? this.mate(id) : null; if (id && !p0) return;
    const pre = this.selectedInsts().filter((x) => !this.inst(x)?.pattern);
    if (this.dlg) await this.acceptMate();
    const s = this.openSide('pattern', p0?.name || def.label, def.icon, { editable: true, accept: () => this.sideAccept(), cancel: () => this.sideCancel() });
    const lin = type === 'linear_pattern';
    s.id = id; s.seeds = p0 ? [...p0.seeds] : pre; s.pickSeeds = !id && !pre.length;
    const dirText = (d) => (typeof d === 'string' ? d : d?.axis || null);
    const P = { dir: p0 ? (dirText(p0.dir) || p0.dir) : 'x', dir2: p0 ? (dirText(p0.dir2) || p0.dir2 || '') : '', axis: p0 ? (dirText(p0.axis) || p0.axis) : 'z',
      spacing: p0?.spacing || `${20} mm`, spacing2: p0?.spacing2 || `${20} mm`, count: p0?.count || (lin ? 3 : 6), count2: p0?.count2 || 2, angle: p0?.angle || '360 deg' };
    s.title.onchange = () => { const name = s.title.value.trim(); if (s.id && name) this.sideOp((live) => this.app.op('asm_update_mate', { id: s.id, name, live })); };
    const args = () => (lin ? { instances: s.seeds, dir: P.dir, spacing: P.spacing, count: +P.count, dir2: P.dir2 || null, ...(P.dir2 ? { spacing2: P.spacing2, count2: +P.count2 } : {}) }
      : { instances: s.seeds, axis: P.axis, count: +P.count, angle: P.angle });
    const ready = () => s.seeds.length && (lin ? P.dir && typeof P.dir !== 'object' || P.dir?.set : P.axis && typeof P.axis !== 'object' || P.axis?.set);
    const send = (v) => (v && typeof v === 'object' ? (v.set ? v.spec : undefined) : v);       // a picked direction is sent once, when it was picked
    const apply = () => {
      if (!ready()) { paint(); return; }
      const a = args();
      for (const k of ['dir', 'dir2', 'axis']) if (k in a) { const v = send(a[k]); if (v === undefined) delete a[k]; else a[k] = v; }
      if (!s.id) {
        s.busy = s.busy.then(async () => { try { const name = s.title.value.trim(); const r = await this.app.op('asm_pattern', { type: lin ? 'linear' : 'circular', ...a, name: name && name !== def.label ? name : undefined }); if (this.side !== s) return; s.id = r.id; s.made = true; paint(); } catch { /* toast */ } });
      } else this.sideOp((live) => this.app.op('asm_update_mate', { id: s.id, ...a, live })).then(paint);
      for (const k of ['dir', 'dir2', 'axis']) if (P[k]?.set) P[k] = { label: P[k].label };       // now stored with the pattern
    };
    const box = el('div', { class: 'selbox' });
    box.onclick = () => { s.pickSeeds = !s.pickSeeds; s.pickDir = null; this.setPickTool(); paint(); };
    s.body.appendChild(el('div', { class: 'fld' }, [el('label', { text: 'Instances to pattern' }), box]));
    const axisOpts = [['x', 'X'], ['y', 'Y'], ['z', 'Z'], ['-x', '−X'], ['-y', '−Y'], ['-z', '−Z'], ['pick', 'Pick an edge, face or axis…']];
    const dirField = (key, label, extra = []) => {
      const cur = P[key]; const opts = [...extra, ...axisOpts];
      if (cur && typeof cur === 'object') opts.push(['picked', cur.label || 'Picked on a part']);
      const f = this.choice(label, opts, cur && typeof cur === 'object' ? 'picked' : (cur || ''), (v) => {
        if (v === 'pick') { s.pickDir = key; s.pickSeeds = false; this.setPickTool(); paint(); return; }
        if (v === 'picked') return;
        P[key] = v; s.pickDir = null; this.setPickTool(); rebuild(); apply();
      }, 'A world axis, or the Z axis of a connector point on a part (it then follows that part)');
      return f;
    };
    const fields = el('div', { class: 'asm-fields' }); s.body.appendChild(fields);
    const rebuild = () => {
      fields.innerHTML = '';
      if (lin) {
        fields.appendChild(dirField('dir', 'Direction'));
        fields.appendChild(el('div', { class: 'asm-grid' }, [this.field('Spacing', P.spacing, (v) => { P.spacing = v || P.spacing; apply(); }), this.field('Count', P.count, (v) => { P.count = Math.max(1, parseInt(v, 10) || 1); apply(); })]));
        fields.appendChild(dirField('dir2', 'Second direction', [['', 'None']]));
        if (P.dir2) fields.appendChild(el('div', { class: 'asm-grid' }, [this.field('Spacing', P.spacing2, (v) => { P.spacing2 = v || P.spacing2; apply(); }), this.field('Count', P.count2, (v) => { P.count2 = Math.max(1, parseInt(v, 10) || 1); apply(); })]));
      } else {
        fields.appendChild(dirField('axis', 'Axis'));
        fields.appendChild(el('div', { class: 'asm-grid' }, [this.field('Count', P.count, (v) => { P.count = Math.max(1, parseInt(v, 10) || 1); apply(); }), this.field('Angle', P.angle, (v) => { P.angle = v || '360 deg'; apply(); }, '360 deg', 'The whole angle: 360 deg spaces the copies evenly all round')]));
      }
    };
    const paint = () => {
      const p = s.id ? this.mate(s.id) : null;
      box.classList.toggle('active', s.pickSeeds); box.innerHTML = '';
      if (!s.seeds.length) box.appendChild(el('span', { class: 'ph', text: 'Click the parts to pattern' }));
      for (const iid of s.seeds) {
        const x = el('button', { html: baseIcon('x'), title: 'Remove', onclick: (e) => { e.stopPropagation(); s.seeds = s.seeds.filter((v) => v !== iid); if (s.seeds.length) apply(); paint(); } });
        box.appendChild(el('span', { class: 'chip' }, [el('span', { text: this.inst(iid)?.name || iid }), x]));
      }
      const bad = p && p.status === 'error';
      s.err.className = 'dlg-err' + (bad ? '' : ' hint');
      s.err.textContent = bad ? p.message : s.pickDir ? 'Click a connector point: its Z axis (a face normal, a cylinder or hole axis) gives the direction.'
        : s.pickSeeds ? 'Click parts in the view to add or remove them.' : p ? `${plural((p.copies || []).length, 'copy').replace('copys', 'copies')}. They move with their seed; delete one to skip it. Enter to accept.` : 'Choose the instances and the direction.';
    };
    s.onPick = (hit, e, p) => {
      if (s.pickDir) return this.pickBest(p, e);
      if (!s.pickSeeds) return false;
      const t = hit?.body ? this.topInst(hit.body) : null;
      if (!t) return true;
      if (t.pattern) { toast('That instance is a copy made by a pattern'); return true; }
      s.seeds = s.seeds.includes(t.id) ? s.seeds.filter((v) => v !== t.id) : [...s.seeds, t.id];
      if (s.seeds.length) apply(); paint();
      return true;
    };
    s.onConn = (cand) => {
      const key = s.pickDir; if (!key) return;
      P[key] = { set: true, spec: this.specOf(cand), label: cand.fixed ? cand.label : `${cap(cand.label)} of ${this.partName(cand.inst)}` };
      s.pickDir = null; this.setPickTool(); rebuild(); apply();
    };
    s.onState = () => { if (s.id && !this.mate(s.id)) this.closeSide(); else paint(); };
    rebuild(); paint(); this.setPickTool();
    if (!id && s.seeds.length) apply();
  }

  // ---- replicate: one instance onto every hole like the one it is mated to
  async openReplicate() {
    const ids = this.selectedInsts();
    if (ids.length !== 1) { toast('Select one instance that is mated to a hole (a screw in its hole), then Replicate'); return; }
    const inst = this.inst(ids[0]);
    const mates = this.asm.mates.filter((m) => m.kind === 'mate' && m.type !== 'tangent' && !m.suppressed && (m.a?.inst === inst.id || m.b?.inst === inst.id));
    if (!mates.length) { toast(`${inst.name} has no mate yet: mate it to one hole first`); return; }
    if (this.dlg) await this.acceptMate();
    const s = this.openSide('replicate', `Replicate ${inst.name}`, 'asm_replicate', { accept: () => go(), cancel: () => this.closeSide() });
    let mate = mates[0].id, scope = 'face';
    if (mates.length > 1) s.body.appendChild(this.choice('Mate to repeat', mates.map((m) => [m.id, m.name]), mate, (v) => { mate = v; }));
    s.body.appendChild(this.choice('Look for matching places', [['face', 'On the same face'], ['part', 'On the whole part']], scope, (v) => { scope = v; }));
    const go = async () => {
      try { const r = await this.app.op('asm_replicate', { instance: inst.id, mate, scope }); this.closeSide(); toast(`${plural(r.ids.length, 'copy').replace('copys', 'copies')} of ${inst.name}, each with its mate`, 'ok'); this.sel = [inst.id, ...r.ids].map((id) => ({ kind: 'inst', id })); this.applySelection(); } catch { /* toast */ }
    };
    s.body.appendChild(el('button', { class: 'btn primary', text: 'Replicate', onclick: go }));
    s.err.textContent = 'Puts a copy on every edge or hole of the same size as the one this instance is mated to, with a copy of the mate.';
  }

  // ---- named positions
  openPositions() {
    const s = this.openSide('positions', 'Named positions', 'asm_position', { noOk: true });
    const list = el('div', { class: 'asm-list' }); s.body.appendChild(list);
    const save = el('button', { class: 'btn sm', text: 'Save the current position…', onclick: async () => { const v = await promptModal('Save position', [{ id: 'n', label: 'Name', value: `Position ${(this.asm.positions || []).length + 1}` }], 'Save'); if (v) this.app.op('asm_save_position', { name: v.n }); } });
    s.body.appendChild(save);
    const paint = () => {
      list.innerHTML = '';
      const ps = this.asm.positions || [];
      if (!ps.length) list.appendChild(el('div', { class: 'empty', style: 'padding:2px 0', text: 'None yet. Put the parts where you want them, then save.' }));
      for (const p of ps) {
        const row = el('div', { class: 'asm-item', title: 'Click to put the parts there' });
        row.appendChild(el('span', { class: 'ico', html: ic('asm_position', 'history') }));
        row.appendChild(el('span', { class: 'name', text: p.name }));
        row.appendChild(el('button', { class: 'act', html: baseIcon('dots'), title: 'More', onclick: (e) => { e.stopPropagation(); menu(e.currentTarget, [
          { label: 'Go to this position', icon: 'play', fn: () => this.app.op('asm_apply_position', { id: p.id }) },
          { label: 'Update to where the parts are now', icon: 'history', fn: () => this.app.op('asm_save_position', { id: p.id }) },
          { label: 'Rename…', icon: 'rename', fn: async () => { const v = await promptModal('Rename position', [{ id: 'n', label: 'Name', value: p.name }], 'Rename'); if (v?.n.trim()) this.app.op('asm_save_position', { id: p.id, name: v.n.trim(), rename_only: true }); } },
          '-', { label: 'Delete', icon: 'delete', danger: true, fn: () => this.app.op('asm_delete', { ids: [p.id] }) }]); } }));
        row.onclick = () => this.app.op('asm_apply_position', { id: p.id });
        list.appendChild(row);
      }
      s.err.textContent = 'A position stores where every instance is. Going to one moves the parts there; the mates still hold.';
    };
    s.onState = paint; paint();
  }

  // ---- exploded views (display only; saved with their steps)
  openExplode(viewId = null) {
    const s = this.openSide('explode', 'Exploded views', 'asm_explode', { noOk: true, onClose: () => { this.explode = null; this.restorePoses(); } });
    s.view = viewId || (this.asm.explodes || [])[0]?.id || 'auto'; s.t = 1; s.auto = 0.6;
    const top = el('div'); const stepsBox = el('div', { class: 'asm-list' }); const addBox = el('div');
    const slider = el('input', { type: 'range', min: 0, max: 100, value: 100, class: 'asm-range', onchange: (e) => e.target.blur(), title: 'Explode amount' });
    slider.oninput = () => { if (s.view === 'auto') s.auto = slider.value / 50; else s.t = slider.value / 100; show(); };
    s.body.appendChild(top); s.body.appendChild(slider); s.body.appendChild(stepsBox); s.body.appendChild(addBox);
    const view = () => (this.asm.explodes || []).find((x) => x.id === s.view);
    const show = () => { const v = view(); this.explode = s.view === 'auto' ? { auto: s.auto } : (v ? { steps: v.steps, t: s.t } : null); if (this.explode) this.applyExplode(); else this.restorePoses(); };
    let dir = 'z', dist = `${20} mm`;
    const saveSteps = (steps, name) => this.app.op('asm_save_explode', { id: view()?.id, name, steps: steps.map((x) => ({ instances: x.instances, dir: x.dir, distance: x.distance, name: x.name })) }).then((r) => { s.view = r.id; });
    const paint = () => {
      const views = this.asm.explodes || [];
      if (s.view !== 'auto' && !view()) s.view = views[0]?.id || 'auto';
      const v = view();
      top.innerHTML = '';
      top.appendChild(this.choice('View', [['auto', 'Automatic (from the centre)'], ...views.map((x) => [x.id, x.name]), ['new', 'New exploded view…']], s.view, async (val) => {
        if (val === 'new') { const n = await promptModal('New exploded view', [{ id: 'n', label: 'Name', value: `Exploded view ${views.length + 1}` }], 'Create'); if (n) { const r = await this.app.op('asm_save_explode', { name: n.n, steps: [] }); s.view = r.id; } paint(); show(); return; }
        s.view = val; slider.value = val === 'auto' ? s.auto * 50 : s.t * 100; paint(); show();
      }));
      stepsBox.innerHTML = ''; addBox.innerHTML = '';
      if (v) {
        if (!v.steps.length) stepsBox.appendChild(el('div', { class: 'empty', style: 'padding:2px 0', text: 'No steps yet. Select parts, choose a direction and a distance, then Add step.' }));
        v.steps.forEach((st, k) => {
          const names = st.instances.map((id) => this.inst(id)?.name || id);
          const axis = Object.entries(AXES).find(([, a]) => len(sub(a, st.dir)) < 1e-6)?.[0];
          const row = el('div', { class: 'asm-item', title: names.join(', ') });
          row.appendChild(el('span', { class: 'ms', text: String(k + 1) }));
          row.appendChild(el('span', { class: 'name', text: `${names.length === 1 ? names[0] : plural(names.length, 'instance')}` }));
          row.appendChild(el('span', { class: 'ms', text: `${axis ? axis.toUpperCase().replace('-', '−') : 'along a face'} ${st.distance}` }));
          row.appendChild(el('button', { class: 'act keep', html: baseIcon('x'), title: 'Remove this step', onclick: (e) => { e.stopPropagation(); saveSteps(v.steps.filter((_, j) => j !== k)); } }));
          row.onclick = () => { this.sel = st.instances.map((id) => ({ kind: 'inst', id })); this.applySelection(); };
          stepsBox.appendChild(row);
        });
        const sel = this.selectedInsts();
        const face = this.sel.find((x) => x.kind === 'geo' && x.hit.kind === 'face' && this.vp.bodies.get(x.hit.body)?.header.faces[x.hit.index]?.type === 'plane');
        const opts = [['x', 'X'], ['y', 'Y'], ['z', 'Z'], ['-x', '−X'], ['-y', '−Y'], ['-z', '−Z']]; if (face) opts.push(['face', 'Normal of the selected face']);
        if (dir === 'face' && !face) dir = 'z';
        addBox.appendChild(el('div', { class: 'asm-grid' }, [this.choice('Direction', opts, dir, (val) => { dir = val; }), this.field('Distance', dist, (val) => { dist = val || dist; })]));
        const addBtn = el('button', { class: 'btn sm', text: sel.length ? `Add step: ${plural(sel.length, 'instance')}` : 'Select parts to add a step', disabled: !sel.length,
          onclick: () => { const d3 = dir === 'face' ? this.facePlane(face.hit).normal : dir; this.explode = null; saveSteps([...v.steps, { instances: sel, dir: d3, distance: dist }]); } });
        const del = el('button', { class: 'btn sm', text: 'Delete view', onclick: () => { this.app.op('asm_delete', { ids: [v.id] }); } });
        const ren = el('button', { class: 'btn sm', text: 'Rename', onclick: async () => { const n = await promptModal('Rename exploded view', [{ id: 'n', label: 'Name', value: v.name }], 'Rename'); if (n?.n.trim()) saveSteps(v.steps, n.n.trim()); } });
        addBox.appendChild(el('div', { class: 'asm-btns' }, [addBtn, ren, del]));
      }
      s.err.textContent = s.view === 'auto' ? 'Moves the parts apart from the common centre. Display only: nothing in the assembly changes.'
        : 'Each step moves some instances along a direction. The slider plays the steps in order. Display only.';
    };
    s.onState = () => { paint(); show(); };
    s.onSelection = () => { if (view()) paint(); };
    slider.value = s.view === 'auto' ? s.auto * 50 : 100;
    paint(); show();
  }

  applyExplode() {
    const ex = this.explode; if (!ex) return;
    const bodies = this.app.state.bodies.filter((b) => b.visible !== false && b.center);
    if (!bodies.length) return;
    if (ex.auto !== undefined) {
      const centres = bodies.map((b) => new THREE.Vector3(...b.center).applyMatrix4(new THREE.Matrix4().set(...b.matrix)));
      const mid = centres.reduce((s, c) => s.add(c), new THREE.Vector3()).multiplyScalar(1 / centres.length);
      bodies.forEach((b, k) => {
        const d = centres[k].clone().sub(mid).multiplyScalar(ex.auto);
        const m = b.matrix.slice(); m[3] += d.x; m[7] += d.y; m[11] += d.z;
        this.vp.setBodyMatrix(b.id, m);
      });
      return;
    }
    const n = ex.steps.length;
    for (const b of bodies) {
      const off = [0, 0, 0];
      ex.steps.forEach((st, k) => {                               // the steps play one after the other as the amount goes up
        if (!st.instances.includes(b.inst || b.id)) return;
        const f = Math.max(0, Math.min(1, ex.t * n - k));
        for (let i = 0; i < 3; i++) off[i] += st.dir[i] * (st.mm || 0) * f;
      });
      const m = b.matrix.slice(); m[3] += off[0]; m[7] += off[1]; m[11] += off[2];
      this.vp.setBodyMatrix(b.id, m);
    }
  }

  // ---- section view of the assembly
  facePlane(hit) {
    const bv = this.vp.bodies.get(hit.body); const f = bv.header.faces[hit.index];
    return { origin: new THREE.Vector3(...f.c).applyMatrix4(bv.M).toArray(), normal: new THREE.Vector3(...f.n).transformDirection(bv.M).toArray() };
  }

  /** The view's section button and its shortcut, in an assembly. */
  toggleSection() {
    if (this.vp.section) { if (this.side?.kind === 'section') this.closeSide(); else this.vp.setSection(null); return false; }
    const face = this.sel.find((x) => x.kind === 'geo' && x.hit.kind === 'face' && this.vp.bodies.get(x.hit.body)?.header.faces[x.hit.index]?.type === 'plane');
    this.openSection(face ? this.facePlane(face.hit) : null);
    return true;
  }

  openSection(plane = null) {
    const box = this.vp.bounds();
    if (box.isEmpty()) { toast('There is nothing to cut yet'); return; }
    const c = box.getCenter(new THREE.Vector3()).toArray(); const size = box.getSize(new THREE.Vector3()).toArray();
    const s = this.openSide('section', 'Section view', 'asm_section', { noOk: true, onClose: () => this.vp.setSection(null) });
    let axis = plane ? 'face' : 'y', flip = false, off = 0;
    const normal = () => (axis === 'face' ? unit(plane.normal) : AXES[axis]);
    const base = () => (axis === 'face' ? plane.origin : c);
    const half = () => { const n = normal(); return Math.max(1e-6, (Math.abs(n[0]) * size[0] + Math.abs(n[1]) * size[1] + Math.abs(n[2]) * size[2]) / 2) + (axis === 'face' ? len(sub(plane.origin, c)) : 0); };
    const slider = el('input', { type: 'range', min: -1000, max: 1000, value: 0, class: 'asm-range', onchange: (e) => e.target.blur(), title: 'Move the cut along its normal' });
    const read = el('span', { class: 'asm-readout' });
    const apply = () => { const n = normal(); this.vp.setSection({ origin: add(base(), mul(n, off)), normal: flip ? mul(n, -1) : n }); read.textContent = `offset ${this.fmtLen(off)}`; this.vp.requestRender(); };
    slider.oninput = () => { off = half() * slider.value / 1000; apply(); };
    const opts = [['x', 'Right plane (X)'], ['y', 'Front plane (Y)'], ['z', 'Top plane (Z)']]; if (plane) opts.push(['face', 'The selected face']);
    s.body.appendChild(this.choice('Cut along', opts, axis, (v) => { axis = v; off = 0; slider.value = 0; apply(); }));
    s.body.appendChild(slider);
    s.body.appendChild(el('div', { class: 'asm-btns' }, [el('button', { class: 'btn sm asm-ibtn', html: `${ic('asm_flip', 'mirror')}<span>Flip</span>`, title: 'Show the other half', onclick: () => { flip = !flip; apply(); } }), read]));
    s.err.textContent = 'Cuts every part of the assembly on one plane. Display only. Select a flat face first to cut along it.';
    this.clearSel();
    apply();
  }

  // ------------------------------------------------------------------ outputs
  async interference() {
    let r; try { r = await this.query({ action: 'interference' }); } catch (e) { toast(e.message, 'err'); return; }
    modal('Interference check', (body, close) => {
      if (!r.pairs.length) { body.appendChild(el('div', { class: 'empty', style: 'padding:0', text: `No interference between the ${r.instances} visible parts.` })); return; }
      const tbl = el('table', { class: 'kv' });
      tbl.appendChild(el('tr', { html: '<td><b>Parts</b></td><td>Common volume</td>' }));
      for (const p of r.pairs) {
        const tr = el('tr', { style: 'cursor:pointer', title: 'Select both', html: `<td>${esc(p.a_name)} and ${esc(p.b_name)}</td><td>${fmt(p.volume_mm3)} mm³</td>` });
        tr.onclick = () => { close(); this.sel = [...new Set([p.a, p.b])].map((id) => ({ kind: 'inst', id })); this.applySelection(); };
        tbl.appendChild(tr);
      }
      body.appendChild(tbl);
    });
  }

  async massProps() {
    const ids = this.selectedInsts();
    let m; try { m = await this.query({ action: 'mass', ids: ids.length ? ids : null }); } catch (e) { toast(e.message, 'err'); return; }
    const size = m.bbox[1].map((v, i) => v - m.bbox[0][i]);
    modal(`Mass properties: ${ids.length ? `${plural(ids.length, 'instance')} selected` : this.asm.name}`, (body) => {
      const rows = [['Parts', String(m.instances.length)], ['Volume', `${fmt(m.volume_mm3)} mm³  (${fmt(m.volume_mm3 / 1000)} cm³)`],
        ['Bounding box', `${fmt(size[0])} × ${fmt(size[1])} × ${fmt(size[2])} mm`]];
      if (m.mass_kg !== undefined) {
        rows.push(['Mass', (m.mass_kg >= 1 ? `${fmt(m.mass_kg)} kg` : `${fmt(m.mass_kg * 1000)} g`) + (m.complete ? '' : '  (parts with a material only)')]);
        rows.push(['Centre of mass', m.com.map((x) => fmt(x)).join(', ') + ' mm']);
      } else rows.push(['Centre of volume', m.centroid.map((x) => fmt(x)).join(', ') + ' mm']);
      if (m.no_material.length) rows.push(['No material', m.no_material.slice(0, 6).join(', ') + (m.no_material.length > 6 ? '…' : '')]);
      body.appendChild(el('table', { class: 'kv', html: rows.map(([a, c]) => `<tr><td>${a}</td><td>${esc(c)}</td></tr>`).join('') }));
    });
  }

  /** Bill of materials: one row per different part (and configuration), sub-assemblies opened up or as one row each. */
  async openBom() {
    let flat = true;
    const kg = (v) => (v === null || v === undefined ? '–' : v >= 1 ? `${fmt(v)} kg` : `${fmt(v * 1000)} g`);
    modal(`Bill of materials: ${this.asm.name}`, (body, close, foot) => {
      const host = el('div'); body.appendChild(host);
      const load = async () => {
        let b; try { b = await this.query({ action: 'bom', flat }); } catch (e) { toast(e.message, 'err'); return; }
        const cfg = b.rows.some((r) => r.config);
        const tbl = el('table', { class: 'asm-bom' });
        tbl.appendChild(el('tr', { html: `<th>Item</th><th>Name</th>${cfg ? '<th>Configuration</th>' : ''}<th>Quantity</th><th>Material</th><th>Mass</th><th>Total</th>` }));
        for (const r of b.rows) {
          const tr = el('tr', { title: 'Select its instances', html: `<td>${r.item}</td><td>${r.kind === 'assembly' ? `<span class="ico">${ic('asm_subasm', 'assembly')}</span>` : ''}${esc(r.name)}</td>${cfg ? `<td>${esc(r.config || '')}</td>` : ''}<td>${r.quantity}</td><td>${esc(r.material || '–')}</td><td>${kg(r.mass_kg)}</td><td>${kg(r.total_kg)}</td>` });
          tr.onclick = () => { close(); this.sel = r.instances.map((id) => ({ kind: 'inst', id })); this.applySelection(); };
          tbl.appendChild(tr);
        }
        tbl.appendChild(el('tr', { class: 'sum', html: `<td></td><td>${plural(b.parts, flat ? 'part' : 'item')}</td>${cfg ? '<td></td>' : ''}<td>${b.parts}</td><td></td><td></td><td>${b.mass_kg === null ? (b.mass_known_kg ? `${kg(b.mass_known_kg)} +` : '–') : kg(b.mass_kg)}</td>` }));
        host.innerHTML = ''; host.appendChild(tbl);
        if (b.mass_kg === null && b.rows.length) host.appendChild(el('div', { class: 'empty', style: 'padding:6px 0 0', text: 'Parts without a material have no mass: set materials in their Part Studio.' }));
      };
      const chk = el('input', { type: 'checkbox', checked: true }); chk.onchange = () => { flat = chk.checked; load(); };
      foot.appendChild(el('label', { class: 'asm-check', title: 'Count the parts inside sub-assemblies; off: a sub-assembly is one row' }, [chk, el('span', { text: 'Open up sub-assemblies' })]));
      foot.appendChild(el('span', { style: 'flex:1' }));
      foot.appendChild(el('button', { class: 'btn', text: 'Export CSV', onclick: async () => { try { const r = await this.query({ action: 'bom', flat, csv: true }); toast(`Exported to ${r.path.replace(/^\/home\/[^/]+/, '~')}`, 'ok'); } catch (e) { toast(e.message, 'err'); } } }));
      load();
    }, { big: true });
  }

  async exportAsm(format) {
    try { const r = await this.query({ action: 'export', format }); toast(`Exported to ${r.path.replace(/^\/home\/[^/]+/, '~')}`, 'ok'); } catch (e) { toast(e.message, 'err'); }
  }

  // ------------------------------------------------------------------ overlay: connector points and triads (SVG over the view)
  drawOverlay() {
    const ov = this.ov; if (!ov) return;
    const parts = [];
    const d = this.dlg;
    const pickingConn = (d && d.active !== null && !MATES[d.type].pick) || (this.side?.kind === 'connector' && this.side.picking) || !!this.side?.pickDir;
    const f = (p) => `${p[0].toFixed(1)},${p[1].toFixed(1)}`;
    // the origin and its three planes: while a connector is being picked, or pointed at in the list
    if (pickingConn || this.hoverOrigin) {
      const L = 46 / this.vp.zoom; const S = (p) => this.vp.worldToScreen(p);
      for (const k of ['top', 'front', 'right']) {
        const o = ORIGIN[k]; const u = o.x, v = cross(o.z, o.x);
        const hot = this.hover?.best?.plane === k || this.hoverOrigin === k;
        const quad = [[0, 0, 0], mul(u, L), add(mul(u, L), mul(v, L)), mul(v, L)].map((p) => f(S(p))).join(' ');
        const h = S(mul(o.at, L));
        parts.push(`<polygon class="opl${hot ? ' hot' : ''}" points="${quad}"/><g class="ohd${hot ? ' hot' : ''}"><circle cx="${h[0].toFixed(1)}" cy="${h[1].toFixed(1)}" r="8"/><text x="${h[0].toFixed(1)}" y="${(h[1] + 3.2).toFixed(1)}">${k[0].toUpperCase()}</text></g>`);
      }
      const s0 = S([0, 0, 0]); const hot0 = this.hover?.best?.plane === 'origin' || this.hoverOrigin === 'origin';
      parts.push(`<circle class="cand org${hot0 ? ' hot' : ''}" cx="${s0[0].toFixed(1)}" cy="${s0[1].toFixed(1)}" r="5"/>`);
    }
    if (pickingConn && this.hover) {
      const many = this.hover.cands.length > 60;
      for (const c of this.hover.cands) { if (c === this.hover.best || !c.w) continue; const s = this.vp.worldToScreen(c.w.o); parts.push(`<circle class="cand" cx="${s[0].toFixed(1)}" cy="${s[1].toFixed(1)}" r="${many ? 2.6 : 4}"/>`); }
      if (this.hover.best?.w) parts.push(this.triad(this.hover.best.w, 'hot'));
    }
    // explicit mate connectors
    if (this.showConns) {
      const selC = new Set(this.selected('conn'));
      for (const c of this.asm.connectors || []) {
        if (!c.frame || (c.hidden && this.hoverConn !== c.id && !selC.has(c.id) && this.side?.id !== c.id)) continue;
        if (c.inst && !this.bodiesOf(c.inst).some((id) => this.vp.bodies.get(id)?.group.visible)) continue;
        const hot = this.hover?.best?.ref === c.id;
        parts.push(this.triad(this.connFrame(c), `conn${hot ? ' hot' : ''}${this.hoverConn === c.id ? ' hov' : ''}${selC.has(c.id) || this.side?.id === c.id ? ' cur' : ''}`));
      }
    }
    // the bodies of a hovered list row with several parts (a sub-assembly) get a ring each
    const shown = new Set();
    const showMate = (id, cls) => { const m = this.mate(id); if (!m?.frames || shown.has(id)) return; shown.add(id); parts.push(this.mateGlyph(m, cls)); };
    if (d?.id) showMate(d.id, 'cur');
    else if (d) for (const s of d.sel) { if (s && (s.o || s.w)) { const w = this.worldFrame(s); if (w) parts.push(this.triad(w, 'cur')); } }
    if (this.side?.kind === 'relation') { const r = this.side.id ? this.mate(this.side.id) : null; for (const id of (r?.mates || this.side.mates || [])) if (id) showMate(id, 'cur'); }
    if (this.hoverMate) { const m = this.mate(this.hoverMate); if (m?.kind === 'relation') for (const id of m.mates || []) showMate(id, 'hov'); else showMate(this.hoverMate, 'hov'); }
    for (const s of this.sel) if (s.kind === 'mate') { const m = this.mate(s.id); if (m?.kind === 'relation') for (const id of m.mates || []) showMate(id, 'cur'); else showMate(s.id, 'cur'); }
    const html = parts.join('');
    if (html !== this._ovHtml) { ov.innerHTML = html; this._ovHtml = html; }
  }

  /** A mate drawn in the view: the triad of its reference connector, and a line to the moving connector when apart. */
  mateGlyph(m, cls) {
    const live = (side) => this.carried(this.frameOf(m.frames[side]), this.bodyOfConn(m[side]) && (this.vp.bodies.has(this.bodyOfConn(m[side])) ? this.bodyOfConn(m[side]) : this.bodiesOf(m[side].inst)[0]));
    const fb = live('b'), fa = live('a');
    const sa = this.vp.worldToScreen(fa.o), sb = this.vp.worldToScreen(fb.o);
    let out = '';
    if (Math.hypot(sa[0] - sb[0], sa[1] - sb[1]) > 3) out += `<line class="link ${cls}" x1="${sa[0].toFixed(1)}" y1="${sa[1].toFixed(1)}" x2="${sb[0].toFixed(1)}" y2="${sb[1].toFixed(1)}"/><circle class="cand ${cls}" cx="${sa[0].toFixed(1)}" cy="${sa[1].toFixed(1)}" r="3.5"/>`;
    return out + this.triad(fb, cls);
  }

  /** A connector triad at constant screen size: ring at the origin, long Z arrow, short X and Y. */
  triad(w, cls) {
    const vp = this.vp; const L = 34 / vp.zoom;
    const s = vp.worldToScreen(w.o); const f = (p) => `${p[0].toFixed(1)},${p[1].toFixed(1)}`;
    const tip = (axis, k) => vp.worldToScreen(add(w.o, mul(axis, L * k)));
    const y3 = w.y || cross(w.z, w.x);
    const z = tip(w.z, 1), x = tip(w.x, 0.55), y = tip(y3, 0.55);
    const q = [add(add(w.o, mul(w.x, L * 0.3)), mul(y3, L * 0.3)), add(add(w.o, mul(w.x, -L * 0.3)), mul(y3, L * 0.3)), add(add(w.o, mul(w.x, -L * 0.3)), mul(y3, -L * 0.3)), add(add(w.o, mul(w.x, L * 0.3)), mul(y3, -L * 0.3))].map((p) => f(vp.worldToScreen(p))).join(' ');
    let arrow = '';
    const dz = [z[0] - s[0], z[1] - s[1]]; const dl = Math.hypot(dz[0], dz[1]);
    if (dl > 6) { const u = [dz[0] / dl, dz[1] / dl], n = [-u[1], u[0]]; arrow = `<polygon class="zh" points="${f(z)} ${f([z[0] - u[0] * 7 + n[0] * 3.2, z[1] - u[1] * 7 + n[1] * 3.2])} ${f([z[0] - u[0] * 7 - n[0] * 3.2, z[1] - u[1] * 7 - n[1] * 3.2])}"/>`; }
    return `<g class="triad ${cls}"><polygon class="pl" points="${q}"/><line class="ax" x1="${s[0].toFixed(1)}" y1="${s[1].toFixed(1)}" x2="${x[0].toFixed(1)}" y2="${x[1].toFixed(1)}"/><line class="ax" x1="${s[0].toFixed(1)}" y1="${s[1].toFixed(1)}" x2="${y[0].toFixed(1)}" y2="${y[1].toFixed(1)}"/><line class="az" x1="${s[0].toFixed(1)}" y1="${s[1].toFixed(1)}" x2="${z[0].toFixed(1)}" y2="${z[1].toFixed(1)}"/>${arrow}<circle class="o" cx="${s[0].toFixed(1)}" cy="${s[1].toFixed(1)}" r="4.5"/></g>`;
  }
}
