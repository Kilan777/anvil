"""Drawing output: PDF (written directly, vector, real line weights), SVG and DXF, all from the same display list.

    to_svg(prims, w, h) -> str
    to_pdf([(prims, w, h), ...], title) -> bytes            one page per sheet, 1 mm on paper is 1 mm
    to_dxf(prims, path, scale)                              ezdxf; modelspace = sheet mm x scale (1 / sheet scale by
                                                            default, so views at the sheet scale are at true size)
    export(session, tab, fmt, ...) -> path
"""
from __future__ import annotations

import math
import os
import zlib

from ..document import DOCS_DIR, DocError
from . import model as M
from . import prims as P
from . import render as R

MM = 72.0 / 25.4            # PDF points per millimetre
FONT = "Helvetica, Arial, 'Liberation Sans', sans-serif"


def _n(v: float) -> str:
    s = f"{v:.4f}".rstrip("0").rstrip(".")
    return "0" if s in ("-0", "") else s


def _esc(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _by_layer(prims: list) -> dict:
    out = {}
    for p in prims:
        out.setdefault(p.get("l", "dim"), []).append(p)
    return out


# --------------------------------------------------------------------------- SVG
def svg_path(p: dict, H: float) -> str:
    """Path data of one line-like primitive in SVG coordinates (y down, sheet height H)."""
    k, q = p["k"], p["p"]
    if k == "line":
        return f"M{_n(q[0])} {_n(H - q[1])}L{_n(q[2])} {_n(H - q[3])}"
    if k in ("poly", "fill"):
        d = "M" + "L".join(f"{_n(q[i])} {_n(H - q[i + 1])}" for i in range(0, len(q), 2))
        return d + ("Z" if p.get("closed") or k == "fill" else "")
    if k == "circle":
        cx, cy, r = q
        return f"M{_n(cx - r)} {_n(H - cy)}A{_n(r)} {_n(r)} 0 1 0 {_n(cx + r)} {_n(H - cy)}A{_n(r)} {_n(r)} 0 1 0 {_n(cx - r)} {_n(H - cy)}Z"
    if k == "arc":
        cx, cy, r, a0, a1 = q
        x0, y0 = cx + r * math.cos(math.radians(a0)), cy + r * math.sin(math.radians(a0))
        x1, y1 = cx + r * math.cos(math.radians(a1)), cy + r * math.sin(math.radians(a1))
        return f"M{_n(x0)} {_n(H - y0)}A{_n(r)} {_n(r)} 0 {1 if a1 - a0 > 180 else 0} 0 {_n(x1)} {_n(H - y1)}"
    if k == "ellipse":
        cx, cy, rx, ry, rot, t0, t1 = q
        cr, sr = math.cos(math.radians(rot)), math.sin(math.radians(rot))

        def pt(t):
            x, y = rx * math.cos(math.radians(t)), ry * math.sin(math.radians(t))
            return cx + x * cr - y * sr, cy + x * sr + y * cr
        if t1 - t0 >= 360 - 1e-9:
            (xa, ya), (xb, yb) = pt(0), pt(180)
            return (f"M{_n(xa)} {_n(H - ya)}A{_n(rx)} {_n(ry)} {_n(-rot)} 1 0 {_n(xb)} {_n(H - yb)}"
                    f"A{_n(rx)} {_n(ry)} {_n(-rot)} 1 0 {_n(xa)} {_n(H - ya)}Z")
        (xa, ya), (xb, yb) = pt(t0), pt(t1)
        return f"M{_n(xa)} {_n(H - ya)}A{_n(rx)} {_n(ry)} {_n(-rot)} {1 if t1 - t0 > 180 else 0} 0 {_n(xb)} {_n(H - yb)}"
    return ""


def to_svg(prims: list, w: float, h: float, title="") -> str:
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{_n(w)}mm" height="{_n(h)}mm" viewBox="0 0 {_n(w)} {_n(h)}">']
    if title:
        out.append(f"<title>{_esc(title)}</title>")
    out.append(f'<rect width="{_n(w)}" height="{_n(h)}" fill="#fff"/>')
    for layer, items in _by_layer(prims).items():
        st = P.LAYERS.get(layer, P.LAYERS["dim"])
        col = st.get("color", "#000")
        lines = [p for p in items if p["k"] not in ("text", "fill") and not st.get("fill")]
        fills = [p for p in items if p["k"] == "fill" or (st.get("fill") and p["k"] != "text")]
        texts = [p for p in items if p["k"] == "text"]
        if lines:
            dash = f' stroke-dasharray="{" ".join(_n(v) for v in st["dash"])}"' if st.get("dash") else ""
            d = "".join(svg_path(p, h) for p in lines)
            out.append(f'<path class="{layer}" d="{d}" fill="none" stroke="{col}" stroke-width="{_n(st["w"])}" stroke-linecap="round" stroke-linejoin="round"{dash}/>')
        if fills:
            d = "".join(svg_path(p, h) for p in fills)
            out.append(f'<path class="{layer}" d="{d}" fill="{col}" stroke="none"/>')
        for p in texts:
            x, y = p["p"][0], h - p["p"][1]
            anchor = {"s": "start", "m": "middle", "e": "end"}[p.get("a", "s")]
            rot = f' transform="rotate({_n(-p["rot"])} {_n(x)} {_n(y)})"' if p.get("rot") else ""
            out.append(f'<text class="{layer}" x="{_n(x)}" y="{_n(y)}" font-family="{FONT}" font-size="{_n(p["h"] / P.CAP)}" text-anchor="{anchor}" fill="{col}"{rot}>{_esc(p["s"])}</text>')
    out.append("</svg>")
    return "\n".join(out)


# --------------------------------------------------------------------------- PDF
def _arc_beziers(cx, cy, rx, ry, rot, t0, t1) -> list:
    """Cubic Bezier segments [(x0, y0, x1, y1, x2, y2, x3, y3)] of an elliptical arc (degrees)."""
    n = max(1, int(math.ceil((t1 - t0) / 90.0 - 1e-9)))
    cr, sr = math.cos(math.radians(rot)), math.sin(math.radians(rot))
    step = math.radians(t1 - t0) / n
    k = 4.0 / 3.0 * math.tan(step / 4.0)
    out = []
    for i in range(n):
        a, b = math.radians(t0) + i * step, math.radians(t0) + (i + 1) * step
        pts = [(math.cos(a), math.sin(a)), (math.cos(a) - k * math.sin(a), math.sin(a) + k * math.cos(a)),
               (math.cos(b) + k * math.sin(b), math.sin(b) - k * math.cos(b)), (math.cos(b), math.sin(b))]
        seg = []
        for ux, uy in pts:
            x, y = rx * ux, ry * uy
            seg += [cx + x * cr - y * sr, cy + x * sr + y * cr]
        out.append(seg)
    return out


def _pdf_path(p: dict) -> str:
    k, q = p["k"], p["p"]
    if k == "line":
        return f"{_n(q[0])} {_n(q[1])} m {_n(q[2])} {_n(q[3])} l\n"
    if k in ("poly", "fill"):
        s = f"{_n(q[0])} {_n(q[1])} m\n" + "".join(f"{_n(q[i])} {_n(q[i + 1])} l\n" for i in range(2, len(q), 2))
        return s + ("h\n" if p.get("closed") or k == "fill" else "")
    if k == "circle":
        segs, close = _arc_beziers(q[0], q[1], q[2], q[2], 0.0, 0.0, 360.0), True
    elif k == "arc":
        segs, close = _arc_beziers(q[0], q[1], q[2], q[2], 0.0, q[3], q[4]), False
    elif k == "ellipse":
        segs, close = _arc_beziers(*q), q[6] - q[5] >= 360 - 1e-9
    else:
        return ""
    s = f"{_n(segs[0][0])} {_n(segs[0][1])} m\n"
    for g in segs:
        s += " ".join(_n(v) for v in g[2:]) + " c\n"
    return s + ("h\n" if close else "")


def _pdf_str(s: str) -> bytes:
    b = s.encode("cp1252", "replace")
    return b"(" + b.replace(b"\\", b"\\\\").replace(b"(", b"\\(").replace(b")", b"\\)") + b")"


def _rgb(col: str) -> str:
    col = col.lstrip("#")
    return " ".join(_n(int(col[i:i + 2], 16) / 255.0) for i in (0, 2, 4))


def _pdf_content(prims: list) -> bytes:
    out = [f"{_n(MM)} 0 0 {_n(MM)} 0 0 cm\n1 J 1 j\n".encode()]
    for layer, items in _by_layer(prims).items():
        st = P.LAYERS.get(layer, P.LAYERS["dim"])
        col = _rgb(st.get("color", "#000000"))
        lines = [p for p in items if p["k"] not in ("text", "fill") and not st.get("fill")]
        fills = [p for p in items if p["k"] == "fill" or (st.get("fill") and p["k"] != "text")]
        texts = [p for p in items if p["k"] == "text"]
        if lines:
            dash = "[" + " ".join(_n(v) for v in st.get("dash", [])) + "] 0 d"
            out.append(f"{col} RG {_n(st['w'])} w {dash}\n".encode())
            out.append(("".join(_pdf_path(p) for p in lines) + "S\n").encode())
        if fills:
            out.append((f"{col} rg\n" + "".join(_pdf_path(p) for p in fills) + "f\n").encode())
        if texts:
            out.append(f"{col} rg\nBT\n".encode())
            for p in texts:
                fs = p["h"] / P.CAP
                w = P.text_width(p["s"], p["h"])
                r = math.radians(p.get("rot", 0.0))
                c, s = math.cos(r), math.sin(r)
                off = {"s": 0.0, "m": w / 2, "e": w}[p.get("a", "s")]
                x, y = p["p"][0] - off * c, p["p"][1] - off * s
                out.append(f"/F1 {_n(fs)} Tf {_n(c)} {_n(s)} {_n(-s)} {_n(c)} {_n(x)} {_n(y)} Tm ".encode() + _pdf_str(p["s"]) + b" Tj\n")
            out.append(b"ET\n")
    return b"".join(out)


def to_pdf(pages: list, title="Drawing", author="Anvil") -> bytes:
    """pages: [(prims, w mm, h mm)].  A small hand-written PDF 1.4: one content stream per page, Helvetica, no images."""
    objs = []                                           # object bodies (bytes); object n is objs[n - 1]

    def add(body: bytes) -> int:
        objs.append(body)
        return len(objs)
    catalog, pages_id = add(b""), add(b"")
    font = add(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>")
    kids = []
    for prims, w, h in pages:
        data = zlib.compress(_pdf_content(prims), 6)
        content = add(b"<< /Length " + str(len(data)).encode() + b" /Filter /FlateDecode >>\nstream\n" + data + b"\nendstream")
        kids.append(add((f"<< /Type /Page /Parent {pages_id} 0 R /MediaBox [0 0 {_n(w * MM)} {_n(h * MM)}] /Contents {content} 0 R "
                         f"/Resources << /Font << /F1 {font} 0 R >> >> >>").encode()))
    objs[catalog - 1] = f"<< /Type /Catalog /Pages {pages_id} 0 R >>".encode()
    objs[pages_id - 1] = f"<< /Type /Pages /Count {len(kids)} /Kids [{' '.join(f'{k} 0 R' for k in kids)}] >>".encode()
    info = add(b"<< /Title " + _pdf_str(title) + b" /Creator " + _pdf_str(author) + b" /Producer (Anvil drawing export) >>")
    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = []
    for i, body in enumerate(objs):
        offsets.append(len(out))
        out += f"{i + 1} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n".encode() + b"0000000000 65535 f \n"
    for o in offsets:
        out += f"{o:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {len(objs) + 1} /Root {catalog} 0 R /Info {info} 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)


# --------------------------------------------------------------------------- DXF
DXF_LAYERS = {      # display layer -> (DXF layer, linetype)
    "visible": ("VISIBLE", "CONTINUOUS"), "hidden": ("HIDDEN", "ANVIL_HIDDEN"), "tangent": ("TANGENT", "CONTINUOUS"),
    "center": ("CENTER", "CONTINUOUS"), "centerline": ("CENTER", "ANVIL_CENTER"), "centerline_fine": ("BORDER", "CONTINUOUS"),
    "dim": ("DIMENSIONS", "CONTINUOUS"), "dot": ("DIMENSIONS", "CONTINUOUS"), "text": ("TEXT", "CONTINUOUS"), "caption": ("BORDER", "CONTINUOUS"),
    "hatch": ("HATCH", "CONTINUOUS"), "section": ("SECTION", "ANVIL_CENTER"), "section_end": ("SECTION", "CONTINUOUS"),
    "detail": ("SECTION", "CONTINUOUS"), "border": ("BORDER", "CONTINUOUS"), "frame": ("BORDER", "CONTINUOUS"), "table": ("BORDER", "CONTINUOUS"),
}
_DXF_WEIGHT = {"VISIBLE": 35, "HIDDEN": 18, "TANGENT": 13, "CENTER": 18, "DIMENSIONS": 18, "TEXT": 18, "HATCH": 13, "SECTION": 25, "BORDER": 25}
_DXF_COLOR = {"VISIBLE": 7, "HIDDEN": 8, "TANGENT": 9, "CENTER": 1, "DIMENSIONS": 5, "TEXT": 7, "HATCH": 8, "SECTION": 6, "BORDER": 7}


def to_dxf(prims: list, path: str, scale=1.0, frame=True):
    import ezdxf
    from ezdxf.enums import TextEntityAlignment
    doc = ezdxf.new("R2010")
    doc.units = 4                                       # millimetres
    doc.header["$MEASUREMENT"] = 1
    doc.header["$LTSCALE"] = 1.0
    k = float(scale)
    doc.linetypes.add("ANVIL_HIDDEN", pattern=[3.6 * k, 2.4 * k, -1.2 * k], description="Hidden __ __ __")
    doc.linetypes.add("ANVIL_CENTER", pattern=[12.5 * k, 8.0 * k, -1.5 * k, 1.5 * k, -1.5 * k], description="Centre ____ _ ____")
    for name in dict.fromkeys(v[0] for v in DXF_LAYERS.values()):
        doc.layers.add(name, color=_DXF_COLOR[name], lineweight=_DXF_WEIGHT[name])
    msp = doc.modelspace()
    for p in prims:
        layer, lt = DXF_LAYERS.get(p.get("l", "dim"), (None, None))
        if layer is None or (not frame and layer == "BORDER"):
            continue
        at = {"layer": layer}
        if lt != "CONTINUOUS":
            at["linetype"] = lt
        q, kind = p["p"], p["k"]
        if kind == "line":
            msp.add_line((q[0] * k, q[1] * k), (q[2] * k, q[3] * k), dxfattribs=at)
        elif kind == "circle":
            if p.get("l") == "dot":
                h = msp.add_hatch(color=256, dxfattribs={"layer": layer})
                h.paths.add_edge_path().add_arc((q[0] * k, q[1] * k), q[2] * k, 0, 360)
            else:
                msp.add_circle((q[0] * k, q[1] * k), q[2] * k, dxfattribs=at)
        elif kind == "arc":
            msp.add_arc((q[0] * k, q[1] * k), q[2] * k, q[3], q[4], dxfattribs=at)
        elif kind == "ellipse":
            cx, cy, rx, ry, rot, t0, t1 = q
            r = math.radians(rot)
            if ry > rx:                                 # DXF wants the major axis first
                rx, ry, r, t0, t1 = ry, rx, r + math.pi / 2, t0 - 90.0, t1 - 90.0
            msp.add_ellipse((cx * k, cy * k), major_axis=(rx * k * math.cos(r), rx * k * math.sin(r)), ratio=max(ry / rx, 1e-6),
                            start_param=math.radians(t0), end_param=math.radians(t1), dxfattribs=at)
        elif kind == "poly":
            msp.add_lwpolyline([(q[i] * k, q[i + 1] * k) for i in range(0, len(q), 2)], close=bool(p.get("closed")), dxfattribs=at)
        elif kind == "fill":
            pts = [(q[i] * k, q[i + 1] * k) for i in range(0, len(q), 2)]
            if len(pts) == 3:
                msp.add_solid(pts + [pts[-1]], dxfattribs={"layer": layer})
            else:
                h = msp.add_hatch(color=256, dxfattribs={"layer": layer})
                h.paths.add_polyline_path(pts, is_closed=True)
        elif kind == "text":
            t = msp.add_text(p["s"], dxfattribs={"layer": layer, "height": p["h"] * k, "rotation": p.get("rot", 0.0)})
            align = {"s": TextEntityAlignment.LEFT, "m": TextEntityAlignment.CENTER, "e": TextEntityAlignment.RIGHT}[p.get("a", "s")]
            t.set_placement((q[0] * k, q[1] * k), align=align)
    doc.saveas(path)
    return path


# --------------------------------------------------------------------------- export
def export(session, tab: dict, fmt: str, sheet: str | None = None, path: str | None = None, scale=None, frame=True) -> str:
    """Write a sheet (PDF: every sheet unless one is named) to a file and return its path.

    DXF scale: "model" (default: 1 / sheet scale, geometry at true size), "paper" (sheet millimetres) or a number."""
    fmt = fmt.lower().lstrip(".")
    if fmt not in ("pdf", "svg", "dxf"):
        raise DocError(f"unknown drawing format '{fmt}' (pdf, svg, dxf)")
    sheets = tab.get("sheets", [])
    if fmt == "pdf" and not sheet:
        chosen = list(sheets)
    else:
        chosen = [M.sheet_of(tab, sheet)]
    if not chosen:
        raise DocError("the drawing has no sheet")
    name = f"{session.doc.data.get('name', 'drawing')} - {tab.get('name', 'Drawing')}"
    if len(sheets) > 1 and len(chosen) == 1:
        name += f" - {chosen[0].get('name', 'Sheet')}"
    if not path:
        out_dir = os.path.join(os.path.dirname(session.doc.path) if session.doc.path else DOCS_DIR, "exports")
        safe = "".join(c if c.isalnum() or c in " -_." else "_" for c in name)
        path = os.path.join(out_dir, f"{safe}.{fmt}")
    path = os.path.expanduser(path)
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    if fmt == "pdf":
        pages = [(R.sheet_prims(session, tab, s, frame), *M.sheet_dims(s)) for s in chosen]
        with open(path, "wb") as f:
            f.write(to_pdf(pages, name))
        return path
    s = chosen[0]
    prims = R.sheet_prims(session, tab, s, frame)
    w, h = M.sheet_dims(s)
    if fmt == "svg":
        with open(path, "w", encoding="utf-8") as f:
            f.write(to_svg(prims, w, h, name))
        return path
    if scale in (None, "", "model"):
        k = 1.0 / M.parse_scale(s.get("scale"), 1.0)
    elif scale == "paper":
        k = 1.0
    else:
        k = float(scale)
    to_dxf(prims, path, k, frame)
    return path
