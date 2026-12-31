"""analyze_stress with analysis='harmonic' on a real FreeCAD part: a cantilever whose tip load swings below,
at and above its first natural frequency, and one shaken at its clamp. Needs Gmsh and CalculiX like
test_fem_freecad."""

import json
import math

from pytest import approx

from test_fem_freecad import needs_solver, part, plane_at

F1 = 834.0  # Hz: the first bending frequency of the 100 x 10 x 10 mm steel cantilever (beam theory 835.5)
FIRST_MODE_SHARE = 0.971  # of the static tip deflection under a tip load (beam theory)


def harmonic(run, doc, **args):
    import Part

    b = part(doc, "Bar", Part.makeBox(100, 10, 10))
    args.setdefault("loads", [{"faces": [plane_at(b, "x", 100)], "force": 100, "direction": [0, 0, -1]}])
    res = run.raw("analyze_stress", object="Bar", material="S235", mesh="coarse", analysis="harmonic",
                  fixed_faces=[plane_at(b, "x", 0)], **args)
    assert not res.is_error, res.text
    return json.loads(res.text), [x for x in res.content if getattr(x, "media_type", "").startswith("image/")]


@needs_solver
def test_far_below_resonance_the_part_follows_the_load(run, doc):
    r, images = harmonic(run, doc, excitation_hz=50)
    h = r["harmonic"]
    assert r["analysis"] == "harmonic" and h["damping_ratio"] == 0.02
    assert h["natural_frequencies_hz"][0] == approx(F1, rel=0.01) and len(h["natural_frequencies_hz"]) == 10
    assert h["static"]["max_displacement_mm"] == approx(0.1905, rel=0.02)  # F L^3 / 3 E I
    assert h["amplification"] == approx(1 / (1 - (50 / F1) ** 2), abs=0.01)  # 1.004
    assert r["stress"]["max_von_mises_mpa"] == approx(h["static"]["max_von_mises_mpa"], rel=0.02)
    assert h["phase_lag_deg"] < 2 and h["nearest_mode"]["mode"] == 1
    # what would happen at the resonance: the first mode's share of the deflection, 1 / (2 x damping) times
    assert h["at_resonance"]["amplification"] == approx(FIRST_MODE_SHARE / (2 * 0.02), rel=0.03)
    assert "Bar shaken at 50 Hz" in r["summary"] and len(images) == 1
    assert "reaction_force_n" not in r and r["safety"]["safety_factor"] == approx(235 / 61, rel=0.1)
    stored = run("stress_results", object="Bar")
    assert stored["analysis"] == "harmonic" and stored["harmonic"]["excitation_hz"] == 50


@needs_solver
def test_at_resonance_the_damping_alone_limits_it(run, doc):
    r, _ = harmonic(run, doc, excitation_hz=F1, damping_ratio=0.05, plot="none")
    h = r["harmonic"]
    assert h["amplification"] == approx(FIRST_MODE_SHARE / (2 * 0.05), rel=0.04)  # 9.7
    assert h["phase_lag_deg"] == approx(90, abs=8)
    assert r["displacement"]["max_displacement_mm"] == approx(h["displacement_amplitude_mm"], rel=0.01)
    # the first mode bends the root more for the same tip deflection than a static tip load does:
    # 3.516 against 3 in M L^2 / (E I x deflection)
    assert r["stress"]["max_von_mises_mpa"] == approx(3.516 / 3 * 10 * h["static"]["max_von_mises_mpa"], rel=0.05)
    assert r["safety"]["safety_factor"] < 1 and any("exceeds the yield strength" in w for w in r["warnings"])


@needs_solver
def test_above_resonance_the_part_moves_against_the_load_and_less(run, doc):
    r, _ = harmonic(run, doc, excitation_hz=2 * F1, plot="none")
    # the first mode gives 0.971 / (1 - 4) of the static deflection, the stiffer rest still follows the load
    assert r["harmonic"]["amplification"] == approx(abs(FIRST_MODE_SHARE / (1 - 4) + (1 - FIRST_MODE_SHARE)), rel=0.05)
    assert r["harmonic"]["phase_lag_deg"] > 170


@needs_solver
def test_shaken_supports_load_the_part_by_its_own_mass(run, doc):
    r, _ = harmonic(run, doc, excitation_hz=20, shake_g=[0, 0, 2], loads=[], plot="none")
    # far below resonance: twice the sag under its own weight, w L^4 / 8 E I
    w = 7850e-9 * 9.81 * 100  # N/mm
    sag = w * 100 ** 4 / (8 * 210000 * 10 * 10 ** 3 / 12.0)
    assert r["harmonic"]["displacement_amplitude_mm"] == approx(2 * sag, rel=0.03)
    assert r["loads"] == ["supports shaken with [0.0, 0.0, 2.0] g"]


def test_harmonic_needs_a_frequency_and_something_that_swings(run, doc):
    import Part

    b = part(doc, "Bar", Part.makeBox(100, 10, 10))
    base = dict(object="Bar", material="S235", analysis="harmonic", fixed_faces=[plane_at(b, "x", 0)])
    load = [{"faces": [plane_at(b, "x", 100)], "force": 100, "direction": [0, 0, -1]}]
    for args, message in ((dict(loads=load), "needs excitation_hz"),
                          (dict(excitation_hz=50), "needs what swings"),
                          (dict(excitation_hz=50, loads=load, plasticity=True), "plasticity does not go with a harmonic"),
                          (dict(excitation_hz=50, loads=load, gravity=True), "gravity does not go with a harmonic"),
                          (dict(excitation_hz=50, loads=load, heat_analysis=True), "heat_analysis does not go with"),
                          (dict(excitation_hz=50, loads=load, temperature_change=20), "temperature_change does not go")):
        res = run.raw("analyze_stress", **dict(base, **args))
        assert res.is_error and message in res.text, res.text
    res = run.raw("analyze_stress", object="Bar", material="S235", fixed_faces=[plane_at(b, "x", 0)], loads=load,
                  damping_ratio=0.05)
    assert res.is_error and "damping_ratio belongs to a harmonic analysis" in res.text, res.text


@needs_solver
def test_harmonic_with_sliding_supports_springs_and_pressure(run, doc):
    import Part

    b = part(doc, "Pad", Part.makeBox(40, 40, 10))
    # a pad on a springy floor, guided at two sides, with a pressure pulsing on its top: one mass on a spring
    r = run("analyze_stress", object="Pad", material="S235", mesh="coarse", analysis="harmonic", excitation_hz=100,
            modes=4, plot="none", springs=[{"faces": [plane_at(b, "z", 0)], "stiffness": 1000}],
            supports=[{"faces": [plane_at(b, "x", 0)], "fix": ["x"]}, {"faces": [plane_at(b, "y", 0)], "fix": ["y"]}],
            loads=[{"faces": [plane_at(b, "z", 10)], "pressure": 0.01}])
    mass = 7850e-12 * 40 * 40 * 10  # t
    bounce = math.sqrt(1000 / mass) / (2 * math.pi)  # 448 Hz
    h = r["harmonic"]
    assert h["natural_frequencies_hz"][0] == approx(bounce, rel=0.01)
    assert h["static"]["max_displacement_mm"] == approx(16 / 1000, rel=0.01)  # 16 N on 1000 N/mm
    assert h["amplification"] == approx(1 / (1 - (100 / bounce) ** 2), rel=0.01)
