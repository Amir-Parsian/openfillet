# Assemblies

The copilot can put several parts together, mate them with joints, check them for collisions and list
them in a bill of materials. Ask in plain language, for example:

- *"Make an assembly of the housing, the bearing and the shaft. Fix the bearing in the housing bore,
  flush with the top face, and put the shaft through the bearing, flush with its face."*
- *"Add four M5 bolts from bolt.step into the holes of the plate."*
- *"Do any parts collide? Which ones are closer than 0.5 mm?"*
- *"Write a bill of materials to bom.csv."*
- *"Limit the lid's hinge to 0 to 110 degrees. Does it open that far without hitting the hinge?"*
- *"Show the assembly exploded and make an exploded drawing with balloons."*
- *"Lay the parts out on a board."*
- *"Let the lid fall shut: how fast does it hit the stop?"* (see [Dynamic simulation](dynamics.md))
- *"Import gearbox.step as an assembly; how many of each part are there?"*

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
   angle, and four that couple other joints: rack and pinion, screw, gears and belt. `grounded`
   fixes a part in place.

   - `orientation` sets which way the parts face: `aligned` for flush faces or coaxial parts
     pointing the same way, `opposed` for faces in contact. `auto` keeps whichever is closer to
     the current position, which is FreeCAD's default.
   - `offset` moves the second part along the first reference's direction, so with faces in
     contact a positive offset leaves a gap. `angle` turns it about the joint axis. For a distance
     joint, `offset` is the distance; for an angle joint, `angle` is the angle.
   - Couplings: `rack_pinion` takes the pinion's pitch `radius`; `gears` and `belt` take both pitch
     radii (`radius`, `radius_b`; gears turn opposite ways, a belt's pulleys the same way); `screw`
     takes the `pitch` (lead: how far the nut moves per turn). A screw or rack-and-pinion joint
     couples a turning part with a sliding one, and FreeCAD ignores it unless one of the two parts
     has a slider joint, so the copilot refuses it until that slider exists. Helical gears on
     parallel axes are a `gears` joint like spur gears. Crossed helical gears (axes that cross
     without meeting) are a `gears` joint with `radius` and `radius_b` in the ratio of the teeth
     and `hand`, the hand of their teeth (`right`, the default, or `left`; if the two gears differ,
     that of the one with the larger helix angle). A worm drive is the same with the ratio
     starts : teeth (1 and 30 for a single-start worm and a 30-tooth wheel; the smaller one is the
     worm) and the worm's thread hand. Hypoid gears (offset bevel gears, as in a car's rear axle) are a
     `gears` joint with the radii in the ratio of the teeth and `hypoid: true`.
   - Limits: revolute and cylindrical joints take `min_angle` / `max_angle` (degrees), slider and
     cylindrical joints `min_length` / `max_length` (mm). They are on FreeCAD's own scale, which the
     result reports as `position`: the angle of the second part's joint coordinate system about the
     joint axis (-180 to 180 degrees), and the distance between the two joint origins along it. So
     "0 to 110 degrees from where it is now" with `position.angle` 20 is `min_angle` 20,
     `max_angle` 130 (angles stay within -180..180). The solver keeps the joint within its limits.

   The tool returns the new global placements of the parts that moved, and the remaining degrees of
   freedom. That number is an estimate: 6 per free part minus what each joint removes, without
   detecting redundant joints. Parts that no joint connects to a grounded part are listed. If the
   solver fails, or the result doesn't satisfy the joint (within 0.001 mm), the joint isn't added
   and the parts stay where they were.

4. **`edit_joint`** changes a joint in place instead of deleting and adding it again: its
   references, type, orientation, offset, angle, coupling values, limits (`clear_limits` removes
   them), label, or `suppressed`. Only what you pass changes, the assembly is solved again, and the
   result is the same as `add_joint`'s. If the solver fails, nothing changes.
5. **`check_interference`** checks every pair of parts (or the objects you name) in their assembly
   positions. It reports collisions with the overlap volume, location and size, touching parts, and,
   with `clearance`, pairs closer than that. Bounding boxes rule out most pairs first; the 50-part test
   assembly takes about 0.3 s. Touching is normal for mating faces; an overlap volume is a collision.
6. **`bill_of_materials`** lists one row per distinct part with its quantity, label, source file,
   size, and, when the part has one, its material and mass. Links to the same object count as
   one part. Parts inside sub-assemblies are listed with their total quantities (`flatten=false`
   lists the sub-assemblies instead). With a `.csv` or `.md` path it writes the table to a file; in
   the web app the file appears in the project's file list. With `cost_batch` (a number of
   assemblies) it adds each part's rough unit and line cost; see [part-cost.md](part-cost.md#quote-sheets).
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

## Mating parts by hand

In the app you can put an assembly together without the copilot:

1. Select two or more parts (Shift-click) and click **Assembly** in the ribbon. The first one is grounded. Select
   another part later and **Add part** puts it in.
2. Click **Mate** and pick a face or an edge on each of two parts: flat faces meet at their centres, round faces and
   circular edges share their axis (the table [above](#how-it-works) says where each puts the joint). The second part
   comes to the first.
3. Choose the joint: fixed, revolute, slider, cylindrical, ball or distance. The 3D view shows where the part
   goes. **Flip** turns it round; the offset leaves a gap. **Limit the motion** sets how far the joint turns or slides,
   and the form says where it is now on that scale.
4. **Mate** applies it, as one version.

Joints show as round buttons in the 3D view (**Joints** hides them). Click one, or the joint in the design tree, to
**Edit** it (pick a new face or edge on each part to move it), **Flip**, **Suppress** or **Delete** it. **Ground** fixes the
selected part in place, or frees it. **Pattern** repeats a part of the assembly, and **Move** drags one that no joint
holds.

The other joints (parallel, perpendicular, angle, rack and pinion, screw, gears, belt) are made by asking
the copilot; here they can be suppressed and deleted. Mating needs FreeCAD 1.0 or newer.

## Motion studies

**`motion_study`** drives one revolute, slider or cylindrical joint through a range, solves the
assembly at each step, and checks the parts that move against the others. Ask, for example, *"Does
the lid open to 110 degrees without hitting the hinge?"*:

- The range is `start` to `end` on the joint's `position` scale (degrees or mm), or measured from the
  current position with `relative`. Without them it is the joint's limits. `steps` (default 12)
  divides it evenly; a cylindrical joint turns, or slides with `motion=slide`.
- Parts joined to the moving one follow, as they would when you drag it in FreeCAD: a lid's handle,
  a slider-crank's rod. A screw joint moves its nut.
- Gears and belt joints are followed too: the other gear or pulley turns on its own revolute (or
  cylindrical) joint by the ratio of the pitch radii, the opposite way for gears and the same way
  for a belt, and so on down a gear train. FreeCAD's solver fails when a joint coupled by gears or
  a belt is held at an angle, so during the study those couplings are suppressed and the coupled
  joints are turned by the study instead; `couplings` in the result lists them. A coupled part
  needs a joint to turn on, and only one of two coupled joints can be driven.
- Planetary (epicyclic) trains are followed as well. A planet gear on a revolute joint to a carrier
  arm turns relative to the arm, which turns on its own joint about the sun's axis; each coupling
  in `couplings` names the part it turns relative to (`relative_to`). Hold one member and drive
  another: with the ring held (grounded, or fixed to the frame with a fixed joint), driving the sun
  turns the carrier by sun × r_sun / (r_sun + r_ring), and driving the carrier turns the sun. With
  nothing held, drive two of them (a differential). Mesh the planet with the ring gear through a
  `belt` joint (planet radius, ring radius): an internal mesh turns both the same way, as a belt does.
  The study stops with an error when nothing holds the train ("nothing holds ...") or when the
  gears lock it.
- Compound trains work too. Parts joined by fixed joints turn as one body: a stepped planet made of
  two gears fixed together (only one of them needs the revolute joint to the carrier), or a carrier
  with the next stage's sun fixed to it, so stages run in series. A gear may also turn on a different
  moving part from the gear it meshes with, as long as its axis is that other carrier's axis of
  rotation (a sun on a bearing in the previous stage's carrier, say): the mesh is then taken
  relative to the carrier that holds the other gear.
- Bevel gears are followed too: a `gears` joint between gears whose axes meet at an angle (a
  right-angle drive, a bevel differential). Each gear turns about its own joint's axis, by the ratio
  of the pitch radii; the side of the meeting point each gear is on, taken from the joint's
  references, sets which way (the `ratio` in `couplings` is the second gear's turn per the first's,
  each about its axis). A differential's spider gears turn on pins in the carrier: hold one
  wheel (drive its joint with `also`) or drive both, and the study turns the other wheel and the
  spiders.
- Helical gears on parallel axes turn like spur gears. Crossed helical gears too: a `gears` joint
  between gears whose axes cross at any angle without meeting. The second gear turns by the ratio of
  the radii (the teeth); which way follows from the `hand` of the teeth and the side of the other gear
  each is on.
- Hypoid gears too, when the joint has `hypoid: true`: they turn like bevel gears, by the ratio of
  the radii (the teeth), the way the side of the crossing each gear is on says (taken from where
  each axis passes closest to the other); `hand` is not used.
- Worm drives too, the same way: the wheel turns starts/teeth of the worm's turn, which way the
  worm's `hand` and its side of the wheel say. The study can also turn the worm from the wheel,
  which a real self-locking worm would not allow.
- Rack and pinion too: a `rack_pinion` joint (the rack as `a`, the pinion as `b`). Turning the pinion
  slides the rack along its slider joint by the pitch radius times the turn (2π × radius per turn), and
  driving the rack's slider turns the pinion. With the rack fixed and the pinion on a carriage that
  slides along it (a gantry), turning the pinion moves the carriage. The side of the pinion the rack
  is on, taken from the joint's rack reference, sets which way; `couplings` gives `mm_per_turn`.
- For each step the result gives the value, the collisions (pairs with an overlap volume, and with
  `clearance` pairs closer than that), the smallest clearance between a moving part and a part that
  stays put (pairs that touch, such as a pin in its hole, are left out), and the placements of the
  parts that move (the first six by name). `first_collision` is the first step with a collision.
  `objects` limits the check to some parts.
- If the other joints stop the motion, or the solver fails, the study ends there and `blocked`
  says at which step.
- `frames` renders that many steps (the first collision included) with the server's renderer and
  returns them as one picture, left to right and top to bottom; `path` writes them as an animated
  GIF (12 frames unless you say otherwise). In the web app the GIF appears in the project's files.
- `also` drives more joints together with the first one, over the same steps: each from its own
  `start` to its `end` (`relative` per joint). An XY stage moves diagonally; a two-joint arm's
  shoulder and elbow turn at once. Each step lists the other joints' values under `also`.
- Afterwards everything is as it was: the joints, the parts' placements and the joints' limits.

How it works: FreeCAD 1.1 has a Simulation (Assembly_CreateSimulation), but it needs its task panel
in the GUI and FreeCAD 1.0 doesn't have it, so the study solves step by step instead. While it runs,
the driven joint is a Fixed joint whose first coordinate system is detached (`Detach1`) and turned
about, or moved along, its Z axis to each value. Large turns are solved in steps of at most 15
degrees, so the solver follows the motion instead of jumping to another solution. The joint's
type, label and placement are put back at the end. With `also`, every driven joint is held that
way and the assembly is solved once per increment, so the joints move together.

## Exploded views and parts on a board

An assembly can be shown in three ways: assembled, **exploded** (its parts moved apart along their
joints) and on a **board** (every part on its own, lying flat side by side). The model is the same
in all three: the assembly's parts and joints are not touched.

![The parts of a small machine lying side by side on a board](images/assembly-board.png)

| Where | Exploded | On a board | Assembled again |
|---|---|---|---|
| App and FreeCAD add-on: the ribbon's **Assembly** group | **Explode** | **Board** | **Assemble** |
| Copilot, MCP: `explode_assembly` | `layout="exploded"` (the default) | `layout="board"` | `collapse=true` |
| Command line | `openfillet explode model.FCStd` | `openfillet explode model.FCStd --board` | `openfillet explode model.FCStd --assemble` |
| `openfillet chat` | `/explode` | `/board` | `/assemble` |

**The buttons.** The Assembly group is in the ribbon when the model has one assembly and nothing is
selected, and when a part of an assembly (or the assembly, or one of its views) is selected. One
click shows the view and fits it in the 3D view; the button of the view that is shown stays
pressed, and **Assemble** is off while the assembly is shown as it is. Each click is one undo step,
and the copilot is told about it with your next message. With several assemblies in the model,
select a part of the one you mean.

**The command line.** `openfillet explode` opens a FreeCAD document, shows its assembly the way you
ask and prints what it did. It keeps the result only where you say so:

```bash
openfillet explode gearbox.FCStd --image exploded.png                 # a picture of the exploded view
openfillet explode gearbox.FCStd --board --image parts.png --view top # the parts on a board, from above
openfillet explode gearbox.FCStd --board --save gearbox-parts.FCStd   # the document with the board in it
openfillet explode gearbox.FCStd --assemble --save gearbox.FCStd      # remove the views again
```

`--assembly NAME` picks one of several assemblies, `--spacing 2` doubles the gaps, `--no-plate`
leaves the plate out, `--view` is `iso`, `top`, `front`, `right`, `back`, `left` or `bottom`, and
`--json` prints the tool's result instead of the summary. A view that is already in the file keeps
its spacing unless you give one. In `openfillet chat`, `/explode`,
`/board` and `/assemble` (each with an optional assembly name) do the same in the open document.

### Exploded

**`explode_assembly`** shows an assembly with its parts apart, for screenshots and drawings,
without moving the assembly's parts or changing its joints. It makes an exploded copy, an
`App::Part` named `Exploded` with a link to each part, shows it and hides the assembly:

- Automatic (the default): starting from the grounded parts, each part moves along the axis of the
  joint that holds it, away from the part it is joined to, far enough to clear it plus a gap; parts
  joined to a part that moved move with it. Parts leaving the same part in the same direction are
  stacked so they don't end up inside each other, and parts no joint reaches move outwards from the
  assembly's centre. `spacing` scales the gaps.
- Explicit: `steps` is a list of moves, each `{parts, direction, distance}`, applied in order. With
  `steps` the automatic explode is off unless you also pass `auto=true`.
- The result lists each part's move (direction, distance, and which joint chose it) and any parts
  that still overlap.
- `capture_view` (and the 3D view in the app) show the exploded copy. `create_drawing` draws it
  when it is the visible model (or with `objects=["Exploded"]`), with the assembly's parts list
  and balloons on the parts where they are in the exploded view.
- Running `explode_assembly` again redoes the view from the assembly as it is now, in the same
  copy. It keeps the `spacing` and the `steps` it was given (so **Explode** after **Board** shows
  your exploded view again) until you pass a new `spacing`, new `steps` or `auto`.
  `collapse=true` removes the copy and shows the assembly again; if a drawing shows the copy, it
  is hidden instead.

Sub-assemblies move as one part. The exploded copy's bill of materials is the assembly's.

### On a board

**`explode_assembly`** with `layout="board"` lays the parts out as a parts overview. It makes a
second copy, an `App::Part` named `Board` with a link to each part, and a thin plate under them:

- Every part is on its own, sub-assemblies opened up: nine parts in the assembly are nine parts on
  the board. Identical parts lie next to each other.
- Each part lies flat: its smallest size becomes its height, and its longest side runs along the
  board (a shaft modelled upright lies on its side; a plate stays on its face). The result says
  for each part whether it lies `as modelled` or `on its side`, where it is and how big it is.
- The parts are in rows, the deepest at the back, with a gap between them and around them of a
  fifth of the average part size. `spacing` scales the gap (`0` puts the parts edge to edge).
- The board is in the XY plane under where the assembly is, so the usual views work: **Top** looks
  straight down on the parts.
- The plate (`board=false` leaves it out) is drawn in the 3D view and in screenshots, but it is not
  part of the model: downloads, exports, slicing, the interference check, drawings and the bill of
  materials leave it out. While the board is shown, a download holds the parts as they lie on it.
- `create_drawing` draws the board when it is the visible model (or with `objects=["Board"]`), with
  the assembly's parts list and a balloon on each part.
- The board and the exploded view take turns: showing one hides the other, and `collapse=true`
  removes both (and the plate). A board that is shown again keeps its `spacing` and stays with or
  without its plate until you pass them.

### Exploded views on drawings

`create_drawing` with `exploded=true` draws the assembly as it is in the orthographic views and
exploded in the isometric view (added if you didn't ask for one), with the parts list and the
balloons on the exploded view. It uses the assembly's exploded copy, or makes one with the
automatic explode (hidden, so the model still shows the assembly). Thin chain lines (trails) run
from each moved part back to where it sits in the assembly; `trails=false` leaves them out. The
trails are drawn by the built-in PDF, SVG and DXF export (layer CENTER), not by TechDraw's own
export.

## Assemblies from STEP files

**`import_assembly`** turns a multi-body STEP file (from another CAD system, or IGES and BREP) into
an assembly:

- Every solid in the file becomes a part, where the file puts it: the file's own structure
  (sub-assemblies, instances and their placements) is followed down to the solids, and a body made
  of several solids is split.
- The first solid is grounded, so joints, `check_interference`, `motion_study` and
  `bill_of_materials` work on the assembly straight away.
- Identical solids become links to one hidden source part, so the bill of materials counts them.
  Identical means the same volume, area, vertex count and moments of inertia, and a rotation and
  translation that puts every vertex of one on a vertex of the other (found from the principal
  axes of inertia, or from the file's own instances). A mirror image is a different part.
  `merge_identical=false` keeps one part per solid.
- The imported objects are replaced by the source parts, labelled with the names in the file.

## Mass, centre of gravity and inertia

**`assembly_properties`** adds up the parts' masses from their materials (`set_material`), or from
`density` (kg/m³) for parts without one:

- `mass_kg` and `center_of_gravity` (mm, global coordinates);
- `inertia_kg_mm2`: the inertia tensor about the centre of gravity in the global axes, the principal
  moments (smallest first) and their axes; with `point`, the tensor about that point; with `axis`, the
  moment about that axis through `point` (or through the centre of gravity): a rotor's inertia about its
  shaft, what a motor has to spin up;
- `parts`: each part's mass, centre of gravity and material; parts without a material or density
  are listed under `not_included`;
- `freedom` (assemblies with joints): each part's state, `grounded`, `held` (joints lead to a
  grounded part), `floating` (joints, but none to ground) or `free` (no joints), its joints and an
  estimate of the motion they leave it (6 minus what its joints remove).

## Editing and patterning parts

**`edit_part`** changes a part of an assembly:

- `remove: true` deletes the part and every joint on it.
- `source` swaps what the part shows for another object or a file, keeping its placement and its
  joints. Joints on faces the new part does not have (by number: `Face3` must exist) are suppressed
  and listed; re-pick them with `edit_joint`. Faces keep their numbers when the new part is the same
  shape with other sizes (a longer bolt, a thicker plate).
- `grounded` grounds the part or frees it.
- `position`, `rotation_axis` and `rotation_angle` move it (assembly coordinates). Joints solve it
  back where they hold it; a grounded part stays where it is put, and parts held to it follow.
- `label` renames it.

**`pattern_part`** copies a part in a row (`count`, `spacing`, `direction`), a grid (with `count2`,
`spacing2`, `direction2`) or around an axis (`axis`, `center`, `angle`: 360° spaces them evenly all
round, a smaller angle puts the last one at that angle). The copies are links to the same part, so
the bill of materials counts them, and each is held to the original by a fixed joint, so moving the
original moves the pattern (`attach: false` leaves them free).

## Holes that line up

**`check_interference`** with `holes: true` also looks at the cylindrical holes of parts that touch:
holes whose axes are parallel, end to end within 0.5 mm along the axis and less than the larger
radius apart are meant to line up. Each pair is `aligned`, `offset` (the axes are more than 0.01 mm
apart: a bolt or dowel would bind; `passage` is the diameter still clear through both) or `size` (the
diameters differ: often intended, a clearance hole over a tapped one, but worth a look). Offset holes
make `ok` false.

## Downloads and exports

STEP exports keep the assembly's structure: each part is a component, and repeated parts are
instances of one shape. If the whole assembly was moved, it's wrapped in one more level so that other
CAD tools still place it correctly; STEP readers ignore the placement of a top-level assembly. Mesh
formats (STL, OBJ, 3MF, PLY) and BREP get every part in place. In the web app, **Download** does the
same for the project's model.

## FreeCAD versions

- **FreeCAD 1.0 and newer**: everything above, joint limits, screw and belt joints, motion studies
  and exploded views included. The Assembly workbench's Python API changed after 1.0
  (joint references are rooted at the part instead of the assembly), and the copilot handles both.
  All Assembly workbench calls are in `openfillet/tools/assembly_api.py`.
- **FreeCAD 1.0** (seen with 1.0.0; the current release doesn't have the problem): undoing the creation of a link or a
  joint corrupts the document, and FreeCAD can crash at the next change. To avoid that, `add_part` and `add_joint` create the new object in
  an undo step of its own, "Copilot: add_part (prepare)", before linking it in the tool's main step
  (`explode_assembly` does the same for its links).
  Each is safe to undo. The copilot's undo and **Undo turn** treat the pair as one step; in
  FreeCAD's own Edit menu it takes two **Undo**s.
  Redoing the removal of a link or a joint has the same problem, so removing takes two steps as well:
  `explode_assembly` with `collapse`, `edit_part` with `remove` and `delete_objects` first unlink what
  they remove in a "(prepare)" step. Undoing both brings the objects back with their links; after one
  **Undo** in FreeCAD's Edit menu they are back but still unlinked, and the second restores the links.
  Gears and belt joints crash FreeCAD 1.0's solver, so `add_joint` and `edit_joint` refuse them there;
  they need FreeCAD 1.1 or newer.
- **FreeCAD 0.21** has no Assembly workbench. `create_assembly` makes a plain `App::Part` container
  instead: `add_part` (with `position` and rotation), `check_interference` and `bill_of_materials`
  work, and `add_joint` explains that joints need FreeCAD 1.0.

## Limits

- `assembly_properties` takes the parts as solid and of one material each; hollow purchased parts
  modelled solid, and parts without a material, make it wrong. Its degrees of freedom are an estimate
  that ignores redundant joints.
- `edit_part` matches joints to the new part by face number only; a face with the same number may be a
  different face of the new part. Check the result, and re-pick joints with `edit_joint`.
- `pattern_part` copies one part at a time; joints of the original are not copied (the copies are
  fixed to it).
- The hole check sees cylindrical holes in parts that touch (or overlap, or are within `clearance`),
  at least half round; slots, threaded holes modelled as helices, tapered holes and holes in parts a
  gap apart are not checked.
- Limits are on FreeCAD's scale (see `position` above), not "from where the part is now". Angles are
  -180 to 180 degrees, so a range that crosses 180 can't be expressed with one pair of limits.
- A motion study drives its joints at evenly spaced values; it doesn't simulate time,
  forces or contact, and it doesn't stop parts at a collision: they pass through each other, and the
  result says from which step. Collisions between steps are not seen, so use enough steps for thin
  parts. For motion over time under gravity, motors, springs and contact, see
  [Dynamic simulation](dynamics.md). It follows the same gears, belt, rack-and-pinion and screw joints
  and reports what they transmit (torque, tooth force), and it holds distance, parallel,
  perpendicular and angle joints.
- Through gears and belts a motion study follows coupled parts whose axes are parallel, bevel
  gears whose axes meet, and crossed helical gears, worm drives and hypoid gears whose axes cross
  without meeting. A `gears` joint between crossed axes is taken as crossed helical gears meshing
  where the axes come closest unless it has `hypoid: true`, so hypoid gears without it can turn
  the wrong way. Belts between axes at an angle stop the study with an error. When the two gears of
  a pair turn on different moving parts and neither gear's axis is the other part's axis of
  rotation, the gears could not stay in mesh, and the study stops with an error. Those errors come
  only from couplings the study turns: couplings that nothing driven turns, followable or not, are
  listed under `couplings_not_followed`.
- Moving parts are not checked for clearance against each other (most move together), only for
  collisions.
- An exploded copy and a board are snapshots: if you move the assembly's parts or add parts, run
  `explode_assembly` (or click **Explode** or **Board**) again. It doesn't create FreeCAD's own
  exploded view objects (Assembly_CreateView), and sub-assemblies are not exploded inside (on a
  board they are opened up).
- On a board, parts are turned in quarter turns onto their flattest side by their bounding box, and
  placed in the order of their size. Nothing checks that a part would rest that way, and the layout
  is for looking at the parts: it is not a nesting for cutting or a print bed.
- A few hundred parts work well, but plan for up to about 60 joints in one assembly: FreeCAD's solver gets
  slow beyond that. Measured figures:
  [Large and slow models](performance.md).
- Sub-assemblies are treated as rigid parts by the joints; the interference check and the bill of
  materials look inside them.
