"""Sheet metal: model, flange, hem, tab, bend, corner, rip and the flat pattern.  See docs/sheetmetal.md.

A sheet-metal part is an ordinary solid whose body carries a record in ``tags["sheetmetal"]`` (thickness, bend
radius, bend rule, reliefs, which face is the base wall).  The features here build the folded solid with
``ctx.apply`` (so face names persist and feature patterns / mirror repeat them) and keep that record; the flat
pattern is unfolded from the solid itself by ``anvil.sheetmetal.unfold``, which is why holes, cut-outs and
corner breaks made by any other feature appear in it.
"""
import math
import os
from dataclasses import replace

import numpy as np

from .. import kernel as K
from .. import topo
from . import _profile
from ..engine import FaceRef, EdgeRef, SketchRef, VertexRef, SkPointRef
from ..feature import feature, P, FeatureError
from ..geom import Axis, T_rotate, T_translate, apply_T, apply_R, unit, bbox, transform_shape
from ..sheetmetal import model as SM, bend as B, occ as O, unfold as U

CAT = "Sheet metal"


def _icons_merged():
    """The sheet-metal icons exist once web/js/icons.js imports icons_sheetmetal.js; until then the features
    borrow existing icons."""
    try:
        here = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        with open(os.path.join(here, "web", "js", "icons.js"), encoding="utf-8") as f:
            return "icons_sheetmetal" in f.read()
    except OSError:
        return False


_MERGED = _icons_merged()


def _ico(own, borrowed):
    return own if _MERGED else borrowed


RULES = [("k", "K-factor"), ("allowance", "Bend allowance"), ("deduction", "Bend deduction")]
CORNERS = [("rect", "Rectangle"), ("round", "Round"), ("none", "None")]
RELIEFS = [("rect", "Rectangle"), ("obround", "Obround"), ("tear", "Tear")]


# --------------------------------------------------------------------------- small helpers
def _model_of(body, param=None):
    m = SM.get(body)
    if m is None:
        raise FeatureError(f"{body.name or 'that part'} is not a sheet-metal part: start with Sheet metal model "
                           "(Convert turns an existing thin part into one)", param)
    return m


def _sm_bodies(ctx):
    return [b for b in ctx.bodies.values() if b.kind == "solid" and SM.get(b) is not None]


def _seed_for(body, face, origin=None, x=None):
    n, _ = O.plane_of_face(face)
    sd = {"name": body.face_name(face), "p": [round(float(v), 6) for v in O.centroid(face)], "n": [round(float(v), 9) for v in n]}
    if x is not None:
        sd["x"] = [round(float(v), 9) for v in x]
        sd["o"] = [round(float(v), 6) for v in origin]
    return sd


def _check_rule(p, t):
    if p.rule == "k" and not (0.0 <= p.k <= 1.0):
        raise FeatureError("the K-factor lies between 0 and 1 (0.5 = the middle of the sheet)", "k")
    if p.rule == "allowance" and p.ba <= 0:
        raise FeatureError("the bend allowance must be positive", "ba")


def _new_model(p, t, fid):
    _check_rule(p, t)
    return SM.new(t, p.radius, p.rule, p.k, p.ba, p.bd, p.gap, p.corner, p.relief, p.relief_w, p.relief_d, by=fid)


def _one_body_after(ctx, before: set, bid: str, what: str, param=None):
    new = [b for b in ctx.bodies if b not in before]
    if new:
        for b in new:
            ctx.remove_body(b)
        raise FeatureError(f"{what} does not join the wall it belongs to", param)
    if bid not in ctx.bodies:
        raise FeatureError(f"{what} removed the whole part", param)


def _apply_many(ctx, bid, tools, op, what, param=None):
    """Add or remove several tools on one part in a single boolean (ctx.apply would run one per tool).  The tools
    are recorded one by one, so a feature pattern or mirror repeats them."""
    if not tools:
        return
    body = ctx.body(bid)
    try:
        bop = K._bool("fuse" if op == "add" else "cut", [body.shape], [t.shape for t in tools])
    except K.KernelError as e:
        raise FeatureError(f"could not build {what}: {e}", param) from e
    res = bop.Shape()
    names_in, in_faces = dict(body.names), list(body.faces())
    for t in tools:
        names_in.update(t.names)
        in_faces += t.faces()
    names = K.propagate(names_in, in_faces, bop, res)
    if op == "add":
        res, names = K.unify(res, names)
    sols = K.solids_of(res)
    if not sols:
        raise FeatureError(f"{what} removed the whole part", param)
    if len(sols) > 1:
        raise FeatureError(f"{what} does not join the wall it belongs to" if op == "add" else f"{what} would cut the part in two", param)
    ctx.set_body(body.with_shape(sols[0], K._names_for(sols[0], names, ctx.fid)))
    for t in tools:
        ctx.state.tools.setdefault(ctx.fid, []).append((op, t, [bid]))


MODEL_PARAMS = [
    P.length("radius", "Bend radius (inside)", "2 mm", min="0.01 mm"),
    P.group("Bend rule", [
        P.enum("rule", "Flat length from", RULES, "k", style="tabs"),
        P.number("k", "K-factor", 0.45, show_if={"rule": "k"},
                 help="Where the layer that keeps its length lies in the thickness, from the inside face (0.5 = the middle)."),
        P.length("ba", "Bend allowance", "4 mm", show_if={"rule": "allowance"},
                 help="Flat width of one bend. It is used for every bend, so it suits parts whose bends all have the same angle."),
        P.length("bd", "Bend deduction", "3 mm", show_if={"rule": "deduction"},
                 help="How much shorter the flat is than the two outside lengths added together, per bend."),
    ]),
    P.group("Gap and reliefs", [
        P.length("gap", "Minimal gap", "0.1 mm", min="0 mm", help="Left between walls that meet without a bend (mitred flange ends, rips)."),
        P.enum("corner", "Corner relief", CORNERS, "rect", help="Cut where two bends meet at a corner of a wall."),
        P.enum("relief", "Bend relief", RELIEFS, "rect", help="Cut beside a bend that ends inside a wall."),
        P.number("relief_w", "Relief width (x thickness)", 1.5, min=0.01),
        P.number("relief_d", "Relief depth past the bend (x thickness)", 0.5, min=0.0),
    ], collapsed=True),
]


# =========================================================================== sheet metal model
@feature("sheet_metal", "Sheet metal model", category=CAT, icon=_ico("sheet_metal", "shell"), params=[
    P.enum("mode", "Start from", [("flat", "Flat wall"), ("extrude", "Extrude"), ("convert", "Convert")], "flat", style="tabs"),
    P.ref("profile", "Sketch regions or flat faces (the outline of the wall)", kinds=["sketch", "region", "face"], show_if={"mode": "flat"}),
    P.ref("curves", "Sketch lines and arcs (the walls seen from the side)", kinds=["sketch", "skedge"], show_if={"mode": "extrude"}),
    P.ref("face", "A flat face of the thin part (it becomes the base wall)", kinds=["face"], max=1, show_if={"mode": "convert"}),
    P.ref("bend_edges", "Sharp edges to turn into bends (optional)", kinds=["edge"], optional=True, show_if={"mode": "convert"},
          help="Pick the sharp edge where two walls meet, inside or outside: it is rounded with the bend radius, and "
               "its partner on the other side of the sheet with the radius plus the thickness."),
    P.boolean("measure", "Measure the thickness", True, show_if={"mode": "convert"}),
    P.length("thickness", "Thickness", "2 mm", min="0.01 mm", show_if=[{"mode": ["flat", "extrude"]}, {"mode": "convert", "measure": False}]),
    P.boolean("flip", "Opposite direction", False, show_if={"mode": ["flat", "extrude"]},
              help="Flat wall: the side of the sketch plane the sheet is on. Extrude: the side of the sketch curves."),
    P.length("depth", "Depth", "50 mm", min="0.01 mm", show_if={"mode": "extrude"}),
    P.enum("depth_dir", "Direction", [("one", "One way"), ("sym", "Symmetric"), ("back", "Other way")], "one", style="tabs",
           show_if={"mode": "extrude"}),
    *MODEL_PARAMS,
], description="Start a sheet-metal part: a flat wall from a sketch outline, walls with bends from open sketch lines "
               "(Extrude), or an existing thin part (Convert). Sets the thickness, bend radius and bend rule that "
               "flanges, hems and the flat pattern use.")
def sheet_metal(ctx, p):
    fid = ctx.fid
    if p.mode == "flat":
        faces, plane, sk_edges = ctx.profile_faces(p.profile)
        t = p.thickness
        n = plane.normal * (-1.0 if p.flip else 1.0)
        c = sum(np.array(O.centroid(f)) * O.area(f) for f in faces) / max(sum(O.area(f) for f in faces), 1e-12)
        ctx.info["handles"] = [{"param": "thickness", "origin": c.tolist(), "dir": n.tolist()}]
        model = _new_model(p, t, fid)
        tool = K.prism(faces, n * t, fid, sk_edges)
        made = ctx.apply(tool, "new")
        for bid in made:
            body = ctx.body(bid)
            seed = None
            for f in body.faces():
                if body.face_name(f) in (f"{fid}/start", f"{fid}/end"):
                    pn = O.plane_of_face(f)
                    if pn is not None and float(pn[0] @ plane.normal) < -0.5:
                        seed = f
            if seed is None:
                raise FeatureError("could not find the base wall of the new part")
            pn = O.plane_of_face(seed)
            origin = plane.origin - float((plane.origin - pn[1]) @ pn[0]) * pn[0]
            ctx.set_body(SM.attach(body, {**model, "seed": _seed_for(body, seed, origin, plane.x)}))
        ctx.info["sheetmetal"] = SM.describe(model)
        return
    if p.mode == "extrude":
        _extrude_walls(ctx, p)
        return
    _convert(ctx, p)


def _round_chain(chain, r, t, left: bool):
    """Sharp corners between lines become bends: an arc of radius r where the sketch curve is the inside of the
    bend, r + t where it is the outside."""
    segs = [replace(s) for s in chain.segs]
    for s in segs:
        if s.kind == "curve":
            raise FeatureError("sheet-metal walls come from lines and arcs: this sketch has a spline or an ellipse", "curves")
    out_arcs = {}
    for i in range(len(segs) - 1):
        a, b = segs[i], segs[i + 1]
        ta, tb = a.tangent(True), b.tangent(False)
        ang = math.atan2(float(ta[0] * tb[1] - ta[1] * tb[0]), float(ta @ tb))
        if abs(ang) < 1e-7:
            continue
        if a.kind != "line" or b.kind != "line":
            raise FeatureError("an arc meets its neighbour at a sharp corner: make them tangent, or use lines only "
                               "(corners between lines are rounded with the bend radius)", "curves")
        if abs(abs(ang) - math.pi) < 1e-6:
            raise FeatureError("two sketch lines fold back on each other", "curves")
        rp = r + t if ((ang > 0) == left) else r
        d = rp * math.tan(abs(ang) / 2)
        corner = a.p1.copy()
        pa, pb = corner - ta * d, corner + tb * d
        if float((pa - a.p0) @ ta) < 1e-6 or float((b.p1 - pb) @ tb) < 1e-6:
            raise FeatureError("the bend radius is too large for the shortest sketch line", "radius")
        centre = pa + np.array([-ta[1], ta[0]]) * rp * (1.0 if ang > 0 else -1.0)
        segs[i] = replace(a, p1=pa)
        segs[i + 1] = replace(b, p0=pb)
        out_arcs[i] = _profile.Seg("arc", f"{a.name}_{b.name}", pa, pb, centre, rp, ang)
    res = []
    for i, s in enumerate(segs):
        res.append(s)
        if i in out_arcs:
            res.append(out_arcs[i])
    return _profile.Chain(res, False)


def _extrude_walls(ctx, p):
    fid = ctx.fid
    edges, plane = {}, None
    for r in p.curves:
        if isinstance(r, SketchRef):
            if not r.sketch.edges:
                raise FeatureError("the sketch has no curves", "curves")
            edges.update({f"{k}": e for k, e in r.sketch.edges.items()})
            pl = r.sketch.plane
        else:
            edges[r.eid] = r.edge
            pl = r.sketch.plane
        if plane is not None and (abs(float(pl.normal @ plane.normal)) < 1 - 1e-9 or abs(float((pl.origin - plane.origin) @ plane.normal)) > 1e-6):
            raise FeatureError("the curves must be in one sketch plane", "curves")
        plane = plane or pl
    t = p.thickness
    model = _new_model(p, t, fid)
    chains = _profile.chains_from_edges(edges, plane)
    if any(ch.closed for ch in chains):
        raise FeatureError("the profile must be open: a closed tube cannot be unfolded (leave a gap where the seam goes)", "curves")
    left = not p.flip
    rounded = [_round_chain(ch, p.radius, t, left) for ch in chains]
    faces, named = _profile.thin_faces(rounded, plane, t if left else 0.0, 0.0 if left else t)
    n = plane.normal
    c = np.array(O.centroid(faces[0]))
    if p.depth_dir == "sym":
        tool = K.prism(faces, n * p.depth / 2, fid, named, both=-n * p.depth / 2)
        ctx.info["handles"] = [{"param": "depth", "origin": c.tolist(), "dir": n.tolist(), "scale": 0.5}]
    else:
        d = n * (-1.0 if p.depth_dir == "back" else 1.0)
        tool = K.prism(faces, d * p.depth, fid, named)
        ctx.info["handles"] = [{"param": "depth", "origin": c.tolist(), "dir": d.tolist()}]
    made = ctx.apply(tool, "new")
    suffix = ".L" if left else ".R"
    for bid, ch in zip(made, rounded):
        body = ctx.body(bid)
        lines = sorted([s for s in ch.segs if s.kind == "line"], key=lambda s: -s.length())
        seed = None
        for s in lines or ch.segs:
            cands = [f for f in body.faces() if body.face_name(f) in (f"{fid}/side/{s.name}", f"{fid}/side/{s.name}{suffix}")
                     and O.plane_of_face(f) is not None]
            if cands:
                # the lower skin, so that the flat is seen from above; a tie goes to the skin on the sketch curve
                cands.sort(key=lambda f: (round(float(O.plane_of_face(f)[0][2]), 6), body.face_name(f).endswith(suffix)))
                seed = cands[0]
                break
        if seed is None:
            raise FeatureError("the profile needs at least one straight line (the base wall)", "curves")
        ctx.set_body(SM.attach(body, {**model, "seed": _seed_for(body, seed)}))
    ctx.info["sheetmetal"] = SM.describe(model)


def _sharp_to_bends(ctx, body, refs, t, r):
    """Round each picked sharp edge and its partner on the other skin of the sheet: r inside, r + t outside."""
    ef = body.edge_faces()

    def rec(e):
        ln = U._line(e)
        fs = ef.get(hash(e), [])
        if ln is None or len(fs) != 2:
            return None
        pn = [O.plane_of_face(f) for f in fs]
        if pn[0] is None or pn[1] is None:
            return None
        cv = K.edge_convexity(body, e, ef)
        if cv not in ("convex", "concave"):
            return None
        return {"e": e, "p": (ln[0] + ln[1]) / 2, "d": unit(ln[1] - ln[0]), "n": [pn[0][0], pn[1][0]], "cv": cv}
    recs = [x for x in (rec(e) for e in body.edges()) if x is not None]
    inside, outside = {}, {}
    for ref in refs:
        a = rec(ref.edge)
        if a is None:
            raise FeatureError("a bend edge must be a straight, sharp edge between two flat walls", "bend_edges")
        best = None
        for b in recs:
            if b["cv"] == a["cv"] or abs(abs(float(b["d"] @ a["d"])) - 1) > 1e-7:
                continue
            opp = lambda i, j: float(b["n"][i] @ a["n"][j]) < -1 + 1e-6  # noqa: E731
            if not ((opp(0, 0) and opp(1, 1)) or (opp(0, 1) and opp(1, 0))):
                continue
            w = b["p"] - a["p"]
            dist = float(np.linalg.norm(w - (w @ a["d"]) * a["d"]))
            if dist <= 4 * t and (best is None or dist < best[0]):
                best = (dist, b)
        if best is None:
            raise FeatureError(f"a bend edge has no matching edge on the other side of the sheet ({t:g} mm thick)", "bend_edges")
        for x in (a, best[1]):
            (inside if x["cv"] == "concave" else outside)[hash(x["e"])] = x
    try:
        out = K.fillet(body, [x["e"] for x in inside.values()], r, ctx.fid)
        again = []
        for x in outside.values():          # the same edges on the new shape
            cands = [(float(np.linalg.norm((ln[0] + ln[1]) / 2 - x["p"])), e) for e in out.edges()
                     for ln in [U._line(e)] if ln is not None and abs(abs(float(unit(ln[1] - ln[0]) @ x["d"])) - 1) < 1e-7]
            if not cands or min(cands, key=lambda c: c[0])[0] > 1e-6:
                raise FeatureError("could not find the outside edge of a bend after rounding its inside", "bend_edges")
            again.append(min(cands, key=lambda c: c[0])[1])
        return K.fillet(out, again, r + t, ctx.fid)
    except K.KernelError as e:
        raise FeatureError(f"could not round a bend edge: {e} (bend radius too large for the walls?)", "radius") from e


def _convert(ctx, p):
    fr = p.face[0]
    body = ctx.body(fr.body.id)
    pn = O.plane_of_face(fr.face)
    if pn is None:
        raise FeatureError("pick a flat face of the part", "face")
    if body.kind != "solid":
        raise FeatureError("only solid parts can be converted", "face")
    n = pn[0]
    if p.measure:
        pt, _ = K.face_sample(fr.face)
        hits = [h for h in K.ray_hits(body.shape, np.array(pt) - n * 1e-6, -n) if h[0] > 1e-5]
        if not hits:
            raise FeatureError("could not measure the thickness behind that face: type it in", "measure")
        t = float(hits[0][0]) + 1e-6
        t = round(t, 6)
    else:
        t = p.thickness
    seed_face = fr.face
    if p.bend_edges:
        name, c0 = body.face_name(fr.face), np.array(O.centroid(fr.face))
        body = _sharp_to_bends(ctx, body, [e for e in p.bend_edges if e.body.id == body.id], t, p.radius)
        cands = [f for f in body.faces() if O.plane_of_face(f) is not None and float(O.plane_of_face(f)[0] @ n) > 1 - 1e-7
                 and abs(float((O.plane_of_face(f)[1] - pn[1]) @ n)) < 1e-6]
        named = [f for f in cands if body.face_name(f) == name] or cands
        if not named:
            raise FeatureError("the base face disappeared when the bends were rounded", "bend_edges")
        seed_face = min(named, key=lambda f: float(np.linalg.norm(np.array(O.centroid(f)) - c0)))
    model = {**_new_model(p, t, ctx.fid), "seed": _seed_for(body, seed_face)}
    new = SM.attach(body, model)
    try:
        flat = U.unfold_body(new)
    except U.UnfoldError as e:
        raise FeatureError(str(e), "face") from e
    # the far side of the picked face must be a parallel face one thickness away
    if O.skin_under(body, np.array(O.centroid(seed_face)) - n * t, -n, t, 1e-4) is None and not any(
            O.plane_of_face(f) is not None and float(O.plane_of_face(f)[0] @ n) < -1 + 1e-7
            and abs(float((O.plane_of_face(f)[1] - pn[1]) @ n) + t) < 1e-4 for f in body.faces()):
        raise FeatureError(f"there is no face parallel to this one at {t:g} mm behind it: is this a thin part of even thickness?",
                           "thickness" if not p.measure else "face")
    ctx.set_body(new)
    ctx.info["sheetmetal"] = {**SM.describe(model), "walls": flat.walls, "bends": len(flat.bends)}
    if flat.overlap > 1e-6:
        ctx.warn("the flat pattern of this part overlaps itself")


# =========================================================================== flange
def _relief_tools(model, kind, pa, w, e, ni, t, ua, ub, depth, prefix):
    """Cut beside the end of a bend: the strip u = ua..ub (along the edge), from the edge to `depth` into the wall."""
    d0 = -min(0.02, t / 20)
    z0, z1 = min(0.02, t / 20), -(t + min(0.02, t / 20))

    def at(u, d, z):
        return pa + u * w - d * e + z * ni
    tools = [O.prism_tool([at(ua, d0, z0), at(ub, d0, z0), at(ub, depth, z0), at(ua, depth, z0)], ni * (z1 - z0), prefix,
                          ["open", "a", "end", "b"], "top", "bot")]
    if kind == "obround":
        rr = abs(ub - ua) / 2
        cyl = K.cylinder_tool(Axis(at((ua + ub) / 2, depth, z0), -ni), rr, z0 - z1, prefix.split("/")[0], "relief")
        tools.append(K.Tool(cyl.shape, {h: f"{prefix}/round" for h in cyl.names}))
    return tools


def _edge_of_side_face(ctx, ref, param):
    """A flange picked by the thin side face of a wall: use that face's edge on the upper skin (Opposite direction
    gives the other one)."""
    body = ctx.body(ref.body.id)
    t = _model_of(body, param)["t"]
    best = None
    for e in topo.edges(ref.face):
        site = O.edge_site(body, e, t)
        if site is None or not site["side"].IsSame(ref.face):
            continue
        key = (round(float(site["n"][2]), 6), round(float(site["n"][1]), 6), round(float(site["n"][0]), 6))
        if best is None or key > best[0]:
            best = (key, e)
    if best is None:
        raise FeatureError("that face is not the side (thickness) face of a sheet-metal wall: pick an edge along the "
                           "side of a wall, or its side face", param)
    return EdgeRef(body, best[1])


def build_flanges(ctx, edges, param, *, theta, radius, position, length, flip=False, extent="full", off0=0.0, off1=0.0,
                  width=0.0, miter=True, k=None, handle=None, role="w"):
    """Add a bend and a wall on each edge.  `length(site) -> H`, the flat length of the wall past the bend, where
    site has Q (start of the wall's inside face at u = 0), y (the direction the wall runs), and the setbacks."""
    fid = ctx.fid
    by_body = {}
    for r in edges:
        if isinstance(r, FaceRef):
            r = _edge_of_side_face(ctx, r, param)
        by_body.setdefault(r.body.id, []).append(r)
    handles, info = [], []
    n_all = 0
    for bid, refs in by_body.items():
        body = ctx.body(bid)
        model = _model_of(body, param)
        t, gap = model["t"], model.get("gap", 0.0)
        r_in = radius if radius is not None else model["r"]
        if theta > math.pi * 1.5 + 1e-9:
            raise FeatureError("a bend cannot turn through more than 270 degrees", "angle")
        tau = B.setback_factor(theta)
        trim = {"bend_outside": 0.0, "material_outside": r_in * tau, "material_inside": (r_in + t) * tau}[position]
        fl = []
        seen = set()
        for r in refs:
            if hash(r.edge) in seen:
                continue
            seen.add(hash(r.edge))
            site = O.edge_site(body, r.edge, t)
            if site is None:
                raise FeatureError("one of the edges is not a straight edge along the side of a sheet-metal wall "
                                   f"(thickness {t:g} mm)", param)
            nS, e = unit(site["n"]), unit(site["e"])
            ni = -nS if flip else nS
            shift = -t * nS if flip else np.zeros(3)
            w = unit(np.cross(e, ni))
            pa, pb = site["p0"] + shift, site["p1"] + shift
            if float((pb - pa) @ w) < 0:
                pa, pb = pb, pa
            Le = float(np.linalg.norm(pb - pa))
            if extent == "offsets":
                u0, u1 = off0, Le - off1
            elif extent == "width":
                u0, u1 = (Le - width) / 2, (Le + width) / 2
            else:
                u0, u1 = 0.0, Le
            if u0 < -1e-9 or u1 > Le + 1e-9 or u1 - u0 < 1e-6:
                raise FeatureError(f"the flange does not fit on its edge ({Le:.4g} mm long)", "width" if extent == "width" else "off0")
            u0, u1 = max(u0, 0.0), min(u1, Le)
            radial0 = -ni
            c0 = pa - trim * e + r_in * ni
            rad = radial0 * math.cos(theta) + e * math.sin(theta)
            y = e * math.cos(theta) - radial0 * math.sin(theta)
            Q = c0 + r_in * rad
            f = dict(pa=pa, pb=pb, Le=Le, u0=u0, u1=u1, w=w, e=e, ni=ni, c0=c0, radial0=radial0, rad=rad, y=y, Q=Q,
                     mit0=None, mit1=None, cut0=0.0, cut1=0.0)
            f["H"] = length(dict(f, r=r_in, t=t, theta=theta, tau=tau))
            if handle is not None and not handles:
                mid = Q + (u0 + u1) / 2 * w + rad * (t / 2)
                handles.append({"param": handle[0], "origin": (mid - handle[1](dict(f, r=r_in, t=t, theta=theta, tau=tau)) * y).tolist(),
                                "dir": y.tolist()})
            fl.append(f)
        ctx.info["handles"] = handles
        for f in fl:
            if f["H"] < -1e-9:
                raise FeatureError("the flange is shorter than its own bend: make it longer, or measure the length from the bend",
                                   handle[0] if handle else param)
        # neighbours that share a corner are mitred against the bisector of the corner
        cuts = []
        tolv = 1e-6 * max(1.0, max(f["Le"] for f in fl))
        if miter:
            for i in range(len(fl)):
                for j in range(i + 1, len(fl)):
                    a, b = fl[i], fl[j]
                    if float(a["ni"] @ b["ni"]) < 1 - 1e-9 or abs(float((b["pa"] - a["pa"]) @ a["ni"])) > 1e-6:
                        continue
                    for ea, Va in (("mit0", a["pa"]), ("mit1", a["pb"])):
                        for eb, Vb in (("mit0", b["pa"]), ("mit1", b["pb"])):
                            if np.linalg.norm(Va - Vb) > max(tolv, 1e-6):
                                continue
                            if (ea == "mit0" and a["u0"] > 1e-9) or (ea == "mit1" and a["u1"] < a["Le"] - 1e-9) or \
                                    (eb == "mit0" and b["u0"] > 1e-9) or (eb == "mit1" and b["u1"] < b["Le"] - 1e-9):
                                continue
                            bis = a["e"] + b["e"]
                            if np.linalg.norm(bis) < 1e-9:
                                continue
                            m = unit(np.cross(a["ni"], unit(bis)))
                            for g, V in ((a, Va), (b, Vb)):
                                mid = (g["pa"] + g["pb"]) / 2
                                s = float((mid - V) @ m)
                                if abs(s) > 1e-9:
                                    g[ea if g is a else eb] = (V, m if s > 0 else -m)
                            # corner relief where the two bends meet (convex corners only)
                            convex = float(((a["pa"] + a["pb"]) / 2 - Va) @ b["e"]) < -1e-9
                            den = 1.0 + float(a["e"] @ b["e"])
                            if convex and model.get("corner", "rect") != "none" and den > 1e-6:
                                s = SM.relief_width(model)
                                Vp = Va - trim * (a["e"] + b["e"]) / den
                                cuts.append((model["corner"], Vp, a["w"], a["e"], a["ni"], s))
                                for g, end in ((a, ea), (b, eb)):
                                    uV = float((Vp - g["pa"]) @ g["w"])
                                    if end == "mit0":
                                        g["cut0"] = max(g["cut0"], uV + s / 2)
                                    else:
                                        g["cut1"] = max(g["cut1"], g["Le"] - (uV - s / 2))
        before = set(ctx.bodies)
        removes, adds = [], []
        for k_i, f in enumerate(fl):
            idx = n_all + k_i
            w, e, ni, c0, radial0, rad, y, Q, H = f["w"], f["e"], f["ni"], f["c0"], f["radial0"], f["rad"], f["y"], f["Q"], f["H"]
            u0, u1 = f["u0"], f["u1"]
            phis = np.linspace(0.0, theta, 13)

            def limit(mit, pts):
                V, m = mit
                den = float(m @ w)
                if abs(den) < 1e-9:
                    return None, den
                return [(gap / 2 - float(m @ (X - V))) / den for X in pts], den
            ub0, ub1 = u0, u1
            w0 = [u0, u0]          # the wall's end at v = 0 and v = H
            w1 = [u1, u1]
            BA = theta * SM.rho(model, r_in, theta, k)
            T0 = f["pa"] - trim * e                     # the bend's tangent line at u = 0, in the wall's plane
            for end, mit in (("0", f["mit0"]), ("1", f["mit1"])):
                if mit is None:
                    continue
                # folded: stay on this flange's side of the corner's bisector plane;  flat: the same, for the
                # unfolded flange (what keeps two flanges of an inside corner from needing the same sheet)
                bpts = [c0 + rho * (radial0 * math.cos(a) + e * math.sin(a)) for a in phis for rho in (r_in, r_in + t)]
                bpts += [T0 + s_ * e for s_ in (0.0, BA)]
                lim, den = limit(mit, bpts)
                if lim is None:
                    continue
                lo = den > 0            # this plane bounds u from below
                if lo:
                    ub0 = max(ub0, max(lim))
                else:
                    ub1 = min(ub1, min(lim))
                for vi, v in enumerate((0.0, H)):
                    lw, _ = limit(mit, [Q + v * y + om * rad for om in (0.0, t)] + [T0 + (BA + v) * e])
                    if lo:
                        w0[vi] = max(lw)
                    else:
                        w1[vi] = min(lw)
            ub0 = max(ub0, f["cut0"])
            ub1 = min(ub1, f["Le"] - f["cut1"])
            if ub1 - ub0 < 1e-6 or min(w1[0] - w0[0], w1[1] - w0[1]) < 1e-6:
                raise FeatureError("a flange is too narrow to survive its mitred ends (shorten it or turn Mitre off)", param)
            pa = f["pa"]
            if trim > 1e-9:
                # the wall is cut back to where the bend starts, with a relief beside each end that stops inside the edge
                d0 = -min(0.02, t / 20)
                z0, z1 = min(0.02, t / 20), -(t + min(0.02, t / 20))

                def at(u, d, z):
                    return pa + u * w - d * e + z * ni
                removes.append(O.prism_tool([at(u0, d0, z0), at(u1, d0, z0), at(u1, trim, z0), at(u0, trim, z0)], ni * (z1 - z0),
                                            f"{fid}/n{idx}", ["open", "s1", "root", "s0"], "top", "bot"))
                rk = model.get("relief", "rect")
                rw = SM.relief_width(model) if rk != "tear" else max(gap, 0.01)
                rd = SM.relief_depth(model) if rk != "tear" else 0.0
                if u0 > 1e-9 and f["mit0"] is None:
                    removes += _relief_tools(model, rk, pa, w, e, ni, t, max(u0 - rw, 0.0), u0, trim + rd, f"{fid}/r{idx}a")
                if u1 < f["Le"] - 1e-9 and f["mit1"] is None:
                    removes += _relief_tools(model, rk, pa, w, e, ni, t, u1, min(u1 + rw, f["Le"]), trim + rd, f"{fid}/r{idx}b")
            if theta > 1e-9:
                adds.append(O.bend_tool(c0, w, radial0, r_in, r_in + t, ub0, ub1, theta, f"{fid}/b{idx}"))
            if H > 1e-9:
                adds.append(O.prism_tool([Q + w0[0] * w, Q + w1[0] * w, Q + w1[1] * w + H * y, Q + w0[1] * w + H * y], rad * t,
                                         f"{fid}/{role}{idx}", ["root", "s1", "tip", "s0"]))
            if k is not None:
                model = SM.with_bend(model, {"id": f"{fid}/b{idx}", "o": [round(float(x), 6) for x in c0],
                                             "d": [round(float(x), 9) for x in w], "k": float(k)})
            rho = BA / theta if theta > 1e-12 else r_in
            info.append({"edge": idx, "angle": round(math.degrees(theta), 6), "radius": round(r_in, 6), "allowance": round(theta * rho, 6),
                         "k_factor": round((rho - r_in) / t, 6), "wall": round(H, 6), "setback": round(trim, 6),
                         "width": round(ub1 - ub0, 6)})
        for kind, Vp, w, e, ni, s in cuts:
            z0, z1 = min(0.02, t / 20), -(t + min(0.02, t / 20))
            if kind == "round":
                cyl = K.cylinder_tool(Axis(Vp + z0 * ni, -ni), s / 2, z0 - z1, fid, "corner")
                removes.append(cyl)
            else:
                pts = [Vp + a * w * s / 2 + b * e * s / 2 + z0 * ni for a, b in ((-1, -1), (1, -1), (1, 1), (-1, 1))]
                removes.append(O.prism_tool(pts, ni * (z1 - z0), f"{fid}/c{len(removes)}", ["a", "b", "c", "d"], "top", "bot"))
        _apply_many(ctx, bid, removes, "remove", "the flange", param)
        v0 = K.volume(ctx.body(bid).shape)
        _apply_many(ctx, bid, adds, "add", "the flange", param)
        lost = v0 + sum(K.volume(a_.shape) for a_ in adds) - K.volume(ctx.body(bid).shape)
        if lost > 1e-6 * max(v0, 1.0):
            ctx.warn(f"a flange runs into the part or into another flange ({lost:.3g} mm³ overlap): shorten it, or make "
                     "neighbouring flanges in one Flange feature so that they are mitred")
        _one_body_after(ctx, before, bid, "the flange", param)
        ctx.set_body(SM.attach(ctx.body(bid), model))
        n_all += len(fl)
    ctx.info["flanges"] = info
    return info


POSITIONS = [("material_inside", "Material inside"), ("material_outside", "Material outside"), ("bend_outside", "Bend outside")]


@feature("sm_flange", "Flange", category=CAT, icon=_ico("sm_flange", "extrude"), params=[
    P.ref("edges", "Edges (or side faces) of a sheet-metal wall", kinds=["edge", "face"]),
    P.enum("end", "End type", [("blind", "Blind"), ("up_to", "Up to")], "blind", style="tabs"),
    P.length("length", "Length", "20 mm", min="0 mm", show_if={"end": "blind"}),
    P.enum("length_from", "Measured from", [("outer", "Outside corner"), ("inner", "Inside corner"), ("tangent", "End of the bend")],
           "outer", show_if={"end": "blind"},
           help="Outside corner: the overall height of the flange, measured where the outside faces would meet."),
    P.ref("up_to", "Up to plane, flat face or point", kinds=["plane", "face", "vertex", "skpoint"], max=1, show_if={"end": "up_to"}),
    P.length("up_to_offset", "Offset", "0 mm", show_if={"end": "up_to"}),
    P.angle("angle", "Angle", "90 deg", min="1 deg", max="180 deg"),
    P.boolean("flip", "Opposite direction", False),
    P.enum("position", "Flange position", POSITIONS, "material_inside",
           help="Material inside: the flange's outside face is flush with the old edge. Material outside: its inside "
                "face is. Bend outside: the bend starts at the edge."),
    P.enum("extent", "Width", [("full", "Full edge"), ("offsets", "Offsets from the ends"), ("width", "Centred width")], "full"),
    P.length("off0", "Offset from the start", "5 mm", min="0 mm", show_if={"extent": "offsets"}),
    P.length("off1", "Offset from the end", "5 mm", min="0 mm", show_if={"extent": "offsets"}),
    P.length("width", "Width", "20 mm", min="0.01 mm", show_if={"extent": "width"}),
    P.boolean("miter", "Mitre neighbouring flanges", True, help="Flanges on edges that share a corner are trimmed to "
                                                                "the corner's bisector, the minimal gap apart."),
    P.boolean("own_radius", "Bend radius different from the model", False),
    P.length("radius", "Bend radius (inside)", "2 mm", min="0.01 mm", show_if={"own_radius": True}),
    P.boolean("own_k", "K-factor different from the model", False),
    P.number("k", "K-factor", 0.45, min=0.0, max=1.0, show_if={"own_k": True}),
], description="A wall bent up from one or more straight edges of a sheet-metal part, with its bend. Flanges on "
               "edges that share a corner are mitred, with the model's corner relief.")
def sm_flange(ctx, p):
    theta = math.radians(p.angle)

    def offset(s):
        """How far before the wall's start the length is measured from."""
        if p.end != "blind" or p.length_from == "tangent":
            return 0.0
        return (s["r"] + s["t"]) * s["tau"] if p.length_from == "outer" else s["r"] * s["tau"]

    def length(s):
        if p.end == "blind":
            return p.length - offset(s)
        ref = p.up_to[0]
        y, Q = s["y"], s["Q"]
        if isinstance(ref, (VertexRef, SkPointRef)):
            return float((ref.point - Q) @ y) + p.up_to_offset
        pl = ctx.plane_of(ref)
        den = float(y @ pl.normal)
        if abs(den) < 1e-9:
            raise FeatureError("the flange runs parallel to that plane and never reaches it", "up_to")
        H = float((pl.origin - Q) @ pl.normal) / den
        if H <= 0:
            raise FeatureError("that plane is behind the flange", "up_to")
        return H + p.up_to_offset

    def handle_len(s):
        return offset(s)
    build_flanges(ctx, p.edges, "edges", theta=theta, radius=p.radius if p.own_radius else None, position=p.position,
                  length=length, flip=p.flip, extent=p.extent, off0=p.off0, off1=p.off1, width=p.width, miter=p.miter,
                  k=p.k if p.own_k else None, handle=("length", handle_len) if p.end == "blind" else None)


# =========================================================================== flat pattern
SIDES = [("right", "Right (+X of the base wall)"), ("left", "Left"), ("back", "Behind"), ("front", "In front"), ("place", "On the base wall")]


def flat_for(body):
    try:
        return U.unfold_body(body)
    except U.UnfoldError as e:
        raise FeatureError(str(e)) from e


@feature("sm_flat", "Flat pattern", category=CAT, icon=_ico("sm_flat", "table"), params=[
    P.ref("parts", "Sheet-metal parts (blank = all)", kinds=["body"], optional=True),
    P.enum("side", "Place the flat", SIDES, "right"),
    P.length("gap", "Distance from the part", "20 mm", show_if={"side": ["right", "left", "back", "front"]}),
    P.boolean("lines", "Bend lines", True),
], description="The unfolded part as a second body beside the folded one, with its bend lines. It reflects every "
               "feature above it in the list (keep it last). Export it as DXF with right-click, Export face as DXF.")
def sm_flat(ctx, p):
    bodies = [r.body for r in p.parts] if p.parts else _sm_bodies(ctx)
    if not bodies:
        raise FeatureError("there is no sheet-metal part to unfold", "parts")
    out = {}
    for body in bodies:
        _model_of(body, "parts")
        flat = flat_for(body)
        if not flat.faces:
            raise FeatureError("the part has no flat pattern")
        fr = flat.frame
        T = fr.T()
        if p.side != "place" and flat.bbox:
            # clear of the folded part, measured in the base wall's own coordinates
            bb = bbox(body.shape, tight=True)
            cs = np.array([[bb[i][0], bb[j][1], bb[k][2]] for i in (0, 1) for j in (0, 1) for k in (0, 1)])
            loc = np.array([fr.to_local(c) for c in cs])
            (fx0, fy0), (fx1, fy1) = flat.bbox
            if p.side == "right":
                d = np.array([loc[:, 0].max() + p.gap - fx0, 0, 0])
            elif p.side == "left":
                d = np.array([loc[:, 0].min() - p.gap - fx1, 0, 0])
            elif p.side == "back":
                d = np.array([0, loc[:, 1].max() + p.gap - fy0, 0])
            else:
                d = np.array([0, loc[:, 1].min() - p.gap - fy1, 0])
            T = T @ T_translate(d)
        solid = transform_shape(flat.solid(), T)
        fb = ctx.add_body(solid, name=f"{body.name} flat", tags={SM.FLAT_TAG: body.id, "no_merge": True})
        row = {**flat.to_json(), "part": body.id, "flat_body": fb.id, "placement": [[round(float(v), 9) for v in r_] for r_ in T]}
        if p.lines and flat.bends:
            from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeEdge
            from OCP.gp import gp_Pnt
            es = []
            for b in flat.bends:
                for a2, b2 in b["lines"]:
                    for z in (0.0, flat.t):
                        pa, pb = apply_T(T, [a2[0], a2[1], z]), apply_T(T, [b2[0], b2[1], z])
                        es.append(BRepBuilderAPI_MakeEdge(gp_Pnt(*pa), gp_Pnt(*pb)).Edge())
            if es:
                lb = ctx.add_body(K.compound(es), name=f"{body.name} bend lines", kind="curve",
                                  tags={SM.LINES_TAG: body.id, "no_merge": True})
                row["lines_body"] = lb.id
        out[body.id] = row
        t = flat.t
        stretch = sum(math.radians(b_["angle"]) * t * t * (0.5 - b_["k_factor"]) * b_["length"] for b_ in flat.bends)
        vol = K.volume(body.shape)
        if abs(vol - (t * flat.area + stretch)) > 0.01 * vol:
            ctx.warn(f"the flat pattern of {body.name} does not account for the whole part ({vol:.4g} mm³ against "
                     f"{t * flat.area + stretch:.4g} mm³ unfolded): something on it is not a wall or a bend of {t:g} mm sheet")
        if flat.overlap > 1e-6:
            ctx.warn(f"the flat pattern of {body.name} overlaps itself ({flat.overlap:.3g} mm² lost): it cannot be cut from one sheet")
    ctx.info["flat"] = out
    first = next(iter(out.values()))
    ctx.info["bend_table"] = [{k: v for k, v in b.items() if k != "lines"} for b in first["bends"]]


# =========================================================================== hem
@feature("sm_hem", "Hem", category=CAT, icon=_ico("sm_hem", "revolve"), params=[
    P.ref("edges", "Edges (or side faces) of a sheet-metal wall", kinds=["edge", "face"]),
    P.enum("kind", "Hem type", [("open", "Open"), ("closed", "Closed"), ("rolled", "Rolled")], "open", style="tabs"),
    P.length("gap", "Gap inside the hem", "1 mm", min="0.02 mm", show_if={"kind": "open"}),
    P.length("radius", "Roll radius (inside)", "2 mm", min="0.01 mm", show_if={"kind": "rolled"}),
    P.angle("angle", "Roll angle", "270 deg", min="181 deg", max="270 deg", show_if={"kind": "rolled"}),
    P.length("length", "Length past the bend", "8 mm", min="0 mm", show_if={"kind": ["open", "closed"]}),
    P.boolean("flip", "Opposite direction", False),
    P.enum("position", "Hem position", [("material_inside", "Inside the edge (size kept)"), ("bend_outside", "Outside the edge")],
           "material_inside"),
    P.enum("extent", "Width", [("full", "Full edge"), ("offsets", "Offsets from the ends"), ("width", "Centred width")], "full"),
    P.length("off0", "Offset from the start", "5 mm", min="0 mm", show_if={"extent": "offsets"}),
    P.length("off1", "Offset from the end", "5 mm", min="0 mm", show_if={"extent": "offsets"}),
    P.length("width", "Width", "20 mm", min="0.01 mm", show_if={"extent": "width"}),
], description="Fold the edge of a wall back on itself: open (with a gap), closed (flat), or rolled.")
def sm_hem(ctx, p):
    if p.kind == "rolled":
        theta, r = math.radians(p.angle), p.radius
    else:
        theta = math.pi
        r = p.gap / 2 if p.kind == "open" else None
    edges = p.edges
    if r is None:           # closed: as tight as the model's minimal gap allows
        gaps = [(_model_of(e.body, "edges").get("gap") or 0.0) for e in edges]
        r = max(max(gaps) if gaps else 0.0, 0.02) / 2
    rolled = p.kind == "rolled"            # a roll has no flat past it (it would run back into the wall)
    build_flanges(ctx, edges, "edges", theta=theta, radius=r, position=p.position, length=lambda s: 0.0 if rolled else p.length,
                  flip=p.flip, extent=p.extent, off0=p.off0, off1=p.off1, width=p.width, miter=False,
                  handle=None if rolled else ("length", lambda s: 0.0), role="h")


# =========================================================================== tab / cut
def _wall_for_sketch(ctx, plane, near_faces, wall_ref=None, param="profile"):
    """The sheet-metal body and skin face a sketch lies on: (body, face, outward normal, offset of the skin from
    the sketch plane along that normal)."""
    if wall_ref:
        body = ctx.body(wall_ref.body.id)
        _model_of(body, "wall")
        pn = O.plane_of_face(wall_ref.face)
        if pn is None or abs(abs(float(pn[0] @ plane.normal)) - 1) > 1e-7:
            raise FeatureError("the wall face must be flat and parallel to the sketch", "wall")
        return body, wall_ref.face, pn[0], float((pn[1] - plane.origin) @ pn[0])
    from ..geom import distance as geom_distance
    best = None
    for body in _sm_bodies(ctx):
        for f in body.faces():
            pn = O.plane_of_face(f)
            if pn is None or abs(abs(float(pn[0] @ plane.normal)) - 1) > 1e-7 or abs(float((pn[1] - plane.origin) @ pn[0])) > 1e-6:
                continue
            d = min((geom_distance(f, g) or {"distance": 1e9})["distance"] for g in near_faces)
            if best is None or d < best[0] - 1e-9 or (abs(d - best[0]) <= 1e-9 and O.area(f) > O.area(best[2])):
                best = (d, body, f, pn[0])
    if best is None:
        raise FeatureError("the sketch is not on a wall of a sheet-metal part (sketch on the face of the wall)", param)
    return best[1], best[2], best[3], 0.0


@feature("sm_tab", "Tab", category=CAT, icon=_ico("sm_tab", "box"), params=[
    P.enum("op", "Result", [("add", "Add"), ("remove", "Remove")], "add", style="tabs"),
    P.ref("profile", "Sketch regions on a wall", kinds=["sketch", "region"]),
    P.ref("wall", "Wall face (blank = the wall the sketch is on)", kinds=["face"], max=1, optional=True),
], description="Add material to a wall from a sketch drawn on it (it joins the wall, at the wall's thickness), or "
               "with Remove cut the sketch out of the wall, square through the sheet.")
def sm_tab(ctx, p):
    faces, plane, sk_edges = ctx.profile_faces(p.profile)
    body, skin, n, d0 = _wall_for_sketch(ctx, plane, faces, p.wall[0] if p.wall else None)
    t = _model_of(body)["t"]
    over = min(0.02, t / 20) if p.op == "remove" else 0.0
    if abs(d0) > 1e-9 or over:
        tool = K.prism(faces, n * (d0 - t - over), ctx.fid, sk_edges, both=n * (d0 + over))
    else:
        tool = K.prism(faces, -n * t, ctx.fid, sk_edges)
    before = set(ctx.bodies)
    v0 = K.volume(body.shape)
    ctx.apply(tool, p.op, scope=[body.id])
    if p.op == "add":
        _one_body_after(ctx, before, body.id, "the tab", "profile")
    elif body.id in ctx.bodies and abs(K.volume(ctx.body(body.id).shape) - v0) < 1e-9:
        ctx.warn("the cut does not touch the wall")


# =========================================================================== bend along a line
def _dist_to_solid(shape, p):
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeVertex
    from OCP.BRepExtrema import BRepExtrema_DistShapeShape
    from OCP.gp import gp_Pnt
    if K.point_in_solid(shape, p, 1e-6):
        return 0.0
    ex = BRepExtrema_DistShapeShape(BRepBuilderAPI_MakeVertex(gp_Pnt(*[float(x) for x in p])).Vertex(), shape)
    ex.Perform()
    return ex.Value() if ex.IsDone() else 1e18


@feature("sm_bend", "Bend", category=CAT, icon=_ico("sm_bend", "draft"), params=[
    P.ref("line", "Bend line (a sketch line across a wall)", kinds=["skedge", "sketch"], max=1),
    P.angle("angle", "Angle", "90 deg", min="1 deg", max="180 deg"),
    P.boolean("flip", "Bend the other way", False),
    P.boolean("flip_side", "Keep the other side still", False),
    P.enum("line_at", "The line is", [("centre", "The middle of the bend"), ("start", "Where the bend starts"), ("end", "Where the bend ends")],
           "centre", help="The flat pattern does not change: the bend takes its allowance out of the wall around the line."),
    P.boolean("own_radius", "Bend radius different from the model", False),
    P.length("radius", "Bend radius (inside)", "2 mm", min="0.01 mm", show_if={"own_radius": True}),
    P.boolean("own_k", "K-factor different from the model", False),
    P.number("k", "K-factor", 0.45, min=0.0, max=1.0, show_if={"own_k": True}),
], description="Fold a wall along a sketch line that crosses it from edge to edge. Everything attached to the far "
               "side of the line turns with it; the flat pattern stays the same.")
def sm_bend(ctx, p):
    fid = ctx.fid
    ref = p.line[0]
    if isinstance(ref, SketchRef):
        lines = [e for e in ref.sketch.edges.values()]
        if len(lines) != 1:
            raise FeatureError("the sketch has several curves: pick the bend line itself", "line")
        edge, plane = lines[0], ref.sketch.plane
    else:
        edge, plane = ref.edge, ref.sketch.plane
    from ..geom import edge_info
    ei = edge_info(edge)
    if ei["type"] != "line":
        raise FeatureError("the bend line must be straight", "line")
    A, Bp = np.array(ei["start"]), np.array(ei["end"])
    mid = (A + Bp) / 2
    found = None
    for body in _sm_bodies(ctx):
        for n in (plane.normal, -plane.normal):
            for q in (mid, A * 0.75 + Bp * 0.25, A * 0.25 + Bp * 0.75):
                f = O.skin_under(body, q, n, body.tags[SM.TAG]["t"])
                if f is not None:
                    found = (body, f, np.array(n, float))
                    break
            if found:
                break
        if found:
            break
    if found is None:
        raise FeatureError("the line is not on a wall of a sheet-metal part (sketch on the face of the wall)", "line")
    body, skin, nS = found
    bid = body.id
    model = _model_of(body)
    t = model["t"]
    r_in = p.radius if p.own_radius else model["r"]
    theta = math.radians(p.angle)
    k = p.k if p.own_k else None
    rho = SM.rho(model, r_in, theta, k)
    BA = theta * rho
    d = unit(Bp - A)
    e0 = unit(np.cross(nS, d))
    over = 0.05
    dz = min(0.02, t / 20)

    def cut(centre_shift):
        a, b = A - over * d + centre_shift, Bp + over * d + centre_shift
        pts = [a - BA / 2 * e0, b - BA / 2 * e0, b + BA / 2 * e0, a + BA / 2 * e0]
        tool = O.prism_tool([q + dz * nS for q in pts], -nS * (t + 2 * dz), f"{fid}/z", ["m", "b", "p", "a"], "top", "bot")
        bodies, _ = K.apply_tool({bid: body}, tool, "remove", [bid], fid)
        return list(bodies.values())
    pieces = cut(np.zeros(3))
    if len(pieces) < 2:
        raise FeatureError("the bend line must cross the wall from edge to edge (extend the line past both edges)", "line")
    if len(pieces) > 2:
        raise FeatureError("the bend line cuts the part into more than two pieces", "line")
    seed_p = np.array((model.get("seed") or {}).get("p", [0, 0, 0]), float)

    # the side that holds the base wall stays where it is
    ds = [_dist_to_solid(x.shape, seed_p) for x in pieces]
    fixed, moving = (pieces[0], pieces[1]) if ds[0] <= ds[1] else (pieces[1], pieces[0])
    seed_moves = False
    if p.flip_side:
        fixed, moving = moving, fixed
        seed_moves = True
    # which way is "from the still side to the turning side" across the line
    e = None
    for q in (mid, A * 0.8 + Bp * 0.2, A * 0.2 + Bp * 0.8, A * 0.95 + Bp * 0.05, A * 0.05 + Bp * 0.95):
        inner = q - nS * (t / 2)
        fm = K.point_in_solid(fixed.shape, inner - (BA / 2 + 1e-3) * e0, 1e-7)
        fp = K.point_in_solid(fixed.shape, inner + (BA / 2 + 1e-3) * e0, 1e-7)
        if fm != fp:
            e = e0 if fm else -e0
            break
    if e is None:
        raise FeatureError("could not tell the two sides of the bend line apart (does the line run along a cut?)", "line")
    shift = {"centre": 0.0, "start": BA / 2, "end": -BA / 2}[p.line_at] * e
    if p.line_at != "centre":
        pieces = cut(shift)
        if len(pieces) != 2:
            raise FeatureError("with the line at the start / end of the bend, the bend no longer crosses the wall cleanly", "line_at")
        a_, b_ = pieces
        inner = mid + shift - nS * (t / 2)
        fixed, moving = (a_, b_) if K.point_in_solid(a_.shape, inner - (BA / 2 + 1e-3) * e, 1e-7) else (b_, a_)
    # by default the far side comes up towards the sketch's own normal (towards you, when you drew on the wall)
    flipped = p.flip != (float(nS @ plane.normal) < 0)
    ni = -nS if flipped else nS
    inside = (-t * nS if flipped else np.zeros(3))
    Pt = mid + shift - (BA / 2) * e + inside
    c0 = Pt + r_in * ni
    w = unit(np.cross(e, ni))
    role = "m" if float(e @ e0) > 0 else "p"
    cs = [f for f in fixed.faces() if fixed.face_name(f) == f"{fid}/z/{role}"]
    if not cs:
        raise FeatureError("could not find the cut face of the wall to bend from", "line")
    bend = O.revolve_faces_tool(cs, c0, w, theta, f"{fid}/b0", r_in, r_in + t)
    T = T_rotate(Axis(c0, w), math.degrees(theta)) @ T_translate(-BA * e)
    moved = K.transform_body(moving, T)
    before = set(ctx.bodies)
    ctx.set_body(replace(body, shape=fixed.shape, names=fixed.names))
    ctx.apply(bend, "add", scope=[bid], record=False)
    ctx.apply(K.Tool(moved.shape, moved.names), "add", scope=[bid], record=False)
    _one_body_after(ctx, before, bid, "the bent side", "line")
    if seed_moves:
        sd = dict(model["seed"])
        sd["p"] = [round(float(x), 6) for x in apply_T(T, sd["p"])]
        sd["n"] = [round(float(x), 9) for x in apply_R(T, sd["n"])]
        if sd.get("x") is not None:
            sd["x"] = [round(float(x), 9) for x in apply_R(T, sd["x"])]
            sd["o"] = [round(float(x), 6) for x in apply_T(T, sd["o"])]
        model = {**model, "seed": sd}
    if k is not None:
        model = SM.with_bend(model, {"id": f"{fid}/b0", "o": [round(float(x), 6) for x in c0], "d": [round(float(x), 9) for x in w], "k": float(k)})
    ctx.set_body(SM.attach(ctx.body(bid), model))
    ctx.info["bend"] = {"angle": p.angle, "radius": round(r_in, 6), "allowance": round(BA, 6), "k_factor": round((rho - r_in) / t, 6)}


# =========================================================================== corner relief, rip
@feature("sm_corner", "Corner relief", category=CAT, icon=_ico("sm_corner", "chamfer"), params=[
    P.ref("at", "Corner points of a wall", kinds=["vertex"]),
    P.enum("kind", "Relief", [("round", "Round"), ("rect", "Rectangle")], "round", style="tabs"),
    P.length("size", "Diameter / side", "4 mm", min="0.01 mm"),
], description="Cut a relief through the sheet at a corner (where two bends meet, or where a tear would start), "
               "overriding the model's corner relief there.")
def sm_corner(ctx, p):
    for r in p.at:
        body = ctx.body(r.body.id)
        model = _model_of(body, "at")
        t = model["t"]
        V = r.point
        best = None
        for f in body.faces():
            pn = O.plane_of_face(f)
            if pn is None or O.face_state(f, V, 1e-5) == "out" or abs(float((V - pn[1]) @ pn[0])) > 1e-5:
                continue
            n = pn[0]
            # a skin: sheet behind it for one thickness, nothing beyond
            probe = V - n * (t / 2)
            if not K.point_in_solid(body.shape, probe, 1e-5):
                continue
            a = O.area(f)
            if best is None or a > best[0]:
                best = (a, f, n)
        if best is None:
            raise FeatureError("that point is not at the corner of a wall", "at")
        _, f, n = best
        dz = min(0.02, t / 20)
        if p.kind == "round":
            tool = K.cylinder_tool(Axis(V + dz * n, -n), p.size / 2, t + 2 * dz, ctx.fid, "corner")
        else:
            x = None
            for e in topo.edges(f):
                ln = U._line(e)
                if ln is not None and min(np.linalg.norm(ln[0] - V), np.linalg.norm(ln[1] - V)) < 1e-5:
                    x = unit(ln[1] - ln[0])
                    break
            x = x if x is not None else unit(np.cross(n, [1.0, 0, 0]) if abs(n[0]) < 0.9 else np.cross(n, [0, 1.0, 0]))
            yv = np.cross(n, x)
            s = p.size / 2
            tool = O.prism_tool([V + a * x * s + b * yv * s + dz * n for a, b in ((-1, -1), (1, -1), (1, 1), (-1, 1))],
                                -n * (t + 2 * dz), f"{ctx.fid}/c", ["a", "b", "c", "d"], "top", "bot")
        ctx.apply(tool, "remove", scope=[body.id])


@feature("sm_rip", "Rip", category=CAT, icon=_ico("sm_rip", "split"), params=[
    P.ref("lines", "Sketch lines on a wall", kinds=["skedge", "sketch"]),
    P.boolean("own_gap", "Gap different from the model", False),
    P.length("gap", "Gap", "0.1 mm", min="0.005 mm", show_if={"own_gap": True}),
], description="Slit a wall along sketch lines, the minimal gap wide: the cut that lets a closed corner or a "
               "wrapped-round profile open up in the flat pattern.")
def sm_rip(ctx, p):
    from ..geom import edge_info
    todo = []
    for r in p.lines:
        if isinstance(r, SketchRef):
            todo += [(e, r.sketch.plane) for e in r.sketch.edges.values()]
        else:
            todo.append((r.edge, r.sketch.plane))
    if not todo:
        raise FeatureError("the sketch has no lines", "lines")
    for k_i, (edge, plane) in enumerate(todo):
        ei = edge_info(edge)
        if ei["type"] != "line":
            raise FeatureError("a rip follows straight sketch lines", "lines")
        A, Bp = np.array(ei["start"]), np.array(ei["end"])
        face = K.polygon_face([A, Bp, Bp + 1e-3 * plane.x, A + 1e-3 * plane.x])
        body, skin, n, _ = _wall_for_sketch(ctx, plane, [face], None, "lines")
        model = _model_of(body)
        t = model["t"]
        g = p.gap if p.own_gap else max(model.get("gap", 0.1), 0.005)
        d = unit(Bp - A)
        e0 = np.cross(n, d)
        dz = min(0.02, t / 20)
        pts = [A - g / 2 * e0, Bp - g / 2 * e0, Bp + g / 2 * e0, A + g / 2 * e0]
        tool = O.prism_tool([q + dz * n for q in pts], -n * (t + 2 * dz), f"{ctx.fid}/rip{k_i}", ["a", "end1", "b", "end0"], "top", "bot")
        before = set(ctx.bodies)
        ctx.apply(tool, "remove", scope=[body.id])
        extra = [b for b in ctx.bodies if b not in before]
        if extra:
            ctx.warn("the rip cut the part in two: only one piece is still a sheet-metal part")
