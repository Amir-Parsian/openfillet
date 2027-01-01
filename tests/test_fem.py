"""Stress analysis (analyze_stress): mesh reading, loads, solver input, results, plots (no FreeCAD needed).

The end-to-end tests at the bottom run the real Gmsh and CalculiX when they are on PATH (a fake
object stands in for FreeCAD); they are skipped otherwise. tests/freecad/test_fem_freecad.py runs
the tool on real FreeCAD parts."""

import math
import os
import shutil

import pytest

from openfillet.tools import ToolError, build_registry
from openfillet.tools import fem
from openfillet.tools import fem_tools
from openfillet.scene import fem_plot
from openfillet.scene.png import decode_png
from openfillet.scene.raster import Camera

# ----------------------------------------------------------------------
# a single 10-node tetrahedron, written the way Gmsh writes it
# ----------------------------------------------------------------------

CORNERS = {1: (0.0, 0.0, 0.0), 2: (10.0, 0.0, 0.0), 3: (0.0, 10.0, 0.0), 4: (0.0, 0.0, 10.0)}


def _mid(a, b):
    pa, pb = CORNERS[a], CORNERS[b]
    return tuple((pa[k] + pb[k]) / 2.0 for k in range(3))


# Gmsh's 10-node tetrahedron: edges 0-1, 1-2, 2-0, 3-0, 3-2, 3-1 (nodes 5..10 here)
GMSH_EDGES = ((1, 2), (2, 3), (3, 1), (4, 1), (4, 3), (4, 2))


def tet_msh(swap_last=False, face_tris=True):
    nodes = dict(CORNERS)
    for k, (a, b) in enumerate(GMSH_EDGES):
        nodes[5 + k] = _mid(a, b)
    mid = {frozenset(e): 5 + k for k, e in enumerate(GMSH_EDGES)}
    conn = [1, 2, 3, 4] + [5 + k for k in range(6)]
    if swap_last:
        conn[8], conn[9] = conn[9], conn[8]
    lines = ["$MeshFormat", "2.2 0 8", "$EndMeshFormat", "$Nodes", str(len(nodes))]
    lines += ["%d %g %g %g" % (n, p[0], p[1], p[2]) for n, p in sorted(nodes.items())]
    lines += ["$EndNodes"]
    elems = []
    if face_tris:
        # the four faces as 6-node triangles, deliberately with mixed orientation; face numbers 1..4
        for face, (a, b, c) in enumerate(((1, 2, 3), (1, 4, 2), (2, 4, 3), (1, 3, 4)), 1):
            if face % 2 == 0:
                a, b = b, a
            ab, bc, ca = mid[frozenset((a, b))], mid[frozenset((b, c))], mid[frozenset((c, a))]
            elems.append("%d 9 2 %d %d %d %d %d %d %d %d" % (len(elems) + 1, face, face, a, b, c, ab, bc, ca))
    elems.append("%d 11 2 1 1 %s" % (len(elems) + 1, " ".join(map(str, conn))))
    lines += ["$Elements", str(len(elems))] + elems + ["$EndElements"]
    return "\n".join(lines) + "\n"


def test_read_msh_puts_midside_nodes_in_calculix_order():
    for swap in (False, True):
        mesh = fem.read_msh(tet_msh(swap_last=swap))
        tet = mesh.tets[0]
        assert tet[:4] == (1, 2, 3, 4)
        for k, (a, b) in enumerate(((0, 1), (1, 2), (2, 0), (0, 3), (1, 3), (2, 3))):
            pa, pb = mesh.nodes[tet[a]], mesh.nodes[tet[b]]
            assert mesh.nodes[tet[4 + k]] == tuple((pa[i] + pb[i]) / 2 for i in range(3))
        assert mesh.used_nodes() == list(range(1, 11))


def test_boundary_triangles_point_outwards_with_their_face_numbers():
    mesh = fem.read_msh(tet_msh())
    assert mesh.tri_face == [1, 2, 3, 4] and mesh.faces() == [1, 2, 3, 4]
    centroid = (2.5, 2.5, 2.5)
    for tri in mesh.tris:
        area, n = fem.tri_area_normal(mesh, tri)
        assert area > 0
        p = mesh.nodes[tri[0]]
        assert sum(n[k] * (p[k] - centroid[k]) for k in range(3)) > 0
        # mid-side nodes follow the corners: ab, bc, ca
        for (i, j), m in zip(((0, 1), (1, 2), (2, 0)), tri[3:]):
            pa, pb = mesh.nodes[tri[i]], mesh.nodes[tri[j]]
            assert mesh.nodes[m] == tuple((pa[k] + pb[k]) / 2 for k in range(3))
    _, n1 = fem.tri_area_normal(mesh, mesh.tris[0])  # the z = 0 face
    assert n1 == (0.0, 0.0, -1.0)
    assert mesh.face_nodes([1]) == sorted({1, 2, 3, 5, 6, 7})


def test_face_numbers_must_match_the_cad_part():
    mesh = fem.read_msh(tet_msh())
    stats = fem.face_stats(mesh)
    assert stats[1][0] == pytest.approx(50.0) and stats[1][1] == pytest.approx((10 / 3.0, 10 / 3.0, 0.0))
    faces = [stats[i] for i in (1, 2, 3, 4)]
    fem.check_face_numbers(mesh, faces, 17.3)
    with pytest.raises(ToolError, match="numbered the faces differently.*Face1"):
        fem.check_face_numbers(mesh, [faces[1], faces[0], faces[2], faces[3]], 17.3)


def test_read_msh_refuses_meshes_without_volume_elements_and_other_formats():
    with pytest.raises(ToolError, match="not a closed solid"):
        fem.read_msh("$MeshFormat\n2.2 0 8\n$EndMeshFormat\n$Nodes\n0\n$EndNodes\n$Elements\n0\n$EndElements\n")
    with pytest.raises(ToolError, match="format 2.2"):
        fem.read_msh("$MeshFormat\n4.1 0 8\n$EndMeshFormat\n")
    with pytest.raises(ToolError, match="format 2.2"):
        fem.read_msh("$MeshFormat\n2.2 1 8\n$EndMeshFormat\n")


# ----------------------------------------------------------------------
# loads
# ----------------------------------------------------------------------

def test_force_goes_to_the_midside_nodes_and_sums_to_the_force():
    mesh = fem.read_msh(tet_msh())
    forces, total = fem.nodal_loads(mesh, [fem.Load([1], force=300.0, direction=(0, 0, -2))])
    assert total == pytest.approx([0, 0, -300.0])
    corners = set(mesh.tris[0][:3])
    assert all(n not in forces for n in corners)
    assert sorted(forces) == sorted(mesh.tris[0][3:])
    for f in forces.values():
        assert f == pytest.approx([0, 0, -100.0])


def test_force_without_direction_pushes_into_the_face_and_pressure_too():
    mesh = fem.read_msh(tet_msh())
    _, total = fem.nodal_loads(mesh, [fem.Load([1], force=50.0)])
    assert total == pytest.approx([0, 0, 50.0])  # into the z = 0 face: +Z
    area = fem.face_area(mesh, [1])
    assert area == pytest.approx(50.0)
    _, total = fem.nodal_loads(mesh, [fem.Load([1], pressure=2.0)])
    assert total == pytest.approx([0, 0, 2.0 * area])
    _, total = fem.nodal_loads(mesh, [fem.Load([1], pressure=-2.0)])  # suction
    assert total == pytest.approx([0, 0, -2.0 * area])
    # several faces and several loads add up
    _, total = fem.nodal_loads(mesh, [fem.Load([2, 4], force=10.0, direction=(1, 0, 0)),
                                      fem.Load([1], force=5.0, direction=(0, 1, 0))])
    assert total == pytest.approx([10.0, 5.0, 0.0])
    with pytest.raises(ToolError, match="no elements"):
        fem.nodal_loads(mesh, [fem.Load([9], force=1.0)])
    with pytest.raises(ToolError, match="0, 0, 0"):
        fem.nodal_loads(mesh, [fem.Load([1], force=1.0, direction=(0, 0, 0))])


def test_load_descriptions():
    assert fem.Load([2], force=500, direction=(0, 0, -1)).describe() == "500 N along [0, 0, -1] on Face2"
    assert fem.Load([2, 3], force=20).describe() == "20 N pushing into Face2, Face3"
    assert fem.Load([1], pressure=0.5).describe() == "0.5 MPa pressure on Face1"


# ----------------------------------------------------------------------
# solver input
# ----------------------------------------------------------------------

def test_ccx_input_deck():
    mesh = fem.read_msh(tet_msh())
    forces, _ = fem.nodal_loads(mesh, [fem.Load([3], force=10.0, direction=(1, 0, 0))])
    steel = fem.ElasticMaterial("S235", 210000.0, 0.3, 7850.0, 235.0)
    deck = fem.ccx_input(mesh, steel, mesh.face_nodes([1]), forces)
    lines = deck.splitlines()
    assert "*NODE, NSET=Nall" in lines and "*ELEMENT, TYPE=C3D10, ELSET=Eall" in lines
    assert "1,1,2,3,4,%s" % ",".join(str(n) for n in mesh.tets[0][4:]) in lines
    assert lines[lines.index("*ELASTIC") + 1] == "210000,0.3"
    assert "Nfixed,1,3,0." in lines
    cloads = lines[lines.index("*CLOAD") + 1:lines.index("*NODE FILE")]
    assert sum(float(c.split(",")[2]) for c in cloads) == pytest.approx(10.0)
    assert all(c.split(",")[1] == "1" for c in cloads)  # only x components
    assert lines[-2:] == ["RF", "*END STEP"]


def test_ccx_input_deck_for_natural_frequencies():
    mesh = fem.read_msh(tet_msh())
    steel = fem.ElasticMaterial("S235", 210000.0, 0.3, 7850.0, 235.0)
    lines = fem.ccx_input(mesh, steel, mesh.face_nodes([1]), {}, modes=8).splitlines()
    assert lines[lines.index("*DENSITY") + 1] == "7.85e-09"  # t/mm^3
    # the supports belong to the model (before the step) for a frequency step
    assert lines.index("Nfixed,1,3,0.") < lines.index("*STEP")
    assert lines[lines.index("*FREQUENCY") + 1] == "8"
    assert "*CLOAD" not in lines and "*EL FILE" not in lines and lines[-1] == "*END STEP"
    with pytest.raises(ToolError, match="density"):
        fem.ccx_input(mesh, fem.ElasticMaterial("x", 1000.0, 0.3), [1], {}, modes=3)


def test_gravity_is_a_consistent_body_load_and_reaches_the_supports():
    mesh = fem.read_msh(tet_msh())
    forces, weight = fem.body_loads(mesh, 7850.0, (0.0, 0.0, -fem.GRAVITY_MM_S2))
    mass_t = 1000.0 / 6.0 * 7850e-12  # the tetrahedron's volume is 1000/6 mm^3
    assert weight == pytest.approx([0, 0, -mass_t * fem.GRAVITY_MM_S2])
    assert sum(f[2] for f in forces.values()) == pytest.approx(weight[2])
    assert forces[1][2] == pytest.approx(-0.05 * weight[2]) and forces[5][2] == pytest.approx(0.2 * weight[2])
    # loads on fixed nodes go straight into the support, so the reaction counts them
    fixed = mesh.face_nodes([1])
    assert fem.support_reaction([0.0, 0.0, 1.0], forces, fixed)[2] == pytest.approx(
        1.0 - sum(forces[n][2] for n in fixed))
    assert fem.support_reaction(None, forces, fixed) is None


def test_gmsh_script_names_every_face_and_keeps_the_face_order():
    text = fem.gmsh_script("C:\\tmp\\part one.brep", 3, 2.5, threads=4)
    assert 'Merge "C:/tmp/part one.brep";' in text
    assert "Mesh.ElementOrder = 2;" in text and "Mesh.MshFileVersion = 2.2;" in text
    assert "Geometry.OCCSewFaces = 0;" in text and "Mesh.CharacteristicLengthMax = 2.5;" in text
    assert [ln for ln in text.splitlines() if ln.startswith("Physical Surface")] == [
        "Physical Surface(1) = {1};", "Physical Surface(2) = {2};", "Physical Surface(3) = {3};"]
    assert "Physical Volume(1) = Volume{:};" in text


def test_element_size_follows_part_size_and_wall_thickness():
    medium = fem.FINENESS["medium"]
    # a 100 x 10 x 10 bar: limited by its thickness
    bar = fem.element_size(medium, math.sqrt(10200), 10000, 4200)
    assert 2.0 < bar < 4.0
    # a 2 mm plate gets elements under a millimetre
    plate = fem.element_size(medium, math.sqrt(2 * 100 ** 2 + 4), 100 * 100 * 2, 2 * 100 * 100 + 4 * 200)
    assert plate < 1.5
    coarse, fine = (fem.element_size(fem.FINENESS[k], math.sqrt(10200), 10000, 4200) for k in ("coarse", "fine"))
    assert coarse > bar > fine


# ----------------------------------------------------------------------
# results
# ----------------------------------------------------------------------

FRD = """\
    1C
    2C                             4                                     1
 -1         1 0.00000E+00 0.00000E+00 0.00000E+00
 -3
    1PSTEP                         1           1           1
  100CL  101 1.000000000           2                     0    1           1
 -4  DISP        4    1
 -5  D1          1    2    1    0
 -5  D2          1    2    2    0
 -5  D3          1    2    3    0
 -5  ALL         1    2    0    0    1ALL
 -1         1 1.00000E-01-2.00000E-02 3.00000E+00
 -1         2 0.00000E+00 0.00000E+00-1.50000E+00
 -3
    1PSTEP                         2           1           1
  100CL  101 1.000000000           2                     0    1           1
 -4  STRESS      6    1
 -5  SXX         1    4    1    1
 -5  SYY         1    4    2    2
 -5  SZZ         1    4    3    3
 -5  SXY         1    4    1    2
 -5  SYZ         1    4    2    3
 -5  SZX         1    4    3    1
 -1         1 1.00000E+02 0.00000E+00 0.00000E+00 0.00000E+00 0.00000E+00 0.00000E+00
 -1         2-5.00000E+01 0.00000E+00 0.00000E+00 2.00000E+01 0.00000E+00 0.00000E+00
 -3
 9999
"""


def test_read_frd_handles_numbers_without_spaces_between_them():
    res = fem.read_frd(FRD)
    assert res["DISP"] == {1: [0.1, -0.02, 3.0], 2: [0.0, 0.0, -1.5]}
    assert res["STRESS"][2] == [-50.0, 0.0, 0.0, 20.0, 0.0, 0.0]
    assert set(res) == {"DISP", "STRESS"}
    # short (5-digit) node numbers
    short = FRD.replace(" -1         1 1.00000E-01", " -1    1 1.00000E-01")
    assert fem.read_frd(short)["DISP"][1] == [0.1, -0.02, 3.0]


FRD_MODES = """    1PSTEP                         1           1           1
    1PMODE                         1
  100CL  101 833.3571092           2                     2    1MODAL      1
 -4  DISP        4    1
 -5  D1          1    2    1    0
 -5  D2          1    2    2    0
 -5  D3          1    2    3    0
 -5  ALL         1    2    0    0    1ALL
 -1         1 0.00000E+00 0.00000E+00 0.00000E+00
 -1         2 1.00000E-01 0.00000E+00-2.00000E+00
 -3
    1PSTEP                         2           1           1
  100CL  102 4997.967642           2                     2    2MODAL      1
 -4  DISP        4    1
 -5  D1          1    2    1    0
 -5  D2          1    2    2    0
 -5  D3          1    2    3    0
 -5  ALL         1    2    0    0    1ALL
 -1         1 0.00000E+00 0.00000E+00 0.00000E+00
 -1         2 0.00000E+00 3.00000E+00 0.00000E+00
 -3
 9999
"""

DAT_MODES = """
                        S T E P       1


     E I G E N V A L U E   O U T P U T

 MODE NO    EIGENVALUE                       FREQUENCY
                                     REAL PART            IMAGINARY PART
                           (RAD/TIME)      (CYCLES/TIME     (RAD/TIME)

      1   0.2741713E+08   0.5236137E+04   0.8333571E+03   0.0000000E+00
      2   0.9861583E+09   0.3140316E+05   0.4997968E+04   0.0000000E+00

     P A R T I C I P A T I O N   F A C T O R S

MODE NO.   X-COMPONENT     Y-COMPONENT     Z-COMPONENT     X-ROTATION      Y-ROTATION      Z-ROTATION

      1   0.3563064E-08   0.1048442E-03  -0.6929051E-02  -0.3516936E-01   0.5045327E+00   0.7634155E-02
      2  -0.7562562E-09  -0.6929008E-02  -0.1048467E-03   0.3412080E-01   0.7634205E-02  -0.5045319E+00

     E F F E C T I V E   M O D A L   M A S S

MODE NO.   X-COMPONENT     Y-COMPONENT     Z-COMPONENT     X-ROTATION      Y-ROTATION      Z-ROTATION

      1   0.1269543E-16   0.1099230E-07   0.4801175E-04   0.1236884E-02   0.2545532E+00   0.5828032E-04
      2   0.5719235E-18   0.4801115E-04   0.1099282E-07   0.1164229E-02   0.5828109E-04   0.2545525E+00
TOTAL     0.6340713E-04   0.6313230E-04   0.6313353E-04   0.4215161E-02   0.2627425E+00   0.2627417E+00
"""


def test_read_modes_from_frd_and_dat():
    blocks = fem.read_frd_blocks(FRD_MODES)
    assert [(name, value) for name, value, _ in blocks] == [("DISP", 833.3571092), ("DISP", 4997.967642)]
    shapes = fem.mode_shapes(blocks)
    assert shapes[0][2] == [0.1, 0.0, -2.0] and shapes[1][2] == [0.0, 3.0, 0.0]
    freqs, masses = fem.read_eigen(DAT_MODES)
    assert freqs == [(1, pytest.approx(833.3571)), (2, pytest.approx(4997.968))]
    assert masses[1] == pytest.approx([1.269543e-17, 1.09923e-08, 4.801175e-05])
    assert set(masses) == {1, 2}  # not the TOTAL row
    assert fem.read_eigen("no table") == ([], {})


def test_resonance_check():
    assert fem.resonance([833.0, 5000.0], 50.0)["verdict"].startswith("clear: the first")
    near = fem.resonance([45.0, 300.0], 50.0)
    assert near["verdict"] == "resonance risk" and near["nearest_mode"] == 1 and near["ratio"] == 0.9
    assert near["close_modes"] == ["mode 1 (45 Hz) is within 20 % of 50 Hz"]
    harmonic = fem.resonance([105.0, 300.0], 50.0)  # twice the excitation
    assert harmonic["verdict"] == "resonance risk" and "2 x 50 Hz" in harmonic["close_modes"][0]
    above = fem.resonance([20.0, 300.0], 50.0)
    assert "passes through resonance" in above["verdict"]


def test_modal_summary_on_a_tetrahedron():
    mesh = fem.read_msh(tet_msh())
    up = {n: [0.0, 0.0, mesh.nodes[n][2]] for n in mesh.nodes}  # moves along z, most at the top corner
    out = fem.modal_summary(mesh, [(1, 0.01), (2, 120.0)], [up, up], {1: [0, 0, 1e-9], 2: [0, 0, 2e-9]},
                            4e-9, 1.0, 17.0, excitation_hz=100.0)
    assert out["frequencies_hz"] == [0.01, 120.0]
    assert out["modes"][1]["moves_most_along"] == "Z" and out["modes"][1]["moves_most_at"]
    assert out["modes"][1]["mass_percent_xyz"] == [0.0, 0.0, 50.0]
    assert out["mass_captured_percent_xyz"] == [0.0, 0.0, 75.0]
    assert out["excitation"]["nearest_mode"] == 2 and out["excitation"]["verdict"] == "resonance risk"
    assert any("about 0 Hz" in w for w in out["warnings"])
    assert any("more modes" in w for w in out["warnings"])  # 2 x 100 Hz is above the highest mode
    with pytest.raises(ToolError, match="no natural frequencies"):
        fem.modal_summary(mesh, [], [], {}, 1.0, 1.0, 17.0)


def test_read_reaction_totals():
    dat = """
                        S T E P       1

 total force (fx,fy,fz) for set NFIXED and time  0.1000000E+01

        2.510596E-10 -3.125706E-09  1.000000E+03
"""
    assert fem.read_reaction_totals(dat) == pytest.approx([0, 0, 1000.0], abs=1e-6)
    assert fem.read_reaction_totals("nothing here") is None


def test_equilibrium_check():
    assert fem.balanced([0.0, 0.0, 999.5], [0.0, 0.0, -1000.0])
    assert not fem.balanced([0.0, 0.0, 675.0], [0.0, 0.0, -1000.0])
    assert fem.balanced(None, [0.0, 0.0, -1.0]) and fem.balanced([1.0, 0.0, 0.0], [0.0, 0.0, 0.0])
    env = fem.solver_env(4, {})
    assert env["CCX_NPROC_EQUATION_SOLVER"] == "1" and env["CCX_NPROC_RESULTS"] == "4"


def test_von_mises_and_principal_stresses():
    assert fem.von_mises([100, 0, 0, 0, 0, 0]) == pytest.approx(100.0)
    assert fem.von_mises([0, 0, 0, 50, 0, 0]) == pytest.approx(50 * math.sqrt(3))
    assert fem.von_mises([70, 70, 70, 0, 0, 0]) == pytest.approx(0.0, abs=1e-9)  # hydrostatic
    assert fem.principal_stresses([0, 0, 0, 50, 0, 0]) == pytest.approx([50, 0, -50])
    assert fem.principal_stresses([30, -10, 5, 0, 0, 0]) == pytest.approx([30, 5, -10])
    assert fem.principal_stresses([20, 20, 20, 0, 0, 0]) == pytest.approx([20, 20, 20])


def test_ccx_and_gmsh_errors_become_actionable():
    fem.check_ccx_output("...\n Job finished\n")
    with pytest.raises(ToolError, match="free to move"):
        fem.check_ccx_output(" *ERROR in spooles: the matrix is singular\n")
    with pytest.raises(ToolError, match="CalculiX reported: \\*ERROR reading"):
        fem.check_ccx_output(" *ERROR reading *MATERIAL\n")
    with pytest.raises(ToolError, match="did not finish"):
        fem.check_ccx_output("Segmentation fault\n")
    fem.check_gmsh_output("Info    : Done meshing 3D\n")
    with pytest.raises(ToolError, match="could not mesh.*check_geometry"):
        fem.check_gmsh_output("Error   : Invalid boundary mesh (overlapping facets)\n")


def bar_solution(fixed_peak):
    """A fake solution on the single tetrahedron: node 1 (on the fixed face 1) or node 4 has the peak."""
    mesh = fem.read_msh(tet_msh())
    stress = {n: [10.0, 0, 0, 0, 0, 0] for n in mesh.nodes}
    stress[1 if fixed_peak else 4] = [200.0, 0, 0, 0, 0, 0]
    disp = {n: [0.0, 0.0, 0.0] for n in mesh.nodes}
    disp[4] = [0.0, 0.0, -0.5]
    return fem.solution(mesh, {"DISP": disp, "STRESS": stress}, [0.0, 0.0, 100.0])


def test_summary_reports_peaks_safety_factor_and_equilibrium():
    sol = bar_solution(fixed_peak=False)
    steel = fem.ElasticMaterial("S235", 210000.0, 0.3, 7850.0, 235.0)
    out = fem.summarize(sol, steel, [1], [0.0, 0.0, -100.0], 1.0, 17.3, 10.0)
    s = out["stress"]
    assert s["max_von_mises_mpa"] == 200.0 and s["location_mm"] == [0.0, 0.0, 10.0]
    assert s["faces"] == ["Face2", "Face3", "Face4"] and s["mostly"] == "tension"
    assert "at_support" not in s
    assert out["displacement"]["max_displacement_mm"] == 0.5
    assert out["displacement"]["vector_mm"] == [0.0, 0.0, -0.5]
    assert out["safety"] == {"yield_strength_mpa": 235.0, "safety_factor": 1.18}
    assert out["equilibrium_error_percent"] == 0.0
    assert "warnings" not in out
    # unbalanced reaction, yielding, no yield strength
    out = fem.summarize(sol, fem.ElasticMaterial("x", 1000.0, 0.3, None, 150.0), [1], [0.0, 0.0, -50.0],
                        1.0, 17.3, 10.0)
    assert out["safety"]["safety_factor"] == 0.75
    assert any("support reaction" in w for w in out["warnings"])
    assert any("yield strength" in w for w in out["warnings"])
    out = fem.summarize(sol, fem.ElasticMaterial("iron", 110000.0, 0.26), [1], [0.0, 0.0, -100.0], 1.0, 17.3, 10.0)
    assert out["safety"]["safety_factor"] is None and "no yield strength" in out["safety"]["note"]


def test_summary_flags_peaks_at_the_supports():
    sol = bar_solution(fixed_peak=True)
    steel = fem.ElasticMaterial("S235", 210000.0, 0.3, 7850.0, 235.0)
    out = fem.summarize(sol, steel, [1], [0.0, 0.0, -100.0], 1.0, 17.3, 10.0)
    s = out["stress"]
    assert s["at_support"] is True and s["max_von_mises_mpa"] == 200.0
    assert s["away_from_supports"]["max_von_mises_mpa"] == 10.0
    assert out["safety"]["safety_factor_away_from_supports"] == 23.5
    assert any("fixed face" in w for w in out["warnings"])


def test_large_deflection_warning():
    sol = bar_solution(fixed_peak=False)
    sol.displacement[4] = [0.0, 0.0, -6.0]  # more than half the smallest dimension (10 mm)
    out = fem.summarize(sol, fem.ElasticMaterial("x", 1000.0, 0.3), [1], [0.0, 0.0, -100.0], 1.0, 17.3, 10.0)
    assert any("deflects a lot" in w for w in out["warnings"])


def test_node_grid_nearest_and_within():
    pts = {i: (float(i), 0.0, 0.0) for i in range(100)}
    grid = fem.NodeGrid(pts, 3.0)
    assert grid.nearest((41.2, 0.4, 0.0)) == 41
    assert grid.nearest((500.0, 0.0, 0.0)) == 99
    assert grid.within((10.5, 0.0, 0.0), 0.6) and not grid.within((10.5, 2.0, 0.0), 1.0)


# ----------------------------------------------------------------------
# finding Gmsh and CalculiX
# ----------------------------------------------------------------------

def _exe(path):
    with open(path, "w") as fh:
        fh.write("#!/bin/sh\n")
    os.chmod(path, 0o755)
    return path


@pytest.mark.skipif(os.name == "nt", reason="executable bits")
def test_find_program_order(tmp_path):
    env_ccx = _exe(str(tmp_path / "env_ccx"))
    pref = _exe(str(tmp_path / "pref_ccx"))
    bindir = tmp_path / "bin"
    bindir.mkdir()
    no_path = lambda name: None  # noqa: E731
    # the environment variable wins, then FreeCAD's preference, then FreeCAD's folders, then PATH
    assert fem.find_program("ccx", pref, [str(bindir)], {"OPENFILLET_CCX": env_ccx}, no_path) == env_ccx
    assert fem.find_program("ccx", pref, [str(bindir)], {}, no_path) == pref
    assert fem.find_program("ccx", None, [str(bindir)], {}, no_path) is None
    versioned = _exe(str(bindir / "ccx_2.21"))
    _exe(str(bindir / "ccx_2.20"))
    assert fem.find_program("ccx", None, [str(bindir)], {}, no_path) == versioned
    plain = _exe(str(bindir / "ccx"))
    assert fem.find_program("ccx", "/does/not/exist", [str(bindir)], {}, no_path) == plain
    assert fem.find_program("gmsh", None, [str(bindir)], {}, lambda n: "/usr/bin/" + n) == "/usr/bin/gmsh"
    # a non-executable file does not count
    (bindir / "gmsh").write_text("")
    assert fem.find_program("gmsh", None, [str(bindir)], {}, no_path) is None


def test_missing_programs_say_how_to_install_them():
    with pytest.raises(ToolError) as err:
        fem.require_program("ccx", search_dirs=[], environ={}, which=lambda n: None)
    text = str(err.value)
    for hint in ("conda install -c conda-forge calculix", "calculix-ccx", "AppImage", "OPENFILLET_CCX",
                 "Preferences > FEM"):
        assert hint in text
    with pytest.raises(ToolError, match="conda-forge gmsh"):
        fem.require_program("gmsh", search_dirs=[], environ={}, which=lambda n: None)
    assert fem.executable_names("ccx", windows=True)[0] == "ccx.exe"


class FakeParams:
    def __init__(self, values):
        self.values = values

    def GetBool(self, key, default):
        return self.values.get(key, default)

    def GetString(self, key, default):
        return self.values.get(key, default)


class FakeApp:
    def __init__(self, prefs=None, home="/opt/freecad"):
        self.prefs = prefs or {}
        self.home = home

    def ParamGet(self, group):
        return FakeParams(self.prefs.get(group.rsplit("/", 1)[-1], {}))

    def getHomePath(self):
        return self.home


def test_freecad_preferences_and_folders():
    app = FakeApp({"Ccx": {"UseStandardCcxLocation": False, "ccxBinaryPath": "/x/ccx"}})
    assert fem_tools.preferred_path(app, "ccx") == "/x/ccx"
    assert fem_tools.preferred_path(app, "gmsh") is None
    assert fem_tools.preferred_path(FakeApp({"Ccx": {"ccxBinaryPath": "/x/ccx"}}), "ccx") is None  # standard
    dirs = fem_tools.search_dirs(FakeApp())
    assert os.path.normpath("/opt/freecad/bin") in dirs and os.path.normpath("/opt/bin") in dirs


# ----------------------------------------------------------------------
# tool inputs
# ----------------------------------------------------------------------

def test_face_numbers_and_loads_are_checked():
    assert fem_tools.face_numbers(["Face2", "face3", 4, "Face2"], 6, "fixed_faces") == [2, 3, 4]
    with pytest.raises(ToolError, match="Face9 does not exist; the part has Face1 to Face6"):
        fem_tools.face_numbers(["Face9"], 6, "fixed_faces")
    with pytest.raises(ToolError, match="at least one face"):
        fem_tools.face_numbers([], 6, "fixed_faces")
    loads = fem_tools.parse_loads([{"faces": ["Face2"], "force": 100, "direction": [0, 0, -1]},
                                   {"faces": ["Face3"], "pressure": 0.2}, {"faces": ["Face4"], "force": 5}], 6, [1])
    assert [(ld.faces, ld.force, ld.direction, ld.pressure) for ld in loads] == [
        ([2], 100.0, (0.0, 0.0, -1.0), None), ([3], None, None, 0.2), ([4], 5.0, None, None)]
    for bad, msg in (({"faces": ["Face1"], "force": 1}, "also a support"),
                     ({"faces": ["Face2"]}, "either force"),
                     ({"faces": ["Face2"], "force": 1, "pressure": 1}, "either force"),
                     ({"faces": ["Face2"], "pressure": 1, "direction": [1, 0, 0]}, "normal to the face"),
                     ({"faces": ["Face2"], "force": 1, "direction": [0, 0, 0]}, "must not be")):
        with pytest.raises(ToolError, match=msg):
            fem_tools.parse_loads([bad], 6, [1])


class FakeObj:
    def __init__(self, label="Bracket", material=None, props=None):
        self.Name = "Box"
        self.Label = label
        self.TypeId = "Part::Box"
        self.PropertiesList = list(props or [])
        self.status = {}
        if material:
            self.PropertiesList += ["CopilotMaterial", "CopilotDensity"]
            self.CopilotMaterial, self.CopilotDensity = material

    def addProperty(self, kind, name, group, doc):
        self.PropertiesList.append(name)
        setattr(self, name, "")

    def setPropertyStatus(self, name, status):
        self.status[name] = status


def test_material_from_the_table_and_overrides():
    obj = FakeObj(material=("Aluminium 6061-T6", 2700.0))
    m, info = fem_tools.elastic_material(None, obj, {})
    assert (m.youngs_modulus_mpa, m.poisson_ratio, m.yield_strength_mpa, m.density_kg_m3) == (68900.0, 0.33, 276,
                                                                                              2700.0)
    assert info["source"] == "assigned" and info["youngs_modulus_gpa"] == 68.9
    m, info = fem_tools.elastic_material(None, obj, {"material": "S355"})
    assert m.name == "Structural steel S355" and m.yield_strength_mpa == 355 and info["source"] == "given"
    m, _ = fem_tools.elastic_material(None, obj, {"yield_strength_mpa": 200, "youngs_modulus_gpa": 70})
    assert m.yield_strength_mpa == 200 and m.youngs_modulus_mpa == 70000
    # a printed plastic: a note about layers; PETG has no Poisson's ratio in the table, so one is assumed
    m, info = fem_tools.elastic_material(None, FakeObj(), {"material": "PETG"})
    assert m.poisson_ratio == 0.38 and any("assumed 0.38" in n for n in info["notes"])
    assert any("between layers" in n for n in info["notes"])
    # a custom material by its properties only
    m, info = fem_tools.elastic_material(None, FakeObj(), {"youngs_modulus_gpa": 3, "poisson_ratio": 0.4})
    assert m.name == "Custom" and m.yield_strength_mpa is None and m.density_kg_m3 is None


def test_material_errors_say_what_to_do():
    with pytest.raises(ToolError, match="has no material. Assign one with set_material"):
        fem_tools.elastic_material(None, FakeObj(), {})
    with pytest.raises(ToolError, match="no Young's modulus.*youngs_modulus_gpa"):
        fem_tools.elastic_material(None, FakeObj(), {"material": "MDF"})
    with pytest.raises(ToolError, match="no Young's modulus"):
        fem_tools.elastic_material(None, FakeObj(material=("Mystery", 1500.0)), {})


def test_registry_entries():
    reg = build_registry()
    tool = reg.get("analyze_stress")
    assert tool.mutates and not tool.risky and not tool.requires_gui
    props = tool.parameters["properties"]
    assert tool.parameters["required"] == ["object"]
    assert set(props["loads"]["items"]["properties"]) == {"faces", "force", "direction", "pressure", "torque",
                                                          "axis", "point", "bearing", "moment"}
    assert props["mesh"]["default"] == "medium" and props["plot"]["default"] == "stress"
    assert props["analysis"]["enum"] == ["static", "modal", "buckling"] and "default" not in props["modes"]
    assert {"supports", "symmetry_faces", "displacements", "rotation", "temperature_change", "refine_faces",
            "report_faces", "springs", "temperatures", "refine_edges", "refine_points"} <= set(props)
    assert not reg.get("stress_results").mutates

    from openfillet.agent.toolsets import group_of

    assert group_of("analyze_stress") == group_of("stress_results") == "simulation"

    from openfillet.agent.toolsets import ON_REQUEST

    assert "simulation" in ON_REQUEST


# ----------------------------------------------------------------------
# plots
# ----------------------------------------------------------------------

def test_bands_and_labels():
    assert fem_plot.band_of(0, 0, 120) == 0 and fem_plot.band_of(120, 0, 120) == 11
    assert fem_plot.band_of(59.9, 0, 120) == 5 and fem_plot.band_of(-5, 0, 120) == 0
    assert fem_plot.band_of(0, 0, 0) == 0
    assert [fem_plot.label(x) for x in (0, 0.01234, 1.5, 12.34, 604.2, 2.5e6)] == [
        "0", "0.0123", "1.50", "12.3", "604", "2.50E+6"]
    assert fem_plot.subdivisions(1000) == 4 and fem_plot.subdivisions(10 ** 6) == 1


def test_plot_scene_splits_triangles_and_draws_face_borders():
    mesh = fem.read_msh(tet_msh())
    values = {n: float(n) for n in mesh.nodes}
    scene = fem_plot.plot_scene(mesh.nodes, mesh.tris, mesh.tri_face, values, 0.0, 10.0)
    obj = scene.objects[0]
    assert obj.triangles == 4 * 16 and len(obj.tri_color) == obj.triangles
    assert obj.edges == 6  # the six edges of the tetrahedron, between its four faces
    assert max(obj.tri_color) <= 11 and obj.color_table == fem_plot.BANDS
    coarse = fem_plot.plot_scene(mesh.nodes, mesh.tris, mesh.tri_face, values, 0.0, 10.0, limit=16)
    assert coarse.objects[0].triangles == 4 * 4


def test_view_payload_for_the_3d_view():
    import base64
    from array import array

    mesh = fem.read_msh(tet_msh())
    values = {n: float(n) for n in mesh.nodes}
    out = fem_plot.view_payload(mesh.nodes, mesh.tris, mesh.tri_face, values, 0.0, 10.0)
    pos = array("f", base64.b64decode(out["positions"]))
    idx = array("I", base64.b64decode(out["indices"]))
    vals = array("f", base64.b64decode(out["values"]))
    assert out["triangles"] == 16 and len(idx) == 48  # each 6-node triangle in four
    assert len(vals) == 4 * 6 and len(pos) == 3 * len(vals)  # every face has its own six vertices
    assert max(idx) == len(vals) - 1 and sorted(set(vals)) == [float(n) for n in range(1, 11)]
    assert (out["lo"], out["hi"], len(out["bands"])) == (0.0, 10.0, 12)
    corners = fem_plot.view_payload(mesh.nodes, mesh.tris, mesh.tri_face, values, 0.0, 10.0, limit=8)
    assert corners["triangles"] == 4


def test_view_result_follows_the_part(monkeypatch):
    from openfillet.scene import tessellate

    mesh = fem.read_msh(tet_msh())
    obj = FakeObj("Bracket")
    ctx = FakeContext(obj)
    key = ["k1"]
    monkeypatch.setattr(tessellate, "geometry_key", lambda o, exact=True: key[0])
    assert fem_tools.view_result(ctx) is None
    fem_tools.keep_for_view(ctx, obj, mesh, {n: float(n) for n in mesh.nodes}, "Von Mises stress", "MPa", "max 10")
    got = fem_tools.view_result(ctx)
    assert got["object"] == "Box" and got["label"] == "Bracket"
    first = got["id"]
    assert got["peak"] == [5.0, 0.0, 5.0] and got["hi"] == 10.0  # node 10 (between 4 and 2): the highest value
    fem_tools.keep_for_view(ctx, obj, mesh, {n: 1.0 for n in mesh.nodes}, "Von Mises stress", "MPa", "max 1")
    assert fem_tools.view_result(ctx)["id"] > first  # a new result
    key[0] = "k2"  # the part changed: its colours would be wrong
    assert fem_tools.view_result(ctx) is None
    ctx.App.ActiveDocument = None
    assert fem_tools.view_result(ctx) is None


def _pixels(png):
    w, h, rgb = decode_png(png)
    return w, h, rgb


def test_plot_png_has_the_colour_ramp_and_a_legend():
    mesh = fem.read_msh(tet_msh())
    values = {n: mesh.nodes[n][2] * 10 for n in mesh.nodes}  # grows with z: blue at the bottom, red at the top
    scene = fem_plot.plot_scene(mesh.nodes, mesh.tris, mesh.tri_face, values, 0.0, 100.0)
    png = fem_plot.render_plot(scene, Camera.standard("front"), 480, 320, "VON MISES STRESS", "MPa", 0.0, 100.0,
                               mesh.nodes[4], "MAX 100 MPa", ["FIXED: FACE1"])
    w, h, rgb = _pixels(png)
    assert (w, h) == (480, 320)
    colours = {bytes(rgb[i:i + 3]) for i in range(0, len(rgb), 3)}
    ramp = {bytes(int(c * 255 + 0.5) for c in band) for band in fem_plot.BANDS}
    assert ramp <= colours  # the legend shows every band exactly
    assert bytes(fem_plot.TEXT_RGB) in colours


# ----------------------------------------------------------------------
# end to end with the real Gmsh and CalculiX (skipped when they are missing)
# ----------------------------------------------------------------------

HAVE_SOLVER = bool(shutil.which("gmsh") and shutil.which("ccx"))


class FakeBoundBox:
    def __init__(self, lx, ly, lz):
        self.XLength, self.YLength, self.ZLength = lx, ly, lz
        self.DiagonalLength = math.sqrt(lx * lx + ly * ly + lz * lz)


class FakeVector:
    def __init__(self, x, y, z):
        self.x, self.y, self.z = x, y, z


class FakeFace:
    def __init__(self, area, center):
        self.Area = area
        self.CenterOfMass = FakeVector(*center)


def box_faces(lx, ly, lz):
    """Faces of a box at the origin in Open CASCADE's (and FreeCAD's) order: x=0, x=L, y=0, y=W, z=0, z=H."""
    cx, cy, cz = lx / 2, ly / 2, lz / 2
    return [FakeFace(ly * lz, (0, cy, cz)), FakeFace(ly * lz, (lx, cy, cz)), FakeFace(lx * lz, (cx, 0, cz)),
            FakeFace(lx * lz, (cx, ly, cz)), FakeFace(lx * ly, (cx, cy, 0)), FakeFace(lx * ly, (cx, cy, lz))]


class FakeShape:
    """A box exported as BREP by Gmsh's own Open CASCADE kernel (same face order as FreeCAD's Part box)."""

    def __init__(self, workdir, lx, ly, lz, solids=1):
        self.lx, self.ly, self.lz = lx, ly, lz
        self.Faces = box_faces(lx, ly, lz)
        self.Solids = [object()] * solids
        self.Volume = lx * ly * lz
        self.Area = 2 * (lx * ly + ly * lz + lz * lx)
        self.BoundBox = FakeBoundBox(lx, ly, lz)
        self.workdir = workdir

    def isNull(self):
        return False

    def exportBrep(self, path):
        geo = os.path.join(self.workdir, "box.geo")
        with open(geo, "w") as fh:
            fh.write('SetFactory("OpenCASCADE");\nBox(1) = {0, 0, 0, %g, %g, %g};\n' % (self.lx, self.ly, self.lz))
        out, _ = fem.run_program([shutil.which("gmsh"), geo, "-0", "-o", path, "-format", "brep"], self.workdir,
                                 60, "Gmsh")
        assert os.path.isfile(path), out


class FakeDoc:
    def __init__(self, obj):
        self.obj = obj

    def getObject(self, name):
        return self.obj if name == self.obj.Name else None


class FakeContext:
    def __init__(self, obj):
        self.obj = obj
        self.App = FakeApp()
        self.App.ActiveDocument = FakeDoc(obj)
        self.state = {}

    def get(self, ref):
        if ref not in (self.obj.Name, self.obj.Label):
            raise ToolError("no object named %r" % ref)
        return self.obj


@pytest.fixture
def box(tmp_path, monkeypatch):
    def make(lx=100.0, ly=10.0, lz=10.0, solids=1):
        shape = FakeShape(str(tmp_path), lx, ly, lz, solids)
        obj = FakeObj("Beam")
        obj.Shape = shape
        monkeypatch.setattr(fem_tools, "document_shape", lambda o: shape)
        return FakeContext(obj), obj
    return make


@pytest.mark.skipif(not HAVE_SOLVER, reason="gmsh and ccx are not installed")
def test_cantilever_matches_beam_theory(box):
    ctx, obj = box()
    out = fem_tools.analyze(ctx, {"object": "Beam", "fixed_faces": ["Face1"], "material": "S235", "mesh": "medium",
                                  "loads": [{"faces": ["Face2"], "force": 1000, "direction": [0, 0, -1]}],
                                  "plot": "stress", "view": "iso"})
    r = out.data
    inertia = 10 * 10 ** 3 / 12.0
    sigma = 1000 * 100 * 5 / inertia  # M c / I = 600 MPa at the root
    delta = 1000 * 100 ** 3 / (3 * 210000 * inertia)  # F L^3 / 3 E I = 1.905 mm
    assert r["displacement"]["max_displacement_mm"] == pytest.approx(delta, rel=0.03)
    assert r["stress"]["max_von_mises_mpa"] == pytest.approx(sigma, rel=0.1)
    assert r["displacement"]["vector_mm"][2] < 0 and "Face2" in r["displacement"]["faces"]
    assert r["safety"]["safety_factor"] == pytest.approx(235 / r["stress"]["max_von_mises_mpa"], rel=0.01)
    assert r["reaction_force_n"] == pytest.approx([0, 0, 1000], abs=1e-3)
    assert r["equilibrium_error_percent"] < 0.01
    assert r["mesh"]["nodes"] > 500 and r["mesh"]["element_type"].startswith("10-node")
    assert r["summary"].startswith("Beam: max von Mises stress")
    assert len(out.images) == 1 and r["plot"].startswith("stress plot")
    # stored on the object, and read back
    assert obj.status["CopilotStress"] == ["Hidden"]
    back = fem_tools.stored_result(ctx, obj)
    assert back["stale"] is False and back["stress"] == r["stress"] and "analysed_at" in back
    obj.Shape.Volume += 1  # the part changed
    assert fem_tools.stored_result(ctx, obj)["stale"] is True


@pytest.mark.skipif(not HAVE_SOLVER, reason="gmsh and ccx are not installed")
def test_bar_in_tension_and_pressure(box):
    ctx, obj = box(50.0, 10.0, 10.0)
    out = fem_tools.analyze(ctx, {"object": "Beam", "fixed_faces": ["Face1"], "material": "aluminium 6061",
                                  "mesh": "coarse", "plot": "none",
                                  "loads": [{"faces": ["Face2"], "pressure": -50}]})  # pulls: 5000 N
    r = out.data
    assert not out.images
    assert r["stress"]["away_from_supports"]["max_von_mises_mpa"] if r["stress"].get("at_support") else True
    # sigma = F / A = 50 MPa; elongation F L / E A
    stress = r["stress"].get("away_from_supports", r["stress"])["max_von_mises_mpa"]
    assert stress == pytest.approx(50.0, rel=0.1)
    assert r["displacement"]["max_displacement_mm"] == pytest.approx(5000 * 50 / (68900 * 100), rel=0.05)
    assert r["displacement"]["vector_mm"][0] > 0
    assert r["reaction_force_n"] == pytest.approx([-5000, 0, 0], abs=1e-2)
    assert any("assumed" in n for n in r["material"].get("notes", [])) is False
    assert r["loads"] == ["-50 MPa pressure on Face2"]


@pytest.mark.skipif(not HAVE_SOLVER, reason="gmsh and ccx are not installed")
def test_gravity_and_free_parts(box):
    ctx, obj = box(100.0, 10.0, 10.0)
    out = fem_tools.analyze(ctx, {"object": "Beam", "fixed_faces": ["Face5"], "material": "S235", "gravity": True,
                                  "mesh": "coarse", "plot": "none"})
    weight = 100 * 10 * 10 * 7850e-12 * 9810  # N
    assert out.data["reaction_force_n"][2] == pytest.approx(weight, rel=1e-3)
    assert out.data["loads"] == ["gravity (self-weight), -Z"]
    with pytest.raises(ToolError, match="no loads"):
        fem_tools.analyze(ctx, {"object": "Beam", "fixed_faces": ["Face1"], "material": "S235"})
    with pytest.raises(ToolError, match="separate solids"):
        ctx2, _ = box(solids=2)
        fem_tools.analyze(ctx2, {"object": "Beam", "fixed_faces": ["Face1"], "material": "S235", "gravity": True})


def test_no_solver_fails_with_install_instructions(box, monkeypatch):
    ctx, _ = box()
    monkeypatch.setattr(fem, "find_program", lambda program, *a, **k: None if program == "ccx" else "/usr/bin/gmsh")
    with pytest.raises(ToolError, match="CalculiX \\(ccx\\).*was not found.*conda install -c conda-forge calculix"):
        fem_tools.analyze(ctx, {"object": "Beam", "fixed_faces": ["Face1"], "material": "S235",
                                "loads": [{"faces": ["Face2"], "force": 10}]})


def test_stress_results_without_an_analysis():
    with pytest.raises(ToolError, match="no stress, modal, buckling, vibration or heat analysis yet; run analyze_stress"):
        fem_tools.stored_result(None, FakeObj())



@pytest.mark.skipif(not HAVE_SOLVER, reason="gmsh and ccx are not installed")
def test_cantilever_natural_frequencies_match_beam_theory(box):
    ctx, obj = box()
    ctx.state["browser_view"] = True
    out = fem_tools.analyze(ctx, {"object": "Beam", "fixed_faces": ["Face1"], "material": "S235", "mesh": "medium",
                                  "analysis": "modal", "modes": 4, "excitation_hz": 50,
                                  "loads": [{"faces": ["Face2"], "force": 1}], "view": "iso"})
    r = out.data
    # Euler-Bernoulli: f1 = 1.875^2 / (2 pi) sqrt(E I / (rho A L^4)) = 835.5 Hz for 100 x 10 x 10 steel
    e, rho, area, length = 210000.0, 7850e-12, 100.0, 100.0
    inertia = 10 * 10 ** 3 / 12.0
    f1 = 1.8751 ** 2 / (2 * math.pi) * math.sqrt(e * inertia / (rho * area * length ** 4))
    assert f1 == pytest.approx(835.5, abs=0.1)
    freqs = r["frequencies_hz"]
    assert len(freqs) == 4 and r["analysis"] == "modal"
    # two equal bending modes (the section is square), a little below the slender-beam value (shear)
    assert freqs[0] == pytest.approx(f1, rel=0.02) and freqs[1] == pytest.approx(freqs[0], rel=0.01)
    # the second bending modes: f2 / f1 = (4.694 / 1.875)^2 = 6.27, less for a short beam
    assert freqs[2] / freqs[0] == pytest.approx(6.27, rel=0.06)
    first = r["modes"][0]
    assert first["moves_most_along"] in ("Y", "Z") and "Face2" in first["moves_most_at"]
    # a cantilever's first mode moves 61 % of its mass; the two equal modes may lie in any pair of
    # directions in the y-z plane, so their masses are compared together
    pair = [sum(m["mass_percent_xyz"][1:]) for m in r["modes"][:2]]
    assert sum(pair) == pytest.approx(2 * 61.3, abs=4)
    assert any("same frequency" in n for n in r["notes"])
    assert r["excitation"]["verdict"].startswith("clear") and r["excitation"]["nearest_mode"] == 1
    assert "ignored" in r["note"] and "loads" not in r
    assert r["summary"].startswith("Beam: natural frequencies") and "Against 50 Hz: clear" in r["summary"]
    assert len(out.images) == 1 and r["plot"].startswith("mode 1 shape")
    # the 3D view gets mode 1 coloured by relative motion
    view = ctx.state[fem_tools.VIEW_STATE]["payload"]
    assert view["title"].startswith("Mode 1:") and view["hi"] == pytest.approx(1.0)
    # stored apart from the static result
    assert obj.status["CopilotModes"] == ["Hidden"] and "CopilotStress" not in obj.PropertiesList
    back = fem_tools.stored_result(ctx, obj)
    assert back["frequencies_hz"] == freqs and back["stale"] is False
    # near resonance: shaken at 820 Hz
    near = fem_tools.analyze(ctx, {"object": "Beam", "fixed_faces": ["Face1"], "material": "S235", "mesh": "coarse",
                                   "analysis": "modal", "modes": 2, "excitation_hz": 820, "plot": "none"}).data
    assert near["excitation"]["verdict"] == "resonance risk"
    assert any("more modes" in w for w in near["warnings"])
    # with a static result too, stress_results gives both
    fem_tools.analyze(ctx, {"object": "Beam", "fixed_faces": ["Face1"], "material": "S235", "mesh": "coarse",
                            "loads": [{"faces": ["Face2"], "force": 10}], "plot": "none"})
    both = fem_tools.stored_result(ctx, obj)
    assert "stress" in both and both["modal"]["frequencies_hz"][0] == near["frequencies_hz"][0]
    assert ctx.state[fem_tools.VIEW_STATE]["payload"]["title"] == "Von Mises stress"
    with pytest.raises(ToolError, match="modal analysis needs a density"):
        fem_tools.analyze(ctx, {"object": "Beam", "fixed_faces": ["Face1"], "youngs_modulus_gpa": 2,
                                "poisson_ratio": 0.3, "analysis": "modal"})


# ----------------------------------------------------------------------
# supports, torque, bearing and centrifugal loads, temperature, buckling, refinement, face report
# ----------------------------------------------------------------------

def _moment(mesh, forces, origin, axis):
    m = 0.0
    for n, f in forces.items():
        r = [mesh.nodes[n][k] - origin[k] for k in range(3)]
        c = (r[1] * f[2] - r[2] * f[1], r[2] * f[0] - r[0] * f[2], r[0] * f[1] - r[1] * f[0])
        m += sum(c[k] * axis[k] for k in range(3))
    return m


def test_torque_is_exact_and_has_no_net_force():
    mesh = fem.read_msh(tet_msh())
    load = fem.Load([1, 2], torque=5000.0, direction=(0, 0, 2))
    forces, total = fem.nodal_loads(mesh, [load])
    assert total == pytest.approx([0, 0, 0], abs=1e-9)
    stats = fem.face_stats(mesh)
    (a1, c1), (a2, c2) = stats[1], stats[2]
    centre = tuple((a1 * c1[k] + a2 * c2[k]) / (a1 + a2) for k in range(3))
    assert _moment(mesh, forces, centre, (0, 0, 1)) == pytest.approx(5000.0)
    assert all(abs(f[2]) < 1e-12 for f in forces.values())  # tangential about z
    assert load.describe() == "5 N*m torque about [0, 0, 2] on Face1, Face2"
    about = fem.Load([1], torque=10.0, direction=(0, 0, 1), point=(0.0, 0.0, 0.0))
    assert _moment(mesh, fem.nodal_loads(mesh, [about])[0], (0, 0, 0), (0, 0, 1)) == pytest.approx(10.0)
    # one triangle about its own centre: nothing around the axis to carry it
    with pytest.raises(ToolError, match="on its axis"):
        fem.nodal_loads(mesh, [fem.Load([1], torque=10.0, direction=(0, 0, 1))])


def test_bearing_load_presses_only_the_side_facing_against_it():
    mesh = fem.read_msh(tet_msh())
    # Face1 (z = 0, normal -z): a force along +z presses it with the full cosine; Face2 (y = 0) not at all
    load = fem.Load([1, 2], force=100.0, direction=(0, 0, 1), bearing=True)
    forces, total = fem.nodal_loads(mesh, [load])
    assert total[2] == pytest.approx(100.0)
    face2_only = set(mesh.face_nodes([2])) - set(mesh.face_nodes([1]))
    assert all(n not in forces or max(abs(c) for c in forces[n]) < 1e-12 for n in face2_only)
    assert load.describe() == "100 N bearing load along [0, 0, 1] on Face1, Face2"
    with pytest.raises(ToolError, match="faces against"):
        fem.nodal_loads(mesh, [fem.Load([1], force=1.0, direction=(0, 0, -1), bearing=True)])


def test_centrifugal_load_points_away_from_the_axis():
    mesh = fem.read_msh(tet_msh())
    forces, total = fem.centrifugal_loads(mesh, 7850.0, 6000.0, (0, 0, 1), (0, 0, 0))
    omega2 = (6000 * 2 * math.pi / 60) ** 2
    mass = 1000.0 / 6.0 * 7850e-12
    centroid = (2.5, 2.5, 2.5)
    assert total == pytest.approx([mass * omega2 * 2.5, mass * omega2 * 2.5, 0.0])
    assert sum(f[0] for f in forces.values()) == pytest.approx(total[0])
    assert centroid[2] == 2.5 and all(abs(f[2]) < 1e-12 for f in forces.values())
    # about an axis through the centroid the part is balanced
    _f, balanced_total = fem.centrifugal_loads(mesh, 7850.0, 6000.0, (0, 0, 1), centroid)
    assert balanced_total == pytest.approx([0, 0, 0], abs=1e-12)


def test_load_scale_and_balance_with_loads_that_cancel():
    forces = {1: [10.0, 0, 0], 2: [-10.0, 0, 0]}
    assert fem.load_scale(forces, [0, 0, 0]) == pytest.approx(10.0)
    assert fem.balanced([0.05, 0, 0], [0, 0, 0], scale=10.0)
    assert not fem.balanced([1.0, 0, 0], [0, 0, 0], scale=10.0)


def test_supports_symmetry_and_precedence():
    mesh = fem.read_msh(tet_msh())
    assert fem.symmetry_dof(mesh, [1]) == 3 and fem.symmetry_dof(mesh, [2]) == 2 and fem.symmetry_dof(mesh, [4]) == 1
    assert fem.symmetry_dof(mesh, [3]) == 0  # flat but slanted: held by equations along its normal
    n = fem.symmetry_normal(mesh, [3])
    assert sum(c * c for c in n) == pytest.approx(1.0) and all(abs(c) < 0.99 for c in n)
    fixed = fem.Support([1], {1: 0.0, 2: 0.0, 3: 0.0})
    moved = fem.Support([2], {3: -0.5}, "displacement")
    sets = fem.support_sets(mesh, [moved, fixed])  # given in any order: fixed wins on shared nodes
    shared = set(mesh.face_nodes([1])) & set(mesh.face_nodes([2]))
    z_moved = next(ns for name, dof, value, ns in sets if dof == 3 and value == -0.5)
    assert shared and not shared & set(z_moved)
    assert fixed.describe() == "Face1 (fixed)" and moved.describe() == "Face2 (moved z -0.5 mm)"
    assert fem.Support([4], {1: 0.0}, "sliding").describe() == "Face4 (held along x, free to slide otherwise)"
    assert fem.Support([4], {1: 0.0}, "symmetry").describe() == "Face4 (symmetry plane, x held)"


def test_general_deck_with_supports_temperature_and_reactions():
    mesh = fem.read_msh(tet_msh())
    alu = fem.ElasticMaterial("Al", 68900.0, 0.33, 2700.0, 240.0, 23.6e-6)
    sups = [fem.Support([1], {3: 0.0}, "sliding"), fem.Support([4], {1: 0.25}, "displacement")]
    lines = fem.ccx_input(mesh, alu, [], {}, supports=sups, temperature=(20.0, 120.0)).splitlines()
    assert lines[lines.index("*EXPANSION, ZERO=20") + 1] == "2.36e-05"
    assert lines[lines.index("*INITIAL CONDITIONS, TYPE=TEMPERATURE") + 1] == "Nall,20"
    assert lines[lines.index("*TEMPERATURE") + 1] == "Nall,120"
    assert "NS1_3,3,3,0." in lines and "NS2_1,1,1,0.25" in lines
    assert lines.index("*BOUNDARY") > lines.index("*STEP")
    prints = [ln for ln in lines if ln.startswith("*NODE PRINT")]
    assert prints == ["*NODE PRINT, NSET=NR1_1, TOTALS=ONLY", "*NODE PRINT, NSET=NR2_1, TOTALS=ONLY",
                      "*NODE PRINT, NSET=Nfixed, TOTALS=ONLY"]
    with pytest.raises(ToolError, match="thermal expansion"):
        fem.ccx_input(mesh, fem.ElasticMaterial("x", 1000.0, 0.3), [], {}, supports=sups, temperature=(20, 30))
    # the plain deck stays as it was when only fixed faces are given
    steel = fem.ElasticMaterial("S235", 210000.0, 0.3, 7850.0, 235.0)
    assert "Nfixed,1,3,0." in fem.ccx_input(mesh, steel, mesh.face_nodes([1]), {}).splitlines()


def test_buckling_deck_and_factors():
    mesh = fem.read_msh(tet_msh())
    forces, _ = fem.nodal_loads(mesh, [fem.Load([3], force=10.0, direction=(-1, 0, 0))])
    steel = fem.ElasticMaterial("S235", 210000.0, 0.3, 7850.0, 235.0)
    lines = fem.ccx_input(mesh, steel, mesh.face_nodes([1]), forces, buckling=4).splitlines()
    assert lines[lines.index("*BUCKLE") + 1] == "4" and "*STATIC" not in lines
    assert "*CLOAD" in lines and "*EL FILE" not in lines and lines[-1] == "*END STEP"
    dat = """

     B U C K L I N G   F A C T O R   O U T P U T

 MODE NO       BUCKLING
                FACTOR

      1   0.1079500E+02
      2   0.1081200E+02
      3  -0.4000000E+01

 displacements (vx,vy,vz) for set NALL and time  0.1079500E+02
"""
    assert fem.read_buckling(dat) == pytest.approx([10.795, 10.812, -4.0])
    assert fem.read_buckling("no buckling here") == []
    out = fem.buckling_summary([10.795, 10.812, -4.0])
    assert out["lowest_buckling_factor"] == pytest.approx(10.795, rel=1e-3) and "safe against buckling" in out["verdict"]
    assert any("negative" in w for w in out["warnings"])
    assert "buckles" in fem.buckling_summary([0.5])["verdict"]
    assert "less than the recommended margin" in fem.buckling_summary([2.0])["verdict"]
    assert fem.buckling_summary([-2.0])["lowest_buckling_factor"] is None
    with pytest.raises(ToolError, match="compressive"):
        fem.buckling_summary([])


def test_read_reaction_list():
    dat = "\n total force (fx,fy,fz) for set NR1 and time 1\n\n  1.0 2.0 3.0\n" \
          "\n total force (fx,fy,fz) for set NFIXED and time 1\n\n  4.0 5.0 6.0\n"
    assert fem.read_reaction_list(dat) == [[1.0, 2.0, 3.0], [4.0, 5.0, 6.0]]
    assert fem.read_reaction_totals(dat) == [4.0, 5.0, 6.0]


def test_gmsh_refinement_field():
    text = fem.gmsh_script("part.brep", 6, 3.0, refine=([2, 5], 1.0))
    assert "Field[1].SurfacesList = {2, 5};" in text and "Background Field = 2;" in text
    assert "Field[2].SizeMin = 1;" in text and "Field[2].SizeMax = 3;" in text
    assert "Field" not in fem.gmsh_script("part.brep", 6, 3.0)
    assert "Field[2].SizeMin = 0.15;" in fem.gmsh_script("part.brep", 6, 3.0, refine=([1], 0.01))  # >= size_min


def test_face_report():
    sol = bar_solution(fixed_peak=False)
    steel = fem.ElasticMaterial("S235", 210000.0, 0.3, 7850.0, 235.0)
    out = fem.summarize(sol, steel, [1], [0.0, 0.0, -100.0], 1.0, 17.3, 10.0, report_faces=[1, 3])
    rows = {r["face"]: r for r in out["faces"]}
    assert set(rows) == {"Face1", "Face3"}
    for r in rows.values():
        assert r["safety_factor"] == pytest.approx(235 / r["max_von_mises_mpa"], rel=1e-2)
        assert "location_mm" in r and "max_displacement_mm" in r


def test_supports_rotation_and_new_loads_are_parsed():
    sups = fem_tools.parse_supports({"fixed_faces": ["Face1"], "supports": [{"faces": ["Face2"], "fix": ["z", "x"]}],
                                     "symmetry_faces": ["Face3"], "displacements": [{"faces": ["Face4"], "y": 1}]}, 6)
    assert [s.kind for s in sups] == ["fixed", "sliding", "symmetry", "displacement"]
    assert sups[1].values == {1: 0.0, 3: 0.0} and sups[3].values == {2: 1.0}
    assert fem_tools.parse_supports({"supports": [{"faces": ["Face2"], "fix": ["x", "y", "z"]}]}, 6)[0].kind == "fixed"
    for bad, msg in (({}, "no supports"), ({"supports": [{"faces": ["Face1"], "fix": ["w"]}]}, "x, y and/or z"),
                     ({"supports": [{"faces": ["Face1"], "fix": []}]}, "which directions"),
                     ({"displacements": [{"faces": ["Face1"]}]}, "how far"),
                     ({"fixed_faces": ["Face1"], "symmetry_faces": ["Face1"]}, "two supports")):
        with pytest.raises(ToolError, match=msg):
            fem_tools.parse_supports(bad, 6)
    assert fem_tools.parse_rotation({"rpm": 3000}) == (3000.0, (0.0, 0.0, 1.0), (0.0, 0.0, 0.0))
    with pytest.raises(ToolError, match="rpm"):
        fem_tools.parse_rotation({})
    loads = fem_tools.parse_loads([{"faces": ["Face2"], "torque": 12, "axis": [0, 0, 1]},
                                   {"faces": ["Face3"], "force": 50, "direction": [1, 0, 0], "bearing": True}], 6, [1])
    assert loads[0].torque == 12000.0 and loads[1].bearing
    for bad, msg in (([{"faces": ["Face2"], "torque": 1}], "needs its axis"),
                     ([{"faces": ["Face2"], "torque": 1, "force": 2, "axis": [0, 0, 1]}], "on its own"),
                     ([{"faces": ["Face2"], "force": 1, "bearing": True}], "bearing load needs")):
        with pytest.raises(ToolError, match=msg):
            fem_tools.parse_loads(bad, 6, [1])


def _nsets(lines):
    """The node sets of a deck: name -> nodes."""
    out, name = {}, None
    for ln in lines:
        if ln.startswith("*NSET, NSET="):
            name = ln.split("=", 1)[1]
            out[name] = []
        elif ln.startswith("*"):
            name = None
        elif name is not None:
            out[name] += [int(v) for v in ln.split(",") if v.strip()]
    return out


def test_each_support_s_reaction_counts_a_shared_node_once():
    # Face1 fixed and Face4 moved along x share the edge 1-3: its nodes are held by the fixed support (it comes
    # first), so only that support's reaction counts them, and the supports' reactions add up to the total
    mesh = fem.read_msh(tet_msh())
    steel = fem.ElasticMaterial("S235", 210000.0, 0.3, 7850.0, 235.0)
    fixed, moved = fem.Support([1], {1: 0.0, 2: 0.0, 3: 0.0}), fem.Support([4], {1: 0.25}, "displacement")
    shared = set(mesh.face_nodes([1])) & set(mesh.face_nodes([4]))
    assert shared
    for sups in ([fixed, moved], [moved, fixed]):  # whichever order they are given in
        layout = fem.reaction_sets(mesh, sups)
        mine, theirs = layout[sups.index(fixed)], layout[sups.index(moved)]
        assert [d for d, _ns in mine] == [1, 2, 3] and all(shared <= set(ns) for _d, ns in mine)
        assert [d for d, _ns in theirs] == [1] and not shared & set(theirs[0][1])
        assert sorted(mine[0][1] + theirs[0][1]) == sorted(set(mesh.face_nodes([1, 4])))
        sets = _nsets(fem.ccx_input(mesh, steel, [], {}, supports=sups).splitlines())
        names = fem.reaction_set_names(layout)
        assert [sets[n] for n in names] == [ns for entries in layout for _d, ns in entries]


def test_a_shared_edge_s_reaction_goes_to_the_support_holding_each_direction():
    # a rod held along x at both ends by sliding supports, and along y on a side: the side's support comes
    # before the far end's (same kind, given first) and owns the shared edge's nodes in y, but their reaction
    # along x is the far end's, which holds them along x
    mesh = fem.read_msh(tet_msh())
    near, side, far = (fem.Support([1], {3: 0.0}, "sliding"), fem.Support([2], {2: 0.0}, "sliding"),
                       fem.Support([4], {1: 0.0}, "sliding"))
    layout = fem.reaction_sets(mesh, [near, side, far])
    assert [[d for d, _ns in entries] for entries in layout] == [[3], [2], [1]]
    assert layout[2][0][1] == mesh.face_nodes([4])  # every node of Face4, shared edges included
    # each takes its own direction of its sets' reactions, less the loads on those nodes
    n = layout[2][0][1][0]
    per = fem.holder_reactions([[5.0, 7.0, 11.0], [13.0, 17.0, 19.0], [23.0, 29.0, 31.0]], layout, {n: [3.0, 1.0, 1.0]})
    assert per == [[0.0, 0.0, 11.0 - (1.0 if n in layout[0][0][1] else 0.0)],
                   [0.0, 17.0 - (1.0 if n in layout[1][0][1] else 0.0), 0.0], [20.0, 0.0, 0.0]]
    # an inclined plane, the caller's own nodes and springs take their sets' whole reaction
    tilted = fem.Support([2], {}, "symmetry", normal=(0.6, 0.8, 0.0))
    assert fem.reaction_sets(mesh, [near, tilted])[1] == [(0, mesh.face_nodes([2]))]
    assert fem.reaction_sets(mesh, [near], fixed_nodes=[1, 2], spring_nodes=[[3]]) == [[(0, [1, 2])], [(0, [3])]]
    assert fem.holder_reactions([[1.0, 2.0, 3.0]], [[(0, [3])]], {}) == [[1.0, 2.0, 3.0]]


def test_summary_does_not_check_equilibrium_when_faces_are_moved():
    # the reaction holds the force that moves the faces as well as the loads: no false warning
    sol = bar_solution(fixed_peak=False)
    steel = fem.ElasticMaterial("S235", 210000.0, 0.3, 7850.0, 235.0)
    out = fem.summarize(sol, steel, [1], [0.0, 0.0, -50.0], 1.0, 17.3, 10.0, moved=True)
    assert out["reaction_force_n"] == [0.0, 0.0, 100.0] and out["applied_force_n"] == [0.0, 0.0, -50.0]
    assert "equilibrium_error_percent" not in out
    assert not any("support reaction" in w for w in out.get("warnings", []))
    # without moved faces the same imbalance is flagged
    out = fem.summarize(sol, steel, [1], [0.0, 0.0, -50.0], 1.0, 17.3, 10.0)
    assert any("support reaction" in w for w in out["warnings"])
