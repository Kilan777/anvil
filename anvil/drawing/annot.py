"""Dimensions and annotations: where they attach, what they measure, and how they are drawn.

An annotation is one dict in sheet["items"]:

    {"id", "type": "dim", "kind": "linear", "mode": "h" | "v" | "a", "view", "a": anchor, "b": anchor, "pos": [u, v]}
    {"type": "dim", "kind": "pline",    "a": point anchor, "b": line anchor, "pos"}        point (or parallel line) to line
    {"type": "dim", "kind": "diameter" | "radius", "a": circle anchor, "pos"}
    {"type": "dim", "kind": "angle",    "a": line anchor, "b": line anchor, "pos"}
    {"type": "callout", "a": circle anchor, "pos"}                 hole callout ("4x Ø4.5 THRU"), text made from the model
    {"type": "note", "text", "pos", "view"?, "a"?: point anchor}   note, with a leader when it has an anchor
    {"type": "cmark", "a": circle anchor}                          centre mark
    {"type": "cline", "a": line anchor, "b"?: line anchor}         centreline: a hole axis, or midway between two edges
    (tables: see tables.py)

    dimensions also take: "precision": decimals, "tol": {"type": "sym" | "dev" | "lim", "plus", "minus"} (document units),
    "text": override ("<>" stands for the measured value), "prefix", "suffix"

"pos" is in the coordinates of the item's view (model millimetres from the view origin), so annotations travel with
their view; a note without a view is in sheet coordinates.

An anchor names model geometry, not a place on the paper, so it follows the model:

    {"view", "key": body or instance id, "ref": persistent reference (anvil/engine.py), "at": ..., "uv": [u, v] last seen}
        at = "vertex" | "mid" | "start" | "end" | "center"       a point
           | "line" | "axis" (cylindrical face)                  a straight line
           | "circle"                                            a circular edge
           | "cut"                                               where an edge crosses the cutting plane of a section view
    {"view", "p": [u, v]}  /  {"view", "seg": [u1, v1, u2, v2]}  a fixed place in the view (does not follow)

Anchors are made from picks: {"key", "kind": "vertex" | "edge" | "face", "index", "at"} (indices as in snap_geometry),
or {"near": [u, v], "at"} to take the nearest suitable geometry of the view.
"""
from __future__ import annotations

import json
import math

import numpy as np
from OCP.BRepAdaptor import BRepAdaptor_Curve

from .. import engine as E
from ..document import DocError
from ..geom import edge_info, face_info, vertex_point
from . import holes as H
from . import model as M
from . import prims as P

UNIT_MM = {"mm": 1.0, "cm": 10.0, "m": 1000.0, "in": 25.4, "ft": 304.8}
DEFAULT_PRECISION = {"mm": 2, "cm": 3, "m": 4, "in": 3, "ft": 4}


# --------------------------------------------------------------------------- context: one sheet being laid out
class Ctx:
    def __init__(self, session, tab: dict, sheet: dict):
        self.session, self.tab, self.sheet = session, tab, sheet
        self._views = {}
        st = tab.get("style") or {}
        self.units = session.doc.data.get("units", "mm")
        self.precision = st.get("precision")
        if self.precision is None:
            self.precision = DEFAULT_PRECISION.get(self.units, 2)
        self.text_h = float(st.get("text_h") or 3.5)
        self.arrow = float(st.get("arrow") or 3.0)

    def view(self, vid: str) -> dict:
        v = self._views.get(vid)
        if v is None:
            view = next((x for x in self.sheet.get("views", []) if x["id"] == vid), None)
            if view is None:
                raise DocError(f"no view '{vid}' on this sheet")
            g = M.view_geometry(self.session, self.tab, self.sheet, view)
            v = self._views[vid] = {"view": view, "g": g, "pos": M.view_pos(self.tab, self.sheet, view),
                                    "scale": M.view_scale(self.tab, self.sheet, view), "frame": g["frame"],
                                    "items": {it.key: it for it in g["items"]}}
        return v

    def to_sheet(self, V: dict, uv):
        return V["pos"] + V["scale"] * np.asarray(uv, float)

    def to_view(self, V: dict, xy):
        return (np.asarray(xy, float) - V["pos"]) / V["scale"]

    def fmt_len(self, mm: float, precision=None) -> str:
        p = self.precision if precision is None else int(precision)
        v = mm / UNIT_MM.get(self.units, 1.0)
        s = f"{v:.{p}f}"
        if self.units in ("mm", "cm", "m") and "." in s:
            s = s.rstrip("0").rstrip(".")
        return "0" if s in ("-0", "") else s


# --------------------------------------------------------------------------- anchors
def _resolved(session, item, ref: dict) -> dict:
    """The geometry behind a persistent reference on an item, in the part's own coordinates (cached per revision)."""
    cache = M._cache(session)["anchor"]
    key = (item.rev, json.dumps(ref, sort_keys=True))
    hit = cache.get(key)
    if hit is not None:
        return hit
    r = E.resolve_one(item.state, {**ref, "body": item.body.id})[0]
    if r.kind == "vertex":
        out = {"kind": "vertex", "p": np.array(vertex_point(r.vertex))}
    elif r.kind == "edge":
        i = edge_info(r.edge)
        ad = BRepAdaptor_Curve(r.edge)
        pm = ad.Value((ad.FirstParameter() + ad.LastParameter()) / 2)
        out = {"kind": "edge", "type": i["type"], "a": np.array(i["start"]), "b": np.array(i["end"]), "mid": np.array([pm.X(), pm.Y(), pm.Z()]),
               "edge": r.edge}
        if "radius" in i:
            out.update({"center": np.array(i["center"]), "axis": np.array(i["axis"]), "r": float(i["radius"])})
    elif r.kind == "face":
        i = face_info(r.face)
        out = {"kind": "face", "type": i["type"], "face": r.face, "index": next((k for k, f in enumerate(item.body.faces()) if f.IsSame(r.face)), -1)}
        if "axis" in i:
            from OCP.BRepAdaptor import BRepAdaptor_Surface
            sa = BRepAdaptor_Surface(r.face)
            o, d = np.array(i["axis"]["origin"]), np.array(i["axis"]["dir"])
            out.update({"a": o + d * sa.FirstVParameter(), "b": o + d * sa.LastVParameter(), "r": float(i.get("radius", 0.0))})
    else:
        raise E.RefError("this reference cannot carry a dimension")
    return M._put(cache, key, out, 4000)


def make_anchor(ctx: Ctx, vid: str, pick: dict) -> dict:
    """A stored anchor from a pick (see the module docstring).  A pick that already is an anchor passes through."""
    if not isinstance(pick, dict):
        raise DocError("an anchor is an object")
    V = ctx.view(pick.get("view") or vid)
    vid = V["view"]["id"]
    if "ref" in pick and "key" in pick:
        return {"view": vid, "key": pick["key"], "ref": pick["ref"], "at": pick.get("at", "vertex"), **({"uv": pick["uv"]} if pick.get("uv") else {})}
    if "seg" in pick:
        return {"view": vid, "seg": [float(v) for v in pick["seg"]]}
    if "near" in pick:
        pick = pick_near(V, pick["near"], pick.get("at", "vertex"))
    if "p" in pick and "key" not in pick:
        if V["view"].get("kind") == "section" and pick.get("cut", True):
            c = _cut_anchor(ctx, V, pick["p"])
            if c is not None:
                return {"view": vid, **c}
        return {"view": vid, "p": [float(pick["p"][0]), float(pick["p"][1])]}
    item = V["items"].get(pick.get("key"))
    if item is None:
        raise DocError("that part is not in the view")
    kind, at = pick.get("kind", "vertex"), pick.get("at")
    cache = M._cache(ctx.session)["pick"]
    ck = (item.rev, kind, int(pick["index"]))
    ref = cache.get(ck)
    if ref is None:
        try:
            ref = E.make_ref(item.state, kind, item.body.id, int(pick["index"]))
        except (IndexError, KeyError, ValueError) as e:
            raise DocError("that geometry is not in the part") from e
        ref = dict(ref)
        ref.pop("body", None)
        M._put(cache, ck, ref, 4000)
    at = at or {"vertex": "vertex", "edge": "line", "face": "axis"}[kind]
    a = {"view": vid, "key": item.key, "ref": ref, "at": at}
    try:
        g = resolve(ctx, a)
        a["uv"] = [round(float(v), 6) for v in (g.get("p") if "p" in g else g.get("c") if "c" in g else (g["a"] + g["b"]) / 2)]
    except DocError:
        pass
    return a


def pick_near(V: dict, near, at: str) -> dict:
    """The pick of the snap geometry of a view nearest a view point: at = vertex | mid | center | line | circle | axis."""
    sn = V["g"]["snap"]
    u, v = float(near[0]), float(near[1])
    best, bd = None, 1e18
    if at == "vertex":
        for p in sn["pts"]:
            d = math.hypot(p[0] - u, p[1] - v)
            if d < bd:
                best, bd = ({"key": p[2], "kind": "vertex", "index": p[3]} if p[3] >= 0 else {"p": [p[0], p[1]]}), d
    elif at in ("line", "mid", "start", "end"):
        for ln in sn["lines"]:
            if at == "line":
                d = _seg_dist(u, v, ln[0], ln[1], ln[2], ln[3])
            else:
                d = math.hypot((ln[0] + ln[2]) / 2 - u, (ln[1] + ln[3]) / 2 - v)
            if d < bd:
                best, bd = ({"key": ln[4], "kind": "edge", "index": ln[5], "at": at} if ln[5] >= 0 else
                            ({"seg": ln[:4]} if at == "line" else {"p": [(ln[0] + ln[2]) / 2, (ln[1] + ln[3]) / 2]})), d
    elif at in ("circle", "center"):
        for c in sn["circles"]:
            d = math.hypot(c[0] - u, c[1] - v) if at == "center" else abs(math.hypot(c[0] - u, c[1] - v) - c[2])
            if d < bd - 1e-9:
                best, bd = {"key": c[3], "kind": "edge", "index": c[4], "at": at}, d
    elif at == "axis":
        for ln in sn["axes"]:
            d = _seg_dist(u, v, ln[0], ln[1], ln[2], ln[3])
            if d < bd:
                best, bd = {"key": ln[4], "kind": "face", "index": ln[5], "at": "axis"}, d
    if best is None:
        raise DocError(f"the view has no {at} to attach to")
    return best


def _seg_dist(px, py, x1, y1, x2, y2):
    dx, dy = x2 - x1, y2 - y1
    L2 = dx * dx + dy * dy
    t = 0.0 if L2 < 1e-18 else max(0.0, min(1.0, ((px - x1) * dx + (py - y1) * dy) / L2))
    return math.hypot(px - x1 - t * dx, py - y1 - t * dy)


def _cut_anchor(ctx: Ctx, V: dict, uv):
    """A point of a section view that lies where a model edge crosses the cutting plane: anchored to that edge."""
    plane = V["g"].get("plane")
    if plane is None:
        return None
    x, y, _ = V["frame"]
    o, W = plane
    p3 = uv[0] * x + uv[1] * y + (o @ W) * W
    for it in V["items"]:
        item = V["items"][it]
        for i, e in enumerate(item.body.edges()):
            hit = _edge_plane(item, e, o, W)
            for q in hit:
                if np.linalg.norm(q - p3) < 1e-5:
                    ref = dict(E.make_ref(item.state, "edge", item.body.id, i))
                    ref.pop("body", None)
                    return {"key": item.key, "ref": ref, "at": "cut", "uv": [float(uv[0]), float(uv[1])]}
    return None


def _edge_plane(item, edge, o, W) -> list:
    """World points where an edge of an item crosses the plane through o with normal W."""
    ad = BRepAdaptor_Curve(edge)
    t0, t1 = ad.FirstParameter(), ad.LastParameter()
    if not (math.isfinite(t0) and math.isfinite(t1)):
        return []

    def f(t):
        p = ad.Value(t)
        w = M.to_world(item, [p.X(), p.Y(), p.Z()])
        return float((w - o) @ W), w
    n = 24
    out = []
    prev_t, (prev_f, prev_w) = t0, f(t0)
    if abs(prev_f) < 1e-9:
        out.append(prev_w)
    for k in range(1, n + 1):
        t = t0 + (t1 - t0) * k / n
        ft, w = f(t)
        if abs(ft) < 1e-9:
            out.append(w)
        elif abs(prev_f) >= 1e-9 and (prev_f < 0) != (ft < 0):
            lo, hi, flo = prev_t, t, prev_f
            for _ in range(60):
                mid = (lo + hi) / 2
                fm, wm = f(mid)
                if (fm < 0) == (flo < 0):
                    lo, flo = mid, fm
                else:
                    hi = mid
            out.append(f((lo + hi) / 2)[1])
        prev_t, prev_f = t, ft
    return out


def resolve(ctx: Ctx, a: dict) -> dict:
    """An anchor's geometry now, in the coordinates of its view:
    {"p": [u, v]} | {"a": [u, v], "b": [u, v]} (a line) | {"c": [u, v], "r": radius, "face_on": bool}; "lost": true when the
    model geometry is gone and the last known place is used."""
    V = ctx.view(a["view"])
    if "p" in a:
        return {"p": np.array(a["p"], float), "static": True}
    if "seg" in a:
        s = a["seg"]
        return {"a": np.array(s[:2], float), "b": np.array(s[2:4], float), "static": True}
    x, y, z = V["frame"]
    item = V["items"].get(a.get("key"))
    try:
        if item is None:
            raise E.RefError("the part is gone")
        r = _resolved(ctx.session, item, a["ref"])
    except (E.RefError, E.FeatureError, KeyError, IndexError) as e:
        if a.get("uv") and a.get("at") in ("vertex", "mid", "start", "end", "center", "cut"):
            return {"p": np.array(a["uv"], float), "lost": True}
        raise DocError(f"the geometry this is attached to is gone ({e})") from e

    def uv(p3):
        w = M.to_world(item, p3)
        return np.array([float(w @ x), float(w @ y)])
    at = a.get("at", "vertex")
    if r["kind"] == "vertex":
        return {"p": uv(r["p"])}
    if r["kind"] == "face":
        if "a" not in r:
            raise DocError("that face has no axis")
        return {"a": uv(r["a"]), "b": uv(r["b"]), "r": r.get("r", 0.0), "axis": True, "item": item, "face": r}
    if at == "cut":
        plane = V["g"].get("plane")
        hits = _edge_plane(item, r["edge"], plane[0], plane[1]) if plane is not None else []
        if not hits:
            if a.get("uv"):
                return {"p": np.array(a["uv"], float), "lost": True}
            raise DocError("the edge no longer crosses the cutting plane")
        pts = [np.array([float(w @ x), float(w @ y)]) for w in hits]
        ref = np.array(a.get("uv") or pts[0], float)
        return {"p": min(pts, key=lambda q: float(np.linalg.norm(q - ref)))}
    if at in ("start", "end"):
        return {"p": uv(r["a" if at == "start" else "b"])}
    if at == "mid":
        return {"p": uv(r["mid"])}
    if at == "center":
        if "center" not in r:
            return {"p": uv(r["mid"])}
        return {"p": uv(r["center"])}
    if at == "circle":
        if "center" not in r:
            raise DocError("that edge is not circular any more")
        face_on = abs(abs(float(M.dir_world(item, r["axis"]) @ z)) - 1.0) < 1e-6
        return {"c": uv(r["center"]), "r": r["r"], "face_on": face_on, "item": item, "edge": r}
    if r["type"] != "line":
        raise DocError("that edge is not straight any more")
    return {"a": uv(r["a"]), "b": uv(r["b"])}


# --------------------------------------------------------------------------- dimension text
def _num(v, default=0.0):
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def dim_text(ctx: Ctx, item: dict, value: float, angle=False, prefix="") -> dict:
    """{"main": text, "stack": (upper, lower) | None}: the value in the document unit, with tolerance and override."""
    prec = item.get("precision")
    if angle:
        p = 1 if prec is None else int(prec)
        base = f"{value:.{p}f}"
        if "." in base:
            base = base.rstrip("0").rstrip(".")

        def f(v):
            s = f"{v:.{max(p, 1)}f}".rstrip("0").rstrip(".")
            return s
        unit = "°"
        raw = value
    else:
        base = ctx.fmt_len(value, prec)
        k = UNIT_MM.get(ctx.units, 1.0)
        raw = value / k
        pp = ctx.precision if prec is None else int(prec)

        def f(v):
            s = f"{v:.{max(pp, 1) + 1}f}".rstrip("0").rstrip(".")
            return s or "0"
        unit = ""
    main = f"{prefix}{base}{unit}"
    stack = None
    tol = item.get("tol") or {}
    tt = tol.get("type")
    plus, minus = abs(_num(tol.get("plus"))), abs(_num(tol.get("minus"), _num(tol.get("plus"))))
    if tt == "sym" and plus:
        main = f"{main} ±{f(plus)}{unit}"
    elif tt == "dev" and (plus or minus):
        stack = (f"+{f(plus)}", f"-{f(minus)}")
    elif tt == "lim" and (plus or minus):
        pa = (1 if prec is None else int(prec)) if angle else (ctx.precision if prec is None else int(prec))
        hi, lo = raw + plus, raw - minus
        fm = (lambda v: (f"{v:.{pa}f}".rstrip("0").rstrip(".") if "." in f"{v:.{pa}f}" and (angle or ctx.units in ("mm", "cm", "m")) else f"{v:.{pa}f}"))
        stack = (f"{prefix}{fm(hi)}{unit}", f"{prefix}{fm(lo)}{unit}")
        main = ""
    if item.get("text"):
        t = str(item["text"])
        main = t.replace("<>", main if main else f"{prefix}{base}{unit}")
        if tt == "lim":
            stack = None
    else:
        main = f"{item.get('prefix') or ''}{main}{item.get('suffix') or ''}" if main else main
    return {"main": main, "stack": stack, "value": raw, "plain": f"{prefix}{base}{unit}"}


def text_block_width(t: dict, h: float) -> float:
    w = P.text_width(t["main"], h) if t["main"] else 0.0
    if t["stack"]:
        hs = h * (0.7 if t["main"] else 1.0)
        w += (1.0 if t["main"] else 0.0) + max(P.text_width(s, hs) for s in t["stack"])
    return w


def put_text(out: list, t: dict, cx, cy, h, rot=0.0, anchor="m"):
    """Draw a dimension text block: (cx, cy) is on its baseline, at its start / middle / end along the reading direction."""
    w = text_block_width(t, h)
    r = math.radians(rot)
    ux, uy = math.cos(r), math.sin(r)
    x0 = cx - {"s": 0.0, "m": w / 2, "e": w}[anchor] * ux
    y0 = cy - {"s": 0.0, "m": w / 2, "e": w}[anchor] * uy
    adv = 0.0
    if t["main"]:
        out.append(P.text(x0, y0, t["main"], h, "s", "b", rot, "dim"))
        adv = P.text_width(t["main"], h) + 1.0
    if t["stack"]:
        hs = h * (0.7 if t["main"] else 1.0)
        gap = hs * 0.45
        mid = h / 2                                    # the stack is centred on the middle of the main text
        lo_y, hi_y = mid - gap / 2 - hs, mid + gap / 2
        for s, dy in ((t["stack"][0], hi_y), (t["stack"][1], lo_y)):
            out.append(P.text(x0 + adv * ux - dy * uy, y0 + adv * uy + dy * ux, s, hs, "s", "b", rot, "dim"))
    return w


# --------------------------------------------------------------------------- layouts (sheet coordinates)
def _read_angle(ux, uy):
    """Rotation (degrees) for text running along (ux, uy) so that it reads from the bottom or the right of the sheet."""
    a = math.degrees(math.atan2(uy, ux))
    if a > 90.0 + 1e-6 or a <= -90.0 + 1e-6:
        a += 180.0 if a < 0 else -180.0
    return a


def lay_linear(ctx: Ctx, P1, P2, T, u, t: dict) -> list:
    """Linear dimension between sheet points P1 and P2 measured along the unit vector u, with its line through T."""
    out = []
    h, ar = ctx.text_h, ctx.arrow
    u = np.asarray(u, float)
    n = np.array([-u[1], u[0]])
    F1 = P1 + n * float((T - P1) @ n)
    F2 = P2 + n * float((T - P2) @ n)
    for Pp, F in ((P1, F1), (P2, F2)):                  # extension lines: a gap at the geometry, a little past the dimension line
        d = F - Pp
        L = float(np.linalg.norm(d))
        if L > 1e-6:
            e = d / L
            a = Pp + e * min(1.0, L * 0.3)
            b = F + e * 1.5
            out.append(P.line(a[0], a[1], b[0], b[1], "dim"))
    s1, s2 = float(F1 @ u), float(F2 @ u)
    if s1 > s2:
        F1, F2, s1, s2 = F2, F1, s2, s1
    length = s2 - s1
    w = text_block_width(t, h)
    sT = float(T @ u)
    inside = length >= 2.6 * ar
    text_in = s1 - 1e-9 <= sT <= s2 + 1e-9 and length >= w + (2.4 * ar if inside else 1.0)
    if not text_in and s1 <= sT <= s2:                  # no room between the extension lines: the text goes outside
        sT = s2 + (ar * 2.2 if not inside else 1.5) + w / 2
    a, b = F1.copy(), F2.copy()
    if inside:
        out.append(P.arrow(F1, -u, ar))
        out.append(P.arrow(F2, u, ar))
    else:                                              # arrows outside, pointing in
        out.append(P.arrow(F1, u, ar))
        out.append(P.arrow(F2, -u, ar))
        a, b = F1 - u * ar * 2.0, F2 + u * ar * 2.0
    lo, hi = float(a @ u), float(b @ u)
    if not text_in:
        if sT > s2:
            hi = max(hi, sT + w / 2)
        else:
            lo = min(lo, sT - w / 2)
    base = F1 + u * (lo - s1)
    end = F1 + u * (hi - s1)
    out.append(P.line(base[0], base[1], end[0], end[1], "dim"))
    rot = _read_angle(u[0], u[1])
    r = math.radians(rot)
    up = np.array([-math.sin(r), math.cos(r)])
    c = F1 + u * (sT - s1) + up * 0.9
    put_text(out, t, c[0], c[1], h, rot, "m")
    return out


def lay_leader(ctx: Ctx, tip, elbow, lines: list, arrow_dir=None, h=None, layer="dim") -> list:
    """A leader: arrow at tip, a line to elbow, a short shoulder, then the text lines (left or right of the elbow)."""
    out = []
    h = h or ctx.text_h
    tip, elbow = np.asarray(tip, float), np.asarray(elbow, float)
    d = elbow - tip
    L = float(np.linalg.norm(d))
    right = elbow[0] >= tip[0]
    sx = 1.0 if right else -1.0
    if L > 1e-6:
        out.append(P.line(tip[0], tip[1], elbow[0], elbow[1], layer))
        out.append(P.arrow(tip, -(d / L) if arrow_dir is None else arrow_dir, ctx.arrow, layer))
    out.append(P.line(elbow[0], elbow[1], elbow[0] + sx * 2.5, elbow[1], layer))
    x = elbow[0] + sx * 3.5
    n = len(lines)
    lh = h * 1.55
    y0 = elbow[1] + (n - 1) * lh / 2
    for i, s in enumerate(lines):
        if isinstance(s, dict):
            ww = text_block_width(s, h)
            put_text(out, s, x, y0 - i * lh - h / 2, h, 0.0, "s" if right else "e")
        else:
            out.append(P.text(x, y0 - i * lh, s, h, "s" if right else "e", "m", 0.0, layer))
    return out


def lay_round(ctx: Ctx, C, r, T, t: dict, diameter: bool) -> list:
    """Diameter / radius dimension of a circle (centre C, sheet radius r) with its text elbow at T."""
    out = []
    ar = ctx.arrow
    d = T - C
    L = float(np.linalg.norm(d))
    u = d / L if L > 1e-9 else np.array([1.0, 0.0])
    near = C + u * r
    outside = L > r
    big = r >= 1.6 * ar
    if outside:
        if diameter and big:
            far = C - u * r
            out.append(P.line(far[0], far[1], T[0], T[1], "dim"))
            out.append(P.arrow(near, u, ar))
            out.append(P.arrow(far, -u, ar))
        elif big:
            out.append(P.line(C[0], C[1], T[0], T[1], "dim"))
            out.append(P.arrow(near, u, ar))
        else:
            out.append(P.line(near[0], near[1], T[0], T[1], "dim"))
            out.append(P.arrow(near, -u, ar))
            if L - r < ar * 1.2:                        # the elbow sits on the arrow: push the line out a little
                e = near + u * ar * 1.6
                out.append(P.line(near[0], near[1], e[0], e[1], "dim"))
        right = T[0] >= C[0]
        sx = 1.0 if right else -1.0
        out.append(P.line(T[0], T[1], T[0] + sx * 2.5, T[1], "dim"))
        put_text(out, t, T[0] + sx * 3.5, T[1] - ctx.text_h / 2, ctx.text_h, 0.0, "s" if right else "e")
    else:                                              # text inside the circle: a line across (diameter) or from the centre
        a = C - u * r if diameter else C
        out.append(P.line(a[0], a[1], near[0], near[1], "dim"))
        out.append(P.arrow(near, u, ar))
        if diameter:
            out.append(P.arrow(C - u * r, -u, ar))
        rot = _read_angle(u[0], u[1])
        rr = math.radians(rot)
        up = np.array([-math.sin(rr), math.cos(rr)])
        c = T + up * 0.9
        put_text(out, t, c[0], c[1], ctx.text_h, rot, "m")
    return out


def _line_x(a1, b1, a2, b2):
    d1, d2 = b1 - a1, b2 - a2
    den = d1[0] * d2[1] - d1[1] * d2[0]
    if abs(den) < 1e-9 * (np.linalg.norm(d1) * np.linalg.norm(d2) + 1e-30):
        return None
    t = ((a2[0] - a1[0]) * d2[1] - (a2[1] - a1[1]) * d2[0]) / den
    return a1 + d1 * t


def angle_between(a1, b1, a2, b2, T):
    """(vertex X, start angle, sweep in degrees) of the sector between two lines that holds the point T."""
    X = _line_x(a1, b1, a2, b2)
    if X is None:
        raise DocError("the two lines are parallel: there is no angle between them")
    rays = []
    for a, b in ((a1, b1), (a2, b2)):
        ang = math.degrees(math.atan2(b[1] - a[1], b[0] - a[0])) % 360.0
        rays += [ang, (ang + 180.0) % 360.0]
    rays.sort()
    tv = T - X
    ta = math.degrees(math.atan2(tv[1], tv[0])) % 360.0 if np.linalg.norm(tv) > 1e-9 else (rays[0] + 1e-3)
    for i in range(4):
        s, e = rays[i], rays[(i + 1) % 4]
        sweep = (e - s) % 360.0
        if (ta - s) % 360.0 <= sweep:
            return X, s, sweep
    return X, rays[0], (rays[1] - rays[0]) % 360.0


def lay_angle(ctx: Ctx, a1, b1, a2, b2, T, t: dict) -> list:
    out = []
    ar, h = ctx.arrow, ctx.text_h
    X, s, sweep = angle_between(a1, b1, a2, b2, T)
    R = max(float(np.linalg.norm(T - X)), 2.0)
    out.append(P.arc(X[0], X[1], R, s, s + sweep, "dim"))
    for ang, sgn in ((s, 1.0), (s + sweep, -1.0)):
        rad = math.radians(ang)
        e = np.array([math.cos(rad), math.sin(rad)])
        tip = X + e * R
        tang = np.array([-e[1], e[0]]) * sgn            # along the arc, into the sector
        # an arrow on an arc: aim it along the chord of its own length
        back = math.radians(ang + sgn * math.degrees(ar / R))
        bp = X + np.array([math.cos(back), math.sin(back)]) * R
        dirv = tip - bp
        out.append(P.arrow(tip, dirv if np.linalg.norm(dirv) > 1e-9 else -tang, ar))
        # extension line when the arc end is off the edge it measures
        for a, b in ((a1, b1), (a2, b2)):
            d = b - a
            L = float(np.linalg.norm(d))
            if L < 1e-9:
                continue
            if abs(abs(float((d / L) @ e)) - 1.0) > 1e-6:
                continue
            ta_, tb_ = float((a - X) @ e), float((b - X) @ e)
            lo, hi = min(ta_, tb_), max(ta_, tb_)
            if R > hi + 1e-6:
                p0, p1 = X + e * (max(hi, 0.0) + 1.0), X + e * (R + 1.5)
                out.append(P.line(p0[0], p0[1], p1[0], p1[1], "dim"))
            elif R < lo - 1e-6:
                p0, p1 = X + e * (lo - 1.0), X + e * (R - 1.5)
                out.append(P.line(p0[0], p0[1], p1[0], p1[1], "dim"))
    mid = math.radians(s + sweep / 2)
    w = text_block_width(t, h)
    c = X + np.array([math.cos(mid), math.sin(mid)]) * (R + 1.2 + h / 2 + abs(math.cos(mid)) * w / 2)
    put_text(out, t, c[0], c[1] - h / 2, h, 0.0, "m")
    return out


# --------------------------------------------------------------------------- one annotation -> primitives
def measure(ctx: Ctx, item: dict) -> dict:
    """Lay out one annotation: {"prims": [...], "value"?, "text"?, "status": ok | lost | error, "message"?, "grip": [x, y]}.
    Never raises for a broken annotation: it comes back with status "error" and no primitives."""
    try:
        return _measure(ctx, item)
    except DocError as e:
        return {"prims": [], "status": "error", "message": str(e)}
    except Exception as e:  # noqa: BLE001
        return {"prims": [], "status": "error", "message": f"could not be drawn: {e}"}


def _pt(ctx, V, a):
    g = resolve(ctx, a)
    if "p" in g:
        return g["p"], g.get("lost", False)
    if "c" in g:
        return g["c"], False
    return (g["a"] + g["b"]) / 2, False


def _measure(ctx: Ctx, item: dict) -> dict:
    t = item.get("type")
    if t in ("bom", "holetable", "balloon"):
        from . import tables
        return tables.measure(ctx, item)
    vid = item.get("view")
    V = ctx.view(vid) if vid else None
    s = V["scale"] if V else 1.0
    pos = np.array(item.get("pos") or [0.0, 0.0], float)
    T = ctx.to_sheet(V, pos) if V else pos
    out = {"status": "ok", "grip": [float(T[0]), float(T[1])]}
    if t == "dim":
        kind = item.get("kind", "linear")
        if kind in ("linear", "pline"):
            p1, lost1 = _pt(ctx, V, item["a"])
            if kind == "pline":
                g = resolve(ctx, item["b"])
                if "a" not in g:
                    raise DocError("the second pick must be a straight edge")
                d = g["b"] - g["a"]
                L = float(np.linalg.norm(d))
                if L < 1e-9:
                    raise DocError("the edge has no length")
                d /= L
                p2 = g["a"] + d * float((p1 - g["a"]) @ d)
                lost2 = False
                if np.linalg.norm(p2 - p1) < 1e-9:
                    raise DocError("the point lies on the line: the distance is zero")
                u = (p1 - p2) / np.linalg.norm(p1 - p2)
            else:
                p2, lost2 = _pt(ctx, V, item["b"])
                mode = item.get("mode", "a")
                if mode == "h":
                    u = np.array([1.0, 0.0])
                elif mode == "v":
                    u = np.array([0.0, 1.0])
                else:
                    if np.linalg.norm(p2 - p1) < 1e-9:
                        raise DocError("the two points coincide")
                    u = (p2 - p1) / np.linalg.norm(p2 - p1)
            value = abs(float((p2 - p1) @ u))
            txt = dim_text(ctx, item, value)
            out["prims"] = lay_linear(ctx, ctx.to_sheet(V, p1), ctx.to_sheet(V, p2), T, u, txt)
            out.update({"value": value, "text": txt["main"] or "/".join(txt["stack"] or [])})
            if lost1 or lost2:
                out["status"], out["message"] = "lost", "The geometry this dimension was attached to is gone"
            return out
        if kind in ("diameter", "radius"):
            g = resolve(ctx, item["a"])
            if "c" not in g:
                raise DocError("pick a circular edge")
            value = 2 * g["r"] if kind == "diameter" else g["r"]
            txt = dim_text(ctx, item, value, prefix="Ø" if kind == "diameter" else "R")
            out["prims"] = lay_round(ctx, ctx.to_sheet(V, g["c"]), g["r"] * s, T, txt, kind == "diameter")
            out.update({"value": value, "text": txt["main"] or "/".join(txt["stack"] or [])})
            if not g.get("face_on", True):
                out["status"], out["message"] = "lost", "The circle is not seen face on in this view"
            return out
        if kind == "angle":
            g1, g2 = resolve(ctx, item["a"]), resolve(ctx, item["b"])
            if "a" not in g1 or "a" not in g2:
                raise DocError("an angle needs two straight edges")
            a1, b1, a2, b2 = (ctx.to_sheet(V, q) for q in (g1["a"], g1["b"], g2["a"], g2["b"]))
            _X, _s, sweep = angle_between(a1, b1, a2, b2, T)
            txt = dim_text(ctx, item, sweep, angle=True)
            out["prims"] = lay_angle(ctx, a1, b1, a2, b2, T, txt)
            out.update({"value": sweep, "text": txt["main"] or "/".join(txt["stack"] or []), "unit": "deg"})
            return out
        raise DocError(f"unknown dimension kind '{kind}'")
    if t == "callout":
        g = resolve(ctx, item["a"])
        if "c" not in g:
            raise DocError("pick the circular edge of a hole")
        lines = callout_text(ctx, g)
        if item.get("text"):
            lines = [ln.replace("<>", lines[0]) for ln in str(item["text"]).split("\n")]
        C = ctx.to_sheet(V, g["c"])
        r = g["r"] * s
        d = T - C
        L = float(np.linalg.norm(d))
        u = d / L if L > 1e-9 else np.array([1.0, 0.0])
        tip = C + u * r if L > r else C
        out["prims"] = lay_leader(ctx, tip, T, lines, arrow_dir=-u)
        out.update({"text": "\n".join(lines), "value": 2 * g["r"]})
        return out
    if t == "note":
        lines = str(item.get("text") or "Note").split("\n")
        if item.get("a"):
            p, lost = _pt(ctx, V, item["a"])
            out["prims"] = lay_leader(ctx, ctx.to_sheet(V, p), T, lines, layer="dim")
            if lost:
                out["status"], out["message"] = "lost", "The geometry this note points at is gone"
        else:
            h = float(item.get("h") or ctx.text_h)
            lh = h * 1.55
            out["prims"] = [P.text(T[0], T[1] - i * lh, ln, h, "s", "t", 0.0, "text") for i, ln in enumerate(lines)]
        out["text"] = "\n".join(lines)
        return out
    if t == "cmark":
        g = resolve(ctx, item["a"])
        if "c" not in g:
            raise DocError("pick a circular edge")
        C = ctx.to_sheet(V, g["c"])
        r = g["r"] * s
        a = min(1.5, max(r * 0.3, 0.4))
        gap = min(0.9, a * 0.6)
        ext = r + 2.5
        pr = []
        for dx, dy in ((1.0, 0.0), (0.0, 1.0)):
            pr.append(P.line(C[0] - dx * a, C[1] - dy * a, C[0] + dx * a, C[1] + dy * a, "center"))
            if ext > a + gap + 0.5:
                for sg in (-1.0, 1.0):
                    pr.append(P.line(C[0] + sg * dx * (a + gap), C[1] + sg * dy * (a + gap), C[0] + sg * dx * ext, C[1] + sg * dy * ext, "center"))
        out["prims"] = pr
        out["grip"] = [float(C[0]), float(C[1])]
        return out
    if t == "cline":
        g1 = resolve(ctx, item["a"])
        if "a" not in g1:
            raise DocError("a centreline needs a hole axis or two straight edges")
        a, b = g1["a"], g1["b"]
        if item.get("b"):
            g2 = resolve(ctx, item["b"])
            if "a" not in g2:
                raise DocError("a centreline needs two straight edges")
            c, d = g2["a"], g2["b"]
            if float((b - a) @ (d - c)) < 0:
                c, d = d, c
            a, b = (a + c) / 2, (b + d) / 2
        A, B = ctx.to_sheet(V, a), ctx.to_sheet(V, b)
        L = float(np.linalg.norm(B - A))
        if L < 1e-9:
            raise DocError("the centreline has no length")
        u = (B - A) / L
        A, B = A - u * 3.0, B + u * 3.0
        out["prims"] = [P.line(A[0], A[1], B[0], B[1], "centerline")]
        m = (A + B) / 2
        out["grip"] = [float(m[0]), float(m[1])]
        return out
    raise DocError(f"unknown annotation type '{t}'")


def callout_text(ctx: Ctx, g: dict) -> list:
    """Callout lines for the hole a circular edge belongs to (just the diameter when it is not a hole)."""
    item, r = g["item"], g["edge"]
    try:
        st = H.stacks(ctx.session, item)
        s = H.stack_on_axis(st, r["center"], r["axis"])
        if s is not None:
            return H.callout_lines(s, H.count_like(st, s), ctx.fmt_len)
    except Exception:  # noqa: BLE001
        pass
    return [f"Ø{ctx.fmt_len(2 * g['r'])}"]
