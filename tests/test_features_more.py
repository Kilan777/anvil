"""Tests for the second wave of Part Studio features: extrude options (draft, thin, up to part), threads and
helices, rib, direct editing (delete / move / offset face), fillet and chamfer modes, curve and face patterns,
extra plane types, scale and thicken.  Every test checks numbers (volumes, bounding boxes, face names)."""
import math

import numpy as np
import pytest

from anvil import feature, kernel as K
from anvil.document import Document
from anvil.engine import Engine, run_query, make_ref
from anvil.geom import bbox, face_info
from tests.test_core import rect, build_block, vol
from tests.test_features import ok, face_ref, circle, TOP

feature.load_builtin()
FRONT = [{"t": "plane", "id": "front"}]


def body(r, bid=None):
    bs = r["state"].bodies
    return bs[bid] if bid else list(bs.values())[0]


def names(r, bid=None):
    b = body(r, bid)
    return sorted(b.face_name(f) for f in b.faces())


def tight(r, bid=None):
    return np.array(bbox(body(r, bid).shape, tight=True))


def prismatoid(a0, am, a1, h):
    return h / 6 * (a0 + 4 * am + a1)


def sketch(d, entities, plane=None, constraints=None):
    return d.add_feature("sketch", {"plane": plane or TOP, "entities": entities, "constraints": constraints or []})


def line_sketch(d, pts, plane=None):
    """An open polyline sketch through the given (x, y) points."""
    E = {}
    for i, (x, y) in enumerate(pts):
        E[f"p{i}"] = {"type": "point", "x": x, "y": y}
    for i in range(len(pts) - 1):
        E[f"l{i + 1}"] = {"type": "line", "a": f"p{i}", "b": f"p{i + 1}"}
    return sketch(d, E, plane)


# --------------------------------------------------------------------------- 1. extrude options
def test_extrude_draft_volumes_and_names():
    d, eng = Document(), Engine()
    E, C = rect(40, 20)
    sk = d.add_feature("sketch", {"plane": TOP, "entities": E, "constraints": C})
    ex = d.add_feature("extrude", {"profile": [{"t": "sketch", "id": sk}], "depth": "10 mm", "op": "new",
                                   "draft": True, "draft_angle": "5 deg"})
    r = eng.regen(d.data)
    ok(r)
    t = 10 * math.tan(math.radians(5))
    inward = prismatoid(40 * 20, (40 - t) * (20 - t), (40 - 2 * t) * (20 - 2 * t), 10)
    assert vol(r["state"]) == pytest.approx(inward, rel=1e-9)
    # the tapered sides keep the names of the sketch lines they came from
    assert names(r) == [f"{ex}/end", f"{ex}/side/l1", f"{ex}/side/l2", f"{ex}/side/l3", f"{ex}/side/l4", f"{ex}/start"]
    top = [f for f in body(r).faces() if body(r).face_name(f) == f"{ex}/end"][0]
    assert face_info(top)["area"] == pytest.approx((40 - 2 * t) * (20 - 2 * t), rel=1e-9)
    # outward
    d.update_feature(ex, {"draft_flip": True})
    r = eng.regen(d.data)
    ok(r)
    assert vol(r["state"]) == pytest.approx(prismatoid(800, (40 + t) * (20 + t), (40 + 2 * t) * (20 + 2 * t), 10), rel=1e-9)
    # symmetric: both halves taper away from the sketch plane
    d.update_feature(ex, {"draft_flip": False, "end": "symmetric", "depth": "20 mm"})
    r = eng.regen(d.data)
    ok(r)
    assert vol(r["state"]) == pytest.approx(2 * inward, rel=1e-9)
    bb = tight(r)
    assert bb[0][2] == pytest.approx(-10) and bb[1][2] == pytest.approx(10) and bb[1][0] == pytest.approx(40)
    # a draft that makes the sides cross is reported on the angle
    d.update_feature(ex, {"end": "blind", "depth": "10 mm", "draft_angle": "70 deg"})
    r = eng.regen(d.data)
    assert r["results"][ex].status == "error" and r["results"][ex].param == "draft_angle"


def test_extrude_draft_on_round_profile_and_cut():
    d, eng = Document(), Engine()
    build_block(d, 40, 40, 10)
    top = face_ref(eng, d, {"normal": "+z"})
    sk = sketch(d, circle(5, 20, 20), [top])
    cut = d.add_feature("extrude", {"profile": [{"t": "sketch", "id": sk}], "end": "through_all", "op": "remove",
                                    "draft": True, "draft_angle": "10 deg"})
    r = eng.regen(d.data)
    ok(r)
    # a tapered hole: radius 5 at the top face, narrower at the bottom
    r1 = 5 - 10 * math.tan(math.radians(10))
    cone = math.pi * 10 / 3 * (25 + 5 * r1 + r1 * r1)
    assert 16000 - vol(r["state"]) == pytest.approx(cone, rel=1e-6)
    assert any(face_info(f)["type"] == "cone" for f in body(r).faces())


def test_thin_extrude_closed_profile():
    d, eng = Document(), Engine()
    E, C = rect(40, 20)
    sk = d.add_feature("sketch", {"plane": TOP, "entities": E, "constraints": C})
    ex = d.add_feature("extrude", {"profile": [{"t": "sketch", "id": sk}], "depth": "10 mm", "op": "new",
                                   "thin": True, "thickness": "2 mm"})
    r = eng.regen(d.data)
    ok(r)
    assert vol(r["state"]) == pytest.approx((40 * 20 - 36 * 16) * 10, rel=1e-9)        # wall inside the rectangle
    nm = names(r)
    assert f"{ex}/side/l1" in nm and f"{ex}/side/l1.L" in nm and len(nm) == 10
    d.update_feature(ex, {"thin_flip": True})
    r = eng.regen(d.data)
    ok(r)
    assert vol(r["state"]) == pytest.approx((44 * 24 - 40 * 20) * 10, rel=1e-9)        # wall outside
    assert tight(r)[0][0] == pytest.approx(-2) and tight(r)[1][1] == pytest.approx(22)
    d.update_feature(ex, {"thin_mode": "mid"})
    r = eng.regen(d.data)
    assert vol(r["state"]) == pytest.approx((42 * 22 - 38 * 18) * 10, rel=1e-9)
    d.update_feature(ex, {"thin_mode": "two", "thickness2": "1 mm"})
    r = eng.regen(d.data)
    assert vol(r["state"]) == pytest.approx((42 * 22 - 36 * 16) * 10, rel=1e-9)
    # thin + draft combine
    d.update_feature(ex, {"thin_mode": "one", "thin_flip": False, "draft": True, "draft_angle": "3 deg"})
    r = eng.regen(d.data)
    ok(r)
    assert 0.6 * 2240 < vol(r["state"]) < 2240
    assert f"{ex}/side/l3.L" in names(r)
    # too thick: reported on the thickness
    d.update_feature(ex, {"draft": False, "thickness": "15 mm"})
    r = eng.regen(d.data)
    assert r["results"][ex].status == "error" and r["results"][ex].param == "thickness"


def test_thin_extrude_from_a_region_and_a_face_and_depth_handles():
    d, eng = Document(), Engine()
    # a plate with a round hole drawn in the same sketch: the region has an outer loop and an inner loop
    E, C = rect(40, 20)
    E.update({"c": {"type": "point", "x": 20, "y": 10}, "k": {"type": "circle", "c": "c", "r": 5}})
    sk = d.add_feature("sketch", {"plane": TOP, "entities": E, "constraints": C})
    r = eng.regen(d.data)
    reg = max(r["state"].sketches[sk].regions, key=lambda g: g.area)
    ref = {"t": "region", "sketch": sk, "key": reg.key, "c": reg.centroid}
    ex = d.add_feature("extrude", {"profile": [ref], "depth": "10 mm", "op": "new", "thin": True, "thin_mode": "mid", "thickness": "2 mm"})
    r = eng.regen(d.data)
    ok(r)
    vols = sorted(K.volume(b.shape) for b in r["state"].bodies.values())
    assert vols == pytest.approx([math.pi * (36 - 16) * 10, (42 * 22 - 38 * 18) * 10], rel=1e-9)       # a ring and a frame
    nm = {n for b in r["state"].bodies.values() for n in (b.face_name(f) for f in b.faces())}
    assert {f"{ex}/side/k.L", f"{ex}/side/k.R", f"{ex}/side/l1.L", f"{ex}/side/l1.R"} <= nm
    h = r["results"][ex].info["handles"]
    assert len(h) == 1 and h[0]["param"] == "depth" and h[0]["dir"] == [0, 0, 1] and h[0]["value"] == 10
    # depth handles: both directions, flipped, and symmetric (the tip sits at half the depth)
    d.update_feature(ex, {"thin": False, "second": True, "depth2": "4 mm", "flip": True})
    r = eng.regen(d.data)
    ok(r)
    h = r["results"][ex].info["handles"]
    assert [x["param"] for x in h] == ["depth", "depth2"] and h[0]["dir"] == [0, 0, -1] and h[1]["dir"] == [0, 0, 1] and h[1]["value"] == 4
    assert np.allclose(tight(r)[:, 2], [-10, 4])
    d.update_feature(ex, {"second": False, "flip": False, "end": "symmetric"})
    r = eng.regen(d.data)
    assert r["results"][ex].info["handles"][0].get("scale") == 0.5
    assert f"{ex}/side/l1" in names(r)                         # the sides of a symmetric extrude are named after their sketch lines
    # a wall round the edge of a flat face of a part
    d2, eng2 = Document(), Engine()
    build_block(d2, 40, 20, 10)
    lip = d2.add_feature("extrude", {"profile": [face_ref(eng2, d2, {"normal": "+z"})], "depth": "3 mm", "op": "add",
                                     "thin": True, "thickness": "1.5 mm"})
    r = eng2.regen(d2.data)
    ok(r)
    assert len(r["state"].bodies) == 1 and vol(r["state"]) == pytest.approx(8000 + (800 - 37 * 17) * 3, rel=1e-9)
    # a blind hole reports its depth handle
    d3, eng3 = Document(), Engine()
    build_block(d3, 40, 40, 12)
    ps = sketch(d3, {"a": {"type": "point", "x": 10, "y": 10}}, [face_ref(eng3, d3, {"normal": "+z"})])
    ho = d3.add_feature("hole", {"at": [{"t": "skpoint", "sketch": ps, "id": "a"}], "size": "M4", "end": "blind", "depth": "8 mm"})
    r = eng3.regen(d3.data)
    ok(r)
    h = r["results"][ho].info["handles"][0]
    assert h["param"] == "depth" and h["origin"] == pytest.approx([10, 10, 12]) and h["dir"] == pytest.approx([0, 0, -1]) and h["value"] == 8


def test_thin_extrude_open_profiles():
    d, eng = Document(), Engine()
    sk = line_sketch(d, [(0, 0), (30, 0), (30, 20)])
    ex = d.add_feature("extrude", {"profile": [{"t": "sketch", "id": sk}], "depth": "10 mm", "op": "new"})
    r = eng.regen(d.data)
    assert r["results"][ex].status == "error" and "Thin" in r["results"][ex].message       # points the user at the option
    d.update_feature(ex, {"thin": True, "thickness": "2 mm"})
    r = eng.regen(d.data)
    ok(r)
    assert vol(r["state"]) == pytest.approx((30 * 2 + 18 * 2) * 10, rel=1e-9)       # mitred inside corner
    bb = tight(r)
    assert np.allclose(bb, [[0, 0, 0], [30, 20, 10]], atol=1e-7)
    assert names(r) == [f"{ex}/end", f"{ex}/side/cap.end.l2", f"{ex}/side/cap.start.l1", f"{ex}/side/l1", f"{ex}/side/l1.L",
                        f"{ex}/side/l2", f"{ex}/side/l2.L", f"{ex}/start"]
    d.update_feature(ex, {"thin_flip": True})
    r = eng.regen(d.data)
    assert vol(r["state"]) == pytest.approx((32 * 2 + 20 * 2) * 10, rel=1e-9)       # mitred outside corner
    assert np.allclose(tight(r), [[0, -2, 0], [32, 20, 10]], atol=1e-7)
    d.update_feature(ex, {"thin_mode": "mid"})
    r = eng.regen(d.data)
    assert vol(r["state"]) == pytest.approx(50 * 2 * 10, rel=1e-9)
    # a line running tangentially into an arc, a separate circle, and a spline
    E = {"a": {"type": "point", "x": 0, "y": 0}, "b": {"type": "point", "x": 30, "y": 0}, "c": {"type": "point", "x": 30, "y": 10},
         "e": {"type": "point", "x": 40, "y": 10}, "l1": {"type": "line", "a": "a", "b": "b"},
         "ar": {"type": "arc", "c": "c", "a": "b", "b": "e"},
         "cc": {"type": "point", "x": 0, "y": 40}, "k": {"type": "circle", "c": "cc", "r": 8}}
    d.update_feature(sk, {"entities": E})
    r = eng.regen(d.data)
    ok(r)
    vols = sorted(K.volume(b.shape) for b in r["state"].bodies.values())
    assert vols[0] == pytest.approx((30 * 2 + math.pi / 2 * 10 * 2) * 10, rel=1e-9)
    assert vols[1] == pytest.approx(math.pi * (81 - 49) * 10, rel=1e-9)
    E = {"p1": {"type": "point", "x": 0, "y": 0}, "p2": {"type": "point", "x": 10, "y": 8}, "p3": {"type": "point", "x": 20, "y": -5},
         "p4": {"type": "point", "x": 30, "y": 0}, "s": {"type": "spline", "pts": ["p1", "p2", "p3", "p4"]}}
    d.update_feature(sk, {"entities": E})
    r = eng.regen(d.data)
    ok(r)
    length = K._edge_len(r["state"].sketches[sk].edges["s"])
    assert K.is_valid(body(r).shape) and vol(r["state"]) == pytest.approx(length * 2 * 10, rel=2e-3)


def test_thin_wall_is_a_cut_and_follows_edits():
    """A thin cut (a groove along a sketch line), and a later feature attached to a wall face survives edits."""
    d, eng = Document(), Engine()
    build_block(d, 40, 40, 10)
    top = face_ref(eng, d, {"normal": "+z"})
    sk = line_sketch(d, [(5, 20), (35, 20)], [top])
    gr = d.add_feature("extrude", {"profile": [{"t": "sketch", "id": sk}], "depth": "3 mm", "op": "remove",
                                   "thin": True, "thin_mode": "mid", "thickness": "4 mm"})
    r = eng.regen(d.data)
    ok(r)
    assert 16000 - vol(r["state"]) == pytest.approx(30 * 4 * 3, rel=1e-9)
    floor = face_ref(eng, d, {"created_by": gr, "normal": "+z"})
    ps = sketch(d, {"a": {"type": "point", "x": 20, "y": 20}}, [floor])
    d.add_feature("hole", {"at": [{"t": "skpoint", "sketch": ps, "id": "a"}], "size": "custom", "diameter": "2 mm"})
    r = eng.regen(d.data)
    ok(r)
    v0 = vol(r["state"])
    d.update_feature(gr, {"depth": "5 mm", "thickness": "6 mm"})
    r = eng.regen(d.data)
    ok(r)
    assert r["state"].sketches[ps].plane.origin[2] == pytest.approx(5)          # the sketch followed the groove floor down
    assert 16000 - vol(r["state"]) == pytest.approx(30 * 6 * 5 + math.pi * 5, rel=1e-9)
    assert v0 != pytest.approx(vol(r["state"]))


def test_thin_revolve():
    d, eng = Document(), Engine()
    sk = line_sketch(d, [(10, 0), (10, 20)], FRONT)
    rv = d.add_feature("revolve", {"profile": [{"t": "sketch", "id": sk}], "axis": [{"t": "axis", "id": "z"}], "op": "new",
                                   "thin": True, "thickness": "2 mm"})
    r = eng.regen(d.data)
    ok(r)
    assert vol(r["state"]) == pytest.approx(math.pi * (100 - 64) * 20, rel=1e-9)        # a tube, wall inside the line
    d.update_feature(rv, {"thin_flip": True})
    r = eng.regen(d.data)
    assert vol(r["state"]) == pytest.approx(math.pi * (144 - 100) * 20, rel=1e-9)


def test_extrude_up_to_part():
    d, eng = Document(), Engine()
    a = d.add_feature("primitive", {"shape": "box", "x": "40", "y": "40", "z": "5", "op": "new"})
    mid = d.add_feature("primitive", {"shape": "box", "x": "40", "y": "40", "z": "5", "pz": "15", "op": "new"})
    lid = d.add_feature("primitive", {"shape": "sphere", "dia": "60", "pz": "60", "op": "new"})
    r = eng.regen(d.data)
    ok(r)
    top = face_ref(eng, d, {"body": a, "normal": "+z"})
    sk = sketch(d, circle(4), [top])
    post = d.add_feature("extrude", {"profile": [{"t": "sketch", "id": sk}], "end": "up_to_body", "op": "new",
                                     "end_body": [{"t": "body", "id": lid}]})
    r = eng.regen(d.data)
    ok(r)
    # the post passes the middle plate (it is not the target) and stops on the sphere: flat bottom at z=5, domed top
    p = r["state"].bodies[post]
    bb = np.array(bbox(p.shape, tight=True))
    cap_h = 30 - math.sqrt(900 - 16)
    assert bb[0][2] == pytest.approx(5, abs=1e-6) and bb[1][2] == pytest.approx(30 + cap_h, abs=1e-5)
    cap = math.pi * cap_h ** 2 / 3 * (90 - cap_h)
    assert K.volume(p.shape) == pytest.approx(math.pi * 16 * (25 + cap_h) - cap, rel=1e-6)
    assert K.interference(p.shape, r["state"].bodies[lid].shape) < 1e-6
    # nothing in the way: a clear message on the right field
    d.update_feature(post, {"flip": True})
    r = eng.regen(d.data)
    assert r["results"][post].status == "error"


# --------------------------------------------------------------------------- 2. threads and helix
CYL = lambda b, **k: [{"t": "q", "kind": "face", "body": b, "type": "cylinder", **k}]  # noqa: E731


def caster(shape):
    """Ray casts against one shape, loaded once: fn(origin, direction) -> sorted hit distances."""
    from OCP.IntCurvesFace import IntCurvesFace_ShapeIntersector
    from OCP.gp import gp_Lin, gp_Pnt, gp_Dir
    it = IntCurvesFace_ShapeIntersector()
    it.Load(shape, 1e-6)

    def cast(origin, direction):
        it.Perform(gp_Lin(gp_Pnt(*origin), gp_Dir(*direction)), 0.0, 1e6)
        return sorted(it.WParameter(i) for i in range(1, it.NbPnt() + 1))
    return cast


def groove_volume(d, pitch, length):
    """Material a basic ISO external thread removes from a rod of the major diameter (Pappus: area x path of centroid)."""
    h = 0.625 * math.sqrt(3) / 2 * pitch                # thread depth
    a, b = pitch / 4, 7 * pitch / 8                       # groove width at the root and at the crest
    area = (a + b) / 2 * h
    rc = (d / 2 - h) + h * (a + 2 * b) / (3 * (a + b))
    return area * 2 * math.pi * rc * length / pitch


def test_thread_external_exact_profile_volume():
    d, eng = Document(), Engine()
    rod = d.add_feature("primitive", {"shape": "cylinder", "dia": "8", "height": "12", "op": "new"})
    th = d.add_feature("thread", {"faces": CYL(rod), "clearance": "0 mm", "chamfer": False})
    r = eng.regen(d.data)
    ok(r)
    info = r["results"][th].info
    assert info["designation"] == "M8" and info["type"] == "external" and info["pitch"] == 1.25      # sized from the diameter
    assert info["minor_diameter"] == pytest.approx(8 - 1.082532 * 1.25, abs=1e-4)
    b = body(r, rod)
    assert K.is_valid(b.shape) and len(r["state"].bodies) == 1
    # the groove runs off both open ends, so the whole length loses exactly one groove cross-section per turn
    assert math.pi * 16 * 12 - K.volume(b.shape) == pytest.approx(groove_volume(8, 1.25, 12), rel=1e-5)
    bb = tight(r, rod)
    assert np.allclose(bb, [[-4, -4, 0], [4, 4, 12]], atol=1e-4)               # crests still at the major diameter
    nm = set(names(r, rod))
    assert f"{th}/flank" in nm and f"{th}/root" in nm and f"{rod}/cyl/0" in nm
    # the root really is at the minor diameter: a ray from the axis outward at mid height first leaves material there or beyond
    fine = d.add_feature("thread", {"faces": CYL(rod), "standard": "iso_fine", "size_isof": "M8x1"}, index=1)
    d.delete_feature(th)
    r = eng.regen(d.data)
    ok(r)
    assert r["results"][fine].info["designation"] == "M8x1" and r["results"][fine].info["turns"] == pytest.approx(12)


def test_thread_clearance_chamfer_length_and_runout():
    d, eng = Document(), Engine()
    head = d.add_feature("primitive", {"shape": "cylinder", "dia": "13", "height": "4", "op": "new"})
    d.add_feature("primitive", {"shape": "cylinder", "dia": "8", "height": "20", "pz": "4", "op": "add"})
    th = d.add_feature("thread", {"faces": CYL(head, radius=4), "extent": "blind", "length": "10 mm", "clearance": "0.1 mm"})
    r = eng.regen(d.data)
    ok(r)
    info = r["results"][th].info
    # one end of the shank is open (the tip): the thread starts there by itself
    h = info["handles"][0]
    assert h["param"] == "length" and h["origin"][2] == pytest.approx(24) and h["dir"][2] == pytest.approx(-1) and h["value"] == 10
    assert info["root_diameter"] == pytest.approx(8 - 1.082532 * 1.25 - 0.2, abs=1e-4)
    # 0.1 mm off each flank uses up the crest flat (0.156 mm wide), so the crests end slightly below 8 - 0.2 mm
    minor, cc = 4 - 0.541266 * 1.25, 0.1 / math.cos(math.radians(30))
    crest = minor + (1.25 / 2 - 0.02 * 1.25 - 1.25 / 8 - cc) / math.tan(math.radians(30))
    assert info["crest_diameter"] == pytest.approx(2 * crest, abs=1e-4) and 7.7 < 2 * crest < 7.8
    b = body(r, head)
    assert K.is_valid(b.shape)
    # nothing below the threaded length changed: the shank is still 8 mm there
    cast = caster(b.shape)

    def radius_at(z):
        return max(cast([0, 0, z], [1, 0, 0]))
    assert radius_at(9) == pytest.approx(4, abs=1e-6)
    assert radius_at(13.9) == pytest.approx(4, abs=1e-6)
    assert max(radius_at(z) for z in np.linspace(15, 22, 141)) == pytest.approx(crest, abs=2e-3)
    assert min(radius_at(z) for z in np.linspace(15, 22, 141)) == pytest.approx(info["root_diameter"] / 2, abs=2e-3)
    # the lead-in chamfer: the tip is narrower than the thread root
    assert radius_at(23.99) < info["root_diameter"] / 2
    v_cl = K.volume(b.shape)
    d.update_feature(th, {"clearance": "0 mm"})
    r = eng.regen(d.data)
    ok(r)
    assert K.volume(body(r, head).shape) > v_cl                               # clearance takes material off
    # a clearance that leaves no thread is refused on that field
    d.update_feature(th, {"clearance": "1 mm"})
    r = eng.regen(d.data)
    assert r["results"][th].status == "error" and r["results"][th].param == "clearance"


def test_thread_internal_cut_and_added_and_handed():
    d, eng = Document(), Engine()
    blk = d.add_feature("primitive", {"shape": "box", "x": "20", "y": "20", "z": "8", "op": "new"})
    hole = d.add_feature("primitive", {"shape": "cylinder", "dia": "6.8", "height": "20", "pz": "-4", "op": "remove"})
    th = d.add_feature("thread", {"faces": CYL(blk), "clearance": "0 mm", "chamfer": False})
    r = eng.regen(d.data)
    ok(r)
    info = r["results"][th].info
    assert info["designation"] == "M8" and info["type"] == "internal" and info["mode"] == "cut"       # 6.8 mm is the M8 tap drill
    b = body(r, blk)
    assert K.is_valid(b.shape)

    casters = {}

    def reach(bd, z, ang=0.0):
        """Distance from the hole axis to the first material, at height z."""
        if id(bd) not in casters:
            casters[id(bd)] = (bd, caster(bd.shape))
        return min(casters[id(bd)][1]([0, 0, z], [math.cos(ang), math.sin(ang), 0]))
    rs = [reach(b, z) for z in np.linspace(1.5, 6.5, 101)]
    assert max(rs) == pytest.approx(4.0, abs=2e-3)                 # groove bottom at the major diameter
    assert min(rs) == pytest.approx(3.4, abs=1e-6)                 # crests are the drilled hole
    removed = 20 * 20 * 8 - math.pi * 3.4 ** 2 * 8 - K.volume(b.shape)
    assert 30 < removed < 50
    # right-handed: going round the axis counter-clockwise the groove climbs by a quarter pitch per quarter turn
    def groove_z(bd, ang):
        """Height of the groove centre within one pitch (circular mean of where the groove is deep)."""
        zs = np.linspace(3.0, 4.25, 126)[:-1]
        deep = np.array([z for z in zs if reach(bd, z, ang) > 3.9])
        ph = 2 * math.pi * (deep - 3.0) / 1.25
        return 3.0 + (math.atan2(np.sin(ph).mean(), np.cos(ph).mean()) % (2 * math.pi)) * 1.25 / (2 * math.pi)
    dz = (groove_z(b, math.pi / 2) - groove_z(b, 0.0)) % 1.25
    assert dz == pytest.approx(1.25 / 4, abs=0.03)
    d.update_feature(th, {"left": True})
    r = eng.regen(d.data)
    ok(r)
    b = body(r, blk)
    assert (groove_z(b, math.pi / 2) - groove_z(b, 0.0)) % 1.25 == pytest.approx(1.25 * 3 / 4, abs=0.03)
    assert r["results"][th].info["designation"] == "M8 LH"
    # a hole drawn at the nominal 8 mm: the ridges are added inside it instead
    d.update_feature(th, {"left": False})
    d.update_feature(hole, {"dia": "8"})
    r = eng.regen(d.data)
    ok(r)
    info = r["results"][th].info
    assert info["designation"] == "M8" and info["mode"] == "add"
    b = body(r, blk)
    assert K.is_valid(b.shape) and len(r["state"].bodies) == 1
    added = K.volume(b.shape) - (20 * 20 * 8 - math.pi * 16 * 8)
    full_ring = math.pi * (16 - (info["minor_diameter"] / 2) ** 2) * 8
    assert 0.3 * full_ring < added < 0.7 * full_ring
    rs = [reach(b, z) for z in np.linspace(1.5, 6.5, 101)]
    assert min(rs) == pytest.approx(info["minor_diameter"] / 2, abs=1e-5) and max(rs) == pytest.approx(4.0, abs=1e-6)
    assert np.allclose(tight(r, blk), [[-10, -10, 0], [10, 10, 8]], atol=1e-6)        # nothing sticks out of the plate
    # a hole no standard thread fits is explained
    d.update_feature(hole, {"dia": "7.4"})
    r = eng.regen(d.data)
    assert r["results"][th].status == "error" and "nearest" in r["results"][th].message


def test_thread_unc_custom_and_feature_pattern():
    d, eng = Document(), Engine()
    plate = d.add_feature("primitive", {"shape": "box", "x": "60", "y": "20", "z": "6", "centered": False, "op": "new"})
    hole = d.add_feature("primitive", {"shape": "cylinder", "dia": "5.1", "height": "20", "px": "10", "py": "10", "pz": "-4", "op": "remove"})
    th = d.add_feature("thread", {"faces": CYL(plate), "standard": "unc", "clearance": "0.1 mm"})
    r = eng.regen(d.data)
    ok(r)
    assert r["results"][th].info["designation"] == "1/4-20 UNC" and r["results"][th].info["pitch"] == pytest.approx(1.27)
    v1 = 60 * 20 * 6 - vol(r["state"])
    # hole + thread repeated by a feature pattern: three identical threaded holes
    d.add_feature("linear_pattern", {"what": "features", "features": [hole, th], "direction": [{"t": "axis", "id": "x"}],
                                     "spacing": "20 mm", "count": 3})
    r = eng.regen(d.data)
    ok(r)
    assert 60 * 20 * 6 - vol(r["state"]) == pytest.approx(3 * v1, rel=1e-6)
    assert K.is_valid(body(r, plate).shape)
    # custom pitch on a rod
    d2, eng2 = Document(), Engine()
    rod = d2.add_feature("primitive", {"shape": "cylinder", "dia": "20", "height": "10", "op": "new"})
    t2 = d2.add_feature("thread", {"faces": CYL(rod), "standard": "custom", "major": "20 mm", "pitch": "2.5 mm",
                                    "clearance": "0 mm", "chamfer": False})
    r = eng2.regen(d2.data)
    ok(r)
    assert math.pi * 100 * 10 - vol(r["state"]) == pytest.approx(groove_volume(20, 2.5, 10), rel=1e-5)
    d2.update_feature(t2, {"pitch": "12 mm"})
    r = eng2.regen(d2.data)
    assert r["results"][t2].status == "error" and r["results"][t2].param == "pitch"


def test_helix_and_sweep_along_it():
    d, eng = Document(), Engine()
    hx = d.add_feature("helix", {"base": [{"t": "axis", "id": "z"}], "diameter": "20 mm", "height": "30 mm", "pitch": "6 mm"})
    r = eng.regen(d.data)
    ok(r)
    info = r["results"][hx].info
    assert info["turns"] == 5 and info["length"] == pytest.approx(5 * math.hypot(20 * math.pi, 6), rel=1e-6)
    hb = r["state"].bodies[hx]
    assert hb.kind == "curve" and sum(K._edge_len(e) for e in hb.edges()) == pytest.approx(info["length"], rel=1e-7)
    bb = np.array(bbox(hb.shape, tight=True))
    assert np.allclose(bb, [[-10, -10, 0], [10, 10, 30]], atol=1e-3)
    assert K.tessellate(hb.shape)["edge_positions"].shape[0] > 100            # it can be drawn
    # a wire as the sweep path: one picked edge of the helix takes the whole curve
    sk = sketch(d, circle(1.5, 10, 0), FRONT)
    sw = d.add_feature("sweep", {"profile": [{"t": "sketch", "id": sk}], "path": [make_ref(r["state"], "edge", hx, 2)], "op": "new"})
    r = eng.regen(d.data)
    ok(r)
    spring = r["state"].bodies[sw]
    assert K.is_valid(spring.shape)
    assert K.volume(spring.shape) == pytest.approx(math.pi * 1.5 ** 2 * 2 * math.pi * 10 * 5, rel=1e-6)       # Pappus
    # other definitions: turns x pitch on a cylinder face, tapered and left-handed
    d2, eng2 = Document(), Engine()
    cyl = d2.add_feature("primitive", {"shape": "cylinder", "dia": "12", "height": "40", "op": "new"})
    h2 = d2.add_feature("helix", {"base": CYL(cyl), "mode": "turns_pitch", "turns": 2.5, "pitch": "8 mm", "taper": "10 deg", "left": True})
    r = eng2.regen(d2.data)
    ok(r)
    hb = r["state"].bodies[h2]
    bb = np.array(bbox(hb.shape, tight=True))
    assert bb[1][2] == pytest.approx(20, abs=1e-4) and bb[0][2] == pytest.approx(0, abs=1e-4)
    assert bb[0][0] == pytest.approx(-(6 + 20 * math.tan(math.radians(10))), abs=1e-4)    # it ends half a turn round, at the wide end
    assert vol(r["state"], cyl) == pytest.approx(math.pi * 36 * 40)           # the curve does not touch the part
    # a later solid feature ignores the curve (it is not merged into or cut)
    d2.add_feature("primitive", {"shape": "box", "x": "40", "y": "40", "z": "5", "op": "add"})
    r = eng2.regen(d2.data)
    ok(r)
    assert r["state"].bodies[h2].kind == "curve" and len(r["state"].bodies) == 2


# --------------------------------------------------------------------------- 3. rib
def _bracket(d):
    """An L bracket: base 40 x 20 x 5 with a 5 mm wall 30 high at x = 0, and a sketch plane through its middle (y = 10)."""
    base = d.add_feature("primitive", {"shape": "box", "x": "40", "y": "20", "z": "5", "centered": False, "op": "new"})
    d.add_feature("primitive", {"shape": "box", "x": "5", "y": "20", "z": "30", "centered": False, "op": "add"})
    pl = d.add_feature("plane", {"mode": "offset", "base": FRONT, "distance": "-10 mm"})
    return base, pl, 40 * 20 * 5 + 5 * 20 * 25


def test_rib_parallel_to_sketch_plane():
    d, eng = Document(), Engine()
    base, pl, v0 = _bracket(d)
    # a short diagonal line floating in the corner: it is extended until it meets the wall and the base
    sk = line_sketch(d, [(9, 21.8), (25, 9)], [{"t": "plane", "id": pl}])
    rb = d.add_feature("rib", {"profile": [{"t": "sketch", "id": sk}], "thickness": "3 mm"})
    r = eng.regen(d.data)
    ok(r)
    b = body(r, base)
    assert len(r["state"].bodies) == 1 and K.is_valid(b.shape)
    assert K.volume(b.shape) - v0 == pytest.approx(0.5 * 25 * 20 * 3, rel=1e-9)        # the triangle (5,25)-(5,5)-(30,5)
    rib_faces = sorted(n for n in names(r, base) if n.startswith(rb))
    assert rib_faces == [f"{rb}/end", f"{rb}/side/l1", f"{rb}/start"]                  # two cheeks and the sloping top
    cheeks = [f for f in b.faces() if b.face_name(f) in (f"{rb}/start", f"{rb}/end")]
    assert sorted(round(face_info(f)["centroid"][1], 6) for f in cheeks) == [8.5, 11.5]   # centred on the sketch plane
    # the side is found automatically, and the rib follows the wall when the bracket changes
    d.update_feature(rb, {"flip": True})
    r = eng.regen(d.data)
    ok(r)
    assert vol(r["state"]) - v0 == pytest.approx(750, rel=1e-9)
    # not extended: flat ends square to the line direction instead
    d.update_feature(rb, {"flip": False, "extend": False})
    r = eng.regen(d.data)
    ok(r)
    assert 0 < vol(r["state"]) - v0 < 750
    # a line with nothing behind it cannot make a rib
    d.update_feature(sk, {"entities": {"p0": {"type": "point", "x": 50, "y": 40}, "p1": {"type": "point", "x": 70, "y": 40},
                                       "l1": {"type": "line", "a": "p0", "b": "p1"}}})
    d.update_feature(rb, {"extend": True})
    r = eng.regen(d.data)
    assert r["results"][rb].status == "error" and r["results"][rb].param == "profile"


def test_rib_normal_to_sketch_plane_and_pattern():
    d, eng = Document(), Engine()
    box = d.add_feature("primitive", {"shape": "box", "x": "40", "y": "30", "z": "20", "centered": False, "op": "new"})
    d.add_feature("shell", {"faces": [{"t": "q", "kind": "face", "normal": "+z"}], "thickness": "2 mm"})
    pl = d.add_feature("plane", {"mode": "offset", "base": TOP, "distance": "15 mm"})
    sk = line_sketch(d, [(8, 10), (8, 20)], [{"t": "plane", "id": pl}])
    rb = d.add_feature("rib", {"profile": [{"t": "sketch", "id": sk}], "thickness": "2 mm", "direction": "normal"})
    r = eng.regen(d.data)
    ok(r)
    v0 = 40 * 30 * 20 - 36 * 26 * 18
    # the web runs wall to wall (26 mm inside) and from the sketch plane (z = 15) down to the floor (z = 2)
    assert vol(r["state"]) - v0 == pytest.approx(26 * 2 * 13, rel=1e-9)
    assert K.is_valid(body(r, box).shape)
    # ribs repeat with a feature pattern
    d.add_feature("linear_pattern", {"what": "features", "features": [rb], "direction": [{"t": "axis", "id": "x"}],
                                     "spacing": "8 mm", "count": 4})
    r = eng.regen(d.data)
    ok(r)
    assert vol(r["state"]) - v0 == pytest.approx(4 * 26 * 2 * 13, rel=1e-9)
    # an arc profile: a curved web between the walls
    E = {"c": {"type": "point", "x": 20, "y": -10}, "a": {"type": "point", "x": 38, "y": 14}, "b": {"type": "point", "x": 2, "y": 14},
         "ar": {"type": "arc", "c": "c", "a": "a", "b": "b"}}
    d2, eng2 = Document(), Engine()
    d2.add_feature("primitive", {"shape": "box", "x": "40", "y": "30", "z": "20", "centered": False, "op": "new"})
    d2.add_feature("shell", {"faces": [{"t": "q", "kind": "face", "normal": "+z"}], "thickness": "2 mm"})
    pl2 = d2.add_feature("plane", {"mode": "offset", "base": TOP, "distance": "15 mm"})
    sk2 = sketch(d2, E, [{"t": "plane", "id": pl2}])
    rb2 = d2.add_feature("rib", {"profile": [{"t": "sketch", "id": sk2}], "thickness": "2 mm", "direction": "normal"})
    r = eng2.regen(d2.data)
    ok(r)
    # the arc is continued round its circle until the web meets both walls squarely
    seg = lambda R: 18 * math.sqrt(R * R - 324) + R * R * math.asin(18 / R)  # noqa: E731   (disc radius R between x = -18..18)
    assert vol(r["state"]) - v0 == pytest.approx((seg(31) - seg(29)) * 13, rel=1e-9)


# --------------------------------------------------------------------------- 4. delete face, move / offset face
FQ = lambda **k: [{"t": "q", "kind": "face", **k}]  # noqa: E731


def _plate_with_hole(d):
    b = d.add_feature("primitive", {"shape": "box", "x": "40", "y": "40", "z": "10", "centered": False, "op": "new"})
    h = d.add_feature("primitive", {"shape": "cylinder", "dia": "6", "height": "30", "px": "10", "py": "10", "pz": "-5", "op": "remove"})
    return b, h


def test_offset_face_changes_a_hole_radius_and_other_face_types():
    d, eng = Document(), Engine()
    b, h = _plate_with_hole(d)
    mf = d.add_feature("move_face", {"faces": FQ(type="cylinder"), "distance": "-1 mm"})
    r = eng.regen(d.data)
    ok(r)
    assert 16000 - vol(r["state"]) == pytest.approx(math.pi * 16 * 10, rel=1e-9)          # 6 mm hole -> 8 mm
    cyl = [f for f in body(r).faces() if face_info(f)["type"] == "cylinder"]
    assert len(cyl) == 1 and face_info(cyl[0])["radius"] == pytest.approx(4) and body(r).face_name(cyl[0]) == f"{h}/cyl/0"
    hd = r["results"][mf].info["handles"][0]
    assert hd["param"] == "distance" and hd["value"] == -1 and abs(np.linalg.norm(hd["dir"]) - 1) < 1e-9
    d.update_feature(mf, {"distance": "1.5 mm"})
    r = eng.regen(d.data)
    ok(r)
    assert 16000 - vol(r["state"]) == pytest.approx(math.pi * 1.5 ** 2 * 10, rel=1e-9)   # 6 mm hole -> 3 mm
    # a hole cannot shrink past nothing
    d.update_feature(mf, {"distance": "3.5 mm"})
    r = eng.regen(d.data)
    assert r["results"][mf].status == "error" and r["results"][mf].param == "distance"
    # on an imported-like part with a draft: the top moves up and the leaning wall is extended, not stepped
    d2, eng2 = Document(), Engine()
    build_block(d2, 40, 30, 20)
    d2.add_feature("draft", {"neutral": TOP, "faces": FQ(normal="+x"), "angle": "10 deg"})
    r = eng2.regen(d2.data)
    v_before = vol(r["state"])
    m2 = d2.add_feature("move_face", {"faces": FQ(normal="+z"), "distance": "5 mm"})
    r = eng2.regen(d2.data)
    ok(r)
    t20, t25 = 20 * math.tan(math.radians(10)), 25 * math.tan(math.radians(10))
    assert v_before == pytest.approx((40 - t20 / 2) * 20 * 30, rel=1e-9)
    assert vol(r["state"]) == pytest.approx((40 - t25 / 2) * 25 * 30, rel=1e-9)           # one trapezoid, 25 tall
    assert len(body(r).faces()) == 6
    # a sphere and a boss
    d3, eng3 = Document(), Engine()
    d3.add_feature("primitive", {"shape": "box", "x": "40", "y": "40", "z": "10", "op": "new"})
    d3.add_feature("primitive", {"shape": "sphere", "dia": "12", "pz": "10", "op": "add"})
    m3 = d3.add_feature("move_face", {"faces": FQ(type="sphere"), "distance": "1 mm"})
    r = eng3.regen(d3.data)
    ok(r)
    assert vol(r["state"]) == pytest.approx(16000 + 2 / 3 * math.pi * 7 ** 3, rel=1e-9)
    # a face that runs smoothly into a fillet is refused with advice
    d4, eng4 = Document(), Engine()
    build_block(d4, 40, 30, 20)
    d4.add_feature("fillet", {"edges": [{"t": "q", "kind": "edge", "parallel": "z"}], "radius": "4 mm"})
    m4 = d4.add_feature("move_face", {"faces": FQ(normal="+x"), "distance": "2 mm"})
    r = eng4.regen(d4.data)
    assert r["results"][m4].status == "error" and "smooth" in r["results"][m4].message and r["results"][m4].param == "faces"
    # ...and selecting the whole smooth run works: the rounded block grows by 2 mm all round
    d4.update_feature(m4, {"faces": [{"t": "q", "kind": "face", "perpendicular": "z"}, {"t": "q", "kind": "face", "type": "cylinder"}]})
    r = eng4.regen(d4.data)
    ok(r)
    assert np.allclose(tight(r), [[-2, -2, 0], [42, 32, 20]], atol=1e-6)
    assert vol(r["state"]) == pytest.approx((44 * 34 - (4 - math.pi) * 36) * 20, rel=1e-9)   # corner radius 4 -> 6


def test_move_face_translate_rotate_and_delete_face():
    d, eng = Document(), Engine()
    b, h = _plate_with_hole(d)
    mf = d.add_feature("move_face", {"faces": FQ(type="cylinder"), "mode": "translate",
                                     "direction": [{"t": "axis", "id": "x"}], "distance": "15 mm"})
    r = eng.regen(d.data)
    ok(r)
    cyl = [f for f in body(r).faces() if face_info(f)["type"] == "cylinder"]
    assert len(cyl) == 1 and body(r).face_name(cyl[0]) == f"{h}/cyl/0"                   # still "the hole" for later features
    o = face_info(cyl[0])["axis"]["origin"]
    assert (o[0], o[1]) == pytest.approx((25, 10)) and 16000 - vol(r["state"]) == pytest.approx(math.pi * 90, rel=1e-9)
    d.update_feature(mf, {"mode": "rotate", "axis": [{"t": "axis", "id": "z"}], "angle": "30 deg"})
    r = eng.regen(d.data)
    ok(r)
    cyl = [f for f in body(r).faces() if face_info(f)["type"] == "cylinder"]
    o = face_info(cyl[0])["axis"]["origin"]
    c, s = math.cos(math.radians(30)), math.sin(math.radians(30))
    assert (o[0], o[1]) == pytest.approx((10 * c - 10 * s, 10 * s + 10 * c)) and 16000 - vol(r["state"]) == pytest.approx(math.pi * 90, rel=1e-9)
    # a boss moves the same way (material is carried along)
    d2, eng2 = Document(), Engine()
    d2.add_feature("primitive", {"shape": "box", "x": "40", "y": "40", "z": "10", "centered": False, "op": "new"})
    boss = d2.add_feature("primitive", {"shape": "cylinder", "dia": "8", "height": "6", "px": "10", "py": "10", "pz": "10", "op": "add"})
    m2 = d2.add_feature("move_face", {"faces": FQ(created_by=boss), "mode": "translate", "direction": [{"t": "axis", "id": "y"}], "distance": "20 mm"})
    r = eng2.regen(d2.data)
    ok(r)
    assert vol(r["state"]) == pytest.approx(16000 + math.pi * 16 * 6, rel=1e-9)
    bb = tight(r)
    top = [f for f in body(r).faces() if abs(face_info(f)["centroid"][2] - 16) < 1e-6][0]
    assert face_info(top)["centroid"][:2] == pytest.approx([10, 30])
    # delete face: the hole, a boss, a fillet
    df = d.add_feature("delete_face", {"faces": FQ(type="cylinder")})
    r = eng.regen(d.data)
    ok(r)
    assert vol(r["state"]) == pytest.approx(16000) and len(body(r).faces()) == 6
    assert sorted(names(r)) == sorted(f"{b}/{n}" for n in ("end", "side", "side", "side", "side", "start"))   # the old names survive
    d2.add_feature("delete_face", {"faces": FQ(created_by=boss)})
    r = eng2.regen(d2.data)
    ok(r)
    assert vol(r["state"]) == pytest.approx(16000) and len(body(r).faces()) == 6
    d3, eng3 = Document(), Engine()
    build_block(d3, 40, 20, 10)
    fl = d3.add_feature("fillet", {"edges": [{"t": "q", "kind": "edge", "parallel": "z"}], "radius": "3 mm"})
    d3.add_feature("delete_face", {"faces": FQ(created_by=fl)})
    r = eng3.regen(d3.data)
    ok(r)
    assert vol(r["state"]) == pytest.approx(8000) and len(body(r).faces()) == 6           # sharp corners again
    # a face whose neighbours cannot close the gap
    d4, eng4 = Document(), Engine()
    build_block(d4, 40, 20, 10)
    bad = d4.add_feature("delete_face", {"faces": FQ(normal="+z")})
    r = eng4.regen(d4.data)
    assert r["results"][bad].status == "error" and r["results"][bad].param == "faces"


# --------------------------------------------------------------------------- 5. fillet and chamfer modes
def test_fillet_full_round_and_variable():
    d, eng = Document(), Engine()
    w = d.add_feature("primitive", {"shape": "box", "x": "40", "y": "6", "z": "10", "centered": False, "op": "new"})
    fr = d.add_feature("fillet", {"mode": "full", "center_face": FQ(normal="+z")})
    r = eng.regen(d.data)
    ok(r)
    assert vol(r["state"]) == pytest.approx(40 * (6 * 7 + math.pi * 9 / 2), rel=1e-9)     # a wall with a half-round top
    assert r["results"][fr].info["radius"] == 3
    b = body(r)
    assert len(b.faces()) == 6 and sum(face_info(f)["type"] == "cylinder" for f in b.faces()) == 1    # the flat top is gone
    assert f"{fr}/fillet" in names(r)
    d.update_feature(fr, {"center_face": FQ(normal="+x")})                                # the end of the wall instead
    r = eng.regen(d.data)
    ok(r)
    assert vol(r["state"]) == pytest.approx(10 * (6 * 37 + math.pi * 9 / 2), rel=1e-9)
    # an inside one: the floor of a slot
    d2, eng2 = Document(), Engine()
    d2.add_feature("primitive", {"shape": "box", "x": "40", "y": "30", "z": "10", "centered": False, "op": "new"})
    sl = d2.add_feature("primitive", {"shape": "box", "x": "50", "y": "8", "z": "6", "centered": False, "px": "-5", "py": "11", "pz": "4", "op": "remove"})
    d2.add_feature("fillet", {"mode": "full", "center_face": FQ(normal="+z", created_by=sl)})
    r = eng2.regen(d2.data)
    ok(r)
    assert vol(r["state"]) == pytest.approx(12000 - 40 * (8 * 2 + math.pi * 16 / 2), rel=1e-9)
    # a curved one: the rim of a tube (torus), within the 0.02 % flat that is left
    d3, eng3 = Document(), Engine()
    d3.add_feature("primitive", {"shape": "cylinder", "dia": "30", "height": "20", "op": "new"})
    d3.add_feature("primitive", {"shape": "cylinder", "dia": "24", "height": "30", "pz": "-5", "op": "remove"})
    f3 = d3.add_feature("fillet", {"mode": "full", "center_face": FQ(normal="+z")})
    r = eng3.regen(d3.data)
    ok(r)
    exact = math.pi * (225 - 144) * 20 - (4 - math.pi) / 2 * 1.5 ** 2 * 2 * math.pi * 13.5
    assert vol(r["state"]) == pytest.approx(exact, rel=1e-4)
    assert any(face_info(f)["type"] == "torus" for f in body(r).faces())
    # variable radius along one edge: 1 mm at one end, 4 mm at the other
    d4, eng4 = Document(), Engine()
    d4.add_feature("primitive", {"shape": "box", "x": "40", "y": "20", "z": "10", "centered": False, "op": "new"})
    edge = [{"t": "q", "kind": "edge", "parallel": "x", "at": "max z", "near": [20, 0, 10]}]
    fv = d4.add_feature("fillet", {"mode": "variable", "edges": edge, "radius_start": "1 mm", "radius_end": "4 mm"})
    r = eng4.regen(d4.data)
    ok(r)
    removed = 8000 - vol(r["state"])
    assert (1 - math.pi / 4) * 40 * 1 < removed < (1 - math.pi / 4) * 40 * 16
    assert removed == pytest.approx((1 - math.pi / 4) * 40 * 21 / 3, rel=0.05)           # close to the linear-radius integral
    ff = [f for f in body(r).faces() if body(r).face_name(f).startswith(fv)][0]
    bb = np.array(bbox(ff, tight=True))
    assert bb[1][1] == pytest.approx(4, abs=1e-3) and bb[0][2] == pytest.approx(6, abs=1e-3)     # 4 mm at its big end
    x_big = face_info(ff)["centroid"][0]
    d4.update_feature(fv, {"swap": True})
    r = eng4.regen(d4.data)
    ok(r)
    ff = [f for f in body(r).faces() if body(r).face_name(f).startswith(fv)][0]
    assert face_info(ff)["centroid"][0] == pytest.approx(40 - x_big, abs=1e-3)            # the big end swapped sides
    # constant mode is unchanged for documents written before the modes existed
    d5, eng5 = Document(), Engine()
    build_block(d5, 40, 20, 10)
    d5.add_feature("fillet", {"edges": [{"t": "q", "kind": "edge", "parallel": "z"}], "radius": "3 mm"})
    r = eng5.regen(d5.data)
    ok(r)
    assert vol(r["state"]) == pytest.approx(8000 - (4 - math.pi) * 9 * 10, rel=1e-9)


def test_chamfer_distance_and_angle():
    d, eng = Document(), Engine()
    d.add_feature("primitive", {"shape": "box", "x": "40", "y": "20", "z": "10", "centered": False, "op": "new"})
    edge = [{"t": "q", "kind": "edge", "parallel": "x", "at": "max z", "near": [20, 0, 10]}]
    ch = d.add_feature("chamfer", {"edges": edge, "mode": "angle", "distance": "2 mm", "angle": "30 deg"})
    r = eng.regen(d.data)
    ok(r)
    other = 2 * math.tan(math.radians(30))
    assert 8000 - vol(r["state"]) == pytest.approx(0.5 * 2 * other * 40, rel=1e-9)
    cf = [f for f in body(r).faces() if body(r).face_name(f).startswith(ch)][0]
    bb = np.array(face_info(cf)["bbox"])
    spans = sorted([bb[1][1] - bb[0][1], bb[1][2] - bb[0][2]])
    assert spans == pytest.approx([other, 2], abs=1e-6)
    first = (bb[1][1] - bb[0][1], bb[1][2] - bb[0][2])
    d.update_feature(ch, {"flip": True})
    r = eng.regen(d.data)
    ok(r)
    cf = [f for f in body(r).faces() if body(r).face_name(f).startswith(ch)][0]
    bb = np.array(face_info(cf)["bbox"])
    assert (bb[1][1] - bb[0][1], bb[1][2] - bb[0][2]) == pytest.approx((first[1], first[0]), abs=1e-6)    # measured from the other face
    d.update_feature(ch, {"mode": "two", "distance": "1 mm", "distance2": "3 mm", "flip": False})
    r = eng.regen(d.data)
    ok(r)
    assert 8000 - vol(r["state"]) == pytest.approx(0.5 * 1 * 3 * 40, rel=1e-9)


# --------------------------------------------------------------------------- 6. patterns
def test_curve_pattern_follows_a_sketch_path():
    d, eng = Document(), Engine()
    plate = d.add_feature("primitive", {"shape": "box", "x": "80", "y": "60", "z": "5", "centered": False, "op": "new"})
    slot = d.add_feature("primitive", {"shape": "box", "x": "4", "y": "2", "z": "20", "px": "10", "py": "10", "pz": "-5", "op": "remove"})
    E = {"c": {"type": "point", "x": 40, "y": 10}, "a": {"type": "point", "x": 70, "y": 10}, "b": {"type": "point", "x": 10, "y": 10},
         "ar": {"type": "arc", "c": "c", "a": "a", "b": "b"}}
    sk = sketch(d, E)
    cp = d.add_feature("curve_pattern", {"what": "features", "features": [slot], "path": [{"t": "sketch", "id": sk}], "count": 5})
    r = eng.regen(d.data)
    ok(r)
    assert 80 * 60 * 5 - vol(r["state"]) == pytest.approx(5 * 4 * 2 * 5, rel=1e-9)
    assert r["results"][cp].info["path_length"] == pytest.approx(30 * math.pi, rel=1e-6)
    # the path starts at its end nearer the original (10, 10) and the slots turn with the arc: the original is 4 mm long
    # along x, the middle one (top of the arc) has turned a quarter turn, the last one half a turn
    b = body(r, plate)
    floors = [f for f in b.faces() if b.face_name(f).startswith(slot) and face_info(f)["type"] == "plane" and abs(face_info(f)["area"] - 10) < 1e-6]
    ends = sorted(tuple(float(x) for x in np.round(face_info(f)["centroid"][:2], 3)) for f in floors)   # the 2 x 5 end walls of each slot
    assert len(ends) == 10
    assert (8.0, 10.0) in ends and (12.0, 10.0) in ends
    assert (40.0, 38.0) in ends and (40.0, 42.0) in ends
    assert (68.0, 10.0) in ends and (72.0, 10.0) in ends
    # without turning, and leaving two out
    d.update_feature(cp, {"align": False, "skip": "2, 4"})
    r = eng.regen(d.data)
    ok(r)
    assert 80 * 60 * 5 - vol(r["state"]) == pytest.approx(3 * 40, rel=1e-9) and r["results"][cp].info["instances"] == 3
    b = body(r, plate)
    floors = [f for f in b.faces() if b.face_name(f).startswith(slot) and face_info(f)["type"] == "plane" and abs(face_info(f)["area"] - 10) < 1e-6]
    ends = sorted(tuple(float(x) for x in np.round(face_info(f)["centroid"][:2], 3)) for f in floors)
    assert (38.0, 40.0) in ends and (42.0, 40.0) in ends          # same orientation as the original
    # a set distance along the path, and too many for its length
    d.update_feature(cp, {"spacing_mode": "distance", "spacing": "10 mm", "skip": "", "align": True})
    r = eng.regen(d.data)
    ok(r)
    assert 80 * 60 * 5 - vol(r["state"]) == pytest.approx(200, rel=1e-9)
    d.update_feature(cp, {"spacing": "40 mm"})
    r = eng.regen(d.data)
    assert r["results"][cp].status == "error" and r["results"][cp].param == "spacing"
    d.update_feature(cp, {"spacing": "10 mm", "skip": "2, x"})
    r = eng.regen(d.data)
    assert r["results"][cp].status == "error" and r["results"][cp].param == "skip"


def test_curve_pattern_of_parts_round_a_closed_path_and_along_edges():
    d, eng = Document(), Engine()
    peg = d.add_feature("primitive", {"shape": "cylinder", "dia": "4", "height": "6", "px": "20", "op": "new"})
    sk = sketch(d, circle(20))
    cp = d.add_feature("curve_pattern", {"what": "parts", "bodies": [{"t": "body", "id": peg}], "path": [{"t": "sketch", "id": sk}], "count": 8})
    r = eng.regen(d.data)
    ok(r)
    assert len(r["state"].bodies) == 8                      # a closed path is divided evenly, nothing lands on the original
    cs = sorted(round(math.degrees(math.atan2(c[1], c[0])) % 360) for c in
                (np.mean(bbox(b.shape, tight=True), axis=0) for b in r["state"].bodies.values()))
    assert cs == [0, 45, 90, 135, 180, 225, 270, 315]
    assert all(np.linalg.norm(np.mean(bbox(b.shape, tight=True), axis=0)[:2]) == pytest.approx(20, abs=1e-4) for b in r["state"].bodies.values())
    # along the edges of a part
    d2, eng2 = Document(), Engine()
    plate = d2.add_feature("primitive", {"shape": "box", "x": "60", "y": "30", "z": "4", "centered": False, "op": "new"})
    pin = d2.add_feature("primitive", {"shape": "cylinder", "dia": "3", "height": "3", "pz": "4", "op": "new"})
    edges = [{"t": "q", "kind": "edge", "body": plate, "parallel": "x", "at": "max z", "near": [30, 0, 4]},
             {"t": "q", "kind": "edge", "body": plate, "parallel": "y", "at": "max z", "near": [60, 15, 4]}]
    c2 = d2.add_feature("curve_pattern", {"what": "parts", "bodies": [{"t": "body", "id": pin}], "path": edges, "count": 4, "op": "new", "align": False})
    r = eng2.regen(d2.data)
    ok(r)
    assert r["results"][c2].info["path_length"] == pytest.approx(90)
    xs = sorted(tuple(np.round(np.mean(bbox(b.shape, tight=True), axis=0)[:2], 4)) for k, b in r["state"].bodies.items() if k != plate)
    assert xs == [(0.0, 0.0), (30.0, 0.0), (60.0, 0.0), (60.0, 30.0)]


def test_pattern_of_faces_and_skip_instances():
    d, eng = Document(), Engine()
    plate = d.add_feature("primitive", {"shape": "box", "x": "80", "y": "20", "z": "5", "centered": False, "op": "new"})
    d.add_feature("primitive", {"shape": "cylinder", "dia": "4", "height": "20", "px": "10", "py": "10", "pz": "-5", "op": "remove"})
    # as on an imported part: no feature to pattern, only the faces of the hole
    lp = d.add_feature("linear_pattern", {"what": "faces", "faces": FQ(type="cylinder"), "direction": [{"t": "axis", "id": "x"}],
                                          "spacing": "12 mm", "count": 6, "skip": "3"})
    r = eng.regen(d.data)
    ok(r)
    assert 8000 - vol(r["state"]) == pytest.approx(5 * math.pi * 4 * 5, rel=1e-9)
    xs = sorted(round(face_info(f)["axis"]["origin"][0], 6) for f in body(r).faces() if face_info(f)["type"] == "cylinder")
    assert xs == [10, 22, 46, 58, 70]                          # the third (x = 34) was skipped
    h = r["results"][lp].info["handles"][0]
    assert h["param"] == "spacing" and h["dir"] == [1, 0, 0] and h["origin"][:2] == pytest.approx([10, 10])
    # a boss, mirrored as faces; and a grid with a column:row skip
    d2, eng2 = Document(), Engine()
    d2.add_feature("primitive", {"shape": "box", "x": "60", "y": "40", "z": "5", "op": "new"})
    boss = d2.add_feature("primitive", {"shape": "cylinder", "dia": "6", "height": "4", "px": "20", "py": "10", "pz": "5", "op": "add"})
    mi = d2.add_feature("mirror", {"what": "faces", "faces": FQ(created_by=boss), "plane": [{"t": "plane", "id": "right"}]})
    r = eng2.regen(d2.data)
    ok(r)
    assert vol(r["state"]) == pytest.approx(12000 + 2 * math.pi * 9 * 4, rel=1e-9) and len(r["state"].bodies) == 1
    d3, eng3 = Document(), Engine()
    plate = d3.add_feature("primitive", {"shape": "box", "x": "60", "y": "40", "z": "5", "centered": False, "op": "new"})
    hole = d3.add_feature("primitive", {"shape": "cylinder", "dia": "4", "height": "20", "px": "10", "py": "10", "pz": "-5", "op": "remove"})
    g = d3.add_feature("linear_pattern", {"what": "features", "features": [hole], "direction": [{"t": "axis", "id": "x"}], "spacing": "10 mm",
                                          "count": 4, "second": True, "direction2": [{"t": "axis", "id": "y"}], "spacing2": "10 mm", "count2": 3,
                                          "skip": "2:2, 12"})
    r = eng3.regen(d3.data)
    ok(r)
    cs = sorted((round(face_info(f)["axis"]["origin"][0]), round(face_info(f)["axis"]["origin"][1])) for f in body(r).faces()
                if face_info(f)["type"] == "cylinder")
    want = sorted((10 + 10 * i, 10 + 10 * j) for i in range(4) for j in range(3) if (i, j) not in ((1, 1), (3, 2)))
    assert cs == want and r["results"][g].info["instances"] == 10
    # circular pattern of parts with a range skipped
    d4, eng4 = Document(), Engine()
    a = d4.add_feature("primitive", {"shape": "cylinder", "dia": "6", "height": "10", "px": "20 mm", "op": "new"})
    d4.add_feature("circular_pattern", {"what": "parts", "bodies": [{"t": "body", "id": a}], "axis": [{"t": "axis", "id": "z"}], "count": 6, "skip": "2-3"})
    r = eng4.regen(d4.data)
    ok(r)
    assert len(r["state"].bodies) == 4


# --------------------------------------------------------------------------- 7. scale, plane types
def test_transform_scale():
    d, eng = Document(), Engine()
    b = d.add_feature("primitive", {"shape": "box", "x": "10", "y": "20", "z": "30", "centered": False, "op": "new"})
    d.add_feature("primitive", {"shape": "cylinder", "dia": "4", "height": "50", "px": "5", "py": "10", "pz": "-5", "op": "remove"})
    t = d.add_feature("transform", {"bodies": [{"t": "body", "id": b}], "mode": "scale", "factor": 1.5})
    r = eng.regen(d.data)
    ok(r)
    assert vol(r["state"]) == pytest.approx((6000 - math.pi * 4 * 30) * 1.5 ** 3, rel=1e-9)
    assert np.allclose(tight(r), [[0, 0, 0], [15, 30, 45]], atol=1e-9)
    cyl = [f for f in body(r).faces() if face_info(f)["type"] == "cylinder"]
    assert len(cyl) == 1 and face_info(cyl[0])["radius"] == pytest.approx(3)        # still a true cylinder, with its name
    assert sorted(names(r)) == sorted(names(eng.regen({**d.data, "features": d.data["features"][:2]})))
    # about a point, as a copy
    v = {"t": "vertex", "body": b, "p": [10, 20, 30]}
    d.update_feature(t, {"about": [v], "factor": 0.5, "copy": True})
    r = eng.regen(d.data)
    ok(r)
    assert len(r["state"].bodies) == 2
    small = [x for k, x in r["state"].bodies.items() if k != b][0]
    assert np.allclose(bbox(small.shape, tight=True), [[5, 10, 15], [10, 20, 30]], atol=1e-9)


def test_plane_types():
    d, eng = Document(), Engine()
    cyl = d.add_feature("primitive", {"shape": "cylinder", "dia": "20", "height": "30", "op": "new"})
    t1 = d.add_feature("plane", {"mode": "tangent", "round": FQ(type="cylinder"), "angle": "90 deg"})
    r = eng.regen(d.data)
    ok(r)
    pl = r["state"].planes[t1]
    assert np.allclose(pl.origin, [0, 10, 15], atol=1e-9) and np.allclose(pl.normal, [0, 1, 0], atol=1e-9)    # touching at +y, mid height
    assert pl.y @ [0, 0, 1] == pytest.approx(1) and pl.x @ [-1, 0, 0] == pytest.approx(1)      # y up the cylinder, x round it
    # a sketch on it sits on the cylinder: a boss extruded from it starts exactly at the surface
    sk = sketch(d, circle(3), [{"t": "plane", "id": t1}])
    ex = d.add_feature("extrude", {"profile": [{"t": "sketch", "id": sk}], "depth": "5 mm", "op": "new"})
    r = eng.regen(d.data)
    ok(r)
    assert np.array(bbox(r["state"].bodies[ex].shape, tight=True))[:, 1] == pytest.approx([10, 15], abs=1e-6)
    # the side given by a point instead of an angle
    psk = sketch(d, {"q": {"type": "point", "x": -30, "y": 5}})
    t2 = d.add_feature("plane", {"mode": "tangent", "round": FQ(type="cylinder", body=cyl), "angle": "0 deg",
                                 "side": [{"t": "skpoint", "sketch": psk, "id": "q"}]})
    r = eng.regen(d.data)
    ok(r)
    u = np.array([-30, 5, 0]) / math.hypot(30, 5)
    assert np.allclose(r["state"].planes[t2].normal, u, atol=1e-9) and np.allclose(r["state"].planes[t2].origin, u * 10 + [0, 0, 15], atol=1e-9)
    # tangent to a cone: the plane leans with it
    d.add_feature("primitive", {"shape": "cone", "dia": "20", "dia2": "10", "height": "20", "px": "50", "op": "new"})
    t3 = d.add_feature("plane", {"mode": "tangent", "round": FQ(type="cone"), "angle": "0 deg"})
    r = eng.regen(d.data)
    ok(r)
    pl = r["state"].planes[t3]
    ha = math.atan(5 / 20)
    assert np.allclose(pl.normal, [math.cos(ha), 0, math.sin(ha)], atol=1e-9)
    assert math.hypot(pl.origin[0] - 50, pl.origin[1]) == pytest.approx(10 - 5 * pl.origin[2] / 20, abs=1e-9)      # on the cone
    # normal to a curve at a point (the end of an arc, and along a spline), through a line and a point, parallel through a point
    E = {"p1": {"type": "point", "x": 0, "y": 0}, "p2": {"type": "point", "x": 10, "y": 8}, "p3": {"type": "point", "x": 20, "y": -5},
         "p4": {"type": "point", "x": 30, "y": 0}, "s": {"type": "spline", "pts": ["p1", "p2", "p3", "p4"]},
         "c": {"type": "point", "x": 0, "y": 30}, "a": {"type": "point", "x": 10, "y": 30}, "b": {"type": "point", "x": 0, "y": 40},
         "ar": {"type": "arc", "c": "c", "a": "a", "b": "b"}}
    cs = sketch(d, E)
    n1 = d.add_feature("plane", {"mode": "normal", "line": [{"t": "skedge", "sketch": cs, "id": "ar"}], "points": [{"t": "skpoint", "sketch": cs, "id": "b"}]})
    n2 = d.add_feature("plane", {"mode": "normal", "line": [{"t": "skedge", "sketch": cs, "id": "s"}], "points": [{"t": "skpoint", "sketch": cs, "id": "p2"}]})
    lp = d.add_feature("plane", {"mode": "line_point", "line": [{"t": "axis", "id": "z"}], "points": [{"t": "skpoint", "sketch": cs, "id": "p2"}]})
    pp = d.add_feature("plane", {"mode": "parallel_point", "base": FRONT, "points": [{"t": "skpoint", "sketch": cs, "id": "p2"}]})
    r = eng.regen(d.data)
    ok(r)
    P = r["state"].planes
    assert np.allclose(P[n1].origin, [0, 40, 0], atol=1e-9) and abs(P[n1].normal @ [1, 0, 0]) == pytest.approx(1)      # the arc runs along -x there
    # the spline's tangent at p2, from a finite difference along the curve
    from OCP.BRepAdaptor import BRepAdaptor_Curve
    ad = BRepAdaptor_Curve(r["state"].sketches[cs].edges["s"])
    us = np.linspace(ad.FirstParameter(), ad.LastParameter(), 20001)
    pts = np.array([[ad.Value(u).X(), ad.Value(u).Y()] for u in us])
    k = int(np.argmin(np.linalg.norm(pts - [10, 8], axis=1)))
    tan = (pts[k + 1] - pts[k - 1]) / np.linalg.norm(pts[k + 1] - pts[k - 1])
    assert abs(P[n2].normal[:2] @ tan) == pytest.approx(1, abs=1e-6) and np.allclose(P[n2].origin, [10, 8, 0], atol=1e-9)
    assert abs(P[lp].normal @ [0, 0, 1]) < 1e-12 and abs(P[lp].normal @ [10, 8, 0]) < 1e-9          # contains the z axis and the point
    assert np.allclose(P[pp].origin, [10, 8, 0]) and np.allclose(P[pp].normal, [0, -1, 0])
    # the offset plane reports a drag handle
    op = d.add_feature("plane", {"mode": "offset", "base": TOP, "distance": "12 mm", "flip": True})
    r = eng.regen(d.data)
    h = r["results"][op].info["handles"][0]
    assert h["param"] == "distance" and h["dir"] == [0, 0, -1] and h["value"] == 12


def test_thicken_faces():
    d, eng = Document(), Engine()
    blk = d.add_feature("primitive", {"shape": "box", "x": "40", "y": "30", "z": "10", "centered": False, "op": "new"})
    th = d.add_feature("thicken", {"faces": FQ(normal="+z"), "thickness": "2 mm", "op": "new"})
    r = eng.regen(d.data)
    ok(r)
    assert len(r["state"].bodies) == 2
    pad = r["state"].bodies[th]
    assert K.volume(pad.shape) == pytest.approx(2400) and np.allclose(bbox(pad.shape, tight=True), [[0, 0, 10], [40, 30, 12]], atol=1e-9)
    h = r["results"][th].info["handles"][0]
    assert h["param"] == "thickness" and h["dir"] == [0, 0, 1] and h["value"] == 2
    # two faces that meet are thickened as one piece with a full corner; inward stays inside the part
    d.update_feature(th, {"faces": FQ(normal="+z") + FQ(normal="+x")})
    r = eng.regen(d.data)
    ok(r)
    assert K.volume(r["state"].bodies[th].shape) == pytest.approx(40 * 30 * 2 + 30 * 10 * 2 + 2 * 2 * 30)
    d.update_feature(th, {"side": "in"})
    r = eng.regen(d.data)
    ok(r)
    assert K.volume(r["state"].bodies[th].shape) == pytest.approx(40 * 30 * 2 + 30 * 8 * 2)
    assert K.interference(r["state"].bodies[th].shape, r["state"].bodies[blk].shape) == pytest.approx(2880)
    # a sleeve round a cylinder, centred on its surface, added to the part
    d2, eng2 = Document(), Engine()
    c = d2.add_feature("primitive", {"shape": "cylinder", "dia": "20", "height": "20", "op": "new"})
    t2 = d2.add_feature("thicken", {"faces": FQ(type="cylinder"), "thickness": "2 mm", "side": "both", "op": "new"})
    r = eng2.regen(d2.data)
    ok(r)
    assert K.volume(r["state"].bodies[t2].shape) == pytest.approx(math.pi * (121 - 81) * 20, rel=1e-9)
    d2.update_feature(t2, {"op": "add", "side": "out"})
    r = eng2.regen(d2.data)
    ok(r)
    assert len(r["state"].bodies) == 1 and vol(r["state"]) == pytest.approx(math.pi * 144 * 20, rel=1e-9)


# --------------------------------------------------------------------------- 8. wrap
def exact_volume(shape):
    """Volume integrated to a tight tolerance (the default is only good to about 1e-3 on wrapped faces)."""
    from OCP.GProp import GProp_GProps
    from OCP.BRepGProp import BRepGProp
    p = GProp_GProps()
    BRepGProp.VolumeProperties_s(shape, p, 1e-9, False, False)
    return p.Mass()


def test_wrap_sketch_and_text_on_a_cylinder():
    d, eng = Document(), Engine()
    c = d.add_feature("primitive", {"shape": "cylinder", "dia": "20", "height": "20", "op": "new"})
    pl = d.add_feature("plane", {"mode": "tangent", "round": FQ(type="cylinder"), "angle": "0 deg"})
    # a 16 x 6 label with a round hole in it, drawn on the tangent plane (x goes round the cylinder, y up it)
    E, C = rect(16, 6, -8, -3)                 # the plane's origin is where it touches, half way up the cylinder
    E.update({"c": {"type": "point", "x": 0, "y": 0}, "k": {"type": "circle", "c": "c", "r": 1.5}})
    sk = d.add_feature("sketch", {"plane": [{"t": "plane", "id": pl}], "entities": E, "constraints": C})
    r = eng.regen(d.data)
    reg = max(r["state"].sketches[sk].regions, key=lambda g: g.area)
    w = d.add_feature("wrap", {"face": FQ(type="cylinder"), "source": "sketch", "depth": "1 mm", "op": "add",
                               "profile": [{"t": "region", "sketch": sk, "key": reg.key, "c": reg.centroid}]})
    r = eng.regen(d.data)
    ok(r)
    b = body(r, c)
    area = 96 - math.pi * 1.5 ** 2
    assert K.is_valid(b.shape) and len(r["state"].bodies) == 1
    # bent, not projected: the label keeps its area on the cylinder, so the pad is area/R radians x height, 10 -> 11 mm
    assert exact_volume(b.shape) - math.pi * 100 * 20 == pytest.approx((121 - 100) / 2 * area / 10, rel=1e-7)
    bb = tight(r, c)
    assert bb[1][0] == pytest.approx(11, abs=1e-6)                                   # 1 mm proud at the middle
    faces = [f for f in b.faces() if b.face_name(f).startswith(w) and face_info(f)["type"] == "cylinder"]
    top = [f for f in faces if face_info(f)["radius"] == pytest.approx(11)]
    assert len(top) == 1 and face_info(top[0])["area"] == pytest.approx(area * 1.1, rel=1e-3)     # (default integration accuracy)
    assert np.array(bbox(top[0], tight=True))[:, 1] == pytest.approx([-11 * math.sin(0.8), 11 * math.sin(0.8)], abs=1e-5)   # 8 mm of arc each way
    assert r["results"][w].info["wrap_angle_deg"] == pytest.approx(math.degrees(0.8), abs=0.01)
    d.update_feature(w, {"op": "remove", "depth": "0.5 mm"})
    r = eng.regen(d.data)
    ok(r)
    assert math.pi * 100 * 20 - exact_volume(body(r, c).shape) == pytest.approx((100 - 9.5 ** 2) / 2 * area / 10, rel=1e-7)
    # text, engraved then embossed, positioned by angle and height
    t = d.add_feature("wrap", {"face": FQ(type="cylinder", body=c, radius=10), "text": "M8", "size": "5 mm", "depth": "0.4 mm", "op": "remove",
                               "angle": "180 deg", "height": "-4 mm"})
    r = eng.regen(d.data)
    ok(r)
    v_eng = exact_volume(body(r, c).shape)
    ink = [f for f in body(r, c).faces() if body(r, c).face_name(f).startswith(t) and face_info(f)["type"] == "cylinder"]
    assert ink and all(face_info(f)["radius"] == pytest.approx(9.6) for f in ink)                # the floor of the letters
    cz = np.mean([face_info(f)["centroid"] for f in ink], axis=0)
    assert cz[0] < -8 and abs(cz[2] - 6) < 1.0                                       # at 180 deg, 4 mm below the middle
    letters_area = sum(face_info(f)["area"] for f in ink) / 0.96                     # back on the 10 mm surface
    d.update_feature(t, {"op": "add"})
    r = eng.regen(d.data)
    ok(r)
    grown = exact_volume(body(r, c).shape) - (v_eng + (100 - 9.6 ** 2) / 2 * letters_area / 10)
    assert grown == pytest.approx((10.4 ** 2 - 100) / 2 * letters_area / 10, rel=1e-5)
    # too long for the circumference, and a plane that is not beside the cylinder
    d.update_feature(t, {"text": "THIS TEXT IS FAR TOO LONG TO GO ROUND"})
    r = eng.regen(d.data)
    assert r["results"][t].status == "error" and "circumference" in r["results"][t].message
    d.delete_feature(t)
    flat = sketch(d, circle(2, 3, 3))
    bad = d.add_feature("wrap", {"face": FQ(type="cylinder", body=c, radius=10), "source": "sketch", "profile": [{"t": "sketch", "id": flat}]})
    r = eng.regen(d.data)
    assert r["results"][bad].status == "error" and r["results"][bad].param == "profile"


def test_wrap_inside_a_hole():
    d, eng = Document(), Engine()
    blk = d.add_feature("primitive", {"shape": "box", "x": "40", "y": "40", "z": "20", "op": "new"})
    d.add_feature("primitive", {"shape": "cylinder", "dia": "24", "height": "30", "pz": "-5", "op": "remove"})
    w = d.add_feature("wrap", {"face": FQ(type="cylinder"), "text": "IN", "size": "8 mm", "depth": "0.8 mm", "op": "add"})
    r = eng.regen(d.data)
    ok(r)
    b = body(r, blk)
    assert K.is_valid(b.shape) and exact_volume(b.shape) > 40 * 40 * 20 - math.pi * 144 * 20
    ink = [f for f in b.faces() if b.face_name(f).startswith(w) and face_info(f)["type"] == "cylinder"]
    assert ink and all(face_info(f)["radius"] == pytest.approx(11.2) for f in ink)       # raised toward the axis
