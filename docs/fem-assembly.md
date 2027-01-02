# Stress analysis of several parts

`analyze_assembly_stress` answers "will these parts hold together?". [`analyze_stress`](fem.md) takes one
solid and one material. This tool takes **several solids, each with its own material**, and joins them
where they touch:

- **bonded** (the default): the touching faces cannot slide or separate, as if glued or welded;
- in **contact**: the faces can separate and slide on each other, with friction if you give a
  coefficient;
- **free**: not connected, although they touch.

It reports each part's highest stress, displacement and safety factor, the force every connection
carries, and for a contact whether it is closed, open or partly open. A colour plot shows all parts in
one picture.

Bolts can be [tightened first](#tightened-bolts): the result then has each bolt's force before and under the
load, and whether the joint opens or slips. Shafts and hubs can be [pressed together](#press-fits) with an interference. The
parts can also be [heated or spun](#temperature-and-spinning), and bonded parts analysed for
[natural frequencies, buckling and vibration](#frequencies-buckling-and-vibration).

It is a **linear** analysis with the same programs as `analyze_stress`: Gmsh meshes each part and
CalculiX solves. Nothing in the document changes. It is a design check, not a certification. Read
[Limits](#limits) before you rely on a number.

## Using it

In chat, ask in your own words:

- *"The bracket is glued to the base plate. Fix the plate's underside and pull the bracket with 500 N. Does
  it hold?"*
- *"Steel shaft in an aluminium hub, bonded. Fix the hub and put 20 N m on the shaft end."*
- *"The beam only rests on the two blocks. Press on its middle with 2 kN: what do the blocks carry?"*
- *"The clamp sits on the tube with friction 0.2. Is 300 N sideways too much?"*
- *"Analyse the whole assembly under its own weight with the base fixed."*
- *"A steel strip bonded to an aluminium one warms up by 50 K. How far does it curl?"*
- *"The cover is held by four M8 8.8 screws tightened to 25 N m. Pull it up with 20 kN: does the joint open?"*
- *"At which frequencies does the frame with the motor plate ring? The motor turns at 3000 rpm."*

The copilot loads the tool on request (`load_tools`, group `assembly_stress`), looks up the faces of
each part with `get_topology`, runs the analysis and reads the list of connections that was found,
because that list is the model: two parts that should be joined and are not in it do not touch in
the CAD model.

Ctrl+K "several parts", "contact" or "bonded" writes a starter request.

## Inputs

| Parameter | What it is |
|-----------|------------|
| `objects` | The solids to analyse together, by name or label: Part features, PartDesign Bodies, parts of an assembly (links). An assembly's name stands for all its parts that are solids. Two to 20 solids, each object one solid. |
| `fixed_faces` | Faces held completely: `[{"object": "Plate", "faces": ["Face5"]}]`. |
| `supports` | Faces held in some directions and free to slide in the others: `[{"object": "Beam", "faces": ["Face1"], "fix": ["z"]}]`. |
| `loads` | Loads on faces of an object, as in `analyze_stress`: `force` (N) with an optional `direction`, `pressure` (MPa), `torque` (N m) about `axis`, `moment` (N m), a force at a `point` (remote load), `bearing`. Each entry names its `object`. |
| `gravity` | `true` adds every part's own weight along -Z (needs densities). |
| `analysis` | `static` (default), or for bonded parts `modal`, `buckling` or `harmonic`: see [below](#frequencies-buckling-and-vibration). |
| `temperature_change` | Static: all parts warm (or cool, when negative) by this many K from the temperature at which they are stress-free. Needs every part's thermal expansion. |
| `rotation` | Static and buckling: all parts spin at `rpm` about `axis` through `point`. Needs densities. |
| `check_convergence` | Static: solve again with elements 1.5 times smaller and report how much the numbers change. |
| `contacts` | Pairs in contact instead of bonded: `[{"between": ["Pin", "Hub"], "friction": 0.2}]`. Friction 0 (the default) is frictionless. `faces_a` and `faces_b` name the faces of the first and second part that may touch; without them the faces that touch now are used. |
| `free` | Pairs that are not connected although they touch: `[{"between": ["Cover", "Housing"]}]`. |
| `bolts` | Static: bolts to tighten before the loads act: `[{"objects": ["Screw"], "property_class": "8.8", "torque": 25}]`. See [below](#tightened-bolts). |
| `bonded` | With `bolts`: clamped pairs that are glued or welded too and stay bonded: `[{"between": ["Rib", "Plate"]}]`. |
| `press_fits` | Static: shafts pressed or shrunk into hubs: `[{"between": ["Shaft", "Hub"], "interference": 0.03}]`. See [below](#press-fits). |
| `materials` | A material for this analysis instead of the assigned one: `[{"object": "Hub", "material": "aluminium 6061"}]`, or `youngs_modulus_gpa`, `poisson_ratio`, `yield_strength_mpa`, `tensile_strength_mpa`, `compressive_strength_mpa`, `expansion_um_m_k`. |
| `tolerance` | Faces closer than this count as touching (mm, default 0.01). |
| `mesh` | `coarse`, `medium` (default) or `fine`. The node limit of `analyze_stress` holds for all parts together. |
| `plot`, `view` | The picture: `stress` (default), `displacement` or `none`; the camera direction. |

Every part uses the material assigned to it with `set_material`. A part of an assembly uses the
material of the part its link points to.

Every part needs a support of its own or a connection, directly or through other parts, to a part
with a support. A part that touches nothing and has no support is refused by name.

## Connections

**Which faces touch** is found from the CAD model: two faces of different parts touch when they are
within `tolerance` of each other, look at each other, and overlap over an area. An edge or a corner
in common is no connection. For faces that lie exactly in each other (the usual case: a block on a
plate, a pin in its hole, a bolt head on a washer face) the area is exact; for faces with a small gap
it is measured on a grid of points. A ball on a plane or a roller on a plane touch at a point or along
a line and are not found: name their faces in `contacts` (`faces_a`, `faces_b`).

**Bonded.** The nodes of the part with the finer mesh that lie on the other part's touching faces are
tied to those faces (CalculiX `*TIE`): they move with the point of the other part's surface they sit
on. The bond covers the whole touching area. Spot welds and glue lines hold less, and so do bolts and press fits,
which have their own options ([`bolts`](#tightened-bolts), [`press_fits`](#press-fits)).

**Contact.** The faces press on each other where they meet and separate where they are pulled apart
(surface-to-surface penalty contact). CalculiX solves this in several rounds, so a contact analysis
takes a few times longer; `mesh: "coarse"` is usually enough to see how the parts bear on each other.
With `friction`, the faces stick while the shear force is below friction times the normal force.

With `faces_a` and `faces_b` a contact can join faces that do not touch yet: a part 0.05 mm above
another closes the gap under load and then bears. Keep such gaps small against the part.

**A part held only by contact** (or only by sliding supports) may be free to move in some direction:
a block lying on a plate can slide, a pin in a hole can turn. So that the analysis can be solved, such
parts get soft springs to ground, about a hundred-thousandth as stiff as the part. The result lists
them under `stabilised` with the share of the loads they carry, which must be next to nothing. When
the springs carry more than 2 % the part is not held by its supports and contacts (it lifts off, tips
over, or slides more than friction holds), and the analysis is refused with the part's name. Give it a
support, bond it, or press it on.

## The result

```json
{
  "summary": "2 parts (1 contact): highest von Mises stress 38.95 MPa in Block at Face2, Face3, Face5 (where it meets Base; 17.28 MPa away from the joint), largest displacement 0.0007894 mm in Block, lowest safety factor 6.03 in Block (against yield, 235 MPa). The contact between Block and Base is closed and carries 1020 N (peak pressure 46.35 MPa).",
  "parts": [{"object": "Base", "material": {"name": "Structural steel S235", "...": "..."},
             "stress": {"max_von_mises_mpa": 10.27, "location_mm": [10.533, 6.185, 10.0], "faces": ["Face6"],
                        "mostly": "compression", "at_connection": "Block",
                        "away_from_connections": {"max_von_mises_mpa": 7.311, "location_mm": [9.622, 6.085, 5.0], "inside": true}},
             "displacement": {"max_displacement_mm": 0.0003005, "vector_mm": [0.000108, 0.0, -0.0002804]},
             "safety": {"yield_strength_mpa": 235.0, "safety_factor": 22.9}},
            {"object": "Block", "...": "..."}],
  "stress": {"object": "Block", "max_von_mises_mpa": 38.95, "location_mm": [10.0, 0.0, 10.0],
             "faces": ["Face2", "Face3", "Face5"], "at_connection": "Base",
             "away_from_connections": {"max_von_mises_mpa": 17.28, "location_mm": [10.0, 9.012, 11.796], "faces": ["Face2"]}},
  "displacement": {"object": "Block", "max_displacement_mm": 0.0007894, "vector_mm": [0.0004673, 0.0, -0.0006362]},
  "safety": {"object": "Block", "yield_strength_mpa": 235.0, "safety_factor": 6.03},
  "connections": [{"between": ["Block", "Base"], "kind": "contact", "faces": {"Block": ["Face5"], "Base": ["Face6"]},
                   "touching_area_mm2": 100.0, "friction": 0.3, "force_on": "Base", "force_n": [200.0, 0.0, -1000.0],
                   "force_size_n": 1020.0, "moment_n_m": [0.0, 1.0, 0.0], "moment_about_mm": [5.0, 5.0, 10.0],
                   "normal_force_n": 1000.0, "shear_force_n": 200.0, "contact_area_mm2": 100.0,
                   "max_contact_pressure_mpa": 46.35, "state": "closed", "friction_used_percent": 66.7}],
  "supports": ["Base: Face5 (fixed)"],
  "loads": ["Block: 1000 N along [0, 0, -1] on Face6", "Block: 200 N along [1, 0, 0] on Face6"],
  "reaction_force_n": [-200.0, 0.0, 1000.0], "applied_force_n": [200.0, 0.0, -1000.0], "equilibrium_error_percent": 0.000012,
  "stabilised": [{"object": "Block", "spring_stiffness_n_mm": 3.5, "springs_carry_percent": 0.0002}],
  "warnings": ["Block: the highest stress is where it bears on Base. ..."],
  "notes": ["Block is held by contact or sliding supports only, ..."],
  "mesh": {"fineness": "coarse", "nodes": 5111, "elements": 2769, "parts": [{"object": "Base", "element_size_mm": 3.63, "nodes": 2510, "elements": 1341}, {"object": "Block", "...": "..."}]},
  "time_s": {"connections": 0.01, "mesh": 0.2, "solve": 9.54, "plot": 0.19, "total": 10.17}
}
```

- **`parts`**: for each part its material, the highest von Mises stress with its place and faces, the
  largest displacement and the safety factor against yield (for a brittle material such as grey cast
  iron: against fracture, as in `analyze_stress`). `at_support` and `away_from_supports` are as in
  `analyze_stress`. `at_connection` says that the peak is where the part meets another;
  `away_from_connections` is then the peak elsewhere. A part behind an open contact carries no load and
  gets no safety factor.
- **`stress`, `displacement`, `safety`**: the highest stress, largest displacement and lowest safety
  factor of all parts, each with its `object`.
- **`connections`**: every joined pair with its kind, the faces and the area over which they touch.
  `force_n` is the force the first part puts on the second (named in `force_on`), `moment_n_m` its
  moment about `moment_about_mm` (the middle of the joint). For a flat joint `normal_force_n` (pressing
  together is positive, pulling apart negative) and `shear_force_n` follow. A contact also has its
  `state` (`closed`, `open`, `partly open`), the area under pressure, the peak contact pressure and,
  with friction, how much of the friction is used (100 % is the point of sliding).
- **`not_connected`**: the pairs listed in `free`.
- **`reaction_force_n`**: what the supports take, against `applied_force_n`. The two cancel when the
  solution is in equilibrium (`equilibrium_error_percent`); otherwise the analysis is refused.
- **`warnings`** and **`notes`**: warnings as from `analyze_stress` (a peak at a fixed face or at a sharp
  inside corner, a stress above yield), each with the part's name, and a peak at a connection; notes on
  what was assumed (ideal bonds, soft springs).

**Read the peak at a connection with care.** Where two parts meet at a sharp corner the stress is
unlimited in theory, as at any sharp inside corner, and the two meshes do not match node for node,
which leaves a ripple of some percent in the stress right at the joint. `away_from_connections` is the
better estimate of the part itself; the real joint (weld seam, glue, bolts) needs its own check.

The result is not shown in the web app's 3D view: it belongs to no single part. The plot image shows all
parts. The run is kept as a [study](simulation-app.md#simulations-the-saved-studies), which runs it again
with the same setup after a part changed and shows the old and new numbers side by side. `stress_results`
reads the last result of each analysis again from any of its parts (under `assembly`, `assembly_modal`,
`assembly_buckling` and `assembly_harmonic`, next to the part's own analyses), with `stale: true` when one
of the parts, its material or its place has changed since.

## Temperature and spinning

`temperature_change` warms or cools all parts together. Bonded parts of materials that expand differently
pull on each other: a bimetal strip curls, a steel insert strains the aluminium around it. Parts held
between walls press on them. It goes with loads and with contacts.

`rotation` puts the centrifugal load of its own mass on every part. The joints' `force_n` says what a rim
pulls on its hub with. The axis is that of the machine, not of a part.

`check_convergence` compares the peak stress away from the supports **and the joints** on two meshes: the
peaks right there belong to the ideal clamp or bond and never settle. The result (`convergence`) is as in
[`analyze_stress`](fem.md#mesh-convergence), and the finer mesh's numbers are the ones reported.

## Tightened bolts

A bolted joint holds because its bolts press the parts together. `bolts` names the parts of the analysis that are
bolts, and how hard they are tightened:

```json
{"objects": ["Cover", "Housing", "Screw1", "Screw2"],
 "fixed_faces": [{"object": "Housing", "faces": ["Face5"]}],
 "loads": [{"object": "Cover", "faces": ["Face6"], "force": 8000, "direction": [0, 0, 1]}],
 "bolts": [{"objects": ["Screw1", "Screw2"], "property_class": "8.8", "torque": 25}]}
```

| In `bolts` | What it is |
|------------|------------|
| `objects` | The bolts tightened like this. |
| `preload` | The preload in N, for instance from [`bolt_joint`](holes.md#bolt-preload-torque-and-engagement) (`preload_kn` x 1000). |
| `property_class`, `torque`, `friction`, `head_friction`, `utilization` | Or what `bolt_joint` takes, and the preload is worked out as it does (VDI 2230): from the `torque` in N m, or without one the preload that uses 90 % of the yield strength. `property_class` is also what the bolt's stress is rated against. `head_friction` is the friction under the head too (0.12 unless given). |
| `size` | The thread, e.g. `M8`. Known for bolts from `add_standard_part` and `fasten`. |
| `threaded_in` | The nut or tapped part that holds the thread, when it is not the one farthest from the head. |

Without loads the analysis is of the tightening alone.

**What is joined how** follows from each bolt's geometry, and the result lists it:

- the face under the **head** is in contact with the part it lies on;
- the **thread** is bonded where the end of the shank sits in a hole of its own diameter (the nuts of the standard parts) or
  of the tap drill (a hole from the `hole` tool, where shank and wall overlap by the thread's depth). A threaded
  rod without a head needs two such ends;
- the **clamped parts** are in contact with each other, with friction 0.15, and not bonded as they are without `bolts`.
  List a pair under `contacts` to give another friction, or under `bonded`;
- a part between head and thread whose hole is drawn at the bolt's own diameter counts as having a **clearance
  hole**: the shank does not touch it. List the bolt and that part under `contacts` for a fitted bolt.

**Two steps.** The bolts are tightened, all at once. Then each bolt keeps the length it was tightened to and the
working loads come on. A bolt's force changes from there as the joint gives: that is the result.

**In the result**, `bolts` has for each bolt:

- `bolt_force_n`: its force `after_tightening` and `under_load`, with `shear_force_n` and `bending_moment_n_m`;
- `clamping_force_n`: the force that presses the clamped parts together at this bolt, before and under load, and the
  share that is left. With several bolts the contact pressure is divided by which bolt is nearest;
- `working_load_n`: the part of the load that pulls at this bolt (what the bolt gains plus what the clamping loses;
  prying included), and `bolt_takes_percent`: how much of that the bolt takes, VDI 2230's load factor. The rest only
  relieves the parts;
- `stress_mpa`: nominal stresses in the thread's stress section (without a size: in the shank) with the torsion of tightening,
  half of which is taken to stay under load, and the safety factor against the property class;
- `pressure`: the mean and the highest pressure under the head and the nut, against the yield strength of the part it
  presses on. Compare the limiting surface pressure of your material (VDI 2230, table A9), which is usually higher;
- `preload_lost_per_um_n`: what each micrometre of settling costs. A few micrometres are normal (VDI 2230, table 5).

`joints` has each pair of clamped parts: the clamping force before and under load, the area pressed together, whether it
`opens` (`no`; `partly`: a gap reaches the bolts; `separated`: no clamping force left), the shear it carries, the share of
the friction that uses, and whether it `slips`. A joint that opens or slips is also in the summary and the warnings. At the
edges, plates part as soon as a bolt is tightened; that is not counted as opening.

A bolt is **rated** by its nominal stress, and a clamped part by its stress away from the joints (`rated_on`): under the
sharp edge of a head and at the start of a bonded thread the stress has no limit in theory and is above yield in sound
joints.

**Idealised:** the shank is as thick as drawn. Where the real one is threaded it is about a quarter softer, so the
bolt's share of the load comes out high and the clamping force left a little high. The thread is a bond, without play or
torsion. All bolts are tightened at once: that tightening one relaxes its neighbour is not followed. Nothing
settles. When the joint slips, the bolts bend, but their shanks do not come to bear in the holes.

**Refused, with the reason:** a bolt without a head that bears on a part and without a second nut; nothing around its
thread; a thread in two parts (the outer one needs a clearance hole); a modelled helical thread; a bolt that stands on
the bottom of its hole; no free length between head and thread; a preload above the yield strength of its class; a
support on a bolt; frequencies, buckling and vibration with `bolts` (the parts can be bonded there instead).

## Press fits

`press_fits` names pairs of a shaft and a hub and how much larger the shaft is than the bore:

```json
{"objects": ["Shaft", "Gear"],
 "fixed_faces": [{"object": "Shaft", "faces": ["Face1"]}],
 "loads": [{"object": "Gear", "faces": ["Face4"], "torque": 60, "axis": [0, 0, 1]}],
 "press_fits": [{"between": ["Shaft", "Gear"], "interference": 0.03}]}
```

`interference` is in mm **on the diameter**. It is given, not measured: draw shaft and bore at the same diameter. For a fit
such as H7/s6, `fit_calc` gives the smallest and largest interference; check the holding with the smallest and the
stress with the largest. `friction` is 0.12 unless given.

The parts are pressed together first, then the working loads come on. `press_fits` in the result has for each fit:

- `pressure_mpa`: the mean pressure `after_fitting` and `under_load`, and `lowest_under_load`, the lowest of 16 patches
  (8 around, 2 along the fit). Spinning, warming a hub that expands more, and bending take pressure away;
- `axial_force_n`, `torque_n_m` and `sideways_force_n`: what the working loads send through the fit;
- `friction_holds`: the axial force or the torque that friction can hold at the pressure under load, and
  `friction_used_percent`, with force and torque taken together. At 100 % the fit `slips`;
- `opens`: the pressure is gone on one side, so the real parts would part there;
- `von_mises_at_fit_mpa`: each part's highest stress at the fit, without the quarter of its length at each end.

A fit that slips or opens is also in the warnings. The highest stress of a hub is the hoop stress at its bore. It is real,
so it counts for the safety factor.

**Idealised:** shaft and hub stay bonded after pressing. In a real fit the faces slide a little lengthwise while it is made,
which the hand formula (Lamé) assumes to be free and the bond prevents. The pressure is therefore Lamé's in a thin disc
and up to 1 / (1 - ν²), 10 % in steel, above it in a long hub. Real fits lie between the two, so keep that much in
reserve when the holding force counts. Roughness takes away up to 0.8 (Rz of the shaft + Rz of the bore);
`fit_calc` takes it off. A shoulder or key beside the fit carries nothing in this analysis.

**Refused, with the reason:** tapers, splines and other fits that are not round; an interference above 1 % of the
diameter; a pair that is also in `contacts`, `free` or `bonded`; frequencies, buckling and vibration.

## Frequencies, buckling and vibration

These three are linear, so they take **bonded parts only**: a contact opens, closes and slides, which none
of them can follow. Leave `contacts` out, or list a pair that is not joined under `free`. Every group of
bonded parts must be held against all six rigid motions; when the supports leave one free the analysis is
refused, because its numbers would mean nothing.

- **`modal`**: the natural frequencies, with the part and faces that move most in each mode and the share of
  the mass it moves. `modes` says how many (6), `excitation_hz` compares them with a frequency to keep away
  from (`excitation`). No loads.
- **`buckling`**: the factor on the loads at which the parts buckle (`lowest_buckling_factor`), and where they
  give way (`moves_most`). A linear factor is an upper bound: aim for at least 3.
- **`harmonic`**: loads that swing as sines of the given size, or supports that are shaken
  (`base_acceleration`: `g` or `m_s2`, and a `direction`), over `frequency_range_hz`. The result is the worst
  frequency with each part's stress, displacement and safety factor there, the resonances, the amplification
  over the same load applied slowly, and the same at `frequencies_hz` you name. `damping` is the share of
  critical damping (0.02 unless given): at a resonance the response is in inverse proportion to it. All as in
  [`analyze_vibration`](vibration.md), which does this for one part, and also shocks and drops.

Real joints (bolts, spot welds, glue) are softer than an ideal bond. Expect lower frequencies and lower
buckling loads than these results, and more damping.

## How it works

1. Each part is exported and meshed on its own, exactly as `analyze_stress` does it (second-order
   tetrahedra, FreeCAD's face numbers kept), with an element size from its own size. Node and element
   numbers follow each other, so all parts fit in one CalculiX model.
2. Touching faces are found with FreeCAD's geometry (bounding boxes first, then distance, the faces'
   normals and the overlap area).
3. Bonded pairs become ties, contact pairs become contact pairs with a stiffness of ten times the
   softer Young's modulus per element length (once for curved faces, see Limits), supports and loads
   become node sets and nodal forces as in `analyze_stress`.
4. One static step: linear with bonded connections only; iterated with contact. With `bolts` or
   `press_fits` two: see [below](#how-a-bolt-is-tightened).
5. Forces come from the nodal forces CalculiX writes: at a free node they equal the applied load, and
   the difference at held and tied nodes is what supports and connections carry. Contact forces come
   from CalculiX's contact statistics. Stress and displacement are summarised per part with the code
   of `analyze_stress`.

### How a bolt is tightened

The bolt's mesh is parted across its free shank, between two layers of elements, and the nodes there get a second set for
the elements beyond. Equations tie each second node to the first, shifted along the bolt by one amount that all share.
A force on that amount is the preload; holding the amount keeps the length. The cut is as ragged as the mesh, which
changes nothing: moving one side of a body by the same amount everywhere gives the same stresses whatever surface it was
parted at. The bolt's force, shear and moment are the sums of the elements' internal forces at the cut.

These are the equations CalculiX's own `*PRE-TENSION SECTION` writes, and it is not used because CalculiX 2.24 gets them wrong
in tetrahedra, without an error. In a bar tightened with 1000 N, 1000 N arrive at the ends when it is meshed in bricks, and
136 N in tetrahedra; with the equations written out, 1000.0 N. A test compares them.

CalculiX accepts a round of the contact solution when the largest force out of balance is small against the average
nodal force, a few newtons here. With bolts it is measured against the preload and the loads instead (at most 0.02 % of the
smallest preload at any node).

### How a fit is pressed

A few hundredths of a millimetre are no more than what two meshes of one cylinder differ by, so a contact with that overlap
gives pressures that scatter several times over. Instead every node that ties one part to the other moves as the other
part's surface plus half the interference along the radius. What the surfaces' meshes look like then does not matter.

## What it was checked against

With real Gmsh 4.15 and CalculiX 2.24 (`tests/freecad/test_fem_assembly_freecad.py`):

| Case | Formula | Result |
|------|---------|--------|
| Cantilever 100 x 10 x 10 mm cut in two and bonded, 100 N at the tip | the one-piece beam from `analyze_stress`; F L³ / (3 E I) = 0.1905 mm | deflection equal to 0.1 %; peak stress 61.8 against 60.4 MPa; the joint carries 100 N of shear and F L / 2 = 5 N m |
| Bar of 50 mm steel bonded to 50 mm aluminium, 1000 N tension | F L₁ / (A E₁) + F L₂ / (A E₂) = 0.00964 mm; F / A = 10 MPa | elongation within 0.4 %; stress within 8 % at the joint and 2 % away from it; 1000 N through the joint |
| Two beams 100 x 10 x 5 mm stacked, clamped, 100 N at the tip | bonded: one beam 10 mm high, 0.1905 mm, 60 MPa; frictionless contact: each beam alone, 4 times the deflection (0.762 mm) and twice the stress (120 MPa) | bonded 0.1905 mm; contact 0.757 mm (ratio 3.97) and 118.6 MPa |
| The same under a pressure along the upper beam | q L⁴ / (8 E I), four times with contact; the lower beam carries q L / 2 = 5 N | 0.0283 against 0.0286 mm; 5.07 N |
| Cube pressed on a cube with 1000 N, contact | contact force = 1000 N, pressure F / A = 10 MPa | 1000.0 N, 10.09 MPa, closed |
| The same pulled apart (upper cube with its own support) | the contact opens and carries nothing | open, 0 N; without the support: refused |
| A cube 0.05 mm above the other, pressed down | travel = gap + F (2L) / (A E) | within 0.1 %; 999.4 N through the contact |
| Block pressed with 1000 N and pushed sideways with 200 N, friction 0.3 | sticks below 300 N: shear 200 N | 200.0 N, 66.7 % of the friction used; 400 N and friction 0: refused |
| Pin bonded in a hub, 10 N m on the pin | torque through the joint; √3 T r / J = 88.2 MPa in the pin | 10.08 N m; 91.3 MPa (coarse mesh) |
| Bimetal strip 100 x 10 mm, 1 mm steel on 1 mm aluminium, clamped, warmed by 50 K | Timoshenko's curvature; tip deflection 2.00 mm towards the steel | 2.07 mm |
| Two steel bars end to end between two walls, in contact, warmed by 50 K | σ = E α ΔT = 126 MPa, times the area in the joint | force within 1 %, stress within 3 % |
| Bar of two halves spinning at 3000 rpm about its end | the joint carries m ω² r of the outer half | within 1 % |
| The two bonded beams, clamped: first natural frequency | Euler-Bernoulli: 835.5 Hz | 833.4 Hz |
| The same pushed along its length | Euler: π² E I / (4 L²) = 43.2 kN | 43.1 kN |
| The same with a tip load at its first natural frequency, damping 0.05 | the first mode's share 0.971 / (2 x damping) = 9.7 times the static deflection | within 4 % |
| The same shaken at 2 g, 20 Hz (far below resonance) | twice the sag under its own weight | within 3 % |
| Pressure on the element faces named for a cube's top | the base takes p A | exact: the solver's face numbers are right |

Tightened bolts and press fits (`tests/freecad/test_fem_bolts_freecad.py`; the numbers of both meshes were measured once, the
tests run the coarse one). The bolted joint is a 10 mm bolt with an 18 mm head through two steel tubes (18 x 11 mm, each
50 mm long) into a nut, tightened to 20 000 N and pulled at the head. The tubes are as wide as the head, so their stiffness is
E A / l without a guess about the pressure cone.

| Case | Formula | Coarse mesh | Medium mesh |
|------|---------|-------------|-------------|
| Force in the bolt and between the tubes after tightening | 20 000 N each | 20 000 and 20 000 N | the same |
| Stiffness of the joint: bolt and tubes together | VDI 2230: δS + δP = (l + 1.3 d) / (E A) + l / (E A tube) = 9.84 nm/N | 9.52 nm/N (-3.2 %) | 9.52 nm/N (-3.2 %) |
| The same with tubes of 20 mm | 4.41 nm/N | 4.10 nm/N (-7.0 %) | |
| What 60 mm more bolt and tube add (no head, no thread) | 60 mm / (E A) of both = 5.430 nm/N | -0.1 % | |
| The bolt's share of 10 000 N (load factor Φ) | VDI 2230: δP / (δS + δP) = 30.4 % | 33.2 % | 33.2 % |
| Force under 10 000 N in bolt and joint | bolt force = clamping force + load | 23 320 and 13 320 N | 23 320 and 13 320 N |
| Load at which the joint separates | FV / (1 - Φ) = 28.7 kN with VDI's Φ, 29.9 kN with the measured one | closed at 29 kN with 930 N left, separated at 31 kN with 31 000 N in the bolt | closed at 29 kN with 920 N left, separated at 31 kN with 31 000 N in the bolt |
| Supports against the load | equal | within 0.003 % | within 0.001 % |
| Aluminium tubes, warmed by 40 K | ΔF = Δα ΔT l / (δS + δP) = 3029 N | 3000 N (-1.0 %) | |
| Tubes of 20 mm, 2000 N sideways (below friction x 20 000 N = 3000 N) | does not slip; joint and bolt carry 2000 N | 1964 + 35 N | 1962 + 34 N |
| 4000 N sideways | slips; the joint carries 0.15 x 19 890 = 2984 N, the bolt the rest | 2987 N, bolt 1010 N, `slips` | 2986 N, bolt 1012 N, `slips` |
| M8 x 35 screw and nut of the standard parts, tightened with 24.6 N m | 18 650 N; stiffness has no closed formula (pressure cone) | 18 650 N; 276 N per µm | 18 650 N; 274 N per µm |
| Press fit in a thin disc, 40 / 80 x 4 mm, interference 0.04 mm | Lamé, plane stress: 78.75 MPa | 79.2 MPa (+0.6 %) | 79.2 MPa (+0.6 %) |
| Press fit in a long hub, 20 / 40 x 80 mm, 0.02 mm | with equal lengths: 78.75 / (1 - ν²) = 86.5 MPa | 85.9 MPa (-0.8 %) | 85.6 MPa (-1.1 %) |
| The same 30 mm long, between the two | 78.75 to 86.5 MPa | 84.3 MPa | 84.2 MPa |
| A disc of 200 mm on a 40 mm shaft, spinning at 9000 rpm | loses (3 + ν) / 8 ρ ω² (R² - r²) = 27.6 MPa | 27.6 MPa | 27.6 MPa |
| 250 N m on a fit that holds 186 N m | `slips`; the fit carries 250 N m | 250.9 N m, `slips` | 250.2 N m, `slips` |

The bolt's share comes out above VDI 2230's because the guide adds a length for the head and the thread to the bolt's
softness, and in the model these are stiffer. In the part of the joint that has neither, both agree to 0.1 %.

The touching areas of coincident flat and cylindrical faces are exact (a pin in a hole, a bolt head
and its shank in a plate).

## Limits

- **Linear elastic, small deformation.** No yielding, no large deflections. Fatigue, faces held at
  temperatures, springs, given displacements and symmetry planes are in `analyze_stress` only, for one
  solid; shocks and drops in `analyze_vibration`. A temperature change is the same for all parts.
- **Steady loads do not stiffen.** Natural frequencies are those of the unloaded, standing assembly; spinning
  and preload change them.
- **Bonds are ideal.** A bonded connection holds over the whole touching area and never fails. It says
  what a perfect joint would carry (`force_n`, `moment_n_m`), not whether a weld, a glue line or a
  bolt pattern takes it. Bolts and shafts are bonded too unless they are [tightened](#tightened-bolts) or
  [pressed in](#press-fits).
- **Stress at a joint.** The parts are meshed separately and their meshes do not match at the joint.
  A uniform stress crossing a bonded joint comes out within about 5 to 8 % right at the joint and
  within 2 % away from it. Peaks at the edge of a joint depend on the mesh. Forces through joints,
  displacements and stresses away from joints are not affected.
- **Contact is approximate on curved faces.** Two meshes of one cylinder differ by a little, so the
  contact there is softer (once the softer Young's modulus per element length instead of ten times),
  and the peak pressure and the area in contact depend on the mesh; compare `mesh: "fine"`. The force
  through the contact does not. On flat faces the pressure is reliable, apart from peaks at edges.
- **Faces that lie on each other without pressing** (two beams bending together) have many points
  that carry nothing; the area reported for such a contact is uncertain, the force is not.
- **A part held only by contact must be pressed on.** It is refused when it lifts off, tips over or
  slides (a bolted joint that slips is held by its bolts, and reported). A part the contact leaves free to turn or slide without loading that direction (a pin in a
  hole without friction) is solved, held by the soft springs, and can show a small rigid movement in
  its displacement. Give such parts a little friction or a support when the displacement matters.
- **Friction.** Coulomb friction with one load step: the faces stick or the part is refused as not
  held. Sliding to a new position, and loads applied one after the other, are not followed, apart from tightening
  bolts and pressing fits before the loads.
- **Tightened bolts** are elastic, have plain shanks and do not settle; see [what is idealised](#tightened-bolts).
- **Press fits** are round, elastic and bonded after pressing, with the pressure up to 10 % high; see
  [what is idealised](#press-fits).
- **Touching means face on face.** Parts that run into each other (overlap) are not connected; the
  refusal says so, and `check_interference` lists overlaps. Line and point contact needs named faces.
  A gap within the tolerance counts as touching: a bonded pair is tied across it.
- **One solid per object**, at most 20 solids, and the node limit of the mesh fineness for all parts
  together (the parts are meshed coarser when they exceed it).
- **Torque loads** are a little too large on a coarse mesh, as in `analyze_stress` (0.8 % for the pin
  in the table above, 0.1 % with the medium mesh).
- **No 3D view.** The coloured 3D view of the web app shows results of single parts only.
- **Time.** Tightened bolts take longer: half a minute to 6 minutes on a coarse mesh, 1 to 8 on a medium one, in the cases tried. Start with `mesh: "coarse"`; the
  forces change little (see the table above). Finding the touching faces stops after 120 s; meshing and solving have the time limits of
  `analyze_stress`, three times as long for the solver with contact, and twice that with bolts or press fits. A stopped analysis says which step
  ran out of time.

## Where the code is

- `openfillet/tools/fem_assembly_tools.py`: the `analyze_assembly_stress` tool (FreeCAD side: reading
  the parts, finding touching faces, running the programs).
- `openfillet/tools/fem_assembly.py`: joining the meshes, ties and contact pairs, soft springs, the
  CalculiX input, reading contact forces, the per-part summaries (plain Python).
- `openfillet/tools/fem_bolts.py` and `fem_bolts_tools.py`: tightened bolts. The first parts the mesh, writes the steps and
  works out the results (plain Python); the second reads head, shank and thread from the CAD model.
- `openfillet/tools/fem_assembly_modes.py`: the modal, buckling and harmonic analyses, on the code that
  `analyze_stress` and `analyze_vibration` use for one part.
- `openfillet/tools/fem_fits.py`: press fits.
- Tests: `tests/test_fem_assembly.py` and `tests/freecad/test_fem_assembly_freecad.py`, and for bolts
  and press fits `tests/test_fem_bolts.py`, `tests/test_fem_fits.py` and `tests/freecad/test_fem_bolts_freecad.py`.
