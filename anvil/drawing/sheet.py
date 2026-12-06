"""The sheet itself: border with zones, centring marks, title block, projection symbol.

Title block fields (tab["props"] holds what the user typed; an empty or missing field is filled in from the document):

    title        document name                         number      drawing number
    revision     "A"                                   material    material of the part(s) of the first view
    mass         mass of those parts (needs materials) scale       the sheet scale
    units        document unit                         date        day the drawing was made
    drawn_by     the user's login name                 checked_by, company, tolerance: empty
    config       configuration of the Part Studio shown (when it has more than one)
"""
from __future__ import annotations

import getpass

from . import model as M
from . import prims as P

FIELDS = [("title", "Title"), ("number", "Drawing number"), ("revision", "Revision"), ("material", "Material"), ("mass", "Mass"),
          ("scale", "Scale"), ("units", "Units"), ("date", "Date"), ("drawn_by", "Drawn by"), ("checked_by", "Checked by"),
          ("config", "Configuration"), ("tolerance", "General tolerance"), ("company", "Company")]
MARGIN = {"left": 20.0, "right": 10.0, "top": 10.0, "bottom": 10.0}        # ISO 5457: filing margin on the left
TB_W, TB_ROWS = 180.0, (8.0, 8.0, 11.0, 11.0)                               # title block width, row heights from the top


def frame_rect(sheet: dict) -> tuple:
    w, h = M.sheet_dims(sheet)
    ml = MARGIN["left"] if w >= 250 else 10.0
    return ml, MARGIN["bottom"], w - MARGIN["right"], h - MARGIN["top"]


def title_rect(sheet: dict) -> tuple:
    x0, y0, x1, _y1 = frame_rect(sheet)
    tw = min(TB_W, x1 - x0)
    return x1 - tw, y0, x1, y0 + sum(TB_ROWS)


def _first_base(sheet: dict):
    return next((v for v in sheet.get("views", []) if v.get("kind", "base") == "base"), None)


def _mass_text(kg: float) -> str:
    if kg >= 1.0:
        return f"{kg:.3g} kg" if kg < 100 else f"{kg:.0f} kg"
    g = kg * 1000.0
    return f"{g:.3g} g" if g < 100 else f"{g:.0f} g"


def auto_props(session, tab: dict, sheet: dict) -> dict:
    doc = session.doc
    out = {"title": doc.data.get("name", ""), "number": "", "revision": "A", "material": "", "mass": "",
           "scale": M.scale_text(M.parse_scale(sheet.get("scale"), 1.0)), "units": doc.data.get("units", "mm"),
           "date": tab.get("created", ""), "checked_by": "", "config": "", "tolerance": "", "company": ""}
    try:
        out["drawn_by"] = getpass.getuser()
    except Exception:  # noqa: BLE001
        out["drawn_by"] = ""
    base = None
    for s in [sheet] + [x for x in tab.get("sheets", []) if x is not sheet]:
        base = _first_base(s)
        if base is not None:
            break
    if base is None:
        return out
    src = base.get("source") or {}
    try:
        items, _status, _msg = M.source_items(session, src)
    except Exception:  # noqa: BLE001
        items = []
    if items:
        from ..fea_bridge import material
        from ..geom import mass_props
        mats = {it.material for it in items}
        if len(mats) == 1 and None not in mats:
            name = next(iter(mats))
            out["material"] = (material(name) or {}).get("label") or name
        elif len(items) > 1 and any(mats - {None}):
            out["material"] = "See parts list" if src.get("type") == "assembly" else "Various"
        cache = M._cache(session)["mass"]
        total, complete = 0.0, True
        for it in items:
            dens = (material(it.material) or {}).get("density") if it.material else None
            if not dens:
                complete = False
                break
            key = (it.rev, dens)
            kg = cache.get(key)
            if kg is None:
                kg = M._put(cache, key, mass_props(it.body.shape, dens).get("mass_kg", 0.0), 2000)
            total += kg
        if complete and total > 0:
            out["mass"] = _mass_text(total)
    if src.get("type", "studio") == "studio" and not src.get("doc"):
        try:
            c = doc.configs(src.get("tab"))
            if len(c.get("rows", [])) > 1:
                rid = src.get("config") or c.get("active")
                row = next((r for r in c["rows"] if rid in (r["id"], r["name"])), None)
                out["config"] = row["name"] if row else ""
        except Exception:  # noqa: BLE001  (an older document layout, or the tab is gone)
            pass
    return out


def props(session, tab: dict, sheet: dict) -> dict:
    """{field: {"value", "auto": value the document gives, "set": the user typed one}}"""
    auto = auto_props(session, tab, sheet)
    user = tab.get("props") or {}
    return {k: {"value": user[k] if user.get(k) not in (None, "") else auto.get(k, ""), "auto": auto.get(k, ""),
                "set": user.get(k) not in (None, "")} for k, _ in FIELDS}


def _zones(lo: float, hi: float, step=50.0) -> list:
    """Division points of a border side: fields of `step` counted from the middle outward."""
    mid = (lo + hi) / 2
    pts = [mid]
    k = 1
    while mid + k * step < hi - 1e-6:
        pts += [mid - k * step, mid + k * step]
        k += 1
    return sorted([lo] + pts + [hi])


_LETTERS = "ABCDEFGHJKLMNPQRSTUVWXYZ"          # no I, no O


def border_prims(sheet: dict) -> list:
    w, h = M.sheet_dims(sheet)
    x0, y0, x1, y1 = frame_rect(sheet)
    out = [P.rect(x0, y0, x1, y1, "border")]
    band = 5.0
    # zones: numbers along the top and bottom, letters down the sides (from the top)
    xs, ys = _zones(x0, x1), _zones(y0, y1)
    for i in range(len(xs) - 1):
        cx = (xs[i] + xs[i + 1]) / 2
        if xs[i + 1] - xs[i] < 6:
            continue
        for yy in (y0 - band / 2, y1 + band / 2):
            out.append(P.text(cx, yy, str(i + 1), 2.2, "m", "m", 0.0, "text"))
    n = len(ys) - 1
    for j in range(n):
        cy = (ys[j] + ys[j + 1]) / 2
        if ys[j + 1] - ys[j] < 6:
            continue
        letter = _LETTERS[(n - 1 - j) % len(_LETTERS)]
        for xx in (x0 - band / 2, x1 + band / 2):
            out.append(P.text(xx, cy, letter, 2.2, "m", "m", 0.0, "text"))
    for x in xs[1:-1]:
        if abs(x - (x0 + x1) / 2) < 1e-6:
            continue
        out.append(P.line(x, y0, x, y0 - 3.0, "frame"))
        out.append(P.line(x, y1, x, y1 + 3.0, "frame"))
    for y in ys[1:-1]:
        if abs(y - (y0 + y1) / 2) < 1e-6:
            continue
        out.append(P.line(x0, y, x0 - 3.0, y, "frame"))
        out.append(P.line(x1, y, x1 + 3.0, y, "frame"))
    # centring marks
    mx, my = (x0 + x1) / 2, (y0 + y1) / 2
    out += [P.line(mx, y0 - band, mx, y0 + 5.0, "border"), P.line(mx, y1 + band, mx, y1 - 5.0, "border"),
            P.line(x0 - band, my, x0 + 5.0, my, "border"), P.line(x1 + band, my, x1 - 5.0, my, "border")]
    return out


def projection_symbol(cx: float, cy: float, third=True, size=1.0) -> list:
    """The truncated cone symbol: circles and trapezoid, 'size' scales the 12 x 6 mm figure."""
    R, r, L = 3.0 * size, 1.5 * size, 6.0 * size
    gap = 2.2 * size
    total = 2 * R + gap + L
    left = cx - total / 2
    out = []
    if third:           # the end view (circles) on the left, the cone on the right with its small end toward the circles
        ccx, tx0 = left + R, left + 2 * R + gap
        small_left = True
    else:               # first angle: the cone on the left (small end left), the circles on the right
        tx0, ccx = left, left + L + gap + R
        small_left = True
    out += [P.circle(ccx, cy, R, "frame"), P.circle(ccx, cy, r, "frame")]
    a, b = (r, R) if small_left else (R, r)
    out.append(P.poly([tx0, cy - a, tx0 + L, cy - b, tx0 + L, cy + b, tx0, cy + a], "frame", True))
    out.append(P.line(tx0 - 1.2 * size, cy, tx0 + L + 1.2 * size, cy, "centerline_fine"))
    out += [P.line(ccx - R - 1.0 * size, cy, ccx + R + 1.0 * size, cy, "centerline_fine"), P.line(ccx, cy - R - 1.0 * size, ccx, cy + R + 1.0 * size, "centerline_fine")]
    return out


def _cell(out: list, x0, y0, x1, y1, caption: str, value: str, h=2.8, bold_h=None):
    out.append(P.rect(x0, y0, x1, y1, "frame"))
    out.append(P.text(x0 + 1.0, y1 - 0.9, caption.upper(), 1.5, "s", "t", 0.0, "caption"))
    if value:
        hh = bold_h or h
        avail = (x1 - x0) - 2.4
        w = P.text_width(value, hh)
        if w > avail:
            hh = max(1.4, hh * avail / w)
        room = (y1 - y0) - 3.0
        out.append(P.text(x0 + 1.2, y0 + max(0.9, (room - hh) / 2 + 0.6), value, hh, "s", "b", 0.0, "text"))


def title_block_prims(session, tab: dict, sheet: dict, index: int, count: int) -> list:
    pr = props(session, tab, sheet)
    v = {k: d["value"] for k, d in pr.items()}
    x0, y0, x1, y1 = title_rect(sheet)
    k = (x1 - x0) / TB_W
    hA, hB, hC, hD = TB_ROWS
    out = []
    yD, yC, yB, yA = y0, y0 + hD, y0 + hD + hC, y0 + hD + hC + hB
    cols = [34.0, 30.0, 42.0, 28.0, 22.0, 24.0]
    xs = [x0]
    for c in cols:
        xs.append(xs[-1] + c * k)
    size = sheet.get("size", "A3")
    size = f"{M.sheet_dims(sheet)[0]:g} x {M.sheet_dims(sheet)[1]:g}" if size == "custom" else size
    rowA = [("Drawn by", v["drawn_by"]), ("Date", v["date"]), ("Material", v["material"]), ("Mass", v["mass"]), ("Units", v["units"])]
    rowB = [("Checked by", v["checked_by"]), ("Configuration", v["config"]), ("General tolerance", v["tolerance"]), ("Scale", v["scale"]),
            ("Sheet", f"{index + 1} / {count}")]
    for i, (cap, val) in enumerate(rowA):
        _cell(out, xs[i], yA, xs[i + 1], yA + hA, cap, val)
    for i, (cap, val) in enumerate(rowB):
        _cell(out, xs[i], yB, xs[i + 1], yB + hB, cap, val)
    # projection symbol, spanning the two rows
    out.append(P.rect(xs[5], yB, xs[6], yA + hA, "frame"))
    third = tab.get("projection", "third") != "first"
    out += projection_symbol((xs[5] + xs[6]) / 2, yB + (hA + hB) / 2, third, min(1.0, k) * 1.15)
    xc = x0 + 64.0 * k
    _cell(out, x0, yD, xc, yC + hC, "Company", v["company"], 4.0)
    _cell(out, xc, yC, x1, yC + hC, "Title", v["title"], 4.6)
    xn, xs_ = x1 - 40.0 * k, x1 - 22.0 * k
    _cell(out, xc, yD, xn, yD + hD, "Drawing number", v["number"], 4.6)
    _cell(out, xn, yD, xs_, yD + hD, "Size", size, 3.6)
    _cell(out, xs_, yD, x1, yD + hD, "Rev", v["revision"], 4.6)
    out.append(P.rect(x0, y0, x1, y1, "border"))
    return out


def frame_prims(session, tab: dict, sheet: dict) -> list:
    sheets = tab.get("sheets", [])
    idx = next((i for i, s in enumerate(sheets) if s is sheet or s.get("id") == sheet.get("id")), 0)
    return border_prims(sheet) + title_block_prims(session, tab, sheet, idx, max(len(sheets), 1))
