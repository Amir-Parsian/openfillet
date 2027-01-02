import FreeCAD as App
import Part

# a back plate and a top plate with two webs at the sides: the webs carry the load down and, apart from each
# other, also one from the side or on a corner
doc = App.ActiveDocument
V = App.Vector
bracket = Part.makeBox(5, 40, 80).fuse(Part.makeBox(120, 40, 5, V(0, 0, 75)))
for y in (0, 36):
    web = Part.Face(Part.makePolygon([V(0, y, 10), V(0, y, 80), V(120, y, 80), V(120, y, 73), V(0, y, 10)]))
    bracket = bracket.fuse(web.extrude(V(0, 4, 0)))
doc.addObject("Part::Feature", "Bracket").Shape = bracket.removeSplitter()
