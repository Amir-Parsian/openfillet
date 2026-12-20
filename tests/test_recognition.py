"""Feature recognition without FreeCAD: standard sizes of hole diameters, hole patterns, and the tools'
registration."""

import math

from openfillet.agent.toolsets import GROUPS, ON_REQUEST
from openfillet.tools import build_registry
from openfillet.tools import recognition as rc
from openfillet.web.features import FEATURES


def labels(d):
    return [m["label"] for m in rc.standard_matches(d)]


def test_diameters_match_the_hole_tables():
    assert labels(6.6) == ["M6 clearance (normal)"]
    assert labels(3.4) == ["M3 clearance (normal)"]
    assert labels(6.8)[0] == "M8 tap drill"
    assert labels(0.201 * 25.4) == ["1/4-20 UNC tap drill"]
    assert labels(0.196 * 25.4) == ["#8 clearance (normal)"]  # once, not for UNC and UNF
    assert labels(6.65) == []
    assert labels(7.0) == ["M6 clearance (loose)", "M8x1 tap drill"]


def test_the_likeliest_size_depends_on_the_hole():
    # 9 mm: an M8 clearance hole (normal) or an M10x1 tap drill; fine threads are rarer
    assert rc.pick_standard(9.0, through=True)[0]["label"] == "M8 clearance (normal)"
    best, also = rc.pick_standard(9.0, through=False)
    assert best["label"] == "M8 clearance (normal)" and also == ["M10x1 tap drill"]
    # 4.2 mm: blind -> M5 tap drill, through -> M3.5 clearance (loose)
    assert rc.pick_standard(4.2, through=False)[0]["label"] == "M5 tap drill"
    assert rc.pick_standard(4.2, through=True)[0]["label"] == "M3.5 clearance (loose)"
    # a counterbore makes it a clearance hole, and the standard counterbore confirms the size
    best, _ = rc.pick_standard(6.6, True, {"type": "counterbore", "diameter": 11.0, "depth": 6.4})
    assert best["kind"] == "clearance" and best["head_standard"] == "ISO 4762"
    best, _ = rc.pick_standard(6.6, True, {"type": "counterbore", "diameter": 14.0, "depth": 6.4})
    assert best["label"] == "M6 clearance (normal)" and "head_standard" not in best
    best, _ = rc.pick_standard(5.5, True, {"type": "countersink", "diameter": 11.4, "angle": 90})
    assert best["label"] == "M5 clearance (normal)" and best["head_standard"] == "ISO 10642"
    assert rc.pick_standard(4.0, True) == (None, [])


def test_patterns():
    pcd = [(25 + 20 * math.cos(a), 25 + 20 * math.sin(a), 10) for a in [k * math.pi / 3 for k in range(6)]]
    p = rc.find_pattern(pcd, (0, 0, -1))
    assert p == {"count": 6, "pcd": 40.0, "center": [25.0, 25.0, 10.0], "type": "circular", "angle_step": 60.0}
    uneven = [(25 + 20 * math.cos(a), 25 + 20 * math.sin(a), 0) for a in (0, 1.0, 2.5)]
    p = rc.find_pattern(uneven, (0, 0, 1))
    assert p["type"] == "circle" and p["pcd"] == 40.0
    grid = [(x, y, 0) for x in (5, 25, 45) for y in (5, 35)]
    p = rc.find_pattern(grid, (0, 0, 1))
    assert p["type"] == "grid" and p["count"] == 6 and sorted(p["pitch"]) == [20, 30]
    square = [(x, y, 0) for x in (0, 30) for y in (0, 30)]
    p = rc.find_pattern(square, (0, 0, 1))
    assert p["type"] == "grid" and p["pcd"] == round(30 * math.sqrt(2), 4)
    row = [(x, 3, 0) for x in (5, 15, 25, 35)]
    assert rc.find_pattern(row, (0, 0, 1))["pitch"] == 10
    assert rc.find_pattern([(0, 0, 0), (1, 0, 0), (5, 0, 0)], (0, 0, 1))["spacings"] == [1, 4]
    # holes on a side face: the plane is perpendicular to the axis
    side = [(0, y, z) for y in (10, 30) for z in (5, 15)]
    assert rc.find_pattern(side, (1, 0, 0))["type"] == "grid"
    assert rc.find_pattern([(0, 0, 0), (3, 4, 0)], (0, 0, 1)) == {"type": "pair", "spacing": 5.0}
    assert rc.find_pattern([(0, 0, 0)], (0, 0, 1)) is None
    assert rc.find_pattern([(0, 0, 0), (7, 1, 0), (2, 9, 0), (13, 4, 0), (1, 1, 0)], (0, 0, 1)) is None
    assert rc.describe_pattern({"type": "circular", "pcd": 24.0}) == "evenly on a 24 PCD"


def test_tools_are_registered_and_offered():
    reg = build_registry()
    rf = reg.get("recognize_features")
    assert not rf.mutates and rf.parameters["required"] == ["object"]
    rh = reg.get("record_recognized_holes")
    assert rh.mutates
    assert GROUPS["recognition"][1] == ("recognize_features", "record_recognized_holes")
    assert "recognition" in ON_REQUEST
    named = {t for f in FEATURES for t in f.tools}
    assert {"recognize_features", "record_recognized_holes"} <= named
