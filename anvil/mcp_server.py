"""Anvil MCP server: lets Claude model, inspect, render, simulate and export in a running Anvil.

    ~/anvil/.venv/bin/python -m anvil.mcp_server [--url http://127.0.0.1:8150]        (from ~/anvil)
    ~/anvil/.venv/bin/python ~/anvil/anvil/mcp_server.py [--url ...]                  (from anywhere)

Speaks MCP over stdio and talks to the Anvil server over HTTP (`--url` or the `ANVIL_URL` environment variable).
When no server answers on a local URL it starts one (`python -m anvil --no-browser --port <port>`, detached), so
Claude can always work.  Everything goes through the same HTTP API the web UI uses, so an open Anvil window follows
along live and every change is an ordinary undo step.

The tools are written for a model that cannot click: few tools, compact text answers, references given as short
strings ("f3", "f3:p1", "face:f2:0") or semantic queries, errors that say what was wrong and what is accepted.
"""
from __future__ import annotations

import argparse
import asyncio
import copy
import difflib
import functools
import io
import json
import logging
import os
import re
import subprocess
import sys
import time
from urllib.parse import urlparse

if __package__ in (None, ""):
    # run as a file (python /path/to/anvil/mcp_server.py), which is how MCP clients launch it from any directory:
    # make the package importable and keep this folder's modules from shadowing top-level imports
    _here = os.path.dirname(os.path.abspath(__file__))
    sys.path[:] = [p for p in sys.path if os.path.abspath(p or ".") != _here]
    sys.path.insert(0, os.path.dirname(_here))
    __package__ = "anvil"
    __import__("anvil")

from . import sketch_macros, units
from .feature import visible as spec_visible

# The MCP library and httpx are imported only when the server really serves (`build_server`, `Api.client`): they cost
# about half a second, and the Anvil server imports this module just for its text helpers (overview, feature reference).


class ToolError(Exception):
    """A failure the model should read (turned into the MCP library's ToolError where a tool is called)."""

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
GUIDE_PATH = os.path.join(HERE, "claude_prompt.md")
DEFAULT_URL = "http://127.0.0.1:8150"

INSTRUCTIONS = (
    "Anvil is a local parametric CAD app (feature tree, constrained sketches, expressions with #variables, FEA). "
    "These tools drive the running app: what you build appears live in the user's Anvil window. Units are mm, Z is up. "
    "Before modelling for the first time in a session call anvil_feature_help(topic=\"guide\") once: it returns the "
    "workflow, the reference syntax, recipes and every feature type with its parameters. anvil_overview shows the open "
    "document. Build a whole part with one anvil_batch where you can, and judge the result from what the tools answer "
    "(status, volume and size change); anvil_render takes seconds, so use it when you need to see the shape or the user "
    "asks for a picture."
)
# The in-app panel puts the guide, the feature reference and the open document in the conversation itself.
PANEL = os.environ.get("ANVIL_PANEL") == "1"
PANEL_INSTRUCTIONS = "Tools of the Anvil CAD app this chat is part of. How to use them is in the system prompt."


def guide_text() -> str:
    try:
        with open(GUIDE_PATH, encoding="utf-8") as f:
            text = f.read()
    except OSError:
        return "The Anvil guide file is missing (anvil/claude_prompt.md)."
    try:                                   # notes for local features that are not part of the repository
        with open(GUIDE_PATH.replace(".md", ".local.md"), encoding="utf-8") as f:
            text += "\n" + f.read()
    except OSError:
        pass
    return text


# =========================================================================== formatting helpers
def _n(x, nd=3) -> str:
    if x is None:
        return "?"
    try:
        s = f"{float(x):.{nd}f}".rstrip("0").rstrip(".")
    except (TypeError, ValueError):
        return str(x)
    return "0" if s in ("-0", "") else s


def _vec(v, nd=3) -> str:
    return "(" + ", ".join(_n(c, nd) for c in v) + ")"


_AXES = {(1, 0, 0): "+x", (-1, 0, 0): "-x", (0, 1, 0): "+y", (0, -1, 0): "-y", (0, 0, 1): "+z", (0, 0, -1): "-z"}


def _dir(v) -> str:
    if v is None:
        return "?"
    key = tuple(int(round(c)) if abs(c - round(c)) < 1e-6 else None for c in v)
    return _AXES.get(key) or _vec(v, 4)


def _cross(a, b):
    return [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]]


def _unit(a):
    m = sum(c * c for c in a) ** 0.5 or 1.0
    return [c / m for c in a]


def face_frame(c, n):
    """The sketch frame Anvil uses on a planar face (engine.plane_from_face): origin, u axis, v axis."""
    n = _unit(n)
    d = sum(ci * ni for ci, ni in zip(c, n))
    origin = [d * ni for ni in n]
    u = [1.0, 0.0, 0.0] if abs(n[2]) > 0.999 else _unit(_cross([0, 0, 1.0], n))
    return origin, u, _cross(n, u)


def _size(bb) -> str:
    return " x ".join(_n(bb[1][i] - bb[0][i]) for i in range(3))


def _part_line(p: dict) -> str:
    bb = p["bbox"]
    s = (f"{p['id']} \"{p['name']}\": volume {_n(p['volume_mm3'])} mm³, size {_size(bb)} mm, "
         f"x[{_n(bb[0][0])}..{_n(bb[1][0])}] y[{_n(bb[0][1])}..{_n(bb[1][1])}] z[{_n(bb[0][2])}..{_n(bb[1][2])}], {p['faces']} faces")
    if p.get("material"):
        s += f", {p['material']}"
    tags = [k for k, v in (p.get("tags") or {}).items() if v and k != "material"]
    if tags:
        s += f" [{', '.join(tags)}]"
    return s


def _parts_delta(before: dict | None, after: dict) -> str:
    a = {p["id"]: p for p in after.get("parts", [])}
    if before is None:
        return "Parts:\n" + ("\n".join("  " + _part_line(p) for p in a.values()) if a else "  (none yet)")
    b = {p["id"]: p for p in before.get("parts", [])}
    lines = []
    for pid, p in a.items():
        if pid not in b:
            lines.append("  + new part " + _part_line(p))
        else:
            o = b[pid]
            dv = p["volume_mm3"] - o["volume_mm3"]
            moved = any(abs(x - y) > 1e-6 for i in (0, 1) for x, y in zip(p["bbox"][i], o["bbox"][i]))
            if abs(dv) > 1e-6 or moved or p["faces"] != o["faces"]:
                lines.append(f"  ~ {pid} \"{p['name']}\": volume {_n(o['volume_mm3'])} → {_n(p['volume_mm3'])} mm³ ({'+' if dv >= 0 else ''}{_n(dv)}), "
                             f"size {_size(p['bbox'])} mm, {p['faces']} faces")
    for pid, p in b.items():
        if pid not in a:
            lines.append(f"  - part {pid} \"{p['name']}\" is gone")
    if not lines:
        return "Model: no change to the parts" + ("" if a else " (there are no parts yet)") + "."
    return "Model change:\n" + "\n".join(lines)


def _status_line(f: dict, res: dict | None) -> str:
    res = res or {}
    st = res.get("status", "?")
    s = f"{f['id']} {f['type']} \"{f['name']}\": {st.upper() if st in ('error', 'warn') else st}"
    if res.get("message"):
        s += f" — {res['message']}"
    if st == "error" and res.get("param"):
        s += f" (parameter \"{res['param']}\")"
    return s


def _cond_text(cond) -> str:
    if not cond:
        return ""
    if isinstance(cond, list):
        return " or ".join(_cond_text(c) for c in cond)
    parts = []
    for k, v in cond.items():
        if k == "not":
            parts.append(f"not ({_cond_text(v)})")
        elif isinstance(v, (list, tuple)):
            parts.append(f"{k} is " + "/".join(str(x) for x in v))
        else:
            parts.append(f"{k}={json.dumps(v) if isinstance(v, bool) else v}")
    return ", ".join(parts)


def flat_params(params: list) -> list:
    out = []

    def walk(ps, group=None, cond=None):
        for p in ps:
            if p.get("kind") == "group":
                walk(p["params"], p.get("label"), p.get("show_if") or cond)
            else:
                q = dict(p)
                if group:
                    q["_group"] = group
                if cond and not q.get("show_if"):
                    q["_group_if"] = cond
                out.append(q)
    walk(params)
    return out


# =========================================================================== texts built from the server's definitions
def feature_reference(defs: dict) -> str:
    """Every feature type on one line with its parameters and defaults (from /api/defs, so new and custom types appear
    by themselves).  `*` = required; `[a/b]` = takes references to those kinds; `x=a|b|c` = options, default first."""
    def short(v):
        if isinstance(v, bool):
            return "true" if v else "false"
        if isinstance(v, float) and v == int(v):
            v = int(v)
        return str(v).replace(" mm", "mm").replace(" deg", "deg")

    lines = []
    for t, fd in (defs.get("features") or {}).items():
        if t == "sketch":
            continue                                        # drawn with anvil_sketch
        bits = []
        for p in flat_params(fd.get("params", [])):
            if "id" not in p:
                continue
            k, i = p.get("kind"), p["id"]
            if k == "ref":
                need = "" if (p.get("optional") or p.get("show_if") or p.get("_group_if")) else "*"
                bits.append(f"{i}{need}[{'/'.join(p.get('kinds', []))}]")
            elif k == "enum":
                opts = [str(o["value"]) for o in p.get("options", [])]
                d = str(p.get("default"))
                rest = [o for o in opts if o != d]
                bits.append(f"{i}=" + "|".join([d] + rest[:6] + (["…"] if len(rest) > 6 else [])))
            elif k == "lookup":
                bits.append(f"{i}={{{','.join(p.get('levels', []))}}}")
            elif k == "features":
                bits.append(f"{i}[feature ids]")
            elif k == "string":
                bits.append(f"{i}:text")
            elif k == "json":
                continue
            else:
                bits.append(f"{i}={short(p.get('default'))}")
        desc = (fd.get("description") or fd.get("name") or "").split("\n")[0].split(". ")[0].rstrip(".")
        lines.append(f"- `{t}` ({desc}): " + ", ".join(bits))
    return "\n".join(lines)


REFERENCE_HEAD = ("## Feature types\n"
                  "Parameters of `anvil_add_feature(type, params)`, read from this Anvil's feature definitions. `*` = required, "
                  "`[kinds]` = a list of references of those kinds, `a|b|c` = options (default first), other values are the "
                  "defaults. Give only what differs from the defaults. Some parameters only apply with certain options: "
                  "`anvil_feature_help(type)` has the conditions, the meaning of each parameter and worked examples.\n")


def overview_text(d: dict, defs: dict, feature_types: bool = True, max_features: int = 0) -> str:
    """The document at a glance, from /api/describe (detail normal) and /api/defs.  `max_features` > 0 shortens a long
    feature list to its first few and its last ones (the panel sends this with every message)."""
    units_ = d.get("units") or "mm"
    out = [f"Anvil document \"{d['name']}\" — {d.get('path') or 'not saved yet'} — units {units_}, Z up"]
    if d.get("workspace"):                    # the open tab and, in an assembly, what is in it (anvil.assembly.claude_summary)
        out.append(d["workspace"])
    if d.get("variables"):
        out.append("Variables: " + "; ".join(
            f"#{v['name']} = {v['expr']}" + (f" (= {_n(v['value'])})" if v.get("value") is not None and _n(v["value"]) not in str(v["expr"]) else "")
            + ("" if v.get("value") is not None else " (ERROR: cannot be evaluated)") for v in d["variables"]))
    else:
        out.append("Variables: none")
    feats = d.get("features") or []
    if feats:
        out.append("Features (in rebuild order):")
        rows = []
        for f in feats:
            fd = defs["features"].get(f["type"], {})
            dflt = {p["id"]: p.get("default") for p in flat_params(fd.get("params", [])) if "id" in p}
            st = f["status"]
            s = f"  {f['id']} {f['type']} \"{f['name']}\" {st.upper() if st in ('error', 'warn') else st}"
            if f.get("message"):
                s += f" — {f['message']}"
            p = f.get("params") or {}
            if f["type"] == "sketch":
                pl = p.get("plane") or []
                ents = p.get("entities") or {}
                bits = [f"on {pl[0] if pl and isinstance(pl[0], str) else (_brief(pl[0]) if pl else '?')}",
                        ", ".join(f"{n} {k}{'s' if n != 1 else ''}" for k, n in ents.items()) or "empty"]
                if f.get("dof") is not None:
                    bits.append("fully constrained" if f["dof"] == 0 else f"dof {f['dof']}")
                if f.get("regions"):
                    bits.append("regions " + ", ".join(f["regions"][:6]) + (" …" if len(f["regions"]) > 6 else ""))
                s += " — " + "; ".join(bits)
            else:
                shown = []
                for k, v in p.items():
                    if k in dflt and v == dflt[k]:
                        continue
                    if isinstance(v, list):
                        if not v:
                            continue
                        v = "[" + ", ".join(_brief(x) for x in v[:6]) + (f", … {len(v) - 6} more" if len(v) > 6 else "") + "]"
                    elif isinstance(v, (dict, bool)):
                        v = json.dumps(v)
                    shown.append(f"{k}={v}")
                if shown:
                    s += " — " + ", ".join(shown)
            rows.append(s)
        if max_features and len(rows) > max_features:
            head = max(3, max_features // 6)
            rows = rows[:head] + [f"  … {len(rows) - max_features} more features (anvil_overview lists them all) …"] + rows[-(max_features - head):]
        out.extend(rows)
    else:
        out.append("Features: none (an empty document)")
    if d.get("rollback") is not None:
        out.append(f"Rolled back: only the first {d['rollback']} feature(s) are built.")
    out.append("Parts:" if d.get("parts") else "Parts: none")
    out.extend("  " + _part_line(p) for p in d.get("parts") or [])
    if d.get("studies"):
        out.append("Studies: " + "; ".join(f"{s['id']} {s.get('type')} \"{s.get('name')}\"" for s in d["studies"]))
    if feature_types:
        cats = {}
        for t, fd in defs["features"].items():
            cats.setdefault(fd.get("category", "Custom"), []).append(f"{t} — {(fd.get('description') or fd.get('name') or '').split(chr(10))[0]}")
        out.append("Feature types (details: anvil_feature_help(type)):")
        for c, items in cats.items():
            out.append(f"  [{c}]")
            out.extend("    " + i for i in items)
    return "\n".join(out)


# =========================================================================== help texts
QUERY_KEYS = {
    "t", "kind", "body", "made_by", "created_by", "created_by_all", "role", "name", "type", "normal", "parallel",
    "perpendicular", "radius", "length", "area", "convexity", "of_face", "near", "at", "inside", "count", "tol",
}
QUERY_FOR = {
    "face": {"created_by", "created_by_all", "role", "name", "type", "normal", "parallel", "perpendicular", "radius", "area"},
    "edge": {"created_by", "created_by_all", "role", "name", "type", "parallel", "perpendicular", "radius", "length", "convexity", "of_face"},
    "vertex": {"of_face"},
    "body": set(),
}
QUERY_COMMON = {"t", "kind", "body", "made_by", "near", "at", "inside", "count", "tol"}

ASSEMBLY_HELP = """ASSEMBLIES — an Assembly tab holds instances of parts (and of other assemblies) and the mates that place them.

anvil_insert(parts) puts parts in; anvil_mate(type, a, b) joins two instances; anvil_assembly() shows the result
(positions, mate status, free values, degrees of freedom). Instance ids are i1, i2…; a part inside a sub-assembly
instance is "i3.i1". Fix one instance (anvil_insert(..., fixed=true)) or mate it to "origin" so the rest has a ground.

Connectors (a = the part that moves, b = the reference):
  {"inst": "i2", "face": {"type": "cylinder"}}                 the axis of that cylinder (a pin, a hole wall)
  {"inst": "i1", "edge": {"type": "circle", "at": "max z"}}    the centre of a hole's rim, Z along the hole
  {"inst": "i1", "face": {"normal": "+z"}}                     the centre of a flat face, Z = its outward normal
  {"inst": "i1", "face": {...}, "vertex": {"near": [x,y,z]}}   a corner;  "edge": {...} the middle of a straight edge
  {"inst": "i1", "origin": [x,y,z], "axis": [x,y,z]}           a point given in the part's own coordinates
  "origin" | "top" | "front" | "right"                         the assembly origin / its default planes;  "c4" an explicit connector
Queries use the filters of anvil_feature_help(topic="queries") in the PART's own coordinates (as in its Part Studio),
whatever way the instance is turned; anvil_assembly(show="faces", instance="i2") lists a part's faces and edges.

Mate types: fastened (no motion), revolute (turn about Z), slider (slide along Z), cylindrical (both), planar,
ball, parallel, pin_slot; tangent (a, b = {"inst", "face"}: flat / cylindrical / spherical faces touching);
width ({"inst", "face", "face2"} on each side: a tab centred in a slot).
The connector Z axes are aligned. Two flat faces therefore start on top of each other looking the same way: pass
flip=true to seat them face to face. offset {"x","y","z","rz"} is in b's frame; limits {"min","max"} (+ "rz": {...}
for the angle of a cylindrical mate); value moves the mate there ("30 deg", "5 mm") and leaves it free.

Other operations go through anvil_op(op, args) (add "tab": "<assembly id>" when it is not the tab showing):
  asm_update_instance {id | ids, fixed?, name?, visible?, config?, flexible?}     asm_delete {ids}  (instances, mates, …)
  asm_move {id, translate: [dx,dy,dz]}    asm_duplicate {ids}    asm_group {instances}    asm_set_value {id, value, component?}
  asm_add_relation {type: gear|rack_pinion|screw|linear, mates: [m1, m2], ratio | travel | pitch, reverse?}
  asm_pattern {type: linear|circular, instances, dir | axis: "x"…"-z" or a connector, spacing, count, angle?}
  asm_replicate {instance}      (copies a mated screw onto every hole like the one it sits in)
  asm_add_connector {conn, name?, move?: {x,y,z,rx,ry,rz}, flip?}     asm_save_position {name}    asm_apply_position {id}
"""

TOPICS = {
    "references": """REFERENCES — how a parameter of kind "refs" points at geometry.  Always a list; each item is one of:

Short strings (converted for you):
  "top" | "front" | "right"        the standard planes (top = XY at z=0, front = XZ, right = YZ)
  "x" | "y" | "z"                  the standard axes
  "f3"                             the sketch, part, plane or axis with that id (whatever the parameter accepts;
                                   for a parameter that takes points, "f3" means every free point of sketch f3)
  "f3:p1"  "f3:l2"  "f3:c1"        one point / line / circle of sketch f3
  "f3:points"                      every free-standing point of sketch f3 (hole and nut locations)
  "f3:region:KEY"                  one closed region of sketch f3 (keys are listed when a sketch is made)
  "face:f2:4" "edge:f2:7" "vertex:f2:0"   handles printed by anvil_query (valid for the current model; they are
                                   stored as persistent references that find the face again after edits)
Objects:
  {"kind": "edge", "parallel": "z", ...}   a QUERY, re-evaluated on every rebuild (see topic "queries").  Prefer
                                   queries for fillets, chamfers, shells and sketch planes: they keep working when
                                   dimensions change.
  {"t": "face", ...} etc.          full persistent references, as returned by the app (pass them through unchanged)

Part ids are the id of the feature that created the part ("f2"); extra parts from one feature are "f2.1", "f2.2".
Face names are "<feature id>/<role>": extrude gives f2/start, f2/end, f2/side/<sketch line id>; holes f8/hole,
f8/cbore; fillets f5/fillet.  Queries can use them: {"kind":"face","created_by":"f2","role":"end"}.""",

    "queries": """QUERIES — select faces / edges / vertices / parts by meaning.  Usable anywhere a reference is, and in
anvil_query to look before you use them.  {"kind": "face" | "edge" | "vertex" | "body", ...filters}  (all filters AND):

  body: "f2" | ["f2","f4"]      only these parts                 made_by: "f4"     parts created by that feature
  created_by: "f2"              faces named by that feature (edges: touching such a face)
  created_by_all: "f2"          edges whose both faces come from that feature
  role: "side"|"start"|"end"|"hole"|"fillet"…   second part of the face name     name: exact face name
  type: faces plane|cylinder|cone|sphere|torus…   edges line|circle|ellipse|bspline…
  normal: "+z" | [x,y,z]        planar faces facing exactly that way
  parallel: "z"                 faces: normal (or cylinder axis) along it; edges: straight edges along it
  perpendicular: "z"            faces: normal/axis square to it; edges: straight edges square to it
  radius: 2.25 | [min,max]      cylinders, circular edges         length: [min,max] (edges)     area: [min,max] (faces)
  convexity: "convex"|"concave" edges (outside corners are convex, inside corners concave; tangent edges such as
                                fillet borders and the seam lines of holes are "smooth" and match neither, so add
                                a convexity when you mean real corners)
  of_face: <face ref or query>  the edges / vertices around that face
  inside: [[x0,y0,z0],[x1,y1,z1]]   centroid inside this box
  at: "max z" | "min x" …       keep the ones farthest along a direction (ties within "tol", default 1e-4, all kept)
  near: [x,y,z], count: n       the n closest to a point (default 1)        count: n   first n

Examples
  the top face of the model                {"kind":"face","normal":"+z","at":"max z"}
  the four vertical edges of a plate       {"kind":"edge","parallel":"z","convexity":"convex"}
  all outside edges of the top face        {"kind":"edge","of_face":{"kind":"face","normal":"+z","at":"max z"}}
  the inside (concave) corner edges        {"kind":"edge","convexity":"concave"}
  the walls of every 4.5 mm hole           {"kind":"face","type":"cylinder","radius":2.25}
  the side face on the -y side             {"kind":"face","normal":"-y","at":"min y"}
  everything a feature made                {"kind":"face","created_by":"f6"}
A query that finds nothing makes the feature fail with "select something for …"; run it in anvil_query first when unsure.""",

    "sketch": """SKETCHES — 2D profiles and points on a plane or flat face; the base of extrudes, revolves, holes, nuts.

Use anvil_sketch(plane, shapes): it emits fully constrained, dimensioned geometry (editable in the UI).
  plane: "top" | "front" | "right", the id of a plane feature or of another sketch, a face handle ("face:f2:4"),
         or a face query such as {"kind":"face","normal":"+z","at":"max z"}.
  shapes (values are numbers in mm / degrees or expression strings such as "#w/2 - 8"):
    {"rect": {"w": 60, "h": 40}}                       centred on the sketch origin (or cx, cy)
    {"rect": {"x": 0, "y": 0, "w": "#w", "h": 40}}     corner form: (x, y) is the lower-left corner
    {"circle": {"cx": 0, "cy": 0, "d": 10}}            or "r"
    {"point": {"x": 22, "y": 12}}    {"points": {"at": [[22, 12], [-22, 12]]}}
    {"grid": {"nx": 2, "ny": 2, "dx": "#w - 16", "dy": 24}}        centred grid of points (cx, cy; or x, y = first point)
    {"bolt_circle": {"d": 30, "n": 6, "start": 0}}                points on a circle
    {"polyline": {"points": [[0,0],[40,0],[40,10],[0,30]], "closed": true}}      {"line": {"x1","y1","x2","y2"}}
    {"polygon": {"n": 6, "across_flats": 10}}          regular polygon (or r / d = circumscribed); "angle" turns it
    {"slot": {"x1": -10, "y1": 0, "x2": 10, "y2": 0, "width": 6}}  or {"cx","cy","length","width","angle"}
    {"arc": {"cx": 0, "cy": 0, "r": 10, "start": 0, "end": 90}}    {"spline": {"points": [...], "closed": false}}
    add "construction": true inside a shape to make it construction geometry (not part of any region).

Sketch coordinates: on "top" u=+X v=+Y (normal +Z); on "front" u=+X v=+Z (normal -Y, extrudes go toward -Y);
on "right" u=+Y v=+Z (normal +X).  On a face the origin is the world origin dropped onto the face and u is horizontal;
anvil_query prints the frame of every flat face ("uv: u=+x v=+z @ (0,-20,0)") and anvil_sketch reports the frame and
the world position of what it made.  Extrudes go along the plane normal (out of a face); "flip" reverses.

Closed curves make REGIONS.  Extruding the whole sketch ("f3") uses every outermost region and treats regions nested
inside as holes (a rect with a circle inside gives a plate with a hole).  To use one region only: "f3:region:KEY".

Editing: anvil_sketch(sketch_id="f3", dimensions={"k7": "80 mm"}) changes dimension values (see them with
anvil_get_feature("f3")); anvil_sketch(sketch_id="f3", shapes=[...]) redraws the sketch in place (same ids for the same
shapes in the same order, so features that use it keep working).  Driving sizes from #variables is better still.

Raw form (rarely needed): anvil_add_feature("sketch", {"plane": [...], "entities": {...}, "constraints": [...]}) with
entities {"p1": {"type":"point","x":0,"y":0}, "l1": {"type":"line","a":"p1","b":"p2"}, "c1": {"type":"circle","c":"p1","r":5},
"a1": {"type":"arc","c":"p1","a":"p2","b":"p3"} (counter-clockwise a→b), "s1": {"type":"spline","pts":[...]}} and constraints
{"id","type", "a","b", "value"} of type coincident, horizontal, vertical, parallel, perpendicular, tangent, equal, midpoint,
symmetric (a, b, line), concentric, fix, distance, hdistance, vdistance, length, radius, diameter, angle.  Implicit fixed
entities: "O" (origin), "X", "Y" (axes).  A sketch should end with dof 0.""",

    "expressions": """EXPRESSIONS — every length / angle / number parameter is an expression string.
  "10 mm"  "1/4 in"  "2.5 cm"  "30 deg"  "#width/2 + 3"  "max(#t, 2) * 1.5"  "sqrt(#a^2 + #b^2)"
  A bare number is mm for lengths and degrees for angles (the tools also accept JSON numbers).
  Units: mm cm m um in ft thou mil; deg rad.  Functions: sin cos tan asin acos atan atan2 sqrt abs floor ceil round
  min max (trig takes degrees).  Constants: pi.  Conditionals: "5 if #n > 3 else 2".
  Variables: anvil_set_variable("wall", "2.4 mm") then use "#wall" in any parameter or sketch dimension.  Variables
  are evaluated in order and may use earlier ones ("#w - 2*#wall").  Changing a variable rebuilds the whole model.
Put the numbers the user is likely to change (overall sizes, wall thickness, hole pitch) in variables.""",

    "studies": """SIMULATION — a study is stored in the document and run by the FEA solvers (linear statics, modal, steady
thermal, 3D magnetostatics).  Give each part a material first: anvil_set_part("f2", material="PETG").

anvil_study(study={...}) adds one (or updates with id=...); anvil_run_study(id) runs it and waits for the summary;
anvil_render(study=id, field="von_mises"|"disp"|"fos"|"T"|"B") shows the result plot.

{"type": "static" | "modal" | "thermal" | "magnetic", "name": "...",
 "bodies": ["f2"] | null (null = every visible solid part),
 "mesh": {"quality": "draft"|"standard"|"fine"|"very_fine", "size": "2 mm"|null,
          "refine": [{"faces": [refs], "size": "0.5 mm"}]},
 "fixtures": [{"type": "fixed" | "slider" | "displacement", "faces": [refs], "value": [ux, uy, uz]}],
 "loads": [{"type": "force", "faces": [refs], "magnitude": "200", "direction": "normal" | "-z" | [x,y,z]},   N total
           {"type": "force", "faces": [refs], "vector": [Fx, Fy, Fz]},
           {"type": "pressure", "faces": [refs], "value": "0.5"},                                            MPa
           {"type": "gravity", "direction": "-z", "g": "9.81"}],
 "n_modes": 6,
 "thermal": [{"type": "temperature", "faces": [refs], "value": "25"}, {"type": "heat_flux", "faces": [refs], "power": "5"},
             {"type": "convection", "faces": [refs], "h": "10", "T_inf": "25"}],
 "magnetic": {"f2": {"kind": "magnet", "grade": "N52", "direction": "+z"}, "f4": {"kind": "iron", "bh": "1018 Steel"}},
 "force_on": [["f2"]] | null, "mesh_size": "1.5 mm" | null, "padding": "60 mm" | null}

Faces are ordinary references, so use queries ({"kind":"face","normal":"-x","at":"min x"}) and the study follows the
model.  Summaries: static → max_von_mises (MPa), max_disp (mm), min_fos, reactions (N); modal → freqs_hz; thermal →
max_T / min_T; magnetic → forces (N), torques, max_B (T).  Limits: linear, touching parts are bonded (no contact),
stress at sharp inside corners depends on the mesh.""",

    "custom": """CUSTOM FEATURES — anvil_custom_feature(name, source) saves a Python file in ~/.anvil/features/ and loads
it at once; its features then work in anvil_add_feature and appear under Custom in the UI toolbar.

    from anvil.feature import feature, P, FeatureError
    from anvil.geom import Axis

    @feature("my_boss", "Boss", category="Custom", icon="box", params=[
        P.ref("at", "Sketch points", kinds=["skpoint"]),
        P.length("dia", "Diameter", "8 mm"),
        P.length("height", "Height", "5 mm"),
    ], description="A round boss at each sketch point.")
    def my_boss(ctx, p):
        if p.dia <= 0:
            raise FeatureError("the diameter must be positive", "dia")
        for pt in p.at:                                  # resolved references (anvil.engine.*Ref)
            tool = ctx.k.cylinder_tool(Axis(pt.point, pt.plane.normal), p.dia / 2, p.height, ctx.fid)
            ctx.apply(tool, "add")                       # "new" | "add" | "remove" | "intersect"

Parameter builders: P.length, P.angle, P.number, P.integer, P.boolean, P.enum(id, label, options, default),
P.string, P.ref(id, label, kinds=[face, edge, vertex, body, region, sketch, plane, skpoint, skedge, axis], max=, optional=),
P.op(), P.scope(), P.group(label, [params]); show_if={"other_param": value} hides a parameter.
Values arrive evaluated: lengths in mm, angles in degrees, refs as lists of resolved objects (FaceRef.face / .info / .body,
EdgeRef.edge / .info, VertexRef.point, SkPointRef.point / .plane, BodyRef.body, RegionRef, SketchRef, PlaneRef.plane).
ctx: ctx.k (anvil.kernel: box_tool, cylinder_tool, cone_tool, prism, revolve, fuse_tools, fillet, …), ctx.apply(tool, op, scope),
ctx.bodies, ctx.body(id), ctx.set_body(body), ctx.add_body(shape), ctx.plane_of(ref), ctx.axis_of(ref), ctx.point_of(ref),
ctx.profile_faces(refs), ctx.warn(msg), ctx.debug(shape), ctx.variables.  Raise FeatureError(msg, param_id) for user errors.
For a one-off shape there is also the built-in "code" feature (build123d): anvil_feature_help("code").""",
}

EXAMPLES = {
    "sketch": ['anvil_sketch("top", [{"rect": {"w": "#w", "h": 40}}, {"circle": {"d": 10}}], name="Base profile")'],
    "extrude": ['anvil_add_feature("extrude", {"profile": ["f1"], "depth": "6 mm"}, name="Plate")     # first solid: op defaults to "new"',
                'anvil_add_feature("extrude", {"profile": ["f3"], "op": "add", "depth": "20 mm"})         # boss on the existing part',
                'anvil_add_feature("extrude", {"profile": ["f5"], "op": "remove", "end": "through_all"})  # cut (add "second": true to cut both ways)',
                'anvil_add_feature("extrude", {"profile": ["f5:region:c1"], "op": "remove", "depth": 3})   # pocket from one region'],
    "revolve": ['anvil_add_feature("revolve", {"profile": ["f1"], "axis": ["z"]})        # profile sketched on "front" or "right", entirely on one side of the axis',
                'anvil_add_feature("revolve", {"profile": ["f1"], "axis": ["f1:l3"], "end": "blind", "angle": "90 deg"})'],
    "sweep": ['anvil_add_feature("sweep", {"profile": ["f1"], "path": ["f2"]})   # f2: a sketch whose curves connect end to end'],
    "loft": ['anvil_add_feature("loft", {"profiles": ["f1", "f3"]})                # sketches on different planes, in order'],
    "primitive": ['anvil_add_feature("primitive", {"shape": "box", "x": 60, "y": 40, "z": 6})   # centred on the plane origin, grows along +normal',
                  'anvil_add_feature("primitive", {"shape": "cylinder", "dia": 20, "height": 30, "op": "add", "pz": 6})'],
    "fillet": ['anvil_add_feature("fillet", {"edges": [{"kind": "edge", "parallel": "z", "convexity": "convex"}], "radius": "3 mm"})   # the vertical outside edges',
               'anvil_add_feature("fillet", {"edges": ["edge:f2:5", "edge:f2:7"], "radius": 2})'],
    "chamfer": ['anvil_add_feature("chamfer", {"edges": [{"kind": "edge", "of_face": {"kind": "face", "normal": "+z", "at": "max z"}}], "distance": "1 mm"})'],
    "shell": ['anvil_add_feature("shell", {"faces": [{"kind": "face", "normal": "+z", "at": "max z"}], "thickness": "2 mm"})   # open the top, 2 mm walls'],
    "draft": ['anvil_add_feature("draft", {"neutral": ["top"], "faces": [{"kind": "face", "perpendicular": "z", "type": "plane"}], "angle": "3 deg"})'],
    "move_face": ['anvil_add_feature("move_face", {"faces": [{"kind": "face", "normal": "+x", "at": "max x"}], "distance": "5 mm"})'],
    "hole": ['anvil_sketch({"kind": "face", "normal": "+z", "at": "max z"}, [{"grid": {"nx": 2, "ny": 2, "dx": 44, "dy": 24}}], name="Hole centres")  → f3',
             'anvil_add_feature("hole", {"at": ["f3:points"], "size": "M4", "fit": "normal"})                # through clearance holes',
             'anvil_add_feature("hole", {"at": ["f3:p1"], "size": "M3", "fit": "insert", "end": "blind", "depth": "6 mm"})',
             'anvil_add_feature("hole", {"at": ["f3:points"], "kind": "counterbore", "size": "M5"})',
             '# Holes drill INTO the part from the sketch plane: sketch the points on the face the drill enters (a face query as',
             '# the plane).  Points on a plane under the part drill away from it: set "flip": true.'],
    "linear_pattern": ['anvil_add_feature("linear_pattern", {"what": "features", "features": ["f8"], "direction": ["x"], "spacing": "20 mm", "count": 3})',
                       'anvil_add_feature("linear_pattern", {"what": "parts", "bodies": ["f2"], "direction": ["y"], "spacing": 50, "count": 2, "op": "new"})'],
    "circular_pattern": ['anvil_add_feature("circular_pattern", {"what": "features", "features": ["f8"], "axis": ["z"], "count": 6})'],
    "mirror": ['anvil_add_feature("mirror", {"what": "features", "features": ["f8"], "plane": ["right"]})',
               'anvil_add_feature("mirror", {"what": "parts", "bodies": ["f2"], "plane": ["front"], "op": "add"})'],
    "transform": ['anvil_add_feature("transform", {"bodies": ["f2"], "mode": "translate", "dz": "10 mm"})',
                  'anvil_add_feature("transform", {"bodies": ["f2"], "mode": "rotate", "axis": ["z"], "angle": "90 deg", "copy": true})'],
    "boolean": ['anvil_add_feature("boolean", {"op": "union", "targets": ["f2", "f6"]})',
                'anvil_add_feature("boolean", {"op": "subtract", "targets": ["f2"], "tools": ["f6"], "offset": "0.2 mm"})'],
    "split": ['anvil_add_feature("split", {"bodies": ["f2"], "plane": ["right"], "keep": "both"})'],
    "delete_body": ['anvil_add_feature("delete_body", {"bodies": ["f6"]})'],
    "plane": ['anvil_add_feature("plane", {"mode": "offset", "base": ["top"], "distance": "25 mm"}, name="Mid height")   # then anvil_sketch("<its id>", ...)'],
    "axis": ['anvil_add_feature("axis", {"from_": [{"kind": "face", "type": "cylinder", "radius": 5}]})'],
    "import": ['anvil_add_feature("import", {"path": "~/parts/motor.step"})'],
    "code": ['anvil_add_feature("code", {"op": "add", "code": "result = Pos(0, 0, 10) * Cone(10, 4, 12)"})   # build123d; v.<name> are the variables'],
}
# examples for local features that are not part of the repository
try:
    with open(os.path.join(HERE, "features", "data", "claude_examples.local.json"), encoding="utf-8") as _f:
        EXAMPLES.update(json.load(_f))
except (OSError, ValueError):
    pass



# =========================================================================== HTTP client for the Anvil server
class Api:
    def __init__(self, url: str):
        self.url = url.rstrip("/")
        self._client: httpx.AsyncClient | None = None
        self._defs = None
        self._started = False
        self.http: list = []          # (request, seconds) of the tool call that is running (for ANVIL_MCP_TRACE)

    def client(self):
        if self._client is None:
            import httpx
            self._client = httpx.AsyncClient(timeout=httpx.Timeout(600.0, connect=4.0))
        return self._client

    async def request(self, method: str, path: str, body=None, params=None, raw=False):
        import httpx
        t0 = time.perf_counter()
        for attempt in (0, 1):
            try:
                r = await self.client().request(method, self.url + path, json=body, params=params)
                self.http.append((f"{method} {path}" + (f" {body.get('op')}" if path == "/api/op" and isinstance(body, dict) else ""),
                                  time.perf_counter() - t0))
                break
            except (httpx.ConnectError, httpx.ConnectTimeout) as e:
                if attempt:
                    raise ToolError(f"cannot reach the Anvil server at {self.url} ({e})") from e
                await self.start_server()
            except httpx.HTTPError as e:
                raise ToolError(f"the Anvil server at {self.url} did not answer: {type(e).__name__} {e}") from e
        if r.status_code >= 400:
            try:
                detail = r.json().get("detail", r.text)
            except Exception:  # noqa: BLE001
                detail = r.text[:800]
            raise ApiError(str(detail), r.status_code)
        if raw:
            return r
        return r.json()

    async def get(self, path, **params):
        return await self.request("GET", path, params=params or None)

    async def post(self, path, body=None):
        return await self.request("POST", path, body=body or {})

    async def op(self, _op: str, **args):
        return await self.post("/api/op", {"op": _op, "args": args, "client": "claude"})

    async def describe(self, detail="brief"):
        return await self.get("/api/describe", detail=detail)

    async def state(self):
        return await self.get("/api/state")

    async def defs(self, refresh=False):
        if self._defs is None or refresh:
            self._defs = await self.get("/api/defs")
        return self._defs

    async def start_server(self):
        """Start a detached Anvil server for a local URL nothing is listening on."""
        u = urlparse(self.url)
        if u.hostname not in ("127.0.0.1", "localhost", "::1"):
            raise ToolError(f"no Anvil server answers at {self.url} (start one there, or point ANVIL_URL at a running one)")
        port = u.port or 8150
        if not self._started:
            self._started = True
            log_dir = os.path.expanduser("~/.anvil")
            os.makedirs(log_dir, exist_ok=True)
            log = open(os.path.join(log_dir, f"server-{port}.log"), "ab")
            subprocess.Popen([sys.executable, "-m", "anvil", "--no-browser", "--port", str(port), "--host", u.hostname if u.hostname != "localhost" else "127.0.0.1"],
                             cwd=ROOT, stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True)
        t0 = time.time()
        while time.time() - t0 < 90:
            try:
                r = await self.client().get(self.url + "/api/describe", params={"detail": "brief"})
                if r.status_code == 200:
                    return
            except Exception:  # noqa: BLE001  (httpx.HTTPError: not up yet)
                pass
            await asyncio.sleep(0.4)
        raise ToolError(f"started an Anvil server for {self.url} but it did not come up (see ~/.anvil/server-{port}.log)")


class ApiError(ToolError):
    def __init__(self, msg, code=400):
        super().__init__(msg)
        self.code = code


API = Api(os.environ.get("ANVIL_URL") or DEFAULT_URL)
logging.getLogger("httpx").setLevel(logging.WARNING)
TOOLS: list = []          # (name, function, read_only), in the order they are defined
TRACE = os.environ.get("ANVIL_MCP_TRACE")      # a file: one line per tool call with where its time went


def _trace(name: str, total: float):
    if not TRACE:
        return
    try:
        http = sum(t for _, t in API.http)
        with open(TRACE, "a", encoding="utf-8") as f:
            f.write(f"{time.time():.3f}\t{name}\ttotal {total:.3f}s\thttp {http:.3f}s in {len(API.http)} requests\t"
                    + ", ".join(f"{k} {t * 1000:.0f}ms" for k, t in API.http) + "\n")
    except OSError:
        pass


def tool(name: str, read_only=False):
    """Register a tool (served by `build_server`)."""
    def deco(fn):
        TOOLS.append((name, fn, read_only))
        return fn
    return deco


def build_server():
    """The MCP server with every tool; failures always reach the model as readable text."""
    from mcp.server.mcpserver import MCPServer
    from mcp.server.mcpserver.exceptions import ToolError as McpToolError
    from mcp_types import ToolAnnotations

    mcp = MCPServer("anvil", instructions=PANEL_INSTRUCTIONS if PANEL else INSTRUCTIONS, log_level="WARNING")
    ro = ToolAnnotations(read_only_hint=True)

    def serve(fn):
        @functools.wraps(fn)
        async def wrapper(*a, **kw):
            t0 = time.perf_counter()
            del API.http[:]
            try:
                return await fn(*a, **kw)
            except (ToolError, sketch_macros.MacroError) as e:
                raise McpToolError(str(e)) from e
            except Exception as e:  # noqa: BLE001
                raise McpToolError(f"{type(e).__name__}: {e}") from e
            finally:
                _trace(fn.__name__, time.perf_counter() - t0)
        return wrapper

    for name, fn, read_only in TOOLS:
        mcp.tool(name=name, structured_output=False, annotations=ro if read_only else None)(serve(fn))

    @mcp.prompt(name="anvil_guide", description="How to model in Anvil with these tools (workflow, references, recipes).")
    def anvil_guide_prompt() -> str:
        return guide_text()

    @mcp.resource("anvil://guide", name="Anvil modelling guide", mime_type="text/markdown")
    def anvil_guide_resource() -> str:
        return guide_text()

    return mcp


# =========================================================================== reference + parameter normalisation
class Ctx:
    """Per-call cache of the model state (fetched only when a short reference needs it) and of the parts summary.
    A batch keeps one for all its steps: every operation answers with the new state, so the next step needs no
    request to know the model it starts from."""

    def __init__(self):
        self._state = None
        self._desc = None

    async def state(self) -> dict:
        if self._state is None:
            self._state = await API.state()
        return self._state

    async def describe(self) -> dict:
        """/api/describe?detail=brief of the model as it is now."""
        if self._desc is None:
            self._desc = await API.describe("brief")
        return self._desc

    def moved(self, state: dict | None = None, desc: dict | None = None):
        """The model changed: what is known about the new one (None = ask the server when needed)."""
        self._state, self._desc = state, desc


def _sketch_free_points(sk: dict) -> list:
    return sketch_macros.free_points(sk.get("entities", {}))


def check_query(q: dict, what="query") -> dict:
    q = dict(q)
    q["t"] = "q"
    kind = q.get("kind", "face")
    if kind not in QUERY_FOR:
        raise ToolError(f"{what}: \"kind\" must be face, edge, vertex or body (got {kind!r})")
    q["kind"] = kind
    bad = sorted(set(q) - QUERY_KEYS)
    if bad:
        hints = []
        for b in bad:
            m = difflib.get_close_matches(b, sorted(QUERY_KEYS - {"t"}), 1)
            alias = {"direction": "parallel", "dir": "parallel", "axis": "parallel", "feature": "created_by", "from": "created_by",
                     "closest": "near", "point": "near", "box": "inside", "limit": "count", "face": "of_face", "on_face": "of_face"}.get(b)
            hints.append(f"\"{b}\"" + (f" (did you mean \"{alias or m[0]}\"?)" if (alias or m) else ""))
        raise ToolError(f"{what}: unknown filter {', '.join(hints)}. Filters: " + ", ".join(sorted(QUERY_KEYS - {'t'}))
                        + ". See anvil_feature_help(topic=\"queries\").")
    wrong = sorted(k for k in q if k not in QUERY_COMMON and k not in QUERY_FOR[kind])
    if wrong:
        raise ToolError(f"{what}: {', '.join(wrong)} do(es) not apply to kind \"{kind}\". For {kind}: "
                        + (", ".join(sorted(QUERY_FOR[kind])) or "only body / made_by") + " (plus body, at, near, inside, count).")
    if "at" in q:
        m = re.fullmatch(r"\s*(max|min)\s+([+-]?[xyz])\s*", str(q["at"]).lower())
        if not m:
            raise ToolError(f"{what}: \"at\" looks like \"max z\" or \"min x\" (got {q['at']!r})")
        q["at"] = f"{m.group(1)} {m.group(2)}"
    for k in ("normal", "parallel", "perpendicular"):
        if isinstance(q.get(k), str):
            v = q[k].lower().strip()
            if v not in ("+x", "-x", "+y", "-y", "+z", "-z", "x", "y", "z"):
                raise ToolError(f"{what}: \"{k}\" is \"+x\", \"-y\", \"z\"… or a vector [x, y, z] (got {q[k]!r})")
            q[k] = v
    if q.get("convexity") not in (None, "convex", "concave"):
        raise ToolError(f"{what}: \"convexity\" is \"convex\" or \"concave\"")
    return q


async def norm_ref(r, kinds, ctx: Ctx, what="reference") -> list:
    """One reference in any accepted form → a list of reference objects for the server."""
    kinds = list(kinds) if kinds else None

    def allow(k):
        return kinds is None or k in kinds

    def accepts():
        return ", ".join(kinds) if kinds else "anything"

    if isinstance(r, dict):
        if r.get("t") and r["t"] != "q":
            return [r]
        if "kind" not in r and "t" not in r:
            raise ToolError(f"{what}: an object reference is a query like {{\"kind\": \"face\", \"normal\": \"+z\"}} or a full "
                            f"reference with \"t\" (got keys {sorted(r)}). See anvil_feature_help(topic=\"references\").")
        q = check_query(r, what)
        if isinstance(q.get("of_face"), (str, dict)):
            of = await norm_ref(q["of_face"], ["face"], ctx, what + ".of_face")
            q["of_face"] = of[0]
        return [q]
    if not isinstance(r, str) or not r.strip():
        raise ToolError(f"{what}: expected a reference string or object, got {r!r}. See anvil_feature_help(topic=\"references\").")
    s = r.strip()
    low = s.lower()
    if low in ("top", "front", "right") or low in ("xy", "xz", "yz"):
        pid = {"xy": "top", "xz": "front", "yz": "right"}.get(low, low)
        if not allow("plane"):
            raise ToolError(f"{what}: \"{s}\" is a plane, but this takes: {accepts()}")
        return [{"t": "plane", "id": pid}]
    if low in ("x", "y", "z", "+x", "+y", "+z"):
        if not allow("axis"):
            raise ToolError(f"{what}: \"{s}\" is an axis, but this takes: {accepts()}")
        return [{"t": "axis", "id": low[-1]}]
    m = re.fullmatch(r"(face|edge|vertex):([\w.]+):(\d+)", s)
    if m:
        k, body, idx = m.group(1), m.group(2), int(m.group(3))
        if not allow(k):
            raise ToolError(f"{what}: \"{s}\" is a {k}, but this takes: {accepts()}")
        try:
            return [await API.post("/api/ref", {"kind": k, "body": body, "index": idx})]
        except ApiError as e:
            raise ToolError(f"{what}: no {k} \"{s}\" in the current model ({e}). Handles come from anvil_query and are only "
                            f"valid until the model changes; run the query again or use the query itself.") from e
    st = await ctx.state()
    sketches, bodies = st.get("sketches", {}), {b["id"]: b for b in st.get("bodies", [])}
    if ":" in s:
        sk, rest = s.split(":", 1)
        if sk not in sketches:
            raise ToolError(f"{what}: \"{sk}\" is not a sketch (sketches: {', '.join(sketches) or 'none'}). Forms: \"f3:p1\", "
                            f"\"f3:points\", \"f3:region:KEY\", or handles \"face:f2:0\" from anvil_query.")
        ents = sketches[sk].get("entities", {})
        if rest in ("points", "pts", "*"):
            pts = _sketch_free_points(sketches[sk])
            if not pts:
                raise ToolError(f"{what}: sketch {sk} has no free-standing points")
            if not allow("skpoint"):
                raise ToolError(f"{what}: sketch points are not accepted here (takes: {accepts()})")
            return [{"t": "skpoint", "sketch": sk, "id": p} for p in pts]
        if rest.startswith("region:") or rest.startswith("region="):
            key = rest[7:]
            regs = sketches[sk].get("regions", [])
            hit = next((g for g in regs if g["key"] == key), None)
            if hit is None:
                raise ToolError(f"{what}: sketch {sk} has no region \"{key}\". Regions: " + (", ".join(f"\"{g['key']}\"" for g in regs) or "none"))
            if not allow("region"):
                raise ToolError(f"{what}: sketch regions are not accepted here (takes: {accepts()})")
            return [{"t": "region", "sketch": sk, "key": key, "c": hit.get("c")}]
        if rest not in ents:
            raise ToolError(f"{what}: sketch {sk} has no entity \"{rest}\". It has: " + ", ".join(list(ents)[:60]))
        if ents[rest].get("type") == "point":
            if not allow("skpoint"):
                raise ToolError(f"{what}: \"{s}\" is a sketch point, but this takes: {accepts()}")
            return [{"t": "skpoint", "sketch": sk, "id": rest}]
        if not allow("skedge"):
            raise ToolError(f"{what}: \"{s}\" is a sketch curve, but this takes: {accepts()}")
        return [{"t": "skedge", "sketch": sk, "id": rest}]
    if s in sketches:
        if allow("sketch"):
            return [{"t": "sketch", "id": s}]
        if allow("plane") and not allow("skpoint"):
            return [{"t": "plane", "id": s}]
        if allow("skpoint"):
            pts = _sketch_free_points(sketches[s])
            if not pts:
                raise ToolError(f"{what}: sketch {s} has no free-standing points to use")
            return [{"t": "skpoint", "sketch": s, "id": p} for p in pts]
        if allow("plane"):
            return [{"t": "plane", "id": s}]
        raise ToolError(f"{what}: \"{s}\" is a sketch, but this takes: {accepts()}")
    if s in bodies:
        if allow("body"):
            return [{"t": "body", "id": s}]
        raise ToolError(f"{what}: \"{s}\" is a part, but this takes: {accepts()}. Use a query, e.g. "
                        f"{{\"kind\": \"face\", \"body\": \"{s}\", \"normal\": \"+z\"}}.")
    if s in st.get("planes", {}):
        if allow("plane"):
            return [{"t": "plane", "id": s}]
        raise ToolError(f"{what}: \"{s}\" is a plane, but this takes: {accepts()}")
    if s in st.get("axes", {}):
        if allow("axis"):
            return [{"t": "axis", "id": s}]
        raise ToolError(f"{what}: \"{s}\" is an axis, but this takes: {accepts()}")
    feats = {f["id"]: f for f in st["doc"]["features"]}
    if s in feats:
        res = st["results"].get(s, {})
        raise ToolError(f"{what}: feature {s} ({feats[s]['type']} \"{feats[s]['name']}\", status {res.get('status')}) is not a "
                        f"sketch, part, plane or axis that can be referenced. Parts: {', '.join(bodies) or 'none'}; "
                        f"sketches: {', '.join(sketches) or 'none'}.")
    raise ToolError(f"{what}: cannot understand \"{s}\". Parts: {', '.join(bodies) or 'none'}; sketches: {', '.join(sketches) or 'none'}. "
                    f"Forms: \"top\", \"f3\", \"f3:p1\", \"f3:points\", \"f3:region:KEY\", \"face:f2:0\" (from anvil_query), "
                    f"or a query {{\"kind\": \"face\", ...}}. See anvil_feature_help(topic=\"references\").")


async def norm_refs(v, kinds, ctx: Ctx, what="reference") -> list:
    if v is None or v == "":
        return []
    if isinstance(v, str) and v.strip().startswith(("[", "{")):
        try:
            v = json.loads(v)
        except ValueError:
            pass
    items = v if isinstance(v, list) else [v]
    out = []
    for i, r in enumerate(items):
        out.extend(await norm_ref(r, kinds, ctx, what if len(items) == 1 else f"{what}[{i}]"))
    return out


async def feature_def(ftype: str) -> dict:
    defs = await API.defs()
    if ftype not in defs["features"]:
        defs = await API.defs(refresh=True)
    fd = defs["features"].get(ftype)
    if fd is None:
        close = difflib.get_close_matches(str(ftype), list(defs["features"]), 3)
        raise ToolError(f"unknown feature type \"{ftype}\"." + (f" Did you mean {', '.join(close)}?" if close else "")
                        + " Types: " + ", ".join(defs["features"]))
    return fd


async def norm_params(fd: dict, params: dict | None, ctx: Ctx, creating: bool) -> dict:
    """Check and convert tool-side parameters into what the server stores (expression strings, reference objects)."""
    ftype = fd["type"]
    if params is None:
        params = {}
    if not isinstance(params, dict):
        raise ToolError(f"params must be an object like {{\"depth\": \"6 mm\"}}, got {type(params).__name__}")
    flat = flat_params(fd["params"])
    by_id = {p["id"]: p for p in flat if "id" in p}
    out = {}
    for k, v in params.items():
        spec = by_id.get(k)
        if spec is None:
            close = difflib.get_close_matches(k, list(by_id), 2)
            raise ToolError(f"{ftype} has no parameter \"{k}\"." + (f" Did you mean {' or '.join(close)}?" if close else "")
                            + f" Parameters: {', '.join(by_id)}. See anvil_feature_help(\"{ftype}\").")
        kind = spec["kind"]
        what = f"{ftype}.{k}"
        if kind == "ref":
            out[k] = await norm_refs(v, spec.get("kinds"), ctx, what)
        elif kind in ("length", "angle"):
            if isinstance(v, bool) or v is None:
                raise ToolError(f"{what}: expected a {kind} such as \"{spec.get('default')}\" or a number")
            out[k] = f"{_n(v, 6)} {'mm' if kind == 'length' else 'deg'}" if isinstance(v, (int, float)) else str(v)
        elif kind in ("number", "integer"):
            if isinstance(v, bool) or v is None:
                raise ToolError(f"{what}: expected a number")
            out[k] = v
        elif kind == "boolean":
            if isinstance(v, str) and v.lower() in ("true", "false"):
                v = v.lower() == "true"
            if not isinstance(v, bool):
                raise ToolError(f"{what}: expected true or false")
            out[k] = v
        elif kind == "enum":
            opts = [o["value"] for o in spec.get("options", [])]
            if v not in opts:
                ci = {str(o).lower(): o for o in opts}
                lab = {str(o.get("label", "")).lower(): o["value"] for o in spec.get("options", [])}
                key = str(v).lower().replace(" ", "_")
                if str(v).lower() in ci:
                    v = ci[str(v).lower()]
                elif key in ci:
                    v = ci[key]
                elif str(v).lower() in lab:
                    v = lab[str(v).lower()]
                else:
                    raise ToolError(f"{what}: \"{v}\" is not an option. Options: " + ", ".join(str(o) for o in opts))
            out[k] = v
        elif kind == "lookup":
            if isinstance(v, str):
                v = {"size": v}
            if not isinstance(v, dict):
                raise ToolError(f"{what}: expected an object such as {json.dumps(spec.get('default'))} (any subset, e.g. {{\"size\": \"M4\"}})")
            bad = [x for x in v if x not in spec.get("levels", [])]
            if bad:
                raise ToolError(f"{what}: unknown key(s) {bad}; keys: {', '.join(spec.get('levels', []))}")
            out[k] = v
        elif kind == "features":
            ids = v if isinstance(v, list) else [v]
            st = await ctx.state()
            known = {f["id"] for f in st["doc"]["features"]}
            bad = [x for x in ids if x not in known]
            if bad:
                raise ToolError(f"{what}: no feature {bad}. Give feature ids such as [\"f8\"] (features that add or remove material).")
            out[k] = ids
        else:
            out[k] = v
    if creating:
        merged = {p["id"]: p.get("default") for p in flat if "id" in p}
        merged.update(out)
        for spec in flat:
            if spec.get("kind") != "ref" or spec.get("optional"):
                continue
            if not spec_visible(spec, merged) or (spec.get("_group_if") and not spec_visible({"show_if": spec["_group_if"]}, merged)):
                continue
            if not merged.get(spec["id"]):
                raise ToolError(f"{ftype} needs \"{spec['id']}\" ({spec['label']}): a list of references to "
                                f"{' / '.join(spec.get('kinds', []))}. See anvil_feature_help(\"{ftype}\") and "
                                f"anvil_feature_help(topic=\"references\").")
    return out


# =========================================================================== reports
INFO_SKIP = ("traceback", "dof", "regions", "incomplete", "handles")       # handles: the UI's drag arrows


def _feature_in(st: dict, fid: str) -> dict | None:
    return next((f for f in st["doc"]["features"] if f["id"] == fid), None)


def _broken_since(before: dict | None, st: dict, skip=()) -> list:
    """Features that are failing now and were not before (downstream damage of an edit)."""
    was = {f["id"]: f.get("status") for f in (before or {}).get("features", [])}
    out = []
    for f in st["doc"]["features"]:
        if f["id"] in skip:
            continue
        res = st["results"].get(f["id"], {})
        if res.get("status") in ("error", "warn") and was.get(f["id"]) != res.get("status"):
            out.append("  " + _status_line(f, res))
    return out


def _edit_note(st: dict) -> str:
    ed = st.get("edit")
    if ed:
        return (f"\nNote: feature {ed['fid']} is open for editing in the Anvil window, so the model is shown rolled back to it "
                f"until the user closes that dialog.")
    if st["doc"].get("rollback") is not None:
        return f"\nNote: the model is rolled back to feature index {st['doc']['rollback']} (features after it are not built)."
    return ""


def _sketch_report(st: dict, fid: str, created: list | None = None, full=False) -> str:
    sk = st.get("sketches", {}).get(fid)
    if not sk:
        return ""
    feat = _feature_in(st, fid) or {}
    pl = sk["plane"]
    o, u, n = pl["origin"], pl["x"], pl["normal"]
    v = _cross(n, u)
    ents = sk.get("entities", {})
    lines = [f"plane: origin {_vec(o)}, u={_dir(u)}, v={_dir(v)}, normal {_dir(n)} (features go along the normal unless flipped)"]
    dof = sk.get("dof")
    if not sk.get("ok", True):
        lines.append("NOT SOLVED: constraints conflict" + (f" ({', '.join(map(str, sk.get('conflicts', [])))})" if sk.get("conflicts") else ""))
    elif dof:
        free = [k for k, f in (sk.get("free") or {}).items() if f]
        lines.append(f"under-constrained: {dof} degree(s) of freedom" + (f" (free: {', '.join(free[:20])})" if free else ""))
    else:
        lines.append("fully constrained (dof 0)")

    def world(e):
        return [o[i] + e["x"] * u[i] + e["y"] * v[i] for i in range(3)]

    pts = {k: e for k, e in ents.items() if e.get("type") == "point"}
    free_pts = set(sketch_macros.free_points(ents))
    cap = 400 if full else 14
    if created and not full:
        for c in created:
            bits = []
            if c["points"]:
                show = c["points"][:cap]
                bits.append("points " + ", ".join(f"{p} ({_n(pts[p]['x'])}, {_n(pts[p]['y'])})" for p in show if p in pts)
                            + (f" … {len(c['points']) - cap} more" if len(c["points"]) > cap else ""))
            if c["curves"]:
                bits.append("curves " + ", ".join(c["curves"][:cap]))
            if c["dims"]:
                bits.append("dimensions " + ", ".join(f"{k}={cid}" for k, cid in list(c["dims"].items())[:cap]))
            lines.append(f"{c['name']}: " + "; ".join(bits))
    else:
        show = list(pts.items())[:cap]
        if show:
            lines.append("points (u, v): " + ", ".join(f"{k} ({_n(e['x'])}, {_n(e['y'])})" for k, e in show)
                         + (f" … {len(pts) - cap} more" if len(pts) > cap else ""))
        curves = []
        for k, e in ents.items():
            t = e.get("type")
            c = " [construction]" if e.get("construction") else ""
            if t == "line":
                curves.append(f"{k} line {e['a']}→{e['b']}{c}")
            elif t == "circle":
                curves.append(f"{k} circle centre {e['c']} r {_n(e.get('r'))}{c}")
            elif t == "arc":
                curves.append(f"{k} arc centre {e['c']} {e['a']}→{e['b']} ccw{c}")
            elif t == "spline":
                curves.append(f"{k} spline through {', '.join(e.get('pts', []))}{c}")
        if curves:
            lines.append("curves: " + "; ".join(curves[:cap]) + (f" … {len(curves) - cap} more" if len(curves) > cap else ""))
    if free_pts:
        fp = [p for p in pts if p in free_pts]
        lines.append(f"free points → world: " + ", ".join(f"{p} {_vec(world(pts[p]))}" for p in fp[:cap])
                     + (f" … {len(fp) - cap} more" if len(fp) > cap else ""))
    regs = sk.get("regions", [])
    if regs:
        lines.append("regions: " + "; ".join(
            f"\"{g['key']}\" area {_n(g['area'])} mm²" + (" (nested: a hole when the whole sketch is used)" if g.get("depth", 0) % 2 else "")
            for g in regs[:cap]) + (f" … {len(regs) - cap} more" if len(regs) > cap else ""))
    elif any(e.get("type") in ("line", "circle", "arc", "spline") and not e.get("construction") for e in ents.values()):
        lines.append("regions: none (the curves do not close a region)")
    if full:
        cons = (feat.get("params") or {}).get("constraints", [])
        dims = [c for c in cons if "value" in c]
        other = [c for c in cons if "value" not in c]
        if dims:
            lines.append("dimensions (change with anvil_sketch(sketch_id, dimensions={id: value})):")
            for c in dims:
                refs = ", ".join(str(c[k]) for k in ("a", "b", "line") if c.get(k))
                lines.append(f"  {c.get('id')}: {c['type']}({refs}) = {c['value']}" + (f"   [{c['macro']}]" if c.get("macro") else ""))
        if other:
            lines.append("constraints: " + "; ".join(
                f"{c['type']}({', '.join(str(c[k]) for k in ('a', 'b', 'line') if c.get(k))})" for c in other[:200]))
    uses = [f"whole sketch \"{fid}\""]
    if free_pts:
        uses.append(f"all free points \"{fid}:points\"")
    if pts:
        uses.append(f"one point \"{fid}:{next(iter(pts))}\"")
    if regs:
        uses.append(f"one region \"{fid}:region:{regs[0]['key']}\"")
    lines.append("reference it as: " + ", ".join(uses))
    return "\n".join("  " + ln for ln in lines)


async def op_report(st: dict, before: dict | None, fid: str | None, head: str = "", created=None, ctx: Ctx | None = None) -> str:
    """What a model-changing tool answers: the feature's status, sketch facts, what broke, and the parts delta."""
    after = await API.describe("brief")
    if ctx is not None:
        ctx.moved(st, after)
    lines = []
    if head:
        lines.append(head)
    f = _feature_in(st, fid) if fid else None
    if f:
        res = st["results"].get(fid, {})
        lines.append(_status_line(f, res))
        if f["type"] == "sketch":
            rep = _sketch_report(st, fid, created)
            if rep:
                lines.append(rep)
        info = {k: v for k, v in (res.get("info") or {}).items() if k not in INFO_SKIP}
        if info:
            lines.append("  info: " + json.dumps(info)[:400])
        if res.get("status") == "warn" and "does not cut" in res.get("message", ""):
            lines.append("  Hint: holes drill into the part from the sketch plane along -normal. Set \"flip\": true, or sketch the points "
                         "on the face the drill enters.")
    broken = _broken_since(before, st, skip=(fid,) if fid else ())
    if broken:
        lines.append("Other features affected:")
        lines.extend(broken)
    delta = _parts_delta(before, after)
    lines.append(delta)
    if f and delta.startswith("Model: no change") and st["results"].get(fid, {}).get("status") == "ok":
        op = (f.get("params") or {}).get("op")
        if f["type"] in ("extrude", "revolve", "sweep", "loft", "primitive", "code") and op in ("remove", "intersect", "add"):
            lines.append(f"NOTE: this {f['type']} ({op}) changed nothing, so it misses the part. Extrudes go along the sketch plane's "
                         "normal (out of a face): for a cut into the part set \"flip\": true, or use \"end\": \"through_all\" with \"second\": true.")
        elif f["type"] in ("fillet", "chamfer", "shell", "draft", "move_face", "hole", "boolean", "split",
                           "linear_pattern", "circular_pattern", "mirror"):
            lines.append(f"NOTE: this {f['type']} changed nothing in the parts; check what its references select (anvil_query).")
    return "\n".join(lines) + _edit_note(st)


# =========================================================================== tools: looking
@tool("anvil_overview", read_only=True)
async def anvil_overview(feature_types: bool = True) -> str:
    """The open document at a glance: variables, the feature list (id, type, name, status, parameters), the parts
    (volume, size, bounding box) and the feature types you can add. Call it when you need ids or do not know the
    document yet. feature_types=false leaves out the list of feature types."""
    d = await API.describe("normal")
    try:
        d["workspace"] = (await API.post("/api/assembly", {"action": "summary"}))["text"]
    except ToolError:
        pass
    return overview_text(d, await API.defs(), feature_types)


def _brief(r) -> str:
    if isinstance(r, str):
        return r
    if isinstance(r, dict):
        t = r.get("t")
        if t == "q":
            return "query{" + ", ".join(f"{k}={json.dumps(v) if isinstance(v, (dict, list)) else v}" for k, v in r.items() if k != "t") + "}"
        if t == "plane":
            return f"plane {r.get('id')}"
        if t == "face":
            return f"face {r.get('name')} of {r.get('body')}"
        if t == "edge":
            return f"edge between {' & '.join(r.get('faces', []))} of {r.get('body')}"
        if t in ("body", "sketch", "axis"):
            return f"{t} {r.get('id')}"
        if t == "skpoint":
            return f"point {r.get('id')} of sketch {r.get('sketch')}"
        if t == "region":
            return f"region {r.get('key')} of sketch {r.get('sketch')}"
        if t == "skedge":
            return f"curve {r.get('id')} of sketch {r.get('sketch')}"
        if t == "vertex":
            return f"vertex {_vec(r.get('p', []))} of {r.get('body')}"
        return json.dumps(r)
    return str(r)


def _help_for(fd: dict) -> str:
    flat = flat_params(fd["params"])
    out = [f"{fd['type']} — {fd['name']} [{fd.get('category', 'Custom')}]: {fd.get('description', '')}", "Parameters:"]
    for p in flat:
        kind = p.get("kind")
        if "id" not in p:
            continue
        cond = _cond_text(p.get("show_if") or p.get("_group_if"))
        when = f" [only when {cond}]" if cond else ""
        if kind == "ref":
            req = "optional" if p.get("optional") else "REQUIRED"
            mx = f", max {p['max']}" if p.get("max") else ""
            s = f"  {p['id']}: refs to {' / '.join(p.get('kinds', []))}{mx} — {req}{when} — {p['label']}"
        elif kind == "enum":
            opts = []
            for o in p.get("options", []):
                lab = str(o.get("label", ""))
                val = str(o["value"])
                opts.append(val if lab.lower().replace(" ", "_") == val.lower() or lab == val else f"{val} ({lab})")
            if len(opts) > 24:
                opts = opts[:24] + ["…"]
            s = f"  {p['id']}: one of {' | '.join(opts)}; default {json.dumps(p.get('default'))}{when} — {p['label']}"
        elif kind == "lookup":
            table = p.get("table", {})
            sizes = [k for k in (table.get("ISO") or {}) if not k.startswith("_")]
            s = (f"  {p['id']}: standard part lookup, an object with any of {{{', '.join(p.get('levels', []))}}}; default "
                 f"{json.dumps(p.get('default'))}{when} — e.g. {{\"size\": \"M4\"}} (fills in the dimensions below). "
                 f"Standards: {', '.join(k for k in table if not k.startswith('_'))}" + (f"; ISO sizes: {', '.join(sizes)}" if sizes else ""))
        elif kind == "features":
            s = f"  {p['id']}: list of feature ids, e.g. [\"f8\"]{when} — {p['label']}"
        elif kind == "json":
            s = f"  {p['id']}: JSON{when} — {p['label']} (see anvil_feature_help(topic=\"sketch\"); normally use anvil_sketch)"
        elif kind == "string":
            d = str(p.get("default", ""))
            s = f"  {p['id']}: text{when} — {p['label']}" + (f"; default {json.dumps(d[:60])}" if d and len(d) < 60 else "")
        else:
            rng = "".join(f", {k} {p[k]}" for k in ("min", "max") if p.get(k) is not None)
            s = f"  {p['id']}: {kind}, default {json.dumps(p.get('default'))}{rng}{when} — {p['label']}"
        if p.get("help"):
            s += f". {p['help']}"
        out.append(s)
    ex = EXAMPLES.get(fd["type"])
    if ex:
        out.append("Examples:")
        out.extend("  " + e for e in ex)
    else:
        req = {p["id"]: [f"<{'/'.join(p.get('kinds', []))} ref>"] for p in flat if p.get("kind") == "ref" and not p.get("optional")}
        out.append("Example:\n  anvil_add_feature(" + json.dumps(fd["type"]) + ", " + json.dumps(req) + ")")
    if fd["type"] == "code":
        d = next((p.get("default") for p in flat if p.get("id") == "code"), "")
        out.append("Default code (shows what is available):\n" + "\n".join("  " + ln for ln in str(d).splitlines()))
    return "\n".join(out)


@tool("anvil_feature_help", read_only=True)
async def anvil_feature_help(type: str = "", topic: str = "") -> str:
    """How to use a feature type or a concept.
    type: a feature type ("extrude", "hole", "thread", …; several separated by commas) → its parameters with
    kinds, defaults, options and when each applies, plus worked examples.
    topic: "guide" (how to model in Anvil: workflow, recipes, rules — read it once before modelling), "references",
    "queries", "sketch", "expressions", "studies" (simulation), "assembly" (mates, connectors, asm_* operations),
    "custom" (writing new feature types), "materials", "hole_sizes"."""
    out = []
    if topic:
        t = topic.strip().lower()
        if t in ("guide", "workflow", "recipes", "prompt"):
            out.append(guide_text() + "\n" + REFERENCE_HEAD + feature_reference(await API.defs()))
        elif t in TOPICS:
            out.append(TOPICS[t])
        elif t in ("reference", "refs", "ref"):
            out.append(TOPICS["references"])
        elif t in ("query", "selection"):
            out.append(TOPICS["queries"])
        elif t in ("sketches", "sketching"):
            out.append(TOPICS["sketch"])
        elif t in ("expression", "variables", "units"):
            out.append(TOPICS["expressions"])
        elif t in ("study", "simulation", "fea"):
            out.append(TOPICS["studies"])
        elif t in ("custom_feature", "custom_features", "featurescript"):
            out.append(TOPICS["custom"])
        elif t in ("assembly", "assemblies", "mates", "mate"):
            out.append(ASSEMBLY_HELP)
        elif t == "materials":
            mats = (await API.defs())["materials"]
            out.append("Materials (anvil_set_part(id, material=name)); density kg/m³, E MPa, yield MPa:\n" + "\n".join(
                f"  {k}: density {_n(m.get('density'))}, E {_n(m.get('E'))}, yield {_n(m.get('yield'))}" + (f" — {m['note']}" if m.get("note") else "")
                for k, m in mats.items() if not k.startswith("_") and isinstance(m, dict)))
            groups = mats.get("_groups") or {}
            if groups:
                out.append("Magnetic (studies): " + "; ".join(f"{g}: {', '.join(map(str, v))}" for g, v in groups.items() if v))
        elif t in ("hole_sizes", "holes", "fasteners"):
            hs = (await API.defs())["hole_sizes"]
            out.append("Hole sizes (mm): size: clearance close / normal / loose, tap drill, counterbore Ø, countersink Ø, heat-set insert Ø\n" + "\n".join(
                f"  {k}: {_n(v['close'])} / {_n(v['normal'])} / {_n(v['loose'])}, tap {_n(v['tap'])}, cbore {_n(v['cbore'])}, csk {_n(v['csk'])}"
                + (f", insert {_n(v['insert'])}" if "insert" in v else "") for k, v in hs.items()))
        else:
            raise ToolError(f"unknown topic \"{topic}\". Topics: guide, references, queries, sketch, expressions, studies, assembly, custom, materials, hole_sizes")
    for t in [x.strip() for x in type.split(",") if x.strip()]:
        out.append(_help_for(await feature_def(t)))
    if not out:
        defs = await API.defs()
        out.append("Give a feature type or a topic.\nTypes: " + ", ".join(defs["features"])
                   + "\nTopics: guide, references, queries, sketch, expressions, studies, assembly, custom, materials, hole_sizes")
    return "\n\n".join(out)


@tool("anvil_get_feature", read_only=True)
async def anvil_get_feature(id: str) -> str:
    """Everything about one feature: its full parameters (references as stored), status and message. For a sketch:
    the plane frame, every point with coordinates, curves, regions, and every dimension with its id and value (the
    ids you pass to anvil_sketch(sketch_id=..., dimensions={...}))."""
    st = await API.state()
    f = _feature_in(st, id)
    if f is None:
        raise ToolError(f"no feature \"{id}\". Features: " + ", ".join(x["id"] for x in st["doc"]["features"]))
    res = st["results"].get(id, {})
    out = [_status_line(f, res) + (" (suppressed)" if f.get("suppressed") else "")]
    if f["type"] == "sketch":
        out.append("  plane parameter: " + json.dumps(f["params"].get("plane")))
        rep = _sketch_report(st, id, None, full=True)
        out.append(rep or "  (not built: the sketch is rolled back, suppressed or failed)")
    else:
        fd = (await API.defs())["features"].get(f["type"], {})
        flat = {p["id"]: p for p in flat_params(fd.get("params", [])) if "id" in p}
        out.append("Parameters:")
        for k, v in f["params"].items():
            spec = flat.get(k, {})
            if not spec_visible(spec, f["params"]) or (spec.get("_group_if") and not spec_visible({"show_if": spec["_group_if"]}, f["params"])):
                continue                        # not used with the current options
            txt = json.dumps(v)
            if len(txt) > 1500:
                txt = txt[:1500] + "…"
            out.append(f"  {k}: {txt}")
        made = [b["id"] for b in st["bodies"] if b.get("created_by") == id]
        if made:
            out.append("Created part(s): " + ", ".join(made))
    info = {k: v for k, v in (res.get("info") or {}).items() if k not in ("traceback", "handles")}
    if info:
        out.append("Info: " + json.dumps(info)[:600])
    if (res.get("info") or {}).get("traceback"):
        out.append("Traceback:\n" + res["info"]["traceback"][-1200:])
    return "\n".join(out)


# =========================================================================== tools: changing the model
async def _add_feature(ftype, params, name, index, ctx: Ctx, keep_on_error: bool, before=None, created=None, head=""):
    fd = await feature_def(ftype)
    p = await norm_params(fd, params, ctx, creating=True)
    if before is None:
        before = await ctx.describe()
    args = {"type": ftype, "params": p}
    if name:
        args["name"] = name
    if index is not None:
        args["index"] = int(index)
    r = await API.op("add_feature", **args)
    ctx.moved()
    fid, st = r["id"], r["state"]
    res = st["results"].get(fid, {})
    if (ftype == "hole" and res.get("status") == "warn" and "does not cut" in (res.get("message") or "")
            and not {"flip", "direction"} & set(params or {})):
        # The points sit on a plane under / behind the part, so the drill went away from it.  Drilling the other way is
        # what was meant: do it here instead of costing the model another round trip (one undo step either way).
        await API.op("undo")
        r2 = await API.op("add_feature", **{**args, "params": {**p, "flip": True}})
        if r2["state"]["results"].get(r2["id"], {}).get("status") == "ok":
            fid, st = r2["id"], r2["state"]
            head = (head + "\n" if head else "") + ("Drilled the other way (\"flip\": true was set): along the sketch normal the hole "
                                                    "missed the part.")
        else:
            await API.op("undo")
            r = await API.op("add_feature", **args)
            fid, st = r["id"], r["state"]
        res = st["results"].get(fid, {})
    if res.get("status") == "error" and not keep_on_error:
        f = _feature_in(st, fid)
        line = _status_line(f, res)
        rep = _sketch_report(st, fid, created) if ftype == "sketch" else ""
        await API.op("undo")
        tb = (res.get("info") or {}).get("traceback")
        raise FeatureFailed(f"NOT ADDED — the {ftype} failed and was removed again, the model is unchanged.\n  {line}"
                            + (f"\n{rep}" if rep else "") + (f"\n  traceback: {tb[-500:]}" if tb else "")
                            + f"\nFix the parameters and call again (anvil_feature_help(\"{ftype}\") lists them; "
                              f"anvil_query shows what a query selects).")
    return fid, await op_report(st, before, fid, head, created, ctx)


class FeatureFailed(ToolError):
    pass


@tool("anvil_add_feature")
async def anvil_add_feature(type: str, params: dict | None = None, name: str = "", index: int | None = None,
                            keep_on_error: bool = False) -> str:
    """Add a feature at the end of the feature list (or at `index`) and rebuild. Answers with the new feature's id
    and status and what changed in the parts (volume, size, face count).
    type: a feature type of this Anvil (extrude, revolve, fillet, chamfer, shell, hole, pattern, mirror, boolean, plane,
    …; the guide and anvil_overview list them all, custom ones included). For sketches use anvil_sketch.
    params: only what differs from the defaults. Lengths/angles are expressions ("6 mm", "#t*2", or a number in mm /
    degrees). Reference parameters are lists whose items are short strings ("f1" a sketch or part, "f3:points",
    "f3:p1", "top", "z", "face:f2:0") or queries ({"kind":"edge","parallel":"z","convexity":"convex"}).
    anvil_feature_help(type) explains a type's parameters; anvil_feature_help(topic="references") the references.
    name: what the feature is ("Base plate", "Mounting holes").
    A feature that fails is removed again (the model stays as it was) and the reason is returned; pass
    keep_on_error=true to keep the failed feature in the list instead."""
    if type == "sketch" and params and "shapes" in params:
        raise ToolError("to draw shapes use anvil_sketch(plane, shapes); anvil_add_feature(\"sketch\", …) takes raw entities and constraints")
    fid, rep = await _add_feature(type, params, name, index, Ctx(), keep_on_error)
    return rep


@tool("anvil_update_feature")
async def anvil_update_feature(id: str, params: dict | None = None, name: str = "", suppressed: bool | None = None) -> str:
    """Change an existing feature: any subset of its parameters (same forms as anvil_add_feature), its name, or
    suppress / unsuppress it. The model rebuilds; the answer shows the feature's status, any later features that
    broke, and how the parts changed. (anvil_undo reverts it.) To change sketch geometry or dimensions use
    anvil_sketch(sketch_id=...)."""
    return await _update_feature(Ctx(), id, params, name, suppressed)


async def _update_feature(ctx: Ctx, id: str, params, name: str, suppressed) -> str:
    st0 = await ctx.state()
    f = _feature_in(st0, id)
    if f is None:
        raise ToolError(f"no feature \"{id}\". Features: " + ", ".join(f"{x['id']} ({x['type']})" for x in st0["doc"]["features"]))
    if params is None and not name and suppressed is None:
        raise ToolError("nothing to change: give params, name or suppressed")
    before = await ctx.describe()
    args = {"id": id}
    if params is not None:
        if f["type"] == "sketch" and "shapes" in params:
            raise ToolError("to redraw a sketch use anvil_sketch(sketch_id, shapes=[...])")
        args["params"] = await norm_params(await feature_def(f["type"]), params, ctx, creating=False)
    if name:
        args["name"] = name
    if suppressed is not None:
        args["suppressed"] = bool(suppressed)
    r = await API.op("update_feature", **args)
    ctx.moved()
    rep = await op_report(r["state"], before, id, "Updated.", ctx=ctx)
    if r["state"]["results"].get(id, {}).get("status") == "error":
        rep += "\nThe feature now fails: fix it with another anvil_update_feature, or anvil_undo() to go back."
    return rep


@tool("anvil_delete_feature")
async def anvil_delete_feature(id: str) -> str:
    """Delete a feature. Features that referenced what it made will fail; they are listed in the answer
    (anvil_undo brings it back)."""
    return await _delete_feature(Ctx(), id)


async def _delete_feature(ctx: Ctx, id: str) -> str:
    before = await ctx.describe()
    f = next((x for x in before["features"] if x["id"] == id), None)
    if f is None:
        raise ToolError(f"no feature \"{id}\". Features: " + ", ".join(x["id"] for x in before["features"]))
    r = await API.op("delete_feature", id=id)
    ctx.moved()
    return await op_report(r["state"], before, None, f"Deleted {id} {f['type']} \"{f['name']}\".", ctx=ctx)


@tool("anvil_set_variable")
async def anvil_set_variable(name: str, expr: str | float = "", comment: str = "", delete: bool = False) -> str:
    """Create or change a document variable, used in any expression as #name (e.g. name="w", expr="60 mm";
    then "#w/2"). Rebuilds the model and reports what changed. Put the sizes a user will want to tweak in
    variables. delete=true removes the variable."""
    return await _set_variable(Ctx(), name, expr, comment, delete)


async def _set_variable(ctx: Ctx, name: str, expr, comment: str, delete: bool) -> str:
    name = name.lstrip("#").strip()
    before = await ctx.describe()
    if delete:
        r = await API.op("delete_variable", name=name)
        ctx.moved()
        return await op_report(r["state"], before, None, f"Deleted variable #{name}.", ctx=ctx)
    if isinstance(expr, (int, float)):
        expr = f"{_n(expr, 6)} mm"
    if not str(expr).strip():
        raise ToolError("give the value as an expression, e.g. expr=\"60 mm\" (or delete=true to remove the variable)")
    args = {"name": name, "expr": str(expr)}
    if comment:
        args["comment"] = comment
    r = await API.op("set_variable", **args)
    ctx.moved()
    st = r["state"]
    v = next((x for x in st["variables"] if x["name"] == name), {})
    if v.get("error") or v.get("value") is None:
        head = f"Variable #{name} = {expr} — ERROR: {v.get('error') or 'cannot be evaluated'} (it was stored; set it again with a valid expression)"
    else:
        head = f"Variable #{name} = {expr} → {_n(v['value'], 6)} ({v.get('dim')})"
    return await op_report(st, before, None, head, ctx=ctx)


def _sketch_plane_arg(plane):
    if isinstance(plane, str) and plane.strip().startswith("{"):
        try:
            return json.loads(plane)
        except ValueError:
            return plane
    if isinstance(plane, list) and len(plane) == 1:
        return plane[0]
    return plane


async def _doc_variables(ctx: Ctx) -> dict:
    st = await ctx.state()
    vals, _ = units.resolve_variables(st["doc"].get("variables", []))
    return vals


async def _sketch(plane, shapes, name, sketch_id, dimensions, ctx: Ctx, keep_on_error=False):
    before = await ctx.describe()
    if sketch_id:
        st0 = await ctx.state()
        f = _feature_in(st0, sketch_id)
        if f is None or f["type"] != "sketch":
            raise ToolError(f"\"{sketch_id}\" is not a sketch. Sketches: " + (", ".join(x["id"] for x in st0["doc"]["features"] if x["type"] == "sketch") or "none"))
        params = {}
        created = None
        if shapes:
            sk = sketch_macros.build(shapes, await _doc_variables(ctx))
            params["entities"], params["constraints"] = sk["entities"], sk["constraints"]
            created = sk["created"]
        if dimensions:
            if not isinstance(dimensions, dict):
                raise ToolError("dimensions: an object {dimension id: new value}, e.g. {\"k7\": \"80 mm\"}")
            cons = copy.deepcopy(params.get("constraints", f["params"].get("constraints", [])))
            by_id = {c.get("id"): c for c in cons}
            by_macro = {c.get("macro"): c for c in cons if c.get("macro")}
            for key, val in dimensions.items():
                c = by_id.get(key) or by_macro.get(key)
                if c is None or "value" not in c:
                    dims = [f"{c.get('id')}" + (f" [{c['macro']}]" if c.get("macro") else "") + f" = {c['value']}" for c in cons if "value" in c]
                    raise ToolError(f"sketch {sketch_id} has no dimension \"{key}\". Dimensions: " + ("; ".join(dims) or "none"))
                c["value"] = f"{_n(val, 6)} {'deg' if c['type'] == 'angle' else 'mm'}" if isinstance(val, (int, float)) and not isinstance(val, bool) else str(val)
            params["constraints"] = cons
        if plane not in (None, "", []):
            params["plane"] = await norm_refs(_sketch_plane_arg(plane), ["plane", "face"], ctx, "plane")
            if len(params["plane"]) != 1:
                raise ToolError("plane: give exactly one plane or flat face")
        if not params and not name:
            raise ToolError("nothing to change: give shapes (to redraw), dimensions ({id: value}) or plane")
        args = {"id": sketch_id}
        if params:
            args["params"] = params
        if name:
            args["name"] = name
        r = await API.op("update_feature", **args)
        ctx.moved()
        rep = await op_report(r["state"], before, sketch_id, "Sketch updated.", created, ctx)
        return sketch_id, rep
    if plane in (None, "", []):
        raise ToolError("plane: where to sketch — \"top\", \"front\", \"right\", a plane feature id, or a flat face "
                        "(a handle like \"face:f2:4\" or a query like {\"kind\":\"face\",\"normal\":\"+z\",\"at\":\"max z\"})")
    if dimensions:
        raise ToolError("dimensions only applies when editing an existing sketch (give sketch_id)")
    pref = await norm_refs(_sketch_plane_arg(plane), ["plane", "face"], ctx, "plane")
    if len(pref) != 1:
        raise ToolError("plane: give exactly one plane or flat face")
    if pref[0].get("t") == "q":
        found = (await API.post("/api/query", {"q": pref[0], "limit": 5}))["results"]
        if not found:
            raise ToolError(f"plane: the query {json.dumps(pref[0])} finds no face. Try it in anvil_query and adjust.")
        if found[0].get("type") != "plane":
            raise ToolError(f"plane: the query's first match is a {found[0].get('type')} face, not a flat one; add \"type\": \"plane\" or a normal")
    sk = sketch_macros.build(shapes, await _doc_variables(ctx))
    fid, rep = await _add_feature("sketch", {"plane": pref, "entities": sk["entities"], "constraints": sk["constraints"]},
                                  name, None, ctx, keep_on_error, before=before, created=sk["created"])
    return fid, rep


@tool("anvil_sketch")
async def anvil_sketch(plane: str | dict | list = "", shapes: list | dict | None = None, name: str = "", sketch_id: str = "",
                       dimensions: dict | None = None) -> str:
    """Draw a fully constrained, dimensioned sketch from simple shapes (the base for extrude, revolve, hole,
    thread…). Returns the sketch id, its plane frame, the ids and positions of what was made and its regions.

    plane: "top" (XY), "front" (XZ), "right" (YZ), a plane-feature or sketch id, a face handle ("face:f2:4") or a
      face query, e.g. {"kind":"face","normal":"+z","at":"max z"} for the top face of the model.
    shapes: a list; values are mm / degrees or expression strings ("#w/2 - 8"). Origin = sketch origin.
      {"rect": {"w": 60, "h": 40}} centred (cx, cy optional) · {"rect": {"x": 0, "y": 0, "w": 60, "h": 40}} from a corner
      {"circle": {"cx": 0, "cy": 0, "d": 10}} · {"point": {"x": 5, "y": 5}} · {"points": {"at": [[x, y], …]}}
      {"grid": {"nx": 2, "ny": 2, "dx": 44, "dy": 24}} centred grid of points (cx, cy) — e.g. four corner holes
      {"bolt_circle": {"d": 30, "n": 6}} · {"polyline": {"points": [[x, y], …], "closed": true}} · {"line": {"x1","y1","x2","y2"}}
      {"polygon": {"n": 6, "across_flats": 10}} · {"slot": {"x1","y1","x2","y2","width"}} · {"arc": {"cx","cy","r","start","end"}}
      {"spline": {"points": […]}} · any shape may add "construction": true
    Closed shapes nested inside others become holes when the whole sketch is extruded.
    name: a meaningful name ("Base profile", "Hole centres").
    To EDIT a sketch give sketch_id with dimensions={"k7": "80 mm"} (ids from anvil_get_feature) and/or new shapes
    (redraws it in place); plane moves it. More: anvil_feature_help(topic="sketch")."""
    if isinstance(shapes, dict):
        shapes = [shapes]
    fid, rep = await _sketch(plane, shapes, name, sketch_id, dimensions, Ctx())
    return rep


@tool("anvil_batch")
async def anvil_batch(ops: list) -> str:
    """Run several model-changing steps in one call, in order, stopping at the first that fails. The quick way to
    build: one call for variables + sketch + solid + holes + fillets (the window shows each step as it lands).
    Each step is {"tool": "sketch" | "add_feature" | "update_feature" | "delete_feature" | "set_variable" |
    "set_part", …the same arguments as that tool}. "$1", "$2", … inside any string stand for the feature id made by
    step 1, 2, … (so a later step can use an earlier sketch: "profile": ["$1"], "at": ["$3:points"]).
    Example: [{"tool":"set_variable","name":"t","expr":"6 mm"},
              {"tool":"sketch","plane":"top","shapes":[{"rect":{"w":60,"h":40}}],"name":"Base profile"},
              {"tool":"add_feature","type":"extrude","params":{"profile":["$2"],"depth":"#t"},"name":"Plate"}]
    Answers with one block per step (status, sketch frame, warnings) and the change in the parts. Steps before a
    failure stay applied."""
    if not isinstance(ops, list) or not ops:
        raise ToolError("ops: a non-empty list of steps like {\"tool\": \"add_feature\", \"type\": \"extrude\", \"params\": {...}}")
    ctx = Ctx()                 # carried from step to step: each operation answers with the state the next one starts from
    first = await ctx.describe()
    ids: list = []
    lines = []

    def subst(x):
        if isinstance(x, str):
            def rep(m):
                i = int(m.group(1))
                if i < 1 or i > len(ids) or not ids[i - 1]:
                    raise ToolError(f"\"${i}\" refers to step {i}, which made no feature id (steps so far: "
                                    + (", ".join(f"${k + 1}={v or '-'}" for k, v in enumerate(ids)) or "none") + ")")
                return ids[i - 1]
            return re.sub(r"\$(\d+)", rep, x)
        if isinstance(x, list):
            return [subst(i) for i in x]
        if isinstance(x, dict):
            return {k: subst(v) for k, v in x.items()}
        return x

    for n, raw in enumerate(ops, 1):
        try:
            if not isinstance(raw, dict):
                raise ToolError("each step is an object with a \"tool\" key")
            o = subst(raw)
            t = str(o.get("tool") or o.get("op") or o.get("do") or "").replace("anvil_", "")
            a = {k: v for k, v in o.items() if k not in ("tool", "op", "do")}
            fid = None
            if t == "sketch":
                shapes = a.get("shapes")
                fid, rep = await _sketch(a.get("plane", ""), [shapes] if isinstance(shapes, dict) else shapes, a.get("name", ""),
                                         a.get("sketch_id", ""), a.get("dimensions"), ctx)
            elif t in ("add_feature", "add"):
                if "type" not in a:
                    raise ToolError("add_feature needs \"type\"")
                fid, rep = await _add_feature(a["type"], a.get("params"), a.get("name", ""), a.get("index"), ctx, False)
            elif t in ("update_feature", "update"):
                rep = await _update_feature(ctx, a.get("id", ""), a.get("params"), a.get("name", ""), a.get("suppressed"))
                if "The feature now fails" in rep:
                    raise ToolError(rep)
            elif t in ("delete_feature", "delete"):
                rep = await _delete_feature(ctx, a.get("id", ""))
            elif t in ("set_variable", "variable"):
                rep = await _set_variable(ctx, a.get("name", ""), a.get("expr", ""), a.get("comment", ""), bool(a.get("delete", False)))
            elif t in ("set_part", "part"):
                rep = await anvil_set_part(a.get("id", ""), a.get("name", ""), a.get("material", ""), a.get("color", ""), a.get("visible"))
                ctx.moved()
            else:
                raise ToolError(f"unknown tool \"{t}\" (sketch, add_feature, update_feature, delete_feature, set_variable, set_part)")
            ids.append(fid)
            keep = [ln for ln in rep.split("\n") if ln.strip() and not ln.startswith(("Model", "  +", "  ~", "  -", "Parts"))]
            lines.append(f"step {n} ({t}){' → $' + str(n) + ' = ' + fid if fid else ''}:\n" + "\n".join("  " + ln for ln in keep[:14]))
        except (ToolError, sketch_macros.MacroError) as e:
            ctx.moved()
            lines.append(f"step {n} FAILED: {e}")
            lines.append(f"Steps 1–{n - 1} stay applied" + (" (ids: " + ", ".join(f"${k + 1}={v}" for k, v in enumerate(ids) if v) + ")" if any(ids) else "")
                         + f"; steps {n}–{len(ops)} were not run. Fix step {n} and continue from there (use the real ids, not $n).")
            lines.append(_parts_delta(first, await ctx.describe()))
            raise ToolError("\n".join(lines)) from e
    lines.append(_parts_delta(first, await ctx.describe()))
    return "\n".join(lines)


@tool("anvil_undo")
async def anvil_undo(steps: int = 1, redo: bool = False) -> str:
    """Undo the last change(s) to the document (every tool call that changed the model is one step), or redo."""
    before = await API.describe("brief")
    done = 0
    st = None
    for _ in range(max(1, min(int(steps), 50))):
        s0 = await API.state() if st is None else st
        if not (s0["can_redo"] if redo else s0["can_undo"]):
            break
        st = (await API.op("redo" if redo else "undo"))["state"]
        done += 1
    if not done:
        return f"Nothing to {'redo' if redo else 'undo'}."
    feats = ", ".join(f"{f['id']} {f['type']}" for f in st["doc"]["features"][-8:]) or "none"
    return await op_report(st, before, None, f"{'Redid' if redo else 'Undid'} {done} step(s). Features now end with: {feats}.")


@tool("anvil_set_part")
async def anvil_set_part(id: str, name: str = "", material: str = "", color: str = "", visible: bool | None = None) -> str:
    """Set a part's name, material (for mass and simulation; names from anvil_feature_help(topic="materials"),
    e.g. "PETG", "PLA", "Aluminum 6061-T6", "Steel 1018"), colour ("#rrggbb") or visibility."""
    d = await API.describe("brief")
    if id not in {p["id"] for p in d["parts"]}:
        raise ToolError(f"no part \"{id}\". Parts: " + (", ".join(f"{p['id']} \"{p['name']}\"" for p in d["parts"]) or "none"))
    args = {"id": id}
    if name:
        args["name"] = name
    if material:
        mats = [k for k in (await API.defs())["materials"] if not k.startswith("_")]
        if material not in mats:
            ci = {m.lower(): m for m in mats}
            close = difflib.get_close_matches(material.lower(), list(ci), 3, 0.4)
            if material.lower() in ci:
                material = ci[material.lower()]
            else:
                raise ToolError(f"unknown material \"{material}\"." + (f" Did you mean {', '.join(ci[c] for c in close)}?" if close else "")
                                + " Materials: " + ", ".join(mats))
        args["material"] = material
    if color:
        args["color"] = color
    if visible is not None:
        args["visible"] = bool(visible)
    if len(args) == 1:
        raise ToolError("nothing to change: give name, material, color or visible")
    await API.op("set_body", **args)
    return f"Part {id}: " + ", ".join(f"{k} = {v}" for k, v in args.items() if k != "id")


# =========================================================================== tools: inspecting
@tool("anvil_query", read_only=True)
async def anvil_query(q: dict | str, limit: int = 20) -> str:
    """Find faces, edges, vertices or parts by meaning and see what a query selects before using it.
    q: {"kind": "face"|"edge"|"vertex"|"body", …filters}: body, created_by (feature id), role, type (plane, cylinder…;
    line, circle…), normal ("+z"), parallel / perpendicular ("z"), radius, length / area ([min, max]), convexity
    ("convex"/"concave"), of_face (a face reference), inside (box), at ("max z"), near ([x,y,z]) + count.
    Examples: {"kind":"face","normal":"+z","at":"max z"} · {"kind":"edge","parallel":"z","convexity":"convex"} ·
    {"kind":"face","type":"cylinder","radius":2.25}. Full list: anvil_feature_help(topic="queries").
    Each result has a handle ("face:f2:4") usable as a reference right away; flat faces also show the sketch frame
    (uv) a sketch on them would get. In features, prefer passing the query itself: it follows the model."""
    refs = await norm_refs(q, None, Ctx(), "q")
    if len(refs) != 1:
        raise ToolError("q: give one query object")
    ref = refs[0]
    limit = max(1, min(int(limit), 200))
    res = (await API.post("/api/query", {"q": ref, "limit": 2000}))["results"]
    if not res:
        d = await API.describe("brief")
        return ("0 matches for " + json.dumps(ref) + ". Parts: " + (", ".join(f"{p['id']} ({p['faces']} faces)" for p in d["parts"]) or "none")
                + ". Loosen the filters (e.g. drop \"at\" / \"convexity\") or check directions with anvil_render.")
    kinds = {r["kind"] for r in res}
    out = [f"{len(res)} match{'es' if len(res) != 1 else ''}" + (f" (showing {limit})" if len(res) > limit else "") + f" for {json.dumps(ref)}:"]
    for r in res[:limit]:
        k = r["kind"]
        if k == "face":
            s = f"  face:{r['body']}:{r['index']}  {r['type']}, area {_n(r['area'])}, centre {_vec(r['c'])}"
            if r.get("n") and r["type"] == "plane":
                s += f", normal {_dir(r['n'])}"
            if r.get("r") is not None:
                s += f", radius {_n(r['r'])}"
            if r.get("axis") and r["type"] != "plane":
                ax = r["axis"]
                s += f", axis {_dir(ax.get('dir')) if isinstance(ax, dict) else _dir(ax)}"
            s += f", name {r['name']}"
            if r["type"] == "plane" and r.get("n"):
                o, u, v = face_frame(r["c"], r["n"])
                s += f"; uv: u={_dir(u)} v={_dir(v)} @ {_vec(o)}"
        elif k == "edge":
            s = f"  edge:{r['body']}:{r['index']}  {r['type']}, length {_n(r['len'])}, centre {_vec(r['c'])}"
            if r["type"] == "line":
                s += f", {_vec(r['a'])}→{_vec(r['b'])}"
            if r.get("r") is not None:
                s += f", radius {_n(r['r'])}"
            s += f", {r.get('convexity', '')}, between {' & '.join(r.get('faces', []))}"
        elif k == "vertex":
            s = f"  vertex:{r['body']}:{r['index']}  {_vec(r['p'])}"
        elif k == "body":
            s = f"  part {r['id']} \"{r.get('name')}\""
        else:
            s = f"  {k}"
        out.append(s)
    if kinds & {"face", "edge", "vertex"}:
        out.append("Use a handle (\"face:f2:4\") or the query itself as a reference.")
    return "\n".join(out)


@tool("anvil_measure", read_only=True)
async def anvil_measure(refs: list | str | dict) -> str:
    """Measure. One reference → its size (face area, radius; edge length; point position; part volume). Two →
    the minimum distance between them, the XYZ delta, the angle, and the centre distance for circles / cylinders.
    References as in anvil_add_feature: handles from anvil_query ("face:f2:4", "edge:f2:7", "vertex:f2:0"), "f3:p1",
    a part id, or queries (every match is measured)."""
    r = await norm_refs(refs, None, Ctx(), "refs")
    if not r:
        raise ToolError("refs: give one or two references")
    m = await API.post("/api/measure", {"refs": r})
    out = []
    for i in m.get("items", []):
        k = i.get("kind")
        if k == "face":
            s = f"face: {i['type']}, area {_n(i['area'])} mm²"
        elif k == "edge":
            s = f"edge: {i['type']}, length {_n(i['length'])} mm"
        elif k == "point":
            s = f"point at {_vec(i['point'])}"
        elif k == "part":
            s = f"part: volume {_n(i['volume'])} mm³, surface {_n(i['area'])} mm², centre of mass {_vec(i['com'])}"
        else:
            s = str(k)
        if "radius" in i:
            s += f", radius {_n(i['radius'])} (Ø {_n(i['diameter'])})"
        out.append(s)
    if len(out) > 12:
        out = out[:12] + [f"… {len(m['items']) - 12} more"]
    if "distance" in m:
        out.append(f"distance: {_n(m['distance'], 4)} mm (delta xyz {_vec(m.get('delta', []), 4)})")
    if "center_distance" in m:
        out.append(f"centre distance: {_n(m['center_distance'], 4)} mm")
    if "angle" in m:
        out.append(f"angle: {_n(m['angle'], 4)}°" + (" (parallel)" if m.get("parallel") else ""))
    if "total_length" in m:
        out.append(f"total length: {_n(m['total_length'])} mm")
    if "total_area" in m:
        out.append(f"total area: {_n(m['total_area'])} mm²")
    return "\n".join(out)


@tool("anvil_mass_properties", read_only=True)
async def anvil_mass_properties(body: str = "", material: str = "") -> str:
    """Volume, surface area, centre of mass, bounding box and mass of a part (all parts when `body` is empty).
    Mass uses the part's material; pass material="PETG" (any name from anvil_feature_help(topic="materials")) to
    answer "how heavy would this be in …" without changing the document."""
    d = await API.describe("brief")
    ids = [p["id"] for p in d["parts"]]
    if not ids:
        return "There are no parts yet."
    if body and body not in ids:
        raise ToolError(f"no part \"{body}\". Parts: " + ", ".join(ids))
    mats = (await API.defs())["materials"]
    what_if = None
    if material:
        ci = {k.lower(): k for k in mats if not k.startswith("_")}
        if material.lower() not in ci:
            close = difflib.get_close_matches(material.lower(), list(ci), 3, 0.4)
            raise ToolError(f"unknown material \"{material}\"." + (f" Did you mean {', '.join(ci[c] for c in close)}?" if close else "")
                            + " Materials: " + ", ".join(ci.values()))
        what_if = ci[material.lower()]
    out = []
    total = 0.0
    names = {p["id"]: p["name"] for p in d["parts"]}
    for bid in ([body] if body else ids):
        mp = await API.get(f"/api/massprops/{bid}")
        bb = mp["bbox"]
        s = (f"{bid} \"{names[bid]}\": volume {_n(mp['volume_mm3'])} mm³ ({_n(mp['volume_mm3'] / 1000)} cm³), surface {_n(mp['area_mm2'])} mm², "
             f"centre of mass {_vec(mp['com'])}, size {_size(bb)} mm")
        mat = what_if or mp.get("material")
        dens = (mats.get(mat) or {}).get("density") if mat else None
        if dens:
            g = mp["volume_mm3"] * 1e-9 * dens * 1000.0
            total += g
            s += f", mass {_n(g, 2)} g in {mat} ({_n(dens)} kg/m³, solid)" + (" [what-if, not stored]" if what_if else "")
        else:
            s += ", no material set (anvil_set_part(id, material=…) or pass material=…)"
        out.append(s)
    if len(out) > 1 and total:
        out.append(f"total mass {_n(total, 2)} g")
    return "\n".join(out)


VIEWS = ("iso", "iso2", "iso3", "iso4", "front", "back", "left", "right", "top", "bottom")


@tool("anvil_render", read_only=True)
async def anvil_render(view: str = "iso", views: list | None = None, width: int = 1000, height: int = 700,
                       highlight: list | None = None, box: list | None = None, study: str = "", field: str = "",
                       save: str = "") -> list:
    """Look at the model: returns a PNG picture (shaded, with edges; Z up; axis triad at the origin: X red, Y green,
    Z blue). Takes a few seconds, so use it when you need to see the shape (or the user asks for a picture), not to
    confirm what the other tools already told you.
    view: iso (from +x, -y, +z), iso2, iso3, iso4 (the other corners), front (looking along +y), back, left, right,
      top, bottom. views: several at once, tiled into one picture, e.g. ["iso", "top", "front"].
      A view may also be a camera direction [x, y, z] (where the camera sits relative to the model).
    highlight: references / queries to show highlighted (orange), e.g. [{"kind":"edge","parallel":"z"}]: shows
      what a query selects.
    box: [[x0,y0,z0],[x1,y1,z1]] zooms on that region instead of the whole model.
    study + field ("von_mises", "disp", "fos", "T", "B"): the result plot of a finished simulation.
    save: also write the PNG to this path."""
    vs = list(views) if views else [view]
    if len(vs) > 6:
        raise ToolError("at most 6 views in one picture")
    opts_list = []
    for v in vs:
        if isinstance(v, str) and v.strip().startswith("["):
            v = json.loads(v)
        if isinstance(v, (list, tuple)):
            if len(v) != 3 or not any(v):
                raise ToolError(f"a view direction is [x, y, z], got {v!r}")
            opts_list.append(({"dir": [float(c) for c in v]}, "dir " + _vec(v)))
        elif isinstance(v, dict) and "dir" in v:
            opts_list.append((v, "dir " + _vec(v["dir"])))
        elif isinstance(v, str) and v.lower() in VIEWS:
            opts_list.append((v.lower(), v.lower()))
        elif isinstance(v, str) and v.lower() in ("isometric", "default", "3d"):
            opts_list.append(("iso", "iso"))
        else:
            raise ToolError(f"unknown view {v!r}. Views: {', '.join(VIEWS)}, or a camera direction [x, y, z]")
    width, height = max(200, min(int(width), 2000)), max(150, min(int(height), 1600))
    n = len(opts_list)
    cols = 1 if n == 1 else (2 if n <= 4 else 3)
    rows = (n + cols - 1) // cols
    tw, th = (width, height) if n == 1 else (max(360, width // cols), max(270, height // rows))
    base = {"width": tw, "height": th}
    if highlight:
        base["highlight"] = await norm_refs(highlight, None, Ctx(), "highlight")
    if box:
        base["box"] = box
    if study:
        base["study"] = study
        if field:
            base["field"] = field
    pngs = []
    for v, _label in opts_list:
        try:
            r = await API.request("POST", "/api/render", body={**base, "view": v}, raw=True)
        except ApiError as e:
            raise ToolError(f"{e}. Rendering needs a viewer: an open Anvil window, or Chrome/Chromium installed for the "
                            f"headless renderer.") from e
        pngs.append(r.content)
    if n == 1:
        png = pngs[0]
    else:
        from PIL import Image as PILImage, ImageDraw
        sheet = PILImage.new("RGB", (tw * cols, th * rows), (228, 232, 238))
        draw = ImageDraw.Draw(sheet)
        for i, (data, (_, label)) in enumerate(zip(pngs, opts_list)):
            im = PILImage.open(io.BytesIO(data)).convert("RGB")
            x, y = (i % cols) * tw, (i // cols) * th
            sheet.paste(im, (x, y))
            draw.rectangle([x, y, x + tw - 1, y + th - 1], outline=(150, 158, 170))
            draw.rectangle([x + 6, y + 6, x + 14 + 7 * len(label), y + 24], fill=(255, 255, 255))
            draw.text((x + 10, y + 9), label, fill=(30, 34, 40))
        buf = io.BytesIO()
        sheet.save(buf, "PNG", optimize=True)
        png = buf.getvalue()
    note = f"Rendered {', '.join(lbl for _, lbl in opts_list)} ({tw * cols} x {th * rows} px)."
    if save:
        p = os.path.abspath(os.path.expanduser(save))
        with open(p, "wb") as f:
            f.write(png)
        note += f" Saved to {p}."
    d = await API.describe("brief")
    if not d["parts"]:
        note += " Note: the document has no parts yet, so only sketches / the origin are visible."
    from mcp.server.mcpserver import Image
    return [Image(data=png, format="png"), note]


# =========================================================================== tools: documents, export
@tool("anvil_export")
async def anvil_export(format: str = "step", bodies: list | None = None, path: str = "") -> str:
    """Export parts to a file. format: step, stl, 3mf or brep. bodies: part ids (default: every visible part).
    path: where to write (default: an "exports" folder next to the document). Returns the file path."""
    fmt = format.lower().lstrip(".")
    if fmt not in ("step", "stp", "stl", "3mf", "brep", "brp"):
        raise ToolError(f"unknown format \"{format}\": step, stl, 3mf or brep")
    body = {"format": fmt}
    if bodies:
        ids = {p["id"] for p in (await API.describe("brief"))["parts"]}
        bad = [b for b in bodies if b not in ids]
        if bad:
            raise ToolError(f"no part {bad}. Parts: {', '.join(sorted(ids)) or 'none'}")
        body["bodies"] = list(bodies)
    if path:
        p = os.path.abspath(os.path.expanduser(path))
        os.makedirs(os.path.dirname(p), exist_ok=True)
        body["path"] = p
    r = await API.post("/api/export", body)
    try:
        size = os.path.getsize(r["path"])
        return f"Exported {fmt.upper()} to {r['path']} ({size / 1024:.1f} kB)"
    except OSError:
        return f"Exported {fmt.upper()} to {r['path']}"


@tool("anvil_documents", read_only=True)
async def anvil_documents() -> str:
    """List the saved Anvil documents (most recent first) and which one is open."""
    d = await API.get("/api/docs")
    cur = d.get("current")
    out = [f"Documents in {d['dir']}:"]
    for doc in d["docs"][:60]:
        out.append(f"  {'* ' if doc['path'] == cur else '  '}{doc['name']}  ({time.strftime('%Y-%m-%d %H:%M', time.localtime(doc['mtime']))})  {doc['path']}")
    if not d["docs"]:
        out.append("  (none)")
    out.append("Open: " + (cur or "an unsaved document") + ". Use anvil_open(name or path) / anvil_new(name).")
    if d.get("versions"):
        out.append("Saved versions of the open document: " + ", ".join(f"{v['label']} ({v['time']})" for v in d["versions"][-10:]))
    return "\n".join(out)


@tool("anvil_open")
async def anvil_open(path: str) -> str:
    """Open a saved document by name or path (see anvil_documents). The Anvil window switches to it too."""
    p = os.path.expanduser(path)
    if not os.path.exists(p):
        d = await API.get("/api/docs")
        hit = next((x for x in d["docs"] if x["name"] == path or x["name"].lower() == path.lower() or os.path.basename(x["path"]) == path), None)
        if hit is None:
            raise ToolError(f"no document \"{path}\". Documents: " + (", ".join(x["name"] for x in d["docs"]) or "none"))
        p = hit["path"]
    try:
        await API.post("/api/file", {"action": "open", "path": p})
    except ApiError as e:
        raise ToolError(f"could not open {p}: {e}") from e
    return "Opened.\n" + await anvil_overview(feature_types=False)


@tool("anvil_new")
async def anvil_new(name: str = "Untitled") -> str:
    """Create a new, empty document with this name and switch to it (the previous document is already saved)."""
    r = await API.post("/api/file", {"action": "new", "name": name})
    return f"New document \"{name}\" at {r['state'].get('path')}. It is empty: start with anvil_sketch or a primitive."


@tool("anvil_custom_feature")
async def anvil_custom_feature(name: str, source: str = "", delete: bool = False) -> str:
    """Extend Anvil with new feature types: save a Python file of @feature definitions into ~/.anvil/features/
    and load it immediately. Returns load errors, or the new types with their parameters (then use them with
    anvil_add_feature). Read anvil_feature_help(topic="custom") for the API first. name: file name ("boss.py");
    source: the whole file; delete=true removes the file."""
    if not delete and not source.strip():
        cur = await API.get("/api/custom")
        hit = next((f for f in cur["files"] if f["name"] in (name, name + ".py")), None)
        if hit:
            return f"{hit['path']}:\n{hit['source']}" + (f"\nLOAD ERROR:\n{hit['error']}" if hit.get("error") else "")
        return ("Give the Python source. Existing files in " + cur["dir"] + ": " + (", ".join(f["name"] for f in cur["files"]) or "none"))
    before = set((await API.defs(refresh=True))["features"])
    fname = os.path.basename(name if name.endswith(".py") else name + ".py")
    r = await API.post("/api/custom", {"name": fname, "source": source, "delete": bool(delete)})
    defs = await API.defs(refresh=True)
    if delete:
        return f"Deleted {fname} (its feature types stay registered until the Anvil server restarts)."
    if r.get("error"):
        raise ToolError(f"{fname} was saved but did not load:\n{r['error']}\nFix the source and call anvil_custom_feature again.")
    mine = [fd for t, fd in defs["features"].items() if os.path.basename(fd.get("source") or "") == fname]
    new = [fd["type"] for fd in mine if fd["type"] not in before]
    out = [f"Saved and loaded {fname}. Feature types from this file: " + (", ".join(fd["type"] for fd in mine) or "none (did the file call @feature?)")
           + (f" (new: {', '.join(new)})" if new else "")]
    for fd in mine[:4]:
        out.append(_help_for(fd))
    broken = [f"  {f['id']} {f['type']}: {st.get('message')}" for f in r["state"]["doc"]["features"]
              for st in [r["state"]["results"].get(f["id"], {})] if st.get("status") == "error"]
    if broken:
        out.append("Features failing after the reload:\n" + "\n".join(broken))
    return "\n\n".join(out)


# =========================================================================== tools: simulation
async def _norm_study(study: dict, ctx: Ctx) -> dict:
    s = copy.deepcopy(study)

    async def faces(items, what):
        for i, it in enumerate(items or []):
            if isinstance(it, dict) and "faces" in it:
                it["faces"] = await norm_refs(it["faces"], ["face"], ctx, f"{what}[{i}].faces")
    for key in ("fixtures", "loads", "thermal"):
        if key in s and not isinstance(s[key], list):
            raise ToolError(f"study.{key}: a list")
        await faces(s.get(key), key)
    if isinstance(s.get("mesh"), dict):
        await faces(s["mesh"].get("refine"), "mesh.refine")
    return s


SUMMARY_UNITS = {"max_von_mises": "MPa", "max_disp": "mm", "max_T": "°C", "min_T": "°C", "max_B": "T", "energy": "J",
                 "mass_kg": "kg", "heat_flow": "W", "seconds": "s", "reactions": "N per fixture", "applied_total": "N",
                 "forces": "N per group", "torques": "N·m per group", "freqs_hz": "Hz", "max_von_mises_at": "mm",
                 "max_disp_at": "mm"}
SUMMARY_SKIP = {"timings", "dofs", "strain_energy", "type"}


def _summary_text(sm: dict) -> str:
    def val(v):
        if isinstance(v, bool) or v is None:
            return json.dumps(v)
        if isinstance(v, (int, float)):
            return _n(v, 4)
        if isinstance(v, list):
            return "[" + ", ".join(val(x) for x in v) + "]"
        if isinstance(v, dict):
            return "{" + ", ".join(f"{k}: {val(x)}" for k, x in v.items() if k not in ("time_s", "warnings") or x) + "}"
        return str(v)

    lines = []
    for k, v in sm.items():
        if k in SUMMARY_SKIP or (k == "warnings" and not v) or (k.startswith("body_") and isinstance(v, list) and len(v) < 2):
            continue
        unit = SUMMARY_UNITS.get(k)
        lines.append(f"  {k}: {val(v)}" + (f" {unit}" if unit else ""))
    return "\n".join(lines)


@tool("anvil_study")
async def anvil_study(study: dict | None = None, id: str = "", delete: bool = False) -> str:
    """Create or change a simulation study (stored in the document). study: the study object, e.g.
    {"type":"static","name":"Tip load","fixtures":[{"type":"fixed","faces":[{"kind":"face","normal":"-x","at":"min x"}]}],
     "loads":[{"type":"force","faces":[{"kind":"face","normal":"+x","at":"max x"}],"magnitude":"50","direction":"-z"}]}
    Types: static, modal, thermal, magnetic. Format and limits: anvil_feature_help(topic="studies"). Parts need a
    material (anvil_set_part). With id: the given keys replace those of that study; delete=true removes it.
    With no arguments: lists the studies. Then run it with anvil_run_study(id)."""
    ctx = Ctx()
    if delete:
        if not id:
            raise ToolError("give the id of the study to delete")
        await API.op("delete_study", id=id)
        return f"Deleted study {id}."
    if study is None:
        st = await ctx.state()
        studies = st["doc"].get("studies", [])
        if id:
            s = next((x for x in studies if x["id"] == id), None)
            if s is None:
                raise ToolError(f"no study \"{id}\". Studies: " + (", ".join(x["id"] for x in studies) or "none"))
            return json.dumps(s, indent=1)
        return "Studies: " + ("; ".join(f"{s['id']} {s.get('type')} \"{s.get('name')}\"" for s in studies) or "none")
    if not isinstance(study, dict):
        raise ToolError("study: an object, see anvil_feature_help(topic=\"studies\")")
    s = await _norm_study(study, ctx)
    if id:
        await API.op("update_study", id=id, patch=s)
        return f"Updated study {id}. Run it with anvil_run_study(\"{id}\")."
    if s.get("type") not in ("static", "modal", "thermal", "magnetic"):
        raise ToolError("study.type must be static, modal, thermal or magnetic")
    r = await API.op("add_study", study=s)
    d = await API.describe("brief")
    nomat = [p["id"] for p in d["parts"] if not p.get("material")]
    return (f"Added study {r['id']} ({s['type']}). Run it with anvil_run_study(\"{r['id']}\")."
            + (f" Parts without a material: {', '.join(nomat)} — set one with anvil_set_part first." if nomat and s["type"] != "magnetic" else ""))


@tool("anvil_run_study")
async def anvil_run_study(id: str, timeout: float = 600) -> str:
    """Run a simulation study and wait for it (meshing + solving, typically seconds to a few minutes). Returns the
    result summary (e.g. max von Mises stress in MPa, max displacement in mm, minimum factor of safety, reaction
    forces; natural frequencies; magnetic forces). anvil_render(study=id, field="von_mises") shows the plot."""
    try:
        info = await API.post("/api/study/run", {"id": id})
    except ApiError as e:
        if "not connected" in str(e):
            return ("The FEA solvers are not connected in this Anvil build yet, so the study cannot be run (it is saved in "
                    "the document and will run once they are).")
        raise ToolError(f"could not start study {id}: {e}") from e
    t0 = time.time()
    last = info if isinstance(info, dict) else {}
    while time.time() - t0 < float(timeout):
        last = await API.get(f"/api/study/{id}/status")
        state = last.get("state")
        if state in ("done", "error", "cancelled"):
            break
        if state == "none" and time.time() - t0 > 5:
            return f"Study {id} is not running and has no result (the solvers may not be connected in this build)."
        await asyncio.sleep(0.7)
    state = last.get("state")
    if state == "done":
        sm = last.get("summary") or {}
        return (f"Study {id} finished in {_n(last.get('seconds', time.time() - t0), 1)} s."
                + (" (stale: the model changed since)" if last.get("stale") else "") + "\nSummary:\n" + (_summary_text(sm) or "  (empty)")
                + f"\nPlot: anvil_render(study=\"{id}\", field=…).")
    if state == "error":
        raise ToolError(f"study {id} failed: {last.get('error') or last.get('msg')}")
    if state == "cancelled":
        return f"Study {id} was cancelled."
    return (f"Study {id} is still running after {int(timeout)} s ({_n((last.get('progress') or 0) * 100, 0)} %, {last.get('msg', '')}). "
            f"Call anvil_run_study again later to wait for it, or use a coarser mesh.")


# =========================================================================== escape hatch
# =========================================================================== assemblies
async def _asm(action: str, assembly: str = "", **body) -> dict:
    """POST /api/assembly for the assembly meant: the named tab, else the one showing, else the document's first."""
    try:
        return await API.post("/api/assembly", {"action": action, **({"tab": assembly} if assembly else {"any": True}), **body})
    except ApiError as e:
        raise ToolError(str(e) + ("" if assembly else ". The document has no Assembly tab yet: anvil_insert makes one.")) from e


async def _asm_text(tab: str) -> str:
    return (await _asm("describe", tab, detail="brief"))["text"]


def _conn_arg(c, what: str):
    """A connector as the server takes it; object fields that are queries pass through (the server resolves them)."""
    if isinstance(c, str):
        s = c.strip()
        if s.startswith("{"):
            try:
                return _conn_arg(json.loads(s), what)
            except ValueError:
                pass
        return s
    if not isinstance(c, dict) or not ("inst" in c or "ref" in c or "origin" in c):
        raise ToolError(f"{what}: a connector is {{\"inst\": \"i2\", \"face\": {{query}}}}, \"origin\", \"top\", … "
                        f"(got {c!r}). See anvil_feature_help(topic=\"assembly\").")
    out = dict(c)
    for k in ("face", "face2", "edge", "vertex"):
        v = out.get(k)
        if isinstance(v, dict) and v.get("t") in (None, "q"):
            bad = sorted(set(v) - QUERY_KEYS - {"kind"})
            if bad:
                raise ToolError(f"{what}.{k}: unknown filter {', '.join(bad)}. Filters: " + ", ".join(sorted(QUERY_KEYS - {'t', 'body', 'kind'})))
            out[k] = {x: y for x, y in v.items() if x not in ("t", "kind", "body")}
    return out


@tool("anvil_assembly", read_only=True)
async def anvil_assembly(show: str = "summary", assembly: str = "", instance: str = "") -> str:
    """An assembly as text. show: "summary" (instances with positions, mates with status and free values, degrees
    of freedom), "interference", "mass", "bom", or "faces" (the faces and edges of `instance`, for picking
    connectors). assembly: tab id or name (default: the one showing)."""
    show = (show or "summary").lower()
    if show in ("summary", "describe", ""):
        return (await _asm("describe", assembly))["text"]
    if show == "interference":
        r = await _asm("interference", assembly)
        if not r["pairs"]:
            return f"No interference between the {r['instances']} visible parts."
        return "Interfering parts:\n" + "\n".join(f"  {p['a_part']} \"{p['a_name']}\" and {p['b_part']} \"{p['b_name']}\": {_n(p['volume_mm3'])} mm³ in common" for p in r["pairs"])
    if show == "mass":
        m = await _asm("mass", assembly)
        bb = m["bbox"]
        s = f"{len(m['instances'])} parts, volume {_n(m['volume_mm3'])} mm³, size {_size(bb)} mm"
        if "mass_kg" in m:
            s += f", mass {_n(m['mass_kg'] * 1000, 2)} g" + ("" if m.get("complete") else " (parts with a material only)") + f", centre of mass {_vec(m['com'])}"
        else:
            s += f", no materials set (centre of volume {_vec(m['centroid'])})"
        if m["no_material"]:
            s += "\nNo material: " + ", ".join(m["no_material"][:8]) + ("…" if len(m["no_material"]) > 8 else "")
        return s
    if show == "bom":
        b = await _asm("bom", assembly)
        rows = [f"  {r['item']}. {r['name']}" + (f" [{r['config']}]" if r.get("config") else "") + f" × {r['quantity']}"
                + (f", {r['material']}" if r.get("material") else "") + (f", {_n(r['total_kg'] * 1000, 2)} g" if r.get("total_kg") is not None else "") for r in b["rows"]]
        return f"Bill of materials ({b['parts']} parts" + (f", {_n(b['mass_kg'] * 1000, 2)} g" if b.get("mass_kg") is not None else "") + "):\n" + "\n".join(rows)
    if show in ("faces", "geometry"):
        if not instance:
            raise ToolError("show=\"faces\" needs instance (\"i2\")")
        out = []
        for kind in ("face", "edge"):
            r = await _asm("find", assembly, inst=instance, kind=kind, q={}, limit=40)
            out.append(f"{r['count']} {kind}s of {instance} (positions in the assembly):")
            for x in r["results"]:
                s = f"  {kind} {x['index']}: {x['type']}, centre {_vec(x['c'])}"
                if x.get("n"):
                    s += f", normal {_dir(x['n'])}"
                if x.get("axis"):
                    s += f", axis {_dir(x['axis'])}"
                if x.get("r") is not None:
                    s += f", radius {_n(x['r'])}"
                if kind == "edge":
                    s += f", length {_n(x['len'])}"
                out.append(s)
        return "\n".join(out)
    raise ToolError("show is one of: summary, interference, mass, bom, faces")


@tool("anvil_insert")
async def anvil_insert(parts: list | str, assembly: str = "", at: list | None = None, fixed: bool = False, config: str = "") -> str:
    """Insert instances into an assembly and show it (an Assembly tab is made when the document has none).
    parts: part ids ("f2"; "ps2:f2" from another Part Studio) or names, or an Assembly tab id for a sub-assembly.
    at: [x, y, z] for their centre (default: where they are in the Part Studio). fixed: ground them.
    config: a configuration of the Part Studio. Answers with the instance ids."""
    items = [parts] if isinstance(parts, str) else list(parts or [])
    if not items:
        raise ToolError("parts: give part ids, e.g. [\"f2\", \"f3\"]")
    try:
        tab = await API.post("/api/assembly", {"action": "tab", **({"tab": assembly} if assembly else {"any": True})})
    except ApiError:
        if assembly:
            raise ToolError(f"no Assembly tab \"{assembly}\"") from None
        r = await API.op("add_tab", type="assembly")
        tab = {"id": r["state"]["active"], "showing": True}
    src = await API.post("/api/assembly", {"action": "sources", "tab": tab["id"]})
    st = await API.state()
    want = []
    for it in items:
        key = str(it.get("body") if isinstance(it, dict) else it).strip()
        studio, _, body = key.rpartition(":")
        asm = next((a for a in src["assemblies"] if key in (a["tab"], a["name"])), None)
        if asm:
            if not asm["ok"]:
                raise ToolError(f"assembly \"{key}\" cannot be inserted here: {asm['why']}")
            want.append({"asm": asm["tab"]})
            continue
        hit = None
        for s in src["studios"]:
            if studio and studio not in (s["tab"], s["name"]):
                continue
            if not studio and s["tab"] != st.get("studio") and any(body in (p["body"], p["name"]) for x in src["studios"] if x["tab"] == st.get("studio") for p in x["parts"]):
                continue
            p = next((p for p in s["parts"] if body in (p["body"], p["name"])), None)
            if p:
                hit = {"tab": s["tab"], "body": p["body"]}
                break
        if hit is None:
            have = "; ".join(f"{s['tab']}: " + ", ".join(f"{p['body']} \"{p['name']}\"" for p in s["parts"]) for s in src["studios"] if s["parts"])
            raise ToolError(f"no part \"{key}\". Parts: {have or 'none yet'}" + ("; assemblies: " + ", ".join(a["tab"] for a in src["assemblies"]) if src["assemblies"] else ""))
        if config:
            hit["config"] = config
        want.append(hit)
    args = {"parts": want, "tab": tab["id"]}
    if at is not None:
        args["at"] = at
    if fixed:
        args["fixed"] = True
    try:
        r = await API.op("asm_insert", **args)
        if not tab.get("showing"):
            await API.op("activate_tab", id=tab["id"])
    except ApiError as e:
        raise ToolError(str(e)) from e
    return f"Inserted {', '.join(r['ids'])} into {tab['id']}.\n" + await _asm_text(tab["id"])


@tool("anvil_mate")
async def anvil_mate(type: str = "", a: dict | str | None = None, b: dict | str | None = None, id: str = "", flip: bool | None = None,
                     offset: dict | None = None, limits: dict | None = None, value: str | float | None = None, name: str = "",
                     suppressed: bool | None = None, delete: bool = False, assembly: str = "") -> str:
    """Add a mate (type, a, b), edit one (id + what changes), move it to a value (id, value) or delete it (id, delete).
    type: fastened, revolute, slider, planar, cylindrical, ball, parallel, pin_slot, tangent, width.
    a moves, b is the reference: {"inst": "i2", "face": {"type": "cylinder"}} (an axis), {"inst": "i1", "edge":
    {"type": "circle", "at": "max z"}} (a hole rim), {"inst": "i1", "face": {"normal": "+z"}} (a flat face); queries
    are in the part's own coordinates; or "origin" / "top" / "front" / "right". Z axes are aligned: flip=true seats
    two flat faces face to face. offset {x,y,z,rz}; limits {min,max}; value "30 deg" / "5 mm".
    More: anvil_feature_help(topic="assembly")."""
    tab = (await _asm("tab", assembly))["id"]
    if isinstance(value, str):
        value = value.strip().strip("\"'").strip()          # (models sometimes quote the expression twice)
    try:
        if id and delete:
            await API.op("asm_delete", ids=[id], tab=tab)
            return f"Deleted {id}.\n" + await _asm_text(tab)
        args = {"tab": tab}
        if a is not None:
            args["a"] = _conn_arg(a, "a")
        if b is not None:
            args["b"] = _conn_arg(b, "b")
        for k, v in (("flip", flip), ("offset", offset), ("limits", limits), ("suppressed", suppressed)):
            if v is not None:
                args[k] = v
        if name:
            args["name"] = name
        if not id:
            if not type or a is None or b is None:
                raise ToolError("a new mate needs type, a and b (or give id to edit one)")
            if value is not None:
                args["value"] = value if isinstance(value, str) else f"{value}"
            r = await API.op("asm_add_mate", type=type.lower().replace(" ", "_"), **args)
            mid, head = r["id"], "Added"
        else:
            mid, head = id, "Updated"
            if type:
                args["type"] = type.lower().replace(" ", "_")
            if len(args) > 1:
                await API.op("asm_update_mate", id=id, **args)
            if value is not None:
                await API.op("asm_set_value", id=id, value=value if isinstance(value, str) else f"{value}", tab=tab)
                head = "Moved"
    except ApiError as e:
        raise ToolError(f"{e}. See anvil_feature_help(topic=\"assembly\") for connectors." if "connector" in str(e) or "query" in str(e) else str(e)) from e
    text = await _asm_text(tab)
    line = next((ln.strip() for ln in text.split("\n") if ln.strip().startswith(mid + " ")), mid)
    note = ""
    if " — ERROR" in line or " — WARN" in line:
        note = "\nNOTE: this mate has a problem (see its line). Fix its connectors or flip, or delete it."
    return f"{head} {line}{note}\n{text}"


RAW_OPS = ("move_feature{id,index}, set_rollback{index|null}, rename{name}, rename_variable{old,new}, delete_variable{name}, "
           "set_sketch_visible{id,visible}, set_plane_visible{id|ids,visible}, save_version{label}, restore_version{file}, reload_features{}, redo{}, "
           "delete_study{id}, set_body{id,name?,color?,material?,visible?,opacity?}, set_units{units}, add_tab{type,name?}, "
           "activate_tab{id}, rename_tab{id,name}, duplicate_tab{id}, delete_tab{id}, asm_* (anvil_feature_help(topic=\"assembly\"))")


@tool("anvil_op")
async def anvil_op(op: str, args: dict | None = None) -> str:
    """Rarely needed document operations that have no tool of their own: move_feature {id, index} (reorder),
    set_rollback {index or null} (roll the model back to before feature `index`, null = to the end), rename {name}
    (the document), rename_variable {old, new}, set_sketch_visible {id, visible}, set_plane_visible {id | ids, visible} (top / front / right / origin
    or a plane feature id), save_version {label},
    restore_version {file}, reload_features {}.
    Document level: set_units {units: mm|cm|m|in|ft} (bare numbers are then read in that unit; nothing moves),
    add_tab {type: partstudio|assembly, name?}, activate_tab {id}, rename_tab {id, name}, duplicate_tab {id},
    delete_tab {id} (a document has several Part Studios and Assemblies; the feature tools work on the Part Studio
    that is showing).  Assemblies: the asm_* operations beyond anvil_insert / anvil_mate (fix, move, delete, group,
    relations, patterns, replicate) are listed by anvil_feature_help(topic="assembly").
    Returns the feature list afterwards (for an asm_* operation: the assembly)."""
    if op in ("begin_edit", "commit_edit", "cancel_edit"):
        raise ToolError("editing transactions belong to the UI dialogs; use anvil_update_feature instead")
    before = await API.describe("brief")
    try:
        r = await API.op(op, **(args or {}))
    except ApiError as e:
        raise ToolError(f"{e}. Operations: {RAW_OPS}") from e
    st = r["state"]
    extra = {k: v for k, v in r.items() if k not in ("ok", "state")}
    if op.startswith("asm_"):
        return f"{op} done" + (f" ({json.dumps(extra)})" if extra else "") + ".\n" + await _asm_text((args or {}).get("tab") or "")
    head = f"{op} done" + (f" ({json.dumps(extra)})" if extra else "") + ". Features: " + ", ".join(
        f"{f['id']} {f['type']} {st['results'].get(f['id'], {}).get('status')}" for f in st["doc"]["features"])
    return await op_report(st, before, None, head)


def main():
    ap = argparse.ArgumentParser(prog="anvil.mcp_server", description="MCP server for the Anvil CAD app (stdio)")
    ap.add_argument("--url", default=os.environ.get("ANVIL_URL") or DEFAULT_URL,
                    help="the Anvil server (default $ANVIL_URL or http://127.0.0.1:8150); started if nothing answers there")
    a = ap.parse_args()
    API.url = a.url.rstrip("/")
    build_server().run("stdio")


if __name__ == "__main__":
    main()
