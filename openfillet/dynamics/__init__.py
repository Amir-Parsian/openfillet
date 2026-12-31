"""Rigid-body dynamics in plain Python: how a mechanism moves over time under gravity, springs, motors
and contact, and the forces in its joints.

* :mod:`vec`: vectors, quaternions and 3 x 3 matrices on tuples.
* :mod:`collide`: convex hulls, spheres and rims, and where two of them touch.
* :mod:`concave`: a part's real shape, with its holes and hollows, and where it touches another.
* :mod:`engine`: bodies, joints, couplings between joints, mates, springs, loads, the time stepping and
  the recording of a run.

Nothing here imports FreeCAD; ``tools/dynamics_tools.py`` builds a world from an assembly.
"""

from .engine import (Axis, Body, Coupling, Joint, Load, Mate, Recording, SimulationError, Spring, World, run,
                     step_count)

__all__ = ["Axis", "Body", "Coupling", "Joint", "Load", "Mate", "Recording", "SimulationError", "Spring", "World",
           "run", "step_count"]
