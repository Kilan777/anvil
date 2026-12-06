"""Build fully constrained sketches from simple shapes (used by the Claude tools, usable from scripts).

    from anvil.sketch_macros import build
    sk = build([{"rect": {"cx": 0, "cy": 0, "w": "#w", "h": 40}},
                {"circle": {"cx": 0, "cy": 0, "d": "10 mm"}}], variables)
    op("add_feature", type="sketch", params={"plane": [...], "entities": sk["entities"], "constraints": sk["constraints"]})

Every value is a number (mm / degrees) or an expression string ("#w/2", "1/4 in").  Expressions are kept as
the values of the dimension constraints, so the sketch stays parametric and can be edited in the UI like a
hand-drawn one.  Each shape is emitted with exactly the constraints that define it (solver dof == 0).

Shapes (one key per item; add "construction": true to make its curves construction geometry):
  rect        {x, y, w, h}  corner at (x, y)        or  {cx, cy, w, h}  centred (default centre 0, 0)
  circle      {cx, cy, d}   or r
  point       {x, y}
  points      {at: [[x, y], ...]}
  grid        {cx, cy, nx, ny, dx, dy}  centred grid of points   (or x, y = first point)
  bolt_circle {cx, cy, d, n, start}     n points on a circle (or r); start angle in degrees
  line        {x1, y1, x2, y2}
  polyline    {points: [[x, y], ...], closed}
  polygon     {cx, cy, n, r}  regular polygon by circumradius (or d, or across_flats); angle = direction of vertex 1
  slot        {x1, y1, x2, y2, width}  straight slot between two arc centres   or  {cx, cy, length, width, angle}
  arc         {cx, cy, r, start, end}  counter-clockwise from the start angle to the end angle (degrees)
  spline      {points: [[x, y], ...], closed}
  ellipse     {cx, cy, rx, ry, angle}  semi-axes rx (along `angle`, degrees from +X) and ry
  text        {x, y, text, height, font, angle, bold, italic}  letters as closed outlines (Extrude can use them),
              baseline starting at (x, y) and running along `angle`

Returns {"entities", "constraints", "created": [{"shape", "name", "points": [...], "curves": [...],
"center"?: pid, "dims": {label: constraint id}}]}.  Entity ids: points p1.., lines l1.., circles c1.., arcs a1..,
splines s1..; constraint ids k1...
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass

from . import units


class MacroError(ValueError):
    """A shape description that cannot be built (the message says what is wrong and what is accepted)."""


SHAPES = {
    "rect": "{x, y, w, h} corner form, or {cx, cy, w, h} centred (centre defaults to 0, 0)",
    "circle": "{cx, cy, d} or {cx, cy, r}",
    "point": "{x, y}",
    "points": "{at: [[x, y], ...]}",
    "grid": "{cx, cy, nx, ny, dx, dy} centred grid of points, or {x, y, nx, ny, dx, dy} with (x, y) the first point",
    "bolt_circle": "{cx, cy, d, n, start} n points on a circle (d or r; start angle in degrees, default 0)",
    "line": "{x1, y1, x2, y2}",
    "polyline": "{points: [[x, y], ...], closed: bool}",
    "polygon": "{cx, cy, n, r} regular polygon by circumradius (or d, or across_flats); angle = direction of the first vertex",
    "slot": "{x1, y1, x2, y2, width} between the two arc centres, or {cx, cy, length, width, angle} (length = centre to centre)",
    "arc": "{cx, cy, r, start, end} counter-clockwise from start to end angle (degrees)",
    "spline": "{points: [[x, y], ...], closed: bool}",
    "ellipse": "{cx, cy, rx, ry, angle} semi-axes rx (along angle, degrees from +X, default 0) and ry",
    "text": "{x, y, text, height, font, angle, bold, italic} outlines of the letters; baseline from (x, y) along angle",
}
_ALLOWED = {
    "rect": {"x", "y", "cx", "cy", "w", "h"},
    "circle": {"cx", "cy", "d", "r"},
    "point": {"x", "y"},
    "points": {"at"},
    "grid": {"x", "y", "cx", "cy", "nx", "ny", "dx", "dy"},
    "bolt_circle": {"cx", "cy", "d", "r", "n", "start"},
    "line": {"x1", "y1", "x2", "y2"},
    "polyline": {"points", "closed"},
    "polygon": {"cx", "cy", "n", "r", "d", "across_flats", "angle"},
    "slot": {"x1", "y1", "x2", "y2", "cx", "cy", "length", "width", "angle"},
    "arc": {"cx", "cy", "r", "start", "end"},
    "spline": {"points", "closed"},
    "ellipse": {"cx", "cy", "rx", "ry", "angle"},
    "text": {"x", "y", "text", "h", "font", "angle", "bold", "italic"},
}
_ALIASES = {"rectangle": "rect", "box": "rect", "pts": "points", "hole_grid": "grid", "bolt_pattern": "bolt_circle",
            "poly": "polyline", "ngon": "polygon", "hex": "polygon"}
_KEY_ALIASES = {"width": "w", "height": "h", "size": "h", "diameter": "d", "dia": "d", "radius": "r", "sides": "n", "count": "n",
                "start_angle": "start", "end_angle": "end", "rotation": "angle", "pts": "points"}

_SIMPLE = re.compile(r"^\s*[#\w.]+(\s*[A-Za-z°]+)?\s*$")
_LITERAL = re.compile(r"^\s*([-+]?\d+(\.\d*)?|[-+]?\.\d+)\s*(mm|deg|°)?\s*$")


def _num(x: float) -> str:
    s = f"{x:.6f}".rstrip("0").rstrip(".")
    return "0" if s in ("-0", "") else s


@dataclass
class V:
    """A value with its numeric evaluation (mm or degrees) and, unless it is a plain number, its expression."""
    num: float
    expr: str | None = None
    unit: str = "mm"

    @property
    def literal(self) -> bool:
        return self.expr is None

    def text(self) -> str:
        return self.expr if self.expr is not None else f"{_num(self.num)} {self.unit}"

    def same(self, o: "V") -> bool:
        if self.literal and o.literal:
            return abs(self.num - o.num) < 1e-9
        return (not self.literal) and (not o.literal) and self.expr.replace(" ", "") == o.expr.replace(" ", "")

    @property
    def zero(self) -> bool:
        return self.literal and abs(self.num) < 1e-12


def _p(v: V) -> str:
    """Expression text safe to combine with operators."""
    t = v.text()
    return t if _SIMPLE.match(t) and not t.lstrip().startswith("-") else f"({t})"


def _add(a: V, b: V) -> V:
    if a.literal and b.literal:
        return V(a.num + b.num, None, a.unit)
    if a.zero:
        return b
    if b.zero:
        return a
    if b.literal and b.num < 0:
        return V(a.num + b.num, f"{_p(a)} - {_p(V(-b.num, None, b.unit))}", a.unit)
    if (not b.literal) and b.expr.startswith("-") and _balanced(b.expr[1:]):
        return V(a.num + b.num, f"{_p(a)} - {b.expr[1:]}", a.unit)
    return V(a.num + b.num, f"{_p(a)} + {_p(b)}", a.unit)


def _neg(a: V) -> V:
    if a.literal:
        return V(-a.num, None, a.unit)
    e = a.expr.strip()
    if e.startswith("-") and _balanced(e[1:]):
        inner = e[1:].strip()
        if inner.startswith("(") and inner.endswith(")") and _balanced(inner[1:-1]):
            inner = inner[1:-1]
        return V(-a.num, inner, a.unit)
    return V(-a.num, f"-{_p(a)}", a.unit)


def _balanced(s: str) -> bool:
    """True when s is one operand: a simple token, a parenthesised group, or a product / quotient of those
    (so a leading minus applies to all of it)."""
    s = s.strip()
    depth = 0
    for ch in s:
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth < 0:
                return False
        elif ch in "+-" and depth == 0:
            return False
    return depth == 0 and bool(s)


def _scale(a: V, k: float) -> V:
    if abs(k) < 1e-12:
        return V(0.0, None, a.unit)
    if a.literal:
        return V(a.num * k, None, a.unit)
    if abs(k - 1) < 1e-12:
        return a
    if k < 0:
        return _neg(_scale(a, -k))
    inv = 1.0 / k
    if abs(inv - round(inv)) < 1e-9 and round(inv) <= 64:
        return V(a.num * k, f"{_p(a)} / {int(round(inv))}", a.unit)
    return V(a.num * k, f"{_p(a)} * {_num(k)}", a.unit)


class Builder:
    def __init__(self, variables: dict | None = None):
        self.E: dict = {}
        self.C: list = []
        self.vars = variables or {}
        self.counts: dict = {}
        self.created: list = []
        self.cur = None          # the shape record being built
        self.construction = False

    # ------------------------------------------------------------ values
    def val(self, x, what="value", angle=False) -> V:
        unit = "deg" if angle else "mm"
        if isinstance(x, bool) or x is None:
            raise MacroError(f"{what}: expected a number or an expression string, got {x!r}")
        if isinstance(x, (int, float)):
            if not math.isfinite(x):
                raise MacroError(f"{what}: not a finite number")
            return V(float(x), None, unit)
        if not isinstance(x, str):
            raise MacroError(f"{what}: expected a number or an expression string, got {type(x).__name__}")
        try:
            num = units.angle(x, self.vars) if angle else units.length(x, self.vars)
        except units.ExprError as e:
            hint = " (define it with a document variable first)" if "unknown variable" in str(e) else ""
            raise MacroError(f"{what}: {e}{hint}") from e
        m = _LITERAL.match(x)
        if m and (m.group(3) is None or m.group(3) in (("deg", "°") if angle else ("mm",))):
            return V(num, None, unit)
        return V(num, x.strip(), unit)

    def get(self, d: dict, key: str, default=None, what="", angle=False) -> V:
        if key not in d:
            if default is None:
                raise MacroError(f"{what}: missing \"{key}\"")
            return self.val(default, f"{what}.{key}", angle)
        return self.val(d[key], f"{what}.{key}", angle)

    # ------------------------------------------------------------ entities
    def _id(self, prefix: str) -> str:
        self.counts[prefix] = self.counts.get(prefix, 0) + 1
        return f"{prefix}{self.counts[prefix]}"

    def point(self, x: float, y: float) -> str:
        pid = self._id("p")
        self.E[pid] = {"type": "point", "x": round(float(x), 9), "y": round(float(y), 9)}
        self.cur["points"].append(pid)
        return pid

    def line(self, a: str, b: str, construction=False) -> str:
        lid = self._id("l")
        e = {"type": "line", "a": a, "b": b}
        if construction or self.construction:
            e["construction"] = True
        self.E[lid] = e
        if not construction:
            self.cur["curves"].append(lid)
        return lid

    def curve(self, prefix: str, ent: dict, construction=False) -> str:
        cid = self._id(prefix)
        if construction or self.construction:
            ent["construction"] = True
        self.E[cid] = ent
        if not construction:
            self.cur["curves"].append(cid)
        return cid

    # ------------------------------------------------------------ constraints
    def con(self, type_: str, **kw) -> str:
        cid = self._id("k")
        self.C.append({"id": cid, "type": type_, **kw})
        return cid

    def dim(self, type_: str, value: V, label: str | None = None, **kw) -> str:
        cid = self.con(type_, value=value.text(), **kw)
        if label:
            self.C[-1]["macro"] = f"{self.cur['name']}.{label}"
            self.cur["dims"][label] = cid
        return cid

    def locate(self, pid: str, x: V, y: V, label: str = "") -> None:
        """Pin a point at (x, y) from the sketch origin: coincident / aligned when a coordinate is a plain 0,
        otherwise horizontal and vertical dimensions that keep the expressions."""
        if x.zero and y.zero:
            self.con("coincident", a=pid, b="O")
            return
        for axis, v, aligned, dist in (("x", x, "vertical", "hdistance"), ("y", y, "horizontal", "vdistance")):
            if v.zero:
                self.con(aligned, a="O", b=pid)
            else:
                neg = v.num < 0
                self.dim(dist, _neg(v) if neg else v, f"{label}{axis}" if label is not None else None, a="O", b=pid, sign=-1 if neg else 1)

    def direction(self, line: str, ang: V, label="angle") -> None:
        """Constrain the direction of a line (from its first to its second point) to an angle from +X."""
        a = ang.num % 360.0
        if ang.literal:
            if min(a, 360 - a) < 1e-9 or abs(a - 180) < 1e-9:
                self.con("horizontal", a=line)
                return
            if abs(a - 90) < 1e-9 or abs(a - 270) < 1e-9:
                self.con("vertical", a=line)
                return
        if a <= 180:
            v = ang if (not ang.literal and 0 <= ang.num <= 180) else V(a, None, "deg")
        else:
            v = V(360 - a, None, "deg")      # the solver keeps the current side; the magnitude is what is stored
        self.dim("angle", v, label, a="X", b=line)

    # ------------------------------------------------------------ shapes
    def add(self, item: dict) -> None:
        if not isinstance(item, dict) or not item:
            raise MacroError(f"each shape is an object like {{\"rect\": {{...}}}}; got {item!r}. Shapes: {', '.join(SHAPES)}")
        item = dict(item)
        construction = bool(item.pop("construction", False))
        if "type" in item and isinstance(item["type"], str) and len(item) >= 1 and item["type"] in {**SHAPES, **_ALIASES}:
            kind = item.pop("type")                      # also accept {"type": "rect", "w": ...}
            spec = item
        elif len(item) == 1:
            kind, spec = next(iter(item.items()))
        else:
            raise MacroError(f"a shape has exactly one key naming it, e.g. {{\"circle\": {{\"cx\": 0, \"cy\": 0, \"d\": 10}}}}; got keys {sorted(item)}")
        kind = _ALIASES.get(kind, kind)
        if kind not in SHAPES:
            raise MacroError(f"unknown shape \"{kind}\". Shapes: " + "; ".join(f"{k} {v}" for k, v in SHAPES.items()))
        if kind == "points" and isinstance(spec, list):
            spec = {"at": spec}
        if kind == "points" and isinstance(spec, dict) and "points" in spec and "at" not in spec:
            spec = {**{k: v for k, v in spec.items() if k != "points"}, "at": spec["points"]}
        if kind in ("polyline", "spline") and isinstance(spec, list):
            spec = {"points": spec}
        if kind == "text" and isinstance(spec, str):
            spec = {"text": spec}
        if not isinstance(spec, dict):
            raise MacroError(f"{kind}: expected an object: {SHAPES[kind]}")
        spec = {_KEY_ALIASES.get(k, k) if not (kind == "slot" and k == "width") else k: v for k, v in spec.items()}
        if "construction" in spec:
            construction = bool(spec.pop("construction")) or construction
        bad = sorted(set(spec) - _ALLOWED[kind])
        if bad:
            raise MacroError(f"{kind}: unknown key(s) {bad}. Accepted: {SHAPES[kind]}")
        n = sum(1 for c in self.created if c["shape"] == kind) + 1
        self.cur = {"shape": kind, "name": f"{kind}{n}", "points": [], "curves": [], "dims": {}}
        self.construction = construction
        getattr(self, "_" + kind)(spec, self.cur["name"])
        self.created.append(self.cur)
        self.cur = None
        self.construction = False

    def _rect(self, s, what):
        w, h = self.get(s, "w", what=what), self.get(s, "h", what=what)
        if w.num <= 0 or h.num <= 0:
            raise MacroError(f"{what}: w and h must be positive (got {w.num:g} x {h.num:g})")
        corner = "x" in s or "y" in s
        if corner and ("cx" in s or "cy" in s):
            raise MacroError(f"{what}: give either the corner (x, y) or the centre (cx, cy), not both")
        if corner:
            x, y = self.get(s, "x", 0, what), self.get(s, "y", 0, what)
            x0, y0 = x.num, y.num
        else:
            cx, cy = self.get(s, "cx", 0, what), self.get(s, "cy", 0, what)
            x0, y0 = cx.num - w.num / 2, cy.num - h.num / 2
        p1, p2 = self.point(x0, y0), self.point(x0 + w.num, y0)
        p3, p4 = self.point(x0 + w.num, y0 + h.num), self.point(x0, y0 + h.num)
        l1, l2, l3, l4 = self.line(p1, p2), self.line(p2, p3), self.line(p3, p4), self.line(p4, p1)
        self.con("horizontal", a=l1)
        self.con("horizontal", a=l3)
        self.con("vertical", a=l2)
        self.con("vertical", a=l4)
        if corner:
            self.locate(p1, x, y)
        else:
            if cx.zero and cy.zero:
                self.con("midpoint", a="O", b=self.line(p1, p3, construction=True))
            else:
                # the centre point sits between two half diagonals, so it belongs to curves (features that take
                # "the free points of a sketch" as locations must not pick it up)
                pc = self.point(cx.num, cy.num)
                self.cur["center"] = pc
                h1, h2 = self.line(p1, pc, construction=True), self.line(pc, p3, construction=True)
                self.locate(pc, cx, cy, "c")
                self.con("parallel", a=h1, b=h2)
                self.con("equal", a=h1, b=h2)
        self.dim("length", w, "w", a=l1)
        self.dim("length", h, "h", a=l2)

    def _circle(self, s, what):
        cx, cy = self.get(s, "cx", 0, what), self.get(s, "cy", 0, what)
        if ("d" in s) == ("r" in s):
            raise MacroError(f"{what}: give the diameter \"d\" or the radius \"r\" (one of them)")
        size = self.get(s, "d" if "d" in s else "r", what=what)
        if size.num <= 0:
            raise MacroError(f"{what}: the {'diameter' if 'd' in s else 'radius'} must be positive")
        pc = self.point(cx.num, cy.num)
        self.cur["center"] = pc
        c = self.curve("c", {"type": "circle", "c": pc, "r": size.num / 2 if "d" in s else size.num})
        self.locate(pc, cx, cy, "c")
        self.dim("diameter" if "d" in s else "radius", size, "d" if "d" in s else "r", a=c)

    def _point(self, s, what):
        x, y = self.get(s, "x", 0, what), self.get(s, "y", 0, what)
        self.locate(self.point(x.num, y.num), x, y)

    def _xy_list(self, pts, what, minimum):
        if not isinstance(pts, list) or len(pts) < minimum or not all(isinstance(p, (list, tuple)) and len(p) == 2 for p in pts):
            raise MacroError(f"{what}: expected at least {minimum} [x, y] pair(s)")
        return [(self.val(p[0], f"{what}[{i}].x"), self.val(p[1], f"{what}[{i}].y")) for i, p in enumerate(pts)]

    def _points(self, s, what):
        for i, (x, y) in enumerate(self._xy_list(s.get("at"), what + ".at", 1)):
            self.locate(self.point(x.num, y.num), x, y, f"p{i + 1}")

    def _grid(self, s, what):
        try:
            nx, ny = int(s.get("nx", 1)), int(s.get("ny", 1))
        except (TypeError, ValueError) as e:
            raise MacroError(f"{what}: nx and ny are whole numbers") from e
        if nx < 1 or ny < 1 or nx * ny > 2000:
            raise MacroError(f"{what}: nx and ny must be at least 1 (and nx * ny at most 2000)")
        dx = self.get(s, "dx", 0, what) if nx > 1 else V(0.0)
        dy = self.get(s, "dy", 0, what) if ny > 1 else V(0.0)
        if (nx > 1 and "dx" not in s) or (ny > 1 and "dy" not in s):
            raise MacroError(f"{what}: give the spacing dx (and dy when ny > 1)")
        corner = "x" in s or "y" in s
        if corner:
            bx, by = self.get(s, "x", 0, what), self.get(s, "y", 0, what)
        else:
            cx, cy = self.get(s, "cx", 0, what), self.get(s, "cy", 0, what)
        n = 0
        for j in range(ny):
            for i in range(nx):
                ki, kj = (i, j) if corner else (i - (nx - 1) / 2, j - (ny - 1) / 2)
                x = _add(bx if corner else cx, _scale(dx, ki))
                y = _add(by if corner else cy, _scale(dy, kj))
                n += 1
                self.locate(self.point(x.num, y.num), x, y, f"p{n}")

    def _bolt_circle(self, s, what):
        cx, cy = self.get(s, "cx", 0, what), self.get(s, "cy", 0, what)
        if ("d" in s) == ("r" in s):
            raise MacroError(f"{what}: give the diameter \"d\" or the radius \"r\" of the circle the points sit on")
        r = self.get(s, "r", what=what) if "r" in s else _scale(self.get(s, "d", what=what), 0.5)
        try:
            n = int(s.get("n", 0))
        except (TypeError, ValueError) as e:
            raise MacroError(f"{what}: n is a whole number") from e
        if n < 1 or n > 720:
            raise MacroError(f"{what}: n (number of points) must be between 1 and 720")
        start = self.get(s, "start", 0, what, angle=True)
        for i in range(n):
            a = math.radians(start.num + 360.0 * i / n)
            ca, sa = round(math.cos(a), 12), round(math.sin(a), 12)
            x, y = _add(cx, _scale(r, ca)), _add(cy, _scale(r, sa))
            self.locate(self.point(x.num, y.num), x, y, f"p{i + 1}")

    def _line(self, s, what):
        for k in ("x1", "y1", "x2", "y2"):
            if k not in s:
                raise MacroError(f"{what}: missing \"{k}\" ({SHAPES['line']})")
        self._polyline({"points": [[s["x1"], s["y1"]], [s["x2"], s["y2"]]]}, what)

    def _polyline(self, s, what):
        pts = self._xy_list(s.get("points"), what + ".points", 2)
        closed = bool(s.get("closed", False))
        if closed and pts[0][0].same(pts[-1][0]) and pts[0][1].same(pts[-1][1]):
            pts = pts[:-1]                              # the first point repeated at the end
        if closed and len(pts) < 3:
            raise MacroError(f"{what}: a closed polyline needs at least 3 different points")
        ids = [self.point(x.num, y.num) for x, y in pts]
        n = len(ids)
        lines = [self.line(ids[i], ids[(i + 1) % n]) for i in range(n if closed else n - 1)]
        for i in range(len(lines)):
            a, b = pts[i], pts[(i + 1) % n]
            if math.hypot(a[0].num - b[0].num, a[1].num - b[1].num) < 1e-9:
                raise MacroError(f"{what}: points {i + 1} and {(i + 1) % n + 1} are in the same place")
        self.locate(ids[0], pts[0][0], pts[0][1], "p1")
        for i in range(1, n):
            (x, y), (px, py) = pts[i], pts[i - 1]
            ln = lines[i - 1]
            if x.same(px):                              # straight up / across from the previous point: keep that intent
                self.con("vertical", a=ln)
            elif x.zero:
                self.con("vertical", a="O", b=ids[i])
            else:
                neg = x.num < 0
                self.dim("hdistance", _neg(x) if neg else x, f"p{i + 1}x", a="O", b=ids[i], sign=-1 if neg else 1)
            if y.same(py):
                self.con("horizontal", a=ln)
            elif y.zero:
                self.con("horizontal", a="O", b=ids[i])
            else:
                neg = y.num < 0
                self.dim("vdistance", _neg(y) if neg else y, f"p{i + 1}y", a="O", b=ids[i], sign=-1 if neg else 1)

    def _spline(self, s, what):
        pts = self._xy_list(s.get("points"), what + ".points", 2)
        closed = bool(s.get("closed", False))
        if closed and len(pts) < 3:
            raise MacroError(f"{what}: a closed spline needs at least 3 points")
        ids = []
        for i, (x, y) in enumerate(pts):
            pid = self.point(x.num, y.num)
            ids.append(pid)
            self.locate(pid, x, y, f"p{i + 1}")
        self.curve("s", {"type": "spline", "pts": ids, "closed": closed})

    def _polygon(self, s, what):
        cx, cy = self.get(s, "cx", 0, what), self.get(s, "cy", 0, what)
        try:
            n = int(s.get("n", 6))
        except (TypeError, ValueError) as e:
            raise MacroError(f"{what}: n (number of sides) is a whole number") from e
        if n < 3 or n > 200:
            raise MacroError(f"{what}: n (number of sides) must be between 3 and 200")
        given = [k for k in ("r", "d", "across_flats") if k in s]
        if len(given) != 1:
            raise MacroError(f"{what}: give one size: r (circumradius), d (circumscribed diameter) or across_flats")
        v = self.get(s, given[0], what=what)
        if v.num <= 0:
            raise MacroError(f"{what}: the size must be positive")
        if given[0] == "r":
            r = v
        elif given[0] == "d":
            r = _scale(v, 0.5)
        else:
            k = 1.0 / (2.0 * math.cos(math.pi / n))
            r = V(v.num * k, None) if v.literal else V(v.num * k, f"{_p(v)} / (2 * cos({_num(180.0 / n)}))")
        ang = self.get(s, "angle", 0, what, angle=True)
        pc = self.point(cx.num, cy.num)
        self.cur["center"] = pc
        circ = self.curve("c", {"type": "circle", "c": pc, "r": r.num}, construction=True)
        vs = []
        for i in range(n):
            a = math.radians(ang.num + 360.0 * i / n)
            vs.append(self.point(cx.num + r.num * math.cos(a), cy.num + r.num * math.sin(a)))
        lines = [self.line(vs[i], vs[(i + 1) % n]) for i in range(n)]
        self.locate(pc, cx, cy, "c")
        self.dim("radius", r, "r", a=circ)
        for p in vs:
            self.con("coincident", a=p, b=circ)
        for i in range(n - 1):
            self.con("equal", a=lines[i], b=lines[i + 1])
        spoke = self.line(pc, vs[0], construction=True)
        self.direction(spoke, ang)

    def _slot(self, s, what):
        width = self.get(s, "width", what=what)
        if width.num <= 0:
            raise MacroError(f"{what}: width must be positive")
        if "x1" in s or "x2" in s or "y1" in s or "y2" in s:
            if "cx" in s or "length" in s:
                raise MacroError(f"{what}: give either the two arc centres (x1, y1, x2, y2) or cx, cy, length, angle")
            x1, y1 = self.get(s, "x1", 0, what), self.get(s, "y1", 0, what)
            x2, y2 = self.get(s, "x2", 0, what), self.get(s, "y2", 0, what)
        else:
            cx, cy = self.get(s, "cx", 0, what), self.get(s, "cy", 0, what)
            length = self.get(s, "length", what=what)
            a = math.radians(self.get(s, "angle", 0, what, angle=True).num)
            ca, sa = round(math.cos(a), 12), round(math.sin(a), 12)
            half = _scale(length, 0.5)
            x1, y1 = _add(cx, _scale(half, -ca)), _add(cy, _scale(half, -sa))
            x2, y2 = _add(cx, _scale(half, ca)), _add(cy, _scale(half, sa))
        L = math.hypot(x2.num - x1.num, y2.num - y1.num)
        if L < 1e-9:
            raise MacroError(f"{what}: the two arc centres are in the same place (use a circle instead)")
        dx, dy = (x2.num - x1.num) / L, (y2.num - y1.num) / L
        nx, ny, r = -dy, dx, width.num / 2
        c1, c2 = self.point(x1.num, y1.num), self.point(x2.num, y2.num)
        t1, b1 = self.point(x1.num + r * nx, y1.num + r * ny), self.point(x1.num - r * nx, y1.num - r * ny)
        b2, t2 = self.point(x2.num - r * nx, y2.num - r * ny), self.point(x2.num + r * nx, y2.num + r * ny)
        self.curve("a", {"type": "arc", "c": c1, "a": t1, "b": b1})
        self.curve("a", {"type": "arc", "c": c2, "a": b2, "b": t2})
        self.line(b1, b2)
        self.line(t2, t1)
        axis = self.line(c1, c2, construction=True)
        cap1, cap2 = self.line(t1, b1, construction=True), self.line(b2, t2, construction=True)
        self.locate(c1, x1, y1, "c1")
        self.locate(c2, x2, y2, "c2")
        self.con("coincident", a=c1, b=cap1)
        self.con("coincident", a=c2, b=cap2)
        self.con("perpendicular", a=cap1, b=axis)
        self.con("perpendicular", a=cap2, b=axis)
        self.dim("length", width, "width", a=cap1)
        self.con("equal", a=cap1, b=cap2)

    def _arc(self, s, what):
        cx, cy = self.get(s, "cx", 0, what), self.get(s, "cy", 0, what)
        r = self.get(s, "r", what=what)
        if r.num <= 0:
            raise MacroError(f"{what}: r must be positive")
        a0, a1 = self.get(s, "start", what=what, angle=True), self.get(s, "end", what=what, angle=True)
        if abs((a1.num - a0.num) % 360.0) < 1e-9:
            raise MacroError(f"{what}: start and end are the same direction (use a circle for a full turn)")
        pc = self.point(cx.num, cy.num)
        self.cur["center"] = pc
        pa = self.point(cx.num + r.num * math.cos(math.radians(a0.num)), cy.num + r.num * math.sin(math.radians(a0.num)))
        pb = self.point(cx.num + r.num * math.cos(math.radians(a1.num)), cy.num + r.num * math.sin(math.radians(a1.num)))
        arc = self.curve("a", {"type": "arc", "c": pc, "a": pa, "b": pb})
        ra, rb = self.line(pc, pa, construction=True), self.line(pc, pb, construction=True)
        self.locate(pc, cx, cy, "c")
        self.dim("radius", r, "r", a=arc)
        self.direction(ra, a0, "start")
        self.direction(rb, a1, "end")


    def _ellipse(self, s, what):
        cx, cy = self.get(s, "cx", 0, what), self.get(s, "cy", 0, what)
        rx, ry = self.get(s, "rx", what=what), self.get(s, "ry", what=what)
        if rx.num <= 0 or ry.num <= 0:
            raise MacroError(f"{what}: rx and ry must be positive")
        ang = self.get(s, "angle", 0, what, angle=True)
        ca, sa = math.cos(math.radians(ang.num)), math.sin(math.radians(ang.num))
        pc = self.point(cx.num, cy.num)
        self.cur["center"] = pc
        pa = self.point(cx.num + rx.num * ca, cy.num + rx.num * sa)
        pb = self.point(cx.num - ry.num * sa, cy.num + ry.num * ca)
        self.curve("e", {"type": "ellipse", "c": pc, "a": pa, "b": pb})
        axis = self.line(pc, pa, construction=True)
        self.locate(pc, cx, cy, "c")
        self.dim("distance", rx, "rx", a=pc, b=pa)
        self.dim("distance", ry, "ry", a=pc, b=pb)
        self.direction(axis, ang, "angle")

    def _text(self, s, what):
        txt = s.get("text")
        if not isinstance(txt, str) or not txt.strip():
            raise MacroError(f"{what}: \"text\" must be a non-empty string")
        x, y = self.get(s, "x", 0, what), self.get(s, "y", 0, what)
        h = self.get(s, "h", 10, what)
        if h.num <= 0:
            raise MacroError(f"{what}: the height must be positive")
        ang = self.get(s, "angle", 0, what, angle=True)
        run = max(h.num * 0.6 * len(txt), h.num)          # the baseline line: about as long as the words
        pa = self.point(x.num, y.num)
        pb = self.point(x.num + run * math.cos(math.radians(ang.num)), y.num + run * math.sin(math.radians(ang.num)))
        ent = {"type": "text", "a": pa, "b": pb, "text": txt, "font": str(s.get("font") or "Arial"), "h": h.text() if not h.literal else _num(h.num)}
        for k in ("bold", "italic"):
            if s.get(k):
                ent[k] = True
        self.curve("t", ent)
        base = self.line(pa, pb, construction=True)
        self.locate(pa, x, y, "")
        self.dim("length", V(run), None, a=base)
        self.direction(base, ang, "angle")


def build(shapes: list, variables: dict | None = None) -> dict:
    """Entities + constraints for a list of shapes (see the module docstring).  `variables` are the document
    variables ({name: anvil.units.Q or number}), needed when expressions use #names."""
    if isinstance(shapes, dict):
        shapes = [shapes]
    if not isinstance(shapes, list) or not shapes:
        raise MacroError("shapes: expected a non-empty list like [{\"rect\": {\"w\": 60, \"h\": 40}}]. Shapes: " + ", ".join(SHAPES))
    b = Builder(variables)
    for i, item in enumerate(shapes):
        try:
            b.add(item)
        except MacroError as e:
            raise MacroError(f"shapes[{i}]: {e}") from e
    return {"entities": b.E, "constraints": b.C, "created": b.created}


def free_points(entities: dict) -> list:
    """Ids of points no curve uses (hole / nut locations)."""
    used = set()
    for e in entities.values():
        for k in ("a", "b", "c", "s", "e", "p"):
            if isinstance(e.get(k), str):
                used.add(e[k])
        used.update(e.get("pts", []))
        used.update((e.get("tan") or {}).values())
    return [pid for pid, e in entities.items() if e.get("type") == "point" and pid not in used and not e.get("fixed")]
