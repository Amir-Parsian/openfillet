"""Mass properties, part freedom, patterns and hole alignment for assemblies, without FreeCAD."""

import math

import pytest
from pytest import approx

from openfillet.tools import assembly_more as am
from openfillet.tools.registry import ToolError


def box_inertia(m, a, b, c):
    return [[m * (b * b + c * c) / 12, 0, 0], [0, m * (a * a + c * c) / 12, 0], [0, 0, m * (a * a + b * b) / 12]]


def test_two_boxes_combine_by_the_parallel_axis_theorem():
    one = (2.0, (0.0, 0.0, 0.0), box_inertia(2.0, 10, 10, 10))
    two = (2.0, (100.0, 0.0, 0.0), box_inertia(2.0, 10, 10, 10))
    m, c, inertia = am.combine([one, two])
    assert m == 4.0 and c == approx((50, 0, 0))
    own = 2.0 * 200 / 12
    assert inertia[0][0] == approx(2 * own)
    assert inertia[1][1] == approx(2 * (own + 2.0 * 50 ** 2)) and inertia[2][2] == approx(inertia[1][1])
    assert am.about_axis(inertia, m, c, (0, 0, 0), (0, 0, 1)) == approx(inertia[2][2] + 4.0 * 50 ** 2)
    assert am.about_axis(inertia, m, c, (0, 0, 0), (1, 0, 0)) == approx(inertia[0][0])  # the axis runs through c
    shifted = am.shift_inertia(inertia, m, (0, 0, 10))
    assert shifted[0][0] == approx(inertia[0][0] + 400) and shifted[0][2] == approx(0)
    with pytest.raises(ToolError, match="no mass"):
        am.combine([(0.0, (0, 0, 0), box_inertia(0, 1, 1, 1))])


def test_principal_moments_of_a_turned_tensor():
    d = [3.0, 5.0, 9.0]
    t = math.radians(30)
    rot = [[math.cos(t), -math.sin(t), 0], [math.sin(t), math.cos(t), 0], [0, 0, 1]]
    m = [[sum(rot[i][k] * d[k] * rot[j][k] for k in range(3)) for j in range(3)] for i in range(3)]
    values, axes = am.eigen_symmetric(m)
    assert values == approx(d)
    assert axes[0] == approx((math.cos(t), math.sin(t), 0), abs=1e-9)
    assert axes[2] == approx((0, 0, 1), abs=1e-9)


def test_part_freedom_follows_joints_to_ground():
    parts = ["Base", "Lid", "Pin", "Loose", "Pair1", "Pair2"]
    joints = [("Hinge", "Base", "Lid", 5), ("Fix", "Lid", "Pin", 6), ("J", "Pair1", "Pair2", 6)]
    out = am.part_freedom(parts, ["Base"], joints)
    assert out["Base"]["state"] == "grounded" and out["Base"]["dof_estimate"] == 0
    assert out["Lid"] == {"state": "held", "dof_estimate": 0, "joints": ["Hinge", "Fix"]}
    assert out["Pin"]["state"] == "held" and out["Pin"]["dof_estimate"] == 0
    assert out["Loose"] == {"state": "free", "dof_estimate": 6, "joints": []}
    assert out["Pair1"]["state"] == "floating"
    assert am.part_freedom(["A", "B"], ["A"], [("R", "A", "B", 5)])["B"]["dof_estimate"] == 1


def test_linear_and_circular_patterns():
    assert am.linear_offsets(3, 10, (2, 0, 0)) == [approx((10, 0, 0)), approx((20, 0, 0))]
    grid = am.linear_offsets(2, 10, (1, 0, 0), 2, 5, (0, 1, 0))
    assert grid == [approx((10, 0, 0)), approx((0, 5, 0)), approx((10, 5, 0))]
    with pytest.raises(ToolError, match="at least 2"):
        am.linear_offsets(1, 10, (1, 0, 0))
    with pytest.raises(ToolError, match="parallel"):
        am.linear_offsets(2, 10, (1, 0, 0), 2, 5, (2, 0, 0))
    assert am.circular_angles(6) == approx([60, 120, 180, 240, 300])
    assert am.circular_angles(3, 90) == approx([45, 90])
    with pytest.raises(ToolError):
        am.circular_angles(4, 400)
    assert am.rotate_point((10, 0, 5), (0, 0, 0), (0, 0, 1), 90) == approx((0, 10, 5), abs=1e-12)
    assert am.rotate_point((10, 0, 0), (5, 0, 0), (0, 0, 2), 180) == approx((0, 0, 0), abs=1e-12)


def _hole(part, x, y, r=3.3, start=0.0, end=10.0, axis=(0, 0, 1), z=0.0):
    return {"part": part, "label": part, "point": (x, y, z), "axis": axis, "radius": r, "start": start, "end": end}


def test_hole_pairs_find_offset_and_size_mismatches():
    holes = [
        _hole("Plate", 0, 0), _hole("Bracket", 0.5, 0, z=10.0),  # offset 0.5: binds
        _hole("Plate", 40, 0), _hole("Bracket", 40, 0, r=2.5, z=10.0),  # tapped under a clearance hole
        _hole("Plate", 80, 0), _hole("Bracket", 80, 0, z=10.0),  # fine
        _hole("Plate", 120, 0), _hole("Bracket", 120, 0, z=30.0),  # too far along the axis
        _hole("Plate", 160, 0), _hole("Bracket", 170, 0, z=10.0),  # too far apart: not meant to line up
    ]
    pairs = am.hole_pairs(holes, [("Bracket", "Plate")])
    assert [p["status"] for p in pairs] == ["offset", "size", "aligned"]
    assert pairs[0]["axis_offset"] == approx(0.5) and pairs[0]["passage"] == approx(6.1)
    assert pairs[1]["diameters"] == [6.6, 5.0]
    assert am.hole_pairs(holes, []) == []  # the parts do not touch
    flipped = [_hole("A", 0, 0), _hole("B", 0.2, 0, axis=(0, 0, -1), z=20.0, start=0, end=10)]
    assert am.hole_pairs(flipped, [("A", "B")])[0]["status"] == "offset"
