import FreeCAD as App
import Part

# a round tube, equally stiff whichever way it is pushed
doc = App.ActiveDocument
V = App.Vector
post = Part.makeBox(80, 80, 6, V(-40, -40, 0)).fuse(Part.makeCylinder(15, 192, V(0, 0, 4)))
post = post.fuse(Part.makeBox(40, 40, 4, V(-20, -20, 196)))
post = post.cut(Part.makeCylinder(12.5, 190, V(0, 0, 6)))
doc.addObject("Part::Feature", "Post").Shape = post.removeSplitter()
