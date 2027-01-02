"""One version of a model as plain data, for reviews: its triangles, its parts and its parameters.

:func:`snapshot` reads the active document into JSON-ready data that :mod:`openfillet.web.review_compare`
compares and a review package carries, so neither needs FreeCAD::

    {"scene":   {"bounds", "objects": [the viewer's payload of each shown part, without its appearance,
                 plus "face_marks" and "edge_marks"], "skipped", "coarsened"},
     "parts":   [{"name", "label", "volume", "area", "center", "box", "counts", "shape", "place",
                  "material", "mass", "color"}],
     "objects": [{"name", "label", "type", "rows": [[name, value], ...]}],
     "totals":  {"parts", "size", "volume", "mass", "no_material"}}

Marks are four numbers per face (area) or edge (length) with its centre of mass. FreeCAD numbers faces
anew when a model changes, so a comment pinned to ``Face3`` is found again by its mark, and a comparison
pairs the faces two versions share by them.

``shape`` is a fingerprint of the part's shape wherever it stands and ``place`` one of where it stands:
a part that only moved keeps its ``shape``.

Document text (labels, values) is cleaned here; nothing in the document is changed.
"""

from __future__ import annotations

import hashlib
import math
from array import array
from typing import Any, Dict, Iterable, List, Optional, Tuple

from ..tools.fc import document_shape
from ..tools.materials import mass_g, object_material
from ..untrusted import clean
from .model import SceneObject, b64
from .properties import dimension_rows, property_sections
from .properties import size as size_text
from .tessellate import get_scene
from .tree import is_helper

MAX_TRIANGLES = 400000  # both versions of a comparison go to the browser, and into a package
MAX_OBJECTS = 5000
MAX_CELLS = 2000
# what the payload of a shown part is reduced to: no appearance, no keys that only this session knows
SCENE_KEYS = ("name", "label", "type", "kind", "color", "opacity", "closed", "faces", "edges", "triangles",
              "positions", "indices", "face_tris", "face_verts", "edge_positions", "edge_verts")


def _num(x: Any) -> float:
    try:
        x = float(x)
    except (TypeError, ValueError):
        return 0.0
    return round(x, 6) + 0.0 if math.isfinite(x) and abs(x) < 1e15 else 0.0


def _marks(items: Iterable[Any], measure: str) -> array:
    out = array("d")
    for item in items:
        try:
            c = item.CenterOfMass
            row = (_num(getattr(item, measure)), _num(c.x), _num(c.y), _num(c.z))
        except Exception:  # a degenerate edge has no centre
            row = (0.0, 0.0, 0.0, 0.0)
        out.extend(row)
    return out


def _vertices(shape: Any) -> List[Tuple[float, ...]]:
    return sorted((round(v.X, 4) + 0.0, round(v.Y, 4) + 0.0, round(v.Z, 4) + 0.0) for v in shape.Vertexes)


def _digest(*parts: Any) -> str:
    return hashlib.sha1(repr(parts).encode("utf-8", "replace")).hexdigest()[:16]


def _measure(shape: Any) -> Tuple[float, ...]:
    """Numbers that tell two shapes apart and do not depend on where they stand (about six digits)."""
    def digits(x: float) -> float:
        return float("%.6g" % x) + 0.0

    return (digits(sum(abs(s.Volume) for s in shape.Solids)), digits(shape.Area), digits(shape.Length))


def _shape_part(obj: Any, scene_object: SceneObject) -> Dict[str, Any]:
    shape = document_shape(obj)
    solids = list(shape.Solids)
    volume = sum(abs(s.Volume) for s in solids)
    if solids and volume > 0:
        center = [sum(abs(s.Volume) * getattr(s.CenterOfMass, a) for s in solids) / volume for a in "xyz"]
    else:
        box = shape.BoundBox
        center = [(box.XMin + box.XMax) / 2, (box.YMin + box.YMax) / 2, (box.ZMin + box.ZMax) / 2]
    box = shape.BoundBox
    counts = [len(solids), len(shape.Faces), len(shape.Edges)]
    place = shape.Placement
    local = shape.copy()
    local.Placement = type(place)()
    return {
        "volume": _num(volume), "area": _num(shape.Area), "center": [_num(c) for c in center],
        "box": [_num(v) for v in (box.XMin, box.YMin, box.ZMin, box.XMax, box.YMax, box.ZMax)],
        "counts": counts,
        "shape": _digest(counts, _measure(shape), _vertices(local)),
        "place": _digest(_vertices(shape), [round(c, 4) + 0.0 for c in center]),
        "face_marks": _marks(shape.Faces, "Area"), "edge_marks": _marks(shape.Edges, "Length"),
    }


def _mesh_part(obj: Any, scene_object: SceneObject) -> Dict[str, Any]:
    mesh = obj.Mesh
    box = scene_object.bounds() or (0.0,) * 6
    counts = [0, int(mesh.CountFacets), 0]
    points = hashlib.sha1(scene_object.positions.tobytes()).hexdigest()
    size = [round(box[i + 3] - box[i], 3) for i in range(3)]
    return {
        "volume": _num(abs(mesh.Volume)), "area": _num(mesh.Area),
        "center": [_num((box[i] + box[i + 3]) / 2) for i in range(3)], "box": [_num(v) for v in box],
        "counts": counts, "shape": _digest(counts, float("%.6g" % mesh.Area), sorted(size)), "place": _digest(points),
        "face_marks": array("d"), "edge_marks": array("d"),
    }


def _material(obj: Any) -> Tuple[str, float]:
    try:
        assigned = object_material(obj)
    except Exception:
        assigned = None
    return (clean(assigned.name), float(assigned.density)) if assigned is not None else ("", 0.0)


def _rows(obj: Any) -> List[List[str]]:
    """The object's parameters as [name, value]: its editable properties, a sketch's dimensions and a
    spreadsheet's cells, with the expression behind a value that has one."""
    rows: List[List[str]] = []

    def add(name: Any, value: Any, expression: Any = "") -> None:
        text = clean(value, 200)
        if expression:
            text += " (%s)" % clean(expression, 200)
        rows.append([clean(name), text])

    for section in property_sections(obj):
        for row in section["rows"]:
            add(row["name"], row["value"], row.get("expression"))
    if obj.TypeId.startswith("Sketcher::"):
        for row in dimension_rows(obj):
            add("Dimension " + row["name"], row["value"], row.get("expression"))
    if obj.TypeId == "Spreadsheet::Sheet":
        for cell in list(obj.getUsedCells())[:MAX_CELLS]:
            content = obj.getContents(cell)
            if content:
                alias = obj.getAlias(cell)
                add("%s (%s)" % (alias, cell) if alias else "Cell " + cell, content)
    return rows


def snapshot(ctx: Any, max_triangles: int = MAX_TRIANGLES) -> Dict[str, Any]:
    """The active document as it is now (see the module's docstring)."""
    doc = ctx.active_doc()
    scene = get_scene(ctx, max_triangles=max_triangles)
    shown, parts = [], []
    total_volume = total_mass = 0.0
    no_material = 0
    for so in scene.objects:
        obj = doc.getObject(so.name)
        if obj is None:  # pragma: no cover - the scene was just read from the document
            continue
        part = _mesh_part(obj, so) if so.kind == "mesh" else _shape_part(obj, so)
        payload = so.payload()
        entry = {k: payload[k] for k in SCENE_KEYS}
        entry["label"] = clean(so.label)
        entry["face_marks"], entry["edge_marks"] = b64(part.pop("face_marks")), b64(part.pop("edge_marks"))
        shown.append(entry)
        name, density = _material(obj)
        mass: Optional[float] = None
        if name and part["volume"] > 0:
            mass = _num(mass_g(part["volume"], density))
            total_mass += mass
        elif part["volume"] > 0:
            no_material += 1
        total_volume += part["volume"]
        part.update({"name": so.name, "label": entry["label"], "material": name, "mass": mass,
                     "color": "#%02x%02x%02x" % tuple(max(0, min(255, int(round(c * 255)))) for c in so.color)})
        parts.append(part)
    objects = []
    for obj in doc.Objects[:MAX_OBJECTS]:
        if is_helper(obj):
            continue
        try:
            rows = _rows(obj)
        except Exception:  # an object this FreeCAD cannot read has no parameters to compare
            rows = []
        objects.append({"name": obj.Name, "label": clean(obj.Label), "type": obj.TypeId, "rows": rows})
    size = ""
    if parts:
        lo = [min(p["box"][i] for p in parts) for i in range(3)]
        hi = [max(p["box"][i + 3] for p in parts) for i in range(3)]
        size = size_text(_Box(*(hi[i] - lo[i] for i in range(3))))
    bounds = scene.bounds()
    return {
        "scene": {"bounds": [round(v, 6) for v in bounds] if bounds else None, "objects": shown,
                  "coarsened": scene.coarsened,
                  "skipped": [{"label": clean(s["label"]), "reason": clean(s["reason"])} for s in scene.skipped]},
        "parts": parts,
        "objects": objects,
        "totals": {"parts": len(parts), "size": size, "volume": _num(total_volume),
                   "mass": _num(total_mass) if no_material < len(parts) else None, "no_material": no_material},
    }


class _Box:
    def __init__(self, x: float, y: float, z: float) -> None:
        self.XLength, self.YLength, self.ZLength = x, y, z
