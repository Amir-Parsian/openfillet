"""Recomputing a document without leaving the user in the dark: what is computed now, and Stop.

FreeCAD's ``doc.recompute()`` keeps Python's interpreter lock until it is done, so in the web app, where the
HTTP server is in the same process, nothing was answered meanwhile, not even Stop. Two things help:

* A document observer (:func:`watch`) is called after each feature. That alone lets the other threads run,
  and it knows how far the recompute is.
* :func:`recompute` computes one feature at a time, in the order FreeCAD would, and looks for Stop in
  between. A single feature cannot be interrupted safely, so Stop takes effect after the current one.

FreeCAD 26.3 can recompute in a background thread, but only for the Refresh command of its own window (it is
off by default and Python cannot ask for it), so OpenFillet does not use it. See docs/performance.md.
"""

from __future__ import annotations

import contextlib
import threading
import time
from typing import Any, Dict, Iterator, List, Optional, Set

from .registry import ToolError


YIELD_EVERY = 0.02  # seconds


class Stopped(ToolError):
    """The user pressed Stop during a recompute."""


class Activity:
    """What FreeCAD is doing for a project. Written on the FreeCAD thread, read by the page's requests."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._depth = 0
        self._cancel: Any = None
        self._started = 0.0
        self._what = self._label = ""
        self._done = self._total = 0

    @contextlib.contextmanager
    def doing(self, what: str, cancel: Any = None) -> Iterator[None]:
        """While something runs; ``cancel`` is its CancelToken if the user may stop it."""
        with self._lock:
            self._depth += 1
            if self._depth == 1:
                self._started, self._cancel = time.time(), cancel
                self._what, self._label, self._done, self._total = what, "", 0, 0
        try:
            yield
        finally:
            with self._lock:
                self._depth -= 1
                if not self._depth:
                    self._cancel = None

    def stage(self, what: str, can_stop: bool = True) -> None:
        """Another part of it starts. ``can_stop`` false: it is too late for Stop."""
        with self._lock:
            self._what, self._label, self._done, self._total = what, "", 0, 0
            if not can_stop:
                self._cancel = None

    def expect(self, total: int) -> None:
        with self._lock:
            self._done, self._total = 0, total

    def computing(self, label: str) -> None:
        self._label = label

    def computed(self) -> None:
        self._done += 1

    @property
    def can_stop(self) -> bool:
        return self._cancel is not None

    def stop(self) -> bool:
        with self._lock:
            cancel = self._cancel
        if cancel is None:
            return False
        cancel.cancel()
        return True

    def check(self) -> None:
        cancel = self._cancel
        if cancel is not None and cancel.cancelled:
            raise Stopped("stopped; the model is as it was before")

    def snapshot(self) -> Dict[str, Any]:
        with self._lock:
            if not self._depth:
                return {"running": False}
            cancel = self._cancel
            return {"running": True, "what": self._what, "feature": self._label, "done": min(self._done, self._total),
                    "total": self._total, "seconds": round(time.time() - self._started, 1),
                    "can_stop": cancel is not None, "stopping": bool(cancel is not None and cancel.cancelled)}


class _Watcher:
    """FreeCAD calls the slot after each feature it computed."""

    def __init__(self) -> None:
        self.activity: Optional[Activity] = None
        self.names: Set[str] = set()  # what was computed since note_from()
        self._yielded = 0.0

    def slotRecomputedObject(self, obj: Any) -> None:
        self.names.add(obj.Name)
        if self.activity is not None:
            self.activity.computed()
        if time.time() - self._yielded > YIELD_EVERY:  # the web server's threads, which wait for the lock
            time.sleep(0.001)
            self._yielded = time.time()


_watcher: Optional[_Watcher] = None


def watch(App: Any) -> None:
    """Follow every recompute of this FreeCAD process (once is enough)."""
    global _watcher
    if _watcher is None and hasattr(App, "addDocumentObserver"):
        _watcher = _Watcher()
        App.addDocumentObserver(_watcher)


def note_from(activity: Optional[Activity]) -> None:
    """A tool starts to change the model: note from here on what is computed (see roll_back)."""
    if _watcher is not None:
        _watcher.activity, _watcher.names = activity, set()


def _to_compute(doc: Any) -> List[Any]:
    """What a recompute would compute at most, in order: the touched objects and all that depend on them."""
    touched = [o for o in doc.Objects if "Touched" in o.State or o.MustExecute]
    names = {o.Name for o in touched}
    for o in touched:
        names.update(d.Name for d in o.InListRecursive)
    if len(names) < 2:
        return touched
    order = list(doc.TopologicalSortedObjects)
    at = {o.Name: i for i, o in enumerate(order)}
    for o in order:  # FreeCAD lists the results before what they are made of
        sources = [at[s.Name] for s in o.OutList if s.Name in at]
        if sources:
            if sources[0] > at[o.Name]:
                order.reverse()
            break
    return [o for o in order if o.Name in names]


def recompute(doc: Any, activity: Optional[Activity] = None) -> None:
    """``doc.recompute()``; where the user may press Stop, one feature at a time. Raises :class:`Stopped`."""
    if activity is None or not activity.can_stop:
        doc.recompute()
        return
    activity.check()
    todo = _to_compute(doc)
    activity.expect(len(todo))
    if len(todo) > 1:
        for obj in todo:
            activity.check()
            activity.computing(obj.Label)
            doc.recompute([obj])
            if "Invalid" in obj.State or "Error" in obj.State:
                break  # FreeCAD leaves out what depends on it; so does the recompute below
    elif todo:
        activity.computing(todo[0].Label)
    doc.recompute()  # what is left: nothing, as a rule


def touched_names(doc: Any) -> Set[str]:
    return {o.Name for o in doc.Objects if "Touched" in o.State}


def roll_back(doc: Any, touched_before: Set[str]) -> None:
    """After Stop and ``abortTransaction``: bring the shapes back.

    FreeCAD restores the properties, but not every computed shape, so what was computed since
    :func:`note_from` is computed again. What was not reached has its shape still and only needs to hear
    that it is up to date: otherwise Stop would take as long as the change it stops."""
    if _watcher is None:
        doc.recompute()
        return
    again = set(_watcher.names)
    todo = _to_compute(doc)
    again.update(o.Name for o in todo if "Touched" in o.State or o.MustExecute)
    for obj in todo:
        if obj.Name in again:
            doc.recompute([obj])
    for obj in todo:
        if obj.Name not in again and obj.Name not in touched_before:
            obj.purgeTouched()
