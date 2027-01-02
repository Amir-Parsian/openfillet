"""The redesign loop (tools/redesign.py) on a cantilever worked out by hand instead of a solver."""

import math

import pytest

from openfillet.tools import redesign
from openfillet.tools import requirements as rq
from openfillet.tools.redesign import Trial, Variable, improve

LENGTH, FORCE, YIELD, E, DENSITY = 100.0, 200.0, 276.0, 69000.0, 0.0027


def beam(limits, log=None, fine_factor=1.0, rib=1.0, broken=lambda v: "", side=0.0):
    """An engine: a flat bar held at one end and loaded at the other."""

    def evaluate(values, on, fine):
        if log is not None:
            log.append((dict(values), on, fine))
        t, w = values["thickness"], values.get("width", 20.0)
        error = broken(values)
        if error:
            return Trial(values, on, error=error)
        gain = rib if "Rib" in on else 1.0
        stress = 6 * FORCE * LENGTH / (w * t ** 2) / gain * (fine_factor if fine else 1.0)
        found = {
            "min_safety_factor": YIELD / stress,
            "max_deflection_mm": 4 * FORCE * LENGTH ** 3 / (E * w * t ** 3) / gain,
            "max_mass_g": DENSITY * LENGTH * w * t * (1.1 if "Rib" in on else 1.0),
        }
        rows = [rq.limit_row(k, k, rq.LIMITS[k][0], limits[k], found[k], "", "yours", "requirements") for k in limits
                if k in found]
        if side:
            sf = YIELD / (stress + 6 * side * LENGTH / (t * w ** 2))
            rows.append(rq.limit_row("side", "side", "min", 2.0, sf, "", "assumed", "assumptions"))
        return Trial(values, on, rows=rows, mass=found["max_mass_g"])

    return evaluate


def test_a_thin_bar_gets_as_thick_as_it_has_to_be_and_no_thicker():
    limits = {"min_safety_factor": 2.0, "max_deflection_mm": 1.0}
    needed = max(math.sqrt(2 * 6 * FORCE * LENGTH / (20 * YIELD)), (4 * FORCE * LENGTH ** 3 / (E * 20)) ** (1 / 3.0))
    kept = []
    out = improve([Variable("thickness", 4.0, 2.0, 20.0)], beam(limits), keep=kept.append)
    assert out.reason == "passed" and out.confirmed and out.best.passed
    assert needed <= out.best.values["thickness"] < needed * 1.06
    assert kept and kept[-1] is out.best and len(out.trials) <= 10
    # every step that was kept came closer
    short = [redesign.shortfall(t) for t in [out.start] + kept]
    assert short == sorted(short, reverse=True)


def test_two_dimensions_under_a_mass_limit():
    limits = {"min_safety_factor": 2.0, "max_deflection_mm": 1.0, "max_mass_g": 50.0}
    out = improve([Variable("thickness", 4.0, 2.0, 20.0), Variable("width", 20.0, 10.0, 40.0, 0.5)], beam(limits))
    assert out.reason == "passed", redesign.account(out, [Variable("thickness", 4, 2, 20), Variable("width", 20, 10, 40)])
    assert out.best.values["thickness"] > 8 and out.best.mass <= 50.0


def test_a_part_that_passes_is_left_alone():
    log = []
    out = improve([Variable("thickness", 12.0, 2.0, 20.0)], beam({"min_safety_factor": 2.0}, log))
    assert out.reason == "passed" and out.best is out.start
    assert [fine for _v, _on, fine in log] == [False, True]


def test_lighten_takes_off_what_is_not_needed():
    out = improve([Variable("thickness", 15.0, 2.0, 20.0)], beam({"min_safety_factor": 2.0}), lighten=True)
    needed = math.sqrt(2 * 6 * FORCE * LENGTH / (20 * YIELD))
    assert out.reason == "passed" and out.confirmed
    assert needed <= out.best.values["thickness"] <= needed * 1.05


def test_no_progress_when_the_ranges_are_too_narrow():
    limits = {"min_safety_factor": 2.0}
    asked = dict(limits)
    out = improve([Variable("thickness", 4.0, 3.0, 5.0)], beam(limits))
    assert out.reason == "no progress" and not out.confirmed and not out.best.passed
    assert out.best.values["thickness"] == pytest.approx(5.0)  # the closest there is
    assert limits == asked and out.best.rows[0]["limit"] == 2.0


def test_requirements_that_contradict_each_other():
    limits = {"min_safety_factor": 2.0, "max_mass_g": 10.0}
    out = improve([Variable("thickness", 4.0, 1.0, 30.0)], beam(limits), max_trials=15)
    assert out.reason in ("no progress", "step limit") and not out.best.passed


def test_a_feature_is_switched_on_when_the_dimensions_do_not_get_there():
    limits = {"min_safety_factor": 2.0}
    out = improve([Variable("thickness", 4.0, 3.0, 5.0)], beam(limits, rib=3.5), switches=["Rib"])
    assert out.reason == "passed" and out.best.on == ("Rib",)
    # a feature that brings nothing is not kept
    out = improve([Variable("thickness", 4.0, 3.0, 5.0)], beam(limits, rib=0.9), switches=["Rib"])
    assert out.reason == "no progress" and out.best.on == ()
    # features alone, no dimension
    out = improve([], lambda v, on, fine: beam(limits, rib=20.0)({"thickness": 4.0}, on, fine), switches=["Rib"])
    assert out.reason == "passed" and out.best.on == ("Rib",)
    out = improve([], lambda v, on, fine: beam(limits)({"thickness": 4.0}, on, fine))
    assert out.reason == "no progress" and len(out.trials) == 1


def test_a_finer_mesh_that_disagrees_sends_it_back_to_work():
    out = improve([Variable("thickness", 4.0, 2.0, 20.0)], beam({"min_safety_factor": 2.0}, fine_factor=1.2))
    assert out.reason == "passed" and out.confirmed
    assert all(r["status"] == rq.PASS for r in out.best.fine_rows)
    assert out.best.values["thickness"] >= math.sqrt(1.2 * 2 * 6 * FORCE * LENGTH / (20 * YIELD))


def test_a_lighter_part_the_finer_mesh_does_not_confirm_is_not_the_answer():
    out = improve([Variable("thickness", 15.0, 2.0, 20.0)], beam({"min_safety_factor": 2.0}, fine_factor=1.2), lighten=True)
    assert out.reason == "passed" and out.confirmed
    assert all(r["status"] == rq.PASS for r in out.best.fine_rows)


def test_limits_on_trials_and_time():
    limits = {"min_safety_factor": 2.0, "max_mass_g": 20.0}
    out = improve([Variable("thickness", 4.0, 1.0, 30.0)], beam(limits), max_trials=3)
    assert out.reason in ("step limit", "no progress") and len(out.trials) <= 4
    left = [5]

    def halt():
        left[0] -= 1
        return "" if left[0] > 0 else "time limit"

    out = improve([Variable("thickness", 4.0, 2.0, 20.0)], beam({"min_safety_factor": 2.0}), halt=halt)
    assert out.reason in ("time limit", "passed")


def test_a_trial_that_does_not_build_is_not_kept():
    variables = [Variable("thickness", 4.0, 2.0, 20.0), Variable("width", 20.0, 10.0, 60.0, 0.5)]
    out = improve(variables, beam({"min_safety_factor": 2.0}, broken=lambda v: "no solid" if v["thickness"] > 6 else ""))
    assert out.reason == "passed" and out.best.values["thickness"] <= 6
    assert all(not t.kept for t in out.trials if t.error)
    assert any("does not work: no solid" in line["result"] for line in redesign.account(out, variables))


def test_the_users_own_requirements_come_before_the_assumed_cases():
    # both cannot be met within the range: the own one is, the assumed one is as close as it gets
    limits = {"min_safety_factor": 2.0, "max_mass_g": 52.0}
    out = improve([Variable("thickness", 4.0, 2.0, 20.0)], beam(limits, side=800.0), max_trials=25)
    assert not out.best.passed
    assert all(r["status"] == rq.PASS for r in out.best.rows if r["group"] == "requirements")


def test_account_says_what_was_tried():
    variables = [Variable("thickness", 4.0, 2.0, 20.0)]
    out = improve(variables, beam({"min_safety_factor": 2.0}))
    lines = redesign.account(out, variables)
    assert lines[0]["what"] == "as it was" and "not met" in lines[0]["result"]
    assert lines[-1]["result"] == "everything passes" and lines[-1]["kept"]


def test_values_stay_on_the_grid_and_in_range():
    v = Variable("t", 4.0, 2.05, 20.0, 0.1)
    assert v.snap(2.0) == pytest.approx(2.1) and v.snap(7.333) == pytest.approx(7.3) and v.snap(50) == 20.0
    assert v.text(7.3) == "t 7.3 mm"
