"""Planar curve chains and their offsets: the 2D work behind thin extrude / revolve and ribs.

A *chain* is an ordered run of sketch curves joined end to end (open, or closed into a loop).  Offsetting a
chain sideways gives the second wall of a thin feature; corners are mitred (the offset curves are extended
until they meet), tangent joins stay tangent.  Everything is done in the coordinates of the sketch plane.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, replace

import numpy as np
from OCP.BRep import BRep_Tool
from OCP.BRepAdaptor import BRepAdaptor_Curve
from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeEdge, BRepBuilderAPI_MakeFace, BRepBuilderAPI_MakeWire
from OCP.GC import GC_MakeArcOfCircle
from OCP.Geom import Geom_OffsetCurve, Geom_TrimmedCurve
from OCP.GeomAbs import GeomAbs_C2, GeomAbs_Circle, GeomAbs_Line
from OCP.GeomConvert import GeomConvert_ApproxCurve
from OCP.gp import gp_Ax2, gp_Circ, gp_Dir, gp_Pnt

from .. import kernel as K
from .. import topo
from ..feature import FeatureError
from ..geom import Plane

TOL = 1e-6


@dataclass
class Seg:
    """One curve of a chain, in sketch-plane coordinates, running from p0 to p1."""
    kind: str                    # line | arc | curve
    name: str
    p0: np.ndarray
    p1: np.ndarray
    c: np.ndarray | None = None  # arc centre
    r: float = 0.0
    sweep: float = 0.0           # arc: signed angle from p0 to p1 (positive = counter-clockwise); ±2π for a full circle
    edge: object = None          # curve: the 3D edge
    rev: bool = False            # curve: travelled against the edge's parameter
    offset: float = 0.0          # curve: sideways offset already applied (left positive)
    normal: object = None        # curve: the plane normal (reference direction of the offset)

    def reversed(self):
        return replace(self, p0=self.p1, p1=self.p0, sweep=-self.sweep, rev=not self.rev, offset=-self.offset)

    def a0(self):
        d = self.p0 - self.c
        return math.atan2(d[1], d[0])

    def tangent(self, at_end: bool):
        if self.kind == "line":
            return _unit(self.p1 - self.p0)
        if self.kind == "arc":
            d = (self.p1 if at_end else self.p0) - self.c
            t = np.array([-d[1], d[0]]) / max(np.linalg.norm(d), 1e-12)
            return t if self.sweep > 0 else -t
        return None

    def point_at(self, f: float):
        if self.kind == "line":
            return self.p0 + (self.p1 - self.p0) * f
        if self.kind == "arc":
            a = self.a0() + self.sweep * f
            return self.c + self.r * np.array([math.cos(a), math.sin(a)])
        return None

    def length(self):
        if self.kind == "line":
            return float(np.linalg.norm(self.p1 - self.p0))
        if self.kind == "arc":
            return abs(self.sweep) * self.r
        return K._edge_len(self.edge)


@dataclass
class Chain:
    segs: list
    closed: bool = False


def _unit(v):
    n = np.linalg.norm(v)
    return v / n if n > 1e-15 else v


def _left(t):
    return np.array([-t[1], t[0]])


# --------------------------------------------------------------------------- edges -> chains
def seg_from_edge(edge, plane: Plane, name: str) -> Seg:
    ad = BRepAdaptor_Curve(edge)
    u0, u1 = ad.FirstParameter(), ad.LastParameter()

    def at(u):
        p = ad.Value(u)
        return plane.to_local([p.X(), p.Y(), p.Z()])[:2]
    p0, p1 = at(u0), at(u1)
    t = ad.GetType()
    if t == GeomAbs_Line:
        return Seg("line", name, p0, p1)
    if t == GeomAbs_Circle:
        ci = ad.Circle()
        o = ci.Location()
        c = plane.to_local([o.X(), o.Y(), o.Z()])[:2]
        r = ci.Radius()
        if abs(u1 - u0) >= 2 * math.pi - 1e-9:
            return Seg("arc", name, p0, p0.copy(), c, r, 2 * math.pi)
        pm = at((u0 + u1) / 2)
        cross = (pm[0] - p0[0]) * (p1[1] - pm[1]) - (pm[1] - p0[1]) * (p1[0] - pm[0])
        return Seg("arc", name, p0, p1, c, r, abs(u1 - u0) * (1.0 if cross > 0 else -1.0))
    return Seg("curve", name, p0, p1, edge=edge, normal=plane.normal)


def chains_from_edges(edges: dict, plane: Plane) -> list:
    """Join named edges (all in the plane) into chains.  Curves that meet at a branch point start new chains."""
    segs = [seg_from_edge(e, plane, n) for n, e in edges.items()]
    loops = [Chain([s], True) for s in segs if np.linalg.norm(s.p1 - s.p0) < TOL]      # full circles, closed splines
    segs = [s for s in segs if np.linalg.norm(s.p1 - s.p0) >= TOL]
    scale = max([float(np.abs(np.concatenate([s.p0, s.p1])).max()) for s in segs] + [1.0])
    tol = max(1e-6, 1e-7 * scale)
    nodes = []

    def node(p):
        for i, q in enumerate(nodes):
            if np.linalg.norm(q - p) < tol:
                return i
        nodes.append(p)
        return len(nodes) - 1
    ends = [(node(s.p0), node(s.p1)) for s in segs]
    at = {}
    for i, (a, b) in enumerate(ends):
        at.setdefault(a, []).append(i)
        at.setdefault(b, []).append(i)
    used = set()
    chains = []

    def walk(i, start_node):
        out = []
        n = start_node
        while i is not None and i not in used:
            used.add(i)
            a, b = ends[i]
            s = segs[i] if a == n else segs[i].reversed()
            out.append(s)
            n = b if a == n else a
            nxt = [j for j in at[n] if j not in used]
            i = nxt[0] if (len(at[n]) == 2 and nxt) else None
        return out, n
    # open runs first: start wherever a curve ends alone or at a branch
    for n, lst in sorted(at.items()):
        if len(lst) != 2:
            for i in lst:
                if i not in used:
                    run, _ = walk(i, n)
                    chains.append(Chain(run, False))
    for i in range(len(segs)):
        if i not in used:
            run, endn = walk(i, ends[i][0])
            chains.append(Chain(run, endn == ends[i][0]))
    return chains + loops


def chains_from_face(face, plane: Plane, names: dict | None = None) -> list:
    """The boundary loops of a planar face as closed chains.  names: {name: edge} used to label the curves."""
    out = []
    n = 0
    for w in _wires(face):
        d = {}
        for e in topo.edges(w):
            nm = K._entity_for_edge(e, names) if names else None
            if nm is None or nm in d:
                nm = f"{nm or 'e'}~{n}"
                n += 1
            d[nm] = e
        out += chains_from_edges(d, plane)
    return out


def _wires(shape):
    from OCP.TopAbs import TopAbs_WIRE
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS
    ex = TopExp_Explorer(shape, TopAbs_WIRE)
    out = []
    while ex.More():
        out.append(TopoDS.Wire(ex.Current()))
        ex.Next()
    return out


# --------------------------------------------------------------------------- offsetting
def _offset_seg(s: Seg, d: float, suffix: str, plane: Plane) -> Seg:
    name = s.name + suffix
    if abs(d) < 1e-12:
        return replace(s, name=name)
    if s.kind == "line":
        n = _left(_unit(s.p1 - s.p0)) * d
        return replace(s, name=name, p0=s.p0 + n, p1=s.p1 + n)
    if s.kind == "arc":
        r = s.r - d if s.sweep > 0 else s.r + d          # left of a counter-clockwise arc is its centre
        if r <= 1e-9:
            raise FeatureError(f"the wall is thicker than the radius of an arc ({s.r:.4g} mm)", "thickness")
        k = r / s.r
        return replace(s, name=name, r=r, p0=s.c + (s.p0 - s.c) * k, p1=s.c + (s.p1 - s.c) * k)
    # free-form curve: the exact offset curve; its ends are where the curve's normals put them
    out = replace(s, name=name, offset=s.offset + d)
    ad = BRepAdaptor_Curve(seg_edge(out, plane))
    ends = []
    for u in (ad.FirstParameter(), ad.LastParameter()):
        q = ad.Value(u)
        ends.append(plane.to_local([q.X(), q.Y(), q.Z()])[:2])
    out.p0, out.p1 = (ends[1], ends[0]) if s.rev else (ends[0], ends[1])
    return out


def _carrier_hits(a: Seg, b: Seg):
    """Intersections of the infinite line / full circle each segment lies on."""
    def line(s):
        return s.p0, _unit(s.p1 - s.p0)
    if a.kind == "line" and b.kind == "line":
        (p, u), (q, v) = line(a), line(b)
        den = u[0] * v[1] - u[1] * v[0]
        if abs(den) < 1e-12:
            return []
        w = q - p
        t = (w[0] * v[1] - w[1] * v[0]) / den
        return [p + u * t]
    if a.kind == "line" or b.kind == "line":
        ln, ar = (a, b) if a.kind == "line" else (b, a)
        p, u = line(ln)
        w = p - ar.c
        bq = float(w @ u)
        disc = bq * bq - (float(w @ w) - ar.r ** 2)
        if disc < -1e-12:
            return []
        sq = math.sqrt(max(disc, 0.0))
        return [p + u * (-bq + sq), p + u * (-bq - sq)]
    dv = b.c - a.c
    d = float(np.linalg.norm(dv))
    if d < 1e-12 or d > a.r + b.r + 1e-12 or d < abs(a.r - b.r) - 1e-12:
        return []
    x = (d * d + a.r ** 2 - b.r ** 2) / (2 * d)
    h = math.sqrt(max(a.r ** 2 - x * x, 0.0))
    e = dv / d
    m = a.c + e * x
    return [m + _left(e) * h, m - _left(e) * h]


def _retrim(s: Seg, p, at_end: bool) -> Seg:
    """Move one end of an offset segment to p (a point on its carrier)."""
    if s.kind == "line":
        d0 = _unit(s.p1 - s.p0)
        out = replace(s, p1=p) if at_end else replace(s, p0=p)
        if float((out.p1 - out.p0) @ d0) <= 1e-9:
            raise FeatureError("the wall is too thick for the shortest sketch line", "thickness")
        return out
    full = abs(abs(s.sweep) - 2 * math.pi) < 1e-9
    sign = 1.0 if s.sweep > 0 else -1.0
    ang = lambda q: math.atan2(q[1] - s.c[1], q[0] - s.c[0])  # noqa: E731
    a_old = ang(s.p1 if at_end else s.p0)
    da = (ang(p) - a_old + math.pi) % (2 * math.pi) - math.pi          # smallest signed move of that end
    sweep = s.sweep + da if at_end else s.sweep - da
    if full or sweep * sign <= 1e-9 or abs(sweep) >= 2 * math.pi:
        raise FeatureError("the wall is too thick for one of the sketch arcs", "thickness")
    return replace(s, p1=p, sweep=sweep) if at_end else replace(s, p0=p, sweep=sweep)


def offset_chain(chain: Chain, d: float, plane: Plane, suffix: str = "") -> Chain:
    """The chain moved sideways by d (positive = to the left of the direction of travel), corners mitred."""
    segs = [_offset_seg(s, d, suffix, plane) for s in chain.segs]
    if abs(d) < 1e-12:
        return Chain(segs, chain.closed)
    n = len(segs)
    out = list(segs)
    extra = {}               # index -> joining segments inserted after it
    pairs = [(i, i + 1) for i in range(n - 1)] + ([(n - 1, 0)] if chain.closed and n > 1 else [])
    for i, j in pairs:
        a, b = out[i], out[j]
        if np.linalg.norm(a.p1 - b.p0) < 1e-9:
            continue
        joint = chain.segs[i].p1
        if a.kind != "curve" and b.kind != "curve":
            hits = _carrier_hits(a, b)
            if hits:
                x = min(hits, key=lambda h: np.linalg.norm(h - a.p1) + np.linalg.norm(h - b.p0))
                out[i] = _retrim(a, x, True)
                out[j] = _retrim(b, x, False)
                continue
        # no clean corner (parallel carriers, or a free-form curve): close the gap with an arc about the joint
        va, vb = a.p1 - joint, b.p0 - joint
        sw = (math.atan2(vb[1], vb[0]) - math.atan2(va[1], va[0]) + math.pi) % (2 * math.pi) - math.pi
        if abs(sw) < 1e-9:
            continue
        extra[i] = [Seg("arc", f"{chain.segs[i].name}{suffix}.j", a.p1, b.p0, joint, abs(d), sw)]
    res = []
    for i, s in enumerate(out):
        res.append(s)
        res += extra.get(i, [])
    return Chain(res, chain.closed)


# --------------------------------------------------------------------------- back to OpenCascade
def seg_edge(s: Seg, plane: Plane | None):
    """The 3D edge for a segment (plane is not needed for free-form curves, which carry their own edge)."""
    if s.kind == "curve":
        if abs(s.offset) < 1e-12:
            return s.edge
        u0, u1 = BRep_Tool.Range_s(s.edge)
        curve = BRep_Tool.Curve_s(s.edge, 0.0, 1.0)
        # Geom_OffsetCurve moves along tangent x reference; left of travel is normal x tangent
        off = Geom_OffsetCurve(Geom_TrimmedCurve(curve, u0, u1), s.offset if s.rev else -s.offset, gp_Dir(*s.normal))
        # a plain B-spline is far better behaved in faces and booleans than a lazy offset curve
        try:
            ap = GeomConvert_ApproxCurve(Geom_TrimmedCurve(off, u0, u1), 1e-6, GeomAbs_C2, 400, 8)
            if ap.HasResult():
                return BRepBuilderAPI_MakeEdge(ap.Curve()).Edge()
        except Exception:  # noqa: BLE001
            pass
        return BRepBuilderAPI_MakeEdge(off, u0, u1).Edge()
    w = lambda p: gp_Pnt(*plane.to_world(p[0], p[1]))  # noqa: E731
    if s.kind == "line":
        return BRepBuilderAPI_MakeEdge(w(s.p0), w(s.p1)).Edge()
    if abs(abs(s.sweep) - 2 * math.pi) < 1e-9:
        ax = gp_Ax2(w(s.c), gp_Dir(*plane.normal), gp_Dir(*plane.x))
        return BRepBuilderAPI_MakeEdge(gp_Circ(ax, s.r)).Edge()
    arc = GC_MakeArcOfCircle(w(s.p0), w(s.point_at(0.5)), w(s.p1)).Value()
    return BRepBuilderAPI_MakeEdge(arc).Edge()


def _wire(edges):
    mk = BRepBuilderAPI_MakeWire()
    for e in edges:
        mk.Add(e)
        if not mk.IsDone():
            raise FeatureError("the wall outline does not close (wall too thick for the profile?)", "thickness")
    return mk.Wire()


def thin_faces(chains: list, plane: Plane, left: float, right: float) -> tuple[list, dict]:
    """Wall faces around curve chains: `left` and `right` are the wall thickness on each side of the curves.

    Returns (planar faces, {name: edge}) where the names label the outline for face naming: a curve that stays
    on the sketch curve keeps the curve's name, an offset one gets '.L' / '.R', the flat ends are 'cap.start' /
    'cap.end'."""
    if left + right <= 1e-9:
        raise FeatureError("the wall thickness must be positive", "thickness")
    faces, named = [], {}

    def add(seg, edge):
        nm, k = seg.name, 1
        while nm in named:
            k += 1
            nm = f"{seg.name}~{k}"
        named[nm] = edge
    for ch in chains:
        a = offset_chain(ch, left, plane, ".L" if left > 1e-12 else "")
        b = offset_chain(ch, -right, plane, ".R" if right > 1e-12 else "")
        ea = [seg_edge(s, plane) for s in a.segs]
        eb = [seg_edge(s, plane) for s in b.segs]
        for s, e in zip(a.segs + b.segs, ea + eb):
            add(s, e)
        try:
            if ch.closed:
                fa = BRepBuilderAPI_MakeFace(plane.gp_pln(), _wire(ea), True).Face()
                fb = BRepBuilderAPI_MakeFace(plane.gp_pln(), _wire(eb), True).Face()
                big, small = (fa, fb) if K.face_area(fa) >= K.face_area(fb) else (fb, fa)
                res = K.boolean_shapes("cut", big, small)
                fs = topo.faces(res)
            else:
                a0, a1, b0, b1 = a.segs[0].p0, a.segs[-1].p1, b.segs[0].p0, b.segs[-1].p1
                w = lambda p: gp_Pnt(*plane.to_world(p[0], p[1]))  # noqa: E731
                cap_end = BRepBuilderAPI_MakeEdge(w(a1), w(b1)).Edge()
                cap_start = BRepBuilderAPI_MakeEdge(w(b0), w(a0)).Edge()
                add(Seg("line", f"cap.end.{ch.segs[-1].name}", a1, b1), cap_end)
                add(Seg("line", f"cap.start.{ch.segs[0].name}", b0, a0), cap_start)
                fs = [BRepBuilderAPI_MakeFace(plane.gp_pln(), _wire(ea + [cap_end] + eb[::-1] + [cap_start]), True).Face()]
        except FeatureError:
            raise
        except Exception as e:  # noqa: BLE001
            raise FeatureError("could not build the wall outline (wall too thick for the profile?)", "thickness") from e
        for k, f in enumerate(fs):
            if not K.is_valid(f):
                try:
                    from OCP.ShapeFix import ShapeFix_Shape
                    sf = ShapeFix_Shape(f)
                    sf.Perform()
                    fixed = topo.faces(sf.Shape())
                    if len(fixed) == 1 and K.is_valid(fixed[0]):
                        fs[k] = f = fixed[0]
                except Exception:  # noqa: BLE001
                    pass
            if not K.is_valid(f) or K.face_area(f) < 1e-9:
                raise FeatureError("the wall outline crosses itself (wall too thick for the profile?)", "thickness")
        faces += fs
    if not faces:
        raise FeatureError("no sketch curves to make a wall from", "profile")
    return faces, named
