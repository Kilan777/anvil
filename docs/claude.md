# Claude in Anvil

Claude can do what you can do in Anvil: draw sketches, add and edit features, change variables, pick geometry (by
meaning, since it cannot click), measure, look at renders, run simulations and export. There are two ways in:

* **the Claude panel** inside the Anvil window, and
* **any Claude Code session**, through Anvil's MCP server.

Both use the same tools and the same HTTP API as the UI, so an open Anvil window follows along live and every change
Claude makes is an ordinary undo step.

## The panel

Press **C** (or the *Claude* button, top right; also "Ask Claude" in the search palette).

* Type what you want; **Enter** sends, **Shift+Enter** makes a new line, **Esc** leaves the box.
* **Select first to point at things.** Whatever is selected in the viewport appears as chips above the box and is sent
  as context, so "make this hole 14 mm", "add two M4 holes on this face" or "fillet these edges" work. Claude
  is told what each item is and which feature made it.
* While Claude works the send button becomes **Stop** (it takes effect at once; what was already built stays, undo
  takes it back). Tool calls show as one line each ("add extrude “Plate” → f2 ok"), from the moment Claude starts
  writing them; a batch lists its steps as they are written, and the model in the viewport follows step by step.
  Click a line for the exact input and answer. Renders Claude looked at are shown inline (click to open).
* The **model picker** in the panel's title bar (kept per browser):

  | Choice | Runs | For |
  |---|---|---|
  | Fast | `claude-haiku-5-5`, effort low | simple, clearly worded changes; the cheapest |
  | **Balanced** (default) | `claude-sonnet-5-5`, effort low | everyday modelling; as quick as Fast on the measured prompts |
  | Best | `claude-opus-5-5`, effort medium | hard geometry, design judgement, simulations; about twice the wait |

* **+** starts a new conversation. Conversations are kept per document (in `~/.anvil/chats/`) and continue across
  reloads and restarts.
* An open feature dialog is accepted when you send; finish a sketch you are editing first.

The panel runs the Claude Code CLI on this machine with only the Anvil tools allowed (no shell, no file access), so it
needs Claude Code installed and signed in. Settings (environment of the Anvil server):

| Variable | Meaning |
|---|---|
| `ANVIL_CLAUDE_MODEL` | the default choice: `fast`, `balanced`, `best`, or any model name, optionally with an effort (`claude-fable-5-2@high`); a model name appears as a fourth entry in the picker |
| `ANVIL_CLAUDE_EFFORT` | effort for a model name given without one |
| `ANVIL_CLAUDE_BIN` | path to `claude` |
| `ANVIL_CHATS` | where transcripts go (default `~/.anvil/chats`) |
| `ANVIL_CLAUDE_IDLE` | seconds an unused Claude process is kept (default 900) |
| `ANVIL_CLAUDE_USER_SETTINGS=1` | load your Claude Code user settings (hooks, plugins) into the panel's sessions; off by default, see Speed |
| `ANVIL_CLAUDE_TRACE=<file>` | write every line to and from the CLI with a timestamp, and `<file>.tools` with each tool call's time and HTTP requests |

## From Claude Code (MCP)

Register the server once (user scope makes it available in every project):

```
claude mcp add --scope user anvil -- ~/anvil/.venv/bin/anvil-mcp
```

It talks to the Anvil server at `http://127.0.0.1:8150` (override with `-e ANVIL_URL=http://127.0.0.1:8151` before the
`--`, or `--url ...` after the script path). If no server is running there it starts one in the background
(`python -m anvil --no-browser`, log in `~/.anvil/server-<port>.log`), so Claude can always work; open
http://127.0.0.1:8150 to watch. The server process itself starts in about half a second (it loads no CAD kernel;
nearly all of that is the MCP library). Then just ask, in any session:

> Model a 60 x 40 x 6 mm plate with four M4 clearance holes 8 mm in from the corners and 3 mm fillets on the vertical
> edges, render it and tell me the volume.

One-off, without registering:

```
claude -p "…" --mcp-config '{"mcpServers":{"anvil":{"command":"~/anvil/.venv/bin/python","args":["~/anvil/anvil/mcp_server.py"]}}}' --allowedTools mcp__anvil
```

## Tools

| Tool | What it does |
|---|---|
| `anvil_overview()` | variables, features (status + parameters), parts (volume, size), feature types |
| `anvil_feature_help(type, topic)` | parameter spec + worked examples of a feature type; topics `guide` (the modelling guide plus one line per feature type with its parameters), `references`, `queries`, `sketch`, `expressions`, `studies`, `assembly`, `custom`, `materials`, `hole_sizes` |
| `anvil_get_feature(id)` | full parameters; for a sketch every point, curve, region and dimension id |
| `anvil_sketch(plane, shapes, name)` | a fully constrained sketch from shapes (rect, circle, point(s), grid, bolt_circle, polyline, line, polygon, slot, arc, spline); `sketch_id` + `dimensions` / `shapes` edits one |
| `anvil_add_feature(type, params, name)` | add a feature; answers with status and the change in the parts. A failing feature is removed again; a hole that would miss the part is drilled the other way |
| `anvil_update_feature(id, params, name, suppressed)` · `anvil_delete_feature(id)` | edit / remove |
| `anvil_set_variable(name, expr)` | create / change a `#variable` |
| `anvil_batch(ops)` | several steps in one call (a whole build: variables, sketch, solid, holes, fillets); `"$1"` is the id made by step 1 |
| `anvil_undo(steps, redo)` | undo / redo |
| `anvil_query(q)` | find faces / edges / vertices / parts by meaning; prints handles and sketch frames |
| `anvil_measure(refs)` · `anvil_mass_properties(body, material)` | sizes, distances, angles · volume, mass, centre of mass |
| `anvil_render(view, views, highlight, box, study, field)` | a PNG Claude sees (one view or several tiled); takes seconds, so it is for when a look is needed |
| `anvil_set_part(id, name, material, color, visible)` | part properties |
| `anvil_export(format, bodies, path)` | STEP, STL, 3MF, BREP |
| `anvil_new(name)` · `anvil_open(path)` · `anvil_documents()` | documents |
| `anvil_study(study, id)` · `anvil_run_study(id)` | create / run a simulation and get its summary |
| `anvil_custom_feature(name, source)` | write a new feature type in Python and load it |
| `anvil_assembly(show, assembly, instance)` | an assembly as text: `summary` (instances with positions and freedom, mates with status and free values), `interference`, `mass`, `bom`, `faces` (the faces / edges of one instance, in assembly coordinates) |
| `anvil_insert(parts, assembly, at, fixed, config)` | instances of parts (ids or names; `ps2:f2` from another Part Studio) or of an Assembly tab (a sub-assembly); makes and shows the Assembly tab when there is none |
| `anvil_mate(type, a, b, id, flip, offset, limits, value, name, suppressed, delete)` | add a mate between two connectors, edit one, move it to a value, delete it |
| `anvil_op(op, args)` | rare operations (reorder, roll back, rename, versions) and the remaining `asm_*` operations (fix, move, delete, group, relations, patterns, Replicate, connectors, positions) |

Answers are short text made for a model: `f2 extrude "Plate": ok`, then what changed (`~ f2 "Part 1": volume 14400 →
14018.296 mm³ (-381.704), size 60 x 40 x 6 mm`). Mistakes come back as explanations, not stack traces: an unknown
parameter lists the valid ones, a misspelt query filter says which filters exist, a failed feature is rolled back
with the kernel's reason.

Nothing about the feature set is typed into the tools or the prompt: the list of feature types in `anvil_overview`,
the one-line parameter reference in the guide and in the panel's system prompt (`mcp_server.feature_reference`), and
the parameter checks all read `/api/defs` (the registry), so a new or custom feature type is known to Claude as soon
as the server knows it. The document's units are shown in the summary; tool answers stay in mm.

### References
Wherever a parameter takes geometry, Claude passes short strings or queries (the server stores real references):

```
"top" "front" "right"      standard planes          "x" "y" "z"        axes
"f3"                       a sketch / part / plane   "f3:points"        the free points of sketch f3
"f3:p1"  "f3:l2"           one sketch entity         "f3:region:KEY"    one region of a sketch
"face:f2:4" "edge:f2:7"    handles from anvil_query (stored as persistent references)
{"kind":"edge","parallel":"z","convexity":"convex"}     a query, re-evaluated on every rebuild
```

### Assemblies
```
anvil_insert(["f1"], fixed=True)            anvil_insert(["f3", "Bracket"])          → instances i1, i2, i3 in asm1
anvil_mate("revolute", {"inst": "i2", "face": {"type": "cylinder"}},                  the pin's axis ...
                       {"inst": "i1", "edge": {"type": "circle", "at": "max z"}})     ... on the top rim of the hole
anvil_mate("fastened", {"inst": "i3", "face": {"normal": "-z"}}, {"inst": "i1", "face": {"normal": "+z"}}, flip=True)
anvil_mate(id="m4", value="45 deg")         anvil_assembly(show="interference")
```
A connector names geometry of an instance's part by queries in the part's own coordinates (the server resolves them
once and stores persistent references, `anvil/assembly/connectors.py`), or is `"origin"` / `"top"` / `"front"` /
`"right"` / an explicit connector's id. Every answer is the assembly as text: one line per instance (`i2 "Pin <1>" part
f3 of ps1 — 1 DOF — at (-65, 0, -9), turned 45° about (0, 0, 1)`) and per mate (`m4 revolute "Revolute 1": i2 cylinder
face → i1 edge, rz 45° — ok`), so positions and mate status are checked without a render. The same text (shortened to
24 rows per list) follows the line `Open tab: …` in the document summary of every message while an Assembly tab shows
(`anvil.assembly.claude_summary`, read by `claude_bridge._doc_text` and by `anvil_overview`).

### Sketch shapes
```
anvil_sketch("top", [{"rect": {"w": "#len", "h": 40}}, {"circle": {"d": 10}}], name="Profile")
anvil_sketch({"kind":"face","normal":"+z","at":"max z"}, [{"grid": {"nx": 2, "ny": 2, "dx": "#len - 16", "dy": 24}}])
```
`anvil/sketch_macros.py` turns shapes into entities + constraints (pure Python, `build(shapes, variables)`); every
shape is emitted fully constrained (solver dof 0) with real dimensions holding the expressions, so the sketch stays
parametric and opens in the sketcher like a hand-drawn one.

## Examples of what to ask
* "Insert the pin and the plate into an assembly and put the pin in the hole with a revolute mate." (8 s with
  Balanced on 2026-12-05: two inserts, one mate; the pin's axis ended on the hole's, checked from the document.)
* "Sit the block flat on the plate at the far corner from the hole, fixed to it. Does anything interfere?" (15 s)
* "Turn the pin to 60 degrees and limit that mate to plus/minus 90." (4 s)
* "Make a 60 x 40 x 6 mm plate with four M4 clearance holes."
* (a face selected) "Add two M4 clearance holes on this face."
* "How heavy is this in PETG? And in aluminium?"
* "Make the plate 80 mm long." / "Put the wall thickness in a variable."
* "Fix the left face, push 50 N down on the tip and tell me the factor of safety."
* "Export the bracket as STEP to ~/Desktop."
* "Write a feature that puts a countersunk boss at each sketch point."

## Speed
What a message costs, measured on this machine on 2026-12-05 with `ANVIL_CLAUDE_TRACE` (a 60 × 40 × 6 plate with
four M4 holes, Balanced):

| Step | Seconds |
|---|---|
| message → the CLI has it (process already running) | 0.03 to 0.06 |
| first model request until the tool call starts to arrive | 0.5 to 0.7 |
| Claude writes the batch (about 300 tokens; the row and its steps show meanwhile) | 1.2 |
| the batch runs: 4 operations, 12 HTTP requests to the Anvil server | 0.15 to 0.35 (0.6 with a window redrawing each step) |
| second model request: the short answer (arrives in one piece) | 1.0 to 1.7 |

So the time is the model's: two round trips and the tokens it writes. The tools themselves are a few milliseconds
per request. What keeps it short:

* **One process per conversation.** Starting `claude` for every message put 1.4 to 4.6 s before the first sign of
  activity (2.5 s to the CLI's init event in the traced run), and waiting for it to exit held the end of the turn
  back another 0.8 s. The process is now started when the panel opens (`POST /api/claude/warm`; opening the history
  does it too) and fed one JSON line per message. Sent with no process ready, a message waits about 0.8 s for it.
* **A lean start**: its own system prompt (the Anvil guide + the feature reference) instead of Claude Code's coding
  prompt, no built-in tools, and no user settings, so none of your Claude Code hooks, plugins or other MCP servers
  load or run (the hooks cost about 0.1 s on every tool call). Set `ANVIL_CLAUDE_USER_SETTINGS=1` if you want your
  hooks to see these sessions.
* **No look-ups**: every message carries the document summary (the open tab; variables, features with parameters,
  parts; in an assembly its instances and mates) and the
  selection, and the system prompt lists every feature type with its parameters, so the usual first calls
  (`anvil_overview`, the guide, `anvil_feature_help`) are not needed. When the document is as Claude left it, the
  summary is replaced by one line.
* **One batch, no routine render**: the prompt asks for a whole build in one `anvil_batch` and for a render only
  when a look is needed. A render is 0.1 to 1 s once the headless browser is up, about 1.7 s the first time, plus
  the extra model round trip it causes.
* **Model and effort**: see the picker above. Wall time in seconds for one run each, process warm (`fable` = the
  earlier default; every run built the right geometry):

  | Prompt | haiku-5-5 low | sonnet-5-5 low | sonnet-5-5 medium | opus-5-5 low | opus-5-5 medium | fable-5-2 low | fable-5-2 high |
  |---|---|---|---|---|---|---|---|
  | 60 × 40 × 6 plate, four M4 holes | 3.1 | 3.5 | 3.1 | 4.7 | 5.0 | 5.2 | 5.3 |
  | fillet the outside vertical edges 3 mm | 1.9 | 2.0 | 2.0 | 2.7 | 2.5 | 3.1 | 4.9 |
  | how heavy is this in PETG? | 1.7 | 1.6 | 1.7 | 1.9 | 2.2 | 2.4 | 1.9 |

  In these runs only Opus and Fable pointed out that an M3 nut leaves almost no wall in a 6 mm plate edge (every one
  of their runs did; none of the twelve Haiku and Sonnet runs); the others cut the slots as asked. That is the
  difference "Best" buys. (The guide has since gained a line about checking a nut against the wall around it; with it
  Balanced said so in two runs of two.)

To measure again: start the server with `ANVIL_CLAUDE_TRACE=/tmp/claude.trace`, send messages, and read the two files
(each CLI event and each tool call with a timestamp).

## How it is put together
| File | Role |
|---|---|
| `anvil/mcp_server.py` | the MCP server (stdio); the tools, reference shorthand, reports, and the texts built from the definitions (`overview_text`, `feature_reference`). Imports the MCP library and httpx only when it serves |
| `anvil/sketch_macros.py` | shapes → fully constrained sketch |
| `anvil/claude_prompt.md` | what Claude knows about modelling in Anvil (the panel's system prompt; `anvil_feature_help(topic="guide")`, MCP prompt `anvil_guide`, resource `anvil://guide`) |
| `anvil/claude_bridge.py` | the panel's back end: keeps one `claude -p --input-format stream-json --output-format stream-json` process per conversation, writes the context block, turns the CLI's events into WebSocket messages `{type:"claude", event: user\|text\|status\|tool\|tool_result\|done\|error\|reset}`, interrupts on Stop, keeps transcripts and the CLI session id per document (`--resume` after a restart or a model change) |
| `anvil/headless.py` | one persistent headless Chrome (`/?headless=1`) that renders when asked, so Claude's pictures never move your camera |
| `web/js/claude.js`, `web/css/claude.css` | the panel |
| `anvil/assembly/tools.py` | `describe()`, `claude_summary()`, `find()`: the assembly texts and the per-instance geometry list the assembly tools print |
| `tests/test_mcp.py` | sketch macro tests, helper tests, the bridge against a stand-in CLI (process reuse, Stop, resume), and MCP smoke tests against a test server (modelling; `test_mcp_assembly_tools`: insert, mate by queries, value, checks) |

Server endpoints used by the panel: `POST /api/claude/send {text, selection:[{ref,label}], model?}`,
`POST /api/claude/warm {model?}` (start the conversation's process now), `POST /api/claude/stop`,
`GET /api/claude/history` (also returns the picker's `models` and the current `model`), `POST /api/claude/reset`,
`GET /api/claude/image/{chat}/{file}`.

## Limits
* The panel needs the Claude Code CLI; without it the panel says so and stays read-only.
* While the panel is in use one `claude` process (about 220 MB, plus 80 MB for its MCP server) stays running; it is
  stopped after 15 minutes without use and when the Anvil server exits.
* The answer text of the current models arrives in one piece at the end of the last request rather than word by
  word; the tool rows and the model are what move while you wait.
* The CLI records a conversation's system prompt when it starts (its `--system-prompt-snapshot` default), so feature
  types added later are in the prompt's feature list only for new conversations (`anvil_feature_help(type)`,
  `anvil_overview` and the parameter checks always know them).
* Renders take 0.1 to 1 s each (software WebGL in headless Chrome); the first one also starts the browser (about 1.7 s).
* Query handles (`face:f2:4`) are positions in the current model: after a change run the query again, or pass the
  query itself.
* In an assembly the selection is not passed on yet (the panel sends the Part Studio selection only), and
  `anvil_render` draws the tab that is showing.
* Claude edits the document that is open in the server. Two people (or two Claude sessions) driving one server at the
  same time share one document and one undo stack.
