"""analyze_stress with plasticity on real FreeCAD parts, against hand calculations: a bar pulled beyond
yield, a cantilever that yields, stays bent and collapses, and a hook pushed by a set amount. Needs
Gmsh and CalculiX like test_fem_freecad."""

import json
import math

from pytest import approx

from test_fem_freecad import needs_solver, part, plane_at

E = 210000.0
YIELD = 235.0
I_BAR = 10 * 10 ** 3 / 12.0  # 10 x 10 mm section


def analyze(run, **args):
    res = run.raw("analyze_stress", **args)
    assert not res.is_error, res.text
    return json.loads(res.text), [b for b in res.content if getattr(b, "media_type", "").startswith("image/")]


def bar(doc, length=100.0):
    import Part

    return part(doc, "Bar", Part.makeBox(length, 10, 10))


def uniaxial(b, length):
    """Supports that hold a bar without stopping it getting thinner: the stress is the same everywhere."""
    return [{"faces": [plane_at(b, "x", 0)], "fix": ["x"]}, {"faces": [plane_at(b, "y", 0)], "fix": ["y"]},
            {"faces": [plane_at(b, "z", 0)], "fix": ["z"]}]


@needs_solver
def test_bar_pulled_beyond_yield_hardens_and_stays_longer(run, doc):
    b = bar(doc, 50.0)
    tangent = 2100.0  # E / 100
    r, _ = analyze(run, object="Bar", supports=uniaxial(b, 50.0), material="S235", mesh="coarse",
                   plasticity=True, tangent_modulus_gpa=tangent / 1000.0,
                   loads=[{"faces": [plane_at(b, "x", 50)], "force": 30000, "direction": [1, 0, 0]}])
    sigma = 30000 / 100.0  # 300 MPa, 65 MPa beyond yield
    hardening = E * tangent / (E - tangent)
    plastic = (sigma - YIELD) / hardening  # 3.06 %
    p = r["plasticity"]
    assert p["yields"] and not p.get("collapses")
    assert p["max_plastic_strain_percent"] == approx(plastic * 100, rel=0.02)
    assert p["yielded_volume_percent"] == approx(100, abs=0.5)
    assert r["stress"]["max_von_mises_mpa"] == approx(sigma, rel=0.01)
    # it gets longer by the elastic and the plastic strain, and thinner by Poisson's ratio and half the plastic strain
    thinner = (0.3 * sigma / E + 0.5 * plastic) * 10
    longer = (sigma / E + plastic) * 50
    assert r["displacement"]["max_displacement_mm"] == approx(math.sqrt(longer ** 2 + 2 * thinner ** 2), rel=0.02)
    # unloaded, the plastic strain stays
    assert p["permanent_set_mm"] == approx(math.sqrt((plastic * 50) ** 2 + 2 * (0.5 * plastic * 10) ** 2), rel=0.02)
    assert p["residual_stress_mpa"] < 2
    assert "linear hardening with a tangent modulus of 2.1 GPa" in r["material"]["plasticity"]
    assert "stays bent by" in p["verdict"] and "With yielding: it holds the loads but yields" in r["summary"]
    assert r["reaction_force_n"] == approx([-30000, 0, 0], abs=1)


@needs_solver
def test_a_load_below_yield_stays_elastic(run, doc):
    b = bar(doc)
    args = dict(object="Bar", fixed_faces=[plane_at(b, "x", 0)], material="S235", mesh="coarse",
                loads=[{"faces": [plane_at(b, "x", 100)], "force": 150, "direction": [0, 0, -1]}])
    linear, _ = analyze(run, **args)
    r, _ = analyze(run, plasticity=True, **args)
    p = r["plasticity"]
    assert not p["yields"] and p["max_plastic_strain_percent"] == 0
    assert p["permanent_set_mm"] < 1e-6 and p["verdict"].startswith("stays elastic")
    assert r["displacement"]["max_displacement_mm"] == approx(linear["displacement"]["max_displacement_mm"], rel=1e-3)
    assert r["stress"]["max_von_mises_mpa"] == approx(linear["stress"]["max_von_mises_mpa"], rel=1e-3)


@needs_solver
def test_cantilever_yields_and_keeps_a_permanent_set(run, doc):
    b = bar(doc)
    r, images = analyze(run, object="Bar", fixed_faces=[plane_at(b, "x", 0)], material="S235", mesh="coarse",
                        plasticity=True, plot="plastic_strain",
                        loads=[{"faces": [plane_at(b, "x", 100)], "force": 500, "direction": [0, 0, -1]}])
    p = r["plasticity"]
    # first yield at M c / I = 235 MPa is at 392 N, the plastic moment at 588 N: 500 N yields the root's skin
    assert p["yields"] and not p.get("collapses")
    assert 0 < p["max_plastic_strain_percent"] < 0.5
    assert p["location_mm"][0] < 10  # at the root
    assert 0 < p["yielded_volume_percent"] < 10
    elastic = 500 * 100 ** 3 / (3 * E * I_BAR)
    assert elastic < r["displacement"]["max_displacement_mm"] < 1.15 * elastic
    assert 0 < p["permanent_set_mm"] < 0.1 * elastic
    assert p["permanent_set_at"]["location_mm"][0] > 90  # the tip stays down
    assert p["residual_stress_mpa"] > 10
    assert r["reaction_force_n"] == approx([0, 0, 500], abs=0.5)
    assert len(images) == 1 and "plastic_strain plot" in r["plot"]
    assert not any("Linear results above yield" in w for w in r.get("warnings", []))
    stored = run("stress_results", object="Bar")
    assert stored["plasticity"]["max_plastic_strain_percent"] == p["max_plastic_strain_percent"]


@needs_solver
def test_cantilever_collapses_at_its_plastic_moment(run, doc):
    b = bar(doc)
    r, _ = analyze(run, object="Bar", fixed_faces=[plane_at(b, "x", 0)], material="S235", mesh="coarse",
                   plasticity=True, loads=[{"faces": [plane_at(b, "x", 100)], "force": 800, "direction": [0, 0, -1]}])
    p = r["plasticity"]
    hinge = YIELD * 10 * 10 ** 2 / 4.0 / 100.0  # the plastic moment over the length: 588 N by beam theory
    assert p["collapses"] and p["yields"]
    # the clamp holds the root's cross-section, which carries a little more than a free plastic hinge
    assert hinge <= p["collapse_load_percent"] / 100.0 * 800 <= 1.2 * hinge
    assert p["shown_at_load_percent"] == approx(p["collapse_load_percent"] * 0.98, abs=0.1)
    assert "collapses plastically at about" in p["verdict"] and "permanent_set_mm" not in p
    shown = p["shown_at_load_percent"] / 100.0 * 800
    assert r["reaction_force_n"] == approx([0, 0, shown], abs=1)
    assert r["applied_force_n"] == approx([0, 0, -shown], abs=1)
    assert "just before it gives way" in r["summary"]
    assert any("those at %g %% of the loads listed" % p["shown_at_load_percent"] in n for n in r["notes"])


@needs_solver
def test_a_tip_pushed_down_springs_back_part_of_the_way(run, doc):
    b = bar(doc)
    tip = plane_at(b, "x", 100)
    r, _ = analyze(run, object="Bar", fixed_faces=[plane_at(b, "x", 0)], material="S235", mesh="coarse",
                   plasticity=True, displacements=[{"faces": [tip], "z": -3.0}])
    p = r["plasticity"]
    assert p["yields"] and not p.get("collapses")
    rows = {row["support"]: row["force_n"] for row in r["support_reactions_n"]}
    force = [v for k, v in rows.items() if "moved" in k][0][2]
    hinge = YIELD * 10 * 10 ** 2 / 4.0 / 100.0
    assert hinge <= -force <= 1.25 * hinge  # pushing further does not take more force than the hinge carries
    stiffness = 3 * E * I_BAR / 100 ** 3
    assert p["permanent_set_mm"] == approx(3.0 + force / stiffness, rel=0.15)  # it springs back elastically


def test_plasticity_is_checked_before_anything_is_meshed(run, doc):
    b = bar(doc)
    args = dict(object="Bar", fixed_faces=[plane_at(b, "x", 0)], mesh="coarse",
                loads=[{"faces": [plane_at(b, "x", 100)], "force": 500, "direction": [0, 0, -1]}])
    for extra, message in (
            (dict(material="EN-GJL-250", plasticity=True), "needs the material's yield strength"),
            (dict(material="S235", plasticity=True, analysis="buckling"), "belongs to a static analysis"),
            (dict(material="S235", plasticity=True, check_convergence=True), "does not go with check_convergence"),
            (dict(material="S235", plasticity=True, fatigue={"stress_ratio": 0}), "does not go with fatigue"),
            (dict(material="S235", plasticity=True, temperature_change=50), "does not go with temperatures"),
            (dict(material="S235", tangent_modulus_gpa=300), "below Young's modulus"),
            (dict(material="S235", hardening_curve=[[235, 0.01], [300, 0.1]]), "plastic strain of 0"),
            (dict(material="S235", hardening_curve=[[235, 0], [300, 15]]), "fractions"),
            (dict(material="S235", plot="plastic_strain"), "needs plasticity=true")):
        res = run.raw("analyze_stress", **dict(args, **extra))
        assert res.is_error and message in res.text, res.text


@needs_solver
def test_plasticity_does_not_take_the_temperatures_of_a_heat_analysis(run, doc):
    b = bar(doc)
    left, right = plane_at(b, "x", 0), plane_at(b, "x", 100)
    res = run.raw("analyze_heat", object="Bar", material="S235", mesh="coarse", plot="none",
                  temperatures=[{"faces": [left], "temperature": 20}, {"faces": [right], "temperature": 120}])
    assert not res.is_error, res.text
    res = run.raw("analyze_stress", object="Bar", material="S235", mesh="coarse", plot="none", fixed_faces=[left],
                  heat_analysis=True, plasticity=True)
    assert res.is_error and "plasticity does not go with temperatures, temperature_change and heat_analysis" \
        in res.text, res.text


@needs_solver
def test_a_hardening_curve_from_a_data_sheet(run, doc):
    b = bar(doc, 50.0)
    r, _ = analyze(run, object="Bar", supports=uniaxial(b, 50.0), material="S235", mesh="coarse",
                   hardening_curve=[[235, 0], [335, 0.05], [400, 0.2]],
                   loads=[{"faces": [plane_at(b, "x", 50)], "force": 28500, "direction": [1, 0, 0]}])
    p = r["plasticity"]
    assert p["max_plastic_strain_percent"] == approx(2.5, rel=0.02)  # 285 MPa is half way up the first segment
    assert "hardening curve with 3 points" in r["material"]["plasticity"]
