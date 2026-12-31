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

Scenes are cached in ``ctx.state`` and rebuilt only when an object's shape,
placement, colour or appearance changes, or the document's environment; unchanged
objects keep their triangles.
"""

from __future__ import annotations

import hashlib
import math
from typing import Any, Dict, List, Optional, Tuple

from ..tools.fc import document_placement, document_shape
from ..tools.registry import ToolError
from .appearance import object_appearance, object_surface
from .appearance_library import Surface
from .environment import stored as stored_environment
from .model import Scene, SceneObject

# (geometry key, object key, colour, opacity, surface)
Keys = Tuple[str, str, Tuple[float, float, float], float, Surface]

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


def _keys(objs: List[Any]) -> List[Keys]:
    out = []
    for i, o in enumerate(objs):
        gkey = geometry_key(o)
        color, opacity = object_appearance(o, i)
        surface = object_surface(o, color)
        out.append((gkey, _hash(gkey, o.Label, color, opacity, surface.key()), color, opacity, surface))
    return out


def get_scene(ctx: Any, max_triangles: int = DEFAULT_MAX_TRIANGLES) -> Scene:
    """The current scene, from the cache when nothing shown has changed. Runs on the FreeCAD thread."""
    doc = ctx.active_doc()  # ToolError when there is no document
    objs = scene_objects(ctx)
    keys = _keys(objs)
    environment = stored_environment(doc, ctx.state)
    key = _hash(max_triangles, environment.key(), *[k[1] for k in keys])
    cache: Dict[int, Scene] = ctx.state.setdefault(_CACHE, {})
    cached = cache.get(max_triangles)
    if cached is not None and cached.key == key:
        return cached
    scene = build_scene(objs, keys, max_triangles, previous=cached)
    scene.environment = environment
    scene.key = key
    cache[max_triangles] = scene
    return scene


def build_scene(objs: List[Any], keys: Optional[List[Keys]] = None,
                max_triangles: int = DEFAULT_MAX_TRIANGLES, previous: Optional[Scene] = None) -> Scene:
    keys = keys if keys is not None else _keys(objs)
    coarseness = 1.0
    for attempt in range(MAX_RETRIES + 1):
        reuse = previous if previous is not None and previous.coarseness == coarseness else None
        try:
            scene = _build(objs, keys, coarseness, max_triangles, reuse, last=attempt == MAX_RETRIES)
        except _TooManyTriangles:
            coarseness *= COARSER
            continue
        scene.max_triangles = max_triangles
        return scene
    raise AssertionError("unreachable")  # pragma: no cover


def _build(objs: List[Any], keys: List[Keys], coarseness: float,
           max_triangles: int, previous: Optional[Scene], last: bool) -> Scene:
    reusable = {o.geometry_key: o for o in previous.objects} if previous is not None else {}
    scene = Scene(coarseness=coarseness)
    # First pass: mesh every shape and count triangles before any (slow) conversion to Python lists.
    prepared: List[Tuple[Any, Any, Any, Any, float]] = []  # (obj, keys, reusable SceneObject, shape, tolerance)
    total = 0
    for obj, okeys in zip(objs, keys):
        gkey = okeys[0]
        ready = reusable.get(gkey)
        shape = None
        tol = 0.0
        if ready is not None:
            count = ready.triangles
        elif _is_mesh(obj):
            try:
                count = int(obj.Mesh.CountFacets)
            except Exception as exc:
                scene.skipped.append(_skip(obj, "cannot read the mesh: %s" % exc))
                continue
        else:
            try:
                shape, tol, count = _premesh(obj, coarseness)
            except Exception as exc:
                scene.skipped.append(_skip(obj, "cannot tessellate: %s" % exc))
                continue
            if shape is None:
                continue
        if total + count > max_triangles:
            if not last and (shape is not None or ready is not None and ready.kind == "shape"):
                raise _TooManyTriangles()
            scene.skipped.append(_skip(obj, "too many triangles (%d; the limit is %d)" % (count, max_triangles)))
            continue
        total += count
        prepared.append((obj, okeys, ready, shape, tol))

    edge_budget = [MAX_EDGE_POINTS]
    for obj, (gkey, okey, color, opacity, surface), ready, shape, tol in prepared:
        if ready is not None:
            so = SceneObject(ready.name, obj.Label, ready.type, ready.kind, color, opacity, ready.closed, gkey, okey,
                             ready.positions, ready.indices, ready.face_tris, ready.face_verts, ready.edge_positions,
                             ready.edge_verts, surface=surface, box=ready.box)
        else:
            so = SceneObject(obj.Name, obj.Label, obj.TypeId, "mesh" if shape is None else "shape", color, opacity,
                             geometry_key=gkey, key=okey, surface=surface)
            try:
                if shape is None:
                    _read_mesh(obj, so)
                else:
                    _read_shape(shape, tol, so, edge_budget)
            except Exception as exc:
                scene.skipped.append(_skip(obj, "cannot tessellate: %s" % exc))
                continue
        scene.objects.append(so)
    return scene


def _skip(obj: Any, reason: str) -> Dict[str, str]:
    return {"name": obj.Name, "label": obj.Label, "reason": reason}


def _premesh(obj: Any, coarseness: float) -> Tuple[Any, float, int]:
    """A copy of the object's shape in global coordinates, meshed; returns (shape, tolerance, triangles)."""
    src = obj.Shape
    if src is None or src.isNull() or not src.Faces:
        return None, 0.0, 0
    shape = document_shape(obj)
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


def _read_shape(shape: Any, tol: float, so: SceneObject, edge_budget: List[int]) -> None:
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
