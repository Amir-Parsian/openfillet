# Holes

The `hole` tool drills screw holes into a flat face in one step: clearance holes, tapped holes and plain
holes, each optionally counterbored or countersunk. Sizes come from built-in tables, ISO for metric
screws and ASME for inch (Unified) screws, so the copilot doesn't have to know or guess them. FreeCAD records what each hole is for (for example "M3 clearance,
counterbored for ISO 4762"), so drawings, BOMs and later edits can use that information.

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

If you don't name a fit, clearance holes use the *normal* fit (ISO 273 or ASME B18.2.8). Tapped holes get a cosmetic
thread. Ask for a "modeled thread" if you need the real thread geometry; it is slower to compute and
only works in PartDesign.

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

## Tool parameters

| Parameter | Meaning |
|---|---|
| `object` | Body, PartDesign feature or Part solid to drill into |
| `face` | Flat face to drill into, for example `Face6` |
| `positions` | Hole centers `[[x, y, z], ...]` on the face (within 0.05 mm of its plane) |
| `size` | `M1.6` … `M24` (coarse threads), a fine metric thread as `M10x1.25`, inch `#0` … `1` in UNC, UNF and UNEF (`1/4-20 UNC`, `#10-32`, `1/2-13`, `3/8 UNF`), or `custom` with `diameter` |
| `kind` | `clearance` (default with a size), `tapped`, or `plain` (default without a size; uses `diameter`) |
| `fit` | Clearance fit per ISO 273 / ASME B18.2.8: `close`, `normal` (default), `loose` |
| `diameter` | Hole diameter for `plain` holes or `size=custom` |
| `depth` / `through_all` | Blind depth, or through the whole part |
| `thread_depth` | Tapped blind holes: thread depth when it is shorter than the drilled depth |
| `units` | `mm` (default) or `in`: the unit of `diameter`, `depth`, `thread_depth`, `head_diameter`, `head_depth`. Positions are always document coordinates in mm |
| `head` | `none` (default), `counterbore`, `countersink` |
| `head_diameter`, `head_depth`, `countersink_angle` | Override the standard head dimensions |
| `model_thread` | Model the real thread (PartDesign only, slow) instead of a cosmetic thread |
| `drill_point` | `flat` (default) or `angled` (118°), for blind holes |
| `label` | Label of the new feature |

The copilot gets a clear error if a position is not on the face or a combination doesn't make sense (for
example a counterbore deeper than the hole). Nothing in the document changes in that case. The result
lists the drill and head dimensions, the removed volume and the number of new hole faces, plus warnings
when a counterbore runs past the edge of the face or two holes overlap. It also gives the drawing
callout (`Ø3.4 THRU ⌴ Ø6.5 ↧3.3`, or for an inch hole `Ø.201 ↧.50, 1/4-20 UNC-2B ↧.375`), the stock
drill of inch holes (`#7`, `F`, `17/64`) and, for inch sizes or `units: "in"`, the dimensions in inches.

Any length argument of any tool may also be written with its unit, for example `"0.25 in"`, `"1/4 in"`,
`"1 1/2\""`, `"6 mm"` or `"2.5 cm"`; it is converted to millimetres. A bare fraction such as `"1/4"` is
refused, because in a millimetre field it is almost always meant as inches.

## Inch holes

Inch sizes are written as in the US: `1/4-20 UNC`, `#10-32 UNF`, `1/2-13`, `0.250-20`, `No. 10-32`,
`1/4"-20 UNC-2B`. Without the threads per inch or the series the coarse thread (UNC) is used, so `1/4`
is `1/4-20 UNC`; with the pitch the series follows from it (`1/4-28` is UNF, `1/4-32` UNEF). A bare
number such as `3` is refused as ambiguous (M3 or #3).

- **Tapped holes** are drilled with the stock tap drill (for about 75 % thread) and get a class 2B
  cosmetic thread; in a Body the `PartDesign::Hole` is set to FreeCAD's own UNC / UNF / UNEF thread
  of that size, so the thread, its class and depth are FreeCAD properties you can edit.
- **Clearance holes** use ASME B18.2.8 close / normal / loose. ASME B18.2.8 has no #12 or 9/16 size:
  use a plain hole with a diameter for those.
- **Counterbores** fit ASME B18.3 socket head cap screws, **countersinks** ASME B18.3 flat head socket
  cap screws, at 82°.
- **Drawings** print the callouts of inch holes in decimal inches the ASME Y14.5 way, without the
  leading zero: `4× Ø.281 THRU ⌴ Ø.438 ↧.266`, `Ø.201 ↧.50, 1/4-20 UNC-2B ↧.375` (drill and its depth,
  then the thread and its depth), `1/4-20 UNC-2B THRU`. The rest of the drawing (sizes, hole
  positions) stays in millimetres.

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

### Metric fine threads

Write the pitch after the size, as `M10x1.25` or `M10×1.25`; a plain `M10` stays coarse. Only the
first-choice fine pitches of ISO 261 are listed. The tap drill is ISO 2306, about nominal diameter
minus pitch, rounded to a stock drill. Clearance holes, counterbores and countersinks follow the
nominal diameter, so they are the ones in the table above.

| Size | Pitch | Tap drill |
|---|---|---|
| M8x1 | 1 | 7 |
| M10x1.25 | 1.25 | 8.8 |
| M12x1.5 | 1.5 | 10.5 |
| M12x1.25 | 1.25 | 10.8 |
| M14x1.5 | 1.5 | 12.5 |
| M16x1.5 | 1.5 | 14.5 |
| M18x2 | 2 | 16 |
| M18x1.5 | 1.5 | 16.5 |
| M20x2 | 2 | 18 |
| M20x1.5 | 1.5 | 18.5 |
| M22x1.5 | 1.5 | 20.5 |
| M24x2 | 2 | 22 |

Source: ISO 261 (fine pitches), ISO 2306 (tap drill).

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

Sources (also documented in `openfillet/tools/standards.py`):

- Threads: ASME B1.1, Unified Inch Screw Threads (UNC, UNF and UNEF series, #0 to 1 in). Internal
  threads are class 2B. The 8-UN series starts at 1 in, where 1-8 UN is the same thread as 1-8 UNC.
- Tap drills: the stock drills for about 75 % thread engagement, as tabulated in Machinery's Handbook
  ("Tap drill sizes for Unified threads"); about major diameter minus 1/TPI.
- Clearance: ASME B18.2.8-1999 (R2017), Table 1, close / normal / loose fit (the drill sizes it names).
- Counterbore: for ASME B18.3 hexagon socket head cap screws. Diameter from the drill and counterbore
  table for socket head cap screws in Machinery's Handbook; depth is the maximum head height H plus
  .010 in (up to #10), 1/64 in (1/4 to 1/2) or 1/32 in (5/8 and up), so the head sits just below
  the surface.
- Countersink: for ASME B18.3 flat countersunk head socket cap screws, 82°. Diameter is the
  theoretical sharp head diameter D max plus .010 in.

These are the published values as reproduced in common references; check them against the current
standards before you release a drawing.

## Not yet supported

- Fine metric threads, pipe threads (NPT, BSP), the 8-UN series above 1 in, and inch sizes over 1 in.
- Holes on curved faces (sketch a circle and use `pocket`, or use `run_python`).
- Modeled threads in the Part workflow. The thread is recorded in `CopilotHoles` and the hole is cut at
  the tap drill size.

FreeCAD 1.0 and the latest release are tested in CI, and 0.21 is supported on a best-effort basis.
