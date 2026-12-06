"""Wrap: text or a sketch wrapped round a cylinder, embossed or engraved."""
import math

import numpy as np
from OCP.BRepTools import BRepTools

from .. import kernel as K
from ..engine import FaceRef
from ..feature import feature, P, FeatureError
from ..geom import Axis, Plane, T_rotate, apply_R, face_info, unit
from .thread import _canon


@feature("wrap", "Wrap", category="Solid", icon="wrap", params=[
    P.enum("op", "Result", [("add", "Emboss (add)"), ("remove", "Engrave (remove)"), ("new", "New part")], "remove", style="tabs"),
    P.ref("face", "Cylindrical face", kinds=["face"], max=1),
    P.enum("source", "Wrap", [("text", "Text"), ("sketch", "Sketch")], "text", style="tabs"),
    P.string("text", "Text", "ANVIL", show_if={"source": "text"}),
    P.length("size", "Letter height", "6 mm", min="0.1 mm", show_if={"source": "text"}),
    P.angle("angle", "Position round the axis", "0 deg", show_if={"source": "text"}),
    P.length("height", "Position along the axis (from the middle)", "0 mm", show_if={"source": "text"}),
    P.string("font", "Font", "Arial", show_if={"source": "text"}),
    P.boolean("bold", "Bold", True, show_if={"source": "text"}),
    P.ref("profile", "Sketch or regions on a plane beside the cylinder", kinds=["sketch", "region"], show_if={"source": "sketch"},
          help="Draw on a plane parallel to the cylinder's axis (Plane > Tangent to a cylinder is the natural one). "
               "Distances across the sketch become distances round the cylinder."),
    P.length("depth", "Depth", "0.6 mm", min="0.001 mm"),
    P.scope(show_if={"op": ["add", "remove"]}),
], description="Wrap text or a sketch round a cylinder and emboss or engrave it (labels on knobs, caps and shafts). "
               "Lengths are kept on the surface: the shape is bent, not projected.")
def wrap(ctx, p):
    r = p.face[0]
    if not isinstance(r, FaceRef) or r.info["type"] != "cylinder":
        raise FeatureError("select a cylindrical face to wrap onto", "face")
    i = r.info
    o, a = np.array(i["axis"]["origin"]), _canon(unit(i["axis"]["dir"]))
    R = i["radius"]
    pn = K.face_sample(r.face)
    inside = False                           # a hole: "out of the surface" is toward the axis
    if pn is not None:
        radial = pn[0] - (o + a * float((pn[0] - o) @ a))
        inside = float(radial @ pn[1]) < 0
    if p.source == "text":
        import build123d as bd
        if not p.text.strip():
            raise FeatureError("type some text", "text")
        u0, u1, v0, v1 = BRepTools.UVBounds_s(r.face)
        d0 = np.array(i["axis"]["dir"])
        mid = o + d0 * (v0 + v1) / 2
        ref = np.array([1.0, 0, 0]) if abs(a[0]) < 0.9 else np.array([0, 0, 1.0])
        ref = unit(ref - a * float(ref @ a))
        u = apply_R(T_rotate(Axis(mid, a), p.angle), ref) if abs(p.angle) > 1e-12 else ref
        touch = mid + a * p.height + u * R
        across = np.cross(a, u) * (-1.0 if inside else 1.0)        # reads left to right from where you look at the face
        try:
            sk = bd.Text(p.text, font_size=p.size, font=p.font, font_style=bd.FontStyle.BOLD if p.bold else bd.FontStyle.REGULAR,
                         align=(bd.Align.CENTER, bd.Align.CENTER))
        except Exception as e:  # noqa: BLE001
            raise FeatureError(f"could not build the text: {e}", "text") from e
        z = u * (-1.0 if inside else 1.0)
        placed = bd.Plane(origin=tuple(touch), x_dir=tuple(across), z_dir=tuple(z)) * sk
        faces = [f.wrapped for f in placed.faces()]
        if not faces:
            raise FeatureError("the text produced no geometry (unknown font?)", "font")
    else:
        faces, plane, _ = ctx.profile_faces(p.profile)
        if abs(float(plane.normal @ a)) > 1e-6:
            raise FeatureError("the sketch plane must be parallel to the cylinder's axis (use a plane tangent to the cylinder)", "profile")
        dist = float((plane.origin - o) @ plane.normal)
        u = plane.normal * (1.0 if dist >= 0 else -1.0)
        touch = o + u * R
        across = np.cross(a, u)
    out = -1.0 if inside else 1.0
    ov = min(0.2, R * 0.2)                                        # overlap into / out of the surface so booleans are clean
    if p.op == "remove":
        ra, rb = R - out * p.depth, R + out * ov
    else:
        ra, rb = R - out * ov, R + out * p.depth
    r_lo, r_hi = min(ra, rb), max(ra, rb)
    if r_lo <= 1e-6:
        raise FeatureError("the depth is larger than the cylinder's radius", "depth")
    ctx.info["handles"] = [{"param": "depth", "origin": touch.tolist(), "dir": (u * out * (-1.0 if p.op == "remove" else 1.0)).tolist()}]
    solids = []
    for f in faces:
        try:
            solids.append(K.wrap_face_solid(f, Axis(o, a), touch, across, R, r_lo, r_hi))
        except K.KernelError as e:
            raise FeatureError(str(e), "text" if p.source == "text" else "profile") from e
    if p.op == "remove":
        groups = [solids[0] if len(solids) == 1 else K.compound(solids)]
    else:
        groups = solids                       # letters are added one by one (a compound of touching-free solids can lose one)
    for shape in groups:
        tool = K.Tool(shape, {})
        K.name_new_faces(shape, tool.names, f"{ctx.fid}/wrap")
        ctx.apply(tool, p.op, p.scope or (None if p.op == "new" else [r.body.id]))
    ctx.info["wrap_angle_deg"] = round(math.degrees(max(
        abs(float((np.array(c) - touch) @ across)) for f in faces for c in face_info(f)["bbox"]) / R), 2)
