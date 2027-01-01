"""Adding OpenFillet's MCP server to AI apps (openfillet/mcp/clients.py, openfillet mcp-setup)."""

import json
import os
import sys

import pytest

from openfillet import cli, installation as inst
from openfillet.mcp import clients


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "home"
    h.mkdir()
    monkeypatch.setenv("HOME", str(h))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(h / ".config"))
    monkeypatch.setenv("APPDATA", str(h / "AppData" / "Roaming"))
    monkeypatch.setenv("LOCALAPPDATA", str(h / "AppData" / "Local"))
    monkeypatch.setenv("PATH", str(tmp_path / "no-tools"))
    monkeypatch.delenv("CODEX_HOME", raising=False)
    monkeypatch.setattr(os.path, "expanduser", lambda p: p.replace("~", str(h), 1) if p.startswith("~") else p)
    return h


ENTRY = {"command": "/opt/openfillet/bin/openfillet", "args": ["mcp", "--root", "/home/me/cad"]}


def test_the_command_for_each_kind_of_install(tmp_path):
    root = tmp_path / "bundle" / "app"
    root.mkdir(parents=True)
    (root / inst.BUNDLE_FILE).write_text(json.dumps({"kind": "appimage"}))
    assert clients.server_command({"APPIMAGE": "/a/OpenFillet.AppImage"}, "/tmp/.mount/py", str(root)) == \
        ("/a/OpenFillet.AppImage", [], {})
    (root / inst.BUNDLE_FILE).write_text(json.dumps({"kind": "macos"}))
    assert clients.server_command({}, "/App/python3", str(root)) == ("/App/python3", ["-s", "-E", "-m", "openfillet"], {})

    venv = tmp_path / "venv" / "bin"
    venv.mkdir(parents=True)
    name = "openfillet.exe" if os.name == "nt" else "openfillet"
    (venv / name).write_text("")
    assert clients.server_command({}, str(venv / "python"), str(tmp_path / "x")) == (str(venv / name), [], {})

    plain = tmp_path / "py" / "python"
    command, prefix, env = clients.server_command({}, str(plain), str(tmp_path / "src"))
    assert (command, prefix, env) == (str(plain), ["-m", "openfillet"], {"PYTHONPATH": str(tmp_path / "src")})


def test_entry_options():
    entry = clients.server_entry("/cad", True, {}, "/py/python", "/src")
    assert entry["args"][-4:] == ["mcp", "--root", "/cad", "--allow-python"]


def test_json_clients_add_replace_and_remove(home):
    path = home / ".cursor" / "mcp.json"
    path.parent.mkdir()
    path.write_text(json.dumps({"mcpServers": {"other": {"command": "x"}}, "keep": 1}))
    done = clients.connect("cursor", ENTRY)
    assert done["file"] == str(path)
    data = json.loads(path.read_text())
    assert data["keep"] == 1 and data["mcpServers"]["other"] == {"command": "x"}
    assert data["mcpServers"]["openfillet"] == ENTRY
    clients.connect("cursor", dict(ENTRY, args=["mcp"]))  # again: replaced, not added twice
    assert json.loads(path.read_text())["mcpServers"]["openfillet"]["args"] == ["mcp"]
    assert inst.read_record()["mcp"] == [{"client": "cursor", "label": "Cursor", "name": "openfillet",
                                          "file": str(path)}]
    assert clients.is_connected(clients.BY_ID["cursor"], str(home), dict(os.environ))

    assert clients.disconnect("cursor") is True
    assert json.loads(path.read_text())["mcpServers"] == {"other": {"command": "x"}}
    assert inst.read_record()["mcp"] == []


def test_vscode_uses_servers_with_a_type(home, monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    done = clients.connect("vscode", ENTRY)
    data = json.loads(open(done["file"]).read())
    assert data["servers"]["openfillet"] == dict({"type": "stdio"}, **ENTRY)


def test_a_file_openfillet_cannot_read_is_left_alone(home):
    path = home / ".cursor" / "mcp.json"
    path.parent.mkdir()
    path.write_text('{\n  // my servers\n  "mcpServers": {}\n}\n')
    with pytest.raises(clients.SetupError, match="left alone"):
        clients.connect("cursor", ENTRY)
    assert "// my servers" in path.read_text()


def test_codex_toml(home):
    path = home / ".codex" / "config.toml"
    path.parent.mkdir()
    path.write_text('model = "o4"\n\n[mcp_servers.other]\ncommand = "x"\n')
    clients.connect("codex", dict(ENTRY, env={"PYTHONPATH": "C:\\src"}))
    text = path.read_text()
    assert '[mcp_servers.openfillet]\ncommand = "/opt/openfillet/bin/openfillet"' in text
    assert 'env = { PYTHONPATH = "C:\\\\src" }' in text
    clients.connect("codex", ENTRY)
    assert path.read_text().count("[mcp_servers.openfillet]") == 1
    assert clients.disconnect("codex") is True
    assert path.read_text() == 'model = "o4"\n\n[mcp_servers.other]\ncommand = "x"\n'


def test_claude_code_through_its_command(home, tmp_path, monkeypatch):
    tools = tmp_path / "tools"
    tools.mkdir()
    exe = tools / ("claude.exe" if os.name == "nt" else "claude")
    exe.write_text("")
    exe.chmod(0o755)
    monkeypatch.setenv("PATH", str(tools))
    calls = []

    def run(command, **kw):
        calls.append(command)

        class R:
            returncode, stdout = 0, b""
        return R()

    done = clients.connect("claude-code", dict(ENTRY, env={"A": "b"}), run=run)
    assert done["how"] == "claude mcp add"
    assert calls[-1][1:] == ["mcp", "add", "--scope", "user", "-e", "A=b", "openfillet", "--",
                             ENTRY["command"]] + ENTRY["args"]
    assert clients.disconnect("claude-code", run=run) is True
    assert calls[-1][1:] == ["mcp", "remove", "--scope", "user", "openfillet"]


def test_claude_code_without_its_command_edits_its_file(home):
    path = home / ".claude.json"
    path.write_text(json.dumps({"numStartups": 3}))
    clients.connect("claude-code", ENTRY)
    data = json.loads(path.read_text())
    assert data["numStartups"] == 3 and data["mcpServers"]["openfillet"]["type"] == "stdio"


def test_status_and_command(home, capsys):
    (home / ".cursor").mkdir()
    found = {c["id"]: c for c in clients.status()}
    assert found["cursor"]["available"] and not found["cursor"]["connected"]
    assert not found["windsurf"]["available"]
    assert cli.main(["mcp-setup", "--add", "all", "--root", str(home / "cad"), "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert [a["client"] for a in out["added"]] == ["cursor"]
    assert (home / "cad").is_dir()
    assert cli.main(["mcp-setup", "--remove", "cursor", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["removed"] == [{"client": "cursor", "found": True}]
    assert cli.main(["mcp-setup", "--add", "nonsense", "--json"]) == 1


def test_uninstall_takes_the_entries_out(home):
    clients.connect("cursor", ENTRY)
    p = inst.plan(record=inst.read_record(), installation=inst.Installation("source", "", ""), home=str(home))
    results = inst.perform(p, record_file=os.environ["OPENFILLET_INSTALL_RECORD"])
    assert all(r.ok for r in results)
    assert "openfillet" not in json.loads((home / ".cursor" / "mcp.json").read_text())["mcpServers"]
