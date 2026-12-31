"""analyze_stress on several bonded solids, against hand calculations: two half-beams that bend as one, a
bar of two materials in a row, a bimetal strip that curls when heated, a block on a plate. Needs Gmsh
and CalculiX like test_fem_freecad."""

import json

from pytest import approx

from test_fem_freecad import needs_solver, part

E_STEEL, E_ALU = 210000.0, 68900.0


def analyze(run, **args):
    res = run.raw("analyze_stress", **args)
    assert not res.is_error, res.text
    return json.loads(res.text), [b for b in res.content if getattr(b, "media_type", "").startswith("image/")]


def box(doc, name, size, at=(0, 0, 0)):
    import FreeCAD
    import Part

    return part(doc, name, Part.makeBox(size[0], size[1], size[2], FreeCAD.Vector(*at)))


def face(obj, axis, value):
    """'Object.FaceN' of the planar face whose centre lies at ``value`` on ``axis``."""
    found = ["%s.Face%d" % (obj.Name, i + 1) for i, f in enumerate(obj.Shape.Faces)
             if abs(getattr(f.CenterOfMass, axis) - value) < 1e-6
             and abs(abs(getattr(f.normalAt(0.5, 0.5), axis)) - 1) < 1e-6]
    assert len(found) == 1, found
    return found[0]


def halves(doc):
    return box(doc, "Lower", (100, 10, 5)), box(doc, "Upper", (100, 10, 5), (0, 0, 5))


@needs_solver
def test_two_bonded_halves_bend_like_one_beam(run, doc):
    lower, upper = halves(doc)
    r, images = analyze(run, object="Lower", objects=["Upper"], material="S235", mesh="coarse",
                        fixed_faces=[face(lower, "x", 0), face(upper, "x", 0)],
                        loads=[{"faces": [face(lower, "x", 100), face(upper, "x", 100)], "force": 100,
                                "direction": [0, 0, -1]}])
    # one 10 x 10 cantilever: F L^3 / (3 E I) = 0.1905 mm (two loose halves would give four times that)
    inertia = 10 * 10 ** 3 / 12.0
    assert r["displacement"]["max_displacement_mm"] == approx(100 * 100 ** 3 / (3 * E_STEEL * inertia), rel=0.02)
    assert r["objects"] == ["Lower", "Upper"] and "material" not in r
    assert r["bonded"] == [{"faces": [face(lower, "z", 5), face(upper, "z", 5)], "area_mm2": 1000.0}]
    assert r["reaction_force_n"] == approx([0, 0, 100], abs=0.5)
    assert [row["object"] for row in r["parts"]] == ["Lower", "Upper"]
    # bending stress 6 F L / (b h^2) = 60 MPa at the clamp, in both halves' outer fibres
    for row in r["parts"]:
        assert row["max_von_mises_mpa"] == approx(60, rel=0.12) and row["safety_factor"] == approx(235 / 60, rel=0.12)
    assert r["supports"] == ["%s, %s (fixed)" % (face(lower, "x", 0), face(upper, "x", 0))]
    assert r["summary"].startswith("Lower + Upper: ") and "has the lowest safety factor" in r["summary"]
    assert any("bonded where their faces lie on each other" in n for n in r["notes"])
    assert len(images) == 1
    stored = run("stress_results", object="Lower")
    assert stored["objects"] == ["Lower", "Upper"] and not stored["stale"]
    import FreeCAD
    import Part

    upper.Shape = Part.makeBox(100, 10, 6, FreeCAD.Vector(0, 0, 5))  # another part of the assembly changes
    doc.recompute()
    assert run("stress_results", object="Lower")["stale"]


@needs_solver
def test_bar_of_two_materials_stretches_by_both_and_the_weaker_governs(run, doc):
    steel = box(doc, "SteelBar", (50, 10, 10))
    alu = box(doc, "AluBar", (50, 10, 10), (50, 0, 0))
    run("set_material", objects=["SteelBar"], material="S235")
    run("set_material", objects=["AluBar"], material="aluminium 6061")
    r, _ = analyze(run, object="SteelBar", objects=["AluBar"], mesh="coarse", plot="none",
                   supports=[{"faces": [face(steel, "x", 0)], "fix": ["x"]},
                             {"faces": [face(steel, "y", 0), face(alu, "y", 0)], "fix": ["y"]},
                             {"faces": [face(steel, "z", 0), face(alu, "z", 0)], "fix": ["z"]}],
                   loads=[{"faces": [face(alu, "x", 100)], "force": 10000, "direction": [1, 0, 0]}])
    stretch = 10000 * 50 / 100.0 * (1 / E_STEEL + 1 / E_ALU)  # F L / (E A) of each half
    assert r["displacement"]["vector_mm"][0] == approx(stretch, rel=0.02) and r["displacement"]["part"] == "AluBar"
    rows = {row["object"]: row for row in r["parts"]}
    assert rows["SteelBar"]["material"] == "Structural steel S235" and rows["AluBar"]["material"] == "Aluminium 6061-T6"
    # 100 MPa in both. Where they meet, the stiffer steel is pinched by the different Poisson's ratios: a peak
    # at the joint's edge that is singular in theory, so the result points away from the bonded face
    assert rows["AluBar"]["max_von_mises_mpa"] == approx(100, rel=0.06)
    assert rows["SteelBar"]["at_support"] and 100 < rows["SteelBar"]["away_from_supports_mpa"] < rows["SteelBar"]["max_von_mises_mpa"]
    assert r["safety"]["governing_part"] == "SteelBar"  # 235 MPa yields before the aluminium's 276 MPa
    assert r["safety"]["safety_factor_away_from_supports"] > r["safety"]["safety_factor"]
    assert any("fixed or bonded face" in w for w in r["warnings"]) and "at a fixed or bonded face" in r["summary"]
    assert [m["object"] for m in r["materials"]] == ["SteelBar", "AluBar"] and r["materials"][1]["source"] == "assigned"


@needs_solver
def test_bimetal_strip_curls_when_heated(run, doc):
    steel = box(doc, "Steel", (100, 10, 1))
    alu = box(doc, "Alu", (100, 10, 1), (0, 0, 1))
    run("set_material", objects=["Steel"], material="S235")
    run("set_material", objects=["Alu"], material="aluminium 6061")
    r, _ = analyze(run, object="Steel", objects=["Alu"], mesh="medium", plot="none", temperature_change=50,
                   fixed_faces=[face(steel, "x", 0), face(alu, "x", 0)])
    # Timoshenko's bimetal strip: curvature = 6 (a2 - a1) dT (1 + m)^2 / (h (3 (1 + m)^2 + (1 + m n)(m^2 + 1 / (m n))))
    m, n, h = 1.0, E_STEEL / E_ALU, 2.0
    curvature = 6 * (23.6e-6 - 12e-6) * 50 * (1 + m) ** 2 / (h * (3 * (1 + m) ** 2 + (1 + m * n) * (m ** 2 + 1 / (m * n))))
    tip = curvature * 100 ** 2 / 2  # 1.9 mm, towards the steel (the aluminium grows more)
    assert r["displacement"]["vector_mm"][2] == approx(-tip, rel=0.06)
    assert "temperature change +50 K (whole part)" in r["loads"]
    assert [m["thermal_expansion_um_m_k"] for m in r["materials"]] == [12.0, 23.6]


@needs_solver
def test_bonded_halves_ring_like_one_beam(run, doc):
    lower, upper = halves(doc)
    r, _ = analyze(run, object="Lower", objects=["Upper"], material="S235", mesh="coarse", analysis="modal",
                   modes=2, plot="none", fixed_faces=[face(lower, "x", 0), face(upper, "x", 0)])
    # 835.5 Hz for a 100 x 10 x 10 steel cantilever (Euler-Bernoulli; a little less with shear)
    assert r["frequencies_hz"][0] == approx(835.5, rel=0.03) and r["frequencies_hz"][1] == approx(835.5, rel=0.03)
    assert r["summary"].startswith("Lower + Upper: natural frequencies")


@needs_solver
def test_block_on_a_plate_is_bonded_under_its_footprint_and_weighs_on_it(run, doc):
    plate = box(doc, "Plate", (60, 40, 4))
    block = box(doc, "Block", (20, 20, 10), (20, 10, 4))
    run("set_material", objects=["Plate"], material="aluminium 6061")
    run("set_material", objects=["Block"], material="S235")
    r, _ = analyze(run, object="Plate", objects=["Block"], mesh="coarse", plot="none", gravity=True,
                   fixed_faces=[face(plate, "x", 0), face(plate, "x", 60)])
    assert r["bonded"][0]["faces"] == [face(block, "z", 4), face(plate, "z", 4)]  # the smaller face is tied
    assert r["bonded"][0]["area_mm2"] == approx(400, rel=0.05)
    weight = (2700e-9 * 60 * 40 * 4 + 7850e-9 * 20 * 20 * 10) * 9.81  # each part's own density
    assert r["reaction_force_n"][2] == approx(weight, rel=0.01)
    assert r["displacement"]["vector_mm"][2] < 0


def test_what_cannot_be_an_assembly_is_refused(run, doc):
    lower, upper = halves(doc)
    far = box(doc, "Far", (10, 10, 10), (0, 0, 30))

    def refused(**args):
        args.setdefault("fixed_faces", [face(lower, "x", 0)])
        args.setdefault("loads", [{"faces": [face(upper, "x", 100)], "force": 10, "direction": [0, 0, -1]}])
        res = run.raw("analyze_stress", object="Lower", material="S235", mesh="coarse", plot="none", **args)
        assert res.is_error, res.text
        return res.text

    assert "name each face with its object" in refused(objects=["Upper"], fixed_faces=["Face1"])
    assert "is not one of the analysed objects" in refused(objects=["Upper"], fixed_faces=["Far.Face1"])
    assert "plasticity is for one solid" in refused(objects=["Upper"], plasticity=True)
    assert "fatigue is for one solid" in refused(objects=["Upper"], fatigue={"stress_ratio": 0})
    assert "heat_analysis is for one solid" in refused(objects=["Upper"], heat_analysis=True)
    assert far.Name == "Far"


@needs_solver
def test_part_that_touches_nothing_is_named(run, doc):
    lower, upper = halves(doc)
    box(doc, "Far", (10, 10, 10), (0, 0, 30))
    res = run.raw("analyze_stress", object="Lower", objects=["Upper", "Far"], material="S235", mesh="coarse",
                  plot="none", fixed_faces=[face(lower, "x", 0)],
                  loads=[{"faces": [face(upper, "x", 100)], "force": 10, "direction": [0, 0, -1]}])
    assert res.is_error and "Far has no face lying on another part's face" in res.text
