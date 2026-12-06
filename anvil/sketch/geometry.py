"""Turn a solved sketch into OCC edges and closed regions (Onshape-style region picking)."""
from __future__ import annotations

import functools
import math
from dataclasses import dataclass, field

import numpy as np
from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeEdge, BRepBuilderAPI_MakeFace, BRepBuilderAPI_MakeWire
from OCP.GC import GC_MakeArcOfCircle
from OCP.gp import gp_Pnt, gp_Circ, gp_Ax2, gp_Dir, gp_Elips
from OCP.BRepAlgoAPI import BRepAlgoAPI_Splitter
from OCP.collections import List_TopoDS_Shape
from OCP.TopExp import TopExp_Explorer
from OCP.TopAbs import TopAbs_FACE, TopAbs_EDGE
from OCP.TopoDS import TopoDS
from OCP.GProp import GProp_GProps
from OCP.BRepGProp import BRepGProp
from OCP.collections import IndexedMap_TopoDS_Shape_TopTools_ShapeMapHasher as IMap

from ..geom import Plane
from ..topo import faces as list_faces, edges as list_edges


@dataclass
class Region:
    key: str
    face: object                 # TopoDS_Face (3D, on the sketch plane)
    depth: int                   # nesting depth (even = material for "all regions")
    area: float
    centroid: list               # world
    centroid2d: list             # sketch coords
    entities: list               # sketch entity ids on the boundary


@dataclass
class SketchGeom:
    plane: Plane
    edges: dict = field(default_factory=dict)        # eid -> TopoDS_Edge (non-construction curves)
    cedges: dict = field(default_factory=dict)       # construction edges
    regions: list = field(default_factory=list)
    points: dict = field(default_factory=dict)       # pid -> world xyz
    points2d: dict = field(default_factory=dict)

    def region(self, key, centroid=None):
        cands = [r for r in self.regions if r.key == key]
        if not cands and "#" in key:
            base = key.split("#")[0]
            cands = [r for r in self.regions if r.key.split("#")[0] == base]
        if not cands and centroid is not None:
            cands = list(self.regions)
        if not cands:
            return None
        if centroid is not None and len(cands) > 1:
            c = np.array(centroid)
            cands.sort(key=lambda r: np.linalg.norm(np.array(r.centroid) - c))
        return cands[0]

    def material_regions(self):
        return [r for r in self.regions if r.depth % 2 == 0]


def _pt(plane: Plane, x, y):
    p = plane.to_world(x, y)
    return gp_Pnt(*p)


TEXT_SEP = "~"           # the edges of a text entity "t1" are "t1~0", "t1~1" ... (one sketch edge per outline piece)
_XY = None


def owner(key: str) -> str:
    """The sketch entity an edge key belongs to (text outlines: "t1~4" -> "t1")."""
    return key.split(TEXT_SEP)[0]


def _xy_plane():
    global _XY
    if _XY is None:
        _XY = Plane(np.zeros(3), np.array([1.0, 0.0, 0.0]), np.array([0.0, 0.0, 1.0]))
    return _XY


def _pnt_array(pts):
    from OCP.collections import Array1_gp_Pnt
    arr = Array1_gp_Pnt(1, len(pts))
    for i, q in enumerate(pts):
        arr.SetValue(i + 1, gp_Pnt(*q))
    return arr


def _real_array(vals):
    from OCP.collections import Array1_double
    arr = Array1_double(1, len(vals))
    for i, v in enumerate(vals):
        arr.SetValue(i + 1, float(v))
    return arr


def bspline_edge(poles3d, degree=None, knots=None, weights=None):
    """Edge of a Bezier curve through control points, or of a clamped B-spline when a flat knot vector is given."""
    from OCP.Geom import Geom_BezierCurve, Geom_BSplineCurve
    from OCP.collections import Array1_int
    n = len(poles3d)
    poles = _pnt_array(poles3d)
    w = _real_array(weights) if weights and len(weights) == n and any(abs(float(x) - 1.0) > 1e-12 for x in weights) else None
    deg = int(degree or n - 1)
    if not knots:
        if deg != n - 1:
            # a clamped uniform B-spline of the given degree
            inner = n - deg - 1
            knots = [0.0] * (deg + 1) + [(i + 1) / (inner + 1) for i in range(inner)] + [1.0] * (deg + 1)
        else:
            if n > 26:
                raise ValueError("a Bezier curve takes at most 26 control points")
            curve = Geom_BezierCurve(poles, w) if w is not None else Geom_BezierCurve(poles)
            return BRepBuilderAPI_MakeEdge(curve).Edge()
    if len(knots) != n + deg + 1:
        raise ValueError("the knot vector does not fit the control points")
    uniq, mult = [], []
    for k in knots:
        if uniq and abs(k - uniq[-1]) < 1e-12:
            mult[-1] += 1
        else:
            uniq.append(float(k))
            mult.append(1)
    ks = _real_array(uniq)
    ms = Array1_int(1, len(mult))
    for i, m in enumerate(mult):
        ms.SetValue(i + 1, min(m, deg + 1))
    curve = Geom_BSplineCurve(poles, w, ks, ms, deg) if w is not None else Geom_BSplineCurve(poles, ks, ms, deg)
    return BRepBuilderAPI_MakeEdge(curve).Edge()


def spline_edge(pts3d, closed=False, tangents=None):
    """Edge of the spline through the points.  tangents: {index: derivative vector} for points with a tangent handle
    (the derivative is taken as it is: 1 = the natural speed of a chord-length parametrisation)."""
    if not tangents:
        from build123d import Edge as _BEdge, Vector as _BVec
        return _BEdge.make_spline([_BVec(*q) for q in pts3d], periodic=closed).wrapped
    from OCP.GeomAPI import GeomAPI_Interpolate
    from OCP.collections import HArray1_gp_Pnt, Array1_gp_Vec, HArray1_bool
    from OCP.gp import gp_Vec
    n = len(pts3d)
    hp = HArray1_gp_Pnt(1, n)
    for i, q in enumerate(pts3d):
        hp.SetValue(i + 1, gp_Pnt(*q))
    it = GeomAPI_Interpolate(hp, bool(closed), 1e-6)
    vecs = Array1_gp_Vec(1, n)
    flags = HArray1_bool(1, n)
    for i in range(n):
        t = tangents.get(i)
        vecs.SetValue(i + 1, gp_Vec(*(t if t is not None else (1.0, 0.0, 0.0))))
        flags.SetValue(i + 1, t is not None)
    it.Load(vecs, flags, False)
    it.Perform()
    if not it.IsDone():
        raise ValueError("the spline could not be built")
    return BRepBuilderAPI_MakeEdge(it.Curve()).Edge()


def spline_tangents(e, P, pts):
    """{index: 2D derivative} of the tangent handles of spline entity e (P(pid) -> (x, y); pts: its points)."""
    out = {}
    handles = e.get("tan") or {}
    ids = list(e["pts"])[:len(pts)]
    for i, pid in enumerate(ids):
        h = handles.get(pid)
        if not h:
            continue
        try:
            hx, hy = P(h)
        except KeyError:
            continue
        dx, dy = hx - pts[i][0], hy - pts[i][1]
        ln = math.hypot(dx, dy)
        if ln < 1e-9:
            continue
        chords = [math.hypot(pts[j][0] - pts[i][0], pts[j][1] - pts[i][1]) for j in (i - 1, i + 1) if 0 <= j < len(pts)]
        ref = max(min(chords) / 3.0, 1e-9) if chords else ln
        k = min(max(ln / ref, 0.05), 20.0) / ln           # a handle a third of the chord long = the natural speed
        out[i] = (dx * k, dy * k)
    return out


@functools.lru_cache(maxsize=64)
def _text_local(text: str, font: str, bold: bool, italic: bool, h: float):
    """Outline edges of a text at the origin of the XY plane (baseline on the x axis, starting at x = 0)."""
    import build123d as bd
    style = {(False, False): bd.FontStyle.REGULAR, (True, False): bd.FontStyle.BOLD, (False, True): bd.FontStyle.ITALIC,
             (True, True): bd.FontStyle.BOLDITALIC}[(bool(bold), bool(italic))]
    sk = bd.Text(text, font_size=float(h), font=font or "Arial", font_style=style, text_align=(bd.TextAlign.LEFT, bd.TextAlign.BOTTOM))
    edges = []
    for f in sk.faces():
        for w in [f.outer_wire()] + list(f.inner_wires()):
            edges.extend(x.wrapped for x in w.edges())
    polys = [discretize(e, 0.004 * float(h) + 1e-4)[:, :2] for e in edges]
    return edges, polys


def text_height(e, variables=None) -> float:
    from .. import units
    try:
        h = float(units.length(e.get("h", 10.0), variables or {}))
    except Exception:  # noqa: BLE001
        h = 10.0
    return max(h, 1e-3)


def _text_frame(e, P):
    """(origin, unit direction) of a text's baseline in sketch coordinates."""
    ax, ay = P(e["a"])
    bx, by = P(e["b"])
    d = math.hypot(bx - ax, by - ay)
    return (ax, ay), ((bx - ax) / d, (by - ay) / d) if d > 1e-9 else (1.0, 0.0)


def text_edges(e, P, plane: Plane, variables=None):
    """The outline edges of a text entity, placed on the plane."""
    txt = str(e.get("text", ""))
    if not txt.strip():
        return []
    from ..geom import transform_shape
    edges, _polys = _text_local(txt, str(e.get("font") or "Arial"), bool(e.get("bold")), bool(e.get("italic")), round(text_height(e, variables), 6))
    (ox, oy), (ux, uy) = _text_frame(e, P)
    L = np.array([[ux, -uy, 0.0, ox], [uy, ux, 0.0, oy], [0.0, 0.0, 1.0, 0.0], [0.0, 0.0, 0.0, 1.0]])
    T = plane.T() @ L
    return [TopoDS.Edge(transform_shape(x, T)) for x in edges]


def discretize(edge, defl=0.02, angular=0.12):
    """Points along an edge (n x 3)."""
    from OCP.GCPnts import GCPnts_TangentialDeflection
    from OCP.BRepAdaptor import BRepAdaptor_Curve
    ad = BRepAdaptor_Curve(edge)
    d = GCPnts_TangentialDeflection(ad, angular, defl)
    return np.array([[d.Value(i + 1).X(), d.Value(i + 1).Y(), d.Value(i + 1).Z()] for i in range(d.NbPoints())])


def earc_params(e, P):
    """(centre, major end, major, minor, t0, sweep) of an elliptical arc / ellipse entity in sketch coordinates;
    t is the angle parameter measured from the major axis, counter-clockwise."""
    cx, cy = P(e["c"])
    ax_, ay_ = P(e["a"])
    bx, by = P(e["b"])
    ra, rb = math.hypot(ax_ - cx, ay_ - cy), math.hypot(bx - cx, by - cy)
    (mx, my), major, minor = ((ax_, ay_), ra, rb) if ra >= rb else ((bx, by), rb, ra)
    if major <= 1e-9 or minor <= 1e-9:
        return None
    ux, uy = (mx - cx) / major, (my - cy) / major
    if e.get("type") != "earc":
        return (cx, cy), (mx, my), major, minor, 0.0, 2 * math.pi

    def par(pid):
        x, y = P(pid)
        dx, dy = x - cx, y - cy
        return math.atan2((-dx * uy + dy * ux) / minor, (dx * ux + dy * uy) / major)
    t0, t1 = par(e["s"]), par(e["e"])
    sweep = (t1 - t0) % (2 * math.pi)
    return (cx, cy), (mx, my), major, minor, t0, sweep if sweep > 1e-9 else 2 * math.pi


def entity_edges(entities: dict, plane: Plane, include_construction=False, variables=None):
    """Returns ({key: edge}, {key: edge construction}).  A key is the entity id, except for the outline pieces of a
    text ("<id>~<n>")."""
    E = entities
    out, cons = {}, {}

    def P(pid):
        e = E[pid]
        return e["x"], e["y"]

    def W(x, y):
        return tuple(plane.to_world(x, y))

    for eid, e in E.items():
        t = e.get("type")
        if t not in ("line", "circle", "arc", "spline", "ellipse", "earc", "conic", "bezier", "text"):
            continue
        construction = bool(e.get("construction"))
        edge = None
        try:
            if t == "line":
                (x0, y0), (x1, y1) = P(e["a"]), P(e["b"])
                if math.hypot(x1 - x0, y1 - y0) < 1e-9:
                    continue
                edge = BRepBuilderAPI_MakeEdge(_pt(plane, x0, y0), _pt(plane, x1, y1)).Edge()
            elif t == "circle":
                cx, cy = P(e["c"])
                r = float(e["r"])
                if r <= 1e-9:
                    continue
                ax = gp_Ax2(_pt(plane, cx, cy), gp_Dir(*plane.normal), gp_Dir(*plane.x))
                edge = BRepBuilderAPI_MakeEdge(gp_Circ(ax, r)).Edge()
            elif t == "arc":
                cx, cy = P(e["c"])
                ax_, ay_ = P(e["a"])
                bx, by = P(e["b"])
                r = math.hypot(ax_ - cx, ay_ - cy)
                if r <= 1e-9:
                    continue
                a0 = math.atan2(ay_ - cy, ax_ - cx)
                a1 = math.atan2(by - cy, bx - cx)
                ax = gp_Ax2(_pt(plane, cx, cy), gp_Dir(*plane.normal), gp_Dir(*plane.x))
                circ = gp_Circ(ax, r)
                if (a1 - a0) % (2 * math.pi) < 1e-9:
                    edge = BRepBuilderAPI_MakeEdge(circ).Edge()
                else:
                    arc = GC_MakeArcOfCircle(circ, a0, a0 + ((a1 - a0) % (2 * math.pi)), True).Value()
                    edge = BRepBuilderAPI_MakeEdge(arc).Edge()
            elif t in ("ellipse", "earc"):
                # OpenCascade wants the major axis first; the minor one is perpendicular to it by construction
                g = earc_params(e, P)
                if g is None:
                    continue
                (cx, cy), (mx, my), major, minor, t0, sweep = g
                c3 = np.array(plane.to_world(cx, cy), float)
                xdir = np.array(plane.to_world(mx, my), float) - c3
                el = gp_Elips(gp_Ax2(gp_Pnt(*c3), gp_Dir(*plane.normal), gp_Dir(*xdir)), major, minor)
                if sweep >= 2 * math.pi - 1e-9:
                    edge = BRepBuilderAPI_MakeEdge(el).Edge()
                else:
                    from OCP.GC import GC_MakeArcOfEllipse
                    edge = BRepBuilderAPI_MakeEdge(GC_MakeArcOfEllipse(el, t0, t0 + sweep, True).Value()).Edge()
            elif t == "spline":
                pts = [P(p) for p in e["pts"]]
                closed = bool(e.get("closed"))
                if closed and pts[0] == pts[-1]:
                    pts = pts[:-1]
                tan = spline_tangents(e, P, pts)
                edge = spline_edge([W(x, y) for x, y in pts], closed,
                                   {i: tuple(np.array(W(pts[i][0] + d[0], pts[i][1] + d[1])) - np.array(W(*pts[i]))) for i, d in tan.items()})
            elif t == "conic":
                from ..sketch.solver import conic_weight
                poles = [W(*P(e["a"])), W(*P(e["p"])), W(*P(e["b"]))]
                if math.dist(poles[0], poles[2]) < 1e-9:
                    continue
                edge = bspline_edge(poles, weights=[1.0, conic_weight(e), 1.0])
            elif t == "bezier":
                poles = [W(*P(p)) for p in e["pts"]]
                if len(poles) < 2:
                    continue
                edge = bspline_edge(poles, e.get("deg"), e.get("knots"), e.get("w"))
            elif t == "text":
                for k, te in enumerate(text_edges(e, P, plane, variables)):
                    (cons if construction else out)[f"{eid}{TEXT_SEP}{k}"] = te
                continue
        except Exception:  # noqa: BLE001
            continue
        if edge is not None:
            (cons if construction else out)[eid] = edge
    return out, cons


def live_polylines(entities: dict, variables=None, kinds=("spline", "text")) -> dict:
    """Exact polylines (sketch coordinates) of the curves the browser cannot work out itself: splines as the kernel
    builds them and the outlines of texts ("<id>~<n>").  Sent along with every solve of the sketch editor."""
    E = entities
    out = {}

    def P(pid):
        e = E[pid]
        return e["x"], e["y"]

    for eid, e in E.items():
        t = e.get("type")
        if t not in kinds:
            continue
        try:
            if t == "spline":
                pts = [P(p) for p in e["pts"]]
                closed = bool(e.get("closed"))
                if closed and pts[0] == pts[-1]:
                    pts = pts[:-1]
                if len(pts) < 2:
                    continue
                tan = spline_tangents(e, P, pts)
                edge = spline_edge([(x, y, 0.0) for x, y in pts], closed, {i: (d[0], d[1], 0.0) for i, d in tan.items()})
                span = max(max(q[0] for q in pts) - min(q[0] for q in pts), max(q[1] for q in pts) - min(q[1] for q in pts), 1e-6)
                out[eid] = np.round(discretize(edge, 2e-4 * span, 0.06)[:, :2], 6).tolist()
            elif t == "text":
                txt = str(e.get("text", ""))
                if not txt.strip():
                    continue
                _edges, polys = _text_local(txt, str(e.get("font") or "Arial"), bool(e.get("bold")), bool(e.get("italic")), round(text_height(e, variables), 6))
                (ox, oy), (ux, uy) = _text_frame(e, P)
                R = np.array([[ux, uy], [-uy, ux]])
                for k, pl in enumerate(polys):
                    out[f"{eid}{TEXT_SEP}{k}"] = np.round(pl @ R + (ox, oy), 5).tolist()
        except Exception:  # noqa: BLE001
            continue
    return out


def fonts() -> list:
    """Names of the fonts a text can use."""
    try:
        from OCP.Font import Font_FontMgr
        names = sorted({f.FontName().ToCString() for f in Font_FontMgr.GetInstance_s().GetAvailableFonts()})
    except Exception:  # noqa: BLE001
        names = []
    return names or ["Arial", "DejaVu Sans", "DejaVu Serif", "DejaVu Sans Mono"]


def build(entities: dict, plane: Plane, variables=None) -> SketchGeom:
    """Edges + regions for a solved sketch."""
    g = SketchGeom(plane=plane)
    g.edges, g.cedges = entity_edges(entities, plane, variables=variables)
    for pid, e in entities.items():
        if e.get("type") == "point":
            g.points[pid] = plane.to_world(e["x"], e["y"]).tolist()
            g.points2d[pid] = [e["x"], e["y"]]
    if g.edges:
        g.regions = _regions(g.edges, plane)
    return g


def _regions(edges: dict, plane: Plane):
    # bounding square around all edges on the plane
    from ..geom import bbox
    pts = []
    for e in edges.values():
        bb = bbox(e)
        if bb:
            pts += [plane.to_local(bb[0])[:2], plane.to_local(bb[1])[:2]]
    pts = np.array(pts)
    lo, hi = pts.min(0), pts.max(0)
    span = max(hi - lo) + 10.0
    lo, hi = lo - span, hi + span
    corners = [plane.to_world(lo[0], lo[1]), plane.to_world(hi[0], lo[1]), plane.to_world(hi[0], hi[1]), plane.to_world(lo[0], hi[1])]
    wb = BRepBuilderAPI_MakeWire()
    for i in range(4):
        wb.Add(BRepBuilderAPI_MakeEdge(gp_Pnt(*corners[i]), gp_Pnt(*corners[(i + 1) % 4])).Edge())
    big = BRepBuilderAPI_MakeFace(plane.gp_pln(), wb.Wire(), True).Face()

    sp = BRepAlgoAPI_Splitter()
    args = List_TopoDS_Shape()
    args.Append(big)
    tools = List_TopoDS_Shape()
    for e in edges.values():
        tools.Append(e)
    sp.SetArguments(args)
    sp.SetTools(tools)
    sp.SetFuzzyValue(1e-6)
    sp.Build()
    if not sp.IsDone():
        return []
    res = sp.Shape()

    # map split edge pieces -> entity id
    piece_owner = {}
    for eid, e in edges.items():
        lst = _iter_list(sp.Modified(e)) or [e]
        for piece in lst:
            piece_owner[_key(piece)] = owner(eid)
    big_edges = set()
    for be in list_edges(big):
        for piece in (_iter_list(sp.Modified(be)) or [be]):
            big_edges.add(_key(piece))

    faces = list_faces(res)
    info = []
    for f in faces:
        ents, outer = [], False
        ekeys = []
        for e in list_edges(f):
            k = _key(e)
            ekeys.append(k)
            if k in big_edges:
                outer = True
            elif k in piece_owner:
                ents.append(piece_owner[k])
        props = GProp_GProps()
        BRepGProp.SurfaceProperties_s(f, props)
        c = props.CentreOfMass()
        info.append({"face": f, "outer": outer, "ents": sorted(set(ents)), "ekeys": set(ekeys),
                     "area": props.Mass(), "c": [c.X(), c.Y(), c.Z()]})
    # nesting depth by BFS over shared edges, starting from the outside face(s)
    depth = {}
    frontier = [i for i, f in enumerate(info) if f["outer"]]
    for i in frontier:
        depth[i] = -1
    while frontier:
        nxt = []
        for i in frontier:
            for j, f in enumerate(info):
                if j in depth:
                    continue
                if info[i]["ekeys"] & f["ekeys"]:
                    depth[j] = depth[i] + 1
                    nxt.append(j)
        frontier = nxt
    regions = []
    for i, f in enumerate(info):
        if f["outer"]:
            continue
        c2 = plane.to_local(f["c"])[:2].tolist()
        regions.append(Region(key="+".join(f["ents"]), face=f["face"], depth=depth.get(i, 0), area=f["area"],
                              centroid=f["c"], centroid2d=c2, entities=f["ents"]))
    # disambiguate duplicate keys deterministically
    from collections import defaultdict
    groups = defaultdict(list)
    for r in regions:
        groups[r.key].append(r)
    for k, rs in groups.items():
        if len(rs) > 1:
            rs.sort(key=lambda r: (round(r.centroid2d[0], 6), round(r.centroid2d[1], 6)))
            for n, r in enumerate(rs):
                r.key = f"{k}#{n}"
    return regions


def _iter_list(lst):
    return list(lst)


def _key(shape):
    """Hashable identity of an OCC sub-shape (TShape + location, orientation-insensitive)."""
    return hash(shape)
