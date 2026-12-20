import FreeCAD as App

from openfillet.bench.solution_tools import tools

doc = App.ActiveDocument
run = tools()
shaft = run("create_primitive", kind="cylinder", radius=5, height=60, label="Shaft")["created"]["name"]
side = run("get_topology", object=shaft, kind="faces", type_filter="Cylinder")["elements"][0]["name"]
end = run("get_topology", object=shaft, kind="faces", at="max_z")["elements"][0]["name"]
run("thread", object=shaft, face=side, size="M10", length=20, start_face=end)
run("hole", object=shaft, face=side, radial_positions=[[15, 0]], kind="plain", diameter=4, through_all=True)
