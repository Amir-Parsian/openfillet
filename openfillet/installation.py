"""What OpenFillet put on this computer, and taking it away again (``openfillet uninstall``).

OpenFillet can be installed in several ways, and each leaves different things behind:

* a double-click installer: the Windows setup program, the macOS app (``OpenFillet.app``), the Linux
  AppImage. Each holds its own Python and the package as plain files, with ``openfillet-bundle.json``
  next to the package folder saying which of the three it is;
* ``install.sh`` / ``install.ps1``, with pipx, uv, a private virtual environment or plain files, plus
  launchers, a PATH entry and a Start menu or application menu entry;
* ``pipx``, ``uv tool`` or ``pip``, run by the user; or a source checkout.

What the installers and OpenFillet itself add around the program is written to the *install record*,
``<per-user data folder>/openfillet/install.json`` (``~/.local/share`` or ``%LOCALAPPDATA%``), so
uninstalling needs no guessing: the installer scripts record their method, folders, launchers and
shortcuts (``openfillet record-install``), ``openfillet install-freecad`` the FreeCAD it installed, and
``openfillet mcp-setup`` the MCP clients it added OpenFillet to. How the program itself is removed is
worked out from where the running package lives (:func:`detect`), the record filling in the rest.

:func:`plan` lists the steps; :func:`perform` carries them out. Projects, settings and API keys are kept
unless asked for, and so is a FreeCAD that OpenFillet installed (the user may use it otherwise).

Nothing here imports FreeCAD.
"""

from __future__ import annotations

import glob
import json
import os
import shutil
import subprocess
import sys
import tempfile
from dataclasses import asdict, dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple

from . import PACKAGE_DIR, __version__

RECORD_ENV = "OPENFILLET_INSTALL_RECORD"
RECORD_NAME = "install.json"
BUNDLE_FILE = "openfillet-bundle.json"  # next to the package folder in a double-click install
MARKER = "added by the OpenFillet installer"  # on the lines and files the installers write
PACKAGE_ROOT = os.path.dirname(PACKAGE_DIR)  # the folder that holds the ``openfillet`` package
WINDOWS_APPS_KEY = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\OpenFillet"
DESKTOP_ENTRY = "openfillet.desktop"

# How the program was installed (Installation.method), with the words the user reads
METHODS = {
    "windows-setup": "the OpenFillet setup program for Windows",
    "macos-app": "the OpenFillet app for macOS",
    "appimage": "the OpenFillet AppImage for Linux",
    "pipx": "pipx",
    "uv": "uv tool",
    "venv": "the OpenFillet installer (a private environment)",
    "files": "the OpenFillet installer (plain files)",
    "pip": "pip",
    "source": "a source folder",
    "unknown": "an unknown way",
}
BUNDLES = ("windows-setup", "macos-app", "appimage")


# ----------------------------------------------------------------------
# the install record
# ----------------------------------------------------------------------

def _user_data_base(environ: Optional[Dict[str, str]] = None) -> str:
    environ = os.environ if environ is None else environ  # type: ignore[assignment]
    home = os.path.expanduser("~")
    if os.name == "nt":
        return environ.get("LOCALAPPDATA") or environ.get("APPDATA") or home
    return environ.get("XDG_DATA_HOME") or os.path.join(home, ".local", "share")


def openfillet_data_home(environ: Optional[Dict[str, str]] = None) -> str:
    """``~/.local/share/openfillet`` (``%LOCALAPPDATA%\\openfillet`` on Windows): the installer's
    folder, the downloaded FreeCAD, the projects and this record live under it."""
    return os.path.join(_user_data_base(environ), "openfillet")


def record_path(environ: Optional[Dict[str, str]] = None) -> str:
    environ = os.environ if environ is None else environ  # type: ignore[assignment]
    env = environ.get(RECORD_ENV)
    if env:
        return os.path.abspath(os.path.expanduser(env))
    return os.path.join(openfillet_data_home(environ), RECORD_NAME)


def read_record(path: Optional[str] = None) -> Dict[str, Any]:
    try:
        with open(path or record_path(), "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def write_record(data: Dict[str, Any], path: Optional[str] = None) -> str:
    path = path or record_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    data = dict(data)
    data["record"] = 1
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2, sort_keys=True)
        fh.write("\n")
    os.replace(tmp, path)
    return path


def _norm(path: str) -> str:
    return os.path.normcase(os.path.abspath(os.path.expanduser(path)))


def add_to_record(key: str, item: Any, path: Optional[str] = None, same: Optional[Callable[[Any], bool]] = None) -> None:
    """Add ``item`` to the list ``key`` of the record, replacing an entry ``same`` matches (by default an
    equal one). Never raises: a record that cannot be written costs only a manual step later."""
    try:
        data = read_record(path)
        items = [i for i in data.get(key) or [] if not (same(i) if same else i == item)]
        items.append(item)
        data[key] = items
        write_record(data, path)
    except OSError:
        pass


def drop_from_record(key: str, match: Callable[[Any], bool], path: Optional[str] = None) -> None:
    try:
        data = read_record(path)
        if key in data:
            data[key] = [i for i in data.get(key) or [] if not match(i)]
            write_record(data, path)
    except OSError:
        pass


def note_freecad(where: str, how: str, path: Optional[str] = None) -> None:
    """``openfillet install-freecad`` (or an installer) installed FreeCAD: remember it, so uninstalling
    can offer to remove it too. ``how``: download (our own download), installer (FreeCAD's Windows
    installer), brew or winget."""
    if not where and how not in ("brew", "winget"):
        return
    add_to_record("freecad", {"path": where or "", "how": how},
                  path, same=lambda i: isinstance(i, dict) and i.get("how") == how and
                  _norm(i.get("path") or ".") == _norm(where or "."))


# ----------------------------------------------------------------------
# how this copy was installed
# ----------------------------------------------------------------------

@dataclass
class Installation:
    method: str  # a key of METHODS
    where: str = ""  # the program: a folder, an app bundle or a file
    package_root: str = ""  # the folder holding the ``openfillet`` package
    uninstaller: str = ""  # windows-setup: the setup program's uninstaller
    record: Dict[str, Any] = field(default_factory=dict)

    @property
    def description(self) -> str:
        return METHODS.get(self.method, self.method)

    @property
    def is_bundle(self) -> bool:
        return self.method in BUNDLES

    def to_json(self) -> Dict[str, Any]:
        return {"method": self.method, "description": self.description, "where": self.where,
                "version": __version__, "bundle": self.is_bundle}


def read_bundle(package_root: str = PACKAGE_ROOT) -> Dict[str, Any]:
    try:
        with open(os.path.join(package_root, BUNDLE_FILE), "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _inside(path: str, folder: str) -> bool:
    if not path or not folder:
        return False
    path, folder = _norm(path), _norm(folder)
    return path == folder or path.startswith(folder.rstrip(os.sep) + os.sep)


def _app_bundle(path: str) -> str:
    """The ``*.app`` folder ``path`` is in, or ''."""
    parts = os.path.abspath(path).split(os.sep)
    for i in range(len(parts) - 1, 0, -1):
        if parts[i].lower().endswith(".app"):
            return os.sep.join(parts[:i + 1])
    return ""


def detect(record: Optional[Dict[str, Any]] = None, package_root: str = PACKAGE_ROOT,
           environ: Optional[Dict[str, str]] = None) -> Installation:
    """How the running copy of OpenFillet was installed."""
    environ = dict(os.environ) if environ is None else environ
    record = read_record() if record is None else record
    bundle = read_bundle(package_root)
    kind = bundle.get("kind")
    if kind == "windows":
        root = os.path.dirname(package_root)
        return Installation("windows-setup", root, package_root, os.path.join(root, "unins000.exe"), record)
    if kind == "macos":
        return Installation("macos-app", _app_bundle(package_root), package_root, record=record)
    if kind == "appimage":
        return Installation("appimage", environ.get("APPIMAGE", ""), package_root, record=record)
    method = record.get("method")
    home = record.get("app_home") or ""
    if method in ("venv", "files") and home and _inside(package_root, home):
        return Installation(method, home, package_root, record=record)
    low = package_root.replace("\\", "/").lower()
    if "/pipx/venvs/openfillet/" in low + "/" or method == "pipx" and "/pipx/" in low:
        return Installation("pipx", package_root, package_root, record=record)
    if "/uv/tools/openfillet/" in low + "/":
        return Installation("uv", package_root, package_root, record=record)
    if os.path.isdir(os.path.join(package_root, ".git")) or os.path.isfile(os.path.join(package_root, "pyproject.toml")):
        return Installation("source", package_root, package_root, record=record)
    if os.path.basename(package_root).lower() in ("site-packages", "dist-packages"):
        return Installation("pip", package_root, package_root, record=record)
    return Installation("unknown", package_root, package_root, record=record)


# ----------------------------------------------------------------------
# the user's own files
# ----------------------------------------------------------------------

def _cache_dir(environ: Dict[str, str]) -> str:
    base = environ.get("OPENFILLET_CACHE")
    if base:
        return os.path.abspath(os.path.expanduser(base))
    home = os.path.expanduser("~")
    if os.name == "nt":
        return os.path.join(environ.get("LOCALAPPDATA") or environ.get("APPDATA") or home, "openfillet", "cache")
    xdg = environ.get("XDG_CACHE_HOME") or ""
    return os.path.join(xdg if os.path.isabs(xdg) else os.path.join(home, ".cache"), "openfillet")


@dataclass
class UserFiles:
    config_file: str
    config_dir: str  # removed whole only when it is the default one
    projects: str
    cache: str
    custom: List[str]  # places a variable or option moved: named, not deleted

    @property
    def project_count(self) -> int:
        try:
            return sum(1 for n in os.listdir(self.projects)
                       if not n.startswith(".") and os.path.isdir(os.path.join(self.projects, n)))
        except OSError:
            return 0

    def exist(self) -> bool:
        return any(os.path.exists(p) for p in (self.config_file, self.projects, self.cache))


def user_files(environ: Optional[Dict[str, str]] = None, config: Optional[str] = None,
               data: Optional[str] = None) -> UserFiles:
    from .config import config_path, data_dir

    environ = dict(os.environ) if environ is None else environ
    default_config, default_data = config_path(standalone=True), data_dir(standalone=True)
    config_file = os.path.abspath(os.path.expanduser(config)) if config else default_config
    projects = os.path.abspath(os.path.expanduser(data)) if data else default_data
    custom = []
    if environ.get("OPENFILLET_CONFIG") or _norm(config_file) != _norm(default_config):
        custom.append(config_file)
    if environ.get("OPENFILLET_DATA") or _norm(projects) != _norm(default_data):
        custom.append(projects)
    return UserFiles(config_file, os.path.dirname(config_file), projects, _cache_dir(environ), custom)


def _delete_keys(config_file: str) -> List[str]:
    """Delete the API keys the settings file's profiles keep in the system's secure storage."""
    from . import keystore

    try:
        with open(config_file, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return []
    profiles = data.get("profiles") if isinstance(data, dict) else None
    store = keystore.backend()
    if store is None or not isinstance(profiles, list):
        return []
    gone = []
    for p in profiles:
        pid = p.get("id") if isinstance(p, dict) else None
        if not isinstance(pid, str) or not pid:
            continue
        account = keystore.account(pid, config_file)
        for s in (store, store.former()):
            try:
                if s.get(account) is not None:
                    s.delete(account)
                    gone.append(pid)
            except Exception:  # a store that refuses: the key stays, named in the result
                pass
    return gone


# ----------------------------------------------------------------------
# the plan
# ----------------------------------------------------------------------

@dataclass
class Step:
    group: str  # program, menu, path, mcp, freecad, data
    text: str  # what the user reads
    action: str  # delete, run, rc-line, user-path, registry, mcp, keys
    target: Any = None
    later: bool = False  # Windows: done after this process has ended (its files are in use)

    def to_json(self) -> Dict[str, Any]:
        d = asdict(self)
        d["target"] = self.target if isinstance(self.target, (str, list, dict, type(None))) else str(self.target)
        return d


@dataclass
class Plan:
    installation: Installation
    steps: List[Step]
    kept: List[str]  # what stays, in words
    files: UserFiles

    def to_json(self) -> Dict[str, Any]:
        return {"installation": self.installation.to_json(), "steps": [s.to_json() for s in self.steps],
                "kept": self.kept, "projects": self.files.projects, "project_count": self.files.project_count,
                "settings": self.files.config_file,
                "freecad": [f for f in self.installation.record.get("freecad") or [] if isinstance(f, dict)]}


def _ours(path: str, app_home: str) -> bool:
    """A launcher or shortcut that the installer made: a link into its folder, or a file with its marker."""
    if os.path.islink(path):
        return _inside(os.path.realpath(path), app_home) or _inside(os.readlink(path), app_home)
    if not os.path.isfile(path):
        return False
    if path.lower().endswith(".lnk"):  # a shortcut holds no marker; the record names it
        return True
    try:
        with open(path, "rb") as fh:
            return MARKER.encode() in fh.read(4096)
    except OSError:
        return False


RC_FILES = (".profile", ".bashrc", ".zshrc", ".bash_profile", ".zprofile")


def _path_lines(home: str) -> List[Tuple[str, str, str]]:
    """(file, line, folder) of each PATH line install.sh added to a shell startup file."""
    found = []
    for name in RC_FILES:
        rc = os.path.join(home, name)
        try:
            with open(rc, "r", encoding="utf-8", errors="replace") as fh:
                lines = fh.read().splitlines()
        except OSError:
            continue
        for line in lines:
            if line.rstrip().endswith(MARKER) and line.lstrip().startswith("export PATH="):
                value = line.split("=", 1)[1].split("#", 1)[0].strip().strip('"')
                folder = value.split(":", 1)[0].replace("$HOME", home)
                found.append((rc, line, folder))
    return found


LAUNCHER_NAMES = {"openfillet", "openfillet-app", "openfillet.exe", "openfillet-app.exe", "openfillet.cmd",
                  "openfillet-app.cmd"}


def _folder_holds_others(folder: str, leaving: List[str]) -> bool:
    """Whether ``folder`` holds programs besides OpenFillet's launchers, which are about to go."""
    gone = {_norm(p) for p in leaving}
    try:
        names = os.listdir(folder)
    except OSError:
        return False
    return any(n.lower() not in LAUNCHER_NAMES and _norm(os.path.join(folder, n)) not in gone for n in names)


def _freecad_steps(record: Dict[str, Any], remove: bool, environ: Dict[str, str]) -> Tuple[List[Step], List[str]]:
    from .desktop.freecad import downloads_dir

    steps: List[Step] = []
    kept: List[str] = []
    entries = [f for f in record.get("freecad") or [] if isinstance(f, dict)]
    own = downloads_dir(environ=environ)
    if os.path.isdir(own) and not any(_inside(f.get("path") or "", own) for f in entries):
        entries.append({"path": own, "how": "download"})
    for f in entries:
        how, where = f.get("how"), f.get("path") or ""
        if how == "brew":
            words, step = "FreeCAD installed with Homebrew", Step("freecad", "Uninstall FreeCAD with Homebrew",
                                                                  "run", ["brew", "uninstall", "--cask", "freecad"])
        elif how == "winget":
            words, step = "FreeCAD installed with winget", Step("freecad", "Uninstall FreeCAD with winget", "run",
                                                                ["winget", "uninstall", "--id", "FreeCAD.FreeCAD",
                                                                 "--exact", "--silent"])
        elif how == "installer":
            uninstaller = _freecad_uninstaller(where)
            if not uninstaller:
                if remove:
                    kept.append("FreeCAD in %s: remove it in Settings > Apps" % where)
                continue
            words, step = "FreeCAD in %s" % where, Step("freecad", "Uninstall FreeCAD (%s)" % where, "run",
                                                        [uninstaller, "/S"])
        else:
            if not os.path.exists(where):
                continue
            words, step = "FreeCAD in %s" % where, Step("freecad", "Delete FreeCAD: %s" % where, "delete", where)
        if remove:
            steps.append(step)
        else:
            kept.append("%s (OpenFillet installed it; --remove-freecad removes it too)" % words)
    return steps, kept


def _freecad_uninstaller(where: str) -> str:
    """FreeCAD's own uninstaller in the folder FreeCAD's Windows installer used."""
    if not where or not os.path.isdir(where):
        return ""
    folders = [where] + sorted(glob.glob(os.path.join(where, "FreeCAD*")), reverse=True)
    for folder in folders:
        for name in ("Uninstall.exe", "uninstall.exe", "Uninstall-FreeCAD.exe"):
            if os.path.isfile(os.path.join(folder, name)):
                return os.path.join(folder, name)
    return ""


def _program_steps(inst: Installation, environ: Dict[str, str], executable: str) -> Tuple[List[Step], List[str], List[str]]:
    """Steps that remove the program, what is kept, and the files that go (for the PATH checks)."""
    later = os.name == "nt"  # Windows does not delete files a running program uses
    steps: List[Step] = []
    kept: List[str] = []
    leaving: List[str] = []
    record = inst.record
    m = inst.method
    if m == "windows-setup":
        steps.append(Step("program", "Run the OpenFillet uninstaller (%s)" % inst.where, "run",
                          [inst.uninstaller, "/SILENT", "/FROMAPP"], later=True))
    elif m == "macos-app":
        if inst.where:
            steps.append(Step("program", "Delete the app: %s" % inst.where, "delete", inst.where))
    elif m == "appimage":
        if inst.where:
            steps.append(Step("program", "Delete the AppImage: %s" % inst.where, "delete", inst.where))
        else:
            kept.append("the AppImage file: delete it yourself")
    elif m in ("pipx", "uv"):
        tool = "pipx" if m == "pipx" else "uv"
        exe = shutil.which(tool, path=environ.get("PATH"))
        if exe:
            command = [exe, "uninstall", "openfillet"] if m == "pipx" else [exe, "tool", "uninstall", "openfillet"]
            steps.append(Step("program", "Uninstall OpenFillet with %s" % tool, "run", command, later=later))
        else:
            kept.append("the program: %s was not found; run '%s' yourself" % (
                tool, "pipx uninstall openfillet" if m == "pipx" else "uv tool uninstall openfillet"))
    elif m in ("venv", "files"):
        steps.append(Step("program", "Delete the program folder: %s" % inst.where, "delete", inst.where, later=later))
    elif m == "pip":
        python = _console_python(executable)
        steps.append(Step("program", "Uninstall OpenFillet with pip (%s)" % python, "run",
                          [python, "-m", "pip", "uninstall", "--yes", "openfillet"], later=later))
    elif m == "source":
        kept.append("the source folder %s: delete it yourself if you no longer need it" % inst.where)
    else:
        kept.append("the program in %s: it was installed in a way OpenFillet does not know" % inst.where)
    home = record.get("app_home") or inst.where
    for path in record.get("launchers") or []:
        if isinstance(path, str) and (os.path.exists(path) or os.path.islink(path)):
            if _ours(path, home):
                steps.append(Step("program", "Delete the launcher %s" % path, "delete", path, later=later))
                leaving.append(path)
            else:
                kept.append("%s: it was changed after OpenFillet was installed" % path)
    return steps, kept, leaving


def _console_python(executable: str) -> str:
    """python.exe instead of pythonw.exe (which has no console)."""
    folder, name = os.path.split(executable)
    if name.lower() == "pythonw.exe" and os.path.isfile(os.path.join(folder, "python.exe")):
        return os.path.join(folder, "python.exe")
    return executable


def plan(remove_data: bool = False, remove_freecad: bool = False, keep_program: bool = False,
         record: Optional[Dict[str, Any]] = None, installation: Optional[Installation] = None,
         environ: Optional[Dict[str, str]] = None, executable: Optional[str] = None,
         files: Optional[UserFiles] = None, home: Optional[str] = None) -> Plan:
    """What uninstalling removes and what it keeps. ``keep_program``: the program goes another way
    (the Windows setup program's uninstaller, which runs this for the rest)."""
    environ = dict(os.environ) if environ is None else environ
    record = read_record() if record is None else record
    inst = installation or detect(record, environ=environ)
    home = home or os.path.expanduser("~")
    files = files or user_files(environ)
    steps: List[Step] = []
    kept: List[str] = []
    leaving: List[str] = []

    # MCP clients first: while the program is still there to ask them (claude mcp remove)
    for entry in record.get("mcp") or []:
        if isinstance(entry, dict) and entry.get("client"):
            steps.append(Step("mcp", "Remove OpenFillet from %s" % entry.get("label", entry["client"]), "mcp", entry))

    if not keep_program:
        s, k, leaving = _program_steps(inst, environ, executable or sys.executable)
        steps += s
        kept += k

    # menu entries, shortcuts and the Windows "Apps" entry
    for path in record.get("shortcuts") or []:
        if isinstance(path, str) and os.path.exists(path):
            steps.append(Step("menu", "Delete the shortcut %s" % path, "delete", path))
    for key in record.get("registry") or []:
        if isinstance(key, str) and key:
            steps.append(Step("menu", "Remove OpenFillet from Settings > Apps", "registry", key))
    if not keep_program:
        # PATH: only when the folder holds nothing else: other programs there may need it
        for rc, line, folder in _path_lines(home):
            if _folder_holds_others(folder, leaving):
                kept.append("the line in %s that puts %s on your PATH: other programs there may need it" % (rc, folder))
            else:
                steps.append(Step("path", "Remove the PATH line from %s" % rc, "rc-line", {"file": rc, "line": line}))
        user_path = record.get("user_path")
        if isinstance(user_path, str) and user_path and os.name == "nt":
            if _folder_holds_others(user_path, leaving):
                kept.append("%s on your PATH: other programs there may need it" % user_path)
            else:
                steps.append(Step("path", "Remove %s from your PATH" % user_path, "user-path", user_path))

    s, k = _freecad_steps(record, remove_freecad, environ)
    steps += s
    kept += k

    if remove_data:
        if os.path.isfile(files.config_file):
            steps.append(Step("data", "Delete the API keys saved in the system's secure storage", "keys",
                              files.config_file))
        custom = {_norm(p) for p in files.custom}
        if _norm(files.config_file) in custom:
            if os.path.exists(files.config_file):
                steps.append(Step("data", "Delete the settings file %s" % files.config_file, "delete", files.config_file))
        elif os.path.exists(files.config_dir):
            steps.append(Step("data", "Delete the settings: %s" % files.config_dir, "delete", files.config_dir))
        if _norm(files.projects) in custom:
            kept.append("the projects in %s: you chose that folder, so it is left to you" % files.projects)
        elif os.path.exists(files.projects):
            n = files.project_count
            steps.append(Step("data", "Delete the projects (%d) in %s" % (n, files.projects), "delete", files.projects))
        if os.path.exists(files.cache):
            steps.append(Step("data", "Delete the cache: %s" % files.cache, "delete", files.cache))
    elif files.exist():
        n = files.project_count
        kept.append("your projects (%d) in %s and settings in %s, with your API keys: a later install finds them "
                    "again" % (n, files.projects, files.config_dir))
    return Plan(inst, steps, kept, files)


# ----------------------------------------------------------------------
# carrying it out
# ----------------------------------------------------------------------

Run = Callable[..., Any]


@dataclass
class Result:
    step: Step
    ok: bool
    detail: str = ""

    def to_json(self) -> Dict[str, Any]:
        return {"text": self.step.text, "group": self.step.group, "ok": self.ok, "detail": self.detail,
                "later": self.step.later}


def _delete(path: str) -> None:
    if os.path.islink(path) or os.path.isfile(path):
        os.remove(path)
    elif os.path.isdir(path):
        def again(func: Any, p: str, exc: Any) -> None:  # read-only files (Windows)
            os.chmod(p, 0o700)
            func(p)

        shutil.rmtree(path, onerror=again)


def _remove_line(rc: str, line: str) -> None:
    with open(rc, "r", encoding="utf-8", errors="replace") as fh:
        text = fh.read()
    lines = text.splitlines()
    out: List[str] = []
    for current in lines:
        if current == line:
            if out and not out[-1].strip():  # the blank line install.sh put before it
                out.pop()
            continue
        out.append(current)
    with open(rc, "w", encoding="utf-8") as fh:
        fh.write("\n".join(out) + ("\n" if out else ""))


def _windows_user_path(remove: str) -> None:  # pragma: no cover - Windows only
    import winreg

    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment", 0, winreg.KEY_READ | winreg.KEY_WRITE) as key:
        try:
            value, kind = winreg.QueryValueEx(key, "Path")
        except OSError:
            return
        parts = [p for p in value.split(";") if p and _norm(p) != _norm(remove)]
        winreg.SetValueEx(key, "Path", 0, kind, ";".join(parts))
    _broadcast_environment()


def _broadcast_environment() -> None:  # pragma: no cover - Windows only
    """Tell open programs (Explorer, new terminals) that the user's environment changed."""
    try:
        import ctypes

        result = ctypes.c_ulong()
        ctypes.windll.user32.SendMessageTimeoutW(0xFFFF, 0x001A, 0, "Environment", 0x0002, 5000, ctypes.byref(result))
    except Exception:
        pass


def _delete_registry_key(key: str) -> None:  # pragma: no cover - Windows only
    import winreg

    try:
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, key)
    except FileNotFoundError:
        pass


def _later_script(steps: List[Step], pid: int) -> Tuple[str, Dict[str, str]]:
    """A Windows command script that waits for process ``pid`` to end and then takes the steps, and the
    variables it reads. The paths are in variables because cmd.exe reads a script in another encoding than
    Python writes, and would take the ``%`` of a folder's name for a variable."""
    lines = ["@echo off", "set n=0", ":wait",
             'tasklist /FI "PID eq %d" 2>nul | "%%SystemRoot%%\\System32\\find.exe" "%d" >nul' % (pid, pid),
             "if errorlevel 1 goto remove", "set /a n+=1", "ping -n 2 127.0.0.1 >nul", "if %n% lss 120 goto wait",
             ":remove", "ping -n 3 127.0.0.1 >nul"]
    values: Dict[str, str] = {}
    for step in steps:
        name = "OPENFILLET_LATER_%d" % len(values)
        ref = "%" + name + "%"
        if step.action == "delete":
            values[name] = str(step.target)
            # again for half a minute: a virus scanner may still have a file open
            lines += ["for /L %%i in (1,1,30) do " + 'if exist "%s" (' % ref,
                      '  if exist "%s\\*" (rmdir /s /q "%s") else (del /f /q "%s")' % (ref, ref, ref),
                      '  if exist "%s" ping -n 2 127.0.0.1 >nul' % ref, ")"]
        elif step.action == "run":
            values[name] = " ".join('"%s"' % a for a in step.target)
            lines.append(ref)
    lines.append('del /f /q "%~f0"')
    return "".join(line + "\r\n" for line in lines), values


def _run_later(steps: List[Step], pid: int) -> None:  # pragma: no cover - Windows only
    """Windows keeps the files of a running program: a small script waits for this process to end,
    then removes them."""
    text, values = _later_script(steps, pid)
    fd, script = tempfile.mkstemp(prefix="openfillet-uninstall-", suffix=".cmd")
    with os.fdopen(fd, "wb") as fh:  # as bytes: text mode would make each line end in \r\r\n
        fh.write(text.encode("ascii"))
    # a console of its own that is not shown. With DETACHED_PROCESS there is none, and "tasklist | find" in the
    # script waits for ever: tasklist opens a console for itself and writes there, not into the pipe
    flags = 0x08000000 | 0x00000200  # CREATE_NO_WINDOW, CREATE_NEW_PROCESS_GROUP
    # in the folder of temporary files: a folder that is some process's current one can't be deleted
    subprocess.Popen(["cmd.exe", "/c", script], creationflags=flags, close_fds=True, env=dict(os.environ, **values),
                     cwd=tempfile.gettempdir(), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL)


def perform(p: Plan, run: Run = subprocess.run, progress: Callable[[str], None] = lambda s: None,
            mcp_remove: Optional[Callable[[Dict[str, Any]], None]] = None, later_runner: Optional[Callable[..., None]] = None,
            record_file: Optional[str] = None) -> List[Result]:
    """Carry out the plan, step by step; a step that fails is reported and the others still run."""
    results: List[Result] = []
    later: List[Step] = []
    for step in p.steps:
        if step.later:
            later.append(step)
            results.append(Result(step, True, "after OpenFillet has closed"))
            continue
        progress(step.text)
        try:
            detail = _do(step, run, mcp_remove)
            results.append(Result(step, True, detail))
        except Exception as exc:
            results.append(Result(step, False, "%s" % exc))
    # the record goes last, once nothing it names is left to remove
    failed = any(not r.ok for r in results)
    record = record_file or record_path()
    if not failed:
        try:
            os.remove(record)
        except OSError:
            pass
        base = os.path.dirname(record)
        for folder in (os.path.join(base, "app"), base):  # empty leftovers
            try:
                os.rmdir(folder)
            except OSError:
                pass
    if later:
        (later_runner or _run_later)(later, os.getpid())
    return results


def _do(step: Step, run: Run, mcp_remove: Optional[Callable[[Dict[str, Any]], None]]) -> str:
    a = step.action
    if a == "delete":
        _delete(str(step.target))
        return ""
    if a == "run":
        result = run(list(step.target), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        out = result.stdout.decode("utf-8", "replace") if isinstance(result.stdout, bytes) else (result.stdout or "")
        if result.returncode != 0:
            raise RuntimeError("exit status %s: %s" % (result.returncode, out.strip()[-500:]))
        return out.strip()[-500:]
    if a == "rc-line":
        _remove_line(step.target["file"], step.target["line"])
        return ""
    if a == "user-path":
        _windows_user_path(str(step.target))
        return ""
    if a == "registry":
        _delete_registry_key(str(step.target))
        return ""
    if a == "keys":
        gone = _delete_keys(str(step.target))
        return "%d key(s)" % len(gone)
    if a == "mcp":
        if mcp_remove is None:
            from .mcp.clients import disconnect_entry

            mcp_remove = disconnect_entry
        mcp_remove(step.target)
        return ""
    raise ValueError("unknown step %s" % a)  # pragma: no cover


# ----------------------------------------------------------------------
# what the installers and the double-click apps set up: menu entries, Settings > Apps
# ----------------------------------------------------------------------

def _desktop_quote(arg: str) -> str:
    """An argument of a desktop entry's Exec key (the Desktop Entry Specification's quoting)."""
    arg = arg.replace("%", "%%")
    if not any(c in arg for c in ' \t\n"\'\\><~|&;$*?#()`'):
        return arg
    return '"%s"' % "".join("\\" + c if c in '"`$\\' else c for c in arg)


def desktop_entry_text(command: List[str], icon: str) -> str:
    return "\n".join([
        "[Desktop Entry]",
        "Type=Application",
        "Name=OpenFillet",
        "GenericName=AI CAD copilot",
        "Comment=Model, analyse and prepare parts for manufacturing with an AI copilot; FreeCAD is its engine",
        "Exec=%s" % " ".join(_desktop_quote(a) for a in command),
        "Icon=%s" % icon,
        "Terminal=false",
        "Categories=Graphics;3DGraphics;Engineering;Science;",
        "Keywords=CAD;FreeCAD;3D;AI;copilot;FEM;CFD;",
        "StartupNotify=false",
        "X-OpenFillet=%s" % MARKER,
        "",
    ])


def add_desktop_entry(command: List[str], environ: Optional[Dict[str, str]] = None) -> List[str]:
    """Linux: put OpenFillet in the application menu (a desktop entry and its icon, for this user only).
    Returns the files written."""
    environ = dict(os.environ) if environ is None else environ
    data = _user_data_base(environ)
    icon_src = os.path.join(PACKAGE_DIR, "resources", "icons", "copilot.svg")
    icon = os.path.join(data, "icons", "hicolor", "scalable", "apps", "openfillet.svg")
    entry = os.path.join(data, "applications", DESKTOP_ENTRY)
    written = []
    os.makedirs(os.path.dirname(icon), exist_ok=True)
    shutil.copyfile(icon_src, icon)
    written.append(icon)
    os.makedirs(os.path.dirname(entry), exist_ok=True)
    text = desktop_entry_text(command, icon)
    try:
        with open(entry, "r", encoding="utf-8") as fh:
            same = fh.read() == text
    except OSError:
        same = False
    if not same:
        with open(entry, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.chmod(entry, 0o755)
        tool = shutil.which("update-desktop-database")
        if tool:
            try:
                subprocess.run([tool, os.path.dirname(entry)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               timeout=20)
            except (OSError, subprocess.SubprocessError):
                pass
    written.append(entry)
    return written


def add_windows_apps_entry(uninstall_command: str, icon: str, where: str) -> str:  # pragma: no cover - Windows only
    """Windows: list OpenFillet under Settings > Apps (per user; no administrator rights), with
    Uninstall running ``uninstall_command``."""
    import winreg

    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, WINDOWS_APPS_KEY) as key:
        for name, value in (("DisplayName", "OpenFillet"), ("DisplayVersion", __version__),
                            ("Publisher", "OpenFillet"), ("DisplayIcon", icon), ("InstallLocation", where),
                            ("UninstallString", uninstall_command), ("QuietUninstallString", uninstall_command + " --yes"),
                            ("URLInfoAbout", "https://github.com/Amir-Parsian/openfillet")):
            winreg.SetValueEx(key, name, 0, winreg.REG_SZ, value)
        for name in ("NoModify", "NoRepair"):
            winreg.SetValueEx(key, name, 0, winreg.REG_DWORD, 1)
    return WINDOWS_APPS_KEY


def windows_uninstall_command(launchers: List[str], environ: Optional[Dict[str, str]] = None) -> str:
    """What Settings > Apps runs to uninstall an install.ps1 install: ``openfillet uninstall`` in a console
    window that stays open until the user has read it."""
    environ = dict(os.environ) if environ is None else environ
    import ntpath

    cli = [p for p in launchers if p and ntpath.basename(p).lower() in ("openfillet.cmd", "openfillet.exe")]
    if not cli:
        return ""
    if cli[0].lower().endswith(".cmd"):
        comspec = environ.get("ComSpec") or environ.get("COMSPEC") or r"C:\Windows\System32\cmd.exe"
        return '"%s" /c ""%s" uninstall --pause"' % (comspec, cli[0])
    return '"%s" uninstall --pause' % cli[0]


def ensure_bundle_setup(environ: Optional[Dict[str, str]] = None, package_root: str = PACKAGE_ROOT) -> None:
    """At each start of a double-click install: the Linux AppImage keeps its application menu entry
    pointing at the AppImage, wherever the file was moved. Never raises."""
    environ = dict(os.environ) if environ is None else environ
    if read_bundle(package_root).get("kind") != "appimage" or not environ.get("APPIMAGE"):
        return
    try:
        written = add_desktop_entry([environ["APPIMAGE"]], environ)
        for path in written:
            add_to_record("shortcuts", path, same=lambda i, p=path: isinstance(i, str) and _norm(i) == _norm(p))
    except OSError:
        pass


def record_install(method: str, installer: str, app_home: str = "", bin_dir: str = "",
                   launchers: Optional[List[str]] = None, shortcuts: Optional[List[str]] = None,
                   user_path: str = "", menu: bool = False, windows_apps: bool = False,
                   freecad_how: str = "", app_command: Optional[List[str]] = None,
                   uninstall_command: str = "", environ: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    """``openfillet record-install``: what install.sh / install.ps1 did, and the menu entries they ask for."""
    data = read_record()
    data.update({"method": method, "installer": installer, "version": __version__})
    if app_home:
        data["app_home"] = os.path.abspath(app_home)
    if bin_dir:
        data["bin_dir"] = os.path.abspath(bin_dir)
    if launchers is not None:
        data["launchers"] = [os.path.abspath(p) for p in launchers if p]
    shortcut_list = [s for s in data.get("shortcuts") or [] if isinstance(s, str)]
    for s in shortcuts or []:
        if s and _norm(s) not in {_norm(x) for x in shortcut_list}:
            shortcut_list.append(os.path.abspath(s))
    if user_path:
        data["user_path"] = user_path
    if menu and sys.platform.startswith("linux") and app_command:
        for path in add_desktop_entry(app_command, environ):
            if _norm(path) not in {_norm(x) for x in shortcut_list}:
                shortcut_list.append(path)
    data["shortcuts"] = shortcut_list
    if windows_apps and os.name == "nt" and uninstall_command:  # pragma: no cover - Windows only
        icon = os.path.join(PACKAGE_DIR, "resources", "icons", "openfillet.ico")
        if not os.path.isfile(icon):
            icon = app_command[0] if app_command else ""
        key = add_windows_apps_entry(uninstall_command, icon, app_home or bin_dir)
        data["registry"] = sorted(set([k for k in data.get("registry") or [] if isinstance(k, str)] + [key]))
    write_record(data)
    if freecad_how:
        note_freecad("", freecad_how)
    return read_record()


# ----------------------------------------------------------------------
# the command
# ----------------------------------------------------------------------

def add_arguments(ap: Any) -> None:
    import argparse

    ap.add_argument("-y", "--yes", action="store_true",
                    help="do not ask; keeps projects, settings and FreeCAD unless --remove-data or --remove-freecad "
                         "says otherwise")
    data = ap.add_mutually_exclusive_group()
    data.add_argument("--remove-data", action="store_true",
                      help="also delete your projects, settings, API keys and the cache")
    data.add_argument("--keep-data", action="store_true", help="keep your projects, settings and API keys (default)")
    fc = ap.add_mutually_exclusive_group()
    fc.add_argument("--remove-freecad", action="store_true", help="also remove the FreeCAD that OpenFillet installed")
    fc.add_argument("--keep-freecad", action="store_true", help="keep the FreeCAD that OpenFillet installed (default)")
    ap.add_argument("--dry-run", action="store_true", help="only list what would be removed and kept")
    ap.add_argument("--json", action="store_true", help="print the plan and the result as JSON (for scripts and agents)")
    ap.add_argument("--force", action="store_true", help="go ahead even while the OpenFillet app is running")
    ap.add_argument("--data", metavar="DIR", help="the projects folder, if not the default one")
    ap.add_argument("--keep-program", action="store_true", help=argparse.SUPPRESS)  # the Windows setup's uninstaller
    ap.add_argument("--pause", action="store_true", help=argparse.SUPPRESS)  # Settings > Apps: keep the window open


def _ask(question: str, default: bool) -> bool:
    hint = "[Y/n]" if default else "[y/N]"
    try:
        answer = input("%s %s " % (question, hint)).strip().lower()
    except (EOFError, KeyboardInterrupt):
        print()
        return False
    if not answer:
        return default
    return answer in ("y", "yes")


def _interactive() -> bool:
    try:
        return sys.stdin is not None and sys.stdin.isatty()
    except (AttributeError, ValueError):
        return False


def _running_app(projects: str) -> bool:
    try:
        from .desktop.launcher import AppFolder, _running_instance

        if not os.path.isdir(os.path.join(projects, ".app")):
            return False
        return _running_instance(AppFolder(projects)) is not None
    except Exception:
        return False


def show_plan(p: Plan, out: Callable[[str], None] = print) -> None:
    out("OpenFillet %s, installed with %s%s" % (__version__, p.installation.description,
                                                ": %s" % p.installation.where if p.installation.where else ""))
    if p.steps:
        out("\nThis removes:")
        for s in p.steps:
            out("  - %s" % s.text)
    else:
        out("\nThere is nothing for this command to remove.")
    if p.kept:
        out("\nThis keeps:")
        for k in p.kept:
            out("  - %s" % k)


def main(args: Any) -> int:
    try:
        return _main(args)
    finally:
        if getattr(args, "pause", False) and _interactive():
            try:
                input("\nPress Enter to close this window.")
            except (EOFError, KeyboardInterrupt):
                pass


def _main(args: Any) -> int:
    as_json = bool(getattr(args, "json", False))
    config = getattr(args, "config", None)
    files = user_files(config=config, data=getattr(args, "data", None))
    record = read_record()
    asking = not args.yes and not args.dry_run and not as_json and _interactive()
    if not args.yes and not args.dry_run and not asking:
        msg = "Not at a terminal: add --yes to uninstall (and --remove-data to delete your projects and settings too)."
        print(json.dumps({"error": msg}) if as_json else msg, file=sys.stdout if as_json else sys.stderr)
        return 2
    if not args.force and not args.dry_run and _running_app(files.projects):
        msg = "OpenFillet is running. Quit it first (File > Quit in the app), then run this again."
        print(json.dumps({"error": msg}) if as_json else msg, file=sys.stdout if as_json else sys.stderr)
        return 1

    remove_data = bool(args.remove_data)
    remove_freecad = bool(args.remove_freecad)
    probe = plan(remove_data, remove_freecad, args.keep_program, record=record, files=files)
    if asking:
        show_plan(probe)
        print()
        if not args.remove_data and not args.keep_data and files.exist():
            n = files.project_count
            remove_data = _ask("Also delete your %d project(s), your settings and saved API keys? They cannot be "
                               "brought back." % n, False)
        has_freecad = any(s.group == "freecad" for s in plan(False, True, True, record=record, files=files).steps)
        if has_freecad and not args.remove_freecad and not args.keep_freecad:
            remove_freecad = _ask("Also remove the FreeCAD that OpenFillet installed? (Keep it if you use FreeCAD "
                                  "yourself.)", False)
    final = plan(remove_data, remove_freecad, args.keep_program, record=record, files=files)
    if args.dry_run:
        if as_json:
            print(json.dumps(dict(final.to_json(), dry_run=True), indent=2))
        else:
            show_plan(final)
        return 0
    if asking:
        if remove_data or remove_freecad:
            print()
            show_plan(final)
        print()
        if not _ask("Uninstall OpenFillet now?", False):
            print("Nothing was changed.")
            return 1
    results = perform(final, progress=(lambda s: None) if as_json else (lambda s: print("  " + s)))
    failed = [r for r in results if not r.ok]
    if as_json:
        print(json.dumps(dict(final.to_json(), results=[r.to_json() for r in results], ok=not failed), indent=2))
        return 1 if failed else 0
    for r in failed:
        print("Could not: %s\n  %s" % (r.step.text, r.detail), file=sys.stderr)
    if any(r.step.later for r in results):
        print("The program's own files are removed as soon as this window closes.")
    if final.kept:
        print("\nKept:")
        for k in final.kept:
            print("  - %s" % k)
    print("\nOpenFillet was uninstalled." if not failed else "\nOpenFillet was uninstalled, except for the steps above.")
    return 1 if failed else 0
