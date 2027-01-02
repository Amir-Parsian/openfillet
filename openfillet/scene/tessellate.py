"""Build a :class:`~openfillet.scene.model.Scene` from the active FreeCAD document.

The scene holds the same objects that model downloads export
(:func:`~openfillet.tools.io_tools.exportable_objects`), with global placements
applied. Assemblies and App::Part containers are shown part by part, so that a
pick names the part (``Bearing_1: Face3``) that the tools can use. Each shape is first meshed as a whole with ``MeshPart`` (fast, and the
edges of neighbouring faces get the same points), then read face by face so
that every triangle range maps back to a ``FaceN`` name.

The tolerance follows each object's size (a fraction of its bounding-box
diagonal). When the model would exceed the triangle limit, it is tessellated
again with a coarser tolerance and the scene says so.

Each geometry is meshed once, in its own coordinates, and shared by all the links that
show it (:class:`~openfillet.scene.shapes.ShapeCache`). See ``shapes.py`` for how a geometry is known again.

Scenes are cached in ``ctx.state`` and rebuilt only when an object's shape,
placement, colour or appearance changes, or the document's environment; unchanged
objects are taken over as they are.
"""

from __future__ import annotations

import hashlib
import math
from typing import Any, Dict, List, Optional, Tuple

from ..tools.fc import document_placement, placed_shape
from ..tools.registry import ToolError
from .appearance import object_appearance, object_surface
from .environment import stored as stored_environment
from .shapes import ShapeCache, shape_cache
from .model import Geometry, Matrix, PlacedObject, Scene, SceneObject

DEFAULT_MAX_TRIANGLES = 2000000
RELATIVE_DEFLECTION = 0.001  # linear deflection as a fraction of the object's bounding-box diagonal
ANGULAR_DEFLECTION = 0.5  # radians (FreeCAD's own default is 28.5 degrees)
MAX_EDGE_POINTS = 2000000
COARSER = 4.0  # tolerance factor per retry
MAX_RETRIES = 5

_CACHE = "scene_cache"


class _TooManyTriangles(Exception):
    pass


def scene_objects(ctx: Any) -> List[Any]:
    from ..tools.io_tools import exportable_objects

    out: List[Any] = []
    for obj in exportable_objects(ctx, mesh_format=True):
        out.extend(_parts_of(obj))
    return out + _board_plates(ctx, out)


def _board_plates(ctx: Any, shown: List[Any]) -> List[Any]:
    """The plates under the board layouts that are shown (explode_assembly layout="board"): not part of
    the model, so not among the exportable objects, but drawn with it."""
    if not shown:
        return []
    doc = ctx.active_doc()
    out = []
    for obj in doc.Objects:
        name = getattr(obj, "BoardFor", "")
        layout = doc.getObject(name) if name else None
        if layout is not None and getattr(obj, "Visibility", True) and getattr(layout, "Visibility", True):
            out.append(obj)
    return out


def _parts_of(obj: Any) -> List[Any]:
    """The visible parts of an assembly or App::Part container (recursively); other objects as they are.
    A link to a container stays one object: its parts are reached through it, not by name."""
    from ..tools import assembly_api

    if not assembly_api.is_container(obj):
        return [obj]
    out: List[Any] = []
    for part in assembly_api.components(obj):
        if getattr(part, "Visibility", True):
            out.extend(_parts_of(part))
    return out


def _is_mesh(obj: Any) -> bool:
    return obj.TypeId.startswith("Mesh::")


def _hash(*parts: Any) -> str:
    return hashlib.sha1("\x1f".join(str(p) for p in parts).encode("utf-8", "replace")).hexdigest()[:16]


def _placement_key(obj: Any) -> Tuple[float, ...]:
    try:
        return tuple(round(v, 9) for v in document_placement(obj).toMatrix().A)
    except Exception:
        return ()


def geometry_key(obj: Any, exact: bool = True) -> str:
    """Changes when the object's geometry or global placement changes (cheap: no tessellation).

    ``Shape.hashCode()`` alone is not enough: a recomputed shape can get the address, and so
    the hash, of the shape it replaced. The vertex coordinates, element counts and area catch
    real changes. With ``exact`` False the hash is left out, so the key survives a recompute that
    rebuilds the same shape (a property change on a Part::Feature gives it a new hash).
    """
    if _is_mesh(obj):
        try:
            m = obj.Mesh
            geom: Any = (m.CountPoints, m.CountFacets, repr(m.BoundBox), repr(m.Placement), round(m.Area, 6))
        except Exception:
            geom = "?"
    else:
        try:
            shape = obj.Shape
            vertices = hashlib.sha1(repr([(round(v.X, 7), round(v.Y, 7), round(v.Z, 7))
                                          for v in shape.Vertexes]).encode("ascii")).hexdigest()
            faces = len(shape.Faces)
            area = round(shape.Area, 6) if faces <= 5000 else None
            geom = (shape.hashCode() if exact else 0, faces, len(shape.Edges), vertices, repr(shape.BoundBox), area)
        except Exception:
            geom = "?"
    return _hash(obj.Name, obj.TypeId, geom, _placement_key(obj))


class _Meshed:
    """One geometry of the document and its triangles at the tolerances asked for so far."""

    def __init__(self, shape: Any) -> None:
        self.shape = shape  # kept: isPartner needs it
        self.ready: Dict[float, Geometry] = {}  # coarseness -> triangles
        self.counts: Dict[float, int] = {}
        self.waiting: Optional[Tuple[float, Any, float]] = None  # (coarseness, meshed copy, tolerance) not read yet
        self.error = ""
        self.empty = False

    def count(self, coarseness: float) -> int:
        """Mesh the geometry (if that was not done yet) and say how many triangles it has."""
        if coarseness not in self.counts:
            shape, tol, n = _premesh(self.shape, coarseness)
            self.counts[coarseness] = n
            self.empty = shape is None
            self.waiting = (coarseness, shape, tol)
        return self.counts[coarseness]

    def geometry(self, coarseness: float, edge_budget: List[int]) -> Geometry:
        """The triangles as Python arrays."""
        found = self.ready.get(coarseness)
        if found is None:
            if self.waiting is None or self.waiting[0] != coarseness:
                shape, tol, _ = _premesh(self.shape, coarseness)
            else:
                _, shape, tol = self.waiting
            found = Geometry()
            _read_shape(shape, tol, found, edge_budget)
            self.ready[coarseness] = found.seal()
            self.waiting = None
        return found


def _matrix(placement: Any) -> Optional[Matrix]:
    """A placement as the 12 numbers of :class:`PlacedObject` (None: nothing moves)."""
    m = tuple(round(v, 12) + 0.0 for v in placement.toMatrix().A[:12])
    return None if m == (1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0) else m


class _Item:
    """An object to show: what it looks like and, for a shape, its geometry and where it is."""

    def __init__(self, obj: Any, index: int, cache: ShapeCache) -> None:
        self.obj = obj
        self.color, self.opacity = object_appearance(obj, index)
        self.surface = object_surface(obj, self.color)
        self.meshed: Optional[_Meshed] = None
        self.matrix: Optional[Matrix] = None
        self.mesh_key = ""
        self.error = ""
        if _is_mesh(obj):
            self.mesh_key = geometry_key(obj)
            return
        try:
            shape, placement = placed_shape(obj)
            if not shape.isNull():
                self.meshed = cache.find(obj, shape)
                self.matrix = _matrix(placement)
        except Exception as exc:
            self.error = "cannot tessellate: %s" % exc

    def key(self, geometry: str) -> str:
        """Changes when anything shown about the object changes."""
        o = self.obj
        return _hash(geometry, o.Name, o.TypeId, self.matrix, o.Label, self.color, self.opacity, self.surface.key())


def _scene_key(scene: Scene, environment: Any) -> str:
    return _hash(scene.max_triangles, scene.coarseness, environment.key(), *([o.key for o in scene.objects] + [
        sorted(s.items()) for s in scene.skipped]))


def get_scene(ctx: Any, max_triangles: int = DEFAULT_MAX_TRIANGLES) -> Scene:
    """The current scene; what has not changed since the last one is taken over. Runs on the FreeCAD thread."""
    doc = ctx.active_doc()  # ToolError when there is no document
    environment = stored_environment(doc, ctx.state)
    cache: Dict[int, Scene] = ctx.state.setdefault(_CACHE, {})
    cached = cache.get(max_triangles)
    scene = build_scene(scene_objects(ctx), max_triangles, cached, shape_cache(ctx, "scene_geometry", _Meshed))
    scene.environment = environment
    scene.key = _scene_key(scene, environment)
    if cached is not None and cached.key == scene.key:
        return cached
    cache[max_triangles] = scene
    return scene


def build_scene(objs: List[Any], max_triangles: int = DEFAULT_MAX_TRIANGLES, previous: Optional[Scene] = None,
                geometries: Optional[ShapeCache] = None) -> Scene:
    geometries = geometries if geometries is not None else ShapeCache(_Meshed)
    geometries.start()
    items = [_Item(o, i, geometries) for i, o in enumerate(objs)]
    geometries.finish()
    coarseness = 1.0
    for attempt in range(MAX_RETRIES + 1):
        try:
            scene = _build(items, coarseness, max_triangles, previous, last=attempt == MAX_RETRIES)
        except _TooManyTriangles:
            coarseness *= COARSER
            continue
        scene.max_triangles = max_triangles
        return scene
    raise AssertionError("unreachable")  # pragma: no cover


def _build(items: List[_Item], coarseness: float, max_triangles: int, previous: Optional[Scene], last: bool) -> Scene:
    old = {o.name: o for o in previous.objects} if previous is not None else {}
    scene = Scene(coarseness=coarseness)
    # First pass: mesh every shape and count triangles before any (slow) conversion to Python lists.
    shown: List[_Item] = []
    total = 0
    for item in items:
        obj, meshed = item.obj, item.meshed
        if item.error:
            scene.skipped.append(_skip(obj, item.error))
            continue
        if item.mesh_key:
            try:
                count = int(obj.Mesh.CountFacets)
            except Exception as exc:
                scene.skipped.append(_skip(obj, "cannot read the mesh: %s" % exc))
                continue
        elif meshed is None:
            continue
        else:
            if not meshed.error:
                try:
                    count = meshed.count(coarseness)
                except Exception as exc:
                    meshed.error = "cannot tessellate: %s" % exc
            if meshed.error:
                scene.skipped.append(_skip(obj, meshed.error))
                continue
            if meshed.empty:
                continue
        if total + count > max_triangles:
            if not last and (meshed is not None or any(i.meshed is not None for i in shown)):
                raise _TooManyTriangles()
            scene.skipped.append(_skip(obj, "too many triangles (%d; the limit is %d)" % (count, max_triangles)))
            continue
        total += count
        shown.append(item)

    edge_budget = [MAX_EDGE_POINTS]
    for item in shown:
        obj, meshed = item.obj, item.meshed
        before = old.get(obj.Name)
        try:
            if meshed is None:
                so = _mesh_object(item, before)
            else:
                geometry = meshed.geometry(coarseness, edge_budget)
                key = item.key(geometry.key)
                if before is not None and before.key == key:
                    so = before
                else:
                    so = PlacedObject(obj.Name, obj.Label, obj.TypeId, geometry, item.matrix, item.color, item.opacity,
                                      key, item.surface)
                    if before is not None:
                        so.take_over(before)
        except Exception as exc:
            scene.skipped.append(_skip(obj, "cannot tessellate: %s" % exc))
            continue
        scene.objects.append(so)
    return scene


def _mesh_object(item: _Item, before: Optional[SceneObject]) -> SceneObject:
    obj, gkey = item.obj, item.mesh_key
    key = item.key(gkey)
    if before is not None and before.key == key:
        return before
    so = SceneObject(obj.Name, obj.Label, obj.TypeId, "mesh", item.color, item.opacity, geometry_key=gkey, key=key,
                     surface=item.surface)
    if before is not None and before.geometry_key == gkey:  # only its look changed
        so.positions, so.indices, so.box = before.positions, before.indices, before.box
    else:
        _read_mesh(obj, so)
    return so


def _skip(obj: Any, reason: str) -> Dict[str, str]:
    return {"name": obj.Name, "label": obj.Label, "reason": reason}


def _premesh(source: Any, coarseness: float) -> Tuple[Any, float, int]:
    """A meshed copy of a shape in its own coordinates (without the placement it is shown at); returns
    (shape, tolerance, triangles). A copy, because meshing a shape changes the bounding box FreeCAD
    reports for it, and with it what the document says about its objects."""
    if not source.Faces:
        return None, 0.0, 0
    shape = source.copy()
    shape.Placement = type(shape.Placement)()
    diag = shape.BoundBox.DiagonalLength
    tol = max(diag * RELATIVE_DEFLECTION * coarseness, 1e-6)
    try:
        import MeshPart  # type: ignore

        mesh = MeshPart.meshFromShape(Shape=shape, LinearDeflection=tol, AngularDeflection=ANGULAR_DEFLECTION,
                                      Relative=False)
        count = int(mesh.CountFacets)
    except ImportError:  # pragma: no cover - MeshPart ships with FreeCAD
        count = len(shape.tessellate(tol)[1])
    return shape, tol, count


def _read_shape(shape: Any, tol: float, so: Geometry, edge_budget: List[int]) -> None:
    positions, indices = so.positions, so.indices
    face_tris, face_verts = so.face_tris, so.face_verts
    face_tris.append(0)
    face_verts.append(0)
    for face in shape.Faces:
        try:
            pts, tris = face.tessellate(tol)  # reuses the triangulation made by _premesh
        except Exception:
            pts, tris = [], []
        base = len(positions) // 3
        positions.extend([c for p in pts for c in (p.x, p.y, p.z)])
        if base:
            indices.extend([i + base for t in tris for i in t])
        else:
            indices.extend([i for t in tris for i in t])
        face_tris.append(len(indices) // 3)
        face_verts.append(len(positions) // 3)
    try:
        so.closed = bool(shape.Solids) and len(shape.Faces) == sum(len(s.Faces) for s in shape.Solids) and all(
            sh.isClosed() for sh in shape.Shells)
    except Exception:
        so.closed = False

    edge_positions, edge_verts = so.edge_positions, so.edge_verts
    edge_verts.append(0)
    for edge in shape.Edges:
        pts: List[Any] = []
        if edge_budget[0] > 0:
            try:
                if not getattr(edge, "Degenerated", False):
                    pts = edge.discretize(Deflection=tol)
            except Exception:
                pts = []
            if len(pts) > edge_budget[0]:
                pts = []
            edge_budget[0] -= len(pts)
        edge_positions.extend([c for p in pts for c in (p.x, p.y, p.z)])
        edge_verts.append(len(edge_positions) // 3)


def _read_mesh(obj: Any, so: SceneObject) -> None:
    points, facets = obj.Mesh.Topology  # already in global coordinates
    so.positions.extend([c for p in points for c in (p.x, p.y, p.z)])
    so.indices.extend([i for f in facets for i in f])


def element_counts(obj: Any) -> Dict[str, int]:
    """How many faces, edges and vertices the object's shape has (for checking selections)."""
    shape = getattr(obj, "Shape", None)
    if shape is None or _is_mesh(obj):
        return {"Face": 0, "Edge": 0, "Vertex": 0}
    try:
        return {"Face": len(shape.Faces), "Edge": len(shape.Edges), "Vertex": len(shape.Vertexes)}
    except Exception:
        return {"Face": 0, "Edge": 0, "Vertex": 0}


def require_scene(ctx: Any, max_triangles: int = DEFAULT_MAX_TRIANGLES) -> Scene:
    """Like :func:`get_scene`, but a ToolError when there is nothing to show."""
    scene = get_scene(ctx, max_triangles)
    if not scene.objects:
        if scene.skipped:
            raise ToolError("nothing could be rendered: %s" % "; ".join(
                "%s: %s" % (s["label"], s["reason"]) for s in scene.skipped[:5]))
        raise ToolError("the model is empty: there are no visible solids, surfaces or meshes to show")
    return scene


def quality_note(scene: Scene) -> str:
    if not scene.coarsened:
        return ""
    return "The model has more than %d triangles at normal quality, so it is shown %dx coarser." % (
        scene.max_triangles, int(math.ceil(scene.coarseness)))
