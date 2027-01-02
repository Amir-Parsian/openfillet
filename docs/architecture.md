# Architecture

```
            ┌──────────────── FreeCAD GUI thread ────────────────┐
 user ─────▶│ CopilotPanel (Qt dock)                              │
            │   │ send() starts a worker thread                   │
            │   ▼                                                 │
            │ MainThreadExecutor ◀── tool calls / approval ──┐    │
            │   │ runs FreeCAD code here                     │    │
            └───┼────────────────────────────────────────────┼────┘
                ▼                                            │
          FreeCADContext ── transactions, recompute,         │
          (tools/fc.py)     rollback on invalid features     │
                                                             │
            ┌──────────── worker thread ─────────────────────┴───┐
            │ Agent.run()  (agent/agent.py)                      │
            │   loop: provider.generate() ─▶ tool calls ─▶ results│
            │   events ─▶ EventBridge (Qt signal) ─▶ panel        │
            └────────────────────┬───────────────────────────────┘
                                 ▼
                    Provider adapter (llm/)  ── HTTPS/SSE ──▶ LLM API
```

## Layers

| Layer | Depends on | Notes |
|---|---|---|
| `llm` | stdlib | Neutral `Message` model; one adapter per wire protocol; every request passes the consent gate for remote services (`consent.py`, see [addon-index.md](addon-index.md)) |
| `drawing2d` | stdlib | 2D geometry, DXF and SVG readers and writers (no FreeCAD) |
| `tools` | `llm.types`, `drawing2d`, `dynamics`, `cfd`, `cam`, `slicing`; `scene` (plots, pictures) and FreeCAD imported lazily | Registry, validation, FreeCAD tool modules |
| `dynamics` | stdlib | Rigid-body simulation: bodies, joints, springs, contact, the time stepper; assemblies as plain data in, reports out (no FreeCAD). Also the model as bodies and joints for the page's hands-on mode |
| `cfd` | stdlib | Flow analysis: fluids, the OpenFOAM case, finding and running OpenFOAM, reading its mesh and fields, forces and flows (no FreeCAD) |
| `cam` | stdlib | Feeds and speeds, G-code posting (per controller and per machine) and timing, the SVG preview, the material-removal simulation (no FreeCAD; the toolpaths come from FreeCAD's CAM workbench in `tools/cam_tools.py`); lathe programs, planned, posted and checked |
| `slicing` | stdlib; `desktop.freecad`'s path helpers | Finding and running an installed slicer, its profiles, 3MF writing, results and the estimate without a slicer (no FreeCAD) |
| `agent` | `llm`, `tools` | UI-agnostic loop with event callbacks and an executor hook |
| `scene` | `tools`, `dynamics`; FreeCAD imported lazily | The model as named triangles, colours, software renderer, PNG; the page's design tree and properties; the appearance library, environments and the picture renderer; the model read for hands-on mode |
| `gui` | everything; Qt | Panel, settings, commands; projects, ribbon, properties and search in the panel ([addon-panel.md](addon-panel.md)) |
| `web` | `agent`, `tools`; stdlib HTTP | Projects, uploads/downloads, chat over Server-Sent Events, the interface (HTML/JS), settings |
| `desktop` | stdlib; `config` for paths | The desktop app's launcher: finds FreeCAD, runs it as the engine, opens the window. Never imports FreeCAD |
| `bench` | `agent`, `tools`; FreeCAD imported lazily | Benchmark tasks, checks, measuring, runner, cassettes, reports |
| `mcp` | `agent` (context, prompt), `tools`; stdlib HTTP | MCP protocol, stdio transport, Streamable HTTP endpoint, `--connect` relay |
| `cli` | `agent`, `web`, `desktop`, `bench`, `mcp` | `app` (the default), headless runner, `explode`, `serve`, `bench`, `mcp` |

Only `gui` imports Qt, and nothing imports FreeCAD at module import time. So everything except the GUI
can be unit-tested with plain Python.

## Key design decisions

### The model decides, engines compute
OpenFillet is AI-powered, but the model does not do the arithmetic. It chooses an analysis, sets it up
through a tool and explains the result. The numbers come from a conventional computational engine that
runs on the user's machine and needs no network:

| Work | Engine | Code |
|---|---|---|
| Geometry, drawings, toolpaths | FreeCAD (OpenCascade, TechDraw, CAM) | `tools/`, `cam/` |
| Stress of one part or several, yielding, natural frequencies, buckling, vibration and shock, topology optimisation (FEM) | Gmsh and CalculiX, installed programs | `tools/fem.py`, `fem_assembly.py`, `vibration.py`, `topology.py` |
| Heat transfer (FEM) | Gmsh and CalculiX, installed programs | `tools/heat.py` |
| Flow around and through parts (CFD) | OpenFOAM, an installed program | `cfd/` |
| Rigid-body motion | the `dynamics` package, plain Python | `dynamics/` |
| Hands-on mode in the 3D view | its own rigid-body engine, plain JavaScript in the page | `web/static/physics.js` |
| Slicing | an installed slicer | `slicing/` |
| Hand calculations, standard sizes, cost, manufacturability, print plans | plain Python on tables with their sources | `tools/` |
| Rendered pictures, appearances and environments | plain Python (the app's 3D view draws the same in WebGL) | `scene/` |

Only the conversation with the model needs a network, and with a local model not even that. An analysis
OpenFillet does not have yet follows the same rules:

- **A solver computes it, not the model.** Plain Python where that is enough (as `dynamics` is), otherwise
  an established program the user installs (as CalculiX is), run by absolute path, without a shell and
  with a time limit. A tool never asks the language model for a number.
- **It works offline.** No analysis depends on a network service. The packages that compute (`tools`,
  `dynamics`, `cfd`, `cam`, `slicing`, `drawing2d`, `scene`) import no network module and nothing of `llm` but its
  message types; `tests/test_wiring.py` checks this.
- **A missing program is said, with how to install it.** If a tool gives an estimate in its place (as
  `slice_for_print` does without a slicer), the result calls it an estimate.
- **Everything between the programs is plain Python**: input files, result readers and checks, unit-tested
  without the programs.
- **An installed program is not trusted blindly** where a wrong build would go unnoticed: the flow solver
  must first get a flow with a known answer right (see [Flow analysis](#flow-analysis)).

### Zero dependencies
FreeCAD ships its own interpreter (AppImage, Windows installer, macOS bundle), and installing packages
into it is fragile. The HTTP client (`llm/http.py`) uses `urllib` and handles SSE streaming, retries with
back-off (honouring `retry-after` and `x-should-retry`), proxies via the standard environment variables,
custom CA bundles (`OPENFILLET_CA_BUNDLE`, or `certifi` if present; on macOS the system's own certificates
when Python has none) and cancellation. Cancelling closes
the socket from the UI thread.

### Append-only history with raw replay
`Agent.messages` is only ever appended to. Each assistant message keeps the provider's raw payload in
`Message.raw`. When the next request goes to the same provider, that payload is sent back unchanged. This
keeps:

- Anthropic thinking blocks and their signatures valid, and prompt caching effective (a top-level
  `cache_control` caches the growing conversation);
- Gemini thought signatures attached to function calls.

If you switch to a different provider mid-conversation, adapters rebuild the turn from the neutral
blocks (text plus tool calls) and drop provider-specific reasoning state.

### Context management: compaction as a view over the full log
`Agent.messages` stays the complete log: the transcript, saving and loading, and export all use it. What
a request sends is a *request view* (`agent/compaction.py`), built from the log and a persisted
`Checkpoint`:

```
view = build_view(messages, checkpoint, provider.detach)
checkpoint = {summary, upto, images_upto, context_upto, results_upto, raw_from}
```

- messages before `upto` are replaced by `summary`, which leads the first kept user message as a
  `<conversation_summary>` block. `upto` is always a turn boundary, so a tool call is never separated
  from its result (`is_cut`);
- images before `images_upto` become `[screenshot removed to save context]`, `<freecad_context>` blocks
  before `context_upto` are dropped, and tool results before `results_upto` are shortened to a head and
  tail with `[shortened: ...]`;
- assistant messages before `raw_from` are *detached* (`Provider.detach`): by default they lose
  `Message.raw` and are rebuilt from neutral blocks without reasoning. Gemini keeps them unchanged, because
  thought signatures are not tied to the history before them and Gemini requires them on the current
  turn's function calls;
- a final pass (`pair_tool_calls`) answers any unanswered tool call and drops results without a call, so
  even a damaged log produces a valid request.

**Why a checkpoint instead of recomputing the view per request.** Providers bind state to the exact
history. Prompt caches match on prefixes, and an Anthropic thinking block is only valid after the
unchanged history that produced it: replaying it after any edit to earlier messages is rejected. So the
checkpoint changes only in a *compaction event*, its boundaries only move forward, and between events the
view grows append-only, exactly like the uncompacted history. Each event detaches every assistant message
before it, which removes a leading run of thinking blocks; that is allowed, unlike removing blocks from the
middle. Unchanged messages in the view are the log's own objects, so their raw payloads replay as before.

**When it compacts.**

- *At turn start* (`MODE_AUTO`): the view is computed once per user turn, never between steps of a tool
  loop, so all steps share one stable prefix. If the estimated request passes `compact_threshold` (default
  70%) of the budget (the context window minus room for the reply), `compaction.plan` tries candidates
  cheapest first: screenshots, then document snapshots, then long tool results older than the last
  `keep_recent_turns` turns (default 6), then a summary of the turns before the last K (K = 6 down to 1).
  It takes the first candidate under the target (75% of the threshold, so the conversation can grow
  before the next event), skipping candidates that would not make the request smaller.
- *Reactive* (`MODE_REACTIVE`): when the provider answers with `ContextLengthError` anyway, the agent
  learns the real limit from the error (`parse_context_error`, or from the failed request's size),
  compacts everything before the current turn (and, if needed, the current turn's older results), and
  retries the step once. Only if that retry fails too does the user see the error.
- *Manual* (`MODE_MANUAL`): `Agent.compact()` (CLI `/compact`, panel ☰ menu, web project menu)
  summarizes the whole conversation so far.

Summaries come from one extra provider call without tools, on the current profile or the optional
`summary_profile`. The older turns are rendered as plain text (tool results and arguments clipped, images
and document snapshots left out) and summarized into a structured note; very long stretches are summarized
in chunks, each building on the previous summary. If summarizing fails, the cheaper strategies still apply.

**Estimating size without a tokenizer.** The provider's usage report for the previous request
(`input + cache read + cache write` tokens) is taken as its exact size; new messages are estimated at about
4 characters per token and a fixed 1,500 tokens per image. Candidate views are estimated the same way,
scaled by how far the estimate was off for the last request. The context window comes from the profile
(`Profile.context_window`, else the model name or preset, else 128k) and shrinks to the limit learned from
a `ContextLengthError`.

The agent reports compaction with `AgentEvent("status", {"state": "compacting"})` and
`AgentEvent("compacted", {...})`. Conversations are saved in session format 2 with the checkpoint in
`meta["checkpoint"]`; format 1 files still load.

### Cost control
`agent/usage.py` prices every model call (`CostMeter`, with prices from `llm/pricing.py`), keeps the
totals on disk (`UsageLedger`: per project in the web app) and checks the budgets before each model call;
the agent reports them in `usage` events (`cost`) and `budget` events. `agent/guard.py` is the loop guard:
after each step it compares the tool calls, their results and the document's fingerprint
(`FreeCADContext.document_fingerprint`) with the steps before, and either appends a nudge to the tool
results or ends the turn with status "loop" (`loop_guard` events). `agent/toolsets.py` is the lean
tool set (`load_tools`): opt-in, and used automatically when every tool definition would take more than
half of the profile's declared context window (a local model). Request bodies keep a stable prefix for prompt caching; Anthropic gets cache
breakpoints after the system prompt and at the end of the request. Measurements and numbers:
[cost.md](cost.md).

### Portable tool schemas
Tool schemas use only what every provider accepts: no type unions, no free-form objects (the registry
enforces this). Gemini gets an automatically reduced OpenAPI-subset copy. Arguments are validated and
leniently coerced before a tool runs: numeric strings, JSON-encoded arrays, a single value where a list
was expected, case-insensitive enums. Different models make different small mistakes, so this keeps
tools simple and models on track.

### User attachments (images and PDFs)
A user message can carry `ImageBlock`s and `DocumentBlock`s (PDF) before its text. `llm/attachments.py`
checks them (type from the file signature, bytes, pixels, PDF pages) and decides from the profile what a
model accepts (`Provider.supports_images` / `supports_documents`: options `vision` and `pdf`, else by
provider and model name). Front-ends refuse what the model cannot take with a message for the user; an
adapter that still meets one (a conversation continued on another model) sends a text note instead.
Compaction treats them like screenshots (`images_upto`). The web app stores them content-addressed in
`<project>/attachments/` (`web/attachments.py`); the page and the panel scale large images down before
upload, since the standard library cannot. See [attachments.md](attachments.md).

### Transactions and rollback
`FreeCADContext.invoke()` wraps every tool marked `mutates=True`:

1. snapshot invalid objects and visibility;
2. `doc.openTransaction("Copilot: <tool>")`;
3. run the tool and recompute;
4. if new objects are invalid or the tool raised, `abortTransaction()`, restore visibility and report the
   error to the model;
5. otherwise commit, and record the transaction for "Undo turn".

The model can therefore experiment safely, and the user gets one Ctrl+Z step per AI action.

A preview is the same with a different end: `FreeCADContext.preview(tool, args, look)` runs the tool and its checks,
calls `look` on the result and then always takes the rollback path of a failed tool, prepare step included. So it shows
exactly what the command will do. FreeCAD's assembly keeps pointers to the parts it last solved for its
own "undo solve", which a new joint triggers; after a rollback they can point at removed parts, so
`assembly_api.new_joint` clears them first.

One exception: FreeCAD 1.0 corrupts a document when an undo or redo step removes an object whose link
properties are set (an `App::Link`, an assembly joint), which is what undoing its creation and redoing its
removal do. The step stops half way, the freed object stays in the document's object list, and the next
recompute or close crashes. A step that changes a link is safe, and so is one that creates or removes an
object that links to nothing. So on FreeCAD < 1.1 a tool that creates or removes such objects takes two
undo steps:

- **Creating**: the tool creates the objects inside `ctx.link_creation_step(doc, tool)`, which commits them
  as an undo step of their own ("Copilot: add_part (prepare)"), and links them in its main transaction.
- **Removing**: the tool calls `ctx.link_removal_step(doc, tool, objects)` first, which empties their links
  in the "(prepare)" step, and removes them in its main transaction. `explode_assembly` (collapsing, and
  dropping the link of a part that left the assembly), `edit_part` with `remove` and `delete_objects` do.

Both must come before the tool changes anything else. `undo_turn` and `redo_turn` take both steps, the
`undo` tool undoes and redoes the pair as one step, and if the tool fails, `invoke()` undoes the prepare
step after aborting. The links in question are the single cross-document ones (`App::PropertyXLink`,
`App::PropertyXLinkSub`, `App::PropertyXLinkSubHidden`); lists of them and plain links are safe.

`tool` is the name of the tool that is running, also in a helper that another tool calls: `make_exploded`
takes it as an argument, because `create_drawing` makes an exploded copy too. What the tool's transaction
holds when the prepare step opens is rolled back. That is not always nothing, even though the tool has only
looked: FreeCAD 1.0 adds a shape cache (the hidden property `_Part_ShapeCache`) to a container whose shape
is read for the first time and records it, which would otherwise be a third undo step that nothing takes
back.

### Assemblies
`tools/assembly_tools.py` holds the assembly tools (`create_assembly`, `add_part`, `add_joint`,
`check_interference`, `bill_of_materials`, `edit_joint`), and `tools/assembly_motion.py` the motion study
and exploded views; the user guide is [assemblies.md](assemblies.md). FreeCAD's
Assembly workbench has no stable Python API: joints are Python feature objects from
`Mod/Assembly/JointObject.py`, and after 1.0 their references moved from the assembly
(`[assembly, ["Link001.Face3", ...]]`) to the part (`[link, ["Face3", ...]]`). Every call into the
workbench goes through the adapter `tools/assembly_api.py`, which builds references with FreeCAD's own
converter where it exists and reads both formats. Without the workbench (FreeCAD 0.21), an `App::Part`
stands in for the assembly and joints are refused.

Parts are `App::Link`s inside the assembly, so their shapes are in the assembly's coordinates.
`FreeCADContext.shape_of()` (used by `measure`, `get_topology` and the interference check) returns
links and objects in App::Part containers in document coordinates via `Part.getShape(root, "Sub.Path.")`;
other objects keep `obj.Shape` as before. `add_joint` checks the solved result itself (joint origins and
axes) besides the solver's return code, so a joint that conflicts with others is rolled back.

`motion_study` drives a joint with `assembly_api.JointDriver`: it turns the joint temporarily into a
Fixed joint whose first placement is detached and set to the target value, solves, and restores the
joint and all part placements afterwards. FreeCAD's simulation object needs the GUI, so it isn't used.
`explode_assembly` doesn't move the assembly's parts (the assembly solves on every recompute): it makes
an `App::Part` of links with the exploded placements, marked by an `ExplodedFrom` property, which the
assembly tools skip and drawings and screenshots use like any other object. `create_drawing` with
`exploded` draws the copy in its isometric view and keeps the trails (in view coordinates) in the
page's drawing settings for the built-in export. With `layout="board"` it makes a second copy of the
same kind (`ExplodedLayout = "board"`) with every leaf part, sub-assemblies opened up, turned flat and
placed in rows by the plain-Python planner (`flat_turn`, `board_plan`), on a plate marked `BoardFor`.
The plate is presentation only: `io_tools.exportable_objects` skips it, so exports, downloads and
checks never see it, and `scene.tessellate` adds it back for the 3D view and screenshots while its
layout is shown. The two copies and the assembly take turns being visible (`_show_copy`), and
`collapse` removes the copies. FreeCAD starts an undo step at the first change that is not a
`Visibility`, so the tools change what is shown last; then Undo also restores what was shown.
`openfillet explode` (`cli.cmd_explode`) and the chat's `/explode`, `/board` and `/assemble` run the
same tool through the ribbon's `prepare_command` and `execute_command`.

`simulate_dynamics` (`tools/dynamics_tools.py`, user guide [dynamics.md](dynamics.md)) reads the assembly
into plain data (each part's mass, centre of gravity and inertia, the points of each solid's surface, each
joint's point, axis, position and limits) and hands it to the `dynamics` package, which never sees
FreeCAD: `scenario.py` builds the simulation from that description and the tool's arguments and writes the
report, `engine.py` steps it, `collide.py` finds contacts between convex hulls, balls and circular edges.
The stepper works on positions: forces move the bodies, then joints and contacts put them back where they
may be, with the directions of those corrections taken at the start of the step (which is what keeps the
energy of a pendulum from drifting), and velocities follow from the change in position. A joint's locked
directions and its motor, stop, friction or stiff spring are solved together as one small system per
joint. The joints are gone over a few times per step. Where that leaves too much undone (a light part that
moves a heavy one), which the first steps of a run show, they are gone over until they agree, each new
guess mixed from the ones before it (Anderson acceleration). The tool changes nothing in the document; for
frames it places the parts and puts them back, like `motion_study`.

Gears, belts, racks and screws are equations between joint coordinates (`Coupling`), read from the same
rows `motion_study` builds (`assembly_motion.coupling_equations`); a screw's two coordinates come from a
measuring joint without locked directions between screw and nut. A coupling and the joints it reaches
are solved as one system (`_Group`), since they cannot agree one after the other; where the pitch radii
say where the teeth touch, the coupling acts as a pair of forces there instead of torques in the joints.
A world with couplings, mates or joints solved together is stepped with the usual sweeps and is not gone
over until it agrees: what those add up over a step is not among what that mixing carries along.
Before a run, `World.conflicts` looks for driven joints that the couplings leave no freedom (the rank of
the constraint rows in the bodies' velocities). Distance, parallel, perpendicular and angle joints are
`Mate`s: rows on a point of one body against a point, line or plane of the other. `loads.py` watches one
part during the run and writes what acted on it in one step, in the part's own coordinates, as
`part_loads` and as arguments for `analyze_stress`.

Hands-on mode (user guide [hands-on.md](hands-on.md)) uses a second, separate engine. `simulate_dynamics`
is for numbers: it refuses what it cannot simulate exactly, runs to the end and reports. Hands-on mode is
for feel: it has to answer the mouse within a frame, so it runs in the page (`web/static/physics.js`), and
it never refuses. `scene/handson.py` reads the document with the same code (`part_data`, `read_assembly`)
and `dynamics/handson.py` turns that into bodies: parts joined by fixed joints, and loose parts that lie in
another's outline, become one body; couplings are left out and said so in `notes`; parts without a
material get a default density. The two engines share the description of a model and the collision shapes
(`collide.py` computes the hulls the page uses), not their steppers. In the 3D view both move the parts
through the viewer's `setPoses`, as the playback of a `simulate_dynamics` run does, so only one of the
two is on at a time: opening a run's timeline leaves hands-on mode, and starting hands-on mode closes
the timeline.

`tools/assembly_import.py` holds `import_assembly`; the matching of identical solids (principal axes of
inertia, checked on the vertices) is plain Python in `tools/body_match.py`.

### Threading
FreeCAD isn't thread-safe. The agent runs in a worker thread so the UI stays responsive during network
calls. Every FreeCAD interaction (building the context, running tools, approval dialogs) goes through
`MainThreadExecutor.call()`, which posts the job to the Qt main thread and blocks the worker until it
finishes. UI updates travel the other way through a queued Qt signal (`EventBridge`).

### 2D drawings (DXF, SVG)
`drawing2d/` reads and writes DXF and SVG with the standard library, into one neutral entity model
(lines, counter-clockwise arcs, circles, elliptical arcs as conjugate diameters, clamped B-splines) in
millimetres with y up. `tools/io2d.py` converts between those entities and FreeCAD geometry. We don't use
FreeCAD's importers because they behave differently between versions: on FreeCAD 1.0 the C++
`Import.readDXF` fails headless, on newer versions it adds Draft layer objects to the document, and
Draft's `importSVG` places drawings differently on 1.0 and later. None of them give us layers, units
and sketch geometry consistently. Our own readers make the import identical in the panel, the CLI and
the web app, and the whole format layer is unit-tested without FreeCAD.

- **Import** joins end points within 0.01 mm exactly (lines move, arcs are refitted through the joined
  end points, spline end poles move), adds coincident constraints (up to 1000 curves; the solver is
  checked and the constraints dropped if it fails), and reports contours, gaps and the unit assumed.
  SVG parsing accepts only plain text entities (Illustrator declares some), never nested, parameter
  or external ones, so a hostile upload can't expand entities or read files. Both readers also bound
  their work: self-referencing blocks and `<use>` elements are skipped, and block and `<use>`
  expansion stops at a fixed limit, so an upload cannot stall the shared FreeCAD worker.
- **Export** maps edges into a view frame (z toward the viewer, y up) by projecting points on its
  axes, so circles stay circles. Projections rotate the shape so that frame is global XY, then use
  `TechDraw.projectEx` along +Z, whose output frame is fixed for that direction. DXF output is R12
  (`AC1009`) with `$INSUNITS = 4` because cutting software reads it most reliably; R12 has no ellipses
  or splines, so those become arcs (default) or polylines.

### Safety
- `run_python` is marked `risky`: the user approves each call, unless auto-approve is on or they chose
  "always allow in this chat".
- `export_file`, `export_2d` and `export_drawing` refuse to overwrite files unless the model sets
  `overwrite=true`.
- `delete_objects` refuses to delete objects that others depend on unless asked explicitly.
- The MCP server offers `run_python` only when the user turns it on (`--allow-python`, or *Offer
  run_python* in FreeCAD), because MCP clients approve tool calls in their own UI.
- A refusal, an output cut off at `max_tokens`, or a cancelled turn always leaves a valid history.
  Tool calls in a truncated response are answered with an error instead of being run.
- `slice_for_print` runs an installed slicer (`openfillet/slicing/`): only by absolute path, never from
  the projects or document folder, without a shell, with a fixed argument list and a time limit, and with
  every profile's `post_process` emptied. User text only picks a profile. See docs/printing.md.
- `analyze_flow` runs an installed OpenFOAM (`openfillet/cfd/openfoam.py`): its programs by absolute path
  or through the installation's own environment script, in a new temporary folder that is removed
  afterwards, with a time limit and a fixed argument list. Where a shell has to source the environment
  script, the program and its arguments are passed as positional parameters, never pasted into the command
  text. User text reaches the case only as numbers and as names from fixed lists. `keep_case` keeps the
  case in a new folder and never replaces one. See docs/cfd.md.
- `generate_toolpaths` runs no program: FreeCAD's CAM workbench computes the toolpaths in a hidden scratch
  document that is closed afterwards, and `openfillet/cam/gcode.py` writes the G-code. The file goes
  through `resolve_path` and replaces a file only with `overwrite`. A saved machine's own start and end
  lines are the only G-code that comes from text: `openfillet/cam/machine.py` takes them word by word from a
  list of what is allowed, when they are saved and each time the file is read. See docs/cam.md.
  `generate_lathe_program` does the same with its own planner and poster (`openfillet/cam/turning.py`, `lathe.py`).

### Holes and standard sizes
- `tools/standards.py` holds the size tables as plain data, with their sources: coarse pitch, tap drills,
  ISO 273 clearance fits, ISO 4762 counterbores and ISO 10642 countersinks. Tools look sizes up there
  instead of letting the model guess them. Other fastener features (standard parts, drawing callouts) are
  meant to share it.
- `hole` (`tools/hole_tools.py`) follows its target's workflow. Inside a Body it adds a sketch on the face
  with one fully constrained circle per position, plus a `PartDesign::Hole`. For a Part solid it revolves
  one tool solid per hole, fuses them into a hidden `HoleTools` feature and cuts that with `Part::Cut`. Both
  record the design intent as JSON in a `CopilotHoles` string property. `resolve_spec()` turns the
  arguments into dimensions without FreeCAD, so the rules are unit-tested.
- PartDesign Hole properties differ between releases: FreeCAD 1.0 says `ThreadSize = "M3"` with fits
  `Standard/Close/Wide`, later releases `"M3x0.5"` with `Medium/Fine/Coarse`. The tool sets each
  enumeration to the first matching value from `getEnumerationsOfProperty`, and optional properties
  through `_set_if`, so one code path covers 0.21, 1.0 and later.
- Positions must lie on the face, within 0.05 mm of its plane. Face names change after every feature,
  and projecting points onto whatever face a stale name now means would drill the wrong place silently.
- Results are checked. A hole that removes no material is an error (rolled back). The tool warns when it
  finds fewer new cylindrical faces of the drill radius than holes, when a head breaks out of the face,
  or when holes overlap.
- `thread` (`tools/thread_tools.py`) puts a screw or pipe thread on a cylindrical face: cosmetic by default
  (recorded as JSON in `CopilotThreads` for drawings and BOMs), or modeled. Modeled threads, from `thread`
  and from `hole`, are one helical sweep of a planar profile (`tools/thread_geometry.py`): the ridge of
  the mating bolt for internal threads, the groove of the mating nut for external ones, moved by the
  `clearance` for 3D printing. In a Body that is a `PartDesign::SubtractiveHelix`, otherwise a `Part::Cut`
  of a swept tool solid. The sweep's volume is known exactly (2π times the profile's first moment about
  the axis, per turn), so the FreeCAD solid is checked against it.

### Standard parts
- `tools/part_tables.py` holds the catalogue tables (screws, nuts, washers, pins, bearings, T-slot profiles)
  with their sources, and the rules that need no FreeCAD: designations, preferred lengths, involute tooth
  points, gear and rack phasing for `mesh_with`, and `fastener_stack`, which chooses the screw, washers and
  nut for one recorded hole and their depths along its axis. All of it is unit-tested; a pure-Python
  polygon test rolls meshing gear outlines against each other.
- `tools/standard_parts.py` builds the solids in a local frame (+Z is the part's axis) and registers
  `add_standard_part` and `fasten`. Parts are plain `Part::Feature`s carrying `Designation` and a
  `CopilotStandardPart` JSON record; `bom_rows` reads `Designation`.
- `fasten` reads `CopilotHoles` from the object and its history, checks each hole on the geometry (the
  axis is empty, material starts at the recorded seat) and measures the grip by intersecting a line just
  outside the hole wall with the solid. Fasteners are `App::Link`s to one hidden source per designation,
  all created in one `link_creation_step`, so FreeCAD < 1.1 gets a single prepare step. It finishes with
  `find_interferences`, discounting the overlap a tapped hole's thread engagement (or a heat-set
  insert's knurl) accounts for.
- Inch fasteners use the same part types: `part_tables` keys its inch tables by nominal size and turns
  a size into millimetres with `standards.nominal_diameter` / `pitch`, so `fastener_stack` and the
  builders do not care which system a size is in.
- `tools/print_pockets.py` registers `hardware_pocket`: one static tool solid per position (heat-set
  insert hole, nut trap hexagon with its clearance hole and slot, magnet pocket), cut with
  `PartDesign::Boolean` or `Part::Cut`, recorded as `CopilotPockets` (a separate property, so readers
  of `CopilotHoles` such as drawings never see pockets). `part_tables.pocket_spec` sizes the pockets and
  `pocket_stack` places the insert, nut, magnet and screw; `fasten` reads both records.

### Text and logos
`tools/text_tools.py` registers `add_text`; the user guide is [text.md](text.md). Text in a font file is
a Draft ShapeString (created with `draftobjects.shapestring.ShapeString` directly, so no GUI selection
or active document is involved) with `ScaleToSize` and `Justification`, so `Size` is the cap height and
the text stays aligned on its anchor when its `String` changes. It becomes the profile of a Pocket/Pad
in a Body, or of a `Part::Extrusion` cut from or fused to a Part solid. The single-stroke font
(`tools/hershey.py`, Hershey Simplex in .jhf form) and text wrapped around a cylinder are static tool
solids, cut or fused with `Part::Cut` / `Part::Fuse` or a `PartDesign::Boolean`. FreeCAD 1.0 moves a
Boolean's tool into the Body (Body coordinates) and later versions leave it outside (document
coordinates), so the tool's placement is set after `addObjects` from where it ended up. Font lookup
(`tools/fonts.py`) reads the `name` table of TrueType/OpenType files with `struct`. Glyphs a font lacks
are found by comparing each character's outline with the font's "missing glyph" box, because FreeType
draws that box instead of failing.

### Design variants
`tools/variant_tools.py` registers `run_variants`; the user guide is [variants.md](variants.md). The
variant table is a `Spreadsheet::Sheet` labelled `Variants` (names in column A, parameters in row 1,
values stored as text with a leading `'`). A run writes each variant's values into the aliased cells of
the parameter spreadsheet, recomputes, checks (`Shape.check` plus features newly in error) and measures
(the `mass_properties` tool's function, when every part has a material), exports with
`io_tools.export_objects` or `io2d.export_profile`, and puts the original cell contents back in a
`finally` block. All of it is one undo transaction; the tool is in the `variants` group, loaded on
request, and is marked destructive for MCP clients because it replaces its export files.

### Sheet metal
`tools/sheet_metal.py` plans a part from its JSON description (thickness, bend radius, K-factor or bend
table, base, flanges, hems, jogs, cutouts) without FreeCAD: each flat segment's outline and removed
regions in its own (u, v) coordinates, where it lies folded and flat, and each bend's zone and developed
strip. `tools/sheet_metal_tools.py` (`sheet_metal`, `export_flat_pattern`, `unfold_sheet_metal`) builds the
folded solid and the flat face from that plan and stores the description in `CopilotSheetMetal`, so an
edit regenerates both. `tools/sheet_metal_unfold.py` flattens a bent solid made elsewhere by walking the
sheet's skin from its largest flat face and unrolling each bend by its bend allowance; a solid that is
not a sheet of constant thickness is refused. The user guide is [sheet-metal.md](sheet-metal.md).

### Slicing for 3D printing
`tools/print_tools.py` registers `slice_for_print`: it meshes and orients the parts, writes a 3MF
(`slicing/threemf.py`, names, colours, materials, assemblies as multi-part objects) and slices it with an
installed slicer. `slicing/finder.py` finds PrusaSlicer, OrcaSlicer and its forks or CuraEngine (only by
absolute path); `slicing/profiles.py` flattens the slicer's bundled system profiles into one
configuration without any `post_process` step; `slicing/driver.py` plans the command line (unit-tested
without a slicer), runs it with a timeout and the web app's Stop, and `slicing/results.py` reads time,
filament and cost from the output. Without a slicer, `slicing/printers.py` gives the bed sizes and a rough
estimate. The user guide is [printing.md](printing.md).

The same module registers `plan_print` and `print_guidelines`, both read-only and both without FreeCAD
below the tool function. `tools/print_guide.py` holds the design rules of 3D printing: how each filament
prints, the design numbers for a process and nozzle, the slicer settings for a goal, and the rules as
sentences by topic. `tools/print_plan.py` plans a print on the model the manufacturing checks use
(`dfm.Model`): it estimates time and filament of every candidate orientation with
`slicing/results.rough_estimate`, picks one for the goal, decides supports and brim from the part, and
turns each underside that needs support into a design change with its saving. The numbers of the two
modules are the same ones, so a rule is written once. The user guide is [print-design.md](print-design.md).

### Materials and mass
`tools/material_library.py` is the data: the `Material` rows with their properties, notes and sources,
the categories, and the generator of the tables in materials.md (no FreeCAD, no other imports).
`tools/materials.py` holds the name lookup, unit helpers, the report behind `list_materials` and the code
that reads and writes an object's material. `tools/material_tools.py` registers `set_material`,
`list_materials` and `mass_properties`. The analyses take their numbers from the library, not from tables
of their own: `fatigue.PUBLISHED` (measured fatigue strengths) and `bolt_calc.TENSILE` are derived from
it. See [materials.md](materials.md) for the user-facing behaviour.

- **Lookup order:** an exact FreeCAD library name, a generic name (recorded as an assumption), a table
  name or alias, then a FreeCAD library name without its category or "Generic". Unknown names raise
  `ToolError` with the closest matches. The FreeCAD library (`Materials.MaterialManager()`, 1.0+) is
  read once per session and is simply absent on 0.21 and in unit tests.
- **Storage:** FreeCAD 1.0+ only persists *library* materials in `ShapeMaterial` (by UUID); a custom
  `Materials.Material` comes back as "Default" after reopening the file. So `ShapeMaterial` is used
  only for library materials whose density matches the table, and everything else goes into the
  `CopilotMaterial` / `CopilotDensity` properties, which take precedence when both exist.
- **Which material applies:** the object's own, else its Body's (PartDesign features), its linked
  object's (links) or its inputs' when they agree (fillet, cut Base, mirror, fuse, ...).
- **Counting:** `Walk` turns a requested object into instances (root object + subname path + leaf):
  containers recurse into visible children via `getSubObjects()`, links follow `LinkedObject` (each
  element of a link array is a separate path). `Part.getShape(root, subname, transform=True)`
  yields each instance's shape with link and App::Part placements applied; the root's own parent
  placements are added on top.
- **Maths:** per solid, `MatrixOfInertia` (unit density, mm^5, about the solid's centre of mass on the
  global axes) is scaled by density to kg*mm^2; tensors are combined with the parallel-axis theorem
  and diagonalised with a Jacobi solver in plain Python, so all of it is unit-tested without FreeCAD.

### Appearances, environments and rendered pictures
A look for show, kept apart from the engineering material. See [appearance.md](appearance.md) for the
user-facing behaviour. All of it is plain Python in `scene/` and tested without FreeCAD.

- **Data.** `scene/appearance_library.py` is the library: each `Appearance` is a colour, PBR-style
  numbers (metallic, roughness, clearcoat, emission, opacity) and an optional solid pattern with a second
  colour and a size in millimetres. `find_appearance` resolves names, aliases and near names, and raises
  `ToolError` with the closest ones. An object stores a small JSON spec (the name and the settings changed
  for it) in its `CopilotAppearance` property; `resolve` turns the spec and the object's colour into the
  `Surface` that is drawn. `scene/environment.py` holds `Environment` (backdrop, sky, up to three
  lights, ambient, camera light, `Ground`, shadows, exposure), the ten `PRESETS` and `build`, which
  validates the settings of `set_environment` on top of a preset or the current environment. The
  environment is stored as JSON in the document's `Meta` (a preset as its id), so it travels with the FCStd
  file. There is no description parser: the model reads the user's description and fills in the tool's
  parameters, as it does for every other tool.
- **One shading, two implementations.** `scene/shading.py` is the reference: linear light, a GGX
  highlight and a clearcoat, light from a sky gradient, a procedural reflection of the surroundings for
  metals, the patterns (functions of the point in millimetres over a fixed 256 × 256 noise table), a tone
  curve with a shoulder. `web/static/viewer.js` has the same in GLSL, with the same constants and the same
  noise table (generated by the same generator in `viewmath.js`; both sides' tests pin its bytes). The
  result is affine in the pattern's colour, which lets the Python renderer evaluate the lights once per
  normal and material and the pattern once per pixel.
- **The renderer** (`scene/render.py`, `render_image`): a G-buffer at twice the size (object, normal,
  depth), a shadow map from the first light with a blurred coverage mask for the floor's soft shadow, the
  floor at the model's lowest point fading into the backdrop, a mirrored pass for reflecting floors, and
  see-through parts composited over the picture in linear light. It has a size limit and a time limit
  (`RenderTimeout`), like `capture_view`'s renderer.
- **The 3D view** does the same passes in WebGL 1 without libraries: a depth pass into a packed RGBA
  shadow map, a blurred floor mask, a mirror pass into a texture, then the picture; see-through parts
  read a copy of the picture so far. In environments other than plain, edges and the grid are not drawn.
  Hands-on mode moves parts with a matrix per object (`u_model`): they are lit and cast shadows where
  they are drawn, keep their pattern where the document has them, and the environment's floor takes the
  place of hands-on mode's grid and flat shadows (`floorZ`, `floorBox`, `gridShown`).
  `tests/test_web_viewer.py` renders the same scene in a headless browser and with `render.py` and
  compares the colours on a lattice of points, so the two cannot drift apart unnoticed.
- **What shows where.** The scene payload (`/mesh`) carries each object's `surface` and the document's
  `environment`. FreeCAD's own 3D view gets the appearance's colour and transparency only (Coin has no
  pattern or environment), so in the add-on and over MCP the look shows in `render_image` pictures.

### Heat transfer
`tools/heat_tools.py` registers `analyze_heat` (user guide: [heat.md](heat.md)) and `tools/heat.py` holds
everything that needs no FreeCAD: the conditions, the CalculiX heat transfer deck (steady, or transient
with automatic time increments and results at 20 time points), and the heat accounting. It reuses the
stress analysis's mesh, program runner, plot and stored results (below). Heat loads, convection and
radiation are written as loads on element faces, which CalculiX integrates over curved faces; areas and
heat totals use the same three-point rule on the 6-node triangles, so a power in W is applied exactly
on curved faces too. The heat through a held face is CalculiX's reaction (`RFL`), which leaves out loads
applied to the held nodes themselves, so those are added back; heat in and out of a steady result must
agree within 1 % or the direct solver repeats the solve and the result is then refused. The summary is
stored in a hidden `CopilotHeat` property together with the conditions, which is what
`analyze_stress(heat_analysis=true)` reads: it writes the same conditions into its coupled
temperature-displacement step (`heat.Coupled`), so the stress mesh need not match the heat mesh.

### Stress analysis
`tools/fem_tools.py` registers `analyze_stress` and `stress_results`; the user guide is [fem.md](fem.md).
The checks on top of a static result (fatigue, fracture of brittle materials, mesh convergence) are in
`tools/fem_checks.py`, plain Python like the rest.
No FEM workbench objects are made: their API changed between FreeCAD 0.21, 1.0 and 1.1, and they would
show in the design tree, exports and mass properties. Instead the solid is exported as BREP, Gmsh (`.geo`
script, one physical surface per `FaceN`) writes a second-order tetrahedral mesh and CalculiX solves an
input deck written by `tools/fem.py`, which also reads the `.msh`, `.frd` and `.dat` files, so all of it
but the two programs is unit-tested without FreeCAD. Loads are consistent nodal forces; the support
reaction must balance them or the solve is repeated once and then refused. The summary is stored as JSON
in a hidden `CopilotStress` property with a fingerprint of the shape (volume, area, faces, size) to detect
stale results (`CopilotModes` for a modal analysis, a `*FREQUENCY` step read from the `.dat` eigenvalue
and effective-mass tables and one `.frd` block per mode). The plot is a `Scene` with per-triangle colour
bands (`scene/fem_plot.py`) drawn by the software renderer, with the legend and markers drawn on the
image. In the web app the tool also keeps the mesh boundary with a value per vertex in `ctx.state`
(`fem_view`, with the object's `geometry_key`); `GET /results` serves it while the key still matches, and
the viewer draws it with a banded shader in place of the part's surface, with a legend and a marker.

### Topology optimisation
`tools/topology_tools.py` registers `optimize_topology`; the user guide is [topology.md](topology.md). It
meshes the design space once with the stress analysis's functions and runs CalculiX some tens of times.
The method is in `tools/topology.py`, plain Python: SIMP densities on the elements, a sensitivity filter
that sets the smallest member, the optimality-criteria update, and the cut of the final shape from the
smoothed density (loose pieces dropped, the boundary smoothed without leaving the design space's faces).
The loop solves on linear tetrahedra with one material per density level and reads the elements' strain
energies; the design space and the result are each solved once with the stress analysis's own deck, and
the reported numbers come from those. The result is a `Mesh::Feature` in one undo step.

### Flow analysis
`tools/cfd_tools.py` registers `analyze_flow` and `flow_results`; the user guide is [cfd.md](cfd.md). Like
the stress analysis it makes no workbench objects and drives the programs itself: OpenFOAM's `blockMesh`,
`snappyHexMesh`, `checkMesh` and `simpleFoam`. The tool module only reads the part from FreeCAD (triangles
per face, the frame of the stream, a point inside the fluid); everything else is the `cfd` package, plain
Python that is unit-tested with a stand-in for the programs:
- `case.py` plans the mesh (a wind tunnel around a part, a box around a fluid volume) and writes every
  dictionary; `geometry.py` writes the surface as STL with one region per patch and the sharp edges to
  snap to, and turns a stream in any direction into the solver's frame (x downstream, z up, metres).
- `openfoam.py` finds an installation (on the PATH, a launcher, an environment script, programs with their
  settings beside them, the Windows MSYS build) and runs one program with a time limit and cancellation.
  Only the openfoam.com releases are driven; a Foundation release is recognised from its banner and refused
  with the reason.
- `selfcheck.py` does not take an installation's word for it: before the first analysis its `simpleFoam`
  solves slow flow along a square duct of box cells, where every cell's balance of pressure gradient and
  viscous forces is known exactly. A build that misses it by more than 5 % is refused. Checked once per
  installation and session; about a second. The check found conda-forge's openfoam 2412, which ran without
  an error and was far off, with a lopsided solution: that build transposes a temporary tensor field
  wrongly, as the momentum equation's viscous term does with the velocity gradient. `case.py`'s solver
  settings therefore keep the gradient (`cache { grad(U); }` in `fvSolution`), which is then not a
  temporary; the build passes and matches openfoam.com's v2412 digit for digit, and builds that were right
  give the numbers they gave (a turbulent passage within 0.001 %). The check runs with the same settings, so
  it remains the guard for the next build.
- `analysis.py` runs the solver in batches of 50 iterations. After each batch `results.py` reads the mesh
  and the fields and works out the force on the part or the pressures and flows at the openings; the run
  stops when the last three values agree within 1 %, at the iteration limit or at the time limit, and an
  unsettled flow is reported as an average with its variation.
- No OpenFOAM function objects are used: their dictionaries differ between releases, and one distribution's
  build fails on them. Forces (pressure and wall shear with the turbulent viscosity), y+ and opening flows
  are computed from `p`, `U`, `phi` and `nut`, which every release writes the same way. Readers keep
  points, labels and fields in `array`s, so a mesh of a million cells fits in memory.

The summary is stored as JSON in a hidden `CopilotFlow` property with the stress analysis's shape
fingerprint. The pictures (`scene/flow_plot.py`) are a cut through the cells, drawn as filled polygons with
direction arrows, or the wall faces as a `Scene` with colour bands; the web app's 3D view gets the wall
pressure through the same `fem_view` state and `GET /results` as a stress result.

### Saved studies and playback
`tools/studies.py` keeps a record of every successful run of a study tool (`STUDY_TOOLS`) as JSON in the
document's hidden `CopilotStudies` property: tool, arguments without their output paths, the result's
summary and key numbers, and a fingerprint of what it ran on (a solid's shape fingerprint and material; an
assembly's parts, placements, materials and joints), which is how the list says `stale`. Runs are recorded
where tools are invoked (`FreeCADContext.invoke`), so chat, ribbon commands and MCP all count.
`simulation_studies` lists, reruns (through the registry's normal validation and `ctx.invoke`, reporting
old and new key numbers), renames and deletes; it is one of the ribbon's `COMMAND_TOOLS`, so the page's
Simulations panel uses `POST /command` without a model service and each action is one version. The user
guide is [simulation-app.md](simulation-app.md).

For playback, `simulate_dynamics` ends in the web app with `simulation_view.keep_for_view`: per moving part
its centre of gravity and, per sample, where that point is and the part's rotation as a quaternion (at most
300 samples, fewer for many parts), the tool's CSV columns thinned to about 400 points for the chart, and
the events. It is kept in `ctx.state` with the assembly's fingerprint; `GET /simulation` serves it while
the fingerprint still matches (`ETag`, gzip) and `GET /simulation.csv` the full series. In the page,
`static/simmath.js` holds the arithmetic (slerp, pose matrices, chart scales and thinning; unit-tested with
node) and `static/simulation.js` the timeline, chart and panel. The viewer draws an object moved with a
`u_model` matrix per object (`setPoses`) in all its shaders, the picking pass included, and transforms
pick rays into the object's frame, so selection keeps naming faces of the model.

### Manufacturing cost
`tools/costing.py` holds the prices, rates and arithmetic (no FreeCAD, unit-tested); `tools/cost_tools.py`
registers `estimate_cost` and measures the part: volume, area and tight bounding box; for milling the setups
from `dfm.reachability` and `dfm.greedy_cover` (the ray-cast reach of `check_manufacturability`, without the
raw block's faces); for sheet metal the flat pattern of `sheet_metal` or `unfold_sheet_metal`
(`sheet_metal_tools.flat_source`), its edge lengths, contours and recorded bends. FDM reuses
`slicing.results.rough_estimate`. `estimate_assembly_cost` walks `assembly_tools.bom_rows` (which also hands
back each row's part object), estimates the made parts at quantity x batch and prices the standard parts
from their `CopilotStandardPart` data (`costing.bought_price`). Injection moulding measures the part with
the `dfm` model: projected area along the pull, `footprint`, the median of `wall_thickness`, and side actions
from `reachability` and `greedy_cover` over the faces the two mould halves miss. Turning describes each face
(its surface type, axis, outer-wire circles, edge keys) for `tools/turning.py`, which picks the axis that turns
the most surface and groups the other faces into features by shared edges (no FreeCAD, unit-tested); the
length and largest diameter come from the shape turned onto that axis. CAM: `openfillet/cam/gcode.py` posts and reads
G-code (with acceleration-aware timing), one entry of `DIALECTS` per controller; `openfillet/cam/machine.py` checks
the project's machines (`cnc-machines.json`, kept by `cnc_machine`) and turns one into overrides of its
controller's entry, T numbers, feed limits and a travel check; `openfillet/cam/preview.py` draws it as SVG and
`openfillet/cam/simulate.py` removes material on a height map to check it against the part; all four are pure
Python and testable without FreeCAD. Turning: `tools/lathe_tools.py` cuts the solid along its axis and reads the outline as
lines and arcs; `openfillet/cam/turning.py` plans the cuts on that profile (what a tool feeding towards the chuck reaches,
and the grooves below it), and `openfillet/cam/lathe.py` posts them, reads the program back and turns the stock on a
grid with it, also without FreeCAD. Milling adds drilling time from
`recognition_tools.recognize` and the hole and thread tools' records (`drawing_geometry.hole_metadata`); flat
plates are found from their faces (constant thickness, cut square); `shop_rates` keeps `shop-rates.json` in the
project folder, merged under each call's own rates; `slice_for_print` and `generate_toolpaths` leave their
times with `cost_tools.remember`, keyed by the part's shape. `tools/cost_report.py` turns
the results into quote sheets (Markdown, CSV); `bill_of_materials` takes its cost columns from
`estimate_assembly`. The user guide is [part-cost.md](part-cost.md).

## Desktop app

```
 openfillet (any Python 3.8+)                       FreeCAD, no GUI (the engine)
 desktop/launcher.py                                 freecadcmd desktop/engine_boot.py
   finds FreeCAD (desktop/freecad.py) ── starts ──▶    openfillet.cli: serve --managed
   holds the engine's stdin (lifeline)                  web/server.py on 127.0.0.1:<free port>
   restarts it if it crashes                            session token from $OPENFILLET_TOKEN
   opens the window (desktop/window.py)                      ▲
        │                                                    │ HTTP + SSE, session cookie
        ▼                                                    │
   pywebview window │ Chrome/Edge app window │ browser tab ──┘     the interface: web/static
```

The app is two processes. The **launcher** is ordinary Python and never imports FreeCAD; the
**engine** is FreeCAD without its GUI, running the web app's server ([below](#web-app)). The interface
is the same page the web app serves, so there is one UI to maintain.

- **Finding FreeCAD** (`desktop/freecad.py`). An `Engine` is a command that runs a script inside
  FreeCAD: `freecadcmd script.py`, `FreeCAD -c script.py` (the GUI program or an AppImage in console
  mode), or `python script.py` for a Python that can import FreeCAD. `candidates()` lists, in order,
  the engine that worked last time, programs on `PATH`, an importable FreeCAD or `$FREECAD_LIB`, and
  the usual installation places per platform. `--freecad` or `$OPENFILLET_FREECAD` narrow the search
  to one path. The launcher starts the candidates in turn and keeps the first whose server answers;
  that one is remembered in the user's cache folder (`~/.cache/openfillet/freecad.json`,
  `%LOCALAPPDATA%\openfillet\cache` on Windows, or `$OPENFILLET_CACHE`), never in the projects folder:
  a shared or downloaded projects folder must not choose the program that runs. Only absolute paths to
  existing programs are run; the `PATH` search skips relative entries and the projects folder, and the
  engine runs with its own program folder, not the projects folder, as its current folder.
- **Getting FreeCAD** (`desktop/install_freecad.py`). `openfillet install-freecad`, and the launcher
  when it finds no FreeCAD at a terminal, download FreeCAD's official release for the platform from
  FreeCAD's GitHub releases, check it against GitHub's SHA-256 digest and install it per user where
  `candidates()` looks (see [install.md](install.md)).
- **Starting it** (`desktop/engine.py`). FreeCAD runs `engine_boot.py`, which gets everything through
  the environment (`OPENFILLET_ROOT`, `OPENFILLET_ENGINE_ARGS`, `OPENFILLET_TOKEN`), calls
  `cli.main` and then leaves with `os._exit`, because `freecadcmd` would otherwise drop to its
  interactive prompt. The engine's output goes to `<projects>/.app/engine.log`; the end of it is
  shown when a start fails.
- **Headless commands** (`cli.run_in_freecad`). `chat`, `serve`, `bench` and `mcp` started in a Python
  that cannot import FreeCAD run again the same way, once their own checks of the command line and
  settings have passed (`cli.without_freecad`), so a mistake costs no FreeCAD start: the first candidate (the app's remembered engine
  first) runs `engine_boot.py` with the command line in `OPENFILLET_ENGINE_ARGS`. On POSIX the process
  `exec`s FreeCAD, so the client's stdin, stdout, stderr and process id carry straight through (MCP's
  stdio protocol needs nothing else); on Windows it waits and passes on the exit status. Outside FreeCAD
  every command defaults to the app's settings and projects (`config_path(standalone=True)`,
  `data_dir(standalone=True)`), handed to FreeCAD as `OPENFILLET_CONFIG` and `OPENFILLET_DATA`.
- **Lifetime.** The launcher holds the engine's standard input as a lifeline: when the pipe closes
  (the launcher stops it, or dies), the engine stops running turns, saves and exits, so FreeCAD
  never keeps running unseen. The engine also exits (code 0) on **Quit** in the page
  (`POST /api/quit`) and when the last page is closed: each page holds `GET /api/presence` open and
  says `POST /api/bye` when it unloads, and the engine stops once a page has said bye and none has
  been connected for 5 seconds. A dropped connection alone (sleep, a web view suspended) is not a
  close, and a reload reconnects within the grace period. Exit code 0 ends the app; any other exit
  is a crash, and the `Supervisor` starts the engine again on the same port with the same token, up
  to 3 times in 2 minutes. The page notices through the presence stream and reloads its state;
  projects are saved after every turn, so little is lost.
- **A hung engine.** FreeCAD can spin forever in an operation (a boolean, a fillet) while holding
  Python's global lock; then nothing in the engine answers, not Stop, not Quit, not the lifeline.
  The engine runs in a process group of its own (`start_new_session` on POSIX,
  `CREATE_NEW_PROCESS_GROUP` and `taskkill /T` on Windows), so `EngineProcess.kill` can always end it
  with everything it started: SIGTERM, then SIGKILL after 5 seconds. The launcher also serves
  `EngineControl`, a private address of its own (`/api/info` gives the page its URL and key, and the
  page's CSP allows it): when a turn has not ended 5 seconds after **Stop**, the page asks it to
  `restart`, which ends the engine (not counted as a crash) for the `Supervisor` to start a fresh one.
  **Quit** goes there too: the launcher stops the engine (it saves if it answers; it is ended if it
  does not) and only then answers, so the page says "has quit" once FreeCAD is gone. Closing the
  window, Ctrl+C, SIGTERM and `atexit` stop the engine the same way. The conversation is saved
  before each step's tools run, so the restarted engine shows the call that hung, answered as not
  finished (`session.read_session`).
- **Window** (`desktop/window.py`). `--window auto` tries pywebview (if installed), then a
  Chromium-family browser in app mode with a profile of its own under `<projects>/.app/window`
  (closing the window ends the browser process, which ends the app), then a tab in the default
  browser. Window code runs on the launcher's main thread, which pywebview needs.
- **One app per projects folder.** `<projects>/.app/instance.json` names the running app's port and
  token. A second start finds it, opens another window on it and leaves, so two FreeCADs never write
  the same projects.
- **Session token.** The engine only listens on `127.0.0.1`, but other local users and programs can
  reach that. The launcher makes a random token per start; every request needs it in a cookie
  (`openfillet_<port>`, HttpOnly, SameSite=Strict), which `GET /login?token=...` sets. A browser is
  not given that address on its command line, where other users could read it: it opens
  `<projects>/.app/open.html`, a file only the user can read, which forwards to it. `serve` without
  `--managed` makes its own token (or takes `$OPENFILLET_TOKEN`) and prints the `/login` address;
  `--open` goes through a private temporary file the same way. Requests whose `Origin` is not the
  server's own, and API requests a browser marks `Sec-Fetch-Site: cross-site`/`same-site`, are refused.
  Running Python without asking (`auto_approve_python`) can be switched off from the page but only
  switched on in the settings file.
- **Settings without FreeCAD's dialogs.** `GET/PUT /api/settings` and the page's Settings dialog
  (`static/settings.js`, `web/settings.py`) edit the same `config.json` the Qt dialog does. API keys
  never leave the engine: the page sees `has_saved_key` and whether the profile's environment
  variable is set; a saved profile without `api_key` keeps its key, an empty string removes it.
  *Fetch models* and *Test connection* run in the engine with the draft profile. The app's settings
  and projects live in the user's own config and data folders (`config_path(standalone=True)`), not
  in FreeCAD's, so they survive a FreeCAD upgrade; the first start copies the add-on's settings.

## Web app

```
 browser ── JSON / uploads / SSE ──▶ ThreadingHTTPServer (web/server.py)   one thread per request
                                          │
                                          ▼
                                    ProjectService (web/service.py)
                                     │ projects ──▶ ProjectStore (web/store.py): folders on disk
                                     │ chat turn ──▶ Agent.run() in a turn thread
                                     ▼
                            FreeCADWorker  ◀── every FreeCAD call, queued
                            (main thread)      opens + activates the project's document first
```

- **One project, one document.** `<data>/<id>/model.FCStd` is the project's model; it is opened on
  first use, saved after every turn, upload and undo, and reopened after a restart. Uploads live in
  `files/`, which is also the copilot's `file_root`: `import_file` and `export_file` resolve paths
  there and refuse anything outside it. `manage_document` is not offered, so the copilot cannot
  switch away from the project's document.
- **A project in one file.** `web/archive.py` writes a project folder as an `.ofproj` zip and imports one
  as a new project (new id, whitelisted names only, size limits), without FreeCAD; the service exports
  under the project's lock while no turn runs ([docs/projects.md](docs/projects.md)).
- **One FreeCAD thread.** `serve()` binds the `FreeCADWorker` to the main thread and runs HTTP in a
  background thread. Every FreeCAD job (agent tool calls, the `<freecad_context>` builder, imports,
  exports, saves) is queued to it. Before a project's job runs, its document becomes
  `App.ActiveDocument`, so tools see the right model even with several projects busy at once. The
  approval prompt is the exception: it waits for the browser on the turn's own thread, so a pending
  approval never blocks other projects.
- **Turns are event logs.** `start_turn` (and `start_compact`) returns a turn id at once; the agent's
  events are recorded in a `Turn` and streamed as Server-Sent Events with sequence ids. A browser that
  reconnects (or reloads) replays from where it stopped (`Last-Event-ID`). The saved conversation uses
  the session format from `agent/session.py`, and `transcript_entries` turns it back into the page's
  rows.
- **The conversation around the messages** (`web/conversation.py`). Images in the conversation
  (`capture_view` screenshots) are saved as files in `<data>/<id>/images/`, named by a hash of their
  content, and `conversation.json` refers to them (`{"type": "image", "file": ...}`); the store puts the
  data back when the agent loads it, and the transcript gets the names only (`GET .../images/<name>`).
  Errors and "Stopped." are not messages, so they are saved in the conversation's meta data with the
  position they were shown at (`notices`, `at = [message, block]`). **Retry** and **Edit**
  (`rerun_turn`) find the request's start (`user_turns`: its context block, possibly inside a user
  message the agent merged after a failed step), restore the model version that was current when the
  request started (`_rewind_plan` asks the version history, `history.py`, for `version_before_turn`;
  the restore is a new version, so Undo brings the later model back; when that version is not in the
  history and the request changed the model, the user confirms first), keep the old conversation in
  `branches/`, cut the log there (`truncate`; the compaction checkpoint is dropped if it summarized
  past the cut) and start a new turn with the request's text and selection.
- **Downloads** export the visible top-level shapes to a temporary file (`saveCopy` for FCStd).
  Assemblies, App::Part containers and links count as one object each; STEP keeps their structure
  (`Import.export`), and a container that was moved as a whole is wrapped in a temporary App::Part in
  an aborted transaction, because STEP readers ignore a top-level product's placement. The
  file keeps the first uploaded 3D file's name and, if the format matches, its extension spelling
  (DXF and SVG uploads, file kind `2d`, never become this primary file). CAD formats cannot hold
  meshes; those are listed in the `X-Omitted-Meshes` response header.
- **3D view.** `GET /api/projects/<id>/mesh` returns the model as triangles (`scene/model.py`
  describes the JSON; typed arrays are little-endian base64). It shows the same objects that downloads
  export, except that assemblies and App::Part containers are shown part by part (in document
  coordinates), so a pick names a part the tools can use. Each shape is meshed as a whole with `MeshPart.meshFromShape` (much faster than meshing face
  by face, and neighbouring faces share their edge points), then read face by face, so a triangle range
  maps to `FaceN`; edges are discretized into polylines for `EdgeN`. The tolerance is 0.1% of each
  object's bounding-box diagonal; above 2 million triangles the scene is rebuilt 4x coarser per step
  and says so. The scene is cached in the tool context, and unchanged objects keep their triangles (see
  [Large models](#large-models)). The scene key is the response's `ETag` (`If-None-Match` gets `304`), and
  the JSON and its gzip form are cached per project.
- **The viewer** (`static/viewer.js`) is a small WebGL 1 renderer without libraries, so the CSP stays
  `script-src 'self'`: orthographic camera, smooth shading inside a face (faces don't share vertices,
  so edges between faces stay sharp), flat shading for meshes, edges as lines, see-through objects
  last. Picking renders every face and edge in a unique colour into an off-screen framebuffer and reads
  the pixels around the cursor; an edge within a few pixels wins over the face under it. Camera
  conventions match the software renderer (`scene/raster.py`) and FreeCAD's standard views. The page
  refetches the mesh after tool calls (debounced), turns, uploads, imports and undo; objects whose key
  changed are tinted for a moment and lose their picked faces and edges (a whole selected object stays
  selected).
- <a id="large-models"></a>**Large models** (figures: [performance.md](performance.md)). Assemblies show few
  geometries many times, so a geometry is handled once. `scene/shapes.py` recognises it with
  `Shape.isPartner` against the shape it keeps, because hashes do not tell: a link's `hashCode()` differs
  each time its shape is read, and a recomputed shape can get the hash of the one it replaced. A copy of the
  shape is meshed, because a triangulation would change the bounding box FreeCAD gives for the document's.
  Objects that show one geometry are `PlacedObject`s with a 3 x 4 matrix; their global coordinates are worked
  out when something asks. In the JSON, `geometries` maps a hash of the triangles to the arrays and each
  object names its geometry and matrix. The page asks with `?base=<the ETag it shows>`, and the service, which
  remembers the geometries of the last few states, leaves out those the page has. In the viewer a `Geometry`
  owns the buffers; `u_place` puts a copy where the document has it, before `u_model` moves it, and picking
  adds the object's first id to the ids in the buffer. `o.positions` stays in the model's coordinates.
- **Recomputing** (`tools/recompute.py`). `doc.recompute()` holds Python's interpreter lock until it is done,
  which silenced the HTTP threads too. A document observer, called after each feature, lets them run. Where the
  user may press Stop, the features are computed one at a time in FreeCAD's order, with a look at the cancel
  token in between and a plain `doc.recompute()` at the end; if a feature fails, that last call judges it as
  before. After Stop the transaction is aborted, and what had been computed is computed again, because
  aborting does not bring back every computed shape; features that were not reached only lose their touched
  flag. `GET /progress` reads the project's `Activity` without waiting for FreeCAD, and `static/progress.js`
  asks it while the page waits for something.
- **Hands-on mode.** `GET /api/projects/<id>/physics` returns the model as rigid bodies (masses, convex
  outlines, joints with their limits, the floor), and the page simulates them itself:
  `static/physics.js` is a rigid-body engine without libraries (it also loads in node, where
  `tests/js/physics.test.js` checks it against answers from mechanics), and `static/handson.js` is the
  mode: it takes the viewer's pointer events (`viewer.setInteraction`), moves a hand, steps the engine in
  `requestAnimationFrame` and gives the viewer a pose per object (`viewer.setPoses`), which the shaders
  apply as a model matrix, so no geometry is sent again. The engine works on positions in fixed steps of
  1/480 s (a frame takes several; what is left of a frame's time waits for the next one, because a short
  step would turn a stop's leftover error into a kick). In each round it solves the hand, then the joints,
  then the contacts: nothing is left inside the floor at the end of a step, and friction has the last
  word, so things at rest stay at rest. A joint's locked directions are solved together, and its stop,
  spring and friction push through them, so a lever turns about its pin. The hand is a spring with a
  force limit and a mass of its own that the held part has to move along; without that mass, a hand
  that can pull 150 N would tear a part of a gram off its hinge. The engine stops computing when nothing
  has moved for half a second. Nothing is written to the document, and leaving the mode drops the poses.
- **Design tree.** `GET /api/projects/<id>/tree` returns the document's objects nested as FreeCAD's
  model tree shows them, for the sidebar under the open project's name. FreeCAD builds its tree in the
  view providers (`claimChildren`), which do not exist without the GUI, so `scene/tree.py` follows the
  same rules from the document: groups hold their members (a Body its features, App::Part and
  assemblies their parts, folders their contents); a feature holds what it consumes (a Pad its sketch,
  a Cut its base and tool, a drawing page its views, a view its dimensions), but never what it merely
  refers to (a PartDesign Fillet's previous feature, a sketch's attachment face, a drawing view's
  source); and what a descendant holds is not listed again higher up. Each object appears once (the
  first claimer in document order wins; loops and chains deeper than 64 continue at the top level),
  and origins with their planes and axes are left out. Nodes carry `name`, `label`, `type`, an `icon`
  name, `visible` (FreeCAD's Visibility: inputs consumed by a feature are hidden and shown greyed)
  and `error`. The JSON's hash is the `ETag`; the page asks again whenever it refetches the mesh.
  Clicking a node selects the whole object through the viewer, so it reaches the copilot as
  `User selection: Pad` like a pick in the 3D view, also for objects the view does not draw (sketches,
  features inside a Body); the eye button hides a shown object in the view only.
- **Properties.** `GET /api/projects/<id>/properties?object=Pad&element=Face3` returns what the
  sidebar's Properties panel shows for the last thing the user picked (`viewer.current()`: the last
  pick that is still selected). `scene/properties.py` builds it as display text, so the page only lays
  it out: an `element` section (a face's surface type, area, centre, normal, or radius, diameter and
  axis; an edge's curve type, length, direction or radius, centre and arc angle), an `overview`
  (size, volume, area, centre of mass, topology, material and mass; for sketches their geometry,
  constraints and status; for meshes their points and facets) and the editable properties in FreeCAD's
  groups (the object's own groups first, then Attachment and Base; hidden and bulk-data properties left
  out), each row with the property's name and documentation as `detail` and the expressions bound to
  it. Faces and edges are measured on `document_shape(obj)`, the shape the viewer draws, so numbers
  match the pick; their numbering is the same as the scene's. Quantities use the unit FreeCAD prefers
  (`getUserPreferred`) without its two-decimal rounding. An object or element that is gone answers 404;
  names are checked before FreeCAD is asked. The page asks when the pick changes and again after every
  mesh refetch (after the viewer has dropped picks whose object changed), and keeps the last answer
  while a new one is on its way.
- **Editing properties.** Rows the user can change carry `prop` (a `set_property` path such as `Length`,
  `Placement`, `Constraints.width`) and `edit` (`kind`, the editor's starting text, enumeration
  `options`, the bound `expression`); sketches add a *Dimensions* section. `tools/values.py` parses the
  text (units, vectors, placements, `=expression`) without FreeCAD and `tools/property_edit.py` applies it:
  read-only properties (editor mode or status) are refused with the reason, a plain value removes the
  expressions on that path, above and below it. `static/propedit.js` draws the editors and the design
  tree's feature buttons and sends each edit as a ribbon command (`set_property`, `suppress_feature`,
  `reorder_feature`, `set_tip`, `reattach_sketch` are in `COMMAND_TOOLS`), so it gets the same undo step,
  rollback, save and note for the copilot. See [editing.md](editing.md).
- **Sketch editor.** `POST /api/projects/<id>/sketch` (`web/sketches.py`) opens a session, and
  `tools/sketch_session.py` copies the sketch into a hidden, temporary FreeCAD document. Each step (add,
  constrain, trim, drag) changes that copy and FreeCAD's solver works it out; what is free is found by asking
  the solver to move each point a little. The model is not touched until Finish, which writes the sketch in one
  transaction (rolled back if a dependent feature fails) and saves one version with a note for the copilot, like a
  ribbon command. Undo inside the editor restores snapshots of the copy. Each request names the revision it was
  made for; one for an older revision is refused (412) and the page takes the current state.
  `static/sketch.js` draws an SVG over the 3D view and keeps one drag request in flight, always sending the
  newest position; `static/sketchmath.js` has the picking, snapping and inferred constraints, without the page, so
  node tests it. `tools/sketch_words.py` puts constraints and what is free in words. See
  [sketch-editor.md](sketch-editor.md).
- **Search (Ctrl+K).** `static/search.js` is a command palette: a modal `<dialog>` with a combobox
  and a listbox (`aria-activedescendant`), and the matching. Text is folded (case, accents,
  separators) to one UTF-16 unit per code point, so match positions are positions in the shown text.
  A query word matches the start of the title, the start of a word (also inside CamelCase labels and
  before digits), anywhere inside a word, initials in order, or, from 5 letters, a word with one typo
  (two from 8 letters). Keywords count 0.75 of the title and descriptions 0.55; every word must match somewhere.
  `app.js` lists the items (`searchItems()`): the page's commands, model profiles, projects, the open
  design tree's objects and the project's files, each with what it does. What the copilot can do comes
  from `GET /api/features` (`web/features.py`): entries written for people, each naming the tools it
  needs. An entry whose tools this app does not offer is left out, one whose tools are off in Settings
  is marked so the page can send the user there, and a test fails when a tool is in neither an entry nor
  `BACKGROUND_TOOLS`. Choosing a feature only writes its example request into the message box.
- **Selection and camera.** `POST /chat` takes `selection` (`[{"object", "elements"}]`) and `camera`.
  The service checks the names against the document on the FreeCAD thread (409 when they no longer
  exist) and stores them in `ctx.state`; `<freecad_context>` gets a `User selection:` line, and
  `get_selection` falls back to it when there is no GUI. The camera is what `capture_view`'s "current"
  view uses.
- **Command ribbon.** `static/ribbon.js` draws the ribbon from the viewer's selection (faces, edges,
  whole objects from the tree) and the object types in the mesh and tree: each command says whether it
  suits the selection and, if not, why. Its commands are tool calls the page makes itself:
  `POST /api/projects/<id>/command {tool, args}` runs one of `COMMAND_TOOLS` (fillet, chamfer, shell,
  hole, extrude, pocket, measure, mass_properties, set_material, set_appearance, delete_objects,
  explode_assembly, ...) with
  the registry's validation and the agent's tool context, on the FreeCAD thread, refused (409) while a
  turn runs. `ToolContext.run_command` invokes it; in FreeCAD a mutating command keeps only its own
  transaction in `turn_transactions`, so **Undo turn** reverts that command alone, and a failed one is
  rolled back like any tool call (422 with the tool's message). A change is saved like a turn, and a
  one-line note (`fillet(object=Box, edges=["Edge1"], radius=2) -> created Fillet`) waits in the
  runtime until the next turn's `<freecad_context>` ("Changes the user made with the toolbar since your
  last turn: ..."), so the copilot knows the model moved under it; an undone command's note is dropped.
  `set_appearance` has no undo step of its own (colours are document properties set outside a
  transaction) but is saved and noted. Hole positions come from the clicked point: the viewer casts a
  ray through the click into the picked face's triangles (Möller-Trumbore) and keeps the hit with the
  face. The Assembly group (Explode, Board, Assemble) needs to know the model's assemblies and what is
  shown of them, which the mesh does not say: the design tree's nodes carry `assembly`, `shows` and
  `layout` (a copy that shows an assembly exploded or on a board) and `board_for` (a board's plate),
  and `assemblyOf` (`scene.ribbon.assembly_of` in the add-on) reads them. These commands run at once,
  without a form, and the view is fitted afterwards because what is shown changed size.
- **Building by hand** ([user guide](editing.md#build-by-hand)). `static/build.js` adds the ribbon's Add, Combine,
  Arrange, Mates and Joint groups, `static/movetool.js` the move handles (`static/movemath.js` is their geometry,
  unit-tested with node), `static/preview.js` the previews. They use the copilot's own tools through `/command`. What is
  new on the server is only looking, in `scene/direct.py`. `POST /preview {tool, args}` runs one of
  `PREVIEW_TOOLS` through `FreeCADContext.preview`, which rolls it back (see
  [Transactions](#transactions-and-rollback)), and answers with the objects it made or changed as triangles, the parts that only moved with their
  poses, and what it hid. Nothing is saved, no version is made and the copilot is not told. The page sends one
  preview at a time and drops answers that are out of date. `GET /placement` says whether an object can be
  dragged, or what places it instead; `GET /joints` lists the assemblies' parts and joints for the markers and the
  joint form. A new tool gets a preview by being added to `PREVIEW_TOOLS`.
- **Views without a GUI.** `capture_view` no longer requires the GUI: without one it renders the cached
  scene with the pure-Python z-buffer renderer in `scene/raster.py` (flat shading, visible edges, about
  0.3 s for 70,000 triangles at 1024 x 768) and encodes the PNG with `zlib`. `set_view` still needs a
  view the user looks at: `ToolContext.view_available` is true with the GUI or when the web app marks
  the context as having a browser viewer, which then follows the tool's result. Without a GUI,
  `set_appearance` keeps colours in `CopilotColor` / `CopilotTransparency` properties, and FCStd
  imports copy the colours FreeCAD's GUI saved in `GuiDocument.xml` into them.
- **Drawing sheets** from `export_drawing` are project files like any export. DXF and SVG sheets have
  the file kind `2d`, as uploaded drawings do; a PDF has the kind `drawing`, which is listed and
  downloaded but never imported. The page previews SVG files through an `<img>`, so an SVG (uploaded
  ones included) cannot run scripts; file downloads also carry a sandboxing Content-Security-Policy.
- **First run** ([user guide](first-run.md)). `static/welcome.js` draws the welcome screen, the starters
  in an empty conversation, the banner on demo projects and the "connect a model" card that `send()`
  shows instead of posting when no profile is ready. `GET /api/welcome` lists the template cards
  (`web/templates.py`, filtered by the tools on offer like the search's features) and the demos
  (`web/demos.py`). `POST /api/welcome/template` makes a project (optionally with a sample file from
  `resources/samples`); the page puts the starter request in the message box. `POST /api/welcome/demo`
  makes a project marked `demo` and plays the demo's prompts in one `Turn`: `_demo_agent` builds the
  project's agent with the recording's own adapter and `PacedReplay` (a `ReplayHttp` that paces the
  replies) as its HTTP client, every tool offered and compaction off (a summary request is not in the
  recording); the tool calls go through the usual executor on the FreeCAD thread. The next chat turn
  goes through `_prepare_agent`, which swaps in the user's provider, tools and settings and keeps the
  history.
- **Security.** Changes need an `X-OpenFillet` request header, which other web sites cannot send
  without a CORS preflight that the server never grants. On a loopback address the `Host` header must
  be a loopback name (DNS-rebinding guard). Upload names are reduced to a plain file name, and file
  paths are checked against the project folder (symlinks resolved). Pages get a strict
  Content-Security-Policy, and the UI renders model output through an escaping Markdown subset only.

## Drawings (TechDraw)

`create_drawing`, `add_dimensions`, `add_section_view`, `add_detail_view`, `set_tolerance`,
`update_drawing`, `export_drawing`, `get_drawing_info` and `add_gdt` make 2D drawings with TechDraw
([user guide](drawings.md)). They are split over these modules:

| Module | What it does | Needs FreeCAD |
|---|---|---|
| `drawing_sheet.py` | sheet sizes and scales, frame, zones and title-block template, view layout, dimension drawing (with stacked tolerances), the canvas with layers, SVG and PDF writer | no |
| `drawing_annotations.py` | tolerance formats, centre marks and lines, bolt circles, detail outlines, balloons, parts list, notes | no |
| `drawing_dxf.py` | the canvas as DXF R12 with layers, line types and DIMENSION blocks | no |
| `drawing_gdt.py` | GD&T and surface texture specifications (checked against ISO 1101 / ASME Y14.5 rules), their drawing, placement beside a view and under dimensions | no |
| `standards.py` | ISO 286 fits and ISO 2768 general tolerances (with the screw and hole tables) | no |
| `drawing_geometry.py` | view edges and vertices, 3D-to-view mapping, hole detection and callouts, waiting for projections | inside functions |
| `drawing_features.py` | centre lines and bolt circles of a view, detail scales, balloon anchors, parts-list rows, tolerances on dimensions | inside functions |
| `drawing_pages.py` | page settings, layout of a page's views, dimension placement, automatic dimensions, built-in page renderer | inside functions |
| `drawing_tools.py` | the tools | inside functions |
| `drawing_sections.py` | offset and aligned sections: plans the cutting path, draws the cutting line (pure); builds the cut solid and finds its cut faces (FreeCAD, lazily) | inside functions |
| `drawing_breaks.py` | broken views: plans the breaks, maps shortened to true lengths, draws break lines (pure); checks the cross-section and builds the shortened part (FreeCAD, lazily) | inside functions |
| `drawing_break_tools.py` | `break_view` | inside functions |
| `drawing_gdt_tools.py` | `add_gdt`: finds the view line that shows a face edge-on, or the dimension | inside functions |

Design decisions, and the TechDraw behaviour behind them (checked on FreeCAD 1.0 and 26.3):

- **Our own template.** TechDraw's bundled templates have different file names, folders and fields
  in every release (1.0 keeps them in one folder, 26.x in `ISO/` and `ASME/`), and there are no A3 to
  A0 portrait sheets. `drawing_sheet.template_svg()` generates the frame and title block for any
  size, orientation and projection, with fixed `freecad:editable` field names. The same code draws
  the title block for the built-in writer, so the panel and the web app produce the same sheet.
- **Our own layout.** TechDraw's auto-distribution of a projection group does nothing without the
  GUI on FreeCAD 1.0 (every view lands on the group's centre). The group's `AutoDistribute` is
  turned off and `layout_views()` places the views: the orthographic views around the front view
  by first- or third-angle rules, then the isometric and section views in the free space beside the
  title block, at the largest standard scale that fits. Each view has margins for its dimensions.
- **Settings on the page.** The sheet, projection, scale mode and each view's role and margins are
  stored as JSON in a hidden `CopilotDrawing` property of the page, so they are saved in the FCStd
  file and undone with the rest of the transaction.
- **Waiting for projections.** TechDraw runs hidden-line removal in a Qt thread (FreeCAD 1.0, and
  the GUI) and hands the result over through the Qt event loop. Until then a view keeps its old
  edges, rescaled to its new scale. `settle()` therefore creates a `QCoreApplication` in a headless
  FreeCAD that lacks one, pumps events (without user input), and waits until each view's drawn
  size matches the size predicted from the model (or, if it cannot be predicted, until its edges
  stop changing). FreeCAD 26.x computes views synchronously when there is no Qt application.
  Two more things make a drawing follow a change of the model. A view that is still waiting for its
  result does nothing when it is recomputed, so a second change made before the first result was
  handed over is never projected: `settle()` remembers, per view, the model (`model_signature()`),
  direction and section plane it last showed, and touches and recomputes a view that shows something
  else. And TechDraw measures a view's dimensions only once its second thread, which finds the faces,
  has ended, so `settle()` returns only when Qt's thread pool is idle and the results are handed over
  (`finish_background()`); before, a dimension could read one change behind its view.
- **Managed dimensions.** Dimensions reference view edges and vertices (`References2D`), so
  TechDraw, the GUI and the DXF writer all use them. Dimensions the copilot places carry the side
  of the view they belong to (`CopilotPlace`) and what they measure (`CopilotRole`, used to avoid
  duplicates). Each `add_dimensions` call stacks them again by size, recomputes the margins and
  lays the page out again.
- **Dimensions that follow the model.** The references are numbers, and a change of the model can
  renumber a view's edges and vertices or take them away: FreeCAD 1.0 gives only visible edges
  their vertices, so a hole that ends up behind material loses its centre point, and its position
  dimension measures 0. `refresh_dimensions()` therefore re-derives the references of the landmark
  dimensions (`overall:`, `holes:`, `holepos:`) whenever the model differs from the one noted in the
  page's settings (`landmarks.model`). It runs in `arrange()`, `get_drawing_info`, `export_drawing`,
  `add_dimensions` and `set_tolerance`. An overall size goes between the view's outermost vertices
  again. A hole dimension carries `CopilotLandmark`: the hole's cylindrical face (solid, face
  number, the solid's face count, a point on the axis, the radius). The hole is found again by the
  reference TechDraw kept, if that still sits on a hole; otherwise by its record: the face number
  while the solid has the faces it had (or when holes have moved and every recorded number is still
  a hole's), else the axis and radius. The callout's text and the
  roles are written anew from the holes as they are. Where a view has no vertex at a hole's centre,
  `centre_vertex()` makes a cosmetic vertex (their tags are kept in `landmarks.points` and renewed on
  the next change). `FreeCADContext.invoke` calls the same refresh (`follow_model()`) when a tool's
  recompute leaves a dimension invalid, a diameter whose edge number now belongs to a line, for
  example, so that a change of the model is not rolled back because of its drawing.
- **Exports.** `render_page()` draws the page onto a `Canvas` (sheet, projected edges, centre lines,
  sections, details, dimensions, balloons, parts list, notes), each item on a layer and each
  dimension in a group with its DXF geometry; `to_svg()`, `to_pdf()` and `to_dxf()` write it, so the
  three formats show the same sheet, with or without the GUI. The PDF writer covers what drawings
  need: lines, Bezier curves, filled arrowheads and Helvetica text in WinAnsi encoding. Symbols
  that fonts may lack (⌴ ⌵ ↧) are drawn as lines. `TechDraw.writeDXFPage` (no frame or title
  block) and `TechDrawGui`'s PDF/SVG export are kept behind `renderer: "freecad"`, and the GUI
  export is used automatically for pages with TechDraw objects the renderer does not know. For the
  GUI export the page's window is opened first (exporting a page that was never opened crashes
  FreeCAD 26.x), and the previously active window (usually the 3D view, which `capture_view`
  needs) is activated again.
- **Annotations TechDraw cannot make headless.** Centre lines and bolt circles are found from the
  model (full cylinders, coaxial ones merged, and equal holes evenly spaced on a circle) and drawn
  by the renderer only; TechDraw's cosmetic centre lines need the GUI's selection. Detail views,
  balloons and tolerances are TechDraw objects and properties (`DrawViewDetail`,
  `DrawViewBalloon`, `OverTolerance` …), so FreeCAD's page shows them too; the copilot's tolerance
  record (`CopilotTolerance`, JSON) keeps the kind (limits, fit) TechDraw cannot express and lets
  fit deviations follow the measured size. The parts list and notes are `DrawViewSymbol`s placed in
  blocks reserved above the title block, which the layout keeps free. A detail view's size cannot
  be predicted from the model, so `settle()` waits for its edges to stop changing once and then
  remembers its inputs.
- **GD&T.** The records (what, on which surface or dimension) are kept in the page's settings
  (`gdt`); a surface is stored as the stretch of view outline that shows it edge-on and its outward
  direction, in view coordinates. `arrange()` places the symbols in a band next to the outline (trying
  points along the surface, away from extension lines and callout leaders), stores where (`gdt_place`,
  relative to the view centre), and starts the dimension rows beyond the band; frames under a dimension
  add to its row. The writer draws them as lines and text (no GD&T font), and each is mirrored as a
  `DrawViewSymbol` with the same drawing, as the parts list is. TechDraw's `DrawLeaderLine` and
  `DrawRichAnno` were not used: their look depends on the GUI's rendering and fonts, and the built-in
  writer would have to interpret them anyway.
- **Offset and aligned sections.** TechDraw's `DrawComplexSection` was not used: where it puts the
  revolved pieces of an aligned section, and the coordinates of its result, would have to be matched
  by the writer's hatching without a way to check them. OpenFillet cuts the part itself instead
  (boxes removed behind each leg; for an aligned section the two slabs behind the legs, the inclined
  one revolved about the bend) and keeps the solid in a hidden `Part::Feature` that an ordinary
  `DrawViewPart` projects, so the hatching comes from the solid's faces on the cutting planes. The
  path is kept in the page's settings (`sections`) with a signature of the part, and `arrange()` and
  `export_drawing` cut again when it changes. The writer leaves out the view edges on the steps.
- **Broken views.** As for offset sections, OpenFillet shortens the part itself (the pieces between the
  breaks, moved together leaving a gap) into a hidden helper that the projection group and its views
  project; TechDraw's `DrawBrokenView` would leave the writer to reproduce its gap placement. Each view
  carries its break as JSON (`CopilotBreak`), so `dimension_geometry` maps a length measured in the
  shortened view back to the true one wherever it is computed (layout, writer, tool results). FreeCAD's
  own dimensions still measure the shortened view, so those spanning a gap get the true value as text,
  marked (`CopilotBreakText`) so that they are not mistaken for text the user wrote.
- **Context.** Pages appear in `<freecad_context>` and `get_document_info` as one line each
  ("A3 sheet, 1:1, 4 views, 12 dimensions"); their views, dimensions and templates are left out.

## Benchmark

```
 openfillet bench ── plan: tasks x profiles x repeats (or one run per cassette)
        │
        ├─ per run, in a worker process (sys.executable -c ..., killed after timeout + grace)
        │    fresh document (+ fixture) ─▶ create_agent() ─▶ Agent.run() per turn ─▶ save model.FCStd
        │       provider.http: HttpClient | RecordingHttp (record) | ReplayHttp (replay, no keys)
        │    measure.py (FreeCAD) ─▶ shape description ─▶ checks.py (plain data) ─▶ result.json
        │
        └─ report.py: results.json, report.md, report.html
```

- **Checks read plain data.** `bench/measure.py` turns the result (the visible top-level solids, as
  `export_file` picks them) into a JSON *description*: solids, validity, exact bounding box, volume, area,
  cylinders grouped by axis (hole or boss, through or not), PartDesign features, spreadsheet aliases, and the
  exported files re-read from disk. Checks that need the document do their FreeCAD work up front: an
  `expression_drives` check changes the alias, recomputes, describes the result and restores the value;
  a `python` check runs its function from the suite's `checks.py`. `bench/checks.py` then evaluates the
  description without FreeCAD, so every check type is unit-tested with hand-written descriptions.
- **Isolation.** Each run is a separate process, so a crash or a tool call that never returns costs one
  run. The agent's time limit cancels the turn through its `CancelToken`; the parent kills the worker if it
  does not finish soon after. `--jobs` runs several workers at once.
- **Same agent as users get.** Runs use `create_agent()` with a short "headless run" note in the system
  prompt and without `manage_document`; the tool context's `file_root` keeps file tools in the run's folder.
- **Cassettes** wrap the provider's `HttpClient` (`post_json`, `stream_sse`, `get_json`), so every adapter
  is recorded and replayed the same way. Replay is sequential and checks only the URL and the number of
  messages per request, because tool results may differ slightly between FreeCAD versions.
- **Reference solutions** (`openfillet/bench/suite/solutions/<id>.py`) run through the same pipeline (`--solutions`) and must
  pass their task's checks; a FreeCAD test enforces it.

## MCP server

```
 MCP client ── stdio ──▶ openfillet mcp ─▶ McpServer ─▶ registry.execute ─▶ FreeCADContext (headless)
                         (FreeCAD in this process, one thread)

 MCP client ── stdio ──▶ openfillet mcp --connect ──┐   relay: no FreeCAD needed
                                                     ▼
 MCP client ── Streamable HTTP (127.0.0.1, token) ──▶ McpHandler threads (FreeCAD GUI, mcp/http.py)
                                                     │ McpServer
                                                     ▼
                                    MainThreadExecutor ─▶ registry.execute ─▶ FreeCADContext (GUI)
```

- **One protocol object, several transports.** `McpServer` (`mcp/server.py`) maps JSON-RPC messages to
  the tool registry and knows nothing about transports. `serve_stdio` feeds it newline-delimited
  messages. In the GUI, `mcp/http.py` serves it as Streamable HTTP. Tool calls go through
  `ToolRegistry.execute`, the same path the agent uses, so MCP clients get the same validation and
  coercion, undo transactions, rollback and error texts. A `ToolError` or an unexpected exception
  becomes a result with `isError: true`. An unknown or hidden tool is a JSON-RPC `-32602` error, and its
  message says why the tool is hidden.
- **What is offered.** `tools/list` is `registry.specs(gui_available=...)` without `risky` tools, unless
  `--allow-python` (or the GUI's *Offer run_python*) is set, so the input schemas are the agent's.
  Annotations come from the tool flags: tools without `mutates` are `readOnlyHint`, except a few that
  change state outside an undo transaction (`CHANGES_STATE`) and the tools that write files (they take
  `overwrite`), which are also `destructiveHint`, like the tools in `DESTRUCTIVE` (`delete_objects`,
  `run_python`, `manage_document`, `run_variants`, `simulation_studies`). The tools that run an installed
  program (`RUNS_PROGRAMS`: the slicer, Gmsh and CalculiX, OpenFOAM) and `risky` ones are `openWorldHint`. Headless, `set_view` is the only tool that needs a 3D
  view; `capture_view` renders in software. The `freecad://context` resource is
  `document_context()`, because clients don't get it attached to messages. The `openfillet` prompt is
  `build_system_prompt()` with an MCP note.
- **Dual-era protocol.** Legacy clients (2024-11-05 to 2025-11-25) open with `initialize`, which
  negotiates the version: the client's if supported, otherwise the newest legacy one. Modern clients
  (2026-07-28) send no handshake. Each request carries `_meta` with its protocol version and client
  capabilities, results carry `resultType` and, for lists, `ttlMs`/`cacheScope`, and `server/discover`
  describes the server. Legacy clients get exactly the legacy result shapes, because the official SDK
  validates some of them strictly (a legacy `ping` result must be `{}`). The server keeps no per-connection state, so both eras are served by the same
  object, and over HTTP no sessions are needed. Modern HTTP requests must mirror the body in the
  `MCP-Protocol-Version`, `Mcp-Method` and `Mcp-Name` headers.
- **Stdout belongs to the protocol.** FreeCAD writes to stdout when it is imported and while it works:
  `freecadcmd` routes its console there, and OpenCascade prints STEP statistics from C++. Before
  FreeCAD is imported, `claim_stdout()` duplicates file descriptor 1 for protocol output, then points
  descriptor 1 (and `sys.stdout`) at stderr. Python prints, the FreeCAD console and C++ output all end
  up in the client's log instead of corrupting the stream.
- **Headless lifecycle.** `openfillet mcp` handles one message at a time on the main thread, which is
  also the FreeCAD thread. It exits when stdin closes, or on SIGTERM (raised as a `BaseException`, so a
  tool in progress is rolled back rather than reported as a tool error), and then saves to `--save`.
  `--root` sets `FreeCADContext.file_root`, the web app's sandbox: every file tool (`io_tools.resolve_path`:
  imports, exports, drawings, the bill of materials, parts added from files) and `manage_document`
  open/save resolve paths inside it.
- **GUI listener.** `gui/mcp_listener.py` starts a `ThreadingHTTPServer` on 127.0.0.1 in a daemon
  thread. Request threads run every tool call and context read through `MainThreadExecutor`, so FreeCAD
  is only touched on the Qt main thread, and calls from several clients (and the chat panel) run one at
  a time. The listener has its own `FreeCADContext(gui=True)`, so the panel's *Undo turn* is unaffected.
  Requests need `Authorization: Bearer <token>`. `Host` must be a loopback name, and an `Origin` header,
  if present, must be a loopback origin. The URL and the token go to
  `<FreeCAD user data>/openfillet/mcp.json`, written with mode 0600. The token is reused across
  restarts.
- **Relay.** `openfillet mcp --connect` (`mcp/connect.py`) reads that file for every message, so it
  follows FreeCAD restarts. It posts each message with the token and the mirrored headers, and writes
  the replies to stdout. When FreeCAD can't be reached, a request gets a JSON-RPC error that tells the
  user what to do. The relay only sends the token to 127.0.0.1.

## Adding a tool

Create a module in `openfillet/tools/` (or add to an existing one) and register it in
`tools/__init__.py`:

```python
from .fc import FreeCADContext
from .registry import ToolRegistry, num, string


def register(reg: ToolRegistry) -> None:
    @reg.tool(
        "scale_object",
        "Scale an object uniformly into a new static copy.",
        {"object": string("Object name or label."), "factor": num("Scale factor.", minimum=0.0001)},
        required=["object", "factor"],
        mutates=True,          # runs in an undo transaction with rollback
        category="modify",
    )
    def scale_object(ctx: FreeCADContext, a):
        obj = ctx.get_shape_obj(a["object"])
        new = ctx.active_doc().addObject("Part::Feature", obj.Name + "_scaled")
        new.Shape = obj.Shape.scaled(a["factor"])
        return {"created": ctx.describe(new, detail=True)}
```

Guidelines:

- Return compact, factual data (sizes, volumes, names). That is how the model verifies its work.
- Raise `ToolError("...")` for expected problems, with a message that tells the model how to fix the
  call.
- Accept object names *or* labels (`ctx.get`), and sub-elements as `Face3` / `Edge7`.
- Set `risky=True` for anything that can cause harm outside the document; `requires_gui=True` for
  operations that need a 3D view the user looks at (the FreeCAD GUI, or the web app's browser viewer).
- Mind the fixed prompt. Every request carries the system prompt and the definition of every tool that
  is not waiting for `load_tools`, and `tests/test_context_size.py` limits both: all of it for a large
  context window, and half of a 32k window for a local model. Put a specialised tool in a group in
  `agent/toolsets.py` (in `ON_REQUEST` when most conversations never need it). Say how to use it in its
  description, which is only sent once the group is loaded. In the system prompt, one sentence on when
  to load the group is enough; don't repeat there what the description says. When the test fails, make
  room (move a rarely used tool into a group, remove wording that is said twice) rather than raising
  the limit.

## Adding a provider

Subclass `llm.base.Provider` and implement `generate(request, on_event, cancel)` and `list_models()`.
Convert `Message` lists to the wire format (use `Message.raw_for(self.kind)` to replay your own turns
unchanged; user messages may hold `ImageBlock` and `DocumentBlock` attachments) and return a `ChatResponse` whose assistant message stores the raw payload. If that payload
must still be replayed after context compaction rewrote earlier history, override `Provider.detach`
(the default drops it). Register the kind in `llm/__init__.py:create_provider` and, optionally, add
presets (and context windows) in `llm/presets.py`. Write tests with the `FakeHttp` fixture from
`tests/conftest.py`; `ScriptedHttp` and `run_long_conversation` there drive a compacted conversation.
