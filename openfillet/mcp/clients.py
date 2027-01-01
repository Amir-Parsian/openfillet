"""Adding OpenFillet's MCP server to the AI apps on this computer (``openfillet mcp-setup``, and
Settings > This computer in the desktop app).

Each client keeps its MCP servers in a file of its own (Claude Desktop, Cursor, Windsurf, VS Code,
Gemini CLI, LM Studio, Codex) or behind its command line (Claude Code). The entry starts this very
copy of OpenFillet, however it was installed (:func:`server_command`): the launcher of a pipx, uv or
installer install, the Python inside a double-click install, or the AppImage file. Each entry added is
written to the install record, so ``openfillet uninstall`` takes it out again.

The entry is called ``openfillet``. An entry of that name the user wrote is replaced; entries of
other names (``freecad`` from the README's examples, say) are left alone.
"""

from __future__ import annotations

import glob
import json
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Tuple

from ..installation import PACKAGE_ROOT, _console_python, _norm, add_to_record, drop_from_record, read_bundle

SERVER_NAME = "openfillet"


class SetupError(Exception):
    """A client's configuration could not be changed; the message says what to do instead."""


# ----------------------------------------------------------------------
# the command a client starts
# ----------------------------------------------------------------------

def _site_dirs() -> List[str]:
    import site

    dirs: List[str] = []
    try:
        dirs += site.getsitepackages()
    except AttributeError:  # pragma: no cover - old virtualenv
        pass
    try:
        dirs.append(site.getusersitepackages())
    except AttributeError:  # pragma: no cover
        pass
    return dirs


def server_command(environ: Optional[Dict[str, str]] = None, executable: Optional[str] = None,
                   package_root: str = PACKAGE_ROOT) -> Tuple[str, List[str], Dict[str, str]]:
    """(program, arguments before ``mcp``, environment) that start this copy of OpenFillet."""
    environ = dict(os.environ) if environ is None else environ
    kind = read_bundle(package_root).get("kind")
    if kind == "appimage" and environ.get("APPIMAGE"):  # the mounted folder goes away with the process
        return environ["APPIMAGE"], [], {}
    exe = _console_python(executable or sys.executable)
    if kind in ("windows", "macos"):  # -s -E: the user's own Python settings cannot reach the bundled one
        return exe, ["-s", "-E", "-m", "openfillet"], {}
    folder = os.path.dirname(exe)
    for name in (("openfillet.exe",) if os.name == "nt" else ("openfillet",)):
        launcher = os.path.join(folder, name)
        if os.path.isfile(launcher):  # a console script of the same environment (pipx, uv, venv, pip)
            return launcher, [], {}
    env: Dict[str, str] = {}
    if _norm(package_root) not in {_norm(d) for d in _site_dirs()}:
        env["PYTHONPATH"] = package_root
    return exe, ["-m", "openfillet"], env


def default_root(home: Optional[str] = None) -> str:
    """The folder the client's file tools (imports, exports, drawings) are kept in by default."""
    home = home or os.path.expanduser("~")
    docs = os.path.join(home, "Documents")
    return os.path.join(docs if os.path.isdir(docs) else home, "OpenFillet")


def server_entry(root: Optional[str] = None, allow_python: bool = False, environ: Optional[Dict[str, str]] = None,
                 executable: Optional[str] = None, package_root: str = PACKAGE_ROOT) -> Dict[str, Any]:
    command, prefix, env = server_command(environ, executable, package_root)
    args = prefix + ["mcp"]
    if root:
        args += ["--root", root]
    if allow_python:
        args.append("--allow-python")
    entry: Dict[str, Any] = {"command": command, "args": args}
    if env:
        entry["env"] = env
    return entry


# ----------------------------------------------------------------------
# the clients
# ----------------------------------------------------------------------

@dataclass
class Client:
    id: str
    label: str
    style: str  # json, claude-code, codex
    key: str = "mcpServers"  # json: the object that holds the servers
    typed: bool = False  # json: entries carry "type": "stdio"
    restart: str = ""  # what the user does for the client to see the change

    def config_files(self, home: str, environ: Dict[str, str]) -> List[str]:
        return _paths(self.id, home, environ)

    def config_file(self, home: str, environ: Dict[str, str]) -> str:
        files = self.config_files(home, environ)
        for f in files:
            if os.path.isfile(f):
                return f
        for f in files:
            if os.path.isdir(os.path.dirname(f)):
                return f
        return files[0] if files else ""


CLIENTS = [
    Client("claude-desktop", "Claude Desktop", "json", restart="Quit Claude Desktop and open it again."),
    Client("claude-code", "Claude Code", "claude-code", typed=True, restart="Start a new Claude Code session."),
    Client("cursor", "Cursor", "json", restart="Reopen Cursor, or turn the server on in Cursor's MCP settings."),
    Client("windsurf", "Windsurf", "json", restart="Refresh the MCP servers in Windsurf."),
    Client("vscode", "VS Code (Copilot)", "json", key="servers", typed=True,
           restart="Start the server from VS Code's MCP list, or reload the window."),
    Client("gemini", "Gemini CLI", "json", restart="Start Gemini CLI again."),
    Client("lmstudio", "LM Studio", "json", restart="LM Studio picks it up by itself, or restart it."),
    Client("codex", "Codex", "codex", restart="Start Codex again."),
]
BY_ID = {c.id: c for c in CLIENTS}
COMMANDS = {"claude-code": "claude", "codex": "codex", "gemini": "gemini"}


def _appdata(home: str, environ: Dict[str, str]) -> str:
    return environ.get("APPDATA") or os.path.join(home, "AppData", "Roaming")


def _app_support(home: str) -> str:
    return os.path.join(home, "Library", "Application Support")


def _xdg_config(home: str, environ: Dict[str, str]) -> str:
    return environ.get("XDG_CONFIG_HOME") or os.path.join(home, ".config")


def _paths(client: str, home: str, environ: Dict[str, str]) -> List[str]:
    mac, win = sys.platform == "darwin", os.name == "nt"
    if client == "claude-desktop":
        name = "claude_desktop_config.json"
        if mac:
            return [os.path.join(_app_support(home), "Claude", name)]
        if win:
            local = environ.get("LOCALAPPDATA") or os.path.join(home, "AppData", "Local")
            store = sorted(glob.glob(os.path.join(local, "Packages", "Claude_*", "LocalCache", "Roaming", "Claude")))
            return [os.path.join(d, name) for d in store] + [os.path.join(_appdata(home, environ), "Claude", name)]
        return [os.path.join(_xdg_config(home, environ), "Claude", name)]
    if client == "claude-code":
        return [os.path.join(home, ".claude.json")]
    if client == "cursor":
        return [os.path.join(home, ".cursor", "mcp.json")]
    if client == "windsurf":
        return [os.path.join(home, ".codeium", "windsurf", "mcp_config.json")]
    if client == "vscode":
        if mac:
            base = os.path.join(_app_support(home), "Code")
        elif win:
            base = os.path.join(_appdata(home, environ), "Code")
        else:
            base = os.path.join(_xdg_config(home, environ), "Code")
        return [os.path.join(base, "User", "mcp.json")]
    if client == "gemini":
        return [os.path.join(home, ".gemini", "settings.json")]
    if client == "lmstudio":
        return [os.path.join(home, ".lmstudio", "mcp.json")]
    if client == "codex":
        return [os.path.join(environ.get("CODEX_HOME") or os.path.join(home, ".codex"), "config.toml")]
    return []


# ----------------------------------------------------------------------
# reading and writing their files
# ----------------------------------------------------------------------

def _read_json(path: str) -> Dict[str, Any]:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            text = fh.read()
    except FileNotFoundError:
        return {}
    if not text.strip():
        return {}
    try:
        data = json.loads(text)
    except ValueError:
        raise SetupError("%s holds something OpenFillet cannot read (comments, or a typing error), so it was "
                         "left alone." % path)
    if not isinstance(data, dict):
        raise SetupError("%s does not hold a JSON object, so it was left alone." % path)
    return data


def _write(path: str, text: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".openfillet-tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(text)
    try:
        os.chmod(tmp, os.stat(path).st_mode & 0o777)
    except OSError:
        pass
    os.replace(tmp, path)


def _toml_string(s: str) -> str:
    return json.dumps(s)  # a JSON string is a TOML basic string


def _toml_block(entry: Dict[str, Any]) -> str:
    lines = ["[mcp_servers.%s]" % SERVER_NAME, "command = %s" % _toml_string(entry["command"]),
             "args = [%s]" % ", ".join(_toml_string(a) for a in entry["args"])]
    if entry.get("env"):
        lines.append("env = { %s }" % ", ".join("%s = %s" % (k, _toml_string(v)) for k, v in entry["env"].items()))
    return "\n".join(lines) + "\n"


def _toml_without(text: str) -> Tuple[str, bool]:
    """``text`` without the ``[mcp_servers.openfillet]`` table (and its sub-tables)."""
    out: List[str] = []
    skipping = found = False
    head = "[mcp_servers.%s" % SERVER_NAME
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("["):
            skipping = stripped == head + "]" or stripped.startswith(head + ".")
            found = found or skipping
        if not skipping:
            out.append(line)
    while out and not out[-1].strip():
        out.pop()
    return ("\n".join(out) + "\n" if out else ""), found


def _read_text(path: str) -> str:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return fh.read()
    except FileNotFoundError:
        return ""


def _claude_cli(environ: Dict[str, str]) -> Optional[str]:
    return shutil.which("claude", path=environ.get("PATH"))


Run = Callable[..., Any]


def is_connected(client: Client, home: str, environ: Dict[str, str]) -> bool:
    path = client.config_file(home, environ)
    try:
        if client.style == "codex":
            return _toml_without(_read_text(path))[1]
        data = _read_json(path)
    except (SetupError, OSError):
        return False
    return isinstance(data.get(client.key), dict) and SERVER_NAME in data[client.key]


def is_available(client: Client, home: str, environ: Dict[str, str]) -> bool:
    """Whether the client seems to be installed: its folder exists, or its command is on the PATH."""
    command = COMMANDS.get(client.id)
    if command and shutil.which(command, path=environ.get("PATH")):
        return True
    files = client.config_files(home, environ)
    if client.id == "claude-code":  # its file sits in the home folder, which always exists
        return any(os.path.isfile(f) for f in files)
    return any(os.path.isdir(os.path.dirname(f)) for f in files)


def status(home: Optional[str] = None, environ: Optional[Dict[str, str]] = None) -> List[Dict[str, Any]]:
    home = home or os.path.expanduser("~")
    environ = dict(os.environ) if environ is None else environ
    return [{"id": c.id, "label": c.label, "available": is_available(c, home, environ),
             "connected": is_connected(c, home, environ), "file": c.config_file(home, environ),
             "restart": c.restart} for c in CLIENTS]


def connect(client_id: str, entry: Optional[Dict[str, Any]] = None, root: Optional[str] = None,
            allow_python: bool = False, home: Optional[str] = None, environ: Optional[Dict[str, str]] = None,
            run: Run = subprocess.run, record: bool = True) -> Dict[str, Any]:
    """Add (or replace) the ``openfillet`` entry in a client. Returns what was done."""
    client = BY_ID.get(client_id)
    if client is None:
        raise SetupError("Unknown AI app %r; choose one of: %s" % (client_id, ", ".join(BY_ID)))
    home = home or os.path.expanduser("~")
    environ = dict(os.environ) if environ is None else environ
    if entry is None:
        if root:
            os.makedirs(root, exist_ok=True)
        entry = server_entry(root, allow_python, environ)
    path = client.config_file(home, environ)
    how = "file"
    if client.style == "claude-code" and _claude_cli(environ):
        cli = _claude_cli(environ) or "claude"
        run([cli, "mcp", "remove", "--scope", "user", SERVER_NAME], stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)  # an older entry; none is fine
        command = [cli, "mcp", "add", "--scope", "user"]
        for k, v in (entry.get("env") or {}).items():
            command += ["-e", "%s=%s" % (k, v)]
        command += [SERVER_NAME, "--", entry["command"]] + list(entry["args"])
        result = run(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        if result.returncode != 0:
            out = result.stdout.decode("utf-8", "replace") if isinstance(result.stdout, bytes) else (result.stdout or "")
            raise SetupError("claude mcp add failed: %s" % out.strip()[-500:])
        how = "claude mcp add"
    elif client.style == "codex":
        text, _ = _toml_without(_read_text(path))
        _write(path, (text + "\n" if text else "") + _toml_block(entry))
    else:
        data = _read_json(path)
        servers = data.get(client.key)
        if not isinstance(servers, dict):
            servers = {}
        item = dict(entry)
        if client.typed:
            item = dict({"type": "stdio"}, **item)
        servers[SERVER_NAME] = item
        data[client.key] = servers
        _write(path, json.dumps(data, indent=2) + "\n")
    done = {"client": client.id, "label": client.label, "name": SERVER_NAME, "file": path, "how": how,
            "command": entry["command"], "args": entry["args"], "restart": client.restart}
    if record:
        add_to_record("mcp", {"client": client.id, "label": client.label, "name": SERVER_NAME, "file": path},
                      same=lambda i: isinstance(i, dict) and i.get("client") == client.id)
    return done


def disconnect(client_id: str, home: Optional[str] = None, environ: Optional[Dict[str, str]] = None,
               run: Run = subprocess.run, path: Optional[str] = None, record: bool = True) -> bool:
    """Take the ``openfillet`` entry out of a client. True if there was one."""
    client = BY_ID.get(client_id)
    if client is None:
        raise SetupError("Unknown AI app %r" % client_id)
    home = home or os.path.expanduser("~")
    environ = dict(os.environ) if environ is None else environ
    path = path or client.config_file(home, environ)
    found = False
    if client.style == "claude-code" and _claude_cli(environ):
        result = run([_claude_cli(environ) or "claude", "mcp", "remove", "--scope", "user", SERVER_NAME],
                     stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        found = result.returncode == 0
    elif client.style == "codex":
        if os.path.isfile(path):
            text, found = _toml_without(_read_text(path))
            if found:
                _write(path, text)
    elif os.path.isfile(path):
        data = _read_json(path)
        servers = data.get(client.key)
        if isinstance(servers, dict) and SERVER_NAME in servers:
            del servers[SERVER_NAME]
            _write(path, json.dumps(data, indent=2) + "\n")
            found = True
    if record:
        drop_from_record("mcp", lambda i: isinstance(i, dict) and i.get("client") == client.id)
    return found


def disconnect_entry(entry: Dict[str, Any]) -> None:
    """For ``openfillet uninstall``: an entry of the install record."""
    disconnect(entry["client"], path=entry.get("file") or None, record=False)


# ----------------------------------------------------------------------
# the command
# ----------------------------------------------------------------------

def add_arguments(ap: Any) -> None:
    ap.add_argument("--add", metavar="APP", action="append", default=[],
                    help="add OpenFillet to this AI app (repeatable; 'all' for every one found): %s" % ", ".join(BY_ID))
    ap.add_argument("--remove", metavar="APP", action="append", default=[], help="take OpenFillet out of this AI app")
    ap.add_argument("--root", metavar="DIR",
                    help="keep the file tools (imports, exports, drawings) in this folder (default: %s)" % default_root())
    ap.add_argument("--no-root", action="store_true", help="do not confine the file tools to a folder")
    ap.add_argument("--allow-python", action="store_true",
                    help="offer run_python (it runs any code in FreeCAD; the AI app's approval is the only check)")
    ap.add_argument("--print", action="store_true", dest="print_entry",
                    help="print the entry to paste into an AI app that is not listed")
    ap.add_argument("--json", action="store_true", help="print the result as JSON")


def main(args: Any) -> int:
    root = None if args.no_root else os.path.abspath(os.path.expanduser(args.root)) if args.root else default_root()
    out: Dict[str, Any] = {}
    if args.print_entry:
        entry = server_entry(root, args.allow_python)
        out["entry"] = {"mcpServers": {SERVER_NAME: entry}}
        if not args.json:
            print(json.dumps(out["entry"], indent=2))
    adds = list(args.add)
    if "all" in adds:
        adds = [c["id"] for c in status() if c["available"]]
    errors = []
    out["added"], out["removed"] = [], []
    for cid in adds:
        try:
            done = connect(cid, root=root, allow_python=args.allow_python)
            out["added"].append(done)
            if not args.json:
                print("Added OpenFillet to %s (%s). %s" % (done["label"], done["file"] if done["how"] == "file"
                                                          else done["how"], done["restart"]))
        except (SetupError, OSError) as exc:
            errors.append(str(exc))
    for cid in args.remove:
        try:
            found = disconnect(cid)
            out["removed"].append({"client": cid, "found": found})
            if not args.json:
                print(("Took OpenFillet out of %s." if found else "%s had no OpenFillet entry.") % BY_ID[cid].label)
        except (SetupError, OSError) as exc:
            errors.append(str(exc))
    if not adds and not args.remove and not args.print_entry:
        out["clients"] = status()
        if not args.json:
            print("AI apps that can use OpenFillet's tools (MCP):")
            for c in out["clients"]:
                state = "added" if c["connected"] else ("found" if c["available"] else "not found")
                print("  %-16s %-18s %s" % (c["id"], c["label"], state))
            print("\nAdd it with: openfillet mcp-setup --add claude-desktop   (or --add all)")
    if errors:
        out["errors"] = errors
        if not args.json:
            for e in errors:
                print(e, file=sys.stderr)
    if args.json:
        print(json.dumps(out, indent=2))
    return 1 if errors else 0
