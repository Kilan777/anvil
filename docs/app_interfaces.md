# Anvil internals: what every module can rely on

Anvil is a local parametric CAD app. Python 3.12 venv `~/anvil/.venv`; server `python -m anvil --no-browser --port 8150`
(FastAPI, `anvil/server.py`); web UI in `web/` (vanilla ES modules, three.js vendored in `web/vendor/three`, no build step).
A dev server is normally already running on http://127.0.0.1:8150 (static files are served with no-store, so a browser
reload picks up JS/CSS edits; Python edits need a restart: find the pid with `pgrep -f "python -m anvil"`, kill that pid, and start
`cd ~/anvil && setsid nohup .venv/bin/python -m anvil --no-browser --port <port> > /tmp/anvil-<port>.log 2>&1 &`.
**Never `pkill -f anvil`** (it kills other people's servers and your own shell).  If you need your own instance for tests, use
another port (`--port 8151`, …) and `ANVIL_DOCS=/some/tmp/dir` so you never touch the user's documents.

## Document model (JSON, `anvil/document.py`)
```
doc = {name, units:"mm", variables:[{name, expr, comment}], features:[feature...], rollback:int|null,
       bodies:{<body id>:{name,color,material,visible,opacity}}, studies:[...], next_id}
feature = {id:"f12", type:"extrude", name:"Extrude 3", params:{...}, suppressed?:true}
```
Every numeric parameter is an *expression string* (`"10 mm"`, `"1/4 in"`, `"#width/2 + 3"`, `"30 deg"`); see `anvil/units.py`.
Feature types and their parameter specs come from `GET /api/defs` (`features[type].params`, built with `anvil.feature.P`).

### References (how features point at geometry) — `anvil/engine.py`
```
{"t":"plane","id":"top"|"front"|"right"|<plane feature id>|<sketch id>}      {"t":"axis","id":"x"|"y"|"z"|<axis feature id>}
{"t":"body","id":"f2"}                 {"t":"sketch","id":"f1"}
{"t":"region","sketch":"f1","key":"c1+l1+l2","c":[x,y,z]}
{"t":"skpoint","sketch":"f1","id":"p3"}     {"t":"skedge","sketch":"f1","id":"l2"}
{"t":"face","body":"f2","name":"f2/side/l1","sig":{"type","area","c":[..],"n":[..]}}   # persistent face name + signature
{"t":"edge","body":"f2","faces":["f2/end","f2/side/l1"],"sig":{"type","len","c"}}
{"t":"vertex","body":"f2","p":[x,y,z]}
{"t":"q","kind":"face|edge|vertex|body", ...filters}      # semantic query, evaluated at every rebuild (see run_query docstring)
```

### Sketch feature
`params = {plane:[ref], entities:{id: entity}, constraints:[constraint]}` — see the docstring at the top of
`anvil/sketch/solver.py` for entity / constraint forms.  Coordinates are in the sketch plane (mm).  Implicit fixed
entities: `O` (origin point), `X`, `Y` (axis lines).  Dimension constraints carry `value` (an expression) and may carry
`pos:[u,v]` (label position).  An entity with `"ref": <face/edge/vertex ref>` is projected model geometry (fixed).
The solver: `anvil.sketch.solver.solve(entities, constraints, variables, drag=None, analyse=True)` →
`{ok, residual, entities, dof, free:{id:bool}, conflicts:[constraint ids], redundant:[...], errors:[...]}`.

## Server API (all JSON unless noted)
| | |
|---|---|
| `GET /api/state` | full snapshot: `{doc, results:{fid:{status,message,ms,param,info}}, bodies:[{id,name,rev,color,material,visible,...}], sketches:{fid:{plane:{origin,x,normal}, entities (solved), dof, free, conflicts, redundant, ok, regions:[{key,depth,area,c,c2,positions,indices}], polylines, visible}}, planes, axes, variables:[{name,expr,value,dim,error}], rev, path, can_undo, can_redo, regen_ms, edit:{fid,new}|null, debug:[fid]}` |
| `GET /api/defs` | feature specs, materials, hole sizes, std planes |
| `POST /api/op {op, args, client}` | one document operation → `{ok, id?, state}`. ops: `add_feature{type,params,name?,index?}`, `update_feature{id,params?,name?,suppressed?,live?,replace?}`, `delete_feature{id}`, `move_feature{id,index}`, `set_rollback{index|null}`, `set_variable{name,expr}`, `delete_variable{name}`, `rename_variable{old,new}`, `set_body{id,name?,color?,material?,visible?,opacity?}`, `set_sketch_visible{id,visible}`, `set_plane_visible{id | ids, visible}` (ids: `top` / `front` / `right` / `origin` or a plane feature's id; kept in `doc.plane_vis`), `rename{name}`, `undo`, `redo`, `begin_edit{id}` or `begin_edit{type,params}` (live editing transaction; the model is shown rolled back to that feature), `commit_edit`, `cancel_edit`, `add_study{study}`, `update_study{id,patch}`, `delete_study{id}`, `save_version{label}`, `restore_version{file}`, `reload_features` |
| `POST /api/ops {ops:[{op,args}]}` | several operations, one answer |
| `GET /api/mesh/{body}` | binary mesh (see `web/js/api.js unpack`): arrays positions, normals, indices, edge_positions, vertices; header `faces[i]={name,type,area,c,n?,r?,axis?}`, `edges[i]={faces,type,len,c,a,b,r?,center?,dir?}`, `face_ranges`, `edge_ranges` |
| `POST /api/sketch/solve {entities, constraints, drag?, analyse?}` | solve a sketch (also over the WebSocket: send `{type:"solve",seq,...}`, get `{type:"solved",seq,...}`) |
| `POST /api/query {q, limit?}` | run a reference / query → `{results:[{kind, body, index, ...meta, ref}]}` (the `ref` is a ready-to-store persistent reference) |
| `POST /api/measure {refs}` | sizes of one entity, distance / angle between two |
| `GET /api/describe?detail=normal|brief` | compact model summary (features with status + params, parts with volume and bbox) |
| `GET /api/massprops/{body}` | volume, area, centre of mass, mass (if a material is set) |
| `POST /api/export {format: step|stl|3mf|brep, bodies?, path?}` | writes a file, returns `{path}` |
| `POST /api/render {view, width, height, save?, highlight?:[refs], ...}` | PNG of the model (bytes, or `{path}` when `save` is given). Needs a viewer: a connected UI, else a headless Chrome started by `anvil/headless.py` |
| `POST /api/file {action:new|open|save|save_as, name?, path?}`, `GET /api/docs` | documents (stored in `~/Documents/Anvil/*.anvil`, autosaved) |
| `GET/POST /api/custom` | custom feature source files in `~/.anvil/features/` (Python, hot-loaded) |
| `WS /ws` | server → clients: `{type:"state",rev,source}` whenever the document changes (so every open UI follows changes made by Claude or another window), `{type:"shot",id,opts}` (please render and POST the PNG data-URL to `/api/shot/{id}`), `{type:"study",...}`, `{type:"claude",...}` |

## Front end (`web/js`)
`window.app` (main.js `App`): `app.state` (snapshot), `app.defs`, `app.op(name,args)` (POST /api/op and apply the returned
state), `app.liveUpdate(fid, paramsPatch)` (coalesced live `update_feature` while editing), `app.liveIdle()`, `app.feature(id)`,
`app.viewport`, `app.tree`, `app.dialog`, `app.sketcher`, `app.sim`, `app.claude`, `app.live` (WebSocket: `live.solve(payload)`,
`live.on(type, fn)`), `app.sel` (general selection `[{hit, ref}]`), `app.field` (active dialog selection box),
`app.refFromHit(hit)`, `app.hitFromRef(ref)`, `app.buildToolbar()`, `app.on('state'|'selection', fn)`.
Helpers in `ui.js`: `el(tag, props, children)`, `menu(anchor, items)`, `modal(title, build)`, `promptModal`, `toast`, `fmt`.
Icons: `icons.js icon(name)` (add new ones there).  Styling: CSS variables in `css/style.css` (light + dark themes).

`app.viewport` (viewport.js `Viewport`, three.js, orthographic turntable camera, Z up):
* `scene`, `groups.{bodies,sketches,planes,hl,extra,debug}` (THREE.Group), `requestRender()`, `invalidatePick()`
* camera: `yaw`, `pitch`, `zoom` (px per mm), `target`; `setView(name|{dir})`, `lookAtPlane(plane)`, `fit()`, `basis()`
* coordinates: `screenToPlane(x, y, plane) → [u,v]`, `planeToWorld(plane,u,v)`, `planeToScreen(plane,u,v) → [x,y]`,
  `worldToScreen(p) → [x,y]`, `planeMatrix(plane)`; x,y are CSS pixels relative to the canvas (`#gl`); `w`,`h` canvas size
* picking (GPU id buffer): `pick(x, y, allowKinds?) → hit|null`, hits are `{kind:'face'|'edge'|'vertex', body, index}`,
  `{kind:'region', sketch, key}`, `{kind:'skedge'|'skpoint', sketch, id}`, `{kind:'plane'|'axis', id}`
* highlights: `setSelected(hits)`, `setExternalHover(hit)`
* tools: `setTool({cursor, pointerdown(e,p), pointermove(e,p), pointerup(e,p), dblclick(e,p)})` — the tool gets left-button
  events first (`p = {x,y}`; return true from pointerdown to capture the drag); right-drag orbit, middle-drag pan and wheel
  zoom keep working.  `setTool(null)` restores normal selection.
* `hiddenSketchOverride = fid` hides the viewport's own drawing of one sketch (the sketcher draws the one being edited);
  call `viewport.sync(app.state)` after changing it.  `onRender` hook: `app.onRender` is called after every frame (use it to
  reposition HTML overlays placed in `#overlay`).
* display: `setDisplayMode('shaded-edges'|'shaded'|'hidden'|'wire'|'translucent')` (kept in localStorage), `setSection(plane|null)`.
  Construction planes: `planeShown(id)`; visibility is per plane in `state.doc.plane_vis` (op `set_plane_visible`, `P` /
  `app.togglePlanes()` switches them all), `setShowPlanes(false)` is a temporary master switch (used for renders), and
  planes are never drawn while a sketch is open.  Parts are drawn matte with B-rep edges plus a one-pixel silhouette
  outline (back faces pushed out in screen space), so curved faces have a contour.
* `capture(opts) → PNG data URL`.

`app.handles` (handles.js): drag arrows for the feature being edited.  A feature reports
`info.handles = [{param, origin, dir, scale?, min?}]`; the engine adds the parameter's current `value`; the arrow is drawn at
`origin + dir * value * scale` and dragging it calls `app.dialog.setParam(param, "<n> mm")` (live update).  The viewport
offers left-button events to the handles first, then to the active tool.

## Tabs, units, documents (added 2026-12-05)
* **Tabs**: a document holds several tabs, Part Studios and Assemblies (`doc.tabs`, shown in the bar at the bottom).
  The Part Studio that is loaded keeps its content (`features`, `variables`, `rollback`, `bodies`, `studies`, ...,
  see `STUDIO_KEYS` in `anvil/document.py`) at the top level of the document, every other one in its tab's `content`;
  `data["studio"]` is the loaded Part Studio, `data["active"]` the tab showing.  So everything that works on "the
  model" is unchanged.  State: `state.tabs = [{id, type, name}]`, `state.active`, `state.studio`.  Ops: `add_tab{type:
  partstudio|assembly, name?}`, `activate_tab{id}`, `rename_tab{id, name}`, `duplicate_tab{id}`, `delete_tab{id}`,
  `move_tab{id, index}`.  Server: `session.studio_state(tab_id, doc=None)` regenerates any Part Studio (each has its own
  engine cache), also of another document file.  `GET /api/studios?doc=<path>` lists Part Studios with their parts.
* **Assemblies**: while an Assembly tab shows, `app.mode === 'asm'`; the server merges `anvil.assembly.snapshot()` into
  the state (`state.bodies` are then part instances, each with a row-major `matrix`; the viewport applies it:
  `viewport.setBodyMatrix(id, m16)` moves one without a round trip) and routes every `asm_*` op to
  `anvil.assembly.op()`.  UI hooks: `web/js/assembly.js`.  See `docs/assembly.md`.
* `POST /api/assembly` is the assembly's live channel (drag, drive a mate, sources, interference, mass, export; no
  document change).  `POST /api/claude/warm {model?}` starts the in-app Claude process ahead of the first message.
* **Drawings**: a third tab type (`drawing`, `app.mode === 'dwg'`); the server merges `anvil.drawing.snapshot()` into the
  state (`state.drawing`) and routes `dwg_*` ops to `anvil.drawing.op()`; live requests and exports go through
  `POST /api/drawing`.  UI: `web/js/drawing.js` draws the sheet in `#sheet`, which covers the 3D view.  `docs/drawing.md`.
  `app.ws` is the workspace object of the showing tab (assembly or drawing, null in a Part Studio).
* **Configurations**: a Part Studio's `configs = {rows, cols, values, active}` (see `anvil/document.py`); ops
  `config_add{name?, copy_of?}`, `config_activate / config_rename / config_delete {id}`, `config_add_col {kind:
  variable|param|suppress, name | feature, param?}`, `config_remove_col {key}`, `config_set {id, key, value}`.  The state's
  `doc.features` / `variables` are as the active configuration sees them (`Document.effective`), and edits of a configured
  value go to the configuration that is showing.  `session.studio_state(tab, doc, config)` reaches any configuration.
* Other ops added: `set_view {name, view | null}` (named views), `set_plane_visible`, `set_units`.  Body `kind` is
  `solid | surface | curve | composite` (the parts list groups them).  Sheet metal: `docs/sheetmetal.md`.
* **Derive** (`anvil/features/derive.py`): parts from another Part Studio or document; a feature that depends on
  something outside the feature list gives the engine a `fn.cache_token(feature, doc)` for its cache key.
* **Units**: `doc.units` is `mm | cm | m | in | ft` (op `set_units{units}`, `state.units`).  A bare number in a length
  is read in the document unit (`anvil/units.py`: the unit travels with the variables under `UNIT_KEY`); changing the
  unit first writes the old unit next to every bare length, so nothing moves.  New features get their defaults in the
  document unit.  UI: `app.fmtLen(mm)`.
* **Documents page** (`app.documents()`, the logo, Ctrl+O): `GET /api/docs` (name, path, mtime, units, tab counts,
  thumbnail URL), `POST /api/docs/manage {action: rename|duplicate|delete, path, name?}` (delete moves to
  `<documents>/.trash`), thumbnails in `<documents>/.thumbs` (`POST /api/thumb {png}` from the UI a few seconds after a
  change).  Dropping STEP / IGES / STL files on the window imports them.
* **Shortcuts** (`web/js/keys.js`, `app.keys`): one table of commands per context (`any`, `model`, `sketch`,
  `assembly`), defaults in `registerCommands()` in main.js, `SKETCH_SHORTCUTS` in sketcher.js and `ASSEMBLY_SHORTCUTS`
  in assembly.js; the Shortcuts dialog (`Shift+/`) edits them (kept in localStorage `anvil-shortcuts`).
  `app.keys.lookup(e, context)` gives the command id for a key event.

Toolbar: `TOOLBAR` in main.js lists features, separators and drop-downs (`{menu, icon, items}`); feature types that are
not listed appear under **More**.  The tools sit in their own row (`#ribbon > #toolbar`) under the title bar.

## Testing the UI
`tools/browser.py` drives a headless Chrome over the DevTools protocol (no extra dependencies):
```python
from tools.browser import Browser      # the browser closes with the script (also on a crash); `with Browser() as b:` works too
b = Browser(); b.goto("http://127.0.0.1:8150/"); b.wait("!!(window.app && app.state)")
b.click(700, 400); b.drag(600, 400, 700, 450); b.key("Escape"); b.type("12.5"); b.wheel(700, 400, -300)
print(b.js("app.state.bodies.length")); b.shot("/path/shot.png"); print(b.logs); b.close()
```
Page coordinates: the canvas starts at about x=264 (left panel), y=78 (title bar + tool row); read it from `document.getElementById('gl').getBoundingClientRect()` rather than hard-coding it.  Look at your screenshots (Read the PNG).
`examples/demo_bracket.py [url]` builds a demo part through the API.  Unit tests: `.venv/bin/python -m pytest tests -q`.
The machine is shared with other heavy jobs right now, so timings can be noisy.
