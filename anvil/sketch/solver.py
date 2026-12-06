"""2D geometric constraint solver for Anvil sketches.

Unknowns: point (x, y) and circle radius r.  Constraints give residual equations;
the solver runs a damped minimum-norm Newton iteration (so unconstrained geometry
moves as little as possible, which is what makes dragging feel right), then
reports degrees of freedom per entity (fully defined vs free) and conflicting
constraints.

Sketch data (canonical form, as stored in the document):
  entities: {id: {"type": "point", "x", "y"}
                 {"type": "line", "a": pid, "b": pid}
                 {"type": "circle", "c": pid, "r": float}
                 {"type": "arc", "c": pid, "a": pid, "b": pid}      # CCW from a to b
                 {"type": "spline", "pts": [pid, ...], "closed": bool}
                 {"type": "ellipse", "c": pid, "a": pid, "b": pid}  # centre, end of one axis, end of the other
                                                                    # (the two axes are kept perpendicular)
                 {"type": "earc", "c", "a", "b", "s": pid, "e": pid}  # elliptical arc: the ellipse c / a / b, counter-
                                                                    # clockwise from s to e (both are kept on the ellipse)
                 {"type": "conic", "a": pid, "b": pid, "p": pid, "rho": 0..1}   # conic from a to b; p is the control point
                                                                    # (the end tangents meet there); rho 0.5 = parabola
                 {"type": "bezier", "pts": [pid, ...]}              # Bezier curve (control points; degree = points - 1).
                                                                    # Optional "deg" + "knots" (flat, clamped) and "w"
                                                                    # (weights) make it a general B-spline (DXF import)
                 {"type": "text", "a": pid, "b": pid, "text", "font", "h": expr, "bold", "italic"}   # outlines of the
                                                                    # letters, baseline from a towards b, height h
                 {"type": "image", "a": pid, "b": pid, "src": data URL, "aspect": h / w, "opacity"}  # reference picture,
                                                                    # lower edge from a to b
             A spline may carry "tan": {point id: handle point id}: the curve leaves that point towards the handle and
             the handle's distance sets how strongly (a tangent handle).
             (+ "construction": bool on any curve, "fixed": bool on points / circles,
                "ref": <model reference> on projected geometry: a point with an edge reference may carry
                "at": "center" | "mid"; a line with a cylinder face reference carries "sil": 1 | -1 (silhouette))}
  constraints: [{"id", "type", refs..., "value": expr}]

Constraint types (a, b are entity ids):
  coincident   point-point, point on line / circle / arc / ellipse / elliptical arc, line-line (collinear),
               circle-circle (same circle)
  horizontal / vertical   a line, or two points a, b
  parallel / perpendicular   two lines
  tangent      line-circle/arc/ellipse, circle/arc-circle/arc; any two curves that meet at an end point (lines, arcs,
               elliptical arcs, conics, Beziers, splines with a tangent handle there) or where an end of one is held on
               the other by a coincident constraint (circle, arc, ellipse)
  normal       a line and a circle / arc (the line runs through the centre); any two curves that meet at an end
               point (their directions there are perpendicular)
  curvature    two curves that meet at an end point continue each other with the same tangent and curvature
               (conic / Bezier ends against lines, arcs, circles, conics, Beziers)
  quadrant     point a sits on quadrant "q" (0..3 = +x, +y, -x, -y of the sketch) of circle / arc b; for an ellipse
               q counts its axis ends (0: a, 1: b, 2: opposite a, 3: opposite b)
  equal        two lines (length), two circles/arcs (radius), two ellipses / elliptical arcs (both semi-axes)
  midpoint     point a at the middle of line / arc b
  symmetric    points a, b mirrored about "line"
  concentric   two circles / arcs / ellipses / elliptical arcs / points
  fix          entity a stays where it is (its variables are frozen)
  distance     point-point, point-line, line-line, point-circle, circle-circle (centres), line-circle (centre).
               With "ea" / "eb" (-1 or 1) the distance is measured to the near (-1) / far (1) side of circle a / b
               instead of its centre (distance to a circle's edge).  With "dia": true the value is twice the distance
               (a diameter dimensioned across a centre line: point-line, line-line, circle-line).
  hdistance / vdistance   two points (optional "sign")
  length       line or arc          radius / diameter   circle or arc
  angle        two lines (optional "ra" / "rb": true measures from the reversed direction of that line)
  pattern      point b = point a moved n times the step from point c to point d (linear sketch pattern)
  rotate       point b = point a turned about point c by n times "value" degrees (circular sketch pattern)
  offset       the gap between a and b equals the gap between c and d (each pair: two parallel lines or two
               concentric circles / arcs); ties the pieces of an offset to one driving distance
Dimensions carry "value" (an expression) and optionally "pos" (label position).  A constraint with
"driven": true is a reference dimension: it is displayed but adds no equation.

Implicit fixed entities: "O" origin point, "X" horizontal axis line, "Y" vertical axis line.

Performance notes: every equation has an analytic gradient (finite differences are only the
fallback), equations are evaluated on plain Python floats, and the sketch is split into
independent blocks (connected components of the constraint graph, cut at fixed variables) that
are solved and analysed separately.  A drag only re-solves the block that contains the dragged
point.
"""
from __future__ import annotations

import math
from operator import itemgetter

import numpy as np

from .. import units

try:        # sparse algebra for big sketches (scipy comes with the FEA side of Anvil; the solver works without it)
    import scipy.sparse as _sp
    import scipy.sparse.linalg as _spl
except Exception:  # noqa: BLE001
    _sp = _spl = None
SPARSE_FROM = 120           # equations in one block from which the Newton step uses sparse matrices

IMPLICIT = {
    "O": {"type": "point", "x": 0.0, "y": 0.0, "fixed": True},
    "X": {"type": "line", "a": "O", "b": "_Xe", "construction": True, "implicit": True},
    "Y": {"type": "line", "a": "O", "b": "_Ye", "construction": True, "implicit": True},
    "_Xe": {"type": "point", "x": 1.0, "y": 0.0, "fixed": True, "hidden": True},
    "_Ye": {"type": "point", "x": 0.0, "y": 1.0, "fixed": True, "hidden": True},
}

DIMENSIONAL = {"distance", "hdistance", "vdistance", "length", "radius", "diameter", "angle"}
CURVES = {"line", "circle", "arc", "spline", "ellipse", "earc", "conic", "bezier"}


def points_of(e) -> list:
    """Ids of the points an entity is built on."""
    t = e.get("type")
    if t == "line":
        return [e["a"], e["b"]]
    if t in ("arc", "ellipse"):
        return [e["c"], e["a"], e["b"]]
    if t == "earc":
        return [e["c"], e["a"], e["b"], e["s"], e["e"]]
    if t == "circle":
        return [e["c"]]
    if t == "spline":
        return list(e.get("pts", [])) + [h for h in (e.get("tan") or {}).values() if h]
    if t == "bezier":
        return list(e.get("pts", []))
    if t == "conic":
        return [e["a"], e["b"], e["p"]]
    if t in ("text", "image"):
        return [e["a"], e["b"]]
    return []


def conic_weight(e) -> float:
    """Weight of the middle pole of a conic (rational quadratic Bezier) for its rho."""
    rho = min(max(float(e.get("rho", 0.5)), 1e-3), 1 - 1e-3)
    return rho / (1.0 - rho)
TWO_PI = 2 * math.pi


class SolveResult(dict):
    pass


# ---------------------------------------------------------------------- BLAS threads
# numpy's OpenBLAS wakes every core for each small factorisation.  Sketch systems are a few hundred unknowns at most,
# where that only costs time, and on a busy machine it is disastrous (a 230x230 solve took over a second instead of
# a millisecond).  The solver therefore runs its linear algebra single-threaded and puts the setting back afterwards.
def _find_blas():
    """(set, get) thread-count functions of every OpenBLAS copy the solver uses: numpy's, and scipy's own one (the
    sparse factorisation of big blocks runs on that)."""
    found = []
    try:
        import ctypes
        import glob
        import os
        site = os.path.join(os.path.dirname(np.__file__), os.pardir)
        for path in glob.glob(os.path.join(site, "numpy.libs", "lib*openblas*.so*")) + glob.glob(os.path.join(site, "scipy.libs", "lib*openblas*.so*")):
            try:
                lib = ctypes.CDLL(path)
            except OSError:
                continue
            for pre, suf in (("scipy_openblas", "64_"), ("scipy_openblas", "_64_"), ("scipy_openblas", ""), ("openblas", ""), ("openblas", "64_")):
                setf = getattr(lib, f"{pre}_set_num_threads{suf}", None)
                getf = getattr(lib, f"{pre}_get_num_threads{suf}", None)
                if setf is not None and getf is not None:
                    setf.argtypes = [ctypes.c_int]
                    getf.restype = ctypes.c_int
                    found.append((setf, getf))
                    break
    except Exception:  # noqa: BLE001
        pass
    return found


_BLAS = _find_blas()


class _single_thread:
    """One BLAS thread for the duration of a solve; whatever was set before (by anyone) is put back afterwards."""

    def __enter__(self):
        self.prev = []
        for setf, getf in _BLAS:
            n = int(getf())
            if n > 1:           # (an overlapping solve in another thread sees 1 here and leaves the setting alone)
                self.prev.append((setf, n))
                setf(1)

    def __exit__(self, *a):
        for setf, n in self.prev:
            setf(n)
        return False


# ---------------------------------------------------------------------- scalar helpers (plain floats)
def _pol(px, py, ax, ay, bx, by):
    """signed distance of point p from the line a->b."""
    dx, dy = bx - ax, by - ay
    L = math.hypot(dx, dy) or 1e-12
    return ((px - ax) * dy - (py - ay) * dx) / L


def _pol_g(px, py, ax, ay, bx, by):
    """gradient of _pol with respect to (px, py, ax, ay, bx, by)."""
    dx, dy = bx - ax, by - ay
    L = math.hypot(dx, dy) or 1e-12
    ux, uy = dx / L, dy / L
    t = ((px - ax) * ux + (py - ay) * uy) / L
    return (uy, -ux, -(1 - t) * uy, (1 - t) * ux, -t * uy, t * ux)


def _unit(dx, dy):
    d = math.hypot(dx, dy)
    if d < 1e-14:
        return 1.0, 0.0, d
    return dx / d, dy / d, d


def _point_on_line(v):
    """signed distance of point (v0,v1) from line (v2,v3)->(v4,v5) (kept for callers of the old API)."""
    return np.array([_pol(*v[:6])])


def _cross_n(v):
    d1 = (v[2] - v[0], v[3] - v[1]); d2 = (v[6] - v[4], v[7] - v[5])
    n = (math.hypot(*d1) * math.hypot(*d2)) or 1e-12
    return (d1[0] * d2[1] - d1[1] * d2[0]) / n


def _cross_n_g(v):
    u1x, u1y, n1 = _unit(v[2] - v[0], v[3] - v[1]); u2x, u2y, n2 = _unit(v[6] - v[4], v[7] - v[5])
    n1 = n1 or 1e-12; n2 = n2 or 1e-12
    c = u1x * u2y - u1y * u2x
    g1x, g1y = (u2y - c * u1x) / n1, (-u2x - c * u1y) / n1
    g2x, g2y = (-u1y - c * u2x) / n2, (u1x - c * u2y) / n2
    return (-g1x, -g1y, g1x, g1y, -g2x, -g2y, g2x, g2y)


def _dot_n(v):
    d1 = (v[2] - v[0], v[3] - v[1]); d2 = (v[6] - v[4], v[7] - v[5])
    n = (math.hypot(*d1) * math.hypot(*d2)) or 1e-12
    return (d1[0] * d2[0] + d1[1] * d2[1]) / n


def _dot_n_g(v):
    u1x, u1y, n1 = _unit(v[2] - v[0], v[3] - v[1]); u2x, u2y, n2 = _unit(v[6] - v[4], v[7] - v[5])
    n1 = n1 or 1e-12; n2 = n2 or 1e-12
    s = u1x * u2x + u1y * u2y
    g1x, g1y = (u2x - s * u1x) / n1, (u2y - s * u1y) / n1
    g2x, g2y = (u1x - s * u2x) / n2, (u1y - s * u2y) / n2
    return (-g1x, -g1y, g1x, g1y, -g2x, -g2y, g2x, g2y)


def _angle(v):
    d1 = (v[2] - v[0], v[3] - v[1]); d2 = (v[6] - v[4], v[7] - v[5])
    return math.atan2(d1[0] * d2[1] - d1[1] * d2[0], d1[0] * d2[0] + d1[1] * d2[1])


def _angle_g(v):
    d1x, d1y, d2x, d2y = v[2] - v[0], v[3] - v[1], v[6] - v[4], v[7] - v[5]
    n1 = (d1x * d1x + d1y * d1y) or 1e-24; n2 = (d2x * d2x + d2y * d2y) or 1e-24
    g1x, g1y = d1y / n1, -d1x / n1
    g2x, g2y = -d2y / n2, d2x / n2
    return (-g1x, -g1y, g1x, g1y, -g2x, -g2y, g2x, g2y)


def _wrap(a):
    return (a + math.pi) % TWO_PI - math.pi


def _arc_sweep(cx, cy, ax, ay, bx, by):
    a0 = math.atan2(ay - cy, ax - cx); a1 = math.atan2(by - cy, bx - cx)
    sweep = (a1 - a0) % TWO_PI
    return sweep if sweep > 1e-12 else TWO_PI


def _arc_len(v):
    cx, cy, ax, ay, bx, by = v[:6]
    return math.hypot(ax - cx, ay - cy) * _arc_sweep(cx, cy, ax, ay, bx, by)


def _dist(v):
    return math.hypot(v[2] - v[0], v[3] - v[1])


def _dist_g(v):
    ex, ey, _ = _unit(v[2] - v[0], v[3] - v[1])
    return (-ex, -ey, ex, ey)


def _ellipse_frame(cx, cy, ax, ay, bx, by):
    """(unit major direction u, semi-axis along u, semi-axis across u) of an ellipse given centre, a and b."""
    ux, uy, A = _unit(ax - cx, ay - cy)
    B = math.hypot(bx - cx, by - cy)
    return ux, uy, max(A, 1e-12), max(B, 1e-12)


def _on_ellipse(v):
    """point (v0, v1) on the ellipse c = v[2:4], a = v[4:6], b = v[6:8]; about a distance near the curve."""
    ux, uy, A, B = _ellipse_frame(*v[2:8])
    dx, dy = v[0] - v[2], v[1] - v[3]
    x, y = dx * ux + dy * uy, -dx * uy + dy * ux
    return ((math.hypot(x / A, y / B) - 1.0) * min(A, B),)


def _line_ellipse(v):
    """line v[0:4] tangent to the ellipse c = v[4:6], a = v[6:8], b = v[8:10]."""
    ux, uy, A, B = _ellipse_frame(*v[4:10])
    lx, ly, _ = _unit(v[2] - v[0], v[3] - v[1])
    nx, ny = -ly, lx                                  # line normal (world), then in the ellipse frame
    n1, n2 = nx * ux + ny * uy, -nx * uy + ny * ux
    d = (v[0] - v[4]) * nx + (v[1] - v[5]) * ny       # signed distance of the centre from the line
    return (math.hypot(A * n1, B * n2) - abs(d),)


def _ell_parts(v):
    dx, dy = v[0] - v[2], v[1] - v[3]
    e1x, e1y, e2x, e2y = v[4] - v[2], v[5] - v[3], v[6] - v[2], v[7] - v[3]
    n1 = (e1x * e1x + e1y * e1y) or 1e-24
    n2 = (e2x * e2x + e2y * e2y) or 1e-24
    return dx, dy, e1x, e1y, e2x, e2y, n1, n2, dx * e1x + dy * e1y, dx * e2x + dy * e2y


def _ell(v, k=1.0):
    """Implicit function of the ellipse c = v[2:4], a = v[4:6], b = v[6:8] at point v[0:2]:
    sqrt((d.e1)^2 / |e1|^4 + (d.e2)^2 / |e2|^4) - 1 with d = q - c, e1 = a - c, e2 = b - c (the axes are kept
    perpendicular by another equation); times k (about the smaller semi-axis) it is close to a distance."""
    _dx, _dy, _e1x, _e1y, _e2x, _e2y, n1, n2, s1, s2 = _ell_parts(v)
    return (k * (math.sqrt(s1 * s1 / (n1 * n1) + s2 * s2 / (n2 * n2)) - 1.0),)


def _ell_g(v, k=1.0):
    dx, dy, e1x, e1y, e2x, e2y, n1, n2, s1, s2 = _ell_parts(v)
    k = k / (2.0 * (math.sqrt(s1 * s1 / (n1 * n1) + s2 * s2 / (n2 * n2)) or 1e-12))
    a1, a2 = 2 * s1 / (n1 * n1), 2 * s2 / (n2 * n2)
    b1, b2 = 4 * s1 * s1 / (n1 * n1 * n1), 4 * s2 * s2 / (n2 * n2 * n2)
    gqx, gqy = a1 * e1x + a2 * e2x, a1 * e1y + a2 * e2y
    gax, gay = a1 * dx - b1 * e1x, a1 * dy - b1 * e1y
    gbx, gby = a2 * dx - b2 * e2x, a2 * dy - b2 * e2y
    return ((k * gqx, k * gqy, -k * (gqx + gax + gbx), -k * (gqy + gay + gby), k * gax, k * gay, k * gbx, k * gby),)


def _ell_dir(v):
    """Direction of the ellipse (c, a, b = v[2:8]) at the point v[0:2] on it: the normal there turned a quarter."""
    _dx, _dy, e1x, e1y, e2x, e2y, n1, n2, s1, s2 = _ell_parts(v)
    gx = s1 * e1x / (n1 * n1) + s2 * e2x / (n2 * n2)
    gy = s1 * e1y / (n1 * n1) + s2 * e2y / (n2 * n2)
    return (-gy, gx)


def _ell_dir_g(v):
    dx, dy, e1x, e1y, e2x, e2y, n1, n2, s1, s2 = _ell_parts(v)
    q1, q2 = 1.0 / (n1 * n1), 1.0 / (n2 * n2)
    # d(normal) / dq, / d(e1), / d(e2) as 2x2 blocks (rows: gx, gy)
    mq = ((e1x * e1x * q1 + e2x * e2x * q2, e1x * e1y * q1 + e2x * e2y * q2),
          (e1y * e1x * q1 + e2y * e2x * q2, e1y * e1y * q1 + e2y * e2y * q2))

    def blk(ex, ey, n, s):
        q, c = 1.0 / (n * n), 4 * s / (n * n * n)
        return (((ex * dx + s) * q - c * ex * ex, ex * dy * q - c * ex * ey),
                (ey * dx * q - c * ey * ex, (ey * dy + s) * q - c * ey * ey))
    ma, mb = blk(e1x, e1y, n1, s1), blk(e2x, e2y, n2, s2)
    rows = []
    for r in (0, 1):
        rows.append((mq[r][0], mq[r][1], -(mq[r][0] + ma[r][0] + mb[r][0]), -(mq[r][1] + ma[r][1] + mb[r][1]),
                     ma[r][0], ma[r][1], mb[r][0], mb[r][1]))
    return (tuple(-x for x in rows[1]), rows[0])          # (-gy, gx)


_J_PP = ((1.0, 0.0, -1.0, 0.0), (0.0, 1.0, 0.0, -1.0))
_J_SEG = ((-1.0, 0.0, 1.0, 0.0), (0.0, -1.0, 0.0, 1.0))        # d(b - a) for the variables (a, b)
_J_PERP = ((0.0, 1.0, 0.0, -1.0), (-1.0, 0.0, 1.0, 0.0))        # d(perp(p - c)) for the variables (c, p)
_J_MID = ((1.0, 0.0, -0.5, 0.0, -0.5, 0.0), (0.0, 1.0, 0.0, -0.5, 0.0, -0.5))


class _Eq:
    __slots__ = ("ci", "vi", "get", "fn", "jac", "m")

    def __init__(self, ci, vi, fn, jac, m):
        self.ci, self.vi, self.fn, self.jac, self.m = ci, vi, fn, jac, m
        self.get = itemgetter(*vi) if len(vi) > 1 else (lambda xl, i=vi[0]: (xl[i],))


_VALUES: dict = {}          # (variables, kind, expression) -> value, see Sketch.value


class Sketch:
    """Builds the variable vector from entities and evaluates constraint residuals."""

    def __init__(self, entities: dict, constraints: list, variables: dict | None = None):
        self.ent = dict(IMPLICIT)
        self.ent.update(entities)
        self.cons = constraints
        self.vars = variables or {}
        self._vkey = None
        self._held = None
        self.idx = {}      # (eid, 'x'|'y'|'r') -> var index
        x0 = []
        self.fixed_vars = set()
        for eid, e in self.ent.items():
            t = e.get("type")
            if t == "point":
                for k in ("x", "y"):
                    self.idx[(eid, k)] = len(x0)
                    x0.append(float(e.get(k, 0.0)))
                    if e.get("fixed"):
                        self.fixed_vars.add(len(x0) - 1)
            elif t == "circle":
                self.idx[(eid, "r")] = len(x0)
                x0.append(float(e.get("r", 1.0)))
                if e.get("fixed"):
                    self.fixed_vars.add(len(x0) - 1)
        self.x0 = np.array(x0, float)
        self.n = len(x0)
        self.scale = self._scale()
        self.errors = []
        self.eqs: list[_Eq] = []
        self._xl0 = self.x0.tolist()
        for ci, c in enumerate(constraints):
            if c.get("driven"):
                continue
            n0 = len(self.eqs)
            try:
                self._build(ci, c)
            except Exception as ex:  # noqa: BLE001
                del self.eqs[n0:]
                self.errors.append((ci, str(ex) if not isinstance(ex, KeyError) else f"unknown entity {ex}"))
        # implicit arc radius equality
        for eid, e in self.ent.items():
            if e.get("type") == "arc":
                try:
                    vi = self._pv(e["c"]) + self._pv(e["a"]) + self._pv(e["b"])
                except KeyError:
                    continue

                def fn(v):
                    return (math.hypot(v[2] - v[0], v[3] - v[1]) - math.hypot(v[4] - v[0], v[5] - v[1]),)

                def jac(v):
                    ax, ay, _ = _unit(v[2] - v[0], v[3] - v[1]); bx, by, _ = _unit(v[4] - v[0], v[5] - v[1])
                    return ((-ax + bx, -ay + by, ax, ay, -bx, -by),)
                self._add(-1, vi, fn, jac)
            elif e.get("type") in ("ellipse", "earc"):      # the two axes stay perpendicular
                try:
                    vi = self._pv(e["c"]) + self._pv(e["a"]) + self._pv(e["c"]) + self._pv(e["b"])
                except KeyError:
                    continue
                S = self.scale
                self._add(-1, vi, lambda v, S=S: (S * _dot_n(v),), lambda v, S=S: (tuple(S * q for q in _dot_n_g(v)),))
                if e["type"] == "earc":           # both ends of an elliptical arc ride on its ellipse
                    for end in ("s", "e"):
                        try:
                            self._on_ell(-1, e[end], e)
                        except KeyError:
                            continue

    # ------------------------------------------------------------------ helpers
    def _scale(self):
        pts = [(e.get("x", 0), e.get("y", 0)) for e in self.ent.values() if e.get("type") == "point" and not e.get("hidden")]
        if len(pts) < 2:
            return 10.0
        a = np.array(pts, float)
        return max(float(np.ptp(a, axis=0).max()), 1.0)

    def _pv(self, pid):
        return [self.idx[(pid, "x")], self.idx[(pid, "y")]]

    def _type(self, eid):
        if eid not in self.ent:
            raise KeyError(f"unknown entity '{eid}'")
        return self.ent[eid]["type"]

    def _line(self, eid):
        e = self.ent.get(eid)
        if e is None:
            raise ValueError(f"unknown entity '{eid}'")
        if e["type"] != "line":
            raise ValueError(f"'{eid}' is not a line")
        return e

    def _radius_vars(self, eid):
        """var indices, a function local->radius and its gradient, for a circle / arc."""
        e = self.ent[eid]
        if e["type"] == "circle":
            return [self.idx[(eid, "r")]], (lambda v: v[0]), (lambda v: (1.0,))
        if e["type"] == "arc":
            vi = self._pv(e["c"]) + self._pv(e["a"])
            return vi, _dist, _dist_g
        raise ValueError(f"{eid} has no radius")

    def _center(self, eid):
        e = self.ent[eid]
        if e["type"] in ("circle", "arc", "ellipse", "earc"):
            return e["c"]
        if e["type"] == "point":
            return eid
        raise ValueError(f"{eid} has no center")

    def value(self, c, kind="length"):
        """The value of a dimension in millimetres / degrees.  Evaluating an expression costs about as much as the
        rest of a constraint's set-up, and a drag re-solves with the same values every time: results are remembered
        per (variable values, expression)."""
        v = c.get("value")
        if self._vkey is None:
            try:
                self._vkey = tuple(sorted((k, repr(q)) for k, q in self.vars.items()))
            except Exception:  # noqa: BLE001
                self._vkey = False
        key = (self._vkey, kind, v) if self._vkey is not False and isinstance(v, (str, int, float)) else None
        if key is not None and key in _VALUES:
            return _VALUES[key]
        out = units.angle(v, self.vars) if kind == "angle" else units.length(v, self.vars)
        if key is not None:
            if len(_VALUES) > 5000:
                _VALUES.clear()
            _VALUES[key] = out
        return out

    def _add(self, ci, vi, fn, jac=None):
        m = len(fn(itemgetter(*vi)(self._xl0) if len(vi) > 1 else (self._xl0[vi[0]],)))
        self.eqs.append(_Eq(ci, list(vi), fn, jac, m))

    def _x0(self, vi):
        return [self._xl0[i] for i in vi]

    # ------------------------------------------------------------------ constraint builders
    def _build(self, ci, c):  # noqa: C901
        t = c["type"]
        S = self.scale
        g = c.get
        if t == "pointonline":
            t = "coincident"
        if t == "coincident":
            a, b = g("a"), g("b")
            ta, tb = self._type(a), self._type(b)
            if ta != "point" and tb == "point":
                a, b, ta, tb = b, a, tb, ta
            if ta == "point" and tb == "point":
                self._add(ci, self._pv(a) + self._pv(b), lambda v: (v[0] - v[2], v[1] - v[3]), lambda v: _J_PP)
            elif ta == "point" and tb == "line":
                L = self.ent[b]
                self._add(ci, self._pv(a) + self._pv(L["a"]) + self._pv(L["b"]), lambda v: (_pol(*v),), lambda v: (_pol_g(*v),))
            elif ta == "point" and tb in ("circle", "arc"):
                self._on_circle(ci, a, b, 0.0)
            elif ta == "point" and tb in ("ellipse", "earc"):
                self._on_ell(ci, a, self.ent[b])
            elif ta == "point" and tb in ("spline", "bezier", "conic"):
                raise ValueError(f"a point cannot be tied onto a {tb} (tie it to one of its points)")
            elif ta in ("circle", "arc") and tb in ("circle", "arc"):  # concentric + equal radius
                self._build(ci, {"type": "concentric", "a": a, "b": b})
                self._build(ci, {"type": "equal", "a": a, "b": b})
            elif ta == "line" and tb == "line":   # collinear
                La, Lb = self.ent[a], self.ent[b]
                for p in (Lb["a"], Lb["b"]):
                    self._add(ci, self._pv(p) + self._pv(La["a"]) + self._pv(La["b"]), lambda v: (_pol(*v),), lambda v: (_pol_g(*v),))
            else:
                raise ValueError(f"coincident between {ta} and {tb} is not supported")
        elif t in ("horizontal", "vertical"):
            k = 1 if t == "horizontal" else 0
            if g("b"):
                pa, pb = g("a"), g("b")
                if self._type(pa) != "point" or self._type(pb) != "point":
                    raise ValueError(f"{t} needs a line or two points")
            else:
                L = self.ent[g("a")]
                if L["type"] != "line":
                    raise ValueError(f"{t} needs a line or two points")
                pa, pb = L["a"], L["b"]
            J = ((0.0, 1.0, 0.0, -1.0),) if k else ((1.0, 0.0, -1.0, 0.0),)
            self._add(ci, self._pv(pa) + self._pv(pb), lambda v, k=k: (v[k] - v[2 + k],), lambda v, J=J: J)
        elif t in ("parallel", "perpendicular"):
            La, Lb = self._line(g("a")), self._line(g("b"))
            vi = self._pv(La["a"]) + self._pv(La["b"]) + self._pv(Lb["a"]) + self._pv(Lb["b"])
            if t == "parallel":
                self._add(ci, vi, lambda v: (S * _cross_n(v),), lambda v: (tuple(S * q for q in _cross_n_g(v)),))
            else:
                self._add(ci, vi, lambda v: (S * _dot_n(v),), lambda v: (tuple(S * q for q in _dot_n_g(v)),))
        elif t in ("normal", "curvature"):
            self._meet(ci, c, t)
        elif t == "quadrant":
            self._quadrant(ci, c)
        elif t == "tangent":
            a, b = g("a"), g("b")
            ta, tb = self._type(a), self._type(b)
            basic = ("line", "circle", "arc")
            if ta not in basic or tb not in basic:
                self._meet(ci, c, t)
                return
            if ta in ("circle", "arc") and tb == "line":
                a, b, ta, tb = b, a, tb, ta
            shared = self._shared_end(a, b)
            anchor = self._tangent_anchor(a, b) if ta == "line" and tb in ("circle", "arc") and not shared else None
            if anchor:
                # an end of the line is held on the circle by a coincident constraint: tangent <=> the radius to that
                # end is perpendicular to the line (well conditioned, where "centre at distance r" has a double root)
                L = self.ent[a]
                q = L["b"] if L["a"] == anchor else L["a"]
                vi = self._pv(self._center(b)) + self._pv(anchor) + self._pv(anchor) + self._pv(q)
                self._add(ci, vi, lambda v: (S * _dot_n(v),), lambda v: (tuple(S * q for q in _dot_n_g(v)),))
            elif shared and ta == "line":
                # the line ends on the arc's end point: tangent <=> the radius there is perpendicular to the line
                # (better conditioned than "centre at distance r", which has a double root at the tangent point)
                L, A = self.ent[a], self.ent[b]
                q = L["b"] if L["a"] == shared else L["a"]
                vi = self._pv(A["c"]) + self._pv(shared) + self._pv(shared) + self._pv(q)
                self._add(ci, vi, lambda v: (S * _dot_n(v),), lambda v: (tuple(S * q for q in _dot_n_g(v)),))
            elif shared:
                # two arcs meeting at a shared end point: tangent <=> both centres and that point are in line
                A, B = self.ent[a], self.ent[b]
                vi = self._pv(A["c"]) + self._pv(shared) + self._pv(B["c"]) + self._pv(shared)
                self._add(ci, vi, lambda v: (S * _cross_n(v),), lambda v: (tuple(S * q for q in _cross_n_g(v)),))
            elif ta == "line" and tb in ("circle", "arc"):
                L = self.ent[a]
                rv, rf, rg = self._radius_vars(b)
                vi = self._pv(self._center(b)) + self._pv(L["a"]) + self._pv(L["b"]) + rv

                def fn(v, rf=rf):
                    return (abs(_pol(*v[:6])) - rf(v[6:]),)

                def jac(v, rg=rg):
                    s = 1.0 if _pol(*v[:6]) >= 0 else -1.0
                    return (tuple(s * q for q in _pol_g(*v[:6])) + tuple(-q for q in rg(v[6:])),)
                self._add(ci, vi, fn, jac)
            elif ta in ("circle", "arc") and tb in ("circle", "arc"):
                rva, rfa, rga = self._radius_vars(a)
                rvb, rfb, rgb = self._radius_vars(b)
                ca, cb = self._pv(self._center(a)), self._pv(self._center(b))
                vi = ca + cb + rva + rvb
                na = len(rva)
                # choose internal or external tangency from the current configuration
                x = self._xl0
                d0 = math.hypot(x[ca[0]] - x[cb[0]], x[ca[1]] - x[cb[1]])
                ra0 = rfa(self._x0(rva))
                rb0 = rfb(self._x0(rvb))
                internal = abs(d0 - abs(ra0 - rb0)) < abs(d0 - (ra0 + rb0))
                if c.get("internal") is not None:
                    internal = bool(c["internal"])

                def fn(v, na=na, rfa=rfa, rfb=rfb, internal=internal):
                    d = math.hypot(v[0] - v[2], v[1] - v[3])
                    ra, rb = rfa(v[4:4 + na]), rfb(v[4 + na:])
                    return (d - abs(ra - rb) if internal else d - (ra + rb),)

                def jac(v, na=na, rfa=rfa, rfb=rfb, rga=rga, rgb=rgb, internal=internal):
                    ex, ey, _ = _unit(v[0] - v[2], v[1] - v[3])
                    ga, gb = rga(v[4:4 + na]), rgb(v[4 + na:])
                    if internal:
                        s = 1.0 if rfa(v[4:4 + na]) >= rfb(v[4 + na:]) else -1.0
                        return ((ex, ey, -ex, -ey) + tuple(-s * q for q in ga) + tuple(s * q for q in gb),)
                    return ((ex, ey, -ex, -ey) + tuple(-q for q in ga) + tuple(-q for q in gb),)
                self._add(ci, vi, fn, jac)
            else:
                raise ValueError(f"tangent between {ta} and {tb} is not supported")
        elif t == "equal":
            a, b = g("a"), g("b")
            ta, tb = self._type(a), self._type(b)
            if ta == "line" and tb == "line":
                La, Lb = self.ent[a], self.ent[b]
                vi = self._pv(La["a"]) + self._pv(La["b"]) + self._pv(Lb["a"]) + self._pv(Lb["b"])
                self._add(ci, vi, lambda v: (_dist(v) - _dist(v[4:]),), lambda v: (_dist_g(v) + tuple(-q for q in _dist_g(v[4:])),))
            elif ta in ("circle", "arc") and tb in ("circle", "arc"):
                rva, rfa, rga = self._radius_vars(a)
                rvb, rfb, rgb = self._radius_vars(b)
                na = len(rva)
                self._add(ci, rva + rvb, lambda v, na=na, rfa=rfa, rfb=rfb: (rfa(v[:na]) - rfb(v[na:]),),
                          lambda v, na=na, rga=rga, rgb=rgb: (tuple(rga(v[:na])) + tuple(-q for q in rgb(v[na:])),))
            elif ta in ("ellipse", "earc") and tb in ("ellipse", "earc"):      # both semi-axes
                Ea, Eb = self.ent[a], self.ent[b]
                for k in ("a", "b"):
                    vi = self._pv(Ea["c"]) + self._pv(Ea[k]) + self._pv(Eb["c"]) + self._pv(Eb[k])
                    self._add(ci, vi, lambda v: (_dist(v) - _dist(v[4:]),), lambda v: (_dist_g(v) + tuple(-q for q in _dist_g(v[4:])),))
            else:
                raise ValueError(f"equal between {ta} and {tb} is not supported")
        elif t == "midpoint":
            p, L = g("a"), self.ent[g("b")]
            if self._type(p) != "point":
                p, L = g("b"), self.ent[g("a")]
            if self._type(p) != "point":
                raise ValueError("midpoint needs a point and a line or arc")
            if L["type"] == "line":
                vi = self._pv(p) + self._pv(L["a"]) + self._pv(L["b"])
                self._add(ci, vi, lambda v: (v[0] - (v[2] + v[4]) / 2, v[1] - (v[3] + v[5]) / 2), lambda v: _J_MID)
            elif L["type"] == "arc":  # point at arc midpoint: on arc and equidistant to ends
                vi = self._pv(p) + self._pv(L["a"]) + self._pv(L["b"]) + self._pv(L["c"])
                self._add(ci, vi, lambda v: (
                    math.hypot(v[0] - v[2], v[1] - v[3]) - math.hypot(v[0] - v[4], v[1] - v[5]),
                    math.hypot(v[0] - v[6], v[1] - v[7]) - math.hypot(v[2] - v[6], v[3] - v[7])))
            else:
                raise ValueError("midpoint needs a line or arc")
        elif t == "symmetric":
            p1, p2, L = g("a"), g("b"), self._line(g("line"))
            if self._type(p1) != "point" or self._type(p2) != "point":
                raise ValueError("symmetric needs two points and a line")
            vi = self._pv(p1) + self._pv(p2) + self._pv(L["a"]) + self._pv(L["b"])

            def fn(v):
                mx, my = (v[0] + v[2]) / 2, (v[1] + v[3]) / 2
                ux, uy, _ = _unit(v[6] - v[4], v[7] - v[5])
                return (_pol(mx, my, v[4], v[5], v[6], v[7]), (v[2] - v[0]) * ux + (v[3] - v[1]) * uy)

            def jac(v):
                mx, my = (v[0] + v[2]) / 2, (v[1] + v[3]) / 2
                gp = _pol_g(mx, my, v[4], v[5], v[6], v[7])
                ux, uy, ll = _unit(v[6] - v[4], v[7] - v[5])
                ll = ll or 1e-12
                dx, dy = v[2] - v[0], v[3] - v[1]
                s = dx * ux + dy * uy
                gx, gy = (dx - s * ux) / ll, (dy - s * uy) / ll
                return ((gp[0] / 2, gp[1] / 2, gp[0] / 2, gp[1] / 2, gp[2], gp[3], gp[4], gp[5]),
                        (-ux, -uy, ux, uy, -gx, -gy, gx, gy))
            self._add(ci, vi, fn, jac)
        elif t == "concentric":
            ca, cb = self._center(g("a")), self._center(g("b"))
            self._add(ci, self._pv(ca) + self._pv(cb), lambda v: (v[0] - v[2], v[1] - v[3]), lambda v: _J_PP)
        elif t == "fix":
            pass          # handled as frozen variables (see fix_vars)
        elif t == "pattern":
            k = float(g("n", 1))
            for q in (g("a"), g("b"), g("c"), g("d")):
                if self._type(q) != "point":
                    raise ValueError("pattern needs four points")
            vi = self._pv(g("a")) + self._pv(g("b")) + self._pv(g("c")) + self._pv(g("d"))
            J = ((-1.0, 0.0, 1.0, 0.0, k, 0.0, -k, 0.0), (0.0, -1.0, 0.0, 1.0, 0.0, k, 0.0, -k))
            self._add(ci, vi, lambda v, k=k: (v[2] - v[0] - k * (v[6] - v[4]), v[3] - v[1] - k * (v[7] - v[5])), lambda v, J=J: J)
        elif t == "rotate":
            th = math.radians(self.value(c, "angle")) * float(g("n", 1))
            cs, sn = math.cos(th), math.sin(th)
            for q in (g("a"), g("b"), g("c")):
                if self._type(q) != "point":
                    raise ValueError("rotate needs three points")
            vi = self._pv(g("a")) + self._pv(g("b")) + self._pv(g("c"))
            J = ((-cs, sn, 1.0, 0.0, cs - 1.0, -sn), (-sn, -cs, 0.0, 1.0, sn, cs - 1.0))
            self._add(ci, vi, lambda v, cs=cs, sn=sn: (
                (v[2] - v[4]) - (cs * (v[0] - v[4]) - sn * (v[1] - v[5])),
                (v[3] - v[5]) - (sn * (v[0] - v[4]) + cs * (v[1] - v[5]))), lambda v, J=J: J)
        elif t == "offset":
            va, fa = self._gap(g("a"), g("b"))
            vb, fb = self._gap(g("c"), g("d"))
            na = len(va)
            self._add(ci, va + vb, lambda v, na=na, fa=fa, fb=fb: (fa(v[:na]) - fb(v[na:]),))
        elif t == "distance" and (g("ea") or g("eb")):
            self._rim_distance(ci, c, self.value(c))
        elif t in ("distance", "hdistance", "vdistance"):
            d = self.value(c)
            if g("dia"):            # a diameter across a centre line: twice the distance
                d = d / 2.0
            a, b = g("a"), g("b")
            ta, tb = self._type(a), self._type(b)
            if (ta != "point" and tb == "point") or (ta in ("circle", "arc") and tb == "line"):
                a, b, ta, tb = b, a, tb, ta
            if ta == "point" and tb == "point":
                vi = self._pv(a) + self._pv(b)
                if t == "distance":
                    self._add(ci, vi, lambda v, d=d: (_dist(v) - d,), lambda v: (_dist_g(v),))
                else:
                    k = 0 if t == "hdistance" else 1
                    s0 = float(np.sign(self._xl0[vi[2 + k]] - self._xl0[vi[k]])) or 1.0
                    if c.get("sign"):
                        s0 = float(c["sign"])
                    J = ((-1.0, 0.0, 1.0, 0.0),) if k == 0 else ((0.0, -1.0, 0.0, 1.0),)
                    self._add(ci, vi, lambda v, d=d, k=k, s0=s0: ((v[2 + k] - v[k]) - s0 * d,), lambda v, J=J: J)
            elif t != "distance":
                raise ValueError(f"{t} needs two points")
            elif ta == "point" and tb == "line":
                L = self.ent[b]
                self._pol_dist(ci, self._pv(a) + self._pv(L["a"]) + self._pv(L["b"]), d)
            elif ta == "line" and tb == "line":   # distance between parallel lines
                La, Lb = self.ent[a], self.ent[b]
                vi = self._pv(Lb["a"]) + self._pv(La["a"]) + self._pv(La["b"])
                s0 = self._pol_dist(ci, vi, d)
                self._pol_dist(ci, self._pv(Lb["b"]) + self._pv(La["a"]) + self._pv(La["b"]), d, s0)
            elif ta == "point" and tb in ("circle", "arc"):
                self._on_circle(ci, a, b, d)
            elif ta in ("circle", "arc") and tb in ("circle", "arc"):
                ca, cb = self._pv(self._center(a)), self._pv(self._center(b))
                self._add(ci, ca + cb, lambda v, d=d: (_dist(v) - d,), lambda v: (_dist_g(v),))
            elif ta == "line" and tb in ("circle", "arc"):
                L = self.ent[a]
                self._pol_dist(ci, self._pv(self._center(b)) + self._pv(L["a"]) + self._pv(L["b"]), d)
            else:
                raise ValueError(f"distance between {ta} and {tb} is not supported")
        elif t == "length":
            d = self.value(c)
            L = self.ent[g("a")]
            if L["type"] == "line":
                vi = self._pv(L["a"]) + self._pv(L["b"])
                self._add(ci, vi, lambda v, d=d: (_dist(v) - d,), lambda v: (_dist_g(v),))
            elif L["type"] == "arc":  # arc length
                vi = self._pv(L["c"]) + self._pv(L["a"]) + self._pv(L["b"])
                self._add(ci, vi, lambda v, d=d: (_arc_len(v) - d,))
            else:
                raise ValueError("length needs a line or arc")
        elif t in ("radius", "diameter"):
            d = self.value(c)
            if t == "diameter":
                d /= 2
            rv, rf, rg = self._radius_vars(g("a"))
            self._add(ci, rv, lambda v, d=d, rf=rf: (rf(v) - d,), lambda v, rg=rg: (tuple(rg(v)),))
        elif t == "angle":
            ang = math.radians(self.value(c, "angle"))
            La, Lb = self._line(g("a")), self._line(g("b"))
            pa = (La["b"], La["a"]) if c.get("ra") else (La["a"], La["b"])
            pb = (Lb["b"], Lb["a"]) if c.get("rb") else (Lb["a"], Lb["b"])
            vi = self._pv(pa[0]) + self._pv(pa[1]) + self._pv(pb[0]) + self._pv(pb[1])
            # keep the branch: measured angle in (-pi, pi]; match sign of current
            cur = _angle(self._x0(vi))
            target = ang if cur >= 0 else -ang
            self._add(ci, vi, lambda v, tg=target: (S * _wrap(_angle(v) - tg),), lambda v: (tuple(S * q for q in _angle_g(v)),))
        else:
            raise ValueError(f"unknown constraint '{t}'")

    # ------------------------------------------------------------------ curves that meet at a point
    def _on_ell(self, ci, pid, El):
        """point pid on the ellipse of entity El (an ellipse or an elliptical arc)."""
        vi = self._pv(pid) + self._pv(El["c"]) + self._pv(El["a"]) + self._pv(El["b"])
        x = self._x0(vi)
        k = max(min(math.hypot(x[4] - x[2], x[5] - x[3]), math.hypot(x[6] - x[2], x[7] - x[3])), 1e-6)
        self._add(ci, vi, lambda v, k=k: _ell(v, k), lambda v, k=k: _ell_g(v, k))

    def _ends(self, eid):
        """the points where curve eid can meet another one end to end."""
        e = self.ent[eid]
        t = e["type"]
        if t in ("line", "arc", "conic"):
            return [e["a"], e["b"]]
        if t == "earc":
            return [e["s"], e["e"]]
        if t == "bezier":
            return [e["pts"][0], e["pts"][-1]]
        if t == "spline":
            ends = [e["pts"][0], e["pts"][-1]]
            return ends + [p for p in (e.get("tan") or {}) if p not in ends]
        return []

    def _touch(self, a, b):
        """(point of a, point of b) where the two curves meet: a shared end point, two end points tied by a
        coincident constraint, or an end of one that a coincident constraint holds on the other; else None."""
        ea, eb = self._ends(a), self._ends(b)
        for p in ea:
            if p in eb:
                return p, p
        held = self._coincidents()
        for p in ea:                                  # two end points tied together
            for q in held.get(p, ()):
                if q in eb:
                    return p, q
        for cur, ends in ((b, ea), (a, eb)):          # an end of one held on the other
            if self.ent[cur]["type"] in ("line", "circle", "arc", "ellipse", "earc"):
                for q in held.get(cur, ()):
                    if q in ends:
                        return q, q
        return None

    def _dir_at(self, eid, pid):
        """(variables, direction, gradient of the direction) of curve eid at its point pid."""
        e = self.ent[eid]
        t = e["type"]
        seg = (lambda v: (v[2] - v[0], v[3] - v[1])), (lambda v: _J_SEG)
        if t == "line":
            return (self._pv(e["a"]) + self._pv(e["b"]),) + seg
        if t in ("circle", "arc"):
            return self._pv(e["c"]) + self._pv(pid), (lambda v: (v[1] - v[3], v[2] - v[0])), (lambda v: _J_PERP)
        if t in ("ellipse", "earc"):
            return self._pv(pid) + self._pv(e["c"]) + self._pv(e["a"]) + self._pv(e["b"]), _ell_dir, _ell_dir_g
        if t == "conic":
            q = (e["a"], e["p"]) if pid == e["a"] else (e["p"], e["b"])
            return (self._pv(q[0]) + self._pv(q[1]),) + seg
        if t == "bezier":
            pts = e["pts"]
            if len(pts) < 2:
                raise ValueError("a Bezier curve needs at least two control points")
            q = (pts[0], pts[1]) if pid == pts[0] else (pts[-2], pts[-1])
            return (self._pv(q[0]) + self._pv(q[1]),) + seg
        if t == "spline":
            h = (e.get("tan") or {}).get(pid)
            if not h:
                raise ValueError("a spline can only be made tangent where it has a tangent handle")
            return (self._pv(pid) + self._pv(h),) + seg
        raise ValueError(f"a {t} has no direction there")

    def _curv_at(self, eid, pid):
        """(variables, signed curvature along the direction of _dir_at, its gradient) of curve eid at its end pid."""
        e = self.ent[eid]
        t = e["type"]
        if t == "line":
            return self._pv(e["a"]), (lambda v: 0.0), (lambda v: (0.0, 0.0))
        if t == "arc":
            def fn(v):
                return 1.0 / (math.hypot(v[2] - v[0], v[3] - v[1]) or 1e-12)

            def jac(v):
                ex, ey, r = _unit(v[2] - v[0], v[3] - v[1])
                q = 1.0 / ((r * r) or 1e-24)
                return (ex * q, ey * q, -ex * q, -ey * q)
            return self._pv(e["c"]) + self._pv(pid), fn, jac
        if t == "circle":
            return [self.idx[(eid, "r")]], (lambda v: 1.0 / (v[0] or 1e-12)), (lambda v: (-1.0 / ((v[0] * v[0]) or 1e-24),))
        if t == "conic":
            poles, first = [e["a"], e["p"], e["b"]], pid == e["a"]
            w = conic_weight(e)
            k = 0.5 / (w * w)
        elif t == "bezier":
            poles, first = list(e["pts"]), pid == e["pts"][0]
            if len(poles) < 3:
                return self._pv(poles[0]), (lambda v: 0.0), (lambda v: (0.0, 0.0))
            deg = int(e.get("deg") or len(poles) - 1)
            k = (deg - 1.0) / deg
            w, U = e.get("w"), e.get("knots")
            if w:
                w3 = w[:3] if first else w[-3:][::-1]
                k *= float(w3[0]) * float(w3[2]) / (float(w3[1]) ** 2)
            if U and len(U) >= deg + 3:
                a1, b1 = (U[deg + 1] - U[0], U[deg + 2] - U[0]) if first else (U[-1] - U[-(deg + 2)], U[-1] - U[-(deg + 3)])
                if b1 > 1e-12:
                    k *= a1 / b1
        else:
            raise ValueError(f"curvature at the end of a {t} is not supported")
        three = poles[:3] if first else poles[-3:]
        vi = self._pv(three[0]) + self._pv(three[1]) + self._pv(three[2])
        if first:       # u = P1 - P0, w = P2 - P1: k * cross(u, w) / |u|^3
            def fn(v, k=k):
                ux, uy, wx, wy = v[2] - v[0], v[3] - v[1], v[4] - v[2], v[5] - v[3]
                L = math.hypot(ux, uy) or 1e-12
                return k * (ux * wy - uy * wx) / (L * L * L)

            def jac(v, k=k):
                ux, uy, wx, wy = v[2] - v[0], v[3] - v[1], v[4] - v[2], v[5] - v[3]
                L = math.hypot(ux, uy) or 1e-12
                X, L3, L5 = ux * wy - uy * wx, L ** 3, L ** 5
                dux, duy = k * (wy / L3 - 3 * X * ux / L5), k * (-wx / L3 - 3 * X * uy / L5)
                dwx, dwy = k * (-uy / L3), k * (ux / L3)
                return (-dux, -duy, dux - dwx, duy - dwy, dwx, dwy)
        else:           # w = P(n-1) - P(n-2), u = Pn - P(n-1): k * cross(w, u) / |u|^3
            def fn(v, k=k):
                wx, wy, ux, uy = v[2] - v[0], v[3] - v[1], v[4] - v[2], v[5] - v[3]
                L = math.hypot(ux, uy) or 1e-12
                return k * (wx * uy - wy * ux) / (L * L * L)

            def jac(v, k=k):
                wx, wy, ux, uy = v[2] - v[0], v[3] - v[1], v[4] - v[2], v[5] - v[3]
                L = math.hypot(ux, uy) or 1e-12
                X, L3, L5 = wx * uy - wy * ux, L ** 3, L ** 5
                dux, duy = k * (-wy / L3 - 3 * X * ux / L5), k * (wx / L3 - 3 * X * uy / L5)
                dwx, dwy = k * (uy / L3), k * (-ux / L3)
                return (-dwx, -dwy, dwx - dux, dwy - duy, dux, duy)
        return vi, fn, jac

    def _pair(self, ci, A, B, perpendicular=False):
        """the directions A and B (see _dir_at) are parallel, or perpendicular."""
        S = self.scale
        (via, fa, ja), (vib, fb, jb) = A, B
        na, nb = len(via), len(vib)

        def fn(v):
            (ax, ay), (bx, by) = fa(v[:na]), fb(v[na:])
            n = (math.hypot(ax, ay) * math.hypot(bx, by)) or 1e-12
            return (S * ((ax * bx + ay * by) if perpendicular else (ax * by - ay * bx)) / n,)

        def jac(v):
            (ax, ay), (bx, by) = fa(v[:na]), fb(v[na:])
            Ja, Jb = ja(v[:na]), jb(v[na:])
            n1, n2 = math.hypot(ax, ay) or 1e-12, math.hypot(bx, by) or 1e-12
            n = n1 * n2
            if perpendicular:
                r = (ax * bx + ay * by) / n
                d1 = (bx / n - r * ax / (n1 * n1), by / n - r * ay / (n1 * n1))
                d2 = (ax / n - r * bx / (n2 * n2), ay / n - r * by / (n2 * n2))
            else:
                r = (ax * by - ay * bx) / n
                d1 = (by / n - r * ax / (n1 * n1), -bx / n - r * ay / (n1 * n1))
                d2 = (-ay / n - r * bx / (n2 * n2), ax / n - r * by / (n2 * n2))
            return (tuple(S * (d1[0] * Ja[0][j] + d1[1] * Ja[1][j]) for j in range(na))
                    + tuple(S * (d2[0] * Jb[0][j] + d2[1] * Jb[1][j]) for j in range(nb)),)
        self._add(ci, via + vib, fn, jac)

    def _meet(self, ci, c, t):
        """tangent / normal / curvature between curves that are not all lines, circles and arcs."""
        a, b = c.get("a"), c.get("b")
        ta, tb = self._type(a), self._type(b)
        if tb == "line" and ta != "line":
            a, b, ta, tb = b, a, tb, ta
        pt = self._touch(a, b)
        if pt is None:
            if t == "tangent" and ta == "line" and tb in ("ellipse", "earc"):
                L, El = self.ent[a], self.ent[b]
                self._add(ci, self._pv(L["a"]) + self._pv(L["b"]) + self._pv(El["c"]) + self._pv(El["a"]) + self._pv(El["b"]), _line_ellipse)
                return
            if t == "normal" and ta == "line" and tb in ("circle", "arc"):      # the line runs through the centre
                L = self.ent[a]
                self._add(ci, self._pv(self._center(b)) + self._pv(L["a"]) + self._pv(L["b"]), lambda v: (_pol(*v),), lambda v: (_pol_g(*v),))
                return
            for sp, other in ((a, b), (b, a)):
                if self.ent[sp]["type"] == "spline" and set(self.ent[sp].get("pts", [])) & set(self._ends(other)):
                    raise ValueError("a spline can only be made tangent where it has a tangent handle")
            raise ValueError(f"{t} between a {ta} and a {tb} needs them to meet at an end point")
        A, B = self._dir_at(a, pt[0]), self._dir_at(b, pt[1])
        self._pair(ci, A, B, perpendicular=(t == "normal"))
        if t != "curvature":
            return
        (via, fa, ja), (vib, fb, jb) = self._curv_at(a, pt[0]), self._curv_at(b, pt[1])
        (ax, ay), (bx, by) = A[1](self._x0(A[0])), B[1](self._x0(B[0]))
        sg = 1.0 if ax * bx + ay * by >= 0 else -1.0            # do the two directions run the same way?
        na, S2 = len(via), self.scale * self.scale
        self._add(ci, via + vib, lambda v: (S2 * (fa(v[:na]) - sg * fb(v[na:])),),
                  lambda v: (tuple(S2 * q for q in ja(v[:na])) + tuple(-sg * S2 * q for q in jb(v[na:])),))

    def _quadrant(self, ci, c):
        p, cb = c.get("a"), c.get("b")
        if self._type(p) != "point":
            p, cb = cb, p
        if self._type(p) != "point":
            raise ValueError("quadrant needs a point and a circle, arc or ellipse")
        e = self.ent[cb]
        tb = e["type"]
        if tb not in ("circle", "arc", "ellipse", "earc"):
            raise ValueError("quadrant needs a point and a circle, arc or ellipse")
        q = c.get("q")
        if tb in ("circle", "arc"):
            rv, rf, rg = self._radius_vars(cb)
            vi = self._pv(p) + self._pv(e["c"]) + rv
            if q is None:
                x = self._x0(vi)
                q = round(math.atan2(x[1] - x[3], x[0] - x[2]) / (math.pi / 2))
            dx, dy = ((1.0, 0.0), (0.0, 1.0), (-1.0, 0.0), (0.0, -1.0))[int(q) % 4]
            self._add(ci, vi, lambda v: (v[0] - v[2] - dx * rf(v[4:]), v[1] - v[3] - dy * rf(v[4:])),
                      lambda v: ((1.0, 0.0, -1.0, 0.0) + tuple(-dx * k for k in rg(v[4:])),
                                 (0.0, 1.0, 0.0, -1.0) + tuple(-dy * k for k in rg(v[4:]))))
            return
        if q is None:
            x = self._x0(self._pv(p) + self._pv(e["c"]) + self._pv(e["a"]) + self._pv(e["b"]))
            cands = [(x[4], x[5]), (x[6], x[7]), (2 * x[2] - x[4], 2 * x[3] - x[5]), (2 * x[2] - x[6], 2 * x[3] - x[7])]
            q = min(range(4), key=lambda i: math.hypot(cands[i][0] - x[0], cands[i][1] - x[1]))
        q = int(q) % 4
        end = e["a"] if q % 2 == 0 else e["b"]
        if q < 2:
            self._add(ci, self._pv(p) + self._pv(end), lambda v: (v[0] - v[2], v[1] - v[3]), lambda v: _J_PP)
        else:       # the point opposite an axis end: p = 2 c - end
            J = ((1.0, 0.0, -2.0, 0.0, 1.0, 0.0), (0.0, 1.0, 0.0, -2.0, 0.0, 1.0))
            self._add(ci, self._pv(p) + self._pv(e["c"]) + self._pv(end), lambda v: (v[0] - 2 * v[2] + v[4], v[1] - 2 * v[3] + v[5]), lambda v: J)

    def _shared_end(self, a, b):
        """the end point a line and an arc (or two arcs) have in common, if any."""
        ea, eb = self.ent[a], self.ent[b]
        if eb["type"] != "arc" or ea["type"] not in ("line", "arc"):
            return None
        for p in (ea["a"], ea["b"]):
            if p in (eb["a"], eb["b"]):
                return p
        return None

    def _coincidents(self):
        """{entity id: [what coincident constraints tie it to]} (built once: tangents ask for every pair)."""
        if self._held is None:
            held = {}
            for c in self.cons:
                if c.get("driven") or c.get("type") not in ("coincident", "pointonline"):
                    continue
                a, b = c.get("a"), c.get("b")
                held.setdefault(a, []).append(b)
                held.setdefault(b, []).append(a)
            self._held = held
        return self._held

    def _tangent_anchor(self, line, circ):
        """the end of `line` that a coincident constraint holds on circle / arc `circ`, if any."""
        L = self.ent[line]
        ends = (L["a"], L["b"])
        for other in self._coincidents().get(circ, ()):
            if other in ends:
                return other
        return None

    def _gap(self, a, b):
        """(variables, function) of the positive gap between two parallel lines or two concentric circles / arcs."""
        ta, tb = self._type(a), self._type(b)
        if ta == "line" and tb == "line":
            La, Lb = self.ent[a], self.ent[b]
            vi = self._pv(La["a"]) + self._pv(Lb["a"]) + self._pv(Lb["b"])
            s0 = 1.0 if _pol(*self._x0(vi)) >= 0 else -1.0
            return vi, (lambda v, s0=s0: s0 * _pol(*v))
        if ta in ("circle", "arc") and tb in ("circle", "arc"):
            rva, rfa, _ga = self._radius_vars(a)
            rvb, rfb, _gb = self._radius_vars(b)
            na = len(rva)
            s0 = 1.0 if rfa(self._x0(rva)) >= rfb(self._x0(rvb)) else -1.0
            return rva + rvb, (lambda v, na=na, rfa=rfa, rfb=rfb, s0=s0: s0 * (rfa(v[:na]) - rfb(v[na:])))
        raise ValueError("offset needs two lines or two circles / arcs in each pair")

    def _rim_distance(self, ci, c, d):
        """distance measured to the near / far side of a circle or arc: centre distance + ea * ra + eb * rb = d."""
        a, b = c.get("a"), c.get("b")
        ea, eb = float(c.get("ea") or 0), float(c.get("eb") or 0)
        ta, tb = self._type(a), self._type(b)
        if ta == "line":
            a, b, ta, tb, ea, eb = b, a, tb, ta, eb, ea
        if ta == "line":
            raise ValueError("distance to a circle's edge needs a circle or arc")

        def rad(eid, e):
            if e and self._type(eid) in ("circle", "arc"):
                return self._radius_vars(eid)[:2]
            return [], (lambda v: 0.0)
        rva, rfa = rad(a, ea)
        rvb, rfb = rad(b, eb)
        if not rva and not rvb:
            raise ValueError("distance to a circle's edge needs a circle or arc")
        na, nb = len(rva), len(rvb)
        if tb == "line":
            L = self.ent[b]
            vi = self._pv(self._center(a)) + self._pv(L["a"]) + self._pv(L["b"])
            s0 = 1.0 if _pol(*self._x0(vi)) >= 0 else -1.0
            self._add(ci, vi + rva, lambda v, s0=s0, ea=ea, rfa=rfa, d=d: (s0 * _pol(*v[:6]) + ea * rfa(v[6:]) - d,))
        else:
            vi = self._pv(self._center(a)) + self._pv(self._center(b))
            self._add(ci, vi + rva + rvb, lambda v, ea=ea, eb=eb, rfa=rfa, rfb=rfb, na=na, d=d: (
                math.hypot(v[0] - v[2], v[1] - v[3]) + ea * rfa(v[4:4 + na]) + eb * rfb(v[4 + na:]) - d,))

    def _pol_dist(self, ci, vi, d, s0=None):
        """point (vi[0:2]) at signed distance d from the line vi[2:6]; the side is kept from the current geometry."""
        if s0 is None:
            s0 = 1.0 if _pol(*self._x0(vi)) >= 0 else -1.0
        self._add(ci, vi, lambda v, d=d, s0=s0: (_pol(*v) - s0 * d,), lambda v: (_pol_g(*v),))
        return s0

    def _on_circle(self, ci, p, circ, d):
        """point p on the circle / arc (d = 0) or at distance d from it."""
        rv, rf, rg = self._radius_vars(circ)
        vi = self._pv(p) + self._pv(self._center(circ)) + rv
        if d == 0.0:
            def fn(v, rf=rf):
                return (math.hypot(v[0] - v[2], v[1] - v[3]) - rf(v[4:]),)

            def jac(v, rg=rg):
                ex, ey, _ = _unit(v[0] - v[2], v[1] - v[3])
                return ((ex, ey, -ex, -ey) + tuple(-q for q in rg(v[4:])),)
        else:
            def fn(v, rf=rf, d=d):
                return (abs(math.hypot(v[0] - v[2], v[1] - v[3]) - rf(v[4:])) - d,)

            def jac(v, rf=rf, rg=rg):
                ex, ey, dd = _unit(v[0] - v[2], v[1] - v[3])
                s = 1.0 if dd - rf(v[4:]) >= 0 else -1.0
                return ((s * ex, s * ey, -s * ex, -s * ey) + tuple(-s * q for q in rg(v[4:])),)
        self._add(ci, vi, fn, jac)

    def fix_vars(self):
        """variables frozen by "fix" constraints (and the positions "at" forces, if given)."""
        out = {}
        for c in self.cons:
            if c.get("type") != "fix" or c.get("driven"):
                continue
            eid = c.get("a")
            e = self.ent.get(eid)
            if not e:
                continue
            pts = [eid] if e["type"] == "point" else points_of(e)
            for p in pts:
                if (p, "x") not in self.idx:
                    continue
                at = c.get("at") if p == eid else None
                out[self.idx[(p, "x")]] = None if not at else float(at[0])
                out[self.idx[(p, "y")]] = None if not at else float(at[1])
            if e["type"] == "circle":
                out[self.idx[(eid, "r")]] = None
        return out

    # ------------------------------------------------------------------ evaluation
    def residual(self, x):
        xl = x.tolist() if hasattr(x, "tolist") else list(x)
        out = []
        for q in self.eqs:
            out.extend(q.fn(q.get(xl)))
        return np.array(out, float)

    def jacobian(self, x, rows_of=None):
        """(F, dense J, equation index of every row) for the whole sketch."""
        b = _Block(self, list(range(len(self.eqs))), list(range(self.n)))
        F, J = b.jac(x)
        rows = []
        for ei, q in enumerate(self.eqs):
            rows.extend([ei] * q.m)
        return F, J, rows


def _fd_rows(fn, v, m):
    """central-difference gradient rows for an equation without an analytic one."""
    v = list(v)
    k = len(v)
    rows = [[0.0] * k for _ in range(m)]
    for j in range(k):
        h = 1e-7 * max(1.0, abs(v[j]))
        old = v[j]
        v[j] = old + h
        fp = fn(v)
        v[j] = old - h
        fm = fn(v)
        v[j] = old
        for r in range(m):
            rows[r][j] = (fp[r] - fm[r]) / (2 * h)
    return rows


class _Block:
    """A set of equations with the (free) variables they share: evaluated and solved on its own."""

    def __init__(self, sk: Sketch, eq_ids, var_ids):
        self.sk = sk
        self.eqs = [sk.eqs[i] for i in eq_ids]
        self.eq_ids = list(eq_ids)
        self.vars = list(var_ids)                 # global variable indices (columns)
        self.loc = {g: i for i, g in enumerate(self.vars)}
        self.m = sum(q.m for q in self.eqs)
        nl = len(self.vars)
        self.nl = nl
        flat = []
        row = 0
        for q in self.eqs:
            cols = [self.loc.get(g, nl) for g in q.vi]   # column nl = dropped (a fixed variable)
            for r in range(q.m):
                base = (row + r) * (nl + 1)
                flat.extend(base + c for c in cols)
            row += q.m
        self.flat = np.array(flat, np.int64)
        self._coo = None

    def jac_sparse(self, x):
        """(F, J as a scipy CSR matrix): the same numbers as jac(), for blocks big enough that dense algebra is slow."""
        xl = x.tolist()
        F = []
        vals = []
        for q in self.eqs:
            v = q.get(xl)
            F.extend(q.fn(v))
            rows = q.jac(v) if q.jac else _fd_rows(q.fn, v, q.m)
            for r in rows:
                vals.extend(r)
        if self._coo is None:
            rows, cols = np.divmod(self.flat, self.nl + 1)
            keep = cols < self.nl
            self._coo = (rows[keep], cols[keep], keep)
        rows, cols, keep = self._coo
        J = _sp.csr_matrix((np.array(vals, float)[keep], (rows, cols)), shape=(self.m, self.nl))
        return np.array(F, float), J

    def residual(self, x):
        xl = x.tolist()
        out = []
        for q in self.eqs:
            out.extend(q.fn(q.get(xl)))
        return np.array(out, float)

    def jac(self, x):
        xl = x.tolist()
        F = []
        vals = []
        for q in self.eqs:
            v = q.get(xl)
            f = q.fn(v)
            F.extend(f)
            rows = q.jac(v) if q.jac else _fd_rows(q.fn, v, q.m)
            for r in rows:
                vals.extend(r)
        nl = self.nl
        if not self.m:
            return np.zeros(0), np.zeros((0, nl))
        J = np.bincount(self.flat, weights=np.array(vals, float), minlength=self.m * (nl + 1)).reshape(self.m, nl + 1)[:, :nl]
        return np.array(F, float), J


def _blocks(sk: Sketch, fixed: set):
    """Connected components over the free variables.  Returns (blocks, ground equation ids, unconstrained free vars)."""
    parent = list(range(sk.n))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    ground = []
    eq_root = []
    for ei, q in enumerate(sk.eqs):
        fv = [i for i in q.vi if i not in fixed]
        if not fv:
            ground.append(ei)
            eq_root.append(-1)
            continue
        r = find(fv[0])
        for i in fv[1:]:
            r2 = find(i)
            if r2 != r:
                parent[r2] = r
        eq_root.append(fv[0])
    groups = {}
    for ei, v in enumerate(eq_root):
        if v >= 0:
            groups.setdefault(find(v), []).append(ei)
    members = {}
    lonely = []
    for i in range(sk.n):
        if i in fixed:
            continue
        r = find(i)
        if r in groups:
            members.setdefault(r, []).append(i)
        else:
            lonely.append(i)
    return [_Block(sk, eqs, members[r]) for r, eqs in groups.items()], ground, lonely


def _newton(b: _Block, x, frozen=(), heavy=(), max_iter=60, tol=1e-9):
    """Damped minimum-norm Newton on one block; x is the full variable vector (changed in place on a copy)."""
    frozen = set(frozen)
    free = [i for i in b.vars if i not in frozen]
    if not free:
        F = b.residual(x)
        err = float(np.max(np.abs(F))) if len(F) else 0.0
        return x, err, err < tol
    cols = np.array([b.loc[i] for i in free], int)
    gfree = np.array(free, int)
    # weighted minimum-norm steps: "heavy" variables (the dragged point) resist moving
    winv = np.array([1e-3 if i in heavy else 1.0 for i in free])
    # a big block is mostly zeros (a constraint touches a handful of variables): sparse algebra is several times faster
    sparse = _sp is not None and b.m >= SPARSE_FROM
    all_free = len(free) == b.nl
    F, J = b.jac_sparse(x) if sparse else b.jac(x)
    if len(F) == 0:
        return x, 0.0, True
    err = float(np.max(np.abs(F)))
    lam = 1e-9
    stall = 0
    for _ in range(max_iter):
        if err < tol:
            return x, err, True
        if stall >= 6:          # crawling: the constraints cannot all be met
            return x, err, False
        # minimum-norm damped step: dx = -W Jf^T (Jf W Jf^T + lam I)^-1 F
        dx = None
        if sparse:
            try:
                Jf = J if all_free else J[:, cols]
                JW = Jf.multiply(winv).tocsr() if heavy else Jf
                A = (JW @ Jf.T).tocsc()
                A = A + _sp.diags(lam * (1.0 + A.diagonal()), format="csc")
                y = _spl.splu(A).solve(F)
                if np.all(np.isfinite(y)):
                    dx = -(JW.T @ y)
            except Exception:  # noqa: BLE001  (a singular factor: take the dense road for this step)
                dx = None
        if dx is None:
            Jd = J.toarray() if sparse else J
            Jf = Jd[:, cols]
            JW = Jf * winv
            A = JW @ Jf.T
            A[np.diag_indices_from(A)] += lam * (1.0 + np.diag(A))
            try:
                y = np.linalg.solve(A, F)
            except np.linalg.LinAlgError:
                y = np.linalg.lstsq(A, F, rcond=None)[0]
            dx = -(JW.T @ y)
        # backtracking line search on the max residual
        step = 1.0
        improved = False
        for _ls in range(12):
            xn = x.copy()
            xn[gfree] += step * dx
            Fn = b.residual(xn)
            en = float(np.max(np.abs(Fn))) if len(Fn) else 0.0
            if en < err or en < tol:
                improved = True
                break
            step *= 0.5
        if not improved:
            lam *= 100
            if lam > 1e6:
                return x, err, False
            continue
        lam = max(lam / 10, 1e-12)
        stall = stall + 1 if en > 0.9 * err else 0
        x = xn
        err = en
        F, J = b.jac_sparse(x) if sparse else b.jac(x)
    return x, err, err < tol


# ---------------------------------------------------------------------- solve
def solve(entities: dict, constraints: list, variables: dict | None = None, drag: dict | None = None,
          max_iter: int = 60, tol: float = 1e-9, analyse: bool = True, curves: bool = True) -> SolveResult:
    """Solve the sketch.

    drag = {"point": pid, "to": [x, y]}, {"points": {pid: [x, y], ...}} or {"circle": cid, "r": r} for interactive moves:
    the dragged variables go where asked if the constraints allow it, otherwise as close as possible.  A drag that would
    turn an arc inside out (its sweep jumping through zero / a full turn) is refused: the result is the unchanged sketch
    with "rejected": True.

    curves: also return "polylines": {id: [[x, y] ...]} for the curves a client cannot evaluate itself (splines as the
    kernel builds them, text outlines as "<id>~<n>"); the sketch editor draws those.

    drag = {"call": name, ...} is not a solve at all: it runs a helper of anvil.sketch.service (DXF import, font list)
    through the sketch editor's solve channel.

    Returns {"entities": updated entities (points/radii moved), "ok": bool, "residual": float,
             "dof": int, "free": {eid: bool}, "conflicts": [constraint ids], "redundant": [...], "errors": [...]}"""
    if drag and drag.get("call"):
        from . import service
        return SolveResult(service.call(drag, entities, constraints, variables))
    with _single_thread():
        res = _solve(entities, constraints, variables, drag, max_iter, tol, analyse)
    if curves and any(e.get("type") in ("spline", "text") for e in entities.values()):
        try:
            from . import geometry
            res["polylines"] = geometry.live_polylines(res["entities"], variables)
        except Exception:  # noqa: BLE001  (drawing help only: never fail a solve over it)
            res["polylines"] = {}
    return res


def _solve(entities, constraints, variables, drag, max_iter, tol, analyse):
    sk = Sketch(entities, constraints, variables)
    x = sk.x0.copy()
    fixed = set(sk.fixed_vars)
    for i, at in sk.fix_vars().items():
        fixed.add(i)
        if at is not None:
            x[i] = at
    dragged = []
    if drag:
        pts = {}
        if drag.get("point") in sk.ent and "to" in drag:
            pts[drag["point"]] = drag["to"]
        for pid, to in (drag.get("points") or {}).items():
            pts[pid] = to
        for pid, to in pts.items():
            if pid in sk.ent and sk.ent[pid]["type"] == "point":
                ix, iy = sk.idx[(pid, "x")], sk.idx[(pid, "y")]
                if ix not in fixed:
                    x[ix], x[iy] = float(to[0]), float(to[1])
                    dragged += [ix, iy]
        cid = drag.get("circle")
        if cid in sk.ent and sk.ent[cid]["type"] == "circle":
            ir = sk.idx[(cid, "r")]
            if ir not in fixed:
                x[ir] = max(float(drag["r"]), 1e-6)
                dragged.append(ir)
    dset = set(dragged)

    blocks, ground, lonely = _blocks(sk, fixed)
    ok = True
    err = 0.0
    for b in blocks:
        bd = [i for i in b.vars if i in dset]
        if bd:
            # the dragged variables start where the cursor is and are heavy: they stay there when the constraints
            # allow it and otherwise end up as close as they can (one pass, also when the target is infeasible)
            target = x[bd].copy()
            jump = float(np.max(np.abs(target - sk.x0[bd])))
            x, e, good = _newton(b, x.copy(), heavy=set(bd), max_iter=max_iter, tol=tol)
            dev = float(np.max(np.abs(x[bd] - target)))
            if good and 0 < dev < 0.5 * max(1e-9, jump):
                # the dragged variables came most of the way: the target is probably reachable, and they only stopped
                # short because a lot of other geometry has to move along (each follower pulls the result back a
                # little).  Put them exactly on the target and let the rest follow; if that cannot be solved, the
                # target is out of reach after all and the first answer stands.
                xp = x.copy()
                xp[bd] = target
                xp, ep, gp = _newton(b, xp, frozen=bd, max_iter=5, tol=tol)
                if gp:
                    x, e = xp, ep
        else:
            F = b.residual(x)
            e = float(np.max(np.abs(F))) if len(F) else 0.0
            good = e < tol
            if not good:
                x, e, good = _newton(b, x, max_iter=max_iter, tol=tol)
        ok = ok and good
        err = max(err, e)
    xl = x.tolist()
    for ei in ground:
        q = sk.eqs[ei]
        e = max(abs(f) for f in q.fn(q.get(xl)))
        err = max(err, e)
        if e > 1e-6:
            ok = False

    # circles keep a positive radius
    for eid, e in sk.ent.items():
        if e.get("type") == "circle":
            i = sk.idx[(eid, "r")]
            if x[i] < 0 and i not in fixed:
                x[i] = -x[i]

    res = SolveResult(ok=bool(ok), residual=err, errors=[{"constraint": sk.cons[ci].get("id", ci), "error": m} for ci, m in sk.errors])

    # arcs must not turn inside out
    flipped = []
    x0l = sk._xl0
    xl = x.tolist()
    for eid, e in entities.items():
        if e.get("type") != "arc":
            continue
        try:
            vi = sk._pv(e["c"]) + sk._pv(e["a"]) + sk._pv(e["b"])
        except KeyError:
            continue
        s0 = _arc_sweep(*[x0l[i] for i in vi])
        s1 = _arc_sweep(*[xl[i] for i in vi])
        if abs(s1 - s0) > math.pi:
            flipped.append(eid)
    if flipped:
        res["flipped"] = flipped
        if drag:
            x = sk.x0.copy()
            res["rejected"] = True

    out = {}
    for eid, e in entities.items():
        e2 = dict(e)
        t = e.get("type")
        if t == "point":
            e2["x"] = float(x[sk.idx[(eid, "x")]])
            e2["y"] = float(x[sk.idx[(eid, "y")]])
        elif t == "circle":
            e2["r"] = float(x[sk.idx[(eid, "r")]])
        out[eid] = e2
    res["entities"] = out

    # conflicts: constraints whose equations are still violated
    conflicts = set()
    if not ok:
        xl = x.tolist()
        for q in sk.eqs:
            if q.ci >= 0 and max(abs(f) for f in q.fn(q.get(xl))) > 1e-6:
                conflicts.add(sk.cons[q.ci].get("id", q.ci))
    for ci, _m in sk.errors:
        conflicts.add(sk.cons[ci].get("id", ci))
    res["conflicts"] = sorted(conflicts, key=str)

    if analyse:
        res.update(_analyse(sk, x, fixed, blocks, lonely))
    return res


def _analyse(sk: Sketch, x, fixed=None, blocks=None, lonely=None):
    """Degrees of freedom: which entities are fully defined, and which constraints add nothing (redundant)."""
    if fixed is None:
        fixed = set(sk.fixed_vars) | set(sk.fix_vars())
    if blocks is None:
        blocks, _g, lonely = _blocks(sk, fixed)
    var_free = np.zeros(sk.n, bool)
    dof = len(lonely)
    for i in lonely:
        var_free[i] = True
    redundant = []
    for b in blocks:
        F, J = b.jac(x)
        nl = b.nl
        if J.shape[0] == 0:
            dof += nl
            for i in b.vars:
                var_free[i] = True
            continue
        try:
            _U, s, Vt = np.linalg.svd(J, full_matrices=True)
        except np.linalg.LinAlgError:
            continue
        tol = 1e-7 * max(1.0, s[0] if len(s) else 1.0)
        rank = int(np.sum(s > tol))
        d = nl - rank
        dof += d
        if d > 0:
            mag = np.linalg.norm(Vt[rank:], axis=0)
            for k, i in enumerate(b.vars):
                var_free[i] = mag[k] > 1e-6
        if rank < J.shape[0]:
            # constraints whose rows add no rank to the ones before them (greedy, in document order)
            basis = np.zeros((0, nl))
            pos = 0
            for q in b.eqs:
                added = 0
                for r in range(q.m):
                    row = J[pos + r].copy()
                    n0 = float(np.linalg.norm(row))
                    if len(basis):
                        row -= basis.T @ (basis @ row)
                        row -= basis.T @ (basis @ row)
                    n1 = float(np.linalg.norm(row))
                    if n0 > 1e-12 and n1 > 1e-6 * max(1.0, n0):
                        basis = np.vstack([basis, row / n1])
                        added += 1
                if added < q.m and q.ci >= 0:
                    redundant.append(sk.cons[q.ci].get("id", q.ci))
                pos += q.m
    free = {}
    for eid, e in sk.ent.items():
        if eid in IMPLICIT:
            continue
        if e.get("type") == "point":
            free[eid] = bool(var_free[sk.idx[(eid, "x")]] or var_free[sk.idx[(eid, "y")]])
    for eid, e in sk.ent.items():
        if eid in IMPLICIT:
            continue
        t = e.get("type")
        if t == "point" or not t:
            continue
        try:
            pts = points_of(e)
        except KeyError:
            continue
        if not pts:
            continue
        f = any(free.get(p, False) for p in pts if p not in IMPLICIT)
        if t == "circle":
            f = f or bool(var_free[sk.idx[(eid, "r")]])
        free[eid] = f
    return {"dof": int(dof), "free": free, "redundant": sorted(set(redundant), key=str)}
