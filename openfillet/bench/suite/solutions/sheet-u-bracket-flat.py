import os

import FreeCAD as App

from openfillet.bench.solution_tools import tools

doc = App.ActiveDocument
workdir = globals()["workdir"]
run = tools()
part = run("sheet_metal", thickness=2, width=40, length=50, bend_radius=2, k_factor=0.4, material="aluminium 5052",
           flanges=[{"edge": "left", "height": 30}, {"edge": "right", "height": 30}],
           cutouts=[{"face": "base", "shape": "circle", "diameter": 6, "center": [20, 25]}])
run("export_flat_pattern", object=part["created"]["name"], path=os.path.join(workdir, "bracket-flat.dxf"))
