# Assemblies

An Assembly tab holds *instances* of parts from the document's Part Studios (or from another `.anvil` file) and of
other Assembly tabs (sub-assemblies), and the *mates* that position them.  Instances follow their source: edit the
part and the assembly updates; the mates find their geometry again and re-solve.

Code: `anvil/assembly/` (`solver.py` numeric solver, `connectors.py` mate connectors, `model.py` data model +
operations + snapshot, `tools.py` insert sources / interference / mass / BOM / measure / export / the texts Claude
reads, `__init__.py` the hooks the server calls), UI `web/js/assembly.js` + `web/css/assembly.css` +
`web/js/icons_assembly.js`, tests `tests/test_assembly.py` and `tests/test_assembly_more.py`.

## Using it

| | |
|---|---|
| **Insert** (`I`) | Lists every Part Studio with its parts, the other Assembly tabs (under *Assemblies*, as sub-assemblies) and, under *From*, other documents.  A Part Studio with configurations has a *Configuration* picker: an instance keeps the configuration it was inserted with.  Click parts, or a Part Studio's header for all of them; then click in the view to drop them there, or accept to keep the Part Studio position.  Double-click to insert at once.  The same part can be inserted any number of times (`Part 1 <2>`); its instances share one mesh. |
| **Mates** | Pick a type (`M` fastened, `Q` revolute, `L` slider, `Shift+P` planar, `Y` cylindrical, `B` ball; parallel, pin slot, tangent and width under *More*).  Hover a face: its mate connector points appear (face centre, centres of holes and arcs, vertices, edge midpoints; on a cylinder: the axis and its ends).  **Hold Shift** for every connector point of the whole part, whichever face the cursor is on (they stay while Shift is held, so a point hidden behind a face can be reached).  The **origin** and its three planes (handles `T` `F` `R` at the origin, or the *Origin* row of the list) and every explicit **mate connector** can be picked too.  Click one on the part that should move, then one on the other part.  The dialog stays open for **Flip** (primary axis), **Reorient** (quarter turns about Z), **Offset**, **Limits** (a minimum and a maximum for every free value: a cylindrical mate has its travel and its angle), the exact value of each free motion, and the type.  Enter accepts, Esc undoes everything the dialog did. |
| **Tangent** | Click a face on each of two parts (flat, cylindrical or spherical).  Flip puts the part on the other side of a flat face (round faces: inside / outside). |
| **Width** | Click the two faces of the tab (one part), then the two faces it sits between (the other part): the planes half-way between them are made to coincide. |
| **Relations** | *Relations* menu: **gear** (two mates that turn, ratio, reverse), **rack and pinion** (a revolute and a slider, travel per turn), **screw** (one cylindrical mate, pitch), **linear** (two sliders, ratio).  Choose the mates in the dialog or click them in the list.  A relation holds from where the parts are when it is made. |
| **Mate connector** | *Connector*: click a point (same points as for a mate, or the origin).  It is listed under *Mate connectors*, drawn in the view, can be flipped, turned and moved (X / Y / Z and three angles in its own axes), hidden one by one (the eye) or all together (`J`), and picked in any mate.  Mates on it follow when it is edited; deleting it leaves its mates on the same spot. |
| **Group** (`G`) / **Fix** (`Shift+X`) | Lock the selected instances together as they are / ground them. |
| **Drag** | Left-drag a part: it moves within the freedom its mates leave, everything connected follows, mates and relations stay satisfied (a gear train turns, turn after turn).  *Tools → Show interference while dragging* turns the parts red that run into each other. |
| **Select, measure** | Click faces, edges and vertices of instances (or whole instances in the list): the bottom bar shows sizes of one thing and the distance / angle / centre distance between two, in assembly coordinates and in the document's unit.  The corner of the view names what is under the cursor. |
| **Sub-assemblies** | An inserted assembly is one rigid body (its own mates were solved in its own tab).  Right-click → *Make flexible*: its mates are solved in this assembly instead, so a hinge inside it can be moved here; each flexible instance keeps its own position.  The list shows its instances as a tree.  An assembly cannot be inserted where it would contain itself. |
| **Patterns** | *Pattern → Linear / Circular*: instances, a direction or axis (X / Y / Z or picked on a part: the Z of a connector point), spacing / angle, count (linear: a second direction too).  The copies move with their seed; a deleted copy is skipped. |
| **Replicate** | Select an instance that is mated to a hole (a screw), *Pattern → Replicate*: a copy with a copy of the mate goes onto every hole of the same size on the same face (or the whole part). |
| **Configurations** | Right-click an instance → *Configuration*: switch it to another configuration of its Part Studio.  The name is shown next to the instance when it is not the first one. |
| **Tools** | Interference check, mass properties, **bill of materials** (item, name, configuration, quantity, material, mass; sub-assemblies opened up or as rows; *Export CSV*), **named positions** (save where everything is, go back to it), **exploded views** (saved, with steps: instances + direction + distance; the slider plays the steps in order; display only), **section view** (also the view's own section button: a default plane or the selected flat face, with an offset slider), export of the positioned assembly as STEP / STL. |
| **List** | The origin, the instances (colour, configuration, joint freedom, fix and hide buttons, a red dot when the source is gone), mate connectors, and mate features: mates (value; red when unsatisfied), relations, groups, patterns.  Double-click to rename / edit; right-click for the rest. |

Shortcuts live in one table, `ASSEMBLY_SHORTCUTS` in `web/js/assembly.js`, resolved by `commandFor(e, app)` (which asks
`app.keys.lookup(e, 'assembly')` first when the app has a user-editable table).

## Data model

Everything is in the Assembly tab's own dict in the document (`doc.tabs[...]`), so it is saved, versioned and undone
with the rest:

```
instances:  [{"id": "i1",
              "source": {"tab": "ps1", "body": "f2", "doc": "/path/other.anvil"?, "config": "c1"?}   # a part (config: a row id of
                      | {"asm": "asm2"},                                                              #  that Part Studio) or an assembly
              "n": 1, "T": [16 numbers],                                # instance number of that part; pose, row-major 4x4, mm
              "name"?, "fixed"?, "visible"?, "color"?,
              "flexible"?: true, "poses"?: {child id: [16]},           # a flexible sub-assembly: its children's poses relative to T
              "pattern"?: "m7", "seed"?: "i1", "pk"?: [k, l]}]          # a copy made by a pattern
mates:      [{"id": "m3", "type": "fastened|revolute|slider|planar|cylindrical|ball|parallel|pin_slot|width", "name",
              "a": connector, "b": connector,         # a: on the part that moves when the mate is made; b: the reference
              "flip": bool, "reorient": 0..3,
              "offset"?: {"x","y","z","rx","ry","rz"},  # expressions, in b's connector frame
              "limits"?: {"min","max", "rz"?: {"min","max"}, ...},   # main value; other free values by name (x, y, z, rz)
              "turns"?: 1.25,                          # the angle in turns once it is past half a turn (the pose only gives it within one)
              "suppressed"?: true}
             | {"type": "tangent", "a": {inst, face}, "b": {inst, face}, "flip"?, "inside"?}
             | {"type": "group", "instances": [ids]}
             | {"type": "gear" | "linear", "mates": [m1, m2], "ratio", "reverse"?, "c"}      # value2 - (+-ratio) * value1 = c
             | {"type": "rack_pinion", "mates": [revolute, slider], "travel", "reverse"?, "c"}
             | {"type": "screw", "mates": [cylindrical], "pitch", "reverse"?, "c"}
             | {"type": "linear_pattern", "seeds": [ids], "dir", "spacing", "count", "dir2"?, "spacing2"?, "count2"?, "skip"?}
             | {"type": "circular_pattern", "seeds": [ids], "axis", "angle", "count", "skip"?}]
connectors: [{"id": "c4", "name", "conn": connector, "flip"?, "reorient"?, "move"?: {x, y, z, rx, ry, rz}, "hidden"?}]
positions:  [{"id": "p5", "name", "poses": {instance: [16]}, "sub"?: {instance: poses}, "turns"?: {mate: turns}}]
explodes:   [{"id": "x6", "name", "steps": [{"instances": [ids], "dir": [x, y, z], "distance": expr, "name"?}]}]
next_id:    int
```

A **mate connector** is a coordinate frame (origin, Z = primary axis, X = secondary axis):

```
{"inst": "i2", "leaf": "i1"?,                  # the instance; inside a sub-assembly instance, the path of the part
 "at": "centroid" | "edge" | "vertex" | "mid" | "frame",
 "face": <face ref>?, "edge": <edge ref>?, "vertex": <vertex ref>?, "face2": <face ref>?,     # persistent references (anvil/engine.py)
 "frame": {"o": [x,y,z], "z": [..], "x": [..]}}                                                 # the frame in the part's coordinates
{"inst": null, "at": "frame", "frame": {...}, "plane"?: "top"}     # on the assembly origin (ground)
{"inst": owner, "ref": "c4"}                                       # an explicit mate connector of this assembly
```

The face gives Z (outward normal of a flat face, axis of a cylinder / cone); `at` gives the origin (face centroid, or
the point of the axis next to it; centre of a circular edge / middle of a straight one; a vertex; `mid`: half-way
between `face` and `face2`).  References are resolved against the part's Part Studio state (in the instance's
configuration) at every solve; the stored X is kept so the frame does not spin, and the stored frame is the fallback
when a reference is gone (the mate then shows a warning).  When an operation is given a connector, a face / edge /
vertex may be an index (as in the mesh header), a persistent reference, or a query (`{"type": "cylinder"}`,
`{"normal": "+z", "at": "max z"}`: the filters of `engine.run_query` in the part's own coordinates; the first match is
stored as a persistent reference).

**What a mate means.**  With `A` = the connector on `a` (turned over about its X if `flip`, then `reorient` quarter
turns about Z) and `B` = the connector on `b` moved by `offset`, the mate locks some of the six components of `A`
seen from `B`:

| type | locked | free (values, limits) |
|---|---|---|
| fastened | everything | |
| revolute | position, Z axis | `rz` |
| slider | X, Y, orientation | `z` |
| planar, width | Z position, Z axis | `x`, `y`, `rz` |
| cylindrical | X, Y, Z axis | `z`, `rz` |
| ball | position | all rotations |
| parallel | Z axis | everything else |
| pin slot | Y, Z, Z axis | `x` (along `B`'s X, the slot), `rz` |
| tangent | the two surfaces touch (plane with a cylinder: 2 equations; every other pair: 1) | the rest |

**Defaults** when a mate is made without `flip` / `reorient`: two flat-face connectors start with their Z axes (the
outward normals) aligned, as in Onshape, so the two parts lie on the same side of the common plane until Flip seats
them face to face.  Anything else (a cylinder's axis has no natural direction) takes the choice that turns the part
least from where it is now.

**Body ids.**  The viewport draws one body per part: its id is the instance id, or inside a sub-assembly the path of
instance ids joined with dots (`i3.i1`).  Operations take either where an instance is meant.

## Server interface

Document operations (`POST /api/op {op, args}`; one undo step each; `"live": true` skips the undo step and is what a
dialog uses for its follow-up edits; `"tab": "<assembly tab id>"` addresses an assembly that is not showing):

| op | args |
|---|---|
| `asm_insert` | `parts: [{tab, body, doc?, config?} \| {asm}]`, or `assemblies: [tab ids]`, or `studio` (+ `bodies`, `doc`, `config`) for a whole Part Studio; `at: [x,y,z]`?, `fixed`? → `ids` |
| `asm_update_instance` | `id` or `ids`; `name`, `fixed`, `visible`, `color`, `opacity`, `config`, `flexible` |
| `asm_duplicate` | `ids` → `ids` |
| `asm_delete` | `ids`: instances (their mates, connectors and pattern copies go with them), mates, relations, groups, patterns (with their copies), connectors, positions, exploded views |
| `asm_add_mate` | `type`, `a`, `b` (connectors: `{inst, face, at?, edge?, vertex?, face2?}`, `{inst, origin, axis}`, `"origin"` / `"top"` / `"front"` / `"right"`, a connector id); `flip`?, `reorient`?, `offset`?, `limits`?, `value`?, `name`? → `id`, `solved` |
| `asm_update_mate` | `id`; any of `type`, `a`, `b`, `flip`, `reorient`, `offset`, `limits`, `name`, `suppressed`; group: `instances`; relation: `mates`, `ratio` / `travel` / `pitch`, `reverse`; pattern: `instances`, `dir`, `dir2`, `axis`, `spacing`, `spacing2`, `count`, `count2`, `angle`, `skip` |
| `asm_add_relation` | `type: gear \| rack_pinion \| screw \| linear`, `mates`, `ratio` / `travel` / `pitch`, `reverse`? → `id` |
| `asm_group` | `instances`, `name`? → `id` |
| `asm_set_value` | `id`, `value` (expression), `component`? (`z`, `rz`, `x`, `y`): move to an exact angle / distance |
| `asm_move` / `asm_set_poses` | `id` or `ids` + `translate: [dx,dy,dz]` or `matrix`; `poses: {inst: [16]}` (mates then pull back what they must) |
| `asm_move_mate` | `id`, `index` (order in the list) |
| `asm_add_connector` / `asm_update_connector` | `conn` (a connector as above), `name`, `flip`, `reorient`, `move: {x,y,z,rx,ry,rz}`, `hidden` → `id` |
| `asm_pattern` | `type: linear \| circular`, `instances`, `dir` / `axis` (`"x"` … `"-z"` or a connector), `spacing`, `count`, `dir2`?, `spacing2`?, `count2`?, `angle`? → `id` |
| `asm_replicate` | `instance`, `mate`?, `scope: face \| part` → `ids`, `mates` |
| `asm_save_position` / `asm_apply_position` | `name`, `id`? (update), `rename_only`? / `id` (or name) |
| `asm_save_explode` | `id`?, `name`, `steps: [{instances, dir: [x,y,z] \| "x"…, distance}]` → `id` |
| `asm_drag_commit` | store the poses of the drag in progress |
| `asm_solve` | solve again |

`POST /api/assembly {action, tab?, any?, ...}` is for what must not cost a state round trip (see `assembly.live`):
`drag_start {inst: body id, point}` → `{movable, reason?}`, `drag {origin, dir, interference?}` (the cursor ray) →
`{T: {body: [16]}, values, ms, interference?}`, `drag_cancel`, `drive {mate, value, component?, reset?}` (animation;
deg / mm), `sources {doc?}` (Part Studios with parts and configurations, assemblies that can be inserted),
`measure {items: [{body, kind: face|edge|vertex|body, index}]}` (the form of `/api/measure`, in assembly coordinates),
`interference`, `mass {ids?}`, `bom {flat?, csv?, path?}`, `export {format: step|stl|brep|csv, path?}`, `solve`,
`describe` / `summary` (text for Claude), `find {inst, kind, q}` (faces / edges of an instance by query), `tab`.

While an Assembly tab is showing, `GET /api/state` carries `bodies` (one per part: `id`, `inst` = its top-level
instance, `rev`, `color`, `visible`, `matrix`, `center`, `radius`) and `assembly`:
`{id, name, instances: [{id, name, kind: part|assembly, part, studio, source, fixed, visible, color, missing, message,
dof, motion, group, matrix, config?, config_name?, pattern?, flexible?, children?}], mates: [{…, kind: mate|relation|
group|pattern, status: ok|warn|error|suppressed, message, residual, value, unit, values: {z, rz…}, free, frames: {a, b},
copies?}], connectors: [{id, name, inst, flip, reorient, move, hidden, frame}], positions, explodes (steps with `mm`),
configs, dof, ok, redundant, solve_ms, iterations}`.  `/api/mesh/<body id>` serves the part's mesh in its own
coordinates; bodies of one part (and configuration) have the same `rev`, the server tessellates once and the viewport
downloads once per `rev`.

The stored poses are always a solution: every operation solves and writes `T` back; a snapshot solves again only
when something it depends on changed (the tab, a sub-assembly, or the geometry revision of a part) and then also
writes back.

## Solver (`anvil/assembly/solver.py`)

* **Unknowns**: per rigid body a translation of its centre and a rotation about its centre, re-linearised every step.
  A body is an instance, a group, a rigid sub-assembly with everything in it, a pattern seed with its copies, or (in
  a flexible sub-assembly) each of its children; its fixed children ride on the instance's own frame.  Fixed bodies,
  and bodies whose part is missing, are ground.
* **Equations**: per mate up to six, the components of the moving connector in the reference connector's frame
  (`MATE_ROWS`); orientation as the rotation vector when fully locked, otherwise swing of the Z axis + twist about it.
  Analytic Jacobians, assembled for all mates at once.
* **Angles count turns**: the twist of a mate that is free, driven or limited is followed continuously, so a value
  can be 540°, a limit ±720°, and a gear keeps its ratio turn after turn.  While such an angle takes part in an
  equation the steps stay below a radian per body.  The document stores the angle in turns once it passes half a turn.
* **Relations**: one linear equation between free values of mates (gear: `θ2 − (±ratio)·θ1 = c`; rack and pinion:
  `d − (±travel/2π)·θ = c`; screw: the same on one cylindrical mate; linear: `d2 − (±ratio)·d1 = c`), with the
  Jacobian rows of those values.  `c` is taken when the relation is made, so nothing jumps.
* **Tangent**: residuals and gradients per pair of surfaces (`_tangent`): centre or axis to plane = radius; axis
  parallel to the plane; centre to centre / centre to axis / axis to axis = sum (or difference, inside) of the radii.
  Two cylinders whose axes start parallel are held as parallel cylinders; others as skew lines.
* **Solve**: Levenberg-Marquardt with the minimum-norm step, from the stored poses: nothing moves that does not
  have to, and remaining freedom stays where it was.  When a mate is made, a first solve lets only the first-picked
  part move, and is kept if that satisfies its mates.
* **Conflicts**: contradictory mates end at the least-squares compromise; every mate, relation or tangent left with
  a residual above 1e-6 mm is marked, naming the others.
* **Limits**: any free value; a limited value joins the equations while it is outside its range.
* **Drag**: mates first.  A pivoted QR of `Jᵀ` gives the freedom the mates leave; the grabbed point is pulled to the
  cursor ray inside that freedom, translation preferred over rotation; then a short exact solve.  Only the bodies
  connected to the grabbed one (through mates or relations) are in the system.
* **Degrees of freedom**: rank of the Jacobian.  `dof` of the assembly; per instance `dof` = its *joint* freedom: what
  it adds when the bodies are counted from the ground outward, so every link of a chain of hinges shows 1 and the
  numbers add up to the assembly's; `motion` = the number of independent ways it can move at all (0: cannot be dragged).

Measured on this machine, 2026-12-05, with the relations, turn counting and joint freedom in
(`tests/test_assembly.py::test_twenty_parts_solve_and_drag_in_milliseconds`, 20 parts in a chain of 19 revolutes):
solve from a perturbed start 1.65 ms, one drag step 2.15 ms median (0.65 ms minimum); through `POST /api/assembly`
4.1 ms per drag step including HTTP (2.6 ms of it in the solver and the pose output), `GET /api/state` 4 ms.  The
machine was shared with other jobs (load 4 to 6); the same test read 2.2 to 5.5 ms and 2.9 to 8.6 ms in busier
moments.  61 instances of one screw: insert 13 ms, state 9 ms, one tessellation
(`test_many_instances_of_one_part_share_one_mesh`); 41 bodies in the browser: 2 mesh downloads.

## Known gaps (against Onshape)

* No standard content (a library of fasteners), no assembly configurations (instances choose a Part Studio
  configuration, the assembly itself has none), no in-context editing of a part from the assembly.
* Patterns are of instances only: no pattern of a pattern, no mate pattern; copies are positioned by their pattern
  and cannot carry mates of their own that move them.  Replicate is a one-time operation, not a feature that updates
  when holes are added.
* Flexible goes one level deep (a flexible sub-assembly's own sub-assemblies are rigid in it); its internal angles
  do not count turns.  Sub-assemblies from another document file are not supported (parts are).
* Tangent covers planes, cylinders and spheres (no cones, tori, splines, edges); width needs flat parallel faces.
  Gear-type relations are linear (no cam, no belt / path).
* Mate connectors are created on implicit points (faces, edges, vertices, the origin), not between two entities or on
  sketch geometry; the Part Studio's own mate connectors and construction planes are not available in the assembly.
* Offsets: X, Y, Z and rotation about Z in the mate dialog (rotations about X and Y only through the operation).
* Interference is exact but only on demand or while dragging (pairs with a moving part, a dozen at a time); there
  is no contact that stops parts.
* Animate drives one mate (its main value); nothing is recorded to video.  Named positions store poses, not mate
  values to interpolate between.  Exploded views are display only: no explode lines, not used by drawings.
* The bill of materials has fixed columns (item, name, configuration, quantity, material, mass) and no custom
  properties; mass uses the material chosen in the Part Studio (no per-instance override).
* The feature search palette lists the assembly commands; the measure dialog with history is not there (the bottom
  bar readout is).
