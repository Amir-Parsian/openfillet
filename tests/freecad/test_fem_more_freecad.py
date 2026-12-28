"""analyze_stress with moments, remote loads, springs, inclined symmetry planes, face temperatures and
refinement at edges and points, on real FreeCAD parts against hand calculations. Needs Gmsh and
CalculiX like test_fem_freecad."""

import json
import math

from pytest import approx

from test_fem_freecad import needs_solver, part, plane_at

E_STEEL = 210000.0
I_BAR = 10 * 10 ** 3 / 12.0  # 10 x 10 mm section


def analyze(run, **args):
    res = run.raw("analyze_stress", **args)
    assert not res.is_error, res.text
    return json.loads(res.text), [b for b in res.content if getattr(b, "media_type", "").startswith("image/")]


def bar(doc, name="Bar"):
    import Part

    return part(doc, name, Part.makeBox(100, 10, 10))


@needs_solver
def test_moment_on_a_cantilever_matches_pure_bending(run, doc):
    b = bar(doc)
    r, _ = analyze(run, object="Bar", fixed_faces=[plane_at(b, "x", 0)], material="S235", mesh="medium",
                   loads=[{"faces": [plane_at(b, "x", 100)], "moment": [0, 50, 0]}])
    M = 50000.0
    sigma = M * 5 / I_BAR  # 300 MPa, the same all along the bar
    delta = M * 100 ** 2 / (2 * E_STEEL * I_BAR)  # 1.43 mm at the tip
    assert r["stress"]["max_von_mises_mpa"] == approx(sigma, rel=0.1)
    assert r["displacement"]["max_displacement_mm"] == approx(delta, rel=0.05)
    assert r["reaction_force_n"] == approx([0, 0, 0], abs=1.0)  # a moment has no net force
    assert r["loads"][0].startswith("[0.0, 50.0, 0.0] N*m moment on")


@needs_solver
def test_remote_load_adds_its_lever_arm(run, doc):
    b = bar(doc)
    r, _ = analyze(run, object="Bar", fixed_faces=[plane_at(b, "x", 0)], material="S235", mesh="medium",
                   loads=[{"faces": [plane_at(b, "x", 100)], "force": 1000, "direction": [0, 0, -1],
                           "point": [150, 5, 5]}])
    F, L, a = 1000.0, 100.0, 50.0
    sigma = F * (L + a) * 5 / I_BAR  # the root carries the moment of a 150 mm arm: 900 MPa
    delta = F * L ** 3 / (3 * E_STEEL * I_BAR) + F * a * L ** 2 / (2 * E_STEEL * I_BAR)  # 3.33 mm
    assert r["stress"]["max_von_mises_mpa"] == approx(sigma, rel=0.1)
    assert r["displacement"]["max_displacement_mm"] == approx(delta, rel=0.05)
    assert r["reaction_force_n"] == approx([0, 0, 1000], abs=1.0)
    assert "through a rigid bracket" in r["loads"][0]


@needs_solver
def test_springs_take_the_load_and_report_their_force(run, doc):
    b = bar(doc)
    k = 2000.0
    r, _ = analyze(run, object="Bar", material="S235", mesh="coarse",
                   springs=[{"faces": [plane_at(b, "x", 0)], "stiffness": k, "direction": ["x", "y", "z"]}],
                   loads=[{"faces": [plane_at(b, "x", 100)], "force": 1000, "direction": [1, 0, 0]}])
    stretch = 1000 * 100 / (E_STEEL * 100)
    assert r["displacement"]["max_displacement_mm"] == approx(1000 / k + stretch, rel=0.02)
    assert r["reaction_force_n"] == approx([-1000, 0, 0], abs=1.0)
    assert r["springs"][0]["stiffness_n_mm"] == approx(k)
    rows = r["support_reactions_n"]
    assert len(rows) == 1 and "elastic" in rows[0]["support"] and rows[0]["force_n"] == approx([-1000, 0, 0], abs=1)


@needs_solver
def test_foundation_modulus_settles_a_plate_evenly(run, doc):
    import Part

    plate = part(doc, "Plate", Part.makeBox(100, 100, 10))
    r, _ = analyze(run, object="Plate", material="S235", mesh="coarse",
                   springs=[{"faces": [plane_at(plate, "z", 0)], "modulus": 1.0, "direction": ["x", "y", "z"]}],
                   loads=[{"faces": [plane_at(plate, "z", 10)], "pressure": 0.1}])
    assert r["displacement"]["max_displacement_mm"] == approx(0.1, rel=0.02)  # p / k
    assert r["reaction_force_n"] == approx([0, 0, 1000], abs=1.0)  # p A
    assert r["springs"][0]["stiffness_n_mm"] == approx(10000.0, rel=1e-6)  # k A


@needs_solver
def test_inclined_symmetry_planes_give_exact_tension(run, doc, App):
    import Part

    box = Part.makeBox(100, 10, 10)
    box.rotate(App.Vector(0, 0, 0), App.Vector(0, 0, 1), 30)
    rod = part(doc, "Rod", box)
    axis = App.Vector(math.cos(math.radians(30)), math.sin(math.radians(30)), 0)
    side = App.Vector(-axis.y, axis.x, 0)

    def facing(v):
        return ["Face%d" % (i + 1) for i, f in enumerate(rod.Shape.Faces) if f.normalAt(0, 0).dot(v) > 0.999]

    start = [n for n in facing(axis * -1)]
    end = [n for n in facing(axis)]
    r, _ = analyze(run, object="Rod", material="S235", mesh="coarse",
                   symmetry_faces=start + facing(side * -1) + facing(App.Vector(0, 0, -1)),
                   loads=[{"faces": end, "force": 1000, "direction": [axis.x, axis.y, 0]}])
    assert r["stress"]["max_von_mises_mpa"] == approx(10.0, rel=0.01)  # F / A everywhere
    assert any("held along its normal" in s for s in r["supports"])
    assert any("equilibrium check was skipped" in n for n in r["notes"])
    along = 1000 * 100 / (E_STEEL * 100)
    assert r["displacement"]["max_displacement_mm"] == approx(along, rel=0.05)


@needs_solver
def test_face_temperatures_conduct_and_expand(run, doc):
    b = bar(doc)
    x0, x100 = plane_at(b, "x", 0), plane_at(b, "x", 100)
    r, images = analyze(run, object="Bar", material="S235", mesh="coarse", expansion_um_m_k=12, plot="temperature",
                        supports=[{"faces": [x0], "fix": ["x", "y", "z"]}, {"faces": [x100], "fix": ["x", "y", "z"]}],
                        temperatures=[{"faces": [x0], "temperature": 100}, {"faces": [x100], "temperature": 20}])
    assert r["temperature"] == {"min_c": approx(20, abs=0.01), "max_c": approx(100, abs=0.01)}
    # held at both ends, the bar cannot grow: the axial force is E alpha (mean rise, 40 K) A
    force = E_STEEL * 12e-6 * 40 * 100
    ends = r["support_reactions_n"]
    assert abs(ends[0]["force_n"][0]) == approx(force, rel=0.05)
    assert ends[0]["force_n"][0] == approx(-ends[1]["force_n"][0], rel=1e-3)
    assert any("Face%s" % x0[4:] in ld and "100 °C" in ld for ld in r["loads"])
    assert len(images) == 1 and r["plot"].startswith("temperature plot")


@needs_solver
def test_refining_edges_and_points_adds_nodes(run, doc):
    import Part

    part(doc, "Block", Part.makeBox(60, 20, 20))
    common = dict(object="Block", material="S235", mesh="coarse", plot="none", fixed_faces=["Face1"],
                  loads=[{"faces": ["Face2"], "force": 100, "direction": [0, 0, -1]}])
    plain, _ = analyze(run, **common)
    edged, _ = analyze(run, refine_edges=["Edge1"], refine_factor=4, **common)
    pointed, _ = analyze(run, refine_points=[[30, 10, 20]], refine_factor=4, **common)
    assert edged["mesh"]["nodes"] > plain["mesh"]["nodes"] and edged["mesh"]["refined_edges"] == ["Edge1"]
    assert pointed["mesh"]["nodes"] > plain["mesh"]["nodes"] and pointed["mesh"]["refined_points"] == [[30, 10, 20]]
    bad = run.raw("analyze_stress", refine_edges=["Edge99"], **common)
    assert bad.is_error and "Edge12" in bad.text


@needs_solver
def test_errors_for_the_new_options(run, doc):
    b = bar(doc)
    x0, x100 = plane_at(b, "x", 0), plane_at(b, "x", 100)
    err = run.raw("analyze_stress", object="Bar", material="S235", fixed_faces=[x0],
                  springs=[{"faces": [x0], "stiffness": 10}], loads=[{"faces": [x100], "force": 1}])
    assert err.is_error and "carry nothing" in err.text
    err = run.raw("analyze_stress", object="Bar", material="S235", fixed_faces=[x0], temperature_change=10,
                  temperatures=[{"faces": [x100], "temperature": 50}])
    assert err.is_error and "not both" in err.text
    err = run.raw("analyze_stress", object="Bar", material="S235", fixed_faces=[x0],
                  loads=[{"faces": [x100], "force": 1, "point": [0, 0, 0]}])
    assert err.is_error and "needs its direction" in err.text
    err = run.raw("analyze_stress", object="Bar", material="S235", fixed_faces=[x0],
                  springs=[{"faces": [x100], "stiffness": 10, "modulus": 1}], loads=[{"faces": [x100], "force": 1}])
    assert err.is_error and "stiffness" in err.text
    err = run.raw("analyze_stress", object="Bar", material="S235", fixed_faces=[x0], plot="temperature",
                  loads=[{"faces": [x100], "force": 1}])
    assert err.is_error and "needs temperatures" in err.text
