"""Linear-elastic structural FEA, modal analysis and steady-state thermal conduction on tet meshes.

Element: quadratic 10-node tetrahedron (tet10, default) or linear tet4, isotropic material per body.
Units (Anvil contract): mm, N, MPa, s; density kg/m^3 (converted to t/mm^3 internally), g in m/s^2.

    solve_static(mesh, materials, fixtures, loads, progress=None) -> dict
    solve_modal(mesh, materials, fixtures, n_modes=6, progress=None) -> dict
    solve_thermal(mesh, materials, bcs, progress=None) -> dict

Everything is vectorised over elements (chunked); the linear systems are solved with MKL PARDISO
(symmetric positive definite, upper triangle) through pypardiso's ctypes binding, with scipy fallback.

Constraints are applied exactly (no penalty): every constrained node gets a local frame; fixed / prescribed
components and slider normals become eliminated local dofs.  Sliders work on any face (planar faces give a
plane-roller, curved faces a frictionless support whose normal follows the face).
"""
from __future__ import annotations

import time

import numpy as np
import scipy.sparse as sp

from .mesh import VolumeMesh, linear_display_tris

# ====================================================================================== quadrature
_A4 = (5.0 - np.sqrt(5.0)) / 20.0
_B4 = (5.0 + 3.0 * np.sqrt(5.0)) / 20.0
TET4_PTS = np.array([[_A4, _A4, _A4], [_B4, _A4, _A4], [_A4, _B4, _A4], [_A4, _A4, _B4]])
TET4_W = np.full(4, 1.0 / 24.0)


def _tet14():
    a, wa = 0.0927352503108912264, 0.0734930431163619495
    b, wb = 0.3108859192633006097, 0.1126879257180158508
    c, wc = 0.0455037041256496494, 0.0425460207770814664
    pts, w = [], []
    for v, wv in ((a, wa), (b, wb)):
        q = 1.0 - 3.0 * v
        for p in ([v, v, v], [q, v, v], [v, q, v], [v, v, q]):
            pts.append(p)
            w.append(wv)
    d = 0.5 - c
    for p in ([c, c, d], [c, d, c], [d, c, c], [c, d, d], [d, c, d], [d, d, c]):
        pts.append(p)
        w.append(wc)
    return np.array(pts), np.array(w) / 6.0


TET14_PTS, TET14_W = _tet14()
TET1_PTS, TET1_W = np.array([[0.25, 0.25, 0.25]]), np.array([1.0 / 6.0])


def _tri7():
    a1, b1, w1 = 0.059715871789770, 0.470142064105115, 0.132394152788506
    a2, b2, w2 = 0.797426985353087, 0.101286507323456, 0.125939180544827
    pts = [[1 / 3, 1 / 3]]
    w = [0.225]
    for a, b, wv in ((a1, b1, w1), (a2, b2, w2)):
        # barycentric (a, b, b) permutations -> (r, s) = (L1, L2)
        for l0, l1, l2 in ((a, b, b), (b, a, b), (b, b, a)):
            pts.append([l1, l2])
            w.append(wv)
    return np.array(pts), np.array(w) / 2.0


TRI7_PTS, TRI7_W = _tri7()

# reference coordinates of element nodes (Anvil order, see mesh.py)
TET10_NODES = np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0], [0, 0, 1],
                        [.5, 0, 0], [.5, .5, 0], [0, .5, 0], [0, 0, .5], [.5, 0, .5], [0, .5, .5]], dtype=float)
TRI6_NODES = np.array([[0, 0], [1, 0], [0, 1], [.5, 0], [.5, .5], [0, .5]], dtype=float)
_TET_EDGES = [(0, 1), (1, 2), (2, 0), (0, 3), (1, 3), (2, 3)]
_TRI_EDGES = [(0, 1), (1, 2), (2, 0)]


# ==================================================================================== shape functions
def tet_shape(order, pts):
    """N (P,n), dN/dxi (P,n,3) at reference points pts (P,3)."""
    pts = np.atleast_2d(pts).astype(float)
    P = len(pts)
    L = np.column_stack([1.0 - pts.sum(axis=1), pts])                       # (P,4)
    dL = np.array([[-1.0, -1.0, -1.0], [1, 0, 0], [0, 1, 0], [0, 0, 1]])  # (4,3)
    if order == 1:
        return L, np.broadcast_to(dL, (P, 4, 3)).copy()
    N = np.zeros((P, 10))
    dN = np.zeros((P, 10, 3))
    for i in range(4):
        N[:, i] = L[:, i] * (2 * L[:, i] - 1)
        dN[:, i] = (4 * L[:, i] - 1)[:, None] * dL[i]
    for k, (i, j) in enumerate(_TET_EDGES):
        N[:, 4 + k] = 4 * L[:, i] * L[:, j]
        dN[:, 4 + k] = 4 * (L[:, i, None] * dL[j] + L[:, j, None] * dL[i])
    return N, dN


def _tet10_dN(p):
    return tet_shape(2, np.asarray(p, float).reshape(1, 3))[1][0]


def tri_shape(order, pts):
    """N (P,n), dN/d(r,s) (P,n,2)."""
    pts = np.atleast_2d(pts).astype(float)
    P = len(pts)
    L = np.column_stack([1.0 - pts.sum(axis=1), pts])
    dL = np.array([[-1.0, -1.0], [1, 0], [0, 1]])
    if order == 1:
        return L, np.broadcast_to(dL, (P, 3, 2)).copy()
    N = np.zeros((P, 6))
    dN = np.zeros((P, 6, 2))
    for i in range(3):
        N[:, i] = L[:, i] * (2 * L[:, i] - 1)
        dN[:, i] = (4 * L[:, i] - 1)[:, None] * dL[i]
    for k, (i, j) in enumerate(_TRI_EDGES):
        N[:, 3 + k] = 4 * L[:, i] * L[:, j]
        dN[:, 3 + k] = 4 * (L[:, i, None] * dL[j] + L[:, j, None] * dL[i])
    return N, dN


def _jac(X, dN):
    """X (m,n,3), dN (n,3) -> detJ (m,), G = dN/dx (m,n,3)."""
    J = np.einsum("mai,aj->mij", X, dN)
    a, b, c = J[:, 0], J[:, 1], J[:, 2]
    # explicit 3x3 inverse (rows of J are a, b, c)
    c0 = np.cross(b, c)
    c1 = np.cross(c, a)
    c2 = np.cross(a, b)
    det = np.einsum("ij,ij->i", a, c0)
    inv = np.stack([c0, c1, c2], axis=2) / det[:, None, None]      # inv[:, j, i] layout -> (J^-1)
    # J^-1 = [c0 c1 c2] / det as columns; G[a,i] = sum_j dN[a,j] Jinv[j,i]
    G = np.einsum("aj,mji->mai", dN, inv)
    return det, G


# ======================================================================================== materials
def _mat_arrays(mesh: VolumeMesh, materials):
    nb = mesh.n_bodies
    if len(materials) < nb:
        raise ValueError(f"{nb} bodies but only {len(materials)} materials")
    E = np.array([float(materials[b]["E"]) for b in range(nb)])
    nu = np.array([float(materials[b].get("nu", 0.3)) for b in range(nb)])
    rho = np.array([float(materials[b].get("density", 0.0) or 0.0) for b in range(nb)])
    if np.any(E <= 0) or np.any(nu <= -1) or np.any(nu >= 0.5):
        raise ValueError("materials need E > 0 and -1 < nu < 0.5")
    lam = E * nu / ((1 + nu) * (1 - 2 * nu))
    mu = E / (2 * (1 + nu))
    return E, nu, rho, lam, mu


# =================================================================================== element kernels
def _chunks(M, size):
    for s in range(0, M, size):
        yield slice(s, min(M, s + size))


def _quad(order):
    return (TET4_PTS, TET4_W) if order == 2 else (TET1_PTS, TET1_W)


def _ke_chunk(X, lam, mu, order):
    """Element stiffness (m, 3n, 3n), dof index 3*a + i."""
    # K_ai,bj = sum_g wd_g [lam G_ai G_bj + mu G_aj G_bi + mu delta_ij G_ak G_bk]; all three terms are
    # linear in P = sum_g wd_g G_g G_g^T (m,3n,3n), so build P with one batched matmul, then
    # transpose (i<->j) and trace it once.
    m, n = X.shape[0], X.shape[1]
    pts, w = _quad(order)
    _, dNs = tet_shape(order, pts)
    ng = len(w)
    Gs = np.empty((m, ng, 3 * n))
    Wd = np.empty((m, ng))
    for g in range(ng):
        det, G = _jac(X, dNs[g])
        Gs[:, g] = G.reshape(m, 3 * n)
        Wd[:, g] = w[g] * det
    P = np.matmul(Gs.transpose(0, 2, 1), Wd[:, :, None] * Gs)          # (m,3n,3n)
    P5 = P.reshape(m, n, 3, n, 3)
    S = P5[:, :, 0, :, 0] + P5[:, :, 1, :, 1] + P5[:, :, 2, :, 2]        # (m,n,n)
    Ke = P5.transpose(0, 1, 4, 3, 2) * mu[:, None, None, None, None]
    Ke += P5 * lam[:, None, None, None, None]
    for i in range(3):
        Ke[:, :, i, :, i] += S * mu[:, None, None]
    return Ke.reshape(m, 3 * n, 3 * n)


def _me_chunk(X, rho, order):
    """Scalar consistent mass (m, n, n): integral rho N_a N_b dV (rho per element)."""
    pts, w = (TET14_PTS, TET14_W)
    Ns, dNs = tet_shape(order, pts)
    m, n = X.shape[0], X.shape[1]
    Me = np.zeros((m, n, n))
    for g in range(len(w)):
        det, _ = _jac(X, dNs[g])
        Me += (w[g] * det * rho)[:, None, None] * np.outer(Ns[g], Ns[g])[None]
    return Me


def _volume_integral_N(X, order):
    """integral N_a dV per element (m, n) with the 14-point rule; also element volumes."""
    Ns, dNs = tet_shape(order, TET14_PTS)
    m, n = X.shape[0], X.shape[1]
    out = np.zeros((m, n))
    for g in range(len(TET14_W)):
        det, _ = _jac(X, dNs[g])
        out += (TET14_W[g] * det)[:, None] * Ns[g][None]
    return out


def _tri_quad(Xf, order):
    """Curved-triangle quadrature: N (P,n), nvec (k,P,3) = dX/dr x dX/ds * w (outward area vectors)."""
    Ns, dNs = tri_shape(order, TRI7_PTS)
    dr = np.einsum("kai,pa->kpi", Xf, dNs[:, :, 0])
    ds = np.einsum("kai,pa->kpi", Xf, dNs[:, :, 1])
    nv = np.cross(dr, ds) * TRI7_W[None, :, None]
    return Ns, nv


# ======================================================================================= linear solve
_MKL = None


def _mkl():
    """(pardiso function, pt ctype, pt numpy dtype), loaded once per process (pypardiso finds mkl_rt)."""
    global _MKL
    if _MKL is None:
        from pypardiso import PyPardisoSolver
        s = PyPardisoSolver()
        _MKL = (s._mkl_pardiso, s._pt_type[0], s._pt_type[1])
    return _MKL


class _Pardiso:
    """MKL PARDISO for a symmetric matrix given as upper-triangular CSR. Caches the factorization;
    call free() to release MKL's memory."""

    def __init__(self, A_upper: sp.csr_matrix, mtype=2, refine_steps=2):
        import ctypes
        self.ct = ctypes
        self.fn, self.pt_ctype, pt_np = _mkl()
        A = A_upper.tocsr()
        A.sort_indices()
        if A.dtype != np.float64:
            A = A.astype(np.float64)
        self.A = A
        self.n = A.shape[0]
        self.pt = np.zeros(64, dtype=pt_np)
        self.perm = np.zeros(0, dtype=np.int32)
        ip = self.iparm = np.zeros(64, dtype=np.int32)
        ip[0] = 1                  # use our iparm
        ip[1] = 2                  # METIS nested dissection (faster than the parallel variant here)
        ip[7] = refine_steps       # max iterative refinement steps
        ip[9] = 13 if mtype == 11 else 8
        ip[10] = 1 if mtype in (11, -2) else 0
        ip[12] = 1 if mtype in (11, -2) else 0
        ip[17] = -1                # report nnz(L)
        ip[34] = 0                 # 1-based indices
        self.mtype = mtype
        self.msglvl = 0
        self.ia = (A.indptr + 1).astype(np.int32)
        self.ja = (A.indices + 1).astype(np.int32)
        self._factored = False
        self._call(12, np.zeros((self.n, 1)))
        self._factored = True

    def _call(self, phase, b):
        ct = self.ct
        b = np.asfortranarray(b, dtype=np.float64)
        x = np.zeros_like(b)
        err = ct.c_int32(0)
        i32p = ct.POINTER(ct.c_int32)
        f64p = ct.POINTER(ct.c_double)
        self.fn(self.pt.ctypes.data_as(ct.POINTER(self.pt_ctype)), ct.byref(ct.c_int32(1)),
                ct.byref(ct.c_int32(1)), ct.byref(ct.c_int32(self.mtype)), ct.byref(ct.c_int32(phase)),
                ct.byref(ct.c_int32(self.n)), self.A.data.ctypes.data_as(f64p),
                self.ia.ctypes.data_as(i32p), self.ja.ctypes.data_as(i32p),
                self.perm.ctypes.data_as(i32p), ct.byref(ct.c_int32(1 if b.ndim == 1 else b.shape[1])),
                self.iparm.ctypes.data_as(i32p), ct.byref(ct.c_int32(self.msglvl)),
                b.ctypes.data_as(f64p), x.ctypes.data_as(f64p), ct.byref(err))
        if err.value != 0:
            if phase != -1:
                self.free()
            raise _SolverError(err.value)
        return x

    def solve(self, b):
        x = self._call(33, b.reshape(self.n, -1))
        return x.reshape(b.shape)

    @property
    def nnz_factor(self):
        return int(self.iparm[17])

    def free(self):
        if self.pt.any():
            try:
                self._call(-1, np.zeros((self.n, 1)))
            except Exception:
                pass
            self.pt[:] = 0


class _SolverError(RuntimeError):
    def __init__(self, code):
        super().__init__(f"PARDISO error {code}")
        self.code = code


class _ScipySolver:
    """Fallback when MKL is unavailable."""

    def __init__(self, A_upper):
        from scipy.sparse.linalg import splu
        A = _sym_full(A_upper).tocsc()
        self.lu = splu(A)
        self.nnz_factor = int(self.lu.L.nnz + self.lu.U.nnz)

    def solve(self, b):
        return self.lu.solve(b)

    def free(self):
        self.lu = None


def _factorize(A_upper, refine_steps=2):
    try:
        return _Pardiso(A_upper, mtype=2, refine_steps=refine_steps)
    except _SolverError as e:
        if e.code == -4:
            raise UnderConstrainedError("stiffness matrix is singular (zero pivot): the model is "
                                        "under-constrained or has disconnected/unsupported parts", []) from None
        raise
    except (ImportError, OSError):
        return _ScipySolver(A_upper)


def _sym_full(U):
    U = U.tocsr()
    return (U + sp.triu(U, k=1, format="csr").T).tocsr()


def _sym_matvec(U, x, d=None):
    """y = K x for symmetric K stored as its upper triangle U (pass d = U.diagonal() when repeating)."""
    if d is None:
        d = U.diagonal()
    return U @ x + U.T @ x - d * x


class UnderConstrainedError(ValueError):
    """Raised when fixtures leave rigid-body motion free (static) or the matrix is singular."""

    def __init__(self, msg, free_modes):
        super().__init__(msg)
        self.free_modes = free_modes


# ==================================================================================== constraints
_PRIO = {"fixed": 0, "displacement": 1, "slider": 2}


def _bf_index(mesh, faces, what):
    idx = mesh.face_bfaces(faces)
    if len(idx) == 0:
        raise ValueError(f"{what}: faces {faces} have no boundary triangles (wrong ids, or interior bonded faces?)")
    return idx


def _nodal_normals(mesh, bidx):
    """Outward unit normals at the nodes of boundary triangles bidx (one CAD face).

    Uses the exact CAD normals stored by the mesher (mesh.bface_normals) when present, otherwise the
    normals of the curved triangles, averaged over the triangles sharing a node."""
    bf = mesh.bfaces[bidx]
    n = bf.shape[1]
    bn = getattr(mesh, "bface_normals", None)
    if bn is not None and len(bn) == len(mesh.bfaces):
        nv_all = bn[bidx]
    else:
        order = 2 if n == 6 else 1
        _, dN = tri_shape(order, TRI6_NODES[:n])
        Xf = mesh.nodes[bf]
        nv_all = np.zeros(bf.shape + (3,))
        for a in range(n):
            dr = Xf.transpose(0, 2, 1) @ dN[a, :, 0]
            ds = Xf.transpose(0, 2, 1) @ dN[a, :, 1]
            nv_all[:, a] = np.cross(dr, ds)
    acc = np.zeros((mesh.n_nodes, 3))
    for k in range(3):
        acc[:, k] = np.bincount(bf.ravel(), weights=nv_all[:, :, k].ravel(), minlength=mesh.n_nodes)
    nodes = np.unique(bf)
    v = acc[nodes]
    v /= np.linalg.norm(v, axis=1)[:, None]
    return nodes, v


class _Constraints:
    pass


def _build_constraints(mesh: VolumeMesh, fixtures, homogeneous=False):
    N = mesh.n_nodes
    r_node, r_vec, r_val, r_prio, r_fix = [], [], [], [], []

    def add(nodes, vecs, vals, prio, fi):
        k = len(nodes)
        r_node.append(np.asarray(nodes, np.int64))
        r_vec.append(np.broadcast_to(np.asarray(vecs, float), (k, 3)))
        r_val.append(np.broadcast_to(np.asarray(vals, float), (k,)))
        r_prio.append(np.full(k, prio, np.int64))
        r_fix.append(np.full(k, fi, np.int64))

    eye = np.eye(3)
    for fi, fx in enumerate(fixtures):
        typ = fx.get("type")
        if typ not in _PRIO:
            raise ValueError(f"unknown fixture type {typ!r}")
        prio = _PRIO[typ] * 100000 + fi
        idx = _bf_index(mesh, fx.get("faces", []), f"fixture {fi} ({typ})")
        if typ == "fixed":
            nodes = np.unique(mesh.bfaces[idx])
            for k in range(3):
                add(nodes, eye[k], 0.0, prio, fi)
        elif typ == "displacement":
            nodes = np.unique(mesh.bfaces[idx])
            val = list(fx.get("value", [None, None, None])) + [None] * 3
            for k in range(3):
                if val[k] is not None:
                    add(nodes, eye[k], 0.0 if homogeneous else float(val[k]), prio, fi)
        else:  # slider: one set of normals per CAD face so edges between faces get both constraints
            refs = np.asarray(fx["faces"], dtype=np.int64).reshape(-1, 2)
            for ref in refs:
                fidx = mesh.face_bfaces([ref])
                if len(fidx) == 0:
                    continue
                nodes, nv = _nodal_normals(mesh, fidx)
                add(nodes, nv, 0.0, prio, fi)

    C = _Constraints()
    C.cons = np.zeros((N, 3), bool)
    C.val = np.zeros((N, 3))
    C.owner = np.full((N, 3), -1, np.int64)
    C.rot_nodes = np.zeros(0, np.int64)
    C.Q = np.zeros((0, 3, 3))
    C.rot_of_node = np.full(N, -1, np.int64)
    if not r_node:
        C.basis_global = None
        return C
    node = np.concatenate(r_node)
    vec = np.concatenate(r_vec).copy()
    val = np.concatenate(r_val).copy()
    prio = np.concatenate(r_prio)
    fix = np.concatenate(r_fix)
    amax = np.abs(vec).max(axis=1)
    is_axis = amax > 1.0 - 1e-7
    comp = np.abs(vec).argmax(axis=1)
    # snap axis rows to +e_k (value sign follows)
    sgn = np.sign(vec[np.arange(len(vec)), comp])
    val = np.where(is_axis, val * sgn, val)

    gen_node = np.zeros(N, bool)
    gen_node[node[~is_axis]] = True
    rg = gen_node[node]

    # ---- nodes with only axis-aligned constraint rows: vectorised first-wins by priority
    sel = np.nonzero(~rg)[0]
    if len(sel):
        o = sel[np.argsort(prio[sel], kind="stable")]
        key = node[o] * 3 + comp[o]
        _, first = np.unique(key, return_index=True)
        kk = key[first]
        C.cons.flat[kk] = True
        C.val.flat[kk] = val[o[first]]
        C.owner.flat[kk] = fix[o[first]]

    # ---- nodes with a general direction: local frames by Gram-Schmidt in priority order
    gsel = np.nonzero(rg)[0]
    if len(gsel):
        o = gsel[np.lexsort((prio[gsel], node[gsel]))]
        gnodes, start, counts = np.unique(node[o], return_index=True, return_counts=True)
        Qs = np.zeros((len(gnodes), 3, 3))
        nconsv = np.zeros(len(gnodes), np.int64)
        valv = np.zeros((len(gnodes), 3))
        ownv = np.full((len(gnodes), 3), -1, np.int64)
        single = counts == 1
        if single.any():                    # vectorised: one general row
            ii = o[start[single]]
            nvec = vec[ii] / np.linalg.norm(vec[ii], axis=1)[:, None]
            Qs[single] = _complete_frames(nvec)
            nconsv[single] = 1
            valv[single, 0] = val[ii]
            ownv[single, 0] = fix[ii]
        for g in np.nonzero(~single)[0]:
            rows = o[start[g]:start[g] + counts[g]]
            basis, bvals, bown = [], [], []
            for r in rows:
                c = vec[r] / np.linalg.norm(vec[r])
                d = val[r] / np.linalg.norm(vec[r])
                res = c.copy()
                for q in basis:
                    res -= (q @ c) * q
                nr = np.linalg.norm(res)
                if nr > 0.03:                     # ~ >2 deg away from the existing constraint span
                    e = res / nr
                    dv = (d - sum((q @ c) * v for q, v in zip(basis, bvals))) / nr
                    basis.append(e)
                    bvals.append(dv)
                    bown.append(fix[r])
                if len(basis) == 3:
                    break
            k = len(basis)
            if k == 1:
                Qs[g] = _complete_frames(basis[0][None])[0]
            elif k == 2:
                Qs[g] = np.column_stack([basis[0], basis[1], np.cross(basis[0], basis[1])])
            else:
                Qs[g] = np.column_stack(basis)
            nconsv[g] = k
            valv[g, :k] = bvals
            ownv[g, :k] = bown
        C.rot_nodes = gnodes
        C.Q = Qs
        C.rot_of_node[gnodes] = np.arange(len(gnodes))
        C.cons[gnodes] = np.arange(3)[None, :] < nconsv[:, None]
        C.val[gnodes] = np.where(C.cons[gnodes], valv, 0.0)
        C.owner[gnodes] = np.where(C.cons[gnodes], ownv, -1)
    return C


def _complete_frames(n):
    """n (k,3) unit -> (k,3,3) orthonormal frames with columns [n, t1, t2]."""
    a = np.zeros_like(n)
    a[np.arange(len(n)), np.abs(n).argmin(axis=1)] = 1.0
    t1 = np.cross(n, a)
    t1 /= np.linalg.norm(t1, axis=1)[:, None]
    t2 = np.cross(n, t1)
    return np.stack([n, t1, t2], axis=2)


def _to_local(C, v):
    """Global nodal vectors (N,3) -> local frame (u_loc = Q^T u_glob at rotated nodes)."""
    if len(C.rot_nodes) == 0:
        return v
    v = v.copy()
    v[C.rot_nodes] = np.einsum("kji,kj->ki", C.Q, v[C.rot_nodes])
    return v


def _to_global(C, v):
    if len(C.rot_nodes) == 0:
        return v
    v = v.copy()
    v[C.rot_nodes] = np.einsum("kij,kj->ki", C.Q, v[C.rot_nodes])
    return v


def _components(mesh):
    from scipy.sparse.csgraph import connected_components
    t = mesh.tets
    N = mesh.n_nodes
    r = np.repeat(t[:, 0], t.shape[1] - 1)
    c = t[:, 1:].ravel()
    g = sp.coo_matrix((np.ones(len(r), np.int8), (r, c)), shape=(N, N))
    return connected_components(g, directed=False)


_MODE_NAMES = ["translation X", "translation Y", "translation Z", "rotation about X", "rotation about Y",
               "rotation about Z"]


def _rigid_analysis(mesh, C):
    """Count free rigid-body motions per connected component; returns (n_free, descriptions, comps)."""
    ncomp, lab = _components(mesh)
    x = mesh.nodes
    n_free, desc = 0, []
    pairs = np.unique(np.column_stack([lab[mesh.tets[:, 0]], mesh.tet_body]), axis=0)
    for ci in range(ncomp):
        bodies = pairs[pairs[:, 0] == ci, 1].tolist()
        who = f"body {bodies[0]}" if len(bodies) == 1 else f"bonded bodies {bodies}"
        nodes = np.nonzero(lab == ci)[0]
        xc = x[nodes]
        c = xc.mean(axis=0)
        L = max(np.ptp(xc, axis=0).max(), 1e-12)
        d = (xc - c) / L
        R = np.zeros((len(nodes), 3, 6))
        R[:, 0, 0] = R[:, 1, 1] = R[:, 2, 2] = 1.0
        R[:, 1, 3], R[:, 2, 3] = -d[:, 2], d[:, 1]
        R[:, 0, 4], R[:, 2, 4] = d[:, 2], -d[:, 0]
        R[:, 0, 5], R[:, 1, 5] = -d[:, 1], d[:, 0]
        ro = C.rot_of_node[nodes]
        rr = ro >= 0
        if rr.any():
            R[rr] = np.einsum("kji,kjm->kim", C.Q[ro[rr]], R[rr])
        A = R[C.cons[nodes]]                       # (ncons, 6)
        if len(A) == 0:
            ev, V = np.zeros(6), np.eye(6)
        else:
            ev, V = np.linalg.eigh(A.T @ A)
        tol = 1e-10 * max(ev.max(), 1.0)
        free = ev < tol
        k = int(free.sum())
        if k:
            n_free += k
            for j in np.nonzero(free)[0]:
                desc.append(f"{who}: {_MODE_NAMES[int(np.abs(V[:, j]).argmax())]}")
    return n_free, desc, (ncomp, lab)


# ======================================================================================== assembly
def _rotate_elem(Ke, Qe, nper):
    """Ke (m, nper*d, nper*d) with d=3, Qe (m, nper, 3, 3) -> Q^T Ke Q blockwise."""
    m = Ke.shape[0]
    K5 = Ke.reshape(m, nper, 3, nper, 3)
    t = np.einsum("maki,makbl->maibl", Qe, K5)
    t = np.einsum("maibl,mblj->maibj", t, Qe)
    return t.reshape(m, 3 * nper, 3 * nper)


def _assemble(mesh, C, elem_fn, chunk=6000, want_cons_rows=True):
    """Assemble element matrices from elem_fn(slice)->(m,30,30) (or a tuple of them) into reduced systems.

    Returns list of (K_ff upper CSR) per matrix, and K_cA (cons rows x all local dofs) for the first one.
    """
    N = mesh.n_nodes
    nd = 3 * N
    consf = C.cons.ravel()
    free_idx = np.nonzero(~consf)[0]
    cons_idx = np.nonzero(consf)[0]
    dof_map = np.full(nd, -1, np.int64)
    dof_map[free_idx] = np.arange(len(free_idx))
    cons_map = np.full(nd, -1, np.int64)
    cons_map[cons_idx] = np.arange(len(cons_idx))
    tets = mesh.tets
    M, n = tets.shape
    edof_all = (3 * tets[:, :, None] + np.arange(3)[None, None, :]).reshape(M, 3 * n)
    rot = C.rot_of_node
    has_rot = len(C.rot_nodes) > 0
    nmat = None
    rows, cols, vals = None, None, None
    crow, ccol, cval = [], [], []
    for sl in _chunks(M, chunk):
        mats = elem_fn(sl)
        if not isinstance(mats, tuple):
            mats = (mats,)
        if nmat is None:
            nmat = len(mats)
            rows, cols, vals = [], [], [[] for _ in range(nmat)]
        ed = edof_all[sl]
        if has_rot:
            re = rot[tets[sl]]                        # (m, n)
            aff = np.nonzero((re >= 0).any(axis=1))[0]
            if len(aff):
                Qe = np.broadcast_to(np.eye(3), (len(aff), n, 3, 3)).copy()
                ra = re[aff]
                msk = ra >= 0
                Qe[msk] = C.Q[ra[msk]]
                mats = tuple(mt.copy() for mt in mats)
                for mt in mats:
                    mt[aff] = _rotate_elem(mt[aff], Qe, n)
        fr = dof_map[ed]
        rr = fr[:, :, None]
        cc = fr[:, None, :]
        msk = (rr >= 0) & (cc >= 0) & (rr <= cc)
        shp = msk.shape
        rows.append(np.broadcast_to(rr, shp)[msk].astype(np.int32))
        cols.append(np.broadcast_to(cc, shp)[msk].astype(np.int32))
        for k, mt in enumerate(mats):
            vals[k].append(mt[msk])
        if want_cons_rows and len(cons_idx):
            cr = cons_map[ed]
            mc = np.broadcast_to((cr >= 0)[:, :, None], shp)
            if mc.any():
                crow.append(np.broadcast_to(cr[:, :, None], shp)[mc].astype(np.int32))
                ccol.append(np.broadcast_to(ed[:, None, :], shp)[mc].astype(np.int64))
                cval.append(mats[0][mc])
    nf = len(free_idx)
    r = np.concatenate(rows)
    c = np.concatenate(cols)
    out = []
    for k in range(nmat):
        A = sp.csr_matrix((np.concatenate(vals[k]), (r, c)), shape=(nf, nf))
        A.sum_duplicates()
        out.append(A)
    KcA = None
    if want_cons_rows and len(cons_idx):
        if crow:
            KcA = sp.csr_matrix((np.concatenate(cval), (np.concatenate(crow), np.concatenate(ccol))),
                                shape=(len(cons_idx), nd))
            KcA.sum_duplicates()
        else:
            KcA = sp.csr_matrix((len(cons_idx), nd))
    return out, KcA, free_idx, cons_idx


# =========================================================================================== loads
def _load_vector(mesh, loads, rho_body):
    """Global load vector (N,3) in N, plus per-load applied totals."""
    N = mesh.n_nodes
    f = np.zeros((N, 3))
    order = mesh.order
    totals = []
    for li, ld in enumerate(loads):
        typ = ld.get("type")
        if typ in ("force", "pressure"):
            idx = _bf_index(mesh, ld.get("faces", []), f"load {li} ({typ})")
            bf = mesh.bfaces[idx]
            Ns, nv = _tri_quad(mesh.nodes[bf], order)         # nv (k,P,3)
            if typ == "force":
                F = np.asarray(ld["vector"], float)
                dA = np.linalg.norm(nv, axis=2)                    # (k,P)
                A = dA.sum()
                fe = np.einsum("kp,pa->ka", dA, Ns)[:, :, None] * (F / A)[None, None, :]
            else:
                p = float(ld["value"])
                fe = -p * np.einsum("kpi,pa->kai", nv, Ns)
            for k in range(3):
                f[:, k] += np.bincount(bf.ravel(), weights=fe[:, :, k].ravel(), minlength=N)
            totals.append(fe.sum(axis=(0, 1)))
        elif typ == "gravity":
            g = np.asarray(ld["vector"], float)
            b = rho_body * 1e-9                                   # N/mm^3 per (m/s^2)
            fe_tot = np.zeros(3)
            for sl in _chunks(mesh.n_tets, 50000):
                t = mesh.tets[sl]
                iN = _volume_integral_N(mesh.nodes[t], order) * b[mesh.tet_body[sl]][:, None]
                for k in range(3):
                    w = iN * g[k]
                    f[:, k] += np.bincount(t.ravel(), weights=w.ravel(), minlength=N)
                fe_tot += iN.sum() * g
            totals.append(fe_tot)
        else:
            raise ValueError(f"unknown load type {typ!r}")
    return f, totals


# ========================================================================================= stresses
def _nodal_stress(mesh, u, lam_b, mu_b, chunk=20000):
    """Per-element stresses evaluated at the element's nodes (M, n, 6) [sxx syy szz sxy syz szx]."""
    order = mesh.order
    tets = mesh.tets
    M, n = tets.shape
    _, dNn = tet_shape(order, TET10_NODES[:n])
    out = np.zeros((M, n, 6), dtype=np.float64)
    for sl in _chunks(M, chunk):
        t = tets[sl]
        X = mesh.nodes[t]
        U = u[t]
        lam = lam_b[mesh.tet_body[sl]]
        mu = mu_b[mesh.tet_body[sl]]
        for a in range(n):
            _, G = _jac(X, dNn[a])
            H = np.einsum("mai,maj->mij", U, G)
            e = 0.5 * (H + H.transpose(0, 2, 1))
            tr = e[:, 0, 0] + e[:, 1, 1] + e[:, 2, 2]
            s = 2 * mu[:, None, None] * e
            s[:, 0, 0] += lam * tr
            s[:, 1, 1] += lam * tr
            s[:, 2, 2] += lam * tr
            out[sl, a] = np.stack([s[:, 0, 0], s[:, 1, 1], s[:, 2, 2], s[:, 0, 1], s[:, 1, 2], s[:, 2, 0]], axis=1)
    return out


def von_mises(s):
    sxx, syy, szz, sxy, syz, szx = (s[..., i] for i in range(6))
    return np.sqrt(np.maximum(0.5 * ((sxx - syy) ** 2 + (syy - szz) ** 2 + (szz - sxx) ** 2)
                              + 3.0 * (sxy ** 2 + syz ** 2 + szx ** 2), 0.0))


def _average_nodal(mesh, elem_vals, yields):
    """Nodal averaging per body. Returns stress (N,6) all-body average, vm (N,) = max over bodies,
    per-body max vm, nodal fos (N,)."""
    N = mesh.n_nodes
    tets = mesh.tets
    ncomp = elem_vals.shape[2]
    allsum = np.zeros((N, ncomp))
    allcnt = np.bincount(tets.ravel(), minlength=N).astype(float)
    for k in range(ncomp):
        allsum[:, k] = np.bincount(tets.ravel(), weights=elem_vals[:, :, k].ravel(), minlength=N)
    stress = allsum / np.maximum(allcnt, 1)[:, None]
    bodies = np.unique(mesh.tet_body)
    if len(bodies) == 1:
        vm = von_mises(stress)
        bmax = {int(bodies[0]): float(vm.max())}
        y = yields[int(bodies[0])]
        fos = np.where(vm > 0, y / np.maximum(vm, 1e-300), np.inf) if y > 0 else np.full(N, np.inf)
        return stress, vm, bmax, fos
    vm = np.zeros(N)
    fos = np.full(N, np.inf)
    bmax = {}
    for b in bodies:
        sel = mesh.tet_body == b
        tb = tets[sel].ravel()
        cnt = np.bincount(tb, minlength=N).astype(float)
        sb = np.zeros((N, ncomp))
        for k in range(ncomp):
            sb[:, k] = np.bincount(tb, weights=elem_vals[sel][:, :, k].ravel(), minlength=N)
        has = cnt > 0
        vb = von_mises(sb[has] / cnt[has][:, None])
        vm[has] = np.maximum(vm[has], vb)
        bmax[int(b)] = float(vb.max())
        y = yields[int(b)]
        if y > 0:
            fos[has] = np.minimum(fos[has], np.where(vb > 0, y / np.maximum(vb, 1e-300), np.inf))
    return stress, vm, bmax, fos


# ===================================================================================== static solve
def solve_static(mesh: VolumeMesh, materials, fixtures, loads, progress=None) -> dict:
    """Linear static analysis. See docs/fea_interfaces.md for the contract."""
    rep = progress or (lambda f, m: None)
    T = {}
    t0 = time.perf_counter()
    E, nu, rho, lam_b, mu_b = _mat_arrays(mesh, materials)
    yields = np.array([float(materials[b].get("yield", 0.0) or 0.0) for b in range(mesh.n_bodies)])
    N = mesh.n_nodes
    warnings = list(mesh.info.get("warnings", []))

    rep(0.02, "constraints")
    C = _build_constraints(mesh, fixtures)
    n_free_rb, desc, _ = _rigid_analysis(mesh, C)
    if n_free_rb:
        raise UnderConstrainedError(
            f"model is under-constrained: {n_free_rb} rigid-body motion(s) are free ({'; '.join(desc[:6])}). "
            "Add fixtures (fixed / slider) so every body is held.", desc)
    T["constraints"] = time.perf_counter() - t0

    rep(0.05, "loads")
    t1 = time.perf_counter()
    f_glob, load_totals = _load_vector(mesh, loads, rho)
    f_loc = _to_local(C, f_glob).ravel()
    T["loads"] = time.perf_counter() - t1

    rep(0.1, "assembling stiffness")
    t1 = time.perf_counter()
    lam_e = lam_b[mesh.tet_body]
    mu_e = mu_b[mesh.tet_body]
    X_all = mesh.nodes

    def kfn(sl):
        return _ke_chunk(X_all[mesh.tets[sl]], lam_e[sl], mu_e[sl], mesh.order)

    (Kff,), KcA, free_idx, cons_idx = _assemble(mesh, C, kfn)
    T["assemble"] = time.perf_counter() - t1

    u_loc = np.zeros(3 * N)
    uc = C.val.ravel()[cons_idx]
    u_loc[cons_idx] = uc
    rhs = f_loc[free_idx].copy()
    if np.any(uc != 0) and KcA is not None:
        rhs -= (KcA.T @ uc)[free_idx]

    rep(0.35, f"solving {len(free_idx)} dofs")
    t1 = time.perf_counter()
    solver = _factorize(Kff)
    try:
        T["factor"] = time.perf_counter() - t1
        t2 = time.perf_counter()
        x = solver.solve(rhs)
        T["solve"] = time.perf_counter() - t2
        nnz_factor = solver.nnz_factor
    finally:
        solver.free()
    u_loc[free_idx] = x
    # residual check (relative)
    res = _sym_matvec(Kff, x) - rhs
    rel_res = float(np.linalg.norm(res) / max(np.linalg.norm(rhs), 1e-300))
    if rel_res > 1e-6:
        warnings.append(f"linear solve relative residual {rel_res:.2e}")

    u = _to_global(C, u_loc.reshape(N, 3))

    # ---- reactions: r_c = K_cA u - f_c (local), rotated back and summed per owning fixture
    reactions = [[0.0, 0.0, 0.0] for _ in fixtures]
    react_mom = [[0.0, 0.0, 0.0] for _ in fixtures]
    react_pt = [[0.0, 0.0, 0.0] for _ in fixtures]
    if KcA is not None:
        rc = KcA @ u_loc - f_loc[cons_idx]
        nodes_c = cons_idx // 3
        comp_c = cons_idx % 3
        vec = np.zeros((len(cons_idx), 3))
        vec[np.arange(len(cons_idx)), comp_c] = 1.0
        ro = C.rot_of_node[nodes_c]
        rr = ro >= 0
        if rr.any():
            vec[rr] = C.Q[ro[rr], :, comp_c[rr]]
        rv = vec * rc[:, None]
        own = C.owner.ravel()[cons_idx]
        for fi in range(len(fixtures)):
            sel = own == fi
            reactions[fi] = rv[sel].sum(axis=0).tolist()
            if sel.any():
                xs = mesh.nodes[nodes_c[sel]]
                ctr = mesh.nodes[np.unique(nodes_c[sel])].mean(axis=0)
                react_mom[fi] = np.cross(xs - ctr, rv[sel]).sum(axis=0).tolist()
                react_pt[fi] = ctr.tolist()

    rep(0.8, "stresses")
    t1 = time.perf_counter()
    se = _nodal_stress(mesh, u, lam_b, mu_b)
    stress, vm, bmax, fos = _average_nodal(mesh, se, yields)
    T["stress"] = time.perf_counter() - t1

    dmag = np.linalg.norm(u, axis=1)
    body_min_fos = {b: (float(yields[b] / v) if (yields[b] > 0 and v > 0) else float("inf")) for b, v in bmax.items()}
    min_fos = min(body_min_fos.values()) if body_min_fos else float("inf")
    applied = np.sum(load_totals, axis=0) if load_totals else np.zeros(3)
    T["total"] = time.perf_counter() - t0
    rep(1.0, "done")
    return {
        "u": u.astype(np.float32),
        "von_mises": vm.astype(np.float32),
        "stress": stress.astype(np.float32),
        "fos": np.minimum(fos, 1e6).astype(np.float32),
        "max_disp": float(dmag.max()),
        "max_disp_node": int(dmag.argmax()),
        "max_von_mises": float(vm.max()),
        "max_von_mises_node": int(vm.argmax()),
        "min_fos": float(min_fos),
        "body_max_von_mises": [bmax.get(b, 0.0) for b in range(mesh.n_bodies)],
        "body_min_fos": [body_min_fos.get(b, float("inf")) for b in range(mesh.n_bodies)],
        "reactions": reactions,
        "reaction_moments": react_mom,      # N*mm about reaction_points (centroid of the fixture's nodes)
        "reaction_points": react_pt,
        "applied_loads": [np.asarray(t).tolist() for t in load_totals],
        "applied_total": applied.tolist(),
        "strain_energy": float(0.5 * np.dot(u_loc[free_idx], f_loc[free_idx])) if not np.any(uc) else None,
        "surf_tris": linear_display_tris(mesh.bfaces).astype(np.int32),
        "dofs": int(3 * N),
        "dofs_free": int(len(free_idx)),
        "nnz_factor": int(nnz_factor),
        "residual": rel_res,
        "timings": T,
        "warnings": warnings,
    }


# ====================================================================================== modal solve
def solve_modal(mesh: VolumeMesh, materials, fixtures, n_modes=6, progress=None) -> dict:
    """Natural frequencies (Hz) and normalised mode shapes. Rigid-body modes (under-constrained models)
    are detected from the fixtures, computed, and reported separately (not in freqs_hz)."""
    from scipy.sparse.linalg import LinearOperator, eigsh
    rep = progress or (lambda f, m: None)
    T = {}
    t0 = time.perf_counter()
    E, nu, rho, lam_b, mu_b = _mat_arrays(mesh, materials)
    if np.any(rho[np.unique(mesh.tet_body)] <= 0):
        raise ValueError("modal analysis needs density > 0 for every body")
    N = mesh.n_nodes
    warnings = list(mesh.info.get("warnings", []))
    C = _build_constraints(mesh, fixtures, homogeneous=True)
    n_rigid, desc, _ = _rigid_analysis(mesh, C)
    T["constraints"] = time.perf_counter() - t0

    rep(0.05, "assembling stiffness + mass")
    t1 = time.perf_counter()
    lam_e = lam_b[mesh.tet_body]
    mu_e = mu_b[mesh.tet_body]
    rho_e = rho[mesh.tet_body] * 1e-12            # t/mm^3
    order = mesh.order
    n = mesh.tets.shape[1]
    I3 = np.eye(3)

    def kmfn(sl):
        X = mesh.nodes[mesh.tets[sl]]
        Ke = _ke_chunk(X, lam_e[sl], mu_e[sl], order)
        Ms = _me_chunk(X, rho_e[sl], order)
        Me = (Ms[:, :, None, :, None] * I3[None, None, :, None, :]).reshape(len(X), 3 * n, 3 * n)
        return Ke, Me

    (Kff, Mff), _, free_idx, cons_idx = _assemble(mesh, C, kmfn, want_cons_rows=False)
    T["assemble"] = time.perf_counter() - t1

    nf = len(free_idx)
    k = int(n_modes) + n_rigid
    if k >= nf:
        raise ValueError("too few free dofs for the requested number of modes")
    if n_rigid:
        dK = Kff.diagonal()
        dM = Mff.diagonal()
        s = 1e-9 * float(np.median(dK / np.maximum(dM, 1e-300)))
        sigma = -s
    else:
        sigma = 0.0
    rep(0.3, "factorizing")
    t1 = time.perf_counter()
    A = (Kff - sigma * Mff).tocsr() if sigma != 0 else Kff
    solver = _factorize(A, refine_steps=0)
    T["factor"] = time.perf_counter() - t1
    dKd, dMd = Kff.diagonal(), Mff.diagonal()
    KffT, MffT = Kff.T.tocsr(), Mff.T.tocsr()
    try:
        Kop = LinearOperator((nf, nf), matvec=lambda v: Kff @ v + KffT @ v - dKd * v, dtype=np.float64)
        Mop = LinearOperator((nf, nf), matvec=lambda v: Mff @ v + MffT @ v - dMd * v, dtype=np.float64)
        OPinv = LinearOperator((nf, nf), matvec=lambda v: solver.solve(np.asarray(v, float).ravel()),
                               dtype=np.float64)
        rep(0.45, "eigen solve")
        t1 = time.perf_counter()
        ncv = min(nf - 1, max(2 * k + 1, k + 16))
        lamv, vecs = eigsh(Kop, k=k, M=Mop, sigma=sigma, which="LM", OPinv=OPinv, ncv=ncv, tol=1e-10)
        T["eigsh"] = time.perf_counter() - t1
    finally:
        solver.free()
    o = np.argsort(lamv)
    lamv, vecs = lamv[o], vecs[:, o]
    lam_rigid, lam_el = lamv[:n_rigid], lamv[n_rigid:]
    vec_el = vecs[:, n_rigid:]
    if n_rigid and len(lam_el) and np.max(np.abs(lam_rigid)) > 1e-3 * lam_el[0]:
        warnings.append("rigid-body modes not well separated from elastic modes; check constraints")
    freqs = np.sqrt(np.maximum(lam_el, 0.0)) / (2 * np.pi)

    # participation: translations in local free coordinates
    total_mass_t = float(np.sum(_volume_integral_N(mesh.nodes[mesh.tets], order).sum(axis=1) * rho_e))
    eff = np.zeros((len(lam_el), 3))
    for d in range(3):
        r = np.zeros((N, 3))
        r[:, d] = 1.0
        rf = _to_local(C, r).ravel()[free_idx]
        Mr = _sym_matvec(Mff, rf, dMd)
        for i in range(len(lam_el)):
            phi = vec_el[:, i]
            mm = phi @ _sym_matvec(Mff, phi, dMd)
            eff[i, d] = (phi @ Mr) ** 2 / mm / total_mass_t
    modes = []
    for i in range(len(lam_el)):
        ul = np.zeros(3 * N)
        ul[free_idx] = vec_el[:, i]
        ug = _to_global(C, ul.reshape(N, 3))
        mx = np.abs(ug).max()
        j = np.abs(ug).argmax()
        sgn = np.sign(ug.flat[j]) or 1.0
        modes.append((ug * (sgn / mx if mx > 0 else 1.0)).astype(np.float32))
    T["total"] = time.perf_counter() - t0
    rep(1.0, "done")
    return {
        "freqs_hz": freqs.tolist(),
        "modes": modes,
        "eff_mass_frac": eff.tolist(),
        "n_rigid_modes": int(n_rigid),
        "rigid_modes": desc,
        "rigid_freqs_hz": (np.sqrt(np.abs(lam_rigid)) / (2 * np.pi)).tolist(),
        "mass_kg": total_mass_t * 1000.0,
        "surf_tris": linear_display_tris(mesh.bfaces).astype(np.int32),
        "dofs": int(3 * N),
        "dofs_free": int(nf),
        "timings": T,
        "warnings": warnings,
    }


# ==================================================================================== thermal solve
def solve_thermal(mesh: VolumeMesh, materials, bcs, progress=None) -> dict:
    """Steady-state heat conduction.

    materials[b]["k"]: W/(m K).  bcs:
      {"type":"temperature","faces":..,"value": degC}
      {"type":"heat_flux","faces":..,"value": W/mm^2 into the body}   or  {"type":"heat_flux","faces":..,"power": W}
      {"type":"convection","faces":..,"h": W/(m^2 K),"T_inf": degC}
      {"type":"heat_generation","bodies":[..] (None = all),"power": W total}   (uniform per volume)
    Result: {"T":(N,) degC, "max_T","min_T","flux":(N,) |q| W/mm^2, "heat_flow":[W into the body per bc], ...}
    """
    rep = progress or (lambda f, m: None)
    T = {}
    t0 = time.perf_counter()
    N = mesh.n_nodes
    order = mesh.order
    nb = mesh.n_bodies
    kb = np.array([float(materials[b].get("k", 0.0) or 0.0) for b in range(nb)]) * 1e-3   # W/(mm K)
    if np.any(kb[np.unique(mesh.tet_body)] <= 0):
        raise ValueError("thermal analysis needs conductivity k > 0 for every body")
    tets = mesh.tets
    M, n = tets.shape
    pts, w = _quad(order)
    _, dNs = tet_shape(order, pts)
    ke_e = kb[mesh.tet_body]

    # ---- conduction matrix (full CSR, scalar dofs)
    rows, cols, vals = [], [], []
    for sl in _chunks(M, 20000):
        X = mesh.nodes[tets[sl]]
        Ke = np.zeros((len(X), n, n))
        for g in range(len(w)):
            det, G = _jac(X, dNs[g])
            Ke += (w[g] * det * ke_e[sl])[:, None, None] * np.einsum("mak,mbk->mab", G, G)
        t = tets[sl]
        rows.append(np.repeat(t, n, axis=1).ravel())
        cols.append(np.tile(t, (1, n)).ravel())
        vals.append(Ke.ravel())
    K = sp.csr_matrix((np.concatenate(vals), (np.concatenate(rows), np.concatenate(cols))), shape=(N, N))
    K.sum_duplicates()
    f = np.zeros(N)
    Tfix = np.full(N, np.nan)
    owner = np.full(N, -1)
    conv_terms = []
    applied = [0.0] * len(bcs)
    Hrows, Hcols, Hvals = [], [], []
    for bi, bc in enumerate(bcs):
        typ = bc.get("type")
        if typ == "heat_generation":
            bodies = bc.get("bodies")
            sel = np.ones(M, bool) if bodies is None else np.isin(mesh.tet_body, bodies)
            iN = _volume_integral_N(mesh.nodes[tets[sel]], order)
            V = iN.sum()
            q = float(bc["power"]) / V
            f += np.bincount(tets[sel].ravel(), weights=(q * iN).ravel(), minlength=N)
            applied[bi] = float(bc["power"])
            continue
        idx = _bf_index(mesh, bc.get("faces", []), f"thermal bc {bi} ({typ})")
        bf = mesh.bfaces[idx]
        Ns, nv = _tri_quad(mesh.nodes[bf], order)
        dA = np.linalg.norm(nv, axis=2)                      # (k,P)
        if typ == "temperature":
            nodes = np.unique(bf)
            new = np.isnan(Tfix[nodes])
            Tfix[nodes[new]] = float(bc["value"])
            owner[nodes[new]] = bi
        elif typ == "heat_flux":
            A = dA.sum()
            q = float(bc["value"]) if "value" in bc else float(bc["power"]) / A
            fe = q * np.einsum("kp,pa->ka", dA, Ns)
            f += np.bincount(bf.ravel(), weights=fe.ravel(), minlength=N)
            applied[bi] = float(fe.sum())
        elif typ == "convection":
            h = float(bc["h"]) * 1e-6                           # W/(mm^2 K)
            Tinf = float(bc["T_inf"])
            He = h * np.einsum("kp,pa,pb->kab", dA, Ns, Ns)
            fe = h * Tinf * np.einsum("kp,pa->ka", dA, Ns)
            nn_ = bf.shape[1]
            Hrows.append(np.repeat(bf, nn_, axis=1).ravel())
            Hcols.append(np.tile(bf, (1, nn_)).ravel())
            Hvals.append(He.ravel())
            f += np.bincount(bf.ravel(), weights=fe.ravel(), minlength=N)
            conv_terms.append((bi, bf, He, fe))
        else:
            raise ValueError(f"unknown thermal bc type {typ!r}")
    if Hrows:
        H = sp.csr_matrix((np.concatenate(Hvals), (np.concatenate(Hrows), np.concatenate(Hcols))), shape=(N, N))
        K = (K + H).tocsr()
    fixed = ~np.isnan(Tfix)
    if not fixed.any() and not Hrows:
        raise UnderConstrainedError("thermal model needs at least one temperature or convection boundary", [])
    T["assemble"] = time.perf_counter() - t0
    free = np.nonzero(~fixed)[0]
    cidx = np.nonzero(fixed)[0]
    Tv = np.zeros(N)
    Tv[cidx] = Tfix[cidx]
    rhs = f[free] - K[free][:, cidx] @ Tv[cidx] if len(cidx) else f[free]
    Kff_up = sp.triu(K[free][:, free], format="csr")
    rep(0.4, f"solving {len(free)} dofs")
    t1 = time.perf_counter()
    solver = _factorize(Kff_up)
    try:
        Tv[free] = solver.solve(rhs)
    finally:
        solver.free()
    T["solve"] = time.perf_counter() - t1
    # heat flows (W into the body)
    resid = K @ Tv - f                        # at fixed nodes = heat injected to hold T
    heat = list(applied)
    for bi in range(len(bcs)):
        if bcs[bi].get("type") == "temperature":
            heat[bi] = float(resid[owner == bi].sum())
    for bi, bf, He, fe in conv_terms:
        Te = Tv[bf]
        heat[bi] = float(fe.sum() - np.einsum("kab,kb->", He, Te))
    # flux q = -k grad T, nodal averaged
    _, dNn = tet_shape(order, TET10_NODES[:n])
    qe = np.zeros((M, n, 3))
    for sl in _chunks(M, 20000):
        X = mesh.nodes[tets[sl]]
        Te = Tv[tets[sl]]
        for a in range(n):
            _, G = _jac(X, dNn[a])
            qe[sl, a] = -ke_e[sl][:, None] * np.einsum("ma,mai->mi", Te, G)
    cnt = np.bincount(tets.ravel(), minlength=N).astype(float)
    q = np.stack([np.bincount(tets.ravel(), weights=qe[:, :, k].ravel(), minlength=N) for k in range(3)], 1)
    q /= np.maximum(cnt, 1)[:, None]
    T["total"] = time.perf_counter() - t0
    rep(1.0, "done")
    return {
        "T": Tv.astype(np.float32),
        "max_T": float(Tv.max()),
        "min_T": float(Tv.min()),
        "flux": np.linalg.norm(q, axis=1).astype(np.float32),
        "flux_vec": q.astype(np.float32),
        "heat_flow": heat,
        "surf_tris": linear_display_tris(mesh.bfaces).astype(np.int32),
        "dofs": int(N),
        "timings": T,
    }
