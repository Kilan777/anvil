// Claude panel: a chat in the right sidebar that drives the model through the server's Claude bridge.
// The server keeps one Claude Code CLI process per conversation (started ahead of the first message: `warm`) and
// streams events over the WebSocket ({type:"claude", event: user|text|status|tool|tool_result|done|error|reset});
// the transcript lives on the server per document, so the panel only renders.  The model view updates by itself
// (state broadcasts), step by step while a batch runs.
import * as api from './api.js';
import { icon } from './icons.js';
import { el, esc, toast } from './ui.js';

const SUGGESTIONS = [
  'Make a 60 x 40 x 6 mm plate with four M4 clearance holes',
  'Add two M4 clearance holes on this face',
  'How heavy is this in PETG?',
  'Round all the outside vertical edges with 3 mm fillets',
];

export class ClaudePanel {
  constructor(app, host) {
    this.app = app; this.host = host;
    this.built = false; this.busy = false; this.loadedFor = null; this.available = true;
    this.texts = new Map();      // text block id -> {el, raw}
    this.tools = new Map();      // tool call id -> row element
    this.status = null; this.turn = null;
    this.models = []; this.model = localStorage.getItem(MODEL_KEY) || null;
    this.stopped = false; this.stopping = null; this.warmedAt = 0;
  }

  // ------------------------------------------------------------------ open / close
  toggle(force) {
    const show = force === undefined ? this.host.hidden : !!force;
    if (show && !this.built) this.build();
    this.host.hidden = !show;
    document.getElementById('btn-claude')?.classList.toggle('on', show);
    this.app.viewport?.resize();
    if (show) { this.load(); this.chips(); setTimeout(() => this.input.focus(), 30); }
  }

  build() {
    this.built = true;
    const h = this.host; h.textContent = ''; h.classList.add('cl');
    this.titleSub = el('span', { class: 'cl-sub' });
    h.appendChild(el('div', { class: 'cl-h' }, [
      el('span', { class: 'cl-mark', html: icon('claude') }), el('span', { text: 'Claude' }), this.titleSub, el('span', { class: 'fill' }),
      this.pick = el('select', { class: 'cl-model', title: 'Model: faster or more thorough', onchange: () => this.setModel(this.pick.value) }),
      el('button', { title: 'New chat (forget this conversation)', html: icon('plus'), onclick: () => this.reset() }),
      el('button', { title: 'Close (C)', html: icon('x'), onclick: () => this.toggle(false) }),
    ]));
    this.log = el('div', { class: 'cl-log' });
    h.appendChild(this.log);
    this.ctx = el('div', { class: 'cl-ctx' });
    h.appendChild(this.ctx);
    this.input = el('textarea', { rows: 1, placeholder: 'Ask Claude to model or change something', spellcheck: false });
    this.btn = el('button', { title: 'Send (Enter)', html: icon('send'), onclick: () => (this.busy ? this.stop() : this.send()) });
    h.appendChild(el('div', { class: 'cl-in' }, [this.input, this.btn]));
    this.input.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) { e.preventDefault(); e.stopPropagation(); this.send(); }
      else if (e.key === 'Escape') { e.stopPropagation(); this.input.blur(); }
    });
    this.input.addEventListener('input', () => { this.grow(); this.warm(); });
    this.input.addEventListener('focus', () => this.warm());
    this.app.on('selection', () => this.chips());
    this.app.on('state', () => { if (!this.host.hidden) { this.load(); this.chips(); } });
    this.empty();
  }

  grow() { const t = this.input; t.style.height = 'auto'; t.style.height = `${Math.min(180, Math.max(38, t.scrollHeight + 2))}px`; }

  // ------------------------------------------------------------------ history (per document)
  docKey() { const st = this.app.state; return st ? (st.path || `unsaved:${st.doc.name}`) : null; }

  async load(force) {
    const key = this.docKey();
    if (!force && key === this.loadedFor) return;
    if (this.busy && !force) return;               // never swap the log under a running turn
    this.loadedFor = key;
    try {
      const h = await api.get('/api/claude/history');
      this.available = h.available !== false;
      this.setModels(h.models || [], h.model);
      this.clear();
      for (const ev of h.events || []) this.apply(ev, true);
      this.setBusy(!!h.running);
      if (!(h.events || []).length) this.empty();
      this.titleSub.textContent = this.app.state?.doc?.name ? ` · ${this.app.state.doc.name}` : '';
      this.scroll(true);
      this.warm(true);
    } catch (e) { this.clear(); this.note(`Could not load the conversation: ${e.message}`, 'err'); }
  }

  // ------------------------------------------------------------------ model choice + keeping the process ready
  setModels(models, current) {
    this.models = models;
    if (!models.some((m) => m.id === this.model)) this.model = current || models[0]?.id || null;
    this.pick.textContent = '';
    for (const m of models) this.pick.appendChild(el('option', { value: m.id, text: m.label, title: `${m.hint || ''}${m.model ? ` (${m.model})` : ''}` }));
    this.pick.hidden = models.length < 2;
    if (this.model) this.pick.value = this.model;
    const cur = models.find((m) => m.id === this.model);
    this.pick.title = cur ? `Model: ${cur.label}. ${cap(cur.hint || '')}` : 'Model';
  }

  setModel(id) {
    this.model = id; localStorage.setItem(MODEL_KEY, id);
    this.setModels(this.models, id);
    this.warm(true);
  }

  // Start (or keep) the conversation's Claude process so the next message does not wait for it. Costs nothing.
  warm(force) {
    if (!this.available || this.busy || this.host.hidden) return;
    if (!force && Date.now() - this.warmedAt < 60000) return;
    this.warmedAt = Date.now();
    api.post('/api/claude/warm', { model: this.model }).catch(() => { /* an older server: the first message starts it */ });
  }

  clear() { this.log.textContent = ''; this.texts.clear(); this.tools.clear(); this.status = null; this.turn = null; }

  empty() {
    if (this.log.children.length) return;
    const box = el('div', { class: 'cl-empty' });
    box.appendChild(el('div', { class: 'cl-hello', html: `${icon('claude')}<b>Model with Claude</b>` }));
    box.appendChild(el('div', { text: this.available
      ? 'Claude works in this document with the same tools you have: sketches, features, variables, measurements, renders, simulations, exports. Select faces or edges first to point at things.'
      : 'The Claude Code CLI (claude) was not found on this machine, so the panel cannot run yet. Install Claude Code and reload.' }));
    for (const s of SUGGESTIONS) box.appendChild(el('span', { class: 'sug', text: s, onclick: () => { this.input.value = s; this.grow(); this.input.focus(); } }));
    this.log.appendChild(box);
  }

  // ------------------------------------------------------------------ selection context
  chips() {
    if (!this.built) return;
    this.ctx.textContent = '';
    const sel = this.app.field ? [] : (this.app.sel || []);
    if (!sel.length) { this.ctx.hidden = true; return; }
    this.ctx.hidden = false;
    this.ctx.appendChild(el('span', { class: 'cl-ctx-l', text: 'Context' }));
    sel.slice(0, 12).forEach((s) => {
      const chip = el('span', { class: 'chip', title: 'Sent to Claude as “this”' }, [el('span', { text: this.app.refLabel(s.ref) }),
        el('button', { html: icon('x'), title: 'Deselect', onclick: () => { const i = this.app.sel.indexOf(s); if (i >= 0) { this.app.sel.splice(i, 1); this.app.selectionChanged(); } } })]);
      this.ctx.appendChild(chip);
    });
    if (sel.length > 12) this.ctx.appendChild(el('span', { class: 'cl-ctx-l', text: `+${sel.length - 12} more` }));
  }

  // ------------------------------------------------------------------ sending
  async send() {
    const text = this.input.value.trim();
    if (!text || this.busy) return;
    if (this.app.sketcher?.active) { toast('Finish the sketch first'); return; }
    try { if (this.app.dialog?.active) await this.app.dialog.accept(); } catch { /* the dialog reports its own errors */ }
    const selection = (this.app.field ? [] : (this.app.sel || [])).map((s) => ({ ref: s.ref, label: this.app.refLabel(s.ref) }));
    this.setBusy(true);
    this.input.value = ''; this.grow();
    try {
      if (this.stopping) await this.stopping;
      await api.post('/api/claude/send', { text, selection, model: this.model });
    } catch (e) {
      this.setBusy(false); this.input.value = text; this.grow();
      this.note(e.message, 'err');
    }
  }

  // Stop is instant here: the panel is usable at once, and what the turn still sends is dropped until its "done".
  async stop() {
    if (!this.busy || this.stopped) return;
    this.stopped = true;
    this.finish({ stopped: true });
    this.stopping = api.post('/api/claude/stop', {}).catch((e) => toast(e.message, 'err')).finally(() => { this.stopping = null; });
    await this.stopping;
  }

  async reset() {
    if (this.busy) await this.stop();
    try { await api.post('/api/claude/reset', {}); } catch (e) { toast(e.message, 'err'); }
    this.clear(); this.setBusy(false); this.empty(); this.input.focus();
    this.warm(true);
  }

  setBusy(b) {
    this.busy = b;
    if (!this.built) return;
    this.btn.innerHTML = icon(b ? 'stop' : 'send'); this.btn.title = b ? 'Stop' : 'Send (Enter)';
    this.btn.classList.toggle('stop', b);
    this.host.classList.toggle('busy', b);
    clearInterval(this.tick);
    if (b) {
      this.t0 = Date.now(); this.setStatus('Sending…');
      this.tick = setInterval(() => this.setStatus(), 1000);           // the seconds keep counting: a sign of life
    } else this.setStatus(null);
  }

  // ------------------------------------------------------------------ events from the server
  onMessage(m) {
    if (!this.built) { if (m.event === 'user') this.busy = true; else if (m.event === 'done') this.busy = false; return; }
    if (this.loadedFor !== this.docKey() && m.event !== 'reset') { this.load(true); return; }
    if (this.stopped) {                              // the user pressed Stop: the rest of that turn is not shown
      if (m.event === 'done') { this.stopped = false; return; }
      if (m.event === 'user' || m.event === 'reset') this.stopped = false; else return;
    }
    this.apply(m, false);
  }

  apply(m, replay) {
    const stick = replay || this.nearBottom();
    switch (m.event) {
      case 'user': {
        this.log.querySelector('.cl-empty')?.remove();
        const b = el('div', { class: 'cl-msg user' });
        if (m.selection?.length) b.appendChild(el('div', { class: 'cl-usel', text: m.selection.length === 1 ? m.selection[0] : `${m.selection.length} selected: ${m.selection.slice(0, 3).join(', ')}${m.selection.length > 3 ? '…' : ''}` }));
        b.appendChild(el('div', { text: m.text }));
        this.add(b); this.turn = { t0: m.ts ? m.ts * 1000 : Date.now(), tools: 0 };
        if (!replay && !this.busy) this.setBusy(true);
        break;
      }
      case 'text': {
        let t = this.texts.get(m.id);
        if (!t) { t = { el: el('div', { class: 'cl-msg ai' }), raw: '' }; this.texts.set(m.id, t); this.add(t.el); }
        t.raw = m.text !== undefined ? m.text : t.raw + (m.delta || '');
        t.el.innerHTML = markdown(t.raw);
        if (!replay && this.busy) this.setStatus('Writing…');
        break;
      }
      case 'status': if (!replay) this.setStatus(m.text); break;
      case 'tool': {
        let row = this.tools.get(m.id);
        if (!row) {                                   // first sight of this call (often while Claude is still writing it)
          row = el('div', { class: 'cl-tool run' });
          row.appendChild(el('div', { class: 'cl-tool-h', onclick: () => row.classList.toggle('open') }, [
            el('span', { class: 'cl-tool-i', html: '<span class="spin"></span>' }), el('span', { class: 'cl-tool-s' }),
            el('span', { class: 'cl-tool-r' }), el('span', { class: 'cl-tool-c', html: icon('chevron') })]));
          row._steps = el('div', { class: 'cl-steps' }); row.appendChild(row._steps);
          row._d = el('div', { class: 'cl-tool-d' });
          row._d.appendChild(el('div', { class: 'cl-tool-n', text: m.name }));
          row._in = el('pre', {}); row._d.appendChild(row._in);
          row.appendChild(row._d);
          this.tools.set(m.id, row); this.add(row);
          if (this.turn) this.turn.tools++;
        }
        row.classList.toggle('writing', !!m.partial);
        row.querySelector('.cl-tool-s').textContent = m.summary || m.name;
        if (m.steps) {                                 // a batch: one line per step, appearing as they are written
          for (let i = row._steps.children.length; i < m.steps.length; i++) row._steps.appendChild(el('div', { text: m.steps[i] }));
          [...row._steps.children].forEach((c, i) => { if (m.steps[i] !== undefined) c.textContent = m.steps[i]; });
        }
        if (m.input !== undefined) row._in.textContent = typeof m.input === 'string' ? m.input : JSON.stringify(m.input, null, 1);
        if (!replay) this.setStatus(m.partial ? `Writing ${m.summary || m.name}…` : `${cap(m.summary || m.name)}…`);
        break;
      }
      case 'tool_result': {
        const row = this.tools.get(m.id); if (!row) break;
        row.classList.remove('run', 'writing'); row.classList.toggle('err', !m.ok);
        row.querySelector('.cl-tool-i').innerHTML = icon(m.ok ? 'check' : 'x');
        const brief = m.ok ? (m.brief && m.brief.length < 60 ? m.brief : 'ok') : (m.brief || 'failed');
        row.querySelector('.cl-tool-r').textContent = `→ ${brief}`;
        row.title = m.brief || '';
        if (m.text) row._d.appendChild(el('pre', { class: 'res', text: m.text }));
        if (m.image) {
          const img = el('img', { class: 'cl-shot', src: m.image, alt: 'What Claude looked at', title: 'Open the picture', loading: 'lazy', onclick: () => window.open(m.image, '_blank') });
          row.appendChild(img);
          img.addEventListener('load', () => { if (this.nearBottom(240)) this.scroll(true); });
        }
        if (!replay) this.setStatus('Thinking…');
        break;
      }
      case 'error': this.note(m.text, 'err', true); break;
      case 'done': this.finish(m, replay); break;
      case 'reset': this.clear(); this.setBusy(false); this.empty(); break;
      default: break;
    }
    if (stick) this.scroll(true);
  }

  // The end of a turn (also called at once when the user presses Stop).
  finish(m, replay) {
    if (!replay) this.setBusy(false);
    for (const r of this.log.querySelectorAll('.cl-tool.run')) { r.classList.remove('run', 'writing'); r.classList.add('cut'); r.querySelector('.cl-tool-i').innerHTML = icon('x'); r.querySelector('.cl-tool-r').textContent = '→ interrupted'; }
    if (!this.turn) return;
    const bits = [];
    if (m.stopped) bits.push('Stopped');
    const ms = m.ms || (m.stopped && !replay ? Date.now() - this.turn.t0 : 0);
    if (ms) bits.push(`${ms >= 60000 ? `${Math.floor(ms / 60000)} min ${Math.round((ms % 60000) / 1000)} s` : `${ms < 9500 ? (ms / 1000).toFixed(1) : Math.round(ms / 1000)} s`}`);
    if (this.turn.tools) bits.push(`${this.turn.tools} tool call${this.turn.tools === 1 ? '' : 's'}`);
    if (m.model) bits.push(m.model);
    if (bits.length) this.add(el('div', { class: 'cl-meta', text: bits.join(' · ') }));
    this.turn = null;
  }

  add(node) { if (this.status) this.log.insertBefore(node, this.status); else this.log.appendChild(node); }

  note(text, kind = '', inLog = false) {
    this.log.querySelector('.cl-empty')?.remove();
    this.add(el('div', { class: `cl-msg ${kind}`, text })); if (!inLog) this.scroll(true);
  }

  // setStatus('text') shows it, setStatus(null) removes the line, setStatus() only refreshes the seconds.
  setStatus(text) {
    if (!this.built) return;
    if (text === null) { this.status?.remove(); this.status = null; return; }
    if (text === undefined && !this.status) return;
    if (!this.status) { this.status = el('div', { class: 'cl-status' }, [el('span', { class: 'spin' }), el('span', {}), el('span', { class: 'cl-secs' })]); this.log.appendChild(this.status); }
    if (text !== undefined) this.status.children[1].textContent = text;
    const secs = this.busy && this.t0 ? Math.floor((Date.now() - this.t0) / 1000) : 0;
    this.status.lastChild.textContent = secs >= 2 ? `${secs} s` : '';
    if (text !== undefined && this.nearBottom(160)) this.scroll(true);
  }

  nearBottom(px = 80) { const l = this.log; return l.scrollHeight - l.scrollTop - l.clientHeight < px; }
  scroll() { this.log.scrollTop = this.log.scrollHeight; }
}

const MODEL_KEY = 'anvil.claude.model';

function cap(s) { return s ? s[0].toUpperCase() + s.slice(1) : s; }

// ---------------------------------------------------------------------- light Markdown (escaped first, never raw HTML)
function inline(s) {
  const code = [];
  s = s.replace(/`([^`\n]+)`/g, (_, c) => { code.push(c); return `\u0001${code.length - 1}\u0001`; });
  s = s.replace(/\*\*([^*\n]+)\*\*/g, '<b>$1</b>').replace(/__([^_\n]+)__/g, '<b>$1</b>');
  s = s.replace(/(^|[\s(])\*([^*\s][^*\n]*?)\*(?=[\s).,;:!?]|$)/g, '$1<i>$2</i>');
  s = s.replace(/\[([^\]\n]+)\]\((https?:\/\/[^\s)]+)\)/g, '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>');
  return s.replace(/\u0001(\d+)\u0001/g, (_, i) => `<code>${code[+i]}</code>`);
}

export function markdown(src) {
  const lines = esc(String(src ?? '')).replace(/\r/g, '').split('\n');
  const out = []; let i = 0;
  const isRow = (l) => /^\s*\|.*\|\s*$/.test(l);
  while (i < lines.length) {
    const l = lines[i];
    if (/^\s*```/.test(l)) {
      const buf = []; i++;
      while (i < lines.length && !/^\s*```/.test(lines[i])) buf.push(lines[i++]);
      i++; out.push(`<pre>${buf.join('\n')}</pre>`); continue;
    }
    if (!l.trim()) { i++; continue; }
    const hm = /^\s*(#{1,4})\s+(.*)$/.exec(l);
    if (hm) { out.push(`<div class="h h${hm[1].length}">${inline(hm[2])}</div>`); i++; continue; }
    if (/^\s*([-*_])\s*\1\s*\1[\s\-*_]*$/.test(l)) { out.push('<hr>'); i++; continue; }
    if (isRow(l) && i + 1 < lines.length && /^\s*\|?[\s:|-]+\|[\s:|-]*$/.test(lines[i + 1])) {
      const cells = (r) => r.trim().replace(/^\||\|$/g, '').split('|').map((c) => inline(c.trim()));
      const head = cells(l); i += 2; const rows = [];
      while (i < lines.length && isRow(lines[i])) rows.push(cells(lines[i++]));
      out.push(`<table><thead><tr>${head.map((c) => `<th>${c}</th>`).join('')}</tr></thead><tbody>${rows.map((r) => `<tr>${r.map((c) => `<td>${c}</td>`).join('')}</tr>`).join('')}</tbody></table>`);
      continue;
    }
    const lm = /^(\s*)([-*•]|\d+[.)])\s+(.*)$/.exec(l);
    if (lm) {
      const ordered = /\d/.test(lm[2]); const items = [];
      while (i < lines.length) {
        const m = /^(\s*)([-*•]|\d+[.)])\s+(.*)$/.exec(lines[i]);
        if (m) { items.push({ depth: m[1].length >= 2 ? 1 : 0, text: m[3] }); i++; }
        else if (lines[i].trim() && /^\s{2,}/.test(lines[i]) && items.length) { items[items.length - 1].text += ` ${lines[i].trim()}`; i++; }
        else break;
      }
      const tag = ordered ? 'ol' : 'ul';
      out.push(`<${tag}>${items.map((it) => `<li${it.depth ? ' class="sub"' : ''}>${inline(it.text)}</li>`).join('')}</${tag}>`);
      continue;
    }
    const buf = [l]; i++;
    while (i < lines.length && lines[i].trim() && !/^\s*(```|#{1,4}\s|([-*•]|\d+[.)])\s)/.test(lines[i]) && !isRow(lines[i])) buf.push(lines[i++]);
    out.push(`<p>${buf.map(inline).join('<br>')}</p>`);
  }
  return out.join('');
}
