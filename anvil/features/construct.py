"""Construction geometry: planes and axes."""
import numpy as np

from ..engine import FaceRef, PlaneRef, plane_from_face
from ..feature import feature, P, FeatureError
from ..geom import Plane, Axis, unit, T_rotate, apply_T, apply_R


def _tangent_at(edge, point):
    """Unit tangent of an edge at its point nearest to `point`, and that point."""
    from OCP.BRepAdaptor import BRepAdaptor_Curve
    from OCP.BRepExtrema import BRepExtrema_DistShapeShape
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeVertex
    from OCP.gp import gp_Pnt, gp_Vec
    ex = BRepExtrema_DistShapeShape(BRepBuilderAPI_MakeVertex(gp_Pnt(*point)).Vertex(), edge)
    ex.Perform()
    if not ex.IsDone() or ex.NbSolution() < 1:
        raise FeatureError("could not find the point on the curve", "line")
    q = ex.PointOnShape2(1)
    ad = BRepAdaptor_Curve(edge)
    # parameter of the nearest point: sample-refine (the solution may sit on a vertex, which has no parameter)
    us = np.linspace(ad.FirstParameter(), ad.LastParameter(), 400)
    d = [ad.Value(u).Distance(q) for u in us]
    k = int(np.argmin(d))
    lo, hi = us[max(k - 1, 0)], us[min(k + 1, len(us) - 1)]
    for _ in range(40):
        m1, m2 = lo + (hi - lo) / 3, hi - (hi - lo) / 3
        if ad.Value(m1).Distance(q) < ad.Value(m2).Distance(q):
            hi = m2
        else:
            lo = m1
    pt, v = gp_Pnt(), gp_Vec()
    ad.D1((lo + hi) / 2, pt, v)
    t = np.array([v.X(), v.Y(), v.Z()])
    if np.linalg.norm(t) < 1e-12:
        raise FeatureError("the curve has no direction at that point", "line")
    return unit(t), np.array([pt.X(), pt.Y(), pt.Z()])


PLANE_MODES = [("offset", "Offset"), ("mid", "Mid plane"), ("three_point", "Three points"),
               ("normal", "Normal to a curve at a point"), ("angle", "At an angle about a line"),
               ("line_point", "Through a line and a point"), ("parallel_point", "Parallel, through a point"),
               ("tangent", "Tangent to a cylinder")]


@feature("plane", "Plane", category="Construct", icon="plane", params=[
    P.enum("mode", "Plane type", PLANE_MODES, "offset"),
    P.ref("base", "Plane or flat face", kinds=["plane", "face"], max=1, show_if={"mode": ["offset", "angle", "parallel_point"]}),
    P.length("distance", "Offset distance", "10 mm", show_if={"mode": "offset"}),
    P.boolean("flip", "Opposite direction", False, show_if={"mode": "offset"}),
    P.ref("pair", "Two planes or flat faces", kinds=["plane", "face"], max=2, show_if={"mode": "mid"}),
    P.ref("round", "Cylinder or cone face", kinds=["face"], max=1, show_if={"mode": "tangent"}),
    P.ref("points", "Points", kinds=["vertex", "skpoint"], max=3, show_if={"mode": ["three_point", "normal", "line_point", "parallel_point"]}),
    P.ref("side", "Point on the side to touch (optional)", kinds=["vertex", "skpoint"], max=1, optional=True, show_if={"mode": "tangent"}),
    P.ref("line", "Line or curve", kinds=["edge", "skedge", "axis"], max=1, show_if={"mode": ["normal", "angle", "line_point"]}),
    P.angle("angle", "Angle", "45 deg", show_if={"mode": ["angle", "tangent"]}),
], description="A construction plane to sketch on, mirror about or split with: offset, mid plane, three points, normal "
               "to a curve, at an angle, through a line and a point, parallel through a point, or tangent to a cylinder.")
def plane(ctx, p):
    if p.mode == "offset":
        base = ctx.plane_of(p.base[0])
        pl = base.offset(-p.distance if p.flip else p.distance)
        o = np.array(p.base[0].info["centroid"]) if isinstance(p.base[0], FaceRef) else base.origin
        ctx.info["handles"] = [{"param": "distance", "origin": o.tolist(), "dir": (base.normal * (-1 if p.flip else 1)).tolist(),
                                "min": -1e9}]
    elif p.mode == "mid":
        if len(p.pair) < 2:
            raise FeatureError("select two planes or flat faces", "pair")
        a, b = ctx.plane_of(p.pair[0]), ctx.plane_of(p.pair[1])
        pa = a.origin if not isinstance(p.pair[0], FaceRef) else np.array(p.pair[0].info["centroid"])
        pb = b.origin if not isinstance(p.pair[1], FaceRef) else np.array(p.pair[1].info["centroid"])
        na, nb = a.normal, b.normal
        if np.dot(na, nb) < 0:
            nb = -nb
        n = unit(na + nb)
        pl = Plane((pa + pb) / 2, a.x, n)
    elif p.mode == "three_point":
        if len(p.points) < 3:
            raise FeatureError("select three points", "points")
        a, b, c = [ctx.point_of(r) for r in p.points[:3]]
        n = np.cross(b - a, c - a)
        if np.linalg.norm(n) < 1e-9:
            raise FeatureError("the three points are in a line", "points")
        pl = Plane(a, b - a, n)
    elif p.mode == "normal":
        if not p.points or not p.line:
            raise FeatureError("select a point and a line or curve")
        pt = ctx.point_of(p.points[0])
        r = p.line[0]
        if hasattr(r, "edge") and r.info["type"] != "line":
            n, _ = _tangent_at(r.edge, pt)             # a curve: square to it where it passes nearest the point
        else:
            n = ctx.axis_of(r).dir
        pl = Plane(pt, [0, 0, 1] if abs(n[2]) < 0.9 else [1, 0, 0], n)
    elif p.mode == "line_point":
        if not p.points or not p.line:
            raise FeatureError("select a line and a point")
        ax = ctx.axis_of(p.line[0])
        pt = ctx.point_of(p.points[0])
        n = np.cross(ax.dir, pt - ax.origin)
        if np.linalg.norm(n) < 1e-9:
            raise FeatureError("the point is on the line: any plane through the line would do", "points")
        pl = Plane(ax.origin, ax.dir, n)
    elif p.mode == "parallel_point":
        if not p.points:
            raise FeatureError("select a point for the plane to pass through", "points")
        base = ctx.plane_of(p.base[0])
        pt = ctx.point_of(p.points[0])
        pl = Plane(pt, base.x, base.normal)
    elif p.mode == "tangent":
        r = p.round[0]
        i = r.info
        if i["type"] not in ("cylinder", "cone"):
            raise FeatureError("select a cylindrical or conical face", "round")
        o, a = np.array(i["axis"]["origin"]), unit(i["axis"]["dir"])
        mid = np.array(i["centroid"])
        mid = o + a * float((mid - o) @ a)                 # the axis point level with the middle of the face
        ref = np.array([1.0, 0, 0]) if abs(a[0]) < 0.9 else np.array([0, 0, 1.0])
        ref = unit(ref - a * float(ref @ a))
        if p.side:
            v = ctx.point_of(p.side[0]) - mid
            v = v - a * float(v @ a)
            if np.linalg.norm(v) < 1e-9:
                raise FeatureError("the point is on the cylinder's axis: it does not say which side to touch", "side")
            ref = unit(v)
        u = apply_R(T_rotate(Axis(mid, a), p.angle), ref) if abs(p.angle) > 1e-12 else ref
        # the point of the surface on that side, level with the middle of the face, and the surface normal there
        from OCP.BRep import BRep_Tool
        from OCP.GeomAPI import GeomAPI_ProjectPointOnSurf
        from OCP.gp import gp_Pnt
        pn = ctx.k.face_sample(r.face)
        rad = float(np.linalg.norm((pn[0] - o) - a * float((pn[0] - o) @ a))) if pn is not None else i["radius"]
        if pn is not None:
            mid = o + a * float((pn[0] - o) @ a)
        pr = GeomAPI_ProjectPointOnSurf(gp_Pnt(*(mid + u * rad)), BRep_Tool.Surface_s(r.face))
        if pr.NbPoints() < 1:
            raise FeatureError("could not find the tangent point on that face", "round")
        q = pr.NearestPoint()
        touch = np.array([q.X(), q.Y(), q.Z()])
        n = ctx.k.face_normal_at(r.face, touch)
        if n is None:
            raise FeatureError("the face has no normal there", "round")
        if float(n @ u) < 0:
            n = -n                                         # always facing away from the axis
        # seen from outside, the sketch's y runs up the cylinder and its x goes round it
        g = unit(a - n * float(a @ n))
        for k in (2, 1, 0):
            if abs(g[k]) > 1e-9:
                g = g if g[k] > 0 else -g
                break
        pl = Plane(touch, np.cross(g, n), n)
    else:
        if not p.line:
            raise FeatureError("select a line to rotate about", "line")
        base = ctx.plane_of(p.base[0])
        ax = ctx.axis_of(p.line[0])
        T = T_rotate(ax, p.angle)
        pl = Plane(ax.origin, apply_R(T, base.x), apply_R(T, base.normal))
    pl.name = ctx.feature.get("name", "Plane")
    ctx.output_plane(pl)


@feature("axis", "Axis", category="Construct", icon="axis", params=[
    P.ref("from_", "Edge, cylinder, sketch line, or two points", kinds=["edge", "skedge", "face", "vertex", "skpoint"], max=2),
], description="A construction axis to revolve or pattern about.")
def axis(ctx, p):
    if len(p.from_) == 2 and all(r.kind in ("vertex", "skpoint") for r in p.from_):
        a, b = ctx.point_of(p.from_[0]), ctx.point_of(p.from_[1])
        if np.linalg.norm(b - a) < 1e-9:
            raise FeatureError("the two points coincide")
        ctx.output_axis(Axis(a, b - a))
    else:
        ctx.output_axis(ctx.axis_of(p.from_[0]))
