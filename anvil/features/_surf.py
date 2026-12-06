"""Shared geometry for surface and curve features (surface bodies are shells / faces, curve bodies are wires).

Everything here works on OpenCascade shapes and returns `kernel.Tool`s (a shape plus persistent face names) or plain
shapes; the features in surface.py / curves.py / solids.py turn them into bodies."""
from __future__ import annotations

import math

import numpy as np
from OCP.BRep import BRep_Tool, BRep_Builder
from OCP.BRepAdaptor import BRepAdaptor_Curve, BRepAdaptor_Surface, BRepAdaptor_CompCurve
from OCP.BRepAlgoAPI import BRepAlgoAPI_Section, BRepAlgoAPI_Splitter
from OCP.BRepBuilderAPI import (BRepBuilderAPI_MakeEdge, BRepBuilderAPI_MakeFace, BRepBuilderAPI_MakeWire,
                                BRepBuilderAPI_Sewing, BRepBuilderAPI_MakeSolid, BRepBuilderAPI_MakeVertex,
                                BRepBuilderAPI_Copy, BRepBuilderAPI_Transform)
from OCP.BRepOffsetAPI import BRepOffsetAPI_MakePipe, BRepOffsetAPI_ThruSections, BRepOffsetAPI_MakePipeShell
from OCP.BRepPrimAPI import BRepPrimAPI_MakePrism, BRepPrimAPI_MakeRevol
from OCP.BRepTools import BRepTools
from OCP.GCPnts import GCPnts_AbscissaPoint
from OCP.GeomAbs import GeomAbs_C0, GeomAbs_G1, GeomAbs_G2
from OCP.TopAbs import (TopAbs_FACE, TopAbs_EDGE, TopAbs_VERTEX, TopAbs_SHELL, TopAbs_WIRE, TopAbs_REVERSED,
                        TopAbs_SOLID, TopAbs_COMPOUND)
from OCP.TopExp import TopExp_Explorer
from OCP.TopoDS import TopoDS, TopoDS_Shell, TopoDS_Compound
from OCP.gp import gp_Pnt, gp_Vec, gp_Dir

from .. import kernel as K
from .. import topo
from ..feature import FeatureError
from ..geom import Axis, Plane, face_info, edge_info, vertex_point, bbox, unit, v3, gp_trsf, mass_props


# --------------------------------------------------------------------------- selections -> edges, wires
def edges_of_refs(ctx, refs, param=None, faces_too=True):
    """The curves a selection stands for.  Returns (edges, sketch_edges for naming, plane or None).

    A sketch gives all its curves, a region or a flat face its outline, an edge of a curve body the whole curve."""
    from ..engine import SketchRef, SkEdgeRef, EdgeRef, RegionRef, FaceRef, BodyRef
    edges, seen, sk_edges, plane = [], set(), {}, None

    def add(es):
        for e in es:
            if hash(e) not in seen:
                seen.add(hash(e))
                edges.append(e)
    for r in refs:
        if isinstance(r, SketchRef):
            if not r.sketch.edges:
                raise FeatureError("the sketch has no curves", param)
            add(r.sketch.edges.values())
            sk_edges.update(r.sketch.edges)
            plane = plane or r.sketch.plane
        elif isinstance(r, SkEdgeRef):
            add([r.edge])
            sk_edges[r.eid] = r.edge
            plane = plane or r.sketch.plane
        elif isinstance(r, RegionRef):
            add(topo.edges(r.region.face))
            sk_edges.update(r.sketch.edges)
            plane = plane or r.sketch.plane
        elif isinstance(r, EdgeRef):
            add(r.body.edges() if r.body.kind == "curve" else [r.edge])
        elif isinstance(r, BodyRef) and r.body.kind == "curve":
            add(r.body.edges())
        elif isinstance(r, FaceRef) and faces_too:
            add(topo.edges(r.face))
        else:
            raise FeatureError("select sketch curves, a sketch, edges or a curve", param)
    if not edges:
        raise FeatureError("nothing selected", param)
    return edges, sk_edges, plane


def wires_of_edges(edges, param=None):
    """Chain edges end to end.  Returns a list of TopoDS_Wire (one per connected run)."""
    from build123d import Wire, Edge
    try:
        ws = Wire.combine([Edge(e) for e in edges])
    except Exception as e:  # noqa: BLE001
        raise FeatureError("the curves could not be joined into a path", param) from e
    return [w.wrapped for w in ws]


def one_wire(edges, param=None, what="path"):
    ws = wires_of_edges(edges, param)
    if len(ws) != 1:
        raise FeatureError(f"the {what} curves are not connected end to end", param)
    return ws[0]


def wire_length(wire):
    cc = BRepAdaptor_CompCurve(wire, False)
    return GCPnts_AbscissaPoint.Length_s(cc, cc.FirstParameter(), cc.LastParameter())


def edge_length(edge):
    """Arc length of an edge, integrated adaptively (exact to 1e-9 mm also on ellipses and splines)."""
    try:
        return float(GCPnts_AbscissaPoint.Length_s(BRepAdaptor_Curve(edge), 1e-9))
    except Exception:  # noqa: BLE001
        return K._edge_len(edge)


def shape_length(shape):
    return sum(edge_length(e) for e in topo.edges(shape))


def wire_ends(wire):
    """(start point, end point, closed) of a wire."""
    cc = BRepAdaptor_CompCurve(wire, False)
    a, b = cc.Value(cc.FirstParameter()), cc.Value(cc.LastParameter())
    a, b = np.array([a.X(), a.Y(), a.Z()]), np.array([b.X(), b.Y(), b.Z()])
    return a, b, bool(np.linalg.norm(a - b) < 1e-7)


def wire_eval(wire, n):
    """n points and unit tangents spread evenly by arc length along a wire."""
    cc = BRepAdaptor_CompCurve(wire, False)
    u0, u1 = cc.FirstParameter(), cc.LastParameter()
    L = GCPnts_AbscissaPoint.Length_s(cc, u0, u1)
    out = []
    for k in range(n):
        s = L * k / max(n - 1, 1)
        ap = GCPnts_AbscissaPoint(cc, s, u0)
        u = ap.Parameter() if ap.IsDone() else u0 + (u1 - u0) * k / max(n - 1, 1)
        q, v = gp_Pnt(), gp_Vec()
        cc.D1(u, q, v)
        t = np.array([v.X(), v.Y(), v.Z()])
        ln = np.linalg.norm(t)
        out.append((np.array([q.X(), q.Y(), q.Z()]), t / ln if ln > 1e-12 else t))
    return out, L


def edge_end(edge, at_end):
    """(point, unit tangent pointing out of the edge, curvature vector) at one end of an edge."""
    ad = BRepAdaptor_Curve(edge)
    u = ad.LastParameter() if at_end else ad.FirstParameter()
    p, d1, d2 = gp_Pnt(), gp_Vec(), gp_Vec()
    ad.D2(u, p, d1, d2)
    t = np.array([d1.X(), d1.Y(), d1.Z()])
    a = np.array([d2.X(), d2.Y(), d2.Z()])
    sp = np.linalg.norm(t)
    tu = t / sp if sp > 1e-12 else t
    kv = (a - (a @ tu) * tu) / (sp * sp) if sp > 1e-12 else np.zeros(3)       # curvature vector
    return np.array([p.X(), p.Y(), p.Z()]), (tu if at_end else -tu), kv


# --------------------------------------------------------------------------- bodies
def add_surface(ctx, tool_or_shape, names=None, name=None, tags=None):
    """Add a surface body (a face, a shell, or several)."""
    if isinstance(tool_or_shape, K.Tool):
        shape, names = tool_or_shape.shape, tool_or_shape.names
    else:
        shape = tool_or_shape
    nm = name or K._auto_name(ctx.bodies, "surface")
    return ctx.add_body(shape, names, name=nm, kind="surface", tags=tags or {})


def add_curve(ctx, wire, name=None, tags=None):
    """Add a curve body (a wire, or a compound of edges)."""
    t = {"no_merge": True}
    t.update(tags or {})
    return ctx.add_body(wire, name=name or K._auto_name(ctx.bodies, "curve"), kind="curve", tags=t)


def record_surface(ctx, tool: K.Tool, name=None, tags=None):
    """Add a surface through ctx.apply, so that feature patterns and mirror can repeat it."""
    tool.tags = dict(tags or {})
    return ctx.apply(tool, "new", name=name or K._auto_name(ctx.bodies, "surface"))


def shells_of(shape):
    out = []
    ex = TopExp_Explorer(shape, TopAbs_SHELL)
    while ex.More():
        out.append(TopoDS.Shell(ex.Current()))
        ex.Next()
    return out


def free_edges(shape):
    """Edges that belong to exactly one face (the open boundary of a surface)."""
    from OCP.TopExp import TopExp
    m = K._AncMap()
    TopExp.MapShapesAndAncestors_s(shape, TopAbs_EDGE, TopAbs_FACE, m)
    out = []
    for i in range(1, m.Extent() + 1):
        e = TopoDS.Edge(m.FindKey(i))
        if m.FindFromIndex(i).Size() == 1 and not BRep_Tool.Degenerated_s(e) and not _is_seam(e, m.FindFromIndex(i)):
            out.append(e)
    return out


def _is_seam(edge, faces):
    for f in faces:
        try:
            if BRep_Tool.IsClosed_s(edge, TopoDS.Face(f)):
                return True
        except Exception:  # noqa: BLE001
            pass
    return False


def area(shape):
    return K.face_area(shape)


# --------------------------------------------------------------------------- sheets from curves
def _name_generated(mk, edges, names, fid, sk_edges, role="side"):
    for e in edges:
        ent = K._entity_for_edge(e, sk_edges) if sk_edges else None
        try:
            gen = list(mk.Generated(e))
        except Exception:  # noqa: BLE001
            gen = []
        for g in gen:
            if g.ShapeType() == TopAbs_FACE:
                names[hash(g)] = f"{fid}/{role}/{ent}" if ent else f"{fid}/{role}"


def _sheet_tool(shapes, names, fid, role="side"):
    shape = shapes[0] if len(shapes) == 1 else K.compound(shapes)
    K.name_new_faces(shape, names, f"{fid}/{role}")
    return K.Tool(shape, names)


def prism_sheet(wires, vec, fid, sk_edges=None, back=None) -> K.Tool:
    """Extrude wires (open or closed) along vec into surfaces, no caps.  back = distance vector the other way."""
    vec = v3(vec)
    shapes, names = [], {}
    for w in wires:
        base, moved = w, None
        v = vec
        if back is not None:
            tr = np.eye(4)
            tr[:3, 3] = v3(back)
            moved = BRepBuilderAPI_Transform(w, gp_trsf(tr), True)
            base = moved.Shape()
            v = vec - v3(back)
        if np.linalg.norm(v) < 1e-9:
            raise K.KernelError("extrude depth is zero")
        mk = BRepPrimAPI_MakePrism(base, gp_Vec(*v), True)
        mk.Build()
        for e0 in topo.edges(w):
            ent = K._entity_for_edge(e0, sk_edges) if sk_edges else None
            e = moved.ModifiedShape(e0) if moved is not None else e0
            for g in mk.Generated(e):
                if g.ShapeType() == TopAbs_FACE:
                    names[hash(g)] = f"{fid}/side/{ent}" if ent else f"{fid}/side"
        shapes.append(mk.Shape())
    return _sheet_tool(shapes, names, fid)


def revolve_sheet(wires, axis: Axis, angle_deg, fid, sk_edges=None, start_deg=0.0) -> K.Tool:
    from ..geom import T_rotate
    shapes, names = [], {}
    full = abs(abs(angle_deg) - 360.0) < 1e-9
    for w in wires:
        base = w
        if abs(start_deg) > 1e-12:
            base = BRepBuilderAPI_Transform(w, gp_trsf(T_rotate(axis, start_deg)), True).Shape()
        mk = BRepPrimAPI_MakeRevol(base, axis.gp_ax1(), True) if full else \
            BRepPrimAPI_MakeRevol(base, axis.gp_ax1(), math.radians(angle_deg), True)
        mk.Build()
        if not mk.IsDone():
            raise K.KernelError("revolve failed (does the curve cross the axis?)")
        _name_generated(mk, topo.edges(base), names, fid, sk_edges)
        s = mk.Shape()
        if not topo.faces(s):
            raise K.KernelError("revolve produced no surface (is the curve on the axis?)")
        shapes.append(s)
    return _sheet_tool(shapes, names, fid)


def sweep_sheet(wires, path_wire, fid, sk_edges=None) -> K.Tool:
    shapes, names = [], {}
    for w in wires:
        try:
            mk = BRepOffsetAPI_MakePipe(path_wire, w)
            mk.Build()
            s = mk.Shape()
        except Exception as e:  # noqa: BLE001
            raise K.KernelError(f"sweep failed: {e}") from e
        if not topo.faces(s) or not K.is_valid(s):
            raise K.KernelError("sweep produced invalid geometry (path too tight for the profile?)")
        _name_generated(mk, topo.edges(w), names, fid, sk_edges, "sweep")
        shapes.append(s)
    return _sheet_tool(shapes, names, fid, "sweep")


def loft_sheet(sections, fid, ruled=False) -> K.Tool:
    """A surface through wires (all open or all closed) and, at the ends, points."""
    mk = BRepOffsetAPI_ThruSections(False, ruled, 1e-6)
    for w in sections:
        if w.ShapeType() == TopAbs_VERTEX:
            mk.AddVertex(TopoDS.Vertex(w))
        else:
            mk.AddWire(TopoDS.Wire(w))
    mk.CheckCompatibility(True)
    try:
        mk.Build()
        ok = mk.IsDone()
    except Exception:  # noqa: BLE001
        ok = False
    if not ok or not topo.faces(mk.Shape()):
        raise K.KernelError("loft failed (are the profiles in order, and all open or all closed?)")
    s = mk.Shape()
    return K.Tool(s, K.name_new_faces(s, {}, f"{fid}/side"))


# --------------------------------------------------------------------------- sewing, closing
def sew(shapes, tol=1e-6):
    """Sew faces / shells that share boundaries.  Returns (shape, sewing object for history)."""
    sw = BRepBuilderAPI_Sewing(tol)
    for s in shapes:
        sw.Add(s)
    sw.Perform()
    return sw.SewedShape(), sw


def sew_named(parts, tol, fid, role="face"):
    """Sew [(shape, names)] into one surface, carrying face names.  Returns (shape, names, free edge count)."""
    sh, sw = sew([s for s, _ in parts], tol)
    res = {hash(f) for f in topo.faces(sh)}
    names = {}
    for s, nm in parts:
        for f in topo.faces(s):
            n = nm.get(hash(f))
            if n is None:
                continue
            m = f
            try:
                if sw.IsModifiedSubShape(f):
                    m = sw.ModifiedSubShape(f)
                elif sw.IsModified(f):
                    m = sw.Modified(f)
            except Exception:  # noqa: BLE001
                m = f
            if hash(m) in res:
                names.setdefault(hash(m), n)
    K.name_new_faces(sh, names, f"{fid}/{role}")
    return sh, names, len(free_edges(sh))


def solid_from_closed(shape):
    """A solid from a closed shell (or None when the shape is not one closed shell)."""
    shells = shells_of(shape)
    if len(shells) != 1 or free_edges(shells[0]):
        return None
    try:
        solid = BRepBuilderAPI_MakeSolid(shells[0]).Solid()
    except Exception:  # noqa: BLE001
        return None
    if K.volume(solid) < 0:
        solid.Reverse()
    if not K.is_valid(solid):
        from OCP.ShapeFix import ShapeFix_Solid
        try:
            fx = ShapeFix_Solid(solid)
            fx.Perform()
            sols = K.solids_of(fx.Solid())
            if len(sols) == 1 and K.is_valid(sols[0]):
                solid = sols[0]
                if K.volume(solid) < 0:
                    solid.Reverse()
        except Exception:  # noqa: BLE001
            pass
    return solid if K.is_valid(solid) and K.volume(solid) > 1e-12 else None


def components(shape):
    """Connected pieces of a surface (faces joined through shared edges): list of face lists."""
    from OCP.TopExp import TopExp
    faces = topo.faces(shape)
    idx = {hash(f): i for i, f in enumerate(faces)}
    parent = list(range(len(faces)))

    def find(a):
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a
    m = K._AncMap()
    TopExp.MapShapesAndAncestors_s(shape, TopAbs_EDGE, TopAbs_FACE, m)
    for i in range(1, m.Extent() + 1):
        fs = [idx[hash(f)] for f in m.FindFromIndex(i) if hash(f) in idx]
        for a in fs[1:]:
            ra, rb = find(fs[0]), find(a)
            if ra != rb:
                parent[rb] = ra
    groups = {}
    for i, f in enumerate(faces):
        groups.setdefault(find(i), []).append(f)
    return list(groups.values())


def shell_of_faces(faces):
    """A shell (or a single face) made of faces that already share their edges."""
    if len(faces) == 1:
        return faces[0]
    sh = TopoDS_Shell()
    b = BRep_Builder()
    b.MakeShell(sh)
    for f in faces:
        b.Add(sh, f)
    return sh


# --------------------------------------------------------------------------- tools to cut with
def big_plane_face(plane: Plane, size=1e5):
    return BRepBuilderAPI_MakeFace(plane.gp_pln(), -size, size, -size, size).Face()


def extended_surface_face(face, size=1e4):
    """A face on the same surface as `face`, as large as the surface allows (planes, cylinders... grow; a spline
    surface is extended tangentially by 25 % of its size)."""
    i = face_info(face)
    surf = BRep_Tool.Surface_s(face)
    if i["type"] == "plane":
        from OCP.gp import gp_Pln
        return BRepBuilderAPI_MakeFace(gp_Pln(gp_Pnt(*i["origin"]), gp_Dir(*i["normal"])), -size, size, -size, size).Face()
    u0, u1, v0, v1 = surf.Bounds()
    if all(abs(x) < 1e90 for x in (u0, u1, v0, v1)):
        fu0, fu1, fv0, fv1 = BRepTools.UVBounds_s(face)
        # a bounded (spline) surface: grow it past its edges where the face reaches them
        from OCP.BRepLib import BRepLib
        from OCP.TopoDS import TopoDS_Face
        bb = bbox(face)
        ext = 0.25 * float(np.linalg.norm(np.array(bb[1]) - np.array(bb[0]))) + 1.0
        out = TopoDS_Face()
        try:
            BRepLib.ExtendFace_s(face, ext, not surf.IsUClosed(), not surf.IsUClosed(), not surf.IsVClosed(),
                                 not surf.IsVClosed(), out)
            if not out.IsNull():
                return out
        except Exception:  # noqa: BLE001
            pass
        return BRepBuilderAPI_MakeFace(surf, u0, u1, v0, v1, 1e-6).Face()
    lim = lambda a: max(min(a, size), -size)  # noqa: E731
    return BRepBuilderAPI_MakeFace(surf, lim(u0), lim(u1), lim(v0), lim(v1), 1e-6).Face()


def cutter_from_refs(ctx, refs, extend=True, param="tool", along=None):
    """The sheet(s) a selection cuts with: a plane, faces (extended to their whole surface unless extend is off),
    a surface body, or sketch curves / edges swept along `along` (default: the sketch normal).
    Returns (shape, plane or None)."""
    from ..engine import PlaneRef, FaceRef, BodyRef, SketchRef, SkEdgeRef, EdgeRef, RegionRef
    shapes, plane = [], None
    curve_refs = []
    for r in refs:
        if isinstance(r, PlaneRef):
            plane = r.plane
            shapes.append(big_plane_face(r.plane))
        elif isinstance(r, FaceRef):
            if r.info["type"] == "plane":
                plane = plane or ctx.plane_of(r)
            shapes.append(extended_surface_face(r.face) if extend else r.face)
        elif isinstance(r, BodyRef):
            if r.body.kind == "curve":
                curve_refs.append(r)
            elif r.body.kind == "surface":
                shapes += ([extended_surface_face(f) for f in r.body.faces()] if extend and len(r.body.faces()) == 1
                           else [r.body.shape])
            else:
                shapes.append(r.body.shape)
        elif isinstance(r, (SketchRef, SkEdgeRef, EdgeRef, RegionRef)):
            curve_refs.append(r)
        else:
            raise FeatureError("select a plane, faces, a surface, or sketch curves to cut with", param)
    if curve_refs:
        edges, _, sk_plane = edges_of_refs(ctx, curve_refs, param)
        d = unit(along) if along is not None else (sk_plane.normal if sk_plane is not None else None)
        if d is None:
            raise FeatureError("edges need a direction to cut along: select one under \"Direction\"", "direction")
        size = ctx.model_size() * 2 + 100.0
        shapes.append(prism_sheet(wires_of_edges(edges, param), d * size, ctx.fid, None, back=-d * size).shape)
    if not shapes:
        raise FeatureError("select something to cut with", param)
    if len(refs) != 1:
        plane = None
    return (shapes[0] if len(shapes) == 1 else K.compound(shapes)), plane


def side_of(tool_shape, point, plane=None):
    """+1 when the point is on the side the cutting sheet's normal points to, -1 on the other."""
    p = np.asarray(point, float)
    if plane is not None:
        return 1.0 if float((p - plane.origin) @ plane.normal) >= 0 else -1.0
    from OCP.BRepExtrema import BRepExtrema_DistShapeShape
    ex = BRepExtrema_DistShapeShape(BRepBuilderAPI_MakeVertex(gp_Pnt(*p)).Vertex(), tool_shape)
    ex.Perform()
    if not ex.IsDone() or ex.NbSolution() < 1:
        return 1.0
    q = ex.PointOnShape2(1)
    qv = np.array([q.X(), q.Y(), q.Z()])
    best = None
    for f in topo.faces(tool_shape):
        if K._point_on_face(f, qv, 1e-5):
            best = f
            break
    if best is None:
        return 1.0
    n = K.face_normal_at(best, qv)
    if n is None:
        return 1.0
    return 1.0 if float((p - qv) @ n) >= 0 else -1.0


def split_shape(shape, tool_shape):
    """Cut a shape with sheets.  Returns (result shape, the Splitter for history)."""
    sp = BRepAlgoAPI_Splitter()
    sp.SetArguments(K._list([shape]))
    sp.SetTools(K._list([tool_shape]))
    sp.SetFuzzyValue(1e-6)
    sp.SetNonDestructive(True)
    sp.Build()
    if not sp.IsDone() or (hasattr(sp, "HasErrors") and sp.HasErrors()):
        raise K.KernelError("the split failed")
    return sp.Shape(), sp


def section_edges(a, b):
    """Curves where two shapes meet (their faces cross)."""
    s = BRepAlgoAPI_Section(a, b, False)
    s.Approximation(False)
    s.ComputePCurveOn1(True)
    s.Build()
    if not s.IsDone():
        return []
    return topo.edges(s.Shape())


def centroid(shape):
    """Centre of a solid (by volume), a surface (by area) or a curve (by length)."""
    from OCP.GProp import GProp_GProps
    from OCP.BRepGProp import BRepGProp
    p = GProp_GProps()
    if K.solids_of(shape):
        BRepGProp.VolumeProperties_s(shape, p)
    elif topo.faces(shape):
        BRepGProp.SurfaceProperties_s(shape, p)
    else:
        BRepGProp.LinearProperties_s(shape, p)
    c = p.CentreOfMass()
    return np.array([c.X(), c.Y(), c.Z()])


# --------------------------------------------------------------------------- curves
def spline_through(points, closed=False, t_start=None, t_end=None):
    """An interpolating B-spline edge through 3D points (optional end tangents)."""
    from OCP.GeomAPI import GeomAPI_Interpolate
    from OCP.collections import HArray1_gp_Pnt, Array1_gp_Vec, HArray1_bool
    pts = [np.asarray(p, float) for p in points]
    if closed and np.linalg.norm(pts[0] - pts[-1]) < 1e-9:
        pts = pts[:-1]
    for a, b in zip(pts, pts[1:]):
        if np.linalg.norm(a - b) < 1e-9:
            raise K.KernelError("two neighbouring points of the spline coincide")
    if len(pts) < 2 or (closed and len(pts) < 3):
        raise K.KernelError("a spline needs at least two points (three when closed)")
    arr = HArray1_gp_Pnt(1, len(pts))
    for i, p in enumerate(pts):
        arr.SetValue(i + 1, gp_Pnt(*p))
    ip = GeomAPI_Interpolate(arr, bool(closed), 1e-7)
    if not closed and (t_start is not None or t_end is not None):
        if t_start is not None and t_end is not None:
            ip.Load(gp_Vec(*unit(t_start)), gp_Vec(*unit(t_end)), True)
        else:
            tv = Array1_gp_Vec(1, len(pts))
            fl = HArray1_bool(1, len(pts))
            for i in range(1, len(pts) + 1):
                tv.SetValue(i, gp_Vec(1, 0, 0))
                fl.SetValue(i, False)
            if t_start is not None:
                tv.SetValue(1, gp_Vec(*unit(t_start)))
                fl.SetValue(1, True)
            if t_end is not None:
                tv.SetValue(len(pts), gp_Vec(*unit(t_end)))
                fl.SetValue(len(pts), True)
            ip.Load(tv, fl, True)
    ip.Perform()
    if not ip.IsDone():
        raise K.KernelError("could not fit a spline through these points")
    return BRepBuilderAPI_MakeEdge(ip.Curve()).Edge()


def bezier_edge(poles):
    from OCP.Geom import Geom_BezierCurve
    from OCP.collections import Array1_gp_Pnt
    arr = Array1_gp_Pnt(1, len(poles))
    for i, p in enumerate(poles):
        arr.SetValue(i + 1, gp_Pnt(*p))
    return BRepBuilderAPI_MakeEdge(Geom_BezierCurve(arr)).Edge()


def wire_of(edges):
    mk = BRepBuilderAPI_MakeWire()
    for e in edges:
        mk.Add(e)
    if not mk.IsDone():
        raise K.KernelError("the curves do not join up")
    return mk.Wire()


def curve_shape(edges):
    """One wire when the edges chain up, otherwise a compound of wires."""
    ws = wires_of_edges(edges)
    return ws[0] if len(ws) == 1 else K.compound(ws)


# --------------------------------------------------------------------------- sweeps with twist, scale and a guide
def _rot_between(a, b):
    from .pattern import _rot_between as rb
    return rb(a, b)[:3, :3]


def _rot_about(axis, deg):
    a = unit(axis)
    c, s = math.cos(math.radians(deg)), math.sin(math.radians(deg))
    Kx = np.array([[0, -a[2], a[1]], [a[2], 0, -a[0]], [-a[1], a[0], 0]])
    return np.eye(3) * c + s * Kx + (1 - c) * np.outer(a, a)


def _similarity(shape, M, t):
    """Copy of a shape moved by x -> M x + t, where M is a rotation times a uniform scale."""
    from OCP.gp import gp_Trsf
    sc = float(np.cbrt(np.linalg.det(M)))
    R = M / sc
    tr = gp_Trsf()
    tr.SetValues(R[0, 0], R[0, 1], R[0, 2], t[0], R[1, 0], R[1, 1], R[1, 2], t[1], R[2, 0], R[2, 1], R[2, 2], t[2])
    if abs(sc - 1.0) > 1e-12:
        s2 = gp_Trsf()
        s2.SetScaleFactor(sc)
        tr = tr.Multiplied(s2)
    return BRepBuilderAPI_Transform(shape, tr, True).Shape()


def _guide_hit(guide_cc, p, t, want):
    """Where the guide crosses the plane through p square to t (the crossing nearest to `want`), or None."""
    u0, u1 = guide_cc.FirstParameter(), guide_cc.LastParameter()
    n = 240
    us = np.linspace(u0, u1, n + 1)

    def pt(u):
        q = guide_cc.Value(float(u))
        return np.array([q.X(), q.Y(), q.Z()])

    def f(u):
        return float((pt(u) - p) @ t)
    vals = [f(u) for u in us]
    best, bd = None, 1e18
    for i in range(n):
        a, b = vals[i], vals[i + 1]
        if abs(a) < 1e-10:
            cand = us[i]
        elif a * b < 0:
            lo, hi, flo = us[i], us[i + 1], a
            for _ in range(60):
                mid = 0.5 * (lo + hi)
                fm = f(mid)
                if flo * fm <= 0:
                    hi = mid
                else:
                    lo, flo = mid, fm
            cand = 0.5 * (lo + hi)
        elif i == n - 1 and abs(b) < 1e-10:
            cand = us[n]
        else:
            continue
        q = pt(cand)
        d = float(np.linalg.norm(q - want))
        if d < bd:
            best, bd = q, d
    return best


def sweep_stations(path_wire, near, twist_deg=0.0, scale_end=1.0, guide_wire=None, fixed=False):
    """Placements of a profile along a path: [(M 3x3, t)] so that a profile point x goes to M x + t.

    The path starts at its end nearer to `near` (the profile).  The frame follows the path without rolling (a
    rotation-minimising frame); twist turns it steadily about the path, scale grows it steadily, and a guide curve
    both turns and scales it so that the profile keeps touching the guide."""
    a, b, closed = wire_ends(path_wire)
    if closed and (abs(twist_deg) > 1e-9 or abs(scale_end - 1) > 1e-9 or guide_wire is not None):
        raise K.KernelError("twist, scale and a guide curve need an open path")
    coarse, L = wire_eval(path_wire, 241)
    if L < 1e-9:
        raise K.KernelError("the path has no length")
    turn, worst = 0.0, 0.0
    for (_, t0), (_, t1) in zip(coarse, coarse[1:]):
        ang = math.degrees(math.acos(max(-1.0, min(1.0, float(t0 @ t1)))))
        turn += ang
        worst = max(worst, ang)
    if worst > 25.0:
        raise K.KernelError("the path has a sharp corner: twist, scale and guide curves need a smooth path")
    n = int(min(400, max(16, math.ceil(abs(twist_deg) / 7.5), math.ceil(turn / 6.0)))) + 1
    st, _ = wire_eval(path_wire, n)
    rev = (not closed) and np.linalg.norm(np.asarray(near) - b) < np.linalg.norm(np.asarray(near) - a)
    if rev:
        st = [(p, -t) for p, t in reversed(st)]
    p0, t0 = st[0]
    g0, gcc = None, None
    if guide_wire is not None:
        gcc = BRepAdaptor_CompCurve(guide_wire, False)
        q0 = _guide_hit(gcc, p0, t0, p0)
        if q0 is None or np.linalg.norm(q0 - p0) < 1e-7:
            raise K.KernelError("the guide curve must start level with the profile, away from the path")
        g0 = q0 - p0
    out = []
    R = np.eye(3)
    prev = t0
    for k, (pk, tk) in enumerate(st):
        if k:
            R = _rot_between(prev, tk) @ R
            prev = tk
        f = k / (n - 1)
        M = np.eye(3) if fixed else R.copy()
        sc = 1.0 + (scale_end - 1.0) * f
        if abs(twist_deg) > 1e-12:
            M = M @ _rot_about(t0, twist_deg * f)
        if gcc is not None:
            want = pk + M @ g0 * sc
            q = _guide_hit(gcc, pk, tk, want)
            if q is None:
                raise K.KernelError("the guide curve does not run the whole length of the path")
            gk = q - pk
            cur = M @ g0
            cur_u, gk_u = unit(cur - (cur @ tk) * tk), unit(gk - (gk @ tk) * tk)
            ang = math.degrees(math.atan2(float(np.cross(cur_u, gk_u) @ tk), float(cur_u @ gk_u)))
            if not fixed:
                M = _rot_about(tk, ang) @ M
            sc = float(np.linalg.norm(gk) / np.linalg.norm(g0))
        if sc <= 1e-9:
            raise K.KernelError("the profile shrinks to nothing along the path")
        M = M * sc
        out.append((M, pk - M @ p0))
    return out


def sectioned_sweep(wire, stations, solid: bool):
    """Loft one wire through its placements along a path.  Returns the ThruSections builder (built)."""
    mk = BRepOffsetAPI_ThruSections(solid, False, 1e-6)
    mk.CheckCompatibility(False)
    for M, t in stations:
        w = _similarity(wire, M, t)
        mk.AddWire(TopoDS.Wire(w))
    try:
        mk.Build()
        ok = mk.IsDone()
    except Exception:  # noqa: BLE001
        ok = False
    if not ok:
        raise K.KernelError("the sweep could not be built (path too tight for the profile?)")
    return mk


def face_wires(face):
    """(outer wire, [inner wires]) of a face."""
    outer = BRepTools.OuterWire_s(face)
    inner = []
    ex = TopExp_Explorer(face, TopAbs_WIRE)
    while ex.More():
        if not ex.Current().IsSame(outer):
            inner.append(TopoDS.Wire(ex.Current()))
        ex.Next()
    return outer, inner


def sweep_controlled(faces, wires, path_wire, fid, twist_deg=0.0, scale_end=1.0, guide_wire=None, fixed=False) -> K.Tool:
    """Sweep with twist / scale / a guide curve / a fixed orientation: solids from faces, or sheets from wires."""
    shapes, names = [], {}
    if faces:
        near = centroid(K.compound(list(faces)))
    else:
        near = centroid(K.compound(list(wires)))
    stations = sweep_stations(path_wire, near, twist_deg, scale_end, guide_wire, fixed)

    def end_names(mk):
        for getter, role in ((mk.FirstShape, "start"), (mk.LastShape, "end")):
            try:
                for ff in topo.faces(getter()):
                    names[hash(ff)] = f"{fid}/{role}"
            except Exception:  # noqa: BLE001
                pass
    if faces:
        for f in faces:
            outer, inner = face_wires(f)
            mk = sectioned_sweep(outer, stations, True)
            s = mk.Shape()
            end_names(mk)
            if K.volume(s) < 0:
                s.Reverse()
            if inner:
                holes = [sectioned_sweep(w, stations, True).Shape() for w in inner]
                op = K._bool("cut", [s], holes)
                names.update(K.propagate(dict(names), topo.faces(s), op, op.Shape()))
                s = op.Shape()
            if not K.solids_of(s) or not K.is_valid(s):
                raise K.KernelError("the sweep produced invalid geometry (it crosses itself?)")
            shapes.append(s)
        shape = shapes[0] if len(shapes) == 1 else K.compound(shapes)
        if len(shapes) > 1:
            return K._merge_tools(shapes, {h: n for h, n in names.items()}, fid)
    else:
        for w in wires:
            shapes.append(sectioned_sweep(w, stations, False).Shape())
        shape = shapes[0] if len(shapes) == 1 else K.compound(shapes)
    nm = {hash(f): names[hash(f)] for f in topo.faces(shape) if hash(f) in names}
    K.name_new_faces(shape, nm, f"{fid}/sweep")
    return K.Tool(shape, nm)


# --------------------------------------------------------------------------- lofts: along a path, with end conditions
def loft_along_path(sections, path_wire, fid, solid: bool) -> K.Tool:
    """A loft whose profiles sit on a path (centre line) that shapes it between them."""
    mk = BRepOffsetAPI_MakePipeShell(TopoDS.Wire(path_wire))
    for w in sections:
        mk.Add(w, False, False)
    try:
        mk.Build()
        ok = mk.IsDone()
        if ok and solid:
            ok = bool(mk.MakeSolid())
    except Exception:  # noqa: BLE001
        ok = False
    if not ok:
        raise K.KernelError("the loft along this path failed (each profile must sit on the path, in order along it)")
    s = mk.Shape()
    names = {}
    try:
        for ff in topo.faces(mk.FirstShape()):
            names[hash(ff)] = f"{fid}/start"
        for ff in topo.faces(mk.LastShape()):
            names[hash(ff)] = f"{fid}/end"
    except Exception:  # noqa: BLE001
        pass
    if solid:
        names = {h: n for h, n in names.items() if h in {hash(f) for f in topo.faces(s)}}
    else:
        names = {}
    K.name_new_faces(s, names, f"{fid}/side")
    return K.Tool(s, names)


def wire_plane(wire):
    """The plane of a flat wire, or None."""
    from OCP.BRepBuilderAPI import BRepBuilderAPI_FindPlane
    try:
        fp = BRepBuilderAPI_FindPlane(wire, 1e-6)
        if not fp.Found():
            return None
        pl = fp.Plane().Pln()
        o, n, x = pl.Location(), pl.Axis().Direction(), pl.XAxis().Direction()
        return Plane([o.X(), o.Y(), o.Z()], [x.X(), x.Y(), x.Z()], [n.X(), n.Y(), n.Z()])
    except Exception:  # noqa: BLE001
        return None


def _edge_bspline(edge):
    """The curve of an edge as a non-rational B-spline running in the edge's direction."""
    from OCP.Geom import Geom_TrimmedCurve
    from OCP.GeomConvert import GeomConvert, GeomConvert_ApproxCurve
    from OCP.GeomAbs import GeomAbs_C2
    u0, u1 = BRep_Tool.Range_s(edge)
    c = BRep_Tool.Curve_s(edge, 0.0, 1.0)
    bs = GeomConvert.CurveToBSplineCurve_s(Geom_TrimmedCurve(c, u0, u1))
    if bs.IsRational() or bs.IsPeriodic():
        ap = GeomConvert_ApproxCurve(Geom_TrimmedCurve(c, u0, u1), 1e-7, GeomAbs_C2, 200, 9)
        if not ap.HasResult():
            raise K.KernelError("a profile curve could not be converted for the loft")
        bs = ap.Curve()
    if edge.Orientation() == TopAbs_REVERSED:
        bs.Reverse()
    return bs


def loft_conditioned(sections, fid, solid: bool, start=None, end=None) -> K.Tool:
    """A loft with end conditions.  start / end: None or (mode, magnitude) with mode
    'normal' (leave square to the profile's plane) or 'tangent' (leave in the profile's plane)."""
    from OCP.BRepFill import BRepFill_CompatibleWires
    from OCP.BRepTools import BRepTools_WireExplorer
    from OCP.GeomFill import GeomFill_Profiler
    from OCP.Geom import Geom_BSplineSurface, Geom_BSplineCurve
    from OCP.GeomAPI import GeomAPI_Interpolate
    from OCP.collections import (Sequence_TopoDS_Shape, HArray1_gp_Pnt, HArray1_double, Array2_gp_Pnt, Array1_double,
                                 Array1_int, Array1_gp_Pnt, Array1_gp_Vec, HArray1_bool)
    pts_end = [w.ShapeType() == TopAbs_VERTEX for w in sections]
    if any(pts_end[1:-1]):
        raise K.KernelError("only the first and last loft profile can be a point")
    wsec = [TopoDS.Wire(w) for w, isp in zip(sections, pts_end) if not isp]
    if len(wsec) < 1 or len(sections) < 2:
        raise K.KernelError("a loft needs at least two profiles")
    planes = [wire_plane(w) for w in wsec]
    if len(wsec) > 1:
        seq = Sequence_TopoDS_Shape()
        for w in wsec:
            seq.Append(w)
        cw = BRepFill_CompatibleWires(seq)
        cw.SetPercent(0.1)
        try:
            cw.Perform()
            ok = cw.IsDone()
        except Exception:  # noqa: BLE001
            ok = False
        if not ok:
            raise K.KernelError("the loft profiles cannot be matched up (mix of open and closed profiles?)")
        res = cw.Shape()
        wsec = [TopoDS.Wire(res.Value(i)) for i in range(1, res.Length() + 1)]
    # curves[k][i]: B-spline of edge i of wire section k
    curves = []
    for w in wsec:
        row = []
        we = BRepTools_WireExplorer(w)
        while we.More():
            row.append(_edge_bspline(we.Current()))
            we.Next()
        curves.append(row)
    ne = len(curves[0])
    if any(len(r) != ne for r in curves):
        raise K.KernelError("the loft profiles cannot be matched up edge for edge")
    closed = all(BRep_Tool.IsClosed_s(w) for w in wsec)
    # per edge: common degree / knots, and the pole rows of every wire section
    edge_data = []
    for i in range(ne):
        pr = GeomFill_Profiler()
        for k in range(len(wsec)):
            pr.AddCurve(curves[k][i])
        pr.Perform(1e-9)
        npole, deg, nk = pr.NbPoles(), pr.Degree(), pr.NbKnots()
        kn, mu = Array1_double(1, nk), Array1_int(1, nk)
        pr.KnotsAndMults(kn, mu)
        rows = []
        for k in range(len(wsec)):
            arr = Array1_gp_Pnt(1, npole)
            pr.Poles(k + 1, arr)
            rows.append(np.array([[arr.Value(j).X(), arr.Value(j).Y(), arr.Value(j).Z()] for j in range(1, npole + 1)]))
        edge_data.append((deg, kn, mu, rows))
    # put the point sections back as rows of one repeated point
    wi = 0
    order = []                                     # per section: index into the wire rows, or the point
    for w, isp in zip(sections, pts_end):
        if isp:
            order.append(np.array(vertex_point(TopoDS.Vertex(w))))
        else:
            order.append(wi)
            wi += 1

    def row(ed, k):
        o = order[k]
        return ed[3][o] if isinstance(o, int) else np.repeat(o[None, :], len(ed[3][0]), axis=0)
    ns = len(sections)
    cents = []
    for k in range(ns):
        allp = np.concatenate([row(ed, k) for ed in edge_data])
        cents.append(allp.mean(axis=0))
    # v parameters: mean distance between neighbouring sections, the same for every column
    gaps = []
    for k in range(ns - 1):
        d = np.concatenate([np.linalg.norm(row(ed, k + 1) - row(ed, k), axis=1) for ed in edge_data])
        gaps.append(max(float(d.mean()), 1e-9))
    total = sum(gaps)
    params = [0.0]
    for g in gaps:
        params.append(params[-1] + g / total)

    def tangent_field(which, cond):
        """Per-pole derivative vectors (d/dv at v = 0 or 1) for an end condition."""
        if cond is None:
            return None
        mode, mag = cond
        k = 0 if which == "start" else ns - 1
        kn_ = 1 if which == "start" else ns - 2
        if pts_end[k]:
            raise K.KernelError("an end condition cannot be set on a point")
        pl = planes[order[k]]
        if pl is None:
            raise K.KernelError("an end condition needs a flat profile")
        travel = (cents[kn_] - cents[k]) * (1.0 if which == "start" else -1.0)     # the way the loft runs
        # d/dv, with v running 0..1 over the whole loft: magnitude 1 is the natural speed of the first / last span
        # (the distance between the centres of its two profiles)
        dpar = (params[1] - params[0]) if which == "start" else (params[-1] - params[-2])
        speed = mag * max(float(np.linalg.norm(cents[kn_] - cents[k])), 1e-9) / dpar
        n = pl.normal if float(pl.normal @ travel) >= 0 else -pl.normal
        out = []
        for ed in edge_data:
            P0, P1 = row(ed, k), row(ed, kn_)
            if mode == "normal":
                out.append(np.repeat((n * speed)[None, :], len(P0), axis=0))
            else:
                rad = P0 - cents[k]
                rad -= np.outer(rad @ n, n)
                ln = np.linalg.norm(rad, axis=1, keepdims=True)
                ln[ln < 1e-12] = 1.0
                r0 = float(np.linalg.norm(P0 - cents[k], axis=1).mean())
                r1 = float(np.linalg.norm(P1 - cents[kn_], axis=1).mean())
                grow = 1.0 if (r1 >= r0) == (which == "start") else -1.0
                out.append(rad / ln * speed * grow)
        return out
    T0, T1 = tangent_field("start", start), tangent_field("end", end)
    par = HArray1_double(1, ns)
    for k, t in enumerate(params):
        par.SetValue(k + 1, t)
    faces = []
    for ei, (deg, kn, mu, rows) in enumerate(edge_data):
        npole = len(rows[0])
        cols = []
        for j in range(npole):
            pts = HArray1_gp_Pnt(1, ns)
            for k in range(ns):
                pts.SetValue(k + 1, gp_Pnt(*row(edge_data[ei], k)[j]))
            try:
                ip = GeomAPI_Interpolate(pts, par, False, 1e-9)
                if T0 is not None or T1 is not None:
                    tv, fl = Array1_gp_Vec(1, ns), HArray1_bool(1, ns)
                    for k in range(1, ns + 1):
                        tv.SetValue(k, gp_Vec(1, 0, 0))
                        fl.SetValue(k, False)
                    if T0 is not None:
                        tv.SetValue(1, gp_Vec(*T0[ei][j]))
                        fl.SetValue(1, True)
                    if T1 is not None:
                        tv.SetValue(ns, gp_Vec(*T1[ei][j]))
                        fl.SetValue(ns, True)
                    ip.Load(tv, fl, False)
                ip.Perform()
                ok = ip.IsDone()
            except Exception:  # noqa: BLE001
                ok = False
            if not ok:
                raise K.KernelError("the loft could not be built (do two profiles touch?)")
            cols.append(ip.Curve())
        c0 = cols[0]
        nv, vdeg, nvk = c0.NbPoles(), c0.Degree(), c0.NbKnots()
        if any(c.NbPoles() != nv or c.Degree() != vdeg for c in cols):
            raise K.KernelError("the loft could not be built (profiles too different)")
        poles = Array2_gp_Pnt(1, npole, 1, nv)
        for j, c in enumerate(cols):
            for m in range(1, nv + 1):
                poles.SetValue(j + 1, m, c.Pole(m))
        vk, vm = Array1_double(1, nvk), Array1_int(1, nvk)
        for m in range(1, nvk + 1):
            vk.SetValue(m, c0.Knot(m))
            vm.SetValue(m, c0.Multiplicity(m))
        surf = Geom_BSplineSurface(poles, kn, vk, mu, vm, deg, vdeg, False, False)
        faces.append(BRepBuilderAPI_MakeFace(surf, 1e-7).Face())
    sh, sw = sew(faces, 1e-5)
    names = {}
    K.name_new_faces(sh, names, f"{fid}/side")
    if not solid:
        return K.Tool(sh, names)
    if not closed:
        raise K.KernelError("a solid loft needs closed profiles")
    caps = []
    loops = wires_of_edges(free_edges(sh))
    for w in loops:
        c = centroid(w)
        role = "start" if np.linalg.norm(c - cents[0]) <= np.linalg.norm(c - cents[-1]) else "end"
        try:
            f = BRepBuilderAPI_MakeFace(TopoDS.Wire(w), True).Face()
        except Exception as e:  # noqa: BLE001
            raise K.KernelError("an end of the loft is not flat, so it cannot be capped") from e
        caps.append((f, {hash(f): f"{fid}/{role}"}))
    sh2, names2, free = sew_named([(sh, names)] + caps, 1e-5, fid, "side")
    solid_shape = solid_from_closed(sh2)
    if solid_shape is None:
        raise K.KernelError("the loft did not close into a solid")
    nm = {hash(f): names2[hash(f)] for f in topo.faces(solid_shape) if hash(f) in names2}
    K.name_new_faces(solid_shape, nm, f"{fid}/side")
    return K.Tool(solid_shape, nm)


# --------------------------------------------------------------------------- offset, fill, extend, split faces
def offset_sheet(faces, distance, fid, role="offset") -> K.Tool:
    """A copy of faces moved along their normals (a new surface; neighbouring faces stay joined).  0 copies them."""
    from OCP.BRepOffset import BRepOffset_MakeOffset, BRepOffset_Skin
    from OCP.BRepOffsetAPI import BRepOffsetAPI_MakeOffsetShape
    from OCP.GeomAbs import GeomAbs_Intersection, GeomAbs_Arc
    if len(faces) == 1:
        sh = BRepBuilderAPI_Copy(faces[0]).Shape()
    else:
        sh, _ = sew([BRepBuilderAPI_Copy(f).Shape() for f in faces], 1e-6)
    if abs(distance) < 1e-9:
        return K.Tool(sh, K.name_new_faces(sh, {}, f"{fid}/{role}"))
    res = None
    for attempt in ("join", "simple"):
        try:
            if attempt == "join":
                mo = BRepOffset_MakeOffset()
                mo.Initialize(sh, distance, 1e-6, BRepOffset_Skin, False, False, GeomAbs_Intersection, False)
                mo.MakeOffsetShape()
                if mo.IsDone():
                    res = mo.Shape()
            else:
                mk = BRepOffsetAPI_MakeOffsetShape()
                mk.PerformBySimple(sh, distance)
                if mk.IsDone():
                    res = mk.Shape()
        except Exception:  # noqa: BLE001
            res = None
        if res is not None and not res.IsNull() and topo.faces(res) and K.is_valid(res) and len(topo.faces(res)) >= len(faces):
            break
        res = None
    if res is None:
        raise K.KernelError(f"the faces cannot be offset by {abs(distance):g} mm (more than their curvature allows?)")
    return K.Tool(res, K.name_new_faces(res, {}, f"{fid}/{role}"))


def _ordered_loop(edges):
    """Edges of a closed loop in order (the original edge objects).  Raises when they do not form one closed loop."""
    ws = wires_of_edges(edges)
    if len(ws) != 1:
        raise K.KernelError("the boundary curves do not join into one loop")
    a, b, closed = wire_ends(ws[0])
    if not closed and not BRep_Tool.IsClosed_s(ws[0]):
        raise K.KernelError("the boundary curves do not close into a loop")
    from OCP.BRepTools import BRepTools_WireExplorer
    mids = []
    for e in edges:
        ad = BRepAdaptor_Curve(e)
        q = ad.Value(0.5 * (ad.FirstParameter() + ad.LastParameter()))
        mids.append(np.array([q.X(), q.Y(), q.Z()]))
    out, used = [], set()
    we = BRepTools_WireExplorer(TopoDS.Wire(ws[0]))
    while we.More():
        ad = BRepAdaptor_Curve(we.Current())
        q = ad.Value(0.5 * (ad.FirstParameter() + ad.LastParameter()))
        qv = np.array([q.X(), q.Y(), q.Z()])
        k = min((i for i in range(len(edges)) if i not in used), key=lambda i: float(np.linalg.norm(mids[i] - qv)), default=None)
        if k is not None:
            used.add(k)
            out.append(edges[k])
        we.Next()
    return out, ws[0]


def fill_patch(boundary, fid, points=(), inner=(), role="fill"):
    """A face through a closed loop of edges.

    boundary: [(edge, support face or None, order 0 | 1 | 2)]: with a support face the patch is tangent (1) or
    curvature-continuous (2) to it along that edge.  points: 3D points the patch must pass through; inner: edges
    inside the loop it must pass through.  A flat loop without conditions gives an exact plane."""
    from OCP.BRepFill import BRepFill_Filling
    edges = [b[0] for b in boundary]
    order_of = {hash(b[0]): b for b in boundary}
    ordered, wire = _ordered_loop(edges)
    plain = all(b[1] is None or b[2] == 0 for b in boundary) and not points and not inner
    if plain:
        try:
            mf = BRepBuilderAPI_MakeFace(TopoDS.Wire(wire), True)
            if mf.IsDone():
                f = mf.Face()
                if K.is_valid(f) and K.face_area(f) > 1e-12:
                    return K.Tool(f, {hash(f): f"{fid}/{role}"})
        except Exception:  # noqa: BLE001
            pass
    # the plate solver takes the order as a number 0 / 1 / 2; in OpenCascade's enumeration 2 is spelled C1 (G2 is 3 and
    # is refused), so curvature continuity is asked for with GeomAbs_C1
    from OCP.GeomAbs import GeomAbs_C1
    cont = {0: GeomAbs_C0, 1: GeomAbs_G1, 2: GeomAbs_C1}
    last_err = None
    for tol3d, npts in ((1e-5, 20), (1e-4, 15), (1e-3, 12)):
        mk = BRepFill_Filling(3, npts, 2, False, 1e-5, tol3d, 1e-2, 0.1, 8, 12)
        try:
            for e in ordered:
                _, sup, order = order_of[hash(e)]
                if sup is not None and order > 0:
                    mk.Add(e, sup, cont[order], True)
                else:
                    mk.Add(e, GeomAbs_C0, True)
            for e in inner:
                mk.Add(e, GeomAbs_C0, False)
            for p in points:
                mk.Add(gp_Pnt(*p))
            mk.Build()
            if mk.IsDone():
                f = mk.Face()
                if not f.IsNull() and K.face_area(f) > 1e-12:
                    t = K.Tool(f, {hash(f): f"{fid}/{role}"})
                    try:
                        t.errors = {"g0": float(mk.G0Error()), "g1": float(mk.G1Error())}
                    except Exception:  # noqa: BLE001
                        t.errors = {}
                    return t
        except Exception as e:  # noqa: BLE001
            last_err = e
    raise K.KernelError("no surface could be fitted to this boundary" + (f" ({last_err})" if last_err else ""))


def support_face(body, edge, loop_centre):
    """The face of `body` a fill patch should be tangent to along `edge`: the one that runs away from the loop."""
    ef = body.edge_faces()
    fs = ef.get(hash(edge), [])
    if not fs:
        return None
    if len(fs) == 1:
        return fs[0]
    ad = BRepAdaptor_Curve(edge)
    um = 0.5 * (ad.FirstParameter() + ad.LastParameter())
    p, t = gp_Pnt(), gp_Vec()
    ad.D1(um, p, t)
    pv = np.array([p.X(), p.Y(), p.Z()])
    tv = unit([t.X(), t.Y(), t.Z()])
    out_dir = unit(pv - np.asarray(loop_centre))
    best, bs = None, -1e9
    for f in fs:
        n = K.face_normal_at(f, pv)
        if n is None:
            continue
        b = np.cross(n, tv)                         # in the face, square to the edge
        eps = 1e-3 * max(1.0, K._edge_len(edge))
        if not K._point_on_face(f, pv + b * eps):
            b = -b
        s = float(b @ out_dir)
        if s > bs:
            best, bs = f, s
    return best


def split_faces(shape, faces, tool_shape):
    """Imprint the curves where a cutting sheet crosses the given faces: the faces are divided, the body stays whole.
    Returns (result shape, Splitter for history, number of crossing curves)."""
    es = []
    for f in faces:
        sec = BRepAlgoAPI_Section(f, tool_shape, False)
        sec.Approximation(False)
        sec.Build()
        if sec.IsDone():
            es += topo.edges(sec.Shape())
    if not es:
        raise K.KernelError("the tool does not cross the selected faces")
    res, sp = split_shape(shape, K.compound(es))
    return res, sp, len(es)


def edge_side(face, edge):
    """Which natural boundary of the face's surface an edge runs along: 'umin' | 'umax' | 'vmin' | 'vmax' | None."""
    from OCP.BRep import BRep_Tool as BT
    u0, u1, v0, v1 = BRepTools.UVBounds_s(face)
    try:
        f, l = BT.Range_s(edge)
        c2 = BT.CurveOnSurface_s(edge, face, 0.0, 1.0)
    except Exception:  # noqa: BLE001
        return None
    if c2 is None:
        return None
    us, vs = [], []
    for k in range(5):
        q = c2.Value(f + (l - f) * k / 4)
        us.append(q.X())
        vs.append(q.Y())
    tu, tv = 1e-6 * max(1.0, abs(u1 - u0)), 1e-6 * max(1.0, abs(v1 - v0))
    if max(abs(u - u0) for u in us) < tu:
        return "umin"
    if max(abs(u - u1) for u in us) < tu:
        return "umax"
    if max(abs(v - v0) for v in vs) < tv:
        return "vmin"
    if max(abs(v - v1) for v in vs) < tv:
        return "vmax"
    return None


def is_untrimmed(face):
    """True when the face is its surface's whole parameter rectangle (four natural edges, no holes)."""
    outer, inner = face_wires(face)
    if inner:
        return False
    for e in topo.edges(outer):
        if BRep_Tool.Degenerated_s(e):
            continue
        if edge_side(face, e) is None:
            return False
    return True


def extend_face(face, sides, distance):
    """The face grown by `distance` past the given natural boundaries ('umin'...), following its surface."""
    from OCP.BRepLib import BRepLib
    from OCP.TopoDS import TopoDS_Face
    from OCP.GeomAbs import GeomAbs_Plane, GeomAbs_Cylinder, GeomAbs_Cone
    ad = BRepAdaptor_Surface(face)
    kind = ad.GetType()
    if kind in (GeomAbs_Plane, GeomAbs_Cylinder, GeomAbs_Cone):
        # exact surfaces: the same surface with a larger parameter range (also backwards through a cylinder's seam)
        u0, u1, v0, v1 = BRepTools.UVBounds_s(face)
        du = dv = distance
        if kind == GeomAbs_Cylinder:
            du = distance / ad.Cylinder().Radius()
        elif kind == GeomAbs_Cone:
            cone = ad.Cone()
            rad = abs(cone.RefRadius() + 0.5 * (v0 + v1) * math.sin(cone.SemiAngle()))
            du = distance / max(rad, 1e-9)
        u0 -= du if "umin" in sides else 0.0
        u1 += du if "umax" in sides else 0.0
        v0 -= dv if "vmin" in sides else 0.0
        v1 += dv if "vmax" in sides else 0.0
        if kind != GeomAbs_Plane and u1 - u0 > 2 * math.pi:
            u1 = u0 + 2 * math.pi
        g = BRepBuilderAPI_MakeFace(BRep_Tool.Surface_s(face), u0, u1, v0, v1, 1e-7).Face()
        if face.Orientation() == TopAbs_REVERSED:
            g.Reverse()
        return g
    out = TopoDS_Face()
    BRepLib.ExtendFace_s(face, distance, "umin" in sides, "umax" in sides, "vmin" in sides, "vmax" in sides, out)
    if out.IsNull() or K.face_area(out) < K.face_area(face) - 1e-9:
        raise K.KernelError("the surface could not be extended")
    return out


def tangent_strip(face, edge, distance):
    """A ruled strip that continues a face tangentially past one of its edges by `distance`."""
    from OCP.BRepFill import BRepFill
    ad = BRepAdaptor_Curve(edge)
    u0, u1 = ad.FirstParameter(), ad.LastParameter()
    n = 24
    pts = []
    for k in range(n + 1):
        u = u0 + (u1 - u0) * k / n
        p, t = gp_Pnt(), gp_Vec()
        ad.D1(u, p, t)
        pv = np.array([p.X(), p.Y(), p.Z()])
        tv = unit([t.X(), t.Y(), t.Z()])
        nn = K.face_normal_at(face, pv)
        if nn is None:
            raise K.KernelError("the surface has no tangent along this edge")
        b = unit(np.cross(nn, tv))
        if k == 0 or k == n // 2:
            um = u0 + (u1 - u0) * (0.5 if k else 0.03)
            pm = ad.Value(um)
            pmv = np.array([pm.X(), pm.Y(), pm.Z()])
            eps = 1e-3 * max(1.0, K._edge_len(edge))
            flip = K._point_on_face(face, pmv + b * eps) and not K._point_on_face(face, pmv - b * eps)
        pts.append(pv + (-b if flip else b) * distance)
    straight = edge_info(edge)["type"] == "line"
    e2 = BRepBuilderAPI_MakeEdge(gp_Pnt(*pts[0]), gp_Pnt(*pts[-1])).Edge() if straight and \
        np.allclose(pts[n // 2], (pts[0] + pts[-1]) / 2, atol=1e-7) else spline_through(pts)
    return BRepFill.Face_s(edge, e2)


def reversed_wire(wire):
    """The same wire running the other way (new edges on reversed curves, so every reader sees the new direction)."""
    from OCP.BRepTools import BRepTools_WireExplorer
    edges = []
    we = BRepTools_WireExplorer(TopoDS.Wire(wire))
    while we.More():
        edges.append(we.Current())
        we.Next()
    out = []
    for e in reversed(edges):
        f, l = BRep_Tool.Range_s(e)
        c = BRep_Tool.Curve_s(e, 0.0, 1.0)
        if e.Orientation() == TopAbs_REVERSED:           # already runs against its curve: its curve is the new direction
            out.append(BRepBuilderAPI_MakeEdge(c, f, l).Edge())
        else:
            out.append(BRepBuilderAPI_MakeEdge(c.Reversed(), c.ReversedParameter(l), c.ReversedParameter(f)).Edge())
    return wire_of(out)
