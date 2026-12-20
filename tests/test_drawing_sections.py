"""Offset and aligned section views: planning the cutting path and drawing the cutting line (no FreeCAD)."""

import math

import pytest

from openfillet.tools import drawing_sections as sect
from openfillet.tools import drawing_sheet as ds
from openfillet.tools.drawing_dxf import to_dxf
from openfillet.tools.registry import ToolError


def approx(a, b, tol=1e-9):
    return all(abs(x - y) <= tol for x, y in zip(a, b))


# ----------------------------------------------------------------------
# planning
# ----------------------------------------------------------------------

def test_offset_path_with_two_steps():
    # left to right across the part, stepping back (h smaller) and forward again
    plan = sect.plan_path([(-50, 0), (-10, 0), (-10, -8), (12, -8), (12, 3), (60, 3)])
    assert plan["kind"] == "offset"
    assert plan["steps"] == [-10, 12]
    assert plan["legs"] == [{"h": 0, "lo": None, "hi": -10}, {"h": -8, "lo": -10, "hi": 12},
                            {"h": 3, "lo": 12, "hi": None}]
    assert sect.seams(plan) == [-10, 12]
    assert sect.levels(plan) == [0, -8, 3]
    assert [e["arrow"] for e in plan["ends"]] == [(0.0, -1.0), (0.0, -1.0)]


def test_offset_path_given_right_to_left_is_the_same_cut():
    a = sect.plan_path([(-50, 0), (-10, 0), (-10, -8), (60, -8)])
    b = sect.plan_path([(60, -8), (-10, -8), (-10, 0), (-50, 0)])
    assert a["legs"] == b["legs"] and a["steps"] == b["steps"]


def test_repeated_points_and_straight_runs_are_merged():
    plan = sect.plan_path([(-50, 0), (-30, 0), (-30, 0), (-10, 0), (-10, -4), (-10, -8), (60, -8)])
    assert plan["corners"] == [(-50, 0), (-10, 0), (-10, -8), (60, -8)]


def test_aligned_path_revolves_the_inclined_leg():
    # a flange: the main leg runs left from the centre, the other leg goes up-right at 60 degrees
    c60, s60 = math.cos(math.radians(60)), math.sin(math.radians(60))
    plan = sect.plan_path([(-40, 0), (0, 0), (40 * c60, 40 * s60)])
    assert plan["kind"] == "aligned"
    assert plan["center"] == (0, 0)
    assert approx(plan["main"], (-1, 0)) and approx(plan["other"], (c60, s60))
    assert math.degrees(plan["alpha"]) == pytest.approx(-60.0)
    # revolving the inclined leg by alpha puts it in line with the main leg (pointing away from it)
    o = sect._rot(plan["other"], plan["alpha"])
    assert approx(o, (1, 0))
    # its own removed side, revolved, is the section's removed side (+h)
    assert approx(sect._rot(plan["n_other"], plan["alpha"]), (0, 1))
    assert approx(plan["ends"][1]["arrow"], (-plan["n_other"][0], -plan["n_other"][1]))
    assert plan["ends"][0]["arrow"] == (0.0, -1.0)
    assert sect.seams(plan) == [0] and sect.levels(plan) == [0]


def test_aligned_path_main_leg_may_come_last():
    plan = sect.plan_path([(30, -30), (0, 0), (50, 0)])
    assert plan["kind"] == "aligned"
    assert approx(plan["main"], (1, 0))
    assert approx(sect._rot(plan["other"], plan["alpha"]), (-1, 0))
    assert plan["ends"][1]["arrow"] == (0.0, -1.0)
    assert not approx(plan["ends"][0]["arrow"], (0.0, -1.0))


@pytest.mark.parametrize("points, words", [
    ([(0, 0), (10, 0)], "3 or more"),
    ([(0, 0), (10, 0), (20, 0)], "straight line"),
    ([(0, 0), (10, 0), (5, 0)], "doubles back"),
    ([(0, 0), (10, 0), (10, 5), (0, 5)], "one way"),
    ([(0, 0), (10, 0), (10, 5), (20, 5), (25, 9)], "aligned section has exactly one bend"),
    ([(0, 0), (10, 3), (20, 0)], "perpendicular to 'normal'"),
])
def test_bad_paths_say_what_to_do(points, words):
    with pytest.raises(ToolError) as exc:
        sect.plan_path(points)
    assert words in str(exc.value)


def test_frame_is_right_handed_and_round_trips():
    # front view (looking along -Y, direction (0,-1,0)), cutting plane normal +X
    t, n, d = sect.frame((1.0, 0.0, 0.0), (0.0, -1.0, 0.0))
    assert sect._cross3(t, n) == pytest.approx(d)
    p = (3.0, 7.0, -2.0)
    q = sect.to_plane(p, (t, n, d))
    back = sect.from_plane(q, (t, n, d), depth=sect._dot3(p, d))
    assert back == pytest.approx(p)
    assert sect.plane_dir((0.0, 1.0), (t, n, d)) == pytest.approx(n)


def test_record_round_trip():
    fr = sect.frame((0.0, 1.0, 0.0), (0.0, 0.0, 1.0))
    pts = [(-10, 5, 0), (20, 5, 0), (20, 15, 0), (90, 15, 0)]
    plan = sect.plan_path([sect.to_plane(p, fr) for p in pts])
    rec = sect.record(plan, pts, (0, 1, 0), (0, 0, 1), "View", "SectionCut", "B", [1.0])
    assert rec["kind"] == "offset" and rec["letter"] == "B"
    assert sect.plan_of(rec)["legs"] == plan["legs"]
    assert "offset section B-B through 4 points" == sect.describe(rec)


# ----------------------------------------------------------------------
# the cutting line
# ----------------------------------------------------------------------

def test_extend_end_reaches_just_past_the_view():
    box = (-40.0, 40.0, -25.0, 25.0)
    assert sect.extend_end((0.0, 0.0), (10.0, 0.0), box, 5.0) == pytest.approx((45.0, 0.0))
    assert sect.extend_end((0.0, 0.0), (200.0, 0.0), box, 5.0) == pytest.approx((45.0, 0.0))  # pulled back in
    e = sect.extend_end((0.0, 0.0), (10.0, 10.0), box, 0.0)  # leaves through the top edge
    assert e == pytest.approx((25.0, 25.0))
    assert sect.extend_end((0.0, 50.0), (10.0, 50.0), box, 5.0) == (10.0, 50.0)  # outside: left alone


def _paths(canvas):
    return [it for it in canvas.items if it["kind"] == "path"]


def test_cutting_path_has_thick_strokes_at_ends_and_steps():
    c = ds.Canvas(200, 150)
    pts = [(20, 50), (60, 50), (60, 40), (120, 40)]
    sect.draw_cutting_path(c, pts, [(0, -1), (0, -1)], "A")
    paths = _paths(c)
    chain = [p for p in paths if p["dash"]]
    thick = [p for p in paths if p["width"] == 0.7 and not p["dash"]]
    assert len(chain) == 3  # one per leg
    assert len(thick) == 2 + 2 * 2  # both ends, both sides of the two corners
    texts = [it["text"] for it in c.items if it["kind"] == "text"]
    assert texts == ["A", "A"]
    arrows = [p for p in paths if p.get("fill")]
    assert len(arrows) == 2
    # arrows point down (the viewing direction): their tips are below the line ends
    assert all(max(y for seg in a["segs"] for y in seg[2::2]) < 50 for a in arrows)


def test_corner_strokes_never_overrun_a_short_step():
    c = ds.Canvas(200, 150)
    sect.draw_cutting_path(c, [(20, 50), (60, 50), (60, 48), (120, 48)], [(0, -1), (0, -1)], "B")
    for p in _paths(c):
        if p["width"] == 0.7:
            xs = [v for seg in p["segs"] for v in seg[1::2]]
            ys = [v for seg in p["segs"] for v in seg[2::2]]
            if max(xs) - min(xs) < 1e-9:  # a stroke along the 2 mm step
                assert max(ys) - min(ys) <= 1.0 + 1e-9


def test_cutting_path_exports_to_every_writer():
    c = ds.Canvas(200, 150)
    with c.on("ANNOTATION"):
        sect.draw_cutting_path(c, [(20, 50), (60, 50), (90, 80)], [(0, -1), (0.7, -0.7)], "C")
    svg = ds.to_svg(c)
    assert svg.count(">C</text>") == 2
    assert ds.to_pdf(c).startswith(b"%PDF")
    data, counts = to_dxf(c)
    assert counts.get("TEXT", 0) + counts.get("MTEXT", 0) >= 2


def test_on_seam():
    assert sect.on_seam((5.0, -10.0), (5.0, 20.0), (5.0, 0.0), (0.0, 1.0), 1e-3)
    assert not sect.on_seam((5.0, -10.0), (6.0, 20.0), (5.0, 0.0), (0.0, 1.0), 1e-3)
    assert not sect.on_seam((5.0, 0.0), (9.0, 0.0), (5.0, 0.0), (0.0, 1.0), 1e-3)
