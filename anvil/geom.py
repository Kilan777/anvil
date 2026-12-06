"""Small geometry layer over OCP / build123d: planes, axes, transforms, measurements."""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np
from OCP.gp import gp_Pnt, gp_Dir, gp_Vec, gp_Ax1, gp_Ax2, gp_Ax3, gp_Pln, gp_Trsf, gp_Circ
from OCP.BRepAdaptor import BRepAdaptor_Surface, BRepAdaptor_Curve
from OCP.GeomAbs import (GeomAbs_Plane, GeomAbs_Cylinder, GeomAbs_Cone, GeomAbs_Sphere, GeomAbs_Torus,
                         GeomAbs_BSplineSurface, GeomAbs_Line, GeomAbs_Circle, GeomAbs_BezierSurface,
                         GeomAbs_SurfaceOfRevolution, GeomAbs_SurfaceOfExtrusion, GeomAbs_OffsetSurface,
                         GeomAbs_Ellipse, GeomAbs_BSplineCurve)
from OCP.GProp import GProp_GProps
from OCP.BRepGProp import BRepGProp
from OCP.TopAbs import TopAbs_REVERSED
from OCP.BRepBndLib import BRepBndLib
from OCP.Bnd import Bnd_Box
from OCP.BRepExtrema import BRepExtrema_DistShapeShape

SURF_NAMES = {GeomAbs_Plane: "plane", GeomAbs_Cylinder: "cylinder", GeomAbs_Cone: "cone", GeomAbs_Sphere: "sphere",
              GeomAbs_Torus: "torus", GeomAbs_BSplineSurface: "bspline", GeomAbs_BezierSurface: "bezier",
              GeomAbs_SurfaceOfRevolution: "revolution", GeomAbs_SurfaceOfExtrusion: "extrusion",
              GeomAbs_OffsetSurface: "offset"}
CURVE_NAMES = {GeomAbs_Line: "line", GeomAbs_Circle: "circle", GeomAbs_Ellipse: "ellipse", GeomAbs_BSplineCurve: "bspline"}


def v3(x):
    return np.asarray(x, float).reshape(3)


def unit(x):
    x = v3(x)
    n = np.linalg.norm(x)
    return x / n if n > 1e-15 else x


@dataclass
class Plane:
    origin: np.ndarray
    x: np.ndarray
    normal: np.ndarray
    name: str = ""

    def __post_init__(self):
        self.origin = v3(self.origin)
        self.normal = unit(self.normal)
        x = v3(self.x)
        x = x - np.dot(x, self.normal) * self.normal
        if np.linalg.norm(x) < 1e-9:
            x = _perp(self.normal)
        self.x = unit(x)

    @property
    def y(self):
        return np.cross(self.normal, self.x)

    def to_world(self, u, v, w=0.0):
        return self.origin + u * self.x + v * self.y + w * self.normal

    def to_local(self, p):
        d = v3(p) - self.origin
        return np.array([d @ self.x, d @ self.y, d @ self.normal])

    def gp_ax3(self):
        return gp_Ax3(gp_Pnt(*self.origin), gp_Dir(*self.normal), gp_Dir(*self.x))

    def gp_ax2(self):
        return gp_Ax2(gp_Pnt(*self.origin), gp_Dir(*self.normal), gp_Dir(*self.x))

    def gp_pln(self):
        return gp_Pln(self.gp_ax3())

    def offset(self, d):
        return Plane(self.origin + d * self.normal, self.x, self.normal, self.name)

    def flipped(self):
        return Plane(self.origin, self.x, -self.normal, self.name)

    def transformed(self, T: np.ndarray):
        return Plane(apply_T(T, self.origin), apply_R(T, self.x), apply_R(T, self.normal), self.name)

    def to_json(self):
        return {"origin": self.origin.tolist(), "x": self.x.tolist(), "normal": self.normal.tolist(), "name": self.name}

    @staticmethod
    def from_json(d):
        return Plane(d["origin"], d["x"], d["normal"], d.get("name", ""))

    def T(self):
        """4x4 local->world."""
        M = np.eye(4)
        M[:3, 0], M[:3, 1], M[:3, 2], M[:3, 3] = self.x, self.y, self.normal, self.origin
        return M


def _perp(n):
    n = unit(n)
    a = np.array([1.0, 0, 0]) if abs(n[0]) < 0.9 else np.array([0, 1.0, 0])
    return unit(a - (a @ n) * n)


STD_PLANES = {
    "top": Plane([0, 0, 0], [1, 0, 0], [0, 0, 1], "Top"),
    "front": Plane([0, 0, 0], [1, 0, 0], [0, -1, 0], "Front"),
    "right": Plane([0, 0, 0], [0, 1, 0], [1, 0, 0], "Right"),
}


@dataclass
class Axis:
    origin: np.ndarray
    dir: np.ndarray

    def __post_init__(self):
        self.origin = v3(self.origin)
        self.dir = unit(self.dir)

    def gp_ax1(self):
        return gp_Ax1(gp_Pnt(*self.origin), gp_Dir(*self.dir))


STD_AXES = {"x": Axis([0, 0, 0], [1, 0, 0]), "y": Axis([0, 0, 0], [0, 1, 0]), "z": Axis([0, 0, 0], [0, 0, 1])}


# ------------------------------------------------------------------------- transforms (4x4 numpy)
def T_translate(v):
    M = np.eye(4)
    M[:3, 3] = v3(v)
    return M


def T_rotate(axis: Axis, deg):
    a = math.radians(deg)
    k = axis.dir
    K = np.array([[0, -k[2], k[1]], [k[2], 0, -k[0]], [-k[1], k[0], 0]])
    R = np.eye(3) + math.sin(a) * K + (1 - math.cos(a)) * (K @ K)
    M = np.eye(4)
    M[:3, :3] = R
    M[:3, 3] = axis.origin - R @ axis.origin
    return M


def T_mirror(plane: Plane):
    n = plane.normal
    R = np.eye(3) - 2 * np.outer(n, n)
    M = np.eye(4)
    M[:3, :3] = R
    M[:3, 3] = plane.origin - R @ plane.origin
    return M


def apply_T(T, p):
    return (T @ np.append(v3(p), 1.0))[:3]


def apply_R(T, d):
    return T[:3, :3] @ v3(d)


def gp_trsf(T: np.ndarray) -> gp_Trsf:
    t = gp_Trsf()
    t.SetValues(T[0, 0], T[0, 1], T[0, 2], T[0, 3],
                T[1, 0], T[1, 1], T[1, 2], T[1, 3],
                T[2, 0], T[2, 1], T[2, 2], T[2, 3])
    return t


def transform_shape(shape, T: np.ndarray, copy=True):
    from OCP.BRepBuilderAPI import BRepBuilderAPI_Transform, BRepBuilderAPI_GTransform
    from OCP.gp import gp_GTrsf
    det = np.linalg.det(T[:3, :3])
    tr = gp_trsf(T)
    b = BRepBuilderAPI_Transform(shape, tr, copy)
    return b.Shape()


# ------------------------------------------------------------------------- measurements
def face_info(face) -> dict:
    """Type, area, centroid, normal (plane), axis/radius (cylinder/cone/sphere) for a TopoDS_Face."""
    ad = BRepAdaptor_Surface(face)
    st = ad.GetType()
    props = GProp_GProps()
    BRepGProp.SurfaceProperties_s(face, props)
    c = props.CentreOfMass()
    info = {"type": SURF_NAMES.get(st, "other"), "area": props.Mass(), "centroid": [c.X(), c.Y(), c.Z()]}
    rev = face.Orientation() == TopAbs_REVERSED
    if st == GeomAbs_Plane:
        pl = ad.Plane()
        n = pl.Axis().Direction()
        nn = np.array([n.X(), n.Y(), n.Z()])
        if rev:
            nn = -nn
        o = pl.Location()
        info["normal"] = nn.tolist()
        info["origin"] = [o.X(), o.Y(), o.Z()]
        xd = pl.XAxis().Direction()
        info["xdir"] = [xd.X(), xd.Y(), xd.Z()]
    elif st in (GeomAbs_Cylinder, GeomAbs_Cone):
        g = ad.Cylinder() if st == GeomAbs_Cylinder else ad.Cone()
        ax = g.Axis()
        d, o = ax.Direction(), ax.Location()
        info["axis"] = {"origin": [o.X(), o.Y(), o.Z()], "dir": [d.X(), d.Y(), d.Z()]}
        if st == GeomAbs_Cylinder:
            info["radius"] = g.Radius()
        else:
            info["radius"] = g.RefRadius()
            info["half_angle"] = math.degrees(g.SemiAngle())
    elif st == GeomAbs_Sphere:
        s = ad.Sphere()
        o = s.Location()
        info["center"] = [o.X(), o.Y(), o.Z()]
        info["radius"] = s.Radius()
    elif st == GeomAbs_Torus:
        t = ad.Torus()
        ax = t.Axis()
        d, o = ax.Direction(), ax.Location()
        info["axis"] = {"origin": [o.X(), o.Y(), o.Z()], "dir": [d.X(), d.Y(), d.Z()]}
        info["radius"] = t.MajorRadius()
        info["minor_radius"] = t.MinorRadius()
    if "normal" not in info:
        # normal at the middle of the uv range
        from OCP.BRepLProp import BRepLProp_SLProps
        u = (ad.FirstUParameter() + ad.LastUParameter()) / 2
        v = (ad.FirstVParameter() + ad.LastVParameter()) / 2
        try:
            pr = BRepLProp_SLProps(ad, u, v, 1, 1e-6)
            if pr.IsNormalDefined():
                n = pr.Normal()
                nn = np.array([n.X(), n.Y(), n.Z()]) * (-1 if rev else 1)
                info["mid_normal"] = nn.tolist()
        except Exception:  # noqa: BLE001
            pass
    bb = bbox(face)
    info["bbox"] = bb
    return info


def edge_info(edge) -> dict:
    ad = BRepAdaptor_Curve(edge)
    ct = ad.GetType()
    props = GProp_GProps()
    BRepGProp.LinearProperties_s(edge, props)
    c = props.CentreOfMass()
    p0 = ad.Value(ad.FirstParameter())
    p1 = ad.Value(ad.LastParameter())
    info = {"type": CURVE_NAMES.get(ct, "other"), "length": props.Mass(), "centroid": [c.X(), c.Y(), c.Z()],
            "start": [p0.X(), p0.Y(), p0.Z()], "end": [p1.X(), p1.Y(), p1.Z()]}
    if ct == GeomAbs_Line:
        d = ad.Line().Direction()
        info["dir"] = [d.X(), d.Y(), d.Z()]
    elif ct == GeomAbs_Circle:
        ci = ad.Circle()
        o = ci.Location()
        d = ci.Axis().Direction()
        info["center"] = [o.X(), o.Y(), o.Z()]
        info["axis"] = [d.X(), d.Y(), d.Z()]
        info["radius"] = ci.Radius()
    return info


def vertex_point(v):
    from OCP.BRep import BRep_Tool
    p = BRep_Tool.Pnt_s(v)
    return [p.X(), p.Y(), p.Z()]


def bbox(shape, tight=False):
    b = Bnd_Box()
    if tight:
        BRepBndLib.AddOptimal_s(shape, b, False, False)
    else:
        BRepBndLib.Add_s(shape, b, False)
    if b.IsVoid():
        return None
    x0, y0, z0, x1, y1, z1 = (b.GetXMin(), b.GetYMin(), b.GetZMin(), b.GetXMax(), b.GetYMax(), b.GetZMax())
    return [[x0, y0, z0], [x1, y1, z1]]


def mass_props(shape, density_kg_m3=None):
    props = GProp_GProps()
    BRepGProp.VolumeProperties_s(shape, props)
    c = props.CentreOfMass()
    vol = props.Mass()  # mm^3
    sp = GProp_GProps()
    BRepGProp.SurfaceProperties_s(shape, sp)
    out = {"volume_mm3": vol, "area_mm2": sp.Mass(), "com": [c.X(), c.Y(), c.Z()]}
    if density_kg_m3:
        out["mass_kg"] = vol * 1e-9 * density_kg_m3
        I = props.MatrixOfInertia()
        out["inertia_kg_mm2"] = [[I.Value(i, j) * 1e-9 * density_kg_m3 for j in (1, 2, 3)] for i in (1, 2, 3)]
    return out


def distance(a, b):
    d = BRepExtrema_DistShapeShape(a, b)
    d.Perform()
    if not d.IsDone():
        return None
    p1, p2 = d.PointOnShape1(1), d.PointOnShape2(1)
    return {"distance": d.Value(), "p1": [p1.X(), p1.Y(), p1.Z()], "p2": [p2.X(), p2.Y(), p2.Z()]}


