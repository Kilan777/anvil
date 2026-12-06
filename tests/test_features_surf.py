"""Surface and curve modelling: surface results of the profile features, the surface tools (offset, fill, boundary,
split / trim, extend, knit, enclose, thicken, delete / replace face), 3D curves, sweeps with twist / scale / guide,
lofts with end conditions / a path / guides, and the remaining solid features.  Every test checks numbers
(areas, volumes, lengths, normals)."""
import math

import numpy as np
import pytest

from anvil import feature, kernel as K
from anvil.document import Document
from anvil.engine import Engine, run_query, make_ref
from anvil.features import _surf as S
from anvil.geom import bbox, face_info, edge_info
from tests.test_core import rect, build_block, vol
from tests.test_features import ok, face_ref, circle, TOP

feature.load_builtin()
FRONT = [{"t": "plane", "id": "front"}]
RIGHT = [{"t": "plane", "id": "right"}]


def sketch(d, entities, plane=None, constraints=None):
    return d.add_feature("sketch", {"plane": plane or TOP, "entities": entities, "constraints": constraints or []})


def line_sketch(d, pts, plane=None, closed=False):
    """A polyline sketch through the given (x, y) points."""
    E = {}
    for i, (x, y) in enumerate(pts):
        E[f"p{i}"] = {"type": "point", "x": x, "y": y}
    n = len(pts)
    for i in range(n - 1 + (1 if closed else 0)):
        E[f"l{i + 1}"] = {"type": "line", "a": f"p{i}", "b": f"p{(i + 1) % n}"}
    return sketch(d, E, plane)


def arc_sketch(d, c, r, a0, a1, plane=None):
    """An arc from angle a0 to a1 (degrees, counter-clockwise)."""
    p = lambda a: {"type": "point", "x": c[0] + r * math.cos(math.radians(a)), "y": c[1] + r * math.sin(math.radians(a))}  # noqa: E731
    return sketch(d, {"c": {"type": "point", "x": c[0], "y": c[1]}, "a": p(a0), "b": p(a1),
                      "k": {"type": "arc", "c": "c", "a": "a", "b": "b"}}, plane)


def offset_plane(d, z, base="top"):
    return d.add_feature("plane", {"mode": "offset", "base": [{"t": "plane", "id": base}], "distance": f"{z} mm"})


def B(r, bid):
    return r["state"].bodies[bid]


def area(r, bid):
    return K.face_area(B(r, bid).shape)


def length(r, bid):
    return S.shape_length(B(r, bid).shape)


def tight(r, bid):
    return np.array(bbox(B(r, bid).shape, tight=True))


def kinds(r):
    return sorted(b.kind for b in r["state"].bodies.values())


def edge_refs(r, bid, **q):
    """Persistent references to edges of a body chosen by a query."""
    st = r["state"]
    b = st.bodies[bid]
    hs = [hash(e) for e in b.edges()]
    return [make_ref(st, "edge", bid, hs.index(hash(x.edge))) for x in run_query(st, {"t": "q", "kind": "edge", "body": bid, **q})]


def face_refs(r, bid, **q):
    st = r["state"]
    b = st.bodies[bid]
    hs = [hash(f) for f in b.faces()]
    return [make_ref(st, "face", bid, hs.index(hash(x.face))) for x in run_query(st, {"t": "q", "kind": "face", "body": bid, **q})]


def body_ref(bid):
    return [{"t": "body", "id": bid}]


# --------------------------------------------------------------------------- 1. surface results of the profile features
def test_extrude_surface_open_and_closed_curves():
    d, eng = Document(), Engine()
    sk = line_sketch(d, [(0, 0), (30, 0), (30, 20)])                      # an open L: 30 + 20 long
    ex = d.add_feature("extrude", {"op": "surface", "curves": [{"t": "sketch", "id": sk}], "depth": "10 mm"})
    r = eng.regen(d.data)
    ok(r)
    b = B(r, ex)
    assert b.kind == "surface" and b.name == "Surface 1"
    assert area(r, ex) == pytest.approx(50 * 10, rel=1e-9)
    assert sorted(b.face_name(f) for f in b.faces()) == [f"{ex}/side/l1", f"{ex}/side/l2"]
    assert len(S.free_edges(b.shape)) == 6 and not K.solids_of(b.shape)
    # symmetric, and one picked sketch line only
    d.update_feature(ex, {"end": "symmetric", "depth": "8 mm", "curves": [{"t": "skedge", "sketch": sk, "id": "l2"}]})
    r = eng.regen(d.data)
    ok(r)
    assert area(r, ex) == pytest.approx(20 * 8) and tight(r, ex)[:, 2].tolist() == pytest.approx([-4, 4])
    # a closed curve gives a tube without caps
    d2 = Document()
    sk2 = sketch(d2, circle(5))
    ex2 = d2.add_feature("extrude", {"op": "surface", "curves": [{"t": "sketch", "id": sk2}], "depth": "12 mm"})
    r = eng.regen(d2.data)
    ok(r)
    assert area(r, ex2) == pytest.approx(2 * math.pi * 5 * 12, rel=1e-9) and B(r, ex2).kind == "surface"
    # the boundary of a region, a second direction, and the handles
    d3 = Document()
    E, C = rect(20, 10)
    sk3 = d3.add_feature("sketch", {"plane": TOP, "entities": E, "constraints": C})
    r = eng.regen(d3.data)
    key = r["state"].sketches[sk3].regions[0].key
    ex3 = d3.add_feature("extrude", {"op": "surface", "curves": [{"t": "region", "sketch": sk3, "key": key}], "depth": "5 mm",
                                     "second": True, "depth2": "3 mm"})
    r = eng.regen(d3.data)
    ok(r)
    assert area(r, ex3) == pytest.approx(60 * 8) and tight(r, ex3)[:, 2].tolist() == pytest.approx([-3, 5])
    assert [h["param"] for h in r["results"][ex3].info["handles"]] == ["depth", "depth2"]


def test_surface_is_ignored_by_solid_features_and_edit_logic_carries_the_sketch():
    d, eng = Document(), Engine()
    sk = line_sketch(d, [(-30, 5), (30, 5)])
    # created as a solid extrude of an open sketch, then switched to Surface: the sketch moves to the curve list
    ex = d.add_feature("extrude", {"op": "new", "profile": [{"t": "sketch", "id": sk}], "depth": "10 mm"})
    d.update_feature(ex, {"op": "surface"})
    assert d.feature(ex)["params"]["curves"] == [{"t": "sketch", "id": sk}]
    blk, bex = build_block(d, 20, 10, 10)
    r = eng.regen(d.data)
    ok(r)
    assert kinds(r) == ["solid", "surface"]
    assert vol(r["state"], bex) == pytest.approx(2000)                    # "new" next to a surface
    # an Add and a Remove that overlap the surface leave it alone
    E, C = rect(10, 10, 5, 0)
    sk2 = d.add_feature("sketch", {"plane": TOP, "entities": E, "constraints": C})
    d.add_feature("extrude", {"op": "add", "profile": [{"t": "sketch", "id": sk2}], "depth": "20 mm"})
    r = eng.regen(d.data)
    ok(r)
    assert len(r["state"].bodies) == 2 and area(r, ex) == pytest.approx(600)
    assert vol(r["state"], bex) == pytest.approx(2000 + 10 * 10 * 10)
    # up to next: the sheet stops at the block
    d2 = Document()
    build_block(d2, 20, 20, 10)
    pl = offset_plane(d2, 30)
    sk3 = line_sketch(d2, [(2, 10), (18, 10)], [{"t": "plane", "id": pl}])
    ex3 = d2.add_feature("extrude", {"op": "surface", "curves": [{"t": "sketch", "id": sk3}], "end": "up_to_next", "flip": True})
    r = eng.regen(d2.data)
    ok(r)
    assert area(r, ex3) == pytest.approx(16 * 20, rel=1e-9)


def test_revolve_sweep_loft_surfaces():
    d, eng = Document(), Engine()
    sk = line_sketch(d, [(10, 0), (10, 20)], FRONT)                        # a line 10 from the Z axis, on the Front plane
    rv = d.add_feature("revolve", {"op": "surface", "curves": [{"t": "sketch", "id": sk}], "axis": [{"t": "axis", "id": "z"}]})
    r = eng.regen(d.data)
    ok(r)
    assert area(r, rv) == pytest.approx(2 * math.pi * 10 * 20, rel=1e-9) and B(r, rv).kind == "surface"
    d.update_feature(rv, {"end": "blind", "angle": "90 deg"})
    r = eng.regen(d.data)
    ok(r)
    assert area(r, rv) == pytest.approx(0.5 * math.pi * 10 * 20, rel=1e-9)
    # sweep an arc along a line: a quarter cylinder strip
    d2 = Document()
    prof = arc_sketch(d2, (0, 0), 8, 0, 90)                                # on Top
    path = line_sketch(d2, [(8, 0), (8, 25)], FRONT)                       # up from the start of the arc
    sw = d2.add_feature("sweep", {"op": "surface", "curves": [{"t": "sketch", "id": prof}], "path": [{"t": "sketch", "id": path}]})
    r = eng.regen(d2.data)
    ok(r)
    assert area(r, sw) == pytest.approx(0.5 * math.pi * 8 * 25, rel=1e-7)
    # loft between two open lines at different heights: a flat ruled strip
    d3 = Document()
    a = line_sketch(d3, [(0, 0), (20, 0)])
    pl = offset_plane(d3, 15)
    b = line_sketch(d3, [(0, 10), (20, 10)], [{"t": "plane", "id": pl}])
    lf = d3.add_feature("loft", {"op": "surface", "curves": [{"t": "sketch", "id": a}, {"t": "sketch", "id": b}]})
    r = eng.regen(d3.data)
    ok(r)
    assert area(r, lf) == pytest.approx(20 * math.hypot(10, 15), rel=1e-7)
    # two circles: a cone frustum without caps
    d4 = Document()
    c1 = sketch(d4, circle(10))
    pl = offset_plane(d4, 20)
    c2 = sketch(d4, circle(5), [{"t": "plane", "id": pl}])
    lf = d4.add_feature("loft", {"op": "surface", "curves": [{"t": "sketch", "id": c1}, {"t": "sketch", "id": c2}], "ruled": True})
    r = eng.regen(d4.data)
    ok(r)
    assert area(r, lf) == pytest.approx(math.pi * 15 * math.hypot(5, 20), rel=1e-6)
    assert len(S.free_edges(B(r, lf).shape)) == 2


# --------------------------------------------------------------------------- 2. surface tools
def cyl_block(d, r=10, h=30):
    return d.add_feature("primitive", {"shape": "cylinder", "dia": f"{2 * r}", "height": f"{h}", "op": "new"})


def test_offset_surface_of_faces_and_surfaces():
    d, eng = Document(), Engine()
    cyl = cyl_block(d)
    r = eng.regen(d.data)
    wall = face_refs(r, cyl, type="cylinder")
    of = d.add_feature("offset_surface", {"faces": wall, "distance": "2 mm"})
    r = eng.regen(d.data)
    ok(r)
    assert B(r, of).kind == "surface" and area(r, of) == pytest.approx(2 * math.pi * 12 * 30, rel=1e-9)
    assert vol(r["state"], cyl) == pytest.approx(math.pi * 100 * 30)             # the part is untouched
    assert r["results"][of].info["handles"][0]["param"] == "distance"
    d.update_feature(of, {"flip": True})
    r = eng.regen(d.data)
    ok(r)
    assert area(r, of) == pytest.approx(2 * math.pi * 8 * 30, rel=1e-9)
    d.update_feature(of, {"distance": "0 mm"})                                    # 0 copies the face
    r = eng.regen(d.data)
    ok(r)
    assert area(r, of) == pytest.approx(2 * math.pi * 10 * 30, rel=1e-9)
    # two faces of a box that share an edge stay joined, and the corner is extended to meet
    d2 = Document()
    bx = d2.add_feature("primitive", {"shape": "box", "x": "20", "y": "20", "z": "20", "op": "new"})
    r = eng.regen(d2.data)
    two = face_refs(r, bx, normal="+x") + face_refs(r, bx, normal="+z")
    of2 = d2.add_feature("offset_surface", {"faces": two, "distance": "2 mm"})
    r = eng.regen(d2.data)
    ok(r)
    assert area(r, of2) == pytest.approx(2 * 22 * 20, rel=1e-9) and len(B(r, of2).faces()) == 2
    assert len(S.components(B(r, of2).shape)) == 1
    # a whole surface body
    of3 = d2.add_feature("offset_surface", {"faces": body_ref(of2), "distance": "1 mm"})
    r = eng.regen(d2.data)
    ok(r)
    assert area(r, of3) == pytest.approx(2 * 23 * 20, rel=1e-9)


def open_box(d, w=30, h=20, t=10):
    """Four walls as one surface: a rectangle extruded as a surface."""
    E, C = rect(w, h)
    sk = d.add_feature("sketch", {"plane": TOP, "entities": E, "constraints": C})
    ex = d.add_feature("extrude", {"op": "surface", "curves": [{"t": "sketch", "id": sk}], "depth": f"{t} mm"})
    return sk, ex


def test_fill_flat_and_knit_into_a_solid():
    d, eng = Document(), Engine()
    sk, ex = open_box(d)
    r = eng.regen(d.data)
    ok(r)
    assert area(r, ex) == pytest.approx(2 * (30 + 20) * 10) and len(S.free_edges(B(r, ex).shape)) == 8
    top = edge_refs(r, ex, at="max z")
    bot = edge_refs(r, ex, at="min z")
    assert len(top) == 4 and len(bot) == 4
    f1 = d.add_feature("fill", {"edges": top})
    r = eng.regen(d.data)
    ok(r)
    assert B(r, f1).kind == "surface" and area(r, f1) == pytest.approx(600, rel=1e-9)
    assert face_info(B(r, f1).faces()[0])["type"] == "plane"
    # the bottom from the sketch itself, added to the walls: one surface with the top still open
    f2 = d.add_feature("fill", {"edges": bot, "op": "add"})
    r = eng.regen(d.data)
    ok(r)
    assert f2 not in r["state"].bodies and area(r, ex) == pytest.approx(1000 + 600, rel=1e-9)
    assert r["results"][f2].info["open_edges"] == 4 and B(r, ex).kind == "surface"
    assert f"{f2}/fill" in [B(r, ex).face_name(f) for f in B(r, ex).faces()]
    # knit the lid on: watertight, so it becomes a solid part with the volume of the box
    kn = d.add_feature("knit", {"surfaces": body_ref(ex) + body_ref(f1)})
    r = eng.regen(d.data)
    ok(r)
    assert kinds(r) == ["solid"] and vol(r["state"], ex) == pytest.approx(30 * 20 * 10, rel=1e-9)
    assert B(r, ex).name == "Part 1" and r["results"][kn].info["open_edges"] == 0
    names = sorted(B(r, ex).face_name(f) for f in B(r, ex).faces())
    assert names == sorted([f"{ex}/side/l{i}" for i in (1, 2, 3, 4)] + [f"{f1}/fill", f"{f2}/fill"])
    # a later solid feature now works on it
    fl = d.add_feature("fillet", {"edges": [{"t": "q", "kind": "edge", "parallel": "z"}], "radius": "2 mm"})
    r = eng.regen(d.data)
    ok(r)
    assert vol(r["state"], ex) == pytest.approx(6000 - (4 - math.pi) * 4 * 10, rel=1e-6)
    # without "make a solid" the knit result stays a (closed) surface
    d.update_feature(kn, {"solid": False})
    d.delete_feature(fl)
    r = eng.regen(d.data)
    ok(r)
    assert kinds(r) == ["surface"] and area(r, ex) == pytest.approx(2 * 600 + 1000, rel=1e-9)


def holed_sheet(d):
    """A quarter-cylinder sheet (r 20, 40 tall) with a window cut through it; returns (sheet id, window edge refs)."""
    arc = arc_sketch(d, (0, 0), 20, 0, 90)
    sh = d.add_feature("extrude", {"op": "surface", "curves": [{"t": "sketch", "id": arc}], "depth": "40 mm"})
    # split the face with a rectangle drawn on a plane square to the 45 degree direction, then delete the middle
    pl = d.add_feature("plane", {"mode": "offset", "base": FRONT, "distance": "-30 mm"})
    return arc, sh


def test_fill_tangent_patch_in_a_curved_surface():
    d, eng = Document(), Engine()
    arc = arc_sketch(d, (0, 0), 20, 20, 70)
    sh = d.add_feature("extrude", {"op": "surface", "curves": [{"t": "sketch", "id": arc}], "depth": "40 mm"})
    # a window: split the face with a rectangle sketched on the Front plane (projected along Y), delete the middle
    win = line_sketch(d, [(8, 14), (14, 14), (14, 26), (8, 26)], FRONT, closed=True)
    sp = d.add_feature("split", {"mode": "face", "faces": [{"t": "q", "kind": "face", "body": sh}], "plane": [{"t": "sketch", "id": win}]})
    r = eng.regen(d.data)
    ok(r)
    assert len(B(r, sh).faces()) == 2
    small = min(B(r, sh).faces(), key=K.face_area)
    a_win = K.face_area(small)
    total = math.radians(50) * 20 * 40
    assert area(r, sh) == pytest.approx(total, rel=1e-9)
    # exact area of the window: 12 tall, between x = 8 and x = 14 on the r 20 cylinder
    exact = 12 * 20 * (math.acos(8 / 20) - math.acos(14 / 20))
    assert a_win == pytest.approx(exact, rel=1e-7)
    dl = d.add_feature("delete_face", {"faces": face_refs(r, sh, area=[a_win - 1e-3, a_win + 1e-3]), "mode": "open"})
    r = eng.regen(d.data)
    ok(r)
    assert area(r, sh) == pytest.approx(total - exact, rel=1e-7) and len(S.free_edges(B(r, sh).shape)) == 8
    hole = [e for e in edge_refs(r, sh) if 8 - 1e-6 <= e["sig"]["c"][0] <= 14 + 1e-6 and 14 - 1e-6 <= e["sig"]["c"][2] <= 26 + 1e-6]
    assert len(hole) == 4
    for cont, tol_deg, tol_r in (("position", 0.5, 0.05), ("tangent", 0.01, 0.01), ("curvature", 0.01, 0.001)):
        fl = d.add_feature("fill", {"edges": hole, "continuity": cont})
        r = eng.regen(d.data)
        ok(r)
        patch = B(r, fl).faces()[0]
        assert K.face_area(patch) == pytest.approx(exact, rel=2e-4)
        # tangency: the patch normal along its boundary against the cylinder's (radial) normal
        worst = 0.0
        for e in B(r, fl).edges():
            i = edge_info(e)
            c = np.array(i["centroid"])
            n = K.face_normal_at(patch, c)
            radial = np.array([c[0], c[1], 0.0]) / math.hypot(c[0], c[1])
            worst = max(worst, math.degrees(math.acos(min(1.0, abs(float(n @ radial))))))
        assert worst < tol_deg, (cont, worst)
        # the middle of the patch lies on the cylinder (closely for tangent, better for curvature)
        mid = K.face_sample(patch)[0]
        assert abs(math.hypot(mid[0], mid[1]) - 20) < tol_r, (cont, math.hypot(mid[0], mid[1]))
        d.delete_feature(fl)
    # added to the sheet it closes: one surface again, no opening left
    fl = d.add_feature("fill", {"edges": hole, "continuity": "tangent", "op": "add"})
    r = eng.regen(d.data)
    ok(r)
    assert len(r["state"].bodies) == 1 and len(S.free_edges(B(r, sh).shape)) == 4
    assert area(r, sh) == pytest.approx(total, rel=1e-5)


def test_fill_reports_tangency_it_cannot_meet_and_takes_guide_points():
    d, eng = Document(), Engine()
    c = sketch(d, circle(10))
    tube = d.add_feature("extrude", {"op": "surface", "curves": [{"t": "sketch", "id": c}], "depth": "20 mm"})
    r = eng.regen(d.data)
    top = edge_refs(r, tube, at="max z")
    fl = d.add_feature("fill", {"edges": top, "continuity": "tangent"})
    r = eng.regen(d.data)
    # a patch across the end of a tube cannot leave along the tube wall: it stays flat and says so
    assert r["results"][fl].status == "warn" and "tangent" in r["results"][fl].message
    assert area(r, fl) == pytest.approx(math.pi * 100, rel=1e-3)
    # sketch curves have no face to be tangent to
    d2 = Document()
    sq = line_sketch(d2, [(0, 0), (20, 0), (20, 20), (0, 20)], closed=True)
    apex = sketch(d2, {"p": {"type": "point", "x": 10, "y": 10}}, [{"t": "plane", "id": offset_plane(d2, 6)}])
    fl = d2.add_feature("fill", {"edges": [{"t": "sketch", "id": sq}], "continuity": "tangent"})
    r = eng.regen(d2.data)
    assert r["results"][fl].status == "warn" and area(r, fl) == pytest.approx(400)
    # a guide point lifts the patch into a dome through that point
    d2.update_feature(fl, {"continuity": "position", "guides": [{"t": "skpoint", "sketch": apex, "id": "p"}]})
    r = eng.regen(d2.data)
    ok(r)
    assert area(r, fl) > 410 and K._dist_to_shape(B(r, fl).shape, [10, 10, 6]) < 1e-3
    assert tight(r, fl)[1][2] == pytest.approx(6, abs=0.05)


def test_enclose_surfaces_and_planes():
    d, eng = Document(), Engine()
    c = sketch(d, circle(10))
    tube = d.add_feature("extrude", {"op": "surface", "curves": [{"t": "sketch", "id": c}], "depth": "50 mm", "end": "symmetric"})
    p1 = offset_plane(d, 5)
    p2 = offset_plane(d, 20)
    en = d.add_feature("enclose", {"surfaces": body_ref(tube) + [{"t": "plane", "id": p1}, {"t": "plane", "id": p2}]})
    r = eng.regen(d.data)
    ok(r)
    assert kinds(r) == ["solid"] and vol(r["state"], en) == pytest.approx(math.pi * 100 * 15, rel=1e-9)
    assert tight(r, en)[:, 2].tolist() == pytest.approx([5, 20])
    assert f"{tube}/side/k" in [B(r, en).face_name(f) for f in B(r, en).faces()]
    d.update_feature(en, {"keep": True})
    r = eng.regen(d.data)
    ok(r)
    assert kinds(r) == ["solid", "surface"]
    # surfaces that do not close anything off
    d.update_feature(en, {"surfaces": body_ref(tube) + [{"t": "plane", "id": p1}]})
    r = eng.regen(d.data)
    assert r["results"][en].status == "error" and r["results"][en].param == "surfaces"
    # used as a cut: Remove takes the enclosed volume out of a block
    d2 = Document()
    blk = d2.add_feature("primitive", {"shape": "box", "x": "40", "y": "40", "z": "10", "op": "new"})
    c2 = sketch(d2, circle(10))
    tube2 = d2.add_feature("extrude", {"op": "surface", "curves": [{"t": "sketch", "id": c2}], "depth": "50 mm", "end": "symmetric"})
    q1, q2 = offset_plane(d2, 4), offset_plane(d2, 20)
    d2.add_feature("enclose", {"op": "remove", "surfaces": body_ref(tube2) + [{"t": "plane", "id": q1}, {"t": "plane", "id": q2}]})
    r = eng.regen(d2.data)
    ok(r)
    assert kinds(r) == ["solid"] and vol(r["state"], blk) == pytest.approx(16000 - math.pi * 100 * 6, rel=1e-9)


def test_thicken_a_surface_body():
    d, eng = Document(), Engine()
    arc = arc_sketch(d, (0, 0), 20, 0, 90)
    sh = d.add_feature("extrude", {"op": "surface", "curves": [{"t": "sketch", "id": arc}], "depth": "30 mm"})
    th = d.add_feature("thicken", {"faces": body_ref(sh), "thickness": "2 mm", "op": "new", "side": "both"})
    r = eng.regen(d.data)
    ok(r)
    assert kinds(r) == ["solid", "surface"]
    assert vol(r["state"], th) == pytest.approx(math.pi / 4 * (21 ** 2 - 19 ** 2) * 30, rel=1e-7)
    d.update_feature(th, {"side": "out", "faces": [{"t": "q", "kind": "face", "body": sh}]})
    r = eng.regen(d.data)
    ok(r)
    v = vol(r["state"], th)
    assert v == pytest.approx(math.pi / 4 * (22 ** 2 - 20 ** 2) * 30, rel=1e-7) or \
        v == pytest.approx(math.pi / 4 * (20 ** 2 - 18 ** 2) * 30, rel=1e-7)


def test_split_part_with_a_surface_and_split_faces():
    d, eng = Document(), Engine()
    blk = d.add_feature("primitive", {"shape": "box", "x": "40", "y": "20", "z": "20", "op": "new"})      # x -20..20, z 0..20
    arc = arc_sketch(d, (0, -30), 40, 60, 120, FRONT)                    # an arc through (0, 10) on the Front plane (x, z)
    sheet = d.add_feature("extrude", {"op": "surface", "curves": [{"t": "sketch", "id": arc}], "depth": "60 mm", "end": "symmetric"})
    sp = d.add_feature("split", {"bodies": body_ref(blk), "plane": body_ref(sheet)})
    r = eng.regen(d.data)
    ok(r)
    solids = [b for b in r["state"].bodies.values() if b.kind == "solid"]
    assert len(solids) == 2 and sum(K.volume(b.shape) for b in solids) == pytest.approx(16000, rel=1e-9)
    # the lower piece: under the arc z = -30 + sqrt(1600 - x^2), x in -20..20, 20 deep
    seg = 2 * (0.5 * (20 * math.sqrt(1600 - 400) + 1600 * math.asin(20 / 40))) - 30 * 40
    vols = sorted(K.volume(b.shape) for b in solids)
    assert vols == pytest.approx(sorted([seg * 20, 16000 - seg * 20]), rel=1e-7)
    assert sorted(b.name for b in solids) == ["Part 1", "Part 2"] and sheet in r["state"].bodies
    # keep one side only, and use up the tool
    d.update_feature(sp, {"keep": "back", "keep_tools": False})
    r = eng.regen(d.data)
    ok(r)
    assert kinds(r) == ["solid"]
    v_back = vol(r["state"], blk)
    d.update_feature(sp, {"keep": "front"})
    r = eng.regen(d.data)
    ok(r)
    assert v_back + vol(r["state"], blk) == pytest.approx(16000, rel=1e-9) and abs(v_back - vol(r["state"], blk)) > 100
    # split faces: a circle sketched above the block divides the top face only
    d2 = Document()
    blk = d2.add_feature("primitive", {"shape": "box", "x": "40", "y": "20", "z": "20", "op": "new"})
    c = sketch(d2, circle(5))
    r = eng.regen(d2.data)
    sf = d2.add_feature("split", {"mode": "face", "faces": face_refs(r, blk, normal="+z"), "plane": [{"t": "sketch", "id": c}]})
    r = eng.regen(d2.data)
    ok(r)
    b = B(r, blk)
    assert b.kind == "solid" and len(b.faces()) == 7 and vol(r["state"], blk) == pytest.approx(16000)
    tops = sorted(K.face_area(f) for f in b.faces() if abs(face_info(f)["centroid"][2] - 20) < 1e-9)
    assert tops == pytest.approx([math.pi * 25, 800 - math.pi * 25], rel=1e-9)
    assert [b.face_name(f) for f in b.faces()].count(f"{blk}/end") == 2        # both halves keep the top's name
    # the new face can be worked on: push the disc down 3 mm
    disc = face_refs(r, blk, type="plane", area=[math.pi * 25 - 1e-6, math.pi * 25 + 1e-6])
    d2.add_feature("move_face", {"faces": disc, "distance": "-3 mm"})
    r = eng.regen(d2.data)
    ok(r)
    assert vol(r["state"], blk) == pytest.approx(16000 - math.pi * 25 * 3, rel=1e-9)
    # a plane through the side faces: all four are divided, the part stays one
    d3 = Document()
    blk = d3.add_feature("primitive", {"shape": "box", "x": "40", "y": "20", "z": "20", "op": "new"})
    pl = offset_plane(d3, 5)
    sf = d3.add_feature("split", {"mode": "face", "faces": [{"t": "q", "kind": "face", "perpendicular": "z"}], "plane": [{"t": "plane", "id": pl}]})
    r = eng.regen(d3.data)
    ok(r)
    assert len(B(r, blk).faces()) == 10 and len(r["state"].bodies) == 1 and r["results"][sf].info["faces"] == 8
    # a tool that stops short of the face edge is reported
    d4 = Document()
    blk = d4.add_feature("primitive", {"shape": "box", "x": "40", "y": "20", "z": "20", "op": "new"})
    ln = line_sketch(d4, [(-5, 0), (5, 0)])
    r = eng.regen(d4.data)
    sf = d4.add_feature("split", {"mode": "face", "faces": face_refs(r, blk, normal="+z"), "plane": [{"t": "sketch", "id": ln}]})
    r = eng.regen(d4.data)
    assert r["results"][sf].status == "error" and r["results"][sf].param == "plane"
    # a surface is split by a plane, a curve too
    d5 = Document()
    ls = line_sketch(d5, [(0, 0), (30, 0)])
    sh = d5.add_feature("extrude", {"op": "surface", "curves": [{"t": "sketch", "id": ls}], "depth": "20 mm"})
    pr = d5.add_feature("plane", {"mode": "offset", "base": RIGHT, "distance": "10 mm"})
    d5.add_feature("split", {"bodies": body_ref(sh), "plane": [{"t": "plane", "id": pr}]})
    r = eng.regen(d5.data)
    ok(r)
    assert kinds(r) == ["surface", "surface"]
    assert sorted(K.face_area(b.shape) for b in r["state"].bodies.values()) == pytest.approx([200, 400])


def test_delete_face_cap_and_leave_open():
    d, eng = Document(), Engine()
    sk, ex = build_block(d, 40, 20, 10)
    hole_sk = sketch(d, circle(4, 20, 10))
    d.add_feature("extrude", {"profile": [{"t": "sketch", "id": hole_sk}], "end": "through_all", "op": "remove", "flip": True})
    r = eng.regen(d.data)
    ok(r)
    v0 = vol(r["state"], ex)
    assert v0 == pytest.approx(8000 - math.pi * 16 * 10)
    top = face_refs(r, ex, normal="+z")
    dl = d.add_feature("delete_face", {"faces": top, "mode": "open"})
    r = eng.regen(d.data)
    ok(r)
    b = B(r, ex)
    assert b.kind == "surface" and b.name == "Surface 1" and len(b.faces()) == 6
    assert K.face_area(b.shape) == pytest.approx(800 - math.pi * 16 + 2 * (40 + 20) * 10 + 2 * math.pi * 4 * 10, rel=1e-9)
    assert len(S.free_edges(b.shape)) == 5
    # cap: the opening is closed with a patch again: for a flat top this gives the solid back (without the hole's rim)
    d.update_feature(dl, {"mode": "cap"})
    r = eng.regen(d.data)
    ok(r)
    assert B(r, ex).kind == "solid" and vol(r["state"], ex) == pytest.approx(v0, rel=1e-9)
    assert f"{dl}/cap" in [B(r, ex).face_name(f) for f in B(r, ex).faces()]
    # heal on the wall of the hole still removes the hole
    d.update_feature(dl, {"mode": "heal", "faces": face_refs(eng.regen(d.data, upto=4), ex, type="cylinder")})
    r = eng.regen(d.data)
    ok(r)
    assert vol(r["state"], ex) == pytest.approx(8000, rel=1e-9)


def test_replace_face_with_a_plane_and_a_surface():
    d, eng = Document(), Engine()
    blk = d.add_feature("primitive", {"shape": "box", "x": "40", "y": "20", "z": "20", "op": "new"})      # z 0..20
    r = eng.regen(d.data)
    top = face_refs(r, blk, normal="+z")
    # a slanted plane through (x, z) = (-20, 30) and (20, 10): the top follows it, mean height 20 -> same volume
    ln = line_sketch(d, [(-20, 30), (20, 10)], FRONT)
    pl = d.add_feature("extrude", {"op": "surface", "curves": [{"t": "sketch", "id": ln}], "depth": "5 mm"})
    rp = d.add_feature("replace_face", {"faces": top, "target": body_ref(pl)})
    r = eng.regen(d.data)
    ok(r)
    assert vol(r["state"], blk) == pytest.approx(40 * 20 * 20, rel=1e-9)
    bb = tight(r, blk)
    assert bb[1][2] == pytest.approx(30) and bb[0][2] == pytest.approx(0)
    names = [B(r, blk).face_name(f) for f in B(r, blk).faces()]
    assert len(names) == 6 and names.count(top[0]["name"]) == 1                   # the new top keeps the old top's name
    new_top = [f for f in B(r, blk).faces() if B(r, blk).face_name(f) == top[0]["name"]][0]
    assert face_info(new_top)["area"] == pytest.approx(20 * math.hypot(40, 20), rel=1e-9)
    # offset from the target
    d.update_feature(rp, {"offset": "2 mm"})
    r = eng.regen(d.data)
    ok(r)
    assert vol(r["state"], blk) == pytest.approx(16000 + 800 * 2 / math.cos(math.atan2(20, 40)), rel=1e-9)
    # a curved target: an arc sheet that dips into the block
    d2 = Document()
    blk = d2.add_feature("primitive", {"shape": "box", "x": "40", "y": "20", "z": "20", "op": "new"})
    arc = arc_sketch(d2, (0, -30), 40, 55, 125, FRONT)                    # crosses x = +-20 at z = -30 + sqrt(1200) = 4.64
    sheet = d2.add_feature("extrude", {"op": "surface", "curves": [{"t": "sketch", "id": arc}], "depth": "50 mm", "end": "symmetric"})
    r = eng.regen(d2.data)
    top = face_refs(r, blk, normal="+z")
    d2.add_feature("replace_face", {"faces": top, "target": body_ref(sheet)})
    r = eng.regen(d2.data)
    ok(r)
    seg = 2 * (0.5 * (20 * math.sqrt(1600 - 400) + 1600 * math.asin(20 / 40))) - 30 * 40
    assert vol(r["state"], blk) == pytest.approx(seg * 20, rel=1e-7)
    assert sorted(face_info(f)["type"] for f in B(r, blk).faces()).count("cylinder") == 1


def test_extend_surface():
    d, eng = Document(), Engine()
    ls = line_sketch(d, [(0, 0), (30, 0)])
    sh = d.add_feature("extrude", {"op": "surface", "curves": [{"t": "sketch", "id": ls}], "depth": "20 mm"})
    r = eng.regen(d.data)
    top = edge_refs(r, sh, at="max z")
    ext = d.add_feature("extend_surface", {"edges": top, "distance": "5 mm"})
    r = eng.regen(d.data)
    ok(r)
    assert area(r, sh) == pytest.approx(30 * 25, rel=1e-9) and len(B(r, sh).faces()) == 1
    assert tight(r, sh)[:, 2].tolist() == pytest.approx([0, 25])
    assert [B(r, sh).face_name(f) for f in B(r, sh).faces()] == [f"{sh}/side/l1"]
    h = r["results"][ext].info["handles"][0]
    assert h["param"] == "distance" and h["dir"] == pytest.approx([0, 0, 1], abs=1e-6)
    # the whole surface: every open edge moves out
    d.update_feature(ext, {"edges": body_ref(sh), "distance": "2 mm"})
    r = eng.regen(d.data)
    ok(r)
    assert area(r, sh) == pytest.approx(34 * 24, rel=1e-9)
    # a cylinder sheet extended past its straight edge keeps its radius
    d2 = Document()
    arc = arc_sketch(d2, (0, 0), 20, 0, 90)
    sh2 = d2.add_feature("extrude", {"op": "surface", "curves": [{"t": "sketch", "id": arc}], "depth": "10 mm"})
    r = eng.regen(d2.data)
    straight = [e for e in edge_refs(r, sh2, type="line") if abs(e["sig"]["c"][1]) < 1e-6]         # the edge at angle 0
    d2.add_feature("extend_surface", {"edges": straight, "distance": f"{math.radians(30) * 20} mm"})
    r = eng.regen(d2.data)
    ok(r)
    assert area(r, sh2) == pytest.approx(math.radians(120) * 20 * 10, rel=1e-7)
    f = B(r, sh2).faces()[0]
    assert face_info(f)["type"] == "cylinder" and face_info(f)["radius"] == pytest.approx(20)
    # a trimmed face (a fill patch) gets a tangent strip
    d3 = Document()
    tri = line_sketch(d3, [(0, 0), (30, 0), (0, 20)], closed=True)
    fl = d3.add_feature("fill", {"edges": [{"t": "sketch", "id": tri}]})
    r = eng.regen(d3.data)
    ok(r)
    hyp = [e for e in edge_refs(r, fl) if e["sig"]["len"] > 31]
    d3.add_feature("extend_surface", {"edges": hyp, "distance": "4 mm"})
    r = eng.regen(d3.data)
    ok(r)
    assert area(r, fl) == pytest.approx(300 + 4 * math.hypot(30, 20), rel=1e-9) and len(B(r, fl).faces()) == 2


def test_boundary_surface():
    d, eng = Document(), Engine()
    a = line_sketch(d, [(0, 0), (20, 0)])
    pl = offset_plane(d, 15)
    b = line_sketch(d, [(0, 10), (20, 10)], [{"t": "plane", "id": pl}])
    bs = d.add_feature("boundary_surface", {"u": [{"t": "sketch", "id": a}, {"t": "sketch", "id": b}]})
    r = eng.regen(d.data)
    ok(r)
    assert B(r, bs).kind == "surface" and area(r, bs) == pytest.approx(20 * math.hypot(10, 15), rel=1e-7)
    # two directions: two arcs (U) joined by two lines (V): a cylinder patch, reproduced within the fit tolerance
    d2 = Document()
    u1 = arc_sketch(d2, (0, 0), 20, 30, 60)
    p30 = offset_plane(d2, 30)
    u2 = arc_sketch(d2, (0, 0), 20, 30, 60, [{"t": "plane", "id": p30}])
    r = eng.regen(d2.data)
    # the straight sides as 3D curves between the arc ends
    v1 = d2.add_feature("bridging_curve", {"start": [{"t": "skpoint", "sketch": u1, "id": "a"}], "end": [{"t": "skpoint", "sketch": u2, "id": "a"}], "match": "position"})
    v2 = d2.add_feature("bridging_curve", {"start": [{"t": "skpoint", "sketch": u1, "id": "b"}], "end": [{"t": "skpoint", "sketch": u2, "id": "b"}], "match": "position"})
    r = eng.regen(d2.data)
    ok(r)
    bs = d2.add_feature("boundary_surface", {"u": [{"t": "sketch", "id": u1}, {"t": "sketch", "id": u2}],
                                             "v": edge_refs(r, v1) + edge_refs(r, v2)})
    r = eng.regen(d2.data)
    ok(r)
    exact = math.radians(30) * 20 * 30
    assert area(r, bs) == pytest.approx(exact, rel=1e-4)
    mid = K.face_sample(B(r, bs).faces()[0])[0]
    assert math.hypot(mid[0], mid[1]) == pytest.approx(20, abs=0.05)
    # a third arc half way up, as an inner curve the patch must pass through
    p15 = offset_plane(d2, 15)
    um = arc_sketch(d2, (0, 0), 20, 30, 60, [{"t": "plane", "id": p15}])
    d2.move_feature(um, d2.index(bs))
    d2.move_feature(p15, d2.index(um))
    d2.update_feature(bs, {"u": [{"t": "sketch", "id": u1}, {"t": "sketch", "id": um}, {"t": "sketch", "id": u2}]})
    r = eng.regen(d2.data)
    ok(r)
    mid = K.face_sample(B(r, bs).faces()[0])[0]
    assert area(r, bs) == pytest.approx(exact, rel=2e-3)
    assert math.hypot(mid[0], mid[1]) == pytest.approx(20, abs=0.05)


# --------------------------------------------------------------------------- 3. curves
def pt_sketch(d, pts, plane=None):
    return sketch(d, {f"p{i}": {"type": "point", "x": x, "y": y} for i, (x, y) in enumerate(pts)}, plane)


def curve_points(body, n=25):
    out = []
    for e in body.edges():
        from OCP.BRepAdaptor import BRepAdaptor_Curve
        ad = BRepAdaptor_Curve(e)
        for k in range(n + 1):
            q = ad.Value(ad.FirstParameter() + (ad.LastParameter() - ad.FirstParameter()) * k / n)
            out.append([q.X(), q.Y(), q.Z()])
    return np.array(out)


def test_fit_spline_3d_through_points():
    d, eng = Document(), Engine()
    a = pt_sketch(d, [(0, 0), (20, 10)])
    pl = offset_plane(d, 15)
    b = pt_sketch(d, [(10, 30), (40, 20)], [{"t": "plane", "id": pl}])
    pts = [{"t": "skpoint", "sketch": a, "id": "p0"}, {"t": "skpoint", "sketch": a, "id": "p1"},
           {"t": "skpoint", "sketch": b, "id": "p0"}, {"t": "skpoint", "sketch": b, "id": "p1"}]
    sp = d.add_feature("spline3d", {"points": pts})
    r = eng.regen(d.data)
    ok(r)
    body = B(r, sp)
    assert body.kind == "curve" and body.name == "Curve 1" and len(body.edges()) == 1
    want = np.array([[0, 0, 0], [20, 10, 0], [10, 30, 15], [40, 20, 15]], float)
    for w in want:                                               # it passes through every point
        assert K._dist_to_shape(body.shape, w) < 1e-7
    chord = sum(np.linalg.norm(want[i + 1] - want[i]) for i in range(3))
    L = length(r, sp)
    assert chord < L < 1.5 * chord and r["results"][sp].info["length"] == pytest.approx(L, rel=1e-6)
    # a start direction: the curve leaves the first point along +X
    d.update_feature(sp, {"start_dir": [{"t": "axis", "id": "x"}]})
    r = eng.regen(d.data)
    ok(r)
    p0, t0, _ = S.edge_end(B(r, sp).edges()[0], False)
    assert p0 == pytest.approx([0, 0, 0], abs=1e-9) and (-t0) == pytest.approx([1, 0, 0], abs=1e-7)
    # closed
    d.update_feature(sp, {"closed": True})
    r = eng.regen(d.data)
    ok(r)
    a_, b_, closed = S.wire_ends(B(r, sp).shape)
    assert closed and length(r, sp) > chord + np.linalg.norm(want[0] - want[3])
    # the curve is a sweep path: a 2 mm circle swept along it has about area * length of volume
    d.update_feature(sp, {"closed": False, "start_dir": []})
    c = sketch(d, circle(1), RIGHT)
    r = eng.regen(d.data)
    L = length(r, sp)
    sw = d.add_feature("sweep", {"op": "new", "profile": [{"t": "sketch", "id": c}], "path": edge_refs(r, sp)})
    r = eng.regen(d.data)
    ok(r)
    assert 0.85 * math.pi * L < vol(r["state"], sw) <= math.pi * L * 1.001      # the profile is not quite square to the path


def test_projected_curve_from_two_sketches_and_onto_a_face():
    d, eng = Document(), Engine()
    a = sketch(d, circle(10))                                    # seen from above: a circle
    b = line_sketch(d, [(-15, 0), (15, 15)], FRONT)              # seen from the front: the line z = 7.5 + x / 2
    pc = d.add_feature("projected_curve", {"a": [{"t": "sketch", "id": a}], "b": [{"t": "sketch", "id": b}]})
    r = eng.regen(d.data)
    ok(r)
    body = B(r, pc)
    assert body.kind == "curve"
    P = curve_points(body)
    assert np.allclose(np.hypot(P[:, 0], P[:, 1]), 10, atol=1e-7) and np.allclose(P[:, 2], 7.5 + P[:, 0] / 2, atol=1e-7)
    # an ellipse with half axes 10 and 10 * sqrt(1.25): its perimeter by numerical integration
    t = (np.arange(200000) + 0.5) * (2 * math.pi / 200000)
    per = float(np.sqrt(125 * np.sin(t) ** 2 + 100 * np.cos(t) ** 2).sum() * (2 * math.pi / 200000))
    assert length(r, pc) == pytest.approx(per, rel=1e-8)
    _, _, closed = S.wire_ends(body.shape) if body.shape.ShapeType().name == "TopAbs_WIRE" else (0, 0, True)
    assert closed
    # parallel sketches cannot work
    c = sketch(d, circle(4), [{"t": "plane", "id": offset_plane(d, 5)}])
    bad = d.add_feature("projected_curve", {"a": [{"t": "sketch", "id": a}], "b": [{"t": "sketch", "id": c}]})
    r = eng.regen(d.data)
    assert r["results"][bad].status == "error" and r["results"][bad].param == "b"
    # a line dropped onto a cylinder: an arc of the cylinder (the nearest piece only, both with "all")
    d2 = Document()
    cyl = cyl_block(d2, 10, 30)
    pl = d2.add_feature("plane", {"mode": "offset", "base": FRONT, "distance": "-20 mm"})       # y = +20? either side works
    ln = line_sketch(d2, [(-5, 15), (5, 15)], [{"t": "plane", "id": pl}])
    r = eng.regen(d2.data)
    pj = d2.add_feature("projected_curve", {"mode": "face", "curves": [{"t": "sketch", "id": ln}],
                                            "targets": face_refs(r, cyl, type="cylinder")})
    r = eng.regen(d2.data)
    ok(r)
    arc = 2 * 10 * math.asin(5 / 10)
    assert length(r, pj) == pytest.approx(arc, rel=1e-7)
    P = curve_points(B(r, pj))
    assert np.allclose(np.hypot(P[:, 0], P[:, 1]), 10, atol=1e-7) and np.allclose(P[:, 2], 15, atol=1e-7)
    side = np.sign(P[:, 1].mean())
    sk_y = r["state"].sketches[ln].plane.origin[1]
    assert side == np.sign(sk_y)                                  # the piece on the side of the sketch
    d2.update_feature(pj, {"keep": "all"})
    r = eng.regen(d2.data)
    ok(r)
    assert length(r, pj) == pytest.approx(2 * arc, rel=1e-7)


def test_intersection_composite_and_bridging_curves():
    d, eng = Document(), Engine()
    cyl = cyl_block(d, 10, 30)
    pl = d.add_feature("plane", {"mode": "offset", "base": TOP, "distance": "12 mm"})
    ic = d.add_feature("intersection_curve", {"a": body_ref(cyl), "b": [{"t": "plane", "id": pl}]})
    r = eng.regen(d.data)
    ok(r)
    assert B(r, ic).kind == "curve" and length(r, ic) == pytest.approx(2 * math.pi * 10, rel=1e-9)
    assert curve_points(B(r, ic))[:, 2] == pytest.approx(12)
    # surface / surface: two crossing sheets meet in a straight line
    d2 = Document()
    a = line_sketch(d2, [(-10, 0), (10, 0)])
    sa = d2.add_feature("extrude", {"op": "surface", "curves": [{"t": "sketch", "id": a}], "depth": "20 mm"})
    b = line_sketch(d2, [(0, -8), (0, 8)])
    sb = d2.add_feature("extrude", {"op": "surface", "curves": [{"t": "sketch", "id": b}], "depth": "14 mm"})
    ic = d2.add_feature("intersection_curve", {"a": body_ref(sa), "b": body_ref(sb)})
    r = eng.regen(d2.data)
    ok(r)
    assert length(r, ic) == pytest.approx(14, rel=1e-9)
    assert d2.add_feature("intersection_curve", {"a": body_ref(sa), "b": [{"t": "plane", "id": "front"}]})   # coplanar: no curve
    # composite: three edges of a box as one path, picked afterwards with a single click
    d3 = Document()
    bx = d3.add_feature("primitive", {"shape": "box", "x": "30", "y": "20", "z": "10", "op": "new", "centered": False})
    r = eng.regen(d3.data)
    es = [e for e in edge_refs(r, bx) if e["sig"]["c"] in ([15.0, 0.0, 10.0], [30.0, 10.0, 10.0], [30.0, 20.0, 5.0])]
    assert len(es) == 3
    cc = d3.add_feature("composite_curve", {"edges": es})
    r = eng.regen(d3.data)
    ok(r)
    assert B(r, cc).kind == "curve" and length(r, cc) == pytest.approx(30 + 20 + 10) and len(B(r, cc).edges()) == 3
    assert B(r, cc).shape.ShapeType().name == "TopAbs_WIRE"
    one = edge_refs(r, cc)[:1]
    peg = d3.add_feature("primitive", {"shape": "cylinder", "dia": "2", "height": "2", "op": "new", "pz": "10 mm"})
    cp = d3.add_feature("curve_pattern", {"what": "parts", "bodies": body_ref(peg), "path": one, "count": 7, "op": "new", "align": False})
    r = eng.regen(d3.data)
    ok(r)
    assert r["results"][cp].info["path_length"] == pytest.approx(60) and r["results"][cp].info["instances"] == 7
    # bridging: between the ends of two sketch lines, tangent to both
    d4 = Document()
    l1 = line_sketch(d4, [(0, 0), (10, 0)])
    l2 = line_sketch(d4, [(20, 10), (20, 25)])
    br = d4.add_feature("bridging_curve", {"start": [{"t": "skedge", "sketch": l1, "id": "l1"}], "end": [{"t": "skedge", "sketch": l2, "id": "l1"}]})
    r = eng.regen(d4.data)
    ok(r)
    e = B(r, br).edges()[0]
    p0, t0, k0 = S.edge_end(e, False)
    p1, t1, k1 = S.edge_end(e, True)
    assert p0 == pytest.approx([10, 0, 0], abs=1e-9) and p1 == pytest.approx([20, 10, 0], abs=1e-9)
    assert (-t0) == pytest.approx([1, 0, 0], abs=1e-9) and t1 == pytest.approx([0, 1, 0], abs=1e-9)   # leaves along +X, arrives along +Y
    assert math.hypot(10, 10) < length(r, br) < 20
    # curvature: against an arc, the bridge starts with the arc's curvature (1 / 8)
    d5 = Document()
    arc = arc_sketch(d5, (0, 0), 8, 0, 90)                        # ends at (0, 8) heading -X
    l3 = line_sketch(d5, [(-20, 2), (-30, 2)])
    br = d5.add_feature("bridging_curve", {"start": [{"t": "skedge", "sketch": arc, "id": "k"}], "end": [{"t": "skedge", "sketch": l3, "id": "l1"}],
                                           "match": "curvature"})
    r = eng.regen(d5.data)
    ok(r)
    e = B(r, br).edges()[0]
    p0, t0, k0 = S.edge_end(e, False)
    p1, t1, k1 = S.edge_end(e, True)
    assert p0 == pytest.approx([0, 8, 0], abs=1e-9) and (-t0) == pytest.approx([-1, 0, 0], abs=1e-9)
    assert k0 == pytest.approx([0, -1 / 8, 0], abs=1e-9) and np.linalg.norm(k1) < 1e-9
    assert p1 == pytest.approx([-20, 2, 0], abs=1e-9)
    # the other end of the start edge, and a plain line between two points
    d5.update_feature(br, {"start_flip": True, "match": "position"})
    r = eng.regen(d5.data)
    ok(r)
    assert length(r, br) == pytest.approx(math.hypot(28, 2), rel=1e-9)


# --------------------------------------------------------------------------- 4. sweep and loft controls
def test_sweep_twist_scale_and_guide():
    d, eng = Document(), Engine()
    E, C = rect(10, 4, -5, -2)
    prof = d.add_feature("sketch", {"plane": TOP, "entities": E, "constraints": C})
    path = line_sketch(d, [(0, 0), (0, 50)], FRONT)                       # straight up
    sw = d.add_feature("sweep", {"op": "new", "profile": [{"t": "sketch", "id": prof}], "path": [{"t": "sketch", "id": path}],
                                 "twist": "90 deg"})
    r = eng.regen(d.data)
    ok(r)
    assert vol(r["state"], sw) == pytest.approx(10 * 4 * 50, rel=1e-6)    # twisting does not change the volume
    end = [f for f in B(r, sw).faces() if B(r, sw).face_name(f) == f"{sw}/end"][0]
    bb = np.array(bbox(end, tight=True))
    assert (bb[1] - bb[0])[:2].tolist() == pytest.approx([4, 10], abs=1e-5)          # the end is the profile turned 90 degrees
    assert f"{sw}/start" in [B(r, sw).face_name(f) for f in B(r, sw).faces()]
    # scale: a frustum
    d.update_feature(sw, {"twist": "0 deg", "scale": 0.5})
    r = eng.regen(d.data)
    ok(r)
    assert vol(r["state"], sw) == pytest.approx(50 / 3 * (40 + 10 + math.sqrt(40 * 10)), rel=1e-6)
    # a guide: a circle follows a slanted line, so it grows into a cone
    d2 = Document()
    c = sketch(d2, circle(5))
    path = line_sketch(d2, [(0, 0), (0, 40)], FRONT)
    guide = line_sketch(d2, [(5, 0), (15, 40)], FRONT)
    sw = d2.add_feature("sweep", {"op": "new", "profile": [{"t": "sketch", "id": c}], "path": [{"t": "sketch", "id": path}],
                                  "guide": [{"t": "sketch", "id": guide}]})
    r = eng.regen(d2.data)
    ok(r)
    assert vol(r["state"], sw) == pytest.approx(math.pi * 40 / 3 * (25 + 75 + 225), rel=1e-5)
    # as a surface: the cone without its ends
    d2.update_feature(sw, {"op": "surface"})
    r = eng.regen(d2.data)
    ok(r)
    assert B(r, sw).kind == "surface" and area(r, sw) == pytest.approx(math.pi * 20 * math.hypot(10, 40), rel=1e-5)
    # twist on a closed path is refused with the reason
    d3 = Document()
    E, C = rect(4, 2, 18, -1)
    prof = d3.add_feature("sketch", {"plane": FRONT, "entities": E, "constraints": C})
    ring = sketch(d3, circle(20))
    sw = d3.add_feature("sweep", {"op": "new", "profile": [{"t": "sketch", "id": prof}], "path": [{"t": "sketch", "id": ring}], "twist": "90 deg"})
    r = eng.regen(d3.data)
    assert r["results"][sw].status == "error" and "open path" in r["results"][sw].message
    d3.update_feature(sw, {"twist": "0 deg"})
    r = eng.regen(d3.data)
    ok(r)
    assert vol(r["state"], sw) == pytest.approx(8 * 2 * math.pi * 20, rel=1e-6)


def test_loft_end_conditions_path_and_point():
    d, eng = Document(), Engine()
    c1 = sketch(d, circle(10))
    pl = offset_plane(d, 30)
    c2 = sketch(d, circle(5), [{"t": "plane", "id": pl}])
    lf = d.add_feature("loft", {"op": "new", "profiles": [{"t": "sketch", "id": c1}, {"t": "sketch", "id": c2}]})
    r = eng.regen(d.data)
    ok(r)
    plain = vol(r["state"], lf)
    assert plain == pytest.approx(math.pi * 30 / 3 * (100 + 50 + 25), rel=1e-6)

    def wall_tilt(r, z):
        """Angle (degrees) between the side wall and the Z axis at height z."""
        b = B(r, lf)
        best = None
        for f in b.faces():
            if b.face_name(f).split("/")[1] != "side":
                continue
            for hit in K.ray_hits(f, [0, 0, z], [1, 0.3, 0], 100):
                n = K.face_normal_at(f, hit[2])
                best = math.degrees(math.asin(min(1.0, abs(float(n[2])))))
        return best
    assert wall_tilt(r, 0.01) == pytest.approx(math.degrees(math.atan(5 / 30)), abs=0.01)
    # normal to both profiles: the wall leaves each circle straight up (a bottle shoulder), and holds more volume
    d.update_feature(lf, {"start_cond": "normal", "end_cond": "normal"})
    r = eng.regen(d.data)
    ok(r)
    assert wall_tilt(r, 0.001) < 0.05 and wall_tilt(r, 29.999) < 0.05
    assert 5 < wall_tilt(r, 15) < 60
    v_n = vol(r["state"], lf)
    assert v_n == pytest.approx(math.pi * 30 * (100 * 13 / 35 + 50 * 9 / 35 + 25 * 13 / 35), rel=1e-4)   # cubic Hermite radius, exact integral
    names = sorted({B(r, lf).face_name(f).rsplit("/", 1)[0] if B(r, lf).face_name(f).count("/") > 1 else B(r, lf).face_name(f)
                    for f in B(r, lf).faces()})
    assert f"{lf}/start" in names and f"{lf}/end" in names
    # a larger magnitude holds the direction for longer
    d.update_feature(lf, {"start_mag": 2.0})
    r = eng.regen(d.data)
    ok(r)
    assert vol(r["state"], lf) > v_n and wall_tilt(r, 0.001) < 0.05
    # tangent to the profile plane at the start: the wall leaves the big circle flat (a trumpet bell)
    d.update_feature(lf, {"start_cond": "tangent", "start_mag": 1.0, "end_cond": "none"})
    r = eng.regen(d.data)
    ok(r)
    assert wall_tilt(r, 0.0005) > 80
    # as a surface with an end condition: no caps
    d.update_feature(lf, {"op": "surface", "start_cond": "normal"})
    r = eng.regen(d.data)
    ok(r)
    assert B(r, lf).kind == "surface" and len(S.wires_of_edges(S.free_edges(B(r, lf).shape))) == 2
    # to a point: a cone (ruled) through a circle and a sketch point
    d2 = Document()
    c = sketch(d2, circle(10))
    tip = sketch(d2, {"p": {"type": "point", "x": 0, "y": 0}}, [{"t": "plane", "id": offset_plane(d2, 24)}])
    lf2 = d2.add_feature("loft", {"op": "new", "profiles": [{"t": "sketch", "id": c}, {"t": "skpoint", "sketch": tip, "id": "p"}], "ruled": True})
    r = eng.regen(d2.data)
    ok(r)
    assert vol(r["state"], lf2) == pytest.approx(math.pi * 100 * 24 / 3, rel=1e-6)
    # a rounded nose: normal to the circle at the start, to the point
    d2.update_feature(lf2, {"ruled": False, "start_cond": "normal"})
    r = eng.regen(d2.data)
    ok(r)
    assert math.pi * 100 * 24 / 3 < vol(r["state"], lf2) < math.pi * 100 * 24
    # along a path: two equal circles on a quarter arc make a quarter torus
    d3 = Document()
    arc = arc_sketch(d3, (30, 0), 30, 90, 180, FRONT)             # from (30, 30) round to (0, 0) in (x, z)
    a = sketch(d3, circle(4))                                     # at the origin, on Top (square to the path there)
    pr = d3.add_feature("plane", {"mode": "offset", "base": RIGHT, "distance": "30 mm"})
    r = eng.regen(d3.data)
    o = r["state"].planes[pr]
    u, v = float((np.array([30, 0, 30]) - o.origin) @ o.x), float((np.array([30, 0, 30]) - o.origin) @ o.y)
    b = sketch(d3, circle(4, u, v), [{"t": "plane", "id": pr}])
    lf3 = d3.add_feature("loft", {"op": "new", "profiles": [{"t": "sketch", "id": a}, {"t": "sketch", "id": b}], "path": [{"t": "sketch", "id": arc}]})
    r = eng.regen(d3.data)
    ok(r)
    assert vol(r["state"], lf3) == pytest.approx(math.pi * 16 * (math.pi / 2 * 30), rel=1e-4)


def test_loft_with_guide_curves():
    # a barrel: two equal circles and four arcs that bulge out between them
    d, eng = Document(), Engine()
    c1 = sketch(d, circle(10))
    pl = offset_plane(d, 30)
    c2 = sketch(d, circle(10), [{"t": "plane", "id": pl}])
    # an arc through (10, 0), (14, 15), (10, 30): centre (cx, 15) with (10 - cx)^2 + 225 = (14 - cx)^2
    cx = (196 - 100 - 225) / 8.0
    R = 14 - cx
    a0 = math.degrees(math.atan2(-15, 10 - cx))
    guides = []
    for plane, sign in ((FRONT, 1), (FRONT, -1), (RIGHT, 1), (RIGHT, -1)):
        if sign > 0:
            guides.append(arc_sketch(d, (cx, 15), R, a0, -a0, plane))
        else:
            guides.append(arc_sketch(d, (-cx, 15), R, 180 + a0, 180 - a0, plane))
    lf = d.add_feature("loft", {"op": "new", "profiles": [{"t": "sketch", "id": c1}, {"t": "sketch", "id": c2}],
                                "guides": [{"t": "sketch", "id": g} for g in guides]})
    r = eng.regen(d.data)
    ok(r)
    b = B(r, lf)
    assert b.kind == "solid" and K.is_valid(b.shape)
    # every guide lies on the skin
    worst = 0.0
    for g in guides:
        for e in r["state"].sketches[g].edges.values():
            for p in curve_points(type("W", (), {"edges": lambda self, e=e: [e]})(), 12):
                worst = max(worst, K._dist_to_shape(b.shape, p))
    assert worst < 5e-3, worst
    # the volume is that of the barrel of revolution (radius r(z) = cx + sqrt(R^2 - (z - 15)^2)), within 1 %
    z = (np.arange(20000) + 0.5) * (30 / 20000)
    exact = float((math.pi * (cx + np.sqrt(R * R - (z - 15) ** 2)) ** 2).sum() * (30 / 20000))
    assert vol(r["state"], lf) == pytest.approx(exact, rel=0.01)
    assert vol(r["state"], lf) > math.pi * 100 * 30 * 1.3
    assert sorted(n for n in (b.face_name(f) for f in b.faces()) if n.count("/") == 1) == [f"{lf}/end", f"{lf}/start"]
    # two guides only, and as a surface
    d.update_feature(lf, {"op": "surface", "curves": [{"t": "sketch", "id": c1}, {"t": "sketch", "id": c2}],
                          "guides": [{"t": "sketch", "id": g} for g in guides[:2]]})
    r = eng.regen(d.data)
    ok(r)
    assert B(r, lf).kind == "surface" and len(S.wires_of_edges(S.free_edges(B(r, lf).shape))) == 2
    # one guide alone: the loft swells evenly (the guide is mirrored through the middle), so the same barrel comes out
    d.update_feature(lf, {"op": "new", "guides": [{"t": "sketch", "id": guides[0]}]})
    r = eng.regen(d.data)
    ok(r)
    assert B(r, lf).kind == "solid" and vol(r["state"], lf) == pytest.approx(exact, rel=0.01)
    assert K._dist_to_shape(B(r, lf).shape, [-14, 0, 15]) < 5e-3 and K._dist_to_shape(B(r, lf).shape, [14, 0, 15]) < 5e-3
    d.update_feature(lf, {"op": "surface"})
    # a guide that misses a profile is reported on the guides
    stray = line_sketch(d, [(30, 0), (30, 30)], FRONT)
    d.move_feature(stray, d.index(lf))
    d.update_feature(lf, {"guides": [{"t": "sketch", "id": stray}]})
    r = eng.regen(d.data)
    assert r["results"][lf].status == "error" and r["results"][lf].param == "guides"
    # open profiles: two lines and a bowed guide through their middles
    d2 = Document()
    a = line_sketch(d2, [(0, 0), (20, 0)])
    p20 = offset_plane(d2, 20)
    bb = line_sketch(d2, [(0, 0), (20, 0)], [{"t": "plane", "id": p20}])
    pr = d2.add_feature("plane", {"mode": "offset", "base": RIGHT, "distance": "10 mm"})
    r = eng.regen(d2.data)
    o = r["state"].planes[pr]
    loc = lambda p: (float((np.array(p) - o.origin) @ o.x), float((np.array(p) - o.origin) @ o.y))  # noqa: E731
    P = [loc([10, 0, 0]), loc([10, 6, 10]), loc([10, 0, 20])]
    g = sketch(d2, {"a": {"type": "point", "x": P[0][0], "y": P[0][1]}, "m": {"type": "point", "x": P[1][0], "y": P[1][1]},
                    "b": {"type": "point", "x": P[2][0], "y": P[2][1]}, "s": {"type": "spline", "pts": ["a", "m", "b"]}},
               [{"t": "plane", "id": pr}])
    lf2 = d2.add_feature("loft", {"op": "surface", "curves": [{"t": "sketch", "id": a}, {"t": "sketch", "id": bb}],
                                  "guides": [{"t": "sketch", "id": g}]})
    r = eng.regen(d2.data)
    ok(r)
    assert area(r, lf2) > 20 * 20 * 1.02
    assert K._dist_to_shape(B(r, lf2).shape, [10, 6, 10]) < 5e-3            # the surface passes through the guide's crest
    assert K._dist_to_shape(B(r, lf2).shape, [0, 0, 10]) < 1e-6             # and its sides run straight between the ends


# --------------------------------------------------------------------------- 5. the remaining solid features
def test_variable_fillet_with_control_points():
    d, eng = Document(), Engine()
    bx = d.add_feature("primitive", {"shape": "box", "x": "40", "y": "20", "z": "20", "op": "new"})
    edge = [{"t": "q", "kind": "edge", "parallel": "x", "near": [0, 10, 20], "count": 1}]
    fl = d.add_feature("fillet", {"mode": "variable", "edges": edge, "radius_start": "1 mm", "radius_end": "1 mm",
                                  "radius_points": "0.5: 4 mm"})
    r = eng.regen(d.data)
    ok(r)
    removed = 16000 - vol(r["state"], bx)
    k = 1 - math.pi / 4                                           # removed area of a fillet = k * r^2
    assert k * 1 * 40 < removed < k * 16 * 40
    assert r["results"][fl].info["radii"] == [[0.0, 1.0], [0.5, 4.0], [1.0, 1.0]]
    # the fillet is 4 wide in the middle and 1 at the ends: the flat top keeps y up to 10 - 4 there
    b = B(r, bx)
    ff = [f for f in b.faces() if b.face_name(f).startswith(f"{fl}/fillet")][0]
    assert K._dist_to_shape(ff, [0, 6, 20]) < 1e-6 and K._dist_to_shape(ff, [0, 10, 16]) < 1e-6
    assert K._dist_to_shape(ff, [-20, 9, 20]) < 1e-6 and K._dist_to_shape(ff, [20, 9, 20]) < 1e-6
    # more points, with units and a percentage; symmetric so the removed volume is the same from either end
    d.update_feature(fl, {"radius_points": "25%: 3 mm, 0.75: 3"})
    r = eng.regen(d.data)
    ok(r)
    v1 = vol(r["state"], bx)
    d.update_feature(fl, {"swap": True})
    r = eng.regen(d.data)
    ok(r)
    assert vol(r["state"], bx) == pytest.approx(v1, rel=1e-9)
    # mistakes point at the field
    for bad in ("0.5", "1.5: 2", "0.5: -1", "half: 2"):
        d.update_feature(fl, {"radius_points": bad})
        r = eng.regen(d.data)
        assert r["results"][fl].status == "error" and r["results"][fl].param == "radius_points", bad


def test_shell_with_another_thickness_on_one_wall():
    d, eng = Document(), Engine()
    bx = d.add_feature("primitive", {"shape": "box", "x": "40", "y": "30", "z": "20", "op": "new"})
    r = eng.regen(d.data)
    sh = d.add_feature("shell", {"faces": face_refs(r, bx, normal="+z"), "thickness": "2 mm",
                                 "thick_faces": face_refs(r, bx, normal="-z") + face_refs(r, bx, normal="+x"), "thickness2": "5 mm"})
    r = eng.regen(d.data)
    ok(r)
    # cavity: x 40 - 2 - 5, y 30 - 4, z 20 - 5
    assert vol(r["state"], bx) == pytest.approx(40 * 30 * 20 - 33 * 26 * 15, rel=1e-9)
    assert K.point_in_solid(B(r, bx).shape, [16.0, 0, 10]) and not K.point_in_solid(B(r, bx).shape, [14.0, 0, 10])
    d.update_feature(sh, {"thick_faces": face_refs(eng.regen(d.data, upto=1), bx, normal="+z")})
    r = eng.regen(d.data)
    assert r["results"][sh].status == "error" and r["results"][sh].param == "thick_faces"


def test_hole_from_a_curved_surface_and_up_to_next():
    d, eng = Document(), Engine()
    cyl = d.add_feature("primitive", {"shape": "cylinder", "dia": "40", "height": "40", "op": "new"})
    bore = d.add_feature("primitive", {"shape": "cylinder", "dia": "24", "height": "40", "op": "remove"})     # a tube, wall 8
    pl = d.add_feature("plane", {"mode": "offset", "base": RIGHT, "distance": "30 mm"})                       # x = 30
    r = eng.regen(d.data)
    o = r["state"].planes[pl]
    u, v = float((np.array([30, 0, 20]) - o.origin) @ o.x), float((np.array([30, 0, 20]) - o.origin) @ o.y)
    pt = sketch(d, {"p": {"type": "point", "x": u, "y": v}}, [{"t": "plane", "id": pl}])
    at = [{"t": "skpoint", "sketch": pt, "id": "p"}]
    h = d.add_feature("hole", {"at": at, "size": "custom", "diameter": "4 mm", "end": "blind", "depth": "5 mm", "start": "part"})
    r = eng.regen(d.data)
    ok(r)
    s = B(r, cyl).shape
    inside = lambda p: K.point_in_solid(s, p, 1e-7)  # noqa: E731
    # measured from the surface (x = 20): drilled to x = 15, no further
    assert not inside([15.5, 0, 20]) and inside([14.5, 0, 20]) and not inside([19.5, 0, 20])
    v_simple = vol(r["state"], cyl)
    # from the sketch plane the same 5 mm never reaches the part
    d.update_feature(h, {"start": "sketch"})
    r = eng.regen(d.data)
    assert r["results"][h].status == "warn"
    # a counterbore measured from the curved surface: 8 wide, 3 deep at the axis
    d.update_feature(h, {"start": "part", "kind": "counterbore", "cbore_d": "8 mm", "cbore_h": "3 mm"})
    r = eng.regen(d.data)
    ok(r)
    s = B(r, cyl).shape
    assert not inside([17.5, 3, 20]) and inside([16.5, 3, 20])            # the counterbore floor is at x = 17
    assert not inside([19.4, 3.9, 20])                                    # and the rim is cleared out to the surface
    assert vol(r["state"], cyl) < v_simple
    # up to next: through the near wall only
    d.update_feature(h, {"kind": "simple", "end": "up_to_next"})
    r = eng.regen(d.data)
    ok(r)
    s = B(r, cyl).shape
    assert not inside([16, 0, 20]) and not inside([12.5, 0, 20]) and inside([-16, 0, 20])
    d.update_feature(h, {"end": "through"})
    r = eng.regen(d.data)
    ok(r)
    assert not K.point_in_solid(B(r, cyl).shape, [-16, 0, 20], 1e-7)


def test_composite_part_and_whole_studio_mirror_and_pattern():
    d, eng = Document(), Engine()
    a = d.add_feature("primitive", {"shape": "box", "x": "20", "y": "20", "z": "10", "op": "new", "centered": False})
    b = d.add_feature("primitive", {"shape": "cylinder", "dia": "6", "height": "30", "op": "new", "px": "40 mm"})
    cp = d.add_feature("composite_part", {"bodies": body_ref(a) + body_ref(b), "part_name": "Bracket with pin"})
    r = eng.regen(d.data)
    ok(r)
    bodies = list(r["state"].bodies.values())
    assert len(bodies) == 1 and bodies[0].kind == "composite" and bodies[0].name == "Bracket with pin"
    assert K.volume(bodies[0].shape) == pytest.approx(4000 + math.pi * 9 * 30) and len(K.solids_of(bodies[0].shape)) == 2
    assert bodies[0].tags["composite"] == ["Part 1", "Part 2"] and r["results"][cp].info["parts"] == 2
    # a later solid feature leaves the closed composite alone
    d.add_feature("primitive", {"shape": "box", "x": "10", "y": "10", "z": "40", "op": "add", "px": "5 mm", "py": "5 mm"})
    r = eng.regen(d.data)
    ok(r)
    assert len(r["state"].bodies) == 2 and K.volume(r["state"].bodies[cp].shape) == pytest.approx(4000 + math.pi * 9 * 30)
    # open: the parts stay, the composite is listed too
    d.update_feature(cp, {"closed": False})
    r = eng.regen(d.data)
    ok(r)
    assert sorted(x.kind for x in r["state"].bodies.values()) == ["composite", "solid", "solid"]
    # mirror everything about the Right plane and join: the box doubles, the surface gets a twin
    d2 = Document()
    blk = d2.add_feature("primitive", {"shape": "box", "x": "20", "y": "20", "z": "10", "op": "new", "centered": False})
    ln = line_sketch(d2, [(5, 30), (15, 40)])
    sf = d2.add_feature("extrude", {"op": "surface", "curves": [{"t": "sketch", "id": ln}], "depth": "10 mm"})
    mi = d2.add_feature("mirror", {"what": "all", "op": "add", "plane": RIGHT})
    r = eng.regen(d2.data)
    ok(r)
    assert kinds(r) == ["solid", "surface", "surface"]
    assert vol(r["state"], blk) == pytest.approx(8000) and tight(r, blk)[:, 0].tolist() == pytest.approx([-20, 20])
    # pattern everything three times
    d2.delete_feature(mi)
    lp = d2.add_feature("linear_pattern", {"what": "all", "direction": [{"t": "axis", "id": "x"}], "spacing": "50 mm", "count": 3})
    r = eng.regen(d2.data)
    ok(r)
    assert kinds(r) == ["solid"] * 3 + ["surface"] * 3 and r["results"][lp].info["instances"] == 3
    assert sum(K.face_area(x.shape) for x in r["state"].bodies.values() if x.kind == "surface") == pytest.approx(3 * 10 * math.hypot(10, 10))
    # a feature pattern repeats a surface feature
    d3 = Document()
    ln = line_sketch(d3, [(0, 0), (10, 0)])
    sf = d3.add_feature("extrude", {"op": "surface", "curves": [{"t": "sketch", "id": ln}], "depth": "10 mm"})
    d3.add_feature("circular_pattern", {"what": "features", "features": [sf], "axis": [{"t": "axis", "id": "y"}], "count": 4})
    r = eng.regen(d3.data)
    ok(r)
    assert kinds(r) == ["surface"] * 4
    # transform with copy keeps a surface a surface
    d3.add_feature("transform", {"bodies": body_ref(sf), "mode": "translate", "dz": "30 mm", "copy": True})
    r = eng.regen(d3.data)
    ok(r)
    assert kinds(r) == ["surface"] * 5


def test_text_along_a_curve():
    d, eng = Document(), Engine()
    arc = arc_sketch(d, (0, 0), 30, 30, 150)
    tx = d.add_feature("text", {"op": "new", "text": "ANVIL", "plane": TOP, "size": "8 mm", "depth": "1 mm",
                                "path": [{"t": "sketch", "id": arc}], "path_pos": 0.5, "align": "center"})
    r = eng.regen(d.data)
    ok(r)
    solids = [b for b in r["state"].bodies.values() if b.kind == "solid"]
    assert len(solids) >= 1 and sum(K.volume(b.shape) for b in solids) > 20
    lo = np.min([bbox(b.shape, tight=True)[0] for b in solids], axis=0)
    hi = np.max([bbox(b.shape, tight=True)[1] for b in solids], axis=0)
    # the word sits on the arc: centred on x = 0, standing outside radius 30, bent round it
    assert abs((lo[0] + hi[0]) / 2) < 3 and hi[1] > 30 and lo[1] > 20
    assert hi[2] - lo[2] == pytest.approx(1.01, abs=0.02)
    # a curve that is not in the text plane is refused
    off = arc_sketch(d, (0, 0), 30, 30, 150, [{"t": "plane", "id": offset_plane(d, 5)}])
    d.move_feature(off, d.index(tx))
    d.update_feature(tx, {"path": [{"t": "sketch", "id": off}]})
    r = eng.regen(d.data)
    assert r["results"][tx].status == "error" and r["results"][tx].param == "path"


def test_step_round_trip_keeps_surfaces_and_curves(tmp_path):
    import build123d as bd
    d, eng = Document(), Engine()
    bx = d.add_feature("primitive", {"shape": "box", "x": "20", "y": "20", "z": "10", "op": "new"})
    ln = line_sketch(d, [(30, 0), (50, 0)])
    sf = d.add_feature("extrude", {"op": "surface", "curves": [{"t": "sketch", "id": ln}], "depth": "10 mm"})
    cv = d.add_feature("intersection_curve", {"a": body_ref(bx), "b": [{"t": "plane", "id": "front"}]})
    r = eng.regen(d.data)
    ok(r)
    assert kinds(r) == ["curve", "solid", "surface"] and length(r, cv) == pytest.approx(60)
    path = str(tmp_path / "mixed.step")
    bd.export_step(bd.Compound(children=[bd.Solid(B(r, bx).shape), bd.Shape(B(r, sf).shape), bd.Shape(B(r, cv).shape)]), path)
    d2 = Document()
    d2.add_feature("import", {"path": path})
    r2 = eng.regen(d2.data)
    ok(r2)
    bs = list(r2["state"].bodies.values())
    assert sorted(b.kind for b in bs) == ["curve", "solid", "surface"]
    by = {b.kind: b for b in bs}
    assert K.volume(by["solid"].shape) == pytest.approx(4000) and K.face_area(by["surface"].shape) == pytest.approx(200)
    assert S.shape_length(by["curve"].shape) == pytest.approx(60)
