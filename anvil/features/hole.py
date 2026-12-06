"""Hole feature with fastener standards (clearance, tapped, heat-set insert, counterbore, countersink)."""
import math

import numpy as np

from .. import kernel as K
from ..engine import SkPointRef, VertexRef, EdgeRef, SkEdgeRef, FaceRef
from ..feature import feature, P, FeatureError
from ..geom import Axis, Plane

# size: (close, normal, loose clearance; tap drill; SHCS head dia, head height; cbore dia; flat head dia; heat-set insert hole, insert length)
ISO = {
    "M2":   dict(close=2.2, normal=2.4, loose=2.6, tap=1.6, head=3.8, head_h=2.0, cbore=4.4, csk=4.0, insert=3.2, insert_l=3.0, nut_w=4.0, nut_t=1.6),
    "M2.5": dict(close=2.7, normal=2.9, loose=3.1, tap=2.05, head=4.5, head_h=2.5, cbore=5.4, csk=5.0, insert=4.0, insert_l=4.0, nut_w=5.0, nut_t=2.0),
    "M3":   dict(close=3.2, normal=3.4, loose=3.6, tap=2.5, head=5.5, head_h=3.0, cbore=6.5, csk=6.0, insert=4.0, insert_l=5.7, nut_w=5.5, nut_t=2.4),
    "M4":   dict(close=4.3, normal=4.5, loose=4.8, tap=3.3, head=7.0, head_h=4.0, cbore=8.0, csk=8.0, insert=5.6, insert_l=8.1, nut_w=7.0, nut_t=3.2),
    "M5":   dict(close=5.3, normal=5.5, loose=5.8, tap=4.2, head=8.5, head_h=5.0, cbore=9.5, csk=10.0, insert=6.4, insert_l=9.5, nut_w=8.0, nut_t=4.7),
    "M6":   dict(close=6.4, normal=6.6, loose=7.0, tap=5.0, head=10.0, head_h=6.0, cbore=11.0, csk=12.0, insert=8.0, insert_l=12.7, nut_w=10.0, nut_t=5.2),
    "M8":   dict(close=8.4, normal=9.0, loose=10.0, tap=6.8, head=13.0, head_h=8.0, cbore=14.5, csk=16.0, insert=9.7, insert_l=12.7, nut_w=13.0, nut_t=6.8),
    "M10":  dict(close=10.5, normal=11.0, loose=12.0, tap=8.5, head=16.0, head_h=10.0, cbore=17.5, csk=20.0, insert=12.0, insert_l=12.7, nut_w=16.0, nut_t=8.4),
    "M12":  dict(close=13.0, normal=13.5, loose=14.5, tap=10.2, head=18.0, head_h=12.0, cbore=20.0, csk=24.0, insert=14.0, insert_l=12.7, nut_w=18.0, nut_t=10.8),
}
IN = 25.4
ANSI = {  # close/normal(free)/loose clearance, tap drill (UNC), SHCS head
    "#2":   dict(close=0.0890 * IN, normal=0.0960 * IN, loose=0.1065 * IN, tap=0.0700 * IN, head=0.140 * IN, head_h=0.086 * IN, cbore=5 / 32 * IN, csk=0.172 * IN),
    "#4":   dict(close=0.1160 * IN, normal=0.1285 * IN, loose=0.1405 * IN, tap=0.0890 * IN, head=0.183 * IN, head_h=0.112 * IN, cbore=7 / 32 * IN, csk=0.225 * IN),
    "#6":   dict(close=0.1440 * IN, normal=0.1495 * IN, loose=0.1610 * IN, tap=0.1065 * IN, head=0.226 * IN, head_h=0.138 * IN, cbore=9 / 32 * IN, csk=0.279 * IN),
    "#8":   dict(close=0.1695 * IN, normal=0.1770 * IN, loose=0.1890 * IN, tap=0.1360 * IN, head=0.270 * IN, head_h=0.164 * IN, cbore=5 / 16 * IN, csk=0.332 * IN),
    "#10":  dict(close=0.1960 * IN, normal=0.2010 * IN, loose=0.2130 * IN, tap=0.1495 * IN, head=0.312 * IN, head_h=0.190 * IN, cbore=3 / 8 * IN, csk=0.385 * IN),
    "1/4":  dict(close=0.2570 * IN, normal=0.2660 * IN, loose=0.2810 * IN, tap=0.2010 * IN, head=0.375 * IN, head_h=0.250 * IN, cbore=7 / 16 * IN, csk=0.507 * IN),
    "5/16": dict(close=0.3230 * IN, normal=0.3320 * IN, loose=0.3440 * IN, tap=0.2570 * IN, head=0.469 * IN, head_h=0.3125 * IN, cbore=17 / 32 * IN, csk=0.635 * IN),
    "3/8":  dict(close=0.3860 * IN, normal=0.3970 * IN, loose=0.4130 * IN, tap=0.3125 * IN, head=0.562 * IN, head_h=0.375 * IN, cbore=5 / 8 * IN, csk=0.762 * IN),
    "1/2":  dict(close=0.5156 * IN, normal=0.5312 * IN, loose=0.5625 * IN, tap=0.4219 * IN, head=0.750 * IN, head_h=0.500 * IN, cbore=13 / 16 * IN, csk=1.020 * IN),
}
SIZES = {**ISO, **ANSI}
SIZE_OPTS = [("custom", "Custom")] + [(k, k) for k in ISO] + [(k, k) for k in ANSI]


def hole_diameter(size, fit, custom):
    if size == "custom":
        return custom
    s = SIZES[size]
    if fit == "insert" and "insert" not in s:
        raise FeatureError(f"no heat-set insert data for {size}; use a custom diameter")
    return s[fit]


def hole_tool(axis: Axis, dia, depth, fid, kind="simple", cbore_d=0, cbore_h=0, csk_d=0, csk_angle=90, tip_angle=0, back=0.0) -> K.Tool:
    """A drill-shaped tool starting at axis.origin going along axis.dir (plus `back` mm behind the start)."""
    start = Axis(axis.origin - axis.dir * back, axis.dir)
    tools = [K.cylinder_tool(start, dia / 2, depth + back, fid, "hole")]
    if tip_angle and tip_angle < 179:
        h = (dia / 2) / math.tan(math.radians(tip_angle / 2))
        tools.append(K.cone_tool(Axis(axis.origin + axis.dir * depth, axis.dir), dia / 2, 0.0, h, fid, "tip"))
    if kind == "counterbore" and cbore_d > dia and cbore_h > 0:
        tools.append(K.cylinder_tool(start, cbore_d / 2, cbore_h + back, fid, "cbore"))
    if kind == "countersink" and csk_d > dia:
        h = (csk_d - dia) / 2 / math.tan(math.radians(csk_angle / 2))
        tools.append(K.cone_tool(axis, csk_d / 2, dia / 2, h, fid, "csk"))
        if back > 0:
            tools.append(K.cylinder_tool(start, csk_d / 2, back, fid, "cskclear"))
    return K.fuse_tools(tools, fid)


def placements(ctx, refs, flip=False, direction=None):
    """(point, direction) for each selected location. Sketch points drill along the sketch normal, into the part."""
    out = []
    d_override = ctx.direction_of(direction[0]) if direction else None
    for r in refs:
        if isinstance(r, SkPointRef):
            n = -r.plane.normal
            pt = r.point
        elif isinstance(r, (EdgeRef, SkEdgeRef)):
            i = r.info
            if i["type"] != "circle":
                raise FeatureError("select circular edges (their centres are used), points or vertices")
            pt, n = np.array(i["center"]), -np.array(i["axis"])
            if isinstance(r, SkEdgeRef):
                n = -r.sketch.plane.normal
        elif isinstance(r, VertexRef):
            pt, n = r.point, np.array([0, 0, -1.0])
            if d_override is None:
                raise FeatureError("a vertex needs a direction: select one under \"Direction\"", "direction")
        else:
            raise FeatureError("select sketch points, vertices or circular edges")
        if d_override is not None:
            n = d_override
        out.append((pt, -n if flip else n))
    return out


@feature("hole", "Hole", category="Solid", icon="hole", params=[
    P.ref("at", "Sketch points (or circular edges)", kinds=["skpoint", "vertex", "edge", "skedge"]),
    P.enum("kind", "Style", [("simple", "Simple"), ("counterbore", "Counterbore"), ("countersink", "Countersink")], "simple", style="tabs"),
    P.enum("size", "Size", SIZE_OPTS, "M3"),
    P.enum("fit", "Hole for", [("close", "Clearance, close fit"), ("normal", "Clearance, normal fit"), ("loose", "Clearance, loose fit"),
                               ("tap", "Tapped (tap drill)"), ("insert", "Heat-set insert")], "normal", show_if={"not": {"size": "custom"}}),
    P.length("diameter", "Diameter", "3.4 mm", show_if={"size": "custom"}),
    P.enum("end", "Depth", [("through", "Through all"), ("blind", "Blind"), ("up_to_next", "Up to next")], "through", style="tabs"),
    P.enum("start", "Start from", [("sketch", "The sketch plane"), ("part", "The part's surface")], "sketch",
           help="On a curved or slanted face: start where the hole's axis meets the part, so depths, counterbores "
                "and countersinks are measured from the surface there."),
    P.length("depth", "Hole depth", "10 mm", show_if={"end": "blind"}),
    P.boolean("tip", "Drill point (118°)", False, show_if={"end": "blind"}),
    P.length("cbore_d", "Counterbore diameter (0 = from size)", "0 mm", show_if={"kind": "counterbore"}),
    P.length("cbore_h", "Counterbore depth (0 = from size)", "0 mm", show_if={"kind": "counterbore"}),
    P.length("csk_d", "Countersink diameter (0 = from size)", "0 mm", show_if={"kind": "countersink"}),
    P.angle("csk_angle", "Countersink angle", "90 deg", show_if={"kind": "countersink"}),
    P.boolean("flip", "Opposite direction", False),
    P.ref("direction", "Direction (blank = sketch normal)", kinds=["edge", "skedge", "axis", "face", "plane"], max=1, optional=True),
    P.scope(),
], description="Drilled, tapped, counterbored or countersunk holes at sketch points, sized from fastener standards.")
def hole(ctx, p):
    dia = hole_diameter(p.size, p.fit, p.diameter)
    std = SIZES.get(p.size, {})
    cb_d = p.cbore_d or std.get("cbore", dia * 1.8)
    cb_h = p.cbore_h or std.get("head_h", dia)
    cs_d = p.csk_d or std.get("csk", dia * 2)
    big = ctx.model_size() * 2
    depth = p.depth if p.end == "blind" else big
    if p.fit == "insert" and p.size != "custom" and p.end == "blind" and p.depth < std.get("insert_l", 0):
        ctx.warn(f"a {p.size} heat-set insert is {std['insert_l']} mm long; the hole is shallower")
    tools = []
    spots = placements(ctx, p.at, p.flip, p.direction)
    if p.end == "blind" and spots:
        ctx.info["handles"] = [{"param": "depth", "origin": np.asarray(spots[0][0], float).tolist(),
                                "dir": np.asarray(spots[0][1], float).tolist()}]
    targets = [r.body for r in p.scope] if p.scope else \
        [b for b in ctx.solids() if not (b.tags.get("hardware") or b.tags.get("no_merge"))]
    head_r = (cb_d if p.kind == "counterbore" else cs_d if p.kind == "countersink" else dia) / 2

    def one(pt, d):
        """The tool for one hole (start on the part's surface and stop at the next gap when asked)."""
        pt, d = np.asarray(pt, float), np.asarray(d, float)
        back = 0.0
        if p.start == "part" and targets:
            solid = K.compound([b.shape for b in targets])
            hits = K.ray_hits(solid, pt - d * big, d, 2 * big)
            enter = [h[0] - big for h in hits]
            if enter:
                first = min(enter, key=lambda t: (t < -1e-6, abs(t)))       # the surface nearest the point, ahead first
                first = min((t for t in enter if t >= -1e-6), default=first)
                pt = pt + d * first
                # material standing proud of the entry point round the axis (a hollow, a slanted face) is cleared too
                x = K._any_perp(d)
                y = np.cross(d, x)
                for k in range(12):
                    a = 2 * math.pi * k / 12
                    o = pt + (x * math.cos(a) + y * math.sin(a)) * head_r * 0.999
                    hh = [h[0] - big for h in K.ray_hits(solid, o - d * big, d, 2 * big)]
                    near = [t for t in hh if -4 * head_r - 1 < t < 0]
                    if near:
                        back = max(back, -min(near) + 0.01)
        t = hole_tool(Axis(pt, d), dia, depth, ctx.fid, p.kind, cb_d, cb_h, cs_d, p.csk_angle,
                      118 if (p.tip and p.end == "blind") else 0, back=back)
        if p.end == "up_to_next" and targets:
            from .solids import first_chunk
            try:
                chunk = first_chunk(K.boolean_shapes("common", t.shape, [b.shape for b in targets]), pt, d)
            except K.KernelError:
                chunk = None
            if chunk is not None:
                t = K.common_tool(t, chunk, ctx.fid)
        return t
    for pt, d in spots:
        tools.append(one(pt, d))
    before = {b: K.volume(body.shape) for b, body in ctx.bodies.items() if body.kind == "solid"}

    def missed():
        return all(abs(K.volume(body.shape) - before.get(b, -1)) < 1e-9 for b, body in ctx.bodies.items() if body.kind == "solid")

    for t in tools:
        ctx.apply(t, "remove", p.scope or None)
    if missed() and not p.direction:
        # drilled away from the part: go the other way instead of leaving a hole that cuts nothing (as Extrude does)
        spots = placements(ctx, p.at, not p.flip, p.direction)
        for pt, d in spots:
            ctx.apply(one(pt, d), "remove", p.scope or None)
        if not missed():
            ctx.info["auto_reversed"] = True
            if p.end == "blind" and spots:
                ctx.info["handles"] = [{"param": "depth", "origin": np.asarray(spots[0][0], float).tolist(),
                                        "dir": np.asarray(spots[0][1], float).tolist()}]
    if missed():
        ctx.warn("the hole does not cut any part")
    ctx.info["diameter"] = dia
