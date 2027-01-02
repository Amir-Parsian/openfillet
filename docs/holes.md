# Holes and threads

The `hole` tool drills screw holes into a flat face, or radially into a shaft, in one step: clearance holes,
tapped holes (metric coarse and fine, Unified inch, pipe threads) and plain holes, each optionally counterbored
or countersunk. The `thread` tool puts a thread on a shaft, a pipe end or an existing bore. Sizes come from
built-in tables (ISO for metric screws, ASME for inch screws, ISO 228-1 / ISO 7-1 for BSP and ASME B1.20.1 for
NPT pipe threads), so the copilot doesn't have to know or guess them. FreeCAD records what each hole and thread
is for (for example "M3 clearance, counterbored for ISO 4762"), so drawings, BOMs and later edits can use that
information.

## Asking for holes

Describe the holes the way you would on a drawing:

- *"Add four M3 holes, counterbored for socket head screws, 5 mm from the corners of the top face."*
- *"M5 tapped hole, 10 mm deep, in the center of the top face."*
- *"Two M6 clearance holes with a close fit, 30 mm apart, through the flange."*
- *"Three M4 holes along the front edge, countersunk for flat head screws."*
- *"A 4 mm hole, 6 mm deep, with a drill point."*
- *"Tap a 1/4-20 hole 1/2" deep, thread 3/8" deep, in the middle of the top face."*
- *"Four #10 clearance holes for socket head cap screws, counterbored, through the plate."*
- *"3/8 UNF tapped hole, through."*
- *"M10x1 fine thread, 15 mm deep."* / *"A 1 1/2-6 UNC tapped hole, 2 in deep."*
- *"A G1/4 port 12 mm deep"*, *"Rc1/2 taper port"*, *"1/4 NPT port in the side face."*
- *"An M5 cross hole through the shaft, 30 mm from the end."* / *"Two 4 mm holes, 6 mm deep, at 0° and 90° around
  the shaft, 15 mm up."*
- *"Model the M6 thread so I can print it, with 0.2 mm clearance."*

If you don't name a fit, clearance holes use the *normal* fit (ISO 273 or ASME B18.2.8). Tapped holes get a cosmetic
thread. Ask for a "modeled thread" if you need the real thread geometry, for example for 3D printing; it is slower
to compute (see [Modeled threads](#modeled-threads)).

## What gets built

- **PartDesign** (the face belongs to a Body): a sketch on the face with one fully constrained circle
  per hole (`HoleSketch`), and a FreeCAD `PartDesign::Hole` feature. Its thread type, size, fit,
  counterbore or countersink and depth are set, so you can open the feature in FreeCAD and change it
  like any hole you made yourself.
- **Part** (the face belongs to a plain solid, such as an imported STEP file): one revolved tool solid
  per hole, fused into a hidden `HoleTools` object and subtracted from the part with a `Part::Cut`
  named `Holes`.

Either way, the new feature gets a `CopilotHoles` property (group *Copilot*) holding the design
intent as JSON, for example:

```json
{"kind":"clearance","size":"M3","fit":"normal","drill_diameter":3.4,"drill_standard":"ISO 273 normal",
 "head":{"type":"counterbore","diameter":6.5,"depth":3.3,"standard":"ISO 4762"},"depth":"through_all",
 "object":"Body","face":"Face6","axis":[0,0,-1],"positions":[[5,5,8],[55,5,8]]}
```

Depth is measured from the face to the end of the cylindrical part of the hole, counterbore
included. An angled drill point (118°) adds a cone below that depth. Holes run along the face's
inward normal.

New keys are only ever added to this record: a taper port adds `"taper":"1:16"` and its bore diameters, a
modeled thread its `clearance`, a radial hole `"surface":"cylinder"`. Readers of `CopilotHoles` can ignore
keys they don't know.

## Tool parameters

| Parameter | Meaning |
|---|---|
| `object` | Body, PartDesign feature or Part solid to drill into |
| `face` | Flat face to drill into, for example `Face6`, or the cylindrical outside of a shaft or tube (radial holes) |
| `positions` | Hole centers `[[x, y, z], ...]` on the face (within 0.05 mm of its plane, or of the cylinder) |
| `radial_positions` | Cylindrical faces only, instead of `positions`: `[[axial, angle], ...]`, see [Radial holes](#radial-holes) |
| `pattern` | Flat faces only, instead of `positions`: a bolt circle or a grid, see [Hole patterns](#hole-patterns) |
| `size` | `M1.6` … `M24` (coarse threads), fine `M3x0.35` … `M24x2` (`M8x1`, `M10x1.25`), inch `#0` … `2` in UNC, UNF, UNEF and 8-UN (`1/4-20 UNC`, `#10-32`, `1/2-13`, `3/8 UNF`, `1 1/4-7`, `1 1/2-8 UN`), pipe `G1/4`, `Rp1/2`, `Rc1/2`, `1/4 NPT` and lead screw `Tr16x4`, `Tr8x8(P2)`, `1/2-10 ACME` (tapped only), or `custom` with `diameter` |
| `kind` | `clearance` (default with a screw size), `tapped` (default with a pipe or lead screw size), or `plain` (default without a size; uses `diameter`) |
| `tolerance` | Plain holes: an ISO 286 hole class such as `H7`, see [Toleranced holes](#toleranced-holes) |
| `fit` | Clearance fit per ISO 273 / ASME B18.2.8: `close`, `normal` (default), `loose` |
| `diameter` | Hole diameter for `plain` holes or `size=custom` |
| `depth` / `through_all` | Blind depth, or through the whole part (taper pipe ports need a depth) |
| `thread_depth` | Tapped blind holes: thread depth when it is shorter than the drilled depth |
| `units` | `mm` (default) or `in`: the unit of `diameter`, `depth`, `thread_depth`, `head_diameter`, `head_depth`, `thread_clearance` and the axial part of `radial_positions`. Positions are always document coordinates in mm |
| `head` | `none` (default), `counterbore`, `countersink`, `spotface` (see [Spotfaces](#spotfaces)) |
| `head_diameter`, `head_depth`, `countersink_angle` | Override the standard head dimensions |
| `model_thread` | Cut the real helical thread instead of a cosmetic one (parallel threads only; slower) |
| `thread_clearance` | Modeled threads: radial clearance added to the thread, 0 to 0.4 × pitch, for example 0.15 mm for FDM printing |
| `left_hand`, `starts` | Tapped holes: a left-hand thread, and the number of starts (1 to 4, metric, Unified, Tr and ACME), see [Left-hand and multi-start threads](#left-hand-and-multi-start-threads) |
| `drill_point` | `flat` (default) or `angled` (118°), for blind holes |
| `label` | Label of the new feature |

The copilot gets a clear error if a position is not on the face or a combination doesn't make sense (for
example a counterbore deeper than the hole). Nothing in the document changes in that case. The result
lists the drill and head dimensions, the removed volume and the number of new hole faces, plus warnings
when a counterbore runs past the edge of the face or two holes overlap. It also gives the drawing
callout (`Ø3.4 THRU ⌴ Ø6.5 ↧3.3`, `M8×1 ↧12`, or for an inch hole `Ø.201 ↧.50, 1/4-20 UNC-2B ↧.375`), the stock
drill of inch holes (`#7`, `F`, `17/64`) and, for inch sizes or `units: "in"`, the dimensions in inches.

Any length argument of any tool may also be written with its unit, for example `"0.25 in"`, `"1/4 in"`,
`"1 1/2\""`, `"6 mm"` or `"2.5 cm"`; it is converted to millimetres. A bare fraction such as `"1/4"` is
refused, because in a millimetre field it is almost always meant as inches.

## Fine metric threads

Write the pitch after the diameter: `M8x1`, `M10x1.25`, `M12 x 1.5`, `M20×2`. A pitch that is the coarse one
names the coarse thread (`M8x1.25` is `M8`). A pitch that ISO 261 doesn't list for that diameter is refused with
the pitches it does list. Fine tapped holes are drilled with the ISO 2306 tap drill (about diameter minus pitch);
clearance holes and heads follow the diameter, so an `M8x1` clearance hole is the same as an `M8` one. In a Body
the `PartDesign::Hole` is set to FreeCAD's ISO metric fine profile of that size. Callouts and drawings keep the
pitch: `M8×1 ↧12`, `M8×1-6H THRU`.

## Inch holes

Inch sizes are written as in the US: `1/4-20 UNC`, `#10-32 UNF`, `1/2-13`, `0.250-20`, `No. 10-32`,
`1/4"-20 UNC-2B`, `1 1/4-7`, `1-1/2-12 UNF`, `2-4.5`. Without the threads per inch or the series the coarse
thread (UNC) is used, so `1/4` is `1/4-20 UNC`; with the pitch the series follows from it (`1/4-28` is UNF,
`1/4-32` UNEF, `1 1/2-8` 8-UN). A bare number such as `3` is refused as ambiguous (M3 or #3).

- **Tapped holes** are drilled with the stock tap drill (for about 75 % thread) and get a class 2B
  cosmetic thread; in a Body the `PartDesign::Hole` is set to FreeCAD's own UNC / UNF / UNEF thread
  of that size, so the thread, its class and depth are FreeCAD properties you can edit. FreeCAD has no
  8-UN profile: those holes are drilled at the tap drill size, the thread is recorded in `CopilotHoles`
  and the result says so.
- **Clearance holes** use ASME B18.2.8 close / normal / loose. ASME B18.2.8 has no #12 or 9/16 size and
  stops at 1 in: use a plain hole with a diameter for those.
- **Counterbores** fit ASME B18.3 socket head cap screws, **countersinks** ASME B18.3 flat head socket
  cap screws, at 82° (up to 1 in).
- **Drawings** print the callouts of inch holes in decimal inches the ASME Y14.5 way, without the
  leading zero: `4× Ø.281 THRU ⌴ Ø.438 ↧.266`, `Ø.201 ↧.50, 1/4-20 UNC-2B ↧.375` (drill and its depth,
  then the thread and its depth), `1/4-20 UNC-2B THRU`. The rest of the drawing (sizes, hole
  positions) stays in millimetres.

## Pipe threads

| Write | Thread | Hole |
|---|---|---|
| `G1/4`, `BSPP 1/4`, `1/4 BSP` | ISO 228-1 parallel (not pressure tight on the thread) | parallel, tapped at the G tap drill |
| `Rp1/2` | ISO 7-1 parallel internal, mates with R | parallel, tapped at the G tap drill |
| `Rc1/2`, `BSPT 1/2` | ISO 7-1 taper internal (1:16) | **tapered bore** (1:16 on diameter) |
| `R1/2` | ISO 7-1 taper external | refused for holes (it is the thread on the pipe); use `Rc` or `Rp`, or the `thread` tool on a pipe |
| `1/4 NPT`, `1/4-18 NPT` | ASME B1.20.1 taper (1:16) | **tapered bore** (1:16 on diameter) |

Sizes run from 1/16 to 2 in (NPT 1/16 to 2, BSP 1/16 to 2 including the G-only 5/8, 7/8, 1 1/8 and 1 3/4).
With a pipe size the default kind is `tapped`; pipe threads have no clearance holes or standard heads.

For taper threads the hole is the drill-and-ream shape of the port: a bore that narrows by 1/16 of its depth on
diameter, starting at the face with the minor diameter of the thread at the gauge plane (Rc) or at the
hand-tight plane (NPT), so a tapered pipe tap cuts a full thread. The result gives `bore.diameter_at_face` and
`bore.diameter_at_depth`, and the recommended depth (`thread_length`: gauge length plus the wrench make-up for
Rc, L2 for NPT). In a Body the `PartDesign::Hole` uses FreeCAD's own NPT / BSP thread where it has one and
`Tapered` with the 1.79° half angle; where it has none, the taper is still built and checked (the hole's cone
is measured) and the thread recorded. A taper port can't be `through_all`: give the depth.

## Radial holes

Pick the cylindrical outside of a shaft or tube as `face` and give `radial_positions`: `[axial, angle]` per hole.
`axial` is the distance along the cylinder's axis from its lower end (in mm, or inches with `units: "in"`);
`angle` is in degrees around the axis, 0 pointing along +X for a shaft along Z (+Y for a shaft along X, +Z for one
along Y), 90 a right-handed quarter turn. For example on a Ø20 shaft along Z from z=0, `[[30, 0]]` is a hole
entering at (10, 0, 30) and pointing at the axis. You can also give `positions` on the surface.

- Every hole points at the axis. `through_all` goes through the whole shaft (a cross hole); a blind depth
  is measured from the surface along the hole axis at its center.
- Holes at the same angle share one feature; each other angle gets its own (`features` lists them, `axes`
  their directions). In a Body each is a `PartDesign::Hole` on a sketch tangent to the shaft.
- The hole's tool starts 0.5 mm outside the surface, so nothing is tangent to the shaft.
- Errors explain what's wrong: a hole past the ends of the cylinder, wider than the shaft, a point off the
  surface, or a face that is the inside of a bore.

## Modeled threads

With `model_thread: true` (hole) or `modeled: true` (thread tool) the real 60° (55° for G and Rp) thread is cut:
a helical sweep of the ISO 68-1 / ASME B1.1 basic profile, flat crest and root, in both workflows.

- **PartDesign**: the `PartDesign::Hole` is drilled at the tap drill (or the tap drill plus the clearance), and a
  `PartDesign::SubtractiveHelix` of the thread profile follows it, so the Body stays parametric. FreeCAD's own
  `ModelThread` is not used, so both workflows build the same, checked thread on every FreeCAD version.
- **Part**: the helical ridge is fused to the hole's tool solid, and the result is a `Part::Cut` like other holes.
- Every modeled thread is checked: the solid must be valid and the swept volume must match the profile area
  times the helix length (Pappus), else the tool stops with an error and nothing changes.
- **Clearance for printing**: `thread_clearance` (hole) or `clearance` (thread tool) grows an internal thread and
  shrinks an external one by that much on the radius, at both the major and minor diameters: 0.1 to 0.2 mm
  suits most FDM printers. The result reports the modeled major and minor diameters.
- A modeled thread is a few seconds per hole (more for long, fine threads). Taper threads (R, Rc, NPT) are not
  modeled.

## Threads on shafts and in bores

The `thread` tool adds a thread to a cylindrical face that already exists:

- *"Thread the end of the shaft M8, 20 mm long."* / *"Make the pipe end a 1/2 NPT."* /
  *"Thread that 6.8 mm hole M8."* / *"Model a 3/8-16 thread on the stud for printing, 0.15 mm clearance."*

| Parameter | Meaning |
|---|---|
| `object`, `face` | The part and its cylindrical face: the outside of a shaft or pipe (external thread) or a bore (internal thread) |
| `size` | Any thread size the `hole` tool takes, plus `R` (external taper) for pipe ends |
| `length` | Thread length from the start end; default the whole face |
| `start_face` | The planar face at the end the thread starts from. Without it the free end of a shaft (the end that is not attached to anything) or the open end of a bore is used; a pin free at both ends needs it |
| `modeled`, `clearance` | Cut the real thread, with an optional radial clearance (see above) |
| `left_hand`, `starts` | A left-hand thread; the number of starts (1 to 4, metric and Unified) |
| `units`, `label` | As for `hole` |

The face's diameter must fit the size: a shaft a little under the major diameter (down to the 6g / 2A minimum,
or the pipe's outside diameter for pipe threads), a bore between the thread's minor diameters. Otherwise the error
lists the sizes that fit. A cosmetic thread leaves the geometry as it is; a modeled one cuts the thread (an
internal one also opens the bore to the tap drill if it is smaller).

Threads are recorded in a `CopilotThreads` property (a JSON list, one entry per thread) on the threaded object or
the new feature, with the designation (`M8-6g`, `1/4-20 UNC-2A`, `G1/2A`, `M8-6H`), pitch, length, start and end
points and the callout (`M8-6g × 20`). Entries for internal threads carry the same keys as a tapped
`CopilotHoles` record, so drawings list a threaded bore like a tapped hole.

On a drawing, `add_dimensions` gives each external thread a dimension across the shaft in a view that sees it
from the side, carrying the callout (`M8-6g × 20`), and the exported drawing (SVG, PDF, DXF) shows the thread the
ISO 6410-1 way: a thin line at the minor diameter along the thread, a thick line across where it ends, and three
quarters of a thin circle at the minor diameter in the view that looks at the threaded end.

## Left-hand and multi-start threads

`left_hand: true` (on `hole` for tapped holes, and on `thread`) makes a left-hand thread; `starts` (2 to 4) a
multi-start thread, whose lead is the number of starts times the pitch. Any thread can be left-hand; multi-start
threads are metric, Unified or lead screw threads (Tr, ACME).

| Thread | Designation | Drawing label |
|---|---|---|
| left-hand M8 | `M8-6H-LH` (bolt `M8-6g-LH`) | `M8-LH` |
| two-start M16×1.5, lead 3 (ISO 965-1) | `M16xPh3P1.5-6H` | `M16×Ph3P1.5` |
| left-hand 1/4-20 UNC | `1/4-20 UNC-2B-LH` | `1/4-20 UNC-LH` |
| two-start 1/4-20 UNC (ASME B1.1) | `.250-.050P-.100L (2 STARTS) UNC-2B` | |
| left-hand G1/2 | `G1/2-LH` (external `G1/2A-LH`) | `G1/2-LH` |

The records (`CopilotHoles`, `CopilotThreads`) gain `left_hand`, `starts` and `lead` only for such threads. A
modeled multi-start thread is one helical sweep per start, turned evenly about the axis; in a Body that is one
`PartDesign::SubtractiveHelix` per start. Every modeled sweep's handedness is checked on the result (the
material a quarter turn on must sit a quarter lead further along the axis for a right-hand thread). FreeCAD's
own `PartDesign::Hole` is set to a left-hand thread where it has the `ThreadDirection` property; it has no
multi-start threads, so those are recorded (and modeled, if asked) by OpenFillet only.

## Lead screw threads: trapezoidal and ACME

Lead screws and their nuts have the flatter flanks of power screw threads. They work with `thread` (on a
shaft, cosmetic or modeled) and with `hole` (a nut thread: `kind` defaults to `tapped`):

| Thread | Sizes | Profile | Classes |
|---|---|---|---|
| Metric trapezoidal (ISO 2901 to 2904, DIN 103) | `Tr8x1.5` to `Tr50x8`, the pitches of ISO 2902 for each diameter; `Tr8x2` too (the common 3D printer lead screw) | 30°, flank height 0.5 P, crest clearance ac 0.15 to 1 mm | `7H` nut, `7e` screw (ISO 2903 medium) |
| ACME general purpose (ASME B1.5) | `1/4-16 ACME` to `2-4 ACME` | 29°, height 0.5 P, allowance 0.010 in (10 tpi and finer) or 0.020 in | `2G` |

A multi-start lead screw is given by its lead and pitch the ISO way, `Tr8x8(P2)` (four starts, 8 mm per turn),
or as `Tr8x2` with `starts: 4`. Designations follow ISO 2903 (`Tr40x14(P7)LH-7e`) and ASME B1.5
(`1/2-10 ACME-2G`, multi-start `.500-.100P-.200L (2 STARTS) ACME-2G`). A nut is bored to the minor diameter
D1 = d - P; the modeled nut thread reaches D4 = d + 2 ac, the modeled screw thread's root d3 = d - P - 2 ac.

```json
{"tool": "thread", "args": {"object": "Shaft", "face": "Face1", "size": "Tr8x8(P2)", "length": 300, "modeled": true}}
```

## Thread chamfers and undercuts

`thread` can also shape the ends of the thread (real geometry, also with a cosmetic thread):

- `chamfer: true` chamfers the thread's start at 45°: a shaft's end down to the root diameter d3 (ISO 4753), a
  bore's mouth out to the major diameter D (a 90° countersink). The result gives the chamfer's diameter.
- `undercut: true` (external threads) cuts a DIN 76-1 form A thread undercut, a relief groove that lets the
  die or the turning tool run out. When the thread runs the whole face (up to a shoulder), the groove takes the
  last g2 of it and the result's `usable_length` is what is left of the thread; a shorter thread gets the groove
  right after it. Groove diameter dg, width g2 and corner radius r come from the table for the pitch (0.5 to
  3 mm; pitches in between, such as inch threads, are interpolated).

| Pitch | 0.5 | 0.7 | 0.8 | 1 | 1.25 | 1.5 | 1.75 | 2 | 2.5 | 3 |
|---|---|---|---|---|---|---|---|---|---|---|
| dg | d-0.8 | d-1.1 | d-1.3 | d-1.6 | d-2 | d-2.3 | d-2.6 | d-3 | d-3.6 | d-4.4 |
| g2 | 1.75 | 2.45 | 2.8 | 3.5 | 4.4 | 5.2 | 6.1 | 7 | 8.7 | 10.5 |
| r | 0.2 | 0.4 | 0.4 | 0.6 | 0.6 | 0.8 | 1 | 1 | 1.2 | 1.6 |

In a Body each is a `PartDesign::Groove`; in the Part workflow one `Part::Cut` of the revolved shapes.

## Spotfaces

`head: "spotface"` cuts a shallow counterbore that gives a washer or a hex head a flat, square seat on a cast,
forged or sawn surface. For metric sizes M3 to M24 its diameter is the ISO 7089 washer's outside diameter plus
1 mm (M8: 17 mm) and its depth 0.5 mm; give `head_diameter` (required for inch sizes) and `head_depth` to
change them. The callout writes it the ASME way, `Ø9 THRU ⌴SF Ø17 ↧0.5`, and `fasten` seats the screw with a
washer on the spotface's floor.

## Hole patterns

On a flat face, `pattern` instead of `positions` lays the holes out:

```json
{"pattern": {"type": "bolt_circle", "center": [50, 50, 15], "diameter": 70, "count": 6, "start_angle": 0}}
{"pattern": {"type": "grid", "origin": [10, 10, 20], "count": [3, 2], "spacing": [20, 20]}}
```

- **bolt_circle**: `center` (on the face, document coordinates in mm), `radius` or `diameter`, `count`, and
  optionally `start_angle` (degrees, default 0) and `angle` (the spacing in degrees, for a partial circle;
  default 360/count).
- **grid**: `origin` (the first hole), `count` `[holes along, rows]`, `spacing` `[along, across]` or one
  number, and optionally `angle` to turn the rows.

Angles start from the face's reference direction, as for radial holes: +X on a face facing ±Z, +Y on a face
facing ±X, +Z on a face facing ±Y. They turn counterclockwise looking at the face, and the grid's rows go
that way too. Radii and spacings follow `units`.

## Toleranced holes

`tolerance` on a plain hole records an ISO 286 hole class, for example `H7` for a dowel pin or a bearing
seat. The result gives the limits (`upper_deviation`, `lower_deviation`, `max_diameter`, `min_diameter`) and
how such a hole is usually made (`drill` for IT9 and coarser; drill undersize and ream for IT7 and IT8; ream or
bore, then hone or grind, for IT6 and finer). The callout carries the class: `Ø6 H7 ↧12`. The hole is modelled
at its nominal diameter.

## Bolt preload, torque and engagement

`bolt_joint` works out, for a metric screw M3 to M24 (no model needed):

- the **assembly preload** and **tightening torque** (VDI 2230-1): the preload that uses 90 % (`utilization`)
  of the yield strength under the tension and the thread torque of tightening, and the torque that gives it
  with thread friction `friction` (default 0.12, oiled) and head friction `head_friction`. The head (`socket`
  or `hex`) sets the bearing face; the hole is the ISO 273 medium clearance hole. For M8 8.8 with a hex head
  that is 18.6 kN and 24.6 N·m, as in VDI 2230's table.
- with `torque`, the preload that torque gives instead;
- with `tapped_material` (or `tensile_strength_mpa`), the **thread engagement** a tapped hole needs so the
  bolt breaks before the internal thread strips, and with `engagement` how a given depth compares
  (`stripping_load_kn`, `strength_ratio`, `bolt_breaks_first`).

Property classes: 4.6, 5.6, 8.8, 10.9, 12.9 (ISO 898-1) and A2-70, A4-70, A4-80 (ISO 3506-1).

```json
{"tool": "bolt_joint", "args": {"size": "M8", "property_class": "10.9", "tapped_material": "aluminium 6061", "engagement": 12}}
```

The engagement is an estimate: the internal thread strips in shear at the bolt's major diameter over
0.875 π d m (the basic profile), with a shear strength of 0.6 × the tensile strength (0.7 for aluminium, 0.9
for grey cast iron) and a factor 0.75 for thread bending and the hole's dilation.

What the joint does under load (the bolts' share, the clamping force left, opening, slipping) is for
[`analyze_assembly_stress` with `bolts`](fem-assembly.md#tightened-bolts), which takes the same size, property class,
torque and friction.

## Size tables

### Metric

All values in mm. Counterbores are for ISO 4762 socket head cap screws and countersinks for ISO 10642
countersunk socket head screws. For sizes marked "–", give `head_diameter` (and `head_depth` for a
counterbore) yourself. Standard heads apply to clearance and plain holes. A head on a tapped hole needs
explicit dimensions.

| Size | Pitch | Tap drill | Clearance close / normal / loose | Counterbore Ø × depth (ISO 4762) | Countersink Ø (ISO 10642, 90°) |
|---|---|---|---|---|---|
| M1.6 | 0.35 | 1.25 | 1.7 / 1.8 / 2 | 3.5 × 1.9 | – |
| M2 | 0.4 | 1.6 | 2.2 / 2.4 / 2.6 | 4.4 × 2.3 | – |
| M2.5 | 0.45 | 2.05 | 2.7 / 2.9 / 3.1 | 5.5 × 2.8 | – |
| M3 | 0.5 | 2.5 | 3.2 / 3.4 / 3.6 | 6.5 × 3.3 | 7 |
| M3.5 | 0.6 | 2.9 | 3.7 / 3.9 / 4.2 | – | – |
| M4 | 0.7 | 3.3 | 4.3 / 4.5 / 4.8 | 8 × 4.4 | 9.2 |
| M5 | 0.8 | 4.2 | 5.3 / 5.5 / 5.8 | 10 × 5.4 | 11.4 |
| M6 | 1 | 5 | 6.4 / 6.6 / 7 | 11 × 6.4 | 13.7 |
| M8 | 1.25 | 6.8 | 8.4 / 9 / 10 | 15 × 8.6 | 18.2 |
| M10 | 1.5 | 8.5 | 10.5 / 11 / 12 | 18 × 10.6 | 22.6 |
| M12 | 1.75 | 10.2 | 13 / 13.5 / 14.5 | 20 × 12.6 | 27.1 |
| M14 | 2 | 12 | 15 / 15.5 / 16.5 | 24 × 14.8 | 31 |
| M16 | 2 | 14 | 17 / 17.5 / 18.5 | 26 × 16.8 | 33.8 |
| M18 | 2.5 | 15.5 | 19 / 20 / 21 | 30 × 18.8 | – |
| M20 | 2.5 | 17.5 | 21 / 22 / 24 | 33 × 20.8 | 40.6 |
| M22 | 2.5 | 19.5 | 23 / 24 / 26 | 36 × 22.8 | – |
| M24 | 3 | 21 | 25 / 26 / 28 | 40 × 24.8 | – |

Sources (also documented in `openfillet/tools/standards.py`):

- Coarse pitch: ISO 261 / ISO 262.
- Tap drill: ISO 2306 (6H), about nominal diameter minus pitch, rounded to a stock drill size.
- Clearance: ISO 273 fine / medium / coarse series.
- Counterbore diameter: DIN 974-1. Depth: the head height (ISO 4762, M18 and M22 per DIN 912) plus
  0.3 to 0.8 mm, so the head sits just below the surface.
- Countersink diameter: the ISO 10642 theoretical maximum head diameter plus 0.2 mm, rounded up to
  0.1 mm.

### Metric fine

All values in mm, ISO 261 / ISO 262 fine pitches. Tap drills per ISO 2306; the minor diameter range is the 6H
tolerance (D1 basic, plus TD1 from ISO 965-1), so the tapped hole's bore must fall between them.

| Thread | Pitch | Tap drill | Minor Ø min / max (6H) |
|---|---|---|---|
| M3x0.35 | 0.35 | 2.65 | 2.621 / 2.721 |
| M4x0.5 | 0.5 | 3.5 | 3.459 / 3.599 |
| M5x0.5 | 0.5 | 4.5 | 4.459 / 4.599 |
| M6x0.75 | 0.75 | 5.2 | 5.188 / 5.378 |
| M8x0.75 | 0.75 | 7.2 | 7.188 / 7.378 |
| M8x1 | 1 | 7 | 6.917 / 7.153 |
| M10x0.75 | 0.75 | 9.2 | 9.188 / 9.378 |
| M10x1 | 1 | 9 | 8.917 / 9.153 |
| M10x1.25 | 1.25 | 8.8 | 8.647 / 8.912 |
| M12x1 | 1 | 11 | 10.917 / 11.153 |
| M12x1.25 | 1.25 | 10.8 | 10.647 / 10.912 |
| M12x1.5 | 1.5 | 10.5 | 10.376 / 10.676 |
| M14x1 | 1 | 13 | 12.917 / 13.153 |
| M14x1.25 | 1.25 | 12.8 | 12.647 / 12.912 |
| M14x1.5 | 1.5 | 12.5 | 12.376 / 12.676 |
| M16x1 | 1 | 15 | 14.917 / 15.153 |
| M16x1.5 | 1.5 | 14.5 | 14.376 / 14.676 |
| M18x1 | 1 | 17 | 16.917 / 17.153 |
| M18x1.5 | 1.5 | 16.5 | 16.376 / 16.676 |
| M18x2 | 2 | 16 | 15.835 / 16.210 |
| M20x1 | 1 | 19 | 18.917 / 19.153 |
| M20x1.5 | 1.5 | 18.5 | 18.376 / 18.676 |
| M20x2 | 2 | 18 | 17.835 / 18.210 |
| M22x1 | 1 | 21 | 20.917 / 21.153 |
| M22x1.5 | 1.5 | 20.5 | 20.376 / 20.676 |
| M22x2 | 2 | 20 | 19.835 / 20.210 |
| M24x1 | 1 | 23 | 22.917 / 23.153 |
| M24x1.5 | 1.5 | 22.5 | 22.376 / 22.676 |
| M24x2 | 2 | 22 | 21.835 / 22.210 |

### Inch

All values in inches, with the stock drill. The tool works with them in millimetres (× 25.4).

| Thread | Series | TPI | Tap drill |
|---|---|---|---|
| #0-80 | UNF | 80 | 3/64 (.0469) |
| #1-64 | UNC | 64 | #53 (.0595) |
| #1-72 | UNF | 72 | #53 (.0595) |
| #2-56 | UNC | 56 | #50 (.0700) |
| #2-64 | UNF | 64 | #50 (.0700) |
| #3-48 | UNC | 48 | #47 (.0785) |
| #3-56 | UNF | 56 | #45 (.0820) |
| #4-40 | UNC | 40 | #43 (.0890) |
| #4-48 | UNF | 48 | #42 (.0935) |
| #5-40 | UNC | 40 | #38 (.1015) |
| #5-44 | UNF | 44 | #37 (.1040) |
| #6-32 | UNC | 32 | #36 (.1065) |
| #6-40 | UNF | 40 | #33 (.1130) |
| #8-32 | UNC | 32 | #29 (.1360) |
| #8-36 | UNF | 36 | #29 (.1360) |
| #10-24 | UNC | 24 | #25 (.1495) |
| #10-32 | UNF | 32 | #21 (.1590) |
| #12-24 | UNC | 24 | #16 (.1770) |
| #12-28 | UNF | 28 | #14 (.1820) |
| #12-32 | UNEF | 32 | #13 (.1850) |
| 1/4-20 | UNC | 20 | #7 (.2010) |
| 1/4-28 | UNF | 28 | #3 (.2130) |
| 1/4-32 | UNEF | 32 | 7/32 (.2188) |
| 5/16-18 | UNC | 18 | F (.2570) |
| 5/16-24 | UNF | 24 | I (.2720) |
| 5/16-32 | UNEF | 32 | 9/32 (.2812) |
| 3/8-16 | UNC | 16 | 5/16 (.3125) |
| 3/8-24 | UNF | 24 | Q (.3320) |
| 3/8-32 | UNEF | 32 | 11/32 (.3438) |
| 7/16-14 | UNC | 14 | U (.3680) |
| 7/16-20 | UNF | 20 | 25/64 (.3906) |
| 7/16-28 | UNEF | 28 | 13/32 (.4062) |
| 1/2-13 | UNC | 13 | 27/64 (.4219) |
| 1/2-20 | UNF | 20 | 29/64 (.4531) |
| 1/2-28 | UNEF | 28 | 15/32 (.4688) |
| 9/16-12 | UNC | 12 | 31/64 (.4844) |
| 9/16-18 | UNF | 18 | 33/64 (.5156) |
| 9/16-24 | UNEF | 24 | 33/64 (.5156) |
| 5/8-11 | UNC | 11 | 17/32 (.5312) |
| 5/8-18 | UNF | 18 | 37/64 (.5781) |
| 5/8-24 | UNEF | 24 | 37/64 (.5781) |
| 3/4-10 | UNC | 10 | 21/32 (.6562) |
| 3/4-16 | UNF | 16 | 11/16 (.6875) |
| 3/4-20 | UNEF | 20 | 45/64 (.7031) |
| 7/8-9 | UNC | 9 | 49/64 (.7656) |
| 7/8-14 | UNF | 14 | 13/16 (.8125) |
| 7/8-20 | UNEF | 20 | 53/64 (.8281) |
| 1-8 | UNC | 8 | 7/8 (.8750) |
| 1-12 | UNF | 12 | 59/64 (.9219) |
| 1-20 | UNEF | 20 | 61/64 (.9531) |
| 1 1/8-7 | UNC | 7 | 63/64 (.9844) |
| 1 1/8-12 | UNF | 12 | 1-3/64 (1.0469) |
| 1 1/8-18 | UNEF | 18 | 1-5/64 (1.0781) |
| 1 1/8-8 | UN | 8 | 1 (1.0000) |
| 1 1/4-7 | UNC | 7 | 1-7/64 (1.1094) |
| 1 1/4-12 | UNF | 12 | 1-11/64 (1.1719) |
| 1 1/4-18 | UNEF | 18 | 1-3/16 (1.1875) |
| 1 1/4-8 | UN | 8 | 1-1/8 (1.1250) |
| 1 3/8-6 | UNC | 6 | 1-7/32 (1.2188) |
| 1 3/8-12 | UNF | 12 | 1-19/64 (1.2969) |
| 1 3/8-18 | UNEF | 18 | 1-5/16 (1.3125) |
| 1 3/8-8 | UN | 8 | 1-1/4 (1.2500) |
| 1 1/2-6 | UNC | 6 | 1-11/32 (1.3438) |
| 1 1/2-12 | UNF | 12 | 1-27/64 (1.4219) |
| 1 1/2-18 | UNEF | 18 | 1-7/16 (1.4375) |
| 1 1/2-8 | UN | 8 | 1-3/8 (1.3750) |
| 1 5/8-18 | UNEF | 18 | 1-9/16 (1.5625) |
| 1 5/8-8 | UN | 8 | 1-1/2 (1.5000) |
| 1 3/4-5 | UNC | 5 | 1-9/16 (1.5625) |
| 1 3/4-8 | UN | 8 | 1-5/8 (1.6250) |
| 1 7/8-8 | UN | 8 | 1-3/4 (1.7500) |
| 2-4.5 | UNC | 4.5 | 1-25/32 (1.7812) |
| 2-8 | UN | 8 | 1-7/8 (1.8750) |

| Size | Clearance close / normal / loose | Counterbore Ø × depth (ASME B18.3) | Countersink Ø (ASME B18.3, 82°) |
|---|---|---|---|
| #0 | #51 (.067) / #48 (.076) / 3/32 (.094) | .125 × .070 | .148 |
| #1 | #46 (.081) / #43 (.089) / #37 (.104) | .156 × .083 | .178 |
| #2 | 3/32 (.094) / #38 (.102) / #32 (.116) | .188 × .096 | .207 |
| #3 | #36 (.106) / #32 (.116) / #30 (.128) | .219 × .109 | .236 |
| #4 | #31 (.120) / #30 (.128) / #27 (.144) | .219 × .122 | .265 |
| #5 | 9/64 (.141) / 5/32 (.156) / 11/64 (.172) | .250 × .135 | .291 |
| #6 | #23 (.154) / #18 (.170) / #13 (.185) | .281 × .148 | .317 |
| #8 | #15 (.180) / #9 (.196) / #3 (.213) | .312 × .174 | .369 |
| #10 | #5 (.206) / #2 (.221) / B (.238) | .375 × .200 | .421 |
| #12 | – | – | – |
| 1/4 | 17/64 (.266) / 9/32 (.281) / 19/64 (.297) | .438 × .266 | .541 |
| 5/16 | 21/64 (.328) / 11/32 (.344) / 23/64 (.359) | .531 × .328 | .666 |
| 3/8 | 25/64 (.391) / 13/32 (.406) / 27/64 (.422) | .625 × .391 | .791 |
| 7/16 | 29/64 (.453) / 15/32 (.469) / 31/64 (.484) | .719 × .454 | .854 |
| 1/2 | 17/32 (.531) / 9/16 (.562) / 39/64 (.609) | .812 × .516 | .948 |
| 9/16 | – | – | – |
| 5/8 | 21/32 (.656) / 11/16 (.688) / 47/64 (.734) | 1.000 × .656 | 1.198 |
| 3/4 | 25/32 (.781) / 13/16 (.812) / 29/32 (.906) | 1.188 × .781 | 1.448 |
| 7/8 | 29/32 (.906) / 15/16 (.938) / 1-1/32 (1.031) | 1.375 × .906 | 1.698 |
| 1 | 1-1/32 (1.031) / 1-3/32 (1.094) / 1-5/32 (1.156) | 1.625 × 1.031 | 1.948 |
| 1 1/8 | – | – | – |
| 1 1/4 | – | – | – |
| 1 3/8 | – | – | – |
| 1 1/2 | – | – | – |
| 1 5/8 | – | – | – |
| 1 3/4 | – | – | – |
| 1 7/8 | – | – | – |
| 2 | – | – | – |

Sources (also documented in `openfillet/tools/standards.py`):

- Threads: ASME B1.1, Unified Inch Screw Threads (UNC #1 to 2 in, UNF #0 to 1 1/2 in, UNEF #12 to
  1 5/8 in, and the 8-UN series from 1 1/8 to 2 in; 1-8 UN is the same thread as 1-8 UNC). Internal
  threads are class 2B, external threads 2A.
- Tap drills: the stock drills for about 75 % thread engagement, as tabulated in Machinery's Handbook
  ("Tap drill sizes for Unified threads"); about major diameter minus 1/TPI.
- Clearance: ASME B18.2.8-1999 (R2017), Table 1, close / normal / loose fit (the drill sizes it names).
  It stops at 1 in, as do the socket head tables: above 1 in, give `diameter` (plain hole) and the head
  dimensions yourself.
- Counterbore: for ASME B18.3 hexagon socket head cap screws. Diameter from the drill and counterbore
  table for socket head cap screws in Machinery's Handbook; depth is the maximum head height H plus
  .010 in (up to #10), 1/64 in (1/4 to 1/2) or 1/32 in (5/8 and up), so the head sits just below
  the surface.
- Countersink: for ASME B18.3 flat countersunk head socket cap screws, 82°. Diameter is the
  theoretical sharp head diameter D max plus .010 in.

These are the published values as reproduced in common references; check them against the current
standards before you release a drawing.

### Pipe: BSP (G, Rp, Rc, R)

Diameters in mm at the gauge plane (ISO 228-1 / ISO 7-1, both have the same thread form and diameters). G and Rp
holes are drilled at the G / Rp tap drill, inside the ISO 228-1 minor diameter tolerance; Rc ports get the
tapered bore. ISO 7-1 has no 5/8, 7/8, 1 1/8 and 1 3/4 sizes, so those are G only.

| Size | TPI | Major Ø | Minor Ø | G / Rp tap drill | Rc tap drill | Gauge / useful length (ISO 7-1) |
|---|---|---|---|---|---|---|
| 1/16 | 28 | 7.723 | 6.561 | 6.8 | 6.4 | 4 / 6.5 |
| 1/8 | 28 | 9.728 | 8.566 | 8.8 | 8.4 | 4 / 6.5 |
| 1/4 | 19 | 13.157 | 11.445 | 11.8 | 11.2 | 6 / 9.7 |
| 3/8 | 19 | 16.662 | 14.95 | 15.25 | 14.75 | 6.4 / 10.1 |
| 1/2 | 14 | 20.955 | 18.631 | 19 | 18.25 | 8.2 / 13.2 |
| 5/8 | 14 | 22.911 | 20.587 | 21 | – | – |
| 3/4 | 14 | 26.441 | 24.117 | 24.5 | 23.75 | 9.5 / 14.5 |
| 7/8 | 14 | 30.201 | 27.877 | 28.25 | – | – |
| 1 | 11 | 33.249 | 30.291 | 30.75 | 30 | 10.4 / 16.8 |
| 1 1/8 | 11 | 37.897 | 34.939 | 35.25 | – | – |
| 1 1/4 | 11 | 41.91 | 38.952 | 39.25 | 38.5 | 12.7 / 19.1 |
| 1 1/2 | 11 | 47.803 | 44.845 | 45.25 | 44.5 | 12.7 / 19.1 |
| 1 3/4 | 11 | 53.746 | 50.788 | 51 | – | – |
| 2 | 11 | 59.614 | 56.656 | 57 | 56 | 15.9 / 23.4 |

### Pipe: NPT

In inches (ASME B1.20.1). The port is a 1:16 taper bore from the face, starting at the thread's minor diameter at
the hand-tight plane (E1 minus the thread height 0.8/n); the tap drill is the stock drill for tapping without a
reamer.

| Thread | Pipe OD | E1 (pitch Ø at hand-tight plane) | L1 (hand-tight) | L2 (effective thread) | Tap drill |
|---|---|---|---|---|---|
| 1/16-27 NPT | .3125 | .2812 | .16 | .2611 | D (.2460) |
| 1/8-27 NPT | .405 | .3736 | .1615 | .2639 | R (.3390) |
| 1/4-18 NPT | .54 | .4916 | .2278 | .4018 | 7/16 (.4375) |
| 3/8-18 NPT | .675 | .6270 | .24 | .4078 | 37/64 (.5781) |
| 1/2-14 NPT | .84 | .7784 | .32 | .5337 | 23/32 (.7188) |
| 3/4-14 NPT | 1.05 | .9889 | .339 | .5457 | 59/64 (.9219) |
| 1-11.5 NPT | 1.315 | 1.2386 | .4 | .6828 | 1-5/32 (1.1562) |
| 1 1/4-11.5 NPT | 1.66 | 1.5834 | .42 | .7068 | 1-1/2 (1.5000) |
| 1 1/2-11.5 NPT | 1.9 | 1.8223 | .42 | .7235 | 1-47/64 (1.7344) |
| 2-11.5 NPT | 2.375 | 2.2963 | .436 | .7565 | 2-7/32 (2.2188) |

Sources (also documented in `openfillet/tools/standards.py`):

- Fine pitches: ISO 261 / ISO 262; tap drills ISO 2306; minor diameter tolerance ISO 965-1 (TD1, grade 6).
- BSP: ISO 228-1 (G, parallel; tap drills inside its minor diameter tolerance) and ISO 7-1 (R, Rp, Rc;
  gauge and useful thread lengths); Whitworth 55° form.
- NPT: ASME B1.20.1 (E0, L1, L2, taper 1:16); tap drills from Machinery's Handbook.

These are the published values as reproduced in common references; check them against the current
standards before you release a drawing.

## Limits

- Lead screw threads are ISO 2904 trapezoidal and ASME B1.5 general purpose ACME only: no centralizing or
  Stub ACME, no buttress (DIN 513) threads. Their nuts get no clearance hole or head, and FreeCAD's own
  `PartDesign::Hole` has no lead screw threads, so in a Body the nut is a plain bored hole (with the thread
  modeled by a helix, or recorded).
- Thread undercuts are DIN 76-1 form A on external threads, modelled without the groove's corner radius (the
  radius is in the result). Internal undercuts (forms C and D) and threads that fade out (thread runout) are
  not modelled.
- Hole patterns are bolt circles and rectangular grids on flat faces; holes are not skipped where the pattern
  runs off the face (they are refused like any position off the face).
- A spotface is a 0.5 mm counterbore at the washer's diameter, not DIN 974's tables; feature recognition and
  drawings of an existing part read it as a counterbore.
- Hole tolerances are recorded and shown in the hole's callout; drawing views' automatic hole callouts don't
  show the class yet (put it on a dimension with `set_tolerance`).
- `bolt_joint` is for metric screws with a fully threaded shank at room temperature: no inch grades, no
  reduced shanks, temperature, settling, or the clamped parts' stiffness and surface pressure (a full VDI 2230
  joint calculation). The thread engagement covers stripping of the tapped part's thread, not the bolt's.

- Holes go into flat faces and, radially, into the outside of cylinders. Holes on other curved faces (cones,
  spheres, freeform), into the inside of a bore, or at an angle to the face normal need `pocket` or `run_python`.
- Radial holes point at the axis; off-axis (tangential) holes and holes along the axis of a shaft from its side
  are not offered. Use the end face for axial holes.
- Pipe threads have no clearance holes or standard heads. Taper ports need a depth (no `through_all`), and taper
  threads (R, Rc, NPT) are never modeled, only the tapered bore and the recorded thread.
- Modeled threads are parallel, basic-profile threads (no tolerance zone, no runout: the thread ends
  abruptly). They take seconds each; dozens of long, fine modeled threads make a slow model, and a multi-start
  thread costs one sweep per start.
- Multi-start threads are metric, Unified, trapezoidal and ACME only, up to 4 starts. Buttress and NPTF/NPS
  threads are not in the tables.
- The `thread` tool needs a full cylindrical face (not a split or partial one).
- External threads are drawn and called out from the thread tool's record, in views that see the shaft from the
  side or look at its threaded end; the record's points don't follow the part if it is moved afterwards.
  Internal threads in section views are not hatched the ISO 6410 way.
- 8-UN threads and the larger inch sizes have no clearance or head tables (ASME B18.2.8 and B18.3 stop at 1 in).

FreeCAD 1.0 and the latest release are tested in CI, and 0.21 is supported on a best-effort basis.
