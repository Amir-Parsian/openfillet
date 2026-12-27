# Engineering calculations

Hand calculations for machine design, the kind done on a calculator next to the model: will a fit hold, how big
must a shaft be, which belt fits. They are in the `engineering` tool group, which the agent loads when you ask for
one. Only `key_check` touches the model (it can cut the keyway); the others only calculate.

Ask in plain words, for example:

- "What are the limits of a 20 H7/p6 fit, and what torque does it hold with a 40 mm steel hub 25 mm long?"
- "Stack up a 50 ±0.1 housing against two 24.9 +0/-0.05 spacers: is the gap always between 0.05 and 0.4?"
- "How many hours does a 6204 bearing (C 13.5 kN, C0 6.55 kN) last at 1.2 kN radial, 0.5 kN axial and 1500 rpm?"
- "Is a 20 mm steel shaft enough for 50 N·m of torque and 30 N·m of bending?"
- "Size a key for 60 N·m on this 25 mm shaft and cut the keyway."
- "How far does a 500 mm long 20x20x2 aluminium tube bend under 100 N at its free end?"
- "Which GT2 belt fits a 20 and a 60 tooth pulley about 150 mm apart?"

## Fits and press fits: `fit_calc`

Give the fit as hole/shaft classes (`H7/g6`, `H7/p6`, `F8/h7`) and the nominal size. The result has the limits
of the hole and the shaft from ISO 286 (sizes up to 500 mm), the largest and smallest clearance, or interference
for interference fits, the kind of fit (clearance, transition or interference) and, for the preferred fits, what
it is used for.

With `hub_outer_diameter` and `length` it also works out the press fit with Lamé's thick-walled cylinders:

- the contact pressure at the smallest and largest interference;
- the holding torque and axial force at the smallest interference (with `friction`, default 0.12);
- the force to press it together at the largest interference;
- the hub's hoop and von Mises stress, and a warning when the hub or shaft yields;
- the temperature to heat the hub to so that it slides on with a clearance of d/1000.

`shaft_bore` makes the shaft hollow; `hub_material` and `shaft_material` come from the material table (steel
S235 by default); `rz_um` takes off the interference that smoothing removes (0.8 times the sum of both
surfaces' Rz, as DIN 7190 does).

## Tolerance stack-up: `tolerance_stack`

List the chain of dimensions that make up a gap, each with its direction: `+` adds to the gap, `-` takes from
it. A tolerance is symmetric (`tolerance`), given by deviations (`upper`, `lower`) or an ISO 286 class (`class`:
`h7`). The result has:

- the nominal and mean gap;
- worst case: every dimension at its limit at once;
- RSS (root sum square): each tolerance taken as ±3 standard deviations of a normal distribution, centred;
- each dimension's share of the worst case and of the RSS variance, to see which one to tighten;
- with `required_min` and `required_max`, whether each method stays in spec and the expected percentage of
  assemblies out of it.

## Bearing life: `bearing_life`

The basic rating life of ISO 281 for deep-groove ball bearings and cylindrical roller bearings: L10 = (C/P)^p
million revolutions, p = 3 for balls and 10/3 for rollers, and in hours at the speed. Take the dynamic rating C
(and C0 with an axial load) from the bearing maker's catalogue.

For a ball bearing with an axial load, the equivalent load P uses the X and Y factors of ISO 281 from Fa/C0 and e.
A cylindrical roller bearing takes the radial load only. `load_factor` scales the loads for shocks (1.2 to 1.5
for moderate ones); `reliability` above 90 % applies a1 (0.25 at 99 %). With `required_hours` it says whether the
bearing lasts and what C would be needed.

## Shafts: `shaft_check`

For a round shaft, solid or hollow (`bore`), under torque, bending moment and axial force: the bending and shear
stress at the surface, the von Mises equivalent stress, the safety factor against yield (from the material, or
`yield_mpa`), the twist per metre (and over `length`), and the smallest solid diameter that meets
`required_safety` (default 2).

## Keys and keyways: `key_check`

Parallel keys to DIN 6885-1 for shafts over 6 up to 130 mm: the key's width and height and the groove depths t1
(shaft) and t2 (hub). For a torque it gives the surface pressure on the hub side of the key (on h − t1 over the
straight length: the length less the width for a form A key), the shear in the key, whether both are allowed
(hub pressure 100 MPa for steel, 70 for cast iron, 40 for aluminium, or `allowable_pressure`) and the shortest
key that would do. The default length is 1.5 times the diameter.

With `object` and `face` it cuts the keyway. On the outside of a shaft it cuts the key's groove, t1 deep, with
round ends (form A) or square ends (form B), centred along the face unless `offset` is given. On a hub's bore it
cuts a t2 deep groove along the whole bore (or `length`). `angle` turns the keyway around the axis as for radial
holes: 0 points along +X when the axis is Z. It works on Part solids (a `Part::Cut`) and PartDesign Bodies (a
`PartDesign::Boolean`), and the diameter is read from the face when it is not given.

## Beams: `beam_calc`

The largest bending moment, stress and deflection, and the safety factor against yield, of a straight beam:

| case | supports | load |
|---|---|---|
| `cantilever_point` | fixed at one end | point load at `position` (default the free end) |
| `cantilever_uniform` | fixed at one end | uniform, total `load` |
| `simple_point` | supported at both ends | point load at `position` (default the middle) |
| `simple_uniform` | supported at both ends | uniform, total `load` |
| `fixed_point` | fixed at both ends | point load in the middle |
| `fixed_uniform` | fixed at both ends | uniform, total `load` |

Sections: `rectangle` (width, height along the load), `round`, `tube` and `rect_tube` (with `wall`).

## Timing belts: `belt_drive`

For two pulleys on a GT2, GT3, HTD 3M/5M/8M, T2.5/T5/T10, MXL, XL or L belt: the pitch diameters (teeth ×
pitch / π), the ratio, the belt with a whole number of teeth closest to `center_distance` and the exact centre
distance for that belt (or the centre distance for `belt_teeth`), the wrap angle and teeth in mesh on the small
pulley, and with `rpm` the belt speed and the output speed. It warns when fewer than 6 teeth are in mesh or the
small pulley is smaller than the profile usually allows.

## Limits

- **Static strength only.** Shafts, keys and beams are checked against yield under steady loads. There is no
  fatigue (endurance limit, notch factors at shoulders, keyways and grooves), so a rotating shaft with bending
  needs a larger safety factor or a fatigue check.
- **Simple models.** Press fits are elastic Lamé cylinders of the same length (no hub edge effects, no
  centrifugal loosening at speed, no temperature difference in service). Beams are the six classic cases with
  one load, prismatic, small deflection; a shaft's deflection between bearings is not calculated.
- **Bearings.** Basic rating life only, for deep-groove ball and cylindrical roller bearings: no a_ISO
  (lubrication and contamination), no angular contact, tapered or thrust bearings, and no catalogue of load
  ratings: give C and C0.
- **Keys.** DIN 6885-1 parallel keys only; no Woodruff keys, splines or tapered keys. The allowable pressures
  are typical values for steady loads; shocks need less. Keyways are cut in straight cylindrical faces only.
- **Belts.** Timing belts on two pulleys: no idlers, no V-belts or chains, and no power rating (tooth load or
  belt width); check the belt maker's tables for that.
- **Tolerances.** One-dimensional chains; the RSS method assumes centred normal distributions at ±3σ.
