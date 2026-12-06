"""Assemblies: instances of parts from Part Studios (and of other assemblies), positioned by mates.

The server calls into this package for everything that concerns an Assembly tab (see docs/assembly.md):

    new_assembly() -> dict                      content of a new Assembly tab (merged into the tab dict)
    snapshot(session, tab) -> dict              merged into the UI state while the tab is showing; contains
                                                "bodies" (what the viewport draws, one entry per part, each with a
                                                "matrix": 16 numbers, row-major world transform) and "assembly"
    op(session, tab, name, args) -> dict        document operations whose name starts with "asm_"
    resolve_body(session, tab, bid) -> Body     the kernel Body behind a drawn body id (for meshes / measuring)
    live(session, request) -> dict              no document change: dragging, driving a mate, queries (POST /api/assembly)
    claude_summary(session) -> str              the open tab and, in an assembly, what is in it (for the Claude panel)

Modules: solver.py (numeric rigid-body solver), connectors.py (mate connector frames that follow the part),
model.py (data model, operations, snapshot), tools.py (insert sources, interference, mass, BOM, measure, export,
the text descriptions Claude reads).
"""
from __future__ import annotations

import math
import time

from ..document import DocError
from . import model as _m
from . import tools as _t
from .model import new_assembly, snapshot, resolve_body      # noqa: F401  (the server's hooks)
from .solver import MATE_ROWS, VALUE_ROW                      # noqa: F401
from .tools import claude_summary                             # noqa: F401


def op(session, tab: dict, name: str, args: dict) -> dict:
    """One assembly document operation (see docs/assembly.md for the list).  Every change is one undo step, except
    when args carry "live": true (the follow-up edits of a dialog that is still open)."""
    return _m.op(session, tab, name, args or {})


def _tab(session, req: dict) -> dict:
    if req.get("tab"):
        tab = next((t for t in session.doc.tabs if req["tab"] in (t["id"], t["name"])), None)
    else:
        tab = session.active_assembly()
        if tab is None and req.get("any"):                    # (Claude's tools: the first assembly when none is showing)
            tab = next((t for t in session.doc.tabs if t["type"] == "assembly"), None)
    if tab is None or tab.get("type") != "assembly":
        raise DocError("there is no such Assembly tab" if req.get("tab") else "open an Assembly tab first")
    return tab


def _poses_json(poses: dict) -> dict:
    return {iid: _m.flat(M) for iid, M in poses.items()}


def live(session, req: dict) -> dict:
    """Things the UI needs many times a second or that do not change the document.

    {"action": "drag_start", "inst", "point": [x,y,z]}      grab a point of a part -> {"movable", "reason"}
    {"action": "drag", "origin": [..], "dir": [..]}         pull the grabbed point toward the cursor ray -> {"T": {part: 16}};
                                                            "interference": true adds the pairs that overlap now
    {"action": "drag_cancel"}
        (keep the result with the document operation asm_drag_commit)
    {"action": "drive", "mate", "value", "component"?}      show a mate at a value (deg / mm) -> {"T": {...}}; "reset": true
                                                            starts again from the stored poses
    {"action": "sources", "doc"?}                           Part Studios, parts, configurations and assemblies that can be inserted
    {"action": "measure", "items": [{"body", "kind", "index"}]}     sizes of one thing, distance / angle between two (world)
    {"action": "interference"} / {"action": "mass"} / {"action": "bom", "flat"?, "csv"?} / {"action": "export", "format", "path"?}
    {"action": "describe"} / {"action": "summary"}          text for Claude
    {"action": "find", "inst", "kind", "q"}                 run a face / edge query on an instance's part
    {"action": "tab"}                                       which assembly a request means -> {"id", "name", "showing"}
    Every action takes "tab" (an Assembly tab's id or name; default the one showing) and "any": true (when none is
    showing, the first assembly of the document).
    """
    act = req.get("action")
    with session.lock:
        if act == "sources":
            return _t.sources(session, req.get("doc"), req.get("tab"))
        if act == "summary":
            return {"text": _t.claude_summary(session)}
        tab = _tab(session, req)
        cache = _m._cache(session)
        if act == "tab":
            return {"id": tab["id"], "name": tab.get("name"), "showing": session.doc.data.get("active") == tab["id"]}
        if act == "drag_start":
            summary = _m.solve_tab(session, tab)
            cache["live"] = None
            full = _m.build(session, tab)
            nid = full.node_of(req["inst"])
            if nid is None:
                raise DocError(f"no instance '{req['inst']}'")
            top = _m.instance(tab, full.nodes[nid].top)
            if full.cluster[nid] in full.fixed:
                return {"movable": False, "reason": "fixed" if top.get("fixed") else "grouped with a fixed instance"}
            if summary["instances"].get(nid, {}).get("motion", 6) == 0:
                return {"movable": False, "reason": "fully constrained"}
            prob = _m.build(session, tab, free_only=_m.component(tab, full, nid))
            prob.system.drag_begin(prob.cluster[nid], req["point"])
            cache["live"] = {"tab": tab.get("id"), "kind": "drag", "prob": prob, "key": _m._key(session, tab), "grab": nid}
            return {"movable": True, "dof": summary["instances"].get(nid, {}).get("dof"), "bodies": prob.system.n}
        if act == "drag":
            lv = cache.get("live")
            if not lv or lv.get("kind") != "drag" or lv.get("tab") != tab.get("id"):
                return {"T": {}}
            t0 = time.perf_counter()
            prob = lv["prob"]
            rep = prob.system.drag(req["origin"], req["dir"])
            out = {"T": _poses_json(prob.moved()), "ok": rep["ok"], "ms": round((time.perf_counter() - t0) * 1e3, 3),
                   "values": _values(tab, rep), "seq": req.get("seq")}
            if req.get("interference"):
                moved = set(prob.moved())
                out["interference"] = _t.interference(session, tab, poses=prob.part_poses(), involving=moved, quick=True)["pairs"]
            return out
        if act == "drag_cancel":
            cache["live"] = None
            return {"ok": True}
        if act == "drive":
            m = _m.mate(tab, req["mate"])
            comps = _m.free_comps(m["type"]) if _m.is_joint(m) else []
            comp = req.get("component") or (comps[0] if comps else None)
            if comp not in comps:
                raise DocError("this mate has no value to drive")
            row = _m.COMP_ROW[comp]
            v = want = math.radians(float(req["value"])) if row >= 3 else float(req["value"])
            lo, hi = _m.mate_limits(session, m).get(row, (None, None))             # a driven value stays inside the limits
            v = v if lo is None else max(v, lo)
            v = v if hi is None else min(v, hi)
            lv = cache.get("live")
            key = _m._key(session, tab)
            if req.get("reset") or not lv or lv.get("kind") != "drive" or lv.get("mate") != (m["id"], row) or lv.get("key") != key:
                _m.solve_tab(session, tab)
                key = _m._key(session, tab)
                prob = _m.build(session, tab, drive={m["id"]: {row: v}})
                lv = cache["live"] = {"tab": tab.get("id"), "kind": "drive", "mate": (m["id"], row), "prob": prob, "key": key}
            prob = lv["prob"]
            k = prob.system.mate_ids.index(m["id"]) if m["id"] in prob.system.mate_ids else None
            if k is None:
                raise DocError("this mate is not active")
            prob.system.target[k, row] = v
            rep = prob.system.solve()
            return {"T": _poses_json(prob.moved()), "ok": rep["ok"] and abs(v - want) < 1e-12, "values": _values(tab, rep), "seq": req.get("seq")}
        if act == "interference":
            return _t.interference(session, tab, req.get("ids"))
        if act == "mass":
            return _t.mass(session, tab, req.get("ids"))
        if act == "bom":
            return _t.bom(session, tab, flat=req.get("flat", True), csv_path=req.get("path") if req.get("csv") else None, csv=bool(req.get("csv")))
        if act == "measure":
            return _t.measure(session, tab, req.get("items") or [])
        if act == "describe":
            return {"text": _t.describe(session, tab, detail=req.get("detail", "normal"))}
        if act == "find":
            return _t.find(session, tab, req["inst"], req.get("kind", "face"), req.get("q") or {}, int(req.get("limit", 12)))
        if act == "export":
            return {"path": _t.export(session, tab, req.get("format", "step"), req.get("path"), req.get("ids"))}
        if act == "solve":
            return {k: v for k, v in _m.solve_tab(session, tab, force=bool(req.get("force"))).items() if k not in ("mates", "instances", "connectors")}
    raise DocError(f"unknown assembly action '{act}'")


def _values(tab: dict, rep: dict) -> dict:
    """Free values of the mates as they are now: the main one per mate ({mate: value}), and under "all" every one."""
    out, every = {}, {}
    for m in tab.get("mates", []):
        r = rep["mates"].get(m["id"])
        if r is not None and r.get("values") is not None:
            v, _ = _m.mate_value(m, r["values"])
            if v is not None:
                out[m["id"]] = v
            vals = _m.mate_values(m, r["values"])
            if len(vals) > 1:
                every[m["id"]] = vals
    if every:
        out["_all"] = every
    return out
