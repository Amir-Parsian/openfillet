# Flow analysis (CFD)

`analyze_flow` answers two kinds of question about a fluid and a part:

- **Flow around a part.** The part stands in a stream of air or water, as in a wind tunnel: how much
  **drag** and **lift** does it have, what force and moment does the wind put on it, what power does it
  take to push it through the fluid?
- **Flow through a part.** A pipe, manifold, nozzle, valve body or duct with inlets and outlets: what is
  the **pressure drop**, how does the flow **divide** between the outlets, where does it speed up?

It solves the steady, incompressible flow with **OpenFOAM**, the standard open-source flow solver. OpenFOAM
is a separate free program that you install once ([Installing OpenFOAM](#installing-openfoam)); OpenFillet
writes the case, runs OpenFOAM's mesher and solver directly, reads the result and reports the numbers with a
picture of the flow. Nothing is added to the document except the stored result.

It is a design check: good for comparing one shape with another and for a first number. Read
[Accuracy](#accuracy) and [Limits](#limits) before you rely on a value.

## Using it

In chat, ask in your own words:

- *"How much drag does the housing have in air at 60 km/h? The wind comes from the front (-X)."*
- *"Put the car body on a moving road with 40 mm clearance and give me drag and lift at 30 m/s."*
- *"What is the wind load on the sign at 25 m/s, and the moment about its foot?"*
- *"12 L/min of water goes into the manifold at the big port. What is the pressure drop, and how much
  comes out of each of the three small ports?"*
- *"Compare the pressure loss of the elbow with a 10 mm and a 25 mm bend radius."*
- *"Show the pressure on the nozzle's walls."*

The copilot loads the tools (`load_tools` group `flow`), looks up faces with `get_topology`, runs the
analysis, looks at the picture and reports the numbers with the result's warnings. It uses a coarse mesh
for a first look and a medium or fine one to confirm.

Ctrl+K "flow", "cfd", "drag" or "pressure drop" writes a starter request.

### The fluid's volume

A flow *around* a part takes the part itself: a solid, or a closed mesh such as an imported STL.

A flow *through* a part is solved in the space the fluid fills, so the object you analyse is **the fluid's
volume as one solid**, not the part around it: the bore of the pipe rather than its wall. If you have the
housing, make its inside a solid first, for example by cutting the housing from a block that closes its
ports and keeping the piece inside, or by modelling the bore directly (ask the copilot: *"make the fluid
volume of this manifold"*). The faces where the fluid enters and leaves are that solid's own faces; every
other face is a wall.

## Inputs

| Parameter | What it is |
|-----------|------------|
| `object` | The part in the stream (a solid or a closed mesh), or the fluid's volume (one solid). |
| `flow` | `around` or `through`. Left out, it is `through` when inlets are given and `around` otherwise. |
| `fluid` | Name of the fluid, `air` by default: `air`, `water`, `seawater`, `nitrogen`, `oxygen`, `carbon dioxide`, `helium`, `hydrogen`, `argon`, `methane`, `ethanol`, `glycerol`, `hydraulic oil` (ISO VG 46; also `iso vg 32` and `iso vg 68`). |
| `temperature` | Fluid temperature in °C (default 20). Sets the density and viscosity of air, water and the gases. The oils and other liquids are in the table at one temperature only (40 °C for hydraulic oil); for another, give `viscosity`. |
| `density`, `viscosity` | Density in kg/m³ and dynamic viscosity in Pa·s (water is 0.001), instead of the table's. With both, any fluid name will do. |
| `turbulence` | `auto` (default) solves laminar flow below a Reynolds number of 2300 in a passage (1000 around a part) and turbulent flow (k-omega SST with wall functions) above; `laminar` or `k-omega-sst` chooses. |
| `mesh` | `coarse` (a first look, about a minute), `medium` (default, several minutes) or `fine` (closer values; can take an hour). |
| `plot` | The picture: `speed` (default) or `pressure` on a cut through the flow, `surface_pressure` on the walls, or `none`. |
| `section_point`, `section_normal` | Where the cut is: a point in mm and the plane's normal. By default a side view through the part's centre, or the plane through the main inlet and the largest outlet. |
| `view` | Camera of a `surface_pressure` plot: `iso`, `front`, `back`, `top`, `bottom`, `left`, `right`. |
| `keep_case` | A new folder to keep the OpenFOAM case in (mesh, settings, the last fields, logs), to look at in ParaView or to run further. It can be hundreds of MB. An existing folder is never replaced. |

### Flow around a part

| Parameter | What it is |
|-----------|------------|
| `speed` | The stream's speed in m/s (1 km/h = 0.278 m/s). |
| `direction` | The way the fluid moves, in document axes (default `[1, 0, 0]`). A car that drives along +X meets air moving along `[-1, 0, 0]`. Drag is the force along it. |
| `up` | The lift direction (default +Z, or +Y for a stream along Z). The ground is across it. |
| `ground` | `none` (default): free stream on all sides. `moving`: a road passing under a vehicle at the stream's speed. `fixed`: a floor at rest, as under a building or in a simple wind tunnel. |
| `ground_clearance` | With a ground: the gap under the part's lowest point in mm. 0 (default) stands the part on the ground. |
| `reference_area` | The area in mm² the coefficients are based on. By default the frontal area (the part's shadow along the stream, which the tool measures). Wings use their planform area. |
| `moment_about` | The point in mm the moment is taken about (default: the centre of the part's bounding box): a hinge, an axle, a mast's foot. |

### Flow through a part

| Parameter | What it is |
|-----------|------------|
| `inlets` | Where the fluid enters: `[{"faces": ["Face3"], "velocity": 2}]` (mean speed in m/s) or `"flow_rate": 12` (L/min; 1 m³/h = 16.67 L/min). Several inlets are allowed. |
| `outlets` | Where it leaves: `[{"faces": ["Face5"]}]`, each at a gauge `pressure` in Pa (default 0: open to the surroundings; 1 bar = 100 000 Pa). With several outlets the flow divides as their pressures and the passages let it. |

Inlets take a flow, outlets a pressure. When you know the pressure difference instead of the flow, run at
an estimated flow rate and scale: in turbulent flow the pressure drop grows with about the square of the
flow rate (the `loss_coefficient` stays nearly the same), in laminar flow in proportion to it.

## The result

Flow around a part:

| Field | Meaning |
|-------|---------|
| `drag_n`, `lift_n`, `side_force_n` | Force along the stream, along `up`, and across both, in N. |
| `force_n`, `moment_nm`, `moment_about_mm` | The same force as a vector in document axes, and its moment about the point. |
| `drag_coefficient`, `lift_coefficient` | Force / (½ ρ v² × area), on `frontal_area_mm2` or the `reference_area_mm2` you gave. |
| `pressure_share_of_drag` | The part of the drag that comes from pressure; the rest is friction. Near 1 for bluff shapes. |
| `drag_power_w` | Drag × speed: the power it takes to move the part through the fluid. |
| `dynamic_pressure_pa`, `surface_pressure_pa`, `max_speed_m_s` | ½ ρ v², the lowest and highest pressure on the part, the highest speed in the flow. |
| `reynolds`, `reynolds_length_mm`, `flow_model` | The Reynolds number on the part's largest dimension, and whether the flow was solved laminar or turbulent. |

Flow through a part:

| Field | Meaning |
|-------|---------|
| `inlets`, `outlets` | For each opening: its faces, `area_mm2`, `flow_l_min`, `mean_speed_m_s`, the mean static `pressure_pa` and `total_pressure_pa` (static + ½ ρ v²); outlets also their `share_of_flow`. |
| `pressure_drop_pa` | Static pressure at the inlets minus at the outlets (means weighted by flow). |
| `total_pressure_loss_pa`, `loss_coefficient`, `power_lost_w` | The loss of total pressure (what a pump or fan has to make up), the same over the main inlet's dynamic pressure, and loss × flow rate. |
| `force_on_walls_n` | The force of the fluid on the walls, in document axes. |
| `flow_imbalance_percent` | Inflow minus outflow; it should be near 0. |

Both:

| Field | Meaning |
|-------|---------|
| `settled`, `iterations`, `variation_percent` | Whether the drag (or the inlet pressure) stopped changing. A flow that does not settle is usually unsteady in reality (a bluff body sheds vortices); the numbers are then averages over the last part of the run and `variation_percent` says how much they varied. |
| `mesh` | Cells, the cell size at the walls, the mesh check's worst angles, and y+ (the wall cells' size in the turbulence model's units; the wall functions used here work from about 1 to 300). |
| `warnings` | What to know before using the numbers: a flow that did not settle, a speed where compressibility starts to matter, fluid flowing back in through an outlet, a shape whose drag the model cannot place, a coarsened mesh. |
| `accuracy` | A reminder of what the method can and cannot do. |
| `plot` | What the attached picture shows. |

The summary is stored on the object and saved with the document; `flow_results` returns it later, with
`stale: true` when the part has changed since. Each run is also kept as a study with its setup, so that it can be
run again after the model changed, old and new numbers side by side
([the saved studies](simulation-app.md#simulations-the-saved-studies)).

### The picture

`plot: speed` (default) and `plot: pressure` show a cut through the flow: every cell the plane crosses is
filled with the colour of its speed (m/s) or gauge pressure (Pa), small arrows show the direction of the
flow, and the part is left white. Around a part the picture shows the part and its wake, the stream running
left to right. `plot: surface_pressure` shows the walls coloured by the pressure on them, with a marker at
the highest value.

In the web app the pressure on the walls also colours the part in the 3D view, like a stress result.

## How it works

1. The part is triangulated and written as an STL surface in metres. For a flow around a part it is turned
   so that the stream runs along x; the frontal area is measured from its shadow.
2. `blockMesh` makes a box of cubic cells: for a flow around a part a tunnel reaching 5 part sizes upstream
   and to the sides and 12 downstream, for a flow through a part a box around the fluid's volume.
3. `snappyHexMesh` refines the cells towards the surface, removes those outside the fluid and snaps the rest
   onto the surface and its sharp edges. Around a part, `mesh` sets how many cells span it at the surface
   (32, 64 or 128); in a passage, how many span its hydraulic diameter (10, 16 or 24). Small openings are
   refined until they have 8 cells across. No wall layers are added.
4. `simpleFoam` solves the steady incompressible flow, laminar or with the k-omega SST turbulence model and
   wall functions, in batches of 50 iterations. After each batch the force on the part (or the pressure at
   the inlets and the split between outlets) is worked out; the run ends when the last three values agree
   within 1 %, at the iteration limit (400, 600 or 800), or when the time for the mesh setting runs out.
5. The forces, pressures and flows are computed by OpenFillet from the mesh and the fields OpenFOAM wrote
   (pressure times area plus wall shear, as OpenFOAM's own `forces` function does), so the result does not
   depend on which OpenFOAM release wrote it.

The solver runs on one processor core. A coarse analysis has some 15 000 to 70 000 cells and takes from ten
seconds to two minutes; a medium one has several times as many cells and takes from half a minute to half an
hour.

### Installing OpenFOAM

OpenFOAM comes in two families. OpenFillet drives the **openfoam.com** releases (named by year and month:
`v1912`, `v2312`, `v2412`, ...), `v1912` or newer. The OpenFOAM Foundation's releases (openfoam.org, numbered 9, 10, 11, ...)
use other file formats and are not supported; the error says so when one is found.

| System | Install |
|--------|---------|
| Debian and Ubuntu releases that have the package (Ubuntu 24.04 does, 26.04 does not) | `sudo apt install openfoam` |
| Other Linux, WSL | The packages on [openfoam.com](https://www.openfoam.com/download) (`openfoam2412` and the like) |
| Linux on x86-64, with conda | `conda create -n openfoam -c conda-forge openfoam`, then set `OPENFILLET_OPENFOAM` to that environment's folder (`conda env list` shows it) |
| macOS | `brew install gerlero/openfoam/openfoam` |
| Windows | The installer on [openfoam.com](https://www.openfoam.com/download) (its own MSYS shell is used to run it) |

OpenFillet looks for the solver on the PATH, for a launcher such as `openfoam2412`, and in the usual
installation folders, newest release first. If yours is somewhere else, set the environment variable
`OPENFILLET_OPENFOAM` to its folder (the one that contains `etc/bashrc`) before starting FreeCAD or the app.

**conda-forge's `openfoam` package** (release 2412, for Linux on x86-64) can be used, but only with the solver
settings OpenFillet writes. With ordinary settings its `simpleFoam` computes wrongly: in a plain duct it puts
about a quarter too much viscous drag on the flow and returns a lopsided solution, and a pipe's pressure drop
comes out 17 to 24 % too high. The fault is in that build's code for transposing a temporary field in place,
which the viscous term of the momentum equation does to the velocity gradient. OpenFillet's settings make the
solver keep that gradient (`cache { grad(U); }` in `system/fvSolution`), so that nothing temporary is
transposed. The build then makes the meshes and gives the numbers of openfoam.com's own v2412, digit for digit,
in every case compared (laminar and turbulent, around a part and through one), and it passes the check below.
If you run a case by hand with this build, a kept one (`keep_case`) or your own, leave that entry in. The
package also installs into the environment FreeCAD runs from (`conda install -c conda-forge openfoam`), where
OpenFillet finds it by itself, but conda may then pick an older FreeCAD to fit it.

On builds that are right without it the entry changes nothing: laminar flows and flows around a part come out
the same to the last digit, and a turbulent flow through a passage, whose first iteration differs, within
0.001 % in its pressures and flows. The solver takes about 15 % less time with it.

The analyses in this guide are tested on Linux with three builds: Ubuntu 24.04's package (v1912), openfoam.com's
v2412 package for Ubuntu 24.04 and conda-forge's 2412. On the same mesh they solve a settled flow to the same
numbers within 0.001 %. The mesher of v2412 cuts some parts a little differently from that of v1912, which
moved the results compared by up to 0.3 %. Other releases use the same files and must pass the same check
before they are used, but their results have not been compared with these. The macOS and Windows ways of
starting OpenFOAM follow those installations' documentation and have unit tests for the command lines, but
have not been run against a real installation; please report what you find.

### The solver is checked first

An OpenFOAM build can mesh and run like any other and still compute wrongly (the conda-forge package above
does, with ordinary settings), and nothing in its output says so. So the first analysis of a session gives
the installation's `simpleFoam` a flow whose answer is known exactly: a liquid moving slowly along a square
duct of box cells. Where that flow no longer changes along the duct, every cell must be in balance between the
pressure gradient and the viscous pull of its neighbours, and the flow must look the same from either pair of
walls. A correct build meets both to a fraction of a percent, whatever its release. A build that is off by
more than 5 % is refused with the reason, and no analysis is run with it. The check takes about a second. It
runs with the settings the analyses use, so a build that needs them to be right, as conda-forge's does,
passes, and one they do not help is refused.

## Accuracy

Checked cases, on the `coarse` mesh unless noted, with OpenFOAM v1912:

| Case | Result | Reference |
|------|--------|-----------|
| Water in a 20 mm pipe, 400 mm long, 0.05 m/s (laminar, Re 1000) | 2.81 Pa pressure drop; 2.92 Pa on the `medium` mesh | 2.91 Pa, Shah's correlation for developing laminar flow (-3 %, +0.3 %) |
| The same pipe at 1 m/s (turbulent, Re 20 000) | 289 Pa | 266 Pa for fully developed flow by Blasius' friction factor; the entrance adds to it (+9 %) |
| Sphere in air at Re 100 (laminar) | Cd 1.09, 47 % of it pressure | Cd 1.09 on the standard drag curve |
| Cube, face on, in air at 10 m/s (Re 66 000) | Cd 1.12, not settled (±5 %) | Cd 1.05 |
| Smooth sphere in air at 50 m/s (Re 66 000) | Cd 0.11 | Cd 0.47 |

What this shows:

- **Laminar flow** is solved well, around parts and through them.
- **Passages** in turbulent flow come out within about 10 % at these mesh sizes. Friction on the walls is
  approximate, because the mesh has no thin cells along the walls; losses from bends, steps and junctions,
  which usually dominate in real parts, are captured better than plain pipe friction.
- **Sharp-edged shapes** in a stream (boxes, plates, brackets, buildings, most machine parts) separate the
  flow at their edges, which the model handles: drag within some 10 to 20 %. Their wakes are unsteady, so
  the run often does not settle and reports an average.
- **Smooth rounded shapes** (spheres, cylinders, streamlined bodies) at high Reynolds numbers are the weak
  spot, as the last row shows. Their drag depends on where the flow leaves the surface. The turbulence model
  treats the layer of fluid at the wall as turbulent everywhere, which is right only at very high Reynolds
  numbers (above about 400 000 for a sphere); below that the real flow separates earlier and the drag is
  several times higher. The result carries a warning when most of the part's surface is smoothly curved and
  the Reynolds number is below that. Use such results to compare similar shapes, not as absolute values.

For a number that matters, run `mesh: "medium"` and `"fine"` and see how much it changes, and compare with a
measurement or a handbook value for a similar shape.

## Limits

- **Steady flow only.** Vortex shedding, sloshing, start-up and anything else that changes in time is
  reported as an average at best.
- **Incompressible.** Gases are treated at constant density, which holds to about Mach 0.3 (100 m/s in
  air). The result warns above that and the tool refuses above Mach 0.7. No shocks, no choked nozzles.
- **One fluid, one temperature.** No heat transfer, no buoyancy, no free surfaces (open tanks, waves, jets
  into air), no mixing of two fluids, no cavitation, no particles.
- **Nothing moves.** No fans, propellers or pumps turning, no valves opening. A rotating wheel is a
  standing wheel here.
- **Smooth walls, no wall layers.** Roughness is not modelled, and friction-dominated results (long pipes,
  slender streamlined bodies) are rougher than pressure-dominated ones.
- **Inlets take a flow, outlets a pressure.** Other combinations (a fan curve, a given pressure at the
  inlet) are not available; scale from a run at an estimated flow rate.
- **The fluid's volume must be modelled** for a flow through a part; it is not extracted from the housing
  automatically.
- **One processor core**, so large meshes are slow; `fine` can take an hour.
- **OpenFOAM must be installed**, an openfoam.com release (v1912 or newer) whose solver passes the check;
  only v1912 and v2412 have been run with these analyses.

## Where the code is

| File | What it does |
|------|--------------|
| `openfillet/cfd/fluids.py` | Density and viscosity of air, water, gases and common liquids |
| `openfillet/cfd/geometry.py` | The stream's frame, STL and sharp edges for the mesher, the frontal area |
| `openfillet/cfd/case.py` | The mesh plans (wind tunnel, passage) and every OpenFOAM dictionary |
| `openfillet/cfd/openfoam.py` | Finding an OpenFOAM installation and running its programs |
| `openfillet/cfd/selfcheck.py` | The check that an installation's solver computes a known flow correctly |
| `openfillet/cfd/results.py` | Reading the mesh and fields; forces on walls, flow at openings, cuts through the mesh |
| `openfillet/cfd/analysis.py` | The run: case folder, meshing, the solver in batches, the result's numbers |
| `openfillet/scene/flow_plot.py` | The pictures |
| `openfillet/tools/cfd_tools.py` | `analyze_flow` and `flow_results`: reading the part from FreeCAD |

Tests: `tests/test_cfd.py` (no FreeCAD or OpenFOAM needed; a stand-in plays the programs) and
`tests/freecad/test_cfd_freecad.py` (real parts; the analyses run when OpenFOAM is installed).
