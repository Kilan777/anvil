"""2D magnetostatics (planar and axisymmetric), FEMM-class, for permanent magnets + nonlinear iron.

Formulation
-----------
Vector potential A (planar: A_z, axisymmetric: A_phi) on second-order (6-node) triangles.
    planar:        B = (dA/dy, -dA/dx)
    axisymmetric:  B = (-dA/dz, dA/dr + A/r)      (x = r, y = z; A = 0 on the axis)
Weak form  sum_e int H(B) . G(v) dV = 0  with  H + Hc*m = h(|B|) B/|B|  (see magmaterials), i.e. the
magnet appears as the source term int Hc m . curl(v), no explicit surface currents needed.
Volume element dV = depth dx dy (planar) or 2 pi r dr dz (axisymmetric).  Axisymmetric uses A
itself (not r*A) with A/r evaluated at interior quadrature points, so nothing is singular at r = 0.

Open boundary: the model sits inside a circle (half-circle in axisymmetric) of radius
R = `outer_factor` x model radius with the asymptotic (dipole) Robin condition
H_t = nu0 A / R on it; the air mesh grades geometrically so the far field costs little.
`outer_factor` 5 vs 10 changes the force of a multi-magnet array by < 0.05 % (see docs/fea_magnetic.md).

Nonlinear solve: Newton-Raphson on the convex energy functional with the exact tangent
nu_s (I - b b^T) + nu_d b b^T and a line search on the directional derivative of that energy,
so it converges from A = 0 even on a deeply saturated thin sheet.

Forces: FEMM's weighted Maxwell stress tensor.  A weight g (= 1 on the force group, 0 on other
solid regions and on the outer boundary) is obtained from a Laplace solve over the air-like
elements, and  F = - int_air T . grad(g) dV,  T = nu0 (B B^T - |B|^2 I / 2).
"""
from __future__ import annotations

import math
import os
import time

import numpy as np
import scipy.sparse as sp

from . import magmaterials as mm

# ----------------------------------------------------------------------------- quadrature
_A1, _W1 = 0.445948490915965, 0.223381589678011
_A2, _W2 = 0.091576213509771, 0.109951743655322
_Q6 = (np.array([[_A1, _A1], [1 - 2 * _A1, _A1], [_A1, 1 - 2 * _A1],
                 [_A2, _A2], [1 - 2 * _A2, _A2], [_A2, 1 - 2 * _A2]]),
       0.5 * np.array([_W1] * 3 + [_W2] * 3))


def _dunavant12():
    a = [(0.249286745170910, 0.249286745170910, 0.501426509658179, 0.116786275726379),
         (0.063089014491502, 0.063089014491502, 0.873821971016996, 0.050844906370207)]
    pts, w = [], []
    for p, q, r, ww in a:
        for (x, y) in ((p, q), (q, r), (r, p)):
            pts.append((x, y))
            w.append(ww)
    p, q, r, ww = 0.310352451033785, 0.636502499121399, 0.053145049844816, 0.082851075618374
    for (x, y) in ((p, q), (q, p), (q, r), (r, q), (r, p), (p, r)):
        pts.append((x, y))
        w.append(ww)
    return np.array(pts), 0.5 * np.array(w)


_Q12 = _dunavant12()


def _p2_shape(xi):
    """P2 triangle shape functions (gmsh order: v0 v1 v2 e01 e12 e20) and reference derivatives."""
    x, y = xi[:, 0], xi[:, 1]
    L0, L1, L2 = 1 - x - y, x, y
    N = np.stack([L0 * (2 * L0 - 1), L1 * (2 * L1 - 1), L2 * (2 * L2 - 1),
                  4 * L0 * L1, 4 * L1 * L2, 4 * L2 * L0], axis=1)
    dL = np.array([[-1.0, -1.0], [1.0, 0.0], [0.0, 1.0]])         # dL_i/d(xi, eta)
    Ls = [L0, L1, L2]
    dN = np.zeros((len(x), 6, 2))
    for i in range(3):
        dN[:, i, :] = (4 * Ls[i] - 1)[:, None] * dL[i]
    for k, (i, j) in enumerate(((0, 1), (1, 2), (2, 0))):
        dN[:, 3 + k, :] = 4 * (Ls[i][:, None] * dL[j] + Ls[j][:, None] * dL[i])
    return N, dN


_SUB = np.array([[0, 3, 5], [3, 1, 4], [5, 4, 2], [3, 4, 5]])   # P2 -> 4 linear sub-triangles


# ----------------------------------------------------------------------------- geometry helpers
def _clean_poly(pts):
    p = np.asarray(pts, float).reshape(-1, 2)
    if len(p) > 1 and np.allclose(p[0], p[-1]):
        p = p[:-1]
    keep = np.r_[True, np.linalg.norm(np.diff(p, axis=0), axis=1) > 1e-9]
    p = p[keep]
    if len(p) < 3:
        raise ValueError("region polygon needs >= 3 distinct points")
    return p


def _poly_area_perim(p):
    x, y = p[:, 0], p[:, 1]
    a = 0.5 * abs(np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1)))
    per = np.linalg.norm(np.roll(p, -1, axis=0) - p, axis=1).sum()
    return a, per


def _seg_dist(P, A, B):
    """Distance from points P (n,2) to segments A->B (m,2) -> (n,m)."""
    AB = B - A
    L2 = np.maximum((AB ** 2).sum(1), 1e-30)
    AP = P[:, None, :] - A[None, :, :]
    t = np.clip((AP * AB[None]).sum(2) / L2[None], 0, 1)
    C = A[None] + t[..., None] * AB[None]
    return np.linalg.norm(P[:, None, :] - C, axis=2)


def _poly_gap(p, q):
    """Minimum distance between two polygon boundaries (0 if touching/crossing)."""
    def segs(z):
        return z, np.roll(z, -1, axis=0)
    a0, a1 = segs(p)
    b0, b1 = segs(q)
    d = min(_seg_dist(p, b0, b1).min(), _seg_dist(q, a0, a1).min())
    return float(d)


# ----------------------------------------------------------------------------- meshing
def _build_mesh(regions, axi, mesh_size, refine, outer_factor, progress):
    import gmsh

    polys = []
    for r in regions:
        outer = _clean_poly(r["outer"])
        holes = [_clean_poly(h) for h in r.get("holes", []) or []]
        polys.append((outer, holes))
    allpts = np.vstack([o for o, _ in polys])
    lo, hi = allpts.min(0), allpts.max(0)
    if axi and lo[0] < -1e-9:
        raise ValueError("axisymmetric regions must have x = r >= 0")
    ctr = 0.5 * (lo + hi)
    if axi:
        ctr[0] = 0.0
    R0 = float(np.max(np.linalg.norm(allpts - ctr, axis=1)))
    R = outer_factor * R0
    L = float(np.linalg.norm(hi - lo))

    # ---- automatic sizes per region: thickness (2A/P) and gap to the nearest other solid
    mats = [mm.resolve(r.get("material"), dim=2) for r in regions]
    solid = [not (m.kind == "air" or (m.linear and m.mu_r == 1.0 and not m.is_magnet)) for m in mats]
    hreg = []
    for i, (o, holes) in enumerate(polys):
        a, per = _poly_area_perim(o)
        for h in holes:
            ah, ph = _poly_area_perim(h)
            a -= ah
            per += ph
        t = 2 * a / per
        gap = math.inf
        for j, (o2, _) in enumerate(polys):
            if j != i and solid[j]:
                g = _poly_gap(o, o2)
                if g > 1e-9:
                    gap = min(gap, g)
        if mats[i].kind == "iron" or (mats[i].linear and mats[i].mu_r > 1.5 and not mats[i].is_magnet):
            h = t / 3.0
        elif mats[i].is_magnet:
            h = t / 4.0
        else:
            h = t / 2.0
        h = min(h, gap / 2.5, L / 25.0)
        if mesh_size:
            h = min(h, float(mesh_size))
        hreg.append(max(h * refine, 1e-4 * L))
    h_near = min(hreg)
    h_far = R / 6.0

    gmsh.initialize(interruptible=False)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.option.setNumber("General.NumThreads", os.cpu_count() or 4)
        gmsh.model.add("anvil_mag2d")
        occ = gmsh.model.occ
        surf_in = []
        for o, holes in polys:
            loops = []
            for ring in [o] + holes:
                pt = [occ.addPoint(x, y, 0) for x, y in ring]
                ln = [occ.addLine(pt[k], pt[(k + 1) % len(pt)]) for k in range(len(pt))]
                loops.append(occ.addCurveLoop(ln))
            surf_in.append(occ.addPlaneSurface(loops))
        if axi:
            pa = occ.addPoint(0, ctr[1] - R, 0)
            pc = occ.addPoint(0, ctr[1], 0)
            pb = occ.addPoint(0, ctr[1] + R, 0)
            pm = occ.addPoint(R, ctr[1], 0)
            arc1 = occ.addCircleArc(pa, pc, pm)        # two quarter arcs: a 180 deg arc is ambiguous
            arc2 = occ.addCircleArc(pm, pc, pb)
            ax = occ.addLine(pb, pa)
            outer_s = occ.addPlaneSurface([occ.addCurveLoop([arc1, arc2, ax])])
            occ.remove([(0, pc)])
        else:
            outer_s = occ.addDisk(ctr[0], ctr[1], 0, R, R)
        out, omap = occ.fragment([(2, s) for s in surf_in], [(2, outer_s)])
        occ.synchronize()

        owner = {}
        for i in range(len(regions)):
            for d, t in omap[i]:
                owner[t] = i                    # later regions win on overlap
        all_s = [t for d, t in gmsh.model.getEntities(2)]
        air_s = [t for t in all_s if t not in owner]

        # ---- boundary classification
        outer_curves, axis_curves = [], []
        for d, c in gmsh.model.getEntities(1):
            xmin, ymin, _, xmax, ymax, _ = gmsh.model.getBoundingBox(1, c)
            if axi and xmax < 1e-9 * max(R, 1):
                axis_curves.append(c)
                continue
            # curve on the outer circle?
            pts = gmsh.model.getValue(1, c, [gmsh.model.getParametrizationBounds(1, c)[0][0] * 0.5
                                             + gmsh.model.getParametrizationBounds(1, c)[1][0] * 0.5])
            rr = math.hypot(pts[0] - ctr[0], pts[1] - ctr[1])
            if abs(rr - R) < 1e-6 * R and (xmax - xmin) + (ymax - ymin) > 1e-3 * R:
                outer_curves.append(c)

        # ---- size fields
        f = gmsh.model.mesh.field
        fields = []
        reg_curves = {}
        for t, i in owner.items():
            bnd = gmsh.model.getBoundary([(2, t)], oriented=False)
            reg_curves.setdefault(i, set()).update(abs(c) for _, c in bnd)
            fc = f.add("Constant")
            f.setNumber(fc, "VIn", hreg[i])
            f.setNumber(fc, "VOut", 1e22)
            f.setNumbers(fc, "SurfacesList", [t])
            f.setNumber(fc, "IncludeBoundary", 1)
            fields.append(fc)
        solid_curves = sorted(set().union(*[reg_curves[i] for i in reg_curves if solid[i]] or [set()]))
        if not solid_curves:
            solid_curves = sorted(set().union(*reg_curves.values()))
        fd = f.add("Distance")
        f.setNumbers(fd, "CurvesList", solid_curves)
        f.setNumber(fd, "Sampling", 200)
        fm = f.add("Threshold")
        f.setNumber(fm, "InField", fd)
        f.setNumber(fm, "SizeMin", 1.5 * h_near)
        f.setNumber(fm, "SizeMax", h_far)
        f.setNumber(fm, "DistMin", 0.0)
        f.setNumber(fm, "DistMax", (h_far - 1.5 * h_near) / 0.25)
        fields.append(fm)
        # every region boundary keeps its own size in the adjacent air too (gap resolution)
        for i, cs in reg_curves.items():
            fdi = f.add("Distance")
            f.setNumbers(fdi, "CurvesList", sorted(cs))
            f.setNumber(fdi, "Sampling", 100)
            fti = f.add("Threshold")
            f.setNumber(fti, "InField", fdi)
            f.setNumber(fti, "SizeMin", hreg[i])
            f.setNumber(fti, "SizeMax", h_far)
            f.setNumber(fti, "DistMin", 0.0)
            f.setNumber(fti, "DistMax", max(h_far - hreg[i], 0.0) / 0.3)
            fields.append(fti)
        fmin = f.add("Min")
        f.setNumbers(fmin, "FieldsList", fields)
        f.setAsBackgroundMesh(fmin)
        gmsh.option.setNumber("Mesh.MeshSizeExtendFromBoundary", 0)
        gmsh.option.setNumber("Mesh.MeshSizeFromPoints", 0)
        gmsh.option.setNumber("Mesh.MeshSizeFromCurvature", 0)
        gmsh.option.setNumber("Mesh.Algorithm", 6)
        gmsh.option.setNumber("Mesh.ElementOrder", 2)
        gmsh.option.setNumber("Mesh.SecondOrderLinear", 1)
        if progress:
            progress(0.05, "meshing")
        gmsh.model.mesh.generate(2)

        tags, xyz, _ = gmsh.model.mesh.getNodes()
        idx = np.full(int(tags.max()) + 1, -1, np.int64)
        idx[tags.astype(np.int64)] = np.arange(len(tags))
        nodes = xyz.reshape(-1, 3)[:, :2].copy()
        tris, treg = [], []
        for t in all_s:
            et, _, enodes = gmsh.model.mesh.getElements(2, t)
            for k, typ in enumerate(et):
                if typ != 9:
                    raise RuntimeError(f"unexpected 2D element type {typ}")
                c = idx[enodes[k].astype(np.int64)].reshape(-1, 6)
                tris.append(c)
                treg.append(np.full(len(c), owner.get(t, -1), np.int64))
        tris = np.vstack(tris)
        treg = np.concatenate(treg)
        bl = []
        for c in outer_curves:
            et, _, enodes = gmsh.model.mesh.getElements(1, c)
            for k, typ in enumerate(et):
                bl.append(idx[enodes[k].astype(np.int64)].reshape(-1, 3))
        outer_edges = np.vstack(bl) if bl else np.zeros((0, 3), np.int64)
        axis_nodes = []
        for c in axis_curves:
            nt, _, _ = gmsh.model.mesh.getNodes(1, c, includeBoundary=True)
            axis_nodes.append(idx[nt.astype(np.int64)])
        axis_nodes = np.unique(np.concatenate(axis_nodes)) if axis_nodes else np.zeros(0, np.int64)
    finally:
        gmsh.finalize()

    # drop unused nodes (gmsh may keep geometry points)
    used = np.zeros(len(nodes), bool)
    used[tris.ravel()] = True
    remap = np.cumsum(used) - 1
    nodes = nodes[used]
    tris = remap[tris]
    outer_edges = remap[outer_edges]
    axis_nodes = remap[axis_nodes[used[axis_nodes]]] if len(axis_nodes) else axis_nodes
    # make every triangle counter-clockwise (positive Jacobian)
    p = nodes[tris[:, :3]]
    det = (p[:, 1, 0] - p[:, 0, 0]) * (p[:, 2, 1] - p[:, 0, 1]) - (p[:, 2, 0] - p[:, 0, 0]) * (p[:, 1, 1] - p[:, 0, 1])
    neg = det < 0
    if neg.any():
        tris[neg] = tris[neg][:, [0, 2, 1, 5, 4, 3]]
    return dict(nodes=nodes, tris=tris, treg=treg, outer_edges=outer_edges, axis_nodes=axis_nodes,
                R=R, ctr=ctr, mats=mats, solid=solid, hreg=hreg)


# ----------------------------------------------------------------------------- FE operators
class _Ops:
    """Per-quadrature-point B operators: B_q = sum_k G[e,q,:,k] a[tris[e,k]],  weights W[e,q] (m^3)."""

    def __init__(self, nodes_m, tris, axi, depth_m):
        xi, w = _Q12 if axi else _Q6
        N, dN = _p2_shape(xi)
        P = nodes_m[tris[:, :3]]                                  # (E,3,2)
        J = np.stack([P[:, 1] - P[:, 0], P[:, 2] - P[:, 0]], axis=2)   # (E,2,2) cols = d x/d xi
        det = J[:, 0, 0] * J[:, 1, 1] - J[:, 0, 1] * J[:, 1, 0]
        Jinv = np.empty_like(J)
        Jinv[:, 0, 0] = J[:, 1, 1] / det
        Jinv[:, 1, 1] = J[:, 0, 0] / det
        Jinv[:, 0, 1] = -J[:, 0, 1] / det
        Jinv[:, 1, 0] = -J[:, 1, 0] / det
        # physical gradient dN/dx = dN/dxi . Jinv
        grad = np.einsum("qka,eab->eqkb", dN, Jinv)                 # (E,Q,6,2)
        xq = np.einsum("qk,ekd->eqd", N, nodes_m[tris])             # (E,Q,2)
        G = np.empty(grad.shape[:3] + (2,))
        if axi:
            r = xq[..., 0]
            G[..., 0] = -grad[..., 1]
            G[..., 1] = grad[..., 0] + N[None, :, :] / r[..., None]
            W = np.abs(det)[:, None] * w[None, :] * 2 * np.pi * r
        else:
            G[..., 0] = grad[..., 1]
            G[..., 1] = -grad[..., 0]
            W = np.abs(det)[:, None] * w[None, :] * depth_m * np.ones_like(xq[..., 0])
        self.G = np.ascontiguousarray(np.swapaxes(G, 2, 3))         # (E,Q,2,6)
        self.grad = grad
        self.W = W
        self.xq = xq
        self.N = N
        self.tris = tris
        E = len(tris)
        self.rows = np.repeat(tris, 6, axis=1).ravel()
        self.cols = np.tile(tris, (1, 6)).ravel()

    def B(self, a):
        return np.einsum("eqdk,ek->eqd", self.G, a[self.tris])


def _laplace_weight(nodes, tris, mask_elems, fixed_nodes, fixed_vals, nn):
    """P2 Laplace solve on the elements in mask_elems (plain x-y Laplacian, per-element affine)."""
    t = tris[mask_elems]
    xi, w = _Q6
    _, dN = _p2_shape(xi)
    P = nodes[t[:, :3]]
    J = np.stack([P[:, 1] - P[:, 0], P[:, 2] - P[:, 0]], axis=2)
    det = J[:, 0, 0] * J[:, 1, 1] - J[:, 0, 1] * J[:, 1, 0]
    Jinv = np.linalg.inv(J)
    g = np.einsum("qka,eab->eqkb", dN, Jinv)
    Ke = np.einsum("eqib,eqjb,q,e->eij", g, g, w, np.abs(det))
    K = sp.csr_matrix((Ke.ravel(), (np.repeat(t, 6, axis=1).ravel(), np.tile(t, (1, 6)).ravel())), shape=(nn, nn))
    val = np.zeros(nn)
    val[fixed_nodes] = fixed_vals
    active = np.zeros(nn, bool)
    active[t.ravel()] = True
    free = active.copy()
    free[fixed_nodes] = False
    fi = np.flatnonzero(free)
    if len(fi):
        rhs = -(K[fi] @ val)
        val[fi] = _spsolve(K[fi][:, fi].tocsr(), rhs)
    return val


def _spsolve(K, b):
    try:
        import pypardiso
        x = pypardiso.spsolve(K.tocsr(), b)
        if np.all(np.isfinite(x)):
            return x
    except Exception:
        pass
    from scipy.sparse.linalg import spsolve
    return spsolve(K.tocsc(), b)


def _line_search(g_of, g0, eta=0.5, max_eval=12):
    """Step length for a convex energy along a descent direction: g(alpha) = R(x + alpha d).d is
    increasing; accept alpha = 1 if |g(1)| <= eta |g(0)|, else Illinois regula falsi on the root
    of g (extrapolating up to alpha = 8 if the step is too short)."""
    a0, ga = 0.0, g0
    a1 = 1.0
    g1 = g_of(a1)
    n = 1
    if abs(g1) <= eta * abs(g0):
        return a1, n
    while g1 < 0 and a1 < 8 and n < max_eval:          # too short: expand
        a0, ga = a1, g1
        a1 *= 2
        g1 = g_of(a1)
        n += 1
        if abs(g1) <= eta * abs(g0):
            return a1, n
    if g1 < 0:
        return a1, n
    lo, glo, hi, ghi = a0, ga, a1, g1
    side = 0
    a = hi
    while n < max_eval:
        a = (lo * ghi - hi * glo) / (ghi - glo)
        ga_ = g_of(a)
        n += 1
        if abs(ga_) <= eta * abs(g0):
            return a, n
        if ga_ > 0:
            hi, ghi = a, ga_
            if side == 1:
                glo *= 0.5
            side = 1
        else:
            lo, glo = a, ga_
            if side == -1:
                ghi *= 0.5
            side = -1
    return a, n


class SPDSolver:
    """Repeated solves with symmetric positive-definite matrices of one sparsity pattern
    (Newton tangents): MKL Pardiso Cholesky (mtype 2), symbolic analysis done once.
    Falls back to general Pardiso / scipy if Cholesky fails."""

    def __init__(self):
        self._ps = None
        self._pat = None
        self._broken = False
        self.n_factor = 0

    def solve(self, K, b):
        K = K.tocsr()
        U = sp.triu(K, format="csr")
        U.sort_indices()
        U.sum_duplicates()
        return self.solve_upper(U, b, K)

    def solve_upper(self, U, b, K=None):
        """Solve with the upper triangle U (CSR, sorted) of a symmetric matrix."""
        if not self._broken:
            try:
                import pypardiso
                if self._ps is None:
                    self._ps = pypardiso.PyPardisoSolver(mtype=2)
                same = (self._pat is not None and np.array_equal(self._pat[0], U.indptr)
                        and np.array_equal(self._pat[1], U.indices))
                self._ps.set_phase(23 if same else 13)
                x = self._ps._call_pardiso(U, np.asfortranarray(b, dtype=np.float64))
                if np.all(np.isfinite(x)):
                    self.n_factor += 1
                    self._pat = (U.indptr.copy(), U.indices.copy())
                    return np.asarray(x).ravel()
            except Exception:
                pass
            self._broken = True
            self.free()
        if K is None:
            K = (U + U.T - sp.diags(U.diagonal())).tocsr()
        return _spsolve(K, b)

    def free(self):
        if self._ps is not None:
            try:
                self._ps.free_memory(everything=True)
            except Exception:
                pass
        self._ps = None
        self._pat = None


# ----------------------------------------------------------------------------- flux lines
def _contours(nodes, subtris, f, nlev):
    fmin, fmax = float(f.min()), float(f.max())
    if not fmax > fmin:
        return []
    levels = fmin + (fmax - fmin) * (np.arange(nlev) + 0.5) / nlev
    lines = []
    for lev in levels:
        s = np.sign(f[subtris] - lev)
        s[s == 0] = 1
        cross = ~((s[:, 0] == s[:, 1]) & (s[:, 1] == s[:, 2]))
        T = subtris[cross]
        if len(T) == 0:
            continue
        segs = []
        for tri in T:
            pts = []
            for a, b in ((tri[0], tri[1]), (tri[1], tri[2]), (tri[2], tri[0])):
                fa, fb = f[a] - lev, f[b] - lev
                if (fa < 0) != (fb < 0):
                    key = (min(a, b), max(a, b))
                    pts.append(key)
            if len(pts) == 2:
                segs.append(pts)
        # chain segments through shared edge keys
        adj = {}
        for k, (p, q) in enumerate(segs):
            adj.setdefault(p, []).append(k)
            adj.setdefault(q, []).append(k)
        used = np.zeros(len(segs), bool)

        def pt(key):
            a, b = key
            fa, fb = f[a] - lev, f[b] - lev
            t = fa / (fa - fb)
            return (1 - t) * nodes[a] + t * nodes[b]

        for k0 in range(len(segs)):
            if used[k0]:
                continue
            used[k0] = True
            chain = list(segs[k0])
            for direction in (0, 1):
                while True:
                    end = chain[-1] if direction == 0 else chain[0]
                    nxt = [k for k in adj.get(end, []) if not used[k]]
                    if not nxt:
                        break
                    k = nxt[0]
                    used[k] = True
                    p, q = segs[k]
                    new = q if p == end else p
                    if direction == 0:
                        chain.append(new)
                    else:
                        chain.insert(0, new)
            lines.append(np.array([pt(c) for c in chain], np.float32))
    return lines


# ----------------------------------------------------------------------------- main entry
def solve_magnetostatic_2d(regions, problem="planar", depth=1.0, force_groups=(), mesh_size=None,
                           progress=None, *, refine=1.0, outer_factor=5.0, tol=1e-8, max_iter=60,
                           flux_lines=24):
    """2D magnetostatic solve.  See module docstring / docs/fea_magnetic.md.

    regions: [{"outer": [[x, y], ...] mm, "holes": [[[x, y], ...], ...], "material": {...}}, ...]
        Anything not covered by a region is air.  Regions must not overlap (later ones win).
        2D magnet "direction" is [x, y] (axisymmetric: [r, z]).
    problem: "planar" (depth in mm, forces scale with it) or "axisymmetric" (x = r >= 0, y = z).
    force_groups: list of lists of region indices; one force [Fx, Fy] (N) per group.
    mesh_size: optional cap (mm) on the element size inside regions; automatic sizes (thickness/3,
        gap/2.5) still apply.  refine: multiply every automatic size (0.5 = twice finer).
    """
    t0 = time.perf_counter()
    axi = str(problem).lower().startswith("axi")
    if not regions:
        raise ValueError("no regions")
    msh = _build_mesh(regions, axi, mesh_size, refine, outer_factor, progress)
    t_mesh = time.perf_counter() - t0
    nodes, tris, treg = msh["nodes"], msh["tris"], msh["treg"]
    mats = msh["mats"]
    nn, E = len(nodes), len(tris)
    nodes_m = nodes * 1e-3
    depth_m = float(depth) * 1e-3
    ops = _Ops(nodes_m, tris, axi, depth_m)
    Q = ops.W.shape[1]

    # material groups: element sets per region (air = -1)
    groups = []
    hc_q = np.zeros((E, 2))
    for i, m in enumerate(mats):
        el = np.flatnonzero(treg == i)
        if len(el) == 0:
            continue
        hc = m.hc_vector(2)
        hc_q[el] = hc
        groups.append((el, m, hc))
    el_air = np.flatnonzero(treg < 0)
    air = mm.resolve({"kind": "air"})
    if len(el_air):
        groups.append((el_air, air, np.zeros(2)))
    nonlinear = any(not m.linear for _, m, _ in groups)

    # Robin (asymptotic) boundary on the outer circle: int nu0/R A v dS
    R_m = msh["R"] * 1e-3
    oe = msh["outer_edges"]
    if len(oe):
        gx = np.array([-np.sqrt(3 / 5), 0.0, np.sqrt(3 / 5)])
        gw = np.array([5 / 9, 8 / 9, 5 / 9])
        s = 0.5 * (gx + 1)
        Nl = np.stack([(1 - s) * (1 - 2 * s), s * (2 * s - 1), 4 * s * (1 - s)], axis=1)   # gmsh line3: v0 v1 mid
        P = nodes_m[oe]
        ln = np.linalg.norm(P[:, 1] - P[:, 0], axis=1)
        xq = np.einsum("qk,ekd->eqd", Nl, P)
        meas = (2 * np.pi * xq[..., 0]) if axi else np.full(xq.shape[:2], depth_m)
        Me = np.einsum("qi,qj,q,eq,e->eij", Nl, Nl, 0.5 * gw, meas, ln) * (mm.NU0 / R_m)
        Kr = sp.csr_matrix((Me.ravel(), (np.repeat(oe, 3, axis=1).ravel(), np.tile(oe, (1, 3)).ravel())),
                           shape=(nn, nn))
    else:
        Kr = sp.csr_matrix((nn, nn))
    fixed = np.zeros(nn, bool)
    if axi:
        fixed[msh["axis_nodes"]] = True
    free = np.flatnonzero(~fixed)

    def evaluate(a, want_tangent=True):
        """Energy, residual and (optionally) tangent at A = a."""
        Bq = ops.B(a)                                   # (E,Q,2)
        Hq = np.empty_like(Bq)
        energy = 0.5 * a @ (Kr @ a)
        Dq = np.empty((E, Q, 2, 2)) if want_tangent else None
        for el, m, hc in groups:
            Bv = Bq[el].reshape(-1, 2)
            H, nus, nud = m.h_of_b(Bv, hc)
            Hq[el] = H.reshape(len(el), Q, 2)
            energy += float((m.energy_b(Bv, hc).reshape(len(el), Q) * ops.W[el]).sum())
            if want_tangent:
                Bm = np.sqrt(np.einsum("ij,ij->i", Bv, Bv))
                bh = np.where(Bm[:, None] > 1e-12, Bv / np.maximum(Bm, 1e-300)[:, None], 0.0)
                D = nus[:, None, None] * np.eye(2)[None] + (nud - nus)[:, None, None] * np.einsum("ij,ik->ijk", bh, bh)
                Dq[el] = D.reshape(len(el), Q, 2, 2)
        re = np.einsum("eqdk,eqd,eq->ek", ops.G, Hq, ops.W)
        res = np.bincount(tris.ravel(), re.ravel(), minlength=nn) + Kr @ a
        K = None
        if want_tangent:
            DG = np.einsum("eqdf,eqfj->eqdj", Dq, ops.G) * ops.W[..., None, None]
            Ke = np.einsum("eqdi,eqdj->eij", ops.G, DG, optimize=True)
            K = sp.csr_matrix((Ke.ravel(), (ops.rows, ops.cols)), shape=(nn, nn)) + Kr
        return energy, res, K, Bq

    if progress:
        progress(0.15, f"solving ({nn} dofs)")
    a = np.zeros(nn)
    t1 = time.perf_counter()
    it = 0
    history = []
    alphas = []
    converged = False
    Pi, res, K, Bq = evaluate(a)
    lin = SPDSolver()
    for it in range(1, max_iter + 1):
        Kf = K[free][:, free].tocsr()
        d = np.zeros(nn)
        d[free] = lin.solve(Kf, -res[free])
        slope = float(res[free] @ d[free])              # directional derivative (< 0)
        alpha = 1.0
        if nonlinear and slope < 0:
            alpha, _ = _line_search(lambda al: float(evaluate(a + al * d, want_tangent=False)[1][free] @ d[free]), slope)
        alphas.append(alpha)
        a = a + alpha * d
        rel = alpha * np.linalg.norm(d) / max(np.linalg.norm(a), 1e-300)
        history.append(rel)
        if progress:
            progress(0.15 + 0.6 * min(1.0, it / 12), f"newton {it}: |da|/|a| = {rel:.2e}")
        if not nonlinear:
            converged = True
            Pi, res, K, Bq = evaluate(a, want_tangent=False)
            break
        Pi, res, K, Bq = evaluate(a)
        if rel < tol:
            converged = True
            break
    lin.free()
    t_solve = time.perf_counter() - t1

    # ------------------------------------------------------------------ forces (weighted stress tensor)
    t2 = time.perf_counter()
    airlike = np.zeros(E, bool)
    airlike[el_air] = True
    for i, m in enumerate(mats):
        if not msh["solid"][i]:
            airlike[treg == i] = True
    forces = []
    Bair = Bq[airlike]                                     # (Ea,Q,2)
    T = mm.NU0 * (np.einsum("eqi,eqj->eqij", Bair, Bair)
                  - 0.5 * np.einsum("eqk,eqk->eq", Bair, Bair)[..., None, None] * np.eye(2))
    solid_nodes = {}
    for i in range(len(mats)):
        if msh["solid"][i]:
            solid_nodes[i] = np.unique(tris[treg == i].ravel())
    outer_nodes = np.unique(oe.ravel()) if len(oe) else np.zeros(0, np.int64)
    for grp in force_groups:
        grp = [int(g) for g in grp]
        one = np.unique(np.concatenate([solid_nodes.get(i, tris[treg == i].ravel()) for i in grp])) \
            if grp else np.zeros(0, np.int64)
        zero = [solid_nodes[i] for i in solid_nodes if i not in grp] + [outer_nodes]
        zero = np.setdiff1d(np.unique(np.concatenate(zero)), one) if zero else np.zeros(0, np.int64)
        fixed_n = np.r_[one, zero]
        vals = np.r_[np.ones(len(one)), np.zeros(len(zero))]
        g = _laplace_weight(nodes_m, tris, airlike, fixed_n, vals, nn)
        gq = np.einsum("eqkd,ek->eqd", ops.grad[airlike], g[tris[airlike]])   # (Ea,Q,2)
        F = -np.einsum("eqij,eqj,eq->i", T, gq, ops.W[airlike])
        if axi:
            F[0] = 0.0                                     # net radial force vanishes by symmetry
        forces.append([float(F[0]), float(F[1])])
    t_force = time.perf_counter() - t2

    # ------------------------------------------------------------------ outputs
    Bm_q = np.sqrt(np.einsum("eqd,eqd->eq", Bq, Bq))
    energy = 0.0
    for el, m, hc in groups:
        if m.is_magnet:
            continue
        Bv = Bq[el].reshape(-1, 2)
        energy += float((m.energy_b(Bv, np.zeros(2)).reshape(len(el), Q) * ops.W[el]).sum())
    # display: 4 linear sub-triangles per element, B at sub-triangle centroids
    sub = tris[:, _SUB].reshape(-1, 3)
    subreg = np.repeat(treg, 4)
    cent_ref = np.array([[1 / 6, 1 / 6], [2 / 3, 1 / 6], [1 / 6, 2 / 3], [1 / 3, 1 / 3]])
    Nc, dNc = _p2_shape(cent_ref)
    P = nodes_m[tris[:, :3]]
    J = np.stack([P[:, 1] - P[:, 0], P[:, 2] - P[:, 0]], axis=2)
    gradc = np.einsum("qka,eab->eqkb", dNc, np.linalg.inv(J))
    ae = a[tris]
    dA = np.einsum("eqkb,ek->eqb", gradc, ae)
    if axi:
        rc = np.einsum("qk,ek->eq", Nc, nodes_m[tris][..., 0])
        Ac = np.einsum("qk,ek->eq", Nc, ae)
        Bsub = np.stack([-dA[..., 1], dA[..., 0] + Ac / rc], axis=2)
    else:
        Bsub = np.stack([dA[..., 1], -dA[..., 0]], axis=2)
    Bsub = Bsub.reshape(-1, 2)
    # nodal |B|: area-weighted average of sub-triangle values
    sa = np.repeat(np.abs(np.linalg.det(J)) / 8.0, 4)
    bm_sub = np.linalg.norm(Bsub, axis=1)
    acc = np.bincount(sub.ravel(), np.repeat(bm_sub * sa, 3), minlength=nn)
    wsum = np.bincount(sub.ravel(), np.repeat(sa, 3), minlength=nn)
    Bnod = acc / np.maximum(wsum, 1e-300)
    flux_fun = a * nodes_m[:, 0] if axi else a
    lines = _contours(nodes, sub, flux_fun, flux_lines) if flux_lines else []

    region_stats = []
    for i, m in enumerate(mats):
        el = treg == i
        if not el.any():
            region_stats.append(None)
            continue
        bq = Bm_q[el]
        w = ops.W[el]
        st = {"name": m.name, "kind": m.kind, "max_B": float(bq.max()),
              "mean_B": float((bq * w).sum() / w.sum())}
        if m.kind == "iron" and m.curve is not None:
            st["frac_above_curve_end"] = float((w * (bq > m.curve.Bmax)).sum() / w.sum())
        region_stats.append(st)
    warnings = []
    if not converged:
        warnings.append(f"nonlinear solve did not converge in {max_iter} iterations (last |da|/|a| = {history[-1]:.2e})")
    for i, st in enumerate(region_stats):
        if st and st.get("frac_above_curve_end", 0) > 0.01:
            warnings.append(f"region {i} ({st['name']}): {100 * st['frac_above_curve_end']:.1f}% of its area is above "
                            f"the last B-H point; extrapolated with mu0 slope")

    return {
        "forces": forces,
        "energy": energy,
        "mesh": {"nodes": nodes.astype(np.float32), "tris": sub.astype(np.int32), "region": subreg.astype(np.int32)},
        "B": Bsub.astype(np.float32),
        "Bmag_nodal": Bnod.astype(np.float32),
        "A": a.astype(np.float32),
        "flux_lines": lines,
        "region_stats": region_stats,
        "dofs": int(len(free)),
        "elements": int(E),
        "newton_iters": int(it),
        "converged": bool(converged),
        "residual_history": [float(h) for h in history],
        "line_search_alpha": [float(x) for x in alphas],
        "warnings": warnings,
        "timings": {"mesh": t_mesh, "solve": t_solve, "forces": t_force, "total": time.perf_counter() - t0},
        "outer_radius_mm": float(msh["R"]),
    }
