# Anvil FEA module interfaces (contract between the CAD core and the solvers)

Anvil = local parametric CAD (OpenCascade via build123d/OCP 8.0, Python 3.12 venv at ~/anvil/.venv).
The CAD core (server, features, UI) calls these solver modules inside a worker subprocess.

## Shared rules
* Units: **mm** for geometry in/out, N for force, MPa for stress/modulus, T for flux density, A/m for H.
  Material density in kg/m^3 (convert internally).
* Input bodies are OCP `TopoDS_Shape` solids (build123d `Solid.wrapped`). `anvil.topo.read_brep(text_or_path)` /
  `write_brep(shape)` convert.  Face ids: `anvil.topo.faces(shape)[i]` is face `i` (OCP 8: maps are in OCP.collections,
  static methods have no `_s` suffix on TopoDS: `TopoDS.Face(x)`).  A face ref across bodies = `[body_index, face_index]`.
* Pure functions, no global state, no prints (use the `progress(frac: float, msg: str)` callback if given, may be None).
* Return plain dicts of numpy arrays / floats / lists (the core JSON-ifies them). Keep display data compact (float32 ok).
* Linear solves: `pypardiso.spsolve` (installed) is the default fast path; fall back to scipy if it fails.
* Meshing: `gmsh` 4.15 python API (installed). Import shapes into gmsh through a temporary .brep file
  (`gmsh.model.occ.importShapes`) and map gmsh surfaces back to Anvil face ids **by geometry** (centroid + area +
  bbox match), never by assuming tag order.  Always `gmsh.initialize()`/`finalize()` inside the call (or a context
  manager), `General.Terminal=0`, `General.NumThreads` = cpu count.
* The machine: 16 cores, 92 GB RAM, Linux. Target: typical part (≈50k–150k quadratic tets) solves in < 20 s.
* Do not run git (the core author commits). Only create/edit the files listed for your module.

## Structural  (`anvil/fea/mesh.py`, `anvil/fea/structural.py`, `anvil/fea/materials.py`)
```python
mesh_bodies(shapes: list[TopoDS_Shape], size: float | None = None, order: int = 2,
            bonded: bool = True, progress=None) -> VolumeMesh   # dataclass
#   nodes (N,3) f64 mm; tets (M,10|4) int64; tet_body (M,) int
#   bfaces (K,6|3) int64 boundary triangles; bface_ref (K,2) int (body, face)
#   bonded=True: touching bodies are fragmented so the mesh is conformal (glued contact)

solve_static(mesh, materials: list[dict], fixtures: list[dict], loads: list[dict], progress=None) -> dict
solve_modal(mesh, materials, fixtures, n_modes=6, progress=None) -> dict
solve_thermal(mesh, materials, bcs: list[dict], progress=None) -> dict          # steady state (stretch goal)

materials[i] (one per body): {"name","E" MPa,"nu","density" kg/m3,"yield" MPa, "k" W/mK (thermal)}
fixtures: {"type":"fixed","faces":[[b,f],..]}
          {"type":"displacement","faces":..,"value":[ux|None,uy|None,uz|None]}   # mm, None = free
          {"type":"slider","faces":..}   # zero normal displacement on (planar) faces
loads:    {"type":"force","faces":..,"vector":[Fx,Fy,Fz]}     # total N, spread over the faces by area
          {"type":"pressure","faces":..,"value":p}           # MPa, positive pushes into the surface
          {"type":"gravity","vector":[gx,gy,gz]}             # m/s^2, acts on all bodies
static result: {"u":(N,3) mm, "von_mises":(N,) MPa nodal-averaged, "max_disp","max_von_mises","min_fos",
                "reactions":[[Fx,Fy,Fz] per fixture], "surf_tris":(T,3) int linear display triangles into nodes,
                "dofs":int, "timings":{...}}
modal result:  {"freqs_hz":[..], "modes":[(N,3) normalised], "surf_tris":...}
```

## Magnetostatics (`anvil/fea/magnetic3d.py`, `anvil/fea/magnetic2d.py`, `anvil/fea/magmaterials.py`)
```python
material: {"kind":"magnet","grade":"N52"|..., or "Br":T,"mu_r":1.05, "direction":[x,y,z] (2D: [x,y])}
          {"kind":"iron","bh":"1018 Steel"|[[H A/m, B T],..]}   or {"kind":"linear","mu_r":..}  or {"kind":"air"}
solve_magnetostatic_3d(shapes, materials, force_groups: list[list[int]], padding=None, mesh_size=None,
                       order=2, progress=None) -> dict
   {"forces":[[Fx,Fy,Fz] N per group], "torques":[[Tx,Ty,Tz] N·m about group centroid], "energy" J,
    "surface":{"nodes":(N,3),"tris":(T,3),"B":(N,) T magnitude,"body":(T,) int},   # body surfaces for display
    "slice": callable-free data the core can draw: {"origin","normal","nodes2d"...} optional,
    "dofs", "newton_iters", "timings"}
solve_magnetostatic_2d(regions: list[{"outer":[[x,y],..] mm,"holes":[[[x,y],..],..],"material":{..}}],
                       problem="planar"|"axisymmetric", depth=mm (planar), force_groups: list[list[int]],
                       mesh_size=None, progress=None) -> dict
   {"forces":[[Fx,Fy] N per group], "energy", "mesh":{"nodes":(N,2),"tris":(T,3),"region":(T,)},
    "B":(T,2) per element T, "Bmag_nodal":(N,), "A":(N,) , "flux_lines": optional polylines}
   axisymmetric: x = r, y = z, only Fy (axial) is meaningful.
```
