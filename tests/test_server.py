"""Server-level tests: document life cycle, edit transactions, export, queries, and a full study run."""
import json
import os
import time

import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("ANVIL_RUNS", str(tmp_path / "runs"))
    from anvil import document, server, fea_bridge
    monkeypatch.setattr(document, "DOCS_DIR", str(tmp_path / "docs"))
    monkeypatch.setattr(server, "DOCS_DIR", str(tmp_path / "docs"))
    monkeypatch.setattr(fea_bridge, "RUNS", str(tmp_path / "runs"))
    server.SESSION = server.Session()
    with TestClient(server.app) as c:
        yield c
    server.SESSION = None


def op(c, name, **args):
    r = c.post("/api/op", json={"op": name, "args": args})
    assert r.status_code == 200, r.text
    return r.json()


def plate(c, w=60, h=40, t=6):
    from tests.test_core import rect
    E, C = rect(w, h, -w / 2, -h / 2)
    sk = op(c, "add_feature", type="sketch", params={"plane": [{"t": "plane", "id": "top"}], "entities": E, "constraints": C})["id"]
    ex = op(c, "add_feature", type="extrude", params={"profile": [{"t": "sketch", "id": sk}], "depth": f"{t} mm", "op": "new"})["id"]
    return sk, ex


def test_document_cycle_and_edit_transaction(client, tmp_path):
    c = client
    assert c.post("/api/file", json={"action": "new", "name": "T1"}).status_code == 200
    sk, ex = plate(c)
    st = c.get("/api/state").json()
    assert st["path"].endswith("T1.anvil") and len(st["bodies"]) == 1
    # sketch is hidden once used
    assert st["sketches"][sk]["visible"] is False
    # live edit then cancel leaves the document untouched
    r = op(c, "begin_edit", type="fillet", params={"edges": [{"t": "q", "kind": "edge", "parallel": "z"}], "radius": "3 mm"})
    fid = r["id"]
    assert r["state"]["edit"] == {"fid": fid, "new": True}
    op(c, "update_feature", id=fid, params={"radius": "5 mm"}, live=True)
    st = op(c, "cancel_edit")["state"]
    assert len(st["doc"]["features"]) == 2 and st["edit"] is None
    # live edit then commit is one undo step
    fid = op(c, "begin_edit", type="fillet", params={"edges": [{"t": "q", "kind": "edge", "parallel": "z"}], "radius": "3 mm"})["id"]
    op(c, "update_feature", id=fid, params={"radius": "5 mm"}, live=True)
    st = op(c, "commit_edit")["state"]
    assert len(st["doc"]["features"]) == 3 and st["results"][fid]["status"] == "ok"
    st = op(c, "undo")["state"]
    assert len(st["doc"]["features"]) == 2
    st = op(c, "redo")["state"]
    assert len(st["doc"]["features"]) == 3
    # reopen from disk
    path = st["path"]
    c.post("/api/file", json={"action": "new", "name": "other"})
    st = c.post("/api/file", json={"action": "open", "path": path}).json()["state"]
    assert len(st["doc"]["features"]) == 3 and len(st["bodies"]) == 1
    # mesh payload
    from anvil.server import pack  # noqa: F401
    m = c.get(f"/api/mesh/{st['bodies'][0]['id']}")
    assert m.status_code == 200 and len(m.content) > 1000
    # versions
    op(c, "save_version", label="v1")
    op(c, "update_feature", id=ex, params={"depth": "20 mm"})
    vs = c.get("/api/docs").json()["versions"]
    assert len(vs) == 1
    op(c, "restore_version", file=vs[0]["file"])
    assert c.get("/api/state").json()["doc"]["features"][1]["params"]["depth"] == "6 mm"


def test_query_measure_export(client, tmp_path):
    c = client
    c.post("/api/file", json={"action": "new", "name": "T2"})
    sk, ex = plate(c)
    q = c.post("/api/query", json={"q": {"t": "q", "kind": "face", "normal": "+z"}}).json()["results"]
    assert len(q) == 1 and q[0]["area"] == pytest.approx(2400)
    bot = c.post("/api/query", json={"q": {"t": "q", "kind": "face", "normal": "-z"}}).json()["results"]
    m = c.post("/api/measure", json={"refs": [q[0]["ref"], bot[0]["ref"]]}).json()
    assert m["distance"] == pytest.approx(6) and m["parallel"]
    mp = c.get(f"/api/massprops/{ex}").json()
    assert mp["volume_mm3"] == pytest.approx(60 * 40 * 6)
    op(c, "set_body", id=ex, material="PETG")
    assert c.get(f"/api/massprops/{ex}").json()["mass_kg"] == pytest.approx(60 * 40 * 6e-9 * 1270, rel=1e-6)
    for fmt in ("step", "stl", "3mf", "brep"):
        r = c.post("/api/export", json={"format": fmt, "path": str(tmp_path / f"out.{fmt}")}).json()
        assert os.path.getsize(r["path"]) > 300
    d = c.get("/api/describe").json()
    assert d["parts"][0]["volume_mm3"] == pytest.approx(14400) and d["features"][1]["type"] == "extrude"


def wait(c, sid, timeout=600):
    t0 = time.time()
    while time.time() - t0 < timeout:
        s = c.get(f"/api/study/{sid}/status").json()
        if s["state"] in ("done", "error", "cancelled"):
            return s
        time.sleep(0.3)
    raise TimeoutError


def test_static_study_cantilever(client):
    """A 100 x 10 x 5 mm PETG cantilever with 2 N at the tip: compare with beam theory."""
    c = client
    c.post("/api/file", json={"action": "new", "name": "T3"})
    sk, ex = plate(c, 100, 10, 5)
    op(c, "set_body", id=ex, material="PETG")
    study = {"type": "static", "mesh": {"quality": "draft"},
             "fixtures": [{"type": "fixed", "faces": [{"t": "q", "kind": "face", "normal": "-x"}]}],
             "loads": [{"type": "force", "faces": [{"t": "q", "kind": "face", "normal": "+x"}], "magnitude": "2", "direction": "-z"}]}
    sid = op(c, "add_study", study=study)["id"]
    # no material -> helpful error; unknown face -> helpful error
    r = c.post("/api/study/run", json={"id": sid})
    assert r.status_code == 200, r.text
    s = wait(c, sid)
    assert s["state"] == "done", s
    E, L, b, h, F = 1700.0, 100.0, 10.0, 5.0, 2.0
    I = b * h ** 3 / 12
    tip = F * L ** 3 / (3 * E * I)
    assert s["summary"]["max_disp"] == pytest.approx(tip, rel=0.04)
    assert s["summary"]["reactions"][0][2] == pytest.approx(2.0, rel=1e-6)
    assert s["stale"] is False
    data = c.get(f"/api/study/{sid}/result")
    assert data.status_code == 200 and len(data.content) > 5000
    # changing the model makes the result stale
    op(c, "update_feature", id=ex, params={"depth": "6 mm"})
    assert c.get(f"/api/study/{sid}/status").json()["stale"] is True
    # an under-held model gives a message a person can act on
    bad = op(c, "add_study", study={**study, "fixtures": [{"type": "slider", "faces": [{"t": "q", "kind": "face", "normal": "-x"}]}]})["id"]
    c.post("/api/study/run", json={"id": bad})
    s = wait(c, bad)
    assert s["state"] == "error" and "move freely" in s["error"]
    # missing material
    op(c, "set_body", id=ex, material=None)
    r = c.post("/api/study/run", json={"id": sid})
    assert r.status_code == 400 and "material" in r.json()["detail"]


def test_dxf_export_of_a_face(client, tmp_path):
    c = client
    c.post("/api/file", json={"action": "new", "name": "T4"})
    sk, ex = plate(c)
    top = c.post("/api/query", json={"q": {"t": "q", "kind": "face", "normal": "+z"}}).json()["results"][0]["ref"]
    r = c.post("/api/export", json={"format": "dxf", "ref": top, "path": str(tmp_path / "face.dxf")})
    assert r.status_code == 200, r.text
    txt = open(r.json()["path"]).read()
    assert "LINE" in txt and "30.0" in txt


def test_magnetic_2d_section_study(client):
    """A block magnet 2 mm over a steel plate, solved as a 2D section through the model."""
    c = client
    c.post("/api/file", json={"action": "new", "name": "T5"})
    plate_id = op(c, "add_feature", type="primitive", params={"shape": "box", "x": "80", "y": "40", "z": "10", "pz": "-12", "op": "new"})["id"]
    mag_id = op(c, "add_feature", type="primitive", params={"shape": "box", "x": "25.4", "y": "40", "z": "12.7", "op": "new"})["id"]
    study = {"type": "magnetic", "dim": "2d", "section": {"t": "plane", "id": "front"},
             "magnetic": {plate_id: {"kind": "iron", "bh": "1018 Steel"}, mag_id: {"kind": "magnet", "grade": "N42", "direction": "-z"}}}
    sid = op(c, "add_study", study=study)["id"]
    assert c.post("/api/study/run", json={"id": sid}).status_code == 200
    s = wait(c, sid)
    assert s["state"] == "done", s
    sm = s["summary"]
    assert sm["dim"] == "2d" and sm["depth"] == pytest.approx(40.0)
    groups = sm["force_groups"]
    f_plate = sm["forces"][[i for i, g in enumerate(groups) if 0 in g][0]]
    f_mag = sm["forces"][[i for i, g in enumerate(groups) if 1 in g][0]]
    assert f_plate[2] > 50 and f_mag[2] == pytest.approx(-f_plate[2], rel=0.01)       # they attract, equal and opposite
    assert abs(f_plate[0]) < 0.02 * f_plate[2] and abs(f_plate[1]) < 1e-9
    assert 0.8 < sm["max_B"] < 2.6
    # a magnet magnetised straight through the section plane cannot be a 2D problem: clear message
    op(c, "update_study", id=sid, patch={"magnetic": {plate_id: {"kind": "iron", "bh": "1018 Steel"}, mag_id: {"kind": "magnet", "direction": "+y"}}})
    r = c.post("/api/study/run", json={"id": sid})
    assert r.status_code == 400 and "section" in r.json()["detail"]
