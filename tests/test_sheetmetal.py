"""Sheet metal: bend maths, the features, the flat pattern and its DXF (docs/sheetmetal.md)."""
import math
from collections import Counter

import numpy as np
import pytest

from anvil import feature, kernel as K
from anvil.document import Document
from anvil.engine import Engine, make_ref
from anvil.geom import bbox
from anvil.sheetmetal import bend as B, export as X, model as SM, unfold as U
from tests.test_core import rect

feature.load_builtin()
TOP = [{"t": "plane", "id": "top"}]
FRONT = [{"t": "plane", "id": "front"}]
RIGHT = [{"t": "plane", "id": "right"}]


# --------------------------------------------------------------------------- helpers
def ok(r):
    bad = {k: v.message for k, v in r["results"].items() if v.status not in ("ok", "suppressed")}
    assert not bad, bad


def edge_ref(st, body_id, names):
    """Persistent reference of the edge between two named faces."""
    b = st.bodies[body_id]
    ef = b.edge_faces()
    for i, e in enumerate(b.edges()):
        if b.edge_name(e, ef) == sorted(names):
            return make_ref(st, "edge", body_id, i)
    raise KeyError(names)


def base(w=60, h=40, t=2, r=3, **kw):
    """A flat wall w x h from a sketch on Top.  Returns (doc, engine, sheet-metal feature id, state)."""
    d, eng = Document(), Engine()
    E, C = rect(w, h)
    sk = d.add_feature("sketch", {"plane": TOP, "entities": E, "constraints": C})
    sm = d.add_feature("sheet_metal", {"mode": "flat", "profile": [{"t": "sketch", "id": sk}], "thickness": str(t), "radius": str(r), **kw})
    res = eng.regen(d.data)
    ok(res)
    return d, eng, sm, res["state"]


def top_edge(st, sm, line):
    return edge_ref(st, sm, [f"{sm}/end", f"{sm}/side/{line}"])


def regen(d, eng):
    r = eng.regen(d.data)
    ok(r)
    return r


def flat_of(st, bid):
    return U.unfold_body(st.bodies[bid])


def size(flat):
    return flat.bbox[1][0] - flat.bbox[0][0], flat.bbox[1][1] - flat.bbox[0][1]


def poly_sketch(pts):
    E = {f"p{i}": {"type": "point", "x": x, "y": y} for i, (x, y) in enumerate(pts)}
    E.update({f"l{i}": {"type": "line", "a": f"p{i}", "b": f"p{(i + 1) % len(pts)}"} for i in range(len(pts))})
    return E


def circle(r, cx, cy):
    return {"c": {"type": "point", "x": cx, "y": cy}, "k": {"type": "circle", "c": "c", "r": r}}


def dxf_loops(msp, layer="CUT"):
    """Number of closed loops the LINE / ARC / CIRCLE / LWPOLYLINE entities of a layer chain into."""
    ends, loops = [], 0
    for e in msp:
        if e.dxf.layer != layer:
            continue
        t = e.dxftype()
        if t == "CIRCLE":
            loops += 1
        elif t == "LINE":
            ends.append((tuple(e.dxf.start)[:2], tuple(e.dxf.end)[:2]))
        elif t == "ARC":
            c, rr = e.dxf.center, e.dxf.radius
            pt = lambda a: (c[0] + rr * math.cos(math.radians(a)), c[1] + rr * math.sin(math.radians(a)))  # noqa: E731
            ends.append((pt(e.dxf.start_angle), pt(e.dxf.end_angle)))
        elif t == "LWPOLYLINE":
            pts = [tuple(p[:2]) for p in e.get_points()]
            ends.append((pts[0], pts[-1]))
    parent = list(range(2 * len(ends)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    pts = [p for seg in ends for p in seg]
    for i in range(len(ends)):
        parent[find(2 * i)] = find(2 * i + 1)
    for i in range(len(pts)):
        for j in range(i + 1, len(pts)):
            if math.dist(pts[i], pts[j]) < 1e-6:
                parent[find(i)] = find(j)
    deg = Counter()
    for i, p in enumerate(pts):
        deg[min(j for j in range(len(pts)) if math.dist(pts[j], p) < 1e-6)] += 1
    assert all(v == 2 for v in deg.values()), "the cut layer has open ends"
    return loops + len({find(i) for i in range(len(pts))})


# --------------------------------------------------------------------------- bend maths
def test_bend_maths():
    t, r = 2.0, 3.0
    th = math.pi / 2
    assert B.allowance(r, t, th, "k", 0.45) == pytest.approx(th * (3 + 0.9))
    assert B.outside_setback(r, t, th) == pytest.approx(5.0)
    assert B.deduction(r, t, th, "k", 0.45) == pytest.approx(10 - th * 3.9)
    # an allowance or a deduction given directly comes back out, and maps to one K-factor
    assert B.allowance(r, t, th, "allowance", ba=6.0) == pytest.approx(6.0)
    assert B.allowance(r, t, th, "deduction", bd=3.5) == pytest.approx(10 - 3.5)
    assert B.k_factor(r, t, th, "allowance", ba=th * 3.8) == pytest.approx(0.4)
    assert B.k_factor(r, t, th, "deduction", bd=10 - th * 3.8) == pytest.approx(0.4)
    # acute and obtuse bends
    assert B.outside_setback(r, t, math.radians(60)) == pytest.approx(5 * math.tan(math.radians(30)))
    assert B.outside_setback(r, t, math.radians(135)) == pytest.approx(5.0)
    assert B.allowance(r, t, math.pi, "k", 0.5) == pytest.approx(math.pi * 4)


# --------------------------------------------------------------------------- one bend: the flat length
@pytest.mark.parametrize("k", [0.3, 0.45, 0.5])
@pytest.mark.parametrize("radius", [1.0, 4.0])
@pytest.mark.parametrize("angle", [30, 60, 90, 135])
def test_single_bend_flat_length(k, radius, angle):
    t, leg1, leg2 = 2.0, 60.0, 25.0
    d, eng, sm, st = base(60, 40, t, radius, k=k)
    fl = d.add_feature("sm_flange", {"edges": [top_edge(st, sm, "l2")], "length": str(leg2), "length_from": "tangent",
                                     "position": "bend_outside", "angle": f"{angle} deg"})
    st = regen(d, eng)["state"]
    th = math.radians(angle)
    flat = flat_of(st, sm)
    assert size(flat)[0] == pytest.approx(leg1 + leg2 + th * (radius + k * t), abs=1e-6)
    assert size(flat)[1] == pytest.approx(40, abs=1e-6)
    assert flat.area == pytest.approx(40 * (leg1 + leg2 + th * (radius + k * t)), abs=1e-6)
    assert len(flat.bends) == 1 and flat.walls == 2 and flat.overlap < 1e-9
    b = flat.bends[0]
    assert b["angle"] == pytest.approx(angle) and b["radius"] == pytest.approx(radius) and b["direction"] == "up"
    assert b["k_factor"] == pytest.approx(k) and b["allowance"] == pytest.approx(th * (radius + k * t), abs=1e-6)
    # the folded solid: two legs and an annular sector
    assert K.volume(st.bodies[sm].shape) == pytest.approx(t * 40 * (leg1 + leg2) + th * t * (radius + t / 2) * 40, rel=1e-9)
    assert K.is_valid(st.bodies[sm].shape)


def test_allowance_and_deduction_rules():
    th = math.pi / 2
    for rule, extra, ba in (("allowance", {"ba": "5.5"}, 5.5), ("deduction", {"bd": "4"}, 2 * 5 - 4)):
        d, eng, sm, st = base(60, 40, 2, 3, rule=rule, **extra)
        d.add_feature("sm_flange", {"edges": [top_edge(st, sm, "l2")], "length": "25", "length_from": "tangent", "position": "bend_outside"})
        st = regen(d, eng)["state"]
        flat = flat_of(st, sm)
        assert size(flat)[0] == pytest.approx(60 + 25 + ba, abs=1e-6)
        assert flat.bends[0]["allowance"] == pytest.approx(ba, abs=1e-6)
        assert flat.bends[0]["k_factor"] == pytest.approx((ba / th - 3) / 2, abs=1e-6)
    # with a deduction, outside length + outside length - deduction is the flat length
    d, eng, sm, st = base(60, 40, 2, 3, rule="deduction", bd="4")
    d.add_feature("sm_flange", {"edges": [top_edge(st, sm, "l2")], "length": "30", "length_from": "outer", "position": "material_inside"})
    st = regen(d, eng)["state"]
    assert size(flat_of(st, sm))[0] == pytest.approx(60 + 30 - 4, abs=1e-6)


def test_bend_k_override_on_one_flange():
    d, eng, sm, st = base(60, 40, 2, 3, k=0.5)
    d.add_feature("sm_flange", {"edges": [top_edge(st, sm, "l2")], "length": "25", "length_from": "tangent", "position": "bend_outside",
                                "own_k": True, "k": 0.3, "own_radius": True, "radius": "1.5"})
    d.add_feature("sm_flange", {"edges": [top_edge(st, sm, "l4")], "length": "25", "length_from": "tangent", "position": "bend_outside"})
    st = regen(d, eng)["state"]
    flat = flat_of(st, sm)
    th = math.pi / 2
    assert size(flat)[0] == pytest.approx(60 + 50 + th * (1.5 + 0.3 * 2) + th * (3 + 0.5 * 2), abs=1e-6)
    assert sorted((b["radius"], b["k_factor"]) for b in flat.bends) == [(1.5, 0.3), (3.0, 0.5)]


def test_flange_position_and_length_reference():
    """Where the flange ends up for the three positions, and what Length measures."""
    t, r, L = 2.0, 3.0, 25.0
    xmax = {"bend_outside": 60 + r + t, "material_outside": 60 + t, "material_inside": 60.0}
    zmax = {"outer": L, "inner": L + t, "tangent": L + t + r}
    for pos in xmax:
        for ref in zmax:
            d, eng, sm, st = base(60, 40, t, r)
            fl = d.add_feature("sm_flange", {"edges": [top_edge(st, sm, "l2")], "length": str(L), "position": pos, "length_from": ref})
            res = regen(d, eng)
            bb = bbox(res["state"].bodies[sm].shape, tight=True)
            assert bb[1][0] == pytest.approx(xmax[pos], abs=1e-6), (pos, ref)
            assert bb[1][2] == pytest.approx(zmax[ref], abs=1e-6), (pos, ref)
            # the drag handle: its tip (origin + dir * value) is at the end of the flange
            h = res["results"][fl].info["handles"][0]
            assert h["param"] == "length" and h["value"] == pytest.approx(L)
            tip = np.array(h["origin"]) + np.array(h["dir"]) * h["value"]
            assert tip[2] == pytest.approx(zmax[ref], abs=1e-6)


def test_flange_down_up_to_and_partial_width():
    d, eng, sm, st = base(60, 40, 2, 3, k=0.4)
    pl = d.add_feature("plane", {"mode": "offset", "base": TOP, "distance": "18 mm"})
    fl = d.add_feature("sm_flange", {"edges": [top_edge(st, sm, "l2")], "length": "25", "length_from": "tangent", "position": "bend_outside",
                                     "flip": True})
    st = regen(d, eng)["state"]
    flat = flat_of(st, sm)
    assert flat.bends[0]["direction"] == "down"
    assert size(flat)[0] == pytest.approx(60 + 25 + math.pi / 2 * (3 + 0.8), abs=1e-6)
    assert bbox(st.bodies[sm].shape, tight=True)[0][2] == pytest.approx(-3 - 25, abs=1e-6)
    # up to a plane 18 mm above Top
    d.update_feature(fl, {"flip": False, "end": "up_to", "up_to": [{"t": "plane", "id": pl}]})
    st = regen(d, eng)["state"]
    assert bbox(st.bodies[sm].shape, tight=True)[1][2] == pytest.approx(18, abs=1e-6)
    # a centred, narrower flange set inside the edge gets a relief cut each side
    d.update_feature(fl, {"end": "blind", "extent": "width", "width": "20", "position": "material_inside", "length_from": "outer"})
    res = regen(d, eng)
    st = res["state"]
    info = res["results"][fl].info["flanges"][0]
    assert info["width"] == pytest.approx(20) and info["setback"] == pytest.approx(5)
    flat = flat_of(st, sm)
    # base 60 x 40 less the two relief slots (1.5 t wide, setback + 0.5 t deep), bend strip, wall
    want = 60 * 40 - 2 * (3 * 6) - 20 * 5 + 20 * math.pi / 2 * 3.8 + 20 * (25 - 5)
    assert flat.area == pytest.approx(want, abs=1e-6)
    assert K.is_valid(st.bodies[sm].shape) and flat.overlap < 1e-9


# --------------------------------------------------------------------------- L, U channel, box
def test_l_bracket_volume_and_flat_area():
    t, r, k = 2.0, 3.0, 0.4
    d, eng, sm, st = base(60, 40, t, r, k=k)
    d.add_feature("sm_flange", {"edges": [top_edge(st, sm, "l2")], "length": "30", "position": "material_inside"})
    st = regen(d, eng)["state"]
    th = math.pi / 2
    legs = (60 - 5) + (30 - 5)                     # both legs to the bend's tangent lines
    flat = flat_of(st, sm)
    assert flat.area == pytest.approx(40 * (legs + th * (r + k * t)), abs=1e-6)
    vol = K.volume(st.bodies[sm].shape)
    assert vol == pytest.approx(t * 40 * legs + th * t * (r + t / 2) * 40, rel=1e-9)
    # thickness x developed area, apart from what the K-factor says the bend stretches
    assert vol - t * flat.area == pytest.approx(th * t * t * (0.5 - k) * 40, abs=1e-6)


@pytest.mark.parametrize("flip", [False, True])
def test_u_channel_from_open_sketch(flip):
    """Extrude mode: open sketch lines become walls, the corners become bends."""
    t, r, k, depth = 2.0, 3.0, 0.5, 80.0
    d, eng = Document(), Engine()
    E = {"a": {"type": "point", "x": 0, "y": 30}, "b": {"type": "point", "x": 0, "y": 0}, "c": {"type": "point", "x": 50, "y": 0},
         "e": {"type": "point", "x": 50, "y": 30},
         "l1": {"type": "line", "a": "a", "b": "b"}, "l2": {"type": "line", "a": "b", "b": "c"}, "l3": {"type": "line", "a": "c", "b": "e"}}
    sk = d.add_feature("sketch", {"plane": FRONT, "entities": E, "constraints": []})
    sm = d.add_feature("sheet_metal", {"mode": "extrude", "curves": [{"t": "sketch", "id": sk}], "thickness": str(t), "radius": str(r),
                                       "depth": str(depth), "k": k, "flip": flip})
    st = regen(d, eng)["state"]
    body = st.bodies[sm]
    assert SM.get(body)["t"] == t
    # not flipped: the sheet is inside the U, so the sketch is the outside (corner radius r + t on the sketch)
    rp = r if flip else r + t
    th = math.pi / 2
    developed = 2 * (30 - rp) + (50 - 2 * rp) + 2 * th * (r + k * t)
    flat = flat_of(st, sm)
    assert sorted(size(flat)) == pytest.approx(sorted([developed, depth]), abs=1e-6)
    assert flat.area == pytest.approx(developed * depth, abs=1e-6)
    assert len(flat.bends) == 2 and flat.walls == 3 and all(b["angle"] == pytest.approx(90) and b["radius"] == pytest.approx(r) for b in flat.bends)
    assert K.volume(body.shape) == pytest.approx(t * flat.area, rel=1e-9)        # K = 0.5: no stretch
    assert K.volume(body.shape) == pytest.approx(depth * t * (2 * (30 - rp) + (50 - 2 * rp) + 2 * th * (r + t / 2)), rel=1e-9)
    bb = bbox(body.shape, tight=True)
    assert bb[1][0] - bb[0][0] == pytest.approx(50 if not flip else 50 + 2 * t, abs=1e-6)


def box(pos="bend_outside", corner="none", k=0.5, gap=0.1, H=20.0, angle=90):
    d, eng, sm, st = base(60, 40, 2, 3, k=k, corner=corner, gap=str(gap))
    fl = d.add_feature("sm_flange", {"edges": [top_edge(st, sm, f"l{i}") for i in (1, 2, 3, 4)], "length": str(H), "length_from": "tangent",
                                     "position": pos, "angle": f"{angle} deg"})
    return d, eng, sm, fl


def test_box_four_mitred_flanges():
    t, r, g, H = 2.0, 3.0, 0.1, 20.0
    th = math.pi / 2
    d, eng, sm, fl = box()
    res = regen(d, eng)
    st = res["state"]
    body = st.bodies[sm]
    flat = flat_of(st, sm)
    assert len(flat.bends) == 4 and flat.walls == 5 and flat.overlap < 1e-9 and len(flat.faces) == 1
    assert K.is_valid(body.shape)
    # each flange is mitred to the bisector of its corners, half the gap away: the bends stop g / sqrt(2) short of the
    # corner, the walls run on until their inside faces (r outside the edge) would meet
    s = g / math.sqrt(2)
    BA = th * (r + 0.5 * t)
    want = 60 * 40 + BA * (200 - 8 * s) + H * (200 + 8 * (r - s))
    assert flat.area == pytest.approx(want, abs=1e-6)
    assert K.volume(body.shape) == pytest.approx(t * flat.area, rel=1e-9)          # K = 0.5
    assert size(flat) == pytest.approx((60 + 2 * (BA + H), 40 + 2 * (BA + H)), abs=1e-6)
    widths = sorted(f["width"] for f in res["results"][fl].info["flanges"])
    assert widths == pytest.approx([40 - 2 * s, 40 - 2 * s, 60 - 2 * s, 60 - 2 * s], abs=1e-6)
    # the flanges do not run into each other: the gap between two neighbours is the minimal gap
    bb = bbox(body.shape, tight=True)
    assert bb[1][0] - bb[0][0] == pytest.approx(60 + 2 * (r + t), abs=1e-6) and bb[1][2] == pytest.approx(t + r + H, abs=1e-6)
    # K = 0.4: the volume differs from thickness x flat area by exactly the stretch of the four bends
    d, eng, sm, fl = box(k=0.4)
    st = regen(d, eng)["state"]
    flat = flat_of(st, sm)
    assert K.volume(st.bodies[sm].shape) - t * flat.area == pytest.approx(th * t * t * 0.1 * (200 - 8 * s), abs=1e-6)


@pytest.mark.parametrize("pos", ["bend_outside", "material_outside", "material_inside"])
@pytest.mark.parametrize("corner", ["none", "rect", "round"])
@pytest.mark.parametrize("angle", [60, 90, 120])
def test_box_variants_fold_and_unfold_consistently(pos, corner, angle):
    """Whatever the position, corner relief and angle: a valid solid, a flat that does not overlap, and (K = 0.5)
    volume = thickness x flat area, which fails as soon as two flanges run into each other or a piece is lost."""
    d, eng, sm, fl = box(pos, corner, angle=angle)
    st = regen(d, eng)["state"]
    body = st.bodies[sm]
    flat = flat_of(st, sm)
    assert K.is_valid(body.shape) and len(K.solids_of(body.shape)) == 1
    assert len(flat.bends) == 4 and flat.walls == 5 and flat.overlap < 1e-9 and len(flat.faces) == 1
    assert K.volume(body.shape) == pytest.approx(2.0 * flat.area, rel=1e-9)
    if pos == "material_inside" and angle >= 90:
        bb = bbox(body.shape, tight=True)           # the outside stays where the wall's edges were
        assert bb[0][0] == pytest.approx(0, abs=1e-6) and bb[1][0] == pytest.approx(60, abs=1e-6)


def test_flanges_on_other_outlines():
    """A hexagon (120 degree corners) and an L-shaped wall with an inside corner."""
    hexagon = [(30 * math.cos(a), 30 * math.sin(a)) for a in np.arange(6) * math.pi / 3]
    ell = [(0, 0), (60, 0), (60, 20), (30, 20), (30, 50), (0, 50)]
    for pts in (hexagon, ell):
        for angle in (70, 90, 110):
            d, eng = Document(), Engine()
            sk = d.add_feature("sketch", {"plane": TOP, "entities": poly_sketch(pts), "constraints": []})
            sm = d.add_feature("sheet_metal", {"mode": "flat", "profile": [{"t": "sketch", "id": sk}], "thickness": "1.5", "radius": "2", "k": 0.5})
            st = regen(d, eng)["state"]
            d.add_feature("sm_flange", {"edges": [top_edge(st, sm, f"l{i}") for i in range(6)], "length": "12", "angle": f"{angle} deg"})
            st = regen(d, eng)["state"]
            flat = flat_of(st, sm)
            assert len(flat.bends) == 6 and flat.walls == 7
            assert flat.overlap < 1e-9, "the flat pattern overlaps itself"
            assert K.volume(st.bodies[sm].shape) == pytest.approx(1.5 * flat.area, rel=1e-9)
            assert K.is_valid(st.bodies[sm].shape)


# --------------------------------------------------------------------------- features that are not sheet-metal aware
def l_with_holes(k=0.4):
    d, eng, sm, st = base(60, 40, 2, 3, k=k)
    d.add_feature("sm_flange", {"edges": [top_edge(st, sm, "l2")], "length": "25", "length_from": "tangent", "position": "bend_outside"})
    # a 6 mm hole through the flange (drawn on the Right plane: y = 20, z = 15) and a 5 mm hole in the base
    hs = d.add_feature("sketch", {"plane": RIGHT, "entities": circle(3, 20, 15), "constraints": []})
    d.add_feature("extrude", {"profile": [{"t": "sketch", "id": hs}], "end": "through_all", "second": True, "op": "remove"})
    hs2 = d.add_feature("sketch", {"plane": TOP, "entities": circle(2.5, 10, 12), "constraints": []})
    d.add_feature("extrude", {"profile": [{"t": "sketch", "id": hs2}], "end": "through_all", "second": True, "op": "remove"})
    return d, eng, sm


def test_holes_cut_by_plain_extrude_land_in_the_flat():
    k = 0.4
    d, eng, sm = l_with_holes(k)
    st = regen(d, eng)["state"]
    flat = flat_of(st, sm)
    BA = math.pi / 2 * (3 + k * 2)
    loops = flat.loops()
    assert sum(1 for L in loops if L["outer"]) == 1 and sum(1 for L in loops if not L["outer"]) == 2
    centres = sorted(tuple(np.round(np.mean(L["pts"], axis=0), 4)) for L in loops if not L["outer"])
    # the flange's flat wall starts z = t + r = 5 above Top, at 60 + BA in the flat; the hole is 15 - 5 = 10 up that wall
    assert centres[0] == pytest.approx((10, 12), abs=1e-3)
    assert centres[1] == pytest.approx((60 + BA + 10, 20), abs=1e-3)
    assert flat.area == pytest.approx(40 * (85 + BA) - math.pi * 9 - math.pi * 2.5 ** 2, abs=1e-6)
    # the holes are true circles in the flat face (not polylines)
    from anvil.geom import edge_info
    from anvil import topo
    circles = sorted(round(edge_info(e)["radius"], 6) for e in topo.edges(flat.faces[0]) if edge_info(e)["type"] == "circle")
    assert circles == [2.5, 3.0]


def test_hole_across_a_bend_and_corner_breaks():
    d, eng, sm, st = base(60, 40, 2, 3, k=0.5)
    d.add_feature("sm_flange", {"edges": [top_edge(st, sm, "l2")], "length": "25", "length_from": "tangent", "position": "bend_outside"})
    st = regen(d, eng)["state"]
    a0 = flat_of(st, sm).area
    # a slot cut downwards through the bend zone (x from 58 to 68 covers the whole bend, which spans x = 60 .. 65)
    E, C = rect(10, 8, 58, 16)
    ss = d.add_feature("sketch", {"plane": TOP, "entities": E, "constraints": C})
    d.add_feature("extrude", {"profile": [{"t": "sketch", "id": ss}], "end": "through_all", "second": True, "op": "remove"})
    st = regen(d, eng)["state"]
    flat = flat_of(st, sm)
    BA = math.pi / 2 * 4
    # in the flat: 2 mm of the base, the whole bend strip, and the flange wall up to z = ... the slot cuts the wall
    # where x < 68, i.e. its full thickness (x = 63 .. 65), over the whole height: the wall is split in two
    assert flat.overlap < 1e-9 and len(flat.bends) == 1
    assert len(flat.bends[0]["lines"]) == 2                      # the bend line is broken by the slot
    assert sum(math.dist(a, b) for a, b in flat.bends[0]["lines"]) == pytest.approx(40 - 8, abs=1e-6)
    assert a0 - flat.area == pytest.approx(8 * (2 + BA + 25), abs=1e-4)
    # fillet the two free corners of the base wall: the flat gets the same corner breaks
    d2, eng2, sm2, st2 = base(60, 40, 2, 3)
    d2.add_feature("fillet", {"edges": [{"t": "q", "kind": "edge", "parallel": "z", "at": "min x"}], "radius": "6"})
    st2 = regen(d2, eng2)["state"]
    f2 = flat_of(st2, sm2)
    assert f2.area == pytest.approx(60 * 40 - 2 * (36 - math.pi * 9), abs=1e-6)


def test_feature_pattern_and_mirror_of_a_flange_reach_the_flat():
    d, eng, sm, st = base(60, 40, 2, 3, k=0.5)
    fl = d.add_feature("sm_flange", {"edges": [top_edge(st, sm, "l2")], "length": "15", "length_from": "tangent", "position": "bend_outside",
                                     "extent": "width", "width": "10"})
    mp = d.add_feature("plane", {"mode": "offset", "base": RIGHT, "distance": "30 mm"})
    d.add_feature("mirror", {"what": "features", "features": [fl], "plane": [{"t": "plane", "id": mp}]})
    d.add_feature("linear_pattern", {"what": "features", "features": [fl], "direction": [{"t": "axis", "id": "y"}], "count": "2", "spacing": "12"})
    st = regen(d, eng)["state"]
    flat = flat_of(st, sm)
    BA = math.pi / 2 * 4
    assert flat.walls == 4                                             # base + three flanges
    assert sum(len(b["lines"]) for b in flat.bends) == 3
    assert flat.area == pytest.approx(60 * 40 + 3 * 10 * (BA + 15), abs=1e-6)
    assert size(flat)[0] == pytest.approx(60 + 2 * (BA + 15), abs=1e-6)
    assert K.volume(st.bodies[sm].shape) == pytest.approx(2 * flat.area, rel=1e-9)


# --------------------------------------------------------------------------- edits
def test_model_survives_thickness_and_length_edits():
    d, eng, sm, st = base(60, 40, 2, 3, k=0.5)
    fl = d.add_feature("sm_flange", {"edges": [top_edge(st, sm, "l2")], "length": "25", "extent": "width", "width": "20"})
    st = regen(d, eng)["state"]
    # a second flange on the tip of the first, referenced by the persistent names of the first flange's faces
    tip = edge_ref(st, sm, [f"{fl}/w0/in", f"{fl}/w0/tip"])
    fl2 = d.add_feature("sm_flange", {"edges": [tip], "length": "12", "angle": "60 deg"})
    hs = d.add_feature("sketch", {"plane": TOP, "entities": circle(3, 15, 20), "constraints": []})
    d.add_feature("extrude", {"profile": [{"t": "sketch", "id": hs}], "end": "through_all", "second": True, "op": "remove"})
    fp = d.add_feature("sm_flat", {})
    for thickness, length in ((2, 25), (3, 25), (1, 25), (2, 40), (2, 10), (1.5, 33)):
        d.update_feature(sm, {"thickness": str(thickness)})
        d.update_feature(fl, {"length": str(length)})
        res = regen(d, eng)
        st = res["state"]
        body = st.bodies[sm]
        assert SM.get(body)["t"] == thickness
        flat = flat_of(st, sm)
        assert len(flat.bends) == 2 and flat.walls == 3 and flat.overlap < 1e-9
        assert sorted(b["angle"] for b in flat.bends) == pytest.approx([60, 90])
        assert K.volume(body.shape) == pytest.approx(thickness * flat.area, rel=1e-9)
        assert sum(1 for L in flat.loops() if not L["outer"]) == 1
        # the flat-pattern feature made the same thing
        info = res["results"][fp].info["flat"][sm]
        assert info["area"] == pytest.approx(flat.area, abs=1e-6)
        fb = st.bodies[info["flat_body"]]
        assert K.volume(fb.shape) == pytest.approx(thickness * flat.area, rel=1e-9)
        # Length is measured from the outside corner: the flat wall of the first flange is that less r + t
        assert res["results"][fl].info["flanges"][0]["wall"] == pytest.approx(length - (3 + thickness), abs=1e-6)
        assert res["results"][fl2].status == "ok"


# --------------------------------------------------------------------------- the flat-pattern feature and its export
def test_flat_pattern_feature_bodies_and_bend_table():
    d, eng, sm, fl = box("material_inside", "rect", k=0.45)
    fp = d.add_feature("sm_flat", {"side": "right", "gap": "20"})
    # a later cut right through where the flat lies must leave it alone
    E, C = rect(400, 400, -100, -100)
    cs = d.add_feature("sketch", {"plane": [{"t": "plane", "id": "front"}], "entities": circle(4, 30, 10), "constraints": []})
    cut = d.add_feature("extrude", {"profile": [{"t": "sketch", "id": cs}], "end": "through_all", "second": True, "op": "remove"})
    res = regen(d, eng)
    st = res["state"]
    info = res["results"][fp].info
    row = info["flat"][sm]
    fb, lb = st.bodies[row["flat_body"]], st.bodies[row["lines_body"]]
    assert fb.tags[SM.FLAT_TAG] == sm and fb.tags["no_merge"] and lb.kind == "curve" and lb.tags[SM.LINES_TAG] == sm
    assert SM.get(fb) is None
    # beside the part: 20 mm clear of it in x, lying in the base wall's plane
    bp, bf = bbox(st.bodies[sm].shape, tight=True), bbox(fb.shape, tight=True)
    assert bf[0][0] - bp[1][0] == pytest.approx(20, abs=1e-6)
    assert bf[0][2] == pytest.approx(0, abs=1e-9) and bf[1][2] == pytest.approx(2, abs=1e-9)
    assert K.volume(fb.shape) == pytest.approx(2 * row["area"], rel=1e-9)
    # the table: order, angle, radius, direction, allowance
    table = info["bend_table"]
    assert [b["order"] for b in table] == [1, 2, 3, 4] and [b["id"] for b in table] == ["B1", "B2", "B3", "B4"]
    for b in table:
        assert b["angle"] == pytest.approx(90) and b["radius"] == pytest.approx(3) and b["direction"] == "up"
        assert b["allowance"] == pytest.approx(math.pi / 2 * 3.9, abs=1e-6) and b["k_factor"] == pytest.approx(0.45)
        assert b["deduction"] == pytest.approx(10 - math.pi / 2 * 3.9, abs=1e-6)
    assert len(row["loops"]) == 1 and row["walls"] == 5 and len(row["bends"]) == 4
    assert all(len(b["lines"]) == 1 for b in row["bends"])
    # the cut after the flat pattern went through the folded part only
    assert res["results"][cut].status == "ok"
    assert K.volume(fb.shape) == pytest.approx(2 * row["area"], rel=1e-9)


def test_dxf_round_trip(tmp_path):
    ezdxf = pytest.importorskip("ezdxf")
    k = 0.4
    d, eng, sm = l_with_holes(k)
    st = regen(d, eng)["state"]
    flat = flat_of(st, sm)
    BA = math.pi / 2 * (3 + k * 2)
    p = X.write_dxf(flat, str(tmp_path / "l.dxf"), "mm")
    doc = ezdxf.readfile(p)
    msp = doc.modelspace()
    kinds = Counter((e.dxftype(), e.dxf.layer) for e in msp)
    assert kinds == {("LINE", "CUT"): 4, ("CIRCLE", "CUT"): 2, ("LINE", "BEND_UP"): 1}
    assert {"CUT", "BEND_UP", "BEND_DOWN"} <= {layer.dxf.name for layer in doc.layers}
    assert doc.header["$INSUNITS"] == 4
    xs = [v for e in msp if e.dxftype() == "LINE" and e.dxf.layer == "CUT" for v in (e.dxf.start[0], e.dxf.end[0])]
    ys = [v for e in msp if e.dxftype() == "LINE" and e.dxf.layer == "CUT" for v in (e.dxf.start[1], e.dxf.end[1])]
    assert (min(xs), max(xs)) == pytest.approx((0, 85 + BA), abs=1e-6) and (min(ys), max(ys)) == pytest.approx((0, 40), abs=1e-6)
    assert dxf_loops(msp) == 3                      # the outline and two holes
    circles = sorted((round(e.dxf.radius, 6), round(e.dxf.center[0], 4), round(e.dxf.center[1], 4)) for e in msp if e.dxftype() == "CIRCLE")
    assert circles == [(2.5, 10.0, 12.0), (3.0, round(60 + BA + 10, 4), 20.0)]
    bend = [e for e in msp if e.dxf.layer == "BEND_UP"][0]
    assert bend.dxf.start[0] == pytest.approx(60 + BA / 2, abs=1e-6) and bend.dxf.end[0] == pytest.approx(60 + BA / 2, abs=1e-6)
    assert abs(bend.dxf.start[1] - bend.dxf.end[1]) == pytest.approx(40, abs=1e-6)
    # inches: 1:1 in the document unit
    p2 = X.write_dxf(flat, str(tmp_path / "l_in.dxf"), "in")
    doc2 = ezdxf.readfile(p2)
    xs2 = [v for e in doc2.modelspace() if e.dxftype() == "LINE" and e.dxf.layer == "CUT" for v in (e.dxf.start[0], e.dxf.end[0])]
    assert doc2.header["$INSUNITS"] == 1 and max(xs2) - min(xs2) == pytest.approx((85 + BA) / 25.4, abs=1e-9)


def test_dxf_of_a_tray_with_reliefs_and_a_down_bend(tmp_path):
    ezdxf = pytest.importorskip("ezdxf")
    d, eng, sm, fl = box("material_inside", "round", k=0.45)
    st = regen(d, eng)["state"]
    # one more flange, folded down from the tip of the first
    tip = edge_ref(st, sm, [f"{fl}/w0/out", f"{fl}/w0/tip"])
    d.add_feature("sm_flange", {"edges": [tip], "length": "8", "position": "bend_outside", "length_from": "tangent"})
    st = regen(d, eng)["state"]
    flat = flat_of(st, sm)
    assert Counter(b["direction"] for b in flat.bends) == {"up": 4, "down": 1}
    msp = ezdxf.readfile(X.write_dxf(flat, str(tmp_path / "tray.dxf"))).modelspace()
    layers = Counter(e.dxf.layer for e in msp if e.dxftype() == "LINE" and e.dxf.layer != "CUT")
    assert layers == {"BEND_UP": 4, "BEND_DOWN": 1}
    assert dxf_loops(msp) == 1
    assert sum(1 for e in msp if e.dxftype() == "ARC") == 4          # the four round corner reliefs
    pts = [p for e in msp if e.dxftype() == "LINE" and e.dxf.layer == "CUT" for p in (e.dxf.start, e.dxf.end)]
    ext = (max(p[0] for p in pts) - min(p[0] for p in pts), max(p[1] for p in pts) - min(p[1] for p in pts))
    assert ext == pytest.approx(size(flat), abs=1e-6)


def test_server_dxf_export_of_a_sheet_metal_face(tmp_path, monkeypatch):
    """The UI path: right-click a face, Export face as DXF -> POST /api/export {format: dxf, ref}."""
    ezdxf = pytest.importorskip("ezdxf")
    from fastapi.testclient import TestClient
    monkeypatch.setenv("ANVIL_RUNS", str(tmp_path / "runs"))
    from anvil import document, server
    monkeypatch.setattr(document, "DOCS_DIR", str(tmp_path / "docs"))
    monkeypatch.setattr(server, "DOCS_DIR", str(tmp_path / "docs"))
    server.SESSION = server.Session()
    try:
        with TestClient(server.app) as c:
            def op(name, **args):
                r = c.post("/api/op", json={"op": name, "args": args})
                assert r.status_code == 200, r.text
                return r.json()
            assert c.post("/api/file", json={"action": "new", "name": "SM", "save": False}).status_code == 200
            op("set_units", units="in")
            E, C = rect("60 mm", "40 mm")
            sk = op("add_feature", type="sketch", params={"plane": TOP, "entities": E, "constraints": C})["id"]
            sm = op("add_feature", type="sheet_metal", params={"mode": "flat", "profile": [{"t": "sketch", "id": sk}], "thickness": "2 mm",
                                                               "radius": "3 mm", "k": 0.5})["id"]
            q = c.post("/api/query", json={"q": {"t": "q", "kind": "edge", "body": sm}, "limit": 100}).json()["results"]
            e = next(x["ref"] for x in q if sorted(x["faces"]) == [f"{sm}/end", f"{sm}/side/l2"])
            op("add_feature", type="sm_flange", params={"edges": [e], "length": "25 mm", "length_from": "tangent", "position": "bend_outside"})
            st = op("add_feature", type="sm_flat", params={})["state"]
            assert all(r["status"] == "ok" for r in st["results"].values()), st["results"]
            tags = {b["id"]: b["tags"] for b in st["bodies"]}
            assert tags[sm]["sheetmetal"]["t"] == 2.0
            flat_id = next(b for b, t in tags.items() if t.get("sm_flat") == sm)
            want = (85 + math.pi / 2 * 4) / 25.4
            for body in (sm, flat_id):                 # a face of the folded part, and a face of the flat-pattern body
                face = c.post("/api/query", json={"q": {"t": "q", "kind": "face", "body": body, "type": "plane"}, "limit": 1}).json()["results"][0]["ref"]
                out = str(tmp_path / f"{body}.dxf")
                r = c.post("/api/export", json={"format": "dxf", "ref": face, "path": out})
                assert r.status_code == 200, r.text
                msp = ezdxf.readfile(r.json()["path"]).modelspace()
                xs = [v for en in msp if en.dxf.layer == "CUT" for v in (en.dxf.start[0], en.dxf.end[0])]
                assert max(xs) - min(xs) == pytest.approx(want, abs=1e-9)
                assert sum(1 for en in msp if en.dxf.layer == "BEND_UP") == 1
            # the flat solid goes out as STEP like any other part
            r = c.post("/api/export", json={"format": "step", "bodies": [flat_id], "path": str(tmp_path / "flat.step")})
            assert r.status_code == 200 and (tmp_path / "flat.step").stat().st_size > 1000
            # a face of an ordinary part still exports as that face
            op("add_feature", type="primitive", params={"shape": "box", "x": "10 mm", "y": "10 mm", "z": "10 mm", "op": "new", "px": "200 mm"})
            st2 = c.get("/api/state").json()
            plain = next(b["id"] for b in st2["bodies"] if not b["tags"])
            face = c.post("/api/query", json={"q": {"t": "q", "kind": "face", "body": plain, "normal": "+z"}, "limit": 1}).json()["results"][0]["ref"]
            r = c.post("/api/export", json={"format": "dxf", "ref": face, "path": str(tmp_path / "plain.dxf")})
            assert r.status_code == 200, r.text
    finally:
        server.SESSION = None


# --------------------------------------------------------------------------- hem, tab, bend, corner, rip, convert
def test_hems():
    t = 2.0
    for kind, extra, r, th in (("open", {"gap": "1.5"}, 0.75, math.pi), ("closed", {}, 0.05, math.pi),
                                ("rolled", {"radius": "2", "angle": "270 deg"}, 2.0, 1.5 * math.pi)):
        d, eng, sm, st = base(60, 40, t, 3, k=0.5)
        d.add_feature("sm_hem", {"edges": [top_edge(st, sm, "l2")], "kind": kind, "length": "8", **extra})
        st = regen(d, eng)["state"]
        body = st.bodies[sm]
        flat = flat_of(st, sm)
        H = 0.0 if kind == "rolled" else 8.0
        assert len(flat.bends) == 1 and flat.bends[0]["angle"] == pytest.approx(math.degrees(th)) and flat.bends[0]["radius"] == pytest.approx(r)
        # inside the edge: the part is no longer than the wall was
        assert bbox(body.shape, tight=True)[1][0] == pytest.approx(60, abs=1e-6)
        assert size(flat)[0] == pytest.approx(60 - (r + t) + th * (r + 0.5 * t) + H, abs=1e-6)
        assert K.volume(body.shape) == pytest.approx(t * flat.area, rel=1e-9) and K.is_valid(body.shape)


def test_tab_and_cut():
    d, eng, sm, st = base(60, 40, 2, 3)
    E, C = rect(20, 10, 60, 15)                    # sticks out of the x = 60 edge
    ts = d.add_feature("sketch", {"plane": TOP, "entities": E, "constraints": C})
    tab = d.add_feature("sm_tab", {"profile": [{"t": "sketch", "id": ts}]})
    E, C = rect(10, 10, 5, 5)
    cs = d.add_feature("sketch", {"plane": TOP, "entities": E, "constraints": C})
    d.add_feature("sm_tab", {"profile": [{"t": "sketch", "id": cs}], "op": "remove"})
    st = regen(d, eng)["state"]
    assert len(st.bodies) == 1
    flat = flat_of(st, sm)
    assert K.volume(st.bodies[sm].shape) == pytest.approx(2 * (2400 + 200 - 100), rel=1e-9)
    assert flat.area == pytest.approx(2500, abs=1e-6) and len(flat.loops()) == 2 and size(flat)[0] == pytest.approx(80, abs=1e-6)
    # a flange on the end of the tab
    e = edge_ref(st, sm, [f"{sm}/end", f"{tab}/side/l2"])
    d.add_feature("sm_flange", {"edges": [e], "length": "10", "position": "bend_outside", "length_from": "tangent"})
    st = regen(d, eng)["state"]
    assert size(flat_of(st, sm))[0] == pytest.approx(80 + math.pi / 2 * 3.9 + 10, abs=1e-6)
    # a tab that does not touch the wall is refused
    E, C = rect(5, 5, 100, 100)
    fs = d.add_feature("sketch", {"plane": TOP, "entities": E, "constraints": C})
    bad = d.add_feature("sm_tab", {"profile": [{"t": "sketch", "id": fs}]})
    r = eng.regen(d.data)
    assert r["results"][bad].status == "error" and "join" in r["results"][bad].message


@pytest.mark.parametrize("flip", [False, True])
@pytest.mark.parametrize("line_at", ["centre", "start", "end"])
def test_bend_along_a_sketch_line(flip, line_at):
    t, r, k = 2.0, 3.0, 0.4
    d, eng, sm, st = base(60, 40, t, r, k=k)
    hs = d.add_feature("sketch", {"plane": TOP, "entities": circle(3, 52, 20), "constraints": []})
    d.add_feature("extrude", {"profile": [{"t": "sketch", "id": hs}], "end": "through_all", "second": True, "op": "remove"})
    ls = d.add_feature("sketch", {"plane": TOP, "entities": {"a": {"type": "point", "x": 40, "y": 0}, "b": {"type": "point", "x": 40, "y": 40},
                                                             "l": {"type": "line", "a": "a", "b": "b"}}, "constraints": []})
    bd = d.add_feature("sm_bend", {"line": [{"t": "skedge", "sketch": ls, "id": "l"}], "angle": "90 deg", "flip": flip, "line_at": line_at})
    res = regen(d, eng)
    st = res["state"]
    body = st.bodies[sm]
    BA = math.pi / 2 * (r + k * t)
    flat = flat_of(st, sm)
    # the flat is what it was before the bend
    assert size(flat) == pytest.approx((60, 40), abs=1e-6) and flat.area == pytest.approx(2400 - math.pi * 9, abs=1e-6)
    holes = [np.mean(L["pts"], axis=0) for L in flat.loops() if not L["outer"]]
    assert len(holes) == 1 and holes[0] == pytest.approx((52, 20), abs=1e-3)
    assert len(flat.bends) == 1 and flat.bends[0]["direction"] == ("down" if flip else "up")
    x_line = 40 + {"centre": 0.0, "start": BA / 2, "end": -BA / 2}[line_at]
    assert flat.bends[0]["lines"][0][0][0] == pytest.approx(x_line, abs=1e-5)
    # folded: the still side ends at the bend's tangent line, the far side stands up (or hangs down)
    x_tan = x_line - BA / 2
    far = 60 - (x_line + BA / 2)
    bb = bbox(body.shape, tight=True)
    assert bb[0][0] == pytest.approx(0, abs=1e-6)
    if not flip:
        assert bb[1][0] == pytest.approx(x_tan + r + t, abs=1e-6) and bb[1][2] == pytest.approx(t + r + far, abs=1e-6)
    else:
        assert bb[1][0] == pytest.approx(x_tan + r + t, abs=1e-6) and bb[0][2] == pytest.approx(-(r + far), abs=1e-6)
    assert K.volume(body.shape) == pytest.approx(t * (flat.area - 40 * BA) + math.pi / 2 * t * (r + t / 2) * 40, rel=1e-9)
    assert res["results"][bd].info["bend"]["allowance"] == pytest.approx(BA, abs=1e-6)


def test_bend_carries_what_is_attached_and_needs_a_full_line():
    d, eng, sm, st = base(60, 40, 2, 3, k=0.5)
    fl = d.add_feature("sm_flange", {"edges": [top_edge(st, sm, "l2")], "length": "15", "position": "bend_outside", "length_from": "tangent"})
    ls = d.add_feature("sketch", {"plane": TOP, "entities": {"a": {"type": "point", "x": 30, "y": 0}, "b": {"type": "point", "x": 30, "y": 40},
                                                             "l": {"type": "line", "a": "a", "b": "b"}}, "constraints": []})
    bd = d.add_feature("sm_bend", {"line": [{"t": "sketch", "id": ls}], "angle": "45 deg"})
    st = regen(d, eng)["state"]
    flat = flat_of(st, sm)
    BA = math.pi / 2 * 4
    assert len(flat.bends) == 2 and flat.walls == 3
    assert sorted(b["angle"] for b in flat.bends) == pytest.approx([45, 90])
    assert size(flat)[0] == pytest.approx(60 + BA + 15, abs=1e-6)                 # unchanged by the new bend
    assert K.volume(st.bodies[sm].shape) == pytest.approx(2 * flat.area, rel=1e-9)
    # keeping the other side still moves the base wall instead; the flat is still the same
    d.update_feature(bd, {"flip_side": True})
    st = regen(d, eng)["state"]
    f2 = flat_of(st, sm)
    assert f2.area == pytest.approx(flat.area, abs=1e-6) and len(f2.bends) == 2
    # a line that stops short of the edge cannot fold the wall
    d.update_feature(ls, {"entities": {"a": {"type": "point", "x": 30, "y": 5}, "b": {"type": "point", "x": 30, "y": 35},
                                       "l": {"type": "line", "a": "a", "b": "b"}}})
    r = eng.regen(d.data)
    assert r["results"][bd].status == "error" and "edge to edge" in r["results"][bd].message


def test_corner_relief_and_rip():
    d, eng, sm, st = base(60, 40, 2, 3, k=0.5, corner="none")
    d.add_feature("sm_flange", {"edges": [top_edge(st, sm, "l1"), top_edge(st, sm, "l2")], "length": "15", "position": "bend_outside"})
    st = regen(d, eng)["state"]
    a0 = flat_of(st, sm).area
    d.add_feature("sm_corner", {"at": [{"t": "vertex", "body": sm, "p": [60, 0, 2]}], "kind": "round", "size": "6"})
    st = regen(d, eng)["state"]
    f1 = flat_of(st, sm)
    assert a0 - f1.area > math.pi * 9 / 4 - 1e-6 and K.is_valid(st.bodies[sm].shape)       # at least the quarter disc of the base
    # (a straight hole through the ends of the two bends is not exactly a prism of the flat: close, not equal)
    assert K.volume(st.bodies[sm].shape) == pytest.approx(2 * f1.area, rel=1e-3)
    ls = d.add_feature("sketch", {"plane": TOP, "entities": {"a": {"type": "point", "x": 20, "y": 0}, "b": {"type": "point", "x": 20, "y": 25},
                                                             "l": {"type": "line", "a": "a", "b": "b"}}, "constraints": []})
    d.add_feature("sm_rip", {"lines": [{"t": "sketch", "id": ls}], "own_gap": True, "gap": "0.2"})
    st = regen(d, eng)["state"]
    f2 = flat_of(st, sm)
    assert f1.area - f2.area == pytest.approx(25 * 0.2, abs=1e-6) and len(st.bodies) == 1


def test_convert_an_existing_thin_part():
    """A thin L extruded and filleted with ordinary features becomes a sheet-metal part: its bend is recognised."""
    d, eng = Document(), Engine()
    E = {"a": {"type": "point", "x": 0, "y": 30}, "b": {"type": "point", "x": 0, "y": 0}, "c": {"type": "point", "x": 50, "y": 0},
         "l1": {"type": "line", "a": "a", "b": "b"}, "l2": {"type": "line", "a": "b", "b": "c"}}
    sk = d.add_feature("sketch", {"plane": FRONT, "entities": E, "constraints": []})
    ex = d.add_feature("extrude", {"profile": [{"t": "sketch", "id": sk}], "depth": "40", "op": "new", "thin": True, "thickness": "1.5"})
    d.add_feature("fillet", {"edges": [{"t": "q", "kind": "edge", "parallel": "y", "convexity": "concave"}], "radius": "2"})
    d.add_feature("fillet", {"edges": [{"t": "q", "kind": "edge", "parallel": "y", "convexity": "convex", "inside": [[-5, -100, -5], [5, 100, 5]]}],
                             "radius": "3.5"})
    st = regen(d, eng)["state"]
    body = st.bodies[ex]
    assert SM.get(body) is None
    from anvil.engine import run_query
    f = run_query(st, {"t": "q", "kind": "face", "type": "plane", "normal": "-z"})[0]
    ref = make_ref(st, "face", ex, [hash(x) for x in body.faces()].index(hash(f.face)))
    cv = d.add_feature("sheet_metal", {"mode": "convert", "face": [ref], "k": 0.5})
    res = regen(d, eng)
    st = res["state"]
    info = res["results"][cv].info["sheetmetal"]
    assert info["thickness"] == pytest.approx(1.5, abs=1e-5) and info["walls"] == 2 and info["bends"] == 1
    flat = flat_of(st, ex)
    assert flat.bends[0]["radius"] == pytest.approx(2, abs=1e-5) and flat.bends[0]["angle"] == pytest.approx(90)
    assert K.volume(st.bodies[ex].shape) == pytest.approx(1.5 * flat.area, rel=1e-5)
    # and it takes a flange like any other sheet-metal part
    edges = run_query(st, {"t": "q", "kind": "edge", "type": "line", "parallel": "y", "at": "max z"})
    top = max(edges, key=lambda e: e.info["centroid"][0])
    idx = [hash(x) for x in st.bodies[ex].edges()].index(hash(top.edge))
    d.add_feature("sm_flange", {"edges": [make_ref(st, "edge", ex, idx)], "length": "10", "position": "bend_outside", "length_from": "tangent",
                                "angle": "90 deg"})
    st = regen(d, eng)["state"]
    f2 = flat_of(st, ex)
    assert len(f2.bends) == 2 and f2.walls == 3
    # a thick block is refused
    d2, eng2 = Document(), Engine()
    b = d2.add_feature("primitive", {"shape": "box", "x": "40", "y": "40", "z": "3", "op": "new"})
    st2 = regen(d2, eng2)["state"]
    side = run_query(st2, {"t": "q", "kind": "face", "normal": "+x"})[0]
    ref = make_ref(st2, "face", b, [hash(x) for x in st2.bodies[b].faces()].index(hash(side.face)))
    cv2 = d2.add_feature("sheet_metal", {"mode": "convert", "face": [ref], "measure": False, "thickness": "3"})
    r2 = eng2.regen(d2.data)
    assert r2["results"][cv2].status == "error"


def test_errors_are_readable():
    d, eng, sm, st = base(60, 40, 2, 3)
    # an edge of a part that is not sheet metal
    blk = d.add_feature("primitive", {"shape": "box", "x": "10", "y": "10", "z": "10", "op": "new", "px": "200"})
    st = regen(d, eng)["state"]
    fl = d.add_feature("sm_flange", {"edges": [{"t": "q", "kind": "edge", "body": blk, "count": 1}], "length": "10"})
    r = eng.regen(d.data)
    assert r["results"][fl].status == "error" and "not a sheet-metal part" in r["results"][fl].message and r["results"][fl].param == "edges"
    # a vertical (thickness) edge of the wall is not an edge a flange can start from
    d.update_feature(fl, {"edges": [{"t": "q", "kind": "edge", "body": sm, "parallel": "z", "count": 1}]})
    r = eng.regen(d.data)
    assert r["results"][fl].status == "error" and "side of a sheet-metal wall" in r["results"][fl].message
    # shorter than its own bend
    d.update_feature(fl, {"edges": [top_edge(st, sm, "l2")], "length": "2"})
    r = eng.regen(d.data)
    assert r["results"][fl].status == "error" and r["results"][fl].param == "length"
    assert r["results"][fl].info.get("handles"), "the drag handle must stay while the feature fails"
    # nothing to unfold
    d2, eng2 = Document(), Engine()
    d2.add_feature("primitive", {"shape": "box", "x": "10", "y": "10", "z": "10", "op": "new"})
    fp = d2.add_feature("sm_flat", {})
    r = eng2.regen(d2.data)
    assert r["results"][fp].status == "error" and "no sheet-metal part" in r["results"][fp].message


# --------------------------------------------------------------------------- more ways in and out
def _down_face(st, bid):
    """Reference of the biggest flat face of a body that looks down (the underside of a tray's base)."""
    from anvil.sheetmetal import occ as O
    b = st.bodies[bid]
    cands = [(O.area(f), i) for i, f in enumerate(b.faces()) if O.plane_of_face(f) is not None and O.plane_of_face(f)[0][2] < -0.99]
    return make_ref(st, "face", bid, max(cands)[1])


def test_convert_an_imported_step_and_a_mirrored_copy(tmp_path):
    import build123d as bd
    d, eng, sm, fl = box("material_inside", "round", k=0.5, H=15.0)
    st = regen(d, eng)["state"]
    f0 = flat_of(st, sm)
    # the folded tray out as STEP and back in: an ordinary solid, which Convert unfolds to the same blank
    path = str(tmp_path / "tray.step")
    bd.export_step(bd.Solid(st.bodies[sm].shape), path)
    d2, eng2 = Document(), Engine()
    d2.add_feature("import", {"path": path})
    st2 = regen(d2, eng2)["state"]
    bid = next(iter(st2.bodies))
    cv = d2.add_feature("sheet_metal", {"mode": "convert", "face": [_down_face(st2, bid)], "k": 0.5})
    res = regen(d2, eng2)
    info = res["results"][cv].info["sheetmetal"]
    assert info["thickness"] == pytest.approx(2, abs=1e-5) and info["walls"] == 5 and info["bends"] == 4
    f2 = flat_of(res["state"], bid)
    assert f2.area == pytest.approx(f0.area, abs=1e-5) and size(f2) == pytest.approx(size(f0), abs=1e-5)
    # a mirrored copy is an ordinary solid as well, and converts
    mp = d.add_feature("plane", {"mode": "offset", "base": RIGHT, "distance": "-30 mm"})
    d.add_feature("mirror", {"what": "parts", "bodies": [{"t": "body", "id": sm}], "plane": [{"t": "plane", "id": mp}], "op": "new"})
    st = regen(d, eng)["state"]
    copy = next(b for b in st.bodies.values() if b.id != sm)
    assert SM.get(copy) is None
    d.add_feature("sheet_metal", {"mode": "convert", "face": [_down_face(st, copy.id)], "k": 0.5})
    st = regen(d, eng)["state"]
    fm = flat_of(st, copy.id)
    assert fm.area == pytest.approx(f0.area, abs=1e-6) and len(fm.bends) == 4 and {b["direction"] for b in fm.bends} == {"up"}


def test_hole_feature_on_a_flange_and_a_moved_part():
    d, eng, sm, st = base(60, 40, 2, 3, k=0.5)
    fl = d.add_feature("sm_flange", {"edges": [top_edge(st, sm, "l2")], "length": "30", "position": "bend_outside", "length_from": "tangent"})
    st = regen(d, eng)["state"]
    b = st.bodies[sm]
    out = [make_ref(st, "face", sm, i) for i, f in enumerate(b.faces()) if b.face_name(f) == f"{fl}/w0/out"]
    hs = d.add_feature("sketch", {"plane": out, "entities": {"a": {"type": "point", "x": 20, "y": 20}}, "constraints": []})
    d.add_feature("hole", {"at": [{"t": "skpoint", "sketch": hs, "id": "a"}], "size": "M5", "kind": "simple"})
    st = regen(d, eng)["state"]
    assert st.sketches[hs].points["a"] == pytest.approx([65, 20, 20], abs=1e-9)
    flat = flat_of(st, sm)
    BA = math.pi / 2 * 4
    holes = [np.mean(L["pts"], axis=0) for L in flat.loops() if not L["outer"]]
    assert len(holes) == 1 and holes[0] == pytest.approx((60 + BA + (20 - 5), 20), abs=1e-3)
    # the whole part turned about X: still unfolds to the same blank, and still takes a flange by its named edge
    d.add_feature("transform", {"mode": "rotate", "bodies": [{"t": "body", "id": sm}], "axis": [{"t": "axis", "id": "x"}], "angle": "40 deg"})
    st = regen(d, eng)["state"]
    f2 = flat_of(st, sm)
    assert f2.area == pytest.approx(flat.area, abs=1e-6) and len(f2.bends) == 1
    d.add_feature("sm_flange", {"edges": [edge_ref(st, sm, [f"{fl}/w0/in", f"{fl}/w0/tip"])], "length": "10", "position": "bend_outside",
                                "length_from": "tangent"})
    st = regen(d, eng)["state"]
    f3 = flat_of(st, sm)
    assert len(f3.bends) == 2 and size(f3)[0] == pytest.approx(60 + 30 + 10 + 2 * BA, abs=1e-6)


def test_extrude_profile_with_a_sketch_arc():
    """A line, a tangent arc and a line: the arc is the bend (radius 6 on the sketch = the outside; inside 4)."""
    d, eng = Document(), Engine()
    E = {"a": {"type": "point", "x": 0, "y": 0}, "b": {"type": "point", "x": 40, "y": 0}, "c": {"type": "point", "x": 40, "y": 6},
         "e": {"type": "point", "x": 46, "y": 6}, "g": {"type": "point", "x": 46, "y": 30},
         "l1": {"type": "line", "a": "a", "b": "b"}, "ar": {"type": "arc", "c": "c", "a": "b", "b": "e"}, "l2": {"type": "line", "a": "e", "b": "g"}}
    sk = d.add_feature("sketch", {"plane": FRONT, "entities": E, "constraints": []})
    sm = d.add_feature("sheet_metal", {"mode": "extrude", "curves": [{"t": "sketch", "id": sk}], "thickness": "2", "radius": "3", "depth": "50", "k": 0.5})
    st = regen(d, eng)["state"]
    flat = flat_of(st, sm)
    assert [(b["angle"], b["radius"]) for b in flat.bends] == [(pytest.approx(90), pytest.approx(4))]
    assert sorted(size(flat)) == pytest.approx(sorted([40 + 24 + math.pi / 2 * 5, 50]), abs=1e-6)
    # a closed profile cannot be unfolded
    E2, _ = rect(30, 20)
    sk2 = d.add_feature("sketch", {"plane": FRONT, "entities": E2, "constraints": []})
    bad = d.add_feature("sheet_metal", {"mode": "extrude", "curves": [{"t": "sketch", "id": sk2}], "thickness": "1", "radius": "2", "depth": "30"})
    r = eng.regen(d.data)
    assert r["results"][bad].status == "error" and "open" in r["results"][bad].message


def test_side_face_pick_and_warnings():
    d, eng, sm, st = base(60, 40, 2, 3, k=0.5)
    b = st.bodies[sm]
    side = next(i for i, f in enumerate(b.faces()) if b.face_name(f) == f"{sm}/side/l2")
    d.add_feature("sm_flange", {"edges": [make_ref(st, "face", sm, side)], "length": "20", "position": "bend_outside", "length_from": "tangent"})
    st = regen(d, eng)["state"]
    assert bbox(st.bodies[sm].shape, tight=True)[1][2] == pytest.approx(25, abs=1e-6)        # up, from the top edge of that face
    # two long flanges leaning in from opposite edges cross over the base: the feature says so
    d2, eng2, sm2, st2 = base(60, 40, 2, 3, k=0.5)
    fl = d2.add_feature("sm_flange", {"edges": [top_edge(st2, sm2, "l2"), top_edge(st2, sm2, "l4")], "length": "50", "position": "bend_outside",
                                      "length_from": "tangent", "angle": "135 deg"})
    r = eng2.regen(d2.data)
    assert r["results"][fl].status == "warn" and "runs into" in r["results"][fl].message
    # a lump that is not sheet metal: the flat pattern feature says it does not account for the whole part
    d.add_feature("primitive", {"shape": "box", "x": "10", "y": "10", "z": "10", "op": "add", "px": "20", "py": "10"})
    fp = d.add_feature("sm_flat", {})
    r = eng.regen(d.data)
    assert r["results"][fp].status == "warn" and "whole part" in r["results"][fp].message


def test_convert_with_sharp_edges_turned_into_bends():
    """A thin U extruded with sharp corners: Convert rounds the picked edges into bends (r inside, r + t outside)."""
    from anvil.engine import run_query
    t, r, k = 1.5, 2.0, 0.5
    d, eng = Document(), Engine()
    E = {"a": {"type": "point", "x": 0, "y": 30}, "b": {"type": "point", "x": 0, "y": 0}, "c": {"type": "point", "x": 50, "y": 0},
         "e": {"type": "point", "x": 50, "y": 20},
         "l1": {"type": "line", "a": "a", "b": "b"}, "l2": {"type": "line", "a": "b", "b": "c"}, "l3": {"type": "line", "a": "c", "b": "e"}}
    sk = d.add_feature("sketch", {"plane": FRONT, "entities": E, "constraints": []})
    ex = d.add_feature("extrude", {"profile": [{"t": "sketch", "id": sk}], "depth": "40", "op": "new", "thin": True, "thickness": str(t)})
    st = regen(d, eng)["state"]
    body = st.bodies[ex]
    bb = bbox(body.shape, tight=True)
    outer = [bb[1][0] - bb[0][0], bb[1][2] - bb[0][2]]                    # outside width and height of the U
    low = bb[0][2]
    base_face = run_query(st, {"t": "q", "kind": "face", "type": "plane", "normal": "-z", "at": "min z"})[0]
    ref = make_ref(st, "face", ex, [hash(x) for x in body.faces()].index(hash(base_face.face)))
    # one bend picked by its inside (concave) edge, the other by its outside edge
    ins = run_query(st, {"t": "q", "kind": "edge", "type": "line", "parallel": "y", "convexity": "concave"})
    outs = [e for e in run_query(st, {"t": "q", "kind": "edge", "type": "line", "parallel": "y", "convexity": "convex"})
            if abs(e.info["centroid"][2] - low) < 1e-6]
    e_in = min(ins, key=lambda e: e.info["centroid"][0])
    e_out = max(outs, key=lambda e: e.info["centroid"][0])
    idx = lambda e: [hash(x) for x in body.edges()].index(hash(e.edge))  # noqa: E731
    cv = d.add_feature("sheet_metal", {"mode": "convert", "face": [ref], "radius": str(r), "k": k,
                                       "bend_edges": [make_ref(st, "edge", ex, idx(e_in)), make_ref(st, "edge", ex, idx(e_out))]})
    res = regen(d, eng)
    st = res["state"]
    info = res["results"][cv].info["sheetmetal"]
    assert info["thickness"] == pytest.approx(t, abs=1e-5) and info["walls"] == 3 and info["bends"] == 2
    flat = flat_of(st, ex)
    assert all(b["radius"] == pytest.approx(r, abs=1e-6) and b["angle"] == pytest.approx(90) for b in flat.bends)
    # outside lengths less the outside setbacks, plus the two allowances
    BA = math.pi / 2 * (r + k * t)
    legs = sorted([bb[1][2] - bb[0][2], 20 + (bb[1][2] - bb[0][2] - 30)])           # the two uprights, outside heights
    developed = outer[0] + legs[0] + legs[1] - 4 * (r + t) + 2 * BA
    assert sorted(size(flat)) == pytest.approx(sorted([developed, 40]), abs=1e-6)
    assert K.volume(st.bodies[ex].shape) == pytest.approx(t * flat.area, rel=1e-9)
    # without the bend edges the sharp part has one wall only, and the flat pattern feature says it is not all there
    d.update_feature(cv, {"bend_edges": []})
    fp = d.add_feature("sm_flat", {})
    r2 = eng.regen(d.data)
    assert r2["results"][cv].info["sheetmetal"]["bends"] == 0
    assert r2["results"][fp].status == "warn" and "whole part" in r2["results"][fp].message


def test_convert_a_shelled_box_into_a_tray():
    """Shell a block, cut the four corners open, Convert with the four floor edges as bends: a tray that unfolds."""
    from anvil.engine import run_query
    t, r = 2.0, 2.0
    d, eng = Document(), Engine()
    bx = d.add_feature("primitive", {"shape": "box", "x": "60", "y": "40", "z": "20", "op": "new", "px": "30", "py": "20", "pz": "10"})
    d.add_feature("shell", {"faces": [{"t": "q", "kind": "face", "normal": "+z"}], "thickness": str(t)})
    n = t + r + 0.5                                   # room at each corner for the two bends to end
    E = {}
    for i, (cx, cy) in enumerate([(0, 0), (60, 0), (60, 40), (0, 40)]):
        for j, (x, y) in enumerate([(cx - n, cy - n), (cx + n, cy - n), (cx + n, cy + n), (cx - n, cy + n)]):
            E[f"p{i}{j}"] = {"type": "point", "x": x, "y": y}
        for j in range(4):
            E[f"l{i}{j}"] = {"type": "line", "a": f"p{i}{j}", "b": f"p{i}{(j + 1) % 4}"}
    cs = d.add_feature("sketch", {"plane": TOP, "entities": E, "constraints": []})
    d.add_feature("extrude", {"profile": [{"t": "sketch", "id": cs}], "end": "through_all", "second": True, "op": "remove"})
    st = regen(d, eng)["state"]
    body = st.bodies[bx]
    floor = run_query(st, {"t": "q", "kind": "face", "type": "plane", "normal": "-z", "at": "min z"})[0]
    ref = make_ref(st, "face", bx, [hash(x) for x in body.faces()].index(hash(floor.face)))
    ins = run_query(st, {"t": "q", "kind": "edge", "type": "line", "convexity": "concave", "perpendicular": "z"})
    assert len(ins) == 4
    edges = [make_ref(st, "edge", bx, [hash(x) for x in body.edges()].index(hash(e.edge))) for e in ins]
    d.add_feature("sheet_metal", {"mode": "convert", "face": [ref], "radius": str(r), "k": 0.5, "bend_edges": edges})
    st = regen(d, eng)["state"]
    flat = flat_of(st, bx)
    BA = math.pi / 2 * (r + 0.5 * t)
    assert flat.walls == 5 and len(flat.bends) == 4 and flat.overlap < 1e-9
    wall = 20 - (r + t)                               # flat height of each side wall above its bend
    assert size(flat) == pytest.approx((60 - 2 * (r + t) + 2 * (BA + wall), 40 - 2 * (r + t) + 2 * (BA + wall)), abs=1e-6)
    assert K.volume(st.bodies[bx].shape) == pytest.approx(t * flat.area, rel=1e-9)
