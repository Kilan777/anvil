"""Hole recognition for callouts and hole tables: cylindrical (and conical) faces that enclose air.

    stacks(session, item) -> [stack]         one per hole axis, in the part's own coordinates, cached per geometry revision
    stack = {"o": point on the axis, "d": axis direction (unit), "parts": [part, ...] sorted by diameter, "sig": hashable}
    part  = {"type": "cyl", "r", "t0", "t1" (along d from o), "open": [bool, bool], "through": bool, "depth", "faces": [face index]}
          | {"type": "cone", "r", "angle" (included, degrees), "t0", "t1", "faces": [...]}
"""
from __future__ import annotations

import math

import numpy as np
from OCP.BRepAdaptor import BRepAdaptor_Surface
from OCP.BRepClass3d import BRepClass3d_SolidClassifier
from OCP.BRepLProp import BRepLProp_SLProps
from OCP.GeomAbs import GeomAbs_Cone, GeomAbs_Cylinder
from OCP.gp import gp_Pnt
from OCP.TopAbs import TopAbs_IN, TopAbs_REVERSED


def _canon(d):
    d = np.asarray(d, float)
    for c in d:
        if abs(c) > 1e-9:
            return d if c > 0 else -d
    return d


def _perp(d):
    a = np.array([1.0, 0, 0]) if abs(d[0]) < 0.9 else np.array([0, 1.0, 0])
    x = a - (a @ d) * d
    x /= np.linalg.norm(x)
    return x, np.cross(d, x)


class _Inside:
    """Point-in-solid tests against one shape (the classifier is built once)."""

    def __init__(self, shape):
        self.shape = shape
        self.cl = None

    def __call__(self, p) -> bool:
        try:
            if self.cl is None:
                self.cl = BRepClass3d_SolidClassifier(self.shape)
            self.cl.Perform(gp_Pnt(*[float(v) for v in p]), 1e-7)
            return self.cl.State() == TopAbs_IN
        except Exception:  # noqa: BLE001
            return False


def stacks(session, item) -> list:
    from .model import _cache, _put
    cache = _cache(session)["holes"]
    hit = cache.get(item.rev)
    if hit is not None:
        return hit
    body = item.body
    groups = {}
    for i, f in enumerate(body.faces()):
        sa = BRepAdaptor_Surface(f)
        t = sa.GetType()
        if t not in (GeomAbs_Cylinder, GeomAbs_Cone):
            continue
        u0, u1, v0, v1 = sa.FirstUParameter(), sa.LastUParameter(), sa.FirstVParameter(), sa.LastVParameter()
        if not all(math.isfinite(x) for x in (u0, u1, v0, v1)):
            continue
        g = sa.Cylinder() if t == GeomAbs_Cylinder else sa.Cone()
        ax = g.Axis()
        loc = np.array([ax.Location().X(), ax.Location().Y(), ax.Location().Z()])
        d0 = np.array([ax.Direction().X(), ax.Direction().Y(), ax.Direction().Z()])
        # does the face look at its own axis (a hole) or away from it (a boss)?
        try:
            pr = BRepLProp_SLProps(sa, (u0 + u1) / 2, (v0 + v1) / 2, 1, 1e-7)
            if not pr.IsNormalDefined():
                continue
            n = pr.Normal()
            nn = np.array([n.X(), n.Y(), n.Z()]) * (-1.0 if f.Orientation() == TopAbs_REVERSED else 1.0)
            p = pr.Value()
            pp = np.array([p.X(), p.Y(), p.Z()])
        except Exception:  # noqa: BLE001
            continue
        radial = (pp - loc) - ((pp - loc) @ d0) * d0
        if nn @ radial >= 0:
            continue
        d = _canon(d0)
        sgn = 1.0 if d @ d0 > 0 else -1.0
        o = loc - (loc @ d) * d                         # the point of the axis nearest the origin
        base = (loc - o) @ d
        if t == GeomAbs_Cylinder:
            ta, tb = base + sgn * v0, base + sgn * v1
            key = (tuple(np.round(o, 5)), tuple(np.round(d, 7)), "cyl", round(g.Radius(), 6))
            ent = groups.setdefault(key, {"type": "cyl", "o": o, "d": d, "r": float(g.Radius()), "t0": min(ta, tb), "t1": max(ta, tb), "sweep": 0.0, "faces": []})
        else:
            semi = g.SemiAngle()
            ta, tb = base + sgn * v0 * math.cos(semi), base + sgn * v1 * math.cos(semi)
            ra, rb = abs(g.RefRadius() + v0 * math.sin(semi)), abs(g.RefRadius() + v1 * math.sin(semi))
            key = (tuple(np.round(o, 5)), tuple(np.round(d, 7)), "cone", round(max(ra, rb), 6), round(min(ta, tb), 5))
            ent = groups.setdefault(key, {"type": "cone", "o": o, "d": d, "r": float(max(ra, rb)), "rmin": float(min(ra, rb)),
                                          "angle": abs(math.degrees(semi)) * 2, "t0": min(ta, tb), "t1": max(ta, tb), "sweep": 0.0, "faces": []})
        ent["t0"], ent["t1"] = min(ent["t0"], ta, tb), max(ent["t1"], ta, tb)
        ent["sweep"] += u1 - u0
        ent["faces"].append(i)
    by_axis = {}
    inside = _Inside(body.shape)
    ends = {}                       # holes with the same direction, size and end planes share one open / closed test
    for key, ent in groups.items():
        if ent["sweep"] < 2 * math.pi - 1e-6:           # not all the way round: a fillet or the end of a slot
            continue
        ent.pop("sweep")
        if ent["type"] == "cyl":
            ek = (key[1], round(ent["r"], 6), round(ent["t0"], 5), round(ent["t1"], 5))
            if ek not in ends:
                x, y = _perp(ent["d"])
                rr = ent["r"] - min(0.02 * ent["r"], 0.02)
                res = []
                for t_end, s in ((ent["t0"], -1.0), (ent["t1"], 1.0)):
                    c = ent["o"] + ent["d"] * (t_end + s * 0.01)
                    n_in = sum(inside(c + rr * (math.cos(a) * x + math.sin(a) * y)) for a in (0.3, 1.87, 3.44, 5.01))
                    res.append(n_in < 3)
                ends[ek] = res
            ent["open"] = list(ends[ek])
            ent["through"] = all(ent["open"])
            ent["depth"] = ent["t1"] - ent["t0"]
        by_axis.setdefault(key[:2], []).append(ent)
    out = []
    for (_o, _d), parts in by_axis.items():
        cyls = sorted((p for p in parts if p["type"] == "cyl"), key=lambda p: p["r"])
        if not cyls:
            continue
        cones = sorted((p for p in parts if p["type"] == "cone"), key=lambda p: p["r"])
        # a cone that only narrows to the drill point of a blind hole is not a countersink
        cones = [c for c in cones if c["r"] > cyls[0]["r"] + 1e-6]
        allp = cyls + cones
        sig = tuple((p["type"], round(p["r"], 4), round(p.get("depth", 0.0), 3) if not p.get("through") else -1.0, round(p.get("angle", 0.0), 2)) for p in allp)
        out.append({"o": cyls[0]["o"], "d": cyls[0]["d"], "parts": allp, "sig": sig})
    return _put(cache, item.rev, out, 400)


def stack_of_face(stacks_: list, face_index: int):
    for s in stacks_:
        for p in s["parts"]:
            if face_index in p["faces"]:
                return s
    return None


def stack_on_axis(stacks_: list, point, direction, tol=1e-4):
    """The hole whose axis passes through point along direction (part coordinates)."""
    p, d = np.asarray(point, float), np.asarray(direction, float)
    for s in stacks_:
        if abs(abs(s["d"] @ d) - 1.0) > 1e-7:
            continue
        v = p - s["o"]
        if np.linalg.norm(v - (v @ s["d"]) * s["d"]) < tol:
            return s
    return None


def count_like(stacks_: list, stack) -> int:
    return sum(1 for s in stacks_ if s["sig"] == stack["sig"] and abs(abs(s["d"] @ stack["d"]) - 1.0) < 1e-7)


def callout_lines(stack, count: int, fmt) -> list:
    """Text lines of a hole callout.  fmt(mm) formats a length in the document unit."""
    lines = []
    for n, p in enumerate(stack["parts"]):
        if p["type"] == "cone":
            lines.append(f"CSK Ø{fmt(2 * p['r'])} x {round(p['angle'], 1):g}°")
            continue
        size = f"Ø{fmt(2 * p['r'])}"
        if n == 0:
            lines.append(f"{size} THRU" if p["through"] else f"{size} x {fmt(p['depth'])} DEEP")
        elif p["through"]:
            lines.append(f"{size} THRU")
        else:
            lines.append(f"CBORE {size} x {fmt(p['depth'])} DEEP")
    if count > 1 and lines:
        lines[0] = f"{count}x {lines[0]}"
    return lines
