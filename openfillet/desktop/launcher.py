"""``openfillet`` / ``openfillet app``: start the engine, open the window, stop both together.

Everything a running app needs besides the projects lives in ``<projects folder>/.app``:

    instance.json     the running app (process id, port, session token), so a second start opens a
                      window on it instead of a second engine on the same projects
    open.html         the page a browser is sent to first; it signs the browser in and moves on
                      (browsers confined by snap or Flatpak cannot read it: they get a one-time
                      sign-in address instead, see ``ticket_url``)
    engine.log        what the engine printed
    window/           the app window's browser profile

The folder is private to the user (mode 0700): ``instance.json`` and ``open.html`` hold the session token.

The FreeCAD that worked last time, tried first next time, is remembered in the user's own cache folder
(:func:`engine_memory`), never in the projects folder: a projects folder can be shared or downloaded, and
must not be able to choose the program the app runs.
"""

from __future__ import annotations

import argparse
import html
import json
import os
import secrets
import signal
import sys
import threading
import time
import urllib.parse
import webbrowser
from typing import Any, Callable, Dict, List, Optional, Tuple

from .. import __version__
from ..config import config_path, data_dir
from . import freecad
from .computer import ComputerActions
from .engine import EngineControl, EngineError, EngineProcess, describe, fetch_info, free_port
from .freecad import Engine
from .window import MODES, WindowError, open_window

MAX_RESTARTS = 3  # within RESTART_WINDOW seconds, before giving up on a crashing engine
RESTART_WINDOW = 120.0
STOP_TIMEOUT = 20.0  # seconds an engine that answers gets to save and stop before it is ended
ANSWER_TIMEOUT = 5.0  # an engine that does not answer within this is taken to hang


def add_arguments(ap: argparse.ArgumentParser) -> None:
    ap.add_argument("--freecad", metavar="PATH",
                    help="the FreeCAD to use as the engine: its program (freecadcmd, FreeCADCmd.exe, FreeCAD, an "
                         "AppImage), installation folder or macOS app bundle (default: search; or $%s)" % freecad.ENV_VAR)
    ap.add_argument("--window", choices=MODES, default="auto",
                    help="how to show the app: native (pywebview), app (a Chrome/Edge app window), browser (a tab in "
                         "the default browser), none (print the address). Default: the first that is available")
    ap.add_argument("--data", metavar="DIR", help="folder for projects (default: per-user data folder, or $OPENFILLET_DATA)")
    ap.add_argument("--port", type=int, default=0, help="local port for the engine (default: any free port)")
    ap.add_argument("--max-upload-mb", type=int, default=512, help="largest file that can be added (default: 512)")
    ap.add_argument("--check", action="store_true",
                    help="find FreeCAD, start the engine once, report what works and exit")


# ----------------------------------------------------------------------
# the app's private folder
# ----------------------------------------------------------------------

class AppFolder:
    def __init__(self, data: str) -> None:
        self.root = os.path.join(data, ".app")
        os.makedirs(self.root, mode=0o700, exist_ok=True)
        try:
            os.chmod(self.root, 0o700)
        except OSError:  # pragma: no cover - e.g. Windows
            pass
        self.instance = os.path.join(self.root, "instance.json")
        self.page = os.path.join(self.root, "open.html")
        self.log = os.path.join(self.root, "engine.log")
        self.profile = os.path.join(self.root, "window")
        self.problem = os.path.join(self.root, "problem.html")

    def write(self, path: str, text: str) -> None:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)

    def read_json(self, path: str) -> Any:
        try:
            with open(path, "r", encoding="utf-8") as fh:
                return json.load(fh)
        except (OSError, ValueError):
            return None

    def remove(self, *paths: str) -> None:
        for path in paths:
            try:
                os.remove(path)
            except OSError:
                pass

    def trim_log(self, keep: int = 512 * 1024) -> None:
        try:
            if os.path.getsize(self.log) > 4 * keep:
                with open(self.log, "rb") as fh:
                    fh.seek(-keep, os.SEEK_END)
                    tail = fh.read()
                with open(self.log, "wb") as fh:
                    fh.write(tail)
        except OSError:
            pass


def engine_memory() -> str:
    """The file that remembers the FreeCAD that worked last time: ``$OPENFILLET_CACHE/freecad.json``, else
    in the user's cache folder (``$XDG_CACHE_HOME`` or ``~/.cache``; ``%LOCALAPPDATA%`` on Windows)."""
    base = os.environ.get("OPENFILLET_CACHE")
    if not base:
        home = os.path.expanduser("~")
        if os.name == "nt":
            base = os.path.join(os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA") or home,
                                "openfillet", "cache")
        else:
            xdg = os.environ.get("XDG_CACHE_HOME") or ""
            base = os.path.join(xdg if os.path.isabs(xdg) else os.path.join(home, ".cache"), "openfillet")
    return os.path.join(os.path.abspath(os.path.expanduser(base)), "freecad.json")


def login_url(port: int, token: str) -> str:
    return "http://127.0.0.1:%d/login?token=%s" % (port, urllib.parse.quote(token, safe=""))


def ticket_url(port: int, token: str) -> str:
    """A sign-in address for a browser that cannot read the private ``open.html`` (snap and Flatpak
    browsers cannot read hidden folders): it carries a code that works once, not the token."""
    from ..web.server import login_ticket

    return "http://127.0.0.1:%d/login?ticket=%s" % (port, urllib.parse.quote(login_ticket(token), safe=""))


def open_page(url: str) -> str:
    """The local page a browser opens first. The address with the session token is inside this
    private file, not on a command line that other users of the computer could read."""
    target = html.escape(url, quote=True)
    return ("<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\"><title>OpenFillet</title>"
            "<meta http-equiv=\"refresh\" content=\"0;url=%s\"></head>"
            "<body><p>Opening OpenFillet… <a href=\"%s\">Continue</a></p></body></html>" % (target, target))


# ----------------------------------------------------------------------
# messages
# ----------------------------------------------------------------------

def say(text: str = "") -> None:
    try:
        print(text)
        sys.stdout.flush()
    except (OSError, ValueError, AttributeError):  # started without a console
        pass


def problem(folder: Optional[AppFolder], title: str, text: str, show_page: bool) -> None:
    """Report something that stops the app. Started without a console (from a desktop shortcut), a
    message on stderr would never be seen, so it also opens as a page."""
    try:
        print("%s\n%s" % (title, text), file=sys.stderr)
    except (OSError, ValueError, AttributeError):
        pass
    if show_page and folder is not None and not _has_console():
        page = ("<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\"><title>OpenFillet</title></head>"
                "<body style=\"font: 16px system-ui, sans-serif; max-width: 44em; margin: 3em auto\">"
                "<h1>%s</h1><pre style=\"white-space: pre-wrap; font: inherit\">%s</pre></body></html>"
                % (html.escape(title), html.escape(text)))
        try:
            folder.write(folder.problem, page)
            from pathlib import Path

            webbrowser.open(Path(folder.problem).as_uri())
        except OSError:
            pass


def _has_console() -> bool:
    try:
        return sys.stderr is not None and sys.stderr.isatty()
    except (AttributeError, ValueError):
        return False


def _interactive() -> bool:
    try:
        return sys.stdin is not None and sys.stdin.isatty() and _has_console()
    except (AttributeError, ValueError):
        return False


def offer_freecad_install(ask: Callable[[str], str] = input) -> bool:
    """Started in a terminal without FreeCAD: offer to download and install it there and then.
    Returns True if FreeCAD was installed."""
    if not _interactive() or os.environ.get(freecad.ENV_VAR):
        return False
    from . import install_freecad

    say("OpenFillet uses FreeCAD as its CAD engine, and no FreeCAD installation was found.")
    try:
        target = install_freecad.this_computer()
        release = install_freecad.fetch_release()
        asset = install_freecad.choose(release, target)
    except install_freecad.InstallError as exc:
        say(str(exc))
        return False
    try:
        answer = ask("Download %s from FreeCAD's GitHub releases and install it for you now (no administrator "
                     "rights needed)? [Y/n] " % install_freecad.describe(release, asset))
    except (EOFError, KeyboardInterrupt):
        say()
        return False
    if answer.strip().lower() not in ("", "y", "yes"):
        return False
    try:
        where = install_freecad.install(target=target, release=release)
    except install_freecad.InstallError as exc:
        say(str(exc))
        return False
    if where:
        install_freecad.remember(where)
    return True


# ----------------------------------------------------------------------
# starting the engine
# ----------------------------------------------------------------------

def start_engine(engines: List[Engine], port: int, token: str, config: str, data: str, log: str,
                 extra_args: List[str], on_try: Callable[[Engine], None] = lambda e: None,
                 extra_env: Optional[Dict[str, str]] = None
                 ) -> Tuple[Optional[EngineProcess], List[Tuple[Engine, str]]]:
    """Try the engines in order. Returns the first that answers and why the earlier ones did not."""
    failures: List[Tuple[Engine, str]] = []
    for engine in engines:
        on_try(engine)
        proc = EngineProcess(engine, port, token, config, data, log, extra_args, extra_env)
        try:
            proc.start()
            proc.wait_ready()
            return proc, failures
        except EngineError as exc:
            failures.append((engine, str(exc)))
            proc.stop(timeout=2)
    return None, failures


def _failure_text(failures: List[Tuple[Engine, str]], log: str) -> str:
    parts = ["%s (%s):\n%s" % (e.label, e.source, reason) for e, reason in failures]
    return "\n\n".join(parts) + "\n\nThe engine's full output is in %s" % log


def _running_instance(folder: AppFolder) -> Optional[Dict[str, Any]]:
    """The app already running on this projects folder, if it answers."""
    data = folder.read_json(folder.instance)
    if not isinstance(data, dict) or not isinstance(data.get("port"), int) or not isinstance(data.get("token"), str):
        return None
    return data if fetch_info(data["port"], data["token"], timeout=2.0) is not None else None


# ----------------------------------------------------------------------
# the app
# ----------------------------------------------------------------------

def run(args: argparse.Namespace) -> int:
    config = os.path.abspath(os.path.expanduser(args.config)) if getattr(args, "config", None) else config_path(standalone=True)
    data = os.path.abspath(os.path.expanduser(args.data)) if args.data else data_dir(standalone=True)
    try:
        folder = AppFolder(data)
    except OSError as exc:
        problem(None, "OpenFillet cannot use its projects folder", "%s: %s" % (data, exc), False)
        return 2
    show_pages = args.window != "none" and not args.check
    if not args.check:
        from ..installation import ensure_bundle_setup

        ensure_bundle_setup()  # the AppImage's menu entry follows the file

    running = None if args.check else _running_instance(folder)
    if running is not None:
        say("OpenFillet is already running on these projects; opening a window on it.")
        return _open_only(args.window, folder, running["port"], running["token"])

    memory = engine_memory()
    if freecad._inside(memory, data):  # the projects folder must not choose the program that runs
        memory = ""
    remembered = Engine.from_json(folder.read_json(memory)) if memory else None
    engines = freecad.candidates(args.freecad, remembered, exclude=[data])
    if not engines and not args.freecad and not args.check and offer_freecad_install():
        engines = freecad.candidates(None, None, exclude=[data])
    if not engines and not args.freecad and show_pages and not _interactive() and not os.environ.get(freecad.ENV_VAR):
        # started with a double-click: no terminal to ask in, so a page offers to install FreeCAD
        from . import first_run

        if first_run.offer(os.path.join(folder.root, "first-run.html")):
            engines = freecad.candidates(None, None, exclude=[data])
    if not engines:
        problem(folder, "FreeCAD was not found", freecad.not_found_message(args.freecad), show_pages)
        return 2

    port = args.port or free_port()
    token = secrets.token_urlsafe(32)
    extra = ["--max-upload-mb", str(args.max_upload_mb)]
    folder.trim_log()
    say("OpenFillet %s" % __version__)
    control = None if args.check else EngineControl(secrets.token_urlsafe(32))
    proc, failures = start_engine(engines, port, token, config, data, folder.log, extra,
                                  on_try=lambda e: say("Starting the CAD engine: %s ..." % e.label),
                                  extra_env=control.env() if control is not None else None)
    if args.check:
        for engine, reason in failures:
            say("  does not work: %s (%s)\n%s" % (engine.label, engine.source, reason))
        if proc is not None:
            say("  works: %s, found %s" % (describe(proc.engine, proc.info), proc.engine.source))
            proc.stop()
        return 0 if proc is not None else 2
    if proc is None:
        if control is not None:
            control.close()
        problem(folder, "The CAD engine did not start",
                "OpenFillet found FreeCAD but could not start it as its engine.\n\n" + _failure_text(failures, folder.log),
                show_pages)
        return 2

    if memory:
        try:
            os.makedirs(os.path.dirname(memory), mode=0o700, exist_ok=True)
            folder.write(memory, json.dumps(proc.engine.to_json()))
        except OSError:
            pass
    # The page first: instance.json tells a second launch (and the tests) that the app is up, so what it
    # points to must exist by then.
    folder.write(folder.page, open_page(login_url(port, token)))
    folder.write(folder.instance, json.dumps({"pid": os.getpid(), "port": port, "token": token}))
    say("Engine: %s" % describe(proc.engine, proc.info))
    say("Settings: %s" % config)
    say("Projects: %s" % data)

    status = 0
    computer: Optional[ComputerActions] = None
    try:
        try:
            window = open_window(args.window, folder.page, login_url(port, token), folder.profile,
                                 ticket_url=lambda: ticket_url(port, token))
        except WindowError as exc:
            problem(folder, "OpenFillet could not open its window", str(exc), False)
            return 2
        if window.kind == "none":
            say("Open %s" % login_url(port, token))
        else:
            say("Showing the app in %s." % window.description)
        say("Close the window or choose Quit in the app to stop." if window.tracks_close
            else "Choose Quit in the app, or press Ctrl+C here, to stop.")
        supervisor = Supervisor(proc)
        if control is not None:  # the page's way to the app when the engine hangs (Stop, Quit)
            control.handlers.update(restart=supervisor.restart, quit=supervisor.quit)
            computer = ComputerActions(config, data, supervisor.quit)  # Settings > This computer
            control.query_handlers.update(computer.handlers())
        _stop_on_termination()
        try:
            window.run(supervisor.alive)
        except KeyboardInterrupt:
            say("\nStopping.")
        window.close()
        if supervisor.gave_up:
            status = 1
            problem(folder, "The CAD engine keeps stopping",
                    "FreeCAD stopped and could not be kept running, so OpenFillet closed. Your projects are as "
                    "last saved.\n\n%s\n\nThe engine's full output is in %s" % (proc.log_tail(), folder.log), show_pages)
    finally:
        proc.stop(STOP_TIMEOUT)
        if control is not None:
            control.close()  # after answering a Quit in progress
        folder.remove(folder.instance, folder.page)
    if computer is not None and computer.requested is not None:  # Uninstall in Settings > This computer
        return computer.finish(show_pages, say)
    return status


def _stop_on_termination() -> None:
    """Being told to end (logging out, closing the terminal, kill) stops the app like Ctrl+C does,
    so the engine saves and the app's files are tidied up."""

    def stop(signum: int, frame: Any) -> None:
        raise KeyboardInterrupt

    for name in ("SIGTERM", "SIGHUP", "SIGINT"):
        if hasattr(signal, name):
            try:
                signal.signal(getattr(signal, name), stop)
            except (ValueError, OSError):  # not the main thread
                pass


class Supervisor:
    """Keeps the engine running while the window is open: FreeCAD can crash on bad geometry, and the
    app should survive that. The projects are saved after every turn, so a restart loses little.

    :meth:`restart` and :meth:`quit` come from the page through :class:`EngineControl`, on another
    thread: Stop when FreeCAD hangs in an operation, and Quit."""

    def __init__(self, proc: EngineProcess, clock: Callable[[], float] = time.monotonic) -> None:
        self.proc = proc
        self.clock = clock
        self.crashes: List[float] = []
        self.gave_up = False
        self.quitting = False
        self._restart_asked = False
        self._lock = threading.Lock()  # held while the engine is started again

    def alive(self) -> bool:
        code = self.proc.poll()
        if code is None:
            return True
        if code == 0 or self.quitting:  # Quit in the app, or its last window was closed
            return False
        with self._lock:
            if self._restart_asked:  # it hung and was ended (Stop): not a crash
                self._restart_asked = False
                say("The CAD engine did not stop when asked and was ended; starting it again.")
            else:
                now = self.clock()
                self.crashes = [t for t in self.crashes if now - t < RESTART_WINDOW] + [now]
                if len(self.crashes) > MAX_RESTARTS:
                    self.gave_up = True
                    return False
                say("The CAD engine stopped unexpectedly (exit code %s); starting it again." % code)
            try:
                self.proc.start()
                self.proc.wait_ready()
            except EngineError as exc:
                if self.quitting or self.proc.poll() == 0:  # told to quit while it was starting again
                    return False
                say(str(exc))
                self.gave_up = True
                return False
        return not self.quitting

    def restart(self) -> bool:
        """End an engine that hangs; :meth:`alive` then starts a fresh one, which opens the projects as
        last saved. False if the app is quitting."""
        with self._lock:  # not while one is starting
            if self.quitting:
                return False
            if self.proc.poll() is None:
                self._restart_asked = True
                self.proc.kill()
        return True

    def quit(self) -> bool:
        """Stop the engine, and return once it is gone: let it save if it answers, else end it."""
        self.quitting = True
        if fetch_info(self.proc.port, self.proc.token, timeout=ANSWER_TIMEOUT) is None:
            self.proc.kill()  # it hangs (or is starting again): nothing to save
        else:
            self.proc.stop(STOP_TIMEOUT)
        with self._lock:  # an engine that was starting again meanwhile
            self.proc.stop(STOP_TIMEOUT)
        return True


def _open_only(mode: str, folder: AppFolder, port: int, token: str) -> int:
    """A second start: show the running app and leave."""
    if not os.path.isfile(folder.page):
        folder.write(folder.page, open_page(login_url(port, token)))
    # This process leaves at once, so the window must live in a browser, not in a web view of ours.
    errors = []
    for kind in (("app", "browser") if mode in ("auto", "native") else (mode,)):
        try:
            window = open_window(kind, folder.page, login_url(port, token), folder.profile,
                                 ticket_url=lambda: ticket_url(port, token))
        except WindowError as exc:
            errors.append(str(exc))
            continue
        if window.kind == "none":
            say("Open %s" % login_url(port, token))
        return 0
    problem(folder, "OpenFillet could not open its window", "; ".join(errors), False)
    return 2


def main(argv: Optional[List[str]] = None) -> int:
    """Entry point of the ``openfillet-app`` launcher (no console window on Windows)."""
    ap = argparse.ArgumentParser(prog="openfillet-app", description="OpenFillet: the desktop app")
    ap.add_argument("--version", action="version", version="%(prog)s " + __version__)
    ap.add_argument("--config", help="settings file (default: per-user config.json)")
    add_arguments(ap)
    return run(ap.parse_args(argv))


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
