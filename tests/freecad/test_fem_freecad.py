"""Stress analysis (analyze_stress, stress_results) on real FreeCAD parts, against analytic solutions.

Needs Gmsh and CalculiX (ccx): the conda FreeCAD environment gets them with
``conda install -c conda-forge calculix gmsh``; without them only the "no solver" test runs. Meshes
are coarse or medium so the file runs in well under a minute."""

import json
import os

import pytest
from pytest import approx

from openfillet.tools import fem, fem_tools
from openfillet.tools import materials as mat


def _have_solver():
    import FreeCAD

    try:
        fem_tools.find_programs(FreeCAD)
        return True
    except Exception:
        return False


HAVE_SOLVER = _have_solver()
if not HAVE_SOLVER and os.environ.get("OPENFILLET_REQUIRE_FEM"):  # CI installs them: never skip there
    raise RuntimeError("OPENFILLET_REQUIRE_FEM is set but gmsh or ccx was not found")
needs_solver = pytest.mark.skipif(not HAVE_SOLVER, reason="gmsh and ccx are not installed")


def part(doc, name, shape):
    obj = doc.addObject("Part::Feature", name)
    obj.Shape = shape
    doc.recompute()
    return obj


def face_of(obj, surface):
    return ["Face%d" % (i + 1) for i, f in enumerate(obj.Shape.Faces) if type(f.Surface).__name__ == surface]


def plane_at(obj, axis, value):
    """The planar face whose centre lies at ``value`` on ``axis`` ('x', 'y' or 'z')."""
    found = ["Face%d" % (i + 1) for i, f in enumerate(obj.Shape.Faces) if type(f.Surface).__name__ == "Plane"
             and abs(getattr(f.CenterOfMass, axis) - value) < 1e-6 and f.Area > 1e-3]
    assert len(found) == 1, found
    return found[0]


def analyze(run, **args):
    res = run.raw("analyze_stress", **args)
    assert not res.is_error, res.text
    return json.loads(res.text), [b for b in res.content if getattr(b, "media_type", "").startswith("image/")]


@needs_solver
def test_cantilever_end_load_matches_beam_theory(run, doc):
    import Part

    part(doc, "Beam", Part.makeBox(100, 10, 10))
    run("set_material", objects=["Beam"], material="S235")
    before = [o.Name for o in doc.Objects]
    r, images = analyze(run, object="Beam", fixed_faces=["Face1"], mesh="medium",
                        loads=[{"faces": ["Face2"], "force": 1000, "direction": [0, 0, -1]}])
    inertia = 10 * 10 ** 3 / 12.0
    sigma = 1000 * 100 * 5 / inertia  # M c / I = 600 MPa at the root
    delta = 1000 * 100 ** 3 / (3 * 210000 * inertia)  # F L^3 / (3 E I) = 1.905 mm
    assert r["stress"]["max_von_mises_mpa"] == approx(sigma, rel=0.1)
    assert r["displacement"]["max_displacement_mm"] == approx(delta, rel=0.05)
    assert "Face2" in r["displacement"]["faces"] and r["displacement"]["vector_mm"][2] < 0
    assert r["safety"]["yield_strength_mpa"] == 235 and r["safety"]["safety_factor"] < 1
    assert r["reaction_force_n"] == approx([0, 0, 1000], abs=0.01)
    assert r["material"]["name"] == "Structural steel S235" and r["material"]["source"] == "assigned"
    assert r["supports"] == ["Face1 (fixed)"] and r["loads"] == ["1000 N along [0, 0, -1] on Face2"]
    assert len(images) == 1 and r["plot"].startswith("stress plot")
    # nothing was added to the document; the result is a hidden property, kept for stress_results
    assert [o.Name for o in doc.Objects] == before
    beam = doc.getObject("Beam")
    assert "CopilotStress" in beam.PropertiesList and "Hidden" in beam.getPropertyStatus("CopilotStress")
    back = run("stress_results", object="Beam")
    assert back["stale"] is False and back["stress"]["max_von_mises_mpa"] == r["stress"]["max_von_mises_mpa"]
    assert run("mass_properties", objects=["Beam"])["mass_kg"] == approx(0.0785)  # 10 cm^3 of steel


@needs_solver
def test_bar_in_tension_and_its_elongation(run, doc):
    import Part

    part(doc, "Bar", Part.makeBox(50, 10, 10))
    r, images = analyze(run, object="Bar", fixed_faces=["Face1"], material="aluminium 6061", mesh="coarse",
                        plot="none", loads=[{"faces": ["Face2"], "force": 5000, "direction": [1, 0, 0]}])
    assert images == []
    away = r["stress"].get("away_from_supports", r["stress"])
    assert away["max_von_mises_mpa"] == approx(50.0, rel=0.1)  # F / A
    assert r["displacement"]["max_displacement_mm"] == approx(5000 * 50 / (68900 * 100.0), rel=0.05)
    assert r["safety"]["safety_factor"] > 4


@needs_solver
def test_plate_with_hole_peaks_at_the_hole(run, doc, App):
    """A 40 mm wide plate with a 10 mm hole in tension: Peterson's net-section factor 2.42 for d/W = 0.25."""
    import Part

    plate = Part.makeBox(100, 40, 5).cut(Part.makeCylinder(5, 5, App.Vector(50, 20, 0)))
    part(doc, "Plate", plate)
    obj = doc.getObject("Plate")
    hole = face_of(obj, "Cylinder")
    assert len(hole) == 1
    # a cut renumbers the faces: pick the ends by position
    end0, end1 = plane_at(obj, "x", 0.0), plane_at(obj, "x", 100.0)
    r, _ = analyze(run, object="Plate", fixed_faces=[end0], material="S355", mesh="medium", plot="none",
                   loads=[{"faces": [end1], "pressure": -20}])
    d_w = 10 / 40.0
    kt = 3.0 - 3.13 * d_w + 3.66 * d_w ** 2 - 1.53 * d_w ** 3
    peak = kt * 20 * 40 / 30.0
    s = r["stress"].get("away_from_supports", r["stress"])
    assert hole[0] in s["faces"], r["stress"]  # Gmsh's face numbers are FreeCAD's, curved faces included
    assert s["max_von_mises_mpa"] == approx(peak, rel=0.15)
    assert r["reaction_force_n"] == approx([-20 * 40 * 5, 0, 0], rel=1e-3, abs=1e-6)  # the pull is +X


@needs_solver
def test_partdesign_body_and_gravity(run, doc):
    body = run("create_body", label="Shelf")["created"]["name"]
    sk = run("create_sketch", body=body, plane="XY",
             geometry=[{"type": "rectangle", "corner": [0, 0], "width": 200, "height": 30}])
    run("extrude", profile=sk["created"], length=5)
    run("set_material", objects=[body], material="PLA")
    root = plane_at(doc.getObject(body), "x", 0.0)
    r, _ = analyze(run, object=body, fixed_faces=[root], gravity=True, mesh="medium", plot="displacement")
    weight = 200 * 30 * 5 * 1240e-12 * 9810  # N
    assert r["reaction_force_n"][2] == approx(weight, rel=1e-3)
    assert r["loads"] == ["gravity (self-weight), -Z"] and r["plot"].startswith("displacement plot")
    assert any("between layers" in n for n in r["material"]["notes"])
    # w L^4 / (8 E I) for a cantilever under its own weight
    w = weight / 200.0
    inertia = 30 * 5 ** 3 / 12.0
    assert r["displacement"]["max_displacement_mm"] == approx(w * 200 ** 4 / (8 * 3600 * inertia), rel=0.1)


@needs_solver
def test_cantilever_natural_frequencies_and_the_3d_view(run, doc, ctx):
    """Modal analysis against f1 = 1.875^2 / (2 pi) sqrt(E I / (rho A L^4)); the web app's 3D view gets
    the mode coloured on the part until the part changes."""
    import math

    import Part

    part(doc, "Beam", Part.makeBox(100, 10, 10))
    run("set_material", objects=["Beam"], material="S235")
    ctx.state["browser_view"] = True  # as in the web app
    r, images = analyze(run, object="Beam", fixed_faces=["Face1"], analysis="modal", modes=4, excitation_hz=50,
                        mesh="medium")
    inertia = 10 * 10 ** 3 / 12.0
    f1 = 1.8751 ** 2 / (2 * math.pi) * math.sqrt(210000 * inertia / (7850e-12 * 100 * 100.0 ** 4))  # 835.5 Hz
    freqs = r["frequencies_hz"]
    assert freqs[0] == approx(f1, rel=0.02) and freqs[1] == approx(freqs[0], rel=0.01)  # square section
    assert freqs[2] / freqs[0] == approx(6.27, rel=0.06)  # second bending: (4.694 / 1.875)^2
    assert sum(sum(m["mass_percent_xyz"][1:]) for m in r["modes"][:2]) == approx(2 * 61.3, abs=4)
    assert r["excitation"]["verdict"].startswith("clear") and "Face2" in r["modes"][0]["moves_most_at"]
    assert len(images) == 1 and r["plot"].startswith("mode 1 shape")
    beam = doc.getObject("Beam")
    assert "Hidden" in beam.getPropertyStatus("CopilotModes") and "CopilotStress" not in beam.PropertiesList
    assert run("stress_results", object="Beam")["frequencies_hz"] == freqs
    view = fem_tools.view_result(ctx)
    assert view["object"] == "Beam" and view["title"].startswith("Mode 1:") and view["triangles"] > 100
    # a static result on top: stress_results gives both; the view shows the stress
    analyze(run, object="Beam", fixed_faces=["Face1"], mesh="coarse", plot="none",
            loads=[{"faces": ["Face2"], "force": 100, "direction": [0, 0, -1]}])
    both = run("stress_results", object="Beam")
    assert both["stress"]["max_von_mises_mpa"] > 0 and both["modal"]["frequencies_hz"] == freqs
    assert fem_tools.view_result(ctx)["title"] == "Von Mises stress"
    # the part changes: its old colours would be wrong
    beam.Shape = Part.makeBox(100, 10, 12)
    doc.recompute()
    assert fem_tools.view_result(ctx) is None
    # no density, no modal analysis
    part(doc, "Odd", Part.makeBox(10, 10, 10))
    res = run.raw("analyze_stress", object="Odd", fixed_faces=["Face1"], analysis="modal", youngs_modulus_gpa=3,
                  poisson_ratio=0.35)
    assert res.is_error and "needs a density" in res.text


@needs_solver
def test_result_is_one_undo_step_survives_saving_and_goes_stale(run, doc, App, tmp_path):
    import Part

    part(doc, "Block", Part.makeBox(30, 20, 10))
    r, _ = analyze(run, object="Block", fixed_faces=["Face5"], material="PC", mesh="coarse", plot="none",
                   loads=[{"faces": ["Face6"], "pressure": 1}])
    assert r["reaction_force_n"] == approx([0, 0, 600], rel=1e-3, abs=1e-6)
    path = str(tmp_path / "block.FCStd")
    doc.saveCopy(path)
    doc2 = App.openDocument(path)  # a second document read from the file
    App.setActiveDocument(doc2.Name)
    try:
        back = run("stress_results", object="Block")
        assert back["stale"] is False and back["loads"] == ["1 MPa pressure on Face6"]
        doc2.getObject("Block").Shape = Part.makeBox(30, 20, 12)
        doc2.recompute()
        back = run("stress_results", object="Block")
        assert back["stale"] is True and "changed" in back["note"]
    finally:
        App.closeDocument(doc2.Name)
        App.setActiveDocument(doc.Name)
    # the analysis was one undo step of its own
    run("undo")
    res = run.raw("stress_results", object="Block")
    assert res.is_error and "run analyze_stress" in res.text


def test_errors_tell_the_model_what_to_do(run, doc, App, monkeypatch):
    import Part

    part(doc, "Block", Part.makeBox(30, 20, 10))
    part(doc, "Two", Part.makeCompound([Part.makeBox(5, 5, 5), Part.makeBox(5, 5, 5, App.Vector(10, 0, 0))]))
    load = [{"faces": ["Face6"], "force": 10}]
    for args, msg in (
        (dict(object="Block", fixed_faces=["Face5"], loads=load), "has no material. Assign one with set_material"),
        (dict(object="Block", fixed_faces=["Face9"], loads=load, material="PLA"), "Face1 to Face6"),
        (dict(object="Block", fixed_faces=["Face6"], loads=load, material="PLA"), "also fixed"),
        (dict(object="Block", fixed_faces=["Face5"], material="PLA"), "no loads"),
        (dict(object="Two", fixed_faces=["Face5"], loads=load, material="PLA"), "separate solids"),
    ):
        res = run.raw("analyze_stress", **args)
        assert res.is_error and msg in res.text, (args, res.text)
    run("set_material", objects=["Block"], material="PLA")
    monkeypatch.setattr(fem, "find_program", lambda program, *a, **k: None)
    res = run.raw("analyze_stress", object="Block", fixed_faces=["Face5"], loads=load)
    assert res.is_error and "CalculiX (ccx)" in res.text and "conda install -c conda-forge calculix" in res.text
    assert "CopilotStress" not in doc.getObject("Block").PropertiesList  # rolled back
    res = run.raw("stress_results", object="Block")
    assert res.is_error and "run analyze_stress" in res.text
    assert mat.object_material(doc.getObject("Block")).name == "PLA"
