"""Scene data: per-object triangles that keep the FreeCAD face and edge names.

Every face of a shape is tessellated on its own and its triangles are stored
together, so ``Face<i+1>`` is the triangle range ``face_tris[i]:face_tris[i+1]``
(and the vertex range ``face_verts[i]:face_verts[i+1]``). Edges are polylines:
``Edge<i+1>`` is the point range ``edge_verts[i]:edge_verts[i+1]`` of
``edge_positions``. Mesh objects have triangles only, without names.

All coordinates are global (placements applied), in millimetres.

Parts that are used several times (links to one source) are :class:`PlacedObject`: they share one
:class:`Geometry` in the part's own coordinates and differ in a matrix. Their ``positions`` are worked
out when something asks for them; the browser gets the geometry once and the matrices.
"""

from __future__ import annotations

import base64
import hashlib
import math
import sys
from array import array
from dataclasses import dataclass, field
from typing import Any, Collection, Dict, List, Optional, Tuple

PAYLOAD_VERSION = 2

# 32-bit unsigned integers: 'I' everywhere that matters, 'L' as a fallback
U32 = "I" if array("I").itemsize == 4 else "L"

Bounds = Tuple[float, float, float, float, float, float]  # xmin, ymin, zmin, xmax, ymax, zmax


def _f32() -> array:
    return array("f")


def _u32() -> array:
    return array(U32)


Matrix = Tuple[float, ...]  # a rigid motion: 12 numbers, the rows of its rotation each with its shift


@dataclass
class Geometry:
    """Triangles and edges in a part's own coordinates, shared by every object that shows the part."""

    key: str = ""  # a hash of everything below
    kind: str = "shape"
    closed: bool = False
    positions: array = field(default_factory=_f32)
    indices: array = field(default_factory=_u32)
    face_tris: array = field(default_factory=_u32)
    face_verts: array = field(default_factory=_u32)
    edge_positions: array = field(default_factory=_f32)
    edge_verts: array = field(default_factory=_u32)

    def seal(self) -> "Geometry":
        """Set the key, once the arrays are filled."""
        h = hashlib.sha1(("%s %s" % (self.kind, self.closed)).encode("ascii"))
        for a in (self.positions, self.indices, self.face_tris, self.face_verts, self.edge_positions, self.edge_verts):
            h.update(b"|%d|" % len(a))
            h.update(a.tobytes())
        self.key = h.hexdigest()[:16]
        return self


@dataclass
class SceneObject:
    name: str  # internal FreeCAD name: what selections and tools refer to
    label: str
    type: str
    kind: str = "shape"  # "shape" (named faces and edges) or "mesh"
    color: Tuple[float, float, float] = (0.8, 0.8, 0.8)
    opacity: float = 1.0
    closed: bool = False  # a closed solid, so faces turned away from the camera are hidden
    geometry_key: str = ""  # changes when the geometry (or its placement) changes
    key: str = ""  # changes when anything shown about the object changes
    positions: array = field(default_factory=_f32)  # x, y, z per vertex
    indices: array = field(default_factory=_u32)  # 3 vertex indices per triangle
    face_tris: array = field(default_factory=_u32)  # n_faces + 1 triangle offsets
    face_verts: array = field(default_factory=_u32)  # n_faces + 1 vertex offsets
    edge_positions: array = field(default_factory=_f32)  # x, y, z per polyline point
    edge_verts: array = field(default_factory=_u32)  # n_edges + 1 point offsets
    # Optional per-triangle colours (result plots): the triangle's index into ``color_table``.
    # Only the server's renderer uses them; they are not part of the browser payload.
    tri_color: Optional[array] = None
    color_table: Optional[List[Tuple[float, float, float]]] = None
    # The appearance to draw the object with (``appearance_library.Surface``); None is the plain look.
    surface: Any = None
    box: Optional[Bounds] = None  # bounds(), once worked out (the geometry does not change afterwards)

    @property
    def triangles(self) -> int:
        return len(self.indices) // 3

    @property
    def faces(self) -> int:
        return max(0, len(self.face_tris) - 1)

    @property
    def edges(self) -> int:
        return max(0, len(self.edge_verts) - 1)

    def bounds(self) -> Optional[Bounds]:
        if self.box is not None:
            return self.box
        pts = [a for a in (self.positions, self.edge_positions) if len(a)]
        if not pts:
            return None
        lo = [min(min(a[i::3]) for a in pts) for i in range(3)]
        hi = [max(max(a[i::3]) for a in pts) for i in range(3)]
        self.box = (lo[0], lo[1], lo[2], hi[0], hi[1], hi[2])
        return self.box

    def payload(self) -> Dict[str, Any]:
        out = self._payload()
        if self.surface is not None:
            # with where its pattern sits: around the middle of the object, along ``axis``
            box = self.bounds() or (0.0,) * 6
            out["surface"] = self.surface.payload((box[3] - box[0], box[4] - box[1], box[5] - box[2]))
            out["surface"]["origin"] = [round((box[i] + box[i + 3]) / 2.0, 4) for i in range(3)]
        return out

    def _payload(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "label": self.label,
            "type": self.type,
            "kind": self.kind,
            "color": [round(c, 4) for c in self.color],
            "opacity": round(self.opacity, 3),
            "closed": self.closed,  # a closed solid: the 3D view caps its section cut
            "key": self.key,
            "faces": self.faces,
            "edges": self.edges,
            "triangles": self.triangles,
            "geometry": self.mesh_key(),  # which of the scene's geometries
            "matrix": list(self.matrix) if self.matrix is not None else None,  # where it is (None: as it is)
        }

    @property
    def matrix(self) -> Optional[Matrix]:
        return None  # the coordinates are global

    def mesh_key(self) -> str:
        return "%s/%s" % (self.name, self.geometry_key or self.key)

    def mesh_payload(self) -> Dict[str, Any]:
        """The triangles and edges for the browser."""
        return _mesh_payload(self)


def _mesh_payload(g: Any) -> Dict[str, Any]:
    return {name: b64(getattr(g, name)) for name in ("positions", "indices", "face_tris", "face_verts",
                                                     "edge_positions", "edge_verts")}


class PlacedObject(SceneObject):
    """An object that shows a shared geometry, moved by ``matrix``."""

    def __init__(self, name: str, label: str, type: str, geometry: Geometry, matrix: Optional[Matrix] = None,
                 color: Tuple[float, float, float] = (0.8, 0.8, 0.8), opacity: float = 1.0, key: str = "",
                 surface: Any = None) -> None:
        self.geometry, self._matrix = geometry, matrix
        self._positions: Optional[array] = None
        self._edge_positions: Optional[array] = None
        super().__init__(name, label, type, geometry.kind, color, opacity, geometry.closed, geometry.key, key,
                         geometry.positions, geometry.indices, geometry.face_tris, geometry.face_verts,
                         geometry.edge_positions, geometry.edge_verts, surface=surface)

    def take_over(self, other: SceneObject) -> None:
        """Keep what was worked out for ``other`` if it is the same geometry in the same place."""
        if isinstance(other, PlacedObject) and other.geometry is self.geometry and other._matrix == self._matrix:
            self._positions, self._edge_positions, self.box = other._positions, other._edge_positions, other.box

    @property
    def matrix(self) -> Optional[Matrix]:
        return self._matrix

    @property  # type: ignore[override]
    def positions(self) -> array:
        if self._matrix is None:
            return self.geometry.positions
        if self._positions is None:
            self._positions = moved(self.geometry.positions, self._matrix)
        return self._positions

    @positions.setter
    def positions(self, _: array) -> None:
        pass  # (the dataclass's __init__ sets every field)

    @property  # type: ignore[override]
    def edge_positions(self) -> array:
        if self._matrix is None:
            return self.geometry.edge_positions
        if self._edge_positions is None:
            self._edge_positions = moved(self.geometry.edge_positions, self._matrix)
        return self._edge_positions

    @edge_positions.setter
    def edge_positions(self, _: array) -> None:
        pass

    def bounds(self) -> Optional[Bounds]:
        """The box of the moved points, without keeping them."""
        if self.box is None and self._matrix is not None:
            g, m = self.geometry, self._matrix
            pts = [a for a in (g.positions, g.edge_positions) if len(a)]
            if not pts:
                return None
            lo, hi = [], []
            for i in (0, 4, 8):
                rows = [_row(a, m, i) for a in pts]
                lo.append(min(min(r) for r in rows))
                hi.append(max(max(r) for r in rows))
            self.box = (lo[0], lo[1], lo[2], hi[0], hi[1], hi[2])
        return super().bounds()

    def mesh_key(self) -> str:
        return self.geometry.key

    def mesh_payload(self) -> Dict[str, Any]:
        return _mesh_payload(self.geometry)


def _row(points: array, m: Matrix, i: int) -> List[float]:
    a, b, c, d = m[i:i + 4]
    return [a * x + b * y + c * z + d for x, y, z in zip(points[0::3], points[1::3], points[2::3])]


def moved(points: array, m: Matrix) -> array:
    """The points (x, y, z, x, y, z, ...) moved by a matrix."""
    out = array("f", bytes(4 * len(points)))
    for k in range(3):
        out[k::3] = array("f", _row(points, m, 4 * k))
    return out


@dataclass
class Scene:
    objects: List[SceneObject] = field(default_factory=list)
    key: str = ""
    # 1 is the normal quality; larger values mean a coarser tessellation was needed to stay
    # under the triangle limit.
    coarseness: float = 1.0
    max_triangles: int = 0
    skipped: List[Dict[str, str]] = field(default_factory=list)  # {"name", "label", "reason"}
    # Where the model stands (``environment.Environment``): backdrop, lights and floor. None is the plain view.
    environment: Any = None

    @property
    def triangles(self) -> int:
        return sum(o.triangles for o in self.objects)

    @property
    def coarsened(self) -> bool:
        return self.coarseness > 1.0

    def bounds(self) -> Optional[Bounds]:
        boxes = [b for b in (o.bounds() for o in self.objects) if b is not None]
        if not boxes:
            return None
        return (min(b[0] for b in boxes), min(b[1] for b in boxes), min(b[2] for b in boxes),
                max(b[3] for b in boxes), max(b[4] for b in boxes), max(b[5] for b in boxes))

    def object(self, name: str) -> Optional[SceneObject]:
        for o in self.objects:
            if o.name == name:
                return o
        return None

    def payload(self, known: Collection[str] = ()) -> Dict[str, Any]:
        """The scene as JSON for the browser: typed arrays as little-endian base64 strings, each geometry
        once, however many objects show it. Those in ``known`` (keys) are left out: the browser has them."""
        geometries: Dict[str, Any] = {}
        for o in self.objects:
            key = o.mesh_key()
            if key not in geometries and key not in known:
                geometries[key] = o.mesh_payload()
        bounds = self.bounds()
        size = math.sqrt(sum((bounds[i + 3] - bounds[i]) ** 2 for i in range(3))) if bounds else 0.0
        return {
            "version": PAYLOAD_VERSION,
            "environment": self.environment.payload(size) if self.environment is not None else None,
            "key": self.key,
            "bounds": [round(v, 6) for v in bounds] if bounds else None,
            "triangles": self.triangles,
            "max_triangles": self.max_triangles,
            "coarsened": self.coarsened,
            "coarseness": self.coarseness,
            "skipped": list(self.skipped),
            "objects": [o.payload() for o in self.objects],
            "geometries": geometries,
        }


def b64(values: array) -> str:
    """A typed array as base64 of its little-endian bytes."""
    if sys.byteorder == "big":  # pragma: no cover - no big-endian CI
        values = array(values.typecode, values)
        values.byteswap()
    return base64.b64encode(values.tobytes()).decode("ascii")
