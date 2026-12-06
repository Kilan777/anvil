"""The sheet-metal record a part carries (``body.tags["sheetmetal"]``).

It is a plain JSON dict, because body tags travel to the UI with the state:

    {"t": 2.0,                    thickness (mm)
     "r": 2.0,                    default inside bend radius (mm)
     "rule": "k"|"allowance"|"deduction", "k": 0.45, "ba": 0.0, "bd": 0.0,
     "gap": 0.1,                  minimal gap between walls that meet without a bend (mm)
     "corner": "rect"|"round"|"none",   corner relief where two bends meet
     "relief": "rect"|"obround"|"tear", bend relief where a bend ends inside a wall
     "relief_w": 1.5, "relief_d": 0.5,   relief width and depth past the bend line, in thicknesses
     "seed": {"name": "f2/start", "p": [x, y, z], "n": [nx, ny, nz]},   the base wall: one skin face of the part
     "by": "f2",                  the feature that started the model
     "bends": [{"id": "f3/b0", "o": [...], "d": [...], "k": 0.4}, ...]}   per-bend overrides, found again by axis

The geometry of walls and bends is NOT duplicated here: the folded solid is the single source of truth for the
outlines (so a hole cut by a plain Extrude or a filleted corner is simply there), and ``unfold.py`` walks the
part's skin from the seed face, recognising bends by what they are (a cylinder tangent to two walls, paired with
a concentric cylinder one thickness away).  The record supplies what geometry cannot: thickness, the bend rule,
the reliefs to use, and which face is the base.

Never mutate a body's tags in place: engine states share Body objects.  Use ``attach``.
"""
from __future__ import annotations

import math
from dataclasses import replace

from . import bend as B

TAG = "sheetmetal"
FLAT_TAG = "sm_flat"          # on a flat-pattern body: the id of the part it was unfolded from
LINES_TAG = "sm_bend_lines"   # on the curve body carrying the bend lines of a flat pattern


def get(body):
    """The sheet-metal record of a body, or None."""
    m = body.tags.get(TAG) if body is not None else None
    return m if isinstance(m, dict) and "t" in m else None


def attach(body, model: dict):
    """A copy of the body carrying the record."""
    tags = dict(body.tags)
    tags[TAG] = model
    return replace(body, tags=tags)


def new(t, r, rule="k", k=0.45, ba=0.0, bd=0.0, gap=0.1, corner="rect", relief="rect", relief_w=1.5, relief_d=0.5,
        seed=None, by="") -> dict:
    return {"t": float(t), "r": float(r), "rule": rule, "k": float(k), "ba": float(ba), "bd": float(bd), "gap": float(gap),
            "corner": corner, "relief": relief, "relief_w": float(relief_w), "relief_d": float(relief_d),
            "seed": seed or {}, "by": by, "bends": []}


def rho(model: dict, r: float, theta: float, k: float | None = None) -> float:
    """Neutral radius of a bend of this part."""
    if k is not None:
        return r + k * model["t"]
    return B.neutral_radius(r, model["t"], theta, model.get("rule", "k"), model.get("k", 0.45), model.get("ba", 0.0),
                            model.get("bd", 0.0))


def allowance(model: dict, r: float, theta: float, k: float | None = None) -> float:
    return theta * rho(model, r, theta, k)


def with_bend(model: dict, bend: dict) -> dict:
    """A copy of the record with one more per-bend entry (same id replaces)."""
    out = dict(model)
    out["bends"] = [b for b in model.get("bends", []) if b.get("id") != bend.get("id")] + [bend]
    return out


def bend_override(model: dict, origin, direction, tol=1e-4):
    """The per-bend entry whose axis is this line (origin any point on it), or None."""
    import numpy as np
    o, d = np.asarray(origin, float), np.asarray(direction, float)
    for b in model.get("bends", []):
        bo, bd = np.asarray(b["o"], float), np.asarray(b["d"], float)
        if abs(abs(float(bd @ d)) - 1.0) > 1e-6:
            continue
        w = o - bo
        if float(np.linalg.norm(w - (w @ bd) * bd)) < tol:
            return b
    return None


def relief_width(model: dict) -> float:
    return max(model.get("relief_w", 1.5) * model["t"], 1e-3)


def relief_depth(model: dict) -> float:
    return max(model.get("relief_d", 0.5) * model["t"], 0.0)


def describe(model: dict) -> dict:
    """Short numbers for ctx.info."""
    return {"thickness": model["t"], "bend_radius": model["r"], "rule": model.get("rule", "k"),
            "k_factor": model.get("k"), "min_gap": model.get("gap")}


def deg(a):
    return math.degrees(a)
