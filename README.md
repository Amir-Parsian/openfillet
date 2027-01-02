# OpenFillet

[![Six results at once: stress on a bracket, a swinging motorised arm, wind pressure on a sign, a sheet metal
enclosure, a printed fan bracket and an exploded gear stage. Then each in turn: a bracket that fails at a safety
factor of 1.08 is redesigned and passes at 2.89, a motor is sized at 20 N·m, the wind load is 450 N, and a price,
a print time, a render and a drawing follow](docs/demo/preview.webp)](docs/demo/openfillet-demo.mp4)

**Say what the part should be: the copilot builds it in FreeCAD as real, editable CAD, checks it with
analyses that run on your computer and gets it ready to make, with the model of your choice.**

**[Install it](#quick-start)** (Windows, macOS, Linux) ·
**[Watch the film](docs/demo/openfillet-demo.mp4)** (1 min 44 s) ·
**[Try the sample project](docs/first-run.md)**, no API key needed

[![PyPI](https://img.shields.io/pypi/v/openfillet.svg)](https://pypi.org/project/openfillet/)
[![CI](https://github.com/Amir-Parsian/openfillet/actions/workflows/ci.yml/badge.svg)](https://github.com/Amir-Parsian/openfillet/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Python 3.8+](https://img.shields.io/badge/python-3.8%2B-blue.svg)](pyproject.toml)

## One request each

Click a picture for its film (under a minute).

| [![Stress colours on the bracket in the 3D view](docs/demo/capabilities/strength.webp)](docs/demo/capabilities/strength.mp4) | [![The motorised arm at the top of its swing](docs/demo/capabilities/motion.webp)](docs/demo/capabilities/motion.mp4) | [![Wind pressure in colour on the road sign](docs/demo/capabilities/wind.webp)](docs/demo/capabilities/wind.mp4) |
|---|---|---|
| **Will it hold?** A wall bracket for a 120 kg motor fails its stress analysis, gets a gusset and passes. | **Which motor?** An arm swings up in 0.3 s: 20 N·m peak torque, 131 W, and the arm holds. | **Will the wind break it?** OpenFOAM finds 450 N of drag on a road sign in a 30 m/s storm, and the pole holds. |
| [![The bent sheet metal enclosure](docs/demo/capabilities/sheet-metal.webp)](docs/demo/capabilities/sheet-metal.mp4) | [![The fan bracket with its inserts and screws](docs/demo/capabilities/printing.webp)](docs/demo/capabilities/printing.mp4) | [![The rendered gear stage, exploded, on a walnut bench](docs/demo/capabilities/assembly-render.webp)](docs/demo/capabilities/assembly-render.mp4) |
| **Ready for the shop.** A bent enclosure with its flat pattern, press brake sheet and a price estimate. | **Ready to print.** A fan bracket with heat-set inserts, sliced by PrusaSlicer: 1 h 13 min, 14 g. | **Ready to show.** A gear stage from catalogue gears and bearings, exploded and rendered. |

<sub>Recorded in the real app with a real FreeCAD and real solvers, which work out every number above; the
model's replies are a scripted replay ([tools/demo](tools/demo/make_capabilities.py)).</sub>

## Contents

- **Get going:** [Quick start](#quick-start) · [Install and start](#install-and-start) ·
  [Set up a model](#set-up-a-model) · [Use it](#use-it) · [First run](docs/first-run.md)
- **What it does:** [Overview](#overview) · [Features](#features) · [The CAD tools](#the-cad-tools) ·
  [What works and what doesn't yet](#what-works-and-what-doesnt-yet) · [Materials and mass](#materials-and-mass)
- **The app:** [Projects, uploads, 3D view and downloads](#the-app-projects-uploads-3d-view-and-downloads) ·
  [Long conversations](#long-conversations) · [Cost and limits](#cost-and-limits) ·
  [What is sent to the model provider](#what-is-sent-to-the-model-provider) ·
  [Run it as a web server](#run-it-as-a-web-server-instead)
- **Other ways to use it:** [From an MCP client](#use-from-an-mcp-client) (Claude Desktop, Claude Code,
  Cursor) · [Headless / CLI](#headless--cli) · [Inside FreeCAD, as an add-on](docs/addon-panel.md)
- **Guides:** [modelling](docs/modeling.md) · [holes](docs/holes.md) · [drawings](docs/drawings.md) ·
  [assemblies](docs/assemblies.md) · [sheet metal](docs/sheet-metal.md) · [simulation](docs/simulation.md) ·
  [stress](docs/fem.md) · [heat](docs/heat.md) · [flow](docs/cfd.md) · [dynamics](docs/dynamics.md) ·
  [3D printing](docs/printing.md) · [CNC milling](docs/cam.md) · [turning](docs/turning.md) · [cost](docs/part-cost.md) ·
  [large models](docs/performance.md) · [all guides](docs/)
- **Project:** [Benchmark](#benchmark) · [Architecture](#architecture) · [Development](#development) ·
  [Changelog](CHANGELOG.md) · [License](#license)

## Quick start

1. **Install** OpenFillet: download the installer for your computer from the
   [latest release](https://github.com/Amir-Parsian/openfillet/releases/latest) (Windows `-setup.exe`,
   macOS `.dmg`, Linux `.AppImage`) and open it. Nothing else is needed. From a terminal instead, on Linux
   or macOS:

   ```bash
   curl -LsSf https://raw.githubusercontent.com/Amir-Parsian/openfillet/main/install.sh | sh
   ```

   On Windows, in PowerShell:

   ```powershell
   powershell -ExecutionPolicy ByPass -c "irm https://raw.githubusercontent.com/Amir-Parsian/openfillet/main/install.ps1 | iex"
   ```

   Or `pipx install openfillet`. See [Installing](docs/install.md).
2. **Start it** from the Start menu, Applications or your applications menu, or with `openfillet`. A
   window opens with your projects, the chat and a 3D view; FreeCAD runs unseen in the background. Without
   FreeCAD, OpenFillet offers to install it. If it doesn't start, `openfillet --check` shows which FreeCAD
   it finds.
3. **Try it without a model:** click **Open sample project** on the first screen. Its replies are
   scripted, the tool calls are real, and FreeCAD builds an enclosure you can orbit, change and download.
   No API key is needed. See [First run](docs/first-run.md).
4. **Connect a model:** open **Settings**, pick a provider (Anthropic, OpenAI, Gemini, a local Ollama and
   more), enter its API key, then **Fetch**, **Test connection** and **Save**. See
   [Set up a model](#set-up-a-model).
5. **Ask for a part.** Create a project, type a request and press **Enter**, for example *"Make a
   60 × 40 × 20 mm enclosure with 2 mm walls, open at the top, and 3 mm fillets on the outside vertical
   edges."* More examples: [Use it](#use-it).

Next: [the plate test](docs/plate-test.md) checks your model on two requests (a plate with four holes,
then 20 mm wider) and says what to measure in FreeCAD; it takes about 20 minutes. Already using Claude
Desktop, Claude Code or Cursor? [Use OpenFillet from an MCP client](#use-from-an-mcp-client) instead.

## Overview

An AI CAD copilot for [FreeCAD](https://www.freecad.org): text-to-CAD with the LLM of your choice, in its
own interface, with FreeCAD as the engine in the background. Describe a part in plain language, and the
copilot builds or changes it through FreeCAD tools. It sketches, extrudes, pockets, fillets, applies booleans, assigns materials, measures mass and
exports, and it makes dimensioned 2D drawings (PDF, SVG, DXF). Every step is one undo step, and it can
check its own work by measuring the geometry and looking at the 3D view.

It also checks a design and gets it ready to make. Ask whether a part holds, how hot it gets, how
much drag it has or how a mechanism moves, and the copilot sets up the analysis: stress, vibration and
heat transfer with Gmsh and CalculiX, flow with OpenFOAM, the motion of an assembly with OpenFillet's own
rigid-body solver, and topology optimisation. Those programs work out the numbers on your computer; the model
picks the analysis and explains the result. To make the part, it slices it for 3D printing, writes CNC
toolpaths, unfolds sheet metal into flat patterns and estimates the cost.

![The OpenFillet desktop app: the chat that built a mounting plate and its drawing, two edges picked in
the 3D view with the Fillet and Chamfer commands above them, and their properties in the sidebar](docs/images/hero.png)

<sub>The desktop app. The model's side of this conversation is a scripted replay
([tools/screenshots](tools/screenshots/make_screenshots.py)); the geometry, the drawing and the window are
real.</sub>

OpenFillet is a desktop app: you start `openfillet`, and a window opens with your projects, the chat
and a 3D view. FreeCAD must be installed, but you never see it: the app finds it, starts it without its
GUI and stops it when you close the window.

You choose the model. Any of these work through their HTTP APIs:

| Provider | Protocol | Notes |
|---|---|---|
| Anthropic Claude | Anthropic Messages API | prompt caching, adaptive thinking, effort control |
| OpenAI | Responses API | GPT-6.1 and later; reasoning kept across tool calls, nothing stored |
| OpenAI (older models) | Chat Completions | `max_completion_tokens`, `reasoning_effort` |
| Google Gemini | Generative Language API | thought signatures preserved, schema auto-converted |
| OpenRouter, Groq, DeepSeek, Mistral, xAI, Together, Azure OpenAI | OpenAI-compatible | presets included |
| Ollama, LM Studio, vLLM, llama.cpp (local) | OpenAI-compatible | no API key; pick a model that supports tool calling |

*Not affiliated with or endorsed by the FreeCAD project.*

OpenFillet uses **only the Python standard library**, so it runs inside FreeCAD's bundled Python without
installing anything else.

## Features

- **Its own app, FreeCAD in the background.** Projects, chat, a 3D view where you pick faces and
  edges, uploads and downloads, and settings for models and keys, all in one window. FreeCAD does the
  CAD work unseen; if it crashes on bad geometry, the app starts it again and carries on.
- **A command ribbon for what you pick.** Click an edge and the ribbon above the chat offers Fillet and
  Chamfer; click a face and it offers Hole and Shell; click a sketch in the design tree and it offers
  Extrude and Pocket. Material, colour, appearance, mass, measure, delete and view commands are always
  there, and **Ask copilot** suggests requests about the selection. For an assembly, **Explode**,
  **Board** and **Assemble** show its parts moved apart, lying side by side on a board, or assembled again.
- **Sketches drawn by hand.** Draw lines, rectangles, circles, arcs and slots on a plane or a flat face, type
  sizes as you go, constrain and drag them, and finish with Extrude or Pocket. FreeCAD's solver works out
  every step and the app says in words what is still free or in conflict. See
  [Drawing a sketch by hand](docs/sketch-editor.md).
- **Looks for showing a design.** Give parts an appearance from a library of 64 (oak, brushed aluminium,
  glossy red plastic, glass, carbon fibre, marble) and put the model in an environment: ten are ready-made
  (studio, product white, dark showroom, daylight, sunset, night, workshop, gallery, neon, blueprint), or
  describe your own (*"on a marble table at sunset"*). The 3D view shows it live, with shadows and
  reflections, and `render_image` saves the picture. See
  [Appearances and environments](docs/appearance.md).
- **Photos, sketches and drawings in, CAD out.** Attach images (PNG, JPEG, WebP, GIF) or PDF drawings to a
  message with the paperclip, by pasting or by dropping them on the chat, and ask the copilot to model
  them. It reads dimensions and units from drawings and asks for missing ones instead of guessing. See
  [Images and drawings](docs/attachments.md).
- **Try it before you set anything up.** The first screen offers template cards (enclosure, bracket,
  flange, shaft, laser-cut plate, drawing, changing a STEP file) and a sample project that works
  without an API key: a recorded demo, replayed through the real tools and FreeCAD. See
  [First run](docs/first-run.md).
- **Streaming chat.** Replies stream in. Each tool call shows as a line you can click to expand, and
  Stop cancels mid-reply. The copilot's screenshots show under their step (click to enlarge), every
  message and code block has a copy button, and **Retry** and **Edit** run a request again.
- **About 120 CAD tools**, from sketches and fillets to drawings, analyses and toolpaths: see [The CAD tools](#the-cad-tools).
- **Works with both FreeCAD workflows.** Tools detect Part (CSG) versus PartDesign (Body and feature
  chain) and create the right feature type.
- **Safe by construction.** Each change runs in its own undo transaction ("Copilot: fillet"). If a
  feature fails or ends up invalid, the change is **rolled back** and the model sees the error, so it
  can retry. In the app, every request and command is a version of the model: **Undo** and **Redo**
  step through them (Ctrl+Z, Ctrl+Y) and the **History** panel restores or downloads any version.
- **Context-aware.** Each message carries a compact summary of the document and your current selection,
  so "fillet the selected edges by 2 mm" works.
- **Multiple model profiles.** Switch models mid-conversation; the history converts between providers.
- **Long conversations keep working.** When a conversation nears the model's context window, the copilot
  trims old screenshots and tool results and then summarizes older turns, for the model only. The
  transcript keeps everything. See [Long conversations](#long-conversations).
- **Headless CLI** for scripting and batch generation: `openfillet chat`, `explode`, `serve`, `bench`
  and `mcp`.
- **Projects.** Create a project, upload STEP, IGES, STL, OBJ, FreeCAD, DXF or SVG files, ask the
  copilot to change them, and download the changed model as STEP, STL, FCStd and more. The 3D view
  follows every change, and you can pick faces and edges there to tell the copilot what "these edges"
  are.
- **Hands-on mode.** Feel what the product is like before it exists: in the 3D view the parts get their
  weight and lie on a floor, and you pick them up, drop them and push them about with the mouse. A
  handle turns on its hinge as far as its stops, a joint can spring back or stay where you put it, and
  the view says what you are holding and how hard your hand pulls. The model itself is not changed. See
  [Hands-on mode](docs/hands-on.md).
- **Design tree.** Under the open project's name, the sidebar shows the model's features the way
  FreeCAD's model tree does (a Body with its Pads and Pockets, each with its sketch; a Cut with the
  shapes it was made from) and follows every change. Click an object to select it for your next
  message ("make this sketch 5 mm wider"), point at it to light it up in the 3D view, and hide it in
  the view with the eye button.
- **Properties.** Click a face, an edge or an object, in the 3D view or the design tree, and its
  properties show under the tree, as in FreeCAD's property view: a face's surface type, area, centre,
  normal or radius and diameter; an edge's length, direction or radius; the object's size, volume,
  centre of mass, material and mass, and its parameters (a Pad's length, a box's width) with the
  expressions that drive them. Click a value to change it (`12`, `0.5 in`, `30 deg` or
  `=Params.thickness`), tick a checkbox, pick a choice, or click the name to rename the object.
- **Search (Ctrl+K).** Find any command, anything the copilot can do (type "fillet", "laser",
  "countersunk" or "weight"), a project, an object in the model or a file. Typos and initials work.
  A CAD feature puts a starter request in the message box for you to adjust and send.
- **Also a web server.** The app's interface can be served to browsers from a server.
- **Benchmark.** 53 CAD tasks with geometric checks, in a basic tier (34 single-feature tasks) and an
  advanced tier (19 realistic multi-feature parts), show which models actually build correct parts and
  catch regressions after prompt or tool changes. Pass rates by model: [docs/results.md](docs/results.md)
  (none published yet). It also checks a FreeCAD file you made against a task
  ([the plate test](docs/plate-test.md)) and runs [CADGenBench](docs/cadgenbench.md).
- **MCP server.** Use the CAD tools from Claude Desktop, Claude Code, Cursor or another MCP client.

### The CAD tools

About 120 tools, grouped by what they do, most with a link to their guide.

<details>
<summary><b>Show all the tools</b></summary>

- inspect: document overview, object details, topology with geometric filters (for example "top
  edges"), selection, measure, geometry check, mass properties (mass, centre of mass, inertia)
- feature recognition: the holes of a STEP import with their screw sizes ("M6 clearance", "M8 tap
  drill") and patterns, its fillets, chamfers, pockets, slots and bosses, the part's kind and stock (a
  turned profile with grooves, sheet metal bends), draft and undercuts, and holes that line up with a
  mating part; recorded holes work with `fasten` and drawing callouts ([guide](docs/feature-recognition.md))
- materials: a library of about 100 engineering materials (metals, plastics, rubbers, composites,
  ceramics, woods) with the properties the analyses read and their sources, plus FreeCAD's own
  material library on FreeCAD 1.0+, saved in the document
- create: primitives, sketches with constraints, extrude/pad (tapered, two-sided, up to a face),
  pocket, revolve/groove, loft, sweep, PartDesign bodies, helical compression springs with their rate
  and stresses
- modify: booleans, fillet, chamfer (also unequal or by angle, all edges of a face),
  shell, draft, split with a plane, offset a solid, linear/polar/mirror patterns and grids,
  move/rotate, copy, delete ([more modelling](docs/modeling.md))
- edit in place: set any property from text with units or an expression, suppress features, reorder
  a Body's features and set its tip, re-attach sketches, trim and offset sketch geometry
  (see [docs/editing.md](docs/editing.md)), or draw and change a sketch by hand in the app
  ([sketch editor](docs/sketch-editor.md))
- holes: clearance, tapped, counterbored and countersunk holes for metric screws (M1.6 to M24, coarse
  and fine), with sizes from ISO tables, inch screws (#0 to 2", UNC/UNF/UNEF/8-UN) from ASME tables, and
  pipe ports (BSP G/Rp/Rc, NPT; taper ports get a 1:16 tapered bore); radial holes into shafts;
  threads on shafts, pipe ends and bores; modeled (helical) threads with a clearance for 3D printing;
  trapezoidal (Tr8x8(P2)) and ACME lead screws and nuts, start chamfers and DIN 76 undercuts; spotfaces,
  bolt circle and grid patterns, ISO 286 toleranced holes (H7); `bolt_joint` for the VDI 2230 preload,
  tightening torque and thread engagement. See [docs/holes.md](docs/holes.md).
- standard parts: ISO screws, nuts, washers and dowel pins, ball bearings, involute spur, helical and
  internal gears, racks, timing belt pulleys, roller chain sprockets, shaft collars, retaining rings,
  spline shafts, T-slot profiles, labelled with their designation; `fasten` puts matching screws (and washers
  and nuts) into drilled holes, seated and with the right length; inch socket head and flat head
  screws, nuts and SAE/USS washers (#4 to 1/2 in); set screws, threaded rod, nylon lock nuts, thin and
  flange nuts, spring washers, fine metric threads, inch hex cap and button head screws, and NdFeB
  magnets with a mass. See [docs/standard-parts.md](docs/standard-parts.md).
- 3D printing hardware: pockets for brass heat-set inserts, nut traps (with a slot to slide the nut in)
  and magnets, with print clearance; `fasten` fills them. See [docs/print-hardware.md](docs/print-hardware.md).
- text and logos: engrave or emboss part numbers and labels on flat faces or around cylinders, in
  any installed font or a built-in single-stroke font for CNC, and logos from SVG or DXF files; the
  text stays editable. See [docs/text.md](docs/text.md).
- sheet metal: bent parts from a base with flanges, hems and jogs, bend reliefs, boxes whose corners
  close, holes on any face, and the flat pattern from the K-factor (or your bend table) as a DXF with
  bend lines and bend notes; changing the thickness or a flange rebuilds both
  ([guide](docs/sheet-metal.md)); bent parts from STEP files unfold into flat patterns too; thickness
  by gauge, springback and the angle to bend to, press brake force and V die, a bend order, grain
  direction, the blank's mass and count per stock sheet, and a CSV press brake setup sheet; embosses,
  ribs, louvres, extruded holes for tapping and self-clinching nuts, studs and standoffs
- parametric: parameter spreadsheets and expressions; design variants run a table of sizes or a
  sweep of one parameter (or a grid of two), check, measure and export each against limits, pick the
  best and write a report, and keep the table in the document; goal seek finds the value for a target
  mass or size
  ([docs/variants.md](docs/variants.md))
- assemblies: add parts as links, mate them with joints (FreeCAD's Assembly workbench) with limits,
  screw, gear, belt and rack-and-pinion couplings, edit joints in place, check for collisions and
  clearances, motion studies that find the first colliding step (with an animated GIF), exploded
  views and drawings, the parts separated on a board, bill of materials, mass, centre of gravity and
  inertia, removing, replacing and patterning parts, holes in mating parts that don't line up
- dynamic simulation: an assembly over time as rigid bodies under gravity, motors, springs, dampers
  and forces, with joint limits and friction, a floor and contact between parts, also in holes,
  hollows and inside corners (a pin drops into its hole, a ball stays in a bowl); gears, belts, racks
  and screws couple their joints, and distance, parallel, perpendicular and angle joints hold; joint
  and tooth forces, motor torque, power and work, events with their times, a CSV of every sample and
  an animated GIF; and the forces on one part at its worst moment, ready for a stress analysis
  ([docs/dynamics.md](docs/dynamics.md))
- files: STEP, IGES, BREP, STL, OBJ and 3MF import/export
- meshes: measure imported STL/OBJ/3MF/PLY meshes (volume, watertightness), repair them, convert
  them to editable solids, scale and combine them ([guide](docs/meshes.md))
- 2D: DXF and SVG drawings import as sketches; faces, sections and projections export as DXF or SVG
  for laser, waterjet, plasma and CNC-router cutting (see [2D drawings](docs/dxf-svg.md))
- drawings: dimensioned engineering drawings (TechDraw) on ISO sheets with grid zones and a filled-in
  title block (general tolerance, surface finish), views in first- or third-angle projection, overall
  dimensions, hole callouts and positions, centre lines, section (also offset and aligned), detail and
  broken views (zigzag or S-breaks), tolerances and ISO 286 fits, GD&T (datums, datum targets, feature
  control frames with composite rows, projected and common zones) and surface
  texture symbols, notes, and a parts list with balloons for assemblies; revision and hole tables,
  status stamps, view labels, ISO 2768 tolerance tables and a release check; ISO and ANSI sheets; exported
  as PDF (also every page in one file), SVG and layered DXF, also without the GUI ([guide](docs/drawings.md))
- manufacturing checks: 3D printing (FDM/SLA overhangs, bridges, thin walls, small holes, build volume,
  print orientation) and CNC milling, sheet metal and injection moulding (corner radii, undercuts, drill
  sizes, draft); the web app highlights each issue's faces. See [docs/dfm.md](docs/dfm.md).
- CNC toolpaths: facing, pockets (offset or adaptive), rest milling with smaller end mills, drilling,
  thread milling and rigid tapping of the holes the hole tool made, 45 degree chamfers with a V-bit, and cut-outs and the outline with holding tabs,
  milled from the top with FreeCAD's CAM workbench, and from the bottom in a second setup after
  turning the stock over (with how to zero it again); feeds and speeds from the stock material and the
  end mill; G-code for Grbl, LinuxCNC, Mach3/4, Marlin, Fanuc or Haas, or for your own machine once it
  is saved (tool numbers, offsets, limits, travel, start and end lines), in mm or inches, with coolant, Z
  probing on a touch plate or an air cut; the machining time with acceleration; a material-removal simulation that
  finds gouges and rapids through the stock; an SVG preview and a setup sheet. See
  [docs/cam.md](docs/cam.md).
- CNC lathe programs for round parts, for Fanuc, Haas or LinuxCNC: the profile read from the solid, facing, roughing,
  finishing with nose radius compensation, grooves, drilling and boring, threads and parting off, a second setup when
  the chuck end needs one; each program read back and checked against the part. See [docs/turning.md](docs/turning.md).
- slicing for 3D printing: G-code (or Prusa binary G-code, or a Bambu .gcode.3mf) from the slicer you
  have installed (PrusaSlicer, OrcaSlicer, Bambu Studio, ElegooSlicer; CuraEngine experimental) with its
  profile for your printer, with print time, filament and cost, and a bed-size check for common printers;
  a rough estimate when no slicer is installed; pauses and filament changes at a height, and a reader
  for G-code files (size on the bed, layers, temperatures, pauses). 3MF exports keep names, colours,
  materials and assemblies as multi-part objects. See [docs/printing.md](docs/printing.md).
- efficient 3D printing: a print plan for a part (the orientation, the slicer settings for a fast,
  strong or fine print, supports and brim, and the design changes that save support, filament and time,
  with what each saves), and the design rules of printing for your material and nozzle (walls, holes,
  fits, overhangs, warping, strength); the changes made for you (holes that print to size, teardrop
  holes, a bottom chamfer, mouse ears, hollowing for resin), parts split to fit the printer with pin
  holes, and calibration prints. See [docs/print-design.md](docs/print-design.md).
- manufacturing cost estimates: a rough price per part and per batch (1, 10, 100) for 3D printing in
  plastic or metal, CNC milling (with drilling and tapping), CNC turning from bar (round parts found
  from their faces), laser-cut sheet metal or plate, and injection moulding with the mould's cost
  (size, complexity, side actions for undercuts) and the cycle from the wall; surface finishes by area;
  material, machine time and setup costs, every rate adjustable, and your shop's rates, prices and
  markup saved in the project; the last slicer and toolpath times reused; a comparison of the
  processes that suit the part, with moulding's break-even quantity; and the cost of a whole assembly:
  made parts, bought standard parts with price breaks, sheet metal nested on stock sheets and fitting
  labour, with the largest costs; quote sheets (.md, .csv) to share, and costs in the bill of
  materials; an estimate, not a quote. See [docs/part-cost.md](docs/part-cost.md).
- simulation: which analysis answers which question, and how they work together, is in
  [docs/simulation.md](docs/simulation.md)
- stress analysis (FEA): will the part hold? Fixed, sliding, symmetry (at any angle), moved and
  elastic (spring) faces; forces, pressures, torques, moments, remote and bearing loads, its own
  weight, spinning, heating and faces held hot or cold; mesh refinement at faces, edges and points;
  peak von Mises stress and deflection with where they are, the safety factor against yield and a
  colour stress plot (also on the part in the web app's 3D view), solved with Gmsh and CalculiX like
  FreeCAD's FEM workbench; natural frequencies and mode shapes with a resonance check against a motor's
  speed; linear buckling factors; a fatigue check for loads that repeat (safety factor and estimated
  life), a fracture check for brittle materials such as cast iron, a mesh-convergence check with a
  warning when the peak sits in a sharp inside corner, large deflections for thin parts that bend
  a lot, yielding (plasticity: how far the part gives, and what stays bent when the load is taken
  off), and moving parts that only their own inertia holds (inertia relief), with the loads a dynamic
  simulation found. See [docs/fem.md](docs/fem.md).
- stress analysis of several parts together, each with its material, bonded or in contact with
  friction: each part's stress and safety factor and the force every connection carries. See
  [docs/fem-assembly.md](docs/fem-assembly.md).
- vibration, shock and drop: how much a part moves and whether it holds when it is shaken over a
  range of frequencies, hit by a shock pulse or dropped on a floor, with damping. See
  [docs/vibration.md](docs/vibration.md).
- heat transfer (FEA): how hot does the part get? Heat sources (power or flux on faces, or generated
  inside the part), cooling by air or liquid (convection), radiation and faces held at a temperature;
  the steady state, or warming up and cooling down over time; the hottest and coldest points, the heat
  through every condition with its balance, the thermal resistance of a heat sink, a check against a
  temperature limit, the time to reach a temperature, and a colour temperature plot (also on the part
  in the web app's 3D view); the thermal stress of the result with the stress analysis. See
  [docs/heat.md](docs/heat.md).
- topology optimisation: where material can be removed from a part while it stays stiff under its
  loads; the result is a mesh to remodel from, with a stress check of it. See
  [docs/topology.md](docs/topology.md).
- flow analysis (CFD): the flow of air, water or another fluid around a part (drag, lift, the wind's
  force and moment, with a fixed or moving ground) or through one (pressure drop, loss coefficient, how
  the flow divides between outlets), laminar or turbulent, with a colour picture of speed or pressure
  on a cut through the flow or of the pressure on the walls (also on the part in the web app's 3D
  view), solved with OpenFOAM, which you install separately. See [docs/cfd.md](docs/cfd.md).
- simulation in the app: a dynamics run plays in the 3D view on a timeline, with charts of joint
  positions, speeds, forces, torque, power and energy; every analysis is kept as a study that can
  be run again after the model changed, old and new numbers side by side. See
  [docs/simulation-app.md](docs/simulation-app.md).
- hand calculations: ISO 286 fits and press fits (holding torque, shrink temperature), tolerance
  stack-ups (worst case and RSS), bearing life (ISO 281), shaft strength, fatigue under repeated loads
  (endurance limit, notch factors, safety factor and life in cycles, also from a stress analysis), DIN 6885
  keys with the keyway cut into the shaft or hub, beams and timing belt drives. See
  [docs/engineering.md](docs/engineering.md).
- view: screenshots for vision models (rendered on the server when FreeCAD runs without its GUI)
- looks for show: appearances from a library (woods, metals, plastics, glass, paints, stone), the
  environment (backdrop, lights, floor, shadows, reflections; ten ready-made or described) and
  rendered pictures ([guide](docs/appearance.md))
- escape hatch: `run_python` (asks for your approval) and `inspect_api` for FreeCAD API lookup

</details>

## What works and what doesn't yet

OpenFillet is young: its first public release was in December 2026, and until 1.0 a minor version may
change settings, tool names and the MCP surface (the [changelog](CHANGELOG.md) lists what each release
changed). This is what to expect; each guide in [docs](docs/) lists its own limits in more detail.

**Tested.** CI builds parts with the tools in FreeCAD 1.0 and the latest FreeCAD release, on Linux: each
of the 53 benchmark tasks has a reference solution that must pass its geometric checks, and the README demo
runs there as a test. The unit tests and the installers also run on macOS and Windows. FreeCAD 0.21 is
supported on a best-effort basis.

**Slicing.** `slice_for_print` has been run here with PrusaSlicer 2.7 on Linux. OrcaSlicer, Bambu Studio,
ElegooSlicer and CuraEngine (experimental) are tested against captured output, not the real programs yet
([docs/printing.md](docs/printing.md#limits)).

**Depends on the model.** The tools are the same for every model, but how well a part comes out is up to
the model you choose. Models with tool calling and vision do best. No benchmark results for real models are
published yet ([docs/results.md](docs/results.md)), and local models have not been measured.

**Not tried by hand on macOS and Windows yet.** The desktop app, the consent dialog and saving keys in the
system's secure storage have been used for real on Linux only. If you try them on a Mac or on Windows,
please [say how it went](https://github.com/Amir-Parsian/openfillet/issues/new/choose).

**Not supported yet:**

- Modelling: variable-radius fillets, extension and torsion springs, splitting with a curved surface
  ([more modelling](docs/modeling.md#limits)).
- Sketch editor: splines and ellipses as drawing tools, fillet, extend, mirror and patterns inside the editor,
  dragging several things at once, touch gestures; steps other than dragging take about half a second from
  300 lines ([sketch editor](docs/sketch-editor.md#limits)).
- Holes: holes on curved faces other than the outside of a cylinder, angled holes, taper threads modeled
  as helices, ISO 6410 thread lines in section views ([holes](docs/holes.md#limits)).
- Text: several lines in one call, text inside bores or on cones and spheres, logos on curved faces
  ([text](docs/text.md#limits)).
- Feature recognition: threads (modelled or cosmetic) on imported parts, holes in curved walls other than
  cylinders, freeform pockets ([feature recognition](docs/feature-recognition.md#limits)).
- Sheet metal: flanges on a flange's side edges, forms other than embosses, ribs, louvres and extruded
  holes, unfolding parts with rounded edges ([sheet metal](docs/sheet-metal.md#limits)).
- Assemblies: FreeCAD's own exploded-view objects ([assemblies](docs/assemblies.md#limits)).
- Dynamic simulation: flexible parts, backlash and losses in gears, belts and screws, belt tension and
  the separating force of gear teeth, features smaller than about 1/35 of a part in contact
  ([dynamic simulation](docs/dynamics.md#limits)).
- Hands-on mode: parts that reach into each other's holes and hollows (they touch as their convex hulls),
  gears, belts and screws, flexible parts; it is for feel, and the dynamic simulation is for numbers
  ([hands-on mode](docs/hands-on.md#limits)).
- Design variants: features switched on or off per variant; variants change parameter values only
  ([variants](docs/variants.md#limits)).
- Standard parts: threads on screws and nuts (plain shanks and bores), inch set screws and lock nuts,
  bevel and worm gears; bearings and T-slot profiles are simplified inside ([standard parts](docs/standard-parts.md#limits)).
- Stress analysis: plasticity for one solid and one load application only (no cyclic plasticity, creep
  or fracture); fatigue is a stress-life estimate for one load that repeats; buckling is linear
  (buckling factors, no post-buckling) ([stress analysis](docs/fem.md#limits)). Several parts together
  are elastic only, without bolt preload, press fits or sliding to a new position
  ([several parts](docs/fem-assembly.md#limits)).
- Vibration: random vibration (PSD), loads out of step with each other, a measured shock history,
  rebound after a drop ([vibration](docs/vibration.md#limits)).
- Topology optimisation: one load case, stiffness as the only goal, no manufacturing constraints
  (draw direction, overhangs); the result is a mesh to remodel, not an editable solid
  ([topology optimisation](docs/topology.md#limits)).
- Heat transfer: one solid of one material with constant properties; the convection coefficient is
  your estimate (the flow analysis does not compute it), radiation goes to the surroundings only, and
  joints have no contact resistance ([heat transfer](docs/heat.md#limits)).
- Flow analysis: steady, incompressible flow of one fluid only: no heat, free surfaces, moving parts or
  supersonic flow; the drag of smooth rounded shapes at high Reynolds numbers comes out too low; a flow
  through a part needs the fluid's volume as a solid; run on Linux only so far
  ([flow analysis](docs/cfd.md#limits)).
- Hand calculations: fatigue of welds, plastics and printed parts, shaft deflection between bearings,
  angular contact and tapered bearings, V-belts and chains
  ([engineering calculations](docs/engineering.md#limits)).
- CNC: setups on the part's sides (only top and bottom), countersinks and chamfers other than 45 degrees, 3D
  surfaces (only flat floors and vertical walls), more than one end mill per program
  ([CAM](docs/cam.md#limits)); lathes with driven tools, a sub-spindle or a tailstock
  ([turning](docs/turning.md#limits)).
- The add-on's panel has no version history; its **Undo turn** goes back one request at a time
  ([history](docs/history.md)).
- FreeCAD from Flatpak or snap cannot be the engine (see [Install and start](#install-and-start)).

**Check before you make a part.** The manufacturing checks are heuristics that catch common mistakes; they
don't promise that a part will print or machine ([docs/dfm.md](docs/dfm.md)). Mass assumes a uniform, solid
material. The stress and vibration analyses are design checks rather than certifications: they idealise
supports, joints and materials, and the fatigue check is an estimate from typical values. They need Gmsh and
CalculiX ([docs/fem.md](docs/fem.md)). The heat transfer analysis uses the same two programs and depends on
the convection coefficient you assume ([docs/heat.md](docs/heat.md)). The flow analysis is an estimate on a
coarse mesh with a turbulence model, good for comparing shapes; it needs OpenFOAM
([docs/cfd.md](docs/cfd.md)). Check dimensions yourself.

**Still changing.** Settings, tool names and the MCP surface may change before 1.0; the
[changelog](CHANGELOG.md) will say when they do.

## Install and start

**The easy way:** download the installer for your computer from the
[latest release](https://github.com/Amir-Parsian/openfillet/releases/latest) and open it: the setup
program on Windows, the disk image on macOS (drag OpenFillet to Applications), the AppImage on Linux.
It brings its own Python and needs no administrator rights; on its first start OpenFillet offers to install
FreeCAD. Step by step, with what to do when Windows or macOS warns about a downloaded program:
[Download the installer](docs/install.md#download-the-installer).

**To uninstall**, choose **Settings → This computer → Uninstall OpenFillet** in the app, use
**Settings → Apps** on Windows, or run `openfillet uninstall` (`--dry-run`, `--yes`, `--json` for scripts
and AI agents). Your projects and settings are kept unless you ask. See [Uninstall](docs/install.md#uninstall).

**From a terminal**, one line installs OpenFillet for you, without administrator rights, and offers to
install FreeCAD if you don't have it yet.

Linux and macOS:

```bash
curl -LsSf https://raw.githubusercontent.com/Amir-Parsian/openfillet/main/install.sh | sh
```

Windows (PowerShell):

```powershell
powershell -ExecutionPolicy ByPass -c "irm https://raw.githubusercontent.com/Amir-Parsian/openfillet/main/install.ps1 | iex"
```

Then start it:

```bash
openfillet
```

The installer uses pipx or uv if you have one, otherwise a private environment of its own, and puts
`openfillet` on your PATH (on Windows also in the Start menu). It needs Python 3.8 or newer, uv, or
FreeCAD's own Python. If no FreeCAD is found, it offers to install the official release: the AppImage
on Linux, FreeCAD.app in `~/Applications` on macOS (or Homebrew), a per-user install on Windows (or
winget). What goes where and the installer's options: [docs/install.md](docs/install.md). To update, run
the installer again; to remove OpenFillet, run `openfillet uninstall`.

With pipx or uv, install it yourself:

```bash
pipx install openfillet          # or: uv tool install openfillet
openfillet install-freecad       # only if you don't have FreeCAD yet
```

OpenFillet uses [FreeCAD](https://www.freecad.org/downloads.php) 0.21 or newer as its engine (1.0+
recommended; assembly joints need 1.0+). `openfillet install-freecad` downloads FreeCAD's latest
release from FreeCAD's GitHub, checks the download against the SHA-256 digest GitHub lists for it and
installs it for you alone; if you start
`openfillet` in a terminal without FreeCAD, it offers to do that for you.

For the newest code instead of the last release: `pipx install git+https://github.com/Amir-Parsian/openfillet`,
or without installing, from a clone of this repository:

```bash
python -m openfillet
```

The app starts FreeCAD in the background and opens its window. On first start it shows a welcome
screen: **Open sample project** plays a recorded demo (no API key needed; the copilot's replies are
replayed from a recording, the CAD work is real), and the template cards start a project with a request
in the message box. To chat with the copilot yourself, add a model under **Settings** (see
[Set up a model](#set-up-a-model)); if you send a message before that, the app shows how to connect one.
**Templates & demos** in the sidebar brings the welcome screen back. See [First run](docs/first-run.md).
To stop, close the window or choose **Quit**; FreeCAD stops with it.

**Finding FreeCAD.** The app looks for the FreeCAD that worked last time, then `freecadcmd` or
`freecad` on your `PATH`, then the usual places: `/Applications/FreeCAD.app` on macOS,
`Program Files\FreeCAD *` on Windows, `/usr/bin`, `/opt` and AppImages in `~/Applications`,
`~/Downloads` and `~/Desktop` on Linux, what `openfillet install-freecad` installed, and an active conda
environment. If yours is somewhere else,
name the program, the installation folder, the AppImage or the macOS app bundle:

```bash
openfillet --freecad ~/Apps/FreeCAD_1.0.2.AppImage
```

`OPENFILLET_FREECAD` does the same as `--freecad`. To see what the app finds and whether it starts:

```bash
openfillet --check
```

Flatpak and snap packages of FreeCAD are sandboxed and cannot be used as the engine; use the
AppImage, the installer, a distribution package or conda instead.

**The window.** `--window` chooses how the app is shown; the default takes the first that is available:

| `--window` | What you get |
|---|---|
| `native` | a native window through [pywebview](https://pywebview.flowrl.com), if it is installed (`pip install pywebview`) |
| `app` | a Chrome, Edge, Chromium, Brave or Vivaldi window without tabs or address bar, with a browser profile of its own (set `OPENFILLET_BROWSER` to pick the browser) |
| `browser` | a tab in your default browser; stop the app with **Quit** in the page |
| `none` | no window: the app prints an address to open |

Starting `openfillet` again while it runs opens another window on the running app. `openfillet-app`
is the same program without a console window, for a desktop shortcut on Windows.

**Where things are kept.** Settings are in `~/.config/openfillet/config.json` (`%APPDATA%\openfillet`
on Windows; the model services you allowed are in `consent.json` beside it, API keys in your system's
secure storage) and projects in `~/.local/share/openfillet/projects` (`%LOCALAPPDATA%\openfillet\projects`).
`--config FILE` and `--data DIR` (or `OPENFILLET_CONFIG` and `OPENFILLET_DATA`) choose other places.
If the engine does not start, its output is in `.app/engine.log` in the projects folder.

OpenFillet also runs as a chat panel inside FreeCAD's own window: see [The FreeCAD add-on](docs/addon-panel.md).

## Set up a model

1. Click **Settings** at the bottom of the project list (the app shows a reminder until a model is set
   up). The defaults include Anthropic, OpenAI, Gemini and Ollama; the local Ollama is selected until you
   choose another. Use **Add** for other presets.
2. Enter an API key. The key is kept in your system's secure storage (macOS Keychain, Windows Credential
   Manager, or the Secret Service keyring on Linux through `secret-tool`) and is never sent back to the
   page. Without secure storage it is saved in the settings file with owner-only permissions, and
   Settings says so. Keys an earlier version saved in the file move to secure storage on the next start.
   Alternatively, leave the field empty and set the named environment variable before starting the app
   (for example `ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `GEMINI_API_KEY`); it is read only after you allow
   that service (see [What is sent](#what-is-sent-to-the-model-provider)).
3. Click **Fetch** to list the models your account can use, then **Test connection**.
4. **Save**. Pick the model per project from the drop-down at the top; **Use this model by default** in Settings
   chooses the one new projects start with.

For a local model, start Ollama (`ollama serve`), pull a model with tool-calling support, and select the
*Ollama (local)* profile. Small local models often struggle with 30+ tools. In **Settings → Behaviour →
Enabled tools**, you can disable tools you don't need.

The system prompt and tool definitions take about 23k tokens on every request; the specialised tools
(drawings, assemblies, the analyses, CAM, printing, costing and others) wait until the model asks for
them. When the profile's context window is small, about 15k: the 2D export, manufacturing check, mesh,
material, shaping and sketch rework tools wait too. Both are more than the context Ollama gives a model by default
(4k tokens on GPUs with less than 24 GiB), and Ollama silently cuts what does not fit. The *Ollama (local)* profile therefore talks to Ollama's native API and asks for the
profile's **Context window** as `num_ctx` (32k tokens when left on *Automatic*; more needs more GPU
memory). Ollama's OpenAI-compatible `/v1` endpoint cannot set it; to use it anyway, put `"num_ctx": 0` in
the profile's options and raise the server's context instead (`OLLAMA_CONTEXT_LENGTH=32768 ollama serve`).
For other local servers (LM Studio, llama.cpp, vLLM) load the model with at least that context and set
the profile's context window to match. When a request does not fit the profile's context window, the
copilot says so instead of letting the server cut it: a turn whose fixed prompt alone does not fit is
refused.

## Use it

Create a project, add CAD files if you have some, type a request and press **Enter**:

![A request typed into the chat; the copilot's tool calls stream in and the plate appears in the 3D
view](docs/images/demo.webp)

Some examples:

- *"Make a 60 × 40 × 20 mm enclosure with 2 mm walls, open at the top, and 3 mm fillets on the outside
  vertical edges."*
- *"Add four M3 mounting holes 5 mm from each corner of the base, counterbored for socket head screws."*
- *"Add an M5 tapped hole, 10 mm deep, in the middle of the top face."*
- *"Fillet the selected edges with 1.5 mm."* (click the edges in the 3D view first)
- *"Make the wall thickness a parameter so I can change it later."*
- *"What is the volume and mass of this part in aluminium?"*
- *"Make the bracket 6082 aluminium and the bolts stainless, then give me the assembly's mass, centre
  of mass and inertia."*
- *"Assemble the housing, bearing and shaft: bearing flush in the housing bore, shaft through the
  bearing. Then check for collisions and write a bill of materials to bom.csv."* (see
  [Assemblies](docs/assemblies.md))
- *"Let the arm fall onto its stop: how fast does it hit, and what torque would a motor need to lift it
  back in half a second?"* (see [dynamic simulation](docs/dynamics.md))
- *"Run the crank at 300 rpm, take the forces on the connecting rod at its worst moment and check its
  stress."* (see [dynamic simulation](docs/dynamics.md#loads-for-a-stress-analysis))
- *"Check the bracket for FDM printing and fix what would fail."* (see [manufacturing checks](docs/dfm.md))
- *"Make the bracket efficient to 3D print in PETG, then slice it for my Prusa MK4."* (see
  [designing for 3D printing](docs/print-design.md))
- *"Fix the two bolt holes and hang 200 N from the end of the arm: will it hold in PLA? Thicken it until the
  safety factor is 2."* (see [stress analysis](docs/fem.md))
- *"The bracket sits on a machine that shakes at 2 g between 20 and 500 Hz: does it hold?"* (see
  [vibration](docs/vibration.md))
- *"The bracket is bolted at the two holes and carries 800 N at the end. Where can I remove half the
  material?"* (see [topology optimisation](docs/topology.md))
- *"The underside takes 15 W from an LED and the rest cools in 25 °C air: how hot does it get? Add fins
  until it stays under 70 °C."* (see [heat transfer](docs/heat.md))
- *"How much drag does the housing have in air at 60 km/h?"* / *"12 L/min of water goes in at the big port:
  what is the pressure drop, and how much comes out of each outlet?"* (see [flow analysis](docs/cfd.md))
- *"Export the body as STEP and STL to ~/exports."*
- *"Import outline.dxf, pad it 3 mm and add the holes."* / *"Export the top face as DXF for laser cutting."*
- *"Make an A3 drawing with front, top, right and iso views, dimensions and hole callouts, and export
  it as PDF and DXF."* See [engineering drawings](docs/drawings.md).
- *"Model this bracket from the attached drawing."* (with a photo, sketch or PDF drawing attached; see
  [Images and drawings](docs/attachments.md))

Tips:

- **↶ Undo** (Ctrl+Z) reverts the last change, a request or a command, one at a time; **↷ Redo** (Ctrl+Y)
  brings it back, and **History** restores any earlier version.
- With a vision model, the copilot takes its own pictures of the model to check its work.
- `run_python` asks for approval before running. Choose *Always allow in this chat* or enable
  auto-approve in **Settings → Behaviour**.
- **Settings → Behaviour → Custom instructions** adds house rules to the system prompt, for example
  *"Always use PartDesign. Default fillet 0.5 mm."*
- **⋯ → Compact conversation** summarizes the conversation so far for the model; see
  [Long conversations](#long-conversations).

### Long conversations

Every request sends the conversation to the model, and models have a limit on how much they can read at
once (the *context window*). When a request would use more than 70% of it (after leaving room for the
reply), the copilot compacts the conversation, cheapest step first:

1. it replaces screenshots in tool results, and images and PDFs you attached, older than the last 6 turns
   with a short note;
2. it drops the document summaries (`<freecad_context>`) from all but your latest message;
3. it shortens long tool results older than the last 6 turns to their start and end;
4. if that is not enough, it asks the model (one extra request without tools) to summarize the older turns
   into a note: goal, objects and their roles, decisions and parameters, your preferences and open issues.

Only what is sent to the model changes. The app, exported transcripts and saved
conversations keep the whole history, and a saved conversation remembers its compaction. Compaction
happens in steps, not on every request, so prompt caching keeps working between them. If the provider
still answers that the conversation is too long, the copilot compacts harder and retries once.

Settings (**Settings → Behaviour**): turn automatic compaction off, change how many recent turns stay
verbatim and the share of the context window that triggers it, and pick a cheaper model for the summaries
(*Summarize with*). Each profile has a **Context window** field: *Automatic* uses the known size for the
model (or 128k tokens, adjusted when a provider reports its real limit). Set a smaller value to compact
earlier and keep each request cheaper; for local models, set it to the server's context length (an
Ollama profile sends it as `num_ctx`). In `config.json` these are `context_management`, `keep_recent_turns`,
`compact_threshold` (0.7 = 70%), `summary_profile` (a profile name or id) and each profile's
`context_window`.

### Cost and limits

Under the chat, the app shows each request's tokens (and how many came from the provider's prompt
cache) with an estimated cost, plus the conversation's and the project's; **⋯ → Usage and cost…** has
the details. The CLI (`/usage`) shows the same. Prices come from a built-in table
of list prices (a profile can set `price_in_per_mtok` and `price_out_per_mtok`); other models show
"price unknown". **Settings → Behaviour → Cost and limits** sets budgets per request, per day and per
project, in dollars or tokens: the copilot warns at 80% and pauses at the limit, with a way to continue.
A loop guard stops tool loops that repeat the same call, keep failing or stop changing the model. See
[docs/cost.md](docs/cost.md) for where the tokens go and what each setting saves.

### What is sent to the model provider

**OpenFillet asks before it sends anything to a model service outside your computer**, also for
**Fetch** and **Test connection**: a dialog in the app names the service and
everything it would receive, and nothing is sent until you allow it. It asks once per service, and again
if you point a profile at another host or a new version sends other kinds of data. Local servers
(`localhost`, such as Ollama or LM Studio) are not asked about. Withdraw a permission under **Settings →
Behaviour → Model services you allowed**. On the command line, `chat`,
`models` and `bench` take `--allow-remote` (this run only), or allow a service once with
`openfillet consent --grant PROFILE`. Details: [docs/addon-index.md](docs/addon-index.md).

What the service receives: your messages, a short summary of the active document (object names, types, sizes and materials) and
your selection, plus tool results (geometry data and, if used, screenshots) and the images and PDFs you
attach to a message. Your FCStd files are not uploaded. When a long conversation is summarized, its text goes to the model chosen under *Summarize with*
(by default the one you are using). Switch off the document summary under **Behaviour** if you prefer.
Files you add to a project stay on your computer (or, with `serve`, on the server running the app);
the model provider sees the same kind of summaries plus the names of the project's files, the faces
and edges you picked, and the images `capture_view` renders.
With an MCP client, the client decides what it sends to its own model: the tool results and, if it
reads them, the document summary and the copilot's prompt.

**The computing happens on your computer.** The model decides what to do and explains the results, but it
does not work them out: geometry, drawings, stress, vibration, heat and flow analysis, dynamic simulation, slicing, toolpaths and the
calculations are computed by FreeCAD and the programs their guides name (Gmsh and CalculiX, OpenFOAM, your
slicer),
on your machine and without a network. Only the conversation with the model goes out, and with a local
model (Ollama, LM Studio) the app works offline.

## Materials and mass

Ask the copilot to set a material ("make it 6061 aluminium", "PETG", "7850 kg/m³") and it is saved in
the FCStd file. `mass_properties` then reports volume, mass, centre of mass, the inertia tensor about
the centre of mass, principal moments and axes, and radii of gyration, with units in every key. It
applies global placements and counts every link instance in an assembly. Generic names such as
"aluminium" or "stainless steel" pick a typical grade, and the copilot says which.

The material library has 104 materials in 17 categories: wrought and cast aluminium, carbon, alloy and
stainless steels, cast irons, copper alloys, titanium, nickel alloys, magnesium, zinc, engineering and
printing plastics, rubbers, laminates, glass, ceramics, concrete and woods. Each has the properties the
analyses read (density, Young's modulus, Poisson's ratio, yield, tensile and compressive strength,
elongation, measured fatigue strength where one is published, thermal expansion, conductivity and
specific heat), the condition they belong to, and its sources. The stress analysis, fatigue and bolt
checks, sheet metal, CAM and cost estimates read from it, and `list_materials` looks a material up,
lists a family or ranks materials by a property ("which plastic is stiffest?"). The values are typical
or standard minimums for first-pass analysis, not certified design values. See
[docs/materials.md](docs/materials.md) for the tables, their sources, name matching and how materials
are stored on FreeCAD 0.21 and 1.0+.

## The app: projects, uploads, 3D view and downloads

How you work in the app:

1. **Create a project.** Each project holds one model, its files and its conversation. To rename one,
   double-click its name in the project list (or press F2 on it); **⋯ → Rename / edit…** also changes the
   description.
2. **Upload CAD files.** Use the button, or drag files onto the page. STEP, IGES, BREP, STL, OBJ, 3MF,
   PLY and FreeCAD `.FCStd` files are added to the project's model straight away, so you can ask about
   them ("what is the wall thickness?") or change them ("add four M5 holes 8 mm from the corners").
   DXF and SVG drawings become sketches ("pad this outline 3 mm"); they never set the download name or
   format, which come from the first 3D file.
3. **Look at it in the 3D view** next to the chat. Drag to orbit, right-drag (or Ctrl+drag) to pan,
   scroll to zoom; **Fit** and the standard views (Iso, Front, Top, Right, Back, Bottom, Left, or the
   keys 0 to 6 and F, as in FreeCAD) are in the view's toolbar. **Edges** shows or hides the edges, and
   **Objects** hides objects in the view only (the model and downloads don't change). The view updates
   while the copilot works and after uploads and **Undo**; what changed is tinted for a moment.
   **⟩** hides the view; the slim **3D view** bar brings it back.
   The **view cube** in the corner turns the view: click a face, an edge or a corner (or drag it to
   orbit). **Grid** (G) shows a grid on the XY plane, labelled with its spacing in mm, and the triad
   shows the axes. **Perspective** (P) switches from the default orthographic view; scrolling zooms
   towards the pointer in both. **Section** cuts the model across X, Y, Z or the plane of a selected
   face: drag the slider or type the offset, **Flip** keeps the other side, and the cut faces of solids
   are hatched. **Measure** (M): click two points, vertices, edges or faces for the distance with ΔX,
   ΔY, ΔZ (or the angle between two faces), or one edge for its length and radius. Clicks snap to
   vertices, edge midpoints and circle centres, and Esc clears. Exact values come from FreeCAD; values
   worked out from the displayed mesh are labelled approximate. **Hands-on** (H) gives the parts
   their weight and puts them on a floor: drag a part to lift it, push it or move it on its joint, and
   read how hard your hand pulls; Esc puts everything back ([Hands-on mode](docs/hands-on.md)).
   **Environment** sets the backdrop, lights and floor the model stands in
   ([Appearances and environments](docs/appearance.md)), and after a dynamic simulation a timeline
   under the view plays the run ([Simulation in the app](docs/simulation-app.md)). Drag
   the bar between the chat and the view (or focus it and use the arrow keys) to share the width; the
   button beside the app name hides the sidebar, and the slim **Projects** bar brings it back.
4. **Pick faces and edges.** Click a face or edge to select it, Shift+click to add more, Esc to clear.
   The selection shows above the message box (for example `bracket: Face6, Edge3`) and is sent with
   your next message, so *"fillet these edges by 1 mm"* or *"what is the area of this face?"* works.
   After the copilot changes an object, its face and edge names can change, so its selection is cleared.
   **Properties**, under the design tree, show what you picked last: for a face its surface type, area,
   centre and normal (or radius, diameter and axis), for an edge its length and direction (or radius,
   diameter and centre), then the object's size, volume, area, centre of mass, material and mass, and
   its parameters in FreeCAD's groups, with the expressions that drive them (`= Params.thickness`).
   Clicking an object in the design tree shows its properties too, also for objects the 3D view does
   not draw, such as sketches (with their constraints and whether they are fully constrained). The
   panel follows the copilot's changes; its header folds it away.
   **Change values there:** click a value, type `12`, `12 mm`, `0.5 in`, `30 deg` or an expression such
   as `=Params.thickness * 2`, and press Enter (Esc cancels). Yes/no properties are checkboxes and
   choices are menus. A sketch's dimensions are listed under *Dimensions* and change the same way;
   click the object's name to rename it. ✕ next to an expression removes it and keeps the value.
   Read-only properties (a one-sided Pad's second length) cannot be changed, and a value the model
   cannot take (a fillet too large for its edge) is rolled back with FreeCAD's message under the field.
   In the design tree, the selected feature of a Body has buttons to move it up or down in the history
   and to suppress it (suppressed features are struck through). See [docs/editing.md](docs/editing.md).
5. **Use the commands for the selection.** The ribbon under the project's title shows what you picked
   and the commands that suit it:
   - **Edges:** Fillet and Chamfer (edges of one part).
   - **Faces:** Hole (one flat face; screw clearance, tapped or plain, at the point you clicked or the
     face's centre, through or to a depth, with a counterbore or countersink) and Shell (hollow the
     part, leaving the selected faces open).
   - **Nothing selected, a flat face or a sketch:** New sketch, Sketch on face and Edit sketch open the
     [sketch editor](docs/sketch-editor.md); double-clicking a sketch in the design tree does too.
   - **Sketch:** Extrude (along the sketch's normal, reversed or both sides) and Pocket (sketches in a
     Body).
   - **Feature:** Suppress or Unsuppress, Move (before or after another feature of its Body) and Set
     tip for PartDesign features; Re-attach for sketches (to XY, XZ, YZ or a face picked with the
     sketch, with an offset).
   - **Part:** Material (from the materials table), Colour, Appearance (a look from the
     [appearance library](docs/appearance.md), apart from the material), Mass (with the material's
     density) and Delete (asks first, and again if other features use the object).
   - **Assembly:** Explode (the parts moved apart along their joints), Board (the parts separated,
     lying side by side on a board) and Assemble (back to the assembly). They are there when a part
     of an assembly is selected, and with nothing selected when the model has one assembly
     ([docs/assemblies.md](docs/assemblies.md#exploded-views-and-parts-on-a-board)).
   - **Inspect:** Measure one face or edge (area, length, radius), or the distance and angle between
     two. **View:** Zoom to, Hide, Isolate and Show all change the 3D view only.
   - **Ask copilot:** suggested requests for the selection (for example *"Add four M4 clearance holes
     6 mm from the corners of this face"*); picking one puts it in the message box for you to edit.

   A command that needs something else says why in its tooltip (for example *"Holes go into flat
   faces"*). Each change works like a copilot change: it runs in one undo step, a change FreeCAD cannot
   make is rolled back with its error shown, **Undo** reverts the last one, and the copilot is told
   about your changes with your next message. While the copilot is working, the commands that change or
   measure the model are off.
6. **Download the changed model** with **Download**. The default is the format you uploaded, saved
   under the uploaded file's name (`bracket.step` comes back as `bracket.step`). The ▾ menu offers STEP,
   IGES, BREP, STL, OBJ, 3MF, PLY and FreeCAD. Files the copilot exports appear in the project's file
   list for download too, including DXF and SVG cutting files ("export the top face as DXF") and
   engineering drawings (PDF, SVG, DXF). SVG files have a preview button.

![Two edges picked in the 3D view and the ribbon's Fillet form for them](docs/images/ribbon.png)

![The Properties panel for a picked face: a cylinder of 40 mm diameter, then the part's size, volume,
material and mass](docs/images/properties.png)

![The drawing the copilot made and exported in the conversation above: front, top, right and iso views
with dimensions, hole callouts and centre lines on an A3 sheet with grid zones and a title block](docs/images/drawing.png)

**Search** with **Ctrl+K** (**⌘K** on a Mac) or the search field at the top of the sidebar. One box
finds:

- **commands**: new project, upload, download in any format, undo, redo, version history, stop, new,
  earlier or compacted conversations,
  the standard views, edges, panels, settings, switching the project's model;
- **what you can ask the copilot to do**, in your words: "round edges", "m5", "laser cut", "weight",
  "collision", "bom". Choosing one writes an example request into the message box ("Fillet the selected
  edges with a 2 mm radius.") for you to adjust and send. Nothing is sent by the search itself. Features
  whose tools are turned off in Settings say so, and choosing one opens that setting;
- **projects**, **objects in the model** (choosing one selects it for your next message and shows it in
  the design tree) and **project files** (SVG drawings open in the preview, others download).

Matching ignores case and accents, and finds words by their start, initials (`np`: New project), CamelCase
labels (`pocket sk`: PocketSketch) and typos (`filet`, `chamfre`). Before you type, the list starts with
what you used recently. If nothing fits, the last entry puts your words in the message box as a request
to the copilot. ↑ and ↓ choose, Enter runs, Esc closes.

![Search: "countersunk" finds the copilot's hole tool ("Holes for screws"), or puts the word in the message
box as a request](docs/images/search.png)

How it behaves:

- Every turn is saved: the model (`model.FCStd`), the uploaded files and the conversation stay in the
  project folder, and the app continues where you left off the next time you start it.
- **A project in one file.** **⋯ → Export project…** writes the model, its files, the conversations and
  the version history into one `.ofproj` file, as a backup or to move it to another computer;
  **Import project…** in the sidebar (or dropping the file on the app) adds it as a new project. The
  FreeCAD add-on has both in its **Projects** menu. From the command line, without FreeCAD:
  `openfillet project list`, `openfillet project export NAME` and `openfillet project import FILE` (see
  [Headless / CLI](#headless--cli)). See [docs/projects.md](docs/projects.md).
- If FreeCAD crashes, the app starts it again and tells you; the project is as it was after the last
  finished turn. If it crashes a fourth time within two minutes, the app stops and shows the engine's
  last output.
- **Every change is a version.** Each request, ribbon command, added file and restore saves a version
  of the model. **↶ Undo** and **↷ Redo** (**Ctrl+Z**, **Ctrl+Y** or **Ctrl+Shift+Z**, ⌘ on a Mac, when
  you are not typing) step through them. **History** lists every version with its time, what made it
  and a thumbnail, and restores (as a new version) or downloads any of them. The copilot is told with
  your next message. Old versions are pruned past `history_max_versions` (100) or `history_max_mb`
  (1024) in `config.json`; see [docs/history.md](docs/history.md).
- **Conversations are kept.** **⋯ → New conversation** archives the current one; **⋯ → Conversations**
  lists them to reopen, rename or delete. Reopening brings back the chat and its compaction for the
  copilot; the model is the project's and stays as it is (restore a version for an earlier model).
- **Stop** cancels the current request. If FreeCAD hangs in an operation and does not stop within 5
  seconds, the app ends it and starts it again with the project as last saved.
- Long conversations are compacted for the model automatically (see
  [Long conversations](#long-conversations)); **⋯ → Compact conversation** does it on request.
- When the copilot wants to run Python, the page asks you first (**Run**, **Always allow in this chat**,
  **Don't run**).
- With a vision model, the copilot checks its work with `capture_view`: FreeCAD runs without its 3D
  view, so the picture is rendered from the model's triangles (shaded faces and edges, like
  FreeCAD). The "current" view is the camera of your 3D view when you sent the message. `set_view`
  turns your 3D view, and colours from `set_appearance` show in it. The pictures show in the chat
  under their step; click one to see it full size. They are kept as files in the project's `images/`
  folder, so they are still there when you come back.
- **Retry** (under the last reply, or on an error) puts the model back to the version from before the
  last request and asks again; **Edit** (on any of your messages) does the same for that message and
  sends it changed, dropping the requests after it. The restore is a version of its own, so **Undo**
  brings the later model back. If the version from before the request is no longer in the history, the
  page asks whether to go on with the model as it is. The replaced conversation is kept in the
  project's `branches/` folder. Errors and **Stop** stay in the conversation after a reload.
- Very large models (over 2 million triangles at normal quality) are shown with a coarser
  tessellation; the view says so. Colours saved by FreeCAD itself come along when you upload an
  FCStd file; STEP colours are not read, so those parts get colours from a palette.
- The copilot's file tools only reach the project's folder, and it cannot switch to other documents.
- Assemblies download with their structure: in STEP each part is a component, and repeated parts are
  instances of one shape. Bills of materials the copilot writes appear in the file list.
- STEP, IGES and BREP can't hold meshes. If the model has meshes (from STL uploads, for example), those
  downloads leave them out and the page says so. Download STL, OBJ, 3MF or PLY to include them, or
  convert them to solids first: select the mesh and use **Convert to solid**, or ask the copilot
  (see [Meshes](docs/meshes.md)).

**Security.** The engine listens only on `127.0.0.1`, on a port chosen at start, and answers only
requests that carry the session token the app made for this start, so other users and programs on the
computer cannot use it. The token is kept in files only you can read (`.app/` in the projects folder)
and is gone when the app stops. The copilot's file tools only reach the project's folder, and Python
it wants to run needs your approval, but approved Python runs with your user's rights. Browsers
packaged as snaps or Flatpaks (Ubuntu's Firefox and Chromium) cannot read that folder, so on Linux the
default browser, and a snap browser's app window, get a sign-in address on `127.0.0.1` with a code
that works once and expires after three minutes instead.

### Run it as a web server instead

The same interface can be served to browsers, for example from a workstation to a laptop. FreeCAD does
the CAD work on the server:

```bash
openfillet serve --open
```

Like the app, `serve` finds FreeCAD and runs inside it (`--freecad PATH` or `OPENFILLET_FREECAD` pick
one). Then open the address it prints, `http://localhost:8765/login?token=...` (`--open` does that for
you). The token is new for each start; set `OPENFILLET_TOKEN` to keep one. The page works in Chrome, Edge
and Firefox 90 or newer and in Safari 14.1 or newer (macOS 10.14+, iOS 14.5+); an older browser shows a
message instead of an empty page. The server also prints where it keeps its settings and projects: the
app's folders (see *Where things are kept* in [Install and start](#install-and-start)), so the model
profiles, keys and projects are the same as in the app. `--config FILE` and `--data DIR` (or
`OPENFILLET_CONFIG` and `OPENFILLET_DATA`) choose others. Options: `--port`, `--data DIR`,
`--max-upload-mb` (default 512) and `--host`. You can reload the page or close it mid-turn; the
copilot keeps working and the page picks the turn up again.

Only browsers that opened that address can use the server: other users and programs on the computer
cannot. By default it listens only on `127.0.0.1`, rejects requests that name another host, and accepts
changes only from its own page. Running Python without asking can only be switched on in the settings
file (`"auto_approve_python": true`), not from the page. The server speaks plain HTTP: if you expose it
with `--host 0.0.0.0` or behind a proxy, put an HTTPS reverse proxy in front of it and list the public
name with `--allow-host`.

## Use from an MCP client

<!-- mcp-name: io.github.Amir-Parsian/openfillet-freecad -->

OpenFillet is also an [MCP](https://modelcontextprotocol.io) server. An AI app you already use, such as
Claude Desktop, Claude Code, Cursor or another MCP client, can then model in FreeCAD with the same
tools. The client's own model does the work, so OpenFillet's model profiles and API keys aren't used.
Tool calls get the same argument checks as in the app's chat: each change is one undo step, and a
change that fails or leaves invalid features is rolled back.

The client starts FreeCAD in the background (`openfillet mcp`), without a window. This suits
generating, inspecting and converting parts. `capture_view` renders the model in software, so vision
models can still check their work. Keep the result with `--save` or by asking the client to export it.

### Set it up

**The quick way:** in the app, **Settings → This computer → Use OpenFillet in other AI apps**, then
**Add** next to the AI app. From a terminal:

```bash
openfillet mcp-setup                  # which AI apps are here, and whether OpenFillet is in them
openfillet mcp-setup --add claude-desktop --add cursor   # or: --add all
openfillet mcp-setup --print          # the entry, to paste into another app
```

It knows Claude Desktop, Claude Code, Cursor, Windsurf, VS Code (Copilot), Gemini CLI, LM Studio and
Codex, and works from every kind of install, the downloaded installers included: the entry, called
`openfillet`, starts this copy of OpenFillet. `--root DIR` sets the folder for the files the app imports
and exports (default: `OpenFillet` in your Documents), `--allow-python` offers `run_python`, `--remove`
takes the entry out again, and `--json` suits scripts. `openfillet uninstall` removes the entries it added.

**By hand:** the client starts `openfillet mcp`, which finds FreeCAD like the app does and runs inside it, with the
client's standard input and output passed straight through. Give the full path to `openfillet` (see
`which openfillet`; pipx puts it in `~/.local/bin`), because clients often start servers with a minimal
`PATH`. If FreeCAD is somewhere the app doesn't look, add `--freecad PATH`.

**Claude Code:**

```bash
claude mcp add --scope user openfillet -- openfillet mcp --root $HOME/cad
```

**Claude Desktop** (`claude_desktop_config.json`) and **other clients** that start stdio servers use
the same command and arguments:

```json
{
  "mcpServers": {
    "openfillet": {
      "command": "/home/me/.local/bin/openfillet",
      "args": ["mcp", "--root", "/home/me/cad"]
    }
  }
}
```

**On Windows**, every backslash in a JSON string is written twice (`\\`):

```json
{
  "mcpServers": {
    "openfillet": {
      "command": "C:\\Users\\me\\.local\\bin\\openfillet.exe",
      "args": ["mcp", "--root", "C:\\Users\\me\\My CAD"]
    }
  }
}
```

**Without the `openfillet` command** (OpenFillet installed only as the FreeCAD add-on), the client can
start FreeCAD's own interpreter. `freecadcmd` takes no arguments for the script it runs, so they go in
`OPENFILLET_ARGS`:

```json
{
  "mcpServers": {
    "openfillet": {
      "command": "/usr/bin/freecadcmd",
      "args": ["-c", "import openfillet.cli as c; c.main()"],
      "env": {"OPENFILLET_ARGS": "mcp --root /home/me/cad"}
    }
  }
}
```

`OPENFILLET_ARGS` is split by the rules of the system it runs on. On Windows backslashes stay as they
are, and a path with spaces goes in double quotes, written `\"` inside the JSON string. Don't end a
quoted path with a backslash (`"C:\cad\"`), because `\"` is a literal quote there.

```json
{
  "mcpServers": {
    "openfillet": {
      "command": "C:\\Program Files\\FreeCAD 1.0\\bin\\freecadcmd.exe",
      "args": ["-c", "import openfillet.cli as c; c.main()"],
      "env": {"OPENFILLET_ARGS": "mcp --root \"C:\\Users\\me\\My CAD\""}
    }
  }
}
```

| Option | Effect |
|---|---|
| `--open FILE` | Open this FreeCAD document first (default: a new, empty document). |
| `--save FILE` | Save the document here when the client disconnects. |
| `--root DIR` | Keep the file tools (imports, exports, drawings, bill of materials) and `manage_document` inside this folder. Relative paths start there. |
| `--allow-python` | Offer `run_python`. It is off by default because it runs any code with your permissions, and only the client's approval prompt guards it. `--root` does not confine it. |
| `--disable TOOL` | Don't offer this tool (repeatable). |
| `--groups GROUP,...` | Offer the modelling tools and only these groups of the others, such as `cam,recognition`. All the tools' definitions are about 285 kB, which a client may put in every request; with those two groups it is about 62 kB. `core` offers the modelling tools alone. A wrong name lists the groups. |
| `--freecad PATH` | The FreeCAD to run in: its program, installation folder or macOS app bundle (default: the one the app uses). |

To try the server, run the [MCP Inspector](https://github.com/modelcontextprotocol/inspector):
`npx @modelcontextprotocol/inspector openfillet mcp`. Only protocol messages go to stdout;
FreeCAD's own output and the server's log go to stderr.

### What the client gets

- **Tools**: the same names, descriptions and input schemas the app's copilot uses. Read-only tools are
  marked `readOnlyHint`. `delete_objects`, `run_python`, `manage_document`, `run_variants`,
  `simulation_studies` (it can delete a study) and the tools that write files, which can overwrite them
  (`export_file`, `export_drawing`, `slice_for_print`, `render_image` and the others with an `overwrite`
  parameter), are marked `destructiveHint`. The tools that run an installed program (the slicer, Gmsh
  and CalculiX, OpenFOAM) are marked `openWorldHint`.
- **Resource** `freecad://context`: the summary of the document and your selection that the copilot
  attaches to every message. Clients don't receive it automatically, so the server's instructions ask
  the model to read it first.
- **Prompt** `openfillet`: the copilot's modelling guidance, including your custom instructions from
  **Behaviour**.
- **Protocol versions**: 2024-11-05 to 2025-11-25 (with the `initialize` handshake) and 2026-07-28
  (stateless, with `server/discover`).

## Headless / CLI

Besides the app (`openfillet` without a command), the core runs from the command line, which is handy for
scripting, batch generation and CI. Commands that need FreeCAD (`chat`, `explode`, `serve`, `bench`,
`mcp`) find it like the app does and run inside it, with the app's settings:

```bash
openfillet profiles        # the model profiles
openfillet tools           # the CAD tools

# one-shot request, saving the result
openfillet chat --prompt "a 30 mm cube with a 10 mm through hole on top" --save cube.FCStd

# interactive session
openfillet chat --profile Ollama

# an assembly's parts moved apart, or lying side by side on a board (no model needed)
openfillet explode gearbox.FCStd --image exploded.png
openfillet explode gearbox.FCStd --board --image parts.png --save gearbox-parts.FCStd

# the app's projects as .ofproj files (no FreeCAD needed)
openfillet project list
openfillet project export bracket bracket.ofproj     # --no-history leaves out the earlier versions
openfillet project import bracket.ofproj --name "bracket (laptop)"
```

Interactive commands: `/new`, `/undo`, `/compact` (summarize the conversation so far for the model), `/usage`
(tokens used, estimated cost and the size of the conversation), `/image file` (attach an image or PDF to
the next message), `/explode`, `/board` and `/assemble` (show the assembly exploded, on a board or
assembled again), `/save file.FCStd`, `/export file.md|file.json`, `/quit`.
`openfillet explode` is described in [docs/assemblies.md](docs/assemblies.md#exploded-views-and-parts-on-a-board).
`openfillet project` works on the desktop app's projects folder (`--data DIR` or `$OPENFILLET_DATA` for
another); an import is always a new project. It is described in [docs/projects.md](docs/projects.md).
`--image drawing.pdf` (repeatable) attaches images or PDF drawings to the first request.
`--yes` auto-approves `run_python`; `--max-steps N` and `--budget USD` limit each request. `--resume conversation.json` continues a saved chat.
Without the GUI, `capture_view` renders the model in software, so vision models can check their work
here too. `serve` starts the [web server](#run-it-as-a-web-server-instead), and `mcp` starts the
[MCP server](#use-from-an-mcp-client).

## Benchmark

`openfillet bench` runs CAD tasks against model profiles and checks the geometry each model builds:
solids, validity, bounding box, volume, holes, PartDesign use, parameters that really drive the model,
exported files and numeric answers. It needs FreeCAD, like `chat`. The tasks come with the package, so the
installed `openfillet bench` works too; from a clone:

```bash
python -m openfillet bench --profile anthropic --profile openai --repeat 3 --out bench-results
python -m openfillet bench --profile anthropic=claude-haiku-5-5 --category holes   # another model, some tasks
python -m openfillet bench --list                                                   # the tasks (no FreeCAD needed)
python -m openfillet bench --profile anthropic --tier advanced --repeat 3          # only the advanced tier
python -m openfillet bench --task plate-widen --check plate.FCStd                   # check a file you made
python -m openfillet bench --table bench-results --update docs/results.md          # publish the pass-rate table
```

Each run gets a fresh document and agent, in its own process with a time limit, so one failing or hanging
run doesn't stop the others. The results folder has `report.md` and `report.html` (pass rate per profile and
per category, steps, tool calls and errors, `run_python` use, tokens, time, and cost when the profile's
`options` set `price_in_per_mtok` and `price_out_per_mtok`), `results.json`, and per run the transcript, the
final `.FCStd`, the exported files and what the checks measured. `--python deny` or `--python off` tests
the models without `run_python`.

The 34 basic tasks in `openfillet/bench/suite/tasks/` cover primitives and booleans, sketch and pad, holes and patterns, fillets
and chamfers on specific edges, shells, revolve, loft and sweep, spreadsheet parameters, edits to an imported
STEP file, measurement questions, export, a follow-up turn and [the plate test](docs/plate-test.md). The 19 advanced tasks are realistic parts with
several features each (an enclosure with bosses and a lid lip, a flange, a keyed shaft, a gear and a gear pair,
sheet-metal brackets with a flat-pattern DXF, a plate fastened with standard screws, a threaded shaft with a
cross hole, an engraved part number, an assembly with a clearance check, ISO fits, multi-change STEP edits, a three-turn redesign); reports
split pass rates by tier. `--table` turns result folders into the model x tier table published in
[docs/results.md](docs/results.md), and `--cadgenbench DIR` runs the external
[CADGenBench](docs/cadgenbench.md) samples and packages a submission. To add a task:

1. Write `openfillet/bench/suite/tasks/<id>.json`: the request in `turns`, and `checks` such as
   `{"type": "volume", "value": 23528.76}` or `{"type": "cyl_faces", "radius": 2.5, "count": 4, "through": true}`.
   For edits, put the start model in `openfillet/bench/suite/fixtures/` and name it in `start`.
2. Write the reference solution `openfillet/bench/suite/solutions/<id>.py` in plain FreeCAD Python and check that it passes:
   `python -m openfillet bench --solutions --task <id>`. CI runs every solution, so a broken check can't
   fail a model.

`--record DIR` saves every provider exchange as a cassette, and `--replay DIR` runs those tasks again without
network or API keys (the tools and checks still run in FreeCAD); CI replays `bench/cassettes` on every push.
To compare real models in GitHub, run the **Benchmark** workflow (Actions tab) with your API keys as
repository secrets; the job summary shows the report and the results folder is uploaded. See
[docs/benchmark.md](docs/benchmark.md) for every option and check type.

## Architecture

```
openfillet/
  llm/        provider-neutral messages + adapters (anthropic, openai_compat, openai_responses, gemini), stdlib HTTP/SSE
  tools/      registry + schema validation, FreeCAD context (transactions/rollback), tool modules,
              standards.py (screw, thread and hole size tables)
  agent/      agent loop, context compaction, system prompt, <freecad_context> builder, session save/load
  drawing2d/  DXF and SVG readers and writers, 2D geometry (standard library, no FreeCAD)
  dynamics/   rigid-body simulation (standard library, no FreeCAD): simulate_dynamics, and the model as
              bodies and joints for the 3D view's hands-on mode
  cfd/        flow analysis (standard library, no FreeCAD): the OpenFOAM case, finding and checking
              OpenFOAM, reading its results, forces and flows
  cam/        CNC without FreeCAD: feeds and speeds, G-code posting and timing, the SVG preview and the
              material-removal simulation (the toolpaths come from FreeCAD's CAM workbench); lathe programs
              from the plan of the cuts to the check
  slicing/    finding and running an installed slicer, its profiles, 3MF writing, print estimates
  desktop/    the desktop app: FreeCAD discovery, the engine process, the window, the launcher
  gui/        Qt dock panel, settings dialog, main-thread executor, FreeCAD commands (the add-on)
  scene/      the model as triangles (tessellation with face/edge names), colours, software renderer + PNG
  web/        the app's interface and server: project store, FreeCAD worker + chat turns, HTTP/SSE server,
              settings, browser UI + WebGL viewer, hands-on mode's physics (physics.js)
  bench/      benchmark: tasks, checks, FreeCAD measuring, runner, cassettes, reports; suite/ holds the
              built-in tasks, fixtures, reference solutions and custom checks (shipped with the package)
  mcp/        MCP server: protocol, stdio transport, Streamable HTTP for the GUI, --connect relay
  cli.py      `app` (the default), headless runner, `explode`, `serve`, `bench` and `mcp`
InitGui.py    FreeCAD add-on entry point
bench/        benchmark cassettes (recorded provider exchanges that CI replays)
```

See [docs/architecture.md](docs/architecture.md) for the design (the desktop app's two processes,
threading, history replay, context compaction, transactions) and how to add tools or providers.

## Development

Bug reports, ideas and code are welcome: [CONTRIBUTING.md](CONTRIBUTING.md) says how to set up, what a change
needs and where to start.

```bash
python -m pytest tests --ignore=tests/freecad      # unit tests, no FreeCAD needed
python -m pytest tests/freecad                      # integration tests, run with FreeCAD's Python
```

CI (`.github/workflows/ci.yml`) runs on pull requests into main, nightly and when started by hand; a newer
push to a pull request cancels the run before it. It runs the unit tests on Python 3.8 to 3.13 (on macOS
and Windows nightly and by hand). It also installs FreeCAD from
conda-forge to run the headless integration suite (including every benchmark reference solution and the
desktop app with a real FreeCAD as its engine), a replay
of the recorded benchmark cassettes, and a GUI smoke test. The smoke test drives the real chat panel under
Xvfb, exports a drawing through TechDraw's GUI, then lets an MCP client drive the same window, and uploads
screenshots as artifacts. The MCP Inspector checks `openfillet mcp` as a reference client.
`.github/workflows/bench.yml` runs the benchmark against real models when started by hand.
`.github/workflows/release.yml` publishes a tagged version to PyPI; see [docs/releasing.md](docs/releasing.md).

## License

MIT. See [LICENSE](LICENSE).

OpenFillet is an independent project and is not affiliated with or endorsed by the FreeCAD project. It
uses [FreeCAD](https://www.freecad.org) as its CAD engine: FreeCAD makes the geometry, the drawings and the
exported files. FreeCAD is not included; you install it yourself, or `openfillet install-freecad` downloads
FreeCAD's official release. FreeCAD is open-source software under the LGPL-2.1-or-later license; OpenFillet
uses it through its Python API and does not include or change FreeCAD's code.
