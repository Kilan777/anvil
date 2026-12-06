# Anvil

A local, parametric CAD system with built-in stress and magnetic simulation, designed so Claude can drive
every part of it.  It runs entirely on this machine: OpenCascade is the geometry kernel, the UI is a local
web app, documents are plain JSON files.

```
anvil                # opens the app window (http://127.0.0.1:8150) with the last document
anvil part.anvil     # open or create a document
anvil --no-browser   # server only (for Claude / scripts)
```
(`anvil` is `~/anvil/.venv/bin/anvil`; `~/.local/bin/anvil` links to it once installed, see "Install".)

## What is in it

| | |
|---|---|
| **Documents** | A documents page with thumbnails (logo or `Ctrl+O`): search, new, rename, duplicate, delete. A document has tabs: several **Part Studios**, **Assemblies** and **Drawings**. Document units: mm, cm, m, in, ft (changing them moves nothing). **Configurations** per Part Studio: a table of what varies (variables, feature values, suppression) with one row per configuration; assemblies, drawings and Derive can each pick one. |
| **Sketching** | A constraint solver with Onshape-style inference: the cursor snaps to end points, midpoints, centres, curves, crossings, quadrants, the origin, to model corners / edges / hole centres and to other sketches, while drawing and while dragging, and adds the matching constraint. Lines, rectangles, circles, ellipses, arcs, polygons, slots, splines; fillet, chamfer, trim, extend, offset, mirror, linear / circular patterns, transform, copy / paste, use / project. Dimensions are expressions (`12`, `1/4 in`, `#width/2`). See `docs/sketcher.md`. |
| **Modeling** | Extrude (blind, symmetric, through all, up to next / face / vertex / part, two directions, draft, thin walls), revolve, sweep, loft, thicken, fillet (constant, variable, full round), chamfer (equal, two distances, distance + angle), shell, draft, rib, move / offset / rotate face, delete face, holes from fastener tables (clearance, tapped, heat-set insert, counterbore, countersink), modelled **threads** (ISO coarse / fine, UNC / UNF, with print clearance), helix, text (emboss / engrave), wrap text or a sketch onto a cylinder, linear / circular / curve patterns and mirror of parts, features or faces, boolean, split, transform (move, rotate, scale, copy, mate two faces), construction planes (offset, angle, 3 points, midplane, tangent, normal to a curve ...) and axes, primitives, **Derive** (parts from another Part Studio or document, kept up to date). Drag arrows in the view for the main dimension of a feature. Import STEP / IGES / BREP / STL (menu, drag and drop); export STEP / STL / 3MF / BREP, and DXF of a flat face or sketch. |
| **Surfaces and curves** | Extrude / Revolve / Sweep / Loft as surfaces; offset surface, fill, boundary surface, extend, knit, enclose, thicken, split by a surface or sketch, replace face, delete face leaving it open; 3D fit spline, projected, intersection, composite and bridging curves, helix; sweep with twist / scale / guide, loft with guides, a path and end conditions. Surfaces and curves are listed under their own headings. |
| **Sheet metal** | Sheet metal model (flat, extruded profile, or convert a thin part), flange (with mitres and reliefs), hem, tab, bend, corner relief, rip, and a flat pattern unfolded from the solid itself, so holes and cuts made by any feature land in it. Right-click a sheet-metal part → Export flat pattern as DXF (cut and bend layers). See `docs/sheetmetal.md`. |
| **Drawings** | A Drawing tab: views of parts or assemblies with hidden lines removed, projected / section / detail views, dimensions that follow the model, hole callouts, centre marks, notes, parts list with balloons, hole table, sheets A4-A0 / ANSI A-E with a title block that fills itself in; export PDF, DXF and SVG. See `docs/drawing.md`. |
| **History** | Feature list with rollback bar, reorder, suppress, edit-in-place with live preview, undo / redo, document variables, named versions.  A rebuild only re-runs what changed. |
| **References that survive edits** | Every face carries a persistent name (which feature made it, from which sketch line); edges are named by the faces they join.  Features can also select by meaning (`{"t":"q","kind":"edge","parallel":"z","convexity":"concave"}`), which is re-evaluated at every rebuild. |
| **Simulation** | Static stress (quadratic tets, bonded multi-body, fixed / slider / displacement fixtures, force / pressure / gravity), vibration modes, steady-state thermal, and magnetostatics for permanent magnets + nonlinear steel with force output: full 3D, or a 2D section (FEMM-class, seconds) cut straight from the model. Studies follow the model and are marked out of date when it changes. Validation tables: `docs/fea_structural.md`, `docs/fea_magnetic.md`; study format: `docs/fea_bridge.md`. |
| **Assemblies** | An Assembly tab takes parts from the Part Studios (or from another document), several instances of each, and positions them with mates picked on connector points, as in Onshape: fastened, revolute, slider, planar, cylindrical, ball, parallel, pin slot, plus group and fix. Drag a part and it moves only as its mates allow; type an exact angle or distance; limits, animate, exploded view, interference check, mass, STEP export of the positioned assembly. Instances follow their Part Studio. See `docs/assembly.md`. |
| **Claude** | The Claude panel in the app (press `C`) is a chat that edits the open document: one warm Claude process per chat, about 2 to 6 s for typical requests, with a Fast / Balanced / Best picker. An MCP server (`anvil-mcp`) gives any Claude Code session the same operations, plus renders it can look at.  See `docs/claude.md`. |
| **Your own features** | A feature is a Python function with a parameter spec; files in `~/.anvil/features/` are loaded at start and from the in-app editor (document menu → Custom features). The Code feature runs build123d Python inline. Guide: `docs/custom_features.md`. |

## Using it

* **Mouse**: right-drag (or drag empty space) rotates, middle-drag pans, scroll zooms to the cursor.  Click to select,
  click again to deselect; select one or two things and read sizes / distance / angle in the bottom bar.
* **Start a feature** from the tool row, `S` (search), or with things already selected (they fill the dialog).
  Dialogs update the model as you type; Enter accepts, Esc cancels.  Double-click a feature (in the list or on the
  model) to edit it.  Pull the arrow in the view to drag the main dimension.
* **Sketch**: pick a plane or flat face, draw, dimension, finish.  Tools and shortcuts: `docs/sketcher.md`.
* **Variables**: add `#name` values in the left panel and use them in any dimension.
* **Planes and parts**: every plane, sketch and part has an eye in the left panel; point at one (in the view or in the
  list) and press `Y` to hide it, `Shift+Y` shows all parts, `Shift+I` isolates, `P` hides / shows all planes.
* **Display**: the buttons under the view cube: zoom to fit, planes, display style (shaded with edges, shaded, hidden
  lines removed, wireframe, translucent), section view.
* **Tabs** at the bottom: `+` adds a Part Studio or an Assembly; right-click a tab to rename, duplicate or delete it.
* **Units**: the chip at the bottom right (or the document menu).
* **Simulate** tab: add a study, give parts a material, click faces for fixtures and loads, Run.
* **Shortcuts**: `Shift+/` lists every command and lets you change its key (defaults follow Onshape where it has one).

## Layout

```
anvil/            Python package
  kernel.py       OpenCascade operations + persistent face naming
  engine.py       feature regeneration, references, queries, caching
  feature.py      feature definition API (the FeatureScript equivalent)
  features/       built-in features (one registered function each); other .py files dropped in here load too
  sketch/         2D constraint solver and region detection
  fea/            mesher, structural / modal / thermal solver, 2D + 3D magnetics, materials, worker
  fea_bridge.py   studies → solver jobs
  server.py       local HTTP + WebSocket API (docs/app_interfaces.md)
  mcp_server.py   MCP server for Claude;  claude_bridge.py: the in-app chat
web/              UI (plain ES modules + three.js, no build step)
docs/             interfaces, validation, sketcher, Claude integration
tests/            pytest suites (`.venv/bin/python -m pytest tests -q`)
examples/         demo_bracket.py builds a part through the API
```

Documents are saved automatically to `~/Documents/Anvil/<name>.anvil` (JSON; versions in `<name>.anvil.versions/`).

## Install

Everything lives in `~/anvil/.venv` (created with `uv venv`), with the package installed in editable mode:

```
cd ~/anvil && uv venv --python 3.12 .venv && uv pip install --python .venv/bin/python -e . pytest
ln -sf ~/anvil/.venv/bin/anvil ~/.local/bin/anvil                        # launcher on PATH
sed "s|HOME_DIR|$HOME|g" packaging/anvil.desktop > ~/.local/share/applications/anvil.desktop   # app menu entry
claude mcp add --scope user anvil -- ~/anvil/.venv/bin/anvil-mcp         # Anvil tools in every Claude Code session
```

Settings are environment variables: `ANVIL_PORT` (8150), `ANVIL_DOCS` (document folder), `ANVIL_FEATURES` (custom
feature folder), `ANVIL_RUNS` (simulation cache), `ANVIL_CLAUDE_MODEL` (model for the in-app panel).

## Measured

Speed (`tools/bench.py --fea`, this laptop):

| | |
|---|---|
| Demo bracket, 10 features (fillets, counterbored and tapped holes): full rebuild | 0.10 s |
| Same, after changing the last feature / changing a variable everything depends on | 0.02 s / 0.11 s |
| Rebuild with nothing changed (cache) | 0.3 ms |
| 23 M3 counterbored holes, one feature | 0.56 s |
| Sketch solve, 160 lines and 320 constraints; one drag step | 8 ms; 3 ms |
| Stress study of the bracket: draft / standard / fine mesh (12k / 25k / 70k quadratic tets) | 3 s / 5 s / 24 s |
| Magnet array over a steel sheet: 2D section / full 3D (280k unknowns) | 4 s / 80 s |

Accuracy (details and full tables in `docs/fea_structural.md`, `docs/fea_magnetic.md`):

* Stress: cantilever deflection 0.4 % from beam theory, stress concentration at a hole 0.8 to 2.3 % from Peterson,
  first natural frequencies 0.1 to 0.2 %, reactions balance loads to round-off.
* Magnetics 2D: within 0.5 % of mesh-converged FEMM 4.2 results on the reference cases in `tests/femm_ref`
  (single magnets over thick, thin and saturated plates, planar and axisymmetric).
* Magnetics 3D: 0.2 to 0.6 % from the Akoun-Yonnet closed form for two block magnets (aligned and offset), 0.2 % from
  the image method for a magnet over a plate.

`tools/ui_smoke.py` drives the real UI in a headless Chrome (draws and dimensions a sketch, extrudes, fillets, undoes,
edits through a variable, runs a stress study) and checks the numbers.

## Not here (yet)

Versus Onshape: in drawings broken-out / auxiliary views, ordinate and baseline dimensions, GD&T and surface-finish
symbols, thread callouts and title-block templates; in sheet metal a live flat-pattern table, joint editing and flanges
on curved edges; chordal / conic fillets and curvature-matched loft ends; tapered pipe threads; frames and weldments;
standard-content libraries; rendering; real-time collaboration.  Simulation is linear and has no contact between parts
(touching parts are bonded) and no coils; studies run on Part Studios, not on assemblies.  See the "known gaps"
sections of `docs/sketcher.md`, `docs/assembly.md`, `docs/drawing.md` and `docs/sheetmetal.md` for the fine print.
