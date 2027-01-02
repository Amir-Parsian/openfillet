import FreeCAD as App
import Part

# a grip wider than it is thick, for a pull from the side, on feet that are as wide as it is
doc = App.ActiveDocument
V = App.Vector
handle = Part.makeBox(140, 16, 8, V(0, 7, 42))
for x in (0, 132):
    handle = handle.fuse(Part.makeBox(8, 16, 50, V(x, 7, 0)))
for x in (0, 120):
    handle = handle.fuse(Part.makeBox(20, 16, 5, V(x, 7, 0)))
doc.addObject("Part::Feature", "Handle").Shape = handle.removeSplitter()
