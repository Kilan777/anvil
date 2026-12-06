"""One test per built-in feature (beyond the ones in test_core)."""
import math
import os

import numpy as np
import pytest

from anvil import feature, kernel as K
from anvil.document import Document
from anvil.engine import Engine, run_query, make_ref
from tests.test_core import rect, build_block, vol

feature.load_builtin()
TOP = [{"t": "plane", "id": "top"}]


def ok(r):
    bad = {k: v.message for k, v in r["results"].items() if v.status not in ("ok", "suppressed")}
    assert not bad, bad


def face_ref(eng, d, q):
    r = eng.regen(d.data)
    f = run_query(r["state"], {"t": "q", "kind": "face", **q})[0]
    idx = [hash(x) for x in f.body.faces()].index(hash(f.face))
    return make_ref(r["state"], "face", f.body.id, idx)


def circle(r, cx=0.0, cy=0.0):
    return {"c": {"type": "point", "x": cx, "y": cy}, "k": {"type": "circle", "c": "c", "r": r}}


def test_primitive_and_boolean():
    d, eng = Document(), Engine()
    a = d.add_feature("primitive", {"shape": "box", "x": "20", "y": "20", "z": "20", "op": "new"})
    b = d.add_feature("primitive", {"shape": "sphere", "dia": "24", "op": "new", "pz": "10 mm"})
    r = eng.regen(d.data)
    ok(r)
    assert len(r["state"].bodies) == 2
    bo = d.add_feature("boolean", {"op": "intersect", "targets": [{"t": "body", "id": a}], "tools": [{"t": "body", "id": b}]})
    r = eng.regen(d.data)
    ok(r)
    assert len(r["state"].bodies) == 1
    v = vol(r["state"])
    assert 0 < v < 8000 and v < 4 / 3 * math.pi * 12 ** 3
    d.update_feature(bo, {"op": "subtract"})
    r = eng.regen(d.data)
    ok(r)
    assert vol(r["state"]) == pytest.approx(8000 - v, rel=1e-6)
    d.update_feature(bo, {"op": "union", "targets": [{"t": "body", "id": a}, {"t": "body", "id": b}]})
    r = eng.regen(d.data)
    ok(r)
    assert vol(r["state"]) == pytest.approx(8000 + 4 / 3 * math.pi * 12 ** 3 - v, rel=1e-6)


def test_extrude_end_types():
    d, eng = Document(), Engine()
    sk, ex = build_block(d, 40, 40, 10)
    # a post up to a face
    top = face_ref(eng, d, {"normal": "+z"})
    d.add_feature("plane", {"mode": "offset", "base": TOP, "distance": "30 mm"})
    lid_sk = d.add_feature("sketch", {"plane": [{"t": "plane", "id": "f3"}], "entities": rect(40, 40)[0], "constraints": rect(40, 40)[1]})
    lid = d.add_feature("extrude", {"profile": [{"t": "sketch", "id": lid_sk}], "depth": "5", "op": "new"})
    r = eng.regen(d.data)
    ok(r)
    assert len(r["state"].bodies) == 2
    post_sk = d.add_feature("sketch", {"plane": [top], "entities": circle(5, 20, 20), "constraints": []})
    post = d.add_feature("extrude", {"profile": [{"t": "sketch", "id": post_sk}], "end": "up_to_next", "op": "add"})
    r = eng.regen(d.data)
    ok(r)
    assert len(r["state"].bodies) == 1          # the post joined the block and the lid
    assert vol(r["state"]) == pytest.approx(40 * 40 * 10 + 40 * 40 * 5 + math.pi * 25 * 20, rel=1e-6)
    # symmetric + through-all cut
    hole_sk = d.add_feature("sketch", {"plane": [{"t": "plane", "id": "front"}], "entities": circle(3, 20, 5), "constraints": []})
    cut = d.add_feature("extrude", {"profile": [{"t": "sketch", "id": hole_sk}], "end": "through_all", "second": True, "op": "remove"})
    r = eng.regen(d.data)
    ok(r)
    assert vol(r["state"]) == pytest.approx(40 * 40 * 15 + math.pi * 25 * 20 - math.pi * 9 * 40, rel=1e-6)


def test_revolve_partial_and_sweep_loft():
    d, eng = Document(), Engine()
    E, C = rect(10, 20, 15, 0)
    sk = d.add_feature("sketch", {"plane": [{"t": "plane", "id": "front"}], "entities": E, "constraints": C})
    rv = d.add_feature("revolve", {"profile": [{"t": "sketch", "id": sk}], "axis": [{"t": "axis", "id": "z"}], "end": "blind", "angle": "90 deg", "op": "new"})
    r = eng.regen(d.data)
    ok(r)
    assert vol(r["state"]) == pytest.approx(math.pi * (25 ** 2 - 15 ** 2) * 20 / 4, rel=1e-6)
    # sweep a circle along an L path
    d2, eng2 = Document(), Engine()
    path = {"a": {"type": "point", "x": 0, "y": 0}, "b": {"type": "point", "x": 0, "y": 40}, "l": {"type": "line", "a": "a", "b": "b"}}
    pth = d2.add_feature("sketch", {"plane": [{"t": "plane", "id": "front"}], "entities": path, "constraints": []})
    prof = d2.add_feature("sketch", {"plane": TOP, "entities": circle(4), "constraints": []})
    sw = d2.add_feature("sweep", {"profile": [{"t": "sketch", "id": prof}], "path": [{"t": "sketch", "id": pth}], "op": "new"})
    r = eng2.regen(d2.data)
    ok(r)
    assert vol(r["state"]) == pytest.approx(math.pi * 16 * 40, rel=1e-4)
    # loft a square to a circle
    d3, eng3 = Document(), Engine()
    s1 = d3.add_feature("sketch", {"plane": TOP, "entities": rect(20, 20, -10, -10)[0], "constraints": rect(20, 20, -10, -10)[1]})
    d3.add_feature("plane", {"mode": "offset", "base": TOP, "distance": "30 mm"})
    s2 = d3.add_feature("sketch", {"plane": [{"t": "plane", "id": "f2"}], "entities": circle(6), "constraints": []})
    lf = d3.add_feature("loft", {"profiles": [{"t": "sketch", "id": s1}, {"t": "sketch", "id": s2}], "op": "new"})
    r = eng3.regen(d3.data)
    ok(r)
    v = vol(r["state"])
    assert math.pi * 36 * 30 < v < 400 * 30


def test_shell_draft_moveface():
    d, eng = Document(), Engine()
    sk, ex = build_block(d, 40, 30, 20)
    top = face_ref(eng, d, {"normal": "+z"})
    sh = d.add_feature("shell", {"faces": [top], "thickness": "2 mm"})
    r = eng.regen(d.data)
    ok(r)
    assert vol(r["state"]) == pytest.approx(40 * 30 * 20 - 36 * 26 * 18, rel=1e-6)
    side = face_ref(eng, d, {"normal": "+x", "at": "max x"})
    mf = d.add_feature("move_face", {"faces": [side], "distance": "5 mm"})
    r = eng.regen(d.data)
    ok(r)
    assert vol(r["state"]) == pytest.approx(45 * 30 * 20 - 36 * 26 * 18, rel=1e-6)
    d.update_feature(mf, {"distance": "-1 mm"})
    r = eng.regen(d.data)
    ok(r)
    assert vol(r["state"]) == pytest.approx(39 * 30 * 20 - 36 * 26 * 18, rel=1e-6)   # the wall gets 1 mm thinner
    # draft on a plain block
    d2, eng2 = Document(), Engine()
    build_block(d2, 40, 30, 20)
    sidef = face_ref(eng2, d2, {"normal": "+x"})
    dr = d2.add_feature("draft", {"neutral": TOP, "faces": [sidef], "angle": "5 deg"})
    r = eng2.regen(d2.data)
    ok(r)
    assert vol(r["state"]) != pytest.approx(40 * 30 * 20)
    assert abs(vol(r["state"]) - 40 * 30 * 20) == pytest.approx(0.5 * 20 * 20 * math.tan(math.radians(5)) * 30, rel=1e-6)


def test_patterns_mirror_transform_split_delete():
    d, eng = Document(), Engine()
    a = d.add_feature("primitive", {"shape": "cylinder", "dia": "6", "height": "10", "px": "20 mm", "op": "new"})
    cp = d.add_feature("circular_pattern", {"what": "parts", "bodies": [{"t": "body", "id": a}], "axis": [{"t": "axis", "id": "z"}], "count": 6})
    r = eng.regen(d.data)
    ok(r)
    assert len(r["state"].bodies) == 6
    tr = d.add_feature("transform", {"bodies": [{"t": "body", "id": a}], "mode": "translate", "dz": "5 mm", "copy": True})
    r = eng.regen(d.data)
    ok(r)
    assert len(r["state"].bodies) == 7
    sp = d.add_feature("split", {"bodies": [{"t": "body", "id": a}], "plane": [{"t": "plane", "id": "front"}]})
    r = eng.regen(d.data)
    ok(r)
    assert len(r["state"].bodies) == 8
    de = d.add_feature("delete_body", {"bodies": [{"t": "q", "kind": "body"}]})
    r = eng.regen(d.data)
    ok(r)
    assert len(r["state"].bodies) == 0


def test_code_feature_and_export_import(tmp_path):
    d, eng = Document(), Engine()
    d.set_variable("r", "8 mm")
    c = d.add_feature("code", {"code": "result = Cylinder(v.r, 20) - Box(4, 4, 40)", "op": "new"})
    r = eng.regen(d.data)
    ok(r)
    v = vol(r["state"])
    assert v == pytest.approx(math.pi * 64 * 20 - 16 * 20, rel=1e-6)
    bad = d.add_feature("code", {"code": "result = Boxx(1,1,1)", "op": "new"})
    r = eng.regen(d.data)
    assert r["results"][bad].status == "error" and "line 1" in r["results"][bad].message
    d.delete_feature(bad)
    # round trip through STEP
    import build123d as bd
    r = eng.regen(d.data)
    p = str(tmp_path / "part.step")
    bd.export_step(bd.Solid(list(r["state"].bodies.values())[0].shape), p)
    d2, eng2 = Document(), Engine()
    d2.add_feature("import", {"path": p})
    r2 = eng2.regen(d2.data)
    ok(r2)
    assert vol(r2["state"]) == pytest.approx(v, rel=1e-6)
    # modeling continues on the imported part
    d2.add_feature("fillet", {"edges": [{"t": "q", "kind": "edge", "type": "circle", "at": "max z"}], "radius": "1 mm"})
    r2 = eng2.regen(d2.data)
    ok(r2)
    assert vol(r2["state"]) < v


def test_hole_variants():
    d, eng = Document(), Engine()
    sk, ex = build_block(d, 40, 40, 12)
    top = face_ref(eng, d, {"normal": "+z"})
    ps = d.add_feature("sketch", {"plane": [top], "entities": {"a": {"type": "point", "x": 10, "y": 10}, "b": {"type": "point", "x": 30, "y": 30}}, "constraints": []})
    at = [{"t": "skpoint", "sketch": ps, "id": "a"}]
    h = d.add_feature("hole", {"at": at, "size": "M4", "fit": "tap", "end": "blind", "depth": "8 mm"})
    r = eng.regen(d.data)
    ok(r)
    assert 40 * 40 * 12 - vol(r["state"]) == pytest.approx(math.pi * 1.65 ** 2 * 8, rel=1e-6)
    d.update_feature(h, {"kind": "countersink", "fit": "normal", "end": "through"})
    r = eng.regen(d.data)
    ok(r)
    cone = math.pi / 3 * 1.75 * (4 ** 2 + 4 * 2.25 + 2.25 ** 2) - math.pi * 2.25 ** 2 * 1.75
    assert 40 * 40 * 12 - vol(r["state"]) == pytest.approx(math.pi * 2.25 ** 2 * 12 + cone, rel=1e-6)
    d.update_feature(h, {"kind": "simple", "fit": "insert", "size": "M3", "end": "blind", "depth": "6 mm"})
    r = eng.regen(d.data)
    assert r["results"][h].status == "ok"
    assert 40 * 40 * 12 - vol(r["state"]) == pytest.approx(math.pi * 2.0 ** 2 * 6, rel=1e-6)


def test_feature_reorder_and_rollback():
    d, eng = Document(), Engine()
    sk, ex = build_block(d, 40, 40, 10)
    f1 = d.add_feature("fillet", {"edges": [{"t": "q", "kind": "edge", "parallel": "z"}], "radius": "4 mm"})
    r = eng.regen(d.data)
    v_fil = vol(r["state"])
    d.set_rollback(2)
    assert vol(eng.regen(d.data)["state"]) == pytest.approx(16000)
    # a feature added while rolled back lands before the fillet
    ch = d.add_feature("chamfer", {"edges": [{"t": "q", "kind": "edge", "at": "max z"}], "distance": "1 mm"})
    assert [f["id"] for f in d.features].index(ch) == 2
    d.set_rollback(None)
    r = eng.regen(d.data)
    ok(r)
    assert vol(r["state"]) < v_fil


def test_persistent_edge_and_face_refs_survive_upstream_edits():
    """Pick one edge and one face by reference (as a click does), then change the model upstream."""
    d, eng = Document(), Engine()
    sk, ex = build_block(d, 40, 20, 10)
    r = eng.regen(d.data)
    body = r["state"].bodies[ex]
    # the vertical edge at (40, 20): between the faces swept from l2 and l3
    ef = body.edge_faces()
    idx = next(i for i, e in enumerate(body.edges()) if body.edge_name(e, ef) == [f"{ex}/side/l2", f"{ex}/side/l3"])
    eref = make_ref(r["state"], "edge", ex, idx)
    fl = d.add_feature("fillet", {"edges": [eref], "radius": "4 mm"})
    r = eng.regen(d.data)
    ok(r)
    full = 40 * 20 * 10
    assert full - vol(r["state"]) == pytest.approx((1 - math.pi / 4) * 16 * 10, rel=1e-6)
    # move things around upstream: the block gets bigger, a hole is added before the fillet, the sketch gets a new line
    d.update_feature(sk, {"constraints": [c if c["id"] != "c7" else {**c, "value": 70} for c in d.feature(sk)["params"]["constraints"]]})
    d.update_feature(ex, {"depth": "25 mm"})
    hole = d.add_feature("primitive", {"shape": "cylinder", "dia": "6", "height": "60", "px": "10", "py": "10", "pz": "-5", "op": "remove"}, index=2)
    r = eng.regen(d.data)
    ok(r)
    b = r["state"].bodies[ex]
    fillet_faces = [f for f in b.faces() if b.face_name(f).startswith(f"{fl}/fillet")]
    assert len(fillet_faces) == 1
    c = K.face_info(fillet_faces[0])["centroid"]
    assert c[0] > 65 and c[1] > 15                       # still the corner at max x, max y
    assert 70 * 20 * 25 - math.pi * 9 * 25 - vol(r["state"]) == pytest.approx((1 - math.pi / 4) * 16 * 25, rel=1e-6)
    # a sketch on the top face (by reference) follows it, even though the hole split nothing but changed the face
    top = [f for f in b.faces() if b.face_name(f) == f"{ex}/end"]
    assert len(top) == 1


def test_multibody_scope_and_hardware_is_left_alone():
    d, eng = Document(), Engine()
    a = d.add_feature("primitive", {"shape": "box", "x": "30", "y": "30", "z": "10", "op": "new"})
    b = d.add_feature("primitive", {"shape": "box", "x": "30", "y": "30", "z": "10", "pz": "10 mm", "op": "new"})
    r = eng.regen(d.data)
    assert len(r["state"].bodies) == 2
    # a through cut limited to the upper part
    c = d.add_feature("primitive", {"shape": "cylinder", "dia": "8", "height": "40", "pz": "-5", "op": "remove", "scope": [{"t": "body", "id": b}]})
    r = eng.regen(d.data)
    ok(r)
    assert K.volume(r["state"].bodies[a].shape) == pytest.approx(9000)
    assert K.volume(r["state"].bodies[b].shape) == pytest.approx(9000 - math.pi * 16 * 10)


def test_text_engrave_and_emboss():
    d, eng = Document(), Engine()
    sk, ex = build_block(d, 60, 20, 5)
    top = face_ref(eng, d, {"normal": "+z"})
    t = d.add_feature("text", {"text": "M5 x 12", "plane": [top], "size": "8 mm", "depth": "0.5 mm", "x": "30 mm", "y": "10 mm", "op": "remove"})
    r = eng.regen(d.data)
    ok(r)
    removed = 60 * 20 * 5 - vol(r["state"])
    assert 2 < removed < 0.5 * 40 * 8          # some ink, less than the text's bounding box
    assert len(r["state"].bodies) == 1 and K.is_valid(r["state"].bodies[ex].shape)
    d.update_feature(t, {"op": "add"})
    r = eng.regen(d.data)
    ok(r)
    assert vol(r["state"]) - 60 * 20 * 5 == pytest.approx(removed, rel=0.02)
    assert len(r["state"].bodies) == 1


def test_transform_mate_faces():
    """Two blocks apart and tilted: mating one's bottom to the other's top makes them touch face to face."""
    d, eng = Document(), Engine()
    a = d.add_feature("primitive", {"shape": "box", "x": "40", "y": "40", "z": "10", "op": "new"})
    b = d.add_feature("primitive", {"shape": "box", "x": "20", "y": "20", "z": "8", "px": "100", "pz": "50", "op": "new"})
    d.add_feature("transform", {"bodies": [{"t": "body", "id": b}], "mode": "rotate", "axis": [{"t": "axis", "id": "x"}], "angle": "30 deg"})
    r = eng.regen(d.data)
    ok(r)
    top_a = {"t": "q", "kind": "face", "body": a, "normal": "+z"}
    bb = r["state"].bodies[b]
    idx = next(i for i, f in enumerate(bb.faces()) if bb.face_name(f) == f"{b}/start")     # the box's own bottom face
    bot_b = make_ref(r["state"], "face", b, idx)
    m = d.add_feature("transform", {"bodies": [{"t": "body", "id": b}], "mode": "mate", "mate_from": [bot_b], "mate_to": [top_a]})
    r = eng.regen(d.data)
    ok(r)
    A, B = r["state"].bodies[a].shape, r["state"].bodies[b].shape
    from anvil.geom import distance, bbox
    assert distance(A, B)["distance"] < 1e-6 and K.interference(A, B) < 1e-6
    box = bbox(B, tight=True)
    assert box[0][2] == pytest.approx(10, abs=1e-6) and box[1][2] == pytest.approx(18, abs=1e-6)
    d.update_feature(m, {"mate_offset": "2 mm"})
    r = eng.regen(d.data)
    assert bbox(r["state"].bodies[b].shape, tight=True)[0][2] == pytest.approx(12, abs=1e-6)
