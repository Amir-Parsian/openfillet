"""What the app's Properties panel shows for an object, or for one of its faces or edges.

Clicking something in the 3D view or the design tree shows its properties, the way
FreeCAD's property view does: for a face or edge its geometry (surface or curve type,
area or length, radius and diameter, centre, normal or axis), for the object an
overview (size, volume, area, centre of mass, material and mass; for sketches their
geometry, constraints and status; for meshes their points and facets) and then its
editable properties in FreeCAD's groups, with the expressions that drive them.

Everything is returned as display text (lengths in mm, as the model is), so the page
only lays it out::

    {"object", "label", "type", "icon", "element", "error",
     "sections": [{"id", "title", "rows": [{"name", "value", "detail"?, "expression"?, "prop"?, "edit"?}]}],
     "rename", "feature"?}

A row the user can change carries ``prop``, the path ``set_property`` takes (``Length``,
``Constraints.width``), and ``edit``: ``{"kind", "value", "options"?, "expression"?}``, the editor
(length, angle, number, bool, enum, text, vector, placement, ...) and the text it starts with.

Faces and edges are measured on the shape in document coordinates, the one the 3D
view draws, so the numbers match what was clicked. Objects are duck-typed (``Name``,
``Label``, ``TypeId``, ``PropertiesList``, shapes with ``Faces``, ``Edges``, ...), so
the rules can be tested without FreeCAD.
"""

from __future__ import annotations

import math
import os
import re
from typing import Any, Callable, Dict, List, Optional, Tuple

from ..tools import property_edit
from ..tools.fc import document_shape, global_placement, in_container, is_link
from ..tools.materials import mass_g, object_material
from ..tools.registry import ToolError
from ..tools.units import exact_number, quantity_text
from .appearance import object_look
from .appearance_library import describe as describe_look
from .tree import HELPER_TYPES, tree_icon

ELEMENT = re.compile(r"^(Face|Edge|Vertex)([1-9][0-9]{0,8})$")

SURFACES = {
    "Plane": "Plane", "Cylinder": "Cylinder", "Cone": "Cone", "Sphere": "Sphere", "Toroid": "Torus",
    "BSplineSurface": "B-spline surface", "BezierSurface": "Bézier surface",
    "SurfaceOfRevolution": "Surface of revolution", "SurfaceOfExtrusion": "Extruded surface",
    "OffsetSurface": "Offset surface", "RectangularTrimmedSurface": "Trimmed surface", "PlateSurface": "Plate surface",
}
CURVES = {
    "Line": "Line", "LineSegment": "Line", "Circle": "Circle", "ArcOfCircle": "Arc", "Ellipse": "Ellipse",
    "ArcOfEllipse": "Elliptical arc", "BSplineCurve": "B-spline curve", "BezierCurve": "Bézier curve",
    "Hyperbola": "Hyperbola", "Parabola": "Parabola", "OffsetCurve": "Offset curve",
}

# Shown elsewhere in the panel (Label in its title, Group as Contents), or data rather than settings.
SKIP_PROPERTIES = {
    "Label", "Visibility", "Shape", "Proxy", "ExpressionEngine", "AttacherType", "AttacherEngine", "_Body", "Group",
    "_GroupTouched", "Mesh", "Points", "Geometry", "Constraints", "ExternalGeometry", "Content",
}
SKIP_TYPES = {
    "Part::PropertyPartShape", "Mesh::PropertyMeshKernel", "Points::PropertyPointKernel", "Part::PropertyGeometryList",
    "Sketcher::PropertyConstraintList", "App::PropertyPythonObject", "App::PropertyExpressionEngine",
    "Part::PropertyShapeHistory", "Spreadsheet::PropertySheet", "Spreadsheet::PropertyColumnWidths",
    "Spreadsheet::PropertyRowHeights",
}
GROUPS_LAST = ("Attachment", "Base")  # an object's own settings (Box: Length, Width, Height) come first
MAX_ROWS = 300
MAX_ITEMS = 6
MAX_TEXT = 300
MAX_CACHED = 256  # objects whose measures are kept (see object_properties)


# ----------------------------------------------------------------------
# numbers and units
# ----------------------------------------------------------------------

def num(x: Any, decimals: int = 3) -> str:
    """A number for reading: at most ``decimals`` decimals (more for small values), about six
    significant digits for large ones, no trailing zeros and no ``-0``."""
    x = float(x)
    if not math.isfinite(x):
        return str(x)
    a = abs(x)
    if a >= 1:
        d = max(0, min(decimals, 6 - len(str(int(a)))))
    elif a > 0:
        d = min(6, max(decimals, 2 - int(math.floor(math.log10(a)))))
    else:
        d = 0
    text = "%.*f" % (d, x)
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return "0" if text in ("-0", "") else text


def length(x: Any) -> str:
    return "%s mm" % num(x)


def area(x: Any) -> str:
    return "%s mm²" % num(x)


def volume(x: Any) -> str:
    return "%s mm³" % num(x)


def angle(deg: Any) -> str:
    return "%s°" % num(deg, 2)


def mass(grams: float) -> str:
    return "%s kg" % num(grams / 1000.0) if abs(grams) >= 1000 else "%s g" % num(grams, 2)


def _xyz(v: Any) -> Tuple[float, float, float]:
    if isinstance(v, (list, tuple)):
        return float(v[0]), float(v[1]), float(v[2])
    return float(v.x), float(v.y), float(v.z)


def point(v: Any) -> str:
    return "(%s) mm" % ", ".join(num(c) for c in _xyz(v))


def direction(v: Any) -> str:
    """A direction, as +X / -Z when it is along an axis."""
    x, y, z = _xyz(v)
    n = math.sqrt(x * x + y * y + z * z)
    if n < 1e-12:
        return "(0, 0, 0)"
    c = (x / n, y / n, z / n)
    for i, axis in enumerate("XYZ"):
        if abs(abs(c[i]) - 1.0) < 1e-9:
            return ("+" if c[i] > 0 else "-") + axis
    return "(%s)" % ", ".join(num(v, 4) for v in c)


def size(bb: Any) -> str:
    return "%s × %s × %s mm" % (num(bb.XLength), num(bb.YLength), num(bb.ZLength))


def placement(pl: Any) -> str:
    """'(10, 0, 5) mm' or '(10, 0, 5) mm, 30° about +Z'."""
    text = point(pl.Base)
    rot = rotation(pl.Rotation)
    return text if rot == "none" else "%s, %s" % (text, rot)


def rotation(rot: Any) -> str:
    deg = math.degrees(float(rot.Angle))
    if abs(deg) < 1e-9:
        return "none"
    return "%s about %s" % (angle(deg), direction(rot.Axis))


def _yes(value: Any) -> str:
    return "Yes" if value else "No"


def _clip(text: str, limit: int = MAX_TEXT) -> str:
    return text if len(text) <= limit else text[:limit - 1] + "…"


def _row(name: str, value: str, **extra: str) -> Dict[str, str]:
    row = {"name": name, "value": value}
    row.update({k: v for k, v in extra.items() if v})
    return row


# ----------------------------------------------------------------------
# faces, edges and vertices
# ----------------------------------------------------------------------

def _center(geom: Any) -> Any:
    """Centre of a conic curve or surface: ``Location`` in newer FreeCAD, ``Center`` in older."""
    loc = getattr(geom, "Location", None)
    return loc if loc is not None else geom.Center


def _try(rows: List[Dict[str, str]], fn: Callable[[], Optional[Dict[str, str]]]) -> None:
    """Add a row unless reading it fails (some geometry has no axis, no centre, ...)."""
    try:
        row = fn()
    except Exception:
        return
    if row is not None:
        rows.append(row)


def face_rows(face: Any) -> List[Dict[str, str]]:
    surf = face.Surface
    kind = type(surf).__name__
    rows = [_row("Surface", SURFACES.get(kind, kind))]
    _try(rows, lambda: _row("Area", area(face.Area)))
    _try(rows, lambda: _row("Center", point(face.CenterOfMass)))
    if kind == "Plane":
        def normal() -> Dict[str, str]:
            u, v = surf.parameter(face.CenterOfMass)
            return _row("Normal", direction(face.normalAt(u, v)))
        _try(rows, normal)
    elif kind in ("Cylinder", "Sphere"):
        _try(rows, lambda: _row("Radius", length(surf.Radius)))
        _try(rows, lambda: _row("Diameter", length(2 * surf.Radius)))
        if kind == "Cylinder":
            _try(rows, lambda: _row("Axis", direction(surf.Axis)))
            _try(rows, lambda: _row("Axis through", point(_center(surf))))
        else:
            _try(rows, lambda: _row("Sphere center", point(_center(surf))))
    elif kind == "Cone":
        _try(rows, lambda: _row("Half angle", angle(math.degrees(surf.SemiAngle))))
        _try(rows, lambda: _row("Axis", direction(surf.Axis)))
        _try(rows, lambda: _row("Apex", point(surf.Apex)))
    elif kind == "Toroid":
        _try(rows, lambda: _row("Major radius", length(surf.MajorRadius)))
        _try(rows, lambda: _row("Minor radius", length(surf.MinorRadius)))
        _try(rows, lambda: _row("Axis", direction(surf.Axis)))
        _try(rows, lambda: _row("Torus center", point(_center(surf))))
    return rows


def edge_rows(edge: Any) -> List[Dict[str, str]]:
    curve = edge.Curve
    kind = type(curve).__name__
    try:
        closed = bool(edge.isClosed())
    except Exception:
        closed = False
    name = CURVES.get(kind, kind)
    if kind == "Circle" and not closed:
        name = "Arc"
    elif kind == "Ellipse" and not closed:
        name = "Elliptical arc"
    rows = [_row("Curve", name)]
    _try(rows, lambda: _row("Length", length(edge.Length)))
    ends = [v.Point for v in getattr(edge, "Vertexes", None) or []]
    if kind in ("Line", "LineSegment"):
        if len(ends) > 1:
            rows.append(_row("Direction", direction([b - a for a, b in zip(_xyz(ends[0]), _xyz(ends[-1]))])))
    elif kind in ("Circle", "ArcOfCircle"):
        _try(rows, lambda: _row("Radius", length(curve.Radius)))
        _try(rows, lambda: _row("Diameter", length(2 * curve.Radius)))
        _try(rows, lambda: _row("Center", point(_center(curve))))
        _try(rows, lambda: _row("Axis", direction(curve.Axis)))
        if not closed:
            _try(rows, lambda: _row("Arc angle", angle(math.degrees(edge.Length / curve.Radius))))
    elif kind in ("Ellipse", "ArcOfEllipse"):
        _try(rows, lambda: _row("Major radius", length(curve.MajorRadius)))
        _try(rows, lambda: _row("Minor radius", length(curve.MinorRadius)))
        _try(rows, lambda: _row("Center", point(_center(curve))))
    else:
        rows.append(_row("Closed", _yes(closed)))
    if ends and not closed:
        rows.append(_row("Start", point(ends[0])))
        if len(ends) > 1:
            rows.append(_row("End", point(ends[-1])))
    return rows


def element_rows(shape: Any, element: str) -> List[Dict[str, str]]:
    """The rows for ``Face3``, ``Edge7`` or ``Vertex2`` of ``shape``; ToolError if there is none."""
    m = ELEMENT.match(element)
    if not m:
        raise ToolError("%r is not a face, edge or vertex name" % element)
    kind, index = m.group(1), int(m.group(2))
    items = list(getattr(shape, kind + "es" if kind == "Vertex" else kind + "s", None) or [])
    if index > len(items):
        word = _plural(len(items), kind.lower(), "vertices" if kind == "Vertex" else "")
        raise ToolError("there is no %s (the shape has %s)" % (element, word))
    item = items[index - 1]
    if kind == "Face":
        return face_rows(item)
    if kind == "Edge":
        return edge_rows(item)
    return [_row("Point", point(item.Point))]


# ----------------------------------------------------------------------
# the object's overview
# ----------------------------------------------------------------------

def _type(obj: Any) -> str:
    return str(getattr(obj, "TypeId", "") or "")


def _plural(n: int, word: str, many: str = "") -> str:
    return "%d %s" % (n, word if n == 1 else (many or word + "s"))


def shape_measures(shape: Any) -> Dict[str, Any]:
    """The slow part of the overview (volume, area, centre of mass): ``{"rows", "volume"}``."""
    rows: List[Dict[str, str]] = []
    try:
        if shape is None or shape.isNull():
            return {"rows": rows, "volume": 0.0}
    except Exception:
        return {"rows": rows, "volume": 0.0}
    _try(rows, lambda: _row("Size", size(shape.BoundBox)))
    solids = list(getattr(shape, "Solids", None) or [])
    faces = list(getattr(shape, "Faces", None) or [])
    edges = list(getattr(shape, "Edges", None) or [])
    total = 0.0
    if solids:
        try:
            total = sum(abs(s.Volume) for s in solids)
            rows.append(_row("Volume", volume(total)))
        except Exception:
            total = 0.0
    if faces:
        _try(rows, lambda: _row("Surface area", area(shape.Area)))
    elif edges:
        _try(rows, lambda: _row("Length", length(shape.Length)))
    if solids and total > 0:
        def center() -> Dict[str, str]:
            c = [sum(abs(s.Volume) * _xyz(s.CenterOfMass)[i] for s in solids) / total for i in range(3)]
            return _row("Center of mass", point(c))
        _try(rows, center)
    parts = []
    if solids:
        parts.append(_plural(len(solids), "solid"))
    parts.append(_plural(len(faces), "face"))
    parts.append(_plural(len(edges), "edge"))
    rows.append(_row("Topology", ", ".join(parts)))
    return {"rows": rows, "volume": total}


def shape_rows(obj: Any, measures: Dict[str, Any]) -> List[Dict[str, str]]:
    """The measures, then the object's material and its mass."""
    rows = list(measures["rows"])
    if not rows:
        return rows
    try:
        assigned = object_material(obj)
    except Exception:
        assigned = None
    if assigned is not None:
        rows.append(_row("Material", str(assigned.name)))
        if measures["volume"] > 0:
            rows.append(_row("Mass", mass(mass_g(measures["volume"], assigned.density)),
                             detail="density %s kg/m³" % num(assigned.density)))
    try:
        look = object_look(obj)
    except Exception:
        look = None
    if look:
        rows.append(_row("Appearance", describe_look(look), detail="how it looks in the 3D view and in rendered pictures"))
    return rows


def sketch_rows(sketch: Any) -> List[Dict[str, str]]:
    rows: List[Dict[str, str]] = []
    geometry = list(getattr(sketch, "Geometry", None) or [])
    construction = 0
    for i in range(len(geometry)):
        try:
            construction += bool(sketch.getConstruction(i))
        except Exception:
            pass
    text = _plural(len(geometry), "element")
    rows.append(_row("Geometry", "%s (%d construction)" % (text, construction) if construction else text))
    rows.append(_row("Constraints", str(len(getattr(sketch, "Constraints", None) or []))))
    status = ""
    for attr, label in (("Conflicting", "Conflicting constraints"), ("MalformedConstraints", "Malformed constraints"),
                        ("Redundant", "Redundant constraints")):
        found = getattr(sketch, attr, None)
        if found:
            status = "%s: %s" % (label, ", ".join(str(c) for c in list(found)[:MAX_ITEMS]))
            break
    if not status and getattr(sketch, "FullyConstrained", None) is not None:
        status = "Fully constrained" if sketch.FullyConstrained else "Not fully constrained"
    if status:
        rows.append(_row("Status", status))
    try:
        wires = list(sketch.Shape.Wires)
        closed = sum(1 for w in wires if w.isClosed())
        rows.append(_row("Wires", "%d closed, %d open" % (closed, len(wires) - closed)))
    except Exception:
        pass
    return rows


MESH_CHECK_FACETS = 200000  # the self-intersection test takes about a second at this size


def mesh_rows(obj: Any) -> List[Dict[str, str]]:
    m = obj.Mesh
    rows = [_row("Points", str(m.CountPoints)), _row("Facets", str(m.CountFacets))]
    _try(rows, lambda: _row("Size", size(m.BoundBox)))
    _try(rows, lambda: _row("Surface area", area(m.Area)))
    try:
        solid = bool(m.isSolid())
    except Exception:
        solid = None
    if solid:
        _try(rows, lambda: _row("Volume", volume(abs(m.Volume))))
    if solid is not None:
        rows.append(_row("Closed", _yes(solid)))
    # defects that matter for printing and for converting the mesh to a solid (methods of FreeCAD's mesh)
    _try(rows, lambda: _row("Manifold", _yes(not m.hasNonManifolds())))
    _try(rows, lambda: _row("Normals", "Consistent" if not m.countNonUniformOrientedFacets()
                            else "%d flipped" % m.countNonUniformOrientedFacets()))
    if int(m.CountFacets) <= MESH_CHECK_FACETS:
        _try(rows, lambda: _row("Self-intersections", _yes(m.hasSelfIntersections())))
    return rows


def overview(obj: Any, shape: Any, measures: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
    """The object at a glance; ``measures``: :func:`shape_measures` of ``shape`` if known already."""
    t = _type(obj)
    rows: List[Dict[str, str]] = []
    title = "Geometry"
    group = getattr(obj, "Group", None)
    if isinstance(group, (list, tuple)):
        members = [o for o in group if _type(o) not in HELPER_TYPES]
        rows.append(_row("Contents", _plural(len(members), "object")))
    if t.startswith("Sketcher::"):
        title = "Sketch"
        rows.extend(sketch_rows(obj))
    elif t.startswith("Mesh::"):
        title = "Mesh"
        try:
            rows.extend(mesh_rows(obj))
        except Exception:
            pass
    else:
        rows.extend(shape_rows(obj, measures if measures is not None else shape_measures(shape)))
    return {"id": "overview", "title": title, "rows": rows} if rows else None


# ----------------------------------------------------------------------
# FreeCAD's properties
# ----------------------------------------------------------------------

def property_label(name: str) -> str:
    """'AttachmentOffset' -> 'Attachment Offset', as FreeCAD's property view writes it."""
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", name.lstrip("_"))


def _is_object(value: Any) -> bool:
    return not isinstance(value, (str, bytes)) and hasattr(value, "Name") and hasattr(value, "TypeId")


def _object_name(o: Any) -> str:
    return str(getattr(o, "Label", "") or o.Name)


def _items(values: List[str], total: int) -> str:
    text = ", ".join(values[:MAX_ITEMS])
    return text + (" +%d more" % (total - MAX_ITEMS) if total > MAX_ITEMS else "")


def display_value(value: Any, ptype: str = "") -> str:
    """A property's value as text (FreeCAD's types duck-typed by their Python type's name)."""
    if value is None:
        return "—"
    if isinstance(value, bool):
        return _yes(value)
    if isinstance(value, int):
        return "%d %%" % value if ptype == "App::PropertyPercent" else str(value)
    if isinstance(value, float):
        return num(value, 4)
    if isinstance(value, str):
        if ptype.startswith("App::PropertyFile") and value:
            return os.path.basename(value)
        return _clip(value) if value else "—"
    tname = type(value).__name__
    if tname == "Quantity":
        return quantity(value)
    if tname == "Vector":
        if ptype == "App::PropertyDirection":
            return direction(value)
        if ptype in ("App::PropertyVectorDistance", "App::PropertyPosition"):
            return point(value)
        return "(%s)" % ", ".join(num(c, 4) for c in _xyz(value))
    if tname == "Placement":
        return placement(value)
    if tname == "Rotation":
        return rotation(value)
    if _is_object(value):
        return _object_name(value)
    if ptype == "App::PropertyColor" and isinstance(value, tuple) and len(value) in (3, 4):
        return "#%02x%02x%02x" % tuple(max(0, min(255, int(round(float(c) * 255)))) for c in value[:3])
    if isinstance(value, (list, tuple)):
        if len(value) == 2 and _is_object(value[0]) and isinstance(value[1], (str, list, tuple)):
            subs = [value[1]] if isinstance(value[1], str) else list(value[1])
            subs = [s for s in subs if s]
            return _object_name(value[0]) + (": " + _items(subs, len(subs)) if subs else "")
        if value and all(_is_object(v) for v in value):
            return _items([_object_name(v) for v in value], len(value))
        if value and all(isinstance(v, tuple) and len(v) == 2 and _is_object(v[0]) for v in value):
            return _items([display_value(v) for v in value], len(value))
        if value and all(isinstance(v, (int, float, str)) and not isinstance(v, bool) for v in value):
            return _items([display_value(v) for v in value], len(value))
        return "—" if not value else _plural(len(value), "item")
    if isinstance(value, dict):
        return _plural(len(value), "entry", "entries")
    if hasattr(value, "UUID") and hasattr(value, "Name"):  # a material (FreeCAD 1.0+)
        return str(value.Name) or "—"
    return _clip(str(value))


def quantity(q: Any) -> str:
    """A FreeCAD Quantity in the user's unit, without FreeCAD's rounding to the decimals preference
    (3.175 mm reads "3.175 mm", or "0.125 in" with an imperial schema, never "3.18 mm")."""
    try:
        _text, factor, unit = q.getUserPreferred()
        value = float(q.Value) / float(factor)
    except Exception:
        return quantity_text(q)
    unit = str(unit).replace("^2", "²").replace("^3", "³")
    if not unit:
        return exact_number(value)
    if unit in ("°", "deg"):
        return "%s°" % exact_number(value)
    return "%s %s" % (exact_number(value), unit)


def _expressions(obj: Any) -> Dict[str, List[str]]:
    """Expressions by property: {'Length': ['= Spreadsheet.L'], 'Placement': ['Base.x = 2 * L']}."""
    out: Dict[str, List[str]] = {}
    try:
        engine = list(getattr(obj, "ExpressionEngine", None) or [])
    except Exception:
        return out
    for item in engine:
        try:
            path, expr = str(item[0]).lstrip("."), str(item[1])
        except Exception:
            continue
        prop, _, sub = path.partition(".")
        out.setdefault(prop, []).append(("%s = %s" % (sub, expr)) if sub else "= " + expr)
    return out


def _editable(row: Dict[str, Any], obj: Any, prop: str, ptype: str, value: Any) -> None:
    """Give the row an editor when the property can be set from the panel (see tools/property_edit.py)."""
    try:
        edit = property_edit.edit_info(obj, prop, ptype, value)
    except Exception:
        edit = None
    if edit is None:
        return
    expr = property_edit.expression_for(obj, [prop])
    if expr is not None:
        edit["expression"] = expr
    row["prop"] = prop
    row["edit"] = edit


def dimension_rows(sketch: Any) -> List[Dict[str, Any]]:
    """A sketch's dimensional constraints, editable unless they are reference dimensions."""
    rows: List[Dict[str, Any]] = []
    try:
        dims = property_edit.constraint_rows(sketch)
    except Exception:
        return rows
    for d in dims[:MAX_ROWS]:
        shown = angle(d["value"]) if d["kind"] == "angle" else length(d["value"])
        name = d["name"] or "Constraint%d" % (d["index"] + 1)
        detail = "%s, constraint %d (%s)" % (d["label"], d["index"] + 1, d["path"])
        paths = [d["path"], "Constraints[%d]" % d["index"]]
        expr = property_edit.expression_for(sketch, paths)
        row = _row(name, shown if d["driving"] else shown + " (reference)", detail=detail,
                   expression=("= " + expr) if expr else "")
        if d["driving"]:
            row["prop"] = d["path"]
            row["edit"] = {"kind": d["kind"], "value": property_edit.value_text(d["kind"], d["value"])}
            if expr is not None:
                row["edit"]["expression"] = expr
        rows.append(row)
    return rows


def feature_info(obj: Any) -> Optional[Dict[str, Any]]:
    """For the panel's header: whether the object can be suppressed (and is), its Body, the Body's tip."""
    props = list(getattr(obj, "PropertiesList", None) or [])
    info: Dict[str, Any] = {}
    if "Suppressed" in props:
        info["suppressed"] = bool(getattr(obj, "Suppressed", False))
    body = None
    try:
        parent = obj.getParentGeoFeatureGroup()
        if parent is not None and _type(parent) == "PartDesign::Body":
            body = parent
    except Exception:
        body = None
    if body is not None:
        info["body"] = body.Name
        tip = getattr(body, "Tip", None)
        info["tip"] = tip is obj
    if "MapMode" in props:
        info["attached"] = str(getattr(obj, "MapMode", "Deactivated")) != "Deactivated"
    return info or None


def variant_rows(sheet: Any) -> List[Dict[str, str]]:
    """The design variants of a Variants table: each one's values, and the features it leaves out."""
    from ..tools.variant_features import OFF, labels, parameters_only
    from ..tools.variant_tools import read_table

    rows = []
    for name, values in read_table(sheet.Document, sheet.Name)[:MAX_ROWS]:
        params = parameters_only(values)
        states = labels(sheet.Document, {k: v for k, v in values.items() if k not in params})
        parts = ["%s = %s" % item for item in params.items()]
        off = [f for f, value in states.items() if value.lower() == OFF]
        if off:
            parts.append("without " + ", ".join(off))
        on = [f for f in states if f not in off]
        rows.append(_row(name, _clip("; ".join(parts) or "as the model is"),
                         detail="Has " + ", ".join(on) if on else ""))
    return rows


def property_sections(obj: Any) -> List[Dict[str, Any]]:
    """The object's editable properties, grouped as in FreeCAD's property view (hidden ones left out)."""
    groups: Dict[str, List[Dict[str, str]]] = {}
    expressions = _expressions(obj)
    count = 0
    for prop in list(getattr(obj, "PropertiesList", None) or []):
        if prop in SKIP_PROPERTIES or count >= MAX_ROWS:
            continue
        try:
            mode = obj.getEditorMode(prop) or []
        except Exception:
            mode = []
        if "Hidden" in mode:
            continue
        try:
            ptype = str(obj.getTypeIdOfProperty(prop))
        except Exception:
            ptype = ""
        if ptype in SKIP_TYPES:
            continue
        try:
            value = obj.getPropertyByName(prop)
        except Exception:
            try:
                value = getattr(obj, prop)
            except Exception as exc:
                value = "<unreadable: %s>" % exc
        if prop == "Label2" and not value:
            continue
        try:
            text = display_value(value, ptype)
        except Exception as exc:
            text = "<unreadable: %s>" % exc
        try:  # FreeCAD lists properties without a group (Placement among them) under Base
            group = str(obj.getGroupOfProperty(prop) or "") or "Base"
        except Exception:
            group = "Base"
        try:
            doc = str(obj.getDocumentationOfProperty(prop) or "").strip()
        except Exception:
            doc = ""
        detail = prop + (": " + _clip(doc) if doc else "")
        name = "Description" if prop == "Label2" else property_label(prop)
        row = _row(name, text, detail=detail, expression="; ".join(expressions.get(prop, [])))
        _editable(row, obj, prop, ptype, value)
        groups.setdefault(group, []).append(row)
        count += 1
    order = [g for g in groups if g not in GROUPS_LAST] + [g for g in GROUPS_LAST if g in groups]
    return [{"id": "group:" + g, "title": g, "rows": groups[g]} for g in order]


# ----------------------------------------------------------------------
# the panel
# ----------------------------------------------------------------------

def _status(obj: Any) -> str:
    try:
        state = list(getattr(obj, "State", None) or [])
    except Exception:
        state = []
    if "Invalid" not in state and "Error" not in state:
        return ""
    try:
        msg = str(obj.getStatusString() or "")
    except Exception:
        msg = ""
    return msg if msg and msg not in ("Valid", "Touched") else "This object has an error."


def _shape_in_document(obj: Any) -> Any:
    """The object's shape where the 3D view draws it (links and parts of assemblies included)."""
    shape = getattr(obj, "Shape", None)
    if shape is None or _type(obj).startswith("Mesh::"):
        return None
    try:
        if shape.isNull():
            return shape
    except Exception:
        return None
    if is_link(obj) or in_container(obj):
        return document_shape(obj)
    try:  # obj.Shape is a new handle on the shape: placing it leaves the object as it is, and copies nothing
        shape.Placement = global_placement(obj)
    except Exception:
        pass
    return shape


def measures_key(obj: Any) -> str:
    """Changes when the object's geometry or placement changes (the 3D view's key for it)."""
    from .tessellate import geometry_key

    return geometry_key(obj)


def object_properties(obj: Any, element: str = "", shape_of: Callable[[Any], Any] = _shape_in_document,
                      cache: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Everything the Properties panel shows for ``obj``, or for its face or edge ``element``
    (ToolError when the object has no such element).

    ``cache`` (the tool context's state) keeps each object's volume, area and centre of mass until
    its geometry changes: on large models they take a while, and the user clicks one face after another."""
    shape = shape_of(obj)
    measures = None
    if cache is not None and shape is not None and not _type(obj).startswith("Sketcher::"):
        store = cache.setdefault("properties_measures", {})
        key = "%s\x1f%s" % (obj.Name, measures_key(obj))
        measures = store.get(key)
        if measures is None:
            if len(store) >= MAX_CACHED:
                store.clear()
            measures = store[key] = shape_measures(shape)
    sections: List[Dict[str, Any]] = []
    if element:
        if shape is None:
            raise ToolError("%s has no faces or edges" % _object_name(obj))
        m = ELEMENT.match(element)
        title = "%s %s" % (m.group(1), m.group(2)) if m else element
        sections.append({"id": "element", "title": title, "rows": element_rows(shape, element)})
    summary = overview(obj, shape, measures)
    if summary is not None:
        sections.append(summary)
    if _type(obj).startswith("Sketcher::"):
        dims = dimension_rows(obj)
        if dims:
            sections.append({"id": "dimensions", "title": "Dimensions", "rows": dims})
    if _type(obj) == "Spreadsheet::Sheet" and _object_name(obj) == "Variants":
        rows = variant_rows(obj)
        if rows:
            sections.append({"id": "variants", "title": "Design variants", "rows": rows})
    sections.extend(property_sections(obj))
    out = {
        "object": obj.Name,
        "label": _object_name(obj),
        "type": _type(obj),
        "icon": tree_icon(obj),
        "element": element or None,
        "error": _status(obj),
        "sections": sections,
        "rename": "Label" in list(getattr(obj, "PropertiesList", None) or []) and not property_edit.is_read_only(obj, "Label"),
    }
    feature = feature_info(obj)
    if feature is not None:
        out["feature"] = feature
    return out
