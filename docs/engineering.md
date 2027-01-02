# Engineering calculations

Hand calculations for machine design, the kind done on a calculator next to the model: will a fit hold, how big
must a shaft be, which belt fits. They are in the `engineering` tool group, which the agent loads when you ask for
one. Only `key_check` touches the model (it can cut the keyway); the others only calculate.

Ask in plain words, for example:

- "What are the limits of a 20 H7/p6 fit, and what torque does it hold with a 40 mm steel hub 25 mm long?"
- "Stack up a 50 ±0.1 housing against two 24.9 +0/-0.05 spacers: is the gap always between 0.05 and 0.4?"
- "How many hours does a 6204 bearing (C 13.5 kN, C0 6.55 kN) last at 1.2 kN radial, 0.5 kN axial and 1500 rpm?"
- "Is a 20 mm steel shaft enough for 50 N·m of torque and 30 N·m of bending?"
- "Does a 30 mm S355 shaft with a keyway survive 200 N·m of bending and 150 N·m of torque while it rotates?"
- "The bracket's stress analysis is for the full load. It is applied and removed a million times: does it last?"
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

## Fatigue: `fatigue_check`

A part that carries a load once can still break when the load repeats: a crack starts at the most stressed
place, usually a notch, and grows a little on every cycle. `fatigue_check` estimates whether a metal part
survives that, by the stress-life method of machine design textbooks (Shigley, Norton). It works out:

- **the endurance limit of the part**: the stress amplitude it carries for ever. It starts from a polished
  test specimen's limit, estimated from the tensile strength (half of it for steels, up to 700 MPa), and is
  lowered for the `surface` (`polished`, `ground`, `machined`, `hot_rolled`, `forged`), the size (from
  `diameter`) and the `reliability` (90 % by default; 50 % is the mean of the test data);
- **the notch**: the fatigue factor Kf from the stress concentration factor Kt and the material's notch
  sensitivity, which depends on the notch's radius;
- **the alternating and the mean stress** of the cycle, as von Mises stresses when bending, torsion and axial
  load act together;
- **the safety factor against fatigue** with the mean stress (`criterion`: `goodman` by default, `gerber`,
  `soderberg` or `asme_elliptic`), and the safety factor against yielding on the first cycle;
- **the life in cycles** at this load, from the S-N line, when it is not infinite;
- `ok`: the fatigue safety factor reaches `required_safety` (default 1.5) and nothing yields.

Describe the load in one of three ways.

**A round shaft.** Give `diameter` (and `bore`) with the steady loads `bending_nm`, `torque_nm` and `axial_n`.
A shaft that turns under a bending moment that stays where it is (a belt pull, a gear force, a weight) sees
that moment reverse on every turn, so with `rotating` (the default) the steady bending moment is the
alternating one. Loads that themselves vary have `bending_alt_nm`, `torque_alt_nm` and `axial_alt_n` for the
amplitude around the steady value. The result includes `min_solid_diameter`, the smallest solid shaft that
meets the safety factor with the same notch factors.

**Stresses.** For any other section give `stress_alt_mpa` and `stress_mean_mpa`, or the largest stress of the
cycle `stress_max_mpa` with `stress_ratio`, the smallest stress over the largest: 0 when the load is applied
and removed, -1 when it reverses fully, 0.5 when it varies between half and full. `shear_alt_mpa` and
`shear_mean_mpa` add shear. `load_type: "axial"` is for a stress that is uniform over the section (it lowers
the strength by 15 % and has no size effect).

**A stress analysis.** With `object`, the largest von Mises stress of the object's last
[`analyze_stress`](fem.md) result is the largest stress of the cycle; say with `stress_ratio` how the load of
that analysis repeats. The analysis already has the part's notches in its mesh, so no `kt` is needed, but
refine the mesh there: a coarse mesh underestimates the peak. When the peak is at a fixed face, the result
names the largest stress away from the supports, which is often the better number to check.
`analyze_stress` can also do this check itself, on every point of the part and with the sign of its
stress: see its [`fatigue` option](fem.md#fatigue). Both use the same material data. An analysis in
which the part yielded (`plasticity`) is refused: its stress is capped near the yield strength, and a
part that yields under its load is outside a stress-life check.

Notches on a shaft:

| `notch` | needs | Kt from |
|---|---|---|
| `shoulder` | `shoulder_diameter` (the larger one) and `notch_radius` (the fillet) | Peterson's charts, as curve fits, for bending, torsion and axial load |
| `keyway` | | an end-milled keyway: 2.14 in bending, 3.0 in torsion |
| `retaining_ring_groove` | `notch_radius` of the groove's corner, if known | 5.0 in bending and axial load, 3.0 in torsion |

For any other notch give `kt` (and `kts` for torsion) from a chart, with `notch_radius` for the notch
sensitivity; without a radius the full Kt counts.

Materials come from the [material library](materials.md). Where it has a measured fatigue strength for the
alloy (several aluminium alloys, Ti-6Al-4V, ductile irons, some copper alloys, AZ91D), that value is used
in place of the estimate from the tensile strength, and the result says where it is from. For a grade that
is not in the library, name the kind of metal (`steel`, `stainless steel`, `cast iron`, `aluminium`,
`titanium`, `brass`, `copper`) and give `tensile_strength_mpa` and `yield_mpa`. A measured endurance limit
goes in `endurance_limit_mpa`; nickel alloys, magnesium, zinc and plastics have no estimate here and need
one. Steels, cast irons and titanium have an endurance limit; aluminium and copper alloys do not: their
strength keeps falling with the number of cycles, so the check is for 5e8 cycles and every load has a
finite life. Grey cast iron is hardly notch-sensitive (q = 0.2); ductile iron, which has a yield strength,
takes the full notch factor.

For a part that only has to last a known number of cycles, give `cycles`: the safety factor is then against
the fatigue strength at that life. For loads of several sizes give `blocks`, each with a `factor` on the
loads and its `cycles`: Miner's rule adds up the damage of each block (cycles over life), and the part lasts
while the sum stays under 1.

```json
{
  "material": "Structural steel S355", "tensile_strength_mpa": 470.0, "yield_strength_mpa": 355.0, "rotating": true,
  "endurance_limit": {"specimen_mpa": 235.0, "from": "0.5 Rm, at most 700 MPa (steels)", "surface": "machined",
                      "reliability_percent": 90.0,
                      "factors": {"surface": 0.883, "size": 0.862, "reliability": 0.897}, "part_mpa": 160.4},
  "notch": {"kt": {"bending": 2.14, "torsion": 3.0}, "notch_sensitivity": 0.611, "notch_sensitivity_torsion": 0.677,
            "kf": {"bending": 1.697, "torsion": 2.355}, "kind": "keyway", "radius": 0.6},
  "alternating_stress_mpa": 128.03, "mean_stress_mpa": 115.41, "criterion": "goodman",
  "safety_factor": 0.96, "yield_safety_factor": 1.46, "life_cycles": 670000.0, "infinite_life": false,
  "ok": false, "min_solid_diameter": 34.98
}
```

This is the 30 mm S355 shaft with a keyway from the examples above (some fields left out): statically it
has a safety factor of 1.46, but it would break after about 670 000 turns, and needs 35 mm.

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

- **Static strength** in `shaft_check`, `key_check` and `beam_calc`: they check against yield under steady
  loads, without stress concentrations. A shaft that rotates under bending, or any load that repeats, needs
  `fatigue_check` too.
- **Fatigue is an estimate.** The endurance limit comes from typical tensile strengths and textbook rules,
  and real parts scatter widely around it: use it to compare designs and to find the weak place, and test
  parts whose failure would hurt someone. It covers metals with stresses below yield (high-cycle fatigue):
  no welds, no plastics or 3D-printed parts (unless you have a measured endurance limit), no corrosion,
  fretting (press fits), surface treatments (shot peening, case hardening) or high temperature, no
  low-cycle fatigue (under about 1000 cycles) and no crack growth. Loads are taken to be in phase. Shoulder
  fillets, keyways and retaining ring grooves have their Kt built in; other notches need `kt` from a chart.
- **Simple models.** Press fits are elastic Lamé cylinders of the same length (no hub edge effects, no
  centrifugal loosening at speed, no temperature difference in service; [`press_fits`](fem-assembly.md#press-fits) in the
  stress analysis of several parts has these). Beams are the six classic cases with
  one load, prismatic, small deflection; a shaft's deflection between bearings is not calculated.
- **Bearings.** Basic rating life only, for deep-groove ball and cylindrical roller bearings: no a_ISO
  (lubrication and contamination), no angular contact, tapered or thrust bearings, and no catalogue of load
  ratings: give C and C0.
- **Keys.** DIN 6885-1 parallel keys only; no Woodruff keys, splines or tapered keys. The allowable pressures
  are typical values for steady loads; shocks need less. Keyways are cut in straight cylindrical faces only.
- **Belts.** Timing belts on two pulleys: no idlers, no V-belts or chains, and no power rating (tooth load or
  belt width); check the belt maker's tables for that.
- **Tolerances.** One-dimensional chains; the RSS method assumes centred normal distributions at ±3σ.
