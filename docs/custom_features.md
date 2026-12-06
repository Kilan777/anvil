# Writing your own features (Anvil's FeatureScript)

A feature is a Python function plus a parameter spec.  The spec builds the dialog, validates input and tells Claude
what the feature takes.  Built-in features use exactly the same API (`anvil/features/*.py`); `hole.py` and `thread.py` are good examples
to read.

Put a `.py` file in `~/.anvil/features/` (or use document menu → *Custom features (Python)*, which saves there and
hot-loads).  The feature then shows up under **Custom** in the toolbar, in search (`S`), and in Claude's tool list.

```python
from anvil.feature import feature, P, FeatureError
from anvil.geom import Axis


@feature("standoff", "Standoff", category="Custom", icon="hole", params=[
    P.ref("at", "Sketch points", kinds=["skpoint"]),
    P.length("od", "Outer diameter", "7 mm", min="0.1 mm"),
    P.length("height", "Height", "6 mm"),
    P.enum("thread", "Hole for", [("M2.5", "M2.5 insert"), ("M3", "M3 insert")], "M3"),
    P.boolean("gusset", "Fillet the base", True),
    P.length("fillet", "Fillet radius", "1 mm", show_if={"gusset": True}),
])
def standoff(ctx, p):
    """A boss with a heat-set insert hole at each sketch point."""
    hole_d = {"M2.5": 4.0, "M3": 4.0}[p.thread]
    if p.od <= hole_d + 1.2:
        raise FeatureError("the wall would be thinner than 0.6 mm", "od")
    for pt in p.at:
        up = pt.plane.normal
        boss = ctx.k.cylinder_tool(Axis(pt.point, up), p.od / 2, p.height, ctx.fid, "boss")
        ctx.apply(boss, "add")
        bore = ctx.k.cylinder_tool(Axis(pt.point + up * p.height, -up), hole_d / 2, p.height, ctx.fid, "bore")
        ctx.apply(bore, "remove")
```

## Parameters (`P.*`)

| builder | value the function receives |
|---|---|
| `P.length(id, label, default="10 mm", min=, max=)` | float, millimetres (the user types an expression: `12`, `1/4 in`, `#w/2`) |
| `P.angle(id, label, "30 deg")` | float, degrees |
| `P.number`, `P.integer` | float / int |
| `P.boolean(id, label, False)` | bool |
| `P.enum(id, label, [(value, label), ...], default, style="tabs")` | the chosen value |
| `P.string(id, label, "", multiline=True)` | str |
| `P.ref(id, label, kinds=[...], max=1, optional=True)` | **list** of resolved references (see below) |
| `P.lookup(id, label, table, levels, default)` | dict of the chosen keys (cascading standard → size → …) |
| `P.group("Title", [params], collapsed=False)` | (layout only) |
| `P.op()`, `P.scope()` | the usual New / Add / Remove / Intersect selector and the merge scope |

Any parameter can take `show_if={"other_param": value_or_list}` (several keys = all must match; `{"not": {...}}`
negates; a list of dicts = any).  Hidden parameters still arrive with their stored or default value.

`edit_logic=fn(old_params_or_None, new_params) -> new_params` on `@feature` runs whenever parameters are set (from
the dialog or from Claude): a fastener feature can use it to fill in dimensions when a standard size is picked and
to switch the standard to *Custom* when a dimension is edited by hand.

`toolbar={"after": "thread", "label": "My feature", "key": "Shift+N"}` on `@feature` asks for a button in the tool
row right after another feature's, with a default shortcut (otherwise the feature is listed under **More**).

## References the function receives

`kinds` lists what the user may pick; each resolved item has `.kind` and:

| kind | useful attributes |
|---|---|
| `face` | `.face` (TopoDS_Face), `.body`, `.info` → `{type, area, centroid, normal | axis, radius…}`, `.name` |
| `edge` | `.edge`, `.body`, `.info` → `{type, length, start, end, dir | center, axis, radius}` |
| `vertex` | `.vertex`, `.body`, `.point` |
| `body` | `.body` (`.shape`, `.id`, `.name`, `.tags`) |
| `skpoint` | `.point` (world xyz), `.plane` (the sketch plane: `.origin .x .y .normal`), `.pid` |
| `skedge` | `.edge`, `.info`, `.sketch` |
| `sketch` / `region` | `.sketch` (regions, edges, points, plane) / `.region` |
| `plane` / `axis` | `.plane` / `.axis` |

Helpers on `ctx`: `plane_of(ref)`, `axis_of(ref)`, `direction_of(ref)`, `point_of(ref)`,
`profile_faces(refs) → (faces, plane, sketch_edges)`.

## Making geometry (`ctx`)

* `ctx.apply(tool, "new" | "add" | "remove" | "intersect", scope=None, name=None)` — the workhorse.  A *tool* is a
  solid with named faces (`ctx.k.Tool`).  Applying through `ctx.apply` is what lets **feature patterns and mirror**
  repeat your feature, and keeps face names (so later features and sketches stay attached).
* Tools from the kernel (`ctx.k` = `anvil.kernel`): `prism(faces, vector, fid, sketch_edges, both=, draft_deg=)`,
  `revolve(faces, axis, angle, fid)`, `cylinder_tool(axis, r, length, fid)`, `tube_tool(axis, r_in, r_out, length, fid)`,
  `cone_tool(...)`, `box_tool(plane, x0, y0, x1, y1, z0, z1, fid)`, `polygon_face_2d(plane, pts)`,
  `circle_face(plane, cx, cy, r)`, `fuse_tools`, `cut_tool`, `common_tool`, `boolean_shapes("fuse"|"cut"|"common", a, b)`,
  `transform_tool(tool, T)`, measurement helpers (`volume`, `face_area`, `edge_convexity`, `ray_hits`,
  `point_in_solid`, `interference`, `face_sample(face) → (point, outward normal)`).
* Helices: `helix_wire(axis, xdir, radius, pitch, turns, left=, taper_deg=)` (a sweep path) and
  `helical_solid(axis, xdir, profile, pitch, turns, fid, roles=, left=, end_radii=)`, which sweeps a closed `(r, z)`
  polygon round an axis: the fast, exact way to make threads, worms and screw conveyors (it is what Thread uses).
* Changing a body in place (`ctx.set_body(result)`): `fillet(body, edges, r, fid, radius2=)`,
  `chamfer(body, edges, d1, fid, d2=, angle_deg=, flip=)`, `shell`, `draft`, `offset_faces(body, faces, distance, fid)`
  (move faces of any type along their normals), `delete_faces(body, faces, fid)` (remove and heal), and
  `face_feature_tool(body, faces, fid) → (healed body, tool, "add" | "remove")`, which lifts the hole / pocket / boss
  that a set of faces forms off the part as a tool you can move or pattern.  `thicken_faces(faces, t, fid)` gives a
  skin over faces as a tool.
* Thin walls from sketch curves: `anvil.features._profile` (`chains_from_edges`, `offset_chain`, `thin_faces`), used
  by Extrude / Revolve *Thin* and by Rib.
* Or use **build123d** directly and hand over the result:
  `ctx.apply(ctx.k.Tool(shape.wrapped, {}), "add")` — unnamed faces get names automatically.
* `ctx.bodies` (dict id → Body), `ctx.set_body(body)`, `ctx.add_body(shape, name=, tags=)`, `ctx.remove_body(id)`.
  Tag a body `{"hardware": "nut"}` and later features will not cut or merge it by default.
* `ctx.output_plane(plane)` / `ctx.output_axis(axis)` for construction features.
* `ctx.debug(shape, "#ff00ff")` shows a see-through preview while the dialog is open (for example the hardware a pocket is made for).
* `ctx.warn("…")` marks the feature yellow; `raise FeatureError("…", "param_id")` marks it red and points at a field.
* `ctx.info[...]` attaches numbers to the result (visible to Claude and in the API).
* **Drag handles**: `ctx.info["handles"] = [{"param": "depth", "origin": [x, y, z], "dir": [dx, dy, dz]}]` puts an
  arrow in the viewport for a length parameter: `origin` is where the arrow starts when the parameter is 0, `dir` the
  unit direction the geometry grows in as it increases (already flipped if the feature has a flip option).  Optional
  `"min"` (default 0; give a large negative number for a signed distance) and `"scale"` (0.5 when the tip should sit
  at half the value, as for a symmetric depth).  Set it before the geometry is built, so the handle stays usable
  while the feature is failing.
* Curve bodies: `ctx.add_body(wire, kind="curve", tags={"no_merge": True})` adds a wire (the Helix does this); it is
  drawn and can be picked edge by edge, and solid features leave it alone.  Surface bodies: see the next section.
* `ctx.variables`, `ctx.length(expr)`, `ctx.angle(expr)` for evaluating expressions yourself.

Units inside feature code: millimetres and degrees, numpy arrays for points and directions.

## Surface, curve and composite bodies

A body has a `kind`: `solid`, `surface` (a face, a shell, or several), `curve` (a wire) or `composite` (a group of
bodies kept as one entry).  The snapshot (`state.bodies[i].kind`), the mesh, picking, hiding, colours and STEP / STL /
3MF / BREP export work for all of them; `GET /api/massprops/<id>` gives a surface its area and volume 0, a curve its
`length_mm`.  Default names are *Part n*, *Surface n*, *Curve n*, *Composite n*.

* `ctx.apply(tool, op)` decides by the tool's shape: a tool without a solid always becomes a new surface or curve body
  (it is never merged into or cut out of solids), and Add / Remove / Intersect only ever touch `kind == "solid"`
  bodies.  So a feature that makes a sheet does `S.record_surface(ctx, tool)` and one that makes a curve
  `curves.record_curve(ctx, wire)`: both go through `ctx.apply`, which is what lets feature patterns and Mirror repeat
  them.  `ctx.solids()` lists the solid bodies only.
* Helpers live in `anvil.features._surf` (imported as `S`):
  selections → curves `edges_of_refs(ctx, refs, param)` (a sketch gives all its curves, a region or flat face its
  outline, one edge of a curve body the whole curve), `wires_of_edges`, `one_wire`; sheets from curves `prism_sheet`,
  `revolve_sheet`, `sweep_sheet`, `loft_sheet`; `sweep_controlled` (twist / scale / guide / fixed orientation) and
  `loft_conditioned`, `loft_along_path`, `_loft.guided_loft`; `offset_sheet(faces, d, fid)`,
  `fill_patch(boundary, fid, points, inner)` (boundary = `[(edge, support face | None, 0 | 1 | 2)]` for position /
  tangent / curvature), `extend_face`, `tangent_strip`; cutting `cutter_from_refs`, `split_shape`, `split_faces`
  (divide faces, body stays whole), `side_of`; joining `sew_named(parts, tol, fid)`, `solid_from_closed`,
  `components`, `free_edges`; curves `spline_through(points, closed, t_start, t_end)`, `bezier_edge`, `section_edges`,
  `wire_eval`, `edge_end` (point, outward tangent, curvature vector), `edge_length` (adaptive, exact on ellipses).
* Face names on surfaces follow the solid convention: `<fid>/side/<sketch entity>` for extruded / revolved sheets,
  `<fid>/fill`, `<fid>/offset/n`, `<fid>/boundary`, `<fid>/extend`, `<fid>/cap`; a face that is split keeps its name
  on both halves; Replace face gives the new face the name of the one it replaces.

### What the built-in surface, curve and solid features do

| type | name | parameters (ids) | notes and limits |
|---|---|---|---|
| `extrude` `revolve` `sweep` `loft` | — | `op: "surface"` + `curves` (sketch, sketch curves, edges, region outlines) instead of `profile` | Open or closed curves, no caps. Extrude: all end types, `direction` for edges without a sketch. Switching the tab carries the selected sketch across (editing logic). |
| `sweep` | Sweep | `orientation` (follow / fixed), `twist`, `scale`, `guide` | Plain sweeps are exact pipes; with twist / scale / guide / fixed the sweep is a loft through up to 400 placed copies of the profile (volume exact to about 1e-6), needs an open path without sharp corners. |
| `loft` | Loft | `start_cond` / `end_cond` (none, normal, tangent) + `start_mag` / `end_mag`, `guides`, `path` | End conditions need flat end profiles; curved profile edges are refitted as splines (1e-7). A point may be the first or last profile. Guides: the skin is fitted in strips between the guides (they and the profiles lie on it to about 1e-4 of the size; not combined with end conditions or a path). Path: `BRepOffsetAPI_MakePipeShell` through the profiles. |
| `offset_surface` | Offset surface | `faces` (faces or bodies), `distance`, `flip` | 0 copies the faces. |
| `fill` | Fill | `edges` (closed loop), `continuity` (position / tangent / curvature), `guides`, `op` (new / add), `solid` | A flat loop gives an exact plane; otherwise a fitted patch (1e-5 .. 1e-3). Tangency cannot be met where the faces round the opening stand square to the patch (a dome over an open tube end stays flat): that is reported as a warning. |
| `boundary_surface` | Boundary surface | `u`, `v`, `continuity` | U only: a loft through the curves. U and V: the first and last of each form the outline (they must meet at their ends), the others shape the inside. |
| `extend_surface` | Extend surface | `edges` (open edges, or a surface = all of them), `distance` | Whole patches (extruded, revolved, swept, lofted sheets) continue along their own surface; trimmed faces get a tangent strip. No negative (trim back) distance: use Split. |
| `knit` | Knit surfaces | `surfaces`, `tolerance`, `solid`, `keep` | Becomes a solid when watertight. |
| `enclose` | Enclose | `op`, `surfaces` (surfaces, faces, planes), `keep`, scope | Surfaces may run past each other (`BOPAlgo_MakerVolume`); every closed pocket becomes solid. |
| `thicken` | Thicken | `faces` now takes surface bodies too | |
| `split` | Split | `mode` (part / face), `bodies` / `faces`, `plane` (plane, faces, surface body, sketch curves, edges), `extend`, `direction`, `keep`, `keep_tools` | Part: solids, surfaces and curves. Face: the tool must cross a face completely or form a closed loop on it. |
| `delete_face` | Delete face | `mode` (heal / cap / open) | Leave open turns a solid into a surface and trims faces off a surface. |
| `replace_face` | Replace face | `faces`, `target` (surface, face, plane), `offset` | The target must reach across the part; the faces are pushed out past it and the part is cut back to it. |
| `spline3d` | 3D fit spline | `points`, `closed`, `start_dir`, `end_dir` | |
| `projected_curve` | Projected curve | `mode` (sketches / face), `a`, `b` / `curves`, `targets`, `direction`, `keep` | |
| `intersection_curve` | Intersection curve | `a`, `b` (faces, bodies, planes) | |
| `composite_curve` | Composite curve | `edges` | |
| `bridging_curve` | Bridging curve | `start`, `end` (edge or point), `match`, `start_mag`, `end_mag`, `start_flip`, `end_flip` | Tangent: cubic Bézier; curvature: quintic. |
| `fillet` | Fillet | variable: `radius_points` `"0.5: 4 mm, 0.75: 2"` | Radius control points between the two end radii. No chordal or conic fillets (OpenCascade has none). |
| `shell` | Shell | `thick_faces`, `thickness2` | One other thickness for chosen walls. |
| `hole` | Hole | `start` (sketch / part), `end: "up_to_next"` | From the part's surface: depths, counterbores and countersinks are measured where the axis meets a curved or slanted face, and the head is cleared out to the surface. |
| `mirror`, `linear_pattern`, `circular_pattern`, `curve_pattern` | — | `what: "all"` | Everything in the Part Studio at that point; parts, surfaces and curves keep their kind. |
| `composite_part` | Composite part | `bodies`, `closed`, `part_name` | A body of kind `composite` (closed: its parts are used up); later solid features leave it alone. |
| `text` | Text | `path`, `path_pos`, `path_flip` | Along a curve that lies in the text plane. |
| `import` | Import | — | Loose surfaces and curves in a STEP / IGES file come in as surface / curve bodies. |

## The Code feature

For one-offs there is the **Code** feature: build123d Python typed straight into a dialog, re-run as you type.

```python
plate = Box(v.w, 40, 6)                      # v.<name> are the document variables
slot = Pos(10, 0, 0) * SlotOverall(20, 6)    # any build123d object
result = plate - extrude(slot, 6, both=True)
```
`result` (a shape or a list) is applied with the dialog's New / Add / Remove / Intersect choice.

## Testing a feature without the UI

```python
from anvil import feature
from anvil.document import Document
from anvil.engine import Engine
feature.load_builtin(); feature.load_file("/home/me/.anvil/features/standoff.py")
d, eng = Document(), Engine()
d.add_feature("primitive", {"shape": "box", "x": "40", "y": "40", "z": "3", "op": "new"})
sk = d.add_feature("sketch", {"plane": [{"t": "q", "kind": "face", "normal": "+z"}],
                              "entities": {"a": {"type": "point", "x": 10, "y": 10}}, "constraints": []})
f = d.add_feature("standoff", {"at": [{"t": "skpoint", "sketch": sk, "id": "a"}]})
r = eng.regen(d.data)
print(r["results"][f].status, r["results"][f].message)
```
