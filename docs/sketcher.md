# The sketch editor

`web/js/sketcher.js` (+ `web/css/sketcher.css`) is the 2D editor for sketch features.  The solver it talks to is
`anvil/sketch/solver.py`; the sketch format (entities + constraints) is described at the top of that file.

## Using it

Start a sketch with **Sketch** (`Shift+S`) and pick a plane or flat face, or right-click a face → *Sketch on this face*.
Edit one by double-clicking it.  The view turns square-on to the plane and the toolbar swaps to the sketch tools.
The small panel (top left) holds the name, **✓ Finish** (also `Enter` when no tool is in the middle of something),
**✗ Cancel** (throws the changes away; a brand-new sketch disappears) and the status: degrees of freedom left,
*Fully defined*, or what conflicts.  Below that it shows, as they apply: the options of the tool, the properties of a
selected text / conic / picture, **what conflicts** when the sketch is over-defined, and **every constraint on the
selection** (see *The panel lists*).

Mouse: left-click selects (Shift / Ctrl adds), click empty space clears, drag a point or curve to move it (the solver keeps
every constraint while you drag), drag on empty space to box-select (left → right: only what is fully inside;
right → left: everything the box touches).  **Double-click a line or arc** selects the whole chain it belongs to.
The three chips under the status (**Points / Curves / Dimensions**) choose what a box selection and `Ctrl+A` pick up.
**Arrow keys** move the selection by one step (1 mm; 1/16 in in inch documents), `Shift` + arrow by ten; the
constraints are kept as in a drag.  Right-drag orbits, middle-drag pans, the wheel zooms, right-click gives a menu.

### Drawing tools

Shortcuts are the defaults; every one of them is in `SKETCH_SHORTCUTS` (sketcher.js) and can be changed in the Shortcuts dialog.

| Tool | Key | How |
|---|---|---|
| Line | `L` | Click points; the chain continues from the last point. Double-click or `Esc` ends it; clicking the first point closes it. Type a length, `Tab`, an angle. |
| Tangent line between two circles | – | Click two circles or arcs: the line that touches both, on the sides you click (outer or crossing tangent). |
| Corner rectangle | `G` or `R` | Two opposite corners (click-click or press-drag-release). Type width, `Tab`, height (or `40,20`). |
| Centre rectangle | `Shift+R` | Centre, then a corner. Adds a construction diagonal whose midpoint is the centre. |
| Aligned rectangle | – | The two ends of one side, then how wide it is (three perpendicular constraints). Type the length, then the width. |
| Circle | `C` | Centre, then a point on the circle. Type a number for the diameter. |
| 3-point circle | – | Three points it passes through (points you snapped to stay on it). |
| Ellipse | `Shift+E` | Centre, the end of one axis, then a point on the ellipse. Type the two radii. It has three points (centre and the two axis ends): dimension it with point-to-point distances. |
| 3-point arc | `A` | The two ends, then a point on the arc. Type a number for the radius. |
| Centre-point arc | `Shift+A` | Centre, start, end (the direction you sweep the mouse decides which way round). Type the radius, then the angle. |
| Tangent arc | `Shift+T` | Click the end point of a line or arc, then where the arc ends; keeps chaining. |
| Conic | – | The two ends, then the control point (where the two end tangents meet). Rho (0–1, 0.5 = a parabola) is typed while placing the control point, edited in the panel, or changed by dragging the curve. |
| Inscribed / circumscribed polygon | `Shift+G` / – | Centre, then a corner (inscribed: corners on the construction circle) or the middle of a side (circumscribed: sides tangent to it). Sides: the field in the panel, or type a number. |
| Slot | `Shift+U` | The two arc centres, then the width. Type the centre distance, then the width. |
| Arc slot | – | Centre of the bend, start and end of the centre line, then the width. |
| Spline | `Shift+B` | Click the points it passes through; double-click or `Enter` ends it. Right-click one of its points → *Add a tangent handle*: a handle point joined by a dashed line; the curve leaves the point towards it, and the further away the handle, the stronger. The handle line is an ordinary construction line: make it horizontal, dimension its angle or length, make it parallel to something. |
| Bezier | – | Click the control points (the curve starts on the first and ends on the last, degree = points − 1); double-click or `Enter` ends it. The dashed control polygon is what you drag. |
| Point | `Shift+P` | Click. |
| Text | – | Click where it starts, then where the baseline runs to. The words, font, height (an expression, `#h` works), bold and italic are in the panel while the text is selected (double-click a text to get there). The letters are closed outlines made by the kernel: regions, so Extrude / Cut can use them. |
| Insert DXF | – | Choose a `.dxf` file: lines, circles, arcs, ellipses (whole or partial), polylines with bulges, splines and points come in where the drawing has them (millimetres, using the drawing's units), blocks are expanded; end points that coincide are shared, so outlines close. Nothing is constrained; it arrives selected. |
| Insert image | – | Choose a picture to trace over (kept inside the sketch, scaled down to 1400 px). It hangs on two points, its lower corners: drag them, and **dimension the distance between them to scale it**. Opacity is in the panel. Never part of a region; shown in the model view too while the sketch is visible. |
| Construction | `Q` | Toggles the selected curves; with nothing selected it switches construction mode for new geometry. |

**Typing while drawing.**  As soon as a tool has a size to give, type it: a box opens at the cursor with the first value
(*Length*, *Width*, *Diameter*, *Radius* ...), `Tab` goes to the next one (*Angle*, *Height* ...), `Enter` applies.
The preview follows what is typed, and every typed value becomes a dimension (an angle of 0 / 90 becomes a horizontal /
vertical constraint; other angles are measured from the sketch's X axis).  Values are expressions like everywhere else.

### Editing tools

| Tool | Key | How |
|---|---|---|
| Sketch fillet | `Shift+F` | Click a corner where two curves meet end to end, or select the two curves first; the radius box opens straight away (Enter applies). Works between lines, arcs, elliptical arcs, conics, Beziers and splines (a spline gets a tangent handle where the arc joins it; a conic / Bezier is cut exactly and keeps its degree). A length dimension on a filleted line keeps measuring to the sharp corner, which stays as a point. |
| Sketch chamfer | `Shift+C` | Click a corner; type the distance. Between lines, arcs and elliptical arcs the sharp corner stays as a point and carries the two chamfer distances (the box sets both; edit one later for an uneven chamfer). With a conic, Bezier or spline the corner is cut the same way but the cut is not dimensioned (those curves cannot carry the corner point). |
| Trim | `M` | Hover shows the piece in red; click removes it up to the nearest crossings. A circle becomes an arc, an ellipse an elliptical arc, a middle piece splits the curve in two; conics and Beziers are cut exactly. Splines cut other curves but cannot be trimmed themselves (Split them). |
| Extend | `X` | Click a line, arc or elliptical arc near an end: that end grows to the next curve in its way and is tied to it. |
| Split | – | Click a curve where it should be cut in two (a crossing with another curve is snapped to and tied). A circle or ellipse is cut there and at the opposite point. Lines stay in line, conics / Beziers are split exactly; a spline becomes two splines through the same points (its shape can shift slightly). Also *Split here* in the right-click menu. |
| Offset | `O` | Click a curve (or select a chain first), move to the side you want, click. Type a number for an exact distance. One distance dimension drives the whole offset: the other pieces are tied to it (offset glyph). An **ellipse** is offset as the ellipse with both semi-axes changed by the distance (exact on the axes; in between the gap differs a little, because the true parallel curve of an ellipse is not an ellipse). |
| Mirror | `Shift+J` | Select what to mirror, choose Mirror, click the mirror line. Copies stay symmetric. (Text and pictures are not mirrored.) |
| Linear pattern | `Shift+N` | Select what to repeat, choose the tool, set instances / spacing / direction in the panel or click where the first copy goes; `Enter` applies. The copies stay tied to the seed; a construction line from the seed to the first copy carries the one spacing dimension, a small `3 ×` label the count. |
| Circular pattern | `Shift+K` | Select what to repeat, choose the tool, click the centre point (default: the origin), set the instances and total angle; `Enter` applies. Copies stay tied to the seed and the centre; an angle dimension (`6 × 60°`) shows the count and the angle between instances. |
| Edit a pattern | – | **Double-click a pattern's label or one of its glyphs**: the panel shows *Instances* (and for a circular pattern the angle between instances); `Enter` applies. Copies are added or removed; a pattern that went round the full circle keeps doing so when the count changes. |
| Transform | `Shift+W` | Select, choose the tool, type move X / Y, rotation, scale (click a point for the pivot); `Enter` applies. Constraints the new position breaks are removed (it says how many); *Keep the original* transforms a copy. |
| Copy / cut / paste | `Ctrl+C` / `Ctrl+X` / `Ctrl+V` | The selection with the constraints inside it; pasted at the cursor and left selected (drag it into place). Works between sketches of one session. |
| Use / project | `U` | Click model edges or corners, a **face** (all of its edges; a cylinder seen from the side gives its two silhouette lines), or points / curves of **another sketch**: they come in as fixed reference geometry that follows the model. A circle seen at an angle comes in as an ellipse, a circular **arc** seen at an angle as an elliptical arc. The panel lists the other sketches: **All of Sketch n** projects a whole sketch in one go. |
| Dimension | `D` | Click one or two things, then click where the label goes (see below). |
| Delete | `Delete` / `Backspace` | Selected curves, points, constraint glyphs or dimensions. |
| Undo / redo | `Ctrl+Z` / `Ctrl+Shift+Z` (`Ctrl+Y`) | Inside the sketch only; the document's own undo takes the whole sketch edit as one step after Finish. |

Dragging: a point or curve moves with everything its constraints pull along; with several things selected, dragging one of
them moves the whole selection.  Dragging an **arc** by its curve changes its radius (the ends stay where they are),
dragging a **conic** by its curve changes its rho, dragging the rim of a circle its radius.

### Constraints

Select first and press the key (or the button), or press the key and then pick.

| Constraint | Key | Picks |
|---|---|---|
| Coincident | `I` | two points · a point and a curve (line, circle, arc, ellipse, elliptical arc) · two lines (collinear) · two circles |
| Horizontal / Vertical | `H` / `V` | a line (or several) · two points |
| Parallel | `B` | two or more lines |
| Perpendicular | `Shift+L` | two lines |
| Tangent | `T` | a line and a circle / arc / ellipse · two circles / arcs · any two curves that meet at an end point (elliptical arcs, conics, Beziers; a spline gets a tangent handle there) |
| Equal | `E` | lines (length) · circles / arcs (radius) · ellipses / elliptical arcs (both semi-axes) |
| Midpoint | `Shift+M` | a point and a line / arc |
| Concentric | `Shift+O` | two circles / arcs / ellipses (or one and a point) |
| Symmetric | `Shift+Y` | two points and the line between them · two lines, circles, arcs or ellipses and the mirror line (the points that mirror onto each other are tied as one grouped relation) |
| Normal | – | a line and a circle / arc (the line runs through the centre) · two curves that meet at an end point (perpendicular there) |
| Quadrant | – | a point and a circle / arc / ellipse: the point goes to the nearest quadrant (for an ellipse: an axis end) and stays there |
| Curvature | – | a conic or Bezier and the curve it meets end to end (line, arc, circle, conic, Bezier): same direction **and** curvature there (G2). It takes the place of a tangent constraint between the two. |
| Pierce | – | a sketch point, then a model edge (or a curve of another sketch) that passes through the sketch plane: the point sits where it pierces the plane and follows the model |
| Fix | `Shift+X` | anything: it stays where it is |

The ones without a key are in the **More constraints** drop-down and the right-click menu; a key can be given to each in
the Shortcuts dialog.

Each constraint shows a small glyph (H, V, ∥, ⊥, T, =, M, ◎ …) next to its geometry: hover shows what it ties together,
click selects it, `Delete` removes it.  `K` hides / shows all glyphs.  Glyphs on geometry that is tiny on screen are
hidden until you zoom in.  A relation made of several constraints (a pattern copy, an offset, symmetric curves) is
selected and deleted as one.

### The panel lists

* **Constraints on the selection.**  Select a point or curve (or several): the panel lists every constraint and
  dimension on it (for a curve also those on its points).  Hovering a row lights the constraint up in the sketch,
  clicking selects it, the **×** deletes it, *Delete all* removes them all.
* **What conflicts.**  When the sketch is over-defined (red status), the panel lists the constraints that cannot all
  hold; click one to select it, delete or edit one of them and the sketch heals.  A new constraint or value that
  would over-define a healthy sketch is refused before it gets that far: the message names the constraints it clashes
  with, and they are marked red in the sketch for a few seconds.

### Dimensions

`D`, then: a line → its length · two points → distance · a point and a line, or two parallel lines → distance ·
two lines at an angle → the angle (also a line and the X / Y axis stub at the origin) · a circle → diameter ·
an arc → radius · circles count as their centres when picked with something else.
**Shift+click a circle or arc** to measure to its edge instead: the side you click (towards the other
thing or away from it) decides near or far edge; two concentric circles picked that way give the gap between them.
Where you put the label decides the rest, as in Onshape: above / below a slanted pair measures
horizontally, left / right vertically, otherwise along the line; for an angle, the sector the label is in.
**Diameter across a centre line**: pick a point (or a line) and a *construction* line or axis, and put the label on the
far side of that line: the dimension becomes the diameter (twice the distance, shown with ⌀), as for a turned part.
Right-click a label: *driven*, radius ↔ diameter, for an arc *arc length* ↔ radius, for a distance that involves a
circle *measure to the centre / the near side (minimum) / the far side (maximum)* of each circle, and for a point–line
distance *diameter across the line* ↔ plain distance.

The value box opens straight away with the measured value selected: type and press Enter.  Values are expressions, kept
as typed: `12`, `1/4 in`, `#width / 2`.  A number without a unit is in the document unit (mm, cm, m, in, ft); labels,
readouts and the values the tools write themselves are in that unit too.  When the value is not a plain number the label
shows both (`#w - 20 = 70`).  Double-click a label to edit it, drag it to move it.  While a value box is open,
**`Tab` applies it and opens the next dimension** (`Shift+Tab` the one before).
A dimension whose measured span is only a few pixels on screen (smaller than its own label) is left out until you zoom
in, like the glyphs, so a dense sketch seen as a whole shows its overall sizes and not a carpet of numbers; it is
always drawn while it (or the geometry it measures) is selected, while it is in conflict, and while the Dimension tool is active.

A dimension that the sketch already determines is not refused: it is added as a **driven** (reference) dimension, shown
in brackets with dashed lines, and never fights the others.  A value the sketch cannot take (or an unknown variable) is
rejected with a message and the old value stays.  In a sketch that arrives over-defined (made through the API, or after a
variable changed) the conflicting constraints and their geometry are red and the labels show the value that was asked for;
deleting or editing one of them heals it.

### Inference (snapping)

The same inference runs in every drawing tool **and while dragging existing geometry**.  What a click (or a release)
would snap to is shown three ways: the target geometry lights up, a marker sits on the exact spot, and the symbols of the
constraints that will be added appear next to the cursor.

| Target | Marker | What is added |
|---|---|---|
| End points, centres, the origin | □ | drawing: the point is shared (origin and projected points: coincident) · dragging: coincident |
| Midpoint of a line or arc | △ | midpoint |
| Crossing of two curves | ✕ (large) | coincident with both |
| On a line, circle, arc, ellipse | ✕ | point-on-curve (on a spline the point lands on it but is not tied) |
| Quadrant of a circle (on it and level / plumb with its centre) | ◇ | point-on-curve + horizontal / vertical with the centre |
| Tangent: a line arriving at a circle / arc, a circle that just touches a line or circle | ○ | tangent |
| Horizontal / vertical from the previous point; in line with the origin, with points you touched and with the centre of a circle you hovered | dashed guide | horizontal / vertical |
| Parallel or perpendicular to a line you hovered, perpendicular to the previous segment, tangent off an arc end | dashed guide | parallel / perpendicular / tangent |
| **Model**: corners, straight and circular edges, **also those hidden behind a face**; centres of circular edges and holes (⊕) without hovering them first; hovering a straight edge wakes its midpoint (△) | as above | the corner / edge / centre is projected into the sketch as reference geometry (edges as construction, so regions do not change) and the point is tied to it |
| **Other visible sketches**: points and curves | as above | the same, projected from that sketch |

Dragging a point (line end, circle centre, spline point ...) onto any of these and letting go adds the constraint; dragging
a circle's rim snaps it through a point or tangent to a line / circle.  **Dragging a whole line, curve or selection**
snaps too: the first of its end points that lands on a point, midpoint, crossing or curve decides, and letting go ties
that point.  Only what was actually snapped to is projected.
What is visible under the cursor is found with the viewport's pick; besides that the editor keeps a list of every
corner, circle centre and straight / circular edge of the visible parts (up to 6000), so hidden ones are offered as well.
An inferred constraint that would make the sketch unsolvable is dropped again (the geometry stays where it was put).
**Hold Shift to draw or drag without inference.**  A readout by the cursor shows length and angle / radius / size.
Tolerances are in CSS pixels (points 12, midpoints 10, curves 8, guides 7; model geometry 6 through the viewport's pick),
so they are the same physical size at any display scaling.

### Colours

| | |
|---|---|
| Blue | under-defined: it can still move |
| Black (white in the dark theme) | fully defined |
| Purple | projected / fixed reference geometry (dashed when it was brought in by a snap) |
| Red | part of constraints that conflict (or a projected edge whose model geometry is gone) |
| Amber | hovered or selected |
| Dashed | construction geometry |
| Light blue fill | closed regions (what Extrude can pick) |

Other keys: `F` zoom to the sketch, `N` view normal to the plane, `Esc` drop the current step → leave the tool → clear the
selection, `Ctrl+A` select all.  Keys the sketch does not use (search, the shortcuts dialog) go to the application.

## How it works (for whoever changes it)

* The editor keeps `{E: entities, C: constraints}` in the document's format.  Every edit goes through `apply(fn)`:
  `fn` mutates `E` / `C`, the sketch is solved on the server (`app.live.solve`, WebSocket; HTTP fallback), and the result
  is kept only if it still solves; otherwise the edit is rolled back and a toast says why.  Inferred constraints get one
  retry without them.  Edits are queued so they never overlap; `sketcher.idle()` resolves when nothing is in flight
  (useful in tests).
* After every edit the sketch is pushed with `app.liveUpdate(fid, {entities, constraints})`; the regions (and exact spline
  curves) come back through `onState`.  Nothing is pushed on mouse moves.
* Dragging sends `drag: {point|points|circle}` with `analyse: false`, one request in flight, always the newest cursor
  position; the final solve on release runs the analysis and makes one undo step.
* Points are shared rather than tied with coincident constraints: a line that ends on an existing end point uses that
  point's id.  The origin `O` and the axes `X`, `Y` are implicit and are referred to through constraints only.
* Ids: `p` points, `l` lines, `c` circles, `a` arcs, `s` splines, `e` ellipses, `ea` elliptical arcs, `cn` conics, `bz`
  Beziers, `t` texts, `im` pictures, `k` constraints, numbered on from the highest in use (`PREFIX` in sketcher.js).
* **Curves the browser cannot work out** (splines exactly as the kernel builds them, the outlines of texts) come back
  with every solve as `polylines` (`{id: [[x, y] ...]}`, text pieces as `"<id>~<n>"`), also during a drag, so what is
  drawn is the real curve.  Lines, circles, arcs, ellipses, conics and Beziers are evaluated in the browser
  (`poly()`, `earcOf()`, `ctlOf()`, `bezierAt()`, `bsplineAt()`).  A polyline may hold `null` gaps (a text is many
  outlines): use `segsOf(pl)`.
* **Helpers on the server without a route of their own**: `sketcher.service(name, args)` sends
  `drag: {call: name, ...}` over the solve channel; `anvil/sketch/service.py` answers (`import_dxf`, `fonts`).
* Pictures: an `image` entity keeps its data URL in the sketch feature.  It is left out of every solve request
  (`solve()` sends only its two points) and drawn as a textured quad (`buildImages`; `showImages` for finished sketches).
* A finished sketch lists the outline pieces of its texts for the viewport as extra entries of the *solved* entities
  (`"t1~4"`: a `line` between two hidden points, or a `textedge` drawn from the server's polyline; all carry
  `"of": "t1"`).  The editor drops every id with a `~` when it opens the sketch; the feature's own `entities` never
  hold them.
* Geometry is drawn in the 3D scene on the sketch plane (`LineSegments2`, no depth test, so it stays visible over the
  model); dimensions, guides and snap markers on a 2D canvas in `#overlay`; labels, glyphs and the inference symbols by
  the cursor (`.sk-snaptags`) as HTML positioned from `app.onRender` / on every snap.
* **Inference** is one function, `snapAt(p, ev, ctx)`, used by every tool and by drags (`dragTo`).  It returns where the
  point lands plus constraint templates (`$` = the new point, `@` = outside geometry), `hl` (ids to highlight) and
  `ext` (a viewport hit to project first).  `pointFor(snap)` / `snapCons(snap, pid)` turn it into entities inside
  `apply()`; `draw()` records every inferred constraint so they can be dropped in one retry.  Setting `this.snapNow`
  refreshes the highlight and the symbols.  `groupSnap` runs it for the end points of a dragged curve / selection.
* **Typed values**: `typedFields()` says what can be typed for the tool's current step, `openTyped()` is the box
  (Tab walks the fields, `ts.typed` holds what was typed so the preview can follow), `typed_<tool>(vals)` applies.
* **Edit tools on any curve**: `shape(id)` gives lines / circles / arcs exactly and everything else as a polyline;
  `pcurve(id)` gives ellipses, elliptical arcs, conics and plain Beziers a parameter (`at(t)`, `par(q)`), `pcrossings`
  finds where they are cut (polished on the true curve), `subCurve` / `setCurvePiece` cut a conic / Bezier exactly
  (de Casteljau), `trimEnd` moves the end of any open curve, `filletPlanN` finds a fillet numerically for corners that
  are not line / arc.
* **Patterns after creation**: `patternInfo(group)` rebuilds seed, copies and step from the `pattern` / `rotate`
  constraints of a group; `editPattern` adds / removes copies and rewrites the angle; `buildPatternLabels` draws the
  count / angle labels (`labels` entries `pat:<group>`).
* **Outside geometry**: `extPick` asks the viewport's GPU pick for `vertex / edge / skpoint / skedge` under the cursor
  (what is visible; about 0.4 ms per mouse move with software rendering); `modelSnaps()` keeps every corner, circle
  centre and straight / circular edge of the visible parts in plane coordinates (rebuilt when the model changes), which
  `modelPointNear` / `modelEdgeNear` search for what is hidden or was not hovered.  `extShape(hit)` gives a hit's
  shape in plane coordinates, `projectHit` / `projectExt` add the reference entity (`ref`, plus
  `at: "center" | "mid" | "pierce"` on points, `sil: ±1` on silhouette lines, `construction` when it came from a snap).
  `anvil/features/sketch.py` places all of these again at every regeneration (`_place`; `pierce_point` intersects the
  edge with the sketch plane).
* Shortcuts: `SKETCH_SHORTCUTS` is the one table; `shortcut(e)` asks `app.keys.lookup(e, 'sketch')` first, `run(id)` executes.
  Ctrl combinations of the table are caught in the capture-phase key listener (with redo).
* Units: geometry is always millimetres.  `fmtLen(mm)` is the one place a length becomes text for the user, `lenExpr(mm)`
  the one place the editor writes a measured length into a dimension value, `numeric(text)` the one place a typed bare
  number becomes millimetres; all three use the document unit (`app.state.units`).
* The editor only ever writes to the server while the server is in the edit transaction of *its* sketch
  (`state.edit.fid`).  If the document is replaced or the edit is closed from another window or by Claude, the editor
  steps out with a message and sends nothing.
* Document variables changed from outside while a sketch is open are picked up (the sketch is re-solved).
* It uses two viewport internals besides the documented interface: `viewport._animateTo` (one combined camera move to the
  plane view + zoom) and `viewport._setHover(null)`; and `viewport.setExternalHover(hit)` to light up the model edge
  being snapped to.  `Viewport.curvePoints` falls back to the server's polyline for curve types it does not draw itself
  (ellipses of finished sketches).
* Selection hit-testing of the sketch's own geometry works in screen pixels on the entities (`hitTest`); the viewport's
  pick is used for the model and other sketches only (`pickKind`: inference kinds while `pickAllow` is set, the Use kinds
  while that tool is on).

### Solver (`anvil/sketch/solver.py`)

* Equations carry analytic gradients (finite differences only as a fallback), are evaluated on plain floats, and the
  sketch is split into independent blocks (connected components cut at fixed variables).  A drag only solves the block it
  touches.  Linear algebra runs single-threaded on purpose (OpenBLAS thread start-up cost a second per solve on a busy
  machine).  Blocks of 120 equations or more take their Newton step with sparse matrices (scipy; the solver falls back
  to dense algebra without it), dimension values are remembered between solves, and the "which end is held on which
  curve" look-up of tangents is an index instead of a scan.  Measured on a busy machine: one drag step of a single
  connected block of 312 entities / 285 constraints (26 rectangles on a common base line, each with a tangent circle
  and an arc; the dragged corner moves all of them) takes 5–7 ms in the solver (12–20 ms before), a 341-entity grid
  2–3 ms (`test_one_drag_step_on_a_300_entity_sketch_stays_under_10_ms`); seen from the browser, with the request and
  the answer, 10–20 ms.
* A dragged point that gets at least half way to the cursor is put exactly on it with the rest following (before, a
  drag that moves a lot of other geometry lagged behind the cursor by a few percent per step); if that cannot be
  solved the target is out of reach and the closest position stands.
* `fix` constraints and `"fixed": true` freeze variables instead of adding equations.
* `"driven": true` on a dimension = no equation.
* Angle dimensions take `"ra"` / `"rb"` to measure from a reversed line, so any of the four sectors can be dimensioned.
* Tangency at a shared end point (line–arc, arc–arc) uses the well-conditioned form (radius ⟂ line / centres in line).
* A drag that would turn an arc inside out is refused (`"rejected": true`).
* `redundant` lists constraints whose equations add no rank, in document order (that is how a new dimension is recognised
  as over-defining).
* Ellipses are three points (centre, two axis ends) with one implicit equation (axes perpendicular): 5 degrees of
  freedom.  An **elliptical arc** adds a start and an end point, each held on the ellipse by an implicit equation
  (7 degrees of freedom); it runs counter-clockwise from `s` to `e`.  Point-on-ellipse has an analytic gradient
  (`_ell`); only "line tangent to an ellipse somewhere along it" still uses finite differences.
* A **conic** is two ends, a control point and `rho` (a number on the entity, not a solver variable): a rational
  quadratic Bezier with middle weight rho / (1 − rho).  A **Bezier** is its control points; with `deg`, `knots`
  (flat, clamped, 0..1) and `w` it is a general B-spline (what a DXF spline becomes).  **Text** and **image** are
  two points (baseline / lower edge).  A spline's **tangent handle** (`"tan": {point: handle point}`) is a point too.
* Curves that meet end to end: `_touch(a, b)` finds the meeting point (shared end, two ends tied by a coincident
  constraint, or an end of one held on the other), `_dir_at` / `_curv_at` give direction and signed curvature of any
  curve type there with analytic gradients, and `tangent` / `normal` / `curvature` are built from those (`_meet`).
  `quadrant` puts a point on a quadrant of a circle / arc (an axis end of an ellipse).
* `distance` with `"dia": true` is twice the distance (a diameter across a centre line).
* `pattern` (b = a + n · (d − c)) and `rotate` (b = a turned about c by n · value°) tie pattern copies to their seed;
  `offset` makes two gaps equal (parallel lines or concentric circles); `distance` with `ea` / `eb` = ±1 measures to
  the near / far side of a circle.  Constraints of one pattern copy / one offset share a `group` and show one glyph.
* A line that is tangent to a circle *and* has an end held on it by a coincident constraint uses the well-conditioned
  form too (that is what the tangent inference produces).
* `solve(..., curves=False)` (what the regenerating feature uses) skips the polylines for the editor.
* Geometry (`anvil/sketch/geometry.py`): one OpenCascade edge per curve (`gp_Elips` arcs, rational Bezier / B-spline
  curves, splines by `GeomAPI_Interpolate` with the handles' tangents), the outline edges of a text from the font
  (`"<id>~<n>"`; region keys use the text's own id), `live_polylines` for the editor, `fonts()`.
  `anvil/sketch/dxf.py` reads a DXF with ezdxf.
* Tests: `tests/test_sketch.py` (gradients against finite differences for every constraint form, drags, fix, driven,
  arc orientation, blocks, timed drags of 200 and 300 entities, ellipse + region, patterns, offset ties, edge distances;
  elliptical arcs, conics, Beziers / B-splines, text: regions and Extrude volumes; curvature continuity; spline handles;
  projected tilted arc and pierce point; DXF round trip through the server's export and DXF polylines / blocks / units).

## Known gaps

* A point cannot be tied *onto* a spline, conic or Bezier (only onto lines, circles, arcs, ellipses and elliptical
  arcs); ellipses, conics, Beziers and splines cannot be dimensioned as curves (their points can).  There is no
  length dimension for an elliptical arc, conic, Bezier or spline.
* Splines (through points) cannot be trimmed, and splitting one gives two splines whose shape can differ slightly from
  the original between the points; imported B-splines (a DXF spline with inner knots) can be moved by their control
  points but not trimmed, split or filleted.  A closed spline cannot be split.
* The offset of an ellipse is an ellipse (both semi-axes changed by the distance), not the true parallel curve;
  elliptical arcs, conics, Beziers and splines cannot be offset.
* Curvature (G2) works for conic and Bezier ends against lines, arcs, circles, conics and Beziers; not for ellipses,
  and not for splines through points (those only take a tangent handle; the handle's length is the only control of
  how tightly the curve turns there).
* A chamfer on a corner with a conic, Bezier or spline is cut correctly but left undimensioned.
* Equal is lengths with lengths, radii with radii, ellipses with ellipses (no "line as long as that arc").
* Symmetric for whole curves ties their points pair by pair; conics, Beziers and splines are not offered (mirror them
  with the Mirror tool instead).
* A linear pattern of a single point (or single circle) with only two instances has no pattern constraint to hang an
  edit on: its count cannot be changed afterwards (delete the copy and pattern again).  Internal constraints of the seed
  are not repeated on the copies (they do not need them: every copy point is tied to its seed point).
* Text: one line, one font and size per text entity; no text along a curve, no letter spacing.  The outline pieces
  are not individually constrainable in the editor (the text moves by its two baseline points).  A text cannot be
  mirrored, and *Use* takes only the straight pieces of another sketch's text (one by one), not the curved ones.
* DXF: text, hatches, dimensions and 3D entities are left out (the message says how many); periodic splines come in
  as a spline through sampled points.  DWG is not read.  There is no DXF export of the sketch from inside the editor
  (the model view's *Export face / sketch as DXF* does that).
* Pictures are stored in the document as data (a large photo makes every edit of that sketch slower to send); they
  cannot be cropped or rotated except by moving their two corner points.
* Typed angles for a line are measured from the sketch's X axis (the angle dimension is drawn where the line's
  direction meets the axis, which can be far from the line), not from the previous segment.
* Transform drops the constraints its solver pass reports as violated at the new position; in a tangle of constraints
  that can be more than the strict minimum.
* Inference: parallel / perpendicular inference only looks at lines you hovered during the current tool (to avoid
  surprise constraints).  A dragged group snaps by its first eight end points only and does not use alignment guides.
  Hidden model geometry is offered for the first 6000 corners / edges of the visible parts; curved edges other than
  circles and arcs are not offered when hidden.
* Silhouette lines of a cylinder are offered for the whole cylinder face even where a partial face (a fillet) does not reach them.
* When the sketch plane is viewed at a steep angle, pick distances are measured in plane millimetres scaled by the
  on-screen plane scale, so tolerances feel tighter along the foreshortened direction.
* Two sketch points placed exactly on top of each other can only be told apart by dragging one away (the fillet and
  chamfer tools look at all of them).
* Not in the editor at all, compared with Onshape: sketch-level *Show curvature / zebra*, *Intersection* of faces with
  the sketch plane as a tool (Pierce covers single edges), sketch *Text along a path*, *Slot from any chain*,
  dimension tolerances and *fix / unfix all*, and inserting a DXF as a linked (updating) reference.
