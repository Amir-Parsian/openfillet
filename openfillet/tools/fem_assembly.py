"""Stress analysis of several solids joined by bonded connections or contact, without FreeCAD.

The ``analyze_assembly_stress`` tool (:mod:`openfillet.tools.fem_assembly_tools`) meshes every part on
its own with the Gmsh path of ``analyze_stress`` (so each part keeps FreeCAD's face numbers) and finds
which faces of which parts touch. Everything between that and the result happens here, in plain
Python:

1. **One model** (:func:`combine`): the parts' meshes get node and element numbers that follow each
   other, so they fit in one CalculiX deck, and one combined boundary mesh for the plot.
2. **Connections** (:func:`prepare`): a *bonded* pair becomes a CalculiX ``*TIE``. The nodes of the
   finer part that lie on the other part's touching faces (:func:`touching_nodes`) are the slave
   nodes; the other part's triangles there are the master surface, given as element faces
   (:func:`element_faces`: CalculiX wants each triangle's tetrahedron and its face number S1 to S4).
   A *contact* pair becomes a surface-to-surface penalty contact (``*CONTACT PAIR``) with a linear
   pressure-overclosure stiffness tied to the softer material and the element size, and optionally
   Coulomb friction; the step is then nonlinear and CalculiX iterates.
3. **Parts that nothing holds rigidly** get soft springs to ground (:func:`stabiliser`): CalculiX has
   no automatic stabilisation, and a part held only by contact (or only by sliding supports) would
   make the system singular. The springs are about a hundred-thousandth as stiff as the part
   (:func:`stabiliser_stiffness`); what they carry is reported, and the analysis is refused when it
   is not negligible (the part lifts off or slides away).
4. **The deck** (:func:`ccx_deck`), and from the results (:func:`read_contact_print`,
   :func:`constraint_force`, :func:`part_solution`, :func:`summarize_part`) each part's stress and
   displacement, the force every connection carries, the state of every contact and the support
   reaction against the applied loads.

Forces come from CalculiX's nodal forces (``RF`` in the ``.frd`` file: the elements' internal forces).
At a node that is free they equal the applied load; the difference at held, tied and tie-master nodes
is what supports and connections put on the part. Contact forces come from ``*CONTACT PRINT``.

Units: mm, N, MPa.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from . import fem
from .fem import Vec
from .registry import ToolError

BONDED, CONTACT, FREE = "bonded", "contact", "free"

# CalculiX numbers a tetrahedron's faces S1 to S4 by their corner nodes: 1-2-3, 1-4-2, 2-4-3, 3-4-1
CCX_TET_FACES = ((0, 1, 2), (0, 3, 1), (1, 3, 2), (2, 3, 0))

INTERFACE_SHARE = 0.1  # a node this share of an element edge off the other part's triangles is still on them
CONTACT_STIFFNESS = 10.0  # contact stiffness: this many times the softer Young's modulus per element edge
CURVED_CONTACT_STIFFNESS = 1.0  # ... between curved faces, whose two meshes do not fit each other exactly
STICK_SHARE = 0.1  # friction: the stick stiffness as a share of the contact stiffness
STABILISER_SHARE = 1.0e-5  # soft springs: their stiffness as a share of the part's (see stabiliser)
STABILISER_SOFTER = 0.01  # ... and of that in a second run, when the springs carry more than STABILISER_GOAL
STABILISER_GOAL = 0.002  # the springs should carry less than this share of the loads
STABILISER_LIMIT = 0.02  # ... and may carry this share; more means the part is not held
STABILISER_HOPELESS = 0.5  # springs that carry this share are not worth a second run: the part is not held
DRIFT_SHARE = 0.5  # ... nor is a part that moved by this share of its size: that is no bending, and no gap closing
CONTACT_INCREMENTS = 100  # at most this many load increments in a contact step
CONTACT_COUNT_CHANGE = 1.0  # the share of contact points that may change in the round that is accepted
CONTACT_ITERATIONS = 60  # rounds per load increment before CalculiX cuts the increment
CLOSED_SHARE = 0.9  # a contact with this share of its touching area under pressure counts as closed
OPEN_SHARE = 0.001  # ... and with less than this share (and no force) as open
EQUILIBRIUM_TOLERANCE = 0.01
CONNECTION_PEAK = 1.1  # a peak at a connection this many times the peak away from it is worth a warning


# ----------------------------------------------------------------------
# one model from several meshes
# ----------------------------------------------------------------------

@dataclass
class PartMesh:
    """One solid of the analysis. ``mesh`` has the assembly's node numbers (no two parts share one) and
    the part's own face numbers (FreeCAD's FaceN); its tetrahedra are elements ``first_element``,
    ``first_element`` + 1, ... of the deck, and its Face1 is face ``face_offset`` + 1 of the combined
    boundary mesh."""

    index: int
    name: str
    label: str
    mesh: fem.Mesh
    material: fem.ElasticMaterial
    size: float = 0.0  # the element size asked of the mesher
    first_element: int = 1
    face_offset: int = 0
    edge: float = 0.0  # mean edge length of the boundary triangles: the mesh's real fineness
    diagonal: float = 0.0
    min_dimension: float = 0.0


@dataclass
class Assembly:
    parts: List[PartMesh]
    mesh: fem.Mesh  # every part: tetrahedra in deck order, boundary triangles with their combined face numbers

    def part_of_face(self, face: int) -> Tuple[PartMesh, int]:
        """(the part, its own face number) of a face number of the combined mesh."""
        for part in reversed(self.parts):
            if face > part.face_offset:
                return part, face - part.face_offset
        raise KeyError(face)


def renumbered(mesh: fem.Mesh, offset: int) -> fem.Mesh:
    """A copy of ``mesh`` with ``offset`` added to every node number (nodes no element uses are dropped)."""
    out = fem.Mesh(volumes=mesh.volumes)
    out.nodes = {n + offset: mesh.nodes[n] for n in mesh.used_nodes()}
    out.tets = [tuple(n + offset for n in t) for t in mesh.tets]
    out.tris = [tuple(n + offset for n in t) for t in mesh.tris]
    out.tri_face = list(mesh.tri_face)
    return out


def mean_edge(mesh: fem.Mesh, faces: Optional[Iterable[int]] = None) -> float:
    """Mean corner-to-corner edge length of the boundary triangles (of ``faces``, default all)."""
    wanted = None if faces is None else set(faces)
    total, count = 0.0, 0
    p = mesh.nodes
    for t, f in zip(mesh.tris, mesh.tri_face):
        if wanted is not None and f not in wanted:
            continue
        for a, b in ((t[0], t[1]), (t[1], t[2]), (t[2], t[0])):
            total += math.sqrt(fem._dist2(p[a], p[b]))
            count += 1
    return total / count if count else 0.0


def bounding_box(mesh: fem.Mesh) -> Tuple[Vec, Vec]:
    xs = [p[0] for p in mesh.nodes.values()]
    ys = [p[1] for p in mesh.nodes.values()]
    zs = [p[2] for p in mesh.nodes.values()]
    return (min(xs), min(ys), min(zs)), (max(xs), max(ys), max(zs))


def combine(items: Sequence[Tuple[str, str, fem.Mesh, fem.ElasticMaterial, float]]) -> Assembly:
    """One model from the parts' meshes: ``items`` holds (name, label, mesh, material, element size) with
    each mesh numbered on its own (as the mesher wrote it)."""
    parts: List[PartMesh] = []
    whole = fem.Mesh(volumes=len(items))
    node_offset, element, face_offset = 0, 1, 0
    for index, (name, label, mesh, material, size) in enumerate(items):
        if not mesh.tets:
            raise ToolError("%s has no volume elements" % label)
        own = renumbered(mesh, node_offset)
        low, high = bounding_box(own)
        spans = [high[k] - low[k] for k in range(3)]
        parts.append(PartMesh(index, name, label, own, material, size, element, face_offset, mean_edge(own),
                              math.sqrt(sum(s * s for s in spans)), min(spans)))
        whole.nodes.update(own.nodes)
        whole.tets.extend(own.tets)
        whole.tris.extend(own.tris)
        whole.tri_face.extend(f + face_offset for f in own.tri_face)
        node_offset = max(own.nodes)
        element += len(own.tets)
        face_offset += max(own.tri_face) if own.tri_face else 0
    return Assembly(parts, whole)


def element_faces(part: PartMesh) -> List[Tuple[int, int]]:
    """For each boundary triangle of the part, in order: (the deck's element number of its tetrahedron,
    the CalculiX number 1 to 4 of the tetrahedron's face it is)."""
    owner: Dict[Tuple[int, ...], Tuple[int, int]] = {}
    for ti, t in enumerate(part.mesh.tets):
        for fi, (a, b, c) in enumerate(CCX_TET_FACES):
            owner[tuple(sorted((t[a], t[b], t[c])))] = (part.first_element + ti, fi + 1)
    out: List[Tuple[int, int]] = []
    for tri in part.mesh.tris:
        hit = owner.get(tuple(sorted(tri[:3])))
        if hit is None:
            raise ToolError("the mesh of %s has a boundary triangle that belongs to no element; this is not "
                            "expected: try another mesh fineness" % part.label)
        out.append(hit)
    return out


# ----------------------------------------------------------------------
# which nodes lie on the other part
# ----------------------------------------------------------------------

def point_triangle_distance2(p: Sequence[float], a: Sequence[float], b: Sequence[float],
                             c: Sequence[float]) -> float:
    """Squared distance from point ``p`` to the triangle a-b-c (Ericson, Real-Time Collision Detection)."""
    ab, ac, ap = fem._sub(b, a), fem._sub(c, a), fem._sub(p, a)
    d1, d2 = fem._dot(ab, ap), fem._dot(ac, ap)
    if d1 <= 0 and d2 <= 0:
        return fem._dot(ap, ap)
    bp = fem._sub(p, b)
    d3, d4 = fem._dot(ab, bp), fem._dot(ac, bp)
    if d3 >= 0 and d4 <= d3:
        return fem._dot(bp, bp)
    vc = d1 * d4 - d3 * d2
    if vc <= 0 and d1 >= 0 and d3 <= 0:
        v = d1 / (d1 - d3) if d1 != d3 else 0.0
        return fem._dist2(p, (a[0] + v * ab[0], a[1] + v * ab[1], a[2] + v * ab[2]))
    cp = fem._sub(p, c)
    d5, d6 = fem._dot(ab, cp), fem._dot(ac, cp)
    if d6 >= 0 and d5 <= d6:
        return fem._dot(cp, cp)
    vb = d5 * d2 - d1 * d6
    if vb <= 0 and d2 >= 0 and d6 <= 0:
        w = d2 / (d2 - d6) if d2 != d6 else 0.0
        return fem._dist2(p, (a[0] + w * ac[0], a[1] + w * ac[1], a[2] + w * ac[2]))
    va = d3 * d6 - d5 * d4
    if va <= 0 and (d4 - d3) >= 0 and (d5 - d6) >= 0:
        den = (d4 - d3) + (d5 - d6)
        w = (d4 - d3) / den if den else 0.0
        return fem._dist2(p, (b[0] + w * (c[0] - b[0]), b[1] + w * (c[1] - b[1]), b[2] + w * (c[2] - b[2])))
    den = va + vb + vc
    if den == 0:  # a degenerate triangle
        return min(fem._dist2(p, a), fem._dist2(p, b), fem._dist2(p, c))
    v, w = vb / den, vc / den
    return fem._dist2(p, (a[0] + ab[0] * v + ac[0] * w, a[1] + ab[1] * v + ac[1] * w, a[2] + ab[2] * v + ac[2] * w))


def flat_triangles(mesh: fem.Mesh, faces: Iterable[int]) -> List[Tuple[Vec, Vec, Vec]]:
    """The boundary triangles on ``faces`` as flat ones: four through the mid-side nodes of each."""
    wanted = set(faces)
    p = mesh.nodes
    out: List[Tuple[Vec, Vec, Vec]] = []
    for t, f in zip(mesh.tris, mesh.tri_face):
        if f in wanted:
            a, b, c, ab, bc, ca = (p[n] for n in t[:6])
            out += [(a, ab, ca), (ab, b, bc), (ca, bc, c), (ab, bc, ca)]
    return out


class TriangleGrid:
    """Triangles hashed into cubes by their bounding boxes, for "is this point on them" queries."""

    def __init__(self, triangles: Sequence[Tuple[Vec, Vec, Vec]], cell: float) -> None:
        self.cell = max(cell, 1e-9)
        self.triangles = list(triangles)
        self.cells: Dict[Tuple[int, int, int], List[int]] = {}
        for i, tri in enumerate(self.triangles):
            lo = [self._index(min(q[k] for q in tri)) for k in range(3)]
            hi = [self._index(max(q[k] for q in tri)) for k in range(3)]
            for x in range(lo[0], hi[0] + 1):
                for y in range(lo[1], hi[1] + 1):
                    for z in range(lo[2], hi[2] + 1):
                        self.cells.setdefault((x, y, z), []).append(i)

    def _index(self, value: float) -> int:
        return int(math.floor(value / self.cell))

    def within(self, p: Sequence[float], tolerance: float) -> bool:
        """True when ``p`` is at most ``tolerance`` from one of the triangles."""
        lo = [self._index(p[k] - tolerance) for k in range(3)]
        hi = [self._index(p[k] + tolerance) for k in range(3)]
        limit = tolerance * tolerance
        seen: Set[int] = set()
        for x in range(lo[0], hi[0] + 1):
            for y in range(lo[1], hi[1] + 1):
                for z in range(lo[2], hi[2] + 1):
                    for i in self.cells.get((x, y, z), ()):
                        if i in seen:
                            continue
                        seen.add(i)
                        a, b, c = self.triangles[i]
                        if point_triangle_distance2(p, a, b, c) <= limit:
                            return True
        return False


def touching_nodes(mesh: fem.Mesh, faces: Iterable[int], other: fem.Mesh, other_faces: Iterable[int],
                   tolerance: float) -> List[int]:
    """The nodes of ``mesh`` on ``faces`` that lie on ``other``'s boundary triangles on ``other_faces``
    (within ``tolerance``), sorted."""
    triangles = flat_triangles(other, other_faces)
    if not triangles:
        return []
    grid = TriangleGrid(triangles, max(mean_edge(other, other_faces), 2.0 * tolerance))
    return [n for n in mesh.face_nodes(faces) if grid.within(mesh.nodes[n], tolerance)]


def flat_normal(mesh: fem.Mesh, faces: Iterable[int], nodes: Optional[Set[int]] = None) -> Optional[Vec]:
    """The outward unit normal of the boundary triangles on ``faces`` (those with all corners in ``nodes``,
    when given) if they lie in one plane; None for a curved or folded surface."""
    wanted = set(faces)
    total = [0.0, 0.0, 0.0]
    normals: List[Vec] = []
    for t, f in zip(mesh.tris, mesh.tri_face):
        if f not in wanted or (nodes is not None and not all(n in nodes for n in t[:3])):
            continue
        area, n = fem.tri_area_normal(mesh, t)
        if area > 0:
            normals.append(n)
            for k in range(3):
                total[k] += area * n[k]
    length = fem.norm(total)
    if not normals or length <= 0:
        return None
    mean = (total[0] / length, total[1] / length, total[2] / length)
    if any(fem._dot(n, mean) < 1.0 - 1e-3 for n in normals):
        return None
    return mean


# ----------------------------------------------------------------------
# connections
# ----------------------------------------------------------------------

@dataclass
class Connection:
    """Two parts joined at faces. ``a`` and ``b`` are part indices, ``faces_a`` and ``faces_b`` their
    own face numbers, ``area`` the area over which the faces touch (mm^2, from the CAD model; None for a
    contact between faces that were named and do not touch yet). :func:`prepare` fills in the rest."""

    a: int
    b: int
    kind: str = BONDED
    faces_a: List[int] = field(default_factory=list)
    faces_b: List[int] = field(default_factory=list)
    area: Optional[float] = None
    friction: float = 0.0
    name: str = ""
    slave: int = -1  # part index: the finer mesh, whose nodes (bonded) or faces (contact) follow the other's
    master: int = -1
    nodes: List[int] = field(default_factory=list)  # bonded: the slave nodes tied to the master
    tolerance: float = 0.0  # how far a node may be off the other part's triangles
    stiffness: float = 0.0  # contact: pressure per overclosure, MPa/mm
    flat: bool = True  # contact: the faces are flat
    reach: float = 0.0  # bonded: how far apart the faces are drawn (a thread: shank and tap drill differ)
    role: str = ""  # "head", "thread" or "shank" of a tightened bolt (fem_bolts), "press" fit (fem_fits)

    def faces_of(self, part: int) -> List[int]:
        return self.faces_a if part == self.a else self.faces_b


def finer(parts: Sequence[PartMesh], a: int, b: int) -> int:
    """Which of two parts is the slave of a connection: the one with the finer mesh (the later one when
    they are equal). One order for all pairs, so that chains of ties never run in a circle."""
    return max((a, b), key=lambda i: (-parts[i].edge, i))


def prepare(asm: Assembly, connections: Sequence[Connection], tolerance: float,
            held: Optional[Dict[int, Set[int]]] = None) -> None:
    """Choose each connection's slave and master side and, for a bonded one, find the slave nodes.

    ``held`` maps nodes to the directions a support holds: a node held in all three is left out of a tie
    (it cannot follow the other part), and a node is tied by one connection only. A bonded connection
    whose faces share no node position in the mesh is an error."""
    held = held or {}
    tied: Set[int] = set()
    bonded, contacts = 0, 0
    for conn in connections:
        if conn.kind == FREE:
            continue
        conn.slave = finer(asm.parts, conn.a, conn.b)
        conn.master = conn.b if conn.slave == conn.a else conn.a
        slave, master = asm.parts[conn.slave], asm.parts[conn.master]
        master_edge = mean_edge(master.mesh, conn.faces_of(conn.master)) or master.edge
        conn.tolerance = tolerance + INTERFACE_SHARE * master_edge + conn.reach
        if conn.kind == CONTACT:
            contacts += 1
            conn.name = "C%d" % contacts
            soft = min(slave.material.youngs_modulus_mpa, master.material.youngs_modulus_mpa)
            edge = min(mean_edge(slave.mesh, conn.faces_of(conn.slave)) or slave.edge, master_edge)
            # two meshes of one curved surface differ by a little (each is made of flat-ish pieces): a stiff
            # contact turns that into pressure spikes, a softer one evens them out
            conn.flat = flat_normal(slave.mesh, conn.faces_of(conn.slave)) is not None
            conn.stiffness = (CONTACT_STIFFNESS if conn.flat else CURVED_CONTACT_STIFFNESS) * soft / max(edge, 1e-9)
            continue
        bonded += 1
        conn.name = "T%d" % bonded
        found = touching_nodes(slave.mesh, conn.faces_of(conn.slave), master.mesh, conn.faces_of(conn.master),
                               conn.tolerance)
        conn.nodes = [n for n in found if n not in tied and len(held.get(n, ())) < 3]
        if not found:
            raise ToolError("the meshes of %s and %s do not meet at their touching faces (%s and %s). This is not "
                            "expected: try another mesh fineness, or a larger tolerance"
                            % (asm.parts[conn.a].label, asm.parts[conn.b].label,
                               face_names(conn.faces_a), face_names(conn.faces_b)))
        tied.update(conn.nodes)


def face_names(faces: Iterable[int]) -> str:
    return ", ".join("Face%d" % f for f in faces)


def groups(count: int, links: Iterable[Tuple[int, int]]) -> List[List[int]]:
    """The parts 0 to ``count`` - 1 in groups joined by ``links`` (pairs of parts), each sorted."""
    parent = list(range(count))

    def root(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for a, b in links:
        ra, rb = root(a), root(b)
        if ra != rb:
            parent[max(ra, rb)] = min(ra, rb)
    out: Dict[int, List[int]] = {}
    for i in range(count):
        out.setdefault(root(i), []).append(i)
    return [out[k] for k in sorted(out)]


def loose_groups(count: int, connections: Sequence[Connection], supported: Set[int]) -> List[List[int]]:
    """The groups of parts joined to each other (bonded or in contact) that have no support in them."""
    joined = [(c.a, c.b) for c in connections if c.kind != FREE]
    return [g for g in groups(count, joined) if not any(i in supported for i in g)]


def check_held(labels: Sequence[str], connections: Sequence[Connection], supported: Set[int],
               fixed: Set[int]) -> List[int]:
    """Refuse parts that nothing holds, and return the parts that need stabilising springs.

    ``supported`` are the parts with a support of any kind, ``fixed`` those with a fixed face. A group of
    parts joined by connections (bonded or contact) with no support in it is free to move: an error that
    names its parts. The parts of a group bonded together that has no fixed face in it are held by
    contact or by sliding supports only, which may leave them free in some direction: they get soft
    springs."""
    count = len(labels)
    loose = loose_groups(count, connections, supported)
    if loose:
        alone = [labels[g[0]] for g in loose if len(g) == 1]
        together = [" and ".join(labels[i] for i in g) for g in loose if len(g) > 1]
        text = []
        if alone:
            text.append("%s %s no support and %s no other part" % (
                ", ".join(alone), "has" if len(alone) == 1 else "have", "touches" if len(alone) == 1 else "touch"))
        for names in together:
            text.append("%s are joined to each other but to no part with a support" % names)
        raise ToolError("%s, so nothing holds %s (a free part makes the analysis impossible). Give a support "
                        "(fixed_faces or supports) on it, move it so that its faces touch a held part (within "
                        "the tolerance), or leave it out of objects"
                        % ("; ".join(text), "it" if len(alone) == 1 and not together else "them"))
    out: List[int] = []
    for group in groups(count, [(c.a, c.b) for c in connections if c.kind == BONDED]):
        if not any(i in fixed for i in group):
            out += group
    return sorted(out)


def free_motions(points: Dict[int, Vec], held: Dict[int, Set[int]]) -> int:
    """How many of the six rigid motions (three shifts, three turns) of a body the held nodes leave free:
    six minus the rank of the constraints, each a node (``points``) held in a direction (``held``: 1 to 3)."""
    nodes = [n for n in held if n in points and held[n]]
    if not nodes:
        return 6
    centre = [sum(points[n][k] for n in nodes) / len(nodes) for k in range(3)]
    reach = max(math.sqrt(fem._dist2(points[n], centre)) for n in nodes) or 1.0
    gram = [[0.0] * 6 for _ in range(6)]
    for n in nodes:
        r = [(points[n][k] - centre[k]) / reach for k in range(3)]
        for dof in held[n]:
            axis = [1.0 if k == dof - 1 else 0.0 for k in range(3)]
            row = axis + list(fem._cross(r, axis))  # how each rigid motion moves this node that way
            for i in range(6):
                for j in range(6):
                    gram[i][j] += row[i] * row[j] / len(nodes)
    rank = 0
    for _step in range(6):  # elimination with the largest pivot left on the diagonal
        k = max(range(6), key=lambda i: gram[i][i])
        pivot = gram[k][k]
        if pivot < 1.0e-6:
            break
        rank += 1
        row = list(gram[k])
        for i in range(6):
            factor = row[i] / pivot
            for j in range(6):
                gram[i][j] -= factor * row[j]
    return 6 - rank


def check_rigidly_held(asm: Assembly, connections: Sequence[Connection], held: Dict[int, Set[int]]) -> None:
    """Refuse parts that their supports leave free to move as a rigid body. A static analysis can bridge such
    a freedom with soft springs; a frequency or buckling step gives meaningless numbers."""
    for group in groups(len(asm.parts), [(c.a, c.b) for c in connections if c.kind == BONDED]):
        points = {n: p for i in group for n, p in asm.parts[i].mesh.nodes.items() if n in held}
        free = free_motions(points, held)
        if free:
            raise ToolError("%s can still move without bending: the supports leave %d of the 6 rigid motions (3 shifts, "
                            "3 turns) free. Hold a face completely (fixed_faces), or add supports in the free directions"
                            % (" and ".join(asm.parts[i].label for i in group), free))


# ----------------------------------------------------------------------
# soft springs for parts that nothing holds rigidly
# ----------------------------------------------------------------------

@dataclass
class Stabiliser:
    """Soft springs to ground on a part: at up to eight of its nodes (those nearest the corners of its
    bounding box), in x, y and z. Each spring sits on a copy of the node that follows it (an equation
    per direction), so no spring element shares a node with the solid; CalculiX would otherwise average
    the spring's zero stress into that node's stress."""

    part: int
    stiffness: float  # N/mm in total, in each direction
    nodes: List[int] = field(default_factory=list)  # the part's nodes that carry springs
    copies: Dict[int, Tuple[int, Vec]] = field(default_factory=dict)  # copy node -> (the part's node, position)
    ground: Dict[int, Vec] = field(default_factory=dict)  # ground node -> position
    elements: List[Tuple[int, int, int, float]] = field(default_factory=list)  # (element, copy, ground, N/mm)


def stabiliser_stiffness(part: PartMesh, share: float = STABILISER_SHARE) -> float:
    """The springs' total stiffness in each direction (N/mm): ``share`` of E t^2 / d, with t the part's
    smallest dimension and d its diagonal. That follows the stiffness of the part in bending (a slender
    part is soft, and springs that are not much softer would carry some of its load), and is far below
    it: about a hundred-thousandth for a compact part."""
    thin = part.min_dimension if part.min_dimension > 0 else part.diagonal
    return share * part.material.youngs_modulus_mpa * thin * thin / max(part.diagonal, 1e-6)


def stabiliser(part: PartMesh, first_node: int, first_element: int,
               stiffness: Optional[float] = None) -> Stabiliser:
    """Soft springs for ``part``, numbered from ``first_node`` and ``first_element``. The default
    stiffness is :func:`stabiliser_stiffness`."""
    from .fem_more import GROUND_OFFSET

    if stiffness is None:
        stiffness = stabiliser_stiffness(part)
    out = Stabiliser(part.index, stiffness)
    mesh = part.mesh
    low, high = bounding_box(mesh)
    corners = {n for t in mesh.tris for n in t[:3]}
    for x in (low[0], high[0]):
        for y in (low[1], high[1]):
            for z in (low[2], high[2]):
                best = min(corners, key=lambda n: (fem._dist2(mesh.nodes[n], (x, y, z)), n))
                if best not in out.nodes:
                    out.nodes.append(best)
    each = stiffness / len(out.nodes)
    node, element = first_node, first_element
    for n in out.nodes:
        p = mesh.nodes[n]
        copy = node
        out.copies[copy] = (n, p)
        node += 1
        for k in range(3):
            away = [p[0], p[1], p[2]]
            away[k] += GROUND_OFFSET
            out.ground[node] = (away[0], away[1], away[2])
            out.elements.append((element, copy, node, each))
            node += 1
            element += 1
    return out


# ----------------------------------------------------------------------
# solver input
# ----------------------------------------------------------------------

def _surface(out: List[str], name: str, part: PartMesh, faces: Iterable[int],
             owners: Dict[int, List[Tuple[int, int]]]) -> None:
    """An element-face surface of the part's boundary triangles on ``faces``."""
    if part.index not in owners:
        owners[part.index] = element_faces(part)
    wanted = set(faces)
    out.append("*SURFACE, NAME=%s, TYPE=ELEMENT" % name)
    for (element, face), f in zip(owners[part.index], part.mesh.tri_face):
        if f in wanted:
            out.append("%d,S%d" % (element, face))


def ccx_deck(asm: Assembly, connections: Sequence[Connection],
             boundary: Sequence[Tuple[str, int, float, List[int]]], forces: Dict[int, List[float]],
             stabilisers: Sequence[Stabiliser] = (), temperature: Optional[Tuple[float, float]] = None,
             modes: int = 0, buckling: int = 0, mode_stress: bool = False, bolts: Sequence[Any] = (),
             fits: Sequence[Any] = ()) -> str:
    """The CalculiX input deck of the assembly: every part's elements with its own material, the bonded
    connections as ``*TIE``, the contacts as surface-to-surface ``*CONTACT PAIR``, the supports
    (``boundary``: (set name, direction, value, nodes) as :func:`fem.support_sets` gives them), the
    loads as nodal forces and the soft springs. One static step: linear without contact, otherwise
    iterated (the whole load in the first increment; CalculiX cuts it when that does not converge).
    ``temperature`` = (stress-free, loaded) in degrees C heats every part. ``modes`` writes a frequency
    step instead (with each mode's stresses when ``mode_stress``), ``buckling`` a buckling step; both are
    linear, so they take no contact. ``bolts`` (:class:`fem_bolts.Bolt`, cut) are tightened
    and ``fits`` (:class:`fem_fits.Fit`, with twins) pressed together in a step of their own before the loads."""
    from . import fem_bolts, fem_fits

    out: List[str] = ["** written by OpenFillet (analyze_assembly_stress); units mm, N, MPa, t/mm^3", "*NODE, NSET=Nall"]
    for part in asm.parts:
        for nid in sorted(part.mesh.nodes):
            p = part.mesh.nodes[nid]
            out.append("%d,%s,%s,%s" % (nid, fem._fmt(p[0]), fem._fmt(p[1]), fem._fmt(p[2])))
    extra = [(nid, p) for st in stabilisers for nid, (_n, p) in sorted(st.copies.items())]
    ground = [(nid, p) for st in stabilisers for nid, p in sorted(st.ground.items())]
    if extra:
        out.append("*NODE, NSET=Ncopies")
        out += ["%d,%s,%s,%s" % (nid, fem._fmt(p[0]), fem._fmt(p[1]), fem._fmt(p[2])) for nid, p in extra]
        out.append("*NODE, NSET=Nground")
        out += ["%d,%s,%s,%s" % (nid, fem._fmt(p[0]), fem._fmt(p[1]), fem._fmt(p[2])) for nid, p in ground]
    out += fem_bolts.deck_nodes(asm, bolts) + fem_fits.deck_nodes(asm, fits)
    for part in asm.parts:
        out.append("*ELEMENT, TYPE=C3D10, ELSET=P%d" % (part.index + 1))
        for i, t in enumerate(fem_bolts.deck_tets(part, bolts) if bolts else part.mesh.tets):
            out.append("%d,%s" % (part.first_element + i, ",".join(str(n) for n in t)))
    for st in stabilisers:
        for element, copy, gnode, k in st.elements:  # one set each, as in fem._ccx_general
            out += ["*ELEMENT, TYPE=SPRINGA, ELSET=ES%d" % element, "%d,%d,%d" % (element, copy, gnode),
                    "*SPRING, ELSET=ES%d" % element, "", fem._fmt(k)]
    for name, _dof, _value, nodes in boundary:
        fem._nset(out, name, nodes)
    equations = [(copy, n) for st in stabilisers for copy, (n, _p) in sorted(st.copies.items())]
    if equations:
        out.append("*EQUATION")
        for copy, n in equations:
            for dof in (1, 2, 3):
                out += ["2", "%d,%d,1.,%d,%d,-1." % (copy, dof, n, dof)]
    out += fem_bolts.equations(bolts) + fem_fits.equations(asm, fits)
    owners: Dict[int, List[Tuple[int, int]]] = {}
    contact = [c for c in connections if c.kind == CONTACT]
    for conn in connections:
        if conn.kind == FREE:
            continue
        slave, master = asm.parts[conn.slave], asm.parts[conn.master]
        _surface(out, "M" + conn.name, master, conn.faces_of(conn.master), owners)
        if conn.kind == BONDED:
            if not conn.nodes:
                continue  # every node of the interface is held by a support
            out.append("*SURFACE, NAME=S%s, TYPE=NODE" % conn.name)
            out += ["%d," % n for n in fem_fits.tied_nodes(conn, fits)]
            # the nodes were chosen here, so the tolerance only has to let all of them through; ADJUST=NO
            # leaves them where the mesher put them
            out += ["*TIE, NAME=%s, POSITION TOLERANCE=%s, ADJUST=NO" % (conn.name, fem._fmt(4.0 * conn.tolerance)),
                    "S%s,M%s" % (conn.name, conn.name)]
        else:
            _surface(out, "S" + conn.name, slave, conn.faces_of(conn.slave), owners)
            out += ["*SURFACE INTERACTION, NAME=I%s" % conn.name,
                    "*SURFACE BEHAVIOR, PRESSURE-OVERCLOSURE=LINEAR", fem._fmt(conn.stiffness)]
            if conn.friction > 0:
                out += ["*FRICTION", "%s,%s" % (fem._fmt(conn.friction), fem._fmt(STICK_SHARE * conn.stiffness))]
            out += ["*CONTACT PAIR, INTERACTION=I%s, TYPE=SURFACE TO SURFACE" % conn.name,
                    "S%s,M%s" % (conn.name, conn.name)]
    for part in asm.parts:
        m = part.material
        out += ["*MATERIAL, NAME=MAT%d" % (part.index + 1), "*ELASTIC",
                "%s,%s" % (fem._fmt(m.youngs_modulus_mpa), fem._fmt(m.poisson_ratio))]
        if temperature is not None:
            if not m.expansion_per_k:
                raise ToolError("a temperature change needs every part's thermal expansion: %s has none" % part.label)
            out += ["*EXPANSION, ZERO=%s" % fem._fmt(temperature[0]), fem._fmt(m.expansion_per_k)]
        if modes > 0:
            if not m.density_kg_m3:
                raise ToolError("natural frequencies need every part's density: %s has none" % part.label)
            out += ["*DENSITY", fem._fmt(m.density_kg_m3 * fem.KG_M3_TO_T_MM3)]
        out.append("*SOLID SECTION, ELSET=P%d, MATERIAL=MAT%d" % (part.index + 1, part.index + 1))
    twins = fem_bolts.node_sets(bolts) + fem_fits.node_sets(fits)
    if temperature is not None:
        # the soft springs' nodes too: CalculiX wants a temperature for every node
        out += ["*INITIAL CONDITIONS, TYPE=TEMPERATURE"] + [
            "%s,%s" % (name, fem._fmt(temperature[0])) for name in ["Nall"] + (["Ncopies", "Nground"] if extra else []) + twins]
    if (modes > 0 or buckling) and contact:
        raise ToolError("natural frequencies and buckling factors are linear analyses: contacts cannot open or slide "
                        "in them")
    begin = len(out)
    if modes > 0:
        out += ["*STEP", "*FREQUENCY", "%d" % modes]
    elif buckling:
        out += ["*STEP", "*BUCKLE", "%d" % buckling]
    elif contact:
        # CalculiX also wants the number of contact points to settle (to 0.1 %) before it accepts a round. Where
        # two faces lie on each other without pressing (two beams bending together), points that carry nothing
        # keep opening and closing and that never happens, although forces and displacements have long stopped
        # changing: so the count is left out of the test (the first value), which then rests on those two
        out += ["*STEP, INC=%d" % CONTACT_INCREMENTS, "*STATIC", "1.,1.", "*CONTROLS, PARAMETERS=CONTACT",
                "%s,0.1,1,%d" % (fem._fmt(CONTACT_COUNT_CHANGE), CONTACT_ITERATIONS)]
    else:
        out += ["*STEP", "*STATIC"]
    start, opened = out[begin:], len(out)
    lines = ["%s,%d,%d,%s" % (name, dof, dof, "0." if value == 0 else fem._fmt(value))
             for name, dof, value, _nodes in boundary]
    if ground:
        lines.append("Nground,1,3,0.")
    if lines:
        out += ["*BOUNDARY"] + lines
    loaded = [(n, f) for n, f in sorted(forces.items()) if any(abs(c) > 0 for c in f)] if modes <= 0 else []
    if loaded:
        out.append("*CLOAD")
        for n, f in loaded:
            for k in range(3):
                if f[k] != 0:
                    out.append("%d,%d,%s" % (n, k + 1, fem._fmt(f[k])))
    if modes > 0 or buckling:
        out += ["*NODE FILE", "U"] + (["*EL FILE", "S"] if mode_stress else []) + ["*END STEP"]
        return "\n".join(out) + "\n"
    if temperature is not None:
        out += ["*TEMPERATURE"] + ["%s,%s" % (name, fem._fmt(temperature[1])) for name in ["Nall"] + twins]
    at = len(out)
    out += ["*NODE FILE", "U,RF", "*EL FILE", "S"]
    if contact:
        out += ["*CONTACT FILE", "CDIS,CSTR"]
        for conn in contact:
            out += ["*CONTACT PRINT, SLAVE=S%s, MASTER=M%s" % (conn.name, conn.name), "CF"]
    if bolts or fits:
        loads = out[opened + (len(lines) + 1 if lines else 0):at]
        start = start + (fem_bolts.controls(bolts, forces, temperature is not None) if contact and bolts else [])
        return "\n".join(out[:begin] + fem_bolts.steps(bolts, start, lines + fem_fits.pushes(fits), loads, out[at:])) + "\n"
    out.append("*END STEP")
    return "\n".join(out) + "\n"


def check_contact_output(output: str) -> None:
    """Raise a ToolError the model can act on when a contact step did not converge."""
    low = output.lower()
    if "increment size smaller than minimum" in low or "too many cutbacks" in low \
            or "best solution and residuals are in the frd file" in low or "too many increments" in low \
            or "divergence" in low and "job finished" not in low:
        raise fem.ProgramError(
            "the contact solution did not converge: the parts in contact do not settle into a state where the "
            "loads are carried. A part held only by contact may be pushed off or tipped over by its loads, or "
            "sliding with friction keeps changing. Check the load directions, hold the part with a support or a "
            "bonded connection, try friction 0, or try another mesh fineness")


# ----------------------------------------------------------------------
# results
# ----------------------------------------------------------------------

def read_contact_print(text: str) -> Dict[Tuple[str, str], Dict[str, Any]]:
    """The contact statistics of a ``.dat`` file, per (slave surface, master surface), from the last
    increment printed: ``force`` [Fx, Fy, Fz] on the slave surface (N), ``centre`` (where it acts: the
    centre of the area in contact, mm) and ``moment`` about it (N mm), ``area`` in contact (mm^2),
    ``normal`` (the force along the surface's mean normal, tension positive) and ``shear`` (N). Area 0
    (an open contact) gives no centre, normal and shear."""
    def numbers(line: str) -> List[float]:
        vals: List[float] = []
        for word in line.split():
            try:
                vals.append(float(word))
            except ValueError:
                return []
        return vals

    out: Dict[Tuple[str, str], Dict[str, Any]] = {}
    lines = text.splitlines()
    for k, line in enumerate(lines):
        low = line.lower()
        if "statistics for slave set" not in low or "master set" not in low:
            continue
        words = line.replace(",", " ").split()
        try:
            slave = words[words.index("set") + 1]
            master = words[len(words) - 1 - words[::-1].index("set") + 1]
        except (ValueError, IndexError):
            continue
        item: Dict[str, Any] = {}
        key = ""
        for nxt in lines[k + 1:k + 30]:
            text_low = nxt.lower()
            if "statistics for slave set" in text_low:
                break
            if "total surface force" in text_low:
                key = "force"
            elif "area" in text_low and "normal force" in text_low:
                key = "area"
            elif "moment about the center of gravity" in text_low:
                key = "moment"
            elif "center of gravity" in text_low:
                key = "centre"
            elif key:
                vals = numbers(nxt)
                if key == "force" and len(vals) >= 3:
                    item["force"] = vals[:3]
                    key = ""
                elif key in ("centre", "moment") and len(vals) >= 3:
                    if all(math.isfinite(v) for v in vals[:3]):
                        item[key] = vals[:3]
                    key = ""
                elif key == "area" and vals:
                    item["area"] = vals[0]
                    if len(vals) >= 3 and all(math.isfinite(v) for v in vals[1:3]):
                        item["normal"], item["shear"] = vals[1], vals[2]
                    key = ""
        if "force" in item:
            out[(slave.upper(), master.upper())] = item
    return out


def constraint_force(nodes: Iterable[int], internal: Dict[int, List[float]], forces: Dict[int, List[float]],
                     skip: Optional[Dict[int, Set[int]]] = None) -> List[float]:
    """What supports and connections put on ``nodes``: the sum of the elements' internal forces minus the
    applied loads there (zero at a node that is free). ``skip`` maps nodes to directions (1 to 3) left
    out, e.g. the directions a support holds when a connection's force is wanted."""
    total = [0.0, 0.0, 0.0]
    for n in nodes:
        f = internal.get(n)
        if f is None:
            continue
        ext = forces.get(n) or (0.0, 0.0, 0.0)
        left_out = skip.get(n, ()) if skip else ()
        for k in range(3):
            if (k + 1) not in left_out:
                total[k] += f[k] - ext[k]
    return total


def constraint_moment(nodes: Iterable[int], points: Dict[int, Vec], internal: Dict[int, List[float]],
                      forces: Dict[int, List[float]], skip: Optional[Dict[int, Set[int]]] = None
                      ) -> Tuple[List[float], List[float]]:
    """(the centre of ``nodes``, the moment about it of what supports and connections put on them, N mm)."""
    nodes = [n for n in nodes if n in internal]
    if not nodes:
        return [0.0, 0.0, 0.0], [0.0, 0.0, 0.0]
    centre = [sum(points[n][k] for n in nodes) / len(nodes) for k in range(3)]
    moment = [0.0, 0.0, 0.0]
    for n in nodes:
        f = constraint_force([n], internal, forces, skip)
        r = fem._sub(points[n], centre)
        m = fem._cross(r, f)
        for k in range(3):
            moment[k] += m[k]
    return centre, moment


def part_solution(part: PartMesh, frd: Dict[str, Dict[int, List[float]]]) -> fem.Solution:
    """The part's own share of the results."""
    disp = {n: v for n, v in (frd.get("DISP") or {}).items() if n in part.mesh.nodes}
    stress = {n: v for n, v in (frd.get("STRESS") or {}).items() if n in part.mesh.nodes}
    if not disp or not stress:
        raise ToolError("CalculiX wrote no displacement or stress results for %s" % part.label)
    return fem.Solution(part.mesh, disp, stress, {n: fem.von_mises(s) for n, s in stress.items()}, None)


def connection_info(asm: Assembly, conn: Connection) -> Dict[str, Any]:
    """Which parts a connection joins, how, at which faces and over which area."""
    a, b = asm.parts[conn.a], asm.parts[conn.b]
    out: Dict[str, Any] = {"between": [a.name, b.name], "kind": conn.kind,
                           "faces": {a.name: ["Face%d" % f for f in conn.faces_a],
                                     b.name: ["Face%d" % f for f in conn.faces_b]}}
    if conn.area is not None:
        out["touching_area_mm2"] = fem.sig(conn.area)
    return out


def connection_result(asm: Assembly, conn: Connection, frd: Dict[str, Dict[int, List[float]]],
                      contact_print: Dict[Tuple[str, str], Dict[str, Any]], forces: Dict[int, List[float]],
                      held: Dict[int, Set[int]]) -> Dict[str, Any]:
    """What a connection carries. ``force_n`` is the force part ``a`` puts on part ``b`` (the first on the
    second, as they are listed); ``normal_force_n`` (pressing together positive) and ``shear_force_n``
    are given when the interface is flat. A contact also gets its state, the area under pressure and
    the peak pressure."""
    b = asm.parts[conn.b]
    slave = asm.parts[conn.slave]
    out = connection_info(asm, conn)
    on_slave: Optional[List[float]]
    centre: Optional[List[float]] = None
    moment: Optional[List[float]] = None
    if conn.kind == BONDED:
        internal = frd.get("FORC") or {}
        on_slave = constraint_force(conn.nodes, internal, forces, held)
        centre, moment = constraint_moment(conn.nodes, slave.mesh.nodes, internal, forces, held)
        out["nodes_tied"] = len(conn.nodes)
        if not conn.nodes:
            out["note"] = ("every node of this joint is held by a fixed face, so nothing passes through it in "
                           "the analysis")
            return out
        normal = flat_normal(slave.mesh, conn.faces_of(conn.slave), set(conn.nodes))
    else:
        stats = contact_print.get(("S" + conn.name, "M" + conn.name))
        on_slave = list(stats["force"]) if stats else None
        if stats and "centre" in stats and "moment" in stats:
            centre, moment = list(stats["centre"]), list(stats["moment"])
        normal = flat_normal(slave.mesh, conn.faces_of(conn.slave))
        out["friction"] = conn.friction
    if on_slave is None:
        out["note"] = "CalculiX printed no force for this contact"
        return out
    sign = 1.0 if conn.slave == conn.b else -1.0
    on_b = [sign * c for c in on_slave]
    out["force_on"] = b.name
    out["force_n"] = [fem.sig(c) for c in on_b]
    out["force_size_n"] = fem.sig(fem.norm(on_b))
    if centre is not None and moment is not None:
        out["moment_n_m"] = [fem.sig(sign * c / 1000.0) for c in moment]
        out["moment_about_mm"] = [round(c, 3) for c in centre]
    if normal is not None:
        along = fem._dot(on_slave, normal)  # along the slave's outward normal: pulling is positive
        across = [on_slave[k] - along * normal[k] for k in range(3)]
        out["normal_force_n"] = fem.sig(-along)
        out["shear_force_n"] = fem.sig(fem.norm(across))
    if conn.kind == CONTACT:
        area = float(stats.get("area") or 0.0) if stats else 0.0
        out["contact_area_mm2"] = fem.sig(area)
        nodes = set(slave.mesh.face_nodes(conn.faces_of(conn.slave)))
        values = frd.get("CONTACT") or {}
        pressure = max((values[n][3] for n in nodes if n in values and len(values[n]) > 3), default=0.0)
        out["max_contact_pressure_mpa"] = fem.sig(pressure)
        out["state"] = contact_state(area, conn.area, fem.norm(on_b), pressure)
        if conn.friction > 0 and out.get("normal_force_n") and out["normal_force_n"] > 0:
            out["friction_used_percent"] = fem.sig(
                100.0 * out["shear_force_n"] / (conn.friction * out["normal_force_n"]), 3)
        if not conn.flat and pressure > 0:
            out["note"] = ("curved faces: the two meshes fit each other only approximately, so the peak pressure "
                           "and the area in contact depend on the mesh (compare mesh='fine'); the force does not")
    return out


def contact_state(area: float, touching: Optional[float], force: float, pressure: float) -> str:
    """closed, open or partly open, from the area under pressure against the area that touches."""
    if area <= 0 or (force <= 0 and pressure <= 0):
        return "open"
    if touching and touching > 0:
        share = area / touching
        if share < OPEN_SHARE:
            return "open"
        return "closed" if share >= CLOSED_SHARE else "partly open"
    return "closed"


def equilibrium(asm: Assembly, connections: Sequence[Connection], stabilisers: Sequence[Stabiliser],
                frd: Dict[str, Dict[int, List[float]]], forces: Dict[int, List[float]],
                held: Dict[int, Set[int]]) -> Tuple[List[float], List[float]]:
    """(the force the supports take, the force the soft springs take), both [Fx, Fy, Fz] in N.

    The elements' internal forces minus the applied loads are zero at a free node, and add up to zero over
    a tie (what the slave nodes get, the master's nodes give). So their sum over every node that is held,
    tied or on a tie's master surface is what the supports carry; it balances the applied loads exactly
    when the solution is in equilibrium at the free nodes, which is what the check is about."""
    internal = frd.get("FORC") or {}
    nodes: Set[int] = set(held)
    for conn in connections:
        if conn.kind != BONDED:
            continue
        nodes.update(conn.nodes)
        nodes.update(asm.parts[conn.master].mesh.face_nodes(conn.faces_of(conn.master)))
    ground: Set[int] = set()
    for st in stabilisers:
        nodes.update(st.nodes)
        nodes.update(st.copies)
        ground.update(st.ground)
    total = constraint_force(nodes, internal, forces)
    springs = constraint_force(ground, internal, {})
    return [total[k] + springs[k] for k in range(3)], springs


def spring_share(stabilisers: Sequence[Stabiliser], frd: Dict[str, Dict[int, List[float]]],
                 scale: float) -> Dict[int, float]:
    """For each stabilised part: what its soft springs carry (the sum of their forces' sizes) as a share
    of ``scale``, the size of the loads."""
    internal = frd.get("FORC") or {}
    out: Dict[int, float] = {}
    for st in stabilisers:
        carried = sum(fem.norm(internal[n][:3]) for n in st.ground if n in internal)
        out[st.part] = carried / scale if scale > 0 else 0.0
    return out


def largest_displacement(part: PartMesh, frd: Dict[str, Dict[int, List[float]]]) -> float:
    """The largest displacement of the part's nodes (mm)."""
    disp = frd.get("DISP") or {}
    return max((fem.norm(disp[n][:3]) for n in part.mesh.nodes if n in disp), default=0.0)


def softer_springs_may_help(asm: Assembly, shares: Dict[int, float], frd: Dict[str, Dict[int, List[float]]]) -> bool:
    """Whether a second run with softer springs can show that a part is held after all. Springs that carry
    more than STABILISER_GOAL do so either because a slender part bends far (softer springs then carry
    less) or because nothing else holds the part (they carry the same, and the part has moved away)."""
    if not shares:
        return False
    worst = max(shares, key=lambda i: shares[i])
    if shares[worst] <= STABILISER_GOAL or shares[worst] >= STABILISER_HOPELESS:
        return False
    return largest_displacement(asm.parts[worst], frd) <= DRIFT_SHARE * asm.parts[worst].diagonal


def check_stabilisers(asm: Assembly, connections: Sequence[Connection], shares: Dict[int, float],
                      limit: float = STABILISER_LIMIT) -> None:
    """Refuse a result in which soft springs carry a real share of the loads: the part they are on is not
    held by its supports and contacts."""
    loose = sorted((i for i, share in shares.items() if share > limit), key=lambda i: -shares[i])
    if not loose:
        return
    part = asm.parts[loose[0]]
    others = sorted({asm.parts[c.b if c.a == part.index else c.a].label for c in connections
                     if c.kind == CONTACT and part.index in (c.a, c.b)})
    how = ("its contact with %s does not stop it: it lifts off, or slides along the contact (more than friction "
           "holds)" % " and ".join(others)) if others else "its supports leave it free to move in some direction"
    raise ToolError("%s is not held against its loads: %s. Nothing else holds it, so it would move away (the soft "
                    "springs that keep the analysis solvable carry %.0f %% of the loads). Hold it with a support "
                    "(fixed_faces, or supports in the free directions), bond it instead, raise the friction, or "
                    "check the load directions" % (part.label, how, min(shares[loose[0]], 1.0) * 100.0))


def connection_nodes(asm: Assembly, connections: Sequence[Connection]) -> Dict[int, Dict[int, Tuple[str, str]]]:
    """For each part: its nodes that lie on a connection, with (the other part's label, the kind)."""
    out: Dict[int, Dict[int, Tuple[str, str]]] = {p.index: {} for p in asm.parts}
    for conn in connections:
        if conn.kind == FREE:
            continue
        for mine, other in ((conn.a, conn.b), (conn.b, conn.a)):
            found = touching_nodes(asm.parts[mine].mesh, conn.faces_of(mine), asm.parts[other].mesh,
                                   conn.faces_of(other), conn.tolerance)
            for n in found:
                out[mine].setdefault(n, (asm.parts[other].label, conn.kind))
    return out


def near_edges(asm: Assembly, clamp_faces: Dict[int, Sequence[int]],
               at_connection: Dict[int, Dict[int, Tuple[str, str]]], sizes: Sequence[float]) -> Set[int]:
    """The nodes on or next to a fixed face or a joint (within one and a half elements of ``sizes``, one a
    part): the stress peaks there belong to the ideal clamp or bond and do not settle with the mesh."""
    out: Set[int] = set()
    for part in asm.parts:
        nodes = part.mesh.nodes
        special = set(part.mesh.face_nodes(clamp_faces.get(part.index) or [])) | set(at_connection.get(part.index) or ())
        if not special:
            continue
        reach = 1.5 * max(sizes[part.index], 1e-9)
        grid = fem.NodeGrid({n: nodes[n] for n in special}, max(reach, part.diagonal / 200.0))
        out |= special
        out.update(n for n in nodes if n not in special and grid.within(nodes[n], reach))
    return out


def thermal_scale(asm: Assembly, change: float) -> float:
    """The force (N) a temperature change can put through a part, for judging forces that should be next to
    nothing: the largest E x expansion x change x thickness^2 of the parts."""
    return max(p.material.youngs_modulus_mpa * (p.material.expansion_per_k or 0.0) * abs(change)
               * (p.min_dimension or p.diagonal) ** 2 for p in asm.parts)


def summarize_part(part: PartMesh, sol: fem.Solution, clamp_faces: Sequence[int],
                   at_connection: Dict[int, Tuple[str, str]]) -> Dict[str, Any]:
    """One part's result: :func:`fem.summarize` (peak stress and displacement with their place, safety
    factor, warnings) plus whether the peak sits at a connection."""
    out = fem.summarize(sol, part.material, clamp_faces, (0.0, 0.0, 0.0), part.size, part.diagonal,
                        part.min_dimension, nonlinear=True)
    vm = sol.von_mises
    peak = max(vm, key=lambda n: vm[n])
    if not at_connection:
        return out
    nodes = part.mesh.nodes
    reach = 1.5 * max(part.edge, 1e-9)
    grid = fem.NodeGrid({n: nodes[n] for n in at_connection}, max(reach, part.diagonal / 200.0))
    near = grid.nearest(nodes[peak])
    if near is None or fem._dist2(nodes[near], nodes[peak]) > reach * reach:
        return out
    stress = out["stress"]
    other, kind = at_connection[near]
    stress["at_connection"] = other
    away = [n for n in vm if n not in at_connection and not grid.within(nodes[n], reach)]
    if not away:
        return out
    far = max(away, key=lambda n: vm[n])
    faces_of = fem.node_faces(part.mesh)
    surface = fem.NodeGrid({n: nodes[n] for n in faces_of}, max(part.size, part.diagonal / 200.0))
    stress["away_from_connections"] = dict({"max_von_mises_mpa": fem.sig(vm[far])},
                                           **fem._where(part.mesh, far, faces_of, surface))
    if vm[peak] > CONNECTION_PEAK * vm[far] and kind == CONTACT:
        out.setdefault("warnings", []).append(
            "The highest stress is where it bears on %s. The pressure at the edge of a contact is unlimited in "
            "theory where a sharp edge presses on a face, so the value there depends on the mesh, and the meshes "
            "of two parts fit each other only approximately. The peak away from the contact "
            "(away_from_connections) is the better estimate of the part itself." % other)
    elif vm[peak] > CONNECTION_PEAK * vm[far]:
        out.setdefault("warnings", []).append(
            "The highest stress is where it meets %s. Where two parts meet at a sharp corner the stress is "
            "unlimited in theory and the value depends on the mesh, and the meshes of two parts are joined only "
            "approximately; the real joint (weld, glue, bolts, a rounded edge) decides what happens there. The "
            "peak away from the joint (away_from_connections) is the better estimate of the part itself." % other)
    return out


def mark_unloaded(results: Sequence[Dict[str, Any]], share: float = 1.0e-9) -> None:
    """A part that carries nothing (behind an open contact) has no safety factor worth the name, and its
    stress peak is no finding: say so instead."""
    top = max(r["stress"]["max_von_mises_mpa"] for r in results)
    for r in results:
        if r["stress"]["max_von_mises_mpa"] <= share * top:
            r["stress"] = {"max_von_mises_mpa": 0.0, "note": "the part carries no load"}
            r["safety"] = {"safety_factor": None, "note": "the part carries no load"}
            r.pop("warnings", None)


def overall(parts: Sequence[PartMesh], results: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """The peaks over all parts: the highest stress, the largest displacement and the lowest safety factor,
    each with the part it is in."""
    def pick(key: str, value: str) -> Dict[str, Any]:
        i = max(range(len(parts)), key=lambda k: results[k][key][value])
        return dict({"object": parts[i].name}, **results[i][key])

    out = {"stress": pick("stress", "max_von_mises_mpa"), "displacement": pick("displacement", "max_displacement_mm")}
    rated = [(results[i]["safety"]["safety_factor"], i) for i in range(len(parts))
             if results[i]["safety"].get("safety_factor") is not None]
    if rated:
        _factor, i = min(rated)
        out["safety"] = dict({"object": parts[i].name}, **results[i]["safety"])
        unrated = [parts[i].name for i in range(len(parts)) if results[i]["safety"].get("safety_factor") is None]
        if unrated:
            out["safety"]["not_rated"] = unrated
    else:
        out["safety"] = {"safety_factor": None, "note": "no part's material has a yield or tensile strength"}
    return out


def summary_line(parts: Sequence[PartMesh], results: Sequence[Dict[str, Any]], top: Dict[str, Any],
                 connections: Sequence[Dict[str, Any]]) -> str:
    """The result in a sentence or two."""
    labels = {p.name: p.label for p in parts}
    kinds = [c["kind"] for c in connections]
    joined = []
    for kind, word in ((BONDED, "bonded connection"), (CONTACT, "contact")):
        n = kinds.count(kind)
        if n:
            joined.append("%d %s%s" % (n, word, "s" if n > 1 else ""))
    s, d, sf = top["stress"], top["displacement"], top["safety"]
    where = ", ".join(s.get("faces") or s.get("nearest_faces") or [])
    text = "%d parts%s: highest von Mises stress %g MPa in %s%s" % (
        len(parts), " (%s)" % ", ".join(joined) if joined else "", s["max_von_mises_mpa"], labels[s["object"]],
        " at %s" % where if where else "")
    notes = []
    if s.get("at_support"):
        away = s.get("away_from_supports")
        notes.append("at a fixed face" + ("; %g MPa away from it" % away["max_von_mises_mpa"] if away else ""))
    if s.get("at_connection"):
        away = s.get("away_from_connections")
        notes.append("where it meets %s%s" % (s["at_connection"],
                                              "; %g MPa away from the joint" % away["max_von_mises_mpa"] if away else ""))
    elif s.get("at_sharp_corner") or (s.get("away_from_supports") or {}).get("at_sharp_corner"):
        notes.append("at a sharp inside corner: the value depends on the mesh")
    if notes:
        text += " (%s)" % "; ".join(notes)
    text += ", largest displacement %g mm in %s" % (d["max_displacement_mm"], labels[d["object"]])
    if sf.get("safety_factor") is not None:
        against = ("yield, %g MPa" % sf["yield_strength_mpa"]) if "yield_strength_mpa" in sf else \
            ("fracture, brittle; tensile strength %g MPa" % sf["tensile_strength_mpa"])
        text += ", lowest safety factor %g in %s (against %s)" % (sf["safety_factor"], labels[sf["object"]], against)
        if sf["safety_factor"] < 1:
            text += ": it %s" % ("yields" if "yield_strength_mpa" in sf else "cracks")
    text += "."
    for c in connections:
        if c["kind"] != CONTACT or "state" not in c:
            continue
        names = "%s and %s" % (labels[c["between"][0]], labels[c["between"][1]])
        if c["state"] == "open":
            text += " The contact between %s is open: it carries nothing." % names
        else:
            text += " The contact between %s is %s and carries %g N (peak pressure %g MPa)." % (
                names, c["state"], c["force_size_n"], c["max_contact_pressure_mpa"])
    return text
