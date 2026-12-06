"""Drawing data model: sheets, views, where a view's geometry comes from, and the cached projections.

A Drawing tab (one dict in doc.tabs, saved / undone with the document):

    sheets:     [{"id": "s1", "name": "Sheet 1", "size": "A3" | ... | "custom", "orientation": "landscape" | "portrait",
                  "w", "h" (custom, mm), "scale": "1:1", "views": [view], "items": [annotation]}]
    sheet:      id of the sheet that is showing
    projection: "third" | "first"
    props:      {field: text}     title block fields the user typed (the others are filled in, see sheet.py)
    style:      {"precision": int | None, "text_h": mm, "arrow": mm}
    next_id:    int

    view = {"id": "v1", "kind": "base", "source": {"type": "studio", "tab": "ps1", "bodies"?: [ids], "config"?: id, "doc"?: path}
                                                 | {"type": "assembly", "tab": "asm1"},
            "orient": "front" | "top" | ... | "iso", "pos": [x, y], "scale"?: "1:2", "hidden"?: bool, "tangent"?: bool,
            "label"?: str, "show_label"?: bool}
         | {"id", "kind": "projected", "parent": id, "dir": [dx, dy], "offset": mm}
         | {"id", "kind": "section", "parent": id, "line": {"a": [u, v], "b": [u, v]}, "side": 1 | -1, "offset": mm, "letter": "A"}
         | {"id", "kind": "detail", "parent": id, "circle": {"c": [u, v], "r": mm}, "pos": [x, y], "scale"?: "2:1", "letter": "B"}

Coordinates.  The sheet is in millimetres, origin bottom left, y up.  A view has a frame (x, y, z): model vectors for
sheet-right, sheet-up and toward-the-viewer; view coordinates are (p . x, p . y) in model millimetres, so the model
origin is the origin of every view, and a model point lands on the sheet at  pos + scale * (u, v).  "pos" is therefore
where the model origin lands.  A projected or section view has no position of its own: it sits at
parent pos + offset * dir, which is what keeps it aligned with its parent.
"""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass, field

import numpy as np
from OCP.BRepAdaptor import BRepAdaptor_Curve, BRepAdaptor_Surface
from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace
from OCP.BRepGProp import BRepGProp
from OCP.BRepPrimAPI import BRepPrimAPI_MakeHalfSpace
from OCP.BRepTools import BRepTools_WireExplorer
from OCP.GCPnts import GCPnts_TangentialDeflection
from OCP.GeomAbs import GeomAbs_Circle, GeomAbs_Cylinder, GeomAbs_Line, GeomAbs_Plane
from OCP.gp import gp_Dir, gp_Pln, gp_Pnt
from OCP.GProp import GProp_GProps
from OCP.TopAbs import TopAbs_REVERSED, TopAbs_VERTEX, TopAbs_WIRE
from OCP.TopExp import TopExp_Explorer
from OCP.TopoDS import TopoDS

from .. import topo
from ..document import DocError
from ..geom import bbox as shape_bbox, transform_shape, vertex_point
from . import project as PJ

SHEET_SIZES = {      # landscape (w, h) in mm
    "A4": (297.0, 210.0), "A3": (420.0, 297.0), "A2": (594.0, 420.0), "A1": (841.0, 594.0), "A0": (1189.0, 841.0),
    "ANSI A": (279.4, 215.9), "ANSI B": (431.8, 279.4), "ANSI C": (558.8, 431.8), "ANSI D": (863.6, 558.8), "ANSI E": (1117.6, 863.6),
}
SCALES = ["10:1", "5:1", "4:1", "2:1", "1:1", "1:2", "1:4", "1:5", "1:10", "1:20", "1:50", "1:100"]
_S2, _S3 = math.sqrt(0.5), 1 / math.sqrt(3)
ORIENT = {            # sheet-right and sheet-up in model axes (Z is up, the Front plane looks along +Y)
    "front": ((1, 0, 0), (0, 0, 1)), "back": ((-1, 0, 0), (0, 0, 1)), "top": ((1, 0, 0), (0, 1, 0)),
    "bottom": ((1, 0, 0), (0, -1, 0)), "right": ((0, 1, 0), (0, 0, 1)), "left": ((0, -1, 0), (0, 0, 1)),
}
ORIENT_NAMES = {"front": "Front", "back": "Back", "top": "Top", "bottom": "Bottom", "right": "Right", "left": "Left",
                "iso": "Isometric", "dimetric": "Dimetric", "trimetric": "Trimetric"}
_PICTORIAL = {"iso": (45.0, math.degrees(math.asin(_S3))), "dimetric": (20.705, 19.471), "trimetric": (30.0, 25.0)}   # azimuth, elevation


def new_drawing() -> dict:
    import datetime
    return {"sheets": [{"id": "s1", "name": "Sheet 1", "size": "A3", "orientation": "landscape", "scale": "1:1", "views": [], "items": []}],
            "sheet": "s1", "projection": "third", "props": {}, "style": {}, "next_id": 1,
            "created": datetime.date.today().isoformat()}


# --------------------------------------------------------------------------- small helpers
def _cache(session) -> dict:
    c = session.__dict__.get("_dwg_cache")
    if c is None:
        c = session.__dict__["_dwg_cache"] = {"geom": {}, "world": {}, "anchor": {}, "holes": {}, "mass": {}, "pick": {}}
    return c


def _put(cache: dict, key, value, limit=96):
    if len(cache) >= limit:
        for k in list(cache)[: limit // 3]:
            cache.pop(k, None)
    cache[key] = value
    return value


def parse_scale(s, default=1.0) -> float:
    """'1:2' -> 0.5, '2:1' -> 2.0, 0.25 -> 0.25."""
    if s is None or s == "":
        return default
    if isinstance(s, (int, float)):
        v = float(s)
    else:
        t = str(s).replace(" ", "")
        try:
            if ":" in t:
                a, b = t.split(":", 1)
                v = float(a) / float(b)
            elif "/" in t:
                a, b = t.split("/", 1)
                v = float(a) / float(b)
            else:
                v = float(t)
        except (ValueError, ZeroDivisionError) as e:
            raise DocError(f"'{s}' is not a scale (write 1:2, 2:1 or 0.5)") from e
    if not (1e-4 <= v <= 1e4):
        raise DocError(f"scale {s} is out of range")
    return v


def scale_text(v: float) -> str:
    if abs(v - 1) < 1e-9:
        return "1:1"
    for n in (2, 4, 5, 10, 20, 25, 50, 100, 200, 500, 1000, 3, 8, 16):
        if abs(v - n) < 1e-9:
            return f"{n}:1"
        if abs(v - 1 / n) < 1e-9:
            return f"1:{n}"
    if v > 1:
        return f"{round(v, 3):g}:1"
    return f"1:{round(1 / v, 3):g}"


def sheet_dims(sheet: dict) -> tuple:
    size = sheet.get("size", "A3")
    if size == "custom":
        w, h = float(sheet.get("w") or 420.0), float(sheet.get("h") or 297.0)
        return w, h
    w, h = SHEET_SIZES.get(size, SHEET_SIZES["A3"])
    return (h, w) if sheet.get("orientation") == "portrait" else (w, h)


def sheet_of(tab: dict, sid: str | None = None) -> dict:
    sheets = tab.setdefault("sheets", [])
    if not sheets:
        sheets.append(new_drawing()["sheets"][0])
    sid = sid or tab.get("sheet")
    for s in sheets:
        if s["id"] == sid:
            return s
    if sid and sid != tab.get("sheet"):
        raise DocError(f"no sheet '{sid}'")
    return sheets[0]


def find_view(tab: dict, vid: str):
    for s in tab.get("sheets", []):
        for v in s.get("views", []):
            if v["id"] == vid:
                return s, v
    raise DocError(f"no view '{vid}'")


def find_item(tab: dict, iid: str):
    for s in tab.get("sheets", []):
        for it in s.get("items", []):
            if it["id"] == iid:
                return s, it
    raise DocError(f"no annotation '{iid}'")


def new_id(tab: dict, prefix: str) -> str:
    used = set()
    for s in tab.get("sheets", []):
        used.add(s["id"])
        used.update(v["id"] for v in s.get("views", []))
        used.update(i["id"] for i in s.get("items", []))
    n = int(tab.get("next_id", 1))
    while f"{prefix}{n}" in used:
        n += 1
    tab["next_id"] = n + 1
    return f"{prefix}{n}"


def children(sheet: dict, vid: str, deep=True) -> list:
    out = []
    for v in sheet.get("views", []):
        if v.get("parent") == vid:
            out.append(v)
            if deep:
                out += children(sheet, v["id"])
    return out


def root_view(sheet: dict, view: dict) -> dict:
    seen = set()
    while view.get("parent"):
        if view["id"] in seen:
            raise DocError("views refer to each other in a loop")
        seen.add(view["id"])
        p = next((v for v in sheet.get("views", []) if v["id"] == view["parent"]), None)
        if p is None:
            raise DocError("the parent view is gone")
        view = p
    return view


def parent_view(sheet: dict, view: dict):
    return next((v for v in sheet.get("views", []) if v["id"] == view.get("parent")), None)


# --------------------------------------------------------------------------- frames
def _unit(v):
    v = np.asarray(v, float)
    return v / np.linalg.norm(v)


def orient_frame(orient: str):
    if orient in ORIENT:
        x, y = (np.array(v, float) for v in ORIENT[orient])
        return x, y, np.cross(x, y)
    if orient in _PICTORIAL:
        az, el = (math.radians(a) for a in _PICTORIAL[orient])
        z = np.array([math.sin(az) * math.cos(el), -math.cos(az) * math.cos(el), math.sin(el)])
        up = np.array([0.0, 0.0, 1.0])
        y = _unit(up - (up @ z) * z)
        return np.cross(y, z), y, z
    raise DocError(f"unknown view orientation '{orient}'")


def fold_frame(frame, d, third=True):
    """The frame of a view projected off a parent view toward the sheet direction d (unit 2D vector): the parent frame
    turned a quarter turn about the in-plane axis perpendicular to d.  Third angle: the view placed on the right shows
    what is seen from the right; first angle: what is seen from the left."""
    X, Y, Z = frame
    s = 1.0 if third else -1.0
    W = s * (d[0] * X + d[1] * Y)                    # where the viewer of the new view stands
    A = np.cross(Z, W)

    def R(v):
        return (v @ A) * A - (v @ W) * Z + (v @ Z) * W
    return R(X), R(Y), W


def section_dir(view: dict):
    """Sheet direction (unit) from the parent toward a section view: across its cutting line, on the chosen side."""
    a, b = np.array(view["line"]["a"], float), np.array(view["line"]["b"], float)
    d = b - a
    ln = float(np.linalg.norm(d))
    if ln < 1e-9:
        raise DocError("the section line has no length")
    n = np.array([-d[1], d[0]]) / ln
    return n * (1.0 if view.get("side", 1) >= 0 else -1.0)


def view_dir(view: dict):
    if view["kind"] == "section":
        return section_dir(view)
    d = np.array(view.get("dir") or [1, 0], float)
    return d / (np.linalg.norm(d) or 1.0)


def view_frame(tab: dict, sheet: dict, view: dict):
    kind = view.get("kind", "base")
    if kind == "base":
        return orient_frame(view.get("orient", "front"))
    p = parent_view(sheet, view)
    if p is None:
        raise DocError("the parent view is gone")
    pf = view_frame(tab, sheet, p)
    if kind == "detail":
        return pf
    return fold_frame(pf, view_dir(view), tab.get("projection", "third") != "first")


def view_scale(tab: dict, sheet: dict, view: dict) -> float:
    kind = view.get("kind", "base")
    if kind == "base":
        return parse_scale(view.get("scale"), parse_scale(sheet.get("scale"), 1.0))
    p = parent_view(sheet, view)
    ps = view_scale(tab, sheet, p) if p is not None else parse_scale(sheet.get("scale"), 1.0)
    if kind == "detail":
        return parse_scale(view.get("scale"), 2.0 * ps)
    return ps


def view_pos(tab: dict, sheet: dict, view: dict):
    kind = view.get("kind", "base")
    if kind in ("base", "detail"):
        return np.array(view.get("pos") or [0, 0], float)
    p = parent_view(sheet, view)
    if p is None:
        return np.array(view.get("pos") or [0, 0], float)
    return view_pos(tab, sheet, p) + float(view.get("offset", 0.0)) * view_dir(view)


# --------------------------------------------------------------------------- what a view shows
@dataclass
class Item:
    key: str                      # body id (Part Studio) or instance id (assembly)
    body: object                  # kernel Body
    T: object                     # 4x4 world transform, or None
    state: object                 # the Part Studio state the body lives in (for references)
    name: str = ""
    src: dict = field(default_factory=dict)       # {"tab", "body", "doc"?}: which part this is (BOM grouping)
    material: str | None = None
    rev: str = ""


def source_items(session, src: dict):
    """(items, status, message) for a base view's source.  status: ok | warn | missing."""
    from ..assembly import model as AM
    doc = session.doc
    src = src or {}
    if src.get("type") == "assembly":
        try:
            tab = doc.tab(src.get("tab"))
        except DocError:
            return [], "missing", "The assembly this view shows was deleted"
        if tab.get("type") != "assembly":
            return [], "missing", "The assembly this view shows was deleted"
        AM.solve_tab(session, tab)
        items, lost = [], 0
        for inst in tab.get("instances", []):
            if inst.get("visible", True) is False:
                continue
            st, b = AM.inst_body(session, inst)
            if b is None:
                lost += 1
                continue
            pr = AM.source_props(session, inst.get("source") or {})
            items.append(Item(inst["id"], b, AM.mat(inst.get("T")), st, AM.inst_name(session, inst, b), dict(inst.get("source") or {}),
                              pr.get("material") or b.tags.get("material"), session.body_mesh_key(b)))
        if not items:
            return [], "missing", f"The assembly '{tab.get('name')}' has no parts to show"
        return items, ("warn" if lost else "ok"), (f"{lost} part{'s' if lost > 1 else ''} of the assembly could not be found" if lost else "")
    tid = src.get("tab")
    try:
        if src.get("doc"):
            other = session.external_doc(src["doc"])
            name = other.tab(tid)["name"] if tid else "Part Studio"
        else:
            t = doc.tab(tid)
            if t.get("type") != "partstudio":
                raise DocError("not a Part Studio")
            name = t["name"]
    except (DocError, OSError, ValueError, KeyError):
        return [], "missing", "The Part Studio this view shows was deleted"
    try:
        if src.get("config"):
            st = session.studio_state(tid, src.get("doc") or None, src["config"])
        else:
            st = session.studio_state(tid, src.get("doc") or None)
    except DocError as e:
        return [], "missing", f"{name}: {e}"
    except Exception as e:  # noqa: BLE001
        return [], "missing", f"{name} could not be rebuilt: {e}"
    want = src.get("bodies")
    ids = [b for b in (want or list(st.bodies)) if b in st.bodies]
    lost = [b for b in (want or []) if b not in st.bodies]
    items = []
    for bid in ids:
        b = st.bodies[bid]
        pr = AM.source_props(session, {"tab": tid, "body": bid, "doc": src.get("doc")})
        items.append(Item(bid, b, None, st, pr.get("name") or b.name or bid, {"tab": tid, "body": bid, **({"doc": src["doc"]} if src.get("doc") else {})},
                          pr.get("material") or b.tags.get("material"), session.body_mesh_key(b)))
    if not items:
        if want:
            return [], "missing", f"The part{'s' if len(want) > 1 else ''} this view shows no longer exist{'' if len(want) > 1 else 's'} in {name}"
        return [], "missing", f"{name} has no parts yet"
    if lost:
        return items, "warn", f"{len(lost)} of the parts of this view no longer exist in {name}"
    return items, "ok", ""


def world_shape(session, item: Item):
    if item.T is None or np.allclose(item.T, np.eye(4), atol=1e-12):
        return item.body.shape
    cache = _cache(session)["world"]
    key = (item.rev, tuple(np.round(np.asarray(item.T).reshape(-1), 9)))
    hit = cache.get(key)
    if hit is None:
        hit = _put(cache, key, transform_shape(item.body.shape, np.asarray(item.T, float)), 400)
    return hit


def to_world(item: Item, p):
    p = np.asarray(p, float)
    return p if item.T is None else (item.T[:3, :3] @ p + item.T[:3, 3])


def dir_world(item: Item, d):
    d = np.asarray(d, float)
    return d if item.T is None else item.T[:3, :3] @ d


# --------------------------------------------------------------------------- sections
def section_plane(tab: dict, sheet: dict, view: dict):
    """(point on the cutting plane, W) for a section view: W points at the viewer; the material with (p - point) . W > 0
    is cut away."""
    p = parent_view(sheet, view)
    X, Y, _Z = view_frame(tab, sheet, p)
    a = np.array(view["line"]["a"], float)
    d = view_dir(view)
    s = 1.0 if tab.get("projection", "third") != "first" else -1.0
    W = s * (d[0] * X + d[1] * Y)
    return a[0] * X + a[1] * Y, W


def cut_shape(shape, origin, W):
    """The part of a shape behind the cutting plane (seen from W), or None when nothing is left."""
    bb = shape_bbox(shape)
    if bb is None:
        return None
    lo, hi = np.array(bb[0]), np.array(bb[1])
    corners = np.array([[x, y, z] for x in (lo[0], hi[0]) for y in (lo[1], hi[1]) for z in (lo[2], hi[2])])
    side = (corners - origin) @ W
    if side.max() < 1e-7:
        return shape                                 # wholly behind the plane
    if side.min() > -1e-7:
        return None                                  # wholly cut away
    face = BRepBuilderAPI_MakeFace(gp_Pln(gp_Pnt(*origin), gp_Dir(*W))).Face()
    half = BRepPrimAPI_MakeHalfSpace(face, gp_Pnt(*(origin + W * 10.0))).Solid()
    op = BRepAlgoAPI_Cut(shape, half)
    op.Build()
    if not op.IsDone():
        raise DocError("the section cut failed")
    res = op.Shape()
    return None if res is None or res.IsNull() or not topo.faces(res) else res


def _wire_points(wire, face):
    """A closed wire as 3D points, in order."""
    pts = []
    ex = BRepTools_WireExplorer(wire, face)
    while ex.More():
        e = ex.Current()
        ad = BRepAdaptor_Curve(e)
        try:
            d = GCPnts_TangentialDeflection(ad, 0.1, 0.005)
            seg = [d.Value(i + 1) for i in range(d.NbPoints())]
        except Exception:  # noqa: BLE001
            t0, t1 = ad.FirstParameter(), ad.LastParameter()
            seg = [ad.Value(t0 + (t1 - t0) * i / 12) for i in range(13)]
        seg = [(p.X(), p.Y(), p.Z()) for p in seg]
        if e.Orientation() == TopAbs_REVERSED:
            seg.reverse()
        pts += seg[:-1] if len(seg) > 1 else seg
        ex.Next()
    return pts


def cut_faces(shape, origin, W, frame):
    """The faces a section cut made: [{"loops": [[u, v, u, v, ...], ...], "area": mm2, "pts": [[u, v]], "lines": [[u1, v1, u2, v2]]}]."""
    x, y, _ = frame
    out = []
    for f in topo.faces(shape):
        ad = BRepAdaptor_Surface(f)
        if ad.GetType() != GeomAbs_Plane:
            continue
        pl = ad.Plane()
        n = pl.Axis().Direction()
        o = pl.Location()
        if abs(abs(n.X() * W[0] + n.Y() * W[1] + n.Z() * W[2]) - 1.0) > 1e-9:
            continue
        if abs((np.array([o.X(), o.Y(), o.Z()]) - origin) @ W) > 1e-6:
            continue
        loops = []
        ex = TopExp_Explorer(f, TopAbs_WIRE)
        while ex.More():
            w = TopoDS.Wire(ex.Current())
            pts = _wire_points(w, f)
            if len(pts) >= 3:
                flat = []
                for p in pts:
                    p = np.array(p)
                    flat += [float(p @ x), float(p @ y)]
                loops.append(flat)
            ex.Next()
        if not loops:
            continue
        g = GProp_GProps()
        BRepGProp.SurfaceProperties_s(f, g)
        pts2 = [[float(np.array(vertex_point(v)) @ x), float(np.array(vertex_point(v)) @ y)] for v in topo.vertices(f)]
        lines = []
        for e in topo.edges(f):
            ea = BRepAdaptor_Curve(e)
            if ea.GetType() == GeomAbs_Line:
                p0, p1 = ea.Value(ea.FirstParameter()), ea.Value(ea.LastParameter())
                a3, b3 = np.array([p0.X(), p0.Y(), p0.Z()]), np.array([p1.X(), p1.Y(), p1.Z()])
                lines.append([float(a3 @ x), float(a3 @ y), float(b3 @ x), float(b3 @ y)])
        out.append({"loops": loops, "area": float(g.Mass()), "pts": pts2, "lines": lines})
    return out


def hatch_lines(loops: list, spacing: float, angle_deg=45.0) -> list:
    """Parallel lines filling a region given by closed loops (even-odd): [[x1, y1, x2, y2], ...]."""
    if spacing <= 0:
        return []
    a = math.radians(angle_deg)
    ca, sa = math.cos(a), math.sin(a)
    segs = []
    for lp in loops:
        n = len(lp) // 2
        rot = [(lp[2 * i] * ca + lp[2 * i + 1] * sa, -lp[2 * i] * sa + lp[2 * i + 1] * ca) for i in range(n)]     # hatch runs along x'
        for i in range(n):
            segs.append((rot[i], rot[(i + 1) % n]))
    if not segs:
        return []
    ys = [p[1] for s in segs for p in s]
    y0, y1 = min(ys), max(ys)
    out = []
    k = math.floor(y0 / spacing) + 1
    while k * spacing < y1:
        yy = k * spacing + 1e-7
        xs = []
        for (ax, ay), (bx, by) in segs:
            if (ay <= yy) != (by <= yy):
                xs.append(ax + (yy - ay) * (bx - ax) / (by - ay))
        xs.sort()
        for i in range(0, len(xs) - 1, 2):
            if xs[i + 1] - xs[i] > 1e-6:
                out.append([xs[i] * ca - yy * sa, xs[i] * sa + yy * ca, xs[i + 1] * ca - yy * sa, xs[i + 1] * sa + yy * ca])
        k += 1
    return out


# --------------------------------------------------------------------------- clipping (detail views)
def _clip_seg(x1, y1, x2, y2, cx, cy, r):
    dx, dy = x2 - x1, y2 - y1
    fx, fy = x1 - cx, y1 - cy
    a = dx * dx + dy * dy
    if a < 1e-18:
        return None
    b = 2 * (fx * dx + fy * dy)
    c = fx * fx + fy * fy - r * r
    disc = b * b - 4 * a * c
    if disc <= 0:
        return None
    sq = math.sqrt(disc)
    t0, t1 = max(0.0, (-b - sq) / (2 * a)), min(1.0, (-b + sq) / (2 * a))
    if t1 - t0 < 1e-9:
        return None
    return x1 + dx * t0, y1 + dy * t0, x1 + dx * t1, y1 + dy * t1


def clip_curves(curves: list, cx, cy, r) -> list:
    """The parts of curves inside a circle (curves crossing the boundary become polylines)."""
    out = []
    for c in curves:
        x0, y0, x1, y1 = PJ.curve_bbox(c)
        if x0 > cx + r or x1 < cx - r or y0 > cy + r or y1 < cy - r:
            continue
        far = max(math.hypot(px - cx, py - cy) for px in (x0, x1) for py in (y0, y1))
        if far <= r:
            out.append(c)
            continue
        if c[0] == "L":
            s = _clip_seg(c[1], c[2], c[3], c[4], cx, cy, r)
            if s:
                out.append(["L", *s])
            continue
        pts = PJ.curve_points(c, 96)
        run = []
        for i in range(0, len(pts) - 2, 2):
            s = _clip_seg(pts[i], pts[i + 1], pts[i + 2], pts[i + 3], cx, cy, r)
            if s is None:
                if len(run) >= 4:
                    out.append(["P", run])
                run = []
                continue
            if run and abs(run[-2] - s[0]) < 1e-9 and abs(run[-1] - s[1]) < 1e-9:
                run += [s[2], s[3]]
            else:
                if len(run) >= 4:
                    out.append(["P", run])
                run = [s[0], s[1], s[2], s[3]]
        if len(run) >= 4:
            out.append(["P", run])
    return out


# --------------------------------------------------------------------------- snap geometry (what dimensions attach to)
def snap_geometry(items: list, frame) -> dict:
    """Model vertices, straight edges, circular edges (seen face on) and hole axes (seen from the side) of the items,
    in view coordinates, each with the item key and the index of the vertex / edge / face in its body:

        pts:     [[u, v, key, vertex index]]
        lines:   [[u1, v1, u2, v2, key, edge index]]
        circles: [[cu, cv, r, key, edge index, full(0/1)]]
        axes:    [[u1, v1, u2, v2, key, face index, r]]       axis of a cylindrical face lying in the view plane
    """
    x, y, z = frame
    pts, lines, circles, axes = [], [], [], []
    for it in items:
        Rm = None if it.T is None else np.asarray(it.T)[:3, :3]
        tr = None if it.T is None else np.asarray(it.T)[:3, 3]

        def w(p):
            p = np.array(p, float)
            return p if Rm is None else Rm @ p + tr

        def wd(d):
            d = np.array(d, float)
            return d if Rm is None else Rm @ d
        ef = it.body.edge_faces() if it.body.kind == "solid" else None
        real = set()                                  # vertices that end a real edge (not only seams and full circles)
        for i, e in enumerate(it.body.edges()):
            if ef is not None and len({hash(f) for f in ef.get(hash(e), ())}) < 2:
                continue                              # the seam of a cylinder / sphere: not something to dimension
            try:
                ad = BRepAdaptor_Curve(e)
            except Exception:  # noqa: BLE001
                continue
            t = ad.GetType()
            closed = ad.LastParameter() - ad.FirstParameter() > 2 * math.pi - 1e-9 and t == GeomAbs_Circle
            if not closed:
                ex = TopExp_Explorer(e, TopAbs_VERTEX)
                while ex.More():
                    real.add(hash(ex.Current()))
                    ex.Next()
            if t == GeomAbs_Line:
                p0, p1 = ad.Value(ad.FirstParameter()), ad.Value(ad.LastParameter())
                a, b = w([p0.X(), p0.Y(), p0.Z()]), w([p1.X(), p1.Y(), p1.Z()])
                ln = [float(a @ x), float(a @ y), float(b @ x), float(b @ y)]
                if math.hypot(ln[2] - ln[0], ln[3] - ln[1]) > 1e-6:
                    lines.append(ln + [it.key, i])
            elif t == GeomAbs_Circle:
                ci = ad.Circle()
                ax = ci.Axis().Direction()
                if abs(abs(wd([ax.X(), ax.Y(), ax.Z()]) @ z) - 1.0) < 1e-9:
                    o = ci.Location()
                    c = w([o.X(), o.Y(), o.Z()])
                    circles.append([float(c @ x), float(c @ y), float(ci.Radius()), it.key, i, 1 if closed else 0])
        for i, v in enumerate(it.body.vertices()):
            if hash(v) not in real:
                continue
            p = w(vertex_point(v))
            pts.append([float(p @ x), float(p @ y), it.key, i])
        groups = {}                                   # whole cylinders only (a hole may be made of two half faces)
        for i, f in enumerate(it.body.faces()):
            sa = BRepAdaptor_Surface(f)
            if sa.GetType() != GeomAbs_Cylinder:
                continue
            cyl = sa.Cylinder()
            d = cyl.Axis().Direction()
            dw = wd([d.X(), d.Y(), d.Z()])
            if abs(dw @ z) > 1e-9:
                continue
            o = cyl.Axis().Location()
            ow = w([o.X(), o.Y(), o.Z()])
            v0, v1 = sa.FirstVParameter(), sa.LastVParameter()
            if not (math.isfinite(v0) and math.isfinite(v1)):
                continue
            base = ow - (ow @ dw) * dw
            key = (tuple(np.round(base, 5)), tuple(np.round(dw, 7)), round(float(cyl.Radius()), 6))
            t0, t1 = float(ow @ dw) + v0, float(ow @ dw) + v1
            g = groups.setdefault(key, {"sweep": 0.0, "t0": t0, "t1": t1, "face": i, "base": base, "d": dw, "r": float(cyl.Radius())})
            g["sweep"] += sa.LastUParameter() - sa.FirstUParameter()
            g["t0"], g["t1"] = min(g["t0"], t0, t1), max(g["t1"], t0, t1)
        for g in groups.values():
            if g["sweep"] < 2 * math.pi - 1e-6:
                continue
            a, b = g["base"] + g["d"] * g["t0"], g["base"] + g["d"] * g["t1"]
            axes.append([float(a @ x), float(a @ y), float(b @ x), float(b @ y), it.key, g["face"], g["r"]])
    return {"pts": pts, "lines": lines, "circles": circles, "axes": axes}


# --------------------------------------------------------------------------- the geometry of a view (cached)
def _frame_key(frame):
    return [[round(float(c), 10) for c in v] for v in frame]


def view_geometry(session, tab: dict, sheet: dict, view: dict) -> dict:
    """Everything a view draws, in view coordinates:

        {"status": ok | warn | missing, "message", "key" (changes when the geometry does),
         "curves": {"visible", "hidden", "tangent"}, "hatch": [{"loops", "area", "item"}], "bbox", "snap",
         "items": [Item], "frame": (x, y, z), "plane": (point, W) for a section}
    """
    try:
        root = root_view(sheet, view)
        frame = view_frame(tab, sheet, view)
    except DocError as e:
        return {"status": "missing", "message": str(e), "key": "gone", "curves": {"visible": [], "hidden": [], "tangent": []},
                "hatch": [], "bbox": None, "snap": {"pts": [], "lines": [], "circles": [], "axes": []}, "items": [], "frame": orient_frame("front")}
    items, status, message = source_items(session, root.get("source"))
    kind = view.get("kind", "base")
    extra = None
    plane = None
    if kind == "section":
        plane = section_plane(tab, sheet, view)
        extra = ["section", [round(float(c), 9) for c in plane[0]], [round(float(c), 10) for c in plane[1]]]
    elif kind == "detail":
        c = view.get("circle") or {}
        extra = ["detail", c.get("c"), c.get("r")]
    blob = json.dumps([[(it.key, it.rev, None if it.T is None else [round(float(v), 9) for v in np.asarray(it.T).reshape(-1)]) for it in items],
                       _frame_key(frame), extra, status, message], default=str)
    key = hashlib.sha1(blob.encode()).hexdigest()[:16]
    cache = _cache(session)["geom"]
    hit = cache.get(key)
    if hit is not None:
        return {**hit, "items": items, "frame": frame, "plane": plane}
    g = {"status": status, "message": message, "key": key, "curves": {"visible": [], "hidden": [], "tangent": []}, "hatch": [],
         "bbox": None, "snap": {"pts": [], "lines": [], "circles": [], "axes": []}}
    if items:
        try:
            if kind == "detail":
                p = parent_view(sheet, view)
                pg = view_geometry(session, tab, sheet, p)
                cx, cy = view["circle"]["c"]
                r = float(view["circle"]["r"])
                g["curves"] = {k: clip_curves(v, cx, cy, r) for k, v in pg["curves"].items()}
                g["hatch"] = pg["hatch"]
                g["clip"] = [cx, cy, r]
                g["bbox"] = [cx - r, cy - r, cx + r, cy + r]
                sn = pg["snap"]
                g["snap"] = {"pts": [p_ for p_ in sn["pts"] if math.hypot(p_[0] - cx, p_[1] - cy) <= r],
                             "lines": [l_ for l_ in sn["lines"] if _clip_seg(l_[0], l_[1], l_[2], l_[3], cx, cy, r)],
                             "circles": [c_ for c_ in sn["circles"] if math.hypot(c_[0] - cx, c_[1] - cy) <= r + c_[2]],
                             "axes": [l_ for l_ in sn["axes"] if _clip_seg(l_[0], l_[1], l_[2], l_[3], cx, cy, r)]}
                if pg["status"] != "ok":
                    g["status"], g["message"] = pg["status"], pg["message"]
            else:
                shapes = []
                snap_extra = {"pts": [], "lines": []}
                for n, it in enumerate(items):
                    sh = world_shape(session, it)
                    if plane is not None:
                        sh = cut_shape(sh, plane[0], plane[1])
                        if sh is None:
                            continue
                        for cf in cut_faces(sh, plane[0], plane[1], frame):
                            g["hatch"].append({"loops": cf["loops"], "area": cf["area"], "item": it.key, "n": n})
                            snap_extra["pts"] += [[p_[0], p_[1], "", -1] for p_ in cf["pts"]]
                            snap_extra["lines"] += [l_ + ["", -1] for l_ in cf["lines"]]
                    shapes.append(sh)
                try:
                    pr = PJ.project(shapes, frame)
                except Exception:  # noqa: BLE001  (the exact algorithm gave up: use the triangulated one)
                    pr = PJ.project(shapes, frame, exact=False)
                g["curves"] = {k: pr[k] for k in ("visible", "hidden", "tangent")}
                g["bbox"] = pr["bbox"]
                sn = snap_geometry(items, frame)
                if plane is not None:
                    # model geometry in front of the cutting plane is not in the view; what the cut made is added
                    o, W = plane
                    x, y, _z = frame
                    off = float(o @ W)
                    keep_pts = []
                    for it in items:
                        vs = it.body.vertices()
                        zs = [float(to_world(it, vertex_point(v)) @ W) - off for v in vs]
                        keep_pts += [(it.key, i) for i, zz in enumerate(zs) if zz < 1e-6]
                    keep = set(keep_pts)
                    sn["pts"] = [p_ for p_ in sn["pts"] if (p_[2], p_[3]) in keep] + snap_extra["pts"]
                    sn["lines"] = _lines_behind(items, sn["lines"], W, off) + snap_extra["lines"]
                    sn["circles"] = _circles_behind(items, sn["circles"], W, off)
                    sn["axes"] = []
                g["snap"] = sn
                if not shapes and g["status"] == "ok":
                    g["status"], g["message"] = "warn", "The cutting line misses the part"
        except DocError as e:
            g["status"], g["message"] = "missing", str(e)
        except Exception as e:  # noqa: BLE001
            g["status"], g["message"] = "missing", f"The view could not be projected: {e}"
    _put(cache, key, g)
    return {**g, "items": items, "frame": frame, "plane": plane}


def _lines_behind(items, lines, W, off):
    by = {it.key: it for it in items}
    out = []
    edges = {}
    for ln in lines:
        it = by.get(ln[4])
        if it is None:
            continue
        es = edges.get(it.key)
        if es is None:
            es = edges[it.key] = it.body.edges()
        ad = BRepAdaptor_Curve(es[ln[5]])
        p0, p1 = ad.Value(ad.FirstParameter()), ad.Value(ad.LastParameter())
        if max(float(to_world(it, [p.X(), p.Y(), p.Z()]) @ W) - off for p in (p0, p1)) < 1e-6:
            out.append(ln)
    return out


def _circles_behind(items, circles, W, off):
    by = {it.key: it for it in items}
    out = []
    edges = {}
    for c in circles:
        it = by.get(c[3])
        if it is None:
            continue
        es = edges.get(it.key)
        if es is None:
            es = edges[it.key] = it.body.edges()
        ad = BRepAdaptor_Curve(es[c[4]])
        t0, t1 = ad.FirstParameter(), ad.LastParameter()
        ps = [ad.Value(t0 + (t1 - t0) * k / 8) for k in range(9)]
        if max(float(to_world(it, [p.X(), p.Y(), p.Z()]) @ W) - off for p in ps) < 1e-6:
            out.append(c)
    return out


def display_curves(view: dict, g: dict) -> dict:
    """The curve classes a view shows (hidden lines are off by default, and always off in pictorial views unless asked)."""
    out = {"visible": g["curves"]["visible"]}
    if view.get("hidden"):
        out["hidden"] = g["curves"]["hidden"]
    if view.get("tangent", True):
        out["tangent"] = g["curves"]["tangent"]
    return out


def view_bbox(view: dict, g: dict):
    """Extent of what the view shows, in view coordinates."""
    if g.get("clip"):
        return g["bbox"]
    return PJ.bbox_of(g["curves"]["visible"] + (g["curves"]["hidden"] if view.get("hidden") else [])) or g.get("bbox")
