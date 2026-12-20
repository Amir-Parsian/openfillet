import FreeCAD as App

from openfillet.bench.solution_tools import tools

doc = App.ActiveDocument
run = tools()
corners = [[10, 10], [70, 10], [10, 50], [70, 50]]

base = run("create_primitive", kind="box", length=80, width=60, height=20, label="Base")["created"]["name"]
top = run("get_topology", object=base, kind="faces", aligned="+z", at="max_z")["elements"][0]["name"]
run("hole", object=base, face=top, positions=[[x, y, 20] for x, y in corners], size="M5", kind="tapped", depth=15)

plate = run("create_primitive", kind="box", length=80, width=60, height=10, position=[0, 0, 20],
            label="Plate")["created"]["name"]
top = run("get_topology", object=plate, kind="faces", aligned="+z", at="max_z")["elements"][0]["name"]
holes = run("hole", object=plate, face=top, positions=[[x, y, 30] for x, y in corners], size="M5",
            head="counterbore", through_all=True)["created"]["name"]
run("fasten", object=holes, screw="socket_head_cap_screw")
