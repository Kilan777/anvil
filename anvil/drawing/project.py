"""Hidden-line projection of solids onto a view plane (OpenCascade HLRBRep_Algo, exact curves).

    project(shapes, frame) -> {"visible": [...], "hidden": [...], "tangent": [...], "bbox": [x0, y0, x1, y1] | None}

frame = (x, y, z): three orthonormal model vectors; x and y span the sheet (right, up), z points at the viewer.
A point p lands at (p . x, p . y), so the model origin is the origin of the view.

Curves are lists in view coordinates (model millimetres, y up, angles in degrees, counter-clockwise):

    ["L", x1, y1, x2, y2]                       straight segment
    ["C", cx, cy, r]                            full circle
    ["A", cx, cy, r, a0, a1]                    arc from a0 to a1 (a1 > a0)
    ["E", cx, cy, rx, ry, rot, t0, t1]          ellipse (arc): centre, half axes, rotation of the rx axis, parameter range
                                                (t1 - t0 == 360 for a whole ellipse)
    ["P", [x, y, x, y, ...]]                    anything else, as a fine polyline

Three classes come out: visible (sharp edges and silhouettes), hidden (the same, behind something), tangent (visible
smooth edges: where a fillet meets its neighbours).  Line precedence is applied: a hidden or tangent piece lying under
a visible one is removed (the bottom edges of a box seen from above), and coincident duplicates are merged, so counts
and exports are clean.
"""
from __future__ import annotations

import math

import numpy as np
from OCP.BRepAdaptor import BRepAdaptor_Curve
from OCP.BRepLib import BRepLib
from OCP.GCPnts import GCPnts_TangentialDeflection
from OCP.GeomAbs import GeomAbs_Circle, GeomAbs_Ellipse, GeomAbs_Line
from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
from OCP.HLRAlgo import HLRAlgo_Projector
from OCP.HLRBRep import HLRBRep_Algo, HLRBRep_HLRToShape, HLRBRep_PolyAlgo, HLRBRep_PolyHLRToShape

from .. import topo

TOL = 2e-4            # mm: two projected points closer than this are the same point
TWO_PI = 2 * math.pi


# --------------------------------------------------------------------------- edge -> curve
def _pt(ad, t):
    p = ad.Value(t)
    return p.X(), p.Y()


def _edge_curve(edge):
    """One projected edge (it lies in z = 0) as a curve list, or None when it has no length."""
    try:
        ad = BRepAdaptor_Curve(edge)
    except Exception:  # noqa: BLE001
        return None
    t0, t1 = ad.FirstParameter(), ad.LastParameter()
    if not (math.isfinite(t0) and math.isfinite(t1)) or t1 - t0 < 1e-12:
        return None
    kind = ad.GetType()
    a, b = _pt(ad, t0), _pt(ad, t1)
    if kind == GeomAbs_Line:
        if math.hypot(b[0] - a[0], b[1] - a[1]) < TOL:
            return None
        return ["L", a[0], a[1], b[0], b[1]]
    if kind == GeomAbs_Circle:
        ci = ad.Circle()
        c, r = ci.Location(), ci.Radius()
        if r < TOL:
            return None
        if t1 - t0 > TWO_PI - 1e-9:
            return ["C", c.X(), c.Y(), r]
        m = _pt(ad, (t0 + t1) / 2)
        return _arc_through(c.X(), c.Y(), r, a, m, b)
    if kind == GeomAbs_Ellipse:
        el = ad.Ellipse()
        c = el.Location()
        xd = el.XAxis().Direction()
        rx, ry = el.MajorRadius(), el.MinorRadius()
        if ry < TOL:                                             # an ellipse seen edge-on
            return ["L", a[0], a[1], b[0], b[1]] if math.hypot(b[0] - a[0], b[1] - a[1]) > TOL else None
        rot = math.atan2(xd.Y(), xd.X())
        if t1 - t0 > TWO_PI - 1e-9:
            return ["E", c.X(), c.Y(), rx, ry, math.degrees(rot), 0.0, 360.0]
        cr, sr = math.cos(rot), math.sin(rot)

        def par(p):
            dx, dy = p[0] - c.X(), p[1] - c.Y()
            return math.atan2((-dx * sr + dy * cr) / ry, (dx * cr + dy * sr) / rx)
        pa, pm, pb = par(a), par(_pt(ad, (t0 + t1) / 2)), par(b)
        s0, s1 = _ccw_range(pa, pm, pb)
        return ["E", c.X(), c.Y(), rx, ry, math.degrees(rot), math.degrees(s0), math.degrees(s1)]
    # anything else: a fine polyline (a straight one becomes a segment)
    try:
        d = GCPnts_TangentialDeflection(ad, 0.08, 0.004)
        pts = [(d.Value(i + 1).X(), d.Value(i + 1).Y()) for i in range(d.NbPoints())]
    except Exception:  # noqa: BLE001
        pts = [_pt(ad, t0 + (t1 - t0) * i / 16) for i in range(17)]
    if len(pts) < 2:
        return None
    (x0, y0), (x1, y1) = pts[0], pts[-1]
    ln = math.hypot(x1 - x0, y1 - y0)
    if ln > TOL:
        ux, uy = (x1 - x0) / ln, (y1 - y0) / ln
        if all(abs((px - x0) * uy - (py - y0) * ux) < TOL / 4 and -TOL < (px - x0) * ux + (py - y0) * uy < ln + TOL for px, py in pts):
            return ["L", x0, y0, x1, y1]
    elif all(math.hypot(px - x0, py - y0) < TOL for px, py in pts):
        return None
    flat = []
    for px, py in pts:
        flat += [px, py]
    return ["P", flat]


def _ccw_range(a, m, b):
    """Angles (radians) a -> b passing through m, as a counter-clockwise range (s0, s1) with s1 > s0."""
    da = (m - a) % TWO_PI
    db = (b - a) % TWO_PI
    if da <= db:                    # counter-clockwise from a reaches m before b
        return a, a + db
    return b, b + ((a - b) % TWO_PI)


def _arc_through(cx, cy, r, a, m, b):
    aa, am, ab = (math.atan2(p[1] - cy, p[0] - cx) for p in (a, m, b))
    s0, s1 = _ccw_range(aa, am, ab)
    return ["A", cx, cy, r, math.degrees(s0), math.degrees(s1)]


# --------------------------------------------------------------------------- line precedence (overlap removal)
def _subtract(lo, hi, covered):
    """What is left of [lo, hi] after removing the intervals in covered."""
    out = [(lo, hi)]
    for c0, c1 in covered:
        nxt = []
        for a, b in out:
            if c1 <= a or c0 >= b:
                nxt.append((a, b))
                continue
            if c0 > a:
                nxt.append((a, c0))
            if c1 < b:
                nxt.append((c1, b))
        out = nxt
        if not out:
            break
    return out


class _Cover:
    """What has been drawn so far, so that later (weaker) curves lose the parts lying under it.  Straight pieces and
    arcs are kept as ranges on their carrier (line / circle), so pieces that touch end to end come out as one."""

    def __init__(self, tol=TOL):
        self.tol = tol
        self.lines = {}          # bucket -> [[angle, offset, [(lo, hi, class)]]]
        self.circles = {}        # bucket -> [[cx, cy, r, [(a0, a1, class)]]]   (degrees)
        self.others = set()
        self.out = {}            # class -> [curve]   (ellipses and polylines)

    # -- straight segments: (direction angle, signed offset of the line from the origin, range along it)
    def line(self, c, cls):
        x1, y1, x2, y2 = c[1:5]
        ang = math.atan2(y2 - y1, x2 - x1)
        if ang < 0:
            ang += math.pi
        if ang > math.pi - 1e-6:                 # nearly horizontal, pointing left: the same direction as 0
            ang -= math.pi
        ux, uy = math.cos(ang), math.sin(ang)
        off = -x1 * uy + y1 * ux
        s1, s2 = x1 * ux + y1 * uy, x2 * ux + y2 * uy
        lo, hi = min(s1, s2), max(s1, s2)
        qa, qo = 2e-5, 20 * self.tol
        ka, ko = int(math.floor(ang / qa)), int(math.floor(off / qo))
        hit = None
        for da in (-1, 0, 1):
            for do in (-1, 0, 1):
                for ent in self.lines.get((ka + da, ko + do), ()):
                    if abs(ent[0] - ang) < 1e-6 and abs(ent[1] - off) < self.tol:
                        hit = ent
        if hit is None:
            hit = [ang, off, []]
            self.lines.setdefault((ka, ko), []).append(hit)
        covered = [(a, b) for a, b, _ in hit[2]]
        hit[2].extend((a, b, cls) for a, b in _subtract(lo, hi, covered) if b - a > 2 * self.tol)

    # -- circles and arcs
    def arc(self, c, cls):
        cx, cy, r = c[1:4]
        a0, a1 = (0.0, 360.0) if c[0] == "C" else (c[4] % 360.0, c[4] % 360.0 + (c[5] - c[4]))
        q = 20 * self.tol
        key = (int(math.floor(cx / q)), int(math.floor(cy / q)), int(math.floor(r / q)))
        hit = None
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for dr in (-1, 0, 1):
                    for ent in self.circles.get((key[0] + dx, key[1] + dy, key[2] + dr), ()):
                        if abs(ent[0] - cx) < self.tol and abs(ent[1] - cy) < self.tol and abs(ent[2] - r) < self.tol:
                            hit = ent
        if hit is None:
            hit = [cx, cy, r, []]
            self.circles.setdefault(key, []).append(hit)
        eps = math.degrees(self.tol / max(r, 1e-9))
        covered = []
        for b0, b1, _ in hit[3]:
            for k in (-360.0, 0.0, 360.0):
                covered.append((b0 + k, b1 + k))
        for a, b in _subtract(a0, a1, covered):
            if b - a > 2 * eps:
                a, b = (a - 360.0, b - 360.0) if a >= 360.0 else (a, b)
                hit[3].append((a, b, cls))

    # -- ellipses and polylines: only exact repeats are recognised
    def other(self, c, cls):
        if c[0] == "E":
            sigs = [("E",) + tuple(round(v, 3) for v in c[1:6]) + (round(c[6] % 360, 2), round(c[7] - c[6], 2))]
        else:
            p = c[1]
            m = (len(p) // 4) * 2
            a, mid, b = (round(p[0], 3), round(p[1], 3)), (round(p[m], 3), round(p[m + 1], 3)), (round(p[-2], 3), round(p[-1], 3))
            sigs = [("P", a, mid, b), ("P", b, mid, a)]
        if any(s in self.others for s in sigs):
            return
        self.others.add(sigs[0])
        self.out.setdefault(cls, []).append(c)

    def add(self, c, cls):
        if c[0] == "L":
            self.line(c, cls)
        elif c[0] in ("C", "A"):
            self.arc(c, cls)
        else:
            self.other(c, cls)

    def result(self, classes):
        out = {k: [] for k in classes}
        for ents in self.lines.values():
            for ang, off, ivs in ents:
                ux, uy = math.cos(ang), math.sin(ang)
                ivs = sorted(ivs)
                i = 0
                while i < len(ivs):
                    a, b, cls = ivs[i]
                    while i + 1 < len(ivs) and ivs[i + 1][2] == cls and ivs[i + 1][0] - b < 2 * self.tol:
                        b = ivs[i + 1][1]
                        i += 1
                    out[cls].append(["L", -off * uy + a * ux, off * ux + a * uy, -off * uy + b * ux, off * ux + b * uy])
                    i += 1
        for ents in self.circles.values():
            for cx, cy, r, ivs in ents:
                eps = 2 * math.degrees(self.tol / max(r, 1e-9))
                ivs = sorted(ivs)
                runs = []
                for a, b, cls in ivs:
                    if runs and runs[-1][2] == cls and a - runs[-1][1] < eps:
                        runs[-1][1] = b
                    else:
                        runs.append([a, b, cls])
                if len(runs) > 1 and runs[0][2] == runs[-1][2] and runs[0][0] + 360.0 - runs[-1][1] < eps:   # across 0 / 360
                    runs[0][0] = runs[-1][0] - 360.0
                    runs.pop()
                for a, b, cls in runs:
                    out[cls].append(["C", cx, cy, r] if b - a > 360.0 - eps else ["A", cx, cy, r, a, b])
        for cls, items in self.out.items():
            out[cls].extend(items)
        return out


# --------------------------------------------------------------------------- the projection
def _curves(compound):
    if compound is None or compound.IsNull():
        return []
    BRepLib.BuildCurves3d_s(compound)
    out = []
    for e in topo.edges(compound):
        c = _edge_curve(e)
        if c is not None:
            out.append(c)
    return out


def curve_bbox(c):
    """(x0, y0, x1, y1) of one curve list."""
    k = c[0]
    if k == "L":
        return min(c[1], c[3]), min(c[2], c[4]), max(c[1], c[3]), max(c[2], c[4])
    if k == "C":
        return c[1] - c[3], c[2] - c[3], c[1] + c[3], c[2] + c[3]
    pts = curve_points(c, 48)
    xs, ys = pts[0::2], pts[1::2]
    return min(xs), min(ys), max(xs), max(ys)


def curve_points(c, n=64):
    """A curve as a flat polyline [x, y, x, y, ...] (n: segments of a full turn)."""
    k = c[0]
    if k == "L":
        return [c[1], c[2], c[3], c[4]]
    if k == "P":
        return list(c[1])
    if k in ("C", "A"):
        a0, a1 = (0.0, 360.0) if k == "C" else (c[4], c[5])
        m = max(2, int(math.ceil(n * (a1 - a0) / 360.0)))
        out = []
        for i in range(m + 1):
            a = math.radians(a0 + (a1 - a0) * i / m)
            out += [c[1] + c[3] * math.cos(a), c[2] + c[3] * math.sin(a)]
        return out
    if k == "E":
        cx, cy, rx, ry, rot, t0, t1 = c[1:8]
        cr, sr = math.cos(math.radians(rot)), math.sin(math.radians(rot))
        m = max(2, int(math.ceil(n * (t1 - t0) / 360.0)))
        out = []
        for i in range(m + 1):
            t = math.radians(t0 + (t1 - t0) * i / m)
            x, y = rx * math.cos(t), ry * math.sin(t)
            out += [cx + x * cr - y * sr, cy + x * sr + y * cr]
        return out
    raise ValueError(k)


def bbox_of(curves):
    box = None
    for c in curves:
        b = curve_bbox(c)
        box = b if box is None else (min(box[0], b[0]), min(box[1], b[1]), max(box[2], b[2]), max(box[3], b[3]))
    return None if box is None else [float(v) for v in box]


def project(shapes: list, frame, hidden=True, tangent=True, exact=True) -> dict:
    """Hidden-line projection of TopoDS shapes (already in world position) onto the view plane of frame."""
    x, y, z = (np.asarray(v, float) for v in frame)
    out = {"visible": [], "hidden": [], "tangent": [], "bbox": None, "exact": exact}
    shapes = [s for s in shapes if s is not None and not s.IsNull()]
    if not shapes:
        return out
    pr = HLRAlgo_Projector(gp_Ax2(gp_Pnt(0, 0, 0), gp_Dir(*z), gp_Dir(*x)))
    if exact:
        algo = HLRBRep_Algo()
        for s in shapes:
            algo.Add(s)
        algo.Projector(pr)
        algo.Update()
        algo.Hide()
        hs = HLRBRep_HLRToShape(algo)
        vis = _curves(hs.VCompound()) + _curves(hs.OutLineVCompound())
        tan = _curves(hs.Rg1LineVCompound()) if tangent else []
        hid = (_curves(hs.HCompound()) + _curves(hs.OutLineHCompound())) if hidden else []
    else:
        # the polygonal algorithm works on the triangulation: for shapes the exact one cannot handle
        from OCP.BRepMesh import BRepMesh_IncrementalMesh
        algo = HLRBRep_PolyAlgo()
        for s in shapes:
            BRepMesh_IncrementalMesh(s, 0.05, False, 0.2, True)
            algo.Load(s)
        algo.Projector(pr)
        algo.Update()
        hs = HLRBRep_PolyHLRToShape()
        hs.Update(algo)
        vis = _curves(hs.VCompound()) + _curves(hs.OutLineVCompound())
        tan = _curves(hs.Rg1LineVCompound()) if tangent else []
        hid = (_curves(hs.HCompound()) + _curves(hs.OutLineHCompound())) if hidden else []
    cover = _Cover()
    for name, src in (("visible", vis), ("tangent", tan), ("hidden", hid)):
        for c in src:
            cover.add(c, name)
    out.update(cover.result(("visible", "tangent", "hidden")))
    out["bbox"] = bbox_of(out["visible"] + out["hidden"])
    return out
