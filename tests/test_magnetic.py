"""Validation of Anvil's magnetostatic solvers (see docs/fea_magnetic.md for the full table).

Runs in a few minutes on 16 cores.

Reference numbers:
  * FEMM 4.2 runs made for this module: tests/femm_ref/*.lua -> *.csv (FEMM's first-order mesh
    converges from above; we compare with its finest mesh and with an h^2 extrapolation).
  * Akoun & Yonnet (1984) closed form for two cuboid magnets (checked against brute-force
    surface-charge integration below).
"""
import csv
import math
import os
import sys

import numpy as np
import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
REF = os.path.join(HERE, "femm_ref")
sys.path.insert(0, os.path.join(HERE, ".."))
sys.path.insert(0, REF)

from anvil.fea import magmaterials as mm  # noqa: E402
from anvil.fea.magnetic2d import solve_magnetostatic_2d  # noqa: E402
import cases2d  # noqa: E402

slow = pytest.mark.skipif(not os.environ.get("ANVIL_SLOW"), reason="slow: set ANVIL_SLOW=1")

MU0 = mm.MU0


# ----------------------------------------------------------------------------- helpers
def femm(fname, **match):
    """FEMM force rows from a reference CSV -> {mesh scale: force}."""
    out = {}
    with open(os.path.join(REF, fname)) as f:
        for r in csv.DictReader(f):
            if not r.get("label") or r["label"] == "DONE":
                continue
            if all(str(r.get(k)) == str(v) for k, v in match.items()):
                key = "Fy" if "Fy" in r else ("Fy_plate" if "Fy_plate" in r else "Fz_disk")
                out[float(r["ms"])] = float(r[key])
    return out


def femm_extrap(pts):
    """Mesh-converged FEMM estimate from the two finest meshes (assuming error ~ h^2)."""
    (m1, f1), (m2, f2) = sorted(pts.items())[:2]
    return f1 - (f2 - f1) * m1 ** 2 / (m2 ** 2 - m1 ** 2)


def solve2d(case, **kw):
    regs, prob, depth, groups = case
    return solve_magnetostatic_2d(regs, prob, depth=depth, force_groups=groups, flux_lines=0, **kw)


def _ln_r_minus(r, u, v, w):
    s = v * v + w * w
    return math.log(max(s, 1e-300)) - math.log(r + u) if u > 0 else math.log(max(r - u, 1e-300))


def akoun_yonnet(J1, dims1, J2, dims2, c2):
    """Force (N) on cuboid magnet 2 (centre c2, m) from cuboid magnet 1 (centred at the origin);
    both magnetised +z with polarisations J1, J2 (T); dims = full edge lengths (m)."""
    a, b, c = [d / 2 for d in dims1]
    A, B, C = [d / 2 for d in dims2]
    F = np.zeros(3)
    for i in (0, 1):
        for j in (0, 1):
            u = c2[0] + (-1) ** j * A - (-1) ** i * a
            for k in (0, 1):
                for l in (0, 1):
                    v = c2[1] + (-1) ** l * B - (-1) ** k * b
                    for p in (0, 1):
                        for q in (0, 1):
                            w = c2[2] + (-1) ** q * C - (-1) ** p * c
                            r = math.sqrt(u * u + v * v + w * w)
                            at = math.atan2(u * v, r * w) if w != 0 else 0.0
                            lu, lv = _ln_r_minus(r, u, v, w), _ln_r_minus(r, v, u, w)
                            fx = 0.5 * (v * v - w * w) * lu + (u * v * lv if u * v else 0) + v * w * at + 0.5 * r * u
                            fy = 0.5 * (u * u - w * w) * lv + (u * v * lu if u * v else 0) + u * w * at + 0.5 * r * v
                            fz = -(u * w * lu if u * w else 0) - (v * w * lv if v * w else 0) + u * v * at - r * w
                            F += (-1) ** (i + j + k + l + p + q) * np.array([fx, fy, fz])
    return J1 * J2 / (4 * math.pi * MU0) * F


def charge_force(J1, dims1, J2, dims2, c2, n=30):
    """Brute-force surface-charge model (independent check of akoun_yonnet)."""
    x, w = np.polynomial.legendre.leggauss(n)

    def face(cx, cy, z, hx, hy):
        X, Y = np.meshgrid(cx + hx * x, cy + hy * x, indexing="ij")
        return np.c_[X.ravel(), Y.ravel(), np.full(X.size, z)], (np.outer(w, w) * hx * hy).ravel()

    a, b, c = [d / 2 for d in dims1]
    A, B, C = [d / 2 for d in dims2]
    f1 = [(face(0, 0, c, a, b), J1), (face(0, 0, -c, a, b), -J1)]
    f2 = [(face(c2[0], c2[1], c2[2] + C, A, B), J2), (face(c2[0], c2[1], c2[2] - C, A, B), -J2)]
    F = np.zeros(3)
    for (P1, W1), s1 in f1:
        for (P2, W2), s2 in f2:
            d = P2[:, None, :] - P1[None, :, :]
            F += s1 * s2 * np.einsum("ijk,ij,i,j->k", d, np.linalg.norm(d, axis=2) ** -3, W2, W1)
    return F / (4 * math.pi * MU0)


# ----------------------------------------------------------------------------- materials
def test_bh_curve_matches_femm_pointwise():
    """FEMM element values (B, H) in a deeply saturated 1018 sheet lie on our curve."""
    c = mm.resolve({"kind": "iron", "bh": "1018 Steel"}).curve
    cf = mm.resolve({"kind": "iron", "bh": "1018 Steel", "extrapolate": "femm"}).curve
    rows = [r for r in csv.DictReader(open(os.path.join(REF, "r04_bh_probe.csv"))) if r["region"] == "steel"]
    d = np.array([[float(r[k]) for k in ("B1", "B2", "H1", "H2")] for r in rows])
    B, H = np.hypot(d[:, 0], d[:, 1]), np.hypot(d[:, 2], d[:, 3])
    inside = B <= c.Bmax
    assert inside.sum() > 1000 and (~inside).sum() > 20
    assert np.max(np.abs(c.H(B[inside]) / H[inside] - 1)) < 1e-9          # identical spline
    assert np.max(np.abs(cf.H(B) / H - 1)) < 1e-9                           # FEMM tail option
    assert np.max(np.abs(c.H(B[~inside]) / H[~inside] - 1)) < 0.01          # mu0 tail: < 1 % off


def test_magnet_model_matches_femm_pointwise():
    """FEMM nonlinear PM law H + Hc m = h(|B|) B/|B| (magnet at 60 deg) reproduced exactly."""
    m = mm.resolve({"kind": "magnet", "grade": "NdFeB 52 MGOe",
                    "direction": [math.cos(math.pi / 3), math.sin(math.pi / 3)]}, dim=2)
    rows = [r for r in csv.DictReader(open(os.path.join(REF, "r04_bh_probe.csv"))) if r["region"] == "magnet"]
    d = np.array([[float(r[k]) for k in ("B1", "B2", "H1", "H2")] for r in rows])
    H, _, _ = m.h_of_b(d[:, :2], m.hc_vector(2))
    assert np.max(np.linalg.norm(H - d[:, 2:], axis=1)) < 1e-6 * m.Hc


def test_material_library():
    n52 = mm.resolve({"kind": "magnet", "grade": "NdFeB 52 MGOe", "direction": [0, 0, 1]})
    assert abs(n52.Br - 1.478) < 1e-9 and n52.Hc == 891300
    lin = mm.resolve({"kind": "magnet", "Br": 1.3, "mu_r": 1.05, "direction": [1, 0, 0]})
    assert abs(lin.Hc * MU0 * 1.05 - 1.3) < 1e-12
    for g in ["N35", "N42", "N52", "N42SH", "SmCo", "C8", "Ceramic 8"]:
        m = mm.resolve({"kind": "magnet", "grade": g, "direction": [0, 0, 1]})
        assert 0.2 < m.Br < 1.6
    for name in ["1018 Steel", "1010 Steel", "1020 Steel", "M-19 Steel", "416 Stainless Steel", "Pure Iron"]:
        c = mm.resolve({"kind": "iron", "bh": name}).curve
        Bt = np.linspace(0, 3.5, 400)
        Ht = c.H(Bt)
        assert np.all(np.diff(Ht) > 0)                                     # monotone
        assert np.allclose(c.B(Ht), Bt, atol=1e-6)                          # inverse consistent
        assert abs(c.dHdB(np.array([3.4]))[0] * MU0 - 1) < 1e-12            # mu0 tail
    assert mm.resolve({"kind": "iron", "bh": "304 Stainless Steel"}).mu_r == 1.0
    custom = mm.resolve({"kind": "iron", "bh": [[0, 0], [100, 0.5], [1000, 1.4], [10000, 1.8]]})
    assert abs(custom.curve.B(np.array([1000.0]))[0] - 1.4) < 1e-9


def test_akoun_yonnet_reference_is_right():
    for d1, d2, c2 in [((0.02, 0.01, 0.01), (0.015, 0.012, 0.008), (0.003, 0.002, 0.015)),
                       ((0.02, 0.02, 0.01), (0.02, 0.02, 0.01), (0.0, 0.0, 0.012))]:
        fa, fb = akoun_yonnet(1.2, d1, 1.2, d2, c2), charge_force(1.2, d1, 1.2, d2, c2, n=40)
        assert np.max(np.abs(fa - fb)) < 1e-5 * np.max(np.abs(fb))


# ----------------------------------------------------------------------------- 2D vs FEMM
def test_2d_single_magnet_thick_plate_vs_femm():
    F = solve2d(cases2d.single_plate())["forces"][0][1]
    ref = femm_extrap(femm("r03_single_plate.csv", label="single_1018"))
    assert abs(F / ref - 1) < 0.01


def test_2d_axisymmetric_vs_femm():
    for label, td in (("axi_1018", 6.0), ("axi_lin", 6.0)):
        mag, st = ("LinMag", "LinSteel") if label == "axi_lin" else ("NdFeB 52 MGOe", "1018 Steel")
        r = solve2d(cases2d.axi_disk(td=td, mag=mag, disk=st))
        ref = femm_extrap(femm("r03_axi.csv", label=label))
        assert abs(r["forces"][0][1] / ref - 1) < 0.01
        assert abs(r["forces"][0][1] + r["forces"][1][1]) < 2e-3 * abs(ref)


def test_2d_axisymmetric_coaxial_magnets_analytic():
    """Two coaxial cylinders (rigid, mu_r = 1): axisymmetric force vs the 3D charge-model integral."""
    R, h, g, Br = 10.0, 8.0, 3.0, 1.2
    m = {"kind": "magnet", "Br": Br, "mu_r": 1.0, "direction": [0, 1]}
    regs = [{"outer": cases2d.rect(0, 0, R, h), "material": m},
            {"outer": cases2d.rect(0, h + g, R, 2 * h + g), "material": m}]
    r = solve_magnetostatic_2d(regs, "axisymmetric", force_groups=[[1]], flux_lines=0)
    # disc-disc charge interaction by quadrature (rings), F on the upper magnet
    n = 48
    x, w = np.polynomial.legendre.leggauss(n)
    rr = (x + 1) / 2 * R * 1e-3
    wr = w / 2 * R * 1e-3
    ph = np.linspace(0, 2 * np.pi, 361)[:-1]
    F = 0.0
    for z1, s1 in ((h, 1), (0, -1)):
        for z2, s2 in ((2 * h + g, 1), (h + g, -1)):
            dz = (z2 - z1) * 1e-3
            r1, r2, P = np.meshgrid(rr, rr, ph, indexing="ij")
            d2 = r1 ** 2 + r2 ** 2 - 2 * r1 * r2 * np.cos(P) + dz ** 2
            k = dz / d2 ** 1.5
            F += s1 * s2 * np.einsum("ijk,i,j->", k * r1 * r2, wr, wr) * (2 * np.pi / len(ph)) * 2 * np.pi
    F *= Br * Br / (4 * math.pi * MU0)
    assert F < 0                                              # attraction (force on the upper magnet is -z)
    assert abs(r["forces"][0][1] / F - 1) < 0.005             # measured 0.14 %


def test_2d_outputs_shape():
    r = solve_magnetostatic_2d(cases2d.single_plate()[0], "planar", depth=50.8, force_groups=[[0]], flux_lines=12)
    m = r["mesh"]
    T, N = len(m["tris"]), len(m["nodes"])
    assert m["nodes"].shape == (N, 2) and m["tris"].shape == (T, 3) and m["region"].shape == (T,)
    assert r["B"].shape == (T, 2) and r["Bmag_nodal"].shape == (N,) and r["A"].shape == (N,)
    assert len(r["flux_lines"]) >= 12 and r["flux_lines"][0].shape[1] == 2


# ----------------------------------------------------------------------------- 3D
def _box(dx, dy, dz, cx=0.0, cy=0.0, cz=0.0):
    from build123d import Box, Pos
    return (Pos(cx, cy, cz) * Box(dx, dy, dz)).wrapped


def test_3d_two_cuboids_vs_akoun_yonnet():
    from anvil.fea.magnetic3d import solve_magnetostatic_3d
    d, gap = (20.0, 20.0, 10.0), 2.0
    m = {"kind": "magnet", "Br": 1.2, "mu_r": 1.0, "direction": [0, 0, 1]}
    r = solve_magnetostatic_3d([_box(*d), _box(*d, cz=d[2] + gap)], [m, m], [[1], [0]])
    ref = akoun_yonnet(1.2, [x * 1e-3 for x in d], 1.2, [x * 1e-3 for x in d], (0, 0, (d[2] + gap) * 1e-3))[2]
    F1, F0 = np.array(r["forces"][0]), np.array(r["forces"][1])
    assert abs(F1[2] / ref - 1) < 0.01                       # measured -0.26 %
    assert np.linalg.norm(F1 + F0) < 0.005 * abs(ref)
    assert np.hypot(F1[0], F1[1]) < 0.005 * abs(ref)
    assert np.linalg.norm(r["torques"][0]) < 1e-3


def test_3d_offset_cuboids_vs_akoun_yonnet():
    """Laterally offset, different sizes: checks all three force components."""
    from anvil.fea.magnetic3d import solve_magnetostatic_3d
    d1, d2, c2 = (20.0, 10.0, 10.0), (15.0, 12.0, 8.0), (6.0, 3.0, 15.0)
    m = {"kind": "magnet", "Br": 1.2, "mu_r": 1.0, "direction": [0, 0, 1]}
    r = solve_magnetostatic_3d([_box(*d1), _box(*d2, *c2)], [m, m], [[1]])
    ref = akoun_yonnet(1.2, [x * 1e-3 for x in d1], 1.2, [x * 1e-3 for x in d2], [x * 1e-3 for x in c2])
    F = np.array(r["forces"][0])
    assert np.linalg.norm(F - ref) < 0.02 * np.linalg.norm(ref)


def test_3d_magnet_on_thick_plate_vs_image():
    """Rigid magnet 2 mm above a thick mu_r = 5000 plate ~ magnet + its mirror image."""
    from anvil.fea.magnetic3d import solve_magnetostatic_3d
    d, gap, mur = (20.0, 20.0, 10.0), 2.0, 5000.0
    m = {"kind": "magnet", "Br": 1.2, "mu_r": 1.0, "direction": [0, 0, 1]}
    plate = _box(200.0, 200.0, 40.0, cz=-20.0)
    mag = _box(*d, cz=gap + d[2] / 2)
    r = solve_magnetostatic_3d([plate, mag], [{"kind": "linear", "mu_r": mur}, m], [[1], [0]])
    k = (mur - 1) / (mur + 1)
    ref = akoun_yonnet(1.2, [x * 1e-3 for x in d], 1.2 * k, [x * 1e-3 for x in d], (0, 0, (2 * gap + d[2]) * 1e-3))[2]
    assert abs(r["forces"][0][2] / ref - 1) < 0.03
    assert abs(r["forces"][0][2] + r["forces"][1][2]) < 0.01 * abs(ref)


def test_3d_outputs_shape():
    from anvil.fea.magnetic3d import solve_magnetostatic_3d
    m = {"kind": "magnet", "grade": "N42", "direction": [1, 0, 0]}
    r = solve_magnetostatic_3d([_box(10, 10, 10), _box(30, 30, 3, cz=-8)], [m, {"kind": "iron", "bh": "1018 Steel"}],
                               [[0]])
    s = r["surface"]
    assert s["nodes"].shape[1] == 3 and s["tris"].shape[1] == 3
    assert len(s["B"]) == len(s["nodes"]) and len(s["body"]) == len(s["tris"]) == len(s["face"])
    assert set(np.unique(s["body"])) == {0, 1}
    assert (s["face"] >= 0).all() and s["face"].max() <= 5
    assert r["converged"]
