"""Assemblies in analyze_stress without FreeCAD or the solver: face names through several objects, finding
the faces that touch, the solver input with a material per solid and ties, and the per-part result."""

import pytest
from pytest import approx

from openfillet.tools import fem, fem_assembly as A
from openfillet.tools.registry import ToolError

from test_fem import CORNERS, GMSH_EDGES

STEEL = fem.ElasticMaterial("Steel", 210000.0, 0.3, 7850.0, 235.0, 12e-6)
ALU = fem.ElasticMaterial("Aluminium", 70000.0, 0.33, 2700.0, 120.0, 23e-6)


def two_tets(gap=0.0, shift=0.0):
    """Two 10-node tetrahedra as two solids: the second is the first mirrored in its face on z = 0 (moved
    ``gap`` below it and ``shift`` along x). Faces 1 to 4 are the first solid's, 5 to 8 the second's; faces 1
    and 5 are the ones on z = 0."""
    lines = ["$MeshFormat", "2.2 0 8", "$EndMeshFormat"]
    nodes, elems = [], []
    for solid, (sign, dz, dx) in enumerate(((1.0, 0.0, 0.0), (-1.0, -gap, shift))):
        base = 10 * solid
        pts = {n: (p[0] + dx, p[1], sign * p[2] + dz) for n, p in CORNERS.items()}
        for k, (a, b) in enumerate(GMSH_EDGES):
            pts[5 + k] = tuple((pts[a][d] + pts[b][d]) / 2.0 for d in range(3))
        nodes += ["%d %g %g %g" % (base + n, p[0], p[1], p[2]) for n, p in sorted(pts.items())]
        mid = {frozenset(e): 5 + k for k, e in enumerate(GMSH_EDGES)}
        for face, (a, b, c) in enumerate(((1, 2, 3), (1, 4, 2), (2, 4, 3), (1, 3, 4)), 1):
            ids = [a, b, c, mid[frozenset((a, b))], mid[frozenset((b, c))], mid[frozenset((c, a))]]
            number = 4 * solid + face
            elems.append("%d 9 2 %d %d %s" % (len(elems) + 1, number, number, " ".join(str(base + i) for i in ids)))
    for solid in range(2):
        conn = [10 * solid + i for i in range(1, 11)]
        elems.append("%d 11 2 1 %d %s" % (len(elems) + 1, solid + 1, " ".join(map(str, conn))))
    lines += ["$Nodes", str(len(nodes))] + nodes + ["$EndNodes", "$Elements", str(len(elems))] + elems
    return fem.read_msh("\n".join(lines + ["$EndElements"]) + "\n")


PARTS = A.Parts(["Plate", "Block"], ["Base plate", "Block"], [6, 10], [12, 24])


def test_faces_are_named_with_their_object():
    assert PARTS.global_name("Plate.Face3") == "Face3" and PARTS.global_name("Block.Face1") == "Face7"
    assert PARTS.global_name("Base plate.Face6") == "Face6" and PARTS.global_name("block.face 10") == "Face16"
    assert PARTS.global_name("Block.Edge2", "Edge") == "Edge14"
    assert PARTS.face_name(6) == "Plate.Face6" and PARTS.face_name(7) == "Block.Face1"
    assert PARTS.face_name(99) == "Face99" and list(PARTS.part_faces(1)) == list(range(7, 17))
    for bad, message in (("Face3", "name each face with its object"), ("Lid.Face1", "not one of the analysed objects"),
                         ("Plate.Face7", "has Face1 to Face6"), ("Plate.Edge1", "expected a name like")):
        with pytest.raises(ToolError, match=message):
            PARTS.global_name(bad)


def test_arguments_and_results_are_translated():
    a = {"object": "Plate", "fixed_faces": ["Plate.Face1"], "refine_edges": ["Block.Edge1"],
         "loads": [{"faces": ["Block.Face2", "Plate.Face6"], "force": 5}], "supports": [{"faces": ["Block.Face1"], "fix": ["z"]}]}
    g = PARTS.globalise(a)
    assert g["fixed_faces"] == ["Face1"] and g["refine_edges"] == ["Edge13"]
    assert g["loads"] == [{"faces": ["Face8", "Face6"], "force": 5}] and g["supports"][0]["faces"] == ["Face7"]
    assert a["loads"][0]["faces"] == ["Block.Face2", "Plate.Face6"]  # the caller's arguments are left alone
    out = PARTS.localise({"summary": "max at Face8, Face6", "stress": {"faces": ["Face7"], "n": 3},
                          "loads": ["5 N on Face16"], "Surface1": "x"})
    assert out == {"summary": "max at Block.Face2, Plate.Face6", "stress": {"faces": ["Block.Face1"], "n": 3},
                   "loads": ["5 N on Block.Face10"], "Surface1": "x"}


def test_faces_that_lie_on_each_other_are_found():
    mesh = two_tets()
    assert mesh.volumes == 2 and A.face_solids(mesh) == {1: 1, 2: 1, 3: 1, 4: 1, 5: 2, 6: 2, 7: 2, 8: 2}
    bonds = A.touching_faces(mesh, 5.0)
    # only the two faces on z = 0: the other faces share just an edge with them
    assert [(b.slave, b.master) for b in bonds] == [(1, 5)] and bonds[0].area == approx(50.0)
    assert A.loose_solids(mesh, bonds) == []
    # a gap wider than the tolerance, or none within it
    assert A.touching_faces(two_tets(gap=0.5), 5.0) == [] and A.loose_solids(two_tets(gap=0.5), []) == [2]
    assert len(A.touching_faces(two_tets(gap=0.2), 5.0)) == 1
    # moved sideways so that neither face holds a whole triangle of the other: no bond
    assert A.touching_faces(two_tets(shift=9.0), 5.0) == []


def test_solver_input_has_a_material_per_solid_and_ties():
    mesh = two_tets()
    bodies = A.Bodies([STEEL, ALU], A.touching_faces(mesh, 5.0), 0.25)
    deck = fem.ccx_input(mesh, STEEL, mesh.face_nodes([3]), {}, bodies=bodies).splitlines()
    assert deck[deck.index("*ELSET, ELSET=EB1") + 1] == "1," and deck[deck.index("*ELSET, ELSET=EB2") + 1] == "2,"
    side = {f: mesh.tri_elem[mesh.face_tris([f])[0]] for f in (1, 5)}
    assert deck[deck.index("*SURFACE, NAME=TS1, TYPE=ELEMENT") + 1] == "%d,S%d" % side[1]
    assert deck[deck.index("*SURFACE, NAME=TM1, TYPE=ELEMENT") + 1] == "%d,S%d" % side[5]
    assert deck[deck.index("*TIE, NAME=TIE1, POSITION TOLERANCE=0.25, ADJUST=NO") + 1] == "TS1,TM1"
    assert deck[deck.index("*MATERIAL, NAME=MAT1") + 2] == "210000,0.3"
    assert deck[deck.index("*MATERIAL, NAME=MAT2") + 2] == "70000,0.33"
    assert "*SOLID SECTION, ELSET=EB1, MATERIAL=MAT1" in deck and "*SOLID SECTION, ELSET=EB2, MATERIAL=MAT2" in deck
    assert "*SOLID SECTION, ELSET=Eall, MATERIAL=MAT" not in deck
    # each solid's own expansion and density
    warm = fem.ccx_input(mesh, STEEL, mesh.face_nodes([3]), {}, temperature=(20.0, 70.0), bodies=bodies).splitlines()
    assert [warm[i + 1] for i, ln in enumerate(warm) if ln == "*EXPANSION, ZERO=20"] == ["1.2e-05", "2.3e-05"]
    modal = fem.ccx_input(mesh, STEEL, mesh.face_nodes([3]), {}, modes=3, bodies=bodies).splitlines()
    assert [modal[i + 1] for i, ln in enumerate(modal) if ln == "*DENSITY"] == ["7.85e-09", "2.7e-09"]
    bare = A.Bodies([STEEL, fem.ElasticMaterial("Foam", 10.0, 0.3)], bodies.bonds, 0.25)
    with pytest.raises(ToolError, match="needs Foam's density"):
        fem.ccx_input(mesh, STEEL, mesh.face_nodes([3]), {}, modes=3, bodies=bare)
    # one solid: the input is as before
    single = fem.ccx_input(mesh, STEEL, mesh.face_nodes([3]), {}, temperature=(20.0, 70.0)).splitlines()
    assert "*SOLID SECTION, ELSET=Eall, MATERIAL=MAT" in single and "*TIE" not in "\n".join(single)


def test_part_mesh_is_one_solid_of_the_mesh():
    mesh = two_tets()
    second = A.part_mesh(mesh, 2)
    assert second.tets == [mesh.tets[1]] and sorted(set(second.tri_face)) == [5, 6, 7, 8]
    assert all(elem == 1 for elem, _side in second.tri_elem) and second.nodes is mesh.nodes
    assert set(second.used_nodes()) == set(range(11, 21))
    weight = fem.body_loads(second, 2700.0, (0.0, 0.0, -9810.0))[1]
    assert weight[2] == approx(-2700e-12 * fem.tet_volume(mesh, mesh.tets[1]) * 9810.0)


def test_every_part_is_judged_against_its_own_material():
    mesh = two_tets()
    disp = {n: [0.0, 0.0, 0.001 * n] for n in mesh.nodes}
    stress = {n: [100.0 if n <= 10 else 80.0, 0.0, 0.0, 0.0, 0.0, 0.0] for n in mesh.nodes}
    sol = fem.Solution(mesh, disp, stress, {n: fem.von_mises(s) for n, s in stress.items()}, [0.0, 0.0, 50.0])
    out = A.summarize(sol, ["Plate", "Block"], [STEEL, ALU], [3], [0.0, 0.0, -50.0], 5.0, 20.0, 10.0,
                      report_faces=[2, 6], bonded_faces=[1, 5])
    # the block is less stressed, but aluminium is weaker: it governs
    assert out["safety"]["governing_part"] == "Block" and out["safety"]["safety_factor"] == approx(1.5)
    assert out["stress"]["max_von_mises_mpa"] == 80.0 and out["stress"]["part"] == "Block"
    assert out["displacement"]["max_displacement_mm"] == approx(0.02) and out["displacement"]["part"] == "Block"
    rows = {row["object"]: row for row in out["parts"]}
    assert rows["Plate"]["safety_factor"] == approx(2.35) and rows["Plate"]["material"] == "Steel"
    assert rows["Block"]["max_von_mises_mpa"] == 80.0 and rows["Block"]["max_displacement_mm"] == approx(0.02)
    assert [row["face"] for row in out["faces"]] == ["Face2", "Face6"]
    assert out["equilibrium_error_percent"] == 0 and out["reaction_force_n"] == [0.0, 0.0, 50.0]
    # without any strength, the most stressed part is the one shown
    soft = [fem.ElasticMaterial("A", 1000.0, 0.3), fem.ElasticMaterial("B", 1000.0, 0.3)]
    plain = A.summarize(sol, ["Plate", "Block"], soft, [3], [0.0, 0.0, -50.0], 5.0, 20.0, 10.0)
    assert plain["stress"]["part"] == "Plate" and plain["safety"]["safety_factor"] is None


def test_registry_entry():
    from openfillet.tools import build_registry

    props = build_registry().get("analyze_stress").parameters["properties"]
    assert props["objects"]["type"] == "array" and "Bracket.Face3" in props["objects"]["description"]
