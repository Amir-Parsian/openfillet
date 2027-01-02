"""The sketch editor's sessions, for the page: start, steps, drags, finish and cancel.

A session (``tools/sketch_session.py``) lives on the FreeCAD thread in a document of its own, so the
project's model stays as it is until the user finishes. Finishing is one change like a toolbar command:
one undo step, saved, one version in the history, and the copilot is told. Every request names the
session and the revision of the sketch it was made for, so that an answer that got lost, or a second
window, cannot make an edit land on the wrong geometry.
"""

from __future__ import annotations

from typing import Any, Callable, Dict

from ..tools.registry import ToolError
from .store import NotFound, StoreError

MAX_SESSIONS = 4  # per project; the one used longest ago is closed for a new one
GONE = "This sketch is not being edited any more (OpenFillet was restarted, or it was opened too often)."


class SketchEditor:
    """``service`` is the ProjectService; its worker thread runs everything that touches a session."""

    def __init__(self, service: Any) -> None:
        self.service = service
        self.sessions: Dict[str, Dict[str, Any]] = {}  # project id -> session id -> session

    def handle(self, pid: str, data: Dict[str, Any]) -> Dict[str, Any]:
        """One request of the page: {action, session?, rev?, ...}."""
        action = str(data.get("action") or "")
        run = {"start": self._start, "state": self._state, "do": self._do, "drag": self._drag,
               "finish": self._finish, "cancel": self._cancel}.get(action)
        if run is None:
            raise StoreError("unknown sketch action %r" % action[:40])
        rt = self.service._rt(pid)
        try:
            return run(rt, data)
        except StoreError:
            raise
        except ToolError as exc:
            raise StoreError(str(exc), 409 if type(exc).__name__ == "SketchChanged" else 422)

    def _in_project(self, rt: Any, fn: Callable[[], Any]) -> Any:
        return self.service.in_project(rt, fn)

    def _session(self, rt: Any, data: Dict[str, Any], rev: bool = True) -> Any:
        """The session a request is about (on the FreeCAD thread)."""
        mine = self.sessions.get(rt.pid, {})
        sid = str(data.get("session") or "")
        session = mine.pop(sid, None)
        if session is None:
            raise NotFound(GONE)
        mine[sid] = session  # the last one used is the last one closed
        if rev and data.get("rev") != session.rev:
            raise StoreError("The sketch changed meanwhile; it is shown as it is now. Try again.", 412)
        return session

    def _start(self, rt: Any, data: Dict[str, Any]) -> Dict[str, Any]:
        target = data.get("target")
        if not isinstance(target, dict):
            raise StoreError("say which sketch to edit, or where a new one goes")
        make = getattr(self.service.backend, "sketch_session", None)
        if make is None:
            raise StoreError("this engine has no sketch editor", 501)

        def job() -> Dict[str, Any]:
            session = make(rt.ctx, target)
            mine = self.sessions.setdefault(rt.pid, {})
            while len(mine) >= MAX_SESSIONS:
                mine.pop(next(iter(mine))).close()
            mine[session.id] = session
            return dict(session.state(), scene=session.scene())

        return self._in_project(rt, job)

    def _state(self, rt: Any, data: Dict[str, Any]) -> Dict[str, Any]:
        def job() -> Dict[str, Any]:
            session = self._session(rt, data, rev=False)
            return dict(session.state(), scene=session.scene())

        return self._in_project(rt, job)

    def _do(self, rt: Any, data: Dict[str, Any]) -> Dict[str, Any]:
        args = data.get("args")
        return self._in_project(rt, lambda: self._session(rt, data).do(
            rt.ctx, str(data.get("op") or ""), args if isinstance(args, dict) else {}))

    def _drag(self, rt: Any, data: Dict[str, Any]) -> Dict[str, Any]:
        return self._in_project(rt, lambda: self._session(rt, data).drag(data))

    def _finish(self, rt: Any, data: Dict[str, Any]) -> Dict[str, Any]:
        service = self.service
        with rt.lock:
            if rt.busy:
                raise StoreError("The copilot is working on this project. Your sketch is kept here: finish it when the "
                                 "copilot is done.", 409)

            def job() -> Dict[str, Any]:
                session = self._session(rt, data)
                made, note = session.finish(rt.ctx, data.get("replace") is True)
                service.changed_by_user(rt, note, "%s %s in the sketch editor"
                                        % ("Drew" if made.get("new") else "Edited", made.get("label")))
                self.sessions[rt.pid].pop(session.id).close()
                return made

            try:
                made = self._in_project(rt, job)
            except (ToolError, StoreError):
                raise
            except Exception as exc:  # FreeCAD's own errors: the transaction was rolled back
                raise StoreError("%s: %s" % (type(exc).__name__, exc), 422)
        service.store.update(rt.pid, lambda p: None)  # bumps 'updated'
        return made

    def _cancel(self, rt: Any, data: Dict[str, Any]) -> Dict[str, Any]:
        def job() -> None:
            session = self.sessions.get(rt.pid, {}).pop(str(data.get("session") or ""), None)
            if session is not None:
                session.close()

        self.service.worker.call(job)
        return {"cancelled": True}

    def forget(self, pid: str) -> None:
        """The project is deleted: close what was being edited."""
        for session in self.sessions.pop(pid, {}).values():
            self.service.worker.call(session.close)
