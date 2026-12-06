# Anvil magnetostatics

Files: `anvil/fea/magmaterials.py` (materials), `anvil/fea/magnetic2d.py` (2D planar +
axisymmetric), `anvil/fea/magnetic3d.py` (3D), tests in `tests/test_magnetic.py`, FEMM
reference scripts/results in `tests/femm_ref/`.

Scope: permanent magnets + soft iron (nonlinear B-H) + linear materials, **no coil currents**,
static. Units in/out: mm, N, N·m, T, A/m.

## How the core should call it

### Materials (one spec per region / body)
```python
{"kind": "air"}
{"kind": "linear", "mu_r": 1.0}                         # aluminium, 304 SS, plastic ...
{"kind": "iron", "bh": "1018 Steel"}                    # named curve (FEMM library, embedded)
{"kind": "iron", "bh": [[H_A_per_m, B_T], ...]}         # custom table, H first, through (0,0)
{"kind": "iron", "bh": "1018 Steel", "extrapolate": "femm"}   # copy FEMM above the last point
{"kind": "iron", "mu_r": 1000}                          # linear iron
{"kind": "magnet", "grade": "N52", "direction": [0, 0, 1]}            # 3D: [x,y,z]; 2D: [x,y]
{"kind": "magnet", "Br": 1.43, "mu_r": 1.05, "direction": [...]}      # datasheet, linear recoil
{"kind": "magnet", "grade": "NdFeB 52 MGOe", "nonlinear": False, ...} # straight recoil only
```
* `direction` is the magnetisation direction (north pole side) in **global** coordinates; it is
  normalised. A magnet "magnetised through its thickness" pointing at the sheet has direction
  = unit normal from the magnet towards (or away from) the sheet; alternating arrays flip it.
  The UI should show it as an arrow on the body and offer "flip".
* Grades: every FEMM 4.2 permanent magnet we embedded (`magmaterials.list_materials()`):
  `NdFeB 52 MGOe` (Br 1.478 T, nonlinear knee), `N30`..`N55`
  (N48-N55 carry FEMM's demagnetisation knee), `N30EH@..`, SmCo (`SmCo 20/24/27 MGOe`,
  `SmCo18..32`, alias `SmCo` = SmCo28), ferrite `Ceramic 1/5/8` (alias `C8`), `Y25/Y30`,
  Alnico 5/8, bonded NdFeB; plus datasheet linear grades `N35SH`..`N52SH`, `N42H`..`N50H`,
  `N35UH`.., `N35EH`.. (Br typical, mu_r 1.05).
* Iron curves: `1018 Steel`, `1010`, `1020`, `1006`, `1117`, `Pure Iron`, `416/430/455
  Stainless Steel`, `M-15/19/22/27/36/43/45 Steel`, `Hiperco-50`, `Vanadium Permedur`,
  `Mu Metal`, Carpenter silicon iron, hot/cold rolled low-carbon steel, cast irons.
  Aliases: `1018`, `mild steel`, `steel`, `A36`, `M19`, `416`, ... `304 Stainless Steel`,
  `316`, copper, aluminium, titanium resolve to mu_r = 1. Lamination stacking factors
  (M-xx have 0.98 in FEMM) are **not** applied (solid material assumed).

### 3D
```python
from anvil.fea.magnetic3d import solve_magnetostatic_3d
res = solve_magnetostatic_3d(shapes, materials, force_groups=[[0], [1, 2, 3]],
                             padding=None, mesh_size=None, order=2, progress=cb,
                             refine=1.0)      # refine < 1: finer mesh (convergence check)
res["forces"][g]   # [Fx, Fy, Fz] N on group g (all bodies in the group together)
res["torques"][g]  # N·m about the group's volume centroid
res["surface"]     # nodes (N,3) mm, tris (T,3), B (N,) |B| T, Bvec (N,3), body (T,), face (T,)
res["body_stats"]  # per body: max_B, mean_B, volume; iron: frac_above_curve_end;
                   # magnets: min_H_along_M (demagnetisation check)
res["warnings"], res["converged"], res["newton_iters"], res["dofs"], res["timings"]
```
* Bodies that touch are glued into one conformal mesh. Bodies must not overlap (later wins).
* A force group's force is computed through the **air** around it. If a group touches a body
  outside the group (magnet glued to a steel backing plate, group = magnet only) the contact
  interface carries no air, so that part of the force is missed. Put touching parts in the
  same group (force on the assembly), which is what the user normally wants.
* `surface.face` maps each display triangle to the Anvil face id of that body (-1 if unmapped).
* Display: colour `surface.B` per body (|B| on that body's side of the surface; iron surface
  values are the iron's own |B|); show `forces`/`torques` as arrows at the group centroid;
  show warnings verbatim. For iron, flag `max_B` > ~1.8 T as "saturating".

### 2D
```python
from anvil.fea.magnetic2d import solve_magnetostatic_2d
res = solve_magnetostatic_2d(regions, problem="planar", depth=50.8,
                             force_groups=[[0]], mesh_size=None, progress=cb, refine=1.0)
regions[i] = {"outer": [[x, y], ...] mm, "holes": [[[x, y], ...], ...], "material": {...}}
```
* Anything not covered by a region is air. Planar forces scale with `depth` (mm).
* `problem="axisymmetric"`: x = r >= 0, y = z, magnet direction [r, z] (normally [0, ±1]),
  only `forces[g][1]` (axial) is meaningful (radial is reported as 0).
* Result: `forces` [[Fx, Fy]] N, `energy` J (field energy outside the magnets),
  `mesh` {nodes (N,2), tris (T,3) linear display triangles (4 per quadratic element),
  region (T,) (-1 = air)}, `B` (T,2) per display triangle, `Bmag_nodal` (N,), `A` (N,)
  (Wb/m), `flux_lines` (list of (k,2) polylines = contours of A, or r·A in axisymmetric),
  `region_stats`, `warnings`.

## Methods

### Materials
* Magnet law (identical to FEMM): `H + Hc m = h(|B|) B/|B|` with FEMM's B-H curve shifted by
  Hc, or `B = mu0 mu_r (H + Hc m)` for linear grades. FEMM's `NdFeB 52 MGOe` is *not* a
  straight line (it has a knee at 0.428 T and its transverse permeability follows the curve):
  using a straight-line Br = 1.478 T / mu_r 1.05 magnet instead changed the force of a six-magnet
  array over a thin sheet by +1.6 %, so the curve matters if you want to match FEMM.
* Iron: H(B) = FEMM's natural cubic spline through the data (verified identical to FEMM to
  1e-14 at 1500 element points, `tests/femm_ref/r04_bh_probe.*`); if the natural spline would
  wiggle (FEMM then smooths the data) we instead use a monotone PCHIP through the unaltered
  points (only `Pure Iron` among the embedded curves). Above the last point: dB/dH = mu0
  (FEMM keeps the spline end slope, mu_r 1.014 for 1018: < 0.5 % different in H there;
  `"extrapolate": "femm"` copies FEMM). Inverse B(H), energy and co-energy are exact
  Hermite/antiderivative evaluations, so Newton's tangent is consistent.

### 2D (magnetic2d)
* A_z (planar) / A_phi (axisymmetric) on 6-node triangles (gmsh, straight-sided), 6-point
  (planar) / 12-point (axisymmetric) quadrature. Axisymmetric uses A itself with
  B = (-dA/dz, dA/dr + A/r) evaluated at interior quadrature points and A = 0 on the axis: no
  1/r singularity, no r·A transformation needed.
* Open boundary: circle (half circle) of radius 5x the model radius with the asymptotic
  condition H_t = nu0 A / R (exact for the dipole term) and a geometrically graded air mesh.
* Magnet = source term int Hc m · curl v (equivalent surface currents come out automatically).
* Newton-Raphson on the convex energy with the exact tangent nu_s (I - b b^T) + nu_d b b^T and
  a line search on the directional derivative R(A + a dA)·dA (Illinois regula falsi; full
  step accepted when it removes half of the slope); Pardiso Cholesky with the symbolic
  analysis reused. A six-magnet array over a saturated sheet converges in 9 iterations to |dA|/|A| < 1e-8.
* Mesh sizes (automatic): thickness/3 in iron, thickness/4 in magnets, <= gap/2.5 for any
  region near another, air grading 0.25-0.3 x distance. `refine` scales all of them.
* Force: FEMM's weighted stress tensor. g = 1 on the group, 0 on other solids and the outer
  boundary, harmonic in the air (P2 Laplace solve); F = -int_air T·grad g dV.

### 3D (magnetic3d)
* Total scalar potential phi, H = -grad phi, on 10-node tetrahedra (gmsh HXT), 4-point
  quadrature. Bodies imported through BREP files, fragmented with an air sphere (conformal).
* Open boundary: sphere of radius 3.5x model radius (or model radius + `padding`) with the
  asymptotic dipole condition B·n = 2 mu0 phi / R.
* Newton-Raphson + line search as in 2D (co-energy functional), in two levels: first the
  nonlinear problem is solved with linear tets on the same mesh (corner nodes, ~8x fewer
  dofs, to |dphi|/|phi| < 1e-4), then interpolated to the quadratic mesh and finished there
  (typically 4 quadratic Newton steps, tol 1e-5 -> force converged to ~0.05 %). The scalar
  potential needs more Newton steps than A in saturated iron (the tangent mu_d collapses);
  the two-level start keeps the expensive factorisations few. Linear element matrices are
  assembled once; only iron / nonlinear-magnet elements are re-assembled each step.
* Mesh sizes: per body h = min(0.75 · 2V/A, gap_to_nearest_body / 2, V^(1/3) / 8), where
  2V/A is the thickness of a plate (a/3 for a cube); magnet edges are refined to 0.6 h (the
  field of a uniformly magnetised block is singular along its edges — without this the
  offset-magnet test was 2.5 % off); inside each body the size grows with the distance to
  the *other* bodies (0.3 x distance, beyond gap + min(thickness, 3h)), so a large thin sheet
  is fine only under the magnets; air grows from the adjacent body's local size at
  0.35 x distance.
* Force/torque: eggshell (weighted stress tensor) over all the air, g from a P1 Laplace solve
  (1 on the group, 0 on other solids and the sphere).

## Validation (all numbers measured by running the code; FEMM runs made for this module)

FEMM 4.2 was run headless under Wine on the same geometry, materials and boundary choices
(`tests/femm_ref/lib.lua`, `r0*.lua`, results `r0*.csv`). FEMM uses first-order triangles and its
force falls as the mesh is refined, so "FEMM conv." below is the h² extrapolation of its two
finest meshes; Anvil is shown at its default mesh (`refine=1`).

### 2D vs FEMM (force on the steel, N)
| case | FEMM study mesh | FEMM finest | FEMM conv. | Anvil 2D | Δ vs conv. |
|---|---|---|---|---|---|
| single 25.4×12.7 magnet, 2 mm over 10 mm plate, linear | 217.82 | 216.84 | 216.23 | 216.70 | +0.22 % |
| same, N52 + 1018 | 220.06 | 219.05 | 218.47 | 218.89 | +0.19 % |
| same, 1 mm over a 1 mm 1018 plate (2.46 T, very saturated) | – | 74.17 (FEMM oscillates 74.27 / 74.39 / 74.17 at ms 0.5 / 0.35 / 0.25) | – | 73.96 (73.91 at refine 0.3) | −0.35 % vs finest |
| axisymmetric Ø25.4×12.7 magnet, 1 mm over Ø100×6 disk, linear | 168.72 | 168.17 | 168.07 | 167.75 | −0.19 % |
| same, N52 + 1018 | 169.29 | 168.68 | 168.56 | 168.25 | −0.18 % |
| same, 1.5 mm 1018 disk (saturated) | – | 101.64 | 101.53 | 101.44 | −0.09 % |

* Newton's third law: force on the magnets = −force on the sheet to < 0.01 %.
* Mesh convergence on a multi-magnet array over a thin saturated sheet: the force moves by 0.05 % from
  refine 1 to 0.35 (and agreed with mesh-converged FEMM to within 0.5 % over eight variations of gap,
  polarity and material); open boundary at 5× vs 10× model radius: < 0.05 %.
* Material model: FEMM element values (B, H) inside a 2.6 T saturated sheet and inside an
  NdFeB 52 magnet magnetised at 60° match our constitutive law to 1e-14 (`r04_bh_probe`).
* Axisymmetric, two coaxial rigid cylinders vs ring-charge integral: 0.14 %.

### 3D vs analytic
| case | reference | Anvil 3D | error | dofs / time |
|---|---|---|---|---|
| two coaxial 20×20×10 magnets (Br 1.2, μr 1), 2 mm gap, Fz | Akoun–Yonnet −78.091 N | −77.920 N | −0.22 % | 89k / 17 s |
| offset 20×10×10 / 15×12×8 magnets, (Fx, Fy, Fz) | (−4.565, −4.065, −9.815) N | (−4.559, −4.060, −9.759) | ≤ 0.57 % | 37k / 25 s |
| 20×20×10 magnet 2 mm over 200×200×40 plate μr 5000, Fz | image method (AY, image × (μr−1)/(μr+1)) −53.702 N | −53.609 N | −0.17 % | 85k / 63 s (load 54) |

The Akoun–Yonnet implementation itself is checked against brute-force surface-charge
integration to 1e-7.

### 3D versus 2D on long magnets
| case | 3D force on sheet | 2D (same section) | 3D / 2D |
|---|---|---|---|
| 2 magnets 200 mm long, sheet = magnet length, linear | 1126.8 N | 1138.3 N | 0.990 |
| same, NdFeB 52 + 1018 | 709.9 N | 707.7 N | 1.003 |

A 2D section assumes the steel is no wider than the magnets are long. Over a sheet that is wider than
the magnets, and thin enough to saturate, flux spreads sideways in 3D and the holding force can be
well above the 2D number (over 20 % in one array that was studied); and the strong dependence on
alternating versus equal polarity that a 2D model shows is much weaker in 3D. Use the 3D study when
either matters. `body_stats[i]["min_H_along_M"]` reports how close each magnet comes to its
demagnetisation knee.

## Performance (16 cores)
* 2D, six magnets over a thin sheet: 45k dofs, 9 Newton iterations, about 5 s.
* 3D, the same array (default mesh, 279k dofs, 7 P1 + 4 P2 Newton iterations): roughly 60 to 90 s on an
  idle machine. For quick design iterations use `refine=1.5` (about 3x fewer dofs, under 1 % change),
  then confirm at 1.0. Memory: about 3.5 GB at 363k dofs.
* 3D analytic test cases: 37-89k dofs, 17-60 s.
* Test suite (`pytest tests/test_magnetic.py`): a few minutes on an idle machine.

## Limits / gotchas
* No coil currents, no eddy currents, no hysteresis/temperature model, no lamination
  stacking factor, isotropic materials only.
* Force groups need air around them (see above); bodies must not overlap.
* 3D magnet edges and thin plates are refined automatically; check important results with
  `refine=0.7` (should move < 0.5 %).
* B above the last B-H point is extrapolated with μ0 (warning in `warnings` if > 1 % of a
  body's volume is there). Mu Metal's FEMM curve stops at 0.66 T, Hiperco's has an unphysical
  end slope — prefer 1010/1018/1020/M-19 style curves that reach saturation.
* 2D planar results assume infinitely long geometry scaled by `depth`; use 3D whenever the
  steel is wider than the magnets or the magnet length is comparable to the array pitch.
* Axisymmetric: geometry must have x = r ≥ 0; magnets magnetised along z ([0, ±1]) are
  validated; radial magnetisation ([±1, 0]) is accepted by the formulation but untested.

