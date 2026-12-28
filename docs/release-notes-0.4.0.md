OpenFillet 0.4.0 fills in the everyday parts of mechanical design: tapered and up-to-face extrudes, drafts and
springs, the hardware and drive parts a machine is built from, the hand calculations that size them, and sheet
metal ready for the press brake. The copilot has 100 tools, up from 88 in 0.3.0. The new ones load only when a
request needs them, so ordinary requests do not get longer.

## Modelling

- **Extrudes and pockets.** `extrude` takes a `taper`, a second length to the other side (`length2`) and
  `up_to_face`; `pocket` goes `up_to_face` too.
- **Edges.** `chamfer` takes a second size or an angle for unequal chamfers, and `fillet` and `chamfer` can take
  every edge of the faces you name.
- **Patterns.** `pattern` makes grids (`count2`, `spacing2`, `direction2`) and mirrors across a face
  (`mirror_face`).
- **Shaping.** New tools `draft` (draft angles for moulded and cast parts), `split` (a solid in two with a plane),
  `offset_solid` (grow or shrink a whole solid) and `spring` (helical compression springs with their rate,
  stresses, buckling and natural frequency, and the model).

## Standard parts and drives

- **Power transmission.** `add_standard_part` adds helical gears, internal (ring) gears that mesh with a pinion,
  timing pulleys (GT2, GT3, HTD, MXL, XL, T5, T10), ISO 606 and ANSI sprockets, DIN 705 shaft collars, DIN 471 and
  DIN 472 retaining rings with their grooves, and ISO 14 spline shafts. Gears, pulleys and sprockets can have a
  tapped set screw hole through the hub.
- **Hypoid gears in motion studies.** Mark a gears joint `hypoid: true` (offset bevel gears, as in a car's rear
  axle, with the radii in the ratio of the teeth) and `motion_study` turns them the way bevel gears turn.
- **Fasteners.** ISO set screws, threaded rod, lock, thin and flange nuts, spring washers, fine metric screws and
  nuts from M8, and inch hex cap and button head screws. `fasten` can use a lock, thin or flange nut.
- **Magnets** get an NdFeB material, so they have a mass and a price.

## Threads and holes

- Trapezoidal (Tr, ISO 2904) and ACME lead screw threads for `thread` and `hole`, cosmetic or modelled.
- Thread start chamfers and DIN 76 undercuts.
- `hole` makes spotfaces, bolt circles and grids, and ISO 286 tolerances such as H7 with their limits and callout.
- `bolt_joint` gives a screw's preload and tightening torque (VDI 2230) and the thread engagement a tapped hole
  needs.

## Engineering calculations

A new `engineering` group, loaded on request: ISO 286 fits and Lamé press fits (holding torque, press force and
shrink temperature), tolerance stack-ups (worst case and RSS), ISO 281 bearing life, shaft strength and twist,
beam deflection, and timing belt length and centre distance. `key_check` sizes a DIN 6885 key and cuts the keyway
into the shaft or hub.

## Sheet metal

- **For the press brake.** Gauge thicknesses (steel, galvanized, stainless, Brown & Sharpe); springback and the angle
  to bend to, the V die, the bending force and the smallest flange for each bend; a suggested bend order; and a
  press brake setup sheet as CSV. Bend tables are interpolated between rows.
- **Blank and grain.** The blank's size and mass, how many fit on a stock sheet, and the rolling direction, with
  bends along the grain flagged.
- **Forms and hardware.** Embosses, stiffening ribs, louvres and extruded holes, and self-clinching nuts, studs and
  standoffs with their mounting holes. The flat pattern DXF can put bend lines on `BEND_UP` and `BEND_DOWN` layers
  and form footprints on a `FORM` layer.
- **Checks and cost.** `check_manufacturability` checks cutout spacing and edge distance, narrow slots, and forms
  and fasteners near bends and edges; `estimate_cost` prices forming and fasteners.

## Stress analysis

`analyze_stress` takes moment loads and remote loads (a force at a point, carried by a rigid bracket), elastic
supports (springs or a foundation modulus, with their reactions), symmetry planes at any angle, finer mesh at
chosen edges and points, and faces held at temperatures: it solves the heat conduction and the thermal stress in
one step and can plot the temperature.

## Fixed

- `motion_study` no longer stops on a coupling it cannot follow that the study does not turn; it lists it instead.
- `motion_study` no longer mistakes a joint on a gear carrier (such as a hinged cover) for the carrier's own.
- The ratio `motion_study` reports for bevel gears has the right sign when a gear sits beyond where the axes meet.

## Upgrade

Run the installer again, or:

```bash
pipx upgrade openfillet
```

With uv: `uv tool upgrade openfillet`. If you installed the FreeCAD add-on, update it in the Addon Manager.

The engineering calculations and sheet metal numbers are rough hand calculations from standard tables and typical
material values; check them against your supplier's data before you rely on them.

The [changelog](https://github.com/Amir-Parsian/openfillet/blob/v0.4.0/CHANGELOG.md) has every change. New to
OpenFillet? Start with the [README](https://github.com/Amir-Parsian/openfillet#install-and-start).
