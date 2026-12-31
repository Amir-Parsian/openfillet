# Stress analysis (FEA)

`analyze_stress` answers "will this part hold?". It runs a **linear static finite element analysis** of one
solid, or of several solids bonded where they touch: you say which faces are held and which carry loads,
and it reports the highest stress and where it is, how far the part bends, and the safety factor against
yielding. A colour plot of the stress comes with the result, so the copilot (with a vision model) and you
can see where the part is loaded.

It uses the same programs as FreeCAD's FEM workbench: **Gmsh** to mesh the part and **CalculiX** (`ccx`)
to solve. They run directly, without FEM objects in the document, so the design tree, exports and
mass properties stay as they were.

With `analysis: "modal"` it finds the part's **natural frequencies** and mode shapes instead, and checks
them against a frequency the part is shaken at: "will it resonate at the motor's 50 Hz?" (see
[Natural frequencies](#natural-frequencies-modal-analysis)).

A static analysis can also check **fatigue** under a load that repeats ([Fatigue](#fatigue)), gives
**brittle materials** such as grey cast iron a safety factor against fracture
([Brittle materials](#brittle-materials)), tells you whether the peak stress depends on the mesh
([Mesh convergence](#mesh-convergence)) and can include **large deflections**
([Large deflections](#large-deflections)).

Beyond the elastic single part:

- **Yielding** (`plasticity`): what happens above the yield strength: how much the part yields, how far it
  stays bent when the load is taken away, and at what share of the load it collapses
  ([Plasticity](#plasticity)).
- **Assemblies** (`objects`): several solids of different materials, bonded where their faces lie on each
  other, analysed as one ([Assemblies](#assemblies-bonded-parts)).
- **Forced vibration** (`analysis: "harmonic"`): the stress and movement when the loads swing at a
  frequency, or the supports are shaken ([Forced vibration](#forced-vibration-harmonic-response)).
- **Heat** (`analyze_heat`, a tool of its own): temperatures from heat sources, convection and radiation,
  steady or over time, and the thermal stress they cause ([Heat transfer](#heat-transfer-analyze_heat)).

In the web app the result also colours the part in the 3D view (see [In the 3D view](#in-the-3d-view)).

It is a design check, not a certification. Read [Limits](#limits) before you rely on a number.

## Using it

In chat, ask in your own words:

- *"The bracket is bolted at the two holes. Will it hold 200 N hanging from the end?"*
- *"Fix the base plate and put 0.5 MPa on the top. What's the safety factor in aluminium 6061?"*
- *"Thicken the arm until the safety factor is at least 2."*
- *"How much does the shelf sag under its own weight in PLA?"*
- *"The bracket holds a motor running at 3000 rpm. Will it resonate?"*
- *"The lever is pulled with 300 N and let go, a million times. Does it last?"*
- *"Is 78 MPa at the hole a real number, or does it depend on the mesh?"*
- *"The clip bends 8 mm, far more than its thickness. Check it with large deflections."*
- *"The hook is overloaded to 800 N once. Does it stay bent, or does it give way?"*
- *"The steel pin is glued into the aluminium arm. Analyse both together."*
- *"The motor shakes the bracket with 20 N at 2900 rpm. How high is the stress?"*
- *"The heat sink gets 15 W on its base and cools in still air. How hot does it get, and how fast?"*

The copilot looks up the faces with `get_topology`, assigns or asks for a material, runs the analysis,
looks at the plot, and reports the numbers. To make a part stronger it changes the geometry where the
stress is high (a thicker section, a larger fillet, a rib) and runs the analysis again until the safety
factor reaches the target: 2 when you give none, more for printed plastics and uncertain loads. It uses
a coarse mesh while it iterates and a medium or fine one to confirm, with `check_convergence` when a
number decides something.

Ctrl+K "stress", "fea" or "safety factor" writes a starter request.

## Inputs

| Parameter | What it is |
|-----------|------------|
| `object` | The solid to analyse: a Part feature, a PartDesign Body, a fused part. |
| `objects` | Further solids to analyse together with `object`, bonded where their faces lie on each other, each with its own material (see [Assemblies](#assemblies-bonded-parts)). Faces are then named with their object: `"Bracket.Face3"`. |
| `fixed_faces` | Faces held completely (no movement): where the part is bolted, clamped, welded or resting on its support. |
| `supports` | Faces held in some directions only and free to slide in the others: `[{"faces": ["Face1"], "fix": ["z"]}]` for a foot resting on a floor. |
| `symmetry_faces` | Flat faces on a plane of symmetry: analyse half (or a quarter) of a symmetric part and load. Held normal to the face, free along it. A plane at any angle works (held by an equation per node). |
| `springs` | Elastic supports: `[{"faces": ["Face1"], "stiffness": 2000}]` (N/mm in total) or `"modulus": 0.5` (N/mm³, a foundation's stiffness per mm² of face), along the faces' normal (default) or `"direction": ["x", "y", "z"]`. |
| `displacements` | Faces moved by a given amount, e.g. `[{"faces": ["Face4"], "z": -2}]` for a snap-fit hook pushed 2 mm. A direction left out is free; `0` holds it. `support_reactions_n` gives the force it takes. |
| `loads` | A list of loads, each on one or more faces: `force` in N, spread evenly over the faces, along `direction` (global axes, e.g. `[0, 0, -1]` for down) or, without a direction, pushing into the faces; or `pressure` in MPa pushing into the faces (negative pulls; 1 bar = 0.1 MPa); or `torque` in N·m about `axis` (and `point`); `bearing: true` with a force and direction spreads it like a pin in a hole; or `moment` in N·m (a vector); or `force` and `direction` with a `point` away from the faces (a remote load, through a rigid bracket). |
| `gravity` | `true` adds the part's own weight along -Z (needs a density). |
| `rotation` | `{"rpm": 6000, "axis": [0, 0, 1], "point": [0, 0, 0]}`: the centrifugal load of a spinning part (needs a density). |
| `temperature_change` | Heat (+) or cool (-) the whole part by this many kelvin from 20 °C: thermal stress where the supports stop it expanding (needs the material's thermal expansion, or `expansion_um_m_k`). |
| `temperatures` | Faces held at temperatures, e.g. `[{"faces": ["Face1"], "temperature": 120}, {"faces": ["Face2"], "temperature": 20}]`: the part conducts heat between them (steady state) and the thermal stress follows. Not with `temperature_change`. |
| `refine_faces`, `refine_factor` | Mesh these faces finer (default 3 times smaller elements, growing back over a few elements): closer stresses at a fillet or hole without a fine mesh everywhere. |
| `refine_edges`, `refine_points` | Mesh finer around edges (`["Edge5"]`: an inside corner, a weld toe) or points (`[[x, y, z]]` in mm), with the same `refine_factor`. |
| `report_faces` | Faces to report the highest stress, safety factor and displacement on (`faces` in the result): a weld, a bolt seat. |
| `material` | Optional material for this analysis, instead of the one assigned with `set_material`. |
| `youngs_modulus_gpa`, `poisson_ratio`, `yield_strength_mpa` | Optional overrides, for materials without these values or custom ones. |
| `tensile_strength_mpa`, `compressive_strength_mpa` | Optional strengths: the tensile strength for the fatigue check, and both for the safety factor of a brittle material (one without a yield strength). |
| `fatigue` | Check fatigue under the loads repeated as cycles: `{"stress_ratio": 0, "cycles": 1000000}`, with optional `surface`, `endurance_limit_mpa` and `factor` (see [Fatigue](#fatigue)). Static only. |
| `check_convergence` | `true` solves again with elements 1.5 times smaller and reports how much the peak stress and the displacement changed (see [Mesh convergence](#mesh-convergence)). Static only; slower. |
| `large_deflection` | `true` includes large deflections (geometric nonlinearity; see [Large deflections](#large-deflections)). Static only; slower. |
| `plasticity` | `true` lets the material yield (see [Plasticity](#plasticity)). Static only; slower. |
| `tangent_modulus_gpa`, `hardening_curve` | Plasticity: how the material hardens after yield: a slope in GPa, or points `[[true stress in MPa, plastic strain], ...]` from a data sheet. Either one turns `plasticity` on. |
| `mesh` | `coarse` (seconds), `medium` (default) or `fine` (closer stresses at fillets and holes; up to a few minutes). |
| `plot` | `stress` (default), `displacement`, `temperature` (with `temperatures`), `plastic_strain` (with `plasticity`) or `none`. |
| `view` | The plot's camera: `iso` (default), `front`, `back`, `top`, `bottom`, `left`, `right`. |
| `analysis` | `static` (default: stresses under the loads), `modal` (natural frequencies; no loads needed), `buckling` (how many times the loads would buckle the part) or `harmonic` (the response to loads that swing at `excitation_hz`). |
| `modes` | Modal, buckling and harmonic: how many modes, lowest first (default 6 for modal, 4 for buckling, 10 for harmonic, at most 20). |
| `excitation_hz` | Modal: a frequency the part is shaken at, to check for resonance: a motor's speed in revolutions per second (3000 rpm = 50 Hz), mains hum (50 or 60 Hz, or twice that), a fan's blade-pass frequency. Harmonic: the frequency the loads swing at. |
| `damping_ratio` | Harmonic: damping as a share of critical damping (default 0.02). |
| `shake_g` | Harmonic: the supports are shaken with this acceleration amplitude in g, `[x, y, z]`. |

Units are millimetres, newtons and megapascals (N/mm²) throughout.

**Choosing supports.** Fix the faces that really touch whatever holds the part: the inside of a bolt
hole, the face clamped in a vice, the bottom of a foot. A fixed face cannot move at all, which is stiffer
than any real bolt or clamp, so stresses right at its edges come out too high (see below). Fix too little
and the part is free to move: the analysis then stops with an error that says so.

**Choosing loads.** Put each load on the faces it acts on: a hanging weight on the face it hangs from, a
screw's pull on the face under the screw head, fluid pressure on the wetted faces. Split a force between
faces by giving it once over all of them. A load cannot act on a fixed face.

**Supports other than a clamp.** A fixed face is stiffer than any real support. Where the real support lets
the part slide (a foot on a floor, a shaft in a sliding bearing), hold only the directions it really stops
with `supports`. Where the part and its load are symmetric, model half of it with `symmetry_faces` on the
cut: the result is exact for the half, with no clamp artefacts there, and the mesh is smaller. Give the
loads of the half you model. A part held only by sliding supports and symmetry planes must still be held
in every direction, or the analysis stops with the "free to move" error.

**Moved faces.** `displacements` push faces by a given amount instead of a force: a snap-fit hook deflected
by its mating part, a clip pressed shut. The stresses are those of that deflection and
`support_reactions_n` lists the force each support takes, so the moved face's entry is the force needed.
A face moved along one direction only is free to turn; hold another direction (e.g. `"x": 0`) to keep it
parallel.

**More loads.**
- **Torque** (`torque` in N·m about `axis`, right-hand rule, through `point` or the faces' centre) is
  spread over the faces as a shaft carries it (tangential, growing with the distance from the axis), so
  the moment is exact and there is no net force: a shaft's end, a hub's bore, the faces under a
  coupling's bolts.
- **Bearing loads** (`bearing: true` with `force` and `direction`) spread the force over a hole or
  journal like a pin or shaft pressing it: a pressure varying with the cosine of the angle, on the half
  it pushes against only. This is the usual model of a bolt or pin in a lug; an even force on the whole
  hole would pull its near side too.
- **Rotation** (`rotation` with `rpm`) adds the centrifugal load of a spinning part: density × ω² × the
  distance from the axis, outwards. A part balanced about the axis has no net force; hold it with a
  bore face or symmetry planes.
- **Temperature** (`temperature_change`) heats or cools the whole part evenly from 20 °C. A part free to
  expand has no stress; where supports stop it, the stress is up to E·α·ΔT (about 2.5 MPa per kelvin for
  steel). Clamped faces stop it in every direction, so prefer sliding supports where the real part can
  move.

**Brackets, springs and hot faces.**
- **Moments** (`moment: [Mx, My, Mz]` in N·m) are carried by the faces as by a rigid bracket bolted to
  them: tractions growing with the distance from the faces' centroid, turning the faces as a whole, so
  the moment is exact and there is no net force. Bending a beam's end, a lever's twist about any axis.
- **Remote loads** (`force` and `direction` with a `point` away from the faces) act through a rigid
  bracket: the faces get the force plus its moment about them, like a distributing coupling (RBE3) in
  other solvers. A sign on a post, a pedal on its arm, a motor hanging off a flange.
- **Springs** (`springs`) hold faces elastically instead of rigidly: rubber mounts, a soft floor, the
  give of a bolted joint. Give the total `stiffness` (N/mm) or a foundation `modulus` (N/mm³, per mm² of
  face: about 0.01–0.1 for soil, 1–10 for a rubber pad); along the faces' normal, or along x, y and/or z.
  The stiffness is shared over the faces' nodes like a pressure. `springs` lists each one's total
  stiffness and `support_reactions_n` the force it takes. Springs may be the only support if they hold
  every direction (springs along the normal only on a flat face leave the part free to slide).
- **Inclined symmetry planes** work like those facing x, y or z. Their reaction forces are not in the
  support reaction, so the equilibrium check is skipped for them (a note says so).
- **Face temperatures** (`temperatures`) hold faces at temperatures; the part conducts between them and
  the stress of the uneven expansion follows, all in one CalculiX step. The result gives the lowest and
  highest temperature and `plot: "temperature"` shows the field. Only the held temperatures matter, not
  the conductivity: the steady field between fixed temperatures depends on the shape alone.

**Material.** `analyze_stress` takes Young's modulus, Poisson's ratio and yield strength from the
material assigned with `set_material` (see [Materials](materials.md)): the built-in material library, or
FreeCAD's material library on FreeCAD 1.0+. When a material has no Poisson's ratio, a typical value is
assumed and the result says so (0.38 for plastics, 0.35 for wood, 0.49 for rubber, 0.3 otherwise). A
material without a yield strength but with a tensile strength (grey cast iron, glass, ceramics, concrete,
magnets, or any material you pass `tensile_strength_mpa` for) is treated as brittle (see
[Brittle materials](#brittle-materials)); one with neither (woods) gets no safety factor. Two kinds of
material get no safety factor from their table strengths, with a note that says why: rubber, which
stretches far beyond what a linear analysis describes (the result shows its small-strain stiffness), and
laminates (G-10, carbon fibre), which are far weaker across the plies than in their plane; pass
`tensile_strength_mpa` to check a laminate against one value. A material with a yield strength that
breaks at less than 5 % elongation (die castings, cast tooling plate) is checked against yield as usual,
with a note that it has little reserve beyond it.

## The result

```json
{
  "summary": "Beam: max von Mises stress 604 MPa at Face6 (at a fixed face; 565 MPa away from the supports), max displacement 1.91 mm, safety factor 0.389 against yield (235 MPa): the part yields.",
  "stress": {"max_von_mises_mpa": 604.2, "location_mm": [2.887, 5.0, 10.0], "faces": ["Face6"],
             "principal_at_max_mpa": [595.8, 46.5, -51.5], "mostly": "tension", "at_support": true,
             "away_from_supports": {"max_von_mises_mpa": 564.7, "location_mm": [5.8, 3.1, 0.0], "faces": ["Face5"]}},
  "displacement": {"max_displacement_mm": 1.908, "location_mm": [100.0, 5.0, 0.0], "faces": ["Face2", "Face5"],
                   "vector_mm": [-0.142, 0.0, -1.903]},
  "safety": {"yield_strength_mpa": 235, "safety_factor": 0.389, "safety_factor_away_from_supports": 0.416},
  "reaction_force_n": [0, 0, 1000], "applied_force_n": [0, 0, -1000], "equilibrium_error_percent": 0,
  "warnings": ["The highest stress is at a fixed face. ...", "The stress exceeds the yield strength: ..."],
  "material": {"name": "Structural steel S235", "source": "assigned", "youngs_modulus_gpa": 210, "poisson_ratio": 0.3,
               "yield_strength_mpa": 235, "density_kg_m3": 7850},
  "supports": ["Face1 (fixed)"], "loads": ["1000 N along [0, 0, -1] on Face2"],
  "mesh": {"fineness": "medium", "element_size_mm": 3.17, "nodes": 2157, "elements": 1009,
           "element_type": "10-node tetrahedra (C3D10)"},
  "time_s": {"mesh": 0.06, "solve": 0.12, "plot": 0.4, "total": 0.8},
  "plot": "stress plot, iso view, in the attached image"
}
```

- **Stress** is the von Mises equivalent stress, the usual measure for ductile metals and plastics,
  at the mesh nodes. `faces` names the faces the peak lies on (two or three at an edge or a corner); a
  peak inside the part gives `nearest_faces` and its depth. The principal stresses at the peak say
  whether it is mostly tension or compression.
- **Peaks at supports.** When the highest stress is at or next to a fixed face, `at_support` is true
  and `away_from_supports` gives the highest stress more than one and a half elements from the supports.
  An ideal clamp creates stress peaks at its edges that grow without limit as the mesh gets finer; the
  value away from the supports is the better estimate there, unless the real part has a sharp corner at
  that place.
- **Safety factor** is the yield strength divided by the peak von Mises stress. Below 1 the part yields
  (deforms permanently). The linear analysis is not accurate above yield, so a factor below 1 means
  "strengthen the part", not "it fails at this load times the factor".
- **Reaction.** The supports' total reaction must balance the loads (`equilibrium_error_percent` near
  0). A solution that does not balance is solved again once and then refused, so a number that comes
  back has passed this check.
- **Sharp inside corners.** When the highest stress is at a sharp inside (re-entrant) edge between two
  faces, `at_sharp_corner` names the faces and a warning says so. The stress at a perfectly sharp inside
  corner is unlimited in theory, so the number there depends on the mesh and not on the part. Model the
  fillet the real part has (even a small radius) and run again, or judge the stress a little away from
  the corner. Faces that meet smoothly (a fillet) and outside edges do not count.
- **Warnings** cover peaks at supports and at sharp inside corners, stress above yield, and large
  deflections (more than 5 % of the part's size or half its smallest dimension), where a small-deformation
  analysis is only approximate: run it again with `large_deflection: true`.
- **The plot** colours the part's surface by von Mises stress (or displacement) in 12 bands from blue
  to red, with the band limits in a legend, the part's edges, a ring at the maximum (dashed and marked
  "behind" when the maximum is on a side turned away from the camera), the supports and loaded faces,
  and the safety factor. It is drawn on the server, so it works in the web app, the CLI and the MCP
  server.

The result summary is stored on the object in a hidden property (`CopilotStress`) and saved with the
document. `stress_results` returns it later, with `stale: true` when the part has changed since, so
follow-up questions don't need another solve. The analysis is one undo step, like any change the
copilot makes.

## Fatigue

A part that carries a load once may still break when the load is repeated thousands or millions of
times, at a stress well below yield. `fatigue` adds a **stress-life estimate** to a static analysis:

```json
"fatigue": {"stress_ratio": 0, "cycles": 1000000, "surface": "machined"}
```

| Field | What it is |
|-------|------------|
| `stress_ratio` | Required. The smallest load of a cycle divided by the largest: `-1` when the load reverses fully (a rotating shaft, vibration about zero), `0` when it is applied and removed, `0.5` when it varies between half and all of the given loads. Give the loads at their largest. |
| `cycles` | How many load cycles the part must survive. Leave it out for an unlimited life. |
| `surface` | The finish where the stress is highest: `polished`, `ground`, `machined` (default), `hot_rolled` or `forged`. Rough surfaces start cracks earlier. |
| `reliability` | How sure the estimate should be, in percent: `50` (the mean of the test data), `90` (default), `95`, `99`, `99.9` or `99.99`. |
| `endurance_limit_mpa` | The material's fully reversed fatigue strength from a data sheet, instead of the estimate below. Needed for plastics and other materials without a rule. |
| `factor` | A further reduction of the endurance limit (0 to 1, default 1) for size, temperature, corrosion or welds. |

A 40 mm wide S355 plate with a 10 mm hole, pulled with 20 kN and let go again: it holds the load
once with a safety factor of 1.13 against yield, but not a million times.

```json
"fatigue": {
  "load": "applied and removed (stress ratio 0)",
  "method": "stress-life, Goodman mean stress line",
  "endurance_limit_mpa": 186.2,
  "endurance_limit_from": "0.5 x tensile strength 470 MPa (steel, at 1 million cycles) x 0.883 for a machined surface x 0.897 for 90 % reliability",
  "cycles": 1000000, "fatigue_strength_mpa": 186.2,
  "stress_amplitude_mpa": 157.0, "mean_stress_mpa": 157.0,
  "safety_factor": 0.849, "life_cycles": 140000,
  "location_mm": [50.0, 25.0, 0.0], "faces": ["Face5", "Face7"],
  "verdict": "does not last 1 million cycles: it fails by fatigue after about 140,000 cycles",
  "notes": ["A stress-life estimate from typical material values, not test data: ..."]
}
```

How it is worked out:

1. **The stress cycle.** Every point's stress is taken to cycle in step with the load, between its value
   under the given loads and `stress_ratio` times it. That gives each point a stress amplitude and a
   mean stress. The stress is the von Mises stress with the sign of the largest principal stress
   (tension positive), or for a brittle material that principal stress itself. The finite element
   result already contains the stress concentration of holes and fillets, so no notch factor is added.
2. **The endurance limit** comes from the same material data as
   [`fatigue_check`](engineering.md#fatigue-fatigue_check), so both give the same strength for a
   material: half the tensile strength for steels (at most 700 MPa) and titanium alloys, 0.4 for cast
   iron (at most 160 MPa), aluminium alloys (at most 130 MPa) and copper alloys (at most 100 MPa), and
   measured values for the alloys of the [material library](materials.md) that have one. It is then reduced for
   the surface finish (Shigley's factors, which fall with the tensile strength: 0.88 for a machined
   surface of S355, 0.69 hot-rolled), for the `reliability` (0.897 at 90 %) and by `factor`. Aluminium
   and copper alloys have no true endurance limit: their fatigue strength keeps falling, so "unlimited"
   means 500 million cycles.
3. **The mean stress** counts with the Goodman line: amplitude / fatigue strength + tensile mean stress /
   tensile strength = 1 / safety factor. A compressive mean stress is ignored (neither help nor harm).
   Without a tensile strength the yield strength bounds the mean stress instead (Soderberg, more
   cautious). Plastics that yield are treated this way, with the endurance limit you give: the
   library's tensile strength of a plastic is not used, because the S-N line of step 4 is the metals'.
4. **A finite life** comes from the straight line in the log-log S-N diagram between 90 % of the tensile
   strength at 1000 cycles (less for steels above 483 MPa) and the endurance limit. `life_cycles` is the estimated life (to two
   figures) where the stress is above the endurance limit, `unlimited_life` is true below it, and
   `fatigue_strength_mpa` is the amplitude the material survives for the `cycles` asked for.

The **safety factor** is on stress: by how much every load could grow before the part fails at the wanted
life. Fatigue lives scatter by a factor of ten between identical parts, so aim for 1.5 or more on stress;
the verdict says when the margin is smaller. As for the static result, a governing point at a fixed
face comes with the values away from the supports (`away_from_supports`).

**Two ways to check fatigue.** This option checks every point of the analysed part with the sign of its
stress, so it finds where the part fails first, also when that is not where the von Mises stress
peaks. [`fatigue_check`](engineering.md#fatigue-fatigue_check) is the hand calculation: a round shaft
from its loads with the notch factors of shoulders, keyways and grooves, other mean stress criteria,
the size effect and Miner's rule for loads of several sizes. It also takes the largest stress of a
stored analysis; for a peak in tension away from the supports the two give the same safety factor.

Plastics, printed parts, wood and materials from FreeCAD's library have no rule here: pass
`endurance_limit_mpa` from the data sheet (the analysis stops and says so otherwise). Below 1000
cycles the static check governs.

## Brittle materials

Grey cast iron, glass, ceramics and sintered magnets do not yield: they crack, without warning, where
the largest tensile stress reaches the tensile strength, and carry several times more in compression.
The von Mises safety factor does not fit them. A material with a tensile strength but no yield strength
(grey cast iron EN-GJL-250 in the built-in table, or any material you pass `tensile_strength_mpa` for)
gets its safety factor from the **principal stresses**:

```json
"safety": {
  "tensile_strength_mpa": 250, "compressive_strength_mpa": 840,
  "criterion": "Coulomb-Mohr for brittle materials: principal stresses against the tensile and compressive strength",
  "safety_factor": 3.62, "safety_factor_away_from_supports": 4.49,
  "governed_by": {"location_mm": [0.0, 10.0, 10.0], "faces": ["Face1", "Face4", "Face6"],
                  "principal_mpa": [69.08, 17.86, 14.11]},
  "note": "a brittle material does not yield, so stress peaks at corners and notches count in full ..."
}
```

- With a compressive strength the criterion is Coulomb-Mohr for brittle materials: tension is measured
  against the tensile strength, compression against the compressive strength, and mixed states against
  both (σ₁ / tensile − σ₃ / compressive = 1 / safety factor).
- Without one only tension counts (the maximum principal stress); pass `compressive_strength_mpa` to
  check compression too.
- `governed_by` is the point nearest to fracture, which is often not where the von Mises stress peaks.
- Aim for a safety factor of 3 or more: nothing yields to even out a stress peak, so sharp corners and
  notches count in full, and the strength of castings scatters.

## Mesh convergence

A finite element result is only as good as its mesh. `check_convergence: true` answers "is this number
real?" by solving the same analysis twice: on the mesh you asked for, and on one with elements 1.5 times
smaller (about three times as many). The finer result is the one reported, and `convergence` says how
much it differs from the coarser one:

```json
"convergence": {
  "stress_change_percent": -0.1, "displacement_change_percent": 0.0,
  "compared": "peak stress", "converged": true,
  "verdict": "converged: with elements 1.5 times smaller the peak stress fell by 0.1 %, so it does not depend on the mesh",
  "compared_stress_mpa": 78.44,
  "coarser_mesh": {"element_size_mm": 2.78, "nodes": 11091, "compared_stress_mpa": 78.52, "max_displacement_mm": 0.0126}
}
```

- **Converged** means the peak stress changed by 5 % or less. Up to 15 % it is "nearly converged":
  refine the mesh where the stress peaks (`refine_faces`) if the number decides something. More than
  that is "not converged".
- **At a fixed face** the peak never converges (see [The result](#the-result)), so the peaks away from
  the supports are compared instead; `compared` says which. They are taken outside the same band around
  the supports on both meshes, so `compared_stress_mpa` can differ a little from the result's own value.
- **At a sharp inside corner** the verdict is "not converged" whatever the two meshes say: the stress
  there is unlimited in theory, and two meshes that happen to agree prove nothing. Model the fillet.
- Displacements converge much faster than stresses; a displacement that still changes by more than a
  percent or two means the mesh is too coarse everywhere.
- It takes several times as long as one analysis. When the finer mesh would exceed the node limit of
  the next finer setting, or cannot be solved, the result stands without the check and the verdict
  starts with "not checked".

## Large deflections

A linear analysis assumes the part barely moves: loads act on the undeformed shape. Thin strips, clips,
springs and membranes that bend by more than about half their thickness behave differently: a strip
bent far over stiffens and shortens, and a plate starts to carry load as a membrane. The result warns
when the deflection is large enough to matter. `large_deflection: true` then solves the static analysis
with **geometric nonlinearity** (CalculiX's NLGEOM): the load goes on in increments and equilibrium is
found on the deformed shape.

- The result has the same fields, with `large_deflection: true`. Stresses are true (Cauchy) stresses on
  the deformed shape.
- **Loads keep their direction.** A force stays along its axis and a pressure does not turn with the
  surface as it bends.
- **It does not find buckling.** A perfectly straight column loaded past its buckling load can stay
  straight in the solution. Run `analysis: "buckling"` for slender or thin parts in compression.
- When the part gives way before the full load is on it (it snaps through or collapses), the analysis
  stops and says so.
- The material stays elastic: a large deflection with stress above yield is still not plasticity.
- It takes a few to some tens of times as long as a linear analysis. It does not go with `temperatures`
  (use `temperature_change`), nor with modal or buckling analyses.

## Natural frequencies (modal analysis)

Every part has frequencies at which it vibrates by itself, each with its own shape of motion (a mode):
a cantilever's first mode swings its tip up and down, the second bends it into an S, and so on. When a
machine shakes the part at one of these frequencies, the vibration builds up (resonance) and a small
force makes large motion, noise and fatigue cracks. `analysis: "modal"` computes the lowest natural
frequencies with the same mesh and supports as a stress analysis, using the material's stiffness and
density. Loads and gravity are not needed: they do not change the frequencies of a linear analysis.

```json
{
  "analysis": "modal",
  "summary": "Beam: natural frequencies 833.4, 833.4, 4998, 4998 Hz; the first, 833.4 Hz, moves most along Z at Face2, Face3, Face6. Against 50 Hz: clear: the first natural frequency is well above the excitation and its first harmonic (nearest mode 1 at 833.4 Hz, 16.7x).",
  "frequencies_hz": [833.4, 833.4, 4998, 4998],
  "modes": [{"mode": 1, "frequency_hz": 833.4, "moves_most_along": "Z", "moves_most_at": ["Face2", "Face3", "Face6"],
             "mass_percent_xyz": [0, 0, 61.2]}, "..."],
  "mass_captured_percent_xyz": [0, 80.4, 80.4],
  "excitation": {"frequency_hz": 50, "nearest_mode": 1, "nearest_frequency_hz": 833.4, "ratio": 16.7,
                 "verdict": "clear: the first natural frequency is well above the excitation and its first harmonic"},
  "notes": ["Modes 1 and 2 have the same frequency (a symmetric part): ..."],
  "plot": "mode 1 shape, iso view, in the attached image"
}
```

- **Frequencies** are in Hz, lowest first. `moves_most_along` and `moves_most_at` say in which direction
  and at which faces each mode moves most.
- **Mass participation.** `mass_percent_xyz` is the share of the part's mass that a mode moves in x, y and
  z (its effective modal mass): a mode with a large share is easily excited by shaking along that axis.
  `mass_captured_percent_xyz` adds them up over the computed modes; well below 80-90 % in the direction
  that matters means more modes would be worth asking for. (Mass right at the supports never moves, so
  the totals stay below 100 %.)
- **Resonance check.** With `excitation_hz`, every mode within 20 % of the excitation or of twice it (the
  first harmonic, common with unbalance and mains hum) is listed and the verdict is "resonance risk". The
  usual fix is to move the first natural frequency well above the excitation: stiffen the part (ribs,
  thicker sections, more supports) or make it lighter. A part whose first frequency is below the
  excitation passes through resonance whenever the machine starts or stops; the verdict says so.
- **Mode shapes have no size.** A modal analysis gives the shape of each mode, not how far it moves; that
  depends on the excitation's force and the damping, which are not modelled. The plot draws the shape
  exaggerated, coloured by motion relative to its largest (0 to 1), for the mode nearest the excitation
  (mode 1 without one).
- **Symmetric parts** (a square bar, a round shaft) have pairs of modes at the same frequency; any mix of
  the two is a mode too, so their directions are one choice among many (`notes` says so).
- A mode at about 0 Hz means part of the model is not held: the warning asks for more fixed faces.

The modal result is stored on the object in its own hidden property (`CopilotModes`); `stress_results`
returns the last static result with the last modal one under `modal`.

## Buckling

Slender columns, thin walls and plates in compression fail by buckling, sideways, long before the
material yields. `analysis: "buckling"` finds the **buckling factors**: how many times the given loads
would have to be multiplied for the part to buckle (CalculiX's linear buckling step).

```json
{
  "analysis": "buckling",
  "summary": "Column: lowest buckling factor 10.83 (the loads x 10.83 would buckle it); it is safe against buckling with a margin of 10.8.",
  "buckling_factors": [10.83, 10.84, 91.2, 91.4],
  "lowest_buckling_factor": 10.83,
  "verdict": "is safe against buckling with a margin of 10.8",
  "plot": "buckling mode 1 shape, iso view, in the attached image"
}
```

- A factor below 1 means the part buckles under the loads; between 1 and 3 it holds in theory but with
  too little margin. Real parts buckle below the linear factor (imperfections, eccentric loads,
  yielding), so aim for at least 3.
- A negative factor means that mode needs the loads reversed.
- The plot shows the shape of the lowest positive mode, exaggerated; it has no size.
- The result is stored in its own hidden property (`CopilotBuckling`) and `stress_results` returns it
  under `buckling`.
- It takes forces, pressures, torques, gravity and rotation; not temperature changes or moved faces.

## Plasticity

A linear analysis says where the stress passes the yield strength, not what happens then. Often little
does: a small zone at a hole or a fillet yields, the stress spreads to its neighbours and the part carries
on. Sometimes the whole section yields and the part folds. `plasticity: true` tells the two apart. The
material follows its elastic line up to the yield strength and yields from there (von Mises, isotropic
hardening; CalculiX's `*PLASTIC`), the load goes on in increments, and a second step takes it away again.

The result has the usual fields (stress, displacement, reaction) for the loaded part and a `plasticity`
entry:

```json
"plasticity": {
  "material_model": "elastic-plastic, yield 235 MPa, no strain hardening (a nominal slope of E / 10 000)",
  "yields": true,
  "max_plastic_strain_percent": 0.0364,
  "location_mm": [1.563, 10.0, 0.0], "faces": ["Face4", "Face5"],
  "yielded_volume_percent": 5.19,
  "permanent_set_mm": 0.01674,
  "permanent_set_at": {"location_mm": [100.0, 10.0, 0.0], "faces": ["Face2", "Face4", "Face5"]},
  "residual_stress_mpa": 55.42,
  "verdict": "holds the loads but yields locally (plastic strain up to 0.0364 %) and stays bent by 0.01674 mm after unloading"
}
```

(A steel cantilever 100 x 10 x 10 mm with 500 N at its tip: the linear analysis gives 300 MPa at the root,
above the 235 MPa yield strength.)

- **Does it hold?** While the load grows, the deflection of the loaded faces is followed. When it runs away
  (the part is less than 2 % as stiff as it was, or the solver finds no equilibrium any more), a plastic
  mechanism has formed. The result then has `collapses: true` and `collapse_load_percent`, the share of
  the loads the part carried. Its stresses and strains are those at a slightly lower load
  (`shown_at_load_percent`), just before it gives way.
- **How much does it yield?** `max_plastic_strain_percent` with its place, and the share of the volume
  that yielded. Below 0.2 % the yielding is local; from 5 % a ductile metal is likely to tear, and a
  warning says so. `plot: "plastic_strain"` shows where.
- **What stays?** `permanent_set_mm` is how far the part stays bent after unloading and
  `residual_stress_mpa` the highest stress locked in.

The safety factor against yield is still reported, but it is no longer the answer: below 1 it says that
the part yields, and the `plasticity` entry says what that does.

**Hardening.** By default the material does not harden: the stress stays at the yield strength (with a
slope of E / 10 000, which keeps the solver stable; EN 1993-1-5 annex C.6). This is the cautious choice
and what a limit-load check uses. `tangent_modulus_gpa` gives a linear slope after yield (about 1 % of
Young's modulus for structural steel) and `hardening_curve` points from a tensile test, as true stress
against plastic strain from `[yield strength, 0]` on. A material that hardens never collapses outright, so
the collapse check follows the curve: it reports the load from which the part deforms like the hardening
slope alone.

It takes several to some tens of times as long as a linear analysis. It works with `large_deflection`,
and not with `fatigue`, `check_convergence`, `temperatures`, `temperature_change`, several `objects`, or
modal, buckling and harmonic analyses.

## Assemblies (bonded parts)

`objects` names further solids to analyse together with `object`: a steel pin in an aluminium arm, a
plate welded to a tube, a bimetal strip, a rubber pad between two plates.

```json
{"object": "SteelBar", "objects": ["AluBar"],
 "fixed_faces": ["SteelBar.Face1"],
 "loads": [{"faces": ["AluBar.Face2"], "force": 10000, "direction": [1, 0, 0]}]}
```

- **Every part keeps its material**, the one assigned with `set_material`. A `material` given in the call
  is used for all of them.
- **Faces are named with their object**, `"AluBar.Face2"`, in every argument and in the result.
- **Parts are bonded where their faces lie on each other**, as if glued or welded: the faces cannot slide
  or come apart. The parts are meshed separately and joined with CalculiX ties, so their faces need not
  have the same outline, but they must touch: a gap of more than about 5 % of the element size is not
  bridged, and a part that touches nothing stops the analysis with an error that names it. `bonded` in
  the result lists what was joined, with the area.
- **Every part is judged against its own strength.** `parts` has a row for each (highest stress and
  where, safety factor, largest displacement) and `safety.governing_part` names the one with the lowest
  safety factor.
- Static, modal, buckling and harmonic analyses work, with gravity and rotation using each part's density
  and `temperature_change` each part's expansion (which bends a bimetal strip).

**Stress at the joint.** Where two materials meet, or a small part sits on a large one, the stress at the
edge of the bonded faces is unlimited in theory, like at the edge of a clamped face: the value there
grows with every refinement. Bonded faces are therefore treated like fixed faces: when a part's peak is
on one, the result also gives the stress away from it and ranks the parts by that.

Parts that slide on each other, lift off or are pressed together (contact), bolts with preload, and
`plasticity`, `fatigue` and `temperatures` are not offered for assemblies: analyse the part alone, with
the forces the others put on it.

## Forced vibration (harmonic response)

A modal analysis says at which frequencies a part resonates. `analysis: "harmonic"` says what happens at
the frequency it is really shaken at: how far it moves and how high its stress gets when the loads swing
back and forth as a sine at `excitation_hz`.

- **What swings.** `loads` are the size (amplitude) of the swinging forces: an unbalanced rotor's force, a
  pump's pressure pulsation. `shake_g` shakes the supports instead, with an acceleration amplitude in g
  along x, y and z, like a vibration test or a machine's frame; every part of the mass is then loaded by
  that acceleration, and the movement is relative to the supports. A steady load on top (the part's
  weight, a preload) is a separate static analysis.
- **Damping.** `damping_ratio` is the share of critical damping, the same for every mode (default 0.02).
  Away from a natural frequency it hardly matters. At one, it alone limits the response, to about
  1 / (2 × damping ratio) times the static value: 25 times at 2 %. It is only ever known roughly: about
  0.01 to 0.03 for bolted metal parts, less for welded or one-piece parts, 0.05 and more for plastics and
  rubber mounts.

The result is laid out like a static one, with amplitudes: `stress.max_von_mises_mpa` is the largest von
Mises stress any point reaches during a cycle, and the safety factor compares it with the yield strength.
A `harmonic` entry adds the context:

```json
"harmonic": {
  "excitation_hz": 50.0, "damping_ratio": 0.02,
  "natural_frequencies_hz": [834.0, 834.0, 5005.0, 5006.0, 7478.0, 12970.0],
  "displacement_amplitude_mm": 0.1914, "stress_amplitude_mpa": 60.92,
  "static": {"max_displacement_mm": 0.1908, "max_von_mises_mpa": 60.68},
  "amplification": 1.0, "phase_lag_deg": 0.0,
  "nearest_mode": {"mode": 1, "frequency_hz": 834.0, "ratio": 0.06},
  "at_resonance": {"mode": 1, "frequency_hz": 834.0, "displacement_amplitude_mm": 4.617,
                   "stress_amplitude_mpa": 1706.0, "amplification": 24.2}
}
```

- `amplification` compares the movement with what the same loads do when they do not swing: about 1 far
  below the first natural frequency, large near one, below 1 well above it.
- `at_resonance` is what would happen if the excitation sat exactly on the nearest natural frequency: the
  number to look at when the speed varies or passes through it on the way up.
- `phase_lag_deg` is how far the response trails the load: near 0 below a resonance, 90 at it, near 180
  above.

**Fatigue.** The stress swings between plus and minus the amplitude: a fully reversed cycle (stress ratio
-1), a million times in under six hours at 50 Hz. Compare the amplitude with the material's endurance
limit, for example with [`fatigue_check`](engineering.md#fatigue-fatigue_check); the safety factor
against yield alone is not enough for a part that vibrates all day.

**How it is computed.** The response is put together from the part's mode shapes (modal superposition):
each mode answers like a mass on a spring with a damper. Only the lowest `modes` are computed, and what
the higher ones add is taken from a static analysis of the same loads (the mode acceleration method), so
the result is right from 0 Hz up to about the highest mode computed. A note asks for more `modes` when the
excitation is above 80 % of it.

It does not go with `gravity`, `rotation`, temperatures or moved faces (steady loads: run them as a
static analysis), nor with `plasticity`, `large_deflection`, `fatigue` or `check_convergence`.

## Heat transfer (`analyze_heat`)

`analyze_heat` answers "how hot does it get?" for one solid: a heat sink under a chip, a housing around a
motor, a bracket next to an exhaust. It is a tool of its own in the same `simulation` group, uses the same
mesh and solver, and stores its result for `stress_results` in the same way.

| Parameter | What it is |
|-----------|------------|
| `object` | The solid. |
| `heat` | Heat going in through faces: `[{"faces": ["Face1"], "power_w": 15}]`, in watts, spread evenly over the faces. Negative takes heat out. |
| `heat_generation_w` | Heat made inside the part, in watts, spread evenly over its volume (a resistor, a coil). |
| `convection` | Cooling or heating by a fluid: `[{"faces": ["Face3"], "coefficient": 10, "ambient_c": 25}]`, with the film coefficient in W/(m²·K). Without `faces` it acts on every face that has nothing else on it. |
| `radiation` | Heat radiated to the surroundings: `[{"emissivity": 0.9, "ambient_c": 25}]`, with or without `faces` like convection. |
| `temperatures` | Faces held at temperatures: `[{"faces": ["Face2"], "temperature": 80}]` (a cold plate, a part bolted to a large mass). |
| `insulated_faces` | Faces that exchange no heat, where convection or radiation without `faces` would otherwise act. |
| `ambient_c` | The surroundings' temperature for convection and radiation entries without their own (default 20 °C). |
| `duration_s` | Leave it out for the **steady state** (after a long time). With it, the part **warms up or cools down** from `initial_c` for this long. |
| `initial_c` | Transient: the temperature the whole part starts at (default: `ambient_c`). |
| `target_c` | Transient: a temperature to time: the result says when the hottest point first passes it. |
| `fixed_faces`, `supports`, `symmetry_faces` | Give supports to get the **thermal stress** too: the part expands unevenly and the supports hold it. |
| `report_faces` | Faces to report the mean and extreme temperatures of. |
| `material`, `conductivity_w_m_k`, `specific_heat_j_kg_k`, `density_kg_m3`, `expansion_um_m_k`, `youngs_modulus_gpa`, `poisson_ratio`, `yield_strength_mpa` | The material and overrides, as for `analyze_stress`. |
| `mesh`, `plot`, `view` | As for `analyze_stress`; `plot` is `temperature` (default), `stress` (with supports) or `none`. |

Typical film coefficients: 5 to 10 W/(m²·K) for still air (natural convection), 25 to 100 with a fan, 500
to 5000 for flowing water. Emissivity: about 0.05 for polished metal, 0.8 for anodised aluminium, 0.9 for
paint and most plastics.

The result gives the highest, lowest and mean temperature with their places, and a **heat balance**: what
goes in through the sources, what leaves through each convection, radiation and held-temperature boundary,
and what the part is still storing. In the steady state in and out agree to within 2 %, or a warning says
so.

A transient result adds a `history` (the hottest, coldest and mean temperature over time), `settling`
(how fast the part is still changing, and where the mean is heading) and, with `target_c`, the time at
which it is reached. The time is covered in four stages of growing step length, so the quick start and the
slow end are both resolved.

**The steady state needs somewhere for the heat to go.** Sources without convection, radiation or a held
temperature have no steady state (the part would heat for ever), and the tool says so; give `duration_s`
to see how fast it warms.

**Thermal stress.** With supports, one coupled CalculiX step computes the temperatures and the stress of
the uneven expansion against the supports; the result then has `stress`, `displacement` and `safety` like
a static analysis. The part is taken as free of stress at `initial_c` all over. This is for the steady
state only: with `duration_s`, leave the supports out.

**Material values.** The conductivity and specific heat come from the [material library](materials.md),
which has them for most metals and plastics. Where a row has none (MDF, plywood, some printed and
laminated materials, and the specific heat of rubbers), the tool asks for `conductivity_w_m_k` (and
`specific_heat_j_kg_k` for a transient analysis). Wood's value is across the grain; along it wood
conducts about twice as well.

## In the 3D view

In the web app, the part analysed last is coloured by the result in the 3D view: von Mises stress (or
displacement, with `plot: "displacement"`), or for a modal analysis the motion of the plotted mode, in the
same 12 bands as the plot. A legend at the top left gives the band limits and the maximum, and a ring
with its value marks where the maximum is. The **✕** on the legend turns the colours off (the part gets
its own colour back) and a **Show …** button turns them on again. The colours go away by themselves when
the part changes, since they would no longer fit it; a new analysis brings them back.

The colours are drawn on the analysis mesh, so you can orbit, zoom and cut the part with the section plane
as usual. They live as long as the project is open in the app: after a restart, run the analysis again
(the numbers stay available with `stress_results`).

## How it works

1. The part is exported as BREP to a temporary folder.
2. Gmsh meshes it in second-order (10-node) tetrahedra. The element size follows the part's size and
   its typical wall thickness (twice the volume divided by the area), so thin walls get at least one or
   two elements through them, and curved faces get at least 12 elements around a full circle. If the
   mesh has more nodes than the fineness allows (20 000 coarse, 80 000 medium, 200 000 fine), it is
   meshed again coarser. Every face is a physical group numbered like FreeCAD's `FaceN` (both number
   faces in Open CASCADE's order, as FreeCAD's FEM workbench relies on); the tool checks each face's area
   and centre against the part before it uses them.
3. Loads become nodal forces: a uniform traction on a 6-node triangle is carried by its mid-side nodes,
   a third each (the consistent load vector), and gravity by the tetrahedra's nodes (-1/20 at the corners,
   1/5 at the mid-sides). The supports fix every node of the fixed faces.
4. CalculiX solves the linear static problem (C3D10 elements, isotropic linear elastic material) and
   writes nodal displacements, nodal stresses (extrapolated from the integration points and averaged) and
   the support reaction. Its equation solver runs on one thread: the multi-threaded SPOOLES solver in
   CalculiX 2.21 now and then returns a wrong solution.
   A modal analysis instead adds the density and asks CalculiX for the lowest eigenvalues of the
   stiffness and mass matrices (a `*FREQUENCY` step, solved with ARPACK); its `.dat` file lists the
   frequencies and the effective modal mass, its `.frd` file one displacement block per mode.
5. The results are read in plain Python: peaks, locations, faces, safety factor, the equilibrium check
   (or the frequencies, mode shapes and resonance check) and the plot.

The other analyses change single steps of this:

- **Plasticity** adds `*PLASTIC` to the material and solves two incremental steps, loading and unloading.
  CalculiX's console output is read while it runs, to follow the load-deflection curve and stop at a
  collapse.
- **Assemblies** export the solids as one compound. Gmsh meshes each solid on its own, the faces that lie
  on each other are found from the mesh, and a `*TIE` joins each pair (the smaller face's nodes follow
  the larger face's elements). Each solid gets its element set, material and section.
- **Forced vibration** runs the static analysis and a `*FREQUENCY` step that also writes each mode's
  stresses, and puts the response together in Python.
- **Heat** uses a `*HEAT TRANSFER` step (steady, or transient in fixed increments) with `*DFLUX`, `*FILM`
  and `*RADIATE` on the element faces, or `*COUPLED TEMPERATURE-DISPLACEMENT` for the thermal stress. The
  heat flows through held faces come from the `.dat` file.

The temporary folder is deleted afterwards (set `OPENFILLET_FEM_KEEP=1` to keep it, with the `.geo`,
`.msh`, `.inp`, `.frd` and `.dat` files, for a look in Gmsh or CalculiX GraphiX).

### Installing Gmsh and CalculiX

`analyze_stress` looks for `ccx` and `gmsh` the way FreeCAD does: the `OPENFILLET_CCX` / `OPENFILLET_GMSH`
environment variables, the paths set in FreeCAD's preferences (Preferences > FEM > CalculiX / Gmsh),
FreeCAD's own `bin` folder (the AppImage, the Windows and macOS downloads and conda environments ship
both there), then `PATH`. Without them it stops with instructions:

- conda (FreeCAD from conda-forge): `conda install -c conda-forge calculix gmsh` in FreeCAD's environment;
- the FreeCAD AppImage and the Windows and macOS downloads include both;
- Debian and Ubuntu: `sudo apt install calculix-ccx gmsh`; Fedora: `sudo dnf install calculix-ccx gmsh`;
  Homebrew: `brew install calculix-ccx gmsh`.

## Accuracy

The integration tests compare results with textbook solutions:

| Case | Mesh | Expected | Result |
|------|------|----------|--------|
| Steel cantilever 100 x 10 x 10 mm, 1000 N at the tip: tip deflection F L³ / 3 E I | medium | 1.905 mm | 1.908 mm |
| Same: root bending stress M c / I | medium | 600 MPa | 604 MPa (565 MPa away from the clamp) |
| Aluminium bar 50 x 10 x 10 mm in tension, 5000 N: stress F / A | coarse | 50 MPa | within 10 % |
| 40 mm plate with a 10 mm hole in tension: peak at the hole (Peterson) | medium / fine | 64.6 MPa | 60.6 / 64.2 MPa, on the hole's face |
| PLA shelf under its own weight: tip deflection w L⁴ / 8 E I | medium | | within 10 % |
| Steel cantilever 100 x 10 x 10 mm, first natural frequency 1.875² / 2π √(E I / ρ A L⁴) | coarse / medium / fine | 835.5 Hz | 834.0 / 833.4 / 833.0 Hz (two equal modes) |
| Same: second bending mode (4.694 / 1.875)² f₁ | medium | 5236 Hz (slender beam) | 4998 Hz: shear lowers it in a beam only 10 times longer than thick |
| Same: first torsion mode 1/4L √(G J / ρ I_p) | medium | 7366 Hz | 7408 Hz |
| Same: first axial mode 1/4L √(E / ρ) | medium | 12931 Hz | 12970 Hz |
| Same: effective mass of the first mode | medium | 61.3 % | 61.2 % |

| Slender cantilever 100 x 2 x 2 mm with F L² / E I = 1, `large_deflection`: tip deflection (elastica) | coarse | 30.17 mm down, 5.64 mm back | 30.1 mm down, 5.6 mm back (linear: 33.3 mm down, 0 back) |
| Cast iron bar in tension, 50 MPa: safety factor against fracture, tensile strength / stress | coarse | 5.00 | 5.00; in compression 16.8 (840 / 50) |
| Plate with a hole, `check_convergence` | coarse / medium | converged | peak changes by 0.6 % / 0.1 % |
| L bracket with a sharp inside corner, `check_convergence` | coarse / medium | never converges | peak changes by 5.5 % / 30 %; flagged as a sharp inside corner on both |
| Steel cantilever 100 x 10 x 10 mm (S235, no hardening), 800 N at the tip, `plasticity`: collapse load, plastic moment / lever arm | coarse / medium | 588 N (618 N with the hinge half a thickness from the clamp) | collapses at 620 N / 640 N |
| Same with 500 N: yields at the root and holds | coarse / medium | | plastic strain 0.029 % / 0.036 %, stays bent by 0.010 / 0.017 mm |
| Two bars 100 x 10 x 5 mm bonded into one cantilever, 100 N at the tip: tip deflection of the whole beam | coarse | 0.1905 mm | 0.191 mm (0.758 mm if they could slide) |
| Bimetal strip, steel on aluminium, 100 x 10 x 1 + 1 mm, heated by 50 K: tip deflection (Timoshenko) | medium | 1.00 mm | within 6 % |
| Same two bars: first natural frequency of the whole beam | coarse | 835.5 Hz | within 3 % |
| Steel cantilever 100 x 10 x 10 mm, tip load swinging at its first natural frequency, damping ratio 0.05: amplification, first mode's share / (2 x damping) | coarse | 9.71 | within 4 % |
| Same at twice the natural frequency: amplification | coarse | 0.295 | within 5 % |
| `analyze_heat`: bar 100 x 10 x 10 mm, 50 W/(m·K), 2 W into one end, the other end cooled with 500 W/(m²·K) to 20 °C: end temperatures | coarse | 100.0 and 60.0 °C | 100.0 and 60.0 °C |
| `analyze_heat`: aluminium cube 20 mm at 100 °C cooling in 20 °C air with 50 W/(m²·K): mean temperature after one time constant (80.6 s; lumped mass) | coarse | 49.4 °C | 49.9 °C (the time steps make it 0.5 K late) |
| `analyze_heat`: the same cube making 1 W and radiating it to 20 °C, emissivity 0.8 (Stefan-Boltzmann) | coarse | 185.2 °C | 185.2 °C |
| `analyze_heat`: steel bar held between its ends and 100 K warmer: thermal stress E α ΔT | coarse | 252 MPa, compression | 252 MPa |

Deflections converge quickly with 10-node elements; peak stresses at fillets, holes and notches need a
finer mesh. When a number decides something, run the analysis with `check_convergence: true`: if the
peak changes by more than a few percent, the mesh is not fine enough there (or the peak is a
singularity, see below).

## Programs and licences

OpenFillet is MIT-licensed and needs only Python's standard library. The analysis runs two programs that
are installed separately. OpenFillet starts them as programs and exchanges files with them; it does not
link to them, import them or ship them. Under the usual reading of the GPL (separate programs that
exchange data at arm's length are not one combined work) their licences therefore do not extend to
OpenFillet, to a product built on it or to your parts. If you redistribute the programs themselves (in
an installer or a container image), their licences apply to that copy: pass on the licence text and
offer the source. This is a description of how the pieces fit together, not legal advice.

| Program | What for | Licence |
|---------|----------|---------|
| [CalculiX](https://www.calculix.de) (`ccx`) | The solver: static, plastic, frequency, buckling and heat transfer steps | GPL-2.0-or-later |
| [Gmsh](https://gmsh.info) | Meshing the BREP geometry in tetrahedra | GPL-2.0-or-later, with an exception for linking some libraries |
| SPOOLES, ARPACK (inside `ccx`) | Equation and eigenvalue solvers | Public domain; BSD-3-Clause |

Both are what FreeCAD's FEM workbench uses, so a FreeCAD installation usually has them already. The
loads, the yield and collapse checks, the forced vibration, the heat balance, the fatigue and fracture
checks and the plots are OpenFillet's own code, in plain Python.

Other open-source solvers were considered and not used. Elmer (GPL-2.0-or-later) and Code_Aster
(GPL-3.0) cover the same ground with a heavier installation. FrontISTR and MYSTRAN are MIT-licensed, but
are not packaged with FreeCAD and would add a second solver to install and test. OpenRadioss (AGPL-3.0)
is for crash and impact. Of the meshers, Netgen (LGPL-2.1) would also do; TetGen (AGPL-3.0) has the most
restrictive terms. Python libraries such as scikit-fem and SfePy (BSD-3-Clause) need NumPy and SciPy,
which OpenFillet does not depend on. Machine-learned surrogate models were not used either: none is
trustworthy for arbitrary CAD geometry, and a solver that takes seconds on a coarse mesh leaves little
to gain.

## Limits

- **Elastic material unless you ask.** Without `plasticity`, stress is proportional to strain however
  high it gets. A static analysis's safety factor against yield says nothing about buckling of thin
  walls or slender columns; `analysis: "buckling"` gives linear buckling factors, but not post-buckling
  behaviour or how sensitive the part is to imperfections, which can buckle it at a fraction of the
  linear load.
- **Plasticity is a simple model.** Von Mises yielding with isotropic hardening, the same in tension and
  compression, at small strains: fine for ductile metals loaded once. It does not model creep, the
  softening and necking before a metal tears (a warning comes from 5 % plastic strain), loads that
  reverse and yield again (kinematic hardening, ratcheting), or plastics, whose yielding depends on time,
  temperature and pressure. The collapse load depends on the yield strength you give; real material is
  usually stronger than its guaranteed minimum. For one solid only.
- **Fatigue is an estimate.** The stress-life method with endurance limits estimated from the tensile
  strength is a first check, with a scatter of a factor of ten in life. Every stress is taken to cycle in
  step with one load; loads that vary out of step, low-cycle fatigue with yielding, welds, corrosion,
  fretting and the layers of printed parts are not covered, and plastics need their endurance limit from
  a data sheet. For loads of several sizes (Miner's rule), other mean stress criteria and the notch
  factors of a shaft worked out by hand, use [`fatigue_check`](engineering.md#fatigue-fatigue_check).
- **Brittle materials.** The fracture check compares principal stresses with typical strengths. It does
  not know about flaws, casting skin or the size effect, which decide the real strength of brittle
  parts. Only grey cast iron has strengths in the built-in table.
- **Large deflections.** Loads keep their direction (no follower pressure), buckling is not found
  unless something disturbs the part, and `temperatures`, modal and buckling analyses stay linear.
- **Isotropic material.** 3D-printed parts are weaker between layers, and wood is much weaker and softer
  across the grain; the analysis uses the solid material's values (along the grain for wood). Keep a
  larger safety factor for them.
- **Assemblies are bonded; there is no contact.** Several solids are joined rigidly over the faces that
  lie on each other. Parts that slide, lift off or press on each other, bolt preload, press fits and
  friction are not modelled: a bolted or clamped joint is less stiff and less strong than the bond.
  Parts must touch face on face (not along an edge only, and not overlapping). `plasticity`, `fatigue`,
  `temperatures`, `analyze_heat` and the 3D view's colours are for one solid. The stress at the edge of
  a bonded face depends on the mesh, like at a fixed face.
- **Supports.** Faces are held (in all or some directions), moved by a set amount, on a symmetry plane
  or on linear springs. Bolt preload, contact and springs that stiffen or only push (a part lifting off a
  floor) are not offered; a fixed face is stiffer than a real support. A spring's direction does not
  turn with the part (fine for small deflections). Springs cannot share faces with fixed faces or other
  springs. An inclined symmetry plane's reaction is not reported, and the equilibrium check is skipped.
- **Loads on faces only.** Forces are spread evenly over the faces (or as a bearing load, torque, moment
  or remote load); concentrated loads on a point or an edge are not offered (they would give infinite
  stress anyway). Moments and remote loads treat the faces as joined to a rigid bracket, which stiffens
  them: stresses right at their edges are higher than with a real, flexible bracket. A moment on faces
  that lie along a line (a single edge's width) is refused.
- **Temperature.** In `analyze_stress`, `temperature_change` heats the whole part evenly and
  `temperatures` gives the steady field between faces held at set temperatures; neither goes with the
  other, nor with modal, buckling or harmonic analyses. Heat sources, convection, radiation and warming
  over time are in `analyze_heat`.
- **Heat transfer is conduction in one solid.** `analyze_heat` takes film coefficients and emissivities
  as given: it does not compute the air flow that sets them, and they are the largest uncertainty
  (natural convection is known to within some tens of percent at best). Radiation goes to surroundings
  at one temperature; faces that see each other (fins facing fins, cavities) exchange less than that,
  and a note says so. Material properties do not change with temperature, there is no melting or other
  phase change, and no contact resistance to neighbouring parts (hold a face at a temperature or put a
  film coefficient on it instead). The thermal stress is for the steady state. Transient results come
  from 48 time steps over the duration: a change much faster than a step is smoothed.
- **Buckling is linear.** The factor assumes a perfect part and elastic material; post-buckling,
  imperfection sensitivity and plastic collapse are not modelled.
- **Refinement.** `refine_faces`, `refine_edges` and `refine_points` share one `refine_factor`; a point
  far from the part refines nothing. Very fine refinement can exceed the node limit.
- **Singularities.** Sharp re-entrant corners and the edges of fixed faces have stresses that grow with
  every mesh refinement; the value there depends on the mesh, not on the part. Round the corner (a real
  part always has some radius) or read the stress a little away from it. The result flags a peak at a
  fixed face or at a sharp inside edge between two faces (from 30 degrees between their normals); it
  does not flag the edges of loaded faces or a sharp point such as the tip of a cone.
- **The convergence check** compares two meshes only: a change within 5 % is strong evidence, not proof.
- **Mesh sensitivity.** Results come from a mesh of tetrahedra; very small features (text, tiny fillets)
  make the mesh large and slow or exceed the node limit, so remove details that carry no load before you
  analyse.
- **Modal: no prestress.** The frequencies and shapes are those of the unloaded, undamped part; how
  loads or bolt preload shift the frequencies is not computed. Fixed faces make the part stiffer than
  real supports, so real natural frequencies are usually somewhat lower: keep a margin.
- **Forced vibration is linear and steady.** `analysis: "harmonic"` gives the steady response to a sine
  at one frequency, with one damping ratio for all modes. Near a resonance the result is only as good as
  that damping ratio, which is rarely known to better than a factor of two, and the frequency itself is
  off by as much as the modal analysis is. All loads swing in step (no phase between them), and shocks,
  random vibration (PSD), start-up transients and rotating unbalance as a turning force are not offered.
  Modes above those computed are included statically, so ask for more `modes` when the excitation is
  near the highest one.
- **The 3D view's colours** show the last analysis of the project while it is open in the web app; the
  CLI, MCP server and FreeCAD add-on get the plot image only.
- **A check, not a certification.** Use it to compare designs and find weak spots early. Parts whose
  failure can hurt someone need proper engineering analysis, standards and testing.

## Where the code is

- `openfillet/tools/fem_tools.py`: the `analyze_stress` and `stress_results` tools (FreeCAD side:
  solid, faces, material, finding the programs, storing results).
- `openfillet/tools/fem.py`: everything between the programs, in plain Python (Gmsh script and mesh
  reader, loads, CalculiX input, result files, summary).
- `openfillet/tools/fem_more.py`: moments and remote loads, springs, inclined symmetry planes and face
  temperatures (plain Python; hooked into `fem.py`). Tests: `tests/test_fem_more.py` and
  `tests/freecad/test_fem_more_freecad.py`.
- `openfillet/tools/fem_checks.py`: the fatigue check, the fracture criterion for brittle materials and
  the convergence verdict (plain Python). The large-deflection step and the search for sharp inside
  corners are in `fem.py`. Tests: `tests/test_fem_checks.py` and
  `tests/freecad/test_fem_checks_freecad.py`.
- `openfillet/tools/fem_plastic.py`: yielding (the hardening curve, the loading and unloading steps, the
  load-deflection curve and the collapse check). Tests: `tests/test_fem_plastic.py` and
  `tests/freecad/test_fem_plastic_freecad.py`.
- `openfillet/tools/fem_assembly.py`: several solids as one (face names per object, finding the faces that
  touch, the ties, the summary per part). Tests: `tests/test_fem_assembly.py` and
  `tests/freecad/test_fem_assembly_freecad.py`.
- `openfillet/tools/fem_harmonic.py`: forced vibration by modal superposition. Tests:
  `tests/test_fem_harmonic.py` and `tests/freecad/test_fem_harmonic_freecad.py`.
- `openfillet/tools/fem_heat.py` (the heat transfer deck, heat flows, history and settling, in plain
  Python) and `openfillet/tools/fem_heat_tools.py` (the `analyze_heat` tool). Tests:
  `tests/test_fem_heat.py` and `tests/freecad/test_fem_heat_freecad.py`.
- `openfillet/scene/fem_plot.py`: the plot (coloured mesh, legend and marker), drawn by the software
  renderer in `openfillet/scene/raster.py`, and the coloured mesh for the web app's 3D view
  (`view_payload`, served at `GET /api/projects/<id>/results` and drawn by `openfillet/web/static/viewer.js`).
- Tests: `tests/test_fem.py` (no FreeCAD; the end-to-end tests run when Gmsh and CalculiX are on `PATH`),
  `tests/freecad/test_fem_freecad.py` (real parts against the analytic solutions above) and
  `tests/test_web_viewer.py` (the colours, legend and marker in Chromium).
