"""Finding an installed OpenFOAM and running its programs.

OpenFOAM is not one program on the PATH: most installations want a shell script sourced first
(``etc/bashrc``), some bring a launcher that does it (``openfoam2412``), a few distributions put
the programs straight on the PATH (Debian, Ubuntu), and the Windows build runs inside its own MSYS
shell. :func:`find` recognises these and :func:`command` builds the command line for each, so the
rest of the code just names a program.

Only programs found by absolute path are run, never through a shell that sees text from the
conversation: the shell forms below take the program and its arguments as positional parameters.
The releases of openfoam.com (v1912 and later) are supported; :func:`check_release` says so when it
meets another one.
"""

from __future__ import annotations

import glob as _glob
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional, Sequence, Tuple

ENV_VAR = "OPENFILLET_OPENFOAM"
SOLVER = "simpleFoam"
MIN_RELEASE = 1912
MAX_OUTPUT_CHARS = 400000

INSTALL_HELP = (
    "OpenFOAM, the flow solver, was not found. It is a separate free program (FreeCAD does not include it). "
    "Install the openfoam.com release, v1912 or newer, then run the analysis again: on Debian and Ubuntu "
    "'sudo apt install openfoam' where the release has that package (Ubuntu 24.04 does, 26.04 does not); "
    "otherwise, on other Linux systems and in WSL: the packages on openfoam.com, or with conda (Linux on "
    "x86-64) 'conda create -n openfoam -c conda-forge openfoam' and %s set to that environment's folder; macOS: "
    "'brew install gerlero/openfoam/openfoam'; Windows: the installer on openfoam.com. If it is installed "
    "somewhere else, set the %s environment variable to its folder (the one with etc/bashrc)." % (ENV_VAR, ENV_VAR))

# Sourcing etc/bashrc needs bash; "$1" is the script, the rest the program and its arguments. The
# script reads its caller's arguments as settings of its own, so they are put aside while it runs.
_SOURCE = 'script="$1"; shift; run=("$@"); set --; source "$script" >/dev/null 2>&1; exec "${run[@]}"'
_SOURCE_MSYS = ('script="$1"; shift; run=("$@"); set --; source "$script" >/dev/null 2>&1; '
                'export PATH="$FOAM_LIBBIN/msmpi:$FOAM_LIBBIN:$WM_THIRD_PARTY_DIR/platforms/win64MingwDPInt32/lib:$PATH"; '
                'exec "${run[@]}"')


class FoamError(Exception):
    """OpenFOAM is missing, failed, took too long or was stopped."""


class Stopped(FoamError):
    pass


@dataclass(frozen=True)
class Install:
    how: str  # "direct": programs in a folder; "bashrc": source a script; "launcher"; "msys": Windows build
    path: str  # the folder, the script, the launcher, or the MSYS bash
    script: str = ""  # msys: etc/bashrc as the MSYS shell names it; direct: the WM_PROJECT_DIR the programs need
    shell: str = ""  # bashrc: the bash to source it with

    def describe(self) -> str:
        return {"direct": "programs in %s", "bashrc": "environment from %s", "launcher": "launcher %s",
                "msys": "Windows build, shell %s"}[self.how] % self.path


def _release_of(path: str) -> int:
    """The release number in an installation's path (openfoam2412, OpenFOAM-v2206, v2312), or 0."""
    found = re.findall(r"(?:openfoam|v)-?v?(\d{4})(?!\d)", path, re.I)
    return int(found[-1]) if found else 0


def find(environ: Optional[Dict[str, str]] = None, which: Callable[[str], Optional[str]] = shutil.which,
         glob: Callable[[str], List[str]] = _glob.glob, isfile: Callable[[str], bool] = os.path.isfile,
         isdir: Callable[[str], bool] = os.path.isdir, listdir: Callable[[str], List[str]] = os.listdir,
         windows: Optional[bool] = None, home: Optional[str] = None) -> Optional[Install]:
    """The OpenFOAM to use, or None.

    Order: the folder, script or launcher in ``OPENFILLET_OPENFOAM``; the solver on the PATH (a
    terminal with OpenFOAM's environment, or a distribution's package); a launcher on the PATH or in
    Homebrew's folder (``openfoam2412``, ``openfoam``); an installation in one of the usual places,
    the newest first."""
    environ = dict(os.environ) if environ is None else environ
    windows = (os.name == "nt") if windows is None else windows
    home = os.path.expanduser("~") if home is None else home
    bash = None if windows else (which("bash") or ("/bin/bash" if isfile("/bin/bash") else None))
    exe = SOLVER + (".exe" if windows else "")

    def prefix(folder: str) -> Optional[Install]:
        """Programs and settings side by side under one folder (bin/ and etc/), as conda-forge's package
        has them. Its programs run as they are and find the settings through WM_PROJECT_DIR; its
        etc/bashrc is of no use (it points at the folder the package was built in)."""
        if isfile(os.path.join(folder, "bin", exe)) and isfile(os.path.join(folder, "etc", "controlDict")):
            return Install("direct", os.path.join(folder, "bin"), script=folder)
        return None

    def from_folder(folder: str) -> Optional[Install]:
        if windows:
            shell = os.path.join(folder, "msys64", "usr", "bin", "bash.exe")
            if isfile(shell):
                release = os.path.basename(folder.rstrip("\\/"))
                return Install("msys", shell, "$HOME/OpenFOAM/OpenFOAM-%s/etc/bashrc" % release)
        beside = prefix(folder)
        if beside is not None:
            return beside
        script = os.path.join(folder, "etc", "bashrc")
        if isfile(script) and bash:
            return Install("bashrc", script, shell=bash)
        if isfile(os.path.join(folder, exe)):
            return Install("direct", folder)
        if isfile(os.path.join(folder, "bin", exe)):
            return Install("direct", os.path.join(folder, "bin"))
        return None

    chosen = (environ.get(ENV_VAR) or "").strip()
    if chosen:
        chosen = os.path.abspath(os.path.expanduser(chosen))
        if isdir(chosen):
            return from_folder(chosen)
        if isfile(chosen):
            if os.path.basename(chosen) == "bashrc":
                return Install("bashrc", chosen, shell=bash) if bash else None
            return Install("launcher", chosen)
        return None

    solver = which(exe)
    if solver and os.path.isabs(solver):
        folder = os.path.dirname(solver)
        beside = None if environ.get("WM_PROJECT_DIR") else prefix(os.path.dirname(folder))
        if beside is not None:
            return beside
        if not environ.get("WM_PROJECT_DIR") and bash:
            # on the PATH without OpenFOAM's environment (Debian and Ubuntu's package): the programs
            # still need it, and the script is beside them
            for up in (("..", "share", "openfoam"), ("..",), ("..", "..", "..")):
                script = os.path.normpath(os.path.join(folder, *(up + ("etc", "bashrc"))))
                if isfile(script):
                    return Install("bashrc", script, shell=bash)
        return Install("direct", folder)

    launchers: List[str] = []
    # an application started from the desktop often lacks the package manager's folder on its PATH
    extra = [] if windows else ["/opt/homebrew/bin", "/usr/local/bin"]
    for folder in dict.fromkeys((environ.get("PATH") or "").split(os.pathsep) + extra):
        if not folder or not os.path.isabs(folder) or not isdir(folder):
            continue
        try:
            entries = listdir(folder)
        except OSError:
            continue
        launchers += [os.path.join(folder, n) for n in entries if re.match(r"^openfoam(\d{4})?$", n)]
    launchers = [p for p in launchers if isfile(p)]
    if launchers and not windows:
        return Install("launcher", max(launchers, key=lambda p: (_release_of(p), p)))

    if windows:
        roots = [environ.get("ProgramFiles") or r"C:\Program Files", r"C:\Program Files"]
        patterns = [os.path.join(r, "ESI-OpenCFD", "OpenFOAM", "v*") for r in dict.fromkeys(roots)]
    else:
        patterns = ["/usr/lib/openfoam/openfoam*", "/usr/lib64/openfoam/openfoam*", "/opt/openfoam*",
                    "/opt/OpenFOAM/OpenFOAM-v*", "/usr/local/openfoam/openfoam*",
                    os.path.join(home, "OpenFOAM", "OpenFOAM-v*"), os.path.join(home, "openfoam", "OpenFOAM-v*")]
    folders = [f for pattern in patterns for f in glob(pattern)]
    for folder in sorted(folders, key=lambda f: (_release_of(f), f), reverse=True):
        install = from_folder(folder)
        if install is not None:
            return install
    return None


def msys_path(path: str) -> str:
    """A Windows path as the MSYS shell of OpenFOAM's Windows build names it: C:\\a\\b -> /c/a/b."""
    path = path.replace("\\", "/")
    m = re.match(r"^([A-Za-z]):/(.*)$", path)
    return "/%s/%s" % (m.group(1).lower(), m.group(2)) if m else path


def command(install: Install, program: str, args: Sequence[str], case: str) -> List[str]:
    """The command line that runs ``program`` on the case folder."""
    if not re.match(r"^[A-Za-z][A-Za-z0-9]*$", program):
        raise FoamError("not an OpenFOAM program name: %r" % program)
    if install.how == "direct":
        name = program + (".exe" if install.path.lower().endswith(".exe") or os.name == "nt" else "")
        return [os.path.join(install.path, name)] + list(args) + ["-case", case]
    if install.how == "launcher":
        return [install.path, program] + list(args) + ["-case", case]
    if install.how == "bashrc":
        return [install.shell, "-c", _SOURCE, "openfoam", install.path, program] + list(args) + ["-case", case]
    if install.how == "msys":
        return ([install.path, "--login", "-c", _SOURCE_MSYS, "openfoam", install.script, program] + list(args)
                + ["-case", msys_path(case)])
    raise FoamError("unknown kind of OpenFOAM installation: %s" % install.how)


def banner(output: str) -> Tuple[str, str]:
    """(version, website) from the box a program prints first: ("v2412", "openfoam.com")."""
    head = output[:3000]
    version = re.search(r"Version:\s*(v?\d[\w.\-]*)", head)
    build = re.search(r"OPENFOAM=(\d{4})", head)  # Debian's build leaves the version line empty
    site = re.search(r"(openfoam\.(?:com|org))", head, re.I)
    name = version.group(1) if version else ("v" + build.group(1) if build else "")
    return (name, site.group(1).lower() if site else "")


def check_release(output: str) -> str:
    """The release a program's output names; FoamError for one this tool cannot drive."""
    version, site = banner(output)
    number = re.match(r"^v?(\d{4})", version)
    if site == "openfoam.org" or (version and not number):
        raise FoamError("found OpenFOAM %s of the OpenFOAM Foundation (openfoam.org). Its programs and files "
                        "differ; this analysis drives the openfoam.com releases (v%d or newer). Install one "
                        "and point %s at its folder" % (version or "", MIN_RELEASE, ENV_VAR))
    if number and int(number.group(1)) < MIN_RELEASE:
        raise FoamError("OpenFOAM %s is too old; v%d or newer is needed" % (version, MIN_RELEASE))
    return version


def fatal(output: str) -> str:
    """The message of a FOAM FATAL (IO) ERROR in a program's output, or ""."""
    m = re.search(r"--> FOAM FATAL(?: IO)? ERROR[^\n]*\n(.*?)(?:\n\s*\n|\n\s*From |\nFOAM (?:exiting|aborting))",
                  output, re.S)
    if not m:
        return ""
    return " ".join(m.group(1).split())[:600]


def environment(install: Install, base: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    """The environment an installation's programs start in: ours, and for programs that are run as
    they are from a folder with their settings beside them, where those settings are."""
    env = dict(os.environ if base is None else base)
    if install.how == "direct" and install.script:
        env["WM_PROJECT_DIR"] = install.script
        env["FOAM_ETC"] = os.path.join(install.script, "etc")
    return env


def clean_env(base: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    """The environment OpenFOAM's programs run in: ours, with floating point exceptions trapped (a
    diverging solver stops with a message instead of running on with NaN) and, for the Windows
    build's shell, the working folder kept."""
    env = dict(os.environ if base is None else base)
    env.setdefault("FOAM_SIGFPE", "1")
    env["CHERE_INVOKING"] = "1"
    return env


def _stop(proc: "subprocess.Popen[bytes]") -> None:
    try:
        if sys.platform.startswith("win"):
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=10)
        else:
            os.killpg(proc.pid, signal.SIGTERM)  # the shell and the program it started
            try:
                proc.wait(5)
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)
    except (OSError, subprocess.SubprocessError):
        try:
            proc.kill()
        except OSError:
            pass


def run(argv: Sequence[str], case: str, what: str, timeout: float,
        cancelled: Optional[Callable[[], bool]] = None, log: Optional[str] = None,
        env: Optional[Dict[str, str]] = None, poll: float = 0.2) -> Tuple[str, float]:
    """Run one OpenFOAM program in the case folder; (the end of its output, seconds).

    The output goes to ``log`` (a file in the case folder; ``log.<what>`` by default). FoamError
    when the program cannot start, fails, reports a fatal error or runs longer than ``timeout``;
    :class:`Stopped` when ``cancelled()`` turns true."""
    log_path = os.path.join(case, log or "log." + what)
    kwargs: Dict[str, object] = {}
    if sys.platform.startswith("win"):
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(
            subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    else:
        kwargs["start_new_session"] = True
    started = time.monotonic()
    why = ""
    with open(log_path, "wb") as out:
        try:
            proc = subprocess.Popen(list(argv), cwd=case, stdin=subprocess.DEVNULL, stdout=out,
                                    stderr=subprocess.STDOUT, env=clean_env(env), **kwargs)  # type: ignore[arg-type]
        except OSError as exc:
            raise FoamError("could not start OpenFOAM's %s (%s): %s" % (what, argv[0], exc))
        while proc.poll() is None:
            if cancelled is not None and cancelled():
                why = "stopped"
            elif time.monotonic() - started > timeout:
                why = "timeout"
            if why:
                _stop(proc)
                break
            time.sleep(poll)
        proc.wait()
    took = time.monotonic() - started
    with open(log_path, "rb") as fh:
        fh.seek(0, os.SEEK_END)
        fh.seek(max(0, fh.tell() - MAX_OUTPUT_CHARS))
        text = fh.read().decode("utf-8", "replace")
    if why == "stopped":
        raise Stopped("the flow analysis was stopped")
    if why == "timeout":
        raise FoamError("OpenFOAM's %s took longer than %d seconds and was stopped" % (what, int(timeout)))
    message = fatal(text)
    if message or proc.returncode != 0:
        tail = " ".join(text.strip().splitlines()[-4:])[-500:]
        raise FoamError("OpenFOAM's %s failed: %s" % (what, message or "exit code %d: %s" % (proc.returncode, tail)))
    return text, took


def head(case: str, what: str, chars: int = 3000) -> str:
    """The start of a program's log (its banner)."""
    try:
        with open(os.path.join(case, "log." + what), "rb") as fh:
            return fh.read(chars).decode("utf-8", "replace")
    except OSError:
        return ""
