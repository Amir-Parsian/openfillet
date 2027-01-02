"""The headless commands (chat, serve, bench, mcp) from a Python without FreeCAD: they run again
inside FreeCAD, with the desktop app's settings, and print whatever the console can show.

No FreeCAD is needed: a shell script stands in for ``freecadcmd``.
"""

import io
import json
import os
import subprocess
import sys
import types

import pytest

from openfillet import cli
from openfillet.desktop import engine as engine_module
from openfillet.desktop import freecad
from openfillet.desktop.freecad import Engine
from openfillet.desktop.launcher import engine_memory

run_in_freecad = cli.run_in_freecad  # the real one: tests/conftest.py replaces cli's during each test

posix_only = pytest.mark.skipif(os.name == "nt", reason="uses executable scripts and exec")


@pytest.fixture
def user_dirs(tmp_path, monkeypatch):
    """Per-user folders inside tmp_path, and no FreeCAD in this process or on this computer."""
    for name in ("OPENFILLET_CONFIG", "OPENFILLET_DATA", "OPENFILLET_FREECAD", "OPENFILLET_ENGINE_ARGS",
                 "FREECAD_LIB", "FREECAD_PATH"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "share"))
    monkeypatch.setenv("APPDATA", str(tmp_path / "config"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "share"))
    monkeypatch.delitem(sys.modules, "FreeCAD", raising=False)
    monkeypatch.setattr(cli, "find_freecad", lambda: False)
    monkeypatch.setattr(freecad, "_standard_places", lambda platform, environ: [])
    monkeypatch.setattr(freecad, "_importable", lambda: False)
    monkeypatch.setenv("PATH", str(tmp_path / "empty-path"))
    from openfillet.config import config_path, data_dir

    return types.SimpleNamespace(config=config_path(standalone=True), data=data_dir(standalone=True))


def parse(argv):
    return cli.build_parser().parse_args(cli._default_to_app(list(argv)))


def write_config(tmp_path):
    """A settings file with one local model profile (no consent or key needed)."""
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"active_profile": "l", "profiles": [
        {"id": "l", "name": "Local", "kind": "openai", "model": "m", "base_url": "http://127.0.0.1:9/v1",
         "preset": "custom"}]}))
    return str(path)


# ----------------------------------------------------------------------
# when a command runs again inside FreeCAD
# ----------------------------------------------------------------------

def test_the_headless_commands_take_freecad():
    for command in ("chat", "serve", "bench", "mcp"):
        assert parse([command, "--freecad", "/opt/FreeCAD"]).freecad == "/opt/FreeCAD"
        assert parse([command]).freecad is None


# ----------------------------------------------------------------------
# settings: the desktop app's, outside FreeCAD
# ----------------------------------------------------------------------

def test_outside_freecad_the_commands_use_the_apps_settings_and_projects(user_dirs, tmp_path):
    assert user_dirs.config == str(tmp_path / "config" / "openfillet" / "config.json")
    args = parse(["serve"])
    cli.apply_standalone_defaults(args)
    assert (args.config, args.data) == (user_dirs.config, user_dirs.data)
    args = parse(["mcp"])
    cli.apply_standalone_defaults(args)
    assert args.config == user_dirs.config and not hasattr(args, "data")


def test_named_settings_win(user_dirs, tmp_path, monkeypatch):
    args = parse(["--config", "mine.json", "serve", "--data", "projects"])
    cli.apply_standalone_defaults(args)
    assert (args.config, args.data) == ("mine.json", "projects")

    monkeypatch.setenv("OPENFILLET_CONFIG", str(tmp_path / "env.json"))
    monkeypatch.setenv("OPENFILLET_DATA", str(tmp_path / "env-projects"))
    args = parse(["serve"])
    cli.apply_standalone_defaults(args)
    assert (args.config, args.data) == (str(tmp_path / "env.json"), str(tmp_path / "env-projects"))


def test_the_engine_gets_the_settings_and_the_command_line(user_dirs, tmp_path):
    argv = ["mcp", "--root", "."]
    args = parse(argv)
    cli.apply_standalone_defaults(args)
    env = cli.engine_environment(args, argv, {"FREECAD_LIB": "/lib"}, environ={"PATH": "/bin", "KEEP": "1"})
    assert json.loads(env["OPENFILLET_ENGINE_ARGS"]) == argv
    assert env["OPENFILLET_ROOT"] == engine_module.PACKAGE_ROOT
    assert (env["OPENFILLET_CONFIG"], env["OPENFILLET_DATA"]) == (user_dirs.config, user_dirs.data)
    assert (env["FREECAD_LIB"], env["KEEP"], env["PYTHONIOENCODING"]) == ("/lib", "1", "utf-8")

    # a relative --config or --data means the same file inside FreeCAD
    argv = ["--config", "c.json", "serve", "--data", "~/p"]
    args = parse(argv)
    cli.apply_standalone_defaults(args)
    env = cli.engine_environment(args, argv, environ={})
    assert env["OPENFILLET_CONFIG"] == os.path.abspath("c.json")
    assert env["OPENFILLET_DATA"] == os.path.abspath(os.path.expanduser("~/p"))  # Windows: one kind of slash


def test_inside_freecad_nothing_changes(user_dirs, monkeypatch):
    """freecadcmd -c "... c.main()" and the FreeCAD add-on: settings in FreeCAD's user data folder, no
    second FreeCAD."""
    monkeypatch.setitem(sys.modules, "FreeCAD", types.ModuleType("FreeCAD"))
    monkeypatch.setattr(cli, "run_in_freecad", lambda args, argv: pytest.fail("ran FreeCAD again"))
    seen = []
    monkeypatch.setattr(cli, "cmd_serve", lambda args: seen.append(args) or 0)
    assert cli.main(["serve"]) == 0
    assert (seen[0].config, seen[0].data) == (None, None)


@pytest.mark.parametrize("argv, message", [
    (["bench", "--tasks", "{tmp}/no-tasks"], "Invalid tasks"),
    (["bench", "--task", "nothing-*"], "No tasks match"),
    (["--config", "{config}", "bench", "--profile", "Nope"], "unknown profile 'Nope'"),
    (["bench", "--replay", "{tmp}/no-cassettes"], "No cassette folder"),
    (["mcp", "--root", "{tmp}/no-folder"], "is not a folder"),
    (["mcp", "--disable", "no_such_tool"], "unknown tool(s) no_such_tool"),
    (["mcp", "--groups", "cam,no_such_group"], "unknown group(s) no_such_group; the groups are core, drawings"),
    (["bench", "--cadgenbench", "{tmp}/no-data", "--profile", "x"], ""),
])
def test_mistakes_are_reported_without_starting_freecad(argv, message, user_dirs, tmp_path, capsys):
    """The command line and the settings are checked first, so a mistake costs no FreeCAD start
    (tests/conftest.py fails any test that gets as far as run_in_freecad)."""
    config = write_config(tmp_path)
    argv = [a.format(tmp=tmp_path, config=config) for a in argv]
    assert cli.main(argv) == 2
    assert message in capsys.readouterr().err


def test_an_unknown_chat_profile_is_reported_without_starting_freecad(user_dirs, tmp_path):
    with pytest.raises(SystemExit, match="unknown profile 'Nope'"):
        cli.main(["--config", write_config(tmp_path), "chat", "--profile", "Nope"])


@pytest.mark.parametrize("argv", [
    ["chat", "--prompt", "a cube"],
    ["serve", "--open"],
    ["mcp", "--root", "."],
    ["bench", "--solutions", "--task", "box-basic"],
    ["bench", "--profile", "Local", "--task", "box-basic"],
])
def test_without_freecad_the_command_runs_again_inside_it(argv, user_dirs, tmp_path, monkeypatch):
    handed = []
    monkeypatch.setattr(cli, "run_in_freecad", lambda args, argv: handed.append((args, argv)) or 5)
    stdout = sys.stdout
    argv = ["--config", write_config(tmp_path)] + argv
    assert cli.main(argv) == 5
    args, given = handed[0]
    assert given == argv and args.config == argv[1]
    assert sys.stdout is stdout  # mcp hands over before it claims stdout for the protocol


def test_with_freecad_importable_the_command_runs_here(user_dirs, tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "find_freecad", lambda: True)
    seen = []
    monkeypatch.setattr("openfillet.web.server.serve", lambda **kw: seen.append(kw) or 0)
    assert cli.main(["serve", "--port", "0"]) == 0  # the conftest guard fails the test if FreeCAD starts
    assert seen[0]["settings_path"] == user_dirs.config and seen[0]["data_dir"] == user_dirs.data


def test_commands_that_need_no_freecad_never_start_it(user_dirs, capsys):
    assert cli.main(["bench", "--list", "--category", "holes"]) == 0
    assert cli.main(["config-path"]) == 0
    assert capsys.readouterr().out.splitlines()[-1] == user_dirs.config


def test_inside_the_freecad_it_started_it_does_not_loop(user_dirs, monkeypatch, capsys):
    monkeypatch.setenv("OPENFILLET_ENGINE_ARGS", "[]")
    assert cli.main(["serve"]) == 2
    assert "FreeCAD could not be imported" in capsys.readouterr().err


def test_probing_for_freecad_keeps_the_mcp_stdout_clean(capfd, monkeypatch):
    def noisy():
        os.write(1, b"FreeCAD says hello\n")
        return True

    monkeypatch.setattr(cli, "find_freecad", noisy)
    assert cli._freecad_importable(quiet_stdout=True) is True
    os.write(1, b"protocol\n")
    out, err = capfd.readouterr()
    assert out == "protocol\n" and "FreeCAD says hello" in err


# ----------------------------------------------------------------------
# run_in_freecad
# ----------------------------------------------------------------------

def test_run_in_freecad_execs_the_engine_the_app_used_last(user_dirs, tmp_path, monkeypatch):
    calls = []

    def fake_exec(path, command, env):
        calls.append((path, command, env))
        raise SystemExit(0)  # exec does not return

    monkeypatch.setattr(os, "execvpe", fake_exec)
    monkeypatch.setattr(os, "name", "posix")
    remembered = Engine(["/opt/fc/bin/freecadcmd"], "/opt/fc", "used last time")
    with open(engine_memory(), "w") as fh:  # the user's cache folder, where the app writes it
        json.dump(remembered.to_json(), fh)
    monkeypatch.setattr(freecad, "_is_program", lambda p: p == "/opt/fc/bin/freecadcmd")
    argv = ["mcp", "--root", "."]
    args = parse(argv)
    cli.apply_standalone_defaults(args)
    with pytest.raises(SystemExit):
        run_in_freecad(args, argv)
    path, command, env = calls[0]
    assert command == ["/opt/fc/bin/freecadcmd", engine_module.BOOT_SCRIPT] and path == command[0]
    assert json.loads(env["OPENFILLET_ENGINE_ARGS"]) == argv and env["OPENFILLET_CONFIG"] == user_dirs.config


def test_run_in_freecad_ignores_an_engine_named_inside_the_projects_folder(user_dirs, tmp_path, monkeypatch, capsys):
    """The projects folder holds files from other people (shared projects, imported models): a
    ``freecad.json`` there, or a program inside it, must never be started as FreeCAD."""
    monkeypatch.setattr(os, "execvpe", lambda *a: pytest.fail("started %r as FreeCAD" % (a[0],)))
    monkeypatch.setattr(os, "name", "posix")
    planted = os.path.join(user_dirs.data, "shared-project", "freecadcmd")
    monkeypatch.setattr(freecad, "_is_program", lambda p: p == planted)
    os.makedirs(os.path.join(user_dirs.data, ".app"))
    with open(os.path.join(user_dirs.data, ".app", "freecad.json"), "w") as fh:  # where it used to be read
        json.dump(Engine([planted], user_dirs.data, "planted").to_json(), fh)
    args = parse(["mcp", "--root", "."])
    cli.apply_standalone_defaults(args)
    assert run_in_freecad(args, ["mcp", "--root", "."]) == 2
    # nor when the remembered engine itself points into the projects folder
    with open(engine_memory(), "w") as fh:
        json.dump(Engine([planted], user_dirs.data, "planted").to_json(), fh)
    assert run_in_freecad(args, ["mcp", "--root", "."]) == 2
    # nor when the cache folder is made to be inside the projects folder
    monkeypatch.setenv("OPENFILLET_CACHE", os.path.join(user_dirs.data, ".app"))
    assert run_in_freecad(args, ["mcp", "--root", "."]) == 2
    assert "openfillet install-freecad" in capsys.readouterr().err


def test_run_in_freecad_tries_the_next_engine_when_one_cannot_start(user_dirs, monkeypatch, capsys):
    tried = []

    def fake_exec(path, command, env):
        tried.append(path)
        raise OSError("bad program")

    monkeypatch.setattr(os, "execvpe", fake_exec)
    monkeypatch.setattr(os, "name", "posix")
    engines = [Engine(["/a/freecadcmd"], "A", "x"), Engine(["/b/FreeCAD", "-c"], "B", "x")]
    monkeypatch.setattr(freecad, "candidates", lambda explicit, remembered, exclude=(): engines)
    args = parse(["chat"])
    assert run_in_freecad(args, ["chat"]) == 2
    assert tried == ["/a/freecadcmd", "/b/FreeCAD"]
    err = capsys.readouterr().err
    assert "FreeCAD could not be started" in err and "A: bad program" in err and "B: bad program" in err


def test_run_in_freecad_without_freecad_says_how_to_get_it(user_dirs, capsys):
    assert run_in_freecad(parse(["serve"]), ["serve"]) == 2
    assert "openfillet install-freecad" in capsys.readouterr().err
    assert run_in_freecad(parse(["serve", "--freecad", "/nowhere"]), ["serve"]) == 2
    assert "No FreeCAD was found at /nowhere" in capsys.readouterr().err


def test_run_in_freecad_does_not_loop(user_dirs, monkeypatch, capsys):
    monkeypatch.setenv("OPENFILLET_ENGINE_ARGS", "[]")
    monkeypatch.setattr(freecad, "candidates", lambda *a: pytest.fail("looked for FreeCAD again"))
    assert run_in_freecad(parse(["chat"]), ["chat"]) == 2
    assert "FreeCAD could not be imported" in capsys.readouterr().err


@posix_only
def test_stdio_passes_straight_through_to_freecad(tmp_path):
    """End to end: the installed command, a FreeCAD (here a script) chosen with --freecad, the command
    line and settings in its environment, and stdin/stdout shared, as MCP's stdio protocol needs."""
    fake = tmp_path / "FreeCAD" / "bin" / "freecadcmd"
    fake.parent.mkdir(parents=True)
    fake.write_text('#!/bin/sh\n'
                    'echo "script=$1"\n'
                    'echo "args=$OPENFILLET_ENGINE_ARGS"\n'
                    'echo "config=$OPENFILLET_CONFIG"\n'
                    'echo "data=$OPENFILLET_DATA"\n'
                    'echo "pid=$$"\n'
                    'cat\n'
                    'echo "to stderr" >&2\n'
                    'exit 3\n')
    fake.chmod(0o755)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("OPENFILLET_", "FREECAD_"))}
    env.update(XDG_CONFIG_HOME=str(tmp_path / "cfg"), XDG_DATA_HOME=str(tmp_path / "share"),
               PYTHONPATH=engine_module.PACKAGE_ROOT)
    code = ("import sys, os; import openfillet.cli as c; c.find_freecad = lambda: False; print('pid=%d' % "
            "os.getpid(), file=sys.stderr); sys.exit(c.main(sys.argv[1:]))")
    done = subprocess.run([sys.executable, "-c", code, "mcp", "--freecad", str(fake), "--root", "."],
                          input=b'{"jsonrpc": "2.0", "id": 1, "method": "initialize"}\n', capture_output=True,
                          env=env, cwd=str(tmp_path), timeout=60)
    out = done.stdout.decode().splitlines()
    assert done.returncode == 3, done.stderr
    assert out[0] == "script=%s" % engine_module.BOOT_SCRIPT
    assert json.loads(out[1].split("=", 1)[1]) == ["mcp", "--freecad", str(fake), "--root", "."]
    assert out[2] == "config=%s" % (tmp_path / "cfg" / "openfillet" / "config.json")
    assert out[3] == "data=%s" % (tmp_path / "share" / "openfillet" / "projects")
    assert out[5] == '{"jsonrpc": "2.0", "id": 1, "method": "initialize"}'
    # the same process: an MCP client that stops the server stops FreeCAD
    assert out[4] == done.stderr.decode().splitlines()[0]
    assert "to stderr" in done.stderr.decode()


# ----------------------------------------------------------------------
# printing on consoles that are not UTF-8
# ----------------------------------------------------------------------

def stream(encoding):
    return io.TextIOWrapper(io.BytesIO(), encoding=encoding, newline="\n")  # as written, also on Windows


def test_ascii_output_becomes_utf8(monkeypatch):
    out, err = stream("ascii"), stream("cp1252")
    monkeypatch.setattr(sys, "stdout", out)
    monkeypatch.setattr(sys, "stderr", err)
    monkeypatch.setattr(sys, "stdin", stream("utf-8"))
    cli.utf8_output()
    print("±0.1 mm ⌀")
    print("±0.1 mm ⌀", file=sys.stderr)
    out.flush()
    err.flush()
    assert out.buffer.getvalue().decode("utf-8") == "±0.1 mm ⌀\n"
    assert err.buffer.getvalue().decode("cp1252") == "±0.1 mm ?\n"  # keeps its encoding, never fails


def test_tools_prints_on_an_ascii_console(monkeypatch):
    """`openfillet tools` under freecadcmd without LANG: a '±' in a description used to raise."""
    out = stream("ascii")
    monkeypatch.setattr(sys, "stdout", out)
    assert cli.main(["tools"]) == 0
    out.flush()
    assert "run_python" in out.buffer.getvalue().decode("utf-8")


def test_streams_without_reconfigure_are_left_alone(monkeypatch):
    class Plain:
        encoding = "ascii"

        def write(self, text):
            return len(text)

    monkeypatch.setattr(sys, "stdout", Plain())
    monkeypatch.setattr(sys, "stdin", None)
    cli.utf8_output()  # nothing to do, nothing raised
