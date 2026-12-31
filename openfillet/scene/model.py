"""Scene data: per-object triangles that keep the FreeCAD face and edge names.

Every face of a shape is tessellated on its own and its triangles are stored
together, so ``Face<i+1>`` is the triangle range ``face_tris[i]:face_tris[i+1]``
(and the vertex range ``face_verts[i]:face_verts[i+1]``). Edges are polylines:
``Edge<i+1>`` is the point range ``edge_verts[i]:edge_verts[i+1]`` of
``edge_positions``. Mesh objects have triangles only, without names.

All coordinates are global (placements applied), in millimetres.
"""

from __future__ import annotations

import base64
import math
import sys
from array import array
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

PAYLOAD_VERSION = 1

# 32-bit unsigned integers: 'I' everywhere that matters, 'L' as a fallback
U32 = "I" if array("I").itemsize == 4 else "L"

Bounds = Tuple[float, float, float, float, float, float]  # xmin, ymin, zmin, xmax, ymax, zmax


def _f32() -> array:
    return array("f")


def _u32() -> array:
    return array(U32)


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
            "positions": b64(self.positions),
            "indices": b64(self.indices),
            "face_tris": b64(self.face_tris),
            "face_verts": b64(self.face_verts),
            "edge_positions": b64(self.edge_positions),
            "edge_verts": b64(self.edge_verts),
        }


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

    def payload(self) -> Dict[str, Any]:
        """The scene as JSON for the browser: typed arrays as little-endian base64 strings."""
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
        }


def b64(values: array) -> str:
    """A typed array as base64 of its little-endian bytes."""
    if sys.byteorder == "big":  # pragma: no cover - no big-endian CI
        values = array(values.typecode, values)
        values.byteswap()
    return base64.b64encode(values.tobytes()).decode("ascii")
