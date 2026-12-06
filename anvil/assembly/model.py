"""The assembly document model: instances, mates, relations, connectors, patterns; building the solver problem;
operations; the UI snapshot.

Data (kept in the Assembly tab's dict, see docs/assembly.md):

    instances:  [{"id": "i1", "source": {"doc": path?, "tab": "ps1", "body": "f2", "config"?: row id} | {"asm": "asm2"},
                  "n": 1, "T": [16 numbers, row-major], "name"?, "fixed"?, "visible"?, "color"?,
                  "flexible"?: true, "poses"?: {child id: [16]},          a sub-assembly solved in this assembly
                  "pattern"?: "m7", "seed"?: "i1", "pk"?: [k, l]}]         a copy made by a pattern
    mates:      [{"id", "type": <solver.MATE_ROWS key>, "name", "a": connector, "b": connector, "flip", "reorient",
                  "offset"?, "limits"?, "turns"?: angle in turns once past half a turn, "suppressed"?}
                 | {"type": "tangent", "a", "b", "flip"?, "inside"?}
                 | {"type": "group", "instances": [ids]}
                 | {"type": "gear" | "rack_pinion" | "screw" | "linear", "mates": [mate ids], "ratio" | "travel" | "pitch",
                    "reverse"?, "c"?}
                 | {"type": "linear_pattern" | "circular_pattern", "seeds": [ids], "dir" | "axis", "count", ...}]
    connectors: [{"id": "c4", "name", "conn": connector, "flip"?, "reorient"?, "move"?: {x, y, z, rx, ry, rz}, "hidden"?}]
    positions:  [{"id": "p5", "name", "poses": {instance id: [16]}, "sub"?: {instance id: poses}, "turns"?: {mate id: n}}]
    explodes:   [{"id": "x6", "name", "steps": [{"instances": [ids], "dir": [x, y, z], "distance": expr}]}]
    next_id:    int

"a" is the connector on the instance that moves when the mate is made (the first one picked), "b" the reference.

What the solver sees are *nodes*: one per instance (a rigid sub-assembly is one node carrying all its parts; a
flexible one is a frame node plus one node per child), joined into rigid *clusters* by groups, patterns and the
fixed children of a flexible sub-assembly.  What the viewport draws are *parts*: one per leaf, with the path of
instance ids as its id ("i3.i1").
"""
from __future__ import annotations

import copy
import hashlib
import json
import math
import time
from dataclasses import dataclass, field

import numpy as np

from .. import units
from ..document import DocError
from ..geom import bbox
from . import connectors as C
from .solver import MATE_ROWS, VALUE_ROW, System

MATE_NAMES = {"fastened": "Fastened", "revolute": "Revolute", "slider": "Slider", "planar": "Planar", "cylindrical": "Cylindrical",
              "ball": "Ball", "parallel": "Parallel", "pin_slot": "Pin slot", "width": "Width", "tangent": "Tangent", "group": "Group",
              "gear": "Gear", "rack_pinion": "Rack and pinion", "screw": "Screw", "linear": "Linear",
              "linear_pattern": "Linear pattern", "circular_pattern": "Circular pattern"}
RELATIONS = ("gear", "rack_pinion", "screw", "linear")
PATTERNS = ("linear_pattern", "circular_pattern")
COMP_ROW = {"x": 0, "y": 1, "z": 2, "rz": 5}                         # the components of a mate that can be free values
ROW_COMP = {v: k for k, v in COMP_ROW.items()}
SEP = "."                                                            # joins instance ids into the id of a part inside a sub-assembly ("i3.i1")
IDENTITY = [1.0, 0, 0, 0, 0, 1.0, 0, 0, 0, 0, 1.0, 0, 0, 0, 0, 1.0]
OFFSET_KEYS = ("x", "y", "z", "rx", "ry", "rz")
ORIGIN_FRAMES = {"origin": ((0, 0, 0), (0, 0, 1), (1, 0, 0)), "top": ((0, 0, 0), (0, 0, 1), (1, 0, 0)),
                 "front": ((0, 0, 0), (0, -1, 0), (1, 0, 0)), "right": ((0, 0, 0), (1, 0, 0), (0, 1, 0))}
WORLD_AXES = {"x": (1, 0, 0), "y": (0, 1, 0), "z": (0, 0, 1), "+x": (1, 0, 0), "+y": (0, 1, 0), "+z": (0, 0, 1),
              "-x": (-1, 0, 0), "-y": (0, -1, 0), "-z": (0, 0, -1)}


def new_assembly() -> dict:
    return {"instances": [], "mates": [], "next_id": 1}


# --------------------------------------------------------------------------- small helpers
def _cache(session) -> dict:
    c = session.__dict__.get("_asm_cache")
    if c is None:
        c = session.__dict__["_asm_cache"] = {"info": {}, "conn": {}, "solved": {}, "live": None, "surf": {}}
    return c


def mat(T) -> np.ndarray:
    return np.asarray(T if T is not None else IDENTITY, float).reshape(4, 4)


def flat(M, digits=12) -> list:
    """16 numbers, row-major.  Poses keep 12 decimals: what rounding takes away must stay far below the solver's
    tolerance, or a solved assembly would be nudged again every time it is read back."""
    return [round(float(v), digits) for v in np.asarray(M).reshape(-1)]


def _rigid(M) -> np.ndarray:
    """The nearest rigid transform (poses are stored rounded; keep the rotation part exactly orthonormal)."""
    M = np.array(M, float)
    u, _, vt = np.linalg.svd(M[:3, :3])
    R = u @ vt
    if np.linalg.det(R) < 0:
        u[:, -1] *= -1
        R = u @ vt
    M[:3, :3] = R
    M[3] = (0, 0, 0, 1)
    return M


def _rot(axis: str, deg: float) -> np.ndarray:
    a = math.radians(deg)
    c, s = math.cos(a), math.sin(a)
    M = np.eye(4)
    i, j = {"x": (1, 2), "y": (2, 0), "z": (0, 1)}[axis]
    M[i, i], M[i, j], M[j, i], M[j, j] = c, -s, s, c
    return M


def _rot_about(origin, axis, rad: float) -> np.ndarray:
    from scipy.spatial.transform import Rotation
    a = np.asarray(axis, float)
    M = np.eye(4)
    M[:3, :3] = Rotation.from_rotvec(a / np.linalg.norm(a) * rad).as_matrix()
    o = np.asarray(origin, float)
    M[:3, 3] = o - M[:3, :3] @ o
    return M


def _unit_vars(session) -> dict:
    return units.resolve_variables([], session.doc.data.get("units", "mm"))[0]


def _length(session, v, what="length") -> float:
    if v is None or v == "":
        return 0.0
    try:
        return float(units.length(str(v), _unit_vars(session)))
    except Exception as e:  # noqa: BLE001
        raise DocError(f"{what}: {e}") from e


def _angle(session, v, what="angle") -> float:
    if v is None or v == "":
        return 0.0
    try:
        return float(units.angle(str(v), _unit_vars(session)))
    except Exception as e:  # noqa: BLE001
        raise DocError(f"{what}: {e}") from e


def _number(session, v, what="number") -> float:
    """A plain number or an expression without a unit ("2", "20/40")."""
    if isinstance(v, (int, float)):
        return float(v)
    try:
        return float(units.number(str(v)))
    except Exception as e:  # noqa: BLE001
        raise DocError(f"{what}: cannot read '{v}' as a number") from e


def instance(tab: dict, iid: str) -> dict:
    for i in tab.get("instances", []):
        if i["id"] == iid:
            return i
    raise DocError(f"no instance '{iid}'")


def mate(tab: dict, mid: str) -> dict:
    for m in tab.get("mates", []):
        if m["id"] == mid:
            return m
    raise DocError(f"no mate '{mid}'")


def connector(tab: dict, cid: str) -> dict:
    for c in tab.get("connectors", []):
        if c["id"] == cid:
            return c
    raise DocError(f"no mate connector '{cid}'")


def _new_id(tab: dict, prefix: str) -> str:
    n = int(tab.get("next_id", 1))
    used = {x["id"] for key in ("instances", "mates", "connectors", "positions", "explodes") for x in tab.get(key, [])}
    while any(f"{p}{n}" in used for p in "imcpx"):
        n += 1
    tab["next_id"] = n + 1
    return f"{prefix}{n}"


def _next_n(tab: dict, src: dict, skip=None) -> int:
    """The number of the next instance of a part: counted per part, whatever its configuration."""
    key = {k: v for k, v in (src or {}).items() if k != "config"}
    return max([i.get("n", 1) for i in tab.get("instances", []) if i is not skip and {k: v for k, v in (i.get("source") or {}).items() if k != "config"} == key], default=0) + 1


def is_sub(inst: dict) -> bool:
    return bool((inst.get("source") or {}).get("asm"))


def is_joint(m: dict) -> bool:
    return m.get("type") in MATE_ROWS


def free_comps(mtype: str) -> list:
    """The free values of a mate type that can be shown, set, limited: ["z", "rz"] for a cylindrical mate."""
    rows = MATE_ROWS.get(mtype)
    if rows is None:
        return []
    out = [c for c, r in COMP_ROW.items() if not rows[r]]
    if mtype in ("ball", "parallel"):                                 # the twist is not an angle anyone can name there
        out = [c for c in out if c != "rz"]
    main = ROW_COMP.get(VALUE_ROW.get(mtype))
    return ([main] if main in out else []) + [c for c in out if c != main]


# --------------------------------------------------------------------------- sources (the parts behind instances)
def source_state(session, src: dict):
    """The regenerated Part Studio a source points into (in the instance's configuration), or None when it is gone."""
    try:
        return session.studio_state(src.get("tab"), src.get("doc") or None, src.get("config") or None)
    except Exception:  # noqa: BLE001  (tab deleted, file missing, not a Part Studio, configuration deleted)
        return None


def source_props(session, src: dict) -> dict:
    """Display properties of the source part (name / colour / material chosen in its Part Studio)."""
    try:
        doc = session.external_doc(src["doc"]) if src.get("doc") else session.doc
        return doc.studio_data(src.get("tab")).get("bodies", {}).get(src.get("body"), {}) or {}
    except Exception:  # noqa: BLE001
        return {}


def source_configs(session, src: dict) -> dict:
    """{"rows": [{"id", "name"}], "active": id} of the Part Studio a source points into ({} when it has none)."""
    try:
        doc = session.external_doc(src["doc"]) if src.get("doc") else session.doc
        c = doc.configs(src.get("tab"))
        return {"rows": [{"id": r["id"], "name": r["name"]} for r in c["rows"]], "active": c["active"]}
    except Exception:  # noqa: BLE001
        return {}


def config_name(session, src: dict) -> str | None:
    """The name of an instance's configuration when it is not the Part Studio's first one."""
    cfg = src.get("config")
    if not cfg:
        return None
    rows = source_configs(session, src).get("rows") or []
    if not rows or cfg in (rows[0]["id"], rows[0]["name"]):
        return None
    return next((r["name"] for r in rows if cfg in (r["id"], r["name"])), f"{cfg} (deleted)")


def inst_body(session, inst: dict):
    src = inst.get("source") or {}
    if src.get("asm"):
        return None, None
    st = source_state(session, src)
    return (None, None) if st is None else (st, st.bodies.get(src.get("body")))


def sub_tab(session, inst: dict) -> dict | None:
    try:
        t = session.doc.tab(inst["source"]["asm"])
    except (DocError, KeyError):
        return None
    return t if t.get("type") == "assembly" else None


def body_info(session, body) -> dict:
    """Bounding box, centre and radius of a part in its own coordinates (cached per geometry revision)."""
    cache = _cache(session)["info"]
    key = session.body_mesh_key(body)
    hit = cache.get(key)
    if hit is None:
        if len(cache) > 2000:
            cache.clear()
        bb = bbox(body.shape) or [[0, 0, 0], [0, 0, 0]]
        lo, hi = np.array(bb[0]), np.array(bb[1])
        hit = cache[key] = {"bbox": (lo, hi), "center": (lo + hi) / 2, "radius": max(float(np.linalg.norm(hi - lo)) / 2, 1.0)}
    return hit


def conn_frame(session, state, body, conn: dict):
    """(4x4 local frame, status) of a stored connector on the current geometry of its part (cached)."""
    cache = _cache(session)["conn"]
    key = (session.body_mesh_key(body), json.dumps(conn, sort_keys=True))
    hit = cache.get(key)
    if hit is None:
        if len(cache) > 4000:
            cache.clear()
        hit = cache[key] = C.resolve(state, body, conn)
    return hit


def conn_surface(session, state, body, conn: dict) -> dict:
    cache = _cache(session).setdefault("surf", {})
    key = (session.body_mesh_key(body), json.dumps(conn.get("face"), sort_keys=True))
    hit = cache.get(key)
    if hit is None:
        if len(cache) > 2000:
            cache.clear()
        hit = cache[key] = C.surface(state, body, conn)
    return hit


def part_label(session, inst: dict, body) -> str:
    if is_sub(inst):
        t = sub_tab(session, inst)
        return t["name"] if t else inst.get("part_name") or "Assembly"
    pr = source_props(session, inst.get("source") or {})
    return pr.get("name") or (body.name if body is not None else inst.get("part_name") or "Part")


def inst_name(session, inst: dict, body=None) -> str:
    return inst.get("name") or f"{part_label(session, inst, body)} <{inst.get('n', 1)}>"


def part_color(session, src: dict, st, body) -> str:
    pr = source_props(session, src)
    if pr.get("color"):
        return pr["color"]
    idx = list(st.bodies).index(body.id) if st is not None and body is not None and body.id in st.bodies else 0
    return session.body_color(src.get("body"), idx)


# --------------------------------------------------------------------------- leaves: the parts under an instance
@dataclass
class Leaf:
    path: str                           # "" for a part instance, "i1.i4" inside a sub-assembly
    inst: dict                          # the leaf's own instance dict (in the tab it belongs to)
    state: object
    body: object
    P: np.ndarray                       # pose in the coordinates of the instance asked about
    visible: bool = True
    color: str | None = None


def leaves(session, inst: dict, stack: tuple = ()) -> list:
    """Every part under an instance, with its pose relative to the instance.  A sub-assembly is taken as it is
    solved in its own tab (a flexible one with the child poses this instance keeps)."""
    if not is_sub(inst):
        st, b = inst_body(session, inst)
        return [] if b is None else [Leaf("", inst, st, b, np.eye(4), True, inst.get("color"))]
    sub = sub_tab(session, inst)
    if sub is None or sub.get("id") in stack or len(stack) > 12:
        return []
    solve_tab(session, sub, _stack=stack + (sub.get("id"),))
    over = inst.get("poses") or {} if inst.get("flexible") else {}
    out = []
    for child in sub.get("instances", []):
        Pc = mat(over.get(child["id"]) or child.get("T"))
        for lf in leaves(session, child, stack + (sub.get("id"),)):
            out.append(Leaf(child["id"] + (SEP + lf.path if lf.path else ""), lf.inst, lf.state, lf.body, Pc @ lf.P,
                            lf.visible and child.get("visible", True) is not False, lf.color or child.get("color")))
    return out


def contains(session, tab: dict, target: str, seen=None) -> bool:
    """Does this assembly contain the assembly tab `target`, at any depth?"""
    seen = seen or set()
    if tab.get("id") in seen:
        return False
    seen.add(tab.get("id"))
    for i in tab.get("instances", []):
        if is_sub(i):
            if i["source"]["asm"] == target:
                return True
            sub = sub_tab(session, i)
            if sub is not None and contains(session, sub, target, seen):
                return True
    return False


# --------------------------------------------------------------------------- the solver problem
@dataclass
class Part:
    id: str                             # the drawn body id: the path of instance ids
    node: str
    top: str                            # the top-level instance it belongs to
    leaf: Leaf


@dataclass
class Node:
    id: str
    T0: np.ndarray
    top: str
    parts: list = field(default_factory=list)


@dataclass
class Problem:
    system: System
    cluster: dict                       # node id -> body (cluster) id
    members: dict                       # body id -> [node ids]
    nodes: dict                         # node id -> Node
    parts: dict                         # part id -> Part
    frames: dict = field(default_factory=dict)      # mate id -> (fa, fb, body a, body b): world connector frames at the start
    notes: dict = field(default_factory=dict)       # mate id -> {"status", "message"} decided before solving
    fixed: set = field(default_factory=set)         # body ids that are ground
    info: dict = field(default_factory=dict)        # top-level instance id -> {"missing": bool, "message": str}
    flex: dict = field(default_factory=dict)        # flexible instance id -> [child ids]
    conn_frames: dict = field(default_factory=dict)  # explicit connector id -> (body id | None, world frame at the start)

    def node_of(self, bid: str):
        """The node behind a part id / an instance id (None when there is none)."""
        p = self.parts.get(bid)
        if p is not None:
            return p.node
        return bid if bid in self.nodes else None

    def poses(self) -> dict:
        """node id -> 4x4 pose now."""
        D = self.system.matrices()
        out = {}
        for nid, nd in self.nodes.items():
            d = D.get(self.cluster[nid])
            out[nid] = nd.T0 if d is None else d @ nd.T0
        return out

    def part_poses(self, only_moved=False) -> dict:
        """part id -> 4x4 world pose now (only the parts of bodies the solver can move, if asked)."""
        D = self.system.matrices()
        out = {}
        for pid, p in self.parts.items():
            d = D.get(self.cluster[p.node])
            if d is None and only_moved:
                continue
            T = self.nodes[p.node].T0 @ p.leaf.P
            out[pid] = T if d is None else d @ T
        return out

    def moved(self) -> dict:
        return self.part_poses(only_moved=True)

    def mate_frames(self, mid: str):
        """World connector frames (moving, reference) of a mate at the current poses."""
        fa, fb, ba, bb = self.frames[mid]
        D = self.system.matrices()
        return (D[ba] @ fa if ba in D else fa), (D[bb] @ fb if bb in D else fb)

    def connector_frame(self, cid: str):
        b, F = self.conn_frames[cid]
        D = self.system.matrices()
        return D[b] @ F if b in D else F


def _adjust(session, c: dict) -> np.ndarray:
    """What an explicit connector adds to the frame of the point it was made on: flip, quarter turns, a move."""
    M = np.eye(4)
    if c.get("flip"):
        M = M @ _rot("x", 180.0)
    k = int(c.get("reorient") or 0) % 4
    if k:
        M = M @ _rot("z", 90.0 * k)
    mv = c.get("move") or {}
    if any(mv.get(key) not in (None, "", 0, "0") for key in OFFSET_KEYS):
        O = np.eye(4)
        O[:3, 3] = [_length(session, mv.get(key), f"move {key}") for key in ("x", "y", "z")]
        for key in ("rx", "ry", "rz"):
            a = _angle(session, mv.get(key), f"move {key}")
            if a:
                O = O @ _rot(key[1], a)
        M = M @ O
    return M


def effective_frames(session, m: dict, Fa, Fb):
    """World frames the solver brings together: the moving connector with flip / reorient applied, and the reference
    connector with the offset applied."""
    fa = Fa
    if m.get("flip"):
        fa = fa @ _rot("x", 180.0)
    k = int(m.get("reorient") or 0) % 4
    if k:
        fa = fa @ _rot("z", 90.0 * k)
    fb = Fb
    off = m.get("offset") or {}
    if any(off.get(key) not in (None, "", 0, "0") for key in OFFSET_KEYS):
        O = np.eye(4)
        O[:3, 3] = [_length(session, off.get(key), f"offset {key}") for key in ("x", "y", "z")]
        for key in ("rx", "ry", "rz"):
            a = _angle(session, off.get(key), f"offset {key}")
            if a:
                O = O @ _rot(key[1], a)
        fb = fb @ O
    return fa, fb


def mate_limits(session, m: dict) -> dict:
    """Solver limits {row: (lo, hi)} from a mate's limits: {"min", "max"} for its main value (degrees for a revolute,
    lengths otherwise) and / or {"z": {"min", "max"}, "rz": {...}, "x": ..., "y": ...} per free value."""
    lim = m.get("limits") or {}
    comps = free_comps(m["type"])
    out = {}

    def pair(spec, comp):
        if not isinstance(spec, dict) or (spec.get("min") in (None, "") and spec.get("max") in (None, "")):
            return
        row = COMP_ROW[comp]
        conv = (lambda v: math.radians(_angle(session, v, "limit"))) if row >= 3 else (lambda v: _length(session, v, "limit"))
        lo = None if spec.get("min") in (None, "") else conv(spec["min"])
        hi = None if spec.get("max") in (None, "") else conv(spec["max"])
        if lo is not None and hi is not None and lo > hi:
            lo, hi = hi, lo
        out[row] = (lo, hi)

    if comps:
        pair(lim, comps[0])
    for comp in comps:
        pair(lim.get(comp), comp)
    return out


class _Build:
    """Collects nodes, rigid unions and solver mates while walking an assembly (and its flexible sub-assemblies)."""

    def __init__(self, session):
        self.session = session
        self.nodes, self.parts = {}, {}
        self.parent = {}
        self.fixed_nodes = set()
        self.mates, self.relations, self.extras = [], [], []
        self.frames, self.notes, self.info, self.flex = {}, {}, {}, {}
        self.conn_nodes = {}

    def find(self, x):
        p = self.parent
        while p[x] != x:
            p[x] = p[p[x]]
            x = p[x]
        return x

    def union(self, a, b):
        self.parent[self.find(b)] = self.find(a)

    def add_node(self, nid, T0, top):
        self.nodes[nid] = Node(nid, T0, top)
        self.parent[nid] = nid
        return self.nodes[nid]

    def add_parts(self, node: Node, base: str, lvs: list):
        for lf in lvs:
            pid = base + (SEP + lf.path if lf.path else "")
            p = Part(pid, node.id, node.top, lf)
            node.parts.append(p)
            self.parts[pid] = p

    # ---- one assembly (the tab itself: prefix "", or a flexible sub-assembly: prefix "i3.")
    def collect(self, tab: dict, prefix="", Tp=None, over=None, top=None, frame=None):
        s = self.session
        Tp = np.eye(4) if Tp is None else Tp
        over = over or {}
        nested = bool(prefix)
        for inst in tab.get("instances", []):
            nid = prefix + inst["id"]
            T0 = Tp @ mat(over.get(inst["id"]) or inst.get("T"))
            t = top or inst["id"]
            node = self.add_node(nid, T0, t)
            sub = sub_tab(s, inst) if is_sub(inst) else None
            if is_sub(inst) and sub is not None and inst.get("flexible") and not nested:
                solve_tab(s, sub, _stack=(tab.get("id"), sub.get("id")))
                self.flex[nid] = [c["id"] for c in sub.get("instances", [])]
                self.collect(sub, nid + SEP, T0, inst.get("poses") or {}, t, nid)
                kids = [nid + SEP + c["id"] for c in sub.get("instances", [])]
                base = [nid + SEP + c["id"] for c in sub.get("instances", []) if c.get("fixed")] or kids[:1]
                for k in base:
                    self.union(nid, k)
                if not kids:
                    self.info[nid] = {"missing": True, "message": "This sub-assembly is empty"}
            else:
                lvs = leaves(s, inst, (tab.get("id"),))
                self.add_parts(node, nid, lvs)
                if not lvs and not nested:
                    msg = ("The assembly this instance was made from no longer exists" if sub is None else "This sub-assembly has no parts") if is_sub(inst) \
                        else "The part this instance was made from no longer exists"
                    if not is_sub(inst) and (inst.get("source") or {}).get("config") and not source_configs(s, inst["source"]).get("rows"):
                        msg = "The Part Studio this instance was made from no longer exists"
                    self.info[nid] = {"missing": True, "message": msg}
                if not lvs:
                    self.fixed_nodes.add(nid)
            if inst.get("fixed"):
                if nested:
                    self.union(frame, nid)
                else:
                    self.fixed_nodes.add(nid)
            if inst.get("pattern") and inst.get("seed") and prefix + inst["seed"] in self.parent:
                self.union(prefix + inst["seed"], nid)
        ids = {i["id"] for i in tab.get("instances", [])}
        for m in tab.get("mates", []):
            mid = prefix + m["id"]
            if m["type"] != "group":
                continue
            if m.get("suppressed"):
                self.notes[mid] = {"status": "suppressed", "message": ""}
                continue
            mem = [i for i in m.get("instances", []) if i in ids]
            if len(mem) < 2:
                self.notes[mid] = {"status": "error", "message": "A group needs at least two instances"}
                continue
            for i in mem:
                self.union(prefix + mem[0], prefix + i)
                for k in self.flex.get(prefix + i, []):          # a grouped flexible sub-assembly is rigid
                    self.union(prefix + mem[0], prefix + i + SEP + k)

    # ---- connectors
    def conn_world(self, tab: dict, prefix: str, conn: dict, Tp, frame, depth=0):
        """(node id | None = ground, world frame at the start, status) of a mate's connector."""
        s = self.session
        if conn.get("ref"):
            if depth > 4:
                raise DocError("mate connectors refer to each other in a loop")
            c = connector(tab, conn["ref"])
            node, F, status = self.conn_world(tab, prefix, c["conn"], Tp, frame, depth + 1)
            return node, F @ _adjust(s, c), status
        if conn.get("inst") is None:
            return frame, Tp @ C.frame_from_json(conn.get("frame") or {}), "ok"
        pid = prefix + conn["inst"] + (SEP + conn["leaf"] if conn.get("leaf") else "")
        part = self.parts.get(pid)
        if part is None:
            if prefix + conn["inst"] not in self.nodes:
                raise DocError("An instance of this mate was deleted")
            raise DocError("A part of this mate no longer exists")
        Cl, status = conn_frame(s, part.leaf.state, part.leaf.body, conn)
        return part.node, self.nodes[part.node].T0 @ part.leaf.P @ Cl, status

    def surf_world(self, prefix: str, conn: dict):
        pid = prefix + (conn.get("inst") or "") + (SEP + conn["leaf"] if conn.get("leaf") else "")
        part = self.parts.get(pid)
        if part is None:
            raise DocError("A part of this mate no longer exists")
        g = conn_surface(self.session, part.leaf.state, part.leaf.body, conn)
        T = self.nodes[part.node].T0 @ part.leaf.P
        return part.node, {"type": g["type"], "p": (T @ np.append(g["p"], 1.0))[:3], "d": T[:3, :3] @ np.asarray(g["d"], float), "r": g["r"]}

    def collect_mates(self, tab: dict, prefix="", Tp=None, frame=None, drive=None):
        s = self.session
        Tp = np.eye(4) if Tp is None else Tp
        cl = lambda nid: None if nid is None else self.find(nid)      # noqa: E731
        for c in tab.get("connectors", []) if not prefix else []:
            try:
                node, F, _ = self.conn_world(tab, prefix, {"ref": c["id"]}, Tp, frame)
                self.conn_nodes[c["id"]] = (node, F)
            except Exception:  # noqa: BLE001
                pass
        by_id = {m["id"]: m for m in tab.get("mates", [])}
        for m in tab.get("mates", []):
            mid = prefix + m["id"]
            t = m["type"]
            if t == "group" or t in PATTERNS:
                if t in PATTERNS:
                    self.notes.setdefault(mid, {"status": "suppressed" if m.get("suppressed") else "ok", "message": ""})
                continue
            if m.get("suppressed"):
                self.notes[mid] = {"status": "suppressed", "message": ""}
                continue
            try:
                if t in RELATIONS:
                    self.relations.append(self._relation(tab, prefix, m, by_id))
                    continue
                if t == "tangent":
                    na, ga = self.surf_world(prefix, m["a"])
                    nb, gb = self.surf_world(prefix, m["b"])
                    if cl(na) == cl(nb):
                        raise DocError("Both faces are on the same instance or group")
                    if ga["type"] == gb["type"] == "plane":
                        raise DocError("Two flat faces cannot be tangent: use a planar mate")
                    round_pair = "plane" not in (ga["type"], gb["type"])
                    self.extras.append({"id": mid, "kind": "tangent", "a": cl(na), "b": cl(nb), "ga": ga, "gb": gb,
                                        "sign": -1.0 if (m.get("flip") and not round_pair) else 1.0,
                                        "inside": bool(m.get("inside")) != bool(m.get("flip")) if round_pair else False})
                    self.frames[mid] = (C.frame_matrix(ga["p"], ga["d"]), C.frame_matrix(gb["p"], gb["d"]), cl(na), cl(nb))
                    continue
                if t not in MATE_ROWS:
                    raise DocError(f"Unknown mate type '{t}'")
                na, Fa, sa = self.conn_world(tab, prefix, m["a"], Tp, frame)
                nb, Fb, sb = self.conn_world(tab, prefix, m["b"], Tp, frame)
                if cl(na) == cl(nb):
                    raise DocError("Both connectors are on the same instance or group" if (m["a"].get("inst"), m["a"].get("leaf")) != (m["b"].get("inst"), m["b"].get("leaf"))
                                   else "Both connectors are on the same instance")
                fa, fb = effective_frames(s, m, Fa, Fb)
                limits = mate_limits(s, m)
            except Exception as e:  # noqa: BLE001
                self.notes[mid] = {"status": "error", "message": str(e)}
                continue
            if "lost" in (sa, sb):
                self.notes[mid] = {"status": "warn", "message": "The geometry this mate was picked on is gone; it keeps its last position on the part"}
            sm = {"id": mid, "type": t, "a": cl(na), "b": cl(nb), "fa": fa, "fb": fb, "limits": limits, "turns": m.get("turns") or 0}
            if drive and mid in drive:
                sm["drive"] = dict(drive[mid])
            self.mates.append(sm)
            self.frames[mid] = (fa, fb, cl(na), cl(nb))

    def _relation(self, tab, prefix, m, by_id) -> dict:
        s = self.session
        t = m["type"]
        ms = [by_id.get(x) for x in m.get("mates") or []]
        if any(x is None for x in ms) or len(ms) != (1 if t == "screw" else 2):
            raise DocError("A mate of this relation was deleted")
        if any(x.get("suppressed") for x in ms):
            raise DocError("A mate of this relation is suppressed")
        sgn = -1.0 if m.get("reverse") else 1.0

        def has(x, comp):
            return comp in free_comps(x["type"])
        if t == "gear":
            if not all(has(x, "rz") for x in ms):
                raise DocError("A gear relation joins two mates that turn (revolute or cylindrical)")
            terms = [(ms[1]["id"], 5, 1.0), (ms[0]["id"], 5, -sgn * _number(s, m.get("ratio", 1), "ratio"))]
        elif t == "linear":
            if not all(x["type"] in ("slider", "cylindrical", "pin_slot") for x in ms):
                raise DocError("A linear relation joins two mates that slide (slider, cylindrical or pin slot)")
            terms = [(ms[1]["id"], VALUE_ROW[ms[1]["type"]], 1.0), (ms[0]["id"], VALUE_ROW[ms[0]["type"]], -sgn * _number(s, m.get("ratio", 1), "ratio"))]
        elif t == "rack_pinion":
            rot = next((x for x in ms if x["type"] == "revolute"), None) or next((x for x in ms if has(x, "rz")), None)
            lin = next((x for x in ms if x is not rot and x["type"] in ("slider", "cylindrical", "pin_slot")), None)
            if rot is None or lin is None:
                raise DocError("A rack and pinion relation joins a revolute mate and a slider mate")
            terms = [(lin["id"], VALUE_ROW[lin["type"]], 1.0), (rot["id"], 5, -sgn * _length(s, m.get("travel", "10 mm"), "travel per turn") / (2 * math.pi))]
        else:
            if ms[0]["type"] != "cylindrical":
                raise DocError("A screw relation goes on a cylindrical mate")
            terms = [(ms[0]["id"], 2, 1.0), (ms[0]["id"], 5, -sgn * _length(s, m.get("pitch", "1 mm"), "pitch") / (2 * math.pi))]
        return {"id": prefix + m["id"], "terms": [(prefix + mid, row, c) for mid, row, c in terms], "c": m.get("c")}


def build(session, tab: dict, hold=(), free_only=None, drive=None) -> Problem:
    """Turn the tab into a solver problem at the stored poses.

    hold: instance / node ids whose bodies are treated as fixed for this solve.
    free_only: if given, only the bodies of these node ids may move.
    drive: {mate id: {row: value in solver units}} drives free values of mates."""
    B = _Build(session)
    B.collect(tab)
    B.collect_mates(tab, drive=drive)
    for fid, kids in B.flex.items():
        inst = instance(tab, fid)
        sub = sub_tab(session, inst)
        if sub is not None:
            B.collect_mates(sub, fid + SEP, B.nodes[fid].T0, fid)
    cluster = {nid: B.find(nid) for nid in B.nodes}
    members = {}
    for nid in B.nodes:
        members.setdefault(cluster[nid], []).append(nid)
    hold = set(hold)
    fixed = {cid for cid, mem in members.items() if any(n in B.fixed_nodes or n in hold or B.nodes[n].top in hold for n in mem)}
    if free_only is not None:
        keep = {cluster[n] for n in free_only if n in cluster}
        fixed |= {cid for cid in members if cid not in keep}

    sys_bodies = []
    for cid, mem in members.items():
        lo, hi = np.full(3, np.inf), np.full(3, -np.inf)
        for nid in mem:
            nd = B.nodes[nid]
            for p in nd.parts:
                bi = body_info(session, p.leaf.body)
                c = (nd.T0 @ p.leaf.P @ np.append(bi["center"], 1.0))[:3]
                lo, hi = np.minimum(lo, c - bi["radius"]), np.maximum(hi, c + bi["radius"])
        if not np.isfinite(lo).all():
            lo = hi = B.nodes[mem[0]].T0[:3, 3]
        sys_bodies.append({"id": cid, "center": (lo + hi) / 2, "radius": max(float(np.linalg.norm(hi - lo)) / (2 * math.sqrt(3)), 1.0),
                           "fixed": cid in fixed})
    # connectors were resolved to nodes while the unions were still being made: name their clusters now
    remap = lambda b: None if b is None else cluster.get(b, b)          # noqa: E731
    for sm in B.mates:
        sm["a"], sm["b"] = remap(sm["a"]), remap(sm["b"])
    for ex in B.extras:
        ex["a"], ex["b"] = remap(ex["a"]), remap(ex["b"])
    frames = {mid: (fa, fb, remap(a), remap(b)) for mid, (fa, fb, a, b) in B.frames.items()}
    system = System(sys_bodies, B.mates, relations=B.relations, extras=B.extras)
    known = set(system.mate_ids)
    for r in B.relations:
        if any(mid not in known for mid, _, _ in r["terms"]):
            B.notes[r["id"]] = {"status": "error", "message": "A mate of this relation has a problem"}
    return Problem(system, cluster, members, B.nodes, B.parts, frames, B.notes, fixed, B.info, B.flex,
                   {cid: (remap(n), F) for cid, (n, F) in B.conn_nodes.items()})


def component(tab: dict, prob: Problem, nid: str) -> set:
    """Node ids of every body connected to this node's body through active mates (ground stops the walk)."""
    start = prob.cluster.get(nid)
    if start is None:
        return set()
    adj = {}
    for fa, fb, ba, bb in prob.frames.values():
        adj.setdefault(ba, set()).add(bb)
        adj.setdefault(bb, set()).add(ba)
    # a relation ties the parts of its mates together even though no mate joins them (a rack and its pinion)
    sm = prob.system.mates
    for r in prob.system.relations:
        bs = {b for k, _, _ in r["terms"] for b in (sm[k].get("a"), sm[k].get("b")) if b is not None and b not in prob.fixed}
        for b in bs:
            adj.setdefault(b, set()).update(bs - {b})
    seen, todo = {start}, [start]
    while todo:
        c = todo.pop()
        if c in prob.fixed or c is None:
            continue
        for o in adj.get(c, ()):
            if o not in seen:
                seen.add(o)
                todo.append(o)
    return {n for c in seen for n in prob.members.get(c, [])}


def mate_value(m: dict, values) -> tuple:
    """(value, unit) of a mate's main free motion for display: degrees for a revolute, mm otherwise."""
    row = VALUE_ROW.get(m["type"])
    if row is None or values is None:
        return None, None
    return (math.degrees(values[row]), "deg") if row >= 3 else (values[row], "mm")


def mate_values(m: dict, values) -> dict:
    """Every free value of a mate: {"z": mm, "rz": degrees}."""
    if values is None:
        return {}
    return {c: (math.degrees(values[COMP_ROW[c]]) if c == "rz" else values[COMP_ROW[c]]) for c in free_comps(m["type"])}


def _order(prob: Problem) -> list:
    """Bodies from the ground outward (breadth first), then the rest in list order: the order joint freedom is counted in."""
    adj = {}
    for fa, fb, ba, bb in prob.frames.values():
        ga = None if (ba is None or ba in prob.fixed) else ba
        gb = None if (bb is None or bb in prob.fixed) else bb
        adj.setdefault(ga, []).append(gb)
        adj.setdefault(gb, []).append(ga)
    seen, order, todo = {None}, [], [None]
    rest = [c for c in prob.members if c not in prob.fixed]
    while True:
        while todo:
            c = todo.pop(0)
            for o in adj.get(c, ()):
                if o not in seen:
                    seen.add(o)
                    order.append(o)
                    todo.append(o)
        nxt = next((c for c in rest if c not in seen), None)
        if nxt is None:
            return order
        seen.add(nxt)
        order.append(nxt)
        todo.append(nxt)


def summarise(session, tab: dict, prob: Problem, rep: dict, ms: float) -> dict:
    """What the UI shows about a solve: per-mate status / value / connector frames, per-instance freedom."""
    an = prob.system.analyse(order=_order(prob))
    bad = [mid for mid, r in rep["mates"].items() if not r["ok"]]
    names = {m["id"]: m.get("name", m["id"]) for m in tab.get("mates", [])}
    mates = {}
    for m in tab.get("mates", []):
        mid = m["id"]
        out = dict(prob.notes.get(mid) or {"status": "ok", "message": ""})
        r = rep["mates"].get(mid)
        if r is not None:
            out["residual"] = r["residual"]
            v, u = mate_value(m, r["values"])
            if v is not None:
                out["value"], out["unit"] = v, u
                if m["type"] == "cylindrical":
                    out["value2"], out["unit2"] = math.degrees(r["values"][5]), "deg"
            vals = mate_values(m, r["values"]) if is_joint(m) else {}
            if vals:
                out["values"] = vals
            if mid in prob.frames:
                fa, fb = prob.mate_frames(mid)
                out["frames"] = {"a": flat(fa, 7), "b": flat(fb, 7)}
            if not r["ok"]:
                others = [names.get(x, x) for x in bad if x != mid]
                out["status"] = "error"
                out["message"] = ("Cannot be satisfied together with " + ", ".join(others[:4]) + ("…" if len(others) > 4 else "")
                                  if others else "Cannot be satisfied: it conflicts with a fixed or grouped instance, or with its own limits")
        mates[mid] = out
    inst = {}
    for nid in prob.nodes:
        cid = prob.cluster[nid]
        d = dict(prob.info.get(nid) or {})
        d["dof"] = 0 if cid in prob.fixed else an["joints"].get(cid, 6)       # (the members of a rigid group all show the group's)
        d["motion"] = 0 if cid in prob.fixed else an["bodies"].get(cid, 6)
        inst[nid] = d
    conns = {cid: flat(prob.connector_frame(cid), 7) for cid in prob.conn_frames}
    return {"ok": rep["ok"] and not any(x.get("status") == "error" for x in mates.values()), "solved": rep["ok"], "ms": round(ms, 3),
            "iterations": rep["iterations"], "residual": rep["residual"], "dof": an["dof"], "redundant": an["redundant"],
            "mates": mates, "instances": inst, "connectors": conns,
            "relc": {r["id"]: r["c"] for r in prob.system.relations}}


def _key(session, tab: dict, memo=None) -> str:
    """Everything a solve depends on: the tab's content, the geometry revision of every part used, and the same of
    every assembly it contains."""
    memo = {} if memo is None else memo
    tid = tab.get("id")
    if tid in memo:
        return memo[tid] or ""
    memo[tid] = None                                             # guards a loop
    revs = []
    for i in tab.get("instances", []):
        if is_sub(i):
            sub = sub_tab(session, i)
            revs.append(None if sub is None else _key(session, sub, memo))
        else:
            _, b = inst_body(session, i)
            revs.append(None if b is None else session.body_mesh_key(b))
    blob = json.dumps([tab.get("instances"), tab.get("mates"), tab.get("connectors"), revs, session.doc.data.get("units")], sort_keys=True, default=str)
    memo[tid] = hashlib.sha1(blob.encode()).hexdigest()
    return memo[tid]


def solve_tab(session, tab: dict, prefer=None, drive=None, force=False, _stack=()) -> dict:
    """Solve the assembly from its stored poses, store the new poses in the tab, and return the summary.

    prefer: an instance id that should do the moving if that is enough (the first-picked side of a new mate).
    drive: {mate id: {row: value}}: move there, then describe the assembly without the drive.
    Results are cached on everything they depend on, so calling this for every snapshot is cheap."""
    cache = _cache(session)["solved"]
    key = _key(session, tab)
    if not force and not drive and prefer is None:
        hit = cache.get(tab.get("id"))
        if hit and hit[0] == key:
            return hit[1]
    t0 = time.perf_counter()
    changed = sync_patterns(session, tab)
    place_patterns(session, tab)
    if prefer is not None:
        # first with everything else held still (the picked part comes to the others); kept if that is enough
        p = build(session, tab, free_only=[n for n in _nodes_of(tab, prefer)], drive=drive)
        mine_b = {p.cluster[n] for n in p.nodes if n == prefer or n.startswith(prefer + SEP)}
        if mine_b & set(p.system.index):
            r = p.system.solve()
            mine = [mid for mid, (_, _, ba, bb) in p.frames.items() if ba in mine_b or bb in mine_b]
            if all(r["mates"][mid]["ok"] for mid in mine if mid in r["mates"]):
                store(session, tab, p)
                place_patterns(session, tab)
    prob = build(session, tab, drive=drive)
    rep = prob.system.solve()
    store(session, tab, prob)
    if place_patterns(session, tab) or drive:
        # copies of a pattern follow their seeds; a driven value is not a mate: describe the assembly as it is without it
        prob = build(session, tab)
        rep = prob.system.solve()
        store(session, tab, prob)
        place_patterns(session, tab)
    ms = (time.perf_counter() - t0) * 1e3
    summary = summarise(session, tab, prob, rep, ms)
    for m in tab.get("mates", []):                                # a relation keeps the offset it was made at
        if m["type"] in RELATIONS and m.get("c") is None and m["id"] in summary["relc"]:
            m["c"] = round(float(summary["relc"][m["id"]]), 12)
    summary["patterns_changed"] = changed
    cache[tab.get("id")] = (_key(session, tab), summary)
    return summary


def _nodes_of(tab: dict, iid: str) -> list:
    """Node ids an instance may own (itself and, when it is a flexible sub-assembly, its children)."""
    try:
        inst = instance(tab, iid)
    except DocError:
        return [iid]
    out = [iid]
    if inst.get("flexible"):
        out += [f"{iid}{SEP}{k}" for k in (inst.get("poses") or {})]
    return out


def store(session, tab: dict, prob: Problem):
    """Write the solved poses (and the turn counts of the mates) back into the tab."""
    poses = prob.poses()
    for i in tab.get("instances", []):
        M = poses.get(i["id"])
        if M is None:
            continue
        new = flat(_rigid(M))
        if new != i.get("T"):
            i["T"] = new
        if i["id"] in prob.flex:
            inv = np.linalg.inv(_rigid(M))
            sub = {}
            for k in prob.flex[i["id"]]:
                Mk = poses.get(f"{i['id']}{SEP}{k}")
                if Mk is not None:
                    sub[k] = flat(_rigid(inv @ Mk))
            if sub != i.get("poses"):
                i["poses"] = sub
    if prob.system.K:
        val = prob.system.values()
        k_of = {mid: k for k, mid in enumerate(prob.system.mate_ids)}
        for m in tab.get("mates", []):
            k = k_of.get(m["id"])
            if k is None or not prob.system.follow[k]:
                continue
            n = round(float(val[k, 5]) / (2 * math.pi), 6) if abs(val[k, 5]) > math.pi + 1e-9 else 0     # only past half a turn
            if n != (m.get("turns") or 0):
                if n:
                    m["turns"] = n
                else:
                    m.pop("turns", None)


# --------------------------------------------------------------------------- patterns
def _pattern_dir(session, tab: dict, spec, what="direction"):
    """(origin, unit direction) in world coordinates of a pattern's direction / axis: a world axis ("x", "-z") or a
    connector on an instance (its Z axis; it moves with that instance)."""
    if spec is None:
        raise DocError(f"a pattern needs a {what}")
    if isinstance(spec, str) or (isinstance(spec, dict) and spec.get("axis") and not spec.get("inst")):
        name = (spec if isinstance(spec, str) else spec["axis"]).lower()
        if name not in WORLD_AXES:
            raise DocError(f"{what}: '{name}' is not x, y, z (or -x ...)")
        return np.zeros(3), np.array(WORLD_AXES[name], float)
    F = conn_world_now(session, tab, spec)
    return F[:3, 3], F[:3, 2]


def conn_world_now(session, tab: dict, conn: dict) -> np.ndarray:
    """World frame of a connector at the stored poses (outside a solve)."""
    if conn.get("ref"):
        c = connector(tab, conn["ref"])
        return conn_world_now(session, tab, c["conn"]) @ _adjust(session, c)
    if conn.get("inst") is None:
        return C.frame_from_json(conn.get("frame") or {})
    inst = instance(tab, conn["inst"])
    for lf in leaves(session, inst, (tab.get("id"),)):
        if lf.path == (conn.get("leaf") or ""):
            return mat(inst.get("T")) @ lf.P @ conn_frame(session, lf.state, lf.body, conn)[0]
    raise DocError("the part of this connector no longer exists")


def _pattern_cells(session, m: dict) -> list:
    n1 = max(1, int(m.get("count") or 1))
    n2 = max(1, int(m.get("count2") or 1)) if m["type"] == "linear_pattern" and m.get("dir2") else 1
    skip = {tuple(x) for x in m.get("skip") or []}
    return [(k, l) for l in range(n2) for k in range(n1) if (k, l) != (0, 0) and (k, l) not in skip]


def sync_patterns(session, tab: dict) -> bool:
    """Make the instances of every pattern match its definition (copies are created and removed, ids are kept)."""
    pats = [m for m in tab.get("mates", []) if m["type"] in PATTERNS]
    owned = [i for i in tab.get("instances", []) if i.get("pattern")]
    if not pats and not owned:
        return False
    ids = {i["id"] for i in tab["instances"] if not i.get("pattern")}
    want = {}
    for m in pats:
        if m.get("suppressed"):
            continue
        for seed in m.get("seeds") or []:
            if seed in ids:
                for k, l in _pattern_cells(session, m):
                    want[(m["id"], seed, k, l)] = None
    changed = False
    keep = []
    for i in tab["instances"]:
        if i.get("pattern"):
            key = (i["pattern"], i.get("seed"), *(i.get("pk") or [0, 0]))
            if key not in want or want[key] is not None:
                changed = True
                continue
            want[key] = i["id"]
        keep.append(i)
    gone = {i["id"] for i in tab["instances"]} - {i["id"] for i in keep}
    tab["instances"] = keep
    for (pid, seed, k, l), have in want.items():
        if have is not None:
            continue
        s = instance(tab, seed)
        c = {"id": _new_id(tab, "i"), "source": copy.deepcopy(s["source"]), "T": list(s.get("T") or IDENTITY),
             "n": _next_n(tab, s.get("source")),
             "pattern": pid, "seed": seed, "pk": [k, l]}
        for key in ("part_name", "color", "flexible"):
            if key in s:
                c[key] = copy.deepcopy(s[key])
        tab["instances"].append(c)
        changed = True
    if gone:
        _drop_refs(tab, gone)
    return changed


def place_patterns(session, tab: dict) -> bool:
    """Put every pattern copy where its seed and the pattern's definition say.  True when something moved."""
    moved = False
    by_id = {i["id"]: i for i in tab.get("instances", [])}
    for m in tab.get("mates", []):
        if m["type"] not in PATTERNS or m.get("suppressed"):
            continue
        copies = [i for i in tab["instances"] if i.get("pattern") == m["id"]]
        if not copies:
            continue
        try:
            if m["type"] == "linear_pattern":
                _, d1 = _pattern_dir(session, tab, m.get("dir"))
                s1 = _length(session, m.get("spacing", "10 mm"), "spacing")
                d2 = _pattern_dir(session, tab, m["dir2"])[1] if m.get("dir2") else np.zeros(3)
                s2 = _length(session, m.get("spacing2", m.get("spacing", "10 mm")), "spacing") if m.get("dir2") else 0.0
            else:
                o, ax = _pattern_dir(session, tab, m.get("axis"), "axis")
                total = math.radians(_angle(session, m.get("angle", "360 deg"), "angle"))
                n = max(1, int(m.get("count") or 1))
                step = total / n if abs(abs(total) - 2 * math.pi) < 1e-9 else total / max(n - 1, 1)
        except DocError:
            continue
        for c in copies:
            seed = by_id.get(c.get("seed"))
            if seed is None:
                continue
            k, l = c.get("pk") or [0, 0]
            if m["type"] == "linear_pattern":
                M = np.eye(4)
                M[:3, 3] = d1 * s1 * k + d2 * s2 * l
            else:
                M = _rot_about(o, ax, step * k)
            new = flat(_rigid(M @ mat(seed.get("T"))))
            if not np.allclose(new, c.get("T") or IDENTITY, atol=1e-9):
                c["T"] = new
                moved = True
            if seed.get("visible") is False and c.get("visible") is not False:
                c["visible"] = False
            if seed.get("poses") is not None:
                c["poses"] = copy.deepcopy(seed["poses"])
    return moved


def _drop_refs(tab: dict, gone: set):
    """Remove what pointed at deleted instances: mates, group members, connectors, pattern seeds and copies."""
    conns = {c["id"] for c in tab.get("connectors", []) if (c.get("conn") or {}).get("inst") in gone}
    if conns:
        tab["connectors"] = [c for c in tab["connectors"] if c["id"] not in conns]

    def dead(conn):
        return conn is not None and (conn.get("inst") in gone or conn.get("ref") in conns)
    keep, dropped = [], set()
    for m in tab.get("mates", []):
        if m["type"] == "group":
            m["instances"] = [i for i in m.get("instances", []) if i not in gone]
            if len(m["instances"]) < 2:
                dropped.add(m["id"])
                continue
        elif m["type"] in PATTERNS:
            m["seeds"] = [i for i in m.get("seeds", []) if i not in gone]
            if not m["seeds"] or dead(m.get("dir") if isinstance(m.get("dir"), dict) else None) or dead(m.get("axis") if isinstance(m.get("axis"), dict) else None):
                dropped.add(m["id"])
                continue
        elif m["type"] not in RELATIONS and (dead(m.get("a")) or dead(m.get("b"))):
            dropped.add(m["id"])
            continue
        keep.append(m)
    keep = [m for m in keep if not (m["type"] in RELATIONS and any(x in dropped for x in m.get("mates", [])))]
    tab["mates"] = keep
    orphans = {i["id"] for i in tab.get("instances", []) if i.get("pattern") in dropped or (i.get("pattern") and i.get("seed") in gone)}
    if orphans:
        tab["instances"] = [i for i in tab["instances"] if i["id"] not in orphans]
        _drop_refs(tab, orphans)
    for p in tab.get("positions", []):
        for g in gone:
            p.get("poses", {}).pop(g, None)
    for x in tab.get("explodes", []):
        for st in x.get("steps", []):
            st["instances"] = [i for i in st.get("instances", []) if i not in gone]


# --------------------------------------------------------------------------- snapshot
def _inst_item(session, tab, inst, summary, studios, groups, prefix="", top_visible=True, depth=0) -> dict:
    src = inst.get("source") or {}
    nid = prefix + inst["id"]
    si = summary["instances"].get(nid, {}) if summary else {}
    sub = is_sub(inst)
    st, b = (None, None) if sub else inst_body(session, inst)
    name = inst_name(session, inst, b)
    stab = sub_tab(session, inst) if sub else None
    color = inst.get("color") or ("#8a94a3" if sub else (part_color(session, src, st, b) if b is not None else "#aab4c0"))
    missing = (stab is None) if sub else (b is None)
    item = {"id": nid, "name": name, "source": src, "part": part_label(session, inst, b), "kind": "assembly" if sub else "part",
            "studio": (src.get("doc") or "").rsplit("/", 1)[-1].removesuffix(".anvil") or studios.get(src.get("asm") or src.get("tab"), src.get("asm") or src.get("tab")),
            "fixed": bool(inst.get("fixed")), "visible": inst.get("visible", True) is not False and top_visible, "color": color,
            "missing": bool(missing or si.get("missing")), "message": si.get("message", "") or ("The assembly this instance was made from no longer exists" if sub and stab is None else ""),
            "dof": si.get("dof", 0), "motion": si.get("motion", 0), "group": groups.get(inst["id"]) if not prefix else None,
            "matrix": inst.get("T") or IDENTITY}
    if not sub:
        cn = config_name(session, src)
        if src.get("config"):
            item["config"] = src["config"]
        if cn:
            item["config_name"] = cn
    if inst.get("pattern"):
        item["pattern"], item["seed"] = inst["pattern"], inst.get("seed")
    if sub:
        item["flexible"] = bool(inst.get("flexible"))
        item["children"] = []
        if stab is not None and depth < 6:
            flexible_here = bool(inst.get("flexible")) and not prefix
            for c in stab.get("instances", []):
                item["children"].append(_inst_item(session, stab, c, summary if flexible_here else None, studios, {}, nid + SEP, item["visible"], depth + 1))
    return item


def snapshot(session, tab: dict) -> dict:
    summary = solve_tab(session, tab)
    bodies, instances = [], []
    studios = {t["id"]: t["name"] for t in session.doc.tabs}
    groups = {}
    for m in tab.get("mates", []):
        if m["type"] == "group" and not m.get("suppressed"):
            for i in m.get("instances", []):
                groups.setdefault(i, m["id"])
    for inst in tab.get("instances", []):
        item = _inst_item(session, tab, inst, summary, studios, groups)
        instances.append(item)
        T = mat(inst.get("T"))
        for lf in leaves(session, inst, (tab.get("id"),)):
            pid = inst["id"] + (SEP + lf.path if lf.path else "")
            b = lf.body
            src = lf.inst.get("source") or {}
            info = body_info(session, b)
            pr = source_props(session, src)
            color = inst.get("color") or lf.color or part_color(session, src, lf.state, b)
            bodies.append({"id": pid, "inst": inst["id"], "name": item["name"] if not lf.path else f"{item['name']} / {inst_name(session, lf.inst, b)}",
                           "rev": session.body_mesh_key(b), "kind": b.kind, "color": color,
                           "material": pr.get("material") or b.tags.get("material"), "visible": item["visible"] and lf.visible, "tags": b.tags,
                           "created_by": b.created_by, "opacity": inst.get("opacity", 1.0), "matrix": flat(T @ lf.P),
                           "center": info["center"].tolist(), "radius": info["radius"]})
    mates = []
    for m in tab.get("mates", []):
        sm = summary["mates"].get(m["id"], {})
        item = {k: v for k, v in m.items() if k not in ("a", "b", "dir", "dir2", "axis")}
        for side in ("a", "b"):
            if m.get(side):
                item[side] = {"inst": m[side].get("inst"), "at": m[side].get("at"), "leaf": m[side].get("leaf"), "ref": m[side].get("ref")}
        for key in ("dir", "dir2", "axis"):
            if m.get(key) is not None:
                item[key] = m[key] if isinstance(m[key], str) else ({"axis": m[key]["axis"]} if m[key].get("axis") and not m[key].get("inst") else {"inst": m[key].get("inst"), "ref": m[key].get("ref")})
        kind = "group" if m["type"] == "group" else "relation" if m["type"] in RELATIONS else "pattern" if m["type"] in PATTERNS else "mate"
        item.update({"kind": kind, "suppressed": bool(m.get("suppressed")), "status": sm.get("status", "ok"), "message": sm.get("message", ""),
                     "residual": sm.get("residual"), "value": sm.get("value"), "unit": sm.get("unit"), "value2": sm.get("value2"),
                     "values": sm.get("values"), "free": free_comps(m["type"]), "frames": sm.get("frames")})
        if kind == "pattern":
            item["copies"] = [i["id"] for i in tab["instances"] if i.get("pattern") == m["id"]]
        mates.append(item)
    conns = []
    for c in tab.get("connectors", []):
        F = summary.get("connectors", {}).get(c["id"])
        conns.append({"id": c["id"], "name": c.get("name", c["id"]), "inst": (c.get("conn") or {}).get("inst"), "leaf": (c.get("conn") or {}).get("leaf"),
                      "at": (c.get("conn") or {}).get("at"), "flip": bool(c.get("flip")), "reorient": int(c.get("reorient") or 0), "move": c.get("move") or {},
                      "hidden": bool(c.get("hidden")), "frame": F, "status": "ok" if F is not None else "error"})
    explodes = []
    for x in tab.get("explodes", []):
        steps = []
        for st in x.get("steps", []):
            try:
                mm = _length(session, st.get("distance"), "distance")
            except DocError:
                mm = 0.0
            steps.append({**st, "mm": mm})
        explodes.append({"id": x["id"], "name": x.get("name", x["id"]), "steps": steps})
    configs = {}
    for inst in tab.get("instances", []):
        src = inst.get("source") or {}
        key = f"{src.get('doc') or ''}|{src.get('tab')}"
        if not is_sub(inst) and key not in configs:
            rows = source_configs(session, src).get("rows") or []
            configs[key] = rows if len(rows) > 1 else None
    return {"bodies": bodies,
            "assembly": {"id": tab.get("id"), "name": tab.get("name"), "instances": instances, "mates": mates, "connectors": conns,
                         "configs": {k: v for k, v in configs.items() if v},
                         "positions": [{"id": p["id"], "name": p.get("name", p["id"]), "count": len(p.get("poses") or {})} for p in tab.get("positions", [])],
                         "explodes": explodes,
                         "dof": summary["dof"], "ok": summary["ok"], "solved": summary["solved"], "redundant": summary["redundant"],
                         "solve_ms": summary["ms"], "iterations": summary["iterations"],
                         "types": {k: list(v) for k, v in MATE_ROWS.items()}, "value_row": VALUE_ROW}}


def find_leaf(session, tab: dict, bid: str):
    """(top instance, Leaf) behind a drawn body id ("i3" or "i3.i1.i2")."""
    top, _, rest = bid.partition(SEP)
    inst = instance(tab, top)
    for lf in leaves(session, inst, (tab.get("id"),)):
        if lf.path == rest:
            return inst, lf
    raise KeyError(bid)


def resolve_body(session, tab: dict, bid: str):
    try:
        return find_leaf(session, tab, bid)[1].body
    except DocError as e:
        # a client that has not caught up with a tab switch still asks for a Part Studio body: serve it
        b = session.state().bodies.get(bid)
        if b is not None:
            return b
        raise KeyError(bid) from e


# --------------------------------------------------------------------------- operations
def _begin(session, a: dict):
    """One undo step per operation (none for the follow-up changes of a dialog that is still open: live)."""
    if not a.get("live"):
        session.doc._checkpoint()


def _auto_name(tab: dict, mtype: str, key="mates", base=None) -> str:
    base = base or MATE_NAMES.get(mtype, mtype.replace("_", " ").title())
    names = {m.get("name") for m in tab.get(key, [])}
    n = 1
    while f"{base} {n}" in names:
        n += 1
    return f"{base} {n}"


def _make_conn(session, tab: dict, spec) -> dict:
    """A connector for storing, from what a caller gives:
        "origin" | "top" | "front" | "right"            on the assembly origin (ground)
        "c4" or {"ref": "c4"}                           an explicit mate connector
        {"inst": None, "origin": [..], "axis": [..]}    a frame in the assembly (ground)
        {"inst": "i2" | "i3.i1", "face", "at", "edge", "vertex", "face2"}  or  {"inst", "origin", "axis"}   (connectors.make)"""
    if isinstance(spec, str):
        key = spec.strip().lower()
        if key in ORIGIN_FRAMES:
            o, z, x = ORIGIN_FRAMES[key]
            return {"inst": None, "at": "frame", "plane": key, "frame": C.frame_json(C.frame_matrix(o, z, x))}
        spec = {"ref": spec.strip()}
    if not isinstance(spec, dict):
        raise DocError("a mate connector is {inst, face | edge | vertex, at}, {inst, origin, axis}, an explicit connector's id, or \"origin\"")
    if spec.get("ref") or spec.get("conn"):
        c = connector(tab, spec.get("ref") or spec.get("conn"))
        return {"inst": (c.get("conn") or {}).get("inst"), "ref": c["id"]}
    if spec.get("plane") in ORIGIN_FRAMES and spec.get("inst") in (None, "origin"):
        return _make_conn(session, tab, spec["plane"])
    if spec.get("inst") in (None, "origin"):
        if spec.get("origin") is None and not spec.get("frame"):
            raise DocError("a mate connector needs 'inst' (the instance it is on), or an origin / frame in the assembly")
        f = spec.get("frame") or {"o": spec["origin"], "z": spec.get("axis") or [0, 0, 1], "x": spec.get("x")}
        return {"inst": None, "at": "frame", "frame": C.frame_json(C.frame_from_json(f))}
    top, _, rest = str(spec["inst"]).partition(SEP)
    rest = spec.get("leaf") or rest
    inst = instance(tab, top)
    lf = next((x for x in leaves(session, inst, (tab.get("id"),)) if x.path == rest), None)
    if lf is None:
        raise DocError(f"the part of instance '{spec['inst']}' no longer exists" if not is_sub(inst) or rest
                       else f"'{top}' is a sub-assembly: name one of its parts (\"{top}.<child id>\")")
    conn = C.make(lf.state, lf.body, {**spec, "inst": top})
    conn["inst"] = top
    if rest:
        conn["leaf"] = rest
    return conn


def _default_orientation(session, tab: dict, m: dict, given: dict):
    """Flip / reorient for a new mate when the caller did not choose.  Two flat faces start with their Z axes (the
    outward normals) aligned, as in Onshape: Flip then seats them face to face.  Anything else (a cylinder's axis has
    no natural direction) takes whatever needs the least turning from where the parts are now."""
    Fa, Fb = conn_world_now(session, tab, m["a"]), conn_world_now(session, tab, m["b"])
    if "flip" not in given:
        m["flip"] = False if (C.is_planar(m["a"]) and C.is_planar(m["b"])) else bool(Fa[:3, 2] @ Fb[:3, 2] < 0)
    if "reorient" not in given:
        best, bk = 1e9, 0
        if MATE_ROWS[m["type"]][5]:
            for k in range(4):
                fa, fb = effective_frames(session, {**m, "reorient": k, "offset": None}, Fa, Fb)
                x = fa[:3, 0]
                ang = abs(math.atan2(x @ fb[:3, 1], x @ fb[:3, 0]))
                if ang < best - 1e-9:
                    best, bk = ang, k
        m["reorient"] = bk


def _freeze(session, tab: dict, c: dict) -> dict | None:
    """An explicit connector as a plain frame on its owner (what a mate keeps when the connector is deleted)."""
    try:
        Fw = conn_world_now(session, tab, {"ref": c["id"]})
        base = c.get("conn") or {}
        if base.get("inst") is None:
            return {"inst": None, "at": "frame", "frame": C.frame_json(Fw)}
        inst = instance(tab, base["inst"])
        lf = next(x for x in leaves(session, inst, (tab.get("id"),)) if x.path == (base.get("leaf") or ""))
        out = {"inst": base["inst"], "at": "frame", "frame": C.frame_json(np.linalg.inv(mat(inst.get("T")) @ lf.P) @ Fw)}
        if base.get("leaf"):
            out["leaf"] = base["leaf"]
        return out
    except Exception:  # noqa: BLE001
        return None


def _set(d: dict, key: str, value):
    """Store a value, or drop the key when it is the default (None)."""
    if value is None:
        d.pop(key, None)
    else:
        d[key] = value


def _clean_offset(a) -> dict | None:
    if not a:
        return None
    out = {k: a[k] for k in OFFSET_KEYS if a.get(k) not in (None, "", 0, "0")}
    return out or None


def _clean_limits(a) -> dict | None:
    if not a:
        return None
    out = {k: a[k] for k in ("min", "max") if a.get(k) not in (None, "")}
    for comp in COMP_ROW:
        if isinstance(a.get(comp), dict):
            sub = {k: a[comp][k] for k in ("min", "max") if a[comp].get(k) not in (None, "")}
            if sub:
                out[comp] = sub
    return out or None


def _tangent_inside(session, tab: dict, m: dict) -> bool:
    """Is the smaller round surface inside the larger one right now (a pin lying in a hole)?"""
    try:
        B = _Build(session)
        B.collect(tab)
        _, ga = B.surf_world("", m["a"])
        _, gb = B.surf_world("", m["b"])
    except Exception:  # noqa: BLE001
        return False
    if "plane" in (ga["type"], gb["type"]):
        return False
    w = np.asarray(ga["p"]) - np.asarray(gb["p"])
    if gb["type"] == "cylinder":
        w = w - (w @ gb["d"]) * gb["d"]
    elif ga["type"] == "cylinder":
        w = w - (w @ ga["d"]) * ga["d"]
    return bool(np.linalg.norm(w) < max(ga["r"], gb["r"]))


def _relation_fields(session, m: dict, a: dict):
    t = m["type"]
    if "reverse" in a:
        _set(m, "reverse", True if a["reverse"] else None)
    key = {"gear": "ratio", "linear": "ratio", "rack_pinion": "travel", "screw": "pitch"}[t]
    if key in a or key not in m:
        v = a.get(key)
        if v in (None, ""):
            v = {"ratio": "1", "travel": "10 mm", "pitch": "1 mm"}[key]
        v = str(v)
        if key == "ratio":
            if abs(_number(session, v, "ratio")) < 1e-12:
                raise DocError("the ratio cannot be zero")
        else:
            _length(session, v, key)
        m[key] = v


def _pattern_fields(session, tab: dict, m: dict, a: dict):
    if "instances" in a or "seeds" in a:
        seeds = [str(i).split(SEP)[0] for i in (a.get("seeds") or a.get("instances") or [])]
        seeds = [i for i in dict.fromkeys(seeds) if any(x["id"] == i and not x.get("pattern") for x in tab["instances"])]
        if not seeds:
            raise DocError("select the instances to pattern (not copies made by a pattern)")
        m["seeds"] = seeds
    for key in ("dir", "dir2", "axis"):
        if key in a:
            v = a[key]
            if v in (None, ""):
                m.pop(key, None)
            elif isinstance(v, str) and v.lower() in WORLD_AXES:
                m[key] = v.lower()
            else:
                m[key] = _make_conn(session, tab, v)
    for key in ("count", "count2"):
        if key in a:
            n = int(a[key])
            if not 1 <= n <= 500:
                raise DocError("a pattern count is between 1 and 500")
            m[key] = n
    for key in ("spacing", "spacing2"):
        if key in a and a[key] not in (None, ""):
            _length(session, a[key], "spacing")
            m[key] = str(a[key])
    if "angle" in a and a["angle"] not in (None, ""):
        _angle(session, a["angle"], "angle")
        m["angle"] = str(a["angle"])
    if "skip" in a:
        _set(m, "skip", [list(x) for x in a["skip"]] or None)
    if m["type"] == "linear_pattern":
        m.setdefault("spacing", "20 mm")
        m.setdefault("count", 2)
        _pattern_dir(session, tab, m.get("dir"))
    else:
        m.setdefault("angle", "360 deg")
        m.setdefault("count", 4)
        _pattern_dir(session, tab, m.get("axis"), "axis")


def _replicate(session, tab: dict, a: dict) -> dict:
    """Copy an instance onto every hole (or edge / cylinder) like the one its mate sits on: Onshape's Replicate."""
    from .. import engine as E
    from ..geom import face_info, edge_info
    seed = instance(tab, str(a.get("instance") or a.get("id") or "").split(SEP)[0])
    mates_of = [m for m in tab["mates"] if is_joint(m) and not m.get("suppressed") and seed["id"] in (m["a"].get("inst"), m["b"].get("inst"))]
    if a.get("mate"):
        mates_of = [m for m in mates_of if m["id"] == a["mate"]]
    if len(mates_of) != 1:
        raise DocError("Replicate needs an instance with exactly one mate (to a hole edge or a cylindrical face); name the mate otherwise" if len(mates_of) != 1 and not a.get("mate")
                       else "that mate is not on this instance")
    m0 = mates_of[0]
    side = "b" if m0["a"].get("inst") == seed["id"] else "a"          # the connector on the other part
    tc = m0[side]
    if tc.get("ref") or tc.get("inst") is None:
        raise DocError("Replicate needs the mate to sit on geometry of the other part (an edge or a face), not on an explicit connector")
    target = instance(tab, tc["inst"])
    lf = next((x for x in leaves(session, target, (tab.get("id"),)) if x.path == (tc.get("leaf") or "")), None)
    if lf is None:
        raise DocError("the other part of that mate no longer exists")
    st, body = lf.state, lf.body
    scope = a.get("scope") or "face"                                   # "face": the same flat face; "part": the whole part
    faces, edges = body.faces(), body.edges()

    def res(ref):
        return E.resolve_one(st, {**ref, "body": body.id})[0]
    specs = []
    tol = 1e-6
    if tc.get("at") == "edge" and tc.get("edge"):
        e0 = res(tc["edge"]).edge
        i0 = edge_info(e0)
        f0 = res(tc["face"]).face if tc.get("face") else None
        ef = body.edge_faces()

        def sides(e):
            """The flat face and the round face an edge lies between (either may be missing)."""
            flat_, round_ = None, None
            for f in ef.get(hash(e), []):
                t = face_info(f)["type"]
                if t == "plane" and flat_ is None:
                    flat_ = f
                elif t != "plane" and round_ is None:
                    round_ = f
            return flat_, round_
        p0, c0 = sides(e0)
        n0 = np.array(face_info(p0)["normal"]) if p0 is not None else None
        want_round = f0 is not None and face_info(f0)["type"] != "plane"
        for k, e in enumerate(edges):
            if e.IsSame(e0):
                continue
            ei = edge_info(e)
            if ei["type"] != i0["type"] or abs(ei["length"] - i0["length"]) > tol * max(1.0, i0["length"]):
                continue
            if i0["type"] == "circle" and (abs(ei["radius"] - i0["radius"]) > tol or abs(abs(np.dot(ei["axis"], i0["axis"])) - 1) > 1e-6):
                continue
            pf, cf = sides(e)
            if p0 is not None:
                # the same side of the part: on the same flat face, or (whole part) on a flat face looking the same way
                if pf is None or not (pf.IsSame(p0) or (scope == "part" and np.dot(face_info(pf)["normal"], n0) > 1 - 1e-6)):
                    continue
            elif scope != "part" and not (cf is not None and c0 is not None and cf.IsSame(c0)):
                continue
            spec = {"inst": tc["inst"], "at": "edge", "edge": k}
            if f0 is not None:
                face = cf if want_round else pf
                if face is None:
                    continue
                spec["face"] = next(j for j, x in enumerate(faces) if x.IsSame(face))
            specs.append(spec)
    elif tc.get("at") == "centroid" and tc.get("face"):
        f0 = res(tc["face"]).face
        fi0 = face_info(f0)
        if fi0["type"] != "cylinder":
            raise DocError("Replicate needs the mate to sit on a hole: a circular edge or a cylindrical face")
        for k, f in enumerate(faces):
            if f.IsSame(f0):
                continue
            fi = face_info(f)
            if fi["type"] == "cylinder" and abs(fi["radius"] - fi0["radius"]) < tol and abs(abs(np.dot(fi["axis"]["dir"], fi0["axis"]["dir"])) - 1) < 1e-6 \
                    and abs(fi["area"] - fi0["area"]) < 1e-6 * max(1.0, fi0["area"]):
                specs.append({"inst": tc["inst"], "at": "centroid", "face": k})
    else:
        raise DocError("Replicate needs the mate to sit on a hole: a circular edge or a cylindrical face")
    if tc.get("leaf"):
        for sp in specs:
            sp["inst"] = f"{tc['inst']}{SEP}{tc['leaf']}"
    # one position can be found twice (a hole's edge seen from two faces): keep one connector per place
    seen = [conn_world_now(session, tab, tc)[:3, 3]]
    for m in tab["mates"]:                                         # ... and none where something is mated already
        for sd in ("a", "b"):
            x = m.get(sd) if is_joint(m) else None
            if x and m is not m0 and x.get("inst") == tc["inst"] and x.get("leaf") == tc.get("leaf") and not m.get("suppressed"):
                try:
                    seen.append(conn_world_now(session, tab, x)[:3, 3])
                except DocError:
                    pass
    new_i, new_m = [], []
    made = []
    for sp in specs:
        conn = _make_conn(session, tab, {**sp, "frame": tc.get("frame")})
        F = conn_world_now(session, tab, conn)
        if any(np.linalg.norm(F[:3, 3] - p) < 1e-6 for p in seen):
            continue
        seen.append(F[:3, 3])
        made.append((conn, F))
    if not made:
        raise DocError("found no other place like the one this instance is mated to" + (" on that face (try the whole part)" if scope == "face" else ""))
    _begin(session, a)
    F0 = conn_world_now(session, tab, tc)
    for conn, F in made:
        c = copy.deepcopy(seed)
        c["id"] = _new_id(tab, "i")
        c["n"] = _next_n(tab, seed.get("source"))
        for key in ("name", "fixed", "pattern", "seed", "pk"):
            c.pop(key, None)
        c["T"] = flat(_rigid(F @ np.linalg.inv(F0) @ mat(seed.get("T"))))       # start where the mate will hold it
        tab["instances"].append(c)
        nm = copy.deepcopy(m0)
        nm["id"] = _new_id(tab, "m")
        nm["name"] = _auto_name(tab, m0["type"])
        nm.pop("turns", None)
        nm[side] = conn
        other = "a" if side == "b" else "b"
        nm[other] = {**nm[other], "inst": c["id"]}
        tab["mates"].append(nm)
        new_i.append(c["id"])
        new_m.append(nm["id"])
    return {"ids": new_i, "mates": new_m, "id": new_i[0]}


def op(session, tab: dict, name: str, a: dict) -> dict:
    doc = session.doc
    out = {}
    prefer = None
    drive = None
    tab.setdefault("instances", [])
    tab.setdefault("mates", [])
    tab.setdefault("next_id", 1)

    if name == "asm_insert":
        parts = list(a.get("parts") or [])
        for t in a.get("assemblies") or ([a["assembly"]] if a.get("assembly") else []):
            parts.append({"asm": t})
        if not parts:
            src = {"tab": a.get("studio") or doc.data["studio"]}      # ("tab" in the arguments names the assembly)
            if a.get("doc"):
                src["doc"] = a["doc"]
            if a.get("config"):
                src["config"] = a["config"]
            st = source_state(session, src)
            if st is None:
                raise DocError("that Part Studio (or configuration) was not found")
            parts = [{**src, "body": b} for b in (a.get("bodies") or list(st.bodies))]
        new, lo, hi = [], np.full(3, np.inf), np.full(3, -np.inf)
        for p in parts:
            if p.get("asm"):
                sub = next((t for t in doc.tabs if p["asm"] in (t["id"], t["name"]) and t["type"] == "assembly"), None)
                if sub is None:
                    raise DocError(f"no Assembly tab '{p['asm']}'")
                if sub["id"] == tab.get("id") or contains(session, sub, tab.get("id")):
                    raise DocError(f"'{sub['name']}' cannot go into '{tab.get('name')}': it would contain itself")
                src = {"asm": sub["id"]}
                probe = {"source": src}
                lvs = leaves(session, probe, (tab.get("id"),))
                if not lvs:
                    raise DocError(f"'{sub['name']}' has no parts yet")
                new.append((src, None, sub["name"]))
                for lf in lvs:
                    bi = body_info(session, lf.body)
                    corners = np.array([[x, y, z] for x in (bi["bbox"][0][0], bi["bbox"][1][0]) for y in (bi["bbox"][0][1], bi["bbox"][1][1]) for z in (bi["bbox"][0][2], bi["bbox"][1][2])])
                    w = corners @ lf.P[:3, :3].T + lf.P[:3, 3]
                    lo, hi = np.minimum(lo, w.min(axis=0)), np.maximum(hi, w.max(axis=0))
                continue
            src = {"tab": p.get("tab") or doc.data["studio"], "body": p.get("body")}
            if p.get("doc"):
                src["doc"] = p["doc"]
            cfgs = source_configs(session, src)
            cfg = p.get("config") or a.get("config")
            if cfg or len(cfgs.get("rows") or []) > 1:
                # an instance keeps the configuration it was inserted with (default: the one showing in the Part Studio)
                want = cfg or cfgs.get("active")
                row = next((r for r in cfgs.get("rows") or [] if want in (r["id"], r["name"])), None)
                if row is None:
                    raise DocError(f"no configuration '{cfg}' in that Part Studio")
                src["config"] = row["id"]
            st = source_state(session, src)
            b = None if st is None else st.bodies.get(src["body"])
            if b is None:
                raise DocError(f"part '{src['body']}' was not found in that Part Studio")
            new.append((src, b, None))
            bi = body_info(session, b)
            lo, hi = np.minimum(lo, bi["bbox"][0]), np.maximum(hi, bi["bbox"][1])
        if not new:
            raise DocError("nothing to insert: the Part Studio has no parts")
        _begin(session, a)
        T = np.eye(4)
        if a.get("at") is not None:
            T[:3, 3] = np.asarray(a["at"], float) - (lo + hi) / 2
        ids = []
        for src, b, label in new:
            inst = {"id": _new_id(tab, "i"), "source": src, "n": _next_n(tab, src), "T": flat(T),
                    "part_name": label or source_props(session, src).get("name") or b.name}
            if a.get("fixed"):
                inst["fixed"] = True
            if a.get("flexible") and src.get("asm"):
                inst["flexible"] = True
            tab["instances"].append(inst)
            ids.append(inst["id"])
        out.update({"id": ids[0], "ids": ids})

    elif name == "asm_update_instance":
        ids = [str(i).split(SEP)[0] for i in (a.get("ids") or [a["id"]])]
        for iid in ids:
            instance(tab, iid)
        if "config" in a:
            for iid in ids:
                inst = instance(tab, iid)
                if is_sub(inst):
                    raise DocError("a sub-assembly has no configurations")
                src = dict(inst["source"])
                if a["config"] in (None, ""):
                    src.pop("config", None)
                else:
                    rows = source_configs(session, src).get("rows") or []
                    row = next((r for r in rows if a["config"] in (r["id"], r["name"])), None)
                    if row is None:
                        raise DocError(f"no configuration '{a['config']}' (there are: {', '.join(r['name'] for r in rows) or 'none'})")
                    src["config"] = row["id"]
                st = source_state(session, src)
                if st is None or st.bodies.get(src.get("body")) is None:
                    raise DocError("that configuration does not have this part")
        _begin(session, a)
        for iid in ids:
            inst = instance(tab, iid)
            if "name" in a:
                _set(inst, "name", (a["name"] or "").strip() or None)
            if "fixed" in a:
                _set(inst, "fixed", True if a["fixed"] else None)
            if "visible" in a:
                _set(inst, "visible", False if a["visible"] is False else None)
            if "color" in a:
                _set(inst, "color", a["color"] or None)
            if "opacity" in a:
                _set(inst, "opacity", None if a["opacity"] in (None, 1, 1.0) else float(a["opacity"]))
            if "flexible" in a and is_sub(inst):
                _set(inst, "flexible", True if a["flexible"] else None)
                if not a["flexible"]:
                    inst.pop("poses", None)
            if "config" in a:
                src = dict(inst["source"])
                if a["config"] in (None, ""):
                    src.pop("config", None)
                else:
                    rows = source_configs(session, src).get("rows") or []
                    src["config"] = next(r["id"] for r in rows if a["config"] in (r["id"], r["name"]))
                inst["source"] = src

    elif name == "asm_duplicate":
        ids = [str(i).split(SEP)[0] for i in (a.get("ids") or [a["id"]])]
        src_insts = [instance(tab, i) for i in dict.fromkeys(ids)]
        _begin(session, a)
        new = []
        for s in src_insts:
            c = copy.deepcopy(s)
            c["id"] = _new_id(tab, "i")
            c["n"] = _next_n(tab, s.get("source"))
            for key in ("name", "fixed", "pattern", "seed", "pk"):
                c.pop(key, None)
            M = mat(s.get("T"))
            lvs = leaves(session, s, (tab.get("id"),))
            if lvs:
                bi = body_info(session, lvs[0].body)
                M[0, 3] += float(bi["bbox"][1][0] - bi["bbox"][0][0]) * 1.15 + 2.0
            c["T"] = flat(M)
            tab["instances"].append(c)
            new.append(c["id"])
        out.update({"id": new[0], "ids": new})

    elif name == "asm_delete":
        ids = {str(i) for i in (a.get("ids") or [a["id"]])}
        ids |= {i.split(SEP)[0] for i in ids if SEP in i}
        known = {x["id"] for key in ("instances", "mates", "connectors", "positions", "explodes") for x in tab.get(key, [])}
        if not ids & known:
            raise DocError("nothing to delete")
        frozen_conns = [(c, _freeze(session, tab, c)) for c in tab.get("connectors", []) if c["id"] in ids]
        _begin(session, a)
        # a pattern copy that is deleted is skipped by its pattern from then on
        for i in tab["instances"]:
            if i["id"] in ids and i.get("pattern") and i["pattern"] not in ids:
                try:
                    mate(tab, i["pattern"]).setdefault("skip", []).append(list(i.get("pk") or [0, 0]))
                except DocError:
                    pass
        gone = {i["id"] for i in tab["instances"] if i["id"] in ids}
        tab["instances"] = [i for i in tab["instances"] if i["id"] not in gone]
        dead_pat = {m["id"] for m in tab["mates"] if m["id"] in ids and m["type"] in PATTERNS}
        copies = {i["id"] for i in tab["instances"] if i.get("pattern") in dead_pat}
        tab["instances"] = [i for i in tab["instances"] if i["id"] not in copies]
        gone |= copies
        dead_m = {m["id"] for m in tab["mates"] if m["id"] in ids}
        tab["mates"] = [m for m in tab["mates"] if m["id"] not in ids and not (m["type"] in RELATIONS and any(x in dead_m for x in m.get("mates", [])))]
        # a deleted connector leaves its mates where they are: they keep the frame as a plain point of the part
        for c, frozen in frozen_conns:
            for m in tab["mates"]:
                for side in ("a", "b"):
                    if isinstance(m.get(side), dict) and m[side].get("ref") == c["id"] and frozen is not None:
                        m[side] = dict(frozen)
        if tab.get("connectors"):
            tab["connectors"] = [c for c in tab["connectors"] if c["id"] not in ids]
        for key in ("positions", "explodes"):
            if tab.get(key):
                tab[key] = [x for x in tab[key] if x["id"] not in ids]
        _drop_refs(tab, gone)

    elif name == "asm_add_mate":
        mtype = a.get("type", "fastened")
        if mtype in RELATIONS:
            return op(session, tab, "asm_add_relation", a)
        if mtype not in MATE_ROWS and mtype != "tangent":
            raise DocError(f"unknown mate type '{mtype}'. Types: {', '.join(MATE_ROWS)}, tangent; relations: {', '.join(RELATIONS)}")
        sa, sb = a.get("a"), a.get("b")
        if mtype == "width":
            for s_ in (sa, sb):
                if isinstance(s_, dict) and not s_.get("ref"):
                    s_.setdefault("at", "mid")
        ca, cb = _make_conn(session, tab, sa), _make_conn(session, tab, sb)
        if (ca.get("inst"), ca.get("leaf")) == (cb.get("inst"), cb.get("leaf")):
            raise DocError("pick the two connectors on two different instances")
        m = {"id": "", "type": mtype, "name": a.get("name") or _auto_name(tab, mtype), "a": ca, "b": cb,
             "flip": bool(a.get("flip", False)), "reorient": int(a.get("reorient", 0)) % 4}
        if mtype == "tangent":
            m.pop("reorient")
            m["inside"] = bool(a["inside"]) if "inside" in a else _tangent_inside(session, tab, m)
            if not m["inside"]:
                m.pop("inside")
        else:
            if _clean_offset(a.get("offset")):
                m["offset"] = _clean_offset(a["offset"])
            if _clean_limits(a.get("limits")):
                m["limits"] = _clean_limits(a["limits"])
            _default_orientation(session, tab, m, a)
            effective_frames(session, m, np.eye(4), np.eye(4))      # checks the expressions
            mate_limits(session, m)
        _begin(session, a)
        m["id"] = _new_id(tab, "m")
        tab["mates"].append(m)
        out["id"] = m["id"]
        prefer = ca.get("inst") or cb.get("inst")
        if a.get("value") not in (None, "") and VALUE_ROW.get(mtype) is not None:
            row = VALUE_ROW[mtype]
            drive = {m["id"]: {row: math.radians(_angle(session, a["value"], "value")) if row >= 3 else _length(session, a["value"], "value")}}

    elif name == "asm_add_relation":
        rtype = a.get("type")
        if rtype not in RELATIONS:
            raise DocError(f"a relation is one of {', '.join(RELATIONS)}")
        ms = [mate(tab, x) for x in (a.get("mates") or [])]
        if len(ms) != (1 if rtype == "screw" else 2) or len({x["id"] for x in ms}) != len(ms):
            raise DocError("a screw relation takes one cylindrical mate" if rtype == "screw" else f"a {MATE_NAMES[rtype].lower()} relation takes two mates")
        m = {"id": "", "type": rtype, "name": a.get("name") or _auto_name(tab, rtype), "mates": [x["id"] for x in ms]}
        _relation_fields(session, m, a)
        _Build(session)._relation(tab, "", m, {x["id"]: x for x in tab["mates"]})      # checks the mate types
        _begin(session, a)
        m["id"] = _new_id(tab, "m")
        tab["mates"].append(m)
        out["id"] = m["id"]

    elif name == "asm_update_mate":
        m = mate(tab, a["id"])
        new = copy.deepcopy(m)
        if "name" in a and (a["name"] or "").strip():
            new["name"] = a["name"].strip()
        if "suppressed" in a:
            _set(new, "suppressed", True if a["suppressed"] else None)
        if new["type"] == "group":
            if "instances" in a:
                mem = [i for i in dict.fromkeys(str(x).split(SEP)[0] for x in a["instances"]) if any(x["id"] == i for x in tab["instances"])]
                if len(mem) < 2:
                    raise DocError("a group needs at least two instances")
                new["instances"] = mem
        elif new["type"] in RELATIONS:
            if "mates" in a:
                new["mates"] = [mate(tab, x)["id"] for x in a["mates"]]
            _relation_fields(session, new, a)
            if any(k in a for k in ("mates",)):
                new.pop("c", None)
            if not new.get("suppressed"):
                _Build(session)._relation(tab, "", new, {x["id"]: x for x in tab["mates"]})
        elif new["type"] in PATTERNS:
            _pattern_fields(session, tab, new, a)
        else:
            touched = False
            if "type" in a and a["type"] != new["type"]:
                if a["type"] not in MATE_ROWS:
                    raise DocError(f"unknown mate type '{a['type']}'")
                if new["type"] == "tangent" or a["type"] == "width" or new["type"] == "width":
                    raise DocError("a tangent or width mate is picked on faces: delete it and make the other mate instead")
                old_auto = new.get("name", "").rsplit(" ", 1)[0] == MATE_NAMES.get(new["type"])
                new["type"] = a["type"]
                if old_auto and "name" not in a:
                    new["name"] = _auto_name(tab, a["type"])
                if new.get("limits"):
                    lim = {k: v for k, v in new["limits"].items() if k in ("min", "max") or k in free_comps(a["type"])}
                    if not free_comps(a["type"]):
                        lim = {}
                    _set(new, "limits", lim or None)
                new.pop("turns", None)
                touched = True
            for side in ("a", "b"):
                if a.get(side):
                    spec = a[side]
                    if new["type"] == "width" and isinstance(spec, dict) and not spec.get("ref"):
                        spec.setdefault("at", "mid")
                    new[side] = _make_conn(session, tab, spec)
                    touched = True
            if (new["a"].get("inst"), new["a"].get("leaf")) == (new["b"].get("inst"), new["b"].get("leaf")):
                raise DocError("pick the two connectors on two different instances")
            if "flip" in a:
                touched = touched or bool(a["flip"]) != bool(new.get("flip"))
                new["flip"] = bool(a["flip"])
            if "inside" in a and new["type"] == "tangent":
                _set(new, "inside", True if a["inside"] else None)
            if new["type"] != "tangent":
                if "reorient" in a:
                    touched = touched or int(a["reorient"]) % 4 != int(new.get("reorient") or 0)
                    new["reorient"] = int(a["reorient"]) % 4
                if "offset" in a:
                    new.pop("offset", None)
                    if _clean_offset(a["offset"]):
                        new["offset"] = _clean_offset(a["offset"])
                    touched = True
                if "limits" in a:
                    new.pop("limits", None)
                    if _clean_limits(a["limits"]):
                        new["limits"] = _clean_limits(a["limits"])
                effective_frames(session, new, np.eye(4), np.eye(4))
                mate_limits(session, new)
            if touched:
                new.pop("turns", None)
                for r in tab["mates"]:                              # the zero of this mate moved: its relations start again from here
                    if r["type"] in RELATIONS and new["id"] in r.get("mates", []):
                        r.pop("c", None)
            prefer = new["a"].get("inst") or new["b"].get("inst")
        _begin(session, a)
        m.clear()
        m.update(new)

    elif name == "asm_group":
        mem = [i for i in dict.fromkeys(str(x).split(SEP)[0] for x in (a.get("instances") or [])) if any(x["id"] == i for x in tab["instances"])]
        if len(mem) < 2:
            raise DocError("select at least two instances to group")
        _begin(session, a)
        g = {"id": _new_id(tab, "m"), "type": "group", "name": a.get("name") or _auto_name(tab, "group"), "instances": mem}
        tab["mates"].append(g)
        out["id"] = g["id"]

    elif name == "asm_move_mate":
        m = mate(tab, a["id"])
        _begin(session, a)
        tab["mates"].remove(m)
        tab["mates"].insert(max(0, min(int(a["index"]), len(tab["mates"]))), m)

    elif name == "asm_set_value":
        m = mate(tab, a["id"])
        comps = free_comps(m["type"]) if is_joint(m) else []
        comp = a.get("component") or (comps[0] if comps else None)
        if comp not in comps or m.get("suppressed"):
            raise DocError("this mate has no value to set" if not comps or m.get("suppressed") else f"this mate's free values are: {', '.join(comps)}")
        row = COMP_ROW[comp]
        v = math.radians(_angle(session, a["value"], "value")) if row >= 3 else _length(session, a["value"], "value")
        _begin(session, a)
        drive = {m["id"]: {row: v}}
        prefer = m["a"].get("inst") or m["b"].get("inst")

    elif name == "asm_set_poses":
        poses = a.get("poses") or {}
        for iid in poses:
            instance(tab, iid)
        _begin(session, a)
        for iid, T in poses.items():
            instance(tab, iid)["T"] = flat(_rigid(mat(T)))

    elif name == "asm_move":
        ids = [str(i).split(SEP)[0] for i in (a.get("ids") or [a["id"]])]
        insts = [instance(tab, i) for i in dict.fromkeys(ids)]
        _begin(session, a)
        for inst in insts:
            M = mat(inst.get("T"))
            if a.get("translate") is not None:
                M[:3, 3] += np.asarray(a["translate"], float)
            if a.get("matrix") is not None:
                M = mat(a["matrix"]) @ M
            inst["T"] = flat(_rigid(M))

    elif name == "asm_drag_commit":
        live = _cache(session).get("live")
        if not live or live.get("tab") != tab.get("id"):
            return out
        _begin(session, a)
        store(session, tab, live["prob"])
        _cache(session)["live"] = None

    elif name == "asm_solve":
        pass

    # ---------------------------------------------------------------- explicit mate connectors
    elif name == "asm_add_connector":
        conn = _make_conn(session, tab, a.get("conn") or a.get("at") or "origin")
        if conn.get("ref"):
            raise DocError("pick a point of a part (or the origin) for a mate connector, not another connector")
        c = {"id": "", "name": a.get("name") or _auto_name(tab, "", "connectors", "Mate connector"), "conn": conn}
        if a.get("flip"):
            c["flip"] = True
        if int(a.get("reorient") or 0) % 4:
            c["reorient"] = int(a["reorient"]) % 4
        if _clean_offset(a.get("move")):
            c["move"] = _clean_offset(a["move"])
        _adjust(session, c)
        _begin(session, a)
        c["id"] = _new_id(tab, "c")
        tab.setdefault("connectors", []).append(c)
        out["id"] = c["id"]

    elif name == "asm_update_connector":
        ids = a.get("ids") or [a["id"]]
        cs = [connector(tab, i) for i in ids]
        news = []
        for c in cs:
            new = copy.deepcopy(c)
            if "name" in a and (a["name"] or "").strip():
                new["name"] = a["name"].strip()
            if a.get("conn"):
                conn = _make_conn(session, tab, a["conn"])
                if conn.get("ref"):
                    raise DocError("pick a point of a part (or the origin), not another connector")
                users = [m for m in tab["mates"] for side in ("a", "b") if isinstance(m.get(side), dict) and m[side].get("ref") == c["id"]]
                for m in users:
                    for side in ("a", "b"):
                        if m[side].get("ref") == c["id"]:
                            other = m["b" if side == "a" else "a"]
                            if other.get("inst") == conn.get("inst") and not other.get("ref"):
                                raise DocError(f"{m.get('name')} uses this connector against that instance")
                new["conn"] = conn
            if "flip" in a:
                _set(new, "flip", True if a["flip"] else None)
            if "reorient" in a:
                _set(new, "reorient", int(a["reorient"]) % 4 or None)
            if "move" in a:
                _set(new, "move", _clean_offset(a["move"]))
            if "hidden" in a:
                _set(new, "hidden", True if a["hidden"] else None)
            _adjust(session, new)
            news.append(new)
        _begin(session, a)
        for c, new in zip(cs, news):
            c.clear()
            c.update(new)
            for m in tab["mates"]:                                  # mates on it follow; their owner may have changed
                for side in ("a", "b"):
                    if isinstance(m.get(side), dict) and m[side].get("ref") == c["id"]:
                        m[side]["inst"] = c["conn"].get("inst")

    # ---------------------------------------------------------------- patterns, replicate
    elif name == "asm_pattern":
        ptype = {"linear": "linear_pattern", "circular": "circular_pattern"}.get(a.get("type"), a.get("type"))
        if ptype not in PATTERNS:
            raise DocError("a pattern is 'linear' or 'circular'")
        m = {"id": "", "type": ptype, "name": a.get("name") or _auto_name(tab, ptype), "seeds": []}
        _pattern_fields(session, tab, m, {**a, "instances": a.get("instances") or a.get("seeds") or []})
        _begin(session, a)
        m["id"] = _new_id(tab, "m")
        tab["mates"].append(m)
        out["id"] = m["id"]

    elif name == "asm_replicate":
        out.update(_replicate(session, tab, a))

    # ---------------------------------------------------------------- named positions, exploded views
    elif name == "asm_save_position":
        solve_tab(session, tab)
        pos = None
        if a.get("id"):
            pos = next((p for p in tab.get("positions", []) if p["id"] == a["id"]), None)
            if pos is None:
                raise DocError(f"no named position '{a['id']}'")
        _begin(session, a)
        if pos is None:
            pos = {"id": _new_id(tab, "p"), "name": (a.get("name") or "").strip() or _auto_name(tab, "", "positions", "Position")}
            tab.setdefault("positions", []).append(pos)
        elif (a.get("name") or "").strip():
            pos["name"] = a["name"].strip()
        if not a.get("rename_only"):
            pos["poses"] = {i["id"]: list(i.get("T") or IDENTITY) for i in tab["instances"] if not i.get("pattern")}
            pos["sub"] = {i["id"]: copy.deepcopy(i["poses"]) for i in tab["instances"] if i.get("poses")}
            pos["turns"] = {m["id"]: m["turns"] for m in tab["mates"] if m.get("turns")}
            for key in ("sub", "turns"):
                if not pos[key]:
                    pos.pop(key)
        out["id"] = pos["id"]

    elif name == "asm_apply_position":
        pos = next((p for p in tab.get("positions", []) if a.get("id") in (p["id"], p.get("name"))), None)
        if pos is None:
            raise DocError(f"no named position '{a.get('id')}'")
        _begin(session, a)
        for i in tab["instances"]:
            if i["id"] in pos.get("poses", {}):
                i["T"] = list(pos["poses"][i["id"]])
            if i["id"] in pos.get("sub", {}) and i.get("flexible"):
                i["poses"] = copy.deepcopy(pos["sub"][i["id"]])
        for m in tab["mates"]:
            if is_joint(m):
                _set(m, "turns", (pos.get("turns") or {}).get(m["id"]))
        out["id"] = pos["id"]

    elif name == "asm_save_explode":
        steps = []
        ids = {i["id"] for i in tab["instances"]}
        for st in a.get("steps") or []:
            mem = [i for i in dict.fromkeys(str(x).split(SEP)[0] for x in (st.get("instances") or [])) if i in ids]
            d = st.get("dir") or [0, 0, 1]
            if isinstance(d, str):
                if d.lower() not in WORLD_AXES:
                    raise DocError(f"explode direction '{d}' is not x, y, z (or -x ...)")
                d = list(WORLD_AXES[d.lower()])
            d = np.asarray(d, float)
            if d.shape != (3,) or np.linalg.norm(d) < 1e-9:
                raise DocError("an explode step needs a direction [x, y, z]")
            dist = st.get("distance", "20 mm")
            dist = dist if isinstance(dist, str) else f"{float(dist)} mm"
            _length(session, dist, "distance")
            item = {"instances": mem, "dir": [round(float(v), 9) for v in d / np.linalg.norm(d)], "distance": dist}
            if st.get("name"):
                item["name"] = str(st["name"])
            steps.append(item)
        x = None
        if a.get("id"):
            x = next((e for e in tab.get("explodes", []) if e["id"] == a["id"]), None)
            if x is None:
                raise DocError(f"no exploded view '{a['id']}'")
        _begin(session, a)
        if x is None:
            x = {"id": _new_id(tab, "x"), "name": (a.get("name") or "").strip() or _auto_name(tab, "", "explodes", "Exploded view"), "steps": []}
            tab.setdefault("explodes", []).append(x)
        elif (a.get("name") or "").strip():
            x["name"] = a["name"].strip()
        if "steps" in a:
            x["steps"] = steps
        out["id"] = x["id"]

    else:
        raise DocError(f"unknown assembly operation '{name}'")

    doc._changed()
    summary = solve_tab(session, tab, prefer=prefer, drive=drive, force=True)
    out["solved"] = summary["solved"]
    out["dof"] = summary["dof"]
    return out
