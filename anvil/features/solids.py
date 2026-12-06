"""Features that make solids from profiles: extrude, revolve, sweep, loft, primitives."""
import math

import numpy as np
from OCP.BRep import BRep_Tool
from OCP.BRepAlgoAPI import BRepAlgoAPI_Splitter
from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace

from .. import kernel as K
from .. import topo
from . import _profile
from . import _surf as S
from ..engine import FaceRef, VertexRef, SkPointRef, SkEdgeRef, EdgeRef, RegionRef, SketchRef, PlaneRef
from ..feature import feature, P, FeatureError
from ..geom import Axis, Plane, face_info, bbox, mass_props, unit, STD_PLANES

END_TYPES = [("blind", "Blind"), ("symmetric", "Symmetric"), ("through_all", "Through all"), ("up_to_next", "Up to next"),
             ("up_to_face", "Up to face"), ("up_to_body", "Up to part"), ("up_to_vertex", "Up to vertex")]


def extended_face(face, size=1e4):
    """A big face on the same surface as `face` (to cut with)."""
    surf = BRep_Tool.Surface_s(face)
    i = face_info(face)
    if i["type"] == "plane":
        from OCP.gp import gp_Pln, gp_Pnt, gp_Dir
        n, o = i["normal"], i["origin"]
        return BRepBuilderAPI_MakeFace(gp_Pln(gp_Pnt(*o), gp_Dir(*n)), -size, size, -size, size).Face()
    u0, u1, v0, v1 = surf.Bounds()
    lim = lambda a, lo: max(min(a, size), -size)  # noqa: E731
    return BRepBuilderAPI_MakeFace(surf, lim(u0, 0), lim(u1, 0), lim(v0, 0), lim(v1, 0), 1e-6).Face()


def trim_to_face(tool: K.Tool, face, keep_point, fid) -> K.Tool:
    """Cut the tool with the (extended) surface of a face and keep the piece containing keep_point."""
    sp = BRepAlgoAPI_Splitter()
    sp.SetArguments(K._list([tool.shape]))
    sp.SetTools(K._list([extended_face(face)]))
    sp.Build()
    if not sp.IsDone():
        raise FeatureError("could not trim to the selected face")
    res = sp.Shape()
    names = K.propagate(tool.names, tool.faces(), sp, res)
    sols = K.solids_of(res)
    if len(sols) < 2:
        raise FeatureError("the profile does not reach the selected face in that direction")
    best = None
    for s in sols:
        if K.point_in_solid(s, keep_point, 1e-5):
            best = s
            break
    if best is None:
        best = min(sols, key=lambda s: np.linalg.norm(np.array(mass_props(s)["com"]) - keep_point))
    nm = {hash(f): names[hash(f)] for f in topo.faces(best) if hash(f) in names}
    K.name_new_faces(best, nm, f"{fid}/end")
    return K.Tool(best, nm)


def first_chunk(shape, origin, n):
    """Of the solids in shape, the one that starts first along n from origin."""
    sols = K.solids_of(shape)
    if not sols:
        return None

    def start(s):
        bb = bbox(s)
        cs = np.array([[bb[i][0], bb[j][1], bb[k][2]] for i in (0, 1) for j in (0, 1) for k in (0, 1)])
        return float(((cs - origin) @ n).min())
    return min(sols, key=start)


def _extent(ctx, c0, n, scope=None):
    """How far the parts reach from c0 along n (at least 1 mm)."""
    far = 0.0
    for b in (scope or ctx.solids()):
        bb = bbox(b.shape)
        if bb:
            cs = np.array([[bb[i][0], bb[j][1], bb[k][2]] for i in (0, 1) for j in (0, 1) for k in (0, 1)])
            far = max(far, float(((cs - c0) @ n).max()))
    return far + 1.0


def trim_to_solids(long: K.Tool, solids, c0, n, fid, what="anything") -> K.Tool:
    """The part of a long tool between its start and the first of the given solids it runs into."""
    op_cut = K._bool("cut", [long.shape], solids)
    res = op_cut.Shape()
    names = K.propagate(long.names, long.faces(), op_cut, res)
    sols = K.solids_of(res)
    pick = None
    for s in sols:
        if K.point_in_solid(s, c0 + n * 1e-3, 1e-5):
            pick = s
            break
    if pick is None or abs(K.volume(pick) - K.volume(long.shape)) < 1e-6:
        raise FeatureError(f"nothing found to extrude up to in that direction ({what})")
    nm = {hash(f): names[hash(f)] for f in topo.faces(pick) if hash(f) in names}
    K.name_new_faces(pick, nm, f"{fid}/end")
    return K.Tool(pick, nm)


def extrude_tool(ctx, faces, plane, sk_edges, p, op) -> K.Tool:
    n = plane.normal * (-1.0 if p.flip else 1.0)
    fid = ctx.fid
    c0 = np.array(face_info(faces[0])["centroid"])
    end = p.end
    ang = 0.0
    if getattr(p, "draft", False) and abs(p.draft_angle) > 1e-9:
        if abs(p.draft_angle) >= 89.0:
            raise FeatureError("the draft angle must be less than 89 degrees", "draft_angle")
        ang = -p.draft_angle if p.draft_flip else p.draft_angle

    def mk(depth, back=None):
        """Prism of `depth` along n (and `back` the other way); with draft, each way tapers from the profile plane."""
        try:
            if not ang:
                return K.prism(faces, n * depth, fid, sk_edges, -n * back if back else None)
            t = K.prism(faces, n * depth, fid, sk_edges, draft_deg=ang)
            if back:
                t2 = K.prism(faces, -n * back, fid, sk_edges, draft_deg=ang)
                for h, nm in list(t2.names.items()):          # the far face of the second direction is the start face
                    t2.names[h] = f"{fid}/start" if nm == f"{fid}/end" else (f"{fid}/mid" if nm == f"{fid}/start" else nm)
                t = K.fuse_tools([t, t2], fid)
            return t
        except K.KernelError as e:
            raise FeatureError(str(e), "draft_angle" if ang else "depth") from e

    # a tapered tool cannot be "very long": it only reaches as far as the parts do
    big = _extent(ctx, c0, n) if ang else ctx.model_size() * 2 + 100.0
    if end == "blind":
        if p.depth <= 0:
            raise FeatureError("depth must be positive", "depth")
        return mk(p.depth, p.depth2 if (p.second and p.depth2 > 0) else None)
    if end == "symmetric":
        if p.depth <= 0:
            raise FeatureError("depth must be positive", "depth")
        return mk(p.depth / 2, p.depth / 2)
    if end == "through_all":
        return mk(big, (_extent(ctx, c0, -n) if ang else big) if p.second else None)
    if end == "up_to_vertex":
        if not p.end_vertex:
            raise FeatureError("select a vertex to extrude up to", "end_vertex")
        d = float((ctx.point_of(p.end_vertex[0]) - c0) @ n) + p.end_offset
        if abs(d) < 1e-9:
            raise FeatureError("the vertex is in the profile plane")
        if d < 0 and ang:
            raise FeatureError("the vertex is behind the profile: turn on Opposite direction", "end_vertex")
        return K.prism(faces, n * d, fid, sk_edges) if not ang else mk(d)
    if end == "up_to_face":
        if not p.end_face:
            raise FeatureError("select a face to extrude up to", "end_face")
        tf = p.end_face[0].face
        i = face_info(tf)
        if i["type"] == "plane" and abs(abs(np.dot(i["normal"], n)) - 1) < 1e-9:
            d = float((np.array(i["origin"]) - c0) @ n) + p.end_offset
            if abs(d) < 1e-9:
                raise FeatureError("the face is in the profile plane")
            if d < 0 and ang:
                raise FeatureError("the face is behind the profile: turn on Opposite direction", "end_face")
            return K.prism(faces, n * d, fid, sk_edges) if not ang else mk(d)
        long = mk(big)
        return trim_to_face(long, tf, c0 + n * 1e-3, fid)
    if end == "up_to_body":
        if not p.end_body:
            raise FeatureError("select the part to extrude up to", "end_body")
        target = p.end_body[0].body
        long = mk(_extent(ctx, c0, n, [target]) if ang else big)
        return trim_to_solids(long, [target.shape], c0, n, fid, f"the profile does not reach {target.name or 'that part'}")
    if end == "up_to_next":
        long = mk(big)
        solids = [b.shape for b in ctx.solids()]
        if not solids:
            raise FeatureError("there is nothing to extrude up to")
        if op == "remove" or op == "intersect":
            chunk = first_chunk(K.boolean_shapes("common", long.shape, solids), c0, n)
            if chunk is None:
                raise FeatureError("the profile does not meet any part in that direction")
            # cut exactly the first chunk of material (works for curved exits too)
            return K.common_tool(long, chunk, fid)
        return trim_to_solids(long, solids, c0, n, fid, "no part is in the way")
    raise FeatureError(f"unknown end type {end}")


def profile_centroid(faces):
    """Area-weighted centroid of the profile faces (where a depth drag handle starts)."""
    c, a = np.zeros(3), 0.0
    for f in faces:
        i = face_info(f)
        c += np.array(i["centroid"]) * i["area"]
        a += i["area"]
    return c / a if a > 1e-12 else np.array(face_info(faces[0])["centroid"])


def _extrude_handles(ctx, faces, plane, p):
    """Drag handles for the depth parameters (see docs/custom_features.md, "Drag handles")."""
    n = plane.normal * (-1.0 if p.flip else 1.0)
    c = profile_centroid(faces)
    h = []
    if p.end == "blind":
        h.append({"param": "depth", "origin": c.tolist(), "dir": n.tolist()})
        if p.second:
            h.append({"param": "depth2", "origin": c.tolist(), "dir": (-n).tolist()})
    elif p.end == "symmetric":
        h.append({"param": "depth", "origin": c.tolist(), "dir": n.tolist(), "scale": 0.5})
    ctx.info["handles"] = h


SURFACE = {"op": "surface"}
SOLID = {"not": {"op": "surface"}}
CURVE_KINDS = ["sketch", "skedge", "edge", "region"]


def op_param(default="new"):
    """Result selector of the profile features: the usual four plus Surface (a sheet from the curves, no caps)."""
    return P.enum("op", "Result", [("new", "New"), ("add", "Add"), ("remove", "Remove"), ("intersect", "Intersect"),
                                   ("surface", "Surface")], default, style="tabs")


def solid_only(spec):
    """The same parameter, shown only when the result is a solid."""
    c = spec.get("show_if")
    if c is None:
        return {**spec, "show_if": SOLID}
    if isinstance(c, dict) and "not" not in c:
        return {**spec, "show_if": {**c, **SOLID}}
    return spec


def surface_edit(solid_id="profile", surf_id="curves"):
    """Editing logic: switching between a solid and a surface result carries the selected sketches across, so the
    selection made before pressing the Surface tab is not lost."""
    def sketches(refs):
        out, seen = [], set()
        for r in refs or []:
            sid = r.get("id") if r.get("t") == "sketch" else r.get("sketch") if r.get("t") in ("region", "skedge") else None
            if sid and sid not in seen:
                seen.add(sid)
                out.append({"t": "sketch", "id": sid})
        return out

    def logic(old, new):
        if new.get("op") == "surface":
            if not new.get(surf_id) and (old is None or old.get("op") != "surface"):
                got = sketches(new.get(solid_id))
                if got:
                    new[surf_id] = got
        elif old is not None and old.get("op") == "surface" and not new.get(solid_id):
            got = sketches(new.get(surf_id))
            if got:
                new[solid_id] = got
        return new
    return logic


def surface_wires(ctx, refs, param="curves"):
    """Wires (open or closed) for a surface from a selection of curves.  Returns (wires, sketch_edges, plane)."""
    edges, sk_edges, plane = S.edges_of_refs(ctx, refs, param)
    return S.wires_of_edges(edges, param), sk_edges, plane


def _curves_plane(wires):
    """The plane a set of planar wires lies in (for a direction when no sketch is involved), or None."""
    from OCP.BRepBuilderAPI import BRepBuilderAPI_FindPlane
    try:
        fp = BRepBuilderAPI_FindPlane(wires[0] if len(wires) == 1 else K.compound(wires), 1e-6)
        if fp.Found():
            pl = fp.Plane().Pln()
            o, n, x = pl.Location(), pl.Axis().Direction(), pl.XAxis().Direction()
            return Plane([o.X(), o.Y(), o.Z()], [x.X(), x.Y(), x.Z()], [n.X(), n.Y(), n.Z()])
    except Exception:  # noqa: BLE001
        pass
    return None


def _keep_start(shape, names, start_shape, fid):
    """Of a cut-up sheet, the pieces that still touch the curves it started from."""
    from OCP.BRepExtrema import BRepExtrema_DistShapeShape
    keep = []
    for comp in S.components(shape):
        piece = S.shell_of_faces(comp)
        ex = BRepExtrema_DistShapeShape(piece, start_shape)
        ex.Perform()
        if ex.IsDone() and ex.Value() < 1e-6:
            keep.append(piece)
    if not keep:
        return None
    out = keep[0] if len(keep) == 1 else K.compound(keep)
    nm = {hash(f): names[hash(f)] for f in topo.faces(out) if hash(f) in names}
    K.name_new_faces(out, nm, f"{fid}/side")
    return K.Tool(out, nm)


def extrude_surface(ctx, p):
    """Extrude curves into a surface body (the Surface result of Extrude)."""
    wires, sk_edges, plane = surface_wires(ctx, p.curves)
    fid = ctx.fid
    if p.direction:
        n = ctx.direction_of(p.direction[0])
    else:
        plane = plane or _curves_plane(wires)
        if plane is None:
            raise FeatureError("these edges do not lie in one plane: select a direction to extrude along", "direction")
        n = plane.normal
    n = n * (-1.0 if p.flip else 1.0)
    start = wires[0] if len(wires) == 1 else K.compound(wires)
    c0 = S.centroid(start)
    h = []
    if p.end == "blind":
        h.append({"param": "depth", "origin": c0.tolist(), "dir": n.tolist()})
        if p.second:
            h.append({"param": "depth2", "origin": c0.tolist(), "dir": (-n).tolist()})
    elif p.end == "symmetric":
        h.append({"param": "depth", "origin": c0.tolist(), "dir": n.tolist(), "scale": 0.5})
    ctx.info["handles"] = h
    big = ctx.model_size() * 2 + 100.0

    def mk(depth, back=None):
        try:
            return S.prism_sheet(wires, n * depth, fid, sk_edges, -n * back if back else None)
        except K.KernelError as e:
            raise FeatureError(str(e), "depth") from e
    end = p.end
    if end in ("blind", "symmetric"):
        if p.depth <= 0:
            raise FeatureError("depth must be positive", "depth")
        if end == "symmetric":
            return mk(p.depth / 2, p.depth / 2)
        return mk(p.depth, p.depth2 if (p.second and p.depth2 > 0) else None)
    if end == "through_all":
        return mk(big, big if p.second else None)
    if end == "up_to_vertex":
        if not p.end_vertex:
            raise FeatureError("select a vertex to extrude up to", "end_vertex")
        d = float((ctx.point_of(p.end_vertex[0]) - c0) @ n) + p.end_offset
        if abs(d) < 1e-9:
            raise FeatureError("the vertex is level with the curves", "end_vertex")
        return mk(d)
    if end == "up_to_face":
        if not p.end_face:
            raise FeatureError("select a face to extrude up to", "end_face")
        tf = p.end_face[0].face
        i = face_info(tf)
        if i["type"] == "plane" and abs(abs(np.dot(i["normal"], n)) - 1) < 1e-9:
            d = float((np.array(i["origin"]) - c0) @ n) + p.end_offset
            if abs(d) < 1e-9:
                raise FeatureError("the face is level with the curves", "end_face")
            return mk(d)
        long = mk(big)
        res, sp = S.split_shape(long.shape, S.extended_surface_face(tf))
        out = _keep_start(res, K.propagate(long.names, long.faces(), sp, res), start, fid)
        if out is None or abs(S.area(out.shape) - S.area(long.shape)) < 1e-9:
            raise FeatureError("the curves do not reach the selected face in that direction", "end_face")
        return out
    if end in ("up_to_body", "up_to_next"):
        if end == "up_to_body":
            if not p.end_body:
                raise FeatureError("select the part to extrude up to", "end_body")
            solids = [p.end_body[0].body.shape]
        else:
            solids = [b.shape for b in ctx.solids()]
            if not solids:
                raise FeatureError("there is nothing to extrude up to")
        long = mk(big)
        op = K._bool("cut", [long.shape], solids)
        res = op.Shape()
        out = _keep_start(res, K.propagate(long.names, long.faces(), op, res), start, fid)
        if out is None or abs(S.area(out.shape) - S.area(long.shape)) < 1e-9:
            raise FeatureError("nothing found to extrude up to in that direction", "end_body" if end == "up_to_body" else "end")
        return out
    raise FeatureError(f"unknown end type {end}")


THIN_PARAMS = [
    P.boolean("thin", "Thin (a wall along the sketch curves)", False,
              help="Works on open sketches too: select the sketch, and every curve in it becomes a wall."),
    P.enum("thin_mode", "Wall", [("one", "One side"), ("two", "Two sides"), ("mid", "Mid-plane")], "one", style="tabs",
           show_if={"thin": True}),
    P.length("thickness", "Wall thickness", "2 mm", min="0.001 mm", show_if={"thin": True}),
    P.length("thickness2", "Second thickness", "2 mm", min="0 mm", show_if={"thin": True, "thin_mode": "two"}),
    P.boolean("thin_flip", "Wall on the other side", False, show_if={"thin": True, "thin_mode": "one"}),
]


def profile_or_wall(ctx, p):
    """The faces to extrude / revolve: the selected regions, or with Thin a wall along their curves.
    Returns (faces, plane, edges for face naming)."""
    if not getattr(p, "thin", False):
        try:
            return ctx.profile_faces(p.profile)
        except FeatureError as e:
            if "no closed region" in str(e):
                raise FeatureError("the sketch has no closed region (turn on Thin to make walls from open curves)", "profile") from e
            raise
    chains, plane = [], None
    for r in p.profile:
        if isinstance(r, SketchRef):
            if not r.sketch.edges:
                raise FeatureError("the sketch has no curves", "profile")
            chains += _profile.chains_from_edges(r.sketch.edges, r.sketch.plane)
            plane = plane or r.sketch.plane
        elif isinstance(r, RegionRef):
            chains += _profile.chains_from_face(r.region.face, r.sketch.plane, r.sketch.edges)
            plane = plane or r.sketch.plane
        elif isinstance(r, FaceRef):
            if r.info["type"] != "plane":
                raise FeatureError("only flat faces can be used as a profile", "profile")
            pl = ctx.plane_of(r)
            chains += _profile.chains_from_face(r.face, pl)
            plane = plane or pl
        else:
            raise FeatureError("select a sketch, sketch regions or flat faces", "profile")
    t = p.thickness
    if p.thin_mode == "mid":
        left = right = t / 2
    elif p.thin_mode == "two":
        left, right = t, p.thickness2
    else:
        left, right = (0.0, t) if p.thin_flip else (t, 0.0)
    faces, named = _profile.thin_faces(chains, plane, left, right)
    return faces, plane, named


@feature("extrude", "Extrude", category="Solid", icon="extrude", edit_logic=surface_edit(), params=[
    op_param(),
    P.ref("profile", "Faces and sketch regions to extrude", kinds=["sketch", "region", "face"], show_if=SOLID),
    P.ref("curves", "Sketch curves and edges to extrude", kinds=CURVE_KINDS, show_if=SURFACE),
    P.ref("direction", "Direction (blank = square to the sketch)", kinds=["edge", "skedge", "axis", "face", "plane"], max=1,
          optional=True, show_if=SURFACE),
    P.enum("end", "End type", END_TYPES, "blind"),
    P.length("depth", "Depth", "10 mm", show_if={"end": ["blind", "symmetric"]}),
    P.ref("end_face", "Up to face", kinds=["face"], max=1, show_if={"end": "up_to_face"}),
    P.ref("end_body", "Up to part", kinds=["body"], max=1, show_if={"end": "up_to_body"}),
    P.ref("end_vertex", "Up to vertex", kinds=["vertex", "skpoint"], max=1, show_if={"end": "up_to_vertex"}),
    P.length("end_offset", "Offset", "0 mm", show_if={"end": ["up_to_face", "up_to_vertex"]}),
    P.boolean("flip", "Opposite direction", False),
    P.boolean("second", "Second direction", False, show_if={"end": ["blind", "through_all"]}),
    P.length("depth2", "Second depth", "10 mm", show_if={"end": "blind", "second": True}),
    *[solid_only(x) for x in THIN_PARAMS],
    P.boolean("draft", "Draft", False, show_if=SOLID),
    P.angle("draft_angle", "Draft angle", "3 deg", min="0 deg", show_if={"draft": True, **SOLID}),
    P.boolean("draft_flip", "Draft outward (wider at the end)", False, show_if={"draft": True, **SOLID}),
    P.scope(show_if={"op": ["add", "remove", "intersect"]}),
], description="Extrude sketch regions or flat faces into a solid, or cut with them. Thin makes a wall along the "
               "sketch curves (open sketches too); Draft tapers the sides from the sketch plane. Surface extrudes "
               "sketch curves or edges (open or closed) into a surface body without end caps.")
def extrude(ctx, p):
    if p.op == "surface":
        S.record_surface(ctx, extrude_surface(ctx, p))
        return
    faces, plane, sk_edges = profile_or_wall(ctx, p)
    _extrude_handles(ctx, faces, plane, p)
    tool = extrude_tool(ctx, faces, plane, sk_edges, p, p.op)
    if p.op in ("remove", "intersect") and p.end in ("blind", "through_all", "up_to_next") and not (p.second and p.end != "up_to_next"):
        # A cut that misses everything is never what was meant: if the other direction does cut, use it.
        scope = [r.body for r in p.scope] if p.scope else [b for b in ctx.solids() if not (b.tags.get("hardware") or b.tags.get("no_merge"))]

        def bites(t):
            return any(K.bboxes_overlap(b.shape, t.shape) and K.interference(b.shape, t.shape) > 1e-9 for b in scope)
        if scope and not bites(tool):
            from types import SimpleNamespace
            q = SimpleNamespace(**{**vars(p), "flip": not p.flip})
            try:
                other = extrude_tool(ctx, faces, plane, sk_edges, q, p.op)
            except (FeatureError, K.KernelError):
                other = None
            if other is not None and bites(other):
                tool = other
                ctx.info["direction"] = "reversed automatically (the other way cut nothing)"
                _extrude_handles(ctx, faces, plane, q)
            else:
                ctx.warn("this cut does not touch any part")
    ctx.apply(tool, p.op, p.scope or None)


@feature("revolve", "Revolve", category="Solid", icon="revolve", edit_logic=surface_edit(), params=[
    op_param(),
    P.ref("profile", "Faces and sketch regions to revolve", kinds=["sketch", "region", "face"], show_if=SOLID),
    P.ref("curves", "Sketch curves and edges to revolve", kinds=CURVE_KINDS, show_if=SURFACE),
    P.ref("axis", "Revolve axis", kinds=["skedge", "edge", "axis", "face"], max=1),
    P.enum("end", "Revolve type", [("full", "Full"), ("blind", "One direction"), ("symmetric", "Symmetric")], "full"),
    P.angle("angle", "Angle", "90 deg", show_if={"end": ["blind", "symmetric"]}),
    P.boolean("flip", "Opposite direction", False, show_if={"end": "blind"}),
    *[solid_only(x) for x in THIN_PARAMS],
    P.scope(show_if={"op": ["add", "remove", "intersect"]}),
], description="Revolve sketch regions or flat faces about an axis. Thin revolves a wall along the sketch curves "
               "(open sketches too). Surface revolves sketch curves or edges into a surface body.")
def revolve(ctx, p):
    axis = ctx.axis_of(p.axis[0])
    if p.op == "surface":
        wires, sk_edges, _ = surface_wires(ctx, p.curves)
        ang, start = (360.0, 0.0) if p.end == "full" else (p.angle, -p.angle / 2) if p.end == "symmetric" else \
            (-p.angle if p.flip else p.angle, 0.0)
        try:
            tool = S.revolve_sheet(wires, axis, ang, ctx.fid, sk_edges, start_deg=start)
        except K.KernelError as e:
            raise FeatureError(str(e), "curves") from e
        S.record_surface(ctx, tool)
        return
    faces, plane, sk_edges = profile_or_wall(ctx, p)
    if p.end == "full":
        tool = K.revolve(faces, axis, 360.0, ctx.fid, sk_edges)
    elif p.end == "symmetric":
        tool = K.revolve(faces, axis, p.angle, ctx.fid, sk_edges, start_deg=-p.angle / 2)
    else:
        tool = K.revolve(faces, axis, -p.angle if p.flip else p.angle, ctx.fid, sk_edges)
    if not K.is_valid(tool.shape) or K.volume(tool.shape) < 1e-9:
        raise FeatureError("revolve produced no valid solid (the profile must be on one side of the axis)")
    ctx.apply(tool, p.op, p.scope or None)


def path_wire(ctx, refs, param="path", what="path"):
    """One wire from a selection of path curves (a sketch, sketch curves, edges; one click on a curve body takes it all)."""
    edges, _, _ = S.edges_of_refs(ctx, refs, param, faces_too=False)
    return S.one_wire(edges, param, what)


@feature("sweep", "Sweep", category="Solid", icon="sweep", edit_logic=surface_edit(), params=[
    op_param(),
    P.ref("profile", "Faces and sketch regions to sweep", kinds=["sketch", "region", "face"], show_if=SOLID),
    P.ref("curves", "Sketch curves and edges to sweep", kinds=CURVE_KINDS, show_if=SURFACE),
    P.ref("path", "Sweep path", kinds=["sketch", "skedge", "edge"]),
    P.enum("orientation", "Profile", [("follow", "Follows the path"), ("fixed", "Keeps its orientation")], "follow"),
    P.angle("twist", "Twist along the path", "0 deg"),
    P.number("scale", "Scale at the end", 1.0, min=0.001, max=1000),
    P.ref("guide", "Guide curve (the profile turns and grows to stay on it)", kinds=["sketch", "skedge", "edge"], optional=True),
    P.scope(show_if={"op": ["add", "remove", "intersect"]}),
], description="Sweep a profile along a path: a sketch, sketch curves, edges or a curve (helix, spline, projected "
               "curve). Twist turns the profile steadily, Scale grows it, a guide curve steers and sizes it. Surface "
               "sweeps open or closed curves into a surface body.")
def sweep(ctx, p):
    path = path_wire(ctx, p.path)
    surface = p.op == "surface"
    if surface:
        wires, sk_edges, _ = surface_wires(ctx, p.curves)
        faces = None
    else:
        faces, plane, sk_edges = ctx.profile_faces(p.profile)
        wires = None
    plain = abs(p.twist) < 1e-9 and abs(p.scale - 1) < 1e-9 and not p.guide and p.orientation == "follow"
    try:
        if plain:
            tool = S.sweep_sheet(wires, path, ctx.fid, sk_edges) if surface else K.sweep(faces, path, ctx.fid)
        else:
            guide = path_wire(ctx, p.guide, "guide", "guide") if p.guide else None
            tool = S.sweep_controlled(faces, wires, path, ctx.fid, p.twist, p.scale, guide, p.orientation == "fixed")
    except K.KernelError as e:
        msg = str(e)
        raise FeatureError(msg, "guide" if "guide" in msg else "twist" if "twist" in msg and plain is False and not p.guide
                           else "path") from e
    if surface:
        S.record_surface(ctx, tool)
    else:
        ctx.apply(tool, p.op, p.scope or None)


LOFT_END = [("none", "None"), ("normal", "Normal to profile"), ("tangent", "Tangent to profile")]


def loft_sections(ctx, refs, surface, param):
    """The loft profiles in order: wires, and points (first / last only)."""
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeVertex
    from OCP.gp import gp_Pnt
    out = []
    groups = []                                  # consecutive curve refs of one sketch (or model edges) form one profile
    for r in refs:
        if isinstance(r, (SkPointRef, VertexRef)):
            groups.append(("point", [r]))
            continue
        if surface and isinstance(r, (SkEdgeRef, EdgeRef)):
            key = ("sk", r.sketch_id) if isinstance(r, SkEdgeRef) else ("edge", r.body.id)
            if groups and groups[-1][0] == key and not (isinstance(r, EdgeRef) and r.body.kind == "curve"):
                groups[-1][1].append(r)
            else:
                groups.append((key, [r]))
            continue
        groups.append(("one", [r]))
    for key, rs in groups:
        if key == "point":
            out.append(BRepBuilderAPI_MakeVertex(gp_Pnt(*rs[0].point)).Vertex())
        elif surface:
            edges, _, _ = S.edges_of_refs(ctx, rs, param)
            ws = S.wires_of_edges(edges, param)
            if len(ws) != 1:
                raise FeatureError("each loft profile must be one connected run of curves", param)
            out.append(ws[0])
        else:
            faces, _, _ = ctx.profile_faces(rs)
            if len(faces) != 1:
                raise FeatureError("each loft profile must be a single closed region", param)
            out.append(K.outer_wire(faces[0]))
    return out


@feature("loft", "Loft", category="Solid", icon="loft", edit_logic=surface_edit("profiles", "curves"), params=[
    op_param(),
    P.ref("profiles", "Profiles (in order)", kinds=["sketch", "region", "face", "skpoint", "vertex"], show_if=SOLID),
    P.ref("curves", "Profile curves (in order)", kinds=["sketch", "skedge", "edge", "region", "face", "skpoint", "vertex"],
          show_if=SURFACE),
    P.boolean("ruled", "Straight sides (ruled)", False),
    P.enum("start_cond", "Start", LOFT_END, "none", show_if={"ruled": False}),
    P.number("start_mag", "Start magnitude", 1.0, min=0.01, max=20, show_if={"ruled": False, "start_cond": ["normal", "tangent"]}),
    P.enum("end_cond", "End", LOFT_END, "none", show_if={"ruled": False}),
    P.number("end_mag", "End magnitude", 1.0, min=0.01, max=20, show_if={"ruled": False, "end_cond": ["normal", "tangent"]}),
    P.ref("guides", "Guide curves (each touches every profile)", kinds=["sketch", "skedge", "edge"], optional=True),
    P.ref("path", "Path (a centre line the profiles sit on)", kinds=["sketch", "skedge", "edge"], optional=True),
    P.scope(show_if={"op": ["add", "remove", "intersect"]}),
], description="Loft through two or more profiles; the first or last can be a point. End conditions make the loft leave "
               "a flat profile square to it or in its plane; guide curves or a path shape it between the profiles. "
               "Surface lofts open or closed curves into a surface body.")
def loft(ctx, p):
    surface = p.op == "surface"
    refs = p.curves if surface else p.profiles
    param = "curves" if surface else "profiles"
    if len(refs) < 2:
        e = FeatureError("select at least two profiles", param)
        e.incomplete = len(refs) == 0
        raise e
    sections = loft_sections(ctx, refs, surface, param)
    if len(sections) < 2:
        raise FeatureError("select at least two profiles (curves of one sketch count as one profile)", param)
    start = (p.start_cond, p.start_mag) if (p.start_cond != "none" and not p.ruled) else None
    end = (p.end_cond, p.end_mag) if (p.end_cond != "none" and not p.ruled) else None
    try:
        if p.guides:
            from . import _loft
            guides = S.wires_of_edges(S.edges_of_refs(ctx, p.guides, "guides", faces_too=False)[0], "guides")
            tool = _loft.guided_loft(sections, guides, ctx.fid, not surface)
        elif p.path:
            tool = S.loft_along_path(sections, path_wire(ctx, p.path), ctx.fid, not surface)
        elif start or end:
            tool = S.loft_conditioned(sections, ctx.fid, not surface, start, end)
        elif surface:
            tool = S.loft_sheet(sections, ctx.fid, p.ruled)
        else:
            tool = K.loft(sections, ctx.fid, ruled=p.ruled)
    except K.KernelError as e:
        msg = str(e)
        raise FeatureError(msg, "guides" if "guide" in msg else "path" if "path" in msg else
                           "start_cond" if "end condition" in msg else param) from e
    if surface:
        S.record_surface(ctx, tool)
        return
    if K.volume(tool.shape) < 0:
        tool.shape.Reverse()
    ctx.apply(tool, p.op, p.scope or None)


@feature("primitive", "Primitive", category="Solid", icon="box", params=[
    P.op(),
    P.enum("shape", "Shape", [("box", "Box"), ("cylinder", "Cylinder"), ("sphere", "Sphere"), ("cone", "Cone")], "box", style="tabs"),
    P.length("x", "Size X", "20 mm", show_if={"shape": "box"}),
    P.length("y", "Size Y", "20 mm", show_if={"shape": "box"}),
    P.length("z", "Size Z", "20 mm", show_if={"shape": "box"}),
    P.length("dia", "Diameter", "20 mm", show_if={"shape": ["cylinder", "sphere", "cone"]}),
    P.length("dia2", "Top diameter", "0 mm", show_if={"shape": "cone"}),
    P.length("height", "Height", "20 mm", show_if={"shape": ["cylinder", "cone"]}),
    P.boolean("centered", "Centered on the plane origin", True),
    P.ref("plane", "Placement plane (blank = Top)", kinds=["plane", "face"], max=1, optional=True),
    P.length("px", "Offset X", "0 mm"),
    P.length("py", "Offset Y", "0 mm"),
    P.length("pz", "Offset Z", "0 mm"),
    P.scope(show_if={"op": ["add", "remove", "intersect"]}),
], description="A box, cylinder, sphere or cone placed on a plane. Quick stock or tool shapes.")
def primitive(ctx, p):
    plane = ctx.plane_of(p.plane[0]) if p.plane else STD_PLANES["top"]
    plane = Plane(plane.to_world(p.px, p.py, p.pz), plane.x, plane.normal)
    fid = ctx.fid
    if p.shape == "box":
        x0, y0 = (-p.x / 2, -p.y / 2) if p.centered else (0.0, 0.0)
        tool = K.box_tool(plane, x0, y0, x0 + p.x, y0 + p.y, 0.0, p.z, fid)
    elif p.shape == "cylinder":
        tool = K.cylinder_tool(Axis(plane.origin, plane.normal), p.dia / 2, p.height, fid, "cyl")
    elif p.shape == "cone":
        tool = K.cone_tool(Axis(plane.origin, plane.normal), p.dia / 2, p.dia2 / 2, p.height, fid, "cone")
    else:
        from OCP.BRepPrimAPI import BRepPrimAPI_MakeSphere
        from OCP.gp import gp_Pnt
        s = BRepPrimAPI_MakeSphere(gp_Pnt(*plane.origin), p.dia / 2).Shape()
        tool = K.Tool(s, K.fresh_names(s, fid, "sphere"))
    ctx.apply(tool, p.op, p.scope or None)
