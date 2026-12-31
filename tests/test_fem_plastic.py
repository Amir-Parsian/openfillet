"""Plasticity and inertia relief for analyze_stress, without FreeCAD: the hardening curve, the solver
input, the readers of CalculiX's files, the verdicts, and the rigid-body arithmetic of a free part
(fem_plastic, fem_relief and their hooks in fem and fem_tools).

The end-to-end tests at the bottom run the real Gmsh and CalculiX when they are on PATH;
tests/freecad/test_fem_plastic_freecad.py runs the tool on real FreeCAD parts."""

import math
from itertools import product

import pytest
from pytest import approx

from openfillet.tools import build_registry, fem, fem_plastic, fem_relief, fem_tools, heat, heat_tools
from openfillet.tools import materials as mat
from openfillet.tools.registry import ToolError
from test_fem import HAVE_SOLVER, FakeObj, bar_solution, tet_msh
from test_fem import box  # noqa: F401  (a fixture: a box part without FreeCAD)

STEEL = fem.ElasticMaterial("S235", 210000.0, 0.3, 7850.0, 235.0, 12e-6, 360.0, elongation_percent=26.0)


def one_tet(corners=((0.0, 0.0, 0.0), (10.0, 0.0, 0.0), (0.0, 10.0, 0.0), (0.0, 0.0, 10.0))):
    """A mesh of one 10-node tetrahedron with straight edges, nodes 1 to 10 in CalculiX order."""
    nodes = {i + 1: tuple(c) for i, c in enumerate(corners)}
    for k, (a, b) in enumerate(fem._TET_EDGES):
        nodes[5 + k] = tuple((corners[a][i] + corners[b][i]) / 2.0 for i in range(3))
    return fem.Mesh(nodes=nodes, tets=[tuple(range(1, 11))])


SKEW = ((1.0, 2.0, 0.5), (9.0, 1.0, 2.0), (3.0, 8.0, 1.0), (4.0, 3.0, 7.0))


# ----------------------------------------------------------------------
# the hardening curve
# ----------------------------------------------------------------------

def test_hardening_curve_runs_from_yield_to_tensile_strength_at_the_elongation():
    c = fem_plastic.curve(235.0, 360.0, 26.0, 210000.0)
    # the plastic part of the strain at break: A - Rm / E
    assert c.points == [(235.0, 0.0), (360.0, approx(0.26 - 360.0 / 210000.0))]
    assert c.break_strain == approx(0.26) and c.elongation_percent == 26.0 and not c.notes
    assert c.flow_stress(0.0) == 235.0 and c.flow_stress(-1.0) == 235.0
    assert c.flow_stress(c.points[1][1] / 2) == approx(297.5)
    assert c.flow_stress(5.0) == 360.0  # flat beyond the tensile strength
    assert "235 MPa" in c.hardening and "360 MPa" in c.hardening and "26 %" in c.hardening


def test_hardening_curve_for_large_deflections_uses_true_stress_and_logarithmic_strain():
    c = fem_plastic.curve(235.0, 360.0, 26.0, 210000.0, large_strain=True)
    top = 360.0 * 1.26  # the true stress when the engineering stress is the tensile strength
    assert c.points[1] == (approx(top), approx(math.log(1.26) - top / 210000.0))
    assert c.break_strain == approx(math.log(1.26)) and "true stress" in c.hardening
    # a bar's force peaks where the slope of the true curve equals the true stress (Considere): the
    # line is steeper than that up to its end, so the largest force is tensile strength x first area
    slope = (c.points[1][0] - 235.0) / c.points[1][1]
    assert slope > top


def test_hardening_curve_without_tensile_strength_or_elongation_is_nearly_flat():
    for tensile, elongation, missing in ((None, 26.0, "tensile_strength_mpa"), (360.0, None, "elongation_percent"),
                                         (None, None, "tensile_strength_mpa and elongation_percent"),
                                         (235.0, 26.0, "tensile_strength_mpa")):
        c = fem_plastic.curve(235.0, tensile, elongation, 210000.0)
        assert c.points == [(235.0, 0.0), (235.0 + 21.0, 1.0)]  # E / 10000 per unit strain
        assert len(c.notes) == 1 and ("the material's %s " % missing) in c.notes[0]
        assert c.break_strain == (0.26 if elongation else None)
    assert "no hardening" in c.hardening


def test_brittle_materials_are_refused():
    for yield_mpa in (None, 0.0):
        with pytest.raises(ToolError, match="plasticity needs a yield strength"):
            fem_plastic.curve(yield_mpa, 250.0, None, 110000.0)
        with pytest.raises(ToolError, match="plasticity needs a yield strength"):
            fem_plastic.curve(yield_mpa, 250.0, None, 110000.0, tangent_gpa=1.0)


def test_tangent_modulus_gives_linear_hardening_up_to_the_tensile_strength():
    E = 210000.0
    hardening = E * 2100.0 / (E - 2100.0)  # stress per unit of plastic strain for a 2.1 GPa slope
    c = fem_plastic.curve(235.0, None, 26.0, E, tangent_gpa=2.1)
    assert c.points == [(235.0, 0.0), (approx(235.0 + hardening), 1.0)]
    assert c.flow_stress(0.03) == approx(235.0 + 0.03 * hardening) and not c.notes
    assert c.break_strain == approx(0.26) and "tangent modulus of 2.1 GPa" in c.hardening
    capped = fem_plastic.curve(235.0, 360.0, 26.0, E, tangent_gpa=2.1)
    assert capped.points == [(235.0, 0.0), (360.0, approx(125.0 / hardening))]
    assert capped.flow_stress(0.5) == 360.0 and "flat beyond" in capped.hardening
    # used as given with large deflections too: the line is the data sheet's, not converted
    assert fem_plastic.curve(235.0, 360.0, 26.0, E, large_strain=True, tangent_gpa=2.1).points == capped.points
    flat = fem_plastic.curve(235.0, 360.0, 26.0, E, tangent_gpa=0)
    assert flat.points[1] == (approx(235.0 + 21.0 / (1 - 1e-4)), 1.0) and "no hardening" in flat.hardening
    for bad in (-1, 210, 500, "steep"):
        with pytest.raises(ToolError, match="tangent_modulus_gpa is the slope"):
            fem_plastic.curve(235.0, 360.0, 26.0, E, tangent_gpa=bad)


def test_a_given_hardening_curve_is_used_as_it_is_and_checked():
    E = 210000.0
    c = fem_plastic.curve(235.0, 360.0, 26.0, E, points=[[250, 0], [350, 0.05], [400, 0.2]])
    assert c.points == [(250.0, 0.0), (350.0, 0.05), (400.0, 0.2)] and not c.notes
    assert c.flow_stress(0.025) == approx(300.0) and c.flow_stress(0.9) == 400.0
    assert c.break_strain == approx(0.26) and "3 points" in c.hardening and "250 MPa" in c.hardening
    big = fem_plastic.curve(235.0, 360.0, 26.0, E, large_strain=True, points=[[250, 0], [400, 0.2]])
    assert big.points == [(250.0, 0.0), (400.0, 0.2)] and big.break_strain == approx(math.log(1.26))
    # without a yield strength of its own (the curve gives it), and with a flat stretch kept solvable
    flat = fem_plastic.curve(None, None, None, E, points=[[235, 0], [300, 0.1], [300, 0.3], [320, 0.4]])
    assert flat.points == [(235.0, 0.0), (300.0, 0.1), (approx(304.2), 0.3), (approx(324.2), 0.4)]
    assert flat.break_strain is None
    for points, message in (([[235, 0]], "at least two points"), ([[235, 0.002], [300, 0.1]], "plastic strain of 0"),
                            ([[235, 0], [300, 0]], "must increase"), ([[235, 0], [200, 0.1]], "must not fall"),
                            ([[235, 0], [300, 12]], "fractions"), ("x", "list of"), ([[235]], "list of"),
                            ([[235, 0, 1], [300, 0.1]], "list of"), ([[-5, 0], [10, 0.1]], "positive"),
                            ([[235, 0], [float("inf"), 0.1]], "list of")):
        with pytest.raises(ToolError, match=message):
            fem_plastic.curve(235.0, 360.0, 26.0, E, points=points)
    with pytest.raises(ToolError, match="not both"):
        fem_plastic.curve(235.0, 360.0, 26.0, E, tangent_gpa=2.0, points=[[235, 0], [300, 0.1]])


def test_the_material_library_has_what_a_hardening_curve_needs():
    """The values themselves are the library's (tests/test_material_library.py); this is what the plastic
    analysis counts on."""
    for m in mat.MATERIALS:
        if m.elongation_percent is not None:
            assert m.properties()["elongation_percent"] == m.elongation_percent
        else:
            assert "elongation_percent" not in m.properties()
        if m.category in ("aluminium", "steel", "stainless steel", "copper alloy", "titanium"):
            # every one of these metals yields, and has the two numbers the curve runs to
            assert m.yield_strength_mpa and m.tensile_strength_mpa and m.elongation_percent, m.name
    # the steel of the tests below and of docs/fem.md
    s235 = mat.BY_KEY["steel-s235"]
    assert (s235.yield_strength_mpa, s235.tensile_strength_mpa, s235.elongation_percent) == (235, 360, 26)
    # a brittle material has no yield strength, so the analysis refuses it whatever its elongation
    assert mat.BY_KEY["cast-iron-gjl-250"].yield_strength_mpa is None


def test_material_for_the_analysis_carries_the_elongation():
    m, info = fem_tools.elastic_material(None, FakeObj(), {"material": "S235", "plasticity": True})
    assert m.elongation_percent == 26 and info["elongation_percent"] == 26 and info["tensile_strength_mpa"] == 360
    m, info = fem_tools.elastic_material(None, FakeObj(), {"material": "S235"})
    assert m.elongation_percent == 26 and "elongation_percent" not in info  # shown only where it is used
    m, _ = fem_tools.elastic_material(None, FakeObj(), {"material": "S235", "elongation_percent": 15})
    assert m.elongation_percent == 15
    # a brittle material has no yield strength: the curve refuses it, whatever elongation the library gives it
    m, _ = fem_tools.elastic_material(None, FakeObj(), {"material": "grey cast iron", "plasticity": True})
    assert m.yield_strength_mpa is None
    with pytest.raises(ToolError, match="plasticity needs a yield strength"):
        fem_plastic.curve(m.yield_strength_mpa, m.tensile_strength_mpa, m.elongation_percent, m.youngs_modulus_mpa)


# ----------------------------------------------------------------------
# solver input
# ----------------------------------------------------------------------

def test_deck_of_an_elastic_analysis_is_unchanged():
    mesh = fem.read_msh(tet_msh())
    deck = fem.ccx_input(mesh, STEEL, mesh.face_nodes([1]), {4: [0.0, 0.0, -100.0]})
    assert "*PLASTIC" not in deck and "FREQUENCY" not in deck and "PEEQ" not in deck
    assert "*STEP\n*STATIC\n*BOUNDARY\nNfixed,1,3,0.\n" in deck
    assert deck.endswith("*NODE FILE\nU\n*EL FILE\nS\n*NODE PRINT, NSET=Nfixed, TOTALS=ONLY\nRF\n*END STEP\n")


def test_deck_with_plasticity_has_the_curve_an_incremental_step_and_plastic_strain_output():
    mesh = fem.read_msh(tet_msh())
    points = fem_plastic.curve(235.0, 360.0, 26.0, 210000.0).points
    deck = fem.ccx_input(mesh, STEEL, mesh.face_nodes([1]), {4: [0.0, 0.0, -100.0]}, plastic=points)
    lines = deck.splitlines()
    k = lines.index("*PLASTIC")
    assert lines[k - 2:k + 3] == ["*ELASTIC", "210000,0.3", "*PLASTIC", "235,0", "360,0.258285714"]
    k = lines.index("*STEP, INC=400")
    assert lines[k:k + 3] == ["*STEP, INC=400", "*STATIC", "0.1,1.,1e-5,1."]
    # results once, at the end of the step: displacement, stress and plastic strain at the nodes, the
    # reaction, and the plastic strain at the integration points
    assert lines[lines.index("*CLOAD") + 2:] == [
        "*NODE FILE, FREQUENCY=100000", "U", "*EL FILE, FREQUENCY=100000", "S,PEEQ",
        "*NODE PRINT, NSET=Nfixed, TOTALS=ONLY, FREQUENCY=100000", "RF",
        "*EL PRINT, ELSET=Eall, FREQUENCY=100000", "PEEQ", "*END STEP"]
    assert deck.count("*STEP") == 1 and "NLGEOM" not in deck


def test_deck_unload_adds_a_step_without_the_loads():
    mesh = fem.read_msh(tet_msh())
    points = [(235.0, 0.0), (256.0, 1.0)]
    deck = fem.ccx_input(mesh, STEEL, mesh.face_nodes([1]), {4: [0.0, 0.0, -100.0]}, plastic=points, unload=True)
    lines = deck.splitlines()
    steps = [i for i, ln in enumerate(lines) if ln.startswith("*STEP")]
    assert len(steps) == 2 and deck.count("*END STEP") == 2
    second = lines[steps[1]:]
    assert second[:4] == ["*STEP, INC=400", "*STATIC", "0.1,1.,1e-5,1.", "*CLOAD, OP=NEW"]
    assert second[4] == "*NODE FILE, FREQUENCY=100000" and "*BOUNDARY" not in second  # the supports stay
    assert second.count("PEEQ") == 1 and second[-1] == "*END STEP"
    # unload without plasticity means nothing: an elastic part springs back
    assert fem.ccx_input(mesh, STEEL, mesh.face_nodes([1]), {4: [0.0, 0.0, -100.0]}, unload=True).count("*STEP") == 1


def test_deck_with_plasticity_and_large_deflections_takes_small_steps():
    mesh = fem.read_msh(tet_msh())
    deck = fem.ccx_input(mesh, STEEL, mesh.face_nodes([1]), {4: [0.0, 0.0, -100.0]}, nonlinear=True,
                         plastic=[(235.0, 0.0), (256.0, 1.0)], unload=True)
    assert deck.count("*STEP, NLGEOM, INC=400\n*STATIC\n0.05,1.,1e-5,0.05\n") == 2  # both steps
    assert fem.static_step(True) == ["*STEP, NLGEOM, INC=400", "*STATIC", "0.1,1.,1e-5,1."]  # as before
    assert fem.static_step(False) == ["*STEP", "*STATIC"]


def test_deck_with_general_supports_carries_plasticity_too():
    mesh = fem.read_msh(tet_msh())
    sliding = [fem.Support([1], {3: 0.0}, "sliding"), fem.Support([2], {1: 0.0, 2: 0.0, 3: 0.0})]
    deck = fem.ccx_input(mesh, STEEL, [], {4: [10.0, 0.0, 0.0]}, supports=sliding, plastic=[(235.0, 0.0), (256.0, 1.0)],
                         unload=True, temperature=(20.0, 80.0))
    lines = deck.splitlines()
    assert lines[lines.index("*PLASTIC") + 1:lines.index("*PLASTIC") + 3] == ["235,0", "256,1"]
    assert deck.count("*STEP, INC=400") == 2
    for name in ("NR1", "NR2", "Nfixed"):  # every support's reaction, in both steps
        assert deck.count("*NODE PRINT, NSET=%s, TOTALS=ONLY, FREQUENCY=100000" % name) == 2
    second = lines[[i for i, ln in enumerate(lines) if ln.startswith("*STEP")][1]:]
    assert second[3:6] == ["*CLOAD, OP=NEW", "*TEMPERATURE", "Nall,20"]  # back to where it started
    # natural frequencies and buckling do not know plasticity
    assert "*PLASTIC" not in fem.ccx_input(mesh, STEEL, [], {}, modes=3, supports=sliding, plastic=[(235.0, 0.0)])
    assert "*PLASTIC" not in fem.ccx_input(mesh, STEEL, [], {4: [1.0, 0, 0]}, buckling=2, supports=sliding,
                                           plastic=[(235.0, 0.0), (256.0, 1.0)])


def test_deck_restraint_holds_single_nodes_in_single_directions():
    mesh = fem.read_msh(tet_msh())
    pairs = [(1, 1), (1, 2), (1, 3), (4, 1), (4, 2), (2, 3)]
    deck = fem.ccx_input(mesh, STEEL, [], {3: [5.0, 0.0, 0.0]}, restraint=pairs)
    lines = deck.splitlines()
    k = lines.index("*NSET, NSET=Nfixed")
    assert lines[k + 1] == "1,2,4,"
    k = lines.index("*BOUNDARY")
    assert lines[k + 1:k + 7] == ["1,1,1,0.", "1,2,2,0.", "1,3,3,0.", "4,1,1,0.", "4,2,2,0.", "2,3,3,0."]
    assert "Nfixed,1,3,0." not in deck
    assert "*NODE PRINT, NSET=Nfixed, TOTALS=YES\nRF\n" in deck  # each node's force, to check they carry none


# ----------------------------------------------------------------------
# reading CalculiX's files
# ----------------------------------------------------------------------

STA = """SUMMARY OF JOB INFORMATION
  STEP      INC     ATT  ITRS     TOT TIME     STEP TIME      INC TIME
     1          1     1     2  0.100000E+00  0.100000E+00  0.100000E+00
     1          2     1     4  0.250000E+00  0.250000E+00  0.150000E+00
     1          3     1U    9  0.250000E+00  0.250000E+00  0.225000E+00
     1          3     2     5  0.306250E+00  0.306250E+00  0.562500E-01
     2          1     1     2  0.110000E+01  0.100000E+00  0.100000E+00
"""


def test_sta_file_gives_the_last_converged_share_of_the_load():
    assert fem_plastic.read_sta(STA) == [(1, 1, 0.1), (1, 2, 0.25), (1, 3, 0.30625), (2, 1, 0.1)]
    assert fem_plastic.last_converged(STA) == 0.30625 and fem_plastic.last_converged(STA, 2) == 0.1
    assert fem_plastic.last_converged(STA, 3) is None and fem_plastic.last_converged("") is None


def test_collapse_error_names_the_load_the_part_reached():
    text = str(fem_plastic.collapse_error(STA, False))
    assert "plastic collapse" in text and "at 30.6 % of the loads" in text and "about 0.306 times" in text
    assert "buckl" not in text and "buckles" in str(fem_plastic.collapse_error(STA, True))
    assert "did not converge even for a small part" in str(fem_plastic.collapse_error("", False))
    done = STA.replace("0.306250E+00  0.306250E+00", "0.100000E+01  0.100000E+01")
    assert "while they were taken away" in str(fem_plastic.collapse_error(done, False))
    assert isinstance(fem_plastic.collapse_error(STA, False), ToolError)


DAT = """
                        S T E P       1


                                INCREMENT     9


 total force (fx,fy,fz) for set NFIXED and time  0.1000000E+01

        4.477215E-08 -3.298283E-09  7.050000E+02

 equivalent plastic strain (elem, integ.pnt.,pe)for set EALL and time  0.1000000E+01

         1   1  0.000000E+00
         1   2  2.500000E-03
         1   3  0.000000E+00
         1   4  1.000000E-03
         2   1  4.000000E-08

                        S T E P       2

 total force (fx,fy,fz) for set NFIXED and time  0.2000000E+01

        0.000000E+00  0.000000E+00  0.000000E+00

 equivalent plastic strain (elem, integ.pnt.,pe)for set EALL and time  0.2000000E+01

         1   1  0.000000E+00
         1   2  2.600000E-03
         1   3  0.000000E+00
         1   4  1.000000E-03
"""


def test_integration_point_strains_are_read_per_step():
    loaded, unloaded = fem_plastic.read_element_strains(DAT)
    assert loaded == {1: [0.0, 0.0025, 0.0, 0.001], 2: [4e-08]} and unloaded[1][1] == 0.0026
    assert fem_plastic.read_element_strains("no such table") == []
    assert fem.read_reaction_list(DAT) == [[4.477215e-08, -3.298283e-09, 705.0], [0.0, 0.0, 0.0]]


def test_yielded_share_counts_integration_points_by_volume():
    mesh = one_tet()
    share, peak = fem_plastic.yielded_share(mesh, {1: [0.0, 0.0025, 0.0, 0.001]})
    assert share == approx(0.5) and peak == 0.0025
    assert fem_plastic.yielded_share(mesh, {1: [0.0, 4e-08, 0.0, 0.0]}) == (0.0, 4e-08)  # below the threshold
    assert fem_plastic.yielded_share(mesh, {}) == (0.0, 0.0)


def test_frd_blocks_are_split_by_step_and_plastic_strain_is_clipped():
    blocks = [("DISP", 1.0, {1: [0.1, 0, 0]}), ("STRESS", 1.0, {1: [1.0] * 6}), ("PE", 1.0, {1: [-2e-5], 2: [0.003]}),
              ("ERROR", 1.0, {1: [0.1]}), ("DISP", 2.0, {1: [0.01, 0, 0]}), ("STRESS", 2.0, {1: [0.0] * 6}),
              ("PE", 2.0, {1: [0.0], 2: [0.003]})]
    loaded, unloaded = fem_plastic.split_steps(blocks)
    assert set(loaded) == {"DISP", "STRESS", "PE", "ERROR"} and unloaded["DISP"] == {1: [0.01, 0, 0]}
    assert fem_plastic.nodal_strain(loaded) == {1: 0.0, 2: 0.003}  # extrapolation makes small negative values
    assert fem_plastic.nodal_strain({}) == {} and fem_plastic.split_steps([]) == []


def test_nodal_stress_outside_the_yield_surface_is_brought_back_onto_it():
    c = fem_plastic.curve(235.0, 360.0, 26.0, 210000.0)
    stress = {1: [300.0, 0.0, 0.0, 0.0, 0.0, 0.0], 2: [200.0, 0.0, 0.0, 0.0, 0.0, 0.0],
              3: [400.0, 100.0, 100.0, 50.0, 0.0, 0.0]}
    out = fem_plastic.clamp(stress, {3: 0.1}, c)
    assert fem.von_mises(out[1]) == approx(235.0)  # no plastic strain at the node: the yield strength
    assert sum(out[1][:3]) == approx(300.0)  # the mean stress stays
    assert out[2] is stress[2]  # inside the surface: untouched
    assert fem.von_mises(out[3]) == approx(c.flow_stress(0.1)) and sum(out[3][:3]) == approx(600.0)
    assert out[3][3] / (out[3][0] - 200.0) == approx(50.0 / 200.0)  # the deviator keeps its direction


def test_load_work_is_force_times_displacement():
    forces = {1: [10.0, 0.0, 0.0], 2: [0.0, -5.0, 2.0], 3: [1.0, 1.0, 1.0]}
    assert fem_plastic.load_work(forces, {1: [0.5, 9, 9], 2: [9, 0.1, 1.0]}) == approx(5.0 - 0.5 + 2.0)


# ----------------------------------------------------------------------
# verdicts
# ----------------------------------------------------------------------

def plastic_summary(strain, ratio, elements=None, hardening=None):
    mesh = fem.read_msh(tet_msh())
    hardening = hardening or fem_plastic.curve(235.0, 360.0, 26.0, 210000.0)
    nodal = {n: 0.0 for n in mesh.nodes}
    nodal[4] = strain
    elements = {1: [0.0, 0.0, 0.0, strain]} if elements is None else elements
    return fem_plastic.summarize(mesh, hardening, nodal, elements, ratio, 235.0, 400.0, 0.2, 1.0, 17.3)


def test_verdict_goes_from_no_yielding_to_tearing():
    none = plastic_summary(0.0, 1.0)
    assert none["yielded"] is False and none["state"] == "none" and "linear result stands" in none["verdict"]
    assert none["max_plastic_strain_percent"] == 0 and none["first_yield_load_factor"] == approx(0.588, abs=1e-3)

    local = plastic_summary(0.004, 1.03)
    assert local["state"] == "local" and local["verdict"].startswith("local yielding at Face2, Face3, Face4")
    assert local["max_plastic_strain_percent"] == 0.4 and local["location_mm"] == [0.0, 0.0, 10.0]
    assert local["yielded_volume_percent"] == 25.0 and local["deflection_ratio"] == 1.03
    assert local["elongation_at_break_percent"] == 26 and "notes" not in local
    assert local["linear"] == {"max_von_mises_mpa": 400.0, "max_displacement_mm": 0.2}

    spread = plastic_summary(0.01, 1.4)
    assert spread["state"] == "spread" and "1.4 times as much as an elastic one" in spread["verdict"]
    through = plastic_summary(0.05, 2.0)  # twice the elastic deflection
    assert through["state"] == "through" and through["verdict"].startswith("yields through a section")
    tears = plastic_summary(0.3, 1.02)  # beyond the elongation at break, however local
    assert tears["state"] == "tears" and "(30 %)" in tears["verdict"] and "(26 %)" in tears["verdict"]
    assert plastic_summary(0.25, 1.02)["state"] == "local"


def test_verdict_for_moved_faces_compares_the_force_they_meet():
    mesh = fem.read_msh(tet_msh())
    curve = fem_plastic.curve(235.0, 360.0, 26.0, 210000.0)
    nodal = {n: 0.0 for n in mesh.nodes}
    nodal[4] = 0.009

    def moved(ratio):
        return fem_plastic.summarize(mesh, curve, nodal, {1: [0.0, 0.0, 0.0, 0.009]}, ratio, 235.0, 2100.0, 0.5, 1.0,
                                     17.3, moved=True)

    through = moved(8.78)  # the faces meet 1 / 8.78 of the force an elastic part would push back with
    assert through["state"] == "through" and through["force_ratio"] == 0.114 and "deflection_ratio" not in through
    assert "meet only 11.4 % of the force an elastic part would push back with" in through["verdict"]
    assert "not fit for this load" not in through["verdict"]  # there is no load: the movement is given
    spread = moved(1.25)
    assert spread["state"] == "spread" and spread["force_ratio"] == 0.8 and "80 % of the force" in spread["verdict"]
    assert moved(1.02)["state"] == "local" and "notes" not in moved(1.02)


def test_work_of_the_forces_on_moved_faces():
    held = fem.Support([1], {1: 0.0, 2: 0.0, 3: 0.0})
    pushed = fem.Support([2], {1: 0.5, 3: -0.25}, "displacement")
    # one total per support, then the total of all; a step in increments prints the sets again
    printed = [[-900.0, 0.0, 1.0], [900.0, 5.0, -40.0], [0.0, 5.0, -39.0],
               [-1000.0, 0.0, 2.0], [1000.0, 7.0, -80.0], [0.0, 7.0, -78.0]]
    assert fem_plastic.moved_work([held, pushed], printed, 2) == approx(1000.0 * 0.5 + 80.0 * 0.25)
    assert fem_plastic.moved_work([held, pushed], printed[:3], 2) == approx(900.0 * 0.5 + 40.0 * 0.25)
    assert fem_plastic.moved_work([held, pushed], printed[:2], 2) == 0.0  # not all printed: no comparison
    assert fem_plastic.moved_work([held], [[1.0, 2.0, 3.0], [1.0, 2.0, 3.0]], 1) == 0.0  # nothing moved


def test_verdict_without_load_work_or_elongation():
    mixed = plastic_summary(0.004, None)  # forces and moved faces together: nothing to compare
    assert mixed["state"] == "spread" and "deflection_ratio" not in mixed and "force_ratio" not in mixed
    assert "25 % of the volume has yielded" in mixed["verdict"] and "not judged" in mixed["verdict"]
    assert any("judged by the yielded volume alone" in note for note in mixed["notes"])
    small = plastic_summary(0.004, None, elements={1: [0.004] + [0.0] * 11})  # a twelfth of the volume
    assert small["state"] == "local" and small["yielded_volume_percent"] == approx(8.33, abs=0.01)
    assert any("judged by the yielded volume alone" in note for note in small["notes"])
    flat = fem_plastic.curve(235.0, None, None, 210000.0)
    out = plastic_summary(5.0, 1.0, hardening=flat)
    assert out["state"] == "local" and "elongation_at_break_percent" not in out  # nothing to tear against
    assert any("tensile_strength_mpa and elongation_percent" in note for note in out["notes"])
    # nodal values that are only extrapolation noise: no integration point has yielded
    assert plastic_summary(1e-5, 1.0, elements={1: [0.0, 0.0, 0.0, 0.0]})["state"] == "none"


def test_no_yielding_with_unload_leaves_nothing():
    out = fem_plastic.no_yielding(235.0, 200.0, True)
    assert out["first_yield_load_factor"] == 1.18 and out["permanent"]["max_displacement_mm"] == 0.0
    assert "permanent" not in fem_plastic.no_yielding(235.0, 200.0, False)


def test_permanent_set_reports_what_stays_and_where():
    mesh = fem.read_msh(tet_msh())
    disp = {n: [0.0, 0.0, 0.0] for n in mesh.nodes}
    disp[4] = [0.0, 0.03, -0.04]
    out = fem_plastic.permanent(mesh, disp, {1: 80.0, 2: 12.0}, 1.0, 17.3)
    assert out["max_displacement_mm"] == 0.05 and out["vector_mm"] == [0.0, 0.03, -0.04]
    assert out["location_mm"] == [0.0, 0.0, 10.0] and out["max_residual_stress_mpa"] == 80.0
    assert out["residual_stress_at"]["location_mm"] == [0.0, 0.0, 0.0]


def test_a_plastic_result_has_no_safety_factor_against_yield():
    sol = bar_solution(fixed_peak=False)
    sol.von_mises[4] = 240.0
    out = fem.summarize(sol, STEEL, [1], [0.0, 0.0, -100.0], 1.0, 17.3, 10.0, plastic=True)
    assert out["safety"]["safety_factor"] is None and out["safety"]["yield_strength_mpa"] == 235.0
    assert "does not apply" in out["safety"]["note"] and "warnings" not in out
    line = fem_tools._summary_line("Bar", dict(out, plasticity=plastic_summary(0.004, 1.03)))
    assert "safety factor" not in line and "Plastic analysis: local yielding" in line
    assert "(largest plastic strain 0.4 %)" in line
    # the linear result above yield still warns, and now says what to do about it
    linear = fem.summarize(sol, STEEL, [1], [0.0, 0.0, -100.0], 1.0, 17.3, 10.0)
    assert linear["safety"]["safety_factor"] == approx(0.979)
    assert any("plasticity=true" in w for w in linear["warnings"])


def test_reported_faces_get_their_plastic_strain_instead_of_a_safety_factor():
    sol = bar_solution(fixed_peak=False)
    out = fem.summarize(sol, STEEL, [1], [0.0, 0.0, -100.0], 1.0, 17.3, 10.0, report_faces=[2, 4], plastic=True)
    assert all("safety_factor" in row for row in out["faces"])  # as face_report writes them
    rows = out["faces"] + [{"face": "Face9", "note": "no mesh nodes on this face"}]
    fem_plastic.face_rows(sol.mesh, {4: 0.0125, 6: 0.5, 5: 0.02}, rows)  # node 4 on both, 5 on Face2, 6 on neither
    assert [row.get("max_plastic_strain_percent") for row in rows] == [2.0, 1.25, None]
    assert not any("safety_factor" in row for row in rows) and rows[2] == {"face": "Face9", "note": rows[2]["note"]}
    fem_plastic.face_rows(sol.mesh, {}, rows)
    assert rows[0]["max_plastic_strain_percent"] == 0


def test_summary_line_tells_what_stays_after_unloading():
    out = fem.summarize(bar_solution(fixed_peak=False), STEEL, [1], [0.0, 0.0, -100.0], 1.0, 17.3, 10.0, plastic=True)
    p = plastic_summary(0.004, 1.03)
    p["permanent"] = {"max_displacement_mm": 0.012, "max_residual_stress_mpa": 55.0}
    assert "After unloading 0.012 mm of deformation stays, with residual stress up to 55 MPa." in \
        fem_tools._summary_line("Bar", dict(out, plasticity=p))
    line = fem_tools._summary_line("Bar", dict(out, plasticity=fem_plastic.no_yielding(235.0, 200.0, True)))
    assert "no yielding" in line and line.endswith("After unloading nothing stays.")


def test_plastic_strain_plot_values_are_percent():
    sol = bar_solution(fixed_peak=False)
    sol.plastic_strain = {4: 0.0125}
    values, title, unit = fem_tools._plot_values(sol, "plastic_strain")
    assert values[4] == 1.25 and values[1] == 0.0 and set(values) == set(sol.von_mises)
    assert title == "EQUIVALENT PLASTIC STRAIN" and unit == "PERCENT"
    del sol.plastic_strain  # nothing yielded: zero everywhere, still a plot
    assert set(fem_tools._plot_values(sol, "plastic_strain")[0].values()) == {0.0}


# ----------------------------------------------------------------------
# inertia relief: the mass matrix
# ----------------------------------------------------------------------

def _integral(powers):
    """Integral of L1^a L2^b L3^c L4^d over a tetrahedron, over its volume: 6 a! b! c! d! / (a+b+c+d+3)!"""
    top = 6.0
    for p in powers:
        top *= math.factorial(p)
    return top / math.factorial(sum(powers) + 3)


def _shape_functions():
    """The ten shape functions as polynomials in the volume coordinates: {(a, b, c, d): coefficient}."""
    out = []
    for i in range(4):  # a corner: L (2 L - 1)
        two, one = [0] * 4, [0] * 4
        two[i], one[i] = 2, 1
        out.append({tuple(two): 2.0, tuple(one): -1.0})
    for a, b in fem._TET_EDGES:  # a mid-side node: 4 La Lb
        p = [0] * 4
        p[a] += 1
        p[b] += 1
        out.append({tuple(p): 4.0})
    return out


def test_mass_matrix_is_the_integral_of_the_shape_function_products():
    shapes = _shape_functions()
    m = fem_relief.tet_mass_matrix()
    for i, j in product(range(10), range(10)):
        exact = sum(ci * cj * _integral([pi[k] + pj[k] for k in range(4)])
                    for pi, ci in shapes[i].items() for pj, cj in shapes[j].items())
        assert m[i][j] == approx(420.0 * exact, abs=1e-9), (i, j)
    assert [sum(row) for row in m] == [-21] * 4 + [84] * 6  # -1/20 and 1/5 of the mass, as fem.body_loads
    assert sum(sum(row) for row in m) == 420


def test_rigid_body_shares_are_the_mass_matrix_times_the_positions():
    mesh = one_tet(SKEW)
    body = fem_relief.rigid_body(mesh, 7850.0)
    k = 7850e-12 * fem.tet_volume(mesh, mesh.tets[0]) / 420.0
    m = fem_relief.tet_mass_matrix()
    for i in range(10):
        assert body.weight[i + 1] == approx(k * sum(m[i]))
        for axis in range(3):
            direct = k * sum(m[i][j] * (mesh.nodes[j + 1][axis] - body.centre[axis]) for j in range(10))
            assert body.moment[i + 1][axis] == approx(direct, abs=1e-18)
    assert sum(body.weight.values()) == approx(body.mass_t)
    for axis in range(3):
        assert sum(s[axis] for s in body.moment.values()) == approx(0.0, abs=1e-18)


def test_mass_centre_and_inertia_of_a_tetrahedron():
    body = fem_relief.rigid_body(one_tet(), 7850.0)
    mass = 7850e-12 * 1000.0 / 6.0  # tonnes: density x a b c / 6
    assert body.mass_t == approx(mass)
    assert body.centre == approx((2.5, 2.5, 2.5))  # a quarter of the way up from each face
    # about the centre of mass, a corner tetrahedron with legs a, b, c along the axes has
    # Ixx = 3 m (b^2 + c^2) / 80 and Ixy = m a b / 80
    for i, j in product(range(3), range(3)):
        assert body.inertia[i][j] == approx(mass * (7.5 if i == j else 1.25), rel=1e-9)
    # twice the density, twice everything
    heavy = fem_relief.rigid_body(one_tet(), 15700.0)
    assert heavy.mass_t == approx(2 * mass) and heavy.inertia[0][1] == approx(2 * body.inertia[0][1])
    with pytest.raises(ToolError, match="needs the material's density"):
        fem_relief.rigid_body(one_tet(), 0.0)


# ----------------------------------------------------------------------
# inertia relief: balancing the loads
# ----------------------------------------------------------------------

def _solve(matrix, rhs):
    """Gaussian elimination with pivoting (a small dense system)."""
    n = len(rhs)
    a = [list(row) + [rhs[i]] for i, row in enumerate(matrix)]
    for col in range(n):
        pivot = max(range(col, n), key=lambda r: abs(a[r][col]))
        assert abs(a[pivot][col]) > 1e-12, "singular"
        a[col], a[pivot] = a[pivot], a[col]
        for r in range(col + 1, n):
            f = a[r][col] / a[col][col]
            for c in range(col, n + 1):
                a[r][c] -= f * a[col][c]
    x = [0.0] * n
    for r in range(n - 1, -1, -1):
        x[r] = (a[r][n] - sum(a[r][c] * x[c] for c in range(r + 1, n))) / a[r][r]
    return x


def test_inertia_forces_balance_the_loads():
    mesh = one_tet(SKEW)
    body = fem_relief.rigid_body(mesh, 2700.0)
    forces = {1: [100.0, -20.0, 5.0], 7: [0.0, 40.0, 0.0], 9: [-3.0, 0.0, 60.0]}
    total, moment = fem_relief.resultant(mesh, forces, body.centre)
    assert total == approx([97.0, 20.0, 65.0])
    balanced, info = fem_relief.balance(mesh, body, forces)
    # a = F / m, and I alpha = M about the centre of mass
    assert info["force"] == approx(total) and info["moment"] == approx(moment)
    assert info["acceleration"] == approx([c / body.mass_t for c in total])
    assert info["angular"] == approx(_solve(body.inertia, moment))
    for i in range(3):
        assert sum(body.inertia[i][j] * info["angular"][j] for j in range(3)) == approx(moment[i])
    # with the inertia forces -m_i a - alpha x s_i on every node nothing is left
    left, left_moment = fem_relief.resultant(mesh, balanced, body.centre)
    assert left == approx([0, 0, 0], abs=1e-9) and left_moment == approx([0, 0, 0], abs=1e-8)
    assert info["residual_force"] == left and info["residual_moment"] == left_moment
    assert set(balanced) == set(mesh.nodes) and forces[1] == [100.0, -20.0, 5.0]  # the loads are not changed
    for n in mesh.nodes:
        spin = fem._cross(info["angular"], body.moment[n])
        given = forces.get(n, [0.0, 0.0, 0.0])
        for i in range(3):
            assert balanced[n][i] == approx(given[i] - body.weight[n] * info["acceleration"][i] - spin[i])


def test_a_force_through_the_centre_of_mass_does_not_turn_the_part_and_a_couple_does_not_push_it():
    mesh = one_tet()
    body = fem_relief.rigid_body(mesh, 7850.0)
    # a uniform body force (gravity) acts at the centre of mass
    weight, _ = fem.body_loads(mesh, 7850.0, (0.0, 0.0, -9810.0))
    balanced, info = fem_relief.balance(mesh, body, weight)
    assert info["acceleration"] == approx([0.0, 0.0, -9810.0]) and info["angular"] == approx([0, 0, 0], abs=1e-6)
    for f in balanced.values():  # free fall: gravity and inertia cancel at every node
        assert f == approx([0, 0, 0], abs=1e-15)
    couple = {2: [0.0, 50.0, 0.0], 3: [0.0, -50.0, 0.0]}  # 50 N at x = 10 against 50 N at x = 0: 500 N mm about z
    _, info = fem_relief.balance(mesh, body, couple)
    assert info["acceleration"] == approx([0, 0, 0], abs=1e-9) and info["moment"] == approx([0, 0, 500.0])
    assert fem.norm(info["angular"]) > 0


def test_spin_loads_are_the_centrifugal_field_through_the_mass_matrix():
    mesh = one_tet(SKEW)
    body = fem_relief.rigid_body(mesh, 7850.0)
    omega = 3000 * 2 * math.pi / 60
    forces = fem_relief.spin_loads(body, 3000.0, (0.0, 0.0, 2.0))
    total, moment = fem_relief.resultant(mesh, forces, body.centre)
    assert total == approx([0, 0, 0], abs=1e-9)  # the axis goes through the centre of mass
    # the moment of the centrifugal forces is -omega x (I omega): zero only for a balanced part
    spin = [0.0, 0.0, omega]
    h = [sum(body.inertia[i][j] * spin[j] for j in range(3)) for i in range(3)]
    assert moment == approx([-c for c in fem._cross(spin, h)], rel=1e-9)
    for n, f in forces.items():
        assert f[2] == approx(0.0, abs=1e-12)  # nothing along the axis
        assert f[:2] == approx([omega ** 2 * body.moment[n][0], omega ** 2 * body.moment[n][1]])
    # added to loads that are there already
    more = fem_relief.spin_loads(body, 3000.0, (0.0, 0.0, 1.0), {1: [1.0, 0.0, 0.0]})
    assert more[1][0] == approx(forces[1][0] + 1.0)
    with pytest.raises(ToolError):
        fem_relief.spin_loads(body, 3000.0, (0.0, 0.0, 0.0))


def test_restraint_stops_the_six_rigid_movements_and_nothing_else():
    for corners in (None, SKEW):
        mesh = one_tet(corners) if corners else one_tet()
        body = fem_relief.rigid_body(mesh, 7850.0)
        pairs = fem_relief.restraint(mesh, body)
        assert len(pairs) == 6 and len(set(pairs)) == 6
        nodes = [n for n, _dof in pairs]
        assert [nodes.count(n) for n in dict.fromkeys(nodes)] == [3, 2, 1]
        # a rigid movement t + theta x r moves a node by t_d + theta . (r x e_d) along direction d: the six
        # held directions must leave only t = theta = 0
        rows = []
        for n, dof in pairs:
            e = [1.0 if i == dof - 1 else 0.0 for i in range(3)]
            rows.append(e + list(fem._cross(mesh.nodes[n], e)))
        assert _solve(rows, [0.0] * 6) == approx([0.0] * 6)


def test_displacements_are_reported_without_the_rigid_body_share():
    mesh = one_tet(SKEW)
    body = fem_relief.rigid_body(mesh, 7850.0)
    bend = {n: [1e-3 * p[1] * p[1], 0.0, 2e-4 * p[0] * p[2]] for n, p in mesh.nodes.items()}  # some deformation
    base, shift, turn = fem_relief.mean_axes(mesh, body, bend)
    # what is left has no mean displacement and no mean rotation
    again, shift2, turn2 = fem_relief.mean_axes(mesh, body, base)
    assert shift2 == approx([0, 0, 0], abs=1e-12) and turn2 == approx([0, 0, 0], abs=1e-12)
    # moving the part as a whole (another choice of restrained nodes) changes nothing
    t, theta = (0.3, -0.2, 0.1), (1e-3, 2e-3, -5e-4)
    moved = {}
    for n, u in bend.items():
        rot = fem._cross(theta, fem._sub(mesh.nodes[n], body.centre))
        moved[n] = [u[i] + t[i] + rot[i] for i in range(3)]
    out, shift3, turn3 = fem_relief.mean_axes(mesh, body, moved)
    for n in mesh.nodes:
        assert out[n] == approx(base[n], abs=1e-12)
    assert [shift3[i] - shift[i] for i in range(3)] == approx(t) and \
        [turn3[i] - turn[i] for i in range(3)] == approx(theta)


RELIEF_DAT = """
                        S T E P       1

 forces (fx,fy,fz) for set NFIXED and time  0.1000000E+01

         1  3.202471E-02 -1.125802E-08  1.125937E-08
         4  3.204458E-02  9.777851E-09 -7.771482E-15
         8  3.204541E-02  1.480802E-09 -1.125676E-08

 total force (fx,fy,fz) for set NFIXED and time  0.1000000E+01

        9.611470E-02  0.000000E+00  0.000000E+00
"""


def test_restraint_forces_are_read_and_checked_against_the_loads_on_the_same_nodes():
    table = fem_relief.read_node_forces(RELIEF_DAT)
    assert table == {1: [0.03202471, -1.125802e-08, 1.125937e-08], 4: [0.03204458, 9.777851e-09, -7.771482e-15],
                     8: [0.03204541, 1.480802e-09, -1.125676e-08]}
    assert fem.read_reaction_list(RELIEF_DAT) == [[0.0961147, 0.0, 0.0]]  # the total is still found
    pairs = [(1, 1), (1, 2), (1, 3), (8, 2), (8, 3), (4, 2)]
    # CalculiX prints the element forces at a node: less the load put on that node, the restraint's share
    held = fem_relief.restraint_reactions(table, {1: [0.03202476, 0.0, 0.0]}, pairs)
    assert held == approx([-5e-08, -1.125802e-08, 1.125937e-08, 1.480802e-09, -1.125676e-08, 9.777851e-09], abs=1e-12)
    assert fem_relief.restraint_reactions({}, {}, pairs) is None and fem_relief.read_node_forces("") == {}


def test_inertia_relief_summary_gives_the_acceleration_in_si_units():
    mesh = one_tet()
    body = fem_relief.rigid_body(mesh, 7850.0)
    info = {"force": [100.0, 0.0, 1e-13], "moment": [0.0, 0.0, 2500.0], "acceleration": [100.0 / body.mass_t, 0.0, 0.0],
            "angular": [0.0, 0.0, 4000.0]}
    out = fem_relief.summary(body, info, [1e-7, -2e-7, 0.0, 0.0, 0.0, 0.0], 100.0)
    assert out["mass_kg"] == approx(7850e-9 * 1000.0 / 6.0, rel=1e-3)
    assert out["net_force_n"] == [100.0, 0.0, 0.0]  # rounding noise is shown as nothing
    assert out["net_moment_n_m"] == [0.0, 0.0, 2.5]
    assert out["acceleration_m_s2"][0] == approx(100.0 / (body.mass_t * 1000.0) / 1000.0 * 1000.0, rel=1e-3)
    assert out["angular_acceleration_rad_s2"] == [0.0, 0.0, 4000.0]
    assert out["restraint_reaction_n"] == 2e-07 and out["restraint_reaction_percent"] == 2e-07
    assert "rigid body" in out["displacement_reference"] and out["about"].startswith("the centre of mass")
    assert "restraint_reaction_n" not in fem_relief.summary(body, info, None, 100.0)


# ----------------------------------------------------------------------
# the tool
# ----------------------------------------------------------------------

def test_tool_schema_has_the_new_inputs():
    tool = build_registry().get("analyze_stress")
    props = tool.parameters["properties"]
    for name in ("plasticity", "unload", "inertia_relief"):
        assert props[name]["type"] == "boolean" and props[name]["default"] is False
    assert props["elongation_percent"]["type"] == "number"
    assert props["tangent_modulus_gpa"]["type"] == "number" and props["tangent_modulus_gpa"]["minimum"] == 0
    assert props["hardening_curve"]["items"]["minItems"] == props["hardening_curve"]["items"]["maxItems"] == 2
    assert props["gravity_direction"]["type"] == "array"
    assert "plastic_strain" in props["plot"]["enum"]
    text = " ".join(tool.description.split())
    assert "plasticity" in text and "inertia_relief" in text and "(no plasticity)" not in text


def test_refusals_come_before_anything_is_meshed(box):  # noqa: F811
    ctx, _obj = box()
    base = {"object": "Beam", "material": "S235",
            "loads": [{"faces": ["Face2"], "force": 100, "direction": [0, 0, -1]}]}

    def refused(**more):
        with pytest.raises(ToolError) as err:
            fem_tools.analyze(ctx, dict(base, **more))
        return str(err.value)

    held = {"fixed_faces": ["Face1"]}
    assert "unload belongs to a plastic analysis" in refused(unload=True, **held)
    assert "plot='plastic_strain' needs plasticity=true" in refused(plot="plastic_strain", **held)
    assert "plasticity does not go with fatigue" in refused(plasticity=True, fatigue={"stress_ratio": 0}, **held)
    assert "plasticity does not go with check_convergence" in refused(plasticity=True, check_convergence=True, **held)
    assert "plasticity does not go with temperature_change" in refused(plasticity=True, temperature_change=40, **held)
    assert "plasticity does not go with inertia_relief" in refused(plasticity=True, inertia_relief=True)
    assert "plasticity does not go with unload with displacements" in refused(
        plasticity=True, unload=True, fixed_faces=["Face1"], displacements=[{"faces": ["Face4"], "z": -1.0}])
    assert "plasticity needs a yield strength" in refused(plasticity=True, material="grey cast iron", **held)
    curve = [[235, 0], [360, 0.15]]
    assert "tangent_modulus_gpa belongs to a plastic analysis" in refused(tangent_modulus_gpa=2.1, **held)
    assert "hardening_curve belongs to a plastic analysis" in refused(hardening_curve=curve, **held)
    assert "not both" in refused(plasticity=True, tangent_modulus_gpa=2.1, hardening_curve=curve, **held)
    assert "tangent_modulus_gpa is the slope" in refused(plasticity=True, tangent_modulus_gpa=500, **held)
    assert "must not fall" in refused(plasticity=True, hardening_curve=[[235, 0], [200, 0.1]], **held)
    for analysis in ("modal", "buckling"):
        assert "plasticity belongs to a static analysis" in refused(plasticity=True, analysis=analysis, **held)
        assert "inertia_relief belongs to a static analysis" in refused(inertia_relief=True, analysis=analysis)
    # a free part has no supports, and needs a mass
    for key, value in (("fixed_faces", ["Face1"]), ("symmetry_faces", ["Face3"]),
                       ("supports", [{"faces": ["Face1"], "fix": ["z"]}]),
                       ("displacements", [{"faces": ["Face1"], "x": 0}]),
                       ("springs", [{"faces": ["Face1"], "stiffness": 10}])):
        assert ("leave out %s" % key) in refused(inertia_relief=True, **{key: value})
    assert "inertia_relief does not go with large_deflection" in refused(inertia_relief=True, large_deflection=True)
    assert "inertia_relief does not go with temperature_change" in refused(inertia_relief=True, temperature_change=40)
    # the thermal stress of a heat analysis is elastic and needs supports: not with either of the two
    assert "has no heat analysis yet" in refused(plasticity=True, heat_analysis=True, **held)
    case = heat.HeatCase([heat.FaceTemperature([1], 20.0), heat.FaceTemperature([2], 120.0)], [], [], [], 0.0)
    heat_tools.store_result(_obj, _obj.Shape, {"analysis": "steady"}, case, heat.ThermalMaterial("Steel", 50.0))
    assert "plasticity does not go with heat_analysis" in refused(plasticity=True, heat_analysis=True, **held)
    message = refused(inertia_relief=True, heat_analysis=True, loads=[])
    assert "inertia_relief does not go with temperature_change, temperatures or heat_analysis" in message
    assert "inertia relief (the part's mass balances the loads) needs a density" in refused(
        inertia_relief=True, material=None, youngs_modulus_gpa=210, poisson_ratio=0.3)
    assert "gravity_direction must not be [0, 0, 0]" in refused(gravity_direction=[0, 0, 0], **held)
    assert "no supports" in refused()  # without inertia relief a part still needs supports


@pytest.mark.skipif(not HAVE_SOLVER, reason="gmsh and ccx are not installed")
def test_plastic_bar_end_to_end_without_freecad(box):  # noqa: F811
    ctx, _obj = box(50.0, 10.0, 10.0)
    out = fem_tools.analyze(ctx, {"object": "Beam", "symmetry_faces": ["Face1", "Face3", "Face5"], "material": "S235",
                                  "mesh": "coarse", "plasticity": True, "unload": True, "plot": "plastic_strain",
                                  "loads": [{"faces": ["Face2"], "force": 30000, "direction": [1, 0, 0]}]})
    r = out.data
    strain = (300.0 - 235.0) / (125.0 / (0.26 - 360.0 / 210000.0))  # (stress - Re) / H = 0.1343
    assert r["plasticity"]["max_plastic_strain_percent"] == approx(100 * strain, rel=0.01)
    assert r["plasticity"]["state"] == "through" and r["plasticity"]["yielded_volume_percent"] == approx(100.0)
    assert r["plasticity"]["permanent"]["vector_mm"][0] == approx(50 * strain, rel=0.01)
    assert r["plasticity"]["permanent"]["max_residual_stress_mpa"] < 0.01
    assert r["safety"]["safety_factor"] is None and len(out.images) == 1
    # below yield the plastic solution is not needed, and beyond the tensile strength there is none
    r = fem_tools.analyze(ctx, {"object": "Beam", "symmetry_faces": ["Face1", "Face3", "Face5"], "material": "S235",
                                "mesh": "coarse", "plasticity": True, "plot": "none",
                                "loads": [{"faces": ["Face2"], "force": 20000, "direction": [1, 0, 0]}]}).data
    assert r["plasticity"]["state"] == "none" and r["safety"]["safety_factor"] == approx(1.175, rel=0.01)
    with pytest.raises(ToolError, match="plastic collapse: the solution stopped converging at 90 % of the loads"):
        fem_tools.analyze(ctx, {"object": "Beam", "symmetry_faces": ["Face1", "Face3", "Face5"], "material": "S235",
                                "mesh": "coarse", "plasticity": True, "plot": "none",
                                "loads": [{"faces": ["Face2"], "force": 40000, "direction": [1, 0, 0]}]})


@pytest.mark.skipif(not HAVE_SOLVER, reason="gmsh and ccx are not installed")
def test_plastic_bar_with_a_given_hardening_end_to_end_without_freecad(box):  # noqa: F811
    ctx, _obj = box(50.0, 10.0, 10.0)
    bar = {"object": "Beam", "symmetry_faces": ["Face1", "Face3", "Face5"], "material": "S235", "mesh": "coarse",
           "plasticity": True, "unload": True, "plot": "none",
           "loads": [{"faces": ["Face2"], "force": 30000, "direction": [1, 0, 0]}]}  # 300 MPa
    # a measured curve: its first point is the yield strength, in place of the library's 235 MPa
    r = fem_tools.analyze(ctx, dict(bar, hardening_curve=[[250, 0], [350, 0.05], [400, 0.2]])).data
    strain = 0.05 * (300.0 - 250.0) / (350.0 - 250.0)  # 0.025
    assert r["plasticity"]["max_plastic_strain_percent"] == approx(100 * strain, rel=0.01)
    assert r["plasticity"]["permanent"]["vector_mm"][0] == approx(50 * strain, rel=0.01)
    assert r["plasticity"]["first_yield_load_factor"] == approx(250.0 / 300.0, rel=0.01)
    assert "the given hardening curve: 3 points" in r["plasticity"]["hardening"]
    assert r["material"]["yield_strength_mpa"] == 250
    assert any("the curve's value is used as the yield strength" in n for n in r["material"]["notes"])
    # linear hardening with a tangent modulus of 2.1 GPa, flat from the tensile strength (360 MPa) on
    r = fem_tools.analyze(ctx, dict(bar, tangent_modulus_gpa=2.1)).data
    strain = (300.0 - 235.0) / (210000.0 * 2100.0 / (210000.0 - 2100.0))  # 0.03064
    assert r["plasticity"]["max_plastic_strain_percent"] == approx(100 * strain, rel=0.01)
    assert r["plasticity"]["permanent"]["vector_mm"][0] == approx(50 * strain, rel=0.01)
    assert "tangent modulus of 2.1 GPa" in r["plasticity"]["hardening"]
    assert r["material"]["yield_strength_mpa"] == 235 and "notes" not in r["material"]
    # a material without a yield strength takes the curve's: below it nothing yields, and the safety
    # factor is against that yield strength, not against fracture
    r = fem_tools.analyze(ctx, dict(bar, material="grey cast iron", unload=False,
                                    hardening_curve=[[400, 0], [450, 0.05]])).data
    assert r["plasticity"]["state"] == "none" and r["safety"]["safety_factor"] == approx(400.0 / 300.0, rel=0.01)
    assert r["material"]["yield_strength_mpa"] == 400


@pytest.mark.skipif(not HAVE_SOLVER, reason="gmsh and ccx are not installed")
def test_inertia_relief_end_to_end_without_freecad(box):  # noqa: F811
    ctx, _obj = box(100.0, 10.0, 10.0)
    out = fem_tools.analyze(ctx, {"object": "Beam", "inertia_relief": True, "material": "S235", "mesh": "coarse",
                                  "loads": [{"faces": ["Face1"], "force": 1000, "direction": [1, 0, 0]}]})
    r = out.data
    relief = r["inertia_relief"]
    assert relief["mass_kg"] == approx(0.0785)
    assert relief["acceleration_m_s2"] == approx([1000 / 0.0785, 0, 0], rel=1e-3)  # F / m
    assert relief["restraint_reaction_percent"] < 1e-4 and r["equilibrium_error_percent"] < 1e-4
    assert r["stress"]["max_von_mises_mpa"] == approx(10.0, rel=0.02)  # F / A at the pushed end, falling to zero
    assert r["displacement"]["vector_mm"][0] == approx(1000 * 100 / (3 * 210000.0 * 100), rel=0.02)  # F L / (3 E A)
    assert r["supports"] == ["none: a free part, its inertia balances the loads (inertia relief)"]
    assert len(out.images) == 1
    # spinning about its centre: rho omega^2 L^2 / 8 in the middle
    omega = 6000 * 2 * math.pi / 60
    r = fem_tools.analyze(ctx, {"object": "Beam", "inertia_relief": True, "material": "S235", "mesh": "coarse",
                                "plot": "none", "rotation": {"rpm": 6000, "axis": [0, 0, 1]}}).data
    assert r["stress"]["max_von_mises_mpa"] == approx(7850 * omega ** 2 * 0.1 ** 2 / 8 / 1e6, rel=0.02)
    assert r["inertia_relief"]["angular_acceleration_rad_s2"] == approx([0, 0, 0], abs=1e-6)
