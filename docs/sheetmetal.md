# Sheet metal

Sheet-metal parts are designed folded, in a Part Studio, and unfold exactly into a flat pattern that can be exported
as a DXF for laser cutting.  The features are in `anvil/features/sheetmetal.py`; the record a part carries, the bend
maths, the unfolding and the DXF writer are in `anvil/sheetmetal/`.  Tests: `tests/test_sheetmetal.py`.

## Workflow

1. **Sheet metal model** starts a part: a flat wall from a sketch outline, walls with bends from open sketch lines
   (*Extrude*), or an existing thin part (*Convert*).  It sets thickness, default bend radius, the bend rule
   (K-factor, bend allowance or bend deduction), minimal gap and the reliefs.
2. **Flange**, **Hem**, **Tab**, **Bend**, **Corner relief** and **Rip** build it up.  Any other feature works on the
   part too: a hole from Extrude (Remove) or Hole, a Fillet or Chamfer on the corners of a wall, a feature Pattern or
   Mirror of a flange.  They all show up in the flat pattern, because the flat is unfolded from the solid itself.
3. **Flat pattern** puts the unfolded blank beside the part as a second body, with its bend lines.  Keep it last in
   the feature list: it shows the part as it is at that point.
4. **DXF**: right-click any face of the part (or of the flat) → *Export face as DXF*.  For a sheet-metal part this
   writes the flat pattern, not the face: outline and cut-outs on layer `CUT`, bend centre lines on `BEND_UP` /
   `BEND_DOWN`, 1:1 in the document unit.  It always unfolds the part as it is now, whether or not there is a Flat
   pattern feature.  **STEP** of the flat: export the flat-pattern body like any other part.

The features are in the toolbar under **More** until a *Sheet metal* menu is added; `S` (search) finds them by name.

## Features

| type id | name | what it does | main parameters |
|---|---|---|---|
| `sheet_metal` | Sheet metal model | starts a sheet-metal part | `mode` flat / extrude / convert; `profile` (flat), `curves` + `depth` + `depth_dir` (extrude), `face` + `bend_edges` + `measure` (convert); `thickness`, `flip`; `radius`; `rule` k / allowance / deduction with `k`, `ba`, `bd`; `gap`; `corner` rect / round / none; `relief` rect / obround / tear; `relief_w`, `relief_d` (in thicknesses) |
| `sm_flange` | Flange | a wall bent up from straight edges (or side faces) of a wall | `edges`; `end` blind / up_to (`up_to` plane, flat face or point, `up_to_offset`); `length`, `length_from` outer / inner / tangent; `angle` (1 to 180°); `flip`; `position` material_inside / material_outside / bend_outside; `extent` full / offsets (`off0`, `off1`) / width (`width`, centred); `miter`; `own_radius` + `radius`; `own_k` + `k` |
| `sm_hem` | Hem | folds an edge back on itself | `edges`; `kind` open (`gap`) / closed / rolled (`radius`, `angle` up to 270°); `length`; `flip`; `position`; `extent` … |
| `sm_tab` | Tab | adds a sketch region to the wall it is drawn on (or with *Remove* cuts it out, square through the sheet) | `op` add / remove; `profile`; `wall` (optional) |
| `sm_bend` | Bend | folds a wall along a sketch line that crosses it | `line`; `angle`; `flip`; `flip_side`; `line_at` centre / start / end; `own_radius`, `own_k` |
| `sm_corner` | Corner relief | cuts a round or square relief through the sheet at a corner point | `at` (vertices); `kind` round / rect; `size` |
| `sm_rip` | Rip | slits a wall along sketch lines, the minimal gap wide | `lines`; `own_gap` + `gap` |
| `sm_flat` | Flat pattern | the unfolded blank as a body beside the part, plus a curve body of bend lines; bend table in the feature's info | `parts` (blank = all sheet-metal parts); `side` right / left / back / front / place; `gap`; `lines` |

Notes on behaviour:

* **Sheet metal model, Flat wall**: the flat pattern is in the coordinates of that sketch (a hole at 10, 12 in the
  sketch is at 10, 12 in the DXF).  **Extrude**: corners between lines become bends of the model radius (lines that
  already meet tangentially through a sketch arc keep that arc as the bend); the sketch curve is one face of the sheet,
  `flip` puts the sheet on its other side.  A closed profile is refused: leave a gap where the seam goes.
  **Convert**: pick a flat face of a thin solid; the thickness is measured behind it.  Walls joined by cylindrical
  bends (inside and outside radius one thickness apart) are recognised, so a part filleted into shape with ordinary
  features, an imported STEP sheet-metal part, or a mirrored copy of a sheet-metal part converts.  Sharp corners
  between walls become bends when their edges are picked as `bend_edges` (inside or outside edge: it is rounded
  with the bend radius, its partner on the other skin with radius + thickness).  A shelled box converts into a tray
  that way once its four corners are cut open (an Extrude Remove of a square of side 2 (t + r) or more on each
  corner), with the four floor edges as bend edges.  Running Convert on a part that is already sheet metal changes
  its thickness / rule record.
* **Flange**: pick the edge on the side the flange should rise from (top edge → up); *Opposite direction* turns it
  the other way.  Picking the thin side face works as well.  `length_from`: *Outside corner* is the overall height,
  measured from where the outside faces would meet (for bends past 90° the setback is taken as `r + t`).  The arrow
  in the view drags the length.  Flanges on edges that share a corner **in one Flange feature** are mitred: each is
  trimmed to the bisector of the corner, half the minimal gap away, both folded (so they do not run into each other)
  and flat (so two flanges of an inside corner do not need the same piece of sheet); the model's corner relief is cut
  where their bends meet.  A flange narrower than its edge and set inside it gets the model's bend relief each side.
  Flanges made in separate features are not mitred against each other; if one runs into the part the feature warns.
* **Bend**: the line must cross the wall from edge to edge.  The side holding the base wall stays still (or the
  other, with `flip_side`); everything attached to the far side turns with it.  The flat pattern does not change:
  the bend takes its allowance out of the wall around the line.
* **Tab** *Remove* / a plain Extrude *Remove* / Hole: equivalent as far as the flat pattern is concerned.

## The record on the part

`body.tags["sheetmetal"]` (plain JSON, it reaches the UI in `state.bodies[i].tags`):

```
{"t": 2.0, "r": 3.0, "rule": "k", "k": 0.45, "ba": 4.0, "bd": 3.0, "gap": 0.1,
 "corner": "rect", "relief": "rect", "relief_w": 1.5, "relief_d": 0.5,
 "seed": {"name": "f2/start", "p": [x, y, z], "n": [nx, ny, nz], "o": [..], "x": [..]},     # the base wall's skin face
 "by": "f2", "bends": [{"id": "f3/b0", "o": [..], "d": [..], "k": 0.3}]}                     # per-bend K overrides, by axis
```

The flat-pattern body has `tags = {"sm_flat": <part id>, "no_merge": true}` (solid features leave it alone), the bend
line body `{"sm_bend_lines": <part id>, "no_merge": true}` (`kind: "curve"`).

The outlines of the walls are deliberately *not* stored: the folded solid is the only source of truth for them.  That
is what makes every later feature appear in the flat pattern without knowing about sheet metal.

## Unfolding (`anvil/sheetmetal/unfold.py`)

`unfold_body(body) → Flat`.  The solid is walked along one skin, starting at the seed face.  From a flat face the walk
crosses a straight edge into a cylinder face when that cylinder is a bend: axis parallel to the edge, the wall tangent
to it there, and a concentric cylinder one thickness away (the other skin).  The far wall gets the transform

    M_next = M_wall · translate(θ · ρ · e) · rotate(axis, −θ)          ρ = r + K·t  (the neutral radius)

Wall faces are transformed as they are (exact lines, arcs and circles, with every hole and corner break); a bend face
is unrolled through its cylindrical coordinates `(distance along the axis, angle · ρ)`, so a slot cut across a bend
comes out right too (curved cuts across a bend become polylines).  The pieces are united in the plane.

`Flat` has `faces` (planar faces at z = 0), `frame` (the base wall's plane: where flat coordinates sit in the model),
`bbox`, `area`, `overlap` (area lost in the union: > 0 means the blank overlaps itself), `walls`, `bends`, and
`loops()`, `table()`, `solid()`, `to_json()`.

**Bend table** (in `results[<flat feature>].info["bend_table"]`, and with centre lines in `info["flat"][<part id>]["bends"]`):

```
{"id": "B1", "order": 1, "angle": 90.0, "radius": 3.0, "direction": "up" | "down", "k_factor": 0.45,
 "allowance": 6.126106, "deduction": 3.873894, "length": 40.0,
 "axis": {"origin": [..], "dir": [..]},            # the bend axis on the folded part
 "lines": [[[x0, y0], [x1, y1]], ...]}              # centre line(s) in the flat; broken where the bend is cut
```
"up" means the bend folds towards +Z of the flat (towards the viewer of the DXF).  `info["flat"][<part id>]` also has
`size`, `area`, `bbox`, `loops` (closed polylines, `outer` true / false), `walls`, `overlap`, `frame`, `placement`
(4×4, flat coordinates → model), `flat_body`, `lines_body`.

Bend maths (`anvil/sheetmetal/bend.py`): `BA = θ (r + K t)`; allowance and deduction rules are converted to a neutral
radius per bend (`BA = 2·OSSB − BD`, `OSSB = (r + t)·tan(θ/2)`, or `r + t` past 90°).

## Export (`anvil/sheetmetal/export.py`)

`write_dxf(flat, path, units)`; `POST /api/export {format: "dxf", ref, path?}` with a face, edge or body reference on
a sheet-metal part or on its flat-pattern body writes the flat pattern (one branch in `Session.export_dxf`).  Default
file: `exports/<document> - <part> flat.dxf`.  Circles stay circles, arcs arcs.

## Checked

`tests/test_sheetmetal.py` (87 tests): flat length of one bend = leg + leg + allowance to 1e-6 for K 0.3 / 0.45 / 0.5,
radii 1 / 4, angles 30 to 135°, and for the allowance and deduction rules; the three flange positions and three length
references; L bracket, U channel (Extrude mode, both sides), a tray with four mitred flanges (analytic flat area,
volume = thickness × flat area for K = 0.5, the exact bend stretch for K = 0.4) in 27 combinations of position, corner
relief and angle; hexagonal and L-shaped trays (inside corner) with no overlap in the flat; holes through a flange and
the base land where they should, as circles; a slot across a bend; filleted wall corners; feature mirror + pattern of
a flange; thickness and flange-length edits with a flange on a flange; the flat-pattern body and bend table; DXF read
back (extents, loops, bend lines by layer, inches); the server export path; hems; tab / cut; bend along a line in all
six direction / line-position combinations; corner relief, rip; convert (a filleted thin part, an imported STEP,
a mirrored copy, sharp edges turned into bends, a shelled box); a Hole on a flange; a part moved by Transform; the
warnings (a flange running into the part, a flat that does not account for the whole part); error messages.

Driven once through the real UI (headless Chrome, mouse events): Flange from the More menu, an edge picked in the
view, the length arrow dragged from 20 to 30 mm, accepted (volume checked), Flat pattern added, and *Export face as
DXF* from the context menu of the folded part (file read back: outline, one bend line on `BEND_UP`, extent = the
developed length).

## Limits

* Bends are cylindrical, walls are flat: no rolled (conical / lofted) walls, no flanges on curved edges.
* Mitre is automatic only between flanges of the same Flange feature.  There is no *Joint* feature to turn a bend
  into a rip or back, and no closed-corner styles other than the mitre with the minimal gap.
* Convert has no rip option (corners of a closed box must be cut open with an ordinary cut first) and there is no
  thicken-faces mode (start from a surface).
* A relief cut straight through the end of a bend (Corner relief on a corner where bends meet) is unrolled from one
  skin: the flat there is right to a fraction of the thickness, not exact.
* The flat pattern is a feature, not a live view: it must be last in the list to show everything, and there is no
  flat-pattern panel or sheet-metal table in the UI yet (the data for one is in the feature's info).
* Body-level Mirror / Pattern (new parts) give ordinary solids: run Convert on the copy.  Per-bend K overrides are
  found by bend axis, so they are lost on a part that is moved by Transform or by a later Bend.
* Countersinks and blind pockets: the flat shows what reaches the base wall's side of the sheet.
