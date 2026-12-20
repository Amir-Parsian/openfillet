# Stress analysis (FEA)

`analyze_stress` answers "will this part hold?". It runs a **linear static finite element analysis** of one
solid: you say which faces are held and which carry loads, and it reports the highest stress and where it
is, how far the part bends, and the safety factor against yielding. A colour plot of the stress comes
with the result, so the copilot (with a vision model) and you can see where the part is loaded.

It uses the same programs as FreeCAD's FEM workbench: **Gmsh** to mesh the part and **CalculiX** (`ccx`)
to solve. They run directly, without FEM objects in the document, so the design tree, exports and
mass properties stay as they were.

It is a design check, not a certification. Read [Limits](#limits) before you rely on a number.

## Using it

In chat, ask in your own words:

- *"The bracket is bolted at the two holes. Will it hold 200 N hanging from the end?"*
- *"Fix the base plate and put 0.5 MPa on the top. What's the safety factor in aluminium 6061?"*
- *"Thicken the arm until the safety factor is at least 2."*
- *"How much does the shelf sag under its own weight in PLA?"*

The copilot looks up the faces with `get_topology`, assigns or asks for a material, runs the analysis,
looks at the plot, and reports the numbers. To make a part stronger it changes the geometry where the
stress is high (a thicker section, a larger fillet, a rib) and runs the analysis again until the safety
factor reaches the target: 2 when you give none, more for printed plastics and uncertain loads. It uses
a coarse mesh while it iterates and a medium or fine one to confirm.

Ctrl+K "stress", "fea" or "safety factor" writes a starter request.

## Inputs

| Parameter | What it is |
|-----------|------------|
| `object` | The solid to analyse: a Part feature, a PartDesign Body, a fused part. One solid only; fuse touching parts first. |
| `fixed_faces` | Faces held completely (no movement): where the part is bolted, clamped, welded or resting on its support. At least one. |
| `loads` | A list of loads, each on one or more faces: `force` in N, spread evenly over the faces, along `direction` (global axes, e.g. `[0, 0, -1]` for down) or, without a direction, pushing into the faces; or `pressure` in MPa pushing into the faces (negative pulls; 1 bar = 0.1 MPa). |
| `gravity` | `true` adds the part's own weight along -Z (needs a density). |
| `material` | Optional material for this analysis, instead of the one assigned with `set_material`. |
| `youngs_modulus_gpa`, `poisson_ratio`, `yield_strength_mpa` | Optional overrides, for materials without these values or custom ones. |
| `mesh` | `coarse` (seconds), `medium` (default) or `fine` (closer stresses at fillets and holes; up to a few minutes). |
| `plot` | `stress` (default), `displacement` or `none`. |
| `view` | The plot's camera: `iso` (default), `front`, `back`, `top`, `bottom`, `left`, `right`. |

Units are millimetres, newtons and megapascals (N/mm²) throughout.

**Choosing supports.** Fix the faces that really touch whatever holds the part: the inside of a bolt
hole, the face clamped in a vice, the bottom of a foot. A fixed face cannot move at all, which is stiffer
than any real bolt or clamp, so stresses right at its edges come out too high (see below). Fix too little
and the part is free to move: the analysis then stops with an error that says so.

**Choosing loads.** Put each load on the faces it acts on: a hanging weight on the face it hangs from, a
screw's pull on the face under the screw head, fluid pressure on the wetted faces. Split a force between
faces by giving it once over all of them. A load cannot act on a fixed face.

**Material.** `analyze_stress` takes Young's modulus, Poisson's ratio and yield strength from the
material assigned with `set_material` (see [Materials](materials.md)): the built-in table, or FreeCAD's
material library on FreeCAD 1.0+. When a material has no Poisson's ratio, a typical value is assumed and
the result says so (0.38 for plastics, 0.35 for wood, 0.3 otherwise). Materials without a yield strength
(grey cast iron, woods, MDF) get no safety factor.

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
- **Warnings** cover peaks at supports, stress above yield, and large deflections (more than 5 % of the
  part's size or half its smallest dimension), where a small-deformation analysis is only approximate.
- **The plot** colours the part's surface by von Mises stress (or displacement) in 12 bands from blue
  to red, with the band limits in a legend, the part's edges, a ring at the maximum (dashed and marked
  "behind" when the maximum is on a side turned away from the camera), the supports and loaded faces,
  and the safety factor. It is drawn on the server, so it works in the web app, the CLI and the MCP
  server.

The result summary is stored on the object in a hidden property (`CopilotStress`) and saved with the
document. `stress_results` returns it later, with `stale: true` when the part has changed since, so
follow-up questions don't need another solve. The analysis is one undo step, like any change the
copilot makes.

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
5. The results are read in plain Python: peaks, locations, faces, safety factor, the equilibrium check
   and the plot.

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

Deflections converge quickly with 10-node elements; peak stresses at fillets, holes and notches need a
finer mesh. When a number decides something, run the analysis again with `mesh: "fine"` and compare: if
the peak changes by more than a few percent, the mesh is not fine enough there (or the peak is a
singularity, see below).

## Limits

- **Linear elastic, small deformation.** Stress is proportional to load and the geometry does not change
  under it. Plastic yielding, large deflections, buckling, creep and fatigue are not modelled. A safety
  factor against yield says nothing about buckling of thin walls or slender columns, or about fatigue
  under repeated loads.
- **Isotropic material.** 3D-printed parts are weaker between layers, and wood is much weaker and softer
  across the grain; the analysis uses the solid material's values (along the grain for wood). Keep a
  larger safety factor for them.
- **One solid, no contact.** Assemblies, bolts, press fits and parts that only touch are not analysed;
  analyse one part at a time with its supports and loads as faces.
- **Only fixed supports.** A face is either free or held in all directions. Sliding supports, springs,
  bolt preload and symmetry planes are not offered; a fixed face is stiffer than a real support.
- **Loads are uniform over their faces.** Forces are spread evenly over the area of the faces given;
  concentrated loads on a point or an edge are not offered (they would give infinite stress anyway).
- **Singularities.** Sharp re-entrant corners and the edges of fixed faces have stresses that grow with
  every mesh refinement; the value there depends on the mesh, not on the part. Round the corner (a real
  part always has some radius) or read the stress a little away from it.
- **Mesh sensitivity.** Results come from a mesh of tetrahedra; very small features (text, tiny fillets)
  make the mesh large and slow or exceed the node limit, so remove details that carry no load before you
  analyse.
- **The plot is a picture.** In the web app it shows under the tool step in the chat; the 3D view itself
  is not coloured by the results yet.
- **A check, not a certification.** Use it to compare designs and find weak spots early. Parts whose
  failure can hurt someone need proper engineering analysis, standards and testing.

## Where the code is

- `openfillet/tools/fem_tools.py`: the `analyze_stress` and `stress_results` tools (FreeCAD side:
  solid, faces, material, finding the programs, storing results).
- `openfillet/tools/fem.py`: everything between the programs, in plain Python (Gmsh script and mesh
  reader, loads, CalculiX input, result files, summary).
- `openfillet/scene/fem_plot.py`: the plot (coloured mesh, legend and marker), drawn by the software
  renderer in `openfillet/scene/raster.py`.
- Tests: `tests/test_fem.py` (no FreeCAD; the end-to-end tests run when Gmsh and CalculiX are on `PATH`)
  and `tests/freecad/test_fem_freecad.py` (real parts against the analytic solutions above).
