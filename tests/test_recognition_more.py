"""Part kinds and stock, turned profiles, bends, draft, hole walls, mating holes, datums, face lookup and
reports for recognize_features, without FreeCAD."""

import pytest

from openfillet.tools import recognition_more as rm
from openfillet.tools.costing import bar_size
from openfillet.tools.registry import ToolError


def test_only_face_lookup_and_datum():
    assert rm.check_only(["Holes", "fillet", "walls"]) == {"holes", "fillets", "thin_walls"}
    assert rm.check_only([]) is None
    with pytest.raises(ToolError, match="not a feature kind"):
        rm.check_only(["gears"])
    out = {"holes": [{"id": "H1", "standard": "M6 clearance (normal)", "faces": ["Face4", "Face5"]}],
           "fillets": [{"radius": 2, "kind": "outside", "faces": ["Face7"]}],
           "pockets": [{"kind": "pocket", "floor": "Face9", "depth": 3, "size": [10, 5]}]}
    assert rm.features_with_face(out, "face5") == [{"feature": "hole", "id": "H1", "standard": "M6 clearance (normal)"}]
    assert rm.features_with_face(out, "Face9")[0]["feature"] == "pocket"
    assert rm.features_with_face(out, "Face1") == []
    with pytest.raises(ToolError):
        rm.features_with_face(out, "Edge3")
    box = ((10, 0, -5), (30, 20, 5))
    assert rm.datum_point("corner", box) == (10, 0, -5) and rm.datum_point("center", box) == (20, 10, 0)
    assert rm.from_datum([[15, 5, 5]], (10, 0, -5)) == [[5, 5, 10]]


def test_part_kinds_and_stock():
    assert rm.is_sheet(volume=2000, area=2 * 1000 + 260, thickness=2)
    assert not rm.is_sheet(volume=150000, area=26000, thickness=15)
    assert rm.classify([40, 30, 36], 0.1, 0.6, 0.9, 2.0, 1, True) == "sheet_metal"
    assert rm.classify([30, 30, 50], 0.95, 0.6, 0.3, None, 0, False) == "turned"
    assert rm.classify([100, 60, 5], 0.0, 0.6, 1.0, 5.0, 0, True) == "plate"
    assert rm.classify([50, 40, 30], 0.0, 0.6, 1.0, 30.0, 0, False) == "prismatic"
    assert rm.classify([50, 40, 30], 0.2, 0.6, 0.1, None, 0, False) == "freeform"
    assert rm.stock("turned", [30, 30, 50], 30, 50, bar_size=bar_size)["text"] == "round bar 32 x 53"
    assert rm.stock("plate", [100, 60, 4.8], thickness=4.8)["text"] == "plate 5 thick, 106 x 66"
    assert rm.stock("sheet_metal", [40, 30, 36], thickness=1.5)["thickness"] == 1.5
    assert rm.stock("prismatic", [50, 40, 30])["size"] == [56, 46, 36]
    assert rm.plate_thickness(105) == 110


def test_turned_profile_grooves_chamfers_and_tapers():
    segs = [("cylinder", 1, 10, 20, 20), ("cylinder", 11.5, 30, 20, 20), ("cylinder", 10, 11.5, 18, 18),
            ("cylinder", 30, 50, 30, 30), ("cone", 1, 0, 20, 18), ("cone", 50, 60, 30, 20)]
    p = rm.profile(segs)
    assert p["length"] == 60
    assert [(s["diameter"], s["length"]) for s in p["diameters"]] == [(20, 9), (20, 18.5), (30, 20)]
    assert p["grooves"] == [{"diameter": 18, "width": 1.5, "depth": 1, "at": 10}]
    assert p["chamfers"] == [{"from": 0, "to": 1, "diameters": [18, 20], "size": 1}]
    assert p["tapers"][0]["length"] == 10 and p["tapers"][0]["diameters"] == [30, 20]
    assert rm.describe_profile(p).startswith("turned 60 long: D20 x 9, D20 x 18.5, D30 x 20; 1 groove(s)")
    # a long neck between shoulders is a diameter, not a groove; split faces of one diameter merge
    neck = rm.profile([("cylinder", 0, 10, 30, 30), ("cylinder", 10, 40, 20, 20), ("cylinder", 40, 50, 30, 30),
                       ("cylinder", 50, 55, 30, 30)])
    assert "grooves" not in neck and [s["length"] for s in neck["diameters"]] == [10, 30, 15]
    assert rm.profile([]) == {}


def test_bends_and_draft():
    assert rm.bend_groups([(2, 90.0), (2.0, 89.99999), (3, 45)]) == [
        {"radius": 2, "angle": 90, "count": 2}, {"radius": 3, "angle": 45, "count": 1}]
    assert rm.draft_angle((1, 0, 0), (0, 0, 1)) == pytest.approx(0)
    assert rm.draft_angle((0, 0, -1), (0, 0, 1)) == pytest.approx(90)
    assert rm.draft_angle((0.9950, 0, 0.0998), (0, 0, 2)) == pytest.approx(5.73, abs=0.01)
    rows = [{"face": "Face1", "angle": 0.0}, {"face": "Face2", "angle": 0.5}, {"face": "Face3", "angle": 90.0},
            {"face": "Face4", "angle": 80, "undercut": True}]
    d = rm.draft_summary(rows, 1.0, (0, 0, 5))
    assert d["pull"] == [0, 0, 1] and d["no_draft"] == ["Face1"] and d["low_draft"] == [{"face": "Face2", "angle": 0.5}]
    assert d["undercuts"] == ["Face4"] and not d["ok"]
    assert d["text"] == "draft: 1 face(s) without draft, 1 with less than 1°, 1 undercut"
    assert rm.draft_summary(rows[2:3], 1.0, (0, 0, 1))["ok"]
    with pytest.raises(ToolError):
        rm.draft_angle((1, 0, 0), (0, 0, 0))


def test_hole_walls():
    assert rm.box_gap((0, 0, 0, 1, 1, 1), (3, 0, 0, 4, 1, 1)) == 2
    assert rm.box_gap((0, 0, 0, 1, 1, 1), (0.5, 0.5, 0.5, 2, 2, 2)) == 0
    assert rm.box_gap((0, 0, 0, 1, 1, 1), (4, 5, 0, 5, 6, 1)) == 5
    row = {"id": "H2", "diameter": 6.6, "wall": {"min": 1.2, "to": "Face3"}}
    assert "only 1.2 mm" in rm.hole_wall_note(row)
    assert rm.hole_wall_note({"id": "H1", "diameter": 6.6, "wall": {"min": 4, "to": "Face3"}}) is None


def _row(id_, kind, size, positions, axis=(0, 0, -1), diameter=5.5, standard=None):
    return {"id": id_, "kind": kind, "positions": positions, "axis": list(axis), "diameter": diameter,
            "standard": standard or "%s %s" % (size, kind), "_match": {"size": size}}


def test_mating_holes():
    mine = [_row("H1", "clearance", "M5", [[10, 10, 10], [50, 10, 10], [10, 30, 10], [50, 30, 10]])]
    theirs = [_row("H1", "tapped", "M5", [[10, 10, 0], [50, 10, 0], [10, 30, 0], [50.3, 30, 0]], axis=(0, 0, 1),
                   diameter=4.2)]
    m = rm.match_holes(mine, theirs)
    assert m["pairs"] == [{"hole": "H1", "mate": "H1", "count": 3, "fits": True,
                           "fit": "M5 screw through the clearance hole into the tapped one"}]
    assert m["misaligned"] == [{"hole": "H1", "mate": "H1", "position": [50, 30, 10], "off_by": 0.3}]
    assert m["unmatched"] == [] and m["mate_unmatched"] == []
    assert m["text"].startswith("3 x H1 on H1: M5 screw") and "1 misaligned (up to 0.3 mm)" in m["text"]
    far = rm.match_holes(mine[:1], [_row("H9", "tapped", "M6", [[90, 90, 0]], diameter=5)])
    assert len(far["unmatched"]) == 4 and len(far["mate_unmatched"]) == 1
    assert rm.fit_text(_row("a", "clearance", "M6", []), _row("b", "tapped", "M5", []))[0] is False
    assert rm.fit_text(_row("a", "tapped", "M6", []), _row("b", "tapped", "M6", []))[0] is False
    assert "bolt and nut" in rm.fit_text(_row("a", "clearance", "M6", []), _row("b", "clearance", "M6", []))[1]
    assert "dowel" in rm.fit_text(_row("a", "plain", None, [], diameter=6), _row("b", "plain", None, [], diameter=6))[1]


def test_reports():
    out = {"summary": ["4 x M6 clearance (normal), through"],
           "holes": [{"id": "H1", "count": 1, "standard": "M6 clearance (normal)", "diameter": 6.6, "type": "simple",
                      "through": True, "positions": [[10, 10, 5]], "faces": ["Face7"], "wall": {"min": 3.7, "to": "Face1"}}],
           "fillets": [{"radius": 2, "kind": "outside", "shape": "edge", "count": 4, "faces": ["Face2"]}],
           "chamfers": [{"size": [1, 2], "count": 1, "faces": ["Face3"]}],
           "part": {"kind": "plate", "size": [100, 60, 5], "stock": {"text": "plate 5 thick, 106 x 66"}}}
    text = rm.report_csv(out).splitlines()
    assert text[0] == "Feature,Id,Count,Size,Details,Faces"
    assert text[1] == 'hole,H1,1,M6 clearance (normal),"simple; through; wall 3.7; at (10, 10, 5)",Face7'
    assert text[3].startswith("chamfer,,1,1x2") and text[-1] == "part,plate,1,100 x 60 x 5,\"plate 5 thick, 106 x 66\","
    md = rm.report_markdown(out, "Bracket")
    assert md.startswith("# Features of Bracket\n\n- 4 x M6") and "| fillet |  | 4 | R2 | outside edge | Face2 |" in md
