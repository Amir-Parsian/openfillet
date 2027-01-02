"""The Properties panel's content, with stand-in FreeCAD objects and shapes (no FreeCAD needed)."""

import math

import pytest

from openfillet.scene.properties import (
    direction,
    display_value,
    element_rows,
    num,
    object_properties,
    placement,
    property_label,
)
from openfillet.tools.registry import ToolError


# ----------------------------------------------------------------------
# stand-ins, named like FreeCAD's types (the module duck-types them by name)
# ----------------------------------------------------------------------

class Vector:
    def __init__(self, x, y, z):
        self.x, self.y, self.z = float(x), float(y), float(z)


class Rotation:
    def __init__(self, axis=(0, 0, 1), degrees=0.0):
        self.Axis, self.Angle = Vector(*axis), math.radians(degrees)


class Placement:
    def __init__(self, base=(0, 0, 0), axis=(0, 0, 1), degrees=0.0):
        self.Base, self.Rotation = Vector(*base), Rotation(axis, degrees)


class Quantity:
    def __init__(self, value, unit="mm"):
        self.Value, self.unit = value, unit

    def getUserPreferred(self):
        return ("%.2f %s" % (self.Value, self.unit), 1.0, self.unit)


class BoundBox:
    def __init__(self, x, y, z):
        self.XLength, self.YLength, self.ZLength = x, y, z


class Vertex:
    def __init__(self, x, y, z):
        self.Point = Vector(x, y, z)


class Plane:
    def parameter(self, point):
        return 0.0, 0.0


class Cylinder:
    def __init__(self, radius, axis, center):
        self.Radius, self.Axis, self.Center = radius, Vector(*axis), Vector(*center)


class Sphere:
    def __init__(self, radius, center):
        self.Radius, self.Center = radius, Vector(*center)


class Cone:
    def __init__(self):
        self.SemiAngle, self.Axis, self.Apex = math.radians(45), Vector(0, 0, -1), Vector(5, 5, 20)


class Face:
    def __init__(self, surface, area, center, normal=(0, 0, 1)):
        self.Surface, self.Area, self.CenterOfMass, self._normal = surface, area, Vector(*center), normal

    def normalAt(self, u, v):
        return Vector(*self._normal)


class Line:
    pass


class Circle:
    def __init__(self, radius, center, axis=(0, 0, 1)):
        self.Radius, self.Center, self.Axis = radius, Vector(*center), Vector(*axis)


class BSplineCurve:
    pass


class Edge:
    def __init__(self, curve, length, ends=(), closed=False):
        self.Curve, self.Length, self.Vertexes, self._closed = curve, length, [Vertex(*p) for p in ends], closed

    def isClosed(self):
        return self._closed


class Solid:
    def __init__(self, volume, center):
        self.Volume, self.CenterOfMass = volume, Vector(*center)


class Shape:
    def __init__(self, faces=(), edges=(), solids=(), bbox=(0, 0, 0), area=0.0, length=0.0, null=False):
        self.Faces, self.Edges, self.Solids = list(faces), list(edges), list(solids)
        self.Vertexes = []
        self.BoundBox, self.Area, self.Length, self._null = BoundBox(*bbox), area, length, null

    def isNull(self):
        return self._null


class Wire:
    def __init__(self, closed):
        self._closed = closed

    def isClosed(self):
        return self._closed


class Obj:
    """A document object with FreeCAD's property API; ``props``: name -> (group, type, value[, mode])."""

    def __init__(self, name, type_id, label=None, props=None, shape=None, state=(), status="", expressions=(), **attrs):
        self.Name, self.TypeId, self.Label = name, type_id, label or name
        self.Shape, self.State, self._status = shape, list(state), status
        self.ExpressionEngine = list(expressions)
        self.InList = []
        self._props = dict(props or {})
        for k, v in attrs.items():
            setattr(self, k, v)
        for k, spec in self._props.items():
            setattr(self, k, spec[2])

    @property
    def PropertiesList(self):
        return ["Label", "Label2", "Placement", "Shape", "Visibility", "ExpressionEngine"] + list(self._props)

    def _spec(self, prop):
        builtin = {"Label": ("Base", "App::PropertyString", self.Label),
                   "Label2": ("Base", "App::PropertyString", ""),
                   "Placement": ("", "App::PropertyPlacement", Placement((10, 0, 5), (0, 0, 1), 30)),  # no group
                   "Shape": ("Base", "Part::PropertyPartShape", self.Shape),
                   "Visibility": ("", "App::PropertyBool", True, ["Hidden"]),
                   "ExpressionEngine": ("Base", "App::PropertyExpressionEngine", self.ExpressionEngine)}
        return self._props.get(prop) or builtin[prop]

    def getGroupOfProperty(self, prop):
        return self._spec(prop)[0]

    def getTypeIdOfProperty(self, prop):
        return self._spec(prop)[1]

    def getPropertyByName(self, prop):
        return self._spec(prop)[2]

    def getEditorMode(self, prop):
        spec = self._spec(prop)
        return spec[3] if len(spec) > 3 else []

    def getDocumentationOfProperty(self, prop):
        return "The %s of the thing" % prop.lower() if prop in ("Length", "Width") else ""

    def getStatusString(self):
        return self._status


def plate_shape():
    faces = [Face(Plane(), 300, (0, 15, 5), (-1, 0, 0)), Face(Plane(), 1200, (20, 15, 10)),
             Face(Cylinder(5, (0, 0, 1), (20, 15, 0)), 314.159265, (20, 15, 5)),
             Face(Sphere(4, (1, 2, 3)), 201.06, (1, 2, 7)), Face(Cone(), 50, (5, 5, 15))]
    edges = [Edge(Line(), 40, [(0, 0, 10), (40, 0, 10)]),
             Edge(Circle(5, (20, 15, 10)), 2 * math.pi * 5, [(25, 15, 10)], closed=True),
             Edge(Circle(2, (0, 0, 0), (0, 0, -1)), 2 * math.pi, [(2, 0, 0), (-2, 0, 0)]),
             Edge(BSplineCurve(), 12.3456, [(0, 0, 0), (3, 4, 0)])]
    return Shape(faces, edges, [Solid(12000 - 785.398, (20.1, 15, 5))], (40, 30, 10), 2914.16)


def flat(section):
    return [(r["name"], r["value"]) for r in section["rows"]]


def sections(data):
    return {s["id"]: s for s in data["sections"]}


# ----------------------------------------------------------------------
# formatting
# ----------------------------------------------------------------------

def test_numbers_read_well():
    assert [num(x) for x in (12.5, 1200.0, 2 / 3, 0.125, -1e-12, 0.0004, 1234567.891, 99999.4567, -3.0)] == \
        ["12.5", "1200", "0.667", "0.125", "0", "0.0004", "1234568", "99999.5", "-3"]
    assert num(float("nan")) == "nan"
    assert direction((0, 0, 3)) == "+Z" and direction(Vector(0, -1, 0)) == "-Y"
    assert direction((1, 0, 1)) == "(0.7071, 0, 0.7071)" and direction((0, 0, 0)) == "(0, 0, 0)"
    assert placement(Placement((10, 0, 5))) == "(10, 0, 5) mm"
    assert placement(Placement((10, 0, 5), (0, 0, -1), 30)) == "(10, 0, 5) mm, 30° about -Z"
    assert property_label("AttachmentOffset") == "Attachment Offset"
    assert property_label("UseCustomVector") == "Use Custom Vector" and property_label("_Body") == "Body"


def test_property_values_as_text():
    sketch = Obj("Sketch", "Sketcher::SketchObject", "Hole sketch")
    pad = Obj("Pad", "PartDesign::Pad")
    assert display_value(None) == "—" and display_value("") == "—"
    assert display_value(True) == "Yes" and display_value(False) == "No"
    assert display_value(50, "App::PropertyPercent") == "50 %" and display_value(7) == "7"
    assert display_value(0.1 + 0.2) == "0.3"
    assert display_value(Quantity(10.0)) == "10 mm"
    assert display_value(Quantity(0.125)) == "0.125 mm"  # not FreeCAD's 0.13
    assert display_value(Quantity(45.0, "°")) == "45°"
    assert display_value(Quantity(1200.0, "mm^2")) == "1200 mm²"
    assert display_value(Vector(0, 0, 1), "App::PropertyDirection") == "+Z"
    assert display_value(Vector(1, 2, 3), "App::PropertyVectorDistance") == "(1, 2, 3) mm"
    assert display_value(Vector(1, 2, 3)) == "(1, 2, 3)"
    assert display_value(Rotation((0, 1, 0), 90)) == "90° about +Y" and display_value(Rotation()) == "none"
    assert display_value(sketch) == "Hole sketch"
    assert display_value((pad, ["Face6"])) == "Pad: Face6" and display_value((sketch, [""])) == "Hole sketch"
    assert display_value([pad, sketch]) == "Pad, Hole sketch"
    assert display_value([(pad, "Edge1"), (pad, ("Edge2", "Edge3"))]) == "Pad: Edge1, Pad: Edge2, Edge3"
    assert display_value(list(range(1, 10))) == "1, 2, 3, 4, 5, 6 +3 more"
    assert display_value([]) == "—" and display_value([(1, 2.0, 2.0)] * 3) == "3 items"
    assert display_value((1.0, 0.5, 0.0, 0.0), "App::PropertyColor") == "#ff8000"
    assert display_value("/tmp/a/b/sheet.svg", "App::PropertyFileIncluded") == "sheet.svg"
    assert display_value("x" * 1000).endswith("…") and len(display_value("x" * 1000)) == 300
    assert display_value({"a": 1, "b": 2}) == "2 entries"


# ----------------------------------------------------------------------
# faces and edges
# ----------------------------------------------------------------------

def test_faces_show_their_surface_and_measures():
    shape = plate_shape()
    assert flat({"rows": element_rows(shape, "Face2")}) == [
        ("Surface", "Plane"), ("Area", "1200 mm²"), ("Center", "(20, 15, 10) mm"), ("Normal", "+Z")]
    assert flat({"rows": element_rows(shape, "Face3")}) == [
        ("Surface", "Cylinder"), ("Area", "314.159 mm²"), ("Center", "(20, 15, 5) mm"), ("Radius", "5 mm"),
        ("Diameter", "10 mm"), ("Axis", "+Z"), ("Axis through", "(20, 15, 0) mm")]
    assert flat({"rows": element_rows(shape, "Face4")})[3:] == [
        ("Radius", "4 mm"), ("Diameter", "8 mm"), ("Sphere center", "(1, 2, 3) mm")]
    assert flat({"rows": element_rows(shape, "Face5")})[3:] == [
        ("Half angle", "45°"), ("Axis", "-Z"), ("Apex", "(5, 5, 20) mm")]


def test_edges_show_their_curve_and_measures():
    shape = plate_shape()
    assert flat({"rows": element_rows(shape, "Edge1")}) == [
        ("Curve", "Line"), ("Length", "40 mm"), ("Direction", "+X"), ("Start", "(0, 0, 10) mm"), ("End", "(40, 0, 10) mm")]
    # a full circle: no ends; an arc: its angle and ends
    assert flat({"rows": element_rows(shape, "Edge2")}) == [
        ("Curve", "Circle"), ("Length", "31.416 mm"), ("Radius", "5 mm"), ("Diameter", "10 mm"),
        ("Center", "(20, 15, 10) mm"), ("Axis", "+Z")]
    arc = flat({"rows": element_rows(shape, "Edge3")})
    assert arc[0] == ("Curve", "Arc") and ("Arc angle", "180°") in arc and arc[-2:] == [
        ("Start", "(2, 0, 0) mm"), ("End", "(-2, 0, 0) mm")]
    assert flat({"rows": element_rows(shape, "Edge4")}) == [
        ("Curve", "B-spline curve"), ("Length", "12.346 mm"), ("Closed", "No"), ("Start", "(0, 0, 0) mm"),
        ("End", "(3, 4, 0) mm")]


def test_missing_elements_are_errors():
    shape = plate_shape()
    with pytest.raises(ToolError, match="there is no Face9 \\(the shape has 5 faces\\)"):
        element_rows(shape, "Face9")
    with pytest.raises(ToolError, match="the shape has 0 vertices"):
        element_rows(shape, "Vertex1")
    with pytest.raises(ToolError, match="not a face, edge or vertex"):
        element_rows(shape, "Solid1")


# ----------------------------------------------------------------------
# objects
# ----------------------------------------------------------------------

def box():
    return Obj("Box", "Part::Box", "Plate", shape=plate_shape(), props={
        "Length": ("Box", "App::PropertyLength", Quantity(40.0)),
        "Width": ("Box", "App::PropertyLength", Quantity(30.0)),
        "Height": ("Box", "App::PropertyLength", Quantity(10.0)),
        "AttachmentOffset": ("Attachment", "App::PropertyPlacement", Placement()),
        "MapMode": ("Attachment", "App::PropertyEnumeration", "Deactivated"),
        "Secret": ("Box", "App::PropertyBool", True, ["Hidden"]),
        "CopilotMaterial": ("Copilot", "App::PropertyString", "Aluminium 6061"),
        "CopilotDensity": ("Copilot", "App::PropertyFloat", 2700.0, ["ReadOnly"]),
    }, expressions=[("Height", "Spreadsheet.H"), (".Placement.Base.x", "Length / 2")])


def test_an_object_shows_its_geometry_and_properties_in_freecads_groups():
    data = object_properties(box(), shape_of=lambda o: o.Shape)
    assert {k: data[k] for k in ("object", "label", "type", "icon", "element", "error")} == {
        "object": "Box", "label": "Plate", "type": "Part::Box", "icon": "primitive", "element": None, "error": ""}
    # its own settings first, then Attachment and Base, as FreeCAD groups them; hidden and data properties left out
    assert [s["id"] for s in data["sections"]] == ["overview", "group:Box", "group:Copilot", "group:Attachment",
                                                   "group:Base"]
    by_id = sections(data)
    assert by_id["overview"]["title"] == "Geometry"
    assert flat(by_id["overview"]) == [
        ("Size", "40 × 30 × 10 mm"), ("Volume", "11214.6 mm³"), ("Surface area", "2914.16 mm²"),
        ("Center of mass", "(20.1, 15, 5) mm"), ("Topology", "1 solid, 5 faces, 4 edges"),
        ("Material", "Aluminium 6061"), ("Mass", "30.28 g")]
    assert flat(by_id["group:Box"]) == [("Length", "40 mm"), ("Width", "30 mm"), ("Height", "10 mm")]
    assert flat(by_id["group:Attachment"]) == [("Attachment Offset", "(0, 0, 0) mm"), ("Map Mode", "Deactivated")]
    assert flat(by_id["group:Base"]) == [("Placement", "(10, 0, 5) mm, 30° about +Z")]  # empty Label2 left out
    rows = {r["name"]: r for s in data["sections"] for r in s["rows"]}
    assert rows["Height"]["expression"] == "= Spreadsheet.H"
    assert rows["Placement"]["expression"] == "Base.x = Length / 2"
    assert rows["Length"]["detail"] == "Length: The length of the thing" and rows["Height"]["detail"] == "Height"
    assert "expression" not in rows["Width"] and rows["Mass"]["detail"] == "density 2700 kg/m³"


def test_a_picked_face_comes_first():
    data = object_properties(box(), "Face3", shape_of=lambda o: o.Shape)
    assert data["element"] == "Face3"
    assert data["sections"][0]["id"] == "element" and data["sections"][0]["title"] == "Face 3"
    assert ("Diameter", "10 mm") in flat(data["sections"][0])
    assert data["sections"][1]["id"] == "overview"
    with pytest.raises(ToolError, match="no Edge12"):
        object_properties(box(), "Edge12", shape_of=lambda o: o.Shape)


def test_errors_sketches_meshes_and_groups():
    pocket = Obj("Pocket", "PartDesign::Pocket", shape=plate_shape(), state=["Invalid"],
                 status="Resulting shape is not a solid")
    assert object_properties(pocket, shape_of=lambda o: o.Shape)["error"] == "Resulting shape is not a solid"
    assert object_properties(Obj("Cut", "Part::Cut", shape=plate_shape(), state=["Error"]),
                             shape_of=lambda o: o.Shape)["error"] == "This object has an error."

    class Sketch(Obj):
        def getConstruction(self, i):
            return i == 3

    sketch = Sketch("Sketch", "Sketcher::SketchObject", shape=Shape(edges=[Edge(Line(), 1)] * 4),
                    Geometry=[object()] * 4, Constraints=[object()] * 10, FullyConstrained=True)
    sketch.Shape.Wires = [Wire(True)]
    data = object_properties(sketch, shape_of=lambda o: o.Shape)
    assert data["icon"] == "sketch" and data["sections"][0]["title"] == "Sketch"
    assert flat(data["sections"][0]) == [("Geometry", "4 elements (1 construction)"), ("Constraints", "10"),
                                         ("Status", "Fully constrained"), ("Wires", "1 closed, 0 open")]
    sketch.ConflictingConstraints = [2, 5]
    assert ("Status", "Conflicting constraints: 2, 5") in flat(object_properties(sketch, shape_of=lambda o: o.Shape)
                                                               ["sections"][0])

    class Mesh:
        CountPoints, CountFacets, BoundBox, Area, Volume = 8, 12, BoundBox(10, 10, 10), 600.0, -1000.0

        def isSolid(self):
            return True

    mesh = Obj("Mesh", "Mesh::Feature", Mesh=Mesh())
    data = object_properties(mesh, shape_of=lambda o: None)
    assert data["sections"][0]["title"] == "Mesh"
    assert flat(data["sections"][0]) == [("Points", "8"), ("Facets", "12"), ("Size", "10 × 10 × 10 mm"),
                                         ("Surface area", "600 mm²"), ("Volume", "1000 mm³"), ("Closed", "Yes")]
    with pytest.raises(ToolError, match="Mesh has no faces or edges"):
        object_properties(mesh, "Face1", shape_of=lambda o: None)

    origin = Obj("Origin", "App::Origin")
    pad = Obj("Pad", "PartDesign::Pad", shape=plate_shape())
    body = Obj("Body", "PartDesign::Body", shape=Shape(null=True), Group=[origin, pad])
    data = object_properties(body, shape_of=lambda o: o.Shape)
    assert data["icon"] == "body" and flat(data["sections"][0]) == [("Contents", "1 object")]
    with pytest.raises(ToolError, match="no Face1"):
        object_properties(body, "Face1", shape_of=lambda o: o.Shape)


def test_unreadable_properties_do_not_break_the_panel():
    class Broken(Obj):
        def getPropertyByName(self, prop):
            if prop == "Length":
                raise RuntimeError("broken link")
            return super().getPropertyByName(prop)

        def getGroupOfProperty(self, prop):
            raise RuntimeError("old FreeCAD")

    obj = Broken("Box", "Part::Box", shape=plate_shape(), props={"Length": ("Box", "App::PropertyLength", None)})
    del obj.Length
    data = object_properties(obj, shape_of=lambda o: o.Shape)
    rows = flat(sections(data)["group:Base"])
    assert rows[0] == ("Placement", "(10, 0, 5) mm, 30° about +Z")
    assert rows[1][0] == "Length" and rows[1][1].startswith("<unreadable:")


def test_measures_are_kept_until_the_geometry_changes(monkeypatch):
    import openfillet.scene.properties as props

    class Counted(Solid):
        reads = 0

        @property
        def Volume(self):
            Counted.reads += 1
            return 1000.0

        @Volume.setter
        def Volume(self, value):
            pass

    version = {"Box": "1"}
    monkeypatch.setattr(props, "measures_key", lambda obj: version[obj.Name])
    obj = box()
    obj.Shape.Solids = [Counted(0, (5, 5, 5))]
    cache = {}
    first = object_properties(obj, "Face2", shape_of=lambda o: o.Shape, cache=cache)
    reads = Counted.reads
    assert reads > 0 and ("Volume", "1000 mm³") in flat(sections(first)["overview"])
    # another face of the same object: the volume is not computed again, the mass still follows the material
    obj.CopilotDensity = 7850.0
    again = object_properties(obj, "Face3", shape_of=lambda o: o.Shape, cache=cache)
    assert Counted.reads == reads and sections(again)["overview"] == {**sections(first)["overview"], "rows": [
        *sections(first)["overview"]["rows"][:-1], {"name": "Mass", "value": "7.85 g", "detail": "density 7850 kg/m³"}]}
    version["Box"] = "2"  # the shape changed
    object_properties(obj, shape_of=lambda o: o.Shape, cache=cache)
    assert Counted.reads > reads and len(cache["properties_measures"]) == 2


def test_mesh_defects():
    class Mesh:
        CountPoints, CountFacets, BoundBox, Area, Volume = 8, 10, BoundBox(10, 10, 10), 500.0, 0.0

        def isSolid(self):
            return False

        def hasNonManifolds(self):
            return True

        def countNonUniformOrientedFacets(self):
            return 2

        def hasSelfIntersections(self):
            return False

    data = object_properties(Obj("Scan", "Mesh::Feature", Mesh=Mesh()), shape_of=lambda o: None)
    assert flat(data["sections"][0]) == [("Points", "8"), ("Facets", "10"), ("Size", "10 × 10 × 10 mm"),
                                         ("Surface area", "500 mm²"), ("Closed", "No"), ("Manifold", "No"),
                                         ("Normals", "2 flipped"), ("Self-intersections", "No")]
