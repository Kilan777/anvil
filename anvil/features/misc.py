"""Import, and the code feature (arbitrary build123d / OpenCascade Python as a feature)."""
import os

import numpy as np

from .. import kernel as K
from .. import topo
from ..feature import feature, P, FeatureError
from ..geom import STD_PLANES, Plane


def read_step(path):
    from OCP.STEPControl import STEPControl_Reader
    from OCP.IFSelect import IFSelect_RetDone
    r = STEPControl_Reader()
    if r.ReadFile(path) != IFSelect_RetDone:
        raise FeatureError(f"could not read STEP file {path}")
    r.TransferRoots()
    return r.OneShape()


def read_any(path):
    ext = os.path.splitext(path)[1].lower()
    if not os.path.exists(path):
        raise FeatureError(f"file not found: {path}")
    if ext in (".step", ".stp"):
        return read_step(path)
    if ext in (".brep", ".brp"):
        return topo.read_brep(path)
    if ext in (".iges", ".igs"):
        from OCP.IGESControl import IGESControl_Reader
        r = IGESControl_Reader()
        r.ReadFile(path)
        r.TransferRoots()
        return r.OneShape()
    if ext == ".stl":
        from build123d import import_stl
        return import_stl(path).wrapped
    raise FeatureError(f"unsupported file type '{ext}' (STEP, IGES, BREP, STL)")


@feature("import", "Import", category="Solid", icon="import", params=[
    P.string("path", "File (STEP, IGES, BREP, STL)", ""),
    P.number("scale", "Scale", 1.0),
    P.boolean("unify", "Merge split faces", True),
], description="Bring in geometry from a STEP / IGES / BREP file as parts you can keep modeling on.")
def import_(ctx, p):
    path = os.path.expanduser(p.path)
    if not os.path.isabs(path) and ctx.doc.get("_dir"):
        path = os.path.join(ctx.doc["_dir"], path)
    shape = read_any(path)
    if abs(p.scale - 1.0) > 1e-12:
        T = np.eye(4)
        T[:3, :3] *= p.scale
        from OCP.BRepBuilderAPI import BRepBuilderAPI_Transform
        from ..geom import gp_trsf
        from OCP.gp import gp_Trsf, gp_Pnt
        tr = gp_Trsf()
        tr.SetScale(gp_Pnt(0, 0, 0), p.scale)
        shape = BRepBuilderAPI_Transform(shape, tr, True).Shape()
    sols = K.solids_of(shape)
    base = os.path.splitext(os.path.basename(path))[0]
    # surfaces and curves that are not part of a solid come in as surface / curve bodies
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopAbs import TopAbs_SOLID, TopAbs_SHELL, TopAbs_FACE, TopAbs_WIRE, TopAbs_EDGE

    def loose(kind, avoid):
        out, ex = [], TopExp_Explorer(shape, kind, avoid)
        while ex.More():
            out.append(ex.Current())
            ex.Next()
        return out
    sheets = loose(TopAbs_SHELL, TopAbs_SOLID) + loose(TopAbs_FACE, TopAbs_SHELL)
    curves = loose(TopAbs_WIRE, TopAbs_FACE)
    stray = loose(TopAbs_EDGE, TopAbs_WIRE)
    if stray:                                       # STEP stores a curve as loose edges: chain them up again
        from . import _surf as S
        from OCP.TopoDS import TopoDS
        try:
            curves += S.wires_of_edges([TopoDS.Edge(e) for e in stray])
        except FeatureError:
            curves += stray
    if not sols and not sheets and not curves:
        raise FeatureError("the file has no solids, surfaces or curves")
    n_all = len(sols) + len(sheets) + len(curves)
    for n, s in enumerate(sols):
        if p.unify:
            s, _ = K.unify(s)
            ss = K.solids_of(s)
            s = ss[0] if ss else s
        ctx.add_body(s, name=base if n_all == 1 else f"{base} {n + 1}")
    for n, s in enumerate(sheets):
        ctx.add_body(s, name=base if n_all == 1 else f"{base} surface {n + 1}", kind="surface")
    for n, s in enumerate(curves):
        ctx.add_body(s, name=base if n_all == 1 else f"{base} curve {n + 1}", kind="curve", tags={"no_merge": True})


CODE_HELP = '''# Python with build123d. Lengths are mm.  Available:
#   v.<name>      document variables (floats, mm / deg)
#   bodies        dict of current parts {id: Body}; shape(id) -> build123d Solid
#   Top, Front, Right   the standard planes (build123d Plane)
# Set `result` to a build123d shape (or a list) and it is applied with the Result option above.
result = Box(20, 20, 10)
'''


@feature("code", "Code", category="Custom", icon="code", params=[
    P.op(),
    P.string("code", "Python (build123d)", CODE_HELP, multiline=True, language="python"),
    P.scope(show_if={"op": ["add", "remove", "intersect"]}),
], description="Write a feature in Python (build123d). The result is added, removed or made into new parts.")
def code(ctx, p):
    import build123d as bd
    from types import SimpleNamespace
    env = {k: getattr(bd, k) for k in dir(bd) if not k.startswith("_")}
    env["v"] = SimpleNamespace(**{k: q.v for k, q in ctx.variables.items()})
    env["bodies"] = ctx.bodies
    env["shape"] = lambda bid: bd.Solid(ctx.bodies[bid].shape)
    env["Top"], env["Front"], env["Right"] = bd.Plane.XY, bd.Plane.XZ, bd.Plane.YZ
    env["ctx"] = ctx
    env["K"] = K
    env["np"] = np
    env["math"] = __import__("math")
    env["result"] = None
    try:
        exec(compile(p.code, f"<code feature {ctx.fid}>", "exec"), env)  # noqa: S102  (local, user-authored)
    except FeatureError:
        raise
    except Exception as e:  # noqa: BLE001
        import traceback
        tb = traceback.extract_tb(e.__traceback__)
        line = next((f.lineno for f in reversed(tb) if f.filename.startswith("<code feature")), None)
        raise FeatureError(f"{type(e).__name__}: {e}" + (f" (line {line})" if line else ""), "code") from e
    res = env.get("result")
    if res is None:
        return
    items = res if isinstance(res, (list, tuple)) else [res]
    for it in items:
        shape = getattr(it, "wrapped", it)
        if shape is None:
            continue
        sols = K.solids_of(shape)
        if not sols:
            raise FeatureError("`result` has no solid", "code")
        for s in sols:
            ctx.apply(K.Tool(s, K.fresh_names(s, ctx.fid, "code")), p.op, p.scope or None)


@feature("text", "Text", category="Solid", icon="text", params=[
    P.enum("op", "Result", [("add", "Emboss (add)"), ("remove", "Engrave (remove)"), ("new", "New part")], "remove", style="tabs"),
    P.string("text", "Text", "ANVIL"),
    P.ref("plane", "Plane or flat face", kinds=["plane", "face"], max=1),
    P.length("size", "Letter height", "6 mm", min="0.1 mm"),
    P.length("depth", "Depth", "0.6 mm", min="0.001 mm"),
    P.length("x", "Position X", "0 mm"),
    P.length("y", "Position Y", "0 mm"),
    P.angle("angle", "Rotation", "0 deg"),
    P.enum("align", "Anchor", [("center", "Centre"), ("left", "Left"), ("right", "Right")], "center"),
    P.string("font", "Font", "Arial"),
    P.boolean("bold", "Bold", True),
    P.boolean("mirror", "Mirror (for the back of a clear part)", False),
    P.ref("path", "Curve to write along (optional, in the text plane)", kinds=["skedge", "edge", "sketch"], optional=True),
    P.number("path_pos", "Position along the curve (0-1)", 0.0, min=0.0, max=1.0),
    P.boolean("path_flip", "Run the other way along the curve", False),
    P.scope(show_if={"op": ["add", "remove"]}),
], description="Emboss or engrave text (part numbers, labels) on a plane or flat face, in a straight line or along a "
               "curve that lies in that plane (an arc, a spline).")
def text(ctx, p):
    import build123d as bd
    from ..geom import T_rotate, Axis as GAxis, apply_R
    if not p.text.strip():
        raise FeatureError("type some text", "text")
    plane = ctx.plane_of(p.plane[0])
    align = {"center": bd.Align.CENTER, "left": bd.Align.MIN, "right": bd.Align.MAX}[p.align]
    style = bd.FontStyle.BOLD if p.bold else bd.FontStyle.REGULAR
    path = None
    if p.path:
        # the curve, brought into the plane's own coordinates (the text is laid out flat, then placed on the plane)
        from . import _surf as S
        from OCP.BRepBuilderAPI import BRepBuilderAPI_Transform
        from ..geom import gp_trsf
        edges, _, _ = S.edges_of_refs(ctx, p.path, "path", faces_too=False)
        wire = S.one_wire(edges, "path", "text path")
        for q, _t in S.wire_eval(wire, 9)[0]:
            if abs(float((q - plane.origin) @ plane.normal)) > 1e-4:
                raise FeatureError("the curve to write along must lie in the text plane", "path")
        M = np.eye(4)
        M[:3, :3] = np.array([plane.x, plane.y, plane.normal])
        M[:3, 3] = -M[:3, :3] @ plane.origin
        from OCP.TopoDS import TopoDS
        flat = TopoDS.Wire(BRepBuilderAPI_Transform(wire, gp_trsf(M), True).Shape())
        # by default the text reads clockwise, so on an arc drawn the usual way (counter-clockwise) it stands upright
        # on the outside; "Run the other way" puts it on the inside
        path = bd.Wire(S.reversed_wire(S.reversed_wire(flat)) if p.path_flip else S.reversed_wire(flat))
    try:
        if path is not None:
            sk = bd.Text(p.text, font_size=p.size, font=p.font, font_style=style, align=(align, bd.Align.MIN),
                         path=path, position_on_path=p.path_pos)
        else:
            sk = bd.Text(p.text, font_size=p.size, font=p.font, font_style=style, align=(align, bd.Align.CENTER))
    except Exception as e:  # noqa: BLE001
        raise FeatureError(f"could not build the text: {e}", "path" if path is not None else "text") from e
    xdir = apply_R(T_rotate(GAxis(plane.origin, plane.normal), p.angle), plane.x)
    if p.mirror:
        xdir = -xdir
    origin = plane.to_world(p.x, p.y, 0.0)
    if path is not None:
        xdir, origin = plane.x, plane.origin               # the curve fixes where and which way the text runs
    engrave = p.op == "remove"
    # letters sink into the face when engraving, stand on it otherwise (with a hair of overlap so they fuse)
    z0 = -p.depth if engrave else -0.01
    loc = bd.Plane(origin=tuple(origin + plane.normal * z0), x_dir=tuple(xdir), z_dir=tuple(plane.normal))
    placed = loc * sk
    solids = []
    for f in placed.faces():
        t = K.prism([f.wrapped], plane.normal * (p.depth + (0.0 if engrave else 0.01)), ctx.fid)
        solids.append(t.shape)
    if not solids:
        raise FeatureError("the text produced no geometry (unknown font?)", "font")
    shape = solids[0] if len(solids) == 1 else K.compound(solids)
    tool = K.Tool(shape, {})
    K.name_new_faces(shape, tool.names, f"{ctx.fid}/text")
    ctx.apply(tool, p.op, p.scope or None)
