"""Bend maths: allowance, deduction, setbacks.  Lengths in millimetres, angles in radians.

A bend of angle ``theta`` (the angle the sheet turns through: 0 = flat, pi/2 = a right-angle flange, pi = a hem)
with inside radius ``r`` in sheet of thickness ``t`` uses a strip of the flat sheet whose width is the *bend
allowance*

    BA = theta * (r + K * t)

``r + K * t`` is the radius of the neutral fibre, the layer that is neither stretched nor compressed; K (the
K-factor) says where it lies in the thickness, measured from the inside face (0.5 = the middle).

The other two ways shops state the same thing are converted to a neutral radius here, so the rest of the code
only ever deals with one number per bend:

* bend allowance given directly:  ``rho = BA / theta``
* bend deduction ``BD`` (how much shorter the flat is than the sum of the two outside lengths measured to the
  virtual sharp corner):  ``BA = 2 * OSSB - BD``, with the outside setback ``OSSB = (r + t) * tan(theta / 2)``
  (for bends past 90 degrees the setback is taken as ``r + t``, the usual shop convention, because the virtual
  sharp runs away to infinity as the bend closes).
"""
from __future__ import annotations

import math

RULES = ("k", "allowance", "deduction")


def setback_factor(theta: float) -> float:
    """tan(theta / 2) up to a right angle, 1 beyond it."""
    return math.tan(theta / 2.0) if theta <= math.pi / 2 + 1e-12 else 1.0


def outside_setback(r: float, t: float, theta: float) -> float:
    """Distance from the bend's tangent line to the virtual sharp corner of the outside faces."""
    return (r + t) * setback_factor(theta)


def inside_setback(r: float, theta: float) -> float:
    """Distance from the bend's tangent line to the virtual sharp corner of the inside faces."""
    return r * setback_factor(theta)


def neutral_radius(r: float, t: float, theta: float, rule: str = "k", k: float = 0.45, ba: float = 0.0, bd: float = 0.0) -> float:
    """Radius of the layer whose length does not change, for the chosen rule."""
    if rule == "allowance":
        return ba / theta if theta > 1e-12 else r + k * t
    if rule == "deduction":
        return (2.0 * outside_setback(r, t, theta) - bd) / theta if theta > 1e-12 else r + k * t
    return r + k * t


def allowance(r: float, t: float, theta: float, rule: str = "k", k: float = 0.45, ba: float = 0.0, bd: float = 0.0) -> float:
    """Width of the flat strip the bend is made from."""
    return theta * neutral_radius(r, t, theta, rule, k, ba, bd)


def deduction(r: float, t: float, theta: float, rule: str = "k", k: float = 0.45, ba: float = 0.0, bd: float = 0.0) -> float:
    """2 * outside setback - bend allowance."""
    return 2.0 * outside_setback(r, t, theta) - allowance(r, t, theta, rule, k, ba, bd)


def k_factor(r: float, t: float, theta: float, rule: str = "k", k: float = 0.45, ba: float = 0.0, bd: float = 0.0) -> float:
    """The K-factor a rule amounts to for one bend."""
    return (neutral_radius(r, t, theta, rule, k, ba, bd) - r) / t if t > 1e-12 else k
