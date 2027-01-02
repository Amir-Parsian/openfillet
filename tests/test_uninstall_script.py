"""uninstall.sh, the standalone uninstaller for Linux and macOS, in a throwaway home folder: it removes
OpenFillet's launchers, add-on, PATH line, AI app entries and, when asked, its data and a FreeCAD AppImage,
and leaves everything else alone."""

import json
import os
import shutil
import subprocess
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(os.path.dirname(HERE), "uninstall.sh")
MARKER = "# added by the OpenFillet installer"

pytestmark = pytest.mark.skipif(sys.platform == "win32" or not shutil.which("sh"), reason="needs a POSIX shell")


# FreeCAD's user folder and the program itself, where each system keeps them
FREECAD = {"Linux": (".local/share/FreeCAD", "Applications/FreeCAD_1.0.2-x86_64.AppImage"),
           "Darwin": ("Library/Application Support/FreeCAD", "Applications/FreeCAD.app")}


@pytest.fixture(params=["Linux", "Darwin"])
def system(request):
    """Both systems' folders are tried on either one: `uname` says which (see ``run``)."""
    return request.param


def home_with_openfillet(tmp_path, system):
    home = tmp_path / "home"
    user_dir, freecad = FREECAD[system]
    bin_dir = home / ".local" / "bin"
    bin_dir.mkdir(parents=True)
    for name in ("openfillet", "openfillet-app"):
        (bin_dir / name).write_text("#!/bin/sh\n%s\nexec python3 -m openfillet \"$@\"\n" % MARKER)
    (bin_dir / "mytool").write_text("#!/bin/sh\n")  # not ours
    (home / ".zshrc").write_text('alias ll=ls\nexport PATH="%s:$PATH"  %s\n' % (bin_dir, MARKER))
    (home / ".config" / "openfillet").mkdir(parents=True)
    (home / ".local" / "share" / "openfillet" / "projects" / "bracket").mkdir(parents=True)
    (home / user_dir / "Mod" / "openfillet").mkdir(parents=True)
    (home / "Applications").mkdir()
    (home / freecad).write_text("")
    (home / ".cursor").mkdir()
    (home / ".cursor" / "mcp.json").write_text(json.dumps({"mcpServers": {
        "openfillet": {"command": str(bin_dir / "openfillet"), "args": ["mcp"]}, "other": {"command": "y"}}}))
    (home / ".claude.json").write_text(json.dumps({"numStartups": 2, "projects": {"/p": {"mcpServers": {
        "freecad": {"command": "openfillet", "args": ["mcp"]}, "freecad-own": {"command": "freecadcmd"}}}}}))
    return home


def environment(home, system):
    """Stand-ins keep the script away from this computer's own processes, saved keys and /Applications."""
    tools = home.parent / "tools"
    tools.mkdir()
    for name, body in (("uname", "echo %s" % system), ("xcode-select", "exit 0"), ("ps", "exit 0"),
                       ("security", "exit 1"), ("secret-tool", "exit 1")):
        (tools / name).write_text("#!/bin/sh\n%s\n" % body)
        (tools / name).chmod(0o755)
    return {"HOME": str(home), "PATH": "%s:/usr/bin:/bin" % tools,
            "OPENFILLET_APPLICATIONS": str(home.parent / "no-applications")}


def run(home, system, *args):
    env = environment(home, system)
    return subprocess.run(["sh", SCRIPT] + list(args), env=env, stdin=subprocess.DEVNULL, capture_output=True,
                          text=True, timeout=120)


def test_dry_run_changes_nothing(tmp_path, system):
    home = home_with_openfillet(tmp_path, system)
    proc = run(home, system, "--dry-run")
    assert proc.returncode == 0, proc.stderr
    assert "would remove: %s" % (home / ".local" / "bin" / "openfillet") in proc.stdout
    assert "(with --remove-data)" in proc.stdout and "(with --remove-freecad)" in proc.stdout
    assert (home / ".local" / "bin" / "openfillet").exists() and MARKER in (home / ".zshrc").read_text()


def test_without_a_terminal_it_asks_for_yes(tmp_path, system):
    home = home_with_openfillet(tmp_path, system)
    env = environment(home, system)
    proc = subprocess.run(["setsid", "sh", SCRIPT] if shutil.which("setsid") else ["sh", SCRIPT], env=env,
                          stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=120)
    if "No terminal" not in proc.stdout:
        pytest.skip("a terminal is reachable here")
    assert proc.returncode == 2 and (home / ".local" / "bin" / "openfillet").exists()


def test_removes_openfillet_and_keeps_data(tmp_path, system):
    home = home_with_openfillet(tmp_path, system)
    proc = run(home, system, "--yes")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    bin_dir = home / ".local" / "bin"
    assert sorted(os.listdir(str(bin_dir))) == ["mytool"]
    user_dir, freecad = FREECAD[system]
    assert (home / user_dir).is_dir() and not (home / user_dir / "Mod" / "openfillet").exists()
    assert MARKER in (home / ".zshrc").read_text()  # mytool still needs the folder on the PATH
    assert json.loads((home / ".cursor" / "mcp.json").read_text()) == {"mcpServers": {"other": {"command": "y"}}}
    claude = json.loads((home / ".claude.json").read_text())
    assert claude["numStartups"] == 2 and list(claude["projects"]["/p"]["mcpServers"]) == ["freecad-own"]
    assert (home / ".config" / "openfillet").is_dir() and (home / ".local" / "share" / "openfillet" / "projects").is_dir()
    assert (home / freecad).exists()
    assert "were kept" in proc.stdout


def test_all_removes_data_and_freecad(tmp_path, system):
    home = home_with_openfillet(tmp_path, system)
    os.remove(str(home / ".local" / "bin" / "mytool"))
    proc = run(home, system, "--yes", "--all")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert (home / ".zshrc").read_text() == "alias ll=ls\n"
    for gone in (".config/openfillet", ".local/share/openfillet") + FREECAD[system]:
        assert not (home / gone).exists(), gone
