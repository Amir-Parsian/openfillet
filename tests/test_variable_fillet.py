"""variable_fillet and feature switches in variants: the parts that need no FreeCAD."""

import math

import pytest

from openfillet.agent.toolsets import group_of
from openfillet.tools import ToolError, build_registry
from openfillet.tools import variable_fillet as vf
from openfillet.tools import variant_features as features
from openfillet.tools import variant_more as vm


def test_radii_and_positions():
    assert vf.check_radii([2, 6], None) == ([2.0, 6.0], [0.0, 1.0])
    assert vf.check_radii([2, 6, 3], None)[1] == [0.0, 0.5, 1.0]
    assert vf.check_radii([2, 6, 3], [0.25])[1] == [0.0, 0.25, 1.0]
    assert vf.check_radii([2, 6, 3], [0, 0.25, 1])[1] == [0.0, 0.25, 1.0]
    for radii, positions, closed, message in (
            ([2], None, False, "at least two"), ([2, 0], None, False, "larger than 0"),
            ([1] * 13, None, False, "at most"), ([1, 2, 3], [0.5, 0.6], False, "positions"),
            ([1, 2, 3, 4], [0.6, 0.5], False, "increase"), ([1, 2, 3], [1.0], False, "increase"),
            ([1, 2], None, True, "closed loop")):
        with pytest.raises(ToolError, match=message):
            vf.check_radii(radii, positions, closed)
    assert vf.check_radii([1, 4, 1], None, True)[0] == [1, 4, 1]


def test_radius_between_points():
    radii, positions = [2.0, 6.0, 3.0], [0.0, 0.25, 1.0]
    assert [vf.radius_at(radii, positions, s) for s in (0, 0.125, 0.25, 0.625, 1)] == [2, 4, 6, 4.5, 3]


def test_circle_through_three_points():
    pts = [(1 + 5 * math.cos(a), 2 + 5 * math.sin(a), 3) for a in (0.1, 0.5, 1.4)]
    centre, radius = vf.circle_through(*pts)
    assert centre == pytest.approx([1, 2, 3]) and radius == pytest.approx(5)
    assert vf.circle_through((0, 0, 0), (1, 0, 0), (2, 0, 0)) is None


def test_search_for_the_largest_radius():
    found = vf.search_largest(lambda x: x <= 7.3, 6, 12)
    assert 7.25 <= found <= 7.3
    assert vf.search_largest(lambda x: x <= 0.5, 6, 12) == pytest.approx(0.5, rel=0.006)
    assert vf.search_largest(lambda x: False, 6, 12) is None
    clock = iter(range(100))
    assert vf.search_largest(lambda x: x <= 7.3, 6, 12, seconds=2, clock=lambda: next(clock)) is not None


def test_entries_put_each_radius_at_its_end_of_the_edge():
    pieces = [vf.Piece(0, 0.0, 0.5, vf.Step(4, False, 10)), vf.Piece(0, 0.5, 1.0, vf.Step(7, True, 10))]
    assert vf.entries(pieces, [2.0, 6.0, 3.0], [0, 0.5, 1]) == [(4, 2.0, 6.0), (7, 3.0, 6.0)]


def test_tool_group():
    assert build_registry().get("variable_fillet").mutates and group_of("variable_fillet") == "shaping"


# ----------------------------------------------------------------------------------------------
# features per variant
# ----------------------------------------------------------------------------------------------
def test_feature_states():
    assert [features.state(t, "x") for t in ("on", "Yes", "1", "OFF", "no", "FALSE")] == ["on"] * 3 + ["off"] * 3
    with pytest.raises(ToolError, match="'on' or 'off'"):
        features.state("maybe", "x")


def test_every_variant_gets_a_state_for_every_switched_feature():
    table = [("Plain", {"feature:Pocket": "off"}), ("L", {"width": "40"})]
    filled = features.fill_states(table, {"feature:Pocket": "on"})
    assert filled == [("Plain", {"feature:Pocket": "off"}), ("L", {"width": "40", "feature:Pocket": "on"})]
    assert table[1][1] == {"width": "40"}  # the input is left alone
    assert features.parameters_only(filled[1][1]) == {"width": "40"}


def test_csv_tables_and_reports_with_features():
    rows = vm.read_variant_csv("name,width,feature:Pocket\nS,10,off\nL,20,\n")
    assert rows == [("S", [("width", "10"), ("feature:Pocket", "off")]), ("L", [("width", "20")])]
    with pytest.raises(ToolError, match="feature:Name"):
        vm.read_variant_csv("name,side hole\nS,off\n")
    header, body = vm.report_rows([
        {"variant": "S", "values": {"width": "10"}, "features": {"Side hole": "off"}, "volume_mm3": 5, "ok": True},
        {"variant": "L", "values": {"width": "20"}, "features": {"Side hole": "on"}, "volume_mm3": 9, "ok": True}])
    assert header == ["Variant", "width", "Side hole", "volume_mm3", "Status"]
    assert body == [["S", "10", "off", "5", "ok"], ["L", "20", "on", "9", "ok"]]
