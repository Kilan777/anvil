"""Patterns, mirror, transform, boolean, split, delete."""
import numpy as np

from .. import kernel as K
from .. import topo
from ..engine import BodyRef
from ..feature import feature, P, FeatureError
from ..geom import T_translate, T_rotate, T_mirror, Axis, Plane, mass_props

WHAT = [("parts", "Parts"), ("features", "Features"), ("faces", "Faces"), ("all", "Everything")]
SKIP_HELP = ("Instances to leave out, counted from 1 (the original, which always stays): single numbers and ranges, "
             "e.g. 3, 5-7. In a two-direction pattern also column:row, e.g. 2:3.")


def what_params(verb):
    """The 'what to repeat' part every pattern dialog starts with."""
    return [
        P.enum("what", f"{verb} type", WHAT, "parts", style="tabs"),
        P.ref("bodies", f"Parts to {verb.lower()}", kinds=["body"], show_if={"what": "parts"}),
        {"kind": "features", "id": "features", "label": f"Features to {verb.lower()}", "default": [], "show_if": {"what": "features"}},
        P.ref("faces", "Faces (all the faces of a hole, pocket or boss)", kinds=["face"], show_if={"what": "faces"}),
        P.enum("op", "Result", [("new", "New"), ("add", "Add")], "new", style="tabs", show_if={"what": ["parts", "all"]}),
    ]


def parse_skip(text, param="skip"):
    """'3, 5-7, 2:3' -> ({3, 5, 6, 7}, {(2, 3)})."""
    nums, pairs = set(), set()
    for tok in str(text or "").replace(";", ",").split(","):
        tok = tok.strip()
        if not tok:
            continue
        try:
            if ":" in tok:
                i, j = tok.split(":")
                pairs.add((int(i), int(j)))
            elif "-" in tok:
                lo, hi = tok.split("-")
                lo, hi = int(lo), int(hi)
                if hi < lo or hi - lo > 5000:
                    raise ValueError
                nums.update(range(lo, hi + 1))
            else:
                nums.add(int(tok))
        except ValueError:
            raise FeatureError(f"cannot read '{tok}' in the skip list (write numbers and ranges like 3, 5-7)", param) from None
    return nums, pairs


def seed_centre(ctx, p):
    """Roughly where the thing being patterned is (for drag handles and for choosing the start of a path)."""
    from ..geom import bbox, face_info
    try:
        if p.what == "all" and ctx.bodies:
            lo = np.min([bbox(b.shape)[0] for b in ctx.bodies.values()], axis=0)
            hi = np.max([bbox(b.shape)[1] for b in ctx.bodies.values()], axis=0)
            return (lo + hi) / 2
        if p.what == "parts" and p.bodies:
            bb = bbox(p.bodies[0].body.shape)
        elif p.what == "faces" and p.faces:
            return np.array(face_info(p.faces[0].face)["centroid"])
        else:
            fid = next((f for f in (p.features or []) if f in ctx.state.tools), None)
            bb = bbox(ctx.state.tools[fid][0][1].shape) if fid else None
        return (np.array(bb[0]) + np.array(bb[1])) / 2 if bb else None
    except Exception:  # noqa: BLE001
        return None


def whole_studio(ctx):
    """Every part, surface and curve there is at this point (what "Everything" repeats or mirrors)."""
    return list(ctx.bodies.values())


def _apply_transforms(ctx, p, transforms):
    """Shared by the patterns and mirror: copy parts, re-apply the tools of features, or repeat the hole / pocket /
    boss that a set of faces forms."""
    if p.what in ("parts", "all"):
        srcs = whole_studio(ctx) if p.what == "all" else [r.body for r in p.bodies]
        if not srcs:
            raise FeatureError("select parts to pattern" if p.what == "parts" else "there is nothing to pattern yet", "bodies")
        for T in transforms:
            for src in srcs:
                moved = K.transform_body(src, T)
                # surfaces and curves keep what they are (and their tags); solids may merge with Add
                tool = K.Tool(moved.shape, moved.names, dict(src.tags) if src.kind != "solid" else {})
                op = "new" if p.op == "new" else p.op
                ctx.apply(tool, op, None, name=None, record=False)
    elif p.what == "faces":
        faces = getattr(p, "faces", None) or []
        if not faces:
            e = FeatureError("Select: the faces to pattern", "faces")
            e.incomplete = True
            raise e
        groups = {}
        for r in faces:
            groups.setdefault(r.body.id, []).append(r.face)
        for bid, fs in groups.items():
            try:
                _, tool, op = K.face_feature_tool(ctx.body(bid), fs, ctx.fid)
            except K.KernelError as e:
                raise FeatureError(f"{e}. Select every face of one hole, pocket or boss.", "faces") from e
            for T in transforms:
                ctx.apply(K.transform_tool(tool, T), op, [bid], record=False)
    else:
        fids = [f for f in (p.features or []) if f in ctx.state.tools]
        if not fids:
            raise FeatureError("select features that add or remove material (extrude, hole...)", "features")
        for T in transforms:
            for fid in fids:
                for (op, tool, scope) in ctx.state.tools[fid]:
                    ctx.apply(K.transform_tool(tool, T), "add" if op == "new" else op, scope, record=False)


@feature("linear_pattern", "Linear pattern", category="Pattern", icon="linpattern", params=[
    *what_params("Pattern"),
    P.ref("direction", "Direction", kinds=["edge", "skedge", "axis", "face", "plane"], max=1),
    P.length("spacing", "Distance", "20 mm"),
    P.integer("count", "Instance count", 2, min=1, max=2000),
    P.boolean("flip", "Opposite direction", False),
    P.boolean("second", "Second direction", False),
    P.ref("direction2", "Second direction", kinds=["edge", "skedge", "axis", "face", "plane"], max=1, show_if={"second": True}),
    P.length("spacing2", "Second distance", "20 mm", show_if={"second": True}),
    P.integer("count2", "Second instance count", 2, min=1, max=2000, show_if={"second": True}),
    P.string("skip", "Skip instances", "", help=SKIP_HELP),
], description="Repeat parts, features or faces along one or two directions.")
def linear_pattern(ctx, p):
    d1 = ctx.direction_of(p.direction[0]) * (-1 if p.flip else 1)
    d2 = ctx.direction_of(p.direction2[0]) if (p.second and p.direction2) else None
    c = seed_centre(ctx, p)
    if c is not None:
        ctx.info["handles"] = [{"param": "spacing", "origin": c.tolist(), "dir": d1.tolist(), "min": -1e9}]
        if d2 is not None:
            ctx.info["handles"].append({"param": "spacing2", "origin": c.tolist(), "dir": d2.tolist(), "min": -1e9})
    nums, pairs = parse_skip(p.skip)
    n2 = p.count2 if d2 is not None else 1
    Ts = []
    for i in range(p.count):
        for j in range(n2):
            if i == 0 and j == 0:
                continue
            if (i * n2 + j + 1) in nums or (i + 1, j + 1) in pairs:
                continue
            v = d1 * p.spacing * i + (d2 * p.spacing2 * j if d2 is not None else 0)
            Ts.append(T_translate(v))
    _apply_transforms(ctx, p, Ts)
    ctx.info["instances"] = len(Ts) + 1


@feature("circular_pattern", "Circular pattern", category="Pattern", icon="circpattern", params=[
    *what_params("Pattern"),
    P.ref("axis", "Axis", kinds=["edge", "skedge", "axis", "face"], max=1),
    P.angle("angle", "Total angle", "360 deg"),
    P.integer("count", "Instance count", 4, min=1, max=2000),
    P.boolean("equal", "Equal spacing", True),
    P.string("skip", "Skip instances", "", help=SKIP_HELP),
], description="Repeat parts, features or faces around an axis.")
def circular_pattern(ctx, p):
    axis = ctx.axis_of(p.axis[0])
    full = abs(abs(p.angle) - 360) < 1e-9
    if p.equal:
        step = p.angle / p.count if full else p.angle / max(p.count - 1, 1)
    else:
        step = p.angle
    nums, _ = parse_skip(p.skip)
    Ts = [T_rotate(axis, step * i) for i in range(1, p.count) if (i + 1) not in nums]
    _apply_transforms(ctx, p, Ts)
    ctx.info["instances"] = len(Ts) + 1


def path_frames(wire, count, spacing=None, flip=False, align=True, near=None):
    """Transforms that carry a seed at the start of a path to `count` stations along it.

    Stations are spread evenly over the whole path (a closed path is divided into `count` equal steps), or
    `spacing` apart.  With align the seed turns with the path (the smallest rotation that follows the tangent,
    so nothing rolls about the path); otherwise it only translates.  The path starts at the end nearer to
    `near` (a point), the other end with flip.  Returns ([4x4...] including the identity first, path length)."""
    from OCP.BRepAdaptor import BRepAdaptor_CompCurve
    from OCP.GCPnts import GCPnts_AbscissaPoint
    from OCP.gp import gp_Pnt, gp_Vec
    cc = BRepAdaptor_CompCurve(wire, False)
    u0, u1 = cc.FirstParameter(), cc.LastParameter()
    L = GCPnts_AbscissaPoint.Length_s(cc, u0, u1)
    if L < 1e-9:
        raise FeatureError("the path has no length", "path")

    def at(sdist):
        ap = GCPnts_AbscissaPoint(cc, sdist, u0)
        u = ap.Parameter() if ap.IsDone() else u0 + (u1 - u0) * sdist / L
        q, v = gp_Pnt(), gp_Vec()
        cc.D1(u, q, v)
        t = np.array([v.X(), v.Y(), v.Z()])
        n = np.linalg.norm(t)
        return np.array([q.X(), q.Y(), q.Z()]), (t / n if n > 1e-12 else t)
    pa, pb = at(0.0)[0], at(L)[0]
    closed = float(np.linalg.norm(pa - pb)) < 1e-6
    rev = bool(flip)
    if near is not None and not closed and np.linalg.norm(np.asarray(near) - pb) < np.linalg.norm(np.asarray(near) - pa):
        rev = not rev
    if spacing is None:
        step = L / count if closed else L / max(count - 1, 1)
    else:
        step = spacing
        if step * (count - 1) > L + 1e-6 and not closed:
            raise FeatureError(f"{count} instances {spacing:g} mm apart need {step * (count - 1):g} mm; the path is {L:g} mm long", "spacing")

    def station(k):
        sd = (step * k) % L if closed else min(step * k, L)
        pt, t = at(L - sd if rev else sd)
        return pt, (-t if rev else t)
    p0, t0 = station(0)
    out = [np.eye(4)]
    R = np.eye(3)
    prev_t = t0
    sub = 12                                 # follow the tangent in small steps so the frame never flips
    for k in range(1, count):
        for m in range(1, sub + 1):
            sd = step * (k - 1 + m / sub)
            sd = sd % L if closed else min(sd, L)
            _, t = at(L - sd if rev else sd)
            t = -t if rev else t
            R = _rot_between(prev_t, t)[:3, :3] @ R
            prev_t = t
        pk, _ = station(k)
        T = np.eye(4)
        if align:
            T[:3, :3] = R
            T[:3, 3] = pk - R @ p0
        else:
            T[:3, 3] = pk - p0
        out.append(T)
    return out, L


@feature("curve_pattern", "Curve pattern", category="Pattern", icon="curvepattern", params=[
    *what_params("Pattern"),
    P.ref("path", "Path (sketch, sketch curves or edges)", kinds=["sketch", "skedge", "edge"]),
    P.integer("count", "Instance count", 5, min=1, max=2000),
    P.enum("spacing_mode", "Spacing", [("equal", "Equal over the path"), ("distance", "Set distance")], "equal", style="tabs"),
    P.length("spacing", "Distance along the path", "10 mm", min="0.001 mm", show_if={"spacing_mode": "distance"}),
    P.boolean("align", "Turn the instances to follow the path", True),
    P.boolean("flip", "Start from the other end", False),
    P.string("skip", "Skip instances", "", help=SKIP_HELP),
], description="Repeat parts, features or faces along a path: a sketch curve or a chain of edges. The path starts at "
               "its end nearer the original.")
def curve_pattern(ctx, p):
    from ..engine import SketchRef, EdgeRef
    edges, seen = [], set()
    for r in p.path:
        if isinstance(r, SketchRef):
            more = list(r.sketch.edges.values())
        elif isinstance(r, EdgeRef) and r.body.kind == "curve":
            more = r.body.edges()
        else:
            more = [r.edge]
        for e in more:
            if hash(e) not in seen:
                seen.add(hash(e))
                edges.append(e)
    from build123d import Wire, Edge
    try:
        wires = Wire.combine([Edge(e) for e in edges])
    except Exception as e:  # noqa: BLE001
        raise FeatureError("the path curves are not connected end to end", "path") from e
    if len(wires) != 1:
        raise FeatureError("the path curves are not connected end to end", "path")
    Ts, length = path_frames(wires[0].wrapped, p.count, p.spacing if p.spacing_mode == "distance" else None,
                             p.flip, p.align, seed_centre(ctx, p))
    nums, _ = parse_skip(p.skip)
    Ts = [T for k, T in enumerate(Ts) if k > 0 and (k + 1) not in nums]
    _apply_transforms(ctx, p, Ts)
    ctx.info.update(instances=len(Ts) + 1, path_length=round(length, 4))


@feature("mirror", "Mirror", category="Pattern", icon="mirror", params=[
    *what_params("Mirror"),
    P.ref("plane", "Mirror plane", kinds=["plane", "face"], max=1),
], description="Mirror parts, features or faces about a plane.")
def mirror(ctx, p):
    plane = ctx.plane_of(p.plane[0])
    T = T_mirror(plane)
    if p.what in ("parts", "all"):
        srcs = whole_studio(ctx) if p.what == "all" else [r.body for r in p.bodies]
        if not srcs:
            raise FeatureError("select parts to mirror", "bodies")
        for src in srcs:
            moved = K.transform_body(src, T)
            shape = moved.shape
            tool = K.Tool(shape, moved.names, dict(src.tags) if src.kind != "solid" else {})
            # with Add, a mirrored half joins the part it was mirrored from
            ctx.apply(tool, p.op, [src.id] if (p.op == "add" and p.what == "all") else None, record=False)
    else:
        _apply_transforms(ctx, p, [T])


@feature("transform", "Transform", category="Pattern", icon="transform", params=[
    P.ref("bodies", "Parts to move", kinds=["body"]),
    P.enum("mode", "Type", [("translate", "Translate by XYZ"), ("along", "Translate along a line"), ("rotate", "Rotate"),
                            ("scale", "Scale"), ("mate", "Mate two faces")], "translate"),
    P.length("dx", "X", "0 mm", show_if={"mode": "translate"}),
    P.length("dy", "Y", "0 mm", show_if={"mode": "translate"}),
    P.length("dz", "Z", "0 mm", show_if={"mode": "translate"}),
    P.ref("direction", "Direction", kinds=["edge", "skedge", "axis", "face", "plane"], max=1, show_if={"mode": "along"}),
    P.length("distance", "Distance", "10 mm", show_if={"mode": "along"}),
    P.ref("axis", "Axis", kinds=["edge", "skedge", "axis", "face"], max=1, show_if={"mode": "rotate"}),
    P.angle("angle", "Angle", "90 deg", show_if={"mode": "rotate"}),
    P.number("factor", "Scale factor", 1.0, min=0.001, max=1000, show_if={"mode": "scale"}),
    P.ref("about", "Scale about a point (blank = the origin)", kinds=["vertex", "skpoint"], max=1, optional=True,
          show_if={"mode": "scale"}),
    P.ref("mate_from", "Face on the part that moves", kinds=["face"], max=1, show_if={"mode": "mate"}),
    P.ref("mate_to", "Face to mate it to", kinds=["face", "plane"], max=1, show_if={"mode": "mate"}),
    P.length("mate_offset", "Gap", "0 mm", show_if={"mode": "mate"}),
    P.boolean("mate_flip", "Flip (same direction instead of facing)", False, show_if={"mode": "mate"}),
    P.boolean("copy", "Copy part", False),
], description="Move, rotate, scale or copy parts, or mate one part's face to another (flat faces meet, round faces line up).")
def transform(ctx, p):
    if p.mode == "translate":
        T = T_translate([p.dx, p.dy, p.dz])
    elif p.mode == "along":
        if not p.direction:
            raise FeatureError("select a direction", "direction")
        d = ctx.direction_of(p.direction[0])
        T = T_translate(d * p.distance)
        if p.bodies:
            c = mass_props(p.bodies[0].body.shape)["com"]
            ctx.info["handles"] = [{"param": "distance", "origin": list(c), "dir": d.tolist(), "min": -1e9}]
    elif p.mode == "scale":
        o = ctx.point_of(p.about[0]) if p.about else np.zeros(3)
        T = np.eye(4)
        T[:3, :3] *= p.factor
        T[:3, 3] = o - p.factor * o
    elif p.mode == "mate":
        if not p.mate_from or not p.mate_to:
            raise FeatureError("select the two faces to mate")
        T = mate_transform(ctx, p.mate_from[0], p.mate_to[0], p.mate_offset, p.mate_flip)
    else:
        if not p.axis:
            raise FeatureError("select an axis", "axis")
        T = T_rotate(ctx.axis_of(p.axis[0]), p.angle)
    for r in p.bodies:
        moved = K.transform_body(r.body, T)
        if p.copy:
            b = ctx.add_body(moved.shape, moved.names, name=r.body.name + " copy", tags=dict(r.body.tags), kind=r.body.kind)
        else:
            ctx.set_body(moved)


@feature("boolean", "Boolean", category="Modify", icon="boolean", params=[
    P.enum("op", "Operation", [("union", "Union"), ("subtract", "Subtract"), ("intersect", "Intersect")], "union", style="tabs"),
    P.ref("targets", "Parts (union: all parts to join; otherwise the parts to keep)", kinds=["body"]),
    P.ref("tools", "Tool parts", kinds=["body"], show_if={"op": ["subtract", "intersect"]}),
    P.boolean("keep_tools", "Keep tools", False, show_if={"op": ["subtract", "intersect"]}),
    P.length("offset", "Offset tools (clearance)", "0 mm", show_if={"op": "subtract"}),
], description="Join parts, subtract parts from others, or keep only where parts overlap.")
def boolean(ctx, p):
    if p.op == "union":
        if len(p.targets) < 2:
            raise FeatureError("select two or more parts to join", "targets")
        first = p.targets[0].body
        for r in p.targets[1:]:
            b = ctx.body(r.body.id)
            ctx.remove_body(b.id)
            ctx.apply(K.Tool(b.shape, b.names), "add", [first.id], record=False)
        return
    if not p.tools:
        raise FeatureError("select tool parts", "tools")
    tids = [r.body.id for r in p.tools]
    for r in p.tools:
        tb = ctx.body(r.body.id)
        shape, names = tb.shape, tb.names
        if p.op == "subtract" and abs(p.offset) > 1e-9:
            from OCP.BRepOffsetAPI import BRepOffsetAPI_MakeOffsetShape
            from OCP.BRepOffset import BRepOffset_Skin
            from OCP.GeomAbs import GeomAbs_Arc
            mk = BRepOffsetAPI_MakeOffsetShape()
            mk.PerformByJoin(shape, p.offset, 1e-4, BRepOffset_Skin, False, False, GeomAbs_Arc)
            if not mk.IsDone():
                raise FeatureError("could not offset the tool")
            shape = mk.Shape()
            names = K.fresh_names(shape, ctx.fid, "offset")
        ctx.apply(K.Tool(shape, names), "remove" if p.op == "subtract" else "intersect",
                  [t.body.id for t in p.targets if t.body.id not in tids], record=False)
    if not p.keep_tools:
        for t in tids:
            ctx.remove_body(t)


TOOL_KINDS = ["plane", "face", "body", "sketch", "skedge", "edge"]


def _split_solid(ctx, body, tool, plane, keep, fid):
    from . import _surf as S
    res, sp = S.split_shape(body.shape, tool)
    names = K.propagate(body.names, body.faces(), sp, res)
    sols = K.solids_of(res)
    if len(sols) < 2:
        return None
    out = []
    for s in sols:
        side = S.side_of(tool, mass_props(s)["com"], plane)
        if (keep == "front" and side < 0) or (keep == "back" and side > 0):
            continue
        nm = {hash(f): names[hash(f)] for f in topo.faces(s) if hash(f) in names}
        K.name_new_faces(s, nm, f"{fid}/split")
        out.append((s, nm))
    return out


def _split_sheet(ctx, body, tool, plane, keep, fid):
    from . import _surf as S
    res, sp = S.split_shape(body.shape, tool)
    names = K.propagate(body.names, body.faces(), sp, res)
    # the pieces still share the cut edges: sort the faces by side first, then take what hangs together on each side
    sides = {1.0: [], -1.0: []}
    for f in topo.faces(res):
        sides[S.side_of(tool, S.centroid(f), plane)].append(f)
    if not sides[1.0] or not sides[-1.0]:
        return None
    out = []
    for side, fs in sides.items():
        if (keep == "front" and side < 0) or (keep == "back" and side > 0):
            continue
        for comp in S.components(K.compound(fs)):
            piece = S.shell_of_faces(comp)
            nm = {hash(f): names[hash(f)] for f in comp if hash(f) in names}
            K.name_new_faces(piece, nm, f"{fid}/split")
            out.append((piece, nm))
    out.sort(key=lambda sn: -K.face_area(sn[0]))
    return out


def _split_curve(ctx, body, tool, plane, keep, fid):
    from . import _surf as S
    res, sp = S.split_shape(body.shape, tool)
    edges = topo.edges(res)
    if len(edges) <= len(body.edges()):
        return None
    groups = {1.0: [], -1.0: []}
    for e in edges:
        groups[S.side_of(tool, S.centroid(e), plane)].append(e)
    out = []
    for side, es in groups.items():
        if not es or (keep == "front" and side < 0) or (keep == "back" and side > 0):
            continue
        for w in S.wires_of_edges(es):
            out.append((w, {}))
    return out


@feature("split", "Split", category="Modify", icon="split", params=[
    P.enum("mode", "Split", [("part", "Part"), ("face", "Face")], "part", style="tabs"),
    P.ref("bodies", "Parts, surfaces or curves to split", kinds=["body"], show_if={"mode": "part"}),
    P.ref("faces", "Faces to split", kinds=["face"], show_if={"mode": "face"}),
    P.ref("plane", "Split with: a plane, faces, a surface, or sketch curves", kinds=TOOL_KINDS),
    P.boolean("extend", "Use the whole surface of the tool face (not just the face)", True),
    P.ref("direction", "Direction for curves (blank = square to their sketch)", kinds=["edge", "skedge", "axis", "face", "plane"],
          max=1, optional=True),
    P.enum("keep", "Keep", [("both", "Both sides"), ("front", "Front (normal side)"), ("back", "Back")], "both",
           show_if={"mode": "part"}),
    P.boolean("keep_tools", "Keep the tool surface", True),
], description="Part: cut parts, surfaces or curves in two with a plane, a face, a surface or sketch curves, and keep "
               "both sides or one. Face: divide faces along where the tool crosses them (the part stays whole), "
               "to give a region its own face for colour, draft, Move face or Delete face.")
def split(ctx, p):
    from . import _surf as S
    from ..engine import BodyRef as _BodyRef
    along = ctx.direction_of(p.direction[0]) if p.direction else None
    tool, plane = S.cutter_from_refs(ctx, p.plane, p.extend, "plane", along)
    tool_ids = {r.body.id for r in p.plane if isinstance(r, _BodyRef)}
    if p.mode == "face":
        if not p.faces:
            e = FeatureError("Select: Faces to split", "faces")
            e.incomplete = True
            raise e
        groups = {}
        for r in p.faces:
            groups.setdefault(r.body.id, []).append(r.face)
        made = 0
        for bid, faces in groups.items():
            body = ctx.body(bid)
            try:
                res, sp, n = S.split_faces(body.shape, faces, tool)
            except K.KernelError as e:
                raise FeatureError(str(e), "plane") from e
            names = K.propagate(body.names, body.faces(), sp, res)
            for f in faces:
                pieces = [m for m in sp.Modified(f)]
                if len(pieces) < 2:
                    raise FeatureError("the tool does not cut all the way across one of the faces (it must reach both "
                                       "sides of the face, or form a closed loop on it)", "plane")
                made += len(pieces)
            if body.kind == "solid":
                sols = K.solids_of(res)
                if len(sols) != 1:
                    raise FeatureError("splitting these faces did not leave one part", "faces")
                shape = sols[0]
            else:
                comps = S.components(res)
                shape = S.shell_of_faces([f for c in comps for f in c]) if len(comps) == 1 else res
            nm = {hash(f): names[hash(f)] for f in topo.faces(shape) if hash(f) in names}
            K.name_new_faces(shape, nm, f"{ctx.fid}/split")
            ctx.set_body(body.with_shape(shape, nm))
        ctx.info["faces"] = made
    else:
        if not p.bodies:
            e = FeatureError("Select: Parts to split", "bodies")
            e.incomplete = True
            raise e
        hit = 0
        for r in p.bodies:
            body = ctx.body(r.body.id)
            if body.id in tool_ids:
                raise FeatureError("a part cannot be split with itself", "plane")
            try:
                fn = {"solid": _split_solid, "surface": _split_sheet, "curve": _split_curve}.get(body.kind)
                if fn is None:
                    raise FeatureError(f"{body.name} cannot be split", "bodies")
                pieces = fn(ctx, body, tool, plane, p.keep, ctx.fid)
            except K.KernelError as e:
                raise FeatureError(str(e), "plane") from e
            if pieces is None:
                continue                                  # the tool misses this one
            hit += 1
            if not pieces:
                ctx.remove_body(body.id)
                continue
            ctx.set_body(body.with_shape(*pieces[0]))
            for s, nm in pieces[1:]:
                ctx.add_body(s, nm, name=K._auto_name(ctx.bodies, body.kind), kind=body.kind,
                             tags=dict(body.tags) if body.kind != "solid" else None)
        if not hit:
            ctx.warn("the tool does not cut through any of the selected parts")
        ctx.info["split"] = hit
    if not p.keep_tools:
        for bid in tool_ids:
            if ctx.bodies.get(bid) is not None and ctx.bodies[bid].kind != "solid":
                ctx.remove_body(bid)


@feature("composite_part", "Composite part", category="Modify", icon="compositepart", params=[
    P.ref("bodies", "Parts, surfaces and curves to group", kinds=["body"]),
    P.boolean("closed", "Closed (the group replaces its parts)", True,
              help="Closed: the parts are used up and the composite is the only entry left (one row in the Parts list, "
                   "one part in an assembly, one line in a bill of materials). Open: the parts stay as they are and "
                   "the composite is listed as well."),
    P.string("part_name", "Name", "Composite 1"),
], description="Group several parts (and surfaces or curves) into one entry that is inserted, moved and exported as "
               "a single part: a purchased sub-assembly, a weldment, a part with its insert.")
def composite_part(ctx, p):
    if len(p.bodies) < 2:
        raise FeatureError("select two or more parts to group", "bodies")
    srcs, seen = [], set()
    for r in p.bodies:
        if r.body.id not in seen:
            seen.add(r.body.id)
            srcs.append(ctx.body(r.body.id))
    names = {}
    for b in srcs:
        names.update(b.names)
    shape = K.compound([b.shape for b in srcs])
    tags = {"composite": [b.name for b in srcs], "closed": bool(p.closed), "no_merge": True}
    mats = {b.tags.get("material") for b in srcs if b.tags.get("material")}
    if len(mats) == 1:
        tags["material"] = mats.pop()
    name = (p.part_name or "").strip() or K._auto_name(ctx.bodies, "composite")
    if name in {b.name for b in ctx.bodies.values()}:
        name = K._auto_name(ctx.bodies, "composite")
    if p.closed:
        for b in srcs:
            ctx.remove_body(b.id)
    ctx.add_body(shape, names, name=name, kind="composite", tags=tags)
    ctx.info.update(parts=len(srcs), volume=round(sum(K.volume(b.shape) for b in srcs if b.kind == "solid"), 6))


@feature("delete_body", "Delete part", category="Modify", icon="delete", params=[
    P.ref("bodies", "Parts to delete", kinds=["body"]),
], description="Remove parts from the model from this point on.")
def delete_body(ctx, p):
    for r in p.bodies:
        ctx.remove_body(r.body.id)


def _rot_between(a, b):
    """4x4 rotation (about the origin) taking unit vector a onto unit vector b by the shortest way."""
    a, b = np.array(a, float), np.array(b, float)
    a, b = a / np.linalg.norm(a), b / np.linalg.norm(b)
    v = np.cross(a, b)
    c = float(a @ b)
    M = np.eye(4)
    if np.linalg.norm(v) < 1e-12:
        if c > 0:
            return M
        # opposite: turn half way round any perpendicular axis
        p = np.cross(a, [1.0, 0, 0]) if abs(a[0]) < 0.9 else np.cross(a, [0, 1.0, 0])
        p /= np.linalg.norm(p)
        M[:3, :3] = 2 * np.outer(p, p) - np.eye(3)
        return M
    K_ = np.array([[0, -v[2], v[1]], [v[2], 0, -v[0]], [-v[1], v[0], 0]])
    M[:3, :3] = np.eye(3) + K_ + K_ @ K_ * (1.0 / (1.0 + c))
    return M


def mate_transform(ctx, src, dst, gap=0.0, flip=False):
    """Transform that brings face `src` onto `dst`: flat faces end up touching (facing each other), a round face
    ends up on the same axis as a round target."""
    si = src.info
    di = dst.info if hasattr(dst, "info") else None
    if di is None:                                  # a construction plane
        pl = ctx.plane_of(dst)
        di = {"type": "plane", "normal": pl.normal.tolist(), "centroid": pl.origin.tolist()}
    if si["type"] == "plane" and di["type"] == "plane":
        n_to = np.array(di["normal"])
        want = n_to if flip else -n_to
        R = _rot_between(si["normal"], want)
        c_from = R[:3, :3] @ np.array(si["centroid"])
        T = R.copy()
        T[:3, 3] = np.array(di["centroid"]) + n_to * gap - c_from
        return T
    if "axis" in si and "axis" in di:
        a_from, a_to = np.array(si["axis"]["dir"]), np.array(di["axis"]["dir"])
        if a_from @ a_to < 0:
            a_from = -a_from
        if flip:
            a_from = -a_from
        R = _rot_between(a_from, a_to)
        o_from = R[:3, :3] @ np.array(si["axis"]["origin"])
        d = np.array(di["axis"]["origin"]) - o_from
        d -= (d @ a_to) * a_to                      # line the axes up, keep the position along the axis
        T = R.copy()
        T[:3, 3] = d + a_to * gap
        return T
    raise FeatureError("mate needs two flat faces, or two round (cylindrical) faces")
