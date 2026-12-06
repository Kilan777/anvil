"""Drawings: 2D sheets with projected views of parts and assemblies, dimensions and notes.

The server calls into this package for everything that concerns a Drawing tab (see docs/drawing.md):

    new_drawing() -> dict                       content of a new Drawing tab (merged into the tab dict)
    snapshot(session, tab) -> dict              merged into the UI state while the tab is showing; contains "drawing"
    op(session, tab, name, args) -> dict        document operations whose name starts with "dwg_"
    live(session, request) -> dict              no document change: view geometry, previews, export (POST /api/drawing)

Modules: project.py (hidden-line projection), model.py (data model, view frames, cached view geometry, sections,
details), annot.py (anchors, dimensions, notes, centre marks), holes.py (hole recognition), tables.py (parts list,
balloons, hole table), sheet.py (border, title block), render.py (the sheet as one display list), export.py (PDF,
SVG, DXF), prims.py (the display list).
"""
from __future__ import annotations

import copy
import math

import numpy as np

from ..document import DocError
from . import annot as A
from . import export as X
from . import model as M
from . import prims as P
from . import render as R
from . import sheet as S
from . import tables as T
from .model import new_drawing                      # noqa: F401  (the server's hook)

_LETTERS = "ABCDEFGHJKLMNPQRSTUVWXYZ"
VIEW_KEYS = ("hidden", "tangent", "label", "show_label")


def _normalise(tab: dict):
    """Fill in what an older / hand-made drawing tab lacks."""
    base = new_drawing()
    for k in ("projection", "props", "style", "next_id", "created"):
        tab.setdefault(k, base[k])
    sheets = tab.setdefault("sheets", [])
    if not sheets:
        sheets.append(base["sheets"][0])
    for s in sheets:
        s.setdefault("size", "A3")
        s.setdefault("orientation", "landscape")
        s.setdefault("scale", "1:1")
        s.setdefault("views", [])
        s.setdefault("items", [])
    if tab.get("sheet") not in [s["id"] for s in sheets]:
        tab["sheet"] = sheets[0]["id"]


# --------------------------------------------------------------------------- snapshot
def _item_label(it: dict, m: dict) -> str:
    t = it.get("type")
    if t == "dim":
        k = it.get("kind", "linear")
        txt = (m.get("text") or "").strip()
        return f"{txt}  {({'linear': 'linear', 'pline': 'distance', 'diameter': 'diameter', 'radius': 'radius', 'angle': 'angle'}).get(k, k)}".strip()
    if t == "callout":
        return (m.get("text") or "Hole callout").split("\n")[0]
    if t == "note":
        return "Note: " + (it.get("text") or "").split("\n")[0][:28]
    return {"cmark": "Centre mark", "cline": "Centreline", "bom": "Parts list", "holetable": "Hole table",
            "balloon": f"Balloon {m.get('text', '')}".strip()}.get(t, t or "?")


def _json_anchor(a):
    return None if not a else {k: v for k, v in a.items() if k != "ref"}


def snapshot(session, tab: dict) -> dict:
    _normalise(tab)
    sheet = M.sheet_of(tab)
    ctx = A.Ctx(session, tab, sheet)
    w, h = M.sheet_dims(sheet)
    views = []
    for v in sheet.get("views", []):
        try:
            V = ctx.view(v["id"])
        except DocError:
            continue
        g = V["g"]
        kind = v.get("kind", "base")
        item = {"id": v["id"], "kind": kind, "name": R.view_name(tab, sheet, v), "parent": v.get("parent"),
                "pos": [float(V["pos"][0]), float(V["pos"][1])], "scale": V["scale"], "scale_text": M.scale_text(V["scale"]),
                "own_scale": v.get("scale") or "", "bbox": M.view_bbox(v, g), "box": R.view_box(v, V), "rev": R.view_rev(v, V),
                "status": g["status"], "message": g.get("message", ""), "hidden": bool(v.get("hidden")),
                "tangent": v.get("tangent", True) is not False, "label": v.get("label", ""), "show_label": v.get("show_label"),
                "deco": R.view_deco(ctx, v), "marks": R.view_marks(ctx, v), "frame": [[float(c) for c in ax] for ax in V["frame"]],
                "n_curves": sum(len(c) for c in g["curves"].values())}
        if kind == "base":
            item.update({"orient": v.get("orient", "front"), "source": v.get("source")})
        else:
            item["letter"] = v.get("letter")
            if kind in ("projected", "section"):
                d = M.view_dir(v)
                item.update({"dir": [float(d[0]), float(d[1])], "offset": float(v.get("offset", 0.0))})
            if kind == "section":
                item.update({"line": v.get("line"), "side": v.get("side", 1)})
            if kind == "detail":
                item["circle"] = v.get("circle")
        views.append(item)
    items = []
    for it in sheet.get("items", []):
        m = A.measure(ctx, it)
        row = {k: v for k, v in it.items() if k not in ("a", "b")}
        row.update({"a": _json_anchor(it.get("a")), "b": _json_anchor(it.get("b")), "prims": m.get("prims", []), "status": m.get("status", "ok"),
                    "message": m.get("message", ""), "value": m.get("value"), "shown": m.get("text"), "grip": m.get("grip"),
                    "box": m.get("box")})
        row["label"] = _item_label(it, m)
        items.append(row)
    sheets = []
    for s in tab["sheets"]:
        sw, sh = M.sheet_dims(s)
        sheets.append({"id": s["id"], "name": s.get("name", "Sheet"), "size": s.get("size"), "orientation": s.get("orientation", "landscape"),
                       "w": sw, "h": sh, "scale": M.scale_text(M.parse_scale(s.get("scale"), 1.0)),
                       "views": [{"id": v["id"], "name": R.view_name(tab, s, v), "kind": v.get("kind", "base"), "parent": v.get("parent")} for v in s.get("views", [])],
                       "n_items": len(s.get("items", []))})
    return {"drawing": {
        "id": tab.get("id"), "name": tab.get("name"), "sheet": sheet["id"], "sheets": sheets, "w": w, "h": h,
        "scale": M.scale_text(M.parse_scale(sheet.get("scale"), 1.0)), "frame": S.frame_prims(session, tab, sheet),
        "frame_rect": list(S.frame_rect(sheet)), "title_rect": list(S.title_rect(sheet)), "views": views, "items": items,
        "projection": tab.get("projection", "third"), "props": S.props(session, tab, sheet), "fields": S.FIELDS,
        "style": {"precision": ctx.precision, "text_h": ctx.text_h, "arrow": ctx.arrow}, "layers": P.LAYERS,
        "sizes": list(M.SHEET_SIZES), "scales": M.SCALES, "units": ctx.units, "orients": M.ORIENT_NAMES}}


# --------------------------------------------------------------------------- operations
def _begin(session, a: dict):
    """One undo step per operation (none for the follow-up changes of a dialog that is still open: live)."""
    if not a.get("live"):
        session.doc._checkpoint()


def _next_letter(tab: dict) -> str:
    used = {v.get("letter") for s in tab.get("sheets", []) for v in s.get("views", [])}
    for c in _LETTERS:
        if c not in used:
            return c
    return "A"


def _default_source(session, a: dict) -> dict:
    doc = session.doc
    src = a.get("source")
    if src:
        src = dict(src)
        if "type" not in src:
            kind = doc.tab(src["tab"]).get("type") if src.get("tab") and not src.get("doc") else None
            src["type"] = "assembly" if kind == "assembly" else "studio"
    elif a.get("assembly"):
        src = {"type": "assembly", "tab": a["assembly"]}
    else:
        src = {"type": "studio", "tab": a.get("studio") or doc.data["studio"]}
        if a.get("bodies"):
            src["bodies"] = list(a["bodies"])
        if a.get("doc"):
            src["doc"] = a["doc"]
    if a.get("config"):
        src["config"] = a["config"]
    if src["type"] == "studio" and not src.get("tab"):
        src["tab"] = doc.data["studio"]
    return src


def _bbox_center(bb):
    return np.array([(bb[0] + bb[2]) / 2, (bb[1] + bb[3]) / 2])


def _along(bb, d, s, lo: bool):
    """Smallest / largest extent of a view box (view coordinates, scale s) along a sheet direction d."""
    vals = [s * (x * d[0] + y * d[1]) for x in (bb[0], bb[2]) for y in (bb[1], bb[3])]
    return min(vals) if lo else max(vals)


def _place_child(session, tab, sheet, view: dict, a: dict):
    """Set the offset of a projected / section view from a cursor position ("at") or leave a gap to the parent."""
    parent = M.parent_view(sheet, view)
    g = M.view_geometry(session, tab, sheet, view)
    pg = M.view_geometry(session, tab, sheet, parent)
    s = M.view_scale(tab, sheet, view)
    d = M.view_dir(view)
    bb, pbb = M.view_bbox(view, g), M.view_bbox(parent, pg)
    if a.get("offset") is not None:
        view["offset"] = max(float(a["offset"]), 1.0)
    elif a.get("at") is not None and bb:
        at = np.array(a["at"], float)
        ppos = M.view_pos(tab, sheet, parent)
        view["offset"] = max(float((at - ppos) @ d - s * (_bbox_center(bb) @ d)), 1.0)
    elif bb and pbb:
        view["offset"] = round(_along(pbb, d, s, False) - _along(bb, d, s, True) + 25.0, 3)
    else:
        view["offset"] = 80.0


def _add_view(session, tab: dict, a: dict) -> dict:
    sheet = M.sheet_of(tab, a.get("sheet"))
    kind = a.get("kind", "base")
    w, h = M.sheet_dims(sheet)
    view = {"id": M.new_id(tab, "v"), "kind": kind}
    for k in VIEW_KEYS:
        if k in a:
            view[k] = a[k]
    if kind == "base":
        view["source"] = _default_source(session, a)
        view["orient"] = a.get("orient", "front")
        M.orient_frame(view["orient"])
        if a.get("scale"):
            M.parse_scale(a["scale"])
            view["scale"] = a["scale"]
        view["pos"] = [0.0, 0.0]
        g = M.view_geometry(session, tab, sheet, view)
        if g["status"] == "missing":
            raise DocError(g["message"] or "there is nothing to show")
        bb = M.view_bbox(view, g) or [0, 0, 0, 0]
        fx0, fy0, fx1, fy1 = S.frame_rect(sheet)
        if not sheet.get("views") and not a.get("scale") and a.get("fit", True):
            # the first view decides the sheet scale when the part does not fit at the current one
            s0 = M.parse_scale(sheet.get("scale"), 1.0)
            room = (0.36 * (fx1 - fx0), 0.36 * (fy1 - fy0))
            size = (max(bb[2] - bb[0], 1e-6), max(bb[3] - bb[1], 1e-6))
            if size[0] * s0 > room[0] or size[1] * s0 > room[1]:
                for txt in M.SCALES:
                    sc = M.parse_scale(txt)
                    if sc < s0 and size[0] * sc <= room[0] and size[1] * sc <= room[1]:
                        sheet["scale"] = txt
                        break
                else:
                    sheet["scale"] = M.SCALES[-1]
        s = M.view_scale(tab, sheet, view)
        if a.get("pos") is not None:
            view["pos"] = [float(a["pos"][0]), float(a["pos"][1])]
        else:
            at = np.array(a["at"], float) if a.get("at") is not None else np.array([fx0 + 0.32 * (fx1 - fx0), fy0 + 0.60 * (fy1 - fy0)])
            p = at - s * _bbox_center(bb)
            view["pos"] = [round(float(p[0]), 4), round(float(p[1]), 4)]
    else:
        psheet, parent = M.find_view(tab, a.get("parent") or "")
        if psheet is not sheet:
            sheet = psheet
        if parent.get("kind") == "detail" and kind != "detail":
            raise DocError("project and cut from a base, projected or section view, not from a detail")
        view["parent"] = parent["id"]
        pg = M.view_geometry(session, tab, sheet, parent)
        if pg["status"] == "missing":
            raise DocError("the parent view has nothing to show")
        pbb = M.view_bbox(parent, pg) or [0, 0, 0, 0]
        ps = M.view_scale(tab, sheet, parent)
        ppos = M.view_pos(tab, sheet, parent)
        if kind == "projected":
            if a.get("dir") is not None:
                d = np.array(a["dir"], float)
            elif a.get("at") is not None:
                d = np.array(a["at"], float) - (ppos + ps * _bbox_center(pbb))
            else:
                d = np.array([1.0, 0.0])
            if abs(d[0]) >= abs(d[1]):
                d = np.array([1.0 if d[0] >= 0 else -1.0, 0.0])
            else:
                d = np.array([0.0, 1.0 if d[1] >= 0 else -1.0])
            view["dir"] = [float(d[0]), float(d[1])]
            _place_child(session, tab, sheet, view, a)
        elif kind == "section":
            line = a.get("line")
            if not line:
                c = _bbox_center(pbb) if a.get("through") is None else np.array(a["through"], float)
                ext = 6.0 / ps
                if a.get("axis", "v") == "h":
                    line = {"a": [pbb[0] - ext, float(c[1])], "b": [pbb[2] + ext, float(c[1])]}
                else:
                    line = {"a": [float(c[0]), pbb[3] + ext], "b": [float(c[0]), pbb[1] - ext]}
            view["line"] = {"a": [float(v) for v in line["a"]], "b": [float(v) for v in line["b"]]}
            view["side"] = 1
            n = M.section_dir(view)
            if a.get("side") is not None:
                view["side"] = 1 if float(a["side"]) >= 0 else -1
            elif a.get("at") is not None:
                la = ppos + ps * np.array(view["line"]["a"])
                view["side"] = 1 if float((np.array(a["at"], float) - la) @ n) >= 0 else -1
            view["letter"] = a.get("letter") or _next_letter(tab)
            _place_child(session, tab, sheet, view, a)
            if a.get("side") is None and a.get("at") is None:
                # no side asked for: take the other one when this one falls off the sheet
                def off_sheet():
                    V = A.Ctx(session, tab, {**sheet, "views": sheet["views"] + [view]}).view(view["id"])
                    b = R.view_box(view, V)
                    fx0, fy0, fx1, fy1 = S.frame_rect(sheet)
                    return b[0] < fx0 or b[1] < fy0 or b[2] > fx1 or b[3] > fy1
                if off_sheet():
                    view["side"] = -view["side"]
                    _place_child(session, tab, sheet, view, a)
                    if off_sheet():
                        view["side"] = -view["side"]
                        _place_child(session, tab, sheet, view, a)
        elif kind == "detail":
            c = a.get("circle") or {}
            if not c.get("c") or not c.get("r"):
                raise DocError("a detail view needs a circle: {c: [u, v], r}")
            view["circle"] = {"c": [float(c["c"][0]), float(c["c"][1])], "r": float(c["r"])}
            view["letter"] = a.get("letter") or _next_letter(tab)
            if a.get("scale"):
                M.parse_scale(a["scale"])
                view["scale"] = a["scale"]
            s = M.view_scale(tab, sheet, {**view, "parent": parent["id"]})
            if a.get("pos") is not None:
                view["pos"] = [float(a["pos"][0]), float(a["pos"][1])]
            else:
                if a.get("at") is not None:
                    at = np.array(a["at"], float)
                else:
                    at = ppos + ps * _bbox_center(pbb) + np.array([ps * (pbb[2] - pbb[0]) / 2 + s * view["circle"]["r"] + 30.0, 0.0])
                p = at - s * np.array(view["circle"]["c"])
                view["pos"] = [round(float(p[0]), 4), round(float(p[1]), 4)]
        else:
            raise DocError(f"unknown view kind '{kind}'")
    sheet["views"].append(view)
    return view


def _delete(tab: dict, ids: list):
    ids = set(ids)
    for s in tab["sheets"]:
        gone = set()
        for v in s["views"]:
            if v["id"] in ids:
                gone.add(v["id"])
                gone.update(c["id"] for c in M.children(s, v["id"]))
        if gone:
            s["views"] = [v for v in s["views"] if v["id"] not in gone]
        boms = {i["id"]: i for i in s["items"] if i["id"] in ids and i.get("type") == "bom"}
        keep = []
        for it in s["items"]:
            if it["id"] in ids or it.get("view") in gone:
                continue
            if it.get("type") == "balloon" and it.get("bom") in boms:
                continue
            keep.append(it)
        s["items"] = keep


def build_item(ctx: A.Ctx, spec: dict) -> dict:
    """A storable annotation from a request: picks become anchors, "at" (sheet mm) becomes "pos" (view coordinates),
    and a dimension given only as picks gets its kind from what was picked."""
    spec = dict(spec)
    t = spec.get("type", "dim")
    vid = spec.get("view")
    V = ctx.view(vid) if vid else None
    item = {"type": t}
    if vid:
        item["view"] = vid
    for k in ("text", "precision", "tol", "prefix", "suffix", "h", "key", "bom"):
        if spec.get(k) not in (None, ""):
            item[k] = spec[k]
    at = spec.get("at")
    if spec.get("pos") is not None:
        pos = np.array(spec["pos"], float)
    elif at is not None:
        pos = ctx.to_view(V, at) if (V and t not in ("bom", "holetable")) else np.array(at, float)
    else:
        pos = None
    picks = spec.get("picks")
    if picks is None:
        picks = [spec[k] for k in ("a", "b") if spec.get(k)]
    if t in ("bom", "holetable"):
        if V is None:
            raise DocError("a table belongs to a view")
        if pos is None:
            box = R.view_box(V["view"], V)
            pos = np.array([box[2] + 15.0, box[3]])
        item["pos"] = [round(float(pos[0]), 4), round(float(pos[1]), 4)]
        return item
    if t == "balloon":
        if V is None or not spec.get("key"):
            raise DocError("a balloon needs a view and a part")
        tip = T.item_point(V, spec["key"])
        if tip is None:
            raise DocError("that part is not in the view")
        if pos is None:
            pos = tip + np.array([15.0, 15.0]) / V["scale"]
        item["pos"] = [round(float(pos[0]), 5), round(float(pos[1]), 5)]
        return item
    if t == "note" and not picks:
        if pos is None:
            raise DocError("a note needs a position")
        item["pos"] = [round(float(pos[0]), 5), round(float(pos[1]), 5)]
        item.setdefault("text", "Note")
        return item
    if V is None:
        raise DocError("pick geometry in a view")
    if not picks:
        raise DocError("nothing was picked")

    def geo(pick):
        """What a pick is, as far as the request says: point | line | circle | axis."""
        if pick.get("geo"):
            return pick["geo"]
        at_ = pick.get("at")
        if "seg" in pick:
            return "line"
        if at_ in ("line", "axis"):
            return at_
        if at_ == "circle":
            return "circle"
        if pick.get("kind") == "edge" and not at_:
            return "line"
        if pick.get("kind") == "face":
            return "axis"
        return "point"

    def anchor(pick, as_):
        pk = {k: v for k, v in pick.items() if k != "geo"}
        if as_ == "point" and geo(pick) == "circle":
            pk["at"] = "center"
        elif as_ == "point" and geo(pick) in ("line", "axis") and "seg" not in pk:
            pk["at"] = "mid"
        elif as_ in ("line", "circle", "axis") and "ref" not in pk and "near" not in pk and "seg" not in pk:
            pk["at"] = as_
        elif "near" in pk:
            pk.setdefault("at", {"point": "vertex", "line": "line", "circle": "circle", "axis": "axis"}[as_])
        return A.make_anchor(ctx, vid, pk)
    kinds = [geo(p) for p in picks]
    if t == "dim":
        kind = spec.get("kind")
        if not kind:
            if len(picks) == 1:
                kind = {"circle": "diameter", "line": "linear", "axis": "linear"}.get(kinds[0])
                if kind is None:
                    raise DocError("pick a second point, an edge or a circle")
                if kinds[0] == "circle" and picks[0].get("arc"):
                    kind = "radius"
            else:
                lines = [k in ("line", "axis") for k in kinds[:2]]
                if all(lines):
                    g1, g2 = A.resolve(ctx, anchor(picks[0], kinds[0])), A.resolve(ctx, anchor(picks[1], kinds[1]))
                    d1, d2 = g1["b"] - g1["a"], g2["b"] - g2["a"]
                    cr = abs(d1[0] * d2[1] - d1[1] * d2[0]) / (np.linalg.norm(d1) * np.linalg.norm(d2) + 1e-30)
                    kind = "pline" if cr < 1e-7 else "angle"
                elif any(lines):
                    kind = "pline"
                else:
                    kind = "linear"
        item["kind"] = kind
        if kind in ("diameter", "radius"):
            item["a"] = anchor(picks[0], "circle")
        elif kind == "angle":
            if len(picks) < 2:
                raise DocError("an angle needs two straight edges")
            item["a"], item["b"] = anchor(picks[0], kinds[0] if kinds[0] in ("line", "axis") else "line"), anchor(picks[1], kinds[1] if kinds[1] in ("line", "axis") else "line")
        elif kind == "pline":
            if len(picks) < 2:
                raise DocError("pick a point and a straight edge")
            i_line = 1 if kinds[1] in ("line", "axis") else 0
            item["a"] = anchor(picks[1 - i_line], "point")
            item["b"] = anchor(picks[i_line], kinds[i_line])
        else:
            if len(picks) == 1:
                if kinds[0] not in ("line", "axis"):
                    raise DocError("pick a second point")
                if "seg" in picks[0]:
                    sg = picks[0]["seg"]
                    item["a"], item["b"] = A.make_anchor(ctx, vid, {"p": sg[:2], "cut": False}), A.make_anchor(ctx, vid, {"p": sg[2:4], "cut": False})
                elif kinds[0] == "axis":
                    raise DocError("pick a second point")
                else:
                    base = {k: v for k, v in picks[0].items() if k not in ("geo", "at")}
                    if "near" in base:
                        base = A.pick_near(V, base["near"], "line")
                        base.pop("at", None)
                    item["a"], item["b"] = A.make_anchor(ctx, vid, {**base, "at": "start"}), A.make_anchor(ctx, vid, {**base, "at": "end"})
            else:
                item["a"], item["b"] = anchor(picks[0], "point"), anchor(picks[1], "point")
        if pos is None:
            pos = _default_dim_pos(ctx, V, item)
        if kind == "linear":
            mode = spec.get("mode")
            if mode not in ("h", "v", "a"):
                p1, p2 = A._pt(ctx, V, item["a"])[0], A._pt(ctx, V, item["b"])[0]
                mode = auto_mode(p1, p2, pos)
            item["mode"] = mode
    elif t in ("callout", "cmark"):
        item["a"] = anchor(picks[0], "circle")
        if pos is None and t == "callout":
            g = A.resolve(ctx, item["a"])
            pos = g["c"] + (g["r"] + 12.0 / V["scale"]) * np.array([0.8, 0.6])
    elif t == "cline":
        item["a"] = anchor(picks[0], kinds[0] if kinds[0] in ("line", "axis") else "line")
        if len(picks) > 1:
            item["b"] = anchor(picks[1], kinds[1] if kinds[1] in ("line", "axis") else "line")
        elif kinds[0] != "axis":
            raise DocError("a centreline needs a hole axis or two straight edges")
    elif t == "note":
        item["a"] = anchor(picks[0], "point")
        item.setdefault("text", "Note")
        if pos is None:
            pos = A._pt(ctx, V, item["a"])[0] + np.array([15.0, 12.0]) / V["scale"]
    else:
        raise DocError(f"unknown annotation type '{t}'")
    if pos is not None:
        item["pos"] = [round(float(pos[0]), 5), round(float(pos[1]), 5)]
    return item


def auto_mode(p1, p2, pos) -> str:
    """Horizontal, vertical or aligned, from where the dimension is put relative to its two points (view coordinates)."""
    x0, x1 = sorted((p1[0], p2[0]))
    y0, y1 = sorted((p1[1], p2[1]))
    dx, dy = x1 - x0, y1 - y0
    if dy < 1e-9 * max(dx, 1.0):
        return "h"
    if dx < 1e-9 * max(dy, 1.0):
        return "v"
    in_x, in_y = x0 <= pos[0] <= x1, y0 <= pos[1] <= y1
    if in_x and not in_y:
        return "h"
    if in_y and not in_x:
        return "v"
    return "a"


def _default_dim_pos(ctx, V, item):
    k = item["kind"]
    off = 12.0 / V["scale"]
    if k in ("diameter", "radius"):
        g = A.resolve(ctx, item["a"])
        return g["c"] + (g["r"] + off) * np.array([0.8, 0.6])
    if k == "angle":
        g1, g2 = A.resolve(ctx, item["a"]), A.resolve(ctx, item["b"])
        X_ = A._line_x(g1["a"], g1["b"], g2["a"], g2["b"])
        m = (g1["a"] + g1["b"] + g2["a"] + g2["b"]) / 4
        if X_ is None:
            return m
        d = m - X_
        n = np.linalg.norm(d)
        return X_ + (d / n if n > 1e-9 else np.array([1.0, 0.0])) * max(n, 1.5 * off)
    p1 = A._pt(ctx, V, item["a"])[0]
    if k == "pline":
        g = A.resolve(ctx, item["b"])
        d = (g["b"] - g["a"]) / np.linalg.norm(g["b"] - g["a"])
        foot = g["a"] + d * float((p1 - g["a"]) @ d)
        bb = M.view_bbox(V["view"], V["g"]) or [0, 0, 0, 0]
        far = max(abs(float((np.array(c) - foot) @ d)) for c in ((bb[0], bb[1]), (bb[2], bb[3]), (bb[0], bb[3]), (bb[2], bb[1])))
        return (p1 + foot) / 2 + d * (far + off)
    p2 = A._pt(ctx, V, item["b"])[0]
    bb = M.view_bbox(V["view"], V["g"]) or [min(p1[0], p2[0]), min(p1[1], p2[1]), max(p1[0], p2[0]), max(p1[1], p2[1])]
    mid = (p1 + p2) / 2
    if abs(p2[0] - p1[0]) >= abs(p2[1] - p1[1]):        # mostly horizontal: above or below the view, whichever is nearer
        return np.array([mid[0], bb[3] + off]) if (bb[3] - mid[1]) <= (mid[1] - bb[1]) else np.array([mid[0], bb[1] - off])
    return np.array([bb[2] + off, mid[1]]) if (bb[2] - mid[0]) <= (mid[0] - bb[0]) else np.array([bb[0] - off, mid[1]])


def op(session, tab: dict, name: str, args: dict) -> dict:
    """One drawing document operation (docs/drawing.md has the list).  Every change is one undo step, except with
    "live": true (the follow-up edits of something still being dragged or typed)."""
    a = args or {}
    doc = session.doc
    _normalise(tab)
    out = {}

    if name == "dwg_add_sheet":
        _begin(session, a)
        base = M.sheet_of(tab)
        size = a.get("size") or base.get("size", "A3")
        if size != "custom" and size not in M.SHEET_SIZES:
            raise DocError(f"unknown sheet size '{size}'")
        n = len(tab["sheets"]) + 1
        names = {s.get("name") for s in tab["sheets"]}
        while f"Sheet {n}" in names:
            n += 1
        s = {"id": M.new_id(tab, "s"), "name": a.get("name") or f"Sheet {n}", "size": size,
             "orientation": a.get("orientation") or base.get("orientation", "landscape"), "scale": a.get("scale") or base.get("scale", "1:1"),
             "views": [], "items": []}
        if size == "custom":
            s["w"], s["h"] = float(a.get("w") or 420), float(a.get("h") or 297)
        M.parse_scale(s["scale"])
        tab["sheets"].append(s)
        tab["sheet"] = s["id"]
        out["id"] = s["id"]
    elif name == "dwg_update_sheet":
        s = M.sheet_of(tab, a.get("id"))
        _begin(session, a)
        if a.get("name"):
            s["name"] = str(a["name"]).strip() or s["name"]
        if a.get("size"):
            if a["size"] != "custom" and a["size"] not in M.SHEET_SIZES:
                raise DocError(f"unknown sheet size '{a['size']}'")
            s["size"] = a["size"]
        if a.get("orientation") in ("landscape", "portrait"):
            s["orientation"] = a["orientation"]
        if a.get("w") or a.get("h"):
            w, h = float(a.get("w") or s.get("w") or 420), float(a.get("h") or s.get("h") or 297)
            if not (50 <= w <= 5000 and 50 <= h <= 5000):
                raise DocError("a custom sheet is between 50 and 5000 mm on a side")
            s["w"], s["h"] = w, h
        if a.get("scale"):
            M.parse_scale(a["scale"])
            s["scale"] = a["scale"]
    elif name == "dwg_delete_sheet":
        if len(tab["sheets"]) < 2:
            raise DocError("a drawing keeps at least one sheet")
        s = M.sheet_of(tab, a.get("id"))
        _begin(session, a)
        tab["sheets"].remove(s)
        tab["sheet"] = tab["sheets"][0]["id"] if tab.get("sheet") == s["id"] else tab["sheet"]
    elif name == "dwg_move_sheet":
        s = M.sheet_of(tab, a.get("id"))
        _begin(session, a)
        tab["sheets"].remove(s)
        tab["sheets"].insert(max(0, min(int(a.get("index", 0)), len(tab["sheets"]))), s)
    elif name == "dwg_set_sheet":
        tab["sheet"] = M.sheet_of(tab, a.get("id"))["id"]
    elif name == "dwg_add_view":
        saved = copy.deepcopy(tab)
        _begin(session, a)
        try:
            out["id"] = _add_view(session, tab, a)["id"]
        except Exception:
            _restore(session, tab, saved, a)
            raise
    elif name == "dwg_update_view":
        sheet, v = M.find_view(tab, a.get("id") or "")
        saved = copy.deepcopy(tab)
        _begin(session, a)
        try:
            kind = v.get("kind", "base")
            for k in VIEW_KEYS:
                if k in a:
                    if a[k] is None or (k == "label" and a[k] == ""):
                        v.pop(k, None)
                    else:
                        v[k] = a[k]
            if "scale" in a and kind in ("base", "detail"):
                if a["scale"] in (None, "", "sheet"):
                    v.pop("scale", None)
                else:
                    M.parse_scale(a["scale"])
                    # keep the middle of the view where it is
                    V0 = A.Ctx(session, tab, sheet).view(v["id"])
                    bb = M.view_bbox(v, V0["g"])
                    mid = V0["pos"] + V0["scale"] * _bbox_center(bb) if bb else V0["pos"]
                    v["scale"] = a["scale"]
                    s1 = M.view_scale(tab, sheet, v)
                    if bb:
                        p = mid - s1 * _bbox_center(bb)
                        v["pos"] = [round(float(p[0]), 4), round(float(p[1]), 4)]
            if kind == "base":
                if a.get("orient"):
                    M.orient_frame(a["orient"])
                    v["orient"] = a["orient"]
                if a.get("source"):
                    v["source"] = _default_source(session, {"source": a["source"]})
                if "config" in a:
                    if a["config"]:
                        v["source"]["config"] = a["config"]
                    else:
                        v["source"].pop("config", None)
            if a.get("letter") and kind in ("section", "detail"):
                v["letter"] = str(a["letter"])[:3]
            if kind == "section":
                if a.get("line"):
                    v["line"] = {"a": [float(x) for x in a["line"]["a"]], "b": [float(x) for x in a["line"]["b"]]}
                    M.section_dir(v)
                if a.get("flip"):
                    v["side"] = -1 if v.get("side", 1) >= 0 else 1
                if a.get("side") is not None:
                    v["side"] = 1 if float(a["side"]) >= 0 else -1
            if kind == "detail" and a.get("circle"):
                c = a["circle"]
                v["circle"] = {"c": [float(c["c"][0]), float(c["c"][1])], "r": max(float(c["r"]), 1e-3)}
            if a.get("delta") is not None:
                d = np.array(a["delta"], float)
                if kind in ("base", "detail"):
                    v["pos"] = [round(float(v["pos"][0] + d[0]), 4), round(float(v["pos"][1] + d[1]), 4)]
                else:
                    v["offset"] = round(max(float(v.get("offset", 0.0)) + float(d @ M.view_dir(v)), 1.0), 4)
            if a.get("pos") is not None and kind in ("base", "detail"):
                v["pos"] = [float(a["pos"][0]), float(a["pos"][1])]
            if a.get("offset") is not None and kind in ("projected", "section"):
                v["offset"] = max(float(a["offset"]), 1.0)
            M.view_frame(tab, sheet, v)
        except Exception:
            _restore(session, tab, saved, a)
            raise
    elif name == "dwg_delete":
        ids = a.get("ids") or ([a["id"]] if a.get("id") else [])
        if not ids:
            raise DocError("nothing to delete")
        _begin(session, a)
        _delete(tab, ids)
    elif name == "dwg_add_item":
        spec = a.get("item") or {k: v for k, v in a.items() if k not in ("tab", "live", "sheet")}
        sheet = M.find_view(tab, spec["view"])[0] if spec.get("view") else M.sheet_of(tab, a.get("sheet"))
        ctx = A.Ctx(session, tab, sheet)
        item = build_item(ctx, spec)
        m = A.measure(ctx, item)
        if m.get("status") == "error":
            raise DocError(m.get("message") or "that cannot be dimensioned")
        _begin(session, a)
        item = {"id": M.new_id(tab, "d"), **item}
        sheet["items"].append(item)
        out["id"] = item["id"]
        out["value"] = m.get("value")
        out["text"] = m.get("text")
        if item["type"] == "bom" and spec.get("balloons", True):
            V = ctx.view(item["view"])
            rows = T.bom_rows(ctx, V)
            box = R.view_box(V["view"], V)
            ids = []
            for n, r in enumerate(rows):
                tip = T.item_point(V, r["keys"][0])
                if tip is None:
                    continue
                at = np.array([box[0] + (n + 0.5) * (box[2] - box[0]) / max(len(rows), 1), box[3] + 14.0])
                b = {"id": M.new_id(tab, "d"), "type": "balloon", "view": item["view"], "key": r["keys"][0], "bom": item["id"],
                     "pos": [round(float(c), 5) for c in ctx.to_view(V, at)]}
                sheet["items"].append(b)
                ids.append(b["id"])
            out["balloons"] = ids
    elif name == "dwg_update_item":
        sheet, it = M.find_item(tab, a.get("id") or "")
        ctx = A.Ctx(session, tab, sheet)
        new = dict(it)
        for k in ("text", "precision", "tol", "prefix", "suffix", "h"):
            if k in a:
                if a[k] in (None, "") or (k == "tol" and not (a[k] or {}).get("type")):
                    new.pop(k, None)
                else:
                    new[k] = a[k]
        if a.get("mode") in ("h", "v", "a") and new.get("kind") == "linear":
            new["mode"] = a["mode"]
        if a.get("kind") in ("diameter", "radius") and new.get("kind") in ("diameter", "radius"):
            new["kind"] = a["kind"]
        if a.get("pos") is not None:
            new["pos"] = [round(float(a["pos"][0]), 5), round(float(a["pos"][1]), 5)]
        elif a.get("at") is not None:
            V = ctx.view(new["view"]) if new.get("view") and new.get("type") not in ("bom", "holetable") else None
            p = ctx.to_view(V, a["at"]) if V else a["at"]
            new["pos"] = [round(float(p[0]), 5), round(float(p[1]), 5)]
        m = A.measure(ctx, new)
        if m.get("status") == "error" and A.measure(ctx, it).get("status") != "error":
            raise DocError(m.get("message") or "that change does not work")
        _begin(session, a)
        it.clear()
        it.update(new)
        out["value"], out["text"] = m.get("value"), m.get("text")
    elif name == "dwg_set_props":
        _begin(session, a)
        pr = tab.setdefault("props", {})
        known = {k for k, _ in S.FIELDS}
        for k, v in (a.get("props") or {}).items():
            if k not in known:
                raise DocError(f"unknown title block field '{k}'")
            if v in (None, ""):
                pr.pop(k, None)
            else:
                pr[k] = str(v)
    elif name == "dwg_set_options":
        _begin(session, a)
        if a.get("projection"):
            if a["projection"] not in ("third", "first"):
                raise DocError("projection is 'third' or 'first'")
            tab["projection"] = a["projection"]
        st = tab.setdefault("style", {})
        for k, lo, hi in (("precision", 0, 6), ("text_h", 1.5, 10.0), ("arrow", 1.0, 8.0)):
            if k in (a.get("style") or {}):
                v = a["style"][k]
                if v in (None, ""):
                    st.pop(k, None)
                else:
                    v = int(v) if k == "precision" else float(v)
                    if not lo <= v <= hi:
                        raise DocError(f"{k} is between {lo} and {hi}")
                    st[k] = v
    elif name == "dwg_auto_centers":
        sheet, v = M.find_view(tab, a.get("view") or a.get("id") or "")
        ctx = A.Ctx(session, tab, sheet)
        V = ctx.view(v["id"])
        sn = V["g"]["snap"]
        have = set()
        for it in sheet["items"]:
            if it.get("view") == v["id"] and it.get("type") in ("cmark", "cline") and (it.get("a") or {}).get("uv"):
                have.add((it["type"], round(it["a"]["uv"][0], 3), round(it["a"]["uv"][1], 3)))
        best = {}
        for c in sn["circles"]:
            if not c[5]:
                continue
            k = (round(c[0], 3), round(c[1], 3))
            if k not in best or c[2] > best[k][2]:
                best[k] = c
        axes = {}
        for ln in sn["axes"]:
            k = (round((ln[0] + ln[2]) / 2, 3), round((ln[1] + ln[3]) / 2, 3))
            ln_len = math.hypot(ln[2] - ln[0], ln[3] - ln[1])
            dirk = round(abs(math.atan2(ln[3] - ln[1], ln[2] - ln[0])) % math.pi, 4)
            # one centreline per axis: the longest cylinder on it
            kk = (dirk, round(-ln[0] * math.sin(dirk) + ln[1] * math.cos(dirk), 3))
            if kk not in axes or ln_len > axes[kk][0]:
                axes[kk] = (ln_len, ln, k)
        _begin(session, a)
        ids = []
        for k, c in best.items():
            if ("cmark", k[0], k[1]) in have:
                continue
            it = {"id": M.new_id(tab, "d"), "type": "cmark", "view": v["id"], "a": A.make_anchor(ctx, v["id"], {"key": c[3], "kind": "edge", "index": c[4], "at": "circle"})}
            sheet["items"].append(it)
            ids.append(it["id"])
        for _len, ln, k in axes.values():
            if ("cline", k[0], k[1]) in have:
                continue
            it = {"id": M.new_id(tab, "d"), "type": "cline", "view": v["id"], "a": A.make_anchor(ctx, v["id"], {"key": ln[4], "kind": "face", "index": ln[5], "at": "axis"})}
            sheet["items"].append(it)
            ids.append(it["id"])
        out["ids"] = ids
    else:
        raise DocError(f"unknown drawing operation '{name}'")
    doc._changed()
    return out


def _restore(session, tab: dict, saved: dict, a: dict):
    """Undo a half-done change (an operation that failed after it started editing the tab)."""
    tab.clear()
    tab.update(saved)
    if not a.get("live") and session.doc.undo_stack:
        session.doc.undo_stack.pop()


# --------------------------------------------------------------------------- live requests (no document change)
def _tab(session, req: dict) -> dict:
    tab = session.doc.tab(req["tab"]) if req.get("tab") else session.doc.active_tab()
    if tab is None or tab.get("type") != "drawing":
        raise DocError("open a Drawing tab first")
    _normalise(tab)
    return tab


def sources(session) -> dict:
    """What a view can show: the Part Studios (with parts and configurations) and the Assemblies of the document."""
    from ..assembly import model as AM
    doc = session.doc
    studios, assemblies = [], []
    for t in doc.tabs:
        if t["type"] == "partstudio":
            parts, err = [], ""
            try:
                st = session.studio_state(t["id"])
                for b in st.bodies.values():
                    pr = AM.source_props(session, {"tab": t["id"], "body": b.id})
                    parts.append({"body": b.id, "name": pr.get("name") or b.name or b.id, "color": pr.get("color")})
            except Exception as e:  # noqa: BLE001
                err = str(e)
            row = {"tab": t["id"], "name": t["name"], "parts": parts, "error": err, "configs": [], "active_config": None}
            try:
                c = doc.configs(t["id"])
                if len(c.get("rows", [])) > 1:
                    row["configs"] = [{"id": r["id"], "name": r["name"]} for r in c["rows"]]
                    row["active_config"] = c.get("active")
            except Exception:  # noqa: BLE001
                pass
            studios.append(row)
        elif t["type"] == "assembly":
            assemblies.append({"tab": t["id"], "name": t["name"], "count": len(t.get("instances", []))})
    return {"studios": studios, "assemblies": assemblies, "current": doc.data.get("studio")}


def live(session, req: dict) -> dict:
    """Things the UI needs often or that do not change the document.

    {"action": "geometry", "view"}                   curves of a view in view coordinates + snap geometry
    {"action": "preview", "item": spec}              lay out an annotation that does not exist yet (same spec as dwg_add_item)
    {"action": "preview", "id", "at" | "pos"}        lay out a stored annotation somewhere else (dragging)
    {"action": "sources"}                            Part Studios / Assemblies a view can show
    {"action": "export", "format": pdf | svg | dxf, "sheet"?, "path"?, "scale"?, "download"?}
    {"action": "svg", "sheet"?}                      the sheet as SVG text (printing)
    {"action": "holes", "view"}                      the holes of a view seen face on
    """
    act = req.get("action")
    with session.lock:
        if act == "sources":
            return sources(session)
        tab = _tab(session, req)
        if act == "geometry":
            sheet, v = M.find_view(tab, req.get("view") or "")
            ctx = A.Ctx(session, tab, sheet)
            V = ctx.view(v["id"])
            return {"view": v["id"], "rev": R.view_rev(v, V), "curves": M.display_curves(v, V["g"]), "hatch": R.view_hatch(V),
                    "snap": V["g"]["snap"], "clip": V["g"].get("clip"), "status": V["g"]["status"]}
        if act == "preview":
            if req.get("id"):
                sheet, it = M.find_item(tab, req["id"])
                ctx = A.Ctx(session, tab, sheet)
                item = dict(it)
                if req.get("pos") is not None:
                    item["pos"] = req["pos"]
                elif req.get("at") is not None:
                    V = ctx.view(item["view"]) if item.get("view") and item.get("type") not in ("bom", "holetable") else None
                    p = ctx.to_view(V, req["at"]) if V else req["at"]
                    item["pos"] = [float(p[0]), float(p[1])]
                for k in ("mode", "text", "tol", "precision"):
                    if k in req:
                        item[k] = req[k]
            else:
                spec = req.get("item") or {}
                sheet = M.find_view(tab, spec["view"])[0] if spec.get("view") else M.sheet_of(tab, req.get("sheet"))
                ctx = A.Ctx(session, tab, sheet)
                try:
                    item = build_item(ctx, spec)
                except DocError as e:
                    return {"prims": [], "status": "error", "message": str(e), "seq": req.get("seq")}
            m = A.measure(ctx, item)
            return {"prims": m.get("prims", []), "status": m.get("status"), "message": m.get("message", ""), "value": m.get("value"),
                    "text": m.get("text"), "kind": item.get("kind"), "mode": item.get("mode"), "seq": req.get("seq")}
        if act == "export":
            path = X.export(session, tab, req.get("format", "pdf"), req.get("sheet"), req.get("path"), req.get("scale"), req.get("frame", True))
            if req.get("download"):
                return {"_file": path}
            return {"path": path}
        if act == "svg":
            sheet = M.sheet_of(tab, req.get("sheet"))
            w, h = M.sheet_dims(sheet)
            return {"svg": X.to_svg(R.sheet_prims(session, tab, sheet), w, h, tab.get("name", "")), "w": w, "h": h}
        if act == "holes":
            sheet, v = M.find_view(tab, req.get("view") or "")
            ctx = A.Ctx(session, tab, sheet)
            return {"holes": T.view_holes(ctx, ctx.view(v["id"]))}
    raise DocError(f"unknown drawing action '{act}'")
