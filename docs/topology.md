# Topology optimisation

`optimize_topology` answers "where can I remove material from this part and keep it stiff?". You give it
a solid, the **design space**, with supports and loads as for a [stress analysis](fem.md), and the share
of the material to keep. It finds the layout of that much material that deflects least under the loads
and puts it in the document as a mesh object: a shape to look at and remodel from.

It uses the same programs as `analyze_stress`: **Gmsh** meshes the design space once and **CalculiX**
(`ccx`) solves it some tens of times while the material moves to where it carries load.

The result is a proposal, not a finished part. Read [Limits](#limits) before you rely on it.

## Using it

In chat, ask in your own words:

- *"The bracket is bolted at the two holes and carries 800 N at the end. Where can I remove half the
  material?"*
- *"Make this block as light as you can while it still holds 2 kN on the top face with a safety factor of 2."*
- *"Keep 30 % of the plate between the bearing seat and the mounting faces. Keep the rim of the bore."*
- *"Show me the load path from the lug to the base."*

The work goes in four steps:

1. **Design space.** Model the block the part may fill, not the part you have in mind: the outer
   envelope, with the mounting faces, bolt holes and bores where they must be, and without the pockets
   and ribs you expect. The more room, the more the optimiser can do.
2. **Optimise.** The copilot loads the tool (`load_tools`, group `simulation`), looks up the faces with
   `get_topology`, assigns or asks for a material and runs `optimize_topology`. It reads the numbers and
   looks at the picture. If the kept material is not in one piece, or the stress is too high, it keeps
   more and runs again; a coarse mesh is enough while it tries things.
3. **Remodel.** The mesh shows where the material belongs. The copilot (or you) rebuilds it with ordinary
   features: pockets and holes where the result is empty, ribs and bars where it is solid, fillets at
   the joints. The design space is hidden, not deleted, and serves as the envelope.
4. **Verify.** `analyze_stress` on the remodelled solid, with the same supports and loads, gives the
   stress, deflection and safety factor of the real part.

Ctrl+K "topology", "lightweight" or "remove material" writes a starter request.

## Inputs

| Parameter | What it is |
|-----------|------------|
| `object` | The design space: one solid (a Part feature, a PartDesign Body, a fused part). |
| `fixed_faces`, `supports`, `symmetry_faces` | The supports, as in [`analyze_stress`](fem.md#inputs): faces held completely, faces held in some directions, and flat faces on a plane of symmetry when only a half or quarter is modelled. |
| `loads` | The loads, as in `analyze_stress`: `force` (with or without a `direction`), `pressure`, `torque`, `moment`, a remote force at a `point`, or a `bearing` load, each on faces. All loads act together as one load case. |
| `keep_percent` | The share of the design space's volume (and so of its mass) to keep, 10 to 90, default 50. For a mass target: 100 × target mass / the design space's mass. |
| `keep_faces` | More faces whose material must stay: sealing faces, bearing seats, the rim of a hole. The faces with supports and loads stay anyway. |
| `keep_depth_mm` | How deep the material behind those faces stays solid. Default 1.5 elements; `0` keeps only the elements on the faces. |
| `min_member_mm` | The smallest thickness of the members that form. Default 2.5 elements, at least 2. A larger value gives a simpler layout with fewer, thicker members. |
| `symmetry` | `["x"]`, `["y"]`, `["z"]` or several: make the result mirror symmetric about the planes through the middle of the design space's bounding box, also when the loads are not symmetric. The design space itself must be symmetric about them. |
| `material`, `youngs_modulus_gpa`, `poisson_ratio`, `yield_strength_mpa` | The material, as in `analyze_stress`: the assigned one (`set_material`) unless one is given. The layout does not depend on the material's stiffness; the deflection, stress and mass do. |
| `mesh` | `coarse` (about 6 000 elements, 10 to 20 seconds), `medium` (15 000, default, about 40 seconds), `fine` (36 000, thinner members, about 2 minutes). Times are for a four-core desktop. |
| `max_iterations` | The most solves of the loop, 10 to 200, default 60. |
| `time_limit_s` | The loop stops in time for the whole run to finish within this many seconds (default 300), and the result says so. |
| `export`, `overwrite` | A path for an STL file of the optimized shape (binary, mm). Relative paths are relative to the document's folder, or to the project folder in the web app. |
| `plot`, `view` | The picture: `result` (the optimized shape coloured by the stress of its check, default), `density` (where the material goes, drawn on the design space) or `none`; and the camera direction. |

Loads that depend on the layout are not offered: the part's own weight, rotation and temperature. See
[Limits](#limits).

## The result

- **`summary`**: one sentence with the share kept, the mass, the stiffness against the full design
  space, the peak stress and whether the kept material is one piece.
- **`optimized`**: the new mesh object (`<name>_optimized`, labelled "<label> optimized"), its
  triangles, whether it is a closed solid, and its volume. The design space is hidden; undo removes the
  mesh and shows it again (one undo step). A new run on the same design space hides the earlier result.
- **`kept_percent`**, **`volume_mm3`**, **`mass_kg`**: what was kept and saved (mass when the material
  has a density).
- **`stiffness`**: the compliance (the loads' work, N·mm) and the displacement of the loaded faces along
  the loads, for the full design space and for the optimized shape, with their ratio. A compliance ratio
  of 1.5 means the shape deflects 1.5 times as much as the full block, with `kept_percent` of its mass.
- **`iterations`**, **`converged`**, **`stopped`** (converged, iteration limit or time limit) and
  **`history`**: the compliance of the loop's model and the largest density change at each iteration.
- **`one_piece`**: whether the kept material joins all supports, loads and `keep_faces` through shared
  element faces. If not, the result warns and there is no check: keep more.
- **`check`**: a static analysis of the kept elements: the peak von Mises stress and where it is, the
  peak away from the supports, the stress that 99 % of the nodes stay below, the largest displacement
  and the safety factor against yield, with the full design space's values beside them. The stepped
  surface of the element mesh makes local peaks that a smooth remodelled part does not have, so the
  peak is on the high side.
- **`kept_solid`** (the faces and depth that stayed solid and their share of the volume),
  **`min_member_mm`**, **`mesh`**, **`cleanup`** (elements dropped or changed when the shape was cut),
  **`material`**, **`supports`**, **`loads`**, **`time_s`**.
- **`enclosed_voids`** when pockets of removed material are closed in on all sides (fine for casting
  with a core or printing with a drain hole, not for machining).
- **`warnings`** and **`notes`**, and **`next`**: what to do with the result.

In the web app the new mesh object is coloured by the check's stress in the 3D view, like an
`analyze_stress` result ([In the 3D view](fem.md#in-the-3d-view)).

## How it works

The method is SIMP (solid isotropic material with penalisation) with a sensitivity filter and the
optimality-criteria update, the standard method for stiffness.

1. Gmsh meshes the design space in tetrahedra. The element size is chosen for the number of elements,
   not for the stress at details: about 6 000, 15 000 or 36 000.
2. Every element gets a density between 0 (void) and 1 (solid) and the stiffness E (ε + (1 − ε) x³).
   The power 3 makes half-dense material poor value, so the densities drift to 0 and 1. Elements at the
   supports, the loads and `keep_faces` stay solid.
3. CalculiX solves the load case with these stiffnesses and prints every element's strain energy. The
   densities are rounded to 40 levels, one material each. The compliance changes with an element's
   density in proportion to its strain energy.
4. These sensitivities are averaged over the elements within half of `min_member_mm`, which sets the
   smallest member and stops patterns as fine as single elements.
5. The update raises the density where the energy per volume is high and lowers it elsewhere, by at
   most 0.2 per step, and keeps the volume at `keep_percent` exactly.
6. Steps 3 to 5 repeat until the densities settle: no density changes by more than 0.01, or the
   compliance has changed by less than 0.2 % over five iterations while the densities change by less
   than 0.05.
7. The densities are averaged over the same neighbourhood and the densest elements are kept up to
   `keep_percent` of the volume. Pieces that hang on nothing are dropped, and where two pieces touch
   only at an edge or a point the smaller one is taken out, so the surface is that of a solid. Where a
   wall is one element thick and its two sides meet in a node, each side gets its own point; a note
   says so when there are many, since such a wall wants a finer mesh.
8. The surface of the kept elements is smoothed without shrinking (Taubin's method, ten passes). Nodes
   on the design space's own faces stay on them, and its edges and corners stay where they are, so the
   mounting faces keep their shape.

The loop solves with 4-node tetrahedra, which are fast. They are too stiff in bending when a wall is
only an element or two thick, so the numbers that are reported do not come from them: the whole design
space and the kept elements are each solved once with the 10-node tetrahedra of `analyze_stress`. The
tool also compares the two element types on the full design space, and refuses when the 4-node elements
are more than twice too stiff for the load case (a thin wall in bending on a coarse mesh), since they
would then put the material in the wrong place; from 1.25 times it warns.

## What it was checked against

The integration tests run the tool on steel parts with the real programs:

| Case | Mesh | Expected | Result |
|------|------|----------|--------|
| Block 100 x 50 x 20 mm, clamped at one end, 1000 N across the other: deflection of the full design space, F L³ / 3 E I + 6 F L / 5 G A | coarse | 0.0491 mm | 0.0476 mm |
| Same, half the mass kept: against the plain beam of the same mass (half the width: twice the deflection) | coarse / medium | less than 2 x | 1.67 x / 1.45 x; material moves to the top and bottom, as in an I-beam |
| Bar 100 x 20 x 20 mm pulled with 1000 N: stretch of the full bar, F L / E A | coarse | 1.190 µm | 1.183 µm |
| Same, half the mass kept: against the best there is, a straight member of constant section between the end plates | coarse | 2.12 x | 2.40 x, one straight member on the bar's axis |
| Same bar twisted with 10 N·m: work of the torque on the full bar, T² L / G J with J = 0.1406 a⁴ | coarse | 5.50 N·mm | 5.51 N·mm |
| Same, half the mass kept: a tube of the full width (about 1.5 x; a solid bar of half the area 4 x) | coarse / medium | about 1.5 x | 1.77 x / 1.48 x, a tube with the corners left out |
| Beam 100 x 40 x 10 mm held at both ends, loaded on top: symmetry of the result (centre of mass off the mirror plane) | coarse | 0 | 0.13 mm of 100 mm |
| Same as a half model with a symmetry face: displacement at the load | coarse | as the full model | within 3 % |
| Plate pulled and bent at once, with `symmetry: ["y"]`: centre of mass off the mirror plane | coarse | 0 | 0.04 mm (6.3 mm without the option) |
| Sheet 200 x 100 x 3 mm loaded in its plane: deflection of the full sheet | coarse | 0.0607 mm | 0.0601 mm |
| Plate 100 x 50 x 10 mm loaded in its plane, half kept: compliance against the full plate | coarse / medium / fine | | 2.00 x / 1.86 x / 1.78 x |

The mass kept is within 2 % of `keep_percent` in all of these, the mesh objects are closed solids, and
the exported STL file is watertight.

Two things to read from the table:

- **The gain depends on the load.** Where the load bends or twists the design space, material far from
  the neutral axis does most of the work and the rest can go at little cost: half the block keeps 69 %
  of its bending stiffness, half the bar 68 % of its torsional stiffness. A plate loaded in its own
  plane, or a bar in tension, uses all of its material already: thinning the whole plate to half is as
  stiff as the pattern (2.0 x), and the pattern is the better choice only when the thickness cannot
  change.
- **The mesh decides the detail.** A finer mesh finds thinner members, has a smoother surface and
  spends less on the material kept behind the supports and loads (10 % of the plate's volume on the
  coarse mesh, 7.5 % on the medium one; `keep_depth_mm` sets it). The stepped surface of the kept
  elements also carries a little less than a smooth one, so the remodelled part is usually somewhat
  stiffer than the check says.

## Limits

- **One load case.** All loads act together. A part that must carry several loads at different times
  needs the material each of them asks for; run each case and keep what any of them keeps, or combine
  the loads as they can occur together.
- **Stiffness is the only goal.** The result is the stiffest layout for the mass, not the lightest part
  that keeps a stress, a deflection or a buckling limit. Pick `keep_percent`, look at the check, and
  keep more if the stress is too high. Slender members in compression are not checked for buckling:
  run `analyze_stress` with `analysis: "buckling"` on the remodelled part.
- **No manufacturing constraints.** No draw direction, no minimum hole size, no overhang limit for
  printing, no closed-void rule. `min_member_mm` and `symmetry` are the only controls of the shape, and
  `enclosed_voids` says when a pocket is closed in.
- **The result is a mesh to remodel from.** Its surface is stepped where material was cut and its
  members have no fillets. It is not a manufacturable part and not an editable solid
  (`mesh_to_solid` gives a faceted one). Remodel it and verify the remodelled part.
- **Loads that depend on the layout are not supported.** The part's own weight, centrifugal load and
  thermal stress change as material goes, which this method does not follow. Prescribed displacements
  and spring supports are not offered either.
- **Thin walls.** A design space that is a bar only a few elements across is refused: there is no room
  to move material. A sheet one element thick works when it is loaded in its own plane (the result is a
  pattern cut through the sheet) and is refused when the load bends it, unless a finer mesh puts about
  two elements through it. When the best layout is a thin skin (a tube in torsion, flanges at a low
  `keep_percent`), its walls come out one element thick; the result says so, and a finer mesh gives
  them a thickness.
- **The mesh decides the detail.** Members cannot be thinner than two elements, and the layout changes
  somewhat with the mesh (see the table above). Small features of the design space (fillets, small
  holes) cost elements without helping the layout: leave them out of the design space.
- **Symmetry is as good as the mesh.** The mesh is not symmetric even when the part is, so a symmetric
  problem gives a nearly symmetric result (a few percent of the kept volume differ from side to side).
  `symmetry` centres it but cannot make it exact either. For an exact half, model half the part with
  `symmetry_faces` and mirror the remodelled solid.
- **A local optimum.** The method improves a starting layout step by step. Another mesh or
  `min_member_mm` can give a different layout of nearly the same stiffness.
- **Linear, elastic, no contact**, as `analyze_stress`.
- **Time.** The loop needs some tens of solves. A run that stops at `max_iterations` or `time_limit_s`
  says so; fewer than ten iterations are refused as too few for a usable layout.

## Where the code is

- `openfillet/tools/topology_tools.py`: the `optimize_topology` tool (FreeCAD side: solid, faces,
  material, the programs, the mesh object, the pictures).
- `openfillet/tools/topology.py`: the optimisation in plain Python (filter, update, loop, the cut from
  densities to a shape, surface and smoothing, STL, the CalculiX input with one material per density
  level and the reader of the element energies). It uses `fem.py` for the mesh, loads and supports.
- Tests: `tests/test_topology.py` (no FreeCAD, no solver: every step, and the loop against a formula
  with a known best design) and `tests/freecad/test_topology_freecad.py` (the cases in the table above
  and the refusals, with the real Gmsh and CalculiX).
