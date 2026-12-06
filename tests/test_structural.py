"""Validation of anvil.fea (mesh + structural/modal/thermal) against closed-form solutions.

Run:  ~/anvil/.venv/bin/python -m pytest tests/test_structural.py -q
Table: ~/anvil/.venv/bin/python tests/test_structural.py      (prints expected vs FE for every case)
"""
from __future__ import annotations

import math
import os
import sys
import time

import numpy as np
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from build123d import Box, Cylinder, Pos, Rot  # noqa: E402
from OCP.BRepGProp import BRepGProp  # noqa: E402
from OCP.GProp import GProp_GProps  # noqa: E402

from anvil import topo  # noqa: E402
from anvil.fea.materials import MATERIALS, get_material  # noqa: E402
from anvil.fea.mesh import mesh_bodies  # noqa: E402
from anvil.fea.structural import (UnderConstrainedError, solve_modal, solve_static,  # noqa: E402
                                  solve_thermal)

STEEL = {"name": "steel", "E": 200000.0, "nu": 0.3, "density": 7850.0, "yield": 250.0, "k": 50.0}
RESULTS: list[tuple] = []          # (case, quantity, expected, got, rel_err, tol) for the report table


def record(case, qty, expected, got, tol):
    err = abs(got - expected) / abs(expected) if expected != 0 else abs(got)
    RESULTS.append((case, qty, expected, got, err, tol))
    assert err <= tol, f"{case} {qty}: expected {expected:.6g}, got {got:.6g} (err {err:.2%} > {tol:.0%})"
    return err


# ------------------------------------------------------------------------------------------ helpers
def face_table(shape):
    """[(index, centroid, area)] for the Anvil faces of a shape (OCP numbering)."""
    out = []
    for i, f in enumerate(topo.faces(shape)):
        p = GProp_GProps()
        BRepGProp.SurfaceProperties_s(f, p)
        c = p.CentreOfMass()
        out.append((i, np.array([c.X(), c.Y(), c.Z()]), p.Mass()))
    return out


def find_face(shape, centroid, tol=1e-4):
    for i, c, _a in face_table(shape):
        if np.linalg.norm(c - np.asarray(centroid, float)) < tol:
            return i
    raise KeyError(f"no face with centroid {centroid}")


def face_nodes(mesh, refs):
    return np.unique(mesh.bfaces[mesh.face_bfaces(refs)])


def tri6_area(mesh, idx):
    """Exact (curved) area of boundary triangles idx."""
    from anvil.fea.structural import _tri_quad
    _, nv = _tri_quad(mesh.nodes[mesh.bfaces[idx]], mesh.order)
    return float(np.linalg.norm(nv, axis=2).sum())


# ------------------------------------------------------------------------------------------ fixtures
L, B, H = 200.0, 10.0, 10.0


@pytest.fixture(scope="module")
def beam():
    sh = (Pos(L / 2, 0, 0) * Box(L, B, H)).wrapped
    m = mesh_bodies([sh], size=2.5)
    return sh, m, find_face(sh, [0, 0, 0]), find_face(sh, [L, 0, 0])


# ============================================================================================ mesh
def test_mesh_mapping_and_orientation():
    """Every face mapped, mapped triangles lie on their face (areas match), normals point outward."""
    part = Box(60, 40, 12) - Pos(10, 0, 0) * Cylinder(6, 12) - Pos(-20, 8, 0) * Cylinder(3, 12)
    sh = part.wrapped
    m = mesh_bodies([sh], size=3.0)
    ft = face_table(sh)
    assert set(map(tuple, np.unique(m.bface_ref, axis=0))) == {(0, i) for i, _, _ in ft}
    for i, _c, area in ft:
        got = tri6_area(m, m.face_bfaces([[0, i]]))
        assert abs(got - area) / area < 2e-3, (i, got, area)
    # divergence theorem with outward normals: V = 1/3 * sum x.n dA
    from anvil.fea.structural import _tri_quad, tri_shape
    from anvil.fea.structural import TRI7_PTS
    Xf = m.nodes[m.bfaces]
    Ns, nv = _tri_quad(Xf, 2)
    xq = np.einsum("pa,kai->kpi", tri_shape(2, TRI7_PTS)[0], Xf)
    vol = np.sum(xq * nv) / 3.0
    p = GProp_GProps()
    BRepGProp.VolumeProperties_s(sh, p)
    assert abs(vol - p.Mass()) / p.Mass() < 1e-3


def test_mesh_bonded_interfaces():
    """Fragmented bodies: no interior faces in bfaces, a partly covered face keeps its free part."""
    big = Pos(0, 0, 5) * Box(40, 40, 10)
    small = Pos(0, 0, 15) * Box(10, 10, 10)
    shs = [big.wrapped, small.wrapped]
    m = mesh_bodies(shs, size=3.0, bonded=True)
    top_big = find_face(shs[0], [0, 0, 10])
    bot_small = find_face(shs[1], [0, 0, 10])
    assert len(m.face_bfaces([[1, bot_small]])) == 0                # fully glued -> interior
    a = tri6_area(m, m.face_bfaces([[0, top_big]]))
    assert abs(a - (40 * 40 - 10 * 10)) < 1e-6 * 1600                # free annulus only
    # conformal: the two bodies share nodes
    n0 = np.unique(m.tets[m.tet_body == 0])
    n1 = np.unique(m.tets[m.tet_body == 1])
    assert len(np.intersect1d(n0, n1)) > 10
    # not bonded: separate node sets, both contact faces present
    m2 = mesh_bodies(shs, size=3.0, bonded=False)
    assert len(m2.face_bfaces([[1, bot_small]])) > 0
    assert len(np.intersect1d(np.unique(m2.tets[m2.tet_body == 0]), np.unique(m2.tets[m2.tet_body == 1]))) == 0


def test_mesh_split_face_pieces():
    """A bar bonded across a plate splits the plate's top face into two free pieces (+ the glued strip):
    both pieces map back to the one parent face."""
    plate = Pos(0, 0, 2.5) * Box(60, 40, 5)
    bar = Pos(0, 0, 7.5) * Box(10, 50, 5)          # crosses the plate in y, overhangs both edges
    shs = [plate.wrapped, bar.wrapped]
    m = mesh_bodies(shs, size=3.0)
    top = find_face(shs[0], [0, 0, 5])
    idx = m.face_bfaces([[0, top]])
    assert abs(tri6_area(m, idx) - (60 * 40 - 10 * 40)) < 1e-6 * 2400
    # the two pieces are disconnected: x < -5 and x > 5
    cx = m.nodes[m.bfaces[idx, :3]].mean(axis=1)[:, 0]
    assert (cx < -5 + 1e-9).any() and (cx > 5 - 1e-9).any() and not ((cx > -5 + 1e-6) & (cx < 5 - 1e-6)).any()
    # the bar's bottom face keeps its two overhanging pieces (y beyond the plate)
    bot = find_face(shs[1], [0, 0, 5])
    assert abs(tri6_area(m, m.face_bfaces([[1, bot]])) - 10 * 10) < 1e-6 * 100


# =========================================================================================== static
def test_cantilever_tip_deflection(beam):
    sh, m, f0, f1 = beam
    F = 100.0
    r = solve_static(m, [STEEL], [{"type": "fixed", "faces": [[0, f0]]}],
                     [{"type": "force", "faces": [[0, f1]], "vector": [0, 0, -F]}])
    E, nu = STEEL["E"], STEEL["nu"]
    I = B * H ** 3 / 12
    G = E / (2 * (1 + nu))
    kappa = 10 * (1 + nu) / (12 + 11 * nu)
    d_timo = F * L ** 3 / (3 * E * I) + F * L / (kappa * G * B * H)
    tip = -r["u"][face_nodes(m, [[0, f1]]), 2].mean()
    record("a cantilever L/h=20", "tip deflection mm", d_timo, tip, 0.02)
    # bending stress at mid-span top fibre (away from the clamp): sigma = M c / I
    x = m.nodes
    sel = (np.abs(x[:, 0] - L / 2) < 1e-6) & (np.abs(x[:, 2] - H / 2) < 1e-6)
    if sel.sum() == 0:      # no node exactly at mid-span: take the closest top nodes
        top = np.abs(x[:, 2] - H / 2) < 1e-6
        d = np.abs(x[:, 0] - L / 2)
        sel = top & (d <= d[top].min() + 1e-9)
    sxx = float(np.mean(r["stress"][sel, 0]))
    xm = float(np.mean(x[sel, 0]))
    record("a cantilever L/h=20", "sigma_xx top @ mid-span MPa", F * (L - xm) * (H / 2) / I, sxx, 0.02)
    record("a cantilever L/h=20", "reaction Fz N", F, r["reactions"][0][2], 1e-6)
    # tip load (0,0,-F) at x=L has My = +F L about the clamp centroid, so the reaction moment is My = -F L
    record("a cantilever L/h=20", "reaction moment My N*mm", -F * L, r["reaction_moments"][0][1], 1e-3)


def test_axial_bar_and_reactions():
    """Uniaxial bar on symmetry sliders: sigma = F/A everywhere, u = FL/EA, Poisson contraction exact."""
    Lb, a = 100.0, 10.0
    sh = (Pos(Lb / 2, a / 2, a / 2) * Box(Lb, a, a)).wrapped
    m = mesh_bodies([sh], size=4.0)
    fx0 = find_face(sh, [0, a / 2, a / 2])
    fy0 = find_face(sh, [Lb / 2, 0, a / 2])
    fz0 = find_face(sh, [Lb / 2, a / 2, 0])
    fxl = find_face(sh, [Lb, a / 2, a / 2])
    F = 1000.0
    r = solve_static(m, [STEEL], [{"type": "slider", "faces": [[0, fx0]]}, {"type": "slider", "faces": [[0, fy0]]},
                                  {"type": "slider", "faces": [[0, fz0]]}],
                     [{"type": "force", "faces": [[0, fxl]], "vector": [F, 0, 0]}])
    A = a * a
    s = r["stress"]
    record("b axial bar", "max sigma_xx = F/A MPa", F / A, float(s[:, 0].max()), 1e-3)
    record("b axial bar", "min sigma_xx = F/A MPa", F / A, float(s[:, 0].min()), 1e-3)
    record("b axial bar", "von Mises max MPa", F / A, r["max_von_mises"], 1e-3)
    record("b axial bar", "min FOS = yield/(F/A)", STEEL["yield"] / (F / A), r["min_fos"], 1e-3)
    ux = r["u"][face_nodes(m, [[0, fxl]]), 0].mean()
    record("b axial bar", "end u_x = FL/EA mm", F * Lb / (STEEL["E"] * A), float(ux), 1e-4)
    uy = r["u"][np.abs(m.nodes[:, 1] - a) < 1e-9, 1].mean()
    record("b axial bar", "side u_y = -nu F a/EA mm", -STEEL["nu"] * F * a / (STEEL["E"] * A), float(uy), 1e-3)
    record("b axial bar", "slider reaction Rx N", -F, r["reactions"][0][0], 1e-6)
    assert abs(r["reactions"][1][1]) < 1e-6 and abs(r["reactions"][2][2]) < 1e-6
    # fixed end instead: reactions balance the applied load in all components
    Fv = np.array([300.0, -200.0, 150.0])
    r2 = solve_static(m, [STEEL], [{"type": "fixed", "faces": [[0, fx0]]}],
                      [{"type": "force", "faces": [[0, fxl], [0, fy0]], "vector": Fv.tolist()}])
    assert np.allclose(np.asarray(r2["reactions"][0]), -Fv, rtol=1e-8, atol=1e-6)
    assert np.allclose(r2["applied_total"], Fv, rtol=1e-10)
    # pressure on the end face (positive pushes in -> compression), prescribed displacement
    p = 5.0
    r3 = solve_static(m, [STEEL], [{"type": "slider", "faces": [[0, fx0], [0, fy0], [0, fz0]]}],
                      [{"type": "pressure", "faces": [[0, fxl]], "value": p}])
    record("b axial bar", "pressure p -> sigma_xx = -p MPa", -p, float(np.median(r3["stress"][:, 0])), 1e-3)
    record("b axial bar", "pressure reaction = p A N", p * A, r3["reactions"][0][0], 1e-6)
    d = 0.05
    r4 = solve_static(m, [STEEL], [{"type": "slider", "faces": [[0, fx0], [0, fy0], [0, fz0]]},
                                   {"type": "displacement", "faces": [[0, fxl]], "value": [d, None, None]}], [])
    record("b axial bar", "prescribed u: reaction = EA d/L N", STEEL["E"] * A * d / Lb, r4["reactions"][1][0], 1e-6)


def test_plate_with_hole_kt():
    """Quarter model (3 symmetry sliders) of a plate in tension with a central hole, d/W = 0.1."""
    W2, L2, t, rad = 100.0, 200.0, 4.0, 10.0
    plate = Pos(L2 / 2, W2 / 2, t / 2) * Box(L2, W2, t) - Cylinder(rad, t, align=None)
    sh = plate.wrapped
    hole = None
    for i, c, area in face_table(sh):
        if abs(area - 0.5 * math.pi * rad * t) < 1e-6:
            hole = i
    fx0 = find_face(sh, [0, (W2 + rad) / 2, t / 2])
    fy0 = find_face(sh, [(L2 + rad) / 2, 0, t / 2])
    fz0 = [i for i, c, a in face_table(sh) if abs(c[2]) < 1e-9][0]
    fxl = find_face(sh, [L2, W2 / 2, t / 2])
    m = mesh_bodies([sh], size=5.0, refine=[{"faces": [[0, hole]], "size": 0.8}])
    s0 = 10.0
    r = solve_static(m, [STEEL], [{"type": "slider", "faces": [[0, fx0], [0, fy0], [0, fz0]]}],
                     [{"type": "pressure", "faces": [[0, fxl]], "value": -s0}])
    d_over_w = 2 * rad / (2 * W2)
    kt_net = 2 + 0.284 * (1 - d_over_w) - 0.600 * (1 - d_over_w) ** 2 + 1.32 * (1 - d_over_w) ** 3  # Peterson
    kt_gross = kt_net / (1 - d_over_w)
    hn = face_nodes(m, [[0, hole]])
    kt_fe = float(r["stress"][hn, 0].max()) / s0
    record("c plate with hole d/W=0.1", "Kt (gross) Peterson", kt_gross, kt_fe, 0.05)
    record("c plate with hole d/W=0.1", "max von Mises / s0", kt_gross, r["max_von_mises"] / s0, 0.05)


def test_thick_cylinder_lame():
    """Quarter tube under internal pressure (plane strain: sliders on both ends + symmetry planes)."""
    ri, ro, lz, p = 10.0, 20.0, 10.0, 10.0
    E, nu = STEEL["E"], STEEL["nu"]
    tube = Pos(0, 0, lz / 2) * (Cylinder(ro, lz) - Cylinder(ri, lz))
    tube = tube - Pos(-ro, 0, lz / 2) * Box(2 * ro, 4 * ro, 2 * lz) - Pos(0, -ro, lz / 2) * Box(4 * ro, 2 * ro, 2 * lz)
    sh = tube.wrapped
    ft = face_table(sh)
    inner = [i for i, c, a in ft if abs(a - 0.5 * math.pi * ri * lz) < 1e-6][0]
    planes = [i for i, c, a in ft if abs(c[0]) < 1e-9 or abs(c[1]) < 1e-9 or abs(c[2]) < 1e-9
              or abs(c[2] - lz) < 1e-9]
    assert len(planes) == 4
    m = mesh_bodies([sh], size=2.0)
    r = solve_static(m, [STEEL], [{"type": "slider", "faces": [[0, f] for f in planes]}],
                     [{"type": "pressure", "faces": [[0, inner]], "value": p}])
    n_in = face_nodes(m, [[0, inner]])
    x = m.nodes[n_in]
    rad = np.hypot(x[:, 0], x[:, 1])
    ur = (r["u"][n_in, 0] * x[:, 0] + r["u"][n_in, 1] * x[:, 1]) / rad
    ur_exact = (1 + nu) * p * ri ** 2 / (E * (ro ** 2 - ri ** 2)) * ((1 - 2 * nu) * ri + ro ** 2 / ri)
    record("Lame thick cylinder", "inner radial displacement mm", ur_exact, float(ur.mean()), 5e-3)
    s = r["stress"][n_in]
    sth = (s[:, 0] * x[:, 1] ** 2 + s[:, 1] * x[:, 0] ** 2 - 2 * s[:, 3] * x[:, 0] * x[:, 1]) / rad ** 2
    record("Lame thick cylinder", "inner hoop stress MPa", p * (ro ** 2 + ri ** 2) / (ro ** 2 - ri ** 2),
           float(np.median(sth)), 0.02)
    record("Lame thick cylinder", "pressure resultant = p*2*ri*lz N", p * ri * lz,
           float(np.abs(r["applied_total"][0])), 2e-3)


def test_bonded_stack_equals_single_box(beam):
    sh, m, f0, f1 = beam
    F = 100.0
    lo = (Pos(L / 2, 0, -H / 4) * Box(L, B, H / 2)).wrapped
    hi = (Pos(L / 2, 0, H / 4) * Box(L, B, H / 2)).wrapped
    ms = mesh_bodies([lo, hi], size=2.5, bonded=True)
    fx = [[0, find_face(lo, [0, 0, -H / 4])], [1, find_face(hi, [0, 0, H / 4])]]
    fl = [[0, find_face(lo, [L, 0, -H / 4])], [1, find_face(hi, [L, 0, H / 4])]]
    r2 = solve_static(ms, [STEEL, STEEL], [{"type": "fixed", "faces": fx}],
                      [{"type": "force", "faces": fl, "vector": [0, 0, -F]}])
    r1 = solve_static(m, [STEEL], [{"type": "fixed", "faces": [[0, f0]]}],
                      [{"type": "force", "faces": [[0, f1]], "vector": [0, 0, -F]}])
    t1 = -r1["u"][face_nodes(m, [[0, f1]]), 2].mean()
    t2 = -r2["u"][face_nodes(ms, fl), 2].mean()
    record("e bonded 2-box stack", "tip defl vs single box mm", float(t1), float(t2), 0.01)
    assert len(ms.face_bfaces([[0, find_face(lo, [L / 2, 0, 0])], [1, find_face(hi, [L / 2, 0, 0])]])) == 0
    assert abs(r2["reactions"][0][2] - F) < 1e-6


def test_slider_rotated_and_curved():
    """(f) sliders: axis-aligned, rotated 30/20 deg (local frames) and a curved frictionless support."""
    a, h, p = 20.0, 40.0, 10.0
    E, nu = STEEL["E"], STEEL["nu"]
    base = Pos(a / 2, a / 2, h / 2) * Box(a, a, h)
    res = {}
    for tag, rot in (("axis", None), ("rotated", Rot(20, 0, 30))):
        part = base if rot is None else rot * base
        sh = part.wrapped
        # identify faces by their centroid in the unrotated frame
        R = np.eye(3) if rot is None else _rot_matrix(rot)
        def fid(c):
            return find_face(sh, R @ np.asarray(c, float), tol=1e-3)
        m = mesh_bodies([sh], size=5.0)
        fx, fy, fz = fid([0, a / 2, h / 2]), fid([a / 2, 0, h / 2]), fid([a / 2, a / 2, 0])
        top = fid([a / 2, a / 2, h])
        r = solve_static(m, [STEEL], [{"type": "slider", "faces": [[0, fx], [0, fy], [0, fz]]}],
                         [{"type": "pressure", "faces": [[0, top]], "value": p}])
        u_loc = r["u"] @ R                         # displacement in the block's own frame
        res[tag] = (m, r, u_loc, top, R)
        uz = u_loc[face_nodes(m, [[0, top]]), 2].mean()
        record(f"f slider ({tag})", "top u_z = -p h / E mm", -p * h / E, float(uz), 1e-3)
        side = face_nodes(m, [[0, fid([a, a / 2, h / 2])]])
        record(f"f slider ({tag})", "side u_x = nu p a / E mm", nu * p * a / E, float(u_loc[side, 0].mean()), 2e-3)
        record(f"f slider ({tag})", "reaction |R| = p a^2 N", p * a * a, float(np.linalg.norm(r["reactions"][0])), 1e-6)

    # curved frictionless support: half rod in a frictionless bore -> confined (oedometric) compression
    rr, hh = 10.0, 30.0
    rod = Pos(0, 0, hh / 2) * Cylinder(rr, hh) - Pos(-rr, 0, hh / 2) * Box(2 * rr, 2 * rr + 2, hh + 2)
    sh = rod.wrapped
    ft = face_table(sh)
    curved = max(ft, key=lambda x: x[2] if abs(x[1][2] - hh / 2) < 1e-6 and x[1][0] > 1 else -1)[0]
    plane = [i for i, c, _ in ft if abs(c[0]) < 1e-9][0]
    bot = [i for i, c, _ in ft if abs(c[2]) < 1e-9][0]
    topf = [i for i, c, _ in ft if abs(c[2] - hh) < 1e-9][0]
    m = mesh_bodies([sh], size=3.0)
    with pytest.raises(UnderConstrainedError):     # rotation about the axis is free without the plane
        solve_static(m, [STEEL], [{"type": "slider", "faces": [[0, curved], [0, bot]]}],
                     [{"type": "pressure", "faces": [[0, topf]], "value": p}])
    r = solve_static(m, [STEEL], [{"type": "slider", "faces": [[0, curved], [0, bot], [0, plane]]}],
                     [{"type": "pressure", "faces": [[0, topf]], "value": p}])
    e_oed = E * (1 - nu) / ((1 + nu) * (1 - 2 * nu))
    uz = r["u"][face_nodes(m, [[0, topf]]), 2].mean()
    record("f slider (curved bore)", "top u_z = -p h / E_oed mm", -p * hh / e_oed, float(uz), 5e-3)
    x = m.nodes
    rad = np.hypot(x[:, 0], x[:, 1])
    inner = (rad < 0.8 * rr) & (x[:, 2] > 5) & (x[:, 2] < hh - 5)
    srr = (r["stress"][inner, 0] * x[inner, 0] ** 2 + r["stress"][inner, 1] * x[inner, 1] ** 2
           + 2 * r["stress"][inner, 3] * x[inner, 0] * x[inner, 1]) / np.maximum(rad[inner] ** 2, 1e-12)
    record("f slider (curved bore)", "sigma_rr = -p nu/(1-nu) MPa", -p * nu / (1 - nu), float(np.mean(srr)), 0.01)


def _rot_matrix(rot):
    """3x3 rotation matrix of a build123d Rot/Location (columns = rotated axes)."""
    o = rot * Pos(0, 0, 0)
    from build123d import Vector
    cols = []
    for e in ((1, 0, 0), (0, 1, 0), (0, 0, 1)):
        v = (rot * Pos(*e)).position - o.position
        cols.append([v.X, v.Y, v.Z])
    return np.array(cols).T


def test_gravity_cantilever(beam):
    sh, m, f0, f1 = beam
    g = 9.81
    r = solve_static(m, [STEEL], [{"type": "fixed", "faces": [[0, f0]]}],
                     [{"type": "gravity", "vector": [0, 0, -g]}])
    E, nu = STEEL["E"], STEEL["nu"]
    A = B * H
    I = B * H ** 3 / 12
    q = STEEL["density"] * g * 1e-9 * A
    kappa = 10 * (1 + nu) / (12 + 11 * nu)
    d = q * L ** 4 / (8 * E * I) + q * L ** 2 / (2 * kappa * E / (2 * (1 + nu)) * A)
    tip = -r["u"][face_nodes(m, [[0, f1]]), 2].mean()
    record("g gravity cantilever", "tip deflection mm", d, float(tip), 0.02)
    record("g gravity cantilever", "reaction = weight N", q * L, r["reactions"][0][2], 1e-6)


def test_multi_material_and_fos(beam):
    """Axial bar of two bonded materials in series: u = F L1/(E1 A) + F L2/(E2 A), FOS per body."""
    a = 10.0
    b1 = (Pos(25, 0, 0) * Box(50, a, a)).wrapped
    b2 = (Pos(75, 0, 0) * Box(50, a, a)).wrapped
    m = mesh_bodies([b1, b2], size=4.0)
    al = get_material("Aluminum 6061-T6")
    st = STEEL
    fx0 = find_face(b1, [0, 0, 0])
    fxl = find_face(b2, [100, 0, 0])
    sides = [[0, find_face(b1, [25, 0, -a / 2])], [1, find_face(b2, [75, 0, -a / 2])]]
    sides_y = [[0, find_face(b1, [25, -a / 2, 0])], [1, find_face(b2, [75, -a / 2, 0])]]
    F = 2000.0
    # slider on x=0, symmetry-free lateral: hold one corner line by sliders on two side planes
    r = solve_static(m, [al, st], [{"type": "slider", "faces": [[0, fx0]]}, {"type": "slider", "faces": sides},
                                   {"type": "slider", "faces": sides_y}],
                     [{"type": "force", "faces": [[1, fxl]], "vector": [F, 0, 0]}])
    A = a * a
    u = F * 50 / (al["E"] * A) + F * 50 / (st["E"] * A)
    # 1D theory ignores the Poisson mismatch at the bonded interface (local 3D stiffening, ~0.3 %)
    record("multi-material bar", "end u_x mm", u, float(r["u"][face_nodes(m, [[1, fxl]]), 0].mean()), 0.01)
    # the bonded bimaterial free edge is a genuine stress singularity, so check the bulk stress per body
    for b, mat in ((0, al), (1, st)):
        nb = np.unique(m.tets[m.tet_body == b])
        record("multi-material bar", f"median von Mises body {b} = F/A", F / A, float(np.median(r["von_mises"][nb])), 0.01)
        assert abs(r["body_min_fos"][b] - mat["yield"] / r["body_max_von_mises"][b]) < 1e-9 * r["body_min_fos"][b]
    assert r["min_fos"] == min(r["body_min_fos"])


def test_underconstrained_detected(beam):
    sh, m, f0, f1 = beam
    with pytest.raises(UnderConstrainedError) as ei:
        solve_static(m, [STEEL], [{"type": "slider", "faces": [[0, f0]]}],
                     [{"type": "force", "faces": [[0, f1]], "vector": [10, 0, 0]}])
    assert len(ei.value.free_modes) == 3


def test_tet4_fallback():
    Lb, a = 100.0, 10.0
    sh = (Pos(Lb / 2, a / 2, a / 2) * Box(Lb, a, a)).wrapped
    m = mesh_bodies([sh], size=4.0, order=1)
    assert m.tets.shape[1] == 4 and m.bfaces.shape[1] == 3
    fx0 = find_face(sh, [0, a / 2, a / 2])
    fy0 = find_face(sh, [Lb / 2, 0, a / 2])
    fz0 = find_face(sh, [Lb / 2, a / 2, 0])
    fxl = find_face(sh, [Lb, a / 2, a / 2])
    r = solve_static(m, [STEEL], [{"type": "slider", "faces": [[0, fx0], [0, fy0], [0, fz0]]}],
                     [{"type": "force", "faces": [[0, fxl]], "vector": [1000, 0, 0]}])
    record("tet4 axial bar", "sigma_xx = F/A MPa", 10.0, float(np.median(r["stress"][:, 0])), 1e-3)


# ============================================================================================ modal
def test_modal_cantilever_and_free_free(beam):
    sh, m, f0, f1 = beam
    E, rho = STEEL["E"], STEEL["density"] * 1e-12
    I = B * H ** 3 / 12
    A = B * H
    c = math.sqrt(E * I / (rho * A))
    # Euler-Bernoulli, corrected for shear + rotary inertia (Timoshenko, first order):
    # f/f_EB ~ 1 - 0.5 (beta r_g)^2 (1 + E/(kappa G))
    nu = STEEL["nu"]
    kappa = 10 * (1 + nu) / (12 + 11 * nu)
    timo = lambda bl: 1 - 0.5 * (bl / L) ** 2 * (I / A) * (1 + 2 * (1 + nu) / kappa)  # noqa: E731
    f_cant = 1.875104 ** 2 / (2 * math.pi * L ** 2) * c * timo(1.875104)
    r = solve_modal(m, [STEEL], [{"type": "fixed", "faces": [[0, f0]]}], n_modes=4)
    assert r["n_rigid_modes"] == 0
    record("d modal cantilever", "f1 bending Hz", f_cant, r["freqs_hz"][0], 0.03)
    record("d modal cantilever", "f2 bending (other plane) Hz", f_cant, r["freqs_hz"][1], 0.03)
    assert abs(sum(r["eff_mass_frac"][0]) - 0.613) < 0.03       # 1st cantilever mode: 61.3 % eff. mass
    f_ff = 4.730041 ** 2 / (2 * math.pi * L ** 2) * c * timo(4.730041)
    r2 = solve_modal(m, [STEEL], [], n_modes=2)
    assert r2["n_rigid_modes"] == 6 and len(r2["freqs_hz"]) == 2
    assert max(r2["rigid_freqs_hz"]) < 1e-2 * r2["freqs_hz"][0]
    record("d modal free-free", "f1 bending Hz (6 rigid modes dropped)", f_ff, r2["freqs_hz"][0], 0.03)
    record("d modal free-free", "mass kg", STEEL["density"] * L * A * 1e-9, r2["mass_kg"], 1e-6)


def test_modal_rotated_slider_frames():
    """Free beam on a slider end face: 3 rigid modes; rotating the whole model 25 deg (local slider
    frames on every constrained node) must not change the frequencies."""
    Lb = 120.0
    freqs = []
    for rot in (None, Rot(0, 25, 10)):
        base = Pos(Lb / 2, 0, 0) * Box(Lb, 8, 8)
        part = base if rot is None else rot * base
        sh = part.wrapped
        R = np.eye(3) if rot is None else _rot_matrix(rot)
        f0 = find_face(sh, R @ np.array([0.0, 0, 0]), tol=1e-3)
        m = mesh_bodies([sh], size=3.0)
        r = solve_modal(m, [STEEL], [{"type": "slider", "faces": [[0, f0]]}], n_modes=4)
        assert r["n_rigid_modes"] == 3
        freqs.append(np.array(r["freqs_hz"]))
    rel = np.abs(freqs[1] - freqs[0]) / freqs[0]
    RESULTS.append(("modal rotated slider", "max freq change (4 modes)", 0.0, float(rel.max()), float(rel.max()), 0.01))
    assert rel.max() < 0.01


# ========================================================================================== thermal
def test_thermal_bar():
    Lb, a = 100.0, 10.0
    sh = (Pos(Lb / 2, 0, 0) * Box(Lb, a, a)).wrapped
    m = mesh_bodies([sh], size=5.0)
    f0 = find_face(sh, [0, 0, 0])
    f1 = find_face(sh, [Lb, 0, 0])
    k = 50.0
    mat = dict(STEEL, k=k)
    r = solve_thermal(m, [mat], [{"type": "temperature", "faces": [[0, f0]], "value": 100.0},
                                 {"type": "temperature", "faces": [[0, f1]], "value": 0.0}])
    A = a * a
    q = k * 1e-3 * A * 100.0 / Lb
    record("thermal conduction bar", "heat flow W", q, r["heat_flow"][0], 1e-6)
    xm = np.abs(m.nodes[:, 0] - 25.0) < 1e-6
    if xm.any():
        assert np.allclose(r["T"][xm], 75.0, atol=1e-4)
    h, tinf = 1000.0, 20.0
    r2 = solve_thermal(m, [mat], [{"type": "temperature", "faces": [[0, f0]], "value": 100.0},
                                  {"type": "convection", "faces": [[0, f1]], "h": h, "T_inf": tinf}])
    q2 = (100.0 - tinf) / (Lb / (k * 1e-3 * A) + 1 / (h * 1e-6 * A))
    record("thermal conduction+convection", "heat flow W", q2, r2["heat_flow"][0], 1e-6)
    record("thermal conduction+convection", "end temperature C", tinf + q2 / (h * 1e-6 * A),
           float(r2["T"][face_nodes(m, [[0, f1]])].mean()), 1e-6)
    assert abs(r2["heat_flow"][0] + r2["heat_flow"][1]) < 1e-9 * q2
    P = 3.0
    r3 = solve_thermal(m, [mat], [{"type": "convection", "faces": [[0, f1]], "h": h, "T_inf": tinf},
                                  {"type": "heat_flux", "faces": [[0, f0]], "power": P}])
    record("thermal flux+convection", "hot-end T C", tinf + P / (h * 1e-6 * A) + P * Lb / (k * 1e-3 * A),
           float(r3["T"][face_nodes(m, [[0, f0]])].mean()), 1e-6)


# ======================================================================================== materials
def test_material_library():
    need = ["Aluminum 6061-T6", "Aluminum 7075-T6", "Steel 1018", "Steel 4140", "Stainless 304",
            "Titanium Ti-6Al-4V", "Brass", "Copper", "PLA", "PETG", "ABS", "ASA", "Nylon PA12", "Nylon PA6-CF",
            "TPU 95A", "Polycarbonate", "Delrin (POM)", "Carbon fiber plate (quasi-iso)"]
    for n in need:
        m = MATERIALS[n]
        for k in ("name", "E", "nu", "density", "yield", "k", "color"):
            assert k in m, (n, k)
        assert 0 < m["nu"] < 0.5 and m["E"] > 0 and m["density"] > 500 and m["yield"] > 0
    assert get_material("al 6061")["name"] == "Aluminum 6061-T6"


# ============================================================================================ report
if __name__ == "__main__":
    t0 = time.time()
    rc = pytest.main([__file__, "-q", "-p", "no:cacheprovider"])
    for mod in list(sys.modules.values()):           # pytest imported this file as another module
        if mod is not None and getattr(mod, "RESULTS", None) and getattr(mod, "__file__", "") == __file__:
            RESULTS = mod.RESULTS
    print(f"\n{'case':34s} {'quantity':40s} {'expected':>12s} {'FE':>12s} {'error':>8s} {'tol':>6s}")
    for case, qty, e, g, err, tol in RESULTS:
        print(f"{case:34s} {qty:40s} {e:12.6g} {g:12.6g} {err:8.3%} {tol:6.1%}")
    print(f"total {time.time() - t0:.1f} s")
    sys.exit(rc)
