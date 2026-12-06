"""Read a DXF drawing as sketch entities (Insert DXF in the sketch editor).

    from anvil.sketch.dxf import import_text
    r = import_text(open("part.dxf", encoding="utf-8", errors="replace").read())
    r["entities"]   # points, lines, circles, arcs, ellipses, elliptical arcs, B-splines in the sketch's own format (mm)

Lines, circles, arcs, ellipses (whole or partial), polylines with bulges, splines (as B-splines by control points,
or through their fit points) and points are read, blocks (INSERT) are expanded.  End points that sit on top of each
other become one shared sketch point, so the outline stays connected and closes regions.  Nothing is constrained.
"""
from __future__ import annotations

import io
import math

# $INSUNITS -> millimetres per drawing unit
_UNITS = {1: 25.4, 2: 304.8, 3: 1609344.0, 4: 1.0, 5: 10.0, 6: 1000.0, 7: 1e6, 8: 25.4e-6, 9: 0.0254, 10: 914.4,
          11: 1e-7, 12: 1e-6, 13: 1e-3, 14: 100.0, 15: 1e4, 16: 1e5}


class _Builder:
    def __init__(self, scale=1.0, tol=1e-6):
        self.E = {}
        self.n = {}
        self.scale = scale
        self.tol = tol
        self.grid = {}
        self.skipped = {}
        self.count = 0

    def _id(self, prefix):
        self.n[prefix] = self.n.get(prefix, 0) + 1
        return f"{prefix}{self.n[prefix]}"

    def pt(self, x, y, share=True):
        x, y = float(x) * self.scale, float(y) * self.scale
        key = (round(x / (self.tol * 10)), round(y / (self.tol * 10)))
        if share:
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    pid = self.grid.get((key[0] + dx, key[1] + dy))
                    if pid is not None and math.hypot(self.E[pid]["x"] - x, self.E[pid]["y"] - y) <= self.tol:
                        return pid
        pid = self._id("p")
        self.E[pid] = {"type": "point", "x": x, "y": y}
        if share:
            self.grid[key] = pid
        return pid

    def add(self, prefix, ent):
        eid = self._id(prefix)
        self.E[eid] = ent
        self.count += 1
        return eid

    # ---- shapes (drawing units, already in the drawing's world XY)
    def line(self, p, q):
        if math.hypot(q[0] - p[0], q[1] - p[1]) * self.scale < self.tol:
            return
        a, b = self.pt(*p), self.pt(*q)
        if a != b:
            self.add("l", {"type": "line", "a": a, "b": b})

    def circle(self, c, r):
        if r * self.scale > self.tol:
            self.add("c", {"type": "circle", "c": self.pt(*c, share=False), "r": float(r) * self.scale})

    def arc(self, c, r, a0, a1):
        """counter-clockwise from angle a0 to a1 (radians)."""
        if r * self.scale <= self.tol:
            return
        if abs((a1 - a0) % (2 * math.pi)) < 1e-9:
            self.circle(c, r)
            return
        pa = self.pt(c[0] + r * math.cos(a0), c[1] + r * math.sin(a0))
        pb = self.pt(c[0] + r * math.cos(a1), c[1] + r * math.sin(a1))
        self.add("a", {"type": "arc", "c": self.pt(*c, share=False), "a": pa, "b": pb})

    def ellipse(self, c, major, ratio, t0, t1):
        """centre, major axis vector, minor / major, counter-clockwise from parameter t0 to t1."""
        mx, my = major
        nx, ny = -my * ratio, mx * ratio
        if math.hypot(mx, my) * self.scale <= self.tol or ratio <= 1e-9:
            return
        cid = self.pt(*c, share=False)
        a = self.pt(c[0] + mx, c[1] + my, share=False)
        b = self.pt(c[0] + nx, c[1] + ny, share=False)
        if abs((t1 - t0) % (2 * math.pi)) < 1e-9:
            self.add("e", {"type": "ellipse", "c": cid, "a": a, "b": b})
            return

        def at(t):
            return self.pt(c[0] + mx * math.cos(t) + nx * math.sin(t), c[1] + my * math.cos(t) + ny * math.sin(t))
        self.add("ea", {"type": "earc", "c": cid, "a": a, "b": b, "s": at(t0), "e": at(t1)})

    def bulge(self, p, q, b):
        """polyline segment from p to q with bulge b (0 = straight, > 0 = counter-clockwise arc)."""
        if abs(b) < 1e-12:
            self.line(p, q)
            return
        dx, dy = q[0] - p[0], q[1] - p[1]
        d = math.hypot(dx, dy)
        if d * self.scale < self.tol:
            return
        h = (d / 2) * (1 - b * b) / (2 * b)             # centre: this far to the left of the chord's middle
        c = ((p[0] + q[0]) / 2 - dy / d * h, (p[1] + q[1]) / 2 + dx / d * h)
        r = math.hypot(p[0] - c[0], p[1] - c[1])
        a, e = (p, q) if b > 0 else (q, p)
        pa, pb = self.pt(*a), self.pt(*e)
        if pa != pb and r * self.scale > self.tol:
            self.add("a", {"type": "arc", "c": self.pt(*c, share=False), "a": pa, "b": pb})

    def polyline(self, pts, closed):
        """pts: [(x, y, bulge)]."""
        n = len(pts)
        for i in range(n if closed else n - 1):
            p, q = pts[i], pts[(i + 1) % n]
            self.bulge((p[0], p[1]), (q[0], q[1]), p[2])

    def through(self, pts, closed=False):
        ids = []
        for p in pts:
            pid = self.pt(p[0], p[1])
            if not ids or ids[-1] != pid:
                ids.append(pid)
        if closed and len(ids) > 2 and ids[0] == ids[-1]:
            ids = ids[:-1]
        if len(ids) >= 2:
            self.add("s", {"type": "spline", "pts": ids, "closed": bool(closed)})

    def bspline(self, ctrl, degree, knots, weights):
        n = len(ctrl)
        if n < 2:
            return
        if degree <= 1:
            for i in range(n - 1):
                self.line(ctrl[i], ctrl[i + 1])
            return
        ids = [self.pt(p[0], p[1], share=(i in (0, n - 1))) for i, p in enumerate(ctrl)]
        e = {"type": "bezier", "pts": ids}
        k0, k1 = knots[0], knots[-1]
        plain = n == degree + 1
        if not plain:
            e["deg"] = int(degree)
            e["knots"] = [round((k - k0) / ((k1 - k0) or 1.0), 12) for k in knots]
        if weights and any(abs(w - 1.0) > 1e-12 for w in weights):
            e["w"] = [float(w) for w in weights]
        self.add("bz", e)

    def skip(self, kind):
        self.skipped[kind] = self.skipped.get(kind, 0) + 1


def _flip(ent):
    """True when the entity's own plane faces away from +Z (its angles then run the other way round)."""
    try:
        return ent.dxf.extrusion.z < 0
    except Exception:  # noqa: BLE001
        return False


def _wcs(ent, p):
    try:
        w = ent.ocs().to_wcs(p)
        return float(w.x), float(w.y)
    except Exception:  # noqa: BLE001
        return float(p[0]), float(p[1])


def _add(B: _Builder, ent, depth=0):  # noqa: C901
    t = ent.dxftype()
    d = ent.dxf
    if t == "LINE":
        B.line((d.start.x, d.start.y), (d.end.x, d.end.y))
    elif t == "CIRCLE":
        B.circle(_wcs(ent, d.center), d.radius)
    elif t == "ARC":
        c = _wcs(ent, d.center)
        a0, a1 = math.radians(d.start_angle), math.radians(d.end_angle)
        if _flip(ent):
            a0, a1 = math.pi - a1, math.pi - a0
        B.arc(c, d.radius, a0, a1)
    elif t == "ELLIPSE":
        mj = (d.major_axis.x, d.major_axis.y)
        t0, t1 = float(d.start_param), float(d.end_param)
        if _flip(ent):
            t0, t1 = -t1, -t0
        B.ellipse((d.center.x, d.center.y), mj, float(d.ratio), t0, t1)
    elif t == "LWPOLYLINE":
        flip = _flip(ent)
        pts = []
        for x, y, b in ent.get_points("xyb"):
            wx, wy = _wcs(ent, (x, y, d.get("elevation", 0.0)))
            pts.append((wx, wy, -b if flip else b))
        B.polyline(pts, bool(ent.closed))
    elif t == "POLYLINE":
        if not (ent.is_2d_polyline or ent.is_3d_polyline):
            B.skip(t)
            return
        flip = _flip(ent)
        pts = []
        for v in ent.vertices:
            loc = v.dxf.location
            wx, wy = _wcs(ent, loc) if ent.is_2d_polyline else (loc.x, loc.y)
            b = float(v.dxf.get("bulge", 0.0) or 0.0)
            pts.append((wx, wy, -b if flip else b))
        B.polyline(pts, bool(ent.is_closed))
    elif t == "SPLINE":
        try:
            ct = ent.construction_tool()
            ctrl = [(p.x, p.y) for p in ct.control_points]
            deg = int(ct.degree)
            knots = [float(k) for k in ct.knots()]
            weights = [float(w) for w in (ct.weights() or [])]
            clamped = len(knots) == len(ctrl) + deg + 1 and abs(knots[deg] - knots[0]) < 1e-9 and abs(knots[-1] - knots[-deg - 1]) < 1e-9
            if ctrl and clamped:
                B.bspline(ctrl, deg, knots, weights)
            else:           # periodic or unusual knots: a smooth curve through points on it
                pts = [(p.x, p.y) for p in ct.approximate(max(24, 6 * len(ctrl)))]
                B.through(pts, closed=math.hypot(pts[0][0] - pts[-1][0], pts[0][1] - pts[-1][1]) < 1e-9)
        except Exception:  # noqa: BLE001
            fit = [(p[0], p[1]) for p in getattr(ent, "fit_points", [])]
            if len(fit) >= 2:
                B.through(fit, closed=bool(ent.closed))
            else:
                B.skip(t)
    elif t == "POINT":
        B.pt(d.location.x, d.location.y)
        B.count += 1
    elif t == "INSERT" and depth < 8:
        try:
            for v in ent.virtual_entities():
                _add(B, v, depth + 1)
        except Exception:  # noqa: BLE001
            B.skip(t)
    else:
        B.skip(t)


def import_text(text: str, tol: float = 1e-6) -> dict:
    """Sketch entities of a DXF file given as text.

    -> {"entities": {...}, "constraints": [], "count": curves read, "skipped": {DXF type: n},
        "bbox": [[x0, y0], [x1, y1]] of the points (mm), "units": mm per drawing unit}"""
    import ezdxf
    try:
        doc = ezdxf.read(io.StringIO(text))
    except Exception as ex:  # noqa: BLE001
        try:
            from ezdxf import recover
            doc, _aud = recover.read(io.BytesIO(text.encode("utf-8", "replace")))
        except Exception:  # noqa: BLE001
            raise ValueError(f"this is not a DXF file that can be read ({ex})") from ex
    try:
        scale = _UNITS.get(int(doc.header.get("$INSUNITS", 0) or 0), 1.0)
    except Exception:  # noqa: BLE001
        scale = 1.0
    B = _Builder(scale, tol)
    for ent in doc.modelspace():
        try:
            _add(B, ent)
        except Exception:  # noqa: BLE001
            B.skip(ent.dxftype())
    pts = [(e["x"], e["y"]) for e in B.E.values() if e["type"] == "point"]
    bbox = [[min(p[0] for p in pts), min(p[1] for p in pts)], [max(p[0] for p in pts), max(p[1] for p in pts)]] if pts else None
    return {"entities": B.E, "constraints": [], "count": B.count, "skipped": B.skipped, "bbox": bbox, "units": scale}
