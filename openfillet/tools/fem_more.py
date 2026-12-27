"""More boundary conditions for analyze_stress, without FreeCAD: moments and remote loads carried by
faces as by a rigid bracket, elastic supports (springs), symmetry planes at any angle and a
temperature field from face temperatures.

* **Moments and remote loads.** A moment M on faces becomes tractions t = w x r about the faces'
  centroid, with w = I^-1 M and I the faces' area inertia tensor, so the faces turn as a rigid whole
  and carry exactly M with no net force. A force F at a remote point P (through a rigid bracket) is
  F spread evenly plus the moment (P - c) x F, like a distributing coupling (RBE3) in other solvers.
* **Springs.** Faces on elastic supports get one axial spring (CalculiX SPRINGA) per node to a held
  ground node, along the face's normal or along x, y or z. The stiffness is the total (N/mm) or a
  foundation modulus (N/mm^3, per unit area), shared among the nodes like a uniform pressure (the
  mid-side nodes of each 6-node triangle a third of its area each). The ground nodes' reactions are
  the springs' forces, so the equilibrium check and the support reactions include them.
* **Inclined symmetry planes.** A flat face not facing x, y or z is held normal to itself by one
  linear equation per node (n . u = 0, CalculiX *EQUATION).
* **Face temperatures.** Faces held at given temperatures; the rest of the part takes the steady
  conduction field between them (which does not depend on the conductivity when only temperatures are
  given), and the thermal stress follows in the same step (CalculiX *COUPLED TEMPERATURE-DISPLACEMENT).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

from .registry import ToolError

Vec = Tuple[float, float, float]

SPRING_DIRECTIONS = ["normal", "x", "y", "z"]
GROUND_OFFSET = 1.0e6  # mm: a spring's ground node sits this far away along it. The stiffness does not depend on
# the length, but CalculiX turns a SPRINGA with the part's movement: far away it stays parallel to itself
CONDUCTIVITY = 1.0  # any value: a steady field between fixed temperatures does not depend on it


def _sub(a: Sequence[float], b: Sequence[float]) -> Vec:
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _cross(a: Sequence[float], b: Sequence[float]) -> Vec:
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def _dot(a: Sequence[float], b: Sequence[float]) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def solve3(m: Sequence[Sequence[float]], b: Sequence[float]) -> Vec:
    """x with m x = b for a 3 x 3 matrix (Cramer's rule)."""
    def det(a):
        return (a[0][0] * (a[1][1] * a[2][2] - a[1][2] * a[2][1])
                - a[0][1] * (a[1][0] * a[2][2] - a[1][2] * a[2][0])
                + a[0][2] * (a[1][0] * a[2][1] - a[1][1] * a[2][0]))

    d = det(m)
    if abs(d) < 1e-300:
        raise ToolError("the faces cannot carry this moment (they lie on one line)")
    out = []
    for c in range(3):
        mc = [[b[r] if k == c else m[r][k] for k in range(3)] for r in range(3)]
        out.append(det(mc) / d)
    return (out[0], out[1], out[2])


# ----------------------------------------------------------------------
# moments and remote loads
# ----------------------------------------------------------------------

def rigid_tractions(centroids: Sequence[Vec], areas: Sequence[float], force: Sequence[float],
                    moment: Sequence[float], point: Optional[Sequence[float]] = None) -> Tuple[List[Vec], Vec]:
    """Tractions on triangles (by centroid and area) that carry ``force`` and ``moment`` as a rigid
    connection would: t = F / A + w x r about the faces' centroid c, w = I^-1 M. With ``point`` the force
    acts there (a remote load), which adds (point - c) x F to the moment. Returns (tractions, c)."""
    total = sum(areas)
    if total <= 0:
        raise ToolError("the loaded faces have no area")
    c = tuple(sum(a * p[k] for a, p in zip(areas, centroids)) / total for k in range(3))
    m = list(moment)
    if point is not None:
        arm = _cross(_sub(point, c), force)
        m = [m[k] + arm[k] for k in range(3)]
    inertia = [[0.0] * 3 for _ in range(3)]
    for a, p in zip(areas, centroids):
        r = _sub(p, c)
        rr = _dot(r, r)
        for i in range(3):
            for j in range(3):
                inertia[i][j] += a * ((rr if i == j else 0.0) - r[i] * r[j])
    scale = (sum(f * f for f in force) ** 0.5) * total ** 0.5 + sum(x * x for x in moment) ** 0.5
    w = solve3(inertia, m) if sum(x * x for x in m) ** 0.5 > 1e-9 * scale else (0.0, 0.0, 0.0)
    uniform = tuple(force[k] / total for k in range(3))
    out = []
    for p in centroids:
        t = _cross(w, _sub(p, c))
        out.append((uniform[0] + t[0], uniform[1] + t[1], uniform[2] + t[2]))
    return out, c  # type: ignore[return-value]


# ----------------------------------------------------------------------
# springs
# ----------------------------------------------------------------------

@dataclass
class Spring:
    """Elastic support on faces: ``stiffness`` N/mm in total, or ``modulus`` N/mm^3 (per unit area),
    along the faces' normal or along x, y and/or z (each direction its own springs)."""

    faces: List[int]
    stiffness: Optional[float] = None
    modulus: Optional[float] = None
    directions: List[str] = field(default_factory=lambda: ["normal"])

    def describe(self) -> str:
        names = ", ".join("Face%d" % f for f in self.faces)
        k = ("%g N/mm" % self.stiffness) if self.stiffness is not None else ("%g N/mm^3 foundation" % self.modulus)
        return "%s (elastic, %s %s)" % (names, k, "normal" if self.directions == ["normal"] else
                                        "along " + ", ".join(self.directions))


@dataclass
class SpringDeck:
    """What the springs add to the CalculiX deck."""

    ground: Dict[int, Vec] = field(default_factory=dict)  # ground node -> position
    elements: List[Tuple[int, int, int, float]] = field(default_factory=list)  # (id, node, ground, stiffness)
    per_spring: List[List[int]] = field(default_factory=list)  # each spring's ground nodes
    totals: List[float] = field(default_factory=list)  # each spring's total stiffness per direction


def node_weights(nodes: Dict[int, Vec], tris: Sequence[Sequence[int]],
                 area_normal) -> Tuple[Dict[int, float], Dict[int, List[float]], float]:
    """(share of area per node, summed area normal per node, total area): mid-side nodes of each 6-node
    triangle a third of its area, like a uniform pressure."""
    weight: Dict[int, float] = {}
    normal: Dict[int, List[float]] = {}
    total = 0.0
    for t in tris:
        a, n = area_normal(t)
        total += a
        for node in t[3:]:
            weight[node] = weight.get(node, 0.0) + a / 3.0
        for node in t:
            acc = normal.setdefault(node, [0.0, 0.0, 0.0])
            for k in range(3):
                acc[k] += a * n[k]
    return weight, normal, total


def spring_deck(nodes: Dict[int, Vec], tris_of, area_normal, springs: Sequence[Spring], first_node: int,
                first_element: int) -> SpringDeck:
    """Ground nodes and SPRINGA elements for the springs. ``tris_of(faces)`` gives the faces' triangles."""
    out = SpringDeck()
    nid, eid = first_node, first_element
    for sp in springs:
        tris = tris_of(sp.faces)
        if not tris:
            raise ToolError("the mesh has no elements on %s" % ", ".join("Face%d" % f for f in sp.faces))
        weight, normal, area = node_weights(nodes, tris, area_normal)
        k_area = sp.modulus if sp.modulus is not None else (sp.stiffness or 0.0) / area
        mine: List[int] = []
        for d in sp.directions:
            for node, w in sorted(weight.items()):
                if d == "normal":
                    n = normal[node]
                    length = (n[0] ** 2 + n[1] ** 2 + n[2] ** 2) ** 0.5
                    if length <= 0:
                        continue
                    u = (n[0] / length, n[1] / length, n[2] / length)
                else:
                    u = {"x": (1.0, 0.0, 0.0), "y": (0.0, 1.0, 0.0), "z": (0.0, 0.0, 1.0)}[d]
                p = nodes[node]
                out.ground[nid] = (p[0] + u[0] * GROUND_OFFSET, p[1] + u[1] * GROUND_OFFSET,
                                   p[2] + u[2] * GROUND_OFFSET)
                out.elements.append((eid, node, nid, k_area * w))
                mine.append(nid)
                nid += 1
                eid += 1
        out.per_spring.append(mine)
        out.totals.append(k_area * area)
    return out


# ----------------------------------------------------------------------
# inclined symmetry planes
# ----------------------------------------------------------------------

def plane_equations(nodes: Sequence[int], normal: Vec, taken: Dict[int, set]) -> List[Tuple[int, int, List[Tuple[int, float]]]]:
    """One equation n . u = 0 per node: (node, dependent direction, [(direction, coefficient)]). The
    dependent direction (eliminated by the solver) is the largest component not already held or
    eliminated at that node; nodes with none left are skipped. ``taken`` is updated."""
    out = []
    terms = [(k + 1, normal[k]) for k in range(3) if abs(normal[k]) > 1e-9]
    for node in nodes:
        held = taken.setdefault(node, set())
        free = [(d, c) for d, c in terms if d not in held]
        if not free:
            continue
        dep = max(free, key=lambda dc: abs(dc[1]))[0]
        ordered = [(d, c) for d, c in terms if d == dep] + [(d, c) for d, c in terms if d != dep]
        out.append((node, dep, ordered))
        held.add(dep)
    return out


def equation_lines(eqs: Sequence[Tuple[int, int, List[Tuple[int, float]]]]) -> List[str]:
    if not eqs:
        return []
    out = ["*EQUATION"]
    for node, _dep, terms in eqs:
        out.append("%d" % len(terms))
        out.append(",".join("%d,%d,%.12g" % (node, d, c) for d, c in terms))
    return out


# ----------------------------------------------------------------------
# face temperatures
# ----------------------------------------------------------------------

@dataclass
class FaceTemperature:
    faces: List[int]
    temperature: float  # degrees C

    def describe(self) -> str:
        return "%s at %g °C" % (", ".join("Face%d" % f for f in self.faces), self.temperature)


def temperature_sets(face_nodes, temps: Sequence[FaceTemperature]) -> List[Tuple[str, float, List[int]]]:
    """(set name, temperature, nodes) per face temperature; a node on two keeps the first."""
    taken: set = set()
    out = []
    for i, ft in enumerate(temps, 1):
        ns = [n for n in face_nodes(ft.faces) if n not in taken]
        taken.update(ns)
        if ns:
            out.append(("NT%d" % i, ft.temperature, ns))
    return out


def temperature_summary(temps: Dict[int, List[float]], used: Sequence[int]) -> Dict[str, float]:
    vals = [temps[n][0] for n in used if n in temps and temps[n]]
    if not vals:
        raise ToolError("CalculiX wrote no temperatures")
    return {"min_c": round(min(vals), 3), "max_c": round(max(vals), 3)}
