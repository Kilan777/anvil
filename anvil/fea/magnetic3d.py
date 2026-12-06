"""3D magnetostatics for permanent magnets + (nonlinear) soft iron, no free currents.

Formulation
-----------
Total magnetic scalar potential phi on second-order (10-node) tetrahedra:
    H = -grad(phi),   B = b(|H + Hc m|) (H + Hc m)/|H + Hc m|   (see magmaterials; linear:
    B = mu (H + Hc m) = mu H + Br m),   weak form  int B . grad(v) dV = 0.
This is the minimiser of the convex co-energy functional, so Newton-Raphson with the exact
tangent mu_s (I - h h^T) + mu_d h h^T and a line search (on the directional derivative)
converges robustly from phi = 0, also on a saturated thin sheet.  Two levels: the nonlinear
problem is first solved with linear tets on the corner nodes (cheap), then finished on the
quadratic tets (few factorisations).

Open boundary: bodies sit in an air sphere of radius R (auto: 3.5 x model radius, or
model radius + `padding`) with the asymptotic dipole condition  B.n = 2 mu0 phi / R  on it.

Mesh: gmsh, bodies fragmented with the air sphere (conformal, touching bodies glued).  Size
fields: each body gets h = min(0.75 x 2V/A, gap / 2, V^(1/3)/8) (2V/A ~ thickness of plates),
magnet edges 0.6 h, graded with the distance to the *other* bodies so a big thin sheet is fine
only where the magnets are; the air grows from the adjacent body size at ~0.35 x distance.

Forces: weighted Maxwell stress tensor ("eggshell") over all air:  g = 1 on the group,
0 on other solids and on the outer sphere, harmonic in the air (P1 Laplace solve),
F = - int_air T . grad g dV,  tau = - int_air (x - c) x (T . grad g) dV,
T = mu0 (H H^T - |H|^2 I / 2).  Averaging over the whole air volume makes it mesh-insensitive.
"""
from __future__ import annotations

import math
import os
import shutil
import tempfile
import time

import numpy as np
import scipy.sparse as sp

from . import magmaterials as mm
from .magnetic2d import SPDSolver, _line_search, _spsolve

# ----------------------------------------------------------------------------- P2 tetrahedron
# canonical (gmsh) order: v0 v1 v2 v3, e01 e12 e02 e03 e23 e13
_EDGES = ((0, 1), (1, 2), (0, 2), (0, 3), (2, 3), (1, 3))
_qa, _qb = 0.5854101966249685, 0.1381966011250105
_Q4 = (np.array([[_qb, _qb, _qb], [_qa, _qb, _qb], [_qb, _qa, _qb], [_qb, _qb, _qa]]),
       np.full(4, 1.0 / 24.0))


def _p2_tet(xi):
    x, y, z = xi[:, 0], xi[:, 1], xi[:, 2]
    L = [1 - x - y - z, x, y, z]
    dL = np.array([[-1.0, -1.0, -1.0], [1.0, 0, 0], [0, 1.0, 0], [0, 0, 1.0]])
    n = len(x)
    N = np.zeros((n, 10))
    dN = np.zeros((n, 10, 3))
    for i in range(4):
        N[:, i] = L[i] * (2 * L[i] - 1)
        dN[:, i] = (4 * L[i] - 1)[:, None] * dL[i]
    for k, (i, j) in enumerate(_EDGES):
        N[:, 4 + k] = 4 * L[i] * L[j]
        dN[:, 4 + k] = 4 * (L[i][:, None] * dL[j] + L[j][:, None] * dL[i])
    return N, dN


_N4, _DN4 = _p2_tet(_Q4[0])
_NV, _DNV = _p2_tet(np.array([[0.0, 0, 0], [1.0, 0, 0], [0, 1.0, 0], [0, 0, 1.0]]))   # at the vertices


def _occ_props(shape):
    from OCP.GProp import GProp_GProps
    from OCP.BRepGProp import BRepGProp
    g = GProp_GProps()
    BRepGProp.VolumeProperties_s(shape, g)
    v = g.Mass()
    c = g.CentreOfMass()
    g2 = GProp_GProps()
    BRepGProp.SurfaceProperties_s(shape, g2)
    return abs(v), g2.Mass(), np.array([c.X(), c.Y(), c.Z()])


def _occ_dist(a, b):
    from OCP.BRepExtrema import BRepExtrema_DistShapeShape
    d = BRepExtrema_DistShapeShape(a, b)
    if not d.IsDone():
        return math.inf
    return float(d.Value())


def _bbox(shape):
    from OCP.Bnd import Bnd_Box
    from OCP.BRepBndLib import BRepBndLib
    b = Bnd_Box()
    BRepBndLib.Add_s(shape, b)
    p0, p1 = b.CornerMin(), b.CornerMax()
    return np.array([p0.X(), p0.Y(), p0.Z()]), np.array([p1.X(), p1.Y(), p1.Z()])


# ----------------------------------------------------------------------------- meshing
EDGE_CBRT = 1.0 / 8.0      # body size cap: (volume)^(1/3) / 8
EDGE_REFINE = 0.6          # element size at magnet edges, as a fraction of the magnet's size

def _mesh(shapes, mats, padding, mesh_size, refine, progress):
    import gmsh
    from ..topo import write_brep

    nb = len(shapes)
    props = [_occ_props(s) for s in shapes]
    boxes = [_bbox(s) for s in shapes]
    lo = np.min([b[0] for b in boxes], axis=0)
    hi = np.max([b[1] for b in boxes], axis=0)
    ctr = 0.5 * (lo + hi)
    rmod = 0.5 * float(np.linalg.norm(hi - lo))
    R = rmod + float(padding) if padding is not None else 3.5 * rmod
    R = max(R, 1.2 * rmod)
    L = 2 * rmod

    solid = [not (m.kind == "air" or (m.linear and m.mu_r == 1.0 and not m.is_magnet)) for m in mats]
    gaps = np.full(nb, math.inf)
    for i in range(nb):
        for j in range(i + 1, nb):
            if not (solid[i] and solid[j]):
                continue
            # cheap bbox test first
            d_bb = np.maximum(0, np.maximum(boxes[i][0] - boxes[j][1], boxes[j][0] - boxes[i][1]))
            if np.linalg.norm(d_bb) > 0.5 * L:
                continue
            d = _occ_dist(shapes[i], shapes[j])
            if d > 1e-6:
                gaps[i] = min(gaps[i], d)
                gaps[j] = min(gaps[j], d)
    h = np.zeros(nb)
    thick = np.zeros(nb)
    for i, (v, a, _) in enumerate(props):
        t = 2 * v / max(a, 1e-30)
        thick[i] = t
        hb = 0.75 * t
        if np.isfinite(gaps[i]):
            hb = min(hb, gaps[i] / 2.0)
        hb = min(hb, L / 10.0, EDGE_CBRT * v ** (1.0 / 3.0))     # compact bodies: >= ~8 elements across
        if mesh_size:
            hb = min(hb, float(mesh_size))
        h[i] = max(hb * refine, 1e-4 * L)
    h_far = R / 4.0

    tmpdir = tempfile.mkdtemp(prefix="anvil_mag3d_")
    gmsh.initialize(interruptible=False)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.option.setNumber("General.NumThreads", os.cpu_count() or 4)
        gmsh.model.add("anvil_mag3d")
        occ = gmsh.model.occ
        body_in = []
        for i, s in enumerate(shapes):
            p = os.path.join(tmpdir, f"b{i}.brep")
            write_brep(s, p)
            dt = occ.importShapes(p, highestDimOnly=True)
            vols = [(d, t) for d, t in dt if d == 3]
            if not vols:
                raise ValueError(f"body {i} has no solid volume")
            body_in.append(vols)
        sph = occ.addSphere(ctr[0], ctr[1], ctr[2], R)
        objs = [dt for vols in body_in for dt in vols]
        out, omap = occ.fragment(objs, [(3, sph)])
        occ.synchronize()
        owner = {}
        k = 0
        for i, vols in enumerate(body_in):
            for _ in vols:
                for d, t in omap[k]:
                    owner[t] = i                      # later bodies win on overlap
                k += 1
        all_v = [t for d, t in gmsh.model.getEntities(3)]
        air_v = [t for t in all_v if t not in owner]
        body_vols = {i: [t for t, o in owner.items() if o == i] for i in range(nb)}
        body_surfs = {}
        for i in range(nb):
            bs = gmsh.model.getBoundary([(3, t) for t in body_vols[i]], combined=True, oriented=False)
            body_surfs[i] = sorted({abs(t) for d, t in bs})
        # outer sphere surfaces
        outer_s = []
        for d, t in gmsh.model.getBoundary([(3, t) for t in all_v], combined=True, oriented=False):
            xmin, ymin, zmin, xmax, ymax, zmax = gmsh.model.getBoundingBox(2, abs(t))
            if max(xmax - xmin, ymax - ymin, zmax - zmin) > 1.5 * R:
                outer_s.append(abs(t))

        # ---- size fields
        f = gmsh.model.mesh.field
        fl = []
        for i in range(nb):
            if not body_vols[i]:
                continue
            others = sorted({s for j in range(nb) if j != i and solid[j] for s in body_surfs[j]})
            dself = f.add("Distance")
            f.setNumbers(dself, "SurfacesList", body_surfs[i])
            f.setNumber(dself, "Sampling", 60)
            hmax_b = min(h_far, max(h[i], 5.0 * thick[i], L / 12.0))
            if others and hmax_b > h[i] * 1.01:
                doth = f.add("Distance")
                f.setNumbers(doth, "SurfacesList", others)
                f.setNumber(doth, "Sampling", 60)
                d0 = (gaps[i] if np.isfinite(gaps[i]) else 0.0) + min(thick[i], 3.0 * h[i])
                fin = f.add("Threshold")
                f.setNumber(fin, "InField", doth)
                f.setNumber(fin, "SizeMin", h[i])
                f.setNumber(fin, "SizeMax", hmax_b)
                f.setNumber(fin, "DistMin", d0)
                f.setNumber(fin, "DistMax", d0 + (hmax_b - h[i]) / 0.3)
            else:
                fin = f.add("Constant")
                f.setNumber(fin, "VIn", h[i])
                f.setNumber(fin, "VOut", h[i])
            rin = f.add("Restrict")
            f.setNumber(rin, "InField", fin)
            f.setNumbers(rin, "VolumesList", body_vols[i])
            f.setNumbers(rin, "SurfacesList", body_surfs[i])
            f.setNumber(rin, "IncludeBoundary", 1)
            fl.append(rin)
            # air around the body: the body's local size + 0.35 x distance to it
            fa = f.add("MathEval")
            f.setString(fa, "F", f"F{fin} + 0.35*F{dself}")
            ra = f.add("Restrict")
            f.setNumber(ra, "InField", fa)
            f.setNumbers(ra, "VolumesList", air_v)
            fl.append(ra)
        # magnet edges: the field of a uniformly magnetised block is singular there
        for i in range(nb):
            if not (mats[i].is_magnet and body_vols[i]) or EDGE_REFINE >= 1.0:
                continue
            cur = gmsh.model.getBoundary([(2, t) for t in body_surfs[i]], combined=False, oriented=False)
            cur = sorted({abs(t) for d, t in cur})
            if not cur:
                continue
            de = f.add("Distance")
            f.setNumbers(de, "CurvesList", cur)
            f.setNumber(de, "Sampling", 100)
            te = f.add("Threshold")
            f.setNumber(te, "InField", de)
            f.setNumber(te, "SizeMin", EDGE_REFINE * h[i])
            f.setNumber(te, "SizeMax", h_far)
            f.setNumber(te, "DistMin", 0.0)
            f.setNumber(te, "DistMax", (h_far - EDGE_REFINE * h[i]) / 0.3)
            fl.append(te)
        fc = f.add("Constant")
        f.setNumber(fc, "VIn", h_far)
        f.setNumber(fc, "VOut", h_far)
        fl.append(fc)
        fmin = f.add("Min")
        f.setNumbers(fmin, "FieldsList", fl)
        f.setAsBackgroundMesh(fmin)
        gmsh.option.setNumber("Mesh.MeshSizeExtendFromBoundary", 0)
        gmsh.option.setNumber("Mesh.MeshSizeFromPoints", 0)
        gmsh.option.setNumber("Mesh.MeshSizeFromCurvature", 0)
        gmsh.option.setNumber("Mesh.MeshSizeMax", h_far)
        gmsh.option.setNumber("Mesh.Algorithm", 6)
        gmsh.option.setNumber("Mesh.Algorithm3D", 10)          # HXT, parallel
        gmsh.option.setNumber("Mesh.ElementOrder", 2)
        gmsh.option.setNumber("Mesh.SecondOrderLinear", 1)
        gmsh.option.setNumber("Mesh.Optimize", 1)
        if progress:
            progress(0.05, "meshing")
        gmsh.model.mesh.generate(3)

        tags, xyz, _ = gmsh.model.mesh.getNodes()
        idx = np.full(int(tags.max()) + 1, -1, np.int64)
        idx[tags.astype(np.int64)] = np.arange(len(tags))
        nodes = xyz.reshape(-1, 3).copy()
        tets, tb = [], []
        for t in all_v:
            et, _, en = gmsh.model.mesh.getElements(3, t)
            for kk, typ in enumerate(et):
                if typ != 11:
                    raise RuntimeError(f"unexpected 3D element type {typ}")
                c = idx[en[kk].astype(np.int64)].reshape(-1, 10)
                tets.append(c)
                tb.append(np.full(len(c), owner.get(t, -1), np.int64))
        tets = np.vstack(tets)
        tbody = np.concatenate(tb)

        def surf_tris(stags):
            out = []
            for s in stags:
                et, _, en = gmsh.model.mesh.getElements(2, s)
                for kk, typ in enumerate(et):
                    out.append((s, idx[en[kk].astype(np.int64)].reshape(-1, 6)))
            return out

        outer_tris = [c for _, c in surf_tris(outer_s)]
        outer_tris = np.vstack(outer_tris) if outer_tris else np.zeros((0, 6), np.int64)
        bsurf = {i: surf_tris(body_surfs[i]) for i in range(nb)}
        # sample point + area per gmsh surface (for mapping back to Anvil face ids)
        surf_info = {}
        for i in range(nb):
            for s, c in bsurf[i]:
                if s in surf_info or len(c) == 0:
                    continue
                P = nodes[c[:, :3]]
                ar = 0.5 * np.linalg.norm(np.cross(P[:, 1] - P[:, 0], P[:, 2] - P[:, 0]), axis=1)
                kbig = int(np.argmax(ar))
                surf_info[s] = P[kbig].mean(0)
    finally:
        gmsh.finalize()
        shutil.rmtree(tmpdir, ignore_errors=True)

    # canonicalise: every tet positively oriented
    P = nodes[tets[:, :4]]
    det = np.einsum("ij,ij->i", np.cross(P[:, 1] - P[:, 0], P[:, 2] - P[:, 0]), P[:, 3] - P[:, 0])
    neg = det < 0
    if neg.any():
        # swap v1<->v2: edges e01<->e02, e13<->e23, e12 stays, e03 stays
        tets[neg] = tets[neg][:, [0, 2, 1, 3, 6, 5, 4, 7, 9, 8]]
    return dict(nodes=nodes, tets=tets, tbody=tbody, outer_tris=outer_tris, bsurf=bsurf,
                surf_info=surf_info, R=R, ctr=ctr, h=h, thick=thick, gaps=gaps, solid=solid,
                centroids=[p[2] for p in props])


def _face_map(shapes, bsurf, surf_info):
    """gmsh surface tag -> Anvil face index (by geometry: nearest face of the body to a sample point)."""
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeVertex
    from OCP.gp import gp_Pnt
    from ..topo import faces as topo_faces
    out = {}
    for i, lst in bsurf.items():
        fl = topo_faces(shapes[i])
        for s, _ in lst:
            if s not in surf_info:
                continue
            p = surf_info[s]
            v = BRepBuilderAPI_MakeVertex(gp_Pnt(*p)).Vertex()
            best, bi = math.inf, -1
            for k, fc in enumerate(fl):
                d = _occ_dist(v, fc)
                if d < best:
                    best, bi = d, k
            out[(i, s)] = bi if best < 1e-3 * max(1.0, np.linalg.norm(p)) + 1e-3 else -1
    return out


class _System:
    """Discrete nonlinear magnetostatic system  min_phi  sum_e int w'(-grad phi + Hc m) dV + Robin.

    conn (E,k) element dofs; grads_fn(el) -> (n,Q,k,3) shape gradients at the quadrature points;
    vol_w (E,Q) quadrature weights; groups [(elements, MagMaterial, Hc vector)];
    rob_conn / rob_mass: outer-boundary faces and their Robin element matrices."""

    CH = 50000

    def __init__(self, conn, n, grads_fn, vol_w, groups, rob_conn, rob_mass):
        self.conn, self.n, self.vol_w = conn, n, vol_w
        E, k = conn.shape
        kb = rob_conn.shape[1] if len(rob_conn) else 0
        rows = np.repeat(conn, k, axis=1).ravel()
        cols = np.tile(conn, (1, k)).ravel()
        if len(rob_conn):
            rows = np.r_[rows, np.repeat(rob_conn, kb, axis=1).ravel()]
            cols = np.r_[cols, np.tile(rob_conn, (1, kb)).ravel()]
        keys = rows * n + cols
        del rows, cols
        ukeys = np.unique(keys)
        pos = np.searchsorted(ukeys, keys)
        del keys
        r_u, c_u = ukeys // n, ukeys % n
        self.indptr = np.r_[0, np.cumsum(np.bincount(r_u, minlength=n))]
        self.c_u = c_u
        self.nnz = len(ukeys)
        self.pos_t = pos[: E * k * k].reshape(E, k * k)
        pos_o = pos[E * k * k:].reshape(-1, kb * kb) if len(rob_conn) else None
        del pos
        upper = c_u >= r_u
        self.upper = upper
        self.U_indptr = np.r_[0, np.cumsum(np.bincount(r_u[upper], minlength=n))]
        self.U_indices = c_u[upper]
        Klin = np.zeros(self.nnz)
        flin = np.zeros(n)
        self.nl = []
        for el, m, hc in groups:
            if not m.linear:
                self.nl.append((el, m, hc, grads_fn(el)))
                continue
            mu = mm.MU0 * m.mu_r
            for s in range(0, len(el), self.CH):
                e = el[s:s + self.CH]
                g = grads_fn(e)
                Ke = mu * np.einsum("eqib,eqjb,eq->eij", g, g, vol_w[e], optimize=True)
                Klin += np.bincount(self.pos_t[e].ravel(), Ke.ravel(), minlength=self.nnz)
                if m.is_magnet:
                    fe = mu * np.einsum("eqkb,b,eq->ek", g, hc, vol_w[e])
                    flin += np.bincount(conn[e].ravel(), fe.ravel(), minlength=n)
        if len(rob_conn):
            Klin += np.bincount(pos_o.ravel(), rob_mass.ravel(), minlength=self.nnz)
        self.Klin, self.flin = Klin, flin
        self.Klin_csr = sp.csr_matrix((Klin, c_u, self.indptr), shape=(n, n))

    def evaluate(self, phi, tangent=True):
        conn, vol_w, n = self.conn, self.vol_w, self.n
        Kd = self.Klin.copy() if tangent else None
        res = self.Klin_csr @ phi - self.flin
        for el, m, hc, g in self.nl:
            Q = g.shape[1]
            H = -np.einsum("eqkb,ek->eqb", g, phi[conn[el]]).reshape(-1, 3)
            Bv, mus, mud = m.b_of_h(H, hc)
            re = -np.einsum("eqkb,eqb,eq->ek", g, Bv.reshape(len(el), Q, 3), vol_w[el])
            res += np.bincount(conn[el].ravel(), re.ravel(), minlength=n)
            if tangent:
                Hp = H + hc
                hm = np.sqrt(np.einsum("ij,ij->i", Hp, Hp))
                hh = np.where(hm[:, None] > 1e-12, Hp / np.maximum(hm, 1e-300)[:, None], 0.0)
                D = mus[:, None, None] * np.eye(3)[None] + (mud - mus)[:, None, None] * np.einsum("ij,ik->ijk", hh, hh)
                D = D.reshape(len(el), Q, 3, 3) * vol_w[el][..., None, None]
                for s in range(0, len(el), self.CH):
                    sl = slice(s, s + self.CH)
                    DG = np.einsum("eqab,eqkb->eqak", D[sl], g[sl])
                    Ke = np.einsum("eqia,eqaj->eij", g[sl], DG, optimize=True)
                    Kd += np.bincount(self.pos_t[el[sl]].ravel(), Ke.ravel(), minlength=self.nnz)
        return res, Kd

    def newton(self, phi, tol, max_iter, progress=None, prange=(0.0, 1.0)):
        """Newton-Raphson + line search on the directional derivative.  Returns
        (phi, rel_update_history, alphas, iterations, converged, factorisations)."""
        n = self.n
        lin = SPDSolver()
        nonlinear = bool(self.nl)
        hist, alphas = [], []
        converged = False
        res, Kd = self.evaluate(phi)
        it = 0
        for it in range(1, max_iter + 1):
            U = sp.csr_matrix((Kd[self.upper], self.U_indices, self.U_indptr), shape=(n, n))
            d = lin.solve_upper(U, -res)
            slope = float(res @ d)
            alpha = 1.0
            if nonlinear and slope < 0:
                alpha, _ = _line_search(lambda al: float(self.evaluate(phi + al * d, tangent=False)[0] @ d), slope)
            alphas.append(alpha)
            phi = phi + alpha * d
            rel = alpha * np.linalg.norm(d) / max(np.linalg.norm(phi), 1e-300)
            hist.append(rel)
            if progress:
                progress(prange[0] + (prange[1] - prange[0]) * min(1.0, it / 10),
                         f"newton ({n} dofs) {it}: |dphi|/|phi| = {rel:.2e}")
            if not nonlinear:
                converged = True
                break
            res, Kd = self.evaluate(phi)
            if rel < tol:
                converged = True
                break
        nf = lin.n_factor
        lin.free()
        return phi, hist, alphas, it, converged, nf


# ----------------------------------------------------------------------------- main entry
def solve_magnetostatic_3d(shapes, materials, force_groups=(), padding=None, mesh_size=None, order=2,
                           progress=None, *, refine=1.0, tol=1e-5, max_iter=50, face_ids=True):
    """3D magnetostatic solve of solid bodies (mm) in an unbounded air region.

    shapes: list of TopoDS_Shape solids.  materials: one spec per body (see magmaterials):
        magnets {"kind":"magnet","grade":"N52"|"Br":..,"mu_r":..,"direction":[x,y,z]},
        iron {"kind":"iron","bh":"1018 Steel"}, {"kind":"linear","mu_r":..}, {"kind":"air"}.
    force_groups: list of lists of body indices -> force (N) and torque (N m, about the group's
        volume centroid) on each group, from the weighted Maxwell stress tensor in the air.
    padding: distance (mm) from the model to the outer air sphere; default 2.5 x model radius.
    mesh_size: optional cap (mm) for element size inside bodies; refine: scale all automatic sizes.
    order: element order (2 = quadratic, recommended; 1 not supported).
    """
    if order != 2:
        raise ValueError("only order=2 (quadratic tetrahedra) is supported")
    t0 = time.perf_counter()
    if len(shapes) != len(materials):
        raise ValueError("need one material per shape")
    mats = [mm.resolve(m, dim=3) for m in materials]
    msh = _mesh(shapes, mats, padding, mesh_size, refine, progress)
    t_mesh = time.perf_counter() - t0
    nodes, tets, tbody = msh["nodes"], msh["tets"], msh["tbody"]
    nn, E = len(nodes), len(tets)
    X = nodes * 1e-3                                              # metres
    if progress:
        progress(0.25, f"assembling ({nn} dofs, {E} tets)")

    # geometry: affine tets
    P = X[tets[:, :4]]
    J = np.stack([P[:, 1] - P[:, 0], P[:, 2] - P[:, 0], P[:, 3] - P[:, 0]], axis=2)   # cols
    detJ = np.linalg.det(J)
    Jinv = np.linalg.inv(J)
    wq = _Q4[1]
    Q = len(wq)
    vol_w = np.abs(detJ)[:, None] * wq[None, :]                   # (E,Q) quadrature weights (m^3)

    def grads(el):
        return np.einsum("qka,eab->eqkb", _DN4, Jinv[el])           # (n,Q,10,3)

    # material groups
    groups = []
    for i, m in enumerate(mats):
        el = np.flatnonzero(tbody == i)
        if len(el):
            groups.append((el, m, m.hc_vector(3)))
    el_air = np.flatnonzero(tbody < 0)
    if len(el_air):
        groups.append((el_air, mm.resolve({"kind": "air"}), np.zeros(3)))

    ot = msh["outer_tris"]
    c_rob = 2 * mm.MU0 / (msh["R"] * 1e-3)

    def H_at(phi, el, g):
        return -np.einsum("eqkb,ek->eqb", g, phi[tets[el]])

    # ---- level 2: quadratic tets (the real discretisation)
    xi3, w3 = np.array([[1 / 6, 1 / 6], [2 / 3, 1 / 6], [1 / 6, 2 / 3]]), np.full(3, 1 / 6)
    L0, L1, L2 = 1 - xi3[:, 0] - xi3[:, 1], xi3[:, 0], xi3[:, 1]
    Nt2 = np.stack([L0 * (2 * L0 - 1), L1 * (2 * L1 - 1), L2 * (2 * L2 - 1), 4 * L0 * L1, 4 * L1 * L2, 4 * L2 * L0], 1)
    if len(ot):
        Po = X[ot[:, :3]]
        ar2 = np.linalg.norm(np.cross(Po[:, 1] - Po[:, 0], Po[:, 2] - Po[:, 0]), axis=1)   # 2 x area
    else:
        ar2 = np.zeros(0)
    rob2 = np.einsum("qi,qj,q,e->eij", Nt2, Nt2, w3, ar2) * c_rob
    sys2 = _System(tets, nn, grads, vol_w, groups, ot, rob2)

    # ---- level 1: linear tets on the corner nodes (cheap nonlinear pre-solve)
    nonlinear = any(not m.linear for _, m, _ in groups)
    t1 = time.perf_counter()
    phi = np.zeros(nn)
    hist1, it1 = [], 0
    if nonlinear:
        corner = np.unique(tets[:, :4])
        cmap = np.full(nn, -1, np.int64)
        cmap[corner] = np.arange(len(corner))
        tets1 = cmap[tets[:, :4]]
        dL = np.array([[-1.0, -1, -1], [1, 0, 0], [0, 1, 0], [0, 0, 1]])

        def grads1(el):
            return np.einsum("ka,eab->ekb", dL, Jinv[el])[:, None]          # (n,1,4,3)

        vol1 = (np.abs(detJ) / 6.0)[:, None]
        ot1 = cmap[ot[:, :3]] if len(ot) else np.zeros((0, 3), np.int64)
        rob1 = (ar2 / 2 / 12.0)[:, None, None] * (np.ones((3, 3)) + np.eye(3))[None] * c_rob
        sys1 = _System(tets1, len(corner), grads1, vol1, groups, ot1, rob1)
        phi1, hist1, _, it1, _, _ = sys1.newton(np.zeros(len(corner)), 1e-4, max_iter, progress, (0.3, 0.55))
        del sys1
        # prolongate: vertices copy, mid-edge nodes = mean of their two vertices
        phi[corner] = phi1
        for k, (i, j) in enumerate(_EDGES):
            phi[tets[:, 4 + k]] = 0.5 * (phi[tets[:, i]] + phi[tets[:, j]])
    phi, hist, alphas, it, converged, nfact = sys2.newton(phi, tol, max_iter, progress, (0.55, 0.85))
    t_solve = time.perf_counter() - t1

    # ------------------------------------------------------------------ fields at quadrature points
    t2 = time.perf_counter()
    airlike = np.zeros(E, bool)
    airlike[el_air] = True
    for i, m in enumerate(mats):
        if not msh["solid"][i]:
            airlike[tbody == i] = True
    ea = np.flatnonzero(airlike)
    ga = grads(ea)
    Ha = H_at(phi, ea, ga)                                          # (Ea,Q,3)
    T = mm.MU0 * (np.einsum("eqi,eqj->eqij", Ha, Ha)
                  - 0.5 * np.einsum("eqk,eqk->eq", Ha, Ha)[..., None, None] * np.eye(3))
    xq = np.einsum("qk,ekd->eqd", _N4, X[tets[ea]])
    # P1 Laplace for the weight function on the air tets (corner nodes)
    ta = tets[ea][:, :4]
    gl = np.einsum("ka,eab->ekb", np.array([[-1.0, -1, -1], [1, 0, 0], [0, 1, 0], [0, 0, 1]]), Jinv[ea])   # (Ea,4,3)
    va = np.abs(detJ[ea]) / 6.0
    Kg = sp.csr_matrix((np.einsum("eib,ejb,e->eij", gl, gl, va).ravel(),
                        (np.repeat(ta, 4, axis=1).ravel(), np.tile(ta, (1, 4)).ravel())), shape=(nn, nn))
    solid_nodes = {}
    for i in range(len(mats)):
        if msh["solid"][i]:
            solid_nodes[i] = np.unique(tets[tbody == i][:, :4].ravel())
    outer_nodes = np.unique(ot[:, :3].ravel()) if len(ot) else np.zeros(0, np.int64)
    air_corner = np.unique(ta.ravel())
    forces, torques = [], []
    for grp in force_groups:
        grp = [int(x) for x in grp]
        one = np.unique(np.concatenate([solid_nodes.get(i, np.unique(tets[tbody == i][:, :4].ravel())) for i in grp]))
        zl = [solid_nodes[i] for i in solid_nodes if i not in grp] + [outer_nodes]
        zero = np.setdiff1d(np.unique(np.concatenate(zl)), one)
        gval = np.zeros(nn)
        gval[one] = 1.0
        free = np.setdiff1d(air_corner, np.r_[one, zero])
        if len(free):
            Kff = Kg[free][:, free].tocsr()
            rhs = -(Kg[free] @ gval)
            gval[free] = _spsolve(Kff, rhs)
        gg = np.einsum("ekb,ek->eb", gl, gval[ta])                   # (Ea,3) constant per tet
        tg = np.einsum("eqij,ej->eqi", T, gg)                         # (Ea,Q,3)
        F = -np.einsum("eqi,eq->i", tg, vol_w[ea])
        vols = [i for i in grp]
        wsum = sum(_occ_props(shapes[i])[0] for i in vols)
        c = sum(_occ_props(shapes[i])[0] * msh["centroids"][i] for i in vols) / max(wsum, 1e-300) * 1e-3
        tau = -np.einsum("eqi,eq->i", np.cross(xq - c, tg), vol_w[ea])
        forces.append([float(v) for v in F])
        torques.append([float(v) for v in tau])
    t_force = time.perf_counter() - t2

    # ------------------------------------------------------------------ energy + display
    energy = 0.0
    for el, m, hc in groups:
        if m.is_magnet:
            continue
        g = grads(el)
        H = H_at(phi, el, g).reshape(-1, 3)
        Bv, _, _ = m.b_of_h(H, hc)
        if m.linear:
            w = 0.5 * np.einsum("ij,ij->i", Bv, H)
        else:
            w = m.curve.energy(np.linalg.norm(Bv, axis=1))
        energy += float((w.reshape(len(el), Q) * vol_w[el]).sum())

    # B at the vertices of every body tet (P2: H is linear in a tet), averaged per body node
    surf_nodes, surf_tris, surf_B, surf_Bv, surf_body, surf_face = [], [], [], [], [], []
    fmap = _face_map(shapes, msh["bsurf"], msh["surf_info"]) if face_ids else {}
    offset = 0
    body_stats = []
    for i, m in enumerate(mats):
        el = np.flatnonzero(tbody == i)
        if len(el) == 0:
            body_stats.append(None)
            continue
        gv = np.einsum("qka,eab->eqkb", _DNV, Jinv[el])
        Hv = -np.einsum("eqkb,ek->eqb", gv, phi[tets[el]]).reshape(-1, 3)
        Bv, _, _ = m.b_of_h(Hv, m.hc_vector(3))
        vn = tets[el][:, :4].ravel()
        cnt = np.bincount(vn, minlength=nn)
        Bsum = np.stack([np.bincount(vn, Bv[:, k], minlength=nn) for k in range(3)], 1)
        Bn = Bsum / np.maximum(cnt, 1)[:, None]
        # quadrature-point |B| stats
        gq = grads(el)
        Hq = H_at(phi, el, gq).reshape(-1, 3)
        Bq, _, _ = m.b_of_h(Hq, m.hc_vector(3))
        bq = np.linalg.norm(Bq, axis=1).reshape(len(el), Q)
        st = {"name": m.name, "kind": m.kind, "max_B": float(bq.max()),
              "mean_B": float((bq * vol_w[el]).sum() / vol_w[el].sum()),
              "volume_mm3": float(vol_w[el].sum() * 1e9)}
        if m.kind == "iron" and m.curve is not None:
            st["frac_above_curve_end"] = float((vol_w[el] * (bq > m.curve.Bmax)).sum() / vol_w[el].sum())
        if m.is_magnet:
            # demagnetisation check: field component along the magnetisation
            Hpar = (Hq @ m.direction)
            st["min_H_along_M"] = float(Hpar.min())
        body_stats.append(st)
        tl, fl_ = [], []
        for s, c in msh["bsurf"][i]:
            tl.append(c[:, :3])
            fl_.append(np.full(len(c), fmap.get((i, s), -1)))
        if not tl:
            continue
        tri = np.vstack(tl)
        un, inv = np.unique(tri.ravel(), return_inverse=True)
        surf_nodes.append(nodes[un])
        surf_tris.append(inv.reshape(-1, 3) + offset)
        surf_Bv.append(Bn[un])
        surf_B.append(np.linalg.norm(Bn[un], axis=1))
        surf_body.append(np.full(len(tri), i))
        surf_face.append(np.concatenate(fl_))
        offset += len(un)

    warnings = []
    if not converged:
        warnings.append(f"nonlinear solve did not converge in {max_iter} iterations (last {hist[-1]:.2e})")
    for i, st in enumerate(body_stats):
        if st and st.get("frac_above_curve_end", 0) > 0.01:
            warnings.append(f"body {i} ({st['name']}): {100 * st['frac_above_curve_end']:.1f}% of its volume is above "
                            f"the last B-H point (mu0 extrapolation)")

    def cat(lst, shape, dt):
        return np.concatenate(lst).astype(dt) if lst else np.zeros(shape, dt)

    return {
        "forces": forces,
        "torques": torques,
        "energy": energy,
        "surface": {"nodes": cat(surf_nodes, (0, 3), np.float32), "tris": cat(surf_tris, (0, 3), np.int32),
                    "B": cat(surf_B, (0,), np.float32), "Bvec": cat(surf_Bv, (0, 3), np.float32),
                    "body": cat(surf_body, (0,), np.int32), "face": cat(surf_face, (0,), np.int32)},
        "body_stats": body_stats,
        "dofs": int(nn),
        "elements": int(E),
        "newton_iters": int(it),
        "newton_iters_p1": int(it1),
        "factorizations": int(nfact),
        "converged": bool(converged),
        "residual_history": [float(x) for x in hist],
        "residual_history_p1": [float(x) for x in hist1],
        "line_search_alpha": [float(x) for x in alphas],
        "warnings": warnings,
        "mesh_sizes_mm": [float(x) for x in msh["h"]],
        "tets_per_body": [int((tbody == i).sum()) for i in range(len(mats))] + [int((tbody < 0).sum())],
        "outer_radius_mm": float(msh["R"]),
        "timings": {"mesh": t_mesh, "solve": t_solve, "forces": t_force, "total": time.perf_counter() - t0},
    }
