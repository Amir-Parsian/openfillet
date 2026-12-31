# Vibration, shock and drop (FEA)

`analyze_vibration` answers "how much does this part move, and does it hold, when it is shaken, hit or
dropped?". A [modal analysis](fem.md#natural-frequencies-modal-analysis) only says *where* the natural
frequencies are. This tool adds damping and the size of the excitation, and gives amplitudes: the
stress and displacement at every frequency of a sweep, the peak during a shock pulse, the peak after a
drop onto a rigid floor, each with its place on the part and a safety factor.

It works on one solid (for a frequency sweep of several bonded parts see
[`analyze_assembly_stress`](fem-assembly.md#frequencies-buckling-and-vibration)), with the same mesher and solver as [`analyze_stress`](fem.md) (Gmsh and
CalculiX) and the same faces, supports, loads and materials. The response is put together from the
part's natural modes (modal superposition), so it is **linear**: elastic material, small deflections,
no contact.

It is a design check, not a certification. Read [Limits](#limits) before you rely on a number.

## Using it

In chat, ask in your own words:

- *"The bracket is bolted at the two holes and sits on a machine that shakes it at 2 g up and down.
  Sweep 10 to 500 Hz: where does it resonate, and does it hold?"*
- *"The motor runs at 3000 rpm with 15 N of unbalance on the flange. What is the stress at 50 Hz?"*
- *"The housing has to survive a 30 g, 11 ms half-sine shock along X. What is the safety factor?"*
- *"The latch is hit with 400 N for 2 ms. How far does the arm swing, and when?"*
- *"The load comes on suddenly instead of slowly. How much worse is that?"*
- *"Drop the clip from 1 m onto its foot. Does it yield?"*

The copilot loads the tool on request (`load_tools`, group `vibration`), looks up the faces with
`get_topology`, assigns or asks for a material (it needs a density), runs the analysis, looks at the
plot and reports the numbers, with the damping it assumed. Ctrl+K "vibration", "shock" or "harmonic"
writes a starter request.

## The three analyses

### `harmonic`: a frequency sweep

Something shakes the part as a steady sine, and the question is what happens at each frequency. Two
ways to shake it:

- `loads`: forces, pressures or torques on faces, as in `analyze_stress`. Their values are the
  **amplitudes** of the sine; all loads vibrate in step.
- `base_acceleration`: the supports themselves are shaken (a shaker table, a vehicle floor, a machine
  frame), with an amplitude in `g` or `m_s2` along a `direction`.

`frequency_range_hz: [from, to]` sets the sweep. Without it the sweep runs from a fifth of the first
natural frequency to a quarter above the last natural frequency the computed modes still cover.
`frequencies_hz` lists up to 8 frequencies to report on their own: a motor's speed (Hz = rpm / 60), the
mains.

The sweep looks at about 50 frequencies spread over the range plus 20 around every natural frequency in
it, where the response changes fast, so the peaks are not missed.

### `shock`: a pulse, or a load that comes on suddenly

`base_acceleration` (peak in `g` or `m_s2`, and a `direction`) or `loads` (their values are the peak)
follow a pulse of `duration_ms`:

| `shape` | The pulse |
|---------|-----------|
| `half_sine` (default) | Half a sine wave: the classic shock test (for example 30 g, 11 ms). |
| `rectangular` | On at full size, off again after `duration_ms`. |
| `sawtooth` | Rises evenly to its peak at the end and drops to zero (the terminal-peak sawtooth of shock tests). |
| `step` | Applied suddenly and held; no `duration_ms`. |

The part is followed through the pulse and for one and a half periods of its slowest mode that matters
afterwards, because the highest stress often comes after a short pulse has ended.

### `drop`: a fall onto a rigid floor

The part falls from `height_mm` (or arrives with `velocity_m_s`) and its `impact_faces` hit the floor.
From that instant the impact faces **stand still**: they stop dead and stay on the floor, with no
bounce, no sliding and no give in the floor. Everything else is still moving at the impact speed and has
to be stopped by the part itself. `direction` is the way the part travels when it hits; by default it
is square onto the impact faces.

This is the hardest landing there is, so the result is an **upper estimate**. A real floor gives, a real
corner dents, and a part that lands at an angle rolls off: all of that lowers the stress. Use it to
compare designs and to find where a part is hit hardest, not as the stress of a real drop.

## Inputs

| Parameter | What it is |
|-----------|------------|
| `object` | The solid to analyse (one solid only). |
| `analysis` | `harmonic` (default), `shock` or `drop`. |
| `fixed_faces` | Faces held completely: where the part is bolted, clamped or welded. Harmonic and shock. |
| `supports` | Faces held in some directions only: `[{"faces": ["Face1"], "fix": ["z"]}]`. Harmonic and shock. |
| `loads` | Harmonic and shock: loads on faces as in `analyze_stress` (`force` in N with a `direction`, `pressure` in MPa, `torque` or `moment` in N·m, `bearing`, a remote `point`). The values are the sine's amplitudes or the pulse's peak. |
| `base_acceleration` | Harmonic and shock, instead of `loads`: `{"g": 2, "direction": [0, 0, 1]}` or `{"m_s2": 19.6, "direction": [0, 0, 1]}`. The supports are shaken with this acceleration. |
| `frequency_range_hz` | Harmonic: `[from, to]` in Hz. |
| `frequencies_hz` | Harmonic: up to 8 frequencies reported on their own. |
| `shape`, `duration_ms` | Shock: the pulse (see above) and how long it lasts. |
| `impact_faces` | Drop: the faces that hit the floor. |
| `height_mm` or `velocity_m_s` | Drop: the height it falls from, or the speed it hits with. With a height, the part's weight also acts during the impact. |
| `direction` | Drop: the way the part travels when it hits. Default: square onto the impact faces. |
| `damping` | Share of critical damping of every mode, 0.001 to 0.5 (default 0.02). See [Damping](#damping). |
| `modes` | How many modes are mixed, up to 50. Default: 10 (20 for a drop), doubled until they reach 1.5 times the highest frequency of the sweep or pulse (for a drop: until they carry 90 % of the mass along the fall). |
| `material`, `youngs_modulus_gpa`, `poisson_ratio`, `yield_strength_mpa` | Optional material for this analysis and overrides, as in `analyze_stress`. A density is required. |
| `mesh` | `coarse`, `medium` (default) or `fine`. |
| `plot`, `view` | The picture: `stress` (default), `displacement` or `none`, and its camera. |
| `csv`, `overwrite` | Write the whole response curve or time history to a `.csv` file. |

Options of another analysis are refused by name (a `duration_ms` in a harmonic analysis, say), so a
mix-up does not pass silently.

## Damping

Damping decides how high a resonance gets: at a natural frequency the response is the static response of
that mode times 1 / (2 x damping), so 2 % gives 25 times and 1 % gives 50 times. It is given as a share of
critical damping and is the same for every mode. It cannot be computed from the geometry; it comes from
joints, the material and what the part is fastened to. Typical values:

| Part | Share of critical damping |
|------|---------------------------|
| Machined from one piece of metal, no joints | 0.001 to 0.005 |
| Welded or bolted steel and aluminium | 0.01 to 0.02 (bolted joints that rub: up to 0.05) |
| Plastics | 0.02 to 0.05 |
| With rubber mounts or damping layers | 0.05 to 0.15 |

The default is 0.02, and the result says so when it was assumed. When a result hangs on the damping,
measure it (tap the part and see how fast the ringing dies, or read the width of a measured resonance)
or run the analysis with the lowest value you find plausible. For a shock or a drop the damping changes
the first peak little; it decides how fast the ringing dies away.

## The result

A sweep with a shaken base, shortened:

```json
{
  "analysis": "harmonic",
  "summary": "Beam, shaken at 2 g along [0, 0, 1] from 10 to 1000 Hz with 2 % damping: worst at 104.6 Hz (mode 1), von Mises stress amplitude 81.61 MPa at Face5 (at a fixed face; 79.48 MPa away from the supports), displacement amplitude 1.777 mm, 22.4 times the stress of the same acceleration applied slowly; safety factor 2.88 against yield (235 MPa).",
  "frequency_hz": 104.6, "mode": 1,
  "stress": {"max_von_mises_mpa": 81.61, "location_mm": [1.426, 1.419, 0.0], "faces": ["Face5"], "at_support": true,
             "away_from_supports": {"max_von_mises_mpa": 79.48, "location_mm": [3.719, 9.146, 5.0], "faces": ["Face6"]}},
  "displacement": {"max_displacement_mm": 1.777, "location_mm": [200.0, 0.0, 0.0], "faces": ["Face2", "Face3", "Face5"],
                   "vector_mm": [-0.03059, -6.707e-06, -1.776]},
  "safety": {"yield_strength_mpa": 235.0, "safety_factor": 2.88, "safety_factor_away_from_supports": 2.96},
  "static": {"max_von_mises_mpa": 3.651, "max_displacement_mm": 0.07011},
  "amplification": {"stress": 22.4, "displacement": 25.3},
  "reaction_force_n": 23.65,
  "resonances": [{"mode": 1, "frequency_hz": 104.7, "max_von_mises_mpa": 81.59, "max_displacement_mm": 1.776,
                  "stress_amplification": 22.3, "displacement_amplification": 25.3, "faces": ["Face5"]},
                 {"mode": 3, "frequency_hz": 654.0, "max_von_mises_mpa": 7.092, "...": "..."}],
  "modes_not_excited": [2],
  "at_frequencies": [{"frequency_hz": 50.0, "nearest_mode": 1, "nearest_frequency_hz": 104.7, "ratio": 2.09,
                      "verdict": "resonance risk", "close_modes": ["mode 1 (104.7 Hz) is within 20 % of 2 x 50 Hz"],
                      "max_von_mises_mpa": 4.617, "max_displacement_mm": 0.09109, "reaction_force_n": 1.821,
                      "safety_factor": 50.9}],
  "frequency_range_hz": [10.0, 1000.0],
  "response": [{"frequency_hz": 10.0, "max_displacement_mm": 0.07076, "max_von_mises_mpa": 3.681, "reaction_force_n": 1.549},
               "..."],
  "damping": 0.02, "natural_frequencies_hz": [104.7, 208.8, 654.0, 1294.0, "..."], "modes_used": 10,
  "mass_captured_percent": 92.1,
  "notes": ["the stress is an amplitude: ... a fully reversed fatigue load ...", "damping was not given: ...",
            "displacements are relative to the supports, which move with the base acceleration"],
  "plot": "von Mises stress at the worst frequency, iso view, in the attached image"
}
```

- **`summary`** has the answer in one sentence. `frequency_hz` is the worst frequency of the sweep (the one
  with the highest stress) and `mode` the mode it sits on, when it sits on one.
- **`stress`, `displacement`, `safety`** describe the part at that frequency, as in `analyze_stress`: the
  peak and where it is, the peak away from the supports when the highest stress is at a clamped edge, and
  the safety factor against yield (for a brittle material, against fracture). Both are **amplitudes**: over
  a cycle the part swings between plus and minus them. The stresses of several modes are not in step, so
  the von Mises amplitude is the largest value the cycle reaches, worked out exactly from the in-phase
  and the out-of-phase part.
- **`static`** is the same excitation applied slowly (the plain `analyze_stress` result), and
  `amplification` how many times higher the worst frequency is.
- **`resonances`** lists each natural frequency in the range that shows as a peak, with its amplitudes
  and its amplification. `modes_not_excited` are natural frequencies in the range that this excitation
  does not drive (a sideways mode under a vertical load).
- **`at_frequencies`** has one entry for each of `frequencies_hz`: the amplitudes, the force on the
  supports, the safety factor, and the resonance verdict of the modal analysis (a natural frequency
  within 20 % of the frequency or of twice it is flagged, because real machines also shake at twice
  their speed).
- **`reaction_force_n`** is the amplitude of the total force on the supports.
- **`response`** is the curve: up to 24 rows that always include the peaks. `csv` writes every frequency.
- **Fatigue.** A harmonic stress is a fully reversed fatigue load (stress ratio -1), repeated `frequency
  x time` times. The tool does not compute a life; check it with
  [`fatigue_check`](engineering.md#fatigue-fatigue_check) (`stress_alt_mpa` = the amplitude,
  `stress_mean_mpa` = the stress of the steady loads) or with `analyze_stress` and its
  [`fatigue` option](fem.md#fatigue). Steady loads (weight, preload) are not part of this result.
- **Base acceleration.** Displacements are measured from the moving supports (how far the part bends),
  not from the ground. `mass_captured_percent` is the share of the mass along the shaking that the
  computed modes move.

A shock gives the peak over the event instead:

```json
{
  "analysis": "shock",
  "summary": "Beam, base acceleration 30 g (294.3 m/s^2) along [0, 0, 1], as the peak of a half sine pulse of 11 ms: peak von Mises stress 85.09 MPa at Face5 (at a fixed face; 82.47 MPa away from the supports) at 6.681 ms, peak displacement 1.723 mm, 1.55 times the stress of the same acceleration applied slowly; safety factor 2.76 against yield (235 MPa).",
  "peak_time_ms": 6.681,
  "stress": {"max_von_mises_mpa": 85.09, "faces": ["Face5"], "mostly": "compression", "...": "..."},
  "displacement": {"max_displacement_mm": 1.723, "faces": ["Face2", "Face5"], "time_ms": 6.681, "...": "..."},
  "safety": {"yield_strength_mpa": 235.0, "safety_factor": 2.76, "safety_factor_away_from_supports": 2.85},
  "static": {"max_von_mises_mpa": 54.77, "max_displacement_mm": 1.052},
  "amplification": {"stress": 1.55, "displacement": 1.64},
  "peak_reaction_force_n": 31.47, "peak_reaction_time_ms": 6.415,
  "history": [{"time_ms": 0.0, "acceleration_g": 0.0, "von_mises_mpa": 0.0, "displacement_mm": 0.0, "reaction_force_n": 0.0},
              {"time_ms": 1.1507, "acceleration_g": 9.682, "von_mises_mpa": 3.604, "displacement_mm": 0.02654, "reaction_force_n": 3.648},
              "..."],
  "simulated_ms": 25.33, "time_step_ms": 0.008588
}
```

- `stress` and `displacement` are the part at the worst moment (`peak_time_ms`; the displacement has its
  own `time_ms`). `amplification` compares with the pulse's peak applied slowly: about 1 for a pulse much
  longer than the part's first period, up to about 1.8 for a half sine near that period, 2 for a load
  that comes on suddenly, and less than 1 for a pulse much shorter than the period.
- `history` follows the stress at the point where it peaks and the displacement of the point that moves
  most (up to 24 rows; `csv` writes every instant).
- `peak_reaction_force_n`, the largest force on the supports, is given for a base acceleration. For a
  load pulse it is left out: the sum over the modes settles too slowly to be trusted.

A drop adds `impact_velocity_m_s`, `drop_height_mm`, `direction`, and:

- **`equivalent_static_g`**: how many times its own weight the part would have to carry, standing still,
  to see the same peak stress (`static_1g` is that 1 g result). A rigid stop gives hundreds or
  thousands of g.
- **`wave_stress_mpa`**: density x speed of sound x impact speed, the stress a flat face takes at the
  instant it stops dead, whatever the part's shape (57 MPa for steel at 1.4 m/s, a 100 mm drop). The
  analysis adds how the part's shape reflects and concentrates that wave.
- **`mass_captured_percent`**: the share of the mass along the fall that the computed modes can stop.
  Below 90 % a warning says so: the rest is material right behind the impact faces, which stops with
  them faster than the modes can follow. When that happens and the wave stress is higher than the
  peak found, the safety factor is taken against the wave stress (`governed_by` says so). A part dropped
  flat on a large face is the extreme case: nearly all of it stops at once, and the wave stress is the
  answer.

In the web app the part is coloured by the stress (or displacement) at the worst frequency or moment
in the 3D view, as after a [stress analysis](fem.md#in-the-3d-view). The summary is stored on the
object in a hidden property (`CopilotVibration`), and `stress_results` returns it under `vibration`
(or alone, when the object has no stress analysis), with `stale: true` when the part has changed since.

## How it works

1. The part is meshed as for `analyze_stress` (10-node tetrahedra, the same element sizes and limits).
2. CalculiX runs twice. A frequency step gives the lowest natural modes, each with its shape **and its
   stresses** (`*EL FILE` in the frequency step). A static step gives the response to the excitation at
   full size applied slowly. A base acceleration is, seen from the moving supports, a uniform force of
   -density x acceleration on the whole part, so it is a static load case like gravity.
3. Everything else is plain Python (`openfillet/tools/vibration.py`). CalculiX scales each mode to a
   generalized mass of one, so a mode answers the load like one mass on a spring with a damper:
   q'' + 2 z w q' + w^2 q = f(t), where the modal force f is the mode's shape times the nodal loads.
   - **Sweep**: at each frequency every mode has a complex amplitude f / (w^2 - W^2 + 2 i z w W).
   - **Pulse**: each mode is integrated in time with the exact step for a load that is linear between
     the instants (the recurrence of Nigam and Jennings), so the step only decides which instants are
     looked at: 20 per period of the fastest mode that matters, at least 40 over the pulse.
   - **Drop**: the modes start with the rates the impact speed gives them (speed x participation
     factor) and ring freely; with a height, the weight is switched on at the same instant.
4. **Static correction.** Only the lowest modes are computed. The static solution is used as one more
   shape, and each mode adds only what it does beyond its own static share (the mode acceleration
   method). Far below the first natural frequency the result is then exactly the static analysis, and
   the stress near a load is right even though the modes that would describe it were never computed.
   The modes that are left out are taken to follow the load without delay, which holds while they lie
   well above the excitation: the tool wants the highest mode at 1.5 times the top of the sweep (or of
   the half sine's content, 2 / duration), asks CalculiX for more modes when it is not, and warns when
   it still falls short.
5. **Peaks.** The part's stress at an instant is a mix of the shapes' stress fields. The von Mises
   stress of a mix is never more than the mix of the shapes' von Mises stresses, which bounds what each
   node can reach; the nodes are visited from the highest bound down, and the search stops when no node
   left can beat the best one found. That finds the true peak over all nodes and all instants without
   evaluating them all. A search that runs longer than 30 s is cut off and the result says so.
6. The force on the supports is the load itself plus the inertia of what the modes move.

CalculiX has its own steady-state and modal dynamic procedures. They write the whole displacement and
stress field for every frequency or instant (tens of megabytes for a dozen frequencies on a small
mesh), where this needs the modes once; that is why the mixing is done here. During development
both were run on the test cantilever: the complex displacements and stresses of a sweep and the
displacements of a step response agreed with this tool's to 5 significant digits.

## Accuracy

The integration tests (`tests/freecad/test_vibration_freecad.py`) compare the tool with textbook
solutions on a steel cantilever of 200 x 10 x 5 mm (coarse mesh, 4 200 nodes), a short steel bar and a
block on a stem:

| Case | Expected | Result |
|------|----------|--------|
| First natural frequency, 1.875² / 2π √(E I / ρ A L⁴) | 104.4 Hz | 104.7 Hz |
| 10 N sine at the tip, at a twentieth of that frequency: tip amplitude over the static deflection | 1.0024 | 1.0025 |
| Same: the static part against `analyze_stress` on the same mesh | equal | equal to 0.1 % |
| At resonance, 2 % damping: tip amplification, mode 1's share 12 / 1.875⁴ times 1 / (2 x damping) | 24.27 | 24.3 |
| Same: amplification of the root stress, 4 / 1.875² times 1 / (2 x damping) | 28.44 | 28.3 |
| Above resonance, at 1.5 and 2.5 times the first frequency: tip amplitude over static (sum over the modes) | 0.745, 0.151 | 0.751, 0.152 |
| Half the damping | twice the response | within 1 % |
| Base shaken at 2 g, slowly: tip sag w L⁴ / 8 E I and force on the supports m a | 0.0706 mm, 1.540 N | 0.0702 mm, 1.543 N |
| Same at resonance: tip 1.566 a / (ω² 2 x damping), supports 0.613 m a / (2 x damping) | 1.775 mm, 23.60 N | 1.775 mm, 23.64 N |
| Tip load applied suddenly, 1 % damping: one mass overshoots to 1 + exp(-π x damping) | 1.97 | 1.93 (3 % of the tip's deflection is in higher modes) |
| Half-sine tip load of 0.8 periods, 0.5 % damping: shock response spectrum of one mass | 1.76 | 1.73 |
| Half-sine tip load of 8 periods | 1.06 | 1.05 |
| Half-sine base acceleration of 10 periods: force on the supports | 1.58 N | 1.56 N |
| Steel bar 60 x 20 x 20 mm dropped 100 mm on its end (Poisson's ratio 0): travel of the free end, 0.933 v L / c with the three axial modes found | 0.01516 mm | 0.01513 mm |
| Same: time until the free end stops, L / c | 0.0116 ms | 0.0115 ms |
| Same: stress of the wave, ρ c v | 56.9 MPa | 68.9 MPa: the mode sum overshoots the sharp front by 21 % (see Limits) |
| Block on a stem dropped 5 mm and 50 mm on the stem's end: deflection δ (1 + √(1 + 2 h / δ)) | 0.01064, 0.03362 mm | 0.01075, 0.03397 mm |
| Same: equivalent static g | 942, 2977 | 956, 3020 |

The unit tests (`tests/test_vibration.py`) check the one-mass solutions the above rest on against their
closed forms: the time step against the exact free, step and ramp responses, the shock response
spectrum against its textbook values (2 for a step, π / 2 for a half sine of half a period, 1.77 at 0.8
periods), the force on the supports against the transmissibility of one mass, and the search for the
peak against trying every node.

Peak stresses at fillets, holes and clamped edges depend on the mesh exactly as in a static analysis:
the amplification is accurate, the static stress it multiplies needs a mesh fine enough for the detail
(`analyze_stress` with `check_convergence` tells).

## Limits

- **Linear.** Elastic material and small deflections. Above the yield strength the numbers are not
  right any more (a real part dents and absorbs energy); parts that hit a stop, rattle or lift off are
  not modelled.
- **Damping is an input.** One share of critical damping for every mode. At a resonance the answer is
  in inverse proportion to it, so a resonance result is only as good as the damping you give.
- **One solid, supports that hold.** Fixed faces and faces held in some directions. Springs, symmetry
  planes and prescribed displacements of `analyze_stress` are not offered here. A fixed face is stiffer
  than a real support, so real natural frequencies are usually somewhat lower: a resonance found at
  105 Hz can sit at 95 Hz on the real machine. Look at the whole peak, not at one frequency.
- **A limited number of modes** (50 at most, fewer on very large meshes). The tool warns when they do
  not reach 1.5 times the highest frequency of interest. Loads that jump (a step, a rectangular pulse,
  the end of a sawtooth, an impact) shake every mode: the peak a little away from the load is good, the
  stress right where the load acts and the force on the supports converge slowly.
- **Harmonic: one steady sine.** All loads vibrate in step at one frequency. No random vibration (PSD),
  no loads out of step with each other (a rotating unbalance force is two sines a quarter cycle apart:
  analyse one direction at a time), no effect of how fast a sweep passes a resonance. Steady loads are
  not added: the result is the alternating part.
- **Base acceleration** moves all supports together along one direction. Rotation of the base and
  supports that move differently are not offered.
- **Shock.** Four pulse shapes; a measured acceleration history cannot be given. The part is followed
  for one and a half periods of its slowest mode that matters after the pulse.
- **Drop: a rigid stop.** The impact faces stop at the same instant and stay on the floor: no rebound,
  no sliding, no rotation, no give in the floor, no local crushing. Real drops are gentler, often by a
  lot; packaging, a plastic floor or a landing on a corner change everything. The force on the floor is
  not reported. A stress wave with a sharp front is overshot by a sum of modes (about 18 % with many
  modes, 27 % with one), so the peak near a flat impact face is that much too high. A part dropped
  flat on a large face cannot be resolved by modes at all; the result then falls back on the wave
  stress. Materials are often stronger at the strain rates of an impact, which is not used.
- **No fatigue life here.** Use `fatigue_check` with the stress amplitude.
- **Time.** The modes take most of it: seconds on a coarse mesh, about 10 to 20 s on a medium one and a
  minute or more on a fine one; a drop takes longer because it needs more modes.
- **A check, not a certification.** Parts whose failure can hurt someone need proper engineering
  analysis, standards and testing (a shaker or drop test).

## Where the code is

- `openfillet/tools/vibration_tools.py`: the `analyze_vibration` tool (FreeCAD side: inputs, the two
  solver runs through the helpers of `fem_tools.py`, the result, the plot, storing it).
- `openfillet/tools/vibration.py`: the solver input for modes with stresses, the reader of the modal
  results, the one-mass solutions, the time stepping, the mixing of shapes and the search for peaks, in
  plain Python.
- Tests: `tests/test_vibration.py` and `tests/freecad/test_vibration_freecad.py`.
