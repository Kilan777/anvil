// Simulation workbench: studies (static stress, modal, thermal, magnetic), setup on the model, result plots.
import * as THREE from 'three';
import * as api from './api.js';
import { icon } from './icons.js';
import { el, esc, menu, toast, fmt } from './ui.js';

const TYPES = {
  static: { label: 'Static stress', icon: 'force', blurb: 'Stress, deflection and factor of safety under loads.' },
  modal: { label: 'Vibration modes', icon: 'wave', blurb: 'Natural frequencies and mode shapes.' },
  thermal: { label: 'Thermal', icon: 'sun', blurb: 'Steady-state temperatures and heat flow.' },
  magnetic: { label: 'Magnetic', icon: 'magnet', blurb: 'Permanent magnets and steel: flux density and holding forces.' },
};
const FIXTURES = { fixed: 'Fixed', slider: 'Slider (frictionless)', displacement: 'Set displacement' };
const DIRS = ['normal', '+x', '-x', '+y', '-y', '+z', '-z'];
const FIELDS = {
  static: [['von_mises', 'Von Mises stress', 'MPa'], ['disp', 'Displacement', 'mm'], ['fos', 'Factor of safety', '']],
  modal: [['mode', 'Mode shape', '']], thermal: [['T', 'Temperature', '°C'], ['flux', 'Heat flux', 'W/mm²']], magnetic: [['B', 'Flux density |B|', 'T']],
};

function turbo(x) {
  const r = 0.13572138 + x * (4.61539260 + x * (-42.66032258 + x * (132.13108234 + x * (-152.94239396 + x * 59.28637943))));
  const g = 0.09140261 + x * (2.19418839 + x * (4.84296658 + x * (-14.18503333 + x * (4.27729857 + x * 2.82956604))));
  const b = 0.10667330 + x * (12.64194608 + x * (-60.58204836 + x * (110.36276771 + x * (-89.90310912 + x * 27.34824973))));
  return [r, g, b].map((v) => Math.max(0, Math.min(1, v)));
}
function cmapTexture(reverse) {
  const d = new Uint8Array(256 * 4);
  for (let i = 0; i < 256; i++) { const c = turbo((reverse ? 255 - i : i) / 255); d[i * 4] = c[0] * 255; d[i * 4 + 1] = c[1] * 255; d[i * 4 + 2] = c[2] * 255; d[i * 4 + 3] = 255; }
  const t = new THREE.DataTexture(d, 256, 1, THREE.RGBAFormat); t.colorSpace = THREE.SRGBColorSpace; t.minFilter = t.magFilter = THREE.LinearFilter; t.needsUpdate = true; return t;
}
function cssColor(t, reverse) { const c = turbo(reverse ? 1 - t : t); return `rgb(${c.map((v) => Math.round(v * 255)).join(',')})`; }

export class Sim {
  constructor(app) {
    this.app = app; this.active = false; this.sel = null; this.status = {}; this.plot = null;
    this.view = { field: null, scale: null, mode: 0, anim: false, show: true, bands: 12 };
    this.glyphs = new THREE.Group(); app.viewport.scene.add(this.glyphs);
    this.cmap = cmapTexture(false); this.cmapR = cmapTexture(true);
    app.viewport.canvas.addEventListener('pointermove', (e) => this.probe(e));
  }

  studies() { return this.app.state?.doc.studies || []; }
  study(id = this.sel) { return this.studies().find((s) => s.id === id); }

  // ------------------------------------------------------------------ mode
  async setActive(on) {
    this.active = on;
    const vp = this.app.viewport;
    if (on) { this._planes = vp.showPlanes; vp.setShowPlanes(false); } else if (this._planes !== undefined) vp.setShowPlanes(this._planes);
    if (on) {
      if (!this.study()) this.sel = this.studies()[0]?.id || null;
      await this.refreshStatus();
      this.drawGlyphs();
      if (this.status[this.sel]?.state === 'done') this.showResult(this.sel);
    } else { this.hideResult(); this.closeForm(); this.clearGlyphs(); }
    this.app.tree.render();
  }

  onState() {
    if (!this.active) return;
    if (this.sel && !this.study()) { this.sel = this.studies()[0]?.id || null; this.hideResult(); }
    this.drawGlyphs();
    clearTimeout(this._st); this._st = setTimeout(() => this.refreshStatus().then(() => this.updateRunBox()), 250);
  }

  /** Status updates can arrive out of order (HTTP answers vs socket messages): never let an older one win. */
  setStatus(id, st, merge = false) {
    const cur = this.status[id];
    if (cur && st.started && cur.started) {
      if (st.started < cur.started) return false;
      if (st.started === cur.started && ['done', 'error', 'cancelled'].includes(cur.state) && st.state === 'running') return false;
      if (st.started === cur.started && cur.state === 'running' && st.state === 'running' && (st.progress ?? 0) < (cur.progress ?? 0)) return false;
    }
    this.status[id] = merge ? { ...(cur || {}), ...st } : st;
    return true;
  }

  async refreshStatus() {
    for (const s of this.studies()) {
      try { this.setStatus(s.id, await api.get(`/api/study/${s.id}/status`)); } catch { /* keep the old one */ }
    }
  }

  onMessage(m) {
    if (!m.id) return;
    const was = this.status[m.id]?.state;
    if (!this.setStatus(m.id, { ...m, stale: false }, true)) return;
    if (m.id === this.sel) {
      this.updateRunBox();
      if (m.state === 'done' && was !== 'done') { this.app.tree.render(); if (this.active) this.showResult(m.id); toast(`${this.study(m.id)?.name || 'Study'} finished in ${fmt(m.seconds, 1)} s`, 'ok'); }
      if (m.state === 'error') { this.app.tree.render(); toast(m.error || 'The study failed', 'err'); }
    }
  }

  buildToolbar(tb) {
    for (const [type, t] of Object.entries(TYPES)) {
      tb.appendChild(el('button', { class: 'tool', title: t.blurb, html: `${icon(t.icon)}<span class="lbl">${t.label}</span>`, onclick: () => this.addStudy(type) }));
    }
    tb.appendChild(el('div', { class: 'tb-sep' }));
    tb.appendChild(el('button', { class: 'tool primary', title: 'Run the selected study', html: `${icon('play')}<span class="lbl">Run</span>`, onclick: () => this.run() }));
  }

  async addStudy(type) {
    const n = this.studies().filter((s) => s.type === type).length + 1;
    const study = { type, name: `${TYPES[type].label} ${n}` };
    if (type === 'static') Object.assign(study, { fixtures: [], loads: [], mesh: { quality: 'standard' } });
    if (type === 'modal') Object.assign(study, { fixtures: [], n_modes: 6, mesh: { quality: 'standard' } });
    if (type === 'thermal') Object.assign(study, { thermal: [], mesh: { quality: 'standard' } });
    if (type === 'magnetic') Object.assign(study, { magnetic: {} });
    const r = await this.app.op('add_study', { study });
    this.select(r.id);
  }

  select(id) {
    this.sel = id; this.hideResult(); this.closeForm(); this.app.tree.render(); this.drawGlyphs();
    this.refreshStatus().then(() => { this.app.tree.render(); if (this.status[id]?.state === 'done') this.showResult(id); });
  }

  patch(patch, quiet) { return this.app.op('update_study', { id: this.sel, patch, quiet }); }

  // ------------------------------------------------------------------ left panel
  renderPanel(host) {
    const app = this.app; const studies = this.studies();
    const head = el('div', { class: 'sec-h' }, [el('span', { text: 'Studies' }), el('span', { class: 'fill' })]);
    const add = el('button', { html: icon('plus'), title: 'New study' });
    add.onclick = () => menu(add, Object.entries(TYPES).map(([type, t]) => ({ label: t.label, icon: t.icon, fn: () => this.addStudy(type) })));
    head.appendChild(add); host.appendChild(head);
    if (!studies.length) {
      host.appendChild(el('div', { class: 'empty', html: 'No studies yet. Pick one to start:' }));
      for (const [type, t] of Object.entries(TYPES)) host.appendChild(el('div', { class: 'sim-card', html: `${icon(t.icon)}<div><b>${t.label}</b><span>${t.blurb}</span></div>`, onclick: () => this.addStudy(type) }));
      return;
    }
    for (const s of studies) {
      const st = this.status[s.id] || {};
      const row = el('div', { class: 'row' + (s.id === this.sel ? ' sel' : '') });
      row.appendChild(el('span', { class: 'ico', html: icon(TYPES[s.type]?.icon || 'wave') }));
      row.appendChild(el('span', { class: 'name', text: s.name }));
      if (st.state === 'done') row.appendChild(el('span', { class: 'ms', text: st.stale ? 'out of date' : 'solved', style: st.stale ? 'color:var(--warn)' : 'color:var(--ok)' }));
      if (st.state === 'running') row.appendChild(el('span', { class: 'spin' }));
      row.appendChild(el('button', { class: 'act', html: icon('dots'), onclick: (e) => { e.stopPropagation(); menu(e.currentTarget, [
        { label: 'Rename', icon: 'rename', fn: async () => { const { promptModal } = await import('./ui.js'); const v = await promptModal('Rename study', [{ id: 'name', label: 'Name', value: s.name }]); if (v) app.op('update_study', { id: s.id, patch: { name: v.name } }); } },
        { label: 'Duplicate', icon: 'plus', fn: async () => { const c = JSON.parse(JSON.stringify(s)); delete c.id; c.name += ' copy'; const r = await app.op('add_study', { study: c }); this.select(r.id); } },
        { label: 'Delete', icon: 'delete', danger: true, fn: () => { if (this.sel === s.id) this.hideResult(); app.op('delete_study', { id: s.id }); } }]); } }));
      row.onclick = () => this.select(s.id);
      host.appendChild(row);
    }
    const s = this.study(); if (!s) return;
    const box = el('div', { class: 'sim-setup' }); host.appendChild(box);
    if (s.type === 'magnetic') this.panelMagnetic(box, s); else this.panelStructural(box, s);
    this.runBox = el('div', { class: 'sim-run' }); box.appendChild(this.runBox); this.updateRunBox();
    this.resBox = el('div', { class: 'sim-res' }); box.appendChild(this.resBox); this.renderResults();
  }

  bodiesFor(s) { const ids = s.bodies; return this.app.state.bodies.filter((b) => (ids ? ids.includes(b.id) : (b.kind === 'solid' && b.visible !== false && !b.tags?.support))); }

  sub(box, title, onAdd) {
    const h = el('div', { class: 'sim-h' }, [el('span', { text: title }), el('span', { class: 'fill' })]);
    if (onAdd) { const b = el('button', { html: icon('plus'), title: `Add` }); b.onclick = () => onAdd(b); h.appendChild(b); }
    box.appendChild(h);
  }

  panelStructural(box, s) {
    const app = this.app; const mats = Object.keys(app.defs.materials).filter((k) => !k.startsWith('_'));
    this.sub(box, 'Parts and materials');
    const bodies = this.bodiesFor(s);
    if (!bodies.length) box.appendChild(el('div', { class: 'empty', text: 'No visible parts.' }));
    for (const b of bodies) {
      const dd = el('select', { class: 'sim-sel' }, [el('option', { value: '', text: 'Choose material…' }), ...mats.map((m) => el('option', { value: m, text: m }))]);
      dd.value = b.material || ''; dd.onchange = () => app.op('set_body', { id: b.id, material: dd.value || null });
      const r = el('div', { class: 'sim-row' }, [el('span', { class: 'swatch', style: `background:${b.color}` }), el('span', { class: 'nm', text: b.name }), dd]);
      r.onmouseenter = () => app.viewport.setExternalHover({ kind: 'body', id: b.id }); r.onmouseleave = () => app.viewport.setExternalHover(null);
      if (!b.material) dd.classList.add('need');
      box.appendChild(r);
    }
    if (s.type !== 'thermal') {
      this.sub(box, 'Fixtures', (anchor) => menu(anchor, Object.entries(FIXTURES).map(([type, label]) => ({ label, icon: 'fixture', fn: () => this.editItem('fixtures', -1, { type, faces: [], value: [0, 0, 0] }) }))));
      (s.fixtures || []).forEach((f, i) => box.appendChild(this.itemRow('fixtures', i, 'fixture', `${FIXTURES[f.type] || f.type}`, `${f.faces?.length || 0} face${f.faces?.length === 1 ? '' : 's'}`, f.faces)));
      if (!(s.fixtures || []).length) box.appendChild(el('div', { class: 'empty', text: s.type === 'modal' ? 'None: free vibration.' : 'Hold the part somewhere.' }));
    }
    if (s.type === 'static') {
      this.sub(box, 'Loads', (anchor) => menu(anchor, [
        { label: 'Force', icon: 'force', fn: () => this.editItem('loads', -1, { type: 'force', faces: [], magnitude: '100', direction: 'normal' }) },
        { label: 'Pressure', icon: 'pressure', fn: () => this.editItem('loads', -1, { type: 'pressure', faces: [], value: '0.1' }) },
        { label: 'Gravity', icon: 'force', fn: () => this.patch({ loads: [...(s.loads || []), { type: 'gravity', direction: '-z', g: '9.81' }] }) }]));
      (s.loads || []).forEach((l, i) => {
        const d = l.type === 'gravity' ? `${l.direction || '-z'}` : l.type === 'pressure' ? `${l.value} MPa` : (l.vector && (l.magnitude === undefined || l.magnitude === '') ? `[${l.vector.join(', ')}] N` : `${l.magnitude} N ${l.direction && typeof l.direction === 'string' ? l.direction : ''}`);
        box.appendChild(this.itemRow('loads', i, l.type === 'pressure' ? 'pressure' : 'force', cap(l.type), d, l.faces));
      });
      if (!(s.loads || []).length) box.appendChild(el('div', { class: 'empty', text: 'Add a force, pressure or gravity.' }));
    }
    if (s.type === 'thermal') {
      this.sub(box, 'Thermal conditions', (anchor) => menu(anchor, [
        { label: 'Fixed temperature', icon: 'sun', fn: () => this.editItem('thermal', -1, { type: 'temperature', faces: [], value: '25' }) },
        { label: 'Heat input (W)', icon: 'force', fn: () => this.editItem('thermal', -1, { type: 'heat_flux', faces: [], power: '5' }) },
        { label: 'Convection to air', icon: 'wave', fn: () => this.editItem('thermal', -1, { type: 'convection', faces: [], h: '10', T_inf: '25' }) }]));
      (s.thermal || []).forEach((t, i) => box.appendChild(this.itemRow('thermal', i, 'sun', { temperature: 'Temperature', heat_flux: 'Heat input', convection: 'Convection' }[t.type] || t.type,
        t.type === 'temperature' ? `${t.value} °C` : t.type === 'heat_flux' ? `${t.power ?? t.value} W` : `h ${t.h}, ${t.T_inf} °C`, t.faces)));
    }
    if (s.type === 'modal') {
      this.sub(box, 'Modes');
      const n = el('input', { type: 'text', class: 'sim-in', value: s.n_modes ?? 6 }); n.onchange = () => this.patch({ n_modes: Math.max(1, Math.min(40, parseInt(n.value, 10) || 6)) }); n.onkeydown = (e) => { e.stopPropagation(); if (e.key === 'Enter') n.blur(); };
      box.appendChild(el('div', { class: 'sim-row' }, [el('span', { class: 'nm', text: 'Number of modes' }), n]));
    }
    this.sub(box, 'Mesh');
    const q = el('select', { class: 'sim-sel' }, [['draft', 'Draft (fastest)'], ['standard', 'Standard'], ['fine', 'Fine'], ['very_fine', 'Very fine (slow)'], ['custom', 'Custom size…']].map(([v, t]) => el('option', { value: v, text: t })));
    const cur = s.mesh?.size ? 'custom' : (s.mesh?.quality || 'standard'); q.value = cur;
    const size = el('input', { type: 'text', class: 'sim-in', value: s.mesh?.size || '2 mm', hidden: cur !== 'custom', title: 'Maximum element size' }); size.onkeydown = (e) => { e.stopPropagation(); if (e.key === 'Enter') size.blur(); };
    q.onchange = () => { if (q.value === 'custom') this.patch({ mesh: { ...(s.mesh || {}), size: size.value } }); else this.patch({ mesh: { ...(s.mesh || {}), quality: q.value, size: null } }); };
    size.onchange = () => this.patch({ mesh: { ...(s.mesh || {}), size: size.value } });
    box.appendChild(el('div', { class: 'sim-row' }, [el('span', { class: 'nm', text: 'Element size' }), q, size]));
  }

  panelMagnetic(box, s) {
    const app = this.app; const groups = app.defs.materials._groups || { magnets: [], iron: [] };
    this.sub(box, 'Parts');
    const bodies = this.bodiesFor(s); const mag = s.magnetic || {};
    if (!bodies.length) box.appendChild(el('div', { class: 'empty', text: 'No visible parts.' }));
    for (const b of bodies) {
      const m = mag[b.id] || { kind: 'air' };
      const set = (patch) => this.patch({ magnetic: { ...mag, [b.id]: { ...m, ...patch } } });
      const kind = el('select', { class: 'sim-sel' }, [['air', 'Non-magnetic'], ['magnet', 'Magnet'], ['iron', 'Steel / iron']].map(([v, t]) => el('option', { value: v, text: t })));
      kind.value = m.kind === 'linear' ? 'iron' : m.kind;
      kind.onchange = () => set(kind.value === 'magnet' ? { kind: 'magnet', grade: m.grade || 'N52', direction: m.direction || '+z' } : kind.value === 'iron' ? { kind: 'iron', bh: m.bh || '1018 Steel' } : { kind: 'air' });
      const r = el('div', { class: 'sim-row' }, [el('span', { class: 'swatch', style: `background:${b.color}` }), el('span', { class: 'nm', text: b.name }), kind]);
      r.onmouseenter = () => app.viewport.setExternalHover({ kind: 'body', id: b.id }); r.onmouseleave = () => app.viewport.setExternalHover(null);
      box.appendChild(r);
      if (m.kind === 'magnet') {
        const grade = el('select', { class: 'sim-sel' }, groups.magnets.map((g) => el('option', { value: g, text: g }))); grade.value = m.grade || 'N52'; grade.onchange = () => set({ grade: grade.value });
        const dirs = ['+x', '-x', '+y', '-y', '+z', '-z'];
        const dir = el('select', { class: 'sim-sel', title: 'Magnetisation direction (the arrow points out of the north pole)' }, dirs.map((d) => el('option', { value: d, text: `N toward ${d.toUpperCase()}` })).concat([el('option', { value: 'custom', text: 'Custom…' })]));
        dir.value = typeof m.direction === 'string' ? m.direction : 'custom';
        dir.onchange = async () => {
          if (dir.value !== 'custom') { set({ direction: dir.value }); return; }
          const { promptModal } = await import('./ui.js');
          const v = await promptModal('Magnetisation direction', [{ id: 'd', label: 'Vector x, y, z', value: Array.isArray(m.direction) ? m.direction.join(', ') : '0, 0, 1' }]);
          if (v) { const a = v.d.split(/[ ,]+/).map(Number).filter((x) => !Number.isNaN(x)); if (a.length === 3) set({ direction: a }); }
        };
        const flip = el('button', { class: 'btn sm', text: 'Flip', title: 'Reverse the polarity', onclick: () => { const d = m.direction || '+z'; set({ direction: typeof d === 'string' ? (d[0] === '+' ? '-' : '+') + d.slice(1) : d.map((x) => -x) }); } });
        box.appendChild(el('div', { class: 'sim-row sub' }, [grade, dir, flip]));
      } else if (m.kind === 'iron') {
        const bh = el('select', { class: 'sim-sel' }, groups.iron.map((g) => el('option', { value: g, text: g }))); bh.value = m.bh || '1018 Steel'; bh.onchange = () => set({ bh: bh.value });
        box.appendChild(el('div', { class: 'sim-row sub' }, [bh]));
      }
    }
    this.sub(box, 'Options');
    const dim = el('select', { class: 'sim-sel' }, [['3d', '3D (full model)'], ['2d', '2D section (fast)']].map(([v, t]) => el('option', { value: v, text: t }))); dim.value = s.dim || '3d';
    dim.onchange = () => this.patch({ dim: dim.value });
    box.appendChild(el('div', { class: 'sim-row' }, [el('span', { class: 'nm', text: 'Solve as' }), dim]));
    if ((s.dim || '3d') === '2d') {
      const planes = [['top', 'Top plane'], ['front', 'Front plane'], ['right', 'Right plane'], ...Object.entries(app.state.planes).map(([id, p]) => [id, p.name || id])];
      const sec = el('select', { class: 'sim-sel' }, planes.map(([v, t]) => el('option', { value: v, text: t }))); sec.value = s.section?.id || 'front';
      sec.onchange = () => this.patch({ section: { t: 'plane', id: sec.value } });
      box.appendChild(el('div', { class: 'sim-row' }, [el('span', { class: 'nm', text: 'Cut with' }), sec]));
      const dp = el('input', { type: 'text', class: 'sim-in', value: s.depth || 'auto', title: 'Length of the model into the page (auto = the magnets\' extent)' }); dp.onkeydown = (e) => { e.stopPropagation(); if (e.key === 'Enter') dp.blur(); };
      dp.onchange = () => this.patch({ depth: dp.value.trim() === 'auto' ? null : dp.value.trim() });
      box.appendChild(el('div', { class: 'sim-row' }, [el('span', { class: 'nm', text: 'Depth' }), dp]));
    }
    const ms = el('input', { type: 'text', class: 'sim-in', value: s.mesh_size || 'auto', title: 'Maximum element size inside the parts (auto, or e.g. 1.5 mm)' }); ms.onkeydown = (e) => { e.stopPropagation(); if (e.key === 'Enter') ms.blur(); };
    ms.onchange = () => this.patch({ mesh_size: ms.value.trim() === 'auto' ? null : ms.value.trim() });
    box.appendChild(el('div', { class: 'sim-row' }, [el('span', { class: 'nm', text: 'Element size' }), ms]));
    box.appendChild(el('div', { class: 'empty', text: 'Parts that touch count as one assembly; the force is reported for each assembly. Non-magnetic parts are ignored.' }));
  }

  itemRow(list, i, ic, title, detail, faces) {
    const app = this.app;
    const row = el('div', { class: 'row' }, [el('span', { class: 'ico', html: icon(ic) }), el('span', { class: 'name', html: `${esc(title)} <span style="color:var(--muted)">${esc(detail || '')}</span>` })]);
    row.appendChild(el('button', { class: 'act', html: icon('x'), title: 'Remove', onclick: (e) => { e.stopPropagation(); const arr = [...(this.study()[list] || [])]; arr.splice(i, 1); this.patch({ [list]: arr }); } }));
    row.onclick = () => { const it = this.study()[list][i]; if (it.type === 'gravity') this.editGravity(i); else this.editItem(list, i, JSON.parse(JSON.stringify(it))); };
    row.onmouseenter = async () => { if (faces?.length) app.viewport.setSelected(await app.hitsFromRefs(faces)); }; row.onmouseleave = () => { if (!this.form) app.viewport.setSelected([]); };
    return row;
  }

  editGravity(i) {
    const s = this.study(); const cur = s.loads[i];
    menu({ x: 300, y: 300 }, ['-z', '+z', '-y', '+y', '-x', '+x'].map((d) => ({ label: `Gravity toward ${d.toUpperCase()}`, check: (cur.direction || '-z') === d, fn: () => { const arr = [...s.loads]; arr[i] = { ...cur, direction: d }; this.patch({ loads: arr }); } })));
  }

  // ------------------------------------------------------------------ fixture / load form
  editItem(list, index, item) {
    this.closeForm(); this.hideResult(false);
    const app = this.app; const host = document.getElementById('dialog-host'); host.innerHTML = '';
    const titles = { fixtures: FIXTURES[item.type] || 'Fixture', loads: cap(item.type), thermal: { temperature: 'Fixed temperature', heat_flux: 'Heat input', convection: 'Convection' }[item.type] };
    const dlg = el('div', { class: 'dlg' });
    const ok = el('button', { class: 'ok', title: 'Accept (Enter)', html: icon('check') }); const cancel = el('button', { class: 'cancel', title: 'Cancel (Esc)', html: icon('x') });
    dlg.appendChild(el('div', { class: 'dlg-h' }, [el('span', { class: 'ico', html: icon(list === 'fixtures' ? 'fixture' : 'force') }), el('input', { class: 'title', value: titles[list] || '', disabled: true }), ok, cancel]));
    const body = el('div', { class: 'dlg-b' }); dlg.appendChild(body); host.appendChild(dlg);
    const box = el('div', { class: 'selbox active' });
    const draw = async () => {
      box.innerHTML = '';
      if (!item.faces.length) box.appendChild(el('span', { class: 'ph', text: 'Click faces on the model' }));
      item.faces.forEach((r, i) => box.appendChild(el('span', { class: 'chip' }, [el('span', { text: app.refLabel(r) }), el('button', { html: icon('x'), onclick: (e) => { e.stopPropagation(); item.faces.splice(i, 1); draw(); } })])));
      app.viewport.setSelected(await app.hitsFromRefs(item.faces));
    };
    const field = { spec: { id: 'faces', kind: 'ref', kinds: ['face'] }, el: box, value: () => item.faces, draw,
      toggle: (hit) => { if (hit.kind !== 'face') return; const ref = app.refFromHit(hit, 'face'); const k = JSON.stringify(ref); const i = item.faces.findIndex((r) => JSON.stringify(r) === k); if (i >= 0) item.faces.splice(i, 1); else item.faces.push(ref); draw(); } };
    body.appendChild(el('div', { class: 'fld' }, [el('label', { text: 'Faces' }), box]));
    const text = (label, key, hint) => { const inp = el('input', { type: 'text', class: 'expr', value: item[key] ?? '', spellcheck: false, title: hint || '' }); inp.oninput = () => { item[key] = inp.value.trim(); }; inp.onkeydown = (e) => { e.stopPropagation(); if (e.key === 'Enter') ok.click(); if (e.key === 'Escape') cancel.click(); }; body.appendChild(el('div', { class: 'fld' }, [el('label', { text: label }), inp])); return inp; };
    if (list === 'loads' && item.type === 'force') {
      if (item.vector && (item.magnitude === undefined || item.magnitude === '')) { item.magnitude = fmt(Math.hypot(...item.vector)); item.direction = item.vector.map((v) => v / (Math.hypot(...item.vector) || 1)); delete item.vector; }
      text('Force (N, total over the faces)', 'magnitude', 'Newtons. 1 kgf = 9.81 N, 1 lbf = 4.448 N');
      const dir = el('select', {}, DIRS.map((d) => el('option', { value: d, text: d === 'normal' ? 'Pushing into the faces' : `Toward ${d.toUpperCase()}` })).concat([el('option', { value: 'custom', text: 'Custom vector' })]));
      const custom = el('input', { type: 'text', class: 'expr', value: Array.isArray(item.direction) ? item.direction.map((v) => fmt(v)).join(', ') : '0, 0, -1', hidden: !Array.isArray(item.direction) });
      dir.value = Array.isArray(item.direction) ? 'custom' : (item.direction || 'normal');
      const upd = () => { custom.hidden = dir.value !== 'custom'; item.direction = dir.value === 'custom' ? custom.value.split(/[ ,]+/).map(Number) : dir.value; };
      dir.onchange = upd; custom.oninput = upd; custom.onkeydown = (e) => e.stopPropagation();
      body.appendChild(el('div', { class: 'fld' }, [el('label', { text: 'Direction' }), dir, custom]));
    } else if (list === 'loads' && item.type === 'pressure') text('Pressure (MPa, pushing into the faces)', 'value', '1 MPa = 1 N/mm² = 10 bar = 145 psi');
    else if (list === 'fixtures' && item.type === 'displacement') {
      item.value = item.value || [0, 0, 0];
      ['X', 'Y', 'Z'].forEach((ax, k) => { const inp = el('input', { type: 'text', class: 'expr', value: item.value[k] ?? '', placeholder: 'free' }); inp.oninput = () => { item.value[k] = inp.value.trim() === '' ? null : inp.value.trim(); }; inp.onkeydown = (e) => e.stopPropagation(); body.appendChild(el('div', { class: 'fld' }, [el('label', { text: `Move in ${ax} (mm, blank = free)` }), inp])); });
    } else if (list === 'thermal' && item.type === 'temperature') text('Temperature (°C)', 'value');
    else if (list === 'thermal' && item.type === 'heat_flux') text('Heat going in (W, total)', 'power');
    else if (list === 'thermal' && item.type === 'convection') { text('Film coefficient h (W/m²K)', 'h', 'Still air ≈ 5-10, fan ≈ 25-100, water ≈ 500+'); text('Air temperature (°C)', 'T_inf'); }
    else if (list === 'fixtures') body.appendChild(el('div', { class: 'empty', style: 'padding:0', text: item.type === 'fixed' ? 'These faces cannot move at all.' : 'These faces can slide but not lift off or sink in.' }));
    const finish = async (save) => {
      this.closeForm();
      if (save) {
        if (!item.faces.length) { toast('No faces were selected'); return; }
        const arr = [...(this.study()[list] || [])]; if (index < 0) arr.push(item); else arr[index] = item;
        await this.patch({ [list]: arr });
      }
    };
    ok.onclick = () => finish(true); cancel.onclick = () => finish(false);
    this.form = { finish }; app.field = field; app.viewport.allow = ['face']; draw();
  }

  closeForm() {
    if (!this.form) return;
    this.form = null; document.getElementById('dialog-host').innerHTML = ''; this.app.field = null; this.app.viewport.allow = null; this.app.viewport.setSelected([]);
  }

  key(e) {
    if (!this.active) return false;
    if (this.form) { if (e.key === 'Escape') { this.form.finish(false); return true; } if (e.key === 'Enter') { this.form.finish(true); return true; } }
    return false;
  }

  // ------------------------------------------------------------------ running
  async run() {
    const s = this.study(); if (!s) { toast('Create a study first'); return; }
    this.closeForm();
    try { this.setStatus(s.id, await api.post('/api/study/run', { id: s.id })); this.app.tree.render(); } catch (e) { toast(e.message, 'err'); this.status[s.id] = { state: 'error', error: e.message }; this.updateRunBox(); }
  }

  updateRunBox() {
    const box = this.runBox; if (!box || !box.isConnected) return;
    const st = this.status[this.sel] || {}; box.innerHTML = '';
    if (st.state === 'running') {
      box.appendChild(el('div', { class: 'progress' }, [el('div', { style: `width:${Math.round((st.progress || 0) * 100)}%` })]));
      box.appendChild(el('div', { class: 'sim-row' }, [el('span', { class: 'nm', text: cap(st.msg || 'Working') + '…' }), el('button', { class: 'btn sm', text: 'Stop', onclick: async () => { await api.post('/api/study/cancel', { id: this.sel }); this.status[this.sel] = { state: 'cancelled' }; this.updateRunBox(); } })]));
      return;
    }
    const run = el('button', { class: 'btn primary', html: `Run study`, style: 'width:100%', onclick: () => this.run() });
    box.appendChild(run);
    if (st.state === 'error') box.appendChild(el('div', { class: 'sim-err', text: st.error || 'The study failed.' }));
    if (st.state === 'done' && st.stale) box.appendChild(el('div', { class: 'sim-warn', text: 'The model or setup changed since this result. Run again to update it.' }));
  }

  // ------------------------------------------------------------------ results
  renderResults() {
    const box = this.resBox; if (!box || !box.isConnected) return; box.innerHTML = '';
    const s = this.study(); const st = this.status[this.sel] || {}; if (!s || st.state !== 'done' || !st.summary) return;
    const sm = st.summary; this.sub(box, 'Results');
    const rows = [];
    if (s.type === 'static') {
      const y = sm.min_fos;
      rows.push(['Max stress', `${fmt(sm.max_von_mises)} MPa`], ['Max deflection', `${fmt(sm.max_disp)} mm`], ['Min factor of safety', y === null || y === undefined ? 'n/a' : `<b style="color:${y < 1 ? 'var(--err)' : y < 2 ? 'var(--warn)' : 'var(--ok)'}">${fmt(y, 2)}</b>`]);
      (sm.reactions || []).forEach((r, i) => { const big = Math.max(...r.map(Math.abs), 1e-12); rows.push([`Reaction ${i + 1}`, `${r.map((v) => fmt(Math.abs(v) < big * 1e-6 ? 0 : v, 2)).join(', ')} N`]); });
      rows.push(['Mesh', `${fmtInt(sm.mesh.tets)} elements, ${fmtInt(sm.dofs)} DOF`], ['Solve time', `${fmt(sm.seconds, 1)} s`]);
    } else if (s.type === 'modal') {
      (sm.freqs_hz || []).forEach((f, i) => rows.push([`<a class="sim-mode${i === this.view.mode ? ' on' : ''}" data-mode="${i}">Mode ${i + 1}</a>`, `${fmt(f, 2)} Hz`]));
      if (sm.n_rigid_modes) rows.push(['Free-body modes', `${sm.n_rigid_modes} (not held)`]);
      rows.push(['Mass', sm.mass_kg >= 1 ? `${fmt(sm.mass_kg)} kg` : `${fmt(sm.mass_kg * 1000)} g`], ['Mesh', `${fmtInt(sm.mesh.tets)} elements`], ['Solve time', `${fmt(sm.seconds, 1)} s`]);
    } else if (s.type === 'thermal') {
      rows.push(['Hottest', `${fmt(sm.max_T, 2)} °C`], ['Coolest', `${fmt(sm.min_T, 2)} °C`], ['Solve time', `${fmt(sm.seconds, 1)} s`]);
    } else if (s.type === 'magnetic') {
      const names = this.plot?.header.force_group_names || [];
      (sm.forces || []).forEach((f, i) => { const mag = Math.hypot(...f); rows.push([`Force on ${names[i] || 'group ' + (i + 1)}`, `<b>${fmt(mag, 2)} N</b> (${fmt(mag / 9.80665, 2)} kgf, ${fmt(mag / 4.44822, 2)} lbf)`], ['&nbsp;&nbsp;components', `${f.map((v) => fmt(v, 2)).join(', ')} N`]); });
      rows.push(['Peak flux density', `${fmt(sm.max_B, 2)} T`]);
      const bn = this.plot?.header.body_names || []; const mats = s.magnetic || {}; const ids = this.plot?.header.body_ids || [];
      (sm.body_stats || []).forEach((b, i) => {
        if (b.max_B === undefined) return; const kind = mats[ids[i]]?.kind;
        if (kind === 'iron') rows.push([`${esc(bn[i] || 'part ' + (i + 1))}`, `peak ${fmt(b.max_B, 2)} T${b.max_B > 1.8 ? ' <b style="color:var(--warn)">saturated</b>' : ''}`]);
        else if (kind === 'magnet' && b.min_H_along_M !== undefined && i < 12) rows.push([`${esc(bn[i] || 'magnet')}`, `H along M down to ${fmt(b.min_H_along_M / 1000, 0)} kA/m`]);
      });
      if (sm.converged === false) rows.push(['Solver', '<b style="color:var(--err)">did not converge</b>']);
      rows.push(['Solve time', `${fmt(sm.seconds, 1)} s`]);
    }
    box.appendChild(el('table', { class: 'kv', html: rows.map(([a, b]) => `<tr><td>${a}</td><td>${b}</td></tr>`).join('') }));
    for (const a of box.querySelectorAll('.sim-mode')) a.onclick = () => { this.view.mode = +a.dataset.mode; this.applyField(); this.renderResults(); };
    for (const w of (sm.warnings || []).concat(sm.mesh?.warnings || []).slice(0, 3)) box.appendChild(el('div', { class: 'sim-warn', text: w }));
    // plot controls
    const fields = FIELDS[s.type] || [];
    if (fields.length > 1) {
      const dd = el('select', { class: 'sim-sel' }, fields.map(([k, label]) => el('option', { value: k, text: label }))); dd.value = this.view.field || fields[0][0];
      dd.onchange = () => { this.view.field = dd.value; this.applyField(); };
      box.appendChild(el('div', { class: 'sim-row' }, [el('span', { class: 'nm', text: 'Show' }), dd]));
    }
    if (s.type === 'static' || s.type === 'modal') {
      const sl = el('input', { type: 'range', min: 0, max: 100, value: 50, style: 'flex:1' }); const lab = el('span', { class: 'ms', text: '' });
      const upd = () => { const auto = this.plot?.autoScale || 1; this.view.scale = auto * (sl.value / 50) ** 2; lab.textContent = `×${fmt(this.view.scale, 1)}`; this.deform(); };
      sl.oninput = upd; setTimeout(() => { lab.textContent = `×${fmt(this.view.scale ?? this.plot?.autoScale ?? 1, 1)}`; });
      box.appendChild(el('div', { class: 'sim-row' }, [el('span', { class: 'nm', text: 'Exaggerate' }), sl, lab]));
    }
    if (s.type === 'modal') box.appendChild(el('label', { class: 'chk' }, [Object.assign(el('input', { type: 'checkbox', checked: this.view.anim }), { onchange: (e) => { this.view.anim = e.target.checked; this.animate(); } }), el('span', { text: 'Animate' })]));
    const show = el('label', { class: 'chk' }, [Object.assign(el('input', { type: 'checkbox', checked: !!this.plot }), { onchange: (e) => { if (e.target.checked) this.showResult(this.sel); else this.hideResult(); } }), el('span', { text: 'Show result on the model' })]);
    box.appendChild(show);
  }

  async showResult(sid, field) {
    const s = this.study(sid); if (!s) return;
    let data;
    try { data = await api.getBinary(`/api/study/${sid}/result?t=${Date.now()}`); } catch (e) { console.error(e); toast(`Could not load the result: ${e.message}`, 'err'); return; }
    if (sid !== this.sel && this.active) return;
    this.hideResult(false);
    const { header, arrays } = data; const vp = this.app.viewport;
    const geo = new THREE.BufferGeometry();
    const base = new Float32Array(arrays.nodes); const pos = new Float32Array(arrays.nodes);
    geo.setAttribute('position', new THREE.BufferAttribute(pos, 3)); geo.setIndex(new THREE.BufferAttribute(arrays.tris, 1));
    geo.setAttribute('val', new THREE.BufferAttribute(new Float32Array(base.length / 3), 1));
    const mat = new THREE.ShaderMaterial({
      uniforms: { cmap: { value: this.cmap }, vmin: { value: 0 }, vmax: { value: 1 }, bands: { value: this.view.bands }, cut: { value: header.summary.dim === '2d' ? 0.012 : -1 } }, side: THREE.DoubleSide,
      vertexShader: 'attribute float val; varying float vVal; varying vec3 vPos; void main(){ vVal = val; vec4 mv = modelViewMatrix * vec4(position,1.0); vPos = mv.xyz; gl_Position = projectionMatrix * mv; }',
      fragmentShader: 'uniform sampler2D cmap; uniform float vmin; uniform float vmax; uniform float bands; uniform float cut; varying float vVal; varying vec3 vPos;\nvoid main(){ float t = clamp((vVal - vmin) / max(vmax - vmin, 1e-20), 0.0, 1.0); if (t < cut) discard; if (bands > 0.5) t = (floor(min(t, 0.9999) * bands) + 0.5) / bands; vec3 c = texture2D(cmap, vec2(t, 0.5)).rgb; vec3 n = normalize(cross(dFdx(vPos), dFdy(vPos))); float l = 0.62 + 0.38 * abs(n.z); gl_FragColor = vec4(c * l, 1.0);\n#include <colorspace_fragment>\n}',
    });
    const mesh = new THREE.Mesh(geo, mat); mesh.frustumCulled = false;
    mat.polygonOffset = true; mat.polygonOffsetFactor = 1; mat.polygonOffsetUnits = 1;
    vp.groups.extra.add(mesh);
    // CAD edges, following the deformed shape: triangle edges where the CAD face changes
    if (arrays.tri_face) {
      const T = arrays.tris, F = arrays.tri_face; const seen = new Map(); const idx = []; const N = base.length / 3;
      for (let t = 0; t < F.length; t++) for (let k = 0; k < 3; k++) {
        const a = T[t * 3 + k], b2 = T[t * 3 + (k + 1) % 3]; const key = a < b2 ? a * N + b2 : b2 * N + a; const f0 = seen.get(key);
        if (f0 === undefined) seen.set(key, F[t]); else if (f0 !== F[t]) idx.push(a, b2);
      }
      const eg = new THREE.BufferGeometry(); eg.setAttribute('position', geo.getAttribute('position')); eg.setIndex(idx);
      const lines = new THREE.LineSegments(eg, new THREE.LineBasicMaterial({ color: 0x111418, transparent: true, opacity: 0.55 })); lines.frustumCulled = false;
      mesh.add(lines);
    }
    if (arrays.flux_lines?.length) {
      const fg = new THREE.BufferGeometry(); fg.setAttribute('position', new THREE.BufferAttribute(arrays.flux_lines, 3));
      const fl = new THREE.LineSegments(fg, new THREE.LineBasicMaterial({ color: 0x000000, transparent: true, opacity: 0.45, depthTest: false })); fl.renderOrder = 5; fl.frustumCulled = false;
      mesh.add(fl);
    }
    const box = new THREE.Box3().setFromBufferAttribute(new THREE.BufferAttribute(base, 3)); const diag = box.getSize(new THREE.Vector3()).length();
    this.plot = { sid, type: s.type, header, arrays, mesh, geo, base, diag, autoScale: 1 };
    if (s.type === 'magnetic') { for (const bv of vp.bodies.values()) bv.mesh.visible = false; this.magHidden = true; } else vp.setBodiesHidden(true);
    this.view.field = field || (FIELDS[s.type].some((f) => f[0] === this.view.field) ? this.view.field : FIELDS[s.type][0][0]);
    if (s.type === 'static') { const md = header.summary.max_disp || 0; this.plot.autoScale = md > 1e-12 ? Math.max(1, (0.04 * diag) / md) : 1; }
    if (s.type === 'modal') this.plot.autoScale = 0.06 * diag;
    this.view.scale = this.plot.autoScale; this.view.mode = Math.min(this.view.mode, Math.max(0, (header.summary.freqs_hz || [1]).length - 1));
    this.applyField(); this.drawGlyphs(); this.renderResults();
    vp.invalidatePick();
  }

  hideResult(rerender = true) {
    const vp = this.app.viewport; cancelAnimationFrame(this._raf);
    if (this.plot) { vp.groups.extra.remove(this.plot.mesh); this.plot.geo.dispose(); this.plot.mesh.material.dispose(); this.plot = null; }
    if (this.magHidden) { for (const bv of vp.bodies.values()) bv.mesh.visible = true; this.magHidden = false; }
    vp.setBodiesHidden(false); document.getElementById('legend').hidden = true; this.clearTags();
    if (rerender) { this.renderResults(); this.drawGlyphs(); }
    vp.invalidatePick();
  }

  fieldValues() {
    const p = this.plot; const A = p.arrays; const n = p.base.length / 3; const f = this.view.field;
    if (f === 'von_mises') return A.von_mises; if (f === 'fos') return A.fos; if (f === 'T') return A.T; if (f === 'flux') return A.flux; if (f === 'B') return A.B;
    const out = new Float32Array(n); const u = f === 'mode' ? this.modeArray() : A.u;
    if (u) for (let i = 0; i < n; i++) out[i] = Math.hypot(u[i * 3], u[i * 3 + 1], u[i * 3 + 2]);
    return out;
  }

  modeArray() { const A = this.plot.arrays; const n = this.plot.base.length; return A.modes ? A.modes.subarray(this.view.mode * n, (this.view.mode + 1) * n) : null; }

  applyField() {
    const p = this.plot; if (!p) return;
    const vals = this.fieldValues(); const f = this.view.field; const [, label, unit] = FIELDS[p.type].find((x) => x[0] === f) || FIELDS[p.type][0];
    p.geo.getAttribute('val').array.set(vals); p.geo.getAttribute('val').needsUpdate = true;
    let lo = Infinity, hi = -Infinity, iMax = 0, iMin = 0;
    for (let i = 0; i < vals.length; i++) { const v = vals[i]; if (!Number.isFinite(v)) continue; if (v < lo) { lo = v; iMin = i; } if (v > hi) { hi = v; iMax = i; } }
    let reverse = false, vmin = lo, vmax = hi, title = label + (unit ? ` (${unit})` : '');
    if (f === 'fos') { reverse = true; vmin = Math.min(lo, 1); vmax = Math.max(Math.min(hi, 5), vmin + 0.1); }
    else if (f !== 'T') vmin = 0;
    if (f === 'mode') title = `Mode ${this.view.mode + 1}: ${fmt(p.header.summary.freqs_hz[this.view.mode], 2)} Hz`;
    const u = p.mesh.material.uniforms; u.cmap.value = reverse ? this.cmapR : this.cmap; u.vmin.value = vmin; u.vmax.value = vmax;
    p.range = { vmin, vmax, reverse, title, lo, hi, iMax, iMin, unit, clampHi: f === 'fos' && hi > vmax };
    this.deform(); this.legend(); this.tags(); this.animate();
    this.app.viewport.requestRender();
  }

  deform(phase = 1) {
    const p = this.plot; if (!p) return;
    const pos = p.geo.getAttribute('position'); const u = p.type === 'modal' ? this.modeArray() : (p.type === 'static' ? p.arrays.u : null);
    const s = (this.view.scale ?? p.autoScale) * phase;
    if (u) for (let i = 0; i < pos.array.length; i++) pos.array[i] = p.base[i] + s * u[i]; else pos.array.set(p.base);
    pos.needsUpdate = true; p.geo.computeBoundingSphere(); this.app.viewport.requestRender();
  }

  animate() {
    cancelAnimationFrame(this._raf);
    if (!this.plot || this.plot.type !== 'modal' || !this.view.anim) { if (this.plot) this.deform(1); return; }
    const t0 = performance.now();
    const step = () => { if (!this.plot || !this.view.anim) return; this.deform(Math.sin((performance.now() - t0) / 1000 * 2 * Math.PI * 0.8)); this._raf = requestAnimationFrame(step); };
    step();
  }

  legend() {
    const p = this.plot; const lg = document.getElementById('legend'); if (!p) { lg.hidden = true; return; }
    const r = p.range; const n = 6; const ticks = [];
    for (let i = 0; i < n; i++) { const v = r.vmax - (r.vmax - r.vmin) * i / (n - 1); ticks.push(`<span>${i === 0 && r.clampHi ? '≥ ' : ''}${fmt(v, Math.abs(r.vmax) < 10 ? 3 : 1)}</span>`); }
    const bands = this.view.bands; const stops = [];
    for (let i = 0; i < bands; i++) { const c = cssColor((bands - 1 - i + 0.5) / bands, r.reverse); stops.push(`${c} ${(i / bands) * 100}%`, `${c} ${((i + 1) / bands) * 100}%`); }
    lg.innerHTML = `<div class="ttl">${esc(r.title)}</div><div class="lg"><div class="bar" style="background:linear-gradient(${stops.join(',')})"></div><div class="ticks">${ticks.join('')}</div></div>`;
    lg.hidden = false;
  }

  clearTags() { for (const t of this._tags || []) t.remove(); this._tags = []; this.app.onRender = null; }

  tags() {
    this.clearTags(); const p = this.plot; if (!p || p.type === 'modal') return;
    const ov = document.getElementById('overlay'); const r = p.range; const f = this.view.field;
    const mk = (i, text) => { const t = el('div', { class: 'tag sim-tag', text }); t._i = i; ov.appendChild(t); this._tags.push(t); };
    if (f === 'fos') mk(r.iMin, `min ${fmt(r.lo, 2)}`); else mk(r.iMax, `max ${fmt(r.hi)} ${r.unit}`);
    this.app.onRender = () => { const pos = p.geo.getAttribute('position').array; for (const t of this._tags) { const [x, y] = this.app.viewport.worldToScreen([pos[t._i * 3], pos[t._i * 3 + 1], pos[t._i * 3 + 2]]); t.style.left = `${x}px`; t.style.top = `${y - 16}px`; } };
    this.app.viewport.requestRender();
  }

  probe(e) {
    const p = this.plot; const hud = document.getElementById('hud'); if (!p || !this.active || e.buttons) return;
    const now = performance.now(); if (now - (this._pt || 0) < 40) return; this._pt = now;
    const vp = this.app.viewport; const r = vp.canvas.getBoundingClientRect(); const x = e.clientX - r.left, y = e.clientY - r.top;
    const { origin, dir } = vp.ray(x, y); const rc = new THREE.Raycaster(origin, dir); const hits = rc.intersectObject(p.mesh, false);
    if (!hits.length) { hud.textContent = ''; return; }
    const h = hits[0]; const vals = p.geo.getAttribute('val').array; const pos = p.geo.getAttribute('position').array; const f = h.face; let best = f.a, bd = Infinity;
    for (const i of [f.a, f.b, f.c]) { const d = Math.hypot(pos[i * 3] - h.point.x, pos[i * 3 + 1] - h.point.y, pos[i * 3 + 2] - h.point.z); if (d < bd) { bd = d; best = i; } }
    hud.textContent = `${p.range.title}: ${fmt(vals[best])} ${p.range.unit}   at (${fmt(p.base[best * 3], 1)}, ${fmt(p.base[best * 3 + 1], 1)}, ${fmt(p.base[best * 3 + 2], 1)})`;
  }

  // ------------------------------------------------------------------ setup glyphs (fixtures, loads, magnet polarity)
  clearGlyphs() { for (const o of [...this.glyphs.children]) { this.glyphs.remove(o); o.traverse?.((x) => { x.geometry?.dispose?.(); x.material?.dispose?.(); }); } this.app.viewport.requestRender(); }

  async drawGlyphs() {
    this.clearGlyphs(); const s = this.study(); if (!this.active || !s) return;
    const app = this.app; const vp = app.viewport; const seq = (this._gseq = (this._gseq || 0) + 1);
    const size = Math.max(8, vp.bounds(false).getSize(new THREE.Vector3()).length() * 0.12);
    const faceInfo = (hit) => { const bv = vp.bodies.get(hit.body); const m = bv?.header.faces[hit.index]; return m ? { c: new THREE.Vector3(...m.c), n: m.n ? new THREE.Vector3(...m.n) : null, bv, hit } : null; };
    const arrow = (from, dir, color, len = size) => { const a = new THREE.ArrowHelper(dir.clone().normalize(), from, len, color, len * 0.32, len * 0.16); a.traverse((x) => { if (x.material) { x.material.depthTest = false; x.renderOrder = 10; } }); return a; };
    const dirVec = (d) => { const map = { '+x': [1, 0, 0], '-x': [-1, 0, 0], '+y': [0, 1, 0], '-y': [0, -1, 0], '+z': [0, 0, 1], '-z': [0, 0, -1] }; return Array.isArray(d) ? new THREE.Vector3(...d) : (map[d] ? new THREE.Vector3(...map[d]) : null); };
    const faceOverlay = (fi, color) => { const [st, c] = fi.bv.header.face_ranges[fi.hit.index]; const g = new THREE.BufferGeometry(); g.setAttribute('position', fi.bv.geo.getAttribute('position')); g.setIndex(fi.bv.geo.getIndex()); g.setDrawRange(st * 3, c * 3); const m = new THREE.Mesh(g, new THREE.MeshBasicMaterial({ color, transparent: true, opacity: 0.45, depthWrite: false, polygonOffset: true, polygonOffsetFactor: -1, polygonOffsetUnits: -1, side: THREE.DoubleSide })); m.renderOrder = 3; return m; };
    const add = (o) => { if (seq === this._gseq) this.glyphs.add(o); };
    if (!this.plot) {
      for (const f of s.fixtures || []) for (const h of await app.hitsFromRefs(f.faces)) { const fi = h.kind === 'face' && faceInfo(h); if (fi) add(faceOverlay(fi, f.type === 'fixed' ? 0x2f9e5a : 0x2aa3a3)); }
      for (const l of s.loads || []) {
        if (l.type === 'gravity') { const b = vp.bounds(false); if (!b.isEmpty()) add(arrow(b.getCenter(new THREE.Vector3()), dirVec(l.direction || '-z') || new THREE.Vector3(0, 0, -1), 0x8a63d2, size * 1.2)); continue; }
        for (const h of await app.hitsFromRefs(l.faces)) {
          const fi = h.kind === 'face' && faceInfo(h); if (!fi) continue;
          add(faceOverlay(fi, 0xd9480f));
          let d = l.type === 'pressure' || !l.direction || l.direction === 'normal' ? (fi.n ? fi.n.clone().negate() : null) : dirVec(l.direction);
          if (l.vector && (l.magnitude === undefined || l.magnitude === '')) d = new THREE.Vector3(...l.vector);
          if (d && d.lengthSq() > 0) { d.normalize(); add(arrow(fi.c.clone().addScaledVector(d, -size), d, 0xd9480f)); }
        }
      }
      for (const t of s.thermal || []) for (const h of await app.hitsFromRefs(t.faces)) { const fi = h.kind === 'face' && faceInfo(h); if (fi) add(faceOverlay(fi, t.type === 'temperature' ? 0x2f6fed : t.type === 'heat_flux' ? 0xd9480f : 0x2aa3a3)); }
    }
    if (s.type === 'magnetic') {
      for (const [bid, m] of Object.entries(s.magnetic || {})) {
        const bv = vp.bodies.get(bid); if (!bv || m.kind !== 'magnet') continue; const d = dirVec(m.direction || '+z'); if (!d) continue; d.normalize();
        const bb = bv.header.bbox; const c = new THREE.Vector3((bb[0][0] + bb[1][0]) / 2, (bb[0][1] + bb[1][1]) / 2, (bb[0][2] + bb[1][2]) / 2);
        const ext = Math.abs(d.x) * (bb[1][0] - bb[0][0]) + Math.abs(d.y) * (bb[1][1] - bb[0][1]) + Math.abs(d.z) * (bb[1][2] - bb[0][2]);
        const len = Math.max(ext * 1.5, size * 0.6); add(arrow(c.clone().addScaledVector(d, -len / 2), d, 0xe5484d, len));
      }
      if (this.plot) {                // force arrows on the result
        const names = this.plot.header.body_ids || []; const groups = this.plot.header.summary.force_groups || []; const forces = this.plot.header.summary.forces || [];
        const fmax = Math.max(1e-9, ...forces.map((f) => Math.hypot(...f)));
        groups.forEach((g, i) => { const box = new THREE.Box3(); for (const bi of g) { const bv = vp.bodies.get(names[bi]); if (bv) { box.expandByPoint(new THREE.Vector3(...bv.header.bbox[0])); box.expandByPoint(new THREE.Vector3(...bv.header.bbox[1])); } }
          const f = new THREE.Vector3(...forces[i]); if (box.isEmpty() || f.length() < 1e-9) return; add(arrow(box.getCenter(new THREE.Vector3()), f, 0x111111, size * (this.plot.header.summary.dim === '2d' ? 0.9 : 2.2) * (0.35 + 0.65 * f.length() / fmax))); });
      }
    }
    vp.requestRender();
  }

  // ------------------------------------------------------------------ renders for Claude
  async prepareShot(o) {
    if (!o.study) return null;
    const wasActive = this.active, wasSel = this.sel, hadPlot = !!this.plot;
    this.sel = o.study; this.active = true;
    await this.showResult(o.study, o.field);
    if (o.deform_scale !== undefined && this.plot) { this.view.scale = o.deform_scale; this.deform(); }
    if (o.mode !== undefined && this.plot) { this.view.mode = o.mode; this.applyField(); }
    o._draw = (ctx, w, h) => this.drawLegendCanvas(ctx, w, h);
    return () => { this.hideResult(false); this.active = wasActive; this.sel = wasSel; if (hadPlot && wasActive) this.showResult(wasSel); else this.clearGlyphs(); };
  }

  drawLegendCanvas(ctx, w, h) {
    const p = this.plot; if (!p) return; const r = p.range; const bands = this.view.bands; const x = w - 150, y = h - 250, bh = 190;
    ctx.fillStyle = 'rgba(255,255,255,0.92)'; ctx.fillRect(x - 12, y - 34, 152, bh + 52); ctx.fillStyle = '#111'; ctx.font = '600 13px sans-serif'; ctx.fillText(r.title, x - 4, y - 14);
    for (let i = 0; i < bands; i++) { ctx.fillStyle = cssColor((bands - 1 - i + 0.5) / bands, r.reverse); ctx.fillRect(x, y + (i * bh) / bands, 16, bh / bands + 1); }
    ctx.font = '12px monospace'; ctx.fillStyle = '#111';
    for (let i = 0; i < 6; i++) { const v = r.vmax - (r.vmax - r.vmin) * i / 5; ctx.fillText(fmt(v, Math.abs(r.vmax) < 10 ? 3 : 1), x + 24, y + 4 + (i * bh) / 5); }
  }
}

function cap(s) { return s ? s[0].toUpperCase() + s.slice(1) : s; }
function fmtInt(n) { return (n ?? 0).toLocaleString('en-US'); }
