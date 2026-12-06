// Drawing workspace (the UI of a Drawing tab).  The app calls these hooks while a Drawing tab is showing
// (app.mode === 'dwg'); see docs/drawing.md.  state.drawing comes from anvil/drawing snapshot().
// The sheet is drawn as SVG in #sheet, an element that covers the 3D view while a drawing is open.  Everything on it
// (frame, view decorations, annotations) arrives as display-list primitives in sheet millimetres (y up); the curves of
// a view are fetched once per revision from POST /api/drawing {action: 'geometry'} and kept.
import * as api from './api.js';
import { icon as baseIcon, hasIcon } from './icons.js';
import DWG_ICONS from './icons_drawing.js';
import { el, esc, menu, modal, toast, closeMenus } from './ui.js';

if (!document.querySelector('link[href*="drawing.css"]')) {        // until index.html links it
  document.head.appendChild(el('link', { rel: 'stylesheet', href: '/css/drawing.css' }));
}

/** Shortcuts of the drawing workspace: one table (registered in the app's editable table under 'drawing'). */
export const DRAWING_SHORTCUTS = [
  { id: 'dwg.view', label: 'Insert view', key: 'I' },
  { id: 'dwg.projected', label: 'Projected view', key: 'P' },
  { id: 'dwg.section', label: 'Section view', key: 'X' },
  { id: 'dwg.detail', label: 'Detail view', key: 'Shift+D' },
  { id: 'dwg.dim', label: 'Dimension', key: 'D' },
  { id: 'dwg.callout', label: 'Hole callout', key: 'H' },
  { id: 'dwg.note', label: 'Note', key: 'N' },
  { id: 'dwg.cmark', label: 'Centre mark', key: 'Shift+C' },
  { id: 'dwg.cline', label: 'Centreline', key: 'Shift+L' },
  { id: 'dwg.bom', label: 'Parts list (BOM)', key: '' },
  { id: 'dwg.holetable', label: 'Hole table', key: '' },
  { id: 'dwg.balloon', label: 'Balloon', key: 'B' },
  { id: 'dwg.sheet', label: 'Sheet properties', key: '' },
  { id: 'dwg.title', label: 'Title block', key: '' },
  { id: 'dwg.addsheet', label: 'Add a sheet', key: '' },
  { id: 'dwg.pdf', label: 'Export PDF', key: '' },
  { id: 'dwg.dxf', label: 'Export DXF', key: '' },
  { id: 'dwg.svg', label: 'Export SVG', key: '' },
  { id: 'dwg.print', label: 'Print the sheet', key: 'Ctrl+P' },
  { id: 'dwg.fit', label: 'Zoom to fit the sheet', key: 'F' },
  { id: 'dwg.hidden', label: 'Show / hide hidden lines of the selected view', key: '' },
  { id: 'dwg.delete', label: 'Delete selected', key: 'Delete' },
];

/** The command id a key press stands for in a drawing, or null. */
export function commandFor(e, app) {
  const viaApp = app?.keys?.lookup?.(e, 'drawing');
  if (viaApp !== undefined) return viaApp || (e.key === 'Backspace' ? 'dwg.delete' : null);
  if (e.altKey) return null;
  let k = e.key.length === 1 ? e.key.toUpperCase() : e.key;
  if (k === 'Backspace') k = 'Delete';
  const want = (e.ctrlKey || e.metaKey ? 'Ctrl+' : '') + (e.shiftKey && e.key.length === 1 ? 'Shift+' : '') + k;
  return DRAWING_SHORTCUTS.find((s) => s.key && s.key === want)?.id || null;
}

const NS = 'http://www.w3.org/2000/svg';
const CAP = 0.72;                     // cap height / font size (Helvetica): text heights in the display list are cap heights
const svgIcon = (d) => `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round">${d}</svg>`;
const ic = (name, fallback = 'drawing') => (DWG_ICONS[name] ? svgIcon(DWG_ICONS[name]) : baseIcon(hasIcon(name) ? name : fallback));
const mi = (name, fallback = 'drawing') => (hasIcon(name) ? name : fallback);      // icon name for ui.js menus (until the table is merged)
const n4 = (v) => +(+v).toFixed(4);
const S = (tag, attrs = {}, parent = null) => {
  const e = document.createElementNS(NS, tag);
  for (const [k, v] of Object.entries(attrs)) if (v !== undefined && v !== null) e.setAttribute(k, v);
  if (parent) parent.appendChild(e);
  return e;
};
const rad = (d) => d * Math.PI / 180;

/** Path data of a view curve (see anvil/drawing/project.py) placed on the sheet at pos with scale s. */
function curveD(c, ox, oy, s) {
  const k = c[0];
  if (k === 'L') return `M${n4(ox + s * c[1])} ${n4(oy + s * c[2])}L${n4(ox + s * c[3])} ${n4(oy + s * c[4])}`;
  if (k === 'C') { const x = ox + s * c[1], y = oy + s * c[2], r = n4(s * c[3]); return `M${n4(x - r)} ${n4(y)}A${r} ${r} 0 1 1 ${n4(x + r)} ${n4(y)}A${r} ${r} 0 1 1 ${n4(x - r)} ${n4(y)}Z`; }
  if (k === 'A') {
    const x = ox + s * c[1], y = oy + s * c[2], r = s * c[3];
    return `M${n4(x + r * Math.cos(rad(c[4])))} ${n4(y + r * Math.sin(rad(c[4])))}A${n4(r)} ${n4(r)} 0 ${c[5] - c[4] > 180 ? 1 : 0} 1 ${n4(x + r * Math.cos(rad(c[5])))} ${n4(y + r * Math.sin(rad(c[5])))}`;
  }
  if (k === 'E') return ellipseD(ox + s * c[1], oy + s * c[2], s * c[3], s * c[4], c[5], c[6], c[7]);
  const p = c[1]; let d = '';
  for (let i = 0; i < p.length; i += 2) d += `${i ? 'L' : 'M'}${n4(ox + s * p[i])} ${n4(oy + s * p[i + 1])}`;
  return d;
}

function ellipseD(cx, cy, rx, ry, rot, t0, t1) {
  const cr = Math.cos(rad(rot)), sr = Math.sin(rad(rot));
  const pt = (t) => { const x = rx * Math.cos(rad(t)), y = ry * Math.sin(rad(t)); return [n4(cx + x * cr - y * sr), n4(cy + x * sr + y * cr)]; };
  if (t1 - t0 >= 360 - 1e-9) { const a = pt(0), b = pt(180); return `M${a[0]} ${a[1]}A${n4(rx)} ${n4(ry)} ${n4(rot)} 1 1 ${b[0]} ${b[1]}A${n4(rx)} ${n4(ry)} ${n4(rot)} 1 1 ${a[0]} ${a[1]}Z`; }
  const a = pt(t0), b = pt(t1);
  return `M${a[0]} ${a[1]}A${n4(rx)} ${n4(ry)} ${n4(rot)} ${t1 - t0 > 180 ? 1 : 0} 1 ${b[0]} ${b[1]}`;
}

/** Path data of a display-list primitive (anvil/drawing/prims.py). */
function primD(p) {
  const q = p.p;
  switch (p.k) {
    case 'line': return `M${n4(q[0])} ${n4(q[1])}L${n4(q[2])} ${n4(q[3])}`;
    case 'circle': return curveD(['C', q[0], q[1], q[2]], 0, 0, 1);
    case 'arc': return curveD(['A', q[0], q[1], q[2], q[3], q[4]], 0, 0, 1);
    case 'ellipse': return ellipseD(...q);
    case 'poly': case 'fill': { let d = ''; for (let i = 0; i < q.length; i += 2) d += `${i ? 'L' : 'M'}${n4(q[i])} ${n4(q[i + 1])}`; return d + (p.closed || p.k === 'fill' ? 'Z' : ''); }
    default: return '';
  }
}

const TOOLS = {
  dim: { label: 'Dimension', hint: '<b>Dimension</b>: click an edge, a circle, or two points / edges, then click where the dimension goes' },
  callout: { label: 'Hole callout', hint: '<b>Hole callout</b>: click the circle of a hole, then click where the text goes' },
  note: { label: 'Note', hint: '<b>Note</b>: click a point for a leader (or empty space for plain text), then where the text goes' },
  cmark: { label: 'Centre mark', hint: '<b>Centre mark</b>: click circles' },
  cline: { label: 'Centreline', hint: '<b>Centreline</b>: click a hole seen from the side, or two parallel edges' },
  balloon: { label: 'Balloon', hint: '<b>Balloon</b>: click a part in a view, then where the balloon goes' },
  projected: { label: 'Projected view', hint: '<b>Projected view</b>: click the parent view, then move away from it and click to place' },
  section: { label: 'Section view', hint: '<b>Section view</b>: click two points of the cutting line across a view, then click on the side where the section goes' },
  detail: { label: 'Detail view', hint: '<b>Detail view</b>: click the centre, click again for the radius, then click where the detail goes' },
  place: { label: 'Insert view', hint: '<b>Insert view</b>: click on the sheet to place it' },
};

export class Drawing {
  constructor(app) {
    this.app = app;
    this.active = false;
    this.sel = [];                 // [{kind: 'view' | 'item', id}]
    this.geo = new Map();          // view id -> {rev, curves, hatch, snap}
    this.pending = new Map();      // view id -> rev being fetched
    this.tool = null;              // {name, picks, stage, ...}
    this.drag = null;
    this.k = 2; this.tx = 0; this.ty = 0;
    this.open = { sheets: true, views: true, items: true };
    this.tbBtns = {};
    this.sheetKey = '';
    this.pv = { busy: false, next: null, seq: 0 };
  }

  // ------------------------------------------------------------------ data
  get dw() { return this.app.state?.drawing || null; }
  view(id) { return this.dw?.views.find((v) => v.id === id); }
  item(id) { return this.dw?.items.find((i) => i.id === id); }
  query(body) { return api.post('/api/drawing', { tab: this.dw?.id, ...body }); }
  op(name, args) { return this.app.op(name, args).catch((e) => { toast(e.message, 'err'); return null; }); }

  // ------------------------------------------------------------------ app hooks: activation, state
  setActive(on) {
    const host = document.getElementById('sheet');
    host.hidden = !on;
    if (on === this.active) return;
    this.active = on;
    if (on) {
      if (!this.svg) this.build(host);
      this.sheetKey = '';
    } else {
      this.setTool(null); this.sel = []; this.drag = null;
      document.getElementById('dw-empty')?.remove();
    }
  }

  build(host) {
    host.innerHTML = '';
    this.svg = S('svg', { class: 'dw-svg' }, host);
    this.world = S('g', {}, this.svg);
    this.gPaper = S('g', {}, this.world);
    this.gFrame = S('g', { class: 'dw-frame' }, this.world);
    this.gViews = S('g', {}, this.world);
    this.gItems = S('g', {}, this.world);
    this.gOv = S('g', { class: 'dw-ov' }, this.world);
    this.hint = el('div', { class: 'dw-hint', hidden: true }); host.appendChild(this.hint);
    const zoom = el('div', { class: 'dw-zoom' }, [el('button', { title: 'Zoom to fit the sheet (F)', html: baseIcon('fit'), onclick: () => this.fit() })]);
    host.appendChild(zoom);
    const s = this.svg;
    s.addEventListener('pointerdown', (e) => this.onDown(e));
    s.addEventListener('pointermove', (e) => this.onMove(e));
    s.addEventListener('pointerup', (e) => this.onUp(e));
    s.addEventListener('pointercancel', (e) => this.onUp(e));
    s.addEventListener('pointerleave', () => { if (!this.drag) this.setHover(null); });
    s.addEventListener('wheel', (e) => this.onWheel(e), { passive: false });
    s.addEventListener('dblclick', (e) => this.onDbl(e));
    s.addEventListener('contextmenu', (e) => this.onContext(e));
    new ResizeObserver(() => { if (this.active && this.dw) { if (!this.userView) this.fit(); } }).observe(host);
  }

  onState(st) {
    if (!this.active || !st.drawing) return;
    const d = st.drawing;
    const ids = new Set([...d.views.map((v) => v.id), ...d.items.map((i) => i.id)]);
    this.sel = this.sel.filter((s) => ids.has(s.id));
    for (const id of [...this.geo.keys()]) if (!d.views.some((v) => v.id === id)) this.geo.delete(id);
    if (this.tool?.parent && !this.view(this.tool.parent)) this.setTool(null);
    const key = `${d.id}/${d.sheet}/${d.w}x${d.h}`;
    if (key !== this.sheetKey) { this.sheetKey = key; this.userView = false; this.fit(false); }
    this.render();
    this.emptyHint();
  }

  emptyHint() {
    let h = document.getElementById('dw-empty');
    const show = this.active && this.dw && !this.dw.views.length && !this.tool && !document.querySelector('.scrim');
    if (!show) { h?.remove(); return; }
    if (h) return;
    h = el('div', { id: 'dw-empty', class: 'dw-empty', html: '<b>Empty sheet</b><span><a>Insert a view</a> (I) of a part, a Part Studio or an assembly, then project, section and dimension it.</span>' });
    h.querySelector('a').onclick = () => this.insertDialog();
    document.getElementById('sheet').appendChild(h);
  }

  // ------------------------------------------------------------------ toolbar
  buildToolbar(tb) {
    this.tbBtns = {};
    const key = (id) => { const k = this.app.keys?.keyOf?.(id, 'drawing') ?? DRAWING_SHORTCUTS.find((s) => s.id === id)?.key; return k ? ` (${k})` : ''; };
    const tool = (id, label, iconName, title, fn, cls = '') => {
      const b = el('button', { class: `tool ${cls}`, title: `${title}${key(`dwg.${id}`)}`, html: `${ic(iconName)}<span class="lbl">${label}</span>`, onclick: fn });
      this.tbBtns[id] = b; tb.appendChild(b); return b;
    };
    const sep = () => tb.appendChild(el('div', { class: 'tb-sep' }));
    tool('view', 'Insert view', 'dwg_view', 'Insert a view of a part, a Part Studio or an assembly', () => this.insertDialog(), 'primary');
    tool('projected', 'Projected', 'dwg_projected', 'Projected view: pull a view off another one', () => this.setTool('projected'));
    tool('section', 'Section', 'dwg_section', 'Section view: cut a view along a line', () => this.setTool('section'));
    tool('detail', 'Detail', 'dwg_detail', 'Detail view: enlarge a circle of a view', () => this.setTool('detail'));
    sep();
    tool('dim', 'Dimension', 'dwg_dim', 'Dimension: length, distance, diameter, radius, angle', () => this.setTool('dim'));
    tool('callout', 'Hole callout', 'dwg_callout', 'Hole callout: size, depth and count of a hole', () => this.setTool('callout'));
    tool('note', 'Note', 'dwg_note', 'Note, with a leader when it starts on geometry', () => this.setTool('note'));
    tool('cmark', 'Centre mark', 'dwg_cmark', 'Centre mark on a circle', () => this.setTool('cmark'));
    tool('cline', 'Centreline', 'dwg_cline', 'Centreline of a hole seen from the side, or between two edges', () => this.setTool('cline'));
    sep();
    const tables = el('button', { class: 'tool', title: 'Parts list, balloons, hole table', html: `${ic('dwg_bom')}<span class="lbl">Tables</span><span class="car">${baseIcon('chevron')}</span>` });
    tables.onclick = () => menu(tables, [
      { label: 'Parts list (BOM) of the selected view', icon: mi('dwg_bom', 'table'), fn: () => this.addTable('bom') },
      { label: 'Balloon', icon: mi('dwg_balloon', 'table'), key: this.keyLabel('dwg.balloon'), fn: () => this.setTool('balloon') },
      { label: 'Hole table of the selected view', icon: mi('dwg_holes', 'table'), fn: () => this.addTable('holetable') },
    ]);
    tb.appendChild(tables);
    const sheet = el('button', { class: 'tool', title: 'Sheet size and scale, title block, sheets', html: `${ic('dwg_sheet')}<span class="lbl">Sheet</span><span class="car">${baseIcon('chevron')}</span>` });
    sheet.onclick = () => menu(sheet, [
      { label: 'Sheet properties…', icon: mi('dwg_sheet'), fn: () => this.sheetDialog() },
      { label: 'Title block…', icon: mi('dwg_titleblock'), fn: () => this.titleDialog() },
      '-',
      { label: 'Add a sheet', icon: 'plus', fn: () => this.op('dwg_add_sheet', {}) },
    ]);
    tb.appendChild(sheet);
    sep();
    const exp = el('button', { class: 'tool', title: 'Export the drawing', html: `${baseIcon('export')}<span class="lbl">Export</span><span class="car">${baseIcon('chevron')}</span>` });
    exp.onclick = () => menu(exp, [
      { label: 'PDF (all sheets)', icon: 'export', fn: () => this.exportAs('pdf') },
      { label: 'DXF (this sheet, true size)', icon: 'export', fn: () => this.exportAs('dxf') },
      { label: 'SVG (this sheet)', icon: 'export', fn: () => this.exportAs('svg') },
      '-',
      { label: 'Print…', icon: mi('dwg_print', 'export'), key: this.keyLabel('dwg.print'), fn: () => this.print() },
    ]);
    tb.appendChild(exp);
    this.markTools();
  }

  keyLabel(id) { return (this.app.keys?.keyOf?.(id, 'drawing') ?? DRAWING_SHORTCUTS.find((s) => s.id === id)?.key) || undefined; }

  markTools() {
    for (const [id, b] of Object.entries(this.tbBtns)) b.classList.toggle('on', this.tool?.name === id || (id === 'view' && this.tool?.name === 'place'));
  }

  // ------------------------------------------------------------------ left panel
  renderPanel(host) {
    this.host = host;
    const d = this.dw; if (!d) return;
    const head = (title, key, actions = []) => {
      const h = el('div', { class: 'sec-h' });
      const chev = el('button', { html: baseIcon('chevron'), title: 'Collapse', style: this.open[key] ? '' : 'transform:rotate(-90deg)' });
      chev.onclick = () => { this.open[key] = !this.open[key]; this.app.tree.render(); };
      h.appendChild(chev); h.appendChild(el('span', { html: title })); h.appendChild(el('span', { class: 'fill' }));
      for (const x of actions) h.appendChild(el('button', { html: x.html, title: x.title, onclick: x.fn }));
      return h;
    };
    host.appendChild(head(`Sheets <span class="cnt">(${d.sheets.length})</span>`, 'sheets', [{ html: baseIcon('plus'), title: 'Add a sheet', fn: () => this.op('dwg_add_sheet', {}) }]));
    if (this.open.sheets) {
      for (const s of d.sheets) {
        const row = el('div', { class: 'row dw-row' + (s.id === d.sheet ? ' dw-cur' : '') });
        row.appendChild(el('span', { class: 'ico', html: ic('dwg_sheet') }));
        row.appendChild(el('span', { class: 'name', text: s.name, title: `${s.name}  ·  ${s.size}${s.size === 'custom' ? '' : ` ${s.orientation}`}  ·  ${s.scale}` }));
        row.appendChild(el('span', { class: 'ms', text: `${s.size === 'custom' ? `${s.w}x${s.h}` : s.size} · ${s.scale}` }));
        row.onclick = () => { if (s.id !== d.sheet) this.op('dwg_set_sheet', { id: s.id }); };
        row.ondblclick = () => this.sheetDialog(s.id);
        row.oncontextmenu = (e) => { e.preventDefault(); menu({ x: e.clientX, y: e.clientY }, [
          { head: s.name },
          { label: 'Properties…', icon: mi('dwg_sheet'), fn: () => this.sheetDialog(s.id) },
          { label: 'Title block…', icon: mi('dwg_titleblock'), fn: () => this.titleDialog() },
          '-',
          { label: 'Delete sheet', icon: 'delete', danger: true, disabled: d.sheets.length < 2, fn: () => this.op('dwg_delete_sheet', { id: s.id }) }]); };
        host.appendChild(row);
      }
    }
    host.appendChild(head(`Views <span class="cnt">(${d.views.length})</span>`, 'views', [{ html: baseIcon('plus'), title: 'Insert a view (I)', fn: () => this.insertDialog() }]));
    if (this.open.views) {
      if (!d.views.length) host.appendChild(el('div', { class: 'empty', text: 'No views on this sheet yet.' }));
      const kids = (pid, depth) => {
        for (const v of d.views.filter((x) => (x.parent || null) === pid)) { host.appendChild(this.viewRow(v, depth)); kids(v.id, depth + 1); }
      };
      kids(null, 0);
      for (const v of d.views.filter((x) => x.parent && !this.view(x.parent))) host.appendChild(this.viewRow(v, 0));
    }
    host.appendChild(head(`Annotations <span class="cnt">(${d.items.length})</span>`, 'items'));
    if (this.open.items) {
      if (!d.items.length) host.appendChild(el('div', { class: 'empty', text: d.views.length ? 'Dimensions, notes and tables appear here.' : 'Insert a view first.' }));
      for (const it of d.items) host.appendChild(this.itemRow(it));
    }
    this.markRows();
  }

  viewRow(v, depth) {
    const icn = { base: 'dwg_view', projected: 'dwg_projected', section: 'dwg_section', detail: 'dwg_detail' }[v.kind] || 'dwg_view';
    const row = el('div', { class: 'row dw-row' + (depth ? (depth > 1 ? ' sub2' : ' sub') : '') + (v.status === 'missing' ? ' err-row' : '') }); row.dataset.id = v.id;
    row.appendChild(el('span', { class: 'ico', html: ic(icn) }));
    row.appendChild(el('span', { class: 'name', text: v.name, title: v.message ? `${v.name}: ${v.message}` : `${v.name}  ·  ${v.scale_text}` }));
    if (v.status !== 'ok') row.appendChild(el('span', { class: 'dot ' + (v.status === 'missing' ? 'error' : 'warn'), title: v.message }));
    else row.appendChild(el('span', { class: 'ms', text: v.scale_text }));
    row.appendChild(el('button', { class: 'act', html: baseIcon('dots'), title: 'More', onclick: (e) => { e.stopPropagation(); menu(e.currentTarget, this.viewMenu(v)); } }));
    row.onclick = (e) => this.select('view', v.id, e.shiftKey || e.ctrlKey);
    row.ondblclick = () => this.viewDialog(v.id);
    row.oncontextmenu = (e) => { e.preventDefault(); menu({ x: e.clientX, y: e.clientY }, this.viewMenu(v)); };
    row.onmouseenter = () => this.setHover({ kind: 'view', id: v.id });
    row.onmouseleave = () => this.setHover(null);
    return row;
  }

  itemRow(it) {
    const icn = { dim: 'dwg_dim', callout: 'dwg_callout', note: 'dwg_note', cmark: 'dwg_cmark', cline: 'dwg_cline', bom: 'dwg_bom', balloon: 'dwg_balloon', holetable: 'dwg_holes' }[it.type] || 'dwg_note';
    const row = el('div', { class: 'row dw-row' + (it.status === 'error' || it.status === 'lost' ? ' err-row' : '') }); row.dataset.id = it.id;
    row.appendChild(el('span', { class: 'ico', html: ic(icn) }));
    row.appendChild(el('span', { class: 'name', text: it.label, title: it.message ? `${it.label}: ${it.message}` : it.label }));
    if (it.status === 'error' || it.status === 'lost') row.appendChild(el('span', { class: 'dot error', title: it.message }));
    row.onclick = (e) => this.select('item', it.id, e.shiftKey || e.ctrlKey);
    row.ondblclick = () => this.itemDialog(it.id);
    row.oncontextmenu = (e) => { e.preventDefault(); menu({ x: e.clientX, y: e.clientY }, this.itemMenu(it)); };
    row.onmouseenter = () => this.setHover({ kind: 'item', id: it.id });
    row.onmouseleave = () => this.setHover(null);
    return row;
  }

  markRows() {
    if (!this.host) return;
    const on = new Set(this.sel.map((s) => s.id));
    for (const row of this.host.querySelectorAll('.row[data-id]')) row.classList.toggle('dw-sel', on.has(row.dataset.id));
  }

  // ------------------------------------------------------------------ menus
  viewMenu(v) {
    const scales = ['sheet', ...(this.dw.scales || [])];
    const canChild = v.kind !== 'detail' && v.status !== 'missing';
    return [
      { head: v.name },
      canChild ? { label: 'Projected view', icon: mi('dwg_projected'), key: this.keyLabel('dwg.projected'), fn: () => this.setTool('projected', { parent: v.id }) } : null,
      canChild ? { label: 'Section view', icon: mi('dwg_section'), key: this.keyLabel('dwg.section'), fn: () => this.setTool('section') } : null,
      v.status !== 'missing' ? { label: 'Detail view', icon: mi('dwg_detail'), key: this.keyLabel('dwg.detail'), fn: () => this.setTool('detail') } : null,
      '-',
      { label: 'Show hidden lines', icon: v.hidden ? 'check' : 'blank', fn: () => this.op('dwg_update_view', { id: v.id, hidden: !v.hidden }) },
      { label: 'Show tangent edges', icon: v.tangent ? 'check' : 'blank', fn: () => this.op('dwg_update_view', { id: v.id, tangent: !v.tangent }) },
      v.kind === 'section' ? { label: 'Flip the direction', icon: 'blank', fn: () => this.op('dwg_update_view', { id: v.id, flip: true }) } : null,
      (v.kind === 'base' || v.kind === 'detail') ? { label: `Scale: ${v.own_scale || 'sheet'} ▸`, icon: 'blank', keep: true, fn: () => {
        const row = document.querySelector('#menu-host .menu'); const r = row?.getBoundingClientRect();
        menu({ x: r ? r.right - 40 : 300, y: r ? r.top + 60 : 200 }, scales.map((s) => ({ label: s === 'sheet' ? (v.kind === 'detail' ? 'Twice the parent' : `Sheet scale (${this.dw.scale})`) : s, check: (v.own_scale || 'sheet') === s, fn: () => this.op('dwg_update_view', { id: v.id, scale: s === 'sheet' ? '' : s }) })));
      } } : null,
      '-',
      v.status !== 'missing' ? { label: 'Centre marks and centrelines', icon: mi('dwg_cmark'), fn: async () => { const r = await this.op('dwg_auto_centers', { view: v.id }); if (r) toast(r.ids?.length ? `${r.ids.length} centre mark${r.ids.length > 1 ? 's' : ''} added` : 'Nothing to mark in this view'); } } : null,
      v.status !== 'missing' ? { label: 'Parts list (BOM)', icon: mi('dwg_bom', 'table'), fn: () => this.addTable('bom', v.id) } : null,
      v.status !== 'missing' ? { label: 'Hole table', icon: mi('dwg_holes', 'table'), fn: () => this.addTable('holetable', v.id) } : null,
      '-',
      { label: 'Properties…', icon: 'edit', fn: () => this.viewDialog(v.id) },
      { label: 'Delete view', icon: 'delete', danger: true, key: 'Del', fn: () => this.op('dwg_delete', { ids: [v.id] }) },
    ];
  }

  itemMenu(it) {
    const editable = ['dim', 'note', 'callout'].includes(it.type);
    return [
      { head: it.label },
      editable ? { label: 'Edit…', icon: 'edit', fn: () => this.itemDialog(it.id) } : null,
      it.type === 'dim' && it.kind === 'linear' ? { label: 'Horizontal', check: it.mode === 'h', fn: () => this.op('dwg_update_item', { id: it.id, mode: 'h' }) } : null,
      it.type === 'dim' && it.kind === 'linear' ? { label: 'Vertical', check: it.mode === 'v', fn: () => this.op('dwg_update_item', { id: it.id, mode: 'v' }) } : null,
      it.type === 'dim' && it.kind === 'linear' ? { label: 'Aligned', check: it.mode === 'a', fn: () => this.op('dwg_update_item', { id: it.id, mode: 'a' }) } : null,
      it.type === 'dim' && (it.kind === 'diameter' || it.kind === 'radius') ? { label: it.kind === 'diameter' ? 'Show as radius' : 'Show as diameter', fn: () => this.op('dwg_update_item', { id: it.id, kind: it.kind === 'diameter' ? 'radius' : 'diameter' }) } : null,
      '-',
      { label: 'Delete', icon: 'delete', danger: true, key: 'Del', fn: () => this.op('dwg_delete', { ids: [it.id] }) },
    ];
  }

  // ------------------------------------------------------------------ selection
  select(kind, id, add = false) {
    const i = this.sel.findIndex((s) => s.id === id);
    if (add) { if (i >= 0) this.sel.splice(i, 1); else this.sel.push({ kind, id }); } else this.sel = i >= 0 && this.sel.length === 1 ? [] : [{ kind, id }];
    this.applySel();
  }

  applySel() {
    const on = new Set(this.sel.map((s) => s.id));
    for (const g of this.svg?.querySelectorAll('[data-id]') || []) g.classList.toggle('sel', on.has(g.dataset.id));
    this.markRows();
  }

  setHover(h) {
    if (this.hov?.id === h?.id) return;
    this.hov = h;
    for (const g of this.svg?.querySelectorAll('[data-id]') || []) g.classList.toggle('hov', !!h && g.dataset.id === h.id);
  }

  selectedView() { const s = this.sel.find((x) => x.kind === 'view'); return s ? this.view(s.id) : null; }

  // ------------------------------------------------------------------ the sheet on screen
  size() { const r = this.svg.getBoundingClientRect(); return [r.width || 800, r.height || 600, r.left, r.top]; }

  fit(render = true) {
    const d = this.dw; if (!d || !this.svg) return;
    const [W, H] = this.size();
    this.k = Math.max(0.05, Math.min((W - 70) / d.w, (H - 70) / d.h));
    this.tx = (W - this.k * d.w) / 2; this.ty = (H + this.k * d.h) / 2;
    this.userView = false;
    if (render) this.applyTransform();
  }

  applyTransform() {
    this.world.setAttribute('transform', `translate(${n4(this.tx)} ${n4(this.ty)}) scale(${n4(this.k)} ${n4(-this.k)})`);
    this.svg.style.setProperty('--dw-px', String(+(1 / this.k).toFixed(5)));
    if (this.tool) this.drawOverlay();
  }

  /** Sheet millimetres under a mouse event. */
  pt(e) { const [, , L, T] = this.size(); return [(e.clientX - L - this.tx) / this.k, (this.ty - (e.clientY - T)) / this.k]; }
  /** Page pixels of a sheet point (for tests and popups). */
  toPage(x, y) { const [, , L, T] = this.size(); return [L + this.tx + this.k * x, T + this.ty - this.k * y]; }

  /** Draw display-list primitives into an SVG group.  hit: also a wide invisible stroke to point at. */
  drawPrims(g, prims, hit = false) {
    const layers = this.dw?.layers || {};
    const strokes = new Map(), fills = new Map();
    let all = '';
    for (const p of prims || []) {
      const L = p.l || 'dim';
      if (p.k === 'text') {
        const t = S('text', { class: `l-${L}`, transform: `translate(${n4(p.p[0])} ${n4(p.p[1])}) scale(1 -1)${p.rot ? ` rotate(${n4(-p.rot)})` : ''}`,
          'font-size': n4(p.h / CAP), 'text-anchor': { s: 'start', m: 'middle', e: 'end' }[p.a || 's'] }, g);
        t.textContent = p.s;
        continue;
      }
      const d = primD(p);
      if (p.k === 'fill' || layers[L]?.fill) fills.set(L, (fills.get(L) || '') + d); else strokes.set(L, (strokes.get(L) || '') + d);
      all += d;
    }
    for (const [L, d] of strokes) this.strokePath(g, L, d);
    for (const [L, d] of fills) S('path', { class: `fill l-${L}`, d }, g);
    if (hit && all) S('path', { class: 'hit', d: all, style: 'stroke-width:calc(var(--dw-px) * 9px)' }, g);
  }

  strokePath(g, layer, d, cls = '') {
    const st = (this.dw?.layers || {})[layer] || { w: 0.18 };
    const p = S('path', { class: `l-${layer} ${cls}`, d, style: `stroke-width:max(${st.w}px, calc(var(--dw-px) * 0.85px))` }, g);
    if (st.dash) p.setAttribute('stroke-dasharray', st.dash.join(' '));
    return p;
  }

  render() {
    const d = this.dw; if (!d || !this.svg) return;
    this.applyTransform();
    this.gPaper.innerHTML = ''; this.gFrame.innerHTML = ''; this.gViews.innerHTML = ''; this.gItems.innerHTML = '';
    S('rect', { class: 'dw-paper', x: 0, y: 0, width: d.w, height: d.h }, this.gPaper);
    this.drawPrims(this.gFrame, d.frame);
    const tr = d.title_rect;
    const tg = S('g', { class: 'dw-title', 'data-title': '1' }, this.gFrame);
    S('rect', { class: 'hit', x: tr[0], y: tr[1], width: tr[2] - tr[0], height: tr[3] - tr[1] }, tg);
    this.viewEls = new Map();
    for (const v of d.views) this.viewEls.set(v.id, this.renderView(v));
    for (const v of d.views) {                        // cutting lines and detail circles belong to the parent they are drawn on
      if (!v.marks?.length) continue;
      const host = this.viewEls.get(v.parent) || this.gViews;
      const g = S('g', { class: 'dw-marks' }, host);
      this.drawPrims(g, v.marks);
    }
    this.itemEls = new Map();
    for (const it of d.items) this.itemEls.set(it.id, this.renderItem(it));
    this.applySel();
    if (this.tool) this.drawOverlay(); else this.gOv.innerHTML = '';
  }

  renderView(v) {
    const g = S('g', { class: 'dw-view' + (v.status === 'missing' ? ' err' : ''), 'data-id': v.id }, this.gViews);
    const b = v.box, m = 3;
    S('rect', { class: 'hit', x: b[0] - m, y: b[1] - m, width: b[2] - b[0] + 2 * m, height: b[3] - b[1] + 2 * m }, g);
    S('rect', { class: 'box', x: b[0] - m, y: b[1] - m, width: b[2] - b[0] + 2 * m, height: b[3] - b[1] + 2 * m, style: 'stroke-width:calc(var(--dw-px) * 1px)' }, g);
    const gg = S('g', { class: 'geom' }, g);
    const geo = this.geo.get(v.id);
    if (v.status !== 'missing') {
      if (geo) this.drawGeometry(gg, v, geo);                    // the last one known, until the new one arrives
      if (!geo || geo.rev !== v.rev) this.fetchGeometry(v);
    }
    this.drawPrims(S('g', { class: 'deco' }, g), v.deco);
    return g;
  }

  drawGeometry(gg, v, geo) {
    gg.innerHTML = '';
    const [ox, oy] = v.pos, s = v.scale;
    for (const layer of ['hidden', 'tangent', 'visible']) {
      const cs = geo.curves[layer]; if (!cs?.length) continue;
      let d = ''; for (const c of cs) d += curveD(c, ox, oy, s);
      this.strokePath(gg, layer, d);
    }
    if (geo.hatch?.length) {
      let d = ''; for (const h of geo.hatch) d += `M${n4(ox + s * h[0])} ${n4(oy + s * h[1])}L${n4(ox + s * h[2])} ${n4(oy + s * h[3])}`;
      this.strokePath(gg, 'hatch', d);
    }
  }

  async fetchGeometry(v) {
    if (this.pending.get(v.id) === v.rev) return;
    this.pending.set(v.id, v.rev);
    try {
      const g = await this.query({ action: 'geometry', view: v.id });
      if (this.pending.get(v.id) === v.rev) this.pending.delete(v.id);
      this.geo.set(v.id, g);
      const cur = this.view(v.id); const elv = this.viewEls?.get(v.id);
      if (cur && elv && elv.isConnected) this.drawGeometry(elv.querySelector('.geom'), cur, g);
    } catch (e) { this.pending.delete(v.id); console.warn('drawing geometry', e); }
  }

  /** Resolves when every view of the sheet has its current curves (for tests and screenshots). */
  async settled(timeout = 8000) {
    const t0 = performance.now();
    for (;;) {
      const d = this.dw;
      if (!d || d.views.every((v) => v.status === 'missing' || this.geo.get(v.id)?.rev === v.rev)) return true;
      if (performance.now() - t0 > timeout) return false;
      await new Promise((r) => setTimeout(r, 30));
    }
  }

  renderItem(it) {
    const g = S('g', { class: 'dw-item' + (it.status === 'lost' || it.status === 'error' ? ' lost' : ''), 'data-id': it.id }, this.gItems);
    if (it.box) S('rect', { class: 'hitbox', x: it.box[0], y: it.box[1], width: it.box[2] - it.box[0], height: it.box[3] - it.box[1] }, g);
    this.drawPrims(g, it.prims, true);
    return g;
  }

  // ------------------------------------------------------------------ pointer: pan, zoom, select, drag
  onWheel(e) {
    e.preventDefault();
    const [, , L, T] = this.size();
    const mx = e.clientX - L, my = e.clientY - T;
    const f = Math.exp(-e.deltaY * 0.0015);
    const k2 = Math.max(0.03, Math.min(400, this.k * f));
    const sx = (mx - this.tx) / this.k, sy = (this.ty - my) / this.k;
    this.k = k2; this.tx = mx - sx * k2; this.ty = my + sy * k2;
    this.userView = true;
    this.applyTransform();
  }

  targetOf(e) {
    // (the element under the mouse, not e.target: while a button is held the SVG has the pointer captured)
    const at = document.elementFromPoint(e.clientX, e.clientY);
    if (!at || !this.svg.contains(at)) return null;
    const t = at.closest('[data-id]');
    if (t) return { kind: t.classList.contains('dw-view') ? 'view' : 'item', id: t.dataset.id };
    if (at.closest('[data-title]')) return { kind: 'title' };
    return null;
  }

  onDown(e) {
    closeMenus();
    if (e.button === 1 || e.button === 2) {
      this.drag = { kind: 'pan', x: e.clientX, y: e.clientY, tx: this.tx, ty: this.ty, moved: false, button: e.button };
      this.svg.setPointerCapture(e.pointerId); e.preventDefault(); return;
    }
    if (e.button !== 0) return;
    const p = this.pt(e);
    if (this.tool) { this.toolClick(p, e); return; }
    const t = this.targetOf(e);
    if (!t || t.kind === 'title') { this.drag = { kind: 'none', t }; return; }
    this.drag = { kind: t.kind, id: t.id, start: p, x: e.clientX, y: e.clientY, moved: false, add: e.shiftKey || e.ctrlKey };
    this.svg.setPointerCapture(e.pointerId);
  }

  onMove(e) {
    const d = this.drag;
    if (d?.kind === 'pan') {
      if (!d.moved && Math.hypot(e.clientX - d.x, e.clientY - d.y) < 3) return;
      d.moved = true; this.svg.classList.add('panning');
      this.tx = d.tx + e.clientX - d.x; this.ty = d.ty + e.clientY - d.y; this.userView = true;
      this.applyTransform(); return;
    }
    const p = this.pt(e);
    if (this.tool) { this.toolMove(p, e); return; }
    if (d && (d.kind === 'view' || d.kind === 'item')) {
      if (!d.moved && Math.hypot(e.clientX - d.x, e.clientY - d.y) < 4) return;
      if (!d.moved) { d.moved = true; if (!this.sel.some((s) => s.id === d.id)) { this.sel = [{ kind: d.kind, id: d.id }]; this.applySel(); } this.svg.classList.add('moving'); }
      const delta = [p[0] - d.start[0], p[1] - d.start[1]];
      if (d.kind === 'view') this.dragView(d, delta); else this.dragItem(d, delta);
      return;
    }
    this.setHover(this.targetOf(e));
    this.svg.querySelector('.dw-title')?.classList.toggle('hov', this.targetOf(e)?.kind === 'title');
  }

  dragView(d, delta) {
    const v = this.view(d.id); if (!v) return;
    if (v.kind === 'projected' || v.kind === 'section') {         // these only slide along their projection direction
      let t = delta[0] * v.dir[0] + delta[1] * v.dir[1];
      t = Math.max(t, 1 - v.offset);
      delta = [t * v.dir[0], t * v.dir[1]];
    }
    d.delta = delta;
    const moved = new Set([v.id]);
    let grew = true;
    while (grew) { grew = false; for (const c of this.dw.views) if (c.parent && moved.has(c.parent) && !moved.has(c.id) && c.kind !== 'detail') { moved.add(c.id); grew = true; } }
    const tr = `translate(${n4(delta[0])} ${n4(delta[1])})`;
    for (const id of moved) this.viewEls.get(id)?.setAttribute('transform', tr);
    for (const it of this.dw.items) if (it.view && moved.has(it.view) && it.type !== 'bom' && it.type !== 'holetable') this.itemEls.get(it.id)?.setAttribute('transform', tr);
  }

  dragItem(d, delta) {
    const it = this.item(d.id); if (!it || !it.grip || it.type === 'cmark' || it.type === 'cline') return;
    d.at = [it.grip[0] + delta[0], it.grip[1] + delta[1]];
    if (it.type === 'bom' || it.type === 'holetable' || (it.type === 'note' && !it.a)) {       // rigid things just slide
      this.itemEls.get(it.id)?.setAttribute('transform', `translate(${n4(delta[0])} ${n4(delta[1])})`); return;
    }
    this.preview({ id: it.id, at: d.at }, (r) => {
      if (this.drag !== d || !r?.prims) return;
      const g = this.itemEls.get(it.id); if (!g) return;
      g.innerHTML = ''; this.drawPrims(g, r.prims, true);
    });
  }

  /** Ask the server to lay out an annotation; requests are coalesced so that only the newest one waits. */
  preview(body, done) {
    const pv = this.pv;
    pv.next = { body, done };
    if (pv.busy) return;
    const run = async () => {
      while (pv.next) {
        const job = pv.next; pv.next = null; pv.busy = true;
        try { job.done(await this.query({ action: 'preview', ...job.body })); } catch (err) { job.done(null, err); }
      }
      pv.busy = false;
    };
    run();
  }

  async onUp(e) {
    const d = this.drag; this.drag = null;
    this.svg.classList.remove('panning', 'moving');
    if (!d) return;
    try { this.svg.releasePointerCapture(e.pointerId); } catch { /* not captured */ }
    if (d.kind === 'pan') { if (!d.moved && d.button === 2) this.contextAt(e); return; }
    if (this.tool) return;
    if (d.kind === 'none') { if (!e.shiftKey && this.sel.length) { this.sel = []; this.applySel(); } return; }
    if (!d.moved) { this.select(d.kind, d.id, d.add); return; }
    if (d.kind === 'view' && d.delta) { await this.op('dwg_update_view', { id: d.id, delta: d.delta }); this.render(); }
    else if (d.kind === 'item' && d.at) { await this.op('dwg_update_item', { id: d.id, at: d.at }); this.render(); }
    else this.render();
  }

  onDbl(e) {
    if (this.tool) return;
    const t = this.targetOf(e);
    if (!t) return;
    if (t.kind === 'title') this.titleDialog();
    else if (t.kind === 'view') this.viewDialog(t.id);
    else this.itemDialog(t.id);
  }

  onContext(e) { e.preventDefault(); }

  contextAt(e) {
    if (this.tool) { this.setTool(null); return; }
    const t = this.targetOf(e);
    const at = { x: e.clientX, y: e.clientY };
    if (t?.kind === 'view') { const v = this.view(t.id); if (!this.sel.some((s) => s.id === v.id)) { this.sel = [{ kind: 'view', id: v.id }]; this.applySel(); } menu(at, this.viewMenu(v)); }
    else if (t?.kind === 'item') { const it = this.item(t.id); if (!this.sel.some((s) => s.id === it.id)) { this.sel = [{ kind: 'item', id: it.id }]; this.applySel(); } menu(at, this.itemMenu(it)); }
    else menu(at, [
      { label: 'Insert view…', icon: mi('dwg_view'), key: this.keyLabel('dwg.view'), fn: () => this.insertDialog() },
      { label: 'Sheet properties…', icon: mi('dwg_sheet'), fn: () => this.sheetDialog() },
      { label: 'Title block…', icon: mi('dwg_titleblock'), fn: () => this.titleDialog() },
      '-',
      { label: 'Zoom to fit', icon: 'fit', key: this.keyLabel('dwg.fit'), fn: () => this.fit() },
    ]);
  }

  // ------------------------------------------------------------------ tools
  setTool(name, opts = {}) {
    if (name && !this.dw) return;
    if (name && name !== 'place' && !this.dw.views.length) { toast('Insert a view first'); name = null; }
    this.tool = name ? { name, picks: [], stage: 0, hover: null, ...opts } : null;
    if (this.tool?.name === 'projected' && !this.tool.parent) {
      const v = this.selectedView();
      if (v && v.kind !== 'detail' && v.status !== 'missing') this.tool.parent = v.id;
      else if (this.dw.views.length === 1) this.tool.parent = this.dw.views[0].id;
    }
    if (this.tool?.parent) this.tool.stage = 1;
    this.svg?.classList.toggle('tool', !!this.tool);
    if (this.hint) { this.hint.hidden = !this.tool; if (this.tool) this.hint.innerHTML = `${TOOLS[this.tool.name].hint} &nbsp;·&nbsp; Esc to finish`; }
    if (this.gOv) this.gOv.innerHTML = '';
    this.setHover(null);
    this.markTools();
    this.emptyHint();
  }

  /** The view whose box (grown a little) holds a sheet point; the smallest one wins. */
  viewAt(p, grow = 6) {
    let best = null, ba = 1e18;
    for (const v of this.dw.views) {
      if (v.status === 'missing') continue;
      const b = v.box, m = grow / this.k + 2;
      if (p[0] < b[0] - m || p[0] > b[2] + m || p[1] < b[1] - m || p[1] > b[3] + m) continue;
      const a = (b[2] - b[0]) * (b[3] - b[1]);
      if (a < ba) { best = v; ba = a; }
    }
    return best;
  }

  /** Nearest thing of the view geometry under a sheet point.  want: {points, lines, circles, axes, view?} */
  snapAt(p, want) {
    const views = want.view ? [this.view(want.view)].filter(Boolean) : this.dw.views.filter((v) => v.status !== 'missing');
    let best = null;
    for (const v of views) {
      const geo = this.geo.get(v.id); if (!geo) continue;
      const b = v.box, m = 10 / this.k;
      if (!want.view && (p[0] < b[0] - m || p[0] > b[2] + m || p[1] < b[1] - m || p[1] > b[3] + m)) continue;
      const s = v.scale, u = (p[0] - v.pos[0]) / s, w = (p[1] - v.pos[1]) / s;
      const px = this.k * s;                         // screen pixels per view millimetre
      // points win over curves when the cursor is about as near to both; a curve right under the cursor wins over a point 5 px away
      const take = (d, rank, o) => {
        const dp = d * px; if (dp > (rank ? 6 : 8)) return;
        const score = dp - (rank ? 0 : 4);
        if (!best || score < best.score) best = { ...o, rank, score, view: v.id };
      };
      const sn = geo.snap;
      if (want.points) {
        for (const q of sn.pts) take(Math.hypot(q[0] - u, q[1] - w), 0, { type: 'point', uv: [q[0], q[1]], pick: q[3] >= 0 ? { key: q[2], kind: 'vertex', index: q[3], geo: 'point' } : { p: [q[0], q[1]], geo: 'point' } });
        for (const l of sn.lines) { const mx = (l[0] + l[2]) / 2, my = (l[1] + l[3]) / 2; take(Math.hypot(mx - u, my - w), 0, { type: 'point', sub: 'mid', uv: [mx, my], pick: l[5] >= 0 ? { key: l[4], kind: 'edge', index: l[5], at: 'mid', geo: 'point' } : { p: [mx, my], geo: 'point', cut: false } }); }
        for (const c of sn.circles) take(Math.hypot(c[0] - u, c[1] - w), 0, { type: 'point', sub: 'center', uv: [c[0], c[1]], pick: { key: c[3], kind: 'edge', index: c[4], at: 'center', geo: 'point' } });
      }
      if (want.circles) for (const c of sn.circles) take(Math.abs(Math.hypot(c[0] - u, c[1] - w) - c[2]), 1, { type: 'circle', uv: [c[0], c[1]], r: c[2], pick: { key: c[3], kind: 'edge', index: c[4], geo: 'circle', arc: !c[5] } });
      if (want.lines) for (const l of sn.lines) take(segDist(u, w, l[0], l[1], l[2], l[3]), 1, { type: 'line', seg: l.slice(0, 4), pick: l[5] >= 0 ? { key: l[4], kind: 'edge', index: l[5], geo: 'line' } : { seg: l.slice(0, 4), geo: 'line' } });
      if (want.axes) for (const l of sn.axes) take(segDist(u, w, l[0], l[1], l[2], l[3]), 1, { type: 'axis', seg: l.slice(0, 4), pick: { key: l[4], kind: 'face', index: l[5], geo: 'axis' } });
    }
    return best;
  }

  samePick(a, b) { return a && b && a.view === b.view && JSON.stringify(a.pick) === JSON.stringify(b.pick); }

  toolWants(t) {
    switch (t.name) {
      case 'dim': return { points: true, lines: true, circles: true, axes: true, view: t.view };
      case 'callout': case 'cmark': return { circles: true, view: t.view };
      case 'cline': return { axes: true, lines: true, view: t.view };
      case 'note': return { points: true, view: t.view };
      case 'balloon': return { points: true, lines: true, circles: true };
      case 'section': case 'detail': return { points: true, view: t.parent };
      default: return null;
    }
  }

  placeable(t) { return t.picks.length >= 2 || (t.picks.length === 1 && t.picks[0].type !== 'point'); }

  toolMove(p, e) {
    const t = this.tool; if (!t) return;
    t.cursor = p;
    const want = this.toolWants(t);
    if (want && !((t.name === 'section' || t.name === 'detail') && t.stage >= 2)) {
      t.hover = this.snapAt(p, want);
      if (t.hover && t.picks.some((q) => this.samePick(q, t.hover))) t.hover = null;
    } else t.hover = null;
    if (t.name === 'projected' && t.stage === 0) this.setHover(this.viewAt(p) ? { kind: 'view', id: this.viewAt(p).id } : null);
    if ((t.name === 'dim' && this.placeable(t)) || (t.name === 'callout' && t.picks.length) || (t.name === 'note' && t.stage === 1) || (t.name === 'balloon' && t.picks.length)) {
      this.preview({ item: this.toolItem(t, p) }, (r) => { if (this.tool !== t) return; t.pv = r?.prims?.length ? r.prims : null; t.pvMsg = r?.status === 'error' ? r.message : ''; this.drawOverlay(); });
    }
    if (t.name === 'section' && t.stage === 1) t.b = this.sectionPoint(t, p, e);
    this.drawOverlay();
  }

  toolItem(t, p) {
    const base = { view: t.view, at: p };
    if (t.name === 'dim') return { type: 'dim', ...base, picks: t.picks.map((q) => q.pick) };
    if (t.name === 'callout') return { type: 'callout', ...base, picks: [t.picks[0].pick] };
    if (t.name === 'note') return { type: 'note', ...base, text: t.text || 'Note', picks: t.picks.length ? [t.picks[0].pick] : undefined, view: t.view || undefined };
    if (t.name === 'balloon') return { type: 'balloon', ...base, key: t.picks[0].pick.key };
    return null;
  }

  /** Second point of a cutting line: on a snap point, or straight across / up from the first one when nearly so. */
  sectionPoint(t, p, e) {
    const v = this.view(t.parent);
    let uv = t.hover ? t.hover.uv : [(p[0] - v.pos[0]) / v.scale, (p[1] - v.pos[1]) / v.scale];
    if (!e?.shiftKey && !t.hover) {
      const dx = uv[0] - t.a[0], dy = uv[1] - t.a[1];
      if (Math.abs(dy) < Math.abs(dx) * 0.14) uv = [uv[0], t.a[1]]; else if (Math.abs(dx) < Math.abs(dy) * 0.14) uv = [t.a[0], uv[1]];
    }
    return uv;
  }

  /** A click while a tool is active.  One at a time: a click that arrives while the last one is still being stored is dropped. */
  async toolClick(p, e) {
    if (this.clicking) return;
    this.clicking = true;
    try { return await this.toolStep(p, e); } finally { this.clicking = false; }
  }

  async toolStep(p, e) {
    const t = this.tool; if (!t) return;
    const h = t.hover;
    const fail = (m) => toast(m);
    if (t.name === 'place') {
      const r = await this.op('dwg_add_view', { ...t.spec, at: p });
      if (r) { this.sel = [{ kind: 'view', id: r.id }]; this.setTool('projected', { parent: r.id }); }       // as in Onshape: go on pulling projections off it
      return;
    }
    if (t.name === 'projected') {
      if (t.stage === 0) {
        const v = this.viewAt(p);
        if (!v) return fail('Click the view to project from');
        if (v.kind === 'detail') return fail('Project from a base, projected or section view');
        t.parent = v.id; t.stage = 1; this.setHover(null); this.drawOverlay(); return;
      }
      await this.op('dwg_add_view', { kind: 'projected', parent: t.parent, at: p });
      return;
    }
    if (t.name === 'section') {
      if (t.stage === 0) {
        const v = h ? this.view(h.view) : this.viewAt(p, 30);
        if (!v) return fail('Click the first point of the cutting line, across a view');
        if (v.kind === 'detail') return fail('Cut a base, projected or section view');
        t.parent = v.id; t.a = h ? h.uv : [(p[0] - v.pos[0]) / v.scale, (p[1] - v.pos[1]) / v.scale]; t.b = t.a; t.stage = 1;
      } else if (t.stage === 1) {
        t.b = this.sectionPoint(t, p, e);
        if (Math.hypot(t.b[0] - t.a[0], t.b[1] - t.a[1]) < 1e-6) return fail('The cutting line needs two different points');
        t.stage = 2;
      } else {
        const r = await this.op('dwg_add_view', { kind: 'section', parent: t.parent, line: { a: t.a, b: t.b }, at: p });
        if (r) this.setTool(null);
        return;
      }
      this.drawOverlay(); return;
    }
    if (t.name === 'detail') {
      if (t.stage === 0) {
        const v = h ? this.view(h.view) : this.viewAt(p);
        if (!v) return fail('Click the centre of the detail, in a view');
        t.parent = v.id; t.c = h ? h.uv : [(p[0] - v.pos[0]) / v.scale, (p[1] - v.pos[1]) / v.scale]; t.r = 0; t.stage = 1;
      } else if (t.stage === 1) {
        const v = this.view(t.parent);
        t.r = Math.hypot((p[0] - v.pos[0]) / v.scale - t.c[0], (p[1] - v.pos[1]) / v.scale - t.c[1]);
        if (t.r < 1e-6) return fail('Move away from the centre for the radius');
        t.stage = 2;
      } else {
        const r = await this.op('dwg_add_view', { kind: 'detail', parent: t.parent, circle: { c: t.c, r: t.r }, at: p });
        if (r) this.setTool(null);
        return;
      }
      this.drawOverlay(); return;
    }
    if (t.name === 'dim') {
      if (h && t.picks.length < 2) { t.picks.push(h); t.view = h.view; t.pv = null; this.toolMove(p, e); return; }
      if (!this.placeable(t)) return fail(t.picks.length ? 'Click a second point or edge' : 'Click an edge, a circle or a point of a view');
      return this.commit(t, this.toolItem(t, p));
    }
    if (t.name === 'callout') {
      if (!t.picks.length) { if (!h) return fail('Click the circle of a hole'); t.picks.push(h); t.view = h.view; this.toolMove(p, e); return; }
      return this.commit(t, this.toolItem(t, p));
    }
    if (t.name === 'cmark') {
      if (!h) return fail('Click a circle');
      return this.commit(t, { type: 'cmark', view: h.view, picks: [h.pick] });
    }
    if (t.name === 'cline') {
      if (!h) return fail('Click a hole seen from the side, or a straight edge');
      if (h.type === 'axis' && !t.picks.length) return this.commit(t, { type: 'cline', view: h.view, picks: [h.pick] });
      t.picks.push(h); t.view = h.view;
      if (t.picks.length === 2) return this.commit(t, { type: 'cline', view: t.view, picks: t.picks.map((q) => q.pick) });
      this.drawOverlay(); return;
    }
    if (t.name === 'balloon') {
      if (!t.picks.length) { if (!h || !h.pick.key) return fail('Click a part in a view'); t.picks.push(h); t.view = h.view; this.toolMove(p, e); return; }
      return this.commit(t, this.toolItem(t, p));
    }
    if (t.name === 'note') {
      if (t.stage === 0 && h) { t.picks.push(h); t.view = h.view; t.stage = 1; this.toolMove(p, e); return; }
      const v = t.view ? null : this.viewAt(p);
      const text = await this.textDialog('Note', '');
      if (text === null || !text.trim()) { t.picks = []; t.view = null; t.stage = 0; t.pv = null; this.drawOverlay(); return; }
      if (t.stage === 1) return this.commit(t, { ...this.toolItem(t, p), text });
      return this.commit(t, { type: 'note', text, at: p, view: v?.id });
    }
  }

  async commit(t, item) {
    const r = await this.op('dwg_add_item', { item });
    if (this.tool === t) { t.picks = []; t.view = null; t.stage = 0; t.pv = null; t.hover = null; this.drawOverlay(); }
    if (r?.id) { this.sel = [{ kind: 'item', id: r.id }]; this.applySel(); }
    return r;
  }

  /** Tool feedback: what is picked, what is under the cursor, the preview of what a click will make. */
  drawOverlay() {
    const g = this.gOv; if (!g) return;
    g.innerHTML = '';
    const t = this.tool; if (!t) return;
    const px = 1 / this.k;
    const sw = `stroke-width:${n4(1.4 * px)}`;
    const mark = (s, cls) => {
      const v = this.view(s.view); if (!v) return;
      const X = (u) => v.pos[0] + v.scale * u, Y = (w) => v.pos[1] + v.scale * w;
      if (s.type === 'point') {
        const r = 4.5 * px, x = X(s.uv[0]), y = Y(s.uv[1]);
        if (s.sub === 'center') S('circle', { class: cls, cx: x, cy: y, r, style: sw }, g);
        else if (s.sub === 'mid') S('path', { class: cls, d: `M${x - r} ${y - r}L${x + r} ${y - r}L${x} ${y + r}Z`, style: sw }, g);
        else S('rect', { class: cls, x: x - r, y: y - r, width: 2 * r, height: 2 * r, style: sw }, g);
      } else if (s.type === 'circle') S('circle', { class: 'hl', cx: X(s.uv[0]), cy: Y(s.uv[1]), r: v.scale * s.r, style: `stroke-width:${n4(2.4 * px)}` }, g);
      else S('path', { class: 'hl', d: `M${X(s.seg[0])} ${Y(s.seg[1])}L${X(s.seg[2])} ${Y(s.seg[3])}`, style: `stroke-width:${n4(2.4 * px)}${s.type === 'axis' ? `;stroke-dasharray:${n4(6 * px)} ${n4(3 * px)}` : ''}` }, g);
    };
    for (const s of t.picks) mark(s, 'picked');
    if (t.hover) mark(t.hover, 'snap');
    if (t.pv) { const pg = S('g', {}, g); this.drawPrims(pg, t.pv); }
    const c = t.cursor;
    if (t.name === 'place' && c) {
      const w = 70, h = 44;
      S('rect', { class: 'ghost', x: c[0] - w / 2, y: c[1] - h / 2, width: w, height: h, style: sw }, g);
    }
    if (t.name === 'projected' && t.stage === 1 && c) {
      const v = this.view(t.parent); if (!v) return;
      const b = v.box, cx = (b[0] + b[2]) / 2, cy = (b[1] + b[3]) / 2;
      S('rect', { class: 'hl', x: b[0], y: b[1], width: b[2] - b[0], height: b[3] - b[1], style: `stroke-width:${n4(1.2 * px)}` }, g);
      const dx = c[0] - cx, dy = c[1] - cy;
      const horiz = Math.abs(dx) >= Math.abs(dy);
      const x = horiz ? c[0] : cx, y = horiz ? cy : c[1];
      const w = b[2] - b[0], hh = b[3] - b[1];
      S('rect', { class: 'ghost', x: x - w / 2, y: y - hh / 2, width: w, height: hh, style: sw }, g);
      S('path', { class: 'guide', d: `M${cx} ${cy}L${x} ${y}`, style: `stroke-width:${n4(px)};stroke-dasharray:${n4(5 * px)} ${n4(4 * px)}` }, g);
    }
    if (t.name === 'section' && t.stage >= 1) {
      const v = this.view(t.parent); if (!v) return;
      const A = [v.pos[0] + v.scale * t.a[0], v.pos[1] + v.scale * t.a[1]], B = [v.pos[0] + v.scale * t.b[0], v.pos[1] + v.scale * t.b[1]];
      S('path', { class: 'guide', d: `M${A[0]} ${A[1]}L${B[0]} ${B[1]}`, style: `stroke-width:${n4(1.8 * px)};stroke-dasharray:${n4(10 * px)} ${n4(3 * px)} ${n4(2 * px)} ${n4(3 * px)}` }, g);
      if (t.stage === 2 && c) {
        const L = Math.hypot(B[0] - A[0], B[1] - A[1]) || 1, n = [-(B[1] - A[1]) / L, (B[0] - A[0]) / L];
        const side = ((c[0] - A[0]) * n[0] + (c[1] - A[1]) * n[1]) >= 0 ? 1 : -1;
        const dist = Math.abs((c[0] - A[0]) * n[0] + (c[1] - A[1]) * n[1]);
        const b = v.box, w = b[2] - b[0], hh = b[3] - b[1];
        const mx = (A[0] + B[0]) / 2 + side * n[0] * dist, my = (A[1] + B[1]) / 2 + side * n[1] * dist;
        S('rect', { class: 'ghost', x: mx - w / 2, y: my - hh / 2, width: w, height: hh, style: sw }, g);
      }
    }
    if (t.name === 'detail' && t.stage >= 1) {
      const v = this.view(t.parent); if (!v) return;
      const C = [v.pos[0] + v.scale * t.c[0], v.pos[1] + v.scale * t.c[1]];
      const r = t.stage === 1 && c ? Math.hypot(c[0] - C[0], c[1] - C[1]) : t.r * v.scale;
      S('circle', { class: 'guide', cx: C[0], cy: C[1], r, style: `fill:none;${sw}` }, g);
      if (t.stage === 2 && c) S('circle', { class: 'ghost', cx: c[0], cy: c[1], r: 2 * t.r * v.scale, style: sw }, g);
    }
  }

  // ------------------------------------------------------------------ commands
  run(id) {
    switch (id) {
      case 'dwg.view': return this.insertDialog();
      case 'dwg.projected': case 'dwg.section': case 'dwg.detail': case 'dwg.dim': case 'dwg.callout': case 'dwg.note': case 'dwg.cmark': case 'dwg.cline': case 'dwg.balloon':
        return this.setTool(this.tool?.name === id.slice(4) ? null : id.slice(4));
      case 'dwg.bom': return this.addTable('bom');
      case 'dwg.holetable': return this.addTable('holetable');
      case 'dwg.sheet': return this.sheetDialog();
      case 'dwg.title': return this.titleDialog();
      case 'dwg.addsheet': return this.op('dwg_add_sheet', {});
      case 'dwg.pdf': return this.exportAs('pdf');
      case 'dwg.dxf': return this.exportAs('dxf');
      case 'dwg.svg': return this.exportAs('svg');
      case 'dwg.print': return this.print();
      case 'dwg.fit': return this.fit();
      case 'dwg.hidden': { const v = this.selectedView(); if (!v) return toast('Select a view first'); return this.op('dwg_update_view', { id: v.id, hidden: !v.hidden }); }
      case 'dwg.delete': if (!this.sel.length) return toast('Select a view or an annotation first'); return this.op('dwg_delete', { ids: this.sel.map((s) => s.id) });
      default: return null;
    }
  }

  key(e) {
    if (!this.active || !this.dw) return false;
    if (e.key === 'Escape') {
      if (this.tool) {
        const t = this.tool;
        if (t.picks.length || (t.stage > 0 && !(t.name === 'projected'))) { t.picks = []; t.view = null; t.stage = t.name === 'projected' && t.parent ? 1 : 0; t.pv = null; if (t.name === 'section' || t.name === 'detail') t.parent = null; this.drawOverlay(); } else this.setTool(null);
        return true;
      }
      if (this.sel.length) { this.sel = []; this.applySel(); return true; }
      return false;
    }
    const cmd = commandFor(e, this.app);
    if (!cmd) return false;
    e.preventDefault();
    this.run(cmd);
    return true;
  }

  async addTable(type, vid = null) {
    const v = vid ? this.view(vid) : (this.selectedView() || (this.dw.views.length === 1 ? this.dw.views[0] : this.dw.views.find((x) => x.kind === 'base')));
    if (!v) return toast('Select a view first');
    const r = await this.op('dwg_add_item', { item: { type, view: v.id } });
    if (r?.id) { this.sel = [{ kind: 'item', id: r.id }]; this.applySel(); toast(type === 'bom' ? 'Parts list added: drag it and its balloons where you want them' : 'Hole table added: drag it where you want it', 'ok'); }
  }

  async exportAs(format) {
    try {
      const r = await this.query({ action: 'export', format, sheet: format === 'pdf' ? undefined : this.dw.sheet });
      toast(`Exported to ${r.path.replace(/^\/home\/[^/]+/, '~')}`, 'ok');
      return r.path;
    } catch (e) { toast(e.message, 'err'); return null; }
  }

  async print() {
    try {
      const r = await this.query({ action: 'svg', sheet: this.dw.sheet });
      document.getElementById('dw-print')?.remove();
      const frame = el('iframe', { id: 'dw-print', style: 'position:fixed;right:0;bottom:0;width:0;height:0;border:0' });
      document.body.appendChild(frame);
      const doc = frame.contentDocument;
      doc.open();
      doc.write(`<!DOCTYPE html><html><head><title>${esc(this.dw.name)}</title><style>@page{size:${r.w}mm ${r.h}mm;margin:0}html,body{margin:0}svg{display:block;width:${r.w}mm;height:${r.h}mm}</style></head><body>${r.svg}</body></html>`);
      doc.close();
      setTimeout(() => { frame.contentWindow.focus(); frame.contentWindow.print(); }, 150);
    } catch (e) { toast(e.message, 'err'); }
  }

  // ------------------------------------------------------------------ dialogs
  /** A small form in a modal.  fields: {id, label, value, type: text | select | check | area, options, placeholder, hint}.  Resolves to values or null. */
  form(title, fields, okLabel = 'OK', extra = null) {
    return new Promise((resolve) => {
      let done = false; const inputs = {};
      modal(title, (body, close, foot) => {
        const box = el('div', { class: 'dw-form' }); body.appendChild(box);
        const ok = () => { done = true; const out = {}; for (const [k, i] of Object.entries(inputs)) out[k] = i.type === 'checkbox' ? i.checked : i.value; close(); resolve(out); };
        let grid = null;
        for (const f of fields) {
          if (f.sep) { grid = null; box.appendChild(el('div', { class: 'hint', text: f.sep })); continue; }
          let inp;
          if (f.type === 'check') {
            inp = el('input', { type: 'checkbox', checked: !!f.value });
            (f.half && grid ? grid : box).appendChild(el('label', { class: 'chk' }, [inp, f.label]));
            inputs[f.id] = inp; continue;
          }
          if (f.type === 'select') { inp = el('select', {}, f.options.map((o) => el('option', { value: o.value ?? o, text: o.label ?? o }))); inp.value = f.value ?? ''; }
          else if (f.type === 'area') inp = el('textarea', { value: f.value ?? '', placeholder: f.placeholder || '', spellcheck: false });
          else inp = el('input', { type: 'text', value: f.value ?? '', placeholder: f.placeholder || '' });
          inputs[f.id] = inp;
          const fld = el('div', { class: 'fld' }, [el('label', { text: f.label }), inp, f.hint ? el('span', { class: 'hint', text: f.hint }) : null]);
          if (f.half) { if (!grid) { grid = el('div', { class: 'two' }); box.appendChild(grid); } grid.appendChild(fld); } else { grid = null; box.appendChild(fld); }
          inp.addEventListener('keydown', (e) => { e.stopPropagation(); if (e.key === 'Enter' && (f.type !== 'area' || e.ctrlKey)) { e.preventDefault(); ok(); } if (e.key === 'Escape') close(); });
        }
        extra?.(box, inputs);
        foot.appendChild(el('button', { class: 'btn', text: 'Cancel', onclick: close }));
        foot.appendChild(el('button', { class: 'btn primary', text: okLabel, onclick: ok }));
        setTimeout(() => { const first = Object.values(inputs).find((i) => i.type !== 'checkbox' && i.tagName !== 'SELECT') || Object.values(inputs)[0]; first?.focus(); first?.select?.(); }, 30);
      }, { onClose: () => { if (!done) resolve(null); this.emptyHint(); } });
    });
  }

  async textDialog(title, value) {
    const v = await this.form(title, [{ id: 'text', label: 'Text (Ctrl+Enter to accept)', type: 'area', value }], 'OK');
    return v ? v.text : null;
  }

  async insertDialog() {
    if (!this.dw || document.querySelector('.scrim')) return;
    this.setTool(null);
    let src;
    try { src = await this.query({ action: 'sources' }); } catch (e) { toast(e.message, 'err'); return; }
    const d = this.dw;
    const first = src.studios.find((s) => s.tab === src.current && s.parts.length) || src.studios.find((s) => s.parts.length);
    const st = { type: first ? 'studio' : (src.assemblies[0] ? 'assembly' : 'studio'), tab: first?.tab || src.assemblies[0]?.tab || null, bodies: new Set(), orient: 'front', scale: '', hidden: false, config: '' };
    document.getElementById('dw-empty')?.remove();
    modal('Insert view', (body, close, foot) => {
      const box = el('div', { class: 'dw-form' }); body.appendChild(box);
      const list = el('div', { class: 'dw-src' });
      const cfgFld = el('div', { class: 'fld' });
      const draw = () => {
        list.innerHTML = '';
        for (const s of src.studios) {
          const whole = st.type === 'studio' && st.tab === s.tab && !st.bodies.size;
          const h = el('div', { class: 'dw-src-h' + (whole ? ' on' : ''), html: `${baseIcon('part')}<span>${esc(s.name)}</span><span class="cnt">${s.error ? 'error' : `${s.parts.length} part${s.parts.length === 1 ? '' : 's'}`}</span>`, title: s.error || 'The whole Part Studio (new parts are added to the view)' });
          h.onclick = () => { st.type = 'studio'; st.tab = s.tab; st.bodies.clear(); st.config = ''; draw(); };
          list.appendChild(h);
          for (const p of s.parts) {
            const on = st.type === 'studio' && st.tab === s.tab && st.bodies.has(p.body);
            const row = el('div', { class: 'dw-src-p' + (on ? ' on' : ''), text: p.name, title: 'Only this part (click more parts to add them)' });
            row.onclick = () => { if (st.type !== 'studio' || st.tab !== s.tab) { st.type = 'studio'; st.tab = s.tab; st.bodies.clear(); st.config = ''; } if (st.bodies.has(p.body)) st.bodies.delete(p.body); else st.bodies.add(p.body); draw(); };
            row.ondblclick = () => { st.type = 'studio'; st.tab = s.tab; st.bodies = new Set([p.body]); place(); };
            list.appendChild(row);
          }
        }
        for (const a of src.assemblies) {
          const h = el('div', { class: 'dw-src-h' + (st.type === 'assembly' && st.tab === a.tab ? ' on' : ''), html: `${baseIcon('assembly')}<span>${esc(a.name)}</span><span class="cnt">${a.count} instance${a.count === 1 ? '' : 's'}</span>` });
          h.onclick = () => { st.type = 'assembly'; st.tab = a.tab; st.bodies.clear(); draw(); };
          list.appendChild(h);
        }
        if (!src.studios.some((s) => s.parts.length) && !src.assemblies.length) list.appendChild(el('div', { class: 'empty', text: 'This document has no parts yet. Model something in a Part Studio first.' }));
        cfgFld.innerHTML = '';
        const cur = st.type === 'studio' ? src.studios.find((s) => s.tab === st.tab) : null;
        if (cur?.configs?.length > 1) {
          const sel = el('select', {}, [el('option', { value: '', text: 'Follow the active configuration' }), ...cur.configs.map((c) => el('option', { value: c.id, text: c.name }))]);
          sel.value = st.config; sel.onchange = () => { st.config = sel.value; };
          cfgFld.appendChild(el('label', { text: 'Configuration' })); cfgFld.appendChild(sel);
        }
      };
      box.appendChild(el('div', { class: 'fld' }, [el('label', { text: 'What to show' }), list]));
      box.appendChild(cfgFld);
      const og = el('div', { class: 'dw-orient' });
      const order = ['front', 'top', 'right', 'back', 'bottom', 'left', 'iso', 'dimetric', 'trimetric'];
      const drawO = () => { og.innerHTML = ''; for (const o of order) og.appendChild(el('button', { class: st.orient === o ? 'on' : '', text: d.orients[o] || o, onclick: () => { st.orient = o; drawO(); } })); };
      drawO();
      box.appendChild(el('div', { class: 'fld' }, [el('label', { text: 'Orientation' }), og]));
      const scale = el('select', {}, [el('option', { value: '', text: d.views.length ? `Sheet scale (${d.scale})` : 'Automatic (sets the sheet scale)' }), ...d.scales.map((s) => el('option', { value: s, text: s }))]);
      scale.onchange = () => { st.scale = scale.value; };
      const hid = el('input', { type: 'checkbox' }); hid.onchange = () => { st.hidden = hid.checked; };
      box.appendChild(el('div', { class: 'two' }, [el('div', { class: 'fld' }, [el('label', { text: 'Scale' }), scale]), el('label', { class: 'chk', style: 'align-self:end;height:27px' }, [hid, 'Show hidden lines'])]));
      const place = () => {
        if (!st.tab) { toast('Pick a Part Studio, parts or an assembly'); return; }
        const spec = { kind: 'base', source: st.type === 'assembly' ? { type: 'assembly', tab: st.tab } : { type: 'studio', tab: st.tab, ...(st.bodies.size ? { bodies: [...st.bodies] } : {}), ...(st.config ? { config: st.config } : {}) },
          orient: st.orient, ...(st.scale ? { scale: st.scale } : {}), ...(st.hidden ? { hidden: true } : {}) };
        close();
        this.setTool('place', { spec });
      };
      draw();
      foot.appendChild(el('button', { class: 'btn', text: 'Cancel', onclick: close }));
      foot.appendChild(el('button', { class: 'btn primary', text: 'Place on the sheet', onclick: place }));
    }, { onClose: () => this.emptyHint() });
  }

  async viewDialog(id) {
    const v = this.view(id); if (!v) return;
    const d = this.dw;
    const fields = [{ id: 'label', label: 'Label (shown under the view)', value: v.label || '', placeholder: v.kind === 'section' ? `SECTION ${v.letter}-${v.letter}` : v.kind === 'detail' ? `DETAIL ${v.letter}` : 'none' }];
    if (v.kind === 'base') fields.push({ id: 'orient', label: 'Orientation', type: 'select', half: true, value: v.orient, options: Object.entries(d.orients).map(([value, label]) => ({ value, label })) });
    if (v.kind === 'base' || v.kind === 'detail') fields.push({ id: 'scale', label: 'Scale', type: 'select', half: true, value: v.own_scale || '', options: [{ value: '', label: v.kind === 'detail' ? 'Twice the parent' : `Sheet scale (${d.scale})` }, ...d.scales.map((s) => ({ value: s, label: s }))] });
    if (v.kind === 'section' || v.kind === 'detail') fields.push({ id: 'letter', label: 'Letter', half: true, value: v.letter || '' });
    let cfgs = null;
    if (v.kind === 'base' && v.source?.type !== 'assembly') {
      try { const src = await this.query({ action: 'sources' }); cfgs = src.studios.find((s) => s.tab === v.source.tab)?.configs; } catch { /* no picker */ }
      if (cfgs?.length > 1) fields.push({ id: 'config', label: 'Configuration', type: 'select', half: true, value: v.source.config || '', options: [{ value: '', label: 'Follow the active one' }, ...cfgs.map((c) => ({ value: c.id, label: c.name }))] });
    }
    fields.push({ id: 'hidden', label: 'Show hidden lines', type: 'check', value: v.hidden }, { id: 'tangent', label: 'Show tangent edges', type: 'check', value: v.tangent },
      { id: 'show_label', label: 'Show the view label', type: 'check', value: v.show_label ?? (v.kind === 'section' || v.kind === 'detail' || !!v.label) });
    const r = await this.form(v.name, fields, 'Apply');
    if (!r) return;
    const a = { id: v.id, label: r.label.trim(), hidden: r.hidden, tangent: r.tangent };
    const defShow = v.kind === 'section' || v.kind === 'detail' || !!a.label;
    if (r.show_label !== defShow || v.show_label !== undefined && v.show_label !== null) a.show_label = r.show_label;
    if (r.orient && r.orient !== v.orient) a.orient = r.orient;
    if (r.scale !== undefined && r.scale !== (v.own_scale || '')) a.scale = r.scale;
    if (r.letter !== undefined && r.letter.trim() && r.letter.trim() !== v.letter) a.letter = r.letter.trim().toUpperCase();
    if (r.config !== undefined && r.config !== (v.source.config || '')) a.config = r.config;
    this.op('dwg_update_view', a);
  }

  async itemDialog(id) {
    const it = this.item(id); if (!it) return;
    if (it.type === 'note') {
      const t = await this.textDialog('Note', it.text || '');
      if (t !== null && t.trim()) this.op('dwg_update_item', { id, text: t });
      return;
    }
    if (it.type === 'callout') {
      const r = await this.form('Hole callout', [{ id: 'text', label: 'Text', type: 'area', value: it.text || '', placeholder: it.shown || '', hint: 'Empty: made from the model.  <> stands for the first line of the model text.' }], 'Apply');
      if (r) this.op('dwg_update_item', { id, text: r.text });
      return;
    }
    if (it.type !== 'dim') return;
    const angle = it.kind === 'angle';
    const tol = it.tol || {};
    const fields = [
      { id: 'text', label: 'Text override', value: it.text || '', placeholder: it.shown || '', hint: '<> stands for the measured value, e.g.  2x <>  or  <> TYP' },
      { id: 'precision', label: 'Decimals', type: 'select', half: true, value: it.precision ?? '', options: [{ value: '', label: `Default (${angle ? 1 : this.dw.style.precision})` }, 0, 1, 2, 3, 4, 5].map((o) => (typeof o === 'number' ? { value: String(o), label: String(o) } : o)) },
    ];
    if (it.kind === 'linear') fields.push({ id: 'mode', label: 'Direction', type: 'select', half: true, value: it.mode || 'a', options: [{ value: 'h', label: 'Horizontal' }, { value: 'v', label: 'Vertical' }, { value: 'a', label: 'Aligned' }] });
    fields.push({ id: 'tt', label: 'Tolerance', type: 'select', half: true, value: tol.type || '', options: [{ value: '', label: 'None' }, { value: 'sym', label: 'Symmetric  ±' }, { value: 'dev', label: 'Deviation  +/-' }, { value: 'lim', label: 'Limits' }] },
      { id: 'plus', label: `Upper (+)${angle ? ' deg' : ` ${this.dw.units}`}`, half: true, value: tol.plus ?? '' }, { id: 'minus', label: `Lower (-)${angle ? ' deg' : ` ${this.dw.units}`}`, half: true, value: tol.minus ?? '', placeholder: 'same as upper' });
    const r = await this.form(`Dimension ${it.shown || ''}`, fields, 'Apply');
    if (!r) return;
    const a = { id, text: r.text, precision: r.precision === '' ? null : +r.precision };
    if (r.mode) a.mode = r.mode;
    const plus = parseFloat(r.plus), minus = parseFloat(r.minus);
    a.tol = r.tt && plus > 0 || (r.tt && minus > 0) ? { type: r.tt, plus: Number.isFinite(plus) ? Math.abs(plus) : 0, ...(Number.isFinite(minus) ? { minus: Math.abs(minus) } : {}) } : null;
    if (r.tt && !a.tol) toast('Give the tolerance a value');
    this.op('dwg_update_item', a);
  }

  async sheetDialog(id = null) {
    const d = this.dw; const s = d.sheets.find((x) => x.id === (id || d.sheet)); if (!s) return;
    const r = await this.form('Sheet properties', [
      { id: 'name', label: 'Name', value: s.name },
      { id: 'size', label: 'Size', type: 'select', half: true, value: s.size, options: [...d.sizes, { value: 'custom', label: 'Custom' }] },
      { id: 'orientation', label: 'Orientation', type: 'select', half: true, value: s.orientation, options: [{ value: 'landscape', label: 'Landscape' }, { value: 'portrait', label: 'Portrait' }] },
      { id: 'w', label: 'Custom width (mm)', half: true, value: s.size === 'custom' ? s.w : '' }, { id: 'h', label: 'Custom height (mm)', half: true, value: s.size === 'custom' ? s.h : '' },
      { id: 'scale', label: 'Sheet scale', half: true, value: s.scale, hint: '1:1, 1:2, 2:1 …' },
      { sep: 'For the whole drawing' },
      { id: 'projection', label: 'Projection', type: 'select', half: true, value: d.projection, options: [{ value: 'third', label: 'Third angle' }, { value: 'first', label: 'First angle' }] },
      { id: 'precision', label: 'Decimals of dimensions', type: 'select', half: true, value: String(d.style.precision), options: ['0', '1', '2', '3', '4', '5'] },
      { id: 'text_h', label: 'Text height (mm)', half: true, value: d.style.text_h },
    ], 'Apply');
    if (!r) return;
    const a = { id: s.id };
    if (r.name.trim() && r.name.trim() !== s.name) a.name = r.name.trim();
    if (r.size !== s.size) a.size = r.size;
    if (r.orientation !== s.orientation) a.orientation = r.orientation;
    if (r.size === 'custom') { a.w = parseFloat(r.w) || s.w; a.h = parseFloat(r.h) || s.h; }
    if (r.scale.trim() && r.scale.trim() !== s.scale) a.scale = r.scale.trim();
    const o = {};
    if (r.projection !== d.projection) o.projection = r.projection;
    const st = {};
    if (+r.precision !== d.style.precision) st.precision = +r.precision;
    if (parseFloat(r.text_h) > 0 && parseFloat(r.text_h) !== d.style.text_h) st.text_h = parseFloat(r.text_h);
    if (Object.keys(st).length) o.style = st;
    if (Object.keys(a).length > 1) await this.op('dwg_update_sheet', a);
    if (Object.keys(o).length) await this.op('dwg_set_options', o);
  }

  async titleDialog() {
    const d = this.dw;
    const fields = d.fields.map(([id, label], i) => ({ id, label, half: i > 0, value: d.props[id].set ? d.props[id].value : '', placeholder: d.props[id].auto || '' }));
    fields.push({ sep: 'Empty fields are filled in from the document (shown in grey).' });
    const r = await this.form('Title block', fields, 'Apply');
    if (!r) return;
    const props = {};
    for (const [id] of d.fields) if ((r[id] || '') !== (d.props[id].set ? d.props[id].value : '')) props[id] = r[id];
    if (Object.keys(props).length) this.op('dwg_set_props', { props });
  }
}

function segDist(px, py, x1, y1, x2, y2) {
  const dx = x2 - x1, dy = y2 - y1, L2 = dx * dx + dy * dy;
  const t = L2 < 1e-18 ? 0 : Math.max(0, Math.min(1, ((px - x1) * dx + (py - y1) * dy) / L2));
  return Math.hypot(px - x1 - t * dx, py - y1 - t * dy);
}
