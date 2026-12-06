// Keyboard shortcuts: one table of commands, each with a default key that the user can change (Shortcuts dialog).
// A key is written like 'F', 'Shift+E', 'Ctrl+Shift+Z', 'Shift+7', 'Delete', 'Space'.
const STORE = 'anvil-shortcuts';
const NAMED = { ' ': 'Space', Escape: 'Esc', ArrowUp: 'Up', ArrowDown: 'Down', ArrowLeft: 'Left', ArrowRight: 'Right' };

/** The key combination of a keyboard event in the notation above ('' for a bare modifier). */
export function combo(e) {
  let k = e.key;
  if (['Shift', 'Control', 'Alt', 'Meta'].includes(k)) return '';
  if (/^Digit\d$/.test(e.code)) k = e.code.slice(5);                 // Shift+7 stays '7', not '&'
  else if (/^Key[A-Z]$/.test(e.code)) k = e.code.slice(3);           // layout letters, whatever Shift / Alt do to e.key
  else if (NAMED[k]) k = NAMED[k];
  else if (k.length === 1) k = k.toUpperCase();
  return `${e.ctrlKey || e.metaKey ? 'Ctrl+' : ''}${e.altKey ? 'Alt+' : ''}${e.shiftKey ? 'Shift+' : ''}${k}`;
}

export class Keymap {
  constructor() {
    this.cmds = [];                       // {id, uid, label, group, when, key (default), run?}
    try { this.user = JSON.parse(localStorage.getItem(STORE) || '{}'); } catch { this.user = {}; }
  }

  /** Register commands. when: 'any' | 'model' | 'sketch' | 'assembly' (where the key is live). Ids are per context. */
  add(group, when, list) {
    for (const c of list || []) {
      if (!c?.id || this.cmds.some((x) => x.id === c.id && x.when === when)) continue;
      this.cmds.push({ ...c, group, when, uid: `${when}:${c.id}`, key: c.key || '' });
    }
  }

  cmd(c, when) { return typeof c === 'string' ? this.cmds.find((x) => x.id === c && (!when || x.when === when)) : c; }
  keyOf(c, when) { c = this.cmd(c, when); if (!c) return ''; return this.user[c.uid] !== undefined ? this.user[c.uid] : c.key; }
  /** The key shown next to a command (for tooltips and menus). */
  label(id, when) { return this.keyOf(id, when); }

  /** The command bound to this key event in one of the given contexts (earlier contexts win). */
  find(e, whens) {
    const k = typeof e === 'string' ? e : combo(e); if (!k) return null;
    for (const w of whens) { const c = this.cmds.find((x) => x.when === w && this.keyOf(x).toLowerCase() === k.toLowerCase()); if (c) return c; }
    return null;
  }

  /** For editors that keep their own command code: the id bound to this key in a context.  '' = the table knows the
   *  context and nothing is bound to the key (so `lookup(e, ctx) ?? own` does not fall back), undefined = unknown context. */
  lookup(e, when) {
    if (!this.cmds.some((x) => x.when === when)) return undefined;
    return this.find(e, [when])?.id ?? '';
  }

  set(c, key) { c = this.cmd(c); if (!c) return; if (key === c.key) delete this.user[c.uid]; else this.user[c.uid] = key; this.save(); }
  reset(c) { c = this.cmd(c); if (c) { delete this.user[c.uid]; this.save(); } }
  resetAll() { this.user = {}; this.save(); }
  changed(c) { return this.user[this.cmd(c)?.uid] !== undefined; }
  save() { localStorage.setItem(STORE, JSON.stringify(this.user)); }

  /** Other commands that would fire on the same key in an overlapping context. */
  clashes(c) {
    c = this.cmd(c); const k = c && this.keyOf(c).toLowerCase(); if (!k) return [];
    const overlap = (a, b) => a === b || (a === 'any' && b !== 'sketch') || (b === 'any' && a !== 'sketch');   // the sketcher takes its keys first
    return this.cmds.filter((x) => x !== c && this.keyOf(x).toLowerCase() === k && overlap(x.when, c.when));
  }
}
