OpenFillet 0.6.0 checks what it builds. The copilot now runs engineering analyses on a part or an assembly:
stress beyond the linear case, fatigue, vibration and shock, heat, flow, motion and topology optimisation. They run
on your computer with open-source solvers. The app gets a hands-on mode, a timeline for simulations and rendered
pictures, and there is a first test that anyone can run with their own model and check in FreeCAD. The copilot has
119 tools, up from 104 in 0.5.0; all but one of the new ones load only when a request needs them.

## Try it and check it yourself

- **The plate test** ([docs/plate-test.md](https://github.com/Amir-Parsian/openfillet/blob/v0.6.0/docs/plate-test.md)):
  two requests to your own model make a plate with four holes and widen it by 20 mm. The holes must stay 10 mm from
  the edges and the model must stay editable. The page gives the requests, what a passing result measures and
  reference files, and a report form asks how it went.
- `openfillet bench --task plate-widen --check plate.FCStd` checks a FreeCAD file you made against the same list
  without running a model, and says pass or fail for each check. The file is not changed.

## Engineering analyses

[docs/simulation.md](https://github.com/Amir-Parsian/openfillet/blob/v0.6.0/docs/simulation.md) says which analysis
answers which question and how they work together. Each needs its program installed:
[Gmsh and CalculiX, or OpenFOAM](https://github.com/Amir-Parsian/openfillet/blob/v0.6.0/docs/install.md#programs-for-the-analyses-and-for-printing).

- **Stress, further.** `analyze_stress` takes `plasticity` (a ductile material may yield; `unload` gives the
  permanent deformation), `large_deflection` for thin parts that bend far, `fatigue` for a load that repeats,
  `check_convergence` (the same on a finer mesh) and `inertia_relief` for a part that is free to move. Brittle
  materials get a safety factor against fracture, and a peak stress at a sharp inside corner gets a warning.
- **Fatigue.** New tool `fatigue_check`: whether a metal part survives a repeating load by the stress-life method,
  with notch factors, mean stress, the life in cycles and the shaft diameter needed.
- **Several parts together.** New tool `analyze_assembly_stress`: solids with their own materials, bonded where
  they touch or in contact for the pairs you name. It gives each part's stress and the force every connection
  carries, and takes a temperature change, rotation, and modal, buckling and harmonic analyses.
- **Vibration and shock.** New tool `analyze_vibration`: a frequency sweep under vibrating loads or a shaken base,
  a shock pulse, and a drop onto a rigid floor, each with the peak stress and the response curve.
- **Heat.** New tool `analyze_heat`: how hot a part gets and where, steady or over time, with convection, radiation
  and a check against a temperature limit. `analyze_stress` can take the result for thermal stress.
- **Flow (CFD).** New tools `analyze_flow` and `flow_results`: steady flow around a part (drag and lift) or through
  it (pressure drop, how the flow divides), solved with OpenFOAM. Tested on Linux. An installation's solver must
  get a flow with a known answer right before its first analysis.
- **Motion.** New tool `simulate_dynamics`: an assembly over time as rigid bodies, with joints, motors, springs,
  friction, contact, gears, belts and screws. It reports joint forces, what a motor delivers and events, and
  `loads_on` hands one part's loads to `analyze_stress`.
- **Topology optimisation.** New tool `optimize_topology`: where material can be removed while the part stays
  stiff. The result is a shape to remodel from and verify, not a finished part.
- **Saved studies.** New tool `simulation_studies`: every run is kept in the model's file, marked stale when the
  model changes, and can be run again with the old and new numbers side by side.

## Materials

- **A material library.** The built-in table grows from 24 to 104 materials in 17 categories, each with the
  properties the analyses read and the sources of its values. New tool `list_materials` looks one up, lists a
  family or ranks materials by a property.
- **Changed names and values.** `PA6`, `PP`, `PTFE`, `PVC`, `PMMA`, `PET` and `Invar` now mean OpenFillet's
  material; FreeCAD's exact name (`PA6-Generic`) still picks FreeCAD's. `Delrin` is now POM-H. Two values were
  corrected against their sources (Poisson's ratio of copper C11000, thermal expansion of grey cast iron
  EN-GJL-250), and the tensile strengths used for ASA and PLA are higher. The
  [changelog](https://github.com/Amir-Parsian/openfillet/blob/v0.6.0/CHANGELOG.md) has the numbers.

## In the app

- **Hands-on mode** (the **Hands-on** button, or H): the parts get their weight and lie on a floor, and you lift,
  push and drop them with the mouse. A part on a joint moves as the joint lets it. The model is never changed.
- **Simulation.** A dynamics run plays in the 3D view on a timeline, with a chart of up to four quantities and a
  CSV download. **Simulations** in the sidebar lists the saved studies.
- **Appearances, environments and rendered pictures.** `set_appearance` takes one of 64 looks (woods, metals,
  plastics, glass and more), `set_environment` sets backdrop, lights and floor, and `render_image` saves a picture.
  The 3D view shows them live.
- **Assemblies.** **Explode**, **Board** and **Assemble** in the ribbon of the app and of the FreeCAD add-on;
  `explode_assembly` with `layout="board"` lays every part flat side by side, and `openfillet explode` does the
  same from the command line.
- **Export and import projects** as one `.ofproj` file: the model, its files, every conversation and, if you
  want it, the version history. In the app, in the FreeCAD add-on's panel, and with
  `openfillet project list | export | import` on the command line. An import is always a new project.
- Rename a project in the project list with a double-click or F2.

## 3D printing

- New tools `plan_print` and `print_guidelines`: the print orientation for a goal (balanced, fast, strong or
  fine), the slicer settings, and design changes with what each saves. FDM and resin.
- `slice_for_print` takes `walls` and `brim`.

## Local models

With a 32k context window the fixed prompt is about 1,500 tokens shorter, although there are 15 more tools: 14.8k
of the 16.4k tokens allowed, where 0.5.0 took 16.3k. That leaves more room for the conversation. With such a window
some specialised tools (materials and mass, `loft`, `sweep`, `suppress_feature`, `set_tip`) now load on request.

## Fixes

- **Redo did nothing after Undo** in the app, in a project with an assembly, a PartDesign body or a part turned to
  an odd angle.
- **FreeCAD 26:** a parameter change in a project you came back to left the model as it was, while
  `set_parameters`, `run_variants` and `goal_seek` reported the new value.
- **FreeCAD 1.0:** a drawing could stay one change behind the model; redoing the removal of linked objects left
  the document broken; **Undo turn** left an exploded drawing in place.
- `set_parameters` failed on a spreadsheet made by hand.
- *Fetch models* in Settings lists every model the endpoint offers.
- `generate_toolpaths` cuts as many holding tabs as asked for. It now places them itself, so they are not where
  FreeCAD put them before.
- `explode_assembly` run again keeps the moves and the spacing the exploded view was made with.

## Upgrade

Run the installer again, or:

```bash
pipx upgrade openfillet
```

With uv: `uv tool upgrade openfillet`. If you installed the FreeCAD add-on, update it in the Addon Manager.

The [changelog](https://github.com/Amir-Parsian/openfillet/blob/v0.6.0/CHANGELOG.md) has every change. New to
OpenFillet? Start with the [README](https://github.com/Amir-Parsian/openfillet#install-and-start).
