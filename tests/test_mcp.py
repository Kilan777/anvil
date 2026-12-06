"""Claude integration: sketch macros (pure), MCP helper logic (pure), the panel bridge against a stand-in CLI, and an
MCP smoke test over stdio.

The smoke test talks to a running *test* Anvil server (never the user's):

    ANVIL_PORT=8154 ANVIL_DOCS=/tmp/anvil-claude-docs .venv/bin/anvil --no-browser &
    .venv/bin/python -m pytest tests/test_mcp.py -q

`ANVIL_TEST_URL` picks another server; the smoke tests skip when nothing answers there, or when that server
stores documents in the user's own folder.
"""
import asyncio
import base64
import json
import math
import os
import sys
import time
import urllib.error
import urllib.request

import pytest

from anvil import sketch_macros as sm
from anvil import units
from anvil.geom import STD_PLANES
from anvil.sketch import geometry as skgeo
from anvil.sketch import solver

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TEST_URL = os.environ.get("ANVIL_TEST_URL", "http://127.0.0.1:8154").rstrip("/")


def variables(**kw):
    vals, errs = units.resolve_variables([{"name": k, "expr": v} for k, v in kw.items()])
    assert not errs
    return vals


def solved(shapes, vars_=None, entities=None):
    """Build + solve; returns (sketch dict, solve result, geometry on the top plane)."""
    sk = sm.build(shapes, vars_)
    res = solver.solve(entities or sk["entities"], sk["constraints"], vars_ or {})
    geom = skgeo.build(res["entities"], STD_PLANES["top"])
    return sk, res, geom


def assert_defined(res):
    assert res["ok"], res.get("errors")
    assert res["dof"] == 0, f"dof {res['dof']}, free {[k for k, v in res['free'].items() if v]}"
    assert res["residual"] < 1e-6
    assert not res.get("redundant"), res.get("redundant")
    assert not res.get("errors")
    assert not any(res["free"].values())


V = dict(w="60 mm", h="40 mm", a="30 deg")

# (shapes, expected material area or None when the sketch has no closed region)
CASES = [
    ([{"rect": {"x": -30, "y": -20, "w": "#w", "h": 40}}], 2400.0),
    ([{"rect": {"w": "#w", "h": "#h"}}], 2400.0),
    ([{"rect": {"cx": 10, "cy": "#h/4", "w": "#w", "h": "#h"}}], 2400.0),
    ([{"rect": {"x": 0, "y": 0, "w": 12.5, "h": "1/2 in"}}], 12.5 * 12.7),
    ([{"circle": {"cx": 0, "cy": 0, "d": "10 mm"}}], math.pi * 25),
    ([{"circle": {"cx": 5, "cy": -3, "r": 4}}], math.pi * 16),
    ([{"rect": {"w": "#w", "h": "#h"}}, {"circle": {"d": 10}}], 2400.0 - math.pi * 25),
    ([{"point": {"x": 3, "y": 0}}, {"points": {"at": [[1, 2], ["#w/2 - 8", "-#h/2 + 8"]]}}], None),
    ([{"grid": {"nx": 2, "ny": 2, "dx": "#w - 16", "dy": "#h - 16"}}], None),
    ([{"grid": {"x": 5, "y": 5, "nx": 3, "ny": 1, "dx": 10}}], None),
    ([{"bolt_circle": {"d": "#h", "n": 6, "start": 30}}], None),
    ([{"polyline": {"points": [[0, 0], [40, 0], [40, 10], [10, 10], [10, 30], [0, 30]], "closed": True}}], 600.0),
    ([{"polyline": {"points": [[0, 0], ["#w", 0], ["#w", "#h/2"], [5, 25]], "closed": True}}], 1300.0),
    ([{"line": {"x1": 0, "y1": 0, "x2": 10, "y2": 20}}], None),
    ([{"polygon": {"n": 3, "r": 10}}], 3 * math.sqrt(3) / 4 * 100),
    ([{"polygon": {"n": 6, "r": 10, "angle": 0}}], 3 * math.sqrt(3) / 2 * 100),
    ([{"polygon": {"n": 8, "d": 20, "angle": 200}}], 2 * math.sqrt(2) * 100),
    ([{"polygon": {"cx": 5, "cy": 5, "n": 6, "across_flats": "5.5 mm", "angle": "#a"}}], math.sqrt(3) / 2 * 5.5 ** 2),
    ([{"slot": {"x1": -10, "y1": 0, "x2": 10, "y2": 0, "width": 6}}], 20 * 6 + math.pi * 9),
    ([{"slot": {"cx": 5, "cy": 5, "length": "#w/3", "width": "6 mm", "angle": 35}}], 20 * 6 + math.pi * 9),
    ([{"arc": {"cx": 0, "cy": 0, "r": 10, "start": 0, "end": 90}}], None),
    ([{"arc": {"cx": 2, "cy": 3, "r": "#h/4", "start": 20, "end": 250}}], None),
    ([{"spline": {"points": [[0, 0], [10, 5], [20, 0], [10, -8]], "closed": True}}], "any"),
    ([{"rect": {"w": 80, "h": 50}}, {"slot": {"cx": 0, "cy": 10, "length": 20, "width": 6}}, {"circle": {"cx": -25, "cy": -10, "d": 8}},
      {"polygon": {"cx": 25, "cy": -10, "n": 6, "across_flats": 8}}],
     80 * 50 - (120 + math.pi * 9) - math.pi * 16 - math.sqrt(3) / 2 * 64),
]


@pytest.mark.parametrize("shapes,area", CASES, ids=[" + ".join(next(iter(s)) for s in c[0]) + f" #{i}" for i, c in enumerate(CASES)])
def test_macro_shapes_fully_constrained(shapes, area):
    sk, res, geom = solved(shapes, variables(**V))
    assert_defined(res)
    if area is None:
        assert not geom.regions
    elif area == "any":
        assert len(geom.regions) == 1 and geom.regions[0].area > 0
    else:
        material = sum(r.area for r in geom.material_regions())
        assert material == pytest.approx(area, rel=1e-6, abs=1e-6)
    # every dimension keeps what was asked for, and dimension ids are reported per shape
    dims = {c["id"] for c in sk["constraints"] if "value" in c}
    for c in sk["created"]:
        assert set(c["dims"].values()) <= dims


def test_macro_expressions_stay_parametric():
    shapes = [{"rect": {"w": "#w", "h": "#h"}}, {"grid": {"nx": 2, "ny": 2, "dx": "#w - 16", "dy": "#h - 16"}},
              {"slot": {"cx": 0, "cy": 0, "length": "#w/3", "width": 6}}]
    sk, res, geom = solved(shapes, variables(**V))
    assert_defined(res)
    assert any(c.get("value") == "#w" for c in sk["constraints"])
    # change the variables and re-solve from the OLD positions, as the engine does on a variable edit
    v2 = variables(w="80 mm", h="50 mm", a="30 deg")
    res2 = solver.solve(res["entities"], sk["constraints"], v2)
    assert_defined(res2)
    g2 = skgeo.build(res2["entities"], STD_PLANES["top"])
    slot = (80 / 3) * 6 + math.pi * 9
    assert sum(r.area for r in g2.material_regions()) == pytest.approx(80 * 50 - slot, rel=1e-6)
    pts = sorted((round(res2["entities"][p]["x"], 6), round(res2["entities"][p]["y"], 6)) for p in sm.free_points(res2["entities"]))
    assert pts == [(-32.0, -17.0), (-32.0, 17.0), (32.0, -17.0), (32.0, 17.0)]


def test_macro_positions_and_ids():
    sk, res, _ = solved([{"rect": {"x": -30, "y": -20, "w": 60, "h": 40}}, {"circle": {"cx": 10, "cy": 5, "d": 8}},
                         {"bolt_circle": {"d": 40, "n": 4, "start": 45}}])
    assert_defined(res)
    e = res["entities"]
    assert (e["p1"]["x"], e["p1"]["y"]) == pytest.approx((-30, -20))
    assert (e["p3"]["x"], e["p3"]["y"]) == pytest.approx((30, 20))
    rect, circ, bolt = sk["created"]
    assert rect["points"] == ["p1", "p2", "p3", "p4"] and rect["curves"] == ["l1", "l2", "l3", "l4"]
    assert circ["center"] == "p5" and circ["curves"] == ["c1"] and e["c1"]["r"] == pytest.approx(4)
    assert sorted(sm.free_points(e)) == sorted(bolt["points"])
    r = 20 / math.sqrt(2)
    assert sorted((round(e[p]["x"], 4), round(e[p]["y"], 4)) for p in bolt["points"]) == sorted(
        (round(sx * r, 4), round(sy * r, 4)) for sx in (-1, 1) for sy in (-1, 1))
    # the same shapes always get the same ids (features that reference the sketch survive a redraw)
    assert sm.build([{"rect": {"x": -30, "y": -20, "w": 60, "h": 40}}])["entities"].keys() >= {"p1", "p2", "p3", "p4", "l1", "l2", "l3", "l4"}


def test_macro_centre_point_is_not_a_free_point():
    """Centred shapes must not leave a loose centre point: features place holes / nuts on a sketch's free points."""
    for shapes in ([{"rect": {"cx": 10, "cy": 5, "w": 20, "h": 10}}], [{"rect": {"w": 20, "h": 10}}], [{"circle": {"d": 5}}],
                   [{"polygon": {"n": 6, "r": 5}}], [{"slot": {"cx": 0, "cy": 0, "length": 10, "width": 4}}],
                   [{"arc": {"r": 5, "start": 0, "end": 90}}]):
        assert sm.free_points(sm.build(shapes)["entities"]) == [], shapes


def test_macro_construction_and_negative_coordinates():
    sk, res, geom = solved([{"circle": {"cx": -12, "cy": -7.5, "d": 6}}, {"rect": {"w": 40, "h": 30, "construction": True}}])
    assert_defined(res)
    assert [r.key for r in geom.regions] == ["c1"]                      # the construction rectangle makes no region
    dims = [c for c in sk["constraints"] if c["type"] in ("hdistance", "vdistance")]
    assert all(not str(c["value"]).startswith("-") for c in dims)        # shown as positive dimensions with a side
    assert {c["sign"] for c in dims} == {-1}


@pytest.mark.parametrize("bad,needle", [
    ([{"rect": {"w": 10}}], 'missing "h"'),
    ([{"blob": {}}], 'unknown shape "blob"'),
    ([{"circle": {"d": "#nope"}}], "unknown variable"),
    ([{"rect": {"w": 10, "h": 5, "q": 1}}], "unknown key"),
    ([{"rect": {"w": -1, "h": 5}}], "positive"),
    ([{"circle": {"d": 5, "r": 2}}], "one of them"),
    ([{"polygon": {"n": 2, "r": 5}}], "between 3"),
    ([{"polyline": {"points": [[0, 0], [0, 0]]}}], "same place"),
    ([{"slot": {"x1": 0, "y1": 0, "x2": 0, "y2": 0, "width": 3}}], "same place"),
    ([], "non-empty list"),
    ([{"rect": {"w": 1, "h": 1}, "circle": {"d": 1}}], "exactly one key"),
])
def test_macro_errors_say_what_is_wrong(bad, needle):
    with pytest.raises(sm.MacroError) as e:
        sm.build(bad, variables(**V))
    assert needle in str(e.value)


# --------------------------------------------------------------------------- MCP helper logic (no server needed)
def test_query_validation_catches_silent_mistakes():
    from anvil import mcp_server as ms
    ToolError = ms.ToolError
    assert ms.check_query({"kind": "edge", "parallel": "Z", "at": "MAX z"}) == {"kind": "edge", "parallel": "z", "at": "max z", "t": "q"}
    for q, needle in [({"kind": "edge", "direction": "z"}, 'did you mean "parallel"'), ({"kind": "edge", "normal": "+z"}, "do(es) not apply"),
                      ({"kind": "wire"}, "face, edge, vertex or body"), ({"kind": "face", "at": "top"}, '"max z"'),
                      ({"kind": "face", "normal": "up"}, '"+x"')]:
        with pytest.raises(ToolError) as e:
            ms.check_query(q)
        assert needle in str(e.value), str(e.value)


def test_face_frame_matches_the_engine():
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.gp import gp_Pnt

    from anvil import mcp_server as ms, topo
    from anvil.engine import plane_from_face
    from anvil.geom import face_info
    box = BRepPrimAPI_MakeBox(gp_Pnt(-30, -20, 0), gp_Pnt(30, 20, 6)).Shape()
    for f in topo.faces(box):
        i = face_info(f)
        pl = plane_from_face(f)
        o, u, v = ms.face_frame(i["centroid"], i["normal"])
        assert o == pytest.approx(pl.origin.tolist(), abs=1e-9)
        assert u == pytest.approx(pl.x.tolist(), abs=1e-9)
        assert v == pytest.approx(pl.y.tolist(), abs=1e-9)


def test_bridge_helpers():
    from anvil import claude_bridge as cb
    assert cb.tool_summary("anvil_add_feature", {"type": "extrude", "name": "Plate"}) == "add extrude “Plate”"
    assert cb.tool_summary("anvil_sketch", {"plane": "top", "shapes": [{"rect": {}}, {"circle": {}}]}) == "sketch on top: rect, circle"
    assert cb.tool_summary("anvil_set_variable", {"name": "w", "expr": "80 mm"}) == "#w = 80 mm"
    assert cb._brief('f2 extrude "Plate": ok\nModel change:', True, "anvil_add_feature") == "f2 ok"
    assert cb._brief("step 1 (sketch):\n x\nstep 2 (add_feature):", True, "anvil_batch") == "2 steps ok"
    assert cb._brief("Error executing tool anvil_query: q: unknown filter", False, "anvil_query") == "q: unknown filter"
    assert cb.image_path("../../etc", "passwd") is None and cb.image_path("abc", "../x.png") is None
    cfg = json.loads(cb.mcp_config())["mcpServers"]["anvil"]
    assert cfg["args"][0].endswith("mcp_server.py") and cfg["env"]["ANVIL_URL"].startswith("http") and cfg["env"]["ANVIL_PANEL"] == "1"
    sp = cb.system_prompt()
    assert "anvil_context" in sp and "Modelling in Anvil" in sp
    assert "## Feature types" in sp and "- `extrude` (" in sp and "- `hole` (" in sp        # built from the registry, not typed in


def test_bridge_cli_arguments_and_model_choice(monkeypatch):
    from anvil import claude_bridge as cb
    monkeypatch.delenv("ANVIL_CLAUDE_MODEL", raising=False)
    monkeypatch.delenv("ANVIL_CLAUDE_USER_SETTINGS", raising=False)
    monkeypatch.setattr(cb, "_last_choice", None)
    ids = [m["id"] for m in cb.model_choices()]
    assert ids == ["fast", "balanced", "best"] and cb.default_choice() in ids
    assert cb.model_spec()["id"] == cb.DEFAULT_MODEL
    assert cb.model_spec("fast")["model"] and cb.model_spec()["id"] == "fast"                  # the last pick is remembered
    assert cb.model_spec("claude-x-1@high") == {"id": "claude-x-1@high", "label": "claude-x-1@high", "model": "claude-x-1", "effort": "high"}
    a = cb._args("claude", {"model": "m1", "effort": "low"}, "sess-1")
    for flag in ("-p", "--strict-mcp-config", "--disable-slash-commands", "--verbose", "--include-partial-messages"):
        assert flag in a
    assert a[a.index("--input-format") + 1] == "stream-json" and a[a.index("--output-format") + 1] == "stream-json"
    assert a[a.index("--tools") + 1] == "" and a[a.index("--allowedTools") + 1] == "mcp__anvil"
    assert a[a.index("--setting-sources") + 1] == ""                                           # none of the user's hooks / plugins
    assert a[a.index("--system-prompt") + 1].startswith("# Modelling in Anvil") and "--append-system-prompt" not in a
    assert a[a.index("--model") + 1] == "m1" and a[a.index("--effort") + 1] == "low" and a[a.index("--resume") + 1] == "sess-1"
    assert "--resume" not in cb._args("claude", {"model": "m1", "effort": None}, None) and "--effort" not in cb._args("claude", {"model": "m1"}, None)
    monkeypatch.setenv("ANVIL_CLAUDE_USER_SETTINGS", "1")
    assert "--setting-sources" not in cb._args("claude", {}, None)
    monkeypatch.setenv("ANVIL_CLAUDE_MODEL", "claude-y-2@medium")
    monkeypatch.setattr(cb, "_last_choice", None)
    assert cb.default_choice() == "custom" and cb.model_spec()["model"] == "claude-y-2" and cb.model_spec()["effort"] == "medium"
    monkeypatch.setenv("ANVIL_CLAUDE_MODEL", "best")
    assert cb.default_choice() == "best" and len(cb.model_choices()) == 3


def test_bridge_shows_a_tool_call_while_it_is_written():
    from anvil import claude_bridge as cb
    full = json.dumps({"ops": [{"tool": "set_variable", "name": "len", "expr": "60 mm"},
                               {"tool": "sketch", "plane": "top", "shapes": [{"rect": {"w": "#len", "h": 40}}], "name": "Plate \"A\" profile"},
                               {"tool": "add_feature", "type": "extrude", "params": {"profile": ["$2"], "depth": "6 mm"}, "name": "Plate"}]})
    assert cb.partial_json(full) == json.loads(full)
    seen = []
    for i in range(1, len(full) + 1):                      # every prefix either parses to something sane or is skipped
        obj = cb.partial_json(full[:i])
        if not isinstance(obj, dict):
            continue
        ev = cb._tool_event("t1", "anvil_batch", obj, partial=True)
        assert ev["partial"] and "input" not in ev and "None" not in ev["summary"]
        assert all("None" not in st and st for st in ev["steps"]), ev
        if ev["steps"] not in seen:
            seen.append(ev["steps"])
    # steps only appear once complete, in order, never changing afterwards
    assert seen == [[], ["#len = 60 mm"], ["#len = 60 mm", "sketch on top: rect “Plate \"A\" profile”"]]
    done = cb._tool_event("t1", "anvil_batch", json.loads(full))
    assert done["summary"] == "batch of 3 steps" and len(done["steps"]) == 3 and done["steps"][2] == "add extrude “Plate”" and "partial" not in done
    assert cb._tool_event("t2", "anvil_add_feature", cb.partial_json('{"type": "fil'), partial=True)["summary"] == "add fil"
    assert cb._tool_event("t2", "anvil_add_feature", cb.partial_json('{"ty'), partial=True)["summary"] == "add feature"
    assert cb.partial_json("") is None and cb.partial_json("{") == {}


# A stand-in for the `claude` CLI that speaks its stream-json protocol: one process, one JSON line per message.
FAKE_CLI = r"""
import json, os, sys, time, uuid, threading
log = open(os.environ["FAKE_LOG"], "a", encoding="utf-8")
sys.stdin.reconfigure(encoding="utf-8"); sys.stdout.reconfigure(encoding="utf-8")
log.write(json.dumps({"start": os.getpid(), "argv": sys.argv[1:]}) + "\n"); log.flush()
argv = sys.argv[1:]
if "--resume" in argv and argv[argv.index("--resume") + 1] == "gone":
    sys.stderr.write("No conversation found with session ID: gone\n"); sys.exit(1)
sid = argv[argv.index("--resume") + 1] if "--resume" in argv else "sess-" + uuid.uuid4().hex[:6]
lock = threading.Lock()
state = {"busy": False, "cancel": False}
def out(m):
    with lock:
        sys.stdout.write(json.dumps(m) + "\n"); sys.stdout.flush()
def ev(e):
    out({"type": "stream_event", "event": e, "session_id": sid})
def turn(text):
    state["busy"], state["cancel"] = True, False
    out({"type": "system", "subtype": "init", "session_id": sid, "mcp_servers": [{"name": "anvil", "status": "connected"}], "tools": []})
    if "SLOW" in text:
        t0 = time.time()
        while time.time() - t0 < 20 and not state["cancel"]:
            time.sleep(0.01)
    if state["cancel"]:
        out({"type": "result", "subtype": "error_during_execution", "is_error": True, "num_turns": 1, "session_id": sid})
        state["busy"] = False
        return
    ev({"type": "message_start", "message": {"id": "msg1", "usage": {}}})
    ev({"type": "content_block_start", "index": 0, "content_block": {"type": "tool_use", "id": "tu1", "name": "mcp__anvil__anvil_batch"}})
    inp = {"ops": [{"tool": "sketch", "plane": "top", "shapes": [{"rect": {"w": 60, "h": 40}}], "name": "Base"},
                   {"tool": "add_feature", "type": "extrude", "params": {"profile": ["$1"], "depth": 6}, "name": "Plate"}]}
    js = json.dumps(inp)
    for i in range(0, len(js), 40):
        ev({"type": "content_block_delta", "index": 0, "delta": {"type": "input_json_delta", "partial_json": js[i:i + 40]}})
        time.sleep(0.2 if i == 80 else 0.0)
    out({"type": "assistant", "message": {"id": "msg1", "content": [{"type": "tool_use", "id": "tu1", "name": "mcp__anvil__anvil_batch", "input": inp}]}})
    out({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "tu1", "content": [{"type": "text", "text": "step 1 (sketch) → $1 = f1:\n  ok\nstep 2 (add_feature) → $2 = f2:\n  ok"}]}]}})
    ev({"type": "message_start", "message": {"id": "msg2", "usage": {}}})
    ev({"type": "content_block_start", "index": 0, "content_block": {"type": "text"}})
    for w in ("Made ", "the ", "plate."):
        ev({"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": w}})
    out({"type": "assistant", "message": {"id": "msg2", "content": [{"type": "text", "text": "Made the plate."}]}})
    out({"type": "result", "subtype": "success", "is_error": False, "num_turns": 2, "total_cost_usd": 0.01, "result": "Made the plate.", "session_id": sid})
    state["busy"] = False
for line in sys.stdin:
    m = json.loads(line)
    log.write(json.dumps({"in": m, "pid": os.getpid()}) + "\n"); log.flush()
    if m.get("type") == "user":
        threading.Thread(target=turn, args=(m["message"]["content"],), daemon=True).start()
    elif m.get("type") == "control_request" and m["request"].get("subtype") == "interrupt":
        state["cancel"] = True
        out({"type": "control_response", "response": {"subtype": "success", "request_id": m["request_id"]}})
"""


def test_bridge_keeps_one_process_per_chat(tmp_path, monkeypatch):
    """warm → message → message reuse one CLI process; Stop interrupts without losing it; a dead process is resumed."""
    from types import SimpleNamespace
    from anvil import claude_bridge as cb
    fake = tmp_path / "claude"
    fake.write_text("#!" + sys.executable + "\n" + FAKE_CLI, encoding="utf-8")
    fake.chmod(0o755)
    log = tmp_path / "fake.log"
    monkeypatch.setenv("ANVIL_CLAUDE_BIN", str(fake))
    monkeypatch.setenv("FAKE_LOG", str(log))
    monkeypatch.delenv("ANVIL_CLAUDE_MODEL", raising=False)
    monkeypatch.setattr(cb, "CHATS_DIR", str(tmp_path / "chats"))
    monkeypatch.setattr(cb, "_last_choice", None)
    doc = {"name": "T", "path": None, "variables": [], "features": [], "parts": [], "rollback": None, "studies": []}
    session = SimpleNamespace(doc=SimpleNamespace(path=str(tmp_path / "T.anvil"), data={"name": "T", "features": [], "units": "mm"}),
                              claude=None, loop=None, describe=lambda detail="normal": dict(doc), query=lambda ref, n: [])
    events = []

    async def broadcast(m):
        events.append(m)

    def logged():
        return [json.loads(ln) for ln in log.read_text(encoding="utf-8").splitlines()]

    async def finished(chat):
        await asyncio.wait_for(chat.task, 20)

    async def started(n):                       # the n-th process has come up (it logs its arguments first thing)
        for _ in range(200):
            starts = [x for x in logged() if "start" in x]
            if len(starts) >= n:
                return starts
            await asyncio.sleep(0.05)
        raise AssertionError(f"process {n} never started")

    async def go():
        w = await cb.warm(session, {"model": "fast"})
        assert w["warm"] and w["model"] == "fast"
        chat = session.claude
        pid = chat.cli.proc.pid
        assert (await cb.warm(session, {"model": "fast"}))["warm"] and chat.cli.proc.pid == pid          # warming twice starts nothing new
        r = await cb.send(session, {"text": "make a plate", "selection": [], "model": "fast"}, broadcast)
        assert r["running"] and chat.running
        await finished(chat)
        kinds = [e["event"] for e in events]
        assert kinds[0] == "user" and kinds[-1] == "done" and events[-1]["ok"] and events[-1]["turns"] == 2 and events[-1]["ms"] >= 0
        tools = [e for e in events if e["event"] == "tool"]
        assert tools[0].get("partial") and tools[0]["summary"] == "batch"                               # shown as soon as Claude starts writing it
        assert any(e.get("partial") and e.get("steps") == ["sketch on top: rect “Base”"] for e in tools)   # … and step by step
        assert not tools[-1].get("partial") and tools[-1]["summary"] == "batch of 2 steps" and tools[-1]["input"]["ops"][1]["type"] == "extrude"
        assert len({e["id"] for e in tools}) == 1
        res = [e for e in events if e["event"] == "tool_result"]
        assert res[0]["ok"] and res[0]["brief"] == "2 steps ok" and res[0]["id"] == tools[0]["id"]
        texts = [e for e in events if e["event"] == "text"]
        assert "".join(e.get("delta", "") for e in texts) == "Made the plate." and texts[-1]["text"] == "Made the plate."
        assert kinds.index("tool_result") < kinds.index("text") < kinds.index("done")
        assert chat.session_id and chat.session_id.startswith("sess-") and not chat.running
        stored = [e["event"] for e in chat.events]                                                       # the transcript: no deltas, no partial rows
        assert stored == ["user", "tool", "tool_result", "text", "done"]
        first = [x for x in logged() if "in" in x][0]["in"]["message"]["content"]
        assert first.startswith("<anvil_context>") and 'Anvil document "T"' in first and first.rstrip().endswith("make a plate")

        del events[:]
        await cb.send(session, {"text": "again", "selection": [], "model": "fast"}, broadcast)
        await finished(chat)
        assert chat.cli.proc.pid == pid and events[-1]["event"] == "done" and events[-1]["ok"]         # same process, no restart
        second = [x for x in logged() if "in" in x][1]["in"]["message"]["content"]
        assert "exactly as you left it" in second and 'Anvil document "T"' not in second                # the summary is not sent twice
        assert len([x for x in logged() if "start" in x]) == 1

        del events[:]                                                                                    # Stop: at once, process kept
        await cb.send(session, {"text": "SLOW please", "selection": [], "model": "fast"}, broadcast)
        await asyncio.sleep(0.3)
        t0 = time.time()
        await cb.stop(session)
        assert time.time() - t0 < 1.0 and not chat.running
        assert events[-1]["event"] == "done" and events[-1].get("stopped") and not events[-1]["ok"]
        assert chat.cli.proc.pid == pid and chat.cli.alive()
        del events[:]
        await cb.send(session, {"text": "after stop", "selection": [], "model": "fast"}, broadcast)
        await finished(chat)
        assert events[-1]["ok"] and [e for e in events if e["event"] == "text"][-1]["text"] == "Made the plate."

        sid = chat.session_id                                                                            # another model: new process, same conversation
        await cb.warm(session, {"model": "balanced"})
        assert chat.cli.proc.pid != pid and chat.cli.spec["id"] == "balanced"
        a = (await started(2))[-1]["argv"]
        assert a[a.index("--resume") + 1] == sid and a[a.index("--model") + 1] == cb.model_spec("balanced")["model"]

        chat.cli.kill()                                                                                  # the process died (idle timeout, crash)
        await asyncio.wait_for(chat.cli.proc.wait(), 5)
        del events[:]
        await cb.send(session, {"text": "back", "selection": []}, broadcast)
        await finished(chat)
        assert events[-1]["ok"] and chat.session_id == sid and len([x for x in logged() if "start" in x]) == 3

        chat.cli.kill()                                                                                  # the stored conversation no longer exists
        await asyncio.wait_for(chat.cli.proc.wait(), 5)
        chat.cli, chat.session_id = None, "gone"
        del events[:]
        await cb.send(session, {"text": "fresh", "selection": []}, broadcast)
        await finished(chat)
        assert events[-1]["ok"] and chat.session_id.startswith("sess-") and not [e for e in events if e["event"] == "error"]
        fresh = [x for x in logged() if "in" in x and x["in"].get("type") == "user"][-1]["in"]["message"]["content"]
        assert 'Anvil document "T"' in fresh                                                             # a new conversation gets the summary again

        h = cb.history(session)
        assert h["available"] and [m["id"] for m in h["models"]] == ["fast", "balanced", "best"] and h["model"] == "balanced"
        await cb.reset(session)
        assert chat.cli is None and chat.events == [] and chat.session_id is None
        await asyncio.sleep(0.3)
        assert not cb._LIVE                                                                              # nothing left running

    try:
        asyncio.run(go())
    finally:
        cb._shutdown()


def test_mcp_module_is_light_to_import():
    """Listing tools must not need the CAD kernel, and the Anvil server imports this module without the MCP library."""
    import subprocess
    code = ("import sys, anvil.mcp_server as m; "
            "bad = [k for k in ('OCP', 'mcp', 'httpx', 'numpy', 'scipy', 'build123d') if k in sys.modules]; "
            "print(len(m.TOOLS), bad)")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=ROOT, timeout=60).stdout.split(" ", 1)
    assert int(out[0]) >= 20 and out[1].strip() == "[]", out
    code = "import sys, anvil.mcp_server as m; m.build_server(); print([k for k in ('OCP', 'build123d') if k in sys.modules])"
    assert subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=ROOT, timeout=60).stdout.strip() == "[]"


def test_texts_come_from_the_definitions():
    from anvil import mcp_server as ms
    defs = {"features": {
        "sketch": {"type": "sketch", "name": "Sketch", "params": []},
        "widget": {"type": "widget", "name": "Widget", "category": "Custom", "description": "Makes a widget. Second sentence.", "params": [
            {"kind": "ref", "id": "at", "label": "Where", "kinds": ["skpoint", "vertex"]},
            {"kind": "enum", "id": "style", "label": "Style", "default": "b", "options": [{"value": v, "label": v.upper()} for v in "abcdefghij"]},
            {"kind": "length", "id": "depth", "label": "Depth", "default": "10 mm", "show_if": {"style": "a"}},
            {"kind": "boolean", "id": "flip", "label": "Flip", "default": False},
            {"kind": "group", "label": "More", "params": [{"kind": "ref", "id": "scope", "label": "Scope", "kinds": ["body"], "optional": True},
                                                           {"kind": "number", "id": "n", "label": "Count", "default": 4.0}]},
            {"kind": "lookup", "id": "nut", "label": "Nut", "levels": ["standard", "size"], "default": {}},
            {"kind": "string", "id": "label", "label": "Label", "default": ""}]}}}
    ref = ms.feature_reference(defs)
    assert ref == ("- `widget` (Makes a widget): at*[skpoint/vertex], style=b|a|c|d|e|f|g|…, depth=10mm, flip=false, scope[body], n=4, "
                   "nut={standard,size}, label:text")
    d = {"name": "Doc", "path": None, "units": "in", "variables": [{"name": "w", "expr": "60 mm", "value": 60.0}], "rollback": None, "studies": [],
         "features": [{"id": f"f{i}", "type": "widget", "name": f"W{i}", "status": "ok", "params": {"style": "c" if i == 2 else "b", "n": 4.0}} for i in range(1, 31)],
         "parts": [{"id": "f1", "name": "Part 1", "volume_mm3": 10.0, "bbox": [[0, 0, 0], [1, 2, 3]], "faces": 6}]}
    full = ms.overview_text(d, defs)
    assert "units in, Z up" in full and "#w = 60 mm" in full and '  f2 widget "W2" ok — style=c' in full and '  f3 widget "W3" ok\n' in full
    assert "widget — Makes a widget. Second sentence." in full and full.count(" widget \"W") == 30
    short = ms.overview_text(d, defs, feature_types=False, max_features=12)
    assert "Feature types" not in short and short.count(" widget \"W") == 12 and "18 more features" in short
    assert '"W1"' in short and '"W30"' in short and "volume 10 mm³" in short


# --------------------------------------------------------------------------- MCP smoke test (needs the test server)
def _server_ok() -> str | None:
    try:
        defs = json.load(urllib.request.urlopen(TEST_URL + "/api/defs", timeout=3))
    except (urllib.error.URLError, OSError, ValueError):
        return f"no Anvil test server at {TEST_URL}"
    if os.path.realpath(defs.get("docs_dir", "")) == os.path.realpath(os.path.expanduser("~/Documents/Anvil")):
        return f"{TEST_URL} stores documents in the user's folder; start a test server with ANVIL_DOCS=<tmp dir>"
    return None


def run_mcp(calls):
    """Run tool calls through a real stdio MCP session; returns [(is_error, text, images)]."""
    import mcp
    from mcp import StdioServerParameters

    async def go():
        params = StdioServerParameters(command=sys.executable, args=[os.path.join(ROOT, "anvil", "mcp_server.py"), "--url", TEST_URL])
        out = []
        async with mcp.Client(params) as c:
            for name, args in calls:
                if name == "__tools__":
                    out.append((False, " ".join(t.name for t in (await c.list_tools()).tools), []))
                    continue
                if name == "__prompt__":
                    p = await c.get_prompt("anvil_guide")
                    out.append((False, p.messages[0].content.text, []))
                    continue
                r = await c.call_tool(name, args)
                text = "\n".join(b.text for b in r.content if b.type == "text")
                out.append((bool(r.is_error), text, [base64.b64decode(b.data) for b in r.content if b.type == "image"]))
        return out
    return asyncio.run(go())


PLATE = [
    {"tool": "set_variable", "name": "len", "expr": "60 mm"}, {"tool": "set_variable", "name": "wid", "expr": "40 mm"},
    {"tool": "sketch", "plane": "top", "shapes": [{"rect": {"w": "#len", "h": "#wid"}}], "name": "Plate profile"},
    {"tool": "add_feature", "type": "extrude", "params": {"profile": ["$3"], "depth": "6 mm"}, "name": "Plate"},
    {"tool": "sketch", "plane": {"kind": "face", "normal": "+z", "at": "max z"}, "name": "Hole centres",
     "shapes": [{"grid": {"nx": 2, "ny": 2, "dx": "#len - 16", "dy": "#wid - 16"}}]},
    {"tool": "add_feature", "type": "hole", "params": {"at": ["$5:points"], "size": "M4", "fit": "normal"}, "name": "M4 clearance holes"},
    {"tool": "add_feature", "type": "fillet", "params": {"edges": [{"kind": "edge", "parallel": "z", "convexity": "convex"}], "radius": "3 mm"},
     "name": "Corner fillets"},
]
PLATE_VOLUME = 60 * 40 * 6 - 4 * math.pi * 2.25 ** 2 * 6 - (4 - math.pi) * 9 * 6


def _describe():
    return json.load(urllib.request.urlopen(TEST_URL + "/api/describe?detail=brief"))


def test_mcp_smoke(tmp_path):
    why = _server_ok()
    if why:
        pytest.skip(why)
    step = tmp_path / "plate.step"
    res = run_mcp([
        ("__tools__", {}),                                                                                   # 0
        ("__prompt__", {}),                                                                                  # 1
        ("anvil_new", {"name": "mcp pytest"}),                                                               # 2
        ("anvil_batch", {"ops": PLATE}),                                                                     # 3
        ("anvil_query", {"q": {"kind": "face", "type": "cylinder", "radius": 2.25}}),                        # 4
        ("anvil_add_feature", {"type": "fillet", "params": {"edges": [{"kind": "edge", "direction": "z"}], "radius": 1}}),   # 5 bad filter
        ("anvil_add_feature", {"type": "extrude", "params": {"profile": ["f1"], "depht": 6}}),               # 6 typo
        ("anvil_add_feature", {"type": "fillet", "params": {"edges": [{"kind": "edge", "of_face": {"kind": "face", "normal": "+z", "at": "max z"}}],
                                                             "radius": "30 mm"}}),                               # 7 fails in the kernel
        ("anvil_set_variable", {"name": "len", "expr": "80 mm"}),                                            # 8
        ("anvil_get_feature", {"id": "f1"}),                                                                 # 9
        ("anvil_sketch", {"sketch_id": "f1", "dimensions": {"rect1.h": "50 mm"}}),                           # 10
        ("anvil_measure", {"refs": ["f3:p1", "f3:p4"]}),                                                     # 11
        ("anvil_mass_properties", {"material": "petg"}),                                                     # 12
        ("anvil_undo", {}),                                                                                  # 13 (back to 40 wide)
        ("anvil_overview", {}),                                                                              # 14
        ("anvil_feature_help", {"type": "extrude,hole,thread,linear_pattern,code", "topic": "queries"}),  # 15
        ("anvil_export", {"format": "step", "path": str(step)}),                                             # 16
        ("anvil_render", {"views": ["iso", "top"], "width": 640, "height": 400,
                          "highlight": [{"kind": "face", "type": "cylinder", "radius": 2.25}]}),               # 17
        ("anvil_add_feature", {"type": "extrude", "params": {"profile": ["f3"], "depth": 2}}),               # 18 no closed region
        ("anvil_feature_help", {"topic": "guide"}),                                                          # 19
    ])
    tools = res[0][1].split()
    for t in ("anvil_overview", "anvil_feature_help", "anvil_add_feature", "anvil_update_feature", "anvil_delete_feature",
              "anvil_set_variable", "anvil_batch", "anvil_undo", "anvil_sketch", "anvil_query", "anvil_measure",
              "anvil_mass_properties", "anvil_render", "anvil_export", "anvil_open", "anvil_new", "anvil_documents",
              "anvil_custom_feature", "anvil_study", "anvil_run_study"):
        assert t in tools
    assert "Modelling in Anvil" in res[1][1]
    assert not res[2][0]
    err, text, _ = res[3]
    assert not err, text
    assert "step 7 (add_feature) → $7 = f5" in text and "13971.94" in text
    assert res[4][1].startswith("4 matches") and "face:f2:" in res[4][1] and "radius 2.25" in res[4][1]
    assert res[5][0] and 'did you mean "parallel"' in res[5][1]
    assert res[6][0] and "Did you mean depth" in res[6][1]
    assert res[7][0] and "NOT ADDED" in res[7][1] and "model is unchanged" in res[7][1]
    assert not res[8][0] and "size 80 x 40 x 6" in res[8][1]
    assert "length(l1) = #len" in res[9][1] and "[rect1.h]" in res[9][1]
    assert not res[10][0] and "size 80 x 50 x 6" in res[10][1]
    assert "delta xyz (64, 24, 0)" in res[11][1]             # the grid follows #wid, not the edited sketch dimension
    assert "in PETG" in res[12][1] and "what-if" in res[12][1]
    assert not res[13][0] and "size 80 x 40 x 6" in res[13][1]
    assert "f5 fillet \"Corner fillets\" ok" in res[14][1] and "thread —" in res[14][1]
    assert "REQUIRED" in res[15][1] and "QUERIES" in res[15][1] and "anvil_add_feature(\"hole\"" in res[15][1]
    assert not res[16][0] and step.exists() and step.stat().st_size > 1000
    err, text, images = res[17]
    if err and "viewer" in text:
        pass                                           # no Chrome on this machine: rendering is unavailable, not broken
    else:
        assert not err, text
        assert images and images[0][:8] == b"\x89PNG\r\n\x1a\n" and len(images[0]) > 3000
    assert res[18][0] and "NOT ADDED" in res[18][1]
    assert "Modelling in Anvil" in res[19][1] and "## Feature types" in res[19][1] and "- `thread` (" in res[19][1]
    assert '"handles"' not in res[3][1]                # the UI's drag handles are not for the model

    d = _describe()                                    # the document really is what the tools said
    assert [f["status"] for f in d["features"]] == ["ok"] * 5
    assert d["variables"][0]["expr"] == "80 mm"
    wide = 80 * 40 * 6 - 4 * math.pi * 2.25 ** 2 * 6 - (4 - math.pi) * 9 * 6
    assert d["parts"][0]["volume_mm3"] == pytest.approx(wide, rel=1e-6)
    assert PLATE_VOLUME == pytest.approx(13971.942, abs=1e-3)


def test_mcp_references_and_side_holes():
    why = _server_ok()
    if why:
        pytest.skip(why)
    res = run_mcp([
        ("anvil_new", {"name": "mcp pytest refs"}),
        ("anvil_batch", {"ops": PLATE}),
        ("anvil_sketch", {"plane": {"kind": "face", "normal": "-y", "at": "min y"}, "shapes": [{"points": {"at": [[-20, 3], [20, 3]]}}],
                          "name": "Side holes"}),                                                         # 2 → f6
        ("anvil_add_feature", {"type": "hole", "params": {"at": ["f6:points"], "size": "M3", "fit": "tap", "end": "blind", "depth": "5 mm"},
                               "name": "Tapped holes"}),                                                                              # 3
        ("anvil_sketch", {"plane": {"kind": "face", "normal": "+z", "at": "max z"}, "shapes": [{"circle": {"d": 12}}], "name": "Pocket"}),  # 4 → f8
        ("anvil_add_feature", {"type": "extrude", "params": {"profile": ["f8"], "op": "remove", "depth": 2}}),                       # 5 into the part
        ("anvil_update_feature", {"id": "f9", "params": {"depth": "3 mm"}}),                                                        # 6
        ("anvil_add_feature", {"type": "hole", "params": {"at": ["f2"], "size": "M3"}}),                                            # 7 wrong kind
        ("anvil_add_feature", {"type": "hole", "params": {"at": ["f3:nope"], "size": "M3"}}),                                       # 8
        ("anvil_add_feature", {"type": "hole", "params": {"at": ["f3:p1"], "size": "M7"}}),                                         # 9 bad enum
        ("anvil_query", {"q": {"kind": "face", "normal": "-y", "at": "min y"}}),                                                    # 10
        ("anvil_delete_feature", {"id": "f8"}),                                                                                    # 11 breaks f9
        ("anvil_undo", {}),                                                                                                        # 12
    ])
    for i in (0, 1, 2, 3, 4, 5, 6, 10, 11, 12):
        assert not res[i][0], (i, res[i][1])
    assert "u=+x, v=+z, normal -y" in res[2][1] and "p1 (-20, -20, 3)" in res[2][1]
    assert "f7 hole \"Tapped holes\": ok" in res[3][1] and "~ f2" in res[3][1]
    assert "(-226.19" in res[5][1] and "reversed automatically" in res[5][1]     # π·6²·2 removed: a cut on a face goes into the part
    assert "(-113.09" in res[6][1] and "Updated." in res[6][1]                   # 1 mm deeper
    assert res[7][0] and "is a part" in res[7][1]
    assert res[8][0] and "no entity \"nope\"" in res[8][1]
    assert res[9][0] and "not an option" in res[9][1] and "M4" in res[9][1]
    assert "uv: u=+x v=+z @ (0, -20, 0)" in res[10][1]
    assert "Other features affected" in res[11][1] and "f9" in res[11][1]
    d = _describe()
    assert all(f["status"] == "ok" for f in d["features"]) and len(d["features"]) == 9


def test_mcp_assembly_tools():
    """Insert, mate by queries, move a mate, check: through a real MCP session, then against the document itself."""
    why = _server_ok()
    if why:
        pytest.skip(why)
    prim = lambda **p: {"tool": "add_feature", "type": "primitive", "params": p}        # noqa: E731
    res = run_mcp([
        ("anvil_new", {"name": "mcp pytest asm"}),                                                                  # 0
        ("anvil_batch", {"ops": [prim(shape="box", x="60 mm", y="40 mm", z="6 mm", op="new"),
                                 prim(shape="cylinder", dia="10 mm", height="6 mm", px="15 mm", op="remove"),
                                 prim(shape="cylinder", dia="10 mm", height="30 mm", px="80 mm", op="new"),
                                 prim(shape="box", x="20 mm", y="20 mm", z="12 mm", py="60 mm", op="new")]}),           # 1
        ("anvil_assembly", {}),                                                                                     # 2 no assembly yet
        ("anvil_insert", {"parts": ["f1"], "fixed": True}),                                                         # 3 makes asm1
        ("anvil_insert", {"parts": ["f3", "Part 3"]}),                                                              # 4 by id and by name
        ("anvil_mate", {"type": "revolute", "a": {"inst": "i2", "face": {"type": "cylinder"}},
                        "b": {"inst": "i1", "edge": {"type": "circle", "at": "max z"}}, "limits": {"min": "-90 deg", "max": "90 deg"}}),   # 5
        ("anvil_mate", {"type": "fastened", "a": {"inst": "i3", "face": {"normal": "-z"}}, "b": {"inst": "i1", "face": {"normal": "+z"}},
                        "flip": True, "offset": {"x": "14 mm"}, "name": "Block on plate"}),                           # 6
        ("anvil_mate", {"id": "m4", "value": "45 deg"}),                                                            # 7
        ("anvil_assembly", {}),                                                                                     # 8
        ("anvil_assembly", {"show": "interference"}),                                                               # 9
        ("anvil_assembly", {"show": "mass"}),                                                                       # 10
        ("anvil_assembly", {"show": "bom"}),                                                                        # 11
        ("anvil_assembly", {"show": "faces", "instance": "i2"}),                                                    # 12
        ("anvil_mate", {"type": "slider", "a": {"inst": "i3", "face": {"type": "sphere"}}, "b": "origin"}),         # 13 nothing matches
        ("anvil_mate", {"type": "revolute", "a": {"inst": "i2", "face": {"typ": "cylinder"}}, "b": "origin"}),      # 14 bad filter
        ("anvil_op", {"op": "asm_add_connector", "args": {"conn": "front", "name": "Datum"}}),                      # 15
        ("anvil_overview", {"feature_types": False}),                                                               # 16
        ("anvil_mate", {"id": "m5", "delete": True}),                                                               # 17
        ("anvil_feature_help", {"topic": "assembly"}),                                                              # 18
        ("__tools__", {}),                                                                                          # 19
    ])
    for i in (0, 1, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 15, 16, 17, 18):
        assert not res[i][0], (i, res[i][1])
    assert res[2][0] and "no Assembly tab yet" in res[2][1]
    assert res[3][1].startswith("Inserted i1 into asm1.") and "i1 \"Part 1 <1>\" part f1 of ps1 — fixed" in res[3][1]
    assert res[4][1].startswith("Inserted i2, i3 into asm1.")
    assert res[5][1].startswith("Added m4 revolute \"Revolute 1\": i2 cylinder face → i1 edge, rz 0°") and "— ok" in res[5][1].split("\n")[0]
    assert "i2 \"Part 2 <1>\" part f3 of ps1 — 1 DOF — at (-65, 0, -9)" in res[5][1]              # the pin went into the hole
    assert res[6][1].startswith("Added m5 fastened \"Block on plate\"") and "flipped" in res[6][1].split("\n")[0]
    assert res[7][1].startswith("Moved m4 revolute") and "rz 45°" in res[7][1].split("\n")[0]
    assert "3 instances, 2 mate features, 1 degrees of freedom" in res[8][1] and "turned 45° about (0, 0, 1)" in res[8][1]
    assert "Interfering parts" in res[9][1] and "i2" in res[9][1] and "i3" in res[9][1] and "i1" not in res[9][1]     # the block sits where the pin sticks out; the pin fits its hole
    assert "3 parts, volume" in res[10][1] and "no materials set" in res[10][1]
    assert "Part 1 × 1" in res[11][1] and "Part 3 × 1" in res[11][1]
    assert "3 faces of i2" in res[12][1] and "cylinder" in res[12][1] and "radius 5" in res[12][1]
    assert res[13][0] and "matches nothing" in res[13][1]
    assert res[14][0] and "unknown filter typ" in res[14][1]
    assert "asm_add_connector done" in res[15][1] and "Mate connectors: c6 \"Datum\" on origin" in res[15][1]
    assert "Open tab: Assembly \"Assembly 1\" (asm1)." in res[16][1] and "Mate features:" in res[16][1] and "f3 primitive" in res[16][1]
    assert res[17][1].startswith("Deleted m5.") and "Block on plate" not in res[17][1]
    assert "ASSEMBLIES" in res[18][1] and "asm_replicate" in res[18][1]
    assert all(t in res[19][1].split() for t in ("anvil_assembly", "anvil_insert", "anvil_mate"))
    st = json.load(urllib.request.urlopen(TEST_URL + "/api/state"))
    assert st["active"] == "asm1" and [m["status"] for m in st["assembly"]["mates"]] == ["ok"]
    pin = next(b for b in st["bodies"] if b["id"] == "i2")["matrix"]
    c, s = math.cos(math.radians(45)), math.sin(math.radians(45))
    assert pin[0] == pytest.approx(c, abs=1e-9) and pin[4] == pytest.approx(s, abs=1e-9)                # turned 45 degrees about Z
    mid = [pin[0] * 80 + pin[3], pin[4] * 80 + pin[7], 15 + pin[11]]                                    # the middle of the pin's axis
    assert mid == pytest.approx([15, 0, 6], abs=1e-6)                                                   # ... is on the hole's top rim centre


def test_overview_names_the_open_tab():
    from anvil import mcp_server as ms
    d = {"name": "x", "path": None, "units": "mm", "variables": [], "features": [], "parts": [],
         "workspace": "Open tab: Assembly \"A\" (asm1).\nAssembly \"A\" (asm1): 0 instances, 0 mate features, 0 degrees of freedom"}
    text = ms.overview_text(d, {"features": {}}, feature_types=False)
    assert text.split("\n")[1] == "Open tab: Assembly \"A\" (asm1)." and "0 instances" in text
    assert "Open tab" not in ms.overview_text({k: v for k, v in d.items() if k != "workspace"}, {"features": {}}, feature_types=False)
