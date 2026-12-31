import FreeCAD as App
import Part
import Sketcher

__import__("PartDesign")  # registers the PartDesign feature types
doc = App.ActiveDocument

# The state after both turns: the width parameter is 100 mm, and the holes followed it.
V = App.Vector
sheet = doc.addObject("Spreadsheet::Sheet", "Params")
sheet.set("A1", "width")
sheet.set("B1", "=100 mm")
sheet.setAlias("B1", "width")
doc.recompute()

body = doc.addObject("PartDesign::Body", "Plate")
xy = [f for f in body.Origin.OriginFeatures if f.Role == "XY_Plane"][0]


def sketch_on_xy(name, z):
    sketch = body.newObject("Sketcher::SketchObject", name)
    support = "AttachmentSupport" if hasattr(sketch, "AttachmentSupport") else "Support"
    setattr(sketch, support, [(xy, "")])
    sketch.MapMode = "FlatFace"
    sketch.AttachmentOffset = App.Placement(V(0, 0, z), App.Rotation())
    return sketch


def named(sketch, name, *args):
    sketch.renameConstraint(sketch.addConstraint(Sketcher.Constraint(*args)), name)


# the outline: a rectangle from the origin whose width is the parameter
outline = sketch_on_xy("PlateSketch", 0)
corners = [V(0, 0, 0), V(100, 0, 0), V(100, 50, 0), V(0, 50, 0)]
for i in range(4):
    outline.addGeometry(Part.LineSegment(corners[i], corners[(i + 1) % 4]))
for i in range(4):
    outline.addConstraint(Sketcher.Constraint("Coincident", i, 2, (i + 1) % 4, 1))
    outline.addConstraint(Sketcher.Constraint("Horizontal" if i % 2 == 0 else "Vertical", i))
outline.addConstraint(Sketcher.Constraint("Coincident", 0, 1, -1, 1))  # a corner on the origin
named(outline, "width", "DistanceX", 0, 1, 0, 2, 100)
named(outline, "height", "DistanceY", 1, 1, 1, 2, 50)
outline.setExpression("Constraints.width", "Params.width")
plate = body.newObject("PartDesign::Pad", "Pad")
plate.Profile = outline
plate.Length = 6
outline.Visibility = False
doc.recompute()

# the holes: a sketch on the top face; the two on the right are placed from the width
holes = sketch_on_xy("HoleSketch", 6)
for x, y in ((10, 10), (90, 10), (10, 40), (90, 40)):
    holes.addGeometry(Part.Circle(V(x, y, 0), V(0, 0, 1), 2.5))
for i in (1, 2, 3):
    holes.addConstraint(Sketcher.Constraint("Equal", 0, i))
named(holes, "hole_diameter", "Diameter", 0, 5)
named(holes, "edge_x", "DistanceX", -1, 1, 0, 3, 10)
named(holes, "edge_y", "DistanceY", -1, 1, 0, 3, 10)
holes.addConstraint(Sketcher.Constraint("Horizontal", 0, 3, 1, 3))
holes.addConstraint(Sketcher.Constraint("Vertical", 0, 3, 2, 3))
holes.addConstraint(Sketcher.Constraint("Horizontal", 2, 3, 3, 3))
holes.addConstraint(Sketcher.Constraint("Vertical", 1, 3, 3, 3))
named(holes, "spacing_x", "DistanceX", 0, 3, 1, 3, 80)
named(holes, "spacing_y", "DistanceY", 0, 3, 2, 3, 30)
holes.setExpression("Constraints.spacing_x", "Params.width - 2 * Constraints.edge_x")
holes.setExpression("Constraints.spacing_y", "PlateSketch.Constraints.height - 2 * Constraints.edge_y")
pocket = body.newObject("PartDesign::Pocket", "Holes")
pocket.Profile = holes
pocket.Type = "ThroughAll"
holes.Visibility = False
body.Tip = pocket
doc.recompute()

answer = "The hole centres are now 80 mm apart along X (it was 60 mm); along Y they are still 30 mm apart."
