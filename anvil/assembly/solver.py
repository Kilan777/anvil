"""Rigid-body constraint solver for assemblies.

Pure numpy (no CAD kernel): the assembly layer turns instances and mates into the numbers used here.

Model
-----
* A *body* is one rigid set of instances (a single instance, or a Group).  Fixed bodies are not unknowns ("ground").
* Every mate joins two connector frames, given as 4x4 world matrices at the start poses: ``fa`` on the *moving*
  body ``a`` and ``fb`` on the *reference* body ``b``.  The relative placement of the moving frame in the reference
  frame has six components

      [tx, ty, tz]   origin of the moving frame, in the reference frame's axes
      [rx, ry, rz]   orientation: swing of the Z axis (rx, ry) and twist about Z (rz), radians

  and a mate type is simply which of them are locked to zero (MATE_ROWS).  A free component can carry limits
  (inequalities, handled as an active set) or be driven to a value.
* The unknowns are, per body, a small translation of its centre and a small rotation about its centre (6 numbers),
  re-linearised every iteration; the pose itself is kept as a rotation matrix + translation, so there are no
  singular orientations.  Rotations are scaled by the body's radius, so "moving as little as possible" means the
  same thing for translations and rotations.

Solving
-------
* ``solve``: Levenberg-Marquardt on the locked components, taking the minimum-norm step each time (the smallest
  change of the poses that removes the residual; turning a part counts for more than sliding it).  Minimum norm
  from the current poses is what keeps an under-constrained assembly still: only what must move moves, and the
  freedom that is left is untouched.  Closed loops need nothing special.  If the mates contradict each other the
  iteration ends at the least-squares compromise and the mates left with a residual are reported.
* ``drag``: the mates have priority.  A pivoted QR of the Jacobian's transpose splits the unknowns into what the
  mates control and the freedom they leave (the null space); the pull of the grabbed point toward the cursor ray is
  solved inside that freedom only, with a line search (a part on a hinge cannot reach a cursor that is off its
  circle; it goes to the nearest point), preferring translation over rotation when both would do.
* ``analyse``: rank of the Jacobian -> degrees of freedom of the assembly and of each body, redundant equations.
* Limits are inequalities: a limited component joins the equations when it is outside its range, and stays in for
  the rest of that solve.  Any free component can have them (a cylindrical mate: its travel and its angle).
* Angles count turns: the twist of a mate that is free, driven or limited is followed continuously (``prev5``), so a
  value can be 540 degrees, a limit can be +-720, and a gear keeps its ratio over many turns.  Steps are kept below
  a radian per body while such a value takes part in an equation.
* Relations tie free values of mates together with one linear equation each (gear: two angles; rack and pinion: an
  angle and a travel; screw: the travel and the angle of one cylindrical mate; linear: two travels).
* Extras are constraints that are not a pair of frames: tangent (plane / cylinder / sphere surfaces touching).

Jacobians are analytic (translation rows exact; rotation rows exact at the solution, a good descent direction away
from it).  Everything is vectorised over the mates and the linear algebra is Cholesky / QR on matrices a few hundred
wide at most, run on one BLAS thread: a drag step of a 20-part chain takes about 2 ms.
"""
from __future__ import annotations

import ctypes
import threading

import numpy as np
from scipy.linalg import cho_factor, cho_solve, qr as _qr, solve_triangular
from scipy.spatial.transform import Rotation

# locked components [tx, ty, tz, rx, ry, rz] of the moving connector in the reference connector's frame
MATE_ROWS = {
    "fastened":    (1, 1, 1, 1, 1, 1),
    "revolute":    (1, 1, 1, 1, 1, 0),      # free: rotation about Z
    "slider":      (1, 1, 0, 1, 1, 1),      # free: translation along Z
    "planar":      (0, 0, 1, 1, 1, 0),      # free: translation in XY, rotation about Z
    "cylindrical": (1, 1, 0, 1, 1, 0),      # free: translation along Z, rotation about Z
    "ball":        (1, 1, 1, 0, 0, 0),      # free: all rotations
    "parallel":    (0, 0, 0, 1, 1, 0),      # Z axes parallel, nothing else
    "pin_slot":    (0, 1, 1, 1, 1, 0),      # free: translation along the reference X (the slot), rotation about Z
    "width":       (0, 0, 1, 1, 1, 0),      # the mid-planes of a tab and of a slot coincide (connectors on the mid-planes)
}
# the component a mate's value / limits / "set value" refer to
VALUE_ROW = {"revolute": 5, "slider": 2, "cylindrical": 2, "pin_slot": 0}
TX, TY, TZ, RX, RY, RZ = range(6)
TWO_PI = 2.0 * np.pi


class _OneBlasThread:
    """Run the small dense solves on one BLAS thread.

    The matrices here are at most a few hundred wide; OpenBLAS's thread pool only adds hand-over time at that size
    (measured: 3x slower per drag step, and far worse while other jobs load the machine).  This sets the thread
    count of the OpenBLAS copies numpy and scipy loaded to 1 for the duration of a solve and puts it back.  If the
    libraries are not OpenBLAS (or the symbols are missing) it does nothing."""

    def __init__(self):
        self.libs = None
        self.depth = 0
        self.lock = threading.RLock()

    def _find(self):
        self.libs = []
        try:
            with open("/proc/self/maps", encoding="utf-8") as f:
                paths = sorted({ln.split()[-1] for ln in f if "openblas" in ln and ".so" in ln})
            for path in paths:
                lib = ctypes.CDLL(path)
                for name in ("scipy_openblas_set_num_threads64_", "scipy_openblas_set_num_threads", "openblas_set_num_threads64_", "openblas_set_num_threads"):
                    setter, getter = getattr(lib, name, None), getattr(lib, name.replace("_set_", "_get_"), None)
                    if setter is not None and getter is not None:
                        self.libs.append((setter, getter))
                        break
        except Exception:  # noqa: BLE001  (not Linux, or nothing to tune)
            self.libs = []

    def __enter__(self):
        self.lock.acquire()
        self.depth += 1
        if self.depth == 1:
            if self.libs is None:
                self._find()
            self.saved = []
            for setter, getter in self.libs:
                try:
                    self.saved.append((setter, int(getter())))
                    setter(1)
                except Exception:  # noqa: BLE001
                    pass
        return self

    def __exit__(self, *exc):
        self.depth -= 1
        if self.depth == 0:
            for setter, n in self.saved:
                try:
                    setter(n)
                except Exception:  # noqa: BLE001
                    pass
        self.lock.release()


_one_thread = _OneBlasThread()


def _single(fn):
    def wrapped(*a, **k):
        with _one_thread:
            return fn(*a, **k)
    wrapped.__doc__ = fn.__doc__
    wrapped.__name__ = fn.__name__
    return wrapped


def _wrap(a):
    """Angle in (-pi, pi]."""
    return a - TWO_PI * np.ceil((a - np.pi) / TWO_PI)


def _cross(a, b):
    """Cross product along the last axis (np.cross is several times slower on small stacks)."""
    a, b = np.asarray(a, float), np.asarray(b, float)
    out = np.empty(np.broadcast_shapes(a.shape, b.shape))
    out[..., 0] = a[..., 1] * b[..., 2] - a[..., 2] * b[..., 1]
    out[..., 1] = a[..., 2] * b[..., 0] - a[..., 0] * b[..., 2]
    out[..., 2] = a[..., 0] * b[..., 1] - a[..., 1] * b[..., 0]
    return out


def _spd_solve(A, b):
    """Solve a symmetric positive (semi)definite system; a little more damping if the factorisation fails."""
    n = A.shape[0]
    bump = 0.0
    for _ in range(6):
        try:
            return cho_solve(cho_factor(A, lower=True, check_finite=False), b, check_finite=False)
        except np.linalg.LinAlgError:
            bump = max(bump * 100.0, 1e-10 * (np.trace(A) / max(n, 1) + 1e-300))
            A = A + bump * np.eye(n)
    return np.linalg.lstsq(A, b, rcond=None)[0]


def _spd_factor(A):
    """Cholesky factor of a symmetric positive definite matrix (for several right-hand sides)."""
    n = A.shape[0]
    bump = 0.0
    for _ in range(8):
        try:
            return cho_factor(A, lower=True, check_finite=False)
        except np.linalg.LinAlgError:
            bump = max(bump * 100.0, 1e-10 * (np.trace(A) / max(n, 1) + 1e-300))
            A = A + bump * np.eye(n)
    raise np.linalg.LinAlgError("assembly solver: singular system")


def _min_norm_step(J, r, lam):
    """dy = -J^+ r with damping lam (absolute, on the squared singular values): the smallest step that removes r.
    Works on whichever of J J^T / J^T J is smaller; neither needs J to have full rank."""
    m, n = J.shape
    if m <= n:
        A = J @ J.T
        A[np.diag_indices(m)] += lam + 1e-12 * (np.trace(A) / m + 1e-300)
        return -(J.T @ _spd_solve(A, r))
    A = J.T @ J
    A[np.diag_indices(n)] += lam + 1e-12 * (np.trace(A) / n + 1e-300)
    return -_spd_solve(A, J.T @ r)


class System:
    """The numeric form of an assembly.

    bodies: [{"id", "center": (3,), "radius": float, "fixed": bool}]
    mates:  [{"id", "type", "a": body id | None, "b": body id | None, "fa": 4x4, "fb": 4x4,
              "limits": {row: (lo | None, hi | None)}, "drive": {row: value}}]
            a / b = None (or a fixed body) is ground.  Lengths in mm, angles in radians.
    """

    def __init__(self, bodies: list, mates: list, relations: list = (), extras: list = ()):
        """relations: [{"id", "terms": [(mate id, row, coefficient)], "c": float | None}]   sum(coef * value) = c
                      (values in mm / radians; c = None keeps the value the start poses have)
           extras:    [{"id", "kind": "tangent", "a": body, "b": body, "ga": surface, "gb": surface, "sign": +-1,
                        "inside": bool}]   surface = {"type": plane | cylinder | sphere, "p": point, "d": direction, "r"}
                      in world coordinates at the start poses
           a mate may carry "turns": its twist at the start in turns, to the nearest half (the angle continues
           from there; the poses only give it within one turn)."""
        free = [b for b in bodies if not b.get("fixed")]
        self.ids = [b["id"] for b in free]
        self.index = {bid: i for i, bid in enumerate(self.ids)}
        n = self.n = len(free)
        self.c0 = np.zeros((n + 1, 3))
        self.rad = np.ones(n + 1)
        for i, b in enumerate(free):
            self.c0[i] = np.asarray(b.get("center", (0, 0, 0)), float)
            self.rad[i] = max(float(b.get("radius", 1.0)), 1e-3)
        # poses as a change from the start: x_world = R @ x_start + t   (index n = ground, never changes)
        self.R = np.tile(np.eye(3), (n + 1, 1, 1))
        self.t = np.zeros((n + 1, 3))
        self.L = float(np.median(self.rad[:n])) if n else 1.0          # length that makes rotation residuals comparable

        self.mates = [m for m in mates if m["type"] in MATE_ROWS]
        K = self.K = len(self.mates)
        self.mate_ids = [m["id"] for m in self.mates]
        g = n
        self.ia = np.array([self.index.get(m.get("a"), g) for m in self.mates], int).reshape(K)
        self.ib = np.array([self.index.get(m.get("b"), g) for m in self.mates], int).reshape(K)
        self.Fa = np.array([np.asarray(m["fa"], float) for m in self.mates]).reshape(K, 4, 4)
        self.Fb = np.array([np.asarray(m["fb"], float) for m in self.mates]).reshape(K, 4, 4)
        self.lock = np.array([MATE_ROWS[m["type"]] for m in self.mates], bool).reshape(K, 6)
        self.target = np.zeros((K, 6))
        driven = np.zeros((K, 6), bool)
        self.lo = np.full((K, 6), -np.inf)
        self.hi = np.full((K, 6), np.inf)
        for k, m in enumerate(self.mates):
            for row, (lo, hi) in (m.get("limits") or {}).items():
                if not self.lock[k, int(row)]:
                    self.lo[k, int(row)] = -np.inf if lo is None else float(lo)
                    self.hi[k, int(row)] = np.inf if hi is None else float(hi)
            for row, val in (m.get("drive") or {}).items():
                self.lock[k, int(row)] = True
                self.target[k, int(row)] = float(val)
                driven[k, int(row)] = True
        self.limited = np.isfinite(self.lo) | np.isfinite(self.hi)
        self.movable = (self.ia != g) | (self.ib != g)      # mates between two grounded bodies are only reported
        # all three rotations locked to zero: use the rotation vector (well behaved up to 180 degrees);
        # otherwise swing of the Z axis + twist about it
        # (a driven rotation is a twist angle, whatever its value: target[] may be changed between solves)
        self.full = self.lock[:, 3:].all(axis=1) & ~driven[:, 3:].any(axis=1) if K else np.zeros(0, bool)
        self.iterations = 0
        self.drag_state = None
        # relations between mate values
        kidx = {mid: k for k, mid in enumerate(self.mate_ids)}
        self.relations = []
        for r in relations or ():
            terms = [(kidx[mid], int(row), float(c)) for mid, row, c in r["terms"] if mid in kidx]
            if len(terms) != len(r["terms"]):
                continue
            self.relations.append({"id": r["id"], "terms": terms, "c": r.get("c"), "angular": all(row >= 3 for _, row, _ in terms)})
        self.extras = []
        for e in extras or ():
            ia, ib = self.index.get(e.get("a"), g), self.index.get(e.get("b"), g)
            x = {**e, "ia": ia, "ib": ib, "rows": 2 if {e["ga"]["type"], e["gb"]["type"]} == {"plane", "cylinder"} else 1}
            if e["ga"]["type"] == e["gb"]["type"] == "cylinder" and "parallel" not in e:
                # two cylinders whose axes start parallel are treated as parallel throughout (axis to axis distance);
                # otherwise the distance between two skew lines is used.  The two do not meet continuously.
                x["parallel"] = bool(np.linalg.norm(_cross(e["ga"]["d"], e["gb"]["d"])) < 1e-6)
            self.extras.append(x)
        # continuous twist: followed for every mate whose rotation about Z is free or driven
        self.driven5 = driven[:, 5].copy() if K else np.zeros(0, bool)
        self.follow = ~self.full & (~self.lock[:, 5] | self.driven5) if K else np.zeros(0, bool)
        rel5 = np.zeros(K, bool)
        for r in self.relations:
            for k, row, _ in r["terms"]:
                rel5[k] |= row == 5
        # a followed angle that takes part in an equation: steps must stay small enough to count its turns
        self.tracked = bool((self.follow & (self.driven5 | self.limited[:, 5] | rel5)).any()) if K else False
        self.prev5 = np.zeros(K)
        if K:
            raw = self._values(*self._frames())[0][:, 5]
            # "turns": about where the angle is, in turns (1.25 = 450 degrees); the pose gives the exact value
            hint = np.array([float(m.get("turns") or 0) for m in self.mates]) * TWO_PI
            self.prev5 = np.where(self.follow, raw + TWO_PI * np.round((hint - raw) / TWO_PI), raw)
            lim5 = self.limited[:, 5] & self.follow
            if lim5.any():                                   # start on the turn that is closest to the allowed range
                cand = self.prev5[lim5][:, None] + np.array([0.0, TWO_PI, -TWO_PI])[None, :]
                ex = np.abs(cand - np.clip(cand, self.lo[lim5, 5][:, None], self.hi[lim5, 5][:, None]))
                self.prev5[lim5] = cand[np.arange(ex.shape[0]), ex.argmin(axis=1)]
            val = self.values()
            for r in self.relations:
                if r["c"] is None:
                    r["c"] = float(sum(c * val[k, row] for k, row, c in r["terms"]))

    # ------------------------------------------------------------------ poses
    def matrices(self) -> dict:
        """body id -> 4x4 change of pose since the start (world_now = M @ world_start)."""
        out = {}
        for i, bid in enumerate(self.ids):
            M = np.eye(4)
            M[:3, :3] = self.R[i]
            M[:3, 3] = self.t[i]
            out[bid] = M
        return out

    def set_matrices(self, mats: dict):
        for bid, M in mats.items():
            i = self.index.get(bid)
            if i is not None:
                self.R[i] = np.asarray(M)[:3, :3]
                self.t[i] = np.asarray(M)[:3, 3]

    def _state(self):
        return self.R.copy(), self.t.copy()

    def _restore(self, s):
        self.R, self.t = s[0].copy(), s[1].copy()

    def _apply(self, dy):
        """Apply a step in scaled coordinates: per body [translation of the centre (3), rotation * radius (3)]."""
        n = self.n
        if not n:
            return
        dy = dy.reshape(n, 6)
        dR = Rotation.from_rotvec(dy[:, 3:] / self.rad[:n, None]).as_matrix()
        c = np.einsum("nij,nj->ni", self.R[:n], self.c0[:n]) + self.t[:n]
        Rn = dR @ self.R[:n]
        self.R[:n] = Rn
        self.t[:n] = c + dy[:, :3] - np.einsum("nij,nj->ni", Rn, self.c0[:n])

    def _renormalise(self):
        n = self.n
        if n:
            self.R[:n] = Rotation.from_matrix(self.R[:n]).as_matrix()

    # ------------------------------------------------------------------ equations
    def _frames(self):
        R, t = self.R, self.t
        Ra, Rb = R[self.ia], R[self.ib]
        Aa = Ra @ self.Fa[:, :3, :3]
        Ab = Rb @ self.Fb[:, :3, :3]
        pa = np.einsum("kij,kj->ki", Ra, self.Fa[:, :3, 3]) + t[self.ia]
        pb = np.einsum("kij,kj->ki", Rb, self.Fb[:, :3, 3]) + t[self.ib]
        return Ra, Rb, Aa, Ab, pa, pb

    def values(self):
        """(K, 6) placement of each moving connector in its reference connector's frame."""
        return self._values(*self._frames())[0]

    def _values(self, Ra, Rb, Aa, Ab, pa, pb):
        K = self.K
        v = pa - pb
        U = Ab.transpose(0, 2, 1)                       # rows = reference axes x, y, z (world)
        val = np.zeros((K, 6))
        val[:, :3] = np.einsum("kij,kj->ki", U, v)
        full = self.full
        if full.any():
            e = Rotation.from_matrix(Aa[full] @ Ab[full].transpose(0, 2, 1)).as_rotvec()
            val[full, 3:] = np.einsum("kij,kj->ki", U[full], e)
        sw = ~full
        if sw.any():
            za, zb, xa = Aa[sw, :, 2], Ab[sw, :, 2], Aa[sw, :, 0]
            xb, yb = Ab[sw, :, 0], Ab[sw, :, 1]
            nrm = _cross(zb, za)
            s = np.linalg.norm(nrm, axis=1)
            c = np.einsum("ki,ki->k", zb, za)
            ang = np.arctan2(s, c)
            ok = s > 1e-12
            axis = np.where(ok[:, None], nrm / np.where(ok, s, 1.0)[:, None], xb)   # anti-parallel: turn about the reference X
            swing = axis * ang[:, None]
            # undo the swing on the moving X axis, then measure the twist about the reference Z
            ca, sa = np.cos(ang)[:, None], np.sin(ang)[:, None]
            x2 = xa * ca - _cross(axis, xa) * sa + axis * np.einsum("ki,ki->k", axis, xa)[:, None] * (1 - ca)
            val[sw, 3] = np.einsum("ki,ki->k", swing, xb)
            val[sw, 4] = np.einsum("ki,ki->k", swing, yb)
            val[sw, 5] = np.arctan2(np.einsum("ki,ki->k", x2, yb), np.einsum("ki,ki->k", x2, xb))
            fo = self.follow
            if fo.any():                                     # the same angle, on the turn next to where it was last
                val[fo, 5] += TWO_PI * np.round((self.prev5[fo] - val[fo, 5]) / TWO_PI)
        return val, v, U

    def _track(self, val=None):
        """Remember the twist angles of the poses just accepted (the next ones are counted from there)."""
        if self.K:
            self.prev5 = (self.values() if val is None else val)[:, 5].copy()

    def _eval(self, sticky=None, jac=True, limits=True, all_rows=False):
        """Residuals r (m,) and Jacobian J (m, 6n) in scaled units, for the locked rows and the active limit rows.

        sticky: (K, 6) bool array of limit rows that became active earlier in this solve; updated in place.
        all_rows: also the rows of mates the solver cannot influence (both sides grounded), for reporting."""
        K, n = self.K, self.n
        if not K:
            val0 = np.zeros((0, 6))
            tail = self._tail(val0, jac, all_rows)
            return tail[0], (tail[1] if jac else None), val0, np.zeros((0, 6), bool)
        Ra, Rb, Aa, Ab, pa, pb = fr = self._frames()
        val, v, U = self._values(*fr)
        res = val - self.target
        # a locked twist goes back the short way; a driven one is an angle that counts turns
        res[:, 5] = np.where(self.full | self.driven5, res[:, 5], _wrap(res[:, 5]))
        active = self.lock.copy()
        if limits and self.limited.any():
            excess = val - np.clip(val, self.lo, self.hi)
            viol = self.limited & (np.abs(excess) > 1e-10)
            if sticky is not None:
                sticky |= viol
                viol = sticky & self.limited
            res = np.where(self.limited & ~self.lock, excess, res)
            active |= viol
        if not all_rows:
            active &= self.movable[:, None]
        res = res.copy()
        res[:, 3:] *= self.L
        r = res[active]
        tail = self._tail(val, jac, all_rows)
        if not jac:
            return (np.concatenate([r, tail[0]]) if tail[0].size else r), None, val, active
        ca = np.einsum("kij,kj->ki", Ra, self.c0[self.ia]) + self.t[self.ia]
        cb = np.einsum("kij,kj->ki", Rb, self.c0[self.ib]) + self.t[self.ib]
        ra, rb = pa - ca, pb - cb
        Ja = np.zeros((K, 6, 6))
        Jb = np.zeros((K, 6, 6))
        Ja[:, :3, :3] = U
        Ja[:, :3, 3:] = _cross(ra[:, None, :], U)
        Ja[:, 3:, 3:] = U * self.L
        Jb[:, :3, :3] = -U
        Jb[:, :3, 3:] = _cross(U, v[:, None, :]) - _cross(rb[:, None, :], U)
        Jb[:, 3:, 3:] = -U * self.L
        Ja[:, :, 3:] /= self.rad[self.ia][:, None, None]
        Jb[:, :, 3:] /= self.rad[self.ib][:, None, None]
        Jg = np.zeros((K, 6, n + 1, 6))
        k = np.arange(K)
        Jg[k, :, self.ia, :] = Ja                        # (mate, body) pairs are unique within each statement
        Jg[k, :, self.ib, :] += Jb
        Jall = Jg[:, :, :n, :].reshape(K * 6, n * 6)
        J = Jall[active.reshape(-1)]
        if tail[0].size:
            rows = [J]
            for rel in self.relations:
                row = np.zeros(6 * n)
                for k, comp, c in rel["terms"]:
                    row += (c / self.L if comp >= 3 else c) * Jall[k * 6 + comp]
                rows.append((row * (self.L if rel["angular"] else 1.0))[None, :])
            if tail[1] is not None and tail[1].shape[0]:
                rows.append(tail[1])
            J = np.vstack(rows)
            r = np.concatenate([r, tail[0]])
        return r, J, val, active

    def _tail(self, val, jac=True, all_rows=False):
        """Residuals of the relations and of the extras (and the Jacobian rows of the extras)."""
        n = self.n
        out = [(sum(c * val[k, row] for k, row, c in rel["terms"]) - rel["c"]) * (self.L if rel["angular"] else 1.0) for rel in self.relations]
        Jx = []
        for e in self.extras:
            ia, ib = e["ia"], e["ib"]
            if ia == n and ib == n and not all_rows:
                continue
            f, grads = _tangent(e, self.R[ia], self.t[ia], self.R[ib], self.t[ib], self.L)
            out.extend(f)
            if not jac:
                continue
            for (gPa, gDa, gPb, gDb, Pa, Pb, Da, Db) in grads:
                row = np.zeros((n + 1, 6))
                for i, gP, gD, P, D in ((ia, gPa, gDa, Pa, Da), (ib, gPb, gDb, Pb, Db)):
                    c = self.R[i] @ self.c0[i] + self.t[i]
                    row[i, :3] += gP
                    row[i, 3:] += (_cross(P - c, gP) + _cross(D, gD)) / self.rad[i]
                Jx.append(row[:n].reshape(-1))
        return np.asarray(out, float), (np.array(Jx, float).reshape(len(Jx), 6 * n) if jac else None)

    def _tail_ids(self, all_rows=True) -> list:
        """One (id, number of rows) per relation and extra, in the order _tail() lists their residuals."""
        ids = [(rel["id"], 1) for rel in self.relations]
        ids += [(e["id"], e["rows"]) for e in self.extras if all_rows or e["ia"] != self.n or e["ib"] != self.n]
        return ids

    # ------------------------------------------------------------------ solve
    @_single
    def solve(self, max_iter=80, tol=1e-9, sticky=None, turn_cost=20.0) -> dict:
        """Bring the mates together, moving as little as possible from the current poses."""
        n = self.n
        if sticky is None:
            sticky = np.zeros((self.K, 6), bool)
        r, J, v0, _ = self._eval(sticky)
        if self.K:
            self.prev5 = v0[:, 5].copy()
        lam = 0.0
        steps = 0
        if self.tracked and r.size:                         # far-away angles are walked there a radian at a time
            max_iter = max(max_iter, int(np.abs(r).max() / self.L) * 2 + 60)
        # "as little as possible" counts turning a part as more than sliding it (by turn_cost), so a gap is closed by
        # moving the part over, and parts only turn where a mate asks for it
        sw = np.ones(6 * n)
        sw.reshape(n, 6)[:, 3:] = 1.0 / turn_cost
        if n and r.size:
            for it in range(1, max_iter + 1):
                err = float(np.linalg.norm(r))
                if np.abs(r).max() < tol:
                    break
                g = J.T @ r
                jn = float(np.linalg.norm(J))
                if np.linalg.norm(g) <= 1e-9 * jn * err:
                    break                                   # stationary: the mates contradict each other
                took = False
                for trial in range(14):
                    # a full step first; if it overshoots, shorter along the same direction, then more damping
                    if trial in (0, 4, 6) or trial > 7:
                        dy = sw * _min_norm_step(J * sw, r, lam)
                        alpha = 1.0
                        if self.tracked:
                            rot = float(np.abs(dy.reshape(n, 6)[:, 3:] / self.rad[:n, None]).max())
                            if rot > 1.0:
                                dy *= 1.0 / rot
                    saved = self._state()
                    st_saved = sticky.copy()
                    self._apply(alpha * dy)
                    r2, J2, v2, _ = self._eval(sticky)
                    e2 = float(np.linalg.norm(r2))
                    if not r2.size or e2 < err * (1 - 1e-6) or np.abs(r2).max() < tol:
                        r, J = r2, J2
                        self._track(v2)
                        took = True
                        steps += 1
                        break
                    self._restore(saved)
                    sticky[:] = st_saved
                    if trial < 3:
                        alpha *= 0.4
                    else:
                        lam = max(lam * 8.0, 1e-6 * jn * jn)
                if not took:
                    break
                lam = lam * 0.2 if lam > 1e-10 * jn * jn else 0.0
        self.iterations = steps                             # steps taken (0: the poses already satisfied the mates)
        self._renormalise()
        return self.report(sticky)

    def report(self, sticky=None, tol=1e-6) -> dict:
        """Per-mate residuals (mm; rotations as mm at the typical radius), free values, and whether all mates hold."""
        r, _, val, active = self._eval(sticky, jac=False, all_rows=True)
        K = self.K
        res = np.zeros((K, 6))
        nm = int(active.sum()) if K else 0
        if K:
            res[active] = r[:nm]
        worst = np.abs(res).max(axis=1) if K else np.zeros(0)
        mates = {mid: {"residual": float(worst[k]), "ok": bool(worst[k] < tol), "values": val[k].tolist()}
                 for k, mid in enumerate(self.mate_ids)}
        at = nm
        for tid, rows in self._tail_ids():
            w = float(np.abs(r[at:at + rows]).max())
            mates[tid] = {"residual": w, "ok": w < tol, "values": None}
            at += rows
        bad = [m["residual"] for m in mates.values()]
        return {"ok": all(m["ok"] for m in mates.values()), "iterations": self.iterations,
                "residual": max(bad, default=0.0), "mates": mates}

    # ------------------------------------------------------------------ degrees of freedom
    @_single
    def analyse(self, tol=1e-7, order=None) -> dict:
        """Degrees of freedom left: of the whole assembly, and of each body in two ways:

        bodies: how many independent ways the body can still move, alone or together with others (a link at the end
                of a chain of three hinges: 3).  0 means it cannot be dragged.
        joints: the freedom each body adds when the bodies are counted one after the other in `order` (ids; default
                the order given), i.e. its freedom against the ones before it: every link of that chain shows 1, and
                the numbers add up to the freedom of the assembly.
        Also the number of redundant equations."""
        n = self.n
        _, J, _, _ = self._eval(None, limits=False)
        if not n:
            return {"dof": 0, "bodies": {}, "joints": {}, "redundant": int(J.shape[0]), "rank": 0}
        if J.shape[0] == 0:
            return {"dof": 6 * n, "bodies": {bid: 6 for bid in self.ids}, "joints": {bid: 6 for bid in self.ids}, "redundant": 0, "rank": 0}
        # bodies no equation touches keep all six and need no algebra (a hundred loose screws stay cheap)
        used = np.abs(J).reshape(J.shape[0], n, 6).max(axis=(0, 2)) > 0
        idx = np.flatnonzero(used)
        bodies = {bid: 6 for bid in self.ids}
        joints = dict(bodies)
        if not idx.size:
            return {"dof": 6 * n, "bodies": bodies, "joints": joints, "redundant": int(J.shape[0]), "rank": 0}
        Ju = J.reshape(J.shape[0], n, 6)[:, idx, :].reshape(J.shape[0], -1)
        # rank and null space from a pivoted QR of J^T (cheaper and steadier under load than an SVD)
        Q, Rm, _ = _qr(Ju.T, pivoting=True, check_finite=False)
        d = np.abs(np.diag(Rm))
        rank = int((d > tol * max(d[0], 1e-30)).sum()) if d.size else 0
        N = Q[:, rank:]                                     # (6 * used bodies, their freedom)
        pos = {int(i): k for k, i in enumerate(idx)}
        for i in idx:
            blk = N[6 * pos[int(i)]:6 * pos[int(i)] + 6]
            bodies[self.ids[i]] = int(np.linalg.matrix_rank(blk, tol=1e-6)) if blk.shape[1] else 0
        seq = [self.index[b] for b in (order or self.ids) if b in self.index]
        seq += [i for i in range(n) if i not in set(seq)]
        basis = np.zeros((0, N.shape[1]))
        for i in seq:
            if i not in pos:
                continue
            blk = N[6 * pos[i]:6 * pos[i] + 6]
            add = 0
            if blk.shape[1]:
                rest = blk - (blk @ basis.T) @ basis
                u, sv, vt = np.linalg.svd(rest, full_matrices=False)
                add = int((sv > 1e-6).sum())
                if add:
                    basis = np.vstack([basis, vt[:add]])
            joints[self.ids[i]] = add
        return {"dof": 6 * n - rank, "bodies": bodies, "joints": joints, "redundant": int(J.shape[0] - rank), "rank": rank}

    # ------------------------------------------------------------------ dragging
    def drag_begin(self, body, point):
        """Grab `point` (world, at the current poses) on a body.  Returns False when the body cannot move at all."""
        i = self.index.get(body)
        if i is None:
            self.drag_state = None
            return False
        # the point in the body's start coordinates, so it follows the body
        g0 = self.R[i].T @ (np.asarray(point, float) - self.t[i])
        self.drag_state = {"i": i, "g0": g0}
        return True

    @_single
    def drag(self, origin, direction, max_iter=14, tol=1e-9, rot_cost=1e4) -> dict:
        """Pull the grabbed point toward the line (origin, direction) (the cursor ray) with every mate held."""
        ds = self.drag_state
        n = self.n
        if ds is None or not n:
            return self.report()
        i = ds["i"]
        d = np.asarray(direction, float)
        d = d / np.linalg.norm(d)
        e1 = _cross(d, [0.0, 0.0, 1.0])
        if np.linalg.norm(e1) < 1e-6:
            e1 = _cross(d, [1.0, 0.0, 0.0])
        e1 /= np.linalg.norm(e1)
        e2 = _cross(d, e1)
        P = np.stack([e1, e2])                              # the two directions across the ray
        o = np.asarray(origin, float)
        W2 = np.ones(6 * n)
        W2.reshape(n, 6)[:, 3:] = rot_cost ** 2             # rotations cost far more: a free part follows the cursor without turning
        sticky = np.zeros((self.K, 6), bool)
        mu = 1e-11
        if self.tracked:                                    # a geared part may have to turn many times to follow the cursor
            max_iter = max(max_iter, 60)

        def pull():
            g = self.R[i] @ ds["g0"] + self.t[i]
            return g, P @ (g - o)

        prev = None
        it = 0
        for it in range(1, max_iter + 1):
            r, J, val, _ = self._eval(sticky)
            if self.K:
                self.prev5 = val[:, 5].copy()               # where the angles are now (each step is well under half a turn)
            g, rd = pull()
            cost = float(np.linalg.norm(rd))
            rmax = float(np.abs(r).max()) if r.size else 0.0
            held = rmax < 1e-6
            # close enough to the cursor (the exact solve below removes what is left on the mates), or no closer to get
            if (cost < 1e-5 and rmax < 1e-3) or (held and prev is not None and abs(prev - cost) < 1e-6 * (1.0 + cost)):
                break
            prev = cost
            c = self.R[i] @ self.c0[i] + self.t[i]
            Jd = np.zeros((2, 6 * n))
            Jd[:, 6 * i:6 * i + 3] = P
            Jd[:, 6 * i + 3:6 * i + 6] = _cross(g - c, P) / self.rad[i]
            # the mates have priority: split the unknowns into the directions the mates control (range of J^T) and
            # the freedom they leave (its null space N), from one pivoted QR of J^T
            dfix = 0.0
            if J.shape[0]:
                Q, Rm, piv = _qr(J.T, pivoting=True, check_finite=False)
                dg = np.abs(np.diag(Rm))
                k = int((dg > 1e-8 * max(dg[0], 1e-30)).sum()) if dg.size else 0
                N = Q[:, k:]
                if not held and k:                           # back onto the mates, by the shortest way
                    dfix = Q[:, :k] @ solve_triangular(Rm[:k, :k].T, -r[piv[:k]], lower=True, check_finite=False)
            else:
                N = np.eye(6 * n)
            if not N.shape[1]:
                if held:
                    break
                self._apply(dfix)
                continue
            # the pull, inside that freedom: least squares, and among equal answers the one that turns parts least
            A = Jd @ N
            b = -(rd + (Jd @ dfix if not held else 0.0))
            dpull = N @ _spd_solve(A.T @ A + mu * ((N.T * W2) @ N), A.T @ b)
            # keep each step inside the range where the linearisation is good
            rot = np.abs(dpull.reshape(n, 6)[:, 3:] / self.rad[:n, None]).max()
            if rot > 0.35:
                dpull *= 0.35 / rot
            # line search on the pull: when the cursor cannot be reached (a part on a hinge pulled outward) the full
            # step overshoots, and the best fraction of it is what converges
            saved = self._state()
            best_a, best_c = 0.0, cost
            alpha = 1.0
            for _ in range(7):
                self._apply(dfix + alpha * dpull)
                ca = float(np.linalg.norm(pull()[1]))
                self._restore(saved)
                if ca < best_c:
                    best_a, best_c = alpha, ca
                elif best_a:
                    break
                alpha *= 0.5
            if not best_a and held:
                break
            self._apply(dfix + best_a * dpull)
        self.iterations = it
        # the last pull leaves a second-order drift on the mates: close it
        rep = self.solve(max_iter=6, tol=tol, sticky=sticky)
        rep["iterations"] += it
        return rep


# ---------------------------------------------------------------------------------------------- tangent surfaces
def _tangent(e, Ra, ta, Rb, tb, L):
    """Residuals of a tangent constraint and, for each, the gradients against the two surfaces' points and directions:
    ([f, ...], [(dPa, dDa, dPb, dDb, Pa, Pb, Da, Db), ...]) with P = a point of the surface (plane: on it; cylinder: on
    its axis; sphere: its centre) and D = its direction (plane normal / cylinder axis), in world coordinates now."""
    ga, gb = e["ga"], e["gb"]
    Pa, Pb = Ra @ np.asarray(ga["p"], float) + ta, Rb @ np.asarray(gb["p"], float) + tb
    Da, Db = Ra @ np.asarray(ga.get("d", (0, 0, 1)), float), Rb @ np.asarray(gb.get("d", (0, 0, 1)), float)
    ra, rb = float(ga.get("r") or 0.0), float(gb.get("r") or 0.0)
    ta_, tb_ = ga["type"], gb["type"]
    sign = float(e.get("sign") or 1.0)
    z = np.zeros(3)
    if tb_ == "plane" or ta_ == "plane":
        swap = ta_ == "plane"                               # (plane, other): work with the plane as b
        if swap:
            Pa, Pb, Da, Db, ra, ta_ = Pb, Pa, Db, Da, rb, tb_
        w = Pa - Pb
        out_f, out_g = [], []
        if ta_ == "cylinder":                               # the axis lies in a plane parallel to the face ...
            out_f.append(float(Db @ Da) * L)
            if np.linalg.norm(_cross(Da, Db)) < 1e-7:
                # standing exactly square on the face: no way to fall is better than another, so pick one
                u = _cross(Da, [0.0, 1.0, 0.0] if abs(Da[1]) < 0.9 else [1.0, 0.0, 0.0])
                out_g.append((z, L * u / np.linalg.norm(u), z, z))
            else:
                out_g.append((z, L * Db, z, L * Da))
        out_f.append(float(Db @ w) - sign * ra)             # ... one radius away from it (a sphere: its centre)
        out_g.append((Db, z, -Db, w))
        if swap:
            out_g = [(gPb, gDb, gPa, gDa) for gPa, gDa, gPb, gDb in out_g]
            Pa, Pb, Da, Db = Pb, Pa, Db, Da
        return out_f, [(*g, Pa, Pb, Da, Db) for g in out_g]
    R = abs(ra - rb) if e.get("inside") else ra + rb
    w = Pa - Pb
    if ta_ == "sphere" and tb_ == "sphere":
        d = float(np.linalg.norm(w)) or 1e-12
        u = w / d
        return [d - R], [(u, z, -u, z, Pa, Pb, Da, Db)]
    if "sphere" in (ta_, tb_):                              # sphere against a cylinder: centre to axis
        swap = tb_ == "sphere"
        if swap:
            w, Dl = -w, Da
        else:
            Dl = Db
        q = w - (w @ Dl) * Dl
        d = float(np.linalg.norm(q)) or 1e-12
        u = q / d
        gD = -(w @ Dl) * u
        g = (-u, gD, u, z) if swap else (u, z, -u, gD)
        return [d - R], [(*g, Pa, Pb, Da, Db)]
    nrm = _cross(Da, Db)                                    # two cylinders: distance between the axes
    ln = float(np.linalg.norm(nrm))
    if e.get("parallel") or ln < 1e-9:                      # parallel axes: a point of one axis to the other axis
        q = w - (w @ Db) * Db
        d = float(np.linalg.norm(q)) or 1e-12
        u = q / d
        return [d - R], [(u, z, -u, -(w @ Db) * u, Pa, Pb, Da, Db)]
    nh = nrm / ln
    s0 = 1.0 if w @ nh >= 0 else -1.0
    wp = w - (w @ nh) * nh
    return [s0 * float(w @ nh) - R], [(s0 * nh, s0 * _cross(Db, wp) / ln, -s0 * nh, s0 * _cross(wp, Da) / ln, Pa, Pb, Da, Db)]
