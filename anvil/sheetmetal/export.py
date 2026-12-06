"""Flat-pattern export: DXF for laser / punch work (and the hook the server's DXF export calls).

Layers:
    CUT        the outline and every inner cut-out (closed loops; true lines, arcs and circles)
    BEND_UP    bend centre lines of bends that fold towards the viewer (towards +Z of the flat)
    BEND_DOWN  bend centre lines of bends that fold away

Coordinates are those of the flat pattern (the base wall's sketch), 1:1 in the document unit ($INSUNITS is set).
"""
from __future__ import annotations

import math
import os

from OCP.BRepAdaptor import BRepAdaptor_Curve
from OCP.GeomAbs import GeomAbs_Circle, GeomAbs_Line

from . import model as SM
from . import unfold as U

INSUNITS = {"mm": 4, "cm": 5, "m": 6, "in": 1, "ft": 2}
UNIT_MM = {"mm": 1.0, "cm": 10.0, "m": 1000.0, "in": 25.4, "ft": 304.8}
LAYERS = {"CUT": 7, "BEND_UP": 3, "BEND_DOWN": 1}


def write_dxf(flat: U.Flat, path: str, units: str = "mm") -> str:
    import ezdxf
    doc = ezdxf.new("R2010", setup=["linetypes"])
    doc.header["$INSUNITS"] = INSUNITS.get(units, 4)
    doc.header["$MEASUREMENT"] = 0 if units in ("in", "ft") else 1
    for name, color in LAYERS.items():
        doc.layers.add(name, color=color, linetype="CONTINUOUS" if name == "CUT" else "DASHDOT")
    msp = doc.modelspace()
    k = 1.0 / UNIT_MM.get(units, 1.0)
    for f in flat.faces:
        for w in U._wires(f):
            for e, rev in U._wire_edges(w, f):
                ad = BRepAdaptor_Curve(e)
                u0, u1 = ad.FirstParameter(), ad.LastParameter()
                p0, p1 = U._np(ad.Value(u0)), U._np(ad.Value(u1))
                ct = ad.GetType()
                if ct == GeomAbs_Line:
                    msp.add_line((p0[0] * k, p0[1] * k), (p1[0] * k, p1[1] * k), dxfattribs={"layer": "CUT"})
                elif ct == GeomAbs_Circle:
                    ci = ad.Circle()
                    c = U._np(ci.Location())
                    r = ci.Radius()
                    if abs(abs(u1 - u0) - 2 * math.pi) < 1e-9:
                        msp.add_circle((c[0] * k, c[1] * k), r * k, dxfattribs={"layer": "CUT"})
                        continue
                    pm = U._np(ad.Value((u0 + u1) / 2))
                    a0 = math.atan2(p0[1] - c[1], p0[0] - c[0])
                    a1 = math.atan2(p1[1] - c[1], p1[0] - c[0])
                    am = math.atan2(pm[1] - c[1], pm[0] - c[0])
                    if not ((am - a0) % (2 * math.pi) < (a1 - a0) % (2 * math.pi)):
                        a0, a1 = a1, a0             # DXF arcs run counter-clockwise
                    msp.add_arc((c[0] * k, c[1] * k), r * k, math.degrees(a0), math.degrees(a1), dxfattribs={"layer": "CUT"})
                else:
                    pts = [q[:2] * k for q in U._edge_points(e, False, False, 0.01)] + [p1[:2] * k]
                    msp.add_lwpolyline([(float(x), float(y)) for x, y in pts], dxfattribs={"layer": "CUT"})
    for b in flat.bends:
        layer = "BEND_UP" if b["direction"] == "up" else "BEND_DOWN"
        for a2, b2 in b["lines"]:
            msp.add_line((a2[0] * k, a2[1] * k), (b2[0] * k, b2[1] * k), dxfattribs={"layer": layer})
    doc.saveas(path)
    return path


def source_body(state, body):
    """The sheet-metal part behind a body: itself, or the part a flat-pattern / bend-line body was unfolded from."""
    if body is None:
        return None
    if SM.get(body) is not None:
        return body
    src = body.tags.get(SM.FLAT_TAG) or body.tags.get(SM.LINES_TAG)
    if src and src in state.bodies and SM.get(state.bodies[src]) is not None:
        return state.bodies[src]
    return None


def handles(state, ref) -> bool:
    """Should the DXF export of this resolved reference be the flat pattern?"""
    return getattr(ref, "kind", "") in ("face", "edge", "body") and source_body(state, getattr(ref, "body", None)) is not None


def export_flat_dxf(state, ref, path, doc: dict, out_dir: str, body_props: dict | None = None) -> str:
    """Write the flat pattern of the sheet-metal part `ref` points at.  Raises ValueError with a readable message."""
    body = source_body(state, ref.body)
    try:
        flat = U.unfold_body(body, deflection=0.01)
    except U.UnfoldError as e:
        raise ValueError(str(e)) from e
    if not flat.faces:
        raise ValueError("the part has no flat pattern")
    if not path:
        out = os.path.join(out_dir, "exports")
        os.makedirs(out, exist_ok=True)
        pname = ((body_props or {}).get(body.id, {}) or {}).get("name") or body.name
        path = os.path.join(out, f"{doc.get('name', 'model')} - {pname} flat.dxf")
    path = os.path.expanduser(path)
    return write_dxf(flat, path, doc.get("units", "mm"))
