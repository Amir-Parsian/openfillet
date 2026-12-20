"""The suite's custom checks that need no FreeCAD geometry: flat-pattern DXFs and thread records."""

import json
import types

from openfillet.bench.suite import checks as S
from openfillet.drawing2d.dxf import write_dxf
from openfillet.drawing2d.geometry import Circle, Line


def _rect(w, h, layer="OUTLINE"):
    pts = [(0, 0), (w, 0), (w, h), (0, h)]
    return [Line(pts[i], pts[(i + 1) % 4], layer) for i in range(4)]


def test_flat_pattern_dxf(tmp_path):
    ents = _rect(92.7965, 50) + [Circle((46.4, 25), 3.0, "OUTLINE"), Line((5, -10), (5, 60), "BEND")]
    (tmp_path / "flat.dxf").write_text(write_dxf(ents), encoding="utf-8")
    env = types.SimpleNamespace(workdir=str(tmp_path))
    ok, detail = S.flat_pattern_dxf(env, "flat.dxf", [92.7965, 50], circles=[6])
    assert ok, detail  # the bend line past the outline is not part of the blank's size
    ok, detail = S.flat_pattern_dxf(env, "flat.dxf", [50, 92.7965])
    assert ok  # either way round
    ok, detail = S.flat_pattern_dxf(env, "flat.dxf", [100, 50])
    assert not ok and "expected 100 x 50" in detail
    ok, detail = S.flat_pattern_dxf(env, "flat.dxf", [92.7965, 50], circles=[6, 5])
    assert not ok and "no 5 mm circle" in detail
    assert S.flat_pattern_dxf(env, "missing.dxf", [1, 1]) == (False, "missing.dxf was not written")


def test_thread_record():
    rec = {"kind": "external", "size": "M10", "length": 20.0, "start": [0, 0, 60], "axis": [0, 0, -1],
           "callout": "M10-6g × 20"}
    objs = [types.SimpleNamespace(Name="Box"), types.SimpleNamespace(Name="Shaft", CopilotThreads=json.dumps([rec]))]
    env = types.SimpleNamespace(doc=types.SimpleNamespace(Objects=objs))
    ok, detail = S.thread_record(env, "M10", length=20, start=[0, 0, 60], axis=[0, 0, -1])
    assert ok and "Shaft" in detail
    assert not S.thread_record(env, "M10", length=15)[0]
    assert not S.thread_record(env, "M10", start=[0, 0, 0])[0]
    ok, detail = S.thread_record(env, "M8")
    assert not ok and "found: external M10" in detail
