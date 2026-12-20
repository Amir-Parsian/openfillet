import FreeCAD as App

from openfillet.bench.solution_tools import tools

doc = App.ActiveDocument
run = tools()
plate = run("create_primitive", kind="box", length=60, width=40, height=8, label="Plate")["created"]["name"]
top = run("get_topology", object=plate, kind="faces", aligned="+z", at="max_z")["elements"][0]["name"]
run("add_text", object=plate, face=top, text="PN-1042", mode="engrave", height=6, depth=0.5, position=[30, 20, 8])
