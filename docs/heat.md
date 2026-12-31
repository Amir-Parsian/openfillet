# Heat transfer (FEA)

`analyze_heat` answers "how hot does this part get, and where?". It finds the **temperatures of one
solid** with the finite element method: you say what heats it and what cools it, and it reports the
highest, lowest and mean temperature with their place, how much heat goes through every condition, the
thermal resistance of a heat sink, and a colour plot of the temperature.

It solves two kinds of question:

- **Steady state** (the default): the temperatures the part settles at when everything stays on.
- **Transient** (`analysis: "transient"`): the temperatures over time from a starting temperature: how
  fast a part warms up or cools down, and when it reaches a temperature.

Like the [stress analysis](fem.md) it meshes the part with **Gmsh** and solves with **CalculiX**
(`ccx`), run directly, without FEM objects in the document. The result of a steady analysis can be
handed to `analyze_stress` for the **thermal stress** of the same temperatures
([Thermal stress](#thermal-stress)).

It is a design check, not a certification. Read [Limits](#limits) before you rely on a number.

## Using it

In chat, ask in your own words:

- *"The bottom face takes 15 W from a chip and the rest cools in 25 °C air. How hot does it get?"*
- *"Is this heat sink enough to keep the LED under 85 °C? Add fins until it is."*
- *"The inside of the pipe is at 80 °C, the outside in 20 °C air. How much heat does it lose?"*
- *"The PLA bracket sits on a motor at 70 °C. Does the far end stay below 55 °C?"*
- *"The steel block comes out of the oven at 200 °C. How long until I can touch it (50 °C)?"*
- *"How hot is the housing after the heater has run for ten minutes at 40 W?"*
- *"What stress does that temperature difference put on the flange?"*

The copilot looks up the faces with `get_topology`, assigns or asks for a material, runs the analysis,
looks at the plot, and reports the numbers with the assumptions it made. To cool a part it changes the
geometry (more area where the air moves, a shorter and thicker path from the source, a material that
conducts better) and runs the analysis again.

Ctrl+K "heat", "temperature" or "heat sink" writes a starter request.

## Inputs

| Parameter | Meaning |
|---|---|
| `object` | The solid to analyse (name or label). |
| `heat` | Heat entering through faces: `{"faces": ["Face5"], "power": 15}` (W in total, shared evenly over the faces) or `{"faces": ["Face5"], "flux": 800}` (W/m²). Negative takes heat out. |
| `temperatures` | Faces held at a temperature: `{"faces": ["Face1"], "temperature": 60}` (°C). The face takes or gives whatever heat that needs: a cooled plate, the wall of a boiling liquid, a face on a large mass. |
| `convection` | Faces that exchange heat with air or a liquid: `{"faces": ["others"], "coefficient": 10, "ambient": 25}`: the coefficient in W/(m²·K) and the fluid's temperature in °C. See [The convection coefficient](#the-convection-coefficient). |
| `radiation` | Faces that radiate to the surroundings: `{"faces": ["others"], "emissivity": 0.9, "ambient": 25}`. |
| `internal_heat` | Power in W generated evenly inside the part (a resistor, a coil, a conductor carrying current). |
| `insulated_faces` | Faces to keep out of `["others"]`. |
| `analysis` | `steady` (default) or `transient`. |
| `duration` | Transient: how many seconds to follow. |
| `initial_temperature` | Transient: the part's temperature at the start, °C. Default: the ambient of the convection and radiation when they share one, else 20 °C (the result says which). |
| `target_temperature` | Transient: report when the part reaches this temperature. |
| `max_temperature` | A temperature the part must stay below, °C: the result says by how much it does or does not. |
| `report_faces` | Faces to report the temperature of (mean, highest, lowest; in a transient their mean over time): where a sensor, a seal or a hand sits. |
| `material` | A material for this analysis instead of the assigned one. |
| `conductivity_w_m_k`, `specific_heat_j_kg_k`, `density_kg_m3` | Thermal conductivity in W/(m·K), and for a transient the specific heat in J/(kg·K) and the density in kg/m³, for materials without them or to override them. |
| `mesh` | `coarse`, `medium` or `fine`. Default `medium`, and `coarse` for a transient (see [Accuracy](#accuracy)). |
| `refine_faces`, `refine_factor` | Faces to mesh finer (a small heat source) and by how much (default 3). |
| `plot` | `temperature` (default), `heat_flux` (steady: where the heat squeezes through) or `none`. |
| `view` | Camera direction of the plot: `iso`, `front`, `back`, `top`, `bottom`, `left`, `right`. |

**Faces with no condition are insulated**: no heat passes through them. That is the right choice for a
symmetry plane, and a fair one for a face pressed against something that conducts badly.

**`["others"]`** in a `heat`, `convection` or `radiation` item stands for every face that is not held
at a temperature, not in `insulated_faces` and not named in another item of the same list. For
convection and radiation it also leaves out the faces a heat load enters through (the footprint of a
chip does not see the air); name such a face yourself if it does. One item per list can use it.

A face cannot be both held at a temperature and have another condition, and a face cannot appear twice
in one list. Convection and radiation on the same face are fine, and usual in still air.

**What is needed.** A steady state needs somewhere for the heat to go: a held temperature, convection
or radiation. Without one the part would heat up for ever, and the tool says so (a transient shows how
fast). Something must also drive a temperature difference: a heat load, or two different temperatures.

**Material.** The thermal conductivity, and for a transient the specific heat and density, come from
the material assigned with `set_material` (see [Materials](materials.md)): OpenFillet's material
library, or FreeCAD's on FreeCAD 1.0+. A few materials have no conductivity there (MDF, most woods,
carbon fibre laminate, TPU) or no specific heat (the rubbers, glass-epoxy laminate): the tool asks for
the value. For plastics the values are typical ones of the solid material, and the result says so: a
printed part with infill conducts less. Wood and laminates conduct differently along and across the
grain or the layers; the analysis uses the library's one value in every direction (for wood, the
conductivity across the grain) and says so.

### The convection coefficient

The coefficient says how well the fluid carries heat away from a surface, and it decides most results.
It is not a property of the part: it depends on the fluid, how fast it moves and the shape and size
of the surface. `analyze_heat` does not simulate the air flow, so the coefficient is an estimate you
(or the copilot) put in. Typical values:

| Situation | W/(m²·K) |
|---|---:|
| Still air (natural convection) | 5 – 10 |
| Air moved by a fan | 25 – 100 |
| Still water or oil | 100 – 1000 |
| Flowing water | 500 – 10 000 |
| Boiling or condensing water | 2500 – 100 000 |

In still air, **radiation carries about as much heat as convection**: add a `radiation` item with the
surface's emissivity, or the result is too hot. Emissivity is about 0.9 for paint, anodised aluminium
and plastics, 0.3 – 0.8 for oxidised or rough metal, and 0.05 – 0.1 for bare polished metal.

Because the coefficient is uncertain, run the analysis with a low and a high value when the answer is
close to a limit. The copilot states the value it assumed.

## The result

| Key | Meaning |
|---|---|
| `summary` | One sentence with the main numbers. |
| `temperature` | `max_c`, `min_c` and `mean_c` (the mean over the volume), with `max_at` and `min_at`: the place (`location_mm`) and its faces, or for a point inside the part the nearest faces and its depth. In a transient: at the end. |
| `heat_flow` | One row per condition: its description, `heat_w` (W; positive into the part) and the `mean_c`, `max_c` and `min_c` of its faces. |
| `balance` | Steady: `heat_in_w`, `heat_out_w` and `ok`. They are equal in a steady state; the result is refused when they differ by more than 1 %. |
| `thermal_resistance` | Steady, when heat is only put in and everything it can leave to is at one temperature: `k_per_w` = (hottest point − that temperature) / power, with `rise_k`, `power_w` and `to_c`. The number to compare heat sinks by. |
| `heat_flux` | Steady: `max_w_m2`, the largest heat flux, and where it is: the bottleneck of the heat's path. |
| `faces` | With `report_faces`: their `mean_c`, `max_c` and `min_c`. |
| `limit` | With `max_temperature`: `highest_c`, `margin_k`, `ok` and a verdict. In a transient the highest temperature at any reported time counts. |
| `history` | Transient: a row at the start and at 20 evenly spaced times: `time_s`, `max_c`, `min_c`, `mean_c` (and `faces_mean_c` with `report_faces`). |
| `reaches` | Transient, with `target_temperature`: when the hottest point, the mean and the coldest point reach it (`hottest_point_s`, `mean_s`, `coldest_point_s`, and `faces_mean_s`), or null when they do not within the duration. Cooling below a temperature everywhere: read `hottest_point_s`. Warming above it everywhere: `coldest_point_s`. |
| `heat_stored_j` | Transient: the heat the part has taken up since the start (negative: given off). |
| `material`, `conditions`, `insulated_faces`, `mesh`, `time_s`, `notes` | What was solved, on which mesh, how long it took, and what to keep in mind. |

The summary is stored on the part (a hidden `CopilotHeat` property, saved in the file).
`stress_results` returns it later, under `heat` when the part also has a stress analysis, and marks it
`stale` when the part has changed since.

## Thermal stress

Uneven temperatures make a part push against itself and against its supports. After a **steady**
`analyze_heat`, run `analyze_stress` with `heat_analysis: true` and the supports (and any loads): it
solves the same heat conditions again on its own mesh, together with the stress, and reports the stress,
displacement and safety factor as usual, with the temperatures it found.

- The part is stress-free at 20 °C everywhere.
- It needs the material's thermal expansion (or `expansion_um_m_k`).
- It is refused when the part has changed since the heat analysis (the face numbers may no longer be
  the same) or when the last heat analysis was a transient one.
- It does not go with `temperature_change`, `temperatures`, `large_deflection`, modal or buckling
  analyses.

For faces simply held at temperatures, `analyze_stress` with `temperatures` does the same in one call.

## In the 3D view

In the web app the part analysed last is coloured by its temperature (or heat flux), from the coldest
point to the hottest, with the legend, the marker at the hottest point and the **✕** to turn the
colours off, as for a stress analysis (see [fem.md](fem.md#in-the-3d-view)).

## How it works

1. The solid is exported as BREP and meshed by Gmsh in 10-node tetrahedra, with one group of surface
   triangles per FreeCAD face, exactly as for `analyze_stress`.
2. The conditions become a CalculiX heat transfer step. Heat loads, convection and radiation are loads
   on element faces (`*DFLUX`, `*FILM`, `*RADIATE`), which CalculiX integrates over the curved faces.
   OpenFillet integrates the faces' area the same way (three Gauss points on each 6-node triangle), so
   a power given in W is applied exactly, also on cylinders and spheres. Held temperatures are fixed
   at the faces' nodes; internal heat is spread over the nodes of every element.
3. A transient is solved implicitly (backward Euler). CalculiX chooses the time increments: they start
   at 1/2000 of the duration, grow by at most 10 % a step and stay below 1/40 of it, about 75 steps in
   all, so the fast change right after the start is followed closely.
4. The temperatures are read from CalculiX's result file. The heat through convection, radiation and
   heat loads is integrated from them; the heat through held faces is CalculiX's reaction.
5. CalculiX's iterative equation solver is used first: it is several times faster than the direct one
   on large meshes and gives the same temperatures. If it fails, or a steady result's heat in and out
   differ by more than 1 %, the direct solver solves it again.

Gmsh and CalculiX are found as for the stress analysis (see
[Installing Gmsh and CalculiX](fem.md#installing-gmsh-and-calculix)).

## Accuracy

Temperatures are smooth, so they converge on much coarser meshes than stresses do. Measured against
textbook solutions (they are the project's tests):

| Case | Mesh | Result | Theory | Difference |
|---|---|---:|---:|---:|
| Bar, one end at 100 °C, the other convecting: end temperature | medium | 46.67 °C | 46.67 °C | < 0.01 K |
| Bar with 2 W in and a convecting end: thermal resistance | medium | 30.0 K/W | 30 K/W | < 0.1 % |
| Bar with heat generated inside, ends held: peak temperature | coarse | 32.50 °C | 32.5 °C | < 0.05 K |
| Pipe wall, 80 °C inside and 20 °C outside: heat through it | coarse | 264.4 W | 264.3 W | 0.03 % |
| Pipe between water and air (three resistances in series) | medium | 3.301 W | 3.301 W | < 0.1 % |
| Fin with a held root in moving air: heat taken, tip temperature | coarse | 6.067 W, 72.40 °C | 6.067 W, 72.40 °C | < 0.1 % |
| Aluminium ball cooling in air: temperature over 800 s | coarse | | exponential | within 0.9 K of 130 K |
| Same: time to cool to 60 °C | coarse | 485 s | 475 s | 2 % |
| Steel rod, one end suddenly at 100 °C: heat taken up in 20 s | coarse | | error function | within 2 % |

- **Steady results** are limited by the inputs (above all the convection coefficient), not by the mesh.
  A finer mesh matters where a small heat source sits on a large face: use `refine_faces` there.
- **Transient results** lag a little, because of the time stepping: temperatures are within about 1 %
  of the total change, and the time to reach a temperature is about 2 to 4 % late, on any mesh. That is
  why a transient uses the coarse mesh unless you ask for another: it is several times faster and no
  less accurate.
- A transient on a coarse mesh takes seconds to half a minute, on a medium mesh a few minutes for
  large parts.

## Limits

- **One solid, one material**, with the same properties in every direction and at every temperature.
  Wood, printed parts with infill and laminates conduct differently along and across; conductivity and
  specific heat that change with temperature (they do, by some per cent per 100 K) are not modelled, nor
  are melting and other phase changes.
- **No air or liquid flow.** Convection is the coefficient you give, the same over each group of faces.
  Real coefficients vary over a surface, and air between close fins is warmer than the ambient: closely
  spaced fins cool less than this analysis says. Use a lower coefficient for them. The
  [flow analysis](cfd.md) gives the speed of the fluid along a part, which helps to choose a coefficient,
  but it computes no heat transfer itself.
- **Radiation goes to the surroundings only.** Every face is taken to see only surroundings at the
  ambient temperature. Faces that face each other (between fins, inside a cavity) exchange little net
  heat, so radiation from them is overestimated; sunlight and other sources are a `heat` flux.
- **No contact resistance.** The heat source and the part are taken as perfectly joined. A real joint
  (a chip on a heat sink, a bolted flange) adds a temperature step that depends on pressure, flatness
  and thermal paste: add it by hand from the supplier's K/W value.
- **Assemblies** are not analysed as such: fuse the parts into one solid of one material, or analyse
  them one at a time with held temperatures at the joints.
- **A heat load is spread evenly** over its faces, and internal heat evenly over the volume.
- **Transient conditions are constant** from the start: no power that switches, ramps or cycles, and no
  thermostat. The 20 times in the history are evenly spaced.
- **Thermal stress** comes from a steady result only, in an elastic analysis (see
  [the stress analysis's limits](fem.md#limits)).
- **Material values are typical.** The library's conductivities and specific heats are the published
  values nearest room temperature; plastics vary with the grade.
- **The 3D view's colours** show the last analysis of the project while it is open in the web app; the
  CLI, MCP server and FreeCAD add-on get the plot image only.
- **A check, not a certification.** Use it to compare designs and find hot spots early. Where
  overheating can hurt someone or start a fire, measure.

## Where the code is

- `openfillet/tools/heat_tools.py`: the `analyze_heat` tool (FreeCAD side: solid, faces, material,
  running the programs, storing the result).
- `openfillet/tools/heat.py`: the conditions, the integration over curved faces, the CalculiX input,
  the heat accounting and the summaries, in plain Python.
- `openfillet/tools/fem.py` and `fem_tools.py`: the mesh, the programs, the plot and the stored
  results, shared with the stress analysis; `heat_analysis` of `analyze_stress` is there.
- `openfillet/tools/material_library.py`: thermal conductivity and specific heat of the materials.
- Tests: `tests/test_heat.py` (no FreeCAD; the end-to-end tests run when Gmsh and CalculiX are on
  `PATH`) and `tests/freecad/test_heat_freecad.py` (real parts against the solutions above).
