"""Study worker: runs one FEA job in its own process so the app stays responsive and a run can be cancelled.

    python -m anvil.fea.worker <jobdir>

jobdir holds job.json + body_<i>.brep.  The worker appends progress lines to progress.jsonl and writes
summary.json + result.npz (or error.json).
"""
from __future__ import annotations

import json
import os
import sys
import time
import traceback

import numpy as np


def _compact(nodes, tris, fields: dict):
    """Keep only the nodes used by the display triangles."""
    tris = np.asarray(tris, np.int64)
    used = np.unique(tris)
    remap = np.full(int(nodes.shape[0]), -1, np.int64)
    remap[used] = np.arange(len(used))
    out = {"nodes": np.asarray(nodes)[used].astype(np.float32), "tris": remap[tris].astype(np.uint32)}
    for k, v in fields.items():
        v = np.asarray(v)
        if v.ndim >= 1 and v.shape[0] == nodes.shape[0]:
            out[k] = v[used].astype(np.float32)
        elif v.ndim >= 2 and v.shape[1] == nodes.shape[0]:
            out[k] = v[:, used].astype(np.float32)
        else:
            out[k] = v
    return out, used


def _tri_bodies(mesh, n_tris):
    """Body index of every display triangle (each boundary face is split into 4 for tet10, 1 for tet4)."""
    per = 4 if mesh.order == 2 else 1
    return np.repeat(mesh.bface_ref[:, 0], per).astype(np.uint16)[:n_tris]


def _tri_faces(mesh, n_tris):
    """A key (body, CAD face) per display triangle, so the plot can draw the CAD edges on the deformed shape."""
    per = 4 if mesh.order == 2 else 1
    key = mesh.bface_ref[:, 0].astype(np.int64) * 100000 + mesh.bface_ref[:, 1]
    return np.repeat(key, per).astype(np.uint32)[:n_tris]


def run(jobdir: str):
    job = json.load(open(os.path.join(jobdir, "job.json"), encoding="utf-8"))
    prog_path = os.path.join(jobdir, "progress.jsonl")
    t0 = time.time()

    def progress(frac, msg=""):
        with open(prog_path, "a", encoding="utf-8") as f:
            f.write(json.dumps({"p": float(frac), "msg": str(msg), "t": round(time.time() - t0, 2)}) + "\n")

    from anvil import topo
    shapes = [topo.read_brep(os.path.join(jobdir, p)) for p in job["shapes"]]
    kind = job["type"]
    summary = {"type": kind, "bodies": job.get("body_ids", [])}
    arrays = {}

    if kind in ("static", "modal", "thermal"):
        from anvil.fea.mesh import mesh_bodies
        from anvil.fea import structural as S
        progress(0.02, "Meshing")
        m = job.get("mesh", {})
        mesh = mesh_bodies(shapes, size=m.get("size"), order=int(m.get("order", 2)), bonded=True,
                           progress=lambda f, s: progress(0.02 + 0.33 * f, s or "Meshing"), refine=m.get("refine") or None,
                           **({"target_tets": int(m["target_tets"])} if m.get("target_tets") else {}))
        summary["mesh"] = {"tets": mesh.n_tets, "nodes": mesh.n_nodes, "size": round(float(mesh.size), 4), "order": mesh.order,
                           "warnings": mesh.info.get("warnings", []), "time_s": mesh.info.get("mesh_time_s")}
        sub = lambda f, s: progress(0.36 + 0.6 * f, s or "Solving")  # noqa: E731
        if kind == "static":
            res = S.solve_static(mesh, job["materials"], job["fixtures"], job["loads"], progress=sub)
            tris = res["surf_tris"]
            arrays, used = _compact(mesh.nodes, tris, {"u": res["u"], "von_mises": res["von_mises"], "fos": res["fos"]})
            arrays["tri_body"] = _tri_bodies(mesh, len(tris))
            arrays["tri_face"] = _tri_faces(mesh, len(tris))
            umag = np.linalg.norm(res["u"], axis=1)
            summary.update(
                max_disp=float(res["max_disp"]), max_von_mises=float(res["max_von_mises"]), min_fos=_num(res["min_fos"]),
                max_disp_at=mesh.nodes[int(res.get("max_disp_node", int(np.argmax(umag))))].tolist(),
                max_von_mises_at=mesh.nodes[int(res.get("max_von_mises_node", int(np.argmax(res["von_mises"]))))].tolist(),
                reactions=[[float(x) for x in r] for r in res["reactions"]],
                applied_total=[float(x) for x in res.get("applied_total", [0, 0, 0])],
                body_max_von_mises=[_num(x) for x in res.get("body_max_von_mises", [])],
                body_min_fos=[_num(x) for x in res.get("body_min_fos", [])],
                strain_energy=_num(res.get("strain_energy")), dofs=int(res["dofs"]), timings=_clean(res.get("timings", {})),
                warnings=list(res.get("warnings", [])))
        elif kind == "modal":
            res = S.solve_modal(mesh, job["materials"], job["fixtures"], n_modes=int(job.get("n_modes", 6)), progress=sub)
            tris = res["surf_tris"]
            modes = np.stack([np.asarray(mm) for mm in res["modes"]]) if len(res["modes"]) else np.zeros((0, mesh.n_nodes, 3))
            arrays, used = _compact(mesh.nodes, tris, {"modes": modes})
            arrays["tri_body"] = _tri_bodies(mesh, len(tris))
            arrays["tri_face"] = _tri_faces(mesh, len(tris))
            summary.update(freqs_hz=[float(f) for f in res["freqs_hz"]], mass_kg=_num(res.get("mass_kg")),
                           eff_mass_frac=np.asarray(res.get("eff_mass_frac", [])).tolist(), n_rigid_modes=int(res.get("n_rigid_modes", 0)),
                           rigid_modes=list(res.get("rigid_modes", [])), dofs=int(res["dofs"]), timings=_clean(res.get("timings", {})),
                           warnings=list(res.get("warnings", [])))
        else:
            res = S.solve_thermal(mesh, job["materials"], job["thermal_bcs"], progress=sub)
            tris = res["surf_tris"]
            arrays, used = _compact(mesh.nodes, tris, {"T": res["T"], "flux": res["flux"]})
            arrays["tri_body"] = _tri_bodies(mesh, len(tris))
            arrays["tri_face"] = _tri_faces(mesh, len(tris))
            summary.update(max_T=float(res["max_T"]), min_T=float(res["min_T"]), heat_flow=[_num(x) for x in res.get("heat_flow", [])],
                           dofs=int(res["dofs"]), timings=_clean(res.get("timings", {})))
    elif kind == "magnetic":
        progress(0.02, "Meshing")
        if job.get("dim") == "2d":
            from anvil.fea.magnetic2d import solve_magnetostatic_2d
            res = solve_magnetostatic_2d(job["regions"], problem=job.get("problem", "planar"), depth=job.get("depth", 1.0),
                                         force_groups=job["force_groups"], mesh_size=job.get("mesh_size"),
                                         progress=lambda f, s: progress(0.02 + 0.96 * f, s or "Solving"))
            mesh2 = res["mesh"]
            pl = job["plane"]
            O, PX, PY = np.array(pl["origin"]), np.array(pl["x"]), np.array(pl["y"])
            n2 = np.asarray(mesh2["nodes"], float)
            tris2 = np.asarray(mesh2["tris"])[:, :3].astype(np.int64)
            reg = np.asarray(mesh2["region"]).astype(np.int64)
            # the air mesh reaches far out: show a window around the parts only
            pts = np.array([p for r in job["regions"] for p in r["outer"]])
            lo, hi = pts.min(0), pts.max(0)
            pad = max(15.0, 1.6 * float(np.min(hi - lo)))
            cen = n2[tris2].mean(1)
            keep = np.all((cen >= lo - pad) & (cen <= hi + pad), axis=1)
            tris2, reg = tris2[keep], reg[keep]
            nodes3 = O + n2[:, :1] * PX + n2[:, 1:2] * PY
            Bn = np.asarray(res["Bmag_nodal"], float)[: len(n2)]
            arrays, used = _compact(nodes3, tris2, {"B": Bn, "A": np.asarray(res["A"], float)[: len(n2)]})
            rb = np.array(job["region_body"] + [-1])          # region -1 (air) -> body -1
            arrays["tri_body"] = rb[reg].astype(np.int16)
            arrays["tri_face"] = (reg + 1).astype(np.uint32)   # outlines between regions
            lines = [np.asarray(l, float) for l in (res.get("flux_lines") or []) if len(l) >= 2]
            if lines:
                segs = []
                for l in lines:
                    inside = np.all((l >= lo - pad) & (l <= hi + pad), axis=1)
                    w = O + l[:, :1] * PX + l[:, 1:2] * PY
                    for k in range(len(l) - 1):
                        if inside[k] and inside[k + 1]:
                            segs.append(w[k]); segs.append(w[k + 1])
                if segs:
                    arrays["flux_lines"] = np.array(segs, np.float32)
            forces3 = [(f[0] * PX + f[1] * PY).tolist() for f in res["forces"]]
            summary.update(forces=forces3, energy=_num(res.get("energy")), dim="2d", depth=float(job.get("depth", 1.0)),
                           problem=job.get("problem", "planar"), newton_iters=res.get("newton_iters"), timings=_clean(res.get("timings", {})),
                           max_B=float(np.max(arrays["B"])) if len(arrays["B"]) else 0.0, warnings=list(res.get("warnings", [])),
                           force_groups=job.get("force_groups_bodies", []))
        else:
            from anvil.fea.magnetic3d import solve_magnetostatic_3d
            kw = {}
            for k in ("padding", "mesh_size", "order"):
                if job.get(k) is not None:
                    kw[k] = job[k]
            res = solve_magnetostatic_3d(shapes, job["mag_materials"], job["force_groups"],
                                         progress=lambda f, s: progress(0.02 + 0.96 * f, s or "Solving"), **kw)
            surf = res["surface"]
            arrays = {"nodes": np.asarray(surf["nodes"], np.float32), "tris": np.asarray(surf["tris"]).astype(np.uint32),
                      "B": np.asarray(surf["B"], np.float32), "tri_body": np.asarray(surf["body"]).astype(np.int16)}
            if "Bvec" in surf:
                arrays["Bvec"] = np.asarray(surf["Bvec"], np.float32)
            summary.update(forces=[[float(x) for x in f] for f in res["forces"]],
                           torques=[[float(x) for x in f] for f in res.get("torques", [])], energy=_num(res.get("energy")), dim="3d",
                           dofs=int(res.get("dofs", 0)), newton_iters=res.get("newton_iters"), timings=_clean(res.get("timings", {})),
                           max_B=float(np.max(arrays["B"])) if len(arrays["B"]) else 0.0, warnings=list(res.get("warnings", [])),
                           force_groups=job["force_groups"], info=_clean(res.get("info", {})),
                           body_stats=[_clean(b) for b in (res.get("body_stats") or [])], converged=bool(res.get("converged", True)))
    else:
        raise ValueError(f"unknown study type '{kind}'")

    summary["seconds"] = round(time.time() - t0, 2)
    np.savez(os.path.join(jobdir, "result.npz"), **arrays)
    with open(os.path.join(jobdir, "summary.json"), "w", encoding="utf-8") as f:
        json.dump(summary, f, default=_default)
    progress(1.0, "Done")


def _num(x):
    if x is None:
        return None
    x = float(x)
    return x if np.isfinite(x) else None


def _clean(d):
    out = {}
    for k, v in (d or {}).items():
        if isinstance(v, (int, float, np.floating, np.integer)):
            out[k] = round(float(v), 4)
        elif isinstance(v, (str, bool)) or v is None:
            out[k] = v
        elif isinstance(v, (list, tuple)) and len(v) < 20:
            out[k] = [float(x) if isinstance(x, (int, float, np.floating, np.integer)) else str(x) for x in v]
    return out


def _default(o):
    if isinstance(o, np.ndarray):
        return o.tolist()
    if isinstance(o, (np.floating, np.integer)):
        return o.item()
    return str(o)


if __name__ == "__main__":
    jd = sys.argv[1]
    try:
        run(jd)
    except Exception as e:  # noqa: BLE001
        msg = str(e) or type(e).__name__
        free = getattr(e, "free_modes", None)
        with open(os.path.join(jd, "error.json"), "w", encoding="utf-8") as f:
            json.dump({"error": msg, "kind": type(e).__name__, "free_modes": free, "traceback": traceback.format_exc(limit=8)}, f)
        sys.exit(1)
