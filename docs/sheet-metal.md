# Sheet metal

The `sheet_metal` tool makes bent sheet metal parts: brackets, channels, covers and boxes. You describe the
part as a flat base, the flanges bent up or down from its edges, and the holes in it. The copilot builds
the folded 3D solid and the flat pattern from that description, and `export_flat_pattern` writes the flat
pattern as a DXF for the laser or punch, with the bend lines and bend notes on their own layers.

The description is saved in the document. When you change the thickness, a radius or a flange's height,
the copilot changes the description and builds the part and its flat pattern again, so the two always
match.

## Asking for sheet metal

- *"A U bracket 50 wide, 30 high, in 2 mm aluminium."*
- *"An L bracket from 1.5 mm steel, 60 × 40 base, 25 mm flange, with two 5 mm holes in the flange."*
- *"A box 120 × 80 × 40 from 1 mm stainless, open at the top."*
- *"Add a hem to the front edge of the cover."*
- *"Make the flanges 35 mm high and the sheet 2.5 mm."*
- *"Export the flat pattern as DXF."*
- *"Unfold this STEP of a bent bracket."* (see [Unfolding parts made elsewhere](#unfolding-parts-made-elsewhere))

## How the part is described

The **base** lies on the XY plane, from z = 0 to the thickness. It is a `width` × `length` rectangle from
(0, 0), or a polygon `outline`. The base is the part's outside: a flange's outer face is flush with the
base's edge, so a U bracket from a 50 mm wide base is 50 mm wide overall.

The sides of a rectangle are called `front` (y = 0), `right` (x = width), `back` (y = length) and `left`
(x = 0). The sides of an outline are `E1`, `E2` and so on: `E1` runs from the first point to the second.

Each **flange** names the `edge` it is bent from. That is a side of the base, or another flange's id for
that flange's far edge (a lip on a channel, for example). Flanges get the ids `F1`, `F2`... in order; hems
are `H1`..., jogs are `J1`....

| field | meaning | default |
|---|---|---|
| `type` | `flange`, `hem` (folded flat back, 180°) or `jog` (a Z-shaped step) | `flange` |
| `height` | flange: the outside height, measured to the virtual sharp (at 90° this is the height you measure with a ruler from the outside of the base); hem: its length from the outside of the fold; jog: how far it reaches past the edge | |
| `angle` | bend angle, 0.5° to 150° | 90 |
| `direction` | `up` bends toward the base's top face; on a flange, `up` points a lip inward | `up` |
| `radius` | inside bend radius | the part's `bend_radius`, which defaults to the thickness |
| `offset_start`, `offset_end` | shorten the flange at the start or end of its edge | 0 |
| `relief` | bend relief where the flange ends inside its edge: `rect`, `round` or `none` | `rect` |
| `relief_width` | relief width; the relief goes one thickness past the bend | the thickness |
| `gap` | hem: the inside gap; 0 makes a closed hem | the thickness |
| `offset` | jog: the step between the faces before and after it | |

**Cutouts** are holes and openings in the base or in a flange: `circle` (by `diameter`), `rect` (`width`,
`height`, optional corner `radius` and `angle`), `slot` (overall `length`, `width`, `angle`) or `polygon`
(`points`). `face` is `base` or a flange id. On the base, `center` is an (x, y) point. On a flange it is
(u, v): u runs along the flange's edge, from the edge's start, and v goes up the flange from its outer
virtual sharp, the same way you would measure it on the folded part. Cutouts must stay off the bends; the
error says which u and v range the flat part of a face has. Holes made with the `hole` tool on a sheet
metal part are not in its flat pattern, so the copilot uses cutouts instead.

Ids also let you change the part later: give `object` and only the fields to change. A flange or cutout
with an id that exists is changed field by field; one without an id, or with a new id, is added; `remove`
takes flanges and cutouts away, with the flanges and cutouts that sit on them. Values you did not give
stay unset in the description, so they keep following their defaults: make the sheet thicker, and a bend
radius that you never set grows with it.

## Bends and the flat pattern

The flat pattern uses the K-factor: the neutral line sits at K × thickness from the inside of the bend.
For each bend of angle θ, inside radius R and thickness t:

- bend allowance BA = θ × (R + K × t), the length of the neutral line in the bend
- setback = (R + t) × tan(θ / 2), from the virtual sharp to where the bend starts
- bend deduction BD = 2 × setback − BA

A flange of outside height h is h − BD long in the flat, measured from the bend's start on the base
side. For an L bracket with legs a and b the blank is a + b − BD long.

The K-factor comes from, in this order: `k_factor` if you give one; a row of your `bend_table` with the
same thickness and radius (each row is `[thickness, radius, k_factor]`); otherwise this chart for air
bending, by the material's hardness and R/t:

| R / t | soft (aluminium, copper, brass) | medium (mild steel) | hard (stainless, titanium) |
|---|---|---|---|
| up to 1 | 0.33 | 0.38 | 0.40 |
| up to 3 | 0.40 | 0.43 | 0.45 |
| more than 3 | 0.50 | 0.50 | 0.50 |

These are the usual values from press brake tables. If no material is given, the medium column is used.
Your fabricator's numbers are better: put them in `bend_table` or `k_factor`. The result lists each bend
with its angle, radius, K-factor and where it came from, the allowance and the deduction.

The flat pattern is a hidden object next to the part, named after it with `_Flat`. It has the part's area
times its thickness as its volume, and the tool checks that the folded solid has the same volume as the
flat pattern predicts.

## Corners and reliefs

Where two 90° flanges bent the same way meet at a square corner of the base, one of them runs to the
corner and the other stops 0.2 mm short of the first one's inside face, so the box closes without
overlapping. The flange on the longer edge runs through. Set `corners` to `open` to stop both at the
corner instead, as they are at any other angle. Flanges at an acute corner are trimmed so their bends stay
inside the outline.

Where a flange ends inside its edge (because of `offset_start` or `offset_end`, or at an inside corner of
an outline), the base gets a bend relief beside the bend, so the sheet does not tear. With `relief`
`none` there is none and the manufacturability check warns.

## The DXF

`export_flat_pattern` writes the flat pattern at 1:1 in millimetres as DXF R12, which laser and punch
software reads:

| layer | content |
|---|---|
| `OUTLINE` | the cutting contours: the blank's outline and every hole and cutout |
| `BEND` | the bend lines, dashed, in the middle of each bend zone |
| `BEND_NOTES` | a note beside each bend line, for example `F1 UP 90° R2` |

By default the blank's corner is moved to (0, 0); the result says where the base's origin went. With
`move_to_origin` false the base keeps its x and y. An `.svg` path writes the same contours and bend lines
without the notes.

## Unfolding parts made elsewhere

`unfold_sheet_metal` makes the flat pattern of a bent solid that was not made with `sheet_metal`: a STEP of
a bent part from another CAD program or a supplier, or a `sheet_metal` part that was changed afterwards, for
example with holes from the `hole` tool or a boolean cut. Ask for it like this:

- *"Unfold the imported bracket and export the flat pattern as DXF."*
- *"The STEP is 1.5 mm stainless; make the flat pattern with our bend table."*

The tool finds the sheet itself. It starts at the largest flat face; the faces that meet it smoothly,
edge to edge (flat faces and cylindrical bends), are one side of the sheet, and the thickness is the
distance to the face opposite. Each bend's inside radius and angle come from its cylinders, and its
allowance from the K-factor: `k_factor` if you give one, a matching `bend_table` row, the chart for
`material` (or the material assigned to the part), or, for a changed `sheet_metal` part, the settings of
the part it was made from.

The flat pattern is a hidden object named after the part with `_Flat`. It is seen from the side of the
largest flat face, so a bend toward you is `UP`. `export_flat_pattern` writes it with the same layers and
bend notes as above (the bends are called `B1`, `B2`... in the order the tool reaches them). After you
change the part, unfold it again: the flat pattern does not follow by itself.

The tool refuses a solid that is not sheet metal: one whose volume is not what a sheet of that thickness
with those faces would have (a machined block, a casting, rounded or tapered edges), faces of other shapes
(cones, spheres, freeform) in the sheet's surface, or a flat pattern that would overlap itself. A flat
plate is a sheet without bends.

## Manufacturability

`check_manufacturability` with `process: sheet_metal` reads the description when the part has one. It
takes the thickness from it and adds three checks to the geometric ones ([dfm.md](dfm.md)):

| check | rule | severity |
|---|---|---|
| Flange length | The flat part of each flange should be at least 4 × the thickness, so the press brake die can hold it. | warning |
| Bend relief | A flange that ends inside its edge needs a relief at least as wide as the thickness. | warning |
| Cutouts near bends | Non-round cutouts at least 2.5 × thickness + bend radius from a bend (round holes are measured by the geometric check). | warning |

## Limits

- Unfolding needs flat faces and cylindrical bends of constant thickness. Rolled (conical) parts, forms
  and parts with rounded edges are refused. A notch across a bend gives two bend lines, one on each side.
- Flanges go on the base's edges or on a flange's far edge, not on a flange's side edges.
- Corners close only for two 90° flanges bent the same way at a square corner. Other corners stay open; if
  flanges would run into each other there, the tool refuses the part and says which ones collide.
- A closed hem is built with a 0.05 mm gap, because two faces cannot touch in one solid.
- The K-factor chart is a general guide for air bending. Bottoming and coining, springback and grain
  direction are not modelled.
- Holes made with the `hole` tool or by booleans on the folded solid are not in the part's own flat
  pattern. Use cutouts, or unfold the changed part with `unfold_sheet_metal`.
- Forms (louvres, embosses, ribs) and curved (rolled) flanges are not supported.
