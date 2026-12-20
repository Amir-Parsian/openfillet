# Assemblies

The copilot can put several parts together, mate them with joints, check them for collisions and list
them in a bill of materials. Ask in plain language, for example:

- *"Make an assembly of the housing, the bearing and the shaft. Fix the bearing in the housing bore,
  flush with the top face, and put the shaft through the bearing, flush with its face."*
- *"Add four M5 bolts from bolt.step into the holes of the plate."*
- *"Do any parts collide? Which ones are closer than 0.5 mm?"*
- *"Write a bill of materials to bom.csv."*

It uses FreeCAD's Assembly workbench (FreeCAD 1.0 and newer), so the result is an ordinary FreeCAD
assembly: you can open it, drag parts, edit joints and add your own in the Assembly workbench.

## How it works

1. **`create_assembly`** makes the assembly with its joint group.
2. **`add_part`** adds a part as an `App::Link` to an object in the document, or to a file it imports
   (STEP, IGES, BREP, STL, FCStd; in the web app, a file in the project). The source object is hidden
   and the link shows it, so a part used several times shares one geometry. Adding the same file
   again reuses the first import. Instances are labelled `Bolt_1`, `Bolt_2` and so on. The first part
   is grounded (fixed in place) unless you say otherwise.
3. **`add_joint`** mates two parts and runs the solver. Each joint has a coordinate system on each
   part, set by the reference the copilot picks:

   | Reference | Joint origin | Joint axis |
   |---|---|---|
   | planar face | the face's centre | its normal |
   | cylindrical face | on the axis, level with the face's centre | the axis |
   | conical face | the cone's apex | the axis |
   | circular edge | the circle's centre | the circle's axis |
   | straight edge | its midpoint | the edge direction |
   | vertex | the vertex | the part's Z axis |
   | whole part | the part's origin | the part's Z axis |

   Joint types: fixed, revolute, cylindrical, slider, ball, distance, parallel, perpendicular,
   angle, rack and pinion, and gears. `grounded` fixes a part in place.

   - `orientation` sets which way the parts face: `aligned` for flush faces or coaxial parts
     pointing the same way, `opposed` for faces in contact. `auto` keeps whichever is closer to
     the current position, which is FreeCAD's default.
   - `offset` moves the second part along the first reference's direction, so with faces in
     contact a positive offset leaves a gap. `angle` turns it about the joint axis. For a distance
     joint, `offset` is the distance; for an angle joint, `angle` is the angle.

   The tool returns the new global placements of the parts that moved, and the remaining degrees of
   freedom. That number is an estimate: 6 per free part minus what each joint removes, without
   detecting redundant joints. Parts that no joint connects to a grounded part are listed. If the
   solver fails, or the result doesn't satisfy the joint (within 0.001 mm), the joint isn't added
   and the parts stay where they were.

4. **`check_interference`** checks every pair of parts (or the objects you name) in their assembly
   positions. It reports collisions with the overlap volume, location and size, touching parts, and,
   with `clearance`, pairs closer than that. Bounding boxes rule out most pairs first; the 50-part test
   assembly takes about 0.3 s. Touching is normal for mating faces; an overlap volume is a collision.
5. **`bill_of_materials`** lists one row per distinct part with its quantity, label, source file,
   size, and, when the part has one, its material and mass. Links to the same object count as
   one part. Parts inside sub-assemblies are listed with their total quantities (`flatten=false`
   lists the sub-assemblies instead). With a `.csv` or `.md` path it writes the table to a file; in
   the web app the file appears in the project's file list.
   Standard parts ([standard-parts.md](standard-parts.md)) also show their designation, such as
   `ISO 4762 M5x16`; screws that `fasten` adds are links to one part, so they are counted.

Materials are the ones `set_material` assigns (see [Materials, mass and inertia](materials.md)). A
material set on a source part applies to all its links; a link can also have its own, and then gets a
row of its own. `mass_properties` gives the assembly's total mass, centre of mass and inertia, with
each link counted once per instance.

`measure`, `get_topology` and `check_interference` work on the parts in their assembly positions, so
the copilot can check how parts meet after a joint has moved them. In the web app's 3D viewer, an
assembly is shown part by part, so a picked face names the part (`Bearing_1: Face3`) and "mate this
face with that one" works.

## Downloads and exports

STEP exports keep the assembly's structure: each part is a component, and repeated parts are
instances of one shape. If the whole assembly was moved, it's wrapped in one more level so that other
CAD tools still place it correctly; STEP readers ignore the placement of a top-level assembly. Mesh
formats (STL, OBJ, 3MF, PLY) and BREP get every part in place. In the web app, **Download** does the
same for the project's model.

## FreeCAD versions

- **FreeCAD 1.0 and newer**: everything above. The Assembly workbench's Python API changed after 1.0
  (joint references are rooted at the part instead of the assembly), and the copilot handles both.
  All Assembly workbench calls are in `openfillet/tools/assembly_api.py`.
- **FreeCAD 1.0** (seen with 1.0.0; the current release doesn't have the problem): undoing the creation of a link or a
  joint corrupts the document, and FreeCAD can crash at the next change. To avoid that, `add_part` and `add_joint` create the new object in
  an undo step of its own, "Copilot: add_part (prepare)", before linking it in the tool's main step.
  Each is safe to undo. The copilot's undo and **Undo turn** treat the pair as one step; in
  FreeCAD's own Edit menu it takes two **Undo**s.
- **FreeCAD 0.21** has no Assembly workbench. `create_assembly` makes a plain `App::Part` container
  instead: `add_part` (with `position` and rotation), `check_interference` and `bill_of_materials`
  work, and `add_joint` explains that joints need FreeCAD 1.0.

## Limits

- Joint limits (minimum and maximum lengths and angles), screw and belt joints, and editing an
  existing joint aren't covered by the tools yet; the copilot can delete a joint and add it again,
  or use `run_python`.
- Sub-assemblies are treated as rigid parts by the joints; the interference check and the bill of
  materials look inside them.
