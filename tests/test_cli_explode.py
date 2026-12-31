"""``openfillet explode`` and the chat's /explode, /board and /assemble: the command line's way to show
an assembly exploded, with its parts on a board, or assembled again (no FreeCAD needed here; the real
run is in tests/freecad/test_assembly_motion_freecad.py)."""

import pytest

from openfillet import cli
from openfillet.tools import ToolError, build_registry


def parse(argv):
    return cli.build_parser().parse_args(cli._default_to_app(list(argv)))


def test_explode_is_a_command_with_its_options():
    assert cli._default_to_app(["explode", "gearbox.FCStd"]) == ["explode", "gearbox.FCStd"]  # not the desktop app
    args = parse(["explode", "gearbox.FCStd"])
    assert args.func is cli.cmd_explode and (args.board, args.assemble, args.spacing, args.view) == (
        False, False, None, "iso")
    args = parse(["explode", "gearbox.FCStd", "--board", "--spacing", "2", "--no-plate", "--assembly", "Gearbox",
                  "--image", "parts.png", "--view", "top", "--save", "out.FCStd", "--json", "--freecad", "/opt/fc"])
    assert (args.board, args.spacing, args.no_plate, args.assembly, args.image, args.view, args.save, args.json,
            args.freecad) == (True, 2.0, True, "Gearbox", "parts.png", "top", "out.FCStd", True, "/opt/fc")
    assert parse(["explode", "gearbox.FCStd", "--assemble"]).assemble is True
    with pytest.raises(SystemExit):  # one way to show it at a time
        parse(["explode", "gearbox.FCStd", "--board", "--assemble"])
    with pytest.raises(SystemExit):
        parse(["explode"])


def test_explode_checks_its_arguments_before_starting_freecad(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli, "without_freecad", lambda *a, **k: pytest.fail("FreeCAD was started"))
    assert cli.main(["explode", str(tmp_path / "missing.FCStd")]) == 2
    assert "no such file" in capsys.readouterr().err
    model = tmp_path / "gearbox.FCStd"
    model.write_bytes(b"")
    assert cli.main(["explode", str(model), "--image", "parts.jpg"]) == 2
    assert "PNG" in capsys.readouterr().err


def test_explode_runs_inside_freecad_when_this_python_has_none(tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr(cli, "without_freecad", lambda args, quiet_stdout=False: seen.append(quiet_stdout) or 7)
    model = tmp_path / "gearbox.FCStd"
    model.write_bytes(b"")
    assert cli.main(["explode", str(model), "--board"]) == 7
    assert cli.main(["explode", str(model), "--json"]) == 7
    assert seen == [False, True]  # with --json, nothing but the result reaches standard output


class Ctx:
    def __init__(self, result=None, error=None):
        self.calls, self.result, self.error = [], result or {}, error

    def run_command(self, tool, args):
        self.calls.append((tool.name, {k: v for k, v in args.items()
                                       if v not in (None, []) and (k, v) != ("collapse", False)}))
        if self.error:
            raise ToolError(self.error)
        return self.result


def test_show_assembly_runs_the_tool_the_buttons_run():
    reg, ctx = build_registry(), Ctx({"exploded": "Exploded"})
    assert cli.show_assembly(ctx, reg, "exploded") == {"exploded": "Exploded"}
    cli.show_assembly(ctx, reg, "board", "Gearbox", spacing=2, plate=False)
    cli.show_assembly(ctx, reg, "board")
    cli.show_assembly(ctx, reg, "assembled", "Gearbox")
    cli.show_assembly(ctx, reg, "exploded", spacing=0.5, plate=False)  # (a plate is a board's)
    # only what was asked for: a view that exists keeps its own spacing and plate
    assert ctx.calls == [
        ("explode_assembly", {"layout": "exploded"}),
        ("explode_assembly", {"assembly": "Gearbox", "layout": "board", "spacing": 2.0, "board": False}),
        ("explode_assembly", {"layout": "board"}),
        ("explode_assembly", {"assembly": "Gearbox", "layout": "exploded", "collapse": True}),
        ("explode_assembly", {"layout": "exploded", "spacing": 0.5}),
    ]
    with pytest.raises(ToolError, match="no assembly"):
        cli.show_assembly(Ctx(error="the document has no assembly"), reg, "board")
    with pytest.raises(ToolError):  # checked like a model's call
        cli.show_assembly(ctx, reg, "board", spacing=-1)
    assert cli.LAYOUT_COMMANDS == {"/explode": "exploded", "/board": "board", "/assemble": "assembled"}


def test_what_the_terminal_says():
    exploded = {"exploded": "Exploded", "assembly": "Assembly", "size": [60, 60, 115.04], "moves": [
        {"part": "Housing_1", "label": "Housing", "distance": 0.0, "by": "stays (grounded)"},
        {"part": "Bearing_1", "label": "Bearing", "distance": 25.0, "direction": [0, 0, 1], "by": "joint Fixed"}],
        "still_overlapping": [{"parts": ["Pin", "Plate"], "status": "interference"}],
        "hint": "increase spacing, or move these parts with explicit steps"}
    assert cli.assembly_lines(exploded) == [
        "Exploded: Assembly exploded, 1 of 2 parts moved; it is now 60 x 60 x 115 mm.",
        "  Bearing                      25 mm along (0, 0, 1)  [joint Fixed]",
        "  still overlapping: Pin and Plate",
        "  (increase spacing, or move these parts with explicit steps)"]
    board = {"board": "Board", "assembly": "Assembly", "count": 3, "rows": 2, "size": [102.9, 90.87, 20], "parts": [
        {"part": "Housing", "size": [60, 60, 20], "lies": "as modelled"},
        {"part": "Shaft", "size": [50, 10, 10], "lies": "on its side"}], "more_parts": 1}
    assert cli.assembly_lines(board) == [
        "Board: the 3 parts of Assembly on a board of 102.9 x 90.9 mm, in 2 rows.",
        "  Housing                      60 x 60 x 20 mm, as modelled",
        "  Shaft                        50 x 10 x 10 mm, on its side",
        "  ... and 1 more"]
    assert cli.assembly_lines(dict(board, more_parts=0), limit=1)[-1] == "  ... and 1 more"
    assert cli.assembly_lines({"collapsed": "Assembly", "shown": "Assembly", "removed": ["Exploded", "Board"]}) == [
        "Assembly is shown assembled again.", "  removed: Exploded, Board"]
    assert cli.assembly_lines({"collapsed": "Assembly", "note": "Assembly was not exploded"}) == [
        "Assembly is shown assembled (it was not exploded or on a board)."]
