"""Mate connectors: a coordinate frame on a part, stored so that it survives the part being rebuilt.

A connector is JSON kept inside a mate:

    {"inst": "i2",                       the instance it sits on (None: the assembly origin, a plain frame)
     "leaf": "i1.i4",                    inside a sub-assembly instance: the path of the part
     "at": "centroid" | "edge" | "vertex" | "mid" | "frame",
     "face2":  <face reference>,         with at = "mid": the plane half-way between face and face2 (width mate)
     "face":   <face reference>,         gives the Z axis (plane normal / cylinder axis); optional
     "edge":   <edge reference>,         with at = "edge": origin = centre of a circle / arc, middle of a line
     "vertex": <vertex reference>,       with at = "vertex": origin = that vertex
     "frame": {"o": [x,y,z], "z": [..], "x": [..]}}     the frame in the part's own coordinates when last resolved

The references are the same persistent references features use (anvil/engine.py: face names + signatures), made
against the Part Studio the part comes from.  resolve() looks them up in the current part and recomputes the frame
from the geometry found, so the connector follows a hole that moved or a face that grew; the stored X direction is
kept (projected) so the frame does not spin.  When a reference is gone the stored frame is used and the connector is
reported as "lost".  A connector given only as a frame (no references) is a fixed point on the part.

A mate can also point at an explicit mate connector of the assembly: {"inst": owner, "ref": "c3"} (model.py).
"""
from __future__ import annotations

import json

import numpy as np

from .. import engine as E
from ..document import DocError
from ..geom import face_info, edge_info, vertex_point, unit


def canonical_x(z):
    """A repeatable X for a given Z: world X for a vertical Z, otherwise the horizontal direction (as sketch planes do)."""
    z = np.asarray(z, float)
    if abs(z[2]) > 0.999:
        x = np.array([1.0, 0.0, 0.0])
    else:
        x = np.cross([0.0, 0.0, 1.0], z)
    x = x - (x @ z) * z
    return x / np.linalg.norm(x)


def frame_matrix(o, z, x=None) -> np.ndarray:
    """4x4 frame from an origin, a Z axis and an (approximate) X axis."""
    z = unit(np.asarray(z, float))
    xx = None
    if x is not None:
        xx = np.asarray(x, float)
        xx = xx - (xx @ z) * z
        if np.linalg.norm(xx) < 1e-6:
            xx = None
    if xx is None:
        xx = canonical_x(z)
    xx = xx / np.linalg.norm(xx)
    M = np.eye(4)
    M[:3, 0], M[:3, 1], M[:3, 2], M[:3, 3] = xx, np.cross(z, xx), z, np.asarray(o, float)
    return M


def frame_json(M) -> dict:
    return {"o": [round(float(v), 6) for v in M[:3, 3]], "z": [round(float(v), 8) for v in M[:3, 2]],
            "x": [round(float(v), 8) for v in M[:3, 0]]}


def frame_from_json(f) -> np.ndarray:
    return frame_matrix(f.get("o", (0, 0, 0)), f.get("z", (0, 0, 1)), f.get("x"))


def _geometry_frame(face, edge, vertex, at, hint=None) -> np.ndarray:
    """The connector frame for resolved geometry (TopoDS face / edge / vertex, any may be None)."""
    hz = None if hint is None else hint[:3, 2]
    hx = None if hint is None else hint[:3, 0]
    z = None
    o = None
    planar = False
    fi = face_info(face) if face is not None else None
    ei = edge_info(edge) if edge is not None else None
    if fi is not None:
        if fi["type"] == "plane":
            z = np.array(fi["normal"])
            planar = True
        elif "axis" in fi:
            z = np.array(fi["axis"]["dir"])
            if hz is not None and z @ hz < 0:
                z = -z
        elif hz is not None:
            z = hz
        elif fi.get("mid_normal"):
            z = np.array(fi["mid_normal"])
    if z is None and ei is not None:
        if ei["type"] == "circle":
            z = np.array(ei["axis"])
        elif ei["type"] == "line":
            z = np.array(ei["dir"])
        if z is not None and hz is not None and z @ hz < 0:
            z = -z
    if z is None:
        z = hz if hz is not None else np.array([0.0, 0.0, 1.0])
    z = unit(z)
    if at == "vertex" and vertex is not None:
        o = np.array(vertex_point(vertex))
    elif at == "edge" and ei is not None:
        if "center" in ei:
            o = np.array(ei["center"])
        elif ei["type"] == "line":
            o = (np.array(ei["start"]) + np.array(ei["end"])) / 2
        else:
            o = np.array(ei["centroid"])
    elif fi is not None:
        if "center" in fi:                               # sphere
            o = np.array(fi["center"])
        elif "axis" in fi and not planar:                # cylinder / cone / torus: the point of the axis next to the face
            a0 = np.array(fi["axis"]["origin"])
            o = a0 + ((np.array(fi["centroid"]) - a0) @ z) * z
        else:
            o = np.array(fi["centroid"])
    elif ei is not None:
        o = np.array(ei.get("center") or ei["centroid"])
    elif vertex is not None:
        o = np.array(vertex_point(vertex))
    else:
        o = hint[:3, 3] if hint is not None else np.zeros(3)
    return frame_matrix(o, z, hx)


def _ref(state, body, kind, spec):
    """A persistent reference from what the caller gave: an index into the body's faces / edges / vertices, a handle
    ("face:f2:3"), a ready reference, or a query ({"type": "cylinder"}, {"normal": "+z", "at": "max z"}: filters of
    engine.run_query in the part's own coordinates; the first match is taken and stored as a persistent reference)."""
    if spec is None:
        return None
    if isinstance(spec, str):
        tail = spec.strip().rsplit(":", 1)[-1]
        if not tail.isdigit():
            raise DocError(f"'{spec}' is not a {kind}: give an index, a handle like \"{kind}:{body.id}:0\", a reference or a query")
        spec = int(tail)
    if isinstance(spec, dict) and spec.get("t") in (None, "q"):
        q = {**spec, "t": "q", "kind": kind, "body": body.id}
        try:
            found = [r for r in E.run_query(state, q) if r.body.id == body.id]
        except Exception as e:  # noqa: BLE001
            raise DocError(f"{kind} query {json.dumps(spec)}: {e}") from e
        if not found:
            raise DocError(f"{kind} query {json.dumps(spec)} matches nothing on this part")
        items = {"face": body.faces, "edge": body.edges, "vertex": body.vertices}[kind]()
        target = getattr(found[0], kind)
        idx = next((i for i, x in enumerate(items) if x.IsSame(target)), None)
        if idx is None:
            raise DocError(f"{kind} query {json.dumps(spec)}: the match is not part of this part")
        return E.make_ref(state, kind, body.id, idx)
    if isinstance(spec, dict):
        r = dict(spec)
        r["body"] = body.id
        return r
    items = {"face": body.faces, "edge": body.edges, "vertex": body.vertices}[kind]()
    i = int(spec)
    if not 0 <= i < len(items):
        raise DocError(f"the part has no {kind} {i}")
    return E.make_ref(state, kind, body.id, i)


def make(state, body, spec: dict) -> dict:
    """A connector for storing, from a request:
        {"inst", "face": index | ref, "at": "centroid" | "edge" | "vertex", "edge": index | ref, "vertex": index | ref}
      or {"inst", "frame": {"o", "z", "x"}}                      (a fixed frame in the part's coordinates)
      or {"inst", "origin": [x, y, z], "axis": [x, y, z]}        (the same, shorter)
    """
    if "inst" not in spec:
        raise DocError("a mate connector needs 'inst' (the instance it is on)")
    conn = {"inst": spec["inst"]}
    if spec.get("origin") is not None or (spec.get("frame") and spec.get("face") is None and spec.get("edge") is None and spec.get("vertex") is None):
        f = spec.get("frame") or {"o": spec["origin"], "z": spec.get("axis") or [0, 0, 1], "x": spec.get("x")}
        conn["at"] = "frame"
        conn["frame"] = frame_json(frame_from_json(f))
        return conn
    at = spec.get("at") or ("mid" if spec.get("face2") is not None else "vertex" if spec.get("vertex") is not None
                             else "edge" if spec.get("edge") is not None else "centroid")
    if at not in ("centroid", "edge", "vertex", "mid"):
        raise DocError("connector 'at' is one of centroid, edge, vertex, mid")
    conn["at"] = at
    for kind in ("face", "edge", "vertex"):
        r = _ref(state, body, kind, spec.get(kind))
        if r is not None and (kind == "face" or kind == at):
            conn[kind] = r
    if at == "mid":
        conn["face2"] = _ref(state, body, "face", spec.get("face2"))
        if conn.get("face") is None or conn["face2"] is None:
            raise DocError("a width connector needs two flat faces of the part (face, face2)")
    if at not in ("centroid", "mid") and at not in conn:
        raise DocError(f"connector at '{at}' needs the {at}")
    if "face" not in conn and at == "centroid":
        raise DocError("a mate connector needs a face, an edge or a vertex")
    hint = frame_from_json(spec["frame"]) if spec.get("frame") else None
    try:
        M, status = resolve(state, body, conn, hint)
    except Exception as e:  # noqa: BLE001
        raise DocError("the two faces of a width connector must be flat and parallel" if at == "mid" else f"the selected geometry was not found on the part ({e})") from e
    if status != "ok":
        raise DocError("the two faces of a width connector must be flat and parallel" if at == "mid" else "the selected geometry was not found on the part")
    conn["frame"] = frame_json(M)
    return conn


def resolve(state, body, conn: dict, hint=None):
    """(4x4 frame in the part's coordinates, status).  status: "ok", or "lost" when a reference no longer resolves
    (the stored frame is returned)."""
    stored = frame_from_json(conn["frame"]) if conn.get("frame") else hint
    if conn.get("at") == "frame":
        return stored, "ok"
    found = {}
    try:
        for kind in ("face", "edge", "vertex", "face2"):
            ref = conn.get(kind)
            if ref is None:
                continue
            if ref.get("body") != body.id:
                ref = {**ref, "body": body.id}
            r = E.resolve_one(state, ref)[0]
            if r.body is not body and r.body.id != body.id:
                raise E.RefError("reference resolved on another part")
            found[kind] = getattr(r, "face" if kind == "face2" else kind)
        if conn.get("at") == "mid":
            f1, f2 = face_info(found["face"]), face_info(found["face2"])
            if f1["type"] != "plane" or f2["type"] != "plane" or abs(abs(np.dot(f1["normal"], f2["normal"])) - 1) > 1e-6:
                raise E.RefError("width faces must be flat and parallel")
            z = np.array(f1["normal"])
            c1, c2 = np.array(f1["centroid"]), np.array(f2["centroid"])
            o = c1 + z * (((c2 - c1) @ z) / 2)              # under the first face's centre, half-way to the second
            return frame_matrix(o, z, None if stored is None else stored[:3, 0]), "ok"
    except Exception:  # noqa: BLE001  (RefError, or geometry that cannot be measured)
        if stored is None:
            raise
        return stored, "lost"
    return _geometry_frame(found.get("face"), found.get("edge"), found.get("vertex"), conn.get("at"), stored), "ok"


def surface(state, body, conn: dict) -> dict:
    """The surface a tangent mate touches, in the part's coordinates: {"type": plane | cylinder | sphere, "p", "d", "r"}
    (p: a point of the plane / of the axis / the centre; d: normal / axis direction)."""
    ref = conn.get("face")
    if ref is None:
        raise DocError("a tangent mate is picked on two faces (flat, cylindrical or spherical)")
    try:
        r = E.resolve_one(state, {**ref, "body": body.id})[0]
        fi = face_info(r.face)
    except Exception as e:  # noqa: BLE001
        raise DocError("a face of this tangent mate is gone") from e
    if fi["type"] == "plane":
        return {"type": "plane", "p": fi["centroid"], "d": fi["normal"], "r": 0.0}
    if fi["type"] == "cylinder":
        a0, z = np.array(fi["axis"]["origin"]), unit(np.array(fi["axis"]["dir"]))
        return {"type": "cylinder", "p": (a0 + ((np.array(fi["centroid"]) - a0) @ z) * z).tolist(), "d": z.tolist(), "r": float(fi["radius"])}
    if fi["type"] == "sphere":
        return {"type": "sphere", "p": fi["center"], "d": [0.0, 0.0, 1.0], "r": float(fi["radius"])}
    raise DocError(f"a tangent mate needs flat, cylindrical or spherical faces (this one is a {fi['type']})")


def is_planar(conn: dict) -> bool:
    """Z comes from the outward normal of a flat face (so two of these should face each other by default)."""
    return (conn.get("face") or {}).get("sig", {}).get("type") == "plane"
