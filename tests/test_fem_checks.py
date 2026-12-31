"""Fatigue, fracture of brittle materials, mesh convergence and large deflections for analyze_stress,
without FreeCAD (fem_checks and its hooks in fem and fem_tools)."""

import math

import pytest
from pytest import approx

from openfillet.tools import build_registry, fem, fem_checks, fem_tools
from openfillet.tools import materials as mat
from openfillet.tools.registry import ToolError
from test_fem import HAVE_SOLVER, FakeObj, bar_solution, tet_msh
from test_fem import box  # noqa: F401  (a fixture: a box part without FreeCAD)

S355 = fem.ElasticMaterial("S355", 210000.0, 0.3, 7850.0, 355.0, None, 470.0, None, "steel")
IRON = fem.ElasticMaterial("GJL-250", 110000.0, 0.26, 7200.0, None, None, 250.0, 840.0, "cast iron")


# ----------------------------------------------------------------------
# brittle materials
# ----------------------------------------------------------------------

def test_brittle_criterion_weighs_tension_against_compression():
    # Coulomb-Mohr with a tensile strength of 250 and a compressive strength of 840 MPa
    assert fem_checks.brittle_utilisation([125.0, 50.0, 10.0], 250.0, 840.0) == approx(0.5)  # all tension
    assert fem_checks.brittle_utilisation([-10.0, -50.0, -420.0], 250.0, 840.0) == approx(0.5)  # all compression
    assert fem_checks.brittle_utilisation([100.0, 0.0, -210.0], 250.0, 840.0) == approx(0.4 + 0.25)  # mixed
    # without a compressive strength only tension counts
    assert fem_checks.brittle_utilisation([100.0, 0.0, -900.0], 250.0) == approx(0.4)
    assert fem_checks.brittle_utilisation([-10.0, -50.0, -420.0], 250.0) == 0.0
    node, used = fem_checks.brittle_check({1: [50, 0, 0], 2: [0, 0, -700], 3: [100, 0, 0]}, 250.0, 840.0)
    assert node == 2 and used == approx(700 / 840.0)
    node, used = fem_checks.brittle_check({1: [50, 0, 0], 2: [0, 0, -700], 3: [100, 0, 0]}, 250.0, 840.0, [1, 3])
    assert node == 3 and used == approx(0.4)
    assert "tension only" in fem_checks.brittle_criterion(None) and "Coulomb-Mohr" in fem_checks.brittle_criterion(840)


def test_summary_gives_a_brittle_material_a_safety_factor_against_fracture():
    sol = bar_solution(fixed_peak=False)  # 200 MPa of tension at node 4, 10 MPa elsewhere
    out = fem.summarize(sol, IRON, [1], [0.0, 0.0, -100.0], 1.0, 17.3, 10.0)
    sf = out["safety"]
    assert sf["tensile_strength_mpa"] == 250.0 and sf["compressive_strength_mpa"] == 840.0
    assert sf["safety_factor"] == 1.25 and "yield_strength_mpa" not in sf
    assert sf["governed_by"]["location_mm"] == [0.0, 0.0, 10.0]
    assert sf["governed_by"]["principal_mpa"] == approx([200.0, 0.0, 0.0], abs=1e-9)
    assert "safety factor of 3" in sf["note"] and "warnings" not in out
    # compression is carried far better than tension
    for stress in sol.stress.values():
        stress[0] = -stress[0]
    out = fem.summarize(sol, IRON, [1], [0.0, 0.0, -100.0], 1.0, 17.3, 10.0)
    assert out["safety"]["safety_factor"] == 4.2
    # above the strength it cracks; at a support the value away from it is given too
    sol = bar_solution(fixed_peak=True)
    weak = fem.ElasticMaterial("weak", 110000.0, 0.26, None, None, None, 150.0)
    out = fem.summarize(sol, weak, [1], [0.0, 0.0, -100.0], 1.0, 17.3, 10.0)
    assert out["safety"]["safety_factor"] == 0.75 and out["safety"]["safety_factor_away_from_supports"] == 15.0
    assert any("crack" in w for w in out["warnings"])
    line = fem_tools._summary_line("Part", out)
    assert "safety factor 0.75 against fracture (brittle; tensile strength 150 MPa): the part cracks." in line
    # all compression and no compressive strength: nothing to compare
    for stress in sol.stress.values():
        stress[0] = -abs(stress[0])
    out = fem.summarize(sol, weak, [1], [0.0, 0.0, -100.0], 1.0, 17.3, 10.0)
    assert out["safety"]["safety_factor"] is None and "compressive strength" in out["safety"]["note"]


# ----------------------------------------------------------------------
# fatigue
# ----------------------------------------------------------------------

def test_endurance_limit_follows_the_material_family():
    # steel: half the tensile strength, times Shigley's surface factor 4.51 Sut^-0.265 for a machined surface
    # and 0.897 for 90 % reliability
    line = fem_checks.fatigue_strength("steel", 470.0, 355.0)
    assert line.endurance_mpa == approx(0.5 * 470 * 4.51 * 470 ** -0.265 * 0.897)
    assert line.knee == 1e6 and line.limit and "machined" in line.basis and "0.5 x tensile strength 470" in line.basis
    assert "0.897 for 90 % reliability" in line.basis
    mean = dict(surface="polished", reliability="50")  # the polished specimen's mean strength
    assert fem_checks.fatigue_strength("steel", 470.0, 355.0, **mean).endurance_mpa == approx(235.0)
    assert fem_checks.fatigue_strength("steel", 470.0, 355.0, surface="polished",
                                       reliability="99").endurance_mpa == approx(235.0 * 0.814)
    assert fem_checks.surface_factor("hot_rolled", 470.0) == approx(57.7 * 470 ** -0.718)
    assert fem_checks.surface_factor("ground", 100.0) == 1.0  # never above 1
    # high-strength steel: capped at 700 MPa
    strong = fem_checks.fatigue_strength("steel", 1800.0, 1500.0, **mean)
    assert strong.endurance_mpa == 700.0 and "capped" in strong.basis
    assert strong.low_fraction < 0.9  # and weaker at 1000 cycles than 0.9 of its tensile strength
    # aluminium has no endurance limit: a fatigue strength at 5e8 cycles, 130 MPa at most
    alu = fem_checks.fatigue_strength("aluminium", 310.0, 276.0, **mean)
    assert alu.endurance_mpa == approx(124.0) and alu.knee == 5e8 and not alu.limit
    assert fem_checks.fatigue_strength("aluminium", 572.0, 503.0, **mean).endurance_mpa == 130.0
    # the material table's alloys have measured values instead
    measured = fem_checks.fatigue_strength("aluminium", 310.0, 276.0, key="al-6061-t6", **mean)
    assert measured.endurance_mpa == 96.5 and "rotating-beam tests" in measured.basis
    # cast iron: no surface factor (its graphite flakes are worse than any finish)
    iron = fem_checks.fatigue_strength("cast iron", 250.0, None, surface="forged", reliability="50")
    assert iron.endurance_mpa == approx(100.0) and "no surface factor" in iron.basis
    # a given endurance limit, and a further reduction
    given = fem_checks.fatigue_strength("steel", 470.0, 355.0, endurance_mpa=200.0, factor=0.8, **mean)
    assert given.endurance_mpa == approx(160.0) and "given endurance limit 200" in given.basis
    assert "0.8" in given.basis
    with pytest.raises(ToolError, match="surface is one of"):
        fem_checks.fatigue_strength("steel", 470.0, 355.0, surface="as_forged")
    with pytest.raises(ToolError, match="reliability is one of"):
        fem_checks.fatigue_strength("steel", 470.0, 355.0, reliability="80")


def test_both_fatigue_tools_agree_on_a_material():
    """analyze_stress's fatigue option and fatigue_check use the same material data: the same endurance
    limit of the part, and the same safety factor and life for the same stress."""
    from openfillet.tools import fatigue as hand
    from openfillet.tools.bolt_calc import TENSILE

    checked = 0
    for m in mat.MATERIALS:
        if m.tensile_strength_mpa is not None:
            assert m.tensile_strength_mpa == TENSILE[m.key], m.name  # one tensile strength per material
        if m.category not in fem_checks.FATIGUE_RULES:
            continue
        stress = min(120.0, 0.5 * m.tensile_strength_mpa)  # within reach of the weak ones (pure aluminium, copper)
        for surface, reliability, cycles in (("machined", "90", None), ("hot_rolled", "99", 2e5)):
            asked = {"material": m.name, "stress_max_mpa": stress, "stress_ratio": 0.0, "surface": surface,
                     "reliability": reliability}
            if cycles:
                asked["cycles"] = cycles
            theirs = hand.fatigue_check(asked)
            line = fem_checks.fatigue_strength(m.category, m.tensile_strength_mpa, m.yield_strength_mpa,
                                               surface=surface, reliability=reliability, key=m.key)
            assert round(line.endurance_mpa, 1) == theirs["endurance_limit"]["part_mpa"], m.name
            point = fem_checks.fatigue_point(stress, 0.0, line, cycles)
            assert round(point["safety_factor"], 2) == theirs["safety_factor"], m.name
            if theirs["infinite_life"]:
                assert point.get("unlimited_life"), m.name
            elif "life_cycles_more_than" in point:  # lives are not extrapolated beyond a billion cycles here
                assert theirs["life_cycles"] > fem_checks.MAX_LIFE, m.name
            else:
                assert point["life_cycles"] == approx(theirs["life_cycles"], rel=0.01), m.name
            checked += 1
    assert checked >= 90


def test_fatigue_needs_values_it_cannot_guess():
    with pytest.raises(ToolError, match="endurance_limit_mpa.*plastics"):
        fem_checks.fatigue_strength("plastic", None, 60.0)
    with pytest.raises(ToolError, match="no tensile strength"):
        fem_checks.fatigue_strength("steel", None, 355.0)
    with pytest.raises(ToolError, match="factor"):
        fem_checks.fatigue_strength("steel", 470.0, 355.0, factor=1.5)
    with pytest.raises(ToolError, match="tensile or yield strength"):
        fem_checks.fatigue_strength("", None, None, endurance_mpa=20.0)
    # a plastic with its endurance limit from a data sheet: the yield strength bounds the mean stress
    pla = fem_checks.fatigue_strength("plastic", None, 60.0, endurance_mpa=15.0, surface="machined",
                                      reliability="50")
    assert pla.endurance_mpa == 15.0 and pla.mean_bound_mpa == 60.0 and "Soderberg" in pla.method
    assert "no surface factor" in pla.basis
    assert pla.exponent is None and pla.life(10.0) == math.inf and pla.life(20.0) is None


def test_sn_line_runs_from_a_thousand_cycles_to_the_endurance_limit():
    line = fem_checks.FatigueStrength(315.0, 1e6, True, 630.0, 630.0, "")
    assert line.at(1e3) == approx(0.9 * 630) and line.at(1e6) == approx(315.0) and line.at(1e9) == 315.0
    assert line.at(None) == 315.0 and line.at(10) == approx(567.0)
    # Shigley eq. 6-14/6-15 with f = 0.9: a = (f Sut)^2 / Se, b = -log10(f Sut / Se) / 3
    a, b = (0.9 * 630) ** 2 / 315.0, -math.log10(0.9 * 630 / 315.0) / 3.0
    assert line.exponent == approx(b) and line.at(1e4) == approx(a * 1e4 ** b)
    assert line.life(385.0) == approx((385.0 / a) ** (1 / b))
    assert line.life(line.at(2e5)) == approx(2e5)
    assert line.life(300.0) == math.inf and line.life(600.0) == 1e3 and line.life(0.0) == math.inf
    # without an endurance limit (aluminium) the line keeps falling past its last point
    alu = fem_checks.FatigueStrength(93.0, 5e8, False, 310.0, 310.0, "")
    assert alu.at(5e9) < 93.0 and alu.life(90.0) > 5e8


def test_goodman_line_and_the_stress_cycle():
    assert fem_checks.cycle_of(200.0, -1.0) == (200.0, 0.0)
    assert fem_checks.cycle_of(200.0, 0.0) == (100.0, 100.0)
    assert fem_checks.cycle_of(-200.0, 0.5) == (50.0, -150.0)
    # sigma_a / Se + sigma_m / Sut = 1 / n
    assert fem_checks.utilisation(100.0, 100.0, 200.0, 400.0) == approx(0.75)
    assert fem_checks.utilisation(100.0, -100.0, 200.0, 400.0) == approx(0.5)  # a compressive mean is ignored
    assert fem_checks.reversed_equivalent(100.0, 100.0, 400.0) == approx(100 / 0.75)
    assert fem_checks.reversed_equivalent(100.0, -50.0, 400.0) == 100.0
    assert fem_checks.reversed_equivalent(100.0, 400.0, 400.0) == math.inf
    for ratio, words in ((-1, "fully reversed"), (0, "applied and removed"), (0.5, "50 % and 100 %"),
                         (-0.5, "50 % of it reversed")):
        assert words in fem_checks.load_text(ratio)


def test_fatigue_check_finds_the_point_that_fails_first():
    line = fem_checks.FatigueStrength(200.0, 1e6, True, 400.0, 400.0, "")
    # fully reversed: the largest stress, whatever its sign
    node, point = fem_checks.fatigue_check({1: 100.0, 2: -150.0, 3: 120.0}, -1.0, line)
    assert node == 2 and point["stress_amplitude_mpa"] == 150.0 and point["safety_factor"] == approx(200 / 150.0)
    assert point["unlimited_life"] is True
    # applied and removed: a tensile mean stress makes the smaller tension worse than the larger compression
    node, point = fem_checks.fatigue_check({1: 100.0, 2: -150.0, 3: 120.0}, 0.0, line)
    assert node == 3 and point["mean_stress_mpa"] == 60.0
    assert point["safety_factor"] == approx(1 / (60 / 200.0 + 60 / 400.0))
    # a finite life, and a target number of cycles raises the strength
    node, point = fem_checks.fatigue_check({1: 300.0}, -1.0, line)
    assert point["safety_factor"] == approx(200 / 300.0) and point["life_cycles"] == approx(line.life(300.0))
    assert "does not have an unlimited life: it fails by fatigue after about" in fem_checks.fatigue_verdict(
        point, line, None)
    node, point = fem_checks.fatigue_check({1: 300.0}, -1.0, line, cycles=2000.0)
    assert point["safety_factor"] == approx(line.at(2000.0) / 300.0) and point["safety_factor"] > 1
    assert "2,000 cycles" in fem_checks.fatigue_verdict(point, line, 2000.0)
    assert fem_checks.fatigue_check({1: 300.0}, -1.0, line, nodes=[])[0] is None
    with pytest.raises(ToolError, match="stress_ratio"):
        fem_checks.fatigue_check({1: 300.0}, 1.0, line)


def test_fatigue_verdicts():
    line = fem_checks.FatigueStrength(200.0, 1e6, True, 400.0, 400.0, "")
    assert fem_checks.fatigue_verdict({"safety_factor": 2.0}, line, None) == \
        "holds for an unlimited life with a margin of 2 on stress"
    assert "less than the usual margin of 1.5" in fem_checks.fatigue_verdict({"safety_factor": 1.2}, line, 1e5)
    assert fem_checks.fatigue_verdict({"safety_factor": 0.5, "life_cycles": 1000.0}, line, 1e5) == \
        "does not last 100,000 cycles: it fails by fatigue after fewer than 1,000 cycles"
    assert fem_checks.fatigue_verdict({"safety_factor": 0.9, "life_cycles": 219000.0}, line, 1e6) == \
        "does not last 1 million cycles: it fails by fatigue after about 220,000 cycles"
    alu = fem_checks.FatigueStrength(93.0, 5e8, False, 310.0, 310.0, "")
    assert "500 million cycles" in fem_checks.fatigue_verdict({"safety_factor": 2.0}, alu, None)
    assert fem_checks.fatigue_verdict({"safety_factor": None}, line, None) == "no cyclic stress: no fatigue"
    assert fem_checks.cycles_text(2.5e9) == "2.5 billion" and fem_checks.cycles_text(20000) == "20,000"


def test_fatigue_summary_of_a_static_result():
    sol = bar_solution(fixed_peak=True)  # 200 MPa at node 1 on the fixed face, 10 MPa elsewhere
    near = fem.near_supports(sol.mesh, [1], 1.0, 17.3)
    assert near(1) and not near(4)
    out = fem.fatigue_summary(sol, S355, {"stress_ratio": 0.0, "cycles": 1e5, "surface": "polished",
                                          "reliability": "50"}, near, 1.0, 17.3)
    assert out["endurance_limit_mpa"] == 235.0 and out["cycles"] == 1e5 and "Goodman" in out["method"]
    line = fem_checks.fatigue_strength("steel", 470.0, 355.0, surface="polished", reliability="50")
    assert out["fatigue_strength_mpa"] == fem.sig(line.at(1e5))
    assert out["stress_amplitude_mpa"] == 100.0 and out["mean_stress_mpa"] == 100.0
    assert out["safety_factor"] == fem.sig(1 / (100 / line.at(1e5) + 100 / 470.0), 3)
    assert out["at_support"] is True and out["location_mm"] == [0.0, 0.0, 0.0]
    away = out["away_from_supports"]
    assert away["stress_amplitude_mpa"] == 5.0 and away["unlimited_life"] is True and away["safety_factor"] > 20
    assert "applied and removed" in out["load"] and out["notes"]
    line_text = fem_tools._summary_line("Part", {
        "stress": {"max_von_mises_mpa": 200.0}, "displacement": {"max_displacement_mm": 0.5},
        "safety": {"safety_factor": 1.78, "yield_strength_mpa": 355.0}, "fatigue": out})
    assert "Fatigue: " + out["verdict"] in line_text and "away from the supports it holds" in line_text
    # a brittle material is judged by its largest principal stress
    sol.stress[1] = [0.0, 0.0, -200.0, 0.0, 0.0, 0.0]
    sol.von_mises[1] = 200.0
    assert fem.signed_stress(sol, brittle=False)[1] == -200.0 and fem.signed_stress(sol, brittle=True)[1] == -200.0
    out = fem.fatigue_summary(sol, IRON, {"stress_ratio": -1.0}, near, 1.0, 17.3)
    assert out["endurance_limit_mpa"] == 89.7 and any("principal stress" in n for n in out["notes"])
    assert out["safety_factor"] == 0.449 and isinstance(out["life_cycles"], int)


def test_fatigue_inputs_are_checked_before_anything_is_solved():
    with pytest.raises(ToolError, match="give stress_ratio"):
        fem_tools.parse_fatigue({"cycles": 1e6}, S355)
    with pytest.raises(ToolError, match="give stress_ratio"):
        fem_tools.parse_fatigue({}, S355)  # an empty request is not "no fatigue check"
    with pytest.raises(ToolError, match="from -1"):
        fem_tools.parse_fatigue({"stress_ratio": 1.0}, S355)
    with pytest.raises(ToolError, match="at least 1"):
        fem_tools.parse_fatigue({"stress_ratio": 0, "cycles": 0.5}, S355)
    pla = fem.ElasticMaterial("PLA", 3600.0, 0.36, 1240.0, 60.0, None, None, None, "plastic")
    with pytest.raises(ToolError, match="endurance_limit_mpa"):
        fem_tools.parse_fatigue({"stress_ratio": 0}, pla)
    assert fem_tools.parse_fatigue({"stress_ratio": 0, "endurance_limit_mpa": 12}, pla) == {
        "stress_ratio": 0.0, "endurance_limit_mpa": 12}
    assert fem_tools.parse_fatigue(None, S355) is None
    assert fem_tools.parse_fatigue({"stress_ratio": -1, "cycles": 2e6, "surface": "ground", "factor": 0.9}, S355) == {
        "stress_ratio": -1.0, "cycles": 2e6, "surface": "ground", "factor": 0.9}


# ----------------------------------------------------------------------
# materials
# ----------------------------------------------------------------------

def test_tensile_strengths_in_the_material_table():
    for m in mat.MATERIALS:
        if m.tensile_strength_mpa is not None:
            assert m.yield_strength_mpa is None or m.tensile_strength_mpa >= m.yield_strength_mpa, m.name
        if m.category in fem_checks.FATIGUE_RULES:
            assert m.tensile_strength_mpa, m.name  # every metal the fatigue check can estimate
    iron = mat.BY_KEY["cast-iron-gjl-250"]
    assert iron.tensile_strength_mpa == 250 and iron.compressive_strength_mpa == 840 and not iron.yield_strength_mpa
    assert iron.properties()["tensile_strength_mpa"] == 250
    assert set(fem_checks.FATIGUE_RULES) <= {m.category for m in mat.MATERIALS}


def test_material_strengths_reach_the_analysis():
    m, info = fem_tools.elastic_material(None, FakeObj(material=("Grey cast iron EN-GJL-250", 7200.0)), {})
    assert (m.yield_strength_mpa, m.tensile_strength_mpa, m.compressive_strength_mpa) == (None, 250, 840)
    assert m.category == "cast iron" and info["tensile_strength_mpa"] == 250
    # a ductile material's tensile strength is listed only with a fatigue check
    m, info = fem_tools.elastic_material(None, FakeObj(), {"material": "S355"})
    assert m.tensile_strength_mpa == 470 and m.category == "steel" and "tensile_strength_mpa" not in info
    _, info = fem_tools.elastic_material(None, FakeObj(), {"material": "S355", "fatigue": {"stress_ratio": 0}})
    assert info["tensile_strength_mpa"] == 470
    m, _ = fem_tools.elastic_material(None, FakeObj(), {"youngs_modulus_gpa": 70, "tensile_strength_mpa": 40,
                                                         "compressive_strength_mpa": 300})
    assert (m.tensile_strength_mpa, m.compressive_strength_mpa, m.category) == (40, 300, "")
    with pytest.raises(ToolError, match="below the yield strength"):
        fem_tools.elastic_material(None, FakeObj(), {"material": "S355", "tensile_strength_mpa": 300})


# ----------------------------------------------------------------------
# mesh convergence
# ----------------------------------------------------------------------

def test_convergence_verdicts():
    out = fem_checks.convergence(100.0, 102.0, 1.0, 1.001, 1.5, False)
    assert out["converged"] is True and out["stress_change_percent"] == 2.0
    assert out["displacement_change_percent"] == 0.1 and out["compared"] == "peak stress"
    assert out["verdict"].startswith("converged: with elements 1.5 times smaller the peak stress rose by 2.0 %")
    out = fem_checks.convergence(100.0, 90.0, 1.0, 1.0, 1.5, True)
    assert out["converged"] is False and out["verdict"].startswith("nearly converged")
    assert out["compared"] == "peak stress away from the supports" and "fell by 10.0 %" in out["verdict"]
    out = fem_checks.convergence(100.0, 140.0, 1.0, 1.0, 1.5, False)
    assert out["converged"] is False and out["verdict"].startswith("not converged") and "singularity" in out["verdict"]
    assert fem_checks.convergence(0.0, 0.0, 0.0, 0.0, 1.5, False)["verdict"].startswith("not checked")
    out = fem_checks.convergence(100.0, 99.99, 1.0, 0.9999, 1.5, False)
    assert str(out["stress_change_percent"]) == "0.0" and str(out["displacement_change_percent"]) == "0.0"
    assert "changed by less than 0.1 %" in out["verdict"]


def _two_triangles(inside):
    """Two boundary triangles on faces 1 and 2 sharing the edge from the origin along y: a floor (z = 0,
    solid below) and a wall at x = 0 that rises from it (an inside corner) or drops from it (an outside one)."""
    z = 1.0 if inside else -1.0
    nodes = {1: (0.0, 0.0, 0.0), 2: (1.0, 0.0, 0.0), 3: (0.0, 1.0, 0.0), 4: (0.0, 0.0, z),
             5: (0.5, 0.0, 0.0), 6: (0.5, 0.5, 0.0), 7: (0.0, 0.5, 0.0), 8: (0.0, 0.5, z / 2), 9: (0.0, 0.0, z / 2)}
    wall = (1, 3, 4, 7, 8, 9) if inside else (1, 4, 3, 9, 8, 7)  # outward normal +x, or -x
    return fem.Mesh(nodes=nodes, tris=[(1, 2, 3, 5, 6, 7), wall], tri_face=[1, 2])


def test_sharp_inside_edges_are_found_on_the_mesh():
    inside = fem.sharp_inside_edges(_two_triangles(True))
    assert inside == {1: (1, 2), 3: (1, 2), 7: (1, 2)}  # the edge's two corners and its mid-side node
    assert fem.sharp_inside_edges(_two_triangles(False)) == {}  # an outside edge
    assert fem.sharp_inside_edges(fem.read_msh(tet_msh())) == {}  # a tetrahedron has outside edges only
    # two triangles of one face, and faces that meet almost smoothly (a fillet), do not count
    mesh = _two_triangles(True)
    mesh.tri_face = [1, 1]
    assert fem.sharp_inside_edges(mesh) == {}
    assert fem.sharp_inside_edges(_two_triangles(True), min_angle=120.0) == {}


def test_summary_flags_a_peak_at_a_sharp_inside_corner():
    sol = bar_solution(fixed_peak=False)  # the peak is at node 4
    steel = fem.ElasticMaterial("S235", 210000.0, 0.3, 7850.0, 235.0)
    out = fem.summarize(sol, steel, [1], [0.0, 0.0, -100.0], 1.0, 17.3, 10.0)
    assert "at_sharp_corner" not in out["stress"] and "warnings" not in out
    original = fem.sharp_inside_edges
    fem.sharp_inside_edges = lambda mesh: {4: (2, 3)}
    try:
        out = fem.summarize(sol, steel, [1], [0.0, 0.0, -100.0], 1.0, 17.3, 10.0)
    finally:
        fem.sharp_inside_edges = original
    assert out["stress"]["at_sharp_corner"] == ["Face2", "Face3"]
    assert any("sharp inside corner between Face2 and Face3" in w and "fillet" in w for w in out["warnings"])
    assert "(at a sharp inside corner: the value depends on the mesh)" in fem_tools._summary_line("Part", out)
    # the convergence check does not trust two meshes that happen to agree there
    checked = fem_checks.at_sharp_corner(fem_checks.convergence(100.0, 102.0, 1.0, 1.0, 1.5, False),
                                         out["stress"]["at_sharp_corner"])
    assert checked["converged"] is False and checked["stress_change_percent"] == 2.0
    assert "sharp inside corner between Face2 and Face3" in checked["verdict"] and "2.0 %" in checked["verdict"]


def test_peaks_for_the_convergence_check():
    vm = {1: 200.0, 2: 50.0, 3: 80.0}
    disp = {1: [0.0, 0.0, 0.0], 2: [3.0, 4.0, 0.0], 3: [0.0, 0.0, 1.0]}
    out = fem_checks.peaks(vm, disp, lambda n: n == 1)
    assert out == {"stress": 200.0, "at_support": True, "stress_away": 80.0, "displacement": 5.0}
    assert fem_checks.peaks(vm, disp, lambda n: True)["stress_away"] is None
    assert fem_checks.peaks(vm, disp, lambda n: False)["at_support"] is False


def test_check_limits_are_those_of_the_next_finer_mesh():
    limits = fem_tools.check_limits(fem.FINENESS["coarse"])
    assert limits.name == "coarse" and limits.max_nodes == fem.FINENESS["medium"].max_nodes
    assert limits.solve_timeout == fem.FINENESS["medium"].solve_timeout
    assert fem_tools.check_limits(fem.FINENESS["fine"]).max_nodes == fem.FINENESS["fine"].max_nodes


# ----------------------------------------------------------------------
# large deflections
# ----------------------------------------------------------------------

def test_large_deflection_step_in_the_solver_input():
    mesh = fem.read_msh(tet_msh())
    steel = fem.ElasticMaterial("S235", 210000.0, 0.3, 7850.0, 235.0)
    forces, _ = fem.nodal_loads(mesh, [fem.Load([2], force=100.0, direction=(0, 0, -1))])
    fixed = fem.support_nodes(mesh, [fem.Support([1], {1: 0.0, 2: 0.0, 3: 0.0})])
    linear = fem.ccx_input(mesh, steel, fixed, forces)
    assert "*STEP\n*STATIC\n*BOUNDARY" in linear and "NLGEOM" not in linear
    deck = fem.ccx_input(mesh, steel, fixed, forces, nonlinear=True)
    assert "*STEP, NLGEOM, INC=400\n*STATIC\n0.1,1.,1e-5,1.\n*BOUNDARY" in deck
    assert deck.replace("*STEP, NLGEOM, INC=400\n*STATIC\n0.1,1.,1e-5,1.", "*STEP\n*STATIC") == linear
    # the general input (sliding supports, a temperature change) takes it too; buckling stays linear
    sliding = [fem.Support([1], {3: 0.0}, kind="sliding")]
    general = fem.ccx_input(mesh, steel, fixed, forces, supports=sliding, nonlinear=True)
    assert "*STEP, NLGEOM, INC=400\n*STATIC\n0.1,1.,1e-5,1.\n*BOUNDARY" in general
    assert "*STEP\n*STATIC\n*BOUNDARY" in fem.ccx_input(mesh, steel, fixed, forces, supports=sliding)
    assert "*STEP\n*BUCKLE" in fem.ccx_input(mesh, steel, fixed, forces, buckling=4, nonlinear=True)


def test_a_large_deflection_run_that_gives_way_says_so():
    with pytest.raises(fem.ProgramError, match="did not converge.*analysis='buckling'"):
        fem.check_ccx_output(" *ERROR: increment size smaller than minimum\n best solution and residuals are in "
                             "the frd file\n")
    fem.check_ccx_output(" Convergence; the increment size is increased\n Job finished\n")


def test_large_deflection_result_drops_the_small_deformation_warning():
    sol = bar_solution(fixed_peak=False)
    sol.displacement[4] = [0.0, 0.0, -6.0]
    soft = fem.ElasticMaterial("x", 1000.0, 0.3)
    out = fem.summarize(sol, soft, [1], [0.0, 0.0, -100.0], 1.0, 17.3, 10.0)
    assert any("large_deflection=true" in w for w in out["warnings"])
    out = fem.summarize(sol, soft, [1], [0.0, 0.0, -100.0], 1.0, 17.3, 10.0, nonlinear=True)
    assert not any("deflects a lot" in w for w in out.get("warnings", []))
    line = fem_tools._summary_line("Part", dict(out, large_deflection=True,
                                                convergence={"verdict": "converged: with elements ..."}))
    assert line.endswith("Large deflections included. Mesh: converged.")


# ----------------------------------------------------------------------
# the tool
# ----------------------------------------------------------------------

def test_registry_entries_for_the_checks():
    props = build_registry().get("analyze_stress").parameters["properties"]
    assert {"fatigue", "check_convergence", "large_deflection", "tensile_strength_mpa",
            "compressive_strength_mpa"} <= set(props)
    fatigue = props["fatigue"]
    assert fatigue["required"] == ["stress_ratio"] and fatigue["description"]
    assert set(fatigue["properties"]) == {"stress_ratio", "cycles", "surface", "reliability",
                                          "endurance_limit_mpa", "factor"}
    assert fatigue["properties"]["reliability"]["enum"] == list(fem_checks.RELIABILITIES)
    assert fatigue["properties"]["surface"]["enum"] == list(fem_checks.SURFACES)
    assert props["check_convergence"]["default"] is False and props["large_deflection"]["default"] is False


@pytest.mark.skipif(not HAVE_SOLVER, reason="gmsh and ccx are not installed")
def test_checks_end_to_end_without_freecad(box):  # noqa: F811
    ctx, obj = box()  # a 100 x 10 x 10 mm cantilever
    args = {"object": "Beam", "fixed_faces": ["Face1"], "material": "S355", "mesh": "coarse", "plot": "none",
            "loads": [{"faces": ["Face2"], "force": 250, "direction": [0, 0, -1]}]}
    out = fem_tools.analyze(ctx, dict(args, fatigue={"stress_ratio": -1, "cycles": 1e5}, check_convergence=True,
                                      large_deflection=True)).data
    assert out["large_deflection"] is True and out["displacement"]["max_displacement_mm"] == approx(0.476, rel=0.05)
    fatigue = out["fatigue"]
    away = fatigue.get("away_from_supports", fatigue)
    assert away["stress_amplitude_mpa"] == approx(150.0, rel=0.1) and away["mean_stress_mpa"] == 0
    assert fatigue["cycles"] == 1e5 and fatigue["fatigue_strength_mpa"] > fatigue["endurance_limit_mpa"]
    conv = out["convergence"]
    assert conv["compared"] == "peak stress away from the supports" and conv["converged"] is True
    assert conv["coarser_mesh"]["nodes"] < out["mesh"]["nodes"]
    assert conv["compared_stress_mpa"] == approx(conv["coarser_mesh"]["compared_stress_mpa"], rel=0.05)
    assert abs(conv["displacement_change_percent"]) < 1
    stored = fem_tools.stored_result(ctx, obj)
    assert stored["fatigue"]["verdict"] == fatigue["verdict"] and stored["convergence"]["converged"] is True
    # a brittle material given by its strengths
    out = fem_tools.analyze(ctx, dict(args, material=None, youngs_modulus_gpa=110, poisson_ratio=0.26,
                                      tensile_strength_mpa=250, compressive_strength_mpa=840)).data
    assert out["safety"]["safety_factor_away_from_supports"] == approx(250 / 150.0, rel=0.1)
    for extra, message in (({"analysis": "modal", "check_convergence": True}, "belongs to a static"),
                           ({"fatigue": {"cycles": 10}}, "give stress_ratio")):
        with pytest.raises(ToolError, match=message):
            fem_tools.analyze(ctx, dict(args, **extra))
