"""uninstall.sh, the standalone uninstaller for Linux and macOS, in a throwaway home folder: it removes
OpenFillet's launchers, add-on, PATH line, AI app entries and, when asked, its data and FreeCAD,
and leaves everything else alone. Every test runs with the folders of Linux and with those of macOS."""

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


# Stand-ins for the commands that reach beyond the home folder, so a test can't touch the computer it runs
# on: its keys, its running OpenFillet, its Python packages or its apps.
NOTHING = "exit 1\n"
STAND_INS = {name: NOTHING for name in (
    "brew", "pipx", "uv", "flatpak", "snap", "dpkg", "rpm", "sudo", "ps", "security", "secret-tool",
    "xcode-select", "update-desktop-database")}
PYTHON = '[ "$1" = -m ] && exit 1  # no pip\nexec "%s" "$@"\n' % sys.executable


class Computer:
    """A throwaway home folder and system folder with OpenFillet, its data and FreeCAD in them."""

    def __init__(self, tmp_path, system):
        self.home, self.root, self.bin = tmp_path / "home", tmp_path / "root", tmp_path / "bin"
        mac = system == "Darwin"
        self.addon_base = self.home / ("Library/Application Support/FreeCAD" if mac else ".local/share/FreeCAD")
        self.freecad = (self.root / "Applications" / "FreeCAD.app" if mac else
                        self.home / "Applications" / "FreeCAD_1.0.2-x86_64.AppImage")
        self.launchers = self.home / ".local" / "bin"
        for folder in (self.bin, self.launchers, self.home / ".config" / "openfillet", self.home / ".cursor",
                       self.home / ".local" / "share" / "openfillet" / "projects" / "bracket",
                       self.addon_base / "Mod" / "openfillet", self.freecad.parent):
            folder.mkdir(parents=True)
        if mac:
            self.freecad.mkdir()
        else:
            self.freecad.write_text("")
        for name, body in dict(STAND_INS, uname="echo %s\n" % system, python3=PYTHON, python=PYTHON).items():
            (self.bin / name).write_text("#!/bin/sh\n" + body)
            (self.bin / name).chmod(0o755)
        for name in ("openfillet", "openfillet-app"):
            (self.launchers / name).write_text("#!/bin/sh\n%s\nexec python3 -m openfillet \"$@\"\n" % MARKER)
        (self.launchers / "mytool").write_text("#!/bin/sh\n")  # not ours
        (self.home / ".zshrc").write_text('alias ll=ls\nexport PATH="%s:$PATH"  %s\n' % (self.launchers, MARKER))
        (self.home / ".cursor" / "mcp.json").write_text(json.dumps({"mcpServers": {
            "openfillet": {"command": str(self.launchers / "openfillet"), "args": ["mcp"]}, "other": {"command": "y"}}}))
        (self.home / ".claude.json").write_text(json.dumps({"numStartups": 2, "projects": {"/p": {"mcpServers": {
            "freecad": {"command": "openfillet", "args": ["mcp"]}, "freecad-own": {"command": "freecadcmd"}}}}}))

    def run(self, *args):
        env = {"HOME": str(self.home), "PATH": "%s:/usr/bin:/bin" % self.bin, "OPENFILLET_TEST_ROOT": str(self.root)}
        # a session of its own has no terminal to ask at
        return subprocess.run(["sh", SCRIPT] + list(args), env=env, stdin=subprocess.DEVNULL, capture_output=True,
                              text=True, timeout=120, start_new_session=True)


@pytest.fixture(params=["Linux", "Darwin"])
def computer(request, tmp_path):
    return Computer(tmp_path, request.param)


def test_dry_run_changes_nothing(computer):
    proc = computer.run("--dry-run")
    assert proc.returncode == 0, proc.stderr
    assert "would remove: %s" % (computer.launchers / "openfillet") in proc.stdout
    assert "(with --remove-data)" in proc.stdout
    assert "would remove: %s  (with --remove-freecad)" % computer.freecad in proc.stdout
    assert (computer.launchers / "openfillet").exists() and MARKER in (computer.home / ".zshrc").read_text()
    assert computer.freecad.exists()


def test_without_a_terminal_it_asks_for_yes(computer):
    proc = computer.run()
    assert proc.returncode == 2 and "No terminal" in proc.stdout
    assert (computer.launchers / "openfillet").exists()


def test_removes_openfillet_and_keeps_data(computer):
    home = computer.home
    proc = computer.run("--yes")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert os.listdir(str(computer.launchers)) == ["mytool"]
    assert not (computer.addon_base / "Mod" / "openfillet").exists()
    assert MARKER in (home / ".zshrc").read_text()  # mytool still needs the folder on the PATH
    assert json.loads((home / ".cursor" / "mcp.json").read_text()) == {"mcpServers": {"other": {"command": "y"}}}
    claude = json.loads((home / ".claude.json").read_text())
    assert claude["numStartups"] == 2 and list(claude["projects"]["/p"]["mcpServers"]) == ["freecad-own"]
    assert (home / ".config" / "openfillet").is_dir() and (home / ".local" / "share" / "openfillet" / "projects").is_dir()
    assert computer.freecad.exists()
    assert "were kept" in proc.stdout


def test_all_removes_data_and_freecad(computer):
    (computer.launchers / "mytool").unlink()
    proc = computer.run("--yes", "--all")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert (computer.home / ".zshrc").read_text() == "alias ll=ls\n"
    for gone in (computer.home / ".config" / "openfillet", computer.home / ".local" / "share" / "openfillet",
                 computer.addon_base, computer.freecad):
        assert not gone.exists(), gone
