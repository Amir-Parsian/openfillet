"""add_text without FreeCAD: the single-stroke font, font lookup, argument rules, alignment and
the stroke-width estimate."""

import math
import os
import struct

import pytest

from openfillet.tools import ToolError, build_registry, fonts, hershey
from openfillet.tools.registry import validate
from openfillet.tools.text_tools import (ALIGNS, align_shift, anchor_in_box, equivalent_width, fit_height,
                                         justification, resolve_text, split_align, thin_warning)


# -- single-stroke font ------------------------------------------------------------------------------

def test_hershey_has_every_printable_ascii_character():
    for code in range(32, 127):
        left, right, strokes = hershey.glyph(chr(code))
        assert right > left
        assert bool(strokes) == (chr(code) != " ")
        for st in strokes:
            for x, y in st:
                assert -20 <= x <= 20 and -20 <= y <= 20


def test_hershey_layout_in_mm():
    glyphs, width = hershey.layout("H", 21.0)  # one Hershey unit per mm
    assert glyphs == [[[(4.0, 21.0), (4.0, 0.0)], [(18.0, 21.0), (18.0, 0.0)], [(4.0, 11.0), (18.0, 11.0)]]]
    assert width == 22.0
    glyphs, width = hershey.layout("HH", 5.0, tracking=1.0)
    assert width == pytest.approx(2 * 22 * 5 / 21.0 + 1.0)
    x0, y0, x1, y1 = hershey.ink_bounds(glyphs)
    assert (y0, y1) == (0.0, 5.0)  # capitals stand on the baseline, cap height 5
    assert x1 > 22 * 5 / 21.0  # the second H starts after the first one's advance


def test_hershey_unsupported_characters_are_question_marks():
    assert hershey.unsupported("Ø25 ±0.1 ä") == ["Ø", "±", "ä"]
    assert hershey.glyph("Ø") == hershey.glyph("?")
    assert hershey.unsupported("PN-1042 (rev. B)") == []


# -- fonts -------------------------------------------------------------------------------------------

def _ttf(family, style="Regular", full=None):
    """A minimal TrueType file: the offset table and a 'name' table with Windows (UTF-16) names."""
    names = [(1, family), (2, style), (4, full or (family + " " + style))]
    records, strings = b"", b""
    for name_id, text in names:
        raw = text.encode("utf-16-be")
        records += struct.pack(">HHHHHH", 3, 1, 0x409, name_id, len(raw), len(strings))
        strings += raw
    name = struct.pack(">HHH", 0, len(names), 6 + 12 * len(names)) + records + strings
    head = struct.pack(">4sHHHH", b"\x00\x01\x00\x00", 1, 16, 0, 0)
    return head + struct.pack(">4sIII", b"name", 0, 12 + 16, len(name)) + name


def test_font_names_are_read_from_the_name_table(tmp_path):
    p = tmp_path / "times.ttf"
    p.write_bytes(_ttf("Times New Roman"))
    assert fonts.font_names(str(p)) == ["Times New Roman Regular", "Times New Roman Regular", "Times New Roman"]
    bad = tmp_path / "broken.ttf"
    bad.write_bytes(b"not a font")
    assert fonts.font_names(str(bad)) == []


def test_find_font_by_family_file_name_and_style(tmp_path):
    fonts.clear_cache()
    (tmp_path / "times.ttf").write_bytes(_ttf("Times New Roman"))
    (tmp_path / "timesbd.ttf").write_bytes(_ttf("Times New Roman", "Bold"))
    sub = tmp_path / "dejavu"
    sub.mkdir()
    (sub / "DejaVuSans-Bold.ttf").write_bytes(b"")  # unreadable: found by its file name
    dirs = [str(tmp_path)]
    assert fonts.find_font("Times New Roman", dirs).endswith("times.ttf")
    assert fonts.find_font("times new roman bold", dirs).endswith("timesbd.ttf")
    assert fonts.find_font("DejaVu Sans Bold", dirs).endswith("DejaVuSans-Bold.ttf")
    with pytest.raises(fonts.FontNotFound) as exc:
        fonts.find_font("Times New Romen", dirs)
    assert "similar fonts" in str(exc.value) and "times" in str(exc.value)
    fonts.clear_cache()


def test_font_name_kinds(tmp_path):
    assert fonts.is_single_stroke("Single-Stroke") and fonts.is_single_stroke("hershey")
    assert fonts.is_default(None) and fonts.is_default("osifont") and not fonts.is_default("Arial")
    assert fonts.looks_like_path("fonts/My Font.otf") and fonts.looks_like_path("C:\\Fonts\\a.ttf")
    assert not fonts.looks_like_path("DejaVu Sans")
    assert fonts.norm("DejaVu Sans-Bold.ttf") == "dejavusansbold"
    res = tmp_path / "Mod" / "TechDraw" / "Resources" / "fonts"
    res.mkdir(parents=True)
    assert fonts.default_font(str(tmp_path)) is None
    (res / fonts.DEFAULT_FONT).write_bytes(b"")
    assert fonts.default_font(str(tmp_path)) == str(res / fonts.DEFAULT_FONT)


def test_system_font_dirs_cover_each_platform():
    dirs = fonts.system_font_dirs({"WINDIR": "C:\\Windows", "LOCALAPPDATA": "C:\\Users\\u\\AppData\\Local"}, "/home/u")
    assert "/usr/share/fonts" in dirs and "/Library/Fonts" in dirs
    assert os.path.join("/home/u", ".local", "share", "fonts") in dirs  # "\\" between parts on Windows
    assert any(d.startswith("C:\\Windows") for d in dirs)
    assert any("Microsoft" in d for d in dirs)


# -- arguments ---------------------------------------------------------------------------------------

def test_defaults():
    s = resolve_text({"text": "PN-1"})
    assert (s.mode, s.height, s.depth, s.align, s.offset, s.rotation) == ("engrave", 5.0, 0.5, "center", (0, 0), 0)
    assert s.margin == 2.5 and s.min_feature == 0.4 and s.wrap == "around"
    assert not s.single_stroke and s.stroke_width is None
    s = resolve_text({"text": "PN-1", "font": "single-stroke", "height": 10})
    assert s.single_stroke and s.stroke_width == pytest.approx(1.2)


@pytest.mark.parametrize("args, message", [
    ({"text": ""}, "empty"),
    ({"text": "two\nlines"}, "one line"),
    ({"text": "x" * 201}, "at most"),
    ({"text": "A", "mode": "deboss"}, "unknown mode"),
    ({"text": "A", "height": 0}, "height"),
    ({"text": "A", "depth": -1}, "depth"),
    ({"text": "A", "stroke_width": 0.5}, "only applies"),
    ({"text": "A", "font": "single-stroke", "height": 2, "stroke_width": 1.5}, "fill in"),
    ({"text": "A", "align": "middle"}, "unknown align"),
    ({"text": "A", "offset": [1, 2, 3]}, "offset"),
    ({"text": "A", "margin": -1}, "margin"),
    ({"text": "A", "wrap": "spiral"}, "unknown wrap"),
])
def test_bad_arguments(args, message):
    with pytest.raises(ToolError) as exc:
        resolve_text(args)
    assert message in str(exc.value)


def test_rotation_is_for_flat_faces():
    assert resolve_text({"text": "A", "rotation": 90}).rotation == 90
    with pytest.raises(ToolError) as exc:
        resolve_text({"text": "A", "rotation": 90}, cylinder=True)
    assert "wrap" in str(exc.value)
    assert resolve_text({"text": "A\n"}).text == "A"  # a trailing newline is not a second line


# -- alignment and estimates -------------------------------------------------------------------------

def test_alignment():
    assert split_align("top-left") == ("top", "left") and split_align("center") == ("middle", "center")
    assert split_align("right") == ("middle", "right") and split_align("bottom") == ("bottom", "center")
    assert justification("center") == "Middle-Center" and justification("top-right") == "Top-Right"
    assert justification("bottom") == "Bottom-Center"
    box = (2.0, 0.0, 12.0, 5.0)
    assert align_shift("center", box) == (-7.0, -2.5)
    assert align_shift("top-left", box) == (-2.0, -5.0)
    assert align_shift("bottom-right", box) == (-12.0, 0.0)
    face = (-30.0, -15.0, 30.0, 15.0)
    assert anchor_in_box("center", face, 2) == (0.0, 0.0)
    assert anchor_in_box("top-left", face, 2) == (-28.0, 13.0)
    assert anchor_in_box("bottom-right", face, 1) == (29.0, -14.0)
    assert set(ALIGNS) == {a for a in ALIGNS if justification(a)}


def test_equivalent_width():
    assert equivalent_width(10 * 0.5, 2 * (10 + 0.5)) == pytest.approx(0.5)  # a 10 x 0.5 stroke
    ring = math.pi * (3 ** 2 - 2.5 ** 2)
    assert equivalent_width(ring, 2 * math.pi * (3 + 2.5)) == pytest.approx(0.5, rel=0.05)
    assert equivalent_width(math.pi / 4, math.pi) == pytest.approx(math.pi / 4)  # a 1 mm dot
    assert equivalent_width(0, 1) == 0.0


def test_fit_height_and_thin_warning():
    assert fit_height(8.0, (65.0, 5.6), (55.0, 25.0)) == 6.7
    assert thin_warning("engrave", 0.5, 0.4, 5) is None
    assert thin_warning("engrave", 0.3, 0, 5) is None  # check turned off
    w = thin_warning("emboss", 0.3, 0.4, 3)
    assert "0.3 mm" in w and "raised" in w and "4 mm tall" in w
    w = thin_warning("engrave", 0.3, 0.4, 3, single=True)
    assert "stroke_width 0.4" in w


# -- registration and wiring -------------------------------------------------------------------------

def test_registered_and_portable():
    reg = build_registry()
    tool = reg.get("add_text")
    assert tool.mutates and not tool.risky and tool.category == "modify"
    text = tool.parameters
    assert not text.get("required")  # text or logo
    assert text["properties"]["mode"]["enum"] == ["engrave", "emboss"]
    assert "logo" in text["properties"] and "width" in text["properties"]
    args = validate(text, {"text": "A", "height": "4", "offset": "[1, 2]", "mode": "Emboss"}, "")
    assert args["height"] == 4 and args["offset"] == [1, 2] and args["mode"] == "emboss"
    args = validate(text, {"text": "A", "depth": "0.02 in"}, "")
    assert args["depth"] == pytest.approx(0.508)


def test_wired_into_search_and_lean_tool_set():
    from openfillet.agent.prompts import SYSTEM_PROMPT
    from openfillet.agent.toolsets import group_of
    from openfillet.web.features import FEATURES

    assert group_of("add_text") == "text_and_logos"
    assert {f.id for f in FEATURES if "add_text" in f.tools} == {"text", "logo"}
    assert "add_text" in SYSTEM_PROMPT


def test_text_or_logo_is_required():
    from openfillet.tools.registry import ToolContext

    func = build_registry().get("add_text").func
    for args, message in (({}, "give the text"), ({"text": "A", "logo": "a.svg"}, "either text or logo"),
                          ({"text": "A", "width": 5}, "width applies to logos")):
        with pytest.raises(ToolError) as exc:
            func(ToolContext(), args)
        assert message in str(exc.value)
