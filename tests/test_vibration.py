"""Vibration response (analyze_vibration): the one-mass reference solutions, the time stepping, the
solver input and result readers, the mixing of shapes and the search for peaks (no FreeCAD, no solver).

The end-to-end test at the bottom runs the real Gmsh and CalculiX when they are on PATH (a fake object
stands in for FreeCAD); tests/freecad/test_vibration_freecad.py runs the tool on real FreeCAD parts and
checks its numbers against beam and wave formulas."""

import math
import random
from array import array

import pytest
from pytest import approx

from openfillet.tools import build_registry, fem, fem_tools
from openfillet.tools import vibration as vib
from openfillet.tools import vibration_tools as vt
from openfillet.tools.registry import ToolError
from test_fem import HAVE_SOLVER, FakeObj, FakeShape, tet_msh
from test_fem import box  # noqa: F401  (a fixture: a box part without FreeCAD)

# ----------------------------------------------------------------------
# one mass on a spring
# ----------------------------------------------------------------------


def test_amplification_of_a_one_mass_oscillator():
    assert vib.amplification(0.0, 0.02) == 1.0
    assert vib.amplification(1.0, 0.02) == approx(25.0)  # 1 / (2 x damping) at resonance
    assert vib.amplification(1.0, 0.05) == approx(10.0)
    assert vib.amplification(3.0, 0.0) == approx(1.0 / 8.0)  # 1 / (r^2 - 1) above resonance
    # the complex amplitude has that size, and lags by a quarter cycle at resonance
    wn = 2 * math.pi * 50.0
    for r in (0.3, 1.0, 2.5):
        assert abs(vib.transfer(r * wn, wn, 0.03)) * wn * wn == approx(vib.amplification(r, 0.03))
    at = vib.transfer(wn, wn, 0.03)
    assert at.real == approx(0.0, abs=1e-18) and at.imag < 0


def _free(omega, zeta, t, q0, v0):
    """Free vibration of q'' + 2 z w q' + w^2 q = 0 (any vibration textbook)."""
    wd = omega * math.sqrt(1 - zeta * zeta)
    e = math.exp(-zeta * omega * t)
    return e * (q0 * math.cos(wd * t) + (v0 + zeta * omega * q0) / wd * math.sin(wd * t))


def _step(omega, zeta, t):
    """Response from rest to a unit load applied at t = 0 and held."""
    wd = omega * math.sqrt(1 - zeta * zeta)
    return (1 - math.exp(-zeta * omega * t) * (math.cos(wd * t) + zeta * omega / wd * math.sin(wd * t))) / omega ** 2


def _ramp(omega, zeta, t):
    """Response from rest to the load p = t: the integral of the step response."""
    wd = omega * math.sqrt(1 - zeta * zeta)
    e = math.exp(-zeta * omega * t)
    return (t - 2 * zeta / omega + e * (2 * zeta / omega * math.cos(wd * t)
                                        + (2 * zeta * zeta - 1) / wd * math.sin(wd * t))) / omega ** 2


@pytest.mark.parametrize("zeta", [0.0, 0.02, 0.3])
@pytest.mark.parametrize("turn", [1e-4, 0.019, 0.021, 0.7, 9.0])  # omega x step: both branches
def test_one_step_is_exact_for_a_load_that_is_linear_over_it(zeta, turn):
    omega = 2 * math.pi * 120.0
    dt = turn / omega
    a, b, c, d, a1, b1, c1, d1 = vib.step_coefficients(omega, zeta, dt)
    h = dt * 1e-4 if turn > 0.01 else dt * 1e-2  # for the rates, by a central difference
    assert a == approx(_free(omega, zeta, dt, 1.0, 0.0), rel=1e-12)
    assert b == approx(_free(omega, zeta, dt, 0.0, 1.0), rel=1e-12)
    assert a1 == approx((_free(omega, zeta, dt + h, 1, 0) - _free(omega, zeta, dt - h, 1, 0)) / (2 * h), rel=1e-5)
    assert b1 == approx((_free(omega, zeta, dt + h, 0, 1) - _free(omega, zeta, dt - h, 0, 1)) / (2 * h), rel=1e-5)
    # a constant load is p0 = p1 = 1, a ramp from 0 to dt is p0 = 0, p1 = dt
    tight = 1e-9 if turn > 1e-3 else 1e-6  # the closed forms themselves lose digits for tiny steps
    assert c + d == approx(_step(omega, zeta, dt), rel=tight)
    assert d * dt == approx(_ramp(omega, zeta, dt), rel=1e-6 if turn > 0.01 else 1e-3)
    assert c1 + d1 == approx((_step(omega, zeta, dt + h) - _step(omega, zeta, dt - h)) / (2 * h), rel=1e-5)


def test_short_steps_are_integrated_without_losing_digits():
    # a step of a millionth of a period: the load's ramp gives dt^2 / 6 and dt^2 / 3 to first order
    omega, dt = 2 * math.pi * 1000.0, 1e-9
    _a, _b, c, d, _a1, _b1, c1, d1 = vib.step_coefficients(omega, 0.02, dt)
    assert c == approx(dt * dt / 3, rel=1e-4) and d == approx(dt * dt / 6, rel=1e-4)
    assert c1 == approx(dt / 2, rel=1e-4) and d1 == approx(dt / 2, rel=1e-4)
    # both ways of working the coefficients out agree where they meet
    below = vib.step_coefficients(omega, 0.05, vib.SMALL_STEP * (1 - 1e-9) / omega)
    above = vib.step_coefficients(omega, 0.05, vib.SMALL_STEP * (1 + 1e-9) / omega)
    assert below == approx(above, rel=1e-7)
    with pytest.raises(ToolError, match="damping must be from 0 to below 1"):
        vib.step_coefficients(omega, 1.0, dt)


def test_history_does_not_depend_on_the_step():
    omega, zeta = 2 * math.pi * 40.0, 0.05
    period = 2 * math.pi / omega
    for steps in (7, 300):  # a step of a seventh of a period is as exact as a fine one
        segments = [(period / steps, 2 * steps)]
        left, right = vib.pulse_samples("step", segments)
        q, v = vib.modal_history(omega, zeta, segments, left, right, force=3.0)
        times = vib.grid_times(segments)
        assert len(q) == len(v) == len(times) == 2 * steps + 1
        assert q == approx([3.0 * _step(omega, zeta, t) for t in times], rel=1e-9, abs=1e-15)
    # from a start rate and no load: an impact
    segments = [(period / 9, 20)]
    q, _v = vib.modal_history(omega, zeta, segments, [0.0] * 21, [0.0] * 21, 1.0, 0.0, 250.0)
    assert q == approx([_free(omega, zeta, t, 0.0, 250.0) for t in vib.grid_times(segments)], rel=1e-9, abs=1e-12)


def test_shock_response_spectrum_reference_values():
    f = 100.0
    period = 1 / f
    # a load applied suddenly and held: twice the static deflection, less with damping
    assert vib.shock_factor("step", 0.0, f) == approx(2.0, rel=1e-6)
    assert vib.shock_factor("step", 0.0, f, 0.05) == approx(1 + math.exp(-0.05 * math.pi / math.sqrt(1 - 0.05 ** 2)),
                                                           rel=1e-4)
    # half sine (Harris, Shock and Vibration Handbook; Chopra fig. 4.8.3): pi / 2 for half a period, the
    # largest value 1.77 near 0.8 periods, and the static value for a long pulse
    assert vib.shock_factor("half_sine", 0.5 * period, f) == approx(math.pi / 2, rel=2e-3)
    assert vib.shock_factor("half_sine", 0.8 * period, f) == approx(1.77, abs=0.01)
    assert max(vib.shock_factor("half_sine", r * period, f) for r in (0.6, 0.7, 0.8, 0.9, 1.0)) < 1.775
    assert vib.shock_factor("half_sine", 20 * period, f) == approx(1.0, abs=0.03)
    # a short pulse is an impulse: the response is omega x the pulse's area (2 / pi x duration for a half sine)
    assert vib.shock_factor("half_sine", 0.02 * period, f) == approx(2 * math.pi * f * 0.02 * period * 2 / math.pi,
                                                                    rel=0.01)
    # rectangular: 2 sin(pi x duration / period) for a short pulse, 2 from half a period on
    assert vib.shock_factor("rectangular", 0.1 * period, f) == approx(2 * math.sin(0.1 * math.pi), rel=2e-3)
    assert vib.shock_factor("rectangular", 0.5 * period, f) == approx(2.0, rel=1e-3)
    assert vib.shock_factor("rectangular", 3.3 * period, f) == approx(2.0, rel=1e-3)
    # a long sawtooth rises slowly; its sudden end leaves a free vibration of about the static deflection
    assert vib.shock_factor("sawtooth", 30 * period, f) == approx(1.0, abs=0.02)


def test_pulse_shapes_and_their_jumps():
    segments = vib.time_grid(0.01, 0.001, 0.02)
    (dt, n1), (dt2, n2) = segments
    assert n1 == 200 and dt == approx(0.01 / 200)  # 20 instants a period of the fastest mode
    assert dt2 * n2 == approx(vib.AFTER_PERIODS * 0.02)
    times = vib.grid_times(segments)
    assert times[n1] == approx(0.01) and times[-1] == approx(0.04) and times == sorted(times)
    left, right = vib.pulse_samples("half_sine", segments)
    assert left == right and left[n1 // 2] == approx(1.0) and left[0] == left[n1] == left[-1] == 0.0
    left, right = vib.pulse_samples("rectangular", segments)
    assert (left[0], right[0]) == (0.0, 1.0) and (left[n1], right[n1]) == (1.0, 0.0)  # jumps on and off
    assert left[1:n1] == right[1:n1] == [1.0] * (n1 - 1) and right[n1 + 1:] == [0.0] * n2
    left, right = vib.pulse_samples("sawtooth", segments)
    assert right[0] == 0.0 and left[n1 // 2] == approx(0.5) and (left[n1], right[n1]) == (1.0, 0.0)
    left, right = vib.pulse_samples("step", vib.time_grid(None, 0.001, 0.02))
    assert left[0] == 0.0 and right[0] == 1.0 and set(left[1:]) == set(right) == {1.0}
    # a short pulse still gets its steps, and a long event is cut to the most steps allowed
    assert vib.time_grid(1e-5, 0.001, 0.02)[0] == (approx(1e-5 / vib.PULSE_STEPS), vib.PULSE_STEPS)
    capped = vib.time_grid(1.0, 1e-4, 0.5, max_steps=1000)
    assert sum(n for _dt, n in capped) == 1000 and capped[0][0] * capped[0][1] == approx(1.0)


# ----------------------------------------------------------------------
# solver input and results
# ----------------------------------------------------------------------

def test_frequency_deck_also_writes_each_modes_stresses():
    mesh = fem.read_msh(tet_msh())
    steel = fem.ElasticMaterial("S235", 210000.0, 0.3, 7850.0, 235.0)
    lines = vib.frequency_deck(mesh, steel, mesh.face_nodes([1]), 12).splitlines()
    assert lines[lines.index("*FREQUENCY") + 1] == "12"
    assert lines[-5:] == ["*NODE FILE", "U", "*EL FILE", "S", "*END STEP"]
    assert "*CLOAD" not in lines and lines.index("Nfixed,1,3,0.") < lines.index("*STEP")
    # the rest is analyze_stress's own frequency step
    assert lines[:-3] == fem.ccx_input(mesh, steel, mesh.face_nodes([1]), {}, 12).splitlines()[:-1]
    with pytest.raises(ToolError, match="density"):
        vib.frequency_deck(mesh, fem.ElasticMaterial("x", 1000.0, 0.3), [1], 3)


def _frd_mode(step, mode, hz, disp, stress):
    head = ["    1PSTEP                  %8d           1           1" % step,
            "    1PGM                1.000000E+00", "    1PMODE                  %8d" % mode,
            "  100CL  10%d %s        4243                     2    %dMODAL      1" % (mode, hz, mode)]
    out = head + [" -4  DISP        4    1", " -5  D1          1    2    1    0", " -5  D2          1    2    2    0",
                  " -5  D3          1    2    3    0", " -5  ALL         1    2    0    0    1ALL"] + disp + [" -3"]
    out += head + [" -4  STRESS      6    1", " -5  SXX         1    4    1    1", " -5  SYY         1    4    2    2",
                   " -5  SZZ         1    4    3    3", " -5  SXY         1    4    1    2",
                   " -5  SYZ         1    4    2    3", " -5  SZX         1    4    3    1"] + stress + [" -3"]
    out += head + [" -4  ERROR       1    1", " -5  STR(%)      1    1    0    0", " -1         7 9.90000E+01",
                   " -1        12 9.90000E+01", " -3"]
    return out


# the mesh comes first in a real file, with rows that start like result rows
FRD = "\n".join(
    ["    1C", "    2C                          2                                     1",
     " -1         7 0.00000E+00 0.00000E+00 0.00000E+00", " -1        12 1.00000E+01 0.00000E+00 0.00000E+00", " -3",
     "    3C                          1                                     1", " -1         1    6    0    1",
     " -2         7        12", " -3"]
    + _frd_mode(1, 1, "104.6861545", [" -1         7 0.00000E+00 0.00000E+00 0.00000E+00",
                                      " -1        12 1.00000E-01-2.50000E+00 3.00000E+00"],
                [" -1         7-1.10655E+04-3.71311E+03-3.11959E+03-1.94875E+03 4.18779E+02-3.06851E+02",
                 " -1        12 1.00000E+00 2.00000E+00 3.00000E+00 4.00000E+00 5.00000E+00 6.00000E+00"])
    + _frd_mode(2, 2, "208.8603606", [" -1         7 0.00000E+00 0.00000E+00 0.00000E+00",
                                      " -1        12 5.00000E-01 0.00000E+00 1.50000-101"],
                [" -1         7 0.00000E+00 0.00000E+00 0.00000E+00 0.00000E+00 0.00000E+00 0.00000E+00",
                 " -1        12-6.00000E+00-5.00000E+00-4.00000E+00-3.00000E+00-2.00000E+00-1.00000E+00"])
    + [" 9999"]) + "\n"


def test_read_modes_keeps_flat_arrays_of_displacements_and_stresses():
    modes = vib.read_modes(FRD.splitlines(True))
    assert modes.nodes == [7, 12] and modes.frequencies == [104.6861545, 208.8603606]
    assert len(modes.disp) == len(modes.stress) == 2  # the ERROR blocks are skipped
    assert list(modes.disp[0]) == [0.0, 0.0, 0.0, 0.1, -2.5, 3.0]
    assert list(modes.stress[0][:6]) == [-11065.5, -3713.11, -3119.59, -1948.75, 418.779, -306.851]
    assert list(modes.stress[1][6:]) == [-6.0, -5.0, -4.0, -3.0, -2.0, -1.0]
    assert modes.disp[1][5] == 1.5e-101  # Fortran drops the E of a three-digit exponent
    assert isinstance(modes.disp[0], array)
    # short (5-digit) node numbers, as small meshes have them
    short = FRD.replace(" -1         7", " -1    7").replace(" -1        12", " -1   12")
    assert list(vib.read_modes(short.splitlines(True)).stress[1][6:]) == [-6.0, -5.0, -4.0, -3.0, -2.0, -1.0]
    assert list(vib.nodal_field([12, 7, 99], {7: [1.0, 2.0, 3.0, 9.0], 12: [4.0, 5.0, 6.0]}, 3)) == [
        4.0, 5.0, 6.0, 1.0, 2.0, 3.0, 0.0, 0.0, 0.0]


def test_read_modes_refuses_results_it_cannot_mix():
    without = "\n".join(line for line in FRD.splitlines() if "STRESS" not in line and " -5  S" not in line)
    with pytest.raises(ToolError, match="no mode shapes or no modal stresses"):
        vib.read_modes(" 9999\n".splitlines(True))
    with pytest.raises(ToolError, match="no mode shapes or no modal stresses|different nodes"):
        vib.read_modes(without.splitlines(True))
    other = FRD.replace(" -1        12 5.00000E-01", " -1        13 5.00000E-01")
    with pytest.raises(ToolError, match="different nodes"):
        vib.read_modes(other.splitlines(True))


DAT = """
     E F F E C T I V E   M O D A L   M A S S

MODE NO.   X-COMPONENT     Y-COMPONENT     Z-COMPONENT     X-ROTATION      Y-ROTATION      Z-ROTATION

      1   0.1269543E-16   0.1099230E-07   0.4801175E-04   0.1236884E-02   0.2545532E+00   0.5828032E-04
TOTAL     0.4461354E-14   0.6808666E-04   0.7055492E-04   0.2848806E-02   0.1046163E+01   0.1045844E+01

     T O T A L   E F F E C T I V E   M A S S

           X-COMPONENT     Y-COMPONENT     Z-COMPONENT     X-ROTATION      Y-ROTATION      Z-ROTATION

          0.7831766E-04   0.7831767E-04   0.7831768E-04   0.3263315E-02   0.1047319E+01   0.1049277E+01

     F R A C T I O N   O F   T O T A L S
"""


def test_read_the_mass_that_can_move():
    assert vib.read_total_effective_mass(DAT) == approx([7.831766e-05, 7.831767e-05, 7.831768e-05])
    assert vib.read_total_effective_mass("nothing here") is None


# ----------------------------------------------------------------------
# a response as a mix of shapes
# ----------------------------------------------------------------------

def _vm_cycle(a, b, steps=3600):
    """The largest von Mises stress of a cos(wt) - b sin(wt) over a cycle, by trying every tenth of a degree."""
    return max(fem.von_mises([x * math.cos(t) - y * math.sin(t) for x, y in zip(a, b)])
               for t in (2 * math.pi * k / steps for k in range(steps)))


def test_amplitude_of_a_stress_and_a_displacement_over_a_cycle():
    s = [120.0, -30.0, 15.0, 40.0, -5.0, 22.0]
    assert vib.amplitude(vib.STRESS, s) == (approx(fem.von_mises(s)), 0.0)
    assert vib.amplitude(vib.MOTION, [3.0, 0.0, 4.0]) == (approx(5.0), 0.0)
    rng = random.Random(7)
    for _ in range(20):
        a = [rng.uniform(-100, 100) for _k in range(6)]
        b = [rng.uniform(-100, 100) for _k in range(6)]
        value, angle = vib.amplitude(vib.STRESS, a, b)
        assert value == approx(_vm_cycle(a, b), rel=1e-5)
        frozen = [x * math.cos(angle) - y * math.sin(angle) for x, y in zip(a, b)]
        assert fem.von_mises(frozen) == approx(value, rel=1e-9)  # reached at the angle returned
    # in phase: the sizes add; a quarter cycle apart on two axes: an ellipse, its long half axis
    assert vib.amplitude(vib.MOTION, [3.0, 0.0, 0.0], [0.0, 0.0, 0.0])[0] == approx(3.0)
    assert vib.amplitude(vib.MOTION, [3.0, 0.0, 0.0], [0.0, 4.0, 0.0])[0] == approx(4.0)
    assert vib.amplitude(vib.MOTION, [1.0, 0.0, 0.0], [0.0, 1.0, 0.0])[0] == approx(1.0)  # a circle
    assert vib.amplitude(vib.STRESS, [0.0] * 6, [0.0] * 6) == (0.0, 0.0)


def _random_shapes(rng, nodes=120, count=5):
    ids = list(range(10, 10 + nodes))
    disp = [array("d", [rng.uniform(-1, 1) * (k + 1) for _ in range(3 * nodes)]) for k in range(count)]
    stress = [array("d", [rng.uniform(-50, 50) / (k + 1) for _ in range(6 * nodes)]) for k in range(count)]
    return vib.Shapes(ids, disp, stress)


def _brute(shapes, kind, sample):
    return max((shapes.value(kind, i, sample)[0], i) for i in range(shapes.count))


def test_peak_search_finds_what_trying_every_node_finds():
    rng = random.Random(3)
    shapes = _random_shapes(rng)
    instants = [vib.Sample(0.001 * k, [rng.uniform(-2, 2) for _ in range(5)]) for k in range(40)]
    sines = [vib.Sample(50.0 + k, [rng.uniform(-2, 2) for _ in range(5)], [rng.uniform(-2, 2) for _ in range(5)])
             for k in range(25)]
    for kind in (vib.STRESS, vib.MOTION):
        for samples in (instants, sines):
            one = shapes.peak_at(kind, samples[3])
            value, node = _brute(shapes, kind, samples[3])
            assert (one.value, one.node, one.complete) == (approx(value), node, True)
            assert one.visited < shapes.count  # the bound spares most nodes
            best = max((_brute(shapes, kind, s) + (k,) for k, s in enumerate(samples)))
            over = shapes.peak_over(kind, samples)
            assert (over.value, over.node, over.sample, over.complete) == (approx(best[0]), best[1], best[2], True)
            assert shapes.history(kind, over.node, samples)[over.sample] == approx(over.value)
    # among some nodes only (the points followed over a sweep)
    some = [5, 17, 60]
    assert shapes.peak_at(vib.STRESS, sines[0], some).value == approx(
        max(shapes.value(vib.STRESS, i, sines[0])[0] for i in some))
    # a search that is cut short says so
    assert not shapes.peak_over(vib.STRESS, instants, limit=1).complete
    assert not shapes.peak_over(vib.STRESS, instants, deadline=0.0).complete
    assert shapes.peak_over(vib.STRESS, []).node is None


def test_shapes_bounds_leaders_and_whole_fields():
    rng = random.Random(11)
    shapes = _random_shapes(rng, nodes=30, count=3)
    shares = [0.5, -2.0, 1.25]
    sample = vib.Sample(0.0, shares)
    bound = shapes.bounds(vib.STRESS, sample.size)
    field = shapes.mixed(vib.STRESS, shares)
    assert set(field) == set(shapes.nodes) and len(field[10]) == 6
    for i, node in enumerate(shapes.nodes):
        value = fem.von_mises(field[node])
        assert value == approx(shapes.value(vib.STRESS, i, sample)[0])
        assert value <= bound[i] * (1 + 1e-12)  # von Mises of a mix <= the mix of the von Mises stresses
    moved = shapes.mixed(vib.MOTION, shares)
    assert fem.norm(moved[10]) == approx(shapes.value(vib.MOTION, 0, sample)[0])
    leaders = shapes.leaders(vib.STRESS, 2)
    assert len(leaders) == len(set(leaders)) <= 6
    for k in range(3):  # each shape's most stressed node is followed
        norm = shapes.norms[vib.STRESS][k]
        assert max(range(30), key=norm.__getitem__) in leaders
    assert shapes.top[vib.MOTION][2] == approx(max(shapes.norms[vib.MOTION][2]))


# ----------------------------------------------------------------------
# the modes' answers to the excitation
# ----------------------------------------------------------------------

def _two_modes():
    """Two nodes, two modes (generalized mass 1) and the static shape they add up to for the load."""
    modes = vib.Modes([1, 2], [50.0, 400.0], [array("d", [0, 0, 0, 0, 0, 2.0]), array("d", [0, 0, 1.0, 0, 0, -0.5])],
                      [array("d", [10.0, 0, 0, 0, 0, 0] + [0.0] * 6), array("d", [0.0] * 6 + [0, 30.0, 0, 0, 0, 0])])
    forces = {2: [0.0, 0.0, -100.0], 1: [0.0, 0.0, 40.0]}
    omegas = [2 * math.pi * f for f in modes.frequencies]
    f = vib.modal_forces(modes, forces)
    shares = [x / (w * w) for x, w in zip(f, omegas)]
    static_disp = array("d", [sum(s * d[k] for s, d in zip(shares, modes.disp)) for k in range(6)])
    static_stress = array("d", [sum(s * d[k] for s, d in zip(shares, modes.stress)) for k in range(12)])
    return modes, omegas, f, static_disp, static_stress


def test_modal_forces_and_participation():
    modes, _omegas, f, _d, _s = _two_modes()
    assert f == approx([-200.0, 40.0 * 1.0 + 100.0 * 0.5])
    unit = {1: [0.25, 0.25, 0.25], 2: [0.75, 0.75, 0.75], 3: [9.0, 9.0, 9.0]}  # node 3 is not in the results
    assert vib.participation(modes, unit) == [approx([0.0, 0.0, 1.5]), approx([0.0, 0.0, 0.25 - 0.375])]


def test_slow_sine_is_the_static_response_and_resonance_is_one_over_twice_the_damping():
    modes, omegas, f, sd, ss = _two_modes()
    ex = vib.Excitation(omegas, f, 0.02, True)
    slow = vib.harmonic_sample(0.01, ex)
    assert slow.a[0] == 1.0 and slow.b[0] == 0.0
    # each mode adds only its lag, 2 x damping x frequency ratio of its static share (here 8e-6 of it)
    assert max(abs(x) for x in slow.a[1:] + slow.b[1:]) == approx(2 * 0.02 * (0.01 / 50.0) * 200.0 / omegas[0] ** 2,
                                                                  rel=1e-3)
    # at the first natural frequency its mode moves 1 / (2 x damping) times its static share, a quarter cycle late
    at = vib.harmonic_sample(50.0, ex)
    share = f[0] / omegas[0] ** 2
    assert at.a[1] == approx(-share) and at.b[1] == approx(-share / 0.04)
    assert at.size[1] == approx(abs(share) * math.hypot(1.0, 25.0))
    # with all modes computed, the static shape plus the corrections is the plain sum of the modes
    plain = vib.harmonic_sample(120.0, vib.Excitation(omegas, f, 0.02, False))
    full = vib.Shapes(modes.nodes, [sd] + modes.disp, [ss] + modes.stress)
    bare = vib.Shapes(modes.nodes, modes.disp, modes.stress)
    corrected = vib.harmonic_sample(120.0, ex)
    for kind in (vib.MOTION, vib.STRESS):
        for node in (0, 1):
            assert full.value(kind, node, corrected)[0] == approx(bare.value(kind, node, plain)[0], rel=1e-9)
    assert ex.static_shares() == approx([f[0] / omegas[0] ** 2, f[1] / omegas[1] ** 2])


def test_transient_with_and_without_the_static_shape_agree_when_no_mode_is_missing():
    modes, omegas, f, sd, ss = _two_modes()
    full = vib.Shapes(modes.nodes, [sd] + modes.disp, [ss] + modes.stress)
    bare = vib.Shapes(modes.nodes, modes.disp, modes.stress)
    for shape, duration in (("half_sine", 0.004), ("rectangular", 0.03), ("sawtooth", 0.011), ("step", None)):
        one = vib.transient(vib.Excitation(omegas, f, 0.03, True), shape, duration, full)
        two = vib.transient(vib.Excitation(omegas, f, 0.03, False), shape, duration, bare)
        assert one.times == two.times and len(one.samples) == len(two.samples) >= len(one.times)
        a = full.history(vib.MOTION, 1, one.samples)
        b = bare.history(vib.MOTION, 1, two.samples)
        assert a == approx(b, rel=1e-7, abs=1e-12)
        assert full.history(vib.STRESS, 0, one.samples) == approx(bare.history(vib.STRESS, 0, two.samples),
                                                                  rel=1e-7, abs=1e-9)
        assert one.step <= (2 * math.pi / omegas[1]) / vib.SAMPLES_PER_PERIOD * 1.0001
        if shape in ("rectangular", "step"):  # two samples where the load jumps: just before and just after
            assert one.sample_time[:2] == [0, 0] and (one.samples[0].load, one.samples[1].load) == (0.0, 1.0)
    # a suddenly applied load: about twice the static displacement (a little less: damping, two modes)
    step = vib.transient(vib.Excitation(omegas, f, 0.0, True), "step", None, full)
    peak = full.peak_over(vib.MOTION, step.samples)
    static = max(full.norms[vib.MOTION][0])
    assert 1.9 < peak.value / static <= 2.0 + 1e-9
    with pytest.raises(ToolError, match="does not move any of the computed modes"):
        vib.transient(vib.Excitation(omegas, [0.0, 0.0], 0.03, True), "step", None, full)


def test_impact_starts_the_modes_with_a_rate_and_no_load():
    modes, omegas, _f, _sd, _ss = _two_modes()
    bare = vib.Shapes(modes.nodes, modes.disp, modes.stress)
    ex = vib.Excitation(omegas, [0.0, 0.0], 0.0, False, velocities=[300.0, 0.0])
    tr = vib.transient(ex, None, None, bare)
    q = [s.a[0] for s in tr.samples]
    assert max(q) == approx(300.0 / omegas[0], rel=1e-3)  # rate / omega: a quarter period after the impact
    assert tr.times[q.index(max(q))] == approx(0.25 / 50.0, rel=0.02)
    assert all(s.a[1] == 0.0 for s in tr.samples) and tr.times[-1] == approx(vib.AFTER_PERIODS / 50.0)


def test_force_on_the_supports_of_one_mass_is_the_transmissibility():
    # one mode that carries all the mass m: shape 1 / sqrt(m), participation sqrt(m)
    m, fn, zeta, acc = 2.0e-3, 80.0, 0.04, 9810.0
    wn = 2 * math.pi * fn
    reach = [[0.0, 0.0, math.sqrt(m)]]

    def expected(r):
        return m * acc * math.sqrt(1 + (2 * zeta * r) ** 2) / math.sqrt((1 - r * r) ** 2 + (2 * zeta * r) ** 2)

    base = vib.Excitation([wn], [-math.sqrt(m) * acc], zeta, True, None, reach, (0.0, 0.0, -m * acc))
    load = vib.Excitation([wn], [m * acc / math.sqrt(m)], zeta, True, None, reach, (0.0, 0.0, m * acc))
    for r in (0.01, 0.6, 1.0, math.sqrt(2.0), 4.0):
        assert vib.harmonic_reaction(r * fn, base) == approx(expected(r), rel=1e-9)
        assert vib.harmonic_reaction(r * fn, load) == approx(expected(r), rel=1e-9)
    assert vib.harmonic_reaction(math.sqrt(2.0) * fn, base) == approx(m * acc)  # the crossover of every damping
    # a long half sine pulse on the base: the supports take mass x acceleration
    shapes = vib.Shapes([1], [array("d", [0, 0, 1.0]), array("d", [0, 0, 1 / math.sqrt(m)])],
                        [array("d", [1.0, 0, 0, 0, 0, 0]), array("d", [5.0, 0, 0, 0, 0, 0])])
    tr = vib.transient(base, "half_sine", 40 / fn, shapes, with_reaction=True)
    assert len(tr.reaction) == len(tr.samples) and max(tr.reaction) == approx(m * acc, rel=0.03)
    assert vib.transient(base, "half_sine", 40 / fn, shapes).reaction == []


def test_sweep_frequencies_are_dense_at_the_resonances():
    freqs = vib.sweep_frequencies(10.0, 1000.0, [104.7, 654.0, 1832.0], 0.02, special=[50.0, 2000.0])
    assert freqs == sorted(freqs) and len(set(freqs)) == len(freqs)
    assert freqs[0] == 10.0 and freqs[-1] == 1000.0 and 50.0 in freqs and 2000.0 not in freqs
    assert 104.7 in freqs and 654.0 in freqs
    assert 104.7 * math.sqrt(1 - 2 * 0.02 ** 2) == approx(min(freqs, key=lambda f: abs(f - 104.66)), rel=1e-9)
    near = [f for f in freqs if abs(f / 104.7 - 1) <= 0.0201]
    assert len(near) >= 9  # the half-power band (+-damping x f) holds several points
    assert not [f for f in freqs if abs(f / 1832.0 - 1) < 0.01]  # a mode outside the range adds none
    # a wide range is spread in ratio, a narrow one evenly
    assert freqs[1] / freqs[0] == approx((1000.0 / 10.0) ** (1.0 / (vib.BASE_POINTS - 1)))
    narrow = vib.sweep_frequencies(100.0, 200.0, [], 0.02)
    assert len(narrow) == vib.BASE_POINTS and narrow[1] - narrow[0] == approx(100.0 / (vib.BASE_POINTS - 1))
    with pytest.raises(ToolError, match="frequency range"):
        vib.sweep_frequencies(100.0, 100.0, [], 0.02)


def test_mode_coverage_and_the_default_range():
    assert vib.modes_cover(3000.0, 2000.0) and not vib.modes_cover(2999.0, 2000.0) and vib.modes_cover(1.0, None)
    text = vib.coverage_warning(1200.0, 2000.0, 10, "the highest frequency of the sweep")
    assert "1200 Hz, mode 10" in text and "1.5 times the highest frequency of the sweep (2000 Hz)" in text
    assert "modes up to 50" in text and "coarser mesh" in vib.coverage_warning(1.0, 2.0, vib.MAX_MODES, "x")
    low, high = vib.default_range([100.0, 400.0, 900.0, 1500.0])
    # from a fifth of the first natural frequency to a quarter above the last mode that the others cover
    assert low == approx(20.0) and high == approx(1.25 * 400.0)
    assert vib.default_range([100.0]) == (approx(20.0), approx(125.0))


def test_thin_keeps_the_peaks_and_csv_has_every_row():
    rows = [{"time_ms": 0.5 * k, "von_mises_mpa": float(k % 7), "note": "x"} for k in range(100)]
    few = vib.thin(rows, [37, 38, 250], 12)
    assert len(few) <= 12 and rows[37] in few and rows[38] in few and few[0] is rows[0] and few[-1] is rows[-1]
    assert vib.thin(rows[:5], [], 12) == rows[:5]
    text = vib.csv_text(["time_ms", "von_mises_mpa"], rows)
    lines = text.splitlines()
    assert lines[0] == "time_ms,von_mises_mpa" and len(lines) == 101 and lines[4] == "1.5,3" and text.endswith("\n")


# ----------------------------------------------------------------------
# the tool's inputs, its registration and the stored result
# ----------------------------------------------------------------------

def test_base_acceleration_is_given_in_g_or_in_si_units():
    size, direction = vt.parse_base({"g": 2, "direction": [0, 0, 5]})
    assert size == approx(2 * 9810.0) and direction == (0.0, 0.0, 1.0)
    assert vt.parse_base({"m_s2": 3.0, "direction": [1, 1, 0]})[0] == approx(3000.0)
    assert vt.parse_base(None) is None and vt.parse_base({}) is None
    with pytest.raises(ToolError, match="as g .* or as m_s2, not both"):
        vt.parse_base({"g": 1, "m_s2": 9.81, "direction": [0, 0, 1]})
    with pytest.raises(ToolError, match="as g .* or as m_s2"):
        vt.parse_base({"direction": [0, 0, 1]})
    with pytest.raises(ToolError, match="needs the direction"):
        vt.parse_base({"g": 1})
    with pytest.raises(ToolError, match="must not be \\[0, 0, 0\\]"):
        vt.parse_base({"g": 1, "direction": [0, 0, 0]})
    with pytest.raises(ToolError, match="must be positive"):
        vt.parse_base({"g": 0, "direction": [0, 0, 1]})


def test_options_of_another_analysis_are_refused_by_name():
    vt.check_options("harmonic", {"frequency_range_hz": [1, 2], "loads": [{}]})
    with pytest.raises(ToolError, match="duration_ms belongs to a shock analysis; leave it out of a harmonic"):
        vt.check_options("harmonic", {"duration_ms": 11})
    with pytest.raises(ToolError, match="height_mm belongs to a drop analysis"):
        vt.check_options("shock", {"height_mm": 500})
    with pytest.raises(ToolError, match="frequencies_hz belongs to a harmonic analysis"):
        vt.check_options("drop", {"frequencies_hz": [50]})
    with pytest.raises(ToolError, match="held by its impact_faces only.*leave out fixed_faces"):
        vt.check_options("drop", {"impact_faces": ["Face1"], "fixed_faces": ["Face2"]})
    assert vt.parse_range({"frequency_range_hz": [10, 500], "frequencies_hz": [50, 25, 50]}) == ((10.0, 500.0),
                                                                                                 [25.0, 50.0])
    assert vt.parse_range({}) == (None, [])
    with pytest.raises(ToolError, match="0 < from < to"):
        vt.parse_range({"frequency_range_hz": [500, 10]})
    with pytest.raises(ToolError, match="at most 8 frequencies"):
        vt.parse_range({"frequencies_hz": list(range(1, 11))})
    with pytest.raises(ToolError, match="must be positive"):
        vt.parse_range({"frequencies_hz": [0]})


def test_registry_entry():
    reg = build_registry()
    tool = reg.get("analyze_vibration")
    assert tool.mutates and not tool.risky and not tool.requires_gui
    props = tool.parameters["properties"]
    assert tool.parameters["required"] == ["object"]
    assert props["analysis"]["enum"] == ["harmonic", "shock", "drop"] and props["analysis"]["default"] == "harmonic"
    assert props["shape"]["enum"] == ["half_sine", "rectangular", "sawtooth", "step"]
    assert set(props["base_acceleration"]["properties"]) == {"g", "m_s2", "direction"}
    # the loads are analyze_stress's
    stress = reg.get("analyze_stress").parameters["properties"]
    assert set(props["loads"]["items"]["properties"]) == set(stress["loads"]["items"]["properties"])
    assert props["mesh"]["enum"] == stress["mesh"]["enum"] and props["mesh"]["default"] == "medium"
    assert props["view"]["enum"] == stress["view"]["enum"]
    assert {"frequency_range_hz", "frequencies_hz", "duration_ms", "impact_faces", "height_mm", "velocity_m_s",
            "damping", "modes", "csv", "overwrite", "supports", "fixed_faces"} <= set(props)
    assert props["damping"]["maximum"] == 0.5 and props["modes"]["maximum"] == vib.MAX_MODES

    from openfillet.agent.toolsets import group_of

    assert group_of("analyze_vibration") == "simulation"


def test_stress_results_returns_the_vibration_result():
    obj, shape = FakeObj(), FakeShape("", 10.0, 20.0, 30.0)
    vt.store_result(obj, shape, {"summary": "shaken", "time_s": {"total": 1.0}, "plot": "p", "csv": "/x.csv",
                                 "stress": {"max_von_mises_mpa": 12.0}})
    assert obj.status[fem_tools.PROP_VIBRATION] == ["Hidden"]
    alone = fem_tools.stored_result(None, obj)
    assert alone["summary"] == "shaken" and alone["stress"] == {"max_von_mises_mpa": 12.0} and not alone["stale"]
    assert "analysed_at" in alone and not {"time_s", "plot", "csv", "fingerprint"} & set(alone)
    # next to a stress analysis it sits under "vibration"
    fem_tools.store_result(obj, shape, {"summary": "static", "time_s": {}})
    both = fem_tools.stored_result(None, obj)
    assert both["summary"] == "static" and both["vibration"]["summary"] == "shaken"
    # a stored result that cannot be read names the tool to run again
    setattr(obj, fem_tools.PROP_VIBRATION, "{not json")
    assert "run analyze_vibration again" in fem_tools.stored_result(None, obj)["vibration"]["error"]


# ----------------------------------------------------------------------
# end to end with the real Gmsh and CalculiX (skipped when they are missing)
# ----------------------------------------------------------------------

@pytest.mark.skipif(not HAVE_SOLVER, reason="gmsh and ccx are not installed")
def test_cantilever_shaken_at_its_tip(box, monkeypatch):  # noqa: F811
    ctx, obj = box(200.0, 10.0, 5.0)
    monkeypatch.setattr(fem_tools, "fingerprint", lambda shape: [1.0])
    zeta = 0.02
    out = vt.analyze(ctx, {"object": "Beam", "fixed_faces": ["Face1"], "material": "S235", "mesh": "coarse",
                           "damping": zeta, "plot": "none",
                           "loads": [{"faces": ["Face2"], "force": 10, "direction": [0, 0, -1]}]})
    res = out.data
    inertia = 10.0 * 5.0 ** 3 / 12
    assert res["static"]["max_displacement_mm"] == approx(10 * 200.0 ** 3 / (3 * 210000.0 * inertia), rel=0.02)
    # mode 1 holds 12 / 1.8751^4 = 97 % of the tip's static deflection: amplified 1 / (2 x damping) at resonance
    assert res["mode"] == 1 and res["frequency_hz"] == approx(104.4, rel=0.02)
    assert res["amplification"]["displacement"] == approx(12 / 1.8751 ** 4 / (2 * zeta), rel=0.03)
    assert "fatigue_check" in " ".join(res["notes"]) and res["safety"]["safety_factor"] < 1
    assert fem_tools.stored_result(None, obj)["frequency_hz"] == res["frequency_hz"]
