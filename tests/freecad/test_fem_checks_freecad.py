"""Fatigue, brittle materials, mesh convergence and large deflections of analyze_stress on real FreeCAD
parts (needs Gmsh and CalculiX, like test_fem_freecad.py)."""

import pytest
from pytest import approx

from openfillet.tools import fem_checks
from test_fem_freecad import analyze, needs_solver, part, plane_at

pytestmark = needs_solver


def test_large_deflection_matches_the_elastica(run, doc):
    """A slender cantilever with F L^2 / (E I) = 1: the exact (elastica) tip deflection is 0.3017 L down and
    0.0564 L back, where the linear solution says L / 3 down and nothing back (Mattiasson 1981)."""
    import Part

    part(doc, "Strip", Part.makeBox(100, 2, 2))
    e, inertia = 2000.0, 2 * 2 ** 3 / 12.0
    force = e * inertia / 100 ** 2
    args = dict(object="Strip", fixed_faces=["Face1"], mesh="coarse", plot="none", youngs_modulus_gpa=e / 1000.0,
                poisson_ratio=0.3, loads=[{"faces": ["Face2"], "force": force, "direction": [0, 0, -1]}],
                report_faces=["Face2"])
    r, _ = analyze(run, **args)
    assert r["displacement"]["vector_mm"][2] == approx(-100 / 3.0, rel=0.02)
    assert any("large_deflection=true" in w for w in r["warnings"]) and "large_deflection" not in r
    r, _ = analyze(run, large_deflection=True, **args)
    assert r["large_deflection"] is True and "Large deflections included." in r["summary"]
    assert not any("deflects a lot" in w for w in r.get("warnings", []))
    assert any("buckling" in n for n in r["notes"])
    # the tip face's corner nodes sit 1 mm off the axis of a section turned by 26 degrees
    assert r["displacement"]["vector_mm"][2] == approx(-30.17, abs=0.7)
    assert r["displacement"]["vector_mm"][0] == approx(-5.64, abs=0.7)
    assert r["reaction_force_n"] == approx([0, 0, force], abs=1e-4) and r["equilibrium_error_percent"] < 0.1
    assert run("stress_results", object="Strip")["large_deflection"] is True


def test_fatigue_of_a_steel_cantilever(run, doc):
    import Part

    part(doc, "Beam", Part.makeBox(100, 10, 10))
    run("set_material", objects=["Beam"], material="S355")
    load = [{"faces": ["Face2"], "force": 250, "direction": [0, 0, -1]}]
    r, _ = analyze(run, object="Beam", fixed_faces=["Face1"], mesh="coarse", plot="none", loads=load,
                   fatigue={"stress_ratio": 0, "cycles": 1e6})
    f = r["fatigue"]
    line = fem_checks.fatigue_strength("steel", 470.0, 355.0)
    assert f["endurance_limit_mpa"] == approx(line.endurance_mpa, rel=1e-3) and "machined" in f["endurance_limit_from"]
    assert "applied and removed" in f["load"] and f["cycles"] == 1e6
    # the root's bending stress M c / I = 150 MPa goes on and off: amplitude and mean are half of it each
    away = f["away_from_supports"] if f.get("at_support") else f
    assert away["stress_amplitude_mpa"] == approx(75.0, rel=0.1) == away["mean_stress_mpa"]
    goodman = 1 / (away["stress_amplitude_mpa"] / line.endurance_mpa + away["mean_stress_mpa"] / 470.0)
    assert away["safety_factor"] == approx(goodman, rel=0.01) and away["safety_factor"] > 1.5
    assert away["unlimited_life"] is True and "holds for 1 million cycles" in away["verdict"]
    assert "Fatigue: " in r["summary"] and r["material"]["tensile_strength_mpa"] == 470
    # fully reversed and heavier: a finite life on the S-N line
    r, _ = analyze(run, object="Beam", fixed_faces=["Face1"], mesh="coarse", plot="none",
                   loads=[{"faces": ["Face2"], "force": 400, "direction": [0, 0, -1]}],
                   fatigue={"stress_ratio": -1, "surface": "hot_rolled"})
    f = r["fatigue"]
    away = f["away_from_supports"] if f.get("at_support") else f
    assert away["mean_stress_mpa"] == 0 and away["safety_factor"] < 1
    rough = fem_checks.fatigue_strength("steel", 470.0, 355.0, surface="hot_rolled")
    assert away["life_cycles"] == approx(rough.life(away["stress_amplitude_mpa"]), rel=0.06)  # two figures
    assert "does not have an unlimited life" in away["verdict"]
    assert run("stress_results", object="Beam")["fatigue"]["endurance_limit_mpa"] == f["endurance_limit_mpa"]


def test_fatigue_agrees_with_fatigue_check_on_the_same_result(run, doc, App):
    """The fatigue option looks at every point, fatigue_check at the largest stress of the stored result:
    where that peak is in tension and away from the supports they are the same check."""
    import Part

    plate = part(doc, "Plate", Part.makeBox(100, 40, 5).cut(Part.makeCylinder(5, 5, App.Vector(50, 20, 0))))
    run("set_material", objects=["Plate"], material="aluminium 6061")
    for force, surface in ((6000, "machined"), (9000, "ground")):
        r, _ = analyze(run, object="Plate", fixed_faces=[plane_at(plate, "x", 0)], mesh="coarse", plot="none",
                       loads=[{"faces": [plane_at(plate, "x", 100)], "force": force, "direction": [1, 0, 0]}],
                       fatigue={"stress_ratio": 0.1, "surface": surface})
        f = r["fatigue"]
        assert not f.get("at_support") and "rotating-beam tests of 6061-T6" in f["endurance_limit_from"]
        hand = run("fatigue_check", object="Plate", stress_ratio=0.1, surface=surface)
        assert hand["from_analysis"]["max_von_mises_mpa"] == r["stress"]["max_von_mises_mpa"]
        assert hand["endurance_limit"]["part_mpa"] == approx(f["endurance_limit_mpa"], rel=1e-3)
        assert hand["safety_factor"] == approx(f["safety_factor"], abs=0.006)
        assert hand["alternating_stress_mpa"] == approx(f["stress_amplitude_mpa"], rel=1e-3)
        if hand["life_cycles"] and hand["life_cycles"] < 1e9:
            assert f["life_cycles"] == approx(hand["life_cycles"], rel=0.06)  # two figures here, three there


def test_cast_iron_gets_a_safety_factor_against_fracture(run, doc):
    """A bar in pure tension (symmetry planes on three sides): 50 MPa against a tensile strength of 250."""
    import Part

    part(doc, "Bar", Part.makeBox(50, 10, 10))
    run("set_material", objects=["Bar"], material="grey cast iron")
    bar = doc.getObject("Bar")
    sym = [plane_at(bar, "x", 0), plane_at(bar, "y", 0), plane_at(bar, "z", 0)]
    pull = [{"faces": [plane_at(bar, "x", 50)], "force": 5000, "direction": [1, 0, 0]}]
    r, images = analyze(run, object="Bar", symmetry_faces=sym, mesh="coarse", loads=pull)
    sf = r["safety"]
    assert sf["safety_factor"] == approx(5.0, rel=0.01) and sf["tensile_strength_mpa"] == 250
    assert sf["compressive_strength_mpa"] == 840 and "Coulomb-Mohr" in sf["criterion"]
    assert sf["governed_by"]["principal_mpa"][0] == approx(50.0, rel=0.01)
    assert "against fracture (brittle; tensile strength 250 MPa)" in r["summary"] and len(images) == 1
    # pushed instead, it carries 840 / 250 times more
    push = [{"faces": [plane_at(bar, "x", 50)], "force": 5000, "direction": [-1, 0, 0]}]
    r, _ = analyze(run, object="Bar", symmetry_faces=sym, mesh="coarse", plot="none", loads=push)
    assert r["safety"]["safety_factor"] == approx(840 / 50.0, rel=0.01)
    # a custom brittle material by its tensile strength only (a part without an assigned material)
    part(doc, "Glass", Part.makeBox(50, 10, 10))
    r, _ = analyze(run, object="Glass", symmetry_faces=sym, mesh="coarse", plot="none", loads=pull,
                   youngs_modulus_gpa=70, poisson_ratio=0.22, tensile_strength_mpa=40)
    assert r["safety"]["safety_factor"] == approx(0.8, rel=0.01) and "tension only" in r["safety"]["criterion"]
    assert any("crack" in w for w in r["warnings"])


def test_convergence_check_tells_a_hole_from_a_sharp_corner(run, doc, App):
    import Part

    plate = part(doc, "Plate", Part.makeBox(100, 40, 5).cut(Part.makeCylinder(5, 5, App.Vector(50, 20, 0))))
    r, _ = analyze(run, object="Plate", fixed_faces=[plane_at(plate, "x", 0)], material="S235", mesh="coarse",
                   plot="none", check_convergence=True,
                   loads=[{"faces": [plane_at(plate, "x", 100)], "force": 5000, "direction": [1, 0, 0]}])
    c = r["convergence"]
    assert c["converged"] is True and abs(c["stress_change_percent"]) < 5 and c["verdict"].startswith("converged")
    assert c["coarser_mesh"]["nodes"] < r["mesh"]["nodes"]
    assert c["coarser_mesh"]["element_size_mm"] == approx(1.5 * r["mesh"]["element_size_mm"], rel=0.02)
    assert r["summary"].endswith("Mesh: converged.") and "at_sharp_corner" not in r["stress"]
    assert not any("sharp inside corner" in w for w in r.get("warnings", []))
    # an L bracket: the peak sits in its sharp inside corner and never settles, whatever two meshes say
    shape = Part.makeBox(60, 20, 10).fuse(Part.makeBox(10, 20, 60)).removeSplitter()
    bracket = part(doc, "L", shape)
    args = dict(fixed_faces=[plane_at(bracket, "z", 60)], material="S235", mesh="coarse", plot="none",
                loads=[{"faces": [plane_at(bracket, "x", 60)], "force": 500, "direction": [0, 0, -1]}])
    r, _ = analyze(run, object="L", check_convergence=True, **args)
    corner = r["stress"]["at_sharp_corner"]
    inside = [plane_at(bracket, "x", 10), plane_at(bracket, "z", 10)]  # the two faces of the inside corner
    assert sorted(corner) == sorted(inside)
    assert any("sharp inside corner between" in w and "fillet" in w for w in r["warnings"])
    c = r["convergence"]
    assert c["converged"] is False and "sharp inside corner" in c["verdict"]
    assert abs(c["displacement_change_percent"]) < 2  # the deflection does converge
    assert "(at a sharp inside corner: the value depends on the mesh)" in r["summary"]
    assert run("stress_results", object="L")["convergence"]["converged"] is False
    # with the fillet the real part has, the warning goes
    edge = [e for e in shape.Edges if abs(e.CenterOfMass.x - 10) < 1e-6 and abs(e.CenterOfMass.z - 10) < 1e-6]
    part(doc, "Filleted", shape.makeFillet(4.0, edge))
    r, _ = analyze(run, object="Filleted", **args)
    assert "at_sharp_corner" not in r["stress"] and "convergence" not in r
    assert not any("sharp inside corner" in w for w in r.get("warnings", []))


def test_errors_for_the_checks(run, doc):
    import Part

    part(doc, "Beam", Part.makeBox(100, 10, 10))
    base = dict(object="Beam", fixed_faces=["Face1"], mesh="coarse", plot="none",
                loads=[{"faces": ["Face2"], "force": 10, "direction": [0, 0, -1]}])
    for extra, message in (
            (dict(material="S235", analysis="modal", check_convergence=True), "check_convergence belongs to a static"),
            (dict(material="S235", analysis="buckling", large_deflection=True), "large_deflection belongs to a static"),
            (dict(material="S235", analysis="modal", fatigue={"stress_ratio": 0}), "fatigue belongs to a static"),
            (dict(material="PLA", fatigue={"stress_ratio": 0}), "endurance_limit_mpa"),
            (dict(material="S235", fatigue={"cycles": 1000}), "stress_ratio"),
            (dict(material="S235", large_deflection=True,
                  temperatures=[{"faces": ["Face3"], "temperature": 80}]), "large_deflection does not go with"),
    ):
        res = run.raw("analyze_stress", **dict(base, **extra))
        assert res.is_error and message in res.text, res.text
    # a printed plastic with its endurance limit from a data sheet
    r, _ = analyze(run, material="PLA", fatigue={"stress_ratio": 0, "endurance_limit_mpa": 12}, **base)
    assert "Soderberg" in r["fatigue"]["method"]
    assert r["fatigue"]["endurance_limit_mpa"] == approx(12 * 0.897, rel=1e-3)  # 90 % reliability
    r, _ = analyze(run, material="PLA", fatigue={"stress_ratio": 0, "endurance_limit_mpa": 12, "reliability": "50"},
                   **base)
    assert r["fatigue"]["endurance_limit_mpa"] == 12
