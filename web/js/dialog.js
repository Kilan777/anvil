// Feature dialog: built from the feature's parameter spec, edits live against the server.
import * as THREE from 'three';
import { icon } from './icons.js';
import { el, esc, toast } from './ui.js';
import { getBinary } from './api.js';
import { flatParams } from './main.js';

function visible(spec, params) { return cond(spec.show_if, params); }
function cond(c, params) {
  if (!c) return true;
  if (Array.isArray(c)) return c.some((x) => cond(x, params));
  for (const [k, want] of Object.entries(c)) {
    if (k === 'not') { if (cond(want, params)) return false; continue; }
    let have = params[k];
    if (have && typeof have === 'object' && !Array.isArray(have) && 'shape' in have) have = have.shape;
    if (Array.isArray(want)) { if (!want.includes(have)) return false; } else if (have !== want) return false;
  }
  return true;
}

export class FeatureDialog {
  constructor(app, host) { this.app = app; this.host = host; this.fid = null; this.fields = []; this.closed = {}; }

  get active() { return !!this.fid || !!this.planePick; }

  feature() { return this.app.feature(this.fid); }
  params() { const f = this.feature(); const d = this.app.def(f.type); const out = {}; for (const s of flatParams(d.params)) out[s.id] = s.default; return { ...out, ...f.params }; }

  open(fid, isNew) {
    this.fid = fid; this.isNew = isNew; this.closed = {};
    const f = this.feature(); const d = this.app.def(f.type);
    this.host.innerHTML = '';
    const dlg = el('div', { class: 'dlg' + (flatParams(d.params).some((s) => s.multiline) ? ' wide' : '') });
    const title = el('input', { class: 'title', value: f.name, spellcheck: false });
    title.onkeydown = (e) => { e.stopPropagation(); if (e.key === 'Enter') title.blur(); };
    title.onchange = () => this.app.liveUpdate(this.fid, {}, { name: title.value.trim() || f.name });
    dlg.appendChild(el('div', { class: 'dlg-h' }, [el('span', { class: 'ico', html: icon(d.icon || f.type) }), title,
      el('button', { class: 'ok', title: 'Accept (Enter)', html: icon('check'), onclick: () => this.accept() }),
      el('button', { class: 'cancel', title: 'Cancel (Esc)', html: icon('x'), onclick: () => this.cancel() })]));
    this.body = el('div', { class: 'dlg-b' }); dlg.appendChild(this.body);
    this.err = el('div', { class: 'dlg-err', hidden: true }); dlg.appendChild(this.err);
    this.host.appendChild(dlg); this.dlg = dlg;
    this.renderBody();
    this.focusFirstEmpty();
    this.onState(this.app.state);
    this.app.handles?.sync();
    this.app.tree.render();
  }

  structKey() {
    const f = this.feature(); if (!f) return ''; const d = this.app.def(f.type); const p = this.params();
    return JSON.stringify(flatParams(d.params).filter((s) => ['enum', 'boolean', 'lookup'].includes(s.kind)).map((s) => p[s.id]));
  }

  renderBody() {
    const f = this.feature(); const d = this.app.def(f.type); const p = this.params();
    const activeId = this.app.field?.spec.id;
    this.body.innerHTML = ''; this.fields = []; this.inputs = {};
    this.rendered = this.structKey();
    const build = (specs, host) => {
      for (const s of specs) {
        if (s.kind === 'json') continue;
        if (!visible(s, p)) continue;
        if (s.kind === 'group') {
          const key = s.label; const shut = this.closed[key] ?? s.collapsed;
          const g = el('div', { class: 'grp' + (shut ? ' closed' : '') });
          const h = el('div', { class: 'grp-h', html: `${icon('chevron')}<span>${esc(s.label)}</span>` });
          h.onclick = () => { this.closed[key] = !g.classList.contains('closed'); g.classList.toggle('closed'); };
          g.appendChild(h); build(s.params, g); if (g.children.length > 1) host.appendChild(g);
          continue;
        }
        host.appendChild(this.widget(s, p));
      }
    };
    build(d.params, this.body);
    const again = this.fields.find((x) => x.spec.id === activeId);
    if (again) this.activate(again); else this.deactivate();
  }

  widget(s, p) {
    const app = this.app; const v = p[s.id];
    const set = (val, rebuild) => { app.liveUpdate(this.fid, { [s.id]: val }); if (rebuild) { this.feature().params[s.id] = val; this.renderBody(); } };
    if (s.kind === 'boolean') {
      const cb = el('input', { type: 'checkbox', checked: !!v }); cb.onchange = () => set(cb.checked, true);
      return el('label', { class: 'chk', title: s.help || '' }, [cb, el('span', { text: s.label })]);
    }
    if (s.kind === 'enum') {
      if (s.style === 'tabs') {
        const t = el('div', { class: 'tabs', title: s.label });
        for (const o of s.options) t.appendChild(el('button', { class: o.value === v ? 'on' : '', text: o.label, onclick: () => set(o.value, true) }));
        return t;
      }
      const sel = el('select', {}, s.options.map((o) => el('option', { value: o.value, text: o.label }))); sel.value = v;
      sel.onchange = () => set(sel.value, true);
      return el('div', { class: 'fld' }, [el('label', { text: s.label }), sel]);
    }
    if (s.kind === 'lookup') return this.lookup(s, v || s.default, set);
    if (s.kind === 'ref' || s.kind === 'features') return this.selbox(s, v || []);
    if (s.kind === 'string' && s.multiline) {
      const ta = el('textarea', { spellcheck: false }); ta.value = v ?? '';
      ta.onkeydown = (e) => { e.stopPropagation(); if (e.key === 'Tab') { e.preventDefault(); const st = ta.selectionStart; ta.setRangeText('    ', st, ta.selectionEnd, 'end'); } if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) set(ta.value); };
      let tm; ta.oninput = () => { clearTimeout(tm); tm = setTimeout(() => set(ta.value), 500); };
      this.inputs[s.id] = ta;
      return el('div', { class: 'fld' }, [el('label', { text: s.label + '   (runs as you type)' }), ta]);
    }
    // length / angle / number / integer / string
    const inp = el('input', { type: 'text', class: s.kind === 'string' ? '' : 'expr', value: v ?? '', spellcheck: false, title: s.help || '' });
    let tm;
    inp.oninput = () => { clearTimeout(tm); tm = setTimeout(() => { if (inp.value.trim() !== '') set(s.kind === 'string' ? inp.value : inp.value.trim()); }, 160); };
    inp.onkeydown = (e) => {
      e.stopPropagation();
      if (e.key === 'Enter') { clearTimeout(tm); set(s.kind === 'string' ? inp.value : inp.value.trim()); inp.blur(); this.app.liveIdle().then(() => { if (!e.shiftKey) this.accept(); }); }
      if (e.key === 'Escape') { inp.blur(); }
      if ((e.key === 'ArrowUp' || e.key === 'ArrowDown') && s.kind !== 'string') {      // nudge plain numbers
        const m = inp.value.trim().match(/^(-?\d+\.?\d*)(.*)$/); if (!m) return; e.preventDefault();
        const step = (e.shiftKey ? 10 : e.altKey ? 0.1 : 1) * (e.key === 'ArrowUp' ? 1 : -1);
        inp.value = `${+(parseFloat(m[1]) + step).toFixed(6)}${m[2]}`; clearTimeout(tm); set(inp.value.trim());
      }
    };
    inp.onwheel = (e) => {
      if (document.activeElement !== inp || s.kind === 'string') return;
      const m = inp.value.trim().match(/^(-?\d+\.?\d*)(.*)$/); if (!m) return; e.preventDefault();
      const step = (e.shiftKey ? 10 : e.altKey ? 0.1 : 1) * (e.deltaY < 0 ? 1 : -1);
      inp.value = `${+(parseFloat(m[1]) + step).toFixed(6)}${m[2]}`; clearTimeout(tm); set(inp.value.trim());
    };
    this.inputs[s.id] = inp;
    const f = el('div', { class: 'fld' }, [el('label', { text: s.label }), inp]); f.dataset.pid = s.id;
    return f;
  }

  lookup(s, sel, set) {
    const wrap = el('div', { class: 'fld' }, [el('label', { text: s.label })]);
    const grid = el('div', { class: 'lookup' });
    let node = s.table; const cur = { ...sel };
    while (node && node._level) {
      const level = node._level; const keys = Object.keys(node).filter((k) => !k.startsWith('_'));
      let val = cur[level]; if (!keys.includes(val)) val = keys.includes(node._default) ? node._default : keys[0];
      cur[level] = val;
      const dd = el('select', { title: node._label }, keys.map((k) => el('option', { value: k, text: k }))); dd.value = val;
      const here = node;
      dd.onchange = () => {
        // keep choices below this level when they still exist, otherwise fall back to defaults
        const next = {}; let n = s.table;
        while (n && n._level) {
          const ks = Object.keys(n).filter((k) => !k.startsWith('_'));
          let x = n === here ? dd.value : cur[n._level];
          if (!ks.includes(x)) x = ks.includes(n._default) ? n._default : ks[0];
          next[n._level] = x; n = n[x];
        }
        set(next, true);
      };
      grid.appendChild(dd);
      node = node[val];
    }
    wrap.appendChild(grid);
    return wrap;
  }

  selbox(s, value) {
    const app = this.app;
    const box = el('div', { class: 'selbox', title: s.help || '' });
    const field = {
      spec: s, el: box,
      value: () => this.feature()?.params[s.id] || [],
      set: (refs) => { this.feature().params[s.id] = refs; app.liveUpdate(this.fid, { [s.id]: refs }); draw(); this.showSelection(); app.tree.markSelection(); },
      toggle: (hit) => {
        const kind = app.pickKind(hit, s.kinds); if (!kind) return;
        const ref = app.refFromHit(hit, kind); if (!ref) return;
        let refs = [...field.value()]; const key = JSON.stringify(ref);
        const i = refs.findIndex((r) => JSON.stringify(r) === key || (r.t === ref.t && r.t === 'face' && r.body === ref.body && r.name === ref.name && near(r.sig?.c, ref.sig?.c)) || (r.t === 'body' && ref.t === 'body' && r.id === ref.id));
        if (i >= 0) refs.splice(i, 1); else if (s.max === 1) refs = [ref]; else { if (s.max && refs.length >= s.max) refs.shift(); refs.push(ref); }
        field.set(refs);
        if (s.max && refs.length >= s.max && i < 0) this.advance(field);
      },
      toggleFeature: (fid) => { let ids = [...field.value()]; const i = ids.indexOf(fid); if (i >= 0) ids.splice(i, 1); else ids.push(fid); field.set(ids); },
    };
    const draw = () => {
      box.innerHTML = '';
      const refs = field.value();
      if (!refs.length) box.appendChild(el('span', { class: 'ph', text: s.kind === 'features' ? 'Click features in the list' : 'Click to select' + (s.optional ? ' (optional)' : '') }));
      refs.forEach((r, i) => {
        const label = s.kind === 'features' ? (app.feature(r)?.name || r) : app.refLabel(r);
        const chip = el('span', { class: 'chip' }, [el('span', { text: label, title: label }), el('button', { html: icon('x'), title: 'Remove', onclick: (e) => { e.stopPropagation(); const n = [...field.value()]; n.splice(i, 1); field.set(n); } })]);
        if (s.kind !== 'features') { chip.onmouseenter = async () => app.viewport.setExternalHover((await app.hitsFromRefs([r]))[0] || null); chip.onmouseleave = () => app.viewport.setExternalHover(null); }
        box.appendChild(chip);
      });
    };
    field.draw = draw;
    box.onclick = () => this.activate(field);
    draw();
    this.fields.push(field);
    const f = el('div', { class: 'fld' }, [el('label', { text: s.label }), box]); f.dataset.pid = s.id;
    return f;
  }

  activate(field) {
    for (const f of this.fields) f.el.classList.toggle('active', f === field);
    this.app.field = field;
    this.app.viewport.allow = field.spec.kind === 'features' ? [] : field.spec.kinds;
    this.app.viewport.requestRender();
    this.showSelection(); this.app.tree.markSelection();
  }

  deactivate() {
    for (const f of this.fields) f.el.classList.remove('active');
    this.app.field = null; this.app.viewport.allow = null; this.app.viewport.setSelected([]);
  }

  async showSelection() {
    const f = this.app.field; if (!f || f.spec.kind === 'features') { this.app.viewport.setSelected([]); return; }
    const hits = await this.app.hitsFromRefs(f.value());
    if (this.app.field === f) this.app.viewport.setSelected(hits);
  }

  advance(field) {
    const i = this.fields.indexOf(field);
    const next = this.fields.slice(i + 1).find((f) => !f.value().length && !f.spec.optional);
    if (next) this.activate(next);
  }

  focusFirstEmpty() {
    const first = this.fields.find((f) => !f.value().length && !f.spec.optional) || this.fields[0];
    if (first) this.activate(first); else this.deactivate();
  }

  onState(st) {
    if (!this.fid) return;
    const f = this.feature();
    if (!f) { this.close(); return; }
    if (this.structKey() !== this.rendered) this.renderBody();
    for (const [id, inp] of Object.entries(this.inputs || {})) if (document.activeElement !== inp && f.params[id] !== undefined && String(f.params[id]) !== inp.value) inp.value = f.params[id];
    for (const fl of this.fields) fl.draw();
    const res = st.results[this.fid] || {};
    const hint = !!res.info?.incomplete;                      // nothing selected yet: a prompt, not an error
    const bad = res.status === 'error' || res.status === 'warn';
    this.err.hidden = !bad || !res.message; this.err.textContent = res.message || '';
    this.err.classList.toggle('warn', res.status === 'warn'); this.err.classList.toggle('hint', hint);
    for (const n of this.body.querySelectorAll('.fld')) n.classList.toggle('bad', res.status === 'error' && !hint && !!res.param && n.dataset.pid === res.param);
    this.showSelection();
    this.showDebug(st);
  }

  async showDebug(st) {
    const g = this.app.viewport.groups.debug;
    const clear = () => { for (const o of [...g.children]) { g.remove(o); o.geometry.dispose(); o.material.dispose(); } };
    if (!this.fid || !st.debug.includes(this.fid)) { clear(); this.app.viewport.requestRender(); return; }
    const seq = (this._dseq = (this._dseq || 0) + 1);
    const { header, arrays } = await getBinary(`/api/debugmesh/${this.fid}?rev=${st.rev}`);
    if (seq !== this._dseq) return;
    clear();
    for (const it of header.items) {
      const geo = new THREE.BufferGeometry(); geo.setAttribute('position', new THREE.BufferAttribute(arrays.positions, 3)); geo.setIndex(new THREE.BufferAttribute(arrays.indices, 1)); geo.setDrawRange(it.start * 3, it.count * 3);
      const m = new THREE.Mesh(geo, new THREE.MeshBasicMaterial({ color: it.color, transparent: true, opacity: 0.35, depthTest: false, side: THREE.DoubleSide })); m.renderOrder = 6; g.add(m);
    }
    if (arrays.edge_positions.length) {
      const eg = new THREE.BufferGeometry(); eg.setAttribute('position', new THREE.BufferAttribute(arrays.edge_positions, 3));
      const l = new THREE.LineSegments(eg, new THREE.LineBasicMaterial({ color: header.items[0]?.color || '#ff00ff', depthTest: false, transparent: true, opacity: 0.9 })); l.renderOrder = 7; g.add(l);
    }
    this.app.viewport.requestRender();
  }

  /** Set one parameter from outside the dialog (drag handles in the viewport). */
  setParam(id, val) {
    const f = this.feature(); if (!f) return;
    f.params[id] = val; const inp = this.inputs?.[id]; if (inp && document.activeElement !== inp) inp.value = val;
    this.app.liveUpdate(this.fid, { [id]: val });
  }

  close() {
    this.fid = null; this.host.innerHTML = ''; this.fields = []; this.deactivate(); this.showDebug({ debug: [] });
    this.app.viewport.setExternalHover(null);
    this.app.handles?.sync();
  }

  async accept() {
    if (this.planePick) { this.cancel(); return; }
    if (!this.fid) return;
    await this.app.liveIdle();
    const res = this.app.state.results[this.fid];
    if (res?.status === 'error' && this.isNew) { toast(res.info?.incomplete ? `${res.message} first (or press Esc to cancel)` : (res.message || 'This feature has an error'), 'err'); return; }
    this.close();
    await this.app.op('commit_edit');
  }

  async cancel() {
    if (this.planePick) { this.planePick = null; this.host.innerHTML = ''; this.deactivate(); return; }
    if (!this.fid) return;
    await this.app.liveIdle();
    this.close();
    await this.app.op('cancel_edit');
  }

  /** Ask for a sketch plane, then call cb(ref). */
  pickPlane(cb) {
    this.host.innerHTML = '';
    const dlg = el('div', { class: 'dlg' });
    dlg.appendChild(el('div', { class: 'dlg-h' }, [el('span', { class: 'ico', html: icon('sketch') }), el('input', { class: 'title', value: 'New sketch', disabled: true }),
      el('button', { class: 'cancel', title: 'Cancel (Esc)', html: icon('x'), onclick: () => this.cancel() })]));
    const box = el('div', { class: 'selbox active' }, [el('span', { class: 'ph', text: 'Click a plane or a flat face' })]);
    dlg.appendChild(el('div', { class: 'dlg-b' }, [el('div', { class: 'fld' }, [el('label', { text: 'Sketch plane' }), box])]));
    this.host.appendChild(dlg);
    this.planePick = true;
    const spec = { id: 'plane', kind: 'ref', kinds: ['plane', 'face'], max: 1 };
    this.app.field = { spec, el: box, value: () => [], toggle: (hit) => {
      if (hit.kind === 'face' && this.app.viewport.bodies.get(hit.body).header.faces[hit.index].type !== 'plane') { toast('Pick a flat face'); return; }
      const kind = this.app.pickKind(hit, spec.kinds); if (!kind) return;
      const ref = this.app.refFromHit(hit, kind);
      this.planePick = null; this.host.innerHTML = ''; this.deactivate(); cb(ref);
    } };
    this.app.viewport.allow = spec.kinds;
    this.app.viewport.requestRender();          // hidden planes come back while one is being picked
  }
}

function near(a, b) { return a && b && Math.hypot(a[0] - b[0], a[1] - b[1], a[2] - b[2]) < 1e-4; }
