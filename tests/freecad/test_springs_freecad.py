"""The solids of extension_spring and torsion_spring: size, volume, one valid solid."""

import json
import math

import pytest
from pytest import approx


def _shape(doc, out):
    obj = doc.getObject(out["created"]["name"])
    assert obj.Shape.isValid() and len(obj.Shape.Solids) == 1
    return obj.Shape


@pytest.mark.parametrize("d, outer, turns, left", [(1, 9, 20, False), (2, 10, 6.5, False), (0.5, 6.5, 12.25, True)])
def test_extension_spring(run, doc, d, outer, turns, left):
    import FreeCAD

    out = run("extension_spring", wire_diameter=d, outer_diameter=outer, body_turns=turns, left_hand=left)
    shape = _shape(doc, out)
    assert shape.Volume == approx(math.pi * d * d / 4 * out["wire_length"], rel=0.01)
    bb = shape.optimalBoundingBox()
    assert bb.ZLength == approx(out["overall_length"], abs=0.02) and bb.Center.z == approx(0, abs=0.01)
    # free length: between the insides of the hooks on the axis
    import Part

    on_axis = shape.common(Part.makeLine(FreeCAD.Vector(0, 0, 0), FreeCAD.Vector(0, 0, 500))).Vertexes
    assert min(v.Z for v in on_axis) == approx(out["free_length"] / 2, abs=0.02)
    assert json.loads(doc.getObject(out["created"]["name"]).CopilotSpring)["body_turns"] == turns


def test_extension_hook_keeps_clear_of_the_last_coil(ctx):
    from openfillet.tools import springs as sp

    for index in (4, 6, 9, 12):
        design = sp.extension_design(1, index, 8)
        points = sp.helix_points(1, index, 8, per_turn=90)
        _bend, loop, _ = sp.hook_shape(sp.Wire(1, index, 0, 0, 0, 0, "", []))
        top = design["free_length"] / 2 + 0.5 - loop
        t = sp.HOOK_SWEEP
        end_angle = math.atan2(points[-1][1], points[-1][0]) + math.atan2(2 * min(2, 0.35 * index), index)
        end = (loop * math.cos(t) * math.cos(end_angle), loop * math.cos(t) * math.sin(end_angle),
               top + loop * math.sin(t))
        assert min(math.dist(end, p) for p in points) > 1.0, index


def test_torsion_spring(run, doc):
    out = run("torsion_spring", wire_diameter=1, inner_diameter=7, body_turns=5.25, leg1=20, leg2=12, moment=150,
              pin_diameter=6, position=[0, 0, 10])
    shape = _shape(doc, out)
    assert shape.Volume == approx(math.pi / 4 * out["wire_length"], rel=0.01)
    assert shape.optimalBoundingBox().ZMin > 10 - 4.2
    # the long leg ends 20 mm along the tangent from the coil's 4 mm radius
    assert max(math.hypot(v.X, v.Y) for v in shape.Vertexes) == approx(math.hypot(20, 4), abs=0.6)
    left = run("torsion_spring", wire_diameter=1, mean_diameter=8, body_turns=4, leg1=15, left_hand=True)
    assert _shape(doc, left).Volume == approx(math.pi / 4 * left["wire_length"], rel=0.01)
    calc = run("torsion_spring", wire_diameter=1, mean_diameter=8, body_turns=4, leg1=15, angle=30, model=False)
    assert "created" not in calc and calc["working"]["angle_deg"] == approx(30)
    doc.undo()
    assert len([o for o in doc.Objects if "CopilotSpring" in o.PropertiesList]) == 1
