"""Assembly outputs: what can be inserted, interference, mass properties, bill of materials, measuring, export of the
positioned assembly, and the text descriptions Claude reads."""
from __future__ import annotations

import csv as _csv
import io
import math
import os
from types import SimpleNamespace

import numpy as np

from .. import kernel as K
from ..document import DocError, DOCS_DIR
from ..geom import mass_props, transform_shape, face_info, edge_info, vertex_point
from . import model as M
from .model import SEP


def sources(session, doc_path: str | None = None, for_tab: str | None = None) -> dict:
    """Part Studios (of this document, or of another document file) with their parts and configurations, and the
    Assembly tabs that can go into the assembly `for_tab`, for the Insert dialog."""
    try:
        doc = session.external_doc(doc_path) if doc_path else session.doc
    except (OSError, ValueError) as e:
        raise DocError(f"cannot open {doc_path}: {e}") from e
    if doc is session.doc:
        doc_path = None
    out = []
    for t in doc.tabs:
        if t["type"] != "partstudio":
            continue
        src = {"tab": t["id"], **({"doc": doc_path} if doc_path else {})}
        st = M.source_state(session, src)
        parts = []
        if st is not None:
            for b in st.bodies.values():
                s = {**src, "body": b.id}
                pr = M.source_props(session, s)
                parts.append({"body": b.id, "name": pr.get("name") or b.name, "color": M.part_color(session, s, st, b), "kind": b.kind,
                              "material": pr.get("material") or b.tags.get("material")})
        cf = M.source_configs(session, src)
        item = {"tab": t["id"], "name": t["name"], "parts": parts}
        if len(cf.get("rows") or []) > 1:
            item["configs"], item["active"] = cf["rows"], cf["active"]
        out.append(item)
    asms = []
    if doc is session.doc:
        me = for_tab or (session.active_assembly() or {}).get("id")
        for t in doc.tabs:
            if t["type"] != "assembly" or t["id"] == me:
                continue
            loop = bool(me) and M.contains(session, t, me)
            asms.append({"tab": t["id"], "name": t["name"], "count": len(t.get("instances", [])), "ok": not loop and bool(t.get("instances")),
                         "why": "contains this assembly" if loop else ("" if t.get("instances") else "empty")})
    return {"doc": doc_path, "name": doc.data.get("name"), "studios": out, "assemblies": asms}


def placed(session, tab: dict, only_visible=True, poses=None) -> list:
    """[(part id, top instance, Leaf, 4x4 world pose)] for every part drawn (sub-assemblies flattened)."""
    out = []
    for inst in tab.get("instances", []):
        if only_visible and inst.get("visible", True) is False:
            continue
        T = M.mat(inst.get("T"))
        for lf in M.leaves(session, inst, (tab.get("id"),)):
            if only_visible and not lf.visible:
                continue
            pid = inst["id"] + (SEP + lf.path if lf.path else "")
            out.append((pid, inst, lf, np.asarray(poses[pid], float) if poses and pid in poses else T @ lf.P))
    return out


def _world_box(session, body, T):
    lo, hi = M.body_info(session, body)["bbox"]
    corners = np.array([[x, y, z] for x in (lo[0], hi[0]) for y in (lo[1], hi[1]) for z in (lo[2], hi[2])])
    w = corners @ T[:3, :3].T + T[:3, 3]
    return w.min(axis=0), w.max(axis=0)


def _part_name(session, inst, lf) -> str:
    top = M.inst_name(session, inst)
    return top if not lf.path else f"{top} / {M.inst_name(session, lf.inst, lf.body)}"


def interference(session, tab: dict, ids=None, min_volume=1e-6, poses=None, involving=None, quick=False) -> dict:
    """Pairs of (visible) parts that overlap, with the common volume in mm^3.

    ids: only these instances.  poses: {part id: 4x4} instead of the stored ones (a drag in progress).
    involving: only pairs with at least one of these part ids.  quick: stop after a dozen candidate pairs."""
    ids = set(ids or [])
    items = [x for x in placed(session, tab, poses=poses) if x[2].body.kind == "solid" and (not ids or x[1]["id"] in ids or x[0] in ids)]
    boxes = [_world_box(session, lf.body, T) for _, _, lf, T in items]
    shapes = {}

    def shape(k):
        if k not in shapes:
            shapes[k] = transform_shape(items[k][2].body.shape, items[k][3])
        return shapes[k]

    pairs, checked = [], 0
    for i in range(len(items)):
        for j in range(i + 1, len(items)):
            if involving is not None and items[i][0] not in involving and items[j][0] not in involving:
                continue
            (alo, ahi), (blo, bhi) = boxes[i], boxes[j]
            if (alo > bhi - 1e-9).any() or (blo > ahi - 1e-9).any():
                continue
            if quick and checked >= 12:
                break
            checked += 1
            v = K.interference(shape(i), shape(j))
            if v > min_volume:
                pairs.append({"a": items[i][1]["id"], "b": items[j][1]["id"], "a_part": items[i][0], "b_part": items[j][0],
                              "a_name": _part_name(session, items[i][1], items[i][2]), "b_name": _part_name(session, items[j][1], items[j][2]),
                              "volume_mm3": v})
    pairs.sort(key=lambda p: -p["volume_mm3"])
    return {"pairs": pairs, "checked": checked, "instances": len(items)}


def _material(session, lf):
    pr = M.source_props(session, lf.inst.get("source") or {})
    return pr.get("material") or lf.body.tags.get("material")


def _props(session, lf) -> dict:
    """Volume, centre of mass and mass (when the part has a material) of a leaf's part, cached per geometry."""
    from ..fea_bridge import material
    mat_name = _material(session, lf)
    cache = M._cache(session).setdefault("mass", {})
    key = (session.body_mesh_key(lf.body), mat_name)
    hit = cache.get(key)
    if hit is None:
        if len(cache) > 2000:
            cache.clear()
        dens = (material(mat_name) or {}).get("density") if mat_name else None
        hit = cache[key] = {**mass_props(lf.body.shape, dens), "material": mat_name}
    return hit


def mass(session, tab: dict, ids=None) -> dict:
    """Volume, mass (where parts have a material) and centre of mass of the assembly as positioned."""
    rows, lo, hi = [], np.full(3, np.inf), np.full(3, -np.inf)
    vol = mass_kg = 0.0
    vc, mc = np.zeros(3), np.zeros(3)
    missing = []
    ids = set(ids or [])
    for pid, inst, lf, T in placed(session, tab):
        if ids and inst["id"] not in ids and pid not in ids:
            continue
        mp = _props(session, lf)
        com = (T @ np.append(mp["com"], 1.0))[:3]
        name = _part_name(session, inst, lf)
        row = {"id": pid, "inst": inst["id"], "name": name, "volume_mm3": mp["volume_mm3"], "com": com.tolist(), "material": mp["material"]}
        vol += mp["volume_mm3"]
        vc += mp["volume_mm3"] * com
        if "mass_kg" in mp:
            row["mass_kg"] = mp["mass_kg"]
            mass_kg += mp["mass_kg"]
            mc += mp["mass_kg"] * com
        else:
            missing.append(name)
        rows.append(row)
        blo, bhi = _world_box(session, lf.body, T)
        lo, hi = np.minimum(lo, blo), np.maximum(hi, bhi)
    if not rows:
        raise DocError("the assembly has no parts")
    out = {"instances": rows, "volume_mm3": vol, "bbox": [lo.tolist(), hi.tolist()], "no_material": missing,
           "centroid": (vc / vol).tolist() if vol else [0, 0, 0]}
    if mass_kg:
        out["mass_kg"] = mass_kg
        out["com"] = (mc / mass_kg).tolist()
        out["complete"] = not missing
    return out


def bom(session, tab: dict, flat=True, csv=False, csv_path=None) -> dict:
    """Bill of materials: one row per different part (and configuration) with its quantity, material and mass.

    flat: sub-assemblies are opened up and their parts counted (default); otherwise a sub-assembly is one row."""
    rows, order = {}, []

    def add(key, name, material, each, config=None, studio=None, kind="part", inst=None):
        r = rows.get(key)
        if r is None:
            r = rows[key] = {"name": name, "quantity": 0, "material": material, "mass_kg": each, "config": config, "studio": studio, "kind": kind, "instances": []}
            order.append(key)
        r["quantity"] += 1
        if inst and inst not in r["instances"]:
            r["instances"].append(inst)

    studios = {t["id"]: t["name"] for t in session.doc.tabs}

    def leaf_row(lf, top):
        src = lf.inst.get("source") or {}
        mp = _props(session, lf)
        cfg = M.config_name(session, src)
        add((src.get("doc"), src.get("tab"), src.get("body"), src.get("config") if cfg else None), M.part_label(session, lf.inst, lf.body),
            mp["material"], mp.get("mass_kg"), cfg, (src.get("doc") or "").rsplit("/", 1)[-1].removesuffix(".anvil") or studios.get(src.get("tab")), inst=top)

    for inst in tab.get("instances", []):
        lvs = M.leaves(session, inst, (tab.get("id"),))
        if M.is_sub(inst) and not flat:
            ms = [_props(session, lf).get("mass_kg") for lf in lvs]
            add(("asm", inst["source"]["asm"]), M.part_label(session, inst, None), None, None if (not ms or any(m is None for m in ms)) else float(sum(ms)),
                studio="assembly", kind="assembly", inst=inst["id"])
            continue
        for lf in lvs:
            leaf_row(lf, inst["id"])
    out_rows = []
    for n, key in enumerate(order, 1):
        r = rows[key]
        r["item"] = n
        r["total_kg"] = None if r["mass_kg"] is None else r["mass_kg"] * r["quantity"]
        out_rows.append(r)
    total = [r["total_kg"] for r in out_rows]
    out = {"rows": out_rows, "parts": sum(r["quantity"] for r in out_rows), "flat": bool(flat),
           "mass_kg": None if (not total or any(t is None for t in total)) else float(sum(total)),
           "mass_known_kg": float(sum(t for t in total if t is not None))}
    if csv:
        buf = io.StringIO()
        w = _csv.writer(buf, lineterminator="\n")
        w.writerow(["Item", "Name", "Configuration", "Quantity", "Material", "Mass (kg)", "Total mass (kg)"])
        for r in out_rows:
            w.writerow([r["item"], r["name"], r["config"] or "", r["quantity"], r["material"] or "",
                        "" if r["mass_kg"] is None else f"{r['mass_kg']:.6g}", "" if r["total_kg"] is None else f"{r['total_kg']:.6g}"])
        out["csv"] = buf.getvalue()
        if csv_path is not False:
            path = csv_path
            if not path:
                out_dir = os.path.join(os.path.dirname(session.doc.path) if session.doc.path else DOCS_DIR, "exports")
                os.makedirs(out_dir, exist_ok=True)
                name = f"{session.doc.data.get('name', 'model')} - {tab.get('name', 'Assembly')} BOM"
                path = os.path.join(out_dir, "".join(c if c.isalnum() or c in " -_." else "_" for c in name) + ".csv")
            path = os.path.expanduser(path)
            with open(path, "w", encoding="utf-8", newline="") as f:
                f.write(out["csv"])
            out["path"] = path
    return out


def measure(session, tab: dict, items: list) -> dict:
    """Sizes of one face / edge / vertex / part, distance and angle between two, in assembly (world) coordinates.
    items: [{"body": part id, "kind": "face" | "edge" | "vertex" | "body", "index"}].  The answer has the form of
    POST /api/measure (server.measure_refs)."""
    from ..server import measure_refs
    refs = []
    for it in items:
        inst, lf = M.find_leaf(session, tab, str(it.get("body") or it.get("inst")))
        T = M.mat(inst.get("T")) @ lf.P
        kind = it.get("kind", "body")
        body = lf.body
        if kind == "body":
            refs.append(SimpleNamespace(kind="body", body=SimpleNamespace(shape=transform_shape(body.shape, T), id=body.id)))
            continue
        subs = {"face": body.faces, "edge": body.edges, "vertex": body.vertices}.get(kind)
        if subs is None:
            raise DocError(f"cannot measure a '{kind}'")
        subs = subs()
        i = int(it.get("index", 0))
        if not 0 <= i < len(subs):
            raise DocError(f"the part has no {kind} {i}")
        shp = transform_shape(subs[i], T)
        if kind == "face":
            from OCP.TopoDS import TopoDS
            f = TopoDS.Face(shp)
            refs.append(SimpleNamespace(kind="face", face=f, info=face_info(f), body=body))
        elif kind == "edge":
            from OCP.TopoDS import TopoDS
            e = TopoDS.Edge(shp)
            refs.append(SimpleNamespace(kind="edge", edge=e, info=edge_info(e), body=body))
        else:
            from OCP.TopoDS import TopoDS
            v = TopoDS.Vertex(shp)
            refs.append(SimpleNamespace(kind="vertex", vertex=v, point=np.array(vertex_point(v)), body=body))
    out = measure_refs(refs)
    return _plain(out)


def _plain(x):
    if isinstance(x, dict):
        return {k: _plain(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [_plain(v) for v in x]
    if isinstance(x, np.ndarray):
        return x.tolist()
    if isinstance(x, np.generic):
        return x.item()
    return x


def export(session, tab: dict, fmt: str, path: str | None = None, ids=None) -> str:
    """The assembly as one STEP / STL / BREP file, every part moved into its place (BOM: format csv)."""
    import build123d as bd
    fmt = fmt.lower().lstrip(".")
    if fmt == "csv":
        return bom(session, tab, csv=True, csv_path=path)["path"]
    items = [x for x in placed(session, tab) if not ids or x[1]["id"] in ids]
    if not items:
        raise DocError("nothing to export")
    name = f"{session.doc.data.get('name', 'model')} - {tab.get('name', 'Assembly')}"
    if not path:
        out_dir = os.path.join(os.path.dirname(session.doc.path) if session.doc.path else DOCS_DIR, "exports")
        os.makedirs(out_dir, exist_ok=True)
        safe = "".join(c if c.isalnum() or c in " -_." else "_" for c in name)
        path = os.path.join(out_dir, f"{safe}.{'step' if fmt == 'stp' else fmt}")
    path = os.path.expanduser(path)
    shapes = []
    for pid, inst, lf, T in items:
        sh = transform_shape(lf.body.shape, T)
        s = bd.Solid(sh) if lf.body.kind == "solid" else bd.Shape(sh)
        s.label = _part_name(session, inst, lf)
        shapes.append(s)
    if fmt in ("step", "stp"):
        bd.export_step(bd.Compound(children=shapes, label=name), path)
    elif fmt == "stl":
        bd.export_stl(bd.Compound(shapes) if len(shapes) > 1 else shapes[0], path, tolerance=0.01, angular_tolerance=0.1)
    elif fmt in ("brep", "brp"):
        from .. import topo
        topo.write_brep(K.compound([s.wrapped for s in shapes]), path)
    else:
        raise DocError(f"unknown export format '{fmt}' (step, stl, brep, csv)")
    return path


# --------------------------------------------------------------------------- text for Claude
def _n(x, nd=3) -> str:
    s = f"{float(x):.{nd}f}".rstrip("0").rstrip(".")
    return "0" if s in ("-0", "") else s


def _v(v, nd=3) -> str:
    return "(" + ", ".join(_n(c, nd) for c in v) + ")"


def _pose_text(T) -> str:
    from scipy.spatial.transform import Rotation
    s = f"at {_v(T[:3, 3], 2)}"
    rv = Rotation.from_matrix(T[:3, :3]).as_rotvec()
    ang = float(np.linalg.norm(rv))
    if ang > 1e-6:
        s += f", turned {_n(math.degrees(ang), 2)}° about {_v(rv / ang, 3)}"
    return s


def _conn_text(session, tab, c) -> str:
    if not isinstance(c, dict):
        return "?"
    if c.get("ref"):
        return f"connector {c['ref']}"
    if c.get("inst") is None:
        return c.get("plane") or "origin"
    who = c["inst"] + (SEP + c["leaf"] if c.get("leaf") else "")
    f = c.get("face") or {}
    what = {"centroid": f"{f.get('sig', {}).get('type', 'face')} face", "edge": "edge", "vertex": "vertex", "mid": "mid-plane", "frame": "point"}.get(c.get("at"), "point")
    return f"{who} {what}"


def describe(session, tab: dict, detail="normal", max_rows=0) -> str:
    """The assembly as text: instances with positions, mates with status and free values, degrees of freedom."""
    summary = M.solve_tab(session, tab)
    insts, mates = tab.get("instances", []), tab.get("mates", [])
    bad = [m for m in mates if summary["mates"].get(m["id"], {}).get("status") == "error"]
    head = (f"Assembly \"{tab.get('name')}\" ({tab.get('id')}): {len(insts)} instance{'s' if len(insts) != 1 else ''}, "
            f"{len(mates)} mate feature{'s' if len(mates) != 1 else ''}, {summary['dof']} degrees of freedom"
            + (f", {len(bad)} mate(s) with a PROBLEM" if bad else ""))
    out = [head]
    rows = []
    for inst in insts:
        si = summary["instances"].get(inst["id"], {})
        src = inst.get("source") or {}
        lvs = M.leaves(session, inst, (tab.get("id"),))
        what = f"assembly {src.get('asm')}" + (" (flexible)" if inst.get("flexible") else "") if M.is_sub(inst) else f"part {src.get('body')} of {src.get('tab')}"
        cn = None if M.is_sub(inst) else M.config_name(session, src)
        s = f"  {inst['id']} \"{M.inst_name(session, inst, lvs[0].body if lvs and not M.is_sub(inst) else None)}\" {what}"
        if cn:
            s += f" [configuration {cn}]"
        if si.get("missing"):
            s += f" — MISSING: {si.get('message')}"
            rows.append(s)
            continue
        T = M.mat(inst.get("T"))
        s += " — " + ("fixed" if inst.get("fixed") else f"{si.get('dof', 0)} DOF") + " — " + _pose_text(T)
        if detail != "brief" and lvs:
            lo, hi = np.full(3, np.inf), np.full(3, -np.inf)
            for lf in lvs:
                a, b = _world_box(session, lf.body, T @ lf.P)
                lo, hi = np.minimum(lo, a), np.maximum(hi, b)
            s += f" — x[{_n(lo[0], 2)}..{_n(hi[0], 2)}] y[{_n(lo[1], 2)}..{_n(hi[1], 2)}] z[{_n(lo[2], 2)}..{_n(hi[2], 2)}]"
        if inst.get("visible") is False:
            s += " — hidden"
        if inst.get("pattern"):
            s += f" — copy of {inst.get('seed')} by {inst['pattern']}"
        rows.append(s)
    if rows:
        out.append("Instances:")
        out.extend(_cut(rows, max_rows))
    rows = []
    for m in mates:
        sm = summary["mates"].get(m["id"], {})
        t = m["type"]
        s = f"  {m['id']} {t} \"{m.get('name')}\""
        if t == "group":
            s += ": " + ", ".join(m.get("instances", []))
        elif t in M.RELATIONS:
            key = {"gear": "ratio", "linear": "ratio", "rack_pinion": "travel", "screw": "pitch"}[t]
            s += f": {' & '.join(m.get('mates', []))}, {key} {m.get(key)}" + (" reversed" if m.get("reverse") else "")
        elif t in M.PATTERNS:
            n = len([i for i in insts if i.get("pattern") == m["id"]])
            s += f": {', '.join(m.get('seeds', []))} × {m.get('count')}" + (f" × {m.get('count2')}" if m.get("dir2") else "") + f" ({n} copies)"
        else:
            s += f": {_conn_text(session, tab, m.get('a'))} → {_conn_text(session, tab, m.get('b'))}"
            vals = sm.get("values") or {}
            if vals:
                s += ", " + ", ".join(f"{k} {_n(v, 3)}{'°' if k == 'rz' else ' mm'}" for k, v in vals.items())
            if m.get("flip"):
                s += ", flipped"
            if m.get("offset"):
                s += f", offset {m['offset']}"
            if m.get("limits"):
                s += f", limits {m['limits']}"
        st = sm.get("status", "ok")
        s += " — " + (st.upper() + (f": {sm.get('message')}" if sm.get("message") else "") if st in ("error", "warn") else st)
        rows.append(s)
    if rows:
        out.append("Mate features:")
        out.extend(_cut(rows, max_rows))
    if tab.get("connectors"):
        out.append("Mate connectors: " + ", ".join(f"{c['id']} \"{c.get('name')}\" on {(c.get('conn') or {}).get('inst') or 'origin'}" for c in tab["connectors"]))
    if tab.get("positions"):
        out.append("Named positions: " + ", ".join(f"{p['id']} \"{p.get('name')}\"" for p in tab["positions"]))
    return "\n".join(out)


def _cut(rows: list, max_rows: int) -> list:
    if not max_rows or len(rows) <= max_rows:
        return rows
    head = max(2, max_rows // 4)
    return rows[:head] + [f"  … {len(rows) - max_rows} more …"] + rows[-(max_rows - head):]


def claude_summary(session) -> str:
    """Which tab is open and, in an assembly, what is in it: sent with every message of the Claude panel."""
    d = session.doc
    t = d.active_tab()
    kinds = {"partstudio": "Part Studio", "assembly": "Assembly", "drawing": "Drawing"}
    lines = [f"Open tab: {kinds.get(t['type'], t['type'])} \"{t['name']}\" ({t['id']})."]
    if len(d.tabs) > 1:
        lines[0] += " Tabs: " + ", ".join(f"{x['id']} \"{x['name']}\"" + (" (features above)" if x["id"] == d.data.get("studio") and len([y for y in d.tabs if y["type"] == "partstudio"]) > 1 else "")
                                           for x in d.tabs) + "."
    if t["type"] == "assembly":
        try:
            lines.append(describe(session, t, detail="brief", max_rows=24))
        except Exception as e:  # noqa: BLE001
            lines.append(f"(the assembly could not be described: {e})")
    return "\n".join(lines)


def find(session, tab: dict, inst_id: str, kind: str, q: dict, limit=12) -> dict:
    """Faces / edges of an instance's part matching a query (filters of engine.run_query, in the part's own
    coordinates), described in assembly coordinates."""
    from .. import engine as E
    if kind not in ("face", "edge"):
        raise DocError("kind is face or edge")
    inst, lf = M.find_leaf(session, tab, inst_id)
    T = M.mat(inst.get("T")) @ lf.P
    body, st = lf.body, lf.state
    try:
        found = [r for r in E.run_query(st, {**q, "t": "q", "kind": kind, "body": body.id}) if r.body.id == body.id]
    except Exception as e:  # noqa: BLE001
        raise DocError(f"{kind} query: {e}") from e
    items = body.faces() if kind == "face" else body.edges()
    ef = body.edge_faces() if kind == "edge" else None
    pt = lambda p: (T @ np.append(np.asarray(p, float), 1.0))[:3].tolist()      # noqa: E731
    dr = lambda d: (T[:3, :3] @ np.asarray(d, float)).tolist()                  # noqa: E731
    out = []
    for r in found[:limit]:
        target = getattr(r, kind)
        idx = next((i for i, x in enumerate(items) if x.IsSame(target)), -1)
        if kind == "face":
            m = E.face_meta(body, target)
            row = {"index": idx, "type": m["type"], "area": m["area"], "c": pt(m["c"])}
            if m.get("n") is not None:
                row["n"] = dr(m["n"])
            if m.get("axis"):
                row["axis"] = dr(m["axis"]["dir"] if isinstance(m["axis"], dict) else m["axis"])
        else:
            m = E.edge_meta(body, target, ef)
            row = {"index": idx, "type": m["type"], "len": m["len"], "c": pt(m.get("center") or m["c"])}
        if m.get("r") is not None:
            row["r"] = m["r"]
        out.append(row)
    return {"inst": inst_id, "kind": kind, "count": len(found), "results": out}
