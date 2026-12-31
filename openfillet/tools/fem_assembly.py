"""Several solids in one analyze_stress run, without FreeCAD: parts that touch are bonded together.

The solids are meshed in one go, each with its own mesh (the meshes do not have to match where the
parts meet), and get their own material. Faces of two solids that lie on each other are **bonded** with
CalculiX's ``*TIE``: the nodes of one face (the slave: the smaller face) follow the other face (the
master), so the parts act as if glued, welded or bolted solid there. Only the nodes that really lie on
the other face are tied (within ``TIE_TOLERANCE`` of the element size), so a small part on a large face
is bonded under its footprint only.

Faces are numbered through the whole assembly (the first solid's faces, then the next one's), which is
how Gmsh and the solver input see them; :class:`Parts` translates between that and the ``Object.FaceN``
names of the tool's arguments and results.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from . import fem
from .registry import ToolError

Vec = Tuple[float, float, float]

TIE_TOLERANCE = 0.05  # nodes this share of the element size off the other face still count as on it
INSIDE_MARGIN = 0.02  # and this share of a triangle outside its edges
FACE_LISTS = ("fixed_faces", "symmetry_faces", "refine_faces", "report_faces")  # arguments that list faces
ITEM_LISTS = ("supports", "displacements", "loads", "springs", "temperatures")  # lists of items with faces


# ----------------------------------------------------------------------
# names
# ----------------------------------------------------------------------

@dataclass
class Parts:
    """The solids of an assembly in the order they are meshed: their names, labels, and how many faces and
    edges each has."""

    names: List[str]
    labels: List[str]
    faces: List[int]
    edges: List[int] = field(default_factory=list)

    def _offset(self, counts: Sequence[int], index: int) -> int:
        return sum(counts[:index])

    def index(self, name: str) -> int:
        for names in (self.names, self.labels):
            if name in names:
                return names.index(name)
        low = name.lower()
        for names in (self.names, self.labels):
            hits = [i for i, n in enumerate(names) if n.lower() == low]
            if len(hits) == 1:
                return hits[0]
        raise ToolError("%r is not one of the analysed objects (%s)" % (name, ", ".join(self.names)))

    def global_name(self, name: Any, kind: str = "Face") -> str:
        """'Plate.Face3' -> 'Face9' (the face's number in the whole assembly)."""
        text = str(name).strip()
        if "." not in text:
            raise ToolError("with several objects, name each %s with its object, e.g. '%s.%s1' (got %r)"
                            % (kind.lower(), self.names[0], kind, name))
        owner, sub = text.rsplit(".", 1)
        match = re.fullmatch(r"(?i)%s\s*(\d+)" % kind, sub.strip())
        if not match:
            raise ToolError("expected a name like '%s.%s1', got %r" % (self.names[0], kind, name))
        i = self.index(owner.strip())
        counts = self.faces if kind == "Face" else self.edges
        number = int(match.group(1))
        if not 1 <= number <= counts[i]:
            raise ToolError("%s has %s1 to %s%d; %r does not exist" % (self.names[i], kind, kind, counts[i], name))
        return "%s%d" % (kind, self._offset(counts, i) + number)

    def face_owner(self, number: int) -> Tuple[int, int]:
        """(part index, the face's number in that part) of a face numbered through the assembly."""
        left = number
        for i, count in enumerate(self.faces):
            if left <= count:
                return i, left
            left -= count
        raise ToolError("Face%d is not a face of the assembly" % number)

    def face_name(self, number: int) -> str:
        try:
            i, local = self.face_owner(number)
        except ToolError:
            return "Face%d" % number
        return "%s.Face%d" % (self.names[i], local)

    def part_faces(self, index: int) -> range:
        start = self._offset(self.faces, index)
        return range(start + 1, start + self.faces[index] + 1)

    def globalise(self, a: Dict[str, Any]) -> Dict[str, Any]:
        """The tool's arguments with every face (and edge) named by its number in the whole assembly."""
        out = dict(a)
        for key in FACE_LISTS:
            if a.get(key):
                out[key] = [self.global_name(n) for n in _listed(a[key], key)]
        if a.get("refine_edges"):
            out["refine_edges"] = [self.global_name(n, "Edge") for n in _listed(a["refine_edges"], "refine_edges")]
        for key in ITEM_LISTS:
            if a.get(key):
                items = []
                for k, item in enumerate(_listed(a[key], key), 1):
                    item = dict(item)
                    if item.get("faces"):
                        item["faces"] = [self.global_name(n) for n in _listed(item["faces"], "%s[%d].faces" % (key, k))]
                    items.append(item)
                out[key] = items
        return out

    def localise(self, value: Any) -> Any:
        """A result with every 'FaceN' of the assembly written as 'Object.FaceN'."""
        if isinstance(value, str):
            return re.sub(r"\bFace(\d+)\b", lambda m: self.face_name(int(m.group(1))), value)
        if isinstance(value, list):
            return [self.localise(v) for v in value]
        if isinstance(value, dict):
            return {k: self.localise(v) for k, v in value.items()}
        return value


def _listed(value: Any, what: str) -> List[Any]:
    if isinstance(value, (list, tuple)):
        return list(value)
    raise ToolError("%s must be a list" % what)


# ----------------------------------------------------------------------
# which faces touch
# ----------------------------------------------------------------------

def face_solids(mesh: fem.Mesh) -> Dict[int, int]:
    """The solid (Gmsh volume number) each face belongs to."""
    out: Dict[int, int] = {}
    for (elem, _side), face in zip(mesh.tri_elem, mesh.tri_face):
        if elem and face not in out:
            out[face] = mesh.tet_solid[elem - 1]
    return out


def _flat(tri: Sequence[int]) -> Tuple[Tuple[int, int, int], ...]:
    """A 6-node triangle as four flat ones through its mid-side nodes (they follow a curved face closely)."""
    a, b, c, ab, bc, ca = tri
    return ((a, ab, ca), (ab, b, bc), (ca, bc, c), (ab, bc, ca))


class _Surface:
    """The flat triangles of a face in a grid, to ask whether a point lies on the face."""

    def __init__(self, mesh: fem.Mesh, tris: Iterable[int], cell: float, tol: float) -> None:
        self.cell, self.tol = cell, tol
        self.tris: List[Tuple[Vec, Vec, Vec, Vec, float]] = []
        self.grid: Dict[Tuple[int, int, int], List[int]] = {}
        p = mesh.nodes
        for i in tris:
            for sub in _flat(mesh.tris[i]):
                a, b, c = p[sub[0]], p[sub[1]], p[sub[2]]
                n = fem._cross(fem._sub(b, a), fem._sub(c, a))
                length = fem.norm(n)
                if length <= 0:
                    continue
                k = len(self.tris)
                self.tris.append((a, b, c, (n[0] / length, n[1] / length, n[2] / length), length))
                lo = [int(math.floor((min(a[d], b[d], c[d]) - tol) / cell)) for d in range(3)]
                hi = [int(math.floor((max(a[d], b[d], c[d]) + tol) / cell)) for d in range(3)]
                for x in range(lo[0], hi[0] + 1):
                    for y in range(lo[1], hi[1] + 1):
                        for z in range(lo[2], hi[2] + 1):
                            self.grid.setdefault((x, y, z), []).append(k)

    def has(self, point: Sequence[float]) -> bool:
        key = tuple(int(math.floor(point[d] / self.cell)) for d in range(3))
        for k in self.grid.get(key, ()):  # type: ignore[arg-type]
            a, b, c, n, twice_area = self.tris[k]
            d = fem._sub(point, a)
            if abs(fem._dot(d, n)) > self.tol:
                continue
            # barycentric coordinates of the point's projection: each at least -margin
            wa = fem._dot(fem._cross(fem._sub(b, point), fem._sub(c, point)), n) / twice_area
            wb = fem._dot(fem._cross(fem._sub(c, point), fem._sub(a, point)), n) / twice_area
            if wa >= -INSIDE_MARGIN and wb >= -INSIDE_MARGIN and 1.0 - wa - wb >= -INSIDE_MARGIN:
                return True
        return False


def _covered_area(mesh: fem.Mesh, tris: Sequence[int], other: _Surface, seen: Dict[int, bool]) -> float:
    """The area of the triangles that lie on the other face with all six nodes."""
    total = 0.0
    for i in tris:
        on = True
        for n in mesh.tris[i]:
            hit = seen.get(n)
            if hit is None:
                hit = seen[n] = other.has(mesh.nodes[n])
            if not hit:
                on = False
                break
        if on:
            total += fem.tri_area_normal(mesh, mesh.tris[i])[0]
    return total


@dataclass
class Bond:
    slave: int  # face whose nodes are tied
    master: int  # to this face
    area: float  # mm^2 in contact (whole element faces, so a little less than the true area)


def touching_faces(mesh: fem.Mesh, size: float) -> List[Bond]:
    """The pairs of faces of different solids that lie on each other over an area (not just along an
    edge): the smaller face is the slave."""
    tol = TIE_TOLERANCE * size
    solid_of = face_solids(mesh)
    tris: Dict[int, List[int]] = {}
    for i, f in enumerate(mesh.tri_face):
        tris.setdefault(f, []).append(i)
    boxes: Dict[int, Tuple[List[float], List[float]]] = {}
    for f, idx in tris.items():
        pts = [mesh.nodes[n] for i in idx for n in mesh.tris[i]]
        boxes[f] = ([min(p[d] for p in pts) - tol for d in range(3)], [max(p[d] for p in pts) + tol for d in range(3)])
    surfaces: Dict[int, _Surface] = {}

    def surface(f: int) -> _Surface:
        if f not in surfaces:
            surfaces[f] = _Surface(mesh, tris[f], max(size, 1e-9), tol)
        return surfaces[f]

    stats = fem.face_stats(mesh)
    faces = sorted(f for f in tris if f in solid_of)
    bonds: List[Bond] = []
    for i, fa in enumerate(faces):
        lo_a, hi_a = boxes[fa]
        for fb in faces[i + 1:]:
            if solid_of[fa] == solid_of[fb]:
                continue
            lo_b, hi_b = boxes[fb]
            if any(lo_a[d] > hi_b[d] or lo_b[d] > hi_a[d] for d in range(3)):
                continue
            area = max(_covered_area(mesh, tris[fa], surface(fb), {}),
                       _covered_area(mesh, tris[fb], surface(fa), {}))
            if area <= 0:
                continue
            slave, master = (fa, fb) if stats[fa][0] <= stats[fb][0] else (fb, fa)
            bonds.append(Bond(slave, master, area))
    return bonds


def loose_solids(mesh: fem.Mesh, bonds: Sequence[Bond]) -> List[int]:
    """The solids that no bond connects to the first one (directly or through others)."""
    solid_of = face_solids(mesh)
    solids = sorted(set(mesh.tet_solid))
    linked: Dict[int, Set[int]] = {s: set() for s in solids}
    for b in bonds:
        sa, sb = solid_of[b.slave], solid_of[b.master]
        linked[sa].add(sb)
        linked[sb].add(sa)
    reached, todo = {solids[0]}, [solids[0]]
    while todo:
        for nxt in linked[todo.pop()]:
            if nxt not in reached:
                reached.add(nxt)
                todo.append(nxt)
    return [s for s in solids if s not in reached]


# ----------------------------------------------------------------------
# the solver input
# ----------------------------------------------------------------------

@dataclass
class Bodies:
    """What the solver input needs for an assembly: each solid's material (in the order of the solids'
    numbers in the mesh) and the bonds between them."""

    materials: List[fem.ElasticMaterial]
    bonds: List[Bond]
    tolerance: float  # mm

    def solids(self, mesh: fem.Mesh) -> List[int]:
        return sorted(set(mesh.tet_solid))

    def set_lines(self, mesh: fem.Mesh) -> List[str]:
        """An element set per solid (EB1, EB2, ...), and the bonded faces as surfaces with their ties."""
        out: List[str] = []
        for k, solid in enumerate(self.solids(mesh), 1):
            out.append("*ELSET, ELSET=EB%d" % k)
            elems = [i for i, s in enumerate(mesh.tet_solid, 1) if s == solid]
            for j in range(0, len(elems), 12):
                out.append(",".join(str(e) for e in elems[j:j + 12]) + ",")
        for k, bond in enumerate(self.bonds, 1):
            for name, face in (("TS%d" % k, bond.slave), ("TM%d" % k, bond.master)):
                out.append("*SURFACE, NAME=%s, TYPE=ELEMENT" % name)
                for i in mesh.face_tris([face]):
                    elem, side = mesh.tri_elem[i]
                    if elem:
                        out.append("%d,S%d" % (elem, side))
            # ADJUST=NO: the solver leaves the slave nodes where they are (moving them onto the master
            # face can turn thin elements inside out)
            out += ["*TIE, NAME=TIE%d, POSITION TOLERANCE=%s, ADJUST=NO" % (k, fem._fmt(self.tolerance)),
                    "TS%d,TM%d" % (k, k)]
        return out


def part_mesh(mesh: fem.Mesh, solid: int) -> fem.Mesh:
    """One solid of the mesh (sharing the node coordinates), for its loads and its results."""
    keep = [i for i, s in enumerate(mesh.tet_solid) if s == solid]
    number = {old + 1: new + 1 for new, old in enumerate(keep)}
    out = fem.Mesh(nodes=mesh.nodes, tets=[mesh.tets[i] for i in keep], volumes=1,
                   tet_solid=[solid] * len(keep))
    for tri, face, (elem, side) in zip(mesh.tris, mesh.tri_face, mesh.tri_elem):
        if elem in number:
            out.tris.append(tri)
            out.tri_face.append(face)
            out.tri_elem.append((number[elem], side))
    return out


# ----------------------------------------------------------------------
# results
# ----------------------------------------------------------------------

BONDED_PEAK = ("The highest stress is at a fixed or bonded face. An ideal clamp, and the edge where two bonded "
               "parts meet, make stress peaks that grow as the mesh gets finer (more so between different "
               "materials); the peak away from these faces (away_from_supports) is usually the better estimate, "
               "unless the real part has a sharp corner there.")


def _factor(summary: Dict[str, Any]) -> Optional[float]:
    return (summary.get("safety") or {}).get("safety_factor")


def _judged(summary: Dict[str, Any]) -> float:
    """The safety factor a part is ranked by: the one away from fixed and bonded faces where its peak is at one."""
    safety = summary.get("safety") or {}
    return safety.get("safety_factor_away_from_supports") or safety.get("safety_factor") or float("inf")


def summarize(sol: fem.Solution, names: Sequence[str], materials: Sequence[fem.ElasticMaterial],
              fixed_faces: Sequence[int], applied: Sequence[float], size: float, diagonal: float,
              min_dimension: float, scale: Optional[float] = None, report_faces: Sequence[int] = (),
              nonlinear: bool = False, bonded_faces: Sequence[int] = ()) -> Dict[str, Any]:
    """The static result of an assembly. Every part is judged against its own material; the summary's
    stress and safety factor are those of the part with the lowest safety factor (``governing_part``),
    its displacement the largest of all parts, and ``parts`` lists each part's own peak and factor.
    Bonded faces count like fixed ones where a peak is judged (``away_from_supports``)."""
    mesh = sol.mesh
    per_part: List[Dict[str, Any]] = []
    for solid, name, material in zip(sorted(set(mesh.tet_solid)), names, materials):
        sub = part_mesh(mesh, solid)
        nodes = set(sub.used_nodes())
        own = set(sub.tri_face)
        part = fem.Solution(sub, {n: u for n, u in sol.displacement.items() if n in nodes},
                            {n: s for n, s in sol.stress.items() if n in nodes},
                            {n: v for n, v in sol.von_mises.items() if n in nodes}, None)
        # a bonded face is like a clamp for the stress: its edge makes a peak that depends on the mesh
        held = [f for f in list(fixed_faces) + list(bonded_faces) if f in own]
        s = fem.summarize(part, material, held, [0.0, 0.0, 0.0], size, diagonal,
                          min_dimension, report_faces=[f for f in report_faces if f in own], nonlinear=nonlinear)
        s["object"], s["material"] = name, material.name
        if s.get("warnings"):
            s["warnings"] = [BONDED_PEAK if w.startswith("The highest stress is at a fixed face") else w
                             for w in s["warnings"]]
        per_part.append(s)
    rated = [s for s in per_part if _factor(s) is not None]
    governing = min(rated, key=_judged) if rated else max(  # type: ignore[arg-type]
        per_part, key=lambda s: s["stress"]["max_von_mises_mpa"])
    moves = max(per_part, key=lambda s: s["displacement"]["max_displacement_mm"])
    out: Dict[str, Any] = {"stress": dict(governing["stress"], part=governing["object"]),
                           "displacement": dict(moves["displacement"], part=moves["object"]),
                           "safety": dict(governing["safety"], governing_part=governing["object"])}
    rows = []
    for s in per_part:
        row: Dict[str, Any] = {"object": s["object"], "material": s["material"],
                               "max_von_mises_mpa": s["stress"]["max_von_mises_mpa"]}
        for key in ("faces", "nearest_faces", "location_mm"):
            if key in s["stress"]:
                row[key] = s["stress"][key]
        if s["stress"].get("at_support"):
            row["at_support"] = True
            away = s["stress"].get("away_from_supports")
            if away:
                row["away_from_supports_mpa"] = away["max_von_mises_mpa"]
        row["safety_factor"] = _factor(s)
        if "safety_factor_away_from_supports" in s["safety"]:
            row["safety_factor_away_from_supports"] = s["safety"]["safety_factor_away_from_supports"]
        row["max_displacement_mm"] = s["displacement"]["max_displacement_mm"]
        rows.append(row)
    out["parts"] = rows
    faces = [row for s in per_part for row in s.get("faces") or []]
    if faces:
        out["faces"] = faces
    warnings = list(governing.get("warnings") or [])
    for s in per_part:
        for w in s.get("warnings") or []:
            if w.startswith("The part deflects") and w not in warnings:
                warnings.append(w)
    if sol.reaction is not None:
        total = max(fem.norm(applied), scale or 0.0)
        out["reaction_force_n"] = [fem.sig(c) for c in sol.reaction]
        out["applied_force_n"] = [fem.sig(c) for c in applied]
        if total > 0:
            err = fem.norm([sol.reaction[k] + applied[k] for k in range(3)]) / total * 100.0
            out["equilibrium_error_percent"] = fem.sig(err, 2)
            if err > 1.0:
                warnings.append("The support reaction does not balance the applied loads (%.1f %% off)." % err)
    if warnings:
        out["warnings"] = warnings
    return out
