"""Grids, CSV tables, limits, the best variant, changes, reports and goal seek for run_variants, without
FreeCAD."""

import pytest
from pytest import approx

from openfillet.tools import variant_more as vm
from openfillet.tools.registry import ToolError
from openfillet.tools.variant_tools import fmt_number


def test_grid_of_two_parameters():
    rows = vm.grid_variants(("wall", [1.5, 2], "mm"), ("ribs", [2, 3, 4], ""), fmt_number, 50)
    assert len(rows) == 6
    assert rows[0] == ("wall=1.5, ribs=2", [("wall", "1.5 mm"), ("ribs", "2")])
    assert rows[-1][0] == "wall=2, ribs=4"
    with pytest.raises(ToolError, match="at most 50"):
        vm.grid_variants(("a", list(range(10)), ""), ("b", list(range(6)), ""), fmt_number, 50)
    with pytest.raises(ToolError, match="another parameter"):
        vm.grid_variants(("a", [1], ""), ("a", [2], ""), fmt_number, 50)
    assert vm.value_list([1, "2.5"], "x", 5) == [1.0, 2.5]
    with pytest.raises(ToolError):
        vm.value_list([], "x", 5)


def test_csv_tables_and_removal():
    text = "name;width;height\nS;10;\nM;30;8 mm\n\nL;50;width / 5\n"
    rows = vm.read_variant_csv(text)
    assert rows == [("S", [("width", "10")]), ("M", [("width", "30"), ("height", "8 mm")]),
                    ("L", [("width", "50"), ("height", "width / 5")])]
    assert vm.read_variant_csv("variant,width\nA,1\n") == [("A", [("width", "1")])]
    with pytest.raises(ToolError, match="not a parameter"):
        vm.read_variant_csv("name,wall thickness\nA,1\n")
    with pytest.raises(ToolError, match="header"):
        vm.read_variant_csv("name,width\n")
    table = [("A", {"w": "1"}), ("B", {"w": "2"}), ("C", {"w": "3"})]
    kept, missing = vm.remove_variants(table, ["b", "Z"])
    assert [n for n, _ in kept] == ["A", "C"] and missing == ["Z"]


def test_limits_best_and_changes():
    limits = vm.parse_limits(["mass_g<=50", "size_z >= 10", "area_mm2=1200"])
    assert limits == {"mass_g": (None, 50.0), "size_z": (10.0, None), "area_mm2": (1200.0, 1200.0)}
    with pytest.raises(ToolError, match="should look like"):
        vm.parse_limits(["mass under 50"])
    with pytest.raises(ToolError, match="not measured"):
        vm.parse_limits(["stress<=3"])
    with pytest.raises(ToolError, match="both"):
        vm.parse_limits(["mass_g<=5", "mass_g>=6"])
    row = {"variant": "A", "ok": True, "mass_g": 55.0, "size": [40, 20, 8], "area_mm2": 1200}
    assert vm.limit_failures(row, limits) == ["mass_g 55 > 50", "size_z 8 < 10"]
    rows = [
        {"variant": "A", "ok": True, "mass_g": 40.0, "within_limits": True},
        {"variant": "B", "ok": True, "mass_g": 30.0, "within_limits": False},
        {"variant": "C", "ok": False, "mass_g": 10.0},
        {"variant": "D", "ok": True, "mass_g": 45.0},
    ]
    assert vm.pick_best(rows, "mass_g", "minimize")["variant"] == "A"
    assert vm.pick_best(rows, "mass_g", "maximize")["variant"] == "D"
    assert vm.pick_best(rows[1:3], "mass_g", "minimize") is None
    base = {"mass_g": 50.0, "size": [40, 20, 5], "volume_mm3": 4000}
    assert vm.changes({"mass_g": 55.0, "size": [40, 30, 5], "volume_mm3": 4000}, base) == {
        "mass_g": 10.0, "volume_mm3": 0.0, "size_x": 0.0, "size_y": 50.0, "size_z": 0.0}


def test_goal_seek_brackets_and_converges():
    calls = []

    def f(x):
        calls.append(x)
        return 2.0 * x ** 2  # mass of a square plate, say

    found = vm.goal_seek(f, 1.0, 10.0, 50.0, 0.01)
    assert found["reached"] and found["value"] == approx(5.0, abs=0.01) and len(calls) < 20
    assert found["steps"][0] == [1.0, 2.0]
    with pytest.raises(ToolError, match="not between"):
        vm.goal_seek(f, 1.0, 2.0, 50.0, 0.01)
    with pytest.raises(ToolError, match="fails at 1"):
        vm.goal_seek(lambda x: None if x < 2 else x, 1.0, 5.0, 3.0, 0.01)
    edge = vm.goal_seek(lambda x: x, 1.0, 5.0, 5.0, 0.01)
    assert edge["value"] == 5.0 and len(edge["steps"]) == 2
    stepped = vm.goal_seek(lambda x: 0.0 if x < 3.3 else 10.0, 0.0, 10.0, 5.0, 0.01)
    assert not stepped["reached"] and stepped["result"] in (0.0, 10.0)  # a jump: the closest side
    assert len(stepped["steps"]) <= vm.MAX_GOAL_STEPS


def test_reports():
    rows = [
        {"variant": "S", "values": {"width": "10"}, "ok": True, "size": [40, 10, 5], "volume_mm3": 2000,
         "within_limits": True},
        {"variant": "M|1", "values": {"width": "30", "height": "8"}, "ok": True, "size": [40, 30, 8],
         "volume_mm3": 9600, "within_limits": False, "limit_failures": ["volume_mm3 9600 > 5000"]},
        {"variant": "X", "values": {"width": "-1"}, "ok": False, "errors": ["Box: no solid"]},
    ]
    text = vm.report_csv(rows)
    lines = text.splitlines()
    assert lines[0] == "Variant,width,height,volume_mm3,size_x,size_y,size_z,Status"
    assert lines[1] == "S,10,,2000,40,10,5,ok"
    assert lines[2].endswith("outside limits: volume_mm3 9600 > 5000") and lines[3].endswith("failed: Box: no solid")
    md = vm.report_markdown(rows, "Bracket")
    assert md.startswith("# Variants: Bracket") and "M\\|1" in md
