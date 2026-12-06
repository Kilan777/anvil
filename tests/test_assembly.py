"""Assemblies: the rigid-body solver on its own, then the document operations through the server."""
import json
import math
import os
import struct
import time

import numpy as np
import pytest
from fastapi.testclient import TestClient
from scipy.spatial.transform import Rotation

from anvil.assembly.solver import MATE_ROWS, VALUE_ROW, System


# =========================================================================== solver
def frame(o=(0, 0, 0), rv=(0, 0, 0)):
    M = np.eye(4)
    M[:3, :3] = Rotation.from_rotvec(rv).as_matrix()
    M[:3, 3] = o
    return M


def placement(Fa, Fb):
    """[tx, ty, tz, swing x, swing y, twist] of frame Fa seen from frame Fb, computed independently of the solver."""
    rel = np.linalg.inv(Fb) @ Fa
    z, x = rel[:3, 2], rel[:3, 0]
    ang = math.atan2(math.hypot(z[0], z[1]), z[2])
    axis = np.array([-z[1], z[0], 0.0])
    n = np.linalg.norm(axis)
    swing = axis / n * ang if n > 1e-12 else np.zeros(3)
    x2 = Rotation.from_rotvec(-swing).apply(x)
    return np.array([*rel[:3, 3], swing[0], swing[1], math.atan2(x2[1], x2[0])])


def now(system, mate, side):
    """World frame of a mate connector at the solved poses."""
    D = system.matrices()
    F = np.asarray(mate["fa" if side == "a" else "fb"], float)
    b = mate[side]
    return D[b] @ F if b in D else F


@pytest.mark.parametrize("mtype", list(MATE_ROWS))
def test_each_mate_type_reaches_its_constraint(mtype):
    rng = np.random.default_rng(hash(mtype) % 1000)
    for trial in range(6):
        bodies = [{"id": "base", "fixed": True}, {"id": "a", "center": rng.normal(size=3) * 20, "radius": 25.0}]
        m = {"id": "m", "type": mtype, "a": "a", "b": "base", "fa": frame(rng.normal(size=3) * 40, rng.normal(size=3)),
             "fb": frame(rng.normal(size=3) * 40, rng.normal(size=3))}
        s = System(bodies, [m])
        rep = s.solve()
        assert rep["ok"], (mtype, trial, rep["residual"])
        val = placement(now(s, m, "a"), now(s, m, "b"))
        locked = np.array(MATE_ROWS[mtype], bool)
        full = locked[3:].all()
        # locked translations are zero; locked rotations are zero (when only Z is aligned, the swing is zero)
        assert np.abs(val[:3][locked[:3]]).max(initial=0) < 1e-6
        if locked[3]:
            assert abs(val[3]) < 1e-7 and abs(val[4]) < 1e-7
        if full:
            assert abs(val[5]) < 1e-7
        assert s.analyse()["dof"] == 6 - int(locked.sum())


def test_under_constrained_keeps_its_freedom_and_nothing_else_moves():
    # "a" hangs on a hinge about world Z through the origin, already turned 30 degrees but pulled 2 mm off the hinge;
    # "b" is not mated at all.  Solving must close the 2 mm, keep the 30 degrees, and leave "b" alone.
    F = frame((0, 0, 0))
    off = frame((2.0, 0, 0), (0, 0, math.radians(30)))
    bodies = [{"id": "a", "center": (10, 0, 0), "radius": 15}, {"id": "b", "center": (100, 0, 0), "radius": 15}]
    s = System(bodies, [{"id": "h", "type": "revolute", "a": "a", "b": None, "fa": off, "fb": F}])
    rep = s.solve()
    assert rep["ok"]
    D = s.matrices()
    assert np.allclose(D["b"], np.eye(4), atol=1e-12)
    assert math.degrees(rep["mates"]["h"]["values"][5]) == pytest.approx(30.0, abs=1e-6)
    assert np.linalg.norm(D["a"][:3, 3]) == pytest.approx(2.0, abs=1e-6)        # it moved by exactly the gap
    assert np.allclose(D["a"][:3, :3], np.eye(3), atol=1e-9)                    # and did not turn
    # an assembly that already satisfies its mates does not move at all
    s2 = System(bodies, [{"id": "h", "type": "revolute", "a": "a", "b": None, "fa": frame((0, 0, 0), (0, 0, 1.0)), "fb": F}])
    assert s2.solve()["ok"] and all(np.allclose(M, np.eye(4), atol=1e-12) for M in s2.matrices().values())


def four_bar(perturb=0.0, seed=0):
    """A planar four-bar linkage (hinges along Z): ground a0-d0, crank, coupler, rocker."""
    rng = np.random.default_rng(seed)
    A, B, Cc, Dd = np.array([0, 0, 0.0]), np.array([20, 30, 0.0]), np.array([90, 40, 0.0]), np.array([80, 0, 0.0])
    bodies = [{"id": "ground", "fixed": True}, {"id": "crank", "center": (A + B) / 2, "radius": 20},
              {"id": "coupler", "center": (B + Cc) / 2, "radius": 36}, {"id": "rocker", "center": (Cc + Dd) / 2, "radius": 21}]

    # start poses: every moving link knocked out of place (the connectors move with their link)
    P = {"ground": np.eye(4)}
    for b in bodies[1:]:
        P[b["id"]] = frame(rng.normal(size=3) * perturb, rng.normal(size=3) * perturb * 0.03)

    def j(mid, a, b, p):
        return {"id": mid, "type": "revolute", "a": a, "b": b, "fa": P[a] @ frame(p), "fb": P[b] @ frame(p)}
    mates = [j("A", "crank", "ground", A), j("B", "coupler", "crank", B), j("C", "rocker", "coupler", Cc), j("D", "rocker", "ground", Dd)]
    return bodies, mates, (A, B, Cc, Dd)


def test_closed_loop_closes_and_has_one_freedom():
    bodies, mates, _ = four_bar(perturb=4.0, seed=3)
    s = System(bodies, mates)
    rep = s.solve()
    assert rep["ok"], rep["residual"]
    for m in mates:
        assert np.linalg.norm(now(s, m, "a")[:3, 3] - now(s, m, "b")[:3, 3]) < 1e-6
        assert np.allclose(now(s, m, "a")[:3, 2], now(s, m, "b")[:3, 2], atol=1e-7)
    an = s.analyse()
    assert an["dof"] == 1                       # the linkage still swings
    assert an["redundant"] == 3                 # three of the 20 equations repeat what the parallel hinges already say
    assert an["bodies"] == {"crank": 1, "coupler": 1, "rocker": 1}


def test_fixed_parts_do_not_move():
    bodies = [{"id": "f", "fixed": True, "center": (0, 0, 0), "radius": 10}, {"id": "a", "center": (50, 0, 0), "radius": 10}]
    m = {"id": "m", "type": "fastened", "a": "f", "b": "a", "fa": frame((0, 0, 5)), "fb": frame((50, 3, 0), (0.3, 0, 0))}
    s = System(bodies, [m])
    assert s.solve()["ok"]
    D = s.matrices()
    assert "f" not in D and not np.allclose(D["a"], np.eye(4))
    assert np.allclose(now(s, m, "a"), now(s, m, "b"), atol=1e-7)
    # two fixed bodies that disagree: reported, nothing to move
    s = System([{"id": "f", "fixed": True}, {"id": "g", "fixed": True}], [{**m, "b": "g"}])
    rep = s.solve()
    assert not rep["ok"] and not rep["mates"]["m"]["ok"] and s.matrices() == {}


def test_impossible_mates_are_reported_on_the_mates_involved():
    bodies = [{"id": "a", "center": (0, 0, 0), "radius": 20}, {"id": "b", "center": (200, 0, 0), "radius": 20}]
    mates = [{"id": "m1", "type": "fastened", "a": "a", "b": None, "fa": frame(), "fb": frame()},
             {"id": "m2", "type": "fastened", "a": "a", "b": None, "fa": frame((10, 0, 0)), "fb": frame((14, 0, 0))},   # 4 mm apart: cannot both hold
             {"id": "m3", "type": "revolute", "a": "b", "b": None, "fa": frame((200, 1, 0)), "fb": frame((200, 0, 0))}]
    s = System(bodies, mates)
    rep = s.solve()
    assert not rep["ok"]
    assert not rep["mates"]["m1"]["ok"] and not rep["mates"]["m2"]["ok"] and rep["mates"]["m3"]["ok"]
    # least squares: the 4 mm are shared between the two
    assert rep["mates"]["m1"]["residual"] == pytest.approx(2.0, abs=1e-6)
    assert rep["mates"]["m2"]["residual"] == pytest.approx(2.0, abs=1e-6)
    # redundant but consistent mates are fine
    ok = System(bodies[:1], [mates[0], {**mates[1], "fb": frame((10, 0, 0))}])
    assert ok.solve()["ok"] and ok.analyse()["redundant"] == 6


def test_limits_and_driving_a_value():
    hinge = {"id": "h", "type": "revolute", "a": "a", "b": None, "fa": frame((0, 0, 0), (0, 0, math.radians(80))), "fb": frame(),
             "limits": {VALUE_ROW["revolute"]: (math.radians(-20), math.radians(45))}}
    s = System([{"id": "a", "center": (10, 0, 0), "radius": 12}], [hinge])
    rep = s.solve()
    assert rep["ok"] and math.degrees(rep["mates"]["h"]["values"][5]) == pytest.approx(45.0, abs=1e-6)     # brought back to the limit
    inside = {**hinge, "fa": frame((0, 0, 0), (0, 0, math.radians(10)))}
    s = System([{"id": "a", "center": (10, 0, 0), "radius": 12}], [inside])
    assert s.solve()["ok"] and np.allclose(s.matrices()["a"], np.eye(4))                                     # inside the limits: untouched
    driven = {**inside, "limits": {}, "drive": {5: math.radians(-135)}}
    s = System([{"id": "a", "center": (10, 0, 0), "radius": 12}], [driven])
    rep = s.solve()
    assert rep["ok"] and math.degrees(rep["mates"]["h"]["values"][5]) == pytest.approx(-135.0, abs=1e-6)
    for deg in (0.0, 100.0, 200.0, 260.0, 359.0):                # the driven value can be changed between solves (animation)
        s.target[0, 5] = math.radians(deg)
        rep = s.solve()
        assert rep["ok"] and math.degrees(_wrap(rep["mates"]["h"]["values"][5] - math.radians(deg))) == pytest.approx(0.0, abs=1e-6)
    zero = System([{"id": "a", "center": (10, 0, 0), "radius": 12}], [{**inside, "limits": {}, "drive": {5: 0.0}}])
    zero.target[0, 5] = math.radians(260)                         # also when it started at zero
    assert zero.solve()["ok"]
    slide = {"id": "s", "type": "slider", "a": "a", "b": None, "fa": frame((0, 0, 30)), "fb": frame(), "limits": {2: (0.0, 12.0)}}
    s = System([{"id": "a", "center": (0, 0, 30), "radius": 12}], [slide])
    rep = s.solve()
    assert rep["ok"] and rep["mates"]["s"]["values"][2] == pytest.approx(12.0, abs=1e-7)


def test_drag_keeps_mates_satisfied():
    # a part on a hinge about Z through (15, 0): grab it 8 mm from the axis and pull along a circle, then far outside
    F = frame((15, 0, 3))
    s = System([{"id": "a", "center": (15, 0, 10), "radius": 16}], [{"id": "h", "type": "revolute", "a": "a", "b": None, "fa": F, "fb": F}])
    assert s.drag_begin("a", (23, 0, 12))
    for k in range(1, 25):
        ang = 0.15 * k
        rep = s.drag((15 + 8 * math.cos(ang), 8 * math.sin(ang), 100), (0, 0, -1))
        assert rep["ok"] and rep["residual"] < 1e-8
        assert math.degrees(rep["mates"]["h"]["values"][5]) == pytest.approx(math.degrees(ang), abs=1e-3)     # the angle counts on past 180
    rep = s.drag((15 + 60 * math.cos(2.0), 60 * math.sin(2.0), 100), (0, 0, -1))        # the cursor is far off the circle
    assert rep["ok"] and _wrap(rep["mates"]["h"]["values"][5] - 2.0) == pytest.approx(0.0, abs=2e-3)   # closest point of the circle
    D = s.matrices()["a"]
    assert np.allclose(D[:3, :3] @ [0, 0, 1], [0, 0, 1], atol=1e-9) and np.allclose(D @ [15, 0, 3, 1], [15, 0, 3, 1], atol=1e-8)

    # a free part follows the cursor without turning
    s = System([{"id": "a", "center": (0, 0, 0), "radius": 20}], [])
    s.drag_begin("a", (15, 5, 0))
    s.drag((40, -20, 100), (0, 0, -1))
    D = s.matrices()["a"]
    assert np.allclose(D[:3, :3], np.eye(3), atol=1e-6) and np.allclose(D[:3, 3], [25, -25, 0], atol=1e-4)

    # a slider with limits stops at them; a fixed or unknown body cannot be grabbed
    sl = {"id": "s", "type": "slider", "a": "a", "b": None, "fa": frame(), "fb": frame(), "limits": {2: (0.0, 12.0)}}
    s = System([{"id": "a", "center": (0, 0, 0), "radius": 20}, {"id": "f", "fixed": True}], [sl])
    s.drag_begin("a", (5, 0, 0))
    rep = s.drag((5, -100, 40), (0, 1, 0))                                               # pull to z = 40, along the slide
    assert rep["ok"] and rep["mates"]["s"]["values"][2] == pytest.approx(12.0, abs=1e-6)
    rep = s.drag((5, -100, 7), (0, 1, 0))
    assert rep["mates"]["s"]["values"][2] == pytest.approx(7.0, abs=1e-5)
    rep = s.drag((30, -100, -50), (0, 1, 0))
    assert rep["mates"]["s"]["values"][2] == pytest.approx(0.0, abs=1e-6) and np.allclose(s.matrices()["a"][:3, 3], 0, atol=1e-6)
    assert not s.drag_begin("f", (0, 0, 0))


def _wrap(a):
    return (a + math.pi) % (2 * math.pi) - math.pi


def test_drag_a_closed_loop():
    bodies, mates, (A, B, Cc, Dd) = four_bar()
    s = System(bodies, mates)
    s.drag_begin("crank", B)
    for k in range(1, 12):
        rep = s.drag((B[0] - 3 * k, B[1] + 1.0 * k, 50), (0, 0, -1))
        assert rep["ok"] and rep["residual"] < 1e-7
    D = s.matrices()
    b_now = (D["crank"] @ np.append(B, 1))[:3]
    assert np.linalg.norm(b_now - A) == pytest.approx(np.linalg.norm(B - A), abs=1e-7)           # still on its circle
    c_now = (D["rocker"] @ np.append(Cc, 1))[:3]
    assert np.linalg.norm(c_now - Dd) == pytest.approx(np.linalg.norm(Cc - Dd), abs=1e-7)
    assert np.linalg.norm(c_now - b_now) == pytest.approx(np.linalg.norm(Cc - B), abs=1e-7)       # coupler length kept
    assert not np.allclose(D["rocker"], np.eye(4), atol=1e-3)                                      # and the loop moved with it


def chain(n=20, seed=1):
    rng = np.random.default_rng(seed)
    bodies = [{"id": "b0", "fixed": True, "center": (0, 0, 0), "radius": 30}]
    bodies += [{"id": f"b{i}", "center": (40 * i, 0, 0), "radius": 30} for i in range(1, n)]
    mates = [{"id": f"m{i}", "type": "revolute", "a": f"b{i}", "b": f"b{i - 1}",
              "fa": frame((40 * i - 20 + rng.normal() * 3, rng.normal() * 3, rng.normal() * 3), rng.normal(size=3) * 0.2),
              "fb": frame((40 * i - 20, 0, 0))} for i in range(1, n)]
    return bodies, mates


def test_twenty_parts_solve_and_drag_in_milliseconds():
    bodies, mates = chain(20)
    best = 1e9
    for _ in range(5):
        s = System(bodies, mates)
        t0 = time.perf_counter()
        rep = s.solve()
        best = min(best, time.perf_counter() - t0)
    assert rep["ok"] and s.analyse()["dof"] == 19
    solve_steps = rep["iterations"]
    tip = (s.matrices()["b19"] @ [40 * 19, 0, 0, 1])[:3]
    s.drag_begin("b19", tip)
    ts = []
    for k in range(40):
        t0 = time.perf_counter()
        rep = s.drag((tip[0] - 3 * k, tip[1] + 5 * k, 500), (0, 0, -1))
        ts.append(time.perf_counter() - t0)
        assert rep["ok"]
    grabbed = (s.matrices()["b19"] @ [40 * 19, 0, 0, 1])[:3]
    assert np.allclose(grabbed[:2], [tip[0] - 3 * 39, tip[1] + 5 * 39], atol=1e-4)      # the grabbed point is under the cursor
    print(f"\n20-part chain: solve from a perturbed start {best * 1e3:.2f} ms (best of 5, {solve_steps} steps); "
          f"drag step median {np.median(ts) * 1e3:.2f} ms, min {min(ts) * 1e3:.2f} ms")
    # generous limits (this machine is shared with heavy jobs); a quiet run is about 2 ms for each
    assert best < 0.25 and np.median(ts) < 0.1


# =========================================================================== document operations (through the server)
@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("ANVIL_RUNS", str(tmp_path / "runs"))
    from anvil import document, server
    monkeypatch.setattr(document, "DOCS_DIR", str(tmp_path / "docs"))
    monkeypatch.setattr(server, "DOCS_DIR", str(tmp_path / "docs"))
    server.SESSION = server.Session()
    with TestClient(server.app) as c:
        yield c
    server.SESSION = None


def op(c, op_name, /, **args):
    r = c.post("/api/op", json={"op": op_name, "args": args})
    assert r.status_code == 200, r.text
    return r.json()


def live(c, **body):
    r = c.post("/api/assembly", json=body)
    assert r.status_code == 200, r.text
    return r.json()


def header(c, bid):
    buf = c.get(f"/api/mesh/{bid}").content
    n = struct.unpack("<I", buf[:4])[0]
    return json.loads(buf[4:4 + n])


def face(h, **want):
    """Index of the face of a mesh header matching type / normal / centroid."""
    for i, f in enumerate(h["faces"]):
        if "type" in want and f["type"] != want["type"]:
            continue
        if "n" in want and (f.get("n") is None or np.linalg.norm(np.array(f["n"]) - want["n"]) > 1e-6):
            continue
        if "c" in want and np.linalg.norm(np.array(f["c"]) - want["c"]) > 1e-6:
            continue
        return i
    raise AssertionError(f"no face {want}")


def edge(h, **want):
    for i, e in enumerate(h["edges"]):
        if e["type"] == want.get("type", e["type"]) and np.linalg.norm(np.array(e["c"]) - want["c"]) < 1e-6:
            return i
    raise AssertionError(f"no edge {want}")


def plate_and_pin(c, name="asm"):
    """Part Studio: a 60 x 40 x 6 plate with a 10 mm hole at (15, 0), a 10 x 30 pin standing at x = 80, a 20 x 20 x 12 block
    at y = 60; then an empty assembly.  Returns the feature ids (plate, hole, pin, block)."""
    assert c.post("/api/file", json={"action": "new", "name": name, "save": False}).status_code == 200
    plate = op(c, "add_feature", type="primitive", params={"shape": "box", "x": "60 mm", "y": "40 mm", "z": "6 mm", "op": "new"})["id"]
    hole = op(c, "add_feature", type="primitive", params={"shape": "cylinder", "dia": "10 mm", "height": "6 mm", "px": "15 mm", "op": "remove"})["id"]
    pin = op(c, "add_feature", type="primitive", params={"shape": "cylinder", "dia": "10 mm", "height": "30 mm", "px": "80 mm", "op": "new"})["id"]
    block = op(c, "add_feature", type="primitive", params={"shape": "box", "x": "20 mm", "y": "20 mm", "z": "12 mm", "py": "60 mm", "op": "new"})["id"]
    st = op(c, "add_tab", type="assembly")["state"]
    assert st["active"] == "asm1" and st["bodies"] == [] and st["assembly"]["instances"] == []
    return plate, hole, pin, block


def T(st, iid):
    return np.array(next(b for b in st["bodies"] if b["id"] == iid)["matrix"]).reshape(4, 4)


def mate_of(st, mid):
    return next(m for m in st["assembly"]["mates"] if m["id"] == mid)


def test_insert_mate_undo(client):
    c = client
    plate_and_pin(c)
    src = live(c, action="sources")
    parts = src["studios"][0]["parts"]
    assert [p["name"] for p in parts] == ["Part 1", "Part 2", "Part 3"]
    r = op(c, "asm_insert", studio="ps1")                                   # the whole Part Studio
    st, (plate, pin, block) = r["state"], r["ids"]
    assert [i["name"] for i in st["assembly"]["instances"]] == ["Part 1 <1>", "Part 2 <1>", "Part 3 <1>"]
    assert st["assembly"]["dof"] == 18 and all(np.allclose(T(st, i), np.eye(4)) for i in r["ids"])
    assert [b["color"] for b in st["bodies"]] == [p["color"] for p in parts]      # colour from the part
    assert c.get(f"/api/mesh/{pin}").status_code == 200 and c.get("/api/mesh/nope").status_code == 404
    again = op(c, "asm_insert", parts=[{"tab": "ps1", "body": parts[1]["body"]}], at=[0, 0, 100])   # a second pin, placed
    pin2 = again["id"]
    assert next(i for i in again["state"]["assembly"]["instances"] if i["id"] == pin2)["name"] == "Part 2 <2>"
    assert np.allclose(T(again["state"], pin2)[:3, 3], [-80, 0, 85])                # its centre went to the point

    op(c, "asm_update_instance", id=plate, fixed=True)
    hp, hq = header(c, plate), header(c, pin)
    # revolute: the pin's axis (its cylinder face) into the hole (the circle on the plate's top face)
    r = op(c, "asm_add_mate", type="revolute", a={"inst": pin, "face": face(hq, type="cylinder")},
           b={"inst": plate, "face": face(hp, type="plane", n=[0, 0, 1]), "at": "edge", "edge": edge(hp, type="circle", c=[15, 0, 6])})
    st, mid = r["state"], r["id"]
    m = mate_of(st, mid)
    assert r["solved"] and m["status"] == "ok" and m["name"] == "Revolute 1" and m["residual"] < 1e-9
    A = st["assembly"]
    assert A["dof"] == 6 + 1 + 6 and {i["id"]: i["dof"] for i in A["instances"]} == {plate: 0, pin: 1, block: 6, pin2: 6}
    assert np.allclose(T(st, pin) @ [80, 0, 15, 1], [15, 0, 6, 1], atol=1e-7)       # middle of the pin's axis at the hole's top centre
    assert np.allclose(T(st, pin)[:3, :3], np.eye(3), atol=1e-9)                    # it came over without turning
    assert np.allclose(T(st, plate), np.eye(4)) and np.allclose(T(st, block), np.eye(4))
    # reading the state again changes nothing: the stored poses are already the solution
    again = [c.get("/api/state").json() for _ in range(3)]
    assert all(s2["bodies"] == st["bodies"] and s2["rev"] == st["rev"] for s2 in again)
    assert live(c, action="solve", force=True)["iterations"] == 0
    # one undo step per operation, redo brings it back
    st = op(c, "undo")["state"]
    assert st["assembly"]["mates"] == [] and np.allclose(T(st, pin), np.eye(4))
    st = op(c, "redo")["state"]
    assert mate_of(st, mid)["status"] == "ok" and np.allclose(T(st, pin) @ [80, 0, 15, 1], [15, 0, 6, 1], atol=1e-7)
    # rename, suppress, delete
    st = op(c, "asm_update_mate", id=mid, name="Pivot", suppressed=True)["state"]
    assert mate_of(st, mid)["name"] == "Pivot" and mate_of(st, mid)["status"] == "suppressed" and st["assembly"]["dof"] == 18
    st = op(c, "asm_update_mate", id=mid, suppressed=False)["state"]
    assert st["assembly"]["dof"] == 13
    st = op(c, "asm_update_instance", id=pin2, name="Spare pin", visible=False)["state"]
    i2 = next(i for i in st["assembly"]["instances"] if i["id"] == pin2)
    assert i2["name"] == "Spare pin" and not i2["visible"] and not next(b for b in st["bodies"] if b["id"] == pin2)["visible"]
    st = op(c, "asm_delete", ids=[pin])["state"]                                    # deleting an instance takes its mates along
    assert st["assembly"]["mates"] == [] and len(st["assembly"]["instances"]) == 3
    assert c.post("/api/op", json={"op": "asm_add_mate", "args": {"type": "nope", "a": {}, "b": {}}}).status_code == 400
    # the document on disk round-trips
    from anvil import server
    data = json.loads(json.dumps({k: v for k, v in server.SESSION.doc.data.items() if not k.startswith("_")}))
    asm = next(t for t in data["tabs"] if t["type"] == "assembly")
    assert [i["id"] for i in asm["instances"]] == [plate, block, pin2] and asm["instances"][0]["source"] == {"tab": "ps1", "body": parts[0]["body"]}


def test_two_flat_faces_meet_face_to_face_and_mate_types_through_the_document(client):
    c = client
    plate_and_pin(c)
    plate, pin, block = op(c, "asm_insert", studio="ps1")["ids"]
    op(c, "asm_update_instance", id=plate, fixed=True)
    hp, hb = header(c, plate), header(c, block)
    top, bottom = face(hp, type="plane", n=[0, 0, 1]), face(hb, type="plane", n=[0, 0, -1])
    r = op(c, "asm_add_mate", type="fastened", a={"inst": block, "face": bottom}, b={"inst": plate, "face": top})
    st, mid = r["state"], r["id"]
    Tb = T(st, block)
    c_top = np.array(hp["faces"][top]["c"])
    # as in Onshape, two flat-face connectors start with their Z axes (the outward normals) aligned: the block's bottom
    # looks up, so the block hangs into the plate ...
    assert mate_of(st, mid)["flip"] is False
    assert np.allclose(Tb @ [0, 60, 0, 1], [*c_top, 1], atol=1e-7)
    assert np.allclose(Tb[:3, :3] @ [0, 0, -1], [0, 0, 1], atol=1e-9)
    # ... and Flip seats it face to face
    st = op(c, "asm_update_mate", id=mid, flip=True)["state"]
    Tb = T(st, block)
    assert mate_of(st, mid)["flip"] is True                                        # outward normals opposed
    assert np.allclose(Tb @ [0, 60, 0, 1], [*c_top, 1], atol=1e-7)                 # bottom centre on the top face centre
    assert np.allclose(Tb[:3, :3], np.eye(3), atol=1e-9)                           # sitting on it, not turned
    assert next(i for i in st["assembly"]["instances"] if i["id"] == block)["dof"] == 0
    # offset and reorient
    st = op(c, "asm_update_mate", id=mid, offset={"z": "2.5 mm", "x": "1 in"}, reorient=1)["state"]
    Tb = T(st, block)
    assert np.allclose(Tb @ [0, 60, 0, 1], [c_top[0] + 25.4, c_top[1], 6 + 2.5, 1], atol=1e-7)
    assert np.allclose(Tb[:3, :3] @ [1, 0, 0], [0, 1, 0], atol=1e-9) or np.allclose(Tb[:3, :3] @ [1, 0, 0], [0, -1, 0], atol=1e-9)
    assert c.post("/api/op", json={"op": "asm_update_mate", "args": {"id": mid, "offset": {"z": "2 deg"}}}).status_code == 400
    # every other type through the same path: freedom left on the block
    want = {"fastened": 0, "revolute": 1, "slider": 1, "planar": 3, "cylindrical": 2, "ball": 3, "parallel": 4, "pin_slot": 2}
    for mtype, dof in want.items():
        st = op(c, "asm_update_mate", id=mid, type=mtype, offset={})["state"]
        m = mate_of(st, mid)
        assert m["status"] == "ok" and m["type"] == mtype, (mtype, m)
        assert next(i for i in st["assembly"]["instances"] if i["id"] == block)["dof"] == dof, mtype
    # planar: drag slides the block on the plate, the faces stay in contact
    st = op(c, "asm_update_mate", id=mid, type="planar")["state"]
    grab = (T(st, block) @ [0, 60, 12, 1])[:3]
    assert live(c, action="drag_start", inst=block, point=grab.tolist())["movable"]
    d = live(c, action="drag", origin=[grab[0] + 12, grab[1] - 7, 200], dir=[0, 0, -1])
    Tl = np.array(d["T"][block]).reshape(4, 4)
    assert np.allclose((Tl @ [0, 60, 12, 1])[:3], [grab[0] + 12, grab[1] - 7, grab[2]], atol=1e-5)
    assert np.allclose(Tl[:3, :3], T(st, block)[:3, :3], atol=1e-6)                 # translation is preferred over turning
    st2 = c.get("/api/state").json()
    assert np.allclose(T(st2, block), T(st, block))                                 # nothing stored until the drag is committed
    st3 = op(c, "asm_drag_commit")["state"]
    assert np.allclose(T(st3, block), Tl, atol=1e-8) and mate_of(st3, mid)["status"] == "ok"
    assert np.allclose(T(op(c, "undo")["state"], block), T(st, block))             # the drag is one undo step
    # the fixed plate cannot be dragged, and says why
    assert live(c, action="drag_start", inst=plate, point=[0, 0, 0]) == {"movable": False, "reason": "fixed"}


def test_references_survive_a_part_studio_edit(client):
    c = client
    f_plate, f_hole, f_pin, f_block = plate_and_pin(c)
    plate, pin, block = op(c, "asm_insert", studio="ps1")["ids"]
    op(c, "asm_update_instance", id=plate, fixed=True)
    hp, hq, hb = header(c, plate), header(c, pin), header(c, block)
    rev = op(c, "asm_add_mate", type="revolute", a={"inst": pin, "face": face(hq, type="cylinder")}, b={"inst": plate, "face": face(hp, type="cylinder")})["id"]
    fas = op(c, "asm_add_mate", type="fastened", a={"inst": block, "face": face(hb, type="plane", n=[0, 0, -1])},
             b={"inst": plate, "face": face(hp, type="plane", n=[0, 0, 1]), "at": "vertex",
                "vertex": next(i for i, v in enumerate(_vertices(c, plate)) if np.allclose(v, [30, 20, 6]))})["id"]
    st = c.get("/api/state").json()
    assert np.allclose(T(st, pin) @ [80, 0, 15, 1], [15, 0, 3, 1], atol=1e-7)       # pin axis middle at the middle of the hole
    assert np.allclose(T(st, block) @ [0, 60, 0, 1], [30, 20, 6, 1], atol=1e-7)     # block bottom centre on the plate's corner
    rev_before = next(b for b in st["bodies"] if b["id"] == plate)["rev"]
    # edit the Part Studio: move the hole, make the plate thicker and longer
    op(c, "activate_tab", id="ps1")
    op(c, "update_feature", id=f_hole, params={"px": "-12 mm", "py": "7 mm", "height": "9 mm"})
    op(c, "update_feature", id=f_plate, params={"z": "9 mm", "x": "70 mm"})
    st = op(c, "activate_tab", id="asm1")["state"]
    assert next(b for b in st["bodies"] if b["id"] == plate)["rev"] != rev_before   # the instance shows the new geometry
    assert mate_of(st, rev)["status"] == "ok" and mate_of(st, fas)["status"] == "ok"
    assert np.allclose(T(st, pin) @ [80, 0, 15, 1], [-12, 7, 4.5, 1], atol=1e-6)    # the pin followed the hole
    assert np.allclose(T(st, block) @ [0, 60, 0, 1], [35, 20, 9, 1], atol=1e-6)     # the block followed the corner
    # delete the pin in the Part Studio: its instance is flagged, not dropped, and so is its mate
    op(c, "activate_tab", id="ps1")
    op(c, "delete_feature", id=f_pin)
    st = op(c, "activate_tab", id="asm1")["state"]
    inst = {i["id"]: i for i in st["assembly"]["instances"]}
    assert len(inst) == 3 and inst[pin]["missing"] and inst[pin]["name"] == "Part 2 <1>" and "no longer exists" in inst[pin]["message"]
    assert [b["id"] for b in st["bodies"]] == [plate, block]
    assert mate_of(st, rev)["status"] == "error" and mate_of(st, fas)["status"] == "ok" and not st["assembly"]["ok"]
    # and comes back with the part
    op(c, "undo")
    st = c.get("/api/state").json()
    st = op(c, "activate_tab", id="asm1")["state"] if st["active"] != "asm1" else st
    assert not {i["id"]: i for i in st["assembly"]["instances"]}[pin]["missing"] and mate_of(st, rev)["status"] == "ok"


def _vertices(c, bid):
    buf = c.get(f"/api/mesh/{bid}").content
    n = struct.unpack("<I", buf[:4])[0]
    h = json.loads(buf[4:4 + n])
    a = next(x for x in h["arrays"] if x["name"] == "vertices")
    base = 4 + n
    return np.frombuffer(buf, np.float32, count=a["length"] // 4, offset=base + a["offset"]).reshape(-1, 3)


def test_group_fix_limits_value_and_conflicts(client):
    c = client
    plate_and_pin(c)
    plate, pin, block = op(c, "asm_insert", studio="ps1")["ids"]
    hp, hq, hb = header(c, plate), header(c, pin), header(c, block)
    # group the plate and the block: they move as one
    g = op(c, "asm_group", instances=[plate, block])["id"]
    assert op(c, "asm_solve")["state"]["assembly"]["dof"] == 12
    grab = [0, 60, 12]
    assert live(c, action="drag_start", inst=block, point=grab)["movable"]
    d = live(c, action="drag", origin=[10, 50, 200], dir=[0, 0, -1])
    assert np.allclose(np.array(d["T"][plate]).reshape(4, 4), np.array(d["T"][block]).reshape(4, 4), atol=1e-9)
    live(c, action="drag_cancel")
    # fix the block: the whole group is ground now
    st = op(c, "asm_update_instance", id=block, fixed=True)["state"]
    assert {i["id"]: i["dof"] for i in st["assembly"]["instances"]} == {plate: 0, pin: 6, block: 0}
    assert next(i for i in st["assembly"]["instances"] if i["id"] == plate)["group"] == g
    assert live(c, action="drag_start", inst=plate, point=[0, 0, 0])["reason"] == "grouped with a fixed instance"
    # revolute with limits, exact value, drive
    rev = op(c, "asm_add_mate", type="revolute", a={"inst": pin, "face": face(hq, type="cylinder")}, b={"inst": plate, "face": face(hp, type="cylinder")})["id"]
    st = op(c, "asm_set_value", id=rev, value="100 deg")["state"]
    assert mate_of(st, rev)["value"] == pytest.approx(100.0, abs=1e-6) and mate_of(st, rev)["unit"] == "deg"
    st = op(c, "asm_update_mate", id=rev, limits={"min": "-30", "max": "45 deg"})["state"]
    assert mate_of(st, rev)["value"] == pytest.approx(45.0, abs=1e-6) and mate_of(st, rev)["status"] == "ok"
    d = live(c, action="drive", mate=rev, value=10.0, reset=True)
    assert d["ok"] and d["values"][rev] == pytest.approx(10.0, abs=1e-6)
    d = live(c, action="drive", mate=rev, value=80.0)                                # outside the limits: cannot be reached
    assert not d["ok"]
    assert mate_of(c.get("/api/state").json(), rev)["value"] == pytest.approx(45.0, abs=1e-6)     # driving changes nothing in the document
    # a second mate that contradicts the first: both are flagged, with each other's name
    bad = op(c, "asm_add_mate", type="fastened", a={"inst": pin, "face": face(hq, type="plane", n=[0, 0, 1])},
             b={"inst": block, "face": face(hb, type="plane", n=[0, 0, 1])})
    st = bad["state"]
    assert not bad["solved"] and not st["assembly"]["ok"]
    assert mate_of(st, rev)["status"] == "error" and "Fastened 1" in mate_of(st, rev)["message"]
    assert mate_of(st, bad["id"])["status"] == "error" and "Revolute 1" in mate_of(st, bad["id"])["message"]
    st = op(c, "asm_update_mate", id=bad["id"], suppressed=True)["state"]
    assert st["assembly"]["ok"] and mate_of(st, rev)["status"] == "ok"
    # ungroup
    st = op(c, "asm_delete", ids=[g])["state"]
    assert next(i for i in st["assembly"]["instances"] if i["id"] == plate)["dof"] == 6


def test_interference_mass_export_and_other_documents(client, tmp_path):
    c = client
    plate_and_pin(c, "main")
    plate, pin, block = op(c, "asm_insert", studio="ps1")["ids"]
    assert live(c, action="interference")["pairs"] == []
    op(c, "asm_move", id=block, translate=[5, -55, 3])                               # push the block into the plate
    r = live(c, action="interference")
    assert len(r["pairs"]) == 1 and {r["pairs"][0]["a"], r["pairs"][0]["b"]} == {plate, block}
    # the block now overlaps the plate by 20 x 20 x 3, less the half of the hole inside that footprint
    assert r["pairs"][0]["volume_mm3"] == pytest.approx(20 * 20 * 3 - math.pi * 25 / 2 * 3, rel=1e-6)
    m = live(c, action="mass")
    vol = 60 * 40 * 6 - math.pi * 25 * 6 + math.pi * 25 * 30 + 20 * 20 * 12
    assert m["volume_mm3"] == pytest.approx(vol, rel=1e-6) and "mass_kg" not in m and len(m["no_material"]) == 3
    op(c, "activate_tab", id="ps1")
    for b in c.get("/api/state").json()["bodies"]:
        op(c, "set_body", id=b["id"], material="Aluminum 6061-T6")
    op(c, "activate_tab", id="asm1")
    m = live(c, action="mass")
    assert m["mass_kg"] == pytest.approx(vol * 1e-9 * 2700, rel=1e-6) and m["complete"] and m["no_material"] == []
    # centre of mass of the three parts as placed (block moved by 5, -55, 3; the hole shifts the plate's own centre)
    v_plate, v_pin, v_block = 60 * 40 * 6 - math.pi * 25 * 6, math.pi * 25 * 30, 20 * 20 * 12
    com_plate = -np.array([15, 0, 3]) * (math.pi * 25 * 6) / v_plate + np.array([0, 0, 3]) * (60 * 40 * 6) / v_plate
    want = (v_plate * com_plate + v_pin * np.array([80, 0, 15]) + v_block * np.array([5, 5, 9])) / vol
    assert np.allclose(m["com"], want, atol=1e-6)
    # export: one STEP with every part in place
    out = live(c, action="export", format="step", path=str(tmp_path / "asm.step"))["path"]
    assert os.path.getsize(out) > 5000
    import build123d as bd
    imp = bd.import_step(out)
    bb = imp.bounding_box()
    assert bb.max.X == pytest.approx(85, abs=1e-3) and bb.min.Y == pytest.approx(-20, abs=1e-3) and bb.max.Z == pytest.approx(30, abs=1e-3)
    assert len(imp.solids()) == 3
    assert os.path.getsize(live(c, action="export", format="stl", path=str(tmp_path / "asm.stl"))["path"]) > 1000
    # a part from another document file
    from anvil import server
    server.SESSION.doc.data.pop("_scratch", None)
    main_path = server.SESSION.doc.save()
    assert c.post("/api/file", json={"action": "new", "name": "user"}).status_code == 200
    op(c, "add_feature", type="primitive", params={"shape": "box", "x": "10 mm", "y": "10 mm", "z": "10 mm", "op": "new"})
    op(c, "add_tab", type="assembly")
    src = live(c, action="sources", doc=main_path)
    assert src["studios"][0]["parts"][1]["name"] == "Part 2"
    r = op(c, "asm_insert", parts=[{"doc": main_path, "tab": "ps1", "body": src["studios"][0]["parts"][1]["body"]}])
    st = r["state"]
    inst = st["assembly"]["instances"][0]
    assert inst["source"]["doc"] == main_path and inst["studio"] == "main" and not inst["missing"]
    h = header(c, r["id"])
    assert sorted(f["type"] for f in h["faces"]) == ["cylinder", "plane", "plane"]   # the pin from the other file
    own = op(c, "asm_insert", studio="ps1")["id"]
    mid = op(c, "asm_add_mate", type="cylindrical", a={"inst": r["id"], "face": face(h, type="cylinder")},
             b={"inst": own, "face": face(header(c, own), type="plane", n=[0, 0, 1])})
    assert mid["solved"] and mate_of(mid["state"], mid["id"])["status"] == "ok"
