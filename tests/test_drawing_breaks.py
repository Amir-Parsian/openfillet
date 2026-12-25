"""Broken views: planning the breaks, true lengths across them and the break lines (no FreeCAD)."""

import json

import pytest

from openfillet.tools import drawing_breaks as brk
from openfillet.tools import drawing_sheet as ds
from openfillet.tools.drawing_dxf import to_dxf
from openfillet.tools.registry import ToolError


def test_plan_one_break():
    plan = brk.plan_breaks((0, 500), [(100, 400)], gap=10)
    assert plan["breaks"] == [{"a": 100.0, "b": 400.0, "start": 100.0, "extra": 290.0}]
    assert plan["short_extent"] == [0.0, 210.0]
    assert brk.shifts(plan) == [(0.0, 100.0, 0.0), (400.0, 500.0, 290.0)]


def test_plan_two_breaks_sorted_and_default_gap():
    plan = brk.plan_breaks((0, 1000), [(600, 900), (100, 400)])
    assert [b["a"] for b in plan["breaks"]] == [100, 600]
    gap = plan["gap"]
    assert gap == pytest.approx(brk.GAP_FRACTION * 400)  # of what is left: 1000 - 600
    second = plan["breaks"][1]
    assert second["start"] == pytest.approx(600 - (300 - gap))
    assert plan["short_extent"][1] == pytest.approx(1000 - 2 * (300 - gap))


@pytest.mark.parametrize("ranges, words", [
    ([], "at least one"),
    ([(0, 100)], "inside the part"),
    ([(100, 500)], "inside the part"),
    ([(100, 100)], "removes nothing"),
    ([(100, 300), (250, 400)], "overlap"),
    ([(100, 102)], "shorter than the gap"),
    ([(1, 2, 3)], "[from, to]"),
])
def test_bad_breaks_say_what_to_do(ranges, words):
    with pytest.raises(ToolError) as exc:
        brk.plan_breaks((0, 500), ranges, gap=5)
    assert words in str(exc.value)


def test_to_true_maps_shortened_coordinates():
    plan = brk.plan_breaks((0, 500), [(100, 400)], gap=10)
    b, g = plan["breaks"], plan["gap"]
    assert brk.to_true(50, b, g) == 50
    assert brk.to_true(100, b, g) == 100  # the end of the first piece
    assert brk.to_true(110, b, g) == 400  # the start of the second
    assert brk.to_true(210, b, g) == 500
    assert brk.to_true(105, b, g) == pytest.approx(250)  # inside the gap: proportional


def _info(plan, axis=(1, 0, 0)):
    return json.loads(json.dumps(brk.view_info(plan, axis)))  # as stored on the view


def test_true_measure_in_a_view():
    # a 500 mm bar along X, shown 0..210 shortened; the front view's centre is at the bar's middle
    plan = brk.plan_breaks((0, 500), [(100, 400)], gap=10)
    info = _info(plan)
    a2 = brk.axis_in_view(info, (1, 0, 0), (0, 0, 1))
    assert a2 == (1.0, 0.0)
    bounds = (-105.0, 105.0, -10.0, 10.0)
    c = brk.view_offset(bounds, a2, info["umin"])
    assert c == -105.0
    # overall length between the two end vertices
    assert brk.true_measure((-105, -10), (105, -10), "DistanceX", info, a2, c) == (pytest.approx(500), True)
    # a hole position on the first piece does not span the break
    assert brk.true_measure((-105, 0), (-85, 0), "DistanceX", info, a2, c) == (pytest.approx(20), False)
    # a height is not affected
    assert brk.true_measure((-105, -10), (105, 10), "DistanceY", info, a2, c) == (pytest.approx(20), False)
    # aligned: the along-axis part is lengthened
    value, spans = brk.true_measure((-105, -10), (105, 10), "Distance", info, a2, c)
    assert spans and value == pytest.approx((500 ** 2 + 20 ** 2) ** 0.5)
    assert brk.gap_lines(info, a2, c) == [pytest.approx(-5.0), pytest.approx(5.0)]


def test_true_measure_with_axis_pointing_left_or_up():
    plan = brk.plan_breaks((0, 500), [(100, 400)], gap=10)
    info = _info(plan)
    # a back view: X points left on the sheet
    a2 = brk.axis_in_view(info, (-1, 0, 0), (0, 0, 1))
    assert a2 == (-1.0, 0.0)
    c = brk.view_offset((-105.0, 105.0, -10.0, 10.0), a2, info["umin"])
    assert brk.true_measure((105, 0), (-105, 0), "DistanceX", info, a2, c)[0] == pytest.approx(500)
    # axis along Z in a front view: vertical on the sheet
    infoz = _info(plan, (0, 0, 1))
    a2z = brk.axis_in_view(infoz, (1, 0, 0), (0, 0, 1))
    assert a2z == (0.0, 1.0)
    cz = brk.view_offset((-10.0, 10.0, -105.0, 105.0), a2z, infoz["umin"])
    assert brk.true_measure((0, -105), (0, 105), "DistanceY", infoz, a2z, cz)[0] == pytest.approx(500)
    # an end view (looking along the axis) has no break
    assert brk.axis_in_view(info, (0, 1, 0), (0, 0, 1)) is None


def test_read_view_info():
    class V:
        CopilotBreak = json.dumps({"axis": [1, 0, 0], "gap": 5, "umin": 0, "breaks": []})

    class W:
        pass

    class Bad:
        CopilotBreak = "{not json"

    assert brk.read_view_info(V())["gap"] == 5
    assert brk.read_view_info(W()) is None and brk.read_view_info(Bad()) is None


def test_local_span_and_on_line():
    pts = [(-5.0, -10.0), (-5.0, 10.0), (-5.0, 3.0), (20.0, 30.0)]
    assert brk.local_span(pts, (1.0, 0.0), -5.0, 1e-3) == (-10.0, 10.0)
    assert brk.local_span(pts, (1.0, 0.0), 7.0, 1e-3) is None
    assert brk.on_line((-5, -10), (-5, 10), (1.0, 0.0), -5.0, 1e-3)
    assert not brk.on_line((-5, -10), (5, -10), (1.0, 0.0), -5.0, 1e-3)


def test_break_line_has_one_zigzag_and_overruns():
    c = ds.Canvas(100, 100)
    with c.on("ANNOTATION"):
        brk.draw_break_line(c, (50.0, 40.0), (50.0, 60.0))
    paths = [it for it in c.items if it["kind"] == "path"]
    assert len(paths) == 5
    assert all(p["width"] == ds.THIN and not p["dash"] for p in paths)
    ys = [v for p in paths for seg in p["segs"] for v in seg[2::2]]
    xs = [v for p in paths for seg in p["segs"] for v in seg[1::2]]
    assert min(ys) == pytest.approx(40 - brk.OVERRUN) and max(ys) == pytest.approx(60 + brk.OVERRUN)
    assert max(xs) - min(xs) == pytest.approx(2 * brk.ZIG)
    assert ds.to_svg(c).count("<path") + ds.to_svg(c).count("<line") >= 5
    _data, counts = to_dxf(c)
    assert sum(counts.values()) >= 5


def test_degenerate_break_line_is_skipped():
    c = ds.Canvas(100, 100)
    brk.draw_break_line(c, (5.0, 5.0), (5.0, 5.0))
    assert not c.items


def test_break_styles():
    assert brk.choose_style(None, True) == "s" and brk.choose_style("auto", False) == "zigzag"
    assert brk.choose_style("zigzag", True) == "zigzag" and brk.choose_style("S", True) == "s"
    with pytest.raises(ToolError, match="round bars"):
        brk.choose_style("s", False)
    with pytest.raises(ToolError, match="style"):
        brk.choose_style("wavy", True)
    plan = brk.plan_breaks((0, 500), [(100, 400)], gap=10)
    plan["breaks"][0]["style"] = "s"
    info = brk.view_info(plan, (1, 0, 0))
    assert info["breaks"][0]["style"] == "s"
    assert brk.gap_styles(info) == [("s", 1.0), ("s", -1.0)]
    del info["breaks"][0]["style"]  # drawings made before S-breaks
    assert brk.gap_styles(info) == [("zigzag", 1.0), ("zigzag", -1.0)]


def test_s_break_bulges_into_the_gap_on_one_half_only():
    c = ds.Canvas(100, 100)
    brk.draw_s_break(c, (50.0, 40.0), (50.0, 60.0), (1.0, 0.0), gap=20.0)
    paths = [it for it in c.items if it["kind"] == "path"]
    assert len(paths) == 2 and all(p["width"] == ds.THIN for p in paths)

    def pts(p):
        return [(seg[1], seg[2]) for seg in p["segs"]]

    s_curve, lobe = pts(paths[0]), pts(paths[1])
    assert s_curve[0] == pytest.approx((50, 40)) and s_curve[-1] == pytest.approx((50, 60))  # no overrun
    lower = [x for x, y in s_curve if y < 50 - 1e-9]
    upper = [x for x, y in s_curve if y > 50 + 1e-9]
    depth = brk.S_DEPTH * 20
    assert max(lower) == pytest.approx(50 + depth) and min(lower) >= 50 - 1e-9  # towards the gap
    assert min(upper) == pytest.approx(50 - depth) and max(upper) <= 50 + 1e-9  # back into the material
    assert max(x for x, _y in lobe) == pytest.approx(50 + 0.35 * depth)  # closes the lobe
    # a narrow gap limits the bulge, so the two ends never cross
    c2 = ds.Canvas(100, 100)
    brk.draw_s_break(c2, (50.0, 40.0), (50.0, 60.0), (-1.0, 0.0), gap=2.0)
    xs = [seg[1] for it in c2.items for seg in it["segs"]]
    assert min(xs) == pytest.approx(50 - brk.S_GAP * 2.0)
    c3 = ds.Canvas(100, 100)
    brk.draw_s_break(c3, (5.0, 5.0), (5.0, 5.0), (1.0, 0.0), gap=2.0)
    assert not c3.items
