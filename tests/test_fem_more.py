"""Moments, remote loads, springs, inclined symmetry and face temperatures for analyze_stress, without
FreeCAD (fem_more and its hooks in fem)."""

import pytest
from pytest import approx

from openfillet.tools import fem, fem_more
from openfillet.tools.registry import ToolError
from test_fem import tet_msh


def _square(n=4, size=10.0, z=0.0):
    """Triangle centroids and areas tiling a size x size square at height z."""
    cents, areas = [], []
    h = size / n
    for i in range(n):
        for j in range(n):
            x0, y0 = i * h, j * h
            for tri in (((x0, y0), (x0 + h, y0), (x0 + h, y0 + h)), ((x0, y0), (x0 + h, y0 + h), (x0, y0 + h))):
                cents.append((sum(p[0] for p in tri) / 3, sum(p[1] for p in tri) / 3, z))
                areas.append(h * h / 2)
    return cents, areas


def _resultants(cents, areas, tractions, about):
    force = [sum(a * t[k] for a, t in zip(areas, tractions)) for k in range(3)]
    moment = [0.0, 0.0, 0.0]
    for p, a, t in zip(cents, areas, tractions):
        m = fem_more._cross(fem_more._sub(p, about), t)
        for k in range(3):
            moment[k] += a * m[k]
    return force, moment


def test_moment_tractions_carry_the_moment_and_no_force():
    cents, areas = _square()
    tr, c = fem_more.rigid_tractions(cents, areas, (0, 0, 0), (1000.0, -500.0, 2000.0))
    assert c == approx((5, 5, 0))
    force, moment = _resultants(cents, areas, tr, c)
    assert force == approx([0, 0, 0], abs=1e-9) and moment == approx([1000, -500, 2000])


def test_remote_force_adds_its_lever_arm():
    cents, areas = _square()
    tr, c = fem_more.rigid_tractions(cents, areas, (0, 0, -100.0), (0, 0, 0), point=(5, 5, 50))
    force, moment = _resultants(cents, areas, tr, c)
    assert force == approx([0, 0, -100]) and moment == approx([0, 0, 0], abs=1e-9)  # straight above: no moment
    tr, c = fem_more.rigid_tractions(cents, areas, (100.0, 0, 0), (0, 0, 0), point=(5, 5, 50))
    force, moment = _resultants(cents, areas, tr, c)
    assert force == approx([100, 0, 0]) and moment == approx([0, 5000, 0])  # (P - c) x F


def test_moment_on_a_line_of_faces_is_refused():
    with pytest.raises(ToolError, match="one line"):
        fem_more.rigid_tractions([(0, 0, 0), (1, 0, 0), (2, 0, 0)], [1, 1, 1], (0, 0, 0), (100, 0, 0))


def test_mesh_moment_load_balances():
    mesh = fem.read_msh(tet_msh())
    load = fem.Load([1], moment=(0, 0, 1000.0))
    with pytest.raises(ToolError, match="one line"):  # one triangle: no area to turn about
        fem.nodal_loads(mesh, [load])
    assert "N*m moment on Face1" in load.describe()
    tri = mesh.tris[mesh.tri_face.index(1)]
    c = [sum(mesh.nodes[n][k] for n in tri[:3]) / 3 for k in range(3)]
    n = fem.tri_area_normal(mesh, tri)[1]
    point = (c[0] + 5 * n[0], c[1] + 5 * n[1], c[2] + 5 * n[2])  # in line with the force: no moment
    remote = fem.Load([1], force=10.0, direction=tuple(n), point=point, remote=True)
    total = fem.nodal_loads(mesh, [remote])[1]
    assert total == approx([10 * c for c in n]) and "rigid bracket" in remote.describe()


def test_springs_share_stiffness_by_area():
    mesh = fem.read_msh(tet_msh())
    tris_of = lambda fs: [t for t, f in zip(mesh.tris, mesh.tri_face) if f in set(fs)]  # noqa: E731
    area = sum(fem.tri_area_normal(mesh, t)[0] for t in tris_of([1]))
    sp = fem_more.Spring([1], stiffness=500.0)
    deck = fem_more.spring_deck(mesh.nodes, tris_of, lambda t: fem.tri_area_normal(mesh, t), [sp], 1000, 50)
    assert sum(k for _e, _n, _g, k in deck.elements) == approx(500.0)
    assert deck.totals == [approx(500.0)] and len(deck.per_spring[0]) == len(deck.elements) == 3  # mid-side nodes
    assert min(deck.ground) == 1000 and deck.elements[0][0] == 50
    found = fem_more.spring_deck(mesh.nodes, tris_of, lambda t: fem.tri_area_normal(mesh, t),
                                 [fem_more.Spring([1], modulus=2.0, directions=["x", "z"])], 1000, 50)
    assert found.totals == [approx(2.0 * area)] and len(found.elements) == 6
    assert "N/mm^3 foundation" in fem_more.Spring([1], modulus=2.0).describe()


def test_deck_with_springs_planes_and_face_temperatures():
    mesh = fem.read_msh(tet_msh())
    steel = fem.ElasticMaterial("S", 210000.0, 0.3, 7.85e-9, 235.0, 1.2e-5)
    tris_of = lambda fs: [t for t, f in zip(mesh.tris, mesh.tri_face) if f in set(fs)]  # noqa: E731
    deck = fem_more.spring_deck(mesh.nodes, tris_of, lambda t: fem.tri_area_normal(mesh, t),
                                [fem_more.Spring([2], stiffness=100.0)], 100, 2)
    plane = fem.Support([3], {}, "symmetry")
    plane.normal = fem.symmetry_normal(mesh, [3])
    text = fem.ccx_input(mesh, steel, [], {}, supports=[fem.Support([1], {1: 0.0, 2: 0.0, 3: 0.0}), plane],
                         springs=deck, face_temperatures=[fem_more.FaceTemperature([1], 80.0)])
    assert "*ELEMENT, TYPE=SPRINGA, ELSET=ES2" in text and "*SPRING, ELSET=ES2" in text
    assert "Nground,1,3,0." in text and "*EQUATION" in text
    assert "*COUPLED TEMPERATURE-DISPLACEMENT, STEADY STATE" in text and "NT1,11,11,80" in text
    assert "*CONDUCTIVITY" in text and "U,NT" in text and "*NSET, NSET=NR3" in text
    with pytest.raises(ToolError, match="expansion"):
        fem.ccx_input(mesh, fem.ElasticMaterial("X", 1e3, 0.3, 1e-9, 1.0, 0.0), [], {},
                      supports=[fem.Support([1], {1: 0.0, 2: 0.0, 3: 0.0})],
                      face_temperatures=[fem_more.FaceTemperature([2], 50.0)])


def test_plane_equations_skip_held_directions():
    taken = {1: {1, 2, 3}, 2: {1}}
    eqs = fem_more.plane_equations([1, 2, 3], (0.6, 0.8, 0.0), taken)
    assert [e[0] for e in eqs] == [2, 3]
    assert eqs[0][1] == 2 and eqs[1][1] == 2  # the largest component not already taken
    lines = fem_more.equation_lines(eqs)
    assert lines[0] == "*EQUATION" and lines[1] == "2" and lines[2].startswith("2,2,0.8")
    assert fem_more.equation_lines([]) == []


def test_temperature_sets_and_summary():
    face_nodes = {1: [1, 2, 3], 2: [3, 4]}
    sets = fem_more.temperature_sets(lambda fs: [n for f in fs for n in face_nodes[f]],
                                     [fem_more.FaceTemperature([1], 100), fem_more.FaceTemperature([2], 20)])
    assert sets == [("NT1", 100, [1, 2, 3]), ("NT2", 20, [4])]
    assert fem_more.temperature_summary({1: [20.0], 2: [99.5], 9: [500.0]}, [1, 2]) == {"min_c": 20.0, "max_c": 99.5}
    with pytest.raises(ToolError):
        fem_more.temperature_summary({}, [1])


def test_gmsh_refines_edges_and_points_with_a_min_field():
    text = fem.gmsh_script("part.brep", 6, 3.0, refine=([2], 1.0), refine_edges=[4, 7], refine_points=[(1, 2, 3)])
    assert "Field[1].SurfacesList = {2};" in text and "Field[3].CurvesList = {4, 7};" in text
    assert "Point(900001) = {1, 2, 3};" in text and "Field[5].PointsList = {900001};" in text
    assert "Field[7] = Min;" in text and "Field[7].FieldsList = {2, 4, 6};" in text and "Background Field = 7;" in text
    alone = fem.gmsh_script("part.brep", 6, 3.0, refine=([], 1.0), refine_edges=[3])
    assert "Field[1].CurvesList = {3};" in alone and "Background Field = 2;" in alone and "= Min;" not in alone
