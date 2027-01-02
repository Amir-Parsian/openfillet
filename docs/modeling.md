# More modelling: tapers, faces to extrude up to, unequal chamfers, variable fillets, grids, draft, split, offset and springs

These options and tools round out the basic modelling tools (`extrude`, `pocket`, `fillet`, `chamfer`,
`pattern`). They work in both FreeCAD workflows: inside a PartDesign Body they make PartDesign features, and
on Part solids Part features.

## Extrusions: taper, two sides, up to a face

| `extrude` parameter | Meaning |
|---|---|
| `taper` | Taper (draft) angle of the sides in degrees: positive narrows the solid away from the sketch, negative widens it (-60 to 60) |
| `length2` | Also extrude this far to the other side of the sketch (not with `symmetric`) |
| `up_to_face` | Instead of `length`: extrude up to a planar face, `Face6` (of the Body's tip) or `Plate.Face6`; the face sets the side, so not with `symmetric`, `reversed` or `direction` |

A 10 mm square extruded 5 mm with `taper: 10` ends in a square 10 - 2 · 5 · tan 10° = 8.24 mm wide. With
`length2`, or `symmetric`, the taper applies to both sides. In a Body, a bare `Face6` is a face of the Body's tip, and the Pad
is a FreeCAD "up to face" Pad that follows the face when the model changes. Outside a Body the face must be
parallel to the sketch: the extrusion gets the distance to it (reversed if the face is behind the sketch),
noted in the result.

`pocket` takes `up_to_face` too, for a cut down to a floor or through to a face; outside a Body a bare face
name is a face of the `target`.

```json
{"tool": "extrude", "args": {"profile": "Sketch001", "up_to_face": "Pad.Face5"}}
```

## Chamfers and fillets: unequal chamfers and picking edges

`chamfer` takes `size2` (the distance on the other face) or `angle` (the chamfer's angle to the first face;
45° is an equal chamfer, 60° makes `size2` = size · tan 60°). Which face is "first" depends on the edge's
orientation; swap `size` and `size2` to turn an unequal chamfer the other way.

`fillet` and `chamfer` take `faces` as well as (or instead of) `edges`: every edge of these faces, for example
`["Face6"]` for the whole rim of the top face, curved edges included. For edges along an axis (the vertical
edges of a box), `get_topology` with `kind: "edges"` and `aligned: "z"` lists them. The result's `edges` gives
how many edges were used.

## Variable-radius fillets

`variable_fillet` rounds an edge with a radius that changes along it:

```json
{"tool": "variable_fillet", "args": {"object": "Box", "edges": ["Edge10"], "radii": [2, 6, 3], "positions": [0.3]}}
```

`radii` are the radii from the start of the edge to its end; those between are evenly spaced, or at
`positions` (fractions of the length). The start is the end with the lowest x, then y, then z, or the one
nearest `start_point`; the result gives both ends. Between the given points the radius changes smoothly.

- **Several edges.** Edges that run on smoothly into each other (a straight edge and an arc) are one path, and
  the radii run over its whole length; FreeCAD rounds such edges together, so all of them must be listed. Other
  edges each get all the radii. A closed edge, such as a cylinder's rim, needs the same first and last radius,
  for example `[1, 4, 1]`.
- **The result is measured.** Planes across the edge cut the finished fillet, and the radius found at each given
  point is in `measured_radii` (`null` where a corner with another rounded edge takes that end up).
  This matters because FreeCAD accepts a radius larger than the face beside the edge and lets the opposite
  face cut the fillet off.
- **Radii that don't fit** are refused with the edge and the largest radius that works there, found by trying with
  FreeCAD (for up to 20 seconds), and nothing changes.
- **Changing it later.** Pass the fillet as `object` with new `radii` and no `edges`. In FreeCAD, double-click it.

**What it makes.** In both FreeCAD 1.0 and 26.3 `PartDesign::Fillet` has a single radius, and only `Part::Fillet`
has a start and an end radius, so the result is always a `Part::Fillet`. It follows changes to the solid.
For radii between, the edge is first divided at these points with ordinary Part objects (the two halves of the
solid, fused again), and a `Part::Refine` removes the seams.

**In a Body** this means: the Body stays as it is and is hidden, and the fillet is a new object after it that
follows the Body. Use that object for drawings, exports and analyses. Features you add to the Body go
under the fillet, not on top of it; to go on with PartDesign features, select the fillet in FreeCAD
and create a Body (Part Design workbench), which takes it as its base feature. A variable fillet can't go in the middle of a Body's history.

## Patterns: grids and mirroring across a face

`pattern` with `kind: "linear"` makes a grid when given `count2`, `spacing2` and `direction2` (a second axis):

```json
{"tool": "pattern", "args": {"object": "Boss", "kind": "linear", "count": 3, "spacing": 20, "direction": "x",
                             "count2": 2, "spacing2": 10, "direction2": "y"}}
```

In a Body that is a `PartDesign::MultiTransform` of two linear patterns; otherwise a Draft array with two
directions. `kind: "mirror"` takes `mirror_face` instead of `plane`: a planar face of the object (of the
feature, in a Body) to mirror across.

## Draft

`draft` tilts faces by an angle so a moulded or cast part releases from its mould:

```json
{"tool": "draft", "args": {"object": "Body", "faces": ["Face1", "Face2", "Face3", "Face4"], "angle": 2,
                           "neutral_face": "Face5"}}
```

The faces turn about their line on the neutral face (the parting plane or the base, which keeps its size)
and lean inward away from it; `reversed` leans them outward. It is a `PartDesign::Draft`. A Part solid is
wrapped in a new Body first, with the solid as the Body's base feature, since FreeCAD's Part workbench has no
draft feature; the result says so. The result gives the volume change, or a warning if FreeCAD could not
draft those faces. `check_manufacturability` with `process: "injection_molding"` lists the faces that still
need draft.

## Split

`split` cuts a solid in two with a plane, for printing in halves or looking inside: a principal `plane`
(`XY`, `XZ`, `YZ`) through `point`, or a planar `face` of the object, moved by `offset` along its normal.
`keep` is `both` (default), `above` (the normal's side) or `below`. Each half is a `Part::Common` of the solid
with a large box on its side of the plane, so it follows changes to the solid; the original is hidden. The
result gives each half's volume. A plane that misses the solid is refused.

## Offset a solid

`offset_solid` grows (positive `distance`) or shrinks (negative) a whole solid on every face: a clearance
envelope, a mould cavity, a shrink allowance. `join: "arc"` (default) rounds the grown convex edges and
corners; `join: "intersection"` keeps them sharp (a 10 mm cube grown by 1 mm becomes a 12 mm cube). It is a
`Part::Offset`; the original is hidden. The result gives the volume before and after and the new size.

## Compression springs

`spring` designs a helical compression spring and models it:

```json
{"tool": "spring", "args": {"wire_diameter": 1, "outer_diameter": 10, "free_length": 30, "active_coils": 8,
                            "material": "music_wire", "load": 15}}
```

Give the wire diameter d, one of `outer_diameter`, `mean_diameter` D or `inner_diameter`, the free length L0
and the active coils n. `ends` is `closed_ground` (default: closed and ground flat, square), `closed` or
`open`. `model: false` only calculates. The spring stands on `position` along +Z (or rotated), right-handed
unless `left_hand`.

The result (Shigley's *Mechanical Engineering Design*, chapter 10; the formulas of EN 13906-1):

| Key | How |
|---|---|
| `rate_n_per_mm` | k = G d⁴ / (8 D³ n) |
| `pitch`, `total_coils`, `solid_length` | closed and ground: L0 = n p + 2d, n + 2 coils, solid at (n + 2) d; closed: L0 = n p + 3d, solid at (n + 3) d; open: L0 = n p + d, solid at (n + 1) d |
| `travel_to_solid`, `force_at_solid_n`, `stress_at_solid_mpa` | the shear stress τ = K_B 8 F D / (π d³), with Bergsträsser's factor K_B = (4C + 2) / (4C - 3) for the index C = D / d |
| `tensile_strength_mpa`, `allowable_shear_stress_mpa` | Sut = A / dᵐ for the wire (Shigley table 10-4); allowable 45 % of Sut for music and hard-drawn wire, 50 % for oil-tempered and chrome-silicon, 35 % for stainless (table 10-6) |
| `slenderness`, `buckling_stable` | L0 / D below 5.26 is stable for ends on parallel plates |
| `natural_frequency_hz` | f = ½ √(k / m) of the active coils, both ends held |
| `working` | with `load` or `deflection`: the force, deflection, length, stress and safety factor there |

Materials: `music_wire` (ASTM A228, EN 10270-1 DH), `hard_drawn` (A227, EN 10270-1 SH), `oil_tempered`
(A229, EN 10270-2), `chrome_silicon` (A401), `stainless_302` (A313, EN 10270-3). Warnings flag a spring index
outside 4 to 12, fewer than 3 active coils, a stress at solid above the allowable (the spring takes a set),
a working deflection above 85 % of the travel, and a slender spring that can buckle.

The model is a circle swept along the centre line, with one closed turn at each end; ground ends are cut flat
at 0 and L0. The design is recorded on the object (`CopilotSpring`).

## Extension and torsion springs

`extension_spring` designs and models a close-wound extension spring with a hook at each end, and
`torsion_spring` one with two straight legs. Both are in the tool group `engineering`, use the wire data of
`spring` and take `wire_diameter`, one of `outer_diameter`, `mean_diameter` or `inner_diameter`, and
`body_turns`; `model: false` only calculates.

```json
{"tool": "extension_spring", "args": {"wire_diameter": 1, "outer_diameter": 9, "body_turns": 20, "load": 30}}
{"tool": "torsion_spring", "args": {"wire_diameter": 1, "inner_diameter": 7, "body_turns": 5.25, "leg1": 20,
                                    "angle": 90, "pin_diameter": 6}}
```

| Extension spring (Shigley, section 10-11) | How |
|---|---|
| `rate_n_per_mm` | k = G d⁴ / (8 D³ Na), with Na = body turns + G/E for the hooks |
| `free_length` | inside the hooks: (2C - 1 + body turns) d |
| `initial_tension_n` | given, or the middle of the range coilers reach at this index (`initial_tension_range_n`); nothing moves below it |
| `stress_mpa` | `coils` as in a compression spring; `hook_bending` where the loop is furthest from the axis; `hook_torsion` where the wire bends up from the coil |
| allowable | 45 to 50 % of Sut in the coils, 75 % and 40 % in the hooks; stainless 35, 55 and 30 % |
| `max_load_n`, `working` | the load where the weakest of the three reaches its allowable stress; with `load` or `deflection` the stresses, the safety factor and the `weakest` place |

| Torsion spring (Shigley, section 10-12) | How |
|---|---|
| `rate_nmm_per_deg`, `rate_nmm_per_turn` | d⁴ E / (10.8 D Na) per turn, with Na = body turns + (leg1 + leg2) / (3 π D) |
| `stress_mpa` | bending on the inside of the coil: Ki 32 M / (π d³), allowable its yield strength (78 % of Sut for music and hard-drawn wire, 87 % for oil-tempered and chrome-silicon, 61 % for stainless) |
| `max_moment_nmm`, `max_angle_deg` | where the stress reaches the allowable |
| `working` | with `moment` or `angle`: the stress, the safety factor, and the coils' inner diameter and length, since they tighten and the body grows |
| `pin` | with `pin_diameter`: the clearance left then; a warning when the coils would grip the pin |

Warnings flag a stress above the allowable, a spring index outside 4 to 12, an initial tension that is hard to
wind in, and a load below it. The models are the relaxed spring, centred on `position` with its axis along Z.

## Limits

- `variable_fillet`: points between stay where they are in space when the part changes, while the start and the
  end follow the edge. When a later change leaves too little room, FreeCAD may cut the fillet off without an
  error: check it after large changes. Where rounded edges meet in a corner, FreeCAD shapes the corner; give
  them the same radius there.
- Tapered extrusions and `length2` take a length, not `up_to_face`; so do `symmetric`, `reversed` and `direction`. Outside a Body, `up_to_face` needs a
  planar face parallel to the sketch and does not follow later changes to it (the length is fixed).
- Grid patterns run along the principal axes. In FreeCAD 1.0 pattern copies that don't touch the Body's solid
  are dropped (FreeCAD's rule); newer FreeCAD keeps them.
- `draft` drafts planar, cylindrical and conical faces that meet the neutral face; FreeCAD's draft fails on
  faces next to fillets it can't follow, and on freeform faces. A drafted Part solid becomes a Body.
- `split` cuts with one plane; `offset_solid` with a negative distance fails when it is more than about half
  the thinnest wall or the smallest concave radius.
- The springs are of round wire, with static stresses: no conical or barrel springs, no fatigue. Extension springs
  have one kind of hook, a loop across the axis that is open at its end; torsion springs have straight legs and are loaded
  so that they wind tighter. Their coils touch, as they are wound, so neighbouring turns of the model touch
  too. `spring` has a constant pitch between the end coils. The
  tensile strength formulas hold for the wire sizes of Shigley's table (the result warns outside them). The
  model's end coils are closed with a smooth transition, not the exact coiling of a spring maker, and its
  mass in `mass_properties` is the model's, slightly less than `mass_g` for ground ends.
