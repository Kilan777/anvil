"""OpenCascade helpers for sheet metal: bend and wall solids with named faces, and finding the wall an edge is on."""
from __future__ import annotations

import math

import numpy as np
from OCP.BRepAdaptor import BRepAdaptor_Curve, BRepAdaptor_Surface
from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace, BRepBuilderAPI_MakePolygon
from OCP.BRepClass import BRepClass_FaceClassifier
from OCP.BRepGProp import BRepGProp
from OCP.BRepPrimAPI import BRepPrimAPI_MakePrism, BRepPrimAPI_MakeRevol
from OCP.GProp import GProp_GProps
from OCP.GeomAbs import GeomAbs_Cylinder, GeomAbs_Line, GeomAbs_Plane
from OCP.TopAbs import TopAbs_IN, TopAbs_ON, TopAbs_REVERSED
from OCP.gp import gp_Ax1, gp_Dir, gp_Pnt, gp_Vec

from .. import kernel as K
from .. import topo
from ..geom import unit


def _np(p):
    return np.array([p.X(), p.Y(), p.Z()])


def plane_of_face(face):
    """(outward normal, a point) of a planar face, else None."""
    ad = BRepAdaptor_Surface(face)
    if ad.GetType() != GeomAbs_Plane:
        return None
    pl = ad.Plane()
    n = _np(pl.Axis().Direction())
    if not pl.Direct():
        n = -n
    if face.Orientation() == TopAbs_REVERSED:
        n = -n
    return n, _np(pl.Location())


def centroid(shape):
    g = GProp_GProps()
    BRepGProp.SurfaceProperties_s(shape, g)
    return _np(g.CentreOfMass())


def area(shape):
    g = GProp_GProps()
    BRepGProp.SurfaceProperties_s(shape, g)
    return abs(g.Mass())


def face_state(face, p, tol=1e-6) -> str:
    """'in' | 'on' | 'out' for a point in the face's surface."""
    s = BRepClass_FaceClassifier(face, gp_Pnt(*[float(x) for x in p]), tol).State()
    return "in" if s == TopAbs_IN else "on" if s == TopAbs_ON else "out"


def polygon_face(pts3d):
    mk = BRepBuilderAPI_MakePolygon()
    for p in pts3d:
        mk.Add(gp_Pnt(*[float(x) for x in p]))
    mk.Close()
    return BRepBuilderAPI_MakeFace(mk.Wire(), True).Face()


def prism_tool(pts3d, vec, prefix: str, roles: list, cap0="in", cap1="out") -> K.Tool:
    """A polygon (3D points in one plane) swept along vec.  roles[i] names the side swept from the edge
    pts[i] -> pts[i + 1]; the polygon's own face is `cap0`, the far one `cap1`."""
    pts = [np.asarray(p, float) for p in pts3d]
    vec = np.asarray(vec, float)
    mk = BRepPrimAPI_MakePrism(polygon_face(pts), gp_Vec(*vec), True)
    mk.Build()
    s = mk.Shape()
    names = {}
    d = unit(vec)
    mids = [(pts[i] + pts[(i + 1) % len(pts)]) / 2 + vec / 2 for i in range(len(pts))]
    c0 = sum(pts) / len(pts)
    for f in topo.faces(s):
        pn = plane_of_face(f)
        c = centroid(f)
        if pn is not None and abs(abs(float(pn[0] @ d)) - 1) < 1e-9:
            names[hash(f)] = f"{prefix}/{cap0 if abs(float((c - c0) @ d)) < np.linalg.norm(vec) / 2 else cap1}"
            continue
        i = int(np.argmin([np.linalg.norm(c - m) for m in mids]))
        names[hash(f)] = f"{prefix}/{roles[i]}"
    return K.Tool(s, names)


def bend_tool(c, w, radial0, r_in, r_out, u0, u1, theta, prefix: str) -> K.Tool:
    """The solid of a bend: the rectangle (u0..u1 along the axis, r_in..r_out from it) turned about the axis
    (point c, direction w) by theta, starting in the direction radial0.  Faces: in, out (the two cylinders),
    e0, e1 (the ends at u0 / u1), j0, j1 (where the walls join)."""
    c, w, radial0 = np.asarray(c, float), unit(w), unit(radial0)
    r_in = max(r_in, 0.0)
    pts = [c + u0 * w + r_in * radial0, c + u1 * w + r_in * radial0, c + u1 * w + r_out * radial0, c + u0 * w + r_out * radial0]
    mk = BRepPrimAPI_MakeRevol(polygon_face(pts), gp_Ax1(gp_Pnt(*c), gp_Dir(*w)), float(theta), True)
    mk.Build()
    if not mk.IsDone():
        raise K.KernelError("could not build the bend")
    s = mk.Shape()
    names = {}
    e = np.cross(w, radial0)
    for f in topo.faces(s):
        ad = BRepAdaptor_Surface(f)
        if ad.GetType() == GeomAbs_Cylinder:
            names[hash(f)] = f"{prefix}/{'in' if abs(ad.Cylinder().Radius() - r_in) < abs(ad.Cylinder().Radius() - r_out) else 'out'}"
            continue
        pn = plane_of_face(f)
        cf = centroid(f)
        if pn is not None and abs(abs(float(pn[0] @ w)) - 1) < 1e-9:
            names[hash(f)] = f"{prefix}/{'e0' if abs(float((cf - c) @ w) - u0) < abs(float((cf - c) @ w) - u1) else 'e1'}"
            continue
        v = cf - c
        ph = math.atan2(float(v @ e), float(v @ radial0))
        if ph < -1e-7:
            ph += 2 * math.pi
        names[hash(f)] = f"{prefix}/{'j0' if ph < theta / 2 else 'j1'}"
    return K.Tool(s, names)


def revolve_faces_tool(faces, c, w, theta, prefix: str, r_in: float, r_out: float) -> K.Tool:
    """Faces (the cross-section of a wall) turned about an axis: the bend of the Bend feature."""
    sols, names = [], {}
    for f in faces:
        mk = BRepPrimAPI_MakeRevol(f, gp_Ax1(gp_Pnt(*[float(x) for x in c]), gp_Dir(*[float(x) for x in w])), float(theta), True)
        mk.Build()
        if not mk.IsDone():
            raise K.KernelError("could not build the bend")
        s = mk.Shape()
        for g in topo.faces(s):
            ad = BRepAdaptor_Surface(g)
            if ad.GetType() == GeomAbs_Cylinder:
                R = ad.Cylinder().Radius()
                names[hash(g)] = f"{prefix}/{'in' if abs(R - r_in) < abs(R - r_out) else 'out'}"
            else:
                names[hash(g)] = f"{prefix}/side"
        sols.append(s)
    return K.Tool(sols[0] if len(sols) == 1 else K.compound(sols), names)


# --------------------------------------------------------------------------- where an edge sits on a wall
def edge_site(body, edge, t: float):
    """For a straight edge along the side of a sheet-metal wall: the skin face it borders, the side (thickness)
    face, their outward normals and the edge's end points.  Returns None when the edge is not such an edge."""
    ad = BRepAdaptor_Curve(edge)
    if ad.GetType() != GeomAbs_Line:
        return None
    p0, p1 = _np(ad.Value(ad.FirstParameter())), _np(ad.Value(ad.LastParameter()))
    fs = body.edge_faces().get(hash(edge), [])
    if len(fs) != 2:
        return None
    pm = (p0 + p1) / 2
    best = None
    for S, D in ((fs[0], fs[1]), (fs[1], fs[0])):
        ps, pd = plane_of_face(S), plane_of_face(D)
        if ps is None or pd is None:
            continue
        ns, nd = ps[0], pd[0]
        if abs(float(ns @ nd)) > 1e-6:
            continue
        # the side face is exactly one thickness tall under the edge
        if face_state(D, pm - ns * (t / 2)) != "in" or face_state(D, pm - ns * (t + max(1e-3, t * 1e-3))) != "out":
            continue
        if face_state(D, pm - ns * t, 1e-5) == "out":
            continue
        a = area(S)
        if best is None or a > best[0]:
            best = (a, {"skin": S, "side": D, "n": ns, "e": nd, "p0": p0, "p1": p1})
    return best[1] if best else None


def skin_under(body, point, normal, t: float, tol=1e-5):
    """The planar face of the body containing `point` with outward normal `normal` (a skin of a wall)."""
    for f in body.faces():
        pn = plane_of_face(f)
        if pn is None or float(pn[0] @ normal) < 1 - 1e-7 or abs(float((np.asarray(point) - pn[1]) @ pn[0])) > tol:
            continue
        if face_state(f, point, 1e-5) != "out":
            return f
    return None
