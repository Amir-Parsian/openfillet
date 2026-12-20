"""External threads on drawings (drawing_threads): records, ISO 6410 lines and callout planning, no FreeCAD."""

import json
import types

from openfillet.tools import drawing_threads as dt
from openfillet.tools.drawing_geometry import dot, view_axes


class FakeProjector:
    def __init__(self, direction, xdir):
        self.axes = view_axes(direction, xdir)

    def __call__(self, p):
        x, y, _ = self.axes
        return (dot(p, x), dot(p, y))

    def direction(self, v):
        x, y, _ = self.axes
        return (dot(v, x), dot(v, y))


FRONT = FakeProjector((0, -1, 0), (1, 0, 0))  # looks along +Y: X right, Z up
TOP = FakeProjector((0, 0, 1), (1, 0, 0))  # looks down: X right, Y up
BOTTOM = FakeProjector((0, 0, -1), (1, 0, 0))

REC = {"kind": "external", "size": "M8", "designation": "M8-6g", "callout": "M8-6g × 15", "start": [0, 0, 40],
       "end": [0, 0, 25], "axis": [0, 0, -1], "major_diameter": 8.0, "minor_diameter": 6.4664}


def _obj(name, records, **kw):
    return types.SimpleNamespace(Name=name, CopilotThreads=json.dumps(records), **kw)


def test_parse_and_collect_external_threads():
    tapped = dict(REC, kind="tapped")
    broken = dict(REC, minor_diameter=9)
    assert [r["callout"] for r in dt.parse_threads(json.dumps([REC, tapped, broken]))] == ["M8-6g × 15"]
    assert dt.parse_threads("not json") == [] and dt.parse_threads(None) == []
    cut = _obj("Cut", [], OutListRecursive=[_obj("Shaft", [REC])])
    found = dt.external_threads([cut, _obj("Shaft2", [REC])])
    assert len(found) == 1 and found[0]["axis"] == (0.0, 0.0, -1.0)  # the same thread once


def test_iso_6410_lines():
    rec = dt.parse_threads([REC])[0]
    lines = dt.side_lines(rec, FRONT)
    xs = sorted(round(p1[0], 4) for p1, _p2 in lines["thin"])
    assert xs == [-3.2332, 3.2332] and all(p1[1] == 40 and p2[1] == 25 for p1, p2 in lines["thin"])
    (a, b), = lines["thick"]
    assert (a[1], b[1]) == (25, 25) and abs(abs(a[0] - b[0]) - 8) < 1e-9
    assert dt.side_lines(rec, TOP) == {"thin": [], "thick": []}
    assert dt.end_arc(rec, TOP) == ((0.0, 0.0), 3.2332, 90.0, 270.0)
    assert dt.end_arc(rec, BOTTOM) is None and dt.end_arc(rec, FRONT) is None  # the far end / the side


def test_callout_planning_finds_the_silhouette_across_the_shaft():
    rec = dt.parse_threads([REC])[0]
    # front view of a dia 8 shaft from z = 0 to 40: its outline's corners
    geom = types.SimpleNamespace(vertices=[(-4, 0), (4, 0), (-4, 40), (4, 40)])
    plan = dt.plan_callout(rec, FRONT, geom)
    assert plan == {"type": "DistanceX", "refs": ["Vertex2", "Vertex3"], "place": "bottom"}  # 0-based, at the start
    assert dt.plan_callout(rec, TOP, geom) is None
    assert dt.plan_callout(rec, FRONT, types.SimpleNamespace(vertices=[(-4, 0), (3, 40)])) is None
    side = FakeProjector((1, 0, 0), (0, 1, 0))  # looks along -X ... the shaft is vertical here too
    assert dt.plan_callout(rec, side, types.SimpleNamespace(vertices=[(-4, 40), (4, 40)]))["type"] == "DistanceX"
    lying = FakeProjector((1, 0, 0), (0, 0, 1))  # sheet X along Z: the shaft lies horizontally
    plan = dt.plan_callout(rec, lying, types.SimpleNamespace(vertices=[(40, -4), (40, 4)]))
    assert plan["type"] == "DistanceY" and plan["place"] == "left"
    assert dt.drawing_text(dict(rec, callout="M8x1-6g × 12")) == "M8×1-6g × 12"


def test_draw_threads_on_a_canvas():
    from openfillet.tools.drawing_sheet import THICK, THIN, Canvas

    rec = dt.parse_threads([REC])[0]
    c = Canvas(297, 210)
    assert dt.draw_threads(c, [rec], FRONT, 100, 100, 2.0, THIN, THICK) == 1
    widths = sorted(it["width"] for it in c.items)
    assert widths == [THIN, THIN, THICK]
    c = Canvas(297, 210)
    assert dt.draw_threads(c, [rec], TOP, 100, 100, 2.0, THIN, THICK) == 1
    assert c.items[0]["arc"] == (100.0, 100.0, 2 * 3.2332, 90.0, 270.0)
