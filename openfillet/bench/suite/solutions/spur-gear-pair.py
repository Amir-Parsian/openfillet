import FreeCAD as App

from openfillet.bench.solution_tools import tools

doc = App.ActiveDocument
run = tools()
pinion = run("add_standard_part", type="spur_gear", module=2, teeth=20, face_width=10, bore=8)["created"]["name"]
run("add_standard_part", type="spur_gear", module=2, teeth=40, face_width=10, bore=12, mesh_with=pinion)
