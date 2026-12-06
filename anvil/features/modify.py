"""Features that modify existing parts: fillet, chamfer, shell, draft, move face, delete face."""
from collections import defaultdict

import numpy as np

from .. import kernel as K
from .. import topo
from ..engine import FaceRef, EdgeRef, BodyRef
from ..feature import feature, P, FeatureError
from ..geom import face_info, edge_info, Axis, T_translate, T_rotate
from ..geom import distance as geom_distance


def edges_by_body(ctx, refs):
    """Group selected edges (or all edges of selected faces / bodies) by body id, de-duplicated."""
    groups = defaultdict(dict)
    for r in refs:
        if isinstance(r, EdgeRef):
            groups[r.body.id][hash(r.edge)] = r.edge
        elif isinstance(r, FaceRef):
            for e in topo.edges(r.face):
                groups[r.body.id][hash(e)] = e
        elif isinstance(r, BodyRef):
            for e in r.body.edges():
                groups[r.body.id][hash(e)] = e
    out = {}
    for bid, d in groups.items():
        body = ctx.body(bid)
        ef = body.edge_faces()
        keep = []
        for e in d.values():
            fs = ef.get(hash(e), [])
            # a seam (the same face on both sides) or a tangent line between smooth faces cannot be rounded or bevelled
            if len(fs) == 2 and hash(fs[0]) != hash(fs[1]) and K.edge_convexity(body, e, ef) != "smooth":
                keep.append(e)
        if keep:
            out[bid] = keep
    if groups and not out:
        raise FeatureError("none of the selected edges has a corner to work on (they are seams or already smooth)", "edges")
    return out


def _full_round(ctx, ref):
    """Replace a face by a half-round between its two long neighbours (the top of a rib, the end of a tab)."""
    body = ctx.body(ref.body.id)
    face = next((f for f in body.faces() if f.IsSame(ref.face)), ref.face)
    ef = body.edge_faces()
    i = face_info(face)
    fid = ctx.fid
    if i["type"] == "plane":
        n = np.array(i["normal"])
        # neighbours across straight edges, as (edge, face, plane normal, offset)
        sides = []
        for e in topo.edges(face):
            ei = edge_info(e)
            other = [g for g in ef.get(hash(e), []) if not g.IsSame(face)]
            if ei["type"] != "line" or len(other) != 1:
                continue
            gi = face_info(other[0])
            if gi["type"] == "plane" and abs(np.dot(gi["normal"], n)) < 1e-6:
                sides.append((e, other[0], np.array(gi["normal"]), np.array(ei["centroid"]), np.array(ei["dir"]), ei["length"]))
        best = None
        for a in range(len(sides)):
            for b in range(a + 1, len(sides)):
                na, nb = sides[a][2], sides[b][2]
                if np.dot(na, nb) > -1 + 1e-9:
                    continue                         # not facing away from each other
                w = abs(float((sides[b][3] - sides[a][3]) @ na))
                conv = [K.edge_convexity(body, sides[k][0], ef) for k in (a, b)]
                if w > 1e-9 and conv[0] == conv[1] and conv[0] in ("convex", "concave") and (best is None or w < best[0]):
                    best = (w, sides[a], sides[b], conv[0])
        if best is not None:
            w, sa, sb, conv = best
            r = w / 2
            sgn = -1.0 if conv == "convex" else 1.0            # corners are cut off outside corners, filled in inside ones
            block = K.prism([face], n * (sgn * r), fid)
            d = sa[4]
            mid = (sa[3] + sb[3]) / 2
            mid = mid - d * float((mid - np.array(i["centroid"])) @ d)           # centre of the strip
            L = max(sa[5], sb[5]) * 2 + 4 * r + 10
            cyl = K.cylinder_tool(Axis(mid + n * (sgn * r) - d * (L / 2), d), r, L, fid, "fillet", xdir=n * sgn)
            try:
                tool = K.cut_tool(block, cyl, fid)
            except K.KernelError as e:
                raise FeatureError("the full round could not be built on this face", "center_face") from e
            if K.volume(tool.shape) < 1e-12:
                raise FeatureError("the full round could not be built on this face", "center_face")
            for f in tool.faces():
                nm = tool.names.get(hash(f), "")
                tool.names[hash(f)] = f"{fid}/fillet" if face_info(f)["type"] == "cylinder" else f"{fid}/side"
            ctx.apply(tool, "remove" if conv == "convex" else "add", [body.id], record=False)
            after = ctx.bodies.get(body.id)
            if after is not None:                    # the round is cut as two quarters: make it one face
                shape, nm = K.unify(after.shape, after.names)
                sols = K.solids_of(shape)
                if len(sols) == 1:
                    ctx.set_body(after.with_shape(sols[0], nm))
            ctx.info["radius"] = round(r, 6)
            return
    # curved case (the rim of a tube...): fillet both long edges a hair under half the width; a thread-thin flat remains
    edges = sorted([e for e in topo.edges(face) if len(ef.get(hash(e), [])) == 2
                    and K.edge_convexity(body, e, ef) in ("convex", "concave")], key=lambda e: -edge_info(e)["length"])
    pair = None
    for a in range(len(edges)):
        va = {hash(v) for v in topo.vertices(edges[a])}
        for b in range(a + 1, len(edges)):
            if not va & {hash(v) for v in topo.vertices(edges[b])} or len(edges) == 2:
                pair = (edges[a], edges[b])
                break
        if pair:
            break
    if pair is None:
        raise FeatureError("a full round needs a face with two long opposite edges (the top of a wall, the end of a tab)", "center_face")
    w = geom_distance(pair[0], pair[1])
    if w is None or w["distance"] < 1e-6:
        raise FeatureError("the two sides of this face meet: there is no width to round over", "center_face")
    r = w["distance"] / 2 * (1 - 2e-4)
    try:
        ctx.set_body(K.fillet(body, list(pair), r, fid))
    except K.KernelError as e:
        raise FeatureError("the full round could not be built on this face (its width must be constant)", "center_face") from e
    ctx.info["radius"] = round(r, 6)
    ctx.info["note"] = "curved full round: a flat strip of 0.02 % of the width remains at the top"


def _radius_points(ctx, text):
    """'0.5: 4 mm, 0.75: 2' -> [(0.5, 4.0), (0.75, 2.0)]."""
    out = []
    for tok in str(text or "").replace(";", ",").split(","):
        tok = tok.strip()
        if not tok:
            continue
        if ":" not in tok:
            raise FeatureError(f"write each control point as position : radius (got '{tok}')", "radius_points")
        a, b = tok.split(":", 1)
        try:
            u = float(a.strip().rstrip("%")) / (100.0 if a.strip().endswith("%") else 1.0)
        except ValueError:
            raise FeatureError(f"'{a.strip()}' is not a position between 0 and 1", "radius_points") from None
        if not 0.0 < u < 1.0:
            raise FeatureError("control point positions must lie between 0 and 1 (the ends have their own radii)", "radius_points")
        try:
            r = ctx.length(b.strip())
        except Exception as e:  # noqa: BLE001
            raise FeatureError(f"radius '{b.strip()}': {e}", "radius_points") from e
        if r <= 0:
            raise FeatureError("a control point radius must be larger than zero", "radius_points")
        out.append((u, r))
    return out


@feature("fillet", "Fillet", category="Modify", icon="fillet", params=[
    P.enum("mode", "Type", [("constant", "Constant"), ("variable", "Variable"), ("full", "Full round")], "constant", style="tabs"),
    P.ref("edges", "Edges or faces to fillet", kinds=["edge", "face", "body"], show_if={"mode": ["constant", "variable"]}),
    P.length("radius", "Radius", "2 mm", min="0.001 mm", show_if={"mode": "constant"}),
    P.length("radius_start", "Start radius", "1 mm", min="0 mm", show_if={"mode": "variable"}),
    P.length("radius_end", "End radius", "3 mm", min="0 mm", show_if={"mode": "variable"}),
    P.string("radius_points", "Radii in between (position 0-1 : radius, ...)", "", show_if={"mode": "variable"},
             help="Control points along the edge, e.g.  0.5: 4 mm   or   0.25: 2, 0.75: 5 mm.  The position runs from 0 "
                  "(the start of the edge) to 1 (its end); the radius is blended smoothly through all the points."),
    P.boolean("swap", "Swap ends", False, show_if={"mode": "variable"}),
    P.ref("center_face", "Face to round over completely", kinds=["face"], show_if={"mode": "full"}),
], description="Round edges: one radius, a radius that changes along the edge, or a full round that replaces a narrow "
               "face. Selecting a face rounds all of its edges; edges that continue smoothly are rounded along with the one picked.")
def fillet(ctx, p):
    if p.mode == "full":
        for r in p.center_face:
            _full_round(ctx, r)
        return
    if p.mode == "variable":
        r1, r2 = (p.radius_end, p.radius_start) if p.swap else (p.radius_start, p.radius_end)
        if max(r1, r2) < 1e-6:
            raise FeatureError("one of the two radii must be larger than zero", "radius_end")
        r1, r2 = max(r1, 1e-4), max(r2, 1e-4)
        profile = None
        mids = _radius_points(ctx, p.radius_points)
        if mids:
            if p.swap:
                mids = [(1 - u, r) for u, r in mids]
            profile = [(0.0, r1)] + sorted(mids) + [(1.0, r2)]
            ctx.info["radii"] = [[round(u, 6), round(r, 6)] for u, r in profile]
        for bid, edges in edges_by_body(ctx, p.edges).items():
            try:
                ctx.set_body(K.fillet(ctx.body(bid), edges, r1, ctx.fid, r2, profile))
            except K.KernelError as e:
                raise FeatureError(str(e), "radius_points" if profile else "radius_end") from e
        return
    for bid, edges in edges_by_body(ctx, p.edges).items():
        ctx.set_body(K.fillet(ctx.body(bid), edges, p.radius, ctx.fid))


@feature("chamfer", "Chamfer", category="Modify", icon="chamfer", params=[
    P.ref("edges", "Edges or faces to chamfer", kinds=["edge", "face", "body"]),
    P.enum("mode", "Type", [("equal", "Equal distance"), ("two", "Two distances"), ("angle", "Distance and angle")], "equal"),
    P.length("distance", "Distance", "1 mm", min="0.001 mm"),
    P.length("distance2", "Second distance", "1 mm", min="0.001 mm", show_if={"mode": "two"}),
    P.angle("angle", "Angle", "30 deg", min="0.1 deg", max="89.9 deg", show_if={"mode": "angle"}),
    P.boolean("flip", "Measure from the other face", False, show_if={"mode": ["two", "angle"]}),
], description="Bevel edges: equal distance, two distances, or a distance and an angle.")
def chamfer(ctx, p):
    for bid, edges in edges_by_body(ctx, p.edges).items():
        ctx.set_body(K.chamfer(ctx.body(bid), edges, p.distance, ctx.fid, p.distance2 if p.mode == "two" else None,
                               p.angle if p.mode == "angle" else None, p.flip))


@feature("shell", "Shell", category="Modify", icon="shell", params=[
    P.ref("faces", "Faces to remove (or a part to hollow)", kinds=["face", "body"]),
    P.length("thickness", "Wall thickness", "2 mm", min="0.001 mm"),
    P.boolean("outward", "Shell outward", False),
    P.ref("thick_faces", "Walls with another thickness (optional)", kinds=["face"], optional=True),
    P.length("thickness2", "Their thickness", "4 mm", min="0.001 mm"),
], description="Hollow a part, leaving walls of the given thickness. Selected faces are opened; single walls can be "
               "given another thickness (a thicker floor, a thinner lid seat).")
def shell(ctx, p):
    groups = defaultdict(list)
    for r in p.faces:
        if isinstance(r, FaceRef):
            groups[r.body.id].append(r.face)
        else:
            groups[r.body.id]
    other = defaultdict(list)
    for r in p.thick_faces or []:
        other[r.body.id].append(r.face)
    for bid in other:
        if bid not in groups:
            raise FeatureError("a wall with another thickness belongs to a part that is not being shelled", "thick_faces")
    for bid, faces in groups.items():
        body = ctx.body(bid)
        if faces:
            opened = {hash(f) for f in faces}
            if any(hash(f) in opened for f in other.get(bid, [])):
                raise FeatureError("a face cannot be both opened and given a wall thickness", "thick_faces")
            try:
                ctx.set_body(K.shell(body, faces, p.thickness, ctx.fid, p.outward,
                                     [(f, p.thickness2) for f in other.get(bid, [])] or None))
            except K.KernelError as e:
                raise FeatureError(str(e), "thickness2" if other.get(bid) else "thickness") from e
        else:
            # closed hollow: offset inward and subtract
            from OCP.BRepOffsetAPI import BRepOffsetAPI_MakeOffsetShape
            from OCP.BRepOffset import BRepOffset_Skin
            from OCP.GeomAbs import GeomAbs_Intersection
            mk = BRepOffsetAPI_MakeOffsetShape()
            mk.PerformByJoin(body.shape, -p.thickness, 1e-4, BRepOffset_Skin, False, False, GeomAbs_Intersection)
            if not mk.IsDone():
                raise FeatureError("hollow failed")
            inner = K.solids_of(mk.Shape())
            if not inner:
                raise FeatureError("hollow failed (wall too thick?)")
            tool = K.Tool(inner[0], K.fresh_names(inner[0], ctx.fid, "inner"))
            ctx.apply(tool, "remove", [bid])


@feature("draft", "Draft", category="Modify", icon="draft", params=[
    P.ref("neutral", "Neutral plane", kinds=["plane", "face"], max=1),
    P.ref("faces", "Faces to draft", kinds=["face"]),
    P.angle("angle", "Draft angle", "3 deg"),
    P.boolean("flip", "Opposite direction", False),
], description="Taper faces about a neutral plane (for moulded or easier-to-print parts).")
def draft(ctx, p):
    neutral = ctx.plane_of(p.neutral[0])
    groups = defaultdict(list)
    for r in p.faces:
        groups[r.body.id].append(r.face)
    for bid, faces in groups.items():
        ctx.set_body(K.draft(ctx.body(bid), faces, neutral, -p.angle if p.flip else p.angle, ctx.fid))


def _current(body, r):
    """The face a reference pointed at, found again on the body as it is now (an earlier step may have rebuilt it)."""
    for f in body.faces():
        if f.IsSame(r.face):
            return f
    i = r.info
    best, bd = None, 1e18
    for f in body.faces():
        if body.face_name(f) != r.name:
            continue
        fi = face_info(f)
        if fi["type"] != i["type"]:
            continue
        d = float(np.linalg.norm(np.array(fi["centroid"]) - i["centroid"]))
        if d < bd:
            best, bd = f, d
    return best if best is not None else r.face


def _only_coplanar_neighbours(body, face):
    """True when every neighbour a flat face runs smoothly into is flat too (so it lies in the same plane)."""
    ef = body.edge_faces()
    for e in topo.edges(face):
        fs = ef.get(hash(e), [])
        if len(fs) == 2 and hash(fs[0]) != hash(fs[1]) and K.edge_convexity(body, e, ef) == "smooth":
            other = fs[1] if fs[0].IsSame(face) else fs[0]
            if face_info(other)["type"] != "plane":
                return False
    return True


def _legacy_push(ctx, body, r, distance):
    """Push a flat face by adding / removing a prism (right when its neighbours stand square to it)."""
    face = _current(body, r)
    n = np.array(face_info(face)["normal"])
    tool = K.prism([face], n * distance, ctx.fid)
    for f in tool.faces():                    # the moved face keeps its name so later features still find it
        if tool.names.get(hash(f)) == f"{ctx.fid}/end":
            tool.names[hash(f)] = r.name
    ctx.apply(tool, "add" if distance > 0 else "remove", [body.id], record=False)


@feature("move_face", "Move face", category="Modify", icon="moveface", params=[
    P.ref("faces", "Faces to move", kinds=["face"]),
    P.enum("mode", "Type", [("offset", "Offset"), ("translate", "Translate"), ("rotate", "Rotate")], "offset", style="tabs"),
    P.length("distance", "Distance (negative moves into the part)", "1 mm", show_if={"mode": ["offset", "translate"]}),
    P.ref("direction", "Direction", kinds=["edge", "skedge", "axis", "face", "plane"], max=1, show_if={"mode": "translate"}),
    P.ref("axis", "Axis", kinds=["edge", "skedge", "axis", "face"], max=1, show_if={"mode": "rotate"}),
    P.angle("angle", "Angle", "15 deg", show_if={"mode": "rotate"}),
], description="Direct editing, also on imported parts. Offset moves faces of any type along their normals (a flat face "
               "moves, a hole or boss changes radius). Translate / Rotate move a whole hole, pocket or boss: select all its faces.")
def move_face(ctx, p):
    groups = defaultdict(list)
    for r in p.faces:
        groups[r.body.id].append(r)
    if p.mode == "offset":
        r0 = p.faces[0]
        pn = K.face_sample(r0.face)
        if pn is not None:
            o = np.array(r0.info["centroid"]) if r0.info["type"] == "plane" else pn[0]
            ctx.info["handles"] = [{"param": "distance", "origin": o.tolist(), "dir": pn[1].tolist(), "min": -1e9}]
        if abs(p.distance) < 1e-9:
            return
        for bid, refs in groups.items():
            body = ctx.body(bid)
            try:
                ctx.set_body(K.offset_faces(body, [r.face for r in refs], p.distance, ctx.fid))
            except K.KernelError as e:
                flat = all(r.info["type"] == "plane" for r in refs)
                # a flat face that was split off a larger flat face (Split face) is pushed in or out as a prism
                split_off = flat and "smoothly" in str(e) and all(_only_coplanar_neighbours(body, _current(body, r)) for r in refs)
                if not split_off and ("smoothly" in str(e) or not flat):
                    raise FeatureError(str(e), "faces" if "smoothly" in str(e) else "distance") from e
                # flat faces: fall back to pushing a prism in or out, one face at a time
                try:
                    for r in refs:
                        _legacy_push(ctx, ctx.body(bid), r, p.distance)
                except K.KernelError:
                    raise FeatureError(str(e), "distance") from e
        return
    if p.mode == "translate":
        if not p.direction:
            raise FeatureError("select a direction to move along", "direction")
        d = ctx.direction_of(p.direction[0])
        T = T_translate(d * p.distance)
        ctx.info["handles"] = [{"param": "distance", "origin": list(p.faces[0].info["centroid"]), "dir": d.tolist(), "min": -1e9}]
        if abs(p.distance) < 1e-9:
            return
    else:
        if not p.axis:
            raise FeatureError("select an axis to turn about", "axis")
        T = T_rotate(ctx.axis_of(p.axis[0]), p.angle)
        if abs(p.angle) < 1e-9:
            return
    for bid, refs in groups.items():
        body = ctx.body(bid)
        try:
            healed, tool, op = K.face_feature_tool(body, [r.face for r in refs], ctx.fid)
        except K.KernelError as e:
            raise FeatureError(f"{e}. Translate / Rotate need all the faces of one hole, pocket or boss.", "faces") from e
        ctx.set_body(healed)
        ctx.apply(K.transform_tool(tool, T), op, [bid], record=False)
        after = ctx.bodies.get(bid)
        if after is None or not K.is_valid(after.shape):
            raise FeatureError("the moved faces do not fit the part there", "distance" if p.mode == "translate" else "angle")


def _delete_open(ctx, body, faces, cap):
    """Take faces off a body without healing: what is left is a surface (or, with cap, closed again by patches)."""
    from . import _surf as S
    gone = {hash(f) for f in faces}
    left = [f for f in body.faces() if hash(f) not in gone]
    if not left:
        ctx.remove_body(body.id)
        return
    was_free = {hash(e) for e in S.free_edges(body.shape)}
    comps = S.components(K.compound(left))
    comps.sort(key=lambda c: -sum(K.face_area(f) for f in c))
    first = True
    for comp in comps:
        shape = S.shell_of_faces(comp)
        names = {hash(f): body.names[hash(f)] for f in comp if hash(f) in body.names}
        if cap:
            opened = [e for e in S.free_edges(shape) if hash(e) not in was_free]
            parts = [(shape, names)]
            for w in (S.wires_of_edges(opened) if opened else []):
                try:
                    patch = S.fill_patch([(e, None, 0) for e in topo.edges(w)], ctx.fid, role="cap")
                except K.KernelError as e:
                    raise FeatureError(f"an opening left by these faces cannot be capped: {e}", "faces") from e
                parts.append((patch.shape, patch.names))
            sh, names, free = S.sew_named(parts, 1e-4, ctx.fid, "cap")
            solid = S.solid_from_closed(sh) if free == 0 else None
            if solid is None and body.kind == "solid":
                raise FeatureError("capping the openings does not close the part again", "faces")
            if solid is not None:
                shape = solid
                names = {hash(f): names[hash(f)] for f in topo.faces(solid) if hash(f) in names}
                K.name_new_faces(solid, names, f"{ctx.fid}/cap")
            else:
                shape = sh
        kind = K.shape_kind(shape)
        if first:
            from dataclasses import replace
            name = body.name
            if kind != body.kind and name.split(" ")[0] in ("Part", "Surface"):
                name = K._auto_name({k: v for k, v in ctx.bodies.items() if k != body.id}, kind)
            ctx.set_body(replace(body, shape=shape, names=names, kind=kind, name=name))
            first = False
        else:
            ctx.add_body(shape, names, name=K._auto_name(ctx.bodies, kind), kind=kind)


@feature("delete_face", "Delete face", category="Modify", icon="deleteface", params=[
    P.ref("faces", "Faces to delete", kinds=["face"]),
    P.enum("mode", "Then", [("heal", "Heal"), ("cap", "Cap"), ("open", "Leave open")], "heal", style="tabs"),
], description="Remove faces. Heal closes the part by extending the neighbours (takes out holes, pockets, bosses, "
               "fillets and chamfers, also on imported parts); Cap closes each opening with a patch; Leave open "
               "turns the part into a surface with the faces missing (and trims faces off a surface).")
def delete_face(ctx, p):
    groups = defaultdict(list)
    for r in p.faces:
        groups[r.body.id].append(r.face)
    for bid, faces in groups.items():
        body = ctx.body(bid)
        if p.mode != "heal" or body.kind != "solid":
            _delete_open(ctx, body, faces, p.mode == "cap")
            continue
        try:
            ctx.set_body(K.delete_faces(body, faces, ctx.fid))
        except K.KernelError as e:
            raise FeatureError(f"{e} (select every face of the hole, pocket or boss)", "faces") from e


def replace_faces(body, faces, target, fid, keep_name):
    """Make the given faces of a solid follow a target sheet instead: the faces are pushed out past the sheet
    (their neighbours extend with them) and the part is then cut back to it."""
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeHalfSpace
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
    from OCP.gp import gp_Pnt
    from ..geom import bbox, vertex_point
    samples = [s for s in (K.face_sample(f) for f in faces) if s is not None]
    if not samples:
        raise K.KernelError("the face to replace has no usable normal")
    pt, n = samples[0]
    bb = np.array(bbox(body.shape))
    size = float(np.linalg.norm(bb[1] - bb[0]))
    # how far beyond the faces the target reaches over them: the faces are pushed at least that far first
    far = 0.0
    for v in topo.vertices(target):
        q = np.array(vertex_point(v))
        if np.all(q > bb[0] - size) and np.all(q < bb[1] + size):
            far = max(far, max(float((q - s[0]) @ s[1]) for s in samples))
    for f, s in zip(faces, samples):
        starts = [s[0]] + [np.array(vertex_point(v)) for v in topo.vertices(f)]
        for o in starts:
            hits = K.ray_hits(target, o - s[1] * 1e-6, s[1], size * 4 + 100)
            if hits:
                far = max(far, hits[-1][0])
    work = body
    if far > 1e-9:
        work = K.offset_faces(body, faces, far * 1.05 + 0.01 * size + 0.1, fid)
    ref = pt + n * (max(far, 0.0) * 1.05 + 0.01 * size + 0.05)
    try:
        hs = BRepPrimAPI_MakeHalfSpace(TopoDS_face_or_shell(target), gp_Pnt(*ref)).Solid()
        cut = BRepAlgoAPI_Cut(work.shape, hs)
        cut.Build()
        ok = cut.IsDone()
    except K.KernelError:
        raise
    except Exception:  # noqa: BLE001
        ok = False
    if not ok:
        raise K.KernelError("the part could not be cut back to the target surface")
    res = cut.Shape()
    sols = K.solids_of(res)
    if len(sols) != 1 or not K.is_valid(sols[0]):
        raise K.KernelError("the target surface does not reach across the whole part where these faces are")
    if abs(K.volume(sols[0]) - K.volume(work.shape)) < 1e-9:
        raise K.KernelError("the target surface does not meet the part there")
    names = K.propagate(work.names, work.faces(), cut, sols[0])
    for f in topo.faces(sols[0]):
        if hash(f) not in names:
            names[hash(f)] = keep_name                    # the new face takes over the name of the one it replaces
    return work.with_shape(sols[0], names)


def TopoDS_face_or_shell(shape):
    """The single face or shell inside a shape (what a half-space is built on)."""
    from . import _surf as S
    fs = topo.faces(shape)
    if len(fs) == 1:
        return fs[0]
    sh = S.shells_of(shape)
    if len(sh) == 1:
        return sh[0]
    sewn, _ = S.sew(fs, 1e-6)
    sh = S.shells_of(sewn)
    if len(sh) != 1:
        raise K.KernelError("the target must be one connected surface")
    return sh[0]


@feature("replace_face", "Replace face", category="Modify", icon="replaceface", params=[
    P.ref("faces", "Faces to replace", kinds=["face"]),
    P.ref("target", "Surface, face or plane to replace them with", kinds=["face", "body", "plane"], max=1),
    P.length("offset", "Offset from the target", "0 mm"),
], description="Make faces of a part follow a surface, another face or a plane instead: the part is extended or "
               "trimmed up to it (a flat top becomes a curved one). The target must reach across the part.")
def replace_face(ctx, p):
    from . import _surf as S
    from ..engine import PlaneRef
    t = p.target[0]
    if isinstance(t, PlaneRef):
        target = S.big_plane_face(t.plane, ctx.model_size() * 4 + 100.0)
    elif isinstance(t, FaceRef):
        target = S.extended_surface_face(t.face)
    else:
        if t.body.kind != "surface":
            raise FeatureError("the target must be a surface, a face or a plane", "target")
        fs = t.body.faces()
        target = S.extended_surface_face(fs[0]) if len(fs) == 1 else t.body.shape
    groups = defaultdict(list)
    for r in p.faces:
        groups[r.body.id].append(r)
    for bid, refs in groups.items():
        body = ctx.body(bid)
        if body.kind != "solid":
            raise FeatureError("Replace face works on the faces of a solid part", "faces")
        tgt = target
        if abs(p.offset) > 1e-9:
            # positive offset leaves the new face proud of the target (further out of the part)
            pn = K.face_sample(refs[0].face)
            try:
                a = S.offset_sheet(topo.faces(target), p.offset, ctx.fid).shape
                b = S.offset_sheet(topo.faces(target), -p.offset, ctx.fid).shape
            except K.KernelError as e:
                raise FeatureError(str(e), "offset") from e
            if pn is not None:
                da = [h[0] for h in K.ray_hits(a, pn[0] - pn[1] * 1e4, pn[1], 2e4)]
                db = [h[0] for h in K.ray_hits(b, pn[0] - pn[1] * 1e4, pn[1], 2e4)]
                tgt = a if (da and db and da[-1] > db[-1]) or (da and not db) else b
                if p.offset < 0:
                    tgt = b if tgt is a else a
            else:
                tgt = a
        try:
            ctx.set_body(replace_faces(body, [r.face for r in refs], tgt, ctx.fid, refs[0].name))
        except K.KernelError as e:
            raise FeatureError(str(e), "target") from e


@feature("thicken", "Thicken", category="Solid", icon="thicken", params=[
    P.op(default="new"),
    P.ref("faces", "Faces or surfaces to thicken", kinds=["face", "body"]),
    P.length("thickness", "Thickness", "2 mm", min="0.001 mm"),
    P.enum("side", "Direction", [("out", "Outward"), ("in", "Inward"), ("both", "Both (centred)")], "out", style="tabs"),
    P.scope(show_if={"op": ["add", "remove", "intersect"]}),
], description="Make a solid skin of a given thickness over faces of a part or over a surface: a cover, a gasket, a "
               "liner, a pad that follows the surface, or the wall of a surfaced shape. Neighbouring faces are "
               "thickened as one piece.")
def thicken(ctx, p):
    from .surface import faces_of_refs
    groups = faces_of_refs(p.faces)
    pn = K.face_sample(next(iter(groups.values()))[0])
    if pn is not None and p.side != "both":
        ctx.info["handles"] = [{"param": "thickness", "origin": pn[0].tolist(), "dir": (pn[1] * (1 if p.side == "out" else -1)).tolist()}]
    for bid, faces in groups.items():
        try:
            if p.side == "both":
                tool = K.fuse_tools([K.thicken_faces(faces, p.thickness / 2, ctx.fid), K.thicken_faces(faces, -p.thickness / 2, ctx.fid)], ctx.fid)
            else:
                tool = K.thicken_faces(faces, p.thickness if p.side == "out" else -p.thickness, ctx.fid)
        except K.KernelError as e:
            raise FeatureError(str(e), "thickness") from e
        ctx.apply(tool, p.op, p.scope or None)
