"""Flow analysis (CFD) in plain Python around the OpenFOAM programs.

* :mod:`fluids`: density and viscosity of air, water and other fluids.
* :mod:`geometry`: the stream's frame, surfaces as triangles, STL and sharp edges for the mesher.
* :mod:`case`: what is solved (stream or openings, mesh plan) and the OpenFOAM dictionaries for it.
* :mod:`openfoam`: finding an installed OpenFOAM and running its programs.
* :mod:`results`: reading what the solver wrote: forces, pressures, the mesh and its fields.

Nothing here imports FreeCAD; ``tools/cfd_tools.py`` reads the part and runs the analysis.
"""
