"""Settings > This computer, in the desktop app: how OpenFillet is installed, adding it to other AI
apps (MCP), and uninstalling it.

The page reaches these through the app's private control address (:class:`.engine.EngineControl`),
not through the engine: the engine runs in FreeCAD's Python, while adding OpenFillet to an AI app and
uninstalling it are about the installed program, which the launcher is. Uninstalling quits the app
first; once the engine and the window are gone, :meth:`ComputerActions.finish` removes OpenFillet and
shows a page saying what was removed and what was kept.
"""

from __future__ import annotations

import html
import os
import tempfile
import threading
import webbrowser
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from .. import __version__, installation


def _flag(query: Dict[str, str], name: str) -> bool:
    return str(query.get(name, "")).lower() in ("1", "true", "yes", "on")


class ComputerActions:
    def __init__(self, config: str, data: str, quit: Callable[[], Any]) -> None:
        self.config = config
        self.data = data
        self.quit = quit
        self.requested: Optional[Dict[str, bool]] = None

    def _files(self) -> installation.UserFiles:
        return installation.user_files(config=self.config, data=self.data)

    def handlers(self) -> Dict[str, Callable[[Dict[str, str]], Any]]:
        return {"computer": self.info, "mcp-connect": self.mcp_connect, "mcp-disconnect": self.mcp_disconnect,
                "uninstall": self.uninstall}

    # ---- what the page shows ---------------------------------------------------------------

    def info(self, query: Dict[str, str]) -> Dict[str, Any]:
        from ..mcp import clients

        files = self._files()
        record = installation.read_record()
        probe = installation.plan(True, True, record=record, files=files)
        return {
            "version": __version__,
            "installation": probe.installation.to_json(),
            "projects": files.projects,
            "project_count": files.project_count,
            "settings": files.config_file,
            "freecad": [s.text for s in probe.steps if s.group == "freecad"],
            "clients": clients.status(),
            "root": clients.default_root(),
            "entry": clients.server_entry(clients.default_root()),
        }

    def mcp_connect(self, query: Dict[str, str]) -> Dict[str, Any]:
        from ..mcp import clients

        root = (query.get("root") or "").strip()
        root = os.path.abspath(os.path.expanduser(root)) if root else None
        try:
            return clients.connect(query.get("client", ""), root=root, allow_python=_flag(query, "python"))
        except (clients.SetupError, OSError) as exc:
            raise RuntimeError(str(exc))

    def mcp_disconnect(self, query: Dict[str, str]) -> Dict[str, Any]:
        from ..mcp import clients

        try:
            return {"found": clients.disconnect(query.get("client", ""))}
        except (clients.SetupError, OSError) as exc:
            raise RuntimeError(str(exc))

    # ---- uninstalling ----------------------------------------------------------------------

    def uninstall(self, query: Dict[str, str]) -> Dict[str, Any]:
        """Remember what the user chose and quit the app; :meth:`finish` does the rest."""
        options = {"remove_data": _flag(query, "data"), "remove_freecad": _flag(query, "freecad")}
        p = installation.plan(record=installation.read_record(), files=self._files(), **options)
        self.requested = options
        threading.Thread(target=self.quit, name="openfillet-uninstall", daemon=True).start()
        return {"steps": [s.text for s in p.steps], "kept": p.kept}

    def finish(self, show_page: bool, say: Callable[[str], None] = print) -> int:
        """After the app has stopped: uninstall as asked. Returns the exit status."""
        if self.requested is None:
            return 0
        p = installation.plan(record=installation.read_record(), files=self._files(), **self.requested)
        say("Uninstalling OpenFillet ...")
        results = installation.perform(p, progress=lambda s: say("  " + s))
        failed = [r for r in results if not r.ok]
        for r in failed:
            say("Could not: %s (%s)" % (r.step.text, r.detail))
        if show_page:
            _show_result(results, p.kept)
        return 1 if failed else 0


def _show_result(results: List[installation.Result], kept: List[str]) -> None:
    done = [r for r in results if r.ok]
    failed = [r for r in results if not r.ok]
    later = any(r.step.later for r in results)

    def items(lines: List[str]) -> str:
        return "<ul>%s</ul>" % "".join("<li>%s</li>" % html.escape(line) for line in lines)

    body = ["<h1>%s</h1>" % ("OpenFillet was uninstalled" if not failed else "OpenFillet was mostly uninstalled")]
    if later:
        body.append("<p>The program's own files are removed in a moment, now that OpenFillet has closed.</p>")
    if done:
        body.append("<h2>Removed</h2>" + items([r.step.text for r in done]))
    if failed:
        body.append("<h2>Could not be removed</h2>" + items(["%s: %s" % (r.step.text, r.detail) for r in failed]))
    if kept:
        body.append("<h2>Kept</h2>" + items(kept))
    body.append("<p>Thank you for trying OpenFillet. You can close this page.</p>")
    page = ("<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\"><title>OpenFillet</title></head>"
            "<body style=\"font: 16px system-ui, sans-serif; max-width: 44em; margin: 3em auto; line-height: 1.5\">"
            "%s</body></html>" % "".join(body))
    try:
        folder = tempfile.mkdtemp(prefix="openfillet-uninstalled-")
        path = os.path.join(folder, "uninstalled.html")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(page)
        webbrowser.open(Path(path).as_uri())
    except OSError:
        pass
