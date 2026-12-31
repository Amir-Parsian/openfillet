"""Stress analysis of several parts: joining meshes, surfaces, the solver deck, reading results.

No FreeCAD, no Gmsh, no CalculiX: the meshes are boxes of tetrahedra built here, the solver's output
is written by hand in its format. tests/freecad/test_fem_assembly_freecad.py runs the real programs.
"""

from __future__ import annotations

import dataclasses
import math

import pytest
from pytest import approx

from openfillet.agent import toolsets
from openfillet.tools import ToolError, build_registry
from openfillet.tools import fem
from openfillet.tools import fem_assembly as fa
from openfillet.tools import fem_assembly_tools as tools

STEEL = fem.ElasticMaterial("steel", 210000.0, 0.3, 7850.0, 235.0)
ALU = fem.ElasticMaterial("aluminium", 70000.0, 0.33, 2700.0, 240.0)

# a cube of six tetrahedra around the diagonal 0-7 (corners numbered x + 2 y + 4 z)
KUHN = ((0, 1, 3, 7), (0, 3, 2, 7), (0, 2, 6, 7), (0, 6, 4, 7), (0, 4, 5, 7), (0, 5, 1, 7))


def box_mesh(origin, size, cells):
    """A box of 10-node tetrahedra as the mesher would deliver it: nodes from 1, boundary triangles that
    point outwards, faces numbered like a FreeCAD box (1 x-, 2 x+, 3 y-, 4 y+, 5 z-, 6 z+)."""
    nx, ny, nz = cells
    mesh = fem.Mesh(volumes=1)
    ids = {}

    def node(key):
        if key not in ids:
            ids[key] = len(ids) + 1
            mesh.nodes[ids[key]] = tuple(origin[k] + size[k] * key[k] / (2.0 * cells[k]) for k in range(3))
        return ids[key]

    faces = {}
    for i in range(nx):
        for j in range(ny):
            for k in range(nz):
                corner = [(2 * (i + (c & 1)), 2 * (j + ((c >> 1) & 1)), 2 * (k + ((c >> 2) & 1))) for c in range(8)]
                for tet in KUHN:
                    keys = [corner[c] for c in tet]
                    a, b, c, d = keys
                    edge1 = [b[n] - a[n] for n in range(3)]
                    edge2 = [c[n] - a[n] for n in range(3)]
                    edge3 = [d[n] - a[n] for n in range(3)]
                    if fem._dot(fem._cross(edge1, edge2), edge3) < 0:
                        keys[1], keys[2] = keys[2], keys[1]
                    mids = [tuple((keys[p][n] + keys[q][n]) // 2 for n in range(3)) for p, q in fem._TET_EDGES]
                    mesh.tets.append(tuple(node(key) for key in keys + mids))
                    for p, q, r in fem._TET_FACES:
                        other = [n for n in range(4) if n not in (p, q, r)][0]
                        faces.setdefault(frozenset((keys[p], keys[q], keys[r])), []).append(
                            (keys[p], keys[q], keys[r], keys[other]))
    limit = (2 * nx, 2 * ny, 2 * nz)
    for found in faces.values():
        if len(found) != 1:
            continue
        a, b, c, inside = found[0]
        normal = fem._cross([b[n] - a[n] for n in range(3)], [c[n] - a[n] for n in range(3)])
        if fem._dot(normal, [inside[n] - a[n] for n in range(3)]) > 0:
            b, c = c, b
        face = 0
        for axis in range(3):
            if a[axis] == b[axis] == c[axis] == 0:
                face = 2 * axis + 1
            elif a[axis] == b[axis] == c[axis] == limit[axis]:
                face = 2 * axis + 2
        mid = [tuple((p[n] + q[n]) // 2 for n in range(3)) for p, q in ((a, b), (b, c), (c, a))]
        mesh.tris.append(tuple(node(key) for key in [a, b, c] + mid))
        mesh.tri_face.append(face)
    return mesh


def stack(cells_top=(2, 2, 2), top_origin=(0.0, 0.0, 10.0), top_size=(10.0, 10.0, 10.0), top_material=ALU):
    """A 10 mm steel cube (2 x 2 x 2 cells) with a second box on its top face."""
    return fa.combine([("Lower", "Lower", box_mesh((0.0, 0.0, 0.0), (10.0, 10.0, 10.0), (2, 2, 2)), STEEL, 5.0),
                       ("Upper", "Upper block", box_mesh(top_origin, top_size, cells_top), top_material, 5.0)])


def bonded(asm, **kw):
    conn = fa.Connection(0, 1, fa.BONDED, [6], [5], 100.0)
    fa.prepare(asm, [conn], 0.01, **kw)
    return conn


# ----------------------------------------------------------------------
# one model from several meshes
# ----------------------------------------------------------------------

def test_the_test_mesh_is_a_valid_box():
    mesh = box_mesh((0.0, 0.0, 0.0), (10.0, 20.0, 30.0), (1, 2, 3))
    assert len(mesh.tets) == 36 and sorted(set(mesh.tri_face)) == [1, 2, 3, 4, 5, 6]
    assert sum(fem.tet_volume(mesh, t) for t in mesh.tets) == approx(6000.0)
    stats = fem.face_stats(mesh)
    assert stats[6][0] == approx(200.0) and stats[2][0] == approx(600.0)
    area, normal = fem.tri_area_normal(mesh, [t for t, f in zip(mesh.tris, mesh.tri_face) if f == 6][0])
    assert normal == approx((0.0, 0.0, 1.0))


def test_combine_numbers_nodes_elements_and_faces_one_after_the_other():
    asm = stack(cells_top=(3, 3, 1))
    lower, upper = asm.parts
    assert (lower.first_element, upper.first_element) == (1, 49)
    assert min(lower.mesh.nodes) == 1 and min(upper.mesh.nodes) == max(lower.mesh.nodes) + 1
    assert not set(lower.mesh.nodes) & set(upper.mesh.nodes)
    assert len(asm.mesh.nodes) == len(lower.mesh.nodes) + len(upper.mesh.nodes)
    assert asm.mesh.tets[:48] == lower.mesh.tets and asm.mesh.tets[48:] == upper.mesh.tets
    # each part keeps its own face numbers; the combined mesh has them one after the other, for the plot
    assert sorted(set(upper.mesh.tri_face)) == [1, 2, 3, 4, 5, 6] and (lower.face_offset, upper.face_offset) == (0, 6)
    assert sorted(set(asm.mesh.tri_face)) == list(range(1, 13))
    assert asm.part_of_face(6) == (lower, 6) and asm.part_of_face(7) == (upper, 1)
    assert lower.diagonal == approx(math.sqrt(300.0)) and lower.min_dimension == approx(10.0)
    assert upper.edge < lower.edge  # the mean edge of the boundary triangles: 3 cells against 2 per 10 mm
    assert upper.material is ALU and upper.label == "Upper block"
    with pytest.raises(ToolError, match="no volume elements"):
        fa.combine([("A", "A", fem.Mesh(), STEEL, 1.0)])


def test_element_faces_are_calculix_face_numbers():
    # CalculiX: S1 = nodes 1-2-3, S2 = 1-4-2, S3 = 2-4-3, S4 = 3-4-1 of the element
    asm = stack()
    for part in asm.parts:
        owners = fa.element_faces(part)
        assert len(owners) == len(part.mesh.tris)
        seen = set()
        for tri, (element, face) in zip(part.mesh.tris, owners):
            tet = part.mesh.tets[element - part.first_element]
            corners = {1: (0, 1, 2), 2: (0, 3, 1), 3: (1, 3, 2), 4: (2, 3, 0)}[face]
            assert {tet[c] for c in corners} == set(tri[:3])
            # the face's mid-side nodes are the triangle's too
            assert set(tri[3:]) <= set(tet[4:])
            seen.add(face)
        assert seen == {1, 3}  # the faces with the cube's diagonal (S2 and S4 here) are inside
    assert fa.element_faces(asm.parts[1])[0][0] >= asm.parts[1].first_element
    # one tetrahedron, all four faces outside: element 1 of a second part whose elements start at 7
    tet = fem.Mesh(volumes=1)
    corners = {1: (0.0, 0.0, 0.0), 2: (10.0, 0.0, 0.0), 3: (0.0, 10.0, 0.0), 4: (0.0, 0.0, 10.0)}
    tet.nodes.update(corners)
    mid = {}
    for k, (a, b) in enumerate(fem._TET_EDGES):
        mid[frozenset((a + 1, b + 1))] = 5 + k
        tet.nodes[5 + k] = tuple((corners[a + 1][n] + corners[b + 1][n]) / 2.0 for n in range(3))
    tet.tets.append(tuple(range(1, 11)))
    for a, b, c in ((2, 4, 3), (1, 2, 4), (3, 4, 1), (1, 3, 2)):  # S3, S2, S4, S1, each in some rotation
        tet.tris.append((a, b, c, mid[frozenset((a, b))], mid[frozenset((b, c))], mid[frozenset((c, a))]))
        tet.tri_face.append(len(tet.tris))
    alone = fa.PartMesh(0, "T", "T", tet, STEEL, first_element=7)
    assert fa.element_faces(alone) == [(7, 3), (7, 2), (7, 4), (7, 1)]
    tet.tris.append((1, 2, 99, 5, 6, 7))
    with pytest.raises(ToolError, match="belongs to no element"):
        fa.element_faces(alone)


def test_point_triangle_distance():
    a, b, c = (0.0, 0.0, 0.0), (4.0, 0.0, 0.0), (0.0, 4.0, 0.0)
    d = fa.point_triangle_distance2
    assert d((1.0, 1.0, 3.0), a, b, c) == approx(9.0)  # above the inside
    assert d((1.0, 1.0, 0.0), a, b, c) == approx(0.0)
    assert d((-3.0, -4.0, 0.0), a, b, c) == approx(25.0)  # nearest a corner
    assert d((2.0, -2.0, 0.0), a, b, c) == approx(4.0)  # nearest an edge
    assert d((4.0, 4.0, 0.0), a, b, c) == approx(8.0)  # nearest the long edge
    assert d((6.0, -1.0, 2.0), a, b, c) == approx(4.0 + 1.0 + 4.0)
    assert d((1.0, 0.0, 0.0), a, a, a) == approx(1.0)  # a degenerate triangle


def test_touching_nodes_are_those_on_the_other_parts_triangles():
    asm = stack(cells_top=(3, 3, 1))
    lower, upper = asm.parts
    found = fa.touching_nodes(upper.mesh, [5], lower.mesh, [6], 0.01)
    assert found == sorted(upper.mesh.face_nodes([5])) and len(found) == 49
    assert fa.touching_nodes(upper.mesh, [6], lower.mesh, [6], 0.01) == []
    assert fa.touching_nodes(upper.mesh, [5], lower.mesh, [5], 0.01) == []
    # a smaller block on the cube: all of its bottom nodes, but only the cube's nodes under it
    small = stack(top_origin=(0.0, 0.0, 10.0), top_size=(5.0, 5.0, 5.0))
    lower, upper = small.parts
    assert len(fa.touching_nodes(upper.mesh, [5], lower.mesh, [6], 0.01)) == 25
    under = fa.touching_nodes(lower.mesh, [6], upper.mesh, [5], 0.01)
    assert len(under) == 9 and all(lower.mesh.nodes[n][0] <= 5.0 and lower.mesh.nodes[n][1] <= 5.0 for n in under)
    # a gap wider than the tolerance: nothing
    apart = stack(top_origin=(0.0, 0.0, 10.5))
    assert fa.touching_nodes(apart.parts[1].mesh, [5], apart.parts[0].mesh, [6], 0.1) == []
    assert len(fa.touching_nodes(apart.parts[1].mesh, [5], apart.parts[0].mesh, [6], 0.6)) == 25


def test_flat_normal_tells_flat_from_folded():
    mesh = box_mesh((0.0, 0.0, 0.0), (10.0, 10.0, 10.0), (2, 2, 2))
    assert fa.flat_normal(mesh, [6]) == approx((0.0, 0.0, 1.0))
    assert fa.flat_normal(mesh, [1]) == approx((-1.0, 0.0, 0.0))
    assert fa.flat_normal(mesh, [5, 6]) is None and fa.flat_normal(mesh, [2, 6]) is None
    assert fa.flat_normal(mesh, [6], nodes=set()) is None


# ----------------------------------------------------------------------
# connections
# ----------------------------------------------------------------------

def test_the_finer_mesh_is_the_slave_and_its_nodes_are_tied():
    asm = stack(cells_top=(3, 3, 1))
    conn = bonded(asm)
    assert (conn.slave, conn.master, conn.name) == (1, 0, "T1")
    assert conn.nodes == sorted(asm.parts[1].mesh.face_nodes([5]))
    assert conn.tolerance == approx(0.01 + 0.1 * fa.mean_edge(asm.parts[0].mesh, [6]))
    # equal meshes: the later part
    assert bonded(stack()).slave == 1
    coarse_top = fa.combine([("A", "A", box_mesh((0.0, 0.0, 0.0), (10.0, 10.0, 10.0), (4, 4, 2)), STEEL, 2.0),
                             ("B", "B", box_mesh((0.0, 0.0, 10.0), (10.0, 10.0, 10.0), (1, 1, 1)), STEEL, 9.0)])
    conn = bonded(coarse_top)
    assert (conn.slave, conn.master) == (0, 1) and conn.nodes == sorted(coarse_top.parts[0].mesh.face_nodes([6]))


def test_tied_nodes_leave_out_fixed_ones_and_are_tied_once():
    asm = stack(cells_top=(3, 3, 1))
    nodes = sorted(asm.parts[1].mesh.face_nodes([5]))
    held = {nodes[0]: {1, 2, 3}, nodes[1]: {3}}
    conn = bonded(asm, held=held)
    assert nodes[0] not in conn.nodes and nodes[1] in conn.nodes and len(conn.nodes) == len(nodes) - 1
    # three boxes in a row along x, the middle one the finest: its nodes follow both neighbours, and the edge
    # nodes of a part that touches two others at once are tied to one of them only
    row = fa.combine([("A", "A", box_mesh((0.0, 0.0, 0.0), (10.0, 10.0, 10.0), (2, 2, 2)), STEEL, 5.0),
                      ("B", "B", box_mesh((10.0, 0.0, 0.0), (10.0, 10.0, 10.0), (3, 3, 3)), STEEL, 3.0),
                      ("C", "C", box_mesh((10.0, 0.0, 10.0), (10.0, 10.0, 10.0), (2, 2, 2)), STEEL, 5.0)])
    first, second = fa.Connection(0, 1, fa.BONDED, [2], [1], 100.0), fa.Connection(1, 2, fa.BONDED, [6], [5], 100.0)
    fa.prepare(row, [first, second], 0.01)
    assert first.slave == 1 and second.slave == 1 and (first.name, second.name) == ("T1", "T2")
    assert not set(first.nodes) & set(second.nodes)
    assert len(first.nodes) == 49 and len(second.nodes) == 49 - 7  # the shared edge went to the first
    with pytest.raises(ToolError, match="do not meet"):
        fa.prepare(row, [fa.Connection(0, 2, fa.BONDED, [1], [2], 1.0)], 0.01)


def test_contact_stiffness_follows_the_softer_material_and_the_mesh():
    asm = stack(cells_top=(4, 4, 1))
    conn = fa.Connection(1, 0, fa.CONTACT, [5], [6], 100.0, friction=0.2)
    free = fa.Connection(0, 1, fa.FREE)
    fa.prepare(asm, [free, conn], 0.01)
    assert (conn.name, conn.slave, conn.master, conn.flat) == ("C1", 1, 0, True) and conn.nodes == []
    edge = fa.mean_edge(asm.parts[1].mesh, [5])
    assert conn.stiffness == approx(10.0 * 70000.0 / edge)
    assert free.name == "" and free.slave == -1


def test_parts_that_nothing_holds_are_refused_by_name():
    labels = ["Base", "Bracket", "Pin", "Cover"]
    chain = [fa.Connection(0, 1, fa.BONDED), fa.Connection(1, 2, fa.CONTACT)]
    assert fa.groups(4, [(0, 1), (2, 3)]) == [[0, 1], [2, 3]] and fa.groups(2, []) == [[0], [1]]
    with pytest.raises(ToolError) as err:
        fa.check_held(labels, chain, supported={0}, fixed={0})
    assert "Cover has no support and touches no other part" in str(err.value) and "Pin" not in str(err.value)
    with pytest.raises(ToolError) as err:
        fa.check_held(labels, [chain[0], fa.Connection(2, 3, fa.BONDED)], supported={0}, fixed={0})
    assert "Pin and Cover are joined to each other but to no part with a support" in str(err.value)
    with pytest.raises(ToolError, match="Bracket, Pin, Cover have no support"):
        fa.check_held(labels, [fa.Connection(0, 1, fa.FREE)], supported={0}, fixed={0})
    assert fa.loose_groups(4, chain, {0}) == [[3]]
    # held: the pin, behind a contact, and the cover, on a sliding support, get soft springs
    everything = chain + [fa.Connection(0, 3, fa.FREE)]
    assert fa.check_held(labels, everything, supported={0, 3}, fixed={0}) == [2, 3]
    assert fa.check_held(labels, chain + [fa.Connection(2, 3, fa.BONDED)], supported={0, 3}, fixed={0, 3}) == []
    assert fa.check_held(labels[:2], chain[:1], supported={0, 1}, fixed=set()) == [0, 1]


# ----------------------------------------------------------------------
# soft springs and the solver deck
# ----------------------------------------------------------------------

def test_stabiliser_puts_springs_on_copies_of_the_corner_nodes():
    from openfillet.tools.fem_more import GROUND_OFFSET

    asm = stack()
    upper = asm.parts[1]
    assert fa.stabiliser_stiffness(upper) == approx(1e-5 * 70000.0 * 10.0 ** 2 / math.sqrt(300.0))
    slender = fa.combine([("Beam", "Beam", box_mesh((0.0, 0.0, 0.0), (100.0, 10.0, 5.0), (4, 1, 1)), STEEL, 5.0)]).parts[0]
    assert fa.stabiliser_stiffness(slender, 1e-7) == approx(1e-7 * 210000.0 * 25.0 / slender.diagonal)
    st = fa.stabiliser(upper, 1000, 500, stiffness=24.0)
    assert len(st.nodes) == 8 and len(st.copies) == 8 and len(st.ground) == 24 and len(st.elements) == 24
    corners = {upper.mesh.nodes[n] for n in st.nodes}
    assert corners == {(x, y, z) for x in (0.0, 10.0) for y in (0.0, 10.0) for z in (10.0, 20.0)}
    assert min(st.copies) == 1000 and max(st.ground) == 1000 + 32 - 1
    assert [e[0] for e in st.elements] == list(range(500, 524))
    assert sum(e[3] for e in st.elements) == approx(3 * 24.0) and st.elements[0][3] == approx(3.0)
    for _element, copy, ground, _k in st.elements:
        node, position = st.copies[copy]
        assert position == upper.mesh.nodes[node]
        offset = [st.ground[ground][k] - position[k] for k in range(3)]
        assert sorted(abs(o) for o in offset) == [0.0, 0.0, GROUND_OFFSET]


def deck_of(asm, connections, **kw):
    lower = asm.parts[0]
    boundary = [("P1NS1_%d" % dof, dof, 0.0, sorted(lower.mesh.face_nodes([5]))) for dof in (1, 2, 3)]
    top = sorted(asm.parts[1].mesh.face_nodes([6]))
    forces = {n: [0.0, 0.0, -1000.0 / len(top)] for n in top}
    return fa.ccx_deck(asm, connections, boundary, forces, **kw), forces


def test_deck_for_a_bonded_pair_is_one_linear_step_with_a_tie():
    asm = stack(cells_top=(3, 3, 1))
    conn = bonded(asm)
    deck, _forces = deck_of(asm, [conn])
    lines = deck.splitlines()
    assert "*ELEMENT, TYPE=C3D10, ELSET=P1" in lines and "*ELEMENT, TYPE=C3D10, ELSET=P2" in lines
    assert lines[lines.index("*ELEMENT, TYPE=C3D10, ELSET=P2") + 1].startswith("49,")
    # the master: element faces of the coarser part's top; the slave: the nodes chosen
    start = lines.index("*SURFACE, NAME=MT1, TYPE=ELEMENT")
    master = lines[start + 1:lines.index("*SURFACE, NAME=ST1, TYPE=NODE")]
    assert len(master) == 8 and all(line.split(",")[1] in ("S1", "S2", "S3", "S4") for line in master)
    assert all(1 <= int(line.split(",")[0]) <= 48 for line in master)
    slave = lines[lines.index("*SURFACE, NAME=ST1, TYPE=NODE") + 1:]
    assert [int(line.rstrip(",")) for line in slave[:len(conn.nodes)]] == conn.nodes
    tie = [line for line in lines if line.startswith("*TIE")][0]
    assert "NAME=T1" in tie and "ADJUST=NO" in tie and "POSITION TOLERANCE=" in tie
    assert lines[lines.index(tie) + 1] == "ST1,MT1"
    # each part its own material
    assert "*MATERIAL, NAME=MAT1" in lines and "210000,0.3" in lines and "70000,0.33" in lines
    assert "*SOLID SECTION, ELSET=P2, MATERIAL=MAT2" in lines
    assert lines[lines.index("*STEP") + 1] == "*STATIC" and "*CONTACT PAIR" not in deck and "*CONTROLS" not in deck
    assert "P1NS1_3,3,3,0." in lines and "*NODE FILE" in lines and lines[lines.index("*NODE FILE") + 1] == "U,RF"
    cload = lines[lines.index("*CLOAD") + 1:lines.index("*NODE FILE")]
    assert len(cload) == 49 and sum(float(line.split(",")[2]) for line in cload) == approx(-1000.0)
    assert lines[-1] == "*END STEP"


def test_deck_for_a_contact_pair_iterates_with_friction_and_soft_springs():
    asm = stack(cells_top=(3, 3, 1))
    conn = fa.Connection(0, 1, fa.CONTACT, [6], [5], 100.0, friction=0.3)
    fa.prepare(asm, [conn], 0.01)
    spring = fa.stabiliser(asm.parts[1], max(asm.mesh.nodes) + 1, len(asm.mesh.tets) + 1)
    deck, _forces = deck_of(asm, [conn], stabilisers=[spring])
    lines = deck.splitlines()
    # both sides as element faces: the finer part the slave
    slave = lines[lines.index("*SURFACE, NAME=SC1, TYPE=ELEMENT") + 1:lines.index("*SURFACE INTERACTION, NAME=IC1")]
    assert len(slave) == 18 and all(int(line.split(",")[0]) >= 49 for line in slave)
    at = lines.index("*SURFACE BEHAVIOR, PRESSURE-OVERCLOSURE=LINEAR")
    assert float(lines[at + 1]) == approx(conn.stiffness, rel=1e-6)
    assert lines[at + 2] == "*FRICTION"
    mu, stick = lines[at + 3].split(",")
    assert float(mu) == 0.3 and float(stick) == approx(0.1 * conn.stiffness, rel=1e-6)
    assert lines[at + 4] == "*CONTACT PAIR, INTERACTION=IC1, TYPE=SURFACE TO SURFACE" and lines[at + 5] == "SC1,MC1"
    step = lines.index("*STEP, INC=100")
    assert lines[step + 1:step + 5] == ["*STATIC", "1.,1.", "*CONTROLS, PARAMETERS=CONTACT", "1,0.1,1,60"]
    assert lines[lines.index("*CONTACT FILE") + 1] == "CDIS,CSTR"
    assert lines[lines.index("*CONTACT PRINT, SLAVE=SC1, MASTER=MC1") + 1] == "CF"
    # the springs: copies of the part's nodes follow them, springs go from the copies to fixed ground nodes
    assert "*NODE, NSET=Ncopies" in lines and "*NODE, NSET=Nground" in lines and "Nground,1,3,0." in lines
    copy, (node, _position) = sorted(spring.copies.items())[0]
    equation = lines.index("*EQUATION")
    assert lines[equation + 1:equation + 3] == ["2", "%d,1,1.,%d,1,-1." % (copy, node)]
    assert deck.count("*ELEMENT, TYPE=SPRINGA") == 24 and deck.count("*SPRING, ELSET=") == 24
    assert "*TIE" not in deck
    # without friction no friction card
    conn.friction = 0.0
    assert "*FRICTION" not in deck_of(asm, [conn])[0]


def lines_after(deck, key):
    """The lines under the first ``key`` card, up to the next card."""
    lines = deck.splitlines()
    i = next(k for k, line in enumerate(lines) if line.startswith(key)) + 1
    out = []
    while i < len(lines) and not lines[i].startswith("*"):
        out.append(lines[i])
        i += 1
    return out


def test_deck_with_a_temperature_change_heats_every_part_and_the_springs_nodes():
    hot = dataclasses.replace(STEEL, expansion_per_k=12e-6), dataclasses.replace(ALU, expansion_per_k=23.6e-6)
    asm = fa.combine([("Lower", "Lower", box_mesh((0, 0, 0), (10, 10, 10), (2, 2, 2)), hot[0], 5.0),
                      ("Upper", "Upper", box_mesh((0, 0, 10), (10, 10, 10), (2, 2, 2)), hot[1], 5.0)])
    conn = bonded(asm)
    deck = fa.ccx_deck(asm, [conn], [], {}, temperature=(20.0, 70.0))
    assert deck.count("*EXPANSION, ZERO=20\n") == 2 and "1.2e-05" in deck.lower() and "2.36e-05" in deck.lower()
    assert lines_after(deck, "*INITIAL CONDITIONS, TYPE=TEMPERATURE") == ["Nall,20"]
    assert lines_after(deck, "*TEMPERATURE") == ["Nall,70"]
    spring = fa.stabiliser(asm.parts[1], max(asm.mesh.nodes) + 1, len(asm.mesh.tets) + 1)
    deck = fa.ccx_deck(asm, [conn], [], {}, [spring], temperature=(20.0, 70.0))
    assert lines_after(deck, "*INITIAL CONDITIONS, TYPE=TEMPERATURE") == ["Nall,20", "Ncopies,20", "Nground,20"]
    with pytest.raises(ToolError, match="thermal expansion: Upper has none"):
        fa.ccx_deck(fa.combine([("Lower", "Lower", box_mesh((0, 0, 0), (1, 1, 1), (1, 1, 1)), hot[0], 1.0),
                                ("Upper", "Upper", box_mesh((0, 0, 1), (1, 1, 1), (1, 1, 1)),
                                 dataclasses.replace(ALU, expansion_per_k=None), 1.0)]), [], [], {},
                    temperature=(20.0, 70.0))
    assert fa.thermal_scale(asm, -50) == approx(210000 * 12e-6 * 50 * 100, rel=0.35)


def test_decks_of_a_frequency_and_a_buckling_step():
    asm = stack()
    conn = bonded(asm)
    node = max(asm.mesh.nodes)
    modal = fa.ccx_deck(asm, [conn], [], {node: [0.0, 0.0, -5.0]}, modes=4)
    assert lines_after(modal, "*FREQUENCY") == ["4"] and "*TIE" in modal
    assert modal.count("*DENSITY") == 2 and "*CLOAD" not in modal and "*STATIC" not in modal
    assert modal.endswith("*NODE FILE\nU\n*END STEP\n")
    assert fa.ccx_deck(asm, [conn], [], {}, modes=4, mode_stress=True).endswith("U\n*EL FILE\nS\n*END STEP\n")
    buckle = fa.ccx_deck(asm, [conn], [], {node: [0.0, 0.0, -5.0]}, buckling=3)
    assert lines_after(buckle, "*BUCKLE") == ["3"] and lines_after(buckle, "*CLOAD") == ["%d,3,-5" % node]
    assert "*DENSITY" not in buckle
    touching = fa.Connection(0, 1, fa.CONTACT, [6], [5], 100.0)
    fa.prepare(asm, [touching], 0.01)
    with pytest.raises(ToolError, match="contacts cannot open or slide"):
        fa.ccx_deck(asm, [touching], [], {}, modes=4)


def test_supports_that_leave_a_rigid_motion_free():
    cube = {i: p for i, p in enumerate(((x, y, z) for x in (0.0, 10.0) for y in (0.0, 10.0) for z in (0.0, 5.0)), 1)}
    floor = [n for n, p in cube.items() if p[2] == 0.0]
    assert fa.free_motions(cube, {}) == 6
    assert fa.free_motions(cube, {n: {3} for n in floor}) == 3  # slides both ways and turns on the floor
    assert fa.free_motions(cube, {n: {1, 2, 3} for n in floor}) == 0
    assert fa.free_motions(cube, {1: {1, 2, 3}}) == 3  # a ball joint
    assert fa.free_motions(cube, {1: {1, 2, 3}, 2: {1, 2, 3}}) == 1  # a hinge
    three = {n: {3} for n in floor}  # the 3-2-1 rule: a floor, a wall, a stop
    for n, dof in ((1, 1), (3, 1), (1, 2)):
        three[n] = three[n] | {dof}
    assert fa.free_motions(cube, three) == 0
    asm = stack()
    conn = bonded(asm)
    lower, upper = asm.parts
    slides = {n: {3} for n in lower.mesh.face_nodes([5])}
    with pytest.raises(ToolError, match="Lower and Upper block can still move without bending: the supports leave 3 of"):
        fa.check_rigidly_held(asm, [conn], slides)
    fixed = {n: {1, 2, 3} for n in lower.mesh.face_nodes([5])}
    fa.check_rigidly_held(asm, [conn], fixed)
    with pytest.raises(ToolError, match="^Upper block can still move"):  # not joined: each must be held
        fa.check_rigidly_held(asm, [], fixed)


def test_nodes_next_to_clamps_and_joints_are_left_out_of_the_mesh_check():
    asm = stack(cells_top=(4, 4, 4))
    conn = bonded(asm)
    near = fa.near_edges(asm, {0: [5]}, fa.connection_nodes(asm, [conn]), [1.0, 1.0])
    heights = {round(asm.mesh.nodes[n][2], 3) for n in near}
    assert {0.0, 10.0} <= heights and 5.0 not in heights and 20.0 not in heights
    assert fa.near_edges(asm, {}, {}, [1.0, 1.0]) == set()


def test_combined_faces_become_the_parts_own():
    from openfillet.tools import fem_assembly_modes as modes

    asm = stack()
    assert modes.own_faces(asm, ["Face5", "Face6"]) == ("Lower", ["Face5", "Face6"])
    block = {"faces": ["Face7", "Face12"]}
    modes.named_faces(asm, block)
    assert block == {"object": "Upper", "faces": ["Face1", "Face6"]}
    assert modes.own_faces(asm, []) == ("", [])


@pytest.mark.parametrize("args, message", [
    ({"analysis": "modal", "contacts": [{}]}, "contacts does not go with a modal analysis"),
    ({"analysis": "buckling", "temperature_change": 5}, "temperature_change does not go with a buckling"),
    ({"analysis": "harmonic", "gravity": True}, "steady load does not vibrate"),
    ({"damping": 0.1}, "damping does not go with a static analysis: it belongs to a harmonic analysis"),
    ({"analysis": "buckling", "excitation_hz": 5}, "it belongs to a modal analysis"),
])
def test_options_belong_to_their_analysis(args, message):
    with pytest.raises(ToolError, match=message):
        tools.check_options(args.get("analysis") or "static", args)
    tools.check_options("static", {"gravity": True, "rotation": {"rpm": 1}, "check_convergence": True, "contacts": [{}]})


def test_a_tie_whose_nodes_are_all_fixed_is_left_out_and_free_pairs_too():
    asm = stack()
    held = {n: {1, 2, 3} for n in asm.parts[1].mesh.face_nodes([5])}
    conn = bonded(asm, held=held)
    assert conn.nodes == []
    deck, forces = deck_of(asm, [conn, fa.Connection(0, 1, fa.FREE)])
    assert "*TIE" not in deck and "TYPE=NODE" not in deck
    row = fa.connection_result(asm, conn, {"FORC": {}}, {}, forces, held)
    assert row["nodes_tied"] == 0 and "held by a fixed face" in row["note"] and "force_n" not in row


def test_contact_that_does_not_converge_is_an_error_with_advice():
    fa.check_contact_output(" increment 1 attempt 1\n convergence\n Job finished\n")
    for text in ("*ERROR: too many cutbacks\n best solution and residuals are in the frd file",
                 "*ERROR: increment size smaller than minimum"):
        with pytest.raises(ToolError, match="did not converge.*friction 0"):
            fa.check_contact_output(text)


# ----------------------------------------------------------------------
# results
# ----------------------------------------------------------------------

CONTACT_DAT = """
                        S T E P       1

                                INCREMENT     1

 statistics for slave set SC1, master set MC1 and time  0.1000000E+01

   total surface force (fx,fy,fz) and moment about the origin (mx,my,mz)

    1.000000E+00  2.000000E+00  3.000000E+00  0.000000E+00  0.000000E+00  0.000000E+00

   center of gravity and mean normal

    5.000000E+00  5.000000E+00  1.000000E+01  0.000000E+00  0.000000E+00 -1.000000E+00

   moment about the center of gravity(mx,my,mz)

    0.000000E+00  0.000000E+00  0.000000E+00

   area,  normal force (+ = tension) and shear force (size)

    9.000000E+01 -3.000000E+00  2.236068E+00

                                INCREMENT     2

 statistics for slave set SC1, master set MC1 and time  0.1000000E+01

   total surface force (fx,fy,fz) and moment about the origin (mx,my,mz)

    2.000000E+02 -1.450742E-04  1.000000E+03 -6.027025E-03 -2.500020E+03  6.307633E-02

   center of gravity and mean normal

    5.100000E+00  4.900000E+00  1.000000E+01  0.000000E+00  0.000000E+00 -1.000000E+00

   moment about the center of gravity(mx,my,mz)

   -7.174229E-03 -2.177910E+01  1.251886E+02

   area,  normal force (+ = tension) and shear force (size)

    8.490000E+01 -1.000000E+03  2.000000E+02

 statistics for slave set SC2, master set MC2 and time  0.1000000E+01

   total surface force (fx,fy,fz) and moment about the origin (mx,my,mz)

    0.000000E+00  0.000000E+00  0.000000E+00  0.000000E+00  0.000000E+00  0.000000E+00

   center of gravity and mean normal

             NaN           NaN           NaN           NaN           NaN           NaN

   moment about the center of gravity(mx,my,mz)

             NaN           NaN           NaN

   area,  normal force (+ = tension) and shear force (size)

    0.000000E+00           NaN           NaN
"""


def test_read_contact_print_takes_the_last_increment_and_open_contacts():
    out = fa.read_contact_print(CONTACT_DAT)
    assert set(out) == {("SC1", "MC1"), ("SC2", "MC2")}
    closed = out[("SC1", "MC1")]
    assert closed["force"] == approx([200.0, -1.450742e-4, 1000.0]) and closed["area"] == approx(84.9)
    assert closed["normal"] == approx(-1000.0) and closed["shear"] == approx(200.0)
    assert closed["centre"] == approx([5.1, 4.9, 10.0]) and closed["moment"] == approx([-7.174229e-3, -21.7791, 125.1886])
    opened = out[("SC2", "MC2")]
    assert opened["force"] == [0.0, 0.0, 0.0] and opened["area"] == 0.0
    assert "normal" not in opened and "centre" not in opened and "moment" not in opened
    assert fa.read_contact_print("") == {} and fa.read_contact_print("nothing here\n 1 2 3\n") == {}


def test_contact_state():
    assert fa.contact_state(100.0, 100.0, 1000.0, 10.0) == "closed"
    assert fa.contact_state(92.0, 100.0, 1000.0, 10.0) == "closed"
    assert fa.contact_state(60.0, 100.0, 1000.0, 30.0) == "partly open"
    assert fa.contact_state(0.0, 100.0, 0.0, 0.0) == "open"
    assert fa.contact_state(0.05, 100.0, 1e-3, 1e-3) == "open"
    assert fa.contact_state(50.0, 100.0, 0.0, 0.0) == "open"
    assert fa.contact_state(12.0, None, 50.0, 4.0) == "closed"  # named faces that did not touch before


def solved_stack(pull=-1000.0, friction=0.0, kind=fa.BONDED):
    """The stack with made-up solver results: the upper block loaded on top with ``pull`` along z, the
    lower one fixed at its base, the force passing through the connection."""
    asm = stack(cells_top=(3, 3, 1))
    lower, upper = asm.parts
    conn = fa.Connection(0, 1, kind, [6], [5], 100.0, friction=friction)
    base = sorted(lower.mesh.face_nodes([5]))
    held = {n: {1, 2, 3} for n in base}
    fa.prepare(asm, [conn], 0.01, held)
    top = sorted(upper.mesh.face_nodes([6]))
    forces = {n: [0.0, 0.0, pull / len(top)] for n in top}
    internal = {n: [0.0, 0.0, 0.0] for n in asm.mesh.nodes}
    for n in top:  # free nodes: the elements' forces equal the loads
        internal[n] = list(forces[n])
    for n in base:  # what the base does to the supports
        internal[n] = [0.0, 0.0, pull / len(base)]
    if kind == fa.BONDED:
        master = sorted(lower.mesh.face_nodes([6]))
        for n in conn.nodes:  # the tie pulls the upper block's nodes back ...
            internal[n] = [0.0, 0.0, -pull / len(conn.nodes)]
        for n in master:  # ... and the lower block's top along
            internal[n] = [0.0, 0.0, pull / len(master)]
        for n in base:
            internal[n] = [0.0, 0.0, -pull / len(base)]
    frd = {"FORC": internal,
           "DISP": {n: [0.0, 0.0, 1e-4 * p[2]] for n, p in asm.mesh.nodes.items()},
           "STRESS": {n: [0.0, 0.0, 10.0, 0.0, 0.0, 0.0] for n in asm.mesh.nodes}}
    return asm, conn, frd, forces, held


def test_what_a_tie_carries_and_what_the_supports_take():
    asm, conn, frd, forces, held = solved_stack(pull=-1000.0)
    assert fa.constraint_force(conn.nodes, frd["FORC"], forces) == approx([0.0, 0.0, 1000.0])
    assert fa.constraint_force(forces, frd["FORC"], forces) == approx([0.0, 0.0, 0.0])  # loaded, free nodes
    some = conn.nodes[:2]
    assert fa.constraint_force(some, frd["FORC"], forces, {some[0]: {3}})[2] == approx(1000.0 / len(conn.nodes))
    reaction, springs = fa.equilibrium(asm, [conn], [], frd, forces, held)
    assert reaction == approx([0.0, 0.0, 1000.0]) and springs == [0.0, 0.0, 0.0]
    assert fem.balanced(reaction, [0.0, 0.0, -1000.0], 0.01, scale=1000.0)
    row = fa.connection_result(asm, conn, frd, {}, forces, held)
    assert row["between"] == ["Lower", "Upper"] and row["kind"] == "bonded" and row["force_on"] == "Upper"
    assert row["faces"] == {"Lower": ["Face6"], "Upper": ["Face5"]} and row["touching_area_mm2"] == 100.0
    # the lower block holds the pressed upper one up: +z on the upper block, pressing them together
    assert row["force_n"] == approx([0.0, 0.0, 1000.0]) and row["force_size_n"] == approx(1000.0)
    assert row["normal_force_n"] == approx(1000.0) and row["shear_force_n"] == approx(0.0, abs=1e-9)
    assert row["nodes_tied"] == len(conn.nodes) and row["moment_about_mm"] == approx([5.0, 5.0, 10.0])
    assert row["moment_n_m"] == approx([0.0, 0.0, 0.0], abs=1e-9)
    pulled = solved_stack(pull=500.0)
    assert fa.connection_result(pulled[0], pulled[1], pulled[2], {}, pulled[3], pulled[4])["normal_force_n"] == approx(-500.0)


def test_a_contact_row_has_state_pressure_and_friction_used():
    asm, conn, frd, forces, held = solved_stack(kind=fa.CONTACT, friction=0.3)
    assert conn.slave == 1
    under = sorted(asm.parts[1].mesh.face_nodes([5]))
    frd["CONTACT"] = {n: [0.0, 0.0, 0.0, 0.0, 0.0, 0.0] for n in asm.mesh.nodes}
    frd["CONTACT"][under[0]][3] = 22.07
    frd["CONTACT"][min(asm.mesh.nodes)][3] = 999.0  # not on the contact's faces
    stats = fa.read_contact_print(CONTACT_DAT)  # the force on the slave (the upper block): pushed up and along x
    row = fa.connection_result(asm, conn, frd, stats, forces, held)
    assert row["kind"] == "contact" and row["friction"] == 0.3 and row["force_on"] == "Upper"
    assert row["force_n"] == approx([200.0, -1.451e-4, 1000.0], rel=1e-3)
    assert row["normal_force_n"] == approx(1000.0) and row["shear_force_n"] == approx(200.0)
    assert row["contact_area_mm2"] == approx(84.9) and row["state"] == "partly open"
    assert row["max_contact_pressure_mpa"] == approx(22.07) and row["friction_used_percent"] == approx(66.7, rel=1e-3)
    assert row["moment_n_m"] == approx([-7.174e-6, -0.02178, 0.1252], rel=1e-3) and "note" not in row
    # the force on the other part is the opposite one
    other = fa.Connection(1, 0, fa.CONTACT, [5], [6], 100.0)
    fa.prepare(asm, [other], 0.01, held)
    flipped = fa.connection_result(asm, other, frd, stats, forces, held)
    assert flipped["force_on"] == "Lower" and flipped["force_n"] == approx([-200.0, 1.451e-4, -1000.0], rel=1e-3)
    assert flipped["normal_force_n"] == approx(1000.0)
    # an open contact, and one CalculiX printed nothing for
    conn.name = "C2"
    gone = fa.connection_result(asm, conn, frd, stats, forces, held)
    assert gone["state"] == "open" and gone["force_size_n"] == 0.0 and "normal_force_n" in gone
    conn.name = "C9"
    assert "note" in fa.connection_result(asm, conn, frd, stats, forces, held)


def test_soft_springs_that_carry_load_mean_the_part_is_not_held():
    asm, conn, frd, forces, held = solved_stack(kind=fa.CONTACT)
    spring = fa.stabiliser(asm.parts[1], max(asm.mesh.nodes) + 1, len(asm.mesh.tets) + 1)
    ground = sorted(spring.ground)
    for n in ground:
        frd["FORC"][n] = [0.0, 0.0, 0.0]
    frd["FORC"][ground[2]] = [0.0, 0.0, 0.5]
    shares = fa.spring_share([spring], frd, 1000.0)
    assert shares == {1: approx(0.0005)}
    fa.check_stabilisers(asm, [conn], shares)  # negligible
    reaction, springs = fa.equilibrium(asm, [conn], [spring], frd, forces, held)
    assert springs == approx([0.0, 0.0, 0.5])
    frd["FORC"][ground[2]] = [0.0, 0.0, 300.0]
    shares = fa.spring_share([spring], frd, 1000.0)
    with pytest.raises(ToolError) as err:
        fa.check_stabilisers(asm, [conn], shares)
    text = str(err.value)
    assert "Upper block is not held" in text and "contact with Lower" in text and "30 %" in text
    with pytest.raises(ToolError, match="supports leave it free"):
        fa.check_stabilisers(asm, [], {1: 5.0})
    assert fa.spring_share([spring], frd, 0.0) == {1: 0.0}
    # a second run with softer springs is worth it for a part that bends, not for one that has moved away
    assert fa.largest_displacement(asm.parts[1], frd) == approx(2e-3)
    assert not fa.softer_springs_may_help(asm, {}, frd) and not fa.softer_springs_may_help(asm, {1: 0.001}, frd)
    assert fa.softer_springs_may_help(asm, {1: 0.01}, frd) and not fa.softer_springs_may_help(asm, {1: 0.6}, frd)
    for n in asm.parts[1].mesh.nodes:
        frd["DISP"][n] = [30.0, 0.0, 0.0]
    assert not fa.softer_springs_may_help(asm, {1: 0.01}, frd)


def test_part_results_overall_peaks_and_the_summary_sentence():
    asm, conn, frd, forces, held = solved_stack()
    lower, upper = asm.parts
    hot = sorted(upper.mesh.face_nodes([5]))[0]
    frd["STRESS"][hot] = [0.0, 0.0, 40.0, 0.0, 0.0, 0.0]
    sols = [fa.part_solution(p, frd) for p in asm.parts]
    assert set(sols[1].von_mises) == set(upper.mesh.nodes) and sols[1].reaction is None
    near = fa.connection_nodes(asm, [conn])
    assert set(near[1]) == set(upper.mesh.face_nodes([5])) and near[1][hot] == ("Lower", "bonded")
    assert set(near[0]) == set(lower.mesh.face_nodes([6]))
    results = [fa.summarize_part(p, s, [5] if p.index == 0 else [], near[p.index]) for p, s in zip(asm.parts, sols)]
    top_part = results[1]
    assert top_part["stress"]["max_von_mises_mpa"] == approx(40.0) and top_part["stress"]["at_connection"] == "Lower"
    assert top_part["stress"]["away_from_connections"]["max_von_mises_mpa"] == approx(10.0)
    assert top_part["safety"]["safety_factor"] == approx(6.0)
    assert any("where it meets Lower" in w for w in top_part["warnings"])
    assert results[0]["stress"]["max_von_mises_mpa"] == approx(10.0) and "at_connection" not in results[0]["stress"]
    top = fa.overall(asm.parts, results)
    assert top["stress"]["object"] == "Upper" and top["stress"]["max_von_mises_mpa"] == approx(40.0)
    assert top["displacement"]["object"] == "Upper" and top["displacement"]["max_displacement_mm"] == approx(2e-3)
    assert top["safety"]["object"] == "Upper" and top["safety"]["safety_factor"] == approx(6.0)
    rows = [fa.connection_result(asm, conn, frd, {}, forces, held)]
    text = fa.summary_line(asm.parts, results, top, rows)
    assert text.startswith("2 parts (1 bonded connection): highest von Mises stress 40 MPa in Upper block")
    assert "where it meets Lower; 10 MPa away from the joint" in text and "lowest safety factor 6 in Upper block" in text
    with pytest.raises(ToolError, match="no displacement or stress results for Lower"):
        fa.part_solution(lower, {"DISP": {}, "STRESS": {}})


def test_a_part_that_carries_nothing_gets_no_safety_factor():
    asm, conn, frd, forces, held = solved_stack(kind=fa.CONTACT)
    for n in asm.parts[0].mesh.nodes:
        frd["STRESS"][n] = [0.0] * 6
    results = [fa.summarize_part(p, fa.part_solution(p, frd), [], {}) for p in asm.parts]
    fa.mark_unloaded(results)
    assert results[0]["stress"] == {"max_von_mises_mpa": 0.0, "note": "the part carries no load"}
    assert results[0]["safety"]["safety_factor"] is None and results[1]["safety"]["safety_factor"] == approx(24.0)
    top = fa.overall(asm.parts, results)
    assert top["safety"]["object"] == "Upper" and top["safety"]["not_rated"] == ["Lower"]
    row = {"between": ["Lower", "Upper"], "kind": "contact", "state": "open", "force_size_n": 0.0}
    assert "The contact between Lower and Upper block is open: it carries nothing." in fa.summary_line(
        asm.parts, results, top, [row])
    row.update(state="closed", force_size_n=1000.0, max_contact_pressure_mpa=10.1)
    assert "is closed and carries 1000 N (peak pressure 10.1 MPa)" in fa.summary_line(asm.parts, results, top, [row])


# ----------------------------------------------------------------------
# the tool's inputs (no FreeCAD: stand-ins for objects and shapes)
# ----------------------------------------------------------------------

class FakeShape:
    def __init__(self, faces=6):
        self.Faces = [object()] * faces


def items():
    return [tools.Item("Box", "Base plate", None, FakeShape(), ["Box001"]),
            tools.Item("Link", "Bracket", None, FakeShape(), ["Bracket_part", "Bracket"]),
            tools.Item("Link001", "Pin", None, FakeShape(3), ["Pin_part"])]


def test_parts_are_found_by_name_label_or_the_linked_object():
    parts = items()
    assert tools.find_part(parts, "Box", "x") == 0 and tools.find_part(parts, "base plate", "x") == 0
    assert tools.find_part(parts, "Bracket", "x") == 1 and tools.find_part(parts, "Pin_part", "x") == 2
    with pytest.raises(ToolError, match=r"loads\[2\]: 'Cover' is not one of the analysed objects \(Box \(Base plate\)"):
        tools.find_part(parts, "Cover", "loads[2]")
    with pytest.raises(ToolError, match="name the object"):
        tools.find_part(parts, "", "fixed_faces[1]")
    twice = parts + [tools.Item("Link002", "Pin", None, FakeShape(3), ["Pin_part"])]
    with pytest.raises(ToolError, match="stands for several of the analysed parts"):
        tools.find_part(twice, "Pin", "x")
    assert tools.find_part(twice, "Link002", "x") == 3


def test_supports_and_loads_are_sorted_by_part_and_checked_against_its_faces():
    parts = items()
    args = {"fixed_faces": [{"object": "Box", "faces": ["Face5"]}],
            "supports": [{"object": "Pin", "faces": ["Face1"], "fix": ["z"]}],
            "loads": [{"object": "Bracket", "faces": ["Face6"], "force": 100, "direction": [0, 0, -1]},
                      {"object": "Pin", "faces": ["Face2"], "pressure": 2.0},
                      {"object": "Bracket", "faces": ["Face1"], "torque": 5, "axis": [1, 0, 0]}]}
    supports = tools.parse_supports(parts, args)
    assert sorted(supports) == [0, 2] and supports[0][0].kind == "fixed" and supports[0][0].faces == [5]
    assert supports[2][0].values == {3: 0.0}
    loads = tools.parse_loads(parts, args, supports)
    assert sorted(loads) == [1, 2] and len(loads[1]) == 2 and loads[2][0].pressure == 2.0
    with pytest.raises(ToolError, match="Pin: fixed_faces: Face4 does not exist"):
        tools.parse_supports(parts, {"fixed_faces": [{"object": "Pin", "faces": ["Face4"]}]})
    with pytest.raises(ToolError, match="no supports"):
        tools.parse_supports(parts, {})
    with pytest.raises(ToolError, match=r"Bracket: loads\[1\]: Face9 does not exist"):
        tools.parse_loads(parts, {"loads": [{"object": "Bracket", "faces": ["Face9"], "force": 1}]}, supports)
    with pytest.raises(ToolError, match=r"Base plate: loads\[2\]: Face5 is also a support"):
        tools.parse_loads(parts, {"loads": [args["loads"][0], {"object": "Box", "faces": ["Face5"], "force": 1}]},
                          supports)


def test_touching_pairs_are_bonded_unless_listed_as_contact_or_free():
    parts = items()
    touching = {(0, 1): [(6, 5, 80.0), (6, 2, 20.0)], (1, 2): [(3, 1, 31.4)]}
    out = tools.parse_connections(parts, {}, touching)
    assert [(c.a, c.b, c.kind, c.faces_a, c.faces_b, c.area) for c in out] == [
        (0, 1, "bonded", [6], [2, 5], 100.0), (1, 2, "bonded", [3], [1], 31.4)]
    args = {"contacts": [{"between": ["Pin", "Bracket"], "friction": 0.2}], "free": [{"between": ["Box", "Bracket"]}]}
    out = tools.parse_connections(parts, args, touching)
    assert [(c.a, c.b, c.kind) for c in out] == [(0, 1, "free"), (2, 1, "contact")]
    assert out[1].faces_a == [1] and out[1].faces_b == [3] and out[1].friction == 0.2 and out[1].area == 31.4
    # named faces: also between parts that do not touch yet
    named = tools.parse_connections(parts, {"contacts": [{"between": ["Box", "Pin"], "faces_a": ["Face6"],
                                                         "faces_b": ["Face1", "Face2"]}]}, touching)
    assert [(c.a, c.b, c.kind, c.faces_a, c.faces_b, c.area) for c in named if c.kind == "contact"] == [
        (0, 2, "contact", [6], [1, 2], None)]
    with pytest.raises(ToolError, match=r"contacts\[1\]: Base plate and Pin do not touch"):
        tools.parse_connections(parts, {"contacts": [{"between": ["Box", "Pin"]}]}, touching)
    with pytest.raises(ToolError, match="faces_a and faces_b together"):
        tools.parse_connections(parts, {"contacts": [{"between": ["Box", "Pin"], "faces_a": ["Face6"]}]}, touching)
    with pytest.raises(ToolError, match="two different parts"):
        tools.parse_connections(parts, {"free": [{"between": ["Box", "Base plate"]}]}, touching)
    with pytest.raises(ToolError, match="listed twice"):
        tools.parse_connections(parts, {"contacts": args["contacts"], "free": [{"between": ["Bracket", "Pin"]}]},
                                touching)
    with pytest.raises(ToolError, match=r"contacts\[1\]: faces_b: Face7 does not exist"):
        tools.parse_connections(parts, {"contacts": [{"between": ["Box", "Pin"], "faces_a": ["Face6"],
                                                      "faces_b": ["Face7"]}]}, touching)


def test_registry_entry_and_tool_group():
    reg = build_registry()
    tool = reg.get("analyze_assembly_stress")
    assert tool is not None and not tool.mutates
    props = tool.parameters["properties"]
    assert tool.parameters["required"] == ["objects"]
    for name in ("objects", "fixed_faces", "supports", "loads", "gravity", "contacts", "free", "materials",
                 "tolerance", "mesh", "plot", "view", "analysis", "temperature_change", "rotation", "check_convergence",
                 "modes", "excitation_hz", "base_acceleration", "frequency_range_hz", "damping"):
        assert name in props, name
    assert props["fixed_faces"]["items"]["required"] == ["object", "faces"]
    assert props["contacts"]["items"]["properties"]["between"]["minItems"] == 2
    assert toolsets.GROUPS["assembly_stress"][1] == ("analyze_assembly_stress",)
    assert "assembly_stress" in toolsets.ON_REQUEST
    for word in ("bonded", "contact", "friction", "analyze_stress", "stress_results", "modal", "harmonic"):
        assert word in tool.description
