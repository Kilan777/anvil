"""Unfolding a sheet-metal part into its flat pattern.

The folded solid is walked along ONE skin (the side of the sheet the base wall's seed face is on).  From a flat
wall face the walk crosses a straight edge into a cylinder face when that cylinder is a bend: its axis is parallel
to the edge, the wall is tangent to it there, and a concentric cylinder one thickness away exists (the other skin
of the same bend).  On the far side of the bend the next wall starts.  Every face reached gets a rigid transform
into the flat:

    M_next = M_wall . translate(theta * rho * e) . rotate(axis, -theta)

(turn the next wall back about the bend axis until it lies in the wall's plane, then push it out by the bend
allowance; ``rho`` is the neutral radius, ``e`` the direction across the edge).  Wall faces are transformed
exactly (holes, filleted corners, any trim made by any feature come along); a bend face is mapped through its
own cylindrical coordinates ``(distance along the axis, angle * rho)``, which unrolls it to the strip of width
``theta * rho`` between the two walls, with whatever has been cut into it.

The pieces are united in the flat plane; the result is the flat outline with its inner loops, the bend centre
lines with direction, angle and radius, and the bend table.
"""
from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass, field

import numpy as np
from OCP.BRep import BRep_Tool
from OCP.BRepAdaptor import BRepAdaptor_Curve, BRepAdaptor_Surface
from OCP.BRepAlgoAPI import BRepAlgoAPI_Fuse
from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace, BRepBuilderAPI_MakePolygon
from OCP.BRepClass import BRepClass_FaceClassifier
from OCP.BRepGProp import BRepGProp
from OCP.BRepPrimAPI import BRepPrimAPI_MakePrism
from OCP.BRepTools import BRepTools, BRepTools_WireExplorer
from OCP.GProp import GProp_GProps
from OCP.GeomAbs import GeomAbs_Circle, GeomAbs_Cylinder, GeomAbs_Line, GeomAbs_Plane
from OCP.ShapeUpgrade import ShapeUpgrade_UnifySameDomain
from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE, TopAbs_IN, TopAbs_ON, TopAbs_REVERSED, TopAbs_WIRE
from OCP.TopExp import TopExp, TopExp_Explorer
from OCP.TopoDS import TopoDS
from OCP.collections import (IndexedDataMap_TopoDS_Shape_List_TopoDS_Shape_TopTools_ShapeMapHasher as _AncMap,
                             List_TopoDS_Shape)
from OCP.gp import gp_Dir, gp_Pln, gp_Pnt, gp_Vec, gp_Ax3

from .. import topo
from ..geom import Axis, Plane, T_rotate, T_translate, apply_T, transform_shape, unit, vertex_point
from . import model as SM


class UnfoldError(Exception):
    pass


@dataclass
class _Rec:
    face: object
    kind: str                       # plane | cyl | other
    n: np.ndarray | None = None     # plane: outward normal
    o: np.ndarray | None = None     # plane: a point on it
    ao: np.ndarray | None = None    # cylinder: a point on the axis
    ad: np.ndarray | None = None    # cylinder: axis direction
    R: float = 0.0
    convex: bool = False            # cylinder: material is inside the radius (an outside skin)


@dataclass
class Flat:
    """A flat pattern, in the coordinates of the base wall's plane (``frame``), sheet from z = 0 to z = t."""
    faces: list                     # planar TopoDS_Face(s) at z = 0, normal +z
    frame: Plane                    # where the flat coordinates sit in the model (normal = into the sheet)
    t: float
    bends: list = field(default_factory=list)    # bend table rows, each with "lines": [[[x, y], [x, y]], ...]
    walls: int = 0
    area: float = 0.0
    overlap: float = 0.0            # area lost when the pieces were united: > 0 means the flat overlaps itself
    bbox: list | None = None        # [[x0, y0], [x1, y1]]
    skipped: int = 0                # skin faces of the part the walk could not place (not flat, not a bend)

    def loops(self, deflection=0.05):
        """[{"outer": bool, "pts": [[x, y], ...]}] closed polylines of the outline and the cut-outs."""
        out = []
        for f in self.faces:
            ow = BRepTools.OuterWire_s(f)
            for w in _wires(f):
                out.append({"outer": bool(w.IsSame(ow)), "pts": [[round(float(x), 6), round(float(y), 6)]
                                                                 for x, y in _wire_polyline(w, f, deflection)]})
        return out

    def table(self):
        return [{k: v for k, v in b.items() if k != "lines"} for b in self.bends]

    def solid(self):
        """The flat sheet as a solid, in flat coordinates."""
        from .. import kernel as K
        sols = [BRepPrimAPI_MakePrism(f, gp_Vec(0, 0, self.t), True).Shape() for f in self.faces]
        return sols[0] if len(sols) == 1 else K.compound(sols)

    def to_json(self):
        return {"thickness": self.t, "walls": self.walls, "area": round(self.area, 6),
                "size": [round(self.bbox[1][0] - self.bbox[0][0], 6), round(self.bbox[1][1] - self.bbox[0][1], 6)] if self.bbox else None,
                "bbox": self.bbox, "overlap": round(self.overlap, 6), "bends": self.bends, "loops": self.loops(),
                "frame": self.frame.to_json()}


# --------------------------------------------------------------------------- face / edge records
def _np(p):
    return np.array([p.X(), p.Y(), p.Z()])


def _records(shape) -> dict:
    out = {}
    for f in topo.faces(shape):
        ad = BRepAdaptor_Surface(f)
        st = ad.GetType()
        rev = f.Orientation() == TopAbs_REVERSED
        if st == GeomAbs_Plane:
            pl = ad.Plane()
            n = _np(pl.Axis().Direction())
            if not pl.Direct():
                n = -n
            out[hash(f)] = _Rec(f, "plane", n=-n if rev else n, o=_np(pl.Location()))
        elif st == GeomAbs_Cylinder:
            cy = ad.Cylinder()
            ax = cy.Axis()
            out[hash(f)] = _Rec(f, "cyl", ao=_np(ax.Location()), ad=_np(ax.Direction()), R=cy.Radius(),
                                convex=(cy.Direct() != rev))
        else:
            out[hash(f)] = _Rec(f, "other")
    return out


def _edge_faces(shape) -> dict:
    m = _AncMap()
    TopExp.MapShapesAndAncestors_s(shape, TopAbs_EDGE, TopAbs_FACE, m)
    return {hash(m.FindKey(i)): [hash(f) for f in m.FindFromIndex(i)] for i in range(1, m.Extent() + 1)}


def _line(edge):
    """(p0, p1) of a straight edge, else None."""
    ad = BRepAdaptor_Curve(edge)
    if ad.GetType() != GeomAbs_Line:
        return None
    return _np(ad.Value(ad.FirstParameter())), _np(ad.Value(ad.LastParameter()))


def _wires(face):
    ex = TopExp_Explorer(face, TopAbs_WIRE)
    out = []
    while ex.More():
        out.append(TopoDS.Wire(ex.Current()))
        ex.Next()
    return out


def _on_face(face, p, tol=1e-7) -> bool:
    c = BRepClass_FaceClassifier(face, gp_Pnt(*p), tol)
    return c.State() in (TopAbs_IN, TopAbs_ON)


def _inside_face(face, p, tol=1e-7) -> bool:
    return BRepClass_FaceClassifier(face, gp_Pnt(*p), tol).State() == TopAbs_IN


def _area(shape) -> float:
    g = GProp_GProps()
    BRepGProp.SurfaceProperties_s(shape, g)
    return abs(g.Mass())


def _edge_points(edge, reverse: bool, exact_ends_only: bool, deflection=0.05):
    """Points along an edge from its start to (not including) its end, in travel order."""
    ad = BRepAdaptor_Curve(edge)
    u0, u1 = ad.FirstParameter(), ad.LastParameter()
    if reverse:
        u0, u1 = u1, u0
    if exact_ends_only:
        return [_np(ad.Value(u0))]
    g = GProp_GProps()
    BRepGProp.LinearProperties_s(edge, g)
    n = int(min(max(12, g.Mass() / max(deflection * 8, 1e-3)), 120))
    if ad.GetType() == GeomAbs_Circle:
        r = ad.Circle().Radius()
        ang = abs(u1 - u0)
        step = 2 * math.acos(max(1 - deflection / max(r, deflection), -1.0)) if r > deflection else 0.5
        n = int(min(max(4, math.ceil(ang / max(step, 1e-3))), 180))
    return [_np(ad.Value(u0 + (u1 - u0) * i / n)) for i in range(n)]


def _wire_edges(wire, face):
    """[(edge, travelled against its parameter?)] in order round the wire."""
    out = []
    ex = BRepTools_WireExplorer(wire, face)
    while ex.More():
        e = ex.Current()
        if not BRep_Tool.Degenerated_s(e):
            out.append((e, e.Orientation() == TopAbs_REVERSED))
        ex.Next()
    return out


def _wire_polyline(wire, face, deflection=0.05):
    pts = []
    for e, rev in _wire_edges(wire, face):
        straight = BRepAdaptor_Curve(e).GetType() == GeomAbs_Line
        pts += [p[:2] for p in _edge_points(e, rev, straight, deflection)]
    return pts


def _poly_area(pts):
    a = 0.0
    for i in range(len(pts)):
        x0, y0 = pts[i]
        x1, y1 = pts[(i + 1) % len(pts)]
        a += x0 * y1 - x1 * y0
    return a / 2


def _clean(pts, tol=1e-7):
    out = []
    for p in pts:
        if not out or abs(p[0] - out[-1][0]) > tol or abs(p[1] - out[-1][1]) > tol:
            out.append(p)
    while len(out) > 1 and abs(out[0][0] - out[-1][0]) <= tol and abs(out[0][1] - out[-1][1]) <= tol:
        out.pop()
    return out


def polygon_face_xy(outer, holes=()):
    """A face in the plane z = 0 (normal +z) from 2D polygons."""
    pln = gp_Pln(gp_Ax3(gp_Pnt(0, 0, 0), gp_Dir(0, 0, 1), gp_Dir(1, 0, 0)))

    def wire(pts, ccw):
        pts = _clean(pts)
        if len(pts) < 3:
            return None
        if (_poly_area(pts) > 0) != ccw:
            pts = pts[::-1]
        mk = BRepBuilderAPI_MakePolygon()
        for x, y in pts:
            mk.Add(gp_Pnt(float(x), float(y), 0.0))
        mk.Close()
        return mk.Wire()
    ow = wire(outer, True)
    if ow is None:
        return None
    mk = BRepBuilderAPI_MakeFace(pln, ow, True)
    for h in holes:
        hw = wire(h, False)
        if hw is not None:
            mk.Add(hw)
    return mk.Face()


# --------------------------------------------------------------------------- seed
def seed_frame(rec: _Rec, hint: dict | None = None) -> Plane:
    """Flat coordinates for a seed face: in its plane, z into the sheet.  `hint` (the model's seed entry) may carry
    the origin "o" and x direction "x" of the sketch the base wall was drawn in, so that the flat is in the
    coordinates of that sketch; otherwise x is as horizontal as the plane allows."""
    n = -unit(rec.n)                                # into the material
    origin = (rec.o @ n) * n
    x = np.array([1.0, 0, 0]) if abs(n[2]) > 0.999 else unit(np.cross([0, 0, 1.0], n))
    if hint and hint.get("x") is not None:
        hx = np.array(hint["x"], float)
        hx = hx - (hx @ n) * n
        if np.linalg.norm(hx) > 1e-6:
            x = unit(hx)
            if hint.get("o") is not None:
                ho = np.array(hint["o"], float)
                origin = ho - ((ho - rec.o) @ n) * n
    return Plane(origin, x, n)


def find_seed(body, model: dict):
    """The base wall's skin face on the body as it is now (by persistent name, else by where it was)."""
    sd = model.get("seed") or {}
    p = np.array(sd.get("p", [0, 0, 0]), float)
    n = np.array(sd.get("n", [0, 0, 1]), float)
    best, bd = None, 1e18
    for by_name in (True, False):
        for f in body.faces():
            ad = BRepAdaptor_Surface(f)
            if ad.GetType() != GeomAbs_Plane:
                continue
            if by_name and (not sd.get("name") or body.face_name(f) != sd["name"]):
                continue
            pl = ad.Plane()
            fn = _np(pl.Axis().Direction()) * (1.0 if pl.Direct() else -1.0) * (-1.0 if f.Orientation() == TopAbs_REVERSED else 1.0)
            if float(fn @ n) < 1 - 1e-6:
                if by_name:
                    d = 1e6 + float(np.linalg.norm(_centroid(f) - p))      # the wall was moved: still the right name
                else:
                    continue
            else:
                off = abs(float((p - _np(pl.Location())) @ fn))
                if not by_name and off > 1e-5:
                    continue
                d = off * 1e3 + float(np.linalg.norm(_centroid(f) - p))
            if d < bd:
                best, bd = f, d
        if best is not None:
            return best
    return None


def _centroid(shape):
    g = GProp_GProps()
    BRepGProp.SurfaceProperties_s(shape, g)
    return _np(g.CentreOfMass())


# --------------------------------------------------------------------------- the walk
def unfold(shape, seed_face, t: float, rho_fn, k_for_axis=None, deflection=0.05, hint=None) -> Flat:
    """Unfold `shape` starting at the skin face `seed_face`.

    rho_fn(r, theta) -> neutral radius;  k_for_axis(origin, dir) -> a K-factor override for the bend on that
    axis, or None."""
    recs = _records(shape)
    ef = _edge_faces(shape)
    seed = recs.get(hash(seed_face))
    if seed is None or seed.kind != "plane":
        raise UnfoldError("the base wall of the sheet-metal part was not found")
    tol = 1e-5 * max(1.0, t)
    cyls = [r for r in recs.values() if r.kind == "cyl"]
    frame = seed_frame(seed, hint)
    M0 = np.linalg.inv(frame.T())
    visited = {hash(seed.face)}
    queue = deque([(seed, M0, 0)])
    n_walls = 1
    pieces, areas = [], []
    bends = {}

    def others(edge, me):
        return [recs[h] for h in ef.get(hash(edge), []) if h != hash(me.face) and h in recs]

    def has_partner(ao, ad, radius, convex):
        for c in cyls:
            if c.convex != convex or abs(c.R - radius) > 10 * tol or abs(abs(float(c.ad @ ad)) - 1) > 1e-7:
                continue
            w = c.ao - ao
            if float(np.linalg.norm(w - (w @ ad) * ad)) < 10 * tol:
                return True
        return False

    while queue:
        F, M, depth = queue.popleft()
        flat_face = TopoDS.Face(transform_shape(F.face, M).Reversed())
        pieces.append(flat_face)
        areas.append(_area(flat_face))
        for e in topo.edges(F.face):
            for G in others(e, F):
                if hash(G.face) in visited:
                    continue
                if G.kind == "plane":
                    # the same wall in two faces (a boolean that was not merged)
                    if float(G.n @ F.n) > 1 - 1e-9 and abs(float((G.o - F.o) @ F.n)) < tol:
                        visited.add(hash(G.face))
                        queue.append((G, M, depth))
                    continue
                if G.kind != "cyl":
                    continue
                ln = _line(e)
                if ln is None:
                    continue
                fr = _bend_frame(F, G, ln, t, tol, has_partner)
                if fr is None:
                    continue
                # every face of this bend: the cylinder may be in several pieces
                group = [G]
                visited.add(hash(G.face))
                stack = [G]
                while stack:
                    X = stack.pop()
                    for e2 in topo.edges(X.face):
                        if _line(e2) is None:
                            continue
                        for Y in others(e2, X):
                            if Y.kind == "cyl" and hash(Y.face) not in visited and Y.convex == G.convex \
                                    and abs(Y.R - G.R) < tol and _same_axis(Y, G, tol):
                                visited.add(hash(Y.face))
                                group.append(Y)
                                stack.append(Y)
                theta = 0.0
                for X in group:
                    for v in topo.vertices(X.face):
                        theta = max(theta, fr.phi(np.array(vertex_point(v))))
                if theta < 1e-9:
                    continue
                k = k_for_axis(fr.c, fr.w) if k_for_axis else None
                rho = fr.r + k * t if k is not None else rho_fn(fr.r, theta)
                if rho <= 0:
                    raise UnfoldError("the bend rule gives a negative bend allowance for one of the bends")
                sphi_all = []
                for X in group:
                    loops2d = []
                    for w in _wires(X.face):
                        sp = []
                        for ed, rev in _wire_edges(w, X.face):
                            ct = BRepAdaptor_Curve(ed).GetType()
                            for P in _edge_points(ed, rev, ct in (GeomAbs_Line, GeomAbs_Circle), deflection):
                                sp.append((float((P - fr.p) @ fr.w), fr.phi(P)))
                        # a point on the far tangent line may come out as 0 instead of theta (and the other way round)
                        sp = _fix_wrap(sp, theta)
                        sphi_all.append(sp)
                        loops2d.append([tuple(apply_T(M, fr.p + s * fr.w + ph * rho * fr.e)[:2]) for s, ph in sp])
                    if not loops2d:
                        continue
                    loops2d.sort(key=lambda L: -abs(_poly_area(L)))
                    sf = polygon_face_xy(loops2d[0], loops2d[1:])
                    if sf is not None:
                        pieces.append(sf)
                        areas.append(_area(sf))
                # centre line(s) of the bend, broken where the bend is cut
                mid = theta / 2
                xs = []
                for sp in sphi_all:
                    for i in range(len(sp)):
                        (s0, p0), (s1, p1) = sp[i], sp[(i + 1) % len(sp)]
                        if (p0 - mid) * (p1 - mid) < 0:
                            xs.append(s0 + (s1 - s0) * (mid - p0) / (p1 - p0))
                xs.sort()
                if len(xs) % 2 or not xs:
                    allv = [s for sp in sphi_all for s, _ in sp]
                    xs = [min(allv), max(allv)] if allv else []
                lines = []
                for i in range(0, len(xs) - 1, 2):
                    a2 = apply_T(M, fr.p + xs[i] * fr.w + mid * rho * fr.e)[:2]
                    b2 = apply_T(M, fr.p + xs[i + 1] * fr.w + mid * rho * fr.e)[:2]
                    if np.linalg.norm(b2 - a2) > 1e-7:
                        lines.append([[round(float(a2[0]), 6), round(float(a2[1]), 6)], [round(float(b2[0]), 6), round(float(b2[1]), 6)]])
                c0 = fr.c - float(fr.c @ fr.w) * fr.w           # the axis point nearest the origin: the same for every piece
                wd = fr.w * (1.0 if tuple(np.round(fr.w, 6)) >= tuple(np.round(-fr.w, 6)) else -1.0)
                key = (tuple(np.round(c0, 4)), tuple(np.round(wd, 5)), round(fr.R, 5), fr.up, round(theta, 7))
                row = bends.get(key)
                if row is None:
                    row = bends[key] = {"angle": round(math.degrees(theta), 6), "radius": round(fr.r, 6),
                                        "direction": "up" if fr.up else "down",
                                        "k_factor": round((rho - fr.r) / t, 6), "allowance": round(theta * rho, 6),
                                        "deduction": round(2 * (fr.r + t) * (math.tan(theta / 2) if theta <= math.pi / 2 + 1e-12 else 1.0)
                                                           - theta * rho, 6),
                                        "axis": {"origin": [round(float(x), 6) for x in fr.c], "dir": [round(float(x), 6) for x in fr.w]},
                                        "lines": [], "depth": depth}
                row["lines"] += lines
                # the walls on the far side
                for X in group:
                    for e2 in topo.edges(X.face):
                        ln2 = _line(e2)
                        if ln2 is None:
                            continue
                        ph = fr.phi((ln2[0] + ln2[1]) / 2)
                        if ph < 1e-6 or abs(ph - theta) > 1e-6:
                            continue
                        rad = fr.radial0 * math.cos(ph) + fr.e * math.sin(ph)
                        for H in others(e2, X):
                            if H.kind != "plane" or hash(H.face) in visited or abs(abs(float(H.n @ rad)) - 1) > 1e-6:
                                continue
                            visited.add(hash(H.face))
                            n_walls += 1
                            MH = M @ T_translate(ph * rho * fr.e) @ T_rotate(Axis(fr.c, fr.w), -math.degrees(ph))
                            queue.append((H, MH, depth + 1))
    # unite the pieces in the flat plane
    faces = _unite(pieces)
    area = sum(_area(f) for f in faces)
    rows = sorted(bends.values(), key=lambda b: (b["depth"], b["lines"][0] if b["lines"] else []))
    for i, b in enumerate(rows):
        b["id"] = f"B{i + 1}"
        b["order"] = i + 1
        b["length"] = round(sum(math.dist(a, c) for a, c in b["lines"]), 6)
        b.pop("depth", None)
    bb = None
    pts = [p for f in faces for w in _wires(f) for p in _wire_polyline(w, f, deflection)]
    if pts:
        arr = np.array(pts)
        bb = [[round(float(arr[:, 0].min()), 6) + 0.0, round(float(arr[:, 1].min()), 6) + 0.0],
              [round(float(arr[:, 0].max()), 6) + 0.0, round(float(arr[:, 1].max()), 6) + 0.0]]
    return Flat(faces=faces, frame=frame, t=t, bends=rows, walls=n_walls, area=area, overlap=max(sum(areas) - area, 0.0), bbox=bb)


def _fix_wrap(sp, theta):
    """Angles of a wire's points on a bend: put a stray 0 / theta (the two are the same line only for a closed
    tube, which a bend never is) next to its neighbours."""
    if theta < math.pi * 1.5:
        return sp
    out = list(sp)
    for i, (s, ph) in enumerate(out):
        if ph > theta + 1e-6:
            out[i] = (s, ph - 2 * math.pi)
    return out


def _same_axis(a: _Rec, b: _Rec, tol) -> bool:
    if abs(abs(float(a.ad @ b.ad)) - 1) > 1e-7:
        return False
    w = a.ao - b.ao
    return float(np.linalg.norm(w - (w @ b.ad) * b.ad)) < 10 * tol


@dataclass
class _Frame:
    p: np.ndarray           # a point on the near tangent line
    w: np.ndarray           # axis direction, such that turning about it by +phi goes from the wall into the bend
    e: np.ndarray           # in the wall's plane, across the edge, away from the wall
    radial0: np.ndarray     # from the axis to the tangent line
    c: np.ndarray           # the axis point level with p
    R: float                # radius of the skin's cylinder
    r: float                # inside radius of the bend
    up: bool                # the bend turns towards the sheet's far side (this skin is on the outside of the bend)

    def phi(self, P) -> float:
        v = np.asarray(P, float) - self.c
        v = v - (v @ self.w) * self.w
        a = math.atan2(float(v @ self.e), float(v @ self.radial0))
        return a + 2 * math.pi if a < -1e-7 else max(a, 0.0)


def _bend_frame(F: _Rec, G: _Rec, ln, t, tol, has_partner) -> _Frame | None:
    p0, p1 = ln
    a = unit(G.ad)
    d = p1 - p0
    L = float(np.linalg.norm(d))
    if L < 1e-9 or abs(abs(float(d @ a)) / L - 1) > 1e-7:
        return None
    pm = (p0 + p1) / 2
    c = G.ao + float((pm - G.ao) @ a) * a
    rad = pm - c
    if abs(float(np.linalg.norm(rad)) - G.R) > 10 * tol:
        return None
    radial0 = unit(rad)
    dot = float(radial0 @ F.n)
    if abs(abs(dot) - 1) > 1e-6:
        return None                     # the wall is not tangent to the cylinder here (a hole, a corner fillet)
    up = dot > 0
    if up != G.convex:
        return None
    r = G.R - t if up else G.R
    if r < -10 * tol:
        return None
    r = max(r, 0.0)
    if up:
        if r > 10 * tol and not has_partner(G.ao, a, r, False):
            return None
    elif not has_partner(G.ao, a, G.R + t, True):
        return None
    cand = unit(np.cross(a, F.n))
    eps = min(1e-3, L * 0.1)
    if _inside_face(F.face, pm - eps * cand):
        e = cand
    elif _inside_face(F.face, pm + eps * cand):
        e = -cand
    else:
        return None
    return _Frame(p=pm, w=unit(np.cross(radial0, e)), e=e, radial0=radial0, c=c, R=G.R, r=r, up=up)


def _unite(pieces: list) -> list:
    if not pieces:
        return []
    if len(pieces) == 1:
        return [pieces[0]]
    try:
        op = BRepAlgoAPI_Fuse()
        a, b = List_TopoDS_Shape(), List_TopoDS_Shape()
        a.Append(pieces[0])
        for p in pieces[1:]:
            b.Append(p)
        op.SetArguments(a)
        op.SetTools(b)
        op.SetFuzzyValue(1e-6)
        op.SetRunParallel(False)
        op.Build()
        if not op.IsDone():
            return list(pieces)
        u = ShapeUpgrade_UnifySameDomain(op.Shape(), True, True, False)
        u.SetLinearTolerance(1e-5)
        u.SetAngularTolerance(1e-6)
        u.Build()
        faces = topo.faces(u.Shape())
        return faces or list(pieces)
    except Exception:  # noqa: BLE001
        return list(pieces)


# --------------------------------------------------------------------------- for a body
def unfold_body(body, model: dict | None = None, deflection=0.05) -> Flat:
    model = model or SM.get(body)
    if model is None:
        raise UnfoldError("this part is not a sheet-metal part")
    seed = find_seed(body, model)
    if seed is None:
        raise UnfoldError("the base wall of the sheet-metal part no longer exists")
    t = model["t"]
    flat = unfold(body.shape, seed, t, lambda r, th: SM.rho(model, r, th),
                  (lambda o, d: (SM.bend_override(model, o, d) or {}).get("k")) if model.get("bends") else None, deflection,
                  hint=model.get("seed"))
    return flat
