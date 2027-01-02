"""Posting for one specific CNC machine, without FreeCAD: the Fanuc and Haas posts, a saved machine's
settings and what they change in a program, and the ``cnc_machine`` tool."""

import json

import pytest

from openfillet.cam import feeds, gcode, machine
from openfillet.llm.types import ToolCall
from openfillet.tools import build_registry

from test_cam import lines, program


def posted(controller, **settings):
    """The test program for a machine: (text, its lines of code)."""
    m = machine.check_machine("Mill", dict(settings, controller=controller))
    p = program(controller)
    p.machine, p.overrides = "Mill", machine.post_overrides(m)
    text, _ = gcode.post(p)
    return text, lines(text)


# ----------------------------------------------------------------------
# Fanuc and Haas
# ----------------------------------------------------------------------

def test_fanuc_program():
    text, _ = gcode.post(program("fanuc"))
    all_lines = text.splitlines()
    assert all_lines[:2] == ["%", "O1001 (PLATE)"] and all_lines[-2:] == ["M30", "%"]
    code = lines(text)[2:]
    assert code[:5] == ["G21", "G90 G17 G94 G40 G49 G80", "G54", "G91 G28 Z0.", "G90"]
    # over the first point with Z still at the top, and only then down with the tool's length offset
    assert code[5:10] == ["T1 M6", "S12000 M3", "G4 X2.", "G0 X21. Y21.", "G0 G43 H1 Z5."]
    i = code.index("T2 M6")
    assert code[i - 3:i] == ["M5", "G91 G28 Z0.", "G90"]
    assert code[i + 3:i + 5] == ["G0 X61. Y31.", "G0 G43 H2 Z5."]
    assert "G83 X71. Y31. Z-11. R2. Q4. F240." in code and "G2 X31. Y31. I0. J5." in code
    assert text == text.upper() and text.isascii()


def test_every_coordinate_has_a_decimal_point_on_fanuc_and_haas():
    import re

    for dialect in ("fanuc", "haas"):
        for units in ("mm", "inch"):
            p = program(dialect)
            p.units = units
            for line in lines(gcode.post(p)[0]):
                for word in re.findall(r"[XYZIJKRQF]-?[\d.]+", line):
                    assert "." in word, line


def test_haas_goes_home_in_machine_coordinates():
    text, _ = gcode.post(program("haas"))
    code = lines(text)
    assert code[1] == "O01001 (PLATE)" and code.count("G53 G0 Z0.") == 3 and "G4 P2." in code
    assert "G91" not in text and "G28" not in text


@pytest.mark.parametrize("dialect", ["fanuc", "haas"])
def test_the_new_posts_make_the_same_cuts(dialect):
    old = gcode.analyze(gcode.post(program("linuxcnc"))[0], rapid_rate=2500)
    new = gcode.analyze(gcode.post(program(dialect))[0], rapid_rate=2500)
    assert [o["min_z"] for o in new["operations"]] == [-5, -11]
    assert new["cut_length_mm"] == old["cut_length_mm"] and new["cut_box"] == old["cut_box"]
    assert new["time_s"] == pytest.approx(old["time_s"], abs=2)  # dwells are seconds, not read as milliseconds


def test_a_dwell_at_the_bottom_is_written_out():
    ops = [gcode.Operation("Spot", gcode.Tool(1, 5, "drill"), 1000, [
        ("G0", {"Z": 16}), ("G81", {"X": 1, "Y": 1, "Z": 5, "R": 13, "F": 100}),
        ("G82", {"X": 5, "Y": 5, "Z": 8, "R": 13, "P": 0.5, "F": 100})])]
    code = lines(gcode.post(program("fanuc", ops))[0])
    i = code.index("G80", 6)
    assert code[i + 1:i + 6] == ["G0 X6. Y6.", "G0 Z2.", "G1 Z-3.", "G4 X0.5", "G0 Z2."]


def test_names_with_accents_and_small_letters():
    p = program("fanuc")
    p.name = "Gehäuse_2 (v3); ½ Zoll"
    assert gcode.post(p)[0].splitlines()[1] == "O1001 (GEHAUSE-2 V3 1 2 ZOLL)"


def test_no_touch_plate_with_tool_length_offsets():
    p = program("haas")
    p.probe = 10
    with pytest.raises(ValueError, match="touch plate"):
        gcode.post(p)
    p = program("linuxcnc")
    p.probe, p.overrides = 10, {"length_offset": True}
    with pytest.raises(ValueError, match="one or"):
        gcode.post(p)


def test_reading_moves_in_machine_coordinates():
    segs = gcode.parse("G0 X5 Y5 Z5\nG91 G28 Z0.\nG90\nG53 G0 X0 Y0\nG65 P9023 A12. X3.\nG1 X10 F600\n")
    assert [(s.kind, s.end) for s in segs] == [("rapid", (5, 5, 5)), ("feed", (10, 5, 5))]
    with pytest.raises(ValueError, match="G91"):
        gcode.parse("G0 X5 Y5 Z5\nG91 G28 Z0.\nG1 X10 F600\n")  # still incremental


# ----------------------------------------------------------------------
# a machine's settings in the program
# ----------------------------------------------------------------------

def test_a_machine_without_settings_posts_as_its_controller():
    for controller in gcode.POSTS:
        p = program(controller)
        p.overrides = machine.post_overrides(machine.check_machine("Mill", {"controller": controller}))
        assert gcode.post(p) == gcode.post(program(controller))


def test_settings_change_the_program():
    text, code = posted("linuxcnc", length_offset=True, retract="G53", work_offset="G55", spindle_wait=6,
                        start_lines=["m10"], end_lines=["G53 G0 X0 Y-10", "M11"], canned_cycles=False)
    assert "(Machine: Mill)" in text
    assert code[1:8] == ["G55", "G53 G0 Z0", "M10", "T1 M6", "S12000 M3", "G4 P6", "G0 X21 Y21"]
    assert code[8] == "G0 G43 H1 Z5" and "G0 G43 H2 Z5" in code
    assert not any(l.startswith(("G81", "G83")) for l in code)
    assert code[-5:] == ["M5", "G53 G0 Z0", "G53 G0 X0 Y-10", "M11", "M2"]


def test_tool_changes_by_hand_or_by_the_changer():
    _, by_hand = posted("linuxcnc", tool_change="pause")
    assert "M0" in by_hand and not any("M6" in l for l in by_hand)
    _, changer = posted("grbl", tool_change="auto", spindle_wait=0)
    assert "T2 M6" in changer and "M0" not in changer and not any(l.startswith("G4") for l in changer)


def test_line_numbers_start_again():
    _, code = posted("fanuc", line_numbers=True, program_number=42)
    assert code[:4] == ["%", "O0042 (PLATE)", "N10 G21", "N20 G90 G17 G94 G40 G49 G80"]
    long = [gcode.Operation("Long", gcode.Tool(1, 6), 1000,
                            [("G1", {"X": i % 2, "F": 100}) for i in range(1200)])]
    p = program("fanuc", long)
    p.overrides = {"line_numbers": True}
    numbers = [int(l.split()[0][1:]) for l in lines(gcode.post(p)[0]) if l.startswith("N")]
    assert max(numbers) == 9990 and numbers[numbers.index(9990) + 1] == 10


def test_an_own_incremental_line_is_put_back_to_absolute():
    _, code = posted("fanuc", end_lines=["G91 G28 Y0"])
    i = code.index("G91 G28 Y0")
    assert code[i:] == ["G91 G28 Y0", "G90", "M30", "%"]


# ----------------------------------------------------------------------
# what is refused
# ----------------------------------------------------------------------

@pytest.mark.parametrize("settings, message", [
    ({}, "which controller"),
    ({"controller": "heidenhain"}, "controller is one of"),
    ({"controller": "grbl", "colour": "red"}, "unknown entries colour"),
    ({"controller": "grbl", "travel": [300, 180]}, "three axes"),
    ({"controller": "grbl", "travel": [300, 180, "45"]}, "travel is a number"),
    ({"controller": "grbl", "max_rpm": -1}, "max_rpm is between"),
    ({"controller": "grbl", "max_rpm": 8000, "min_rpm": 9000}, "min_rpm is above"),
    ({"controller": "grbl", "length_offset": True}, "length_offset is not available on Grbl"),
    ({"controller": "grbl", "length_offset": "yes"}, "true or false"),
    ({"controller": "linuxcnc", "program_number": 5}, "no program numbers"),
    ({"controller": "haas", "program_number": 9001}, "between 1 and 7999"),
    ({"controller": "marlin", "retract": "G28"}, "homes the axes"),
    ({"controller": "marlin", "tool_change": "auto"}, "tool_change auto is not available"),
    ({"controller": "mach3", "spindle_wait": 3}, "seconds or milliseconds"),
    ({"controller": "haas", "tools": [{"number": 1, "kind": "saw", "diameter": 3}]}, "kind is one of"),
    ({"controller": "haas", "tools": [{"number": 1, "kind": "drill", "diameter": 3}] * 2}, "given twice"),
])
def test_bad_machines(settings, message):
    with pytest.raises(ValueError, match=message):
        machine.check_machine("Mill", settings)


@pytest.mark.parametrize("line, message", [
    ("G20", "G20 is not allowed"), ("G91", "only with G28"), ("G92 Z0", "G92 is not allowed"),
    ("G1 X5 F100", "G1 is not allowed"), ("G55", "G55 is not allowed"), ("M30", "ends the program"),
    ("T2 M6", "changes the tool"), ("X5", "without a G0"), ("G0 X0 Z-5", "can hit the work"),
    ("G28 Z0", "write G91 before it"), ("M8\nM9", None), ("hello", "not a line of G-code"),
    ("(park)", "not a line of G-code"), ("O100", "program or line number"), ("", "1 to 80"), ("M8 " * 40, "1 to 80"),
])
def test_bad_lines(line, message):
    if message is None:  # one line out of two: the break cannot smuggle in a second one
        assert machine.check_line(line, "end_lines") == "M8 M9"
        return
    with pytest.raises(ValueError, match=message):
        machine.check_line(line, "end_lines")


def test_numbers_in_own_lines_suit_the_controller():
    def lines_of(controller, *own):
        return machine.check_machine("Mill", {"controller": controller, "end_lines": list(own)})["end_lines"]

    assert lines_of("haas", "G53 G0 X-380. Y0", "g4 p2.") == ["G53 G0 X-380. Y0", "G4 P2."]
    with pytest.raises(ValueError, match="X100 as 0.1 mm"):
        lines_of("haas", "G53 G0 X-380")
    with pytest.raises(ValueError, match="G4 X2."):
        lines_of("fanuc", "G4 P2000")
    with pytest.raises(ValueError, match="G4 S2"):
        lines_of("marlin", "G4 P2")
    with pytest.raises(ValueError, match="G4 is not allowed on Mach3"):
        lines_of("mach3", "G4 P2")


# ----------------------------------------------------------------------
# tools, feeds, travel
# ----------------------------------------------------------------------

def test_tools_keep_their_numbers_in_the_magazine():
    plain = machine.ToolNumbers()
    assert [plain.take("end mill", 6), plain.take("drill", 5), plain.take("v-bit", 6)] == [1, 2, 3] and not plain.missing
    n = machine.ToolNumbers([{"number": 1, "kind": "end mill", "diameter": 10},
                             {"number": 3, "kind": "drill", "diameter": 5},
                             {"number": 12, "kind": "end mill", "diameter": 3.175}])
    assert n.take("drill", 5) == 3 and n.take("end mill", 3.18) == 12
    assert n.take("end mill", 5) == 2 and n.take("drill", 6) == 4  # never a number that is taken
    assert n.missing == {2: "5 mm end mill", 4: "6 mm drill"}


def test_feeds_stay_within_the_axes():
    s = feeds.end_mill("softwood", 6, 2, max_rpm=18000)
    feed, load = s.feed, s.chip_load
    note = machine.limit_feeds(s, feed / 2, 300)
    assert s.feed == feed / 2 and s.rpm == 9000 and s.chip_load == pytest.approx(load) and s.plunge == 300
    assert "slows to 9000 rpm" in note
    s = feeds.end_mill("softwood", 6, 2, max_rpm=18000)
    note = machine.limit_feeds(s, feed / 2, None, min_rpm=12000)
    assert s.rpm == 12000 and s.chip_load == pytest.approx(load * 0.75) and "may rub" in note
    s = feeds.end_mill("softwood", 6, 2, max_rpm=18000)
    assert machine.limit_feeds(s, feed / 2, None, keep_rpm=True) and s.rpm == 18000
    assert machine.limit_feeds(s, 1e6, 1e6) is None


def test_travel():
    segs = gcode.parse(gcode.post(program("haas"))[0])
    assert machine.check_travel(segs, [300, 200, 100]) is None
    # X 21 (the pocket) to 71 (the second hole), Z from 5 above to 11 below: the arc's bulge to X 36 is inside
    assert machine.check_travel(segs, [49, 200, 15]) == (
        "the program does not fit the machine's travel: it moves X 50.0 of 49 mm, Z 16.0 of 15 mm")


# ----------------------------------------------------------------------
# the tool
# ----------------------------------------------------------------------

@pytest.fixture
def call(tmp_path):
    class Ctx:
        file_root = str(tmp_path)
        gui_available = False
        state = {}

        def invoke(self, tool, args):
            return tool.func(self, args)

    reg = build_registry()

    def run(ok=True, **args):
        res = reg.execute(ToolCall("1", "cnc_machine", args), Ctx())
        text = res.content[0].text
        assert res.is_error is not ok, text
        return json.loads(text) if ok else text

    run.ctx = Ctx()
    return run


def test_saving_changing_and_removing_machines(call, tmp_path):
    path = tmp_path / "cnc-machines.json"
    assert call() == {"file": "cnc-machines.json", "changed": False, "default": None, "machines": {}}
    assert not path.exists()
    first = call(name="Haas", controller="haas", travel=[762, 406, 508], max_rpm=8100, sample=True)
    assert first["default"] == "Haas" and first["machine"]["max_rpm"] == 8100
    assert first["sample"].startswith("%\nO01001") and "(MACHINE: HAAS)" in first["sample"]
    call(name="Router", controller="grbl", max_rpm=24000)
    more = call(name="haas", coolant="flood", reset=["max_rpm"])  # found whatever its capitals; the rest stays
    assert more["name"] == "Haas" and more["machine"] == {"controller": "haas", "coolant": "flood",
                                                          "travel": [762, 406, 508]}
    assert json.loads(path.read_text(encoding="utf-8"))["default"] == "Haas"
    assert call(name="Router", default=True)["default"] == "Router"
    before = path.read_text(encoding="utf-8")
    assert "marlin" not in call(ok=False, name="Router", length_offset=True)
    assert "which controller" in call(ok=False, name="New", max_rpm=100)
    assert "machine's name" in call(ok=False, controller="grbl")
    assert "no machine 'Lathe'" in call(ok=False, name="Lathe")
    assert path.read_text(encoding="utf-8") == before  # a refused change leaves the file alone
    gone = call(name="Router", remove=True)
    assert gone["default"] is None and list(gone["machines"]) == ["Haas"]


def test_a_broken_file_is_reported(call, tmp_path):
    (tmp_path / "cnc-machines.json").write_text('{"machines": {"A": {"controller": "grbl", "end_lines": ["G92 X0"]}}}',
                                                encoding="utf-8")
    text = call(ok=False)
    assert "cnc-machines.json" in text and "A: end_lines: G92" in text


def test_which_machine_a_program_is_for(call):
    from openfillet.tools.cnc_machine_tools import pick_machine
    from openfillet.tools.registry import ToolError

    assert pick_machine(call.ctx, {}) == ("", {}, [])
    call(name="Haas", controller="haas")
    call(name="Router", controller="grbl")
    assert pick_machine(call.ctx, {})[0] == "Haas" and pick_machine(call.ctx, {"machine": "router"})[0] == "Router"
    assert pick_machine(call.ctx, {"machine": "none"}) == ("", {}, [])
    name, own, warnings = pick_machine(call.ctx, {"post": "linuxcnc"})  # another controller than the default's
    assert (name, own) == ("", {}) and "Haas has the controller haas" in warnings[0]
    with pytest.raises(ToolError, match="leave out post"):
        pick_machine(call.ctx, {"post": "linuxcnc", "machine": "Haas"})
    with pytest.raises(ToolError, match="no machine 'Lathe'"):
        pick_machine(call.ctx, {"machine": "Lathe"})


def test_rigid_tapping_settings_and_tap_numbers():
    m = machine.check_machine("M", {"controller": "fanuc", "rigid_tapping": True, "rigid_tap_m": 135, "tools": [
        {"number": 4, "kind": "tap", "diameter": 8, "pitch": 1.25}, {"number": 6, "kind": "tap", "diameter": 8, "pitch": 1,
                                                                            "point": 2.5},
        {"number": 8, "kind": "tap", "diameter": 8, "pitch": 1.25, "left_hand": True}]})
    numbers = machine.ToolNumbers(m["tools"])
    assert [numbers.take("tap", 8, 1.25), numbers.take("tap", 8, 1.0), numbers.take("tap", 8, 1.25, True)] == [4, 6, 8]
    assert numbers.tap_point(8, 1.0) == 2.5 and numbers.tap_point(8, 1.25) is None and numbers.tap_point(5, 0.8) is None
    assert numbers.take("tap", 7.9375, 25.4 / 18) == 1 and numbers.missing == {1: "7.938 x 1.411 mm tap"}
    text = machine.sample(m)
    assert "M135 S400\nG84 X10. Y10. Z-8. R3. F400.\n" in text and "TAP 1 HOLE" in text
    assert "G84" not in machine.sample(machine.check_machine("M", {"controller": "fanuc"}))
    assert machine.post_overrides({"controller": "haas", "rigid_tapping": False}) == {"tapping": None}


@pytest.mark.parametrize("data, why", [
    ({"controller": "grbl", "rigid_tapping": True}, "no tapping cycle"),
    ({"controller": "mach4", "rigid_tapping": True}, "motion controller"),
    ({"controller": "haas", "rigid_tap_m": 29}, "not called with an M code"),
    ({"controller": "haas", "tools": [{"number": 1, "kind": "tap", "diameter": 6}]}, "pitch"),
    ({"controller": "haas", "tools": [{"number": 1, "kind": "tap", "diameter": 6, "pitch": 1, "point": -1}]}, "point"),
    ({"controller": "haas", "tools": [{"number": 1, "kind": "drill", "diameter": 6, "point": 1}]}, "only a tap"),
    ({"controller": "haas", "tools": [{"number": 1, "kind": "drill", "diameter": 6, "pitch": 1}]}, "only a tap"),
])
def test_tapping_settings_that_are_refused(data, why):
    with pytest.raises(ValueError, match=why):
        machine.check_machine("M", data)
