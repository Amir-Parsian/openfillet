# Feature recognition

A STEP file holds the shape of a part but not how it was made, so the copilot cannot read its holes or
pockets from a feature history. `recognize_features` finds them on the shape itself: holes with their screw
sizes and patterns, fillets, chamfers, pockets, slots, cut-outs and bosses, each with the faces it is made of.
`record_recognized_holes` then records the holes the way the `hole` tool records the holes it drills, so
`fasten` can put screws into them and drawings give them hole callouts.

Both tools come with `load_tools` (group `recognition`).

## Asking for it

- *"What holes does the imported bracket have?"*
- *"Which screws go into the plate's holes? Put them in."*
- *"Are there walls thinner than 1.5 mm?"*
- *"Make a drawing of the imported housing with the hole callouts."*

## What it finds

**Holes.** Through and blind holes, simple, counterbored or countersunk, with a flat bottom or a drill
point, and with an edge chamfer at the mouth. For each hole the tool reports the diameter, the depth (from
where the hole meets the part to the end of its cylindrical part, as the `hole` tool measures it), the
drilling direction, and the counterbore or countersink. Holes of the same kind are grouped (`H1`, `H2`...)
with every position.

Each diameter is looked up in the tables the `hole` tool uses: ISO 273 and ASME B18.2.8 clearance holes,
ISO 2306 and inch tap drills, and parallel pipe threads. A diameter within 0.02 mm of a table value gets
that name, for example "M6 clearance (normal)", "M8 tap drill" or "1/4-20 UNC tap drill". When several
names fit, the tool picks one and lists the others under `also`:

- a counterbored or countersunk hole is a clearance hole, and its size is confirmed when the counterbore
  or countersink is the standard one for that screw (ISO 4762, ISO 10642, ASME B18.3);
- otherwise a blind hole is more likely a tap drill and a through hole a clearance hole;
- coarse metric sizes come before fine threads, inch sizes and pipe threads.

The geometry of a tapped hole is its tap drill; the thread is usually not in the STEP file. So "M8 tap
drill" means a hole of the M8 tap drill diameter, which is most likely tapped M8.

**Patterns.** The holes of one group are a row with an even pitch, a grid (with the pitch both ways), a
circle with even spacing (with its pitch circle diameter, centre and angle step), or just their spacings.

**Fillets and chamfers.** Rounded edges and corners (inside or outside) with their radius, and chamfers
with their size: a single number for an equal 45° chamfer, two legs otherwise. Chamfers on round edges
(cones) are listed too.

**Pockets and slots.** A pocket is a flat floor with walls rising from it to the part's face around it;
the tool reports the floor face, the depth, the size, the corner radii and whether the pocket is open at a
side. A pocket, or a through cut-out, with two parallel walls closer than half its length is a slot, with
its width and length.

**Cut-outs and bosses.** Openings through a flat face that are not holes (rectangular, slots, other shapes),
and bosses standing on a flat face, round ones with their diameter, with their height.

**Thin walls.** With `min_wall`, the pairs of opposite flat faces closer than that, with the thickness.
This covers flat walls only; `check_manufacturability` and `check_printability` measure walls of any shape.

## Recording holes

`record_recognized_holes` writes a `CopilotHoles` property on the object, as the `hole` tool does on the
features it makes. The geometry does not change. Every hole group becomes one record with the size, the
fit, the counterbore or countersink, the depth, the axis and the positions, and with the callout a drawing
uses. Holes of a tap drill diameter are recorded as tapped, unless you set `tapped` to false; holes with no
standard size are recorded as plain holes of their diameter. `holes` records only some groups.

After that:

- `fasten` finds the holes. Its hole references number them in order across the groups, for example
  `Imported:7`.
- Drawings of the object give the holes their callouts, with the thread for tapped holes ("2× M5 ↧10").

Recording again replaces the records. An object that already has records from the `hole` tool is refused,
because its holes are known.

## Limits

- Threads are not recognised: a modelled helical thread is not a cylinder, and a cosmetic thread is not in
  the geometry. A hole is reported by its drill diameter.
- Holes must be round bores along a straight axis: cylinders and cones. Holes in curved walls other than
  cylinders, tapered pipe-thread bores and holes that break out of an edge (less than a whole turn of wall)
  are not reported as holes.
- A drill point that breaks through the far side makes the hole a through hole with a conical exit; it is
  reported as a stepped hole without a standard size.
- Pockets need a flat floor; freeform and stepped pockets are reported floor by floor or not at all. A face
  between two walls of a step can be reported as an open pocket.
- Chamfers are found between two faces at most 120° apart; fillets only when they meet both neighbours
  smoothly. Variable fillets and freeform blends are not reported.
- The tool works on one solid at a time and on up to 5000 faces.
- Matching to the tables uses a 0.02 mm tolerance. A hole drilled to a size of your own that happens to
  match a table value gets that name; check `also` and the drawing before you rely on it.
