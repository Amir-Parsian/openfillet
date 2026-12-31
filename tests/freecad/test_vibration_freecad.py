"""Vibration response (analyze_vibration) on real FreeCAD parts, against analytic solutions.

Needs Gmsh and CalculiX (ccx), like test_fem_freecad.py; without them only the input checks run. The
part is a slender steel cantilever, 200 x 10 x 5 mm, for which beam theory gives every number that is
checked (Blevins, Formulas for Natural Frequency and Mode Shape; Chopra, Dynamics of Structures):

* natural frequencies f_n = b_n^2 / (2 pi L^2) sqrt(E I / (rho A)), b_n = 1.8751, 4.6941, 7.8548, ...
* a load at the tip: mode n holds 12 / b_n^4 of the static tip deflection (97.1 % in mode 1) and
  4 / b_n^2 of the bending moment at the root, with alternating sign (114 % in mode 1)
* a shaken base: the tip moves 1.566 a / w^2 in mode 1 (participation x tip shape, 4 s_1 / b_1 with
  s_1 = 0.7341) and mode 1 carries 61.3 % of the mass

and a short bar and a block on a stem for the drop. Meshes are coarse: the file runs in about a minute."""

import csv
import json
import math
import os

import pytest
from pytest import approx

from openfillet.tools import fem_tools
from openfillet.tools import vibration as vib

from test_fem_freecad import needs_solver, part, plane_at

E, RHO, G = 210000.0, 7850e-12, 9810.0  # S235: MPa, t/mm^3; mm/s^2
L, B, H = 200.0, 10.0, 5.0
AREA, INERTIA = B * H, B * H ** 3 / 12
BETA = (1.875104, 4.694091, 7.854757, 10.995541, 14.137168)
F_N = [b * b / (2 * math.pi * L * L) * math.sqrt(E * INERTIA / (RHO * AREA)) for b in BETA]  # 104.4, 654.5, ... Hz
TIP_SHARE = [12 / b ** 4 for b in BETA]
ROOT_SHARE = [4 / b ** 2 * (-1) ** n for n, b in enumerate(BETA)]
FORCE = 10.0
TIP_STATIC = FORCE * L ** 3 / (3 * E * INERTIA)  # 1.219 mm
ROOT_STATIC = FORCE * L * (H / 2) / INERTIA  # 48 MPa
MASS = RHO * AREA * L  # tonnes


def vibrate(run, **args):
    res = run.raw("analyze_vibration", **args)
    assert not res.is_error, res.text
    return json.loads(res.text), [b for b in res.content if getattr(b, "media_type", "").startswith("image/")]


@pytest.fixture
def beam(run, doc):
    import Part

    obj = part(doc, "Beam", Part.makeBox(L, B, H))
    run("set_material", objects=["Beam"], material="S235")
    return obj


def tip_load(**more):
    args = {"object": "Beam", "fixed_faces": ["Face1"], "mesh": "coarse", "plot": "none",
            "loads": [{"faces": ["Face2"], "force": FORCE, "direction": [0, 0, -1]}]}
    args.update(more)
    return args


def shaken(**more):
    args = {"object": "Beam", "fixed_faces": ["Face1"], "mesh": "coarse", "plot": "none",
            "base_acceleration": {"g": 2, "direction": [0, 0, 1]}}
    args.update(more)
    return args


def tip_series(f):
    """Tip deflection over its static value for a sine load of f Hz, far from a resonance: every mode
    with its share and 1 / (1 - (f / f_n)^2), the modes beyond the fifth taken as static."""
    return sum(s / (1 - (f / fn) ** 2) for s, fn in zip(TIP_SHARE, F_N)) + 1 - sum(TIP_SHARE)


@needs_solver
def test_slow_shaking_is_the_static_response(run, beam):
    slow = F_N[0] / 20
    r, images = vibrate(run, **tip_load(frequencies_hz=[slow], frequency_range_hz=[slow, 0.5 * F_N[0]]))
    assert not images and "plot" not in r
    # the same mesh and solver as analyze_stress: the static part is its result
    static = run("analyze_stress", object="Beam", fixed_faces=["Face1"], mesh="coarse", plot="none",
                 loads=[{"faces": ["Face2"], "force": FORCE, "direction": [0, 0, -1]}])
    assert r["static"]["max_displacement_mm"] == approx(static["displacement"]["max_displacement_mm"], rel=1e-3)
    assert r["static"]["max_von_mises_mpa"] == approx(static["stress"]["max_von_mises_mpa"], rel=1e-3)
    assert r["static"]["max_displacement_mm"] == approx(TIP_STATIC, rel=0.02)
    # at a twentieth of the first natural frequency: static x 1.0024 (mode 1 gains 1 / (1 - 1 / 400))
    at = r["at_frequencies"][0]
    assert at["frequency_hz"] == approx(slow, rel=1e-3) and at["verdict"].startswith("clear")
    assert at["max_displacement_mm"] == approx(r["static"]["max_displacement_mm"] * tip_series(slow), rel=2e-3)
    assert at["max_von_mises_mpa"] == approx(r["static"]["max_von_mises_mpa"], rel=0.01)
    assert at["max_von_mises_mpa"] == approx(ROOT_STATIC, rel=0.1)
    assert at["reaction_force_n"] == approx(FORCE, rel=0.01)  # the supports take the load itself
    assert at["safety_factor"] == approx(235 / at["max_von_mises_mpa"], rel=1e-3)
    # no resonance inside the range: the worst frequency is its upper end, 1 / (1 - 0.25) above static
    assert r["resonances"] == [] and "mode" not in r and r["frequency_hz"] == approx(0.5 * F_N[0], rel=1e-3)
    assert r["amplification"]["displacement"] == approx(tip_series(0.5 * F_N[0]), rel=0.01)
    assert r["frequency_range_hz"] == approx([slow, 0.5 * F_N[0]], rel=1e-3)


@needs_solver
def test_resonance_amplifies_by_one_over_twice_the_damping_and_falls_off_above(run, beam):
    zeta = 0.02
    above = [1.5 * F_N[0], 2.5 * F_N[0]]
    r, _ = vibrate(run, **tip_load(damping=zeta, frequencies_hz=above, frequency_range_hz=[0.5 * F_N[0], 3 * F_N[0]]))
    natural = r["natural_frequencies_hz"]
    assert natural[0] == approx(F_N[0], rel=0.01) and natural[1] == approx(2 * F_N[0], rel=0.01)  # the stiff way
    assert natural[2] == approx(F_N[1], rel=0.02)
    # worst at the first natural frequency; the mode's share of the static value x 1 / (2 x damping)
    assert r["mode"] == 1 and r["frequency_hz"] == approx(natural[0], rel=2e-3)
    assert r["amplification"]["displacement"] == approx(TIP_SHARE[0] / (2 * zeta), rel=0.02)  # 24.3
    assert r["amplification"]["stress"] == approx(ROOT_SHARE[0] / (2 * zeta), rel=0.03)  # 28.4
    assert r["displacement"]["max_displacement_mm"] == approx(TIP_STATIC * TIP_SHARE[0] / (2 * zeta), rel=0.03)
    assert r["stress"]["max_von_mises_mpa"] == approx(ROOT_STATIC * ROOT_SHARE[0] / (2 * zeta), rel=0.1)
    assert "Face2" in r["displacement"]["faces"] and r["stress"]["at_support"]
    assert "principal_at_max_mpa" not in r["stress"]  # tension and compression swap every half cycle
    assert r["safety"]["safety_factor"] == approx(235 / r["stress"]["max_von_mises_mpa"], rel=2e-3)
    assert r["reaction_force_n"] > 20 * FORCE
    peak = r["resonances"]
    assert [p["mode"] for p in peak] == [1] and peak[0]["displacement_amplification"] == approx(24.3, rel=0.02)
    assert r["modes_not_excited"] == [2]  # sideways bending: the load does not drive it
    # above the resonance the response falls below the static one: 0.75 at 1.5 f1, 0.15 at 2.5 f1
    static = r["static"]["max_displacement_mm"]
    for at, f in zip(r["at_frequencies"], above):
        assert at["max_displacement_mm"] / static == approx(abs(tip_series(f)), rel=0.04)
    assert r["at_frequencies"][1]["max_displacement_mm"] < 0.2 * static
    # the curve is dense at the resonance and holds the peak
    curve = r["response"]
    assert len(curve) <= 24 and max(row["max_displacement_mm"] for row in curve) == approx(
        r["displacement"]["max_displacement_mm"], rel=1e-3)
    assert "fully reversed fatigue load" in r["notes"][0] and "fatigue_check" in r["notes"][0]
    assert any("exceeds the yield strength" in w for w in r["warnings"])
    # half the damping: twice the response
    half, _ = vibrate(run, **tip_load(damping=zeta / 2, frequency_range_hz=[0.5 * F_N[0], 3 * F_N[0]]))
    assert half["amplification"]["displacement"] == approx(2 * r["amplification"]["displacement"], rel=0.01)
    assert not any("damping was not given" in n for n in half["notes"])


@needs_solver
def test_shaken_base_matches_the_base_excited_cantilever(run, beam):
    zeta, acc = 0.02, 2 * G
    slow = F_N[0] / 20
    r, _ = vibrate(run, **shaken(frequencies_hz=[slow], frequency_range_hz=[slow, 2 * F_N[0]]))
    # shaken slowly, the beam bends under its own weight x 2: q L^4 / (8 E I), and the supports take m a
    at = r["at_frequencies"][0]
    line_load = RHO * AREA * acc
    assert at["max_displacement_mm"] == approx(line_load * L ** 4 / (8 * E * INERTIA), rel=0.02)  # 0.0704 mm
    assert at["max_von_mises_mpa"] == approx(line_load * L ** 2 / 2 * (H / 2) / INERTIA, rel=0.1)  # 3.7 MPa
    assert at["reaction_force_n"] == approx(MASS * acc, rel=0.01)  # 1.54 N
    # at resonance the tip moves 1.566 a / (w^2 2 zeta) against the base, and the supports take the
    # mass of mode 1 (61.3 %) x a / (2 zeta)
    w1 = 2 * math.pi * r["natural_frequencies_hz"][0]
    assert r["mode"] == 1 and "Face2" in r["displacement"]["faces"]
    assert r["displacement"]["max_displacement_mm"] == approx(1.566 * acc / (w1 * w1 * 2 * zeta), rel=0.02)
    assert r["reaction_force_n"] == approx(0.613 * MASS * acc / (2 * zeta), rel=0.03)
    assert r["damping"] == 0.02 and any("damping was not given: 2 % of critical" in n for n in r["notes"])
    assert any("relative to the supports" in n for n in r["notes"])
    assert r["mass_captured_percent"] > 85  # ten modes hold most of the mass along the shaking
    assert r["excitation"] == "base acceleration 2 g (19.62 m/s^2) along [0, 0, 1], the amplitude of a sine"
    assert r["summary"].startswith("Beam, shaken at 2 g along [0, 0, 1] from 5.222 to 208.9 Hz with 2 % damping: "
                                   "worst at 104.")
    assert "times the stress of the same acceleration applied slowly; safety factor" in r["summary"]
    # the same in m/s^2
    si, _ = vibrate(run, **shaken(base_acceleration={"m_s2": 19.62, "direction": [0, 0, 1]},
                                  frequency_range_hz=[slow, 2 * F_N[0]]))
    assert si["displacement"]["max_displacement_mm"] == approx(r["displacement"]["max_displacement_mm"], rel=1e-3)


@needs_solver
def test_sudden_load_doubles_the_static_deflection(run, beam):
    zeta = 0.01
    r, images = vibrate(run, **tip_load(analysis="shock", shape="step", damping=zeta, plot="displacement"))
    # one mass on a spring overshoots to 1 + exp(-zeta pi) = 1.97 x static after half a period; the tip's 3 %
    # in the higher modes arrive at their own times
    sdof = vib.shock_factor("step", 0.0, F_N[0], zeta)
    assert sdof == approx(1 + math.exp(-zeta * math.pi), rel=1e-3)
    assert r["amplification"]["displacement"] == approx(sdof, rel=0.03)
    assert r["displacement"]["max_displacement_mm"] == approx(sdof * TIP_STATIC, rel=0.04)
    assert r["displacement"]["time_ms"] == approx(500 / F_N[0], rel=0.08)  # half a period: 4.8 ms
    assert r["displacement"]["vector_mm"][2] < 0 and "Face2" in r["displacement"]["faces"]
    # the root moment: 114 % in mode 1, so a little more than twice the static stress
    assert 2.0 < r["amplification"]["stress"] < 2.0 * sum(abs(s) for s in ROOT_SHARE)
    assert r["stress"]["mostly"] in ("tension", "compression", "bending") or "mostly" in r["stress"]
    assert r["static"]["max_displacement_mm"] == approx(TIP_STATIC, rel=0.02)
    assert r["excitation"] == "10 N along [0, 0, -1] on Face2, applied suddenly and held"
    history = r["history"]
    assert history[0]["time_ms"] == 0 and history[0]["load_factor"] == 0 and history[1]["load_factor"] == 1
    assert max(row["displacement_mm"] for row in history) == approx(r["displacement"]["max_displacement_mm"], rel=1e-3)
    assert r["simulated_ms"] == approx(1500 / r["natural_frequencies_hz"][0], rel=0.01)  # 1.5 periods
    assert len(images) == 1 and r["plot"].startswith("displacement at the worst moment")
    assert "peak_reaction_force_n" not in r and any("reported for a base acceleration only" in n for n in r["notes"])


@needs_solver
@pytest.mark.parametrize("periods, textbook", [(0.8, 1.77), (8.0, 1.06)])
def test_half_sine_pulse_follows_the_shock_response_spectrum(run, beam, periods, textbook):
    # the largest answer of one mass to a half sine: 1.77 x static for a pulse of 0.8 periods, the static
    # value (and a ripple) for a long one (Harris, Shock and Vibration Handbook, fig. 8.16)
    zeta = 0.005
    duration = periods / F_N[0]
    r, _ = vibrate(run, **tip_load(analysis="shock", duration_ms=duration * 1000, damping=zeta))
    sdof = vib.shock_factor("half_sine", duration, r["natural_frequencies_hz"][0], zeta)
    assert sdof == approx(textbook, abs=0.02)
    assert r["amplification"]["displacement"] == approx(sdof, rel=0.03)
    assert r["displacement"]["max_displacement_mm"] == approx(sdof * TIP_STATIC, rel=0.04)
    assert r["amplification"]["stress"] == approx(sdof, rel=0.12)
    assert r["excitation"].endswith("as the peak of a half sine pulse of %g ms" % fem_sig(duration * 1000))
    assert not any("highest computed mode" in w for w in r.get("warnings", []))


def fem_sig(x):
    from openfillet.tools import fem

    return fem.sig(x)


@needs_solver
def test_shock_on_the_base_and_the_force_on_the_supports(run, beam):
    acc = 2 * G
    # a pulse ten periods long: the beam follows it, and the supports take mass x acceleration
    r, _ = vibrate(run, **shaken(analysis="shock", duration_ms=10000 / F_N[0]))
    sdof = vib.shock_factor("half_sine", 10 / F_N[0], F_N[0], 0.02)
    assert r["amplification"]["displacement"] == approx(sdof, rel=0.02) and sdof < 1.05
    assert r["peak_reaction_force_n"] == approx(MASS * acc, rel=0.04)
    assert r["peak_reaction_time_ms"] == approx(5000 / F_N[0], rel=0.15)  # at the pulse's peak
    assert r["history"][0].keys() == {"time_ms", "acceleration_g", "von_mises_mpa", "displacement_mm",
                                      "reaction_force_n"}
    assert max(row["acceleration_g"] for row in r["history"]) == approx(2.0, rel=0.02)
    # a sudden, lasting acceleration: every mode overshoots, so between twice the first mode's mass
    # (61.3 %) and twice the whole mass
    step, _ = vibrate(run, **shaken(analysis="shock", shape="step"))
    assert 2 * 0.613 * math.exp(-0.02 * math.pi) < step["peak_reaction_force_n"] / (MASS * acc) < 2.0
    assert step["amplification"]["displacement"] == approx(vib.shock_factor("step", 0.0, F_N[0], 0.02), rel=0.03)
    # the other pulse shapes, against one mass (the tip is 97 % first mode under a uniform load)
    for shape, periods in (("rectangular", 2.0), ("sawtooth", 2.0)):
        pulse, _ = vibrate(run, **shaken(analysis="shock", shape=shape, duration_ms=periods * 1000 / F_N[0]))
        one = vib.shock_factor(shape, periods / F_N[0], pulse["natural_frequencies_hz"][0], 0.02)
        assert pulse["amplification"]["displacement"] == approx(one, rel=0.04)
        assert any("shakes every mode" in n for n in pulse["notes"])


@needs_solver
def test_dropped_bar_carries_the_stress_wave(run, doc):
    import Part

    # a bar that hits a rigid wall end on: a compression wave of density x c x v runs up the bar
    # (c = sqrt(E / density), 5172 m/s), and the free end comes to rest after L / c, having moved v L / c
    # (Timoshenko and Goodier, Theory of Elasticity, art. 168). Poisson's ratio 0 keeps the bar one-dimensional.
    length, side, height = 60.0, 20.0, 100.0
    part(doc, "Bar", Part.makeBox(length, side, side))
    run("set_material", objects=["Bar"], material="S235")
    r, images = vibrate(run, object="Bar", analysis="drop", impact_faces=["Face1"], height_mm=height,
                        poisson_ratio=0, damping=0.001, mesh="coarse")
    c = math.sqrt(E / RHO)
    v = math.sqrt(2 * G * height)  # 1401 mm/s
    wave = RHO * c * v  # 56.9 MPa
    assert r["impact_velocity_m_s"] == approx(v / 1000, rel=1e-3) and r["drop_height_mm"] == height
    assert r["direction"] == [-1.0, 0.0, 0.0]  # square onto the impact face
    assert r["wave_stress_mpa"] == approx(wave, rel=1e-3)
    # a sum of modes overshoots the wave's sharp front (Gibbs): 18 % with many modes, 27 % with one
    assert wave < r["stress"]["max_von_mises_mpa"] < 1.28 * wave
    assert r["stress"]["max_von_mises_mpa"] == approx(1.2 * wave, rel=0.05)
    # the free end: the modes found hold 8 / pi^2 (1 + 1/9 + 1/25 + ...) of v L / c, 93 % with three of them
    reach = v * length / c
    assert 0.9 * reach < r["displacement"]["max_displacement_mm"] <= reach
    assert r["displacement"]["time_ms"] == approx(length / c * 1000, rel=0.03)
    assert plane_at(doc.getObject("Bar"), "x", length) in r["displacement"]["faces"]
    assert r["mass_captured_percent"] > 90 and r["modes_used"] == 20
    assert r["equivalent_static_g"] > 1000  # a rigid stop is brutal: the bar's own weight gives 0.005 MPa
    assert r["static_1g"]["max_von_mises_mpa"] == approx(RHO * G * length, rel=0.1)
    assert r["supports"] == ["Face1 (stopped dead)"] and "no bounce" in r["notes"][0]
    assert r["summary"].startswith("Bar, dropped from 100 mm (1.401 m/s) on Face1 along [-1, 0, 0]: peak von Mises")
    assert len(images) == 1 and r["plot"].startswith("von Mises stress at the worst moment")
    assert list(r["history"][0]) == ["time_ms", "von_mises_mpa", "displacement_mm"]


@needs_solver
def test_dropped_mass_on_a_stem_matches_the_energy_balance(run, doc, App):
    import Part

    # a block on a slender stem lands on the stem's end: one mass on a spring. Its kinetic energy goes
    # into the spring, m v^2 / 2 = k d^2 / 2, and with the weight acting through the stroke
    # d = d_st (1 + sqrt(1 + 2 h / d_st)) (Roark's Formulas for Stress and Strain, ch. 16: impact factor)
    stem = Part.makeBox(6, 6, 40, App.Vector(-3, -3, 0))
    block = Part.makeBox(30, 30, 30, App.Vector(-15, -15, 40))
    obj = part(doc, "Hammer", stem.fuse(block).removeSplitter())
    run("set_material", objects=["Hammer"], material="S235")
    foot = plane_at(obj, "z", 0.0)
    stiffness = E * 36 / 40.0  # E A / L of the stem, N/mm
    mass = RHO * (27000 + 1440 / 3.0)  # the block and a third of the stem (Rayleigh), tonnes
    static = RHO * (27000 + 1440 / 2.0) * G / stiffness  # the stem's own weight acts at its middle
    for height in (5.0, 50.0):
        r, _ = vibrate(run, object="Hammer", analysis="drop", impact_faces=[foot], height_mm=height, mesh="coarse",
                       plot="none")
        factor = 1 + math.sqrt(1 + 2 * height / static)
        assert r["displacement"]["max_displacement_mm"] == approx(static * factor, rel=0.04)
        assert r["equivalent_static_g"] == approx(factor, rel=0.05)  # 942 g and 2977 g
        assert r["direction"] == [0.0, 0.0, -1.0] and r["mass_captured_percent"] > 95
        assert r["displacement"]["time_ms"] == approx(math.pi / 2 * math.sqrt(mass / stiffness) * 1000, rel=0.06)
    # given as a speed: the same without the weight, v sqrt(m / k)
    speed = math.sqrt(2 * G * 50.0)
    r, _ = vibrate(run, object="Hammer", analysis="drop", impact_faces=[foot], velocity_m_s=speed / 1000,
                   mesh="coarse", plot="none")
    assert r["displacement"]["max_displacement_mm"] == approx(speed * math.sqrt(mass / stiffness), rel=0.04)
    assert r["drop_height_mm"] == approx(50.0, rel=1e-3) and r["summary"].startswith("Hammer, hitting at 0.9905 m/s")
    assert not any("weight acts during the impact" in n for n in r["notes"])


@needs_solver
def test_more_modes_are_taken_when_the_sweep_needs_them(run, beam):
    # up to 6 kHz the ten modes of the default (the highest at 6.5 kHz) are not enough: twice as many
    r, _ = vibrate(run, **tip_load(frequency_range_hz=[3000, 6000]))
    assert r["modes_used"] == 20 and r["natural_frequencies_hz"][-1] > 1.5 * 6000
    assert not any("highest computed mode" in w for w in r.get("warnings", []))
    # a given number of modes is kept, with a warning when it falls short
    r, _ = vibrate(run, **tip_load(frequency_range_hz=[50, 2000], modes=3))
    assert r["modes_used"] == 3 and len(r["natural_frequencies_hz"]) == 3
    warning = [w for w in r["warnings"] if "highest computed mode" in w]
    assert len(warning) == 1 and "mode 3) is below 1.5 times the highest frequency of the sweep (2000 Hz)" in warning[0]
    # without a range: from a fifth of the first natural frequency to above the last mode the others cover
    r, _ = vibrate(run, **tip_load())
    f = r["natural_frequencies_hz"]
    assert r["frequency_range_hz"][0] == approx(0.2 * f[0], rel=1e-3) and r["mode"] == 1
    covered = [x for x in f if 1.25 * x <= f[-1] / 1.5]
    assert r["frequency_range_hz"][1] == approx(1.25 * covered[-1], rel=1e-3)
    assert len(r["resonances"]) >= 3


@needs_solver
def test_result_is_stored_plotted_and_written(run, doc, ctx, beam, tmp_path):
    table = str(tmp_path / "sweep.csv")
    before = [o.Name for o in doc.Objects]
    ctx.state["browser_view"] = True  # as in the web app
    r, images = vibrate(run, **tip_load(plot="stress", view="front", csv=table, frequency_range_hz=[20, 400]))
    assert len(images) == 1 and r["plot"] == "von Mises stress at the worst frequency, front view, in the attached image"
    assert r["csv"] == table and set(r["time_s"]) == {"mesh", "solve", "response", "plot", "total"}
    with open(table) as fh:
        rows = list(csv.DictReader(fh))
    assert list(rows[0]) == ["frequency_hz", "max_displacement_mm", "max_von_mises_mpa", "reaction_force_n"]
    assert len(rows) > 60 > len(r["response"]) and float(rows[0]["frequency_hz"]) == 20 and float(
        rows[-1]["frequency_hz"]) == 400
    assert max(float(row["max_von_mises_mpa"]) for row in rows) == approx(r["stress"]["max_von_mises_mpa"], rel=1e-3)
    # the 3D view of the web app gets the stress at the worst frequency
    kept = ctx.state[fem_tools.VIEW_STATE]["payload"]
    assert kept["object"] == "Beam" and kept["unit"] == "MPa"
    assert kept["title"] == "Von Mises stress amplitude at 105 Hz" and kept["peak_label"].startswith("max 1")
    # nothing was added to the document; the result is a hidden property, kept for stress_results
    assert [o.Name for o in doc.Objects] == before
    assert "Hidden" in beam.getPropertyStatus("CopilotVibration") and "CopilotStress" not in beam.PropertiesList
    stored = run("stress_results", object="Beam")
    assert stored["analysis"] == "harmonic" and stored["frequency_hz"] == r["frequency_hz"] and not stored["stale"]
    assert stored["stress"] == r["stress"] and "time_s" not in stored and "csv" not in stored
    # after a stress analysis it sits under "vibration"; it goes stale with the part
    run("analyze_stress", object="Beam", fixed_faces=["Face1"], mesh="coarse", plot="none",
        loads=[{"faces": ["Face2"], "force": FORCE, "direction": [0, 0, -1]}])
    both = run("stress_results", object="Beam")
    assert both["vibration"]["frequency_hz"] == r["frequency_hz"] and "reaction_force_n" in both
    # existing files are kept unless asked
    res = run.raw("analyze_vibration", **tip_load(csv=table))
    assert res.is_error and "already exists; set overwrite=true" in res.text
    short, _ = vibrate(run, **tip_load(analysis="shock", shape="step", csv=table, overwrite=True))
    with open(table) as fh:
        assert fh.readline().strip() == "time_ms,load_factor,von_mises_mpa,displacement_mm"
    assert os.path.getsize(table) > 1000 and short["csv"] == table


def test_inputs_are_checked_before_anything_is_meshed(run, doc):
    import Part

    part(doc, "Beam", Part.makeBox(L, B, H))

    def error(**args):
        res = run.raw("analyze_vibration", object="Beam", **args)
        assert res.is_error, res.text
        return res.text

    load = [{"faces": ["Face2"], "force": FORCE, "direction": [0, 0, -1]}]
    base = {"g": 2, "direction": [0, 0, 1]}
    assert "no supports: give fixed_faces" in error(loads=load)
    assert "either loads" in error(fixed_faces=["Face1"]) and "not both" in error(fixed_faces=["Face1"], loads=load,
                                                                                 base_acceleration=base)
    assert "pulse needs duration_ms" in error(fixed_faces=["Face1"], loads=load, analysis="shock")
    assert "leave out duration_ms" in error(fixed_faces=["Face1"], loads=load, analysis="shock", shape="step",
                                            duration_ms=5)
    assert "duration_ms belongs to a shock analysis" in error(fixed_faces=["Face1"], loads=load, duration_ms=5)
    assert "needs impact_faces" in error(analysis="drop", height_mm=100)
    assert "height_mm (the height it falls from) or velocity_m_s" in error(analysis="drop", impact_faces=["Face1"])
    assert "leave out fixed_faces" in error(analysis="drop", impact_faces=["Face1"], fixed_faces=["Face2"],
                                            height_mm=100)
    assert "Face9" in error(fixed_faces=["Face9"], loads=load)
    assert "0 < from < to" in error(fixed_faces=["Face1"], loads=load, frequency_range_hz=[100, 50])
    # no material: the density is missing
    assert "material" in error(fixed_faces=["Face1"], loads=load)
