"""Uninstalling: how a copy was installed, what the plan removes and keeps, and carrying it out
(openfillet/installation.py); the install record the installers write (openfillet record-install)."""

import json
import os
import subprocess
import sys
import time

import pytest

from openfillet import cli, installation as inst


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A home folder of its own, with the per-user folders inside it, in the same places on every system."""
    h = tmp_path / "home"
    h.mkdir()
    monkeypatch.setenv("HOME", str(h))
    monkeypatch.setenv("USERPROFILE", str(h))
    monkeypatch.setenv("XDG_DATA_HOME", str(h / ".local" / "share"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(h / ".config"))
    monkeypatch.setenv("LOCALAPPDATA", str(h / ".local" / "share"))
    monkeypatch.setenv("APPDATA", str(h / ".config"))
    monkeypatch.setenv("OPENFILLET_CACHE", str(h / ".cache" / "openfillet"))
    for var in ("OPENFILLET_CONFIG", "OPENFILLET_DATA", "APPIMAGE"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(os.path, "expanduser", lambda p: p.replace("~", str(h), 1) if p.startswith("~") else p)
    return h


@pytest.fixture
def as_source(monkeypatch):
    """The copy under test counts as a source folder, so no test can remove a real installation."""
    real = inst.detect
    monkeypatch.setattr(inst, "detect", lambda record=None, package_root=None, environ=None:
                        real(record or {}, os.path.dirname(os.path.abspath(__file__)) + "/../", environ or {}))


def write(path, text=""):
    os.makedirs(os.path.dirname(str(path)), exist_ok=True)
    with open(str(path), "w", encoding="utf-8") as fh:
        fh.write(text)
    return str(path)


def files_for(h):
    return inst.user_files()


# ----------------------------------------------------------------------
# how it was installed
# ----------------------------------------------------------------------

def test_detect_double_click_installs(tmp_path):
    root = tmp_path / "OpenFillet" / "app"
    write(root / inst.BUNDLE_FILE, json.dumps({"kind": "windows"}))
    found = inst.detect({}, str(root), {})
    assert found.method == "windows-setup" and found.is_bundle
    assert found.uninstaller == str(tmp_path / "OpenFillet" / "unins000.exe")

    mac = tmp_path / "OpenFillet.app" / "Contents" / "Resources" / "app"
    write(mac / inst.BUNDLE_FILE, json.dumps({"kind": "macos"}))
    assert inst.detect({}, str(mac), {}).where == str(tmp_path / "OpenFillet.app")

    image = tmp_path / "mnt" / "usr" / "app"
    write(image / inst.BUNDLE_FILE, json.dumps({"kind": "appimage"}))
    found = inst.detect({}, str(image), {"APPIMAGE": "/home/me/OpenFillet.AppImage"})
    assert (found.method, found.where) == ("appimage", "/home/me/OpenFillet.AppImage")


def test_detect_other_ways(tmp_path):
    home = str(tmp_path / "app")
    lib = os.path.join(home, "lib")
    assert inst.detect({"method": "files", "app_home": home}, lib, {}).method == "files"
    venv = os.path.join(home, "venv", "lib", "python3.12", "site-packages")
    assert inst.detect({"method": "venv", "app_home": home}, venv, {}).method == "venv"
    assert inst.detect({}, "/h/.local/pipx/venvs/openfillet/lib/python3.12/site-packages", {}).method == "pipx"
    assert inst.detect({}, r"C:\Users\me\pipx\venvs\openfillet\Lib\site-packages", {}).method == "pipx"
    assert inst.detect({}, "/h/.local/share/uv/tools/openfillet/lib/python3.12/site-packages", {}).method == "uv"
    assert inst.detect({}, "/usr/lib/python3/dist-packages", {}).method == "pip"
    src = tmp_path / "checkout"
    write(src / "pyproject.toml")
    assert inst.detect({}, str(src), {}).method == "source"
    assert inst.detect({}, str(tmp_path / "somewhere"), {}).method == "unknown"


# ----------------------------------------------------------------------
# the plan
# ----------------------------------------------------------------------

def venv_install(h):
    app_home = h / ".local" / "share" / "openfillet" / "app"
    write(app_home / "venv" / "bin" / "openfillet", "#!/bin/sh\n")
    bin_dir = h / ".local" / "bin"
    os.makedirs(str(bin_dir))
    launcher = bin_dir / "openfillet"
    os.symlink(str(app_home / "venv" / "bin" / "openfillet"), str(launcher))
    line = 'export PATH="%s:$PATH"  # %s' % (bin_dir, inst.MARKER)
    write(h / ".profile", "umask 022\n\n%s\n" % line)
    record = {"method": "venv", "app_home": str(app_home), "bin_dir": str(bin_dir), "launchers": [str(launcher)]}
    return inst.Installation("venv", str(app_home), str(app_home / "venv"), record=record), record


@pytest.mark.skipif(os.name == "nt", reason="symlinks and shell startup files")
def test_plan_and_perform_an_installer_install(home):
    installation, record = venv_install(home)
    p = inst.plan(record=record, installation=installation, environ=dict(os.environ), home=str(home))
    actions = [(s.group, s.action) for s in p.steps]
    assert ("program", "delete") in actions and ("path", "rc-line") in actions
    assert not any(s.group == "data" for s in p.steps)

    record_file = inst.write_record(record)
    results = inst.perform(p, record_file=record_file)
    assert all(r.ok for r in results), [r.detail for r in results]
    assert not os.path.exists(installation.where)
    assert not os.path.lexists(str(home / ".local" / "bin" / "openfillet"))
    assert open(str(home / ".profile")).read() == "umask 022\n"
    assert not os.path.exists(record_file)


@pytest.mark.skipif(os.name == "nt", reason="symlinks and shell startup files")
def test_the_path_line_stays_when_other_programs_need_the_folder(home):
    installation, record = venv_install(home)
    write(home / ".local" / "bin" / "other-tool", "#!/bin/sh\n")
    p = inst.plan(record=record, installation=installation, environ=dict(os.environ), home=str(home))
    assert not any(s.action == "rc-line" for s in p.steps)
    assert any("PATH" in k for k in p.kept)


def test_a_launcher_the_user_changed_is_kept(home):
    app_home = home / "app"
    os.makedirs(str(app_home))
    mine = write(home / "bin" / "openfillet", "#!/bin/sh\necho mine\n")
    ours = write(home / "bin" / "openfillet-app", "#!/bin/sh\n# %s\n" % inst.MARKER)
    record = {"method": "files", "app_home": str(app_home), "launchers": [mine, ours]}
    installation = inst.Installation("files", str(app_home), str(app_home), record=record)
    p = inst.plan(record=record, installation=installation, home=str(home))
    deleted = [s.target for s in p.steps if s.action == "delete"]
    assert ours in deleted and mine not in deleted
    assert any(mine in k for k in p.kept)


def test_projects_and_settings_are_kept_unless_asked(home):
    write(home / ".config" / "openfillet" / "config.json", '{"profiles": [{"id": "a1"}]}')
    os.makedirs(str(home / ".local" / "share" / "openfillet" / "projects" / "bracket"))
    installation = inst.Installation("source", str(home), str(home))
    kept = inst.plan(record={}, installation=installation, home=str(home))
    assert not any(s.group == "data" for s in kept.steps)
    assert any("projects (1)" in k for k in kept.kept)

    gone = inst.plan(remove_data=True, record={}, installation=installation, home=str(home))
    targets = {s.action: s.target for s in gone.steps if s.group == "data"}
    assert "keys" in targets
    deleted = [s.target for s in gone.steps if s.action == "delete"]
    assert str(home / ".config" / "openfillet") in deleted
    assert str(home / ".local" / "share" / "openfillet" / "projects") in deleted
    results = inst.perform(gone, record_file=str(home / "record.json"))
    assert all(r.ok for r in results)
    assert not os.path.exists(str(home / ".local" / "share" / "openfillet" / "projects"))


def test_a_projects_folder_the_user_chose_is_never_deleted(home, monkeypatch):
    chosen = home / "My CAD"
    os.makedirs(str(chosen / "bracket"))
    write(chosen / "notes.txt", "mine")
    monkeypatch.setenv("OPENFILLET_DATA", str(chosen))
    p = inst.plan(remove_data=True, record={}, installation=inst.Installation("source", "", ""), home=str(home))
    assert str(chosen) not in [s.target for s in p.steps]
    assert any(str(chosen) in k for k in p.kept)


def test_freecad_that_openfillet_installed(home):
    from openfillet.desktop.freecad import downloads_dir

    image = write(os.path.join(downloads_dir(), "FreeCAD_1.0.2-Linux-x86_64.AppImage"), "x")
    record = {"freecad": [{"path": image, "how": "download"}, {"path": "", "how": "brew"}]}
    installation = inst.Installation("source", "", "")
    kept = inst.plan(record=record, installation=installation, home=str(home))
    assert not any(s.group == "freecad" for s in kept.steps)
    assert len([k for k in kept.kept if "FreeCAD" in k]) == 2
    removed = inst.plan(remove_freecad=True, record=record, installation=installation, home=str(home))
    steps = [s for s in removed.steps if s.group == "freecad"]
    assert [s.action for s in steps] == ["delete", "run"]
    assert steps[1].target == ["brew", "uninstall", "--cask", "freecad"]


def test_mcp_entries_and_menu_entries_go(home):
    entry = write(home / ".local" / "share" / "applications" / "openfillet.desktop", "[Desktop Entry]\n")
    record = {"mcp": [{"client": "cursor", "label": "Cursor", "file": str(home / ".cursor" / "mcp.json")}],
              "shortcuts": [entry]}
    p = inst.plan(record=record, installation=inst.Installation("source", "", ""), home=str(home))
    assert [s.group for s in p.steps] == ["mcp", "menu"]
    removed = []
    results = inst.perform(p, mcp_remove=removed.append, record_file=str(home / "r.json"))
    assert all(r.ok for r in results) and removed == [record["mcp"][0]]
    assert not os.path.exists(entry)


def test_pipx_and_windows_steps(home, monkeypatch):
    tools = home / "tools"
    write(tools / ("pipx.exe" if os.name == "nt" else "pipx"), "")
    os.chmod(str(tools / ("pipx.exe" if os.name == "nt" else "pipx")), 0o755)
    environ = dict(os.environ, PATH=str(tools))
    p = inst.plan(record={}, installation=inst.Installation("pipx", "", ""), environ=environ, home=str(home))
    step = [s for s in p.steps if s.group == "program"][0]
    assert step.action == "run" and step.target[1:] == ["uninstall", "openfillet"]

    setup = inst.Installation("windows-setup", r"C:\OpenFillet", "", r"C:\OpenFillet\unins000.exe")
    p = inst.plan(record={}, installation=setup, home=str(home))
    step = [s for s in p.steps if s.group == "program"][0]
    assert step.later and step.target == [r"C:\OpenFillet\unins000.exe", "/SILENT", "/FROMAPP"]
    assert not any(s.group == "program" for s in inst.plan(keep_program=True, record={}, installation=setup,
                                                           home=str(home)).steps)


def test_the_script_for_later_keeps_paths_out_of_its_text():
    folder, tool = "C:\\Jörg & Söhne 100%\\app", ["C:\\R&D\\pipx.exe", "uninstall", "openfillet"]
    text, values = inst._later_script([inst.Step("program", "", "delete", folder, later=True),
                                       inst.Step("program", "", "run", tool, later=True)], 4711)
    assert values == {"OPENFILLET_LATER_0": folder,
                      "OPENFILLET_LATER_1": '"C:\\R&D\\pipx.exe" "uninstall" "openfillet"'}
    text.encode("ascii")
    assert "4711" in text and text.count("\n") == text.count("\r\n") == text.count("\r")
    assert text.index(":remove") < text.index("%OPENFILLET_LATER_0%") < text.index("%OPENFILLET_LATER_1%")


@pytest.mark.skipif(sys.platform != "win32", reason="runs a Windows command script")
def test_windows_removes_the_program_once_it_has_closed(tmp_path):
    folder, launcher = tmp_path / "Jörg & Söhne 100%" / "app", tmp_path / "openfillet.cmd"
    write(folder / "lib" / "module.py", "x = 1")
    write(launcher, "@echo off")
    script = write(tmp_path / "other uninstaller.py", "open(__file__ + '.ran', 'w').close()")
    program = subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.read()"], stdin=subprocess.PIPE,
                               cwd=str(folder))
    try:
        inst._run_later([inst.Step("program", "", "delete", str(folder), later=True),
                         inst.Step("program", "", "delete", str(launcher), later=True),
                         inst.Step("program", "", "run", [sys.executable, script], later=True)], program.pid)
        time.sleep(5)
        assert (folder / "lib" / "module.py").exists() and launcher.exists()  # not while it runs
    finally:
        program.stdin.close()
        program.wait(30)
    deadline = time.time() + 60
    while time.time() < deadline and not os.path.exists(script + ".ran"):
        time.sleep(0.5)
    assert not folder.exists() and not launcher.exists() and os.path.exists(script + ".ran")


def test_steps_for_later_are_handed_over_and_failures_reported(home):
    later = inst.Step("program", "Delete the program", "delete", str(home / "app"), later=True)
    broken = inst.Step("freecad", "Uninstall FreeCAD", "run", ["false-program"])
    p = inst.Plan(inst.Installation("files"), [later, broken], [], inst.user_files())

    def run(command, **kw):
        class R:
            returncode, stdout = 3, b"no such thing"
        return R()

    handed = []
    record = inst.write_record({"method": "files"}, str(home / "r.json"))
    results = inst.perform(p, run=run, later_runner=lambda steps, pid: handed.append((steps, pid)),
                           record_file=record)
    assert [r.ok for r in results] == [True, False] and "no such thing" in results[1].detail
    assert handed and handed[0][0] == [later] and handed[0][1] == os.getpid()
    assert os.path.exists(record)  # kept: something it names is still there


# ----------------------------------------------------------------------
# the record and the menu entries
# ----------------------------------------------------------------------

def test_record_install_and_freecad_notes(home, monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    app = write(home / ".local" / "bin" / "openfillet-app", "")
    data = inst.record_install("venv", "install.sh", str(home / "app"), str(home / "bin"), [app], menu=True,
                               app_command=[app], freecad_how="brew")
    assert data["method"] == "venv" and data["launchers"] == [app]
    entry = str(home / ".local" / "share" / "applications" / "openfillet.desktop")
    assert entry in data["shortcuts"]
    text = open(entry).read()
    assert "Exec=%s" % inst._desktop_quote(app) in text and inst.MARKER in text
    assert data["freecad"] == [{"path": "", "how": "brew"}]
    inst.note_freecad("/x/FreeCAD.AppImage", "download")
    inst.note_freecad("/x/FreeCAD.AppImage", "download")  # not twice
    assert len(inst.read_record()["freecad"]) == 2


def test_desktop_entry_quoting():
    assert inst._desktop_quote("/usr/bin/openfillet") == "/usr/bin/openfillet"
    assert inst._desktop_quote("/home/me/My Apps/OpenFillet.AppImage") == '"/home/me/My Apps/OpenFillet.AppImage"'
    assert inst._desktop_quote('/a/$b"c') == '"/a/\\$b\\"c"'
    assert inst._desktop_quote("100%") == "100%%"


def test_windows_uninstall_command():
    env = {"ComSpec": r"C:\Windows\system32\cmd.exe"}
    assert inst.windows_uninstall_command([r"C:\Users\me\.local\bin\openfillet.cmd"], env) == \
        r'"C:\Windows\system32\cmd.exe" /c ""C:\Users\me\.local\bin\openfillet.cmd" uninstall --pause"'
    assert inst.windows_uninstall_command([r"C:\pipx\openfillet.exe"], env) == r'"C:\pipx\openfillet.exe" uninstall --pause'
    assert inst.windows_uninstall_command([r"C:\bin\openfillet-app.cmd"], env) == ""


def test_appimage_keeps_its_menu_entry_current(home, tmp_path, monkeypatch):
    root = tmp_path / "mount" / "usr" / "app"
    write(root / inst.BUNDLE_FILE, json.dumps({"kind": "appimage"}))
    image = str(home / "Apps" / "OpenFillet-x86_64.AppImage")
    inst.ensure_bundle_setup(dict(os.environ, APPIMAGE=image), str(root))
    entry = str(home / ".local" / "share" / "applications" / "openfillet.desktop")
    assert "Exec=%s" % inst._desktop_quote(image) in open(entry).read()
    assert entry in inst.read_record()["shortcuts"]


# ----------------------------------------------------------------------
# the command
# ----------------------------------------------------------------------

def test_uninstall_command_json_and_refusal(home, as_source, monkeypatch, capsys):
    monkeypatch.setattr(inst, "_interactive", lambda: False)
    assert cli.main(["uninstall", "--dry-run", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["dry_run"] and out["installation"]["version"]
    assert cli.main(["uninstall"]) == 2  # not at a terminal and no --yes: nothing happens
    assert "--yes" in capsys.readouterr().err
    assert cli.main(["uninstall", "--yes", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["ok"] is True


def test_uninstall_asks_at_a_terminal(home, as_source, monkeypatch, capsys):
    os.makedirs(str(home / ".local" / "share" / "openfillet" / "projects" / "bracket"))
    monkeypatch.setattr(inst, "_interactive", lambda: True)
    answers = iter(["n", "n"])  # keep the projects; then do not uninstall
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))
    assert cli.main(["uninstall"]) == 1
    assert "Nothing was changed" in capsys.readouterr().out
    assert os.path.isdir(str(home / ".local" / "share" / "openfillet" / "projects" / "bracket"))


def test_record_install_command(home, monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")  # no menu entry
    assert cli.main(["record-install", "--method", "pipx", "--installer", "install.sh", "--menu",
                     "--app-command", "/x/openfillet-app"]) == 0
    data = inst.read_record()
    assert data["method"] == "pipx" and data["installer"] == "install.sh" and data["shortcuts"] == []


def test_install_freecad_remembers_what_it_installed(home, tmp_path):
    from openfillet.desktop import install_freecad

    programs = tmp_path / "AppData" / "Local" / "Programs"
    os.makedirs(str(programs / "FreeCAD 1.0"))
    install_freecad.remember(str(programs))
    install_freecad.remember(str(tmp_path / "FreeCAD 1.0.app"))
    assert inst.read_record()["freecad"] == [{"path": str(programs / "FreeCAD 1.0"), "how": "installer"},
                                             {"path": str(tmp_path / "FreeCAD 1.0.app"), "how": "download"}]


# ----------------------------------------------------------------------
# Settings > This computer, through the desktop app's control address
# ----------------------------------------------------------------------

def test_control_passes_the_query(tmp_path):
    import urllib.request

    from openfillet.desktop.engine import EngineControl

    control = EngineControl("k")
    seen = []
    control.query_handlers["uninstall"] = lambda q: seen.append(q) or {"steps": 2}
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        req = urllib.request.Request(control.url + "/uninstall?data=1&freecad=0", data=b"k", method="POST")
        with opener.open(req, timeout=5) as r:
            assert json.loads(r.read()) == {"ok": True, "result": {"steps": 2}}
        assert seen == [{"data": "1", "freecad": "0"}]
    finally:
        control.close()


def test_computer_actions(home, as_source, monkeypatch):
    from openfillet.desktop.computer import ComputerActions

    opened = []
    monkeypatch.setattr("webbrowser.open", lambda url, *a, **k: opened.append(url) or True)
    config = write(home / ".config" / "openfillet" / "config.json", '{"profiles": []}')
    projects = home / ".local" / "share" / "openfillet" / "projects"
    os.makedirs(str(projects / "bracket"))
    (home / ".cursor").mkdir()
    quits = []
    actions = ComputerActions(config, str(projects), lambda: quits.append(1))
    about = actions.handlers()["computer"]({})
    assert about["project_count"] == 1 and about["installation"]["method"]
    assert {c["id"]: c for c in about["clients"]}["cursor"]["available"]

    done = actions.handlers()["mcp-connect"]({"client": "cursor", "root": str(home / "cad"), "python": "0"})
    assert done["label"] == "Cursor" and (home / "cad").is_dir()
    with pytest.raises(RuntimeError):
        actions.handlers()["mcp-connect"]({"client": "nonsense"})

    assert actions.finish(True) == 0 and not opened  # nothing asked: nothing done
    answer = actions.handlers()["uninstall"]({"data": "1"})
    assert any("projects" in s for s in answer["steps"])
    import time

    for _ in range(50):
        if quits:
            break
        time.sleep(0.02)
    assert quits == [1] and actions.requested == {"remove_data": True, "remove_freecad": False}
    assert actions.finish(True, say=lambda s: None) == 0
    assert not projects.exists() and not os.path.exists(config)
    assert "openfillet" not in json.loads((home / ".cursor" / "mcp.json").read_text())["mcpServers"]
    assert opened and opened[0].startswith("file:")
