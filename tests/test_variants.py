"""Pure helpers of run_variants (no FreeCAD)."""

import pytest

from openfillet.agent.compaction import estimate_tools
from openfillet.agent.toolsets import GROUPS, ON_REQUEST, group_of
from openfillet.tools import build_registry
from openfillet.tools.registry import ToolError
from openfillet.tools import variant_tools as vt


def test_column_letters():
    assert [vt.column(i) for i in (0, 1, 25, 26, 27, 51, 52, 701, 702)] == \
        ["A", "B", "Z", "AA", "AB", "AZ", "BA", "ZZ", "AAA"]
    with pytest.raises(ValueError):
        vt.column(-1)


def test_parse_assignments():
    assert vt.parse_assignments(["width=30", " height = 20 mm ", "d=a=b"], "v") == \
        [("width", "30"), ("height", "20 mm"), ("d", "a=b")]
    for bad, msg in ((["width"], "name=value"), (["width="], "name=value"), (["2w=3"], "identifier"),
                     (["w=1", "w=2"], "twice")):
        with pytest.raises(ToolError, match=msg):
            vt.parse_assignments(bad, "variant 'x'")


def test_numbers_and_units():
    assert [vt.fmt_number(x) for x in (30.0, 2.5, -0.0, 1e-9, 0.1 + 0.2, 1234567.0)] == \
        ["30", "2.5", "0", "0", "0.3", "1234567"]
    assert vt.unit_of("=10 mm") == "mm" and vt.unit_of("45 deg") == "deg" and vt.unit_of("=2.5e1in") == "in"
    assert vt.unit_of("=7.85 g/cm^3") == "g/cm^3" and vt.unit_of("=12\u00b0") == "\u00b0"
    assert vt.unit_of("=3") == "" and vt.unit_of("=width / 2") == "" and vt.unit_of("") == ""
    assert vt.unit_of("=width * 2 mm") == ""


def test_sweep_values():
    assert vt.sweep_values(10, 20, count=3) == [10, 15, 20]
    assert vt.sweep_values(2, 5, step=2) == [2, 4, 5]  # the end point always runs
    assert vt.sweep_values(1, 2, step=0.25) == [1, 1.25, 1.5, 1.75, 2]
    assert vt.sweep_values(0.1, 0.3, step=0.1) == [0.1, 0.2, 0.3]  # no extra point from float noise
    assert vt.sweep_values(5, 1, step=2) == [5, 3, 1]
    assert vt.sweep_values(5, 1, count=2) == [5, 1]
    for kw, msg in (({}, "count"), ({"step": 0}, "positive"), ({"count": 1}, "at least 2"),
                    ({"count": 51}, "at most 50"), ({"step": 0.01}, "at most 50")):
        with pytest.raises(ToolError, match=msg):
            vt.sweep_values(0, 10, **kw)


def test_sweep_variants():
    assert vt.sweep_variants("width", [10, 12.5], "mm") == [
        ("width=10", [("width", "10 mm")]), ("width=12.5", [("width", "12.5 mm")])]
    assert vt.sweep_variants("n", [3], "") == [("n=3", [("n", "3")])]


def test_file_names():
    assert vt.file_stem("M6 x 20") == "M6_x_20"
    assert vt.file_stem("width=12.5") == "width_12.5"
    assert vt.file_stem("a/b\\c:d*?") == "a_b_c_d"
    assert vt.file_stem("...") == "variant" and len(vt.file_stem("x" * 200)) == 80
    assert vt.unique_stems(["a b", "a_b", "A B", "c"]) == {"a b": "a_b", "a_b": "a_b_2", "A B": "A_B_3", "c": "c"}


def test_formats():
    assert vt.normalise_formats(["STEP", ".stl", "step", "3mf", "dxf"]) == ["step", "stl", "3mf", "dxf"]
    with pytest.raises(ToolError, match="unknown export format"):
        vt.normalise_formats(["dwg"])


def test_merge_table():
    stored = [("S", {"w": "10"}), ("M", {"w": "20", "h": "3"})]
    new = [("m", [("h", "4")]), ("L", [("w", "30")])]
    table = vt.merge_table(stored, new)
    assert table == [("S", {"w": "10"}), ("M", {"w": "20", "h": "4"}), ("L", {"w": "30"})]
    assert stored[1][1]["h"] == "3"  # not changed in place
    assert vt.table_columns(table) == ["w", "h"]
    assert vt.table_columns([("x", {"b": "1", "a": "2"})], first=["a"]) == ["a", "b"]


def test_cell_value_and_summary():
    assert vt.cell_value(" 20 mm ") == "=20 mm" and vt.cell_value("=w/2") == "=w/2" and vt.cell_value("'x") == "'x"
    assert vt.summary_line([{"variant": "a", "ok": True}]) == "all 1 variants passed"
    assert vt.summary_line([{"variant": "a", "ok": True}, {"variant": "b", "ok": False}]) == \
        "1 of 2 variants failed: b"


def test_tool_is_compact_and_waits_for_load_tools():
    tool = build_registry().get("run_variants")
    assert tool is not None and tool.mutates
    assert estimate_tools([tool.spec()]) < 700
    assert group_of("run_variants") == "variants" and "variants" in ON_REQUEST and "variants" in GROUPS
