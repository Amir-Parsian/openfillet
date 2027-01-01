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


def home_with_openfillet(tmp_path):
    home = tmp_path / "home"
    bin_dir = home / ".local" / "bin"
    bin_dir.mkdir(parents=True)
    for name in ("openfillet", "openfillet-app"):
        (bin_dir / name).write_text("#!/bin/sh\n%s\nexec python3 -m openfillet \"$@\"\n" % MARKER)
    (bin_dir / "mytool").write_text("#!/bin/sh\n")  # not ours
    (home / ".zshrc").write_text('alias ll=ls\nexport PATH="%s:$PATH"  %s\n' % (bin_dir, MARKER))
    (home / ".config" / "openfillet").mkdir(parents=True)
    (home / ".local" / "share" / "openfillet" / "projects" / "bracket").mkdir(parents=True)
    (home / ".local" / "share" / "FreeCAD" / "Mod" / "openfillet").mkdir(parents=True)
    (home / "Applications").mkdir()
    (home / "Applications" / "FreeCAD_1.0.2-x86_64.AppImage").write_text("")
    (home / ".cursor").mkdir()
    (home / ".cursor" / "mcp.json").write_text(json.dumps({"mcpServers": {
        "openfillet": {"command": str(bin_dir / "openfillet"), "args": ["mcp"]}, "other": {"command": "y"}}}))
    (home / ".claude.json").write_text(json.dumps({"numStartups": 2, "projects": {"/p": {"mcpServers": {
        "freecad": {"command": "openfillet", "args": ["mcp"]}, "freecad-own": {"command": "freecadcmd"}}}}}))
    return home


def run(home, *args):
    env = {"HOME": str(home), "PATH": "/usr/bin:/bin"}
    return subprocess.run(["sh", SCRIPT] + list(args), env=env, stdin=subprocess.DEVNULL, capture_output=True,
                          text=True, timeout=120)


def test_dry_run_changes_nothing(tmp_path):
    home = home_with_openfillet(tmp_path)
    proc = run(home, "--dry-run")
    assert proc.returncode == 0, proc.stderr
    assert "would remove: %s" % (home / ".local" / "bin" / "openfillet") in proc.stdout
    assert "(with --remove-data)" in proc.stdout and "(with --remove-freecad)" in proc.stdout
    assert (home / ".local" / "bin" / "openfillet").exists() and MARKER in (home / ".zshrc").read_text()


def test_without_a_terminal_it_asks_for_yes(tmp_path):
    home = home_with_openfillet(tmp_path)
    env = {"HOME": str(home), "PATH": "/usr/bin:/bin"}
    proc = subprocess.run(["setsid", "sh", SCRIPT] if shutil.which("setsid") else ["sh", SCRIPT], env=env,
                          stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=120)
    if "No terminal" not in proc.stdout:
        pytest.skip("a terminal is reachable here")
    assert proc.returncode == 2 and (home / ".local" / "bin" / "openfillet").exists()


def test_removes_openfillet_and_keeps_data(tmp_path):
    home = home_with_openfillet(tmp_path)
    proc = run(home, "--yes")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    bin_dir = home / ".local" / "bin"
    assert sorted(os.listdir(str(bin_dir))) == ["mytool"]
    assert not (home / ".local" / "share" / "FreeCAD" / "Mod" / "openfillet").exists()
    assert MARKER in (home / ".zshrc").read_text()  # mytool still needs the folder on the PATH
    assert json.loads((home / ".cursor" / "mcp.json").read_text()) == {"mcpServers": {"other": {"command": "y"}}}
    claude = json.loads((home / ".claude.json").read_text())
    assert claude["numStartups"] == 2 and list(claude["projects"]["/p"]["mcpServers"]) == ["freecad-own"]
    assert (home / ".config" / "openfillet").is_dir() and (home / ".local" / "share" / "openfillet" / "projects").is_dir()
    assert (home / "Applications" / "FreeCAD_1.0.2-x86_64.AppImage").exists()
    assert "were kept" in proc.stdout


def test_all_removes_data_and_freecad(tmp_path):
    home = home_with_openfillet(tmp_path)
    os.remove(str(home / ".local" / "bin" / "mytool"))
    proc = run(home, "--yes", "--all")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert (home / ".zshrc").read_text() == "alias ll=ls\n"
    for gone in (".config/openfillet", ".local/share/openfillet", ".local/share/FreeCAD",
                 "Applications/FreeCAD_1.0.2-x86_64.AppImage"):
        assert not (home / gone).exists(), gone
