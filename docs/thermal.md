# Heat transfer analysis

`analyze_heat` answers "how hot does this part get, where, and how fast?". It runs a **finite element heat
transfer analysis** of one solid: you say which faces are held at a temperature, which are cooled or
heated by air or a liquid, where heat goes in, and it reports the temperatures, the heat that flows
through each of those faces and whether heat in and heat out balance. A colour plot of the temperature
comes with the result.

- `analysis: "steady"` (the default) finds the **final temperatures**, when nothing changes any more.
- `analysis: "transient"` follows the part **over time** from a starting temperature: a time series, the
  time a given temperature is first reached, and whether the end is close to the steady state.

It uses the same programs as the [stress analysis](fem.md): **Gmsh** to mesh the part and **CalculiX**
(`ccx`) to solve, run directly, without analysis objects in the document. Installing them is described
[there](fem.md#installing-gmsh-and-calculix).

In the web app the temperatures also colour the part in the 3D view, like a stress result
([In the 3D view](fem.md#in-the-3d-view)).

It is a design check, not a certification. Read [Limits](#limits) before you rely on a number: the
convection coefficient you assume decides the result far more than the mesh does.

## Using it

In chat, ask in your own words:

- *"This heat sink gets 15 W on its base and sits in still air at 25 °C. How hot does it get?"*
- *"The bracket is bolted to an engine block at 110 °C; the rest is in moving air at 30 °C. What's the
  temperature at the sensor mount?"*
- *"How long until the PETG cover reaches 60 °C next to the 5 W heater?"*
- *"The part comes out of the oven at 200 °C. How long does it take to cool below 50 °C on the bench?"*
- *"Add fins until the LED carrier stays below 70 °C."*
- *"How much heat leaves through the mounting face?"*

The copilot looks up the faces with `get_topology`, assigns or asks for a material, picks coefficients
for the cooling you describe (and says which it assumed), runs the analysis, looks at the plot and
reports the numbers. To cool a part it adds surface (fins), a better conductor, a thicker path to the
cold side or more air flow, and runs again.

Ctrl+K "heat", "temperature" or "cooling" writes a starter request.

## Inputs

| Parameter | What it is |
|-----------|------------|
| `object` | The solid to analyse: a Part feature, a PartDesign Body, a fused part. One solid only; fuse touching parts first. |
| `analysis` | `steady` (default: the final temperatures) or `transient` (over time; needs `duration`). |
| `temperatures` | Faces held at a temperature: `[{"faces": ["Face1"], "temperature": 80}]`. A face bolted to something that stays at that temperature, a heater with a controller, a water-cooled plate. |
| `convection` | Faces in air or a liquid: `[{"faces": ["Face3", "Face4"], "coefficient": 8, "ambient": 25}]`. `coefficient` is the heat transfer coefficient in W/(m²·K) (see the table below), `ambient` the temperature of the air or liquid in °C (default 20). |
| `heat_flux` | Heat into faces: `[{"faces": ["Face5"], "power": 15}]` for 15 W in total, spread evenly, or `"flux": 4000` in W/m² (1 W/cm² = 10 000 W/m²). Negative takes heat out. |
| `radiation` | Faces radiating to their surroundings: `[{"faces": ["Face2"], "emissivity": 0.9, "ambient": 20}]`. Emissivity is 0 to 1: about 0.9 for paint, anodised aluminium, plastics and wood, 0.05–0.1 for bare polished metal. |
| `heat_source` | Heat generated evenly in the whole solid, in W: a resistor, a coil, a part heated by induction. |
| `insulated_faces` | Faces to leave out of `["others"]` (see below): a symmetry plane, a face against insulation. |
| `duration` | Transient: how long to follow the part, in seconds. |
| `initial_temperature` | Transient: the temperature of the whole part at the start, in °C (default 20). |
| `steps` | Transient: how many equally spaced times to report (default 20, at most 100). |
| `probes` | Points `[x, y, z]` in mm (global coordinates), in or on the part, to report the temperature at; over time in a transient analysis. At most 20. |
| `until_temperature` | Transient: report when this temperature is first reached: anywhere in the part, or at one probe with `until_probe` (1 for the first of `probes`). |
| `material` | Optional material for this analysis, instead of the one assigned with `set_material`. |
| `conductivity_w_m_k`, `specific_heat_j_kg_k`, `density_kg_m3` | Optional overrides, for materials without these values or custom ones. The last two matter in a transient analysis only. |
| `mesh` | `coarse` (seconds), `medium` (default) or `fine`. |
| `plot` | `temperature` (default) or `none`. |
| `view` | The plot's camera: `iso` (default), `front`, `back`, `top`, `bottom`, `left`, `right`. |

**Faces without a condition are insulated**: no heat passes through them. That is the right model for
a plane of symmetry and for a face against foam, and a mistake for a face in the air that was simply
forgotten. The result says how many faces are insulated and which. To put convection (or radiation) on
"everything else", give `"faces": ["others"]`: every face that has no temperature, no heat flux, no
entry of the same kind and is not in `insulated_faces`. Convection, radiation and a heat flux can share
a face (a painted face in the sun and in the air); a face held at a temperature takes nothing else.

**Convection coefficients.** The coefficient stands for everything the air or liquid does, and is the
least certain number of the analysis. Typical values:

| Cooling | W/(m²·K) |
|---------|----------|
| Still air (natural convection) | 5–10 |
| Still air, with the radiation of a painted or anodised surface near room temperature folded in | 10–15 |
| Forced air (a fan), slow to fast | 25–250 |
| Water, free to forced | 500–10 000 |
| Oil | 50–1500 |

Small parts and narrow fins cool better per area than large flat ones; fins closer than a few
millimetres choke natural convection. When the answer decides something, run it with the low and the
high end of the range.

**A steady state needs a way out.** With heat going in (`heat_flux`, `heat_source`) and nothing that
takes it away, the part warms without end and there is no steady state: the tool refuses and says what
to add (convection, radiation or a held temperature), or to run a transient analysis.

**Material.** `analyze_heat` takes the thermal conductivity, and for a transient analysis the specific
heat and density, from the material assigned with `set_material` (see [Materials](materials.md)): the
[material library](materials.md#the-material-library), or FreeCAD's material library on FreeCAD 1.0+
where the material's card carries them. A few materials have no conductivity or specific heat in the
library, because their sources give none (an empty cell in its tables: some woods and boards, laminates,
laser-sintered and printed-metal grades); the tool then asks for `conductivity_w_m_k` or
`specific_heat_j_kg_k`. The values are for the solid material at room temperature: a 3D-printed part with
infill conducts less and stores less heat, and wood conducts about 1.8 times better along the grain than
across it (the library has the value across the grain).

## The result

A 60 x 40 x 10 mm aluminium block with 2 W into its base and still air on the other faces:

```json
{
  "analysis": "steady",
  "summary": "Block in the steady state: 70.411 to 70.518 °C, coldest (at Face1, Face3, Face6), hottest (at Face5), mean 70.474 °C; heat in 2 W, out 2 W (balance within 1.8e-06 %).",
  "max_c": 70.518, "max_at": {"location_mm": [30.0, 20.205, 0.0], "faces": ["Face5"]},
  "min_c": 70.411, "min_at": {"location_mm": [0.0, 0.0, 10.0], "faces": ["Face1", "Face3", "Face6"]},
  "mean_c": 70.474,
  "heat_flows": [
    {"condition": "convection, 10 W/(m²·K) to 25 °C", "kind": "convection",
     "faces": ["Face1", "Face2", "Face3", "Face4", "Face6"], "area_mm2": 4400.0,
     "mean_temperature_c": 70.455, "heat_flow_w": -2.0,
     "per_face": [{"face": "Face1", "mean_temperature_c": 70.447, "heat_flow_w": -0.1818}, "..."]},
    {"condition": "heat flux, 2 W in total", "kind": "heat_flux", "faces": ["Face5"], "area_mm2": 2400.0,
     "mean_temperature_c": 70.495, "heat_flow_w": 2.0}],
  "heat_flow_sign": "heat_flow_w is positive for heat going into the part, negative for heat leaving it",
  "balance": {"heat_in_w": 2.0, "heat_out_w": 2.0, "net_heat_w": 3.681e-08, "error_percent": 1.8e-06},
  "conditions": ["Face1, Face2, Face3, Face4, Face6: convection, 10 W/(m²·K) to 25 °C", "Face5: heat flux, 2 W in total"],
  "insulated": "every face has a condition; none is insulated",
  "material": {"name": "Aluminium 6061-T6", "source": "assigned", "conductivity_w_m_k": 167.0},
  "mesh": {"fineness": "medium", "element_size_mm": 2.91, "nodes": 9045, "elements": 5285,
           "element_type": "10-node tetrahedra (C3D10)"},
  "time_s": {"mesh": 0.2, "solve": 0.87, "plot": 0.25, "total": 1.49},
  "plot": "temperature plot, iso view, in the attached image"
}
```

- **Temperatures.** `min_c` and `max_c` are the lowest and highest temperature at the mesh nodes, with
  the faces they lie on (or `nearest_faces` and a depth for a point inside the part). `mean_c` is the
  mean over the volume. `probes` gives the temperature at the points you asked for, interpolated inside
  the element that holds each point.
- **Heat flows.** One row per condition: its faces, their area as meshed, their mean temperature and
  the heat flow through them in W. **Positive is heat going into the part, negative heat leaving it.**
  A condition on several faces also lists them one by one (`per_face`), which shows where the heat
  really leaves. The flow through a face held at a temperature is whatever it takes to hold it there:
  positive when that face feeds the part, negative when it drains it.
- **Balance.** In a steady state the heat going in equals the heat leaving. `error_percent` is the
  difference as a share of the heat that flows; a solution that misses by more than 1 % is refused, so
  a result that comes back has passed this check.
- **Insulated.** How many faces have no condition, and which.
- **Warnings** tell you about a convection coefficient far outside what air and liquids give, and about
  temperatures outside what the conditions allow (colder than the coldest surroundings without anything
  taking heat out, for example): the sign of a mesh too coarse for a sharp change of temperature.
- **The plot** colours the surface by temperature in 12 bands from the lowest (blue) to the highest
  (red), with the band limits in a legend, a ring at the hottest point, and the lowest, highest and
  mean temperature and the heat in and out below it.

The summary is stored on the object in a hidden property (`CopilotHeat`) and saved with the document.
`heat_results` returns it later, with `stale: true` when the part has changed since, so follow-up
questions don't need another solve. The analysis is one undo step.

## Over time (transient)

The same block, followed for half an hour from 25 °C, with `probes: [[30, 20, 10]]` and
`until_temperature: 50`:

```json
{
  "analysis": "transient",
  "summary": "Block after 1800 s from 25 °C: 58.792 to 58.878 °C, coldest (at Face1, Face3, Face6), hottest (at Face5), mean 58.841 °C; heat in 2 W, out 1.488 W at the end; not steady yet (still changing by up to 0.00907 K/s); 50 °C first reached after 1052 s.",
  "duration_s": 1800.0, "initial_temperature_c": 25.0, "stored_heat_j": 1965.0,
  "steady_state": {"close": false, "rate_k_per_s": 0.00907, "largest_change_since_start_k": 33.9,
                   "note": "at the end the temperatures still change by up to 0.00907 K per second: not a steady state yet. Run longer, or analysis='steady' for the final temperatures"},
  "until": {"temperature_c": 50.0, "at": "anywhere (the hottest point of the part)", "reached": true, "time_s": 1052.0},
  "series": [{"time_s": 0.0, "min_c": 25.0, "max_c": 25.0, "probes_c": [25.0]},
             {"time_s": 300.0, "min_c": 34.222, "max_c": 34.263, "probes_c": [34.235]},
             "...",
             {"time_s": 1800.0, "min_c": 58.792, "max_c": 58.878, "probes_c": [58.843]}],
  "time_steps": {"increments": [24, 48], "largest_difference_k": 0.23,
                 "method": "solved with 24 and with 48 time steps (backward Euler) and extrapolated from the two"},
  "balance": {"heat_in_w": 2.0, "heat_out_w": 1.488, "net_heat_w": 0.5117,
              "note": "at the end; the difference between heat in and out is what the part still stores or gives off"}
}
```

- **Series.** The lowest and highest temperature, and the temperature at each probe, at `steps`
  equally spaced times; the first row is the start.
- **Until.** The first time `until_temperature` is reached: at the probe you name with `until_probe`,
  or anywhere in the part (its hottest point when the target is above the starting temperature, its
  coldest when below). The time is interpolated between at least 20 equally spaced samples (fewer on
  very large meshes), however few steps are reported. When it is not reached, the note gives the value
  at the end. A face held beyond the target is "there" from the first moment; the result says so and asks
  for a probe.
- **Steady state.** `close` is true when the fastest change at the end, carried on for another
  `duration`, would amount to less than 5 % of the change since the start. For a part that approaches
  its final temperature exponentially that means within about 1 % of it.
- **Stored heat.** `stored_heat_j` is the heat the part has taken up since the start (negative: given
  off): density x specific heat x volume x the change of its mean temperature.
- **Heat flows and balance** are those at the end. They do not balance while the part still warms or
  cools: the difference is what it stores per second.
- **Time steps.** See [How it works](#how-it-works): the two runs' largest difference is an estimate of
  the time-stepping error. Where it is large the result says up to which time the values are less
  accurate.

## How it works

1. The part is exported as BREP and meshed by Gmsh in 10-node tetrahedra, exactly as for the stress
   analysis (same element sizes and node limits, every face numbered like FreeCAD's `FaceN`).
2. The conditions are written for CalculiX: held temperatures as `*BOUNDARY` on the temperature degree
   of freedom of the faces' nodes; convection as `*FILM`, radiation as `*RADIATE` and a heat flux as
   `*DFLUX` on the element faces that lie on the CAD faces; the heat source as a body flux on every
   element. A power in W is divided by the faces' area (or the solid's volume) as the mesh has it, so
   exactly that power goes in.
3. CalculiX solves a `*HEAT TRANSFER` step with constant conductivity. A steady analysis is one linear
   solve, or a few iterations when faces radiate (radiation goes with the fourth power of the absolute
   temperature).
4. A transient analysis adds the specific heat and density and steps through time in equal time steps
   (at least 20) from the uniform starting temperature. CalculiX's time integration (backward Euler) is
   stable for any step size but only first-order accurate: with too few steps a part seems to change
   more slowly than it does. So the analysis is **solved twice**, with the time step and with half of
   it, and the two are extrapolated (twice the finer minus the coarser), which cancels the leading
   error. The largest difference between the two runs is reported. The many small solves use
   CalculiX's iterative equation solver, which is several times faster for them (the direct one takes
   over if it fails). If the time limit leaves no room for the second run, or stops it, the result is
   that of the first and a warning says so.
5. The results are read in plain Python. Mean temperatures and the convection and radiation flows are
   integrated over the faces at the solver's own integration points (three per element face, on the
   curved surface the mid-side nodes describe). The heat a held face supplies is what CalculiX reports
   for its nodes, corrected for what other conditions put on the same nodes (an edge shared with a
   convection face, say), so that heat in and heat out can be compared to the solver's accuracy.

**Units.** CalculiX has no units of its own. The input is written in mm, s, tonne and K, the system
that goes with a mesh in mm, in which power comes out in mW:

| Quantity | You give | In the solver input |
|----------|----------|---------------------|
| Conductivity | W/(m·K) | the same number, mW/(mm·K) |
| Convection coefficient | W/(m²·K) | x 10⁻³, mW/(mm²·K) |
| Heat flux | W/m² | x 10⁻³, mW/mm² |
| Power | W | x 10³, mW |
| Specific heat | J/(kg·K) | x 10⁶, mJ/(t·K) |
| Density | kg/m³ | x 10⁻¹², t/mm³ |
| Stefan–Boltzmann constant | 5.670374 x 10⁻⁸ W/(m²·K⁴) | 5.670374 x 10⁻¹¹ mW/(mm²·K⁴) |

Temperatures are in °C throughout, with absolute zero at -273.15 °C for radiation.

The temporary folder is deleted afterwards (set `OPENFILLET_FEM_KEEP=1` to keep it, with the mesh and
the CalculiX input and result files).

## Accuracy

The integration tests compare results with textbook solutions:

| Case | Mesh | Expected | Result |
|------|------|----------|--------|
| Steel wall 20 mm thick, 50 x 50 mm, one face at 100 °C, the other in 500 W/(m²·K) at 20 °C: heat flow (T₁ − T∞) / (L/kA + 1/hA) | coarse | 84.127 W | 84.13 W |
| Same: temperature of the cooled face | coarse | 87.302 °C | 87.302 °C |
| Aluminium wall, 10 W into one face, 50 W/(m²·K) at 25 °C on the other: face temperatures T∞ + Q/hA and + QL/kA | coarse | 105.000 and 105.479 °C | 105.000 and 105.479 °C |
| Stainless slab 20 mm thick, 50 W generated in it, both faces at 20 °C: rise in the middle q L² / 8k | coarse, medium | 3.086 K | 3.086 K |
| Aluminium pin fin, 5 mm diameter, 50 mm long, base at 100 °C, 50 W/(m²·K), insulated tip: heat flow √(hPkA) θ tanh(mL) | medium | 2.6354 W | 2.635 W |
| Same: tip temperature T∞ + θ / cosh(mL) | medium | 80.853 °C | 80.844 °C |
| Same: area of the cylindrical face as meshed | medium | 785.40 mm² | 785.4 mm² |
| Stainless cylinder, 20 mm diameter and length, 3 W generated in it, 30 W/(m²·K) at 20 °C on all faces: mean surface temperature T∞ + P/hA | coarse | 73.052 °C | 73.052 °C |
| Steel wall, 5 W in, leaving one face by radiation (ε = 0.8) only: face temperature from P = σ ε A (T⁴ − T∞⁴) | coarse | 203.168 °C | 203.168 °C |
| Steel wall, one face at 600 °C, the other radiating (ε = 1): radiating face, conduction = radiation | coarse | 588.370 °C, 77.046 W | 588.37 °C, 77.05 W |
| 10 mm aluminium cube cooling from 100 °C in 20 W/(m²·K): T∞ + θ₀ exp(−t/τ), τ = ρcV/hA = 201.6 s, over 2 τ | coarse | | within 0.05 K at every reported time |
| Same: time to reach 60 °C, τ ln 2 | coarse | 139.7 s | 139.9 s |
| Same: heat given off, ρcV (T₀ − T) | coarse | 167.34 J | 167.3 J |
| 10 mm aluminium cube cooling from 400 °C by radiation (ε = 0.9), against the lumped equation integrated numerically | coarse | 253.9 °C after 100 s, 90.27 °C after 600 s | 254.6 and 90.35 °C |
| Long steel bar, one end suddenly at 100 °C: T(x, t) = Tₛ + (T₀ − Tₛ) erf(x / 2√(αt)) at 5, 10 and 20 mm, 1 to 4 s | medium | | within 0.13 K at 1 s, 0.06 K from 2 s on |
| Same: heat flow into the end after 4 s, kA (Tₛ − T₀) / √(παt), and heat taken up | medium | 30.53 W, 244.27 J | 30.54 W, 244.2 J |

In every steady case heat in and heat out agree to better than 0.001 %.

Temperature fields are smooth, so they converge on coarser meshes than stresses do: `coarse` is usually
enough to compare designs, and thin fins need no more elements through their thickness than the mesher
gives them. The assumed coefficients are the larger uncertainty by far.

## Limits

- **The convection coefficient is an input, not a result.** The air or liquid around the part is not
  simulated. One coefficient and one ambient temperature per group of faces stand for it; real
  coefficients vary over a part (the top of a hot plate cools better than its underside, the back fins
  of a heat sink see warmer air) and with the temperature itself. Expect ±30 % on a natural convection
  estimate.
- **Radiation goes to the surroundings only.** Each radiating face exchanges heat with surroundings at
  one temperature, as if it saw nothing else. Faces that see each other (the inside of a cavity,
  neighbouring fins) radiate to each other in reality and lose less than computed here.
- **Constant material properties.** Conductivity and specific heat do not change with temperature, and
  the material is isotropic: no melting or other change of phase, no difference along and across the
  grain of wood or the layers of a print.
- **One solid, perfect contact inside it.** Parts that only touch are not analysed together, and the
  contact resistance of a bolted or pressed joint (often the largest resistance in the path) is not
  modelled. A face held at a temperature is an ideal one: the real neighbour warms up too.
- **Heat in is spread evenly.** A power or flux is uniform over its faces and the heat source uniform
  over the volume. For a small source on a large face, give its footprint a face of its own in the model
  (a shallow pad or pocket of the footprint's shape does it) and put the power on that face.
- **Conditions do not change over time.** A transient analysis applies them all from the first moment:
  no heating profiles, thermostats or power that switches. It starts from one uniform temperature.
- **The first moments after a jump.** When a face's temperature jumps at the start, the first reported
  times near that face are less accurate (the result says up to which time), and temperatures there can
  dip slightly outside the physical range on a coarse mesh. Later times are not affected. For the first
  moments, run a shorter duration.
- **Time steps.** Two runs of at least 20 and 40 time steps, extrapolated. Very fast changes inside a
  long duration (a thin fin that settles in a second during an hour's run) are resolved only as far as
  those steps allow; the reported difference between the runs shows it.
- **No thermal stress in the same run.** For the stress that uneven temperatures cause, pass the mean
  temperatures of the faces from this result to [`analyze_stress`](fem.md) as `temperatures`, with the
  part's real supports. That analysis conducts between the faces held at those temperatures, which
  matches this one where the heat enters and leaves through those faces; for a uniform warm-up use its
  `temperature_change` with the mean temperature.
- **No flow, no fans, no phase change, no electrical heating.** The losses of a coil or a resistor go
  in as a power you know.
- **The 3D view's colours** show the last analysis of the project while it is open in the web app; the
  CLI, MCP server and FreeCAD add-on get the plot image only.
- **A check, not a certification.** Use it to compare designs and find hot spots early. Where a
  temperature decides safety or life (batteries, power electronics, things people touch), measure.

## Where the code is

- `openfillet/tools/heat_tools.py`: the `analyze_heat` and `heat_results` tools (FreeCAD side: solid,
  faces, material, running the programs, storing results). Meshing, the plot and the 3D view are those
  of `openfillet/tools/fem_tools.py`.
- `openfillet/tools/heat.py`: everything thermal in plain Python (conditions, CalculiX input, result
  files, heat flows and balance, probes, time series).
- Tests: `tests/test_heat.py` (no FreeCAD; two end-to-end tests run when Gmsh and CalculiX are on
  `PATH`) and `tests/freecad/test_heat_freecad.py` (real parts against the formulas above).
