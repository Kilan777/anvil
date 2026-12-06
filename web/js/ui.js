// Small DOM helpers shared by every panel: elements, menus, modals, toasts, number formatting.
import { icon } from './icons.js';

export function el(tag, props = {}, children = []) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (v === undefined || v === null) continue;
    if (k === 'class') e.className = v;
    else if (k === 'html') e.innerHTML = v;
    else if (k === 'text') e.textContent = v;
    else if (k === 'style') e.style.cssText = v;
    else if (k.startsWith('on')) e[k] = v;
    else if (k === 'value') e.value = v;
    else if (k === 'checked' || k === 'disabled' || k === 'hidden' || k === 'spellcheck' || k === 'draggable') e[k] = v;
    else e.setAttribute(k, v);
  }
  for (const c of [].concat(children)) if (c) e.appendChild(typeof c === 'string' ? document.createTextNode(c) : c);
  return e;
}

export function esc(s) { return String(s ?? '').replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c])); }

/** Number for display: up to 4 significant decimals, no trailing zeros. */
export function fmt(v, digits = 3) {
  if (v === null || v === undefined || Number.isNaN(v)) return '–';
  const a = Math.abs(v);
  if (a !== 0 && (a < 1e-3 || a >= 1e7)) return v.toExponential(3);
  return String(+v.toFixed(a >= 1000 ? 1 : a >= 100 ? 2 : digits));
}

export function closeMenus() { document.getElementById('menu-host').innerHTML = ''; }

/** Popup menu at an element or {x,y}. items: {label, icon, key, fn, danger, disabled} | '-' | {head}. */
export function menu(anchor, items) {
  closeMenus();
  const host = document.getElementById('menu-host');
  const m = el('div', { class: 'menu' });
  for (const it of items) {
    if (!it) continue;
    if (it === '-') { m.appendChild(el('div', { class: 'sep' })); continue; }
    if (it.head) { m.appendChild(el('div', { class: 'mh', text: it.head })); continue; }
    const row = el('div', { class: 'mi' + (it.danger ? ' danger' : '') + (it.disabled ? ' dis' : ''),
      html: `${it.icon ? icon(it.icon) : (it.swatch ? `<span class="swatch" style="width:12px;height:12px;border-radius:3px;background:${it.swatch};border:1px solid rgba(0,0,0,.2)"></span>` : '')}<span>${esc(it.label)}</span>${it.key ? `<span class="k">${it.key}</span>` : ''}${it.check ? `<span class="k">✓</span>` : ''}` });
    row.onclick = (e) => { e.stopPropagation(); if (!it.keep) closeMenus(); it.fn?.(); };
    m.appendChild(row);
  }
  host.appendChild(m);
  let x, y;
  if (anchor instanceof Element) { const r = anchor.getBoundingClientRect(); x = r.left; y = r.bottom + 4; } else { x = anchor.x; y = anchor.y; }
  const r = m.getBoundingClientRect();
  if (x + r.width > innerWidth - 8) x = innerWidth - r.width - 8;
  if (y + r.height > innerHeight - 8) y = Math.max(8, innerHeight - r.height - 8);
  m.style.left = `${x}px`; m.style.top = `${y}px`;
  setTimeout(() => {
    const off = (e) => { if (!m.contains(e.target)) { closeMenus(); window.removeEventListener('pointerdown', off, true); } };
    window.addEventListener('pointerdown', off, true);
  });
  return m;
}

/** Modal dialog. build(body, close, footer) fills it in. Returns close(). */
export function modal(title, build, opts = {}) {
  const host = document.getElementById('modal-host');
  const scrim = el('div', { class: 'scrim' });
  const box = el('div', { class: 'modal' + (opts.big ? ' big' : '') });
  const close = () => { scrim.remove(); opts.onClose?.(); };
  const h = el('h3', {}, [el('span', { text: title }), el('span', { class: 'fill' }), el('button', { class: 'btn sm', html: 'Close', onclick: close })]);
  const body = el('div', { class: 'mb' });
  box.appendChild(h); box.appendChild(body);
  const foot = el('div', { class: 'mf' });
  build(body, close, foot);
  if (foot.children.length) box.appendChild(foot);
  scrim.appendChild(box); host.appendChild(scrim);
  scrim.addEventListener('mousedown', (e) => { if (e.target === scrim) close(); });
  scrim.addEventListener('keydown', (e) => { if (e.key === 'Escape') { e.stopPropagation(); close(); } });
  return close;
}

/** Ask for a few text values. Resolves to {id: value} or null. */
export function promptModal(title, fields, okLabel = 'OK') {
  return new Promise((resolve) => {
    let done = false;
    const inputs = {};
    const close = modal(title, (body, closeFn, foot) => {
      for (const f of fields) {
        const inp = f.options
          ? el('select', {}, f.options.map((o) => el('option', { value: o.value ?? o, text: o.label ?? o })))
          : el('input', { type: 'text', value: f.value ?? '', placeholder: f.placeholder || '' });
        if (f.options && f.value !== undefined) inp.value = f.value;
        inputs[f.id] = inp;
        body.appendChild(el('div', { class: 'fld' }, [el('label', { text: f.label }), inp]));
        inp.addEventListener('keydown', (e) => { e.stopPropagation(); if (e.key === 'Enter') ok(); if (e.key === 'Escape') { closeFn(); } });
      }
      const ok = () => { done = true; const out = {}; for (const [k, i] of Object.entries(inputs)) out[k] = i.value; closeFn(); resolve(out); };
      foot.appendChild(el('button', { class: 'btn', text: 'Cancel', onclick: closeFn }));
      foot.appendChild(el('button', { class: 'btn primary', text: okLabel, onclick: ok }));
      setTimeout(() => { const first = Object.values(inputs)[0]; first?.focus(); first?.select?.(); }, 30);
    }, { onClose: () => { if (!done) resolve(null); } });
    return close;
  });
}

export function toast(msg, kind = '') {
  const host = document.getElementById('toasts');
  const t = el('div', { class: 'toast ' + kind, text: msg });
  host.appendChild(t);
  setTimeout(() => t.remove(), kind === 'err' ? 6000 : 2600);
}
