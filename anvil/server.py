"""Anvil local server: document session, regeneration, meshes, exports, studies, Claude bridge.

Run:  python -m anvil  [file.anvil] [--port 8150] [--no-browser]
"""
from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import json
import os
import struct
import threading
import time
import traceback
import uuid

import numpy as np
from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from . import __version__, engine as E, feature as F, kernel as K, topo, units
from .document import Document, DocError, DOCS_DIR, new_doc
from .geom import STD_PLANES, Plane, face_info, edge_info, vertex_point, mass_props, bbox, distance as shape_distance
from .sketch import solver as sksolver

WEB = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web")
CUSTOM_DIR = os.path.expanduser(os.environ.get("ANVIL_FEATURES", "~/.anvil/features"))
# part colours: a light steel blue first (what a new part gets), then soft tints that tell parts apart at a glance
PALETTE = ["#a9bbd0", "#d6b98a", "#9ecbaa", "#c8a8d0", "#dba59b", "#93c7d4", "#c9c486", "#a9a6dc", "#d9ad88", "#9dcdbb"]


def pack(header: dict, arrays: dict) -> bytes:
    """Binary payload: uint32 header length, JSON header (with array table), 4-byte aligned raw arrays."""
    table, blobs, off = [], [], 0
    for name, a in arrays.items():
        a = np.ascontiguousarray(a)
        b = a.tobytes()
        pad = (-len(b)) % 4
        table.append({"name": name, "dtype": str(a.dtype), "shape": list(a.shape), "offset": off, "length": len(b)})
        blobs.append(b + b"\0" * pad)
        off += len(b) + pad
    h = dict(header)
    h["arrays"] = table
    hb = json.dumps(h, default=_json_default).encode()
    hb += b" " * ((-(len(hb) + 4)) % 4)
    return struct.pack("<I", len(hb)) + hb + b"".join(blobs)


def _json_default(o):
    if isinstance(o, np.ndarray):
        return o.tolist()
    if isinstance(o, (np.floating, np.integer)):
        return o.item()
    return str(o)


def jsonable(o):
    return json.loads(json.dumps(o, default=_json_default))


class Session:
    """One open document with its engine and caches."""

    def __init__(self):
        F.load_builtin()
        os.makedirs(CUSTOM_DIR, exist_ok=True)
        F.load_dir(CUSTOM_DIR)
        self.doc = Document()
        self.engines = {}           # Part Studio tab id -> Engine (each keeps its own feature cache)
        self._external = {}         # path -> (mtime, Document, {tab id: Engine}) for other documents that are referenced
        self._regen_stack = []      # (document path | None, tab id) of the Part Studios being regenerated right now
        self.lock = threading.RLock()
        self.result = None
        self.mesh_cache = {}        # revision tag -> (shape, bytes)
        self.mesh_order = []
        self._revs = {}             # hash(shape) -> (shape, serial)
        self._serial = 0
        self._token = uuid.uuid4().hex[:6]
        self.edit = None            # {"snapshot": json, "fid": id, "new": bool, "rollback": prev}
        self.clients: set = set()
        self.loop = None
        self.shots = {}             # id -> Future
        self.studies = {}           # study id -> run info
        self.claude = None
        self.regen()

    # ------------------------------------------------------------ regen + snapshot
    @property
    def engine(self) -> E.Engine:
        """The engine of the Part Studio that is loaded."""
        return self.engines.setdefault(self.doc.data["studio"], E.Engine())

    def regen(self):
        with self.lock:
            d = self.doc.data
            d["_dir"] = os.path.dirname(self.doc.path) if self.doc.path else os.getcwd()
            d["_studio_state"] = self.studio_state
            d["_studio"] = self.studio_source               # lets a feature (Derive) read another Part Studio
            self._regen_stack.append((None, d["studio"]))
            try:
                self.result = self.engine.regen(Document.effective(d))      # as the active configuration sees it
            finally:
                self._regen_stack.pop()
            return self.result

    def external_doc(self, path: str) -> Document:
        """Another document on disk, loaded read-only and reloaded when its file changes (Derive, inserting parts)."""
        path = os.path.abspath(os.path.expanduser(path))
        if self.doc.path and path == os.path.abspath(self.doc.path):
            return self.doc
        mtime = os.path.getmtime(path)
        hit = self._external.get(path)
        if hit is None or hit[0] != mtime:
            hit = self._external[path] = (mtime, Document.load(path), {})
        return hit[1]

    def studio_result(self, tid: str | None = None, doc: str | None = None, config: str | None = None) -> dict:
        """The regenerated result of a Part Studio: of this document (tid = tab id, default the loaded one), or of
        another document file (doc = path; tid defaults to its first Part Studio), in one of its configurations
        (config = id or name; default the active one).  Cached per studio (and per configuration by the engine)."""
        with self.lock:
            d = self.doc
            if doc:
                other = self.external_doc(doc)
                if other is not d:
                    tid = tid or next(t["id"] for t in other.tabs if t["type"] == "partstudio")
                    content = dict(Document.effective(other.studio_data(tid), config))
                    content["_dir"] = os.path.dirname(other.path)
                    content["units"] = other.data.get("units", "mm")
                    engines = self._external[os.path.abspath(other.path)][2]
                    content["_studio"] = lambda t=None, dd=None, token_only=False, config=None, _p=other.path: self.studio_source(t, dd or _p, token_only, config)
                    self._regen_stack.append((os.path.abspath(other.path), tid))
                    try:
                        return engines.setdefault(tid, E.Engine()).regen(content)
                    finally:
                        self._regen_stack.pop()
            if tid is None or tid == d.data["studio"]:
                if not config or d.config_row(tid, config) == d.configs(tid)["active"]:
                    return self.result
            content = dict(Document.effective(d.studio_data(tid), config))
            if tid is None or tid == d.data["studio"]:
                tid = d.data["studio"]
                content["_dir"] = d.data.get("_dir") or os.getcwd()
            content["_dir"] = d.data.get("_dir") or os.getcwd()
            content["units"] = d.data.get("units", "mm")
            content["_studio_state"] = self.studio_state
            content["_studio"] = self.studio_source
            self._regen_stack.append((None, tid, config))
            try:
                return self.engines.setdefault(tid, E.Engine()).regen(content)
            finally:
                self._regen_stack.pop()

    def find_studio(self, d: Document, tid: str | None) -> str:
        """A Part Studio's tab id from its id or its name (default: the first one that is not the loaded one, else the first)."""
        studios = [t for t in d.tabs if t["type"] == "partstudio"]
        if tid:
            for t in studios:
                if t["id"] == tid or t["name"] == tid:
                    return t["id"]
            raise DocError(f"no Part Studio '{tid}'")
        return studios[0]["id"]

    def studio_source(self, tid: str | None = None, doc: str | None = None, token_only=False, config: str | None = None) -> dict:
        """What Derive reads: {"state", "props" (names / colours of the parts), "name", "token", "self"}.  The token changes
        whenever the source Part Studio's definition changes (or the other document's file does)."""
        with self.lock:
            other = self.external_doc(doc) if doc else self.doc
            ext = other is not self.doc
            tid = self.find_studio(other, tid)
            content = Document.effective(other.studio_data(tid), config)
            blob = json.dumps({k: content.get(k) for k in ("features", "variables", "rollback")}, sort_keys=True, default=str)
            token = hashlib.sha1((blob + other.data.get("units", "mm") + (other.path or "") + tid).encode()).hexdigest()
            key = (os.path.abspath(other.path) if ext else None, tid)
            stack = [k[:2] for k in self._regen_stack]
            out = {"token": token, "name": other.tab(tid)["name"], "self": bool(stack) and stack[-1] == key}
            if token_only or out["self"]:
                return out
            if key in stack:
                raise DocError("Part Studios derive from each other in a loop")
            res = self.studio_result(tid, other.path if ext else None, config)
            out.update({"state": res["state"], "props": content.get("bodies", {})})
            return out

    def studio_state(self, tid: str | None = None, doc: str | None = None, config: str | None = None) -> E.State:
        return self.studio_result(tid, doc, config)["state"]

    def active_assembly(self) -> dict | None:
        t = self.doc.active_tab()
        return t if t["type"] == "assembly" else None

    def state(self) -> E.State:
        return self.result["state"]

    def body_color(self, bid, idx):
        return PALETTE[idx % len(PALETTE)]

    def body_mesh_key(self, body) -> str:
        """A revision tag for a body's geometry, unique for the life of this server.

        OpenCascade's own shape ids cannot be used directly: once a shape is freed its id is handed to the next
        shape, and a client would keep showing the old mesh.  So each shape gets a serial number here, and the
        table keeps the shape alive for as long as its entry exists."""
        k = hash(body.shape)
        hit = self._revs.get(k)
        if hit is None or not hit[0].IsSame(body.shape):
            if len(self._revs) > 4000:
                self._revs.clear()
                self.mesh_cache.clear()
                self.mesh_order.clear()
            self._serial += 1
            hit = self._revs[k] = (body.shape, self._serial)
        return f"{self._token}{hit[1]}-{len(body.names)}"

    def snapshot(self) -> dict:
        with self.lock:
            r = self.result
            st = r["state"]
            d = self.doc.data
            props = d.get("bodies", {})
            bodies = []
            from .fea_bridge import material_color
            for i, b in enumerate(st.bodies.values()):
                pr = props.get(b.id, {})
                mat = pr.get("material") or b.tags.get("material")
                bodies.append({"id": b.id, "name": pr.get("name") or b.name, "rev": self.body_mesh_key(b), "kind": b.kind,
                               "color": pr.get("color") or self.body_color(b.id, i),
                               "material": mat, "visible": pr.get("visible", True), "tags": b.tags, "created_by": b.created_by,
                               "opacity": pr.get("opacity", 1.0)})
            sketches = {}
            # a sketch is hidden once a later feature uses it, unless the user chose otherwise
            choice = d.get("sketch_vis", {})
            used = set()
            for f in d["features"]:
                if f["type"] != "sketch":
                    blob = json.dumps(f.get("params", {}))
                    for fid in st.sketches:
                        if f'"{fid}"' in blob:
                            used.add(fid)
            hidden = [fid for fid in st.sketches if not choice.get(fid, fid not in used)]
            for fid, sk in st.sketches.items():
                solved = st.solved.get(fid, {})
                sketches[fid] = {"id": fid, "plane": sk.plane.to_json(), "entities": solved.get("entities", {}),
                                 "dof": solved.get("dof"), "free": solved.get("free", {}), "conflicts": solved.get("conflicts", []),
                                 "redundant": solved.get("redundant", []), "ok": solved.get("ok", True),
                                 "regions": [self._region_json(g) for g in sk.regions], "polylines": self._spline_polylines(sk),
                                 "visible": fid not in hidden}
            variables = []
            for v in Document.effective(d).get("variables", []):
                q = r["variables"].get(v["name"])
                variables.append({"name": v["name"], "expr": v["expr"], "comment": v.get("comment", ""),
                                  "value": None if q is None else q.v, "dim": None if q is None else E.units._dimname(q.d),
                                  "error": r["var_errors"].get(v["name"])})
            planes = {k: p.to_json() for k, p in st.planes.items()}
            for k, p in planes.items():
                planes[k]["name"] = next((f["name"] for f in d["features"] if f["id"] == k), k)
            axes = {k: {"origin": a.origin.tolist(), "dir": a.dir.tolist()} for k, a in st.axes.items()}
            eff = Document.effective(d)
            doc_json = {k: v for k, v in eff.items() if not k.startswith("_") and k != "tabs"}
            cfg = d.get("configs")
            if cfg and cfg.get("cols"):                      # the table also needs the document's own (first row) values
                base = {}
                for col in cfg["cols"]:
                    key = Document.col_key(col)
                    if col["kind"] == "variable":
                        base[key] = next((v["expr"] for v in d.get("variables", []) if v["name"] == col["name"]), None)
                    else:
                        f = next((f for f in d["features"] if f["id"] == col["feature"]), None)
                        base[key] = None if f is None else (bool(f.get("suppressed")) if col["kind"] == "suppress"
                                                            else f.get("params", {}).get(col["param"]))
                doc_json["configs"] = {**cfg, "base": base}
            tabs = [{k: v for k, v in t.items() if k != "content"} for t in d["tabs"]]
            extra = {}
            asm = self.active_assembly()
            if asm is not None:
                from . import assembly
                extra = assembly.snapshot(self, asm)
                bodies = extra.pop("bodies", [])
                sketches, planes, axes = {}, {}, {}
            elif self.doc.active_tab()["type"] == "drawing":
                from . import drawing
                extra = drawing.snapshot(self, self.doc.active_tab())
                bodies, sketches, planes, axes = [], {}, {}, {}
            return jsonable({
                "doc": doc_json, "tabs": [{"id": t["id"], "type": t["type"], "name": t["name"]} for t in tabs],
                "active": d["active"], "studio": d["studio"], "units": d.get("units", "mm"), **extra,
                "results": {fid: res.to_json() for fid, res in r["results"].items()},
                "bodies": bodies, "sketches": sketches, "planes": planes, "axes": axes, "variables": variables,
                "rev": self.doc.rev, "path": self.doc.path, "dirty": self.doc.dirty,
                "can_undo": bool(self.doc.undo_stack), "can_redo": bool(self.doc.redo_stack),
                "regen_ms": round(r["ms"], 2), "edit": None if not self.edit else {"fid": self.edit["fid"], "new": self.edit["new"]},
                "debug": [fid for fid, res in r["results"].items() if res.debug],
                "load_errors": F.LOAD_ERRORS, "version": __version__,
            })

    def _region_json(self, g):
        m = K.tessellate(g.face, 0.05)
        return {"key": g.key, "depth": g.depth, "area": g.area, "c": g.centroid, "c2": g.centroid2d,
                "positions": [] if m is None else np.round(m["positions"].reshape(-1), 5).tolist(),
                "indices": [] if m is None else m["indices"].reshape(-1).tolist()}

    def _spline_polylines(self, sk):
        out = {}
        for eid, e in list(sk.edges.items()) + list(sk.cedges.items()):
            try:
                if edge_info(e)["type"] in ("line", "circle"):
                    continue
            except Exception:  # noqa: BLE001
                pass
            pl = K.tessellate_edges([e], 0.02)
            if pl:
                out[eid] = [[float(v) for v in sk.plane.to_local(p)[:2]] for p in pl[0]]
        return out

    def mesh_bytes(self, bid: str) -> bytes:
        with self.lock:
            asm = self.active_assembly()
            if asm is not None:
                from . import assembly
                body = assembly.resolve_body(self, asm, bid)
            else:
                body = self.state().bodies.get(bid)
            if body is None:
                raise KeyError(bid)
            key = self.body_mesh_key(body)
            hit = self.mesh_cache.get(key)
            # entries pin their shape: OpenCascade reuses the id of a freed shape, and a stale mesh must never be served
            if hit is not None and hit[0].IsSame(body.shape):
                return hit[1]
            m = K.tessellate(body.shape)
            if m is None:
                raise KeyError(bid)
            ef = body.edge_faces()
            faces = body.faces()
            # triangle ranges per face (triangles are stored face by face)
            fid = m["face_ids"]
            starts = np.searchsorted(fid, np.arange(len(faces)), side="left")
            ends = np.searchsorted(fid, np.arange(len(faces)), side="right")
            eid = m["edge_ids"]
            edges = body.edges()
            es = np.searchsorted(eid, np.arange(len(edges)), side="left")
            ee = np.searchsorted(eid, np.arange(len(edges)), side="right")
            header = {"id": bid, "rev": key, "bbox": m["bbox"],
                      "faces": [E.face_meta(body, f) for f in faces],
                      "edges": [E.edge_meta(body, e, ef) for e in edges],
                      "face_ranges": np.stack([starts, ends - starts], 1).tolist(),
                      "edge_ranges": np.stack([es, ee - es], 1).tolist()}
            data = pack(header, {"positions": m["positions"], "normals": m["normals"], "indices": m["indices"],
                                 "edge_positions": m["edge_positions"], "vertices": m["vertices"]})
            self.mesh_cache[key] = (body.shape, data)
            self.mesh_order.append(key)
            if len(self.mesh_order) > 600:
                self.mesh_cache.pop(self.mesh_order.pop(0), None)
            return data

    def debug_bytes(self, fid: str) -> bytes:
        with self.lock:
            res = self.result["results"].get(fid)
            items, P, I, EP, col = [], [], [], [], []
            base = 0
            if res:
                for shape, color in res.debug:
                    if shape.ShapeType().name in ("TopAbs_EDGE", "TopAbs_WIRE"):
                        for pl in K.tessellate_edges(topo.edges(shape) if shape.ShapeType().name == "TopAbs_WIRE" else [shape]):
                            seg = np.empty((2 * (len(pl) - 1), 3), np.float32)
                            seg[0::2], seg[1::2] = pl[:-1], pl[1:]
                            EP.append(seg)
                        continue
                    m = K.tessellate(shape)
                    if m is None:
                        continue
                    items.append({"color": color, "start": int(sum(len(x) for x in I)), "count": int(len(m["indices"]))})
                    P.append(m["positions"])
                    I.append(m["indices"] + base)
                    EP.append(m["edge_positions"])
                    base += len(m["positions"])
            z3 = np.zeros((0, 3), np.float32)
            return pack({"items": items}, {"positions": np.concatenate(P) if P else z3,
                                           "indices": np.concatenate(I).astype(np.uint32) if I else np.zeros((0, 3), np.uint32),
                                           "edge_positions": np.concatenate(EP) if EP else z3})

    # ------------------------------------------------------------ editing transactions (live dialogs)
    def begin_edit(self, fid: str | None, ftype: str | None = None, params: dict | None = None, index: int | None = None):
        with self.lock:
            if self.edit:
                self.commit_edit()
            snap = self.doc._snapshot()
            prev_rb = self.doc.data.get("rollback")
            new = fid is None
            if new:
                fid = self.doc.add_feature(ftype, params, index=index, checkpoint=False)
            self.edit = {"snapshot": snap, "fid": fid, "new": new, "rollback": prev_rb}
            # show the model as of this feature while it is being edited
            idx = self.doc.index(fid)
            self.doc.data["rollback"] = idx + 1 if idx + 1 < len(self.doc.features) else None
            self.regen()
            return fid

    def commit_edit(self):
        with self.lock:
            if not self.edit:
                return
            ed, self.edit = self.edit, None
            self.doc.data["rollback"] = ed["rollback"]
            if ed["rollback"] is not None and ed["new"]:
                self.doc.data["rollback"] = ed["rollback"] + 1
            self.doc.undo_stack.append(ed["snapshot"])
            self.doc.redo_stack.clear()
            self.doc._changed()
            self.regen()
            self.autosave()

    def cancel_edit(self):
        with self.lock:
            if not self.edit:
                return
            ed, self.edit = self.edit, None
            self.doc._replace(json.loads(ed["snapshot"]))
            self.doc._changed()
            self.regen()

    def autosave(self):
        """Documents save themselves. A new document gets a file as soon as it has content (unless it was created
        as a scratch document with save=False)."""
        d = self.doc
        if not d.path and (d.data.get("_scratch") or not (d.data.get("features") or d.data.get("variables") or len(d.data.get("tabs", [])) > 1)):
            return
        try:
            d.save()
        except OSError:
            pass

    # ------------------------------------------------------------ document operations (UI + Claude share these)
    def op(self, name: str, a: dict) -> dict:
        """Apply one named operation. Returns extra info (e.g. the new feature id)."""
        d = self.doc
        out = {}
        live = bool(self.edit) and a.get("live", False)
        with self.lock:
            if name == "add_feature":
                out["id"] = d.add_feature(a["type"], a.get("params"), a.get("name"), a.get("index"))
            elif name == "update_feature":
                d.update_feature(a["id"], a.get("params"), a.get("name"), a.get("suppressed"), checkpoint=not live,
                                 replace=a.get("replace", False))
            elif name == "delete_feature":
                d.delete_feature(a["id"])
            elif name == "move_feature":
                d.move_feature(a["id"], int(a["index"]))
            elif name == "set_rollback":
                d.set_rollback(a.get("index"))
            elif name == "set_variable":
                d.set_variable(a["name"], a["expr"], a.get("comment"))
            elif name == "delete_variable":
                d.delete_variable(a["name"])
            elif name == "rename_variable":
                d.rename_variable(a["old"], a["new"])
            elif name == "set_body":
                props = {k: a[k] for k in ("name", "color", "material", "visible", "opacity") if k in a}
                d.set_body_prop(a["id"], checkpoint=not a.get("quiet", False), **props)
            elif name == "set_sketch_visible":
                d.data.setdefault("sketch_vis", {})[a["id"]] = bool(a.get("visible", True))
                d._changed()
            elif name == "set_view":
                # named views of the Part Studio: {"name", "view": {yaw, pitch, zoom, target} | null to delete}
                views = d.data.setdefault("views", {})
                if a.get("view") is None:
                    views.pop(a["name"], None)
                else:
                    views[str(a["name"])] = a["view"]
                d._changed()
            elif name == "set_plane_visible":
                # construction planes and the origin: {"id" | "ids": [...], "visible": bool}; ids are top / front / right /
                # origin or a plane feature's id
                vis = d.data.setdefault("plane_vis", {})
                for pid in a.get("ids") or [a["id"]]:
                    vis[str(pid)] = bool(a.get("visible", True))
                d._changed()
            elif name in ("add_tab", "activate_tab", "rename_tab", "delete_tab", "duplicate_tab", "move_tab"):
                if self.edit:
                    self.commit_edit()
                if name == "add_tab":
                    out["id"] = d.add_tab(a.get("type", "partstudio"), a.get("name"))
                elif name == "activate_tab":
                    d.activate_tab(a["id"])
                elif name == "rename_tab":
                    d.rename_tab(a["id"], a["name"])
                elif name == "delete_tab":
                    d.delete_tab(a["id"])
                    self.engines.pop(a["id"], None)
                elif name == "duplicate_tab":
                    out["id"] = d.duplicate_tab(a["id"])
                else:
                    d.move_tab(a["id"], a["index"])
            elif name.startswith("config_"):
                r = d.config_op(name, a)
                if r is not None:
                    out["id"] = r
            elif name == "set_units":
                d.set_units(a["units"])
            elif name.startswith("asm_"):
                asm = self.active_assembly() if not a.get("tab") else d.tab(a["tab"])
                if asm is None or asm.get("type") != "assembly":
                    raise DocError("open an Assembly tab first")
                from . import assembly
                out.update(assembly.op(self, asm, name, a) or {})
            elif name.startswith("dwg_"):
                dwg = d.active_tab() if not a.get("tab") else d.tab(a["tab"])
                if dwg.get("type") != "drawing":
                    raise DocError("open a Drawing tab first")
                from . import drawing
                out.update(drawing.op(self, dwg, name, a) or {})
            elif name == "rename":
                d._checkpoint()
                d.data["name"] = a["name"]
                d._changed()
            elif name == "undo":
                if self.edit:
                    self.cancel_edit()
                else:
                    d.undo()
            elif name == "redo":
                d.redo()
            elif name == "begin_edit":
                out["id"] = self.begin_edit(a.get("id"), a.get("type"), a.get("params"), a.get("index"))
                return out
            elif name == "commit_edit":
                self.commit_edit()
                return out
            elif name == "cancel_edit":
                self.cancel_edit()
                return out
            elif name == "add_study":
                out["id"] = d.add_study(a["study"])
            elif name == "update_study":
                d.update_study(a["id"], a["patch"], checkpoint=not a.get("quiet", False))
            elif name == "delete_study":
                d.delete_study(a["id"])
            elif name == "save_version":
                out["file"] = d.save_version(a.get("label", "version"))
            elif name == "restore_version":
                d.restore_version(a["file"])
            elif name == "reload_features":
                F.load_dir(CUSTOM_DIR)
                self.engines.clear()
            else:
                raise DocError(f"unknown operation '{name}'")
            self.regen()
            if not self.edit:
                self.autosave()
        return out

    # ------------------------------------------------------------ files
    def new(self, name="Untitled"):
        with self.lock:
            self.edit = None
            self.doc = Document(new_doc(name))
            self.engines = {}
            self.regen()

    def open(self, path: str):
        with self.lock:
            self.edit = None
            self.doc = Document.load(os.path.expanduser(path))
            self.engines = {}
            self.regen()

    def describe(self, detail="normal") -> dict:
        """Compact description of the model for Claude: features with status, parts with size, sketches."""
        with self.lock:
            r, st, d = self.result, self.state(), self.doc.data
            feats = []
            for i, f in enumerate(d["features"]):
                res = r["results"].get(f["id"])
                item = {"id": f["id"], "type": f["type"], "name": f["name"], "status": res.status if res else "?"}
                if res and res.message:
                    item["message"] = res.message
                if detail != "brief":
                    item["params"] = _brief_params(f)
                if f["type"] == "sketch" and f["id"] in st.solved:
                    item["dof"] = st.solved[f["id"]].get("dof")
                    if f["id"] in st.sketches:
                        item["regions"] = [g.key for g in st.sketches[f["id"]].regions]
                feats.append(item)
            parts = []
            props = d.get("bodies", {})
            for b in st.bodies.values():
                mp = K.body_props(b)          # a surface has an area and no volume, a curve a length
                bb = bbox(b.shape, tight=True) or bbox(b.shape)
                pr = props.get(b.id, {})
                parts.append({"id": b.id, "name": pr.get("name") or b.name, "material": pr.get("material") or b.tags.get("material"),
                              "volume_mm3": round(mp["volume_mm3"], 3), "bbox": [[round(x, 4) for x in bb[0]], [round(x, 4) for x in bb[1]]],
                              "faces": len(b.faces()), "tags": b.tags, "kind": b.kind, "area_mm2": round(mp["area_mm2"], 3)})
            return jsonable({"name": d.get("name"), "path": self.doc.path, "variables": [
                {"name": v["name"], "expr": v["expr"], "value": (r["variables"][v["name"]].v if v["name"] in r["variables"] else None)}
                for v in d.get("variables", [])], "features": feats, "parts": parts, "rollback": d.get("rollback"),
                "studies": [{"id": s["id"], "type": s.get("type"), "name": s.get("name")} for s in d.get("studies", [])]})

    def query(self, q: dict, limit=200) -> list:
        """Run a reference / query and describe what it found (for Claude and for the UI's query box)."""
        with self.lock:
            st = self.state()
            refs = E.resolve_one(st, q)
            out = []
            for r in refs[:limit]:
                if r.kind == "face":
                    idx = _index_of(r.body.faces(), r.face)
                    m = E.face_meta(r.body, r.face)
                    out.append({"kind": "face", "body": r.body.id, "index": idx, **m, "ref": E.make_ref(st, "face", r.body.id, idx)})
                elif r.kind == "edge":
                    idx = _index_of(r.body.edges(), r.edge)
                    m = E.edge_meta(r.body, r.edge, r.body.edge_faces())
                    m["convexity"] = K.edge_convexity(r.body, r.edge)
                    out.append({"kind": "edge", "body": r.body.id, "index": idx, **m, "ref": E.make_ref(st, "edge", r.body.id, idx)})
                elif r.kind == "vertex":
                    idx = _index_of(r.body.vertices(), r.vertex)
                    out.append({"kind": "vertex", "body": r.body.id, "index": idx, "p": r.point.tolist(),
                                "ref": E.make_ref(st, "vertex", r.body.id, idx)})
                elif r.kind == "body":
                    out.append({"kind": "body", "id": r.body.id, "name": r.body.name, "ref": {"t": "body", "id": r.body.id}})
                else:
                    out.append({"kind": r.kind})
            return jsonable(out)

    def measure(self, refs: list) -> dict:
        with self.lock:
            st = self.state()
            items = []
            for ref in refs:
                items.extend(E.resolve_one(st, ref))
            return jsonable(measure_refs(items))

    def export_dxf(self, ref: dict, path: str | None = None) -> str:
        """A flat face (or a sketch) as a DXF outline in its own plane: for laser / waterjet / router work."""
        import build123d as bd
        with self.lock:
            st = self.state()
            r = E.resolve_one(st, ref)[0]
            from .sheetmetal import export as sm_export
            if sm_export.handles(st, r):      # a sheet-metal part (or its flat-pattern body): the flat pattern, with bend lines
                try:
                    return sm_export.export_flat_dxf(st, r, path, self.doc.data, os.path.dirname(self.doc.path) if self.doc.path else DOCS_DIR,
                                                     self.doc.data.get("bodies", {}))
                except ValueError as e:
                    raise DocError(str(e)) from e
            if r.kind == "face":
                plane = E.plane_from_face(r.face)
                shapes = [r.face]
                label = "face"
            elif r.kind in ("sketch", "region"):
                plane = r.sketch.plane
                shapes = [g.face for g in r.sketch.material_regions()] if r.kind == "sketch" else [r.region.face]
                label = "sketch"
            else:
                raise DocError("select a flat face or a sketch to export as DXF")
            T = np.linalg.inv(plane.T())
            from .geom import transform_shape
            name = self.doc.data.get("name", "model")
            if not path:
                out_dir = os.path.join(os.path.dirname(self.doc.path) if self.doc.path else DOCS_DIR, "exports")
                os.makedirs(out_dir, exist_ok=True)
                path = os.path.join(out_dir, f"{name} - {label}.dxf")
            path = os.path.expanduser(path)
            ex = bd.ExportDXF(unit=bd.Unit.MM)
            for s in shapes:
                ex.add_shape(bd.Face(transform_shape(s, T)))
            ex.write(path)
            return path

    def export(self, fmt: str, body_ids: list | None = None, path: str | None = None) -> str:
        with self.lock:
            st = self.state()
            props = self.doc.data.get("bodies", {})
            bodies = [b for b in st.bodies.values() if (not body_ids or b.id in body_ids) and props.get(b.id, {}).get("visible", True) is not False
                      or (body_ids and b.id in body_ids)]
            if not bodies:
                raise DocError("nothing to export")
            fmt = fmt.lower().lstrip(".")
            name = self.doc.data.get("name", "model")
            if not path:
                out_dir = os.path.join(os.path.dirname(self.doc.path) if self.doc.path else DOCS_DIR, "exports")
                os.makedirs(out_dir, exist_ok=True)
                suffix = "" if len(bodies) != 1 else " - " + (props.get(bodies[0].id, {}).get("name") or bodies[0].name)
                path = os.path.join(out_dir, f"{name}{suffix}.{fmt}")
            path = os.path.expanduser(path)
            import build123d as bd
            solids = []
            for b in bodies:
                s = bd.Solid(b.shape) if b.kind == "solid" else bd.Shape(b.shape)
                s.label = props.get(b.id, {}).get("name") or b.name
                solids.append(s)
            if fmt in ("step", "stp"):
                comp = bd.Compound(children=solids, label=name)
                bd.export_step(comp, path)
            elif fmt == "stl":
                bd.export_stl(bd.Compound(solids) if len(solids) > 1 else solids[0], path, tolerance=0.01, angular_tolerance=0.1)
            elif fmt == "3mf":
                m = bd.Mesher()
                for s in solids:
                    m.add_shape(s, linear_deflection=0.01, angular_deflection=0.1)
                m.write(path)
            elif fmt in ("brep", "brp"):
                topo.write_brep(K.compound([b.shape for b in bodies]), path)
            else:
                raise DocError(f"unknown export format '{fmt}' (step, stl, 3mf, brep)")
            return path


def _index_of(items, shape):
    h = hash(shape)
    for i, s in enumerate(items):
        if hash(s) == h:
            return i
    return -1


def _brief_params(f):
    fdef = F.REGISTRY.get(f["type"])
    p = f.get("params", {})
    if f["type"] == "sketch":
        ents = p.get("entities", {})
        kinds = {}
        for e in ents.values():
            kinds[e.get("type")] = kinds.get(e.get("type"), 0) + 1
        return {"plane": p.get("plane"), "entities": kinds, "constraints": len(p.get("constraints", []))}
    if not fdef:
        return p
    out = {}
    for spec in fdef.flat_params():
        if spec["id"] in p and F.visible(spec, {**fdef.defaults(), **p}):
            v = p[spec["id"]]
            if spec["kind"] == "ref":
                v = [_brief_ref(r) for r in (v or [])]
            elif spec["kind"] == "string" and isinstance(v, str) and len(v) > 400:
                v = v[:400] + "…"
            out[spec["id"]] = v
    return out


def _brief_ref(r):
    t = r.get("t")
    if t == "face":
        return f"face {r.get('name')} of {r.get('body')}"
    if t == "edge":
        return f"edge between {' & '.join(r.get('faces', []))} of {r.get('body')}"
    if t in ("plane", "axis", "body", "sketch"):
        return f"{t} {r.get('id')}"
    if t == "skpoint":
        return f"point {r.get('id')} of sketch {r.get('sketch')}"
    if t == "region":
        return f"region {r.get('key')} of sketch {r.get('sketch')}"
    return r


def measure_refs(items: list) -> dict:
    """Onshape-style measure: single entity -> its size; two entities -> distance / angle."""
    def shape_of(r):
        return getattr(r, "face", None) or getattr(r, "edge", None) or getattr(r, "vertex", None) or getattr(getattr(r, "body", None), "shape", None)

    def desc(r):
        if r.kind == "face":
            i = r.info
            d = {"kind": "face", "type": i["type"], "area": i["area"]}
            if "radius" in i:
                d["radius"] = i["radius"]
                d["diameter"] = 2 * i["radius"]
            return d
        if r.kind in ("edge", "skedge"):
            i = r.info
            d = {"kind": "edge", "type": i["type"], "length": i["length"]}
            if "radius" in i:
                d["radius"] = i["radius"]
                d["diameter"] = 2 * i["radius"]
            return d
        if r.kind in ("vertex", "skpoint"):
            return {"kind": "point", "point": r.point.tolist()}
        if r.kind == "body":
            mp = mass_props(r.body.shape)
            return {"kind": "part", "volume": mp["volume_mm3"], "area": mp["area_mm2"], "com": mp["com"]}
        return {"kind": r.kind}

    out = {"items": [desc(r) for r in items]}
    if len(items) == 2:
        a, b = items
        from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeVertex
        from OCP.gp import gp_Pnt

        def shp(r):
            if r.kind == "skpoint":
                return BRepBuilderAPI_MakeVertex(gp_Pnt(*r.point)).Vertex()
            return shape_of(r)
        sa, sb = shp(a), shp(b)
        if sa is not None and sb is not None:
            dd = shape_distance(sa, sb)
            if dd:
                out["distance"] = dd["distance"]
                out["delta"] = (np.array(dd["p2"]) - np.array(dd["p1"])).tolist()
                out["p1"], out["p2"] = dd["p1"], dd["p2"]

        def direction(r):
            i = getattr(r, "info", None) if r.kind in ("face", "edge", "skedge") else None
            if not i:
                return None, None
            if r.kind == "face":
                if i["type"] == "plane":
                    return np.array(i["normal"]), "normal"
                if "axis" in i:
                    return np.array(i["axis"]["dir"]), "axis"
            else:
                if i["type"] == "line":
                    return np.array(i["dir"]), "axis"
                if i["type"] == "circle":
                    return np.array(i["axis"]), "axis"
            return None, None
        da, ka = direction(a)
        db, kb = direction(b)
        if da is not None and db is not None:
            c = abs(float(np.dot(da, db))) if ka == kb else float(np.sqrt(max(0.0, 1 - np.dot(da, db) ** 2)))
            ang = float(np.degrees(np.arccos(min(1.0, c))))
            out["angle"] = ang
            out["parallel"] = ang < 1e-6
        # centre distance for circles / cylinders
        def centre(r):
            i = getattr(r, "info", None) if r.kind in ("face", "edge", "skedge") else None
            if i and "center" in i:
                return np.array(i["center"])
            if i and "axis" in i and isinstance(i["axis"], dict):
                return np.array(i["axis"]["origin"]), np.array(i["axis"]["dir"])
            return None
        ca, cb = centre(a), centre(b)
        if ca is not None and cb is not None:
            pa = ca if not isinstance(ca, tuple) else ca[0]
            pb = cb if not isinstance(cb, tuple) else cb[0]
            if isinstance(ca, tuple) and isinstance(cb, tuple) and abs(abs(ca[1] @ cb[1]) - 1) < 1e-9:
                v = pb - pa
                v = v - (v @ ca[1]) * ca[1]
                out["center_distance"] = float(np.linalg.norm(v))
            elif not isinstance(ca, tuple) and not isinstance(cb, tuple):
                out["center_distance"] = float(np.linalg.norm(pb - pa))
    if len(items) > 1:
        tot_len = sum(i.get("length", 0) for i in out["items"])
        tot_area = sum(i.get("area", 0) for i in out["items"] if i["kind"] == "face")
        if tot_len:
            out["total_length"] = tot_len
        if tot_area:
            out["total_area"] = tot_area
    return out


# =========================================================================== FastAPI app
SESSION: Session | None = None


@contextlib.asynccontextmanager
async def _lifespan(_app):
    S().loop = asyncio.get_running_loop()
    yield
    try:
        from . import headless
        headless.shutdown()
    except Exception:  # noqa: BLE001
        pass


app = FastAPI(title="Anvil", lifespan=_lifespan)


def S() -> Session:
    global SESSION
    if SESSION is None:
        SESSION = Session()
    return SESSION


async def broadcast(msg: dict, skip=None):
    s = S()
    dead = []
    for ws in list(s.clients):
        if ws is skip:
            continue
        try:
            await ws.send_json(msg)
        except Exception:  # noqa: BLE001
            dead.append(ws)
    for ws in dead:
        s.clients.discard(ws)


def notify(msg: dict):
    """Thread-safe broadcast from worker threads."""
    s = S()
    if s.loop:
        asyncio.run_coroutine_threadsafe(broadcast(msg), s.loop)


@app.get("/api/state")
def api_state():
    return S().snapshot()


@app.get("/api/defs")
def api_defs():
    from .fea_bridge import materials_json
    from .features.hole import SIZES
    return jsonable({"features": {k: v.to_json() for k, v in F.REGISTRY.items()}, "materials": materials_json(),
                     "hole_sizes": SIZES, "std_planes": {k: p.to_json() for k, p in STD_PLANES.items()},
                     "custom_dir": CUSTOM_DIR, "docs_dir": DOCS_DIR})


@app.post("/api/op")
async def api_op(req: Request):
    body = await req.json()
    s = S()
    try:
        out = await asyncio.to_thread(s.op, body["op"], body.get("args", {}))
    except (DocError, KeyError) as e:
        raise HTTPException(400, str(e)) from e
    snap = await asyncio.to_thread(s.snapshot)
    await broadcast({"type": "state", "rev": snap["rev"], "source": body.get("client")})
    return {"ok": True, **out, "state": snap}


@app.post("/api/ops")
async def api_ops(req: Request):
    """Several operations as one request (one regeneration is shown to the UI)."""
    body = await req.json()
    s = S()
    outs = []
    try:
        for o in body["ops"]:
            outs.append(await asyncio.to_thread(s.op, o["op"], o.get("args", {})))
    except (DocError, KeyError) as e:
        raise HTTPException(400, f"operation {len(outs) + 1}: {e}") from e
    snap = await asyncio.to_thread(s.snapshot)
    await broadcast({"type": "state", "rev": snap["rev"], "source": body.get("client")})
    return {"ok": True, "results": outs, "state": snap}


@app.post("/api/assembly")
async def api_assembly(req: Request):
    """Assembly work that does not change the document: dragging a part, driving a mate, insert sources,
    interference, mass, export (anvil/assembly live(); docs/assembly.md).  No state round trip, no broadcast."""
    from . import assembly
    try:
        return jsonable(await asyncio.to_thread(assembly.live, S(), await req.json()))
    except (DocError, KeyError, F.FeatureError) as e:
        raise HTTPException(400, str(e)) from e


@app.post("/api/drawing")
async def api_drawing(req: Request):
    """Drawing work that does not change the document: view geometry, annotation previews, export (anvil/drawing
    live(); docs/drawing.md).  No state round trip, no broadcast.  An export asked with "download" comes back as the file."""
    from . import drawing
    try:
        out = await asyncio.to_thread(drawing.live, S(), await req.json())
    except (DocError, KeyError, F.FeatureError) as e:
        raise HTTPException(400, str(e)) from e
    if isinstance(out, dict) and out.get("_file"):
        return FileResponse(out["_file"], filename=os.path.basename(out["_file"]))
    return jsonable(out)


@app.get("/api/mesh/{bid}")
def api_mesh(bid: str):
    try:
        return Response(S().mesh_bytes(bid), media_type="application/octet-stream")
    except KeyError as e:
        raise HTTPException(404, "no such part") from e


@app.get("/api/debugmesh/{fid}")
def api_debug(fid: str):
    return Response(S().debug_bytes(fid), media_type="application/octet-stream")


@app.post("/api/sketch/solve")
async def api_sketch_solve(req: Request):
    b = await req.json()
    s = S()
    variables = s.result["variables"] if s.result else {}
    try:
        res = sksolver.solve(b["entities"], b.get("constraints", []), variables, drag=b.get("drag"), analyse=b.get("analyse", True))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(400, str(e)) from e
    return jsonable(dict(res))


@app.post("/api/ref")
async def api_ref(req: Request):
    b = await req.json()
    try:
        return jsonable(E.make_ref(S().state(), b["kind"], b["body"], int(b.get("index", 0))))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(400, str(e)) from e


@app.post("/api/query")
async def api_query(req: Request):
    b = await req.json()
    try:
        return {"results": S().query(b["q"], int(b.get("limit", 200)))}
    except F.FeatureError as e:
        raise HTTPException(400, str(e)) from e


@app.post("/api/measure")
async def api_measure(req: Request):
    b = await req.json()
    try:
        return S().measure(b["refs"])
    except F.FeatureError as e:
        raise HTTPException(400, str(e)) from e


@app.get("/api/describe")
def api_describe(detail: str = "normal"):
    return S().describe(detail)


@app.get("/api/massprops/{bid}")
def api_massprops(bid: str):
    s = S()
    b = s.state().bodies.get(bid)
    if not b:
        raise HTTPException(404, "no such part")
    from .fea_bridge import material
    mat = s.doc.data.get("bodies", {}).get(bid, {}).get("material") or b.tags.get("material")
    dens = (material(mat) or {}).get("density") if mat else None
    mp = K.body_props(b, dens)
    mp["material"] = mat
    mp["bbox"] = bbox(b.shape, tight=True)
    return jsonable(mp)


THUMBS_DIR = os.path.join(DOCS_DIR, ".thumbs")
TRASH_DIR = os.path.join(DOCS_DIR, ".trash")


def _thumb_path(doc_path: str) -> str:
    return os.path.join(THUMBS_DIR, os.path.basename(doc_path) + ".png")


def _in_docs(path: str) -> str:
    """A document path that must lie in the documents folder (the manage / thumbnail endpoints touch nothing else)."""
    p = os.path.abspath(os.path.expanduser(path))
    if os.path.dirname(p) != os.path.abspath(DOCS_DIR) or not p.endswith(".anvil"):
        raise HTTPException(400, "not a document in the documents folder")
    return p


@app.get("/api/docs")
def api_docs():
    os.makedirs(DOCS_DIR, exist_ok=True)
    out = []
    for fn in sorted(os.listdir(DOCS_DIR)):
        if fn.endswith(".anvil"):
            p = os.path.join(DOCS_DIR, fn)
            item = {"name": fn[:-6], "path": p, "mtime": os.path.getmtime(p), "size": os.path.getsize(p)}
            tp = _thumb_path(p)
            if os.path.exists(tp):
                item["thumb"] = f"/api/thumb?path={fn}&t={int(os.path.getmtime(tp))}"
            try:
                with open(p, encoding="utf-8") as f:
                    d = json.load(f)
                tabs = d.get("tabs") or [{"type": "partstudio"}]
                item.update({"units": d.get("units", "mm"), "studios": sum(t["type"] == "partstudio" for t in tabs),
                             "assemblies": sum(t["type"] == "assembly" for t in tabs)})
            except (OSError, ValueError):
                item["broken"] = True
            out.append(item)
    out.sort(key=lambda d: -d["mtime"])
    return {"docs": out, "dir": DOCS_DIR, "current": S().doc.path, "versions": S().doc.versions()}


@app.get("/api/thumb")
def api_thumb(path: str):
    tp = _thumb_path(path)
    if not os.path.exists(tp):
        raise HTTPException(404, "no thumbnail")
    return FileResponse(tp, media_type="image/png", headers={"Cache-Control": "no-store"})


@app.post("/api/thumb")
async def api_thumb_save(req: Request):
    """The UI posts a small picture of the open document; the documents page shows it."""
    b = await req.json()
    s = S()
    if not s.doc.path or os.path.dirname(os.path.abspath(s.doc.path)) != os.path.abspath(DOCS_DIR):
        return {"ok": False}
    png = b.get("png", "")
    if "," in png:
        png = png.split(",", 1)[1]
    os.makedirs(THUMBS_DIR, exist_ok=True)
    with open(_thumb_path(s.doc.path), "wb") as f:
        f.write(base64.b64decode(png))
    return {"ok": True}


@app.post("/api/docs/manage")
async def api_docs_manage(req: Request):
    """Rename, duplicate or delete (move to .trash) a document in the documents folder."""
    import shutil
    b = await req.json()
    s = S()
    act, path = b.get("action"), _in_docs(b.get("path", ""))
    if not os.path.exists(path):
        raise HTTPException(404, "no such document")
    current = bool(s.doc.path) and os.path.abspath(s.doc.path) == path
    reload = False

    def free_name(name):
        base = "".join(c if c.isalnum() or c in " -_" else "_" for c in name).strip() or "Untitled"
        cand, n = os.path.join(DOCS_DIR, base + ".anvil"), 2
        while os.path.exists(cand):
            cand = os.path.join(DOCS_DIR, f"{base} {n}.anvil")
            n += 1
        return cand

    def move_side_files(src, dst):
        if os.path.isdir(src + ".versions"):
            os.replace(src + ".versions", dst + ".versions")
        if os.path.exists(_thumb_path(src)):
            os.makedirs(os.path.dirname(_thumb_path(dst)), exist_ok=True)
            os.replace(_thumb_path(src), _thumb_path(dst))

    with s.lock:
        if act == "rename":
            name = (b.get("name") or "").strip()
            if not name:
                raise HTTPException(400, "a document needs a name")
            if current:
                s.doc.save()
            new = free_name(name)
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
            data["name"] = name
            with open(new, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=1)
            os.remove(path)
            move_side_files(path, new)
            if current:
                s.doc.data["name"] = name
                s.doc.path = new
                s.doc._changed()
                reload = True
        elif act == "duplicate":
            if current:
                s.doc.save()
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
            data["name"] = (b.get("name") or f"{data.get('name', 'Untitled')} copy").strip()
            new = free_name(data["name"])
            with open(new, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=1)
            if os.path.exists(_thumb_path(path)):
                shutil.copyfile(_thumb_path(path), _thumb_path(new))
        elif act == "delete":
            os.makedirs(TRASH_DIR, exist_ok=True)
            stamp = time.strftime("%Y%m%d-%H%M%S")
            dst = os.path.join(TRASH_DIR, f"{stamp} {os.path.basename(path)}")
            os.replace(path, dst)
            if os.path.isdir(path + ".versions"):
                os.replace(path + ".versions", dst + ".versions")
            if os.path.exists(_thumb_path(path)):
                os.remove(_thumb_path(path))
            if current:                                   # the open document went away: open the newest other one
                rest = sorted((os.path.join(DOCS_DIR, f) for f in os.listdir(DOCS_DIR) if f.endswith(".anvil")), key=os.path.getmtime)
                if rest:
                    s.open(rest[-1])
                else:
                    s.new("Untitled")
                reload = True
        else:
            raise HTTPException(400, "unknown action")
    snap = s.snapshot()
    if reload:
        await broadcast({"type": "state", "rev": snap["rev"], "reload": True})
    return {"ok": True, "state": snap, **api_docs()}


@app.get("/api/studios")
def api_studios(doc: str = ""):
    """The Part Studios of this document (or of another document file) with their parts: for Derive and for
    inserting parts into an assembly."""
    s = S()
    try:
        with s.lock:
            d = s.external_doc(doc) if doc else s.doc
            out = []
            for t in d.tabs:
                if t["type"] != "partstudio":
                    continue
                ext = d is not s.doc
                try:
                    st = s.studio_state(t["id"], d.path if ext else None)
                    props = d.studio_data(t["id"]).get("bodies", {})
                    parts = [{"id": b.id, "name": (props.get(b.id) or {}).get("name") or b.name} for b in st.bodies.values()]
                except Exception as e:  # noqa: BLE001
                    parts = []
                    out.append({"id": t["id"], "name": t["name"], "parts": parts, "error": str(e)})
                    continue
                out.append({"id": t["id"], "name": t["name"], "parts": parts, "current": (not ext) and t["id"] == d.data["studio"]})
            return {"doc": d.path, "name": d.data.get("name"), "studios": out}
    except (OSError, ValueError, DocError) as e:
        raise HTTPException(400, str(e)) from e


@app.post("/api/file")
async def api_file(req: Request):
    b = await req.json()
    s = S()
    act = b.get("action")
    try:
        if act == "new":
            s.new(b.get("name", "Untitled"))
            if b.get("save", True):
                s.doc.save()
            else:
                s.doc.data["_scratch"] = True          # not written to disk until "save" / "save_as"
        elif act == "open":
            s.open(b["path"])
        elif act == "save":
            s.doc.data.pop("_scratch", None)
            s.doc.save(b.get("path"))
        elif act == "save_as":
            s.doc.data["name"] = b.get("name", s.doc.data["name"])
            s.doc.data.pop("_scratch", None)
            s.doc.path = None
            s.doc.save(b.get("path"))
        else:
            raise HTTPException(400, "unknown action")
    except (OSError, json.JSONDecodeError) as e:
        raise HTTPException(400, str(e)) from e
    snap = s.snapshot()
    await broadcast({"type": "state", "rev": snap["rev"], "reload": True})
    return {"ok": True, "state": snap}


@app.post("/api/export")
async def api_export(req: Request):
    b = await req.json()
    try:
        if b["format"].lower().lstrip(".") == "dxf":
            if not b.get("ref"):
                raise DocError("DXF export needs a flat face or a sketch: pass ref")
            path = await asyncio.to_thread(S().export_dxf, b["ref"], b.get("path"))
        else:
            path = await asyncio.to_thread(S().export, b["format"], b.get("bodies"), b.get("path"))
    except (DocError, F.FeatureError) as e:
        raise HTTPException(400, str(e)) from e
    if b.get("download"):
        return FileResponse(path, filename=os.path.basename(path))
    return {"ok": True, "path": path}


@app.post("/api/import")
async def api_import(req: Request):
    """Upload a CAD file (multipart-free: raw body, ?name=...) and add an Import feature for it."""
    name = req.query_params.get("name", "import.step")
    data = await req.body()
    s = S()
    d = os.path.join(os.path.dirname(s.doc.path) if s.doc.path else DOCS_DIR, "imports")
    os.makedirs(d, exist_ok=True)
    p = os.path.join(d, os.path.basename(name))
    with open(p, "wb") as f:
        f.write(data)
    out = await asyncio.to_thread(s.op, "add_feature", {"type": "import", "params": {"path": p}, "name": os.path.basename(name)})
    snap = s.snapshot()
    await broadcast({"type": "state", "rev": snap["rev"]})
    return {"ok": True, **out, "state": snap}


# ----- screenshots: asked of a connected UI (what the user sees), or rendered by headless Chrome
@app.post("/api/render")
async def api_render(req: Request):
    b = await req.json()
    s = S()
    from . import render
    try:
        png = await render.render(s, b, broadcast)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(500, f"render failed: {e}") from e
    if b.get("save"):
        p = os.path.expanduser(b["save"])
        with open(p, "wb") as f:
            f.write(png)
        return {"ok": True, "path": p}
    return Response(png, media_type="image/png")


@app.post("/api/shot/{sid}")
async def api_shot(sid: str, req: Request):
    b = await req.json()
    fut = S().shots.pop(sid, None)
    if fut and not fut.done():
        fut.set_result(base64.b64decode(b["png"].split(",", 1)[-1]))
    return {"ok": True}


# ----- studies (FEA)
@app.post("/api/study/run")
async def api_study_run(req: Request):
    b = await req.json()
    from . import fea_bridge
    try:
        info = fea_bridge.start_study(S(), b["id"], notify)
    except (DocError, F.FeatureError, ValueError) as e:
        raise HTTPException(400, str(e)) from e
    return jsonable(info)


@app.post("/api/study/cancel")
async def api_study_cancel(req: Request):
    b = await req.json()
    from . import fea_bridge
    fea_bridge.cancel_study(S(), b["id"])
    return {"ok": True}


@app.get("/api/study/{sid}/status")
def api_study_status(sid: str):
    from . import fea_bridge
    return jsonable(fea_bridge.study_status(S(), sid))


@app.get("/api/study/{sid}/result")
def api_study_result(sid: str):
    from . import fea_bridge
    data = fea_bridge.study_result_bytes(S(), sid)
    if data is None:
        raise HTTPException(404, "no result")
    return Response(data, media_type="application/octet-stream")


# ----- Claude
@app.post("/api/claude/send")
async def api_claude_send(req: Request):
    b = await req.json()
    from . import claude_bridge
    try:
        return await claude_bridge.send(S(), b, broadcast)
    except RuntimeError as e:
        raise HTTPException(400, str(e)) from e


@app.post("/api/claude/stop")
async def api_claude_stop():
    from . import claude_bridge
    await claude_bridge.stop(S())
    return {"ok": True}


@app.post("/api/claude/warm")
async def api_claude_warm(req: Request):
    """Start the chat's Claude process ahead of the first message ({model?}: the panel's model choice)."""
    from . import claude_bridge
    return await claude_bridge.warm(S(), await req.json())


@app.get("/api/claude/history")
def api_claude_history():
    from . import claude_bridge
    return claude_bridge.history(S())


@app.post("/api/claude/reset")
async def api_claude_reset():
    from . import claude_bridge
    await claude_bridge.reset(S())
    return {"ok": True}


@app.get("/api/claude/image/{slug}/{name}")
def api_claude_image(slug: str, name: str):
    """A render Claude looked at during a chat (shown in the panel next to the tool call)."""
    from . import claude_bridge
    p = claude_bridge.image_path(slug, name)
    if not p:
        raise HTTPException(404, "no such image")
    return FileResponse(p)


# ----- custom feature source (the in-app FeatureScript-style editor)
@app.get("/api/custom")
def api_custom_list():
    os.makedirs(CUSTOM_DIR, exist_ok=True)
    files = []
    for fn in sorted(os.listdir(CUSTOM_DIR)):
        if fn.endswith(".py"):
            p = os.path.join(CUSTOM_DIR, fn)
            files.append({"name": fn, "path": p, "source": open(p, encoding="utf-8").read(), "error": F.LOAD_ERRORS.get(p)})
    return {"dir": CUSTOM_DIR, "files": files}


@app.post("/api/custom")
async def api_custom_save(req: Request):
    b = await req.json()
    name = os.path.basename(b["name"])
    if not name.endswith(".py"):
        name += ".py"
    p = os.path.join(CUSTOM_DIR, name)
    os.makedirs(CUSTOM_DIR, exist_ok=True)
    if b.get("delete"):
        if os.path.exists(p):
            os.remove(p)
    else:
        with open(p, "w", encoding="utf-8") as f:
            f.write(b["source"])
        F.load_file(p)
    s = S()
    s.engines.clear()
    s.regen()
    snap = s.snapshot()
    await broadcast({"type": "state", "rev": snap["rev"], "defs": True})
    return {"ok": True, "error": F.LOAD_ERRORS.get(p), "state": snap}


@app.websocket("/ws")
async def ws(ws: WebSocket):
    await ws.accept()
    s = S()
    s.clients.add(ws)
    try:
        while True:
            msg = await ws.receive_json()
            t = msg.get("type")
            if t == "solve":       # interactive sketch dragging: lowest latency path
                variables = s.result["variables"] if s.result else {}
                try:
                    res = sksolver.solve(msg["entities"], msg.get("constraints", []), variables, drag=msg.get("drag"),
                                         analyse=msg.get("analyse", False))
                    await ws.send_json({"type": "solved", "seq": msg.get("seq"), **jsonable(dict(res))})
                except Exception as e:  # noqa: BLE001
                    await ws.send_json({"type": "solved", "seq": msg.get("seq"), "error": str(e)})
            elif t == "hello":
                ws.state.role = msg.get("role", "ui")
    except WebSocketDisconnect:
        pass
    finally:
        s.clients.discard(ws)


@app.get("/")
def index():
    return FileResponse(os.path.join(WEB, "index.html"), headers={"Cache-Control": "no-store"})


class NoCacheStatic(StaticFiles):
    async def get_response(self, path, scope):
        r = await super().get_response(path, scope)
        if not path.startswith("vendor/"):
            r.headers["Cache-Control"] = "no-store"
        return r


app.mount("/", NoCacheStatic(directory=WEB), name="web")
