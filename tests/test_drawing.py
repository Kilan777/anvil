"""Drawings: hidden-line projection, views and their alignment, sections, dimensions that follow the model, sheets,
and the PDF / DXF / SVG output."""
import math
import os
import re
import zlib

import numpy as np
import pytest
from fastapi.testclient import TestClient

from anvil.drawing import annot as A, model as M, prims as P, project as PJ
from anvil.drawing.export import to_pdf, to_svg

FRONT = ((1, 0, 0), (0, 0, 1), (0, -1, 0))
TOP = ((1, 0, 0), (0, 1, 0), (0, 0, 1))
RIGHT = ((0, 1, 0), (0, 0, 1), (1, 0, 0))


# =========================================================================== projection (no server)
def block_with_hole():
    """60 x 40 x 20 block centred on the origin in x / y, z from 0 to 20, with a through hole Ø10 at (10, 5)."""
    import build123d as bd
    return (bd.Pos(0, 0, 10) * bd.Box(60, 40, 20) - bd.Pos(10, 5, 10) * bd.Cylinder(5, 20)).wrapped


def kinds(curves):
    out = {}
    for c in curves:
        out[c[0]] = out.get(c[0], 0) + 1
    return out


def test_projection_of_a_block_with_a_hole_counts_and_extents():
    shape = block_with_hole()
    top = PJ.project([shape], TOP)
    # from above: the outline and the hole, nothing hidden (the bottom edges lie under the top ones)
    assert kinds(top["visible"]) == {"L": 4, "C": 1} and top["hidden"] == []
    assert top["bbox"] == pytest.approx([-30, -20, 30, 20])
    circle = next(c for c in top["visible"] if c[0] == "C")
    assert circle[1:] == pytest.approx([10, 5, 5])
    front = PJ.project([shape], FRONT)
    # from the front: a rectangle; the hole is two hidden lines (its silhouette), nothing else
    assert kinds(front["visible"]) == {"L": 4} and kinds(front["hidden"]) == {"L": 2}
    assert front["bbox"] == pytest.approx([-30, 0, 30, 20])
    assert sorted(round(c[1], 6) for c in front["hidden"]) == [5, 15]
    right = PJ.project([shape], RIGHT)
    assert kinds(right["visible"]) == {"L": 4} and kinds(right["hidden"]) == {"L": 2}
    assert right["bbox"] == pytest.approx([-20, 0, 20, 20])
    assert sorted(round(c[1], 6) for c in right["hidden"]) == [0, 10]
    iso = PJ.project([shape], M.orient_frame("iso"))
    # isometric: 9 of the 12 box edges are visible, 3 hidden; the hole rim is an ellipse
    assert kinds(iso["visible"])["L"] == 9 and kinds(iso["visible"]).get("E", 0) >= 1
    assert len([c for c in iso["hidden"] if c[0] == "L"]) >= 3
    w = 60 * math.sqrt(0.5) + 40 * math.sqrt(0.5)
    assert iso["bbox"][2] - iso["bbox"][0] == pytest.approx(w, abs=1e-6)


def test_tangent_edges_are_their_own_class_and_collinear_pieces_merge():
    import build123d as bd
    part = bd.fillet(bd.Box(60, 40, 20).edges().filter_by(bd.Axis.Z), 5).wrapped
    front = PJ.project([part], FRONT)
    # the flat top and the two fillet ends are one line; the fillet tangent edges are thin lines 5 mm in from the sides
    assert kinds(front["visible"]) == {"L": 4}
    assert sorted(round(c[1], 6) for c in front["tangent"]) == [-25, 25]
    top = PJ.project([part], TOP)
    assert kinds(top["visible"]) == {"L": 4, "A": 4} and top["hidden"] == []
    total = sum(c[5] - c[4] for c in top["visible"] if c[0] == "A")
    assert total == pytest.approx(360.0)


def test_line_precedence_removes_what_lies_under_a_visible_line():
    cover = PJ._Cover()
    cover.add(["L", 0, 0, 10, 0], "visible")
    cover.add(["L", 4, 0, 20, 0], "hidden")            # half under the visible one
    cover.add(["L", 10, 0, 0, 0], "hidden")            # entirely under it, drawn the other way round
    cover.add(["C", 5, 5, 2], "visible")
    cover.add(["A", 5, 5, 2, 10, 80], "hidden")
    out = cover.result(("visible", "hidden"))
    assert len(out["visible"]) == 2
    assert [[round(v, 6) for v in c[1:]] for c in out["hidden"]] == [[10, 0, 20, 0]]


def test_view_frames_fold_the_way_third_and_first_angle_say():
    f = M.orient_frame("front")
    for d, want in (((1, 0), "right"), ((-1, 0), "left"), ((0, 1), "top"), ((0, -1), "bottom")):
        got = M.fold_frame(f, d, third=True)
        for a, b in zip(got, M.orient_frame(want)):
            assert np.allclose(a, b), (d, want)
    # first angle: the view placed on the right is the one seen from the left
    got = M.fold_frame(f, (1, 0), third=False)
    for a, b in zip(got, M.orient_frame("left")):
        assert np.allclose(a, b)
    for name in ("iso", "dimetric", "trimetric"):
        x, y, z = M.orient_frame(name)
        assert np.allclose(np.cross(x, y), z) and abs(np.linalg.norm(z) - 1) < 1e-12 and y[2] > 0


def test_hatch_lines_cover_the_region():
    # a 20 x 10 rectangle with a 4 x 4 hole: line length x spacing approximates the area
    loops = [[0, 0, 20, 0, 20, 10, 0, 10], [8, 3, 12, 3, 12, 7, 8, 7]]
    lines = M.hatch_lines(loops, 0.05, 45.0)
    length = sum(math.hypot(ln[2] - ln[0], ln[3] - ln[1]) for ln in lines)
    assert length * 0.05 == pytest.approx(200 - 16, rel=2e-3)


def test_text_metrics_and_scales():
    assert P.text_width("0", 0.72) == pytest.approx(0.556)
    assert P.text_width("Ø10", 3.5) == pytest.approx((778 + 556 + 556) / 1000 * 3.5 / 0.72)
    assert M.parse_scale("1:2") == 0.5 and M.parse_scale("2:1") == 2 and M.parse_scale(0.25) == 0.25
    assert M.scale_text(0.5) == "1:2" and M.scale_text(2) == "2:1" and M.scale_text(1) == "1:1"
    with pytest.raises(M.DocError):
        M.parse_scale("big")


# =========================================================================== through the server
@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("ANVIL_RUNS", str(tmp_path / "runs"))
    from anvil import document, server
    monkeypatch.setattr(document, "DOCS_DIR", str(tmp_path / "docs"))
    monkeypatch.setattr(server, "DOCS_DIR", str(tmp_path / "docs"))
    from anvil.drawing import export as X
    monkeypatch.setattr(X, "DOCS_DIR", str(tmp_path / "docs"))
    server.SESSION = server.Session()
    with TestClient(server.app) as c:
        yield c
    server.SESSION = None


def op(c, op_name, /, **args):
    r = c.post("/api/op", json={"op": op_name, "args": args})
    assert r.status_code == 200, r.text
    return r.json()


def bad(c, op_name, /, **args):
    r = c.post("/api/op", json={"op": op_name, "args": args})
    assert r.status_code == 400, r.text
    return r.json()["detail"]


def live(c, **body):
    r = c.post("/api/drawing", json=body)
    assert r.status_code == 200, r.text
    return r.json()


def make_block(c, holes=((10, 5),), dia="10", x="60"):
    """A 60 x 40 x 20 block (z from 0 to 20) with through holes; returns the ids of the box and the first hole feature."""
    box = op(c, "add_feature", type="primitive", params={"shape": "box", "x": x, "y": "40", "z": "20", "op": "new"})["id"]
    ids = [op(c, "add_feature", type="primitive", params={"shape": "cylinder", "dia": dia, "height": "20", "px": str(px), "py": str(py), "op": "remove"})["id"]
           for px, py in holes]
    return box, (ids[0] if ids else None)


def drawing(c):
    r = op(c, "add_tab", type="drawing")
    assert r["state"]["drawing"]["views"] == [] and r["state"]["bodies"] == []
    return r["id"]


def dview(state, vid):
    return next(v for v in state["drawing"]["views"] if v["id"] == vid)


def ditem(state, iid):
    return next(i for i in state["drawing"]["items"] if i["id"] == iid)


def test_views_of_a_part_and_their_alignment(client):
    c = client
    make_block(c)
    drawing(c)
    r = op(c, "dwg_add_view", orient="front", at=[120, 150])
    v1 = r["id"]
    fv = dview(r["state"], v1)
    # the view is centred where it was dropped; 1:1 on an A3 sheet
    assert fv["scale"] == 1.0 and fv["bbox"] == pytest.approx([-30, 0, 30, 20])
    assert fv["box"] == pytest.approx([90, 140, 150, 160])
    g = live(c, action="geometry", view=v1)
    assert len(g["curves"]["visible"]) == 4 and "hidden" not in g["curves"]         # hidden lines are off until asked for
    top = op(c, "dwg_add_view", kind="projected", parent=v1, at=[125, 230])["id"]     # dropped above (a little off to the side)
    r = op(c, "dwg_add_view", kind="projected", parent=v1, at=[230, 155])
    right = r["id"]
    st = r["state"]
    tv, rv, fv = dview(st, top), dview(st, right), dview(st, v1)
    # third angle: above = the top view, to the right = the right view; each shares the parent's axis and scale
    assert tv["dir"] == [0, 1] and rv["dir"] == [1, 0]
    assert tv["pos"][0] == pytest.approx(fv["pos"][0]) and rv["pos"][1] == pytest.approx(fv["pos"][1])
    assert tv["bbox"] == pytest.approx([-30, -20, 30, 20]) and rv["bbox"] == pytest.approx([-20, 0, 20, 20])
    assert tv["scale"] == rv["scale"] == fv["scale"]
    assert (tv["box"][1] + tv["box"][3]) / 2 == pytest.approx(230) and (rv["box"][0] + rv["box"][2]) / 2 == pytest.approx(230)
    gt = live(c, action="geometry", view=top)
    assert sorted(k[0] for k in gt["curves"]["visible"]) == ["C", "L", "L", "L", "L"]
    assert next(k for k in gt["curves"]["visible"] if k[0] == "C")[1:] == pytest.approx([10, 5, 5])
    # moving the parent takes the projections along; a projection only slides along its own direction
    r = op(c, "dwg_update_view", id=v1, delta=[10, -5])
    assert dview(r["state"], v1)["pos"] == pytest.approx([fv["pos"][0] + 10, fv["pos"][1] - 5])
    assert dview(r["state"], top)["pos"] == pytest.approx([tv["pos"][0] + 10, tv["pos"][1] - 5])
    r = op(c, "dwg_update_view", id=right, delta=[7, 30])
    assert dview(r["state"], right)["pos"] == pytest.approx([rv["pos"][0] + 17, rv["pos"][1] - 5])
    # hidden lines on: the hole shows in the front view
    r = op(c, "dwg_update_view", id=v1, hidden=True)
    assert dview(r["state"], v1)["rev"] != fv["rev"]
    assert len(live(c, action="geometry", view=v1)["curves"]["hidden"]) == 2
    # first angle: the same view on the right now shows the part from the left (the hole is on the other side)
    op(c, "dwg_update_view", id=right, hidden=True)
    h3 = sorted(round(k[1], 6) for k in live(c, action="geometry", view=right)["curves"]["hidden"])
    op(c, "dwg_set_options", projection="first")
    h1 = sorted(round(k[1], 6) for k in live(c, action="geometry", view=right)["curves"]["hidden"])
    assert h3 == [0, 10] and h1 == [-10, 0]
    # a view scale of its own; the projections follow it
    r = op(c, "dwg_update_view", id=v1, scale="2:1")
    assert dview(r["state"], v1)["scale"] == 2 and dview(r["state"], top)["scale"] == 2 and dview(r["state"], v1)["scale_text"] == "2:1"
    assert bad(c, "dwg_update_view", id=v1, scale="huge").startswith("'huge' is not a scale")
    # undo takes one step back; deleting the parent deletes its projections
    r = op(c, "undo")
    assert dview(r["state"], v1)["scale"] == 1
    r = op(c, "dwg_delete", ids=[v1])
    assert r["state"]["drawing"]["views"] == []


def test_views_follow_the_model_and_say_when_it_is_gone(client):
    c = client
    box, hole = make_block(c)
    dw = drawing(c)
    v1 = op(c, "dwg_add_view", orient="top")["id"]
    st = op(c, "dwg_add_view", orient="iso")["state"]
    rev0 = dview(st, v1)["rev"]
    # nothing changed: the same revision (the projection is cached, the client does not fetch again)
    assert dview(c.get("/api/state").json(), v1)["rev"] == rev0
    op(c, "activate_tab", id="ps1")
    op(c, "update_feature", id=box, params={"x": "90"})
    st = op(c, "activate_tab", id=dw)["state"]
    assert dview(st, v1)["rev"] != rev0 and dview(st, v1)["bbox"] == pytest.approx([-45, -20, 45, 20])
    # the part is deleted: the view says so and draws nothing
    op(c, "activate_tab", id="ps1")
    op(c, "delete_feature", id=hole)
    op(c, "delete_feature", id=box)
    st = op(c, "activate_tab", id=dw)["state"]
    v = dview(st, v1)
    assert v["status"] == "missing" and "no parts" in v["message"]
    assert any(p["k"] == "text" and "no parts" in p["s"] for p in v["deco"])
    # and comes back with undo
    op(c, "undo")
    st = op(c, "undo")["state"]
    assert dview(st, v1)["status"] == "ok"
    # a view of one named part whose Part Studio tab is deleted
    ps2 = op(c, "add_tab", type="partstudio")["id"]
    b2 = op(c, "add_feature", type="primitive", params={"shape": "box", "x": "10", "y": "10", "z": "10", "op": "new"})["id"]
    op(c, "activate_tab", id=dw)
    v3 = op(c, "dwg_add_view", source={"tab": ps2, "bodies": [b2]}, orient="front", at=[300, 200])["id"]
    assert dview(c.get("/api/state").json(), v3)["bbox"] == pytest.approx([-5, 0, 5, 10])
    st = op(c, "delete_tab", id=ps2)["state"]
    st = op(c, "activate_tab", id=dw)["state"]
    assert dview(st, v3)["status"] == "missing" and "deleted" in dview(st, v3)["message"]
    assert bad(c, "dwg_add_view", source={"tab": "nope"}, orient="front")


def test_a_dimension_measures_the_model_and_follows_it(client):
    c = client
    box, hole = make_block(c)
    dw = drawing(c)
    v1 = op(c, "dwg_add_view", orient="front", at=[120, 150])["id"]
    top = op(c, "dwg_add_view", kind="projected", parent=v1, dir=[0, 1])["id"]
    # width between the two bottom corners of the front view
    r = op(c, "dwg_add_item", item={"type": "dim", "view": v1, "picks": [{"near": [-30, 0]}, {"near": [30, 0]}], "pos": [0, -12]})
    width = r["id"]
    assert r["value"] == pytest.approx(60) and r["text"] == "60"
    it = ditem(r["state"], width)
    assert it["kind"] == "linear" and it["mode"] == "h" and it["status"] == "ok"
    # the dimension line is 60 mm long on a 1:1 sheet and sits 12 mm under the part
    lines = [p["p"] for p in it["prims"] if p["k"] == "line"]
    dim_line = max(lines, key=lambda q: abs(q[2] - q[0]))
    assert abs(dim_line[2] - dim_line[0]) == pytest.approx(60) and dim_line[1] == pytest.approx(150 - 10 - 12)
    assert any(p["k"] == "text" and p["s"] == "60" for p in it["prims"]) and sum(p["k"] == "fill" for p in it["prims"]) == 2
    # height (vertical), a diameter, the hole position from an edge (point to line), an edge length
    r = op(c, "dwg_add_item", item={"type": "dim", "view": v1, "picks": [{"near": [30, 0]}, {"near": [30, 20]}], "pos": [42, 10]})
    assert r["value"] == pytest.approx(20) and ditem(r["state"], r["id"])["mode"] == "v"
    r = op(c, "dwg_add_item", item={"type": "dim", "view": top, "picks": [{"near": [15, 5], "at": "circle"}], "pos": [30, 30]})
    dia = r["id"]
    assert r["value"] == pytest.approx(10) and r["text"] == "Ø10" and ditem(r["state"], dia)["kind"] == "diameter"
    r = op(c, "dwg_add_item", item={"type": "dim", "view": top, "picks": [{"near": [10, 5], "at": "center"}, {"near": [-30, 0], "at": "line"}], "pos": [-10, 28]})
    offset = r["id"]
    assert ditem(r["state"], offset)["kind"] == "pline" and r["value"] == pytest.approx(40)
    r = op(c, "dwg_add_item", item={"type": "dim", "view": top, "picks": [{"near": [30, 0], "at": "line"}], "pos": [40, 0]})
    assert r["value"] == pytest.approx(40)
    # the model changes: 60 -> 85 wide, hole Ø10 -> Ø12.5
    op(c, "activate_tab", id="ps1")
    op(c, "update_feature", id=box, params={"x": "85"})
    op(c, "update_feature", id=hole, params={"dia": "12.5"})
    st = op(c, "activate_tab", id=dw)["state"]
    assert ditem(st, width)["value"] == pytest.approx(85) and ditem(st, width)["shown"] == "85"
    assert ditem(st, dia)["value"] == pytest.approx(12.5) and ditem(st, dia)["shown"] == "Ø12.5"
    assert ditem(st, offset)["value"] == pytest.approx(52.5)
    lines = [p["p"] for p in ditem(st, width)["prims"] if p["k"] == "line"]
    assert max(abs(q[2] - q[0]) for q in lines) == pytest.approx(85)
    # a view at 1:2 still shows the true size
    op(c, "dwg_update_sheet", scale="1:2")
    st = c.get("/api/state").json()
    assert ditem(st, width)["value"] == pytest.approx(85)
    lines = [p["p"] for p in ditem(st, width)["prims"] if p["k"] == "line"]
    assert max(abs(q[2] - q[0]) for q in lines) == pytest.approx(42.5)
    # dragging the text (a new position on the sheet) keeps the value
    r = op(c, "dwg_update_item", id=width, at=[100, 100])
    assert r["value"] == pytest.approx(85) and ditem(r["state"], width)["grip"] == pytest.approx([100, 100])
    # the hole is deleted: its dimensions are flagged, the others are untouched
    op(c, "activate_tab", id="ps1")
    op(c, "delete_feature", id=hole)
    st = op(c, "activate_tab", id=dw)["state"]
    assert ditem(st, dia)["status"] in ("error", "lost") and ditem(st, width)["status"] == "ok"


def test_dimension_text_precision_tolerance_units(client):
    c = client
    make_block(c, x="60.125")
    drawing(c)
    v1 = op(c, "dwg_add_view", orient="front")["id"]
    r = op(c, "dwg_add_item", item={"type": "dim", "view": v1, "picks": [{"near": [-30, 0]}, {"near": [30, 0]}], "pos": [0, -12]})
    d = r["id"]
    assert r["text"] in ("60.12", "60.13")                                   # two decimals by default in mm
    assert op(c, "dwg_update_item", id=d, precision=3)["text"] == "60.125"
    assert op(c, "dwg_update_item", id=d, precision=0)["text"] == "60"
    assert op(c, "dwg_update_item", id=d, precision=1, tol={"type": "sym", "plus": 0.1})["text"] == "60.1 ±0.1"
    r = op(c, "dwg_update_item", id=d, precision=3, tol={"type": "lim", "plus": 0.1, "minus": 0.05})
    assert r["text"] == "60.225/60.075"
    r = op(c, "dwg_update_item", id=d, tol={"type": "dev", "plus": 0.2, "minus": 0.1})
    texts = [p["s"] for p in ditem(r["state"], d)["prims"] if p["k"] == "text"]
    assert texts == ["60.125", "+0.2", "-0.1"]
    r = op(c, "dwg_update_item", id=d, tol=None, text="2x <> TYP", precision=1)
    assert r["text"] == "2x 60.1 TYP"
    r = op(c, "dwg_update_item", id=d, text="")
    assert r["text"] == "60.1"
    # document units: inches keep their trailing zeros
    op(c, "set_units", units="in")
    st = op(c, "dwg_update_item", id=d, precision=None)["state"]
    assert ditem(st, d)["shown"] == f"{60.125 / 25.4:.3f}"
    assert ditem(st, d)["value"] == pytest.approx(60.125)                    # the value itself stays in millimetres


def test_angle_radius_and_aligned_dimensions(client):
    c = client
    # a wedge: a 40 x 30 right triangle extruded 10 (sketch on the Front plane would do; a Code feature keeps it short)
    op(c, "add_feature", type="code", params={"code": "import build123d as bd\nresult = bd.extrude(bd.Polygon((0, 0), (40, 0), (0, 30), align=None), 10)"})
    st = c.get("/api/state").json()
    if not st["bodies"]:
        pytest.skip("the Code feature is not available here")
    drawing(c)
    v1 = op(c, "dwg_add_view", orient="top")["id"]
    r = op(c, "dwg_add_item", item={"type": "dim", "view": v1, "picks": [{"near": [20, 0], "at": "line"}, {"near": [20, 15], "at": "line"}], "pos": [30, 4]})
    assert ditem(r["state"], r["id"])["kind"] == "angle"
    assert r["value"] == pytest.approx(math.degrees(math.atan2(30, 40))) and r["text"] == "36.9°"
    # the same two edges measured on the other side of the vertex: the supplement
    r = op(c, "dwg_add_item", item={"type": "dim", "view": v1, "picks": [{"near": [20, 0], "at": "line"}, {"near": [20, 15], "at": "line"}], "pos": [50, 6]})
    assert r["value"] == pytest.approx(180 - math.degrees(math.atan2(30, 40)))
    # the hypotenuse: aligned = 50, horizontal = 40, vertical = 30
    r = op(c, "dwg_add_item", item={"type": "dim", "view": v1, "picks": [{"near": [40, 0]}, {"near": [0, 30]}], "pos": [30, 25]})
    d = r["id"]
    assert ditem(r["state"], d)["mode"] == "a" and r["value"] == pytest.approx(50)
    assert op(c, "dwg_update_item", id=d, mode="h")["value"] == pytest.approx(40)
    assert op(c, "dwg_update_item", id=d, mode="v")["value"] == pytest.approx(30)
    assert "parallel" in bad(c, "dwg_add_item", item={"type": "dim", "kind": "angle", "view": v1, "picks": [{"near": [20, 0], "at": "line"}, {"near": [20, 0], "at": "line"}]})


def test_hole_callouts_count_equal_holes(client):
    c = client
    make_block(c, holes=((-20, -10), (20, -10), (-20, 10), (20, 10)), dia="4.5")
    # one blind hole Ø6 x 8 deep from the top, in the middle
    op(c, "add_feature", type="primitive", params={"shape": "cylinder", "dia": "6", "height": "8", "pz": "12", "op": "remove"})
    drawing(c)
    v1 = op(c, "dwg_add_view", orient="top")["id"]
    r = op(c, "dwg_add_item", item={"type": "callout", "view": v1, "picks": [{"near": [22.25, 10], "at": "circle"}], "pos": [40, 30]})
    assert r["text"] == "4x Ø4.5 THRU"
    it = ditem(r["state"], r["id"])
    assert any(p["k"] == "text" and p["s"] == "4x Ø4.5 THRU" for p in it["prims"]) and any(p["k"] == "fill" for p in it["prims"])
    r = op(c, "dwg_add_item", item={"type": "callout", "view": v1, "picks": [{"near": [3, 0], "at": "circle"}], "pos": [10, -30]})
    assert r["text"] == "Ø6 x 8 DEEP"
    holes = live(c, action="holes", view=v1)["holes"]
    assert sorted(h["tag"] for h in holes) == ["A1", "A2", "A3", "A4", "B1"]
    # centre marks for every hole, once
    r = op(c, "dwg_auto_centers", view=v1)
    assert len(r["ids"]) == 5 and op(c, "dwg_auto_centers", view=v1)["ids"] == []
    # a hole table lists them with their positions from the view origin
    r = op(c, "dwg_add_item", item={"type": "holetable", "view": v1})
    t = ditem(r["state"], r["id"])
    assert len(t["prims"]) > 20
    cells = [p["s"] for p in t["prims"] if p["k"] == "text"]
    assert "A1" in cells and "Ø4.5 THRU" in cells and "-20" in cells and "Ø6 x 8 DEEP" in cells


def test_counterbored_hole_callout(client):
    c = client
    op(c, "add_feature", type="primitive", params={"shape": "box", "x": "40", "y": "40", "z": "12", "op": "new"})
    op(c, "add_feature", type="primitive", params={"shape": "cylinder", "dia": "5.5", "height": "12", "op": "remove"})
    op(c, "add_feature", type="primitive", params={"shape": "cylinder", "dia": "10", "height": "5", "pz": "7", "op": "remove"})
    drawing(c)
    v1 = op(c, "dwg_add_view", orient="top")["id"]
    r = op(c, "dwg_add_item", item={"type": "callout", "view": v1, "picks": [{"near": [5, 0], "at": "circle"}]})
    assert r["text"] == "Ø5.5 THRU\nCBORE Ø10 x 5 DEEP"


def test_section_view_hatch_area_and_cut_geometry(client):
    c = client
    make_block(c)                                        # hole Ø10 at (10, 5), block 60 x 40 x 20
    dw = drawing(c)
    top = op(c, "dwg_add_view", orient="top", at=[120, 200])["id"]
    # a horizontal cutting line through the hole axis, the section placed below (third angle: seen from the front)
    r = op(c, "dwg_add_view", kind="section", parent=top, line={"a": [-36, 5], "b": [36, 5]}, at=[120, 120])
    sec = r["id"]
    sv = dview(r["state"], sec)
    assert sv["name"] == "Section A-A" and sv["status"] == "ok" and sv["dir"] == pytest.approx([0, -1])
    assert sv["bbox"] == pytest.approx([-30, 0, 30, 20]) and sv["pos"][0] == pytest.approx(dview(r["state"], top)["pos"][0])
    from anvil import server
    s = server.SESSION
    tab = s.doc.tab(dw)
    sheet = tab["sheets"][0]
    g = M.view_geometry(s, tab, sheet, sheet["views"][1])
    # cut area: the 60 x 20 cross-section minus the 10 x 20 hole
    assert sum(h["area"] for h in g["hatch"]) == pytest.approx(60 * 20 - 10 * 20, rel=1e-9)
    geo = live(c, action="geometry", view=sec)
    spacing_len = sum(math.hypot(ln[2] - ln[0], ln[3] - ln[1]) for ln in geo["hatch"])
    assert spacing_len * 2.4 == pytest.approx(1000, rel=0.03)                 # hatch lines 2.4 mm apart fill the cut faces
    assert all(not (5 < (ln[0] + ln[2]) / 2 < 15) for ln in geo["hatch"])      # and stay out of the hole
    # the hole walls are visible lines in the section now
    xs = sorted(round(k[1], 6) for k in geo["curves"]["visible"] if k[0] == "L" and abs(k[1] - k[3]) < 1e-9)
    assert 5 in xs and 15 in xs
    # the cutting line with its letters is drawn on the parent
    marks = sv["marks"]
    assert sum(p["k"] == "text" and p["s"] == "A" for p in marks) == 2 and sum(p["k"] == "fill" for p in marks) == 2
    # a dimension on the cut: hole wall to hole wall, anchored to the model edges the cut crosses
    r = op(c, "dwg_add_item", item={"type": "dim", "view": sec, "picks": [{"near": [5, 20]}, {"near": [15, 20]}], "pos": [10, 28]})
    d = r["id"]
    assert r["value"] == pytest.approx(10)
    it = next(i for i in sheet["items"] if i["id"] == d)
    assert it["a"]["at"] == "cut" and it["b"]["at"] == "cut"
    hole = s.doc.studio_data("ps1")["features"][1]["id"]
    op(c, "activate_tab", id="ps1")
    op(c, "update_feature", id=hole, params={"dia": "16"})
    st = op(c, "activate_tab", id=dw)["state"]
    assert ditem(st, d)["value"] == pytest.approx(16)
    g = M.view_geometry(s, tab, sheet, sheet["views"][1])
    assert sum(h["area"] for h in g["hatch"]) == pytest.approx(60 * 20 - 16 * 20, rel=1e-9)
    # flipping the section puts it on the other side of the line, seen from the back: folded the other way (z points down)
    r = op(c, "dwg_update_view", id=sec, flip=True)
    sv = dview(r["state"], sec)
    assert sv["dir"] == pytest.approx([0, 1]) and sv["bbox"] == pytest.approx([-30, -20, 30, 0])
    assert sv["pos"][1] > dview(r["state"], top)["pos"][1]
    assert ditem(r["state"], d)["value"] == pytest.approx(16)
    # a second section gets the next letter
    r = op(c, "dwg_add_view", kind="section", parent=top, axis="v")
    assert dview(r["state"], r["id"])["name"] == "Section B-B"


def test_detail_view(client):
    c = client
    make_block(c)
    drawing(c)
    top = op(c, "dwg_add_view", orient="top", at=[120, 200])["id"]
    r = op(c, "dwg_add_view", kind="detail", parent=top, circle={"c": [10, 5], "r": 8}, at=[250, 200])
    det = r["id"]
    v = dview(r["state"], det)
    assert v["scale"] == 2.0 and v["name"] == "Detail A" and v["bbox"] == pytest.approx([2, -3, 18, 13])
    assert (v["box"][0] + v["box"][2]) / 2 == pytest.approx(250) and v["box"][2] - v["box"][0] == pytest.approx(32)
    geo = live(c, action="geometry", view=det)
    assert geo["clip"] == pytest.approx([10, 5, 8])
    # the hole is whole inside the circle, the block outline is outside
    assert [k[0] for k in geo["curves"]["visible"]] == ["C"]
    assert any(p["k"] == "text" and p["s"] == "DETAIL A" for p in v["deco"]) and any(p["k"] == "text" and p["s"] == "SCALE 2:1" for p in v["deco"])
    assert any(p["k"] == "circle" for p in v["marks"])
    # a dimension in the detail still reads the true size
    r = op(c, "dwg_add_item", item={"type": "dim", "view": det, "picks": [{"near": [15, 5], "at": "circle"}]})
    assert r["value"] == pytest.approx(10)
    r = op(c, "dwg_update_view", id=det, scale="4:1")
    assert dview(r["state"], det)["scale"] == 4
    # a larger circle cuts the outline: clipped pieces stay inside
    op(c, "dwg_update_view", id=det, circle={"c": [20, 10], "r": 15})
    geo = live(c, action="geometry", view=det)
    for k in geo["curves"]["visible"]:
        pts = PJ.curve_points(k, 24)
        assert all(math.hypot(pts[i] - 20, pts[i + 1] - 10) <= 15 + 1e-6 for i in range(0, len(pts), 2))
    assert sum(k[0] == "L" for k in geo["curves"]["visible"]) == 2


def test_sheets_title_block_and_notes(client):
    c = client
    make_block(c)
    op(c, "rename", name="Test block")
    drawing(c)
    st = c.get("/api/state").json()
    d = st["drawing"]
    assert (d["w"], d["h"]) == (420, 297) and d["sheets"][0]["size"] == "A3" and d["projection"] == "third"
    assert d["props"]["title"]["value"] == "Test block" and d["props"]["scale"]["value"] == "1:1" and d["props"]["units"]["value"] == "mm"
    texts = [p["s"] for p in d["frame"] if p["k"] == "text"]
    assert "Test block" in texts and "A3" in texts and "1 / 1" in texts and "DRAWING NUMBER" in texts
    # zones: numbers along the top, letters down the side
    assert {"1", "8", "A", "F"} <= set(texts)
    r = op(c, "dwg_set_props", props={"number": "AP-1001", "revision": "C", "material": "6061-T6", "drawn_by": "KR"})
    d = r["state"]["drawing"]
    texts = [p["s"] for p in d["frame"] if p["k"] == "text"]
    assert {"AP-1001", "C", "6061-T6", "KR"} <= set(texts) and d["props"]["number"]["set"] and not d["props"]["title"]["set"]
    assert "unknown title block field" in bad(c, "dwg_set_props", props={"colour": "red"})
    # the material and mass come from the part when it has a material
    body = st["tabs"] and op(c, "activate_tab", id="ps1")["state"]["bodies"][0]["id"]
    op(c, "set_body", id=body, material="PETG")
    op(c, "activate_tab", id=d["id"])
    op(c, "dwg_set_props", props={"material": ""})
    op(c, "dwg_add_view", orient="front")
    d = c.get("/api/state").json()["drawing"]
    assert d["props"]["material"]["value"] and d["props"]["mass"]["value"].endswith(" g")
    vol = 60 * 40 * 20 - math.pi * 25 * 20
    grams = float(d["props"]["mass"]["value"].split()[0])
    assert 1.0 < grams / (vol * 1e-3) < 1.5                                    # PETG is about 1.27 g/cm3
    # sizes and orientation
    r = op(c, "dwg_update_sheet", size="A4", orientation="portrait")
    d = r["state"]["drawing"]
    assert (d["w"], d["h"]) == (210, 297) and d["title_rect"][2] - d["title_rect"][0] == pytest.approx(180)
    r = op(c, "dwg_update_sheet", size="ANSI D")
    assert (r["state"]["drawing"]["w"], r["state"]["drawing"]["h"]) == (558.8, 863.6)
    r = op(c, "dwg_update_sheet", size="custom", w=500, h=300, orientation="landscape")
    assert (r["state"]["drawing"]["w"], r["state"]["drawing"]["h"]) == (500, 300)
    assert "unknown sheet size" in bad(c, "dwg_update_sheet", size="B7")
    # several sheets
    r = op(c, "dwg_add_sheet", size="A2")
    s2 = r["id"]
    d = r["state"]["drawing"]
    assert d["sheet"] == s2 and [s["name"] for s in d["sheets"]] == ["Sheet 1", "Sheet 2"] and d["views"] == [] and (d["w"], d["h"]) == (594, 420)
    assert "2 / 2" in [p["s"] for p in d["frame"] if p["k"] == "text"]
    # a plain note on the sheet and a note with a leader on a view
    v = op(c, "dwg_add_view", orient="top")["id"]
    r = op(c, "dwg_add_item", item={"type": "note", "text": "BREAK ALL EDGES\n0.5 MAX", "at": [40, 60]})
    n = ditem(r["state"], r["id"])
    assert [p["s"] for p in n["prims"]] == ["BREAK ALL EDGES", "0.5 MAX"]
    r = op(c, "dwg_add_item", item={"type": "note", "view": v, "text": "DATUM CORNER", "picks": [{"near": [-30, -20]}]})
    n = ditem(r["state"], r["id"])
    assert any(p["k"] == "fill" for p in n["prims"]) and any(p.get("s") == "DATUM CORNER" for p in n["prims"])
    r = op(c, "dwg_set_sheet", id="s1")
    assert r["state"]["drawing"]["sheet"] == "s1" and len(r["state"]["drawing"]["views"]) == 1
    r = op(c, "dwg_delete_sheet", id=s2)
    assert len(r["state"]["drawing"]["sheets"]) == 1
    assert "at least one sheet" in bad(c, "dwg_delete_sheet", id="s1")
    # the first view of a big part picks a sheet scale that fits
    op(c, "activate_tab", id="ps1")
    op(c, "add_feature", type="primitive", params={"shape": "box", "x": "900", "y": "400", "z": "50", "op": "new"})
    r = op(c, "add_tab", type="drawing")
    r = op(c, "dwg_add_view", orient="top")
    assert r["state"]["drawing"]["scale"] == "1:10"
    b = dview(r["state"], r["id"])["box"]
    assert b[2] - b[0] == pytest.approx(90)


def pdf_streams(data: bytes):
    return [zlib.decompress(m.group(1)) for m in re.finditer(rb"stream\n(.*?)\nendstream", data, re.S)]


def test_pdf_svg_dxf_output(client, tmp_path):
    c = client
    make_block(c)
    dw = drawing(c)
    v1 = op(c, "dwg_add_view", orient="top", at=[150, 180], hidden=True)["id"]
    op(c, "dwg_add_view", kind="projected", parent=v1, dir=[0, -1], hidden=True)
    op(c, "dwg_add_view", kind="section", parent=v1, axis="v", through=[10, 5])
    op(c, "dwg_add_item", item={"type": "dim", "view": v1, "picks": [{"near": [-30, 20]}, {"near": [30, 20]}], "pos": [0, 32]})
    op(c, "dwg_add_item", item={"type": "dim", "view": v1, "picks": [{"near": [15, 5], "at": "circle"}], "pos": [28, 26]})
    op(c, "dwg_auto_centers", view=v1)
    op(c, "dwg_update_sheet", scale="1:2")
    # ---- PDF: one A3 page, vector, the visible lines at 0.35 mm, text as text
    path = live(c, action="export", format="pdf", path=str(tmp_path / "block.pdf"))["path"]
    data = open(path, "rb").read()
    assert data.startswith(b"%PDF-1.4") and data.rstrip().endswith(b"%%EOF") and len(data) > 1500
    box = re.search(rb"/MediaBox \[0 0 ([\d.]+) ([\d.]+)\]", data)
    assert float(box.group(1)) == pytest.approx(420 / 25.4 * 72, abs=0.01) and float(box.group(2)) == pytest.approx(297 / 25.4 * 72, abs=0.01)
    stream = pdf_streams(data)[0].decode("latin-1")
    assert stream.startswith("2.8346 0 0 2.8346 0 0 cm")                     # the page is drawn in millimetres
    assert "0.35 w" in stream and "0.18 w [2.4 1.2] 0 d" in stream            # visible and hidden line weights
    assert "(60) Tj" in stream and "(\xd810) Tj" in stream and "(SECTION A-A) Tj" in stream
    # the 60 mm top edge is drawn 30 mm long at 1:2:  "x y m x y l"
    segs = [tuple(float(v) for v in m.groups()) for m in re.finditer(r"([\d.-]+) ([\d.-]+) m ([\d.-]+) ([\d.-]+) l", stream)]
    assert any(abs(abs(x2 - x1) - 30) < 1e-3 and abs(y2 - y1) < 1e-6 for x1, y1, x2, y2 in segs)
    xref = int(re.search(rb"startxref\n(\d+)", data).group(1))
    assert data[xref:xref + 4] == b"xref"
    # every sheet is a page
    op(c, "dwg_add_sheet")
    data2 = open(live(c, action="export", format="pdf", path=str(tmp_path / "two.pdf"))["path"], "rb").read()
    assert b"/Count 2" in data2
    op(c, "dwg_set_sheet", id="s1")
    # ---- SVG: sheet size in millimetres, layers as classes
    svg = open(live(c, action="export", format="svg", sheet="s1", path=str(tmp_path / "block.svg"))["path"], encoding="utf-8").read()
    assert svg.startswith('<svg xmlns="http://www.w3.org/2000/svg" width="420mm" height="297mm" viewBox="0 0 420 297">')
    assert 'class="visible"' in svg and 'class="hidden"' in svg and 'stroke-dasharray="2.4 1.2"' in svg and ">Ø10</text>" in svg
    assert live(c, action="svg", sheet="s1")["svg"].count("<path") >= 5
    # ---- DXF: true size (the 1:2 sheet is scaled back up), layers, dimension text
    import ezdxf
    path = live(c, action="export", format="dxf", sheet="s1", path=str(tmp_path / "block.dxf"))["path"]
    doc = ezdxf.readfile(path)
    msp = doc.modelspace()
    layers = {e.dxf.layer for e in msp}
    assert {"VISIBLE", "HIDDEN", "DIMENSIONS", "CENTER", "HATCH", "SECTION", "BORDER", "TEXT"} <= layers
    lens = sorted(round(math.dist(tuple(e.dxf.start)[:2], tuple(e.dxf.end)[:2]), 6) for e in msp.query('LINE[layer=="VISIBLE"]'))
    assert lens.count(60.0) >= 3 and lens.count(40.0) >= 2 and lens.count(20.0) >= 2
    circ = msp.query('CIRCLE[layer=="VISIBLE"]')
    assert len(circ) == 1 and circ[0].dxf.radius == pytest.approx(5.0)
    assert doc.layers.get("HIDDEN").dxf.lineweight == 18 and len(msp.query('LINE[layer=="HIDDEN"]')) >= 2
    assert msp.query('LINE[layer=="HIDDEN"]')[0].dxf.linetype == "ANVIL_HIDDEN"
    texts = {e.dxf.text for e in msp.query("TEXT")}
    assert {"60", "Ø10", "SECTION A-A"} <= texts
    assert doc.units == 4
    # paper scale on request: the same edge is 30 long
    path = live(c, action="export", format="dxf", sheet="s1", scale="paper", path=str(tmp_path / "paper.dxf"))["path"]
    lens = sorted(round(math.dist(tuple(e.dxf.start)[:2], tuple(e.dxf.end)[:2]), 6) for e in ezdxf.readfile(path).modelspace().query('LINE[layer=="VISIBLE"]'))
    assert lens.count(30.0) >= 3
    # a default path lands in the exports folder; the file can be downloaded
    p = live(c, action="export", format="pdf")["path"]
    assert p.endswith(".pdf") and os.path.dirname(p).endswith("exports") and os.path.getsize(p) > 1000
    r = c.post("/api/drawing", json={"action": "export", "format": "svg", "download": True})
    assert r.status_code == 200 and r.content.startswith(b"<svg")
    assert c.post("/api/drawing", json={"action": "export", "format": "png"}).status_code == 400


def test_writers_on_their_own():
    prims = [P.line(10, 10, 110, 10, "visible"), P.circle(60, 60, 20, "visible"), P.arc(60, 60, 30, 0, 90, "hidden"),
             {"k": "ellipse", "p": [100, 100, 20, 10, 30, 0, 360], "l": "visible"}, P.text(60, 100, "Ø20 ±0.1 (A)", 3.5, "m"), P.arrow((10, 10), (1, 0))]
    data = to_pdf([(prims, 210, 297), (prims, 297, 210)])
    assert data.count(b"/Type /Page ") == 2 and b"/BaseFont /Helvetica" in data
    s = pdf_streams(data)[0].decode("latin-1")
    assert "10 10 m 110 10 l" in s and s.count(" c\n") >= 4 + 1 + 4 and "(\xd820 \xb10.1 \\(A\\)) Tj" in s and "\nf\n" in s
    svg = to_svg(prims, 210, 297)
    assert 'width="210mm"' in svg and "M10 287L110 287" in svg and "Ø20 ±0.1 (A)" in svg


def test_assembly_view_parts_list_and_balloons(client):
    c = client
    b1 = op(c, "add_feature", type="primitive", params={"shape": "box", "x": "40", "y": "30", "z": "10", "op": "new"})["id"]
    b2 = op(c, "add_feature", type="primitive", params={"shape": "cylinder", "dia": "8", "height": "25", "px": "60", "op": "new"})["id"]
    st = c.get("/api/state").json()
    ids = [b["id"] for b in st["bodies"]]
    op(c, "set_body", id=ids[0], name="Plate", material="PETG")
    op(c, "set_body", id=ids[1], name="Pin")
    asm = op(c, "add_tab", type="assembly")["id"]
    op(c, "asm_insert", parts=[{"tab": "ps1", "body": ids[0]}], fixed=True)
    op(c, "asm_insert", parts=[{"tab": "ps1", "body": ids[1]}], at=[0, 0, 22])
    op(c, "asm_insert", parts=[{"tab": "ps1", "body": ids[1]}], at=[10, 10, 22])
    drawing(c)
    r = op(c, "dwg_add_view", assembly=asm, orient="front", at=[150, 180])
    v = r["id"]
    vv = dview(r["state"], v)
    assert vv["status"] == "ok" and vv["bbox"][2] - vv["bbox"][0] == pytest.approx(40)
    r = op(c, "dwg_add_item", item={"type": "bom", "view": v, "pos": [250, 250]})
    bom = ditem(r["state"], r["id"])
    cells = [p["s"] for p in bom["prims"] if p["k"] == "text"]
    assert cells[:4] == ["ITEM", "PART NAME", "QTY", "MATERIAL"]
    assert cells[4:8] == ["1", "Plate", "1", cells[7]] and cells[7] and cells[8:11] == ["2", "Pin", "2"]
    assert len(r["balloons"]) == 2
    balloons = [i for i in r["state"]["drawing"]["items"] if i["type"] == "balloon"]
    assert sorted(b["shown"] for b in balloons) == ["1", "2"]
    assert all(any(p["k"] == "circle" and p["p"][2] == 4.0 for p in b["prims"]) for b in balloons)
    # the assembly changes: one pin fewer
    op(c, "activate_tab", id=asm)
    inst = c.get("/api/state").json()["assembly"]["instances"]
    op(c, "asm_delete", ids=[inst[-1]["id"]])
    st = op(c, "activate_tab", id=r["state"]["drawing"]["id"])["state"]
    cells = [p["s"] for p in ditem(st, bom["id"])["prims"] if p["k"] == "text"]
    assert cells[8:11] == ["2", "Pin", "1"]
    # deleting the table takes its balloons with it
    st = op(c, "dwg_delete", ids=[bom["id"]])["state"]
    assert st["drawing"]["items"] == []
    # the assembly is deleted: the view says so
    op(c, "delete_tab", id=asm)
    st = op(c, "activate_tab", id=st["drawing"]["id"])["state"]
    assert dview(st, v)["status"] == "missing" and "assembly" in dview(st, v)["message"]


def test_view_of_one_configuration(client):
    c = client
    from anvil import server
    if not hasattr(server.SESSION.doc, "configs"):
        pytest.skip("this build has no configurations")
    op(c, "set_variable", name="w", expr="60 mm")
    op(c, "add_feature", type="primitive", params={"shape": "box", "x": "#w", "y": "40", "z": "20", "op": "new"})
    op(c, "config_add_col", kind="variable", name="w")
    op(c, "config_add", name="Long")
    cfg = server.SESSION.doc.configs()
    long_id = cfg["rows"][-1]["id"]
    op(c, "config_activate", id=long_id)
    op(c, "set_variable", name="w", expr="100 mm")
    op(c, "config_activate", id=cfg["rows"][0]["id"])
    drawing(c)
    src = live(c, action="sources")
    assert len(src["studios"][0]["configs"]) >= 2
    follow = op(c, "dwg_add_view", orient="top", at=[100, 200])["id"]
    r = op(c, "dwg_add_view", orient="top", at=[250, 200], config=long_id)
    fixed = r["id"]
    assert dview(r["state"], follow)["bbox"][2] == pytest.approx(30) and dview(r["state"], fixed)["bbox"][2] == pytest.approx(50)
    # the title block names the configuration of the first view
    assert r["state"]["drawing"]["props"]["config"]["value"] == cfg["rows"][0]["name"]
    r = op(c, "dwg_update_view", id=follow, config=long_id)
    assert dview(r["state"], follow)["bbox"][2] == pytest.approx(50)
    assert r["state"]["drawing"]["props"]["config"]["value"] == server.SESSION.doc.configs()["rows"][-1]["name"]


def test_drawing_tab_survives_save_and_duplicate(client, tmp_path):
    c = client
    make_block(c)
    dw = drawing(c)
    v1 = op(c, "dwg_add_view", orient="front")["id"]
    d = op(c, "dwg_add_item", item={"type": "dim", "view": v1, "picks": [{"near": [-30, 0]}, {"near": [30, 0]}]})["id"]
    path = str(tmp_path / "saved.anvil")
    r = c.post("/api/file", json={"action": "save_as", "path": path})
    assert r.status_code == 200, r.text
    c.post("/api/file", json={"action": "new", "name": "other", "save": False})
    r = c.post("/api/file", json={"action": "open", "path": path})
    assert r.status_code == 200, r.text
    st = op(c, "activate_tab", id=dw)["state"]
    assert ditem(st, d)["value"] == pytest.approx(60) and dview(st, v1)["status"] == "ok"
    r = op(c, "duplicate_tab", id=dw)
    assert r["state"]["drawing"]["id"] != dw and len(r["state"]["drawing"]["views"]) == 1 and r["state"]["drawing"]["items"][0]["value"] == pytest.approx(60)


def test_countersunk_hole_callout(client):
    c = client
    op(c, "add_feature", type="primitive", params={"shape": "box", "x": "40", "y": "40", "z": "12", "op": "new"})
    op(c, "add_feature", type="primitive", params={"shape": "cylinder", "dia": "5", "height": "12", "op": "remove"})
    # a 90 degree countersink Ø10 at the top: a cone from Ø5 (2.5 below the top) to Ø10 at the top
    op(c, "add_feature", type="primitive", params={"shape": "cone", "dia": "5", "dia2": "10", "height": "2.5", "pz": "9.5", "op": "remove"})
    drawing(c)
    v1 = op(c, "dwg_add_view", orient="top")["id"]
    r = op(c, "dwg_add_item", item={"type": "callout", "view": v1, "picks": [{"near": [5, 0], "at": "circle"}]})
    assert r["text"] == "Ø5 THRU\nCSK Ø10 x 90°"
