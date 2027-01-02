# More modelling: tapers, faces to extrude up to, unequal chamfers, grids, draft, split, offset and springs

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

## Limits

- Tapered extrusions and `length2` take a length, not `up_to_face`; so do `symmetric`, `reversed` and `direction`. Outside a Body, `up_to_face` needs a
  planar face parallel to the sketch and does not follow later changes to it (the length is fixed).
- Grid patterns run along the principal axes. In FreeCAD 1.0 pattern copies that don't touch the Body's solid
  are dropped (FreeCAD's rule); newer FreeCAD keeps them.
- `draft` drafts planar, cylindrical and conical faces that meet the neutral face; FreeCAD's draft fails on
  faces next to fillets it can't follow, and on freeform faces. A drafted Part solid becomes a Body.
- `split` cuts with one plane; `offset_solid` with a negative distance fails when it is more than about half
  the thinnest wall or the smallest concave radius.
- `spring` is for round-wire helical compression springs with a constant pitch between the end coils:
  no extension or torsion springs, conical or barrel springs, or fatigue (the stresses are static). The
  tensile strength formulas hold for the wire sizes of Shigley's table (the result warns outside them). The
  model's end coils are closed with a smooth transition, not the exact coiling of a spring maker, and its
  mass in `mass_properties` is the model's, slightly less than `mass_g` for ground ends.
