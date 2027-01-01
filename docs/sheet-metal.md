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
- *"A cover in 16 gauge stainless, grain along X."*
- *"Write the press brake setup sheet for the bracket."*
- *"Unfold this STEP of a bent bracket."* (see [Unfolding parts made elsewhere](#unfolding-parts-made-elsewhere))
- *"Add two stiffening ribs across the cover and a row of louvres on the back flange."*
- *"Press M4 self-clinching nuts into the bracket at the four corners."* (see [Forms and hardware](#forms-and-hardware))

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

**Thickness by gauge.** `gauge` gives the thickness from a gauge table instead of `thickness`: steel sheet
uses the Manufacturers' Standard Gauge, galvanized and stainless steel their own tables, and aluminium,
copper and brass the Brown & Sharpe (AWG) gauge. The material picks the table (`gauge_system` overrides
it), so 16 gauge is 1.519 mm in mild steel, 1.587 mm in stainless and 1.291 mm in aluminium. The gauge is
kept in the description: change the material and the thickness follows; give a `thickness` and it
replaces the gauge (a call with both is refused).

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
Your fabricator's numbers are better: put them in `bend_table` or `k_factor`. A bend between two rows of
the bend table gets a K-factor interpolated between them: by radius between rows of the same thickness,
otherwise (or outside those rows) by R/t over all rows. Only a bend outside the table's range falls back to the chart, and the
result says so. The result lists each bend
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
| `FORM` | the footprint of each form (and a small centre cross), for the form tool; not cut |

With `bend_layers: by_direction` the bend lines go on `BEND_UP` and `BEND_DOWN` instead, as seen in the
file, for machines and CAM programs that read the direction from the layer.

By default the blank's corner is moved to (0, 0); the result says where the base's origin went. With
`move_to_origin` false the base keeps its x and y. An `.svg` path writes the same contours and bend lines
without the notes.

## Forms and hardware

`forms` adds shapes pressed into a face, and `hardware` adds self-clinching fasteners. Each sits on the
flat part of one face (`face`: `base`, the default, or a flange id), at a point in that face's flat
coordinates, like a cutout, and must stay off the bend zones and inside the face. Forms get ids `M1`,
`M2`… and fasteners `P1`, `P2`…; change or remove them by id like flanges and cutouts. Removing a
flange removes what is on it.

| form | given by | what it is |
|---|---|---|
| `emboss` | `center`, `diameter` (circle) or `width` × `length` (rect, `angle`), `height` | a raised boss with sloped walls and a flat top, hollow underneath |
| `rib` | `start`, `end`, `width`, `height` | a stiffening bead with round ends along a line |
| `louvre` | `center`, `length`, `width`, `height`, `angle`, `open` | a raised hood open on one long side (`left` of its length direction, or `right`), for air |
| `extruded_hole` | `center`, `diameter` or `thread`, `height`, `wall` | a hole with a collar drawn out of the sheet, to tap a thread in thin sheet |

Forms rise toward the top face side (`side: up`, as for bends) or from the bottom face (`side: down`).
`height` is the depth; the side walls are `wall_angle` from the face's normal (default 30°), and
the sheet keeps its thickness through the form. A form whose inside would close up (too narrow for its
height and the thickness) is refused.

An extruded hole's `thread` (for example `M4`) sets the bore to the tap drill. The collar's wall is
`wall` (default 0.4 × thickness) and its `height` is measured from the far face. The blank gets a pilot
hole whose metal makes the collar: the disc between the pilot and the bore holds as much as the
collar beyond the sheet. Without `height` the collar is as high as a pilot of half the bore allows,
at most 2 × thickness. The result gives the pilot hole's diameter.

| fastener | sizes | mounting hole |
|---|---|---|
| `nut` | M2.5 to M8 | pressed in from `side`; its body stands on that side, the other side is flush |
| `stud` | M2.5 to M8 | its thread stands `length` (default 10 mm) out of `side`, the head flush on the other |
| `standoff` | M2.5 to M5 | its barrel stands `length` (default 8 mm) out of `side` |

The mounting hole is cut in the blank and is in the DXF. The fasteners are one object next to the part,
`<part>_Hardware`, rebuilt with it, so the part's volume and mass stay the sheet's. The result lists
each fastener's mounting hole, the thinnest sheet it holds in and the least distance from its centre
to the sheet's edge. The sizes are typical values for steel self-clinching fasteners; take the
mounting hole and edge distance from the catalogue of the fastener you buy.

Forms are made from the flat blank, so the flat pattern is unchanged apart from pilot and mounting
holes; the `FORM` layer of the DXF shows where each form goes. `estimate_cost` adds a forming cost
per form and a tool setup for each kind of form per batch, and a cost per fastener
([part-cost.md](part-cost.md)).

## For the press brake

The result has what the press brake operator needs for each bend, besides the K-factor and allowance:

| field | meaning |
|---|---|
| `bend_to_deg`, `springback_deg` | The sheet springs back when the punch lifts, so the press bends further than the drawing: `bend_to_deg` is the angle to bend to so that the part ends up at its drawn angle and radius. Springback grows with the radius and the yield strength and falls with the stiffness and the thickness: a fraction of a degree for a tight bend in mild steel, several degrees for a large radius in aluminium. |
| `force_kn` | The air bending force for that bend's length: F = 1.42 × Rm × t² × L / V (kN, with Rm in MPa, t and V in mm, L in m). |
| `to_grain` | With `grain`: along the grain, across it, or at an angle. |

`press_brake` gives the V die opening (about 8 × t, 6 × t for thin and 10 to 12 × t for thick sheet,
rounded to a standard die), the inside radius air bending gives in it (about V / 6), the smallest flange
that die can hold (about 0.7 × V), the force per metre and the largest force of the part. Young's modulus,
the yield strength and the tensile strength come from the [material library](materials.md) when the
material is in it; what it lacks, and everything for materials not in it, from a typical sheet grade of the
K-factor class (aluminium 5052-H32, cold-rolled mild steel or stainless 304). Give `tensile_strength_mpa`
for your sheet's.

A hem has no angle to bend to: it is pre-bent to 30 to 45° and then flattened. Neither has a bend whose
radius is so large for the sheet that it would have to be bent past 180° (thin sheet at large radii springs
back most of the way): its note says to bottom or roll it, or to use a smaller radius.

`bend_order` suggests an order for the bends. Bends on a flange (a channel's lips, a hem on a flange) come
before the bend that carries that flange, so each is made while its flange is still flat. Among the
others, short bends come before long ones, so opposite edges of a box follow each other. It does not
check the part against the punch and the die: deep boxes and long return flanges may need goose-neck
tools or another order.

**Setup sheet.** `export_flat_pattern` with a `.csv` path writes these numbers as a setup sheet, one row
per bend in the bend order: step, bend, direction, angle, angle to bend to, springback, inside radius,
K-factor, bend allowance and deduction, length, force, grain and a note.

## Blank, stock sheet and grain

`blank` gives the flat pattern's bounding rectangle, its area and mass, and how many blanks fit on a stock
sheet in a grid: `stock_sheet` (default 2500 × 1250 mm), 5 mm between blanks and 10 mm along the sheet's
edges, the blank turned whichever way fits more. `material_used_percent` is the share of the sheet in
parts and `sheet_mass_per_part_kg` the sheet's mass divided among them, which is what a part costs in
material. Nesting software, which fits blanks of other shapes into each other, does better.

`grain` is the rolling direction of the sheet, `x` or `y` in the flat pattern (the base's axes). Rolled
sheet bends best across the grain; along it, the outside of the bend can crack, most of all in hard
material and at small radii. With a grain each bend says how it lies to it, the blank is laid on the stock
sheet with its grain along the sheet's length (the rolling direction of stock sheet), and the
manufacturability check flags bends along the grain.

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
| Cutout spacing | Cutouts at least 2 × thickness apart, or the web between them tears or bulges (two round holes are measured by the geometric check). | warning |
| Cutouts near edges | Non-round cutouts at least 2 × thickness from the sheet's edge. | warning |
| Narrow cutouts | Slots and rectangular openings at least as wide as the sheet is thick, or the punch breaks. | warning |
| Grain direction | With `grain`: bends along the rolling direction. A warning in hard material, at radii under 2 × thickness and for hems; otherwise information. | warning / info |
| Forms near bends | Forms at least 3 × thickness + bend radius from a bend. | warning |
| Forms near edges | Forms at least 3 × thickness from the sheet's edge. | warning |
| Form depth | Embosses and ribs at most 3 × thickness deep, louvres 5 × thickness. | warning |
| Form spacing | Forms and fasteners on one face at least 3 × thickness apart. | warning |
| Fastener edge distance | A fastener's centre at least its catalogue edge distance from the sheet's edges and bends. | warning |
| Fastener sheet | The sheet at least as thick as the fastener needs, and not stainless steel or titanium (self-clinching fasteners need a sheet softer than themselves). | warning |

## Limits

- Unfolding needs flat faces and cylindrical bends of constant thickness. Rolled (conical) parts, forms
  and parts with rounded edges are refused. A notch across a bend gives two bend lines, one on each side.
- Flanges go on the base's edges or on a flange's far edge, not on a flange's side edges.
- Corners close only for two 90° flanges bent the same way at a square corner. Other corners stay open; if
  flanges would run into each other there, the tool refuses the part and says which ones collide.
- A closed hem is built with a 0.05 mm gap, because two faces cannot touch in one solid.
- The K-factor chart is a general guide for air bending. Bottoming and coining are not modelled.
- Springback, the V die and the bending force are rules of thumb for air bending: springback from the
  elastic-plastic bending formula (no work hardening, no anisotropy), the force from the press brake
  makers' formula. Use them to set up the first part and to choose a press, then go by your trials and
  your tooling charts. Bottoming and coining forces are several times the air bending force.
- The bend order is a heuristic; it does not check collisions with the punch, the die or the machine.
- Nesting counts rectangular blanks in a grid on one stock sheet; it does not nest shapes into each other
  or mix parts.
- Holes made with the `hole` tool or by booleans on the folded solid are not in the part's own flat
  pattern. Use cutouts, or unfold the changed part with `unfold_sheet_metal`.
- Curved (rolled) flanges are not supported.
- Forms are modelled with the sheet's full thickness and straight sloped walls; the metal thins and the
  corners round in a real form tool. Embosses are round or rectangular, ribs straight. Lances, dimples,
  card guides and bridges are not modelled. Forms cannot cross a bend.
- The forms' depth and spacing rules are rules of thumb for steel and aluminium; your form tools set the
  real limits.
- Self-clinching fasteners are metric, M2.5 to M8, in three kinds; inch sizes, floating nuts, blind
  fasteners and rivet nuts are not in the table. The bodies are simple cylinders, not the real knurled
  shapes.
