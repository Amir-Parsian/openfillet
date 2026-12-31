"""Yielding in analyze_stress without FreeCAD or the solver: the hardening curve, the deck's loading and
unloading steps, the load-deflection curve read from CalculiX's output and the summary."""

import sys

import pytest
from pytest import approx

from openfillet.tools import fem, fem_plastic
from openfillet.tools.registry import ToolError

from test_fem import tet_msh


def tet_mesh():
    return fem.read_msh(tet_msh())

E = 210000.0


def test_default_model_is_a_nominal_plateau_from_the_yield_strength():
    m = fem_plastic.plastic_model({}, E, 235.0, 360.0)
    assert m.points[0] == (235.0, 0.0) and m.yield_mpa == 235.0
    stress, strain = m.points[1]
    assert strain == 1.0 and stress == approx(235.0 + E * 1e-4 / (1 - 1e-4))  # d stress / d plastic strain
    assert "no strain hardening" in m.description and m.collapse_stiffness == 0.02
    assert m.lines()[0] == "*PLASTIC" and m.lines()[1] == "235,0"
    with pytest.raises(ToolError, match="needs the material's yield strength"):
        fem_plastic.plastic_model({}, E, None, 250.0)


def test_tangent_modulus_gives_linear_hardening_up_to_the_tensile_strength():
    m = fem_plastic.plastic_model({"tangent_modulus_gpa": 2.1}, E, 235.0)
    hardening = E * 2100.0 / (E - 2100.0)
    assert m.points[1] == approx((235.0 + hardening, 1.0))
    assert m.flow_stress(0.0) == 235.0 and m.flow_stress(0.03) == approx(235.0 + 0.03 * hardening)
    assert m.collapse_stiffness == approx(0.2 * 0.01)  # a bar that yields through is still 1 % as stiff
    capped = fem_plastic.plastic_model({"tangent_modulus_gpa": 2.1}, E, 235.0, 360.0)
    assert capped.points[1] == approx((360.0, 125.0 / hardening)) and "flat from the tensile strength" in capped.description
    assert capped.flow_stress(0.5) == 360.0
    for bad in (-1, 210, 500):
        with pytest.raises(ToolError, match="tangent_modulus_gpa must be"):
            fem_plastic.plastic_model({"tangent_modulus_gpa": bad}, E, 235.0)


def test_hardening_curve_is_checked():
    m = fem_plastic.plastic_model({"curve": [[235, 0], [335, 0.05], [400, 0.2]]}, E, None)
    assert m.yield_mpa == 235 and m.flow_stress(0.025) == approx(285.0) and m.flow_stress(0.9) == 400
    assert "3 points" in m.description
    softest = (400 - 335) / 0.15
    assert m.collapse_stiffness == approx(0.2 * softest / (softest + E))
    flat = fem_plastic.plastic_model({"curve": [[235, 0], [300, 0.1], [300, 0.3]]}, E, None)
    assert flat.points[2][0] > 300 and flat.collapse_stiffness == 0.02  # a flat end: perfectly plastic there
    for curve, message in (([[235, 0]], "at least two points"), ([[235, 0.002], [300, 0.1]], "plastic strain of 0"),
                           ([[235, 0], [300, 0]], "must increase"), ([[235, 0], [200, 0.1]], "must not fall"),
                           ([[235, 0], [300, 12]], "fractions"), ("x", "list of"), ([[-5, 0], [10, 0.1]], "positive")):
        with pytest.raises(ToolError, match=message):
            fem_plastic.plastic_model({"curve": curve}, E, 235.0)
    with pytest.raises(ToolError, match="not both"):
        fem_plastic.plastic_model({"curve": [[235, 0], [300, 0.1]], "tangent_modulus_gpa": 2}, E, 235.0)


def test_nodal_stresses_are_kept_on_the_hardening_curve():
    m = fem_plastic.plastic_model({"tangent_modulus_gpa": 2.1}, E, 235.0)
    limited = m.limit({1: 100.0, 2: 290.0, 3: 400.0}, {2: 0.0, 3: 0.01})
    assert limited[1] == 100.0 and limited[2] == 235.0 and limited[3] == approx(m.flow_stress(0.01))


def test_deck_loads_in_increments_and_unloads_in_a_second_step():
    mesh = tet_mesh()
    material = fem.ElasticMaterial("S235", E, 0.3, 7850, 235.0)
    step = fem_plastic.PlasticStep(fem_plastic.plastic_model({}, E, 235.0))
    forces = {5: [0.0, 0.0, -10.0]}
    deck = fem.ccx_input(mesh, material, mesh.face_nodes([1]), forces, plastic=step)
    lines = deck.splitlines()
    assert lines[lines.index("*ELASTIC") + 2] == "*PLASTIC" and lines[lines.index("*PLASTIC") + 1] == "235,0"
    first = lines.index("*STEP, INC=400")
    assert lines[first + 1:first + 3] == ["*STATIC", "0.05,1.,1e-05,0.1"]
    assert "*EL FILE, FREQUENCY=1000000" in lines and lines[lines.index("*EL FILE, FREQUENCY=1000000") + 1] == "S,PEEQ"
    assert deck.count("*STEP") == 2 and deck.count("*END STEP") == 2
    second = lines.index("*STEP, INC=400", first + 1)
    unload = lines[second:]
    assert unload[3] == "*BOUNDARY, OP=NEW" and "*CLOAD, OP=NEW" in unload
    assert not any(ln.startswith("5,3") for ln in unload)  # the force is gone
    assert [ln for ln in unload if ln.startswith("NS1_")] == ["NS1_1,1,1,0.", "NS1_2,2,2,0.", "NS1_3,3,3,0."]
    # large deflections go with it, and a run just below a collapse has no unloading step
    both = fem.ccx_input(mesh, material, mesh.face_nodes([1]), forces, nonlinear=True,
                         plastic=fem_plastic.PlasticStep(step.model, unload=False))
    assert "*STEP, NLGEOM, INC=400" in both and both.count("*STEP") == 1


def test_moved_faces_are_let_go_when_unloading():
    mesh = tet_mesh()
    material = fem.ElasticMaterial("S235", E, 0.3, 7850, 235.0)
    supports = [fem.Support([1], {1: 0.0, 2: 0.0, 3: 0.0}), fem.Support([2], {3: -2.0, 1: 0.0}, "displacement")]
    deck = fem.ccx_input(mesh, material, [], {}, supports=supports,
                         plastic=fem_plastic.PlasticStep(fem_plastic.plastic_model({}, E, 235.0)))
    loading, unloading = deck.split("*END STEP")[:2]
    assert ",3,3,-2" in loading and ",3,3,-2" not in unloading
    assert "NS2_1,1,1,0." in unloading  # the direction it was held in stays held


CCX_OUTPUT = """
 increment 1 attempt 1
 increment size= 5.000000e-02
 sum of previous increments=0.000000e+00
 actual step time=5.000000e-02
 actual total time=5.000000e-02

 iteration 1

 largest increment of disp= 7.000000e-02
 largest correction to disp= 7.000000e-02 in node 30 and dof 3

 No convergence

 iteration 2

 largest increment of disp= 8.000000e-02
 largest correction to disp= 1.795438e-12 in node 5 and dof 3

 Convergence; the increment size is increased to 7.500000e-02

 increment 2 attempt 1
 increment size= 1.000000e-01
 actual total time=1.500000e-01

 iteration 1

 largest increment of disp= 1.600000e-01

 Convergence
%s
"""


def _increment(number, time, disp, verdict=" Convergence"):
    return (" increment %d attempt 1\n actual total time=%e\n\n iteration 1\n\n largest increment of disp= %e\n\n%s\n"
            % (number, time, disp, verdict))


def test_load_curve_adds_up_the_converged_increments():
    curve = fem_plastic.load_curve(CCX_OUTPUT % _increment(3, 0.25, 0.9, " Divergence; the increment size is decreased"))
    # the increment that diverged does not count
    assert [x for point in curve.points for x in point] == approx([0.05, 0.08, 0.15, 0.24])
    assert curve.collapsed_at is None
    out = fem_plastic.assess(curve, [(1, 1, True, 0.05, 0.05), (1, 2, True, 0.15, 0.15), (1, 3, False, 0.15, 0.15)],
                             finished=False)
    assert out.collapsed and out.carried == approx(0.15) and "no equilibrium" in out.reason
    assert not fem_plastic.assess(curve, [], finished=True).collapsed


def test_collapse_is_where_the_deflection_runs_away():
    later = _increment(3, 0.25, 0.4) + _increment(4, 0.35, 50.0) + _increment(5, 0.45, 9000.0)
    curve = fem_plastic.load_curve(CCX_OUTPUT % later)
    # 0.4 per 0.1 is 2.5 times softer than the elastic 1.6: yielding, not a collapse; 50 per 0.1 is 300 times
    assert curve.collapsed_at == approx(0.25) and curve.points[-1] == approx((0.25, 0.64))
    out = fem_plastic.assess(curve, [], finished=False)
    assert out.collapsed and out.carried == approx(0.25) and "2 %" in out.reason
    assert fem_plastic.safe_factor(out.carried) == approx(0.245)
    # a material that hardens may get that soft without collapsing
    hard = fem_plastic.load_curve(CCX_OUTPUT % later, collapse_stiffness=0.002)
    assert hard.collapsed_at == approx(0.35)
    # the unloading step (time 1 to 2) is not part of the curve
    done = fem_plastic.load_curve(CCX_OUTPUT % (_increment(3, 1.0, 1.4) + _increment(1, 1.5, 700.0)))
    assert done.collapsed_at is None and done.points[-1][0] == 1.0


def test_feed_says_when_to_stop_the_solver():
    curve = fem_plastic.LoadCurve()
    text = CCX_OUTPUT % (_increment(3, 0.25, 0.4) + _increment(4, 0.35, 50.0))
    stops = [curve.feed(line) for line in text.splitlines()]
    assert stops.count(True) == 1 and stops[-1] is False and stops.index(True) == len(stops) - 2


def test_read_sta_and_the_loading_part_of_the_dat_file():
    sta = """SUMMARY OF JOB INFORMATION
  STEP      INC     ATT  ITRS     TOT TIME     STEP TIME      INC TIME
     1          9     1     7  0.900000E+00  0.900000E+00  0.100000E+00
     1         10     1U    4  0.900000E+00  0.900000E+00  0.100000E+00
     2          1     1     2  0.150000E+01  0.500000E+00  0.500000E+00
"""
    assert fem_plastic.read_sta(sta) == [(1, 9, True, 0.9, 0.9), (1, 10, False, 0.9, 0.9), (2, 1, True, 1.5, 0.5)]
    dat = " S T E P       1\n total force\n 1 2 3\n\n                        S T E P       2\n total force\n 0 0 0\n"
    assert fem.read_reaction_list(fem_plastic.loading_part(dat)) == [[1.0, 2.0, 3.0]]
    assert fem_plastic.loading_part("no steps") == "no steps"


def test_summary_and_verdicts():
    model = fem_plastic.plastic_model({}, E, 235.0)
    where = {"location_mm": [1.0, 2.0, 3.0], "faces": ["Face6"]}
    held = fem_plastic.summary(model, fem_plastic.Outcome(), {1: 0.0, 2: 0.0004}, where, 0.052, 0.0102,
                               {"location_mm": [100.0, 0.0, 0.0]}, 46.6)
    assert held["yields"] and held["max_plastic_strain_percent"] == 0.04 and held["faces"] == ["Face6"]
    assert held["yielded_volume_percent"] == 5.2 and held["permanent_set_mm"] == 0.0102
    assert held["verdict"] == ("holds the loads but yields locally (plastic strain up to 0.04 %) and stays bent by "
                               "0.0102 mm after unloading")
    elastic = fem_plastic.summary(model, fem_plastic.Outcome(), {1: 0.0}, where, 0.0, 0.0, None, 0.0)
    assert not elastic["yields"] and "location_mm" not in elastic and elastic["verdict"].startswith("stays elastic")
    gone = fem_plastic.summary(model, fem_plastic.Outcome(0.8, True, "the deflection runs away"), {1: 0.004}, where,
                               0.16, None, None, None)
    assert gone["collapses"] and gone["collapse_load_percent"] == 80.0 and gone["shown_at_load_percent"] == 78.4
    assert "collapses plastically at about 80 % of the loads" in gone["verdict"] and "permanent_set_mm" not in gone
    torn = fem_plastic.summary(model, fem_plastic.Outcome(), {1: 0.08}, where, 0.9, 2.0, None, 10.0, "could not")
    assert "yields heavily" in torn["verdict"] and any("may tear" in n for n in torn["notes"])
    assert torn["unloading"] == "could not"
    assert fem_plastic.yielded_share({1: 0.01, 2: 0.0}, {1: 1.0, 2: 3.0}) == 0.25
    assert fem_plastic.percent(0.000292) == 0.0292 and fem_plastic.percent(0.0) == 0.0


@pytest.mark.skipif(sys.platform == "win32", reason="uses a shell script as the program")
def test_run_watched_stops_the_program_when_told(tmp_path):
    script = tmp_path / "slow.py"
    script.write_text("import sys, time\nfor i in range(200):\n    print('line', i, flush=True)\n    time.sleep(0.05)\n")
    seen = []

    def watch(line):
        seen.append(line.strip())
        return line.strip() == "line 3"

    out, took, stopped = fem.run_watched([sys.executable, str(script)], str(tmp_path), 30, "the program", watch)
    assert stopped and took < 8 and "line 3" in out and "line 150" not in out
    out, _took, stopped = fem.run_watched([sys.executable, "-c", "print('done')"], str(tmp_path), 30, "x", lambda ln: False)
    assert not stopped and out.strip() == "done"
    with pytest.raises(ToolError, match="took longer than 1 seconds"):
        fem.run_watched([sys.executable, str(script)], str(tmp_path), 1, "the program", lambda ln: False)
    with pytest.raises(ToolError, match="could not start"):
        fem.run_watched([str(tmp_path / "missing")], str(tmp_path), 5, "the program", lambda ln: False)
