"""Volume meshing for the structural / thermal solvers (gmsh, quadratic tets).

`mesh_bodies(shapes, size=None, order=2, bonded=True)` imports OCP solids into gmsh through a temporary
.brep, optionally fragments touching bodies (bonded contact -> conformal mesh), meshes with tets and maps
every boundary triangle back to the Anvil face it lies on, `(body, face index)` with face indices from
`anvil.topo.faces(shape)`.  The mapping is purely geometric (sample points on each gmsh surface are matched
against the OCP faces of the owning body), so it survives the renumbering done by gmsh and by fragmenting
(one CAD face split into several gmsh surfaces maps every piece to its parent face).

Node ordering (Anvil convention, used by structural.py):
  tet10: corners 0-3, then edges (0,1) (1,2) (2,0) (0,3) (1,3) (2,3)
  tri6:  corners 0-2, then edges (0,1) (1,2) (2,0); boundary triangles are oriented with the normal
         pointing OUT of the material.
"""
from __future__ import annotations

import os
import shutil
import tempfile
import time
from contextlib import contextmanager
from dataclasses import dataclass, field

import numpy as np

from anvil import topo

# Anvil local node orders, expressed in reference (xi, eta, zeta) coordinates.
_TET10_REF = np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0], [0, 0, 1],
                       [.5, 0, 0], [.5, .5, 0], [0, .5, 0], [0, 0, .5], [.5, 0, .5], [0, .5, .5]])
_TRI6_REF = np.array([[0, 0], [1, 0], [0, 1], [.5, 0], [.5, .5], [0, .5]])


@dataclass
class VolumeMesh:
    nodes: np.ndarray          # (N,3) float64, mm
    tets: np.ndarray           # (M,10) or (M,4) int64 (Anvil node order, see module doc)
    tet_body: np.ndarray       # (M,) int  body index of every tet
    bfaces: np.ndarray         # (K,6) or (K,3) int64 outward-oriented boundary triangles
    bface_ref: np.ndarray      # (K,2) int  (body, Anvil face index) of every boundary triangle
    order: int = 2
    bface_normals: np.ndarray | None = None   # (K,6|3,3) exact outward CAD unit normal at each bface node
    n_bodies: int = 1
    size: float = 0.0          # global target element size used (mm)
    info: dict = field(default_factory=dict)   # stats: n_tets, n_nodes, timings, warnings

    @property
    def n_nodes(self) -> int:
        return int(self.nodes.shape[0])

    @property
    def n_tets(self) -> int:
        return int(self.tets.shape[0])

    def face_bfaces(self, faces) -> np.ndarray:
        """Indices into bfaces for a list of [body, face] refs (empty array if none)."""
        if faces is None or len(faces) == 0:
            return np.zeros(0, dtype=np.int64)
        refs = np.asarray(faces, dtype=np.int64).reshape(-1, 2)
        key = self.bface_ref[:, 0].astype(np.int64) * 1_000_000 + self.bface_ref[:, 1]
        want = refs[:, 0] * 1_000_000 + refs[:, 1]
        return np.nonzero(np.isin(key, want))[0]

    def surface_triangles(self) -> np.ndarray:
        """Linear display triangles (T,3) into nodes: each tri6 is split into 4 (smooth colouring)."""
        return linear_display_tris(self.bfaces)


def linear_display_tris(bfaces: np.ndarray) -> np.ndarray:
    bf = np.asarray(bfaces)
    if bf.shape[1] == 3:
        return bf.astype(np.int64)
    sub = np.array([[0, 3, 5], [3, 1, 4], [5, 4, 2], [3, 4, 5]])
    return bf[:, sub].reshape(-1, 3).astype(np.int64)


# ----------------------------------------------------------------------------------------- gmsh session
@contextmanager
def _gmsh_session():
    import gmsh
    was_init = gmsh.isInitialized()
    if not was_init:
        gmsh.initialize(readConfigFiles=False, interruptible=False)
    gmsh.option.setNumber("General.Terminal", 0)
    gmsh.option.setNumber("General.Verbosity", 1)
    name = f"anvil_fea_{os.getpid()}_{time.monotonic_ns()}"
    gmsh.model.add(name)
    try:
        yield gmsh
    finally:
        try:
            gmsh.model.setCurrent(name)
            gmsh.model.remove()
        except Exception:
            pass
        if not was_init:
            gmsh.finalize()


# ---------------------------------------------------------------------------------------- OCP helpers
def _shape_props(shape):
    from OCP.GProp import GProp_GProps
    from OCP.BRepGProp import BRepGProp
    from OCP.Bnd import Bnd_Box
    from OCP.BRepBndLib import BRepBndLib
    pv = GProp_GProps()
    BRepGProp.VolumeProperties_s(shape, pv)
    ps = GProp_GProps()
    BRepGProp.SurfaceProperties_s(shape, ps)
    box = Bnd_Box()
    BRepBndLib.Add_s(shape, box, False)
    return abs(pv.Mass()), ps.Mass(), _box6(box)


def _box6(box):
    a, b = box.CornerMin(), box.CornerMax()
    return np.array([a.X(), a.Y(), a.Z(), b.X(), b.Y(), b.Z()], dtype=float)


class _FaceIndex:
    """Bounding boxes + exact point distance for the Anvil faces of one body."""

    def __init__(self, shape, tol):
        from OCP.Bnd import Bnd_Box
        from OCP.BRepBndLib import BRepBndLib
        self.faces = topo.faces(shape)
        bb = np.zeros((len(self.faces), 6))
        for i, f in enumerate(self.faces):
            box = Bnd_Box()
            BRepBndLib.Add_s(f, box, False)
            bb[i] = _box6(box)
        self.lo = bb[:, :3] - tol
        self.hi = bb[:, 3:] + tol

    def candidates(self, pts):
        inside = np.all((pts[:, None, :] >= self.lo[None]) & (pts[:, None, :] <= self.hi[None]), axis=2)
        return np.nonzero(inside.all(axis=0))[0], np.nonzero(inside.any(axis=0))[0]

    def distance(self, fi, pts):
        from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeVertex
        from OCP.BRepExtrema import BRepExtrema_DistShapeShape
        from OCP.gp import gp_Pnt
        d = 0.0
        for p in pts:
            v = BRepBuilderAPI_MakeVertex(gp_Pnt(*map(float, p))).Vertex()
            ext = BRepExtrema_DistShapeShape(v, self.faces[fi])
            if not ext.IsDone():
                return np.inf
            d = max(d, ext.Value())
        return d

    def best(self, pts):
        allc, anyc = self.candidates(pts)
        cand = allc if len(allc) else anyc
        if len(cand) == 1:
            return int(cand[0]), 0.0
        if len(cand) == 0:
            cand = np.arange(len(self.faces))
        dists = [self.distance(c, pts) for c in cand]
        k = int(np.argmin(dists))
        return int(cand[k]), float(dists[k])


def _surface_samples(gmsh, s, n=7):
    """A few points strictly inside gmsh surface s (parametric grid + isInside), else its centre of mass."""
    try:
        lo, hi = gmsh.model.getParametrizationBounds(2, s)
        us = lo[0] + (hi[0] - lo[0]) * (np.arange(n) + 0.5) / n
        vs = lo[1] + (hi[1] - lo[1]) * (np.arange(n) + 0.5) / n
        uv = np.array([(u, v) for u in us for v in vs])
        ctr = np.array([(lo[0] + hi[0]) / 2, (lo[1] + hi[1]) / 2])
        span = np.maximum(np.asarray(hi) - np.asarray(lo), 1e-300)
        order = np.argsort(np.sum(((uv - ctr) / span) ** 2, axis=1))
        good = []
        for k in order:
            if gmsh.model.isInside(2, s, list(uv[k]), True) > 0:
                good.append(uv[k])
                if len(good) >= 3:
                    break
        if good:
            xyz = np.asarray(gmsh.model.getValue(2, s, np.ravel(good).tolist())).reshape(-1, 3)
            return xyz
    except Exception:
        pass
    return np.asarray(gmsh.model.occ.getCenterOfMass(2, s), dtype=float).reshape(1, 3)


# ------------------------------------------------------------------------------------------- sizing
def auto_size(shapes, order=2, target_tets=50000, max_tets=150000):
    """Global element size (mm) aiming at ~target_tets quadratic tets, refined for thin walls."""
    vol, area, lo, hi = 0.0, 0.0, np.full(3, np.inf), np.full(3, -np.inf)
    for sh in shapes:
        v, a, bb = _shape_props(sh)
        vol += v
        area += a
        lo = np.minimum(lo, bb[:3])
        hi = np.maximum(hi, bb[3:])
    diag = float(np.linalg.norm(hi - lo))
    if vol <= 0:
        return diag / 20.0
    # empirical (HXT, measured on boxes/brackets): tets of target size h have a mean volume of ~0.2 h^3
    c = 0.2
    h_vol = (vol / (target_tets * c)) ** (1.0 / 3.0)
    h_min_allowed = (vol / (max_tets * c)) ** (1.0 / 3.0)
    t_est = 2.0 * vol / max(area, 1e-30)          # ~ wall thickness of plate-like parts
    h = min(h_vol, 1.0 * t_est, diag / 10.0)
    h = max(h, h_min_allowed)
    if order == 1:
        h *= 0.6
    return float(h)


# ------------------------------------------------------------------------------------------- meshing
def mesh_bodies(shapes, size: float | None = None, order: int = 2, bonded: bool = True,
                progress=None, refine: list | None = None, curvature_elems: int = 12,
                target_tets: int = 50000, max_tets: int = 2_000_000) -> VolumeMesh:
    """Tet-mesh a list of OCP solids.

    shapes: list of TopoDS_Shape (one per body).  size: global max element size in mm (None = auto).
    order: 2 (tet10, default) or 1 (tet4).  bonded: fragment touching bodies so they share nodes (glued).
    refine (optional extra): [{"faces": [[b, f], ...], "size": mm}, ...] local size on faces, graded out.
    curvature_elems: elements per 2*pi of curvature (holes/fillets get refined), 0 disables.
    target_tets: auto-size goal; if curvature refinement pushes the count above 1.6x this, the mesh is
    redone coarser (auto mode only; an explicit size is always honoured).
    """
    t0 = time.perf_counter()
    rep = progress or (lambda f, m: None)
    if order not in (1, 2):
        raise ValueError("order must be 1 or 2")
    shapes = [getattr(sh, "wrapped", sh) for sh in shapes]      # accept build123d objects too
    if not shapes:
        raise ValueError("mesh_bodies: no shapes")
    nb = len(shapes)
    vol_tot, lo, hi = 0.0, np.full(3, np.inf), np.full(3, -np.inf)
    for sh in shapes:
        v, a, bb = _shape_props(sh)
        vol_tot += v
        lo = np.minimum(lo, bb[:3])
        hi = np.maximum(hi, bb[3:])
    diag = float(np.linalg.norm(hi - lo))
    h = float(size) if size else auto_size(shapes, order, target_tets=target_tets, max_tets=3 * target_tets)
    est = vol_tot / (0.2 * h ** 3)
    if est > max_tets:
        raise ValueError(f"element size {h:.3g} mm would give ~{est:.0f} tets (> max_tets={max_tets}); "
                         "use a larger size")
    tol = 1e-4 * diag + 1e-7
    faceidx = [_FaceIndex(sh, 5 * tol) for sh in shapes]
    warnings = []

    tmpdir = tempfile.mkdtemp(prefix="anvil_mesh_")
    try:
        with _gmsh_session() as gmsh:
            ncpu = os.cpu_count() or 1
            gmsh.option.setNumber("General.NumThreads", ncpu)
            gmsh.option.setNumber("Mesh.MaxNumThreads3D", ncpu)
            gmsh.option.setNumber("Mesh.MaxNumThreads2D", ncpu)
            rep(0.02, "importing geometry")
            vol_body = {}
            in_vols = []
            for b, sh in enumerate(shapes):
                p = os.path.join(tmpdir, f"b{b}.brep")
                topo.write_brep(sh, p)
                dts = gmsh.model.occ.importShapes(p, highestDimOnly=True)
                vols = [t for d, t in dts if d == 3]
                if not vols:
                    raise ValueError(f"body {b} has no solid volume")
                for t in vols:
                    in_vols.append(((3, t), b))
            if bonded and len(in_vols) > 1:
                rep(0.05, "fragmenting bodies (bonded contact)")
                objs = [dt for dt, _ in in_vols]
                _, out_map = gmsh.model.occ.fragment(objs[:1], objs[1:])
                for (dt, b), children in zip(in_vols, out_map):
                    for d, t in children:
                        if d == 3:
                            if t in vol_body and vol_body[t] != b:
                                warnings.append(f"bodies {vol_body[t]} and {b} overlap; overlap assigned to {vol_body[t]}")
                                continue
                            vol_body[t] = b
            else:
                for (d, t), b in in_vols:
                    vol_body[t] = b
            gmsh.model.occ.synchronize()

            # ---- map every gmsh surface to (body, anvil face) or mark it interior
            rep(0.08, "mapping faces")
            surf_ref = {}
            interior = set()
            for _, s in gmsh.model.getEntities(2):
                up, _down = gmsh.model.getAdjacencies(2, s)
                up = [v for v in up if v in vol_body]
                if not up:
                    continue
                if len(up) >= 2:
                    interior.add(s)
                    continue
                b = vol_body[up[0]]
                pts = _surface_samples(gmsh, s)
                fi, dist = faceidx[b].best(pts)
                if dist > 1e-3 * diag + 1e-5:
                    warnings.append(f"surface {s}: weak face match (body {b} face {fi}, dist {dist:.3g} mm)")
                surf_ref[s] = (b, fi)

            # ---- sizing (auto mode: one feedback pass if the tet count overshoots the budget)
            auto = not size
            hmin_frac = 1.0 / 3.0 if auto else 1.0 / 5.0
            gmsh.option.setNumber("Mesh.MeshSizeFromCurvature", int(curvature_elems))
            gmsh.option.setNumber("Mesh.MeshSizeExtendFromBoundary", 1)
            gmsh.option.setNumber("Mesh.MeshSizeFromPoints", 0)
            gmsh.option.setNumber("Mesh.Algorithm", 6)        # Frontal-Delaunay 2D
            gmsh.option.setNumber("Mesh.Optimize", 1)
            gmsh.option.setNumber("Mesh.ElementOrder", 1)
            refine_ss = []
            for r in (refine or []):
                want = {tuple(x) for x in r["faces"]}
                ss = [s for s, ref in surf_ref.items() if ref in want]
                if ss:
                    refine_ss.append((ss, float(r["size"])))
            fields = []
            tt_eff = target_tets * (1.0 if order == 2 else 4.6)    # tet4 auto size is 0.6x -> ~4.6x tets
            budget = int(tt_eff * 1.6)
            for attempt in range(3):
                gmsh.option.setNumber("Mesh.MeshSizeMax", h)
                hmin = h * hmin_frac
                for hs in (x[1] for x in refine_ss):
                    hmin = min(hmin, hs)
                gmsh.option.setNumber("Mesh.MeshSizeMin", hmin)
                for f in fields:
                    gmsh.model.mesh.field.remove(f)
                fields = []
                if refine_ss:
                    ths = []
                    for ss, hs in refine_ss:
                        fd = gmsh.model.mesh.field.add("Distance")
                        gmsh.model.mesh.field.setNumbers(fd, "SurfacesList", ss)
                        gmsh.model.mesh.field.setNumber(fd, "Sampling", 40)
                        ft = gmsh.model.mesh.field.add("Threshold")
                        gmsh.model.mesh.field.setNumber(ft, "InField", fd)
                        gmsh.model.mesh.field.setNumber(ft, "SizeMin", hs)
                        gmsh.model.mesh.field.setNumber(ft, "SizeMax", h)
                        gmsh.model.mesh.field.setNumber(ft, "DistMin", 0.0)
                        gmsh.model.mesh.field.setNumber(ft, "DistMax", max(4 * (h - hs), h))
                        fields += [fd, ft]
                        ths.append(ft)
                    fm = gmsh.model.mesh.field.add("Min")
                    gmsh.model.mesh.field.setNumbers(fm, "FieldsList", ths)
                    gmsh.model.mesh.field.setAsBackgroundMesh(fm)
                    fields.append(fm)
                gmsh.option.setNumber("Mesh.Algorithm3D", 10)     # HXT (parallel Delaunay)
                gmsh.model.mesh.clear()
                rep(0.12, "meshing surfaces")
                gmsh.model.mesh.generate(2)
                rep(0.3, "meshing volume")
                try:
                    gmsh.model.mesh.generate(3)
                    ntet = sum(len(t) for t in gmsh.model.mesh.getElements(3)[1])
                except Exception:
                    ntet = 0
                if ntet == 0:                                      # HXT failed: retry with classic Delaunay
                    warnings.append("HXT volume mesher failed, retried with Delaunay")
                    gmsh.model.mesh.clear()
                    gmsh.option.setNumber("Mesh.Algorithm3D", 1)
                    try:
                        gmsh.model.mesh.generate(2)
                        gmsh.model.mesh.generate(3)
                        ntet = sum(len(t) for t in gmsh.model.mesh.getElements(3)[1])
                    except Exception as e:
                        raise RuntimeError(f"volume meshing failed ({e}); check the geometry for self-"
                                           "intersections / tiny sliver faces, or change the mesh size") from None
                if not auto or ntet <= budget or attempt == 2:
                    break
                scale = (ntet / tt_eff) ** (1.0 / 3.0)
                warnings.append(f"auto size: {ntet} tets over budget, coarsened h {h:.3g} -> {h * scale:.3g} mm")
                h *= scale
                hmin_frac = min(0.5, hmin_frac * 1.25)
            if order == 2:
                rep(0.6, "quadratic elements")
                gmsh.option.setNumber("Mesh.SecondOrderLinear", 0)
                gmsh.option.setNumber("Mesh.HighOrderOptimize", 2)   # untangle curved elements (cheap)
                gmsh.model.mesh.setOrder(2)
            rep(0.7, "extracting mesh")

            ntags, ncoord, _ = gmsh.model.mesh.getNodes()
            ntags = np.asarray(ntags, dtype=np.int64)
            ncoord = np.asarray(ncoord, dtype=float).reshape(-1, 3)
            lut = np.full(int(ntags.max()) + 1, -1, dtype=np.int64)
            lut[ntags] = np.arange(len(ntags))

            tet_type = 11 if order == 2 else 4
            tri_type = 9 if order == 2 else 2
            tperm = _gmsh_perm(gmsh, tet_type, _TET10_REF if order == 2 else _TET10_REF[:4])
            fperm = _gmsh_perm(gmsh, tri_type, _TRI6_REF if order == 2 else _TRI6_REF[:3])
            nn_t = 10 if order == 2 else 4
            nn_f = 6 if order == 2 else 3

            tet_list, body_list = [], []
            for v, b in vol_body.items():
                etypes, _, enodes = gmsh.model.mesh.getElements(3, v)
                for et, en in zip(etypes, enodes):
                    if et != tet_type:
                        if len(en):
                            raise RuntimeError(f"unexpected element type {et} in volume {v}")
                        continue
                    conn = lut[np.asarray(en, dtype=np.int64).reshape(-1, nn_t)][:, tperm]
                    tet_list.append(conn)
                    body_list.append(np.full(len(conn), b, dtype=np.int32))
            tets = np.concatenate(tet_list)
            tet_body = np.concatenate(body_list)

            tri_list, ref_list, nrm_list = [], [], []
            for s, (b, fi) in surf_ref.items():
                etypes, _, enodes = gmsh.model.mesh.getElements(2, s)
                for et, en in zip(etypes, enodes):
                    if et != tri_type or len(en) == 0:
                        continue
                    conn = lut[np.asarray(en, dtype=np.int64).reshape(-1, nn_f)][:, fperm]
                    tri_list.append(conn)
                    ref_list.append(np.tile(np.array([b, fi], dtype=np.int64), (len(conn), 1)))
                    nrm_list.append(_surface_normals(gmsh, s, conn, ncoord))
            bfaces = np.concatenate(tri_list) if tri_list else np.zeros((0, nn_f), np.int64)
            bface_ref = np.concatenate(ref_list) if ref_list else np.zeros((0, 2), np.int64)
            bnrm = np.concatenate(nrm_list) if nrm_list else np.zeros((0, nn_f, 3))
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)

    if len(tets) > max_tets:
        raise ValueError(f"mesh has {len(tets)} tets (> max_tets={max_tets}); use a larger size")

    # ---- compact nodes (drop nodes not used by any tet)
    used = np.zeros(len(ncoord), dtype=bool)
    used[tets.ravel()] = True
    if not used.all():
        remap = np.full(len(ncoord), -1, dtype=np.int64)
        remap[used] = np.arange(int(used.sum()))
        ncoord = ncoord[used]
        tets = remap[tets]
        bfaces = remap[bfaces]
        keep = (bfaces >= 0).all(axis=1)
        bfaces, bface_ref, bnrm = bfaces[keep], bface_ref[keep], bnrm[keep]

    # ---- fix element orientation (positive volume) and curved-edge validity
    tets = _orient_tets(ncoord, tets)
    if order == 2:
        nfix = _fix_invalid_tet10(ncoord, tets)
        if nfix:
            warnings.append(f"{nfix} curved quadratic tets had invalid Jacobians; midside nodes straightened")

    # ---- boundary faces: orient outward, drop any that are interior
    bfaces, bface_ref, bnrm = _orient_boundary(ncoord, tets, bfaces, bface_ref, bnrm)

    info = {"n_tets": int(len(tets)), "n_nodes": int(len(ncoord)), "mesh_time_s": time.perf_counter() - t0,
            "bbox": [lo.tolist(), hi.tolist()], "volume_mm3": vol_tot, "warnings": warnings}
    rep(1.0, f"mesh: {len(tets)} tets, {len(ncoord)} nodes")
    return VolumeMesh(nodes=ncoord, tets=tets.astype(np.int64), tet_body=tet_body.astype(np.int64),
                      bfaces=bfaces.astype(np.int64), bface_ref=bface_ref.astype(np.int64), order=order,
                      bface_normals=bnrm, n_bodies=nb, size=h, info=info)


def _gmsh_perm(gmsh, etype, ref):
    """perm such that gmsh_conn[:, perm] is in Anvil order (matched through reference coordinates)."""
    props = gmsh.model.mesh.getElementProperties(etype)
    dim, nn = props[1], props[3]
    loc = np.asarray(props[4]).reshape(nn, dim)
    perm = np.array([int(np.argmin(np.linalg.norm(loc - r[None, :dim], axis=1))) for r in ref])
    assert len(set(perm.tolist())) == nn
    return perm


def _orient_tets(x, tets):
    c = tets[:, :4]
    v = np.einsum("ij,ij->i", np.cross(x[c[:, 1]] - x[c[:, 0]], x[c[:, 2]] - x[c[:, 0]]), x[c[:, 3]] - x[c[:, 0]])
    neg = v < 0
    if neg.any():
        t = tets[neg].copy()
        if tets.shape[1] == 10:
            # swap corners 1<->2: edges (0,1)<->(0,2)=(2,0); (1,3)<->(2,3); (1,2) stays
            t = t[:, [0, 2, 1, 3, 6, 5, 4, 7, 9, 8]]
        else:
            t = t[:, [0, 2, 1, 3]]
        tets = tets.copy()
        tets[neg] = t
    return tets


def _fix_invalid_tet10(x, tets):
    """Straighten midside nodes of tet10s whose Jacobian goes (near) negative. Modifies x in place."""
    from .structural import _tet10_dN
    pts = np.vstack([_TET10_REF, [[.25, .25, .25]]])
    bad = np.zeros(len(tets), dtype=bool)
    lin = np.einsum("ij,ij->i", np.cross(x[tets[:, 1]] - x[tets[:, 0]], x[tets[:, 2]] - x[tets[:, 0]]),
                    x[tets[:, 3]] - x[tets[:, 0]])
    for p in pts:
        dN = _tet10_dN(p)                               # (10,3)
        J = np.einsum("mai,aj->mij", x[tets], dN)
        bad |= np.linalg.det(J) <= 0.01 * lin
    nbad = int(bad.sum())
    if nbad:
        edges = [(0, 1), (1, 2), (2, 0), (0, 3), (1, 3), (2, 3)]
        t = tets[bad]
        for k, (a, b) in enumerate(edges):
            x[t[:, 4 + k]] = 0.5 * (x[t[:, a]] + x[t[:, b]])
    return nbad


def _face_keys(c3, ncorner_max):
    s = np.sort(c3, axis=1).astype(np.int64)
    return (s[:, 0] * ncorner_max + s[:, 1]) * ncorner_max + s[:, 2]


def _surface_normals(gmsh, s, conn, x):
    """Exact CAD unit normals (sign arbitrary, fixed later) at the nodes of surface triangles conn."""
    k, nn = conn.shape
    out = np.full((k, nn, 3), np.nan)
    try:
        if gmsh.model.getType(2, s) == "Plane":
            lo, hi = gmsh.model.getParametrizationBounds(2, s)
            n = np.asarray(gmsh.model.getNormal(s, [(lo[0] + hi[0]) / 2, (lo[1] + hi[1]) / 2]), float)
            out[:] = n[None, None, :]
            return out
        un, inv = np.unique(conn.ravel(), return_inverse=True)
        uv = gmsh.model.getParametrization(2, s, x[un].ravel().tolist())
        n = np.asarray(gmsh.model.getNormal(s, uv), float).reshape(-1, 3)
        out[:] = n[inv].reshape(k, nn, 3)
    except Exception:
        pass
    return out


def _orient_boundary(x, tets, bfaces, bface_ref, bnrm=None):
    if bnrm is None:
        bnrm = np.full(bfaces.shape + (3,), np.nan)
    if len(bfaces) == 0:
        return bfaces, bface_ref, bnrm
    corner_ids = np.unique(tets[:, :4])
    cmap = np.full(len(x), -1, dtype=np.int64)
    cmap[corner_ids] = np.arange(len(corner_ids))
    n = len(corner_ids) + 1
    loc = np.array([[0, 1, 2, 3], [0, 1, 3, 2], [0, 2, 3, 1], [1, 2, 3, 0]])
    tf = tets[:, loc[:, :3]].reshape(-1, 3)
    opp = tets[:, loc[:, 3]].reshape(-1)
    tkeys = _face_keys(cmap[tf], n)
    order = np.argsort(tkeys, kind="stable")
    sk = tkeys[order]
    bk = _face_keys(cmap[bfaces[:, :3]], n)
    pos = np.searchsorted(sk, bk)
    pos = np.minimum(pos, len(sk) - 1)
    found = sk[pos] == bk
    count = np.searchsorted(sk, bk, side="right") - np.searchsorted(sk, bk, side="left")
    keep = found & (count == 1)
    bfaces, bface_ref, pos, bnrm = bfaces[keep], bface_ref[keep], pos[keep], bnrm[keep]
    o = opp[order[pos]]
    p0, p1, p2 = x[bfaces[:, 0]], x[bfaces[:, 1]], x[bfaces[:, 2]]
    nrm = np.cross(p1 - p0, p2 - p0)
    inward = np.einsum("ij,ij->i", nrm, x[o] - (p0 + p1 + p2) / 3.0) > 0
    if inward.any():
        bfaces = bfaces.copy()
        bnrm = bnrm.copy()
        perm = [0, 2, 1, 5, 4, 3] if bfaces.shape[1] == 6 else [0, 2, 1]
        bfaces[inward] = bfaces[inward][:, perm]
        bnrm[inward] = bnrm[inward][:, perm]
    # exact normals: make them outward; fall back to the mesh normal where the CAD one is missing/odd
    geo = _tri_node_normals(x, bfaces)
    dots = np.einsum("kai,kai->ka", bnrm, geo)
    bnrm = np.where((np.nan_to_num(dots) < 0)[:, :, None], -bnrm, bnrm)
    nrm_len = np.linalg.norm(bnrm, axis=2)
    cosang = np.abs(np.nan_to_num(dots)) / np.maximum(nrm_len, 1e-30)
    bad = ~np.isfinite(nrm_len) | (nrm_len < 0.5) | (cosang < 0.85)
    bnrm = np.where(bad[:, :, None], geo, bnrm / np.where(bad, 1.0, nrm_len)[:, :, None])
    return bfaces, bface_ref, bnrm


def _tri_node_normals(x, bf):
    """Unit normals of the (curved) boundary triangles evaluated at each of their nodes."""
    nn = bf.shape[1]
    ref = _TRI6_REF[:nn]
    X = x[bf]
    out = np.zeros(bf.shape + (3,))
    for a in range(nn):
        r, s_ = ref[a]
        L = [1 - r - s_, r, s_]
        dL = np.array([[-1.0, -1.0], [1, 0], [0, 1]])
        if nn == 6:
            dN = np.zeros((6, 2))
            for i in range(3):
                dN[i] = (4 * L[i] - 1) * dL[i]
            for kk, (i, j) in enumerate(((0, 1), (1, 2), (2, 0))):
                dN[3 + kk] = 4 * (L[i] * dL[j] + L[j] * dL[i])
        else:
            dN = dL
        dr = np.einsum("kai,a->ki", X, dN[:, 0])
        ds = np.einsum("kai,a->ki", X, dN[:, 1])
        n = np.cross(dr, ds)
        out[:, a] = n / np.maximum(np.linalg.norm(n, axis=1), 1e-300)[:, None]
    return out
