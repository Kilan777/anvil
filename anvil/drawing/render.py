"""Putting a sheet together: view geometry, hatching, view labels, section lines, detail circles, annotations.

sheet_prims() is the whole sheet as one display list (prims.py) in sheet millimetres: what the exporters write.
The UI gets the same things in pieces (snapshot in __init__.py): the frame, per view its decorations and (on request)
its curves in view coordinates, per annotation its primitives.
"""
from __future__ import annotations

import hashlib
import math

import numpy as np

from . import annot as A
from . import model as M
from . import prims as P
from . import sheet as S

HATCH_SPACING = 2.4          # mm on paper


def view_name(tab: dict, sheet: dict, view: dict) -> str:
    kind = view.get("kind", "base")
    if view.get("label"):
        return view["label"]
    if kind == "section":
        return f"Section {view.get('letter', 'A')}-{view.get('letter', 'A')}"
    if kind == "detail":
        return f"Detail {view.get('letter', 'A')}"
    if kind == "projected":
        try:
            f = M.view_frame(tab, sheet, view)
            for name in M.ORIENT:
                g = M.orient_frame(name)
                if all(np.allclose(a, b, atol=1e-9) for a, b in zip(f, g)):
                    return f"{M.ORIENT_NAMES[name]} view"
        except Exception:  # noqa: BLE001
            pass
        return "Projected view"
    return f"{M.ORIENT_NAMES.get(view.get('orient', 'front'), 'View')} view"


def view_rev(view: dict, V: dict) -> str:
    """Changes whenever what the view draws (in its own coordinates) changes."""
    blob = f"{V['g']['key']}|{V['scale']:.9g}|{int(bool(view.get('hidden')))}{int(view.get('tangent', True) is not False)}"
    return hashlib.sha1(blob.encode()).hexdigest()[:14]


def view_hatch(V: dict) -> list:
    """Hatch lines of a section view, in view coordinates: [[x1, y1, x2, y2], ...]."""
    out = []
    s = V["scale"]
    clip = V["g"].get("clip")
    for hz in V["g"].get("hatch", []):
        n = hz.get("n", 0)
        lines = M.hatch_lines(hz["loops"], HATCH_SPACING * (1.0 + 0.25 * ((n // 2) % 3)) / s, 45.0 if n % 2 == 0 else 135.0)
        if clip:
            lines = [list(c) for c in (M._clip_seg(*ln, *clip) for ln in lines) if c]
        out += lines
    return out


def view_curve_prims(view: dict, V: dict) -> list:
    out = []
    pos, s = V["pos"], V["scale"]
    dc = M.display_curves(view, V["g"])
    for layer in ("hidden", "tangent", "visible"):
        for c in dc.get(layer, []):
            out.append(P.from_curve(c, pos, s, layer))
    for ln in view_hatch(V):
        out.append(P.line(pos[0] + s * ln[0], pos[1] + s * ln[1], pos[0] + s * ln[2], pos[1] + s * ln[3], "hatch"))
    return out


def view_box(view: dict, V: dict):
    """The view's extent on the sheet: (x0, y0, x1, y1); a placeholder box when there is nothing to show."""
    bb = M.view_bbox(view, V["g"])
    pos, s = V["pos"], V["scale"]
    if not bb:
        return [float(pos[0] - 30), float(pos[1] - 20), float(pos[0] + 30), float(pos[1] + 20)]
    return [float(pos[0] + s * bb[0]), float(pos[1] + s * bb[1]), float(pos[0] + s * bb[2]), float(pos[1] + s * bb[3])]


def section_marks(ctx: A.Ctx, view: dict) -> list:
    """The cutting line of a section view, drawn on its parent: chain line, heavy ends, arrows along the direction of
    sight, letters."""
    parent = M.parent_view(ctx.sheet, view)
    if parent is None:
        return []
    PV = ctx.view(parent["id"])
    a, b = ctx.to_sheet(PV, view["line"]["a"]), ctx.to_sheet(PV, view["line"]["b"])
    L = float(np.linalg.norm(b - a))
    if L < 1e-6:
        return []
    u = (b - a) / L
    d = M.section_dir(view)
    third = ctx.tab.get("projection", "third") != "first"
    sight = -d if third else d                    # the viewer stands on the view's side (third angle) and looks back across the line
    out = [P.line(a[0], a[1], b[0], b[1], "section")]
    letter = view.get("letter", "A")
    for E, e in ((a, -u), (b, u)):
        k = E - e * min(6.0, L / 4)
        out.append(P.line(E[0], E[1], k[0], k[1], "section_end"))
        tip = E + sight * 9.0
        out.append(P.line(E[0], E[1], tip[0], tip[1], "section_end"))
        out.append(P.arrow(tip, sight, 4.0, "section_end"))
        c = E + e * 4.5 + sight * 4.5
        out.append(P.text(c[0], c[1], letter, 5.0, "m", "m", 0.0, "text"))
    return out


def detail_marks(ctx: A.Ctx, view: dict) -> list:
    parent = M.parent_view(ctx.sheet, view)
    if parent is None:
        return []
    PV = ctx.view(parent["id"])
    c = ctx.to_sheet(PV, view["circle"]["c"])
    r = float(view["circle"]["r"]) * PV["scale"]
    k = math.sqrt(0.5)
    return [P.circle(c[0], c[1], r, "detail"),
            P.text(c[0] + (r + 3.5) * k, c[1] + (r + 3.5) * k, view.get("letter", "A"), 5.0, "m", "m", 0.0, "text")]


def view_deco(ctx: A.Ctx, view: dict) -> list:
    """What belongs to a view besides its curves: its label, the border of a detail, a note when its source is gone."""
    V = ctx.view(view["id"])
    out = []
    kind = view.get("kind", "base")
    box = view_box(view, V)
    cx = (box[0] + box[2]) / 2
    g = V["g"]
    if g["status"] == "missing":
        out.append(P.poly([box[0], box[1], box[2], box[1], box[2], box[3], box[0], box[3]], "missing", True))
        out.append(P.line(box[0], box[1], box[2], box[3], "missing"))
        out.append(P.line(box[0], box[3], box[2], box[1], "missing"))
        msg = g.get("message") or "The source of this view is gone"
        h = 3.0
        w = P.text_width(msg, h)
        if w > 120:
            h *= 120 / w
        out.append(P.text(cx, box[1] - 5.0, msg, h, "m", "m", 0.0, "missing"))
        return out
    if kind == "detail":
        c = ctx.to_sheet(V, view["circle"]["c"])
        out.append(P.circle(c[0], c[1], float(view["circle"]["r"]) * V["scale"], "detail"))
    lines = []
    sheet_scale = M.parse_scale(ctx.sheet.get("scale"), 1.0)
    show = view.get("show_label")
    if kind == "section":
        lt = view.get("letter", "A")
        lines = [view.get("label") or f"SECTION {lt}-{lt}"]
    elif kind == "detail":
        lines = [view.get("label") or f"DETAIL {view.get('letter', 'A')}", f"SCALE {M.scale_text(V['scale'])}"]
    elif view.get("label"):
        lines = [view["label"]]
    elif show:
        lines = [view_name(ctx.tab, ctx.sheet, view).upper()]
    if kind in ("base", "section") and lines is not None and abs(V["scale"] - sheet_scale) > 1e-9 and (lines or kind == "base"):
        lines = lines + [f"SCALE {M.scale_text(V['scale'])}"]
    if show is False:
        lines = []
    y = box[1] - 7.0
    for i, s in enumerate(lines):
        h = 3.5 if i == 0 else 2.5
        out.append(P.text(cx, y, s, h, "m", "t", 0.0, "text"))
        y -= h + 2.0
    return out


def view_marks(ctx: A.Ctx, view: dict) -> list:
    """Marks a view leaves on its parent (cutting line, detail circle)."""
    kind = view.get("kind")
    try:
        if kind == "section":
            return section_marks(ctx, view)
        if kind == "detail":
            return detail_marks(ctx, view)
    except Exception:  # noqa: BLE001
        return []
    return []


def sheet_prims(session, tab: dict, sheet: dict, frame=True) -> list:
    """The whole sheet as one display list (sheet millimetres)."""
    ctx = A.Ctx(session, tab, sheet)
    out = S.frame_prims(session, tab, sheet) if frame else []
    for view in sheet.get("views", []):
        V = ctx.view(view["id"])
        if V["g"]["status"] != "missing":
            out += view_curve_prims(view, V)
        out += view_deco(ctx, view)
        out += view_marks(ctx, view)
    for it in sheet.get("items", []):
        out += A.measure(ctx, it).get("prims", [])
    return out
