# Changelog

All notable changes to OpenFillet are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to
[Semantic Versioning](https://semver.org/spec/v2.0.0.html). Until 1.0, minor versions may change settings,
tool names and the MCP surface; such changes are listed under **Changed** or **Removed**.

## [Unreleased]

### Added

- **A sketch editor in the app**: draw and change sketches by hand on XY, XZ, YZ or a flat face, with snapping,
  automatic constraints, dimensions you can type, dragging, trim, construction geometry and undo. FreeCAD's solver
  works out every step, and the panel says what is still free and which constraints conflict. Finish goes on to
  Extrude or Pocket. See [docs/sketch-editor.md](docs/sketch-editor.md).
- **Build by hand in the app**, without asking the copilot: the ribbon and Ctrl+K add a box, cylinder, cone, sphere or
  tube (at a position or on the picked face, sizes with units), join, cut and intersect the picked solids, repeat
  and mirror a part, move and turn it with handles in the 3D view or typed values, and mate two parts of an
  assembly at the faces or edges you pick (fixed, revolute, slider, cylindrical, ball, distance; flip, offset,
  limits). Each shows a preview first and is one version in the history. Joints show in the 3D view; click one to
  edit, flip, suppress or delete it. See [docs/editing.md](docs/editing.md#build-by-hand) and
  [docs/assemblies.md](docs/assemblies.md#mating-parts-by-hand).
- `create_primitive` makes tubes and places a shape on a face (`on_face`), `pattern` can `join` the copies with the
  original, and `create_assembly` takes the `parts` to put in.
- **G-code for your own CNC machine**: `cnc_machine` saves a machine in the project (`cnc-machines.json`): its
  controller, travel, spindle and feed limits, tool numbers, tool length and work offsets, tool change, where
  Z goes, program number, and its own start and end lines. `generate_toolpaths` then posts for it, warns when a
  program is larger than its travel or needs a tool that is not in its magazine, and says what to set at the
  control. A sample program shows the format before anything is cut. See
  [docs/cam.md](docs/cam.md#your-machine).
- `generate_toolpaths` also posts for **Fanuc** and **Haas** controllers.
- **Programs for a CNC lathe**: `generate_lathe_program` reads the profile of a round solid and writes the program that
  turns it from bar or tube, for Fanuc, Haas or LinuxCNC: facing, roughing, finishing with nose radius compensation,
  grooves, drilling and boring, outside and internal threads, parting off, and a second program for the chuck end when it
  needs one. The program is read back and checked against the part, and `estimate_cost` uses its time. `cnc_machine`
  saves a lathe with `type: "lathe"`. See [docs/turning.md](docs/turning.md).
- `openfillet mcp --groups cam,recognition` offers an AI app the modelling tools and only the groups it needs: about 62 kB
  of tool definitions instead of 285 kB.
- **Rigid tapping**: `generate_toolpaths` taps the `hole` tool's threads with `tap` on Fanuc and Haas (`G84`, `G74`) and
  LinuxCNC (`G33.1`), and `spot_drill_diameter` spots the holes first and chamfers the threaded ones. `cnc_machine`
  saves whether the machine can (`rigid_tapping`), its taps and Fanuc's M code for it. For a tap that ends in a point,
  `tap_point` (or `point` of the saved tap) makes it go that much deeper. See
  [docs/cam.md](docs/cam.md#what-it-machines).
- **Several mills in one program**: with `smaller_tools`, `generate_toolpaths` lets smaller end mills mill what the larger
  ones leave (inside corners, narrow pockets and slots, small cut-outs), and `face_tool_diameter` faces the
  stock with a face mill. See [docs/cam.md](docs/cam.md#several-mills).
- `generate_toolpaths` and `cnc_machine` take a `clearance`: the height above the stock for moves across it, so
  they can pass over clamps and vise jaws.
- **A showreel at the top of the README**: six results at once, then one scene per capability with its number,
  and a picture that links to each capability film. Made with `tools/demo/make_reel.py`.
- **Capability films** in `docs/demo/capabilities/`: six short films of the real app, one per area (FEA and
  a redesign, motion and motor sizing, wind load with OpenFOAM, sheet metal to a quote, 3D printing,
  assemblies and renders), each from one demanding request. Made again with
  `tools/demo/make_capabilities.py`; see [docs/launch.md](docs/launch.md#the-capability-films).
- **Double-click installers** for people who don't use a terminal, attached to each GitHub release: a
  setup program for Windows (per user, no administrator rights, in the Start menu and **Settings → Apps**),
  a disk image with OpenFillet.app for macOS (Apple silicon and Intel) and an AppImage for Linux (x86-64
  and ARM), each with its own Python from python-build-standalone. The release workflow installs, starts
  and uninstalls each one before it is published. Built by `packaging/build_bundle.py`.
- **`openfillet uninstall`**: finds out how OpenFillet was installed (a downloaded installer, `install.sh`
  or `install.ps1`, pipx, uv, pip or a source folder), shows what it removes and keeps, and removes the
  program, its launchers and menu entries, the PATH line the installer added and its entries in AI apps.
  Projects, settings and API keys stay unless `--remove-data`; a FreeCAD OpenFillet installed stays unless
  `--remove-freecad`; a folder you chose yourself is never deleted. `--dry-run`, `--yes` and `--json` for
  scripts and AI agents. The installers note what they added in `install.json` for it.
- **Settings → This computer** in the desktop app: add OpenFillet to the AI apps found on this computer
  with one click, and **Uninstall OpenFillet**, with or without your projects and settings.
- **`openfillet mcp-setup`**: lists the AI apps on this computer (Claude Desktop, Claude Code, Cursor,
  Windsurf, VS Code, Gemini CLI, LM Studio, Codex) and adds OpenFillet's MCP server to them (`--add`,
  `--remove`, `--print`, `--json`), with the command that starts this copy of OpenFillet however it was
  installed.
- **`uninstall.sh`**, a standalone uninstaller for Linux and macOS, for when the `openfillet` command is gone
  or older than `openfillet uninstall`: it finds OpenFillet however it was installed (uv, pipx, pip,
  `install.sh`, the app, the AppImage, the FreeCAD add-on), shows what it found, asks, and removes it with
  its PATH line and AI app entries; `--remove-data`, `--remove-freecad`, `--all`, `--dry-run`, `--yes`.
- Started without a terminal and without FreeCAD, the desktop app opens a page that offers to install
  FreeCAD, instead of quitting with a message nobody sees.
- `install.sh` adds OpenFillet to the Linux applications menu; `install.ps1` lists it under **Settings →
  Apps** on Windows, whose **Uninstall** runs `openfillet uninstall`.
- Drawings: `update_drawing` adds a revision table (`revisions`, which also sets the title block's revision), a status
  stamp (`status`, e.g. PRELIMINARY), view labels (`view_labels`), a hole table with each hole tagged A1, A2 ...
  (`hole_table`, positions from the view's lower left corner), the ISO 2768 general tolerance table for the sizes on
  the sheet (`tolerance_table`), and notes for the part's common fillet radius and chamfer found by feature
  recognition (`edge_notes`). `get_drawing_info` with `check` reviews a drawing before release (empty title block
  fields, holes and threads without callouts, broken dimensions, overlaps, the status). ANSI A to E sheets;
  `export_drawing` writes every page into one PDF (`all_pages`, numbering the sheets) and the sheet's tables to
  `.csv`.
- 3D printing: `prepare_print` makes the changes a printed part usually needs, each as one feature: vertical holes
  made larger by what they print small, teardrop (or flat-capped) tops on horizontal holes, a 45° chamfer on the
  edges on the bed against elephant's foot, mouse ears at sharp footprint corners, and a resin part hollowed with two
  drain holes. `split_for_print` cuts a part too big for the printer into pieces that fit, with holes for alignment
  pins. `print_test_part` makes a clearance gauge, a hole gauge, an overhang fan or a bridge test. `slice_for_print`
  pauses (`pause_at`) or changes filament (`color_change_at`) at heights, with the printer profile's commands.
  `inspect_gcode` reads a G-code file: slicer, time, filament, layers, size on the bed, temperatures, pauses, and
  whether it fits a printer.

### Changed

- **Large assemblies are much faster, and slow models no longer freeze the app.** A part used several times is
  meshed and sent to the 3D view once, and after a change only what changed is. With 200 parts, a changed
  dimension shows after 0.7 seconds instead of 6. While FreeCAD computes, a line in the 3D view says which
  feature it is at, and **Stop** takes the change back, now also for toolbar commands and edits in the
  Properties panel. Measured figures and the practical limits: [docs/performance.md](docs/performance.md).
- The MCP entry the README's examples add is called `openfillet` (it was `freecad`). Entries you already
  have keep working.

- The README starts with a contents list and a five-step quick start (install, start, the sample project,
  a model, a first request), and its list of CAD tools is folded under its own heading.
- The README's **Headless / CLI** section lists `openfillet project list | export | import`, which need no
  FreeCAD.

### Fixed

- `delete_objects` with `with_dependents`, which the ribbon's **Delete** uses, deleted the whole assembly with a joint or a
  part. It now deletes the part and its joints, or the joint alone.
- FreeCAD could crash at the next joint after a step that added parts to an assembly (`pattern_part`) had been rolled back.
- On FreeCAD 26.3, `generate_toolpaths` moved from one pocket or cut-out to the next 3 mm above the stock, whatever
  `clearance` said, which could hit clamps or vise jaws. These moves now run at the clearance height, as on FreeCAD 1.0.
- macOS with Python from python.org: `openfillet models`, `openfillet install-freecad` and everything else that
  runs outside FreeCAD failed with `CERTIFICATE_VERIFY_FAILED`, because this Python has no certificates of its own.
  OpenFillet now uses those of macOS. When a certificate still can't be checked, the message says what to do.
- `openfillet models` prints one line when it fails (a wrong key, no connection), not a Python traceback.
- With newer Claude models the chat stopped with "Invalid `signature` in `thinking` block" as soon as the model loaded
  more tools (drawings, toolpaths, stress analysis and others), and when a saved chat was continued after an update.
  Reasoning that no longer fits the request is now left out. A chat that got stuck this way continues.
- Claude Opus 5.6 and Claude Sonnet 5.6 have their list prices: their costs are shown, and dollar budgets and
  `openfillet bench --budget` work with them. They were "price unknown", and the benchmark refused a budget.
- `generate_toolpaths` facing left the stock's corners standing when the stock had no margin. The tool now goes to
  the stock's edge, and the simulation warns about material left on a faced top.
- `generate_toolpaths` mills steps and other floors that are open at the side from outside the part, also when
  they are narrower than the tool. They got no toolpath, or kept material at their open side.
- `generate_toolpaths` cut through an overhang to reach the floor under it, without a warning unless `simulate` was
  on. Such floors are now left and named in a warning; only what is open from above is milled. `flip` is no longer
  suggested for them.
- `generate_toolpaths` milled pockets and faced with FreeCAD's own stepover, whatever the material's table says: 50 % of
  the tool's diameter on FreeCAD 26.3, and 100 % on 1.0, which left ridges. It now uses the table's.
- `generate_toolpaths` with FreeCAD 26.3: some round steps that are open at the side got no toolpath.
- G-code from FreeCAD 26.3's toolpaths can hold arcs shorter than a millionth of a millimetre. Written out, such an arc is a
  full circle to the control. They are now left out.
- `generate_toolpaths` with FreeCAD 1.0: pockets get a pass along their walls, where a zigzag left ridges.
- `generate_toolpaths` with `simulate` took minutes on deep parts. Level cuts are simulated much faster, very
  long programs on a coarser grid, and Stop works during the simulation.
- `extrude` `up_to_face` with `symmetric`, `reversed` or `direction` is refused: the solid stopped short of the
  face or went away from it, with a note saying it reached it.
- `extrude` outside a Body with `taper` and `symmetric`: both halves are tapered; the half behind the sketch was
  straight.
- `hole` with a Tr or ACME lead screw size in a PartDesign Body: the nut is bored to D1 with the thread recorded;
  it failed with "is not a pipe thread".
- `fasten` in a spotface deeper than 0.5 mm: the hole was refused as changed since it was drilled.
- `mill_toolpaths` `thread_mill_diameter`: Tr and ACME nut threads are reported, not thread milled; they were
  milled as 60 degree threads at the screw's major diameter.
- `add_standard_part` and `fasten` fine threads: only the fine sizes the screw and nut standards list (M8x1,
  M10x1.25, M12x1.5 ...) are accepted; ISO 261 pitches such as M8x0.75 or M12x1 were labelled ISO 8676 or
  ISO 8673 parts that do not exist.
- Inch `hex_head_screw` (threaded to the head): its designation says "fully threaded", since a plain ASME
  B18.2.1 hex cap screw of that name is threaded 2D + 1/4 in.
- `analyze_stress` with `displacements` and other loads no longer warns that the support reaction does not
  balance the loads (the reaction also holds the force that moves the faces).
- `analyze_stress` `support_reactions_n`: on an edge two supports share, each direction of a node's reaction
  counts for the one support that holds it in that direction, and the loads on a support's own nodes are
  taken off its force as they are off the total, so the supports' forces add up to the total instead of
  counting shared edges twice.
- `sheet_metal` press brake numbers: a bend that would have to be bent past 180° (a large radius in thin
  sheet) has no `bend_to_deg` and a note to bottom or roll it, instead of an angle such as 202°.
- `sheet_metal` `blank` with `grain: y`: the blank is turned so its grain lies along the stock sheet's length
  (its rolling direction); it was laid across it.
- `sheet_metal`: a call with both `thickness` and `gauge` is refused; the thickness was dropped silently.
- `sheet_metal` `bend_table`: a bend outside the rows of its own thickness is interpolated by R/t over all
  rows before falling back to the chart.
- `export_flat_pattern` setup sheet (`.csv`): text cells that start like a spreadsheet formula (`=`, `+`,
  `-`, `@`) are written with a leading `'`, so Excel or LibreOffice does not run them.

## [0.6.0] - 2027-01-01

### Added

- **Export and import projects** as one `.ofproj` file (a zip archive): the model, its files, every
  conversation, the version history (optional) and the usage record. **⋯ → Export project…** in the app,
  **Import project…** in the sidebar or dropping the file on the app; **Projects → Export project… / Import
  a project…** in the FreeCAD add-on's panel (a project open in FreeCAD is saved first); `openfillet
  project list | export | import` on the command line, without FreeCAD. An import is a new project, never a replacement; paths
  that leave the project folder are skipped, a damaged model is refused and the unpacked size is limited.
  New `GET /api/projects/<id>/archive` and `POST /api/projects/import`. See
  [docs/projects.md](docs/projects.md).
- **Hands-on mode** in the app's 3D view (the **Hands-on** button, or H): the parts get their weight and
  lie on a floor under gravity, and you handle them with the mouse. Drag a part to lift it, carry it, push
  another with it or let it drop; a part on a joint moves as the joint lets it, as far as its limits (press
  a handle, pull out a slide). The view shows what is in your hand, what it weighs and how hard the hand
  pulls, as a force and as the weight that pulls as hard. In the panel, each joint can move freely, spring
  back or stay where it is put, softer or firmer; the hand can be two fingers, one hand, both hands or a
  crane (a part that is too heavy for it stays down); the grounded base can be let go of, to handle the
  whole product; and **Put back** starts over. Weights come from the parts' materials (1 g/cm³ without
  one). The simulation runs in the browser (`physics.js`, no libraries) on what the new
  `GET /api/projects/<id>/physics` describes, and the model is never changed: Esc puts every part back.
  See [docs/hands-on.md](docs/hands-on.md).
- **Flow analysis (CFD)** (`analyze_flow` and `flow_results`, loaded with the new `flow` tool group): the
  steady flow of air, water or another fluid **around a part** (drag, lift and side force, the force and
  moment in document axes, drag and lift coefficients on the measured frontal area, drag power; a free
  stream or a fixed or moving ground; solids and closed meshes such as an imported STL) or **through a
  part** (the fluid's volume as a solid, with inlets by speed or flow rate and outlets by pressure: the
  pressure drop, total-pressure loss, loss coefficient, the flow at each opening and how it divides, the
  force on the walls). Laminar or turbulent (k-omega SST), chosen from the Reynolds number. A colour picture
  shows speed or pressure on a cut through the flow, or the pressure on the walls, which also colours the
  part in the web app's 3D view. Fluids come from a table (air, water, gases, oils) at a temperature, or
  from a density and viscosity. The result says whether the flow settled and warns about what limits it;
  `keep_case` keeps the case for ParaView. It runs **OpenFOAM** (the openfoam.com releases, v1912 or newer),
  which is installed separately and found on its own (`OPENFILLET_OPENFOAM` points at another place); tested
  on Linux with v1912 (Ubuntu 24.04's package) and v2412 (openfoam.com's package and conda-forge's). Before
  its first analysis an installation's solver must get a flow with a known answer right: a build that
  computes wrongly is refused. conda-forge's openfoam 2412 package does so with ordinary solver settings (it
  transposes a temporary field wrongly, which puts a quarter too much viscous drag on a flow); the solver
  settings keep the velocity gradient (`cache { grad(U); }`), which avoids the fault, so that package passes
  the check and can be used. The case writer, the readers and the force and flow calculations are a new
  pure-Python package, `openfillet.cfd`. See [docs/cfd.md](docs/cfd.md).
- **Material library**: the built-in material table grows from 24 to 104 materials in 17 categories (wrought
  and cast aluminium, carbon, alloy and stainless steels, grey and ductile cast irons, copper alloys, titanium,
  nickel alloys, magnesium, zinc, lead, tungsten alloy, engineering and printing plastics, rubbers, G-10 and
  carbon fibre laminates, glass, alumina, concrete, woods and plywood), in the new
  `openfillet/tools/material_library.py`. Each material has the properties the analyses read: density, Young's
  modulus, Poisson's ratio, yield, tensile and compressive strength, elongation at break, a measured fatigue
  strength where one is published, thermal expansion, conductivity and specific heat, with the condition the
  strengths belong to and the sources of the row. `list_materials` looks one material up, lists a family, or
  ranks materials by a property (density, stiffness, strength, strength for weight, expansion, conductivity).
  The stress analysis, `fatigue_check`, `bolt_joint`, sheet metal, CAM and cost estimates read from the library:
  brittle materials are checked against fracture, rubber and laminates get a stiffness result without a safety
  factor, castings that break below 5 % elongation get a note, ductile iron takes the full notch factor in
  fatigue, and materials without cutting data or a typical price make CAM and the cost estimate ask instead of
  guessing. See [docs/materials.md](docs/materials.md).
- **Heat transfer analysis** (`analyze_heat`, in the `simulation` tool group): how hot a part gets and
  where, solved with Gmsh and CalculiX like the stress analysis. Heat enters as a power or flux on faces
  or is generated inside the part; it leaves by convection to air or a liquid, by radiation and through
  faces held at a temperature. The steady state gives the hottest and coldest points, the heat through
  every condition with a balance check, the thermal resistance of a heat sink, the largest heat flux and
  a check against a temperature limit; `analysis: "transient"` follows warming up and cooling down over
  time and reports when a temperature is reached. The result comes with a colour plot of the temperature
  (also on the part in the web app's 3D view) and is stored on the part for `stress_results`.
  `analyze_stress` takes `heat_analysis: true` for the thermal stress of the last steady heat analysis.
  Thermal conductivity and specific heat come from the material library. See [docs/heat.md](docs/heat.md).
- **Dynamic simulation of assemblies** (`simulate_dynamics`, loaded with the new `dynamics` tool group): an
  assembly simulated over time as rigid bodies. Masses come from the parts' materials; grounded parts stay
  put, parts joined by fixed joints move as one, and revolute, slider, cylindrical and ball joints move
  under gravity with their limits as stops. Joints take motors (a speed, or a move to a position), torques
  and forces, springs, dampers and friction; parts take forces, point-to-point springs and struts, and
  starting velocities. Parts land on a floor and, with `contacts`, on each other (as convex hulls; balls
  and circular edges roll), with friction and restitution. The result gives each joint's travel and speed,
  the force it carries, what a motor delivers (torque or force, power, work), contacts and events with
  their times, energy and a time series; `csv` writes every sample, `frames` an image and `path` an
  animated GIF. The document is left as it was. The simulation is a new pure-Python package,
  `openfillet.dynamics`. See [docs/dynamics.md](docs/dynamics.md).
- **Assemblies: Explode, Board and Assemble.** The ribbon of the app and of the FreeCAD add-on has an
  Assembly group: **Explode** shows the assembly's parts moved apart along their joints, **Board** shows
  them separated, lying flat side by side on a board, and **Assemble** shows the assembly again. The
  buttons are there when a part of an assembly is selected, and with nothing selected when the model has
  one assembly; the view that is shown stays pressed, and each click is one undo step.
- `explode_assembly` `layout="board"` (copilot and MCP): the parts overview behind the Board button. Every
  part lies on its own (sub-assemblies opened up, identical parts next to each other), turned onto its
  flattest side, in rows on a plate; `spacing` scales the gaps and `board=false` leaves the plate out. The
  plate is shown in the 3D view and in screenshots but is not exported, and `create_drawing` draws the
  board with the parts list and balloons. See
  [docs/assemblies.md](docs/assemblies.md#exploded-views-and-parts-on-a-board).
- `openfillet explode FILE.FCStd [--board | --assemble]`: the same from the command line, with `--image`
  for a picture and `--save` for the document; `/explode`, `/board` and `/assemble` in `openfillet chat`.
- Fatigue: `fatigue_check` (engineering group) estimates whether a metal part survives a load that repeats, by the
  stress-life method: the endurance limit from the tensile strength, surface, size and reliability, the fatigue
  notch factor (shoulder fillets, keyways, retaining ring grooves, or a given Kt), the safety factor with the mean
  stress (Goodman, Gerber, Soderberg or ASME elliptic), the yield check, the life in cycles, Miner's rule for loads
  of several sizes, and the shaft diameter needed. It takes the loads on a round shaft, stresses, or the largest
  stress of an `analyze_stress` result.
- `analyze_stress` `fatigue`: the same stress-life check on every point of a stress analysis (`stress_ratio`,
  `cycles`, `surface`, `reliability`, `endurance_limit_mpa`, `factor`), with the sign of each point's stress, so it
  reports where the part fails first, the safety factor for the wanted life and the estimated life. It uses
  `fatigue_check`'s material data, so both give the same endurance limit. See [Fatigue](docs/fem.md#fatigue).
- `analyze_stress` gives brittle materials (a tensile strength, no yield point: grey cast iron, or any material
  with `tensile_strength_mpa`) a safety factor against fracture from the principal stresses (Coulomb-Mohr with
  `compressive_strength_mpa`), where they had none before.
- `analyze_stress` `check_convergence`: solves again with elements 1.5 times smaller and says whether the peak
  stress depends on the mesh (`convergence`: the change in percent and a verdict).
- `analyze_stress` warns when the highest stress is at a sharp inside corner (`at_sharp_corner` names the two
  faces): the stress there is unlimited in theory, so the value depends on the mesh. The convergence check
  reports "not converged" there whatever the two meshes say.
- `analyze_stress` `large_deflection`: a static analysis with geometric nonlinearity (CalculiX NLGEOM) for thin
  or slender parts that bend by more than about half their thickness. The warning about large deflections now
  names it.
- Materials: tensile strengths for the built-in metals, and the compressive strength of grey cast iron
  (`tensile_strength_mpa`, `compressive_strength_mpa` in `set_material`'s properties and the
  [table](docs/materials.md)).
- Rename a project in the project list: double-click its name, or press F2 on it. Enter or clicking elsewhere
  saves and Esc cancels; it works for any project, not only the open one. **⋯ → Rename / edit…** is unchanged.
- `analyze_vibration`: how much a part moves and how high its stress gets when it is shaken, hit or dropped,
  by modal superposition with damping on the same mesher and solver as `analyze_stress`. A frequency sweep
  under vibrating loads or a shaken base (resonance peaks, amplification, the worst frequency, the force on
  the supports), a shock pulse (half sine, rectangular, sawtooth, or a load applied suddenly) and a drop onto a
  rigid floor, each with the peak stress and where it is, the safety factor, a colour plot and the response
  curve or time history (optionally as CSV). `stress_results` returns the last result under `vibration`. See
  [docs/vibration.md](docs/vibration.md).
- **Stress analysis of several parts** (`analyze_assembly_stress`, in the new `assembly_stress` tool group): a linear
  static analysis of several solids together, each with its own material. Parts are joined where their faces
  touch, which is found from the geometry (flat and curved faces, with the touching area): **bonded** by
  default, in **contact** for the pairs you name (they can separate and slide, with optional friction), or not
  connected. Supports and loads go on faces of named objects as in `analyze_stress`; an assembly's name stands
  for all its solid parts. The result gives each part's peak stress, displacement and safety factor, the force
  and moment every connection carries (normal and shear for a flat one), whether a contact is closed, open or
  partly open with its peak pressure, the support reaction against the loads, and one colour plot of all parts.
  A part that nothing holds is refused by name; a part held only by contact gets soft springs whose share of
  the load is reported and must be negligible. Checked with CalculiX against beam and bar formulas: two bonded
  halves bend like the fused solid, a steel and aluminium bar stretches by the sum of its parts, two stacked
  beams deflect four times as much in frictionless contact as bonded, a pressed contact carries the force and
  a pulled one opens, friction holds a block below μN. See [docs/fem-assembly.md](docs/fem-assembly.md).
- **More analyses of several parts**: `analyze_assembly_stress` takes a `temperature_change` (a bimetal strip
  curls), `rotation` (every part's centrifugal load) and `check_convergence` (the same on a finer mesh, compared
  away from supports and joints), and for bonded parts `analysis` = `modal` (natural frequencies), `buckling` (the
  factor on the loads) or `harmonic` (swinging loads or shaken supports: the worst frequency of a sweep with each
  part's stress). Supports that leave a rigid motion free are refused there. `stress_results` reads the last
  results again from any of the parts and says when one of them has changed since. Checked with CalculiX against
  Timoshenko's bimetal strip, m ω² r, and the frequency, buckling load and resonance of a cantilever. See
  [docs/fem-assembly.md](docs/fem-assembly.md#frequencies-buckling-and-vibration).
- **Hardening data for plasticity**: `analyze_stress` with `plasticity` takes the points of a tensile test
  (`hardening_curve`) or the slope after yield (`tangent_modulus_gpa`) in place of the straight line from the yield
  strength to the tensile strength.
- [docs/fem.md](docs/fem.md#programs-and-licences) lists the programs behind the stress analysis and their licences.
- **Simulation in the app** ([guide](docs/simulation-app.md)). A dynamics run can be played in the 3D view: a
  timeline under the view (play and pause, scrubber, 1× to 0.1×, loop, Space to play) moves the parts through
  the run without changing the model, with the run's events (a stop reached, first contact) as marks on the
  bar. Selecting, hiding, the section plane and the design tree keep working meanwhile; the timeline and
  hands-on mode take turns, since both move the parts in the view. A chart under the
  timeline draws up to four of the run's quantities (joint positions and speeds, joint forces, motor torque
  and power, spring forces, energy) with a scale per unit and a cursor that follows the timeline and can be
  dragged; **Download CSV** gives every sample.
- **Saved studies** (`simulation_studies`, in the `simulation` tool group, and **Simulations** in the app's
  sidebar): every successful run of an analysis (`analyze_stress`, `analyze_vibration`, `analyze_heat`,
  `analyze_assembly_stress`, `analyze_flow`, `simulate_dynamics`) is kept in the model's file with its
  setup, summary and key numbers, and marked stale when what it ran on has changed. A study can be shown
  again in the 3D view, renamed, deleted and run again, one or all stale ones, with the old and new numbers
  side by side ("safety factor 2.1 → 1.6"). The sidebar's buttons work without a model service, and each is
  one undo step.
- `simulate_dynamics` follows couplings: gears (spur, helical, bevel, crossed helical, worm, hypoid, trains and
  planetary trains), belts, rack and pinion, and screws tie their joints together by the ratio, pass torque both
  ways and feel each other's inertia. `couplings` reports what each transmits over time (peak, RMS, end): the
  torque or force it puts into each joint, and the tooth force at the pitch radius, the belt pull or the thread
  force. Where the pitch radii say where the teeth touch (parallel gears, a planet in its ring, a rack) the
  bearings carry the tooth force. A second motor on a coupled joint is refused with the reason. Couplings are
  ideal: no losses, no backlash.
- `simulate_dynamics` holds distance joints (between vertices, straight edges and flat faces), parallel,
  perpendicular and angle joints, and reports the force and moment they carry. A distance joint on a round face or
  an origin element is refused by name.
- `simulate_dynamics` `loads_on` (with `loads_at`): every force and moment on one part at the moment of its
  largest joint force, or at a given time, in the part's own coordinates, with the part's acceleration and a check
  that they balance (`part_loads`), and the same as `analyze_stress_arguments`: loads with the joints' faces,
  gravity, rotation and inertia relief. See [Loads for a stress analysis](docs/dynamics.md#loads-for-a-stress-analysis).
- `analyze_stress` `plasticity`: lets a ductile material yield (CalculiX `*PLASTIC`, hardening from the yield
  strength to the tensile strength at the elongation at break) and says whether nothing yields, the part yields
  locally, through a section, or tears; `unload` reports the permanent deformation and residual stress, and
  `plot: "plastic_strain"` shows where it yields. The tensile strength and elongation come from the
  [material library](docs/materials.md). `fatigue_check` with `object` refuses an analysis in which
  the part yielded. See [Beyond yield](docs/fem.md#beyond-yield-plasticity).
- `analyze_stress` `inertia_relief`: analyses a part that is free to move, such as a link under the joint forces
  from `simulate_dynamics`: no supports, the part's inertia balances the loads (with `rotation` for its spin),
  and the result gives the acceleration they cause. `gravity_direction` points gravity along any direction of
  the document. See [Moving parts](docs/fem.md#moving-parts-inertia-relief).
- `simulate_dynamics`: parts collide with their **real shape** where it matters, so a pin drops into a hole and
  stands on its bottom, a ball rolls in a bowl or along a channel and stays in it, and a part stops in the inside
  corner of a bracket. `contact_shape` chooses: `auto` (the default) takes the real shape of a part of whose convex
  hull more than 2 % is empty, or that has another part inside its hull at the start, and convex hulls for the
  rest, so runs of convex parts are as before; `hull` and `real` take one for all parts; `real_shapes` and
  `hull_shapes` name parts either way. The result says what each part collided as and why (`contact_shapes`) and
  what resolution the real shapes had. Overlap at the start (`not_colliding`) is judged on the shapes that
  collide. See [Floor and contact](docs/dynamics.md#floor-and-contact).
- **Topology optimisation** (`optimize_topology`, in the new `topology` tool group): "where can I remove material
  and keep the part stiff?". Given a solid as the design space, supports and loads as for `analyze_stress`
  (forces, pressures, torques, moments, remote and bearing loads; symmetry faces) and the share of the material
  to keep (`keep_percent`), it finds the stiffest layout of that much material with Gmsh and CalculiX (SIMP
  with a sensitivity filter) and adds it to the document as a mesh object named after the part, with the design
  space hidden (one undo step). `keep_faces` and `keep_depth_mm` keep material behind chosen faces,
  `min_member_mm` sets the smallest member, `symmetry` mirrors the result, and `export` writes an STL. The
  result gives the mass kept and saved, the stiffness against the full design space, a stress check of the kept
  material with its safety factor, whether the kept material joins all supports and loads in one piece, the
  iteration history and a colour plot; in the web app the shape is coloured by its stress in the 3D view. One
  load case, stiffness only, no manufacturing constraints: the result is a shape to remodel from and verify
  with `analyze_stress`. See [docs/topology.md](docs/topology.md).
- A guide to the analyses: which one answers which question and how they work together
  ([docs/simulation.md](docs/simulation.md)).
- **The plate test** ([docs/plate-test.md](docs/plate-test.md)): two requests that anyone can send to their own
  model and check in FreeCAD. A plate with four holes is made and then widened by 20 mm; the holes must stay 10 mm
  from the edges and the model must stay editable. The page gives the requests, the measurements of a passing
  result and reference files, and a report form asks testers how it went.
- Benchmark: the plate test is the task `plate-widen` (the basic tier now has 34 tasks), and
  `openfillet bench --task ID --check FILE` checks a FreeCAD document you made against a task's checks without
  running a model: one line per check and a verdict to paste into a report. The file is not changed.
- Benchmark tasks: an `expression_drives` check can hold `python` checks, which run on the model after the
  parameter change (for example, that holes moved with an edge).
- **Efficient 3D printing** (`plan_print` and `print_guidelines`, in the `printing` tool group). Ask the
  copilot to make a part efficient to print, or to print it faster, stronger or with less filament.
  `plan_print` compares the print orientations by support, time and filament and picks one for the goal
  (`balanced`, `fast`, `strong` with a load direction, or `fine`); gives the slicer settings for the goal
  and material (layer height, walls, infill, supports on the bed or everywhere, a brim for tall parts,
  small feet and materials that warp); and lists design changes with the faces and edges involved and what
  each saves: ceilings and long bridges, horizontal holes (with the teardrop that replaces them), fillets
  on the bed, thin pins printed upright, sharp footprint corners, a part with no flat base, a part too big
  for the printer. Its `slice_arguments` go straight into `slice_for_print`. `print_guidelines` returns the
  design rules of printing as numbers for a process, material and nozzle (walls, holes, fits, overhangs,
  first layer, warping, strength, time and material), which the copilot reads before it models a part for
  printing. FDM and resin. See [docs/print-design.md](docs/print-design.md).
- `slice_for_print` takes `walls` (perimeters) and `brim` (width in mm) and passes them to PrusaSlicer, the
  OrcaSlicer family and CuraEngine. Its rough estimate without a slicer now follows the layer height and
  the nozzle (thicker layers print faster) and the wall count.
- **Appearances, environments and rendered pictures**, for showing a design. `set_appearance` takes an
  `appearance` from a new library of 64 looks (woods, metals, plastics, glass, paints, stone, carbon fibre,
  leather, ...; near names such as "brushed aluminum" are understood): each brings its colour, gloss and a
  solid pattern (grain, brushing, veins, weave, printed layers), plastics, paints and glass keep the part's
  colour, and `roughness`, `metallic`, `pattern_scale`, `grain` and `glow` adjust it. It is a look, apart
  from the engineering material. `set_environment` sets where the model stands (backdrop, up to three
  lights, floor, shadows, reflections): one of ten ready-made environments (studio, product white, dark
  showroom, daylight, sunset, night, workshop, gallery, neon, blueprint), or one the user describes, which
  the copilot turns into settings. `render_image` renders the picture and can save it as a PNG;
  `list_appearances` lists the library. The last three are in the new `rendering` tool group. Both are
  saved in the FCStd file. In the app, the 3D view shows them live (WebGL, the same shading as the
  rendered pictures), with an **Environment** menu and an **Appearance** command in the ribbon; the
  Properties panel and the copilot's document summary name a part's appearance. FreeCAD's own 3D view
  shows the colour only. See [docs/appearance.md](docs/appearance.md).

### Changed

- Materials: names that both the new material library and FreeCAD's library have (`PA6`, `PP`, `PTFE`, `PVC`,
  `PMMA`, `PET`, `Invar`) now mean OpenFillet's material, with its sourced properties; FreeCAD's exact name
  (`PA6-Generic`) still picks FreeCAD's. `Delrin` is now the homopolymer POM-H (it was assumed to be POM-C), and
  `glass`, `concrete`, `bronze`, `rubber`, `magnesium` and other generic names pick a typical material and say
  so. Two values of the earlier table were corrected against their sources: Poisson's ratio of copper C11000
  is 0.33 (was 0.31) and the thermal expansion of grey cast iron EN-GJL-250 is 11.7 µm/(m·K) (was 11). ASA now
  has a yield strength (51 MPa), so the stress analysis gives it a safety factor; thread engagement and
  `fatigue_check` use a tensile strength of 51 MPa for ASA (was 40) and 60 MPa for PLA (was 50). The press brake sheet takes the
  bending force from the assigned material's own tensile strength where the library has it (505 MPa for
  stainless 304, where the typical value of its class, 515 MPa, was used). Sintered NdFeB magnets now have a
  tensile and a compressive strength, so the stress analysis checks them against fracture, with a note that a
  magnet should not carry load.
- The package's description and keywords (PyPI, the FreeCAD Addon Manager) and the README's opening say
  "AI CAD copilot" and "text-to-CAD", so the project is found by those searches.
- The descriptions name the engineering analyses too: PyPI's summary and keywords, the FreeCAD Addon
  Manager's description and tags, the MCP Registry entry (`server.json`) and the MCP
  server's instructions, which clients with tool search show their model first. The README's opening says
  which programs compute the analyses, and [docs/install.md](docs/install.md#programs-for-the-analyses-and-for-printing)
  lists the optional programs (Gmsh and CalculiX, OpenFOAM, a slicer) with where to install each.
- `explode_assembly` run again without `steps` or `auto` keeps the moves the exploded view was made with
  and redoes them from the assembly as it is now, and without `spacing` it keeps the view's spacing.
  Before, it replaced them with the automatic explode at spacing 1; `auto=true` and `spacing=1` still do
  that.
- A shorter fixed prompt, about 1,150 tokens less (for a 32k context window, 15.1k of the 16.4k allowed instead of
  16.3k): the working rules for drawings, stress analysis and assemblies moved from the system prompt into the
  descriptions of those tools, which load on request, and the `load_tools` group list is shorter. The
  `standard_parts` group now names the power transmission parts it holds.
- More room for the conversation with a small context window, about 1,750 tokens: for a 32k window (a local
  model) the fixed prompt is 14.4k of the 16.4k allowed instead of 16.1k. With such a window, and with the lean
  tool set, the material and mass tools (new group `materials`), `loft` and `sweep` (group `shaping`) and
  `suppress_feature` and `set_tip` (group `sketch_rework`) now load on request like the other specialised
  tools; larger windows keep them in every request. The system prompt no longer repeats what the descriptions
  of `hole`, `add_standard_part`, `add_text` and `sheet_metal` say.
- The install page ([docs/install.md](docs/install.md)) is in the order you need it: install and start, update,
  uninstall, then what the installer does. Uninstalling is now step by step with commands for each system: how to
  tell which way the installer chose, the Start menu and PATH entries, FreeCAD, and your settings, projects, cache
  and API keys. [The add-on's page](docs/addon-panel.md) says how to update and remove the add-on.

### Fixed

- Web and desktop app: **Redo did nothing after Undo** in a project with an assembly, a PartDesign body or a part
  turned to an odd angle, and after a restart the first Undo in such a project changed nothing. FreeCAD saves such a
  model differently once it has loaded it from its file (the last digit of a rotation, a sketch's attacher engine,
  the numbers in an element map), and the version history took that for a change of yours: it recorded a version
  named *Changes not yet in the history*, which emptied the redo stack. The history now looks at how FreeCAD saves a
  version it has loaded and takes both for the same model. Drawing an assembly in the 3D view no longer counts as a
  change either (FreeCAD measured the bounding box of a part's triangles once it had them). See
  [docs/history.md](docs/history.md#how-it-works).
- `simulate_dynamics`: a mechanism with a motor at a speed, or a joint with `initial_speed`, now starts with all its
  parts at the speeds its joints make them move at. Before, the parts of a closed loop (a four-bar, a slider-crank),
  and of any chain in which a light part moves a heavy one, started too slowly and were jerked to speed in the first
  steps: a four-bar with its crank at 360 deg/s started with about a sixth too little kinetic energy, and one with a
  heavy coupler with almost none, which showed in the motor's torque and work and in the joint forces at the start.
  Where no such speeds exist (a joint driven from a dead point of its mechanism), `notes` now says that the speeds
  at the start are an estimate.
- `simulate_dynamics`: a mechanism in which a light part moves a heavy one (a four-bar with a heavy coupler, a light
  arm that carries a heavy one) now keeps its energy and gets the right joint forces and motor torque. The joints
  used to be solved a fixed number of times per step, which is too few where the masses are that uneven: a four-bar
  with a 5 kg coupler between 10 g links, its crank at 360 deg/s, had 7 % more kinetic energy after one turn than it
  started with, and a peak motor torque 40 % too high. Such a mechanism is now recognised in its first steps, and
  its joints are solved until they agree in every step, also with joint friction, stops and contact; that takes two
  to five times as long. Other mechanisms give the same numbers as before and take about a tenth longer over a
  thousand steps. Where the joints do not come to agree (a mechanism that locks), `notes` says in how many steps,
  and that the forces there are an estimate.
- FreeCAD 1.0: redoing the removal of linked objects left the document broken, and FreeCAD crashed when the
  document was closed. In the add-on it happened after collapsing an exploded view (`explode_assembly` with
  `collapse`), then **Undo**, then **Redo** or **Redo turn**; `edit_part` with `remove`, `explode_assembly` run
  again after a part had left the assembly, and `delete_objects` on a link failed the same way. On FreeCAD 1.0
  these tools now unlink what they remove in an undo step of its own, "Copilot: explode_assembly (prepare)", as
  `add_part` already does when it creates a link. The copilot's undo and redo and **Undo turn** / **Redo turn**
  treat the pair as one step; FreeCAD's own Edit menu takes two. Newer FreeCAD versions did not have the problem
  and keep one step. The app's Undo and Redo were not affected: they use saved versions.
- Undo after `explode_assembly` `collapse=true` shows the exploded view alone again. Before, the assembly
  stayed visible on top of it.
- On FreeCAD 26, changing a parameter in a document that was opened from a file (a project you come back to) left
  the model as it was, while `set_parameters`, `run_variants` and `goal_seek` reported the new value. They now mark
  what depends on the spreadsheet before recomputing.
- `set_parameters` failed with *Alias already defined* on a spreadsheet that was not laid out the way the tool
  writes one (a sheet made by hand, with a parameter in the first row or outside column B). It now finds a
  parameter wherever it is and changes it there.
- Settings, *Fetch models* in the app: the Model field now lists every model the endpoint offers. Before, the list
  showed only names that matched the text already in the field, so a profile whose model is not installed (a new
  Ollama profile, for example) offered nothing to pick. The note under the field says when the profile's model is not
  one of the fetched ones.
- Drawings follow later changes of the model on FreeCAD 1.0 (and in the FreeCAD window on later versions). Before,
  a view could stay one change behind, or stop at the first of two changes made in a row; the dimensions were
  measured before TechDraw had finished, so `get_drawing_info` showed the size before the change beside a hole
  position after it; and the positions of holes that a change hid behind material read 0, because FreeCAD 1.0 gives
  hidden edges no centre point. The drawing tools now wait for TechDraw's background work, project a view again if
  it shows an older model, and put the dimensions that `add_dimensions` placed back on their landmarks: overall
  sizes, hole positions, and hole callouts with the text the holes call for now. A dimension whose edge or vertex is
  gone is reported with a `problem` instead of the value 0, and `add_dimensions` places it anew (`replaced`).
- A change of the model is no longer rolled back with "the operation produced invalid features (Dimension…: 2d
  reference is a Line)" when it renumbers the view edge a hole callout points at.
- `check_printability` no longer reports a face that is exactly at the overhang limit as an overhang. Rounding in
  the face's normal put a 45° chamfer a hair over 45°, so the fix the check itself proposes failed the check.
- FreeCAD 1.0, in the add-on: **Undo turn** left an exploded drawing in place, and the `undo` tool took back only
  part of it. `create_drawing` with `exploded` on an assembly that had no exploded view yet was recorded as three
  undo steps, two of them under `explode_assembly`'s name. It is now two, "Copilot: create_drawing (prepare)" and
  "Copilot: create_drawing", which the copilot's undo and redo and **Undo turn** / **Redo turn** treat as one.
  `explode_assembly` and the other tools that create links also left a third step, which did nothing, when they
  were the first to read an assembly's shape (a sub-assembly in a document that was just opened). Newer FreeCAD
  versions record one step and were not affected.
- `generate_toolpaths` cuts as many holding tabs as asked for, on every FreeCAD release. FreeCAD 26.3 made 5 when
  asked for 4 (and none when asked for 1 round a disc), and FreeCAD 1.0 made none on a part in separate pieces and
  named tabs it had not cut. The tool now places the tabs itself: evenly round the outline, clear of the corners, and
  `tabs` round each piece of a part in separate pieces. They are not where FreeCAD put them before. The operation's
  name gives the number of tabs that are in the program, and a warning says when the outline has no room for all of
  them. See [docs/cam.md](docs/cam.md#what-it-machines).

## [0.5.0] - 2026-12-29

### Added

- Assemblies: `assembly_properties` (mass, centre of gravity, inertia tensor about it, a point or an axis, principal
  moments and axes, and each part's degrees of freedom: grounded, held, floating or free); `edit_part` (remove a part
  with its joints, replace it with another object or file keeping its joints, ground or unground, move, rename);
  `pattern_part` (linear, grid and circular patterns of a part, held to the original); `check_interference`
  `holes` (holes in touching parts that are offset or of different sizes).
- Design variants: `run_variants` sweeps take a list of `values` and a second parameter (`parameter2`, `values2`: a
  grid), `table_file` adds variants from a CSV file, `remove` deletes stored ones, `limits` (e.g. `mass_g<=50`) and
  `best` judge them, each variant is measured for surface area and centre of volume too and compared with the original
  (`change_percent`), and `report` writes the results to .csv or .md. New tool `goal_seek`: the value of one parameter
  that makes the mass, volume, area or a size hit a target.
- Feature recognition: `recognize_features` reports the part's kind (turned, sheet metal, plate, prismatic or
  freeform) with its stock (round bar, plate, sheet or block), the profile of a turned part (diameters along the axis,
  grooves, chamfers, tapers), the thickness and bends of sheet metal, and the material around each hole (`wall`, with
  a note when it is thin). New options: `pull` and `min_draft` (faces without enough draft, and undercuts), `mate`
  (which holes line up with a mating part's, which are misaligned, and whether the sizes make a fastening), `datum`
  (hole positions from the bounding box corner or centre), `face` (which feature a face belongs to), `only` (look for
  some kinds of feature) and `report` (.csv or .md feature list).
- `server.json`, the entry for the official MCP Registry, as `io.github.Amir-Parsian/openfillet-freecad`, and the
  README's `mcp-name` line that proves the PyPI package is ours
  (see [releasing.md](docs/releasing.md#the-mcp-registry-listing)).

### Changed

- The MCP server's instructions now open with when to use it (designing parts, STEP and STL files, drawings, 3D
  printing, CNC, FEM), which clients that defer tools show the model first. Eleven short tool descriptions say
  more about what they act on (`fillet`, `chamfer`, `loft`, `sweep`, `create_body`, `get_selection`, ...).

## [0.4.0] - 2026-12-28

### Added

- `extrude` `taper`, `length2` (a second length to the other side) and `up_to_face`; `pocket` `up_to_face`.
- `chamfer` `size2` or `angle` for unequal chamfers; `fillet` and `chamfer` take every edge of given `faces`.
- `pattern` grids (`count2`, `spacing2`, `direction2`) and `mirror_face` to mirror across a face.
- New tools: `draft` (draft angles on faces), `split` (a solid in two with a plane), `offset_solid` (grow or shrink a
  solid) and `spring` (helical compression springs: rate, stresses, buckling, natural frequency, and the model).
- Engineering calculations, on request in the `engineering` tool group: `fit_calc` (ISO 286 fit limits and
  clearances; with a hub, the Lamé press fit: pressure, holding torque, stresses, press force and shrink
  temperature), `tolerance_stack` (worst case and RSS with each dimension's share and the expected out-of-spec
  rate), `bearing_life` (ISO 281 L10 with X/Y factors and reliability), `shaft_check` (von Mises, safety factor,
  twist, smallest diameter), `beam_calc` (cantilever, simply supported and fixed beams) and `belt_drive` (GT2,
  HTD, T, MXL, XL and L timing belts: belt length and exact centre distance).
- `key_check`: DIN 6885 parallel key for a shaft with its hub pressure and shear, and it cuts the keyway into a
  shaft (form A or B) or a hub bore, in Part and PartDesign.
- `add_standard_part` power transmission parts: `helical_gear` (helix angle and hand; `mesh_with` pairs it with
  an opposite-handed gear), `internal_gear` (ring gears; a spur gear with `mesh_with` goes inside, or a ring
  around a pinion), `timing_pulley` (GT2, GT3, HTD 3M/5M/8M, MXL, XL, T5, T10, with flanges), `sprocket`
  (ISO 606 tooth form, chains 04B to 16B and ANSI 25 to 80), `shaft_collar` (DIN 705 A),
  `external_retaining_ring` (DIN 471) and `internal_retaining_ring` (DIN 472) with their groove sizes, and
  `spline_shaft` (ISO 14 light and medium series), all with bought prices for costing.
- `set_screw` on spur and helical gears, pulleys and sprockets: a tapped-size radial hole through the hub.
- Hypoid gears: `add_joint` and `edit_joint` take `hypoid` for a gears joint between hypoid gears (offset bevel
  gears, the radii in the ratio of the teeth), and `motion_study` turns them the way bevel gears turn, from the
  side of the crossing each gear is on. Without it, gears on crossed axes are taken as crossed helical gears.
- `add_standard_part` types: `set_screw` (ISO 4026) and `cup_point_set_screw` (ISO 4029), `threaded_rod` (DIN 976-1,
  any length), `lock_nut` (nylon insert, ISO 10511), `thin_nut` (ISO 4035), `flange_nut` (DIN 6923) and
  `spring_washer` (DIN 127 B).
- Fine metric threads (`M8x1`, `M12x1.5`, from M8) for hex head screws and bolts (ISO 8676, ISO 8765), socket head
  cap screws (DIN 912), nuts (ISO 8673, 10512, 8675) and threaded rod; washers take fine sizes too.
- Inch hex cap screws (`hex_head_screw`, `hex_head_bolt`, ASME B18.2.1, 1/4 to 1/2 in) and button head socket cap
  screws (ASME B18.3, #4 to 1/2 in).
- `fasten` `nut_type`: `lock_nut`, `thin_nut` or `flange_nut` instead of the ISO 4032 nut.
- An NdFeB magnet material: magnets get a material and a mass by default, and a price per kg for costing; bought
  prices for the new fasteners.
- Lead screw threads for `thread` and `hole`: metric trapezoidal `Tr8x1.5` to `Tr50x8` (ISO 2904, multi-start as
  `Tr8x8(P2)`) and ACME `1/4-16` to `2-4` (ASME B1.5), cosmetic or modeled.
- `thread` `chamfer` (45 degree start chamfer to the root diameter, or a 90 degree countersink at a bore's mouth) and
  `undercut` (DIN 76-1 form A relief groove at the end of an external thread).
- `hole` `head: spotface` (a 0.5 mm washer seat; `fasten` puts the washer on it), `pattern` (bolt circles and grids
  instead of positions) and `tolerance` (an ISO 286 class such as H7 on plain holes, with its limits and callout).
- `bolt_joint`: preload and tightening torque of metric screws (VDI 2230, property classes 4.6 to 12.9, A2 and A4)
  and the thread engagement a tapped hole needs.
- `sheet_metal` `gauge` (and `gauge_system`): the thickness from the steel, galvanized, stainless or Brown & Sharpe
  (aluminium, copper, brass) gauge table, following the material.
- `sheet_metal` press brake numbers per bend: springback and the angle to bend to, the V die, the air bending force,
  the smallest flange; `tensile_strength_mpa` overrides the typical value.
- `sheet_metal` `bend_order`: a suggested bend sequence (lips and hems on flanges first, short bends before long).
- `sheet_metal` `blank`: the blank's size and mass, and how many fit on a stock sheet (`stock_sheet`, default 2500 x
  1250 mm) with the material used.
- `sheet_metal` `grain`: the rolling direction; each bend says how it lies to the grain, the blank keeps it on the
  sheet, and `check_manufacturability` flags bends along it.
- `export_flat_pattern` to a `.csv` path writes a press brake setup sheet; `bend_layers: by_direction` puts bend lines
  on `BEND_UP` and `BEND_DOWN`.
- `check_manufacturability` (sheet metal): cutout spacing, cutout distance to the sheet's edge and narrow slots.
- `sheet_metal` `forms`: embosses (round or rectangular), stiffening ribs, louvres and extruded holes for tapping
  (the bore from `thread`, the pilot hole in the blank from the collar's volume), on any face, up or down.
- `sheet_metal` `hardware`: self-clinching nuts, studs and standoffs (M2.5 to M8); the mounting holes are cut in the
  blank and the fasteners are a separate object rebuilt with the part.
- `export_flat_pattern`: a `FORM` layer with each form's footprint.
- `check_manufacturability` (sheet metal): forms near bends and edges, form depth and spacing, fasteners' edge
  distance, sheet thickness and hardness.
- `estimate_cost` (sheet metal): forming per form with a tool setup per kind of form, and a cost per fastener
  (`form_cost`, `form_setup`, `hardware_cost`).
- `analyze_stress`: `moment` loads (N·m) and remote loads (a force at a `point`, through a rigid bracket on the
  faces); `springs` (elastic supports by total stiffness or foundation modulus, along the normal or x/y/z, with
  their reactions in the equilibrium check and `support_reactions_n`); symmetry planes at any angle;
  `refine_edges` and `refine_points`; `temperatures` (faces held at temperatures: steady conduction and the
  thermal stress in one step), with the temperature range in the result and `plot: "temperature"`.

### Changed

- Shorter `hole` description, to leave room in the prompt for small context windows.
- Sheet metal bend tables are interpolated between rows (by radius at the same thickness, else by R/t) instead of
  falling back to the generic chart.

### Fixed

- `motion_study`: a coupling it can't follow (a belt between axes at an angle, bevel gears referenced where their
  axes meet, gears with no pitch radius) no longer stops a study that doesn't turn it; it is listed under
  `couplings_not_followed`.
- `motion_study`: driving a joint on a gear carrier as well (a cover hinged to it) no longer makes the study take
  that joint for the carrier's own, which stopped it with an "axis at an angle" error.
- `motion_study`: the `ratio` reported for bevel gears had the wrong sign when a gear sat on the far side of where
  the axes meet; it now matches how the gears turn.

## [0.3.0] - 2026-12-26

0.2.0 was prepared but never published; its changes are part of this release.

### Added

- `analyze_stress` supports: `supports` (held in some directions, free to slide in the others), `symmetry_faces`
  (half or quarter models) and `displacements` (faces moved by a given amount, with the force each support takes in
  `support_reactions_n`).
- `analyze_stress` loads: `torque` (N·m about an axis, spread as a shaft carries it), bearing loads (`bearing: true`,
  a pin or shaft pressing a hole), `rotation` (centrifugal load from rpm) and `temperature_change` (thermal stress).
- `analyze_stress` `analysis: buckling`: linear buckling factors with a verdict against a margin of 3 and the mode
  shape plot.
- `analyze_stress` `refine_faces` (finer mesh on chosen faces) and `report_faces` (highest stress and safety factor
  per face).
- `add_gdt` frame options: `projected_height` (Ⓟ 12), `composite` (a two-row frame whose lower row refines the
  upper one), `all_around` and `between` (J ↔ K) for profile tolerances, `unequal` (Ⓤ, unequally disposed profile
  zones) and `common_zone` (CZ).
- `add_gdt` `targets`: datum targets (ISO 5459), point, line or area, drawn as an X on the surface with a leader to
  the divided target circle.
- Surface texture symbols take a second requirement (`second`), the machining allowance (`allowance`) and
  `all_around`.
- `break_view` `style`: round bars and tubes get the conventional S-break (auto), others the zigzag.
- `generate_toolpaths` `simulate`: removes material on a height map from above with each tool's shape and compares
  it with the part; gouges and rapid moves through material become warnings, material left on the part is reported.
- `generate_toolpaths` `chamfer_tool_diameter`: cuts the part's 45 degree chamfers (straight edges and round holes)
  with a 90 degree V-bit along their lower edges, before the profiles; chamfers too big for the V-bit are reported.
- `generate_toolpaths` `thread_mill_diameter`: thread mills the tapped holes the hole tool made, on a helix one lead
  per turn (right- and left-hand, multi-start), after drilling; taper threads and holes the tool does not fit are
  reported.
- `generate_toolpaths` `preview` (an SVG of the toolpaths from above, cuts shaded by depth) and `setup_sheet`
  (`<name>-setup.md` for the operator: stock, zero, tools, operations with times, warnings).
- `generate_toolpaths` times count acceleration and corners (`acceleration`, default 300 mm/s^2, Grbl's junction
  deviation model), with `time_at_full_feed_s` for comparison.
- `generate_toolpaths` options: `units: inch` (G20), `coolant` (mist M7 / flood M8, off at tool changes and the
  end), `probe_plate` (zero Z on a touch plate with G38.2 / G31 and G92 after every tool is loaded) and `air_cut`
  (a dry run that high above the stock).
- Rate `markup_percent` (default 0): a margin on every cost of `estimate_cost`, and on the batch totals of
  `estimate_assembly_cost` (the parts stay at cost), to turn an estimate into a selling price.
- `estimate_cost` process `metal_printing`: laser powder bed fusion of metal parts (powder with supports, melting
  and recoating time, build setup with stress relief, post-processing), with metal powder prices; `compare`
  includes it for metal parts.
- `estimate_assembly_cost` nests sheet metal parts of the same material and thickness together on stock sheets
  (`sheet_width`, `sheet_length`, `nest_gap`) per batch of assemblies and charges the sheet used instead of
  each part's rectangle plus scrap (`nesting`: sheets, utilisation, both costs).
- `shop_rates`: your shop's rates, material prices and currency in `shop-rates.json` in the project folder, used
  by `estimate_cost`, `estimate_assembly_cost` and the costed bill of materials instead of the defaults (a call's
  own values still win); checked when read, with `reset_rates` and `clear`.
- `estimate_cost` uses the last `slice_for_print` (one part, with a slicer: time and filament per copy) and the
  last `generate_toolpaths` of a part in the session while its shape is unchanged, without `print_time_h`,
  `filament_g` or `machining_time_min`; the result says so.
- `estimate_assembly_cost` gives bought standard parts quantity price breaks (packs and reels: fasteners down to
  x 0.3 from 10000, other parts to x 0.7 from 1000), per batch in `unit_prices`; prices given in `prices` are
  kept as they are.
- `estimate_cost` lasers flat plates: a part of constant thickness cut square (outline and holes), up to 25 mm
  and a quarter of its shorter side, is costed as `sheet_metal` from plate with no flat pattern; `auto` picks it
  for metal plates and `compare` includes it.
- `estimate_cost` `finish`: anodising, hard anodising, powder coat, paint, zinc or nickel plating, passivation or
  bead blasting, by surface area with the shop's set-up charge per batch, refused for materials it does not suit;
  `finish_price_per_dm2` and `finish_setup` for your shop's prices.
- CNC milling estimates count the drilling: each hole `recognize_features` finds adds `hole_seconds` (twice with
  a counterbore or countersink) and its depth at the material's drilling feed, each thread the hole or thread
  tool recorded adds `tap_seconds` (`details.drilling`).
- `estimate_cost` process `cnc_turning`: round parts (shafts, pins, bushes, flanges) turned from the next stocked
  bar size on a CNC lathe, with the turning axis found from the faces (the revolved faces on one axis, spheres
  centred on it, faced ends round about it); turning time from the removed volume and turned surface; the faces
  that are not turned (flats, cross and off-axis holes, keyways) milled as features in a second setup. `auto`
  picks it for round metal parts, `compare` includes it for turned parts. See
  [docs/part-cost.md](docs/part-cost.md).
- Quote sheets: `estimate_cost` and `estimate_assembly_cost` take `path` to write the estimate as a `.md` or
  `.csv` file in the project folder, a process, a comparison or an assembly, each marked as an estimate, not a
  quote. `bill_of_materials` takes `cost_batch` to add each part's rough unit and line cost per assembly. See
  [docs/part-cost.md](docs/part-cost.md#quote-sheets).
- `estimate_cost` process `injection_molding`: the mould's cost from the plate size, the part's complexity (face
  count) and the side actions its undercuts need (as `check_manufacturability` finds them; `pull_direction`),
  for one or more cavities; the cycle from the nominal wall's cooling time; the press rate from the clamp force;
  pellet prices. Default quantities 100, 1000, 10000; `repeat_batches` leaves the mould out. `compare` includes
  it for plastic parts, over 1 to 10000 parts, with the break-even batch size against each other process. See
  [docs/part-cost.md](docs/part-cost.md).
- `motion_study` follows bevel gears: a `gears` joint between gears whose axes meet (right-angle drives, bevel
  differentials with spider gears on pins in the carrier) turns each gear about its own joint's axis by the
  ratio of the pitch radii. Belts between axes at an angle are refused with an explanation.
- Worm drives: `add_joint` and `edit_joint` take `hand` (the worm's thread hand) for a gears joint between a
  worm and its wheel, with the radii in the ratio starts : teeth, and `motion_study` turns the wheel by that
  ratio, the way the hand and the worm's side of the wheel say.
- `motion_study` follows rack-and-pinion joints: turning the pinion slides the rack along its slider by
  2π × the pitch radius per turn, driving the rack's slider turns the pinion, and with the rack fixed the pinion
  carries its carriage along it (a gantry).
- `motion_study` follows crossed helical gears: a `gears` joint between gears whose axes cross at any angle
  without meeting, with the radii in the ratio of the teeth and `hand` the hand of their teeth, turns the
  other gear by that ratio. Helical gears on parallel axes already turned like spur gears.
- `estimate_assembly_cost`: a rough cost of a whole assembly per unit and per batch of assemblies, from its bill
  of materials: made parts estimated like `estimate_cost` (process per part settable), standard parts (screws,
  nuts, washers, pins, inserts, magnets, bearings, gears, racks, T-slot profiles) bought at a unit price from
  size rules or the price given, plus fitting labour; with each part's cost and the largest costs.
- `estimate_cost` process `compare`: ranks the processes that suit the part's material by the price per part at
  each quantity, with each one's breakdown and the processes left out and why.
- `motion_study` follows gears and belt joints: the coupled gear or pulley turns on its own joint by the
  ratio of the pitch radii (opposite ways for gears, the same way for a belt), down a gear train, and
  through planetary trains: a planet turns relative to its carrier, so with the ring held, driving the
  sun turns the carrier and planets, and driving the carrier turns the sun. Compound trains too: stepped
  planets of gears fixed together, stages in series, and a sun turning on another stage's carrier.
  Before, the study refused them, because FreeCAD's solver fails when a coupled joint is held.
- `generate_toolpaths` mills the bottom in a second setup (`flip`: `x` or `y`): floors facing down and holes
  drilled from below, then the outline last, in a second program, with how to turn the stock over and zero
  it again (`zero`: `corner` or `center`), and a warning when the part has little flat top to rest on.
  Without `flip`, it says which features only the bottom reaches. See docs/cam.md.
- `motion_study` `also`: more joints driven together with the first one over the same steps (an XY stage, a
  two-joint arm).
- `estimate_cost` takes `machining_time_min`, the cutting time from `generate_toolpaths`, in place of its rough
  removal-rate time for CNC milling. See [docs/part-cost.md](docs/part-cost.md).
- Left-hand and multi-start threads: `left_hand` and `starts` (1 to 4, metric and Unified) on `hole` and
  `thread`, designated per ISO 965-1 (`M16xPh3P1.5-6H-LH`) and ASME B1.1 (`1/4-20 UNC-2B-LH`,
  `.250-.050P-.100L (2 STARTS) UNC-2B`), modeled with one helix per start, with the handedness checked.
- Drawings call out external threads made with the `thread` tool (a dimension across the shaft in a side view)
  and draw them the ISO 6410-1 way in exported SVG, PDF and DXF (thin root lines, thick thread limit,
  three-quarter circle end-on).
- Benchmark: five advanced tasks with reference solutions and checks: a plate fastened with ISO 4762 screws,
  a shaft with an M10 thread and a cross hole, an engraved part number, a U-shaped sheet-metal bracket with its
  flat-pattern DXF, and a meshing spur gear pair. Reference solutions can call the copilot's tools
  (`openfillet.bench.solution_tools`); new suite checks `parts_at`, `thread_record`, `engraved`,
  `flat_pattern_dxf`, `gear_pair` and `points_inside`.
- `import_assembly`: a multi-body STEP (IGES, BREP) file becomes an assembly with one part per solid where
  the file puts it, grounded at the first; identical solids (found by their inertia and vertices, also at
  other orientations) become links to one part, so the bill of materials counts them.
- `create_drawing` `exploded=true`: an exploded isometric view of an assembly next to the assembled
  orthographic views, with the parts list, balloons on the exploded view and chain-line trails along the
  explode directions (`trails`).
- `fasten` on a part in an assembly joins each fastener to the part with a Fixed joint, so the screws move
  with it; naming the part's source fastens its instance in the assembly.
- `generate_toolpaths`: CNC toolpaths for 2.5D milling and routing of a part from the top with FreeCAD's CAM
  workbench (1.0 and later): facing, pockets (offset or adaptive clearing), drilling of the holes the hole tool
  recorded, cut-outs and the outline with holding tabs. Feeds and speeds come from a small table by stock
  material and tool (Machinery's Handbook and tool makers' chip-load charts, low end of their ranges). Writes
  G-code for Grbl, LinuxCNC, Mach3/4 or Marlin and returns the machining time per operation, the tools and
  warnings (corners the tool cannot reach, from check_manufacturability). Loaded on request (group `cam`).
  See docs/cam.md.
- `estimate_cost`: a rough manufacturing cost per part and per batch (quantities 1, 10, 100 by default), with
  the breakdown, for FDM and SLA printing (filament and time from the slicer's rough model or from
  `slice_for_print`'s numbers), CNC milling (bounding-box stock, removal and finishing rates by material class,
  setups from the axis directions a cutter reaches) and sheet metal (laser cut length and pierces from the flat
  pattern, bends, nested sheet). Every rate is a parameter with a documented default; prices per kg for the
  material table. Labelled an estimate, not a quote. In the on-request group `costing`. See
  [docs/part-cost.md](docs/part-cost.md).
- `recognize_features`: the features of a solid without history (a STEP import), by face: holes (through or
  blind; simple, counterbored, countersunk, with drill points and entry chamfers) matched to the ISO and ASME
  hole tables ("M6 clearance (normal)", "M8 tap drill", "1/4-20 UNC tap drill") and grouped with their
  pattern (row, grid, PCD); fillets and chamfers with their sizes; pockets, slots, through cut-outs and
  bosses with depth and floor face; walls thinner than `min_wall`. See
  [docs/feature-recognition.md](docs/feature-recognition.md).
- `record_recognized_holes`: records the recognised holes as the hole tool's `CopilotHoles` records on the
  object, without changing its geometry, so `fasten` puts screws into them and drawings call them out.
- Fine metric threads (ISO 261/262, `M3x0.35` to `M24x2`) with ISO 2306 tap drills and the ISO 965-1 6H minor
  diameter range, for `hole` and drawings (`M8×1`).
- Inch threads over 1 in to 2 in (ASME B1.1): UNC to 2-4 1/2, UNF to 1 1/2, UNEF to 1 5/8 and the 8-UN series,
  with tap drills; mixed numbers such as `1 1/4-7` and `1-1/2-12 UNF`.
- Pipe threads 1/16 to 2 in: BSP G (ISO 228-1), Rp, Rc and R (ISO 7-1) and NPT (ASME B1.20.1), with tap drills.
  Rc and NPT ports are drilled as a 1:16 tapered bore; in a Body the `PartDesign::Hole` uses FreeCAD's own pipe
  thread where it has one.
- `hole` drills radially into the outside of a shaft or tube: `radial_positions` gives each hole's axial
  position and angle; through (cross) holes and blind holes, one feature per direction.
- Modeled threads in the Part workflow, and `thread_clearance` for modeled threads (for example 0.15 mm for FDM
  printing). Modeled threads are checked for a valid solid and their swept volume.
- A `thread` tool: cosmetic or modeled threads on a shaft, a pipe end or an existing bore, recorded in
  a `CopilotThreads` property; threaded bores show on drawings like tapped holes. Like the standard-parts tools, the model loads it with `load_tools` when needed.
- Assemblies: joint limits (`min_angle`, `max_angle`, `min_length`, `max_length`) on revolute, slider
  and cylindrical joints, and screw and belt joints next to gears and rack-and-pinion. Gears and belt
  joints need FreeCAD 1.1: they crash FreeCAD 1.0's solver, so they are refused there. `add_joint`
  reports the joint's position on FreeCAD's scale.
- `edit_joint`: change a joint's references, type, offset, angle, coupling values, limits, label or
  suppression in place.
- `motion_study`: drive a revolute or slider joint through a range in steps, check each step for
  collisions and the minimum clearance, report the first colliding step, and optionally render frames
  and an animated GIF (pure-Python encoder in `scene/gif.py`).
- `explode_assembly`: an exploded copy of an assembly along automatic or chosen directions, for
  screenshots and exploded drawings with balloons; `collapse=true` removes it. The original assembly
  and its joints are not changed.
- `add_standard_part`: screws (ISO 4762, 4017, 4014, 10642, 7380; M2 to M24 in the standards' preferred
  lengths), ISO 4032 nuts, ISO 7089 / 7090 washers, ISO 8734 dowel pins, deep groove ball bearings, involute
  spur gears and racks (`mesh_with` places one in mesh with another) and T-slot profiles, sized from tables
  with their sources, labelled with their designation and steel (profiles aluminium) by default. See
  [docs/standard-parts.md](docs/standard-parts.md).
- `fasten`: puts matching screws, and washers and nuts if asked, into the holes the `hole` tool recorded,
  seated on the counterbore floor, in the countersink or on the face, with the shortest preferred length that
  clamps the part and holds; checks the result for collisions.
- The bill of materials lists the designation of standard parts.
- `run_variants`: design variants (configurations). A table of variants (name and parameter values) or a
  sweep of one parameter; each variant is set in the parameter spreadsheet, recomputed, checked, measured
  (size, volume, mass when a material is set) and optionally exported to STEP/STL/3MF/DXF files named
  after it, then the original values are restored (or one variant is left applied). The table is stored
  in the document as a "Variants" spreadsheet, so a later request can re-run or extend it. Loaded on
  request (tool group `variants`). See [docs/variants.md](docs/variants.md).
- `hardware_pocket`: pockets for 3D printed parts: holes for brass heat-set inserts (M2 to M8, ruthex / CNC
  Kitchen sizes, L + 1 mm deep, optional chamfer), hexagon nut traps (open at the face, or buried with a slot to
  slide the nut in) and disc magnet pockets, with print clearance. They are recorded (`CopilotPockets`), and
  `fasten` puts in the inserts, nuts or magnets with matching screws. See
  [docs/print-hardware.md](docs/print-hardware.md).
- Inch fasteners in `add_standard_part` and `fasten`: ASME B18.3 socket head cap screws and flat head socket
  cap screws, ASME B18.2.2 / B18.6.3 hex nuts and ASME B18.22.1 SAE and USS washers, #4 to 1/2 in, so holes
  drilled for inch sizes can be fastened.
- `add_text`: engrave or emboss text and logos on a face. Text in a font file (FreeCAD's osifont by
  default, a family name looked up in the system's font folders, or a .ttf/.otf file) stays editable as a
  ShapeString with a Pocket/Pad or Extrusion and Cut/Fuse; a built-in single-stroke font (Hershey Simplex)
  cuts grooves of a given width for CNC engraving and needs no font file. Text wraps around the outside of
  cylinders with a uniform depth; logos come from SVG or DXF files. Text that does not fit the face is
  refused with the height that would fit, and strokes thinner than `min_feature` are flagged. See
  [docs/text.md](docs/text.md).
- Broken views: `create_drawing` with `break: true` (or `break_view` afterwards) shows a long part shortened
  on its drawing, taking out stretches of constant cross-section (by default the middle of the longest),
  with zigzag break lines; length dimensions across a break keep their true value in the PDF, SVG and DXF
  writer and in FreeCAD's page. See [docs/drawings.md](docs/drawings.md).
- Offset (stepped) and aligned section views: `add_section_view` takes the cutting line's corners as `points`;
  the base view shows the chain line with its steps or bend, the section shows each leg's cut (an aligned
  section's inclined leg revolved into the plane) hatched, in the PDF, SVG and DXF writer and in FreeCAD's page.
  See [docs/drawings.md](docs/drawings.md).
- GD&T on drawings: `add_gdt` puts datum feature symbols (ISO 5459 / ASME Y14.5), feature control frames
  (all fourteen characteristics, Ø zones, Ⓜ / Ⓛ modifiers, up to three datum references) and surface
  texture symbols (ISO 21920-1: material removal required or prohibited, Ra/Rz value, lay, method) on a
  drawing, attached to a surface seen edge-on in a view or under a size dimension or hole callout. The
  layout keeps room for them, the PDF, SVG and DXF exports draw them (DXF layers `GDT` and `SURFACE`),
  FreeCAD's page shows them, and `get_drawing_info` lists them.
- Sheet metal parts: the `sheet_metal` tool builds a bent part from a base, flanges, hems, jogs and cutouts
  stored as a description on the document, with its flat pattern from the K-factor (given, from a bend
  table, or from a chart by material). Four flanges close a box at the corners, and flanges that end
  inside an edge get bend reliefs. Changing the part rebuilds the solid and the flat pattern. See
  [docs/sheet-metal.md](docs/sheet-metal.md).
- `export_flat_pattern` writes the flat pattern as DXF, with bend lines and bend notes on their own layers.
- `unfold_sheet_metal` makes the flat pattern of a bent solid not made with `sheet_metal`: an imported STEP,
  or a `sheet_metal` part changed with holes or cuts. It finds the thickness and the bends, takes the
  K-factor from the given value, a bend table or the material, and refuses solids that are not a sheet of
  constant thickness. `export_flat_pattern` writes its DXF.
- `slice_for_print`: slices parts with the slicer installed on the computer (PrusaSlicer, OrcaSlicer, Bambu
  Studio, ElegooSlicer; CuraEngine experimental), found on PATH, as an AppImage or in the usual install
  folders on Linux, macOS and Windows, with the slicer's own profile for the printer named (layer height,
  infill, supports, material, orientation from `check_printability`, copies). Saves G-code (`.bgcode` for
  Prusa printers that use it, `.gcode.3mf` for Bambu) and a print-ready 3MF in the project, and reports print
  time, filament length, weight and cost. Without a slicer it gives a rough estimate from the volume and
  says how to install one. In the web app: **Slice** in the ribbon's Inspect group, and G-code downloads in
  the file list. See docs/printing.md.
- `check_printability` takes a `printer` (for example "Prusa MK4", "Bambu Lab P1S", "Elegoo Neptune 4
  Plus") and checks its build volume.
- Stress analysis: `analyze_stress` runs a linear static FEA of one solid (fixed faces, forces with a
  direction or normal to faces, pressures, gravity) with Gmsh and CalculiX, the programs FreeCAD's FEM
  workbench uses, and reports the peak von Mises stress and displacement with their location and faces,
  the safety factor against yield, the support reaction as an equilibrium check, warnings (peaks at
  supports, stress above yield, large deflection) and a colour plot of the stress or displacement.
  `stress_results` returns the last result, which is stored in the document. A missing solver gives
  install instructions. See [docs/fem.md](docs/fem.md).
- Modal analysis: `analyze_stress` with `analysis: "modal"` finds the lowest natural frequencies and mode
  shapes (CalculiX frequency step), with the effective mass each mode moves and, with `excitation_hz`, a
  resonance check against that frequency and its double ("will it resonate at the motor's 50 Hz?").
- The web app's 3D view colours the analysed part by the result (von Mises stress, displacement or the
  mode's motion) in the plot's bands, with a legend, a marker at the maximum and a button to turn the
  colours off; they go away when the part changes. `GET /api/projects/<id>/results` serves them.
- The software renderer draws per-triangle colours (result plots) and reports its projection for overlays.
- White oak has a Poisson's ratio in the materials table (USDA Wood Handbook, table 5-2).

### Changed

- Placements are reported the short way round: a rotation angle of at most 180 degrees, with the axis
  flipped if need be (90 about -Z rather than 270 about +Z), whichever way FreeCAD stored the turn.
- `fasten` reads objects that carry several hole records (`{"holes": [...]}`), numbering their holes in
  order across the records.
- Modeled threads in a Body are a `PartDesign::SubtractiveHelix` after the hole (drilled at the tap drill)
  instead of FreeCAD's `ModelThread`, so both workflows build the same thread.
- `hole` no longer requires `positions` (radial holes use `radial_positions`); a hole's `CopilotHoles` record
  gains keys for taper ports, modeled threads and radial holes, existing keys are unchanged.
- An inch size that isn't in the tables names the UNC, UNF, UNEF and 8-UN series; a metric pitch that isn't
  standard lists the fine pitches of that diameter.
- Specialised tool groups can wait for `load_tools` with the full tool set too, not only with the lean one,
  so new tools do not make every request longer. These groups are: drawings, assemblies, standard parts
  (with the 3D printing hardware), sheet metal, printing (slicing), simulation (stress analysis), threads,
  variants, CNC toolpaths (cam), cost estimates (costing) and feature recognition. The lean tool set
  (small context windows) also defers reworking sketches and features (group `sketch_rework`).
- `check_manufacturability` with `process: sheet_metal` reads a sheet metal part's description: it takes
  the thickness from it and checks flange lengths, bend reliefs and cutouts near bends.
- 3MF export keeps each object's name, colour and material, and writes an assembly as one object with
  several parts, so PrusaSlicer, OrcaSlicer and Bambu Studio set the plate up as modelled.
- Stop in the web app also stops a running slicer.
- CI installs CalculiX and Gmsh in the FreeCAD jobs.

### Fixed

- `estimate_cost` with process `sla` named the part's assigned material (e.g. PETG) though it prices resin; it
  now says standard resin.
- The slicer finder reports a macOS app's profiles folder as it is spelt on disk (`Contents/Resources`):
  on a case-insensitive disk the lowercase `resources` folder of other layouts also matched.
- `generate_toolpaths` no longer cuts through the mouth of a pocket from below as if it were a cut-out, and no
  longer mills the drilled holes along with the cut-outs.
- MCP clients are told that `analyze_stress` runs other programs (Gmsh and CalculiX), as `slice_for_print`
  does, and that `recompute` can change the model; it was announced as read-only.
- The system prompt names the modeled-thread options of `hole` (`model_thread`, `thread_clearance`) and
  `thread` (`modeled`, `clearance`) separately, and mentions `stress_results` for follow-up questions.

## [0.1.1] - 2026-12-20

### Added

- `openfillet bench --budget USD`: a spending limit for a benchmark. Runs it cuts short are listed as
  unfinished, not counted as failures.
- Prices for OpenAI's gpt-6 and gpt-5.4 to gpt-5.6 models and Google's Gemini 4 models. The presets' default
  models for OpenAI and Gemini had none, so their costs showed as unknown and dollar budgets did not apply.

### Changed

- The benchmark report estimates costs from the built-in prices when the profile sets none.
- The sketch tools' description says which lines a rectangle consists of and how to dimension it.

### Fixed

- A sketch constraint with the wrong number of arguments no longer ends FreeCAD: the model gets an error that
  lists the accepted forms. The tool description itself gave such a form as an example (`DistanceX`).
- Interrupting `openfillet bench` also stops the run under way; its worker used to go on calling the model.
- Costs count what was left out before: OpenAI's charge for cache writes (GPT-5.6 and later), and the higher
  prices of some models for long prompts (Claude Haiku 5.5 over 100,000 tokens, Gemini Pro over 200,000, OpenAI
  over 272,000). Dollar budgets now stop in time for them.

## [0.1.0] - 2026-12-19

The first public release. The app, its tools and the add-on came with pull requests #1 to #18, and most of
what follows them in this list with [#20], which closed the gaps found in a review of the product.

### Added

- **The copilot and its CAD tools** ([#1]): an agent loop that drives FreeCAD through 64 tools (inspect,
  sketch, extrude/pad, pocket, revolve, loft, sweep, primitives, booleans, fillet, chamfer, shell,
  patterns, transforms, parameters and expressions, STEP/IGES/BREP/STL/OBJ/3MF import and export,
  screenshots, `run_python` with approval, FreeCAD API lookup). Tools detect Part versus PartDesign and
  create the matching feature. Every change runs in its own undo transaction and is rolled back if the
  feature fails or the shape is invalid; **Undo turn** reverts a whole request.
- **Providers** ([#1], [#19]): Anthropic Messages, OpenAI Responses and Chat Completions, Google Gemini and any
  OpenAI-compatible API (OpenRouter, Groq, DeepSeek, Mistral, xAI, Together, Azure OpenAI, Ollama, LM
  Studio, vLLM, llama.cpp), standard library HTTP and SSE only. Profiles can be switched mid-conversation.
- **The FreeCAD add-on** ([#1]): a chat panel docked in FreeCAD, with streaming replies, tool calls you can
  expand, settings and transcripts; a headless CLI for `freecadcmd`.
- **The web app** ([#3]): projects, uploads of STEP, IGES, BREP, STL, OBJ, 3MF, PLY and FCStd files, chat
  turns that keep running when the page is closed, and downloads of the changed model in any format
  under the uploaded file's name.
- **3D view in the web app** ([#4]): a WebGL viewer that follows every change, face and edge picking that is
  sent with the next message, standard views, and a server-side `capture_view` that renders the model
  without FreeCAD's GUI for vision models.
- **Hole tool** ([#5]): clearance, tapped, counterbored and countersunk holes for metric screws M1.6 to M24,
  sized from ISO tables ([docs/holes.md](docs/holes.md)).
- **Long conversations** ([#6]): old screenshots and tool results are trimmed and older turns summarized for
  the model as a conversation nears the context window; the transcript keeps everything.
- **Benchmark** ([#7], [#20]): 47 CAD tasks with geometric checks (33 basic, 14 advanced), record and
  replay of provider exchanges (cassettes), reports, and a manual GitHub workflow for real models
  ([docs/benchmark.md](docs/benchmark.md)).
- **Assemblies** ([#9]): parts as links, joints through FreeCAD's Assembly workbench, collision and
  clearance checks, bills of materials ([docs/assemblies.md](docs/assemblies.md)).
- **Materials, mass and inertia** ([#11]): a table of common metals, plastics and woods plus FreeCAD's
  material library, saved in the document; mass, centre of mass and inertia ([docs/materials.md](docs/materials.md)).
- **DXF and SVG** ([#12]): 2D drawings import as sketches; faces, sections and projections export as DXF or
  SVG for laser, waterjet, plasma and CNC-router cutting ([docs/dxf-svg.md](docs/dxf-svg.md)).
- **Engineering drawings** ([#10]): TechDraw pages on ISO sheets with a filled-in title block, first- or
  third-angle views, overall dimensions, hole callouts and positions, section views; PDF, SVG and DXF
  export, also without the GUI ([docs/drawings.md](docs/drawings.md)).
- **MCP server** ([#8]): `openfillet mcp` for Claude Desktop, Claude Code, Cursor and other MCP clients,
  headless, or in an open FreeCAD window through the add-on's MCP listener and a relay.
- **The desktop app** ([#13]): `openfillet` opens OpenFillet's own window and runs FreeCAD in the
  background as its engine; it finds FreeCAD, restarts it after a crash, and keeps the engine private to
  the session with a token.
- **Design tree** ([#15]): the model's features in the sidebar, as in FreeCAD's tree; select, highlight
  and hide objects from it.
- **Collapsible files panel** ([#14]).
- **Search (Ctrl+K)** ([#16]): commands, what the copilot can do, projects, objects and files, with typo
  tolerance.
- **Properties panel** ([#17]): the properties of a picked face, edge or object, including the parameters
  and expressions that drive it.
- **Command ribbon** ([#18]): commands for the selection (fillet, chamfer, hole, shell, extrude, pocket,
  material, colour, mass, measure, delete, view) that run as undoable steps, plus suggested requests.
- **One-line install**: `install.sh` (Linux, macOS) and `install.ps1` (Windows) install OpenFillet
  without root through pipx, uv or a private venv, and offer to download FreeCAD;
  `openfillet install-freecad` downloads FreeCAD's latest release for this computer and checks its
  SHA-256. Running it again upgrades. Packaged for PyPI as `openfillet`, with a release workflow that publishes through Trusted
  Publishing ([docs/install.md](docs/install.md), [docs/releasing.md](docs/releasing.md)).
- **Benchmark results you can publish**: `openfillet bench --table` for a Markdown pass-rate table by model ([docs/results.md](docs/results.md)),
  and a CADGenBench adapter that packages a submission without uploading it
  ([docs/cadgenbench.md](docs/cadgenbench.md)).
- **Linux, macOS and Windows**: CI runs the unit tests and the installers on all three. The integration tests
  with FreeCAD run on Linux.
- **Demo film**: [`docs/demo/openfillet-demo.mp4`](docs/demo/openfillet-demo.mp4), 1 min 48 s of the
  real app: a pillow block from one sentence, changed in place, checked for milling and fixed by hand,
  drawn with a section and downloaded as STEP. `tools/demo/make_demo.py` records it again
  ([docs/launch.md](docs/launch.md#the-demo-film)).
- **First run**: a welcome screen with template cards (enclosure, bracket, flange, shaft, laser-cut
  plate, drawing, changing a STEP file), and recorded demos that replay through the real tools and
  FreeCAD with no API key ([docs/first-run.md](docs/first-run.md)).
- **Images and drawings in chat**: attach photos, sketches and PDF drawings by paperclip, paste or drop, in
  the app, the add-on (Image...) and the CLI (`--image`, `/image`) ([docs/attachments.md](docs/attachments.md)).
- **Direct editing**: properties are editable (values with units or expressions), and new tools and
  commands suppress, reorder, set the tip, re-attach sketches, and trim and offset sketch geometry
  ([docs/editing.md](docs/editing.md)).
- **Inch holes and meshes**: UNC, UNF and UNEF holes with thread depth; imported STL/OBJ/3MF/PLY meshes
  can be measured, repaired, converted to solids and edited ([docs/holes.md](docs/holes.md),
  [docs/meshes.md](docs/meshes.md)).
- **Printability and manufacturability checks** for FDM/SLA printing, CNC milling, sheet metal and
  injection moulding; the app highlights the faces of each issue ([docs/dfm.md](docs/dfm.md)).
- **Version history**: every request and command is a version of the model, with multi-level Undo and
  Redo, restore, and conversations that are kept rather than deleted ([docs/history.md](docs/history.md)).
  Retry and Edit restore the version from before the request.
- **Viewer**: view cube, grid, perspective/orthographic, section plane, on-screen measuring, and a
  resizable layout.
- **Cost control**: prices per model, a cost bar for the turn, conversation, project and day, budgets
  with a Continue button, a loop guard, prompt caching, an opt-in lean tool set, and `--max-steps` /
  `--budget` in the CLI ([docs/cost.md](docs/cost.md)).
- **Professional drawings**: detail views, centre marks and lines, tolerances and ISO 286 fits, grid
  zones, general tolerance and surface finish in the title block, notes, parts lists with balloons, and a
  layered DXF sheet with border and title block ([docs/drawings.md](docs/drawings.md)).
- **Chat**: the copilot's screenshots show under their step; copy, Retry and Edit on messages; errors are
  kept on reload; Markdown numbered lists render correctly.
- **The add-on catches up with the app**: projects, the command ribbon, an editable properties panel and
  Ctrl+K search in the FreeCAD panel ([docs/addon-panel.md](docs/addon-panel.md)).
- **For contributors**: [CONTRIBUTING.md](CONTRIBUTING.md), and forms for bug reports and feature requests.

### Changed

For anyone who used the project from GitHub before this release:

- **The project is now called OpenFillet** ([#24]; it was CAD Copilot): the command is `openfillet`, the Python
  package `openfillet` and the environment variables `OPENFILLET_...`. Settings, projects and saved API keys
  from before the rename stay in use. Uninstall the old `cad-copilot` package or add-on folder yourself, and
  point MCP clients at `openfillet mcp`.
- **Consent before remote requests**: nothing is sent to a remote model service until the user allows it
  in the app; environment API keys are read only after consent, and keys are kept in the OS's secure
  storage. The default profile is a local Ollama model ([docs/addon-index.md](docs/addon-index.md)).
- `export_drawing` uses the built-in writer for PDF, SVG and DXF by default; TechDraw's own export runs
  with `renderer: "freecad"`.
- A project is locked while the app or the add-on has it open.
- Run with `--window none`, the app reports an engine that keeps stopping on standard error only; it no
  longer opens a page in the browser of a computer that nobody may be looking at.
- The chat panel wraps long lines in the transcript ([#2]).

### Security

- The web server listens on `127.0.0.1` by default, checks the `Host` header and the origin of changing
  requests; the desktop app's engine also needs a per-start session token ([#3], [#13]).
- `run_python` asks before running, and file tools are confined to the project folder in the app
  ([#1], [#3]).
- `openfillet serve` needs a session token too, and a profile's saved API key is dropped when its address
  moves to another server.

[Unreleased]: https://github.com/Amir-Parsian/openfillet/compare/v0.6.0...HEAD
[0.6.0]: https://github.com/Amir-Parsian/openfillet/compare/v0.5.0...v0.6.0
[0.5.0]: https://github.com/Amir-Parsian/openfillet/compare/v0.4.0...v0.5.0
[0.4.0]: https://github.com/Amir-Parsian/openfillet/compare/v0.3.0...v0.4.0
[0.3.0]: https://github.com/Amir-Parsian/openfillet/compare/v0.1.1...v0.3.0
[0.1.1]: https://github.com/Amir-Parsian/openfillet/compare/v0.1.0...v0.1.1
[0.1.0]: https://github.com/Amir-Parsian/openfillet/releases/tag/v0.1.0
[#1]: https://github.com/Amir-Parsian/openfillet/pull/1
[#2]: https://github.com/Amir-Parsian/openfillet/pull/2
[#3]: https://github.com/Amir-Parsian/openfillet/pull/3
[#4]: https://github.com/Amir-Parsian/openfillet/pull/4
[#5]: https://github.com/Amir-Parsian/openfillet/pull/5
[#6]: https://github.com/Amir-Parsian/openfillet/pull/6
[#7]: https://github.com/Amir-Parsian/openfillet/pull/7
[#8]: https://github.com/Amir-Parsian/openfillet/pull/8
[#9]: https://github.com/Amir-Parsian/openfillet/pull/9
[#10]: https://github.com/Amir-Parsian/openfillet/pull/10
[#11]: https://github.com/Amir-Parsian/openfillet/pull/11
[#12]: https://github.com/Amir-Parsian/openfillet/pull/12
[#13]: https://github.com/Amir-Parsian/openfillet/pull/13
[#14]: https://github.com/Amir-Parsian/openfillet/pull/14
[#15]: https://github.com/Amir-Parsian/openfillet/pull/15
[#16]: https://github.com/Amir-Parsian/openfillet/pull/16
[#17]: https://github.com/Amir-Parsian/openfillet/pull/17
[#18]: https://github.com/Amir-Parsian/openfillet/pull/18
[#19]: https://github.com/Amir-Parsian/openfillet/pull/19
[#20]: https://github.com/Amir-Parsian/openfillet/pull/20
[#24]: https://github.com/Amir-Parsian/openfillet/pull/24
