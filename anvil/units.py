"""Expressions with units.

Every numeric parameter in an Anvil document is an expression string such as
"10 mm", "1/4 in", "#thk * 2 + 0.5", "30 deg", "width / 2".  Lengths evaluate to
millimetres, angles to degrees.  A bare number takes the parameter's default unit: degrees for
angles, and for lengths the document's unit (mm unless the document says otherwise; the unit travels
with the variables as the reserved entry UNIT_KEY, see resolve_variables).

Variables are referenced as `#name` (Onshape style) or plain `name`.
"""
from __future__ import annotations

import ast
import math
import operator
import re
import threading

# dimension = (length_exp, angle_exp)
LENGTH = (1, 0)
ANGLE = (0, 1)
NONE = (0, 0)

_UNITS = {
    # length -> mm
    "mm": (1.0, LENGTH), "millimeter": (1.0, LENGTH), "millimeters": (1.0, LENGTH),
    "cm": (10.0, LENGTH), "m": (1000.0, LENGTH), "meter": (1000.0, LENGTH), "meters": (1000.0, LENGTH),
    "um": (1e-3, LENGTH), "micron": (1e-3, LENGTH),
    "in": (25.4, LENGTH), "inch": (25.4, LENGTH), "inches": (25.4, LENGTH),
    "ft": (304.8, LENGTH), "foot": (304.8, LENGTH), "feet": (304.8, LENGTH), "thou": (0.0254, LENGTH), "mil": (0.0254, LENGTH),
    "yd": (914.4, LENGTH),
    # angle -> deg
    "deg": (1.0, ANGLE), "degree": (1.0, ANGLE), "degrees": (1.0, ANGLE), "°": (1.0, ANGLE),
    "rad": (180.0 / math.pi, ANGLE), "radian": (180.0 / math.pi, ANGLE), "radians": (180.0 / math.pi, ANGLE),
}


DOC_UNITS = ("mm", "cm", "m", "in", "ft")
UNIT_KEY = "__unit__"            # variables[UNIT_KEY] = Q(mm per document unit, LENGTH) when the document is not in mm
_ctx = threading.local()         # .f = mm per bare length number while an expression is being evaluated


def unit_factor(variables) -> float:
    """Millimetres per document length unit for this set of variables (1 for a millimetre document)."""
    q = (variables or {}).get(UNIT_KEY)
    return q.v if isinstance(q, Q) else 1.0


def _lenf() -> float:
    return getattr(_ctx, "f", 1.0)


class Q:
    """A value with a dimension (length exponent, angle exponent)."""
    __slots__ = ("v", "d")

    def __init__(self, v, d=NONE):
        self.v = float(v)
        self.d = tuple(d)

    def __add__(self, o):
        o = _q(o)
        if self.d == o.d:
            return Q(self.v + o.v, self.d)
        if self.d == NONE:  # bare number + length -> the number is in the document's length unit (deg for angles)
            return Q(self.v * (_lenf() if o.d == LENGTH else 1.0) + o.v, o.d)
        if o.d == NONE:
            return Q(self.v + o.v * (_lenf() if self.d == LENGTH else 1.0), self.d)
        raise ExprError(f"cannot add {_dimname(self.d)} and {_dimname(o.d)}")

    def __sub__(self, o):
        return self + (-_q(o))

    def __neg__(self):
        return Q(-self.v, self.d)

    def __mul__(self, o):
        o = _q(o)
        return Q(self.v * o.v, (self.d[0] + o.d[0], self.d[1] + o.d[1]))

    def __truediv__(self, o):
        o = _q(o)
        if o.v == 0:
            raise ExprError("division by zero")
        return Q(self.v / o.v, (self.d[0] - o.d[0], self.d[1] - o.d[1]))

    def __pow__(self, o):
        o = _q(o)
        if o.d != NONE:
            raise ExprError("exponent must be a plain number")
        return Q(self.v ** o.v, (self.d[0] * o.v, self.d[1] * o.v))

    def __mod__(self, o):
        o = _q(o)
        return Q(self.v % o.v, self.d)

    def __repr__(self):
        return f"Q({self.v}, {_dimname(self.d)})"


def _q(x):
    return x if isinstance(x, Q) else Q(x)


def _dimname(d):
    if d == NONE:
        return "number"
    if d == LENGTH:
        return "length"
    if d == ANGLE:
        return "angle"
    if d == (2, 0):
        return "area"
    if d == (3, 0):
        return "volume"
    return f"L^{d[0]}·A^{d[1]}"


class ExprError(ValueError):
    pass


def _ang(x):
    x = _q(x)
    return math.radians(x.v)  # angles stored in degrees; bare numbers treated as degrees in trig


def _fn_trig(f):
    return lambda x: Q(f(_ang(x)))


def _fn_atrig(f):
    return lambda *a: Q(math.degrees(f(*[_q(v).v for v in a])), ANGLE)


def _fn_keep(f):
    return lambda x: Q(f(_q(x).v), _q(x).d)


_FUNCS = {
    "sin": _fn_trig(math.sin), "cos": _fn_trig(math.cos), "tan": _fn_trig(math.tan),
    "asin": _fn_atrig(math.asin), "acos": _fn_atrig(math.acos), "atan": _fn_atrig(math.atan),
    "atan2": _fn_atrig(math.atan2),
    "sqrt": lambda x: Q(math.sqrt(_q(x).v), (_q(x).d[0] / 2, _q(x).d[1] / 2)),
    "abs": _fn_keep(abs), "floor": _fn_keep(math.floor), "ceil": _fn_keep(math.ceil),
    "round": lambda x, n=None: Q(round(_q(x).v, int(_q(n).v) if n is not None else None) if n is not None else round(_q(x).v), _q(x).d),
    "min": lambda *a: min((_q(v) for v in a), key=lambda q: q.v),
    "max": lambda *a: max((_q(v) for v in a), key=lambda q: q.v),
}
_CONSTS = {"pi": Q(math.pi), "PI": Q(math.pi), "e": Q(math.e), "inf": Q(math.inf)}

_BIN = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv,
        ast.Pow: operator.pow, ast.Mod: operator.mod}

def _preprocess(s: str, variables: dict) -> str:
    """Turn '1/4 in + #thk' into python: '1/4*_u_in + _v_thk' (units are placeholders, 'in' is a keyword)."""
    s = s.strip().replace("°", " deg").replace("×", "*").replace("^", "**")
    s = re.sub(r"#([A-Za-z_]\w*)", r"_v_\1", s)

    def rep(m):
        name = m.group(1)
        if name in _UNITS and name not in variables:
            return "_u_" + name
        return name

    s = re.sub(r"(?<![A-Za-z_.])([A-Za-z_]\w*)", rep, s)
    s = re.sub(r"([\w.)])\s*(?=_u_)", r"\1*", s)
    return s


def evaluate(expr, variables: dict | None = None) -> Q:
    """Evaluate an expression string (or number) to a Q."""
    if isinstance(expr, Q):
        return expr
    if isinstance(expr, bool):
        return Q(float(expr))
    if isinstance(expr, (int, float)):
        return Q(expr)
    if expr is None or str(expr).strip() == "":
        raise ExprError("empty expression")
    variables = variables or {}
    src = _preprocess(str(expr), variables)
    try:
        tree = ast.parse(src, mode="eval")
    except SyntaxError as e:
        raise ExprError(f"cannot parse '{expr}'") from e

    def ev(n):
        if isinstance(n, ast.Expression):
            return ev(n.body)
        if isinstance(n, ast.Constant) and isinstance(n.value, (int, float)):
            return Q(n.value)
        if isinstance(n, ast.BinOp) and type(n.op) in _BIN:
            return _BIN[type(n.op)](_q(ev(n.left)), _q(ev(n.right)))
        if isinstance(n, ast.UnaryOp):
            v = _q(ev(n.operand))
            if isinstance(n.op, ast.USub):
                return -v
            if isinstance(n.op, ast.UAdd):
                return v
        if isinstance(n, ast.Name):
            if n.id.startswith("_v_"):
                if n.id[3:] in variables:
                    return _q(variables[n.id[3:]])
                raise ExprError(f"unknown variable '#{n.id[3:]}'")
            if n.id.startswith("_u_"):
                f, d = _UNITS[n.id[3:]]
                return Q(f, d)
            if n.id in variables:
                return _q(variables[n.id])
            if n.id in _UNITS:
                f, d = _UNITS[n.id]
                return Q(f, d)
            if n.id in _CONSTS:
                return _CONSTS[n.id]
            raise ExprError(f"unknown variable '#{n.id}'")
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in _FUNCS:
            return _FUNCS[n.func.id](*[ev(a) for a in n.args])
        if isinstance(n, ast.IfExp):
            return ev(n.body) if ev(n.test).v else ev(n.orelse)
        if isinstance(n, ast.Compare) and len(n.ops) == 1:
            a, b = _q(ev(n.left)).v, _q(ev(n.comparators[0])).v
            op = n.ops[0]
            r = {ast.Lt: a < b, ast.LtE: a <= b, ast.Gt: a > b, ast.GtE: a >= b, ast.Eq: a == b, ast.NotEq: a != b}.get(type(op))
            if r is not None:
                return Q(float(r))
        raise ExprError(f"unsupported expression '{expr}'")

    prev = _lenf()
    _ctx.f = unit_factor(variables)
    try:
        return _q(ev(tree))
    finally:
        _ctx.f = prev


def length(expr, variables=None) -> float:
    """Evaluate to millimetres (a bare number is in the document's length unit, mm by default)."""
    q = evaluate(expr, variables)
    if q.d not in (LENGTH, NONE):
        raise ExprError(f"'{expr}' is a {_dimname(q.d)}, expected a length")
    return q.v * unit_factor(variables) if q.d == NONE else q.v


def angle(expr, variables=None) -> float:
    """Evaluate to degrees (bare numbers are degrees)."""
    q = evaluate(expr, variables)
    if q.d not in (ANGLE, NONE):
        raise ExprError(f"'{expr}' is a {_dimname(q.d)}, expected an angle")
    return q.v


def number(expr, variables=None) -> float:
    q = evaluate(expr, variables)
    return q.v


def resolve_variables(var_list: list[dict], unit: str = "mm") -> tuple[dict, dict]:
    """Evaluate document variables in order. Returns (values{name: Q}, errors{name: msg}).

    unit is the document's length unit; for anything but mm the values carry it under UNIT_KEY, so every later
    length() / evaluate() call that is given these variables reads bare numbers in that unit."""
    vals, errs = {}, {}
    if unit and unit != "mm" and unit in _UNITS:
        vals[UNIT_KEY] = Q(_UNITS[unit][0], LENGTH)
    for v in var_list:
        name = v.get("name", "").lstrip("#")
        try:
            vals[name] = evaluate(v.get("expr", "0"), vals)
        except Exception as e:  # noqa: BLE001
            errs[name] = str(e)
    return vals, errs


def fmt_length(mm: float, unit="mm") -> str:
    f = _UNITS.get(unit, (1.0,))[0]
    return f"{mm / f:.4g} {unit if unit in _UNITS else 'mm'}"


def convert_default(expr, unit: str):
    """A parameter default such as "10 mm" rewritten in the document's unit ("0.394 in"); anything else unchanged."""
    if unit == "mm" or unit not in _UNITS or not isinstance(expr, str):
        return expr
    m = re.fullmatch(r"\s*(-?\d+(?:\.\d+)?)\s*mm\s*", expr)
    if not m:
        return expr
    v = float(m.group(1)) / _UNITS[unit][0]
    return f"{float(f'{v:.3g}'):g} {unit}"
