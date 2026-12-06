// Server API client: JSON calls, binary mesh payloads, and the live WebSocket.
export const CLIENT_ID = Math.random().toString(36).slice(2, 10);

/** fetch that rides out a dropped connection (server restart, a cancelled request): GETs are safe to repeat. */
async function fetchRetry(path, tries = 4) {
  for (let i = 0; ; i++) {
    try { return await fetch(path); } catch (e) {
      if (i >= tries - 1) throw e;
      await new Promise((r) => setTimeout(r, 150 * (i + 1) ** 2));
    }
  }
}

export async function get(path) {
  const r = await fetchRetry(path);
  if (!r.ok) throw new Error(await errText(r));
  return r.json();
}

export async function post(path, body) {
  const r = await fetch(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body ?? {}) });
  if (!r.ok) throw new Error(await errText(r));
  const ct = r.headers.get('content-type') || '';
  return ct.includes('json') ? r.json() : r;
}

async function errText(r) {
  try { const j = await r.json(); return j.detail || JSON.stringify(j); } catch { return `${r.status} ${r.statusText}`; }
}

const DTYPES = { float32: Float32Array, float64: Float64Array, uint32: Uint32Array, int32: Int32Array, uint16: Uint16Array, int16: Int16Array, uint8: Uint8Array, int8: Int8Array, int64: BigInt64Array, uint64: BigUint64Array };

/** Unpack the server's binary payload: {header, arrays: {name: TypedArray}} (zero-copy views). */
export function unpack(buf) {
  const hlen = new DataView(buf).getUint32(0, true);
  const header = JSON.parse(new TextDecoder().decode(new Uint8Array(buf, 4, hlen)));
  const base = 4 + hlen;
  const arrays = {};
  for (const a of header.arrays) {
    const T = DTYPES[a.dtype];
    if (!T) throw new Error(`unpack: unsupported array type ${a.dtype} (${a.name})`);
    const n = a.length / T.BYTES_PER_ELEMENT;
    arrays[a.name] = new T(buf, base + a.offset, n);
    arrays[a.name].shape = a.shape;
  }
  return { header, arrays };
}

export async function getBinary(path) {
  const r = await fetchRetry(path);
  if (!r.ok) throw new Error(await errText(r));
  return unpack(await r.arrayBuffer());
}

/** Auto-reconnecting WebSocket with typed message handlers. */
export class Live {
  constructor(role = 'ui') {
    this.role = role; this.handlers = {}; this.queue = []; this.seq = 0; this.waiters = new Map();
    this.connect();
  }
  connect() {
    const proto = location.protocol === 'https:' ? 'wss' : 'ws';
    this.ws = new WebSocket(`${proto}://${location.host}/ws`);
    this.ws.onopen = () => {
      this.ws.send(JSON.stringify({ type: 'hello', role: this.role, client: CLIENT_ID }));
      for (const m of this.queue.splice(0)) this.ws.send(m);
      this.emit('open', {});
    };
    this.ws.onmessage = (e) => {
      const m = JSON.parse(e.data);
      if (m.type === 'solved' && this.waiters.has(m.seq)) { const w = this.waiters.get(m.seq); this.waiters.delete(m.seq); w(m); return; }
      this.emit(m.type, m);
    };
    this.ws.onclose = () => { this.emit('close', {}); setTimeout(() => this.connect(), 800); };
  }
  on(type, fn) { (this.handlers[type] ||= []).push(fn); }
  emit(type, m) { for (const fn of this.handlers[type] || []) fn(m); }
  send(m) {
    const s = JSON.stringify(m);
    if (this.ws.readyState === 1) this.ws.send(s); else this.queue.push(s);
  }
  /** Sketch solve over the socket (lowest latency). Resolves with the solved message. */
  solve(payload) {
    const seq = ++this.seq;
    return new Promise((res) => { this.waiters.set(seq, res); this.send({ type: 'solve', seq, ...payload }); });
  }
}
