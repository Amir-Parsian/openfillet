"""Sheet metal: bend maths, the description's rules and the plan of the folded part (no FreeCAD needed)."""

import math

import pytest

from openfillet.agent.toolsets import GROUPS
from openfillet.drawing2d.dxf import read_dxf, write_dxf
from openfillet.drawing2d.geometry import Line
from openfillet.tools import ToolError, build_registry
from openfillet.tools import sheet_metal as sm
from openfillet.tools.registry import validate
from openfillet.tools.sheet_metal_tools import _description, _dxf_text
from openfillet.web.features import FEATURES


def make(**desc):
    desc.setdefault("thickness", 2)
    desc.setdefault("base", {"width": 50, "length": 40})
    return sm.plan(sm.normalize(desc))


def error(**desc):
    with pytest.raises(ToolError) as exc:
        make(**desc)
    return str(exc.value)


def close(a, b, tol=1e-9):
    return all(abs(x - y) <= tol for x, y in zip(a, b))


# ----------------------------------------------------------------------------------------------
# bend maths
# ----------------------------------------------------------------------------------------------

def test_bend_allowance_deduction_and_developed_length():
    t, R, k = 2.0, 2.0, 0.4
    ba = sm.bend_allowance(90, R, k, t)
    assert ba == pytest.approx(math.pi / 2 * (R + k * t))
    assert sm.setback("flange", 90, R, t) == pytest.approx(R + t)
    assert sm.setback("flange", 60, R, t) == pytest.approx((R + t) * math.tan(math.radians(30)))
    assert sm.setback("hem", 180, R, t) == pytest.approx(R + t)
    assert sm.bend_deduction("flange", 90, R, k, t) == pytest.approx(2 * (R + t) - ba)
    assert sm.developed_length([40, 30], 90, R, k, t) == pytest.approx(70 - (8 - ba))
    assert sm.developed_length([30, 50, 30], 90, R, k, t) == pytest.approx(110 - 2 * (8 - ba))
    # a 90 deg bend deduction from a press brake table gives back the K-factor
    bd = sm.bend_deduction("flange", 90, R, 0.42, t)
    assert sm.k_from_bend_deduction(bd, R, t) == pytest.approx(0.42)


def test_k_factor_chart_and_material_classes():
    assert sm.chart_k_factor("soft", 1.0, 1.0) == 0.33
    assert sm.chart_k_factor("medium", 2.0, 1.0) == 0.43
    assert sm.chart_k_factor("hard", 0.5, 1.0) == 0.40
    assert sm.chart_k_factor("medium", 4.0, 1.0) == 0.50
    assert sm.material_class("aluminium", "Aluminium 6061-T6") == "soft"
    assert sm.material_class("stainless steel") == "hard"
    assert sm.material_class("copper alloy") == "soft"
    assert sm.material_class(None, "galvanized steel DX51D") == "medium"
    assert sm.material_class(None, "unobtainium") is None
    p = make(material_class="hard", bend_radius=2)
    assert p.k_factor(2.0) == (0.40, "chart (hard material, R/t 1)")
    p = make(k_factor=0.37)
    assert p.k_factor(9.0) == (0.37, "given")
    p = make(bend_table=[[2, 2, 0.41], {"thickness": 2, "radius": 3, "bend_deduction": 4.0}])
    assert p.k_factor(2.0) == (0.41, "bend table")
    assert p.k_factor(3.0)[0] == pytest.approx(sm.k_from_bend_deduction(4.0, 3, 2))
    assert p.k_factor(5.0)[1].startswith("chart") and "no row for thickness 2 and radius 5" in p.notes[0]


# ----------------------------------------------------------------------------------------------
# the plan
# ----------------------------------------------------------------------------------------------

def test_l_bracket_frames_in_3d_and_in_the_flat_pattern():
    p = make(bend_radius=2, k_factor=0.4, flanges=[{"edge": "front", "height": 30}])
    f = p.segments["F1"]
    b = p.bends[0]
    assert (b.a, b.b) == (0, 50) and b.setback == pytest.approx(4)
    # folded: u along x, v up from the outside of the base, the flange's inside face toward +y
    assert close(f.point(25, 30, 0), (25, 0, 30)) and close(f.point(25, 30, 2), (25, 2, 30))
    assert close(f.W, (0, 0, 1)) and close(f.Z, (0, 1, 0))
    # flat: the flange unfolds toward -y; its far edge is the developed length from the back edge
    assert close(f.flat((25, 30)), (25, -(30 - b.deduction)))
    assert b.flat_line[0][1] == pytest.approx(4 - b.allowance / 2)
    assert close(b.axis_point, (0, 4, 4)) and close(b.axis_dir, (-1, 0, 0))
    down = make(flanges=[{"edge": "front", "height": 30, "direction": "down"}]).segments["F1"]
    assert close(down.point(25, 30, 2), (25, 0, 2 - 30)) and close(down.point(25, 30, 0), (25, 2, 2 - 30))


def test_nested_flange_and_hem_frames():
    p = make(flanges=[{"edge": "left", "height": 30}, {"edge": "F1", "height": 10}])
    lip = p.segments["F2"]
    # the lip on the left flange's far edge bends up = inward, its outside on top of the part
    assert close(lip.point(20, 10, 0), (10, 20, 30)) and close(lip.point(20, 10, 2), (10, 20, 28))
    assert p.segments["F1"].v_flat == pytest.approx((4, 26))  # between the two bends
    hem = make(flanges=[{"edge": "back", "type": "hem", "height": 8}]).segments["H1"]
    # default gap = t: the hem lies on top, one thickness above the base, folded back from the edge
    assert close(hem.point(10, 8, 0), (10, 40 - 8, 2 * 2 + 2)) and close(hem.point(10, 8, 2), (10, 32, 4))


def test_jog_steps_by_its_offset_and_reaches_its_height():
    p = make(thickness=1, flanges=[{"edge": "right", "type": "jog", "offset": 6, "height": 15}])
    assert [b.id for b in p.bends] == ["J1", "J1_2"] and [b.direction for b in p.bends] == ["up", "down"]
    after = p.segments["J1_2"]
    end = after.point(20, after.height, 0)  # the far end of the part after the step, on its bottom face
    assert end[0] == pytest.approx(50 + 15) and end[2] == pytest.approx(6)
    assert "too small" in error(thickness=1, flanges=[{"edge": "right", "type": "jog", "offset": 0.5, "height": 15}])


def test_box_corners_close_symmetrically():
    for w, l, covering in ((100, 60, ("F1", "F3")), (60, 100, ("F2", "F4")), (50, 50, ("F1", "F3"))):
        p = make(thickness=1.5, base={"width": w, "length": l},
                 flanges=[{"edge": e, "height": 25} for e in ("front", "right", "back", "left")])
        for sid in p.order[1:]:
            want = "overlap" if sid in covering else "butt"
            assert (p.ends[sid]["lo"], p.ends[sid]["hi"]) == (want, want), (w, l, sid)
            assert p.segments[sid].bend.span == pytest.approx((w if sid in ("F1", "F3") else l) - 2 * 3)
        f1, f2 = p.segments["F1"], p.segments["F2"]
        assert f1.u_range == (0, w) if "F1" in covering else f1.u_range == (1.7, w - 1.7)
        assert f2.u_range == (1.7, l - 1.7) if "F1" in covering else f2.u_range == (0, l)
    open_box = make(corners="open", flanges=[{"edge": e, "height": 25} for e in ("front", "right")])
    assert open_box.ends["F1"]["hi"] == "corner" and open_box.segments["F1"].u_range == (0, 46)
    # flanges at other angles meet with open corners too
    p = make(flanges=[{"edge": "front", "height": 25, "angle": 80}, {"edge": "right", "height": 25}])
    assert p.ends["F1"]["hi"] == "corner" and p.ends["F2"]["lo"] == "corner"


def test_reliefs_where_flanges_end_inside_their_edge():
    p = make(flanges=[{"edge": "front", "height": 20, "offset_start": 10, "offset_end": 5, "relief": "round"}])
    assert p.ends["F1"] == {"lo": "interior", "hi": "interior", "relief": "round"}
    reliefs = [prims for why, prims in p.segments["base"].removals if why == "relief F1"]
    assert len(reliefs) == 2 and all(len(r) == 3 and r[1][0] == "circle" for r in reliefs)  # slots, round ends
    (c, rad) = reliefs[0][1][1:]
    assert rad == 1 and c == pytest.approx((9, 4 + 2 - 1))  # beside the start, t past the bend
    p = make(flanges=[{"edge": "front", "height": 20, "offset_start": 10}])
    rect = [prims for why, prims in p.segments["base"].removals if why == "relief F1"]
    assert len(rect) == 1 and rect[0][0][0] == "poly" and p.ends["F1"]["hi"] == "free"
    # an outline's inside (reflex) corner: the base goes on beside the bend
    p = make(base={"outline": [[0, 0], [60, 0], [60, 20], [20, 20], [20, 50], [0, 50]]},
             flanges=[{"edge": "E3", "height": 15}])
    assert p.ends["F1"]["lo"] == "free" and p.ends["F1"]["hi"] == "interior"


def test_cutouts_must_stay_off_the_bends():
    p = make(flanges=[{"edge": "front", "height": 30}], cutouts=[
        {"face": "F1", "center": [25, 15], "diameter": 6},
        {"face": "base", "shape": "slot", "center": [25, 20], "length": 20, "width": 4, "angle": 90},
        {"face": "base", "shape": "polygon", "points": [[5, 30], [15, 30], [10, 35]]}])
    assert [c[0] for c in p.segments["F1"].cutouts] == ["C1"]
    assert [c[0] for c in p.segments["base"].cutouts] == ["C2", "C3"]
    assert "crosses the bend F1 zone" in error(flanges=[{"edge": "front", "height": 30}],
                                               cutouts=[{"face": "F1", "center": [25, 5], "diameter": 3}])
    assert "u 0..50, v 4..30" in error(flanges=[{"edge": "front", "height": 30}],
                                        cutouts=[{"face": "F1", "center": [25, 5], "diameter": 3}])
    assert "crosses the bend F1 zone of base" in error(
        flanges=[{"edge": "front", "height": 30}],
        cutouts=[{"face": "base", "shape": "rect", "center": [25, 5], "width": 10, "height": 4}])
    assert "not a face of this part" in error(cutouts=[{"face": "F9", "center": [1, 1], "diameter": 1}])


def test_primitives_and_distances():
    rect = sm.cutout_primitives({"shape": "rect", "center": [0, 0], "width": 10, "height": 6, "radius": 2})
    assert [p[0] for p in rect] == ["poly", "poly", "circle", "circle", "circle", "circle"]
    slot = sm.cutout_primitives({"shape": "slot", "center": [0, 0], "length": 10, "width": 4})
    assert slot[1] == ("circle", (-3.0, 0.0), 2.0) and slot[2] == ("circle", (3.0, 0.0), 2.0)
    square = [(0, 0), (10, 0), (10, 10), (0, 10)]
    assert sm.prims_distance([("circle", (15, 5), 2)], square) == pytest.approx(3)
    assert sm.prims_distance([("circle", (5, 5), 2)], square) == 0
    assert sm.prims_distance([("poly", [(12, 0), (14, 0), (14, 2)])], square) == pytest.approx(2)
    assert sm.prims_distance([("poly", [(-1, 4), (11, 4), (11, 6), (-1, 6)])], square) == 0  # crosses it


def test_description_errors_a_model_can_act_on():
    assert "thickness must be a number" in error(thickness=None)
    assert "width and length" in error(base={"width": 10})
    assert "crosses itself" in error(base={"outline": [[0, 0], [20, 0], [20, 10], [10, -5], [0, 10]]})
    assert "no edge 'E1'" in error(flanges=[{"edge": "E1", "height": 10}])
    assert "unknown edge 'F7'" in error(flanges=[{"edge": "F7", "height": 10}])
    assert "overlap on edge front" in error(flanges=[{"edge": "front", "height": 20, "offset_end": 10},
                                                    {"edge": "front", "height": 20, "offset_start": 30}])
    assert "shorter than its bend needs (4 mm" in error(flanges=[{"edge": "front", "height": 3}])
    assert "shorter than its bends need (8 mm" in error(flanges=[{"edge": "front", "height": 7},
                                                                 {"edge": "F1", "height": 10}])
    assert "always folds 180" in error(flanges=[{"edge": "front", "type": "hem", "height": 8, "angle": 90}])
    assert "between 0.5 and 150" in error(flanges=[{"edge": "front", "height": 8, "angle": 170}])
    assert "already used" in error(flanges=[{"id": "A", "edge": "front", "height": 8},
                                            {"id": "A", "edge": "back", "height": 8}])
    assert "loop" in error(flanges=[{"id": "A", "edge": "B", "height": 8}, {"id": "B", "edge": "A", "height": 8}])
    assert "no width left" in error(flanges=[{"edge": "front", "height": 8, "offset_start": 30, "offset_end": 30}])
    assert "k_factor must be between 0 and 1" in error(k_factor=1.5)
    # a closed outline may repeat its first point; side aliases work for rectangles
    p = make(base={"outline": [[0, 0], [10, 0], [10, 10], [0, 0]]}, flanges=[{"edge": "E1", "height": 8}])
    assert list(p.segments["base"].edges) == ["E1", "E2", "E3"]
    assert make(flanges=[{"edge": "+X", "height": 8}]).bends[0].edge == "right"


def test_edit_changes_flanges_and_cutouts_by_id():
    desc = sm.normalize({"thickness": 2, "base": {"width": 50, "length": 40},
                         "flanges": [{"edge": "left", "height": 30}, {"edge": "F1", "height": 10}],
                         "cutouts": [{"face": "F2", "center": [20, 6], "diameter": 3},
                                     {"face": "base", "center": [25, 20], "diameter": 5}]})
    new, changed = sm.apply_edit(desc, {"thickness": 1.5, "flanges": [{"id": "F1", "height": 25},
                                                                      {"edge": "right", "height": 25}]})
    assert changed == ["thickness", "flange F1: height", "added flange (new)"]
    p = sm.plan(sm.normalize(new))
    assert [b.id for b in p.bends] == ["F1", "F2", "F3"] and p.segments["F1"].height == 25
    new, changed = sm.apply_edit(desc, {"remove": ["F1"]})  # takes the lip and its hole with it
    assert changed == ["removed C1, F1, F2"] and new["flanges"] == [] and [c["id"] for c in new["cutouts"]] == ["C2"]
    new, _ = sm.apply_edit(desc, {"cutouts": [{"id": "C2", "shape": "rect", "center": [25, 20], "width": 8,
                                               "height": 4}]})
    assert sm.normalize(new)["cutouts"][1] == {"id": "C2", "face": "base", "shape": "rect", "center": [25, 20],
                                               "width": 8, "height": 4}
    with pytest.raises(ToolError) as exc:
        sm.apply_edit(desc, {"remove": ["Z9"]})
    assert "nothing to remove with id Z9" in str(exc.value) and "F1, F2" in str(exc.value)
    with pytest.raises(ToolError):
        sm.apply_edit(sm.normalize({"thickness": 1, "base": {"outline": [[0, 0], [9, 0], [0, 9]]}}), {"width": 5})


def test_design_checks():
    p = make(flanges=[{"edge": "front", "height": 6}, {"edge": "back", "height": 25, "offset_start": 10,
                                                        "relief": "none"},
                      {"edge": "left", "height": 25, "offset_end": 10, "relief_width": 1}],
             cutouts=[{"face": "base", "shape": "rect", "center": [30, 10], "width": 10, "height": 4},
                      {"face": "base", "center": [25, 9], "diameter": 3}])
    issues, checks = sm.design_checks(p)
    by = {}
    for i in issues:
        by.setdefault(i["check"], []).append(i)
    assert [i["feature"] for i in by["flange_length"]] == ["F1"] and by["flange_length"][0]["limit"] == 8
    assert sorted(i["feature"] for i in by["bend_relief"]) == ["F2", "F3"]
    assert "without a bend relief" in by["bend_relief"][0]["message"]
    assert [i["feature"] for i in by["cutout_bend_distance"]] == ["C1"]  # round holes: the geometric check
    assert by["cutout_bend_distance"][0]["value"] == pytest.approx(4) and by["cutout_bend_distance"][0]["limit"] == 7
    assert {c["check"]: c["status"] for c in checks} == {"flange_length": "warn", "bend_relief": "warn",
                                                         "cutout_bend_distance": "warn", "cutout_spacing": "warn",
                                                         "cutout_edge_distance": "pass", "cutout_width": "pass",
                                                         "grain_direction": "skipped"}
    assert by["cutout_spacing"][0]["value"] == 0  # the slot runs into the hole
    issues, checks = sm.design_checks(make(flanges=[{"edge": "front", "height": 20}]))
    assert issues == [] and {c["status"] for c in checks} == {"pass", "skipped"}


# ----------------------------------------------------------------------------------------------
# the tools
# ----------------------------------------------------------------------------------------------

def test_tools_are_registered_and_offered():
    reg = build_registry()
    tool = reg.get("sheet_metal")
    assert tool.mutates and not tool.risky and "required" not in tool.parameters
    export = reg.get("export_flat_pattern")
    assert not export.mutates and export.parameters["required"] == ["object", "path"]
    assert GROUPS["sheet_metal"][1] == ("sheet_metal", "unfold_sheet_metal", "export_flat_pattern")
    unfold = reg.get("unfold_sheet_metal")
    assert unfold.mutates and unfold.parameters["required"] == ["object"]
    named = {t for f in FEATURES for t in f.tools}
    assert {"sheet_metal", "unfold_sheet_metal", "export_flat_pattern"} <= named
    args = validate(tool.parameters, {"thickness": "2", "width": 50, "length": "40", "material": "aluminium",
                                      "flanges": '[{"edge": "left", "height": 30}]',
                                      "bend_table": [[2, 2, 0.4]]}, "")
    desc = _description(args)
    assert desc["base"] == {"width": 50, "length": 40.0} and desc["flanges"] == [{"edge": "left", "height": 30}]
    assert sm.normalize(desc)["bend_table"] == [{"thickness": 2, "radius": 2, "k_factor": 0.4}]
    with pytest.raises(ToolError):
        _description({"thickness": 1, "width": 5, "length": 5, "outline": [[0, 0], [1, 0], [0, 1]]})


def test_dxf_bend_notes_are_valid_text_entities():
    text = write_dxf([Line((0, 0), (10, 0), "BEND")], {"BEND_NOTES": {"color": 3}})
    marker = "  0\nENDSEC\n  0\nEOF\n"
    assert text.endswith(marker)
    note = _dxf_text(1, 2, 2.5, 0, "F1 UP 90\u00b0 R2", "BEND_NOTES")
    assert "F1 UP 90%%d R2" in note and note.startswith("  0\nTEXT\n  8\nBEND_NOTES\n")
    drawing = read_dxf((text[:-len(marker)] + note + marker).encode("ascii"))
    assert drawing.layers == {"BEND": 1} and drawing.skipped == {"text (TEXT)": 1}


def test_unfold_helpers_without_freecad():
    from openfillet.tools.sheet_metal_unfold import _Bend, _snap_u

    assert _snap_u(-0.1, 0.0, math.pi) == 0.0
    assert _snap_u(2 * math.pi + 0.5, 0.0, 1.0) == pytest.approx(0.5)
    assert _snap_u(-math.pi / 2, math.pi, 2 * math.pi) == pytest.approx(1.5 * math.pi)
    b = _Bend()
    b.id, b.angle, b.radius, b.up, b.k, b.k_source = "B1", 90.0, 2.0, False, 0.4, "given"
    b.allowance, b.line = sm.bend_allowance(90, 2, 0.4, 2), [(0, 4.2), (50, 4.2)]
    row = b.row(2.0)
    assert row["note"] == "B1 DOWN 90\u00b0 R2" and row["direction"] == "down"
    assert row["bend_deduction"] == pytest.approx(sm.bend_deduction("flange", 90, 2, 0.4, 2), abs=1e-4)
    b.angle, b.up = 180.0, True
    assert b.row(2.0)["bend_deduction"] == pytest.approx(2 * 4 - b.allowance, abs=1e-4)
    k = sm.lookup_k_factor(sm.normalize_bending({"bend_table": [[2, 2, 0.41]]}), 2.0, 2.0, "hard")
    assert k == (0.41, "bend table")
    assert sm.lookup_k_factor({}, 2.0, 2.0, "hard") == (0.40, "chart (hard material, R/t 1)")
