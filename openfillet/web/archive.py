"""A whole project in one file: export a project as an ``.ofproj`` archive, import one as a new project.

An archive is a zip file with the project folder's content (see :mod:`openfillet.web.store`) and a
manifest::

    openfillet-project.json   {"format": 1, "app": "openfillet", "version", "exported", "name", "history", ...}
    project.json              name, description, files' metadata
    model.FCStd               the model
    conversation.json, conversations.json, conversations/, branches/, images/, attachments/
    files/                    uploaded and exported files
    history/                  the versions of the model (left out with ``include_history=False``)
    usage.json                tokens and cost
    review/                   comments on the versions and approvals, with the names people gave

What a project folder also holds is left out: the lock of the program that has it open, FreeCAD's
backups of the model (``model.*.FCBak``), damaged models that were set aside, temporary files and
anything hidden.

Importing makes a new project with a new id, so an archive can be imported next to the project it
came from (a project with the same name gets " (2)" added). Only the names above are read from an
archive; entries outside them, hidden ones, and paths that try to leave the project folder are
skipped. The total size is limited, so a damaged or hostile archive cannot fill the disk.

Nothing here imports FreeCAD.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import time
import uuid
import zipfile
import zlib
from typing import Any, Callable, Dict, List, Optional, Tuple

from .. import __version__
from .review_store import REVIEW_DIR
from .store import (
    CONVERSATION_FILE,
    FILES_DIR,
    MODEL_FILE,
    PROJECT_FILE,
    Project,
    ProjectStore,
    StoreError,
    _write_atomic,
    check_fcstd,
    clean_text,
)

EXTENSION = ".ofproj"
MANIFEST = "openfillet-project.json"
FORMAT = 1
APP = "openfillet"

HISTORY_DIR = "history"  # web/history.py
# the project folder's own files and folders, as web/store.py, conversations.py, history.py,
# attachments.py and the usage ledger write them
TOP_FILES = (PROJECT_FILE, MODEL_FILE, CONVERSATION_FILE, "conversations.json", "usage.json")
TOP_DIRS = (FILES_DIR, "images", "branches", "conversations", "attachments", HISTORY_DIR, REVIEW_DIR)

MAX_ENTRIES = 50000
MAX_UNPACKED = 8 * 1024 * 1024 * 1024  # bytes, all entries together
_CHUNK = 1024 * 1024
# already compressed: stored as they are
_STORED = {".fcstd", ".png", ".jpg", ".jpeg", ".webp", ".gif", ".3mf", ".zip", ".gz", ".bgcode", ".ofproj"}
_BAD_PART = re.compile(r'[\x00-\x1f\x7f<>:"\\|?*]')
_IMPORT_TMP = ".import-"


class ArchiveError(StoreError):
    """The file is not a project archive this version can import (or the project cannot be exported)."""


def archive_name(project: Project) -> str:
    """A file name for a project's archive: its name, without characters file systems refuse."""
    stem = _BAD_PART.sub("", project.name.replace("/", " ")).strip().strip(".")
    stem = re.sub(r"\s+", " ", stem)[:80].strip()
    return (stem or "project") + EXTENSION


def _wanted(rel: str, include_history: bool) -> bool:
    """Whether a path in a project folder (``/`` separated) belongs in its archive."""
    parts = rel.split("/")
    if any(p.startswith(".") or p.endswith(".tmp") for p in parts):
        return False
    if len(parts) == 1:
        return parts[0] in TOP_FILES
    if parts[0] == HISTORY_DIR and not include_history:
        return False
    return parts[0] in TOP_DIRS


def project_entries(store: ProjectStore, pid: str, include_history: bool = True) -> List[Tuple[str, str]]:
    """(name in the archive, path on disk) of what an archive of the project holds."""
    root = store.project_dir(pid)
    out = []
    for folder, dirs, names in os.walk(root):
        dirs.sort()
        for n in sorted(names):
            full = os.path.join(folder, n)
            rel = os.path.relpath(full, root).replace(os.sep, "/")
            if _wanted(rel, include_history) and os.path.isfile(full) and not os.path.islink(full):
                out.append((rel, full))
    return out


def export_project(store: ProjectStore, pid: str, path: str, include_history: bool = True) -> Dict[str, Any]:
    """Write project ``pid`` to the archive ``path`` (replaced if it exists, only once it is complete).

    The caller makes sure nothing changes the project meanwhile (no turn or command is running).
    Returns {"path", "name", "files", "bytes", "history"}."""
    project = store.get(pid)
    entries = project_entries(store, pid, include_history)
    manifest = {
        "format": FORMAT,
        "app": APP,
        "version": __version__,
        "exported": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "name": project.name,
        "history": bool(include_history),
        "entries": len(entries),
    }
    path = os.path.abspath(path)
    folder = os.path.dirname(path)
    if folder:
        os.makedirs(folder, exist_ok=True)
    tmp = "%s.%s.tmp" % (path, uuid.uuid4().hex[:6])
    total = 0
    try:
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, allowZip64=True) as zf:
            zf.writestr(MANIFEST, json.dumps(manifest, ensure_ascii=False, indent=1))
            for rel, full in entries:
                ext = os.path.splitext(rel)[1].lower()
                try:
                    zf.write(full, rel, zipfile.ZIP_STORED if ext in _STORED else zipfile.ZIP_DEFLATED)
                except FileNotFoundError:  # removed meanwhile (e.g. an old version pruned)
                    continue
                total += os.path.getsize(full) if os.path.exists(full) else 0
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
    return {"path": path, "name": project.name, "files": len(entries), "bytes": total,
            "history": bool(include_history)}


# ----------------------------------------------------------------------
# import
# ----------------------------------------------------------------------

def _entry_path(name: str) -> Optional[List[str]]:
    """The parts of an archive entry's path if it is one to import, else None (skipped)."""
    if not name or name.endswith("/") or name == MANIFEST:
        return None
    if "\\" in name or name.startswith("/"):
        return None
    parts = name.split("/")
    if any(p in ("", ".", "..") or p.startswith(".") or p.endswith(".tmp") or _BAD_PART.search(p)
           or len(p) > 255 for p in parts):
        return None
    if len(parts) == 1:
        return parts if parts[0] in TOP_FILES else None
    return parts if parts[0] in TOP_DIRS else None


def read_manifest(zf: zipfile.ZipFile) -> Dict[str, Any]:
    try:
        raw = zf.read(MANIFEST)
    except KeyError:
        raise ArchiveError("This file is not an OpenFillet project (it has no %s)." % MANIFEST, 415)
    try:
        data = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise ArchiveError("This project archive is damaged (its %s cannot be read)." % MANIFEST)
    if not isinstance(data, dict) or data.get("app") != APP or not isinstance(data.get("format"), int):
        raise ArchiveError("This file is not an OpenFillet project.", 415)
    if data["format"] > FORMAT:
        raise ArchiveError("This project was exported by a newer OpenFillet (%s). Update OpenFillet to import it."
                           % (clean_text(data.get("version"), 40) or "a later format"))
    return data


def _project_from(zf: zipfile.ZipFile) -> Project:
    try:
        data = json.loads(zf.read(PROJECT_FILE).decode("utf-8"))
    except KeyError:
        raise ArchiveError("This project archive is incomplete (it has no %s)." % PROJECT_FILE)
    except (ValueError, UnicodeDecodeError):
        raise ArchiveError("This project archive is damaged (its %s cannot be read)." % PROJECT_FILE)
    if not isinstance(data, dict):
        raise ArchiveError("This project archive is damaged (its %s is not a project)." % PROJECT_FILE)
    files = data.get("files")
    files = {str(k): v for k, v in files.items() if isinstance(v, dict)} if isinstance(files, dict) else {}

    def num(key: str) -> float:
        try:
            return float(data.get(key) or 0)
        except (TypeError, ValueError):
            return 0.0

    return Project(
        id="",
        name=clean_text(" ".join(str(data.get("name") or "").split()), 120) or "Imported project",
        description=clean_text(data.get("description"), 2000),
        profile=str(data.get("profile") or "") if isinstance(data.get("profile"), str) else "",
        created=num("created"),
        updated=num("updated"),
        primary_file=str(data.get("primary_file") or "") if isinstance(data.get("primary_file"), str) else "",
        files=files,
        demo=str(data.get("demo") or "") if isinstance(data.get("demo"), str) else "",
    )


def _unique_project_name(store: ProjectStore, name: str) -> str:
    taken = {p.name.casefold() for p in store.list()}
    if name.casefold() not in taken:
        return name
    i = 2
    while ("%s (%d)" % (name, i)).casefold() in taken:
        i += 1
    return "%s (%d)" % (name, i)


def _clean_stale(root: str) -> None:
    """Remove what an import that was stopped half way left behind (older than a day)."""
    try:
        names = os.listdir(root)
    except OSError:
        return
    for n in names:
        full = os.path.join(root, n)
        if n.startswith(_IMPORT_TMP) and os.path.isdir(full):
            try:
                if time.time() - os.path.getmtime(full) > 86400:
                    shutil.rmtree(full, ignore_errors=True)
            except OSError:
                pass


def import_project(store: ProjectStore, path: str, name: str = "",
                   check_model: Optional[Callable[[str], Any]] = check_fcstd,
                   max_unpacked: int = MAX_UNPACKED) -> Tuple[Project, List[str]]:
    """Make a new project from the archive ``path``. ``name`` replaces the archived project's name.
    ``check_model`` checks the model file (raising ValueError if it is damaged); None skips the check.

    Returns (the new project, notes for the user)."""
    notes: List[str] = []
    try:
        zf = zipfile.ZipFile(path)
    except (zipfile.BadZipFile, OSError, ValueError) as exc:
        if isinstance(exc, FileNotFoundError):
            raise ArchiveError("No such file: %s" % path, 404)
        raise ArchiveError("This file is not an OpenFillet project archive (%s files are zip archives)." % EXTENSION, 415)
    with zf:
        manifest = read_manifest(zf)
        project = _project_from(zf)
        infos = zf.infolist()
        if len(infos) > MAX_ENTRIES:
            raise ArchiveError("This project archive has %d entries, more than the %d an import takes."
                               % (len(infos), MAX_ENTRIES), 413)
        chosen = []
        skipped = 0
        for info in infos:
            parts = _entry_path(info.filename)
            if parts is None:
                if not info.filename.endswith("/") and info.filename != MANIFEST:
                    skipped += 1
                continue
            chosen.append((info, parts))
        declared = sum(info.file_size for info, _ in chosen)
        if declared > max_unpacked:
            raise ArchiveError("This project is %.1f GB unpacked, more than the %.1f GB an import takes."
                               % (declared / 1e9, max_unpacked / 1e9), 413)

        store_root = store.root
        _clean_stale(store_root)
        tmp = os.path.join(store_root, _IMPORT_TMP + uuid.uuid4().hex)
        os.makedirs(tmp)
        try:
            written = 0
            for info, parts in chosen:
                target = os.path.join(tmp, *parts)
                os.makedirs(os.path.dirname(target), exist_ok=True)
                try:
                    with zf.open(info) as src, open(target, "wb") as dst:
                        while True:
                            chunk = src.read(_CHUNK)
                            if not chunk:
                                break
                            written += len(chunk)
                            if written > max_unpacked:  # the sizes in the archive's directory were wrong
                                raise ArchiveError("This project is larger unpacked than the %.1f GB an import takes."
                                                   % (max_unpacked / 1e9), 413)
                            dst.write(chunk)
                except (zipfile.BadZipFile, EOFError, zlib.error, ValueError) as exc:  # CRC, truncated, ...
                    raise ArchiveError("This project archive is damaged (%s cannot be read: %s)."
                                       % (info.filename, exc or type(exc).__name__))
                except (NotImplementedError, RuntimeError) as exc:  # another compression method, a password
                    raise ArchiveError("%s in this archive cannot be read (%s)." % (info.filename, exc), 415)
            model = os.path.join(tmp, MODEL_FILE)
            if check_model is not None and os.path.isfile(model):
                try:
                    check_model(model)
                except ValueError as exc:
                    raise ArchiveError("The project's model in this archive cannot be used: %s" % exc)
            os.makedirs(os.path.join(tmp, FILES_DIR), exist_ok=True)

            # files the metadata names but the archive does not have are forgotten
            project.files = {k: v for k, v in project.files.items()
                             if os.path.isfile(os.path.join(tmp, FILES_DIR, *k.split("/")))
                             and _entry_path(FILES_DIR + "/" + k) is not None}
            if project.primary_file not in project.files:
                project.primary_file = ""
            if not manifest.get("history", True):
                notes.append("The archive has no version history: the project starts with the model as its first version.")
            if skipped:
                notes.append("%d entr%s of the archive %s not part of a project and %s skipped."
                             % (skipped, "y" if skipped == 1 else "ies", "is" if skipped == 1 else "are",
                                "was" if skipped == 1 else "were"))
            with store._lock:
                project.name = _unique_project_name(store, clean_text(name, 120) or project.name)
                pid = uuid.uuid4().hex[:12]
                while os.path.exists(os.path.join(store_root, pid)):
                    pid = uuid.uuid4().hex[:12]
                project.id = pid
                now = time.time()
                project.created = project.created or now
                project.updated = now
                _write_atomic(os.path.join(tmp, PROJECT_FILE), json.dumps(project.to_dict(), ensure_ascii=False, indent=1))
                os.rename(tmp, os.path.join(store_root, pid))
        finally:
            if os.path.isdir(tmp):
                shutil.rmtree(tmp, ignore_errors=True)
    return project, notes
