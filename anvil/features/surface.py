"""Surface tools: offset surface, fill, boundary surface, extend, knit, enclose.

Surface bodies are `Body(kind="surface")`: a face, a shell, or several.  Solid features leave them alone; the
tools here make, join and close them, and Thicken / Enclose / Knit turn them into solids."""
from collections import defaultdict
from dataclasses import replace

import numpy as np

from .. import kernel as K
from .. import topo
from . import _surf as S
from ..engine import FaceRef, EdgeRef, BodyRef, SkEdgeRef, SketchRef, SkPointRef, VertexRef, PlaneRef
from ..feature import feature, P, FeatureError
from ..geom import face_info, edge_info

CURVES = ["sketch", "skedge", "edge"]
CONTINUITY = [("position", "Position"), ("tangent", "Tangent"), ("curvature", "Curvature")]
ORDER = {"position": 0, "tangent": 1, "curvature": 2}


def faces_of_refs(refs, param="faces"):
    """Faces from a selection of faces and bodies, grouped by body id (insertion order kept)."""
    groups = defaultdict(list)
    seen = set()
    for r in refs:
        fs = [r.face] if isinstance(r, FaceRef) else r.body.faces() if isinstance(r, BodyRef) else None
        if fs is None:
            raise FeatureError("select faces or surfaces", param)
        if isinstance(r, BodyRef) and r.body.kind == "curve":
            raise FeatureError("a curve has no faces: select faces or surfaces", param)
        for f in fs:
            if hash(f) not in seen:
                seen.add(hash(f))
                groups[r.body.id].append(f)
    return groups


def body_became(ctx, body, shape, names):
    """Put a new shape on a body, switching its kind (and default name) when a surface closed into a solid."""
    kind = K.shape_kind(shape)
    name = body.name
    if kind != body.kind and name.split(" ")[0] in ("Surface", "Part", "Curve"):
        name = K._auto_name({k: v for k, v in ctx.bodies.items() if k != body.id}, kind)
    b = replace(body, shape=shape, names=names, kind=kind, name=name)
    ctx.set_body(b)
    return b


@feature("offset_surface", "Offset surface", category="Surface", icon="offsetsurface", params=[
    P.ref("faces", "Faces or surfaces to offset", kinds=["face", "body"]),
    P.length("distance", "Distance (0 copies the faces)", "2 mm", min="0 mm"),
    P.boolean("flip", "Opposite direction", False),
], description="A new surface at a distance from faces of a part or of another surface (0 copies them). Neighbouring "
               "faces stay joined.")
def offset_surface(ctx, p):
    groups = faces_of_refs(p.faces)
    d = -p.distance if p.flip else p.distance
    first = next(iter(groups.values()))[0]
    pn = K.face_sample(first)
    if pn is not None:
        ctx.info["handles"] = [{"param": "distance", "origin": pn[0].tolist(), "dir": (pn[1] * (-1 if p.flip else 1)).tolist()}]
    for bid, faces in groups.items():
        try:
            tool = S.offset_sheet(faces, d, ctx.fid)
        except K.KernelError as e:
            raise FeatureError(str(e), "distance") from e
        S.record_surface(ctx, tool)
    ctx.info["area"] = round(sum(S.area(ctx.bodies[b].shape) for b in ctx.state.made.get(ctx.fid, [])), 6)


def _boundary(ctx, refs, order, param="edges"):
    """[(edge, support face or None, order)] for a fill boundary, plus the surface bodies the edges belong to."""
    from ..engine import RegionRef
    items, owners, seen = [], {}, set()
    plain = []
    for r in refs:
        if isinstance(r, EdgeRef) and r.body.kind != "curve":
            if hash(r.edge) not in seen:
                seen.add(hash(r.edge))
                items.append([r.edge, r.body])
                if r.body.kind == "surface":
                    owners[r.body.id] = r.body
        else:
            plain.append(r)
    if plain:
        es, _, _ = S.edges_of_refs(ctx, plain, param, faces_too=False)
        for e in es:
            if hash(e) not in seen:
                seen.add(hash(e))
                items.append([e, None])
    if not items:
        raise FeatureError("select the edges round the opening", param)
    centre = S.centroid(K.compound([e for e, _ in items]))
    out = []
    for e, body in items:
        sup = S.support_face(body, e, centre) if (body is not None and order > 0) else None
        out.append((e, sup, order if sup is not None else 0))
    return out, list(owners.values())


def _guides(ctx, refs):
    pts, curves = [], []
    for r in refs or []:
        if isinstance(r, (SkPointRef, VertexRef)):
            pts.append(r.point)
        elif isinstance(r, (SkEdgeRef, EdgeRef)):
            curves += (r.body.edges() if isinstance(r, EdgeRef) and r.body.kind == "curve" else [r.edge])
        elif isinstance(r, SketchRef):
            curves += list(r.sketch.edges.values())
    return pts, curves


def join_surfaces(ctx, parts, bodies, tol, make_solid, fid, what="patch"):
    """Sew [(shape, names)] with the given surface bodies into one; the first body keeps its id, the others go.
    Returns (body, open edge count)."""
    allp = list(parts) + [(b.shape, b.names) for b in bodies]
    sh, names, free = S.sew_named(allp, tol, fid)
    if len(S.components(sh)) > 1 and len(allp) > 1:
        raise FeatureError(f"the {what} does not touch the surfaces it should join (gap larger than the tolerance)")
    shape = sh
    if make_solid and free == 0:
        solid = S.solid_from_closed(sh)
        if solid is not None:
            shape = solid
            names = {hash(f): names[hash(f)] for f in topo.faces(solid) if hash(f) in names}
            K.name_new_faces(solid, names, f"{fid}/face")
    if bodies:
        for b in bodies[1:]:
            ctx.remove_body(b.id)
        return body_became(ctx, bodies[0], shape, names), free
    kind = K.shape_kind(shape)
    b = ctx.add_body(shape, names, name=K._auto_name(ctx.bodies, kind), kind=kind)
    return b, free


@feature("fill", "Fill", category="Surface", icon="fill", params=[
    P.enum("op", "Result", [("new", "New surface"), ("add", "Add to surface")], "new", style="tabs",
           help="Add joins the patch to the surfaces whose edges it was built on (one surface body)."),
    P.ref("edges", "Boundary edges (a closed loop)", kinds=CURVES),
    P.enum("continuity", "Match the neighbouring faces in", CONTINUITY, "position", style="tabs"),
    P.ref("guides", "Guide points and curves the patch passes through", kinds=["skpoint", "vertex", "skedge", "edge"], optional=True),
    P.boolean("solid", "Make a solid when this closes the surface", True, show_if={"op": "add"}),
], description="A surface patch through a closed loop of edges or sketch curves: closes an opening in a surface or a "
               "part, tangent or curvature-continuous to the faces round it where asked. A flat loop gives a plane.")
def fill(ctx, p):
    order = ORDER[p.continuity]
    boundary, owners = _boundary(ctx, p.edges, order)
    pts, curves = _guides(ctx, p.guides)
    try:
        tool = S.fill_patch(boundary, ctx.fid, pts, curves)
    except K.KernelError as e:
        raise FeatureError(str(e), "edges") from e
    errs = getattr(tool, "errors", {}) or {}
    if order > 0 and not any(b[1] is not None for b in boundary):
        ctx.warn("none of these edges has a face next to it to be tangent to: the patch only passes through them")
    elif order > 0 and errs.get("g1", 0.0) > 0.02:
        ctx.warn("the patch could not be made tangent all the way round (the faces round the opening are too steep "
                 "for one patch): it only passes through the edges there")
    ctx.info.update(area=round(S.area(tool.shape), 6), **{k: round(v, 9) for k, v in errs.items()})
    if p.op == "add" and owners:
        body, free = join_surfaces(ctx, [(tool.shape, tool.names)], owners, 1e-3, p.solid, ctx.fid)
        ctx.info.update(open_edges=free, result=body.kind)
        return
    S.record_surface(ctx, tool)


@feature("boundary_surface", "Boundary surface", category="Surface", icon="boundarysurface", params=[
    P.ref("u", "Curves in the first direction (in order)", kinds=CURVES),
    P.ref("v", "Curves in the second direction (optional)", kinds=CURVES, optional=True),
    P.enum("continuity", "Match the neighbouring faces in", CONTINUITY, "position", style="tabs", show_if=None),
], description="A surface between curves: through two or more curves in one direction, or bounded by curves in two "
               "directions (two and two form the outline, further ones shape the inside). Edges of existing "
               "faces can be matched in tangent or curvature.")
def boundary_surface(ctx, p):
    from .solids import loft_sections
    us = loft_sections(ctx, p.u, True, "u")
    if not p.v:
        if len(us) < 2:
            raise FeatureError("select at least two curves (or add curves in the second direction)", "u")
        if ORDER[p.continuity] == 0:
            try:
                tool = S.loft_sheet(us, ctx.fid)
            except K.KernelError as e:
                raise FeatureError(str(e), "u") from e
            ctx.info["area"] = round(S.area(tool.shape), 6)
            S.record_surface(ctx, tool)
            return
    vs = loft_sections(ctx, p.v, True, "v") if p.v else []
    if len(us) < 2 and len(vs) < 2:
        raise FeatureError("select two curves in at least one direction", "u")
    order = ORDER[p.continuity]
    # the outline: the first and last curve of each direction (with one direction only, their ends are joined by lines)
    outer_refs, inner_edges = [], []

    def split(group, refs, param):
        if len(group) >= 2:
            return [group[0], group[-1]], group[1:-1]
        return list(group), []
    uo, ui = split(us, p.u, "u")
    vo, vi = split(vs, p.v, "v")
    body_of = {}
    for r in list(p.u) + list(p.v or []):
        if isinstance(r, EdgeRef) and r.body.kind != "curve":
            body_of[hash(r.edge)] = r.body
    outline = []
    for w in uo + vo:
        outline += topo.edges(w)
    if not vs or not us:                      # two curves in one direction: close the outline with straight ends
        a, b = (uo if us else vo)
        (a0, a1, _), (b0, b1, _) = S.wire_ends(a), S.wire_ends(b)
        from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeEdge
        from OCP.gp import gp_Pnt
        if np.linalg.norm(a0 - b0) + np.linalg.norm(a1 - b1) > np.linalg.norm(a0 - b1) + np.linalg.norm(a1 - b0):
            b0, b1 = b1, b0
        for q0, q1 in ((a0, b0), (a1, b1)):
            if np.linalg.norm(q0 - q1) > 1e-7:
                outline.append(BRepBuilderAPI_MakeEdge(gp_Pnt(*q0), gp_Pnt(*q1)).Edge())
    centre = S.centroid(K.compound(outline))
    boundary = []
    for e in outline:
        body = body_of.get(hash(e))
        sup = S.support_face(body, e, centre) if (body is not None and order > 0) else None
        boundary.append((e, sup, order if sup is not None else 0))
    for w in ui + vi:
        inner_edges += topo.edges(w)
    try:
        tool = S.fill_patch(boundary, ctx.fid, (), inner_edges, role="boundary")
    except K.KernelError as e:
        msg = str(e)
        if "loop" in msg:
            msg = "the outer curves of the two directions must meet at their ends (they do not close into a loop)"
        raise FeatureError(msg, "v" if p.v else "u") from e
    ctx.info["area"] = round(S.area(tool.shape), 6)
    S.record_surface(ctx, tool)


@feature("extend_surface", "Extend surface", category="Surface", icon="extendsurface", params=[
    P.ref("edges", "Open edges of a surface (or the surface: all its open edges)", kinds=["edge", "body"]),
    P.length("distance", "Distance", "5 mm", min="0.001 mm"),
], description="Grow a surface past its open edges. Faces that are a whole patch of their surface (extruded, revolved, "
               "swept and lofted sheets) continue along the surface itself; trimmed faces get a tangent strip.")
def extend_surface(ctx, p):
    per_body = defaultdict(list)
    for r in p.edges:
        if isinstance(r, BodyRef):
            if r.body.kind != "surface":
                raise FeatureError("select a surface, or open edges of one", "edges")
            per_body[r.body.id] += S.free_edges(r.body.shape)
        else:
            if r.body.kind != "surface":
                raise FeatureError("only the open edges of a surface can be extended (use Move face on a part)", "edges")
            per_body[r.body.id].append(r.edge)
    first = True
    for bid, edges in per_body.items():
        body = ctx.body(bid)
        ef = body.edge_faces()
        free = {hash(e) for e in S.free_edges(body.shape)}
        by_face = defaultdict(list)
        face_of = {}
        seen = set()
        for e in edges:
            if hash(e) in seen:
                continue
            seen.add(hash(e))
            fs = ef.get(hash(e), [])
            if hash(e) not in free or len(fs) != 1:
                raise FeatureError("one of the edges is not an open edge of the surface", "edges")
            by_face[hash(fs[0])].append(e)
            face_of[hash(fs[0])] = fs[0]
        if first and edges:
            e0 = edges[0]
            f0 = ef[hash(e0)][0]
            i = edge_info(e0)
            try:
                strip = S.tangent_strip(f0, e0, 1.0)
                c1 = S.centroid(strip)
                c0 = np.array(i["centroid"])
                d = (c1 - c0) / max(np.linalg.norm(c1 - c0), 1e-12)
                ctx.info["handles"] = [{"param": "distance", "origin": c0.tolist(), "dir": d.tolist()}]
            except Exception:  # noqa: BLE001
                pass
            first = False
        parts = []
        for f in body.faces():
            nm = body.face_name(f)
            sel = by_face.get(hash(f))
            if not sel:
                parts.append((f, {hash(f): nm}))
                continue
            sides = [S.edge_side(f, e) for e in sel]
            done = False
            if all(sides) and S.is_untrimmed(f):
                try:
                    g = S.extend_face(f, set(sides), p.distance)
                    parts.append((g, {hash(g): nm}))
                    done = True
                except Exception:  # noqa: BLE001
                    done = False
            if not done:
                parts.append((f, {hash(f): nm}))
                for e in sel:
                    try:
                        st = S.tangent_strip(f, e, p.distance)
                    except K.KernelError as ex:
                        raise FeatureError(str(ex), "edges") from ex
                    parts.append((st, {hash(st): f"{ctx.fid}/extend"}))
        if len(parts) == 1:
            shape, names = parts[0]
        else:
            shape, names, _ = S.sew_named(parts, 1e-5, ctx.fid, "extend")
        ctx.set_body(body.with_shape(shape, dict(names)))
    ctx.info["area"] = round(sum(S.area(ctx.body(b).shape) for b in per_body), 6)


def _surface_inputs(ctx, refs, param="surfaces", planes=True):
    """[(shape, names)] and the surface bodies used up, from a selection of surfaces, faces and planes."""
    parts, used = [], []
    loose = defaultdict(list)
    for r in refs:
        if isinstance(r, BodyRef):
            if r.body.kind != "surface":
                raise FeatureError(f"{r.body.name} is not a surface (select surfaces, faces or planes)", param)
            parts.append((r.body.shape, r.body.names))
            used.append(r.body)
        elif isinstance(r, FaceRef):
            loose[r.body.id].append(r)
        elif isinstance(r, PlaneRef) and planes:
            f = S.big_plane_face(r.plane, ctx.model_size() * 4 + 100.0)
            parts.append((f, {hash(f): f"{ctx.fid}/plane"}))
        else:
            raise FeatureError("select surfaces, faces or planes", param)
    for bid, rs in loose.items():
        body = rs[0].body
        if body.kind == "surface" and len(rs) == len(body.faces()):
            parts.append((body.shape, body.names))
            used.append(body)
        else:
            for r in rs:
                parts.append((r.face, {hash(r.face): r.name}))
    return parts, used


@feature("knit", "Knit surfaces", category="Surface", icon="knit", params=[
    P.ref("surfaces", "Surfaces and faces to join", kinds=["body", "face"]),
    P.length("tolerance", "Largest gap to close", "0.01 mm", min="0.000001 mm", max="10 mm"),
    P.boolean("solid", "Make a solid when the result is closed", True),
    P.boolean("keep", "Keep the original surfaces", False),
], description="Join surfaces that meet along their edges into one surface body (gaps up to the tolerance are closed). "
               "If the result is watertight it becomes a solid part.")
def knit(ctx, p):
    parts, used = _surface_inputs(ctx, p.surfaces, planes=False)
    if len(parts) < 2 and not p.solid:
        raise FeatureError("select two or more surfaces to join", "surfaces")
    sh, names, free = S.sew_named(parts, p.tolerance, ctx.fid)
    comps = S.components(sh)
    if len(comps) > 1:
        ctx.warn(f"the surfaces form {len(comps)} separate pieces: they do not all meet within the tolerance")
    shape = sh
    if p.solid and free == 0 and len(comps) == 1:
        solid = S.solid_from_closed(sh)
        if solid is not None:
            shape = solid
            names = {hash(f): names[hash(f)] for f in topo.faces(solid) if hash(f) in names}
            K.name_new_faces(solid, names, f"{ctx.fid}/face")
    kind = K.shape_kind(shape)
    if used and not p.keep:
        for b in used[1:]:
            ctx.remove_body(b.id)
        body_became(ctx, used[0], shape, names)
    else:
        ctx.add_body(shape, names, name=K._auto_name(ctx.bodies, kind), kind=kind)
    ctx.info.update(open_edges=free, result=kind, faces=len(topo.faces(shape)))
    if kind == "solid":
        ctx.info["volume"] = round(K.volume(shape), 6)


@feature("enclose", "Enclose", category="Surface", icon="enclose", params=[
    P.op(default="new"),
    P.ref("surfaces", "Surfaces, faces and planes round a volume", kinds=["body", "face", "plane"]),
    P.boolean("keep", "Keep the surfaces", False),
    P.scope(show_if={"op": ["add", "remove", "intersect"]}),
], description="Make a solid from the space that surfaces, faces and planes close off between them. The surfaces "
               "may run past each other: every closed pocket they form becomes solid.")
def enclose(ctx, p):
    parts, used = _surface_inputs(ctx, p.surfaces)
    shape = None
    try:
        sh, names, free = S.sew_named(parts, 1e-6, ctx.fid)
        if free == 0 and len(S.components(sh)) == 1:
            shape = S.solid_from_closed(sh)
    except Exception:  # noqa: BLE001
        shape = None
    names_in = {}
    in_faces = []
    for s, nm in parts:
        names_in.update(nm)
        in_faces += topo.faces(s)
    if shape is not None:
        tool_names = {hash(f): names[hash(f)] for f in topo.faces(shape) if hash(f) in names}
    else:
        from OCP.BOPAlgo import BOPAlgo_MakerVolume
        mv = BOPAlgo_MakerVolume()
        mv.SetArguments(K._list([s for s, _ in parts]))
        mv.SetIntersect(True)
        mv.SetAvoidInternalShapes(True)
        mv.SetFuzzyValue(1e-6)
        try:
            mv.Perform()
            okk = not mv.HasErrors()
        except Exception:  # noqa: BLE001
            okk = False
        sols = K.solids_of(mv.Shape()) if okk else []
        sols = [s for s in sols if K.is_valid(s) and abs(K.volume(s)) > 1e-9]
        if not sols:
            raise FeatureError("these surfaces do not close off a volume (check for gaps between them)", "surfaces")
        for s in sols:
            if K.volume(s) < 0:
                s.Reverse()
        shape = sols[0] if len(sols) == 1 else K.compound(sols)
        res = {hash(f) for f in topo.faces(shape)}
        tool_names = {}
        for f in in_faces:
            nm = names_in.get(hash(f))
            if nm is None:
                continue
            try:
                mods = list(mv.Modified(f))
            except Exception:  # noqa: BLE001
                mods = []
            for m in mods:
                if hash(m) in res:
                    tool_names.setdefault(hash(m), nm)
            if hash(f) in res:
                tool_names.setdefault(hash(f), nm)
    K.name_new_faces(shape, tool_names, f"{ctx.fid}/face")
    if not p.keep:
        for b in used:
            ctx.remove_body(b.id)
    ctx.info["volume"] = round(K.volume(shape), 6)
    ctx.apply(K.Tool(shape, tool_names), p.op, p.scope or None)
