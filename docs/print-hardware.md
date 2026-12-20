# 3D printing hardware: heat-set inserts, nut traps, magnets

Printed parts are held together with hardware that needs a pocket of the right size: a hole for a brass
heat-set insert, a hexagon pocket that traps a nut, a round pocket for a magnet. `hardware_pocket` cuts
them into a flat face at the positions you give, sized from tables plus a print clearance, and records
what each pocket is for. [`fasten`](standard-parts.md#fastening-holes) then puts the insert and its
screw, the nut and its screw, or the magnet in, and checks that nothing collides.

## Asking for it

- *"Add M3 heat-set inserts at the four corners of the lid's underside."*
- *"Put an M4 nut trap under each mounting hole, with a slot from the side to slide the nut in."*
- *"Two 6x3 magnet pockets in the base, and the same in the lid."*
- *"Now fasten the lid: it is 3 mm thick."* (fasten with `grip: 3`)

## Pockets

| `kind` | `size` | What is cut |
|---|---|---|
| `heat_set_insert` | M2, M2.5, M3, M4, M5, M6, M8 | the insert maker's hole diameter, insert length L + 1 mm deep (`depth`), optional 45° `chamfer` at the face |
| `nut_trap` | a screw size: M2 to M24 (ISO 4032 nut) or inch #4 to 1/2 (ASME nut) | a hexagon the nut's width across flats + `clearance` (0.2 mm), nut height + clearance deep, and a normal-fit clearance hole for the screw, through the part (or `hole_depth`) |
| `magnet` | `d x h` in mm, e.g. `6x3` | diameter d + 2 x `clearance` (0.1 mm a side), h + 0.2 mm deep (`depth`) |

The pockets go along the face's inward normal; positions are points on the face, in the coordinates
`get_topology` and `measure` report, as for [holes](holes.md).

**Heat-set inserts.** Sizes are the brass inserts sold by ruthex (RX series) and CNC Kitchen, which
share them:

| Thread | Length L (mm) | Knurl diameter | Hole diameter | Minimum wall |
|---|---|---|---|---|
| M2 | 4.0 | 3.6 | 3.2 | 1.3 |
| M2.5 | 5.7 | 4.6 | 4.0 | 1.5 |
| M3 | 5.7 (short: 3.0) | 4.6 | 4.0 | 1.6 |
| M4 | 8.1 (short: 4.0) | 6.3 | 5.6 | 2.1 |
| M5 | 9.5 (short: 5.8) | 7.1 | 6.4 | 2.6 |
| M6 | 12.7 | 8.7 | 8.0 | 3.0 |
| M8 | 12.7 | 10.1 | 9.7 | 3.6 |

`insert_length` picks a short insert. The hole is L + 1 mm deep so the plastic the insert pushes aside
has somewhere to go; a pocket closer than the minimum wall to the face's edge gets a warning, as does
one that breaks through the part.

**Nut traps.** Two kinds:

- *Open at the face* (default): the hexagon starts at the face, the nut is pushed in and held against
  the pocket's floor, and the screw comes from the other side (`screw_from: back`). `depth` makes the
  pocket deeper, to sink the nut below the surface.
- *Buried* (`nut_depth`): the hexagon starts `nut_depth` below the face. With `slot_direction` a slot
  the nut's width runs from the pocket to the side of the part in that direction, to slide the nut in;
  without one the result says at which depth to pause the print and drop the nut in. The screw comes
  from the face (`screw_from: face`) and pulls the nut against the pocket's upper wall.

The hexagon's flats run along the slot, so the nut slides in; without a slot, `angle` turns it.

## Fastening

`fasten` reads the pockets like holes (`holes: ['NutTraps']` picks one feature):

- **Inserts:** the insert sits flush with the face; a socket head cap screw (or `screw`) clamps `grip`
  mm of parts on the face and is the shortest preferred length that reaches through the insert without
  hitting the pocket's floor. When no stocked length fits, it takes the longest that does and says how
  much thread engages. The insert's knurl overlapping the plastic is expected and reported as an
  engagement, not a collision. Inserts are brass.
- **Nut traps:** the nut goes into its pocket (turned with it), the screw comes from the recorded side,
  clamps `grip` mm of parts there (with a washer if asked) and runs two pitches past the nut. A screw
  that ends up standing out of the face is noted.
- **Magnets:** the magnet sits on the pocket's floor.

The parts are links to shared sources, labelled with their designation (`Heat-set insert M3x5.7`,
`ISO 4032 M3`, `Disc magnet 6x3`), so the bill of materials counts them.

## Stored data

Each pocket feature carries a `CopilotPockets` property (JSON): kind, size, the insert, nut or magnet,
the diameter, depths, the print clearance, the nut trap's pocket start and end and screw side, the
axis, the direction across the hexagon's flats (`x_axis`) and the positions in document coordinates.

## Limits

- The insert sizes are vendor values, not a standard. M3, M4 and M5 match the vendors' published hole
  sizes; the M2, M2.5, M6 and M8 rows and the walls are as these vendors list them but were not checked
  against a current drawing here. Check the drawing that comes with your inserts.
- Print clearances (0.2 mm on nut traps, 0.1 mm a side on magnets) suit a well-tuned FDM printer; pass
  `clearance` for yours. Holes print undersize on many printers; the tables do not compensate for that.
- Inserts and magnets are simple solids: a sleeve at the knurl diameter with a groove, and a plain disc.
  No threads are modelled.
- Pockets need a flat face, like holes. A buried nut trap's slot runs straight to the part's boundary
  along `slot_direction`; it does not look for the nearest side.
- Magnets get no material (the library has no NdFeB), and their pole direction is not recorded.
- Magnets, inserts and nut traps are recorded on the feature that cut them; if the part is moved
  afterwards, `fasten` checks the pocket is still where it was recorded.
