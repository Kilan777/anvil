"""Rib: a thin web from an open sketch line, filled up to the part."""
import math
from dataclasses import replace

import numpy as np
from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeEdge, BRepBuilderAPI_MakeFace
from OCP.gp import gp_Pnt

from .. import kernel as K
from .. import topo
from ..engine import SketchRef, SkEdgeRef
from ..feature import feature, P, FeatureError
from ..geom import bbox
from . import _profile


def _open_chains(p):
    """The open curve chains of the selection, with their sketch plane."""
    groups = {}
    for r in p.profile:
        if isinstance(r, SketchRef):
            if not r.sketch.edges:
                raise FeatureError("the sketch has no curves", "profile")
            groups.setdefault(r.sketch_id, (r.sketch, {}))[1].update(r.sketch.edges)
        elif isinstance(r, SkEdgeRef):
            groups.setdefault(r.sketch_id, (r.sketch, {}))[1][r.eid] = r.edge
        else:
            raise FeatureError("select a sketch or sketch lines", "profile")
    if len(groups) != 1:
        raise FeatureError("the rib profile must come from one sketch", "profile")
    sk, edges = next(iter(groups.values()))
    chains = _profile.chains_from_edges(edges, sk.plane)
    if any(c.closed for c in chains):
        raise FeatureError("a rib needs an open profile (a line or an open chain of curves); use Extrude for closed shapes", "profile")
    return chains, sk.plane


def _extended(chain, big, arcs=False, reach=0.0):
    """The chain with its end segments run out so the rib reaches the walls: straight ends by `big`; with `arcs`,
    arc ends continue round their circle by up to `reach` (never closing the circle)."""
    segs = list(chain.segs)

    def grow_arc(s, at_end):
        room = (2 * math.pi - abs(s.sweep)) / (1 if len(segs) > 1 else 2) - 0.05
        da = min(reach / s.r, room)
        if da <= 1e-6:
            return s
        sgn = 1.0 if s.sweep > 0 else -1.0
        a = s.a0() + (s.sweep + sgn * da if at_end else -sgn * da)
        q = s.c + s.r * np.array([math.cos(a), math.sin(a)])
        return replace(s, p1=q, sweep=s.sweep + sgn * da) if at_end else replace(s, p0=q, sweep=s.sweep + sgn * da)
    if segs[0].kind == "line":
        d = segs[0].p1 - segs[0].p0
        segs[0] = replace(segs[0], p0=segs[0].p0 - d / np.linalg.norm(d) * big)
    elif segs[0].kind == "arc" and arcs:
        segs[0] = grow_arc(segs[0], False)
    if segs[-1].kind == "line":
        d = segs[-1].p1 - segs[-1].p0
        segs[-1] = replace(segs[-1], p1=segs[-1].p1 + d / np.linalg.norm(d) * big)
    elif segs[-1].kind == "arc" and arcs:
        segs[-1] = grow_arc(segs[-1], True)
    return _profile.Chain(segs, False)


def _slab(chain, orig, plane, p, side, big, fid):
    """The oversized rib solid on one side, and probe points that must lie in the wanted piece of it.
    side = +1 / -1: which way the material goes (left / right of the line, or along +/- the plane normal)."""
    n = plane.normal
    t = p.thickness
    if p.direction == "parallel":
        a, b = chain.segs[0].p0, chain.segs[-1].p1
        chord = b - a
        if np.linalg.norm(chord) < 1e-9:
            raise FeatureError("the rib profile ends where it starts", "profile")
        f2 = np.array([-chord[1], chord[0]]) / np.linalg.norm(chord) * side
        edges = [_profile.seg_edge(s, plane) for s in chain.segs]
        w = lambda q: gp_Pnt(*plane.to_world(q[0], q[1]))  # noqa: E731
        far_b, far_a = b + f2 * big, a + f2 * big
        closing = [BRepBuilderAPI_MakeEdge(w(b), w(far_b)).Edge(), BRepBuilderAPI_MakeEdge(w(far_b), w(far_a)).Edge(),
                   BRepBuilderAPI_MakeEdge(w(far_a), w(a)).Edge()]
        try:
            face = BRepBuilderAPI_MakeFace(plane.gp_pln(), _profile._wire(edges + closing), True).Face()
        except Exception as e:  # noqa: BLE001
            raise FeatureError("could not build the rib outline from this profile", "profile") from e
        if not K.is_valid(face):
            raise FeatureError("the rib profile folds back on itself: draw it so it runs one way across the gap", "profile")
        named = {s.name: e for s, e in zip(chain.segs, edges)}
        tool = K.prism([face], n * (t / 2), fid, named, both=-n * (t / 2))
        f3 = plane.x * f2[0] + plane.y * f2[1]
        probes = [plane.to_world(*s.point_at(0.5)) + f3 * 1e-4 if s.kind != "curve" else None for s in orig.segs]
        return tool, [q for q in probes if q is not None], f3
    faces, named = _profile.thin_faces([chain], plane, t / 2, t / 2)
    tool = K.prism(faces, n * (big * side), fid, named)
    probes = [plane.to_world(*s.point_at(0.5)) + n * (1e-4 * side) if s.kind != "curve" else None for s in orig.segs]
    return tool, [q for q in probes if q is not None], n * side


def _fill(tool, probes, bodies, limit, fid):
    """Cut the oversized rib with the parts and keep the pieces at the profile.  None if that side is open
    (a piece larger than `limit` is not closed off by the parts)."""
    op = K._bool("cut", [tool.shape], [b.shape for b in bodies])
    res = op.Shape()
    names = K.propagate(tool.names, tool.faces(), op, res)
    keep = []
    for s in K.solids_of(res):
        if not any(K.point_in_solid(s, q, 1e-6) for q in probes):
            continue
        bb = np.array(bbox(s))
        if np.linalg.norm(bb[1] - bb[0]) > limit:         # runs off into the distance: nothing closes it off
            return None
        keep.append(s)
    if not keep:
        return None
    shape = keep[0] if len(keep) == 1 else K.compound(keep)
    nm = {hash(f): names[hash(f)] for f in topo.faces(shape) if hash(f) in names}
    K.name_new_faces(shape, nm, f"{fid}/foot")
    return K.Tool(shape, nm)


@feature("rib", "Rib", category="Solid", icon="rib", params=[
    P.ref("profile", "Sketch line (open profile)", kinds=["sketch", "skedge"]),
    P.length("thickness", "Thickness", "2 mm", min="0.001 mm"),
    P.enum("direction", "Rib direction", [("parallel", "Parallel to the sketch plane"), ("normal", "Normal to the sketch plane")],
           "parallel", help="Parallel: the sketch line is the free edge of a web lying in the sketch plane. "
                            "Normal: the line is seen from above and the web drops from it onto the part."),
    P.boolean("flip", "Other side", False),
    P.boolean("extend", "Extend the profile up to the part", True),
    P.scope(),
], description="A thin web from an open sketch line, filled in up to the part (the thickness is centred on the line).")
def rib(ctx, p):
    chains, plane = _open_chains(p)
    bodies = [r.body for r in p.scope] if p.scope else [b for b in ctx.solids() if not (b.tags.get("hardware") or b.tags.get("no_merge"))]
    if not bodies:
        raise FeatureError("there is no part to build the rib up to")
    size = ctx.model_size()
    big = size * 10 + 1000.0
    sides = [-1.0, 1.0] if p.flip else [1.0, -1.0]
    for ch in chains:
        ext = _extended(ch, big, arcs=p.direction == "normal", reach=size) if p.extend else ch
        tool = None
        for k, side in enumerate(sides):
            try:
                slab, probes, along = _slab(ext, ch, plane, p, side, big, ctx.fid)
            except K.KernelError as e:
                raise FeatureError(str(e)) from e
            if not probes:
                raise FeatureError("a rib profile needs at least one straight line or arc", "profile")
            tool = _fill(slab, probes, bodies, 2 * size + 100.0, ctx.fid)
            if tool is not None:
                if k == 1 and p.flip:
                    ctx.info["side"] = "the other side was used (the chosen side is not closed off by the part)"
                break
        if tool is None:
            raise FeatureError("the rib is not closed off by the part: the profile (extended) must meet the part at both ends, "
                               "with material behind it", "profile")
        ctx.apply(tool, "add", p.scope or None)
