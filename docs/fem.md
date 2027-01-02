# Stress analysis (FEA)

`analyze_stress` answers "will this part hold?". It runs a **linear static finite element analysis** of one
solid: you say which faces are held and which carry loads, and it reports the highest stress and where it
is, how far the part bends, and the safety factor against yielding. A colour plot of the stress comes
with the result, so the copilot (with a vision model) and you can see where the part is loaded.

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
([Large deflections](#large-deflections)). With `plasticity` it goes **beyond yield**: how far does the
yielding spread, and what stays bent after an overload ([Beyond yield](#beyond-yield-plasticity))? With
`inertia_relief` it analyses a **part in motion** that nothing holds, such as a link of a mechanism
under its joint forces ([Moving parts](#moving-parts-inertia-relief)).

In the web app the result also colours the part in the 3D view (see [In the 3D view](#in-the-3d-view)).

Related analyses, each with its own guide: several parts together, bonded or in contact
([`analyze_assembly_stress`](fem-assembly.md)); the response to shaking, a shock or a drop
([`analyze_vibration`](vibration.md)); how hot a part gets, with heat sources, cooling by air and
radiation, and over time ([`analyze_heat`](heat.md)), whose temperatures `heat_analysis` turns into thermal
stress here; and where material can be removed from a part ([`optimize_topology`](topology.md)).
[Simulation](simulation.md) says which analysis answers which question, flow and motion included.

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
- *"The stress at the notch is twice the yield strength. Does the hook just yield there, or bend open?
  And how much stays bent after the overload?"*
- *"Take the joint forces on the connecting rod from the motion simulation and check its stress."*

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
| `object` | The solid to analyse: a Part feature, a PartDesign Body, a fused part. One solid only; fuse touching parts first, or analyse several parts together with [`analyze_assembly_stress`](fem-assembly.md). |
| `fixed_faces` | Faces held completely (no movement): where the part is bolted, clamped, welded or resting on its support. |
| `supports` | Faces held in some directions only and free to slide in the others: `[{"faces": ["Face1"], "fix": ["z"]}]` for a foot resting on a floor. |
| `symmetry_faces` | Flat faces on a plane of symmetry: analyse half (or a quarter) of a symmetric part and load. Held normal to the face, free along it. A plane at any angle works (held by an equation per node). |
| `springs` | Elastic supports: `[{"faces": ["Face1"], "stiffness": 2000}]` (N/mm in total) or `"modulus": 0.5` (N/mm³, a foundation's stiffness per mm² of face), along the faces' normal (default) or `"direction": ["x", "y", "z"]`. |
| `displacements` | Faces moved by a given amount, e.g. `[{"faces": ["Face4"], "z": -2}]` for a snap-fit hook pushed 2 mm. A direction left out is free; `0` holds it. `support_reactions_n` gives the force it takes. |
| `loads` | A list of loads, each on one or more faces: `force` in N, spread evenly over the faces, along `direction` (global axes, e.g. `[0, 0, -1]` for down) or, without a direction, pushing into the faces; or `pressure` in MPa pushing into the faces (negative pulls; 1 bar = 0.1 MPa); or `torque` in N·m about `axis` (and `point`); `bearing: true` with a force and direction spreads it like a pin in a hole; or `moment` in N·m (a vector); or `force` and `direction` with a `point` away from the faces (a remote load, through a rigid bracket). |
| `gravity` | `true` adds the part's own weight along -Z (needs a density). |
| `gravity_direction` | The direction gravity pulls in, in the document's axes, when it is not -Z: e.g. `[0, -1, 0]`. Only the direction counts (the size is 9.81 m/s²); giving it adds the weight like `gravity: true`. |
| `inertia_relief` | `true` analyses the part as free to move: no supports, its own inertia balances the loads (see [Moving parts](#moving-parts-inertia-relief)). Static only; needs a density. |
| `rotation` | `{"rpm": 6000, "axis": [0, 0, 1], "point": [0, 0, 0]}`: the centrifugal load of a spinning part (needs a density). |
| `temperature_change` | Heat (+) or cool (-) the whole part by this many kelvin from 20 °C: thermal stress where the supports stop it expanding (needs the material's thermal expansion, or `expansion_um_m_k`). |
| `temperatures` | Faces held at temperatures, e.g. `[{"faces": ["Face1"], "temperature": 120}, {"faces": ["Face2"], "temperature": 20}]`: the part conducts heat between them (steady state) and the thermal stress follows. Not with `temperature_change`. |
| `heat_analysis` | `true`: the thermal stress of the part's last steady [`analyze_heat`](heat.md) result, with its heat sources, convection and radiation. Not with `temperatures` or `temperature_change`. |
| `refine_faces`, `refine_factor` | Mesh these faces finer (default 3 times smaller elements, growing back over a few elements): closer stresses at a fillet or hole without a fine mesh everywhere. |
| `refine_edges`, `refine_points` | Mesh finer around edges (`["Edge5"]`: an inside corner, a weld toe) or points (`[[x, y, z]]` in mm), with the same `refine_factor`. |
| `report_faces` | Faces to report the highest stress, safety factor and displacement on (`faces` in the result): a weld, a bolt seat. |
| `material` | Optional material for this analysis, instead of the one assigned with `set_material`. |
| `youngs_modulus_gpa`, `poisson_ratio`, `yield_strength_mpa` | Optional overrides, for materials without these values or custom ones. |
| `tensile_strength_mpa`, `compressive_strength_mpa` | Optional strengths: the tensile strength for the fatigue check, and both for the safety factor of a brittle material (one without a yield strength). |
| `fatigue` | Check fatigue under the loads repeated as cycles: `{"stress_ratio": 0, "cycles": 1000000}`, with optional `surface`, `endurance_limit_mpa` and `factor` (see [Fatigue](#fatigue)). Static only. |
| `check_convergence` | `true` solves again with elements 1.5 times smaller and reports how much the peak stress and the displacement changed (see [Mesh convergence](#mesh-convergence)). Static only; slower. |
| `large_deflection` | `true` includes large deflections (geometric nonlinearity; see [Large deflections](#large-deflections)). Static only; slower. |
| `plasticity` | `true` lets the material yield (see [Beyond yield](#beyond-yield-plasticity)). Static only; needs a yield strength; much slower. |
| `unload` | With `plasticity`: `true` takes the loads away again and reports what stays (`plasticity.permanent`). |
| `hardening_curve`, `tangent_modulus_gpa` | With `plasticity`, optional: better data on what the material does past its yield strength than the straight line to its tensile strength (see [Beyond yield](#beyond-yield-plasticity)). One of the two. |
| `elongation_percent` | Optional elongation at break in percent, for the hardening curve of `plasticity` (materials without one in the [library](materials.md#the-material-library)). |
| `mesh` | `coarse` (seconds), `medium` (default) or `fine` (closer stresses at fillets and holes; up to a few minutes). |
| `plot` | `stress` (default), `displacement`, `temperature` (with `temperatures` or `heat_analysis`), `plastic_strain` (with `plasticity`) or `none`. |
| `view` | The plot's camera: `iso` (default), `front`, `back`, `top`, `bottom`, `left`, `right`. |
| `analysis` | `static` (default: stresses under the loads), `modal` (natural frequencies; no loads needed) or `buckling` (how many times the loads would buckle the part). |
| `modes` | Modal and buckling: how many modes, lowest first (default 6 for modal, 4 for buckling, at most 20). |
| `excitation_hz` | Modal: a frequency the part is shaken at, to check for resonance: a motor's speed in revolutions per second (3000 rpm = 50 Hz), mains hum (50 or 60 Hz, or twice that), a fan's blade-pass frequency. |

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
On an edge two supports share, each direction of a node's reaction counts for the support that holds the
node in that direction (a fixed face before the others), so the supports' forces add up to the total. The total reaction then also holds the force that moves the faces, so
it is not checked against the other loads (no `equilibrium_error_percent`).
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
- **The temperatures of a heat analysis** (`heat_analysis: true`) do the same for a part that is heated
  and cooled in other ways: run [`analyze_heat`](heat.md) first (steady state: heat sources, convection,
  radiation, held faces), then `analyze_stress` with the supports. It solves those heat conditions again
  on its own mesh in one step with the stress, so the two meshes need not match; the part is stress-free
  at 20 °C. It is refused when the part has changed since the heat analysis, or when that was a
  transient one.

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
  "strengthen the part", not "it fails at this load times the factor". To keep the factor a part has to reach,
  and have the part changed until it does, see [design requirements](requirements.md).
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
  or `heat_analysis` (use `temperature_change`), nor with modal or buckling analyses.

## Beyond yield (plasticity)

A linear analysis lets the stress rise without limit. A ductile material does not: where the stress
reaches the yield strength it yields, the stress levels off, and the load moves to the material around
it. So a linear peak above yield can mean very different things: a notch that yields in a spot the size
of a pinhead and holds for ever, or a section that yields right through and folds. `plasticity: true`
tells them apart.

```json
{"object": "Plate", "fixed_faces": ["Face1"], "material": "S235", "mesh": "coarse",
 "loads": [{"faces": ["Face2"], "force": 30000, "direction": [1, 0, 0]}],
 "plasticity": true, "unload": true, "plot": "plastic_strain"}
```

```json
{
  "summary": "Plate: max von Mises stress 236.1 MPa at Face7, max displacement 0.07674 mm. Plastic analysis: local yielding at Face7: 1.15 % of the volume has yielded, held by the elastic material around it; the part carries the load with a small permanent deformation there (largest plastic strain 0.275 %). After unloading 0.002614 mm of deformation stays, with residual stress up to 236.1 MPa.",
  "plasticity": {
    "yielded": true, "state": "local", "verdict": "local yielding at Face7: 1.15 % of the volume has yielded, ...",
    "max_plastic_strain_percent": 0.275, "location_mm": [49.993, 15.0, 2.596], "faces": ["Face7"],
    "yielded_volume_percent": 1.15, "first_yield_load_factor": 0.496, "deflection_ratio": 1.02,
    "elongation_at_break_percent": 26.0,
    "hardening": "rises in a straight line from the yield strength (235 MPa) to the tensile strength (360 MPa) at the elongation at break (26 %), flat beyond",
    "linear": {"max_von_mises_mpa": 473.8, "max_displacement_mm": 0.07555},
    "permanent": {"max_displacement_mm": 0.002614, "location_mm": [51.294, 24.83, 2.235], "faces": ["Face7"],
                  "vector_mm": [0.002604, -0.0002146, 8.921e-05], "max_residual_stress_mpa": 236.1,
                  "residual_stress_at": {"location_mm": [49.351, 24.958, 3.644], "faces": ["Face7"]}}
  },
  "safety": {"yield_strength_mpa": 235.0, "safety_factor": null, "note": "the part yields: a safety factor against yield does not apply. ..."}
}
```

(A 40 mm wide, 5 mm thick steel plate with a 10 mm hole, pulled with 30 kN: 200 MPa in the section through
the hole, 474 MPa at the hole's edge by the linear analysis.)

**How it runs.** The linear analysis comes first. When its highest stress is below 95 % of the yield
strength, nothing yields, no plastic solution is needed, and the result says "no yielding: the linear
result stands" with the usual safety factor. Otherwise the static step is solved again with CalculiX's
`*PLASTIC`: von Mises yielding with isotropic hardening, the loads going on together in increments.

**The verdict** (`plasticity.state` and, in words, `plasticity.verdict`):

| `state` | Meaning | How it is decided |
|---|---|---|
| `none` | No yielding: the linear result stands. | No integration point has plastic strain. |
| `local` | Yields in a spot (a notch, a hole's edge), held by the elastic material around it. The part carries the load; a small permanent deformation stays there. | The part gives less than 1.1 times as much as an elastic one. |
| `spread` | The yielding has spread, with a clear permanent deformation, but the part still carries the load. | It gives 1.1 to 2 times as much as an elastic one. |
| `through` | Yields through a section: the part is at or past its plastic limit and deforms as a whole. | It gives at least twice as much as an elastic one (the "twice elastic slope" limit of pressure-vessel codes). |
| `tears` | The plastic strain somewhere is beyond the material's elongation at break. | Peak plastic strain against `elongation_percent`. |

"Gives" is the work of the loads on the part's displacement, plastic solution over linear
(`deflection_ratio`). A part loaded by moved faces alone (`displacements`: a clip pushed a set
distance) has no load to compare, so there the force the moved faces meet is compared instead: the
result has `force_ratio`, the plastic solution's force over the elastic one's, and 1 / 1.1 and 1 / 2 are
the same limits. With forces and moved faces together neither works: the yielding is then called local
below 10 % of the volume and spread above, and a note says so.

Also in `plasticity`:

- `max_plastic_strain_percent`, with its location and faces: the largest equivalent plastic strain.
  0.2 % is the strain at which a yield strength is conventionally measured, so values around that are
  "just yielded".
- `yielded_volume_percent`: the share of the material that has yielded.
- `first_yield_load_factor`: the share of the loads at which yielding starts, by the linear analysis
  (the linear safety factor). The top-level `safety` has no safety factor once the part yields: the
  stress stays at the yield strength whatever the load, so "safety factor 0.5 against yield" would say
  nothing.
- With `report_faces`, each face's row has its largest plastic strain (`max_plastic_strain_percent`) in
  place of a safety factor.
- `linear`: the linear analysis's peak stress and displacement, for comparison. The top-level `stress`
  and `displacement` are those of the plastic solution under the full loads.
- `permanent` (with `unload`): the loads are taken away in a second step, and what is left is the
  permanent deformation (`max_displacement_mm`, where, and its vector) and the highest residual stress.
  A spot that yielded in tension is squeezed by the elastic material around it when the load goes, so
  residual stresses near the yield strength at a notch are normal.

`plot: "plastic_strain"` colours the part by the plastic strain in percent.

**The hardening curve** comes from three data-sheet numbers: it runs in a straight line from the yield
strength (no plastic strain) to the tensile strength at the elongation at break, and is flat beyond.
A real curve rises faster at first, so the straight line yields a little more than the real material.
The metals of the [material library](materials.md#the-material-library) have all three;
`tensile_strength_mpa` and `elongation_percent` override them. Without a tensile strength above the
yield strength or without an elongation (plastics: their yield strength is the top of their curve) the
material is
taken as not hardening at all, with a nominal slope of E/10000 that keeps the equations solvable, and
the result says so. With `large_deflection` the curve is converted to true stress and logarithmic
strain, as CalculiX then expects: its end point becomes tensile strength × (1 + A) at ln(1 + A).

Better data replace that straight line:

- `hardening_curve`: the points of a tensile test, `[true stress in MPa, plastic strain as a fraction]`,
  from the yield strength at a plastic strain of 0 on, e.g. `[[235, 0], [335, 0.05], [400, 0.2]]`. The
  plastic strain is the total strain minus stress / Young's modulus. The curve is used as given and is
  flat beyond its last point; its first point is the yield strength of the analysis, also when the
  material's own differs (the result says so).
- `tangent_modulus_gpa`: the slope of the stress-strain curve after yield, up to the tensile strength.
  About 1 % of Young's modulus is usual for structural steel; 0 means no hardening, the cautious choice.

The elongation at break keeps its other job with both: a plastic strain beyond it gives the verdict `tears`.

**When the part cannot carry the load** the solver stops finding equilibrium, and the tool reports
"plastic collapse: the solution stopped converging at 90 % of the loads", with that share as the
estimated collapse load. A bar pulled beyond its tensile strength does this exactly. A part in bending
with some hardening often still converges, with an enormous displacement: the verdict is then `through`
or `tears`, and means the same.

**What it costs.** A plastic solution solves the part again for every correction of every load
increment: 20 to 30 times the linear solve for the plate above with `unload` (coarse, 5100 nodes:
0.6 s linear, 14 s plastic; medium, 11 100 nodes: 1.8 s and 52 s, on four cores). Its time limit is
three times the linear one. Use `mesh: "coarse"` with `refine_faces` where the stress peaks, and
`symmetry_faces` for a symmetric part.

Not with `fatigue`, `check_convergence`, `temperature_change`, `temperatures`, `heat_analysis`,
`inertia_relief`, or a
modal or buckling analysis; `unload` not with `displacements` that move faces. Brittle materials (no
yield strength) are refused: they crack instead of yielding.

## Moving parts (inertia relief)

A static analysis needs supports, and a moving part has none. The connecting rod of an engine, the arm
of a robot or a lever swinging on a pin is pushed by its joints, and the forces do not cancel: what
balances them is the part's own inertia. Fixing one joint's face instead puts that joint's force in
the wrong place and adds a clamp that is not there.

`inertia_relief: true` analyses the part as it is: free. Give the loads on it and no supports.

```json
{"object": "Link", "inertia_relief": true, "material": "S235",
 "loads": [{"faces": ["Face1"], "force": 1550, "direction": [-1, 0, 0]}],
 "rotation": {"rpm": 3000, "axis": [0, 0, 1]}, "gravity_direction": [0, -1, 0]}
```

```json
{
  "summary": "Link: max von Mises stress 15.5 MPa at Face1, Face3, max displacement 0.006152 mm, safety factor 15.2 against yield (235 MPa). Free part (inertia relief): the loads accelerate it at 9873 m/s^2 and 0 rad/s^2, and its inertia balances them.",
  "inertia_relief": {
    "mass_kg": 0.157, "centre_of_mass_mm": [100.0, 5.0, 5.0],
    "net_force_n": [-1550.0, -1.54, 0.0], "net_moment_n_m": [0.0, 0.0, 0.0],
    "acceleration_m_s2": [-9873.0, -9.81, 0.0], "angular_acceleration_rad_s2": [0.0, 0.0, 0.0],
    "about": "the centre of mass; the net force and moment are those of all the loads given, with the centrifugal forces of a rotation",
    "displacement_reference": "displacements are those of the part's deformation alone: its movement as a rigid body (mass-weighted mean displacement and rotation) is taken out",
    "restraint_reaction_n": 3.7e-07, "restraint_reaction_percent": 2e-08
  },
  "supports": ["none: a free part, its inertia balances the loads (inertia relief)"],
  "loads": ["1550 N along [-1, 0, 0] on Face1", "gravity (self-weight) along [0, -1, 0]",
            "rotation 3000 rpm about [0, 0, 1] through [100, 5, 5]"]
}
```

(A 200 x 10 x 10 mm steel link swung at 3000 rpm about a pin at one end: the pin pulls with
m ω² L / 2 = 1550 N, and the stress at the pin is ρ ω² L² / 2 = 15.5 MPa.)

**What it does.** From all the loads given it finds the acceleration they give the part as a rigid
body: a = F / m for the centre of mass, and α = I⁻¹ M for the angular acceleration, with F the sum of the
loads, M their moment about the centre of mass, and the mass m, the centre of mass and the inertia
tensor I taken from the mesh and the material's density. It then adds the inertia force
−ρ (a + α × r) to every bit of the part (r from the centre of mass), after which the loads are in
balance, and solves. With `rotation` the part also spins at ω, which adds the centrifugal force: the
whole inertia load is that of the acceleration field

    a(r) = a + α × r + ω × (ω × r)

A part spun about an axis that is not one of its principal axes is out of balance: its centrifugal forces
have a moment of their own, which is counted, so that α follows Euler's equation I α = M − ω × (I ω).
`net_moment_n_m` includes that moment.

The six movements a free part can make without deforming (three shifts, three turns) are stopped by
holding three nodes in six directions in total, which adds no stress when the loads are in balance. The
force at those nodes is the check: `restraint_reaction_n` should be nothing (it is below a millionth of
the loads in the tests), and an analysis where it exceeds 0.1 % of the loads is refused.

**Reading the result.**

- `acceleration_m_s2` and `angular_acceleration_rad_s2` are what the loads do to the part. Compare them
  with the motion you expect: if the simulation says the link accelerates at 40 m/s² and this says
  9000, a load is missing or has the wrong sign.
- Displacements are those of the deformation alone. A free part's position is arbitrary, so its
  movement as a rigid body (the mass-weighted mean displacement and rotation) is taken out; what is
  left does not depend on which nodes were held.
- **Gravity alone causes no stress** in a free part: it falls, and every bit of it falls alike. With
  `gravity` or `gravity_direction` the weight is part of the loads and of the acceleration, and
  cancels in the stress. Give it anyway when the joint forces were computed with gravity, so that the
  acceleration comes out right.
- **`rotation` spins the part about its centre of mass**, whatever `point` says: where the axis is
  follows from the forces. A link turning about a pin at its end is held on that circle by the pin's
  force, which belongs in `loads` (as in the example); with it the centre of mass gets its centripetal
  acceleration, and the stress is that of a bar spinning about its end.
- The mass comes from the mesh and the density. Check `mass_kg` against `mass_properties`.

**From a motion simulation.** The state of a body at one instant of a motion simulation
(`simulate_dynamics`) goes in like this:

| From the simulation | Here |
|---|---|
| The force of each joint on the body, and where it acts | A load on the joint's faces: `force` and `direction` with `point` (a remote load, so a force off the faces' centre brings its moment along) |
| A joint's or motor's torque on the body | A load on the joint's faces with `moment: [Mx, My, Mz]` in N·m |
| The body's angular velocity | `rotation`: its size in rpm and its direction as `axis` (`point` is not needed: the centre of mass) |
| Gravity | `gravity: true` when it pulls along the document's -Z, otherwise `gravity_direction` |
| | `inertia_relief: true`, and no supports |

The body's linear and angular acceleration are not inputs: they follow from the loads, and the result
reports them, to compare with the simulation's.

All vectors must be in the axes of the part as it stands in the document: `analyze_stress` meshes the
part in its document position, not where the simulation has moved it. That is why `gravity_direction`
exists. `gravity: true` pulls along the document's -Z, which is right for a part analysed in the position
it is drawn in. For a body that the simulation has turned, gravity seen from the part points elsewhere,
and `gravity_direction` gives it (only its direction counts; the size is always 9.81 m/s²).

Works with `fatigue`, `check_convergence`, `report_faces` and the mesh options. Not with any support
(`fixed_faces`, `supports`, `symmetry_faces`, `displacements`, `springs`), `large_deflection`,
`plasticity`, `temperature_change`, `temperatures`, `heat_analysis`, or a modal or buckling analysis.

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
  (mode 1 without one). For how far the part moves and how high its stress gets when it is shaken, hit
  by a shock or dropped, use [`analyze_vibration`](vibration.md): it adds damping and the size of the
  excitation to these modes.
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

Every analysis is also kept as a study under **Simulations** in the app's sidebar: **Show** brings its
colours back, and **Rerun** (or **Rerun stale** after the part changed) runs it again with the same loads
and supports and puts the old and new numbers side by side: *safety factor 2.1 → 1.6*. The copilot has
the same list as `simulation_studies`. See [Simulation in the app](simulation-app.md).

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

### Programs and licences

OpenFillet is MIT-licensed. The analysis runs two programs that are installed separately. OpenFillet
starts them as programs and exchanges files with them; it does not link to them, import them or ship them.

| Program | What for | Licence |
|---------|----------|---------|
| [CalculiX](https://www.dhondt.de) (`ccx`) | The solver: static, plastic, frequency, buckling and heat transfer steps | GNU GPL, version 2 |
| [Gmsh](https://gmsh.info) | Meshing the part with tetrahedra | GNU GPL, version 2 or later, with an exception for combining it with Netgen, METIS, OpenCASCADE and ParaView |
| SPOOLES, ARPACK (used by `ccx`) | Equation and eigenvalue solvers | Public domain; BSD 3-Clause |

If you redistribute these programs yourself (in an installer or a container image), their licences apply to
that copy. This describes how the pieces fit together and is not legal advice.

The reading of the results, the verdicts, the response to vibration, the fatigue check and the plots are
OpenFillet's own code, in plain Python.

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
| S235 bar pulled to 300 MPa, `plasticity` (yield 235, tensile 360 MPa, elongation 26 %): plastic strain (σ − Re) / H with H = (Rm − Re) / (A − Rm / E) | coarse | 13.43 %, end moves 6.787 mm | 13.4 %, 6.787 mm |
| Same, `unload`: permanent elongation = plastic strain × length, no residual stress | coarse | 6.716 mm, 0 MPa | 6.715 mm, 0.000001 MPa |
| Same bar asked for 400 MPa: collapse at tensile strength / stress | coarse | 90 % of the load | "stopped converging at 90 % of the loads" |
| Same bar stretched 1 % by a moved face: plastic strain (ε − Re / E) / (1 + H / E), stress Re + H ε_p, force = stress × area | coarse | 0.886 %, 239.3 MPa, 23 929 N | 0.886 %, 239.3 MPa, 23 930 N; "yields through a section", 11.4 % of the elastic force |
| Same at 300 MPa with `large_deflection` (true-stress curve): stretch 1.110 | coarse | 5.50 mm, plastic strain 10.29 % | 5.37 mm, 10.2 % (load steps of 5 %) |
| The same bar with `tangent_modulus_gpa` 2.1: plastic strain (σ − Re) (E − Et) / (E Et) | coarse | 3.06 % | within 1 % |
| The same bar at 285 MPa with `hardening_curve` [[235, 0], [335, 0.05], [400, 0.2]]: half way up its first piece | coarse | 2.5 % | within 1 % |
| Beam in pure bending at 1.4 M_y, no hardening (M_y = Re b h² / 6): curvature κ_y / √(3 − 2 M / M_y), elastic core √(3 − 2 M / M_y) of the depth | medium | deflection 2.315 mm, 30.8 % of the volume yielded, 0.806 mm stays after unloading | 2.296 mm, 30.6 %, 0.777 mm |
| Same at 0.85 M_y and at 1.6 M_y (plastic moment 1.5 M_y) | coarse / medium | no yielding; folds | "no yielding"; "tears" with 934 mm of deflection |
| Plate 100 x 40 x 5 mm with a 10 mm hole, 30 kN (200 MPa in the net section, 474 MPa linear peak): plastic strain at the hole between Glinka's and Neuber's notch estimates | coarse | 0.18 % to 0.36 % | 0.275 % on the hole's face; 1.15 % of the volume yielded; "local yielding" |
| Free steel bar 100 x 10 x 10 mm pushed by 1000 N at one end, `inertia_relief`: acceleration F / m, stress F / A at the pushed end, F / 2A at mid-length | coarse | 12 739 m/s², 10 MPa, 5 MPa | 12 740 m/s², 10.0 MPa, 5.00 MPa |
| Free beam 200 x 10 x 10 mm, 200 N across at each end (P = 400 N in all, balanced by a uniform inertia load P / L): bending stress in the middle, M = P L / 8 | coarse | 60 MPa | 60.02 MPa |
| Free bar 200 mm spinning at 3000 rpm about its middle: ρ ω² L² / 8 | coarse | 3.874 MPa | 3.874 MPa |
| Same swung about a pin at its end (pin force as a load, `rotation`, gravity): ρ ω² L² / 2 at the pin, acceleration ω² L / 2 | coarse | 15.49 MPa, 9870 m/s² | 15.5 MPa, 9870 m/s² |
| Free bar pulled at both ends with 1000 N: no acceleration, F / A as in the bar held at one end | coarse | 0, 10 MPa | 0, 10.0 MPa |
| Free beam 200 x 10 x 10 mm, 200 N across at one end: a = F / m, α = F (L / 2) / I, largest moment 4 F L / 27 at two thirds of the length | coarse | 1273.9 m/s², 38 121 rad/s², 35.56 MPa at 133.3 mm | 1274 m/s², 38 120 rad/s², 35.58 MPa at 133.3 mm |
| Same with a 20 N·m `moment` on one end: α = M / I, half the moment at mid-length | coarse | 38 121 rad/s², 60 MPa | 38 120 rad/s², 60.2 MPa |
| Same with the 200 N as a remote load acting at the centre of mass: no turning, F L / 8 at mid-length | coarse | 0 rad/s², 30 MPa | 0 rad/s², 30.1 MPa |
| Same swung about a pin (remote load, `rotation`, `gravity_direction`) with the moment on the far end: stresses add at mid-length | coarse | 11.62 + 60 = 71.6 MPa | 71.8 MPa |
| Same spun at 3000 rpm about an axis at 45° to it, no loads: α = −(ω² / 2)(L² − b²) / (L² + b²), stress ρ (ω² / 2) L² / 8 | coarse | −49 102 rad/s², 1.937 MPa | −49 100 rad/s², 1.938 MPa |
| Force at the nodes that stop a free part drifting | coarse | 0 | below 0.000001 % of the loads |

Deflections converge quickly with 10-node elements; peak stresses at fillets, holes and notches need a
finer mesh. When a number decides something, run the analysis with `check_convergence: true`: if the
peak changes by more than a few percent, the mesh is not fine enough there (or the peak is a
singularity, see below).

## Limits

- **Elastic material unless you ask.** Without `plasticity` stress is proportional to strain however
  high it gets, with or without `large_deflection`; creep is never modelled. A static analysis's safety
  factor against yield says nothing about buckling of thin walls or slender columns;
  `analysis: "buckling"` gives linear buckling factors, but not post-buckling behaviour or how sensitive
  the part is to imperfections, which can buckle it at a fraction of the linear load.
- **Plasticity is a simple model.** One yield strength in tension and compression (von Mises), a
  hardening curve drawn through two data-sheet points, loads that go on once and together. Not
  modelled: loads that cycle or change order (isotropic hardening has no Bauschinger effect, so
  shakedown and ratcheting are not predicted), creep and rate effects, necking and fracture (`tears`
  compares one strain with one elongation; it does not grow a crack), materials that yield differently
  in compression (most plastics, cast iron) and the layers of printed parts. Plastics are taken as not
  hardening, from the yield point of their data sheet. The largest plastic strain at a sharp inside
  corner grows with every finer mesh, like the stress there; the result says when it sits on one.
  Nodal stresses and strains are extrapolated from the element's integration points: stresses that land
  outside the yield surface are brought back onto it, and small negative plastic strains are clipped.
  With `large_deflection` the load steps are held to 5 %, which leaves about 3 % error in the
  displacement at 10 % strain. The plastic collapse load is the last load the solver could balance on
  this mesh: coarse meshes and fixed faces carry more than the real part (a cantilever clamped at a
  fixed face still carried 1.6 times its first-yield load on a medium mesh and folded at 1.75, where
  beam theory says 1.5). Not offered
  with thermal loads, inertia relief, fatigue or the convergence check, and `unload` not with moved faces.
- **Inertia relief is one instant of a rigid motion.** The loads are balanced by the inertia of the
  part moving as a rigid body; vibration, impact and the extra stress of a load applied suddenly are
  not in it (see the modal analysis for resonance). The angular velocity must be given as `rotation`;
  it is not deduced from the loads. Everything is in the axes of the part's document position. No
  supports of any kind can be combined with it (a part held at one point and free otherwise is an
  ordinary static analysis), nor large deflections, plasticity or thermal loads.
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
- **One solid, no contact.** Assemblies, bolts, press fits and parts that only touch are not analysed;
  analyse one part at a time with its supports and loads as faces. Several parts with their own
  materials, bonded where they touch or in contact, are the job of
  [`analyze_assembly_stress`](fem-assembly.md).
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
- **Temperature.** `temperature_change` heats the whole part evenly; `temperatures` gives the steady
  field between faces held at set temperatures; `heat_analysis` takes the steady field of a
  [heat transfer analysis](heat.md) with heat sources, convection and radiation. The three do not
  combine with each other, nor with modal or buckling analyses, and the stress of a transient
  temperature field is not offered. Material properties do not change with temperature.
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
- **Modal: no damping, no amplitude, no prestress.** The frequencies and shapes are those of the
  unloaded, undamped part; how far it moves at resonance, and how loads or bolt preload shift the
  frequencies, are not computed ([`analyze_vibration`](vibration.md) gives the amplitudes). Fixed faces make the part stiffer than real supports, so real natural
  frequencies are usually somewhat lower: keep a margin.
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
- `openfillet/tools/heat.py` and `heat_tools.py`: the heat transfer analysis ([heat.md](heat.md)),
  which shares the mesh, the programs, the plot and the stored results with this one.
- `openfillet/tools/fem_checks.py`: the fatigue check, the fracture criterion for brittle materials and
  the convergence verdict (plain Python). The large-deflection step and the search for sharp inside
  corners are in `fem.py`. Tests: `tests/test_fem_checks.py` and
  `tests/freecad/test_fem_checks_freecad.py`.
- `openfillet/tools/fem_plastic.py`: the hardening curve, the readers of CalculiX's increment and
  plastic-strain output, and the plasticity verdict; `openfillet/tools/fem_relief.py`: the mass matrix
  of the 10-node tetrahedron, the rigid-body acceleration, the inertia loads and the restraint of a
  free part (both plain Python; the `*PLASTIC` material, the unloading step and the single-node
  restraints are written by `fem.py`). Tests: `tests/test_fem_plastic.py` and
  `tests/freecad/test_fem_plastic_freecad.py`.
- `openfillet/scene/fem_plot.py`: the plot (coloured mesh, legend and marker), drawn by the software
  renderer in `openfillet/scene/raster.py`, and the coloured mesh for the web app's 3D view
  (`view_payload`, served at `GET /api/projects/<id>/results` and drawn by `openfillet/web/static/viewer.js`).
- Tests: `tests/test_fem.py` (no FreeCAD; the end-to-end tests run when Gmsh and CalculiX are on `PATH`),
  `tests/freecad/test_fem_freecad.py` (real parts against the analytic solutions above) and
  `tests/test_web_viewer.py` (the colours, legend and marker in Chromium).
