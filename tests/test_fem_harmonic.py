"""Forced vibration (analysis='harmonic') without FreeCAD or the solver: the modal answer to a swinging
load and how the response is put together from the static result and the mode shapes."""

import math

import pytest
from pytest import approx

from openfillet.tools import fem, fem_harmonic as H
from openfillet.tools.registry import ToolError

from test_fem import tet_msh

W1 = 2 * math.pi * 100.0  # a mode at 100 Hz


def one_mode(force=50.0):
    """A part with a single mode at 100 Hz: its shape, modal stress, a load and the static result."""
    shape = {1: [0.0, 0.0, 2.0], 2: [0.0, 0.0, 1.0]}
    stress = {1: [30.0, 0.0, 0.0, 0.0, 0.0, 0.0], 2: [10.0, 0.0, 0.0, 0.0, 0.0, 0.0]}
    forces = {1: [0.0, 0.0, force]}
    f = 2.0 * force  # shape . F
    static = {n: [c * f / W1 ** 2 for c in u] for n, u in shape.items()}
    static_stress = {n: [c * f / W1 ** 2 for c in s] for n, s in stress.items()}
    return shape, stress, forces, static, static_stress, f


def test_a_mode_answers_like_a_mass_on_a_spring():
    assert H.transfer(0.0, 100.0, 0.02) == approx(1 / W1 ** 2)
    assert abs(H.transfer(100.0, 100.0, 0.02)) == approx(1 / (2 * 0.02 * W1 ** 2))  # 25 times the static answer
    assert H.transfer(100.0, 100.0, 0.02).real == approx(0.0, abs=1e-12)  # a quarter period behind the load
    assert H.transfer(200.0, 100.0, 0.0) == approx(-1 / (3 * W1 ** 2))  # above resonance: against the load
    assert H.modal_forces([{1: [1.0, 2.0, 3.0], 2: [9.0, 9.0, 9.0]}], {1: [1.0, 1.0, 1.0], 7: [5.0, 5.0, 5.0]}) == [6.0]
    # nothing is added to the static result when the load does not swing
    assert H.coefficients(0.0, [100.0, 300.0], [4.0, 5.0], 0.02) == approx([0.0, 0.0])
    assert H.nearest_mode([100.0, 300.0, 900.0], 250.0) == 1 and H.nearest_mode([100.0, 300.0], 20.0) == 0


def test_response_grows_towards_resonance_and_falls_behind_the_load():
    shape, stress, forces, static, static_stress, f = one_mode()
    low = H.respond(static, static_stress, [shape], [stress], [100.0], forces, 10.0, 0.02)
    assert low.displacement[1][2] == approx(static[1][2] / (1 - 0.1 ** 2), rel=1e-3) and low.phase_deg < 1
    hit = H.respond(static, static_stress, [shape], [stress], [100.0], forces, 100.0, 0.02)
    assert hit.amplitude[1] == approx(25 * static[1][2], rel=1e-6) and hit.phase_deg == approx(90, abs=0.1)
    assert hit.stress[1][0] == approx(25 * static_stress[1][0], rel=1e-3)
    assert hit.von_mises[1] == approx(25 * fem.von_mises(static_stress[1]), rel=1e-6)
    high = H.respond(static, static_stress, [shape], [stress], [100.0], forces, 200.0, 0.02)
    assert high.amplitude[1] == approx(static[1][2] / 3, rel=2e-3) and high.phase_deg > 170
    assert high.amplitude[2] == approx(high.amplitude[1] / 2)
    with pytest.raises(ToolError, match="no mode shapes"):
        H.respond(static, static_stress, [], [], [], forces, 50.0, 0.02)
    with pytest.raises(ToolError, match="no modal stresses"):
        H.respond(static, static_stress, [shape], [], [100.0], forces, 50.0, 0.02)


def test_modes_left_out_are_taken_from_the_static_result():
    shape, stress, forces, static, static_stress, f = one_mode()
    stiff = {n: [c * 1.5 for c in u] for n, u in static.items()}  # half as much again from the higher modes
    low = H.respond(stiff, static_stress, [shape], [stress], [100.0], forces, 1.0, 0.02)
    assert low.displacement[1][2] == approx(stiff[1][2], rel=1e-3)
    hit = H.respond(stiff, static_stress, [shape], [stress], [100.0], forces, 100.0, 0.02)
    assert hit.amplitude[1] == approx(math.hypot(25 * static[1][2], 0.5 * static[1][2]), rel=1e-3)
    assert H.combine({1: [1.0, 2.0]}, [{1: [10.0, 10.0], 5: [1.0, 1.0]}], 2.0, [0.5]) == {1: [7.0, 9.0]}


def test_amplitudes_are_the_largest_over_the_whole_cycle():
    # a node going round a circle of 3 mm, one going back and forth with 3 and 4 mm a quarter period apart
    now, later = {1: [3.0, 0.0, 0.0], 2: [3.0, 0.0, 0.0]}, {1: [0.0, 3.0, 0.0], 2: [4.0, 0.0, 0.0]}
    assert H.displacement_amplitude(now, later) == approx({1: 3.0, 2: 5.0})
    assert H.displacement_amplitude(now, {}) == approx({1: 3.0, 2: 3.0})
    # tension now and shear a quarter period later: the larger of the two; the same tension twice: both
    pull, shear = [100.0, 0.0, 0.0, 0.0, 0.0, 0.0], [0.0, 0.0, 0.0, 80.0, 0.0, 0.0]
    assert H.stress_amplitude({1: pull}, {1: shear})[1] == approx(80 * math.sqrt(3))
    assert H.stress_amplitude({1: pull}, {1: [0.6 * c for c in pull]})[1] == approx(100 * math.hypot(1, 0.6))
    assert H.stress_amplitude({1: pull}, {})[1] == approx(100.0)


def test_brittle_parts_are_judged_in_the_half_of_the_cycle_that_pulls():
    shape, stress, forces, static, static_stress, f = one_mode()
    squeeze = {n: [-c for c in v] for n, v in stress.items()}  # the load squeezes; half a period later it pulls
    resp = H.respond(static, {n: [-c for c in v] for n, v in static_stress.items()}, [shape], [squeeze], [100.0],
                     forces, 50.0, 0.02)
    assert resp.stress[1][0] < 0 and resp.displacement[1][2] > 0 and resp.phase_deg < 2  # with the load
    worse = H.worse_half(resp, [(150.0, 600.0, None)])
    assert worse.stress[1][0] == approx(-resp.stress[1][0]) and worse.displacement[1][2] < 0
    assert worse.von_mises == resp.von_mises and H.worse_half(resp, []) is resp
    assert H.worse_half(worse, [(150.0, 600.0, [1, 2])]) is worse


def test_summary_and_line():
    shape, stress, forces, static, static_stress, f = one_mode()
    resp = H.respond(static, static_stress, [shape], [stress], [100.0], forces, 90.0, 0.02)
    peak = max(resp.von_mises.values())
    s = H.summary(resp, static, static_stress, [100.0], 0.02, peak, (0, 1.0, 400.0))
    assert s["excitation_hz"] == 90.0 and s["natural_frequencies_hz"] == [100.0]
    assert s["amplification"] == approx(1 / math.hypot(1 - 0.81, 2 * 0.02 * 0.9), rel=1e-3)
    assert s["nearest_mode"] == {"mode": 1, "frequency_hz": 100.0, "ratio": 0.9}
    assert s["at_resonance"]["stress_amplitude_mpa"] == 400.0 and s["static"]["max_von_mises_mpa"] == approx(
        fem.von_mises(static_stress[1]), rel=1e-3)
    assert any("ask for more modes" in n for n in s["notes"]) and any("fully reversed" in n for n in s["notes"])
    out = {"harmonic": s, "stress": {"max_von_mises_mpa": peak, "faces": ["Face2"]},
           "safety": {"safety_factor": 2.5, "yield_strength_mpa": 235.0}}
    line = H.summary_line("Arm", out)
    assert line.startswith("Arm shaken at 90 Hz (damping ratio 0.02): stress amplitude") and "at Face2" in line
    assert "safety factor 2.5 against yield" in line and "mode 1 at 100 Hz (excitation at 90 % of it)" in line
    assert line.endswith("the stress amplitude would be 400 MPa.")


def test_modal_step_can_write_the_modes_stresses():
    mesh = fem.read_msh(tet_msh())
    mat = fem.ElasticMaterial("steel", 210000.0, 0.3, 7850.0, 235.0)
    plain = fem.ccx_input(mesh, mat, mesh.face_nodes([1]), {}, modes=4)
    deck = fem.ccx_input(mesh, mat, mesh.face_nodes([1]), {}, modes=4, modal_stress=True)
    assert "*EL FILE" not in plain and deck.endswith("*FREQUENCY\n4\n*NODE FILE\nU\n*EL FILE\nS\n*END STEP\n")
    general = fem.ccx_input(mesh, mat, [], {}, modes=4, modal_stress=True,
                            supports=[fem.Support([1], {3: 0.0}, "sliding")])
    assert general.endswith("*FREQUENCY\n4\n*NODE FILE\nU\n*EL FILE\nS\n*END STEP\n")


def test_registry_entry():
    from openfillet.tools import build_registry

    props = build_registry().get("analyze_stress").parameters["properties"]
    assert props["analysis"]["enum"] == ["static", "modal", "buckling", "harmonic"]
    assert props["damping_ratio"]["minimum"] == 0.0005 and "shake_g" in props
