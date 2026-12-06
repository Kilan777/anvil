"""End-to-end tests of the modeling core (no server, no UI)."""
import math

import numpy as np
import pytest

from anvil import feature, kernel as K
from anvil.document import Document
from anvil.engine import Engine

feature.load_builtin()


def rect(w, h, x0=0.0, y0=0.0, dims=True):
    """A fully-constrained rectangle sketch (entities, constraints)."""
    E = {"p1": {"type": "point", "x": x0, "y": y0}, "p2": {"type": "point", "x": x0 + 1, "y": y0},
         "p3": {"type": "point", "x": x0 + 1, "y": y0 + 1}, "p4": {"type": "point", "x": x0, "y": y0 + 1},
         "l1": {"type": "line", "a": "p1", "b": "p2"}, "l2": {"type": "line", "a": "p2", "b": "p3"},
         "l3": {"type": "line", "a": "p3", "b": "p4"}, "l4": {"type": "line", "a": "p4", "b": "p1"}}
    C = [{"id": "c1", "type": "horizontal", "a": "l1"}, {"id": "c2", "type": "horizontal", "a": "l3"},
         {"id": "c3", "type": "vertical", "a": "l2"}, {"id": "c4", "type": "vertical", "a": "l4"},
         {"id": "c5", "type": "hdistance", "a": "O", "b": "p1", "value": str(x0), "sign": 1},
         {"id": "c6", "type": "vdistance", "a": "O", "b": "p1", "value": str(y0), "sign": 1},
         {"id": "c7", "type": "length", "a": "l1", "value": w}, {"id": "c8", "type": "length", "a": "l2", "value": h}]
    return E, C


def model():
    d = Document()
    eng = Engine()
    return d, eng


def vol(state, bid=None):
    bs = list(state.bodies.values())
    b = state.bodies[bid] if bid else bs[0]
    return K.volume(b.shape)


def test_block_with_variables_and_regen_cache():
    d, eng = model()
    d.set_variable("w", "40 mm")
    d.set_variable("h", "#w / 2")
    E, C = rect("#w", "#h")
    sk = d.add_feature("sketch", {"plane": [{"t": "plane", "id": "top"}], "entities": E, "constraints": C})
    ex = d.add_feature("extrude", {"profile": [{"t": "sketch", "id": sk}], "depth": "10 mm", "op": "new"})
    r = eng.regen(d.data)
    assert r["results"][sk].status == "ok", r["results"][sk].message
    assert r["results"][ex].status == "ok", r["results"][ex].message
    assert r["state"].solved[sk]["dof"] == 0
    assert vol(r["state"]) == pytest.approx(40 * 20 * 10)
    d.set_variable("w", "60 mm")
    r = eng.regen(d.data)
    assert vol(r["state"]) == pytest.approx(60 * 30 * 10)
    # cached second regen is quick
    r2 = eng.regen(d.data)
    assert r2["ms"] < 50          # a cache hit (normally well under 1 ms)


def build_block(d, w=40, h=20, t=10):
    E, C = rect(w, h)
    sk = d.add_feature("sketch", {"plane": [{"t": "plane", "id": "top"}], "entities": E, "constraints": C})
    ex = d.add_feature("extrude", {"profile": [{"t": "sketch", "id": sk}], "depth": f"{t} mm", "op": "new"})
    return sk, ex


def test_fillet_by_query_and_persistent_refs():
    d, eng = model()
    sk, ex = build_block(d)
    fl = d.add_feature("fillet", {"edges": [{"t": "q", "kind": "edge", "parallel": "z"}], "radius": "3 mm"})
    r = eng.regen(d.data)
    assert r["results"][fl].status == "ok", r["results"][fl].message
    v = vol(r["state"])
    assert v == pytest.approx(40 * 20 * 10 - (4 - math.pi) * 9 * 10, rel=1e-6)
    # a hole on the top face, placed through a persistent face reference, survives a size change
    top = [x for x in __import__("anvil.engine", fromlist=["x"]).run_query(r["state"], {"t": "q", "kind": "face", "normal": "+z"})][0]
    from anvil import engine as E
    body = top.body
    idx = [hash(f) for f in body.faces()].index(hash(top.face))
    ref = E.make_ref(r["state"], "face", body.id, idx)
    assert ref["name"] == f"{ex}/end"
    sk2 = d.add_feature("sketch", {"plane": [ref], "entities": {"c": {"type": "point", "x": 10, "y": 10}}, "constraints": [
        {"id": "a", "type": "hdistance", "a": "O", "b": "c", "value": "10", "sign": 1}, {"id": "b", "type": "vdistance", "a": "O", "b": "c", "value": "10", "sign": 1}]})
    ho = d.add_feature("hole", {"at": [{"t": "skpoint", "sketch": sk2, "id": "c"}], "size": "M5", "fit": "normal"})
    r = eng.regen(d.data)
    assert r["results"][ho].status == "ok", r["results"][ho].message
    assert vol(r["state"]) == pytest.approx(v - math.pi * 2.75 ** 2 * 10, rel=1e-6)
    d.update_feature(ex, {"depth": "25 mm"})
    r = eng.regen(d.data)
    assert all(x.status == "ok" for x in r["results"].values()), {k: x.message for k, x in r["results"].items()}
    # sketch followed the top face up
    assert r["state"].sketches[sk2].plane.origin[2] == pytest.approx(25)


def test_boolean_ops_and_patterns():
    d, eng = model()
    sk, ex = build_block(d, 40, 40, 5)
    E2 = {"c": {"type": "point", "x": 8, "y": 8}, "k": {"type": "circle", "c": "c", "r": 3}}
    sk2 = d.add_feature("sketch", {"plane": [{"t": "plane", "id": "top"}], "entities": E2, "constraints": []})
    cut = d.add_feature("extrude", {"profile": [{"t": "sketch", "id": sk2}], "end": "through_all", "op": "remove"})
    pat = d.add_feature("linear_pattern", {"what": "features", "features": [cut], "direction": [{"t": "axis", "id": "x"}],
                                           "spacing": "12 mm", "count": 3, "second": True,
                                           "direction2": [{"t": "axis", "id": "y"}], "spacing2": "12 mm", "count2": 3})
    r = eng.regen(d.data)
    assert all(x.status == "ok" for x in r["results"].values()), {k: x.message for k, x in r["results"].items()}
    assert vol(r["state"]) == pytest.approx(40 * 40 * 5 - 9 * math.pi * 9 * 5, rel=1e-6)
    # mirror the part into a new part, then union
    mi = d.add_feature("mirror", {"what": "parts", "bodies": [{"t": "body", "id": ex}], "plane": [{"t": "plane", "id": "right"}], "op": "add"})
    r = eng.regen(d.data)
    assert r["results"][mi].status == "ok", r["results"][mi].message
    assert len(r["state"].bodies) == 1
    assert vol(r["state"]) == pytest.approx(2 * (40 * 40 * 5 - 9 * math.pi * 9 * 5), rel=1e-6)


def test_revolve_shell_chamfer():
    d, eng = model()
    E, C = rect(10, 30, 5, 0)
    sk = d.add_feature("sketch", {"plane": [{"t": "plane", "id": "front"}], "entities": E, "constraints": C})
    rv = d.add_feature("revolve", {"profile": [{"t": "sketch", "id": sk}], "axis": [{"t": "axis", "id": "z"}], "op": "new"})
    r = eng.regen(d.data)
    assert r["results"][rv].status == "ok", r["results"][rv].message
    assert vol(r["state"]) == pytest.approx(math.pi * (15 ** 2 - 5 ** 2) * 30, rel=1e-6)
    ch = d.add_feature("chamfer", {"edges": [{"t": "q", "kind": "edge", "type": "circle", "radius": 15, "at": "max z"}], "distance": "1 mm"})
    r = eng.regen(d.data)
    assert r["results"][ch].status == "ok", r["results"][ch].message
    assert vol(r["state"]) < math.pi * (15 ** 2 - 5 ** 2) * 30


def test_error_does_not_break_later_features():
    d, eng = model()
    sk, ex = build_block(d)
    bad = d.add_feature("fillet", {"edges": [{"t": "q", "kind": "edge", "parallel": "z"}], "radius": "50 mm"})
    ok = d.add_feature("chamfer", {"edges": [{"t": "q", "kind": "edge", "at": "max z", "type": "line"}], "distance": "1 mm"})
    r = eng.regen(d.data)
    assert r["results"][bad].status == "error"
    assert r["results"][ok].status == "ok", r["results"][ok].message


def test_undo_redo():
    d, eng = model()
    sk, ex = build_block(d)
    d.update_feature(ex, {"depth": "30 mm"})
    assert vol(eng.regen(d.data)["state"]) == pytest.approx(40 * 20 * 30)
    d.undo()
    assert vol(eng.regen(d.data)["state"]) == pytest.approx(40 * 20 * 10)
    d.redo()
    assert vol(eng.regen(d.data)["state"]) == pytest.approx(40 * 20 * 30)
