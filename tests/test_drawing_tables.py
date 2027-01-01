"""Revision and hole tables, stamps, tolerance tables, view labels, edge notes, the release check, CSV,
ANSI sheets and multi-page PDFs, without FreeCAD."""

import csv
import io
import re
import zlib

import pytest

from openfillet.tools import drawing_sheet as sheet
from openfillet.tools import drawing_tables as tb
from openfillet.tools.registry import ToolError


def test_revisions():
    rows = tb.normalize_revisions([{"description": "First issue", "by": "JD"}], [], "2027-01-01")
    assert rows == [{"rev": "A", "description": "First issue", "date": "2027-01-01", "by": "JD"}]
    rows = tb.normalize_revisions([{"description": "Holes moved", "date": "2027-02-01"},
                                   {"rev": "a", "description": "First issue, corrected"}], rows, "2027-01-05")
    assert [r["rev"] for r in rows] == ["A", "B"] and rows[0]["description"] == "First issue, corrected"
    assert tb.next_revision([{"rev": "H"}]) == "J" and tb.next_revision([{"rev": "3"}]) == "4"
    assert tb.next_revision([{"rev": "Y"}]) == "YA"
    with pytest.raises(ToolError, match="description"):
        tb.normalize_revisions([{"rev": "C"}], rows, "2027-01-01")


def test_hole_table_rows_and_tolerance_table():
    groups = [{"callout": "4× Ø6.6 THRU ⌴ Ø11 ↧4", "radius": 3.3,
               "members": [((68, 32), (28, -9)), ((12, 10), (-28, -31)), ((68, 10), (28, -31)), ((12, 32), (-28, -9))]},
              {"callout": "2× M5 ↧8", "radius": 2.1, "members": [((40.126, 25), (0, -16)), ((50, 25), (10, -16))]}]
    rows = tb.hole_table_rows(groups)
    assert [(r["tag"], r["x"], r["y"]) for r in rows] == [
        ("A1", "12", "10"), ("A2", "68", "10"), ("A3", "12", "32"), ("A4", "68", "32"),
        ("B1", "40.13", "25"), ("B2", "50", "25")]
    assert rows[0]["size"] == "Ø6.6 THRU ⌴ Ø11 ↧4" and rows[4]["size"] == "M5 ↧8" and rows[0]["at"] == [-28, -31]
    with pytest.raises(ToolError, match="up to 40"):
        tb.hole_table_rows([{"callout": "50× Ø3", "members": [((i, 0), (i, 0)) for i in range(50)]}])
    title, rows = tb.tolerance_rows("ISO 2768-mK", 85)
    assert title == "ISO 2768-m linear sizes (mm)"
    assert [r["value"] for r in rows] == ["±0.1", "±0.1", "±0.2", "±0.3"] and rows[-1]["range"] == "30–120"
    assert tb.tolerance_rows("ISO 2768-v", 2)[1] == []  # v gives no tolerance below 3 mm
    assert tb.tolerance_rows("±0.1", 50) == ("", [])


def test_labels_notes_and_stamp():
    assert tb.view_label("front", 1.0, 1.0) == "FRONT VIEW"
    assert tb.view_label("iso", 0.5, 1.0) == "ISOMETRIC VIEW (1:2)"
    notes = tb.edge_notes([{"radius": 2, "count": 6}, {"radius": 5, "count": 2}],
                          [{"size": 1, "count": 3}, {"size": [1, 2], "count": 1}])
    assert notes == ["Fillets R2 unless otherwise specified.", "Chamfers 1 × 45° unless otherwise specified."]
    assert tb.edge_notes([], []) == ["Break sharp edges 0.2 to 0.5 mm."]
    merged = tb.merge_notes(["Deburr.", "Fillets R3 unless otherwise specified."], notes)
    assert merged == ["Deburr."] + notes
    w, h = tb.stamp_size("preliminary")
    assert w > 30 and h == 12
    assert tb.status_text("  for   approval ") == "for approval"


def test_blocks_are_placed_clear_of_each_other():
    meta = {"revisions": [{"rev": "A"}, {"rev": "B"}], "status": "preliminary",
            "hole_table": {"rows": [{"tag": "A1"}] * 4}, "tolerance_table": {"rows": [{}] * 4}}
    w, h = sheet.sheet_size("A3")
    blocks = tb.extra_blocks(w, h, 51.0, meta)
    f, title = sheet.frame_rect(w, h), sheet.title_block_rect(w, h)
    assert blocks["revisions"].y1 == f.y1 and blocks["revisions"].x1 == f.x1
    assert blocks["hole_table"].y0 == 55 and blocks["tolerance_table"].y0 == blocks["hole_table"].y1 + tb.GAP
    assert blocks["status"].x1 == title.x0 - tb.GAP
    rects = [r for k, r in blocks.items() if k != "_top"]
    for i, a in enumerate(rects):
        assert a.inside(f)
        for b in rects[i + 1:]:
            assert not a.overlaps(b)
    # A4 portrait: no room left of the title block, so the stamp goes on the stack
    w, h = sheet.sheet_size("A4", "portrait")
    assert "status_stack" in tb.extra_blocks(w, h, 51.0, {"status": "approved"})


def test_release_check():
    info = {"title_block": {"drawing_number": "D-1", "material": "S235", "author": "JD", "approved_by": "",
                            "general_tolerance": "ISO 2768-m", "revision": "A"},
            "dimensions": [{"name": "Dimension001", "value": 80}, {"name": "Dimension002", "problem": "edge gone"}],
            "layout_problems": ["Front overlaps Top"], "missing_callouts": ["2× M5 ↧8"], "status": "preliminary",
            "revisions": [{"rev": "A"}, {"rev": "B"}], "assembly": True, "parts_list": False}
    res = tb.check_drawing(info)
    assert not res["ok"] and res["issues"] == [
        "the title block has no approved by", "dimension Dimension002: edge gone", "Front overlaps Top",
        "2× M5 ↧8 is not called out", "an assembly drawing without a parts list",
        "the title block's revision (A) is not the last in the revision table (B)", "status is PRELIMINARY"]
    good = dict(info, dimensions=info["dimensions"][:1], layout_problems=[], missing_callouts=[], status="Approved",
                revisions=[{"rev": "A"}], assembly=False, title_block=dict(info["title_block"], approved_by="AS"))
    assert tb.check_drawing(good) == {"ok": True, "issues": [], "text": "ready to release"}


def test_tables_csv():
    meta = {"parts_list": {"rows": [{"item": "1", "label": "Plate", "quantity": "1", "material": "S235", "mass": "0.2"}]},
            "revisions": [{"rev": "A", "description": "First issue", "date": "2027-01-01", "by": "JD"}]}
    text, names = tb.tables_csv(meta)
    rows = list(csv.reader(io.StringIO(text)))
    assert names == ["Parts list", "Revisions"]
    assert rows[:3] == [["Parts list"], ["Item", "Part", "Qty", "Material", "Mass (kg)"], ["1", "Plate", "1", "S235", "0.2"]]
    assert rows[3] == [] and rows[4] == ["Revisions"]
    with pytest.raises(ToolError, match="no tables"):
        tb.tables_csv({})


def test_ansi_sheets_and_multi_page_pdf():
    assert sheet.sheet_size("ANSI B") == (431.8, 279.4) and sheet.sheet_size("ansi  a", "portrait") == (215.9, 279.4)
    pages = []
    for size in ("A4", "ANSI B"):
        c = sheet.Canvas(*sheet.sheet_size(size))
        sheet.draw_sheet(c, {"title": size})
        pages.append(c)
    data = sheet.to_pdf_pages(pages, title="Set")
    assert data.startswith(b"%PDF-1.4") and b"/Count 2" in data
    assert len(re.findall(rb"/Type /Page\b", data)) == 2
    boxes = re.findall(rb"/MediaBox \[0 0 ([\d.]+) ([\d.]+)\]", data)
    assert [round(float(w)) for w, _h in boxes] == [842, 1224]
    streams = re.findall(rb"stream\n(.*?)\nendstream", data, re.S)
    assert b"(ANSI B) Tj" in zlib.decompress(streams[1])
    one = sheet.to_pdf(pages[0])
    assert b"/Count 1" in one and b"xref" in one
