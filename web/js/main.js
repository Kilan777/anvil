// Anvil app core: state, operations, selection, toolbar, menus, shortcuts.
import * as api from './api.js';
import { icon } from './icons.js';
import { Viewport, DISPLAY_MODES } from './viewport.js';
import { Tree } from './tree.js';
import { FeatureDialog } from './dialog.js';
import { Sketcher } from './sketcher.js';
import { Sim } from './sim.js';
import { Handles } from './handles.js';
import { Assembly } from './assembly.js';
import * as assemblyMod from './assembly.js';
import { Drawing } from './drawing.js';
import * as drawingMod from './drawing.js';
import * as sketcherMod from './sketcher.js';
import { Keymap, combo } from './keys.js';
import { ClaudePanel } from './claude.js';
import { el, menu, modal, promptModal, toast, fmt, closeMenus } from './ui.js';

const HEADLESS = new URLSearchParams(location.search).has('headless');

// Toolbar layout: a feature ({type, label?, key?}), a separator ('|'), or a drop-down of features ({menu, icon, items}).
// Feature types that are not defined (yet) are skipped; defined types that are not listed here go under "More".
const TOOLBAR = [
  { type: 'sketch', label: 'Sketch', primary: true },
  '|',
  { type: 'extrude', pri: 1, label: 'Extrude' }, { type: 'revolve', pri: 1, label: 'Revolve' }, { type: 'sweep', label: 'Sweep' }, { type: 'loft', label: 'Loft' },
  '|',
  { type: 'fillet', pri: 1, label: 'Fillet' }, { type: 'chamfer', pri: 1, label: 'Chamfer' }, { type: 'shell', label: 'Shell' }, { type: 'draft', label: 'Draft' }, { type: 'rib', label: 'Rib' },
  { menu: 'Face', icon: 'moveface', items: ['move_face', 'replace_face', 'delete_face'] },
  '|',
  { type: 'hole', pri: 1, label: 'Hole' }, { type: 'thread', label: 'Thread' },
  '|',
  { menu: 'Pattern', icon: 'linpattern', items: ['linear_pattern', 'circular_pattern', 'curve_pattern', 'mirror'] },
  '|',
  { type: 'transform', pri: 1, label: 'Transform' }, { type: 'boolean', label: 'Boolean' }, { type: 'split', label: 'Split' }, { type: 'delete_body', label: 'Delete part' },
  '|',
  { menu: 'Surface', icon: 'fill', items: ['thicken', 'offset_surface', 'fill', 'boundary_surface', 'extend_surface', 'knit', 'enclose'] },
  { menu: 'Sheet metal', icon: 'sheet_metal', items: ['sheet_metal', 'sm_flange', 'sm_hem', 'sm_tab', 'sm_bend', 'sm_corner', 'sm_rip', 'sm_flat'] },
  { menu: 'Curve', icon: 'spline3d', items: ['helix', 'spline3d', 'projected_curve', 'intersection_curve', 'composite_curve', 'bridging_curve'] },
  { menu: 'Plane', icon: 'plane', items: ['plane', 'axis'] },
  { menu: 'Insert', icon: 'box', items: ['derive', 'import', 'primitive', 'text', 'wrap', 'composite_part', 'code'] },
];
// Default keys of the feature tools (all editable in the Shortcuts dialog).
const FEATURE_KEYS = { sketch: 'Shift+S', extrude: 'Shift+E', revolve: 'Shift+W', fillet: 'Shift+F', chamfer: 'Shift+C', hole: 'Shift+H', shell: 'Shift+L',
  transform: 'Shift+T', mirror: 'Shift+M', linear_pattern: 'Shift+P', circular_pattern: 'Shift+O', plane: 'Shift+A', boolean: 'Shift+B' };
const UNIT_MM = { mm: 1, cm: 10, m: 1000, in: 25.4, ft: 304.8 };
const UNIT_NAMES = { mm: 'Millimetre (mm)', cm: 'Centimetre (cm)', m: 'Metre (m)', in: 'Inch (in)', ft: 'Foot (ft)' };
const OP_FEATURES = new Set(['extrude', 'revolve', 'sweep', 'loft', 'primitive', 'code']);

class App {
  constructor() {
    this.state = null; this.defs = null;
    this.sel = [];                 // general selection: [{hit, ref}]
    this.field = null;             // active dialog selection field
    this.mode = 'model';
    this.listeners = {};
    this.queryCache = new Map();
    this.liveBusy = false; this.livePending = null;
  }

  on(evt, fn) { (this.listeners[evt] ||= []).push(fn); }
  emit(evt, data) { for (const fn of this.listeners[evt] || []) fn(data); }

  async start() {
    this.theme(localStorage.getItem('anvil-theme') || (matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light'));
    this.defs = await api.get('/api/defs');
    this.viewport = new Viewport(this, document.getElementById('gl'));
    this.tree = new Tree(this, document.getElementById('left-scroll'));
    this.dialog = new FeatureDialog(this, document.getElementById('dialog-host'));
    this.sketcher = new Sketcher(this);
    this.handles = new Handles(this);
    this.sim = new Sim(this);
    this.assembly = new Assembly(this);
    this.drawing = new Drawing(this);
    this.claude = new ClaudePanel(this, document.getElementById('right'));
    this.live = new api.Live(HEADLESS ? 'headless' : 'ui');
    // the hidden render page fetches the state when a picture is asked for (shot()); following every change would just
    // make each operation wait for a software-rendered redraw
    this.live.on('state', (m) => { if (m.source !== api.CLIENT_ID && !HEADLESS) this.refresh(m); });
    this.live.on('shot', (m) => this.shot(m));
    this.live.on('open', () => { if (this.state) this.refresh({}); });
    this.live.on('study', (m) => this.sim.onMessage(m));
    this.live.on('claude', (m) => this.claude.onMessage(m));
    this.chrome();
    await this.refresh({ first: true });
    this.viewport.fit(false);
    if (HEADLESS) document.body.classList.add('headless');
    window.addEventListener('keydown', (e) => this.key(e));
    window.app = this;
  }

  // ------------------------------------------------------------------ state
  async refresh(m = {}) {
    if (m.defs) this.defs = await api.get('/api/defs');
    const n = this.ticket();
    const st = await api.get('/api/state');
    const firstGeometry = this.state && !this.state.bodies.length && st.bodies.length;
    await this.setState(st, n);
    if (m.reload || firstGeometry) this.viewport.fit();
  }

  /** A number taken when a request is sent: states are applied in that order and older ones are dropped. */
  ticket() { return (this._seq = (this._seq || 0) + 1); }

  /** Apply a server snapshot. Calls are serialised so two updates never interleave, and a snapshot that was
   *  requested before one already applied is skipped (answers can arrive out of order). */
  setState(st, n = this.ticket()) {
    if (n < (this._newest || 0)) return this._chain || Promise.resolve();
    this._newest = n;
    this._chain = (this._chain || Promise.resolve()).then(() => (n < this._newest ? null : this._apply(st))).catch((e) => console.error(e));
    return this._chain;
  }

  async _apply(st) {
    const prev = this.state;
    this.state = st;
    // an Assembly or Drawing tab is its own workspace (tools, panel, keys): this.ws, with mode 'asm' / 'dwg'
    const kind = (st.tabs || []).find((t) => t.id === st.active)?.type;
    const mode = kind === 'assembly' ? 'asm' : kind === 'drawing' ? 'dwg' : (this.mode === 'asm' || this.mode === 'dwg' ? 'model' : this.mode);
    if (mode !== this.mode) {
      const old = this.ws;
      this.mode = mode; this.ws = mode === 'asm' ? this.assembly : mode === 'dwg' ? this.drawing : null;
      for (const b of document.getElementById('mode-tabs').children) b.classList.toggle('on', b.dataset.mode === this.mode);
      document.getElementById('mode-tabs').style.visibility = this.ws ? 'hidden' : '';
      document.body.dataset.mode = mode;
      this.sim.setActive(false); old?.setActive(false); this.ws?.setActive(true); this.clearSelection(); this.buildToolbar();
    }
    const tabChanged = prev && prev.active !== st.active;
    document.getElementById('doc-name').textContent = st.doc.name + (st.path ? '' : (st.doc.features.length ? ' (scratch)' : ''));
    this.emptyHint();
    document.title = `${st.doc.name} - Anvil`;
    document.getElementById('btn-undo').disabled = !st.can_undo && !st.edit;
    document.getElementById('btn-redo').disabled = !st.can_redo;
    await this.viewport.sync(st);
    this.planesBtn?.classList.toggle('on', this.tree.planeIds().some((id) => (st.doc.plane_vis || {})[id] !== false));
    this.tree.render();
    this.dialog.onState(st);
    this.handles.sync();
    this.sketcher.onState?.(st);
    this.sim.onState(st);
    this.assembly.onState(st);
    this.drawing.onState(st);
    this.renderTabs();
    this.scheduleThumb();
    this.pruneSelection();
    this.status();
    this.emit('state', st);
    if (((prev && !prev.bodies.length && st.bodies.length) || tabChanged) && !this.sketcher.active) this.viewport.fit(!tabChanged);
  }

  emptyHint() {
    let h = document.getElementById('empty-hint');
    const show = this.state && !this.state.doc.features.length && !this.sketcher?.active && this.mode === 'model' && !this.dialog?.active;
    if (!show) { h?.remove(); return; }
    if (h) return;
    h = el('div', { id: 'empty-hint', html: `<b>Empty document</b><span>Start with <a data-a="sketch">Sketch</a> (Shift+S), drop in a <a data-a="primitive">box or cylinder</a>, <a data-a="import">import a STEP file</a>, or <a data-a="claude">ask Claude</a> (C).</span>` });
    h.onclick = (e) => { const a = e.target.dataset?.a; if (a === 'claude') this.claude.toggle(true); else if (a) this.startFeature(a); };
    document.getElementById('view').appendChild(h);
  }

  /** One document operation; the server answers with the new state. */
  async op(name, args = {}) {
    try {
      const n = this.ticket();
      const r = await api.post('/api/op', { op: name, args, client: api.CLIENT_ID });
      await this.setState(r.state, n);
      return r;
    } catch (e) { toast(e.message, 'err'); throw e; }
  }

  /** Live parameter updates while a dialog is open: coalesced so the newest value always wins. */
  liveUpdate(id, patch, extra = {}) {
    this.livePending = { id, params: { ...(this.livePending?.id === id ? this.livePending.params : {}), ...patch }, extra: { ...(this.livePending?.extra || {}), ...extra } };
    if (!this.liveBusy) this._flushLive();
    return this.liveIdle();
  }

  async _flushLive() {
    this.liveBusy = true;
    try {
      while (this.livePending) {
        const p = this.livePending; this.livePending = null;
        try {
          const n = this.ticket();
          const r = await api.post('/api/op', { op: 'update_feature', args: { id: p.id, params: p.params, live: true, ...p.extra }, client: api.CLIENT_ID });
          if (!this.livePending) await this.setState(r.state, n);
        } catch (e) { toast(e.message, 'err'); }
      }
    } finally { this.liveBusy = false; this._liveWaiters?.splice(0).forEach((f) => f()); }
  }

  liveIdle() { return (this.liveBusy || this.livePending) ? new Promise((r) => (this._liveWaiters ||= []).push(r)) : Promise.resolve(); }

  feature(id) { return this.state.doc.features.find((f) => f.id === id); }
  body(id) { return this.state.bodies.find((b) => b.id === id); }
  def(type) { return this.defs.features[type]; }

  // ------------------------------------------------------------------ chrome
  chrome() {
    const $ = (id) => document.getElementById(id);
    $('btn-undo').innerHTML = icon('undo'); $('btn-redo').innerHTML = icon('redo');
    $('btn-undo').onclick = () => this.undo(); $('btn-redo').onclick = () => this.op('redo');
    document.querySelector('.brand').onclick = () => this.documents();
    $('btn-claude').innerHTML = icon('claude') + ' Claude';
    $('btn-claude').onclick = () => this.claude.toggle();
    $('btn-theme').onclick = () => this.theme(document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark');
    $('btn-search').onclick = () => this.palette();
    $('doc-name').onclick = (e) => this.docMenu(e.currentTarget);
    for (const b of $('mode-tabs').children) b.onclick = () => this.setMode(b.dataset.mode);
    this.registerCommands();
    this.buildToolbar();
    const vt = $('view-tools');
    const vbtn = (ic, title, fn, on) => { const b = el('button', { title, html: icon(ic), onclick: () => { const r = fn(b); if (r !== undefined) b.classList.toggle('on', r); } }); if (on) b.classList.add('on'); vt.appendChild(b); return b; };
    vbtn('fit', 'Zoom to fit (F)', () => { this.viewport.fit(); });
    vbtn('eye', 'Views: standard, named, zoom to selection', (b) => { this.viewsMenu(b); });
    this.planesBtn = vbtn('plane', 'Show / hide planes (P)', () => { this.togglePlanes(); });
    vbtn('edges', 'Display style', (b) => {
      menu(b, DISPLAY_MODES.map(([id, label]) => ({ label, icon: this.viewport.displayMode === id ? 'check' : 'blank', fn: () => this.viewport.setDisplayMode(id) })));
    });
    this.sectionBtn = vbtn('section', 'Section view (select a plane or flat face first)', () => this.toggleSection());
    window.addEventListener('resize', () => this.fitToolbar());
    window.addEventListener('dragover', (e) => { if (e.dataTransfer?.types.includes('Files')) { e.preventDefault(); e.dataTransfer.dropEffect = 'copy'; } });
    window.addEventListener('drop', (e) => { if (e.dataTransfer?.files.length) { e.preventDefault(); this.importFiles([...e.dataTransfer.files]); } });
    $('status-right').onclick = (e) => { if (e.target.closest('.unit-chip')) this.unitsMenu(e.target.closest('.unit-chip')); };
  }

  buildToolbar() {
    const tb = document.getElementById('toolbar');
    tb.innerHTML = '';
    if (this.sketcher?.active) { this.sketcher.buildToolbar(tb); this.fitToolbar(); return; }
    if (this.mode === 'sim') { this.sim.buildToolbar(tb); this.fitToolbar(); return; }
    if (this.ws) { this.ws.buildToolbar(tb); this.fitToolbar(); return; }
    const defined = (t) => !!this.def(t);
    const placed = new Set();
    let sepPending = false, any = false;
    const sep = () => { if (any && sepPending) tb.appendChild(el('div', { class: 'tb-sep' })); sepPending = false; };
    const featMenu = (types) => types.map((t) => { const d = this.def(t); return { label: t === 'import' ? 'Import a file (STEP, STL…)' : d.name, icon: d.icon || t, key: this.keys.keyOf(`feature.${t}`) || undefined, fn: () => (t === 'import' ? this.importFile() : t === 'derive' ? this.deriveDialog() : this.startFeature(t)) }; });
    for (const t of TOOLBAR) {
      if (t === '|') { sepPending = true; continue; }
      if (t.menu) {
        const items = t.items.filter(defined); items.forEach((x) => placed.add(x));
        if (!items.length) continue;
        sep();
        if (items.length === 1) { tb.appendChild(this.toolButton({ type: items[0] })); any = true; continue; }
        const b = el('button', { class: 'tool', title: items.map((x) => this.def(x).name).join(', '), html: `${icon(t.icon)}<span class="lbl lbl2">${t.menu}</span><span class="car">${icon('chevron')}</span>` });
        b.onclick = () => menu(b, featMenu(items));
        tb.appendChild(b); any = true; continue;
      }
      if (!defined(t.type)) continue;
      placed.add(t.type); sep(); tb.appendChild(this.toolButton(t)); any = true;
      // a feature definition can ask for a place in the tool row: toolbar = {after, label, key}
      for (const d of Object.values(this.defs.features)) if (d.toolbar?.after === t.type && !placed.has(d.type)) { placed.add(d.type); tb.appendChild(this.toolButton({ type: d.type, label: d.toolbar.label })); }
    }
    const rest = Object.values(this.defs.features).filter((d) => !placed.has(d.type)).map((d) => d.type);
    tb.appendChild(el('div', { class: 'tb-sep' }));
    const more = el('button', { class: 'tool', title: 'More features and your own', html: `${icon('gear')}<span class="lbl lbl2">More</span><span class="car">${icon('chevron')}</span>` });
    more.onclick = () => menu(more, featMenu(rest).concat([rest.length ? '-' : null, { label: 'Edit custom features…', icon: 'code', fn: () => this.customEditor() }]));
    tb.appendChild(more);
    this.fitToolbar();
  }

  toolButton(t) {
    const d = this.def(t.type);
    const key = this.keys.keyOf(`feature.${t.type}`);
    const b = el('button', { class: 'tool' + (t.primary ? ' primary' : ''), title: `${d.name}${key ? ` (${key})` : ''}\n${d.description || ''}`,
      html: icon(d.icon || t.type) + (t.label ? `<span class="lbl${t.pri || t.primary ? '' : ' lbl2'}">${t.label}</span>` : ''), onclick: () => this.startFeature(t.type) });
    b.dataset.type = t.type;
    return b;
  }

  // ------------------------------------------------------------------ tabs (Part Studios and Assemblies)
  renderTabs() {
    const st = this.state; const host = document.getElementById('tabs'); if (!host || !st.tabs) return;
    host.innerHTML = '';
    const add = el('button', { class: 'tab-add', title: 'New tab', html: icon('plus') });
    add.onclick = () => menu(add, [
      { label: 'New Part Studio', icon: 'part', fn: () => this.tabOp('add_tab', { type: 'partstudio' }) },
      { label: 'New Assembly', icon: 'assembly', fn: () => this.tabOp('add_tab', { type: 'assembly' }) },
      { label: 'New Drawing', icon: 'drawing', fn: () => this.tabOp('add_tab', { type: 'drawing' }) }]);
    host.appendChild(add);
    for (const t of st.tabs) {
      const TT = { assembly: ['Assembly', 'assembly'], drawing: ['Drawing', 'drawing'], partstudio: ['Part Studio', 'part'] }[t.type] || ['Tab', 'part'];
      const b = el('button', { class: 'tab' + (t.id === st.active ? ' on' : ''), title: TT[0], html: `${icon(TT[1])}<span>${esc(t.name)}</span>` });
      b.onclick = () => { if (t.id !== st.active) this.tabOp('activate_tab', { id: t.id }); };
      b.ondblclick = () => this.renameTab(t);
      b.oncontextmenu = (e) => { e.preventDefault(); menu({ x: e.clientX, y: e.clientY }, [
        { label: 'Rename', icon: 'rename', fn: () => this.renameTab(t) },
        { label: 'Duplicate', icon: 'plus', fn: () => this.tabOp('duplicate_tab', { id: t.id }) },
        '-',
        { label: 'Delete', icon: 'delete', danger: true, fn: () => this.tabOp('delete_tab', { id: t.id }) }]); };
      host.appendChild(b);
    }
  }

  async tabOp(name, args) {
    if (this.sketcher.active) await this.sketcher.finish();
    if (this.dialog.active) await this.dialog.accept();
    if (this.sketcher.active || this.dialog.active) { toast('Finish the open feature first'); return; }
    if (this.mode === 'sim') this.setMode('model');
    this.clearSelection();
    return this.op(name, args);
  }

  async renameTab(t) {
    const v = await promptModal('Rename tab', [{ id: 'name', label: 'Name', value: t.name }], 'Rename');
    if (v && v.name.trim() && v.name.trim() !== t.name) this.op('rename_tab', { id: t.id, name: v.name.trim() });
  }

  /** Hide every construction plane if any is showing, otherwise show them all (kept in the document). */
  togglePlanes(show) {
    const ids = this.tree.planeIds(); const pv = this.state.doc.plane_vis || {};
    const visible = show ?? !ids.some((id) => pv[id] !== false);
    return this.op('set_plane_visible', { ids, visible });
  }

  /** Labels give way as the window narrows: first the less used tools lose theirs, then all but Sketch. */
  fitToolbar() {
    const tb = document.getElementById('toolbar'); tb.classList.remove('compact', 'compact1');
    if (tb.scrollWidth > tb.clientWidth + 2) tb.classList.add('compact1');
    if (tb.scrollWidth > tb.clientWidth + 2) tb.classList.add('compact');
  }

  theme(t) {
    document.documentElement.dataset.theme = t; localStorage.setItem('anvil-theme', t);
    const b = document.getElementById('btn-theme'); if (b) b.innerHTML = icon(t === 'dark' ? 'sun' : 'moon');
    if (this.viewport && this.state) { for (const bv of this.viewport.bodies.values()) bv.rev = null; this.viewport.sync(this.state); }
  }

  setMode(mode) {
    if (this.sketcher.active || this.dialog.active) { toast('Finish the open feature first'); return; }
    if (this.ws) return;
    this.mode = mode;
    for (const b of document.getElementById('mode-tabs').children) b.classList.toggle('on', b.dataset.mode === mode);
    this.buildToolbar(); this.tree.render(); this.sim.setActive(mode === 'sim');
    this.clearSelection();
  }

  status() {
    const st = this.state; if (!st) return;
    const errs = Object.entries(st.results).filter(([id, r]) => r.status === 'error' && !(st.edit?.fid === id && r.info?.incomplete)).length;
    const left = document.getElementById('status-left');
    if (st.drawing) {
      const sh = st.drawing.sheets || []; const nv = sh.reduce((n, x) => n + (x.views || []).length, 0);
      left.textContent = `${sh.length} sheet${sh.length === 1 ? '' : 's'} · ${nv} view${nv === 1 ? '' : 's'}`;
    } else if (st.assembly) {
      const ni = (st.assembly.instances || []).length, nm = (st.assembly.mates || []).length;
      left.textContent = `${ni} instance${ni === 1 ? '' : 's'} · ${nm} mate${nm === 1 ? '' : 's'}`;
    } else left.innerHTML = `${st.bodies.length} part${st.bodies.length === 1 ? '' : 's'} · ${st.doc.features.length} features · rebuilt in ${st.regen_ms < 10 ? st.regen_ms.toFixed(1) : Math.round(st.regen_ms)} ms` +
      (errs ? ` · <span style="color:var(--err)">${errs} error${errs > 1 ? 's' : ''}</span>` : '');
    document.getElementById('status-right').innerHTML = `<span class="path">${esc(st.path ? st.path.replace(/^\/home\/[^/]+/, '~') : 'not saved yet')}</span><button class="unit-chip" title="Document units (numbers typed without a unit)">${st.units || 'mm'}</button>`;
  }

  // ------------------------------------------------------------------ selection
  /** Which kind a hit counts as in the current context (null = not selectable). */
  pickKind(hit, allow) {
    if (this.sketcher.active) return this.sketcher.pickKind(hit);
    if (!allow) return hit.kind;
    const k = hit.kind;
    if (allow.includes(k)) return k;
    // clicking geometry selects its part only where parts are all the box takes (otherwise use the Parts list)
    if ((k === 'face' || k === 'edge' || k === 'vertex') && allow.includes('body') && !allow.some((a) => a === 'face' || a === 'edge' || a === 'vertex')) return 'body';
    if ((k === 'region' || k === 'skedge' || k === 'skpoint') && allow.includes('sketch') && k !== 'skpoint') return 'sketch';
    if (k === 'region' && allow.includes('plane')) return 'plane';
    return null;
  }

  refFromHit(hit, kind) {
    kind = kind || hit.kind;
    const bv = hit.body ? this.viewport.bodies.get(hit.body) : null;
    if (kind === 'body') return { t: 'body', id: hit.body ?? hit.id };
    if (kind === 'face') { const m = bv.header.faces[hit.index]; const sig = { type: m.type, area: m.area, c: m.c }; if (m.n) sig.n = m.n; if (m.r) sig.r = m.r; return { t: 'face', body: hit.body, name: m.name, sig }; }
    if (kind === 'edge') { const m = bv.header.edges[hit.index]; const sig = { type: m.type, len: m.len, c: m.c }; if (m.r) sig.r = m.r; return { t: 'edge', body: hit.body, faces: m.faces, sig }; }
    if (kind === 'vertex') { const v = bv.arrays.vertices; const p = [v[hit.index * 3], v[hit.index * 3 + 1], v[hit.index * 3 + 2]].map((x) => +x.toFixed(5)); return { t: 'vertex', body: hit.body, p }; }
    if (kind === 'region') return { t: 'region', sketch: hit.sketch, key: hit.key, c: hit.c };
    if (kind === 'sketch') return { t: 'sketch', id: hit.sketch ?? hit.id };
    if (kind === 'skpoint') return { t: 'skpoint', sketch: hit.sketch, id: hit.id };
    if (kind === 'skedge') return { t: 'skedge', sketch: hit.sketch, id: hit.id };
    if (kind === 'plane') return { t: 'plane', id: hit.id ?? hit.sketch };
    if (kind === 'axis') return { t: 'axis', id: hit.id };
    return null;
  }

  /** The entity a stored reference points at in the current model (for highlighting). */
  hitFromRef(ref) {
    const near = (items, c, key = 'c') => { let best = -1, bd = 1e18; items.forEach(([i, m]) => { const p = m[key] || m; const d = c ? Math.hypot(p[0] - c[0], p[1] - c[1], p[2] - c[2]) : 0; if (d < bd) { bd = d; best = i; } }); return best; };
    const t = ref.t;
    if (t === 'body') return { kind: 'body', id: ref.id };
    if (t === 'face' || t === 'edge' || t === 'vertex') {
      const bvs = this.viewport.bodies.has(ref.body) ? [this.viewport.bodies.get(ref.body)] : [...this.viewport.bodies.values()];
      for (const bv of bvs) {
        if (t === 'face') {
          let c = bv.header.faces.map((m, i) => [i, m]).filter(([, m]) => m.name === ref.name);
          if (!c.length && bvs.length === 1) c = bv.header.faces.map((m, i) => [i, m]);
          const i = near(c, ref.sig?.c); if (i >= 0) return { kind: 'face', body: bv.id, index: i };
        } else if (t === 'edge') {
          const want = JSON.stringify(ref.faces || []);
          let c = bv.header.edges.map((m, i) => [i, m]).filter(([, m]) => JSON.stringify(m.faces) === want);
          if (!c.length && bvs.length === 1) c = bv.header.edges.map((m, i) => [i, m]);
          const i = near(c, ref.sig?.c); if (i >= 0) return { kind: 'edge', body: bv.id, index: i };
        } else {
          const v = bv.arrays.vertices; const c = []; for (let i = 0; i < v.length / 3; i++) c.push([i, [v[i * 3], v[i * 3 + 1], v[i * 3 + 2]]]);
          const i = near(c, ref.p, null); if (i >= 0) return { kind: 'vertex', body: bv.id, index: i };
        }
      }
      return null;
    }
    if (t === 'region') return { kind: 'region', sketch: ref.sketch, key: ref.key };
    if (t === 'sketch') return { kind: 'sketch', id: ref.id };
    if (t === 'skpoint') return { kind: 'skpoint', sketch: ref.sketch, id: ref.id };
    if (t === 'skedge') return { kind: 'skedge', sketch: ref.sketch, id: ref.id };
    if (t === 'plane') return this.state.sketches[ref.id] ? { kind: 'sketch', id: ref.id } : { kind: 'plane', id: ref.id };
    if (t === 'axis') return { kind: 'axis', id: ref.id };
    return null;
  }

  /** Hits for a list of refs, including semantic queries (resolved by the server, cached per state). */
  async hitsFromRefs(refs) {
    const out = [];
    for (const r of refs || []) {
      if (r.t === 'q') {
        const key = this.state.rev + JSON.stringify(r);
        if (!this.queryCache.has(key)) {
          if (this.queryCache.size > 200) this.queryCache.clear();
          this.queryCache.set(key, api.post('/api/query', { q: r }).then((x) => x.results.map((h) => (h.kind === 'body' ? { kind: 'body', id: h.id } : { kind: h.kind, body: h.body, index: h.index }))).catch(() => []));
        }
        out.push(...await this.queryCache.get(key));
      } else { const h = this.hitFromRef(r); if (h) out.push(h); }
    }
    return out;
  }

  refLabel(ref) {
    const bn = (id) => this.body(id)?.name || id; const fn = (id) => this.feature(id)?.name || id;
    switch (ref.t) {
      case 'face': return `${cap(ref.sig?.type || 'face')}${ref.sig?.type === 'plane' ? '' : ' face'} of ${bn(ref.body)}`.replace(/^Plane of/, 'Face of');
      case 'edge': return `Edge of ${bn(ref.body)}`;
      case 'vertex': return `Vertex of ${bn(ref.body)}`;
      case 'body': return bn(ref.id);
      case 'region': return `Region of ${fn(ref.sketch)}`;
      case 'sketch': return fn(ref.id);
      case 'skpoint': return `Point of ${fn(ref.sketch)}`;
      case 'skedge': return `Curve of ${fn(ref.sketch)}`;
      case 'plane': return ({ top: 'Top plane', front: 'Front plane', right: 'Right plane' })[ref.id] || fn(ref.id);
      case 'axis': return ({ x: 'X axis', y: 'Y axis', z: 'Z axis' })[ref.id] || fn(ref.id);
      case 'q': return 'Query: ' + Object.entries(ref).filter(([k]) => k !== 't').map(([k, v]) => `${k}=${typeof v === 'object' ? JSON.stringify(v) : v}`).join(' ');
      default: return ref.t;
    }
  }

  // dragging things in the viewport (parts in an assembly)
  dragStart(hit, e, p) { return this.ws && !this.field ? !!this.ws.dragStart?.(hit, e, p) : false; }
  dragMove(e, p) { this.ws?.dragMove?.(e, p); }
  dragEnd(e, p) { this.ws?.dragEnd?.(e, p); }

  onPick(hit, e) {
    closeMenus();
    if (this.sketcher.active) return;                       // the sketcher handles its own clicks
    if (this.sim.onPick?.(hit, e)) return;
    if (this.ws?.onPick?.(hit, e)) return;
    if (this.field) { if (hit) this.field.toggle(hit); return; }
    if (!hit) { if (!e.shiftKey && !e.ctrlKey) this.clearSelection(); return; }
    const ref = this.refFromHit(hit); if (!ref) return;
    const key = JSON.stringify(ref); const i = this.sel.findIndex((s) => JSON.stringify(s.ref) === key);
    if (i >= 0) this.sel.splice(i, 1); else this.sel.push({ hit, ref });
    this.selectionChanged();
  }

  onDblClick(hit, e) {
    if (this.ws) { this.ws.onDblClick?.(hit, e); return; }
    if (this.sketcher.active || this.dialog.active || !hit) return;
    // double-click geometry: edit the feature that made it
    let fid = null;
    if (hit.kind === 'face') fid = this.viewport.bodies.get(hit.body)?.header.faces[hit.index]?.name.split('/')[0];
    if (hit.sketch) fid = hit.sketch;
    if (fid && this.feature(fid)) this.editFeature(fid);
  }

  onHover(hit) {
    const hud = document.getElementById('hud');
    if (!hit || this.sketcher.active) { hud.textContent = ''; return; }
    let t = '';
    if (hit.kind === 'face') { const m = this.viewport.bodies.get(hit.body)?.header.faces[hit.index]; if (m) { const u = this.state.units || 'mm'; t = `${cap(m.type)} face · ${fmt(m.area / UNIT_MM[u] ** 2)} ${u}²${m.r ? ` · R ${this.fmtLen(m.r, false)}` : ''} · ${this.featureOfName(m.name)}`; } }
    else if (hit.kind === 'edge') { const m = this.viewport.bodies.get(hit.body)?.header.edges[hit.index]; if (m) t = `${cap(m.type)} edge · ${this.fmtLen(m.len)}${m.r ? ` · R ${this.fmtLen(m.r, false)}` : ''}`; }
    else if (hit.kind === 'vertex') { const v = this.viewport.bodies.get(hit.body)?.arrays.vertices; if (v) t = `Vertex (${[0, 1, 2].map((i) => this.fmtLen(v[hit.index * 3 + i], false)).join(', ')})`; }
    else if (hit.kind === 'region') t = `Region of ${this.feature(hit.sketch)?.name}`;
    else if (hit.kind === 'plane') t = this.refLabel({ t: 'plane', id: hit.id });
    else if (hit.kind === 'axis') t = this.refLabel({ t: 'axis', id: hit.id });
    else if (hit.sketch) t = this.feature(hit.sketch)?.name || '';
    hud.textContent = t;
  }

  featureOfName(name) { const f = this.feature((name || '').split('/')[0]); return f ? f.name : ''; }

  onContext(hit, e) {
    if (this.ws?.onContext?.(hit, e)) return;
    if (this.sketcher.active) { this.sketcher.contextMenu?.(hit, e); return; }
    const items = [];
    if (hit?.body) {
      const b = this.body(hit.body);
      items.push({ head: b?.name || hit.body });
      if (hit.kind === 'face' && this.viewport.bodies.get(hit.body).header.faces[hit.index].type === 'plane') {
        items.push({ label: 'Sketch on this face', icon: 'sketch', fn: () => this.startFeature('sketch', { plane: [this.refFromHit(hit)] }) });
        items.push({ label: 'View normal to', icon: 'fit', fn: () => this.viewport.setView({ dir: this.viewport.bodies.get(hit.body).header.faces[hit.index].n }) });
        const sm = b?.tags?.sheetmetal || b?.tags?.sm_flat;          // a sheet-metal part exports its flat pattern
        items.push({ label: sm ? 'Export flat pattern as DXF' : 'Export face as DXF', icon: 'export', fn: async () => { try { const r = await api.post('/api/export', { format: 'dxf', ref: this.refFromHit(hit) }); toast(`Exported to ${r.path.replace(/^\/home\/[^/]+/, '~')}`, 'ok'); } catch (e) { toast(e.message, 'err'); } } });
      }
      items.push(...this.tree.partMenu(hit.body));
    } else if (hit?.sketch) {
      items.push({ label: `Edit ${this.feature(hit.sketch)?.name}`, icon: 'sketch', fn: () => this.editFeature(hit.sketch) });
    } else if (hit?.kind === 'plane') {
      items.push({ label: 'Sketch on this plane', icon: 'sketch', fn: () => this.startFeature('sketch', { plane: [{ t: 'plane', id: hit.id }] }) });
      items.push({ label: 'View normal to', icon: 'fit', fn: () => this.viewport.lookAtPlane(this.viewport.planeViews.get(hit.id).plane) });
      items.push({ label: 'Hide this plane', icon: 'eyeoff', fn: () => this.op('set_plane_visible', { id: hit.id, visible: false }) });
    }
    if (items.length) items.push('-');
    items.push({ label: 'Zoom to fit', icon: 'fit', key: 'F', fn: () => this.viewport.fit() });
    items.push({ label: 'Isometric view', icon: 'box', key: 'Shift+7', fn: () => this.viewport.setView('iso') });
    { const pv = this.state.doc.plane_vis || {}; const on = this.tree.planeIds().some((id) => pv[id] !== false); items.push({ label: on ? 'Hide all planes' : 'Show all planes', icon: on ? 'eyeoff' : 'eye', key: 'P', fn: () => this.togglePlanes() }); }
    if (this.state.bodies.some((b) => b.visible === false)) items.push({ label: 'Show all parts', icon: 'eye', fn: () => this.showAll() });
    menu({ x: e.clientX, y: e.clientY }, items);
  }

  async showAll() { for (const b of this.state.bodies.filter((x) => x.visible === false)) await this.op('set_body', { id: b.id, visible: true, quiet: true }); }

  clearSelection() { this.sel = []; this.selectionChanged(); }

  pruneSelection() {
    if (!this.sel.length) return;
    this.sel = this.sel.map((s) => ({ ref: s.ref, hit: this.hitFromRef(s.ref) })).filter((s) => s.hit);
    this.selectionChanged(true);
  }

  selectionChanged(quiet) {
    if (!this.field) this.viewport.setSelected(this.sel.map((s) => s.hit));
    this.tree.markSelection();
    this.measure();
    if (!quiet) this.emit('selection', this.sel);
  }

  async measure() {
    const out = document.getElementById('status-measure');
    const items = this.field ? [] : this.sel.filter((s) => ['face', 'edge', 'vertex', 'body', 'skpoint', 'skedge'].includes(s.ref.t));
    if (!items.length) { out.innerHTML = ''; return; }
    const seq = (this._mseq = (this._mseq || 0) + 1);
    try {
      const m = await api.post('/api/measure', { refs: items.map((s) => s.ref) });
      if (seq !== this._mseq) return;
      const U = this.state.units || 'mm', uf = UNIT_MM[U];
      const parts = []; const add = (k, v, u = 'mm') => {          // lengths, areas and volumes are shown in the document's unit
        const pw = { mm: 1, 'mm²': 2, 'mm³': 3 }[u] || 0;
        parts.push(`<span class="m"><span class="k">${k}</span><b>${fmt(pw ? v / uf ** pw : v)}</b> ${pw ? U + ['', '', '²', '³'][pw] : u}</span>`);
      };
      if (m.items.length === 1) {
        const i = m.items[0];
        if (i.length !== undefined) add('Length', i.length);
        if (i.diameter !== undefined) { add('Ø', i.diameter); add('R', i.radius); }
        if (i.kind === 'face') add('Area', i.area, 'mm²');
        if (i.kind === 'part') { add('Volume', i.volume, 'mm³'); add('Area', i.area, 'mm²'); }
        if (i.point) parts.push(`<span class="m"><span class="k">XYZ</span><b>${i.point.map((x) => fmt(x / uf)).join(', ')}</b></span>`);
      } else {
        if (m.distance !== undefined) add('Distance', m.distance);
        if (m.delta && m.distance > 1e-9) parts.push(`<span class="m"><span class="k">ΔXYZ</span><b>${m.delta.map((x) => fmt(Math.abs(x) / uf)).join(', ')}</b></span>`);
        if (m.center_distance !== undefined) add('Centres', m.center_distance);
        if (m.angle !== undefined) add('Angle', m.angle, '°');
        if (m.total_length) add('Total length', m.total_length);
        if (m.total_area) add('Total area', m.total_area, 'mm²');
      }
      out.innerHTML = parts.join('');
    } catch { out.innerHTML = ''; }
  }

  // ------------------------------------------------------------------ features
  async startFeature(type, preset = {}) {
    if (this.sketcher.active) { toast('Finish the sketch first'); return; }
    if (this.dialog.active) await this.dialog.accept();
    if (this.mode !== 'model') this.setMode('model');
    const d = this.def(type); if (!d) return;
    const params = { ...preset };
    // use what is already selected for the first selection boxes it fits
    let pool = this.sel.map((s) => s).filter(Boolean);
    const flat = flatParams(d.params);
    for (const spec of flat.filter((s) => s.kind === 'ref')) {
      if (params[spec.id]) continue;
      const take = [];
      pool = pool.filter((s) => {
        if (spec.max && take.length >= spec.max) return true;
        const k = this.pickKind(s.hit, spec.kinds);
        if (!k) return true;
        take.push(this.refFromHit(s.hit, k)); return false;
      });
      if (take.length) params[spec.id] = take;
    }
    if (OP_FEATURES.has(type) && !('op' in params)) params.op = this.state.bodies.some((b) => b.kind === 'solid' && !b.tags?.hardware) ? 'add' : 'new';
    this.sel = []; this.viewport.setSelected([]);
    if (type === 'sketch') {
      if (!params.plane?.length) { this.dialog.pickPlane((ref) => this.startFeature('sketch', { plane: [ref] })); return; }
      const r = await this.op('begin_edit', { type, params });
      await this.sketcher.enter(r.id, true);
      return;
    }
    if (type === 'import' && !params.path) { this.importFile(); return; }
    const r = await this.op('begin_edit', { type, params });
    this.dialog.open(r.id, true);
  }

  async editFeature(fid) {
    if (this.sketcher.active) { toast('Finish the sketch first'); return; }
    if (this.dialog.active) await this.dialog.accept();
    const f = this.feature(fid); if (!f) return;
    this.sel = []; this.viewport.setSelected([]);
    await this.op('begin_edit', { id: fid });
    if (f.type === 'sketch') await this.sketcher.enter(fid, false); else this.dialog.open(fid, false);
  }

  async undo() {
    if (this.sketcher.active) { this.sketcher.undo(); return; }
    if (this.dialog.active) { await this.dialog.cancel(); return; }
    await this.op('undo');
  }

  /** Pick a CAD file and bring it in (asNew: into a new document named after the file). */
  importFile(asNew = false) {
    const inp = el('input', { type: 'file', accept: '.step,.stp,.iges,.igs,.brep,.brp,.stl', multiple: true });
    inp.onchange = () => this.importFiles([...inp.files], asNew);
    inp.click();
  }

  async importFiles(files, asNew = false) {
    files = files.filter((f) => /\.(step|stp|iges|igs|brep|brp|stl)$/i.test(f.name));
    if (!files.length) { toast('Anvil imports STEP, IGES, BREP and STL files', 'err'); return; }
    if (this.sketcher.active || this.dialog.active) { toast('Finish the open feature first'); return; }
    if (this.mode !== 'model') { toast('Open a Part Studio tab to import into'); return; }
    if (asNew) { const r = await api.post('/api/file', { action: 'new', name: files[0].name.replace(/\.[^.]+$/, '') }); await this.setState(r.state); }
    for (const f of files) {
      toast(`Importing ${f.name}…`);
      const r = await fetch(`/api/import?name=${encodeURIComponent(f.name)}`, { method: 'POST', body: await f.arrayBuffer() });
      const j = await r.json(); if (!r.ok) { toast(j.detail || `Could not import ${f.name}`, 'err'); continue; }
      await this.setState(j.state); toast(`Imported ${f.name}`, 'ok');
    }
    this.viewport.fit();
  }

  /** Section view on / off.  Starts on the selected plane or flat face, else across the middle of the model. */
  toggleSection() {
    if (this.viewport.section) { this.viewport.setSection(null); document.getElementById('section-panel')?.remove(); return false; }
    const s = this.sel.find((x) => x.ref.t === 'plane' || (x.ref.t === 'face' && x.ref.sig?.type === 'plane'));
    const b = this.viewport.bounds(); const c = b.isEmpty() ? [0, 0, 0] : b.getCenter(new (b.min.constructor)()).toArray();
    let plane;
    if (s?.ref.t === 'plane') { const p = this.viewport.planeViews.get(s.ref.id)?.plane; plane = p && { origin: p.origin, normal: p.normal }; }
    else if (s) { plane = { origin: s.ref.sig.c, normal: s.ref.sig.n }; }
    else plane = { origin: c, normal: [0, -1, 0] };
    if (!plane) return false;
    this.clearSelection(); this.sectionPanel({ origin: [...plane.origin], normal: [...plane.normal] }); return true;
  }

  /** The little panel that steers the section: axis, flip, and how far along its normal the cut sits. */
  sectionPanel(base) {
    document.getElementById('section-panel')?.remove();
    const vp = this.viewport; let normal = base.normal, origin = base.origin, off = 0;
    const span = () => {                                   // how far the model reaches each way from the cut's base point
      const bb = vp.bounds(); if (bb.isEmpty()) return [-50, 50];
      let lo = Infinity, hi = -Infinity;
      for (let i = 0; i < 8; i++) { const p = [i & 1 ? bb.max.x : bb.min.x, i & 2 ? bb.max.y : bb.min.y, i & 4 ? bb.max.z : bb.min.z]; const d = (p[0] - origin[0]) * normal[0] + (p[1] - origin[1]) * normal[1] + (p[2] - origin[2]) * normal[2]; lo = Math.min(lo, d); hi = Math.max(hi, d); }
      return [lo, hi];
    };
    const apply = () => vp.setSection({ origin: origin.map((x, i) => x + normal[i] * off), normal });
    const u = () => UNIT_MM[this.state.units || 'mm'];
    const range = el('input', { type: 'range', step: 'any' }); const num = el('input', { type: 'text', class: 'expr', spellcheck: false, title: `Offset (${this.state.units || 'mm'})` });
    const sync = () => { const [lo, hi] = span(); range.min = lo; range.max = hi; range.value = off; num.value = fmt(off / u()); };
    range.oninput = () => { off = +range.value; num.value = fmt(off / u()); apply(); };
    num.onkeydown = (e) => { e.stopPropagation(); if (e.key === 'Enter') num.blur(); };
    num.onchange = () => { const v = parseFloat(num.value); if (!Number.isNaN(v)) { off = v * u(); range.value = off; apply(); } };
    const axis = (label, n) => el('button', { text: label, title: `Cut across ${label}`, onclick: () => { const bb = vp.bounds(); origin = bb.isEmpty() ? [0, 0, 0] : bb.getCenter(new (bb.min.constructor)()).toArray(); normal = n; off = 0; sync(); apply(); } });
    const panel = el('div', { id: 'section-panel' }, [el('b', { text: 'Section' }),
      el('div', { class: 'seg' }, [axis('X', [-1, 0, 0]), axis('Y', [0, -1, 0]), axis('Z', [0, 0, -1])]),
      el('button', { class: 'btn sm', text: 'Flip', onclick: () => { normal = normal.map((x) => -x); off = -off; sync(); apply(); } }),
      range, num,
      el('button', { class: 'btn sm', html: icon('x'), title: 'Close the section view', onclick: () => { this.sectionBtn.classList.remove('on'); this.toggleSection(); } })]);
    document.getElementById('view').appendChild(panel);
    sync(); apply();
  }

  // ------------------------------------------------------------------ named views
  viewsMenu(anchor) {
    const vp = this.viewport; const views = this.state.doc.views || {};
    const std = [['Isometric', 'iso'], ['Front', 'front'], ['Back', 'back'], ['Left', 'left'], ['Right', 'right'], ['Top', 'top'], ['Bottom', 'bottom']];
    const items = std.map(([label, v]) => ({ label, icon: 'box', key: this.keys.keyOf(`view.${v}`) || undefined, fn: () => vp.setView(v) }));
    items.push('-', { label: 'Zoom to fit', icon: 'fit', key: this.keys.keyOf('fit'), fn: () => vp.fit() }, { label: 'Zoom to selection', icon: 'fit', key: this.keys.keyOf('fit.selection') || undefined, fn: () => this.zoomToSelection() });
    const names = Object.keys(views);
    if (names.length) items.push('-', { head: 'Named views' });
    for (const n of names) items.push({ label: n, icon: 'eye', fn: () => vp._animateTo({ yaw: views[n].yaw, pitch: views[n].pitch, zoom: views[n].zoom, target: new vp.target.constructor(...views[n].target) }) });
    items.push('-', { label: 'Save this view…', icon: 'plus', fn: async () => { const v = await promptModal('Save this view', [{ id: 'name', label: 'Name', value: `View ${names.length + 1}` }], 'Save'); if (v?.name.trim()) this.op('set_view', { name: v.name.trim(), view: { yaw: vp.yaw, pitch: vp.pitch, zoom: vp.zoom, target: vp.target.toArray() } }); } });
    for (const n of names) items.push({ label: `Delete "${n}"`, icon: 'delete', danger: true, fn: () => this.op('set_view', { name: n, view: null }) });
    menu(anchor, items);
  }

  /** Fit the view to what is selected (or under the cursor). */
  zoomToSelection() {
    const vp = this.viewport; const box = new (vp.bounds().constructor)(); const V = vp.target.constructor;
    for (const s of this.hoverOrSelection()) {
      const h = s.hit; const bv = vp.bodies.get(h.body ?? h.id);
      if (!bv) continue;
      if (h.kind === 'face') { const [st, n] = bv.header.face_ranges[h.index]; const P = bv.arrays.positions, I = bv.arrays.indices; for (let t = st * 3; t < (st + n) * 3; t++) box.expandByPoint(new V().fromArray(P, I[t] * 3).applyMatrix4(bv.M)); }
      else if (h.kind === 'edge') { const [st, n] = bv.header.edge_ranges[h.index]; const E = bv.arrays.edge_positions; for (let k = st * 6; k < (st + n) * 6; k += 3) box.expandByPoint(new V().fromArray(E, k).applyMatrix4(bv.M)); }
      else { const bb = bv.header.bbox; box.union(new (box.constructor)(new V(...bb[0]), new V(...bb[1])).applyMatrix4(bv.M)); }
    }
    if (box.isEmpty()) { vp.fit(); return; }
    const c = box.getCenter(new V()); const r = Math.max(box.getSize(new V()).length() / 2, 0.5);
    vp._animateTo({ target: c, zoom: Math.min(vp.w, vp.h) / (2 * r * 1.3) });
  }

  // ------------------------------------------------------------------ menus
  docMenu(anchor) {
    const exp = (fmtName) => ({ label: fmtName.toUpperCase(), fn: () => this.exportModel(fmtName) });
    const u = this.state.units || 'mm';
    menu(anchor, [
      { label: 'Documents…', icon: 'folder', key: this.keys.keyOf('documents'), fn: () => this.documents() },
      { label: 'New document…', icon: 'plus', fn: () => this.newDoc() },
      { label: 'Rename…', icon: 'rename', fn: async () => { const v = await promptModal('Rename document', [{ id: 'name', label: 'Name', value: this.state.doc.name }]); if (v) this.op('rename', { name: v.name }); } },
      { label: `Units: ${UNIT_NAMES[u]}`, icon: 'measure', fn: () => this.unitsMenu(anchor) },
      '-',
      { label: 'Save a version…', icon: 'save', fn: async () => { const v = await promptModal('Save a version', [{ id: 'label', label: 'Version name', value: '' }], 'Save'); if (v) { await this.op('save_version', { label: v.label || 'version' }); toast('Version saved', 'ok'); } } },
      { label: 'Versions…', icon: 'history', fn: () => this.versions() },
      '-',
      { head: 'Export all visible parts' }, exp('step'), exp('stl'), exp('3mf'),
      '-',
      { label: 'Import a file (STEP, IGES, STL)…', icon: 'import', fn: () => this.importFile() },
      { label: 'Derive parts from another Part Studio…', icon: 'derive', fn: () => this.deriveDialog() },
      { label: 'Custom features (Python)…', icon: 'code', fn: () => this.customEditor() },
      { label: 'Shortcuts…', icon: 'info', key: this.keys.keyOf('shortcuts'), fn: () => this.help() },
    ]);
  }

  unitsMenu(anchor) {
    const u = this.state.units || 'mm';
    menu(anchor, [{ head: 'Numbers typed without a unit are read as' }].concat(Object.keys(UNIT_MM).map((k) => ({ label: UNIT_NAMES[k], icon: k === u ? 'check' : 'blank',
      fn: async () => { if (k !== u) { await this.op('set_units', { units: k }); toast(`Units: ${UNIT_NAMES[k]}. Existing dimensions keep their size.`, 'ok'); } } }))));
  }

  /** A length in millimetres as text in the document's unit. */
  fmtLen(mm, withUnit = true) { const u = this.state?.units || 'mm'; return `${fmt(mm / UNIT_MM[u])}${withUnit ? ' ' + u : ''}`; }

  // ------------------------------------------------------------------ documents page
  async documents() {
    if (document.querySelector('.docs-page')) return;
    let d = await api.get('/api/docs');
    modal('Documents', (body, close, foot) => {
      body.classList.add('docs-page');
      const search = el('input', { type: 'text', class: 'sc-filter', placeholder: 'Search documents…', spellcheck: false, style: 'flex:1' });
      search.onkeydown = (e) => e.stopPropagation();
      const bar = el('div', { class: 'docs-bar' }, [search,
        el('button', { class: 'btn primary', text: 'New document', onclick: async () => { close(); await this.newDoc(); } }),
        el('button', { class: 'btn', text: 'Import a CAD file…', title: 'Open a STEP / IGES / STL file as a new document', onclick: () => { close(); this.importFile(true); } })]);
      body.appendChild(bar);
      const grid = el('div', { class: 'docs-grid' }); body.appendChild(grid);
      const open = async (doc) => { close(); const r = await api.post('/api/file', { action: 'open', path: doc.path }); await this.setState(r.state); this.viewport.setView('iso', false); this.viewport.fit(false); };
      const manage = async (action, doc, extra = {}) => {
        try { const r = await api.post('/api/docs/manage', { action, path: doc.path, ...extra }); d = r; if (r.state) await this.setState(r.state); draw(); } catch (e) { toast(e.message, 'err'); }
      };
      const draw = () => {
        const q = search.value.trim().toLowerCase(); grid.innerHTML = '';
        const docs = d.docs.filter((x) => !q || x.name.toLowerCase().includes(q));
        if (!docs.length) grid.appendChild(el('div', { class: 'empty', text: q ? 'Nothing matches.' : `No documents yet. They are kept in ${d.dir}.` }));
        for (const doc of docs) {
          const cur = doc.path === d.current;
          const meta = [new Date(doc.mtime * 1000).toLocaleString([], { dateStyle: 'medium', timeStyle: 'short' }), doc.units || 'mm',
            `${doc.studios || 1} Part Studio${(doc.studios || 1) > 1 ? 's' : ''}${doc.assemblies ? `, ${doc.assemblies} Assembl${doc.assemblies > 1 ? 'ies' : 'y'}` : ''}`].join(' · ');
          const card = el('div', { class: 'doc-card' + (cur ? ' cur' : ''), title: doc.path }, [
            el('div', { class: 'thumb', html: doc.thumb ? `<img src="${doc.thumb}" alt="">` : icon('part') }),
            el('div', { class: 'dn' }, [el('b', { text: doc.name }), cur ? el('span', { class: 'badge', text: 'open' }) : null].filter(Boolean)),
            el('div', { class: 'dm', text: meta })]);
          const more = el('button', { class: 'more', html: icon('dots'), title: 'Rename, duplicate, delete' });
          const items = [
            { label: 'Open', icon: 'folder', fn: () => open(doc) },
            { label: 'Rename…', icon: 'rename', fn: async () => { const v = await promptModal('Rename document', [{ id: 'name', label: 'Name', value: doc.name }], 'Rename'); if (v?.name.trim()) manage('rename', doc, { name: v.name.trim() }); } },
            { label: 'Duplicate', icon: 'plus', fn: () => manage('duplicate', doc) },
            '-',
            { label: 'Delete', icon: 'delete', danger: true, fn: async () => { const v = await promptModal(`Delete "${doc.name}"?`, [], 'Delete'); if (v) { await manage('delete', doc); toast(`Moved to ${d.dir}/.trash`, 'ok'); } } }];
          more.onclick = (e) => { e.stopPropagation(); menu(more, items); };
          card.appendChild(more);
          card.onclick = () => (cur ? close() : open(doc));
          card.oncontextmenu = (e) => { e.preventDefault(); menu({ x: e.clientX, y: e.clientY }, items); };
          grid.appendChild(card);
        }
      };
      search.oninput = draw; draw();
      foot.appendChild(el('span', { class: 'empty', style: 'padding:0;margin-right:auto', text: `${d.docs.length} document${d.docs.length === 1 ? '' : 's'} in ${d.dir.replace(/^\/home\/[^/]+/, '~')}` }));
      setTimeout(() => search.focus(), 30);
    }, { big: true });
  }
  openDoc() { return this.documents(); }

  /** A small picture of the model for the documents page, a few seconds after the last change. */
  scheduleThumb() {
    clearTimeout(this._thumbT);
    if (HEADLESS || !this.state?.path) return;
    this._thumbT = setTimeout(async () => {
      if (this.sketcher.active || this.dialog.active || this.mode === 'sim' || this.mode === 'dwg' || !this.state.bodies.length || document.hidden) return;
      try {
        const shown = this.viewport.showPlanes; this.viewport.setShowPlanes(false);
        const png = this.viewport.capture({ width: 480, height: 320, view: 'iso', hide_highlights: true });
        this.viewport.setShowPlanes(shown);
        await api.post('/api/thumb', { png });
      } catch { /* a thumbnail is never worth an error message */ }
    }, 4000);
  }

  // ------------------------------------------------------------------ configurations
  /** Offer what of a feature can vary per configuration (its suppression, each numeric / choice parameter). */
  configureFeature(f) {
    const d = this.def(f.type); const cols = this.state.doc.configs?.cols || [];
    const has = (key) => cols.some((c) => colKey(c) === key);
    const items = [{ head: `${f.name}: vary per configuration` },
      { label: 'Suppressed', icon: has(`suppress:${f.id}`) ? 'check' : 'blank', fn: () => this.toggleConfigCol({ kind: 'suppress', feature: f.id }) }];
    for (const p of flatParams(d?.params || [])) {
      if (!['length', 'angle', 'number', 'integer', 'boolean', 'enum', 'string'].includes(p.kind) || !visibleParam(p, f.params)) continue;
      items.push({ label: p.label, icon: has(`param:${f.id}:${p.id}`) ? 'check' : 'blank', fn: () => this.toggleConfigCol({ kind: 'param', feature: f.id, param: p.id }) });
    }
    const row = document.querySelector(`.row[data-fid="${f.id}"]`);
    menu(row || { x: 300, y: 200 }, items.concat(['-', { label: 'Open the configuration table…', icon: 'table', fn: () => this.configTable() }]));
  }

  async toggleConfigCol(col) {
    const key = colKey(col); const on = (this.state.doc.configs?.cols || []).some((c) => colKey(c) === key);
    await this.op(on ? 'config_remove_col' : 'config_add_col', on ? { key } : col);
    if (!on && (this.state.doc.configs?.rows || []).length < 2) this.configTable();
  }

  /** The configuration table: one row per configuration, one column per thing that varies. */
  configTable() {
    if (this.mode !== 'model' || this.sketcher.active || this.dialog.active) { toast('Open a Part Studio and finish the open feature first'); return; }
    if (document.querySelector('.cfg-table')) return;
    modal('Configurations', (body, close, foot) => {
      const wrap = el('div', { class: 'cfg-table' }); body.appendChild(wrap);
      const label = (c) => {
        if (c.kind === 'variable') return `#${c.name}`;
        const f = this.feature(c.feature); const d = f && this.def(f.type);
        if (c.kind === 'suppress') return `${f?.name || c.feature} suppressed`;
        return `${f?.name || c.feature} · ${flatParams(d?.params || []).find((p) => p.id === c.param)?.label || c.param}`;
      };
      const draw = () => {
        const cf = this.state.doc.configs || { rows: [{ id: 'default', name: 'Default' }], cols: [], values: {}, base: {}, active: 'default' };
        wrap.innerHTML = '';
        const t = el('table'); wrap.appendChild(t);
        const hr = el('tr'); t.appendChild(hr);
        hr.appendChild(el('th', { text: '' })); hr.appendChild(el('th', { text: 'Configuration' }));
        for (const c of cf.cols) {
          const th = el('th', {}, [el('span', { text: label(c) }), el('button', { class: 'x', html: icon('x'), title: 'Stop varying this', onclick: async () => { await this.op('config_remove_col', { key: colKey(c) }); draw(); } })]);
          hr.appendChild(th);
        }
        const add = el('button', { class: 'btn sm', text: '+ What varies' });
        add.onclick = () => {
          const items = [{ head: 'Variables' }];
          for (const v of this.state.variables) items.push({ label: `#${v.name}`, icon: 'variable', fn: async () => { await this.op('config_add_col', { kind: 'variable', name: v.name }); draw(); } });
          if (!this.state.variables.length) items.push({ label: 'No variables yet (add one in the left panel)', disabled: true });
          items.push('-', { head: 'A feature: right-click it in the list → Configure…' });
          for (const f of this.state.doc.features.slice(-12)) items.push({ label: `${f.name} suppressed`, icon: this.def(f.type)?.icon || f.type, fn: async () => { await this.op('config_add_col', { kind: 'suppress', feature: f.id }); draw(); } });
          menu(add, items);
        };
        hr.appendChild(el('th', {}, [add]));
        cf.rows.forEach((r, i) => {
          const tr = el('tr', { class: r.id === cf.active ? 'on' : '' }); t.appendChild(tr);
          const rb = el('input', { type: 'radio', name: 'cfg-active', checked: r.id === cf.active, title: 'Show this configuration' });
          rb.onchange = async () => { await this.op('config_activate', { id: r.id }); draw(); };
          tr.appendChild(el('td', {}, [rb]));
          const nm = el('input', { type: 'text', value: r.name, spellcheck: false });
          nm.onkeydown = (e) => { e.stopPropagation(); if (e.key === 'Enter') nm.blur(); };
          nm.onchange = async () => { if (nm.value.trim() && nm.value.trim() !== r.name) { await this.op('config_rename', { id: r.id, name: nm.value.trim() }); draw(); } };
          tr.appendChild(el('td', {}, [nm]));
          for (const c of cf.cols) {
            const key = colKey(c); const own = i === 0 ? cf.base?.[key] : cf.values?.[r.id]?.[key]; const base = cf.base?.[key];
            const td = el('td'); tr.appendChild(td);
            if (c.kind === 'suppress' || typeof base === 'boolean') {
              const cb = el('input', { type: 'checkbox', checked: !!(own ?? base) });
              cb.onchange = async () => { await this.op('config_set', { id: r.id, key, value: cb.checked }); draw(); };
              td.appendChild(cb);
            } else {
              const inp = el('input', { type: 'text', class: 'expr' + (own === undefined || own === null ? ' inherit' : ''), value: own ?? '', placeholder: String(base ?? ''), spellcheck: false, title: i === 0 ? 'The document\'s own value' : 'Blank = same as the first configuration' });
              inp.onkeydown = (e) => { e.stopPropagation(); if (e.key === 'Enter') inp.blur(); };
              inp.onchange = async () => { const v = inp.value.trim(); if (i === 0 && !v) { inp.value = base ?? ''; return; } await this.op('config_set', { id: r.id, key, value: v || null }); draw(); };
              td.appendChild(inp);
            }
          }
          const del = el('td'); tr.appendChild(del);
          if (i > 0) del.appendChild(el('button', { class: 'x', html: icon('delete'), title: 'Delete this configuration', onclick: async () => { await this.op('config_delete', { id: r.id }); draw(); } }));
        });
        if (!cf.cols.length) wrap.appendChild(el('div', { class: 'empty', style: 'padding:8px 0 0', text: 'Nothing varies yet. Add a variable here, or right-click a feature → Configure… to vary its suppression or one of its values.' }));
      };
      draw();
      foot.appendChild(el('button', { class: 'btn', style: 'margin-right:auto', text: '+ Configuration', onclick: async () => { await this.op('config_add', {}); draw(); } }));
      foot.appendChild(el('button', { class: 'btn primary', text: 'Done', onclick: () => close() }));
    }, { big: true });
  }

  // ------------------------------------------------------------------ derive
  async deriveDialog() {
    if (this.mode !== 'model' || this.sketcher.active || this.dialog.active) { toast('Open a Part Studio and finish the open feature first'); return; }
    let src = await api.get('/api/studios'); let docPath = '';
    const docs = (await api.get('/api/docs')).docs.filter((x) => x.path !== this.state.path);
    modal('Derive parts', (body, close, foot) => {
      const sel = el('select', {}, [el('option', { value: '', text: `This document (${this.state.doc.name})` })].concat(docs.map((x) => el('option', { value: x.path, text: x.name }))));
      body.appendChild(el('div', { class: 'fld' }, [el('label', { text: 'From document' }), sel]));
      const list = el('div', { class: 'derive-list' }); body.appendChild(list);
      const picked = new Map();                     // studio id -> Set of part ids
      const draw = () => {
        list.innerHTML = '';
        const studios = src.studios.filter((st) => !st.current);
        if (!studios.length) list.appendChild(el('div', { class: 'empty', text: docPath ? 'That document has no Part Studios.' : 'This document has no other Part Studio yet. Add one with + at the bottom, or pick another document.' }));
        for (const st of studios) {
          list.appendChild(el('div', { class: 'sc-h', text: st.name + (st.error ? `  (cannot be rebuilt: ${st.error})` : '') }));
          if (!st.parts.length && !st.error) list.appendChild(el('div', { class: 'empty', text: 'No parts.' }));
          for (const pt of st.parts) {
            const cb = el('input', { type: 'checkbox' });
            cb.onchange = () => { const set = picked.get(st.id) || new Set(); if (cb.checked) set.add(pt.id); else set.delete(pt.id); picked.set(st.id, set); };
            list.appendChild(el('label', { class: 'chk' }, [cb, el('span', { text: pt.name })]));
          }
        }
      };
      sel.onchange = async () => { docPath = sel.value; picked.clear(); try { src = await api.get(`/api/studios?doc=${encodeURIComponent(docPath)}`); } catch (e) { toast(e.message, 'err'); src = { studios: [] }; } draw(); };
      draw();
      foot.appendChild(el('button', { class: 'btn', text: 'Cancel', onclick: () => close() }));
      foot.appendChild(el('button', { class: 'btn primary', text: 'Derive', onclick: async () => {
        const jobs = [...picked.entries()].filter(([, set]) => set.size);
        if (!jobs.length) { toast('Tick the parts to bring in'); return; }
        close();
        for (const [tab, set] of jobs) {
          const st = src.studios.find((x) => x.id === tab);
          await this.op('add_feature', { type: 'derive', params: { doc: docPath, tab, parts: set.size === st.parts.length ? '' : [...set].join(', ') }, name: `Derive ${st.name}` });
        }
        this.viewport.fit();
      } }));
    });
  }

  async exportModel(format, bodies) {
    try { const r = await api.post('/api/export', { format, bodies }); toast(`Exported to ${r.path.replace(/^\/home\/[^/]+/, '~')}`, 'ok'); } catch (e) { toast(e.message, 'err'); }
  }

  async newDoc() {
    const v = await promptModal('New document', [{ id: 'name', label: 'Name', value: 'Untitled' }], 'Create'); if (!v) return;
    const r = await api.post('/api/file', { action: 'new', name: v.name || 'Untitled' }); await this.setState(r.state); this.viewport.setView('iso', false); this.viewport.fit(false);
  }


  async versions() {
    const d = await api.get('/api/docs');
    modal('Versions', (body, close) => {
      if (!d.versions.length) body.appendChild(el('div', { class: 'empty', text: 'No saved versions. Use "Save a version…" to keep a named snapshot you can return to.' }));
      for (const v of [...d.versions].reverse()) body.appendChild(el('div', { class: 'doc-item', html: `${icon('history')}<b>${esc(v.label)}</b><span class="t">${v.time}</span>`, onclick: async () => { close(); await this.op('restore_version', { file: v.file }); toast(`Restored "${v.label}" (undo to go back)`, 'ok'); } }));
    });
  }

  /** The Shortcuts dialog: every command with its key; click a key to change it. */
  help() {
    const mouse = [['Rotate', 'Right-drag, or drag empty space'], ['Pan', 'Middle-drag, or Ctrl + right-drag'], ['Zoom', 'Scroll (to the cursor)'],
      ['Select / deselect', 'Click; click again'], ['Edit a feature', 'Double-click it (in the list or on the model)'], ['Accept / cancel a dialog', 'Enter / Esc'],
      ['Measure', 'Select one or two things; read the bottom bar']];
    const K = this.keys;
    modal('Shortcuts', (body, close, foot) => {
      const filter = el('input', { type: 'text', placeholder: 'Filter…', class: 'sc-filter', spellcheck: false });
      filter.onkeydown = (e) => e.stopPropagation();
      body.appendChild(filter);
      const list = el('div', { class: 'sc-list' }); body.appendChild(list);
      const draw = () => {
        const q = filter.value.trim().toLowerCase(); list.innerHTML = '';
        const groups = [...new Set(K.cmds.map((c) => c.group))];
        if (!q) { list.appendChild(el('div', { class: 'sc-h', text: 'Mouse' })); for (const [a, b2] of mouse) list.appendChild(el('div', { class: 'sc-row' }, [el('span', { class: 'sc-l', text: a }), el('span', { class: 'sc-m', text: b2 })])); }
        for (const g of groups) {
          const cmds = K.cmds.filter((c) => c.group === g && (!q || c.label.toLowerCase().includes(q) || K.keyOf(c).toLowerCase().includes(q) || g.toLowerCase().includes(q)));
          if (!cmds.length) continue;
          list.appendChild(el('div', { class: 'sc-h', text: g }));
          for (const c of cmds) {
            const key = K.keyOf(c); const clash = key && K.clashes(c).length;
            const kb = el('button', { class: 'sc-key' + (key ? '' : ' none') + (clash ? ' clash' : ''), text: key || 'none', title: clash ? `Also used by: ${K.clashes(c).map((x) => x.label).join(', ')}` : 'Click, then press the new key (Backspace clears, Esc cancels)' });
            kb.onclick = () => {
              kb.textContent = 'Press a key…'; kb.classList.add('cap'); this.capturingKey = true;
              const on = (e) => {
                const k = combo(e); if (!k) return;
                e.preventDefault(); e.stopPropagation();
                window.removeEventListener('keydown', on, true); this.capturingKey = false;
                if (k !== 'Esc') K.set(c, k === 'Backspace' ? '' : k);
                draw(); this.buildToolbar();
              };
              window.addEventListener('keydown', on, true);
            };
            const changed = K.changed(c);
            const rs = el('button', { class: 'sc-reset', html: icon('undo'), title: `Back to the default (${c.key || 'none'})`, style: changed ? '' : 'visibility:hidden', onclick: () => { K.reset(c); draw(); this.buildToolbar(); } });
            list.appendChild(el('div', { class: 'sc-row' }, [el('span', { class: 'sc-l', text: c.label }), kb, rs]));
          }
        }
      };
      filter.oninput = draw; draw();
      foot.appendChild(el('button', { class: 'btn', text: 'Reset all to defaults', onclick: () => { K.resetAll(); draw(); this.buildToolbar(); } }));
      foot.appendChild(el('button', { class: 'btn primary', text: 'Done', onclick: () => close() }));
      setTimeout(() => filter.focus(), 30);
    });
  }

  async customEditor() {
    const d = await api.get('/api/custom');
    const TEMPLATE = `from anvil.feature import feature, P, FeatureError\n\n\n@feature("my_boss", "Boss", category="Custom", icon="box", params=[\n    P.ref("at", "Sketch points", kinds=["skpoint"]),\n    P.length("dia", "Diameter", "8 mm"),\n    P.length("height", "Height", "5 mm"),\n])\ndef my_boss(ctx, p):\n    """A round boss at each sketch point."""\n    from anvil.geom import Axis\n    for pt in p.at:\n        tool = ctx.k.cylinder_tool(Axis(pt.point, pt.plane.normal), p.dia / 2, p.height, ctx.fid)\n        ctx.apply(tool, "add")\n`;
    modal('Custom features (Python)', (body, close) => {
      body.parentElement.classList.add('big');
      body.appendChild(el('div', { class: 'empty', style: 'padding:0', html: `Files in <code>${esc(d.dir)}</code>. Each file registers features with <code>@feature</code>; they appear under Custom in the toolbar and Claude can write them too.` }));
      const sel = el('select', { style: 'height:28px' }); const name = el('input', { type: 'text', placeholder: 'file name, e.g. boss.py', style: 'height:28px;flex:1' });
      const ta = el('textarea', { style: 'height:46vh;font:12.5px/1.5 var(--mono);white-space:pre;padding:10px;border:1px solid var(--line);border-radius:8px;background:var(--panel2);outline:none', spellcheck: false });
      const err = el('pre', { style: 'color:var(--err);font:11.5px var(--mono);white-space:pre-wrap;margin:0' });
      const load = (f) => { name.value = f?.name || ''; ta.value = f?.source || TEMPLATE; err.textContent = f?.error || ''; };
      sel.appendChild(el('option', { value: '', text: '+ New file' })); for (const f of d.files) sel.appendChild(el('option', { value: f.name, text: f.name + (f.error ? '  (error)' : '') }));
      sel.onchange = () => load(d.files.find((f) => f.name === sel.value));
      const save = el('button', { class: 'btn primary', text: 'Save and load', onclick: async () => {
        if (!name.value.trim()) { err.textContent = 'Give the file a name.'; return; }
        const r = await api.post('/api/custom', { name: name.value.trim(), source: ta.value });
        err.textContent = r.error || ''; this.defs = await api.get('/api/defs'); await this.setState(r.state); this.buildToolbar();
        if (!r.error) { toast('Custom features loaded', 'ok'); close(); }
      } });
      ta.addEventListener('keydown', (e) => { if (e.key === 'Tab') { e.preventDefault(); const s = ta.selectionStart; ta.setRangeText('    ', s, ta.selectionEnd, 'end'); } e.stopPropagation(); });
      body.appendChild(el('div', { style: 'display:flex;gap:8px' }, [sel, name, save])); body.appendChild(ta); body.appendChild(err);
      load(d.files[0]); if (d.files[0]) sel.value = d.files[0].name;
    });
  }

  palette() {
    if (document.querySelector('.palette')) return;
    const cmds = [];
    const asm = !!this.ws;
    if (this.mode === 'asm') for (const c of assemblyMod.ASSEMBLY_SHORTCUTS || []) cmds.push({ label: c.label, desc: 'Assembly', icon: 'assembly', fn: () => this.assembly.run(c.id) });
    if (this.mode === 'dwg') for (const c of drawingMod.DRAWING_SHORTCUTS || []) cmds.push({ label: c.label, desc: 'Drawing', icon: 'drawing', fn: () => this.drawing.run(c.id) });
    else for (const d of Object.values(this.defs.features)) cmds.push({ label: d.type === 'import' ? 'Import a file (STEP, STL…)' : d.name, desc: d.description, icon: d.icon || d.type, fn: () => (d.type === 'import' ? this.importFile() : d.type === 'derive' ? this.deriveDialog() : this.startFeature(d.type)) });
    cmds.push({ label: 'Zoom to fit', icon: 'fit', fn: () => this.viewport.fit() }, { label: 'Isometric view', icon: 'box', fn: () => this.viewport.setView('iso') },
      { label: 'Add variable', icon: 'variable', fn: () => this.tree.addVariable() }, { label: 'Open document', icon: 'folder', fn: () => this.openDoc() },
      { label: 'New document', icon: 'plus', fn: () => this.newDoc() }, { label: 'Export STEP', icon: 'export', fn: () => this.exportModel('step') },
      { label: 'Export STL', icon: 'export', fn: () => this.exportModel('stl') }, { label: 'Export 3MF', icon: 'export', fn: () => this.exportModel('3mf') },
      { label: 'Ask Claude', icon: 'claude', fn: () => this.claude.toggle(true) }, { label: 'Simulate', icon: 'wave', fn: () => this.setMode('sim') },
      { label: 'Custom features (Python)', icon: 'code', fn: () => this.customEditor() }, { label: 'Toggle section view', icon: 'section', fn: () => this.sectionBtn.click() },
      { label: 'Shortcuts', icon: 'info', fn: () => this.help() });
    cmds.push({ label: 'Documents', icon: 'folder', fn: () => this.documents() }, { label: 'Hide / show planes', icon: 'plane', fn: () => this.togglePlanes() }, { label: 'Document units', icon: 'measure', fn: () => this.unitsMenu(document.getElementById('doc-name')) },
      { label: 'New Part Studio tab', icon: 'part', fn: () => this.tabOp('add_tab', { type: 'partstudio' }) }, { label: 'New Assembly tab', icon: 'assembly', fn: () => this.tabOp('add_tab', { type: 'assembly' }) }, { label: 'New Drawing tab', icon: 'drawing', fn: () => this.tabOp('add_tab', { type: 'drawing' }) });
    if (!asm) for (const f of this.state.doc.features) cmds.push({ label: `Edit ${f.name}`, desc: this.def(f.type)?.name, icon: this.def(f.type)?.icon || f.type, fn: () => this.editFeature(f.id) });
    const host = document.getElementById('modal-host');
    const scrim = el('div', { class: 'scrim' }); const box = el('div', { class: 'modal palette' });
    const inp = el('input', { type: 'text', placeholder: 'Search tools, features, commands…' }); const list = el('div', { class: 'list' });
    box.appendChild(inp); box.appendChild(list); scrim.appendChild(box); host.appendChild(scrim);
    let cur = 0, shown = [];
    const close = () => scrim.remove();
    const draw = () => {
      const q = inp.value.trim().toLowerCase();
      shown = cmds.filter((c) => !q || c.label.toLowerCase().includes(q) || (c.desc || '').toLowerCase().includes(q))
        .sort((a, b) => { const rank = (c) => { const l = c.label.toLowerCase(); return l === q ? 2 : l.startsWith(q) ? 1 : 0; }; return rank(b) - rank(a); }).slice(0, 40);
      cur = Math.min(cur, Math.max(0, shown.length - 1)); list.innerHTML = '';
      shown.forEach((c, i) => list.appendChild(el('div', { class: 'mi' + (i === cur ? ' cur' : ''), html: `${icon(c.icon)}<span>${esc(c.label)}</span><span class="d">${esc((c.desc || '').split('.')[0])}</span>`, onclick: () => { close(); c.fn(); } })));
    };
    inp.oninput = () => { cur = 0; draw(); };
    inp.onkeydown = (e) => {
      e.stopPropagation();
      if (e.key === 'Escape') close();
      else if (e.key === 'ArrowDown') { cur = Math.min(shown.length - 1, cur + 1); draw(); e.preventDefault(); }
      else if (e.key === 'ArrowUp') { cur = Math.max(0, cur - 1); draw(); e.preventDefault(); }
      else if (e.key === 'Enter' && shown[cur]) { close(); shown[cur].fn(); }
    };
    scrim.onmousedown = (e) => { if (e.target === scrim) close(); };
    draw(); inp.focus();
  }

  // ------------------------------------------------------------------ keyboard
  /** Every command that can have a keyboard shortcut.  Defaults follow Onshape where it has one. */
  registerCommands() {
    const K = this.keys = new Keymap(); const vp = () => this.viewport;
    K.add('General', 'any', [
      { id: 'undo', label: 'Undo', key: 'Ctrl+Z', run: () => this.undo(), typingOk: false },
      { id: 'redo', label: 'Redo', key: 'Ctrl+Shift+Z', run: () => this.redo() },
      { id: 'redo2', label: 'Redo (second key)', key: 'Ctrl+Y', run: () => this.redo() },
      { id: 'search', label: 'Search tools', key: 'S', run: () => this.palette() },
      { id: 'search2', label: 'Search tools (second key)', key: 'Ctrl+K', run: () => this.palette(), typingOk: true },
      { id: 'documents', label: 'Documents page', key: 'Ctrl+O', run: () => this.documents(), typingOk: true },
      { id: 'claude', label: 'Claude panel', key: 'C', run: () => this.claude.toggle() },
      { id: 'shortcuts', label: 'Shortcuts', key: 'Shift+/', run: () => this.help() },
    ]);
    K.add('View', 'any', [
      { id: 'fit', label: 'Zoom to fit', key: 'F', run: () => vp().fit() },
      { id: 'fit.selection', label: 'Zoom to the selection (or what is under the cursor)', key: 'Shift+Z', run: () => this.zoomToSelection() },
      { id: 'view.iso', label: 'Isometric view', key: 'Shift+7', run: () => vp().setView('iso') },
      { id: 'view.front', label: 'Front view', key: 'Shift+1', run: () => vp().setView('front') },
      { id: 'view.back', label: 'Back view', key: 'Shift+2', run: () => vp().setView('back') },
      { id: 'view.left', label: 'Left view', key: 'Shift+3', run: () => vp().setView('left') },
      { id: 'view.right', label: 'Right view', key: 'Shift+4', run: () => vp().setView('right') },
      { id: 'view.top', label: 'Top view', key: 'Shift+5', run: () => vp().setView('top') },
      { id: 'view.bottom', label: 'Bottom view', key: 'Shift+6', run: () => vp().setView('bottom') },
      { id: 'view.normal', label: 'View normal to the selected face', key: 'N', run: () => this.viewNormal() },
      { id: 'planes', label: 'Hide / show planes', key: 'P', run: () => this.togglePlanes() },
      { id: 'section', label: 'Section view', key: 'Shift+X', run: () => this.sectionBtn.click() },
      { id: 'display.next', label: 'Next display style', key: '', run: () => { const i = DISPLAY_MODES.findIndex((m) => m[0] === vp().displayMode); const m = DISPLAY_MODES[(i + 1) % DISPLAY_MODES.length]; vp().setDisplayMode(m[0]); toast(m[1]); } },
      { id: 'display.translucent', label: 'Translucent on / off', key: 'Shift+V', run: () => vp().setDisplayMode(vp().displayMode === 'translucent' ? 'shaded-edges' : 'translucent') },
    ]);
    K.add('Selection', 'model', [
      { id: 'hide', label: 'Hide what is under the cursor (or selected): part, sketch, plane', key: 'Y', run: () => this.hideSelected() },
      { id: 'showall', label: 'Show all parts', key: 'Shift+Y', run: () => this.showAll() },
      { id: 'isolate', label: 'Isolate the part under the cursor (or selected)', key: 'Shift+I', run: () => this.isolateSelected() },
      { id: 'clear', label: 'Clear the selection', key: 'Space', run: () => this.clearSelection() },
      { id: 'delete', label: 'Delete the selected feature', key: 'Delete', run: () => this.tree.deleteSelected() },
      { id: 'delete2', label: 'Delete (second key)', key: 'Backspace', run: () => this.tree.deleteSelected() },
      { id: 'edit', label: 'Edit the selected feature', key: 'E', run: () => { const f = this.tree.selFeature; if (f) this.editFeature(f); } },
      { id: 'rollback.end', label: 'Roll to the end', key: '', run: () => this.op('set_rollback', { index: null }) },
      { id: 'mode.sim', label: 'Model / Simulate', key: '', run: () => this.setMode(this.mode === 'sim' ? 'model' : 'sim') },
    ]);
    const feats = Object.values(this.defs.features).sort((a, b) => a.name.localeCompare(b.name));
    K.add('Features', 'model', feats.map((d) => ({ id: `feature.${d.type}`, label: d.name, key: FEATURE_KEYS[d.type] || d.toolbar?.key || '', feature: true,
      run: () => (d.type === 'import' ? this.importFile() : d.type === 'derive' ? this.deriveDialog() : this.startFeature(d.type)) })));
    K.add('Sketch', 'sketch', sketcherMod.SKETCH_SHORTCUTS);
    K.add('Assembly', 'assembly', assemblyMod.ASSEMBLY_SHORTCUTS);
    K.add('Drawing', 'drawing', drawingMod.DRAWING_SHORTCUTS);
  }

  /** What a hide / isolate key acts on: the thing under the cursor (in the view or in the lists), else the selection. */
  hoverOrSelection() {
    const h = this.viewport.hover || this.viewport.extHover;
    if (h) { const ref = h.kind === 'body' ? { t: 'body', id: h.id ?? h.body } : this.refFromHit(h); if (ref) return [{ hit: h, ref }]; }
    return this.sel;
  }

  hideSelected() {
    const bodies = new Set(), sketches = new Set(), planes = new Set();
    const items = this.hoverOrSelection(); const hovered = items !== this.sel;
    for (const s of items) {
      const r = s.ref;
      if (r.t === 'body') bodies.add(r.id); else if (r.body) bodies.add(r.body);
      else if (r.t === 'sketch') sketches.add(r.id); else if (r.sketch) sketches.add(r.sketch);
      else if (r.t === 'plane') planes.add(r.id);
    }
    if (!bodies.size && !sketches.size && !planes.size) { toast('Point at a part, sketch or plane (or select some) and press the key again'); return; }
    if (hovered) { this.viewport._setHover(null); this.viewport.setExternalHover(null); } else this.clearSelection();
    return (async () => {
      for (const id of bodies) await this.op('set_body', { id, visible: false, quiet: true });
      for (const id of sketches) await this.op('set_sketch_visible', { id, visible: false });
      if (planes.size) await this.op('set_plane_visible', { ids: [...planes], visible: false });
    })();
  }

  async isolateSelected() {
    const keep = new Set(this.hoverOrSelection().map((s) => (s.ref.t === 'body' ? s.ref.id : s.ref.body)).filter(Boolean));
    if (!keep.size) { toast('Point at the part to keep (or select some) and press the key again'); return; }
    this.clearSelection();
    for (const b of this.state.bodies) if (!keep.has(b.id) && b.visible !== false) await this.op('set_body', { id: b.id, visible: false, quiet: true });
  }

  viewNormal() {
    const s = this.sel.find((x) => x.ref.t === 'plane' || (x.ref.t === 'face' && x.ref.sig?.n));
    if (!s) { toast('Select a flat face or a plane first'); return; }
    if (s.ref.t === 'plane') { const p = this.viewport.planeViews.get(s.ref.id)?.plane; if (p) this.viewport.lookAtPlane(p); } else this.viewport.setView({ dir: s.ref.sig.n });
  }

  redo() { return this.sketcher.active ? this.sketcher.redo() : this.op('redo'); }

  // ------------------------------------------------------------------ keyboard
  key(e) {
    const t = e.target; const typing = t && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA' || t.tagName === 'SELECT' || t.isContentEditable);
    if (this.capturingKey) return;                                  // the Shortcuts dialog is reading a key
    const mod = e.ctrlKey || e.metaKey;
    if (typing) {                                                   // while typing only commands that say so (Ctrl+K, Ctrl+O) and Esc
      if (e.key === 'Escape') { if (document.querySelector('.menu')) closeMenus(); else t.blur(); return; }
      const c = mod && this.keys.find(e, ['any']); if (c?.typingOk) { e.preventDefault(); c.run(); }
      return;
    }
    if (document.querySelector('.scrim')) return;
    if (this.sketcher.active && !mod && this.sketcher.key(e, typing)) return;
    if (e.key === 'Escape') {
      if (document.querySelector('.menu')) { closeMenus(); return; }
      if (this.dialog.active) { this.dialog.cancel(); return; }
      if (this.sim.key?.(e)) return;
      if (this.ws?.key(e)) return;
      this.clearSelection(); return;
    }
    if (e.key === 'Enter' && this.dialog.active) { this.dialog.accept(); return; }
    if (!mod && !e.altKey && this.sim.key?.(e)) return;
    if (this.ws?.key(e)) return;
    const busy = this.sketcher.active || this.dialog.active;
    const ctx = ['any']; if (!this.ws && !busy) ctx.unshift('model');
    const c = this.keys.find(e, ctx);
    if (!c || !c.run) return;
    e.preventDefault(); c.run();
  }

  // ------------------------------------------------------------------ screenshots for Claude / headless renders
  async shot(m) {
    const o = m.opts || {};
    try {
      await this.liveIdle();
      if (o.refresh !== false) { const st = await api.get('/api/state'); if (st.rev !== this.state.rev || HEADLESS) await this.setState(st); }
      let hl = null;
      if (o.highlight?.length) { hl = this.viewport.selected; this.viewport.setSelected(await this.hitsFromRefs(o.highlight)); }
      const restore = await this.sim.prepareShot?.(o);
      const hidden = [];
      if (o.hide_planes !== false) { hidden.push(this.viewport.showPlanes); this.viewport.setShowPlanes(false); }
      const png = this.viewport.capture({ ...o, view: o.view || (o.user_view ? 'current' : 'iso'), fit: o.user_view ? false : o.fit });
      if (hidden.length) this.viewport.setShowPlanes(hidden[0]);
      if (hl) this.viewport.setSelected(hl);
      restore?.();
      await api.post(`/api/shot/${m.id}`, { png });
    } catch (e) { await api.post(`/api/shot/${m.id}`, { png: '', error: String(e) }); }
  }
}

const colKey = (c) => (c.kind === 'variable' ? `variable:${c.name}` : c.kind === 'suppress' ? `suppress:${c.feature}` : `param:${c.feature}:${c.param}`);
/** Is a parameter shown for these values (the same show_if rule as the dialogs, simplified to the common forms)? */
function visibleParam(p, vals) {
  const si = p.show_if; if (!si) return true;
  const one = (c) => (c.not ? !one(c.not) : Object.entries(c).every(([k, v]) => (Array.isArray(v) ? v.includes(vals[k]) : vals[k] === v)));
  return Array.isArray(si) ? si.some(one) : one(si);
}
export function flatParams(params) { const out = []; const walk = (ps) => { for (const p of ps) { if (p.kind === 'group') walk(p.params); else out.push(p); } }; walk(params); return out; }
function cap(s) { return s ? s[0].toUpperCase() + s.slice(1) : s; }
function esc(s) { return String(s ?? '').replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c])); }

const app = new App();
app.start().catch((e) => { console.error(e); document.body.insertAdjacentHTML('beforeend', `<pre style="position:fixed;inset:60px 20px auto;color:#d33;background:#fff;padding:12px;z-index:99">${esc(e.stack || e)}</pre>`); });
