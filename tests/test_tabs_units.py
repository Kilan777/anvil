"""Tabs (several Part Studios / Assemblies per document), document units, Derive, and the documents folder API."""
import json
import os

import pytest

from anvil import feature, units as U
from anvil.document import Document, DocError
from anvil.engine import Engine
from anvil.kernel import volume

feature.load_builtin()


def _box(d, x="10", y="20", z="30"):
    return d.add_feature("primitive", {"shape": "box", "x": x, "y": y, "z": z, "op": "new"})


def _vols(res):
    return sorted(round(volume(b.shape), 3) for b in res["state"].bodies.values())


# ------------------------------------------------------------------ tabs
def test_old_documents_get_one_part_studio():
    d = Document({"anvil": 1, "name": "old", "units": "mm", "variables": [], "features": [], "rollback": None, "bodies": {},
                  "studies": [], "next_id": 1, "views": {}})
    assert [t["type"] for t in d.tabs] == ["partstudio"]
    assert d.data["active"] == d.data["studio"] == d.tabs[0]["id"]


def test_part_studios_keep_their_own_features():
    d = Document()
    _box(d)
    t2 = d.add_tab("partstudio")
    assert d.data["active"] == t2 and d.features == []
    _box(d, "5", "5", "5")
    d.add_feature("primitive", {"shape": "cylinder", "op": "new"})
    assert len(d.features) == 2
    d.activate_tab("ps1")
    assert len(d.features) == 1 and d.features[0]["params"]["x"] == "10"
    assert len(d.studio_data(t2)["features"]) == 2            # reachable without loading it
    d.activate_tab(t2)
    assert len(d.features) == 2


def test_tab_round_trip_undo_and_rules(tmp_path):
    d = Document()
    _box(d)
    a = d.add_tab("assembly")
    assert d.active_tab()["type"] == "assembly" and d.data["studio"] == "ps1"     # the Part Studio stays loaded
    t2 = d.add_tab("partstudio", "Lid")
    _box(d, "1", "1", "1")
    p = d.save(str(tmp_path / "t.anvil"))
    e = Document.load(p)
    assert [(t["id"], t["type"], t["name"]) for t in e.tabs] == [("ps1", "partstudio", "Part Studio 1"), (a, "assembly", "Assembly 1"), (t2, "partstudio", "Lid")]
    assert e.data["active"] == t2 and len(e.features) == 1 and len(e.studio_data("ps1")["features"]) == 1
    e.rename_tab(t2, "Cover")
    c = e.duplicate_tab(t2)
    assert e.tab(c)["name"] == "Cover copy" and len(e.features) == 1 and e.data["active"] == c
    e.delete_tab(c)
    assert c not in [t["id"] for t in e.tabs]
    e.delete_tab(t2)
    with pytest.raises(DocError):
        e.delete_tab("ps1")                                    # the last Part Studio stays
    e.undo()
    assert t2 in [t["id"] for t in e.tabs]
    with pytest.raises(DocError):
        e.add_tab("spreadsheet")


def test_undo_stays_on_the_tab_you_are_on():
    d = Document()
    f = _box(d)
    d.add_tab("partstudio")
    d.activate_tab("ps1")
    d.update_feature(f, {"x": "99"})
    d.activate_tab("ps2")
    d.undo()                                                   # undoes the edit made in Part Studio 1 ...
    assert d.data["active"] == "ps2"                           # ... without throwing you out of the tab you are looking at
    assert d.studio_data("ps1")["features"][0]["params"]["x"] == "10"


# ------------------------------------------------------------------ units
def test_bare_numbers_follow_the_document_unit():
    v, _ = U.resolve_variables([{"name": "w", "expr": "2"}], "in")
    assert U.length("3", v) == pytest.approx(76.2)
    assert U.length("#w", v) == pytest.approx(50.8)
    assert U.length("#w + 1 in", v) == pytest.approx(76.2)
    assert U.length("#w*2 + 5 mm", v) == pytest.approx(106.6)
    assert U.length("10 mm", v) == pytest.approx(10)
    assert U.angle("30", v) == pytest.approx(30)
    assert U.length("5") == 5 and U.length("5", {}) == 5       # millimetre documents are unchanged
    assert U.convert_default("10 mm", "in") == "0.394 in" and U.convert_default("#t", "in") == "#t"


def test_changing_units_moves_nothing():
    d, eng = Document(), Engine()
    sk = d.add_feature("sketch", {"plane": [{"t": "plane", "id": "top"}],
                                  "entities": {"p1": {"type": "point", "x": 0, "y": 0}, "c1": {"type": "circle", "c": "p1", "r": 5}},
                                  "constraints": [{"id": "k1", "type": "diameter", "a": "c1", "value": "20"}]})
    ex = d.add_feature("extrude", {"profile": [{"t": "sketch", "id": sk}], "depth": "10"})
    v0 = _vols(eng.regen(d.data))
    assert v0 == [pytest.approx(3141.593, abs=1e-2)]
    d.set_units("in")
    assert d.feature(ex)["params"]["depth"] == "10 mm"
    assert d.feature(sk)["params"]["constraints"][0]["value"] == "20 mm"
    assert _vols(eng.regen(d.data)) == v0
    d.update_feature(ex, {"depth": "1"})                       # now a bare number is an inch
    assert _vols(eng.regen(d.data)) == [pytest.approx(3141.593 * 2.54, abs=1e-2)]
    f = d.add_feature("fillet", {})
    assert d.feature(f)["params"]["radius"].endswith(" in")    # defaults arrive in the document's unit
    with pytest.raises(DocError):
        d.set_units("furlong")


# ------------------------------------------------------------------ derive + server
@pytest.fixture()
def session(tmp_path, monkeypatch):
    from anvil import server, document
    monkeypatch.setattr(document, "DOCS_DIR", str(tmp_path))
    monkeypatch.setattr(server, "DOCS_DIR", str(tmp_path))
    monkeypatch.setattr(server, "THUMBS_DIR", str(tmp_path / ".thumbs"))
    monkeypatch.setattr(server, "TRASH_DIR", str(tmp_path / ".trash"))
    s = server.Session()
    s.new("unit test doc")
    return s


def test_derive_follows_its_source(session, tmp_path):
    s = session
    f1 = s.op("add_feature", {"type": "primitive", "params": {"shape": "box", "x": "10", "y": "20", "z": "30", "op": "new"}})["id"]
    s.op("add_tab", {"type": "partstudio"})
    r = s.op("add_feature", {"type": "derive", "params": {"tab": "ps1"}})
    assert s.result["results"][r["id"]].status == "ok"
    assert _vols(s.result) == [6000.0]
    bad = s.op("add_feature", {"type": "derive", "params": {"tab": "ps2"}})["id"]
    assert "itself" in s.result["results"][bad].message
    s.op("delete_feature", {"id": bad})
    s.op("activate_tab", {"id": "ps1"})
    s.op("update_feature", {"id": f1, "params": {"x": "20"}})
    s.op("activate_tab", {"id": "ps2"})
    assert _vols(s.result) == [12000.0]                        # the derived part followed the edit
    # ... and from another document file
    path = s.doc.save(str(tmp_path / "source.anvil"))
    s.new("user of source")
    r = s.op("add_feature", {"type": "derive", "params": {"doc": path, "tab": "Part Studio 1"}})
    assert s.result["results"][r["id"]].status == "ok" and _vols(s.result) == [12000.0]
    snap = s.snapshot()
    assert snap["units"] == "mm" and [t["type"] for t in snap["tabs"]] == ["partstudio"]
    assert "content" not in json.dumps(snap["tabs"])


def test_snapshot_of_an_assembly_tab_and_plane_visibility(session):
    s = session
    s.op("add_feature", {"type": "primitive", "params": {"shape": "box", "op": "new"}})
    s.op("set_plane_visible", {"ids": ["top", "front"], "visible": False})
    assert s.snapshot()["doc"]["plane_vis"] == {"top": False, "front": False}
    s.op("add_tab", {"type": "assembly"})
    snap = s.snapshot()
    assert snap["active"] == "asm1" and snap["studio"] == "ps1" and "assembly" in snap
    s.op("activate_tab", {"id": "ps1"})
    assert len(s.snapshot()["bodies"]) == 1


def test_documents_folder_api(session, tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from anvil import server
    monkeypatch.setattr(server, "SESSION", session)
    s = session
    s.op("add_feature", {"type": "primitive", "params": {"shape": "box", "op": "new"}})
    s.doc.save()
    path = s.doc.path
    assert os.path.dirname(path) == str(tmp_path)
    c = TestClient(server.app)
    docs = c.get("/api/docs").json()
    assert [d["name"] for d in docs["docs"]] == ["unit test doc"] and docs["docs"][0]["studios"] == 1
    r = c.post("/api/docs/manage", json={"action": "duplicate", "path": path}).json()
    assert sorted(d["name"] for d in r["docs"]) == ["unit test doc", "unit test doc copy"]
    r = c.post("/api/docs/manage", json={"action": "rename", "path": path, "name": "renamed"}).json()
    assert "renamed" in [d["name"] for d in r["docs"]] and s.doc.path.endswith("renamed.anvil") and s.doc.data["name"] == "renamed"
    copy = next(d["path"] for d in r["docs"] if d["name"].endswith("copy"))
    r = c.post("/api/docs/manage", json={"action": "delete", "path": copy}).json()
    assert [d["name"] for d in r["docs"]] == ["renamed"] and len(os.listdir(tmp_path / ".trash")) == 1
    assert c.post("/api/docs/manage", json={"action": "delete", "path": "/etc/passwd"}).status_code == 400
    st = c.get("/api/studios").json()
    assert st["studios"][0]["parts"][0]["name"] and st["studios"][0]["current"] is True
    assert c.post("/api/thumb", json={"png": "data:image/png;base64,iVBORw0KGgo="}).json()["ok"] is True
    assert "thumb" in c.get("/api/docs").json()["docs"][0]


# ------------------------------------------------------------------ configurations
def test_configurations(session):
    s = session
    s.op("set_variable", {"name": "len", "expr": "10 mm"})
    f1 = s.op("add_feature", {"type": "primitive", "params": {"shape": "box", "x": "#len", "y": "20", "z": "30", "op": "new"}})["id"]
    f2 = s.op("add_feature", {"type": "primitive", "params": {"shape": "box", "x": "5", "y": "5", "z": "5", "op": "new",
                                                             "centered": False}})["id"]
    assert _vols(s.result) == [125.0, 6000.0]
    s.op("config_add_col", {"kind": "variable", "name": "len"})
    s.op("config_add_col", {"kind": "suppress", "feature": f2})
    s.op("config_add_col", {"kind": "param", "feature": f1, "param": "z"})
    long = s.op("config_add", {"name": "Long"})["id"]
    assert _vols(s.result) == [125.0, 6000.0]                   # a new configuration starts as the document
    s.op("config_set", {"id": long, "key": "variable:len", "value": "40 mm"})
    s.op("config_set", {"id": long, "key": f"suppress:{f2}", "value": True})
    assert _vols(s.result) == [24000.0]
    snap = s.snapshot()
    assert snap["doc"]["configs"]["active"] == long and snap["variables"][0]["expr"] == "40 mm"
    assert next(f for f in snap["doc"]["features"] if f["id"] == f2).get("suppressed") is True
    # editing a configured value while "Long" shows changes Long only
    s.op("update_feature", {"id": f1, "params": {"z": "3", "y": "10"}})
    assert _vols(s.result) == [40 * 10 * 3.0]
    s.op("config_activate", {"id": "default"})
    assert _vols(s.result) == [125.0, 10 * 10 * 30.0]           # y is not configured: it changed everywhere; z did not
    # other configurations are reachable without switching (assemblies, Derive)
    assert _vols(s.studio_result(None, None, "Long")) == [1200.0]
    s.op("add_tab", {"type": "partstudio"})
    d = s.op("add_feature", {"type": "derive", "params": {"tab": "ps1", "config": "Long"}})["id"]
    assert s.result["results"][d].status == "ok" and _vols(s.result) == [1200.0]
    s.op("update_feature", {"id": d, "params": {"config": ""}})
    assert _vols(s.result) == [125.0, 3000.0]
    s.op("activate_tab", {"id": "ps1"})
    s.op("config_delete", {"id": long})
    assert [r["id"] for r in s.doc.configs()["rows"]] == ["default"]
    with pytest.raises(DocError):
        s.op("config_delete", {"id": "default"})
