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
- *"What stock do I need for this shaft?"* · *"Any undercuts if the mould opens upwards?"*
- *"Do the lid's holes line up with the base's?"*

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

**The wall around each hole.** Each hole group has `wall`: the least material between the hole and any
other face of the part that it does not meet (an outside wall, another hole, a pocket floor, the
bottom under a blind hole), and that face. Less than half the hole's diameter is noted.

## The part: its kind and stock

`part` tells what the solid is and what it is made from:

| Kind | When | Stock |
|---|---|---|
| `sheet_metal` | a constant thickness with bends (volume about area × thickness / 2) | sheet of the next common thickness; the blank is the flat pattern (`unfold_sheet_metal`) |
| `turned` | 60 % or more of the surface turned about one axis, as cost estimates decide | round bar: the largest diameter + 1 mm rounded up to a stocked bar, the length + 3 mm |
| `plate` | thinner than a quarter of its width, with opposite flat faces that far apart | plate of the next common thickness, the outline + 3 mm a side |
| `prismatic` | half or more of its surface flat | block: the bounding box + 3 mm a side |
| `freeform` | anything else | block, as above |

A turned part gets `turned`: its outside diameters along the axis (from the end of the part, with their
lengths), **grooves** (a step narrower than both neighbours and at most 0.3 × their diameter wide: retaining
ring and O-ring grooves, with width and depth), chamfers (cones up to 3 mm long) and tapers. Sheet metal
gets `thickness` and `bends` (inside radius and angle, counted).

## Draft and undercuts

`pull` is the direction a mould or casting die opens, e.g. `[0, 0, 1]`. Each face's smallest angle to that
direction is its draft: `no_draft` lists the faces along the pull (vertical walls), `low_draft` those below
`min_draft` (default 1°) with their angle, and `undercuts` the faces that cannot come out either way
because the part itself is in the way (a side hole, an inside groove, a hook).

## Mating parts

`mate` names another part, placed where it fits (an assembly, or both in one document). Every hole of this
part is paired with a hole of the mate on the same axis: `pairs` (by group, with how many and whether they
fit: a clearance hole over a tapped one of the same size is a screw, two clearance holes a bolt and nut, two
tapped holes or different sizes are flagged), `misaligned` (an axis off by up to half the smaller diameter,
with how much), and holes with no hole opposite on either part.

## Asking for less, or for a file

- `only` limits the search to some kinds (`holes`, `fillets`, `chamfers`, `pockets`, `cutouts`, `bosses`,
  `thin_walls`, `part`): quicker on a large part, and a shorter answer.
- `face` tells which feature a face belongs to, for a face picked in the 3D view or named in an error.
- `datum` adds each hole's position measured from the bounding box `corner` or `center` (`from_datum`), as a
  drawing or a CNC setup would.
- `report` writes the features to a `.csv` (one row per feature: kind, id, count, size, details, faces) or a
  `.md` file (the summary and the same table).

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
- The tool works on one solid at a time and on up to 5000 faces; draft on up to 600 faces, and the wall
  around holes for up to 200 holes.
- The part's kind and stock are rough: a part between kinds (a thick bent plate, a turned part with large
  flats) can get either name. Stock sizes are the next common size, not a supplier's list.
- Sheet metal needs bends that are two coaxial cylinders a thickness apart; hems, jogs and formed features
  are not told apart. Grooves are found on the outside of turned parts only.
- Draft is sampled at nine points of each face, and undercuts by one ray from the face along the pull: a
  face only partly shadowed may be missed. Parting lines and side actions are not proposed.
- `mate` pairs holes by their axes only; it does not check that the parts touch or that a screw is long
  enough (`fasten` and `check_interference` do).
- Matching to the tables uses a 0.02 mm tolerance. A hole drilled to a size of your own that happens to
  match a table value gets that name; check `also` and the drawing before you rely on it.
