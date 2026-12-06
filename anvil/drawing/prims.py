"""The display list a drawing is made of: plain primitives in sheet millimetres (origin bottom left, y up).

    {"k": "line",    "p": [x1, y1, x2, y2]}
    {"k": "circle",  "p": [cx, cy, r]}
    {"k": "arc",     "p": [cx, cy, r, a0, a1]}                    degrees, counter-clockwise, a1 > a0
    {"k": "ellipse", "p": [cx, cy, rx, ry, rot, t0, t1]}          degrees
    {"k": "poly",    "p": [x, y, x, y, ...], "closed"?: true}
    {"k": "fill",    "p": [x, y, ...]}                            filled polygon (arrow heads)
    {"k": "text",    "p": [x, y], "s": "…", "h": cap height, "a": "s" | "m" | "e", "rot": degrees}     (x, y) is on the baseline

every one with "l": the layer (LAYERS: line weight and dash pattern).  The UI, the PDF, the SVG and the DXF are all
written from this list, so they agree.
"""
from __future__ import annotations

import math

LAYERS = {            # w: line weight in mm on paper; dash: pattern in mm
    "visible": {"w": 0.35},
    "hidden": {"w": 0.18, "dash": [2.4, 1.2]},
    "tangent": {"w": 0.13},
    "center": {"w": 0.18},
    "centerline": {"w": 0.18, "dash": [8.0, 1.5, 1.5, 1.5]},
    "dim": {"w": 0.18},
    "text": {"w": 0.18},
    "hatch": {"w": 0.13},
    "section": {"w": 0.25, "dash": [10.0, 2.0, 2.0, 2.0]},
    "section_end": {"w": 0.7},
    "detail": {"w": 0.25},
    "border": {"w": 0.5},
    "frame": {"w": 0.25},
    "table": {"w": 0.25},
    "caption": {"w": 0.18},
    "dot": {"w": 0.18, "fill": True},
    "missing": {"w": 0.25, "dash": [2.0, 2.0], "color": "#c62828"},
    "centerline_fine": {"w": 0.13, "dash": [3.0, 0.8, 0.6, 0.8]},
}
CAP = 0.72            # cap height / font size of Helvetica

# Helvetica advance widths (per 1000 units of font size), ASCII 32..126, then the Latin-1 characters drawings use
_W = [278, 278, 355, 556, 556, 889, 667, 191, 333, 333, 389, 584, 278, 333, 278, 278, 556, 556, 556, 556, 556, 556, 556, 556, 556, 556,
      278, 278, 584, 584, 584, 556, 1015, 667, 667, 722, 722, 667, 611, 778, 722, 278, 500, 667, 556, 833, 722, 778, 667, 778, 722,
      667, 611, 722, 667, 944, 667, 667, 611, 278, 278, 278, 469, 556, 333, 556, 556, 500, 556, 556, 278, 556, 556, 222, 222, 500,
      222, 833, 556, 556, 556, 556, 333, 500, 278, 556, 500, 722, 500, 500, 500, 334, 260, 334, 584]
_WX = {"°": 400, "±": 584, "Ø": 778, "ø": 611, "×": 584, "µ": 556, "²": 333, "³": 333, "·": 278, "½": 834, "¼": 834, "¾": 834,
       "é": 556, "è": 556, "ü": 556, "ö": 556, "ä": 556, "É": 667, "Ü": 722, "Ö": 778, "Ä": 667, "ß": 611, "ç": 500, "ñ": 556}


def text_width(s: str, h: float) -> float:
    """Width in mm of a string set in Helvetica with cap height h."""
    n = 0
    for ch in s:
        o = ord(ch)
        n += _W[o - 32] if 32 <= o <= 126 else _WX.get(ch, 556)
    return n / 1000.0 * h / CAP


def line(x1, y1, x2, y2, layer="dim"):
    return {"k": "line", "p": [float(x1), float(y1), float(x2), float(y2)], "l": layer}


def circle(cx, cy, r, layer="dim"):
    return {"k": "circle", "p": [float(cx), float(cy), float(r)], "l": layer}


def arc(cx, cy, r, a0, a1, layer="dim"):
    return {"k": "arc", "p": [float(cx), float(cy), float(r), float(a0), float(a1)], "l": layer}


def poly(pts, layer="dim", closed=False):
    p = {"k": "poly", "p": [float(v) for v in pts], "l": layer}
    if closed:
        p["closed"] = True
    return p


def rect(x0, y0, x1, y1, layer="frame"):
    return poly([x0, y0, x1, y0, x1, y1, x0, y1], layer, True)


def fill(pts, layer="dim"):
    return {"k": "fill", "p": [float(v) for v in pts], "l": layer}


def text(x, y, s, h=3.5, anchor="m", va="b", rot=0.0, layer="text"):
    """A line of text.  anchor: s(tart) / m(iddle) / e(nd) along the text; va: b(aseline) / m(iddle) / t(op) of the capitals
    at (x, y).  The primitive that comes out is always anchored on its baseline."""
    d = {"b": 0.0, "m": -h / 2, "t": -h}[va]
    if d:
        r = math.radians(rot)
        x, y = x - d * math.sin(r), y + d * math.cos(r)
    return {"k": "text", "p": [float(x), float(y)], "s": str(s), "h": float(h), "a": anchor, "rot": float(rot), "l": layer}


def arrow(tip, direction, size=3.0, layer="dim"):
    """A filled arrow head with its tip at tip, pointing along direction."""
    dx, dy = direction
    n = math.hypot(dx, dy) or 1.0
    dx, dy = dx / n, dy / n
    bx, by = tip[0] - dx * size, tip[1] - dy * size
    w = size / 6.0
    return fill([tip[0], tip[1], bx - dy * w, by + dx * w, bx + dy * w, by - dx * w], layer)


def from_curve(c, pos, s, layer):
    """A view curve (project.py list, view coordinates) as a sheet primitive."""
    k = c[0]
    ox, oy = pos
    if k == "L":
        return line(ox + s * c[1], oy + s * c[2], ox + s * c[3], oy + s * c[4], layer)
    if k == "C":
        return circle(ox + s * c[1], oy + s * c[2], s * c[3], layer)
    if k == "A":
        return arc(ox + s * c[1], oy + s * c[2], s * c[3], c[4], c[5], layer)
    if k == "E":
        return {"k": "ellipse", "p": [ox + s * c[1], oy + s * c[2], s * c[3], s * c[4], c[5], c[6], c[7]], "l": layer}
    p = c[1]
    out = [0.0] * len(p)
    out[0::2] = [ox + s * v for v in p[0::2]]
    out[1::2] = [oy + s * v for v in p[1::2]]
    return {"k": "poly", "p": out, "l": layer}


def bounds(prims: list):
    """(x0, y0, x1, y1) of a list of primitives (text by its anchor and width)."""
    xs, ys = [], []
    for p in prims:
        k, q = p["k"], p["p"]
        if k in ("line", "poly", "fill"):
            xs += q[0::2]
            ys += q[1::2]
        elif k in ("circle", "arc"):
            xs += [q[0] - q[2], q[0] + q[2]]
            ys += [q[1] - q[2], q[1] + q[2]]
        elif k == "ellipse":
            m = max(q[2], q[3])
            xs += [q[0] - m, q[0] + m]
            ys += [q[1] - m, q[1] + m]
        elif k == "text":
            w = text_width(p["s"], p["h"])
            r = math.radians(p.get("rot", 0.0))
            x0 = q[0] - {"s": 0.0, "m": w / 2, "e": w}[p.get("a", "s")] * math.cos(r)
            y0 = q[1] - {"s": 0.0, "m": w / 2, "e": w}[p.get("a", "s")] * math.sin(r)
            for dx, dy in ((0, 0), (w, 0), (0, p["h"]), (w, p["h"])):
                xs.append(x0 + dx * math.cos(r) - dy * math.sin(r))
                ys.append(y0 + dx * math.sin(r) + dy * math.cos(r))
    if not xs:
        return None
    return min(xs), min(ys), max(xs), max(ys)
