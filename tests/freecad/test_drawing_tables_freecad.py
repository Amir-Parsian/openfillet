"""Revision table, status stamp, view labels, hole table, tolerance table, edge notes, ANSI sheets, a
multi-page PDF, the release check and the tables as CSV, on a real drawing."""

import csv
import re

import test_drawing_freecad as base
from test_drawing_freecad import make_drawing

bracket = base.bracket  # the L bracket fixture


def test_sheet_tables_stamp_labels_and_exports(run, doc, bracket, tmp_path):
    page = make_drawing(run)["page"]
    run("add_dimensions", page=page)
    out = run("update_drawing", page=page, revisions=[{"description": "First issue", "by": "J. Doe"}],
              status="preliminary", view_labels=True, hole_table=True, tolerance_table=True, edge_notes=True)
    assert set(out["changed"]) >= {"revisions", "status", "view labels", "hole table", "tolerance table", "notes"}
    assert out["revisions"][0]["rev"] == "A" and out["title_block"]["revision"] == "A"
    assert out["status"] == "preliminary"
    tags = {r["tag"]: r for r in out["hole_table"]}
    # four counterbored holes seen from the top, numbered from the lower left; the wall's holes are not
    assert sorted(tags) == ["A1", "A2", "A3", "A4"] and "⌴" in tags["A1"]["size"]
    assert (tags["A1"]["x"], tags["A1"]["y"]) == ("12", "10") and (tags["A4"]["x"], tags["A4"]["y"]) == ("68", "32")
    assert "hole_table_left_out" in out
    assert out["tolerance_table"][0] == {"range": "0.5–3", "value": "±0.1"} and out["tolerance_table"][-1]["value"] == "±0.3"
    assert out["edge_notes"] == ["Fillets R5 unless otherwise specified.", "Break sharp edges 0.2 to 0.5 mm."]
    assert out["fits"], out.get("layout_problems")
    # a second revision: the next letter, the title block follows
    out = run("update_drawing", page=page, revisions=[{"description": "Holes moved"}])
    assert [r["rev"] for r in out["revisions"]] == ["A", "B"] and out["title_block"]["revision"] == "B"
    # exports draw it all
    svg = run("export_drawing", page=page, path=str(tmp_path / "d.svg"))["exported"]
    text = open(svg, encoding="utf-8").read()
    for word in ("REVISIONS", "HOLE TABLE", "PRELIMINARY", "FRONT VIEW", "ISOMETRIC VIEW", "A4", "ISO 2768-m"):
        assert word in text, word
    dxf = run("export_drawing", page=page, path=str(tmp_path / "d.dxf"))
    assert "SHEET_TABLES" in dxf["layers"]
    tables = run("export_drawing", page=page, path=str(tmp_path / "t.csv"))
    assert tables["tables"] == ["Hole table", "Revisions", "ISO 2768-m linear sizes (mm)"]
    with open(tables["exported"], newline="", encoding="utf-8") as fh:
        rows = list(csv.reader(fh))
    assert rows[0] == ["Hole table"] and rows[1] == ["Hole", "X", "Y", "Size"] and rows[2][0] == "A1"
    # FreeCAD's own page gets the tables as symbols
    labels = {o.Label for o in doc.getObject(page).Views}
    assert {"Revisions", "Hole table", "General tolerances", "Status"} <= labels
    # removing
    out = run("update_drawing", page=page, status="", hole_table=False, view_labels=False)
    assert "status" not in out and "hole_table" not in out


def test_release_check_ansi_sheet_and_all_pages(run, doc, bracket, tmp_path):
    first = run("create_drawing", sheet="ANSI B", views=["front", "top"])
    assert first["sheet"] == "ANSI B landscape"
    info = run("get_drawing_info", page=first["page"], check=True)["check"]
    assert not info["ok"]
    issues = " | ".join(info["issues"])
    assert "no drawing number" in issues and "no dimensions" in issues and "is not called out" in issues
    run("add_dimensions", page=first["page"])
    run("update_drawing", page=first["page"], title_block={"drawing_number": "BR-1", "material": "AlMg3",
                                                           "author": "J. Doe", "approved_by": "A. Smith"},
        status="approved")
    info = run("get_drawing_info", page=first["page"], check=True)["check"]
    assert info == {"ok": True, "issues": [], "text": "ready to release"}
    second = run("create_drawing", sheet="A4", views=["iso"], label="Iso sheet")
    pdf = run("export_drawing", path=str(tmp_path / "all.pdf"), all_pages=True)
    assert pdf["pages"] == [first["page"], second["page"]]
    data = open(pdf["exported"], "rb").read()
    assert b"/Count 2" in data and len(re.findall(rb"/Type /Page\b", data)) == 2
    assert run("get_drawing_info", page=second["page"])["title_block"]["sheet"] == "2 / 2"
    bad = run.raw("export_drawing", path=str(tmp_path / "all.svg"), all_pages=True)
    assert bad.is_error and "one PDF" in bad.text
