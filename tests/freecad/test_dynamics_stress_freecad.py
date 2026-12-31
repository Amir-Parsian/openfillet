"""From a motion simulation to a stress analysis, against a real FreeCAD with Gmsh and CalculiX: the loads
simulate_dynamics reports for a moving part (loads_on) go into analyze_stress as they come, and the
free part's acceleration there (inertia relief) is the one the simulation had."""

import math

import pytest

from test_dynamics_couplings_freecad import G, STEEL, pendulum, solver  # noqa: F401 (fixtures)


@pytest.fixture
def programs(App):
    from openfillet.tools import fem_tools

    try:
        fem_tools.find_programs(App)
    except Exception:
        pytest.skip("gmsh and ccx are not installed")


def stress_of(run, out):
    """analyze_stress with the simulation's arguments unchanged: only the material and the mesh are added."""
    args = out["analyze_stress_arguments"]
    assert args["inertia_relief"] is True and all(load["faces"] for load in args["loads"])
    return run("analyze_stress", material="S235", mesh="coarse", **args)


def test_a_swinging_arm_at_the_bottom_of_its_swing(App, doc, run, pendulum, programs):  # noqa: F811
    m, d, k2 = pendulum["mass"], pendulum["reach"], pendulum["about"]
    out = run("simulate_dynamics", gravity=[0, -G, 0], density=STEEL, duration=0.25, steps=50, loads_on=pendulum["arm"])
    loads = out["part_loads"]
    assert loads["balance"]["balanced"] is True
    res = stress_of(run, out)
    relief = res["inertia_relief"]
    # the same part: its mass and centre of mass from the mesh are the simulation's from the solid
    assert relief["mass_kg"] == pytest.approx(loads["mass_kg"], rel=5e-3)
    assert relief["centre_of_mass_mm"] == pytest.approx(loads["centre_of_mass_mm"], abs=0.05)
    # the same motion: the hinge's pull, the weight and the spin give the arm the acceleration it had in the
    # simulation, towards the hinge (w^2 d), and no angular acceleration at the bottom of the swing
    spin2 = 2 * G * 1000 * d / k2
    towards = spin2 * d * 1e-3
    assert relief["acceleration_m_s2"] == pytest.approx(loads["acceleration_m_s2"], abs=0.02 * towards)
    assert relief["acceleration_m_s2"] == pytest.approx([-towards, 0, 0], abs=0.02 * towards)
    turning = [math.radians(v) for v in loads["angular_acceleration_deg_s2"]]
    assert relief["angular_acceleration_rad_s2"] == pytest.approx(turning, abs=0.03 * spin2)
    assert relief["restraint_reaction_percent"] < 0.1
    # and a stress to match: the hinge carries m (g + w^2 d) on a 5 mm thick arm with 3 mm beside the bore on
    # each side, so the mean stress there is that force over 2 x 3 x 5 mm^2, and the peak at the bore above it
    force = m * (G + towards)
    mean = force / 30.0
    assert mean < res["stress"]["max_von_mises_mpa"] < 12 * mean
    assert res["supports"] == ["none: a free part, its inertia balances the loads (inertia relief)"]
    assert any("rotation" in line for line in res["loads"]) and any("gravity" in line for line in res["loads"])


def test_a_swinging_arm_at_the_moment_of_release(App, doc, run, pendulum, programs):  # noqa: F811
    d, k2 = pendulum["reach"], pendulum["about"]
    out = run("simulate_dynamics", gravity=[0, -G, 0], density=STEEL, duration=0.05, steps=10, loads_on="Arm", loads_at=0)
    loads = out["part_loads"]
    res = stress_of(run, out)
    relief = res["inertia_relief"]
    # released level, the arm starts to fall about the hinge: its centre of mass at g d^2 / k^2, turning at g d / k^2
    assert relief["acceleration_m_s2"] == pytest.approx(loads["acceleration_m_s2"], abs=0.02 * G)
    assert relief["acceleration_m_s2"] == pytest.approx([0, -G * d * d / k2, 0], abs=0.02 * G)
    turning = -G * 1000 * d / k2
    assert relief["angular_acceleration_rad_s2"] == pytest.approx([0, 0, turning], abs=0.02 * abs(turning))
    assert math.radians(loads["angular_acceleration_deg_s2"][2]) == pytest.approx(turning, rel=5e-3)
    assert relief["restraint_reaction_percent"] < 0.1
    assert "rotation" not in out["analyze_stress_arguments"]
    assert res["stress"]["max_von_mises_mpa"] > 0
