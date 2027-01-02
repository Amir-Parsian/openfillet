"""Versions of a project's model: multi-level undo and redo, and a history to restore from.

Every change to the model (a copilot turn, a ribbon command, an imported file, a restore) saves
``model.FCStd`` and then records it here as a *version*::

    <project>/history/
        versions.json       the versions, which one is current, the redo stack, turn marks, notes,
                            and other fingerprints of the versions' models
        <hash>.FCStd        the model of one or more versions (identical models share one file)
        <hash>.png          its thumbnail, when one could be rendered

A version's ``hash`` is a fingerprint of the model's content: an FCStd file is a zip archive, and
FreeCAD writes the save time into Document.xml, so the fingerprint leaves that out. The shapes' BREP
files hold the triangulation of a shape once it was shown, so with FreeCAD the fingerprint uses a
geometric signature of the shapes instead (see FreeCADBackend.geometry_signature). Saving a model
that did not change therefore makes no new version, and a restored model shares its file.

FreeCAD does not write a model back as it read it: a rotation comes back from its axis and angle with
another last digit, a sketch with another attacher engine, an element map with other numbers. So a
version that was loaded from its file (by undo, redo or a restore, or when the project is opened
again) is saved with another fingerprint than the document that made it had. The history does not
try to list such differences. When a version is loaded, it looks at what FreeCAD writes then
(:meth:`ModelHistory.reloaded`) and from then on takes both fingerprints for the same model.
Without this, the first save after an undo looked like a change by the user: it became a version
of its own and emptied the redo stack.

Versions form a tree: each one has the version it was made from as its ``parent``. Undo goes to the
parent of the current version and pushes the current one on the redo stack; redo pops it again. A
new change (or a restore) is a new version whose parent is the current one, and it clears the redo
stack; the versions that were undone stay in the list, so they can still be restored from the
history panel. Nothing is lost until the history grows past its limits (a number of versions and a
total size), when the oldest versions are pruned; the current version is never pruned.

Turn marks remember which version was current when a copilot turn started (per conversation and
turn number), so a turn can be undone later even after other changes: see
:meth:`ModelHistory.version_before_turn`.

Nothing here imports FreeCAD.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import threading
import time
import uuid
import zipfile
from typing import Any, Callable, Collection, Dict, List, Optional, Tuple

from .store import StoreError

HISTORY_DIR = "history"
INDEX_FILE = "versions.json"
FORMAT = 1
DEFAULT_MAX_VERSIONS = 100
DEFAULT_MAX_BYTES = 1024 * 1024 * 1024
MAX_LABEL = 300
MAX_NOTES = 20
MAX_MARKS = 2000
MAX_SAME = 1000

# FreeCAD writes these on every save; they are not part of the model
_VOLATILE = re.compile(rb'(<Property name="(?:LastModifiedDate|LastModifiedBy|LastModifiedTime)"[^>]*>\s*<String value=")'
                       rb'[^"]*(")')
# nor the document's label (the project's name; the objects' labels come after "<Objects")
_DOC_LABEL = re.compile(rb'(<Property name="Label" type="App::PropertyString"[^>]*>\s*<String value=")[^"]*(")')
# nor is whether an object or property is "touched" (waiting for a recompute): bit 0 of a status, and
# the Touched attribute of an object. Inspecting a model can touch it without changing anything.
_TOUCHED = re.compile(rb' Touched="1"')
_STATUS = re.compile(rb' status="([0-9]+)"')


def _normalized(document_xml: bytes) -> bytes:
    head, objects, rest = document_xml.partition(b"<Objects")
    data = _DOC_LABEL.sub(rb"\1\2", _VOLATILE.sub(rb"\1\2", head), count=1) + objects + rest
    data = _TOUCHED.sub(b"", data)
    return _STATUS.sub(lambda m: b' status="%d"' % (int(m.group(1)) & ~1) if int(m.group(1)) & ~1 else b"", data)

SOURCES = ("initial", "turn", "command", "import", "restore")


class HistoryError(StoreError):
    """A request the history cannot satisfy (unknown version, nothing to undo...)."""


def public(version: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """A version as the page sees it (without the file's hash)."""
    return None if version is None else {k: v for k, v in version.items() if k != "hash"}


GEOMETRY_FILES = (".brp", ".brep")


def fingerprint(path: str, geometry: Optional[bytes] = None) -> str:
    """A hash of the model in ``path`` that ignores what changes on every save. With ``geometry`` (a
    signature of the shapes), the shapes' BREP files are left out and the signature counts instead."""
    h = hashlib.sha1()
    try:
        with zipfile.ZipFile(path) as z:
            for info in sorted(z.infolist(), key=lambda i: i.filename):
                if geometry is not None and info.filename.lower().endswith(GEOMETRY_FILES):
                    continue
                data = z.read(info)
                if info.filename == "Document.xml":
                    data = _normalized(data)
                h.update(info.filename.encode("utf-8", "replace") + b"\0")
                h.update(hashlib.sha1(data).digest())
            if geometry is not None:
                h.update(b"geometry\0" + hashlib.sha1(geometry).digest())
        return h.hexdigest()
    except (zipfile.BadZipFile, OSError, RuntimeError, ValueError):
        pass
    h = hashlib.sha1()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


_OBJECT = re.compile(rb'<Object type="([^"]*)" name="([^"]*)"')


def _objects(path: str) -> Optional[set]:
    """The objects (type, name) that a model file declares, or None when it is not a FreeCAD file."""
    try:
        with zipfile.ZipFile(path) as z:
            return set(_OBJECT.findall(z.read("Document.xml")))
    except (zipfile.BadZipFile, OSError, KeyError, RuntimeError, ValueError):
        return None


class ModelHistory:
    """The versions of one project's model. Thread-safe; every change is written to disk at once."""

    def __init__(self, project_dir: str, model_file: str = "model.FCStd",
                 keep: Optional[Callable[[], Collection[Tuple[int, str]]]] = None) -> None:
        """``keep`` names versions, as (id, hash), that are never pruned (the approved ones, see review.py)."""
        self.keep = keep
        self.dir = os.path.join(project_dir, HISTORY_DIR)
        self.model_path = os.path.join(project_dir, model_file)
        self.ext = os.path.splitext(model_file)[1] or ".FCStd"
        self.lock = threading.RLock()
        self._data: Optional[Dict[str, Any]] = None

    # ------------------------------------------------------------------
    # storage
    # ------------------------------------------------------------------
    @property
    def index_path(self) -> str:
        return os.path.join(self.dir, INDEX_FILE)

    def blob_path(self, digest: str) -> str:
        return os.path.join(self.dir, digest + self.ext)

    def thumb_path(self, digest: str) -> str:
        return os.path.join(self.dir, digest + ".png")

    def _load(self) -> Dict[str, Any]:
        if self._data is None:
            data: Dict[str, Any] = {}
            try:
                with open(self.index_path, "r", encoding="utf-8") as fh:
                    data = json.load(fh)
            except (OSError, ValueError):
                data = {}
            if not isinstance(data, dict) or data.get("format") != FORMAT:
                data = {}
            data.setdefault("format", FORMAT)
            data.setdefault("next", 1)
            data.setdefault("current", 0)
            data.setdefault("redo", [])
            data.setdefault("versions", [])
            data.setdefault("marks", [])
            data.setdefault("notes", [])
            if not isinstance(data.get("same"), dict):
                data["same"] = {}  # fingerprint -> the hash it stands for (see reloaded)
            # versions whose file went missing cannot be restored: forget them
            data["versions"] = [v for v in data["versions"] if os.path.isfile(self.blob_path(v.get("hash", "")))]
            ids = {v["id"] for v in data["versions"]}
            if data["current"] not in ids:
                data["current"] = data["versions"][-1]["id"] if data["versions"] else 0
            data["redo"] = [i for i in data["redo"] if i in ids]
            self._data = data
        return self._data

    def _save(self) -> None:
        os.makedirs(self.dir, exist_ok=True)
        tmp = "%s.%s.tmp" % (self.index_path, uuid.uuid4().hex[:6])
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(self._data, fh, ensure_ascii=False, indent=1)
        os.replace(tmp, self.index_path)

    # ------------------------------------------------------------------
    # reading
    # ------------------------------------------------------------------
    def empty(self) -> bool:
        with self.lock:
            return not self._load()["versions"]

    def get(self, vid: Any) -> Dict[str, Any]:
        with self.lock:
            v = self._find(vid)
            if v is None:
                raise HistoryError("no version %s" % vid, 404)
            return dict(v)

    def _find(self, vid: Any) -> Optional[Dict[str, Any]]:
        try:
            vid = int(vid)
        except (TypeError, ValueError):
            return None
        for v in self._load()["versions"]:
            if v["id"] == vid:
                return v
        return None

    def current(self) -> Optional[Dict[str, Any]]:
        with self.lock:
            v = self._find(self._load()["current"])
            return dict(v) if v is not None else None

    def can_undo(self) -> bool:
        with self.lock:
            cur = self._find(self._load()["current"])
            return cur is not None and self._find(cur.get("parent")) is not None

    def can_redo(self) -> bool:
        with self.lock:
            return bool(self._load()["redo"])

    def summary(self) -> Dict[str, Any]:
        """Undo and redo state for the page's buttons."""
        with self.lock:
            data = self._load()
            cur = self._find(data["current"])
            redo = self._find(data["redo"][-1]) if data["redo"] else None
            return {
                "current": data["current"],
                "count": len(data["versions"]),
                "can_undo": self.can_undo(),
                "can_redo": redo is not None,
                "undo_label": cur["label"] if cur is not None and self.can_undo() else "",
                "redo_label": redo["label"] if redo is not None else "",
            }

    def listing(self) -> Dict[str, Any]:
        """Every version, newest first, as the history panel shows them."""
        with self.lock:
            data = self._load()
            redo = set(data["redo"])
            line = set()  # the current version and its ancestors: what undo walks back through
            v = self._find(data["current"])
            while v is not None and v["id"] not in line:
                line.add(v["id"])
                v = self._find(v.get("parent"))
            out = []
            for v in reversed(data["versions"]):
                item = {k: v.get(k) for k in ("id", "time", "source", "label", "parent", "size", "conversation",
                                              "turn", "restored_from")}
                item["thumbnail"] = os.path.isfile(self.thumb_path(v["hash"]))
                item["current"] = v["id"] == data["current"]
                item["undone"] = v["id"] in redo
                item["on_line"] = v["id"] in line
                out.append(item)
            result = self.summary()
            result["versions"] = out
            return result

    # ------------------------------------------------------------------
    # one model, several fingerprints
    # ------------------------------------------------------------------
    def _same(self, digest: str) -> str:
        """The fingerprint that stands for ``digest`` and every other fingerprint of the same model."""
        return self._load()["same"].get(digest, digest)

    def _digest(self, geometry: Optional[Callable[[], Optional[bytes]]]) -> str:
        return self._same(fingerprint(self.model_path, geometry() if geometry is not None else None))

    def holds_current(self, geometry: Optional[Callable[[], Optional[bytes]]] = None) -> bool:
        """Whether the model file is the current version (``geometry`` as for :meth:`record`)."""
        with self.lock:
            cur = self._find(self._load()["current"])
            return (cur is not None and os.path.isfile(self.model_path)
                    and self._digest(geometry) == self._same(cur["hash"]))

    def reloaded(self, vid: Any, save_copy: Callable[[str], Any],
                 geometry: Optional[Callable[[], Optional[bytes]]] = None) -> None:
        """The open document was just loaded from the file of version ``vid``. FreeCAD does not write a
        model back as it read it, so look at what it writes now (``save_copy(path)`` saves the document
        to ``path``): that fingerprint is one of this version's model from now on. Unless an object of
        the version is missing there: this FreeCAD could not load the whole model, and its next save
        is a change."""
        with self.lock:
            data = self._load()
            v = self._find(vid)
            if v is None:
                return
            os.makedirs(self.dir, exist_ok=True)
            tmp = os.path.join(self.dir, "reloaded.%s%s" % (uuid.uuid4().hex[:6], self.ext))
            try:
                save_copy(tmp)
                other = self._same(fingerprint(tmp, geometry() if geometry is not None else None))
                before, after = _objects(self.blob_path(v["hash"])), _objects(tmp)
            finally:
                try:
                    os.remove(tmp)
                except OSError:
                    pass
            keep = self._same(v["hash"])
            if other == keep or (before is not None and after is not None and not before <= after):
                return
            same = data["same"]
            for k, target in same.items():  # what the other one stood for goes with it
                if target == other:
                    same[k] = keep
            same[other] = keep
            for k in list(same)[:-MAX_SAME]:
                del same[k]
            self._save()

    # ------------------------------------------------------------------
    # recording
    # ------------------------------------------------------------------
    def record(self, source: str, label: str, thumbnail: Optional[Callable[[], Optional[bytes]]] = None,
               force: bool = False, limits: Optional[Dict[str, int]] = None,
               geometry: Optional[Callable[[], Optional[bytes]]] = None, **extra: Any) -> Optional[Dict[str, Any]]:
        """Record the model file as it is now as a new version made by ``source`` (see SOURCES).

        Returns the new version, or None when the model is the same as the current version (unless
        ``force``). ``thumbnail`` renders a PNG of the model (called only for a model not seen before).
        ``geometry`` returns a signature of the shapes for the fingerprint (see :func:`fingerprint`).
        ``extra`` is kept with the version (conversation, turn, note, restored_from...).
        """
        with self.lock:
            data = self._load()
            if not os.path.isfile(self.model_path):
                return None
            digest = self._digest(geometry)
            cur = self._find(data["current"])
            if cur is not None and self._same(cur["hash"]) == digest and not force:
                return None
            os.makedirs(self.dir, exist_ok=True)
            blob = self.blob_path(digest)
            if not os.path.isfile(blob):
                tmp = "%s.%s.tmp" % (blob, uuid.uuid4().hex[:6])
                shutil.copyfile(self.model_path, tmp)
                os.replace(tmp, blob)
            thumb = self.thumb_path(digest)
            if thumbnail is not None and not os.path.isfile(thumb):
                try:
                    png = thumbnail()
                except Exception:
                    png = None
                if png:
                    with open(thumb + ".tmp", "wb") as fh:
                        fh.write(png)
                    os.replace(thumb + ".tmp", thumb)
            version = {
                "id": int(data["next"]),
                "time": time.time(),
                "source": source,
                "label": " ".join(str(label or "").split())[:MAX_LABEL],
                "hash": digest,
                "size": os.path.getsize(blob),
                "parent": cur["id"] if cur is not None else 0,
            }
            for k, v in extra.items():
                if v is not None:
                    version[k] = v
            data["next"] = version["id"] + 1
            data["versions"].append(version)
            data["current"] = version["id"]
            data["redo"] = []
            self._prune(limits or {})
            self._save()
            return dict(version)

    def _prune(self, limits: Dict[str, int]) -> None:
        data = self._data
        assert data is not None
        max_versions = max(2, int(limits.get("max_versions") or DEFAULT_MAX_VERSIONS))
        max_bytes = max(1, int(limits.get("max_bytes") or DEFAULT_MAX_BYTES))

        def total() -> int:
            return sum(v["size"] for v in {v["hash"]: v for v in data["versions"]}.values())

        protected: Any = None
        while len(data["versions"]) > 1 and (len(data["versions"]) > max_versions or total() > max_bytes):
            if protected is None:
                protected = set(self.keep()) if self.keep is not None else set()
            oldest = next((v for v in data["versions"] if v["id"] != data["current"]
                           and (v["id"], v["hash"]) not in protected), None)
            if oldest is None:
                break
            data["versions"].remove(oldest)
        ids = {v["id"] for v in data["versions"]}
        data["redo"] = [i for i in data["redo"] if i in ids]
        data["marks"] = [m for m in data["marks"] if m.get("before") in ids][-MAX_MARKS:]
        kept = {self._same(v["hash"]) for v in data["versions"]}
        data["same"] = {k: target for k, target in data["same"].items() if target in kept}
        used = {v["hash"] for v in data["versions"]}
        for name in os.listdir(self.dir):
            stem, ext = os.path.splitext(name)
            if ext in (self.ext, ".png") and len(stem) == 40 and stem not in used:
                try:
                    os.remove(os.path.join(self.dir, name))
                except OSError:
                    pass

    # ------------------------------------------------------------------
    # moving between versions
    # ------------------------------------------------------------------
    def undo_target(self) -> Dict[str, Any]:
        with self.lock:
            cur = self._find(self._load()["current"])
            parent = self._find(cur.get("parent")) if cur is not None else None
            if parent is None:
                raise HistoryError("Nothing to undo.", 409)
            return dict(parent)

    def redo_target(self) -> Dict[str, Any]:
        with self.lock:
            data = self._load()
            target = self._find(data["redo"][-1]) if data["redo"] else None
            if target is None:
                raise HistoryError("Nothing to redo.", 409)
            return dict(target)

    def moved(self, vid: int, how: str) -> None:
        """The model file now holds version ``vid``, reached by ``how`` ("undo" or "redo")."""
        with self.lock:
            data = self._load()
            if how == "undo":
                data["redo"].append(data["current"])
            elif how == "redo" and data["redo"] and data["redo"][-1] == vid:
                data["redo"].pop()
            data["current"] = int(vid)
            self._save()

    def write_model(self, vid: Any) -> Dict[str, Any]:
        """Copy a version's file over the model file (the document must be closed). Returns the version."""
        with self.lock:
            v = self._find(vid)
            if v is None:
                raise HistoryError("no version %s" % vid, 404)
            tmp = "%s.%s.tmp" % (self.model_path, uuid.uuid4().hex[:6])
            shutil.copyfile(self.blob_path(v["hash"]), tmp)
            os.replace(tmp, self.model_path)
            return dict(v)

    # ------------------------------------------------------------------
    # turns
    # ------------------------------------------------------------------
    def mark_turn(self, conversation: str, turn: int, before: int) -> None:
        """Remember that version ``before`` was current when turn ``turn`` of ``conversation`` started."""
        with self.lock:
            data = self._load()
            data["marks"] = [m for m in data["marks"]
                             if not (m.get("conversation") == conversation and m.get("turn") == turn)]
            data["marks"].append({"conversation": conversation, "turn": int(turn), "before": int(before)})
            del data["marks"][:-MAX_MARKS]
            self._save()

    def version_before_turn(self, conversation: str, turn: int) -> Optional[Dict[str, Any]]:
        """The version that was current when the turn started (None if unknown or pruned)."""
        with self.lock:
            for m in reversed(self._load()["marks"]):
                if m.get("conversation") == conversation and m.get("turn") == int(turn):
                    v = self._find(m.get("before"))
                    return dict(v) if v is not None else None
            return None

    def forget_conversation(self, conversation: str) -> None:
        with self.lock:
            data = self._load()
            data["marks"] = [m for m in data["marks"] if m.get("conversation") != conversation]
            self._save()

    # ------------------------------------------------------------------
    # notes for the copilot: model changes it did not make, told once in its next turn
    # ------------------------------------------------------------------
    def add_note(self, text: str) -> None:
        with self.lock:
            data = self._load()
            data["notes"].append(" ".join(text.split())[:MAX_LABEL + 100])
            del data["notes"][:-MAX_NOTES]
            self._save()

    def take_notes(self) -> List[str]:
        with self.lock:
            data = self._load()
            notes = list(data["notes"])
            if notes:
                data["notes"] = []
                self._save()
            return notes
