"""3D curves as bodies: fit spline, projected curve, intersection curve, composite curve, bridging curve.

A curve body is `Body(kind="curve")`: a wire.  It is drawn, its edges can be picked, solid features leave it alone,
and one click on it gives the whole curve to Sweep (path, guide), Loft (guides, path), Curve pattern and the surface
tools."""
import numpy as np

from .. import kernel as K
from .. import topo
from . import _surf as S
from ..engine import FaceRef, EdgeRef, BodyRef, SkEdgeRef, SketchRef, SkPointRef, VertexRef, PlaneRef, RegionRef
from ..feature import feature, P, FeatureError
from ..geom import edge_info, unit

CURVES = ["sketch", "skedge", "edge"]
DIRECTION = ["edge", "skedge", "axis", "face", "plane"]


def record_curve(ctx, shape, name=None, tags=None):
    """Add a curve body through ctx.apply (so patterns and mirror can repeat it)."""
    t = {"no_merge": True}
    t.update(tags or {})
    ctx.apply(K.Tool(shape, {}, t), "new", name=name or K._auto_name(ctx.bodies, "curve"))


def _report(ctx, shape):
    ctx.info["length"] = round(S.shape_length(shape), 6)
    ctx.info["edges"] = len(topo.edges(shape))


@feature("spline3d", "3D fit spline", category="Curve", icon="spline3d", params=[
    P.ref("points", "Points to pass through (in order)", kinds=["skpoint", "vertex"]),
    P.boolean("closed", "Closed", False),
    P.ref("start_dir", "Start direction (optional)", kinds=DIRECTION, max=1, optional=True, show_if={"closed": False}),
    P.ref("end_dir", "End direction (optional)", kinds=DIRECTION, max=1, optional=True, show_if={"closed": False}),
], description="A smooth 3D curve through sketch points and vertices, in the order picked: a path for sweeps, a guide "
               "for lofts, an edge for surfaces.")
def spline3d(ctx, p):
    pts = [np.array(r.point, float) for r in p.points]
    if len(pts) < 2:
        e = FeatureError("select at least two points", "points")
        e.incomplete = True
        raise e
    ts = te = None
    if not p.closed:
        if p.start_dir:
            ts = ctx.direction_of(p.start_dir[0])
            if float(ts @ (pts[1] - pts[0])) < 0:
                ts = -ts
        if p.end_dir:
            te = ctx.direction_of(p.end_dir[0])
            if float(te @ (pts[-1] - pts[-2])) < 0:
                te = -te
    try:
        e = S.spline_through(pts, p.closed, ts, te)
    except K.KernelError as ex:
        raise FeatureError(str(ex), "points") from ex
    w = S.wire_of([e])
    _report(ctx, w)
    record_curve(ctx, w, tags={"curve": "spline"})


def _sheets(ctx, refs, param, size):
    """Curves of one sketch swept square to their sketch, both ways."""
    edges, _, plane = S.edges_of_refs(ctx, refs, param)
    if plane is None:
        raise FeatureError("select a sketch or sketch curves (the curve is projected square to its sketch)", param)
    d = plane.normal
    return S.prism_sheet(S.wires_of_edges(edges, param), d * size, ctx.fid, None, back=-d * size).shape, edges, plane


def _faces_shape(ctx, refs, param):
    shapes = []
    for r in refs:
        if isinstance(r, FaceRef):
            shapes.append(r.face)
        elif isinstance(r, BodyRef):
            if r.body.kind == "curve":
                raise FeatureError("select faces, parts, surfaces or planes", param)
            shapes.append(r.body.shape)
        elif isinstance(r, PlaneRef):
            shapes.append(S.big_plane_face(r.plane, ctx.model_size() * 4 + 100.0))
        else:
            raise FeatureError("select faces, parts, surfaces or planes", param)
    if not shapes:
        raise FeatureError("nothing selected", param)
    return shapes[0] if len(shapes) == 1 else K.compound(shapes)


@feature("projected_curve", "Projected curve", category="Curve", icon="projectedcurve", params=[
    P.enum("mode", "Type", [("sketches", "Two sketches"), ("face", "Curve onto faces")], "sketches", style="tabs"),
    P.ref("a", "First sketch (or curves of it)", kinds=["sketch", "skedge"], show_if={"mode": "sketches"}),
    P.ref("b", "Second sketch (or curves of it)", kinds=["sketch", "skedge"], show_if={"mode": "sketches"}),
    P.ref("curves", "Curves to project", kinds=CURVES, show_if={"mode": "face"}),
    P.ref("targets", "Faces, parts or surfaces to project onto", kinds=["face", "body"], show_if={"mode": "face"}),
    P.ref("direction", "Direction (blank = square to the sketch)", kinds=DIRECTION, max=1, optional=True, show_if={"mode": "face"}),
    P.enum("keep", "Keep", [("near", "The nearest piece"), ("all", "Every piece")], "near", show_if={"mode": "face"}),
], description="A 3D curve from flat ones. Two sketches: the curve that looks like the first sketch from its side "
               "and like the second from its side. Curve onto faces: a sketch curve or edge dropped onto faces.")
def projected_curve(ctx, p):
    size = ctx.model_size() * 2 + 100.0
    if p.mode == "sketches":
        sa, ea, pa = _sheets(ctx, p.a, "a", size)
        sb, eb, pb = _sheets(ctx, p.b, "b", size)
        if abs(float(pa.normal @ pb.normal)) > 1 - 1e-9:
            raise FeatureError("the two sketches are parallel: their projections never cross in one curve", "b")
        edges = S.section_edges(sa, sb)
        if not edges:
            raise FeatureError("the two sketches do not overlap when each is looked at from its own side", "b")
        shape = S.curve_shape(edges)
    else:
        if not p.curves or not p.targets:
            raise FeatureError("select curves and the faces to project them onto", "curves" if not p.curves else "targets")
        edges, _, plane = S.edges_of_refs(ctx, p.curves, "curves", faces_too=False)
        if p.direction:
            d = ctx.direction_of(p.direction[0])
        elif plane is not None:
            d = plane.normal
        else:
            raise FeatureError("edges need a direction to project along", "direction")
        wires = S.wires_of_edges(edges, "curves")
        sheet = S.prism_sheet(wires, d * size, ctx.fid, None, back=-d * size).shape
        target = _faces_shape(ctx, p.targets, "targets")
        got = S.section_edges(target, sheet)
        if not got:
            raise FeatureError("the curves miss the selected faces in that direction", "targets")
        ws = S.wires_of_edges(got)
        if p.keep == "near" and len(ws) > 1:
            from OCP.BRepExtrema import BRepExtrema_DistShapeShape
            src = wires[0] if len(wires) == 1 else K.compound(wires)

            def dist(w):
                ex = BRepExtrema_DistShapeShape(w, src)
                ex.Perform()
                return ex.Value() if ex.IsDone() else 1e18
            ds = [dist(w) for w in ws]
            ws = [w for w, x in zip(ws, ds) if x <= min(ds) + 1e-6]
        shape = ws[0] if len(ws) == 1 else K.compound(ws)
    _report(ctx, shape)
    record_curve(ctx, shape, tags={"curve": "projected"})


@feature("intersection_curve", "Intersection curve", category="Curve", icon="intersectioncurve", params=[
    P.ref("a", "First faces, parts, surfaces or planes", kinds=["face", "body", "plane"]),
    P.ref("b", "Second faces, parts, surfaces or planes", kinds=["face", "body", "plane"]),
], description="The curves where two sets of faces cross (surface / surface, surface / part, plane / part).")
def intersection_curve(ctx, p):
    a, b = _faces_shape(ctx, p.a, "a"), _faces_shape(ctx, p.b, "b")
    edges = S.section_edges(a, b)
    if not edges:
        raise FeatureError("the two selections do not cross", "b")
    shape = S.curve_shape(edges)
    _report(ctx, shape)
    ctx.info["pieces"] = len(S.wires_of_edges(edges))
    record_curve(ctx, shape, tags={"curve": "intersection"})


@feature("composite_curve", "Composite curve", category="Curve", icon="compositecurve", params=[
    P.ref("edges", "Edges, sketch curves and curves to join", kinds=["edge", "skedge", "sketch", "body"]),
], description="Join edges, sketch curves and other curves into one curve body, so that a chain of them can be "
               "picked with one click as a sweep path, a loft guide or a pattern path.")
def composite_curve(ctx, p):
    edges, _, _ = S.edges_of_refs(ctx, p.edges, "edges", faces_too=False)
    ws = S.wires_of_edges(edges, "edges")
    if len(ws) > 1:
        ctx.warn(f"the curves form {len(ws)} separate runs: they do not all join end to end")
    shape = ws[0] if len(ws) == 1 else K.compound(ws)
    _report(ctx, shape)
    record_curve(ctx, shape, tags={"curve": "composite"})


MATCH = [("position", "Position"), ("tangent", "Tangent"), ("curvature", "Curvature")]


def _bridge_end(ref, toward, flip):
    """(point, outward tangent or None, curvature vector or None) for one side of a bridging curve: a point, or
    the end of an edge nearer to `toward` (the other end with flip)."""
    if isinstance(ref, (SkPointRef, VertexRef)):
        return np.array(ref.point, float), None, None
    a = S.edge_end(ref.edge, False)
    b = S.edge_end(ref.edge, True)
    pick_b = np.linalg.norm(b[0] - toward) < np.linalg.norm(a[0] - toward)
    if flip:
        pick_b = not pick_b
    return b if pick_b else a


@feature("bridging_curve", "Bridging curve", category="Curve", icon="bridgingcurve", params=[
    P.ref("start", "Start: an edge (its nearer end is used) or a point", kinds=["edge", "skedge", "vertex", "skpoint"], max=1),
    P.ref("end", "End: an edge or a point", kinds=["edge", "skedge", "vertex", "skpoint"], max=1),
    P.enum("match", "Match the edges in", MATCH, "tangent", style="tabs"),
    P.number("start_mag", "Start magnitude", 1.0, min=0.01, max=20, show_if={"match": ["tangent", "curvature"]}),
    P.number("end_mag", "End magnitude", 1.0, min=0.01, max=20, show_if={"match": ["tangent", "curvature"]}),
    P.boolean("start_flip", "Use the other end of the start edge", False),
    P.boolean("end_flip", "Use the other end of the end edge", False),
], description="A curve that joins the ends of two edges smoothly (tangent or curvature-continuous), or runs "
               "between two points.")
def bridging_curve(ctx, p):
    def mid(r):
        if isinstance(r, (SkPointRef, VertexRef)):
            return np.array(r.point, float)
        return np.array(r.info["centroid"], float)
    m0, m1 = mid(p.start[0]), mid(p.end[0])
    p0, t0, k0 = _bridge_end(p.start[0], m1, p.start_flip)
    p1, t1, k1 = _bridge_end(p.end[0], m0, p.end_flip)
    L = float(np.linalg.norm(p1 - p0))
    if L < 1e-9:
        raise FeatureError("the two ends are at the same place", "end")
    order = {"position": 0, "tangent": 1, "curvature": 2}[p.match]
    if order == 0 or (t0 is None and t1 is None):
        from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeEdge
        from OCP.gp import gp_Pnt
        edge = BRepBuilderAPI_MakeEdge(gp_Pnt(*p0), gp_Pnt(*p1)).Edge()
    elif order == 1 or k0 is None or k1 is None:
        a0, a1 = p.start_mag * L / 3, p.end_mag * L / 3
        q1 = p0 + t0 * a0 if t0 is not None else p0 + (p1 - p0) / 3
        q2 = p1 + t1 * a1 if t1 is not None else p1 - (p1 - p0) / 3
        edge = S.bezier_edge([p0, q1, q2, p1])
    else:
        a0, a1 = p.start_mag * L / 5, p.end_mag * L / 5
        q1 = p0 + t0 * a0
        q2 = p0 + t0 * (2 * a0) + k0 * (1.25 * a0 * a0)
        q4 = p1 + t1 * a1
        q3 = p1 + t1 * (2 * a1) + k1 * (1.25 * a1 * a1)
        edge = S.bezier_edge([p0, q1, q2, q3, q4, p1])
    w = S.wire_of([edge])
    _report(ctx, w)
    ctx.info["ends"] = [p0.round(6).tolist(), p1.round(6).tolist()]
    record_curve(ctx, w, tags={"curve": "bridge"})
