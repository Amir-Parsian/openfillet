"""CNC milling without FreeCAD: feeds and speeds, the G-code post-processor for each controller, and
reading G-code back (machining time, depths, the region the tool cuts in)."""

import math
import os

import pytest

from openfillet.cam import feeds, gcode

DATA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "cam")


# ----------------------------------------------------------------------
# feeds and speeds
# ----------------------------------------------------------------------

@pytest.mark.parametrize("name, key", [
    ("aluminium", "aluminium"), ("Aluminum", "aluminium"), ("Aluminium 6061-T6", "aluminium"), ("7075", "aluminium"),
    ("Structural steel S235", "steel"), ("Stainless steel 316", "stainless"), ("inox", "stainless"),
    ("Grey cast iron EN-GJL-250", "cast_iron"), ("Titanium Ti-6Al-4V (Grade 5)", "titanium"),
    ("Brass C36000 (free-cutting)", "brass"), ("Copper C11000 (Cu-ETP)", "copper"), ("Acetal POM-C (copolymer)", "plastic"),
    ("acrylic", "plastic"), ("Oak (white)", "hardwood"), ("Pine (Scots)", "softwood"), ("MDF", "sheet_wood"),
    ("plywood", "sheet_wood"), ("sheet_wood", "sheet_wood"),
])
def test_material_groups(name, key):
    assert feeds.find(name).key == key


def test_unknown_materials():
    assert feeds.find("unobtainium") is None and feeds.find("") is None
    with pytest.raises(ValueError, match="unknown workpiece material"):
        feeds.end_mill("unobtainium", 6)


def test_end_mill_in_aluminium():
    s = feeds.end_mill("aluminium", 6, 2)
    # 200 m/min / (pi x 6 mm) = 10610 rpm; 0.04 mm/tooth x 2 flutes
    assert s.rpm == 10610 and s.feed == pytest.approx(10610.33 * 2 * 0.04, rel=1e-3)
    assert s.plunge == pytest.approx(s.feed / 3) and s.depth_per_pass == pytest.approx(1.5) and s.stepover == pytest.approx(2.4)
    assert s.notes == []
    hss = feeds.end_mill("aluminium", 6, 2, "hss")
    assert hss.rpm == round(60000 / (math.pi * 6)) and hss.chip_load == pytest.approx(0.032)


def test_spindle_limits_keep_the_chip_load():
    s = feeds.end_mill("mdf", 3.175, 2, max_rpm=18000)
    assert s.rpm == 18000 and s.feed == pytest.approx(18000 * 2 * s.chip_load)
    assert "maximum of 18000 rpm" in s.notes[0]
    slow = feeds.end_mill("titanium", 12, 4, max_rpm=24000, min_rpm=8000)
    assert slow.rpm == 8000 and "below the spindle's minimum" in slow.notes[0]


def test_chip_load_scales_with_diameter():
    small, large = feeds.end_mill("plastic", 3, 2), feeds.end_mill("plastic", 12, 2)
    assert small.chip_load == pytest.approx(0.04) and large.chip_load == pytest.approx(0.16)
    assert feeds.end_mill("plastic", 40, 2).chip_load == pytest.approx(feeds.end_mill("plastic", 16, 2).chip_load)


def test_drills_peck_in_metal_only():
    d = feeds.drill("steel", 5)
    assert d.rpm == round(25000 / (math.pi * 5)) and d.depth_per_pass == 5
    assert d.feed == pytest.approx(d.rpm * 0.08 * 5 / 6, rel=1e-3)
    assert feeds.drill("mdf", 5).depth_per_pass == 0


def test_bad_tools():
    with pytest.raises(ValueError, match="positive"):
        feeds.end_mill("aluminium", 0)
    with pytest.raises(ValueError, match="flute"):
        feeds.end_mill("aluminium", 6, 0)
    with pytest.raises(ValueError, match="tool material"):
        feeds.end_mill("aluminium", 6, 2, "diamond")


def test_project_material_categories_all_map():
    from openfillet.tools.materials import MATERIALS

    # no cutting data: CAM asks what the stock is (sintered NdFeB, glass and ceramics are ground, not milled;
    # magnesium chips burn; laminates need their own cutters)
    without = {"magnet", "nickel alloy", "magnesium", "zinc", "metal", "elastomer", "composite", "ceramic",
               "concrete"}
    groups = set()
    for m in MATERIALS:
        group = feeds.for_material(m.category, m.name)
        if m.category in without:
            assert group is None, m.name
            continue
        assert group is not None, m.name
        groups.add(group.key)
    assert groups == set(feeds.names())  # every group is reached
    assert feeds.for_material("copper alloy", "Aluminium bronze C95400").key == "brass"  # not 'aluminium'
    assert feeds.for_material("copper alloy", "Copper C11000 (Cu-ETP)").key == "copper"
    assert feeds.for_material("wood", "Balsa").key == "softwood"


# ----------------------------------------------------------------------
# writing G-code
# ----------------------------------------------------------------------

MILL = gcode.Tool(1, 6)
DRILL = gcode.Tool(2, 5, "drill", material="hss")


def program(dialect, ops=None):
    ops = ops or [
        gcode.Operation("Pocket", MILL, 12000, [
            ("(Pocket)", {}), ("G0", {"Z": 16}), ("G0", {"X": 20, "Y": 20}), ("G1", {"Z": 6, "F": 300}),
            ("G1", {"X": 30, "F": 900}), ("G2", {"X": 30, "Y": 30, "I": 0, "J": 5}), ("G1", {"X": 20}),
            ("G0", {"Z": 16}), ("M7", {})]),
        gcode.Operation("Drill", DRILL, 3000, [
            ("G98", {}), ("G81", {"X": 60, "Y": 30, "Z": 0, "R": 13, "F": 240}),
            ("G83", {"X": 70, "Y": 30, "Z": 0, "R": 13, "Q": 4, "F": 240}), ("G0", {"Z": 16})]),
    ]
    # the stock's top is at Z 11 and its front left corner at (-1, -1): those become X0 Y0 Z0
    return gcode.Program("Plate", dialect, ops, origin=(-1, -1, 11), safe_z=16, rapid_feed=2500,
                         notes=["top of the stock, at its front left corner"])


def lines(text):
    return [l for l in text.splitlines() if l and not l.startswith(("(", ";"))]


def test_linuxcnc_program():
    text, dropped = gcode.post(program("linuxcnc"))
    code = lines(text)
    assert dropped == {"M7": 1}
    assert code[0] == "G21 G90 G17 G94 G40 G49 G80" and code[1:4] == ["T1 M6", "S12000 M3", "G4 P2"]
    assert "G0 X21 Y21" in code and "G1 Z-5 F300" in code and "G1 X31 F900" in code
    assert "G2 X31 Y31 I0 J5" in code
    i = code.index("T2 M6")
    assert code[i - 1] == "M5" and code[i - 2] == "G0 Z5" and code[i + 1] == "S3000 M3"  # already at the safe height
    assert "G81 X61 Y31 Z-11 R2 F240" in code and "G83 X71 Y31 Z-11 R2 Q4 F240" in code
    assert code.index("G80") > code.index("G83 X71 Y31 Z-11 R2 Q4 F240")
    assert code[-3:] == ["G0 Z5", "M5", "M2"]
    assert "(OP 1: Pocket, T1)" in text and "(T2: 5 mm HSS drill)" in text


def test_mach3_ends_with_m30_and_has_no_dwell():
    code = lines(gcode.post(program("mach3"))[0])
    assert code[-1] == "M30" and not any(l.startswith("G4") for l in code)


def test_grbl_expands_drilling_and_pauses_for_tool_changes():
    text, _ = gcode.post(program("grbl"))
    code = lines(text)
    assert not any(l.split()[0] in ("G81", "G83", "G80", "G98", "M6") for l in code)
    assert "M0" in code and "(Change to tool 2: 5 mm HSS drill, then resume)" in text
    assert "(Load T1 before starting)" in text
    i = code.index("G0 X61 Y31")
    assert code[i:i + 4] == ["G0 X61 Y31", "G0 Z2", "G1 Z-11 F240", "G0 Z5"]  # G98: back to the starting height
    peck = code[code.index("G0 X71 Y31"):]
    assert peck[:5] == ["G0 X71 Y31", "G0 Z2", "G1 Z-2", "G0 Z2", "G0 Z-1.5"]
    assert peck.count("G0 Z2") == 4 and "G1 Z-11" in peck  # down to R, then out after the pecks to -2, -6, -10
    assert code[-2:] == ["M5", "M2"]


def test_marlin_uses_semicolons_and_feeds_on_rapids():
    text, _ = gcode.post(program("marlin"))
    assert all(l.startswith(";") for l in text.splitlines() if "OpenFillet" in l or "OP " in l)
    assert "(" not in text
    code = lines(text)
    assert code[:2] == ["G21", "G90"] and "G4 S2" in code and "M0" in code and code[-1] == "M5"
    assert "G0 Z5 F2500" in code
    first_cut = next(l for l in code if l.startswith("G1"))
    assert first_cut == "G1 Z-5 F300"
    after_rapid = code[code.index("G0 Z5 F2500") + 1:]
    assert all(" F" in l for l in after_rapid if l.startswith("G1") and l == next(
        x for x in after_rapid if x.startswith("G1")))  # a cut after a rapid sets its feed again


def test_programs_need_feeds_and_absolute_moves():
    with pytest.raises(ValueError, match="feed rate"):
        gcode.post(program("grbl", [gcode.Operation("X", MILL, 1000, [("G1", {"X": 1})])]))
    with pytest.raises(ValueError, match="G91"):
        gcode.post(program("grbl", [gcode.Operation("X", MILL, 1000, [("G91", {})])]))
    with pytest.raises(ValueError, match="unknown post"):
        gcode.post(program("heidenhain"))


def test_extensions():
    assert [gcode.extension(d) for d in gcode.POSTS] == [".nc", ".ngc", ".tap", ".tap", ".gcode", ".nc", ".nc"]


# ----------------------------------------------------------------------
# reading G-code
# ----------------------------------------------------------------------

def test_time_of_simple_moves():
    text = "G21 G90\nG0 X0 Y0 Z5\nG0 X100\nG1 Z0 F100\nG1 Y100 F1000\n"
    a = gcode.analyze(text, rapid_rate=6000, top=1)
    # rapids: 5 + 100 mm at 6000 mm/min = 1.05 s; plunge 5 mm at 100 = 3 s; 100 mm at 1000 = 6 s
    assert a["time_s"] == pytest.approx(10.1, abs=0.06) and a["cut_length_mm"] == 105
    assert a["cut_box"] == {"min": [100.0, 0.0, 0.0], "max": [100.0, 100.0, 0.0]}  # below the top only


def test_arcs_and_helices():
    full = gcode.parse("G0 X10 Y0 Z0\nG3 X10 Y0 I-10 J0 F600\n")
    assert full[-1].length == pytest.approx(2 * math.pi * 10)
    quarter = gcode.parse("G0 X10 Y0 Z0\nG3 X0 Y10 I-10 J0 F600\n")
    assert quarter[-1].length == pytest.approx(math.pi * 5)
    cw = gcode.parse("G0 X10 Y0 Z0\nG2 X0 Y10 I-10 J0 F600\n")  # the long way round
    assert cw[-1].length == pytest.approx(1.5 * math.pi * 10)
    helix = gcode.parse("G0 X10 Y0 Z0\nG3 X10 Y0 Z-2 I-10 J0 F600\n")
    assert helix[-1].length == pytest.approx(math.hypot(2 * math.pi * 10, 2))
    box = gcode.analyze("G0 X10 Y0 Z1\nG1 Z-1 F100\nG3 X10 Y0 I-10 J0 F600\n")["cut_box"]
    assert box["min"][0] == pytest.approx(-10) and box["max"][1] == pytest.approx(10)


def test_canned_cycles_and_their_expansion_agree():
    canned = gcode.analyze(gcode.post(program("linuxcnc"))[0], rapid_rate=2500)
    expanded = gcode.analyze(gcode.post(program("grbl"))[0], rapid_rate=2500)
    assert [o["min_z"] for o in canned["operations"]] == [o["min_z"] for o in expanded["operations"]] == [-5, -11]
    assert canned["time_s"] == pytest.approx(expanded["time_s"], abs=0.5)
    assert canned["cut_length_mm"] == pytest.approx(expanded["cut_length_mm"], abs=0.01)


def test_g99_retracts_to_r_and_cycles_repeat():
    segs = gcode.parse("G0 X0 Y0 Z10\nG99 G81 X5 Y5 Z-3 R1 F60\nX15\nG80\n")
    feeds_ = [s for s in segs if s.kind == "feed"]
    assert [(s.end[0], s.end[2]) for s in feeds_] == [(5, -3), (15, -3)]
    assert segs[-1].end[2] == 1  # back to R, not to 10
    assert sum(s.seconds for s in feeds_) == pytest.approx(8.0)  # 2 x 4 mm at 60 mm/min


def test_dwells_and_operation_names():
    a = gcode.analyze("(OP 1: Face, T1)\nG0 X0 Y0 Z1\nG4 P2\n; OP 2: Pocket, T1\nG1 Z-1 F60\n")
    assert [(o["operation"], o["time_s"]) for o in a["operations"]] == [("Face", 2.0), ("Pocket", 2.0)]


def test_a_program_from_freecad():
    """A plate milled in FreeCAD 26.3 (facing, two drills, a pocket, the outline with three tabs)."""
    with open(os.path.join(DATA, "plate-freecad-26.3-linuxcnc.ngc"), encoding="utf-8") as fh:
        text = fh.read()
    a = gcode.analyze(text)
    ops = {o["operation"]: o for o in a["operations"]}
    assert ops["Facing to Z10"]["min_z"] == -1  # 1 mm of stock above the part
    assert ops["Pocket to Z5 on Face14"]["min_z"] == -6
    assert ops["Drill 2 holes, 5.5 mm"]["min_z"] == -12.85  # through, 0.2 mm into the spoilboard and the drill's point
    assert ops["Profile of the outline, 3 tabs 2 mm high"]["min_z"] == -11.2
    assert a["cut_box"]["min"][:2] == [3, 3] and a["cut_box"]["max"][:2] == [93, 73]  # inside the 96 x 76 stock
    assert 380 < a["time_s"] < 470
    outline = text[text.index("(OP 5"):]
    assert outline.count("Z-9.2") >= 6  # the tool rides over the tabs, 2 mm above the cut's bottom


# ----------------------------------------------------------------------
# turning the part over for a second setup (no FreeCAD needed)
# ----------------------------------------------------------------------

def test_flipping_points_and_directions():
    from openfillet.tools.cam_tools import flip_point, flip_vector

    c = (40, 30, 5)
    assert flip_point((50, 10, 0), c, "y") == (30, 10, 10)  # left and right swap, the bottom goes up
    assert flip_point((50, 10, 0), c, "x") == (50, 50, 10)  # front and back swap
    for axis in ("x", "y"):
        p = (12.5, 7, 3)
        assert flip_point(flip_point(p, c, axis), c, axis) == pytest.approx(p)
        assert flip_vector((0, 0, 1), axis)[2] == -1  # drilled up from below: down in the second setup
        assert flip_vector(flip_vector((0.6, 0.8, 0), axis), axis) == (0.6, 0.8, 0)


def test_flip_note_says_how_to_zero_again():
    from openfillet.tools.cam_tools import flip_note

    y = flip_note("y", "corner", (96, 76))
    assert "left to right" in y and "old front right corner" in y and "exactly 96 mm in X" in y
    x = flip_note("x", "corner", (96, 76))
    assert "front to back" in x and "old back left corner" in x and "exactly 76 mm in Y" in x
    c = flip_note("x", "center", (96, 76))
    assert "centre" in c and "exactly" not in c
    assert all("Zero Z on the new top" in n for n in (x, y, c))


def test_drillable_holes_and_the_other_side():
    from openfillet.tools.cam_tools import drillable

    recs = [
        {"ref": "A:1", "position": (10, 10, 10), "axis": (0, 0, -1),
         "record": {"drill_diameter": 5.5, "depth": "through_all"}},
        {"ref": "A:2", "position": (20, 10, 0), "axis": (0, 0, 1), "record": {"drill_diameter": 3.3, "depth": 6}},
        {"ref": "A:3", "position": (30, 10, 10), "axis": (0, 0, -1),
         "record": {"drill_diameter": 4.2, "depth": 8, "drill_point": "flat", "head": {"type": "countersink"}}},
    ]
    holes, other, warnings = drillable(recs, 0.0)
    assert [h["ref"] for h in holes] == ["A:1", "A:3"] and other == ["A:2"]
    assert holes[0]["depth"] == 10 and holes[0]["through"]
    assert holes[1]["depth"] == 8 and len(warnings) == 2  # flat bottom, countersink


def test_stop_is_seen_through_the_turns_cancel_token():
    from openfillet.llm.http import CancelToken
    from openfillet.tools.cam_tools import _cancelled

    class Ctx:
        state = {}

    ctx = Ctx()
    assert not _cancelled(ctx)
    token = CancelToken()
    ctx.state = {"cancel": token}
    assert not _cancelled(ctx)
    token.cancel()
    assert _cancelled(ctx)


# ----------------------------------------------------------------------
# program options: inch, coolant, probing, air cut
# ----------------------------------------------------------------------

def with_options(dialect, **kw):
    p = program(dialect)
    for k, v in kw.items():
        setattr(p, k, v)
    return p


def test_inch_programs():
    text, _ = gcode.post(with_options("linuxcnc", units="inch"))
    code = lines(text)
    assert code[0].startswith("G20 G90") and "Units inch" in text
    assert "G1 Z-0.1969 F11.8" in code  # 5 mm at 300 mm/min
    assert "G83 X2.7953 Y1.2205 Z-0.4331 R0.0787 Q0.1575 F9.4" in code
    mm = gcode.analyze(gcode.post(program("linuxcnc"))[0], rapid_rate=2500)
    inch = gcode.analyze(text, rapid_rate=2500)  # read back in mm
    assert inch["cut_length_mm"] == pytest.approx(mm["cut_length_mm"], rel=1e-3)
    assert inch["time_s"] == pytest.approx(mm["time_s"], rel=1e-2)
    assert [o["min_z"] for o in inch["operations"]] == pytest.approx([-5, -11], abs=0.01)
    marlin = lines(gcode.post(with_options("marlin", units="inch"))[0])
    assert marlin[0] == "G20" and "G0 Z0.1969 F98.4" in marlin
    with pytest.raises(ValueError, match="units"):
        gcode.post(with_options("grbl", units="cm"))


def test_coolant():
    code = lines(gcode.post(with_options("linuxcnc", coolant="flood"))[0])
    assert code[1:5] == ["T1 M6", "S12000 M3", "G4 P2", "M8"]
    i = code.index("T2 M6")
    assert code[i - 3:i] == ["G0 Z5", "M9", "M5"] and code[i + 1:i + 4] == ["S3000 M3", "G4 P2", "M8"]
    assert code[-4:] == ["G0 Z5", "M9", "M5", "M2"]
    assert "M7" in lines(gcode.post(with_options("grbl", coolant="mist"))[0])
    assert not any(l in ("M7", "M8", "M9") for l in lines(gcode.post(program("grbl"))[0]))
    with pytest.raises(ValueError, match="coolant"):
        gcode.post(with_options("grbl", coolant="oil"))


def test_probing_zeroes_z_after_every_tool():
    text, _ = gcode.post(with_options("grbl", probe=15))
    code = lines(text)
    assert code.count("G38.2 Z-25 F100") == 2 and code.count("G92 Z15") == 2
    first = code.index("G38.2 Z-25 F100")
    assert code[first - 1] == "M0" and code[first + 1:first + 4] == ["G92 Z15", "G0 Z5", "M0"]
    assert code[first + 4] == "S12000 M3"  # the spindle starts after the plate is away
    assert "touch plate" in text
    assert "G31 Z-25 F100" in lines(gcode.post(with_options("mach3", probe=15))[0])
    a = gcode.analyze(text, rapid_rate=2500)  # the probing move is skipped; G92 says where the tool is
    assert [o["min_z"] for o in a["operations"]] == [-5, -11]
    assert "G38.2 Z-0.9843 F3.9" in lines(gcode.post(with_options("grbl", probe=15, units="inch"))[0])


def test_air_cut_runs_everything_higher():
    text, _ = gcode.post(with_options("grbl", air_cut=20))
    a = gcode.analyze(text, rapid_rate=2500)
    assert [o["min_z"] for o in a["operations"]] == [15, 9] and a["cut_box"] is None
    assert "AIR CUT" in text and "G0 Z25" in lines(text)
    plate = lines(gcode.post(with_options("grbl", air_cut=20, probe=15))[0])
    assert "G92 Z15" in plate  # Z0 stays on the stock's top


def test_acceleration_and_corners():
    straight = "G21 G90\nG0 X0 Y0 Z0\nG1 X100 F600\nG1 X200\n"
    # 200 mm at 10 mm/s, plus v/a to speed up and to stop: 20 + 0.1 s; the straight join keeps full speed
    a = gcode.analyze(straight, acceleration=100)
    assert a["time_s"] == pytest.approx(20.1, abs=0.05) and a["time_at_full_feed_s"] == pytest.approx(20)
    back = gcode.analyze("G0 X0 Y0 Z0\nG1 X100 F600\nG1 X0\n", acceleration=100)
    assert back["time_s"] == pytest.approx(20.2, abs=0.05)  # it stops to turn round
    corner = gcode.analyze("G0 X0 Y0 Z0\nG1 X100 F600\nG1 Y100\n", acceleration=100)["time_s"]
    assert 20.1 < corner <= 20.2  # a right angle slows it nearly to a stop (Grbl junction deviation)
    short = gcode.analyze("G0 X0 Y0 Z0\nG1 X1 F6000\n", acceleration=100)  # too short to reach 100 mm/s
    assert short["time_s"] == pytest.approx(0.2, abs=0.05)
    assert gcode.analyze(straight)["time_s"] == pytest.approx(20) and "time_at_full_feed_s" not in gcode.analyze(straight)
    dwell = gcode.analyze("G0 X0 Y0 Z0\nG1 X100 F600\nG4 P1\nG1 X200\n", acceleration=100)
    assert dwell["time_s"] == pytest.approx(21.2, abs=0.05)  # stops for the 1 s dwell


def test_preview_svg():
    from xml.etree import ElementTree

    from openfillet.cam import preview

    text = gcode.post(program("grbl"))[0]
    svg = preview.svg(gcode.parse(text, 2500), (0, 0, 80, 60), 11, "Plate <A&B>")
    root = ElementTree.fromstring(svg)  # well-formed, title escaped
    ns = "{http://www.w3.org/2000/svg}"
    assert root.find(ns + "title").text == "Plate <A&B>"
    lines_ = root.findall(ns + "polyline")
    colours = {l.get("stroke") for l in lines_}
    assert preview.RAPID in colours and any(c in preview.SHADES for c in colours)
    assert any(l.get("stroke-dasharray") for l in lines_)
    arc = gcode.parse("G0 X10 Y0 Z0\nG1 Z-1 F100\nG3 X10 Y0 I-10 J0 F600\n")[-1]
    pts = arc.path()
    assert len(pts) > 20 and all(abs(math.hypot(x, y) - 10) < 1e-9 for x, y, _ in pts)  # drawn as a circle


def test_setup_sheet():
    from openfillet.tools.cam_tools import setup_sheet

    out = {"post": "grbl", "material": "Aluminium alloys", "stock": {"size_mm": [96, 76, 11], "origin": "X0 Y0 corner"},
           "time": "4m 2s", "file": "Plate.nc",
           "operations": [{"operation": "Pocket | deep", "time_s": 120, "min_z": -6}],
           "tools": [{"number": 1, "tool": "6 mm 2-flute carbide end mill", "rpm": 10610, "feed_mm_min": 849}]}
    text = setup_sheet("Plate", out, ["check the clamps"])
    assert text.startswith("# Setup sheet: Plate") and "96 x 76 x 11 mm" in text and "`Plate.nc`" in text
    assert "| Pocket / deep | 2m 0s | -6 |" in text and "| T1 | 6 mm 2-flute carbide end mill | 10610 | 849 |" in text
    assert "## Check before running" in text and "- check the clamps" in text


def test_thread_milling_paths():
    from openfillet.tools.cam_tools import plan_thread_milling, thread_mill_commands, thread_spec

    rec = {"size": "M6", "drill_diameter": 5.0, "depth": 12, "thread_depth": 10,
           "thread": {"designation": "M6", "pitch": 1.0}}
    spec = thread_spec(rec)
    assert spec["major"] == 6 and spec["lead"] == 1 and not spec["left_hand"]
    hole = {"ref": "H1", "x": 10.0, "y": 20.0, "z_top": 0.0, "diameter": 5.0, "thread_spec": dict(spec, length=10.0)}
    ok, warnings = plan_thread_milling([hole], 3.5)
    assert ok == [hole] and not warnings
    cmds = thread_mill_commands(ok, 3.5, 5.0, 300.0, 100.0)
    arcs = [p for g, p in cmds if g == "G3"]
    assert len(arcs) == 11 and arcs[0]["Z"] == pytest.approx(-9) and arcs[-1]["Z"] == pytest.approx(1)
    assert arcs[0]["X"] == pytest.approx(11.25) and arcs[0]["I"] == pytest.approx(-1.25)  # (6 - 3.5) / 2 out
    plunge = next(p for g, p in cmds if g == "G1" and "Z" in p)
    assert plunge["Z"] == pytest.approx(-10)
    text = gcode.post(gcode.Program("T", "linuxcnc", [gcode.Operation("Thread", gcode.Tool(4, 3.5, "thread mill", 3),
                                                                      8000, cmds)]))[0]
    a = gcode.analyze(text)
    assert a["operations"][0]["min_z"] == pytest.approx(-10)
    assert "(T4: 3.5 mm carbide thread mill)" in text
    left = dict(hole, thread_spec=dict(spec, length=10.0, left_hand=True, starts=2, lead=2.0))
    lcmds = thread_mill_commands([left], 3.5, 5.0, 300.0, 100.0)
    assert not any(g == "G3" for g, _ in lcmds) and sum(1 for g, _ in lcmds if g == "G2") == 2 * 6
    too_big, w = plan_thread_milling([hole], 4.9)
    assert not too_big and "does not fit" in w[0]
    taper = dict(hole, thread_spec=dict(spec, length=10.0, taper=True))
    assert "taper" in plan_thread_milling([taper], 3)[1][0]
    assert thread_spec({"size": "M6", "thread": None}) is None
    # lead screw nuts: reported, not milled with a 60 degree thread mill
    tr = thread_spec({"size": "Tr16x4", "thread": {"designation": "Tr16x4-7H", "pitch": 4.0}})
    assert tr["lead_screw"] and not spec["lead_screw"]
    nut = dict(hole, diameter=12.0, thread_spec=dict(tr, length=10.0))
    ok, w = plan_thread_milling([nut], 8.0)
    assert not ok and "lead screw" in w[0] and "Tr16x4-7H" in w[0]
    assert thread_spec({"size": "1/2-10 ACME", "thread": {"pitch": 2.54}})["lead_screw"]


def test_chamfer_paths():
    from openfillet.tools.cam_tools import chamfer_commands

    found = [{"face": "Face3", "size": 1.5, "z": 8.5, "edges": [[(0, 0, 8.5), (60, 0, 8.5)]]}]
    cmds = chamfer_commands(found, 15, 900, 300)
    assert cmds[:4] == [("G0", {"Z": 15}), ("G0", {"X": 0, "Y": 0}), ("G0", {"Z": 11.0}), ("G1", {"Z": 8.5, "F": 300})]
    assert cmds[4] == ("G1", {"X": 60, "Y": 0, "Z": 8.5, "F": 900}) and cmds[-1] == ("G0", {"Z": 15})


def test_holding_tabs_are_as_many_as_asked_for_and_clear_of_the_corners():
    from openfillet.tools.cam_tools import tab_spots

    corner = math.pi * 3 / 2  # the arc a 6 mm tool makes round a corner
    plate = [80, corner, 60, corner, 80, corner, 60, corner]  # the outline of an 80 x 60 plate, as it is cut
    assert tab_spots(plate, 4, 19) == [(0, 0.5), (2, 0.5), (4, 0.5), (6, 0.5)]  # the middle of each side
    assert tab_spots(plate, 2, 19) == [(0, 0.5), (4, 0.5)]  # the long sides, opposite each other
    assert tab_spots(plate, 1, 19) == [(0, 0.5)] and tab_spots(plate, 0, 19) == [] and tab_spots([], 4, 19) == []
    for count in range(1, 15):
        spots = tab_spots(plate, count, 19)
        assert len(spots) == count  # 14 fit: four on a long side, three on a short one
        for edge in (0, 2, 4, 6):
            at = [share * plate[edge] for e, share in spots if e == edge]
            assert all(9.5 <= x <= plate[edge] - 9.5 for x in at), (count, edge, at)  # half a tab's room off the corners
            assert all(b - a >= 19 for a, b in zip(at, at[1:])), (count, edge, at)  # and clear of each other
        assert all(edge % 2 == 0 for edge, _ in spots)  # none on a corner
    assert len(tab_spots(plate, 20, 19)) == 14  # no room for more
    assert len(tab_spots([30, corner, 20, corner] * 2, 20, 19)) == 4  # a small plate: one on each side
    assert tab_spots([40, corner] * 4, 8, 19) == [(e, s) for e in (0, 2, 4, 6) for s in (0.25, 0.75)]

    # a circle that is cut as two arcs: one tab in the middle of an arc, three on both arcs
    assert tab_spots([135, 135], 1, 19) == [(0, 0.5)] and tab_spots([135, 135], 3, 19) == [(0, 0.5), (1, 0.25), (1, 0.75)]
    # a curve that is cut as many short edges counts as one stretch, and its tabs are evenly along it
    curve = [5.0] * 40
    along = [edge * 5 + share * 5 for edge, share in tab_spots(curve, 4, 19)]
    assert along == pytest.approx([25, 75, 125, 175])
    assert len(tab_spots([10, 10, 10], 2, 19)) == 1  # 30 mm of outline has room for one

    # an edge that is cut in two (where FreeCAD would drop a tab) has its tabs beside the cut, not on it
    front = [40, 40, corner, 60, corner, 80, corner, 60, corner]  # the first side of the plate, in two halves
    assert tab_spots(front, 4, 19, [1]) == [(1, 0.5), (3, 0.5), (5, 0.5), (7, 0.5)]
    assert tab_spots([12, 12, 100], 2, 19) == [(0, 1.0), (2, 0.5)]  # short edges in a row are one stretch,
    assert tab_spots([12, 12, 100], 2, 19, [1]) == [(2, 0.25), (2, 0.75)]  # but not across the cut


def test_holding_tabs_are_counted_in_the_toolpath():
    from openfillet.tools.cam_tools import tabs_cut

    def tab(x):  # up 2 mm, across, and down again
        return [("G1", {"X": x, "Z": -4.2}), ("G1", {"X": x + 12}), ("G1", {"X": x + 12, "Z": -6.2})]

    cmds = [("G0", {"Z": 15.0}), ("G0", {"X": 0.0, "Y": 0.0}),
            ("G1", {"Z": -3.0}), ("G1", {"X": 80.0}), ("G1", {"X": 0.0}),  # a pass above the bottom is no tab
            ("G1", {"Z": -6.2}), ("G1", {"X": 20.0})] + tab(20.0) + [("G1", {"X": 50.0})] + tab(50.0) + [
            ("G1", {"X": 80.0}), ("G0", {"Z": 15.0}), ("G0", {"X": 120.0}),  # nor the way to a second piece
            ("G1", {"Z": -6.2}), ("G1", {"X": 140.0})] + tab(140.0) + [("G1", {"X": 200.0}), ("G0", {"Z": 15.0})]
    assert tabs_cut(cmds, -6.2, 2.0) == 3
    assert tabs_cut(cmds, -6.2, 1.0) == 0  # these are higher than 1 mm
    assert tabs_cut(cmds[:7], -6.2, 2.0) == 0 and tabs_cut([], -6.2, 2.0) == 0
    ramped = [("G1", {"Z": -6.2}), ("G1", {"X": 5.0, "Z": -5.2}), ("G1", {"X": 6.0, "Z": -4.2}), ("G1", {"X": 12.0}),
              ("G1", {"X": 13.0, "Z": -5.2}), ("G1", {"X": 14.0, "Z": -6.2})]
    assert tabs_cut(ramped, -6.2, 2.0) == 1


def _square(z, x0=0.0, y0=0.0, x1=40.0, y1=40.0):
    return [((x0, y0, z), (x1, y0, z), (x1, y1, z)), ((x0, y0, z), (x1, y1, z), (x0, y1, z))]


def test_simulation_finds_gouges_leftovers_and_rapid_crashes():
    from openfillet.cam import simulate

    tools = {1: ("end mill", 6.0), 2: ("drill", 5.0)}
    box = (0.0, 0.0, 40.0, 40.0)
    part = _square(-2.0)  # the part's top is 2 mm below the stock's top: face it off
    face = "\n".join(["(OP 1: Face, T1)", "G0 X-5 Y0 Z5", "G1 Z-2 F300"] +
                     ["G1 X45 Y%d\nG1 X-5 Y%d" % (y, y + 2) for y in range(0, 44, 4)] + ["G0 Z5"])
    ok = simulate.simulate(gcode.parse(face), tools, box, 10, part)
    assert ok["gouges"]["area_mm2"] == 0 and ok["left_on_part"]["area_mm2"] == 0
    deep = face + "\n(OP 2: Oops, T1)\nG0 X20 Y20\nG1 Z-3 F300\nG0 Z5\n"
    bad = simulate.simulate(gcode.parse(deep), tools, box, 10, part)
    assert bad["gouges"]["deepest_mm"] == pytest.approx(1) and math.hypot(bad["gouges"]["at"][0] - 20, bad["gouges"]["at"][1] - 20) <= 3.2  # in the circle
    assert 20 < bad["gouges"]["area_mm2"] < 36  # a 6 mm circle: 28 mm2
    half = simulate.simulate(gcode.parse("\n".join(face.splitlines()[:8])), tools, box, 10, part)
    assert half["left_on_part"]["highest_mm"] == pytest.approx(2) and half["left_on_part"]["area_mm2"] > 500
    crash = simulate.simulate(gcode.parse("(OP 1: P, T1)\nG0 X5 Y5 Z5\nG0 Z-1\nG0 X30\n"), tools, box, 10)
    assert crash["rapids_into_stock"]["count"] == 2 and "gouges" not in crash  # down into it, then across
    drilled = simulate.simulate(gcode.parse("(OP 1: D, T2)\nG0 X20 Y20 Z5\nG1 Z-5 F100\nG0 Z5\n"), tools, box, 10)
    assert drilled["columns"] > 1000
    skipped = simulate.simulate(gcode.parse("(OP 1: T, T3)\nG0 X20 Y20 Z5\nG1 Z-5 F100\n"),
                                {3: ("thread mill", 4.0)}, box, 10, _square(0.0))
    assert skipped["gouges"]["area_mm2"] == 0  # thread milling is left out


def test_drill_points_are_cones():
    from openfillet.cam import simulate

    grid = simulate.Grid((0, 0, 20, 20), 0.25, 0.0)
    simulate._cut(grid, (10, 10, -5), (10, 10, -5), 2.5, simulate.CONE["drill"])
    centre = grid.h[grid.at(10.1, 10.1)]
    edge = grid.h[grid.at(12.3, 10.1)]
    assert centre == pytest.approx(-5, abs=0.15) and edge == pytest.approx(-5 + 2.2 * 0.6, abs=0.2)


@pytest.mark.parametrize("p, q", [((3, 4, -2), (17, 11, -2)), ((3, 15, -2), (16, 15, -2)), ((9, 2, -2), (9, 18, -2)),
                                  ((10, 10, 1), (10, 10, -2)), ((-6, -3, -2), (30, 22, -2))])
def test_level_cuts_lower_every_column_under_the_tool(p, q):
    from openfillet.cam import simulate

    grid = simulate.Grid((0, 0, 20, 20), 0.25, 0.0)
    simulate._cut_level(grid, p, q, 3.0)
    dx, dy = q[0] - p[0], q[1] - p[1]
    for j in range(grid.ny):
        for i in range(grid.nx):
            x, y = grid.center(i, j)
            t = max(0.0, min(1.0, ((x - p[0]) * dx + (y - p[1]) * dy) / ((dx * dx + dy * dy) or 1.0)))
            far = math.hypot(x - p[0] - t * dx, y - p[1] - t * dy)
            if abs(far - 3.0) > 1e-6:
                assert grid.h[j * grid.nx + i] == (-2.0 if far < 3.0 else 0.0), (x, y)


def test_long_programs_are_simulated_on_a_coarser_grid_and_can_be_stopped():
    from openfillet.cam import simulate

    tools, box = {1: ("end mill", 10.0)}, (0.0, 0.0, 60.0, 60.0)
    ramps = "(OP 1: R, T1)\nG0 X5 Y5 Z5\n" + "\n".join(
        "G1 X%d Y%d Z%.3f F500" % (5 + 50 * (k % 2), 5 + k % 50, -0.01 * k) for k in range(1, 400))
    segs = gcode.parse(ramps)
    out = simulate.simulate(segs, tools, box, 10)
    assert "instead of" in out["coarser"] and out["resolution_mm"] <= 2.5 and out["columns"] < simulate.MAX_CELLS
    assert "coarser" not in simulate.simulate(segs[:10], tools, box, 10)
    with pytest.raises(InterruptedError):
        simulate.simulate(segs, tools, box, 10, stopped=lambda: True)


def test_material_left_on_a_faced_top_is_a_warning():
    from openfillet.cam import simulate
    from openfillet.tools.cam_tools import _simulation_warnings

    # the tool stays inside the stock, so the corners stand
    inside = "(OP 1: Face, T1)\nG0 X5 Y5 Z5\nG1 Z-2 F300\nG1 X35\nG1 Y35\nG1 X5\nG1 Y5\nG0 Z5\n" + "\n".join(
        "G0 X5 Y%d\nG1 Z-2\nG1 X35\nG0 Z5" % y for y in range(10, 35, 5))
    out = simulate.simulate(gcode.parse(inside), {1: ("end mill", 10.0)}, (0.0, 0.0, 40.0, 40.0), 10, _square(-2.0))
    top = out["left_on_part"]["on_top"]
    assert top["highest_mm"] == pytest.approx(2) and top["area_mm2"] == pytest.approx(4 * 25 * (1 - math.pi / 4), rel=0.15)
    warned = _simulation_warnings(out, "", True)
    assert len(warned) == 1 and "left on the part's top" in warned[0]
    assert not _simulation_warnings(out, "", False)  # without facing, a top below the stock's is meant to stay


def tapped(dialect, g="G84", lead=1.25, rpm=500, thread="M8-6H", **kw):
    """Two M8 holes tapped 12 mm deep from 4 mm above the stock, then a milling cut; X0 Y0 Z0 is the model's."""
    tap = gcode.Tool(5, 8, "tap", material="hss", thread=thread, left_hand=g == "G74")
    holes = [(g, {"X": x, "Y": 10, "Z": -12, "R": 4, "K": lead}) for x in (10, 30)]
    ops = [gcode.Operation("Tap", tap, rpm, [("G0", {"Z": 5}), ("G0", {"X": 10, "Y": 10}), ("G98", {})] + holes),
           gcode.Operation("Cut", MILL, 8000, [("G0", {"X": 0, "Y": 0}), ("G1", {"Z": -1, "F": 300}),
                                               ("G1", {"X": 50, "F": 900})])]
    return gcode.post(gcode.Program("Tapped", dialect, ops, **kw))[0]


def test_rigid_tapping_on_fanuc_and_haas():
    fanuc = lines(tapped("fanuc"))
    i = fanuc.index("M29 S500")
    assert fanuc[i + 1:i + 4] == ["G84 X10. Y10. Z-12. R4. F625.", "G84 X30. Y10. Z-12. R4. F625.", "G80"]
    assert "M3" not in " ".join(fanuc[:i]).split() and not any(l.startswith("G4") for l in fanuc[:i])  # the cycle starts it
    assert "S8000 M3" in fanuc[i:] and "G1 X50. F900." in fanuc
    haas = lines(tapped("haas"))
    i = haas.index("S500")
    assert haas[i + 1] == "G84 X10. Y10. Z-12. R4. F625." and not any("M29" in l for l in haas)
    assert any(l.startswith("G74 X10.") for l in lines(tapped("haas", "G74")))
    other = lines(tapped("fanuc", overrides={"rigid_tap_m": 135}))
    assert "M135 S500" in other and "S500" in lines(tapped("fanuc", overrides={"rigid_tap_m": 0}))
    # written out drilling does not write out tapping: it cannot be
    assert any(l.startswith("G84") for l in lines(tapped("haas", overrides={"canned": False})))


def test_rigid_tapping_on_linuxcnc_goes_straight_down():
    code = lines(tapped("linuxcnc"))
    i = code.index("G33.1 Z-12 K1.25")
    assert code[i - 1:i + 5] == ["G0 Z4", "G33.1 Z-12 K1.25", "G0 Z5", "G0 X30 Y10", "G0 Z4", "G33.1 Z-12 K1.25"]
    assert "S500 M3" in code and not any("G84" in l or "G33.1 X" in l for l in code)
    assert "S500 M4" in lines(tapped("linuxcnc", "G74"))  # left-hand: the spindle turns the other way


@pytest.mark.parametrize("dialect", ["fanuc", "haas", "linuxcnc"])
@pytest.mark.parametrize("units", ["mm", "inch"])
def test_tapping_reads_back_in_step_with_the_spindle(dialect, units):
    for lead, rpm in ((1.25, 500), (25.4 / 24, 480), (0.35, 1000)):
        segs = [s for s in gcode.parse(tapped(dialect, lead=lead, rpm=rpm, units=units)) if s.op.lower() == "tap"]
        cuts = [s for s in segs if s.kind == "feed"]
        assert [round(s.end[2], 2) for s in cuts] == [-12, 4, -12, 4]
        assert all(s.feed == pytest.approx(rpm * lead, rel=1e-4) for s in cuts)
        assert all(math.hypot(s.end[0] - s.start[0], s.end[1] - s.start[1]) == 0 for s in cuts)
        sideways = [s for s in segs if s.kind == "rapid" and math.hypot(s.end[0] - s.start[0], s.end[1] - s.start[1])]
        # the first comes from the tool change, where the program does not know how high Z is
        assert len(sideways) == 2 and min(sideways[1].start[2], sideways[1].end[2]) > 3.9


@pytest.mark.parametrize("dialect", ["grbl", "marlin", "mach3", "mach4"])
def test_no_tapping_where_the_control_has_none(dialect):
    with pytest.raises(ValueError, match="no rigid tapping"):
        tapped(dialect)


def test_tap_speeds_give_exact_feeds():
    for m, d, pitch, tpi in (("steel", 6, 1.0, None), ("aluminium", 3, 0.5, None), ("steel", 6.35, 1.27, 20),
                             ("brass", 9.525, 25.4 / 16, 16), ("steel", 50.8, 25.4 / 4.5, 4.5), ("plastic", 2, 0.4, None)):
        s = feeds.tap(m, d, pitch, tpi)
        assert s.feed == s.rpm * pitch and abs(s.feed * 10 - round(s.feed * 10)) < 1e-6 and s.rpm <= feeds.TAP_MAX_RPM
    assert feeds.tap("stainless", 8, 1.25).rpm < feeds.tap("aluminium", 8, 1.25).rpm
    assert feeds.tap("steel", 6, 1.0, max_feed=200).feed <= 200
    assert feeds.tap("steel", 6, 1.0, min_rpm=500).rpm == 500 and feeds.tap("steel", 6, 1.0, min_rpm=500).notes
    with pytest.raises(ValueError, match="no slower than"):
        feeds.tap("steel", 6, 1.0, min_rpm=8000)
    with pytest.raises(ValueError, match="no tapping speeds"):
        feeds.tap("hardwood", 6, 1.0)


def hole(**kw):
    spec = dict({"designation": "M6-6H", "major": 6.0, "pitch": 1.0, "exact": 1.0, "tpi": None, "lead": 1.0, "starts": 1,
                 "left_hand": False, "taper": False, "lead_screw": False, "length": 10.0}, **kw.pop("spec", {}))
    return dict({"ref": "H1", "x": 5.0, "y": 5.0, "z_top": 20.0, "depth": 16.5, "diameter": 5.0, "through": False,
                 "thread": True, "head": False, "thread_spec": spec}, **kw)


def test_how_deep_taps_go():
    from openfillet.tools.cam_tools import plan_tapping, tap_commands

    def plan(lead=3.0, point=0.0, **kw):
        h = hole(**kw)
        found, warnings = plan_tapping([h], lead, lambda t: point)
        return (h if found else None), " ".join(warnings)

    h, said = plan()  # drilled 15 mm deep and its point: 10 mm of thread and 3 of lead fit
    assert h["tap_depth"] == 13 and said == ""
    h, said = plan(depth=13.5)  # 12 mm: stops at 11, so 8 full threads
    assert h["tap_depth"] == 11 and "full threads to 8 mm, not 10" in said and "2 mm deeper" in said
    assert plan(depth=13.5, lead=1.0)[0]["tap_depth"] == 11 and plan(depth=13.5, lead=1.0)[1] == ""
    h, said = plan(depth=5.5)
    assert h is None and "too shallow" in said
    h, said = plan(through=True, depth=10.0)
    assert h["tap_depth"] == 13 and h["below"] == 4 and said == ""  # the drill goes further down than the tap
    # a pointed tap is measured to its tip: as much full thread needs as much more depth
    h, said = plan(point=1.0)
    assert h["tap_depth"] == 14 and said == ""
    h, said = plan(point=2.0)  # 15 mm drilled: the tip still stops at 14
    assert h["tap_depth"] == 14 and "full threads to 9 mm, not 10" in said and "its point is 2 mm long" in said
    assert "1 mm deeper" in said
    h, said = plan(point=2.0, through=True, depth=10.0)
    assert h["tap_depth"] == 15 and h["below"] == 6
    h, said = plan(point=8.0, depth=12.5)
    assert h is None and "too shallow" in said and "its point is 8 mm long" in said
    for spec, why in (({"taper": True}, "taper"), ({"lead_screw": True}, "lead screw"), ({"starts": 2}, "multi-start")):
        h, said = plan(spec=spec)
        assert h is None and why in said
    found, _ = plan_tapping([hole(), hole(x=15.0)], 3.0)
    cmds = tap_commands(found, 21.0, 2.0)  # a clearance below the start height: the start height counts
    assert cmds[0] == ("G0", {"Z": 24.0}) and cmds[-1] == ("G84", {"X": 15.0, "Y": 5.0, "Z": 7.0, "R": 24.0, "K": 1.0})


def test_spot_drilling():
    from openfillet.tools.cam_tools import spot_commands

    plain = hole(x=25.0, diameter=8.0)
    plain["thread_spec"] = None
    sunk = hole(x=35.0, z_top=15.0)  # in a pocket that is milled later
    cmds, chamfered, said = spot_commands([hole(), plain, sunk], 10, 20, 25, 22, 100)
    depths = [round(20 - p["Z"], 3) for g, p in cmds if g == "G81"]
    assert depths == [3.15, 3.6, 2.25] and chamfered == 1 and said == []  # 6.3 wide; narrower than the holes
    cmds, chamfered, said = spot_commands([hole()], 6, 20, 25, 22, 100)
    assert chamfered == 0 and "too small to chamfer" in said[0]


@pytest.mark.parametrize("box, tool_d", [((0, 0, 100, 60), 50), ((0, 0, 30, 90), 40), ((-5, -5, 20, 20), 63)])
def test_facing_with_a_face_mill(box, tool_d):
    """Every spot of the stock comes under it, and it only goes down and turns beside the stock."""
    from openfillet.tools.cam_tools import face_commands

    sp = feeds.face_mill("aluminium", tool_d)
    assert sp.depth_per_pass == 1.5 and sp.stepover == pytest.approx(0.6 * tool_d)
    cmds = face_commands(box, 20, 17, tool_d, sp.stepover, sp.depth_per_pass, 25, sp.feed, sp.plunge)
    r, at, runs, levels = tool_d / 2.0, [None, None, None], [], []
    for g, p in cmds:
        before = list(at)
        at = [p.get(k, v) for k, v in zip("XYZ", at)]
        if g != "G1":
            continue
        beside = at[0] < box[0] - r or at[0] > box[2] + r or at[1] < box[1] - r or at[1] > box[3] + r
        assert beside  # where a move ends: down, at the end of a pass, or turned to the next
        if before[2] != at[2]:
            levels.append(at[2])
            assert before[:2] == at[:2]
        elif at[2] == 17:
            runs.append((before, at))
    assert levels == [18.5, 17]
    for x in range(int(box[0]), int(box[2]) + 1, 5):
        for y in range(int(box[1]), int(box[3]) + 1, 5):
            assert any(min(a[0], b[0]) <= x <= max(a[0], b[0]) and abs(y - a[1]) <= r + 1e-6 if a[1] == b[1] else
                       min(a[1], b[1]) <= y <= max(a[1], b[1]) and abs(x - a[0]) <= r + 1e-6 for a, b in runs), (x, y)


@pytest.mark.parametrize("units", ["mm", "inch"])
def test_an_arc_too_short_to_write_is_not_a_full_circle(units):
    """FreeCAD 26.3 joins passes with arcs 2e-7 mm long: with the end written like the start, a control cuts a circle."""
    def cut(*arcs):
        ops = [gcode.Operation("Cut", MILL, 8000, [("G0", {"X": 0, "Y": 0}), ("G1", {"Z": -1, "F": 300})] + list(arcs))]
        text = gcode.post(gcode.Program("Arcs", "linuxcnc", ops, units=units))[0]
        at = [s for s in gcode.parse(text) if s.kind == "feed"]
        return sum(s.length for s in at) - at[0].length, text  # at[0] is the plunge

    tiny: dict = {"X": 2e-7, "Y": 1e-9, "I": 0.0, "J": 9.0, "F": 800}
    length, text = cut(("G3", tiny))
    assert abs(length) < 0.01 and "G3" not in text
    assert abs(cut(("G2", dict(tiny, X=-2e-7)))[0]) < 0.01
    around = 2 * math.pi * 9
    assert cut(("G2", tiny))[0] == pytest.approx(around, abs=0.01)  # the other way: all the way round
    assert cut(("G3", dict(tiny, X=0.0, Y=0.0)))[0] == pytest.approx(around, abs=0.01)
    length, text = cut(("G3", dict(tiny, Z=-1.5)))
    assert length == pytest.approx(0.5, abs=0.01) and "G3" not in text
    assert "G3" in cut(("G3", {"X": 0.1, "Y": 0.0005, "I": 0.0, "J": 9.0, "F": 800}))[1]


def test_a_pass_that_goes_nowhere_is_left_out():
    from openfillet.tools.cam_tools import _without_stubs

    to = [("G0", {"X": 5.0, "Y": 5.0}), ("G0", {"X": 5.0, "Y": 5.0, "Z": 2.0})]
    plunge = ("G1", {"X": 5.0, "Y": 5.0, "Z": -6.0})
    tiny = ("G3", {"X": 5.0 + 2e-7, "Y": 5.0, "I": 0.0, "J": 9.0})
    up = [("G0", {"Z": 5.0})]
    cut = [("G1", {"X": 9.0, "Y": 5.0, "Z": -6.0})]
    assert _without_stubs(to + [plunge, tiny] + up + to + [plunge] + cut + up) == to + up + to + [plunge] + cut + up
    for kept in ([plunge], [plunge, tiny] + cut, [plunge, ("G3", {"X": 5.0, "Y": 5.0, "I": 0.0, "J": 9.0})], cut + [tiny]):
        assert _without_stubs(to + kept + up) == to + kept + up
