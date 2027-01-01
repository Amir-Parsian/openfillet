# Standard parts and fastening holes

Two tools add catalogue parts to a model so the copilot doesn't have to model or size them:

- `add_standard_part` builds screws, nuts, washers, dowel pins, ball bearings, spur gears, racks and
  aluminium T-slot profiles from built-in ISO tables.
- `fasten` puts matching screws, and washers and nuts if you ask, into holes made with the
  [hole tool](holes.md). It reads each hole's size and head, seats the screw and picks its length.
  It also fills the heat-set insert, nut trap and magnet pockets of
  [`hardware_pocket`](print-hardware.md).

Every part is labelled with its designation, for example `ISO 4762 M5x20`, `ISO 4032 M5`, `6204-2RS` or
`Spur gear m2 z20 20deg`, and gets a material: steel, or aluminium for profiles. In an assembly the
[bill of materials](assemblies.md) lists the designation with the quantity.

## Asking for parts

- *"Add an M5x20 socket head cap screw at the origin, pointing down."*
- *"Put a 6204-2RS bearing on the shaft, its face at z = 30."*
- *"Make a module 2 spur gear with 20 teeth, 10 mm wide, 8 mm bore, and a 31-tooth gear meshing with it."*
- *"A rack for that pinion, under it."*
- *"Cut a 20x20 T-slot profile to 500 mm along X."*
- *"Put M4 screws in all the mounting holes."*
- *"Bolt the plate down: M6 screws with washers and nuts."*
- *"Screw the 5 mm cover onto the tapped holes with M5 screws."*

## What you can add

| Type | Standard | Sizes |
|---|---|---|
| `socket_head_cap_screw` | ISO 4762 (M18, M22: DIN 912) | M2 to M24 |
| `hex_head_screw` (threaded to the head) | ISO 4017 | M2 to M24 |
| `hex_head_bolt` (partly threaded) | ISO 4014 | M3 to M24 |
| `countersunk_screw` (socket, 90°) | ISO 10642 | M3 to M20 |
| `button_head_screw` | ISO 7380-1 | M3 to M12, M16 |
| `set_screw` (socket, flat point) | ISO 4026 | M3 to M12, M16, M20 |
| `cup_point_set_screw` (socket, cup point) | ISO 4029 | M3 to M12, M16, M20 |
| `threaded_rod` (studding, threaded to both ends) | DIN 976-1 | M3 to M24, any length 3 to 3000 mm |
| `hex_nut` | ISO 4032 | M2 to M24 |
| `lock_nut` (nylon insert, thin type) | ISO 10511 | M3 to M16, M20, M24 |
| `thin_nut` (jam nut) | ISO 4035 | M3 to M16, M20, M24 |
| `flange_nut` | DIN 6923 | M5 to M16, M20 |
| `washer`, `chamfered_washer` | ISO 7089, ISO 7090 | M2 (ISO 7090: M5) to M24 |
| `spring_washer` (split lock washer) | DIN 127 B | M3 to M16, M20, M24 |
| `dowel_pin` (hardened, m6) | ISO 8734 | 1 to 20 mm |
| `ball_bearing` (deep groove) | ISO 15 | 623 to 629, 608, 688, 698, 6000 to 6010, 6200 to 6210, 6300 to 6310, 6800 to 6806 |
| `spur_gear` | ISO 53 basic rack, involute | any module and 6 or more teeth |
| `rack` | ISO 53 basic rack | any module and number of teeth |
| `tslot_profile` | B-type aluminium profile | 20x20 slot 6, 30x30 slot 8, 40x40 slot 8 |
| `heat_set_insert` | brass insert, ruthex / CNC Kitchen sizes | M2 to M8 (see [3D printing hardware](print-hardware.md)) |
| `magnet` | neodymium disc magnet (NdFeB, so it has a mass) | any `d x h`, e.g. `6x3` |

A few notes on the newer parts:

- A **lock nut** is the hexagon for about three quarters of its height and a round collar above, which
  holds the nylon ring. The ring needs at least two pitches of thread past it; lock nuts are meant to be
  used once.
- A **thin nut** carries less load than a full nut: use it to lock a full nut, or where space is short.
- A **flange nut** has its own washer face, so `fasten` puts no washer under it.
- A **spring washer** is modelled flat at its section thickness, split across one side. Free, it stands
  about twice as high (`free_height`); under the nut it is pressed flat.
- A **set screw** extends from its socket end, at `position`, along `axis` (default down, like a
  screw): the point goes into the part. The socket depth is about the standard's minimum for a long
  screw, at most 0.6 × the length.
- **Threaded rod** takes any length from 3 to 3000 mm, and is chamfered at both ends.

### Fine threads

Hexagon head screws and bolts, socket head cap screws, the nuts and threaded rod also come in the fine
sizes their standards list, from M8 up (the `hole` tool writes them the same way): `M8x1`, `M10x1`,
`M10x1.25`, `M12x1.25`, `M12x1.5`, `M14x1.5`, `M16x1.5`, `M18x1.5`, `M20x1.5`, `M20x2`, `M22x1.5` and
`M24x2`; nuts also `M18x2` and `M22x2`. ISO 261 has more pitches (`M8x0.75`, `M12x1`), but no screw or
nut standard lists them, so they are refused. The heads and nuts are those of the coarse thread; the standards are ISO 8676 (hex head screws),
ISO 8765 (hex head bolts), ISO 8673 (nuts), ISO 10512 (lock nuts), ISO 8675 (thin nuts) and DIN 976-1
(threaded rod). ISO 4762 has no fine threads, so a fine socket head cap screw is DIN 912's. Washers take
a fine size too and give the washer for its diameter (`M8x1`: ISO 7089 M8).

### Inch fasteners

`socket_head_cap_screw`, `countersunk_screw`, `button_head_screw`, `hex_head_screw`, `hex_head_bolt`,
`hex_nut`, `washer` and `uss_washer` also come in inch sizes, #4 to 1/2 in (hex cap screws from 1/4 in),
written as the `hole` tool writes them: `1/4-20`, `#10-32 UNF`, `3/8` (UNC when no pitch or series is
given).

| Type | Standard | Designation, e.g. |
|---|---|---|
| `socket_head_cap_screw` | ASME B18.3 | `ASME B18.3 SHCS 1/4-20 UNC x 3/4` |
| `countersunk_screw` (flat head, 82°) | ASME B18.3 | `ASME B18.3 flat head #10-32 UNF x 1/2` |
| `button_head_screw` | ASME B18.3, up to 1 in long (#10: 1-1/2, 1/4 and up: 2 in) | `ASME B18.3 button head #10-32 UNF x 1/2` |
| `hex_head_bolt` (hex cap screw, thread 2D + 1/4 in) | ASME B18.2.1, 1/4 to 1/2 | `ASME B18.2.1 hex cap screw 3/8-16 UNC x 1-1/2` |
| `hex_head_screw` (hex cap screw, threaded to the head) | ASME B18.2.1, 1/4 to 1/2 | `ASME B18.2.1 hex cap screw 1/4-20 UNC x 1, fully threaded` |
| `hex_nut` | ASME B18.2.2 (1/4 in and up), ASME B18.6.3 machine screw nuts (#4 to #10) | `ASME B18.2.2 hex nut 1/4-20 UNC` |
| `washer` | ASME B18.22.1 type A, narrow ("SAE"), #4 and #6 to 1/2 | `ASME B18.22.1 SAE 1/4` |
| `uss_washer` | ASME B18.22.1 type A, wide ("USS"), 1/4 to 1/2 | `ASME B18.22.1 USS 1/4` |

Inch screws come in the commonly stocked lengths 1/4 to 4 in (1/4, 5/16, 3/8, 1/2, 5/8, 3/4, 7/8, 1,
1-1/4 ... 4). `length` takes inches (`0.75`) or millimetres (`19.05`): no inch screw is shorter than
1/4 in, so a number up to 4 that is a stocked inch length is read as inches. Everything is built and
reported in millimetres; the designation and `length_in` give the inch length. `fasten` puts inch
screws, SAE washers and inch nuts into holes the `hole` tool drilled for inch sizes, exactly as for
metric ones (a clearance hole recorded as `1/4-20 UNC` also takes `size: '1/4-28'` screws).

Screws come in the lengths the standard lists for their size, from the preferred series (8, 10, 12,
16, 20, 25, 30 ... mm); another length is refused with the list of lengths that exist. A countersunk
screw's length includes the head, as in ISO 10642. Bearing designations may carry a seal suffix
(`-2RS`, `-2Z`, `ZZ`), which is kept in the designation. Dowel pins come in ISO 8734's lengths for
their diameter; profiles are cut to any length.

### Where a part goes

Each part is built along an axis and starts at `position`:

- A screw's shank runs along `axis` from the bearing face under its head, so `position` is where the
  head sits; the head is on the other side. A countersunk screw starts at its head's top. Screws and
  dowel pins point down (`axis` [0, 0, -1]) unless you give an axis.
- Nuts, washers, pins, bearings, gears, racks and profiles extend along `axis` (default +Z) from
  `position`, which is the centre of their first face.
- `angle` turns the part about its axis (hex flats, gear teeth).
- With `assembly`, the part is added to that assembly as a link, like `add_part` does.

### Gears and racks

Gears have true involute flanks from the base circle to the tip circle (each flank an interpolated
B-spline through exact involute points), addendum 1 m and dedendum 1.25 m (ISO 53), and an optional
bore and hub. Tooth 0 points along the gear's local X axis. The result gives the pitch, tip, root and
base diameters.

`mesh_with` names an existing gear: the new gear (or rack) gets the same axis, the centre distance
m × (z1 + z2) / 2 and the rotation that puts each tooth into a space of the other, in the direction
`mesh_angle` (degrees from that gear's local X). A rack is laid along the pinion's direction of rotation,
its pitch line tangent to the pinion's pitch circle. Both gears need the same module and pressure angle.
With the default zero backlash the flanks touch; `check_interference` reports such a pair without
interference. Give `backlash` (mm along the pitch line, shared by the pair) for running clearance.

`helical_gear` takes `helix_angle` (up to 45°) and `hand` (right or left); `module` and `pressure_angle` are
the normal module and pressure angle, so the pitch diameter is z × m / cos β and the tip diameter adds 2 m.
The teeth twist by face width × tan β over the pitch radius. A helical pair on parallel shafts has the same
helix angle and opposite hands: `mesh_with` refuses anything else. The result gives the lead and the axial
force as a share of the tangential force (tan β), for the bearings.

`internal_gear` is a ring gear: its teeth point inwards, its tips are at d − 2 m and its roots at d + 2.5 m,
and `outer_diameter` sets the rim (default root diameter + 5 m, at least 6 mm more). Tooth 0's space is on
the local X axis. Where the tips would reach inside the base circle (fewer than about 34 teeth at 20°) they
are trimmed to it, so the whole flank is involute. A spur gear with `mesh_with` naming the ring goes inside
it, at the centre distance m × (z2 − z1) / 2; a ring with `mesh_with` naming a pinion goes around it. The
ring needs at least 10 teeth more than the pinion, or the tips collide.

### Pulleys, sprockets and hubs

`timing_pulley` takes `profile` (GT2, GT3, HTD3M, HTD5M, HTD8M, MXL, XL, T5, T10) and `teeth`. The pitch
diameter is z × pitch / π and the outside diameter is that less twice the belt's pitch line differential
(12.22 mm for a 20-tooth GT2 pulley). The toothed band is the belt width plus 1 mm (`face_width`), with
flanges either side unless `flanges` is false.

`sprocket` takes the chain as `size` (ISO 606 `04B` to `16B`, or the ANSI numbers `25` to `80`) and `teeth`
(9 to 150). The tooth form follows ISO 606: the roller seating radius 0.505 d1 + 0.069 ∛d1, the flank
radius 0.008 d1 (z² + 180), the seating angle 140° − 90°/z, a tip diameter halfway between the standard's
smallest and largest, and a tooth width of 0.93 (0.95 above 1/2 in pitch) times the chain's inner width.

Spur and helical gears, pulleys and sprockets take `bore`, a hub (`hub_diameter` and `hub_length`, on the
side away from `position`) and `set_screw` (`'M4'`): a tap drill hole along the local X axis through the
middle of the hub, for a grub screw.

### Collars, retaining rings and spline shafts

- `shaft_collar`, `size` the bore (3 to 50 mm): a DIN 705 A set collar with its set screw hole.
- `external_retaining_ring` (DIN 471, shafts 8 to 50 mm) and `internal_retaining_ring` (DIN 472, bores 12
  to 62 mm), `size` the shaft or bore diameter: the ring at its free diameter and thickness. The result
  gives the groove diameter, width and depth to cut into the shaft or bore.
- `spline_shaft`, `size` an ISO 14 straight-sided spline `n x d x D` (light series `6x23x26` to `8x62x68`,
  medium series `6x11x14` to `8x62x72`) and `length` (default 3 × D).

## Fastening holes

`fasten` works on holes made by `hole`, whose `CopilotHoles` record says what each hole is (size, kind,
counterbore or countersink, depth). Give the drilled part (or its link in an assembly); by default every
recorded hole gets a screw. `size` keeps only holes of one size, and `holes` names hole features or single
holes (`Holes001:2` is the second hole of `Holes001`).

For each hole it:

1. chooses the screw from the hole's head, unless you name one with `screw`: a counterbore gets an
   ISO 4762 socket head cap screw, a countersink an ISO 10642 countersunk screw, a plain face an ISO 4762
   screw. A head that doesn't fit is refused (a hex head in a counterbore, a socket head in a countersink);
2. checks the hole is still where it was recorded: the axis must be empty and material must start
   where the counterbore floor or countersink is;
3. seats the screw: on the counterbore floor, in the countersink (a 90° head in the 90° countersink,
   which `hole` cuts 0.2 mm wider than the head, so the head sits about 0.1 mm below the face), or on the
   face; with `washer`, on an ISO 7089 washer on the face (there is no washer under a counterbored or
   countersunk head);
4. measures the grip: the material along the hole from the seat to where it leaves the part;
5. picks the shortest preferred length that holds:
   - `nut`: an ISO 4032 nut (on a washer with `washer`) under a through hole, with at least two
     threads past the nut. `nut_type` picks another nut: `lock_nut` (nylon insert), `thin_nut` or
     `flange_nut` (which needs no washer);
   - a through hole without a nut: the screw reaches `engagement` (default 1.5 × d, typical for steel
     screws in aluminium) into the part below;
   - a tapped hole: `grip` is the thickness of the parts clamped on its face (default 0), and the screw
     engages 1.5 × d, or the thread depth of a blind hole if that is less; it never reaches the bottom
     of a blind hole.

`length` sets the length yourself, and `grip` overrides the measured grip (for example to clamp a
second plate under the first one).

Repeated fasteners are links to one hidden source object per designation and material, so the bill of
materials counts them. If the part is in an assembly (or you pass `assembly`), the fasteners are added
to it; otherwise they are links at the top of the document. In an assembly, each fastener gets a Fixed
joint that holds it to the drilled part where it is, so the screws move with the part (when it is
dragged, driven by a motion study or moved by a joint). Naming the part's source (the Body the
assembly links to) fastens its instance in the assembly; if the assembly uses it more than once,
name the instance (the link). A hole that already holds a screw is
skipped, so running `fasten` again only fills the new holes. If any hole can't be fastened, nothing is
added and the error says why for each hole.

Afterwards `fasten` checks the part and every fastener for collisions the way `check_interference`
does. Screws in clearance holes touch the part only at their seat (`contacts`), never overlap it. A
screw in a tapped hole does overlap it: the hole is drilled at the tap drill size and the screw is
modelled at its nominal diameter, so the overlap is the thread engagement. Those overlaps are counted
as `thread_engagements`, not as interferences, when they are no larger than the engaged thread.

## What the result says

`add_standard_part` returns the object, its designation and key dimensions (head diameter and height,
socket, thread and thread length for screws; bore, outside diameter and width for bearings; pitch, tip
and root diameters for gears), the material, the axis and the origin.

`fasten` returns one row per hole (screw, seat depth, grip, engagement, nut and how far the screw
reaches past it), the quantities per designation, the links created and the collision check:

```json
{"fastened": 4, "parts": [{"designation": "ISO 4762 M5x16", "quantity": 4}],
 "holes": [{"hole": "Holes:1", "screw": "ISO 4762 M5x16", "seat_depth": 5.4, "grip": 6.6, "engagement": 7.5}],
 "interference_check": {"ok": true, "interferences": 0, "contacts": 4}}
```

## Stored data

A standard part is a plain `Part::Feature` (a solid without a feature history) with these properties in
the group *Standard part*:

- `Designation`: for example `ISO 4762 M5x20`, also its label at first;
- `CopilotStandardPart`: the part's data as JSON (standard, size, length, thread, head, gear data ...),
  which `mesh_with` and `fasten` read.

The bill of materials adds a `designation` to the rows of parts that have one. To change a part, add the
new one and delete the old one.

## Tables

The tables are in `openfillet/tools/part_tables.py`, with their sources:

- ISO 4762: head diameter dk max, head height k max, socket s and depth t min, thread length b and the
  length range per size. ISO 4017 / ISO 4014: width across flats s and head height k. ISO 10642: the
  theoretical head diameter (the one the countersinks in [holes.md](holes.md) are sized from), k, s and
  t. ISO 7380-1: dk, k, s and t.
- ISO 4032 style 1 nuts: s and m max. ISO 7089 / 7090: d1 min, d2 max, h.
- ISO 8734: diameters and their length ranges.
- ISO 15 deep groove ball bearings: d, D, B and the edge chamfer.
- ISO 54 preferred modules (another module works and gets a note).

## Limits

- Threads are not modelled: screws are plain shanks at the nominal diameter and nuts have a plain bore at
  the nominal diameter. The thread is in the part's data (`M5-6g`, thread length).
- Inch sizes cover socket head, flat head and button head socket screws, hex cap screws (1/4 in and up),
  hex nuts and plain washers, #4 to 1/2 in. Inch set screws, lock nuts, spring washers and threaded rod,
  set screws in fine threads, nylon-insert nuts of the regular height (ISO 7040), wing nuts and studs
  with a plain middle are not in the tables yet. Inch lengths are the commonly stocked ones, not a
  standard's list, and the flat head's height is computed from its 82° cone. The inch button head's
  socket depths are suppliers' values; check them against a drawing for tight designs.
- Fine threads start at M8 (as ISO 8676 and its siblings do); M3x0.35 to M6x0.75 are taken only by
  washers.
- Lock nuts, flange nuts and spring washers are simplified: the nylon ring is part of the solid, the
  flange nut's serrations are not modelled, and a spring washer is flat (not twisted to its free height).
- Magnets are sintered NdFeB (7500 kg/m^3) whatever their grade; coated or bonded magnets weigh a little
  less.
- Bearings are a single solid with the right bore, outside diameter, width and chamfers, and recessed
  shields between the rings; there are no balls or cage.
- T-slot profiles have the right outer size, slot opening, lip thickness and core bore, but their inside
  is simplified (solid corners, plain webs), so they weigh 10 to 15 % more than a real profile.
- Gears are spur gears with straight radial lines below the base circle and no root fillet. Below about
  17 teeth (at 20°) a real, generated gear is undercut; this one is not, so check a small pinion's mesh
  with `check_interference`. Helical gears are lofted through twisted sections, close to (not exactly) a
  helicoid. No bevel or worm gears, no profile shift, and an internal gear meshes only with a spur gear.
- Timing pulley grooves are approximations of each belt's tooth (a round groove for GT and HTD, a trapezoid
  for MXL, XL and T), with 0.1 mm of clearance: good for printing and for the pitch and outside diameters,
  not the makers' exact curves. Sprockets have no tooth side chamfer.
- Retaining rings have no lugs or holes (a plain open ring with the right thickness and free diameter);
  the ring's band width is approximate. Collar and retaining ring sizes are the common catalogue values;
  check them against the maker's data for tight designs. Spline shafts have sharp corners (no chamfers)
  and no involute splines (DIN 5480).
- Parts are not parametric: they are solids with their data recorded. Changing a size means adding a new
  part.
- `fasten` needs holes made by the `hole` tool or pockets made by `hardware_pocket` (it reads their
  record), drilled into a flat face. Blind
  clearance holes are refused: a screw has nothing to hold in. It does not look for a part under a
  through hole; the screw simply reaches `engagement` past the hole.
- If the part has moved since its holes were drilled, `fasten` notices that the holes are not where they
  were recorded and refuses; drill them again.

FreeCAD 1.0 and the latest release are tested.
