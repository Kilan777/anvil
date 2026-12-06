# Anvil structural FEA: `anvil/fea/{mesh,structural,materials}.py`

Linear-elastic static, modal and steady-state thermal FE for OCP solids, validated against closed-form
solutions (`tests/test_structural.py`, 17 tests, ~40 s).  Contract: `docs/fea_interfaces.md`; everything
below is compatible with it, and extra keys and kwargs are optional.

## Quick use

```python
from anvil.fea.mesh import mesh_bodies
from anvil.fea.structural import solve_static, solve_modal, solve_thermal, UnderConstrainedError
from anvil.fea.materials import get_material, MATERIALS

mesh = mesh_bodies([body0.wrapped, body1.wrapped])          # auto size, tet10, bonded contact
mat = get_material("Aluminum 6061-T6")
res = solve_static(mesh, [mat, mat],
                   fixtures=[{"type": "fixed", "faces": [[0, 3]]}],
                   loads=[{"type": "force", "faces": [[1, 7]], "vector": [0, 0, -500]}])
res["max_von_mises"], res["min_fos"], res["reactions"]
```

## What is implemented

### Meshing: `mesh_bodies(shapes, size=None, order=2, bonded=True, progress=None, refine=None, curvature_elems=12, target_tets=50000, max_tets=2e6)`
* Each shape is written to a temporary .brep and imported with `gmsh.model.occ.importShapes`.  build123d
  objects are accepted too (`.wrapped` is used).
* `bonded=True` runs `occ.fragment` over all bodies, so touching bodies share nodes (glued contact).  The
  fragment history maps every gmsh volume back to its body.  Overlapping bodies get a warning and the
  overlap is assigned to the lower body index.
* **Face mapping is geometric.** For every gmsh surface, up to 3 points strictly inside it are sampled
  (parametric grid + `isInside`), candidate Anvil faces of the owning body are pre-filtered by bounding box,
  and the face with the smallest exact OCP point-to-face distance (`BRepExtrema_DistShapeShape`) is chosen.
  When fragmenting splits a CAD face into several gmsh surfaces, every piece maps to the parent face.
  Surfaces shared by two volumes (bonded interfaces) are dropped from `bfaces`.
* Sizing: `size` is the max element size in mm.  Curvature refinement is on by default
  (`curvature_elems` elements per 2π, minimum size h/5).  In auto mode (`size=None`):
  h = (V / (0.2 · target_tets))^(1/3), capped by the wall-thickness estimate 2V/A and by diag/10, with
  min size h/3.  If curvature refinement (small fillets) pushes the linear tet count above
  1.6 × target_tets, the mesh is redone once or twice with a coarser h and a coarser minimum size.
  An explicit `size` is always honoured.  An early guard raises if the estimated count exceeds `max_tets`.
* `refine=[{"faces": [[b, f], ...], "size": mm}]` (extra) adds a graded local size (Distance + Threshold
  field) on chosen faces, for fillets or holes where you want accurate peak stress.
* Volume mesher: HXT (parallel).  If it fails, the mesh falls back to classic Delaunay, and if that fails
  too, it raises a RuntimeError with a hint.  `setOrder(2)` places midside nodes on the CAD geometry, and
  `HighOrderOptimize=2` untangles invalid curved tets.  Any element still below 1 % of its straight-sided
  Jacobian gets its midside nodes straightened, with a warning in `mesh.info["warnings"]`.
* Boundary triangles are oriented outward (checked against the owning tet), so the divergence theorem
  reproduces the CAD volume to 1e-3 in the tests.
* `mesh.bface_normals` (K, 6, 3) holds the **exact CAD unit normals** at each boundary-triangle node, from
  gmsh `getParametrization` + `getNormal` on curved surfaces and one evaluation per plane.  Sliders use
  them, which makes frictionless supports on cylinders exact (no spurious rotational locking).
* Node order: tet10 corners 0-3, then edges (0,1) (1,2) (2,0) (0,3) (1,3) (2,3); tri6 corners 0-2, then
  edges (0,1) (1,2) (2,0).  The gmsh-to-Anvil permutation is derived from gmsh's reference coordinates,
  not hard-coded.
* `VolumeMesh` extras: `order`, `n_bodies`, `size` (h used), `bface_normals`, `info`
  (`n_tets`, `n_nodes`, `mesh_time_s`, `bbox`, `volume_mm3`, `warnings`), plus `face_bfaces(refs)` and
  `surface_triangles()`.

### Elements and assembly
* Quadratic 10-node tetrahedron (default) with 4-point Gauss stiffness, or linear tet4 with 1 point.
  Consistent mass and body loads use a 14-point degree-5 rule.  Surface loads use a 7-point degree-5
  triangle rule on the **curved** tri6 faces.  All rules are verified exact on monomials.
* Isotropic material per body.  The element stiffness uses the isotropic identity
  K_ai,bj = Σ_g w|J| (λ G_ai G_bj + μ G_aj G_bi + μ δ_ij G_a·G_b).  All three terms come from one
  batched matmul P = Σ_g w|J| G Gᵀ, matching an explicit BᵀDB to 2e-16.  Assembly is vectorised and chunked
  (6000 elements per chunk), with no Python loop over elements.  Only the upper triangle of the reduced
  (free-dof) system is assembled, directly in CSR.
* Solver: MKL PARDISO through pypardiso's ctypes binding, real SPD (mtype 2), upper triangle, METIS
  ordering, 2 iterative-refinement steps.  The factorization is released after use.  A scipy `splu`
  fallback is used if MKL can't be loaded.

### Fixtures (exact, no penalty)
* `fixed`, `displacement` (`value` with `None` = free component, in mm), `slider` (zero normal
  displacement).  A slider on a **planar** face is a plane roller.  On a **curved** face it is a
  frictionless support whose normal follows the surface (cylinder means radial constraint).  Arbitrary
  (non-axis) normals are supported.
* Every node collects constraint rows from all fixtures, in priority order fixed > displacement > slider
  (then list order).  Axis-aligned rows are eliminated directly.  Nodes with a general direction get a
  local orthonormal frame built by Gram-Schmidt over their rows; element matrices of the touching elements
  are rotated (QᵀKQ) and the constrained local dofs eliminated.  So edges shared by two sliders, or by a
  slider and a fixed face, are handled correctly.
* **Rigid-body check before solving**: per connected component, the 6 rigid modes are projected onto the
  constrained dofs.  Any free combination raises `UnderConstrainedError` (a `ValueError`) whose
  `.free_modes` lists descriptions such as `"body 0: rotation about Z"`.
* Reactions are `K_c u − f_c` on the constrained dofs, rotated back to global and summed per fixture.  Each
  constrained direction belongs to exactly one fixture (the one that created it), so reactions balance the
  applied loads to round-off.  `reaction_moments` (N·mm) are taken about `reaction_points` (the centroid of
  the fixture's nodes).

### Loads
* `force`: total vector spread as a uniform traction F/A over the listed faces (consistent tri6 load
  vector on the curved geometry, so Σf = F exactly).
* `pressure`: MPa, positive pushes into the surface (t = −p n, outward n from the oriented tri6 faces).
* `gravity`: m/s², body force ρg on every body with density > 0 (kg/m³ is converted with ρg·1e-9 N/mm³).

### Results (static)
`u` (N,3) float32 mm, `von_mises` (N,) float32, `stress` (N,6) float32 [sxx syy szz sxy syz szx] MPa,
`fos` (N,) float32, `max_disp`, `max_disp_node`, `max_von_mises`, `max_von_mises_node`, `min_fos`,
`body_max_von_mises`, `body_min_fos`, `reactions`, `reaction_moments`, `reaction_points`, `applied_loads`,
`applied_total`, `strain_energy` (N·mm; `None` when displacements are prescribed), `surf_tris` (4K,3)
int32, `dofs` (3N), `dofs_free`, `nnz_factor`, `residual`, `timings`, `warnings`.

Stress recovery: the stress is evaluated at the 10 nodes of every element, then averaged at each node
over the elements **of the same body**.  `von_mises` is the max over the bodies meeting at a node (so a
soft/stiff interface isn't smeared).  `fos = yield / von_mises` per body, and `min_fos` is the minimum
over bodies.  `stress` is the all-element average, used for component plots.

### Modal: `solve_modal(mesh, materials, fixtures, n_modes=6)`
Consistent mass with `eigsh` shift-invert, where OPinv is a cached PARDISO factorization of K − σM
without refinement.  Prescribed displacements are treated as fixed.  The number of rigid-body modes is
computed exactly from the fixtures (the same projection as the static check).  If it is non-zero,
σ = −1e-9·median(diag K / diag M) (keeps K − σM SPD) and n_modes + n_rigid pairs are computed; the lowest
n_rigid are reported separately and dropped.  Returns `freqs_hz`, `modes` (each (N,3) float32 scaled to
max |u| = 1), `eff_mass_frac` (n,3), `n_rigid_modes`, `rigid_modes` (descriptions), `rigid_freqs_hz`,
`mass_kg`, `surf_tris`, `dofs`, `dofs_free`, `timings`, `warnings`.

### Thermal (steady state): `solve_thermal(mesh, materials, bcs)`
Conduction with `k` in W/(m·K) per body.  BCs:
`{"type":"temperature","faces","value": °C}`,
`{"type":"heat_flux","faces","value": W/mm² into the body}` or `{"type":"heat_flux","faces","power": W}`,
`{"type":"convection","faces","h": W/(m²·K),"T_inf": °C}`, and
`{"type":"heat_generation","bodies":[..]|None,"power": W}`.
Returns `T`, `max_T`, `min_T`, `flux` |q| (W/mm²), `flux_vec`, `heat_flow` (W **into** the body per BC;
at steady state these sum to zero), `surf_tris`, `dofs`, `timings`.

### Materials (`materials.py`)
`MATERIALS[name]` = {name, E MPa, nu, density kg/m³, yield MPa, k W/mK, alpha 1/K, color, note} for
Aluminum 6061-T6, 7075-T6, Steel 1018, 4140, Stainless 304, Ti-6Al-4V, Brass, Copper, PLA, PETG, ABS, ASA,
Nylon PA12, Nylon PA6-CF, TPU 95A, Polycarbonate, Delrin (POM) and carbon fibre plate (quasi-iso).
`get_material(name)` does case-insensitive, alias ("6061", "pom", "tpu") or unique-substring lookup and
returns a copy.  Plastic values are for **printed** parts (FDM XY, 100 % infill); see the module docstring
for Z-direction derating.

## Validation

Run `~/anvil/.venv/bin/python tests/test_structural.py` to regenerate the table (pytest plus a printed table).
All 17 tests pass in 46 s (load average ~17 from other jobs).  tet10 throughout unless noted.

| case | quantity | expected | FE | error | tol |
|---|---|---|---|---|---|
| a cantilever L/h=20 | tip deflection mm | 1.60306 | 1.59677 | 0.393% | 2.0% |
| a cantilever L/h=20 | sigma_xx top @ mid-span MPa | 60 | 60.0137 | 0.023% | 2.0% |
| a cantilever L/h=20 | reaction Fz N | 100 | 100 | 0.000% | 0.0% |
| a cantilever L/h=20 | reaction moment My N*mm | -20000 | -20000 | 0.000% | 0.1% |
| b axial bar | max sigma_xx = F/A MPa | 10 | 10 | 0.000% | 0.1% |
| b axial bar | min sigma_xx = F/A MPa | 10 | 10 | 0.000% | 0.1% |
| b axial bar | von Mises max MPa | 10 | 10 | 0.000% | 0.1% |
| b axial bar | min FOS = yield/(F/A) | 25 | 25 | 0.000% | 0.1% |
| b axial bar | end u_x = FL/EA mm | 0.005 | 0.005 | 0.000% | 0.0% |
| b axial bar | side u_y = -nu F a/EA mm | -0.00015 | -0.00015 | 0.000% | 0.1% |
| b axial bar | slider reaction Rx N | -1000 | -1000 | 0.000% | 0.0% |
| b axial bar | pressure p -> sigma_xx = -p MPa | -5 | -5 | 0.000% | 0.1% |
| b axial bar | pressure reaction = p A N | 500 | 500 | 0.000% | 0.0% |
| b axial bar | prescribed u: reaction = EA d/L N | 10000 | 10000 | 0.000% | 0.0% |
| c plate with hole d/W=0.1 | Kt (gross) Peterson | 3.03542 | 3.10397 | 2.258% | 5.0% |
| c plate with hole d/W=0.1 | max von Mises / s0 | 3.03542 | 3.05973 | 0.801% | 5.0% |
| Lame thick cylinder | inner radial displacement mm | 0.000953333 | 0.000953224 | 0.011% | 0.5% |
| Lame thick cylinder | inner hoop stress MPa | 16.6667 | 16.6285 | 0.229% | 2.0% |
| Lame thick cylinder | pressure resultant = p*2*ri*lz N | 1000 | 1000 | 0.000% | 0.2% |
| e bonded 2-box stack | tip defl vs single box mm | 1.59677 | 1.59678 | 0.001% | 1.0% |
| f slider (axis) | top u_z = -p h / E mm | -0.002 | -0.002 | 0.000% | 0.1% |
| f slider (axis) | side u_x = nu p a / E mm | 0.0003 | 0.0003 | 0.000% | 0.2% |
| f slider (axis) | reaction |R| = p a^2 N | 4000 | 4000 | 0.000% | 0.0% |
| f slider (rotated) | top u_z = -p h / E mm | -0.002 | -0.002 | 0.000% | 0.1% |
| f slider (rotated) | side u_x = nu p a / E mm | 0.0003 | 0.0003 | 0.000% | 0.2% |
| f slider (rotated) | reaction |R| = p a^2 N | 4000 | 4000 | 0.000% | 0.0% |
| f slider (curved bore) | top u_z = -p h / E_oed mm | -0.00111429 | -0.00111428 | 0.000% | 0.5% |
| f slider (curved bore) | sigma_rr = -p nu/(1-nu) MPa | -4.28571 | -4.28569 | 0.001% | 1.0% |
| g gravity cantilever | tip deflection mm | 0.00926458 | 0.00921647 | 0.519% | 2.0% |
| g gravity cantilever | reaction = weight N | 1.54017 | 1.54017 | 0.000% | 0.0% |
| multi-material bar | end u_x mm | 0.0195138 | 0.0194532 | 0.311% | 1.0% |
| multi-material bar | median von Mises body 0 = F/A | 20 | 20 | 0.000% | 1.0% |
| multi-material bar | median von Mises body 1 = F/A | 20 | 20.0001 | 0.001% | 1.0% |
| tet4 axial bar | sigma_xx = F/A MPa | 10 | 10 | 0.000% | 0.1% |
| d modal cantilever | f1 bending Hz | 203.542 | 203.976 | 0.213% | 3.0% |
| d modal cantilever | f2 bending (other plane) Hz | 203.542 | 203.978 | 0.214% | 3.0% |
| d modal free-free | f1 bending Hz (6 rigid modes dropped) | 1284.84 | 1285.69 | 0.066% | 3.0% |
| d modal free-free | mass kg | 0.157 | 0.157 | 0.000% | 0.0% |
| modal rotated slider | max freq change (4 modes) | 0 | 1.23456e-05 | 0.001% | 1.0% |
| thermal conduction bar | heat flow W | 5 | 5 | 0.000% | 0.0% |
| thermal conduction+convection | heat flow W | 2.66667 | 2.66667 | 0.000% | 0.0% |
| thermal conduction+convection | end temperature C | 46.6667 | 46.6667 | 0.000% | 0.0% |
| thermal flux+convection | hot-end T C | 110 | 110 | 0.000% | 0.0% |

Notes on the references:
* Cantilever 200×10×10, fixed end, 7.6k tets (h=2.5); reference is Timoshenko (EB + shear, κ=10(1+ν)/(12+11ν)).
* Plate with hole: quarter model, 3 symmetry sliders, t/r=0.4 (8 mm full thickness); Peterson finite-width Kt.  FE σxx is +2.3 % because the mid-plane Kt of a thick plate is above the plane-stress value (3D effect); von Mises (includes σzz) is within 0.8 %.  With pure auto sizing (55k tets, no refine) Kt = 3.11.
* Modal references are Euler-Bernoulli with a first-order Timoshenko (shear + rotary inertia) correction.
* Multi-material: 1D theory ignores the Poisson-mismatch stiffening at the bonded interface (0.3 %).
* Rotated slider: the whole block / beam is rotated 20-30° so every constrained node uses a local frame; results match the axis-aligned case to round-off (static) or 1e-5 (modal).
* Curved bore: half rod in a frictionless cylindrical support (slider on the curved face). Without the symmetry plane, `UnderConstrainedError` is raised (rotation about the axis is free), which is also tested.

## Performance

Machine: Ryzen 7 7840HS (8 cores / 16 threads), 92 GB.  **All runs below happened while another session's
3D magnetics solve held 5-6 cores** (load average 14-20, numpy DGEMM 28-49 GF/s against several hundred
when idle).  They are pessimistic; the absolute times on an idle machine should be several times lower.
PARDISO reached 24-26 GF/s under this load regardless of thread count.

Part: 120×60×20 aluminium bracket with R8 corner fillets, a pocket with R1.5 edge fillets, 4 × Ø6.4
holes, a Ø24 spherical boss and a chamfer (46 faces).  Fixed on two holes, 2 kN on the other two.

| mesh (auto, target) | tets | nodes | DOFs | mesh s | static total s | assemble | factor | solve | stress | nnz(L) | modal (6) total s |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 50k target | 51,106 | 83,316 | 249,948 | 21.3* | 39.6 | 7.2 | 29.9 | 0.9 | 1.1 | 148 M | 67.1 (eigsh 10.4) |
| 100k target | 116,268 | 182,340 | 547,020 | 29.1* | 125.0 | 15.5 | 96.2 | 1.8 | 10.3 | 470 M | 181.8 (eigsh 33.0) |
| simpler bracket, auto (load ~7) | 49,029 | 77,286 | 231,858 | 1.8 | 16.4 | 1.5 | 13.4 | 0.5 | 0.8 | 160 M | - |
| beam 7.6k tets (load ~13) | 7,578 | 13,674 | 41,022 | 0.6 | ~2.5 | 0.4 | 0.5 | 0.06 | 0.3 | - | 2.4 (4 modes) |

\* includes the auto-size feedback pass: the first try made 142k tets because of the R1.5 fillets, and the
mesh was redone at h 2.23 → 3.16 mm.  Results converge between the two meshes (max displacement 0.4381 vs
0.4386 mm, f1 1156.2 vs 1155.6 Hz), and reactions equal the applied 2000 N to round-off.

Takeaways: the PARDISO factorization dominates (about 75-80 %) and grows roughly like DOFs^1.5-2.  The
default auto size (~50k tets, ~250k DOFs) is the sweet spot.  Tet10 at that density already gives
<0.5 % displacement error on the validation cases.  Factor memory is ~8 B × nnz(L) (1.2 GB at 148 M,
3.8 GB at 470 M).

## Known limits and gotchas
* **Linear only**: small strain, no contact (bodies are either bonded or completely independent), no
  plasticity, no buckling, no large rotation.  TPU and other soft materials are only meaningful for small
  strains.
* **Singular peaks**: the max von Mises at re-entrant sharp corners, at the edge of a `fixed` face, or at
  a bonded bimaterial free edge is a mathematical singularity.  It grows with mesh refinement, so
  `min_fos` taken there is conservative and mesh-dependent.  Model a real fillet, or read the stress a
  little away from the corner.  Fillet peak stress with auto size is typically within about 5-10 %; use
  `refine` on the fillet faces for better.
* `force` is a uniform traction.  There is no bearing (sinusoidal) or remote load / moment type yet.
* Isotropic materials only; the carbon-fibre plate is an in-plane quasi-isotropic approximation.  There is
  no thermal-stress coupling yet (`alpha` is stored for later).
* gmsh is global state: never call `mesh_bodies` concurrently from threads of one process (separate worker
  processes are fine).  It initialises and finalises gmsh itself, or adds and removes its own model if gmsh
  is already initialised.
* Factor memory: PARDISO uses roughly 8 bytes × `nnz_factor` (for example ~1.3 GB at 160M).  On this
  8-core laptop CPU the factorization dominates the runtime and scales roughly with DOFs^1.5-2.
* Units: mm, N, MPa, s; density kg/m³; g in m/s²; k in W/(m·K); h in W/(m²·K); heat flux in W/mm².
