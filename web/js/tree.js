// Left panel: variables, feature list (with rollback bar), parts.
import { icon } from './icons.js';
import { el, esc, menu, modal, promptModal, toast, fmt } from './ui.js';
import * as api from './api.js';

const COLORS = ['#8fa3b8', '#c9a36b', '#7fb08c', '#b98fb5', '#c98a80', '#7fb3bf', '#b5b072', '#9a96c9', '#3a3a3c', '#e9e6df', '#d94f4f', '#2f6fed', '#f59f00', '#2f9e5a'];

export class Tree {
  constructor(app, host) { this.app = app; this.host = host; this.selFeature = null; this.open = { vars: true, feats: true, parts: true, geom: true, configs: true }; }

  /** Everything the plane switch (P) covers: the three default planes and every plane feature that is built. */
  planeIds() { return ['top', 'front', 'right', ...Object.keys(this.app.state?.planes || {})]; }

  render() {
    const app = this.app, st = app.state; if (!st) return;
    if (app.mode === 'sim') { this.host.innerHTML = ''; app.sim.renderPanel(this.host); return; }
    if (app.ws) { this.host.innerHTML = ''; app.ws.renderPanel(this.host); return; }
    const scroll = this.host.scrollTop;
    this.host.innerHTML = '';
    // ---- configurations (only takes a line until there is more than one)
    const cf = st.doc.configs; const rows = cf?.rows || [{ id: 'default', name: 'Default' }];
    const chead = this.head(`Configurations${rows.length > 1 ? ` <span class="cnt">(${rows.length})</span>` : ''}`, 'configs', [{ ic: 'table', title: 'Configuration table: what varies, and its value in each configuration', fn: () => app.configTable() }]);
    this.host.appendChild(chead);
    if (this.open.configs && rows.length > 1) {
      const sel = el('select', { class: 'cfg-sel', title: 'The configuration that is showing' }, rows.map((r) => el('option', { value: r.id, text: r.name })));
      sel.value = cf.active; sel.onchange = () => app.op('config_activate', { id: sel.value });
      this.host.appendChild(el('div', { class: 'cfg-row' }, [sel]));
    }
    // ---- variables
    this.host.appendChild(this.head('Variables', 'vars', [{ ic: 'plus', title: 'Add a variable', fn: () => this.addVariable() }]));
    if (this.open.vars) {
      if (!st.variables.length) this.host.appendChild(el('div', { class: 'empty', text: 'Use #name in any dimension.' }));
      for (const v of st.variables) this.host.appendChild(this.varRow(v));
    }
    // ---- features
    this.host.appendChild(this.head(`Features <span class="cnt">(${st.doc.features.length})</span>`, 'feats', []));
    if (this.open.feats) {
      // default geometry (origin + the three planes), each with its own eye
      const pv = st.doc.plane_vis || {}; const shown = (id) => pv[id] !== false;
      const std = ['origin', 'top', 'front', 'right'];
      const anyShown = this.planeIds().some(shown);
      const grp = el('div', { class: 'row grp-row', html: `<span class="twist" style="${this.open.geom ? '' : 'transform:rotate(-90deg)'}">${icon('chevron')}</span><span class="ico">${icon('plane')}</span><span class="name">Default geometry</span>` });
      grp.onclick = () => { this.open.geom = !this.open.geom; this.render(); };
      grp.appendChild(el('button', { class: 'act' + (anyShown ? '' : ' keep'), html: icon(anyShown ? 'eye' : 'eyeoff'), title: anyShown ? 'Hide all planes (P)' : 'Show all planes (P)', onclick: (e) => { e.stopPropagation(); app.togglePlanes(); } }));
      this.host.appendChild(grp);
      if (this.open.geom) for (const id of std) {
        const name = id === 'origin' ? 'Origin' : `${id[0].toUpperCase()}${id.slice(1)}`;
        const vis = shown(id);
        const row = el('div', { class: 'row sub' + (vis ? '' : ' hidden-item'), html: `<span class="ico">${icon(id === 'origin' ? 'origin' : 'plane')}</span><span class="name">${name}</span>` });
        row.appendChild(el('button', { class: 'act' + (vis ? '' : ' keep'), html: icon(vis ? 'eye' : 'eyeoff'), title: vis ? 'Hide' : 'Show', onclick: (e) => { e.stopPropagation(); app.op('set_plane_visible', { id, visible: !vis }); } }));
        if (id !== 'origin') {
          row.dataset.plane = id;
          row.onclick = () => this.pickRef({ kind: 'plane', id });
          row.onmouseenter = () => app.viewport.setExternalHover({ kind: 'plane', id }); row.onmouseleave = () => app.viewport.setExternalHover(null);
          row.oncontextmenu = (e) => { e.preventDefault(); menu({ x: e.clientX, y: e.clientY }, [
            { label: 'Sketch on this plane', icon: 'sketch', fn: () => app.startFeature('sketch', { plane: [{ t: 'plane', id }] }) },
            { label: vis ? 'Hide' : 'Show', icon: vis ? 'eyeoff' : 'eye', fn: () => app.op('set_plane_visible', { id, visible: !vis }) },
            { label: 'Hide all planes', icon: 'eyeoff', key: 'P', fn: () => app.togglePlanes(false) }]); };
        }
        this.host.appendChild(row);
      }
      const feats = st.doc.features; const rb = st.doc.rollback ?? feats.length;
      if (feats.length > 12 || this.filter) {                 // long lists get a filter box (name or feature type)
        const fi = el('input', { type: 'text', class: 'feat-filter', placeholder: 'Filter features…', value: this.filter || '', spellcheck: false });
        fi.onkeydown = (e) => { e.stopPropagation(); if (e.key === 'Escape') { this.filter = ''; this.render(); } };
        fi.oninput = () => { this.filter = fi.value; this.render(); const n = this.host.querySelector('.feat-filter'); n.focus(); n.setSelectionRange(n.value.length, n.value.length); };
        this.host.appendChild(fi);
      }
      const q = (this.filter || '').trim().toLowerCase();
      feats.forEach((f, i) => {
        if (i === rb) this.host.appendChild(this.rollbar(i));
        if (q && !f.name.toLowerCase().includes(q) && !(app.def(f.type)?.name || f.type).toLowerCase().includes(q)) return;
        this.host.appendChild(this.featRow(f, i, i >= rb));
      });
      if (rb >= feats.length) this.host.appendChild(this.rollbar(feats.length));
    }
    // ---- parts, then surfaces and curves when there are any
    const all = st.bodies; const kindOf = (b) => (b.kind === 'surface' ? 'surf' : b.kind === 'curve' ? 'curve' : 'parts');
    for (const [key, title] of [['parts', 'Parts'], ['surf', 'Surfaces'], ['curve', 'Curves']]) {
      const list = all.filter((b) => kindOf(b) === key);
      if (key !== 'parts' && !list.length) continue;
      if (this.open[key] === undefined) this.open[key] = true;
      this.host.appendChild(this.head(`${title} <span class="cnt">(${list.length})</span>`, key, []));
      if (!this.open[key]) continue;
      if (!list.length) this.host.appendChild(el('div', { class: 'empty', text: 'Nothing yet. Start with a Sketch.' }));
      for (const b of list) this.host.appendChild(this.partRow(b));
    }
    this.host.scrollTop = scroll;
    this.markSelection();
  }

  head(title, key, actions) {
    const h = el('div', { class: 'sec-h' });
    const chev = el('button', { html: icon('chevron'), title: 'Collapse', style: this.open[key] ? '' : 'transform:rotate(-90deg)' });
    chev.onclick = () => { this.open[key] = !this.open[key]; this.render(); };
    h.appendChild(chev); h.appendChild(el('span', { html: title })); h.appendChild(el('span', { class: 'fill' }));
    for (const a of actions) h.appendChild(el('button', { html: icon(a.ic), title: a.title, onclick: a.fn }));
    return h;
  }

  // ------------------------------------------------------------------ variables
  varRow(v) {
    const app = this.app;
    const name = el('input', { class: 'vname', value: '#' + v.name, spellcheck: false });
    const expr = el('input', { value: v.expr, spellcheck: false });
    const val = el('div', { class: 'val' + (v.error ? ' err' : ''), text: v.error ? 'error' : (v.value === null ? '' : (v.dim === 'length' ? app.fmtLen(v.value) : `${fmt(v.value)}${v.dim === 'angle' ? '°' : ''}`)), title: v.error || '' });
    // commit on Enter and on leaving the box (not only on the browser's change event)
    const commitExpr = () => { const x = expr.value.trim(); if (x && x !== v.expr) { v.expr = x; app.op('set_variable', { name: v.name, expr: x }); } };
    const commitName = () => { const n = name.value.replace(/^#/, '').trim(); if (!n) app.op('delete_variable', { name: v.name }); else if (n !== v.name) { const old = v.name; v.name = n; app.op('rename_variable', { old, new: n }); } };
    expr.onkeydown = name.onkeydown = (e) => {
      e.stopPropagation();
      if (e.key === 'Enter') { (e.target === expr ? commitExpr : commitName)(); e.target.blur(); }
      if (e.key === 'Escape') { e.target.value = e.target === expr ? v.expr : '#' + v.name; e.target.blur(); }
    };
    expr.onblur = commitExpr; name.onblur = commitName;
    const row = el('div', { class: 'var-row' }, [name, expr, val]);
    row.oncontextmenu = (e) => { e.preventDefault(); menu({ x: e.clientX, y: e.clientY }, [{ label: `Delete #${v.name}`, icon: 'delete', danger: true, fn: () => app.op('delete_variable', { name: v.name }) }]); };
    return row;
  }

  async addVariable() {
    const v = await promptModal('New variable', [{ id: 'name', label: 'Name', value: '', placeholder: 'thickness' }, { id: 'expr', label: 'Value', value: '10 mm', placeholder: '10 mm, 1/4 in, #width / 2, 30 deg' }], 'Add');
    if (v && v.name.trim()) { this.open.vars = true; await this.app.op('set_variable', { name: v.name.replace(/^#/, '').trim(), expr: v.expr || '0' }); }
  }

  // ------------------------------------------------------------------ features
  featRow(f, i, rolled) {
    const app = this.app, st = app.state; const res = { ...(st.results[f.id] || {}) }; const d = app.def(f.type);
    const editing = st.edit?.fid === f.id;
    if (editing && res.info?.incomplete) res.status = 'ok';
    const cls = ['row']; if (rolled) cls.push('rolled'); if (f.suppressed) cls.push('suppressed'); if (res.status === 'error') cls.push('err-row');
    if (st.edit?.fid === f.id) cls.push('editing');
    const row = el('div', { class: cls.join(' '), draggable: true });
    row.dataset.fid = f.id;
    row.appendChild(el('span', { class: 'ico', html: icon(d?.icon || f.type) }));
    const rs = st.results[f.id] || {};
    row.appendChild(el('span', { class: 'name', text: f.name, title: rs.message && res.status !== 'ok' ? `${f.name}: ${rs.message}` : `${f.name}  ·  ${d?.name || f.type}  ·  ${rs.ms ?? 0} ms` }));
    if (res.status === 'error' || res.status === 'warn') row.appendChild(el('span', { class: 'dot ' + res.status, title: res.message }));
    if (f.type === 'plane' && !rolled) {
      const vis = (st.doc.plane_vis || {})[f.id] !== false;
      row.appendChild(el('button', { class: 'act' + (vis ? '' : ' keep'), html: icon(vis ? 'eye' : 'eyeoff'), title: vis ? 'Hide plane' : 'Show plane', onclick: (e) => { e.stopPropagation(); app.op('set_plane_visible', { id: f.id, visible: !vis }); } }));
    }
    if (f.type === 'sketch' && !rolled) {
      const vis = st.sketches[f.id]?.visible !== false;
      row.appendChild(el('button', { class: 'act' + (vis ? '' : ' keep'), html: icon(vis ? 'eye' : 'eyeoff'), title: vis ? 'Hide sketch' : 'Show sketch', onclick: (e) => { e.stopPropagation(); app.op('set_sketch_visible', { id: f.id, visible: !vis }); } }));
    }
    row.appendChild(el('button', { class: 'act', html: icon('dots'), title: 'More', onclick: (e) => { e.stopPropagation(); this.featMenu(f, i, e.currentTarget); } }));
    row.onclick = (e) => {
      if (app.field?.spec.kind === 'features') { app.field.toggleFeature(f.id); return; }
      if (f.type === 'sketch' && app.field && this.pickRef({ kind: 'sketch', id: f.id })) return;
      if (f.type === 'plane' && app.field && this.pickRef({ kind: 'plane', id: f.id })) return;
      if (f.type === 'axis' && app.field && this.pickRef({ kind: 'axis', id: f.id })) return;
      this.selFeature = this.selFeature === f.id ? null : f.id;
      if (f.type === 'sketch' && !app.field) { app.sel = this.selFeature ? [{ hit: { kind: 'sketch', id: f.id }, ref: { t: 'sketch', id: f.id } }] : []; app.selectionChanged(); }
      else if (f.type === 'plane' && !app.field) { app.sel = this.selFeature ? [{ hit: { kind: 'plane', id: f.id }, ref: { t: 'plane', id: f.id } }] : []; app.selectionChanged(); }
      this.markSelection();
    };
    row.ondblclick = () => app.editFeature(f.id);
    row.oncontextmenu = (e) => { e.preventDefault(); this.featMenu(f, i, { x: e.clientX, y: e.clientY }); };
    row.onmouseenter = () => this.hoverFeature(f, true); row.onmouseleave = () => this.hoverFeature(f, false);
    // drag to reorder
    row.ondragstart = (e) => { e.dataTransfer.setData('text/anvil-feature', f.id); e.dataTransfer.effectAllowed = 'move'; };
    row.ondragover = (e) => { if (e.dataTransfer.types.includes('text/anvil-feature')) { e.preventDefault(); row.classList.add('drop-above'); } };
    row.ondragleave = () => row.classList.remove('drop-above');
    row.ondrop = (e) => { row.classList.remove('drop-above'); const id = e.dataTransfer.getData('text/anvil-feature'); if (id && id !== f.id) { const from = app.state.doc.features.findIndex((x) => x.id === id); app.op('move_feature', { id, index: from < i ? i - 1 : i }); } };
    return row;
  }

  hoverFeature(f, on) {
    const vp = this.app.viewport;
    if (!on) { vp.setExternalHover(null); return; }
    if (f.type === 'sketch') vp.setExternalHover({ kind: 'sketch', id: f.id });
    else if (f.type === 'plane') vp.setExternalHover({ kind: 'plane', id: f.id });
  }

  featMenu(f, i, anchor) {
    const app = this.app; const n = app.state.doc.features.length; const rb = app.state.doc.rollback;
    menu(anchor, [
      { label: 'Edit', icon: 'rename', fn: () => app.editFeature(f.id) },
      { label: 'Rename', icon: 'rename', fn: () => this.rename(f) },
      { label: f.suppressed ? 'Unsuppress' : 'Suppress', icon: 'suppress', fn: () => app.op('update_feature', { id: f.id, suppressed: !f.suppressed }) },
      { label: 'Configure…', icon: 'table', fn: () => app.configureFeature(f) },
      '-',
      { label: 'Roll back to here', icon: 'roll', fn: () => app.op('set_rollback', { index: i + 1 }) },
      (rb !== null && rb !== undefined) ? { label: 'Roll to end', icon: 'roll', fn: () => app.op('set_rollback', { index: null }) } : null,
      f.type === 'sketch' ? { label: 'Use in Extrude', icon: 'extrude', fn: () => app.startFeature('extrude', { profile: [{ t: 'sketch', id: f.id }] }) } : null,
      '-',
      { label: 'Delete', icon: 'delete', danger: true, key: 'Del', fn: () => app.op('delete_feature', { id: f.id }) },
    ]);
  }

  rename(f) {
    const row = this.host.querySelector(`.row[data-fid="${f.id}"] .name`); if (!row) return;
    const inp = el('input', { class: 'rename', value: f.name });
    row.replaceWith(inp); inp.focus(); inp.select();
    const done = (ok) => { if (ok && inp.value.trim() && inp.value !== f.name) this.app.op('update_feature', { id: f.id, name: inp.value.trim() }); else this.render(); };
    inp.onkeydown = (e) => { e.stopPropagation(); if (e.key === 'Enter') done(true); if (e.key === 'Escape') done(false); };
    inp.onblur = () => done(true);
  }

  rollbar(index) {
    const app = this.app;
    const bar = el('div', { class: 'rollbar', title: 'Rollback bar: drag to see the model at an earlier step' });
    bar.onpointerdown = (e) => {
      e.preventDefault(); bar.setPointerCapture(e.pointerId);
      const rows = [...this.host.querySelectorAll('.row[data-fid]')];
      let target = index;
      bar.onpointermove = (ev) => {
        target = rows.length;
        for (let k = 0; k < rows.length; k++) { const r = rows[k].getBoundingClientRect(); if (ev.clientY < r.top + r.height / 2) { target = k; break; } }
        rows.forEach((r, k) => r.classList.toggle('rolled', k >= target));
      };
      bar.onpointerup = () => { bar.onpointermove = bar.onpointerup = null; app.op('set_rollback', { index: target >= rows.length ? null : target }); };
    };
    return bar;
  }

  deleteSelected() {
    if (this.selFeature && !this.app.dialog.active && !this.app.sketcher.active && this.app.feature(this.selFeature)) { const id = this.selFeature; this.selFeature = null; this.app.op('delete_feature', { id }); }
  }

  /** A click in the tree that stands for geometry (plane, sketch, part): goes to the active selection box or the selection. */
  pickRef(hit) {
    const app = this.app;
    if (app.field) { const k = app.pickKind(hit, app.field.spec.kinds); if (!k) return false; app.field.toggle(hit); return true; }
    const ref = app.refFromHit(hit); const key = JSON.stringify(ref); const i = app.sel.findIndex((s) => JSON.stringify(s.ref) === key);
    if (i >= 0) app.sel.splice(i, 1); else app.sel.push({ hit, ref });
    app.selectionChanged(); return true;
  }

  markSelection() {
    const app = this.app;
    const refs = app.field ? (app.field.value() || []) : app.sel.map((s) => s.ref);
    const bodies = new Set(refs.filter((r) => r.t === 'body').map((r) => r.id));
    const sk = new Set(refs.filter((r) => r.t === 'sketch' || r.t === 'plane').map((r) => r.id));
    const feats = new Set(app.field?.spec.kind === 'features' ? (app.field.value() || []) : []);
    for (const row of this.host.querySelectorAll('.row')) {
      const on = (row.dataset.bid && bodies.has(row.dataset.bid)) || (row.dataset.fid && (sk.has(row.dataset.fid) || feats.has(row.dataset.fid) || (!app.field && row.dataset.fid === this.selFeature))) || (row.dataset.plane && sk.has(row.dataset.plane));
      row.classList.toggle('sel', !!on);
    }
  }

  // ------------------------------------------------------------------ parts
  partRow(b) {
    const app = this.app;
    const row = el('div', { class: 'row' }); row.dataset.bid = b.id;
    const sw = el('span', { class: 'swatch', style: `background:${b.color}`, title: 'Colour' });
    sw.onclick = (e) => { e.stopPropagation(); menu(sw, COLORS.map((c) => ({ label: c, swatch: c, fn: () => app.op('set_body', { id: b.id, color: c }) })).concat(['-', { label: 'Other colour…', fn: () => { const inp = el('input', { type: 'color', value: /^#[0-9a-f]{6}$/i.test(b.color) ? b.color : '#a9bbd0' }); inp.onchange = () => app.op('set_body', { id: b.id, color: inp.value }); inp.click(); } },
      { label: 'Default colour', fn: () => app.op('set_body', { id: b.id, color: null }) }])); };
    row.appendChild(sw);
    row.appendChild(el('span', { class: 'name', text: b.name, title: b.material ? `${b.name} · ${b.material}` : b.name, style: b.visible === false ? 'color:var(--faint)' : '' }));
    if (b.material) row.appendChild(el('span', { class: 'ms', text: b.material.split(' ')[0] }));
    const vis = b.visible !== false;
    row.appendChild(el('button', { class: 'act' + (vis ? '' : ' keep'), html: icon(vis ? 'eye' : 'eyeoff'), title: vis ? 'Hide' : 'Show', onclick: (e) => { e.stopPropagation(); app.op('set_body', { id: b.id, visible: !vis, quiet: true }); } }));
    row.appendChild(el('button', { class: 'act', html: icon('dots'), onclick: (e) => { e.stopPropagation(); menu(e.currentTarget, this.partMenu(b.id)); } }));
    row.onclick = () => this.pickRef({ kind: 'body', id: b.id });
    row.onmouseenter = () => app.viewport.setExternalHover({ kind: 'body', id: b.id }); row.onmouseleave = () => app.viewport.setExternalHover(null);
    row.ondblclick = () => this.renamePart(b);
    row.oncontextmenu = (e) => { e.preventDefault(); menu({ x: e.clientX, y: e.clientY }, this.partMenu(b.id)); };
    return row;
  }

  partMenu(bid) {
    const app = this.app; const b = app.body(bid); if (!b) return [];
    return [
      { label: 'Rename', icon: 'rename', fn: () => this.renamePart(b) },
      { label: b.visible === false ? 'Show' : 'Hide', icon: b.visible === false ? 'eye' : 'eyeoff', fn: () => app.op('set_body', { id: bid, visible: b.visible === false, quiet: true }) },
      { label: 'Hide other parts', icon: 'eyeoff', fn: async () => { for (const o of app.state.bodies) if (o.id !== bid && o.visible !== false) await app.op('set_body', { id: o.id, visible: false, quiet: true }); } },
      { label: (b.opacity ?? 1) < 1 ? 'Make opaque' : 'Make see-through', icon: 'eye', fn: () => app.op('set_body', { id: bid, opacity: (b.opacity ?? 1) < 1 ? 1 : 0.35, quiet: true }) },
      { label: `Material${b.material ? ': ' + b.material : '…'}`, icon: 'part', fn: () => this.materialMenu(bid) },
      { label: 'Mass properties', icon: 'info', fn: () => this.massProps(bid) },
      '-',
      { head: 'Export this part' },
      { label: 'STEP', icon: 'export', fn: () => app.exportModel('step', [bid]) },
      { label: 'STL', icon: 'export', fn: () => app.exportModel('stl', [bid]) },
      { label: '3MF', icon: 'export', fn: () => app.exportModel('3mf', [bid]) },
      '-',
      { label: 'Delete part', icon: 'delete', danger: true, fn: () => app.op('add_feature', { type: 'delete_body', params: { bodies: [{ t: 'body', id: bid }] }, name: `Delete ${b.name}` }) },
    ];
  }

  renamePart(b) {
    const row = this.host.querySelector(`.row[data-bid="${CSS.escape(b.id)}"] .name`); if (!row) return;
    const inp = el('input', { class: 'rename', value: b.name });
    row.replaceWith(inp); inp.focus(); inp.select();
    const done = (ok) => { if (ok && inp.value.trim() && inp.value !== b.name) this.app.op('set_body', { id: b.id, name: inp.value.trim() }); else this.render(); };
    inp.onkeydown = (e) => { e.stopPropagation(); if (e.key === 'Enter') done(true); if (e.key === 'Escape') done(false); };
    inp.onblur = () => done(true);
  }

  materialMenu(bid) {
    const app = this.app; const mats = app.defs.materials || {};
    modal('Material', (body, close) => {
      const tbl = el('table', { class: 'kv' });
      tbl.appendChild(el('tr', { html: '<td><b>Material</b></td><td>E (GPa) · ρ (kg/m³) · yield (MPa)</td>' }));
      const none = el('tr', { html: '<td>None</td><td></td>', style: 'cursor:pointer' }); none.onclick = () => { close(); app.op('set_body', { id: bid, material: null }); }; tbl.appendChild(none);
      for (const m of Object.values(mats)) {
        const tr = el('tr', { style: 'cursor:pointer', html: `<td><span class="swatch" style="display:inline-block;width:10px;height:10px;border-radius:2px;background:${m.color};margin-right:6px"></span>${esc(m.name)}</td><td>${fmt(m.E / 1000)} · ${fmt(m.density)} · ${fmt(m.yield)}</td>` });
        tr.title = m.note || ''; tr.onclick = () => { close(); app.op('set_body', { id: bid, material: m.name }); };
        tbl.appendChild(tr);
      }
      body.appendChild(tbl);
    });
  }

  async massProps(bid) {
    const m = await api.get(`/api/massprops/${encodeURIComponent(bid)}`); const b = this.app.body(bid);
    const size = m.bbox ? m.bbox[1].map((v, i) => v - m.bbox[0][i]) : [0, 0, 0];
    modal(`Mass properties: ${b?.name || bid}`, (body) => {
      const kind = b?.kind || 'solid';
      const rows = (kind === 'curve' ? [['Length', this.app.fmtLen(m.length_mm ?? 0)]] : kind === 'surface' ? [['Area', `${fmt(m.area_mm2)} mm²`]] : [['Volume', `${fmt(m.volume_mm3)} mm³  (${fmt(m.volume_mm3 / 1000)} cm³)`], ['Surface area', `${fmt(m.area_mm2)} mm²`]]).concat([
        ['Bounding box', `${fmt(size[0])} × ${fmt(size[1])} × ${fmt(size[2])} mm`], ['Centre of mass', m.com.map((x) => fmt(x)).join(', ') + ' mm'],
        ['Material', m.material || 'none (assign one for mass)']]);
      if (m.mass_kg !== undefined) rows.push(['Mass', m.mass_kg >= 1 ? `${fmt(m.mass_kg)} kg` : `${fmt(m.mass_kg * 1000)} g`]);
      body.appendChild(el('table', { class: 'kv', html: rows.map(([a, c]) => `<tr><td>${a}</td><td>${esc(c)}</td></tr>`).join('') }));
    });
  }
}
