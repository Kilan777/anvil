// Anvil sketch editor: draws and edits the sketch feature that is open (entities + constraints on a plane).
//
// The sketch lives here as {E: entities, C: constraints} in the document's own format (see anvil/sketch/solver.py).
// Every edit goes through apply(): change E/C, solve on the server (WebSocket), keep the result or roll back with a
// message, then push the new sketch to the server (liveUpdate) so the regions and the model behind follow.
// Rendering: geometry in the 3D scene on the sketch plane (three.js); dimensions, guides and markers on a 2D canvas
// in #overlay; dimension labels and constraint glyphs as HTML in #overlay.  See docs/sketcher.md.
import * as THREE from 'three';
import { LineSegments2 } from 'three/lines/LineSegments2.js';
import { LineSegmentsGeometry } from 'three/lines/LineSegmentsGeometry.js';
import { LineMaterial } from 'three/lines/LineMaterial.js';
import { icon } from './icons.js';
import { el, menu, toast, fmt, closeMenus } from './ui.js';

const TAU = Math.PI * 2;
const DEG = Math.PI / 180;
const DIMS = new Set(['distance', 'hdistance', 'vdistance', 'length', 'radius', 'diameter', 'angle']);
const IMPLICIT = { O: { type: 'point', x: 0, y: 0, fixed: true, implicit: true }, _Xe: { type: 'point', x: 1, y: 0, fixed: true, hidden: true, implicit: true },
  _Ye: { type: 'point', x: 0, y: 1, fixed: true, hidden: true, implicit: true }, X: { type: 'line', a: 'O', b: '_Xe', implicit: true }, Y: { type: 'line', a: 'O', b: '_Ye', implicit: true } };
const SNAP_PT = 12, SNAP_MID = 10, SNAP_CURVE = 8, SNAP_AXIS = 7;      // CSS pixels (the same physical size at any devicePixelRatio)
const USE_KINDS = ['vertex', 'edge', 'face', 'skpoint', 'skedge'];
const EXT_KINDS = ['vertex', 'edge', 'skpoint', 'skedge'];        // what the cursor can snap to outside this sketch
const dot3 = (a, b) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
const UNIT_MM = { mm: 1, cm: 10, m: 1000, in: 25.4, ft: 304.8 };        // document length units
const UNIT_DIGITS = { mm: 0, cm: 1, m: 3, in: 2, ft: 3 };               // extra decimals so every unit shows about the same resolution

// ---------------------------------------------------------------------------------------------- tools
// key: shortcut shown in the tooltip.  group: tools that share one toolbar button with a drop-down.
const TOOLS = {
  select: { label: 'Select', icon: 'origin', hint: 'Click to select, drag to move. Drag on empty space to box-select.' },
  line: { label: 'Line', icon: 'line', group: 'line', hint: 'Click points. Double-click or Esc ends the chain. Type a length, Tab, an angle.' },
  tline: { label: 'Tangent line between two circles', icon: 'tline', group: 'line', hint: 'Click two circles or arcs: the line that touches both, on the sides you click.' },
  rect: { label: 'Corner rectangle', icon: 'rect', group: 'rect', hint: 'Click two opposite corners (or drag). Type width, Tab, height.' },
  crect: { label: 'Centre rectangle', icon: 'crect', group: 'rect', hint: 'Click the centre, then a corner.' },
  rect3: { label: 'Aligned rectangle (3 points)', icon: 'rect3', group: 'rect', hint: 'Click the two ends of one side, then how wide it is.' },
  circle: { label: 'Circle', icon: 'circle', group: 'circle', hint: 'Click the centre, then a point on the circle. Type a number for the diameter.' },
  circle3: { label: '3-point circle', icon: 'circle3', group: 'circle', hint: 'Click three points the circle passes through.' },
  ellipse: { label: 'Ellipse', icon: 'ellipse', group: 'circle', hint: 'Click the centre, the end of one axis, then a point on the ellipse.' },
  arc: { label: '3-point arc', icon: 'arc', group: 'arc', hint: 'Click the two ends, then a point on the arc. Type a number for the radius.' },
  carc: { label: 'Centre-point arc', icon: 'carc', group: 'arc', hint: 'Click the centre, the start, then the end.' },
  tarc: { label: 'Tangent arc', icon: 'skfillet', group: 'arc', hint: 'Click the end of a line or arc, then where the arc ends.' },
  conic: { label: 'Conic', icon: 'conic', group: 'arc', hint: 'Click the two ends, then the control point (where the end tangents meet). Type a number for rho.' },
  polygon: { label: 'Inscribed polygon', icon: 'polygon', group: 'polygon', hint: 'Click the centre, then a corner. Set the number of sides in the panel.' },
  cpolygon: { label: 'Circumscribed polygon', icon: 'cpolygon', group: 'polygon', hint: 'Click the centre, then the middle of a side. Set the number of sides in the panel.' },
  slot: { label: 'Slot', icon: 'slot', group: 'slot', hint: 'Click the two arc centres, then the width.' },
  slotarc: { label: 'Arc slot', icon: 'slotarc', group: 'slot', hint: 'Click the centre of the bend, the start and the end of the centre line, then the width.' },
  spline: { label: 'Spline', icon: 'spline', group: 'spline', hint: 'Click the points the curve passes through. Double-click or Enter ends it.' },
  bezier: { label: 'Bezier', icon: 'bezier', group: 'spline', hint: 'Click the control points (the curve starts and ends on the first and last). Double-click or Enter ends it.' },
  point: { label: 'Point', icon: 'point', hint: 'Click to place points.' },
  text: { label: 'Text', icon: 'text', hint: 'Click where the text starts, then where its baseline runs to. Edit the words, font and height in the panel.' },
  dxf: { label: 'Insert DXF', icon: 'dxf', group: 'insert', hint: 'Choose a DXF file: its lines, arcs, circles, ellipses and splines come in as sketch geometry.' },
  image: { label: 'Insert image', icon: 'image', group: 'insert', hint: 'Choose a picture to trace over. Dimension the distance between its two lower corners to scale it.' },
  fillet: { label: 'Sketch fillet', icon: 'skfillet', group: 'fillet', hint: 'Click a corner where two lines or arcs meet, then type the radius.' },
  chamfer: { label: 'Sketch chamfer', icon: 'skchamfer', group: 'fillet', hint: 'Click a corner between two lines, then type the distance.' },
  trim: { label: 'Trim', icon: 'trim', group: 'trim', hint: 'Click the piece of a curve to remove (up to the nearest crossings).' },
  extend: { label: 'Extend', icon: 'extend', group: 'trim', hint: 'Click near the end of a line or arc: it grows to the next curve in its way.' },
  split: { label: 'Split', icon: 'split', group: 'trim', hint: 'Click a curve where it should be cut in two (a crossing with another curve is snapped to).' },
  offset: { label: 'Offset', icon: 'offset', hint: 'Click a curve (or select several first), then click where the copy goes.' },
  mirror: { label: 'Mirror', icon: 'mirror', hint: 'Select what to mirror, then click the mirror line.' },
  lpattern: { label: 'Linear pattern', icon: 'sklpattern', group: 'pattern', hint: 'Select what to repeat first. Set count and spacing, or click where the first copy goes. Enter applies.' },
  cpattern: { label: 'Circular pattern', icon: 'skcpattern', group: 'pattern', hint: 'Select what to repeat first. Click the centre point (default: the origin), set the count. Enter applies.' },
  transform: { label: 'Transform', icon: 'transform', hint: 'Move, rotate or scale the selection. Click a point to set the pivot. Enter applies.' },
  use: { label: 'Use / project', icon: 'project', hint: 'Click edges, corners or faces of the model, or curves of other sketches, to project them into the sketch.' },
  dimension: { label: 'Dimension', icon: 'dimension', hint: 'Click one or two things, then click where the dimension goes. Shift+click a circle to measure to its edge.' },
};
/** Constraints that tools add and that only show a glyph (nothing to pick by hand). */
const TIES = {
  pattern: { label: 'Linear pattern', glyph: icon('sklpattern') },
  rotate: { label: 'Circular pattern', glyph: icon('skcpattern') },
  offset: { label: 'Equal offset', glyph: icon('offset') },
};
const CONSTRAINTS = {
  coincident: { label: 'Coincident', glyph: icon('coincident'), n: 2, hint: 'Pick two points, a point and a curve, or two lines (collinear).' },
  horizontal: { label: 'Horizontal', glyph: 'H', hint: 'Pick a line or two points.' },
  vertical: { label: 'Vertical', glyph: 'V', hint: 'Pick a line or two points.' },
  parallel: { label: 'Parallel', glyph: '∥', n: 2, hint: 'Pick two lines.' },
  perpendicular: { label: 'Perpendicular', glyph: '⊥', n: 2, hint: 'Pick two lines.' },
  tangent: { label: 'Tangent', glyph: 'T', n: 2, hint: 'Pick a line and a circle or arc, two circles / arcs, or two curves that meet at an end point (also ellipses, conics, Beziers, splines).' },
  equal: { label: 'Equal', glyph: '=', n: 2, hint: 'Pick two lines (length), two circles / arcs (radius), or two ellipses (both axes).' },
  midpoint: { label: 'Midpoint', glyph: 'M', n: 2, hint: 'Pick a point and a line or arc.' },
  concentric: { label: 'Concentric', glyph: '◎', n: 2, hint: 'Pick two circles or arcs.' },
  symmetric: { label: 'Symmetric', glyph: '↔', n: 3, hint: 'Pick two points (or two lines, circles, arcs, ellipses) and the line they mirror about.' },
  normal: { label: 'Normal', glyph: icon('normal'), n: 2, hint: 'Pick a line and a circle or arc (the line then runs through the centre), or two curves that meet at an end point.' },
  quadrant: { label: 'Quadrant', glyph: icon('quadrant'), n: 2, hint: 'Pick a point and a circle, arc or ellipse: the point goes to the nearest quadrant.' },
  curvature: { label: 'Curvature', glyph: 'G2', n: 2, hint: 'Pick a conic or Bezier and the curve it meets end to end: same direction and curvature there.' },
  pierce: { label: 'Pierce', glyph: icon('pierce'), n: 2, hint: 'Pick a sketch point, then a model edge (or a curve of another sketch) that passes through the sketch plane.' },
  fix: { label: 'Fix', glyph: icon('fix'), n: 1, hint: 'Pick what should stay where it is.' },
};
const MORE_CONS = ['midpoint', 'concentric', 'symmetric', 'normal', 'quadrant', 'curvature', 'pierce', 'fix'];

/** Every keyboard shortcut of the sketch editor, in one table.  main.js registers it in the application's editable
 *  shortcut table (keys.js, context 'sketch'); Sketcher.shortcut() asks that table first and falls back to this one.
 *  id: 'sketch.tool.<tool>', 'sketch.con.<constraint>' or 'sketch.<command>' (see Sketcher.run); '.alt' = a second key.
 *  key: in the notation of keys.js: 'L', 'Shift+A', 'Ctrl+C', 'Enter', 'Esc', 'Delete' ...  Undo / redo belong to the application. */
export const SKETCH_SHORTCUTS = [
  { id: 'sketch.tool.line', label: 'Line', key: 'L' },
  { id: 'sketch.tool.rect', label: 'Corner rectangle', key: 'G' },
  { id: 'sketch.tool.rect.alt', label: 'Corner rectangle (second key)', key: 'R' },
  { id: 'sketch.tool.crect', label: 'Centre rectangle', key: 'Shift+R' },
  { id: 'sketch.tool.circle', label: 'Circle', key: 'C' },
  { id: 'sketch.tool.ellipse', label: 'Ellipse', key: 'Shift+E' },
  { id: 'sketch.tool.arc', label: '3-point arc', key: 'A' },
  { id: 'sketch.tool.carc', label: 'Centre-point arc', key: 'Shift+A' },
  { id: 'sketch.tool.tarc', label: 'Tangent arc', key: 'Shift+T' },
  { id: 'sketch.tool.polygon', label: 'Polygon', key: 'Shift+G' },
  { id: 'sketch.tool.slot', label: 'Slot', key: 'Shift+U' },
  { id: 'sketch.tool.spline', label: 'Spline', key: 'Shift+B' },
  { id: 'sketch.tool.point', label: 'Point', key: 'Shift+P' },
  { id: 'sketch.tool.tline', label: 'Tangent line between two circles', key: '' },
  { id: 'sketch.tool.rect3', label: 'Aligned rectangle (3 points)', key: '' },
  { id: 'sketch.tool.circle3', label: '3-point circle', key: '' },
  { id: 'sketch.tool.conic', label: 'Conic', key: '' },
  { id: 'sketch.tool.cpolygon', label: 'Circumscribed polygon', key: '' },
  { id: 'sketch.tool.slotarc', label: 'Arc slot', key: '' },
  { id: 'sketch.tool.bezier', label: 'Bezier', key: '' },
  { id: 'sketch.tool.text', label: 'Text', key: '' },
  { id: 'sketch.tool.dxf', label: 'Insert DXF', key: '' },
  { id: 'sketch.tool.image', label: 'Insert image', key: '' },
  { id: 'sketch.tool.split', label: 'Split', key: '' },
  { id: 'sketch.tool.fillet', label: 'Sketch fillet', key: 'Shift+F' },
  { id: 'sketch.tool.chamfer', label: 'Sketch chamfer', key: 'Shift+C' },
  { id: 'sketch.tool.trim', label: 'Trim', key: 'M' },
  { id: 'sketch.tool.extend', label: 'Extend', key: 'X' },
  { id: 'sketch.tool.offset', label: 'Offset', key: 'O' },
  { id: 'sketch.tool.mirror', label: 'Mirror', key: 'Shift+J' },
  { id: 'sketch.tool.lpattern', label: 'Linear pattern', key: 'Shift+N' },
  { id: 'sketch.tool.cpattern', label: 'Circular pattern', key: 'Shift+K' },
  { id: 'sketch.tool.transform', label: 'Transform', key: 'Shift+W' },
  { id: 'sketch.tool.use', label: 'Use / project', key: 'U' },
  { id: 'sketch.tool.dimension', label: 'Dimension', key: 'D' },
  { id: 'sketch.con.coincident', label: 'Coincident constraint', key: 'I' },
  { id: 'sketch.con.horizontal', label: 'Horizontal constraint', key: 'H' },
  { id: 'sketch.con.vertical', label: 'Vertical constraint', key: 'V' },
  { id: 'sketch.con.parallel', label: 'Parallel constraint', key: 'B' },
  { id: 'sketch.con.perpendicular', label: 'Perpendicular constraint', key: 'Shift+L' },
  { id: 'sketch.con.tangent', label: 'Tangent constraint', key: 'T' },
  { id: 'sketch.con.equal', label: 'Equal constraint', key: 'E' },
  { id: 'sketch.con.midpoint', label: 'Midpoint constraint', key: 'Shift+M' },
  { id: 'sketch.con.concentric', label: 'Concentric constraint', key: 'Shift+O' },
  { id: 'sketch.con.symmetric', label: 'Symmetric constraint', key: 'Shift+Y' },
  { id: 'sketch.con.fix', label: 'Fix constraint', key: 'Shift+X' },
  { id: 'sketch.con.normal', label: 'Normal constraint', key: '' },
  { id: 'sketch.con.quadrant', label: 'Quadrant constraint', key: '' },
  { id: 'sketch.con.curvature', label: 'Curvature constraint', key: '' },
  { id: 'sketch.con.pierce', label: 'Pierce constraint', key: '' },
  { id: 'sketch.construction', label: 'Construction geometry on / off', key: 'Q' },
  { id: 'sketch.zoomfit', label: 'Zoom to the sketch', key: 'F' },
  { id: 'sketch.normal', label: 'View normal to the sketch', key: 'N' },
  { id: 'sketch.glyphs', label: 'Show / hide constraint glyphs', key: 'K' },
  { id: 'sketch.finish', label: 'Finish the step, then the sketch', key: 'Enter' },
  { id: 'sketch.escape', label: 'Drop the step / leave the tool / clear the selection', key: 'Esc' },
  { id: 'sketch.delete', label: 'Delete the selection', key: 'Delete' },
  { id: 'sketch.delete.alt', label: 'Delete the selection (second key)', key: 'Backspace' },
  { id: 'sketch.selectall', label: 'Select everything', key: 'Ctrl+A' },
  { id: 'sketch.nudge.left', label: 'Nudge the selection left', key: 'Left' },
  { id: 'sketch.nudge.right', label: 'Nudge the selection right', key: 'Right' },
  { id: 'sketch.nudge.up', label: 'Nudge the selection up', key: 'Up' },
  { id: 'sketch.nudge.down', label: 'Nudge the selection down', key: 'Down' },
  { id: 'sketch.nudge.bigleft', label: 'Nudge the selection left, ten steps', key: 'Shift+Left' },
  { id: 'sketch.nudge.bigright', label: 'Nudge the selection right, ten steps', key: 'Shift+Right' },
  { id: 'sketch.nudge.bigup', label: 'Nudge the selection up, ten steps', key: 'Shift+Up' },
  { id: 'sketch.nudge.bigdown', label: 'Nudge the selection down, ten steps', key: 'Shift+Down' },
  { id: 'sketch.copy', label: 'Copy the selection', key: 'Ctrl+C' },
  { id: 'sketch.cut', label: 'Cut the selection', key: 'Ctrl+X' },
  { id: 'sketch.paste', label: 'Paste at the cursor', key: 'Ctrl+V' },
];
/** The key combination of a keyboard event, written as keys.js writes it (Ctrl also stands for the Mac command key). */
function comboOf(e) {
  let k = e.key;
  if (['Shift', 'Control', 'Alt', 'Meta'].includes(k)) return '';
  if (/^Digit\d$/.test(e.code || '')) k = e.code.slice(5);
  else if (/^Key[A-Z]$/.test(e.code || '')) k = e.code.slice(3);
  else if (k === ' ') k = 'Space';
  else if (k === 'Escape') k = 'Esc';
  else if (/^Arrow/.test(k)) k = k.slice(5);
  else if (k.length === 1) k = k.toUpperCase();
  return `${e.ctrlKey || e.metaKey ? 'Ctrl+' : ''}${e.altKey ? 'Alt+' : ''}${e.shiftKey ? 'Shift+' : ''}${k}`;
}
/** How far an arrow key moves the selection, per document unit (millimetres); Shift = ten times that. */
const NUDGE_MM = { mm: 1, cm: 1, m: 10, in: 25.4 / 16, ft: 25.4 };

// ---------------------------------------------------------------------------------------------- 2D maths
const sub = (a, b) => [a[0] - b[0], a[1] - b[1]];
const add = (a, b) => [a[0] + b[0], a[1] + b[1]];
const mul = (a, s) => [a[0] * s, a[1] * s];
const dot = (a, b) => a[0] * b[0] + a[1] * b[1];
const cross = (a, b) => a[0] * b[1] - a[1] * b[0];
const len = (a) => Math.hypot(a[0], a[1]);
const dist = (a, b) => Math.hypot(a[0] - b[0], a[1] - b[1]);
const unit = (a) => { const l = len(a) || 1; return [a[0] / l, a[1] / l]; };
const perp = (a) => [-a[1], a[0]];
const lerp = (a, b, t) => [a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t];
const wrap = (a) => { a %= TAU; return a < 0 ? a + TAU : a; };
const wrapPi = (a) => { a = wrap(a); return a > Math.PI ? a - TAU : a; };
const ang = (c, p) => Math.atan2(p[1] - c[1], p[0] - c[0]);
const clone = (o) => JSON.parse(JSON.stringify(o));
const esc = (s) => String(s ?? '').replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
const css = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();
const round = (v, d = 3) => +(+v).toFixed(d);

/** Closest point on segment a-b to p: {pt, t (clamped 0..1), d}. */
function nearSeg(p, a, b) {
  const ab = sub(b, a); const l2 = dot(ab, ab) || 1e-18;
  const t = Math.max(0, Math.min(1, dot(sub(p, a), ab) / l2));
  const pt = lerp(a, b, t);
  return { pt, t, d: dist(p, pt) };
}
/** Foot of the perpendicular from p onto the infinite line a-b. */
function foot(p, a, b) { const ab = sub(b, a); const t = dot(sub(p, a), ab) / (dot(ab, ab) || 1e-18); return lerp(a, b, t); }

/** Infinite-line intersection of a-b and c-d: {pt, t (along a-b), u (along c-d)} or null when parallel. */
function lineLine(a, b, c, d) {
  const r = sub(b, a), s = sub(d, c); const den = cross(r, s);
  if (Math.abs(den) < 1e-12 * (len(r) * len(s) + 1e-12)) return null;
  const t = cross(sub(c, a), s) / den, u = cross(sub(c, a), r) / den;
  return { pt: lerp(a, b, t), t, u };
}
/** Parameters t along a-b (infinite line) where it meets the circle. */
function lineCircle(a, b, c, r) {
  const d = sub(b, a), f = sub(a, c); const A = dot(d, d), B = 2 * dot(f, d), Cc = dot(f, f) - r * r;
  let disc = B * B - 4 * A * Cc;
  if (A < 1e-18) return [];
  if (disc < -1e-9 * Math.max(1, B * B)) return [];
  disc = Math.sqrt(Math.max(0, disc));
  return disc < 1e-9 ? [-B / (2 * A)] : [(-B - disc) / (2 * A), (-B + disc) / (2 * A)];
}
function circleCircle(c1, r1, c2, r2) {
  const d = dist(c1, c2);
  if (d < 1e-12 || d > r1 + r2 + 1e-9 || d < Math.abs(r1 - r2) - 1e-9) return [];
  const a = (r1 * r1 - r2 * r2 + d * d) / (2 * d); const h = Math.sqrt(Math.max(0, r1 * r1 - a * a));
  const u = unit(sub(c2, c1)); const m = add(c1, mul(u, a)); const n = perp(u);
  return h < 1e-9 ? [m] : [add(m, mul(n, h)), add(m, mul(n, -h))];
}
/** Centre of the circle through three points (null when they are in line). */
function circumcentre(a, b, c) {
  const d = 2 * (a[0] * (b[1] - c[1]) + b[0] * (c[1] - a[1]) + c[0] * (a[1] - b[1]));
  if (Math.abs(d) < 1e-12) return null;
  const a2 = dot(a, a), b2 = dot(b, b), c2 = dot(c, c);
  return [(a2 * (b[1] - c[1]) + b2 * (c[1] - a[1]) + c2 * (a[1] - b[1])) / d, (a2 * (c[0] - b[0]) + b2 * (a[0] - c[0]) + c2 * (b[0] - a[0])) / d];
}
/** Smooth curve through points (natural cubic spline over chord length): the stand-in shown until the server's exact curve arrives. */
function splinePoly(pts, closed) {
  let P = pts.map((p) => [p[0], p[1]]);
  if (P.length < 2) return P;
  if (closed) P = [...P, P[0]];
  const n = P.length; if (n === 2) return P;
  const t = [0]; for (let i = 1; i < n; i++) t.push(t[i - 1] + Math.max(1e-9, dist(P[i], P[i - 1])));
  const solve = (k) => {         // second derivatives M of the natural spline through (t, P[.][k])
    const a = new Array(n).fill(0), b = new Array(n).fill(1), c = new Array(n).fill(0), d = new Array(n).fill(0);
    for (let i = 1; i < n - 1; i++) {
      const h0 = t[i] - t[i - 1], h1 = t[i + 1] - t[i];
      a[i] = h0; b[i] = 2 * (h0 + h1); c[i] = h1; d[i] = 6 * ((P[i + 1][k] - P[i][k]) / h1 - (P[i][k] - P[i - 1][k]) / h0);
    }
    for (let i = 1; i < n; i++) { const w = a[i] / b[i - 1]; b[i] -= w * c[i - 1]; d[i] -= w * d[i - 1]; }
    const M = new Array(n).fill(0); M[n - 1] = d[n - 1] / b[n - 1];
    for (let i = n - 2; i >= 0; i--) M[i] = (d[i] - c[i] * M[i + 1]) / b[i];
    return M;
  };
  const Mx = solve(0), My = solve(1); const out = [];
  for (let i = 0; i < n - 1; i++) {
    const h = t[i + 1] - t[i]; const N = 14;
    for (let j = 0; j < N; j++) {
      const s = j / N, A = 1 - s, B = s;
      const f = (k, M) => A * P[i][k] + B * P[i + 1][k] + ((A * A * A - A) * M[i] + (B * B * B - B) * M[i + 1]) * h * h / 6;
      out.push([f(0, Mx), f(1, My)]);
    }
  }
  out.push(P[n - 1]);
  return out;
}

/** Id prefix of every entity type that is not a point (also: the list of those types). */
const PREFIX = { line: 'l', circle: 'c', arc: 'a', spline: 's', ellipse: 'e', earc: 'ea', conic: 'cn', bezier: 'bz', text: 't', image: 'im' };
const TYPE_NAME = { point: 'Point', line: 'Line', circle: 'Circle', arc: 'Arc', spline: 'Spline', ellipse: 'Ellipse', earc: 'Elliptical arc', conic: 'Conic', bezier: 'Bezier', text: 'Text', image: 'Image' };
/** Weight of the middle pole of a conic (a rational quadratic Bezier) for its rho. */
const conicW = (rho) => { const r = Math.min(Math.max(rho ?? 0.5, 1e-3), 1 - 1e-3); return r / (1 - r); };
const lerp3 = (a, b, t) => [a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, a[2] + (b[2] - a[2]) * t];
const homog = (P, W) => P.map((q, i) => { const w = W ? W[i] : 1; return [q[0] * w, q[1] * w, w]; });
/** Point at t of the (rational) Bezier curve with control points P and weights W (or none). */
function bezierAt(P, t, W) {
  const Q = homog(P, W);
  for (let k = Q.length - 1; k > 0; k--) for (let i = 0; i < k; i++) Q[i] = lerp3(Q[i], Q[i + 1], t);
  return [Q[0][0] / Q[0][2], Q[0][1] / Q[0][2]];
}
/** The two halves of a (rational) Bezier cut at t: {L: {P, W}, R: {P, W}} (de Casteljau; exact). */
function bezierSplit(P, t, W) {
  let Q = homog(P, W); const L = [Q[0]], R = [Q[Q.length - 1]];
  while (Q.length > 1) { const N = []; for (let i = 0; i + 1 < Q.length; i++) N.push(lerp3(Q[i], Q[i + 1], t)); Q = N; L.push(Q[0]); R.unshift(Q[Q.length - 1]); }
  const out = (H) => ({ P: H.map((h) => [h[0] / h[2], h[1] / h[2]]), W: H.map((h) => h[2]) });
  return { L: out(L), R: out(R) };
}
/** Point at u (0..1) of a clamped B-spline: control points P, degree p, flat knot vector U, weights W (or none). */
function bsplineAt(P, p, U, u, W) {
  const n = P.length - 1; u = Math.min(Math.max(u, U[p]), U[n + 1]);
  let k = p; while (k < n && u >= U[k + 1]) k++;
  const H = homog(P, W); const d = []; for (let j = 0; j <= p; j++) d.push(H[j + k - p]);
  for (let r = 1; r <= p; r++) for (let j = p; j >= r; j--) {
    const i = j + k - p; const den = U[i + p - r + 1] - U[i]; const a = den > 1e-14 ? (u - U[i]) / den : 0;
    d[j] = lerp3(d[j - 1], d[j], a);
  }
  return [d[p][0] / d[p][2], d[p][1] / d[p][2]];
}
/** Segments [p, q] of a polyline that may hold gaps (null entries between separate pieces, as in a text outline). */
function segsOf(pl) { const out = []; for (let i = 0; i + 1 < pl.length; i++) if (pl[i] && pl[i + 1]) out.push([pl[i], pl[i + 1]]); return out; }
/** Corners of the box around a polyline: [lo, hi] (null entries are skipped). */
function boxOf(pl) { let lo = [Infinity, Infinity], hi = [-Infinity, -Infinity]; for (const q of pl) if (q) { lo = [Math.min(lo[0], q[0]), Math.min(lo[1], q[1])]; hi = [Math.max(hi[0], q[0]), Math.max(hi[1], q[1])]; } return [lo, hi]; }

const POINT_MAT = () => new THREE.ShaderMaterial({
  uniforms: { dpr: { value: window.devicePixelRatio || 1 }, ring: { value: new THREE.Color('#ffffff') } }, transparent: true, depthTest: false,
  vertexShader: 'attribute vec3 pcolor; attribute float psize; varying vec3 vc; uniform float dpr; void main(){ vc = pcolor; gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0); gl_PointSize = psize * dpr; }',
  fragmentShader: 'varying vec3 vc; uniform vec3 ring; void main(){ vec2 c = gl_PointCoord - 0.5; float d = dot(c, c); if (d > 0.25) discard; gl_FragColor = vec4(d > 0.125 ? ring : vc, 1.0);\n#include <colorspace_fragment>\n}',
});

// ============================================================================================== Sketcher
export class Sketcher {
  constructor(app) {
    this.app = app; this.active = false;
    this.tool = 'select'; this.ts = {};
    this.variant = { line: 'line', rect: 'rect', arc: 'arc', circle: 'circle', polygon: 'polygon', slot: 'slot', spline: 'spline', insert: 'dxf', fillet: 'fillet', trim: 'trim', pattern: 'lpattern' };      // the tool each drop-down button currently stands for
    this.sides = 6; this.showGlyphs = true; this.constructionMode = false;
    this.E = {}; this.C = []; this.info = { ok: true, free: {}, conflicts: [], redundant: [], dof: 0 };
    this.selE = new Set(); this.selC = new Set();
    this.chain = Promise.resolve();
    this.woken = []; this.wokenLines = []; this.extPts = [];
  }

  /** The inference under the cursor (see snapAt).  Setting it refreshes the highlight of what would be snapped to. */
  get snapNow() { return this._snap || null; }
  set snapNow(s) { this._snap = s || null; this.noteSnap(this._snap); }

  // ------------------------------------------------------------------------------------------ enter / leave
  async enter(fid, isNew) {
    const app = this.app, vp = app.viewport;
    const f = app.feature(fid); const sk = app.state.sketches[fid];
    if (!f || !sk) {
      toast(app.state.results?.[fid]?.message || 'This sketch has no plane to draw on', 'err');
      await app.op('cancel_edit'); return;
    }
    this.fid = fid; this.isNew = isNew; this.plane = sk.plane;
    const solved = sk.entities || {};
    this.E = clone(Object.keys(solved).length ? solved : (f.params.entities || {}));
    for (const k of Object.keys(this.E)) if (k.includes('~')) delete this.E[k];        // (the outline pieces of texts: listed by the server for the viewport only)
    this.C = clone(f.params.constraints || []);
    this.counters = null;
    for (const c of this.C) if (c.id === undefined || c.id === null || c.id === '') c.id = this.newId('k');
    this.info = { dof: sk.dof ?? 0, free: sk.free || {}, conflicts: sk.conflicts || [], redundant: sk.redundant || [], ok: sk.ok !== false, errors: [] };
    this.regions = sk.regions || []; this.polylines = sk.polylines || {}; this.polyKey = this.splineKey(); this.gotCurves = false;
    this.undoStack = []; this.redoStack = [];
    this.selE = new Set(); this.selC = new Set(); this.hover = null; this.snapNow = null; this.preview = null; this.woken = []; this.wokenLines = []; this.extPts = [];
    this.chain = Promise.resolve(); this.closing = false; this.dragging = false; this.editor = null;
    this.varKey = JSON.stringify((app.state.variables || []).map((v) => [v.name, v.value]));
    this.active = true;
    vp.hiddenSketchOverride = fid;
    await vp.sync(app.state);
    this.buildScene(); this.buildOverlay(); this.buildPanel(); this.showImages(app.state);
    app.buildToolbar();
    this.prevOnRender = app.onRender;
    app.onRender = () => { this.prevOnRender?.(); if (this.active) this.frame(); };
    vp.setTool({ cursor: 'default', pointerdown: (e, p) => this.onDown(e, p), pointermove: (e, p) => this.onMove(e, p),
      pointerup: (e, p) => this.onUp(e, p), dblclick: (e, p) => this.onDbl(e, p) });
    // redo inside the sketch: main.js routes Ctrl+Z to sketcher.undo() but redo to the document, so catch it first
    this.keyCap = (e) => {
      if (!this.active || !(e.ctrlKey || e.metaKey)) return;
      const k = e.key.toLowerCase(); const t = e.target;
      if (t && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA' || t.tagName === 'SELECT' || t.isContentEditable)) return;
      if (this.app.capturingKey || document.querySelector('.scrim')) return;          // the Shortcuts dialog / a modal has the keyboard
      if ((k === 'z' && e.shiftKey) || k === 'y') { e.preventDefault(); e.stopImmediatePropagation(); this.redo(); return; }
      const id = this.shortcut(e);                                                     // Ctrl+C / X / V / A of the sketch
      if (id && this.run(id, e)) e.stopImmediatePropagation();
    };
    window.addEventListener('keydown', this.keyCap, true);
    const rb = document.getElementById('btn-redo'); this.prevRedo = rb.onclick; rb.onclick = () => this.redo();
    this.setTool('select');
    this.lookNormal(true);
    this.rebuild(); this.updateStatus(); this.undoButtons();
    // (the state's polylines leave out the straight pieces of text outlines: a solve brings them all)
    if (sk.dof === null || sk.dof === undefined || Object.values(this.E).some((e) => e.type === 'text')) this.queue(() => this.refreshInfo());
  }

  /** Put the app back the way it was (the caller then commits or cancels the edit). */
  leave() {
    const app = this.app, vp = app.viewport;
    this.closeEditor(false); this.closeTyped();
    this.snapNow = null; this.extPts = []; vp.setExternalHover?.(null);
    this.active = false;
    vp.setTool(null); vp.hiddenSketchOverride = null;
    this.dropScene(); this.dropOverlay();
    document.getElementById('dialog-host').innerHTML = '';
    app.onRender = this.prevOnRender;
    window.removeEventListener('keydown', this.keyCap, true);
    document.getElementById('btn-redo').onclick = this.prevRedo;
    document.getElementById('toolbar').classList.remove('sk');
    document.getElementById('hud').textContent = '';
    app.buildToolbar();
    this.showImages(app.state);
    vp.requestRender();
  }

  /** True while the server is still in the edit transaction of this editor's sketch. */
  mine(st = this.app.state) { return !!st && st.edit?.fid === this.fid && st.doc.features.some((f) => f.id === this.fid && f.type === 'sketch'); }

  /** Resolves when no edit is in flight and the server has the current sketch. */
  async idle() { await this.chain; await this.app.liveIdle(); await this.chain; }

  async finish() {
    if (!this.active || this.closing) return;
    this.closing = true;
    try {
      await this.closeEditor(true); this.closeTyped(); this.cancelOp();
      await this.idle();
      if (!this.active) return;
      if (!this.mine()) { this.leave(); await this.app.viewport.sync(this.app.state); return; }
      this.app.liveUpdate(this.fid, { entities: clone(this.E), constraints: clone(this.C) });
      await this.app.liveIdle();
      this.leave();
      try { await this.app.op('commit_edit'); } catch { await this.app.viewport.sync(this.app.state); }
    } finally { this.closing = false; }
  }

  async cancel() {
    if (!this.active || this.closing) return;
    this.closing = true;
    try {
      this.closeEditor(false); this.closeTyped(); this.cancelOp();
      await this.chain; await this.app.liveIdle();
      if (!this.active) return;
      const ours = this.mine();
      this.leave();
      if (!ours) { await this.app.viewport.sync(this.app.state); return; }
      try { await this.app.op('cancel_edit'); } catch { await this.app.viewport.sync(this.app.state); }
    } finally { this.closing = false; }
  }

  /** New state from the server: regions (and exact spline curves) for the sketch as last pushed. */
  onState(st) {
    this.showImages(st);
    if (!this.active) return;
    if (!this.closing && !this.mine(st)) {
      // the edit this editor belongs to is gone: another window (or Claude) opened another document, cancelled or
      // committed it.  Step out without sending anything - this sketch must never be written into a different document.
      this.leave(); toast('The sketch was closed from outside this window'); this.app.viewport.sync(st);
      return;
    }
    const sk = st.sketches?.[this.fid];
    if (!sk) { this.regions = []; this.buildRegions(); return; }
    const vk = JSON.stringify((st.variables || []).map((v) => [v.name, v.value]));
    if (this.varKey !== undefined && vk !== this.varKey) { this.varKey = vk; this.queue(async () => { await this.refreshInfo(); this.changed(); }); return; }
    this.varKey = vk;
    if (this.app.livePending) return;                     // a newer push is on its way
    this.regions = sk.regions || []; this.regionsStale = false;
    if (!this.gotCurves) { this.polylines = sk.polylines || {}; this.polyKey = this.splineKey(); }       // (every solve brings the exact curves itself)
    if (sk.plane && JSON.stringify(sk.plane) !== JSON.stringify(this.plane)) { this.plane = sk.plane; this.placeGroup(); }
    // projected geometry follows the model: take its position from the server
    let moved = false;
    for (const [id, e] of Object.entries(this.E)) {
      const s = sk.entities?.[id]; if (!s || !e.ref) continue;
      const ids = e.type === 'point' ? [id] : this.pointsOf(e);
      for (const p of ids) { const a = this.E[p], b = sk.entities[p]; if (a && b && (Math.abs(a.x - b.x) > 1e-9 || Math.abs(a.y - b.y) > 1e-9)) { a.x = b.x; a.y = b.y; moved = true; } a && (a.fixed = true); }
      if (e.type === 'circle' && Math.abs(e.r - s.r) > 1e-9) { e.r = s.r; moved = true; }
      if (s.lost) e.lost = true; else delete e.lost;
    }
    this.undoButtons();
    if (moved) this.rebuild(); else { this.buildRegions(); if (!this.gotCurves && Object.keys(this.polylines).length) this.rebuild(); }
  }

  // ------------------------------------------------------------------------------------------ sketch data
  pt(id) { const e = this.E[id] || IMPLICIT[id]; return e ? [e.x, e.y] : [0, 0]; }
  ent(id) { return this.E[id] || IMPLICIT[id]; }
  isCurve(id) { const t = this.ent(id)?.type; return !!PREFIX[t] && t !== 'image'; }
  snap() { return JSON.stringify({ E: this.E, C: this.C }); }
  restore(s) { const o = JSON.parse(s); this.E = o.E; this.C = o.C; this.pruneSelection(); }
  /** Fingerprint of the curves whose exact shape comes from the server (splines, text outlines): are this.polylines current? */
  splineKey() {
    const P = (p) => this.pt(p).map((v) => v.toFixed(6)).join(',');
    return Object.entries(this.E).filter(([, e]) => e.type === 'spline' || e.type === 'text').map(([id, e]) => (e.type === 'spline'
      ? id + ':' + e.pts.map(P).join(';') + '/' + Object.entries(e.tan || {}).map(([k, h]) => k + P(h)).join(';') + (e.closed ? 'c' : '')
      : id + ':' + P(e.a) + ';' + P(e.b) + '/' + [e.text, e.font, e.h, !!e.bold, !!e.italic].join('\u0001'))).join('|');
  }

  newId(prefix) {
    if (!this.counters) {
      this.counters = {};
      const see = (id) => { const m = /^([A-Za-z_]+?)(\d+)$/.exec(String(id)); if (m) this.counters[m[1]] = Math.max(this.counters[m[1]] || 0, +m[2]); };
      Object.keys(this.E).forEach(see); this.C.forEach((c) => see(c.id));
    }
    let n = (this.counters[prefix] || 0) + 1;
    while (this.E[prefix + n] || IMPLICIT[prefix + n]) n++;
    this.counters[prefix] = n;
    return prefix + n;
  }

  addPoint(u, v) { const id = this.newId('p'); this.E[id] = { type: 'point', x: u, y: v }; return id; }
  addCurve(prefix, e) { const id = this.newId(prefix); if (this.constructionMode) e.construction = true; this.E[id] = e; return id; }
  addLine(a, b) { return this.addCurve('l', { type: 'line', a, b }); }
  addCon(c) { c.id = this.newId('k'); this.C.push(c); return c.id; }
  /** Point ids a curve is built on. */
  pointsOf(e) {
    switch (e?.type) {
      case 'line': case 'text': case 'image': return [e.a, e.b];
      case 'arc': case 'ellipse': return [e.c, e.a, e.b];
      case 'earc': return [e.c, e.a, e.b, e.s, e.e];
      case 'circle': return [e.c];
      case 'spline': return [...e.pts, ...Object.values(e.tan || {})];
      case 'bezier': return [...e.pts];
      case 'conic': return [e.a, e.b, e.p];
      default: return [];
    }
  }
  /** The two end points of an open curve ([] for closed ones). */
  endsOf(e) {
    switch (e?.type) {
      case 'line': case 'arc': case 'conic': return [e.a, e.b];
      case 'earc': return [e.s, e.e];
      case 'bezier': case 'spline': return e.closed ? [] : [e.pts[0], e.pts[e.pts.length - 1]];
      default: return [];
    }
  }
  refsOf(c) { return [c.a, c.b, c.line, c.c, c.d].filter((x) => x !== undefined && x !== null); }
  curvesAt(pid) { return Object.entries(this.E).filter(([, e]) => e.type !== 'point' && this.pointsOf(e).includes(pid)).map(([id]) => id); }
  isFixedEnt(id) { const e = this.ent(id); if (!e) return false; if (e.implicit || e.ref || e.fixed) return true; const ps = this.pointsOf(e); return e.type !== 'point' && ps.length > 0 && ps.every((p) => this.ent(p)?.fixed || IMPLICIT[p]); }

  /** Delete entities (curves take their now-unused points along) and every constraint that pointed at something deleted. */
  removeEntities(ids) {
    const maybe = new Set();
    for (const id of ids) { const e = this.E[id]; if (!e || e.type === 'point') continue; this.pointsOf(e).forEach((p) => maybe.add(p)); delete this.E[id]; }
    for (const id of ids) { const e = this.E[id]; if (e?.type === 'point' && !this.curvesAt(id).length) delete this.E[id]; }
    for (const p of maybe) if (this.E[p] && !this.curvesAt(p).length && !ids.includes(p) && !this.keepPoint?.has(p)) delete this.E[p];
    this.cleanRefs();
  }
  cleanRefs() {
    this.C = this.C.filter((c) => this.refsOf(c).every((r) => this.E[r] || IMPLICIT[r]));
    for (const e of Object.values(this.E)) if (e.tan) { for (const [k, h] of Object.entries(e.tan)) if (!this.E[h] || !e.pts.includes(k)) delete e.tan[k]; if (!Object.keys(e.tan).length) delete e.tan; }
  }
  hasCon(type, a, b) { return this.C.some((c) => c.type === type && ((c.a === a && c.b === b) || (c.a === b && c.b === a))); }

  // ------------------------------------------------------------------------------------------ solving
  async solve(extra = {}) {
    // a reference picture is a few hundred kilobytes of data: the solver only needs its two points
    let ents = this.E; const heavy = {};
    for (const [id, e] of Object.entries(this.E)) if (e.type === 'image') { if (ents === this.E) ents = { ...this.E }; heavy[id] = e; ents[id] = { type: 'image', a: e.a, b: e.b }; }
    const r = await this._solve({ entities: ents, constraints: this.C, analyse: true, ...extra });
    if (r?.entities) for (const [id, e] of Object.entries(heavy)) if (r.entities[id]) r.entities[id] = e;
    return r;
  }

  /** Run a helper of anvil/sketch/service.py (it travels over the solve channel): resolves to its answer or {error}. */
  service(name, args = {}) { return this._solve({ entities: {}, constraints: [], drag: { call: name, ...args } }); }

  async _solve(payload) {
    const viaHttp = async () => {
      const r = await fetch('/api/sketch/solve', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload) });
      return r.ok ? r.json() : { error: (await r.json().catch(() => ({}))).detail || r.statusText };
    };
    const live = this.app.live;
    if (!live || live.ws?.readyState !== 1) return viaHttp().catch((e) => ({ error: String(e) }));
    return Promise.race([live.solve(payload), new Promise((res) => setTimeout(() => res(null), 5000))]).then((r) => r || viaHttp()).catch((e) => ({ error: String(e) }));
  }

  adopt(r) {
    this.E = r.entities; this.takeCurves(r);
    this.info = { dof: r.dof ?? this.info.dof, free: r.free || this.info.free, conflicts: r.conflicts || [], redundant: r.redundant || [], ok: !!r.ok, errors: r.errors || [] };
  }

  /** The exact polylines of splines and text outlines that came with a solve. */
  takeCurves(r) { this.polylines = r.polylines || {}; this.polyKey = this.splineKey(); this.gotCurves = true; }

  async refreshInfo() { const r = await this.solve(); if (r && !r.error) { this.adopt(r); this.rebuild(); this.updateStatus(); } }

  queue(job) { const p = this.chain.then(job, job); this.chain = p.catch((e) => { console.error(e); }); return p; }

  /** One edit: fn changes this.E / this.C (returning false = nothing to do).  Solved, kept if the sketch still solves,
   *  otherwise rolled back with a message.  Resolves to the solver result or false. */
  apply(fn, opts = {}) { return this.queue(() => this._apply(fn, opts)); }

  async _apply(fn, opts) {
    if (!this.active) return false;
    const before = this.snap(); const wasOk = this.info.ok; const nErr = (this.info.errors || []).length;
    let out;
    try { out = fn(); } catch (e) { console.error(e); this.restore(before); this.rebuild(); toast(e.message || String(e), 'err'); return false; }
    if (out === false) { this.restore(before); return false; }
    this.cleanRefs();
    let r = await this.solve();
    if (!r || r.error) { this.restore(before); this.rebuild(); toast('Could not solve the sketch: ' + (r?.error || 'no answer from the server'), 'err'); return false; }
    if (opts.fix && opts.fix(r)) {                 // the edit adjusts itself to what the solver found (e.g. dimension -> driven)
      this.cleanRefs(); r = await this.solve();
      if (!r || r.error) { this.restore(before); this.rebuild(); toast('Could not solve the sketch: ' + (r?.error || 'no answer from the server'), 'err'); return false; }
    }
    let bad = (!r.ok && wasOk) || (r.errors || []).length > nErr;
    if (bad && opts.retry) {                      // a gentler version of the same edit
      const again = opts.retry(r);
      if (again !== false) { this.cleanRefs(); r = await this.solve(); bad = !r || r.error || (!r.ok && wasOk) || (r.errors || []).length > nErr; }
    }
    if (bad && !opts.force) {
      // say what it clashes with: the constraints that were already there and could not hold together with the edit
      const clash = (r?.conflicts || []).map((id) => this.C.find((c) => c.id === id)).filter(Boolean);
      this.restore(before);
      const old = clash.filter((c) => this.C.some((x) => x.id === c.id));
      const names = old.slice(0, 3).map((c) => { const t = this.conText(c); return `${t.name}${t.value ? ' ' + t.value : ''} on ${t.refs}`; });
      this.blame = new Set(old.map((c) => c.id)); clearTimeout(this.blameTimer);
      this.blameTimer = setTimeout(() => { this.blame = null; if (this.active) { this.buildLabels(); this.redraw(); } }, 4500);
      this.rebuild();
      toast((opts.fail ? opts.fail(r) : this.whyFailed(r)) + (names.length ? `  ·  it clashes with: ${names.join('; ')}${old.length > 3 ? ` and ${old.length - 3} more` : ''} (marked red)` : ''), 'err');
      return false;
    }
    this.adopt(r);
    this.undoStack.push(before); if (this.undoStack.length > 300) this.undoStack.shift();
    this.redoStack = [];
    this.changed();
    return r;
  }

  whyFailed(r) {
    if (r?.errors?.length) return r.errors[0].error;
    const n = r?.conflicts?.length || 0;
    return `That does not fit the other constraints${n ? ` (${n} would conflict)` : ''} - not applied`;
  }

  /** The sketch changed: redraw and send it to the server (regions come back through onState). */
  changed() {
    this.pruneSelection(); this.rebuild(); this.updateStatus(); this.undoButtons(); this.describeSelection();
    if (this.tool === 'select' && ((this.optsFor && !this.selE.has(this.optsFor)) || (this.patEdit && !this.C.some((c) => c.group === this.patEdit)))) { this.patEdit = this.C.some((c) => c.group === this.patEdit) ? this.patEdit : null; this.buildOptions(); }
    this.regionsStale = true;
    if (this.active && this.mine()) this.app.liveUpdate(this.fid, { entities: clone(this.E), constraints: clone(this.C) });
  }

  undo() {
    if (!this.active) return;
    if (this.cancelOp()) return;                  // first undo while drawing just drops the unfinished piece
    this.queue(async () => {
      if (!this.undoStack.length) { toast('Nothing to undo in this sketch'); return; }
      this.redoStack.push(this.snap()); this.restore(this.undoStack.pop());
      await this.refreshInfo(); this.changed();
    });
  }

  redo() {
    if (!this.active) return;
    this.cancelOp();
    this.queue(async () => {
      if (!this.redoStack.length) { toast('Nothing to redo'); return; }
      this.undoStack.push(this.snap()); this.restore(this.redoStack.pop());
      await this.refreshInfo(); this.changed();
    });
  }

  undoButtons() {
    const u = document.getElementById('btn-undo'), r = document.getElementById('btn-redo');
    if (u) u.disabled = !this.undoStack.length; if (r) r.disabled = !this.redoStack.length;
  }

  pruneSelection() {
    for (const id of [...this.selE]) if (!this.E[id] && !IMPLICIT[id]) this.selE.delete(id);
    const ids = new Set(this.C.map((c) => c.id));
    for (const id of [...this.selC]) if (!ids.has(id)) this.selC.delete(id);
    if (this.hover && ((this.hover.kind === 'ent' && !this.ent(this.hover.id)) || (this.hover.kind === 'con' && !ids.has(this.hover.id)))) this.hover = null;
  }

  // ------------------------------------------------------------------------------------------ panel + toolbar
  buildPanel() {
    const host = document.getElementById('dialog-host'); host.innerHTML = '';
    const f = this.app.feature(this.fid);
    const title = el('input', { class: 'title', value: f.name, spellcheck: false, title: 'Sketch name' });
    title.onkeydown = (e) => { e.stopPropagation(); if (e.key === 'Enter' || e.key === 'Escape') title.blur(); };
    title.onchange = () => this.app.liveUpdate(this.fid, {}, { name: title.value.trim() || f.name });
    this.statusEl = el('div', { class: 'sk-status' }); this.hintEl = el('div', { class: 'sk-hint' }); this.optsEl = el('div', { class: 'sk-opts' });
    this.listEl = el('div', { class: 'sk-lists' });
    const dlg = el('div', { class: 'dlg sk-panel' }, [
      el('div', { class: 'dlg-h' }, [el('span', { class: 'ico', html: icon('sketch') }), title,
        el('button', { class: 'ok', title: `Finish sketch (${this.keyLabel('finish')})`, html: icon('check'), onclick: () => this.finish() }),
        el('button', { class: 'cancel', title: 'Cancel sketch (discard the changes)', html: icon('x'), onclick: () => this.cancel() })]),
      el('div', { class: 'dlg-b' }, [this.statusEl, this.hintEl, this.optsEl, this.listEl]),
    ]);
    host.appendChild(dlg);
    this.buildLists();
  }

  /** A constraint in words: "Tangent · Line l3, Arc a1" / "Distance 12 · Point p1, Line l2". */
  conText(c) {
    const def = CONSTRAINTS[c.type === 'pointonline' ? 'coincident' : c.type] || TIES[c.type];
    const name = DIMS.has(c.type) ? { distance: 'Distance', hdistance: 'Horizontal distance', vdistance: 'Vertical distance', length: 'Length', radius: 'Radius', diameter: 'Diameter', angle: 'Angle' }[c.type] : (c.pierce ? 'Pierce' : def?.label || c.type);
    const refs = this.refsOf(c).map((r) => this.describe(r));
    return { name, value: DIMS.has(c.type) ? String(c.value ?? '') + (c.driven ? ' (driven)' : '') : '', refs: [...new Set(refs)].join(', '), glyph: DIMS.has(c.type) ? icon('dimension') : def?.glyph || '' };
  }

  /** The lists in the panel: what conflicts (when the sketch is over-defined), and every constraint on the selection. */
  buildLists() {
    const host = this.listEl; if (!host) return; host.innerHTML = '';
    const byId = new Map(this.C.map((c) => [c.id, c]));
    const row = (c, bad) => {
      const t = this.conText(c);
      const r = el('div', { class: 'sk-crow' + (bad ? ' bad' : '') + (this.selC.has(c.id) ? ' sel' : ''), title: 'Click to select it in the sketch' }, [
        el('span', { class: 'g', html: t.glyph }), el('span', { class: 't', html: `<b>${esc(t.name)}</b>${t.value ? ' ' + esc(t.value) : ''} <i>${esc(t.refs)}</i>` }),
        el('button', { class: 'x', title: 'Delete this constraint', html: icon('x'), onclick: (ev) => { ev.stopPropagation(); this.deleteCons([c.id], true); } })]);
      r.dataset.cid = c.id;
      r.onpointerenter = () => this.setHover({ kind: 'con', id: c.id }); r.onpointerleave = () => { if (this.hover?.kind === 'con' && this.hover.id === c.id) this.setHover(null); };
      r.onclick = (ev) => { this.selectCon(c.id, ev.shiftKey || ev.ctrlKey || ev.metaKey); };
      return r;
    };
    const section = (title, list, bad, extra) => {
      if (!list.length) return;
      const head = el('div', { class: 'sk-lhead' + (bad ? ' bad' : '') }, [el('span', { text: title }), extra]);
      const body = el('div', { class: 'sk-clist' }, list.slice(0, 60).map((c) => row(c, bad)));
      if (list.length > 60) body.appendChild(el('div', { class: 'sk-crow more', text: `… and ${list.length - 60} more` }));
      host.appendChild(head); host.appendChild(body);
    };
    // what over-defines the sketch: the constraints that cannot all hold, and (for a dimension that was refused) nothing else
    const bad = [...new Set([...(this.info.conflicts || []), ...((this.info.errors || []).map((e) => e.constraint))])].map((id) => byId.get(id)).filter(Boolean);
    section(`What conflicts (${bad.length}) – delete or edit one`, bad, true);
    const sel = [...this.selE].filter((id) => this.ent(id));
    if (sel.length) {
      const set = new Set(sel);
      // constraints on a curve also count when they sit on its points (an end tied to something)
      if (sel.length === 1 && this.E[sel[0]] && this.E[sel[0]].type !== 'point') for (const q of this.pointsOf(this.E[sel[0]])) set.add(q);
      const seen = new Set(); const on = [];
      for (const c of this.C) { if (!this.refsOf(c).some((r) => set.has(r))) continue; const k = c.group && !DIMS.has(c.type) ? c.type + c.group + (c.n ?? '') : c.id; if (seen.has(k)) continue; seen.add(k); on.push(c); }
      const all = this.C.filter((c) => this.refsOf(c).some((r) => set.has(r))).map((c) => c.id);
      section(`Constraints on ${sel.length === 1 ? this.describe(sel[0]) : 'the selection'} (${on.length})`, on, false,
        on.length > 1 ? el('button', { class: 'lnk', text: 'Delete all', title: 'Delete every constraint and dimension on the selection', onclick: () => this.deleteCons(all, false) }) : null);
    }
  }

  /** Delete constraints by id (a grouped relation goes as a whole). */
  deleteCons(ids, withGroup) {
    const set = new Set(ids);
    if (withGroup) for (const c of this.C) if (set.has(c.id) && c.group) for (const o of this.C) if (o.group === c.group && (!TIES[c.type] || (o.type === c.type && (o.n ?? '') === (c.n ?? '')))) set.add(o.id);
    for (const id of set) this.selC.delete(id);
    return this.apply(() => { const n = this.C.length; this.C = this.C.filter((c) => !set.has(c.id)); return this.C.length < n ? undefined : false; }, { force: true });
  }

  updateStatus() {
    if (!this.statusEl) return;
    const i = this.info; const nCurves = Object.values(this.E).filter((e) => e.type !== 'point' || true).length;
    let cls = 'under', text;
    if (i.errors?.length) { cls = 'bad'; text = i.errors[0].error; }
    else if (!i.ok) { cls = 'bad'; text = `Over-defined · ${i.conflicts.length} constraint${i.conflicts.length === 1 ? '' : 's'} conflict`; }
    else if (!nCurves) { cls = 'empty'; text = 'Empty sketch'; }
    else if (i.dof === 0) { cls = 'ok'; text = 'Fully defined'; }
    else text = `Under-defined · ${i.dof} degree${i.dof === 1 ? '' : 's'} of freedom`;
    this.statusEl.className = 'sk-status ' + cls;
    this.statusEl.innerHTML = `<span class="dot"></span><span>${esc(text)}</span>`;
    this.buildLists();
  }

  /** A length as shown to the user (readouts, dimension labels, measurements).  Everything inside the editor is in
   *  millimetres; this is the one place that turns one into text.  unit: append the unit name. */
  fmtLen(mm, digits = 3, unit = false) { const u = this.unitName(); return fmt(mm / UNIT_MM[u], digits + UNIT_DIGITS[u]) + (unit ? ' ' + u : ''); }

  /** The document's length unit ('mm', 'cm', 'm', 'in', 'ft') and its size in millimetres. */
  unitName() { const u = this.app.state?.units; return UNIT_MM[u] ? u : 'mm'; }
  unitMM() { return UNIT_MM[this.unitName()]; }

  /** A length in millimetres as a number in the document unit (what a bare number in a dimension value means to the server). */
  toDoc(mm, digits = 3) { return round(mm / this.unitMM(), digits + UNIT_DIGITS[this.unitName()]); }

  /** A round size near mm (two significant digits in the document unit): the defaults tools propose. */
  nice(mm) { const u = this.unitMM(); return +(mm / u).toPrecision(2) * u; }

  /** A length as the value expression of a dimension the editor creates itself (measured sizes, tool defaults). */
  lenExpr(mm, digits = 3) { return String(this.toDoc(mm, digits)); }

  setHint(text) { if (this.hintEl) this.hintEl.textContent = text || ''; }

  buildToolbar(tb) {
    tb.classList.add('sk');
    this.tbButtons = {};
    const tip = (d, id, extra = '') => { const k = this.keyLabel(id); return `${d.label}${k ? ` (${k})` : ''}${extra}\n${d.hint || ''}`; };
    const toolBtn = (name) => {
      const d = TOOLS[name];
      const b = el('button', { class: 'tool', title: tip(d, 'tool:' + name), html: icon(d.icon), onclick: () => this.setTool(name) });
      b.dataset.tool = name; this.tbButtons[name] = b; tb.appendChild(b); return b;
    };
    const groupBtn = (group) => {
      const names = Object.keys(TOOLS).filter((n) => TOOLS[n].group === group);
      const cur = this.variant[group]; const d = TOOLS[cur];
      const b = el('button', { class: 'tool grp', title: tip(d, 'tool:' + cur, '  ▾ for more'), html: `${icon(d.icon)}<span class="caret">▾</span>` });
      b.onclick = (e) => {
        if (e.target.classList.contains('caret')) {
          menu(b, names.map((n) => ({ label: TOOLS[n].label, icon: TOOLS[n].icon, key: this.keyLabel('tool:' + n), fn: () => { this.variant[group] = n; this.app.buildToolbar(); this.setTool(n); } })));
        } else this.setTool(this.variant[group]);
      };
      b.dataset.group = group; this.tbButtons['g:' + group] = b; tb.appendChild(b);
    };
    const sep = () => tb.appendChild(el('div', { class: 'tb-sep' }));
    const conBtn = (type) => {
      const d = CONSTRAINTS[type];
      const b = el('button', { class: 'tool', title: tip(d, 'con:' + type) + '\nWorks on the selection, or click and then pick.', html: icon(type), onclick: () => this.constrain(type) });
      b.dataset.con = type; this.tbButtons['c:' + type] = b; tb.appendChild(b);
    };
    groupBtn('line'); groupBtn('rect'); groupBtn('circle'); groupBtn('arc'); groupBtn('polygon'); groupBtn('slot'); groupBtn('spline'); toolBtn('point'); toolBtn('text'); groupBtn('insert');
    sep();
    const cb = el('button', { class: 'tool', title: `Construction (${this.keyLabel('construction')})\nToggles the selected curves, or switches construction mode for new geometry.`, html: icon('construction'), onclick: () => this.toggleConstruction() });
    this.tbButtons.construction = cb; tb.appendChild(cb);
    sep();
    groupBtn('fillet'); groupBtn('trim'); toolBtn('offset'); toolBtn('mirror'); groupBtn('pattern'); toolBtn('transform'); toolBtn('use');
    sep();
    const db = toolBtn('dimension'); db.innerHTML = icon('dimension') + '<span class="lbl">Dimension</span>';
    sep();
    for (const t of ['coincident', 'horizontal', 'vertical', 'parallel', 'perpendicular', 'tangent', 'equal']) conBtn(t);
    const more = el('button', { class: 'tool grp', title: 'More constraints', html: `${icon('midpoint')}<span class="caret">▾</span>` });
    more.onclick = () => menu(more, MORE_CONS.map((t) => ({ label: CONSTRAINTS[t].label, icon: t, key: this.keyLabel('con:' + t), fn: () => this.constrain(t) }))
      .concat(['-', { label: this.showGlyphs ? 'Hide constraint glyphs' : 'Show constraint glyphs', icon: 'eye', key: this.keyLabel('glyphs'), fn: () => this.toggleGlyphs() }]));
    this.tbButtons.more = more; tb.appendChild(more);
    this.markToolbar(); this.app.fitToolbar?.();
  }

  markToolbar() {
    for (const [k, b] of Object.entries(this.tbButtons || {})) {
      let on = false;
      if (k === 'construction') on = this.constructionMode;
      else if (k.startsWith('g:')) on = TOOLS[this.tool]?.group === k.slice(2);
      else if (k.startsWith('c:')) on = this.tool === 'constrain' && this.ts.type === k.slice(2);
      else if (k === 'more') on = this.tool === 'constrain' && MORE_CONS.includes(this.ts.type);
      else on = this.tool === k;
      b.classList.toggle('on', on);
    }
  }

  /** Switch tool (also ends whatever the current tool was in the middle of). */
  setTool(name, state = {}) {
    if (!this.active) return;
    this.closeTyped(); this.cancelOp(true);
    if (name === 'dxf' || name === 'image') { if (this.variant.insert !== name) { this.variant.insert = name; this.app.buildToolbar(); } this.pickInsert(name); name = 'select'; state = {}; }
    const panel = name === 'lpattern' || name === 'cpattern' || name === 'transform';
    if (panel && ![...this.selE].some((id) => this.E[id])) { toast(`Select what to ${name === 'transform' ? 'move' : 'repeat'} first (click or box-select), then choose ${TOOLS[name].label}`); name = 'select'; state = {}; }
    const pre = name === 'fillet' || name === 'chamfer' ? [...this.selE].filter((id) => this.cornerable(this.E[id])) : [];
    const g = TOOLS[name]?.group;
    if (g && this.variant[g] !== name) { this.variant[g] = name; this.tool = name; this.app.buildToolbar(); }
    this.tool = name; this.ts = state; this.preview = null; this.snapNow = null; this.woken = []; this.wokenLines = []; this.extPts = [];
    const vp = this.app.viewport;
    vp.canvas.style.cursor = name === 'select' ? 'default' : name === 'use' ? 'copy' : 'crosshair';
    if (vp._setHover) vp._setHover(null);
    this.overlay?.classList.toggle('sk-drawing', name !== 'select');
    this.setHint(name === 'constrain' ? `${CONSTRAINTS[state.type].label}: ${CONSTRAINTS[state.type].hint}` : TOOLS[name]?.hint);
    if (name === 'mirror' || panel) this.ts.items = [...this.selE].filter((id) => this.E[id]);
    if (name === 'offset') this.ts.items = [...this.selE].filter((id) => ['line', 'circle', 'arc', 'ellipse'].includes(this.E[id]?.type));
    if (panel) this.startPanelTool();
    this.buildOptions(); this.markToolbar();
    if (!['select', 'mirror', 'offset', 'constrain', 'dimension', 'lpattern', 'cpattern', 'transform'].includes(name)) this.clearSelection();
    if (pre.length === 2) { const k = this.cornerOf(pre[0], pre[1]); if (k) { if (name === 'fillet') this.doFillet(k); else this.doChamfer(k); } }     // two selected curves: their corner
    if (panel) this.panelPreview();
    this.redraw();
  }

  buildOptions() {
    const o = this.optsEl; if (!o) return; o.innerHTML = '';
    if (this.tool === 'polygon' || this.tool === 'cpolygon') {
      const inp = el('input', { type: 'text', class: 'expr', value: String(this.sides), style: 'width:56px' });
      inp.onkeydown = (e) => { e.stopPropagation(); if (e.key === 'Enter' || e.key === 'Escape') inp.blur(); };
      inp.onchange = () => { const n = Math.round(+inp.value); this.sides = Number.isFinite(n) ? Math.max(3, Math.min(60, n)) : 6; inp.value = this.sides; };
      o.appendChild(el('div', { class: 'fld row' }, [el('label', { text: 'Sides' }), inp]));
    }
    this.optsFor = null;
    if (this.tool === 'select' && this.patEdit) this.buildPatternOptions(o);
    if (this.tool === 'select') this.buildSelectOptions(o);
    if (this.tool === 'use') this.buildUseOptions(o);
    if (this.tool === 'conic') o.appendChild(el('div', { class: 'sk-note quiet', text: `Rho ${fmt(this.rho ?? 0.5, 3)} for new conics: type a number between 0 and 1 while placing the control point` }));
    const btns = (label) => el('div', { class: 'btns' }, [el('button', { text: 'Cancel', onclick: () => this.setTool('select') }), el('button', { class: 'primary', text: label, onclick: () => this.applyPanelTool() })]);
    if (this.tool === 'lpattern' && this.ts.items) {
      o.appendChild(this.optField('Instances', 'count', { int: true, min: 2, max: 200, msg: '2 to 200' }));
      o.appendChild(this.optField('Spacing', 'dist', { length: true, min: 1e-6, msg: 'type a distance, e.g. 12 or 1/2 in' }));
      o.appendChild(this.optField('Direction °', 'angle', {}));
      o.appendChild(btns('Pattern'));
    }
    if (this.tool === 'cpattern' && this.ts.items) {
      o.appendChild(this.optField('Instances', 'count', { int: true, min: 2, max: 200, msg: '2 to 200' }));
      o.appendChild(this.optField('Total angle °', 'total', { min: -360, max: 360, msg: 'up to 360' }));
      o.appendChild(btns('Pattern'));
    }
    if (this.tool === 'transform' && this.ts.items) {
      o.appendChild(this.optField('Move X', 'dx', { length: true, msg: 'type a distance' }));
      o.appendChild(this.optField('Move Y', 'dy', { length: true, msg: 'type a distance' }));
      o.appendChild(this.optField('Rotate °', 'rot', {}));
      o.appendChild(this.optField('Scale', 'scale', { min: 1e-6, msg: 'more than 0' }));
      const cb = el('input', { type: 'checkbox' }); cb.checked = !!this.ts.copy; cb.onchange = () => { this.ts.copy = cb.checked; };
      o.appendChild(el('div', { class: 'fld row chk' }, [cb, el('label', { text: 'Keep the original (transform a copy)' })]));
      o.appendChild(btns('Apply'));
    }
    if (this.constructionMode) o.appendChild(el('div', { class: 'sk-note', text: `Construction mode: new curves are construction geometry (${this.keyLabel('construction')})` }));
  }

  toggleGlyphs() { this.showGlyphs = !this.showGlyphs; this.rebuild(); }

  // ------------------------------------------------------------------------------------------ scene (three.js)
  buildScene() {
    const vp = this.app.viewport;
    this.root = new THREE.Group();                 // world coordinates (regions)
    this.group = new THREE.Group(); this.group.matrixAutoUpdate = false;      // sketch-plane coordinates
    this.root.add(this.group); vp.groups.extra.add(this.root);
    this.objs = {}; this.col = null; this.themeName = null; this.polyCache = {};
    this.placeGroup(); this.updateMap();
  }

  placeGroup() { this.group.matrix.copy(this.app.viewport.planeMatrix(this.plane)); this.group.matrixWorldNeedsUpdate = true; }

  dropScene() {
    if (!this.root) return;
    this.root.traverse((o) => { o.geometry?.dispose?.(); o.material?.dispose?.(); });
    this.app.viewport.groups.extra.remove(this.root);
    this.root = this.group = null; this.objs = {}; this.imgObjs = null;
  }

  colors() {
    const dark = document.documentElement.dataset.theme === 'dark';
    const hex = { under: dark ? '#6ea8ff' : '#1a5fd8', def: css('--text') || (dark ? '#e9ecf1' : '#14171c'), ref: dark ? '#c3a0f5' : '#7d45c4', bad: css('--err') || '#dc3d3d',
      sel: css('--sel') || '#f59f00', prev: dark ? '#9cc0ff' : '#2f6fed', region: dark ? '#5b8ff9' : '#2f6fed', dim: css('--muted') || (dark ? '#b3bcc9' : '#4b5462'),
      guide: dark ? '#57d38c' : '#1f9d57', cut: css('--err') || '#dc3d3d', axisX: '#e5484d', axisY: '#46a758' };
    const lin = {}; for (const [k, v] of Object.entries(hex)) { const c = new THREE.Color(v); lin[k] = [c.r, c.g, c.b]; }
    return { hex, lin, dark };
  }

  /** Replace one line object of the scene. pos: flat [x,y,0, x,y,0 ...] segment list in plane coordinates. */
  setLines(key, pos, col, o = {}) {
    const vp = this.app.viewport; const old = this.objs[key];
    const sig = JSON.stringify([o, !!col]);
    if (old && pos.length && this.group && old.userData.sig === sig) {
      old.geometry.dispose(); old.geometry = new LineSegmentsGeometry().setPositions(pos); if (col) old.geometry.setColors(col);
      if (o.dashed) old.computeLineDistances();
      return;
    }
    if (old) { old.parent?.remove(old); old.geometry.dispose(); old.material.dispose(); delete this.objs[key]; }
    if (!pos.length || !this.group) return;
    const g = new LineSegmentsGeometry().setPositions(pos); if (col) g.setColors(col);
    const m = new LineMaterial({ color: o.color ?? 0xffffff, vertexColors: !!col, linewidth: o.width || 2, dashed: !!o.dashed, dashSize: o.dash || 7, gapSize: o.gap || 4.5,
      dashScale: this.pxmm || vp.zoom, depthTest: false, depthWrite: false, transparent: true, opacity: o.opacity ?? 1 });
    m.resolution.set(vp.w, vp.h);
    const l = new LineSegments2(g, m); if (o.dashed) l.computeLineDistances();
    l.renderOrder = o.order || 20; l.frustumCulled = false; l.userData.sig = sig;
    this.group.add(l); this.objs[key] = l;
  }

  setPoints(key, pos, col, size, order = 26) {
    const old = this.objs[key];
    if (old) { old.parent?.remove(old); old.geometry.dispose(); old.material.dispose(); delete this.objs[key]; }
    if (!pos.length || !this.group) return;
    const g = new THREE.BufferGeometry();
    g.setAttribute('position', new THREE.Float32BufferAttribute(pos, 3));
    g.setAttribute('pcolor', new THREE.Float32BufferAttribute(col, 3));
    g.setAttribute('psize', new THREE.Float32BufferAttribute(size, 1));
    const m = POINT_MAT(); m.uniforms.ring.value.set(this.col.dark ? '#14161a' : '#ffffff');
    const p = new THREE.Points(g, m); p.renderOrder = order; p.frustumCulled = false;
    this.group.add(p); this.objs[key] = p;
  }

  /** Polyline of a curve in plane coordinates. */
  poly(id, e = this.ent(id)) {
    if (!e) return [];
    if (e.type === 'line') return [this.pt(e.a), this.pt(e.b)];
    if (e.type === 'circle') { const c = this.pt(e.c); const out = []; const n = 96; for (let i = 0; i <= n; i++) { const a = i / n * TAU; out.push([c[0] + e.r * Math.cos(a), c[1] + e.r * Math.sin(a)]); } return out; }
    if (e.type === 'arc') { const A = this.arcOf(e); const n = Math.max(4, Math.ceil(A.sweep / (Math.PI / 60))); const out = []; for (let i = 0; i <= n; i++) { const a = A.a0 + A.sweep * i / n; out.push([A.c[0] + A.r * Math.cos(a), A.c[1] + A.r * Math.sin(a)]); } return out; }
    if (e.type === 'spline') { if (this.polylines[id] && (this.polyFresh || e.tan)) return this.polylines[id]; return splinePoly(e.pts.map((p) => this.pt(p)), e.closed); }
    if (e.type === 'ellipse' || e.type === 'earc') {
      const G = this.earcOf(e); const out = []; const n = Math.max(8, Math.ceil(G.sweep / (TAU / 120)));
      for (let i = 0; i <= n; i++) out.push(G.at(G.t0 + G.sweep * i / n));
      return out;
    }
    if (e.type === 'conic' || e.type === 'bezier') { const K = this.ctlOf(e); const out = []; const n = K.U ? 20 * (K.P.length - K.p) : Math.max(24, 12 * K.P.length); for (let i = 0; i <= n; i++) out.push(K.at(i / n)); return out; }
    if (e.type === 'text') {            // the outlines of the letters, one after the other with a gap (null) between them
      const out = []; const pre = id + '~';
      for (const k in this.polylines) if (k.startsWith(pre)) { if (out.length) out.push(null); out.push(...this.polylines[k]); }
      if (!out.length) out.push(this.pt(e.a), this.pt(e.b));          // nothing to show (yet): the baseline
      return out;
    }
    if (e.type === 'image') { const R = this.imageRect(e); return [...R, R[0]]; }
    return [];
  }

  /** An ellipse or elliptical arc: ellipseOf() plus {t0, sweep (counter-clockwise), full, par(q) = angle parameter of a
   *  point, at(t) = point at a parameter}. */
  earcOf(e) {
    const G = this.ellipseOf(e);
    const par = (q) => { const d = sub(q, G.c); return Math.atan2(dot(d, G.w) / (G.B || 1e-12), dot(d, G.u) / (G.A || 1e-12)); };
    const at = (t) => add(G.c, add(mul(G.u, G.A * Math.cos(t)), mul(G.w, G.B * Math.sin(t))));
    if (e.type !== 'earc') return { ...G, t0: 0, sweep: TAU, full: true, par, at };
    const t0 = par(this.pt(e.s)); let sweep = wrap(par(this.pt(e.e)) - t0); if (sweep < 1e-9) sweep = TAU;
    return { ...G, t0, sweep, full: false, par, at };
  }

  /** Control points of a conic or Bezier: {P, W (weights or null), U (flat knots or null), p (degree), at(t in 0..1)}. */
  ctlOf(e) {
    if (e.type === 'conic') { const P = [this.pt(e.a), this.pt(e.p), this.pt(e.b)], W = [1, conicW(e.rho), 1]; return { P, W, U: null, p: 2, at: (t) => bezierAt(P, t, W) }; }
    const P = e.pts.map((q) => this.pt(q)); const W = e.w?.length === P.length ? e.w : null;
    const p = e.knots ? (e.deg || P.length - 1) : P.length - 1; const U = e.knots?.length === P.length + p + 1 ? e.knots : null;
    return { P, W, U, p, at: U ? (t) => bsplineAt(P, p, U, t, W) : (t) => bezierAt(P, t, W) };
  }

  /** Corners of a reference picture: lower edge from a to b, height from its aspect ratio. */
  imageRect(e) { const a = this.pt(e.a), b = this.pt(e.b); const n = mul(perp(sub(b, a)), e.aspect || 1); return [a, b, add(b, n), add(a, n)]; }

  /** {c, u, w (unit directions of the two axes), A, B (semi-axes along u / w)} of an ellipse entity. */
  ellipseOf(e) { const c = this.pt(e.c), a = this.pt(e.a), b = this.pt(e.b); const u = dist(a, c) > 1e-12 ? unit(sub(a, c)) : [1, 0]; return { c, u, w: perp(u), A: dist(a, c), B: dist(b, c) }; }

  /** {c, r, a0, sweep} of an arc entity (counter-clockwise from a to b). */
  arcOf(e) { const c = this.pt(e.c), a = this.pt(e.a), b = this.pt(e.b); const a0 = ang(c, a); let sweep = wrap(ang(c, b) - a0); if (sweep < 1e-9) sweep = TAU; return { c, r: dist(c, a), a0, sweep }; }

  stateOf(id) {
    const e = this.ent(id); if (!e) return 'def';
    if (this.badE.has(id)) return 'bad';
    if (e.lost) return 'bad';
    if (this.isFixedEnt(id)) return 'ref';
    return this.info.free[id] === false ? 'def' : 'under';
  }

  /** Redraw everything from this.E / this.C. */
  rebuild() {
    if (!this.group) return;
    const theme = document.documentElement.dataset.theme || 'light';
    if (!this.col || theme !== this.themeName) { this.col = this.colors(); this.themeName = theme; }
    const L = this.col.lin;
    this.badE = new Set();
    if (this.info.conflicts.length) { const bad = new Set(this.info.conflicts); for (const c of this.C) if (bad.has(c.id)) this.refsOf(c).forEach((r) => this.badE.add(r)); }
    this.polyFresh = this.polyKey === this.splineKey();
    const solid = [], scol = [], dash = [], dcol = [], ctl = [];
    this.polyCache = {};
    for (const [id, e] of Object.entries(this.E)) {
      if (e.type === 'point') continue;
      const pl = this.poly(id, e); this.polyCache[id] = pl;
      const c = L[this.stateOf(id)]; const thin = e.construction || e.type === 'image'; const P = thin ? dash : solid, Cc = thin ? dcol : scol;
      for (let i = 0; i + 1 < pl.length; i++) { if (!pl[i] || !pl[i + 1]) continue; P.push(pl[i][0], pl[i][1], 0, pl[i + 1][0], pl[i + 1][1], 0); Cc.push(c[0], c[1], c[2], c[0], c[1], c[2]); }
      // the control polygon of a conic / Bezier (what its points pull on)
      if (e.type === 'conic' || e.type === 'bezier') { const K = this.ctlOf(e).P; for (let i = 0; i + 1 < K.length; i++) ctl.push(K[i][0], K[i][1], 0, K[i + 1][0], K[i + 1][1], 0); }
    }
    this.setLines('lines', solid, scol, { width: 1.6, order: 20 });
    this.setLines('cons', dash, dcol, { width: 1.1, dashed: true, dash: 6, gap: 4, order: 19, opacity: 0.9 });
    this.setLines('ctl', ctl, null, { color: this.col.hex.dim, width: 0.9, dashed: true, dash: 3, gap: 3, order: 18, opacity: 0.55 });
    this.buildImages(); this.buildPoints(); this.buildHighlight(); this.buildRegions(); this.buildPreview(); this.buildLabels();
    this.redraw();
  }

  buildPoints() {
    if (!this.group || !this.col) return;
    const L = this.col.lin; const pos = [], col = [], size = [];
    const hov = this.hover?.kind === 'ent' ? this.hover.id : null; const snapHl = this._snap?.hl || [];
    const push = (id, p, state, s) => { const hot = this.selE.has(id) || hov === id || snapHl.includes(id); const c = hot ? L.sel : L[state]; pos.push(p[0], p[1], 0); col.push(c[0], c[1], c[2]); size.push(hot ? s + 3 : s); };
    push('O', [0, 0], 'def', 7);
    for (const [id, e] of Object.entries(this.E)) {
      if (e.type !== 'point' || e.hidden) continue;
      push(id, [e.x, e.y], this.badE?.has(id) ? 'bad' : this.stateOf(id), 5.5);
    }
    this.setPoints('pts', pos, col, size);
  }

  /** Amber overlay for hovered / selected curves and for what a hovered / selected constraint refers to. */
  buildHighlight() {
    if (!this.group || !this.col) return;
    const sel = new Set([...this.selE]); const hov = new Set();
    const byId = new Map(this.C.map((c) => [c.id, c]));
    for (const cid of this.selC) { const c = byId.get(cid); if (c) this.refsOf(c).forEach((r) => sel.add(r)); }
    if (this.hover?.kind === 'ent') hov.add(this.hover.id);
    if (this.hover?.kind === 'con') { const c = byId.get(this.hover.id); if (c) this.refsOf(c).forEach((r) => hov.add(r)); }
    for (const id of this._snap?.hl || []) hov.add(id);
    for (const id of this.ts?.picks || []) sel.add(id);
    for (const id of this.ts?.items || []) sel.add(id);
    const seg = (ids) => { const out = []; for (const id of ids) { const pl = this.polyCache[id] || (IMPLICIT[id]?.type === 'line' ? this.axisStub(id) : null); if (!pl) continue; for (const [a, b] of segsOf(pl)) out.push(a[0], a[1], 0, b[0], b[1], 0); } return out; };
    this.setLines('sel', seg(sel), null, { color: this.col.hex.sel, width: 2.8, order: 22 });
    this.setLines('hov', seg([...hov].filter((id) => !sel.has(id))), null, { color: this.col.hex.sel, width: 2.6, order: 22, opacity: 0.8 });
    this.hotPts = new Set([...sel, ...hov]);
  }

  axisStub(id) { const l = 64 / (this.pxmm || 1); return id === 'X' ? [[0, 0], [l, 0]] : [[0, 0], [0, l]]; }

  buildRegions() {
    if (!this.root) return;
    const old = this.objs.regions;
    if (old) { this.root.remove(old); old.geometry.dispose(); old.material.dispose(); delete this.objs.regions; }
    if (!this.regions?.length || this.dragging || !this.col) { this.redraw(); return; }
    const pos = [], idx = [];
    for (const r of this.regions) {
      const p = Array.isArray(r.positions?.[0]) ? r.positions.flat() : r.positions; const ix = Array.isArray(r.indices?.[0]) ? r.indices.flat() : r.indices;
      const base = pos.length / 3; for (const v of p) pos.push(v); for (const i of ix) idx.push(base + i);
    }
    const g = new THREE.BufferGeometry(); g.setAttribute('position', new THREE.Float32BufferAttribute(pos, 3)); g.setIndex(idx);
    const m = new THREE.Mesh(g, new THREE.MeshBasicMaterial({ color: this.col.hex.region, transparent: true, opacity: this.col.dark ? 0.16 : 0.1, depthTest: false, depthWrite: false, side: THREE.DoubleSide }));
    m.renderOrder = 14; m.frustumCulled = false;
    this.root.add(m); this.objs.regions = m; this.redraw();
  }

  /** this.preview = {segs: [[p, q] ...], dashed: [[p, q] ...], pts: [p ...], cut: [[p, q] ...]} in plane coordinates. */
  buildPreview() {
    if (!this.group || !this.col) return;
    const pv = this.preview || {};
    const flat = (segs) => { const out = []; for (const [p, q] of segs || []) out.push(p[0], p[1], 0, q[0], q[1], 0); return out; };
    this.setLines('pv', flat(pv.segs), null, { color: this.col.hex.prev, width: 1.6, order: 24 });
    this.setLines('pvd', flat(pv.dashed), null, { color: this.col.hex.prev, width: 1, dashed: true, dash: 6, gap: 4, order: 24 });
    this.setLines('pvc', flat(pv.cut), null, { color: this.col.hex.cut, width: 2.8, order: 25 });
    const pos = [], col = [], size = []; const c = this.col.lin.prev;
    for (const p of pv.pts || []) { pos.push(p[0], p[1], 0); col.push(c[0], c[1], c[2]); size.push(5.5); }
    this.setPoints('pvp', pos, col, size, 27);
  }

  setPreview(pv) { this.preview = pv; this.buildPreview(); this.redraw(); }
  redraw() { this.app.viewport.requestRender(); }

  // ------------------------------------------------------------------------------------------ plane <-> screen
  updateMap() {
    const vp = this.app.viewport;
    const o = vp.planeToScreen(this.plane, 0, 0), x = vp.planeToScreen(this.plane, 1, 0), y = vp.planeToScreen(this.plane, 0, 1);
    this.M = { ox: o[0], oy: o[1], ax: x[0] - o[0], ay: x[1] - o[1], bx: y[0] - o[0], by: y[1] - o[1] };
    const det = this.M.ax * this.M.by - this.M.ay * this.M.bx;
    this.pxmm = Math.sqrt(Math.abs(det)) || vp.zoom || 1;
  }
  toScreen(p) { const m = this.M; return [m.ox + p[0] * m.ax + p[1] * m.bx, m.oy + p[0] * m.ay + p[1] * m.by]; }
  toPlane(x, y) { return this.app.viewport.screenToPlane(x, y, this.plane) || [0, 0]; }
  px(n) { return n / (this.pxmm || 1); }           // n pixels in millimetres

  /** Camera square-on to the sketch plane, zoomed to the sketch (or to the model / a default area when it is empty). */
  lookNormal(fit = true, animate = true, keepView = false) {
    const vp = this.app.viewport; const n = new THREE.Vector3(...this.plane.normal).normalize();
    const pitch = keepView ? vp.pitch : Math.asin(Math.max(-1, Math.min(1, n.z))); const yaw = keepView ? vp.yaw : Math.abs(n.z) > 0.9999 ? -Math.PI / 2 : Math.atan2(n.y, n.x);
    const to = keepView ? {} : { yaw, pitch };
    if (fit) {
      const pts = [];
      for (const [id, e] of Object.entries(this.E)) {
        if (e.type === 'point' && !e.hidden) pts.push([e.x, e.y]);
        if (e.type === 'circle') { const c = this.pt(e.c); pts.push([c[0] - e.r, c[1] - e.r], [c[0] + e.r, c[1] + e.r]); }
        if (e.type !== 'point' && e.type !== 'line' && e.type !== 'circle') pts.push(...this.poly(id, e).filter(Boolean));
      }
      if (pts.length) for (const c of this.C) if (DIMS.has(c.type) && Array.isArray(c.pos)) pts.push(c.pos);
      let world;
      if (pts.length) {
        let lo = [Infinity, Infinity], hi = [-Infinity, -Infinity];
        for (const p of pts) { lo = [Math.min(lo[0], p[0]), Math.min(lo[1], p[1])]; hi = [Math.max(hi[0], p[0]), Math.max(hi[1], p[1])]; }
        const pad = Math.max(hi[0] - lo[0], hi[1] - lo[1], 10) * 0.5; const cx = (lo[0] + hi[0]) / 2, cy = (lo[1] + hi[1]) / 2;
        const hx = Math.max((hi[0] - lo[0]) / 2, 5) + pad * 0.5, hy = Math.max((hi[1] - lo[1]) / 2, 5) + pad * 0.5;
        world = [[cx - hx, cy - hy], [cx + hx, cy - hy], [cx + hx, cy + hy], [cx - hx, cy + hy]].map((p) => vp.planeToWorld(this.plane, p[0], p[1]));
      } else {
        const box = vp.bounds();
        if (!box.isEmpty()) { world = []; for (let i = 0; i < 8; i++) world.push(new THREE.Vector3(i & 1 ? box.max.x : box.min.x, i & 2 ? box.max.y : box.min.y, i & 4 ? box.max.z : box.min.z)); world.push(vp.planeToWorld(this.plane, 0, 0)); }
        else world = [[-60, -40], [60, -40], [60, 40], [-60, 40]].map((p) => vp.planeToWorld(this.plane, p[0], p[1]));
      }
      const { right, up } = vp.basis(yaw, pitch);
      const c = new THREE.Vector3(); for (const w of world) c.add(w); c.multiplyScalar(1 / world.length);
      let lo = [Infinity, Infinity], hi = [-Infinity, -Infinity];
      for (const w of world) { const d = w.clone().sub(c); const a = d.dot(right), b = d.dot(up); lo = [Math.min(lo[0], a), Math.min(lo[1], b)]; hi = [Math.max(hi[0], a), Math.max(hi[1], b)]; }
      c.addScaledVector(right, (lo[0] + hi[0]) / 2).addScaledVector(up, (lo[1] + hi[1]) / 2);
      const ex = Math.max((hi[0] - lo[0]) / 2, 1), ey = Math.max((hi[1] - lo[1]) / 2, 1);
      to.zoom = Math.min(400, Math.min((vp.w - 120) / (2 * ex * 1.1), vp.h / (2 * ey * 1.1)));
      to.target = c;
    }
    vp._animateTo(to, animate ? 240 : 0);
  }

  // ------------------------------------------------------------------------------------------ overlay (2D canvas + HTML)
  buildOverlay() {
    const ov = document.getElementById('overlay'); this.overlay = ov;
    this.canvas = el('canvas', { class: 'sk-canvas' });
    this.labelHost = el('div', { class: 'sk-labels' });
    this.readout = el('div', { class: 'sk-readout', hidden: true });
    this.snapTags = el('div', { class: 'sk-snaptags', hidden: true });
    ov.appendChild(this.canvas); ov.appendChild(this.labelHost); ov.appendChild(this.readout); ov.appendChild(this.snapTags);
    this.labels = new Map(); this.glyphEls = new Map(); this.glyphs = [];
  }

  dropOverlay() {
    this.canvas?.remove(); this.labelHost?.remove(); this.readout?.remove(); this.snapTags?.remove(); this.snapTags = null;
    this.overlay?.classList.remove('sk-drawing');
    this.canvas = this.labelHost = this.readout = null; this.labels = new Map(); this.glyphEls = new Map();
  }

  /** After every viewport frame: refresh the plane -> screen map, then the canvas and the HTML overlays. */
  frame() {
    if (!this.canvas) return;
    const vp = this.app.viewport;
    this.updateMap();
    const theme = document.documentElement.dataset.theme || 'light';
    if (theme !== this.themeName) { this.rebuild(); return; }
    for (const k of ['cons', 'pvd', 'ctl']) { const o = this.objs[k]; if (o && Math.abs(o.material.dashScale - this.pxmm) > 1e-9) { o.material.dashScale = this.pxmm; } }
    const dpr = window.devicePixelRatio || 1; const cv = this.canvas;
    if (cv.width !== Math.round(vp.w * dpr) || cv.height !== Math.round(vp.h * dpr)) { cv.width = Math.round(vp.w * dpr); cv.height = Math.round(vp.h * dpr); cv.style.width = vp.w + 'px'; cv.style.height = vp.h + 'px'; }
    const g = cv.getContext('2d'); g.setTransform(dpr, 0, 0, dpr, 0, 0); g.clearRect(0, 0, vp.w, vp.h);
    this.drawCanvas(g);
    this.placeLabels();
    if (this._lastPx !== this.pxmm) { this._lastPx = this.pxmm; if (this.hotPts?.has('X') || this.hotPts?.has('Y')) this.buildHighlight(); }
  }

  drawCanvas(g) {
    const H = this.col?.hex; if (!H) return;
    const S = (p) => this.toScreen(p);
    const line = (a, b) => { g.beginPath(); g.moveTo(a[0], a[1]); g.lineTo(b[0], b[1]); g.stroke(); };
    // sketch axes at the origin (short stubs: the X and Y lines constraints can refer to)
    const o = S([0, 0]); g.lineWidth = 1.2; g.setLineDash([]);
    g.globalAlpha = 0.55; g.strokeStyle = H.axisX; line(o, S([this.px(64), 0])); g.strokeStyle = H.axisY; line(o, S([0, this.px(64)])); g.globalAlpha = 1;
    // dimensions
    const hovC = this.hover?.kind === 'con' ? this.hover.id : null; const bad = new Set([...this.info.conflicts, ...(this.blame || [])]);
    for (const d of this.dimList || []) {
      const hot = this.selC.has(d.c.id) || hovC === d.c.id;
      d.shown = this.dimShown(d, hot || bad.has(d.c.id) || (this.selE.size > 0 && this.refsOf(d.c).some((r) => this.selE.has(r)))); if (!d.shown) continue;
      g.strokeStyle = g.fillStyle = bad.has(d.c.id) ? H.bad : hot ? H.sel : H.dim; g.lineWidth = hot ? 1.3 : 0.9; g.setLineDash(d.c.driven ? [4, 3] : []);
      this.drawDim(g, d.g);
    }
    for (const d of this.patDims || []) { if (!d.g) continue; const hot = this.patEdit === d.group; g.strokeStyle = g.fillStyle = hot ? H.sel : H.dim; g.lineWidth = hot ? 1.3 : 0.9; g.setLineDash([]); this.drawDim(g, d.g); }
    if (this.ts?.dimPreview) { g.strokeStyle = g.fillStyle = H.prev; g.lineWidth = 1.2; g.setLineDash([]); this.drawDim(g, this.ts.dimPreview); }
    g.setLineDash([]);
    // inference: outside targets that were woken, guides, the marker of what a click would snap to
    const halo = this.col.dark ? 'rgba(20,22,26,.9)' : 'rgba(255,255,255,.95)';
    const mark = (q, kind, alpha = 1) => {
      const [x, y] = q;
      const path = () => {
        g.beginPath();
        if (kind === 'point') g.rect(x - 5.5, y - 5.5, 11, 11);
        else if (kind === 'mid') { g.moveTo(x, y - 7.5); g.lineTo(x + 7, y + 4.5); g.lineTo(x - 7, y + 4.5); g.closePath(); }
        else if (kind === 'centre') { g.arc(x, y, 5.5, 0, TAU); g.moveTo(x - 9, y); g.lineTo(x + 9, y); g.moveTo(x, y - 9); g.lineTo(x, y + 9); }
        else if (kind === 'quad') { g.moveTo(x, y - 7); g.lineTo(x + 7, y); g.lineTo(x, y + 7); g.lineTo(x - 7, y); g.closePath(); }
        else if (kind === 'tan') { g.arc(x, y, 5, 0, TAU); }
        else if (kind === 'int') { g.moveTo(x - 6.5, y - 6.5); g.lineTo(x + 6.5, y + 6.5); g.moveTo(x - 6.5, y + 6.5); g.lineTo(x + 6.5, y - 6.5); }
        else if (kind === 'curve') { g.moveTo(x - 5, y - 5); g.lineTo(x + 5, y + 5); g.moveTo(x - 5, y + 5); g.lineTo(x + 5, y - 5); }
      };
      g.save(); g.globalAlpha = alpha; g.lineJoin = 'round'; g.lineCap = 'round'; g.setLineDash([]);
      g.strokeStyle = halo; g.lineWidth = 4.2; path(); g.stroke();
      g.strokeStyle = H.sel; g.lineWidth = 1.7; path(); g.stroke();
      g.restore();
    };
    const sn = this.snapNow;
    if (this.tool !== 'select' || this.dragging) for (const w of this.extPts || []) if (!(sn?.ext && sn.ext === w.ext)) mark(S(w.uv), w.at === 'mid' ? 'mid' : 'centre', 0.55);
    if (sn) {
      g.strokeStyle = H.sel; g.lineWidth = 1; g.setLineDash([6, 4]);
      for (const [a, b] of sn.guides || []) { const A = S(a), B = S(b); const d = unit(sub(B, A)); line(sub(A, mul(d, 18)), add(B, mul(d, 18))); }
      g.setLineDash([]);
      if (sn.kind && sn.kind !== 'align') mark(S([sn.u, sn.v]), sn.kind);
      else if (sn.kind === 'align') { const q = S([sn.u, sn.v]); g.fillStyle = H.sel; g.beginPath(); g.arc(q[0], q[1], 2.6, 0, TAU); g.fill(); }
    }
    // box selection
    const b = this.ts?.box;
    if (b) {
      const crossing = b.x1 < b.x0;
      g.setLineDash(crossing ? [5, 4] : []); g.strokeStyle = crossing ? H.guide : H.prev; g.fillStyle = crossing ? H.guide : H.prev; g.lineWidth = 1;
      g.globalAlpha = 0.1; g.fillRect(b.x0, b.y0, b.x1 - b.x0, b.y1 - b.y0); g.globalAlpha = 1; g.strokeRect(b.x0 + 0.5, b.y0 + 0.5, b.x1 - b.x0, b.y1 - b.y0); g.setLineDash([]);
    }
  }

  /** Is a dimension drawn at this zoom?  One whose measured span is only a few pixels on screen (smaller than its own
   *  label) is left out until you zoom in, unless it (or what it measures) is selected, hovered, being edited or in conflict. */
  dimShown(d, force) {
    if (force || this.editor?.cid === d.c.id || this.tool === 'dimension') return true;
    const g = d.g; let span = Infinity;
    if (g.kind === 'lin') span = Math.max(dist(g.A2, g.B2), dist(g.A, g.B));
    else if (g.kind === 'rad') span = 2 * g.value; else if (g.kind === 'dia') span = g.value;
    else if (g.kind === 'ang') span = 2 * dist(g.L, g.X); else if (g.kind === 'lead') span = g.value;
    return span * this.pxmm >= 22;
  }

    /** Draw a dimension's graphics (see dimGeom) on the canvas. */
  drawDim(g, d) {
    if (!d) return;
    const S = (p) => this.toScreen(p);
    const seg = (a, b) => { g.beginPath(); g.moveTo(a[0], a[1]); g.lineTo(b[0], b[1]); g.stroke(); };
    const arrow = (tip, dir) => {            // filled head at tip, pointing along dir (screen)
      const u = unit(dir), n = perp(u); const L = 8, W = 2.3; const b = sub(tip, mul(u, L));
      g.beginPath(); g.moveTo(tip[0], tip[1]); g.lineTo(b[0] + n[0] * W, b[1] + n[1] * W); g.lineTo(b[0] - n[0] * W, b[1] - n[1] * W); g.closePath(); g.fill();
    };
    if (d.kind === 'lin') {
      const A = S(d.A), B = S(d.B), A2 = S(d.A2), B2 = S(d.B2), Lp = S(d.L);
      const ext = (p, q) => { const v = sub(q, p); const l = len(v); if (l < 1) return; const u = mul(v, 1 / l); seg(add(p, mul(u, Math.min(4, l))), add(q, mul(u, 7))); };
      ext(A, A2); ext(B, B2);
      const v = sub(B2, A2); const l = len(v); const u = l > 1e-6 ? mul(v, 1 / l) : [1, 0];
      const tl = dot(sub(Lp, A2), u);            // label position along the dimension line
      const lo = Math.min(0, tl), hi = Math.max(l, tl);
      const inside = l > 34;
      seg(add(A2, mul(u, inside ? lo : Math.min(lo, -16))), add(A2, mul(u, inside ? hi : Math.max(hi, l + 16))));
      arrow(A2, inside ? mul(u, -1) : u); arrow(B2, inside ? u : mul(u, -1));
    } else if (d.kind === 'rad' || d.kind === 'dia') {
      const c = S(d.c), Lp = S(d.L), Q = S(d.Q);
      if (d.kind === 'rad') { seg(Lp, Q); arrow(Q, sub(Q, len(sub(Q, Lp)) > 2 ? Lp : c)); g.beginPath(); g.arc(c[0], c[1], 1.6, 0, TAU); g.fill(); }
      else { const Q1 = S(d.Q1); const out = len(sub(Lp, c)) > len(sub(Q, c)); seg(Q1, out ? Lp : Q); arrow(Q, sub(Q, c)); arrow(Q1, sub(Q1, c)); }
    } else if (d.kind === 'ang') {
      g.beginPath(); d.arc.forEach((p, i) => { const s = S(p); if (i) g.lineTo(s[0], s[1]); else g.moveTo(s[0], s[1]); }); g.stroke();
      const n = d.arc.length;
      if (n > 2) { arrow(S(d.arc[0]), sub(S(d.arc[0]), S(d.arc[1]))); arrow(S(d.arc[n - 1]), sub(S(d.arc[n - 1]), S(d.arc[n - 2]))); }
      g.save(); g.globalAlpha *= 0.6; for (const [a, b] of d.ext || []) seg(S(a), S(b)); g.restore();
    } else if (d.kind === 'lead') { seg(S(d.L), S(d.Q)); arrow(S(d.Q), sub(S(d.Q), S(d.L))); }
  }

  // ------------------------------------------------------------------------------------------ dimensions: geometry + labels
  /** Two anchor points (plane) that a linear dimension measures between, or null. */
  dimAnchors(c, L) {
    const ea = this.ent(c.a), eb = c.b !== undefined ? this.ent(c.b) : null;
    if (!ea) return null;
    if (c.type === 'distance' && (c.ea || c.eb) && eb) return this.rimAnchors(c, L);
    if (c.type === 'distance' && c.dia && eb) {          // a diameter across a centre line: from the point to its mirror image
      const ln = ea.type === 'line' ? ea : eb, other = ea.type === 'line' ? c.b : c.a; const oe = this.ent(other);
      const q = oe.type === 'point' ? this.pt(other) : oe.type === 'line' ? this.pt(oe.a) : this.pt(oe.c);
      const f = foot(q, this.pt(ln.a), this.pt(ln.b)); return [q, [2 * f[0] - q[0], 2 * f[1] - q[1]]];
    }
    if (c.type === 'length') return ea.type === 'line' ? [this.pt(ea.a), this.pt(ea.b)] : null;
    if (!eb) return null;
    let a = c.a, b = c.b, A = ea, B = eb;
    if (A.type !== 'point' && B.type === 'point') { [a, b, A, B] = [b, a, B, A]; }
    const centre = (e, id) => (e.type === 'point' ? this.pt(id) : this.pt(e.c));
    if (A.type === 'point' && B.type === 'point') return [this.pt(a), this.pt(b)];
    if (A.type === 'point' && B.type === 'line') { const p = this.pt(a); return [p, foot(p, this.pt(B.a), this.pt(B.b))]; }
    if (A.type === 'line' && B.type === 'line') { const p = this.pt(B.a); return [p, foot(p, this.pt(A.a), this.pt(A.b))]; }
    if (A.type === 'point' && (B.type === 'circle' || B.type === 'arc')) { const p = this.pt(a), cc = this.pt(B.c); const r = B.type === 'circle' ? B.r : dist(cc, this.pt(B.a)); return [p, add(cc, mul(unit(sub(p, cc)), r))]; }
    if ((A.type === 'circle' || A.type === 'arc') && (B.type === 'circle' || B.type === 'arc')) return [centre(A, a), centre(B, b)];
    if (A.type === 'line' && (B.type === 'circle' || B.type === 'arc')) { const p = this.pt(B.c); return [p, foot(p, this.pt(A.a), this.pt(A.b))]; }
    return null;
  }

  /** Anchors of a distance that is measured to the near (-1) / far (1) side of a circle or arc instead of its centre. */
  rimAnchors(c, L) {
    let a = c.a, b = c.b, ka = c.ea || 0, kb = c.eb || 0; let A = this.ent(a), B = this.ent(b);
    if (A.type === 'line') { [a, b, ka, kb, A, B] = [b, a, kb, ka, B, A]; }
    const round = (e) => e.type === 'circle' || e.type === 'arc';
    const cen = (e, id) => (round(e) ? this.pt(e.c) : this.pt(id)); const rad = (e) => (e.type === 'circle' ? e.r : e.type === 'arc' ? dist(this.pt(e.c), this.pt(e.a)) : 0);
    if (A.type === 'line' || (!round(A) && A.type !== 'point')) return null;
    const ca = cen(A, a), ra = rad(A);
    if (B.type === 'line') {
      const la = this.pt(B.a), lb = this.pt(B.b); const f = foot(ca, la, lb);
      const u = dist(ca, f) > 1e-9 ? unit(sub(ca, f)) : perp(unit(sub(lb, la))); const P = add(ca, mul(u, ka * ra));
      return [P, foot(P, la, lb)];
    }
    if (!round(B) && B.type !== 'point') return null;
    const cb = cen(B, b), rb = rad(B);
    const u = dist(ca, cb) > 1e-9 ? unit(sub(cb, ca)) : (L && dist(L, ca) > 1e-9 ? unit(sub(ca, L)) : [-1, 0]);
    return [sub(ca, mul(u, ka * ra)), add(cb, mul(u, kb * rb))];
  }

  /** Geometry of a dimension in plane coordinates: what to draw, where the label sits, and the measured value. */
  dimGeom(c, posOverride) {
    const t = c.type; let L = posOverride || c.pos;
    const centroid = this.centroid || [0, 0];
    if (t === 'radius' || t === 'diameter') {
      const e = this.ent(c.a); if (!e || (e.type !== 'circle' && e.type !== 'arc')) return null;
      const cc = this.pt(e.c); const r = e.type === 'circle' ? e.r : dist(cc, this.pt(e.a));
      if (!L) { const a = e.type === 'arc' ? this.arcOf(e).a0 + this.arcOf(e).sweep * 0.2 : Math.PI / 4; L = add(cc, mul([Math.cos(a), Math.sin(a)], r + this.px(38))); }
      let u = sub(L, cc); u = len(u) < 1e-9 ? [1, 0] : unit(u);
      const Q = add(cc, mul(u, r));
      return t === 'radius' ? { kind: 'rad', c: cc, Q, L, value: r } : { kind: 'dia', c: cc, Q, Q1: sub(cc, mul(u, r)), L, value: 2 * r };
    }
    if (t === 'angle') {
      const la = this.ent(c.a), lb = this.ent(c.b); if (la?.type !== 'line' || lb?.type !== 'line') return null;
      let a0 = this.pt(la.a), a1 = this.pt(la.b), b0 = this.pt(lb.a), b1 = this.pt(lb.b);
      let d1 = unit(sub(a1, a0)), d2 = unit(sub(b1, b0)); if (c.ra) d1 = mul(d1, -1); if (c.rb) d2 = mul(d2, -1);
      const sw = Math.atan2(cross(d1, d2), dot(d1, d2)); const value = Math.abs(sw) / DEG;
      const X = lineLine(a0, a1, b0, b1)?.pt; if (!X) return { kind: 'none', L: L || lerp(a0, b0, 0.5), value };
      const s0 = Math.atan2(d1[1], d1[0]);
      if (!L) { const m = s0 + sw / 2; L = add(X, mul([Math.cos(m), Math.sin(m)], Math.max(this.px(46), Math.min(dist(a0, a1), dist(b0, b1)) * 0.45))); }
      const R = Math.max(dist(L, X), this.px(8)); const n = Math.max(6, Math.ceil(Math.abs(sw) / (Math.PI / 40))); const arc = [];
      for (let i = 0; i <= n; i++) { const a = s0 + sw * i / n; arc.push([X[0] + R * Math.cos(a), X[1] + R * Math.sin(a)]); }
      const ext = [];
      for (const [p, q, end] of [[a0, a1, arc[0]], [b0, b1, arc[n]]]) { const tt = dot(sub(end, p), sub(q, p)) / (dot(sub(q, p), sub(q, p)) || 1); if (tt < 0) ext.push([p, end]); else if (tt > 1) ext.push([q, end]); }
      return { kind: 'ang', X, arc, ext, L, value };
    }
    if (t === 'length' && this.ent(c.a)?.type === 'arc') {
      const A = this.arcOf(this.ent(c.a)); const m = A.a0 + A.sweep / 2; const Q = add(A.c, mul([Math.cos(m), Math.sin(m)], A.r));
      if (!L) L = add(A.c, mul([Math.cos(m), Math.sin(m)], A.r + this.px(30)));
      return { kind: 'lead', Q, L, value: A.r * A.sweep };
    }
    const AB = this.dimAnchors(c, L); if (!AB) return null;
    const [A, B] = AB;
    const mode = t === 'hdistance' ? 'h' : t === 'vdistance' ? 'v' : 'a';
    let d = mode === 'h' ? [1, 0] : mode === 'v' ? [0, 1] : (dist(A, B) > 1e-9 ? unit(sub(B, A)) : [1, 0]);
    const n = perp(d);
    if (!L) { const mid = lerp(A, B, 0.5); let s = dot(sub(mid, centroid), n) >= 0 ? 1 : -1; const far = Math.max(Math.abs(dot(sub(A, mid), n)), Math.abs(dot(sub(B, mid), n))); L = add(mid, mul(n, s * (far + this.px(30)))); }
    const A2 = add(A, mul(n, dot(sub(L, A), n))), B2 = add(B, mul(n, dot(sub(L, B), n)));
    const value = mode === 'h' ? Math.abs(B[0] - A[0]) : mode === 'v' ? Math.abs(B[1] - A[1]) : dist(A, B);
    return { kind: 'lin', A, B, A2, B2, L, value };
  }

  dimText(c, g) {
    const v = g.value; const num = c.type === 'angle' ? fmt(v, 2) + '°' : this.fmtLen(v, 3);
    const pre = c.type === 'radius' ? 'R ' : c.type === 'diameter' || c.dia ? '⌀ ' : '';
    if (c.driven) return `(${pre}${num})`;
    const ex = String(c.value ?? '').trim();
    if (this.info.conflicts.includes(c.id)) return pre + ex;          // not met: show what was asked for
    const plain = c.type === 'angle' ? /^-?\d*\.?\d+\s*(deg|°)?$/.test(ex) : new RegExp(`^-?\\d*\\.?\\d+\\s*(${this.unitName()})?$`).test(ex);
    return plain ? pre + num : `${ex} = ${pre}${num}`;
  }

  /** Size of an entity in the plane (mm): glyphs on things that are tiny on screen are hidden until you zoom in. */
  extentOf(id) {
    const e = this.ent(id); if (!e) return Infinity;
    if (e.implicit) return Infinity;
    if (e.type === 'point') { const cs = this.curvesAt(id); return cs.length ? Math.min(...cs.map((c) => this.extentOf(c))) : Infinity; }
    if (e.type === 'line') return dist(this.pt(e.a), this.pt(e.b));
    if (e.type === 'circle') return 2 * e.r;
    if (e.type === 'arc') { const A = this.arcOf(e); return Math.max(A.r * Math.min(A.sweep, Math.PI), A.r); }
    if (e.type === 'ellipse') { const G = this.ellipseOf(e); return 2 * Math.max(G.A, G.B); }
    if (e.type === 'earc') { const G = this.earcOf(e); return Math.max(G.A, G.B) * Math.min(G.sweep, Math.PI); }
    const pl = this.polyCache[id] || []; if (!pl.length) return Infinity;
    const [lo, hi] = boxOf(pl); return dist(lo, hi) + 1e-9;
  }

  /** Where a constraint's glyphs go: [{p (anchor), tan (plane direction of the curve there, or null), key}]. */
  glyphAnchors(c) {
    const out = []; const E = (id) => this.ent(id);
    const curveAnchor = (id) => {
      const e = E(id); if (!e) return;
      if (e.type === 'point') out.push({ p: this.pt(id), tan: null, key: id });
      else if (e.type === 'line') { const a = this.pt(e.a), b = this.pt(e.b); const pl = e.implicit ? this.axisStub(id) : [a, b]; out.push({ p: lerp(pl[0], pl[1], 0.5), tan: unit(sub(pl[1], pl[0])), key: id }); }
      else if (e.type === 'circle') { const cc = this.pt(e.c); out.push({ p: add(cc, mul([Math.SQRT1_2, Math.SQRT1_2], e.r)), tan: [-Math.SQRT1_2, Math.SQRT1_2], key: id }); }
      else if (e.type === 'arc') { const A = this.arcOf(e); const m = A.a0 + A.sweep / 2; out.push({ p: add(A.c, mul([Math.cos(m), Math.sin(m)], A.r)), tan: [-Math.sin(m), Math.cos(m)], key: id }); }
      else if (e.type === 'ellipse') { const G = this.earcOf(e); out.push({ p: G.at(Math.PI / 4), tan: null, key: id }); }
      else { const pl = (this.polyCache[id] || []).filter(Boolean); if (pl.length) out.push({ p: pl[Math.floor(pl.length / 2)], tan: null, key: id }); }
    };
    const ta = E(c.a)?.type, tb = c.b !== undefined ? E(c.b)?.type : null;
    switch (c.type) {
      case 'horizontal': case 'vertical':
        if (c.b) { out.push({ p: lerp(this.pt(c.a), this.pt(c.b), 0.5), tan: unit(sub(this.pt(c.b), this.pt(c.a))), key: c.a + '~' + c.b }); } else curveAnchor(c.a);
        break;
      case 'coincident': case 'pointonline': case 'midpoint':
        if (ta === 'point') curveAnchor(c.a); else if (tb === 'point') curveAnchor(c.b); else { curveAnchor(c.a); curveAnchor(c.b); }
        break;
      case 'tangent': case 'normal': case 'curvature': {
        const ea = E(c.a), eb = E(c.b); if (!ea || !eb) break;
        const shared = this.endsOf(ea).find((p) => p && this.endsOf(eb).includes(p)) || (ea.type !== 'line' || eb.type !== 'line' ? this.meetPoint(c.a, c.b) : null);
        if (shared) { out.push({ p: this.pt(shared), tan: null, key: shared }); break; }
        if (c.type !== 'tangent' && !(ea.type === 'line' && eb.c) && !(eb.type === 'line' && ea.c)) { curveAnchor(c.a); curveAnchor(c.b); break; }
        const line = ea.type === 'line' ? ea : eb.type === 'line' ? eb : null; const circ = line === ea ? eb : ea;
        if (line && circ?.c) { const cc = this.pt(circ.c); out.push({ p: foot(cc, this.pt(line.a), this.pt(line.b)), tan: unit(sub(this.pt(line.b), this.pt(line.a))), key: c.a + '~' + c.b }); } else if (ea.c && eb.c) {
          const c1 = this.pt(ea.c), c2 = this.pt(eb.c); const r1 = ea.type === 'circle' ? ea.r : dist(c1, this.pt(ea.a)); const u = unit(sub(c2, c1)); const inside = dist(c1, c2) < r1;
          out.push({ p: add(c1, mul(u, inside && dist(c1, c2) < 1e-9 ? r1 : r1 * (inside ? (dot(sub(c2, c1), u) >= 0 ? 1 : -1) : 1))), tan: perp(u), key: c.a + '~' + c.b });
        }
        break; }
      case 'symmetric': curveAnchor(c.a); curveAnchor(c.b); break;
      case 'quadrant': curveAnchor(ta === 'point' ? c.a : c.b); break;
      case 'concentric': { const e = E(c.a); if (e) out.push({ p: this.pt(e.c || c.a), tan: null, key: e.c || c.a }); break; }
      case 'fix': curveAnchor(c.a); break;
      default: curveAnchor(c.a); if (c.b !== undefined) curveAnchor(c.b);
    }
    return out;
  }

  /** (Re)build the dimension labels and constraint glyphs (HTML); positions follow in placeLabels(). */
  buildLabels() {
    if (!this.labelHost) return;
    // sketch centre: dimensions without a stored position are put on the outside
    let n = 0, sx = 0, sy = 0; for (const e of Object.values(this.E)) if (e.type === 'point') { sx += e.x; sy += e.y; n++; }
    this.centroid = n ? [sx / n, sy / n] : [0, 0];
    const bad = new Set([...this.info.conflicts, ...(this.blame || [])]);         // (blame: what a refused edit clashed with, shown for a few seconds)
    this.dimList = []; const seen = new Set(); const gseen = new Set(); this.glyphs = [];
    const stack = new Map(); const tieSeen = new Set();
    for (const c of this.C) {
      if (DIMS.has(c.type)) {
        const g = this.dimGeom(c); if (!g) continue;
        this.dimList.push({ c, g }); seen.add(c.id);
        let lab = this.labels.get(c.id);
        if (!lab) { lab = this.makeLabel(c.id); this.labels.set(c.id, lab); this.labelHost.appendChild(lab); }
        if (!lab.querySelector('input')) lab.textContent = this.dimText(c, g);
        lab.className = 'sk-dim' + (c.driven ? ' driven' : '') + (bad.has(c.id) ? ' bad' : '') + (this.selC.has(c.id) ? ' sel' : '') + (lab.querySelector('input') ? ' editing' : '');
        lab.title = c.driven ? 'Driven (reference) dimension' : `${c.value}   (double-click to edit)`;
      } else if (this.showGlyphs && TIES[c.type]) {
        // one glyph per pattern copy / offset piece (its constraints are selected and deleted together)
        const gk = c.type + ':' + (c.group || c.id) + ':' + (c.n ?? ''); if (tieSeen.has(gk)) continue; tieSeen.add(gk);
        const key = c.id + '#0'; gseen.add(key);
        let ge = this.glyphEls.get(key);
        if (!ge) { ge = this.makeGlyph(c.id, TIES[c.type]); this.glyphEls.set(key, ge); this.labelHost.appendChild(ge); }
        ge.className = 'sk-glyph' + (bad.has(c.id) ? ' bad' : '') + (this.selC.has(c.id) ? ' sel' : '');
        const tgt = c.type === 'offset' ? c.a : c.b; const e2 = this.ent(tgt); if (!e2) continue;
        const anchor = e2.type === 'point' ? { p: this.pt(tgt), tan: null } : (() => { const pl = (this.polyCache[tgt] || []).filter(Boolean); const m = pl[Math.floor(pl.length / 2)] || [0, 0]; return { p: e2.type === 'line' ? lerp(pl[0], pl[1], 0.5) : m, tan: null }; })();
        const slot = stack.get(tgt) || 0; stack.set(tgt, slot + 1);
        this.glyphs.push({ el: ge, p: anchor.p, tan: anchor.tan, slot, key: tgt, ext: Infinity, cid: c.id });
      } else if (this.showGlyphs && CONSTRAINTS[c.type === 'pointonline' ? 'coincident' : c.type]) {
        const def = CONSTRAINTS[c.type === 'pointonline' ? 'coincident' : c.type];
        this.glyphAnchors(c).forEach((a, i) => {
          const key = c.id + '#' + i; gseen.add(key);
          let ge = this.glyphEls.get(key);
          if (!ge) { ge = this.makeGlyph(c.id, def); this.glyphEls.set(key, ge); this.labelHost.appendChild(ge); }
          ge.className = 'sk-glyph' + (bad.has(c.id) ? ' bad' : '') + (this.selC.has(c.id) ? ' sel' : '');
          const k = a.key; const slot = stack.get(k) || 0; stack.set(k, slot + 1);
          const ext = Math.min(...this.refsOf(c).map((r) => this.extentOf(r)));
          this.glyphs.push({ el: ge, p: a.p, tan: a.tan, slot, key: k, ext, cid: c.id });
        });
      }
    }
    for (const g of this.glyphs) g.count = stack.get(g.key);
    this.buildPatternLabels(seen);
    for (const [id, lab] of this.labels) if (!seen.has(id)) { lab.remove(); this.labels.delete(id); }
    for (const [k, ge] of this.glyphEls) if (!gseen.has(k)) { ge.remove(); this.glyphEls.delete(k); }
  }

  makeGlyph(cid, def) {
    const pat = def === TIES.pattern || def === TIES.rotate;
    const ge = el('div', { class: 'sk-glyph', html: def.glyph, title: `${def.label} - click to select, Delete removes it${pat ? ', double-click to change the number of instances' : ''}` });
    if (pat) ge.ondblclick = (e) => { e.stopPropagation(); const c = this.C.find((x) => x.id === cid); if (c?.group) this.openPatternEditor(c.group); };
    ge.onpointerenter = () => { if (this.tool === 'select') this.setHover({ kind: 'con', id: cid }); };
    ge.onpointerleave = () => { if (this.hover?.kind === 'con' && this.hover.id === cid) this.setHover(null); };
    ge.onpointerdown = (e) => { e.stopPropagation(); e.preventDefault(); this.app.viewport.canvas.focus(); this.selectCon(cid, e.shiftKey || e.ctrlKey || e.metaKey); };
    ge.oncontextmenu = (e) => { e.preventDefault(); this.selectCon(cid, false); menu({ x: e.clientX, y: e.clientY }, [{ label: `Delete ${def.label.toLowerCase()} constraint`, icon: 'delete', danger: true, key: this.keyLabel('delete'), fn: () => this.deleteSelected() }]); };
    return ge;
  }

  makeLabel(cid) {
    const lab = el('div', { class: 'sk-dim' });
    lab.onpointerenter = () => { if (this.tool === 'select') this.setHover({ kind: 'con', id: cid }); };
    lab.onpointerleave = () => { if (this.hover?.kind === 'con' && this.hover.id === cid) this.setHover(null); };
    lab.onpointerdown = (e) => {
      if (e.button !== 0 || lab.querySelector('input')) return;
      e.stopPropagation(); e.preventDefault(); this.app.viewport.canvas.focus();
      const add = e.shiftKey || e.ctrlKey || e.metaKey;
      const c = this.C.find((x) => x.id === cid); if (!c) return;
      const r = this.app.viewport.canvas.getBoundingClientRect(); const x0 = e.clientX, y0 = e.clientY; let moved = false; const before = this.snap();
      lab.setPointerCapture(e.pointerId);
      lab.onpointermove = (m) => {
        if (!moved && Math.hypot(m.clientX - x0, m.clientY - y0) < 4) return;
        moved = true; c.pos = this.toPlane(m.clientX - r.left, m.clientY - r.top).map((v) => round(v, 4));
        this.buildLabels(); this.redraw();
      };
      lab.onpointerup = (u) => {
        lab.onpointermove = lab.onpointerup = null; try { lab.releasePointerCapture(u.pointerId); } catch { /* gone */ }
        if (moved) { this.undoStack.push(before); this.redoStack = []; this.changed(); } else this.selectCon(cid, add);
      };
    };
    lab.ondblclick = (e) => { e.stopPropagation(); this.openEditor(cid); };
    lab.oncontextmenu = (e) => {
      e.preventDefault(); this.selectCon(cid, false);
      const c = this.C.find((x) => x.id === cid); if (!c) return;
      const tgt = this.ent(c.a); const alt = [];
      if (c.type === 'radius') alt.push({ label: 'Show as diameter', icon: 'circle', fn: () => this.convertDim(cid, 'diameter') });
      if (c.type === 'diameter') alt.push({ label: 'Show as radius', icon: 'circle', fn: () => this.convertDim(cid, 'radius') });
      if ((c.type === 'radius' || c.type === 'diameter') && tgt?.type === 'arc') alt.push({ label: 'Dimension the arc length instead', icon: 'arc', fn: () => this.convertDim(cid, 'length') });
      if (c.type === 'length' && tgt?.type === 'arc') alt.push({ label: 'Dimension the radius instead', icon: 'arc', fn: () => this.convertDim(cid, 'radius') });
      if (c.type === 'distance' && c.b !== undefined) {
        // distances that involve a circle: to its centre, its near side or its far side (minimum / maximum distance)
        for (const key of ['a', 'b']) {
          const id = c[key]; const en = this.ent(id); const isC = en?.type === 'circle' || en?.type === 'arc';
          const circle = isC ? id : en?.type === 'point' ? Object.entries(this.E).find(([, x]) => (x.type === 'circle' || x.type === 'arc') && x.c === id)?.[0] : null;
          if (!circle) continue; const cur = isC ? (c[key === 'a' ? 'ea' : 'eb'] || 0) : 0; const nm = this.describe(circle);
          for (const [mode, label] of [[0, 'centre'], [-1, 'near side (minimum)'], [1, 'far side (maximum)']]) if (mode !== cur) alt.push({ label: `Measure to the ${label} of ${nm}`, icon: 'circle', fn: () => this.setDimEdge(cid, key, mode) });
        }
        const ln = [this.ent(c.a), this.ent(c.b)].find((x) => x?.type === 'line'); const pt = [this.ent(c.a), this.ent(c.b)].find((x) => x?.type === 'point');
        if (ln && pt && !c.ea && !c.eb) alt.push({ label: c.dia ? 'Show as a distance (half)' : 'Show as a diameter across the line', icon: 'dimension', fn: () => this.toggleDia(cid) });
      }
      menu({ x: e.clientX, y: e.clientY }, [{ label: 'Edit value…', icon: 'rename', fn: () => this.openEditor(cid) },
        { label: c.driven ? 'Make driving' : 'Make driven (reference)', icon: 'measure', fn: () => this.toggleDriven(cid) }, ...alt,
        { label: 'Delete dimension', icon: 'delete', danger: true, key: this.keyLabel('delete'), fn: () => this.deleteSelected() }]);
    };
    return lab;
  }

  placeLabels() {
    for (const d of this.dimList || []) {
      const lab = this.labels.get(d.c.id); if (!lab) continue;
      const show = d.shown !== false; if (lab.style.display !== (show ? '' : 'none')) lab.style.display = show ? '' : 'none';
      if (!show) continue;
      const s = this.toScreen(d.g.L); lab.style.left = s[0].toFixed(1) + 'px'; lab.style.top = s[1].toFixed(1) + 'px';
    }
    for (const d of this.patDims || []) { const lab = this.labels.get('pat:' + d.group); if (!lab) continue; const s = this.toScreen(d.L); lab.style.left = s[0].toFixed(1) + 'px'; lab.style.top = s[1].toFixed(1) + 'px'; }
    for (const g of this.glyphs || []) {
      const show = g.ext * this.pxmm >= 58 || this.selC.has(g.cid) || (this.hover?.kind === 'con' && this.hover.id === g.cid) || !!this.blame?.has(g.cid);
      if (g.el.style.display !== (show ? '' : 'none')) g.el.style.display = show ? '' : 'none';
      if (!show) continue;
      const s = this.toScreen(g.p); let off, along;
      if (g.tan) { const t = unit(sub(this.toScreen(add(g.p, g.tan)), s)); let n = perp(t); if (n[1] > 0.01 || (Math.abs(n[1]) <= 0.01 && n[0] < 0)) n = mul(n, -1); off = mul(n, 13); along = t[0] < -0.01 || (Math.abs(t[0]) <= 0.01 && t[1] > 0) ? mul(t, -1) : t; }
      else { off = [12, -12]; along = [1, 0]; }
      const shift = (g.slot - (g.tan ? (g.count - 1) / 2 : 0)) * 17;
      g.el.style.left = (s[0] + off[0] + along[0] * shift).toFixed(1) + 'px'; g.el.style.top = (s[1] + off[1] + along[1] * shift).toFixed(1) + 'px';
    }
  }

  showReadout(text, p) {
    const r = this.readout; if (!r) return;
    if (!text) { r.hidden = true; return; }
    r.hidden = false; r.textContent = text; r.style.left = (p.x + 18) + 'px'; r.style.top = (p.y + 20) + 'px';
  }

  // ------------------------------------------------------------------------------------------ hit testing + selection
  /** Nearest point on a curve to uv (plane): {d, pt}. */
  curveNear(id, uv, e = this.ent(id)) {
    if (!e) return { d: Infinity, pt: uv };
    if (e.type === 'line') { const pl = e.implicit ? this.axisStub(id) : [this.pt(e.a), this.pt(e.b)]; return nearSeg(uv, pl[0], pl[1]); }
    if (e.type === 'circle') { const c = this.pt(e.c); const u = dist(uv, c) < 1e-12 ? [1, 0] : unit(sub(uv, c)); const pt = add(c, mul(u, e.r)); return { d: dist(uv, pt), pt }; }
    if (e.type === 'arc') {
      const A = this.arcOf(e); const a = wrap(ang(A.c, uv) - A.a0);
      if (a <= A.sweep && dist(uv, A.c) > 1e-12) { const pt = add(A.c, mul(unit(sub(uv, A.c)), A.r)); return { d: dist(uv, pt), pt }; }
      const pa = this.pt(e.a), pb = this.pt(e.b); return dist(uv, pa) < dist(uv, pb) ? { d: dist(uv, pa), pt: pa } : { d: dist(uv, pb), pt: pb };
    }
    const pl = this.polyCache[id] || this.poly(id, e); let best = { d: Infinity, pt: uv };
    for (let i = 0; i + 1 < pl.length; i++) { if (!pl[i] || !pl[i + 1]) continue; const n = nearSeg(uv, pl[i], pl[i + 1]); if (n.d < best.d) best = { ...n, i }; }
    return best;
  }

  /** What is under the cursor: {kind: 'ent', id, d (px), point: bool} or null.  Points win over curves. */
  hitTest(p, o = {}) {
    if (!this.M) this.updateMap();
    let best = null;
    if (!o.noPoints) {
      const tol = o.ptTol || SNAP_PT;
      const tryPt = (id, q) => { const s = this.toScreen(q); const d = Math.hypot(s[0] - p.x, s[1] - p.y); if (d <= tol && (!best || d < best.d)) best = { kind: 'ent', id, d, point: true }; };
      for (const [id, e] of Object.entries(this.E)) if (e.type === 'point' && !e.hidden && !o.exclude?.has(id)) tryPt(id, [e.x, e.y]);
      if (!o.exclude?.has('O')) { const s = this.toScreen([0, 0]); const d = Math.hypot(s[0] - p.x, s[1] - p.y); if (d <= tol && (!best || d < best.d - 1)) best = { kind: 'ent', id: 'O', d, point: true }; }   // a sketch point on the origin wins
      if (best) return best;
    }
    if (o.noCurves) return null;
    const uv = this.toPlane(p.x, p.y); const k = this.pxmm;
    for (const [id, e] of Object.entries(this.E)) {
      if (e.type === 'point' || o.exclude?.has(id)) continue;
      if (o.only && !o.only(e, id)) continue;
      const n = this.curveNear(id, uv, e); const d = n.d * k;
      if (d <= SNAP_CURVE && (!best || d < best.d)) best = { kind: 'ent', id, d, pt: n.pt };
    }
    if (!best && !o.noAxes) for (const id of ['X', 'Y']) { const n = this.curveNear(id, uv, IMPLICIT[id]); const d = n.d * k; if (d <= SNAP_CURVE - 2 && (!best || d < best.d)) best = { kind: 'ent', id, d, pt: n.pt }; }
    return best;
  }

  setHover(h) {
    const key = (x) => (x ? x.kind + ':' + x.id : '');
    if (key(h) === key(this.hover)) return;
    this.hover = h; this.buildPoints(); this.buildHighlight(); this.redraw();
  }

  select(id, add) {
    if (!add) { this.selE.clear(); this.selC.clear(); }
    if (this.selE.has(id) && add) this.selE.delete(id); else this.selE.add(id);
    this.selectionChanged();
  }
  selectCon(cid, add) {
    if (!add) { this.selE.clear(); this.selC.clear(); }
    const c0 = this.C.find((c) => c.id === cid);
    const mates = c0 && TIES[c0.type] && c0.group ? this.C.filter((c) => c.group === c0.group && c.type === c0.type && (c.n ?? '') === (c0.n ?? '')).map((c) => c.id)
      : c0?.group ? this.C.filter((c) => c.group === c0.group).map((c) => c.id) : [cid];
    if (this.selC.has(cid) && add) mates.forEach((m) => this.selC.delete(m)); else mates.forEach((m) => this.selC.add(m));
    this.selectionChanged();
  }
  clearSelection() { if (!this.selE.size && !this.selC.size) return; this.selE.clear(); this.selC.clear(); this.selectionChanged(); }

  selectionChanged() {
    this.buildPoints(); this.buildHighlight();
    for (const [cid, lab] of this.labels) lab.classList.toggle('sel', this.selC.has(cid));
    for (const [k, ge] of this.glyphEls) ge.classList.toggle('sel', this.selC.has(k.split('#')[0]));
    this.describeSelection(); this.buildLists();
    const one = this.selE.size === 1 && !this.selC.size ? [...this.selE][0] : null;
    if (this.tool === 'select' && (one || this.optsFor)) { const t = this.E[one]?.type; if ((['text', 'conic', 'image'].includes(t) ? one : null) !== (this.optsFor || null)) this.buildOptions(); }
    this.redraw();
  }

  /** Bottom bar: what is selected and its size. */
  describeSelection() {
    const out = document.getElementById('status-measure'); if (!out) return;
    const ids = [...this.selE]; const parts = [];
    const m = (k, v, u) => parts.push(u ? `<span class="m"><span class="k">${k}</span><b>${fmt(v)}</b> ${u}</span>` : `<span class="m"><span class="k">${k}</span><b>${esc(this.fmtLen(v, 3, true))}</b></span>`);
    if (ids.length === 1) {
      const e = this.ent(ids[0]);
      if (e?.type === 'line') { const a = this.pt(e.a), b = this.pt(e.b); m('Length', dist(a, b)); m('Angle', wrapPi(Math.atan2(b[1] - a[1], b[0] - a[0])) / DEG, '°'); }
      else if (e?.type === 'circle') { m('⌀', 2 * e.r); }
      else if (e?.type === 'arc') { const A = this.arcOf(e); m('R', A.r); m('Arc', A.r * A.sweep); m('Sweep', A.sweep / DEG, '°'); }
      else if (e?.type === 'point') parts.push(`<span class="m"><span class="k">XY</span><b>${esc(this.fmtLen(e.x))}, ${esc(this.fmtLen(e.y, 3, true))}</b></span>`);
      else if (e?.type === 'ellipse' || e?.type === 'earc') { const G = this.earcOf(e); m('Semi-axes', G.A); m('×', G.B); if (!G.full) m('Sweep', G.sweep / DEG, '°'); }
      else if (e?.type === 'conic') m('ρ', e.rho ?? 0.5, ' ');
      else if (e?.type === 'bezier') m('Degree', e.knots ? (e.deg || 3) : e.pts.length - 1, ' ');
      else if (e?.type === 'text') { m('Height', this.numeric(e.h) ?? 0); }
    } else if (ids.length === 2) {
      const [a, b] = ids.map((i) => this.ent(i));
      if (a?.type === 'point' && b?.type === 'point') { const p = this.pt(ids[0]), q = this.pt(ids[1]); m('Distance', dist(p, q)); m('ΔX', Math.abs(p[0] - q[0])); m('ΔY', Math.abs(p[1] - q[1])); }
      else if (a?.type === 'line' && b?.type === 'line') { const d1 = sub(this.pt(a.b), this.pt(a.a)), d2 = sub(this.pt(b.b), this.pt(b.a)); let an = Math.abs(Math.atan2(cross(d1, d2), dot(d1, d2))) / DEG; if (an > 90) an = 180 - an; m('Angle', an, '°'); }
    }
    if (ids.length > 2 || (ids.length + this.selC.size > 1 && !parts.length)) parts.push(`<span class="m">${ids.length + this.selC.size} selected</span>`);
    out.innerHTML = parts.join('');
  }

  boxSelect(b, add) {
    const x0 = Math.min(b.x0, b.x1), x1 = Math.max(b.x0, b.x1), y0 = Math.min(b.y0, b.y1), y1 = Math.max(b.y0, b.y1); const crossing = b.x1 < b.x0;
    if (!add) { this.selE.clear(); this.selC.clear(); }
    const inside = (s) => s[0] >= x0 && s[0] <= x1 && s[1] >= y0 && s[1] <= y1;
    const hitsEdge = (p, q) => {
      const corners = [[x0, y0], [x1, y0], [x1, y1], [x0, y1]];
      for (let i = 0; i < 4; i++) { const r = lineLine(p, q, corners[i], corners[(i + 1) % 4]); if (r && r.t >= 0 && r.t <= 1 && r.u >= 0 && r.u <= 1) return true; }
      return false;
    };
    const F = this.filter || { points: true, curves: true, cons: true };
    for (const [id, e] of Object.entries(this.E)) {
      if (e.type === 'point') { if (F.points && !e.hidden && inside(this.toScreen([e.x, e.y]))) this.selE.add(id); continue; }
      if (!F.curves) continue;
      const pl = (this.polyCache[id] || []).map((q) => q && this.toScreen(q)); if (!pl.length) continue;
      let all = pl.every((q) => !q || inside(q)), any = all;
      if (!all && crossing) { any = pl.some((q) => q && inside(q)); for (let i = 0; !any && i + 1 < pl.length; i++) any = !!pl[i] && !!pl[i + 1] && hitsEdge(pl[i], pl[i + 1]); }
      if (all || (crossing && any)) this.selE.add(id);
    }
    if (F.cons) {
      for (const d of this.dimList || []) if (inside(this.toScreen(d.g.L))) this.selC.add(d.c.id);
      for (const g of this.glyphs || []) { if (g.el.style.display === 'none') continue; const s = [parseFloat(g.el.style.left), parseFloat(g.el.style.top)]; if (inside(s)) this.selectCon(g.cid, true); }
    }
    this.selectionChanged();
  }

  deleteSelected() {
    if (!this.selE.size && !this.selC.size) return;
    const ents = [...this.selE].filter((id) => this.E[id]); const cons = new Set(this.selC);
    this.selE.clear(); this.selC.clear();
    this.apply(() => { this.C = this.C.filter((c) => !cons.has(c.id)); this.removeEntities(ents); }, { force: true });
  }

  toggleConstruction() {
    const ids = [...this.selE].filter((id) => this.isCurve(id) && this.E[id]);
    if (!ids.length) { this.constructionMode = !this.constructionMode; this.buildOptions(); this.markToolbar(); toast(this.constructionMode ? 'Construction mode on: new curves are construction geometry' : 'Construction mode off'); return; }
    this.apply(() => { const on = !ids.every((id) => this.E[id].construction); for (const id of ids) { if (on) this.E[id].construction = true; else delete this.E[id].construction; } }, { force: true });
  }

  toggleDriven(cid) {
    this.apply(() => { const c = this.C.find((x) => x.id === cid); if (!c) return false; if (c.driven) { delete c.driven; const g = this.dimGeom(c); if (g) c.value = c.type === 'angle' ? String(round(g.value, 2)) : this.lenExpr(g.value); } else c.driven = true; },
      { fail: () => 'Making this dimension driving would over-define the sketch' });
  }

  // ------------------------------------------------------------------------------------------ inference (snapping)
  wake(id) { if (id && id !== 'O' && this.ent(id)?.type === 'point') this.woken = [id, ...this.woken.filter((x) => x !== id)].slice(0, 5); }
  wakeLine(id) { if (this.E[id]?.type === 'line') this.wokenLines = [id, ...this.wokenLines.filter((x) => x !== id)].slice(0, 3); }

  /** Line / circle geometry of a sketch curve for inference work (the axes count as infinite lines), or null. */
  inferShape(id) {
    if (id === 'X') return { kind: 'line', a: [0, 0], b: [1, 0], inf: true };
    if (id === 'Y') return { kind: 'line', a: [0, 0], b: [0, 1], inf: true };
    return this.shape(id);
  }

  /** Where two shapes (see shape()) cross, as plane points that lie on both. */
  shapeCross(s, o) {
    let pts = [];
    if (s.kind === 'poly' || o.kind === 'poly') {
      const segs = (x) => (x.kind === 'poly' ? x.pl : x.kind === 'line' ? [x.a, x.b] : this.arcPoly(x.c, x.r, x.a0, x.full ? TAU : x.sweep).map((q) => q[0]).concat([this.pointOn(x, x.full ? TAU : x.sweep)]));
      const A = segs(s), B = segs(o);
      for (let i = 0; i + 1 < A.length; i++) for (let j = 0; j + 1 < B.length; j++) {
        const x = lineLine(A[i], A[i + 1], B[j], B[j + 1]);
        if (x && x.t >= -1e-9 && x.t <= 1 + 1e-9 && x.u >= -1e-9 && x.u <= 1 + 1e-9) pts.push(x.pt);
      }
      return pts;
    }
    if (s.kind === 'line' && o.kind === 'line') { const x = lineLine(s.a, s.b, o.a, o.b); if (x) pts = [x.pt]; }
    else if (s.kind === 'line') pts = lineCircle(s.a, s.b, o.c, o.r).map((t) => lerp(s.a, s.b, t));
    else if (o.kind === 'line') pts = lineCircle(o.a, o.b, s.c, s.r).map((t) => lerp(o.a, o.b, t));
    else pts = circleCircle(s.c, s.r, o.c, o.r);
    const on = (x, q) => x.inf || x.kind === 'poly' || this.within(x, this.paramOn(x, q), 1e-6);
    return pts.filter((q) => on(s, q) && on(o, q));
  }

  /** Nearest point of a shape to uv: {pt, d}. */
  nearShape(sh, uv) {
    if (sh.kind === 'point') return { pt: sh.p, d: dist(uv, sh.p) };
    if (sh.kind === 'line') { if (sh.inf) { const f = foot(uv, sh.a, sh.b); return { pt: f, d: dist(uv, f) }; } return nearSeg(uv, sh.a, sh.b); }
    if (sh.kind === 'circ') {
      const a = wrap(ang(sh.c, uv) - sh.a0);
      if ((sh.full || a <= sh.sweep) && dist(uv, sh.c) > 1e-12) { const pt = add(sh.c, mul(unit(sub(uv, sh.c)), sh.r)); return { pt, d: dist(uv, pt) }; }
      const pa = this.pointOn(sh, 0), pb = this.pointOn(sh, sh.sweep); return dist(uv, pa) < dist(uv, pb) ? { pt: pa, d: dist(uv, pa) } : { pt: pb, d: dist(uv, pb) };
    }
    let best = { d: Infinity, pt: uv };
    for (let i = 0; i + 1 < (sh.pl || []).length; i++) { const n = nearSeg(uv, sh.pl[i], sh.pl[i + 1]); if (n.d < best.d) best = n; }
    return best;
  }

  // ---- geometry outside this sketch (the model, other sketches)
  hasExternal() { const vp = this.app.viewport; if (vp.bodies.size) return true; for (const sv of vp.sketchViews.values()) if (sv.id !== this.fid && sv.group.visible) return true; return false; }

  /** What is under the cursor outside this sketch: a viewport hit of a model corner / edge or a point / curve of another sketch. */
  extPick(p, kinds = EXT_KINDS) {
    const vp = this.app.viewport; let hit = null;
    this.pickAllow = kinds;
    try { hit = vp.pick(p.x, p.y, kinds); } catch (e) { hit = null; } finally { this.pickAllow = null; }
    return hit;
  }

  static extKey(hit) { return hit ? `${hit.kind}:${hit.body ?? hit.sketch}:${hit.index ?? hit.id}` : ''; }

  /** The shape of a viewport hit seen along the normal of this sketch's plane (plane coordinates):
   *  {kind: 'point', p} | {kind: 'line', a, b} | {kind: 'circ', c, r, a0, sweep, full, ccw, pa, pb} |
   *  {kind: 'ellipse', c, a, b (centre, major end, minor end)} | {kind: 'poly', pl}, or null. */
  extShape(hit) {
    const vp = this.app.viewport; const n = this.plane.normal;
    const arcShape = (c, r, a, b, mid) => {
      if (dist(a, b) < 1e-6 * Math.max(1, r)) return { kind: 'circ', c, r, a0: 0, sweep: TAU, full: true, ccw: true };
      const ccw = wrap(ang(c, mid) - ang(c, a)) <= wrap(ang(c, b) - ang(c, a));
      const pa = ccw ? a : b, pb = ccw ? b : a; const a0 = ang(c, pa);
      return { kind: 'circ', c, r, a0, sweep: wrap(ang(c, pb) - a0) || TAU, full: false, ccw, pa, pb };
    };
    if (hit.kind === 'vertex') {
      const bv = vp.bodies.get(hit.body); if (!bv) return null; const v = bv.arrays.vertices;
      return { kind: 'point', p: this.toLocal([v[hit.index * 3], v[hit.index * 3 + 1], v[hit.index * 3 + 2]]) };
    }
    if (hit.kind === 'edge') {
      const bv = vp.bodies.get(hit.body); const m = bv?.header.edges[hit.index]; if (!m) return null;
      if (m.type === 'line') { const a = this.toLocal(m.a), b = this.toLocal(m.b); return dist(a, b) < 1e-6 ? { kind: 'point', p: a } : { kind: 'line', a, b }; }
      if (m.type === 'circle' && m.center && m.r) {
        const ax = m.axis || n; const al = Math.abs(dot3(ax, n)); const c = this.toLocal(m.center);
        if (al > 0.9999) return arcShape(c, m.r, this.toLocal(m.a), this.toLocal(m.b), this.toLocal(m.c));
        const closed = Math.hypot(m.a[0] - m.b[0], m.a[1] - m.b[1], m.a[2] - m.b[2]) < 1e-6 * Math.max(1, m.r);
        if (al > 1e-4) {        // a circle seen at an angle is an ellipse: major axis along (axis x normal); an arc of it an elliptical arc
          const d = [ax[1] * n[2] - ax[2] * n[1], ax[2] * n[0] - ax[0] * n[2], ax[0] * n[1] - ax[1] * n[0]]; const l = Math.hypot(d[0], d[1], d[2]);
          const u = unit(sub(this.toLocal([m.center[0] + d[0] / l, m.center[1] + d[1] / l, m.center[2] + d[2] / l]), c));
          const A = m.r, B = m.r * al; const el = { kind: 'ellipse', c, a: add(c, mul(u, A)), b: add(c, mul(perp(u), B)) };
          if (closed) return el;
          // which way round: the middle of the edge lies between its ends (angles in the circle the ellipse is a squashed picture of)
          const par = (q) => { const v = sub(q, c); return Math.atan2(dot(v, perp(u)) / B, dot(v, u) / A); };
          const pa = this.toLocal(m.a), pb = this.toLocal(m.b); const ta = par(pa), tb = par(pb), tm = par(this.toLocal(m.c));
          const ccw = wrap(tm - ta) <= wrap(tb - ta); const s = ccw ? pa : pb, e2 = ccw ? pb : pa; const t0 = par(s); const sweep = wrap(par(e2) - t0) || TAU;
          const pl = []; for (let i = 0; i <= 64; i++) { const t = t0 + sweep * i / 64; pl.push(add(c, add(mul(u, A * Math.cos(t)), mul(perp(u), B * Math.sin(t))))); }
          return { kind: 'poly', pl, earc: { ...el, s, e: e2 } };
        }
      }
      const [s0, cnt] = bv.header.edge_ranges[hit.index] || [0, 0]; const P = bv.arrays.edge_positions; const pl = [];
      for (let k = s0; k < s0 + cnt; k++) { if (k === s0) pl.push(this.toLocal([P[k * 6], P[k * 6 + 1], P[k * 6 + 2]])); pl.push(this.toLocal([P[k * 6 + 3], P[k * 6 + 4], P[k * 6 + 5]])); }
      return pl.length > 1 ? { kind: 'poly', pl } : null;
    }
    const sv = vp.sketchViews.get(hit.sketch); const E2 = sv?.sk.entities; const e = E2?.[hit.id]; if (!e) return null;
    const T = (q) => this.toLocal(vp.planeToWorld(sv.sk.plane, q[0], q[1]).toArray()); const P2 = (id) => [E2[id].x, E2[id].y];
    if (e.type === 'point') return { kind: 'point', p: T(P2(hit.id)) };
    if (e.type === 'line') { const a = T(P2(e.a)), b = T(P2(e.b)); return dist(a, b) < 1e-6 ? { kind: 'point', p: a } : { kind: 'line', a, b }; }
    const flat = Math.abs(dot3(sv.sk.plane.normal, n)) > 0.9999;
    if (e.type === 'circle' && flat) return { kind: 'circ', c: T(P2(e.c)), r: e.r, a0: 0, sweep: TAU, full: true, ccw: true };
    if (e.type === 'arc' && flat) {
      const c0 = P2(e.c), a0 = P2(e.a), b0 = P2(e.b); const r = dist(c0, a0); const s0 = ang(c0, a0); const sw = wrap(ang(c0, b0) - s0) || TAU;
      return arcShape(T(c0), r, T(a0), T(b0), T(add(c0, mul([Math.cos(s0 + sw / 2), Math.sin(s0 + sw / 2)], r))));
    }
    let pl = sv.sk.polylines?.[hit.id];
    if (!pl && (e.type === 'circle' || e.type === 'arc')) { const c0 = P2(e.c); const r = e.type === 'circle' ? e.r : dist(c0, P2(e.a)); const s0 = e.type === 'circle' ? 0 : ang(c0, P2(e.a)); const sw = e.type === 'circle' ? TAU : wrap(ang(c0, P2(e.b)) - s0) || TAU; pl = []; for (let i = 0; i <= 64; i++) pl.push(add(c0, mul([Math.cos(s0 + sw * i / 64), Math.sin(s0 + sw * i / 64)], r))); }
    return pl?.length > 1 ? { kind: 'poly', pl: pl.map(T) } : null;
  }

  /** Hovering an outside edge wakes its centre (circles, arcs) or its midpoint (straight edges) as a snap target. */
  wakeExt(hit, sh) {
    let uv = null, at = null;
    if (sh.kind === 'circ') { uv = sh.c; at = 'center'; } else if (sh.kind === 'line') { uv = lerp(sh.a, sh.b, 0.5); at = 'mid'; } else if (sh.kind === 'ellipse') { uv = sh.c; at = 'center'; }
    if (!uv) return;
    if (Object.values(this.E).some((e) => e.type === 'point' && !e.hidden && dist([e.x, e.y], uv) < 1e-6)) return;       // already a sketch point there
    const key = Sketcher.extKey(hit) + '@' + at;
    this.extPts = [{ key, uv, at, ext: { hit, at } }, ...this.extPts.filter((w) => w.key !== key && dist(w.uv, uv) > 1e-6)].slice(0, 8);
  }

  /** Remember what the cursor would snap to: highlight the target geometry and show the constraint symbols by the cursor. */
  noteSnap(s) {
    const key = s ? (s.hl || []).join(',') + '|' + Sketcher.extKey(s.ext?.hit || s.extHl) : '';
    if (key !== this._snapKey) {
      this._snapKey = key;
      if (this.group && this.col) { this.buildPoints(); this.buildHighlight(); }
      if (this.active || s) this.app.viewport.setExternalHover?.(s?.ext?.hit || s?.extHl || null);
    }
    const host = this.snapTags; if (!host) return;
    const tags = s?.tags?.length && s.kind !== undefined ? s.tags : [];
    const tk = tags.join(',');
    if (tk !== host.dataset.k) { host.dataset.k = tk; host.innerHTML = tags.map((t) => `<span class="sk-glyph inf" title="${esc(CONSTRAINTS[t]?.label || t)}">${CONSTRAINTS[t]?.glyph || esc(t)}</span>`).join(''); }
    host.hidden = !tags.length;
    if (tags.length && this.M) { const q = this.toScreen([s.u, s.v]); host.style.left = (q[0] + 14).toFixed(1) + 'px'; host.style.top = (q[1] - 30).toFixed(1) + 'px'; }
  }

  /** Where a click at screen point p should land, with the constraints that the inference implies.
   *  ctx: {from: [u, v] previous point (horizontal / vertical), exclude: Set of ids, refs: [{type, dir, id}] direction hints,
   *        line: true while drawing a straight segment from `from` (parallel / tangent inference), tanFrom: [u, v] centre of the
   *        circle being drawn (tangent to a line / circle), drag: true while dragging existing geometry (constraints instead
   *        of shared points, no alignment guides)}
   *  -> {u, v, kind: 'point'|'mid'|'int'|'curve'|'quad'|'tan'|'centre'|null, share: existing point id,
   *      cons: [constraint templates: '$' = the new point, '@' = the outside geometry in `ext`], ext: {hit, at} geometry of
   *      the model / another sketch to project first, axis: 'h'|'v' (the segment from `from` is horizontal / vertical),
   *      rel: {type, id} relation of the new segment, tan: curve id the new circle is tangent to, guides, tags, hl: ids to highlight} */
  snapAt(p, ev, ctx = {}) {
    if (!this.M) this.updateMap();
    const raw = this.toPlane(p.x, p.y);
    const s = { u: raw[0], v: raw[1], kind: null, share: null, cons: [], guides: [], tags: [], axis: null, rel: null, hl: [] };
    if (ev?.shiftKey) return s;
    const ex = ctx.exclude;
    const pxd = (q) => { const t = this.toScreen(q); return Math.hypot(t[0] - p.x, t[1] - p.y); };
    const land = (q, kind) => { s.u = q[0]; s.v = q[1]; s.kind = kind; };
    // ---- 1. points of this sketch and the origin
    const hp = this.hitTest(p, { noCurves: true, exclude: ex });
    if (hp) {
      land(this.pt(hp.id), 'point'); s.pid = hp.id; s.hl.push(hp.id); s.tags.push('coincident');
      if (IMPLICIT[hp.id] || ctx.drag || this.E[hp.id].fixed) s.cons.push({ type: 'coincident', a: '$', b: hp.id }); else s.share = hp.id;
      this.wake(hp.id);
      return s;
    }
    // ---- 2. outside geometry: centres / midpoints woken earlier, then corners of the model and points of other sketches
    for (const w of this.extPts) {
      if (pxd(w.uv) > SNAP_PT) continue;
      land(w.uv, w.at === 'mid' ? 'mid' : 'centre'); s.ext = w.ext; s.cons.push({ type: 'coincident', a: '$', b: '@' }); s.tags.push(w.at === 'mid' ? 'midpoint' : 'coincident');
      return s;
    }
    let ext = null;
    if (!ctx.noExt && this.hasExternal()) {
      const hit = this.extPick(p); const sh = hit ? this.extShape(hit) : null;
      if (sh) ext = { hit, sh };
      if (sh?.kind === 'point' && pxd(sh.p) <= SNAP_PT) {
        // (a hole's centre and the corner on its rim can both be in reach: the nearer one wins)
        const m = this.app.viewport.bodies.size ? this.modelPointNear(pxd, SNAP_PT - 3) : null;
        if (m && m.d < pxd(sh.p) - 1) { land(m.m.uv, m.m.kind); s.ext = m.m.ext; } else { land(sh.p, 'point'); s.ext = { hit }; }
        s.cons.push({ type: 'coincident', a: '$', b: '@' }); s.tags.push('coincident'); return s;
      }
    }
    // ---- 3. midpoints of lines and arcs, crossings of two curves
    const near = []; const reach = this.px(SNAP_PT + 2);
    for (const [id, e] of Object.entries(this.E)) { if (e.type === 'point' || ex?.has(id)) continue; const n = this.curveNear(id, raw, e); if (n.d <= reach) near.push({ id, e, n }); }
    let best = null;
    for (const { id, e } of near) {
      let m = null;
      if (e.type === 'line') m = lerp(this.pt(e.a), this.pt(e.b), 0.5);
      else if (e.type === 'arc') { const A = this.arcOf(e); m = add(A.c, mul([Math.cos(A.a0 + A.sweep / 2), Math.sin(A.a0 + A.sweep / 2)], A.r)); }
      const d = m ? pxd(m) : Infinity;
      if (d <= SNAP_MID && (!best || d < best.d)) best = { d, q: m, kind: 'mid', cons: [{ type: 'midpoint', a: '$', b: id }], hl: [id], tags: ['midpoint'] };
    }
    for (let i = 0; i < near.length; i++) for (let j = i + 1; j < near.length; j++) {
      const A = near[i], B = near[j]; const sa = this.shape(A.id), sb = this.shape(B.id); if (!sa || !sb) continue;
      for (const q of this.shapeCross(sa, sb)) {
        const d = pxd(q); if (d > SNAP_PT || (best && d >= best.d - (best.kind === 'mid' ? 2 : 0))) continue;
        const cons = [A, B].filter((x) => this.canHold(x.id)).map((x) => ({ type: 'coincident', a: '$', b: x.id }));
        best = { d, q, kind: 'int', cons, hl: [A.id, B.id], tags: cons.length ? ['coincident'] : [] };
      }
    }
    if (best) { land(best.q, best.kind); s.cons.push(...best.cons); s.hl.push(...best.hl); s.tags.push(...best.tags); return s; }
    // ---- 3b. corners and circle centres of the model that were not hovered or are hidden behind a face
    const model = !ctx.noExt && this.app.viewport.bodies.size > 0;
    if (model) {
      const m = this.modelPointNear(pxd, SNAP_PT - 3);
      if (m) { land(m.m.uv, m.m.kind); s.ext = m.m.ext; s.cons.push({ type: 'coincident', a: '$', b: '@' }); s.tags.push('coincident'); return s; }
    }
    // ---- 4. alignment: horizontal / vertical from the previous point, in line with the origin and with points touched before
    const tol = this.px(SNAP_AXIS);
    let lu = null, lv = null;                 // locks on u (vertical alignment) and v (horizontal alignment)
    if (ctx.from && !ctx.drag) {
      const du = Math.abs(raw[0] - ctx.from[0]), dv = Math.abs(raw[1] - ctx.from[1]);
      if (du < tol && dv > 2 * tol) lu = { val: ctx.from[0], src: null }; else if (dv < tol && du > 2 * tol) lv = { val: ctx.from[1], src: null };
    }
    // ---- 5. on a curve of this sketch, else on an edge of the model / a curve of another sketch
    const hc = this.hitTest(p, { noPoints: true, exclude: ex });
    let cv = null;                             // {id | ext, sh, q}
    if (hc) { const sh = this.inferShape(hc.id); cv = { id: hc.id, sh: sh && sh.kind !== 'poly' ? sh : null, q: hc.pt, e: this.ent(hc.id) }; }
    else if (ext && ext.sh.kind !== 'point') { const n = this.nearShape(ext.sh, raw); if (n.d * this.pxmm <= SNAP_CURVE + 1) cv = { ext, sh: ext.sh.kind === 'poly' || ext.sh.kind === 'ellipse' ? null : ext.sh, q: n.pt, loose: ext.sh.kind === 'poly' && !ext.sh.earc }; }
    if (!cv && model) { const he = this.modelEdgeNear(raw); if (he) { ext = { hit: he.hit, sh: he.sh }; cv = { ext, sh: he.sh, q: he.q }; } }        // an edge behind a face
    if (cv?.id) { const e = cv.e; if ((e.type === 'circle' || e.type === 'arc' || e.type === 'ellipse' || e.type === 'earc') && !ex?.has(e.c)) this.wake(e.c); if (e.type === 'line') { this.wakeLine(cv.id); } }
    if (cv?.ext) this.wakeExt(cv.ext.hit, cv.ext.sh);
    for (const id of ['O', ...(ctx.drag ? [] : this.woken)]) {
      if (ex?.has(id) || !this.ent(id)) continue;
      const q = this.pt(id); if (dist(q, raw) < 3 * tol) continue;
      if (!lu && Math.abs(raw[0] - q[0]) < tol) lu = { val: q[0], src: id };
      if (!lv && Math.abs(raw[1] - q[1]) < tol) lv = { val: q[1], src: id };
    }
    if (cv) {
      let q = cv.q; const sh = cv.sh; let special = null;
      // a line that arrives tangent to a circle / arc; a circle that just touches a line or another circle
      if (sh?.kind === 'circ' && ctx.line && ctx.from) {
        const d = dist(ctx.from, sh.c);
        if (d > sh.r * 1.0001) {
          const base = ang(sh.c, ctx.from), phi = Math.acos(sh.r / d);
          for (const a of [base + phi, base - phi]) { const T = add(sh.c, mul([Math.cos(a), Math.sin(a)], sh.r)); if (pxd(T) <= SNAP_PT && (sh.full || this.within(sh, wrap(a - sh.a0), 1e-6))) special = { q: T, rel: 'tangent' }; }
        }
      }
      if (sh && ctx.tanFrom) {
        let T = null;
        if (sh.kind === 'line') { T = foot(ctx.tanFrom, sh.a, sh.b); const t = this.paramOn(sh, T); if (!sh.inf && (t < 0 || t > 1)) T = null; }
        else if (dist(sh.c, ctx.tanFrom) > 1e-9) { const u = unit(sub(ctx.tanFrom, sh.c)); T = [add(sh.c, mul(u, sh.r)), sub(sh.c, mul(u, sh.r))].sort((x, y) => pxd(x) - pxd(y))[0]; }
        if (T && pxd(T) <= SNAP_PT) special = { q: T, tan: true };
      }
      if (special) { q = special.q; lu = lv = null; }
      else if ((lu || lv) && !(lu && lv) && sh) {        // where the alignment line crosses the curve
        const a = lu ? [lu.val, raw[1] - 1] : [raw[0] - 1, lv.val], b = lu ? [lu.val, raw[1] + 1] : [raw[0] + 1, lv.val];
        let cands = [];
        if (sh.kind === 'line') { const x = lineLine(a, b, sh.a, sh.b); if (x) cands = [x.pt]; }
        else cands = lineCircle(a, b, sh.c, sh.r).map((t) => lerp(a, b, t));
        cands = cands.filter((c) => dist(c, raw) < this.px(SNAP_PT + 4)).sort((x, y) => dist(x, raw) - dist(y, raw));
        if (cands.length) q = cands[0]; else { lu = lv = null; }
      } else if (lu || lv) { lu = lv = null; }
      land(q, 'curve');
      if (cv.id) { s.cid = cv.id; s.hl.push(cv.id); if (this.canHold(cv.id)) { s.cons.push({ type: 'coincident', a: '$', b: cv.id }); s.tags.push('coincident'); } }
      else if (!cv.loose) { s.ext = { hit: cv.ext.hit }; s.cons.push({ type: 'coincident', a: '$', b: '@' }); s.tags.push('coincident'); }
      else s.extHl = cv.ext.hit;                 // an edge that cannot be brought into the sketch: land on it, no constraint
      if (special?.rel) { s.kind = 'tan'; s.rel = { type: 'tangent', id: cv.id || '@' }; s.tags.push('tangent'); }
      if (special?.tan) { s.kind = 'tan'; s.tan = cv.id || '@'; s.tags = ['tangent']; s.cons = s.cons.filter((c) => !(c.type === 'coincident' && (c.b === cv.id || c.b === '@'))); }
      const centre = cv.id ? cv.e.c : null;
      if (centre && ((lu && lu.src === centre) || (lv && lv.src === centre))) s.kind = 'quad';
    }
    if (lu) { if (!cv) s.u = lu.val; if (lu.src) { s.cons.push({ type: 'vertical', a: '$', b: lu.src }); s.guides.push([this.pt(lu.src), [s.u, s.v]]); s.tags.push('vertical'); } else { s.axis = 'v'; s.tags.push('vertical'); s.guides.push([ctx.from, [s.u, s.v]]); } }
    if (lv) { if (!cv) s.v = lv.val; if (lv.src) { s.cons.push({ type: 'horizontal', a: '$', b: lv.src }); s.guides.push([this.pt(lv.src), [s.u, s.v]]); s.tags.push('horizontal'); } else { s.axis = 'h'; s.tags.push('horizontal'); s.guides.push([ctx.from, [s.u, s.v]]); } }
    if (lu && lv && !cv) { s.guides = s.guides.map(([a]) => [a, [s.u, s.v]]); }
    if ((lu || lv) && !s.kind) s.kind = 'align';
    // ---- 6. direction of the new segment: perpendicular / tangent where it starts, parallel or perpendicular to lines touched before
    if (!s.axis && !cv && !lu && !lv && ctx.from && !ctx.drag) {
      const refs = [...(ctx.refs || [])];
      if (ctx.line) for (const id of this.wokenLines) {
        const e = this.E[id]; if (e?.type !== 'line' || ex?.has(id) || refs.some((r) => r.id === id)) continue;
        const d = sub(this.pt(e.b), this.pt(e.a)); if (len(d) < 1e-9) continue;
        refs.push({ type: 'parallel', dir: unit(d), id }, { type: 'perpendicular', dir: perp(unit(d)), id });
      }
      for (const r of refs) {
        const f = foot(raw, ctx.from, add(ctx.from, r.dir));
        if (dist(f, raw) < tol && dist(f, ctx.from) > 3 * tol) { land(f, 'align'); s.rel = { type: r.type, id: r.id }; s.tags.push(r.type); s.guides.push([ctx.from, f]); if (this.ent(r.id)) s.hl.push(r.id); break; }
      }
    }
    return s;
  }

  /** Can a point be constrained onto this curve? (not onto splines) */
  canHold(id) { const t = this.ent(id)?.type; return t === 'line' || t === 'circle' || t === 'arc' || t === 'ellipse' || t === 'earc'; }

  /** Turn a snap into a point id (inside apply): the existing point it landed on, or a new one with its constraints. */
  pointFor(s) {
    if (s.share && this.E[s.share]) return s.share;
    const id = this.addPoint(s.u, s.v);
    this.snapCons(s, id);
    return id;
  }

  /** Add the constraints a snap implies for point id (projecting outside geometry into the sketch first). Returns how many. */
  snapCons(s, id) {
    let n = 0;
    if (s.ext && s.extId === undefined) s.extId = this.projectExt(s.ext);
    for (const c of s.cons || []) {
      const k = { ...c };
      for (const f of ['a', 'b']) { if (k[f] === '$') k[f] = id; else if (k[f] === '@') k[f] = s.extId; }
      if (!k.a || (c.b !== undefined && !k.b) || k.a === k.b) continue;
      if (!this.ent(k.a) || (k.b !== undefined && !this.ent(k.b))) continue;
      if (this.C.some((x) => x.type === k.type && ((x.a === k.a && x.b === k.b) || (x.a === k.b && x.b === k.a)))) continue;
      const cid = this.addCon(k); this.inferSink?.push(cid); n++;
    }
    return n;
  }

  /** The id a snap's `rel` / `tan` refers to once its outside geometry is in the sketch. */
  snapRef(s, id) { if (id !== '@') return id; if (s.ext && s.extId === undefined) s.extId = this.projectExt(s.ext); return s.extId || null; }

  // ------------------------------------------------------------------------------------------ pointer events
  onDown(e, p) {
    if (e.button !== 0 || this.closing) return false;
    closeMenus();
    this.cur = p; this.down = { x: p.x, y: p.y, moved: false };
    if (this.editor) this.closeEditor(true);
    if (this.typed) this.closeTyped();
    const h = this['down_' + this.tool]; if (h) h.call(this, e, p);
    return true;
  }

  onMove(e, p) {
    this.cur = p; this.curEv = e;
    if (this.down && !this.down.moved && Math.hypot(p.x - this.down.x, p.y - this.down.y) > 5) this.down.moved = true;
    const h = this['move_' + this.tool]; if (h) h.call(this, e, p);
    return this.tool !== 'use';              // "use" lets the viewport highlight the model edge under the cursor
  }

  onUp(e, p) {
    const d = this.down; this.down = null;
    const h = this['up_' + this.tool];
    if (h) h.call(this, e, p, d);
    else if (d?.moved && this.ts.stage && Math.hypot(p.x - d.x, p.y - d.y) > 8) this['down_' + this.tool]?.call(this, e, p);   // press-drag-release draws too
  }

  onDbl(e, p) { const h = this['dbl_' + this.tool]; if (h) h.call(this, e, p); return true; }

  /** Abandon whatever the tool is in the middle of. Returns true if there was something. */
  cancelOp(switching) {
    const ts = this.ts || {}; let had = false;
    if (this.tool === 'spline' && ts.pts?.length >= 2) { this.commitSpline(); had = true; }
    else if (this.tool === 'bezier' && ts.pts?.length >= 2) { this.commitBezier(); had = true; }
    else if (ts.stage || ts.picks?.length || ts.pts?.length || ts.first) had = true;
    if (this.tool === 'select' && ts.drag) return false;
    if (!switching && ['lpattern', 'cpattern', 'transform'].includes(this.tool)) return false;       // Esc leaves these tools
    const keep = this.tool === 'constrain' ? { type: ts.type } : (this.tool === 'mirror' || this.tool === 'offset') && !switching && !had ? { items: ts.items } : {};
    this.ts = keep; this.snapNow = null; this.pvLabel?.remove(); this.pvLabel = null;
    if (this.preview) this.setPreview(null);
    this.showReadout(null);
    if (had) { this.buildHighlight(); this.redraw(); }
    return had;
  }

  /** Enter: finish what the tool is doing. Returns true if it was doing something. */
  finishOp() {
    const ts = this.ts || {};
    if (this.tool === 'lpattern' || this.tool === 'cpattern' || this.tool === 'transform') { this.applyPanelTool(); return true; }
    if ((this.tool === 'spline' || this.tool === 'bezier') && ts.pts?.length) { this.cancelOp(); return true; }
    if (ts.stage || ts.picks?.length) { this.cancelOp(); return true; }
    return false;
  }

  escape() {
    if (this.closeTyped()) return;
    if (document.querySelector('.menu')) { closeMenus(); return; }
    if (this.patEdit) { this.patEdit = null; this.buildOptions(); this.redraw(); return; }
    if (this.cancelOp()) return;
    if (this.tool !== 'select') { this.setTool('select'); return; }
    this.clearSelection();
  }

  // ------------------------------------------------------------------------------------------ keyboard
  /** The command id of a key event: the application's (editable) shortcut table when it has one, else SKETCH_SHORTCUTS. */
  shortcut(e) {
    return this.app.keys?.lookup(e, 'sketch') ?? (() => { const c = comboOf(e); return (c && SKETCH_SHORTCUTS.find((s) => s.key === c)?.id) || null; })();
  }

  /** The key shown in tooltips and menus for a command ('tool:line', 'con:equal', 'delete' ... = its id without 'sketch.'). */
  keyLabel(cmd) {
    const id = 'sketch.' + cmd.replace(':', '.'); const K = this.app.keys;
    if (K?.cmds?.some((c) => c.id === id) && K.keyOf) return K.keyOf(id) || '';
    return SKETCH_SHORTCUTS.find((s) => s.id === id)?.key ?? '';
  }

  /** Run a command of SKETCH_SHORTCUTS.  Returns false for an id it does not know. */
  run(id, e) {
    const cmd = String(id).replace(/^sketch\./, '').replace(/\.alt$/, '');
    if (cmd.startsWith('tool.')) { if (!TOOLS[cmd.slice(5)]) return false; this.setTool(cmd.slice(5)); return true; }
    if (cmd.startsWith('con.')) { if (!CONSTRAINTS[cmd.slice(4)]) return false; this.constrain(cmd.slice(4)); return true; }
    if (cmd.startsWith('nudge.')) {
      const k = cmd.slice(6); const big = k.startsWith('big'); const dir = { left: [-1, 0], right: [1, 0], up: [0, 1], down: [0, -1] }[big ? k.slice(3) : k]; if (!dir) return false;
      if (!this.nudge(mul(dir, NUDGE_MM[this.unitName()] * (big ? 10 : 1)))) return false;
      e?.preventDefault(); return true;
    }
    switch (cmd) {
      case 'escape': this.escape(); return true;
      case 'finish':                      // finish the sketch, but never as the echo of an Enter that just closed a value box
        if (this.finishOp() || performance.now() - (this.enterGuard || 0) < 600 || e?.repeat) return true;
        this.finish(); return true;
      case 'delete': this.deleteSelected(); return true;
      case 'construction': this.toggleConstruction(); return true;
      case 'zoomfit': this.lookNormal(true, true, true); return true;
      case 'normal': this.lookNormal(false); return true;
      case 'glyphs': this.toggleGlyphs(); return true;
      case 'selectall': { e?.preventDefault(); const F = this.filter || { points: true, curves: true, cons: true };
        for (const [k, en] of Object.entries(this.E)) if (en.type === 'point' ? F.points && !en.hidden : F.curves) this.selE.add(k);
        if (F.cons && !F.points && !F.curves) for (const c of this.C) this.selC.add(c.id);
        this.selectionChanged(); return true; }
      case 'copy': if (this.copySelection()) e?.preventDefault(); return true;
      case 'cut': if (this.copySelection()) { e?.preventDefault(); this.deleteSelected(); } return true;
      case 'paste': e?.preventDefault(); this.paste(); return true;
      default: return false;
    }
  }

  /** A key was pressed while the sketch is open (from main.js).  True = it was the sketch editor's. */
  key(e, typing) {
    if (!this.active || typing) return false;
    const k = e.key; const mod = e.ctrlKey || e.metaKey || e.altKey;
    if (!mod && (/^[0-9.\-]$/.test(k) || k === '#') && this.canType()) { e.preventDefault(); this.openTyped(k); return true; }      // a value typed while drawing
    const id = this.shortcut(e);
    return !!id && this.run(id, e);       // anything else is the application's (search, shortcuts dialog, undo ...)
  }

  contextMenu(hit, e) {
    const r = this.app.viewport.canvas.getBoundingClientRect(); const p = { x: e.clientX - r.left, y: e.clientY - r.top };
    const h = this.hitTest(p); const items = [];
    if (h && !this.selE.has(h.id)) this.select(h.id, false);
    const ids = [...this.selE];
    if (ids.length) {
      const curves = ids.filter((id) => this.isCurve(id) && this.E[id]);
      items.push({ head: ids.length === 1 ? this.describe(ids[0]) : `${ids.length} selected` });
      for (const t of Object.keys(CONSTRAINTS)) if (this.conFor(t, ids)) items.push({ label: CONSTRAINTS[t].label, icon: t, key: this.keyLabel('con:' + t), fn: () => this.constrain(t) });
      if (curves.length) items.push({ label: curves.every((id) => this.E[id].construction) ? 'Make solid geometry' : 'Make construction', icon: 'construction', key: this.keyLabel('construction'), fn: () => this.toggleConstruction() });
      if (ids.length === 1 && this.E[ids[0]]) {
        const one = ids[0], en = this.E[one]; const sp = en.type === 'point' ? this.splineAt(one) : null; const uv = this.toPlane(p.x, p.y);
        if (sp) items.push(sp.has ? { label: 'Remove the tangent handle', icon: 'spline', fn: () => this.apply(() => { this.removeHandle(sp.sid, sp.pid); }, { force: true }) }
          : { label: 'Add a tangent handle', icon: 'spline', fn: () => this.apply(() => (this.addHandle(sp.sid, sp.pid) ? undefined : false)) });
        if (en.type !== 'point' && this.endsOf(en).length && this.chainOf(one).length > 1) items.push({ label: 'Select the whole chain', icon: 'line', fn: () => { for (const c of this.chainOf(one)) this.selE.add(c); this.selectionChanged(); } });
        const plan = en.type !== 'point' ? this.splitPlan(one, uv) : null;
        if (plan) items.push({ label: 'Split here', icon: 'split', key: this.keyLabel('tool:split'), fn: () => this.draw((infer) => this.doSplit(plan, infer)) });
      }
      if (ids.some((id) => this.E[id])) {
        items.push('-', { label: 'Copy', icon: 'copy', key: this.keyLabel('copy'), fn: () => this.copySelection() },
          { label: 'Transform…', icon: 'transform', key: this.keyLabel('tool:transform'), fn: () => this.setTool('transform') },
          { label: 'Linear pattern…', icon: 'sklpattern', key: this.keyLabel('tool:lpattern'), fn: () => this.setTool('lpattern') },
          { label: 'Circular pattern…', icon: 'skcpattern', key: this.keyLabel('tool:cpattern'), fn: () => this.setTool('cpattern') },
          { label: 'Delete', icon: 'delete', danger: true, key: this.keyLabel('delete'), fn: () => this.deleteSelected() });
      }
      items.push('-');
    }
    if (this.clip) items.push({ label: 'Paste here', icon: 'paste', key: this.keyLabel('paste'), fn: () => { this.cur = p; this.paste(); } }, '-');
    items.push({ label: 'Finish sketch', icon: 'check', key: this.keyLabel('finish'), fn: () => this.finish() }, { label: 'Cancel sketch', icon: 'x', fn: () => this.cancel() }, '-',
      { label: 'View normal to the sketch', icon: 'plane', key: this.keyLabel('normal'), fn: () => this.lookNormal(false) }, { label: 'Zoom to the sketch', icon: 'fit', key: this.keyLabel('zoomfit'), fn: () => this.lookNormal(true, true, true) },
      { label: this.showGlyphs ? 'Hide constraint glyphs' : 'Show constraint glyphs', icon: 'eye', key: this.keyLabel('glyphs'), fn: () => this.toggleGlyphs() });
    menu({ x: e.clientX, y: e.clientY }, items);
  }

  describe(id) {
    const e = this.ent(id); if (!e) return id;
    const n = TYPE_NAME[e.type] || e.type;
    return id === 'O' ? 'Origin' : id === 'X' ? 'X axis' : id === 'Y' ? 'Y axis' : `${e.ref ? 'Projected ' + n.toLowerCase() : e.construction ? 'Construction ' + n.toLowerCase() : n} ${id}`;
  }

  // ------------------------------------------------------------------------------------------ select tool: click, drag, box
  down_select(e, p) { this.ts = { hit: this.hitTest(p), start: p, add: e.shiftKey || e.ctrlKey || e.metaKey }; }

  move_select(e, p) {
    const ts = this.ts;
    if (!this.down) {
      const h = this.hitTest(p); this.setHover(h ? { kind: 'ent', id: h.id } : null);
      this.app.viewport.canvas.style.cursor = h ? (this.isFixedEnt(h.id) ? 'pointer' : 'move') : 'default';
      return;
    }
    if (!this.down.moved) return;
    if (ts.hit && !ts.drag && !ts.noDrag) this.startDrag(ts.hit.id, ts.start);
    if (ts.drag) this.dragTo(ts.drag, e, p);
    else { ts.box = { x0: ts.start.x, y0: ts.start.y, x1: p.x, y1: p.y }; this.redraw(); }
  }

  up_select(e, p) {
    const ts = this.ts; this.ts = {};
    if (ts.drag) this.endDrag(ts.drag);
    else if (ts.box) { this.boxSelect(ts.box, ts.add); this.redraw(); }
    else if (ts.hit) this.select(ts.hit.id, ts.add);
    else if (!ts.add) this.clearSelection();
  }

  startDrag(id, startPx) {
    const e = this.E[id]; const ts = this.ts;
    if (!e || this.isFixedEnt(id)) { ts.noDrag = true; ts.hit = null; return; }
    const d = { id, uv0: this.toPlane(startPx.x, startPx.y), before: this.snap(), busy: false, want: null, base: {}, done: null, snap: null };
    const free = (ids) => { for (const x of ids) { const en = this.E[x]; if (!en) continue; for (const pid of en.type === 'point' ? [x] : this.pointsOf(en)) if (this.E[pid] && !this.E[pid].fixed) d.base[pid] = this.pt(pid); } };
    if (this.selE.has(id) && this.selE.size > 1) { d.mode = 'points'; free([...this.selE]); }        // a selection moves together
    else if (e.type === 'point') {
      d.mode = 'point'; d.base[id] = [e.x, e.y];
      // never snap a point to itself: its own curves, their other points, and whatever it is already tied to
      const ex = d.exclude = new Set([id]);
      for (const cid of this.curvesAt(id)) { ex.add(cid); for (const q of this.pointsOf(this.E[cid])) ex.add(q); }
      for (const c of this.C) if (['coincident', 'pointonline', 'midpoint', 'concentric', 'symmetric'].includes(c.type) && this.refsOf(c).includes(id)) this.refsOf(c).forEach((r) => ex.add(r));
    } else if (e.type === 'circle') d.mode = 'circle';
    else if (e.type === 'arc' && !this.E[e.c].fixed) d.mode = 'arc';             // dragging the arc itself changes its radius, the ends stay
    else if (e.type === 'conic') { d.mode = 'rho'; d.rho0 = e.rho ?? 0.5; }
    else { d.mode = 'points'; free([id]); }
    if (d.mode === 'points' && !Object.keys(d.base).length) { ts.noDrag = true; ts.hit = null; return; }
    if (d.mode === 'points') {
      // a whole curve or a selection snaps by its points (the first few): never to itself or to what it is tied to already
      const moved = new Set(Object.keys(d.base)); const ex = d.excludeAll = new Set(moved);
      for (const [cid, en] of Object.entries(this.E)) if (en.type !== 'point' && this.pointsOf(en).some((q) => moved.has(q))) { ex.add(cid); for (const q of this.pointsOf(en)) ex.add(q); }
      for (const c of this.C) if (this.refsOf(c).some((r) => ex.has(r))) this.refsOf(c).forEach((r) => ex.add(r));
      const ends = new Set(); for (const x of this.selE.has(id) && this.selE.size > 1 ? this.selE : [id]) { const en = this.E[x]; if (!en) continue; for (const q of en.type === 'point' ? [x] : (this.endsOf(en).length ? this.endsOf(en) : this.pointsOf(en))) if (moved.has(q)) ends.add(q); }
      d.keys = [...ends].slice(0, 8);
    }
    ts.drag = d; this.dragging = true; this.buildRegions();
  }

  /** The cursor moved during a drag: where the dragged thing should go, with the inference a release there would apply. */
  dragTo(d, e, p) {
    const uv = this.toPlane(p.x, p.y); let s = null;
    if (d.mode === 'rho') {             // a conic's fullness: where the cursor is between the chord and the control point
      const en = this.E[d.id]; const A = this.pt(en.a), B = this.pt(en.b), Q = this.pt(en.p); const M = lerp(A, B, 0.5); const v = sub(Q, M);
      en.rho = round(Math.min(0.98, Math.max(0.02, dot(sub(uv, M), v) / (dot(v, v) || 1e-12))), 4);
      this.showReadout(`ρ ${fmt(en.rho, 3)}`, p); this.rebuild(); return;
    }
    if (d.mode === 'point') { s = this.snapAt(p, e, { exclude: d.exclude, drag: true }); if (!s.kind) s = null; }
    else if (d.mode === 'circle' && !e.shiftKey) s = this.rimSnap(d.id, p);
    else if (d.mode === 'points' && !e.shiftKey && d.keys?.length) s = this.groupSnap(d, e, uv);
    d.snap = s; this.snapNow = s;
    d.want = s ? (d.mode === 'points' ? { uv: add(d.uv0, sub([s.u, s.v], d.base[s.for])) } : { uv: [s.u, s.v], abs: true }) : { uv };
    if (!d.busy) this.dragPump(d);
    this.redraw();
  }

  /** Dragging the rim of circle cid: through a point, or tangent to a line / circle, when the cursor is close to one. */
  rimSnap(cid, p) {
    const e = this.E[cid]; const c = this.pt(e.c); const ex = new Set([cid, e.c]);
    for (const k of this.C) if ((k.type === 'coincident' || k.type === 'tangent' || k.type === 'pointonline') && this.refsOf(k).includes(cid)) this.refsOf(k).forEach((r) => ex.add(r));
    const pxd = (q) => { const t = this.toScreen(q); return Math.hypot(t[0] - p.x, t[1] - p.y); };
    const hp = this.hitTest(p, { noCurves: true, exclude: ex });
    if (hp && dist(this.pt(hp.id), c) > 1e-9) { const q = this.pt(hp.id); return { u: q[0], v: q[1], kind: 'point', cons: [{ type: 'coincident', a: hp.id, b: cid }], tags: ['coincident'], hl: [hp.id], guides: [] }; }
    const hc = this.hitTest(p, { noPoints: true, noAxes: true, exclude: ex, only: (en) => en.type === 'line' || en.type === 'circle' || en.type === 'arc' });
    const sh = hc ? this.shape(hc.id) : null; let T = null;
    if (sh?.kind === 'line') { T = foot(c, sh.a, sh.b); const t = this.paramOn(sh, T); if (t < 0 || t > 1) T = null; }
    else if (sh?.kind === 'circ' && dist(sh.c, c) > 1e-9) { const u = unit(sub(c, sh.c)); T = [add(sh.c, mul(u, sh.r)), sub(sh.c, mul(u, sh.r))].sort((x, y) => pxd(x) - pxd(y))[0]; }
    if (T && pxd(T) <= SNAP_PT) return { u: T[0], v: T[1], kind: 'tan', cons: [{ type: 'tangent', a: hc.id, b: cid }], tags: ['tangent'], hl: [hc.id], guides: [] };
    return null;
  }

  /** Solve for the newest cursor position; one request in flight, results applied in order. */
  async dragPump(d) {
    d.busy = true;
    try {
      while (d.want) {
        const w = d.want; d.want = null; const uv = w.uv; const delta = sub(uv, d.uv0); let drag;
        if (d.mode === 'point') drag = { point: d.id, to: w.abs ? uv : add(d.base[d.id], delta) };
        else if (d.mode === 'circle') drag = { circle: d.id, r: Math.max(dist(uv, this.pt(this.E[d.id].c)), this.px(1)) };
        else if (d.mode === 'arc') {       // the arc through its two ends and the cursor: only its centre is asked to move
          const en = this.E[d.id]; const c = circumcentre(this.pt(en.a), this.pt(en.b), uv);
          if (!c || dist(c, uv) > 1e5 * (this.px(1) + dist(this.pt(en.a), this.pt(en.b)))) continue;
          drag = { points: { [en.c]: c } };
        }
        else drag = { points: Object.fromEntries(Object.entries(d.base).map(([k, b]) => [k, add(b, delta)])) };
        const r = await this.solve({ drag, analyse: false });
        if (!this.active) return;
        if (r && !r.error && r.ok && !r.rejected) { this.E = r.entities; this.takeCurves(r); this.rebuild(); }
      }
    } finally { d.busy = false; d.done?.(); }
  }

  endDrag(d) {
    const s = d.snap; this.snapNow = null;
    this.queue(async () => {
      if (d.busy) await new Promise((res) => { d.done = res; });
      this.dragging = false;
      const r = await this.solve();
      if (r && !r.error && (r.ok || !this.info.ok)) this.adopt(r);
      // released on an inference: add its constraint (dropped again if the sketch cannot take it)
      if (d.mode === 'rho') this.showReadout(null);
      if (s && this.active && this.E[d.id]) {
        const mid = this.snap(); const info = this.info; let n = 0;
        try { n = this.snapCons(s, s.for && this.E[s.for] ? s.for : d.id); } catch (err) { console.error(err); n = 0; this.restore(mid); }
        if (n) {
          const r2 = await this.solve();
          if (r2 && !r2.error && r2.ok && !(r2.errors || []).length) this.adopt(r2); else { this.restore(mid); this.info = info; }
        } else if (this.snap() !== mid) { this.restore(mid); }
      }
      if (this.snap() !== d.before) { this.undoStack.push(d.before); this.redoStack = []; }
      this.changed();
    });
  }

  // ------------------------------------------------------------------------------------------ typed values while drawing
  /** What can be typed for the step the tool is in: [{id, label, plain (a bare number, not a length)}].  Tab walks
   *  through them, Enter applies; what was typed becomes a dimension. */
  typedFields() {
    const ts = this.ts || {}; const st = ts.stage;
    switch (this.tool) {
      case 'line': return st ? [{ id: 'len', label: 'Length' }, { id: 'ang', label: 'Angle °', plain: true }] : [];
      case 'rect': case 'crect': return st ? [{ id: 'w', label: 'Width' }, { id: 'h', label: 'Height' }] : [];
      case 'rect3': return st === 1 ? [{ id: 'len', label: 'Length' }] : st === 2 ? [{ id: 'w', label: 'Width' }] : [];
      case 'circle': return st ? [{ id: 'd', label: 'Diameter' }] : [];
      case 'arc': return st === 2 ? [{ id: 'r', label: 'Radius' }] : [];
      case 'carc': return st === 1 ? [{ id: 'r', label: 'Radius' }] : st === 2 ? [{ id: 'ang', label: 'Angle °', plain: true }] : [];
      case 'ellipse': return st === 1 ? [{ id: 'a', label: 'First radius' }] : st === 2 ? [{ id: 'b', label: 'Second radius' }] : [];
      case 'slot': return st === 1 ? [{ id: 'len', label: 'Length' }] : st === 2 ? [{ id: 'w', label: 'Width' }] : [];
      case 'slotarc': return st === 3 ? [{ id: 'w', label: 'Width' }] : [];
      case 'polygon': case 'cpolygon': return [{ id: 'n', label: 'Sides', plain: true }];
      case 'conic': return st === 2 ? [{ id: 'rho', label: 'Rho', plain: true }] : [];
      case 'offset': return ts.items?.length ? [{ id: 'd', label: 'Distance' }] : [];
      default: return [];
    }
  }

  canType() { return !this.ts?.busy && !!this.cur && this.typedFields().length > 0; }

  openTyped(first) {
    this.closeTyped();
    const fields = this.typedFields(); if (!fields.length) return;
    const p = this.cur || { x: 200, y: 200 }; const ts = this.ts; const vals = {}; let i = 0;
    const lab = el('span', { text: fields[0].label }); const inp = el('input', { type: 'text', spellcheck: false, value: first });
    const more = el('span', { class: 'tab', text: fields.length > 1 ? 'Tab ↹' : '', title: 'Tab: the next value' });
    const box = el('div', { class: 'sk-typed' }, [lab, inp, more]);
    box.style.left = (p.x + 16) + 'px'; box.style.top = (p.y + 18) + 'px';
    this.overlay.appendChild(box); this.typed = box; this.showReadout(null);
    const keep = () => { const v = inp.value.trim(); if (v) vals[fields[i].id] = v; else delete vals[fields[i].id]; ts.typed = vals; };
    const refresh = () => { if (this.cur && this.ts === ts) { this['move_' + this.tool]?.(this.curEv, this.cur); this.showReadout(null); } };
    inp.oninput = () => { keep(); refresh(); };
    inp.onkeydown = (e) => {
      e.stopPropagation();
      if (e.key === 'Enter') { e.preventDefault(); keep(); this.closeTyped(true); if (Object.keys(vals).length && this.ts === ts) this['typed_' + this.tool]?.(vals); }
      else if (e.key === 'Tab') {
        e.preventDefault(); keep(); if (fields.length < 2) return;
        i = (i + (e.shiftKey ? fields.length - 1 : 1)) % fields.length; lab.textContent = fields[i].label; inp.value = vals[fields[i].id] || ''; inp.select(); refresh();
      } else if (e.key === 'Escape') { e.preventDefault(); this.closeTyped(); refresh(); }
    };
    inp.onblur = () => setTimeout(() => { if (this.typed === box) { this.closeTyped(); refresh(); } }, 0);
    inp.focus(); inp.setSelectionRange(inp.value.length, inp.value.length); keep();
  }

    closeTyped(keepVals) { if (!this.typed) return false; const t = this.typed; this.typed = null; t.remove(); if (!keepVals && this.ts) delete this.ts.typed; this.enterGuard = performance.now(); this.app.viewport.canvas.focus(); return true; }

  /** A typed angle in degrees ("30", "30 deg"), or null. */
  degrees(v) { const m = /^\s*(-?\d*\.?\d+)\s*(deg|°)?\s*$/.exec(String(v ?? '')); return m ? parseFloat(m[1]) : null; }

  // ------------------------------------------------------------------------------------------ drawing tools
  /** A typed length in millimetres ("12" = 12 document units, "1/4 in", "2.5cm"), or null for expressions the server must evaluate. */
  numeric(expr) {
    const m = /^\s*(-?\d*\.?\d+)\s*(?:\/\s*(\d*\.?\d+))?\s*(mm|cm|m|in|ft|"|')?\s*$/.exec(String(expr)); if (!m) return null;
    const v = parseFloat(m[1]) / (m[2] ? parseFloat(m[2]) : 1); const f = m[3] ? { mm: 1, cm: 10, m: 1000, in: 25.4, ft: 304.8, '"': 25.4, "'": 304.8 }[m[3]] : this.unitMM();
    return Number.isFinite(v) ? v * f : null;
  }

  /** Direction hints at a start point: perpendicular to the lines that meet there, tangent to the arcs. */
  refsAt(s) {
    const out = []; const here = [s.u, s.v];
    const ids = s.share ? this.curvesAt(s.share) : s.cid ? [s.cid] : [];
    for (const id of ids.slice(0, 3)) {
      const e = this.ent(id); if (!e) continue;
      if (e.type === 'line') { const d = unit(sub(this.pt(e.b), this.pt(e.a))); out.push({ type: 'perpendicular', dir: perp(d), id }); }
      else if (e.type === 'arc' && s.share && (e.a === s.share || e.b === s.share)) out.push({ type: 'tangent', dir: perp(unit(sub(here, this.pt(e.c)))), id });
    }
    return out;
  }

  circlePoly(c, r, n = 72) { const segs = []; let prev = [c[0] + r, c[1]]; for (let i = 1; i <= n; i++) { const a = i / n * TAU; const q = [c[0] + r * Math.cos(a), c[1] + r * Math.sin(a)]; segs.push([prev, q]); prev = q; } return segs; }
  arcPoly(c, r, a0, sweep) { const n = Math.max(4, Math.ceil(Math.abs(sweep) / (Math.PI / 48))); const segs = []; let prev = [c[0] + r * Math.cos(a0), c[1] + r * Math.sin(a0)]; for (let i = 1; i <= n; i++) { const a = a0 + sweep * i / n; const q = [c[0] + r * Math.cos(a), c[1] + r * Math.sin(a)]; segs.push([prev, q]); prev = q; } return segs; }

  /** Common first click of a multi-click tool. */
  begin(s, extra = {}) { this.ts = { stage: 1, start: s, fromUV: [s.u, s.v], ...extra }; if (s.share) this.wake(s.share); }
  /** Run a drawing edit; inferred constraints are dropped once if they make the sketch unsolvable. */
  draw(fn) {
    const inferred = [];
    return this.apply(() => { this.inferSink = inferred; try { return fn((c) => { const id = this.addCon(c); inferred.push(id); return id; }); } finally { this.inferSink = null; } },
      { retry: () => { if (!inferred.length) return false; const drop = new Set(inferred); this.C = this.C.filter((c) => !drop.has(c.id)); return true; } })
      .catch((e) => { console.error(e); return false; });
  }

  // ---- line
  lineCtx() { const ts = this.ts; return ts.stage ? { from: ts.fromUV, refs: ts.refs, line: true } : {}; }

  /** End of the segment from a towards b once the typed length / angle are taken into account. */
  lineLock(a, b) {
    const t = this.ts.typed || {}; const L = this.numeric(t.len), A = this.degrees(t.ang);
    let d = sub(b, a); let l = len(d); d = l < 1e-9 ? [1, 0] : mul(d, 1 / l);
    if (A !== null) { d = [Math.cos(A * DEG), Math.sin(A * DEG)]; if (L === null) l = Math.max(dot(sub(b, a), d), this.px(8)); }
    if (L !== null && L > 0) l = L;
    return add(a, mul(d, l));
  }

  move_line(e, p) {
    const ts = this.ts; const s = this.snapNow = this.snapAt(p, e, this.lineCtx());
    if (ts.stage) {
      const a = ts.fromUV, b = ts.typed ? this.lineLock(a, [s.u, s.v]) : [s.u, s.v]; this.setPreview({ segs: [[a, b]], pts: [a, b] });
      let an = Math.atan2(b[1] - a[1], b[0] - a[0]) / DEG; if (an < 0) an += 360;
      this.showReadout(`${this.fmtLen(dist(a, b), 2, true)}   ${fmt(an, 1)}°`, p);
    } else this.redraw();
  }

    down_line(e, p) {
    const ts = this.ts; if (ts.busy) return;
    const s = this.snapAt(p, e, this.lineCtx());
    if (!ts.stage) { this.begin(s, { refs: this.refsAt(s) }); this.move_line(e, p); return; }
    if (dist(ts.fromUV, [s.u, s.v]) * this.pxmm < 3) return;          // second click of a double-click
    this.commitLine(s);
  }

  commitLine(s, lengthExpr, angExpr) {
    const ts = this.ts; let aId, bId, lid; ts.busy = true;
    return this.draw((infer) => {
      aId = ts.fromId && this.E[ts.fromId] ? ts.fromId : this.pointFor(ts.start);
      bId = this.pointFor(s);
      if (aId === bId) return false;
      lid = this.addLine(aId, bId);
      if (s.axis === 'h') infer({ type: 'horizontal', a: lid }); else if (s.axis === 'v') infer({ type: 'vertical', a: lid });
      if (s.rel) { const rid = this.snapRef(s, s.rel.id); if (rid && this.ent(rid)) infer({ type: s.rel.type, a: lid, b: rid }); }
      if (lengthExpr) this.addCon({ type: 'length', a: lid, value: lengthExpr });
      const A = this.degrees(angExpr);
      if (A !== null) {         // a typed direction: level / plumb as a constraint, anything else as an angle from the X axis
        const w = wrapPi(A * DEG) / DEG;
        if (Math.abs(Math.sin(A * DEG)) < 1e-9) this.addCon({ type: 'horizontal', a: lid }); else if (Math.abs(Math.cos(A * DEG)) < 1e-9) this.addCon({ type: 'vertical', a: lid });
        else { const q = this.pt(aId); this.addCon({ type: 'angle', a: 'X', b: lid, value: String(round(Math.abs(w), 4)), pos: add(q, mul([Math.cos(w * DEG / 2), Math.sin(w * DEG / 2)], this.px(46))).map((v) => round(v, 4)) }); }
      }
    }).then((r) => {
      ts.busy = false;
      if (this.tool !== 'line' || this.ts !== ts || ts.ended) return;
      if (!r) { this.move_line(this.curEv, this.cur); return; }
      const first = ts.chainStart || aId;
      if (bId === first || !this.E[bId]) { this.ts = {}; this.setPreview(null); this.showReadout(null); return; }      // closed the loop
      const q = this.pt(bId);
      this.ts = { stage: 1, fromId: bId, fromUV: q, start: { share: bId, u: q[0], v: q[1] }, chainStart: first, lastLine: lid, refs: [{ type: 'perpendicular', dir: perp(unit(sub(q, this.pt(aId)))), id: lid }] };
      this.wake(first);
      if (this.cur) this.move_line(this.curEv, this.cur);
    });
  }

  dbl_line() { const ts = this.ts; ts.ended = true; this.ts = {}; this.snapNow = null; this.setPreview(null); this.showReadout(null); }

  typed_line(vals) {
    const ts = this.ts; if (!ts.stage) return;
    const s = this.snapAt(this.cur, this.curEv, this.lineCtx()); ts.typed = vals;
    const end = this.lineLock(ts.fromUV, [s.u, s.v]); delete ts.typed;
    const ang = this.degrees(vals.ang) !== null;
    this.commitLine({ u: end[0], v: end[1], axis: ang ? null : s.axis, rel: ang ? null : s.rel, cons: [] }, this.numeric(vals.len) === null && !/[#a-z]/i.test(vals.len || '') ? null : vals.len, vals.ang);
  }

  // ---- rectangles
  rectPts(a, b) { return [a, [b[0], a[1]], b, [a[0], b[1]]]; }

  move_rect(e, p) {
    const ts = this.ts; const s = this.snapNow = this.snapAt(p, e, {});
    if (!ts.stage) { this.redraw(); return; }
    let q; let w, h;
    if (this.tool === 'crect') { const c = ts.fromUV; const d = sub([s.u, s.v], c); q = this.rectPts(sub(c, d), add(c, d)); w = 2 * Math.abs(d[0]); h = 2 * Math.abs(d[1]); this.setPreview({ segs: q.map((x, i) => [x, q[(i + 1) % 4]]), dashed: [[q[0], q[2]]], pts: [c] }); }
    else {
      let c2 = [s.u, s.v]; const tw = this.numeric(ts.typed?.w), th = this.numeric(ts.typed?.h);
      if (tw > 0) c2 = [ts.fromUV[0] + (c2[0] >= ts.fromUV[0] ? tw : -tw), c2[1]]; if (th > 0) c2 = [c2[0], ts.fromUV[1] + (c2[1] >= ts.fromUV[1] ? th : -th)];
      q = this.rectPts(ts.fromUV, c2); w = Math.abs(c2[0] - ts.fromUV[0]); h = Math.abs(c2[1] - ts.fromUV[1]); this.setPreview({ segs: q.map((x, i) => [x, q[(i + 1) % 4]]) });
    }
    this.showReadout(`${this.fmtLen(w, 2)} × ${this.fmtLen(h, 2, true)}`, p);
  }
  move_crect(e, p) { this.move_rect(e, p); }

  down_rect(e, p) {
    const ts = this.ts; if (ts.busy) return;
    const s = this.snapAt(p, e, {});
    if (!ts.stage) { this.begin(s); return; }
    this.commitRect(s);
  }
  down_crect(e, p) { this.down_rect(e, p); }

  commitRect(s, wExpr, hExpr) {
    const ts = this.ts; const centre = this.tool === 'crect'; const c0 = ts.fromUV; let b = [s.u, s.v];
    if (Math.abs(b[0] - c0[0]) * this.pxmm < 2 || Math.abs(b[1] - c0[1]) * this.pxmm < 2) return;
    ts.busy = true;
    return this.draw((infer) => {
      let P;
      if (centre) {
        const d = sub(b, c0); const q = this.rectPts(sub(c0, d), add(c0, d));
        P = [this.addPoint(...q[0]), this.addPoint(...q[1]), this.pointFor(s), this.addPoint(...q[3])];
      } else { const q = this.rectPts(c0, b); P = [this.pointFor(ts.start), this.addPoint(...q[1]), this.pointFor(s), this.addPoint(...q[3])]; }
      if (new Set(P).size < 4) return false;
      const Ls = [0, 1, 2, 3].map((i) => this.addLine(P[i], P[(i + 1) % 4]));
      this.addCon({ type: 'horizontal', a: Ls[0] }); this.addCon({ type: 'vertical', a: Ls[1] }); this.addCon({ type: 'horizontal', a: Ls[2] }); this.addCon({ type: 'vertical', a: Ls[3] });
      if (centre) {
        const diag = this.newId('l'); this.E[diag] = { type: 'line', a: P[0], b: P[2], construction: true };
        const cId = this.pointFor(ts.start);
        this.addCon({ type: 'midpoint', a: cId, b: diag });
      }
      const p0 = this.pt(P[0]), p2 = this.pt(P[2]); const mid = lerp(p0, p2, 0.5); const off = this.px(30);
      if (wExpr) this.addCon({ type: 'length', a: Ls[0], value: wExpr, pos: [round(mid[0], 4), round(p0[1] + (p0[1] <= mid[1] ? -off : off), 4)] });
      if (hExpr) this.addCon({ type: 'length', a: Ls[1], value: hExpr, pos: [round(p2[0] + (p2[0] >= mid[0] ? off : -off), 4), round(mid[1], 4)] });
    }).then(() => { ts.busy = false; if (this.ts === ts) { this.ts = {}; this.setPreview(null); this.showReadout(null); } });
  }

  typed_rect(vals) {
    const ts = this.ts; if (!ts.stage) return;
    let wv = vals.w, hv = vals.h;
    if (wv && /[,x×]/.test(wv)) { const parts = wv.split(/[,x×]/).map((x) => x.trim()).filter(Boolean); wv = parts[0]; hv = hv || parts[1]; }       // "40,20" in one go
    const raw = this.toPlane(this.cur.x, this.cur.y); const half = this.tool === 'crect' ? 0.5 : 1;
    const w = wv ? this.numeric(wv) : null, h = hv ? this.numeric(hv) : null;
    const sx = raw[0] >= ts.fromUV[0] ? 1 : -1, sy = raw[1] >= ts.fromUV[1] ? 1 : -1;
    const dx = w !== null ? w * half : Math.max(Math.abs(raw[0] - ts.fromUV[0]), this.px(20)), dy = h !== null ? h * half : Math.max(Math.abs(raw[1] - ts.fromUV[1]), this.px(20));
    this.commitRect({ u: ts.fromUV[0] + sx * dx, v: ts.fromUV[1] + sy * dy, cons: [] }, wv, hv);
  }
    typed_crect(vals) { this.typed_rect(vals); }
  typed_rect3(vals) {
    const ts = this.ts;
    if (ts.stage === 1 && vals.len) {
      const L = this.numeric(vals.len); const s = this.snapAt(this.cur, this.curEv, { from: ts.fromUV, line: true });
      const d = dist([s.u, s.v], ts.fromUV) > 1e-9 ? unit(sub([s.u, s.v], ts.fromUV)) : [1, 0]; const q = add(ts.fromUV, mul(d, L > 0 ? L : this.px(40)));
      ts.stage = 2; ts.p2 = { u: q[0], v: q[1], axis: s.axis, rel: s.rel, cons: [] }; ts.p2UV = q; ts.lenExpr = vals.len; delete ts.typed; this.move_rect3(this.curEv, this.cur);
    } else if (ts.stage === 2 && vals.w) {
      const w = this.numeric(vals.w); const raw = this.toPlane(this.cur.x, this.cur.y); const n = perp(unit(sub(ts.p2UV, ts.fromUV))); const side = dot(sub(raw, ts.fromUV), n) >= 0 ? 1 : -1;
      this.commitRect3(add(ts.fromUV, mul(n, side * (w > 0 ? w : this.px(30)))), vals.w);
    }
  }

  // ---- circle
  move_circle(e, p) {
    const ts = this.ts; const s = this.snapNow = this.snapAt(p, e, ts.stage ? { tanFrom: ts.fromUV } : {});
    if (!ts.stage) { this.redraw(); return; }
    const r = dist(ts.fromUV, [s.u, s.v]);
    this.setPreview({ segs: this.circlePoly(ts.fromUV, r), dashed: [[ts.fromUV, [s.u, s.v]]], pts: [ts.fromUV] });
    this.showReadout(`⌀ ${this.fmtLen(2 * r, 2, true)}`, p);
  }

  down_circle(e, p) {
    const ts = this.ts; if (ts.busy) return;
    const s = this.snapAt(p, e, ts.stage ? { tanFrom: ts.fromUV } : {});
    if (!ts.stage) { this.begin(s); return; }
    this.commitCircle(s);
  }

  commitCircle(s, diaExpr) {
    const ts = this.ts; const r = diaExpr && this.numeric(diaExpr) > 0 ? this.numeric(diaExpr) / 2 : dist(ts.fromUV, [s.u, s.v]);
    if (r * this.pxmm < 2) return;
    ts.busy = true;
    return this.draw((infer) => {
      const c = this.pointFor(ts.start);
      const id = this.addCurve('c', { type: 'circle', c, r });
      if (!diaExpr && s.tan) { const t = this.snapRef(s, s.tan); if (t && this.ent(t)) infer({ type: 'tangent', a: t, b: id }); }
      else if (!diaExpr) this.rimCons(s, id, infer, [c]);
      if (diaExpr) this.addCon({ type: 'diameter', a: id, value: diaExpr });
    }).then(() => { ts.busy = false; if (this.ts === ts) { this.ts = {}; this.setPreview(null); this.showReadout(null); } });
  }
  /** The circle / arc `curve` was drawn through a snap: make it pass through the point that was snapped to. */
  rimCons(s, curve, infer, skip = []) {
    let pid = null;
    if (s.pid) pid = s.pid;
    else if (s.ext && (s.kind === 'point' || s.kind === 'centre' || s.kind === 'mid')) pid = this.snapRef(s, '@');
    else if (s.kind === 'mid' || s.kind === 'int') pid = this.pointFor(s);
    if (pid && this.ent(pid)?.type === 'point' && !skip.includes(pid)) infer({ type: 'coincident', a: pid, b: curve });
  }
  typed_circle(vals) { if (this.ts.stage && vals.d) this.commitCircle({ u: this.ts.fromUV[0], v: this.ts.fromUV[1] }, vals.d); }

  // ---- 3-point arc
  arc3(a, b, m) {
    const c = circumcentre(a, b, m); if (!c) return null;
    const ccw = wrap(ang(c, m) - ang(c, a)) <= wrap(ang(c, b) - ang(c, a));
    return { c, r: dist(c, a), ccw, a0: ang(c, ccw ? a : b), sweep: ccw ? wrap(ang(c, b) - ang(c, a)) : wrap(ang(c, a) - ang(c, b)) };
  }

  move_arc(e, p) {
    const ts = this.ts; const s = this.snapNow = this.snapAt(p, e, {}); const q = [s.u, s.v];
    if (!ts.stage) { this.redraw(); return; }
    if (ts.stage === 1) { this.setPreview({ dashed: [[ts.fromUV, q]], pts: [ts.fromUV, q] }); this.showReadout(`${this.fmtLen(dist(ts.fromUV, q), 2, true)}`, p); return; }
    const A = this.arc3(ts.fromUV, ts.endUV, q);
    if (!A) { this.setPreview({ segs: [[ts.fromUV, ts.endUV]] }); return; }
    this.setPreview({ segs: this.arcPoly(A.c, A.r, A.a0, A.sweep), pts: [ts.fromUV, ts.endUV, A.c] });
    this.showReadout(`R ${this.fmtLen(A.r, 2, true)}`, p);
  }

  down_arc(e, p) {
    const ts = this.ts; if (ts.busy) return;
    const s = this.snapAt(p, e, {});
    if (!ts.stage) { this.begin(s); return; }
    if (ts.stage === 1) { if (dist(ts.fromUV, [s.u, s.v]) * this.pxmm < 3) return; ts.stage = 2; ts.end = s; ts.endUV = [s.u, s.v]; return; }
    const A = this.arc3(ts.fromUV, ts.endUV, [s.u, s.v]); if (!A) return;
    this.commitArc(A, s);
  }

  commitArc(A, s, rExpr) {
    const ts = this.ts; ts.busy = true;
    return this.draw((infer) => {
      const a = this.pointFor(ts.start), b = this.pointFor(ts.end); if (a === b) return false;
      const c = this.addPoint(A.c[0], A.c[1]);
      const id = this.addCurve('a', A.ccw ? { type: 'arc', c, a, b } : { type: 'arc', c, a: b, b: a });
      if (s) this.rimCons(s, id, infer, [a, b, c]);
      if (rExpr) this.addCon({ type: 'radius', a: id, value: rExpr });
    }).then(this.finishDraw(ts));
  }

  /** 3-point arc with a typed radius: through the two ends, bulging towards the cursor. */
  typed_arc(vals) {
    const ts = this.ts; const r = this.numeric(vals.r); if (ts.stage !== 2 || !vals.r) return;
    const a = ts.fromUV, b = ts.endUV; const d = dist(a, b); const raw = this.toPlane(this.cur.x, this.cur.y);
    if (r !== null && r < d / 2) { toast(`The radius must be at least half the distance between the ends (${this.fmtLen(d / 2, 3, true)})`); return; }
    const R = r ?? Math.max(d / 2, dist(circumcentre(a, b, raw) || a, a)); const n = perp(unit(sub(b, a))); const side = dot(sub(raw, a), n) >= 0 ? 1 : -1;
    const h = Math.sqrt(Math.max(0, R * R - d * d / 4)); const mid = lerp(a, b, 0.5);
    const far = dist(raw, mid) > R;                       // the cursor beyond the centre: the long way round
    const c = add(mid, mul(n, side * (far ? 1 : -1) * h)); const m = add(c, mul(n, side * R));
    const A = this.arc3(a, b, m); if (A) this.commitArc({ ...A, c, r: R }, null, vals.r);
  }

  // ---- centre-point arc
  move_carc(e, p) {
    const ts = this.ts; const s = this.snapNow = this.snapAt(p, e, {}); const q = [s.u, s.v];
    if (!ts.stage) { this.redraw(); return; }
    const c = ts.fromUV;
    if (ts.stage === 1) { this.setPreview({ dashed: [[c, q], ...this.circlePoly(c, dist(c, q), 48)], pts: [c, q] }); this.showReadout(`R ${this.fmtLen(dist(c, q), 2, true)}`, p); return; }
    const a = ang(c, q); ts.sweep = Math.max(-TAU + 0.02, Math.min(TAU - 0.02, ts.sweep + wrapPi(a - ts.last))); ts.last = a;
    const r = dist(c, ts.startUV); const end = add(c, mul([Math.cos(ts.a0 + ts.sweep), Math.sin(ts.a0 + ts.sweep)], r));
    this.setPreview({ segs: this.arcPoly(c, r, ts.a0, ts.sweep), dashed: [[c, ts.startUV], [c, end]], pts: [c, ts.startUV, end] });
    this.showReadout(`${fmt(Math.abs(ts.sweep) / DEG, 1)}°`, p);
  }

  down_carc(e, p) {
    const ts = this.ts; if (ts.busy) return;
    const s = this.snapAt(p, e, {}); const q = [s.u, s.v];
    if (!ts.stage) { this.begin(s); return; }
    const c = ts.fromUV;
    if (ts.stage === 1) { if (dist(c, q) * this.pxmm < 3) return; ts.stage = 2; ts.startSnap = s; ts.startUV = q; ts.a0 = ang(c, q); ts.last = ts.a0; ts.sweep = 0; return; }
    this.move_carc(e, p);
    if (Math.abs(ts.sweep) < 0.01) return;
    this.commitCarc(s);
  }

  commitCarc(s) {
    const ts = this.ts; const c = ts.fromUV;
    const r = dist(c, ts.startUV); const end = add(c, mul([Math.cos(ts.a0 + ts.sweep), Math.sin(ts.a0 + ts.sweep)], r)); const ccw = ts.sweep > 0;
    ts.busy = true;
    return this.draw(() => {
      const cId = this.pointFor(ts.start), sId = this.pointFor(ts.startSnap);
      const eId = s?.share && Math.abs(dist(this.pt(s.share), c) - r) < this.px(3) && s.share !== sId && s.share !== cId ? s.share : this.addPoint(end[0], end[1]);
      if (cId === sId) return false;
      const id = this.addCurve('a', ccw ? { type: 'arc', c: cId, a: sId, b: eId } : { type: 'arc', c: cId, a: eId, b: sId });
      if (ts.rExpr) this.addCon({ type: 'radius', a: id, value: ts.rExpr });
    }).then(this.finishDraw(ts));
  }

  typed_carc(vals) {
    const ts = this.ts; const c = ts.fromUV;
    if (ts.stage === 1 && vals.r) {
      const r = this.numeric(vals.r); const raw = this.toPlane(this.cur.x, this.cur.y); const d = dist(raw, c) > 1e-9 ? unit(sub(raw, c)) : [1, 0];
      const q = add(c, mul(d, r > 0 ? r : this.px(40)));
      Object.assign(ts, { stage: 2, startSnap: { u: q[0], v: q[1], cons: [] }, startUV: q, a0: ang(c, q), last: ang(c, q), sweep: 0, rExpr: vals.r }); delete ts.typed; this.move_carc(this.curEv, this.cur);
    } else if (ts.stage === 2 && vals.ang) {
      const A = this.degrees(vals.ang); if (!(A > 0 && A < 360)) { toast('Type the angle the arc spans (0 to 360)'); return; }
      ts.sweep = (ts.sweep < 0 ? -1 : 1) * A * DEG; this.commitCarc(null);
    }
  }

  // ---- tangent arc (starts at the end of a line or arc, tangent to it)
  /** Direction in which curve `id` leaves through its end point pid. */
  leaving(id, pid) {
    const e = this.ent(id); if (!e) return null;
    if (e.type === 'line') { const o = e.a === pid ? e.b : e.a; return unit(sub(this.pt(pid), this.pt(o))); }
    if (e.type === 'arc') { const rad = unit(sub(this.pt(pid), this.pt(e.c))); return e.b === pid ? perp(rad) : mul(perp(rad), -1); }
    return null;
  }

  tarcGeom(S, t, Epos) {
    const d = sub(Epos, S); const n = perp(t); const den = 2 * dot(d, n);
    if (Math.abs(den) < 1e-9 * (dot(d, d) + 1e-12) || dot(d, d) < 1e-12) return null;
    const R = dot(d, d) / den; const c = add(S, mul(n, R)); const ccw = R > 0;
    const a0 = ang(c, ccw ? S : Epos); const sweep = ccw ? wrap(ang(c, Epos) - ang(c, S)) : wrap(ang(c, S) - ang(c, Epos));
    return { c, r: Math.abs(R), ccw, a0, sweep };
  }

  move_tarc(e, p) {
    const ts = this.ts;
    if (!ts.stage) { const h = this.hitTest(p, { noCurves: true }); this.snapNow = h && this.E[h.id] && this.curvesAt(h.id).some((c) => ['line', 'arc'].includes(this.E[c].type)) ? { u: this.pt(h.id)[0], v: this.pt(h.id)[1], kind: 'point' } : null; this.redraw(); return; }
    const s = this.snapNow = this.snapAt(p, e, { exclude: new Set([ts.fromId]) });
    const A = this.tarcGeom(ts.fromUV, ts.tdir, [s.u, s.v]);
    if (!A) { this.setPreview(null); return; }
    this.setPreview({ segs: this.arcPoly(A.c, A.r, A.a0, A.sweep), pts: [A.c, [s.u, s.v]] });
    this.showReadout(`R ${this.fmtLen(A.r, 2, true)}   ${fmt(A.sweep / DEG, 1)}°`, p);
  }

  down_tarc(e, p) {
    const ts = this.ts; if (ts.busy) return;
    if (!ts.stage) {
      const h = this.hitTest(p, { noCurves: true }); const src = h && this.E[h.id] ? this.curvesAt(h.id).find((c) => ['line', 'arc'].includes(this.E[c].type) && (this.E[c].a === h.id || this.E[c].b === h.id)) : null;
      if (!src) { toast('Start a tangent arc on the end point of a line or arc'); return; }
      this.ts = { stage: 1, fromId: h.id, fromUV: this.pt(h.id), srcId: src, tdir: this.leaving(src, h.id) };
      return;
    }
    const s = this.snapAt(p, e, { exclude: new Set([ts.fromId]) });
    const A = this.tarcGeom(ts.fromUV, ts.tdir, [s.u, s.v]); if (!A) return;
    let bId, arcId; ts.busy = true;
    this.draw((infer) => {
      bId = this.pointFor(s); if (bId === ts.fromId) return false;
      const c = this.addPoint(A.c[0], A.c[1]);
      arcId = this.addCurve('a', A.ccw ? { type: 'arc', c, a: ts.fromId, b: bId } : { type: 'arc', c, a: bId, b: ts.fromId });
      this.addCon({ type: 'tangent', a: ts.srcId, b: arcId });
    }).then((r) => {
      ts.busy = false; if (this.ts !== ts) return;
      if (!r || !this.E[bId]) { this.ts = {}; this.setPreview(null); this.showReadout(null); return; }
      this.ts = { stage: 1, fromId: bId, fromUV: this.pt(bId), srcId: arcId, tdir: this.leaving(arcId, bId) };
    });
  }
  dbl_tarc() { this.ts = {}; this.setPreview(null); this.showReadout(null); }

  // ---- polygon (inscribed in a construction circle)
  polyPts(c, v, n) { const circum = this.tool === 'cpolygon'; const r = dist(c, v) / (circum ? Math.cos(Math.PI / n) : 1), a0 = ang(c, v) + (circum ? Math.PI / n : 0); const out = []; for (let i = 0; i < n; i++) out.push([c[0] + r * Math.cos(a0 + i * TAU / n), c[1] + r * Math.sin(a0 + i * TAU / n)]); return out; }

  move_polygon(e, p) {
    const ts = this.ts; const s = this.snapNow = this.snapAt(p, e, {});
    if (!ts.stage) { this.redraw(); return; }
    const q = this.polyPts(ts.fromUV, [s.u, s.v], this.sides);
    this.setPreview({ segs: q.map((x, i) => [x, q[(i + 1) % q.length]]), dashed: this.circlePoly(ts.fromUV, dist(ts.fromUV, [s.u, s.v]), 60), pts: [ts.fromUV] });
    this.showReadout(`${this.sides} sides   R ${this.fmtLen(dist(ts.fromUV, [s.u, s.v]), 2, true)}`, p);
  }

  down_polygon(e, p) {
    const ts = this.ts; if (ts.busy) return;
    const s = this.snapAt(p, e, {});
    if (!ts.stage) { this.begin(s); return; }
    const c0 = ts.fromUV; const r = dist(c0, [s.u, s.v]); if (r * this.pxmm < 3) return;
    const n = this.sides; const q = this.polyPts(c0, [s.u, s.v], n);
    ts.busy = true;
    this.draw(() => {
      const c = this.pointFor(ts.start);
      const circum = this.tool === 'cpolygon';
      const circ = this.newId('c'); this.E[circ] = { type: 'circle', c, r, construction: true };
      const P = q.map((x, i) => (i === 0 && !circum ? this.pointFor(s) : this.addPoint(x[0], x[1])));
      if (new Set(P).size < n || P.includes(c)) return false;
      const Ls = P.map((x, i) => this.addLine(x, P[(i + 1) % n]));
      if (circum) for (const l of Ls) this.addCon({ type: 'tangent', a: l, b: circ });         // every side touches the circle
      else for (const x of P) this.addCon({ type: 'coincident', a: x, b: circ });               // every corner is on it
      for (let i = 1; i < n; i++) this.addCon({ type: 'equal', a: Ls[0], b: Ls[i] });
    }).then(() => { ts.busy = false; if (this.ts === ts) { this.ts = {}; this.setPreview(null); this.showReadout(null); } });
  }
  move_cpolygon(e, p) { this.move_polygon(e, p); }
  down_cpolygon(e, p) { this.down_polygon(e, p); }
  typed_cpolygon(vals) { this.typed_polygon(vals); }
  typed_polygon(vals) { const v = vals.n; const n = Math.round(+v); if (Number.isFinite(n) && n >= 3 && n <= 60) { this.sides = n; this.buildOptions(); if (this.cur) this.move_polygon(this.curEv, this.cur); } else toast('A polygon needs 3 to 60 sides'); }

  // ---- slot
  slotGeom(c1, c2, r) { const u = unit(sub(c2, c1)), n = perp(u); return { a1: add(c1, mul(n, r)), b1: sub(c1, mul(n, r)), a2: add(c2, mul(n, r)), b2: sub(c2, mul(n, r)), u, n }; }

  move_slot(e, p) {
    const ts = this.ts; const s = this.snapNow = this.snapAt(p, e, ts.stage === 1 ? { from: ts.fromUV } : {}); const q = [s.u, s.v];
    if (!ts.stage) { this.redraw(); return; }
    if (ts.stage === 1) { this.setPreview({ dashed: [[ts.fromUV, q]], pts: [ts.fromUV, q] }); this.showReadout(`${this.fmtLen(dist(ts.fromUV, q), 2, true)}`, p); return; }
    const c1 = ts.fromUV, c2 = ts.c2UV; const r = Math.max(dist(q, foot(q, c1, c2)), this.px(2)); const G = this.slotGeom(c1, c2, r);
    const a = Math.atan2(G.n[1], G.n[0]);
    this.setPreview({ segs: [[G.a1, G.a2], [G.b1, G.b2], ...this.arcPoly(c1, r, a, Math.PI), ...this.arcPoly(c2, r, a + Math.PI, Math.PI)], dashed: [[c1, c2]], pts: [c1, c2] });
    this.showReadout(`width ${this.fmtLen(2 * r, 2, true)}`, p);
  }

  down_slot(e, p) {
    const ts = this.ts; if (ts.busy) return;
    const s = this.snapAt(p, e, ts.stage === 1 ? { from: ts.fromUV } : {}); const q = [s.u, s.v];
    if (!ts.stage) { this.begin(s); return; }
    if (ts.stage === 1) { if (dist(ts.fromUV, q) * this.pxmm < 3) return; ts.stage = 2; ts.c2 = s; ts.c2UV = q; return; }
    this.commitSlot(dist(q, foot(q, ts.fromUV, ts.c2UV)));
  }

  commitSlot(r, wExpr) {
    const ts = this.ts; const c1 = ts.fromUV, c2 = ts.c2UV; if (r * this.pxmm < 2) return;
    const G = this.slotGeom(c1, c2, r);
    ts.busy = true;
    return this.draw((infer) => {
      const C1 = this.pointFor(ts.start), C2 = this.pointFor(ts.c2); if (C1 === C2) return false;
      const a1 = this.addPoint(...G.a1), b1 = this.addPoint(...G.b1), a2 = this.addPoint(...G.a2), b2 = this.addPoint(...G.b2);
      const l1 = this.addLine(a1, a2), l2 = this.addLine(b1, b2);
      const k1 = this.addCurve('a', { type: 'arc', c: C1, a: a1, b: b1 }), k2 = this.addCurve('a', { type: 'arc', c: C2, a: b2, b: a2 });
      for (const [l, k] of [[l1, k1], [l1, k2], [l2, k1], [l2, k2]]) this.addCon({ type: 'tangent', a: l, b: k });
      this.addCon({ type: 'equal', a: k1, b: k2 });
      if (ts.c2.axis === 'h') infer({ type: 'horizontal', a: C1, b: C2 }); else if (ts.c2.axis === 'v') infer({ type: 'vertical', a: C1, b: C2 });
      if (ts.lenExpr) this.addCon({ type: 'distance', a: C1, b: C2, value: ts.lenExpr });
      if (wExpr) this.addCon({ type: 'diameter', a: k1, value: wExpr });
    }).then(this.finishDraw(ts));
  }

  typed_slot(vals) {
    const ts = this.ts;
    if (ts.stage === 1 && vals.len) {
      const L = this.numeric(vals.len); const s = this.snapAt(this.cur, this.curEv, { from: ts.fromUV });
      const d = dist([s.u, s.v], ts.fromUV) > 1e-9 ? unit(sub([s.u, s.v], ts.fromUV)) : [1, 0]; const q = add(ts.fromUV, mul(d, L > 0 ? L : this.px(40)));
      ts.stage = 2; ts.c2 = { u: q[0], v: q[1], axis: s.axis, cons: [] }; ts.c2UV = q; ts.lenExpr = vals.len; delete ts.typed; this.move_slot(this.curEv, this.cur);
    } else if (ts.stage === 2 && vals.w) { const w = this.numeric(vals.w); this.commitSlot(w > 0 ? w / 2 : this.px(12), vals.w); }
  }
  typed_slotarc(vals) { const w = this.numeric(vals.w); if (this.ts.stage === 3 && w > 0) this.commitSlotArc(w, vals.w); }

  // ---- spline through points
  move_spline(e, p) {
    const ts = this.ts; const s = this.snapNow = this.snapAt(p, e, {});
    if (!ts.pts?.length) { this.redraw(); return; }
    const P = [...ts.pts.map((x) => [x.u, x.v]), [s.u, s.v]]; const pl = splinePoly(P, false);
    this.setPreview({ segs: pl.slice(1).map((x, i) => [pl[i], x]), pts: P });
  }

  down_spline(e, p) {
    const s = this.snapAt(p, e, {}); const ts = this.ts; ts.pts ||= [];
    const last = ts.pts[ts.pts.length - 1];
    if (last && dist([last.u, last.v], [s.u, s.v]) * this.pxmm < 3) return;
    ts.pts.push(s); this.move_spline(e, p);
  }

  dbl_spline() { this.cancelOp(); }

  commitSpline() {
    const pts = this.ts.pts || []; if (pts.length < 2) return;
    this.draw(() => {
      const ids = []; for (const s of pts) { const id = this.pointFor(s); if (ids[ids.length - 1] !== id) ids.push(id); }
      if (ids.length < 2) return false;
      this.addCurve('s', { type: 'spline', pts: ids, closed: false });
    });
  }

  // ---- point
  move_point(e, p) { this.snapNow = this.snapAt(p, e, {}); this.redraw(); }
  down_point(e, p) { const s = this.snapAt(p, e, {}); if (s.share) { toast('There is already a point here'); return; } this.draw(() => { this.pointFor(s); }); }

  // ------------------------------------------------------------------------------------------ fillet
  /** Lines / arcs that end on point pid. */
  /** Can this curve be part of a corner that is rounded or cut (an open curve with a definite end)? */
  cornerable(e) { return !!e && (e.type === 'line' || e.type === 'arc' || e.type === 'earc' || e.type === 'conic' || (e.type === 'bezier' && !e.knots) || (e.type === 'spline' && !e.closed)) && !e.handle; }
  endsAt(pid) { return this.curvesAt(pid).filter((id) => { const e = this.E[id]; return this.cornerable(e) && this.endsOf(e).includes(pid); }); }

  /** The corner under the cursor: {pid, qid, l1, l2} (two open curves ending on the same point, or on two coincident points). */
  cornerAt(p) {
    if (!this.M) this.updateMap();
    const near = [];
    for (const [id, e] of Object.entries(this.E)) { if (e.type !== 'point' || e.hidden) continue; const s = this.toScreen([e.x, e.y]); const d = Math.hypot(s[0] - p.x, s[1] - p.y); if (d <= 14) near.push({ id, d }); }
    near.sort((x, y) => x.d - y.d);
    for (const h of near) {
      const mine = this.endsAt(h.id);
      if (mine.length === 2) return { pid: h.id, qid: h.id, l1: mine[0], l2: mine[1] };
      if (mine.length === 1) {
        for (const c of this.C) {
          if (c.type !== 'coincident' || (c.a !== h.id && c.b !== h.id)) continue;
          const o = c.a === h.id ? c.b : c.a; if (this.E[o]?.type !== 'point') continue;
          const theirs = this.endsAt(o); if (theirs.length === 1) return { pid: h.id, qid: o, l1: mine[0], l2: theirs[0], join: c.id };
        }
      }
    }
    return null;
  }

  /** The corner two open curves share (same end point, or end points tied by a coincident constraint), or null. */
  cornerOf(l1, l2) {
    const a = this.E[l1], b = this.E[l2]; if (!this.cornerable(a) || !this.cornerable(b)) return null;
    for (const p of this.endsOf(a)) for (const q of this.endsOf(b)) {
      if (p === q) return { pid: p, qid: q, l1, l2 };
      const j = this.C.find((c) => c.type === 'coincident' && ((c.a === p && c.b === q) || (c.a === q && c.b === p)));
      if (j) return { pid: p, qid: q, l1, l2, join: j.id };
    }
    return null;
  }

  /** A curve as a polyline that starts at its end point pid: {id, e, pl, L (its length)}. */
  fromCorner(id, pid) {
    const e = this.E[id]; const P = this.pt(pid); const pl0 = (this.polyCache[id] || this.poly(id, e)).filter(Boolean);
    const pl = dist(pl0[0], P) <= dist(pl0[pl0.length - 1], P) ? pl0 : [...pl0].reverse();
    let L = 0; for (let i = 0; i + 1 < pl.length; i++) L += dist(pl[i], pl[i + 1]);
    return { id, e, pl, L };
  }
  /** The point at arc length s along a polyline. */
  alongPoly(pl, s) { for (let i = 0; i + 1 < pl.length; i++) { const d = dist(pl[i], pl[i + 1]); if (s <= d || i + 2 === pl.length) return lerp(pl[i], pl[i + 1], d > 1e-12 ? Math.min(1, s / d) : 0); s -= d; } return pl[pl.length - 1]; }

  /** Arc length from the start of a polyline to its point nearest to q. */
  arcLenTo(pl, q) { let best = Infinity, at = 0, s = 0; for (let i = 0; i + 1 < pl.length; i++) { const n = nearSeg(q, pl[i], pl[i + 1]); const d = dist(pl[i], pl[i + 1]); if (n.d < best) { best = n.d; at = s + n.t * d; } s += d; } return at; }

  /** Move the end pid of an open curve to plane point T (inside draw()): lines, arcs and elliptical arcs get a new end
   *  point there; a conic / Bezier is cut exactly (de Casteljau); a spline gets T as its new first / last point.  -> the new end point id. */
  trimEnd(id, pid, T) {
    const e = this.E[id]; const t = this.addPoint(T[0], T[1]);
    if (e.type === 'line' || e.type === 'arc') { if (e.a === pid) e.a = t; else e.b = t; }
    else if (e.type === 'earc') { if (e.s === pid) e.s = t; else e.e = t; }
    else if (e.type === 'conic' || e.type === 'bezier') {
      const K = this.ctlOf(e); const tt = this.paramNear(K, T); const first = e.type === 'conic' ? e.a : e.pts[0], last = e.type === 'conic' ? e.b : e.pts[e.pts.length - 1];
      if (pid === first) this.setCurvePiece(e, this.subCurve(K, tt, 1), t, last); else this.setCurvePiece(e, this.subCurve(K, 0, tt), first, t);
    } else if (e.type === 'spline') {
      const i = e.pts[0] === pid ? 0 : e.pts.length - 1; e.pts[i] = t;
      if (e.tan?.[pid]) { e.tan[t] = e.tan[pid]; delete e.tan[pid]; }
    }
    return t;
  }

    move_fillet(e, p) {
    const c = this.cornerAt(p);
    this.snapNow = c ? { u: this.pt(c.pid)[0], v: this.pt(c.pid)[1], kind: 'point', hl: [c.l1, c.l2] } : null; this.redraw();
  }

  down_fillet(e, p) {
    const c = this.cornerAt(p);
    if (!c) { toast('Click a corner where two curves meet end to end'); return; }
    this.doFillet(c);
  }

  /** Arc of radius r that rounds corner k: {c, T1, T2} (centre and the tangent points on the two curves), or null if it does not fit. */
  filletPlan(k, r) {
    const P = this.pt(k.pid); const S = [this.shape(k.l1), this.shape(k.l2)];
    if (S.some((x) => !x || x.full)) return null;
    if (S.some((x) => x.kind === 'poly')) return this.filletPlanN(k, r);
    const offs = (x) => (x.kind === 'line'
      ? [1, -1].map((sg) => { const n = mul(perp(unit(sub(x.b, x.a))), sg * r); return { kind: 'line', a: add(x.a, n), b: add(x.b, n), inf: true }; })
      : [x.r + r, x.r - r].filter((R) => R > 1e-9).map((R) => ({ kind: 'circ', c: x.c, r: R, a0: 0, sweep: TAU, full: true })));
    const touch = (x, c) => (x.kind === 'line' ? foot(c, x.a, x.b) : add(x.c, mul(unit(sub(c, x.c)), x.r)));
    const inside = (x, q) => { const t = this.paramOn(x, q); return x.kind === 'line' ? t > 1e-6 && t < 1 - 1e-6 : t > 1e-6 && t < x.sweep - 1e-6; };
    let best = null;
    for (const o1 of offs(S[0])) for (const o2 of offs(S[1])) for (const c of this.shapeCross(o1, o2)) {
      if (S.some((x) => x.kind === 'circ' && dist(c, x.c) < 1e-9)) continue;
      const T1 = touch(S[0], c), T2 = touch(S[1], c);
      if (!inside(S[0], T1) || !inside(S[1], T2) || dist(T1, T2) < 1e-7) continue;
      const d = dist(c, P); if (!best || d < best.d) best = { d, c, T1, T2 };
    }
    return best;
  }

  /** The same for corners with an elliptical arc, conic, Bezier or spline: the centre is the point at distance r from both
   *  curves next to the corner (found numerically on their polylines; the tangent constraints then make it exact). */
  filletPlanN(k, r) {
    const P = this.pt(k.pid); const A = this.fromCorner(k.l1, k.pid), B = this.fromCorner(k.l2, k.qid);
    if (A.pl.length < 2 || B.pl.length < 2 || A.L < 1e-9 || B.L < 1e-9) return null;
    if (Math.abs(cross(unit(sub(A.pl[1], A.pl[0])), unit(sub(B.pl[1], B.pl[0])))) < 0.03) return null;        // they run on smoothly: no corner
    const d1 = unit(sub(this.alongPoly(A.pl, Math.min(r, A.L / 2)), P)), d2 = unit(sub(this.alongPoly(B.pl, Math.min(r, B.L / 2)), P));
    const half = Math.acos(Math.max(-1, Math.min(1, dot(d1, d2)))) / 2; if (Math.sin(half) < 0.02 || Math.cos(half) < 0.02) return null;
    let c = add(P, mul(unit(add(d1, d2)), r / Math.sin(half)));
    const near = (X, q) => { let best = { d: Infinity, pt: q }; for (let i = 0; i + 1 < X.pl.length; i++) { const n = nearSeg(q, X.pl[i], X.pl[i + 1]); if (n.d < best.d) best = n; } return best; };
    const F = (q) => [near(A, q).d - r, near(B, q).d - r];
    for (let it = 0; it < 30; it++) {
      const f = F(c); if (Math.hypot(f[0], f[1]) < 1e-9 * Math.max(1, r)) break;
      const h = Math.max(r * 1e-5, 1e-7); const fx = F([c[0] + h, c[1]]), fy = F([c[0], c[1] + h]);
      const J = [[(fx[0] - f[0]) / h, (fy[0] - f[0]) / h], [(fx[1] - f[1]) / h, (fy[1] - f[1]) / h]]; const det = J[0][0] * J[1][1] - J[0][1] * J[1][0]; if (Math.abs(det) < 1e-12) return null;
      let step = [-(J[1][1] * f[0] - J[0][1] * f[1]) / det, -(-J[1][0] * f[0] + J[0][0] * f[1]) / det]; const sl = len(step); if (sl > r) step = mul(step, r / sl);
      c = add(c, step);
    }
    const f = F(c); if (Math.hypot(f[0], f[1]) > 1e-5 * Math.max(1, r)) return null;
    const T1 = near(A, c).pt, T2 = near(B, c).pt;
    const s1 = this.arcLenTo(A.pl, T1), s2 = this.arcLenTo(B.pl, T2);
    if (s1 < 1e-6 || s2 < 1e-6 || s1 > A.L * 0.98 || s2 > B.L * 0.98 || dist(T1, T2) < 1e-7) return null;
    return { d: dist(c, P), c, T1, T2 };
  }

  doFillet(k) {
    const C1 = this.E[k.l1], C2 = this.E[k.l2]; if (!C1 || !C2) return;
    const size = Math.min(this.extentOf(k.l1), this.extentOf(k.l2));
    let plan = null, r = null;
    for (const cand of [this.lastFillet, this.nice(size * 0.25), this.nice(size * 0.1), this.nice(size * 0.03)]) {
      if (!(cand > 0)) continue;
      plan = this.filletPlan(k, cand); if (plan) { r = cand; break; }
    }
    if (!plan) { toast('That corner cannot be rounded: the curves are in line or tangent there, or there is no room'); return; }
    const far = (e, pid) => (e.type === 'line' ? (e.a === pid ? e.b : e.a) : null);
    const o1 = far(C1, k.pid), o2 = far(C2, k.qid); const P0 = this.pt(k.pid);
    let dim;
    this.draw(() => {
      const t1 = this.trimEnd(k.l1, k.pid, plan.T1), t2 = this.trimEnd(k.l2, k.qid, plan.T2), c = this.addPoint(...plan.c);
      // a spline meets the arc through a tangent handle (it has no direction of its own to constrain otherwise)
      for (const [l, t] of [[k.l1, t1], [k.l2, t2]]) if (this.E[l].type === 'spline' && !this.E[l].tan?.[t]) this.addHandle(l, t);
      const ccw = wrap(ang(plan.c, plan.T2) - ang(plan.c, plan.T1)) < Math.PI;
      const arc = this.newId('a'); this.E[arc] = { type: 'arc', c, a: ccw ? t1 : t2, b: ccw ? t2 : t1 };
      if (C1.construction && C2.construction) this.E[arc].construction = true;
      if (k.join) this.C = this.C.filter((x) => x.id !== k.join);
      // a length dimension on a filleted line keeps measuring to the sharp corner
      for (const c2 of this.C) if (c2.type === 'length' && ((c2.a === k.l1 && o1) || (c2.a === k.l2 && o2))) { const first = c2.a === k.l1; c2.type = 'distance'; c2.a = first ? o1 : o2; c2.b = first ? k.pid : k.qid; }
      this.addCon({ type: 'tangent', a: k.l1, b: arc }); this.addCon({ type: 'tangent', a: k.l2, b: arc });
      dim = this.addCon({ type: 'radius', a: arc, value: this.lenExpr(r, 6), pos: add(plan.c, mul(unit(sub(P0, plan.c)), r + this.px(34))).map((v) => round(v, 4)) });
      // the sharp corner: kept as a point on both curves when something still refers to it, otherwise removed
      for (const [pid, curves] of k.pid === k.qid ? [[k.pid, [k.l1, k.l2]]] : [[k.pid, [k.l1]], [k.qid, [k.l2]]]) {
        const used = this.curvesAt(pid).length || this.C.some((x) => this.refsOf(x).includes(pid));
        if (used) { for (const l of k.pid === k.qid ? curves : [k.l1, k.l2]) if (this.canHold(l) && !this.hasCon('coincident', pid, l)) this.addCon({ type: 'coincident', a: pid, b: l }); } else delete this.E[pid];
      }
      this.lengthsOff([k.l1, k.l2]);
    }).then((r2) => { if (r2 && this.tool === 'fillet') this.openEditor(dim, (v) => { const n = this.numeric(v); if (n > 0) this.lastFillet = n; }); });
  }

  /** A line that is cut short cannot keep a driving length / midpoint / equal-length constraint. */
  lengthsOff(ids) {
    const set = new Set(ids);
    const line = (id) => set.has(id) && this.E[id]?.type === 'line';
    this.C = this.C.filter((c) => !((c.type === 'length' && set.has(c.a)) || (c.type === 'midpoint' && (set.has(c.b) || set.has(c.a))) || (c.type === 'equal' && (line(c.a) || line(c.b)))));
  }

  // ------------------------------------------------------------------------------------------ trim
  /** Geometry of a line / circle / arc for intersection work. */
  shape(id) {
    const e = this.E[id]; if (!e) return null;
    if (e.type === 'line') return { kind: 'line', a: this.pt(e.a), b: this.pt(e.b) };
    if (e.type === 'circle') return { kind: 'circ', c: this.pt(e.c), r: e.r, a0: 0, sweep: TAU, full: true };
    if (e.type === 'arc') return { kind: 'circ', ...this.arcOf(e) };
    if (e.type === 'text' || e.type === 'image') return null;
    const pl = (this.polyCache[id] || this.poly(id, e)).filter(Boolean); return pl.length > 1 ? { kind: 'poly', pl } : null;
  }
  paramOn(s, q) { if (s.kind === 'line') { const d = sub(s.b, s.a); return dot(sub(q, s.a), d) / (dot(d, d) || 1e-18); } return wrap(ang(s.c, q) - s.a0); }
  pointOn(s, t) { return s.kind === 'line' ? lerp(s.a, s.b, t) : add(s.c, mul([Math.cos(s.a0 + t), Math.sin(s.a0 + t)], s.r)); }
  within(s, t, eps = 1e-7) { return s.kind === 'line' ? t > -eps && t < 1 + eps : s.full || (t > -eps && t < s.sweep + eps) || t > TAU - eps; }

  /** Where curve id (line / circle / arc) is crossed by the other curves: [{t, pt, by}] sorted by t (strictly inside the curve). */
  crossings(id) {
    const s = this.shape(id); if (!s || s.kind === 'poly') return [];
    const out = []; const end = s.kind === 'line' ? 1 : s.sweep;
    for (const oid of Object.keys(this.E)) {
      if (oid === id) continue; const o = this.shape(oid); if (!o) continue;
      for (const q of this.shapeCross(s, o)) {
        const t = this.paramOn(s, q);
        if (s.full || (t > 1e-6 && t < end - 1e-6)) out.push({ t, pt: q, by: oid });
      }
    }
    out.sort((a, b) => a.t - b.t);
    return out.filter((x, i) => i === 0 || Math.abs(x.t - out[i - 1].t) > 1e-7);
  }

  /** What trimming curve id at plane point uv would do: {id, s, lo, hi (crossings or null = the curve's own end), piece: [[p, q] ...]}. */
  trimPlan(id, uv) {
    const s = this.shape(id); if (!s) return null;
    if (s.kind === 'poly') return this.trimPlanP(id, uv);
    const cuts = this.crossings(id); const tc = this.paramOn(s, this.curveNear(id, uv).pt);
    let lo = null, hi = null;
    if (s.full) {
      if (cuts.length < 2) return { id, s, whole: true, piece: this.circlePoly(s.c, s.r) };
      lo = [...cuts].reverse().find((c) => c.t < tc) || cuts[cuts.length - 1]; hi = cuts.find((c) => c.t > tc) || cuts[0];
      const sw = wrap(hi.t - lo.t) || TAU;
      return { id, s, lo, hi, piece: this.arcPoly(s.c, s.r, lo.t, sw) };
    }
    for (const c of cuts) { if (c.t < tc) lo = c; else if (!hi) hi = c; }
    const end = s.kind === 'line' ? 1 : s.sweep; const t0 = lo ? lo.t : 0, t1 = hi ? hi.t : end;
    const piece = s.kind === 'line' ? [[this.pointOn(s, t0), this.pointOn(s, t1)]] : this.arcPoly(s.c, s.r, s.a0 + t0, t1 - t0);
    return { id, s, lo, hi, whole: !lo && !hi, piece };
  }

  /** An ellipse, elliptical arc, conic or plain Bezier as a curve with a parameter: {kind, closed, t0, t1, at(t), par(q)}. */
  pcurve(id) {
    const e = this.E[id]; if (!e) return null;
    if (e.type === 'ellipse' || e.type === 'earc') { const G = this.earcOf(e); return { kind: 'el', e, G, closed: G.full, t0: G.t0, t1: G.t0 + G.sweep, at: G.at, par: (q) => G.t0 + wrap(G.par(q) - G.t0) }; }
    if (e.type === 'conic' || (e.type === 'bezier' && !e.knots)) { const K = this.ctlOf(e); return { kind: 'bz', e, K, closed: false, t0: 0, t1: 1, at: K.at, par: (q) => this.paramNear(K, q) }; }
    return null;
  }

  /** Where a parametric curve is crossed by the other curves: [{t, pt, by}] sorted by t.  The crossing found on the
   *  polylines is polished on the true curve against lines and circles. */
  pcrossings(id, pc, whole) {
    const sh = whole || this.shape(id); const out = []; if (!sh) return out;
    for (const oid of Object.keys(this.E)) {
      if (oid === id) continue; const o = this.shape(oid); if (!o) continue;
      for (const q0 of this.shapeCross(sh, o)) {
        let t = pc.par(q0);
        const g = o.kind === 'line' ? (q) => cross(sub(o.b, o.a), sub(q, o.a)) / (dist(o.a, o.b) || 1e-12) : o.kind === 'circ' ? (q) => dist(q, o.c) - o.r : null;
        if (g) { let ta = t - 1e-3, tb = t, ga = g(pc.at(ta)), gb = g(pc.at(tb)); for (let k = 0; k < 8 && Math.abs(gb) > 1e-12 && Math.abs(gb - ga) > 1e-18; k++) { const tn = tb - gb * (tb - ta) / (gb - ga); ta = tb; ga = gb; tb = tn; gb = g(pc.at(tb)); } if (Math.abs(tb - t) < 0.05 && Math.abs(gb) < 1e-6) t = tb; }
        if (pc.closed) t = pc.t0 + wrap(t - pc.t0);
        if (whole || pc.closed || (t > pc.t0 + 1e-6 && t < pc.t1 - 1e-6)) out.push({ t, pt: pc.at(t), by: oid });
      }
    }
    out.sort((x, y) => x.t - y.t);
    return out.filter((x, i) => i === 0 || Math.abs(x.t - out[i - 1].t) > 1e-6);
  }

  ppiece(pc, ta, tb) { const n = Math.max(6, Math.ceil(Math.abs(tb - ta) / (pc.kind === 'el' ? TAU / 120 : 1 / 60))); const pl = []; for (let i = 0; i <= n; i++) pl.push(pc.at(ta + (tb - ta) * i / n)); return segsOf(pl); }

  trimPlanP(id, uv) {
    const pc = this.pcurve(id); if (!pc) return null;
    const cuts = this.pcrossings(id, pc); const tc = pc.par(this.curveNear(id, uv).pt);
    if (pc.closed) {
      if (cuts.length < 2) return { id, pc, whole: true, piece: this.ppiece(pc, pc.t0, pc.t1) };
      const lo = [...cuts].reverse().find((c) => c.t < tc) || cuts[cuts.length - 1], hi = cuts.find((c) => c.t > tc) || cuts[0];
      return { id, pc, lo, hi, piece: this.ppiece(pc, lo.t, lo.t + (wrap(hi.t - lo.t) || TAU)) };
    }
    let lo = null, hi = null; for (const c of cuts) { if (c.t < tc) lo = c; else if (!hi) hi = c; }
    return { id, pc, lo, hi, whole: !lo && !hi, piece: this.ppiece(pc, lo ? lo.t : pc.t0, hi ? hi.t : pc.t1) };
  }

  trimmable(en) { return en.type !== 'spline' && en.type !== 'text' && en.type !== 'image' && !(en.type === 'bezier' && en.knots); }

  move_trim(e, p) {
    const h = this.hitTest(p, { noPoints: true, noAxes: true, only: (en) => this.trimmable(en) });
    const plan = h ? this.trimPlan(h.id, this.toPlane(p.x, p.y)) : null;
    this.setPreview(plan ? { cut: plan.piece } : null);
  }

  down_trim(e, p) {
    const h = this.hitTest(p, { noPoints: true, noAxes: true });
    if (!h) return;
    if (!this.trimmable(this.E[h.id])) { toast(this.E[h.id].type === 'spline' ? 'A spline cannot be trimmed itself (it does cut other curves; Split cuts it at a point)' : 'That cannot be trimmed'); return; }
    const plan = this.trimPlan(h.id, this.toPlane(p.x, p.y)); if (!plan) return;
    this.setPreview(null);
    this.draw((infer) => {
      const id = plan.id; const e2 = this.E[id]; const { lo, hi } = plan;
      if (plan.whole) { this.removeEntities([id]); return; }
      const cut = (x) => { const q = this.addPoint(x.pt[0], x.pt[1]); if (this.ent(x.by) && this.canHold(x.by)) infer({ type: 'coincident', a: q, b: x.by }); return q; };
      this.lengthsOff([id]);
      const drop = (pid) => { if (this.E[pid] && !this.curvesAt(pid).length) delete this.E[pid]; };      // the cut-off end goes with its piece
      const cons = e2.construction ? { construction: true } : {};
      if (plan.pc?.kind === 'el') {
        if (e2.type === 'ellipse') { const a = cut(hi), b = cut(lo); this.E[id] = { type: 'earc', c: e2.c, a: e2.a, b: e2.b, s: a, e: b, ...cons }; }      // the rest of the ellipse (same id)
        else if (lo && hi) { const oldE = e2.e; const q1 = cut(lo), q2 = cut(hi); e2.e = q1; const nid = this.newId('ea'); this.E[nid] = { type: 'earc', c: e2.c, a: e2.a, b: e2.b, s: q2, e: oldE, ...cons }; }
        else if (hi) { const old = e2.s; e2.s = cut(hi); drop(old); }
        else { const old = e2.e; e2.e = cut(lo); drop(old); }
      } else if (plan.pc) {            // conic / Bezier: the pieces that stay are exact sub-curves
        const K = plan.pc.K; const first = e2.type === 'conic' ? e2.a : e2.pts[0], last = e2.type === 'conic' ? e2.b : e2.pts[e2.pts.length - 1];
        if (lo && hi) {
          const q1 = cut(lo), q2 = cut(hi); const B = this.subCurve(K, hi.t, 1);
          const nid = this.newId(PREFIX[e2.type]); this.E[nid] = e2.type === 'conic' ? { type: 'conic', a: q2, b: last, p: q2, rho: 0.5, ...cons } : { type: 'bezier', pts: [q2, last], ...cons };
          this.setCurvePiece(e2, this.subCurve(K, 0, lo.t), first, q1); this.setCurvePiece(this.E[nid], B, q2, last);
        } else if (hi) { const q = cut(hi); this.setCurvePiece(e2, this.subCurve(K, hi.t, 1), q, last); drop(first); }
        else { const q = cut(lo); this.setCurvePiece(e2, this.subCurve(K, 0, lo.t), first, q); drop(last); }
      } else if (e2.type === 'circle') {            // a circle becomes the arc that is left (same id, so its constraints stay)
        const a = cut(hi), b = cut(lo);
        this.E[id] = { type: 'arc', c: e2.c, a, b, ...(e2.construction ? { construction: true } : {}) };
      } else if (lo && hi) {                 // the middle goes: two pieces
        const oldB = e2.b; const q1 = cut(lo), q2 = cut(hi);
        e2.b = q1;
        const nid = this.newId(e2.type === 'line' ? 'l' : 'a');
        this.E[nid] = e2.type === 'line' ? { type: 'line', a: q2, b: oldB } : { type: 'arc', c: e2.c, a: q2, b: oldB };
        if (e2.construction) this.E[nid].construction = true;
        if (e2.type === 'line') infer({ type: 'coincident', a: nid, b: id }); else infer({ type: 'equal', a: nid, b: id });
      } else if (hi) { const old = e2.a; e2.a = cut(hi); drop(old); }
      else { const old = e2.b; e2.b = cut(lo); drop(old); }
    });
  }

  // ------------------------------------------------------------------------------------------ offset
  /** Offset copies of the picked curves at signed distance from the cursor: {d, lines: [...], preview segs, build()}. */
  offsetPlan(items, uv, forced) {
    const shapes = items.map((id) => ({ id, e: this.E[id], s: this.shape(id) })).filter((x) => x.s && x.s.kind !== 'poly');
    const ells = items.filter((id) => this.E[id]?.type === 'ellipse').map((id) => ({ id, e: this.E[id], G: this.earcOf(this.E[id]) }));
    if (!shapes.length) return ells.length ? this.offsetEllipses(ells, uv, forced, { segs: [], shapes: [], off: new Map(), corner: new Map() }) : null;
    // the curve nearest to the cursor decides the side and the distance
    let ref = null, best = Infinity; for (const x of shapes) { const n = this.curveNear(x.id, uv); if (n.d < best) { best = n.d; ref = x; } }
    const sideOf = (x, q) => (x.s.kind === 'line' ? (cross(sub(x.s.b, x.s.a), sub(q, x.s.a)) >= 0 ? 1 : -1) : (dist(q, x.s.c) < x.s.r ? 1 : -1));    // +1 = left of the direction of travel (inside a counter-clockwise arc)
    let d = forced ?? (ref.s.kind === 'line' ? Math.abs(_polDist(uv, ref.s.a, ref.s.b)) : Math.abs(dist(uv, ref.s.c) - ref.s.r));
    if (!(d > 1e-9)) return null;
    // consistent sides along chains: walk through shared end points
    const sign = new Map([[ref.id, sideOf(ref, uv)]]); const queue = [ref];
    const role = (x, pid) => (x.e.a === pid ? 'a' : x.e.b === pid ? 'b' : null);
    while (queue.length) {
      const x = queue.shift(); if (x.e.type === 'circle') continue;
      for (const y of shapes) {
        if (sign.has(y.id) || y.e.type === 'circle') continue;
        for (const pid of [x.e.a, x.e.b]) { const ry = role(y, pid); if (!ry) continue; sign.set(y.id, sign.get(x.id) * (role(x, pid) !== ry ? 1 : -1)); queue.push(y); break; }
      }
    }
    for (const x of shapes) if (!sign.has(x.id)) sign.set(x.id, sideOf(x, uv));
    // offset shapes
    const off = new Map();
    for (const x of shapes) {
      const sg = sign.get(x.id);
      if (x.s.kind === 'line') { const n = mul(perp(unit(sub(x.s.b, x.s.a))), sg * d); off.set(x.id, { kind: 'line', a: add(x.s.a, n), b: add(x.s.b, n) }); }
      else { const r = x.s.r - sg * d; if (r <= 1e-6) return null; off.set(x.id, { ...x.s, r }); }
    }
    // shared corners: where neighbouring offsets meet
    const corner = new Map();           // original point id -> new position
    for (const x of shapes) {
      if (x.e.type === 'circle') continue;
      for (const pid of [x.e.a, x.e.b]) {
        if (corner.has(pid)) continue;
        const others = shapes.filter((y) => y !== x && y.e.type !== 'circle' && role(y, pid));
        const ox = off.get(x.id); const own = ox.kind === 'line' ? (role(x, pid) === 'a' ? ox.a : ox.b) : add(ox.c, mul(unit(sub(this.pt(pid), ox.c)), ox.r));
        if (!others.length) { corner.set(pid + '@' + x.id, own); continue; }
        const oy = off.get(others[0].id); let cands = [];
        if (ox.kind === 'line' && oy.kind === 'line') { const k = lineLine(ox.a, ox.b, oy.a, oy.b); cands = k ? [k.pt] : [own]; }
        else if (ox.kind === 'line') cands = lineCircle(ox.a, ox.b, oy.c, oy.r).map((t) => lerp(ox.a, ox.b, t));
        else if (oy.kind === 'line') cands = lineCircle(oy.a, oy.b, ox.c, ox.r).map((t) => lerp(oy.a, oy.b, t));
        else cands = circleCircle(ox.c, ox.r, oy.c, oy.r);
        cands.sort((p1, p2) => dist(p1, own) - dist(p2, own));
        corner.set(pid, cands[0] || own);
      }
    }
    const endOf = (x, pid) => corner.get(pid) || corner.get(pid + '@' + x.id);
    const segs = [];
    for (const x of shapes) {
      const o = off.get(x.id);
      if (x.e.type === 'circle') segs.push(...this.circlePoly(o.c, o.r));
      else if (x.e.type === 'line') segs.push([endOf(x, x.e.a), endOf(x, x.e.b)]);
      else { const a = endOf(x, x.e.a), b = endOf(x, x.e.b); const a0 = ang(o.c, a); segs.push(...this.arcPoly(o.c, o.r, a0, wrap(ang(o.c, b) - a0) || TAU)); }
    }
    return this.offsetEllipses(ells, uv, d, { d, segs, shapes, off, corner, endOf });
  }

  /** Ellipses in an offset: both semi-axes grow or shrink by the distance (exact along the axes; in between the gap
   *  differs a little, because the true parallel curve of an ellipse is not an ellipse). */
  offsetEllipses(ells, uv, forced, plan) {
    if (!ells.length) return plan;
    let d = forced;
    if (!(d > 0)) { let best = Infinity; for (const x of ells) { const n = this.curveNear(x.id, uv); if (n.d < best) best = n.d; } d = best; }
    if (!(d > 1e-9)) return plan.shapes.length ? plan : null;
    plan.d = d; plan.ells = [];
    for (const x of ells) {
      const G = x.G; const q = sub(uv, G.c); const inside = (dot(q, G.u) / G.A) ** 2 + (dot(q, G.w) / G.B) ** 2 < 1; const sg = inside ? -1 : 1;
      if (G.A + sg * d <= 1e-6 || G.B + sg * d <= 1e-6) continue;
      const sa = dot(sub(this.pt(x.e.a), G.c), G.u) >= 0 ? 1 : -1, sb = dot(sub(this.pt(x.e.b), G.c), G.w) >= 0 ? 1 : -1;
      const a2 = add(G.c, mul(G.u, sa * (G.A + sg * d))), b2 = add(G.c, mul(G.w, sb * (G.B + sg * d)));
      plan.ells.push({ id: x.id, a2, b2 }); plan.segs.push(...this.ellipsePoly(G.c, a2, G.B + sg * d));
    }
    return plan.ells.length || plan.shapes.length ? plan : null;
  }

  move_offset(e, p) {
    const ts = this.ts;
    if (!ts.items?.length) { const h = this.hitTest(p, { noPoints: true, noAxes: true, only: (en) => ['line', 'circle', 'arc', 'ellipse'].includes(en.type) }); this.setHover(h ? { kind: 'ent', id: h.id } : null); return; }
    const plan = this.offsetPlan(ts.items, this.toPlane(p.x, p.y));
    this.setPreview(plan ? { segs: plan.segs } : null);
    this.showReadout(plan ? `offset ${this.fmtLen(plan.d, 2, true)}` : null, p);
  }

  down_offset(e, p) {
    const ts = this.ts;
    if (!ts.items?.length) {
      const h = this.hitTest(p, { noPoints: true, noAxes: true, only: (en) => ['line', 'circle', 'arc', 'ellipse'].includes(en.type) });
      if (!h) { toast('Click the line, circle, arc or ellipse to offset (or select several first)'); return; }
      ts.items = [h.id]; this.setHover(null); this.buildHighlight(); return;
    }
    this.commitOffset(this.offsetPlan(ts.items, this.toPlane(p.x, p.y)));
  }

  typed_offset(vals) {
    const v = vals.d; const n = this.numeric(v); if (!(n > 0)) { toast('Type a plain distance, e.g. 5'); return; }
    this.commitOffset(this.offsetPlan(this.ts.items, this.toPlane(this.cur.x, this.cur.y), n), v);
  }

  commitOffset(plan, expr) {
    if (!plan) return;
    const val = expr || this.lenExpr(plan.d);
    this.draw((infer) => {
      // the first pair carries the distance dimension; every other pair is tied to that gap
      let lead = null; const round2 = []; const group = 'of' + this.newId('k');
      const tie = (nid, oid) => infer({ type: 'offset', a: nid, b: oid, c: lead[0], d: lead[1], group });
      const newPt = new Map(); const np = (key, q) => { if (!newPt.has(key)) newPt.set(key, this.addPoint(q[0], q[1])); return newPt.get(key); };
      for (const x of plan.shapes) {
        const o = plan.off.get(x.id); const cons = x.e.construction ? { construction: true } : {};
        if (x.e.type === 'circle') { const id = this.newId('c'); this.E[id] = { type: 'circle', c: x.e.c, r: o.r, ...cons }; round2.push([id, x.id, o.r > x.s.r]); continue; }
        const ka = plan.corner.has(x.e.a) ? x.e.a : x.e.a + '@' + x.id, kb = plan.corner.has(x.e.b) ? x.e.b : x.e.b + '@' + x.id;
        const a = np(ka, plan.corner.get(ka)), b = np(kb, plan.corner.get(kb));
        if (x.e.type === 'line') {
          const id = this.newId('l'); this.E[id] = { type: 'line', a, b, ...cons };
          const pa = this.pt(a), f = foot(pa, x.s.a, x.s.b); const out = add(lerp(pa, f, 0.5), mul(unit(sub(pa, this.pt(b))), this.px(26)));     // label just past the end of the pair
          infer({ type: 'parallel', a: id, b: x.id });
          if (!lead) { infer({ type: 'distance', a, b: x.id, value: val, pos: [round(out[0], 4), round(out[1], 4)] }); lead = [id, x.id]; } else tie(id, x.id);
        } else { const id = this.newId('a'); this.E[id] = { type: 'arc', c: x.e.c, a, b, ...cons }; round2.push([id, x.id, o.r > x.s.r]); }
      }
      for (const [nid, oid, bigger] of round2) {
        if (lead) { tie(nid, oid); continue; }
        infer({ type: 'distance', a: nid, b: oid, ea: bigger ? 1 : -1, eb: bigger ? -1 : 1, value: val }); lead = [nid, oid];
      }
      // ellipses: same centre and axes, both semi-axes changed by the distance (two short construction lines carry it)
      let ellLead = null;
      for (const x of plan.ells || []) {
        const e0 = this.E[x.id]; const a2 = this.addPoint(...x.a2), b2 = this.addPoint(...x.b2);
        const nid = this.newId('e'); this.E[nid] = { type: 'ellipse', c: e0.c, a: a2, b: b2, ...(e0.construction ? { construction: true } : {}) };
        const la = this.newId('l'); this.E[la] = { type: 'line', a: e0.a, b: a2, construction: true };
        const lb = this.newId('l'); this.E[lb] = { type: 'line', a: e0.b, b: b2, construction: true };
        infer({ type: 'coincident', a: e0.c, b: la, group }); infer({ type: 'coincident', a: e0.c, b: lb, group });
        if (!ellLead) { infer({ type: 'length', a: la, value: val, pos: add(lerp(this.pt(e0.a), x.a2, 0.5), mul(perp(unit(sub(x.a2, this.pt(e0.c)))), this.px(22))).map((v) => round(v, 4)) }); ellLead = la; } else infer({ type: 'equal', a: la, b: ellLead, group });
        infer({ type: 'equal', a: lb, b: ellLead, group });
      }
    }).then(() => { if (this.tool === 'offset') { this.ts = {}; this.setPreview(null); this.showReadout(null); this.clearSelection(); this.buildHighlight(); } });
  }

  // ------------------------------------------------------------------------------------------ mirror
  move_mirror(e, p) { const h = this.hitTest(p, { noPoints: true, only: (en) => en.type === 'line' }); this.setHover(h && this.ent(h.id).type === 'line' ? { kind: 'ent', id: h.id } : null); }

  down_mirror(e, p) {
    const ts = this.ts; const items = (ts.items || []).filter((id) => this.E[id]);
    if (!items.length) { toast('Select what to mirror first (click or box-select), then choose Mirror and click the mirror line'); this.setTool('select'); return; }
    const h = this.hitTest(p, { noPoints: true, only: (en) => en.type === 'line' });
    if (!h || this.ent(h.id)?.type !== 'line') { toast('Click the line to mirror about'); return; }
    const axis = h.id; const L = this.ent(axis); const A = this.pt(L.a), B = this.pt(L.b);
    const refl = (q) => { const f = foot(q, A, B); return [2 * f[0] - q[0], 2 * f[1] - q[1]]; };
    this.draw(() => {
      const map = new Map();
      const mp = (pid) => {
        if (map.has(pid)) return map.get(pid);
        const q = this.pt(pid); const f = foot(q, A, B);
        let id = pid;
        if (dist(q, f) > 1e-7 || IMPLICIT[pid]) { const m = refl(q); id = this.addPoint(m[0], m[1]); this.addCon({ type: 'symmetric', a: pid, b: id, line: axis }); }
        map.set(pid, id); return id;
      };
      let n = 0;
      for (const id of items) {
        if (id === axis) continue; const e2 = this.E[id]; if (!e2) continue;
        const keep = e2.construction ? { construction: true } : {};
        if (e2.type === 'point') { if (!this.curvesAt(id).length) { mp(id); n++; } continue; }
        if (e2.type === 'line') { const nid = this.newId('l'); this.E[nid] = { type: 'line', a: mp(e2.a), b: mp(e2.b), ...keep }; }
        else if (e2.type === 'circle') { const nid = this.newId('c'); this.E[nid] = { type: 'circle', c: mp(e2.c), r: e2.r, ...keep }; this.addCon({ type: 'equal', a: id, b: nid }); }
        else if (e2.type === 'arc') { const nid = this.newId('a'); this.E[nid] = { type: 'arc', c: mp(e2.c), a: mp(e2.b), b: mp(e2.a), ...keep }; }
        else if (e2.type === 'spline') { const nid = this.newId('s'); this.E[nid] = { type: 'spline', pts: e2.pts.map(mp), closed: !!e2.closed, ...(e2.tan ? { tan: Object.fromEntries(Object.entries(e2.tan).map(([k, h]) => [mp(k), mp(h)])) } : {}), ...keep }; }
        else if (e2.type === 'ellipse') { const nid = this.newId('e'); this.E[nid] = { type: 'ellipse', c: mp(e2.c), a: mp(e2.a), b: mp(e2.b), ...keep }; }
        else if (e2.type === 'earc') { const nid = this.newId('ea'); this.E[nid] = { type: 'earc', c: mp(e2.c), a: mp(e2.a), b: mp(e2.b), s: mp(e2.e), e: mp(e2.s), ...keep }; }
        else if (e2.type === 'conic') { const nid = this.newId('cn'); this.E[nid] = { type: 'conic', a: mp(e2.a), b: mp(e2.b), p: mp(e2.p), rho: e2.rho ?? 0.5, ...keep }; }
        else if (e2.type === 'bezier') { const nid = this.newId('bz'); this.E[nid] = { ...clone(e2), pts: e2.pts.map(mp) }; }
        else continue;                 // text and pictures are not mirrored
        n++;
      }
      if (!n) return false;
    }).then(() => { if (this.tool === 'mirror') this.setTool('select'); });
  }

  // ------------------------------------------------------------------------------------------ use / project model geometry
  /** main.js asks which kind a viewport hit counts as: only model edges and corners, and only while the Use tool is on. */
  pickKind(hit) {
    if (!this.active) return hit.kind;
    if (this.pickAllow) return this.pickAllow.includes(hit.kind) ? hit.kind : null;
    return this.tool === 'use' && USE_KINDS.includes(hit.kind) ? hit.kind : null;
  }

  toLocal(w) {
    const pl = this.plane; const o = pl.origin, x = pl.x, n = pl.normal; const y = [n[1] * x[2] - n[2] * x[1], n[2] * x[0] - n[0] * x[2], n[0] * x[1] - n[1] * x[0]];
    const d = [w[0] - o[0], w[1] - o[1], w[2] - o[2]];
    return [d[0] * x[0] + d[1] * x[1] + d[2] * x[2], d[0] * y[0] + d[1] * y[1] + d[2] * y[2]];
  }

  /** Bring what a viewport hit shows (model corner / edge, point / curve of another sketch) into the sketch as fixed
   *  reference geometry that follows the model.  Call inside apply().  -> {id, had: it was there already} or {error}.
   *  o.construction: a reference to constrain to only (dashed, never part of a region). */
  projectHit(hit, o = {}) {
    const ref = this.app.refFromHit(hit); const sh = ref ? this.extShape(hit) : null;
    if (!sh) return { error: 'That cannot be projected into the sketch' };
    const key = JSON.stringify(ref);
    const have = Object.entries(this.E).find(([, x]) => x.ref && !x.at && !x.sil && JSON.stringify(x.ref) === key);
    if (have) return { id: have[0], had: true };
    const fixedPt = (q) => { const id = this.newId('p'); this.E[id] = { type: 'point', x: q[0], y: q[1], fixed: true }; return id; };
    const extra = o.construction ? { construction: true } : {};
    let id;
    if (sh.kind === 'point') { id = this.newId('p'); this.E[id] = { type: 'point', x: sh.p[0], y: sh.p[1], fixed: true, ref }; }
    else if (sh.kind === 'line') { id = this.newId('l'); this.E[id] = { type: 'line', a: fixedPt(sh.a), b: fixedPt(sh.b), ref, ...extra }; }
    else if (sh.kind === 'circ' && sh.full) { id = this.newId('c'); this.E[id] = { type: 'circle', c: fixedPt(sh.c), r: sh.r, fixed: true, ref, ...extra }; }
    else if (sh.kind === 'circ') { id = this.newId('a'); this.E[id] = { type: 'arc', c: fixedPt(sh.c), a: fixedPt(sh.pa), b: fixedPt(sh.pb), ref, ...(sh.ccw ? {} : { rev: true }), ...extra }; }
    else if (sh.kind === 'ellipse') { id = this.newId('e'); this.E[id] = { type: 'ellipse', c: fixedPt(sh.c), a: fixedPt(sh.a), b: fixedPt(sh.b), ref, ...extra }; }
    else if (sh.earc) { const g = sh.earc; id = this.newId('ea'); this.E[id] = { type: 'earc', c: fixedPt(g.c), a: fixedPt(g.a), b: fixedPt(g.b), s: fixedPt(g.s), e: fixedPt(g.e), ref, ...extra }; }
    else return { error: 'Only straight edges, circles and arcs (also seen at an angle) can be projected, not splines' };
    return { id };
  }

  /** The outside geometry a snap landed on, as an entity of this sketch (inside apply): x = {hit, at: 'center' | 'mid' | undefined}. */
  projectExt(x) {
    if (!x.at) return this.projectHit(x.hit, { construction: true }).id || null;
    const ref = this.app.refFromHit(x.hit); const sh = ref ? this.extShape(x.hit) : null; if (!sh) return null;
    const q = x.at === 'mid' ? (sh.kind === 'line' ? lerp(sh.a, sh.b, 0.5) : null) : sh.c; if (!q) return null;
    const key = JSON.stringify(ref);
    const have = Object.entries(this.E).find(([, e]) => e.type === 'point' && e.at === x.at && e.ref && JSON.stringify(e.ref) === key);
    if (have) return have[0];
    const id = this.newId('p'); this.E[id] = { type: 'point', x: q[0], y: q[1], fixed: true, ref, at: x.at };
    return id;
  }

  down_use(e, p) {
    const vp = this.app.viewport; const hit = vp.pick(p.x, p.y);
    if (!hit) { toast('Click an edge, a corner or a face of the model, or a curve of another sketch'); return; }
    if (hit.kind === 'face') { this.useFace(hit); return; }
    let msg = null;
    this.apply(() => {
      const r = this.projectHit(hit);
      if (r.error) { msg = r.error; return false; }
      if (r.had) { if (this.E[r.id].construction) { delete this.E[r.id].construction; return undefined; } msg = 'That is already in the sketch'; return false; }
      return undefined;
    }).then((r) => { if (!r && msg) toast(msg); });
  }

  /** Use on a face: all of its edges; for a cylinder seen from the side, its two silhouette lines. */
  useFace(hit) {
    const vp = this.app.viewport; const bv = vp.bodies.get(hit.body); const m = bv?.header.faces[hit.index]; if (!m) return;
    const n = this.plane.normal; let added = 0, skipped = 0;
    this.apply(() => {
      const axis = m.axis?.dir || (Array.isArray(m.axis) ? m.axis : null);
      if (m.type === 'cylinder' && axis && Math.abs(dot3(axis, n)) < 0.999) {
        const ref = this.app.refFromHit(hit); const key = JSON.stringify(ref);
        const o = m.axis.origin || m.center || m.c; const R = m.r;
        const sd = [axis[1] * n[2] - axis[2] * n[1], axis[2] * n[0] - axis[0] * n[2], axis[0] * n[1] - axis[1] * n[0]]; const sl = Math.hypot(...sd) || 1;
        // extent of the face along its axis: from its mesh
        const [f0, fc] = bv.header.face_ranges[hit.index]; const P = bv.arrays.positions, I = bv.arrays.indices; let lo = Infinity, hi = -Infinity;
        for (let t = f0 * 3; t < (f0 + fc) * 3; t++) { const k = I[t] * 3; const d = (P[k] - o[0]) * axis[0] + (P[k + 1] - o[1]) * axis[1] + (P[k + 2] - o[2]) * axis[2]; lo = Math.min(lo, d); hi = Math.max(hi, d); }
        for (const sgn of [1, -1]) {
          if (Object.values(this.E).some((x) => x.sil === sgn && x.ref && JSON.stringify(x.ref) === key)) { skipped++; continue; }
          const at = (t) => this.toLocal([0, 1, 2].map((k) => o[k] + axis[k] * t + sgn * R * sd[k] / sl));
          const a = at(lo), b = at(hi); if (dist(a, b) < 1e-6) continue;
          const pa = this.newId('p'); this.E[pa] = { type: 'point', x: a[0], y: a[1], fixed: true };
          const pb = this.newId('p'); this.E[pb] = { type: 'point', x: b[0], y: b[1], fixed: true };
          this.E[this.newId('l')] = { type: 'line', a: pa, b: pb, ref, sil: sgn }; added++;
        }
      }
      bv.header.edges.forEach((em, i) => {
        if (!(em.faces || []).includes(m.name)) return;
        const r = this.projectHit({ kind: 'edge', body: hit.body, index: i });
        if (r.error) skipped++; else if (r.had) { if (this.E[r.id].construction) { delete this.E[r.id].construction; added++; } } else added++;
      });
      if (!added) return false;
      return undefined;
    }).then((r) => {
      if (!r && !added) toast(skipped ? 'The edges of that face cannot be projected (or are in the sketch already)' : 'Nothing to project from that face');
      else if (r && skipped) toast(`${skipped} edge${skipped === 1 ? '' : 's'} of that face could not be projected`);
    });
  }

  // ------------------------------------------------------------------------------------------ dimensions
  /** The dimension the picks ask for when its label is at plane point L (the place decides horizontal / vertical / aligned
   *  and which angle), without value: a constraint object, or null if the picks are not enough yet. */
  dimCandidate(picks, L) {
    const T = (id) => this.ent(id)?.type; const circ = (id) => T(id) === 'circle' || T(id) === 'arc';
    const centre = (id) => (circ(id) ? this.ent(id).c : id);
    const between = (pa, pb) => {
      const A = this.pt(pa), B = this.pt(pb); const dx = Math.abs(A[0] - B[0]), dy = Math.abs(A[1] - B[1]); const m = this.px(4);
      if (dx > m && dy > m) {
        const inX = L[0] > Math.min(A[0], B[0]) && L[0] < Math.max(A[0], B[0]), inY = L[1] > Math.min(A[1], B[1]) && L[1] < Math.max(A[1], B[1]);
        if (inX && !inY) return { type: 'hdistance', a: pa, b: pb };
        if (inY && !inX) return { type: 'vdistance', a: pa, b: pb };
      }
      return { type: 'distance', a: pa, b: pb };
    };
    if (picks.length === 1) {
      const id = picks[0], t = T(id);
      if (t === 'line') { const e = this.ent(id); if (e.implicit) return null; const c = between(e.a, e.b); return c.type === 'distance' ? { type: 'length', a: id } : c; }
      if (t === 'circle') return { type: 'diameter', a: id };
      if (t === 'arc') return { type: 'radius', a: id };
      return null;
    }
    if (picks.length !== 2) return null;
    let [a, b] = picks; let ta = T(a), tb = T(b);
    if (ta === 'line' && tb !== 'line') { [a, b, ta, tb] = [b, a, tb, ta]; }
    if (ta === 'line' && tb === 'line') {
      const la = this.ent(a), lb = this.ent(b); const a0 = this.pt(la.a), a1 = this.pt(la.b), b0 = this.pt(lb.a), b1 = this.pt(lb.b);
      const d1 = unit(sub(a1, a0)), d2 = unit(sub(b1, b0));
      if (Math.abs(cross(d1, d2)) < 1e-6) {
        const c0 = lb.implicit ? { type: 'distance', a: la.a, b } : { type: 'distance', a: lb.a, b: a };
        return this.acrossCentre(c0, L);
      }
      const X = lineLine(a0, a1, b0, b1).pt; const w = sub(L, X); const den = cross(d1, d2);
      const al = cross(w, d2) / den, be = cross(d1, w) / den;           // w = al * d1 + be * d2: the sector the label is in
      const c = { type: 'angle', a, b }; if (al < 0) c.ra = true; if (be < 0) c.rb = true; return c;
    }
    const rim = this.ts?.rim || {}; const cen = (id) => this.pt(centre(id)); const rad = (id) => { const e = this.ent(id); return e.type === 'circle' ? e.r : dist(this.pt(e.c), this.pt(e.a)); };
    if (![ta, tb].every((t) => ['point', 'line', 'circle', 'arc'].includes(t))) return null;
    if (tb === 'line') {
      if (circ(a) && rim[a]) {          // to the side of the circle that was clicked: towards the line (near) or away from it (far)
        const L2 = this.ent(b); const f = foot(cen(a), this.pt(L2.a), this.pt(L2.b));
        return { type: 'distance', a, b, ea: dot(sub(rim[a], cen(a)), sub(cen(a), f)) > 0 ? 1 : -1 };
      }
      return this.acrossCentre({ type: 'distance', a: centre(a), b }, L);
    }
    if ((circ(a) && rim[a]) || (circ(b) && rim[b])) {
      const ca = cen(a), cb = cen(b); const c = { type: 'distance', a: circ(a) && rim[a] ? a : centre(a), b: circ(b) && rim[b] ? b : centre(b) };
      if (dist(ca, cb) < 1e-9) { if (!(circ(a) && circ(b) && rim[a] && rim[b])) return null; const big = rad(a) >= rad(b); c.ea = big ? 1 : -1; c.eb = big ? -1 : 1; return c; }
      if (circ(a) && rim[a]) c.ea = dot(sub(rim[a], ca), sub(ca, cb)) > 0 ? 1 : -1;
      if (circ(b) && rim[b]) c.eb = dot(sub(rim[b], cb), sub(cb, ca)) > 0 ? 1 : -1;
      return c;
    }
    const pa = centre(a), pb = centre(b); if (pa === pb) return null;
    return between(pa, pb);
  }

  /** A distance from a point to a construction line (or an axis) whose label is put on the far side of that line is a
   *  diameter across it: twice the distance, as for a turned part (Onshape's "diameter as linear"). */
  acrossCentre(c, L) {
    const ln = this.ent(c.b); const q = this.ent(c.a); if (ln?.type !== 'line' || q?.type !== 'point' || !(ln.construction || ln.implicit) || !L) return c;
    const A = this.pt(ln.a), B = this.pt(ln.b); const side = (x) => cross(sub(B, A), sub(x, A));
    const sp = side(this.pt(c.a)), sl = side(L); if (Math.abs(sp) < 1e-9) return c;
    const f = foot(this.pt(c.a), A, B); const beyond = dist(L, f) > 0 && sp * sl < 0 && Math.abs(sl) / (dist(A, B) || 1) > this.px(10);
    return beyond ? { ...c, dia: true } : c;
  }

  /** Measure a circle-to-something distance to the centre (0), the near side (-1) or the far side (1) of the circle on
   *  end `key` ('a' | 'b') of dimension cid, keeping the size the sketch has now. */
  setDimEdge(cid, key, mode) {
    return this.apply(() => {
      const c = this.C.find((x) => x.id === cid); if (!c) return false;
      const id = c[key]; const e = this.ent(id); const ek = key === 'a' ? 'ea' : 'eb';
      const circle = e?.type === 'circle' || e?.type === 'arc' ? id : Object.entries(this.E).find(([, x]) => (x.type === 'circle' || x.type === 'arc') && x.c === id)?.[0];
      if (!circle) return false;
      if (mode) { c[key] = circle; c[ek] = mode; } else { c[key] = this.E[circle].c; delete c[ek]; }
      if (c.a === c.b) return false;
      delete c.dia; const g = this.dimGeom(c); if (!g || !(g.value > 1e-9)) return false;
      if (!c.driven) c.value = this.lenExpr(g.value);
      return undefined;
    }, { fail: () => 'That measurement does not fit the other constraints' });
  }

    move_dimension(e, p) {
    const ts = this.ts; ts.picks ||= [];
    const h = this.hitTest(p); this.setHover(h ? { kind: 'ent', id: h.id } : null);
    if (!ts.picks.length) return;
    const L = this.toPlane(p.x, p.y); const cand = this.dimCandidate(ts.picks, L);
    const g = cand ? this.dimGeom(cand, L) : null; ts.dimPreview = g;
    if (g) {
      if (!this.pvLabel) { this.pvLabel = el('div', { class: 'sk-dim pv' }); this.labelHost.appendChild(this.pvLabel); }
      this.pvLabel.textContent = this.dimText({ ...cand, value: '0' }, g); this.pvLabel.style.left = p.x + 'px'; this.pvLabel.style.top = p.y + 'px';
    } else { this.pvLabel?.remove(); this.pvLabel = null; }
    this.redraw();
  }

  down_dimension(e, p) {
    const ts = this.ts; ts.picks ||= [];
    const h = this.hitTest(p); const L = this.toPlane(p.x, p.y);
    if (h && ts.picks.length < 2 && !ts.picks.includes(h.id)) {
      const ht = this.ent(h.id).type;
      if (!['point', 'line', 'circle', 'arc'].includes(ht)) { toast(`${TYPE_NAME[ht] || 'This'}: dimension its points (ends, centre, axis ends, control points) instead of the curve`); return; }
      if (e.shiftKey && (ht === 'circle' || ht === 'arc')) (ts.rim ||= {})[h.id] = this.curveNear(h.id, L).pt;       // Shift: measure to the edge, not the centre
      ts.picks.push(h.id); this.buildHighlight(); this.move_dimension(e, p); return;
    }
    const cand = this.dimCandidate(ts.picks, L);
    if (!cand) { if (ts.picks.length) toast('Click a second point, line or circle for this dimension'); return; }
    this.placeDim(cand, L);
  }

  placeDim(cand, L) {
    const g = this.dimGeom(cand, L); if (!g) return;
    const val = cand.type === 'angle' ? String(round(g.value, 2)) : this.lenExpr(g.value); let cid, driven = false;
    this.ts = { picks: [] }; this.pvLabel?.remove(); this.pvLabel = null; this.buildHighlight();
    if (!(g.value > 1e-9) && cand.type !== 'angle') { toast('That distance is zero here: there is nothing to dimension'); return; }
    this.apply(() => { cid = this.addCon({ ...cand, value: val, pos: [round(L[0], 4), round(L[1], 4)] }); }, {
      fix: (r) => {                // a dimension the sketch already determines would over-define it: keep it as a driven one
        if (r && !r.error && (r.redundant || []).includes(cid)) { const c = this.C.find((x) => x.id === cid); c.driven = true; driven = true; return true; }
        return false;
      },
    }).then((r) => {
      if (!r) return;
      if (driven) toast('The sketch already fixes that size, so this was added as a driven (reference) dimension');
      else this.openEditor(cid);
    });
  }

  /** Edit a dimension's value in place (expression as typed: 12, 1/4 in, #width / 2). */
  openEditor(cid, onApplied) {
    this.closeEditor(true);
    const c = this.C.find((x) => x.id === cid); if (!c) return;
    if (c.driven) { toast('A driven dimension follows the sketch. Right-click it to make it driving.'); return; }
    let lab = this.labels.get(cid); if (!lab) { this.buildLabels(); lab = this.labels.get(cid); } if (!lab) return;
    const inp = el('input', { type: 'text', value: String(c.value ?? ''), spellcheck: false });
    inp.style.width = Math.max(70, String(c.value ?? '').length * 7.6 + 26) + 'px';
    lab.textContent = ''; lab.appendChild(inp); lab.classList.add('editing');
    const done = (applyIt) => {
      if (this.editor?.inp !== inp) return null;
      this.editor = null; const v = inp.value.trim(); this.enterGuard = performance.now();
      inp.remove(); lab.classList.remove('editing'); this.buildLabels();
      if (this.active && document.activeElement === document.body) this.app.viewport.canvas.focus();
      if (applyIt && v && v !== String(c.value)) return this.setDimValue(cid, v).then((r) => { if (r) onApplied?.(v); return r; });
      if (applyIt && v) onApplied?.(v);
      return null;
    };
    inp.onkeydown = (e) => {
      e.stopPropagation();
      if (e.key === 'Enter') { e.preventDefault(); done(true); this.app.viewport.canvas.focus(); }
      else if (e.key === 'Escape') { e.preventDefault(); done(false); this.app.viewport.canvas.focus(); }
      else if (e.key === 'Tab') {            // on to the next dimension (Shift+Tab: the one before)
        e.preventDefault();
        const dims = this.C.filter((x) => DIMS.has(x.type) && !x.driven).map((x) => x.id); const i = dims.indexOf(cid);
        const next = dims.length > 1 ? dims[(i + (e.shiftKey ? dims.length - 1 : 1)) % dims.length] : null;
        Promise.resolve(done(true)).then(() => { if (next && this.active && this.C.some((x) => x.id === next)) this.openEditor(next); else this.app.viewport.canvas.focus(); });
      }
    };
    inp.oninput = () => { inp.style.width = Math.max(70, inp.value.length * 7.6 + 26) + 'px'; };
    inp.onblur = () => done(true);
    inp.onpointerdown = (e) => e.stopPropagation(); inp.ondblclick = (e) => e.stopPropagation();
    this.editor = { cid, inp, done };
    inp.focus(); inp.select();
  }

  closeEditor(applyIt) { return this.editor ? this.editor.done(applyIt) : null; }

  setDimValue(cid, v) {
    return this.apply(() => { const c = this.C.find((x) => x.id === cid); if (!c) return false; c.value = v; },
      { fail: (r) => (r?.errors?.length ? r.errors[0].error : `"${v}" does not fit: the other constraints do not allow that size`) });
  }

  // ------------------------------------------------------------------------------------------ constraints
  /** The constraints of `type` that the picked entities ask for, or null if the picks do not fit (yet). */
  conFor(type, ids) {
    const T = (id) => this.ent(id)?.type; const n = ids.length;
    const of = (...ts) => ids.filter((i) => ts.includes(T(i)));
    const pts = of('point'), lines = of('line'), circs = of('circle', 'arc'), ells = of('ellipse', 'earc');
    const open = of('line', 'arc', 'earc', 'conic', 'bezier', 'spline');         // curves with ends
    const smooth = of('line', 'circle', 'arc', 'ellipse', 'earc', 'conic', 'bezier', 'spline');
    switch (type) {
      case 'coincident':
        if (n !== 2) return null;
        if (pts.length === 2 || lines.length === 2 || circs.length === 2) return [{ type, a: ids[0], b: ids[1] }];
        if (pts.length === 1 && lines.length + circs.length + ells.length === 1) return [{ type, a: pts[0], b: lines[0] || circs[0] || ells[0] }];
        return null;
      case 'horizontal': case 'vertical':
        if (lines.length && lines.length === n) return lines.map((l) => ({ type, a: l }));
        if (pts.length === 2 && n === 2) return [{ type, a: pts[0], b: pts[1] }];
        return null;
      case 'parallel': return n >= 2 && lines.length === n ? lines.slice(1).map((l) => ({ type, a: lines[0], b: l })) : null;
      case 'perpendicular': return n === 2 && lines.length === 2 ? [{ type, a: lines[0], b: lines[1] }] : null;
      case 'tangent': {
        if (n !== 2 || smooth.length !== 2 || lines.length === 2) return null;
        const basic = lines.length + circs.length === 2, lineEll = lines.length === 1 && ells.length === 1;
        return basic || lineEll || this.meetPoint(ids[0], ids[1]) ? [{ type, a: ids[0], b: ids[1] }] : null;
      }
      case 'normal': {
        if (n !== 2 || smooth.length !== 2) return null;
        if (lines.length === 1 && circs.length === 1) return [{ type, a: lines[0], b: circs[0] }];
        return lines.length < 2 && this.meetPoint(ids[0], ids[1]) ? [{ type, a: ids[0], b: ids[1] }] : null;
      }
      case 'curvature': {
        if (n !== 2 || smooth.length !== 2 || !of('conic', 'bezier').length || of('ellipse', 'earc', 'spline').length) return null;
        return this.meetPoint(ids[0], ids[1]) ? [{ type, a: ids[0], b: ids[1] }] : null;
      }
      case 'quadrant': {
        if (n !== 2 || pts.length !== 1 || circs.length + ells.length !== 1) return null;
        const cv = circs[0] || ells[0]; return [{ type, a: pts[0], b: cv, q: this.nearQuadrant(cv, this.pt(pts[0])).q }];
      }
      case 'equal':
        if (n < 2) return null;
        return lines.length === n || circs.length === n || ells.length === n ? ids.slice(1).map((x) => ({ type, a: ids[0], b: x })) : null;
      case 'midpoint': { if (n !== 2 || pts.length !== 1) return null; const o = ids.find((i) => i !== pts[0]); return T(o) === 'line' || T(o) === 'arc' ? [{ type, a: pts[0], b: o }] : null; }
      case 'concentric': return n === 2 && circs.length + ells.length >= 1 && circs.length + ells.length + pts.length === 2 ? [{ type, a: ids[0], b: ids[1] }] : null;
      case 'symmetric': {
        if (n !== 3 || lines.length < 1) return null;
        if (pts.length === 2 && lines.length === 1) return [{ type, a: pts[0], b: pts[1], line: lines[0] }];
        return this.symmetricCurves(ids);
      }
      case 'fix': { const real = ids.filter((i) => this.E[i]); return real.length ? real.map((a) => ({ type, a })) : null; }
      default: return null;
    }
  }

  /** The point where two curves meet end to end (a shared end point, or two ends tied by a coincident constraint, or an
   *  end of one held on the other), as the solver sees it; null when they do not meet. */
  meetPoint(a, b) {
    const ea = this.endsOf(this.ent(a)), eb = this.endsOf(this.ent(b));
    const splineAll = (id, ends) => (this.ent(id)?.type === 'spline' ? this.ent(id).pts : ends);
    for (const q of splineAll(a, ea)) if (splineAll(b, eb).includes(q)) return q;
    for (const c of this.C) {
      if (c.type !== 'coincident' && c.type !== 'pointonline') continue;
      if ((ea.includes(c.a) && eb.includes(c.b)) || (ea.includes(c.b) && eb.includes(c.a))) return ea.includes(c.a) ? c.a : c.b;
      if ((c.a === b || c.b === b) && ea.includes(c.a === b ? c.b : c.a) && this.canHold(b)) return c.a === b ? c.b : c.a;
      if ((c.a === a || c.b === a) && eb.includes(c.a === a ? c.b : c.a) && this.canHold(a)) return c.a === a ? c.b : c.a;
    }
    return null;
  }

  /** The quadrant of circle / arc / ellipse id nearest to plane point q: {q: 0..3, pt}. */
  nearQuadrant(id, q) {
    const e = this.ent(id); const c = this.pt(e.c); let cands;
    if (e.type === 'circle' || e.type === 'arc') { const r = e.type === 'circle' ? e.r : dist(c, this.pt(e.a)); cands = [[1, 0], [0, 1], [-1, 0], [0, -1]].map((d) => add(c, mul(d, r))); }
    else { const a = this.pt(e.a), b = this.pt(e.b); cands = [a, b, sub(mul(c, 2), a), sub(mul(c, 2), b)]; }
    let best = 0; cands.forEach((x, i) => { if (dist(x, q) < dist(cands[best], q)) best = i; });
    return { q: best, pt: cands[best] };
  }

  /** Symmetric for whole curves: two lines / circles / arcs / ellipses and the mirror line.  The points that mirror
   *  onto each other are tied pair by pair (one group, so the relation is selected and deleted as one). */
  symmetricCurves(ids) {
    const T = (id) => this.ent(id)?.type; const fam = (t) => (t === 'circle' ? 'c' : t === 'arc' ? 'a' : t === 'ellipse' || t === 'earc' ? 'e' : t);
    // with three lines picked, the mirror line is the one the other two are most nearly mirror images about
    const miss = (axis) => {
      const [x, y] = ids.filter((i) => i !== axis); const L = this.ent(axis); const A = this.pt(L.a), B = this.pt(L.b); if (dist(A, B) < 1e-9) return Infinity;
      const refl = (q) => { const f = foot(q, A, B); return [2 * f[0] - q[0], 2 * f[1] - q[1]]; };
      const py = this.pointsOf(this.ent(y)).map((q) => this.pt(q)); if (!py.length) return Infinity;
      return this.pointsOf(this.ent(x)).reduce((s, q) => s + Math.min(...py.map((w) => dist(refl(this.pt(q)), w))), 0);
    };
    for (const axis of ids.filter((i) => T(i) === 'line').sort((a, b) => miss(a) - miss(b))) {
      const [x, y] = ids.filter((i) => i !== axis); if (!x || !y || fam(T(x)) !== fam(T(y)) || T(x) === 'point' || T(x) !== T(y)) continue;
      const L = this.ent(axis); const A = this.pt(L.a), B = this.pt(L.b); const refl = (q) => { const f = foot(q, A, B); return [2 * f[0] - q[0], 2 * f[1] - q[1]]; };
      const ex = this.ent(x), ey = this.ent(y); const group = 'sy' + x + '_' + y; const out = []; const used = new Set();
      const pair = (pa, cands) => {       // the point of the other curve nearest to the mirror image of pa
        const m = refl(this.pt(pa)); const free = cands.filter((q) => !used.has(q)); if (!free.length) return;
        const pb = free.reduce((b0, q) => (dist(this.pt(q), m) < dist(this.pt(b0), m) ? q : b0)); used.add(pb);
        if (pa !== pb) out.push({ type: 'symmetric', a: pa, b: pb, line: axis, group });
      };
      if (T(x) === 'line') { pair(ex.a, [ey.a, ey.b]); pair(ex.b, [ey.a, ey.b]); }
      else if (T(x) === 'circle') { pair(ex.c, [ey.c]); out.push({ type: 'equal', a: x, b: y, group }); }
      else if (T(x) === 'arc') { pair(ex.c, [ey.c]); pair(ex.a, [ey.a, ey.b]); pair(ex.b, [ey.a, ey.b]); }
      else if (T(x) === 'ellipse') { pair(ex.c, [ey.c]); out.push({ type: 'equal', a: x, b: y, group }); const m = refl(this.pt(ex.a)); const c2 = this.pt(ey.c); if (Math.abs(cross(sub(m, c2), sub(this.pt(ey.a), c2))) < 0.5 * dist(m, c2) * dist(this.pt(ey.a), c2)) pair(ex.a, [ey.a]); }
      else if (T(x) === 'earc') { pair(ex.c, [ey.c]); pair(ex.s, [ey.s, ey.e]); pair(ex.e, [ey.s, ey.e]); out.push({ type: 'equal', a: x, b: y, group }); }
      else continue;
      if (out.length) return out;
    }
    return null;
  }

  /** Toolbar / shortcut: apply to the selection when it fits, otherwise switch to picking for this constraint. */
  constrain(type) {
    if (!this.active || !CONSTRAINTS[type]) return;
    const ids = [...this.selE].filter((id) => this.ent(id)); const cons = ids.length ? this.conFor(type, ids) : null;
    if (cons) { this.applyCons(type, cons).then((r) => { if (r) this.clearSelection(); }); return; }
    this.setTool('constrain', { type, picks: [] });
  }

  applyCons(type, cons) {
    return this.apply(() => {
      let n = 0;
      for (const c of cons) {
        if (this.C.some((x) => x.type === c.type && x.line === c.line && ((x.a === c.a && x.b === c.b) || (x.a === c.b && x.b === c.a)))) continue;
        if (c.type === 'tangent' || c.type === 'normal' || c.type === 'curvature') {
          // a spline is given a tangent handle where the other curve meets it; curvature takes the place of a tangent
          const m = this.meetPoint(c.a, c.b);
          for (const sid of [c.a, c.b]) if (m && this.ent(sid)?.type === 'spline' && this.E[sid].pts.includes(m) && !this.E[sid].tan?.[m]) this.addHandle(sid, m);
          if (c.type === 'curvature') this.C = this.C.filter((x) => !(x.type === 'tangent' && ((x.a === c.a && x.b === c.b) || (x.a === c.b && x.b === c.a))));
        }
        this.addCon(c); n++;
      }
      if (!n) { toast('Already constrained that way'); return false; }
    }, { fail: (r) => (r?.errors?.length ? r.errors[0].error : `${CONSTRAINTS[type].label} does not fit here: it conflicts with the other constraints`) });
  }

  // ---- tangent handles of splines
  /** Direction of a curve's polyline at the vertex nearest to q. */
  dirNear(id, q) {
    const pl = (this.polyCache[id] || this.poly(id)).filter(Boolean); if (pl.length < 2) return [1, 0];
    let b = 0; pl.forEach((x, i) => { if (dist(x, q) < dist(pl[b], q)) b = i; });
    return unit(sub(pl[Math.min(pl.length - 1, b + 1)], pl[Math.max(0, b - 1)]));
  }

  /** Give spline sid a tangent handle at its point pid (inside apply): a point the curve leaves towards, joined to pid
   *  by a construction line, so the direction can be dragged, dimensioned and constrained like any line. */
  addHandle(sid, pid) {
    const e = this.E[sid]; if (e?.type !== 'spline' || !e.pts.includes(pid) || e.tan?.[pid]) return null;
    const P = this.pt(pid); const i = e.pts.indexOf(pid);
    const chords = [e.pts[i - 1], e.pts[i + 1]].filter(Boolean).map((q) => dist(this.pt(q), P));
    const L = Math.max(Math.min(...chords) / 3, this.px(12)); const d = this.dirNear(sid, P);
    const h = this.addPoint(P[0] + d[0] * L, P[1] + d[1] * L);
    (e.tan ||= {})[pid] = h;
    const l = this.newId('l'); this.E[l] = { type: 'line', a: pid, b: h, construction: true, handle: sid };
    return h;
  }

  removeHandle(sid, pid) {
    const e = this.E[sid]; const h = e?.tan?.[pid]; if (!h) return;
    delete e.tan[pid]; if (!Object.keys(e.tan).length) delete e.tan;
    const lines = Object.entries(this.E).filter(([, x]) => x.type === 'line' && ((x.a === pid && x.b === h) || (x.a === h && x.b === pid))).map(([id]) => id);
    this.removeEntities([...lines, h]);
  }

  /** The spline (and fit point) a point belongs to, for the handle commands: {sid, pid, has} or null. */
  splineAt(pid) {
    for (const [sid, e] of Object.entries(this.E)) if (e.type === 'spline' && e.pts.includes(pid)) return { sid, pid, has: !!e.tan?.[pid] };
    return null;
  }

  move_constrain(e, p) {
    const h = this.hitTest(p); this.setHover(h ? { kind: 'ent', id: h.id } : null);
    if (this.ts.type === 'pierce' && this.ts.picks?.length) { const hit = h ? null : this.extPick(p, ['edge', 'skedge']); const at = hit ? this.pierceOf(hit) : null; this.snapNow = at ? { u: at[0], v: at[1], kind: 'int', extHl: hit, tags: [], hl: [] } : null; this.redraw(); }
  }

  /** Plane coordinates with the height above the sketch plane: [u, v, w]. */
  toLocal3(w) { const pl = this.plane; const d = [w[0] - pl.origin[0], w[1] - pl.origin[1], w[2] - pl.origin[2]]; const uv = this.toLocal(w); return [uv[0], uv[1], dot3(d, pl.normal)]; }

  /** Where the model edge / other-sketch curve of a viewport hit passes through this sketch's plane ([u, v]), or null. */
  pierceOf(hit, near) {
    const vp = this.app.viewport; let pl = [];
    if (hit.kind === 'edge') {
      const bv = vp.bodies.get(hit.body); const [s0, cnt] = bv?.header.edge_ranges[hit.index] || [0, 0]; const P = bv?.arrays.edge_positions;
      for (let k = s0; k < s0 + cnt; k++) { if (k === s0) pl.push(this.toLocal3([P[k * 6], P[k * 6 + 1], P[k * 6 + 2]])); pl.push(this.toLocal3([P[k * 6 + 3], P[k * 6 + 4], P[k * 6 + 5]])); }
    } else if (hit.kind === 'skedge') {
      const sv = vp.sketchViews.get(hit.sketch); const e = sv?.sk.entities[hit.id]; if (!e) return null;
      pl = Viewport_curvePoints(vp, e, sv.sk, hit.id).map((q) => this.toLocal3(vp.planeToWorld(sv.sk.plane, q[0], q[1]).toArray()));
    }
    let best = null;
    for (let i = 0; i + 1 < pl.length; i++) {
      const a = pl[i], b = pl[i + 1]; if ((a[2] > 0) === (b[2] > 0) && Math.abs(a[2]) > 1e-9 && Math.abs(b[2]) > 1e-9) continue;
      const t = Math.abs(a[2] - b[2]) < 1e-12 ? 0 : a[2] / (a[2] - b[2]); const q = [a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t];
      if (!best || (near && dist(q, near) < dist(best, near))) best = q;
    }
    return best;
  }

  pickPierce(h, p) {
    const ts = this.ts;
    if (!ts.picks.length) {
      if (!h || this.ent(h.id)?.type !== 'point' || !this.E[h.id]) { toast('Pierce: first click the sketch point (then the edge that passes through the plane)'); return; }
      ts.picks = [h.id]; this.buildHighlight(); this.redraw(); return;
    }
    const hit = this.extPick(p, ['edge', 'skedge']); const pid = ts.picks[0];
    const at = hit ? this.pierceOf(hit, this.toPlane(p.x, p.y)) : null;
    if (!at) { toast(hit ? 'That edge does not pass through the sketch plane' : 'Pierce: click a model edge (or a curve of another sketch) that passes through the sketch plane'); return; }
    const ref = this.app.refFromHit(hit); ts.picks = []; this.snapNow = null;
    this.apply(() => {
      if (!ref) return false;
      const key = JSON.stringify(ref);
      let rid = Object.entries(this.E).find(([, x]) => x.type === 'point' && x.at === 'pierce' && x.ref && JSON.stringify(x.ref) === key && dist([x.x, x.y], at) < 1e-6)?.[0];
      if (!rid) { rid = this.newId('p'); this.E[rid] = { type: 'point', x: at[0], y: at[1], fixed: true, ref, at: 'pierce' }; }
      if (this.hasCon('coincident', pid, rid)) return false;
      this.addCon({ type: 'coincident', a: pid, b: rid, pierce: true });
      return undefined;
    }, { fail: () => 'Pierce does not fit here: the point cannot reach that edge' }).then(() => { this.buildHighlight(); this.redraw(); });
  }

  down_constrain(e, p) {
    const ts = this.ts; ts.picks ||= []; const h = this.hitTest(p);
    if (ts.type === 'pierce') { this.pickPierce(h, p); return; }
    if (!h) { ts.picks = []; this.buildHighlight(); return; }
    if (ts.picks.includes(h.id)) return;
    ts.picks.push(h.id);
    const cons = this.conFor(ts.type, ts.picks); const max = ts.type === 'symmetric' ? 3 : ts.type === 'fix' ? 1 : 2;
    if (cons) { ts.picks = []; this.applyCons(ts.type, cons); }
    else if (ts.picks.length >= max) { toast(`${CONSTRAINTS[ts.type].label}: ${CONSTRAINTS[ts.type].hint}`); ts.picks = []; }
    this.buildHighlight(); this.redraw();
  }

  // ------------------------------------------------------------------------------------------ ellipse
  /** Semi-axis across c -> a of the ellipse (centre c, axis end a) that passes through q. */
  ellipseB(c, a, q) {
    const u = unit(sub(a, c)); const A = dist(a, c) || 1e-12; const d = sub(q, c); const x = dot(d, u), y = Math.abs(cross(u, d));
    const k = 1 - (x / A) ** 2; return k > 0.04 ? y / Math.sqrt(k) : y;
  }
  ellipsePoly(c, a, B, n = 96) { const u = unit(sub(a, c)), w = perp(u), A = dist(a, c); const at = (t) => add(c, add(mul(u, A * Math.cos(t)), mul(w, B * Math.sin(t)))); const segs = []; let prev = at(0); for (let i = 1; i <= n; i++) { const q = at(i / n * TAU); segs.push([prev, q]); prev = q; } return segs; }

  move_ellipse(e, p) {
    const ts = this.ts; const s = this.snapNow = this.snapAt(p, e, ts.stage === 1 ? { from: ts.fromUV } : {}); const q = [s.u, s.v];
    if (!ts.stage) { this.redraw(); return; }
    const c = ts.fromUV;
    if (ts.stage === 1) { this.setPreview({ dashed: [[c, q]], pts: [c, q] }); this.showReadout(`${this.fmtLen(2 * dist(c, q), 2, true)}`, p); return; }
    const B = Math.max(this.ellipseB(c, ts.aUV, q), this.px(1)); const w = perp(unit(sub(ts.aUV, c)));
    this.setPreview({ segs: this.ellipsePoly(c, ts.aUV, B), dashed: [[sub(c, sub(ts.aUV, c)), ts.aUV], [sub(c, mul(w, B)), add(c, mul(w, B))]], pts: [c, ts.aUV] });
    this.showReadout(`${this.fmtLen(2 * dist(c, ts.aUV), 2)} × ${this.fmtLen(2 * B, 2, true)}`, p);
  }

  down_ellipse(e, p) {
    const ts = this.ts; if (ts.busy) return;
    const s = this.snapAt(p, e, ts.stage === 1 ? { from: ts.fromUV } : {}); const q = [s.u, s.v];
    if (!ts.stage) { this.begin(s); return; }
    const c0 = ts.fromUV;
    if (ts.stage === 1) { if (dist(c0, q) * this.pxmm < 3) return; ts.stage = 2; ts.aSnap = s; ts.aUV = q; return; }
    this.commitEllipse(this.ellipseB(c0, ts.aUV, q), q, s);
  }

  commitEllipse(B, q, s, bExpr) {
    const ts = this.ts; const c0 = ts.fromUV; if (B * this.pxmm < 2) return;
    const u = unit(sub(ts.aUV, c0)); const side = cross(u, sub(q, c0)) >= 0 ? 1 : -1; const bq = add(c0, mul(perp(u), side * B));
    ts.busy = true;
    return this.draw((infer) => {
      const c = this.pointFor(ts.start), a = this.pointFor(ts.aSnap); if (c === a) return false;
      const b = this.addPoint(bq[0], bq[1]);
      const id = this.addCurve('e', { type: 'ellipse', c, a, b });
      if (ts.aSnap.axis === 'h') infer({ type: 'horizontal', a: c, b: a }); else if (ts.aSnap.axis === 'v') infer({ type: 'vertical', a: c, b: a });
      if (s) this.rimCons(s, id, infer, [c, a, b]);
      if (ts.aExpr) this.addCon({ type: 'distance', a: c, b: a, value: ts.aExpr });
      if (bExpr) this.addCon({ type: 'distance', a: c, b, value: bExpr });
      return undefined;
    }).then(this.finishDraw(ts));
  }

  typed_ellipse(vals) {
    const ts = this.ts; const c = ts.fromUV;
    if (ts.stage === 1 && vals.a) {
      const A = this.numeric(vals.a); const s = this.snapAt(this.cur, this.curEv, { from: c });
      const d = dist([s.u, s.v], c) > 1e-9 ? unit(sub([s.u, s.v], c)) : [1, 0]; const q = add(c, mul(d, A > 0 ? A : this.px(40)));
      ts.stage = 2; ts.aSnap = { u: q[0], v: q[1], axis: s.axis, cons: [] }; ts.aUV = q; ts.aExpr = vals.a; delete ts.typed; this.move_ellipse(this.curEv, this.cur);
    } else if (ts.stage === 2 && vals.b) { const B = this.numeric(vals.b); this.commitEllipse(B > 0 ? B : this.px(20), this.toPlane(this.cur.x, this.cur.y), null, vals.b); }
  }

  // ------------------------------------------------------------------------------------------ chamfer
  move_chamfer(e, p) {
    const c = this.cornerAt(p);
    this.snapNow = c ? { u: this.pt(c.pid)[0], v: this.pt(c.pid)[1], kind: 'point', hl: [c.l1, c.l2] } : null; this.redraw();
  }

  down_chamfer(e, p) {
    const c = this.cornerAt(p);
    if (!c) { toast('Click a corner where two curves meet end to end'); return; }
    this.doChamfer(c);
  }

  /** The point of a curve (as a polyline from the corner P) that is the straight distance d away from P. */
  chordPoint(X, P, d) {
    for (let i = 0; i + 1 < X.pl.length; i++) {
      const a = X.pl[i], b = X.pl[i + 1]; const da = dist(a, P), db = dist(b, P);
      if (db >= d && da <= d) { const ts = lineCircle(a, b, P, d).filter((t) => t >= -1e-9 && t <= 1 + 1e-9); if (ts.length) return lerp(a, b, ts[ts.length - 1]); }
    }
    return null;
  }

  doChamfer(k) {
    const C1 = this.E[k.l1], C2 = this.E[k.l2]; if (!this.cornerable(C1) || !this.cornerable(C2)) { toast('A chamfer needs a corner between two curves that meet end to end'); return; }
    const P = this.pt(k.pid); const A = this.fromCorner(k.l1, k.pid), B = this.fromCorner(k.l2, k.qid);
    const d1 = unit(sub(this.alongPoly(A.pl, A.L * 0.02), P)), d2 = unit(sub(this.alongPoly(B.pl, B.L * 0.02), P));
    if (Math.abs(cross(d1, d2)) < 0.02) { toast('Those curves run on smoothly into each other: there is no corner to cut'); return; }
    const room = Math.min(dist(A.pl[A.pl.length - 1], P), dist(B.pl[B.pl.length - 1], P), A.L, B.L);
    const d = this.lastChamfer && this.lastChamfer < room * 0.95 ? this.lastChamfer : this.nice(room * 0.2);
    const T1 = d > 0 ? this.chordPoint(A, P, d) : null, T2 = d > 0 ? this.chordPoint(B, P, d) : null;
    if (!T1 || !T2) { toast('There is no room for a chamfer on that corner'); return; }
    const far = (e, pid) => (e.type === 'line' ? (e.a === pid ? e.b : e.a) : null);
    const o1 = far(C1, k.pid), o2 = far(C2, k.qid);
    const hold = this.canHold(k.l1) && this.canHold(k.l2);        // can the sharp corner stay as a point on both curves?
    let dimA, dimB;
    this.draw(() => {
      const t1 = this.trimEnd(k.l1, k.pid, T1), t2 = this.trimEnd(k.l2, k.qid, T2);
      const nl = this.newId('l'); this.E[nl] = { type: 'line', a: t1, b: t2 }; if (C1.construction && C2.construction) this.E[nl].construction = true;
      if (k.join) this.C = this.C.filter((x) => x.id !== k.join);
      for (const c2 of this.C) if (c2.type === 'length' && ((c2.a === k.l1 && o1) || (c2.a === k.l2 && o2))) { const first = c2.a === k.l1; c2.type = 'distance'; c2.a = first ? o1 : o2; c2.b = k.pid; }
      if (k.qid !== k.pid) { for (const c2 of this.C) for (const f of ['a', 'b', 'line']) if (c2[f] === k.qid) c2[f] = k.pid; if (!this.curvesAt(k.qid).length) delete this.E[k.qid]; }
      if (hold) {
        // the sharp corner stays as a point on both curves: the two chamfer distances are measured from it
        for (const l of [k.l1, k.l2]) if (!this.hasCon('coincident', k.pid, l)) this.addCon({ type: 'coincident', a: k.pid, b: l });
        const off = mul(unit(add(d1, d2)), -this.px(26));
        dimA = this.addCon({ type: 'distance', a: k.pid, b: t1, value: this.lenExpr(d, 6), pos: add(lerp(P, T1, 0.5), off).map((v) => round(v, 4)) });
        dimB = this.addCon({ type: 'distance', a: k.pid, b: t2, value: this.lenExpr(d, 6), pos: add(lerp(P, T2, 0.5), off).map((v) => round(v, 4)) });
      } else if (!this.curvesAt(k.pid).length && !this.C.some((x) => this.refsOf(x).includes(k.pid))) delete this.E[k.pid];
      this.lengthsOff([k.l1, k.l2]);
    }).then((r2) => {
      if (!r2) return;
      if (!hold) { toast('Chamfer added. A conic, Bezier or spline cannot carry the corner point, so the cut is not dimensioned: dimension the new line if it must be exact'); return; }
      if (this.tool === 'chamfer') this.openEditor(dimA, (v) => { const n = this.numeric(v); if (n > 0) this.lastChamfer = n; this.setDimValue(dimB, v); });
    });
  }

  // ------------------------------------------------------------------------------------------ extend
  /** What extending the end of curve id nearest to uv would do: {id, end: 'a'|'b', pid, q, by, piece} or null. */
  extendPlan(id, uv) {
    const e = this.E[id]; const s = this.shape(id); if (!e || !s) return null;
    if (e.type === 'earc') {              // along its ellipse to the next curve in the way
      const pc = this.pcurve(id); const G = pc.G; const tc = pc.par(this.curveNear(id, uv).pt); const end = tc - pc.t0 > G.sweep / 2 ? 'e' : 's';
      const full = []; for (let i = 0; i <= 240; i++) full.push(G.at(i / 240 * TAU));
      let best = null;
      for (const x of this.pcrossings(id, { ...pc, closed: true }, { kind: 'poly', pl: full })) {
        const rel = wrap(x.t - pc.t0); if (rel < G.sweep + 1e-6) continue;          // on the arc itself
        const gap = end === 'e' ? rel - G.sweep : TAU - rel; if (gap > 1e-6 && (!best || gap < best.gap)) best = { gap, q: x.pt, by: x.by };
      }
      if (!best) return null;
      const ta = end === 'e' ? pc.t1 : pc.t0 - best.gap;
      return { id, end, pid: e[end], q: best.q, by: best.by, piece: this.ppiece(pc, ta, ta + best.gap) };
    }
    if (s.kind === 'poly' || s.full) return null;
    const tc = this.paramOn(s, this.curveNear(id, uv).pt); const span = s.kind === 'line' ? 1 : s.sweep;
    const end = tc > span / 2 ? 'b' : 'a'; const pid = e[end];
    const whole = s.kind === 'line' ? { ...s, inf: true } : { ...s, a0: s.a0, sweep: TAU, full: true };
    let best = null;
    for (const oid of Object.keys(this.E)) {
      if (oid === id) continue; const o = this.shape(oid); if (!o) continue;
      for (const q of this.shapeCross(whole, o)) {
        const t = this.paramOn(s, q); let gap;
        if (s.kind === 'line') gap = end === 'b' ? t - 1 : -t; else gap = t > s.sweep ? (end === 'b' ? t - s.sweep : TAU - t) : -1;
        if (gap > 1e-7 && (!best || gap < best.gap)) best = { gap, q, by: oid, t };
      }
    }
    if (!best) return null;
    const from = this.pt(pid);
    const piece = s.kind === 'line' ? [[from, best.q]] : (end === 'b' ? this.arcPoly(s.c, s.r, s.a0 + s.sweep, best.gap) : this.arcPoly(s.c, s.r, s.a0 - best.gap, best.gap));
    return { id, end, pid, q: best.q, by: best.by, piece };
  }

  move_extend(e, p) {
    const h = this.hitTest(p, { noPoints: true, noAxes: true, only: (en) => en.type === 'line' || en.type === 'arc' || en.type === 'earc' });
    const plan = h ? this.extendPlan(h.id, this.toPlane(p.x, p.y)) : null;
    this.setHover(h ? { kind: 'ent', id: h.id } : null);
    this.setPreview(plan ? { segs: plan.piece, pts: [plan.q] } : null);
  }

  down_extend(e, p) {
    const h = this.hitTest(p, { noPoints: true, noAxes: true, only: (en) => en.type === 'line' || en.type === 'arc' || en.type === 'earc' });
    if (!h) { toast('Click a line, an arc or an elliptical arc near the end that should grow'); return; }
    const plan = this.extendPlan(h.id, this.toPlane(p.x, p.y));
    if (!plan) { toast('Nothing is in the way of that end: there is no curve to extend it to'); return; }
    this.setPreview(null);
    this.draw((infer) => {
      const en = this.E[plan.id]; let pid = plan.pid;
      if (this.E[pid].fixed) return false;
      // an end that other curves share is left where it is: the extended curve gets its own end point
      if (this.curvesAt(pid).length > 1) { pid = this.addPoint(plan.q[0], plan.q[1]); en[plan.end] = pid; }
      else { this.E[pid].x = plan.q[0]; this.E[pid].y = plan.q[1]; }
      this.lengthsOff([plan.id]);
      if (this.canHold(plan.by)) infer({ type: 'coincident', a: pid, b: plan.by });
      return undefined;
    });
  }

  // ------------------------------------------------------------------------------------------ copy / paste, transform, patterns
  /** The picked entities with their points and the constraints that only involve them: {E, C} (ids unchanged). */
  extract(ids) {
    const set = new Set();
    for (const id of ids) { const e = this.E[id]; if (!e) continue; set.add(id); if (e.type !== 'point') this.pointsOf(e).forEach((q) => set.add(q)); }
    const E = {};
    for (const id of set) { const e = clone(this.E[id]); for (const k of ['ref', 'rev', 'at', 'sil', 'lost', 'fixed']) delete e[k]; E[id] = e; }
    const C = this.C.filter((c) => !c.tmp && !TIES[c.type] && c.type !== 'fix' && this.refsOf(c).length && this.refsOf(c).every((r) => set.has(r))).map(clone);
    return { E, C };
  }

  /** Add a copy of {E, C} with every point sent through T (inside apply). -> Map old id -> new id. */
  instantiate(clip, T, o = {}) {
    const map = new Map(); const pre = PREFIX;
    for (const [id, e] of Object.entries(clip.E)) if (e.type === 'point') { const q = T([e.x, e.y]); const nid = this.newId('p'); this.E[nid] = { ...clone(e), x: q[0], y: q[1] }; map.set(id, nid); }
    for (const [id, e] of Object.entries(clip.E)) {
      if (e.type === 'point' || !pre[e.type]) continue;
      const n = clone(e); for (const f of ['a', 'b', 'c', 's', 'e', 'p']) if (typeof n[f] === 'string') n[f] = map.get(n[f]);
      if (n.pts) n.pts = n.pts.map((x) => map.get(x));
      if (n.tan) n.tan = Object.fromEntries(Object.entries(n.tan).map(([k, h]) => [map.get(k), map.get(h)]));
      if (n.type === 'circle') n.r = e.r * (o.scale || 1);
      if (n.type === 'text' && o.scale && o.scale !== 1) { const h = this.numeric(n.h); if (h !== null) n.h = this.lenExpr(h * o.scale, 4); }
      const nid = this.newId(pre[e.type]); this.E[nid] = n; map.set(id, nid);
    }
    if (!o.noCons) for (const c of clip.C) {
      const k = clone(c); delete k.id;
      for (const f of ['a', 'b', 'line', 'c', 'd']) if (typeof k[f] === 'string' && map.has(k[f])) k[f] = map.get(k[f]);
      if (Array.isArray(k.pos)) k.pos = T(k.pos).map((v) => round(v, 4));
      if (o.scale && o.scale !== 1 && DIMS.has(k.type) && k.type !== 'angle') { const v = this.numeric(k.value); if (v !== null) k.value = this.lenExpr(v * o.scale, 4); }
      this.addCon(k);
    }
    return map;
  }

  boundsOf(E) {
    let lo = [Infinity, Infinity], hi = [-Infinity, -Infinity];
    const see = (q) => { lo = [Math.min(lo[0], q[0]), Math.min(lo[1], q[1])]; hi = [Math.max(hi[0], q[0]), Math.max(hi[1], q[1])]; };
    for (const e of Object.values(E)) { if (e.type === 'point') see([e.x, e.y]); if (e.type === 'circle' && E[e.c]) { see([E[e.c].x - e.r, E[e.c].y - e.r]); see([E[e.c].x + e.r, E[e.c].y + e.r]); } }
    return lo[0] === Infinity ? null : { lo, hi, c: lerp(lo, hi, 0.5) };
  }

  copySelection() {
    const ids = [...this.selE].filter((id) => this.E[id]); if (!ids.length) return false;
    this.clip = this.extract(ids); this.pasteN = 0;
    toast(`Copied ${ids.length} sketch ${ids.length === 1 ? 'entity' : 'entities'}  (Ctrl+V pastes at the cursor)`);
    return true;
  }

  paste() {
    const clip = this.clip; if (!clip || !Object.keys(clip.E).length) { toast('Nothing copied yet: select sketch geometry and press Ctrl+C'); return; }
    const b = this.boundsOf(clip.E); if (!b) return;
    const vp = this.app.viewport; const inside = this.cur && this.cur.x >= 0 && this.cur.y >= 0 && this.cur.x <= vp.w && this.cur.y <= vp.h;
    this.pasteN = (this.pasteN || 0) + 1;
    let d = inside ? sub(this.toPlane(this.cur.x, this.cur.y), b.c) : [this.px(24) * this.pasteN, -this.px(24) * this.pasteN];
    if (len(d) < this.px(6)) d = [this.px(24) * this.pasteN, -this.px(24) * this.pasteN];       // not exactly on top of the original
    let map;
    this.setTool('select');
    this.apply(() => { map = this.instantiate(clip, (q) => add(q, d)); }).then((r) => {
      if (!r) return;
      this.selE = new Set([...map.entries()].filter(([old]) => clip.E[old].type !== 'point' || !Object.values(clip.E).some((e) => e.type !== 'point' && this.pointsOf(e).includes(old))).map(([, nid]) => nid).filter((id) => this.E[id]));
      this.selC.clear(); this.selectionChanged();
    });
  }

  /** Polylines of the picked entities sent through T, as preview segments. */
  ghost(items, T) {
    const segs = []; const pts = [];
    for (const id of items) {
      const e = this.E[id]; if (!e) continue;
      if (e.type === 'point') { pts.push(T([e.x, e.y])); continue; }
      const pl = (this.polyCache[id] || this.poly(id, e)).map((q) => q && T(q)); segs.push(...segsOf(pl));
    }
    return { segs, pts };
  }

  itemsBounds(items) { const E = this.extract(items).E; return this.boundsOf(E); }
  /** Does the selection hold only what a pattern / transform can work on? */
  panelItems() { return (this.ts.items || []).filter((id) => this.E[id]); }

  optField(label, key, o = {}) {
    const ts = this.ts;
    const show = (v) => (typeof v === 'number' ? String(o.length ? this.toDoc(v) : round(v, 3)) : String(v ?? ''));
    const inp = el('input', { type: 'text', class: 'expr', value: show(ts[key]), spellcheck: false });
    inp.dataset.key = key; if (o.length) inp.dataset.len = '1';
    inp.onkeydown = (e) => { e.stopPropagation(); if (e.key === 'Enter') { e.preventDefault(); inp.onchange(); this.app.viewport.canvas.focus(); this.applyPanelTool(); } else if (e.key === 'Escape') { inp.blur(); this.app.viewport.canvas.focus(); } };
    inp.onchange = () => {
      const raw = inp.value.trim(); let v = o.length ? this.numeric(raw) : parseFloat(raw);
      if (o.int) v = Math.round(v);
      if (v === null || !Number.isFinite(v) || (o.min !== undefined && v < o.min) || (o.max !== undefined && v > o.max)) { inp.value = show(ts[key]); toast(`${label}: ${o.msg || 'type a number'}`); return; }
      ts[key] = v; ts.locked = true; inp.value = show(v); this.panelPreview();
    };
    return el('div', { class: 'fld row' }, [el('label', { text: o.length ? `${label} (${this.unitName()})` : label }), inp]);
  }

  syncOptFields() { for (const inp of this.optsEl?.querySelectorAll('input[data-key]') || []) { if (document.activeElement === inp) continue; const v = this.ts[inp.dataset.key]; inp.value = typeof v === 'number' ? String(inp.dataset.len ? this.toDoc(v) : round(v, 3)) : String(v ?? ''); } }

  /** T(q) of the transform / pattern copy k for the current panel values. */
  panelMap(k = 1) {
    const ts = this.ts;
    if (this.tool === 'lpattern') { const a = ts.angle * DEG; const d = mul([Math.cos(a), Math.sin(a)], ts.dist * k); return (q) => add(q, d); }
    if (this.tool === 'cpattern') {
      const c = ts.centreUV || [0, 0]; const step = this.cstep() * k * DEG; const cs = Math.cos(step), sn = Math.sin(step);
      return (q) => { const d = sub(q, c); return [c[0] + cs * d[0] - sn * d[1], c[1] + sn * d[0] + cs * d[1]]; };
    }
    const c = ts.pivot || [0, 0]; const a = ts.rot * DEG; const cs = Math.cos(a) * ts.scale, sn = Math.sin(a) * ts.scale;
    return (q) => { const d = sub(q, c); return [c[0] + cs * d[0] - sn * d[1] + ts.dx, c[1] + sn * d[0] + cs * d[1] + ts.dy]; };
  }
  cstep() { const ts = this.ts; return ts.total >= 360 - 1e-9 ? ts.total / ts.count : ts.total / Math.max(1, ts.count - 1); }

  panelPreview() {
    const ts = this.ts; const items = this.panelItems(); if (!items.length) { this.setPreview(null); return; }
    const segs = [], pts = [];
    const n = this.tool === 'transform' ? 2 : Math.min(ts.count, 200);
    for (let k = 1; k < n; k++) { const g = this.ghost(items, this.panelMap(k)); segs.push(...g.segs); pts.push(...g.pts); }
    const dashed = [];
    if (this.tool === 'lpattern' && ts.anchor) dashed.push([ts.anchor, this.panelMap(Math.max(1, ts.count - 1))(ts.anchor)]);
    if (this.tool === 'cpattern') pts.push(ts.centreUV || [0, 0]);
    if (this.tool === 'transform' && ts.pivot) pts.push(ts.pivot);
    this.setPreview({ segs, dashed, pts });
  }

  /** Common start of the panel tools (pattern, transform): they work on what was selected. */
  startPanelTool() {
    const ts = this.ts; const items = this.panelItems(); const b = items.length ? this.itemsBounds(items) : null;
    if (!b) return false;
    const size = Math.max(b.hi[0] - b.lo[0], b.hi[1] - b.lo[1], this.px(30));
    if (this.tool === 'lpattern') Object.assign(ts, { count: 3, dist: this.nice(size * 1.5), angle: 0, anchor: b.c });
    else if (this.tool === 'cpattern') Object.assign(ts, { count: 4, total: 360, centre: 'O', centreUV: [0, 0] });
    else Object.assign(ts, { dx: 0, dy: 0, rot: 0, scale: 1, copy: false, pivot: b.c });
    return true;
  }

  move_lpattern(e, p) {
    const ts = this.ts; if (!ts.anchor) return;
    if (!ts.locked) {
      const s = this.snapNow = this.snapAt(p, e, { from: ts.anchor, noExt: true }); const d = sub([s.u, s.v], ts.anchor);
      if (len(d) * this.pxmm > 4) { ts.dist = round(len(d), 3); let a = Math.atan2(d[1], d[0]) / DEG; if (s.axis) a = Math.round(a / 90) * 90; ts.angle = round(a, 3); this.syncOptFields(); }
    }
    this.panelPreview();
    this.showReadout(`${ts.count} × ${this.fmtLen(ts.dist, 2, true)}   ${fmt(ts.angle, 1)}°`, p);
  }
  down_lpattern(e, p) { const ts = this.ts; if (!ts.anchor) return; if (ts.locked) { ts.locked = false; this.move_lpattern(e, p); } ts.locked = true; this.snapNow = null; this.panelPreview(); }

  move_cpattern(e, p) { const s = this.snapNow = this.snapAt(p, e, { noExt: true }); if (this.ts.items) this.panelPreview(); this.redraw(); return s; }
  down_cpattern(e, p) {
    const ts = this.ts; if (!ts.items) return; const s = this.snapAt(p, e, { noExt: true });
    ts.centre = s.pid || null; ts.centreSnap = s.pid ? null : s; ts.centreUV = [s.u, s.v]; this.panelPreview();
  }

  move_transform(e, p) { this.snapNow = this.snapAt(p, e, { noExt: true }); this.redraw(); }
  down_transform(e, p) { const ts = this.ts; if (!ts.items) return; const s = this.snapAt(p, e, { noExt: true }); ts.pivot = [s.u, s.v]; this.panelPreview(); }

  applyPanelTool() {
    if (this.tool === 'lpattern') this.commitLPattern(); else if (this.tool === 'cpattern') this.commitCPattern(); else if (this.tool === 'transform') this.commitTransform();
  }

  /** apply() options that drop whatever constraints cannot hold once the points marked with temporary fixes are in place. */
  dropConflicts(note) {
    return {
      fix: (r) => {
        const bad = new Set(r?.conflicts || []); const before = this.C.filter((c) => !c.tmp).length;
        this.C = this.C.filter((c) => !c.tmp && !bad.has(c.id)); note.dropped = before - this.C.length;
        return true;
      },
      fail: () => 'That does not fit the constraints on the rest of the sketch',
    };
  }

  commitLPattern() {
    const ts = this.ts; const items = this.panelItems(); const n = ts.count;
    if (!items.length) return;
    if (!(n >= 2) || !(ts.dist > 1e-6)) { toast('A linear pattern needs at least 2 instances and a spacing'); return; }
    const clip = this.extract(items); const pids = Object.keys(clip.E).filter((id) => clip.E[id].type === 'point'); if (!pids.length) return;
    const circles = Object.keys(clip.E).filter((id) => clip.E[id].type === 'circle');
    const a = ts.angle * DEG; const d = [Math.cos(a) * ts.dist, Math.sin(a) * ts.dist]; const A0 = pids[0];
    this.setPreview(null);
    this.apply(() => {
      const group = 'lp' + this.newId('k'); let dEnd = null;
      for (let k = 1; k < n; k++) {
        const map = this.instantiate(clip, (q) => add(q, mul(d, k)), { noCons: true });
        if (k === 1) dEnd = map.get(A0);
        for (const pid of pids) { if (k === 1 && pid === A0) continue; this.addCon({ type: 'pattern', a: pid, b: map.get(pid), c: A0, d: dEnd, n: k, group }); }
        for (const c of circles) this.addCon({ type: 'equal', a: c, b: map.get(c) });
      }
      // the step: a construction line from the seed to its first copy carries the one spacing dimension
      const L = this.newId('l'); this.E[L] = { type: 'line', a: A0, b: dEnd, construction: true };
      const ang90 = Math.abs(Math.sin(a)) < 1e-9 ? 'horizontal' : Math.abs(Math.cos(a)) < 1e-9 ? 'vertical' : null;
      if (ang90) this.addCon({ type: ang90, a: L });
      const mid = add(lerp(this.pt(A0), this.pt(dEnd), 0.5), mul(perp(unit(d)), this.px(24)));
      this.addCon({ type: 'length', a: L, value: this.lenExpr(ts.dist, 4), pos: mid.map((v) => round(v, 4)) });
    }).then((r) => { if (r && this.tool === 'lpattern') this.setTool('select'); });
  }

  commitCPattern() {
    const ts = this.ts; const items = this.panelItems(); const n = ts.count;
    if (!items.length) return;
    if (!(n >= 2)) { toast('A circular pattern needs at least 2 instances'); return; }
    const clip = this.extract(items); const pids = Object.keys(clip.E).filter((id) => clip.E[id].type === 'point'); if (!pids.length) return;
    const circles = Object.keys(clip.E).filter((id) => clip.E[id].type === 'circle');
    const step = this.cstep(); const c0 = ts.centreUV || [0, 0];
    this.setPreview(null);
    this.apply(() => {
      const cid = ts.centre && this.ent(ts.centre) ? ts.centre : this.pointFor(ts.centreSnap || { u: c0[0], v: c0[1], cons: [] });
      const group = 'cp' + this.newId('k');
      for (let k = 1; k < n; k++) {
        const th = step * k * DEG; const cs = Math.cos(th), sn = Math.sin(th);
        const map = this.instantiate(clip, (q) => { const v = sub(q, c0); return [c0[0] + cs * v[0] - sn * v[1], c0[1] + sn * v[0] + cs * v[1]]; }, { noCons: true });
        for (const pid of pids) this.addCon({ type: 'rotate', a: pid, b: map.get(pid), c: cid, value: String(round(step, 6)), n: k, group });
        for (const c of circles) this.addCon({ type: 'equal', a: c, b: map.get(c) });
      }
    }).then((r) => { if (r && this.tool === 'cpattern') this.setTool('select'); });
  }

  commitTransform() {
    const ts = this.ts; const items = this.panelItems(); if (!items.length) return;
    if (!(ts.scale > 1e-6)) { toast('Scale must be more than 0'); return; }
    if (!ts.dx && !ts.dy && !ts.rot && ts.scale === 1) { toast('Nothing to do: set a move, a rotation or a scale'); return; }
    const T = this.panelMap(1); const note = { dropped: 0 }; let made = null;
    this.setPreview(null);
    this.apply(() => {
      if (ts.copy) {
        made = this.instantiate(this.extract(items), T, { scale: ts.scale });
        for (const [, nid] of made) if (this.E[nid]?.type === 'point') this.C.push({ id: this.newId('k'), type: 'fix', a: nid, tmp: true });
        return undefined;
      }
      const pts = new Set(); const all = new Set(items);
      for (const id of items) { const e = this.E[id]; for (const q of e.type === 'point' ? [id] : this.pointsOf(e)) { pts.add(q); all.add(q); } }
      let moved = 0;
      for (const pid of pts) { const e = this.E[pid]; if (!e || e.fixed) continue; const q = T([e.x, e.y]); e.x = q[0]; e.y = q[1]; moved++; this.C.push({ id: this.newId('k'), type: 'fix', a: pid, tmp: true }); }
      if (!moved) { toast('That geometry is fixed (projected from the model): it cannot be moved'); return false; }
      if (ts.scale !== 1) {
        for (const id of items) if (this.E[id].type === 'circle' && !this.E[id].fixed) this.E[id].r *= ts.scale;
        for (const c of this.C) if (DIMS.has(c.type) && c.type !== 'angle' && !c.driven && this.refsOf(c).every((r) => all.has(r))) { const v = this.numeric(c.value); if (v !== null) c.value = this.lenExpr(v * ts.scale, 4); }
      }
      return undefined;
    }, this.dropConflicts(note)).then((r) => {
      if (!r) return;
      if (note.dropped) toast(`${note.dropped} constraint${note.dropped === 1 ? '' : 's'} that the new position breaks ${note.dropped === 1 ? 'was' : 'were'} removed`);
      if (this.tool === 'transform') this.setTool('select');
      if (made) { this.selE = new Set([...made.values()].filter((id) => this.E[id] && this.E[id].type !== 'point')); this.selectionChanged(); }
    });
  }

  toggleDia(cid) {
    return this.apply(() => { const c = this.C.find((x) => x.id === cid); if (!c) return false; if (c.dia) delete c.dia; else c.dia = true; const g = this.dimGeom(c); if (!g) return false; if (!c.driven) c.value = this.lenExpr(g.value); delete c.pos; return undefined; });
  }

  /** Change what a dimension measures (radius <-> diameter <-> arc length), keeping the size the sketch has now. */
  convertDim(cid, type) {
    this.apply(() => {
      const c = this.C.find((x) => x.id === cid); if (!c) return false;
      c.type = type; const g = this.dimGeom(c); if (!g) return false;
      if (!c.driven) c.value = this.lenExpr(g.value);
      if (type === 'length') delete c.pos;
      return undefined;
    });
  }

  // ------------------------------------------------------------------------------------------ reference pictures
  /** Textured quads for the image entities (under the geometry, never part of a region). */
  buildImages() {
    if (!this.group) return;
    this.imgObjs ||= new Map(); const seen = new Set();
    for (const [id, e] of Object.entries(this.E)) {
      if (e.type !== 'image' || !e.src) continue;
      seen.add(id);
      let o = this.imgObjs.get(id);
      if (!o || o.src !== e.src) {
        if (o) { this.group.remove(o.mesh); o.mesh.geometry.dispose(); o.mesh.material.map?.dispose(); o.mesh.material.dispose(); }
        const tex = new THREE.TextureLoader().load(e.src, () => this.redraw()); tex.colorSpace = THREE.SRGBColorSpace;
        const g = new THREE.BufferGeometry(); g.setAttribute('position', new THREE.Float32BufferAttribute(new Float32Array(12), 3));
        g.setAttribute('uv', new THREE.Float32BufferAttribute([0, 0, 1, 0, 1, 1, 0, 1], 2)); g.setIndex([0, 1, 2, 0, 2, 3]);
        const mesh = new THREE.Mesh(g, new THREE.MeshBasicMaterial({ map: tex, transparent: true, depthTest: false, depthWrite: false, side: THREE.DoubleSide }));
        mesh.renderOrder = 12; mesh.frustumCulled = false; this.group.add(mesh);
        o = { mesh, src: e.src }; this.imgObjs.set(id, o);
      }
      const R = this.imageRect(e); const pos = o.mesh.geometry.attributes.position;
      R.forEach((q, i) => pos.setXYZ(i, q[0], q[1], 0)); pos.needsUpdate = true;
      o.mesh.material.opacity = Math.min(1, Math.max(0.05, e.opacity ?? 0.6));
    }
    for (const [id, o] of this.imgObjs) if (!seen.has(id)) { this.group.remove(o.mesh); o.mesh.geometry.dispose(); o.mesh.material.map?.dispose(); o.mesh.material.dispose(); this.imgObjs.delete(id); }
  }

  // ------------------------------------------------------------------------------------------ more drawing tools
  finishDraw(ts) { return () => { ts.busy = false; if (this.ts === ts) { this.ts = {}; this.setPreview(null); this.showReadout(null); } }; }

  // ---- 3-point circle
  move_circle3(e, p) {
    const ts = this.ts; const s = this.snapNow = this.snapAt(p, e, {}); const q = [s.u, s.v];
    if (!ts.stage) { this.redraw(); return; }
    if (ts.stage === 1) { this.setPreview({ dashed: [[ts.fromUV, q]], pts: [ts.fromUV, q] }); return; }
    const c = circumcentre(ts.fromUV, ts.p2UV, q);
    if (!c) { this.setPreview({ segs: [[ts.fromUV, ts.p2UV]] }); return; }
    this.setPreview({ segs: this.circlePoly(c, dist(c, q)), pts: [ts.fromUV, ts.p2UV, c] });
    this.showReadout(`⌀ ${this.fmtLen(2 * dist(c, q), 2, true)}`, p);
  }
  down_circle3(e, p) {
    const ts = this.ts; if (ts.busy) return;
    const s = this.snapAt(p, e, {}); const q = [s.u, s.v];
    if (!ts.stage) { this.begin(s); return; }
    if (ts.stage === 1) { if (dist(ts.fromUV, q) * this.pxmm < 3) return; ts.stage = 2; ts.p2 = s; ts.p2UV = q; return; }
    const c = circumcentre(ts.fromUV, ts.p2UV, q); if (!c || dist(c, q) * this.pxmm < 2) return;
    ts.busy = true;
    this.draw((infer) => {
      const cid = this.addPoint(c[0], c[1]); const id = this.addCurve('c', { type: 'circle', c: cid, r: dist(c, q) });
      for (const sn of [ts.start, ts.p2, s]) this.rimCons(sn, id, infer, [cid]);
    }).then(this.finishDraw(ts));
  }

  // ---- aligned rectangle: one side, then its width
  rect3Pts(a, b, q) { const n = perp(unit(sub(b, a))); const w = dot(sub(q, a), n); return [a, b, add(b, mul(n, w)), add(a, mul(n, w))]; }
  move_rect3(e, p) {
    const ts = this.ts; const s = this.snapNow = this.snapAt(p, e, ts.stage === 1 ? { from: ts.fromUV, line: true } : {}); const q = [s.u, s.v];
    if (!ts.stage) { this.redraw(); return; }
    if (ts.stage === 1) { this.setPreview({ segs: [[ts.fromUV, q]], pts: [ts.fromUV, q] }); this.showReadout(this.fmtLen(dist(ts.fromUV, q), 2, true), p); return; }
    const R = this.rect3Pts(ts.fromUV, ts.p2UV, q);
    this.setPreview({ segs: R.map((x, i) => [x, R[(i + 1) % 4]]) });
    this.showReadout(`${this.fmtLen(dist(R[0], R[1]), 2)} × ${this.fmtLen(dist(R[1], R[2]), 2, true)}`, p);
  }
  down_rect3(e, p) {
    const ts = this.ts; if (ts.busy) return;
    const s = this.snapAt(p, e, ts.stage === 1 ? { from: ts.fromUV, line: true } : {}); const q = [s.u, s.v];
    if (!ts.stage) { this.begin(s); return; }
    if (ts.stage === 1) { if (dist(ts.fromUV, q) * this.pxmm < 3) return; ts.stage = 2; ts.p2 = s; ts.p2UV = q; return; }
    this.commitRect3(q);
  }
  commitRect3(q, wExpr) {
    const ts = this.ts; const R = this.rect3Pts(ts.fromUV, ts.p2UV, q); if (dist(R[1], R[2]) * this.pxmm < 2) return;
    ts.busy = true;
    return this.draw((infer) => {
      const P = [this.pointFor(ts.start), this.pointFor(ts.p2), this.addPoint(...R[2]), this.addPoint(...R[3])];
      if (new Set(P).size < 4) return false;
      const Ls = [0, 1, 2, 3].map((i) => this.addLine(P[i], P[(i + 1) % 4]));
      for (let i = 0; i < 3; i++) this.addCon({ type: 'perpendicular', a: Ls[i], b: Ls[i + 1] });
      if (ts.p2.axis === 'h') infer({ type: 'horizontal', a: Ls[0] }); else if (ts.p2.axis === 'v') infer({ type: 'vertical', a: Ls[0] });
      if (ts.p2.rel) { const rid = this.snapRef(ts.p2, ts.p2.rel.id); if (rid && this.ent(rid)) infer({ type: ts.p2.rel.type, a: Ls[0], b: rid }); }
      if (ts.lenExpr) this.addCon({ type: 'length', a: Ls[0], value: ts.lenExpr });
      if (wExpr) this.addCon({ type: 'length', a: Ls[1], value: wExpr });
    }).then(this.finishDraw(ts));
  }

  // ---- arc slot: centre of the bend, start and end of the centre line, width
  arcSlotGeom(c, s, sweep, w) {
    // made counter-clockwise: s -> e round c
    const R = dist(c, s); let a0 = ang(c, s), sw = sweep; if (sw < 0) { a0 += sw; sw = -sw; }
    const at = (a, r) => add(c, mul([Math.cos(a), Math.sin(a)], r));
    const S = at(a0, R), E2 = at(a0 + sw, R); const h = Math.min(w / 2, R * 0.98);
    return { c, R, a0, sw, h, S, E: E2, so: at(a0, R + h), si: at(a0, R - h), eo: at(a0 + sw, R + h), ei: at(a0 + sw, R - h) };
  }
  arcSlotSegs(G) {
    return [...this.arcPoly(G.c, G.R + G.h, G.a0, G.sw), ...this.arcPoly(G.c, G.R - G.h, G.a0, G.sw),
      ...this.arcPoly(G.S, G.h, G.a0 + Math.PI, Math.PI), ...this.arcPoly(G.E, G.h, G.a0 + G.sw, Math.PI)];
  }
  move_slotarc(e, p) {
    const ts = this.ts; const s = this.snapNow = this.snapAt(p, e, {}); const q = [s.u, s.v];
    if (!ts.stage) { this.redraw(); return; }
    const c = ts.fromUV;
    if (ts.stage === 1) { this.setPreview({ dashed: [[c, q], ...this.circlePoly(c, dist(c, q), 48)], pts: [c, q] }); this.showReadout(`R ${this.fmtLen(dist(c, q), 2, true)}`, p); return; }
    if (ts.stage === 2) {
      const a = ang(c, q); ts.sweep = Math.max(-TAU + 0.3, Math.min(TAU - 0.3, ts.sweep + wrapPi(a - ts.last))); ts.last = a;
      this.setPreview({ dashed: this.arcPoly(c, dist(c, ts.startUV), ts.a0, ts.sweep), pts: [c, ts.startUV] });
      this.showReadout(`${fmt(Math.abs(ts.sweep) / DEG, 1)}°`, p); return;
    }
    const G = this.arcSlotGeom(c, ts.startUV, ts.sweep, 2 * Math.abs(dist(c, q) - dist(c, ts.startUV)));
    this.setPreview({ segs: this.arcSlotSegs(G), dashed: this.arcPoly(c, G.R, G.a0, G.sw), pts: [c, G.S, G.E] });
    this.showReadout(`width ${this.fmtLen(2 * G.h, 2, true)}`, p);
  }
  down_slotarc(e, p) {
    const ts = this.ts; if (ts.busy) return;
    const s = this.snapAt(p, e, {}); const q = [s.u, s.v];
    if (!ts.stage) { this.begin(s); return; }
    const c = ts.fromUV;
    if (ts.stage === 1) { if (dist(c, q) * this.pxmm < 3) return; ts.stage = 2; ts.startSnap = s; ts.startUV = q; ts.a0 = ang(c, q); ts.last = ts.a0; ts.sweep = 0; return; }
    if (ts.stage === 2) { this.move_slotarc(e, p); if (Math.abs(ts.sweep) < 0.02) return; ts.stage = 3; return; }
    this.commitSlotArc(2 * Math.abs(dist(c, q) - dist(c, ts.startUV)));
  }
  commitSlotArc(w, wExpr) {
    const ts = this.ts; const G = this.arcSlotGeom(ts.fromUV, ts.startUV, ts.sweep, w); if (G.h * this.pxmm < 1) return;
    ts.busy = true;
    return this.draw(() => {
      const C0 = this.pointFor(ts.start);
      const first = ts.sweep >= 0 ? this.pointFor(ts.startSnap) : this.addPoint(...G.S), last = ts.sweep >= 0 ? this.addPoint(...G.E) : this.pointFor(ts.startSnap);
      if (new Set([C0, first, last]).size < 3) return false;
      const so = this.addPoint(...G.so), si = this.addPoint(...G.si), eo = this.addPoint(...G.eo), ei = this.addPoint(...G.ei);
      const mid = this.newId('a'); this.E[mid] = { type: 'arc', c: C0, a: first, b: last, construction: true };
      const outer = this.addCurve('a', { type: 'arc', c: C0, a: so, b: eo }), inner = this.addCurve('a', { type: 'arc', c: C0, a: si, b: ei });
      const cap1 = this.addCurve('a', { type: 'arc', c: first, a: si, b: so }), cap2 = this.addCurve('a', { type: 'arc', c: last, a: eo, b: ei });
      for (const [x, y] of [[outer, cap1], [inner, cap1], [outer, cap2], [inner, cap2]]) this.addCon({ type: 'tangent', a: x, b: y });
      this.addCon({ type: 'equal', a: cap1, b: cap2 });
      if (wExpr) this.addCon({ type: 'diameter', a: cap1, value: wExpr });
    }).then(this.finishDraw(ts));
  }

  // ---- tangent line between two circles / arcs
  /** The (up to four) lines that touch two circles: [{T1, T2}] with the touch points. */
  tangentLines(c1, r1, c2, r2) {
    const D = sub(c2, c1); const L = len(D); if (L < 1e-9) return [];
    const u = mul(D, 1 / L), v = perp(u); const out = [];
    for (const s2 of [1, -1]) {            // same side of the line (outer tangents) / opposite sides (crossing tangents)
      const k = (s2 * r2 - r1) / L; if (Math.abs(k) > 1) continue;
      for (const sg of [1, -1]) {
        const n = add(mul(u, k), mul(v, sg * Math.sqrt(Math.max(0, 1 - k * k))));
        out.push({ T1: sub(c1, mul(n, r1)), T2: sub(c2, mul(n, s2 * r2)) });
      }
    }
    return out;
  }
  tlinePick(p) { return this.hitTest(p, { noPoints: true, noAxes: true, only: (en) => en.type === 'circle' || en.type === 'arc' }); }
  tlinePlan(first, id, uv) {
    const A = this.shape(first.id), B = this.shape(id); if (!A || !B || first.id === id) return null;
    const cands = this.tangentLines(A.c, A.r, B.c, B.r); if (!cands.length) return null;
    cands.sort((x, y) => (dist(x.T1, first.uv) + dist(x.T2, uv)) - (dist(y.T1, first.uv) + dist(y.T2, uv)));
    return cands[0];
  }
  move_tline(e, p) {
    const ts = this.ts; const h = this.tlinePick(p); this.setHover(h ? { kind: 'ent', id: h.id } : null);
    const plan = ts.first && h ? this.tlinePlan(ts.first, h.id, this.toPlane(p.x, p.y)) : null;
    this.setPreview(plan ? { segs: [[plan.T1, plan.T2]], pts: [plan.T1, plan.T2] } : ts.first ? { dashed: [[ts.first.uv, this.toPlane(p.x, p.y)]] } : null);
  }
  down_tline(e, p) {
    const ts = this.ts; const h = this.tlinePick(p);
    if (!h) { toast('Click a circle or an arc'); return; }
    if (!ts.first) { ts.first = { id: h.id, uv: this.toPlane(p.x, p.y) }; ts.picks = [h.id]; this.buildHighlight(); return; }
    const plan = this.tlinePlan(ts.first, h.id, this.toPlane(p.x, p.y));
    if (!plan) { toast(ts.first.id === h.id ? 'Click a second circle or arc' : 'One circle is inside the other: no line touches both'); return; }
    const a = ts.first.id, b = h.id; this.ts = {}; this.setPreview(null); this.buildHighlight();
    this.draw(() => {
      const p1 = this.addPoint(...plan.T1), p2 = this.addPoint(...plan.T2); const l = this.addLine(p1, p2);
      this.addCon({ type: 'coincident', a: p1, b: a }); this.addCon({ type: 'coincident', a: p2, b });
      this.addCon({ type: 'tangent', a: l, b: a }); this.addCon({ type: 'tangent', a: l, b });
    });
  }

  // ---- conic: two ends and the control point
  move_conic(e, p) {
    const ts = this.ts; const s = this.snapNow = this.snapAt(p, e, {}); const q = [s.u, s.v];
    if (!ts.stage) { this.redraw(); return; }
    if (ts.stage === 1) { this.setPreview({ dashed: [[ts.fromUV, q]], pts: [ts.fromUV, q] }); return; }
    const P = [ts.fromUV, q, ts.endUV], W = [1, conicW(this.rho), 1]; const pl = []; for (let i = 0; i <= 48; i++) pl.push(bezierAt(P, i / 48, W));
    this.setPreview({ segs: segsOf(pl), dashed: [[ts.fromUV, q], [q, ts.endUV]], pts: [ts.fromUV, ts.endUV, q] });
    this.showReadout(`ρ ${fmt(this.rho ?? 0.5, 3)}`, p);
  }
  down_conic(e, p) {
    const ts = this.ts; if (ts.busy) return;
    const s = this.snapAt(p, e, {}); const q = [s.u, s.v];
    if (!ts.stage) { this.begin(s); return; }
    if (ts.stage === 1) { if (dist(ts.fromUV, q) * this.pxmm < 3) return; ts.stage = 2; ts.end = s; ts.endUV = q; return; }
    this.commitConic(s);
  }
  commitConic(s, rho) {
    const ts = this.ts; const q = [s.u, s.v];
    if (Math.abs(cross(sub(ts.endUV, ts.fromUV), sub(q, ts.fromUV))) * this.pxmm * this.pxmm < 4) { toast('Put the control point to one side of the two ends'); return; }
    ts.busy = true;
    return this.draw(() => {
      const a = this.pointFor(ts.start), b = this.pointFor(ts.end); if (a === b) return false;
      const c = this.pointFor(s); if (c === a || c === b) return false;
      this.addCurve('cn', { type: 'conic', a, b, p: c, rho: rho ?? this.rho ?? 0.5 });
    }).then(this.finishDraw(ts));
  }
  typed_conic(vals) { const r = parseFloat(vals.rho); if (!(r > 0 && r < 1)) { toast('Rho is between 0 and 1 (0.5 = a parabola, less = flatter, more = sharper)'); return; } this.rho = r; if (this.cur) this.move_conic(this.curEv, this.cur); }

  // ---- Bezier by control points
  move_bezier(e, p) {
    const ts = this.ts; const s = this.snapNow = this.snapAt(p, e, {});
    if (!ts.pts?.length) { this.redraw(); return; }
    const P = [...ts.pts.map((x) => [x.u, x.v]), [s.u, s.v]]; const pl = []; for (let i = 0; i <= 64; i++) pl.push(bezierAt(P, i / 64));
    this.setPreview({ segs: segsOf(pl), dashed: segsOf(P), pts: P });
  }
  down_bezier(e, p) {
    const s = this.snapAt(p, e, {}); const ts = this.ts; ts.pts ||= [];
    const last = ts.pts[ts.pts.length - 1];
    if (last && dist([last.u, last.v], [s.u, s.v]) * this.pxmm < 3) return;
    ts.pts.push(s); this.move_bezier(e, p);
    if (ts.pts.length >= 12) this.cancelOp();              // (a dozen control points is plenty for one curve)
  }
  dbl_bezier() { this.cancelOp(); }
  commitBezier() {
    const pts = this.ts.pts || []; if (pts.length < 2) return;
    this.draw(() => {
      const ids = []; for (const s of pts) { const id = this.pointFor(s); if (ids[ids.length - 1] !== id) ids.push(id); }
      if (ids.length < 2) return false;
      if (ids.length === 2) this.addLine(ids[0], ids[1]); else this.addCurve('bz', { type: 'bezier', pts: ids });
    });
  }

  // ---- text: where it starts, where its baseline runs to
  move_text(e, p) {
    const ts = this.ts; const s = this.snapNow = this.snapAt(p, e, ts.stage ? { from: ts.fromUV, line: true } : {});
    if (!ts.stage) { this.redraw(); return; }
    this.setPreview({ dashed: [[ts.fromUV, [s.u, s.v]]], pts: [ts.fromUV, [s.u, s.v]] });
  }
  down_text(e, p) {
    const ts = this.ts; if (ts.busy) return;
    const s = this.snapAt(p, e, ts.stage ? { from: ts.fromUV, line: true } : {});
    if (!ts.stage) { this.begin(s); return; }
    if (dist(ts.fromUV, [s.u, s.v]) * this.pxmm < 6) return;
    let id; ts.busy = true;
    const h = this.lastText?.h || this.lenExpr(this.nice(Math.max(dist(ts.fromUV, [s.u, s.v]) / 5, this.px(14))));
    this.draw((infer) => {
      const a = this.pointFor(ts.start), b = this.pointFor(s); if (a === b) return false;
      id = this.addCurve('t', { type: 'text', a, b, text: this.lastText?.text || 'Text', font: this.lastText?.font || 'Arial', h, ...(this.lastText?.bold ? { bold: true } : {}), ...(this.lastText?.italic ? { italic: true } : {}) });
      if (s.axis === 'h') infer({ type: 'horizontal', a, b }); else if (s.axis === 'v') infer({ type: 'vertical', a, b });
    }).then((r) => { this.finishDraw(ts)(); if (r && this.E[id]) { this.setTool('select'); this.select(id, false); setTimeout(() => { const i = this.optsEl?.querySelector('input[data-f=text]'); i?.focus(); i?.select(); }, 30); } });
  }

  /** Change fields of an entity that are not geometry (the words of a text, a conic's rho, a picture's opacity). */
  setEntProps(id, props) {
    return this.apply(() => { const e = this.E[id]; if (!e) return false; let n = 0; for (const [k, v] of Object.entries(props)) { if (JSON.stringify(e[k]) === JSON.stringify(v)) continue; if (v === undefined || v === false || v === null) delete e[k]; else e[k] = v; n++; } if (!n) return false; if (e.type === 'text') this.lastText = { text: e.text, font: e.font, h: e.h, bold: e.bold, italic: e.italic }; return undefined; }, { force: true });
  }

  // ---- insert a DXF drawing / a reference picture
  pickInsert(kind) {
    const inp = el('input', { type: 'file', accept: kind === 'dxf' ? '.dxf,.DXF' : 'image/*', style: 'display:none' });
    inp.onchange = () => {
      const f = inp.files?.[0]; inp.remove(); if (!f) return;
      const rd = new FileReader();
      rd.onerror = () => toast('That file could not be read', 'err');
      rd.onload = () => (kind === 'dxf' ? this.insertDXF(String(rd.result), f.name) : this.insertImage(String(rd.result), f.name));
      if (kind === 'dxf') rd.readAsText(f); else rd.readAsDataURL(f);
    };
    document.body.appendChild(inp); inp.click();
  }

  /** Bring the curves of a DXF file (given as text) into the sketch, where the file has them; they come in selected. */
  async insertDXF(text, name = 'DXF') {
    if (!this.active) return false;
    const r = await this.service('import_dxf', { text });
    if (!r || r.error) { toast(`${name}: ${r?.error || 'the server did not answer'}`, 'err'); return false; }
    if (!r.count) { toast(`${name} holds nothing a sketch can use (lines, arcs, circles, ellipses, splines)`, 'err'); return false; }
    let map;
    const res = await this.apply(() => { map = this.instantiate({ E: r.entities, C: [] }, (q) => q); });
    if (!res) return false;
    this.selE = new Set([...map.entries()].filter(([old]) => r.entities[old].type !== 'point').map(([, nid]) => nid).filter((id) => this.E[id])); this.selC.clear(); this.selectionChanged();
    const skipped = Object.entries(r.skipped || {}).map(([k, n]) => `${n} ${k}`).join(', ');
    toast(`${name}: ${r.count} curves inserted${r.units && r.units !== 1 ? ` (drawing units of ${fmt(r.units, 4)} mm)` : ''}${skipped ? ` · left out: ${skipped}` : ''}`, skipped ? '' : 'ok');
    this.lookNormal(true, true, true);
    return true;
  }

  /** Put a picture (data URL) into the sketch as a reference to trace over: about 40 % of the view wide, selected. */
  async insertImage(dataUrl, name = 'image') {
    if (!this.active) return false;
    const img = await new Promise((res) => { const i = new Image(); i.onload = () => res(i); i.onerror = () => res(null); i.src = dataUrl; });
    if (!img || !img.width) { toast(`${name} is not a picture the browser can show`, 'err'); return false; }
    // a sketch travels to the server after every edit: keep the picture light (longest side 1400 px)
    let src = dataUrl; const k = Math.min(1, 1400 / Math.max(img.width, img.height));
    if (k < 1 || dataUrl.length > 400000) {
      const cv = document.createElement('canvas'); cv.width = Math.round(img.width * k); cv.height = Math.round(img.height * k);
      cv.getContext('2d').drawImage(img, 0, 0, cv.width, cv.height);
      src = /^data:image\/png/.test(dataUrl) && cv.width * cv.height < 500000 ? cv.toDataURL('image/png') : cv.toDataURL('image/jpeg', 0.85);
    }
    const vp = this.app.viewport; const c = this.toPlane(vp.w / 2, vp.h / 2); const w = this.px(vp.w * 0.4), aspect = img.height / img.width;
    let id;
    const r = await this.apply(() => {
      const a = this.addPoint(c[0] - w / 2, c[1] - w * aspect / 2), b = this.addPoint(c[0] + w / 2, c[1] - w * aspect / 2);
      id = this.newId('im'); this.E[id] = { type: 'image', a, b, src, aspect, opacity: 0.6, name };
      this.addCon({ type: 'horizontal', a, b });
    });
    if (!r) return false;
    this.setTool('select'); this.select(id, false);
    toast('Picture inserted: drag it, and dimension the distance between its two lower corners to scale it', 'ok');
    return true;
  }

  // ---- split a curve in two
  /** Parameter (0..1) of the point of a conic / Bezier nearest to q. */
  paramNear(K, q) {
    let bt = 0, bd = Infinity; const N = 200;
    for (let i = 0; i <= N; i++) { const d = dist(K.at(i / N), q); if (d < bd) { bd = d; bt = i / N; } }
    let lo = Math.max(0, bt - 1 / N), hi = Math.min(1, bt + 1 / N);
    for (let k = 0; k < 40; k++) { const m1 = lo + (hi - lo) / 3, m2 = hi - (hi - lo) / 3; if (dist(K.at(m1), q) < dist(K.at(m2), q)) hi = m2; else lo = m1; }
    return (lo + hi) / 2;
  }

  /** The piece of a conic / Bezier between parameters t0 < t1 as {P, W}. */
  subCurve(K, t0, t1) {
    let P = K.P, W = K.W;
    if (t1 < 1 - 1e-12) { const L = bezierSplit(P, t1, W).L; P = L.P; W = L.W; }
    if (t0 > 1e-12) { const R = bezierSplit(P, t0 / t1, W).R; P = R.P; W = R.W; }
    return { P, W };
  }

  /** Write a piece {P, W} (see subCurve) into conic / Bezier entity e, using points `first` / `last` for its ends
   *  (existing ids) and new or reused points in between. */
  setCurvePiece(e, piece, first, last) {
    const n = piece.P.length; const W = piece.W;
    for (const [pid, q] of [[first, piece.P[0]], [last, piece.P[n - 1]]]) { const pe = this.E[pid]; if (pe && !pe.fixed) { pe.x = q[0]; pe.y = q[1]; } }
    if (e.type === 'conic') {
      const w = W[1] / Math.sqrt(W[0] * W[2]);
      const mid = this.E[e.p] && this.curvesAt(e.p).length <= 1 && e.p !== first && e.p !== last ? e.p : this.addPoint(0, 0);
      this.E[mid].x = piece.P[1][0]; this.E[mid].y = piece.P[1][1];
      Object.assign(e, { a: first, b: last, p: mid, rho: w / (1 + w) });
      return;
    }
    const keep = e.pts.slice(1, -1).filter((q) => this.E[q] && this.curvesAt(q).length <= 1 && q !== first && q !== last);
    const ids = [first];
    for (let i = 1; i < n - 1; i++) { const q = keep.shift() || this.addPoint(0, 0); this.E[q].x = piece.P[i][0]; this.E[q].y = piece.P[i][1]; ids.push(q); }
    ids.push(last);
    const old = e.pts; e.pts = ids;
    if (W.some((w) => Math.abs(w - W[0]) > 1e-12)) e.w = W.map((w) => w / W[0]); else delete e.w;
    for (const q of old.slice(1, -1)) if (!ids.includes(q) && this.E[q] && !this.curvesAt(q).length && !this.C.some((c) => this.refsOf(c).includes(q))) delete this.E[q];
  }

  /** Where clicking curve id at plane point uv would cut it: {id, q (the point), by (a curve crossing there, if any)} or null. */
  splitPlan(id, uv) {
    const e = this.E[id]; if (!e || !PREFIX[e.type] || e.type === 'text' || e.type === 'image') return null;
    if ((e.type === 'bezier' && e.knots) || (e.type === 'spline' && e.closed)) return null;
    let q = this.curveNear(id, uv, e).pt, by = null;
    const sh = this.shape(id);
    if (sh) for (const oid of Object.keys(this.E)) {
      if (oid === id) continue; const o = this.shape(oid); if (!o) continue;
      for (const x of this.shapeCross(sh, o)) if (dist(x, uv) * this.pxmm <= SNAP_PT && (!by || dist(x, uv) < dist(q, uv))) { q = x; by = oid; }
    }
    for (const pid of this.endsOf(e)) if (dist(this.pt(pid), q) * this.pxmm < 4) return null;        // on an end: nothing to split
    return { id, q, by };
  }
  move_split(e, p) {
    const h = this.hitTest(p, { noPoints: true, noAxes: true }); const plan = h ? this.splitPlan(h.id, this.toPlane(p.x, p.y)) : null;
    this.setHover(h ? { kind: 'ent', id: h.id } : null);
    this.snapNow = plan ? { u: plan.q[0], v: plan.q[1], kind: plan.by ? 'int' : 'curve', hl: plan.by ? [plan.by] : [], tags: [] } : null; this.redraw();
  }
  down_split(e, p) {
    const h = this.hitTest(p, { noPoints: true, noAxes: true });
    if (!h) { toast('Click the curve to split'); return; }
    const plan = this.splitPlan(h.id, this.toPlane(p.x, p.y));
    if (!plan) { const t = this.E[h.id]?.type; toast(t === 'text' || t === 'image' ? 'That cannot be split' : t === 'bezier' && this.E[h.id].knots ? 'An imported B-spline cannot be split (only plain Beziers)' : 'Click between the ends of the curve'); return; }
    this.snapNow = null;
    this.draw((infer) => this.doSplit(plan, infer));
  }

  /** Cut curve plan.id at plan.q (inside draw()): the first piece keeps the id, the rest becomes a new curve.  -> [new point, new curve]. */
  doSplit(plan, infer) {
    const id = plan.id, e = this.E[id], q = plan.q; const cons = e.construction ? { construction: true } : {};
    const m = this.addPoint(q[0], q[1]); let nid;
    if (plan.by && this.canHold(plan.by)) infer({ type: 'coincident', a: m, b: plan.by });
    if (e.type === 'line') {
      this.lengthsOff([id]); const oldB = e.b; e.b = m;
      nid = this.newId('l'); this.E[nid] = { type: 'line', a: m, b: oldB, ...cons };
      infer({ type: 'coincident', a: nid, b: id });           // the two halves stay in line
    } else if (e.type === 'arc') {
      const oldB = e.b; e.b = m; nid = this.newId('a'); this.E[nid] = { type: 'arc', c: e.c, a: m, b: oldB, ...cons };
    } else if (e.type === 'circle') {       // a closed curve needs two cuts: the second one is opposite the first
      const c = this.pt(e.c); const m2 = this.addPoint(2 * c[0] - q[0], 2 * c[1] - q[1]);
      this.E[id] = { type: 'arc', c: e.c, a: m, b: m2, ...cons }; nid = this.newId('a'); this.E[nid] = { type: 'arc', c: e.c, a: m2, b: m, ...cons };
    } else if (e.type === 'ellipse') {
      const G = this.earcOf(e); const o = G.at(G.par(q) + Math.PI); const m2 = this.addPoint(o[0], o[1]);
      this.E[id] = { type: 'earc', c: e.c, a: e.a, b: e.b, s: m, e: m2, ...cons }; nid = this.newId('ea'); this.E[nid] = { type: 'earc', c: e.c, a: e.a, b: e.b, s: m2, e: m, ...cons };
    } else if (e.type === 'earc') {
      const oldE = e.e; e.e = m; nid = this.newId('ea'); this.E[nid] = { type: 'earc', c: e.c, a: e.a, b: e.b, s: m, e: oldE, ...cons };
    } else if (e.type === 'conic' || e.type === 'bezier') {
      const K = this.ctlOf(e); const t = this.paramNear(K, q); const first = e.type === 'conic' ? e.a : e.pts[0], last = e.type === 'conic' ? e.b : e.pts[e.pts.length - 1];
      const A = this.subCurve(K, 0, t), B = this.subCurve(K, t, 1);
      nid = this.newId(PREFIX[e.type]); this.E[nid] = e.type === 'conic' ? { type: 'conic', a: m, b: last, p: m, rho: 0.5, ...cons } : { type: 'bezier', pts: [m, last], ...cons };
      this.setCurvePiece(e, A, first, m); this.setCurvePiece(this.E[nid], B, m, last);
      infer({ type: 'tangent', a: id, b: nid });
    } else if (e.type === 'spline') {
      // the two pieces are new curves through the same points: between them the shape can shift a little
      const pl = this.polyCache[id] || this.poly(id, e); const at = this.curveNear(id, q, e).i ?? 0;
      const idx = e.pts.map((pid) => { const P = this.pt(pid); let b = 0, bd = Infinity; pl.forEach((x, i) => { const d = dist(x, P); if (d < bd) { bd = d; b = i; } }); return b; });
      let k = 0; while (k + 1 < idx.length - 1 && at >= idx[k + 1]) k++;
      const left = [...e.pts.slice(0, k + 1), m], right = [m, ...e.pts.slice(k + 1)];
      const tan = e.tan || {}; const pick = (ids) => { const o = Object.fromEntries(Object.entries(tan).filter(([pid]) => ids.includes(pid))); return Object.keys(o).length ? { tan: o } : {}; };
      this.E[id] = { type: 'spline', pts: left, closed: false, ...pick(left), ...cons }; nid = this.newId('s'); this.E[nid] = { type: 'spline', pts: right, closed: false, ...pick(right), ...cons };
    }
    return [m, nid];
  }

  // ------------------------------------------------------------------------------------------ panel: selection filter, entity properties
  /** A text field of the options panel that applies on Enter / when it loses focus. */
  propField(label, value, onApply, o = {}) {
    const inp = el('input', { type: 'text', class: 'expr', value: String(value ?? ''), spellcheck: false });
    if (o.f) inp.dataset.f = o.f;
    let last = String(value ?? '');
    const go = () => { const v = inp.value.trim(); if (v === last) return; const ok = onApply(v); if (ok === false) inp.value = last; else last = v; };
    inp.onkeydown = (e) => { e.stopPropagation(); if (e.key === 'Enter') { e.preventDefault(); go(); this.enterGuard = performance.now(); if (!o.stay) this.app.viewport.canvas.focus(); } else if (e.key === 'Escape') { inp.value = last; inp.blur(); this.app.viewport.canvas.focus(); } };
    inp.onchange = go;
    return el('div', { class: 'fld row' }, [el('label', { text: label }), inp]);
  }

  buildSelectOptions(o) {
    // what a box selection (and Ctrl+A) picks up
    this.filter ||= { points: true, curves: true, cons: true };
    const chip = (key, label, tip) => { const b = el('button', { class: 'sk-chip' + (this.filter[key] ? ' on' : ''), text: label, title: tip }); b.onclick = () => { this.filter[key] = !this.filter[key]; b.classList.toggle('on', this.filter[key]); }; b.dataset.filter = key; return b; };
    o.appendChild(el('div', { class: 'sk-filter', title: 'What a box selection and Select all pick up' }, [el('span', { class: 'ico', html: icon('filter') }),
      chip('points', 'Points', 'Box-select points'), chip('curves', 'Curves', 'Box-select lines, arcs and other curves'), chip('cons', 'Dimensions', 'Box-select dimensions and constraint glyphs')]));
    const id = this.selE.size === 1 && !this.selC.size ? [...this.selE][0] : null; const e = id ? this.E[id] : null;
    if (e?.type === 'text') {
      this.optsFor = id;
      o.appendChild(this.propField('Text', e.text, (v) => { if (!v) { toast('Type some text'); return false; } this.setEntProps(id, { text: v }); return true; }, { f: 'text', stay: true }));
      const sel = el('select', { class: 'expr' }, [el('option', { value: e.font || 'Arial', text: e.font || 'Arial' })]);
      sel.value = e.font || 'Arial'; sel.dataset.f = 'font';
      sel.onchange = () => this.setEntProps(id, { font: sel.value });
      this.fontList().then((fonts) => { if (!sel.isConnected) return; const cur = sel.value; sel.innerHTML = ''; for (const f of fonts.includes(cur) ? fonts : [cur, ...fonts]) sel.appendChild(el('option', { value: f, text: f })); sel.value = cur; });
      o.appendChild(el('div', { class: 'fld row' }, [el('label', { text: 'Font' }), sel]));
      o.appendChild(this.propField(`Height (${this.unitName()})`, e.h, (v) => { const n = this.numeric(v); if (n !== null && !(n > 0)) { toast('The height must be more than 0'); return false; } this.setEntProps(id, { h: v }); return true; }, { f: 'h' }));
      const chk = (key, label) => { const cb = el('input', { type: 'checkbox' }); cb.checked = !!e[key]; cb.dataset.f = key; cb.onchange = () => this.setEntProps(id, { [key]: cb.checked }); return el('label', { class: 'sk-chk' }, [cb, label]); };
      o.appendChild(el('div', { class: 'fld row chk' }, [chk('bold', 'Bold'), chk('italic', 'Italic')]));
      o.appendChild(el('div', { class: 'sk-note quiet', text: 'The letters are closed outlines: Extrude can pick them. Drag the two baseline points to move and turn the text.' }));
    } else if (e?.type === 'conic') {
      this.optsFor = id;
      o.appendChild(this.propField('Rho', round(e.rho ?? 0.5, 4), (v) => { const r = parseFloat(v); if (!(r > 0 && r < 1)) { toast('Rho is between 0 and 1 (0.5 = a parabola)'); return false; } this.setEntProps(id, { rho: r }); return true; }, { f: 'rho' }));
      o.appendChild(el('div', { class: 'sk-note quiet', text: 'Below 0.5 an ellipse, 0.5 a parabola, above 0.5 a hyperbola. Dragging the curve changes it too.' }));
    } else if (e?.type === 'image') {
      this.optsFor = id;
      const rg = el('input', { type: 'range', min: '5', max: '100', step: '5', value: String(Math.round((e.opacity ?? 0.6) * 100)) }); rg.dataset.f = 'opacity';
      let was = e.opacity ?? 0.6;            // (the slider shows the change live; the edit itself is one undo step from the old value)
      rg.oninput = () => { const cur = this.E[id]; if (!cur) return; cur.opacity = +rg.value / 100; this.buildImages(); this.redraw(); };
      rg.onchange = () => { const v = +rg.value / 100; const cur = this.E[id]; if (!cur) return; cur.opacity = was; this.setEntProps(id, { opacity: v }).then((r) => { if (r) was = v; }); };
      o.appendChild(el('div', { class: 'fld row' }, [el('label', { text: 'Opacity' }), rg]));
      const w = dist(this.pt(e.a), this.pt(e.b));
      o.appendChild(el('div', { class: 'sk-note quiet', text: `${this.fmtLen(w, 2)} × ${this.fmtLen(w * (e.aspect || 1), 2, true)}. To scale it, dimension the distance between its two lower corners (D).` }));
    }
  }

  /** Names of the fonts a text can use (asked from the server once). */
  fontList() { this._fonts ||= this.service('fonts').then((r) => (r?.fonts?.length ? r.fonts : ['Arial', 'DejaVu Sans'])).catch(() => ['Arial', 'DejaVu Sans']); return this._fonts; }

  buildUseOptions(o) {
    const st = this.app.state; const others = (st.doc.features || []).filter((f) => f.type === 'sketch' && f.id !== this.fid && st.sketches?.[f.id]);
    if (!others.length) return;
    o.appendChild(el('div', { class: 'sk-note quiet', text: 'Use a whole sketch:' }));
    for (const f of others.slice(-8)) o.appendChild(el('button', { class: 'sk-wide', text: `All of ${f.name}`, title: 'Project every curve of that sketch into this one', onclick: () => this.useSketch(f.id) }));
  }

  /** Use / project every curve (and loose point) of another sketch. */
  useSketch(fid) {
    const sk = this.app.state.sketches?.[fid]; if (!sk) return;
    let added = 0, skipped = 0;
    return this.apply(() => {
      const used = new Set();
      for (const [id, e] of Object.entries(sk.entities || {})) {
        if (e.type === 'point' || id.includes('~') || e.type === 'text' || e.type === 'image') continue;
        if (e.construction) continue;
        for (const q of [e.a, e.b, e.c, e.s, e.e, e.p, ...(e.pts || [])]) if (q) used.add(q);
        const r = this.projectHit({ kind: 'skedge', sketch: fid, id });
        if (r.error) skipped++; else if (!r.had) added++; else if (this.E[r.id].construction) { delete this.E[r.id].construction; added++; }
      }
      for (const [id, e] of Object.entries(sk.entities || {})) if (e.type === 'point' && !e.hidden && !used.has(id) && !id.includes('~')) { const r = this.projectHit({ kind: 'skpoint', sketch: fid, id }); if (!r.error && !r.had) added++; }
      return added ? undefined : false;
    }).then((r) => {
      const name = this.app.feature(fid)?.name || 'that sketch';
      if (!r) toast(skipped ? `Nothing of ${name} could be projected` : `${name} is already in this sketch`);
      else toast(`${added} ${added === 1 ? 'entity' : 'entities'} of ${name} projected${skipped ? ` · ${skipped} could not be (splines and texts are not projected)` : ''}`, 'ok');
      return r;
    });
  }

  // ------------------------------------------------------------------------------------------ nudge, chains
  /** Move the selection by a plane vector (arrow keys); the constraints are kept, as in a drag.  False = nothing to move. */
  nudge(d) {
    if (this.tool !== 'select' || this.editor || this.typed) return false;
    const pts = {};
    for (const id of this.selE) { const e = this.E[id]; if (!e) continue; for (const q of e.type === 'point' ? [id] : this.pointsOf(e)) if (this.E[q] && !this.E[q].fixed) pts[q] = add(this.pt(q), d); }
    const circ = !Object.keys(pts).length; if (circ) return false;
    this.queue(async () => {
      const before = this.snap();
      const r = await this.solve({ drag: { points: pts } });
      if (!r || r.error || !r.ok || r.rejected) { toast('The constraints do not let the selection move that way'); return; }
      this.adopt(r);
      if (this.snap() !== before) { this.undoStack.push(before); this.redoStack = []; }
      this.changed();
    });
    return true;
  }

  /** The curves joined end to end with curve id (through shared end points and coincident ends). */
  chainOf(id) {
    const e0 = this.E[id]; if (!e0) return [];
    const tied = (pid) => [pid, ...this.C.filter((c) => c.type === 'coincident' && (c.a === pid || c.b === pid)).map((c) => (c.a === pid ? c.b : c.a)).filter((x) => this.ent(x)?.type === 'point')];
    const seen = new Set([id]); const todo = [id];
    while (todo.length) {
      const e = this.E[todo.pop()];
      for (const end of this.endsOf(e)) for (const q of tied(end)) for (const cid of this.curvesAt(q)) {
        const ce = this.E[cid]; if (seen.has(cid) || !this.endsOf(ce).includes(q) || !!ce.construction !== !!e0.construction || ce.handle) continue;
        seen.add(cid); todo.push(cid);
      }
    }
    return [...seen];
  }

  dbl_select(e, p) {
    const h = this.hitTest(p); if (!h || !this.E[h.id]) return;
    const en = this.E[h.id];
    if (en.type === 'text') { this.select(h.id, false); const i = this.optsEl?.querySelector('input[data-f=text]'); i?.focus(); i?.select(); return; }
    if (en.type === 'point' || !this.endsOf(en).length) return;
    const chain = this.chainOf(h.id); if (chain.length < 2) return;
    if (!(e.shiftKey || e.ctrlKey || e.metaKey)) { this.selE.clear(); this.selC.clear(); }
    for (const c of chain) this.selE.add(c);
    this.selectionChanged();
  }

  /** A whole curve / selection is being dragged: the first of its points that would land on something decides. */
  groupSnap(d, ev, uv) {
    const delta = sub(uv, d.uv0); let best = null;
    for (const k of d.keys) {
      const q = add(d.base[k], delta); const sp = this.toScreen(q);
      const s = this.snapAt({ x: sp[0], y: sp[1] }, ev, { exclude: d.excludeAll, drag: true, noExt: true });
      if (!s.kind || s.kind === 'align') continue;
      const shift = dist([s.u, s.v], q) * this.pxmm;
      if (!best || shift < best.shift) best = { s, shift, k };
    }
    if (!best) return null;
    best.s.for = best.k; best.s.cons = best.s.cons.filter((c) => c.type === 'coincident' || c.type === 'midpoint');
    return best.s;
  }

  // ------------------------------------------------------------------------------------------ model geometry you cannot see or have not hovered
  /** Corners, circle centres and straight / circular edges of every visible part, seen along the sketch normal: what the
   *  inference offers besides what is under the cursor on screen (the GPU pick only knows visible things). */
  modelSnaps() {
    const vp = this.app.viewport; const key = `${this.app.state?.rev ?? 0}|${vp.bodies.size}|${this.plane.origin}|${this.plane.normal}`;
    if (this._ms?.key === key) return this._ms;
    const pts = [], edges = []; const n = this.plane.normal; let budget = 6000; const seen = new Set();
    const put = (uv, ext, kind) => { const k = kind + Math.round(uv[0] * 1e4) + ',' + Math.round(uv[1] * 1e4); if (seen.has(k)) return; seen.add(k); pts.push({ uv, ext, kind }); };
    for (const [bid, bv] of vp.bodies) {
      if (!bv.group?.visible || !bv.header || !bv.arrays) continue;
      const V = bv.arrays.vertices || [];
      for (let i = 0; i * 3 + 2 < V.length && budget > 0; i++, budget--) put(this.toLocal([V[i * 3], V[i * 3 + 1], V[i * 3 + 2]]), { hit: { kind: 'vertex', body: bid, index: i } }, 'point');
      (bv.header.edges || []).forEach((m, i) => {
        if (budget <= 0) return; budget--;
        if (m.type === 'circle' && m.center && m.r && Math.abs(dot3(m.axis || n, n)) > 0.9999) put(this.toLocal(m.center), { hit: { kind: 'edge', body: bid, index: i }, at: 'center' }, 'centre');
        if (m.type === 'line' || (m.type === 'circle' && m.center)) edges.push({ hit: { kind: 'edge', body: bid, index: i } });
      });
    }
    this._ms = { key, pts, edges, shapes: new Map() };
    return this._ms;
  }

  /** A model corner / circle centre within reach of screen point p: {m, d} or null. */
  modelPointNear(pxd, tol) {
    let best = null;
    for (const m of this.modelSnaps().pts) { const d = pxd(m.uv); if (d <= tol && (!best || d < best.d)) best = { d, m }; }
    return best;
  }

  /** A straight or circular model edge passing under plane point raw (also one hidden behind a face): {hit, sh, q} or null. */
  modelEdgeNear(raw) {
    const M = this.modelSnaps(); const tol = this.px(SNAP_CURVE - 2); let best = null;
    for (const ed of M.edges) {
      let sh = M.shapes.get(ed);
      if (sh === undefined) { sh = this.extShape(ed.hit); if (!sh || (sh.kind !== 'line' && sh.kind !== 'circ')) sh = null; M.shapes.set(ed, sh); }
      if (!sh) continue;
      const nr = this.nearShape(sh, raw); if (nr.d <= tol && (!best || nr.d < best.d)) best = { d: nr.d, hit: ed.hit, sh, q: nr.pt };
    }
    return best;
  }

  // ------------------------------------------------------------------------------------------ patterns after they are made
  /** What a pattern group is made of: {type, group, cons, count, seedPts, copies: Map k -> Map(seed point -> copy point),
   *  linear: {A0, dEnd, line}; circular: {centre, step (degrees)}}. */
  patternInfo(group) {
    const cons = this.C.filter((c) => c.group === group && (c.type === 'pattern' || c.type === 'rotate')); if (!cons.length) return null;
    const type = cons[0].type; const copies = new Map(); const seed = new Set();
    for (const c of cons) { seed.add(c.a); if (!copies.has(c.n)) copies.set(c.n, new Map()); copies.get(c.n).set(c.a, c.b); }
    const info = { type, group, cons, seedPts: seed, copies };
    if (type === 'pattern') {
      const A0 = cons[0].c, dEnd = cons[0].d; seed.add(A0); if (!copies.has(1)) copies.set(1, new Map()); copies.get(1).set(A0, dEnd);
      const line = Object.entries(this.E).find(([, e]) => e.type === 'line' && e.construction && ((e.a === A0 && e.b === dEnd) || (e.a === dEnd && e.b === A0)))?.[0] || null;
      Object.assign(info, { A0, dEnd, line });
    } else Object.assign(info, { centre: cons[0].c, step: parseFloat(cons[0].value) });
    info.count = Math.max(...copies.keys()) + 1;
    const inSet = (e, set) => { const ps = this.pointsOf(e); return ps.length > 0 && ps.every((q) => set.has(q)); };
    info.seedCurves = Object.entries(this.E).filter(([id, e]) => e.type !== 'point' && id !== info.line && inSet(e, seed)).map(([id]) => id);
    info.copyCurves = (k) => { const set = new Set(copies.get(k)?.values() || []); return Object.entries(this.E).filter(([id, e]) => e.type !== 'point' && id !== info.line && inSet(e, set)).map(([id]) => id); };
    return info;
  }

  /** Count labels of the patterns, and for a circular pattern the angle between its instances drawn as a dimension. */
  buildPatternLabels(seen) {
    this.patDims = [];
    const groups = [...new Set(this.C.filter((c) => (c.type === 'pattern' || c.type === 'rotate') && c.group).map((c) => c.group))];
    for (const group of groups) {
      const I = this.patternInfo(group); if (!I) continue;
      let text, L, g = null;
      if (I.type === 'rotate') {
        // the seed point farthest from the centre and its first copy carry the angle
        const C0 = this.pt(I.centre); let best = null; for (const [a, b] of I.copies.get(1) || []) { const d = dist(this.pt(a), C0); if (!best || d > best.d) best = { a, b, d }; }
        if (!best || best.d < 1e-9) continue;
        const a0 = ang(C0, this.pt(best.a)); const sw = wrapPi(ang(C0, this.pt(best.b)) - a0); const R = best.d + this.px(26); const n = Math.max(6, Math.ceil(Math.abs(sw) / (Math.PI / 40))); const arc = [];
        for (let i = 0; i <= n; i++) { const a = a0 + sw * i / n; arc.push([C0[0] + R * Math.cos(a), C0[1] + R * Math.sin(a)]); }
        L = add(C0, mul([Math.cos(a0 + sw / 2), Math.sin(a0 + sw / 2)], R + this.px(16)));
        g = { kind: 'ang', X: C0, arc, ext: [[this.pt(best.a), arc[0]], [this.pt(best.b), arc[n]]], L };
        text = `${I.count} × ${fmt(Math.abs(I.step), 2)}°`;
      } else {
        const A = this.pt(I.A0), B = this.pt(I.dEnd); if (dist(A, B) < 1e-9) continue;
        L = add(lerp(A, B, 0.5), mul(perp(unit(sub(B, A))), -this.px(16))); text = `${I.count} ×`;
      }
      const key = 'pat:' + group; seen.add(key);
      let lab = this.labels.get(key);
      if (!lab) {
        lab = el('div', { class: 'sk-dim pat', title: 'Pattern: double-click to change the number of instances' + (I.type === 'rotate' ? ' or the angle' : ' (its spacing is the dimension next to it)') });
        lab.onpointerdown = (e) => { e.stopPropagation(); e.preventDefault(); const c = this.C.find((x) => x.group === group); if (c) this.selectCon(c.id, e.shiftKey || e.ctrlKey || e.metaKey); };
        lab.ondblclick = (e) => { e.stopPropagation(); this.openPatternEditor(group); };
        this.labels.set(key, lab); this.labelHost.appendChild(lab);
      }
      lab.textContent = text; lab.className = 'sk-dim pat' + (this.patEdit === group ? ' sel' : '');
      this.patDims.push({ group, g, L });
    }
  }

  openPatternEditor(group) {
    const I = this.patternInfo(group); if (!I) return;
    if (this.tool !== 'select') this.setTool('select');
    this.patEdit = group; this.pat = { count: I.count, step: I.type === 'rotate' ? I.step : null };
    this.buildOptions(); this.buildLabels(); this.redraw();
    setTimeout(() => { const i = this.optsEl?.querySelector('input[data-f=pcount]'); i?.focus(); i?.select(); }, 20);
  }

  buildPatternOptions(o) {
    const I = this.patternInfo(this.patEdit); if (!I) { this.patEdit = null; return; }
    const P = this.pat; const circ = I.type === 'rotate'; const full = circ && Math.abs(Math.abs(I.step) * I.count - 360) < 1e-6;
    o.appendChild(el('div', { class: 'sk-lhead' }, [el('span', { text: circ ? 'Circular pattern' : 'Linear pattern' })]));
    const num = (label, key, f, check) => { const inp = el('input', { type: 'text', class: 'expr', value: String(P[key]), spellcheck: false }); inp.dataset.f = f;
      inp.onkeydown = (e) => { e.stopPropagation(); if (e.key === 'Enter') { e.preventDefault(); inp.onchange(); this.enterGuard = performance.now(); this.app.viewport.canvas.focus(); this.applyPatternEdit(); } else if (e.key === 'Escape') { this.app.viewport.canvas.focus(); this.escape(); } };
      inp.onchange = () => { const v = check(inp.value.trim()); if (v === null) { inp.value = String(P[key]); return; } P[key] = v; inp.value = String(v); };
      return el('div', { class: 'fld row' }, [el('label', { text: label }), inp]); };
    o.appendChild(num('Instances', 'count', 'pcount', (v) => { const n = Math.round(+v); if (!(n >= 2 && n <= 200)) { toast('Instances: 2 to 200'); return null; } if (full && P.step !== null) P.step = round(360 / n * Math.sign(I.step || 1), 6); const a = this.optsEl.querySelector('input[data-f=pstep]'); if (a && P.step !== null) a.value = String(P.step); return n; }));
    if (circ) o.appendChild(num('Angle between °', 'step', 'pstep', (v) => { const a = this.degrees(v); if (a === null || Math.abs(a) < 1e-6 || Math.abs(a) > 360) { toast('Type the angle from one instance to the next'); return null; } return a; }));
    else o.appendChild(el('div', { class: 'sk-note quiet', text: 'The spacing is the dimension on the dashed line from the first instance to the second: double-click it.' }));
    o.appendChild(el('div', { class: 'btns' }, [el('button', { text: 'Close', onclick: () => this.escape() }), el('button', { class: 'primary', text: 'Apply', onclick: () => this.applyPatternEdit() })]));
  }

  applyPatternEdit() { const g = this.patEdit, P = this.pat; if (!g || !P) return null; return this.editPattern(g, { count: P.count, step: P.step ?? undefined }).then((r) => { if (r) { this.patEdit = null; this.buildOptions(); this.buildLabels(); this.redraw(); } return r; }); }

  /** Change a pattern that exists: more or fewer instances, and for a circular one the angle between them. */
  editPattern(group, { count, step }) {
    return this.apply(() => {
      const I = this.patternInfo(group); if (!I) return false;
      const n0 = I.count; const n1 = count ?? n0; let changed = false;
      const T = (k, st) => {
        if (I.type === 'pattern') { const d = sub(this.pt(I.dEnd), this.pt(I.A0)); return (q) => add(q, mul(d, k)); }
        const c = this.pt(I.centre); const a = st * k * DEG; const cs = Math.cos(a), sn = Math.sin(a);
        return (q) => { const v = sub(q, c); return [c[0] + cs * v[0] - sn * v[1], c[1] + sn * v[0] + cs * v[1]]; };
      };
      const st = I.type === 'rotate' ? (step ?? I.step) : null;
      if (I.type === 'rotate' && step !== undefined && Math.abs(step - I.step) > 1e-9) {
        // a new angle: every copy goes to where it belongs (the solver would not always find its way from the old place)
        for (const c of I.cons) { c.value = String(round(step, 6)); const q = T(c.n, step)(this.pt(c.a)); const b = this.E[c.b]; if (b && !b.fixed) { b.x = q[0]; b.y = q[1]; } }
        changed = true;
      }
      if (n1 < n0) {
        for (let k = Math.max(n1, 1); k < n0; k++) { const pts = [...(I.copies.get(k)?.values() || [])]; this.removeEntities([...I.copyCurves(k), ...pts]); for (const q of pts) if (this.E[q] && !this.curvesAt(q).length) delete this.E[q]; }
        this.cleanRefs(); changed = true;
      } else if (n1 > n0) {
        const lone = [...I.seedPts].filter((q) => !I.seedCurves.some((cid) => this.pointsOf(this.E[cid]).includes(q)) && !(I.type === 'pattern' && q === I.A0 && I.seedCurves.length));
        const clip = this.extract([...I.seedCurves, ...lone]); const pids = Object.keys(clip.E).filter((id) => clip.E[id].type === 'point');
        const circles = Object.keys(clip.E).filter((id) => clip.E[id].type === 'circle');
        for (let k = n0; k < n1; k++) {
          const map = this.instantiate(clip, T(k, st), { noCons: true });
          for (const pid of pids) this.addCon(I.type === 'pattern' ? { type: 'pattern', a: pid, b: map.get(pid), c: I.A0, d: I.dEnd, n: k, group } : { type: 'rotate', a: pid, b: map.get(pid), c: I.centre, value: String(round(st, 6)), n: k, group });
          for (const c of circles) this.addCon({ type: 'equal', a: c, b: map.get(c) });
        }
        changed = true;
      }
      return changed ? undefined : false;
    }, { fail: () => 'The pattern does not fit the other constraints that way' });
  }

  /** The reference pictures of the visible sketches that are not open in the editor (the viewport draws curves only). */
  showImages(st) {
    const vp = this.app.viewport; if (!vp?.groups?.extra) return;
    this.shownImgs ||= new Map(); const seen = new Set();
    for (const [fid, sk] of Object.entries(st?.sketches || {})) {
      if (sk.visible === false || (this.active && fid === this.fid) || !sk.plane) continue;
      for (const [id, e] of Object.entries(sk.entities || {})) {
        const a = sk.entities[e.a], b = sk.entities[e.b]; if (e.type !== 'image' || !e.src || !a || !b) continue;
        const key = fid + ':' + id; seen.add(key);
        let o = this.shownImgs.get(key);
        if (!o || o.src !== e.src) {
          if (o) { vp.groups.extra.remove(o.mesh); o.mesh.geometry.dispose(); o.mesh.material.map?.dispose(); o.mesh.material.dispose(); }
          const tex = new THREE.TextureLoader().load(e.src, () => vp.requestRender()); tex.colorSpace = THREE.SRGBColorSpace;
          const g = new THREE.BufferGeometry(); g.setAttribute('position', new THREE.Float32BufferAttribute(new Float32Array(12), 3));
          g.setAttribute('uv', new THREE.Float32BufferAttribute([0, 0, 1, 0, 1, 1, 0, 1], 2)); g.setIndex([0, 1, 2, 0, 2, 3]);
          const mesh = new THREE.Mesh(g, new THREE.MeshBasicMaterial({ map: tex, transparent: true, depthWrite: false, side: THREE.DoubleSide }));
          mesh.renderOrder = 1; vp.groups.extra.add(mesh); o = { mesh, src: e.src }; this.shownImgs.set(key, o);
        }
        const A = [a.x, a.y], B = [b.x, b.y]; const n = mul(perp(sub(B, A)), e.aspect || 1); const pos = o.mesh.geometry.attributes.position;
        [A, B, add(B, n), add(A, n)].forEach((q, i) => { const w = vp.planeToWorld(sk.plane, q[0], q[1]); pos.setXYZ(i, w.x, w.y, w.z); });
        pos.needsUpdate = true; o.mesh.geometry.computeBoundingSphere(); o.mesh.geometry.computeBoundingBox();
        o.mesh.material.opacity = Math.min(1, Math.max(0.05, e.opacity ?? 0.6));
      }
    }
    for (const [key, o] of this.shownImgs) if (!seen.has(key)) { vp.groups.extra.remove(o.mesh); o.mesh.geometry.dispose(); o.mesh.material.map?.dispose(); o.mesh.material.dispose(); this.shownImgs.delete(key); }
    vp.requestRender();
  }
}

/** Polyline of a curve of another sketch (plane coordinates of that sketch), as the viewport draws it. */
function Viewport_curvePoints(vp, e, sk, id) { return vp.constructor.curvePoints(e, sk.entities, sk.polylines, id) || []; }

function _polDist(p, a, b) { const d = sub(b, a); return cross(d, sub(p, a)) / (len(d) || 1e-12); }
