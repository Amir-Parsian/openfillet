"""The engine process: FreeCAD, without its GUI, serving the app's interface on a local port.

The app holds the engine's standard input open as a lifeline. Closing it asks
the engine to save and stop; if the app dies, the pipe closes by itself, so an
engine never keeps running unseen.

FreeCAD can hang in an operation (a boolean or fillet that never ends) while holding
Python's global lock, and then nothing in the engine answers: not the page, not its
lifeline. The engine runs in a process group of its own, so the app can always end it
with everything it started (:meth:`EngineProcess.kill`), and :class:`EngineControl` is
an address of the app itself that the page can use to ask for that.
"""

from __future__ import annotations

import atexit
import hmac
import json
import os
import signal
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler
from typing import Any, Callable, Dict, List, Optional, Sequence

from ..httpd import QuickHTTPServer
from .freecad import Engine

BOOT_SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "engine_boot.py")
PACKAGE_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_NO_PROXY = urllib.request.build_opener(urllib.request.ProxyHandler({}))
# seconds between asking a stuck engine to end (SIGTERM) and forcing it (SIGKILL)
TERMINATE_GRACE = 5.0


class EngineError(Exception):
    """The engine did not start (or stopped answering); the message says why."""


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def cookie_header(port: int, token: str) -> str:
    return "openfillet_%d=%s" % (port, token)


def fetch_info(port: int, token: str, timeout: float = 3.0) -> Optional[Dict[str, Any]]:
    """The engine's ``/api/info``, or None while nothing (or something else) answers on the port."""
    req = urllib.request.Request("http://127.0.0.1:%d/api/info" % port, headers={"Cookie": cookie_header(port, token)})
    try:
        with _NO_PROXY.open(req, timeout=timeout) as r:
            data = json.loads(r.read().decode("utf-8"))
    except (OSError, ValueError, urllib.error.URLError):
        return None
    return data if isinstance(data, dict) and "version" in data else None


class EngineProcess:
    def __init__(self, engine: Engine, port: int, token: str, config: str, data: str, log_path: str,
                 extra_args: Sequence[str] = (), extra_env: Optional[Dict[str, str]] = None) -> None:
        self.engine, self.port, self.token = engine, port, token
        self.log_path = log_path
        self.extra_env = dict(extra_env or {})
        self.args: List[str] = ["--config", config, "serve", "--managed", "--host", "127.0.0.1",
                                "--port", str(port), "--data", data] + list(extra_args)
        self.proc: Optional["subprocess.Popen[bytes]"] = None
        self.info: Dict[str, Any] = {}

    def start(self) -> None:
        env = dict(os.environ)
        env.update(self.engine.env)
        env.update({
            "OPENFILLET_ROOT": PACKAGE_ROOT,
            "OPENFILLET_ENGINE_ARGS": json.dumps(self.args),
            "OPENFILLET_TOKEN": self.token,
            "PYTHONUNBUFFERED": "1",
            "PYTHONIOENCODING": "utf-8",
        })
        env.update(self.extra_env)
        kwargs: Dict[str, Any] = {}
        if os.name == "nt":
            # no console window for FreeCADCmd.exe, and Ctrl+C in the app's console is not the engine's
            kwargs["creationflags"] = 0x08000000 | 0x00000200  # CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP
        else:
            kwargs["start_new_session"] = True  # a process group of its own: kill() ends all of it
        os.makedirs(os.path.dirname(self.log_path), exist_ok=True)
        with open(self.log_path, "ab") as log:
            log.write(("\n--- %s  %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), " ".join(self.engine.command))).encode())
            log.flush()
            try:
                self.proc = subprocess.Popen(self.engine.command + [BOOT_SCRIPT], stdin=subprocess.PIPE, stdout=log,
                                             stderr=subprocess.STDOUT, env=env, cwd=self._cwd(),
                                             **kwargs)
            except OSError as exc:
                raise EngineError("could not start %s: %s" % (self.engine.label, exc))
        # however the app ends, the engine does not run on (unregistered once it is stopped)
        atexit.unregister(self._at_exit)
        atexit.register(self._at_exit)

    def _cwd(self) -> str:
        """The program's own folder, not the projects folder: Windows looks for DLLs (and some programs
        for other files) in the current folder, which must not be one whose contents others can provide."""
        program = self.engine.command[0]
        return os.path.dirname(program) if os.path.isabs(program) else os.path.dirname(BOOT_SCRIPT)

    def poll(self) -> Optional[int]:
        return None if self.proc is None else self.proc.poll()

    def wait_ready(self, timeout: float = 120.0) -> Dict[str, Any]:
        """Wait until the engine answers. Raises EngineError if it exits or takes too long."""
        deadline = time.monotonic() + timeout
        while True:
            code = self.poll()
            if code is not None:
                raise EngineError("%s stopped while starting (exit code %s).\n%s"
                                  % (self.engine.label, code, self.log_tail()))
            info = fetch_info(self.port, self.token, timeout=2.0)
            if info is not None:
                self.info = info
                return info
            if time.monotonic() > deadline:
                self.stop(timeout=2)
                raise EngineError("%s did not answer within %d seconds.\n%s"
                                  % (self.engine.label, timeout, self.log_tail()))
            time.sleep(0.15)

    def stop(self, timeout: float = 20.0) -> Optional[int]:
        """Ask the engine to save and stop (by closing its lifeline); after ``timeout`` seconds,
        end it with :meth:`kill`."""
        proc = self.proc
        if proc is None:
            return None
        if proc.poll() is not None:  # gone already
            atexit.unregister(self._at_exit)
            return proc.returncode
        try:
            if proc.stdin is not None:
                proc.stdin.close()
        except OSError:
            pass
        try:
            code = proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            return self.kill()
        except KeyboardInterrupt:  # told again to stop: do not wait any longer
            return self.kill()
        _signal_group(proc, "kill")  # whatever it started and left behind
        atexit.unregister(self._at_exit)
        return code

    def kill(self, grace: Optional[float] = None) -> Optional[int]:
        """End the engine without its cooperation (it hangs): terminate it and everything it started,
        then kill what is left after ``grace`` seconds. Returns its exit code."""
        proc = self.proc
        if proc is None or proc.poll() is not None:
            return self.stop()
        grace = TERMINATE_GRACE if grace is None else grace
        for how in ("term", "kill"):
            _signal_group(proc, how)
            try:
                proc.wait(timeout=grace if how == "term" else 10)
            except subprocess.TimeoutExpired:
                continue
            break
        _signal_group(proc, "kill")  # children that outlived it
        if proc.poll() is not None:
            atexit.unregister(self._at_exit)
        return proc.poll()

    def _at_exit(self) -> None:
        if self.proc is not None and self.proc.poll() is None:
            self.stop(timeout=5)

    def log_tail(self, lines: int = 12) -> str:
        """The end of this run's part of the engine log, for error messages."""
        try:
            with open(self.log_path, "rb") as fh:
                fh.seek(0, os.SEEK_END)
                fh.seek(max(0, fh.tell() - 16000))
                text = fh.read().decode("utf-8", "replace")
        except OSError:
            return ""
        text = text.rsplit("\n--- ", 1)[-1]
        tail = [ln for ln in text.splitlines()[1:] if ln.strip()][-lines:]
        return "\n".join("    " + ln for ln in tail)


def _signal_group(proc: "subprocess.Popen[bytes]", how: str) -> None:
    """Terminate ("term") or kill ("kill") the engine's process group (POSIX) or process tree (Windows)."""
    if os.name == "nt":
        if proc.poll() is None:
            try:  # taskkill follows the tree while its root is alive; it cannot ask a console-less process nicely
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], stdin=subprocess.DEVNULL,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15,
                               creationflags=0x08000000)  # CREATE_NO_WINDOW
            except (OSError, subprocess.SubprocessError):
                pass
            try:
                proc.kill()
            except OSError:
                pass
        return
    try:  # the engine leads its group (start_new_session), so the group's id is its process id
        os.killpg(proc.pid, signal.SIGTERM if how == "term" else signal.SIGKILL)
    except (OSError, ValueError):  # the group is gone
        pass


class EngineControl:
    """A private local address of the app itself, for when the engine does not answer.

    The page (served by the engine) reaches it with ``POST <url>/restart`` or ``POST <url>/quit``
    and the key as the body: plain cross-origin requests, so they need no preflight. ``restart``
    ends a stuck engine (the supervisor then starts a fresh one); ``quit`` stops the engine and
    answers once it is gone. The handlers are set by the launcher. Those in ``query_handlers`` get the
    address's query (``/uninstall?data=1``) as a dict: Settings > This computer, which works on the
    installed program, not on FreeCAD."""

    ENV_URL = "OPENFILLET_CONTROL"
    ENV_KEY = "OPENFILLET_CONTROL_KEY"

    def __init__(self, key: str) -> None:
        self.key = key
        self.handlers: Dict[str, Callable[[], Any]] = {}
        self.query_handlers: Dict[str, Callable[[Dict[str, str]], Any]] = {}
        control = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:
                pass

            def reply(self, status: int, body: Dict[str, Any]) -> None:
                raw = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("Access-Control-Allow-Origin", "*")  # the key is what counts
                self.end_headers()
                self.wfile.write(raw)

            def do_POST(self) -> None:
                try:
                    length = min(max(0, int(self.headers.get("Content-Length") or 0)), 4096)
                except ValueError:
                    length = 0
                given = self.rfile.read(length).strip()
                if not hmac.compare_digest(given, control.key.encode()):
                    return self.reply(403, {"error": "not allowed"})
                parts = urllib.parse.urlsplit(self.path)
                name = parts.path.strip("/")
                query = dict(urllib.parse.parse_qsl(parts.query))
                plain = control.handlers.get(name)
                with_query = control.query_handlers.get(name)
                if plain is None and with_query is None:
                    return self.reply(404, {"error": "not found"})
                try:
                    result = plain() if plain is not None else with_query(query)  # type: ignore[misc]
                except Exception as exc:  # pragma: no cover - reported to the page
                    return self.reply(500, {"error": "%s: %s" % (type(exc).__name__, exc)})
                self.reply(200, {"ok": True, "result": result})

        self.httpd = QuickHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = False  # close() waits for answers in progress (a quit)
        self.url = "http://127.0.0.1:%d" % self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, name="openfillet-control", daemon=True)
        self.thread.start()

    def env(self) -> Dict[str, str]:
        """How the engine learns the address, to give it to its pages."""
        return {self.ENV_URL: self.url, self.ENV_KEY: self.key}

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


def describe(engine: Engine, info: Dict[str, Any]) -> str:
    return "FreeCAD %s (%s)" % (info.get("freecad") or "?", engine.label)

