# Studies: how simulations are stored and run

A study lives in the document (`doc.studies[]`) and is edited with the ops `add_study {study}`,
`update_study {id, patch}`, `delete_study {id}`.  Faces are ordinary references (including `{"t":"q",...}` queries),
so a study follows the model as it changes.  Running it:

```
POST /api/study/run {id}            → {id, state:"running", ...}
GET  /api/study/{id}/status         → {state: running|done|error|cancelled|none, progress 0..1, msg, error?, seconds?,
                                       stale?: true when the model/setup changed since the result, summary?: {...}}
GET  /api/study/{id}/result         → binary arrays for plotting (nodes, tris, fields)
POST /api/study/cancel {id}
POST /api/render {study: id, field?: "von_mises"|"disp"|"fos"|"T"|"flux"|"B", view, ...}  → PNG of the result plot with a legend
```
Progress and completion are also pushed over the WebSocket as `{type:"study", id, state, progress, msg, ...}`.
The solve runs in a separate process (`python -m anvil.fea.worker <jobdir>`), results are cached in `~/.cache/anvil/runs/`.

## Study JSON
```
{"type": "static" | "modal" | "thermal" | "magnetic", "name": "...",
 "bodies": [body ids] | null,            # null = every visible solid part
 "materials": {body id: name},           # optional override; normally the part's own material (op set_body {id, material})
 "mesh": {"quality": "draft"|"standard"|"fine"|"very_fine", "size": "2 mm"|null, "order": 2,
          "refine": [{"faces": [refs], "size": "0.5 mm"}]},

 # static (and modal, which uses only fixtures)
 "fixtures": [{"type": "fixed" | "slider" | "displacement", "faces": [refs], "value": [ux, uy, uz]}],   # mm, null = free
 "loads": [{"type": "force", "faces": [refs], "magnitude": "200", "direction": "normal"|"+x".."-z"|[x,y,z]},   # N total
           {"type": "force", "faces": [refs], "vector": [Fx, Fy, Fz]},
           {"type": "pressure", "faces": [refs], "value": "0.5"},        # MPa, into the surface
           {"type": "gravity", "direction": "-z", "g": "9.81"}],
 "n_modes": 6,

 # thermal
 "thermal": [{"type": "temperature", "faces": [refs], "value": "25"},     # °C
             {"type": "heat_flux", "faces": [refs], "power": "5"},        # W total into the part
             {"type": "convection", "faces": [refs], "h": "10", "T_inf": "25"}],   # W/m²K, °C

 # magnetic (3D magnetostatics: permanent magnets + nonlinear steel, no coils)
 "magnetic": {body id: {"kind": "magnet", "grade": "N52", "direction": "+z" | [x,y,z]}     # arrow = out of the north pole
                     | {"kind": "iron", "bh": "1018 Steel"} | {"kind": "air"}},            # unlisted parts are non-magnetic
 "force_on": [[body ids], ...] | null,   # null = all magnets as one group, all steel as another
 "mesh_size": "1.5 mm" | null, "padding": "60 mm" | null}
```
Materials: structural names from `GET /api/defs` → `materials` (PETG, PLA, Aluminum 6061-T6, Steel 1018, …); magnet grades
and steel B-H curves in `materials._groups`.

## Summaries (the `summary` field of the status)
* static: `max_von_mises` MPa, `max_disp` mm, `min_fos`, `reactions` [[Fx,Fy,Fz] per fixture, N], `applied_total`,
  `max_von_mises_at`, `max_disp_at`, `mesh {tets,nodes,size}`, `dofs`, `seconds`, `warnings`
* modal: `freqs_hz`, `mass_kg`, `n_rigid_modes`
* thermal: `max_T`, `min_T`, `heat_flow`
* magnetic: `forces` [[Fx,Fy,Fz] N per group], `torques` N·m, `max_B` T, `energy` J

Limits: linear statics only (no contact: touching parts are bonded; no plasticity or buckling); peak stress at sharp
re-entrant corners is mesh dependent; magnetics has no coils/currents.  See docs/fea_structural.md and docs/fea_magnetic.md
for the validation tables.
