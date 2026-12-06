"""Glue between documents and the FEA solvers: materials, turning a study into a job, running it, results.

Study (stored in doc["studies"]):
  {"id", "name", "type": "static" | "modal" | "thermal" | "magnetic",
   "bodies": [body ids] | null            (null = every visible solid part that is not a print support)
   "materials": {body id: material name}  (optional override; otherwise the part's own material)
   "mesh": {"size": "2 mm" | null, "order": 2, "refine": [{"faces": [refs], "size": "0.5 mm"}]}
   # static / modal
   "fixtures": [{"type": "fixed" | "slider" | "displacement", "faces": [refs], "value": [ux, uy, uz] (null = free)}]
   "loads":    [{"type": "force", "faces": [refs], "vector": [Fx, Fy, Fz]}                 N, total over the faces
                {"type": "force", "faces": [refs], "magnitude": "200", "direction": "normal" | "+x".."-z" | [x,y,z]}
                {"type": "pressure", "faces": [refs], "value": "0.5"}                      MPa, into the surface
                {"type": "gravity", "vector": [0, 0, -9.81]}]                               m/s^2
   "n_modes": 6
   # thermal
   "thermal": [{"type": "temperature", "faces", "value"}, {"type": "heat_flux", "faces", "power"},
               {"type": "convection", "faces", "h", "T_inf"}, {"type": "heat_generation", "bodies", "power"}]
   # magnetic
   "magnetic": {body id: {"kind": "magnet", "grade": "N52", "direction": "+z" | [x,y,z] | {"face": ref} (its normal)}
                         | {"kind": "iron", "bh": "1018 Steel"} | {"kind": "linear", "mu_r": 1000} | {"kind": "air"}}
   "force_on": [[body ids], ...] | null   (groups to report force on; null = all magnets as one group and all iron as another)
   "padding": null | "40 mm", "mesh_size": null | "2 mm"}
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import threading
import time

import numpy as np

from . import engine as E, topo, units
from .document import DocError
from .feature import FeatureError
from .geom import face_info, unit

RUNS = os.path.expanduser(os.environ.get("ANVIL_RUNS", "~/.cache/anvil/runs"))


# --------------------------------------------------------------------------- materials
def _lib():
    try:
        from .fea import materials
        return materials.MATERIALS
    except Exception:  # noqa: BLE001
        return {}


def materials_json():
    """Structural materials by name, plus `_groups` with the magnetic material names for the UI."""
    flat = dict(_lib())
    groups = {"magnets": [], "iron": [], "nonmagnetic": []}
    try:
        from .fea import magmaterials as mm
        groups = mm.list_materials()
    except Exception:  # noqa: BLE001
        pass
    flat["_groups"] = groups
    return flat


def material(name):
    if not name:
        return None
    lib = _lib()
    if name in lib:
        return lib[name]
    try:
        from .fea.materials import get_material
        return get_material(name)
    except Exception:  # noqa: BLE001
        return None


def material_color(name):
    m = material(name)
    return (m or {}).get("color")


# --------------------------------------------------------------------------- study -> job
_DIRS = {"+x": [1, 0, 0], "-x": [-1, 0, 0], "+y": [0, 1, 0], "-y": [0, -1, 0], "+z": [0, 0, 1], "-z": [0, 0, -1],
         "x": [1, 0, 0], "y": [0, 1, 0], "z": [0, 0, 1]}


def _num(v, variables, what="value"):
    try:
        return units.number(v, variables)
    except units.ExprError as e:
        raise ValueError(f"{what}: {e}") from e


def _len(v, variables, what="length"):
    try:
        return units.length(v, variables)
    except units.ExprError as e:
        raise ValueError(f"{what}: {e}") from e


def study_bodies(session, study):
    st = session.state()
    props = session.doc.data.get("bodies", {})
    ids = study.get("bodies")
    if ids:
        missing = [b for b in ids if b not in st.bodies]
        if missing:
            raise ValueError(f"part(s) no longer in the model: {', '.join(missing)}")
        return [st.bodies[b] for b in ids]
    return [b for b in st.bodies.values() if b.kind == "solid" and not b.tags.get("support") and props.get(b.id, {}).get("visible", True) is not False]


def _face_refs(session, refs, bodies, what):
    """Resolve face references to [[body index, face index], ...] within the study's body list."""
    st = session.state()
    index = {b.id: i for i, b in enumerate(bodies)}
    fmaps = {}
    out = []
    for ref in refs or []:
        for r in E.resolve_one(st, ref):
            if r.kind == "body":
                if r.body.id in index:
                    out += [[index[r.body.id], k] for k in range(len(r.body.faces()))]
                continue
            if r.kind != "face":
                raise ValueError(f"{what}: select faces")
            if r.body.id not in index:
                raise ValueError(f"{what}: a selected face belongs to {r.body.name}, which is not in this study")
            fm = fmaps.setdefault(r.body.id, {hash(f): k for k, f in enumerate(r.body.faces())})
            out.append([index[r.body.id], fm[hash(r.face)]])
    if not out:
        raise ValueError(f"{what}: no faces selected")
    # unique, order kept
    seen, uniq = set(), []
    for o in out:
        if tuple(o) not in seen:
            seen.add(tuple(o))
            uniq.append(o)
    return uniq


def _direction(session, d, faces_idx, bodies, what):
    if d is None or d == "normal":
        # into the surface: minus the area-weighted mean outward normal of the faces
        n = np.zeros(3)
        for bi, fi in faces_idx:
            i = face_info(bodies[bi].faces()[fi])
            nn = i.get("normal") or i.get("mid_normal")
            if nn is not None:
                n += np.array(nn) * i["area"]
        if np.linalg.norm(n) < 1e-12:
            raise ValueError(f"{what}: the selected faces have no net normal; give a direction")
        return -unit(n)
    if isinstance(d, str):
        if d.lower() not in _DIRS:
            raise ValueError(f"{what}: unknown direction '{d}'")
        return np.array(_DIRS[d.lower()], float)
    if isinstance(d, dict):
        ref = d.get("face") or d.get("ref")
        r = E.resolve_one(session.state(), ref)[0]
        i = r.info
        if r.kind == "face":
            v = i.get("normal") or (i.get("axis") or {}).get("dir")
        else:
            v = i.get("dir") or i.get("axis")
        if v is None:
            raise ValueError(f"{what}: that selection has no direction")
        return unit(v) * (-1.0 if d.get("flip") else 1.0)
    v = np.array([float(x) for x in d])
    if np.linalg.norm(v) < 1e-12:
        raise ValueError(f"{what}: direction is zero")
    return unit(v)


def build_job(session, study: dict) -> tuple[dict, list]:
    """Returns (job dict, bodies). Raises ValueError with a message the user can act on."""
    variables = session.result["variables"]
    bodies = study_bodies(session, study)
    if not bodies:
        raise ValueError("there are no parts to analyse")
    kind = study.get("type", "static")
    props = session.doc.data.get("bodies", {})
    job = {"type": kind, "body_ids": [b.id for b in bodies], "body_names": [props.get(b.id, {}).get("name") or b.name for b in bodies]}

    if kind in ("static", "modal", "thermal"):
        mats = []
        for b in bodies:
            name = (study.get("materials") or {}).get(b.id) or props.get(b.id, {}).get("material") or b.tags.get("material")
            m = material(name)
            if not m:
                raise ValueError(f"{props.get(b.id, {}).get('name') or b.name} has no material. Assign one first.")
            mats.append(dict(m))
        job["materials"] = mats
        mesh = dict(study.get("mesh") or {})
        size = mesh.get("size")
        job["mesh"] = {"size": _len(size, variables, "mesh size") if size not in (None, "", "auto") else None, "order": int(mesh.get("order", 2)),
                       "refine": [{"faces": _face_refs(session, r.get("faces"), bodies, "mesh refinement"), "size": _len(r.get("size", "1 mm"), variables)}
                                  for r in mesh.get("refine", []) if r.get("faces")]}
        job["mesh"]["target_tets"] = {"draft": 8000, "standard": 22000, "fine": 70000, "very_fine": 180000}.get(mesh.get("quality", "standard"), 22000)
    if kind in ("static", "modal"):
        fx = []
        for i, f in enumerate(study.get("fixtures", [])):
            what = f"fixture {i + 1}"
            item = {"type": f.get("type", "fixed"), "faces": _face_refs(session, f.get("faces"), bodies, what)}
            if item["type"] == "displacement":
                item["value"] = [None if v in (None, "", "free") else _len(v, variables, what) for v in (f.get("value") or [0, 0, 0])]
            fx.append(item)
        if not fx and kind == "static":
            raise ValueError("add at least one fixture (something has to hold the part)")
        job["fixtures"] = fx
    if kind == "static":
        loads = []
        for i, ld in enumerate(study.get("loads", [])):
            what = f"load {i + 1}"
            t = ld.get("type", "force")
            if t == "gravity":
                g = ld.get("vector") or [0, 0, -9.81]
                if ld.get("direction"):
                    g = (np.array(_DIRS[str(ld["direction"]).lower()], float) * _num(ld.get("g", 9.81), variables)).tolist()
                loads.append({"type": "gravity", "vector": [float(x) for x in g]})
                continue
            faces = _face_refs(session, ld.get("faces"), bodies, what)
            if t == "pressure":
                loads.append({"type": "pressure", "faces": faces, "value": _num(ld.get("value", 0), variables, what)})
            elif t == "force":
                if ld.get("vector") is not None and ld.get("magnitude") in (None, ""):
                    vec = [_num(v, variables, what) for v in ld["vector"]]
                else:
                    mag = _num(ld.get("magnitude", 0), variables, what)
                    vec = (_direction(session, ld.get("direction"), faces, bodies, what) * mag).tolist()
                loads.append({"type": "force", "faces": faces, "vector": vec})
            else:
                raise ValueError(f"{what}: unknown load type '{t}'")
        if not loads:
            raise ValueError("add at least one load")
        job["loads"] = loads
    if kind == "modal":
        job["n_modes"] = int(study.get("n_modes", 6))
    if kind == "thermal":
        bcs = []
        for i, bc in enumerate(study.get("thermal", [])):
            what = f"thermal condition {i + 1}"
            t = bc.get("type")
            item = {"type": t}
            if t == "heat_generation":
                ids = bc.get("bodies")
                item["bodies"] = None if not ids else [job["body_ids"].index(b) for b in ids if b in job["body_ids"]]
                item["power"] = _num(bc.get("power", 0), variables, what)
            else:
                item["faces"] = _face_refs(session, bc.get("faces"), bodies, what)
                for k in ("value", "power", "h", "T_inf"):
                    if bc.get(k) not in (None, ""):
                        item[k] = _num(bc[k], variables, what)
            bcs.append(item)
        if not any(b["type"] in ("temperature", "convection") for b in bcs):
            raise ValueError("add a fixed temperature or a convection surface (heat needs somewhere to go)")
        job["thermal_bcs"] = bcs
    if kind == "magnetic":
        mag = study.get("magnetic") or {}
        keep, mm = [], []
        for b in bodies:
            spec = dict(mag.get(b.id) or {})
            if not spec:
                tag = (props.get(b.id, {}).get("material") or b.tags.get("material") or "").lower()
                spec = {"kind": "iron", "bh": "1018 Steel"} if ("steel" in tag and "stainless 304" not in tag) else {"kind": "air"}
            k = spec.get("kind", "air")
            if k == "air":
                continue                       # non-magnetic parts do not change the field: leave them out
            if k == "magnet":
                name = props.get(b.id, {}).get("name") or b.name
                spec["direction"] = _direction(session, spec.get("direction", "+z"), [], bodies, f"magnet {name}").tolist()
                spec.setdefault("grade", "N52")
            keep.append(b)
            mm.append(spec)
        if not any(m["kind"] == "magnet" for m in mm):
            raise ValueError("mark at least one part as a magnet")
        bodies = keep
        job["body_ids"] = [b.id for b in bodies]
        job["body_names"] = [props.get(b.id, {}).get("name") or b.name for b in bodies]
        job["mag_materials"] = mm
        groups = study.get("force_on")
        if groups:
            job["force_groups"] = [[job["body_ids"].index(b) for b in g if b in job["body_ids"]] for g in groups]
        else:
            job["force_groups"] = touching_groups(bodies)
        job["force_group_names"] = [_group_name([job["body_names"][i] for i in g]) for g in job["force_groups"]]
        if study.get("padding") not in (None, ""):
            job["padding"] = _len(study["padding"], variables, "air padding")
        if study.get("mesh_size") not in (None, "", "auto"):
            job["mesh_size"] = _len(study["mesh_size"], variables, "mesh size")
        job["dim"] = "3d"
        if str(study.get("dim", "3d")).lower() == "2d":
            _section_job(session, study, job, bodies, mm, variables)
    return job, bodies


def _wire_polygon(wire, plane, defl=0.03):
    from OCP.BRepTools import BRepTools_WireExplorer
    from OCP.TopAbs import TopAbs_REVERSED
    from .kernel import _discretize_edge
    exp = BRepTools_WireExplorer(wire)
    pts = []
    while exp.More():
        e = exp.Current()
        p = _discretize_edge(e, defl)
        if p is not None and len(p) >= 2:
            if e.Orientation() == TopAbs_REVERSED:
                p = p[::-1]
            pts.extend(p[:-1])
        exp.Next()
    return [[float(v) for v in plane.to_local(q)[:2]] for q in pts]


def section_regions(shape, plane):
    """Cut a solid with a plane: [{"outer": [[u, v], ...], "holes": [...]}] in the plane's coordinates."""
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace
    from OCP.BRepTools import BRepTools
    from OCP.TopAbs import TopAbs_WIRE
    from OCP.TopoDS import TopoDS
    from . import kernel as K
    big = BRepBuilderAPI_MakeFace(plane.gp_pln(), -1e4, 1e4, -1e4, 1e4).Face()
    try:
        cut = K.boolean_shapes("common", [big], [shape])
    except K.KernelError:
        return []
    out = []
    for f in topo.faces(cut):
        outer = BRepTools.OuterWire_s(f)
        m = topo._map(f, TopAbs_WIRE)
        holes = []
        for i in range(1, m.Extent() + 1):
            w = TopoDS.Wire(m.FindKey(i))
            if not w.IsSame(outer):
                holes.append(_wire_polygon(w, plane))
        poly = _wire_polygon(outer, plane)
        if len(poly) >= 3:
            out.append({"outer": poly, "holes": [h for h in holes if len(h) >= 3]})
    return out


def _section_job(session, study, job, bodies, mm, variables):
    """2D planar magnetics on a section through the model (FEMM-style): seconds instead of minutes."""
    ref = study.get("section") or {"t": "plane", "id": "front"}
    r = E.resolve_one(session.state(), ref)[0]
    if r.kind == "plane":
        plane = r.plane
    elif r.kind == "face":
        plane = E.plane_from_face(r.face)
    else:
        raise ValueError("2D study: choose a plane (or flat face) to cut the model with")
    regions, region_body = [], []
    lo, hi = 1e18, -1e18
    for bi, (b, spec) in enumerate(zip(bodies, mm)):
        polys = section_regions(b.shape, plane)
        mat = dict(spec)
        if mat.get("kind") == "magnet":
            d = np.array(mat["direction"], float)
            d2 = [float(d @ plane.x), float(d @ plane.y)]
            if np.hypot(*d2) < 0.2:
                raise ValueError(f"{job['body_names'][bi]} is magnetised (almost) straight through the section plane: "
                                 "a 2D study needs the magnetisation in the plane. Pick another section plane or solve in 3D.")
            mat["direction"] = d2
            if polys:
                bb = __import__("anvil.geom", fromlist=["bbox"]).bbox(b.shape, tight=True)
                cs = np.array([[bb[i][0], bb[j][1], bb[k][2]] for i in (0, 1) for j in (0, 1) for k in (0, 1)])
                w = (cs - plane.origin) @ plane.normal
                lo, hi = min(lo, w.min()), max(hi, w.max())
        for poly in polys:
            regions.append({**poly, "material": mat})
            region_body.append(bi)
    if not any(m["material"].get("kind") == "magnet" for m in regions):
        raise ValueError("the section plane does not cut through any magnet")
    depth = study.get("depth")
    job["depth"] = _len(depth, variables, "depth") if depth not in (None, "", "auto") else float(hi - lo)
    body_groups = job["force_groups"]
    job["force_groups_bodies"] = body_groups
    job["force_groups"] = [[ri for ri, bi in enumerate(region_body) if bi in g] for g in body_groups]
    keep = [i for i, g in enumerate(job["force_groups"]) if g]
    job["force_groups"] = [job["force_groups"][i] for i in keep]
    job["force_groups_bodies"] = [body_groups[i] for i in keep]
    job["force_group_names"] = [job["force_group_names"][i] for i in keep]
    job.update(dim="2d", regions=regions, region_body=region_body, problem="planar",
               plane={"origin": plane.origin.tolist(), "x": plane.x.tolist(), "y": plane.y.tolist(), "normal": plane.normal.tolist()})


def touching_groups(bodies, tol=1e-3):
    """Bodies that touch move as one assembly: the force is reported per assembly (it is computed through the
    air around each one, so a magnet glued to its backing plate must be in the same group as the plate)."""
    from .geom import distance as shape_distance
    from .kernel import bboxes_overlap
    n = len(bodies)
    parent = list(range(n))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    for i in range(n):
        for j in range(i + 1, n):
            if find(i) == find(j) or not bboxes_overlap(bodies[i].shape, bodies[j].shape, tol):
                continue
            d = shape_distance(bodies[i].shape, bodies[j].shape)
            if d and d["distance"] <= tol:
                parent[find(i)] = find(j)
    groups = {}
    for i in range(n):
        groups.setdefault(find(i), []).append(i)
    return list(groups.values())


def _group_name(names):
    if len(names) <= 2:
        return " + ".join(names)
    return f"{names[0]} + {len(names) - 1} more"


# --------------------------------------------------------------------------- running
def _run_dir(session, sid):
    name = "".join(c if c.isalnum() else "_" for c in (session.doc.data.get("name") or "doc"))
    key = hashlib.md5((session.doc.path or name).encode()).hexdigest()[:8]
    return os.path.join(RUNS, f"{name}-{key}", sid)


_geo_keys = {}


def _geo_key(body):
    """A fingerprint of a body's geometry that is the same in every session (unlike OpenCascade's object ids)."""
    k = (hash(body.shape), len(body.names))
    hit = _geo_keys.get(k)
    # the entry keeps the shape alive: OpenCascade reuses the id of a freed shape for a new one
    if hit is None or not hit[0].IsSame(body.shape):
        if len(_geo_keys) > 2000:
            _geo_keys.clear()
        from .geom import mass_props, bbox
        mp = mass_props(body.shape)
        bb = bbox(body.shape, tight=True) or [[0, 0, 0], [0, 0, 0]]
        vals = [mp["volume_mm3"], mp["area_mm2"], *mp["com"], *bb[0], *bb[1]]
        hit = _geo_keys[k] = (body.shape, f"{len(body.faces())}:" + ",".join(f"{v:.5f}" for v in vals))
    return hit[1]


def model_key(bodies, job):
    h = hashlib.md5()
    for b in bodies:
        h.update(_geo_key(b).encode())
    h.update(json.dumps(job, sort_keys=True, default=str).encode())
    return h.hexdigest()[:16]


def start_study(session, sid: str, notify) -> dict:
    with session.lock:
        study = session.doc.study(sid)
        try:
            job, bodies = build_job(session, study)
        except FeatureError as e:
            raise ValueError(str(e)) from e
        cancel_study(session, sid)
        jd = _run_dir(session, sid)
        os.makedirs(jd, exist_ok=True)
        for fn in os.listdir(jd):
            os.remove(os.path.join(jd, fn))
        job["shapes"] = []
        for i, b in enumerate(bodies):
            topo.write_brep(b.shape, os.path.join(jd, f"body_{i}.brep"))
            job["shapes"].append(f"body_{i}.brep")
        job["key"] = model_key(bodies, {k: v for k, v in job.items() if k != "shapes"})
        with open(os.path.join(jd, "job.json"), "w", encoding="utf-8") as f:
            json.dump(job, f)
    env = dict(os.environ)
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    env["PYTHONPATH"] = root + os.pathsep + env.get("PYTHONPATH", "")
    log = open(os.path.join(jd, "worker.log"), "w", encoding="utf-8")
    proc = subprocess.Popen([sys.executable, "-m", "anvil.fea.worker", jd], cwd=root, env=env, stdout=log, stderr=subprocess.STDOUT)
    run = {"id": sid, "state": "running", "progress": 0.0, "msg": "Starting", "dir": jd, "proc": proc, "started": time.time(), "key": job["key"],
           "type": job["type"]}
    session.studies[sid] = run

    def watch():
        pos = 0
        pp = os.path.join(jd, "progress.jsonl")
        while proc.poll() is None:
            pos = _read_progress(run, pp, pos, notify)
            time.sleep(0.15)
        _read_progress(run, pp, pos, notify)
        if run.get("state") == "cancelled":
            return
        if proc.returncode == 0 and os.path.exists(os.path.join(jd, "summary.json")):
            run["summary"] = json.load(open(os.path.join(jd, "summary.json"), encoding="utf-8"))
            run["state"] = "done"
            run["progress"] = 1.0
        else:
            err = {"error": "the solver stopped unexpectedly"}
            ep = os.path.join(jd, "error.json")
            if os.path.exists(ep):
                err = json.load(open(ep, encoding="utf-8"))
            else:
                try:
                    tail = open(os.path.join(jd, "worker.log"), encoding="utf-8").read()[-600:]
                    err["error"] += ": " + tail.strip().splitlines()[-1] if tail.strip() else ""
                except OSError:
                    pass
            run["state"] = "error"
            run["error"] = friendly_error(err)
        run["seconds"] = round(time.time() - run["started"], 2)
        notify({**public(run), "type": "study"})

    threading.Thread(target=watch, daemon=True).start()
    return public(run)


def friendly_error(err: dict) -> str:
    msg = err.get("error", "failed")
    free = err.get("free_modes")
    if free:
        return "The model can still move freely (" + "; ".join(free[:4]) + "). Add or extend fixtures so it is fully held."
    return msg


def _read_progress(run, path, pos, notify):
    try:
        with open(path, encoding="utf-8") as f:
            f.seek(pos)
            lines = f.readlines()
            pos = f.tell()
    except OSError:
        return pos
    if lines:
        try:
            last = json.loads(lines[-1])
            run["progress"], run["msg"] = last["p"], last["msg"]
            notify({**public(run), "type": "study"})
        except json.JSONDecodeError:
            pass
    return pos


def public(run):
    return {k: v for k, v in run.items() if k not in ("proc", "dir")}


def cancel_study(session, sid):
    run = session.studies.get(sid)
    if run and run.get("proc") and run["proc"].poll() is None:
        run["state"] = "cancelled"
        run["proc"].terminate()
        try:
            run["proc"].wait(timeout=3)
        except subprocess.TimeoutExpired:
            run["proc"].kill()


def study_status(session, sid):
    run = session.studies.get(sid)
    if run is None:
        # a result from an earlier session?
        jd = _run_dir(session, sid)
        sp = os.path.join(jd, "summary.json")
        if os.path.exists(sp) and os.path.exists(os.path.join(jd, "result.npz")):
            try:
                job = json.load(open(os.path.join(jd, "job.json"), encoding="utf-8"))
                run = {"id": sid, "state": "done", "progress": 1.0, "msg": "Done", "dir": jd, "summary": json.load(open(sp, encoding="utf-8")), "key": job.get("key"),
                       "type": job.get("type")}
                session.studies[sid] = run
            except (OSError, json.JSONDecodeError):
                return {"id": sid, "state": "none"}
        else:
            return {"id": sid, "state": "none"}
    out = public(run)
    if run.get("state") == "done":
        # is the result still for the current model and setup?
        try:
            with session.lock:
                job, bodies = build_job(session, session.doc.study(sid))
                out["stale"] = model_key(bodies, job) != run.get("key")
        except Exception:  # noqa: BLE001
            out["stale"] = True
    return out


def study_result_bytes(session, sid):
    run = session.studies.get(sid) or {}
    if run.get("state") != "done":
        study_status(session, sid)
        run = session.studies.get(sid) or {}
    if run.get("state") != "done":
        return None
    from .server import pack
    data = np.load(os.path.join(run["dir"], "result.npz"))
    job = json.load(open(os.path.join(run["dir"], "job.json"), encoding="utf-8"))
    arrays = {k: data[k] for k in data.files}
    header = {"summary": run["summary"], "type": run.get("type"), "body_ids": job.get("body_ids"), "body_names": job.get("body_names"),
              "force_group_names": job.get("force_group_names")}
    return pack(header, arrays)


def wait_study(session, sid, timeout=600.0):
    """Block until a run finishes (used by tests and the MCP tools)."""
    t0 = time.time()
    while time.time() - t0 < timeout:
        run = session.studies.get(sid)
        if run and run.get("state") in ("done", "error", "cancelled"):
            return public(run)
        time.sleep(0.1)
    raise TimeoutError("study did not finish in time")
