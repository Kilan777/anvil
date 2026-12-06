"""The sketch feature: 2D entities + constraints on a plane, solved at regeneration."""
import copy

import numpy as np

from ..feature import feature, P, FeatureError
from ..sketch import solver, geometry as skgeo
from .. import engine as E


def _edge_mid(edge):
    """The point half way along an edge (by parameter)."""
    from OCP.BRepAdaptor import BRepAdaptor_Curve
    ad = BRepAdaptor_Curve(edge)
    p = ad.Value((ad.FirstParameter() + ad.LastParameter()) / 2)
    return [p.X(), p.Y(), p.Z()]


def pierce_point(edge, plane, near=None):
    """Where an edge crosses the plane (the crossing nearest to `near` when there are several), or None."""
    from OCP.BRepAdaptor import BRepAdaptor_Curve
    from OCP.Geom import Geom_Plane
    from OCP.GeomAPI import GeomAPI_IntCS
    from OCP.BRep import BRep_Tool
    try:
        curve = BRep_Tool.Curve_s(edge, 0.0, 0.0)
        handle = curve[0] if isinstance(curve, tuple) else curve
        ad = BRepAdaptor_Curve(edge)
        f, l = ad.FirstParameter(), ad.LastParameter()
        ic = GeomAPI_IntCS(handle, Geom_Plane(plane.gp_pln()))
        best, bd = None, None
        if ic.IsDone():
            for k in range(1, ic.NbPoints() + 1):
                params = ic.Parameters(k)
                w = params[-1] if isinstance(params, (tuple, list)) else None
                if w is not None and not (min(f, l) - 1e-7 <= w <= max(f, l) + 1e-7):
                    continue
                q = ic.Point(k)
                q = np.array([q.X(), q.Y(), q.Z()])
                d = 0.0 if near is None else float(np.linalg.norm(q - np.array(near, float)))
                if best is None or d < bd:
                    best, bd = q, d
        return best
    except Exception:  # noqa: BLE001
        return None


def _place(ctx, plane, ents, e, r):
    """Put projected entity e where the resolved reference r is now (seen along the plane normal)."""
    def setp(pid, w):
        u, v, _ = plane.to_local(w)
        ents[pid].update(x=float(u), y=float(v), fixed=True)

    t = e["type"]
    if t == "point":
        at = e.get("at")
        if at == "pierce" and hasattr(r, "edge"):
            w = pierce_point(r.edge, plane, plane.to_world(e.get("x", 0.0), e.get("y", 0.0)))
            if w is None:
                raise FeatureError("the edge no longer crosses the sketch plane")
        elif at and hasattr(r, "edge"):
            i = r.info
            w = i["center"] if at == "center" and "center" in i else _edge_mid(r.edge) if at == "mid" else ctx.point_of(r)
        else:
            w = ctx.point_of(r)
        u, v, _ = plane.to_local(w)
        e.update(x=float(u), y=float(v), fixed=True)
        return
    if t == "line" and e.get("sil"):
        # silhouette of a cylinder seen along the plane normal: the two lines at +-radius from its axis
        i = r.info
        if "axis" not in i or "radius" not in i:
            raise FeatureError("the silhouette's face is no longer a cylinder")
        o, d = np.array(i["axis"]["origin"], float), np.array(i["axis"]["dir"], float)
        side = np.cross(d, plane.normal)
        ln = float(np.linalg.norm(side))
        if ln < 1e-6:
            raise FeatureError("the cylinder now points along the sketch normal: it has no silhouette lines")
        from ..topo import vertices
        from ..geom import vertex_point
        ts = [float((np.array(vertex_point(v)) - o) @ d) for v in vertices(r.face)]
        if not ts:
            raise FeatureError("the silhouette's face has no extent")
        off = side / ln * float(i["radius"]) * (1.0 if e["sil"] > 0 else -1.0)
        setp(e["a"], o + d * min(ts) + off)
        setp(e["b"], o + d * max(ts) + off)
        return
    i = r.info
    if t == "line":
        setp(e["a"], i["start"]); setp(e["b"], i["end"])
    elif t == "circle":
        setp(e["c"], i["center"])
        e.update(r=float(i["radius"]), fixed=True)
    elif t == "arc":
        # sketch arcs run counter-clockwise from a to b; "rev" marks an edge that runs the other way in this plane
        s, t2 = ("end", "start") if e.get("rev") else ("start", "end")
        setp(e["c"], i["center"]); setp(e["a"], i[s]); setp(e["b"], i[t2])
    elif t in ("ellipse", "earc"):
        # a circle (or a circular arc) seen at an angle: major axis along (circle axis x plane normal), minor axis shortened
        c, ax, rad = np.array(i["center"], float), np.array(i["axis"], float), float(i["radius"])
        n = np.array(plane.normal, float)
        major = np.cross(ax, n)
        ln = float(np.linalg.norm(major))
        if ln < 1e-9:                      # square-on again: any two perpendicular radii
            major, ln = np.array(plane.x, float), 1.0
        major = major / ln
        minor = np.cross(n, major)
        setp(e["c"], c); setp(e["a"], c + major * rad); setp(e["b"], c + minor * rad * abs(float(ax @ n)))
        if t == "earc":
            # the arc runs counter-clockwise in the sketch from s to e: the middle of the edge tells which way round
            s3, e3, m3 = np.array(i["start"], float), np.array(i["end"], float), np.array(_edge_mid(r.edge), float)
            u0, v0, _ = plane.to_local(c)

            def ang(w):
                u, v, _ = plane.to_local(w)
                return float(np.arctan2(v - v0, u - u0))
            a0, a1, am = ang(s3), ang(e3), ang(m3)
            ccw = (am - a0) % (2 * np.pi) <= (a1 - a0) % (2 * np.pi)
            setp(e["s"], s3 if ccw else e3); setp(e["e"], e3 if ccw else s3)


def _text_piece(key, edge, plane, construction):
    """One outline piece of a text as display entities for the viewport: straight pieces as a line between two
    hidden points (the viewport draws lines from their end points), curved ones as "textedge" (drawn from the
    polyline the server sends for every curved sketch edge)."""
    from ..geom import edge_info
    extra = {"of": skgeo.owner(key), **({"construction": True} if construction else {})}
    try:
        i = edge_info(edge)
    except Exception:  # noqa: BLE001
        return {key: {"type": "textedge", **extra}}
    if i["type"] != "line":
        return {key: {"type": "textedge", **extra}}
    out = {}
    for end, w in (("a", i["start"]), ("b", i["end"])):
        u, v, _ = plane.to_local(w)
        out[f"{key}{end}"] = {"type": "point", "x": float(u), "y": float(v), "hidden": True, "of": extra["of"]}
    out[key] = {"type": "line", "a": f"{key}a", "b": f"{key}b", **extra}
    return out


def _project_refs(ctx, plane, ents):
    """Entities with a "ref" follow model geometry (projected onto the sketch plane) and are fixed."""
    for eid, e in list(ents.items()):
        ref = e.get("ref")
        if not ref:
            continue
        try:
            r = E.resolve_one(ctx.state, ref)[0]
            _place(ctx, plane, ents, e, r)
        except (FeatureError, KeyError, IndexError, TypeError, AttributeError):
            ctx.warn("a projected reference was lost")
            e["lost"] = True


@feature("sketch", "Sketch", category="Sketch", icon="sketch", params=[
    P.ref("plane", "Sketch plane", kinds=["plane", "face"], max=1),
    {"kind": "json", "id": "entities", "label": "Entities", "default": {}},
    {"kind": "json", "id": "constraints", "label": "Constraints", "default": []},
], description="2D geometry with constraints and dimensions on a plane or flat face.")
def sketch(ctx, p):
    plane = ctx.plane_of(p.plane[0])
    ents = copy.deepcopy(p.entities or {})
    _project_refs(ctx, plane, ents)
    res = solver.solve(ents, p.constraints or [], ctx.variables, curves=False)
    geom = skgeo.build(res["entities"], plane, ctx.variables)
    ctx.state.sketches[ctx.fid] = geom
    shown = dict(res["entities"])
    for key, edge in list(geom.edges.items()) + list(geom.cedges.items()):
        # the outline pieces of a text are sketch edges of their own ("t1~0" ...): list them so the viewport draws
        # and picks them; the sketch editor leaves everything with a "~" in its id out again
        if skgeo.TEXT_SEP in key:
            shown.update(_text_piece(key, edge, plane, key in geom.cedges))
    ctx.state.solved[ctx.fid] = {"entities": shown, "dof": res.get("dof"), "free": res.get("free", {}),
                                 "conflicts": res.get("conflicts", []), "redundant": res.get("redundant", []),
                                 "ok": res["ok"], "errors": res.get("errors", [])}
    ctx.info.update(dof=res.get("dof"), regions=len(geom.regions))
    if not res["ok"]:
        ctx.warn("sketch could not be solved: constraints conflict")
    elif res.get("errors"):
        ctx.warn(res["errors"][0]["error"])
