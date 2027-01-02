# Simulation: which analysis answers which question

OpenFillet has several analyses. Each has a tool, a guide with its inputs, what it was checked
against and its limits, and loads on request, so asking in your own words is enough. This page says
which one fits a question and how they work together.

| The question | Tool | Guide |
|---|---|---|
| Will this part hold? How much does it bend? What is the safety factor? | `analyze_stress` | [Stress analysis](fem.md) |
| It is overloaded: how far does it yield, and what stays bent? | `analyze_stress` with `plasticity` | [Beyond yield](fem.md#beyond-yield-plasticity) |
| At which frequencies does it resonate? Does it buckle? | `analyze_stress` with `analysis: "modal"` or `"buckling"` | [Natural frequencies](fem.md#natural-frequencies-modal-analysis), [Buckling](fem.md#buckling) |
| Does it survive a load that repeats a million times? | `analyze_stress` with `fatigue`, or `fatigue_check` | [Fatigue](fem.md#fatigue), [hand calculations](engineering.md) |
| Do these parts hold together, glued, welded or pressed on each other? | `analyze_assembly_stress` | [Several parts](fem-assembly.md) |
| Do the bolts hold? Does the joint open or slip under the load? | `analyze_assembly_stress` with `bolts` | [Tightened bolts](fem-assembly.md#tightened-bolts) |
| Does this press fit hold the torque? What does its pressure do to the hub? | `analyze_assembly_stress` with `press_fits` | [Press fits](fem-assembly.md#press-fits) |
| Where do several bonded parts resonate, buckle or swing when shaken? A bimetal strip heated, a rotor spun? | `analyze_assembly_stress` with `analysis`, `temperature_change` or `rotation` | [Frequencies, buckling and vibration](fem-assembly.md#frequencies-buckling-and-vibration), [Temperature and spinning](fem-assembly.md#temperature-and-spinning) |
| What happens when it is shaken, hit or dropped? | `analyze_vibration` | [Vibration, shock and drop](vibration.md) |
| How hot does it get, where, and how fast? Is the heat sink enough? | `analyze_heat` | [Heat transfer](heat.md) |
| How does the mechanism move? Which forces, which motor torque? | `simulate_dynamics` | [Dynamic simulation](dynamics.md) |
| Do the parts collide anywhere over a joint's range? (no time, no forces) | `motion_study` | [Assemblies](assemblies.md#motion-studies) |
| How heavy is it in the hand, how far does the lid swing? (for feel, in the app's 3D view) | **Hands-on** in the 3D view | [Hands-on mode](hands-on.md) |
| Where can I remove material and keep the part stiff? | `optimize_topology` | [Topology optimisation](topology.md) |
| How much drag or wind load? How much pressure does the flow lose, and how does it divide? | `analyze_flow` | [Flow analysis](cfd.md) |
| A fit, a bearing, a shaft, a key, a beam, a belt by formula | the hand calculations | [Engineering calculations](engineering.md) |

## How they work together

- **From motion to stress.** Parts in a dynamic simulation are rigid. `simulate_dynamics` with
  `loads_on` returns the forces on one part at its worst moment, as arguments for `analyze_stress`. A
  part that moves is analysed free, with its own inertia balancing the loads (`inertia_relief`). See
  [Loads for a stress analysis](dynamics.md#loads-for-a-stress-analysis) and
  [Moving parts](fem.md#moving-parts-inertia-relief).
- **From heat to stress.** `analyze_heat` finds the temperatures of a part that is heated or cooled;
  `analyze_stress` with `heat_analysis` gives the stress of the uneven expansion at those temperatures.
  See [Heat transfer](heat.md) and the inputs of [stress analysis](fem.md#inputs).
- **From a stress analysis to fatigue.** `analyze_stress` checks a repeating load on every point of
  the part (`fatigue`); `fatigue_check` does the same by hand from a known stress.
- **From resonance to amplitude.** A modal analysis says where the natural frequencies are;
  `analyze_vibration` adds damping and the size of the excitation and gives the stress at them.
- **From a layout to a part.** `optimize_topology` gives a mesh that shows where the material
  carries load. Remodel it as a real part, then check that part with `analyze_stress`.
- **From a flow to a load.** `analyze_flow` gives the force of the wind or the stream on a part; put it
  on the part as a load in `analyze_stress`.
- **After a change.** Every run is kept as a study in the model file. In the app, **Simulations**
  lists them, marks those whose part has changed since, and runs them again with the same setup, old
  and new numbers side by side. A dynamics run plays in the 3D view. See
  [Simulation in the app](simulation-app.md).

## What they need

The finite element analyses (stress, several parts, vibration, heat, topology) mesh with **Gmsh** and
solve with **CalculiX**, the programs FreeCAD's own FEM workbench uses; see
[Installing Gmsh and CalculiX](fem.md#installing-gmsh-and-calculix). The flow analysis meshes and
solves with **OpenFOAM**; see [Installing OpenFOAM](cfd.md#installing-openfoam). The dynamic simulation
and the hand calculations need nothing besides FreeCAD.

Parts need a material ([Materials](materials.md)): its stiffness and strength for stress, its density
for anything that moves or vibrates, its conductivity and specific heat for heat. The flow analysis
takes a fluid instead.

## What to expect

These are design checks, not certifications. Each analysis idealises something: supports are
perfectly stiff, joints are ideal, materials are uniform, and a convection coefficient is a number
you give. Each guide has a section on accuracy, with the cases it was checked against, and a list of
limits. Read the limits before a number decides something, and check a part that matters by a second
method or a test.
