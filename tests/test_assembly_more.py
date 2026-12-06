"""Assemblies, second part: relations, tangent and width mates, turn counting, joint freedom (solver), then
connectors, sub-assemblies, patterns, replicate, configurations, positions, BOM and measuring through the server."""
import csv
import json
import math
import os
import time

import numpy as np
import pytest
from scipy.spatial.transform import Rotation

from anvil.assembly.solver import System, _tangent
from tests.test_assembly import (client, op, live, header, face, edge, T, mate_of, frame, placement, now, chain,   # noqa: F401
                                 plate_and_pin, _vertices)

DEG = math.pi / 180


# =========================================================================== solver
def hinge(mid, body, at=(0, 0, 0), axis_rv=(0, 0, 0), kind="revolute", **more):
    F = frame(at, axis_rv)
    return {"id": mid, "type": kind, "a": body, "b": None, "fa": F, "fb": F, **more}


def two_gears(ratio=2.0, **more):
    bodies = [{"id": "g1", "center": (0, 0, 0), "radius": 20}, {"id": "g2", "center": (60, 0, 0), "radius": 40}]
    mates = [hinge("h1", "g1"), hinge("h2", "g2", (60, 0, 0))]
    # h2 = -ratio * h1  (meshing gears turn against each other)
    rel = {"id": "gear", "terms": [("h2", 5, 1.0), ("h1", 5, ratio)], "c": None}
    return System(bodies, mates, relations=[rel], **more), mates


def test_gear_ratio_holds_while_dragging_and_counts_turns():
    s, mates = two_gears(2.0)
    assert s.solve()["ok"] and s.analyse()["dof"] == 1 and s.analyse()["joints"] == {"g1": 1, "g2": 0}
    # drag the big gear three times round: the small one makes six turns the other way, the ratio never slips
    s.drag_begin("g2", (60 + 30, 0, 0))
    worst = 0.0
    for k in range(1, 121):
        a = k * (6 * math.pi / 120)
        rep = s.drag((60 + 30 * math.cos(a), 30 * math.sin(a), 50), (0, 0, -1))
        assert rep["ok"], (k, rep["residual"])
        v1, v2 = rep["mates"]["h1"]["values"][5], rep["mates"]["h2"]["values"][5]
        worst = max(worst, abs(v2 + 2.0 * v1))
        assert v2 == pytest.approx(a, abs=2e-3)
    assert worst < 1e-8
    assert v2 == pytest.approx(6 * math.pi, abs=2e-3) and v1 == pytest.approx(-3 * math.pi, abs=2e-3)
    # the pose agrees with the counted angle (g1 turned -540 degrees = half a turn)
    assert np.allclose(s.matrices()["g1"][:3, :3], Rotation.from_rotvec([0, 0, math.pi]).as_matrix(), atol=1e-5)


def test_driving_a_geared_mate_far_goes_the_long_way():
    bodies = [{"id": "g1", "center": (0, 0, 0), "radius": 20}, {"id": "g2", "center": (60, 0, 0), "radius": 40}]
    mates = [hinge("h1", "g1", drive={5: 0.0}), hinge("h2", "g2", (60, 0, 0))]
    s = System(bodies, mates, relations=[{"id": "gear", "terms": [("h2", 5, 1.0), ("h1", 5, 0.25)], "c": None}])
    s.target[0, 5] = 1000 * DEG                                  # almost three turns of the pinion
    rep = s.solve()
    assert rep["ok"]
    assert rep["mates"]["h1"]["values"][5] == pytest.approx(1000 * DEG, abs=1e-8)
    assert rep["mates"]["h2"]["values"][5] == pytest.approx(-250 * DEG, abs=1e-8)
    assert np.allclose(s.matrices()["g2"][:3, :3], Rotation.from_rotvec([0, 0, -250 * DEG]).as_matrix(), atol=1e-7)
    # a stored turn count is where the angle continues from
    s2 = System(bodies[:1], [hinge("h1", "g1", turns=2)])
    assert s2.solve()["mates"]["h1"]["values"][5] == pytest.approx(4 * math.pi, abs=1e-9)


def test_rack_and_pinion_screw_and_linear_relations():
    # rack and pinion: 30 mm of travel per turn
    bodies = [{"id": "pinion", "center": (0, 0, 0), "radius": 10}, {"id": "rack", "center": (0, 10, 0), "radius": 40}]
    mates = [hinge("h", "pinion"), hinge("s", "rack", (0, 10, 0), (0, math.pi / 2, 0), kind="slider")]      # slides along world X
    s = System(bodies, mates, relations=[{"id": "rp", "terms": [("s", 2, 1.0), ("h", 5, -30.0 / (2 * math.pi))], "c": None}])
    assert s.analyse()["dof"] == 1
    s.drag_begin("rack", (0, 10, 0))
    rep = s.drag((45.0, 10, 50), (0, 0, -1))
    assert rep["ok"] and rep["mates"]["s"]["values"][2] == pytest.approx(45.0, abs=1e-4)
    assert rep["mates"]["h"]["values"][5] == pytest.approx(1.5 * 2 * math.pi, abs=1e-5)          # one and a half turns
    # screw: a cylindrical mate whose travel follows its angle, 2 mm per turn
    nut = [{"id": "nut", "center": (0, 0, 0), "radius": 8}]
    cyl = hinge("c", "nut", kind="cylindrical", drive={5: 0.0})
    s = System(nut, [cyl], relations=[{"id": "screw", "terms": [("c", 2, 1.0), ("c", 5, -2.0 / (2 * math.pi))], "c": None}])
    s.target[0, 5] = 5 * 2 * math.pi
    rep = s.solve()
    assert rep["ok"] and rep["mates"]["c"]["values"][2] == pytest.approx(10.0, abs=1e-8)        # five turns: 10 mm
    assert System(nut, [hinge("c", "nut", kind="cylindrical")], relations=[{"id": "screw", "terms": [("c", 2, 1.0), ("c", 5, -1.0)], "c": None}]).analyse()["dof"] == 1
    # linear: two sliders, the second moves twice as far
    bodies = [{"id": "a", "center": (0, 0, 0), "radius": 10}, {"id": "b", "center": (0, 50, 0), "radius": 10}]
    mates = [hinge("s1", "a", kind="slider"), hinge("s2", "b", (0, 50, 0), kind="slider")]
    s = System(bodies, mates, relations=[{"id": "lin", "terms": [("s2", 2, 1.0), ("s1", 2, -2.0)], "c": None}])
    s.drag_begin("a", (0, 0, 0))
    rep = s.drag((0, -100, 7.0), (0, 1, 0))
    assert rep["ok"] and rep["mates"]["s1"]["values"][2] == pytest.approx(7.0, abs=1e-5) and rep["mates"]["s2"]["values"][2] == pytest.approx(14.0, abs=1e-5)
    assert s.analyse()["dof"] == 1 and s.analyse()["joints"] == {"a": 1, "b": 0}
    # a relation that cannot hold (both ends driven apart) is reported under its own id
    mates = [hinge("s1", "a", kind="slider", drive={2: 1.0}), hinge("s2", "b", (0, 50, 0), kind="slider", drive={2: 5.0})]
    rep = System(bodies, mates, relations=[{"id": "lin", "terms": [("s2", 2, 1.0), ("s1", 2, -2.0)], "c": 0.0}]).solve()
    assert not rep["ok"] and not rep["mates"]["lin"]["ok"]


def test_limits_on_every_free_value_and_beyond_half_a_turn():
    # cylindrical: travel 0..12 and angle -400..400 degrees
    cyl = hinge("c", "a", kind="cylindrical", limits={2: (0.0, 12.0), 5: (-400 * DEG, 400 * DEG)}, drive={5: 0.0})
    s = System([{"id": "a", "center": (0, 0, 0), "radius": 15}], [cyl])
    s.target[0, 5] = 390 * DEG
    assert s.solve()["ok"]
    free = System([{"id": "a", "center": (0, 0, 0), "radius": 15}], [{**cyl, "drive": {}, "turns": 1,
                  "fa": frame((0, 0, 30), (0, 0, 60 * DEG))}])            # at 420 degrees and 30 mm: both outside
    rep = free.solve()
    assert rep["ok"] and rep["mates"]["c"]["values"][2] == pytest.approx(12.0, abs=1e-7)
    # 420 degrees is outside, but the same pose read as 60 degrees is inside: nothing turns, the count is dropped
    assert rep["mates"]["c"]["values"][5] == pytest.approx(60 * DEG, abs=1e-7)
    assert np.allclose(free.matrices()["a"][:3, :3], np.eye(3), atol=1e-9)
    kept = System([{"id": "a", "center": (0, 0, 0), "radius": 15}], [{**cyl, "drive": {}, "turns": 1, "fa": frame((0, 0, 3), (0, 0, 20 * DEG))}])
    assert kept.solve()["mates"]["c"]["values"][5] == pytest.approx(380 * DEG, abs=1e-7)      # inside the range: the count stays
    # dragging a hinge limited to +-270 degrees stops at 270, not at 180
    h = hinge("h", "a", limits={5: (-270 * DEG, 270 * DEG)})
    s = System([{"id": "a", "center": (0, 0, 0), "radius": 15}], [h])
    s.drag_begin("a", (10, 0, 0))
    for k in range(1, 80):
        a = k * 5 * DEG
        rep = s.drag((10 * math.cos(a), 10 * math.sin(a), 50), (0, 0, -1))
    assert rep["ok"] and rep["mates"]["h"]["values"][5] == pytest.approx(270 * DEG, abs=1e-5)
    # planar with limits on x and y: a box the part stays in
    pl = hinge("p", "a", kind="planar", limits={0: (-5.0, 5.0), 1: (0.0, 3.0)})
    s = System([{"id": "a", "center": (0, 0, 0), "radius": 15}], [pl])
    s.drag_begin("a", (0, 0, 0))
    rep = s.drag((40, 40, 50), (0, 0, -1))
    assert rep["ok"] and rep["mates"]["p"]["values"][0] == pytest.approx(5.0, abs=1e-6) and rep["mates"]["p"]["values"][1] == pytest.approx(3.0, abs=1e-6)


def _surf(kind, p=(0, 0, 0), d=(0, 0, 1), r=0.0):
    return {"type": kind, "p": list(p), "d": list(d), "r": r}


@pytest.mark.parametrize("ga,gb,inside", [
    (_surf("sphere", (3, 4, 20), r=6), _surf("plane", (0, 0, 1), (0, 0, 1)), False),
    (_surf("plane", (3, 4, 20), (0.2, 0.1, 1)), _surf("sphere", (0, 0, 1), r=4), False),
    (_surf("cylinder", (3, 4, 20), (1, 0.2, 0.3), 6), _surf("plane", (0, 0, 1), (0, 0, 1)), False),
    (_surf("plane", (3, 4, 20), (0.2, 0.1, 1)), _surf("cylinder", (0, 0, 1), (1, 0, 0), 5), False),
    (_surf("sphere", (3, 4, 20), r=6), _surf("sphere", (0, 0, 1), r=4), False),
    (_surf("sphere", (3, 4, 20), r=6), _surf("cylinder", (0, 0, 1), (1, 0, 0), 5), False),
    (_surf("cylinder", (3, 4, 20), (0, 1, 0), 6), _surf("sphere", (0, 0, 1), r=4), False),
    (_surf("cylinder", (3, 4, 20), (0.1, 1, 0.3), 6), _surf("cylinder", (0, 0, 1), (1, 0, 0), 5), False),
    (_surf("cylinder", (3, 4, 20), (1, 0, 0), 6), _surf("cylinder", (0, 0, 1), (1, 0, 0), 5), False),
    (_surf("cylinder", (1, 1, 1), (1, 0, 0), 3), _surf("cylinder", (0, 0, 1), (1, 0, 0), 8), True),
])
def test_tangent_reaches_contact_and_its_gradients_are_right(ga, gb, inside):
    for g in (ga, gb):
        g["d"] = (np.array(g["d"], float) / np.linalg.norm(g["d"])).tolist()
    ex = {"id": "t", "kind": "tangent", "a": "a", "b": "b", "ga": ga, "gb": gb, "sign": 1.0, "inside": inside}
    bodies = [{"id": "a", "center": ga["p"], "radius": 10}, {"id": "b", "center": gb["p"], "radius": 12}]
    s = System(bodies, [], extras=[ex])
    # the analytic Jacobian against finite differences
    _, J, _, _ = s._eval()
    h = 1e-6
    num = np.zeros_like(J)
    for j in range(J.shape[1]):
        dy = np.zeros(J.shape[1])
        dy[j] = h
        st = s._state()
        s._apply(dy)
        rp = s._eval(jac=False)[0]
        s._restore(st)
        s._apply(-dy)
        rm = s._eval(jac=False)[0]
        s._restore(st)
        num[:, j] = (rp - rm) / (2 * h)
    assert np.allclose(J, num, atol=2e-6), np.abs(J - num).max()
    rep = s.solve()
    assert rep["ok"] and rep["mates"]["t"]["ok"]
    rows = 2 if {ga["type"], gb["type"]} == {"plane", "cylinder"} else 1
    assert s.analyse()["dof"] == 12 - rows
    # measure the contact independently
    D = s.matrices()

    def world(g, M):
        return (M @ np.append(g["p"], 1))[:3], M[:3, :3] @ np.array(g["d"])
    (pa, da), (pb, db) = world(ga, D["a"]), world(gb, D["b"])
    kinds = (ga["type"], gb["type"])
    if "plane" in kinds:
        (pp, dp), (po, do), go = ((pa, da), (pb, db), gb) if ga["type"] == "plane" else ((pb, db), (pa, da), ga)
        assert dp @ (po - pp) == pytest.approx(go["r"], abs=1e-7)
        if go["type"] == "cylinder":
            assert abs(dp @ do) < 1e-8
    elif kinds == ("sphere", "sphere"):
        assert np.linalg.norm(pa - pb) == pytest.approx(ga["r"] + gb["r"], abs=1e-7)
    elif "sphere" in kinds:
        (ps, _), (pc, dc) = ((pa, da), (pb, db)) if ga["type"] == "sphere" else ((pb, db), (pa, da))
        w = ps - pc
        assert np.linalg.norm(w - (w @ dc) * dc) == pytest.approx(ga["r"] + gb["r"], abs=1e-7)
    else:
        n = np.cross(da, db)
        w = pa - pb
        # axes that start parallel are held as parallel cylinders (axis to axis); others as skew lines
        par = np.linalg.norm(np.cross(ga["d"], gb["d"])) < 1e-6
        dist = np.linalg.norm(w - (w @ db) * db) if par else abs(w @ n) / np.linalg.norm(n)
        assert dist == pytest.approx(abs(ga["r"] - gb["r"]) if inside else ga["r"] + gb["r"], abs=1e-7)


def test_a_ball_rolls_on_a_plate_under_a_tangent_mate():
    ex = {"id": "t", "kind": "tangent", "a": "ball", "b": None, "ga": _surf("sphere", (0, 0, 5), r=5), "gb": _surf("plane"), "sign": 1.0}
    s = System([{"id": "ball", "center": (0, 0, 5), "radius": 5}], [], extras=[ex])
    assert s.analyse()["dof"] == 5
    s.drag_begin("ball", (0, 0, 5))
    rep = s.drag((30, 10, 0), (0.3, 0.1, 1))                       # an oblique cursor ray: the ball stays on the plate
    assert rep["ok"]
    c = (s.matrices()["ball"] @ [0, 0, 5, 1])[:3]
    assert c[2] == pytest.approx(5.0, abs=1e-8) and np.linalg.norm(c[:2]) > 10


def test_joint_freedom_counts_one_per_hinge_in_a_chain():
    bodies, mates = chain(8)
    s = System(bodies, mates)
    assert s.solve()["ok"]
    an = s.analyse(order=[f"b{i}" for i in range(1, 8)])
    assert an["dof"] == 7 and set(an["joints"].values()) == {1} and sum(an["joints"].values()) == an["dof"]
    assert an["bodies"]["b7"] >= 3                                 # the raw motion of the last link is what it was
    # a loose pair joined by a hinge: the first counts six, the second its hinge
    s = System([{"id": "p", "center": (0, 0, 0), "radius": 5}, {"id": "q", "center": (9, 0, 0), "radius": 5}, {"id": "loose", "radius": 3}],
               [{"id": "h", "type": "revolute", "a": "q", "b": "p", "fa": frame(), "fb": frame()}])
    an = s.analyse()
    assert an["joints"] == {"p": 6, "q": 1, "loose": 6} and an["dof"] == 13


def test_width_rows_are_planar():
    from anvil.assembly.solver import MATE_ROWS
    assert MATE_ROWS["width"] == MATE_ROWS["planar"]


# =========================================================================== through the server
def inst_of(st, iid):
    return next(i for i in st["assembly"]["instances"] if i["id"] == iid)


def state(c):
    return c.get("/api/state").json()


def test_measure_in_assembly_is_in_world_coordinates(client):
    c = client
    plate_and_pin(c)
    plate, pin, block = op(c, "asm_insert", studio="ps1")["ids"]
    hp, hq, hb = header(c, plate), header(c, pin), header(c, block)
    op(c, "asm_move", id=pin, translate=[-80, 0, 20])                      # the pin now stands 14 mm above the plate, over its middle
    top, pin_bottom = face(hp, type="plane", n=[0, 0, 1]), face(hq, type="plane", n=[0, 0, -1])
    one = live(c, action="measure", items=[{"body": pin, "kind": "face", "index": face(hq, type="cylinder")}])
    assert one["items"][0]["radius"] == pytest.approx(5.0) and one["items"][0]["area"] == pytest.approx(math.pi * 10 * 30, rel=1e-9)
    two = live(c, action="measure", items=[{"body": plate, "kind": "face", "index": top}, {"body": pin, "kind": "face", "index": pin_bottom}])
    assert two["distance"] == pytest.approx(14.0, abs=1e-9) and two["angle"] == pytest.approx(0.0, abs=1e-9)
    # turn the block a quarter turn about X: its top face is now square to the plate's
    R = np.eye(4)
    R[:3, :3] = Rotation.from_rotvec([math.pi / 2, 0, 0]).as_matrix()
    op(c, "asm_move", id=block, matrix=R.reshape(-1).tolist())
    two = live(c, action="measure", items=[{"body": plate, "kind": "face", "index": top}, {"body": block, "kind": "face", "index": face(hb, type="plane", n=[0, 0, 1])}])
    assert two["angle"] == pytest.approx(90.0, abs=1e-9)
    v = next(i for i, p in enumerate(_vertices(c, pin)) if np.allclose(p, [85, 0, 30]))
    pt = live(c, action="measure", items=[{"body": pin, "kind": "vertex", "index": v}])
    assert np.allclose(pt["items"][0]["point"], [5, 0, 50], atol=1e-9)        # where that vertex is in the assembly
    whole = live(c, action="measure", items=[{"body": pin, "kind": "body"}])
    assert whole["items"][0]["volume"] == pytest.approx(math.pi * 25 * 30, rel=1e-6) and np.allclose(whole["items"][0]["com"], [0, 0, 35], atol=1e-6)
    circ = live(c, action="measure", items=[{"body": plate, "kind": "edge", "index": edge(hp, type="circle", c=[15, 0, 6])},
                                            {"body": pin, "kind": "edge", "index": edge(hq, type="circle", c=[80, 0, 30])}])
    assert circ["center_distance"] == pytest.approx(math.hypot(15, 44), abs=1e-9)


def test_instances_keep_their_configuration(client):
    c = client
    assert c.post("/api/file", json={"action": "new", "name": "cfg", "save": False}).status_code == 200
    op(c, "set_variable", name="len", expr="30 mm")
    bar = op(c, "add_feature", type="primitive", params={"shape": "box", "x": "#len", "y": "10 mm", "z": "5 mm", "op": "new"})["id"]
    op(c, "add_feature", type="primitive", params={"shape": "box", "x": "100 mm", "y": "40 mm", "z": "4 mm", "pz": "-20 mm", "op": "new"})
    op(c, "config_add_col", kind="variable", name="len")
    long = op(c, "config_add", name="Long")["id"]
    op(c, "config_set", id=long, key="variable:len", value="80 mm")
    op(c, "config_activate", id="default")
    op(c, "add_tab", type="assembly")
    src = live(c, action="sources")
    assert [r["name"] for r in src["studios"][0]["configs"]] == ["Default", "Long"] and src["studios"][0]["active"] == "default"
    body = src["studios"][0]["parts"][0]["body"]
    base = op(c, "asm_insert", parts=[{"tab": "ps1", "body": src["studios"][0]["parts"][1]["body"]}], fixed=True)["id"]
    a = op(c, "asm_insert", parts=[{"tab": "ps1", "body": body}])["id"]                       # the configuration showing: Default
    r = op(c, "asm_insert", parts=[{"tab": "ps1", "body": body, "config": "Long"}], at=[0, 30, 20])
    b, st = r["id"], r["state"]
    assert inst_of(st, a)["name"] == "Part 1 <1>" and "config_name" not in inst_of(st, a)
    assert inst_of(st, b)["name"] == "Part 1 <2>" and inst_of(st, b)["config_name"] == "Long" and inst_of(st, b)["source"]["config"] == long
    ha, hb_, hbase = header(c, a), header(c, b), header(c, base)
    assert ha["bbox"][1][0] - ha["bbox"][0][0] == pytest.approx(30) and hb_["bbox"][1][0] - hb_["bbox"][0][0] == pytest.approx(80)
    revs = {x["id"]: x["rev"] for x in st["bodies"]}
    assert revs[a] != revs[b]
    # mate both on the base plate, by their end faces (a face the configuration moves)
    top = face(hbase, type="plane", n=[0, 0, 1])
    ma = op(c, "asm_add_mate", type="fastened", flip=True, a={"inst": a, "face": face(ha, type="plane", n=[1, 0, 0])}, b={"inst": base, "face": top})["id"]
    mb = op(c, "asm_add_mate", type="planar", flip=True, a={"inst": b, "face": face(hb_, type="plane", n=[1, 0, 0])}, b={"inst": base, "face": top})["id"]
    st = state(c)
    assert mate_of(st, ma)["status"] == "ok" and mate_of(st, mb)["status"] == "ok"
    assert (T(st, a) @ [15, 0, 2.5, 1])[2] == pytest.approx(-16.0, abs=1e-7)                  # standing on its end face on the plate
    assert (T(st, b) @ [40, 0, 2.5, 1])[2] == pytest.approx(-16.0, abs=1e-7)
    # switch the short one to Long: same instance, new geometry, its mate finds the end face again
    st = op(c, "asm_update_instance", id=a, config="Long")["state"]
    assert inst_of(st, a)["config_name"] == "Long" and inst_of(st, a)["name"] == "Part 1 <1>"            # the same instance, the same name
    assert {x["id"]: x["rev"] for x in st["bodies"]}[a] == {x["id"]: x["rev"] for x in st["bodies"]}[b]     # one mesh for both now
    assert mate_of(st, ma)["status"] == "ok" and mate_of(st, mb)["status"] == "ok"
    assert (T(st, a) @ [40, 0, 2.5, 1])[2] == pytest.approx(-16.0, abs=1e-7)                  # the far end face of the long bar
    st = op(c, "asm_update_instance", id=a, config="Default")["state"]
    assert "config_name" not in inst_of(st, a) and (T(st, a) @ [15, 0, 2.5, 1])[2] == pytest.approx(-16.0, abs=1e-7)
    # the Part Studio showing another configuration does not change the instances
    op(c, "activate_tab", id="ps1")
    op(c, "config_activate", id=long)
    st = op(c, "activate_tab", id="asm1")["state"]
    assert {x["id"]: x["rev"] for x in st["bodies"]}[a] != {x["id"]: x["rev"] for x in st["bodies"]}[b]
    # the bill of materials has one row per configuration
    rows = live(c, action="bom")["rows"]
    assert [(r["name"], r["config"], r["quantity"]) for r in rows] == [("Part 2", None, 1), ("Part 1", None, 1), ("Part 1", "Long", 1)]
    assert c.post("/api/op", json={"op": "asm_update_instance", "args": {"id": a, "config": "nope"}}).status_code == 400


def test_explicit_mate_connectors_and_the_origin(client):
    c = client
    plate_and_pin(c)
    plate, pin, block = op(c, "asm_insert", studio="ps1")["ids"]
    hp, hq, hb = header(c, plate), header(c, pin), header(c, block)
    # the plate goes on the assembly origin by a mate, not by Fix: its bottom face on the Top plane
    m0 = op(c, "asm_add_mate", type="fastened", a={"inst": plate, "face": face(hp, type="plane", n=[0, 0, -1])}, b="top", flip=True)
    st = m0["state"]
    assert mate_of(st, m0["id"])["status"] == "ok" and inst_of(st, plate)["dof"] == 0 and not inst_of(st, plate)["fixed"]
    bottom_c = hp["faces"][face(hp, type="plane", n=[0, 0, -1])]["c"]                          # (the hole shifts the centroid a little)
    assert np.allclose(T(st, plate) @ [*bottom_c, 1], [0, 0, 0, 1], atol=1e-5) and np.allclose(T(st, plate)[:3, :3], np.eye(3), atol=1e-9)
    st = op(c, "asm_update_mate", id=m0["id"], offset={"x": f"{float(-T(st, plate)[0, 3])!r} mm"})["state"]      # put the plate's own origin on the assembly's
    assert np.allclose(T(st, plate), np.eye(4), atol=1e-9)
    # a connector on the rim of the hole, lifted 4 mm and turned over
    r = op(c, "asm_add_connector", conn={"inst": plate, "face": face(hp, type="plane", n=[0, 0, 1]), "at": "edge", "edge": edge(hp, type="circle", c=[15, 0, 6])},
           move={"z": "4 mm"}, name="Hole")
    cid, st = r["id"], r["state"]
    cc = st["assembly"]["connectors"][0]
    F = np.array(cc["frame"]).reshape(4, 4)
    assert cc["name"] == "Hole" and cc["inst"] == plate and np.allclose(F[:3, 3], [15, 0, 10]) and np.allclose(F[:3, 2], [0, 0, 1])
    rev = op(c, "asm_add_mate", type="revolute", a={"inst": pin, "face": face(hq, type="plane", n=[0, 0, -1])}, b=cid)
    st = rev["state"]
    assert mate_of(st, rev["id"])["status"] == "ok" and mate_of(st, rev["id"])["b"]["ref"] == cid
    assert np.allclose(T(st, pin) @ [80, 0, 0, 1], [15, 0, 10, 1], atol=1e-7)                  # the pin's bottom centre on the connector
    # moving the connector moves what is mated to it; flipping it turns the pin over
    st = op(c, "asm_update_connector", id=cid, move={"z": "1 mm", "x": "2 mm"})["state"]
    assert np.allclose(T(st, pin) @ [80, 0, 0, 1], [17, 0, 7, 1], atol=1e-7)
    st = op(c, "asm_update_connector", id=cid, flip=True, move={})["state"]
    assert np.allclose(T(st, pin) @ [80, 0, 0, 1], [15, 0, 6, 1], atol=1e-7)
    z_pin = T(st, pin)[:3, :3] @ [0, 0, 1]
    st = op(c, "asm_update_connector", id=cid, flip=False, hidden=True)["state"]
    assert np.allclose(T(st, pin)[:3, :3] @ [0, 0, 1], -z_pin, atol=1e-9) and st["assembly"]["connectors"][0]["hidden"]
    # a connector on the origin, used by two mates
    o = op(c, "asm_add_connector", conn="front", move={"y": "25 mm"})["id"]
    mb = op(c, "asm_add_mate", type="planar", a={"inst": block, "face": face(hb, type="plane", n=[0, 1, 0])}, b=o)
    st = mb["state"]
    Fo = np.array(next(x for x in st["assembly"]["connectors"] if x["id"] == o)["frame"]).reshape(4, 4)
    assert np.allclose(Fo[:3, 2], [0, -1, 0]) and np.allclose(Fo[:3, 3], [0, 0, 25])           # front: Z = -Y; moved along its own Y (world Z)
    assert mate_of(st, mb["id"])["status"] == "ok" and inst_of(st, block)["dof"] == 3
    # deleting a connector leaves the mates where they are
    before = T(st, pin)
    st = op(c, "asm_delete", ids=[cid])["state"]
    assert [x["id"] for x in st["assembly"]["connectors"]] == [o]
    assert mate_of(st, rev["id"])["status"] == "ok" and mate_of(st, rev["id"])["b"]["ref"] is None and np.allclose(T(st, pin), before, atol=1e-9)
    # deleting the instance a connector sits on takes the connector and its mates along
    c2 = op(c, "asm_add_connector", conn={"inst": pin, "face": face(hq, type="cylinder")})["id"]
    op(c, "asm_add_mate", type="cylindrical", a={"inst": block, "face": face(hb, type="plane", n=[0, 0, 1])}, b=c2)
    st = op(c, "asm_delete", ids=[pin])["state"]
    assert [x["id"] for x in st["assembly"]["connectors"]] == [o] and [m["id"] for m in st["assembly"]["mates"]] == [m0["id"], mb["id"]]
    st = op(c, "undo")["state"]
    assert len(st["assembly"]["connectors"]) == 2 and len(st["assembly"]["mates"]) == 4


def gears(c):
    """Part Studio: a base 120 x 60 x 5 with two pegs' positions, and two discs (r 20 at x = -30, r 10 at x = 0) lying on it;
    the assembly has the base fixed and each disc on a revolute about Z at its own place.  Returns ids."""
    assert c.post("/api/file", json={"action": "new", "name": "gears", "save": False}).status_code == 200
    op(c, "add_feature", type="primitive", params={"shape": "box", "x": "120 mm", "y": "60 mm", "z": "5 mm", "pz": "-5 mm", "op": "new"})
    op(c, "add_feature", type="primitive", params={"shape": "cylinder", "dia": "40 mm", "height": "6 mm", "px": "-30 mm", "op": "new"})
    op(c, "add_feature", type="primitive", params={"shape": "cylinder", "dia": "20 mm", "height": "6 mm", "px": "0 mm", "op": "new"})
    op(c, "add_feature", type="primitive", params={"shape": "box", "x": "60 mm", "y": "8 mm", "z": "6 mm", "px": "20 mm", "py": "-14 mm", "op": "new"})
    op(c, "add_tab", type="assembly")
    base, big, small, rack = op(c, "asm_insert", studio="ps1")["ids"]
    op(c, "asm_update_instance", id=base, fixed=True)
    hb, h1, h2, hr = header(c, base), header(c, big), header(c, small), header(c, rack)
    top = face(hb, type="plane", n=[0, 0, 1])
    m1 = op(c, "asm_add_mate", type="revolute", a={"inst": big, "face": face(h1, type="cylinder")}, b={"inst": base, "origin": [-30, 0, 3], "axis": [0, 0, 1]})["id"]
    m2 = op(c, "asm_add_mate", type="revolute", a={"inst": small, "face": face(h2, type="cylinder")}, b={"inst": base, "origin": [0, 0, 3], "axis": [0, 0, 1]})["id"]
    ms = op(c, "asm_add_mate", type="slider", a={"inst": rack, "face": face(hr, type="plane", n=[1, 0, 0])}, b={"inst": base, "origin": [50, -14, 3], "axis": [1, 0, 0]})["id"]
    return {"base": base, "big": big, "small": small, "rack": rack, "m1": m1, "m2": m2, "ms": ms, "top": top}


def test_relations_through_the_document(client):
    c = client
    g = gears(c)
    st = state(c)
    assert st["assembly"]["dof"] == 3 and all(mate_of(st, g[k])["status"] == "ok" for k in ("m1", "m2", "ms"))
    # gear: the small disc turns twice as fast, the other way
    r = op(c, "asm_add_relation", type="gear", mates=[g["m1"], g["m2"]], ratio="40/20", reverse=True)
    gear, st = r["id"], r["state"]
    assert mate_of(st, gear)["kind"] == "relation" and mate_of(st, gear)["status"] == "ok" and st["assembly"]["dof"] == 2
    assert {i["id"]: i["dof"] for i in st["assembly"]["instances"]} == {g["base"]: 0, g["big"]: 1, g["small"]: 0, g["rack"]: 1}
    st = op(c, "asm_set_value", id=g["m1"], value="90 deg")["state"]
    assert mate_of(st, g["m1"])["value"] == pytest.approx(90.0, abs=1e-6) and mate_of(st, g["m2"])["value"] == pytest.approx(-180.0, abs=1e-6)
    st = op(c, "asm_set_value", id=g["m1"], value="450 deg")["state"]                         # one turn further: the angles count on
    assert mate_of(st, g["m1"])["value"] == pytest.approx(450.0, abs=1e-6) and mate_of(st, g["m2"])["value"] == pytest.approx(-900.0, abs=1e-6)
    assert mate_of(st, g["m1"])["turns"] == pytest.approx(1.25) and state(c)["assembly"]["mates"][0]["value"] == pytest.approx(450.0, abs=1e-6)
    # rack and pinion on the small disc: 2 pi r of travel per turn
    rp = op(c, "asm_add_relation", type="rack_pinion", mates=[g["ms"], g["m2"]], travel=f"{2 * math.pi * 10} mm")
    st = rp["state"]
    assert st["assembly"]["dof"] == 1 and mate_of(st, rp["id"])["status"] == "ok"
    x0 = mate_of(st, g["ms"])["value"]
    st = op(c, "asm_set_value", id=g["m1"], value="495 deg")["state"]                         # big +45 -> small -90 -> rack a quarter of 2 pi r back
    assert mate_of(st, g["ms"])["value"] - x0 == pytest.approx(-2 * math.pi * 10 / 4, abs=1e-6)
    # dragging the rack turns both discs and every mate holds
    grab = (T(st, g["rack"]) @ [20, -14, 3, 1])[:3]
    assert live(c, action="drag_start", inst=g["rack"], point=grab.tolist())["movable"]
    d = live(c, action="drag", origin=[grab[0] + 10, grab[1], 100], dir=[0, 0, -1])
    assert d["ok"] and d["values"][g["ms"]] - mate_of(st, g["ms"])["value"] == pytest.approx(10.0, abs=1e-4)
    assert d["values"][g["m2"]] - mate_of(st, g["m2"])["value"] == pytest.approx(math.degrees(10 / 10), abs=1e-3)
    assert d["values"][g["m1"]] - mate_of(st, g["m1"])["value"] == pytest.approx(-math.degrees(10 / 10) / 2, abs=1e-3)
    live(c, action="drag_cancel")
    # editing a relation, and what happens when its mate goes
    st = op(c, "asm_update_mate", id=gear, ratio="3")["state"]
    assert mate_of(st, gear)["ratio"] == "3" and mate_of(st, gear)["status"] == "ok"
    assert c.post("/api/op", json={"op": "asm_add_relation", "args": {"type": "gear", "mates": [g["m1"], g["ms"]]}}).status_code == 400
    st = op(c, "asm_delete", ids=[g["m2"]])["state"]
    assert [m["id"] for m in st["assembly"]["mates"]] == [g["m1"], g["ms"]]                  # both relations went with it
    # linear: the rack and a second slider
    lin = op(c, "asm_add_mate", type="slider", a={"inst": g["small"], "face": face(header(c, g["small"]), type="cylinder")},
             b={"inst": g["base"], "origin": [0, 0, 3], "axis": [0, 0, 1]})["id"]
    rel = op(c, "asm_add_relation", type="linear", mates=[g["ms"], lin], ratio=0.5)
    assert rel["state"]["assembly"]["dof"] == 2
    z0 = mate_of(rel["state"], lin)["value"]
    st = op(c, "asm_set_value", id=g["ms"], value="-20 mm")["state"]
    assert mate_of(st, lin)["value"] - z0 == pytest.approx(0.5 * (-20 - mate_of(rel["state"], g["ms"])["value"]), abs=1e-6)


def test_screw_limits_on_both_values_and_turn_counting(client):
    c = client
    plate_and_pin(c)
    plate, pin, block = op(c, "asm_insert", studio="ps1")["ids"]
    op(c, "asm_update_instance", id=plate, fixed=True)
    hp, hq = header(c, plate), header(c, pin)
    cyl = op(c, "asm_add_mate", type="cylindrical", a={"inst": pin, "face": face(hq, type="cylinder")}, b={"inst": plate, "face": face(hp, type="cylinder")})
    cid, st = cyl["id"], cyl["state"]
    assert mate_of(st, cid)["free"] == ["z", "rz"] and set(mate_of(st, cid)["values"]) == {"z", "rz"} and inst_of(st, pin)["dof"] == 2
    # the second value can be set and limited too
    st = op(c, "asm_set_value", id=cid, value="700 deg", component="rz")["state"]
    assert mate_of(st, cid)["values"]["rz"] == pytest.approx(700.0, abs=1e-6)
    st = op(c, "asm_update_mate", id=cid, limits={"min": "-2 mm", "max": "8 mm", "rz": {"min": "-360 deg", "max": "540 deg"}})["state"]
    assert mate_of(st, cid)["status"] == "ok"
    st = op(c, "asm_set_value", id=cid, value="500 deg", component="rz")["state"]
    assert mate_of(st, cid)["values"]["rz"] == pytest.approx(500.0, abs=1e-6)
    d = live(c, action="drive", mate=cid, value=600.0, component="rz", reset=True)             # past the limit: stops at 540
    assert not d["ok"] and d["values"]["_all"][cid]["rz"] == pytest.approx(540.0, abs=1e-6)
    d = live(c, action="drive", mate=cid, value=30.0, reset=True)                              # travel: stops at 8 mm
    assert not d["ok"] and d["values"][cid] == pytest.approx(8.0, abs=1e-7)
    # screw: 1.5 mm per turn
    st = op(c, "asm_update_mate", id=cid, limits={})["state"]
    sc = op(c, "asm_add_relation", type="screw", mates=[cid], pitch="1.5 mm")
    st = sc["state"]
    assert inst_of(st, pin)["dof"] == 1 and mate_of(st, sc["id"])["status"] == "ok"
    z0, a0 = mate_of(st, cid)["values"]["z"], mate_of(st, cid)["values"]["rz"]
    st = op(c, "asm_set_value", id=cid, value=f"{a0 + 720} deg", component="rz")["state"]
    assert mate_of(st, cid)["values"]["z"] - z0 == pytest.approx(3.0, abs=1e-6)
    st = op(c, "asm_set_value", id=cid, value=f"{z0} mm")["state"]                              # back down: it unscrews two turns
    assert mate_of(st, cid)["values"]["rz"] == pytest.approx(a0, abs=1e-5)


def test_tangent_and_width_mates_through_the_document(client):
    c = client
    plate_and_pin(c)
    plate, pin, block = op(c, "asm_insert", studio="ps1")["ids"]
    op(c, "asm_update_instance", id=plate, fixed=True)
    hp, hq, hb = header(c, plate), header(c, pin), header(c, block)
    top = face(hp, type="plane", n=[0, 0, 1])
    # the standing pin laid on the plate: its cylinder tangent to the top face
    t = op(c, "asm_add_mate", type="tangent", a={"inst": pin, "face": face(hq, type="cylinder")}, b={"inst": plate, "face": top})
    st, tid = t["state"], t["id"]
    m = mate_of(st, tid)
    assert m["status"] == "ok" and m["name"] == "Tangent 1" and inst_of(st, pin)["dof"] == 4
    Tp = T(st, pin)
    axis, mid = Tp[:3, :3] @ [0, 0, 1], (Tp @ [80, 0, 15, 1])[:3]
    assert abs(axis[2]) < 1e-8 and mid[2] == pytest.approx(6 + 5, abs=1e-7)                   # lying flat, one radius above the face
    # dragged, it rolls / slides on the face and stays in contact
    assert live(c, action="drag_start", inst=pin, point=mid.tolist())["movable"]
    d = live(c, action="drag", origin=[mid[0] - 30, mid[1] + 12, 100], dir=[0, 0, -1])
    Tl = np.array(d["T"][pin]).reshape(4, 4)
    assert d["ok"] and (Tl @ [80, 0, 15, 1])[2] == pytest.approx(11.0, abs=1e-7) and abs((Tl[:3, :3] @ [0, 0, 1])[2]) < 1e-8
    live(c, action="drag_cancel")
    st = op(c, "asm_update_mate", id=tid, flip=True)["state"]                                   # the other side of the face
    assert (T(st, pin) @ [80, 0, 15, 1])[2] == pytest.approx(6 - 5, abs=1e-7)
    assert c.post("/api/op", json={"op": "asm_add_mate", "args": {"type": "tangent", "a": {"inst": block, "face": face(hb, type="plane", n=[0, 0, 1])},
                                                                 "b": {"inst": plate, "face": top}}}).json()["state"]["assembly"]["mates"][-1]["status"] == "error"
    op(c, "undo")
    # width: the 20 mm block centred between the plate's long sides (y = -20 and y = +20)
    w = op(c, "asm_add_mate", type="width",
           a={"inst": block, "face": face(hb, type="plane", n=[1, 0, 0]), "face2": face(hb, type="plane", n=[-1, 0, 0])},
           b={"inst": plate, "face": face(hp, type="plane", n=[0, 1, 0]), "face2": face(hp, type="plane", n=[0, -1, 0])})
    st = w["state"]
    assert mate_of(st, w["id"])["status"] == "ok" and inst_of(st, block)["dof"] == 3
    Tb = T(st, block)
    assert (Tb @ [0, 60, 6, 1])[1] == pytest.approx(0.0, abs=1e-7)                             # the block's middle is on the plate's mid-plane
    assert abs((Tb[:3, :3] @ [1, 0, 0])[1]) == pytest.approx(1.0, abs=1e-9)                    # its side faces parallel to the plate's
    assert c.post("/api/op", json={"op": "asm_add_mate", "args": {"type": "width", "a": {"inst": block, "face": face(hb, type="plane", n=[1, 0, 0]),
                  "face2": face(hb, type="plane", n=[0, 1, 0])}, "b": {"inst": plate, "face": top, "face2": top}}}).status_code == 400


def sub_assembly_doc(c):
    """asm1 = plate (fixed) + pin on a revolute in its hole.  asm2 = two of asm1 and the block."""
    plate_and_pin(c)
    plate, pin = op(c, "asm_insert", studio="ps1", bodies=["f1", "f3"])["ids"]
    op(c, "asm_update_instance", id=plate, fixed=True)
    hp, hq = header(c, plate), header(c, pin)
    rev = op(c, "asm_add_mate", type="revolute", a={"inst": pin, "face": face(hq, type="cylinder")}, b={"inst": plate, "face": face(hp, type="cylinder")})["id"]
    st = op(c, "add_tab", type="assembly")["state"]
    assert st["active"] == "asm2"
    return plate, pin, rev


def test_sub_assemblies_rigid_flexible_cycles_and_rollup(client):
    c = client
    plate, pin, rev = sub_assembly_doc(c)
    src = live(c, action="sources")
    assert src["assemblies"] == [{"tab": "asm1", "name": "Assembly 1", "count": 2, "ok": True, "why": ""}]
    r = op(c, "asm_insert", assemblies=["asm1"])
    s1, st = r["id"], r["state"]
    s2 = op(c, "asm_insert", parts=[{"asm": "asm1"}], at=[0, 100, 3])["id"]
    block = op(c, "asm_insert", parts=[{"tab": "ps1", "body": "f4"}])["id"]
    st = state(c)
    A = st["assembly"]
    assert [i["name"] for i in A["instances"]] == ["Assembly 1 <1>", "Assembly 1 <2>", "Part 3 <1>"] and A["instances"][0]["kind"] == "assembly"
    assert [k["id"] for k in A["instances"][0]["children"]] == [f"{s1}.{plate}", f"{s1}.{pin}"]
    assert [b["id"] for b in st["bodies"]] == [f"{s1}.{plate}", f"{s1}.{pin}", f"{s2}.{plate}", f"{s2}.{pin}", block]
    assert A["dof"] == 18 and inst_of(st, s1)["dof"] == 6                                      # a rigid sub-assembly is one body
    revs = {b["id"]: b["rev"] for b in st["bodies"]}
    assert revs[f"{s1}.{pin}"] == revs[f"{s2}.{pin}"]                                          # the same mesh
    assert c.get(f"/api/mesh/{s2}.{pin}").status_code == 200
    # the pin of the first copy sits in its hole, the second copy is the same thing 100 mm further
    assert np.allclose(T(st, f"{s1}.{pin}") @ [80, 0, 15, 1], [15, 0, 3, 1], atol=1e-7)
    assert np.allclose(T(st, f"{s2}.{pin}") @ [80, 0, 15, 1], [15, 100, 3, 1], atol=1e-6)
    # dragging a part of a rigid sub-assembly moves the whole sub-assembly
    grab = [15.0, 100.0, 18.0]
    assert live(c, action="drag_start", inst=f"{s2}.{pin}", point=grab)["movable"]
    d = live(c, action="drag", origin=[25, 90, 300], dir=[0, 0, -1])
    Tpl, Tpi = np.array(d["T"][f"{s2}.{plate}"]).reshape(4, 4), np.array(d["T"][f"{s2}.{pin}"]).reshape(4, 4)
    assert np.allclose(Tpl[:3, 3] - T(st, f"{s2}.{plate}")[:3, 3], [10, -10, 0], atol=1e-5)
    assert np.allclose(np.linalg.inv(Tpl) @ Tpi, np.linalg.inv(T(st, f"{s2}.{plate}")) @ T(st, f"{s2}.{pin}"), atol=1e-9)
    live(c, action="drag_cancel")
    # mate the block onto the plate inside the first sub-assembly
    hb, hp = header(c, block), header(c, f"{s1}.{plate}")
    op(c, "asm_update_instance", id=s1, fixed=True)
    mb = op(c, "asm_add_mate", type="fastened", flip=True, a={"inst": block, "face": face(hb, type="plane", n=[0, 0, -1])},
            b={"inst": f"{s1}.{plate}", "face": face(hp, type="plane", n=[0, 0, 1])})
    st = mb["state"]
    assert mate_of(st, mb["id"])["status"] == "ok" and mate_of(st, mb["id"])["b"] == {"inst": s1, "at": "centroid", "leaf": plate, "ref": None}
    assert (T(st, block) @ [0, 60, 0, 1])[2] == pytest.approx(6.0, abs=1e-7)
    # it cannot contain itself, directly or through another assembly
    assert "contain itself" in c.post("/api/op", json={"op": "asm_insert", "args": {"assemblies": ["asm2"]}}).json()["detail"]
    r = c.post("/api/op", json={"op": "asm_insert", "args": {"assemblies": ["asm2"], "tab": "asm1"}})
    assert r.status_code == 400 and "contain itself" in r.json()["detail"]
    assert live(c, action="sources", tab="asm1")["assemblies"][0]["why"] == "contains this assembly"
    # flexible: the hinge inside the second copy works in this assembly, the first copy stays as it is
    st = op(c, "asm_update_instance", id=s2, flexible=True)["state"]
    assert inst_of(st, s2)["flexible"] and st["assembly"]["dof"] == 6 + 1
    kids = {k["id"]: k for k in inst_of(st, s2)["children"]}
    assert kids[f"{s2}.{pin}"]["dof"] == 1 and inst_of(st, s2)["dof"] == 6
    st = op(c, "asm_update_instance", id=s2, fixed=True)["state"]                              # its plate (fixed in asm1) holds still now
    assert st["assembly"]["dof"] == 1 and inst_of(st, s2)["dof"] == 0
    p0 = T(st, f"{s2}.{pin}")
    grab = (p0 @ [84, 0, 30, 1])[:3]                                                           # a point 4 mm off the pin's axis
    assert live(c, action="drag_start", inst=f"{s2}.{plate}", point=grab.tolist())["reason"] == "fixed"
    assert live(c, action="drag_start", inst=f"{s2}.{pin}", point=grab.tolist())["movable"]
    d = live(c, action="drag", origin=[grab[0] - 4, grab[1] + 4, 300], dir=[0, 0, -1])
    assert set(d["T"]) == {f"{s2}.{pin}"}                                                      # the pin turns in its hole, nothing else moves
    Tn = np.array(d["T"][f"{s2}.{pin}"]).reshape(4, 4)
    assert np.allclose((Tn @ [84, 0, 30, 1])[:3], [grab[0] - 4, grab[1] + 4, grab[2]], atol=1e-4)
    st = op(c, "asm_drag_commit")["state"]
    assert np.allclose(T(st, f"{s2}.{pin}"), Tn, atol=1e-8) and np.allclose(T(st, f"{s1}.{pin}") @ [80, 0, 15, 1], [15, 0, 3, 1], atol=1e-7)
    # ... and nothing changed in the sub-assembly's own tab
    st1 = op(c, "activate_tab", id="asm1")["state"]
    assert np.allclose(T(st1, pin) @ [80, 0, 15, 1], [15, 0, 3, 1], atol=1e-7) and np.allclose(T(st1, pin)[:3, :3], np.eye(3), atol=1e-9)
    st = op(c, "activate_tab", id="asm2")["state"]
    assert np.allclose(T(st, f"{s2}.{pin}"), Tn, atol=1e-8)
    # editing the sub-assembly shows in the assemblies that use it
    op(c, "asm_set_value", id=rev, value="90 deg", tab="asm1")
    st = state(c)
    assert np.allclose(T(st, f"{s1}.{pin}")[:3, :3] @ [1, 0, 0], [0, 1, 0], atol=1e-7)
    # bill of materials and mass roll up
    b = live(c, action="bom")
    assert [(r["name"], r["quantity"]) for r in b["rows"]] == [("Part 1", 2), ("Part 2", 2), ("Part 3", 1)] and b["parts"] == 5
    top = live(c, action="bom", flat=False)
    assert [(r["name"], r["quantity"], r["kind"]) for r in top["rows"]] == [("Assembly 1", 2, "assembly"), ("Part 3", 1, "part")]
    m = live(c, action="mass")
    v_plate, v_pin, v_block = 60 * 40 * 6 - math.pi * 25 * 6, math.pi * 25 * 30, 20 * 20 * 12
    assert m["volume_mm3"] == pytest.approx(2 * (v_plate + v_pin) + v_block, rel=1e-6) and len(m["instances"]) == 5
    # deleting the sub-assembly's tab flags the instances
    op(c, "delete_tab", id="asm1")
    st = state(c)
    assert inst_of(st, s1)["missing"] and st["bodies"] == [b_ for b_ in st["bodies"] if b_["id"] == block]


def test_patterns_follow_their_seed(client):
    c = client
    plate_and_pin(c)
    plate, pin, block = op(c, "asm_insert", studio="ps1")["ids"]
    op(c, "asm_update_instance", id=plate, fixed=True)
    r = op(c, "asm_pattern", type="linear", instances=[pin], dir="y", spacing="12 mm", count=4)
    pid, st = r["id"], r["state"]
    pat = mate_of(st, pid)
    assert pat["kind"] == "pattern" and pat["name"] == "Linear pattern 1" and len(pat["copies"]) == 3 and len(st["bodies"]) == 6
    names = [inst_of(st, i)["name"] for i in pat["copies"]]
    assert names == ["Part 2 <2>", "Part 2 <3>", "Part 2 <4>"]
    for k, i in enumerate(pat["copies"], 1):
        assert np.allclose(T(st, i)[:3, 3], [0, 12 * k, 0], atol=1e-9) and inst_of(st, i)["pattern"] == pid
    assert st["assembly"]["dof"] == 6 + 6                                                     # the copies are not free on their own
    # move the seed: the copies come along; change the count and the spacing
    st = op(c, "asm_move", id=pin, translate=[5, 0, 2])["state"]
    assert np.allclose(T(st, pat["copies"][2])[:3, 3], [5, 36, 2], atol=1e-9)
    st = op(c, "asm_update_mate", id=pid, count=2, spacing="1 in", dir2="x", count2=3, spacing2="20 mm")["state"]
    cps = mate_of(st, pid)["copies"]
    assert len(cps) == 5 and pat["copies"][0] in cps                                          # the first copy kept its id
    got = sorted(tuple(np.round(T(st, i)[:3, 3] - [5, 0, 2], 6)) for i in cps)
    assert got == sorted([(0, 25.4, 0), (20, 0, 0), (20, 25.4, 0), (40, 0, 0), (40, 25.4, 0)])
    # dragging a copy drags the seed
    grab = (T(st, cps[0]) @ [80, 0, 15, 1])[:3]
    assert live(c, action="drag_start", inst=cps[0], point=grab.tolist())["movable"]
    d = live(c, action="drag", origin=[grab[0] + 3, grab[1], 300], dir=[0, 0, -1])
    assert set(d["T"]) == {pin, *cps}
    live(c, action="drag_cancel")
    # a deleted copy is skipped; deleting the pattern removes the rest
    st = op(c, "asm_delete", ids=[cps[1]])["state"]
    assert len(mate_of(st, pid)["copies"]) == 4 and len(st["bodies"]) == 3 + 4
    st = op(c, "asm_delete", ids=[pid])["state"]
    assert len(st["bodies"]) == 3 and st["assembly"]["mates"] == []
    # circular: six blocks about the pin's axis (the axis moves with the pin)
    hq = header(c, pin)
    r = op(c, "asm_pattern", type="circular", instances=[block], axis={"inst": pin, "face": face(hq, type="cylinder")}, count=6)
    st, cid = r["state"], r["id"]
    cps = mate_of(st, cid)["copies"]
    assert len(cps) == 5
    centre = (T(st, pin) @ [80, 0, 0, 1])[:3]
    c0 = (T(st, block) @ [0, 60, 6, 1])[:3] - centre
    for k, i in enumerate(cps, 1):
        want = Rotation.from_rotvec([0, 0, k * math.pi / 3]).apply(c0) + centre
        assert np.allclose((T(st, i) @ [0, 60, 6, 1])[:3], want, atol=1e-7)
    st = op(c, "asm_update_mate", id=cid, angle="90 deg", count=3)["state"]                   # an open pattern: 0, 45, 90
    cps = mate_of(st, cid)["copies"]
    assert np.allclose((T(st, cps[1]) @ [0, 60, 6, 1])[:3], Rotation.from_rotvec([0, 0, math.pi / 2]).apply(c0) + centre, atol=1e-7)
    st = op(c, "asm_delete", ids=[block])["state"]                                           # the seed goes: so does the pattern
    assert st["assembly"]["mates"] == [] and len(st["bodies"]) == 2


def four_hole_plate(c):
    assert c.post("/api/file", json={"action": "new", "name": "screws", "save": False}).status_code == 200
    op(c, "add_feature", type="primitive", params={"shape": "box", "x": "60 mm", "y": "40 mm", "z": "6 mm", "op": "new"})
    for x, y in ((-20, -10), (20, -10), (20, 10), (-20, 10)):
        op(c, "add_feature", type="primitive", params={"shape": "cylinder", "dia": "4 mm", "height": "6 mm", "px": f"{x} mm", "py": f"{y} mm", "op": "remove"})
    op(c, "add_feature", type="primitive", params={"shape": "cylinder", "dia": "8 mm", "height": "3 mm", "px": "100 mm", "pz": "0 mm", "op": "new"})          # a screw: head ...
    op(c, "add_feature", type="primitive", params={"shape": "cylinder", "dia": "4 mm", "height": "10 mm", "px": "100 mm", "pz": "-10 mm", "op": "add"})     # ... and shank
    op(c, "add_tab", type="assembly")
    plate, screw = op(c, "asm_insert", studio="ps1")["ids"]
    op(c, "asm_update_instance", id=plate, fixed=True)
    return plate, screw


def test_replicate_puts_a_screw_in_every_hole(client):
    c = client
    plate, screw = four_hole_plate(c)
    hp, hs = header(c, plate), header(c, screw)
    under_head = next(i for i, e in enumerate(hs["edges"]) if e["type"] == "circle" and abs(e["r"] - 2) < 1e-9 and np.allclose(e["center"], [100, 0, 0]))
    m = op(c, "asm_add_mate", type="revolute", flip=True, a={"inst": screw, "at": "edge", "edge": under_head, "face": face(hs, type="plane", n=[0, 0, -1], c=None) if False else None} if False else
           {"inst": screw, "at": "edge", "edge": under_head},
           b={"inst": plate, "face": face(hp, type="plane", n=[0, 0, 1]), "at": "edge", "edge": edge(hp, type="circle", c=[-20, -10, 6])})
    st = m["state"]
    assert mate_of(st, m["id"])["status"] == "ok"
    Ts = T(st, screw)
    if (Ts[:3, :3] @ [0, 0, 1])[2] < 0:                                                        # head up
        st = op(c, "asm_update_mate", id=m["id"], flip=not mate_of(st, m["id"])["flip"])["state"]
        Ts = T(st, screw)
    assert np.allclose(Ts @ [100, 0, 0, 1], [-20, -10, 6, 1], atol=1e-7) and (Ts[:3, :3] @ [0, 0, 1])[2] == pytest.approx(1.0)
    r = op(c, "asm_replicate", instance=screw)
    st = r["state"]
    assert len(r["ids"]) == 3 and len(r["mates"]) == 3
    screws = [screw, *r["ids"]]
    spots = sorted(tuple(np.round((T(st, i) @ [100, 0, 0, 1])[:3], 6)) for i in screws)
    assert spots == sorted([(-20, -10, 6), (20, -10, 6), (20, 10, 6), (-20, 10, 6)])           # one under-head centre on every hole
    for i in screws:
        assert (T(st, i)[:3, :3] @ [0, 0, 1])[2] == pytest.approx(1.0) and inst_of(st, i)["dof"] == 1
    assert [x["status"] for x in st["assembly"]["mates"]] == ["ok"] * 4 and [x["type"] for x in st["assembly"]["mates"]] == ["revolute"] * 4
    assert live(c, action="interference")["pairs"] == []
    assert len(op(c, "undo")["state"]["bodies"]) == 2                                          # one undo step
    op(c, "redo")
    # nothing left to replicate onto; a mate on a cylinder face replicates by face
    r = c.post("/api/op", json={"op": "asm_replicate", "args": {"instance": screw}})
    assert r.status_code == 400 and "no other place" in r.json()["detail"]
    op(c, "asm_delete", ids=screws[1:])
    st = op(c, "asm_update_mate", id=m["id"], type="cylindrical", b={"inst": plate, "face": next(i for i, f in enumerate(hp["faces"]) if f["type"] == "cylinder" and np.allclose(f["c"][:2], [-20, -10]))},
            a={"inst": screw, "face": next(i for i, f in enumerate(hs["faces"]) if f["type"] == "cylinder" and abs(f["r"] - 2) < 1e-9)})["state"]
    r = op(c, "asm_replicate", instance=screw, scope="part")
    assert len(r["ids"]) == 3 and all(x["status"] == "ok" for x in r["state"]["assembly"]["mates"])
    axes = sorted(tuple(np.round((T(r["state"], i) @ [100, 0, 0, 1])[:2], 6)) for i in [screw, *r["ids"]])
    assert axes == sorted([(-20, -10), (20, -10), (20, 10), (-20, 10)])


def test_many_instances_of_one_part_share_one_mesh(client, monkeypatch):
    c = client
    plate, screw = four_hole_plate(c)
    from anvil import kernel, server
    calls = []
    real = kernel.tessellate
    monkeypatch.setattr(kernel, "tessellate", lambda *a, **k: (calls.append(1), real(*a, **k))[1])
    t0 = time.perf_counter()
    ids = op(c, "asm_insert", parts=[{"tab": "ps1", "body": "f6"}] * 60)["ids"]
    t_insert = time.perf_counter() - t0
    st = state(c)
    revs = {b["rev"] for b in st["bodies"] if b["id"] in ids or b["id"] == screw}
    assert len(ids) == 60 and len(revs) == 1                                                   # the client keys its mesh cache on this
    sizes = {len(c.get(f"/api/mesh/{i}").content) for i in ids[:20]}
    assert len(sizes) == 1 and len(calls) == 1                                                 # tessellated once for all of them
    t0 = time.perf_counter()
    state(c)
    t_state = time.perf_counter() - t0
    print(f"\n61 instances of one screw: insert {t_insert * 1e3:.0f} ms, state {t_state * 1e3:.0f} ms, solve {st['assembly']['solve_ms']} ms")
    assert t_insert < 3.0 and t_state < 1.0


def test_named_positions_exploded_views_and_joint_freedom(client):
    c = client
    plate_and_pin(c)
    plate, pin, block = op(c, "asm_insert", studio="ps1")["ids"]
    op(c, "asm_update_instance", id=plate, fixed=True)
    hp, hq, hb = header(c, plate), header(c, pin), header(c, block)
    rev = op(c, "asm_add_mate", type="revolute", a={"inst": pin, "face": face(hq, type="cylinder")}, b={"inst": plate, "face": face(hp, type="cylinder")})["id"]
    arm = op(c, "asm_add_mate", type="revolute", a={"inst": block, "face": face(hb, type="plane", n=[1, 0, 0])}, b={"inst": pin, "face": face(hq, type="plane", n=[0, 0, 1])}, offset={"x": "20 mm"})
    st = arm["state"]
    # a chain plate - pin - block: one degree of freedom at each hinge, though the block can move in two ways
    assert {i["id"]: i["dof"] for i in st["assembly"]["instances"]} == {plate: 0, pin: 1, block: 1} and st["assembly"]["dof"] == 2
    assert inst_of(st, block)["motion"] == 2
    op(c, "asm_set_value", id=rev, value="30 deg")
    op(c, "asm_set_value", id=arm["id"], value="-45 deg")
    p1 = op(c, "asm_save_position", name="Open")
    assert p1["state"]["assembly"]["positions"] == [{"id": p1["id"], "name": "Open", "count": 3}]
    open_pose = {i: T(p1["state"], i) for i in (pin, block)}
    op(c, "asm_set_value", id=rev, value="400 deg")
    op(c, "asm_set_value", id=arm["id"], value="10 deg")
    p2 = op(c, "asm_save_position")["id"]
    st = op(c, "asm_apply_position", id=p1["id"])["state"]
    assert mate_of(st, rev)["value"] == pytest.approx(30.0, abs=1e-6) and mate_of(st, arm["id"])["value"] == pytest.approx(-45.0, abs=1e-6)
    assert all(np.allclose(T(st, i), open_pose[i], atol=1e-9) for i in open_pose)
    st = op(c, "asm_apply_position", id="Position 1")["state"]
    assert mate_of(st, rev)["value"] == pytest.approx(400.0, abs=1e-6) and mate_of(st, arm["id"])["value"] == pytest.approx(10.0, abs=1e-6)
    st = op(c, "undo")["state"]
    assert mate_of(st, rev)["value"] == pytest.approx(30.0, abs=1e-6)
    st = op(c, "asm_save_position", id=p2, name="Closed", rename_only=True)["state"]
    assert [p["name"] for p in st["assembly"]["positions"]] == ["Open", "Closed"]
    st = op(c, "asm_delete", ids=[p1["id"]])["state"]
    assert [p["name"] for p in st["assembly"]["positions"]] == ["Closed"]
    # exploded view: saved steps, each with instances, a direction and a distance
    x = op(c, "asm_save_explode", name="Service", steps=[{"instances": [block], "dir": "z", "distance": "1 in"},
                                                         {"instances": [block, pin], "dir": [1, 1, 0], "distance": 20}])
    ex = x["state"]["assembly"]["explodes"][0]
    assert ex["name"] == "Service" and [s["mm"] for s in ex["steps"]] == [25.4, 20.0] and ex["steps"][0]["dir"] == [0, 0, 1]
    assert np.allclose(ex["steps"][1]["dir"], [math.sqrt(0.5), math.sqrt(0.5), 0]) and ex["steps"][1]["instances"] == [block, pin]
    before = state(c)
    assert all(np.allclose(T(before, i), T(x["state"], i)) for i in (pin, block))               # display only: nothing moved
    st = op(c, "asm_save_explode", id=x["id"], steps=[{"instances": [pin], "dir": "-y", "distance": "5 mm"}])["state"]
    assert len(st["assembly"]["explodes"][0]["steps"]) == 1
    assert op(c, "asm_delete", ids=[x["id"]])["state"]["assembly"]["explodes"] == []


def test_bom_csv_and_text_for_claude(client, tmp_path):
    c = client
    plate_and_pin(c)
    plate, pin, block = op(c, "asm_insert", studio="ps1")["ids"]
    pin2 = op(c, "asm_duplicate", ids=[pin])["id"]
    op(c, "activate_tab", id="ps1")
    op(c, "set_body", id="f3", material="Steel 1018", name="Pin")
    op(c, "activate_tab", id="asm1")
    b = live(c, action="bom", csv=True, path=str(tmp_path / "bom.csv"))
    assert [(r["item"], r["name"], r["quantity"], r["material"]) for r in b["rows"]] == [(1, "Part 1", 1, None), (2, "Pin", 2, "Steel 1018"), (3, "Part 3", 1, None)]
    each = math.pi * 25 * 30 * 1e-9 * 7870
    assert b["rows"][1]["mass_kg"] == pytest.approx(each, rel=1e-3) and b["rows"][1]["total_kg"] == pytest.approx(2 * each, rel=1e-3) and b["mass_kg"] is None
    with open(b["path"], encoding="utf-8", newline="") as f:
        rows = list(csv.reader(f))
    assert rows[0] == ["Item", "Name", "Configuration", "Quantity", "Material", "Mass (kg)", "Total mass (kg)"]
    assert rows[2][:5] == ["2", "Pin", "", "2", "Steel 1018"] and float(rows[2][6]) == pytest.approx(2 * each, rel=1e-3)
    hp, hq = header(c, plate), header(c, pin)
    op(c, "asm_update_instance", id=plate, fixed=True)
    # connectors given the way Claude gives them: queries in the part's own coordinates
    m = op(c, "asm_add_mate", type="revolute", a={"inst": pin, "face": {"type": "cylinder"}},
           b={"inst": plate, "edge": {"type": "circle", "at": "max z"}, "face": {"normal": "+z"}}, limits={"min": "-90 deg", "max": "90 deg"})
    st = m["state"]
    assert mate_of(st, m["id"])["status"] == "ok" and np.allclose(T(st, pin) @ [80, 0, 15, 1], [15, 0, 6, 1], atol=1e-7)
    text = live(c, action="describe")["text"]
    assert 'Assembly "Assembly 1" (asm1): 4 instances, 1 mate feature, 13 degrees of freedom' in text
    assert f'{plate} "Part 1 <1>" part f1 of ps1 — fixed — at (0, 0, 0) — x[-30..30] y[-20..20] z[0..6]' in text
    assert f'{pin} "Pin <1>" part f3 of ps1 — 1 DOF — at (-65, 0, -9)' in text
    assert f'{m["id"]} revolute "Revolute 1": {pin} cylinder face → {plate} edge, rz 0°' in text and "— ok" in text
    summary = live(c, action="summary")["text"]
    assert summary.startswith('Open tab: Assembly "Assembly 1" (asm1). Tabs: ps1 "Part Studio 1", asm1 "Assembly 1".') and "Mate features:" in summary
    found = live(c, action="find", inst=pin, kind="face", q={"type": "plane"})
    assert found["count"] == 2 and sorted(round(r["c"][2], 6) for r in found["results"]) == [-9.0, 21.0]     # in assembly coordinates
    op(c, "activate_tab", id="ps1")
    assert live(c, action="summary")["text"].startswith('Open tab: Part Studio "Part Studio 1" (ps1).')
    assert "asm1" in live(c, action="describe", tab="asm1")["text"]
