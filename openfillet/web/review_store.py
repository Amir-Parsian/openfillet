"""The comments and approvals of a design, kept so that several people's can be put together.

Everything people add to a review is an *entry*, and each entry is a file of its own::

    <project>/review/design.json         {"design": id}: the same in every copy of the project
    <project>/review/entries/<id>.json   one comment, reply, state or approval
    <project>/review/deleted/<id>        an entry the user deleted here (empty file)

An entry is never changed once it is written. Resolving a comment, reopening it, or withdrawing an
approval adds another entry. Putting two people's reviews together is therefore the union of their
entries, in any order and any number of times, and there is nothing to overwrite. (It also means that a
folder synchroniser or Git sees new files only, never two versions of one.)

Kinds of entry, besides ``id``, ``kind``, ``author`` and ``time``:

``comment``     ``text``, ``version`` {id, hash} and ``anchor`` (what it is pinned to, see
                :func:`clean_anchor`; empty: the whole version)
``reply``       ``thread`` (the comment's id), ``text``
``state``       ``thread``, ``resolved``, ``seen``: the thread's entries its author had seen. A comment
                counts as resolved only while nobody has said otherwise and nobody has replied unseen
                (``static/reviewmath.js``), so a reply that crosses with "resolved" is not hidden.
``approval``    ``version``, ``text``
``withdrawal``  ``target`` (the approval's id), ``text``

Files come from other people (a returned review, an imported project, a synchronised folder), so
:func:`clean_entry` rebuilds every entry from the fields above, in :meth:`ReviewStore.entries` too.

Nothing here imports FreeCAD.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import threading
import time
import uuid
from typing import Any, Dict, Iterable, List, Optional

from ..untrusted import clean
from .store import StoreError, _write_atomic, clean_text

REVIEW_DIR = "review"
KINDS = ("comment", "reply", "state", "approval", "withdrawal")
MAX_TEXT = 20000
MAX_NAME = 80
MAX_ENTRIES = 20000
MAX_SEEN = 2000
MAX_ENTRY_BYTES = 256 * 1024
NO_NAME = "No name"

_ID = re.compile(r"^[0-9a-f]{16,40}$")
_HASH = re.compile(r"^[0-9a-f]{40}$")
_ELEMENT = re.compile(r"^(Face|Edge)[1-9][0-9]{0,8}$")


def new_id() -> str:
    return uuid.uuid4().hex


def _number(x: Any) -> Optional[float]:
    if isinstance(x, bool) or not isinstance(x, (int, float)):
        return None
    try:
        x = float(x)
    except OverflowError:
        return None
    return x if math.isfinite(x) and abs(x) < 1e15 else None


def _numbers(value: Any, count: int) -> Optional[List[float]]:
    if not isinstance(value, list) or len(value) != count:
        return None
    out = [_number(x) for x in value]
    return None if None in out else out  # type: ignore[return-value]


def is_id(value: Any) -> bool:
    return isinstance(value, str) and bool(_ID.match(value))


def clean_version(raw: Any) -> Optional[Dict[str, Any]]:
    """A version as an entry refers to it: its number, and its fingerprint to know it by in a copy."""
    if not isinstance(raw, dict):
        return None
    number = _number(raw.get("id"))
    digest = raw.get("hash")
    if number is None or not 1 <= number < 1e9 or not isinstance(digest, str) or not _HASH.match(digest):
        return None
    return {"id": int(number), "hash": digest}


def clean_anchor(raw: Any) -> Dict[str, Any]:
    """What a comment is pinned to: {"object", "label"} for a part, with "element" (Face3, Edge7),
    "point" (where it was clicked) and "mark" (area or length, and centre) for a face or an edge."""
    if not isinstance(raw, dict) or not isinstance(raw.get("object"), str) or not raw["object"].strip():
        return {}
    out: Dict[str, Any] = {"object": clean(raw["object"], 200), "label": clean(raw.get("label") or raw["object"], 200)}
    element = raw.get("element")
    if isinstance(element, str) and _ELEMENT.match(element):
        out["element"] = element
    point, mark = _numbers(raw.get("point"), 3), _numbers(raw.get("mark"), 4)
    if point is not None:
        out["point"] = point
    if mark is not None and "element" in out:
        out["mark"] = mark
    return out


def clean_entry(raw: Any) -> Optional[Dict[str, Any]]:
    """An entry rebuilt from what an entry may hold, or None when it is not one."""
    if not isinstance(raw, dict) or raw.get("kind") not in KINDS or not is_id(raw.get("id")):
        return None
    when = _number(raw.get("time"))
    entry: Dict[str, Any] = {
        "id": raw["id"], "kind": raw["kind"], "author": clean(raw.get("author"), MAX_NAME) or NO_NAME,
        "time": min(max(when or 0.0, 0.0), 4102444800.0),  # (to the year 2100)
    }
    kind = entry["kind"]
    text = clean_text(raw.get("text") if isinstance(raw.get("text"), str) else "", MAX_TEXT)
    if kind in ("comment", "reply") and not text:
        return None
    if text:
        entry["text"] = text
    if kind in ("comment", "approval"):
        version = clean_version(raw.get("version"))
        if version is None:
            return None
        entry["version"] = version
    if kind == "comment":
        entry["anchor"] = clean_anchor(raw.get("anchor"))
    if kind in ("reply", "state"):
        if not is_id(raw.get("thread")):
            return None
        entry["thread"] = raw["thread"]
    if kind == "state":
        entry["resolved"] = raw.get("resolved") is True
        seen = raw.get("seen") if isinstance(raw.get("seen"), list) else []
        entry["seen"] = sorted({s for s in seen if is_id(s)})[:MAX_SEEN]
    if kind == "withdrawal":
        if not is_id(raw.get("target")):
            return None
        entry["target"] = raw["target"]
    return entry


def clean_entries(raw: Any) -> List[Dict[str, Any]]:
    """The entries of a file (the ones that are not entries are left out)."""
    if not isinstance(raw, list):
        return []
    return [e for e in (clean_entry(r) for r in raw[:MAX_ENTRIES]) if e is not None]


def people(entries: Iterable[Dict[str, Any]]) -> List[str]:
    return sorted({e["author"] for e in entries}, key=str.casefold)


class ReviewStore:
    """The entries of one design, in ``folder``. Thread-safe."""

    def __init__(self, folder: str) -> None:
        self.dir = folder
        self.entries_dir = os.path.join(folder, "entries")
        self.deleted_dir = os.path.join(folder, "deleted")
        self.lock = threading.RLock()

    # ------------------------------------------------------------------
    def design(self, create: bool = True) -> str:
        """The id every copy of this design shares; made the first time it is needed ("" without ``create``)."""
        path = os.path.join(self.dir, "design.json")
        with self.lock:
            try:
                with open(path, "r", encoding="utf-8") as fh:
                    found = json.load(fh).get("design")
                if is_id(found):
                    return found
            except (OSError, ValueError, AttributeError, RecursionError):
                pass
            if not create:
                return ""
            design = new_id()
            os.makedirs(self.dir, exist_ok=True)
            _write_atomic(path, json.dumps({"design": design}))
            return design

    def _path(self, eid: str) -> str:
        return os.path.join(self.entries_dir, eid + ".json")

    def _read(self, eid: str) -> Optional[Dict[str, Any]]:
        try:
            if os.path.getsize(self._path(eid)) > MAX_ENTRY_BYTES:
                return None
            with open(self._path(eid), "r", encoding="utf-8") as fh:
                entry = clean_entry(json.load(fh))
        except (OSError, ValueError, RecursionError):
            return None
        return entry if entry is not None and entry["id"] == eid else None

    def _write(self, entry: Dict[str, Any]) -> None:
        os.makedirs(self.entries_dir, exist_ok=True)
        _write_atomic(self._path(entry["id"]), json.dumps(entry, ensure_ascii=False, indent=1, sort_keys=True))

    def _ids(self) -> List[str]:
        try:
            names = os.listdir(self.entries_dir)
        except OSError:
            return []
        return [n[:-5] for n in names if n.endswith(".json") and _ID.match(n[:-5])][:MAX_ENTRIES * 2]

    def entries(self) -> List[Dict[str, Any]]:
        """Every entry, oldest first. Read from disk each time: a shared folder may have brought new ones."""
        with self.lock:
            found = [e for e in (self._read(eid) for eid in self._ids()) if e is not None]
        found.sort(key=lambda e: (e["time"], e["id"]))
        return found

    def count(self) -> int:
        return len(self._ids())

    # ------------------------------------------------------------------
    def add(self, raw: Dict[str, Any]) -> Dict[str, Any]:
        """Add what the user wrote (the id and the time are set here)."""
        entry = clean_entry(dict(raw, id=new_id(), time=time.time()))
        if entry is None:
            raise StoreError("Write something first." if raw.get("kind") in ("comment", "reply")
                             else "this is not a review entry")
        if entry["author"] == NO_NAME:
            raise StoreError("Say who you are: the others see this name with your comments.")
        with self.lock:
            thread = entry.get("thread") or entry.get("target")
            if thread is not None and self._read(thread) is None:
                raise StoreError("This comment is not here any more.", 404)
            self._write(entry)
        return entry

    def delete(self, eid: str) -> List[str]:
        """Delete an entry, and with a comment its replies and states. It does not come back with a
        review that still has it. Returns the ids that are gone."""
        with self.lock:
            entry = self._read(eid) if is_id(eid) else None
            if entry is None:
                raise StoreError("This comment is not here any more.", 404)
            gone = [eid] + [e["id"] for e in self.entries() if eid in (e.get("thread"), e.get("target"))]
            os.makedirs(self.deleted_dir, exist_ok=True)
            for one in gone:
                with open(os.path.join(self.deleted_dir, one), "w", encoding="utf-8"):
                    pass
                os.remove(self._path(one))
            return gone

    def _was_deleted(self, eid: str) -> bool:
        return os.path.exists(os.path.join(self.deleted_dir, eid))

    def merge(self, entries: List[Dict[str, Any]]) -> Dict[str, Any]:
        """Add other people's entries (cleaned ones, see :func:`clean_entries`). Nothing that is here is
        changed or removed. An entry with the id of another one but other content is not trusted to be
        that one: both are kept, the new one under an id made from its content.

        Returns {"added": entries, "known": n, "deleted": n (deleted here before, and left out)}."""
        added, known, deleted = [], 0, 0
        with self.lock:
            for entry in entries:
                here = self._read(entry["id"])
                if here is not None and here != entry:
                    content = json.dumps(entry, ensure_ascii=False, sort_keys=True)
                    entry = dict(entry, id=hashlib.sha256(content.encode("utf-8", "replace")).hexdigest()[:32])
                    here = self._read(entry["id"])
                if here is not None:
                    known += 1
                elif self._was_deleted(entry["id"]):
                    deleted += 1
                else:
                    self._write(entry)
                    added.append(entry)
        return {"added": added, "known": known, "deleted": deleted}
