"""Sketch solver: analytic gradients, constraint types, drags, fix, driven dimensions, arc orientation, speed."""
import math
import time

import numpy as np
import pytest

from anvil.sketch import solver
from anvil.sketch.solver import solve


def P(x, y, **k):
    return {"type": "point", "x": x, "y": y, **k}


def L(a, b, **k):
    return {"type": "line", "a": a, "b": b, **k}


def rect(w=40.0, h=20.0, x0=5.0, y0=3.0):
    E = {"p1": P(x0, y0), "p2": P(x0 + w, y0 + 1), "p3": P(x0 + w + 1, y0 + h), "p4": P(x0 - 1, y0 + h + 1),
         "l1": L("p1", "p2"), "l2": L("p2", "p3"), "l3": L("p3", "p4"), "l4": L("p4", "p1")}
    C = [{"id": "k1", "type": "horizontal", "a": "l1"}, {"id": "k2", "type": "vertical", "a": "l2"},
         {"id": "k3", "type": "horizontal", "a": "l3"}, {"id": "k4", "type": "vertical", "a": "l4"}]
    return E, C


def everything():
    """One sketch that uses every constraint form (not meant to be solvable: only to compare gradients)."""
    E = {"p1": P(1, 2), "p2": P(31, 5), "p3": P(28, 22), "p4": P(-3, 19), "p5": P(12, 9), "p6": P(50, -7), "p7": P(44, 31),
         "l1": L("p1", "p2"), "l2": L("p2", "p3"), "l3": L("p3", "p4"), "l4": L("p4", "p1"), "l5": L("p5", "p6"),
         "cc": P(14, 11), "c1": {"type": "circle", "c": "cc", "r": 4.5},
         "cd": P(60, 20), "c2": {"type": "circle", "c": "cd", "r": 7.25},
         "ac": P(40, 12), "aa": P(46, 13), "ab": P(39, 18), "a1": {"type": "arc", "c": "ac", "a": "aa", "b": "ab"},
         "bc": P(-10, -5), "ba": P(-4, -6), "bb": P(-11, 1), "a2": {"type": "arc", "c": "bc", "a": "ba", "b": "bb"},
         "l6": L("aa", "p6"), "dc": P(33, 25), "a3": {"type": "arc", "c": "dc", "a": "ab", "b": "p7"}}
    C = [
        {"type": "coincident", "a": "p5", "b": "p7"}, {"type": "coincident", "a": "p5", "b": "l1"}, {"type": "coincident", "a": "c1", "b": "p7"},
        {"type": "coincident", "a": "p6", "b": "a1"}, {"type": "coincident", "a": "l1", "b": "l5"}, {"type": "coincident", "a": "c1", "b": "c2"},
        {"type": "coincident", "a": "a1", "b": "c2"}, {"type": "coincident", "a": "p5", "b": "O"}, {"type": "coincident", "a": "p6", "b": "Y"},
        {"type": "horizontal", "a": "l1"}, {"type": "vertical", "a": "l2"}, {"type": "horizontal", "a": "p5", "b": "p7"}, {"type": "vertical", "a": "p5", "b": "p6"},
        {"type": "parallel", "a": "l1", "b": "l3"}, {"type": "perpendicular", "a": "l1", "b": "l2"},
        {"type": "tangent", "a": "l1", "b": "c1"}, {"type": "tangent", "a": "a1", "b": "l2"}, {"type": "tangent", "a": "c1", "b": "c2"},
        {"type": "tangent", "a": "a1", "b": "c2"}, {"type": "tangent", "a": "a1", "b": "a2"}, {"type": "tangent", "a": "c1", "b": "c2", "internal": True},
        {"type": "equal", "a": "l1", "b": "l3"}, {"type": "equal", "a": "c1", "b": "c2"}, {"type": "equal", "a": "a1", "b": "c2"}, {"type": "equal", "a": "a1", "b": "a2"},
        {"type": "midpoint", "a": "p5", "b": "l1"}, {"type": "midpoint", "a": "p7", "b": "a1"},
        {"type": "symmetric", "a": "p1", "b": "p3", "line": "l5"}, {"type": "symmetric", "a": "p5", "b": "p7", "line": "Y"},
        {"type": "concentric", "a": "c1", "b": "a1"},
        {"type": "distance", "a": "p1", "b": "p3", "value": "12"}, {"type": "hdistance", "a": "p1", "b": "p3", "value": "12"},
        {"type": "vdistance", "a": "p1", "b": "p3", "value": "9"}, {"type": "distance", "a": "p5", "b": "l2", "value": "4"},
        {"type": "distance", "a": "l1", "b": "l3", "value": "17"}, {"type": "distance", "a": "p6", "b": "c1", "value": "3"},
        {"type": "distance", "a": "p6", "b": "a1", "value": "3"}, {"type": "distance", "a": "c1", "b": "c2", "value": "40"},
        {"type": "distance", "a": "l3", "b": "c2", "value": "8"},
        {"type": "length", "a": "l2", "value": "20"}, {"type": "length", "a": "a1", "value": "9"},
        {"type": "radius", "a": "c1", "value": "5"}, {"type": "diameter", "a": "a1", "value": "13"}, {"type": "radius", "a": "a2", "value": "6"},
        {"type": "angle", "a": "l1", "b": "l2", "value": "75"}, {"type": "angle", "a": "l1", "b": "l5", "value": "30", "ra": True},
        {"type": "angle", "a": "l3", "b": "l5", "value": "30", "rb": True},
        {"type": "tangent", "a": "l6", "b": "a1"}, {"type": "tangent", "a": "a3", "b": "a1"},
    ]
    for i, c in enumerate(C):
        c["id"] = f"k{i}"
    return E, C


def test_analytic_gradients_match_finite_differences():
    E, C = everything()
    sk = solver.Sketch(E, C)
    assert not sk.errors, sk.errors
    rng = np.random.default_rng(3)
    for trial in range(3):
        x = sk.x0 + rng.normal(0, 0.7, sk.n) * (trial > 0)
        xl = x.tolist()
        for q in sk.eqs:
            v = q.get(xl)
            num = np.array(solver._fd_rows(q.fn, v, q.m))
            if q.jac is None:
                continue
            ana = np.array(q.jac(v), float)
            assert ana.shape == num.shape
            name = sk.cons[q.ci]["type"] if q.ci >= 0 else "arc"
            assert np.allclose(ana, num, rtol=2e-5, atol=2e-5 * max(1.0, np.abs(num).max())), (name, sk.cons[q.ci] if q.ci >= 0 else None, ana, num)


def test_rectangle_dof_and_full_definition():
    E, C = rect()
    r = solve(E, C)
    assert r["ok"] and r["dof"] == 4
    assert all(r["free"][k] for k in ("p1", "p2", "p3", "p4", "l1"))
    C += [{"id": "d1", "type": "coincident", "a": "p1", "b": "O"}, {"id": "d2", "type": "length", "a": "l1", "value": "40 mm"},
          {"id": "d3", "type": "length", "a": "l2", "value": "#h"}]
    r = solve(E, C, {"h": 25.0})
    assert r["ok"] and r["dof"] == 0 and not any(r["free"].values())
    e = r["entities"]
    assert (e["p3"]["x"], e["p3"]["y"]) == pytest.approx((40, 25))
    assert r["redundant"] == [] and r["conflicts"] == []


def test_redundant_dimension_is_reported_and_driven_is_ignored():
    E, C = rect()
    C += [{"id": "d1", "type": "coincident", "a": "p1", "b": "O"}, {"id": "d2", "type": "length", "a": "l1", "value": "40"},
          {"id": "d3", "type": "length", "a": "l2", "value": "20"}]
    over = C + [{"id": "d4", "type": "length", "a": "l3", "value": "40"}]
    r = solve(E, over)
    assert r["ok"] and r["redundant"] == ["d4"]
    bad = C + [{"id": "d4", "type": "length", "a": "l3", "value": "55"}]
    r = solve(E, bad)
    assert not r["ok"] and "d4" in r["conflicts"]
    driven = C + [{"id": "d4", "type": "length", "a": "l3", "value": "55", "driven": True}]
    r = solve(E, driven)
    assert r["ok"] and r["dof"] == 0 and r["redundant"] == [] and r["entities"]["p3"]["x"] == pytest.approx(40)


def test_bad_expression_and_unknown_entity_are_errors_not_crashes():
    E, C = rect()
    r = solve(E, C + [{"id": "d", "type": "length", "a": "l1", "value": "#nope * 2"}])
    assert r["errors"] and r["errors"][0]["constraint"] == "d" and "d" in r["conflicts"]
    r = solve(E, C + [{"id": "d", "type": "length", "a": "gone", "value": "3"}, {"id": "e", "type": "parallel", "a": "l1", "b": "p1"}])
    assert {x["constraint"] for x in r["errors"]} == {"d", "e"}


def test_fix_freezes_and_fixed_points_do_not_move():
    E, C = rect()
    C = C + [{"id": "f", "type": "fix", "a": "p1"}]
    r = solve(E, C, drag={"point": "p1", "to": [50, 50]})
    assert (r["entities"]["p1"]["x"], r["entities"]["p1"]["y"]) == pytest.approx((5, 3))
    assert r["dof"] == 2 and r["free"]["p1"] is False and r["free"]["p3"] is True
    r = solve(E, C, drag={"point": "p3", "to": [70, 44]})
    e = r["entities"]
    assert r["ok"] and (e["p3"]["x"], e["p3"]["y"]) == pytest.approx((70, 44), abs=1e-6)
    assert (e["p1"]["x"], e["p1"]["y"]) == pytest.approx((5, 3)) and e["p2"]["y"] == pytest.approx(3) and e["p2"]["x"] == pytest.approx(70, abs=1e-6)
    # fixing a line freezes both ends; fixing a circle freezes centre and radius
    E2 = {**E, "c": P(0, 0), "c1": {"type": "circle", "c": "c", "r": 4}}
    r = solve(E2, [{"id": "f1", "type": "fix", "a": "l1"}, {"id": "f2", "type": "fix", "a": "c1"}])
    assert r["free"]["l1"] is False and r["free"]["c1"] is False and r["free"]["l3"] is True
    r = solve(E2, [{"id": "f2", "type": "fix", "a": "c1"}], drag={"circle": "c1", "r": 9})
    assert r["entities"]["c1"]["r"] == 4


def test_drag_follows_cursor_and_keeps_constraints():
    E, C = rect()
    C += [{"id": "d1", "type": "coincident", "a": "p1", "b": "O"}, {"id": "d2", "type": "length", "a": "l1", "value": "40"}]
    E = solve(E, C)["entities"]
    # the only freedom is the height: the corner follows in y, not in x
    for k in range(1, 8):
        r = solve(E, C, drag={"point": "p3", "to": [40 + 3 * k, 20 + 2 * k]}, analyse=False)
        assert r["ok"]
        E = r["entities"]
        assert E["p3"]["x"] == pytest.approx(40, abs=1e-6) and E["p3"]["y"] == pytest.approx(20 + 2 * k, abs=0.05)
        assert E["p4"]["y"] == pytest.approx(E["p3"]["y"], abs=1e-7) and E["p4"]["x"] == pytest.approx(0, abs=1e-7)
    # dragging a whole line moves both ends
    E0, C0 = rect()
    E0 = solve(E0, C0)["entities"]
    a, b = E0["p1"], E0["p2"]
    r = solve(E0, C0, drag={"points": {"p1": [a["x"] + 4, a["y"] - 6], "p2": [b["x"] + 4, b["y"] - 6]}})
    e = r["entities"]
    assert r["ok"] and e["p1"]["y"] == pytest.approx(a["y"] - 6, abs=1e-3) and e["p2"]["x"] == pytest.approx(b["x"] + 4, abs=1e-3)
    assert e["p3"]["y"] == pytest.approx(E0["p3"]["y"], abs=1e-3)       # the opposite side stays where it was


def test_drag_radius_and_rigid_rotation():
    E = {"c": P(10, 10), "c1": {"type": "circle", "c": "c", "r": 5}, "a": P(0, 0), "b": P(30, 0), "l": L("a", "b")}
    C = [{"id": "k1", "type": "tangent", "a": "l", "b": "c1"}, {"id": "k2", "type": "fix", "a": "l"}]
    E = solve(E, C)["entities"]
    r = solve(E, C, drag={"circle": "c1", "r": 8})
    assert r["ok"] and r["entities"]["c1"]["r"] == pytest.approx(8, abs=1e-2) and abs(r["entities"]["c"]["y"]) == pytest.approx(r["entities"]["c1"]["r"])
    # a line of fixed length pivots about its other end when dragged sideways
    E = {"a": P(0, 0), "b": P(30, 0), "l": L("a", "b")}
    C = [{"id": "k", "type": "length", "a": "l", "value": "30"}]
    r = solve(E, C, drag={"point": "b", "to": [30, 2]})
    assert r["ok"] and math.hypot(r["entities"]["a"]["x"], r["entities"]["a"]["y"]) < 0.2


def test_arc_cannot_be_dragged_inside_out():
    E = {"c": P(0, 0), "a": P(10, 0), "b": P(0, 10), "arc": {"type": "arc", "c": "c", "a": "a", "b": "b"}}
    r = solve(E, [], drag={"point": "b", "to": [9, 4]})
    assert r["ok"] and not r.get("rejected")
    e = r["entities"]
    assert math.hypot(e["a"]["x"] - e["c"]["x"], e["a"]["y"] - e["c"]["y"]) == pytest.approx(math.hypot(e["b"]["x"] - e["c"]["x"], e["b"]["y"] - e["c"]["y"]))
    r = solve(E, [{"id": "f", "type": "fix", "a": "c"}, {"id": "g", "type": "fix", "a": "a"}], drag={"point": "b", "to": [9, -4]})
    assert r.get("rejected") and r["flipped"] == ["arc"]
    assert (r["entities"]["b"]["x"], r["entities"]["b"]["y"]) == (0, 10)


def test_fillet_like_tangent_arc_and_tangent_arcs():
    # two lines joined by an arc that is tangent to both (what the fillet tool makes)
    E = {"p1": P(0, 0), "p2": P(26, 0.4), "p3": P(30.3, 5), "p4": P(30, 20), "c": P(25, 5.2),
         "l1": L("p1", "p2"), "l2": L("p3", "p4"), "f": {"type": "arc", "c": "c", "a": "p2", "b": "p3"}}
    C = [{"id": "k1", "type": "horizontal", "a": "l1"}, {"id": "k2", "type": "vertical", "a": "l2"},
         {"id": "k3", "type": "tangent", "a": "l1", "b": "f"}, {"id": "k4", "type": "tangent", "a": "l2", "b": "f"},
         {"id": "k5", "type": "radius", "a": "f", "value": "5"}, {"id": "k6", "type": "coincident", "a": "p1", "b": "O"},
         {"id": "k7", "type": "hdistance", "a": "O", "b": "p4", "value": "30"}, {"id": "k8", "type": "vdistance", "a": "O", "b": "p4", "value": "20"}]
    r = solve(E, C)
    e = r["entities"]
    assert r["ok"] and r["dof"] == 0, r
    assert (e["c"]["x"], e["c"]["y"]) == pytest.approx((25, 5)) and (e["p2"]["x"], e["p3"]["y"]) == pytest.approx((25, 5))
    # two arcs sharing an end point, tangent there (an S-curve): centres and the joint are in line
    E = {"c1": P(0, 0), "s": P(-10, 0), "j": P(9.5, 2.5), "A": {"type": "arc", "c": "c1", "a": "j", "b": "s"},
         "c2": P(21, 1), "e": P(30, 0.5), "B": {"type": "arc", "c": "c2", "a": "j", "b": "e"}}
    r = solve(E, [{"id": "t", "type": "tangent", "a": "A", "b": "B"}, {"id": "f", "type": "fix", "a": "c1"}, {"id": "g", "type": "fix", "a": "s"}])
    e = r["entities"]
    cr = (e["j"]["x"] - e["c1"]["x"]) * (e["j"]["y"] - e["c2"]["y"]) - (e["j"]["y"] - e["c1"]["y"]) * (e["j"]["x"] - e["c2"]["x"])
    assert r["ok"] and abs(cr) < 1e-6 and math.hypot(e["j"]["x"], e["j"]["y"]) == pytest.approx(10)
    # arc tangent to arc (external), and circle inside a circle (internal)
    E = {"c1": P(0, 0), "a1": P(10, 0), "b1": P(0, 10), "A": {"type": "arc", "c": "c1", "a": "a1", "b": "b1"},
         "c2": P(19, 3), "a2": P(19, -5), "b2": P(19, 11), "B": {"type": "arc", "c": "c2", "a": "a2", "b": "b2"},
         "c3": P(1, 1), "K": {"type": "circle", "c": "c3", "r": 3.5}}
    C = [{"id": "t", "type": "tangent", "a": "A", "b": "B"}, {"id": "u", "type": "tangent", "a": "K", "b": "A"}, {"id": "f", "type": "fix", "a": "A"}]
    r = solve(E, C)
    e = r["entities"]
    rB = math.hypot(e["a2"]["x"] - e["c2"]["x"], e["a2"]["y"] - e["c2"]["y"])
    assert r["ok"] and math.hypot(e["c2"]["x"], e["c2"]["y"]) == pytest.approx(10 + rB)
    assert math.hypot(e["c3"]["x"], e["c3"]["y"]) == pytest.approx(10 - e["K"]["r"])


def test_angle_between_reversed_lines():
    E = {"a": P(0, 0), "b": P(20, 0), "c": P(18, 9), "l1": L("a", "b"), "l2": L("a", "c")}
    base = [{"id": "f", "type": "fix", "a": "l1"}, {"id": "n", "type": "length", "a": "l2", "value": "20"}]
    r = solve(E, base + [{"id": "g", "type": "angle", "a": "l1", "b": "l2", "value": "30 deg"}])
    e = r["entities"]
    assert r["ok"] and math.degrees(math.atan2(e["c"]["y"], e["c"]["x"])) == pytest.approx(30)
    # measured from the reversed first line: the supplementary corner
    r = solve(E, base + [{"id": "g", "type": "angle", "a": "l1", "b": "l2", "value": "150", "ra": True}])
    e = r["entities"]
    assert r["ok"] and math.degrees(math.atan2(e["c"]["y"], e["c"]["x"])) == pytest.approx(30)


def test_symmetric_midpoint_equal_concentric():
    E = {"m1": P(0, -10), "m2": P(0, 30), "ax": L("m1", "m2", construction=True), "a": P(-8, 5), "b": P(9, 7),
         "ca": P(-8, 5), "cb": P(9, 7), "k1": {"type": "circle", "c": "ca", "r": 2}, "k2": {"type": "circle", "c": "cb", "r": 3.3},
         "q": P(3, 3), "s": L("a", "b")}
    C = [{"id": "f", "type": "fix", "a": "ax"}, {"id": "s", "type": "symmetric", "a": "a", "b": "b", "line": "ax"},
         {"id": "e", "type": "equal", "a": "k1", "b": "k2"}, {"id": "c1", "type": "concentric", "a": "k1", "b": "a"},
         {"id": "c2", "type": "coincident", "a": "cb", "b": "b"}, {"id": "m", "type": "midpoint", "a": "q", "b": "s"}]
    r = solve(E, C)
    e = r["entities"]
    assert r["ok"]
    assert e["a"]["x"] == pytest.approx(-e["b"]["x"]) and e["a"]["y"] == pytest.approx(e["b"]["y"])
    assert e["k1"]["r"] == pytest.approx(e["k2"]["r"]) and e["ca"]["x"] == pytest.approx(e["a"]["x"])
    assert (e["q"]["x"], e["q"]["y"]) == pytest.approx((0, e["a"]["y"]))


def test_independent_blocks_and_ground_conflict():
    E, C = rect()
    E2, C2 = rect(x0=200)
    E.update({k + "b": ({**v, "a": v["a"] + "b", "b": v["b"] + "b"} if v["type"] == "line" else dict(v)) for k, v in E2.items()})
    C += [{**c, "id": c["id"] + "b", "a": c["a"] + "b"} for c in C2]
    sk = solver.Sketch(E, C)
    blocks, ground, lonely = solver._blocks(sk, set(sk.fixed_vars))
    assert len(blocks) >= 2 and not ground
    r = solve(E, C)
    assert r["ok"] and r["dof"] == 8
    # a constraint between fixed things that is not met is a conflict, not a crash
    r = solve({"a": P(3, 4, fixed=True)}, [{"id": "x", "type": "coincident", "a": "a", "b": "O"}])
    assert not r["ok"] and r["conflicts"] == ["x"]


def test_dragging_a_200_entity_sketch_is_fast():
    n = 7
    E, C = {}, []
    for i in range(n + 1):
        for j in range(n + 1):
            E[f"p{i}_{j}"] = P(i * 10.0 + 0.3 * ((i * 7 + j) % 3), j * 10.0 + 0.2 * ((i + j * 5) % 3))
    for i in range(n + 1):
        for j in range(n + 1):
            if i < n:
                E[f"h{i}_{j}"] = L(f"p{i}_{j}", f"p{i + 1}_{j}")
                C.append({"id": f"H{i}_{j}", "type": "horizontal", "a": f"h{i}_{j}"})
            if j < n:
                E[f"v{i}_{j}"] = L(f"p{i}_{j}", f"p{i}_{j + 1}")
                C.append({"id": f"V{i}_{j}", "type": "vertical", "a": f"v{i}_{j}"})
    C.append({"id": "o", "type": "coincident", "a": "p0_0", "b": "O"})
    C += [{"id": f"d{i}", "type": "length", "a": f"h{i}_0", "value": "10"} for i in range(n)]
    assert len(E) >= 170
    r = solve(E, C)
    assert r["ok"] and r["dof"] == n
    E = r["entities"]
    pid = f"p{n}_{n}"
    times = []
    for k in range(12):
        t = time.perf_counter()
        r = solve(E, C, drag={"point": pid, "to": [E[pid]["x"] + 1, E[pid]["y"] + 1.5]}, analyse=False)
        times.append(time.perf_counter() - t)
        assert r["ok"]
        E = r["entities"]
    assert E[pid]["x"] == pytest.approx(70, abs=1e-6) and E[pid]["y"] > 80
    assert sorted(times)[len(times) // 2] < 0.1, times       # typically 2-6 ms; the machine may be very busy


# ---------------------------------------------------------------------------------- ellipse, patterns, offsets, edge distances
def ellipse(cx=10.0, cy=5.0, a=(30.0, 9.0), b=(8.0, 14.0)):
    return {"ec": P(cx, cy), "ea": P(*a), "eb": P(*b), "e1": {"type": "ellipse", "c": "ec", "a": "ea", "b": "eb"}}


def test_ellipse_axes_stay_perpendicular_and_points_ride_on_it():
    E = ellipse()
    E.update(q=P(22, 16))
    C = [{"id": "k1", "type": "coincident", "a": "q", "b": "e1"}, {"id": "k2", "type": "distance", "a": "ec", "b": "ea", "value": "20"},
         {"id": "k3", "type": "distance", "a": "ec", "b": "eb", "value": "8"}, {"id": "k4", "type": "horizontal", "a": "ec", "b": "ea"},
         {"id": "k5", "type": "coincident", "a": "ec", "b": "O"}]
    r = solve(E, C)
    assert r["ok"], r
    e = r["entities"]
    c, a, b, q = (np.array([e[k]["x"], e[k]["y"]]) for k in ("ec", "ea", "eb", "q"))
    assert abs((a - c) @ (b - c)) < 1e-7                                  # the implicit equation
    assert abs(np.linalg.norm(a - c) - 20) < 1e-7 and abs(np.linalg.norm(b - c) - 8) < 1e-7
    assert abs((q[0] / 20) ** 2 + (q[1] / 8) ** 2 - 1) < 1e-7             # q is on the ellipse
    assert r["dof"] == 1 and r["free"]["e1"] is False and r["free"]["q"] is True      # only q can still slide round it
    # an unconstrained ellipse has 5 degrees of freedom (6 coordinates - the perpendicular axes)
    assert solve(ellipse(), [])["dof"] == 5
    # dragging the end of one axis keeps it an ellipse
    d = solve(r["entities"], C[1:2] + C[3:], drag={"point": "eb", "to": [3.0, 11.0]})
    e = d["entities"]
    assert d["ok"] and abs((e["ea"]["x"] - e["ec"]["x"]) * (e["eb"]["x"] - e["ec"]["x"]) + (e["ea"]["y"] - e["ec"]["y"]) * (e["eb"]["y"] - e["ec"]["y"])) < 1e-6


def test_line_tangent_to_an_ellipse():
    E = ellipse(0, 0, (20, 0), (0, 8))
    E.update(p1=P(-30, 11), p2=P(30, 12), l1=L("p1", "p2"))
    C = [{"id": "f1", "type": "fix", "a": "e1"}, {"id": "k1", "type": "tangent", "a": "l1", "b": "e1"}, {"id": "k2", "type": "horizontal", "a": "l1"}]
    r = solve(E, C)
    assert r["ok"], r
    assert abs(abs(r["entities"]["p1"]["y"]) - 8) < 1e-7                  # a horizontal tangent touches at the end of the short axis


def test_ellipse_region_and_extrude_profile():
    pytest.importorskip("OCP")
    from anvil.geom import Plane
    from anvil.sketch import geometry
    E = ellipse(0, 0, (0, 12), (-30, 0))                                  # "a" is the short axis here: either order must work
    E.update(cc=P(0, 0), c1={"type": "circle", "c": "cc", "r": 4})
    g = geometry.build(E, Plane([0, 0, 0], [1, 0, 0], [0, 0, 1]))
    areas = sorted(round(r.area, 4) for r in g.regions)
    assert len(areas) == 2
    assert abs(areas[0] - math.pi * 16) < 1e-3 and abs(areas[1] - (math.pi * 30 * 12 - math.pi * 16)) < 1e-3


def test_linear_pattern_constraint_keeps_copies_in_step():
    E = {"a0": P(0, 0), "a1": P(10, 0), "b0": P(3, 4), "b1": P(13.5, 4.2), "b2": P(22, 4), "a2": P(21, 1)}
    C = [{"id": "k1", "type": "pattern", "a": "b0", "b": "b1", "c": "a0", "d": "a1", "n": 1},
         {"id": "k2", "type": "pattern", "a": "b0", "b": "b2", "c": "a0", "d": "a1", "n": 2},
         {"id": "k3", "type": "pattern", "a": "a0", "b": "a2", "c": "a0", "d": "a1", "n": 2},
         {"id": "k4", "type": "distance", "a": "a0", "b": "a1", "value": "12"}, {"id": "k5", "type": "horizontal", "a": "a0", "b": "a1"},
         {"id": "k6", "type": "fix", "a": "a0"}]
    r = solve(E, C)
    assert r["ok"], r
    e = r["entities"]
    for k, n in (("b1", 1), ("b2", 2)):
        assert abs(e[k]["x"] - e["b0"]["x"] - 12 * n) < 1e-8 and abs(e[k]["y"] - e["b0"]["y"]) < 1e-8
    assert abs(e["a2"]["x"] - 24) < 1e-8 and r["dof"] == 2                # only the seed point b0 is still free
    d = solve(e, C, drag={"point": "b2", "to": [40.0, 9.0]})              # dragging a copy drags the seed along
    assert d["ok"] and abs(d["entities"]["b0"]["x"] - 16) < 1e-6 and abs(d["entities"]["b0"]["y"] - 9) < 1e-6


def test_circular_pattern_constraint():
    E = {"c": P(5, 5), "p": P(15, 5), "q1": P(5.5, 14), "q2": P(-4, 5.5)}
    C = [{"id": "k1", "type": "rotate", "a": "p", "b": "q1", "c": "c", "value": "90", "n": 1},
         {"id": "k2", "type": "rotate", "a": "p", "b": "q2", "c": "c", "value": "90", "n": 2}]
    r = solve(E, C)
    assert r["ok"] and r["dof"] == 4, r
    d = solve(r["entities"], C, drag={"points": {"p": [25.0, 5.0], "c": [5.0, 5.0]}})
    e = d["entities"]
    assert d["ok"] and abs(e["q1"]["x"] - 5) < 1e-6 and abs(e["q1"]["y"] - 25) < 1e-6 and abs(e["q2"]["x"] + 15) < 1e-6 and abs(e["q2"]["y"] - 5) < 1e-6


def test_offset_ties_gaps_to_one_driving_distance():
    E, C = rect(20, 10, 0, 0)
    E.update(q1=P(-3, -3), q2=P(23, -3), q3=P(23, 13), q4=P(-3, 13), m1=L("q1", "q2"), m2=L("q2", "q3"), m3=L("q3", "q4"), m4=L("q4", "q1"),
             cc=P(40, 0), c1={"type": "circle", "c": "cc", "r": 6}, c2={"type": "circle", "c": "cc", "r": 9})
    C += [{"id": f"par{i}", "type": "parallel", "a": f"m{i}", "b": f"l{i}"} for i in range(1, 5)]
    C += [{"id": "d", "type": "distance", "a": "q1", "b": "l1", "value": "5"}]
    C += [{"id": f"o{i}", "type": "offset", "a": f"m{i}", "b": f"l{i}", "c": "m1", "d": "l1"} for i in range(2, 5)]
    C += [{"id": "oc", "type": "offset", "a": "c2", "b": "c1", "c": "m1", "d": "l1"}]
    C += [{"id": "w", "type": "length", "a": "l1", "value": "20"}, {"id": "h", "type": "length", "a": "l2", "value": "10"}, {"id": "f", "type": "fix", "a": "p1"}]
    r = solve(E, C)
    assert r["ok"], r
    e = r["entities"]
    assert abs(e["q1"]["x"] + 5) < 1e-7 and abs(e["q1"]["y"] + 5) < 1e-7 and abs(e["q3"]["x"] - 25) < 1e-7 and abs(e["q3"]["y"] - 15) < 1e-7
    assert abs(e["c2"]["r"] - e["c1"]["r"] - 5) < 1e-7


def test_distance_to_the_edge_of_a_circle():
    E = {"a": P(0, 0), "b": P(0, 30), "l": L("a", "b"), "cc": P(20, 10), "c1": {"type": "circle", "c": "cc", "r": 4},
         "cd": P(50, 12), "c2": {"type": "circle", "c": "cd", "r": 6}}
    base = [{"id": "f", "type": "fix", "a": "l"}, {"id": "r1", "type": "radius", "a": "c1", "value": "4"}, {"id": "r2", "type": "radius", "a": "c2", "value": "6"},
            {"id": "h", "type": "horizontal", "a": "cc", "b": "cd"}]
    r = solve(E, base + [{"id": "d1", "type": "distance", "a": "c1", "b": "l", "ea": -1, "value": "10"},
                         {"id": "d2", "type": "distance", "a": "c1", "b": "c2", "ea": -1, "eb": -1, "value": "7"}])
    assert r["ok"], r
    e = r["entities"]
    assert abs(e["cc"]["x"] - 14) < 1e-7                                  # near edge 10 from the line -> centre at 14
    assert abs(e["cd"]["x"] - (14 + 4 + 7 + 6)) < 1e-7                    # 7 between the two near edges
    r = solve(E, base + [{"id": "d1", "type": "distance", "a": "l", "b": "c1", "eb": 1, "value": "30"},
                         {"id": "d2", "type": "distance", "a": "c1", "b": "c2", "ea": 1, "eb": 1, "value": "60"}])
    e = r["entities"]
    assert r["ok"] and abs(e["cc"]["x"] - 26) < 1e-7 and abs(e["cd"]["x"] - (26 + 60 - 10)) < 1e-7      # far edges
    # concentric circles: the gap between the two rims
    E2 = {"cc": P(0, 0, fixed=True), "c1": {"type": "circle", "c": "cc", "r": 4}, "c2": {"type": "circle", "c": "cc", "r": 9}}
    r = solve(E2, [{"id": "r1", "type": "radius", "a": "c1", "value": "4"}, {"id": "g", "type": "distance", "a": "c2", "b": "c1", "ea": 1, "eb": -1, "value": "2.5"}])
    assert r["ok"] and abs(r["entities"]["c2"]["r"] - 6.5) < 1e-7 and r["dof"] == 0


def test_tangent_line_ending_on_a_circle_is_well_conditioned():
    # a line whose end is held on the circle by a coincident constraint and that is tangent to it: the solver uses
    # "radius perpendicular to the line" there, so the sketch is counted correctly and stays solvable in drags
    E = {"cc": P(0, 0, fixed=True), "c1": {"type": "circle", "c": "cc", "r": 10, "fixed": True}, "p": P(30, 5), "t": P(3, 9.4), "l": L("p", "t")}
    C = [{"id": "k1", "type": "coincident", "a": "t", "b": "c1"}, {"id": "k2", "type": "tangent", "a": "l", "b": "c1"}]
    r = solve(E, C)
    assert r["ok"] and r["dof"] == 2 and not r["redundant"], r
    e = r["entities"]
    t, p = np.array([e["t"]["x"], e["t"]["y"]]), np.array([e["p"]["x"], e["p"]["y"]])
    assert abs(np.linalg.norm(t) - 10) < 1e-8 and abs(t @ (p - t)) < 1e-7
    d = solve(e, C, drag={"point": "p", "to": [0.0, 40.0]})
    e = d["entities"]
    t, p = np.array([e["t"]["x"], e["t"]["y"]]), np.array([e["p"]["x"], e["p"]["y"]])
    assert d["ok"] and abs(p[0]) < 1e-6 and abs(p[1] - 40) < 1e-6 and abs(np.linalg.norm(t) - 10) < 1e-7 and abs(t @ (p - t)) < 1e-6


def test_gradients_of_the_new_constraints():
    E = ellipse()
    E.update(p1=P(1, 2), p2=P(31, 5), p3=P(28, 22), p4=P(-3, 19), l1=L("p1", "p2"), l3=L("p3", "p4"),
             cc=P(14, 11), c1={"type": "circle", "c": "cc", "r": 4.5}, cd=P(60, 20), c2={"type": "circle", "c": "cd", "r": 7.25},
             ac=P(40, 12), aa=P(46, 13), ab=P(39, 18), a1={"type": "arc", "c": "ac", "a": "aa", "b": "ab"})
    C = [{"type": "coincident", "a": "p3", "b": "e1"}, {"type": "tangent", "a": "l1", "b": "e1"}, {"type": "concentric", "a": "e1", "b": "c1"},
         {"type": "pattern", "a": "p1", "b": "p2", "c": "p3", "d": "p4", "n": 3}, {"type": "rotate", "a": "p1", "b": "p2", "c": "p3", "value": "37", "n": 2},
         {"type": "offset", "a": "l1", "b": "l3", "c": "c1", "d": "c2"}, {"type": "offset", "a": "a1", "b": "c1", "c": "l3", "d": "l1"},
         {"type": "distance", "a": "c1", "b": "l1", "ea": 1, "value": "9"}, {"type": "distance", "a": "c1", "b": "c2", "ea": -1, "eb": 1, "value": "50"},
         {"type": "distance", "a": "p4", "b": "a1", "eb": -1, "value": "30"}, {"type": "coincident", "a": "p2", "b": "c2"}, {"type": "tangent", "a": "l1", "b": "c2"}]
    for i, c in enumerate(C):
        c["id"] = f"n{i}"
    sk = solver.Sketch(E, C)
    assert not sk.errors, sk.errors
    x = sk.x0.copy()
    F, J, _rows = sk.jacobian(x)
    num = np.zeros_like(J)
    for j in range(sk.n):
        h = 1e-6 * max(1.0, abs(x[j]))
        xp, xm = x.copy(), x.copy()
        xp[j] += h
        xm[j] -= h
        num[:, j] = (sk.residual(xp) - sk.residual(xm)) / (2 * h)
    assert np.max(np.abs(J - num)) < 1e-5


# ---------------------------------------------------------------------------------- elliptical arcs, conics, Beziers, text
def _fd_check(E, C, tol=2e-5, trials=3, seed=5):
    """Every equation's analytic gradient against central differences (also the implicit ones of the entities)."""
    for i, c in enumerate(C):
        c.setdefault("id", f"g{i}")
    sk = solver.Sketch(E, C)
    assert not sk.errors, sk.errors
    rng = np.random.default_rng(seed)
    checked = 0
    for trial in range(trials):
        x = sk.x0 + rng.normal(0, 0.3, sk.n) * (trial > 0)
        xl = x.tolist()
        for q in sk.eqs:
            if q.jac is None:
                continue
            v = q.get(xl)
            num = np.array(solver._fd_rows(q.fn, v, q.m))
            ana = np.array(q.jac(v), float)
            assert ana.shape == num.shape
            what = sk.cons[q.ci] if q.ci >= 0 else "implicit"
            assert np.allclose(ana, num, rtol=tol, atol=tol * max(1.0, np.abs(num).max())), (what, ana, num)
            checked += 1
    return sk, checked


def curves():
    """An elliptical arc, a conic, a Bezier, a B-spline, a spline with a tangent handle, a line, an arc and a circle
    that meet end to end (for the constraints between curves)."""
    return {
        "ec": P(10, 5), "ea": P(40, 9), "eb": P(8.4, 17), "es": P(38, 12), "ee": P(-15, 8),
        "ea1": {"type": "earc", "c": "ec", "a": "ea", "b": "eb", "s": "es", "e": "ee"},
        "fc": P(-30, -20), "fa": P(-12, -18), "fb": P(-31, -9), "e1": {"type": "ellipse", "c": "fc", "a": "fa", "b": "fb"},
        "q1": P(55, 30), "l1": L("es", "q1"),                                   # line from the arc's start
        "kp": P(-25, 30), "kb": P(-40, 12), "cn1": {"type": "conic", "a": "ee", "b": "kb", "p": "kp", "rho": 0.62},
        "b1": P(-52, 2), "b2": P(-60, -14), "b3": P(-44, -30), "bz1": {"type": "bezier", "pts": ["kb", "b1", "b2", "b3"]},
        "n1": P(-30, -44), "n2": P(-8, -40), "n3": P(6, -52), "n4": P(20, -38),
        "bz2": {"type": "bezier", "pts": ["b3", "n1", "n2", "n3", "n4"], "deg": 3, "knots": [0, 0, 0, 0, 0.4, 1, 1, 1, 1], "w": [1, 0.8, 1.3, 0.9, 1]},
        "ac": P(30, -30), "ab": P(42, -24), "a1": {"type": "arc", "c": "ac", "a": "n4", "b": "ab"},
        "s2": P(60, -10), "s3": P(70, 8), "sh": P(48, -14), "s1": {"type": "spline", "pts": ["ab", "s2", "s3"], "tan": {"ab": "sh"}},
        "l2": L("s3", "q1"), "cc": P(80, 40), "c1": {"type": "circle", "c": "cc", "r": 9.5},
        "t1": P(-20, 50), "t2": P(0, 60), "l3": L("t1", "t2"), "m1": P(3, 3), "m2": P(-70, -40), "l4": L("m1", "m2"),
    }


def test_gradients_of_curve_to_curve_constraints():
    E = curves()
    C = [
        {"type": "coincident", "a": "t1", "b": "ea1"},                                  # point on an elliptical arc
        {"type": "tangent", "a": "l1", "b": "ea1"}, {"type": "tangent", "a": "ea1", "b": "cn1"}, {"type": "tangent", "a": "cn1", "b": "bz1"},
        {"type": "tangent", "a": "bz1", "b": "bz2"}, {"type": "tangent", "a": "bz2", "b": "a1"}, {"type": "tangent", "a": "a1", "b": "s1"},
        {"type": "tangent", "a": "l2", "b": "e1"},                                      # line somewhere along the ellipse (no shared point)
        {"type": "coincident", "a": "m1", "b": "e1"}, {"type": "tangent", "a": "l4", "b": "e1"},     # line end held on an ellipse
        {"type": "coincident", "a": "q1", "b": "c1"}, {"type": "normal", "a": "l1", "b": "c1"}, {"type": "normal", "a": "l3", "b": "c1"},
        {"type": "normal", "a": "l1", "b": "ea1"}, {"type": "normal", "a": "cn1", "b": "bz1"}, {"type": "normal", "a": "bz2", "b": "a1"},
        {"type": "curvature", "a": "cn1", "b": "bz1"}, {"type": "curvature", "a": "bz1", "b": "bz2"}, {"type": "curvature", "a": "bz2", "b": "a1"},
        {"type": "equal", "a": "ea1", "b": "e1"},
        {"type": "quadrant", "a": "t2", "b": "c1", "q": 1}, {"type": "quadrant", "a": "t2", "b": "a1", "q": 2}, {"type": "quadrant", "a": "t2", "b": "c1"},
        {"type": "quadrant", "a": "t1", "b": "e1", "q": 0}, {"type": "quadrant", "a": "t1", "b": "e1", "q": 3}, {"type": "quadrant", "a": "t1", "b": "ea1", "q": 2},
        {"type": "distance", "a": "t1", "b": "l4", "value": "30", "dia": True}, {"type": "distance", "a": "c1", "b": "l4", "value": "140", "dia": True},
    ]
    sk, n = _fd_check(E, C)
    # every constraint and both ends of the elliptical arc produced an equation with an analytic gradient
    assert n >= 3 * (len(C) + 3)
    # only "line tangent to an ellipse somewhere along it" (g7) still uses differences
    assert [sk.cons[q.ci]["id"] for q in sk.eqs if q.jac is None] == ["g7"]


def test_curvature_gradients_against_an_arc_a_circle_and_a_line():
    for other in ("arc", "circle", "line"):
        E = {"p0": P(0, 0), "p1": P(8, 9), "p2": P(22, 13), "p3": P(35, 4), "bz1": {"type": "bezier", "pts": ["p0", "p1", "p2", "p3"]},
             "kp": P(-9, -8), "kb": P(-21, -3), "cn1": {"type": "conic", "a": "p0", "b": "kb", "p": "kp", "rho": 0.4}}
        if other == "arc":
            E.update(ac=P(46, 15), ab=P(52, 30), a1={"type": "arc", "c": "ac", "a": "p3", "b": "ab"})
            C = [{"type": "curvature", "a": "bz1", "b": "a1"}, {"type": "curvature", "a": "cn1", "b": "bz1"}]
        elif other == "circle":
            E.update(cc=P(41, 17), c1={"type": "circle", "c": "cc", "r": 14.3})
            C = [{"type": "coincident", "a": "p3", "b": "c1"}, {"type": "curvature", "a": "bz1", "b": "c1"}]
        else:
            E.update(q=P(60, -10), l1=L("p3", "q"))
            C = [{"type": "curvature", "a": "bz1", "b": "l1"}]
        _fd_check(E, C)


def _bezier(P_, t):
    pts = [np.array(p, float) for p in P_]
    while len(pts) > 1:
        pts = [(1 - t) * a + t * b for a, b in zip(pts, pts[1:])]
    return pts[0]


def _curvature(f, t, h=1e-4):
    d1 = (f(t + h) - f(t - h)) / (2 * h)
    d2 = (f(t + h) - 2 * f(t) + f(t - h)) / (h * h)
    return (d1[0] * d2[1] - d1[1] * d2[0]) / np.linalg.norm(d1) ** 3


def test_curvature_constraint_makes_a_bezier_continue_an_arc():
    """G2: after solving, the Bezier leaves the arc's end with the arc's tangent and curvature (1 / r)."""
    E = {"ac": P(0, 0), "aa": P(20, 0), "ab": P(0, 20), "a1": {"type": "arc", "c": "ac", "a": "aa", "b": "ab"},
         "p1": P(-9, 21), "p2": P(-20, 12), "p3": P(-30, 15), "bz1": {"type": "bezier", "pts": ["ab", "p1", "p2", "p3"]}}
    C = [{"id": "f", "type": "fix", "a": "a1"}, {"id": "f3", "type": "fix", "a": "p3"}, {"id": "g2", "type": "curvature", "a": "a1", "b": "bz1"}]
    r = solve(E, C)
    assert r["ok"], r
    e = r["entities"]
    pts = [(e[k]["x"], e[k]["y"]) for k in ("ab", "p1", "p2", "p3")]
    assert abs(pts[1][1] - 20) < 1e-7 and pts[1][0] < 0                          # tangent: leaves horizontally to the left
    k = _curvature(lambda t: _bezier(pts, t), 1e-3)
    assert abs(abs(k) - 1 / 20) < 2e-4, k                                        # same curvature as the arc
    assert k > 0                                                                 # and it keeps turning the same way (counter-clockwise)
    # the solver's own curvature function agrees with the numerical one
    sk = solver.Sketch(e, C)
    vi, fn, _ = sk._curv_at("bz1", "ab")
    assert fn(sk._x0(vi)) == pytest.approx(_curvature(lambda t: _bezier(pts, t), 0.0 + 1e-3), abs=3e-4)


def test_conic_end_curvature_formula_matches_the_curve():
    from anvil.sketch.solver import conic_weight
    E = {"a": P(0, 0), "p": P(10, 12), "b": P(26, 3), "cn1": {"type": "conic", "a": "a", "b": "b", "p": "p", "rho": 0.7}}
    w = conic_weight(E["cn1"])

    def f(t):
        A, Q, B = np.array([0.0, 0]), np.array([10.0, 12]), np.array([26.0, 3])
        d = (1 - t) ** 2 + 2 * w * t * (1 - t) + t * t
        return ((1 - t) ** 2 * A + 2 * w * t * (1 - t) * Q + t * t * B) / d
    sk = solver.Sketch(E, [])
    for end, t in (("a", 2e-5), ("b", 1 - 2e-5)):
        vi, fn, _ = sk._curv_at("cn1", end)
        assert fn(sk._x0(vi)) == pytest.approx(_curvature(f, t, 1e-5), rel=1e-3)


def test_elliptical_arc_ends_ride_on_the_ellipse_and_dof():
    E = {"c": P(0, 0), "a": P(30, 0), "b": P(0, 12), "s": P(29, 4), "e": P(-28, 5),
         "ea1": {"type": "earc", "c": "c", "a": "a", "b": "b", "s": "s", "e": "e"}}
    r = solve(E, [])
    assert r["ok"] and r["dof"] == 7                        # 5 of the ellipse + where each end sits on it
    C = [{"id": "f", "type": "coincident", "a": "c", "b": "O"}, {"id": "h", "type": "horizontal", "a": "c", "b": "a"},
         {"id": "d1", "type": "distance", "a": "c", "b": "a", "value": "30"}, {"id": "d2", "type": "distance", "a": "c", "b": "b", "value": "12"}]
    r = solve(r["entities"], C, drag={"point": "s", "to": [10.0, 30.0]})
    e = r["entities"]
    assert r["ok"] and r["dof"] == 2
    for k in ("s", "e"):
        assert abs((e[k]["x"] / 30) ** 2 + (e[k]["y"] / 12) ** 2 - 1) < 1e-8
    assert 5 < e["s"]["x"] < 12 and e["s"]["y"] > 11             # it went to the point of the ellipse nearest the cursor
    # quadrant on an ellipse = its axis ends
    r = solve(e, C + [{"id": "q", "type": "quadrant", "a": "s", "b": "ea1", "q": 1}, {"id": "q2", "type": "quadrant", "a": "e", "b": "ea1", "q": 2}])
    e = r["entities"]
    assert r["ok"] and r["dof"] == 0
    assert (e["s"]["x"], e["s"]["y"]) == pytest.approx((0, 12), abs=1e-7) and (e["e"]["x"], e["e"]["y"]) == pytest.approx((-30, 0), abs=1e-7)


def test_quadrant_normal_and_equal_ellipses_solve():
    E = {"cc": P(5, 5), "c1": {"type": "circle", "c": "cc", "r": 10}, "q": P(4, 16), "p2": P(30, 40), "l1": L("q", "p2")}
    C = [{"id": "f", "type": "fix", "a": "c1"}, {"id": "q", "type": "quadrant", "a": "q", "b": "c1", "q": 1},
         {"id": "n", "type": "normal", "a": "l1", "b": "c1"}, {"id": "d", "type": "length", "a": "l1", "value": "7"}]
    r = solve(E, C)
    e = r["entities"]
    assert r["ok"] and r["dof"] == 0
    assert (e["q"]["x"], e["q"]["y"]) == pytest.approx((5, 15), abs=1e-7)
    assert (e["p2"]["x"], e["p2"]["y"]) == pytest.approx((5, 22), abs=1e-6)       # normal to the circle = straight out from the centre
    E = ellipse(0, 0, (20, 0), (0, 8))
    E.update(fc=P(50, 10), fa=P(60, 10), fb=P(50, 30), e2={"type": "ellipse", "c": "fc", "a": "fa", "b": "fb"})
    r = solve(E, [{"id": "f", "type": "fix", "a": "e1"}, {"id": "e", "type": "equal", "a": "e1", "b": "e2"}])
    e = r["entities"]
    assert r["ok"]
    assert math.hypot(e["fa"]["x"] - e["fc"]["x"], e["fa"]["y"] - e["fc"]["y"]) == pytest.approx(20, abs=1e-7)
    assert math.hypot(e["fb"]["x"] - e["fc"]["x"], e["fb"]["y"] - e["fc"]["y"]) == pytest.approx(8, abs=1e-7)


def test_diameter_dimension_across_a_centre_line():
    E = {"a": P(0, 0), "b": P(50, 0), "l1": L("a", "b", construction=True), "q": P(20, 9)}
    C = [{"id": "f", "type": "fix", "a": "l1"}, {"id": "d", "type": "distance", "a": "q", "b": "l1", "value": "30", "dia": True}]
    r = solve(E, C)
    assert r["ok"] and r["entities"]["q"]["y"] == pytest.approx(15)


def test_tangent_between_a_line_an_elliptical_arc_a_conic_and_a_bezier():
    E = {"c": P(0, 0), "a": P(30, 0), "b": P(0, 12), "s": P(30, 0), "e": P(0, 12),
         "ea1": {"type": "earc", "c": "c", "a": "a", "b": "b", "s": "s", "e": "e"},
         "q": P(33, -20), "l1": L("q", "s"),                                 # must become vertical (tangent at the end of the long axis)
         "kp": P(-14, 14), "kb": P(-30, 2), "cn1": {"type": "conic", "a": "e", "b": "kb", "p": "kp", "rho": 0.5},
         "b1": P(-33, -8), "b2": P(-20, -20), "bz1": {"type": "bezier", "pts": ["kb", "b1", "b2"]}}
    C = [{"id": "f", "type": "fix", "a": "ea1"}, {"id": "t1", "type": "tangent", "a": "l1", "b": "ea1"},
         {"id": "t2", "type": "tangent", "a": "ea1", "b": "cn1"}, {"id": "t3", "type": "tangent", "a": "cn1", "b": "bz1"}]
    r = solve(E, C)
    e = r["entities"]
    assert r["ok"], r
    assert e["q"]["x"] == pytest.approx(30, abs=1e-6)
    assert e["kp"]["y"] == pytest.approx(12, abs=1e-6)                       # the conic leaves the top of the ellipse horizontally
    u = np.array([e["kb"]["x"] - e["kp"]["x"], e["kb"]["y"] - e["kp"]["y"]])
    v = np.array([e["b1"]["x"] - e["kb"]["x"], e["b1"]["y"] - e["kb"]["y"]])
    assert abs(u[0] * v[1] - u[1] * v[0]) < 1e-6 * np.linalg.norm(u) * np.linalg.norm(v)


def _plane():
    from anvil.geom import Plane
    return Plane([0, 0, 0], [1, 0, 0], [0, 0, 1])


def _extrude_volume(E, C, depth=5.0):
    from tests.test_core import model, vol
    d, eng = model()
    sk = d.add_feature("sketch", {"plane": [{"t": "plane", "id": "top"}], "entities": E, "constraints": C})
    ex = d.add_feature("extrude", {"profile": [{"t": "sketch", "id": sk}], "depth": f"{depth} mm", "op": "new"})
    r = eng.regen(d.data)
    assert r["results"][sk].status == "ok", r["results"][sk].message
    assert r["results"][ex].status == "ok", r["results"][ex].message
    return vol(r["state"]), r["state"]


def test_elliptical_arc_region_and_extrude_volume():
    pytest.importorskip("OCP")
    from anvil.sketch import geometry
    # the upper half of a 30 x 12 ellipse closed by a line; "a" is the SHORT axis here (either order must work)
    E = {"c": P(0, 0), "a": P(0, 12), "b": P(-30, 0), "s": P(30, 0), "e": P(-30, 0),
         "ea1": {"type": "earc", "c": "c", "a": "a", "b": "b", "s": "s", "e": "e"}, "l1": L("e", "s")}
    g = geometry.build(solve(E, [])["entities"], _plane())
    assert [r.key for r in g.regions] == ["ea1+l1"]
    assert g.regions[0].area == pytest.approx(math.pi * 30 * 12 / 2, rel=1e-9)
    assert g.regions[0].centroid2d[1] == pytest.approx(4 * 12 / (3 * math.pi), rel=1e-7)        # it is the UPPER half
    v, _ = _extrude_volume(E, [], 5)
    assert v == pytest.approx(math.pi * 30 * 12 / 2 * 5, rel=1e-9)
    # swapping the ends gives the lower half (counter-clockwise from s to e)
    E["ea1"].update(s="e", e="s")
    g = geometry.build(E, _plane())
    assert g.regions[0].centroid2d[1] == pytest.approx(-4 * 12 / (3 * math.pi), rel=1e-7)


def test_conic_region_is_exact_for_a_circle_and_a_parabola():
    pytest.importorskip("OCP")
    from anvil.sketch import geometry
    w = math.sqrt(2) / 2
    E = {"o": P(0, 0), "a": P(10, 0), "b": P(0, 10), "p": P(10, 10), "cn1": {"type": "conic", "a": "a", "b": "b", "p": "p", "rho": w / (1 + w)},
         "l1": L("o", "a"), "l2": L("b", "o")}
    g = geometry.build(E, _plane())
    assert g.regions[0].area == pytest.approx(math.pi * 25, rel=1e-9)        # rho = 0.4142: a quarter circle
    v, _ = _extrude_volume(E, [], 4)
    assert v == pytest.approx(math.pi * 25 * 4, rel=1e-9)
    E["cn1"]["rho"] = 0.5                                                    # a parabola: 2/3 of the tangent triangle on top of the chord
    g = geometry.build(E, _plane())
    assert g.regions[0].area == pytest.approx(50 + 50 * 2 / 3, rel=1e-12)


def test_bezier_and_bspline_regions():
    pytest.importorskip("OCP")
    from anvil.sketch import geometry
    ctrl = [(0, 0), (10, 20), (30, 20), (40, 0)]
    E = {f"p{i}": P(*q) for i, q in enumerate(ctrl)}
    E.update(bz1={"type": "bezier", "pts": ["p0", "p1", "p2", "p3"]}, l1=L("p3", "p0"))
    g = geometry.build(E, _plane())
    ts = np.linspace(0, 1, 20001)
    pts = np.array([_bezier(ctrl, t) for t in ts])
    exact = abs(np.sum((pts[1:, 0] - pts[:-1, 0]) * (pts[1:, 1] + pts[:-1, 1]) / 2))      # area under the curve (trapezoids)
    assert g.regions[0].area == pytest.approx(exact, rel=1e-7) and g.regions[0].area == pytest.approx(420, rel=1e-6)
    v, _ = _extrude_volume(E, [], 2.5)
    assert v == pytest.approx(420 * 2.5, rel=1e-6)
    # a clamped cubic B-spline with one inner knot and weights (as a DXF gives it) builds too
    E.update(p2=P(30, 25), p3=P(50, 20), p4=P(60, 0), l1=L("p4", "p0"),
             bz1={"type": "bezier", "pts": ["p0", "p1", "p2", "p3", "p4"], "deg": 3, "knots": [0, 0, 0, 0, 0.5, 1, 1, 1, 1], "w": [1, 1, 2, 1, 1]})
    g = geometry.build(E, _plane())
    assert len(g.regions) == 1
    # the same curve from OpenCascade's own evaluation: the sketch edge is that B-spline, not an approximation
    from OCP.BRepAdaptor import BRepAdaptor_Curve
    ad = BRepAdaptor_Curve(g.edges["bz1"])
    N, den = [0.0] * 5, 0.0
    t = 0.3                                              # in the first span [0, 0.5): de Boor by hand
    U = [0, 0, 0, 0, 0.5, 1, 1, 1, 1]

    def basis(i, k, u):
        if k == 0:
            return 1.0 if U[i] <= u < U[i + 1] else 0.0
        a = (u - U[i]) / (U[i + k] - U[i]) * basis(i, k - 1, u) if U[i + k] > U[i] else 0.0
        b = (U[i + k + 1] - u) / (U[i + k + 1] - U[i + 1]) * basis(i + 1, k - 1, u) if U[i + k + 1] > U[i + 1] else 0.0
        return a + b
    ctrl5, w5 = [(0, 0), (10, 20), (30, 25), (50, 20), (60, 0)], [1, 1, 2, 1, 1]
    num = np.zeros(2)
    for i in range(5):
        b = basis(i, 3, t) * w5[i]
        num += b * np.array(ctrl5[i], float)
        den += b
    q = ad.Value(ad.FirstParameter() + t * (ad.LastParameter() - ad.FirstParameter()))
    assert (q.X(), q.Y()) == pytest.approx(tuple(num / den), abs=1e-9)


def test_text_regions_and_extrude_volume():
    pytest.importorskip("OCP")
    import build123d as bd
    from anvil.sketch import geometry
    E = {"a": P(5, 5), "b": P(60, 5), "t1": {"type": "text", "a": "a", "b": "b", "text": "Ao", "font": "DejaVu Sans", "h": "10"}}
    g = geometry.build(E, _plane())
    assert len(g.edges) > 10 and all(k.startswith("t1~") for k in g.edges)
    # an A and an o: two letters (material) each with one hole
    assert sorted(r.depth for r in g.regions) == [0, 0, 1, 1] and all(r.key.startswith("t1") for r in g.regions)
    ref = bd.Text("Ao", font_size=10, font="DejaVu Sans", text_align=(bd.TextAlign.LEFT, bd.TextAlign.BOTTOM))
    area = sum(f.area for f in ref.faces())
    assert sum(r.area for r in g.material_regions()) == pytest.approx(area, rel=1e-6)
    xs = [r.centroid2d[0] for r in g.regions]
    assert min(xs) > 5 and max(xs) < 25 and all(5 < r.centroid2d[1] < 15 for r in g.regions)      # on the baseline, starting at a
    _v, st = _extrude_volume(E, [], 2)
    from anvil import kernel as K
    assert len(st.bodies) == 2                                               # one part per letter, each with its hole
    assert sum(K.volume(b.shape) for b in st.bodies.values()) == pytest.approx(area * 2, rel=1e-6)
    # the baseline direction turns the text; the height comes from an expression
    E["b"] = P(5, 60)
    E["t1"]["h"] = "#th * 2"
    g = geometry.build(E, _plane(), {"th": 10.0})
    assert sum(r.area for r in g.material_regions()) == pytest.approx(area * 4, rel=1e-6)
    assert all(r.centroid2d[0] < 5 for r in g.regions)                       # it now runs up the page, letters to the left of the baseline
    # the solver hands the outlines to the editor; the regenerating feature does not pay for them
    r = solve(E, [], {"th": 10.0})
    assert len(r["polylines"]) == len(g.edges) and all(k.startswith("t1~") for k in r["polylines"])
    assert "polylines" not in solve(E, [], curves=False)
    # the finished sketch lists the outline pieces for the viewport, and they resolve as sketch edges
    shown = st.solved[next(iter(st.solved))]["entities"]
    pieces = {k: e for k, e in shown.items() if e.get("of") == "t1" and e["type"] != "point"}
    assert set(pieces) == set(st.sketches[next(iter(st.sketches))].edges)
    kinds = {e["type"] for e in pieces.values()}
    assert kinds == {"line", "textedge"}                                     # straight pieces as lines, curved ones by polyline
    ln = next(e for e in pieces.values() if e["type"] == "line")
    assert shown[ln["a"]]["hidden"] and shown[ln["a"]]["type"] == "point"


def test_spline_tangent_handle_sets_direction_and_solver_returns_its_polyline():
    pytest.importorskip("OCP")
    E = {"p0": P(0, 0), "p1": P(20, 10), "p2": P(40, 0), "h": P(20, 20), "s1": {"type": "spline", "pts": ["p0", "p1", "p2"], "tan": {"p1": "h"}}}
    r = solve(E, [])
    assert r["dof"] == 8                                                     # three fit points and the handle
    pl = np.array(r["polylines"]["s1"])
    i = int(np.argmin(np.linalg.norm(pl - [20, 10], axis=1)))
    d = pl[i + 1] - pl[i - 1]
    assert abs(d[0]) < 0.05 * abs(d[1]) and d[1] > 0                         # straight up through p1, as the handle says
    # tangent to a line through the handle: the handle swings into line with it
    E.update(q=P(60, 12), l1=L("p1", "q"))
    r = solve(E, [{"id": "f", "type": "fix", "a": "l1"}, {"id": "t", "type": "tangent", "a": "s1", "b": "l1"}])
    e = r["entities"]
    u, v = (e["h"]["x"] - 20, e["h"]["y"] - 10), (40, 2)
    assert r["ok"] and abs(u[0] * v[1] - u[1] * v[0]) < 1e-6
    # without a handle there is nothing to make tangent
    del E["s1"]["tan"]
    r = solve(E, [{"id": "t", "type": "tangent", "a": "s1", "b": "l1"}])
    assert r["errors"] and "handle" in r["errors"][0]["error"]


def test_projected_tilted_arc_becomes_an_elliptical_arc_and_pierce_point():
    pytest.importorskip("OCP")
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeEdge
    from OCP.GC import GC_MakeArcOfCircle
    from OCP.gp import gp_Pnt, gp_Circ, gp_Ax2, gp_Dir
    from anvil.geom import Plane, edge_info
    from anvil.features import sketch as fsk
    from anvil.sketch import geometry
    # a 100-degree arc of radius 20 on a plane tilted 50 degrees about X, seen from the top plane
    tilt = math.radians(50)
    axis = gp_Dir(0, -math.sin(tilt), math.cos(tilt))
    circ = gp_Circ(gp_Ax2(gp_Pnt(3, 4, 5), axis, gp_Dir(1, 0, 0)), 20)
    edge = BRepBuilderAPI_MakeEdge(GC_MakeArcOfCircle(circ, 0.3, 0.3 + math.radians(100), True).Value()).Edge()

    class R:
        pass
    r = R()
    r.edge, r.info = edge, edge_info(edge)
    plane = Plane([0, 0, 0], [1, 0, 0], [0, 0, 1])
    ents = {k: P(0, 0) for k in "cabse"}
    ents["ea1"] = {"type": "earc", "c": "c", "a": "a", "b": "b", "s": "s", "e": "e", "ref": {}}
    fsk._place(None, plane, ents, ents["ea1"], r)
    assert (ents["c"]["x"], ents["c"]["y"]) == pytest.approx((3, 4))
    A = math.hypot(ents["a"]["x"] - 3, ents["a"]["y"] - 4)
    B = math.hypot(ents["b"]["x"] - 3, ents["b"]["y"] - 4)
    assert A == pytest.approx(20) and B == pytest.approx(20 * math.cos(tilt))
    assert all(ents[k]["fixed"] for k in "cabse")
    # the sketch edge lies exactly under the model edge: same length as the projected arc, and its ends are the arc's ends
    g = geometry.build(ents, plane)
    from OCP.BRepAdaptor import BRepAdaptor_Curve
    ad = BRepAdaptor_Curve(edge)
    ts = np.linspace(ad.FirstParameter(), ad.LastParameter(), 4001)
    pts = np.array([[ad.Value(t).X(), ad.Value(t).Y()] for t in ts])
    flat = float(np.sum(np.linalg.norm(pts[1:] - pts[:-1], axis=1)))
    assert edge_info(g.edges["ea1"])["length"] == pytest.approx(flat, rel=1e-6)
    ends = {(round(ents[k]["x"], 6), round(ents[k]["y"], 6)) for k in "se"}
    assert ends == {(round(pts[0][0], 6), round(pts[0][1], 6)), (round(pts[-1][0], 6), round(pts[-1][1], 6))}
    # pierce: where an edge crosses the sketch plane
    line = BRepBuilderAPI_MakeEdge(gp_Pnt(3, 4, -5), gp_Pnt(5, 8, 15)).Edge()
    assert fsk.pierce_point(line, plane) == pytest.approx([3.5, 5.0, 0.0])
    ring = BRepBuilderAPI_MakeEdge(gp_Circ(gp_Ax2(gp_Pnt(0, 0, 0), gp_Dir(0, 1, 0)), 7)).Edge()
    assert fsk.pierce_point(ring, plane, [6, 0, 0]) == pytest.approx([7, 0, 0], abs=1e-9)
    assert fsk.pierce_point(ring, plane, [-6, 0, 0]) == pytest.approx([-7, 0, 0], abs=1e-9)
    assert fsk.pierce_point(BRepBuilderAPI_MakeEdge(gp_Pnt(3, 4, 5), gp_Pnt(5, 8, 15)).Edge(), plane) is None


def _mixed_sketch(n=26):
    """About 300 entities in ONE connected block: 26 dimensioned rectangles standing on a common base line (each can
    slide along it, the base line can move up and down: 27 degrees of freedom), each with a circle tangent to two of
    its sides and an arc on its right side."""
    E, C = {}, []
    k = 0

    def con(**c):
        nonlocal k
        k += 1
        C.append({"id": f"k{k}", **c})
    prev = None
    for i in range(n):
        x = 30.0 * i
        ids = [f"r{i}_{j}" for j in range(4)]
        for j, (dx, dy) in enumerate(((0, 0), (22, 0.2), (22.2, 14), (-0.2, 14.1))):
            E[ids[j]] = P(x + dx, dy)
        ls = [f"s{i}_{j}" for j in range(4)]
        for j in range(4):
            E[ls[j]] = L(ids[j], ids[(j + 1) % 4])
        con(type="horizontal", a=ls[0]); con(type="vertical", a=ls[1]); con(type="horizontal", a=ls[2]); con(type="vertical", a=ls[3])
        con(type="length", a=ls[0], value="22"); con(type="length", a=ls[1], value="14")
        if prev:
            con(type="horizontal", a=prev, b=ids[0])                      # all on one base line
        E[f"cc{i}"] = P(x + 6.2, 6.1)
        E[f"c{i}"] = {"type": "circle", "c": f"cc{i}", "r": 6.5}
        con(type="tangent", a=ls[0], b=f"c{i}"); con(type="tangent", a=ls[3], b=f"c{i}"); con(type="radius", a=f"c{i}", value="6")
        E[f"ac{i}"] = P(x + 22, 7)
        E[f"a{i}"] = {"type": "arc", "c": f"ac{i}", "a": ids[1], "b": ids[2]}
        con(type="midpoint", a=f"ac{i}", b=ls[1])
        prev = ids[1]
    return E, C


def _pace():
    """How long a fixed amount of plain Python arithmetic takes right now (median of 9 runs; about 7 ms on the
    development machine at full speed)."""
    def once():
        t = time.perf_counter()
        s = 0.0
        for i in range(100000):
            s += (i * 0.5) ** 0.5
        return time.perf_counter() - t
    return sorted(once() for _ in range(9))[4]


def test_one_drag_step_on_a_300_entity_sketch_stays_under_10_ms():
    E, C = _mixed_sketch()
    assert len(E) >= 300
    r = solve(E, C)
    assert r["ok"] and r["dof"] == 27, (r["conflicts"], r["dof"])
    E = r["entities"]
    sk = solver.Sketch(E, C)
    blocks, _g, _l = solver._blocks(sk, set(sk.fixed_vars))
    assert max(len(b.vars) for b in blocks) > 300                              # really one big block, not many small ones
    pid = "r13_2"
    x0, y0, far = E[pid]["x"], E[pid]["y"], E["r0_0"]["y"]
    times = []
    for k in range(30):
        t = time.perf_counter()
        r = solve(E, C, drag={"point": pid, "to": [E[pid]["x"] + (1.5 if k % 2 else -1.0), E[pid]["y"] + 0.8]}, analyse=False)
        times.append(time.perf_counter() - t)
        assert r["ok"], (k, r["residual"])
        E = r["entities"]
    # the corner followed the cursor (0.8 up and -1 / +1.5 sideways a step), and every rectangle came up with it
    assert E[pid]["y"] == pytest.approx(y0 + 24, abs=1e-6) and E[pid]["x"] == pytest.approx(x0 + 7.5, abs=1e-6)
    assert E["r0_0"]["y"] == pytest.approx(far + 24, abs=1e-6) and E["r25_2"]["y"] == pytest.approx(y0 + 24, abs=1e-6)
    assert E["cc13"]["x"] == pytest.approx(E["r13_0"]["x"] + 6, abs=1e-7)       # its circle stayed tangent
    times.sort()
    med, quick = times[len(times) // 2], times[len(times) // 4]
    # Under 10 ms at this machine's normal speed (typically: median 5-7 ms).  When the processor is throttled or shared
    # with heavy jobs everything runs several times slower, so the budget follows a fixed piece of plain Python work
    # timed right now (_pace: about 7 ms at normal speed).
    slow = max(1.0, _pace() / 0.007)
    print(f"\n300-entity drag step: median {med * 1e3:.2f} ms, lower quartile {quick * 1e3:.2f}, min {times[0] * 1e3:.2f}, max {times[-1] * 1e3:.2f} "
          f"({len(E)} entities, {len(C)} constraints; machine pace x{slow:.1f})")
    assert quick < 0.010 * slow, (slow, times)


def test_dxf_round_trip_through_the_export():
    """Export a sketch as DXF through the server's export, import the file into a new sketch: the same regions."""
    pytest.importorskip("OCP")
    pytest.importorskip("ezdxf")
    import tempfile
    from anvil import server
    from anvil.sketch import dxf, geometry
    from fastapi.testclient import TestClient
    # a plate with a slot (lines + arcs), a circle, an ellipse, a spline-sided notch, a conic corner and a rectangle hole
    E = {"p1": P(0, 0), "p2": P(120, 0), "p3": P(120, 60), "p4": P(0, 60), "l1": L("p1", "p2"), "l2": L("p2", "p3"), "l4": L("p4", "p1"),
         "k1": P(90, 60), "k2": P(60, 80), "k3": P(30, 60), "l3a": L("p3", "k1"), "l3b": L("k3", "p4"),
         "s1": {"type": "spline", "pts": ["k1", "k2", "k3"]},
         "cc": P(20, 20), "c1": {"type": "circle", "c": "cc", "r": 8},
         "s_a": P(50, 12), "s_b": P(80, 12), "s1a": P(50, 18), "s1b": P(50, 6), "s2a": P(80, 18), "s2b": P(80, 6),
         "sl1": L("s1a", "s2a"), "sl2": L("s1b", "s2b"),
         "sa1": {"type": "arc", "c": "s_a", "a": "s1a", "b": "s1b"}, "sa2": {"type": "arc", "c": "s_b", "a": "s2b", "b": "s2a"},
         "ec": P(95, 35), "ea": P(110, 35), "eb": P(95, 43), "e1": {"type": "ellipse", "c": "ec", "a": "ea", "b": "eb"},
         "b0": P(20, 40), "b1": P(30, 55), "b2": P(50, 50), "b3": P(55, 38), "bz1": {"type": "bezier", "pts": ["b0", "b1", "b2", "b3"]}, "bl": L("b3", "b0")}
    plane = _plane()
    g0 = geometry.build(solve(E, [])["entities"], plane)
    want = sorted(round(r.area, 3) for r in g0.regions)
    assert len(want) == 5
    with tempfile.TemporaryDirectory() as tmp:
        old = server.SESSION
        server.SESSION = server.Session()
        try:
            with TestClient(server.app) as c:
                c.post("/api/file", json={"action": "new", "name": "dxf round trip", "save": False})
                r = c.post("/api/op", json={"op": "add_feature", "args": {"type": "sketch", "params": {"plane": [{"t": "plane", "id": "top"}], "entities": E, "constraints": []}}})
                sk = r.json()["id"]
                r = c.post("/api/export", json={"format": "dxf", "ref": {"t": "sketch", "id": sk}, "path": f"{tmp}/sketch.dxf"})
                assert r.status_code == 200, r.text
                text = open(r.json()["path"], encoding="utf-8", errors="replace").read()
                # the importer is reached through the editor's solve channel
                r = c.post("/api/sketch/solve", json={"entities": {}, "constraints": [], "drag": {"call": "import_dxf", "text": text}})
                assert r.status_code == 200, r.text
                via_channel = r.json()
        finally:
            server.SESSION = old
    got = dxf.import_text(text)
    assert via_channel["count"] == got["count"] and not got["skipped"], got["skipped"]
    types = sorted(e["type"] for e in got["entities"].values() if e["type"] != "point")
    assert types.count("circle") == 1 and types.count("ellipse") == 1 and types.count("arc") == 2 and types.count("line") == 8
    assert types.count("bezier") + types.count("spline") == 2
    assert got["bbox"][0] == pytest.approx([0, 0], abs=1e-6) and got["bbox"][1][0] == pytest.approx(120, abs=1e-6)
    r2 = solve(got["entities"], [])
    assert r2["ok"]
    g1 = geometry.build(r2["entities"], plane)
    have = sorted(round(r.area, 3) for r in g1.regions)
    assert have == pytest.approx(want, abs=2e-3), (have, want)
    assert sorted(r.depth for r in g1.regions) == sorted(r.depth for r in g0.regions)
    # connected: the outline's end points were merged, so the plate is one closed loop
    plate = max(g1.regions, key=lambda r: r.area)
    assert len(plate.entities) >= 7


def test_dxf_import_of_polylines_bulges_units_and_blocks():
    pytest.importorskip("ezdxf")
    import io
    import ezdxf
    from anvil.sketch import dxf, geometry
    doc = ezdxf.new("R2010")
    doc.header["$INSUNITS"] = 1                                              # inches
    msp = doc.modelspace()
    # a stadium: two straight sides and two half-circle ends given as bulges (1 = half circle, counter-clockwise)
    msp.add_lwpolyline([(0, 0, 0), (2, 0, 1), (2, 1, 0), (0, 1, 1)], format="xyb", close=True)
    blk = doc.blocks.new("HOLE")
    blk.add_circle((0, 0), 0.125)
    msp.add_blockref("HOLE", (0.5, 0.5))
    msp.add_blockref("HOLE", (1.5, 0.5))
    msp.add_arc((5, 0), 1, 0, 90)
    msp.add_ellipse((8, 0), major_axis=(2, 0), ratio=0.5, start_param=0, end_param=math.pi)
    msp.add_text("ignored")
    buf = io.StringIO()
    doc.write(buf)
    got = dxf.import_text(buf.getvalue())
    assert got["units"] == 25.4 and got["skipped"] == {"TEXT": 1}
    kinds = sorted(e["type"] for e in got["entities"].values() if e["type"] != "point")
    assert kinds == ["arc", "arc", "arc", "circle", "circle", "earc", "line", "line"]
    g = geometry.build(solve(got["entities"], [])["entities"], _plane())
    areas = sorted(r.area for r in g.regions)
    hole = math.pi * (0.125 * 25.4) ** 2
    stadium = (2 * 1 + math.pi * 0.25) * 25.4 ** 2
    assert areas == pytest.approx([hole, hole, stadium - 2 * hole], rel=1e-9)
    ea = next(e for e in got["entities"].values() if e["type"] == "earc")
    P_ = lambda k: (got["entities"][ea[k]]["x"], got["entities"][ea[k]]["y"])      # noqa: E731
    assert P_("s") == pytest.approx((10 * 25.4, 0)) and P_("e") == pytest.approx((6 * 25.4, 0), abs=1e-9)
    with pytest.raises(ValueError):
        dxf.import_text("this is not a drawing")


def test_macros_for_ellipse_and_text_are_fully_defined():
    pytest.importorskip("OCP")
    from anvil.sketch_macros import build, free_points, MacroError
    from anvil.sketch import geometry
    sk = build([{"ellipse": {"cx": 10, "cy": 5, "rx": "#a", "ry": 8, "angle": 30}},
                {"text": {"x": 60, "y": -20, "text": "OK", "height": 8, "angle": 90, "font": "DejaVu Sans"}}], {"a": 20.0})
    r = solve(sk["entities"], sk["constraints"], {"a": 20.0})
    assert r["ok"] and r["dof"] == 0 and not r["errors"]
    assert [c["name"] for c in sk["created"]] == ["ellipse1", "text1"] and free_points(sk["entities"]) == []
    e = r["entities"]
    el = next(v for v in e.values() if v["type"] == "ellipse")
    a = np.array([e[el["a"]]["x"] - 10, e[el["a"]]["y"] - 5])
    assert np.linalg.norm(a) == pytest.approx(20) and math.degrees(math.atan2(a[1], a[0])) == pytest.approx(30)
    g = geometry.build(e, _plane(), {"a": 20.0})
    assert max(x.area for x in g.regions) == pytest.approx(math.pi * 20 * 8, rel=1e-9)
    letters = [x for x in g.regions if x.key.startswith("t")]
    assert len(letters) == 3 and all(x.centroid2d[0] < 60 and x.centroid2d[1] > -20 for x in letters)      # O (with its hole) and K, running up the page
    r2 = solve(sk["entities"], sk["constraints"], {"a": 35.0})
    e2 = r2["entities"]
    assert math.hypot(e2[el["a"]]["x"] - 10, e2[el["a"]]["y"] - 5) == pytest.approx(35)              # the expression stayed parametric
    with pytest.raises(MacroError):
        build([{"text": {"text": ""}}])
