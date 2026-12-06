# Drawings

A Drawing tab holds sheets with projected views of parts and assemblies, dimensions and annotations, a border with a
title block, and writes PDF / DXF / SVG.  Views follow the model: edit the part and the views, the dimension values,
the hole callouts and the parts list change with it.

Code: `anvil/drawing/` (`project.py` hidden-line projection, `model.py` data model + view frames + cached view
geometry + sections + details, `annot.py` anchors + dimensions + notes + centre marks, `holes.py` hole recognition,
`tables.py` parts list / balloons / hole table, `sheet.py` border + title block, `render.py` the sheet as one display
list, `export.py` PDF / SVG / DXF, `prims.py` the display list, `__init__.py` the hooks the server calls),
UI `web/js/drawing.js` + `web/css/drawing.css` + `web/js/icons_drawing.js`, tests `tests/test_drawing.py`.

## Using it

| | |
|---|---|
| **Insert view** (`I`) | Lists the Part Studios (click the header for the whole studio, or parts for just those; a configuration picker appears when the studio has several) and the Assemblies; pick an orientation (front, top, right, back, bottom, left, isometric, dimetric, trimetric), a scale (default: the sheet scale; the first view of a big part picks a sheet scale that fits) and click on the sheet.  The Projected tool then starts from the new view, as in Onshape. |
| **Projected** (`P`) | Click the parent (or have it selected), move away from it and click: above / below / left / right.  Third angle by default (the view on the right shows the part from the right); first angle is a drawing setting.  A projected view keeps its parent's scale and stays aligned: it only slides along its projection direction, and moves with its parent. |
| **Section** (`X`) | Click two points of the cutting line across a view (it snaps to points; nearly horizontal / vertical lines are made exactly so, Shift frees it), then click on the side where the section goes.  The part is cut by the plane through the line, the cut faces are hatched (each part of an assembly its own direction), the parent gets the cutting line with arrows along the direction of sight and letters.  *Flip the direction* in the view menu. |
| **Detail** (`Shift+D`) | Click the centre, click again for the radius, click where the enlarged copy goes (twice the parent's scale unless set). |
| **Dimension** (`D`) | One tool: an edge → its length; a circle → diameter (an arc → radius); two points → linear (horizontal, vertical or aligned, from where you put the text); a point and an edge, or two parallel edges → distance; two edges at an angle → angle.  Then click where it goes.  The cursor snaps to end points (square), midpoints (triangle) and centres (circle) and highlights edges.  The value is the model's, whatever the view scale. |
| **Hole callout** (`H`) | Click the circle of a hole: `4x Ø4.5 THRU`, `Ø6 x 8 DEEP`, `Ø5.5 THRU` + `CBORE Ø10 x 5 DEEP`, `CSK Ø10 x 90°`; equal parallel holes of the part are counted. |
| **Note** (`N`), **Centre mark** (`Shift+C`), **Centreline** (`Shift+L`) | A note starts on a point (leader) or on empty paper (plain text).  Centre marks go on circles; a centreline on a hole seen from the side (its axis is offered) or between two edges.  *Centre marks and centrelines* in a view's menu adds them all. |
| **Tables** | Parts list (item, name, quantity, material) of a view with balloons; a hole table (tag, X, Y from the view origin, size) with tags at the holes; single balloons (`B`). |
| **Edit** | Drag views, dimensions, notes, balloons and tables.  Double-click a dimension: text override (`<>` = the value), decimals, direction, tolerance (± / deviation / limits); a note: its text; a view: label, orientation, scale, letter, configuration, hidden lines, tangent edges; the title block: its fields.  Right-click anything for its menu.  `Delete` removes the selection (a view takes its projections and its annotations with it).  Undo / redo as everywhere. |
| **Sheet** | Sizes A4 … A0 and ANSI A … E, landscape / portrait, custom; sheet scale; border with zones and centring marks; a title block filled from the document (title, material and mass of the parts shown, scale, units, date, configuration, sheet n / N) where every field can be typed over; projection symbol.  Several sheets per drawing (left panel). |
| **Export** | PDF (all sheets, vector, real line weights, 1 mm = 1 mm), DXF (this sheet; geometry at true size, i.e. divided by the sheet scale; layers VISIBLE / HIDDEN / TANGENT / CENTER / DIMENSIONS / HATCH / SECTION / TEXT / BORDER), SVG, and Print (the browser's print dialog with the page size set).  Files go to `<documents>/exports/`. |
| **View** | Middle-drag or right-drag pans, the wheel zooms to the cursor, `F` fits the sheet. |

Shortcuts live in one table, `DRAWING_SHORTCUTS` in `web/js/drawing.js` (context `drawing` in the Shortcuts dialog).

A view whose source is gone (Part Studio or assembly deleted, parts removed) stays on the sheet as a red crossed box
that says what is missing; it comes back when the source does (undo).  A dimension whose geometry is gone turns red
and is marked in the list.

## Data model

Everything is in the Drawing tab's own dict (`doc.tabs[...]`), so it is saved, versioned and undone with the document:

```
sheets:     [{"id": "s1", "name": "Sheet 1", "size": "A3" | … | "custom", "orientation": "landscape" | "portrait",
              "w", "h" (custom, mm), "scale": "1:1", "views": [view], "items": [annotation]}]
sheet:      id of the sheet that is showing          projection: "third" | "first"
props:      {field: text}  title block fields typed by the user        style: {"precision", "text_h", "arrow"}

view = {"id", "kind": "base", "source": {"type": "studio", "tab", "bodies"?: [ids], "config"?: id, "doc"?: path}
                                       | {"type": "assembly", "tab"},
        "orient": "front" | …, "pos": [x, y], "scale"?: "1:2", "hidden"?, "tangent"?, "label"?, "show_label"?}
     | {"kind": "projected", "parent", "dir": [dx, dy], "offset": mm}
     | {"kind": "section", "parent", "line": {"a": [u, v], "b": [u, v]}, "side": ±1, "offset": mm, "letter"}
     | {"kind": "detail", "parent", "circle": {"c": [u, v], "r"}, "pos": [x, y], "scale"?, "letter"}
```

**Coordinates.**  The sheet is in millimetres, origin bottom left, y up.  A view has a frame (x, y, z): model vectors
for sheet-right, sheet-up and toward the viewer.  View coordinates are `(p·x, p·y)` in model millimetres, so the model
origin is the origin of every view and a model point lands at `pos + scale * (u, v)`.  A projected or section view has
no position of its own (`parent pos + offset * dir`), which is what keeps it aligned; its frame is the parent's frame
folded a quarter turn toward `dir` (`model.fold_frame`; first angle folds the other way).  Annotation positions are in
the coordinates of their view, so annotations travel with the view.

**Anchors.**  A dimension attaches to model geometry, not to a place on the paper:
`{"view", "key": body or instance id, "ref": persistent reference (anvil/engine.py), "at": "vertex" | "mid" | "start" |
"end" | "center" | "line" | "circle" | "axis" | "cut", "uv": last seen}`.  The reference is resolved against the
current part every time, projected through the view frame (and the instance pose in an assembly); `cut` is where an
edge crosses the cutting plane of a section view, so dimensions on cut faces follow too.  `{"p": [u, v]}` /
`{"seg": […]}` are fixed places in a view (used only when a section point lies on no model edge).  Requests give
*picks* instead: `{"key", "kind": "vertex" | "edge" | "face", "index", "at"}` (indices as in the snap geometry), or
`{"near": [u, v], "at": "vertex" | "mid" | "center" | "line" | "circle" | "axis"}` = the nearest such thing of the view
(handy for scripts and Claude).

Annotations (`sheet.items`): `{"type": "dim", "kind": "linear" | "pline" | "diameter" | "radius" | "angle", "mode":
"h" | "v" | "a", "a", "b", "pos", "precision"?, "tol"?: {"type": "sym" | "dev" | "lim", "plus", "minus"}, "text"?,
"prefix"?, "suffix"?}`, `callout {a, pos, text?}`, `note {text, pos, a?, view?}`, `cmark {a}`, `cline {a, b?}`,
`bom {view, pos}`, `balloon {view, key, pos, bom?}`, `holetable {view, pos}`.

## Server interface

Document operations (`POST /api/op {op, args}`; one undo step each; `"live": true` skips the undo step; `"tab"`
addresses a drawing that is not showing):

| op | args |
|---|---|
| `dwg_add_view` | base: `source` or `studio` / `bodies` / `config` / `assembly`, `orient`, `at: [x, y]` (where the middle goes) or `pos`, `scale`?, `hidden`?, `tangent`?, `sheet`?; `kind: "projected"`: `parent`, `dir` or `at`, `offset`?; `kind: "section"`: `parent`, `line {a, b}` or `axis: "h" | "v"` + `through: [u, v]`, `at` or `side`, `letter`?; `kind: "detail"`: `parent`, `circle {c, r}`, `at` or `pos`, `scale`? → `id` |
| `dwg_update_view` | `id`; `delta: [dx, dy]` (drag), `pos`, `offset`, `scale` (`""` = inherit), `orient`, `source`, `config`, `hidden`, `tangent`, `label`, `show_label`, `letter`, `line`, `flip`, `side`, `circle` |
| `dwg_add_item` | `item: {type, view, picks | a / b, at (sheet) | pos (view), kind?, mode?, text?, precision?, tol?}` → `id`, `value`, `text` (a parts list also returns `balloons`) |
| `dwg_update_item` | `id`; `at` / `pos`, `text`, `precision`, `tol`, `mode`, `kind` (diameter ↔ radius), `prefix`, `suffix` |
| `dwg_delete` | `ids`: views (with their children and annotations) and annotations |
| `dwg_auto_centers` | `view` → `ids` of the centre marks and centrelines added |
| `dwg_add_sheet` / `dwg_update_sheet` / `dwg_delete_sheet` / `dwg_move_sheet` / `dwg_set_sheet` | `id`, `name`, `size`, `orientation`, `w`, `h`, `scale`, `index` |
| `dwg_set_props` | `props: {field: text}` (empty = filled in again); fields: `title number revision material mass scale units date drawn_by checked_by config tolerance company` |
| `dwg_set_options` | `projection: "third" | "first"`, `style: {precision, text_h, arrow}` |

`POST /api/drawing {action, tab?, …}` is for what does not change the document (`drawing.live`): `geometry {view}` →
`{rev, curves: {visible, hidden?, tangent?}, hatch, snap: {pts, lines, circles, axes}, clip}` in view coordinates;
`preview {item}` / `preview {id, at}` → the primitives an annotation would have (placing, dragging); `sources`;
`export {format: pdf | svg | dxf, sheet?, path?, scale?: "model" | "paper" | number, frame?, download?}` → `{path}` (or
the file); `svg {sheet?}`; `holes {view}`.

While a Drawing tab shows, `GET /api/state` carries `drawing`: `{id, sheet, sheets: [{id, name, size, orientation, w, h,
scale, views: [{id, name, kind}]}], w, h, scale, frame: [prims], title_rect, views: [{id, kind, name, parent, pos,
scale, scale_text, bbox (view coords), box (sheet), rev, status: ok | warn | missing, message, hidden, tangent, deco:
[prims], marks: [prims], …}], items: [{…annotation, prims, value, shown, status: ok | lost | error, message, grip,
label}], props: {field: {value, auto, set}}, projection, style, layers, …}`.  `prims` are display-list primitives in
sheet millimetres (`prims.py`): line, circle, arc, ellipse, poly, fill, text, each with a layer that fixes line weight
and dash pattern.  The curves of a view are not in the state: the UI fetches them once per `rev`.

## How it works

* **Projection** (`project.py`): `HLRBRep_Algo` on the exact shapes with an orthographic projector, read back as
  sharp + outline edges (visible / hidden) and smooth edges (tangent); seams are dropped.  Each projected edge becomes
  a line, circle, arc, ellipse or (anything else) a fine polyline.  Then line precedence: pieces lying under a stronger
  piece are removed (a hidden edge under a visible one, the far edges of a prism) and pieces that touch end to end on
  the same line or circle are merged.  `HLRBRep_PolyAlgo` is the fallback when the exact algorithm fails.
* **Cache**: the geometry of a view is cached on the geometry revision of every body it shows (`session.body_mesh_key`),
  their poses, the frame and the cut / clip.  A state snapshot of an unchanged drawing costs about 25 ms for three
  views of a 150-hole plate; the first projection of that plate takes 0.1 to 0.25 s per view.
* **Sections**: the shape is cut with a half space (`BRepAlgoAPI_Cut`), the planar faces on the cutting plane are the
  hatch regions (their exact area is kept; hatch lines are generated per view scale, 2.4 mm apart on paper).
* **Holes** (`holes.py`): cylindrical faces whose normal points at their axis, grouped per axis; an end is open when
  points just beyond it near the rim are not in material (so a counterbore floor closes the large bore but not the
  through hole).
* **Output**: `render.sheet_prims` puts the whole sheet into one display list; the PDF writer (`export.to_pdf`, no
  dependency: one Flate content stream per page in millimetres, Helvetica with its real widths for alignment), the
  SVG writer and the DXF writer (`ezdxf`) all read that list, so the three agree with the screen.

## Checked

`tests/test_drawing.py` (22 tests): counts and extents of the projections of a block with a hole (top 4 lines + 1
circle and nothing hidden, front 4 visible + 2 hidden, isometric 9 visible box edges); tangent edges and merging;
frames of third / first angle; alignment and dragging of projected views; dimensions equal to the model (60, 20, Ø10,
40) and following an edit (85, Ø12.5, 52.5), also at 1:2; precision / tolerance / override / inch formatting; angles;
`4x Ø4.5 THRU`, `Ø6 x 8 DEEP`, counterbore and countersink callouts; section hatch area = 60 x 20 - 10 x 20 = 1000 mm² (and 880 after
the hole grows), hatch line length x spacing within 3 %; detail clipping; sheets and title block (mass from the
material); PDF page size and line weights, an edge 30 mm long at 1:2 in the PDF and 60 mm in the DXF; parts list
quantities following the assembly; a view of one configuration; save / open / duplicate.

## Not here (yet)

Versus Onshape drawings: broken-out, aligned / offset (stepped) and partial sections, break views, crop views,
auxiliary views from an edge, alternate position views; ordinate, baseline and chain dimensions, chamfer dimensions,
dual units; geometric tolerances, datums, surface finish and weld symbols; associative DXF `DIMENSION` entities (the
DXF has lines + text on a DIMENSIONS layer) and DWG; sketching on the sheet; drawing templates and custom title blocks
/ logos; revision tables; exploded views of assemblies and per-part visibility in a view; thread callouts (tapped
holes read as plain holes) and the ⌴ ⌵ ↧ symbols (callouts are written in words); breaking a projected view's
alignment; text styles per annotation; Claude / MCP tools for drawings (the `dwg_*` operations and `near` picks work
from scripts).
