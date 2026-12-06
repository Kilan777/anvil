"""Modelled screw threads (ISO metric and Unified, external and internal) and the helix curve."""
import json
import math
import os

import numpy as np
from OCP.BRepTools import BRepTools

from .. import kernel as K
from .. import topo
from ..engine import FaceRef, EdgeRef, SkEdgeRef, AxisRef
from ..feature import feature, P, FeatureError
from ..geom import Axis, face_info, edge_info

TABLE = json.load(open(os.path.join(os.path.dirname(__file__), "data", "threads.json"), encoding="utf-8"))
STANDARDS = [("iso_coarse", "ISO metric coarse"), ("iso_fine", "ISO metric fine"), ("unc", "Unified coarse (UNC)"),
             ("unf", "Unified fine (UNF)"), ("custom", "Custom")]
TAN30 = math.tan(math.radians(30))
COS30 = math.cos(math.radians(30))
H_DEPTH = 0.541266          # (5/8) * (sqrt(3)/2): thread depth of the basic 60 degree profile, in pitches
LAND = 0.02                 # the narrowest crest left when clearance eats the flat, in pitches (each side)


def _size_opts(std):
    return [("auto", "Auto (from the diameter)")] + [(t["name"], t["name"]) for t in TABLE[std]]


def _canon(d):
    """Flip a direction so that it points 'up' (+z, else +y, else +x): the default start of a thread is its top."""
    d = np.asarray(d, float)
    for k in (2, 1, 0):
        if abs(d[k]) > 1e-9:
            return d if d[k] > 0 else -d
    return d


def thread_dims(d, pitch, clearance, internal):
    """Radii and half-widths of the groove that makes the thread (basic ISO 68-1 / UN 60 degree profile).

    External: the groove is cut into a rod from outside; internal: into the wall of a hole from inside.
    `clearance` moves every thread surface back by that much (measured square to the surface), for printed fits.
    Returns dict(root, crest, hw_root, hw_crest, major, minor): radii in mm; hw = half the groove width (along
    the axis) at the root and where the groove opens at the crest."""
    cc = clearance / COS30
    minor = d / 2 - H_DEPTH * pitch                     # d1 / 2 = D1 / 2
    if internal:
        root = d / 2 + clearance                        # the groove bottom is the major diameter
        hw = lambda r: pitch / 16 + cc + (d / 2 - r) * TAN30  # noqa: E731
        crest = minor + clearance
        r_lim = d / 2 - (pitch / 2 - LAND * pitch - pitch / 16 - cc) / TAN30
        crest = max(crest, r_lim)
    else:
        root = minor - clearance
        hw = lambda r: pitch / 8 + cc + (r - minor) * TAN30  # noqa: E731
        crest = d / 2 - clearance
        r_lim = minor + (pitch / 2 - LAND * pitch - pitch / 8 - cc) / TAN30
        crest = min(crest, r_lim)
    if hw(root) <= 1e-6 or (crest - root) * (-1 if internal else 1) <= 0.05 * pitch:
        raise FeatureError("the clearance is too large for this pitch: no thread would be left", "clearance")
    return {"root": root, "crest": crest, "hw_root": hw(root), "hw_crest": hw(crest), "major": d / 2, "minor": minor}


def pick_size(p, dia, internal):
    """(name, major diameter, pitch) from the dialog, or the standard size that fits a cylinder of `dia`."""
    if p.standard == "custom":
        if p.pitch <= 0 or p.major <= 0:
            raise FeatureError("the pitch and the major diameter must be positive", "pitch")
        if p.pitch > p.major / 2:
            raise FeatureError("the pitch is too coarse for this diameter", "pitch")
        return f"{p.major:g} x {p.pitch:g}", p.major, p.pitch
    key = {"iso_coarse": "size_iso", "iso_fine": "size_isof", "unc": "size_unc", "unf": "size_unf"}[p.standard]
    want = getattr(p, key)
    rows = TABLE[p.standard]
    if want != "auto":
        t = next((t for t in rows if t["name"] == want), None)
        if t is None:
            raise FeatureError(f"unknown thread size '{want}'", key)
        return t["name"], t["d"], t["pitch"]

    def miss(t):
        if not internal:
            return abs(dia - t["d"])
        # a hole is drawn at the tap drill (about d - pitch), at the true minor diameter, or at the nominal size
        return min(abs(dia - (t["d"] - t["pitch"])), abs(dia - (t["d"] - 2 * H_DEPTH * t["pitch"])), abs(dia - t["d"]) + 1e-6)
    best = min(rows, key=miss)
    if miss(best) > 0.2 * best["pitch"] + 0.15:
        near = f"{best['name']} (needs {best['d'] - best['pitch'] if internal else best['d']:.4g} mm)"
        raise FeatureError(f"no {dict(STANDARDS)[p.standard]} size fits a {dia:.4g} mm {'hole' if internal else 'cylinder'}; "
                           f"the nearest is {near}. Pick a size, or use Custom.", key)
    return best["name"], best["d"], best["pitch"]


def _cyl_frame(body, face):
    """Axis, radius, axial range and which ends are open, for a cylindrical face of a solid."""
    i = face_info(face)
    if i["type"] != "cylinder":
        raise FeatureError("a thread needs a cylindrical face (a round rod or a round hole)", "faces")
    o, a = np.array(i["axis"]["origin"]), np.array(i["axis"]["dir"])
    a = a / np.linalg.norm(a)
    u0, u1, v0, v1 = BRepTools.UVBounds_s(face)
    R = i["radius"]
    # inside or outside? compare the face normal with the radial direction at a point of the face
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    q = BRepAdaptor_Surface(face).Value((u0 + u1) / 2, (v0 + v1) / 2)
    pt = np.array([q.X(), q.Y(), q.Z()])
    n = K.face_normal_at(face, pt)
    radial = pt - (o + a * ((pt - o) @ a))
    internal = n is not None and float(n @ radial) < 0
    # an end is "open" when the edge there is a convex corner: the thread can run out past it
    ef = body.edge_faces()
    open_lo = open_hi = False
    tol = max(1e-5, 1e-6 * (v1 - v0))
    for e in topo.edges(face):
        ei = edge_info(e)
        s = float((np.array(ei["centroid"]) - o) @ a)
        if ei["type"] == "line":
            continue
        s0, s1 = float((np.array(ei["start"]) - o) @ a), float((np.array(ei["end"]) - o) @ a)
        at_lo = abs(s0 - v0) < tol and abs(s1 - v0) < tol and abs(s - v0) < tol
        at_hi = abs(s0 - v1) < tol and abs(s1 - v1) < tol and abs(s - v1) < tol
        if not (at_lo or at_hi):
            continue
        if K.edge_convexity(body, e, ef) == "convex":
            open_lo, open_hi = open_lo or at_lo, open_hi or at_hi
    return {"o": o, "a": a, "R": R, "v0": v0, "v1": v1, "internal": internal, "open_lo": open_lo, "open_hi": open_hi}


def _ring(start: Axis, x, pts, fid, role):
    """Revolve a polygon given as (radius, distance along the axis) points fully about the axis."""
    face = K.polygon_face([start.origin + x * r + start.dir * s for r, s in pts])
    t = K.revolve([face], start, 360.0, fid)
    t.names = {h: f"{fid}/{role}" for h in t.names}
    return t


@feature("thread", "Thread", category="Solid", icon="thread", params=[
    P.ref("faces", "Cylindrical faces (rod or hole)", kinds=["face"]),
    P.enum("standard", "Standard", STANDARDS, "iso_coarse"),
    P.enum("size_iso", "Size", _size_opts("iso_coarse"), "auto", show_if={"standard": "iso_coarse"}),
    P.enum("size_isof", "Size", _size_opts("iso_fine"), "auto", show_if={"standard": "iso_fine"}),
    P.enum("size_unc", "Size", _size_opts("unc"), "auto", show_if={"standard": "unc"}),
    P.enum("size_unf", "Size", _size_opts("unf"), "auto", show_if={"standard": "unf"}),
    P.length("major", "Major diameter", "8 mm", min="0.2 mm", show_if={"standard": "custom"}),
    P.length("pitch", "Pitch", "1.25 mm", min="0.05 mm", show_if={"standard": "custom"}),
    P.enum("extent", "Length", [("full", "Full length"), ("blind", "Set length")], "full", style="tabs"),
    P.length("length", "Thread length", "10 mm", min="0.01 mm", show_if={"extent": "blind"}),
    P.length("start_offset", "Start offset", "0 mm", min="0 mm", show_if={"extent": "blind"}),
    P.boolean("flip", "Start from the other end", False),
    P.length("clearance", "Print clearance (per surface)", "0.1 mm", min="0 mm", max="2 mm",
             help="Every thread surface is moved back by this much so printed threads turn freely. "
                  "0.1 to 0.2 mm suits most FDM printers; use 0 for the exact standard profile."),
    P.boolean("chamfer", "Lead-in chamfer", True),
    P.boolean("left", "Left-handed", False),
], description="Cut a real helical thread on a round rod (external) or in a round hole (internal): ISO metric coarse / "
               "fine or UNC / UNF, sized from the diameter, with a print clearance and a lead-in chamfer.")
def thread(ctx, p):
    seen = set()
    info = []
    for ref in p.faces:
        if not isinstance(ref, FaceRef):
            raise FeatureError("select cylindrical faces", "faces")
        body = ctx.body(ref.body.id)
        fr = _cyl_frame(ref.body, ref.face)
        key = (ref.body.id, tuple(np.round(fr["o"] - fr["a"] * (fr["o"] @ fr["a"]), 5)), tuple(np.round(_canon(fr["a"]), 6)),
               round(fr["R"], 6), round(fr["v0"], 5))
        if key in seen:             # the two halves of one split cylinder
            continue
        seen.add(key)
        info.append(_thread_one(ctx, p, body, fr, first=not info))
    if not info:
        raise FeatureError("select a cylindrical face", "faces")
    ctx.info.update(info[0])
    if len(info) > 1:
        ctx.info["threads"] = info


def _thread_one(ctx, p, body, fr, first):
    fid = ctx.fid
    internal, R = fr["internal"], fr["R"]
    name, d, pitch = pick_size(p, 2 * R, internal)
    dm = thread_dims(d, pitch, p.clearance, internal)
    # the start is the top end (or the other one with Flip); t points from the start along the thread
    up = _canon(fr["a"])
    lo, hi = fr["v0"], fr["v1"]
    top_is_hi = float(up @ fr["a"]) > 0
    start_hi = top_is_hi
    if fr["open_lo"] != fr["open_hi"]:          # one open end (the tip of a stud, the mouth of a blind hole): start there
        start_hi = fr["open_hi"]
    if p.flip:
        start_hi = not start_hi
    s_start = hi if start_hi else lo
    t = -fr["a"] if start_hi else fr["a"]
    S = fr["o"] + fr["a"] * s_start
    open_start, open_end = (fr["open_hi"], fr["open_lo"]) if start_hi else (fr["open_lo"], fr["open_hi"])
    face_len = hi - lo
    off = 0.0
    length = face_len
    if p.extent == "blind":
        off = p.start_offset
        if off >= face_len - 1e-9:
            raise FeatureError(f"the start offset is beyond the end of the cylinder ({face_len:.4g} mm long)", "start_offset")
        length = p.length
        if off + length > face_len + 1e-9:
            ctx.warn(f"the thread was shortened to the cylinder ({face_len - off:.4g} mm)")
            length = face_len - off
    s0, s1 = off, off + length
    run_in = open_start and off < 1e-9                  # the groove may run out past an open end
    run_out = open_end and s1 > face_len - 1e-9
    x = K._any_perp(t)
    start = Axis(S, t)
    ctx.info["handles"] = [{"param": "length", "origin": (S + t * off + x * R).tolist(), "dir": t.tolist()}] if p.extent == "blind" else []

    hw_c, hw_r, root, crest = dm["hw_crest"], dm["hw_root"], dm["root"], dm["crest"]
    mode = "cut"
    if internal and R > (dm["minor"] + dm["major"]) / 2 + p.clearance + 1e-9:
        # the hole is drawn at the nominal diameter: the thread ridges are added inside it
        if R > dm["major"] + p.clearance + 0.25 * pitch:
            raise FeatureError(f"the hole ({2 * R:.4g} mm) is too large for {name}: it should be {d - pitch:.4g} mm "
                               f"(tap drill) or at most {d:.4g} mm", "faces")
        mode = "add"
    elif not internal and R < (dm["minor"] + dm["major"]) / 2 - p.clearance - 1e-9:
        raise FeatureError(f"the cylinder ({2 * R:.4g} mm) is too thin for {name}: it should be {d:.4g} mm", "faces")
    elif not internal and R > dm["major"] + 0.5:
        ctx.warn(f"the {2 * R:.4g} mm cylinder is turned down to {name} ({d:.4g} mm) over the threaded length")
    elif internal and R < dm["minor"] - 0.5:
        ctx.warn(f"the {2 * R:.4g} mm hole is opened up for {name} (minor diameter {2 * dm['minor']:.4g} mm) over the threaded length")

    tools = []          # (tool, op)
    over = 1.0
    a_lo, a_hi = s0 - (over if run_in else 0.0), s1 + (over if run_out else 0.0)
    if mode == "cut":
        # stock that is in the way of the crests: a sleeve round a rod, a drill down a hole
        if not internal and R > crest + 1e-6:
            tools.append((K.tube_tool(Axis(S + t * a_lo, t), crest, R + 1.0, a_hi - a_lo, fid, "crest"), "remove"))
        if internal and R < crest - 1e-6:
            tools.append((K.cylinder_tool(Axis(S + t * a_lo, t), crest, a_hi - a_lo, fid, "crest"), "remove"))
        # the groove: its centre line runs from c0 to c1 along the axis
        c0 = s0 - pitch if run_in else s0 + hw_c
        c1 = s1 + pitch if run_out else s1 - hw_c
        if c1 - c0 < 0.25 * pitch:
            raise FeatureError("the thread is shorter than one turn: make it longer", "length")
        m = 0.25 * pitch + 0.2                     # how far the cutter pokes past the crest (straight sided)
        sg = -1.0 if internal else 1.0
        out = crest + sg * m
        if internal:
            out = max(out, 0.02)
        prof = [(root, -hw_r), (crest, -hw_c), (out, -hw_c), (out, hw_c), (crest, hw_c), (root, hw_r)]
        roles = ["flank", "side", "side", "side", "flank", "root"]
        # where the thread stops short of an open end the groove rises out of the material over half a turn
        end_radii = None
        if not run_out and (c1 - c0) / pitch > 1.0:
            lift = (max(R, crest) + 0.02 - root) if not internal else (min(R, crest) - 0.02 - root)
            end_radii = [max(r + lift, 0.01) for r, _ in prof]
        try:
            groove = K.helical_solid(Axis(S + t * c0, t), x, prof, pitch, (c1 - c0) / pitch, fid, roles, left=p.left,
                                     end_radii=end_radii)
        except K.KernelError as e:
            raise FeatureError(f"could not build the {name} thread: {e}") from e
        tools.append((groove, "remove"))
    else:
        base = max(root, R) + 0.05                  # the ridge is rooted a little way into the wall
        wr, wc = pitch / 2 - hw_r, pitch / 2 - hw_c
        prof = [(crest, -wc), (root, -wr), (base, -wr), (base, wr), (root, wr), (crest, wc)]
        roles = ["flank", "side", "side", "side", "flank", "crest"]
        try:
            ridge = K.helical_solid(Axis(S + t * (s0 - pitch), t), x, prof, pitch, (s1 - s0) / pitch + 2, fid, roles, left=p.left)
            clip = K.tube_tool(Axis(S + t * s0, t), max(crest - 0.5, 0.0), base + 0.5, s1 - s0, fid, "clip")
            ridge = K.common_tool(ridge, clip.shape, fid)
            for f in ridge.faces():                 # the flat ends made by the clip
                if ridge.names[hash(f)].startswith(f"{fid}/new"):
                    ridge.names[hash(f)] = f"{fid}/end"
        except K.KernelError as e:
            raise FeatureError(f"could not build the {name} thread: {e}") from e
        tools.append((ridge, "add"))
    if p.chamfer:
        e = 0.05
        depth = abs(crest - root)
        for at, sign, wanted in ((s0, 1.0, run_in), (s1, -1.0, run_out)):
            if not wanted:
                continue
            if depth * 1.2 > (s1 - s0) / 2:
                continue                            # too short to chamfer both ends
            if internal:
                r0 = max(root, R) + 0.05 * pitch            # a countersink from just outside the thread root
                rl = max(min(R, crest) - 0.2, 0.01)
                pts = [(rl, at - sign * e), (r0 + e, at - sign * e), (rl, at + sign * (r0 - rl))]
            else:
                r0 = root - 0.05 * pitch                    # a cone from just inside the thread root
                ro = max(R, crest) + 0.5
                pts = [(r0 - e, at - sign * e), (ro, at - sign * e), (ro, at + sign * (ro - r0))]
            tools.append((_ring(start, x, pts, fid, "chamfer"), "remove"))
    before = K.volume(body.shape)
    par = K.PARALLEL_BOOLEANS
    K.PARALLEL_BOOLEANS = True                      # many helical faces: this is the one boolean worth threading
    try:
        # material is added before anything is cut, so a chamfer also trims added ridges
        for tool, op in sorted(tools, key=lambda q: q[1] != "add"):
            ctx.apply(tool, op, [body.id])
    finally:
        K.PARALLEL_BOOLEANS = par
    after = ctx.bodies.get(body.id)
    if after is None or abs(K.volume(after.shape) - before) < 1e-9:
        raise FeatureError("the thread did not change the part")
    return {"designation": name + (" LH" if p.left else ""), "type": "internal" if internal else "external", "mode": mode,
            "major_diameter": round(d, 5), "pitch": round(pitch, 5), "minor_diameter": round(2 * dm["minor"], 5),
            "crest_diameter": round(2 * crest, 5), "root_diameter": round(2 * root, 5),
            "length": round(s1 - s0, 5), "turns": round((s1 - s0) / pitch, 3)}


# --------------------------------------------------------------------------- helix
@feature("helix", "Helix", category="Construct", icon="helix", params=[
    P.ref("base", "Cylinder or cone face, circular edge, or axis", kinds=["face", "edge", "skedge", "axis"], max=1),
    P.length("diameter", "Diameter (0 = from the selection)", "0 mm", min="0 mm"),
    P.enum("mode", "Defined by", [("height_pitch", "Height and pitch"), ("height_turns", "Height and turns"),
                                  ("turns_pitch", "Turns and pitch")], "height_pitch"),
    P.length("height", "Height", "20 mm", min="0.001 mm", show_if={"mode": ["height_pitch", "height_turns"]}),
    P.length("pitch", "Pitch", "5 mm", min="0.001 mm", show_if={"mode": ["height_pitch", "turns_pitch"]}),
    P.number("turns", "Turns", 4.0, min=0.01, max=2000, show_if={"mode": ["height_turns", "turns_pitch"]}),
    P.angle("start_angle", "Start angle", "0 deg"),
    P.length("offset", "Start offset along the axis", "0 mm"),
    P.angle("taper", "Taper angle (cone)", "0 deg", min="-80 deg", max="80 deg"),
    P.boolean("left", "Left-handed", False),
    P.boolean("flip", "Opposite direction", False),
], description="A helix curve round a cylinder, a circle or an axis: the path for sweeping springs, coils and custom "
               "threads (select its edge as the Sweep path).")
def helix(ctx, p):
    r = p.base[0]
    radius = None
    if isinstance(r, FaceRef):
        i = r.info
        if i["type"] not in ("cylinder", "cone"):
            raise FeatureError("select a cylindrical or conical face, a circular edge, or an axis", "base")
        o, a = np.array(i["axis"]["origin"]), np.array(i["axis"]["dir"])
        a = _canon(a / np.linalg.norm(a))
        # start at the lower end of the face
        bb = np.array(i["bbox"])
        cs = np.array([[bb[x][0], bb[y][1], bb[z][2]] for x in (0, 1) for y in (0, 1) for z in (0, 1)])
        s = ((cs - o) @ a)
        o = o + a * (s.max() if p.flip else s.min())
        if i["type"] == "cylinder":
            radius = i["radius"]
    elif isinstance(r, (EdgeRef, SkEdgeRef)):
        i = r.info
        if i["type"] == "circle":
            o, a, radius = np.array(i["center"]), np.array(i["axis"]), i["radius"]
        elif i["type"] == "line":
            o, a = np.array(i["start"]), np.array(i["dir"])
        else:
            raise FeatureError("select a circular edge, a straight edge, a cylinder or an axis", "base")
        a = _canon(a / np.linalg.norm(a))
    else:
        ax = ctx.axis_of(r)
        o, a = ax.origin, ax.dir
    if p.flip:
        a = -a
    if p.diameter > 1e-9:
        radius = p.diameter / 2
    if radius is None:
        raise FeatureError("give the helix a diameter (the selection has none)", "diameter")
    if p.mode == "height_pitch":
        height, pitch = p.height, p.pitch
    elif p.mode == "height_turns":
        height, pitch = p.height, p.height / p.turns
    else:
        height, pitch = p.turns * p.pitch, p.pitch
    turns = height / pitch
    if turns > 2000:
        raise FeatureError(f"{turns:.0f} turns is too many: use a larger pitch", "pitch")
    if abs(p.taper) > 1e-9 and radius + height * math.tan(math.radians(p.taper)) <= 1e-6:
        raise FeatureError("the taper closes the helix to a point before its end", "taper")
    o = o + a * p.offset
    if p.mode != "turns_pitch":
        ctx.info["handles"] = [{"param": "height", "origin": o.tolist(), "dir": a.tolist()}]
    x = K._any_perp(a)
    try:
        wire = K.helix_wire(Axis(o, a), x, radius, pitch, turns, left=p.left, taper_deg=p.taper, a0=math.radians(p.start_angle))
    except K.KernelError as e:
        raise FeatureError(str(e)) from e
    ctx.add_body(wire, name=ctx.feature.get("name") or "Helix", kind="curve", tags={"no_merge": True, "curve": "helix"})
    length = turns * math.hypot(2 * math.pi * radius, pitch) if abs(p.taper) < 1e-9 else sum(K._edge_len(e) for e in topo.edges(wire))
    ctx.info.update(turns=round(turns, 4), pitch=round(pitch, 5), height=round(height, 5), diameter=round(2 * radius, 5),
                    length=round(length, 4))
