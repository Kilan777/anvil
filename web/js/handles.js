// Drag arrows in the viewport for the main dimension of the feature being edited.
// A feature reports them in its result: info.handles = [{param, origin, dir, value, scale?, min?}] (see docs/custom_features.md).
// The arrow sits at origin + dir * value * scale; dragging it along its axis writes a new length into the parameter.
const NS = 'http://www.w3.org/2000/svg';
const STEPS = [0.01, 0.02, 0.05, 0.1, 0.25, 0.5, 1, 2, 5, 10, 25, 50, 100];
const ARROW = 34;             // px: length of the arrow drawn past the tip position
const num = (v) => String(+v.toFixed(4));
const UNIT_MM = { mm: 1, cm: 10, m: 1000, in: 25.4, ft: 304.8 };

export class Handles {
  constructor(app) { this.app = app; this.items = []; this.drag = null; this.hot = -1; this.svg = null; this.tag = null; }

  /** Take the handles of the open dialog's feature from the current state. */
  sync() {
    const app = this.app; const fid = app.dialog?.fid; const st = app.state;
    const src = (fid && !app.sketcher?.active && st?.results[fid]?.info?.handles) || [];
    const items = src.filter((h) => typeof h.value === 'number' && Array.isArray(h.origin) && Array.isArray(h.dir)).map((h) => ({ ...h }));
    if (this.drag) {                                    // keep the value under the cursor steady while the server catches up
      const cur = items.find((h) => h.param === this.drag.param);
      if (cur) cur.value = this.drag.value; else this.drag = null;
    }
    this.items = items; if (this.hot >= items.length) this.hot = -1;
    app.viewport.requestRender();
  }

  _geom(h) {
    const vp = this.app.viewport; const k = h.scale ?? 1;
    const o = h.origin, d = h.dir; const L = h.value * k;
    const a = vp.worldToScreen(o), one = vp.worldToScreen([o[0] + d[0], o[1] + d[1], o[2] + d[2]]);
    const s = [one[0] - a[0], one[1] - a[1]]; const pxmm = Math.hypot(s[0], s[1]);
    if (pxmm < 0.02 * vp.zoom) return null;             // the axis points at the viewer: nothing to grab
    const u = [s[0] / pxmm, s[1] / pxmm];
    const t = vp.worldToScreen([o[0] + d[0] * L, o[1] + d[1] * L, o[2] + d[2] * L]);
    return { a, t, u, pxmm, end: [t[0] + u[0] * ARROW, t[1] + u[1] * ARROW] };
  }

  _hit(p) {
    let best = -1, bd = 10;
    this.items.forEach((h, i) => {
      const g = this._geom(h); if (!g) return;
      const vx = g.end[0] - g.t[0], vy = g.end[1] - g.t[1]; const l2 = vx * vx + vy * vy;
      const tt = Math.max(0, Math.min(1, ((p.x - g.t[0]) * vx + (p.y - g.t[1]) * vy) / l2));
      const dd = Math.hypot(p.x - (g.t[0] + vx * tt), p.y - (g.t[1] + vy * tt));
      if (dd < bd) { bd = dd; best = i; }
    });
    return best;
  }

  hover(p) {
    if (!this.items.length) return false;
    const i = this._hit(p);
    if (i !== this.hot) { this.hot = i; this.app.viewport.canvas.style.cursor = i >= 0 ? 'grab' : 'default'; this.app.viewport.requestRender(); }
    return i >= 0;
  }

  pointerdown(e, p) {
    if (!this.items.length) return false;
    const i = this._hit(p); if (i < 0) return false;
    const h = this.items[i];
    this.drag = { param: h.param, p0: p, v0: h.value, value: h.value };
    this.hot = i; this.app.viewport.canvas.style.cursor = 'grabbing';
    return true;
  }

  pointermove(e, p) {
    const dr = this.drag; if (!dr) return;
    const h = this.items.find((x) => x.param === dr.param); const g = h && this._geom(h); if (!g) return;
    const k = h.scale ?? 1;
    let v = dr.v0 + ((p.x - dr.p0.x) * g.u[0] + (p.y - dr.p0.y) * g.u[1]) / (g.pxmm * k);
    const unit = this.app.state.units || 'mm', f = UNIT_MM[unit];            // values are rounded and written in the document's unit
    const step = (e.shiftKey ? 0.001 : (STEPS.find((s) => s * f * g.pxmm * k >= 5) ?? 100)) * f;      // what 5 px of travel is worth
    v = Math.round(v / step) * step;
    v = Math.max(v, h.min ?? step);
    if (Math.abs(v - dr.value) < 1e-9) return;
    dr.value = h.value = v;
    this.app.dialog.setParam(h.param, `${num(v / f)} ${unit}`);
    this.app.viewport.requestRender();
  }

  pointerup() { this.drag = null; this.app.viewport.canvas.style.cursor = this.hot >= 0 ? 'grab' : 'default'; this.app.viewport.requestRender(); }

  /** Draw (called every rendered frame). */
  frame() {
    if (!this.items.length) { if (this.svg) { this.svg.remove(); this.svg = null; } if (this.tag) { this.tag.remove(); this.tag = null; } return; }
    const host = document.getElementById('overlay');
    if (!this.svg) { this.svg = document.createElementNS(NS, 'svg'); this.svg.setAttribute('class', 'handles'); host.appendChild(this.svg); }
    let html = ''; let tagAt = null;
    this.items.forEach((h, i) => {
      const g = this._geom(h); if (!g) return;
      const on = i === this.hot || this.drag?.param === h.param;
      const [x1, y1] = g.t, [x2, y2] = g.end; const n = [-g.u[1], g.u[0]]; const hl = 11, hw = 5;
      const bx = x2 - g.u[0] * hl, by = y2 - g.u[1] * hl;
      html += `<g class="${on ? 'hot' : ''}"><line x1="${x1}" y1="${y1}" x2="${bx}" y2="${by}"/>`
        + `<polygon points="${x2},${y2} ${bx + n[0] * hw},${by + n[1] * hw} ${bx - n[0] * hw},${by - n[1] * hw}"/><circle cx="${x1}" cy="${y1}" r="2.6"/></g>`;
      if (on) tagAt = { x: x2 + g.u[0] * 26, y: y2 + g.u[1] * 14, text: this.app.fmtLen(h.value) };
    });
    this.svg.innerHTML = html;
    if (tagAt) {
      if (!this.tag) { this.tag = document.createElement('div'); this.tag.className = 'tag handle-tag'; host.appendChild(this.tag); }
      this.tag.textContent = tagAt.text; this.tag.style.left = `${tagAt.x}px`; this.tag.style.top = `${tagAt.y}px`;
    } else if (this.tag) { this.tag.remove(); this.tag = null; }
  }
}
