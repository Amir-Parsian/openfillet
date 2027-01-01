# Designing and planning a part for 3D printing

Two tools make a part efficient to print: cheap in filament, quick, strong where it has to be, and likely
to succeed the first time.

- `plan_print` reads one part and returns a print plan: which way up to print it, the slicer settings for
  your goal and material, and the changes to the design that would save material, time or a failed print,
  with the faces and edges involved and what each change saves.
- `print_guidelines` returns the design rules a printed part is modelled by: the thinnest wall, how much
  larger to model a hole, the gap between mating parts, the steepest overhang, and so on, as numbers for
  your process, material and nozzle.

Four more tools make the changes, and check the printer:

- `prepare_print` changes the model the way printed parts are usually changed ([below](#preparing-a-part)).
- `split_for_print` cuts a part that is too big for the printer into pieces that fit.
- `print_test_part` makes a calibration piece, to find your printer's numbers.
- `inspect_gcode` reads a G-code file ([docs/printing.md](printing.md#reading-a-g-code-file)).

They sit between the other printing tools. `check_printability` says what is wrong with a part as it
stands ([docs/dfm.md](dfm.md)); `plan_print` says how to print it well; `slice_for_print` then makes the
G-code with the settings of the plan ([docs/printing.md](printing.md)).

## Using it

In chat, ask in your own words:

- *"Make the bracket efficient to 3D print."*
- *"I want this to print as fast as possible on my Prusa MK4 in PETG. What should change?"*
- *"The hook carries a load along X. Plan the print for strength, apply what keeps the shape, and slice it."*
- *"What are the design rules for a 0.6 mm nozzle in ABS?"*

The copilot plans the print, tells you the orientation, the settings and the estimated time and filament,
and lists the design changes. It applies the changes that keep the part's function with its modelling
tools (a chamfer where a ceiling hangs, a chamfer in place of a fillet on the bed, rounded corners, a
split), plans again to confirm the saving, and slices the part when you ask.

In the web app, select a part and pick **Make this part efficient to 3D print** under **Ask copilot**, or
search for "efficient" or "print plan" with Ctrl+K.

Both tools belong to the `printing` tool group, which the copilot loads when a request is about printing.
Neither changes the model.

### Parameters of `plan_print`

| Parameter | What it does |
| --- | --- |
| `object` | the part. An assembly is planned one part at a time. |
| `goal` | `balanced` (default: least support, standard settings), `fast` (least time), `strong` (the load along the layers, more walls) or `fine` (thin layers, least stepped and scarred surface). |
| `process` | `FDM` (filament, default) or `SLA` (resin). |
| `material` | `PLA`, `PETG`, `ABS`, `ASA`, `TPU`, `PA` or `PC`. Without it: the part's material if it is a filament, else PLA (the plan then says the material was assumed). |
| `printer` | a printer known by name ([the list](printing.md#printers-known-by-name)), for its build volume and nozzle. |
| `nozzle_diameter` | mm, default 0.4. Layer heights, wall thicknesses and clearances follow it. |
| `load_direction` | for `strong`: the axis of the main pulling or bending load (`+X`, `-Z`, ...). Without it, a long part is taken to bend along its length. |
| `build_direction` | `auto` (default: the plan chooses) or an axis to keep, for a part that must print a given way up. |
| `build_volume` | `[x, y, z]` in mm, instead of a printer. |

### What the plan contains

| Field | Contents |
| --- | --- |
| `verdict`, `summary` | `pass`, `warn` (it prints, with supports or something to improve) or `fail` (it will not print as it is), and one sentence with the plan. |
| `orientation` | the direction of the part that points up, the rotation that brings it there, the height, footprint and bed contact, the support volume, and `why` this way up beats the part as modelled. |
| `settings` | layer height, walls, top and bottom layers, infill and its pattern, supports (`none`, `build_plate` or `auto`), brim width, and the warping risk. `why` gives the reasons. |
| `slice_arguments` | the same settings as arguments for `slice_for_print`. |
| `estimate` | print time, filament and cost as modelled with the standard profile, as planned, and after the design changes; the saving in percent; and where the filament goes (walls and skins, infill, support). |
| `design_changes` | what to change in the model: `kind`, `priority`, the faces and edges, the change to make, the modelling tool that makes it, and what it `saves`. |
| `problems` | what `check_printability` finds that stops or spoils the print (thin walls, holes too small, an open shell): fix these first. |
| `tips` | reminders for features the part has: holes that print small, the bottom edge, drying the filament. |
| `orientations` | every orientation that was compared, with its time, filament and support. |

## How the plan is made

### Orientation

The six axis directions and the part's three largest flat faces are compared. For each, the plan measures
the support volume under overhangs (as `check_printability` does), the area of flat faces on the bed, the
height, and an estimated print time and filament weight. The goal picks among them:

| Goal | Chooses |
| --- | --- |
| `balanced` | the least support, then the most bed contact, then the lowest height: the orientation `check_printability` suggests. |
| `fast` | the shortest estimated print time. |
| `strong` | the orientation whose layers run along the load, so the load never pulls layers apart; then the one where thin pins lie along the layers. |
| `fine` | the least surface that shows support scars or the steps of gently sloping tops. |

An orientation that does not fit the printer, or in which the part has no flat face on the bed and needs
support, comes last under every goal. Only flat faces count as bed contact: a cylinder lying on its side
touches the bed along a line. When no orientation is clearly better than the part as modelled, the part
stays as it is.

### Settings

| Goal | Layer height (0.4 mm nozzle) | Walls | Infill | Top and bottom |
| --- | --- | --- | --- | --- |
| `balanced` | 0.2 mm | 2 | 15 % | 0.8 mm |
| `fast` | 0.28 mm | 2 | 10 % | 0.8 mm |
| `strong` | 0.2 mm | 4 | 25 %, gyroid or cubic | 1.0 mm |
| `fine` | 0.12 mm | 2 | 15 % | 0.8 mm |

Layer heights scale with the nozzle (50 %, 70 % and 30 % of its diameter, within the 25 to 75 % a nozzle
prints). The part decides the rest:

- **Supports**: `none` when nothing overhangs more than 45° from vertical (60° for resin), bridges are
  under 10 mm and horizontal holes under ⌀10 mm; `build_plate` when every support would stand on the
  bed; `auto` when one would stand on the part.
- **Brim**: 5 mm (8 mm for ABS, ASA, nylon and PC) when the part is four times taller than its footprint
  is wide, when little of it lies on the bed, when no flat face lies on the bed, or when its material
  shrinks and the footprint is long (60 mm for the materials that warp badly, 150 mm for PLA and PETG).

### Design changes

| `kind` | When | What it proposes |
| --- | --- | --- |
| `ceiling` | a flat face hangs level with nothing under it | carry it with a 45° chamfer or gusset, or turn or split the part |
| `bridge` | a ceiling between two walls spans more than 10 mm | a rib or post under the middle, an arch or a 45° gable |
| `horizontal_hole` | a horizontal hole over ⌀10 mm, or an arch | a teardrop top (two 45° flats, with the height they meet at), or the hole's axis upright |
| `slope`, `curved_underside` | a face leans out more than the limit | steepen it to 45° |
| `island` | something starts in mid-air | grow it from the part below with a 45° cone |
| `bed_fillet` | a fillet meets the bed | a 45° chamfer of the same size |
| `standing_pin` | a pin thinner than ⌀5 mm prints upright | thicken it and fillet its root, use a metal pin or screw, or lay it down |
| `sharp_corner` | the footprint of a part that will warp has sharp corners | round them by 3 mm or more |
| `no_flat_base` | no flat face lies on the bed | cut a flat on the underside |
| `split` | the part fits the printer in no orientation | split it into pieces that each lie flat |
| `hollow` (resin) | a thick solid part | hollow it to 2 mm walls with two ⌀3.5 mm drain holes |

Changes that remove support say how many grams of filament and minutes they save, and come sorted by
that. More than six undersides are summed into one last entry.

### Estimates

Time and filament come from the same rough model `slice_for_print` uses without a slicer: the shell from
the part's surface (walls and skins), infill for the rest of its volume, support under the overhangs, and
typical flow rates that grow with the layer height and the nozzle. Expect about ±30 % on material and
±50 % on time. The numbers are for comparing one way of printing a part with another, and the plan marks
them `rough`. Slice the part for real numbers.

## The design rules

`print_guidelines` returns these as numbers for your nozzle and material, with the settings for each goal
and short rules by topic (`walls`, `overhangs`, `holes`, `fits`, `fasteners`, `first_layer`, `warping`,
`strength`, `time_and_material`, `material`). The copilot reads them once before it models a part that
will be printed. For FDM with a 0.4 mm nozzle:

**Walls.** The thinnest wall is two lines, 0.9 mm; walls that carry load are three to four lines (1.35 to
1.8 mm). Thick sections cost little, because the inside is infill. Pins need ⌀2 mm at the least, and ⌀5 mm
or a metal pin when they carry anything.

**Overhangs and bridges.** A face may lean out 45° from vertical without support. On an edge that faces
the bed, use a 45° chamfer and not a fillet: the first layers of a fillet are almost level overhangs.
A flat ceiling between two walls prints clean up to about 10 mm. Horizontal holes print as they are up to
⌀10 mm; larger ones get a teardrop top. Nothing may start in mid-air. Supports cost material and time and
scar the face they touch, so design them out where you can.

**Holes and fits.** Vertical holes come out 0.1 to 0.3 mm small: model them 0.2 mm larger or drill them.
Between printed parts leave 0.1 mm on each side for a press fit, 0.2 mm for a snug sliding fit, 0.3 mm to
run free and 0.4 mm for joints printed in place. Expect about ±0.2 mm on small features and ±0.5 % on long
ones, and print a critical fit as a small test piece first.

**Fasteners.** For threads that are used often, use heat-set inserts or captive nuts (`hardware_pocket`,
[docs/print-hardware.md](print-hardware.md)). Printed threads work from M6 up, with the axis vertical.

**First layer.** Give the part a flat face to stand on with as much bed contact as possible. The first
layers bulge out by 0.1 to 0.3 mm (elephant's foot): a 0.4 mm chamfer on the bottom edges hides it.

**Warping.** Shrinking plastic lifts corners, most with ABS, ASA, nylon and PC, large flat parts and sharp
corners. Round the corners of the footprint, keep wall thickness even, add a brim, and print those
materials in an enclosure.

**Strength.** A print is weakest between its layers, typically 20 to 50 % weaker than along them. Orient
the part so the main load runs along the layers: hooks, clips and levers lie flat. Walls carry the load,
so go from two to three or four walls before raising the infill. Round inside corners.

**Time and material.** Print time follows the height and the length of the walls; material follows the
surface more than the volume. Lay the part down, design supports out, and reduce walls or infill before
cutting lightening holes, which add walls. A part that needs support whichever way it lies is often
cheaper split into pieces that each lie flat.

**Materials.**

| Filament | Nozzle | Bed | Enclosure | Warping | Notes |
| --- | --- | --- | --- | --- | --- |
| PLA | 190 to 220 °C | 50 to 60 °C | no | low | easiest; stiff but brittle, softens above about 55 °C |
| PETG | 230 to 250 °C | 70 to 85 °C | no | low | tough, bonds well between layers; strings |
| ABS | 240 to 260 °C | 95 to 110 °C | yes | high | heat resistant; shrinks, fumes |
| ASA | 240 to 260 °C | 95 to 110 °C | yes | high | like ABS, and withstands sunlight |
| TPU | 220 to 240 °C | 40 to 60 °C | no | none | rubber-like; print slowly, avoid supports, dry it |
| PA (nylon) | 250 to 280 °C | 70 to 100 °C | yes | high | tough and slippery; absorbs moisture within hours |
| PC | 260 to 300 °C | 100 to 115 °C | yes | high | strongest and most heat resistant; needs a hot enclosure |

For resin (SLA), the rules differ: walls of 0.6 mm (0.4 mm when supported on two sides), holes of ⌀0.5 mm
or more, flat faces tilted 30 to 45° so each layer peels gently, a support under every lowest point, and
thick parts hollowed to 2 mm walls with two drain holes. Resin parts are about equally strong in every
direction, so the orientation is chosen for supports and surface finish.

## Preparing a part

`prepare_print` makes one feature per operation on a Body (a PartDesign Boolean) or a solid (a Part Cut or
Fuse), in this order, whatever order you list them in:

| Operation | What it does | Set with |
| --- | --- | --- |
| `holes` | Every whole cylindrical hole along the build direction gets larger in diameter by the oversize from `print_guidelines` (0.2 mm for a 0.4 mm nozzle, more for wider ones), and by 0.1 mm more under ⌀5 mm. A counterbore grows with its hole. | `oversize`, `faces` (only these holes), `nozzle_diameter` |
| `teardrops` | Every hole lying across the build direction gets a 45° roof that prints without support: two flats tangent to the hole meeting r√2 above its centre, or cut flat at the radius with `teardrop_cap`. | `min_diameter`, `teardrop_cap` |
| `hollow` | Resin: the part is offset inwards to a 2 mm wall, and two ⌀3.5 mm drain holes go through the bottom into the cavity, far apart. | `wall`, `drain_diameter` |
| `elephant_foot` | A 45° chamfer on the edges of the faces that lie on the bed (two standard layers, at least 0.4 mm), so the squashed first layers don't stick out. | `chamfer` |
| `mouse_ears` | A thin disc (⌀10 mm, 0.4 mm) under each footprint corner sharper than 100°, against corners lifting. Cut them off after printing. | `ear_diameter`, `ear_thickness`, `ear_angle` |

`build_direction` is the part's direction that points up on the printer (`+Z` unless you plan it otherwise).
The result gives each operation's feature and what it did: the holes with their old and new diameters, the
teardrops, the number of chamfered edges, the ear positions and corner angles, the cavity's volume and the
drain holes. Each call is one undo step.

## Splitting a part that is too big

`split_for_print` finds the fewest pieces that fit the printer (`printer`, or `build_volume`): it cuts
across the part's longest axis (or `axis`) into equal lengths, and a piece may be turned about the axes to
fit (not diagonally). The pieces are new objects named after the part, which is hidden.

Across each cut go two holes for alignment pins, as far apart as the cut face allows, with 1.5 mm of
material around them: `pin_diameter` 1.75 (default) for pieces of filament, 3 for steel dowels, 0 for no
holes. The holes are `pin_clearance` (0.2 mm) larger and `pin_depth` deep on each side (2.5 times the pin,
at least 5 mm). The result gives the cut positions, each piece's size and whether it fits, and the pin
length to cut.

## Calibration prints

`print_test_part` makes a piece that measures what your printer and filament do, so the numbers in
`print_guidelines` and `prepare_print` can be set to yours:

| Kind | The piece | How to read it |
| --- | --- | --- |
| `clearance` | a bar with holes that leave a gap of 0.1 to 0.4 mm per side around a ⌀10 mm pin, printed next to it | the tightest hole the pin slides into is the gap for a free fit |
| `holes` | a plate with ⌀2 to ⌀10 mm holes | measure them: the difference is the `oversize` |
| `overhang` | fins that overhang 30° to 70° from vertical | the steepest smooth underside is the overhang limit |
| `bridge` | bridges of 10 to 50 mm between posts | the longest bridge that does not sag is the bridge limit |

`values` changes the gaps, diameters, angles or spans. The notched corner marks the first value.

## Sources

The rules are common practice from the design guides of printer makers and universities. The numbers are
the conservative end of what they give:

- Prusa Knowledge Base, [Modeling with 3D printing in mind](https://help.prusa3d.com/article/modeling-with-3d-printing-in-mind_164135)
  (chamfers instead of fillets on the bed, overhang angles, tolerances between fitted parts) and the
  [material table](https://help.prusa3d.com/article/material-table_2324).
- University of Louisville, AMIST, [Design rules for FFF 3D printing cheat sheet](https://louisville.edu/amist/amist-print-farm/design-rules-for-fff-3d-printing-cheat-sheet)
  (overhangs, bridges, wall thickness, clearances, pins).
- University of Zurich, Additive Manufacturing Facility, [Design Guideline FDM](https://www.amf.uzh.ch/dam/jcr:fd1ee024-1a98-488b-89ec-ffd85befa786/Design-Guideline-FDM.pdf)
  (walls, holes, embossed details, pins).
- Formlabs, [Isotropy in 3D printing](https://formlabs.com/blog/isotropy-in-3d-printing-comparing-fdm-sla-sls/),
  [Understanding accuracy, precision and tolerance](https://formlabs.com/blog/understanding-accuracy-precision-tolerance-in-3d-printing/),
  [Design specifications](https://formlabs.com/support/Design-Specs/) and
  [Model orientation](https://formlabs.com/support/Model-Orientation/) (strength between layers, FDM
  tolerances, and the resin rules).
- Oak Ridge National Laboratory, [Reducing mechanical anisotropy in extrusion-based printed parts](https://www.ornl.gov/publication/reducing-mechanical-anisotropy-extrusion-based-printed-parts)
  (how much weaker the bond between layers is).
- Polymaker Wiki, [Layer height](https://wiki.polymaker.com/the-basics/3d-slicers/quality-layer-height)
  (the layer heights a nozzle prints).
- Bambu Lab Wiki, [Filament guide](https://wiki.bambulab.com/en/general/filament-guide-material-table),
  [Shrinkage of 3D prints](https://wiki.bambulab.com/en/knowledge-sharing/3d-prints-shrinkage) and
  [Brim ears](https://wiki.bambulab.com/en/software/bambu-studio/brim-ears) (temperatures, holes that print
  small, brims on corners).
- Markforged, [Decreasing print time](https://www.markforged.com/blog/design-for-3d-printing-part-3-decreasing-print-time)
  and [3D printed part warping](https://markforged.com/blog/3d-printed-part-warping) (height drives the
  time; warping and how to design against it).

## Limits

- The plan compares the six axis directions and the largest flat faces, not every tilt. A part that
  prints best at an angle, as resin parts often do, is not found; tilt it in the slicer.
- The rules are starting values. Printers, filaments and profiles differ: a tuned printer bridges 40 mm
  and prints 60° overhangs in PLA, and a worn one does neither. Set `nozzle_diameter` and the material, and
  test a critical fit.
- Strength is judged from one load direction or the part's long axis. The plan does not compute stresses;
  `analyze_stress` does ([docs/fem.md](fem.md)), for a material that is the same in every direction.
- The estimates are rough and assume typical speeds. They rank the options of one part well and say
  little about the real duration on your printer.
- The plan proposes design changes and the copilot applies them; whether a change keeps the part's
  function is for you to judge. A chamfer under a ceiling changes the shape, and a split adds a joint.
- A mesh (STL) has no faces to name, so its plan gives the orientation, the settings and one entry for all
  the support. Convert it to a solid (`mesh_to_solid`) to change its shape.
- Resin plans cover orientation, layer height and hollowing. They give no print time.
- `prepare_print`'s holes and teardrops find whole cylindrical holes only: a slot, a hole that is cut open at
  the side, or a hole in a mesh is left as it is. Hole compensation also enlarges holes that are meant to be
  tight (a press fit); exclude those with `faces`. A teardrop near the top face can break through it.
- Hollowing offsets the whole part inwards. Thin ribs, small features and parts with fillets can make the
  offset fail; the tool then says so and changes nothing.
- Mouse ears go at sharp corners of the faces on the bed only; a rounded footprint gets none.
- `split_for_print` cuts straight across one axis into equal pieces. It doesn't look for a place where a cut
  would be hidden or weakest, or cut along two axes; a part that needs that is split with the `split` tool
  by hand. The pieces are plain solids, without their history.
