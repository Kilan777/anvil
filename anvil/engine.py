"""Regeneration engine: runs the feature list, resolves references, caches per-feature states."""
from __future__ import annotations

import hashlib
import json
import math
import time
import traceback
from dataclasses import dataclass, field, replace
from types import SimpleNamespace

import numpy as np

from . import kernel as K
from . import topo, units
from .feature import REGISTRY, FeatureError, visible
from .geom import (Plane, Axis, STD_PLANES, STD_AXES, face_info, edge_info, vertex_point, bbox, unit, v3)
from .sketch import geometry as skgeo


# --------------------------------------------------------------------------- state
@dataclass
class State:
    bodies: dict = field(default_factory=dict)       # id -> Body (ordered)
    sketches: dict = field(default_factory=dict)     # feature id -> SketchGeom
    planes: dict = field(default_factory=dict)       # feature id -> Plane
    axes: dict = field(default_factory=dict)
    solved: dict = field(default_factory=dict)       # sketch feature id -> solve result
    tools: dict = field(default_factory=dict)        # feature id -> [(op, Tool, scope)]
    made: dict = field(default_factory=dict)         # feature id -> [body ids it created]

    def fork(self):
        return State(dict(self.bodies), dict(self.sketches), dict(self.planes), dict(self.axes), dict(self.solved),
                     dict(self.tools), dict(self.made))


@dataclass
class Result:
    status: str = "ok"            # ok | warn | error | suppressed
    message: str = ""
    ms: float = 0.0
    debug: list = field(default_factory=list)   # [(shape, color)]
    param: str | None = None
    info: dict = field(default_factory=dict)

    def to_json(self):
        return {"status": self.status, "message": self.message, "ms": round(self.ms, 2), "param": self.param, "info": self.info}


# --------------------------------------------------------------------------- resolved references
@dataclass
class FaceRef:
    body: K.Body
    face: object
    kind: str = "face"

    @property
    def info(self):
        return face_info(self.face)

    @property
    def name(self):
        return self.body.face_name(self.face)


@dataclass
class EdgeRef:
    body: K.Body
    edge: object
    kind: str = "edge"

    @property
    def info(self):
        return edge_info(self.edge)


@dataclass
class VertexRef:
    body: K.Body
    vertex: object
    kind: str = "vertex"

    @property
    def point(self):
        return np.array(vertex_point(self.vertex))


@dataclass
class BodyRef:
    body: K.Body
    kind: str = "body"


@dataclass
class RegionRef:
    sketch_id: str
    sketch: object
    region: object
    kind: str = "region"


@dataclass
class SketchRef:
    sketch_id: str
    sketch: object
    kind: str = "sketch"


@dataclass
class PlaneRef:
    plane: Plane
    kind: str = "plane"


@dataclass
class SkPointRef:
    sketch_id: str
    sketch: object
    pid: str
    kind: str = "skpoint"

    @property
    def point(self):
        return np.array(self.sketch.points[self.pid])

    @property
    def plane(self):
        return self.sketch.plane


@dataclass
class SkEdgeRef:
    sketch_id: str
    sketch: object
    eid: str
    edge: object
    kind: str = "skedge"

    @property
    def info(self):
        return edge_info(self.edge)


@dataclass
class AxisRef:
    axis: Axis
    kind: str = "axis"


class RefError(FeatureError):
    pass


def plane_from_face(face) -> Plane:
    """Deterministic sketch plane for a planar face: origin = world origin projected on it,
    x = horizontal direction (world X for horizontal faces)."""
    i = face_info(face)
    if i["type"] != "plane":
        raise RefError("the selected face is not planar")
    n = unit(i["normal"])
    o = np.array(i["origin"])
    origin = (o @ n) * n      # projection of the world origin onto the plane
    if abs(n[2]) > 0.999:
        x = np.array([1.0, 0, 0])
    else:
        x = unit(np.cross([0, 0, 1.0], n))
    return Plane(origin, x, n)


# --------------------------------------------------------------------------- signatures (for the UI + matching)
def face_meta(body: K.Body, face) -> dict:
    i = face_info(face)
    m = {"name": body.face_name(face), "type": i["type"], "area": round(i["area"], 6), "c": [round(x, 6) for x in i["centroid"]]}
    n = i.get("normal") or i.get("mid_normal")
    if n:
        m["n"] = [round(x, 6) for x in n]
    if "radius" in i:
        m["r"] = round(i["radius"], 6)
    if "axis" in i:
        m["axis"] = i["axis"]
    if "center" in i:
        m["center"] = i["center"]
    return m


def edge_meta(body: K.Body, edge, ef) -> dict:
    i = edge_info(edge)
    m = {"faces": body.edge_name(edge, ef), "type": i["type"], "len": round(i["length"], 6), "c": [round(x, 6) for x in i["centroid"]],
         "a": [round(x, 6) for x in i["start"]], "b": [round(x, 6) for x in i["end"]]}
    if "radius" in i:
        m["r"] = round(i["radius"], 6)
        m["center"] = i["center"]
        m["axis"] = i["axis"]
    if "dir" in i:
        m["dir"] = i["dir"]
    return m


def make_ref(state: State, kind: str, body_id: str, index: int) -> dict:
    """Persistent reference JSON for the index-th face/edge/vertex of a body in this state."""
    body = state.bodies[body_id]
    if kind == "body":
        return {"t": "body", "id": body_id}
    if kind == "face":
        f = body.faces()[index]
        m = face_meta(body, f)
        return {"t": "face", "body": body_id, "name": m["name"], "sig": {k: m[k] for k in ("type", "area", "c", "n", "r") if k in m}}
    if kind == "edge":
        e = body.edges()[index]
        m = edge_meta(body, e, body.edge_faces())
        return {"t": "edge", "body": body_id, "faces": m["faces"], "sig": {k: m[k] for k in ("type", "len", "c", "r") if k in m}}
    if kind == "vertex":
        v = body.vertices()[index]
        vf = body.vertex_faces()
        return {"t": "vertex", "body": body_id, "p": [round(x, 6) for x in vertex_point(v)],
                "faces": sorted(body.face_name(f) for f in vf.get(hash(v), []))}
    raise ValueError(kind)


# --------------------------------------------------------------------------- reference resolution
def _bodies_for(state: State, body_id):
    if body_id and body_id in state.bodies:
        return [state.bodies[body_id]]
    return list(state.bodies.values())


def _scale(body):
    bb = bbox(body.shape)
    return max(float(np.linalg.norm(np.array(bb[1]) - np.array(bb[0]))), 1e-6) if bb else 1.0


def resolve_one(state: State, ref: dict) -> list:
    """Resolve one reference JSON to a list of resolved reference objects."""
    t = ref.get("t")
    if t == "plane":
        pid = ref.get("id")
        if pid in STD_PLANES:
            return [PlaneRef(STD_PLANES[pid])]
        if pid in state.planes:
            return [PlaneRef(state.planes[pid])]
        if pid in state.sketches:
            return [PlaneRef(state.sketches[pid].plane)]
        raise RefError(f"plane '{pid}' not found")
    if t == "axis":
        aid = ref.get("id")
        if aid in STD_AXES:
            return [AxisRef(STD_AXES[aid])]
        if aid in state.axes:
            return [AxisRef(state.axes[aid])]
        raise RefError(f"axis '{aid}' not found")
    if t == "body":
        b = state.bodies.get(ref.get("id"))
        if b is None:
            raise RefError(f"part '{ref.get('id')}' no longer exists")
        return [BodyRef(b)]
    if t == "sketch":
        s = state.sketches.get(ref.get("id"))
        if s is None:
            raise RefError(f"sketch '{ref.get('id')}' not found")
        return [SketchRef(ref["id"], s)]
    if t == "region":
        s = state.sketches.get(ref.get("sketch"))
        if s is None:
            raise RefError(f"sketch '{ref.get('sketch')}' not found")
        r = s.region(ref.get("key", ""), ref.get("c"))
        if r is None:
            raise RefError("sketch region no longer exists")
        return [RegionRef(ref["sketch"], s, r)]
    if t == "skpoint":
        s = state.sketches.get(ref.get("sketch"))
        if s is None or ref.get("id") not in s.points:
            raise RefError("sketch point no longer exists")
        return [SkPointRef(ref["sketch"], s, ref["id"])]
    if t == "skedge":
        s = state.sketches.get(ref.get("sketch"))
        e = None if s is None else (s.edges.get(ref.get("id")) or s.cedges.get(ref.get("id")))
        if e is None:
            raise RefError("sketch curve no longer exists")
        return [SkEdgeRef(ref["sketch"], s, ref["id"], e)]
    if t == "face":
        return [_resolve_face(state, ref)]
    if t == "edge":
        return [_resolve_edge(state, ref)]
    if t == "vertex":
        return [_resolve_vertex(state, ref)]
    if t == "q":
        return run_query(state, ref)
    raise RefError(f"unknown reference type '{t}'")


def _resolve_face(state, ref):
    sig = ref.get("sig", {})
    name = ref.get("name")
    best, bs = None, 1e18
    for exact in (True, False):
        for body in _bodies_for(state, ref.get("body") if exact else None):
            sc = _scale(body)
            for f in body.faces():
                if name and body.face_name(f) != name:
                    continue
                s = _face_score(f, sig, sc)
                if s < bs:
                    best, bs = FaceRef(body, f), s
        if best:
            return best
    # the name is gone (the face was rebuilt): fall back to the closest face by geometry
    for body in _bodies_for(state, ref.get("body")):
        sc = _scale(body)
        for f in body.faces():
            s = _face_score(f, sig, sc) + 10.0
            if s < bs:
                best, bs = FaceRef(body, f), s
    if best is None or bs > 11.0:
        raise RefError("a referenced face no longer exists")
    return best


def _face_score(face, sig, scale):
    if not sig:
        return 0.0
    i = face_info(face)
    s = 0.0
    if sig.get("type") and sig["type"] != i["type"]:
        s += 5.0
    if sig.get("c"):
        s += float(np.linalg.norm(np.array(sig["c"]) - np.array(i["centroid"]))) / scale
    n = i.get("normal") or i.get("mid_normal")
    if sig.get("n") and n:
        s += (1.0 - float(np.dot(sig["n"], n))) * 0.5
    if sig.get("area"):
        s += 0.1 * abs(sig["area"] - i["area"]) / max(sig["area"], i["area"], 1e-9)
    return s


def _resolve_edge(state, ref):
    sig = ref.get("sig", {})
    names = ref.get("faces")
    best, bs = None, 1e18
    for exact in (True, False):
        for body in _bodies_for(state, ref.get("body") if exact else None):
            sc = _scale(body)
            ef = body.edge_faces()
            for e in body.edges():
                if names and body.edge_name(e, ef) != names:
                    continue
                s = _edge_score(e, sig, sc)
                if s < bs:
                    best, bs = EdgeRef(body, e), s
        if best:
            return best
    for body in _bodies_for(state, ref.get("body")):
        sc = _scale(body)
        ef = body.edge_faces()
        for e in body.edges():
            s = _edge_score(e, sig, sc) + 10.0
            if names:   # partial credit for sharing one face name
                s -= 2.0 * len(set(names) & set(body.edge_name(e, ef)))
            if s < bs:
                best, bs = EdgeRef(body, e), s
    if best is None or bs > 11.0:
        raise RefError("a referenced edge no longer exists")
    return best


def _edge_score(edge, sig, scale):
    if not sig:
        return 0.0
    i = edge_info(edge)
    s = 0.0
    if sig.get("type") and sig["type"] != i["type"]:
        s += 5.0
    if sig.get("c"):
        s += float(np.linalg.norm(np.array(sig["c"]) - np.array(i["centroid"]))) / scale
    if sig.get("len"):
        s += 0.2 * abs(sig["len"] - i["length"]) / max(sig["len"], i["length"], 1e-9)
    return s


def _resolve_vertex(state, ref):
    p = np.array(ref.get("p", [0, 0, 0]))
    names = ref.get("faces")
    best, bd = None, 1e18
    for body in _bodies_for(state, ref.get("body")):
        vf = body.vertex_faces() if names else {}
        for v in body.vertices():
            d = float(np.linalg.norm(np.array(vertex_point(v)) - p))
            if names and sorted(body.face_name(f) for f in vf.get(hash(v), [])) != names:
                d += 1e6
            if d < bd:
                best, bd = VertexRef(body, v), d
    if best is None:
        raise RefError("a referenced vertex no longer exists")
    return best


# --------------------------------------------------------------------------- queries (semantic selection)
_DIRS = {"+x": [1, 0, 0], "-x": [-1, 0, 0], "+y": [0, 1, 0], "-y": [0, -1, 0], "+z": [0, 0, 1], "-z": [0, 0, -1],
         "x": [1, 0, 0], "y": [0, 1, 0], "z": [0, 0, 1]}


def _dir(v):
    if isinstance(v, str):
        if v.lower() not in _DIRS:
            raise RefError(f"unknown direction '{v}'")
        return np.array(_DIRS[v.lower()], float)
    return unit(v)


def run_query(state: State, q: dict) -> list:
    """Semantic selection, evaluated at regeneration time (so it follows the model as it changes).

    {"t":"q","kind":"face"|"edge"|"vertex"|"body",
     "body": id | [ids]            limit to these parts (default all)
     "created_by": feature id      faces named by that feature (edges: at least one such face; "created_by_all" both)
     "role": "side"|"start"|"end"|"fillet"...   second part of the face name
     "name": exact face name
     "type": "plane"|"cylinder"|... (faces)  "line"|"circle"|... (edges)
     "normal": "+z"|[x,y,z]        planar faces facing that way      "parallel": dir (faces: normal ∥, edges: direction ∥)
     "perpendicular": dir
     "radius": r | [min,max]       cylinders / circles
     "length": [min,max]  "area": [min,max]
     "convexity": "convex"|"concave"   (edges)
     "of_face": face ref           edges/vertices bounding that face
     "near": [x,y,z]               sort by distance to a point and keep the "count" closest (default 1)
     "at": "max z"|"min x"...      keep the entities farthest along a direction (ties within "tol" are all kept)
     "inside": [[x0,y0,z0],[x1,y1,z1]]   centroid inside a box
     "count": n }
    """
    kind = q.get("kind", "face")
    bsel = q.get("body")
    bodies = [state.bodies[b] for b in ([bsel] if isinstance(bsel, str) else bsel) if b in state.bodies] if bsel else list(state.bodies.values())
    if q.get("made_by"):
        ids = state.made.get(q["made_by"], [])
        bodies = [b for b in bodies if b.id in ids]
    if kind == "body":
        return [BodyRef(b) for b in bodies]
    out = []
    of_faces = None
    if q.get("of_face"):
        of_faces = [r.face for r in resolve_one(state, q["of_face"]) if isinstance(r, FaceRef)]
    for body in bodies:
        ef = body.edge_faces() if kind == "edge" else None
        of_hash = None
        if of_faces is not None:
            of_hash = set()
            for f in of_faces:
                for s in (topo.edges(f) if kind == "edge" else topo.vertices(f)):
                    of_hash.add(hash(s))
        if kind == "face":
            for f in body.faces():
                i = face_info(f)
                nm = body.face_name(f)
                if not _name_ok(q, [nm]):
                    continue
                if q.get("type") and i["type"] != q["type"]:
                    continue
                n = i.get("normal")
                if q.get("normal") is not None and (n is None or np.dot(n, _dir(q["normal"])) < 1 - 1e-6):
                    continue
                if q.get("parallel") is not None:
                    d = _dir(q["parallel"])
                    ax = n if n is not None else (i.get("axis") or {}).get("dir")
                    if ax is None or abs(abs(np.dot(ax, d)) - 1) > 1e-6:
                        continue
                if q.get("perpendicular") is not None:
                    d = _dir(q["perpendicular"])
                    ax = n if n is not None else (i.get("axis") or {}).get("dir")
                    if ax is None or abs(np.dot(ax, d)) > 1e-6:
                        continue
                if not _range_ok(q.get("radius"), i.get("radius")) or not _range_ok(q.get("area"), i["area"]):
                    continue
                out.append((FaceRef(body, f), np.array(i["centroid"])))
        elif kind == "edge":
            for e in body.edges():
                if of_hash is not None and hash(e) not in of_hash:
                    continue
                i = edge_info(e)
                if not _name_ok(q, body.edge_name(e, ef)):
                    continue
                if q.get("type") and i["type"] != q["type"]:
                    continue
                d = i.get("dir") or i.get("axis")
                if q.get("parallel") is not None and (i["type"] != "line" or abs(abs(np.dot(i["dir"], _dir(q["parallel"]))) - 1) > 1e-6):
                    continue
                if q.get("perpendicular") is not None and (i["type"] != "line" or abs(np.dot(i["dir"], _dir(q["perpendicular"]))) > 1e-6):
                    continue
                if not _range_ok(q.get("radius"), i.get("radius")) or not _range_ok(q.get("length"), i["length"]):
                    continue
                if q.get("convexity") and K.edge_convexity(body, e, ef) != q["convexity"]:
                    continue
                out.append((EdgeRef(body, e), np.array(i["centroid"])))
        elif kind == "vertex":
            for v in body.vertices():
                if of_hash is not None and hash(v) not in of_hash:
                    continue
                out.append((VertexRef(body, v), np.array(vertex_point(v))))
    if q.get("inside"):
        lo, hi = np.array(q["inside"][0]) - 1e-6, np.array(q["inside"][1]) + 1e-6
        out = [o for o in out if np.all(o[1] >= lo) and np.all(o[1] <= hi)]
    if q.get("at"):
        mode, axis = q["at"].split()
        d = _dir(axis)
        if mode == "min":
            d = -d
        if out:
            vals = np.array([o[1] @ d for o in out])
            tol = float(q.get("tol", 1e-4))
            out = [o for o, v in zip(out, vals) if v >= vals.max() - tol]
    if q.get("near") is not None:
        p = np.array(q["near"], float)
        out.sort(key=lambda o: float(np.linalg.norm(o[1] - p)))
        out = out[: int(q.get("count", 1))]
    elif q.get("count"):
        out = out[: int(q["count"])]
    return [o[0] for o in out]


def _name_ok(q, names):
    if q.get("name") and q["name"] not in names:
        return False
    cb = q.get("created_by")
    if cb and not any(n.split("/")[0] == cb for n in names):
        return False
    cba = q.get("created_by_all")
    if cba and not all(n.split("/")[0] == cba for n in names):
        return False
    role = q.get("role")
    if role and not any(len(n.split("/")) > 1 and n.split("/")[1] == role and (not cb or n.split("/")[0] == cb) for n in names):
        return False
    return True


def _range_ok(want, have):
    if want is None:
        return True
    if have is None:
        return False
    if isinstance(want, (list, tuple)):
        return want[0] - 1e-9 <= have <= want[1] + 1e-9
    return abs(have - want) <= 1e-6 * max(1.0, abs(want))


# --------------------------------------------------------------------------- feature context
class Ctx:
    """What a feature function gets to work with."""

    k = K           # the kernel module
    np = np

    def __init__(self, state: State, fid: str, feature: dict, variables: dict, doc: dict | None = None):
        self.state = state
        self.fid = fid
        self.feature = feature
        self.raw = feature.get("params", {})
        self.variables = variables
        self.doc = doc or {}
        self.debug_shapes = []
        self.warnings = []
        self.info = {}

    # ---- bodies
    @property
    def bodies(self) -> dict:
        return self.state.bodies

    def solids(self):
        return [b for b in self.state.bodies.values() if b.kind == "solid"]

    def apply(self, tool: K.Tool, op: str, scope=None, name=None, record=True):
        """Add / remove / intersect a tool solid with the parts (scope = list of BodyRef / ids, None = all)."""
        ids = None
        if scope:
            ids = [s.body.id if hasattr(s, "body") else s for s in scope]
        elif op != "new":
            # hardware and support parts are never merged into / cut by default
            ids = [b.id for b in self.state.bodies.values() if not (b.tags.get("hardware") or b.tags.get("no_merge"))]
        if record:
            self.state.tools.setdefault(self.fid, []).append((op, tool, ids))
        before = set(self.state.bodies)
        self.state.bodies, affected = K.apply_tool(self.state.bodies, tool, op, ids, self.fid, name)
        new = [b for b in self.state.bodies if b not in before]
        if new:
            self.state.made.setdefault(self.fid, []).extend(new)
        return affected

    def set_body(self, body: K.Body):
        self.state.bodies[body.id] = body

    def add_body(self, shape, names=None, name=None, tags=None, kind="solid") -> K.Body:
        bid = K._new_body_id(self.state.bodies, self.fid)
        nm = dict(names or {})
        K.name_new_faces(shape, nm, f"{self.fid}/face")
        b = K.Body(id=bid, shape=shape, names=nm, name=name or K._auto_name(self.state.bodies), created_by=self.fid,
                   kind=kind, tags=tags or {})
        self.state.bodies[bid] = b
        self.state.made.setdefault(self.fid, []).append(bid)
        return b

    def remove_body(self, bid):
        self.state.bodies.pop(bid, None)

    def body(self, bid) -> K.Body:
        return self.state.bodies[bid]

    def refresh(self, ref):
        """Re-fetch a BodyRef/FaceRef's body after it was modified by this feature."""
        return self.state.bodies.get(ref.body.id, ref.body)

    # ---- geometry helpers
    def plane_of(self, ref) -> Plane:
        if isinstance(ref, Plane):
            return ref
        if isinstance(ref, PlaneRef):
            return ref.plane
        if isinstance(ref, FaceRef):
            return plane_from_face(ref.face)
        if isinstance(ref, (SketchRef, RegionRef, SkPointRef, SkEdgeRef)):
            return ref.sketch.plane
        raise FeatureError("select a plane or a flat face")

    def axis_of(self, ref) -> Axis:
        if isinstance(ref, Axis):
            return ref
        if isinstance(ref, AxisRef):
            return ref.axis
        if isinstance(ref, (EdgeRef, SkEdgeRef)):
            i = ref.info
            if i["type"] == "line":
                return Axis(i["start"], i["dir"])
            if i["type"] == "circle":
                return Axis(i["center"], i["axis"])
            raise FeatureError("the selected edge is not straight or circular")
        if isinstance(ref, FaceRef):
            i = ref.info
            if "axis" in i:
                return Axis(i["axis"]["origin"], i["axis"]["dir"])
            if i["type"] == "plane":
                return Axis(i["centroid"], i["normal"])
        if isinstance(ref, PlaneRef):
            return Axis(ref.plane.origin, ref.plane.normal)
        raise FeatureError("select a straight edge, a sketch line, a cylinder or an axis")

    def direction_of(self, ref) -> np.ndarray:
        return self.axis_of(ref).dir

    def point_of(self, ref) -> np.ndarray:
        if isinstance(ref, (VertexRef, SkPointRef)):
            return ref.point
        if isinstance(ref, (EdgeRef, SkEdgeRef)):
            i = ref.info
            return np.array(i.get("center") or i["centroid"])
        if isinstance(ref, FaceRef):
            i = ref.info
            return np.array(i.get("center") or i["centroid"])
        raise FeatureError("select a point")

    def profile_faces(self, refs) -> tuple[list, Plane, dict]:
        """Planar faces to extrude/revolve from a selection of sketches / regions / faces.
        Returns (faces, plane, sketch_edges for naming)."""
        faces, plane, sk_edges = [], None, {}
        reg_groups = {}
        for r in refs:
            if isinstance(r, SketchRef):
                regs = r.sketch.material_regions()
                if not regs:
                    raise FeatureError("the sketch has no closed region")
                reg_groups.setdefault(r.sketch_id, (r.sketch, []))[1].extend(regs)
            elif isinstance(r, RegionRef):
                reg_groups.setdefault(r.sketch_id, (r.sketch, []))[1].append(r.region)
            elif isinstance(r, FaceRef):
                if r.info["type"] != "plane":
                    raise FeatureError("only flat faces can be used as a profile")
                faces.append(r.face)
                plane = plane or plane_from_face(r.face)
            else:
                raise FeatureError("select a sketch, sketch regions or flat faces")
        for sid, (sk, regs) in reg_groups.items():
            seen, uniq = set(), []
            for g in regs:
                if id(g) not in seen:
                    seen.add(id(g))
                    uniq.append(g)
            faces += K.make_face_from_regions([g.face for g in uniq])
            plane = plane or sk.plane
            sk_edges.update(sk.edges)
        if not faces:
            raise FeatureError("nothing selected to use as a profile")
        return faces, plane, sk_edges

    def model_size(self):
        pts = []
        for b in self.state.bodies.values():
            bb = bbox(b.shape)
            if bb:
                pts += bb
        for s in self.state.sketches.values():
            pts += list(s.points.values())
        if not pts:
            return 100.0
        a = np.array(pts)
        return float(np.linalg.norm(a.max(0) - a.min(0))) + 10.0

    # ---- outputs
    def debug(self, shape, color="#ff00ff"):
        self.debug_shapes.append((shape, color))

    def warn(self, msg):
        self.warnings.append(msg)

    def output_plane(self, plane: Plane):
        self.state.planes[self.fid] = plane

    def output_axis(self, axis: Axis):
        self.state.axes[self.fid] = axis

    def length(self, expr):
        return units.length(expr, self.variables)

    def angle(self, expr):
        return units.angle(expr, self.variables)


# --------------------------------------------------------------------------- parameter evaluation
def eval_params(fdef, raw: dict, state: State, variables: dict) -> SimpleNamespace:
    out = {}
    merged = dict(fdef.defaults())
    merged.update({k: v for k, v in raw.items() if v is not None})
    for spec in fdef.flat_params():
        pid, kind = spec["id"], spec["kind"]
        val = merged.get(pid)
        if not visible(spec, merged):
            # hidden parameters still get a usable default value
            val = merged.get(pid, spec.get("default"))
        try:
            if kind == "length":
                v = units.length(val, variables)
                _check_range(spec, v, variables, units.length)
            elif kind == "angle":
                v = units.angle(val, variables)
                _check_range(spec, v, variables, units.angle)
            elif kind == "number":
                v = units.number(val, variables)
                _check_range(spec, v, variables, units.number)
            elif kind == "integer":
                v = int(round(units.number(val, variables)))
                _check_range(spec, v, variables, units.number)
            elif kind == "boolean":
                v = bool(val)
            elif kind == "ref":
                v = []
                if visible(spec, merged):
                    for r in (val or []):
                        v.extend(resolve_one(state, r))
                    if not v and not spec.get("optional") and visible(spec, merged):
                        e = FeatureError(f"Select: {spec['label']}", pid)
                        e.incomplete = not (val or [])        # nothing picked yet (as opposed to a lost reference)
                        raise e
                    bad = [r.kind for r in v if r.kind not in spec["kinds"]]
                    if bad:
                        raise FeatureError(f"\"{spec['label']}\" cannot use a {bad[0]}", pid)
                    if spec.get("max") and len(v) > spec["max"]:
                        v = v[: spec["max"]]
            else:
                v = val
        except FeatureError as e:
            if e.param is None:
                e.param = pid
            raise
        except units.ExprError as e:
            raise FeatureError(f"{spec['label']}: {e}", pid) from e
        out[pid] = v
    return SimpleNamespace(**out)


def _check_range(spec, v, variables, fn):
    if spec.get("min") is not None and v < fn(spec["min"], variables) - 1e-12:
        raise FeatureError(f"{spec['label']} must be at least {spec['min']}", spec["id"])
    if spec.get("max") is not None and v > fn(spec["max"], variables) + 1e-12:
        raise FeatureError(f"{spec['label']} must be at most {spec['max']}", spec["id"])


# --------------------------------------------------------------------------- regeneration

def _fill_handles(info: dict, p):
    """Drag handles a feature reports (info["handles"] = [{"param", "origin", "dir", ...}]) get the current value of
    their parameter, so the UI can draw the arrow tip at origin + dir * value * scale."""
    for h in info.get("handles") or []:
        if "value" not in h:
            v = getattr(p, h.get("param", ""), None)
            if isinstance(v, (int, float)):
                h["value"] = float(v)


class Engine:
    def __init__(self):
        self.cache = {}        # key -> (State, Result)
        self.order = []
        self.max_cache = 400
        self.last = None

    def regen(self, doc: dict, upto: int | None = None) -> dict:
        """Run the feature list. Returns {"state", "results": {fid: Result}, "variables", "var_errors", "ms"}."""
        t0 = time.perf_counter()
        variables, var_errors = units.resolve_variables(doc.get("variables", []), doc.get("units", "mm"))
        vkey = json.dumps({k: (v.v, v.d) for k, v in variables.items()}, sort_keys=True)
        feats = doc.get("features", [])
        if upto is None:
            upto = doc.get("rollback")
        if upto is None or upto > len(feats):
            upto = len(feats)
        state = State()
        key = hashlib.sha1(vkey.encode()).hexdigest()
        results = {}
        states = {}
        for i, f in enumerate(feats[:upto]):
            fid = f["id"]
            # a feature that reads something outside the feature list (Derive: another Part Studio) adds a token of
            # that source to its cache key through fn.cache_token(feature, doc)
            fdef = REGISTRY.get(f["type"])
            tok = getattr(fdef.fn, "cache_token", None) if fdef is not None else None
            extra = str(tok(f, doc)) if tok else ""
            key = hashlib.sha1((key + extra + json.dumps({k: f[k] for k in ("id", "type", "params", "suppressed") if k in f},
                                                         sort_keys=True, default=str)).encode()).hexdigest()
            hit = self.cache.get(key)
            if hit is not None:
                state, results[fid] = hit
                states[fid] = state
                continue
            if f.get("suppressed"):
                res = Result(status="suppressed")
                new_state = state
            else:
                new_state, res = self._run(state, f, variables, doc)
            self._put(key, (new_state, res))
            state = new_state
            results[fid] = res
            states[fid] = state
        for f in feats[upto:]:
            results[f["id"]] = Result(status="rolled_back")
        out = {"state": state, "results": results, "variables": variables, "var_errors": var_errors,
               "ms": (time.perf_counter() - t0) * 1e3, "states": states, "upto": upto}
        self.last = out
        return out

    def state_before(self, doc: dict, fid: str) -> State:
        """State just before a feature (what its references are resolved against)."""
        feats = doc.get("features", [])
        idx = next((i for i, f in enumerate(feats) if f["id"] == fid), len(feats))
        return self.regen(doc, upto=idx)["state"]

    def _put(self, key, val):
        self.cache[key] = val
        self.order.append(key)
        if len(self.order) > self.max_cache:
            old = self.order.pop(0)
            self.cache.pop(old, None)

    def _run(self, state: State, f: dict, variables: dict, doc: dict):
        t0 = time.perf_counter()
        fdef = REGISTRY.get(f["type"])
        if fdef is None:
            return state, Result(status="error", message=f"unknown feature type '{f['type']}'")
        st = state.fork()
        ctx = Ctx(st, f["id"], f, variables, doc)
        p = None
        try:
            p = eval_params(fdef, f.get("params", {}), st, variables)
            fdef.fn(ctx, p)
            _fill_handles(ctx.info, p)
            res = Result(status="warn" if ctx.warnings else "ok", message="; ".join(ctx.warnings), debug=ctx.debug_shapes, info=ctx.info)
        except FeatureError as e:
            st = state
            res = Result(status="error", message=str(e), param=getattr(e, "param", None), debug=ctx.debug_shapes,
                         info={"incomplete": True} if getattr(e, "incomplete", False) else {})
            if p is not None and ctx.info.get("handles"):       # keep the drag handles of a feature that failed part-way
                _fill_handles(ctx.info, p)
                res.info["handles"] = ctx.info["handles"]
        except K.KernelError as e:
            st = state
            res = Result(status="error", message=str(e), debug=ctx.debug_shapes)
        except Exception as e:  # noqa: BLE001
            st = state
            tb = traceback.format_exc(limit=4)
            res = Result(status="error", message=f"{type(e).__name__}: {e}", debug=ctx.debug_shapes, info={"traceback": tb})
        res.ms = (time.perf_counter() - t0) * 1e3
        return st, res
