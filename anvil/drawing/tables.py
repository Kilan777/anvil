"""Tables on a sheet: the parts list (BOM) of a view with its balloons, and the hole table of a view.

    {"type": "bom", "view", "pos": [x, y]}                   pos: top left corner, sheet coordinates
    {"type": "balloon", "view", "key": item key, "pos": [u, v]}     item number of the part, in view coordinates
    {"type": "holetable", "view", "pos": [x, y]}             holes seen face on: tag, position from the view origin, size
"""
from __future__ import annotations

import math

import numpy as np

from ..document import DocError
from ..geom import bbox as shape_bbox
from . import holes as H
from . import model as M
from . import prims as P

ROW_H, TEXT_H = 6.0, 2.5


def bom_rows(ctx, V: dict) -> list:
    """[{"item": 1, "name", "qty", "material", "keys": [item keys]}] of the parts a view shows, in order of appearance."""
    from ..assembly import model as AM
    from ..fea_bridge import material
    rows, by = [], {}
    for it in V["g"]["items"]:
        k = (it.src.get("doc"), it.src.get("tab"), it.src.get("body")) if V["g"]["items"] and it.T is not None else ("", "", it.key)
        r = by.get(k)
        if r is None:
            name = it.name
            if it.T is not None:                       # an instance: the part's own name, not "Part <2>"
                name = AM.source_props(ctx.session, it.src).get("name") or it.body.name or it.name
            mat = it.material
            r = by[k] = {"item": len(rows) + 1, "name": name, "qty": 0, "material": ((material(mat) or {}).get("label") or mat) if mat else "", "keys": []}
            rows.append(r)
        r["qty"] += 1
        r["keys"].append(it.key)
    return rows


def _table(x, y, cols: list, header: list, rows: list) -> list:
    """A grid with its top left corner at (x, y): cols = widths, rows = lists of strings.  Text is fitted to its cell."""
    out = []
    n = len(rows) + 1
    w = sum(cols)
    out.append(P.rect(x, y - n * ROW_H, x + w, y, "table"))
    out.append(P.line(x, y - ROW_H, x + w, y - ROW_H, "table"))
    for i in range(2, n):
        out.append(P.line(x, y - i * ROW_H, x + w, y - i * ROW_H, "frame"))
    cx = x
    for c in cols[:-1]:
        cx += c
        out.append(P.line(cx, y, cx, y - n * ROW_H, "frame"))
    for r, cells in enumerate([header] + rows):
        cx = x
        for c, s in zip(cols, cells):
            s = str(s)
            h = TEXT_H if r else TEXT_H * 0.88
            tw = P.text_width(s, h)
            if tw > c - 2.0:
                h = max(1.2, h * (c - 2.0) / tw)
            out.append(P.text(cx + c / 2, y - r * ROW_H - ROW_H / 2, s, h, "m", "m", 0.0, "text"))
            cx += c
    return out


def _fit(header: str, values: list, lo: float, hi: float) -> float:
    w = max([P.text_width(header, TEXT_H)] + [P.text_width(str(v), TEXT_H) for v in values]) + 4.0
    return max(lo, min(hi, w))


def item_point(V: dict, key: str):
    """Where a balloon points: the middle of the part's box, in view coordinates."""
    it = V["items"].get(key)
    if it is None:
        return None
    bb = shape_bbox(it.body.shape)
    if bb is None:
        return None
    c = (np.array(bb[0]) + np.array(bb[1])) / 2
    try:                                               # the middle of the box may be in a hole: then the nearest point of the part
        from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeVertex
        from OCP.BRepClass3d import BRepClass3d_SolidClassifier
        from OCP.BRepExtrema import BRepExtrema_DistShapeShape
        from OCP.gp import gp_Pnt
        from OCP.TopAbs import TopAbs_OUT
        if BRepClass3d_SolidClassifier(it.body.shape, gp_Pnt(*c), 1e-7).State() == TopAbs_OUT:
            d = BRepExtrema_DistShapeShape(BRepBuilderAPI_MakeVertex(gp_Pnt(*c)).Vertex(), it.body.shape)
            d.Perform()
            if d.IsDone() and d.NbSolution():
                q = d.PointOnShape2(1)
                c = np.array([q.X(), q.Y(), q.Z()])
    except Exception:  # noqa: BLE001
        pass
    c = M.to_world(it, c)
    x, y, _ = V["frame"]
    return np.array([float(c @ x), float(c @ y)])


def view_holes(ctx, V: dict) -> list:
    """Holes of a view seen face on: [{"tag", "u", "v", "r", "text", "key"}], grouped by size (A1, A2, B1 ...)."""
    x, y, z = V["frame"]
    found = []
    for it in V["g"]["items"]:
        for s in H.stacks(ctx.session, it):
            if abs(abs(float(M.dir_world(it, s["d"]) @ z)) - 1.0) > 1e-6:
                continue
            c = M.to_world(it, s["o"])
            found.append({"u": float(c @ x), "v": float(c @ y), "r": s["parts"][0]["r"], "sig": s["sig"],
                          "text": " / ".join(H.callout_lines(s, 1, ctx.fmt_len)), "key": it.key})
    groups = {}
    for hinfo in sorted(found, key=lambda q: (q["sig"][0][1], -q["v"], q["u"])):
        groups.setdefault(hinfo["sig"], []).append(hinfo)
    out = []
    for gi, (_sig, hs) in enumerate(groups.items()):
        letter = P_LETTERS[gi % len(P_LETTERS)]
        for n, hinfo in enumerate(hs):
            out.append({**hinfo, "tag": f"{letter}{n + 1}"})
    return out


P_LETTERS = "ABCDEFGHJKLMNPQRSTUVWXYZ"


def measure(ctx, item: dict) -> dict:
    t = item["type"]
    V = ctx.view(item["view"])
    pos = np.array(item.get("pos") or [0.0, 0.0], float)
    if t == "bom":
        rows = bom_rows(ctx, V)
        if not rows:
            raise DocError("the view has no parts")
        cols = [12.0, _fit("PART NAME", [r["name"] for r in rows], 40.0, 90.0), 12.0, _fit("MATERIAL", [r["material"] for r in rows], 28.0, 60.0)]
        pr = _table(pos[0], pos[1], cols, ["ITEM", "PART NAME", "QTY", "MATERIAL"], [[r["item"], r["name"], r["qty"], r["material"]] for r in rows])
        return {"prims": pr, "status": "ok", "grip": [float(pos[0]), float(pos[1])], "rows": rows,
                "box": [float(pos[0]), float(pos[1] - (len(rows) + 1) * ROW_H), float(pos[0] + sum(cols)), float(pos[1])]}
    if t == "balloon":
        rows = bom_rows(ctx, V)
        row = next((r for r in rows if item.get("key") in r["keys"]), None)
        tip_uv = item_point(V, item.get("key"))
        if row is None or tip_uv is None:
            raise DocError("the part this balloon points at is gone")
        T = ctx.to_sheet(V, pos)
        tip = ctx.to_sheet(V, tip_uv)
        R = 4.0
        d = T - tip
        L = float(np.linalg.norm(d))
        pr = [P.circle(T[0], T[1], R, "dim"), P.text(T[0], T[1], str(row["item"]), 3.0, "m", "m", 0.0, "dim")]
        if L > R + 1e-6:
            u = d / L
            e = T - u * R
            pr.append(P.line(tip[0], tip[1], e[0], e[1], "dim"))
            pr.append(P.circle(tip[0], tip[1], 0.45, "dot"))
        return {"prims": pr, "status": "ok", "grip": [float(T[0]), float(T[1])], "text": str(row["item"])}
    if t == "holetable":
        hs = view_holes(ctx, V)
        if not hs:
            raise DocError("no holes are seen face on in this view")
        rows = [[hinfo["tag"], ctx.fmt_len(hinfo["u"]), ctx.fmt_len(hinfo["v"]), hinfo["text"]] for hinfo in hs]
        cols = [12.0, _fit("X", [r[1] for r in rows], 16.0, 30.0), _fit("Y", [r[2] for r in rows], 16.0, 30.0), _fit("SIZE", [r[3] for r in rows], 30.0, 90.0)]
        pr = _table(pos[0], pos[1], cols, ["TAG", "X", "Y", "SIZE"], rows)
        s = V["scale"]
        for hinfo in hs:                                # the tags next to the holes
            c = ctx.to_sheet(V, [hinfo["u"], hinfo["v"]])
            off = hinfo["r"] * s * math.sqrt(0.5) + 1.2
            pr.append(P.text(c[0] + off, c[1] + off, hinfo["tag"], 2.5, "s", "b", 0.0, "dim"))
        return {"prims": pr, "status": "ok", "grip": [float(pos[0]), float(pos[1])], "rows": rows, "holes": hs,
                "box": [float(pos[0]), float(pos[1] - (len(rows) + 1) * ROW_H), float(pos[0] + sum(cols)), float(pos[1])]}
    raise DocError(f"unknown table '{t}'")
