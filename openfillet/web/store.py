"""Projects on disk.

Each project is a folder::

    <data dir>/<project id>/
        project.json        name, description, model profile, file metadata
        model.FCStd         the working FreeCAD document, saved after every change
        model.*.FCBak       FreeCAD's backups of it (made on every save, by its preferences)
        conversation.json   chat history (openfillet.agent.session format), images as files
        images/             screenshots and other images of the conversation (web/conversation.py)
        branches/           conversations replaced by a retry or an edited message
        files/              uploaded files, plus files the copilot exported

Nothing here imports FreeCAD, so the store can be tested with plain Python.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import threading
import time
import unicodedata
import uuid
import zipfile
from dataclasses import asdict, dataclass, field, fields
from typing import Any, BinaryIO, Callable, Dict, List, Optional

from ..drawing2d import DRAWING_FORMATS
from .conversation import BRANCHES_DIR, IMAGE_NAME, IMAGES_DIR, externalize_images, internalize_images, write_image
from ..tools.io_tools import CAD_FORMATS, MESH_FORMATS

PROJECT_FILE = "project.json"
MODEL_FILE = "model.FCStd"
CONVERSATION_FILE = "conversation.json"
FILES_DIR = "files"

FREECAD_FORMATS = {".fcstd"}
UPLOAD_EXTENSIONS = sorted(CAD_FORMATS | MESH_FORMATS | FREECAD_FORMATS | DRAWING_FORMATS)
# Kinds of model files: the first one imported becomes the project's primary file (the download
# default). 2D drawings are imported as sketches and never become the primary file.
MODEL_KINDS = ("freecad", "cad", "mesh")
# PDF drawing sheets written by export_drawing: listed and downloaded, never imported. (Its DXF and
# SVG sheets are 2D files like any other.)
SHEET_FORMATS = {".pdf"}
PRINT_FORMATS = {".gcode", ".bgcode", ".gco", ".nc", ".ngc", ".tap", ".cnc"}  # G-code (slicing, CNC): downloaded, never imported

_ID = re.compile(r"^[0-9a-f]{12}$")
# FreeCAD's backups of model.FCStd: model.<time>.FCBak, model.FCBak, model1.FCBak or model.FCStd1, by its preferences
_MODEL_BACKUP = re.compile(r"^model(\.[^.]+|\d*)\.fcbak$|^model\.fcstd\d+$", re.IGNORECASE)
_BAD_CHARS = re.compile(r'[\x00-\x1f\x7f<>:"/\\|?*]')
_CHUNK = 1024 * 1024


class StoreError(Exception):
    """A request the store cannot satisfy; ``status`` is the matching HTTP status."""

    status = 400

    def __init__(self, message: str, status: Optional[int] = None) -> None:
        super().__init__(message)
        if status is not None:
            self.status = status


class NotFound(StoreError):
    status = 404


@dataclass
class Project:
    id: str
    name: str
    description: str = ""
    profile: str = ""  # provider profile id; "" uses the settings' active profile
    created: float = 0.0
    updated: float = 0.0
    # The first imported 3D model file: its name and format are the download defaults.
    primary_file: str = ""
    # name (relative to files/) -> {"source": "upload", "added": time, "imported": bool}
    files: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    # the recorded demo this project was made from (web/demos.py); "" for the user's own projects
    demo: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "Project":
        known = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in data.items() if k in known})


def file_kind(name: str) -> str:
    ext = os.path.splitext(name)[1].lower()
    if ext in PRINT_FORMATS or name.lower().endswith(".gcode.3mf"):
        return "print"
    if ext in FREECAD_FORMATS:
        return "freecad"
    if ext in CAD_FORMATS:
        return "cad"
    if ext in MESH_FORMATS:
        return "mesh"
    if ext in DRAWING_FORMATS:
        return "2d"
    if ext in SHEET_FORMATS:
        return "drawing"
    return "other"


def safe_filename(name: str) -> str:
    """A plain file name from an uploaded name: no folders, control or reserved characters."""
    name = unicodedata.normalize("NFC", name or "").replace("\\", "/").rsplit("/", 1)[-1]
    name = _BAD_CHARS.sub("_", name).strip().lstrip(".").strip()
    if not name:
        raise StoreError("the file needs a name")
    stem, ext = os.path.splitext(name)
    if len(name) > 120:
        name = stem[: 120 - len(ext)].rstrip() + ext
    return name


class ProjectStore:
    def __init__(self, root: str) -> None:
        self.root = os.path.abspath(root)
        os.makedirs(self.root, exist_ok=True)
        self._lock = threading.RLock()

    # ------------------------------------------------------------------
    # paths
    # ------------------------------------------------------------------
    def project_dir(self, pid: str) -> str:
        if not _ID.match(pid or ""):
            raise NotFound("no project %r" % pid)
        return os.path.join(self.root, pid)

    def files_dir(self, pid: str) -> str:
        return os.path.join(self.project_dir(pid), FILES_DIR)

    def model_path(self, pid: str) -> str:
        return os.path.join(self.project_dir(pid), MODEL_FILE)

    def conversation_path(self, pid: str) -> str:
        return os.path.join(self.project_dir(pid), CONVERSATION_FILE)

    # ------------------------------------------------------------------
    # projects
    # ------------------------------------------------------------------
    def list(self) -> List[Project]:
        out = []
        for pid in os.listdir(self.root):
            if _ID.match(pid) and os.path.isfile(os.path.join(self.root, pid, PROJECT_FILE)):
                try:
                    out.append(self.get(pid))
                except (StoreError, OSError, ValueError):
                    continue
        out.sort(key=lambda p: p.updated, reverse=True)
        return out

    def get(self, pid: str) -> Project:
        path = os.path.join(self.project_dir(pid), PROJECT_FILE)
        if not os.path.isfile(path):
            raise NotFound("no project %r" % pid)
        with open(path, "r", encoding="utf-8") as fh:
            return Project.from_dict(json.load(fh))

    def create(self, name: str, description: str = "", profile: str = "") -> Project:
        name = clean_text(name, 120)
        if not name:
            raise StoreError("the project needs a name")
        now = time.time()
        with self._lock:
            pid = uuid.uuid4().hex[:12]
            while os.path.exists(os.path.join(self.root, pid)):
                pid = uuid.uuid4().hex[:12]
            project = Project(pid, name, clean_text(description, 2000), profile, now, now)
            os.makedirs(self.files_dir(pid))
            self._write(project)
        return project

    def update(self, pid: str, change: Callable[[Project], None]) -> Project:
        """Load, change and save a project atomically (other threads may update it too)."""
        with self._lock:
            project = self.get(pid)
            change(project)
            project.updated = time.time()
            self._write(project)
            return project

    def delete(self, pid: str) -> None:
        with self._lock:
            path = self.project_dir(pid)
            if not os.path.isdir(path):
                raise NotFound("no project %r" % pid)
            shutil.rmtree(path)

    def _write(self, project: Project) -> None:
        _write_atomic(os.path.join(self.project_dir(project.id), PROJECT_FILE),
                      json.dumps(project.to_dict(), ensure_ascii=False, indent=1))

    # ------------------------------------------------------------------
    # files
    # ------------------------------------------------------------------
    def list_files(self, pid: str) -> List[Dict[str, Any]]:
        project = self.get(pid)
        root = self.files_dir(pid)
        out = []
        for folder, dirs, names in os.walk(root):
            dirs[:] = sorted(d for d in dirs if not d.startswith("."))
            for n in names:
                if n.startswith("."):
                    continue
                full = os.path.join(folder, n)
                rel = os.path.relpath(full, root).replace(os.sep, "/")
                try:
                    st = os.stat(full)
                except OSError:
                    continue
                meta = project.files.get(rel, {})
                out.append({
                    "name": rel,
                    "size": st.st_size,
                    "modified": st.st_mtime,
                    "kind": file_kind(rel),
                    "source": meta.get("source", "copilot"),
                    "imported": bool(meta.get("imported")),
                })
        out.sort(key=lambda f: (f["modified"], f["name"]))
        return out

    def add_file(self, pid: str, filename: str, stream: BinaryIO, length: int) -> str:
        """Store an upload of ``length`` bytes. Returns the stored name (made unique if needed)."""
        self.get(pid)
        name = safe_filename(filename)
        ext = os.path.splitext(name)[1].lower()
        if ext not in UPLOAD_EXTENSIONS:
            raise StoreError("%s files are not supported. Upload one of: %s"
                             % (ext or "extension-less", ", ".join(UPLOAD_EXTENSIONS)), 415)
        root = self.files_dir(pid)
        os.makedirs(root, exist_ok=True)
        tmp = os.path.join(root, ".upload-%s" % uuid.uuid4().hex)
        try:
            remaining = length
            with open(tmp, "wb") as fh:
                while remaining > 0:
                    chunk = stream.read(min(_CHUNK, remaining))
                    if not chunk:
                        raise StoreError("the upload was interrupted")
                    fh.write(chunk)
                    remaining -= len(chunk)
            with self._lock:
                final = _unique_name(root, name)
                os.replace(tmp, os.path.join(root, final))

                def record(p: Project) -> None:
                    p.files[final] = {"source": "upload", "added": time.time(), "imported": False}

                self.update(pid, record)
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)
        return final

    def file_path(self, pid: str, name: str) -> str:
        """Absolute path of an existing project file; refuses anything outside files/."""
        root = os.path.realpath(self.files_dir(pid))
        rel = (name or "").replace("\\", "/")
        parts = [p for p in rel.split("/") if p not in ("", ".")]
        if not parts or any(p == ".." or p.startswith(".") for p in parts):
            raise NotFound("no file %r" % name)
        path = os.path.realpath(os.path.join(root, *parts))
        if os.path.commonpath([root, path]) != root or not os.path.isfile(path):
            raise NotFound("no file %r" % name)
        return path

    def delete_file(self, pid: str, name: str) -> None:
        path = self.file_path(pid, name)
        rel = os.path.relpath(path, os.path.realpath(self.files_dir(pid))).replace(os.sep, "/")
        os.remove(path)

        def forget(p: Project) -> None:
            p.files.pop(rel, None)
            if p.primary_file == rel:
                p.primary_file = ""

        self.update(pid, forget)

    # ------------------------------------------------------------------
    # the model's backups (a damaged model.FCStd is replaced by the newest good one)
    # ------------------------------------------------------------------
    def model_backups(self, pid: str) -> List[str]:
        """FreeCAD's backups of the project's model, newest first."""
        folder = self.project_dir(pid)
        found = [os.path.join(folder, n) for n in os.listdir(folder) if _MODEL_BACKUP.match(n)]
        found = [p for p in found if os.path.isfile(p)]
        found.sort(key=lambda p: (os.path.getmtime(p), p), reverse=True)
        return found

    def set_model_aside(self, pid: str, path: str) -> str:
        """Rename a model file that cannot be opened (the model or a backup) so that nothing reuses or
        deletes it: model.FCStd becomes model.damaged-<time>.FCStd, a backup <name>.damaged."""
        folder = self.project_dir(pid)
        if os.path.abspath(path) == os.path.abspath(self.model_path(pid)):
            stem, ext = os.path.splitext(MODEL_FILE)
            name = "%s.damaged-%s%s" % (stem, time.strftime("%Y%m%d-%H%M%S"), ext)
        else:
            name = os.path.basename(path) + ".damaged"
        name = _unique_name(folder, name)
        target = os.path.join(folder, name)
        os.rename(path, target)
        return target

    def restore_model(self, pid: str, backup: str) -> None:
        """Copy a backup to model.FCStd (which must have been set aside), keeping the backup."""
        path = self.model_path(pid)
        tmp = "%s.%s.tmp" % (path, uuid.uuid4().hex[:6])
        try:
            shutil.copyfile(backup, tmp)
            os.replace(tmp, path)
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)

    # ------------------------------------------------------------------
    # conversation
    # ------------------------------------------------------------------
    def load_conversation(self, pid: str, image_refs: bool = False) -> Optional[str]:
        """The saved conversation, with its images' data (``image_refs``: only references to the
        image files, which is all the transcript needs)."""
        path = self.conversation_path(pid)
        if not os.path.isfile(path):
            return None
        with open(path, "r", encoding="utf-8") as fh:
            text = fh.read()
        return internalize_images(text, self.images_dir(pid), refs=image_refs)

    def save_conversation(self, pid: str, text: Optional[str]) -> None:
        path = self.conversation_path(pid)
        if text is None:
            if os.path.exists(path):
                os.remove(path)
            return
        _write_atomic(path, externalize_images(text, self.images_dir(pid)))

    def images_dir(self, pid: str) -> str:
        return os.path.join(self.project_dir(pid), IMAGES_DIR)

    def save_image(self, pid: str, data: str, media_type: str = "image/png") -> str:
        """Store a base64 image of the conversation; returns its file name (see image_path)."""
        return write_image(self.images_dir(pid), data, media_type)

    def image_path(self, pid: str, name: str) -> str:
        if not IMAGE_NAME.match(name or ""):
            raise NotFound("no image %r" % name)
        path = os.path.join(self.images_dir(pid), name)
        if not os.path.isfile(path):
            raise NotFound("no image %r" % name)
        return path

    def archive_conversation(self, pid: str, text: str) -> str:
        """Keep a conversation that a retry or an edit replaces, in branches/. Returns its file name."""
        folder = os.path.join(self.project_dir(pid), BRANCHES_DIR)
        os.makedirs(folder, exist_ok=True)
        name = "conversation-%s-%s.json" % (time.strftime("%Y%m%d-%H%M%S"), uuid.uuid4().hex[:4])
        _write_atomic(os.path.join(folder, name), externalize_images(text, self.images_dir(pid)))
        return name


def check_fcstd(path: str) -> int:
    """How many objects a FreeCAD file says it holds; ValueError (saying why) if it is not a sound
    FCStd archive, e.g. truncated. (FreeCAD opens a truncated file as a model with shapes missing.)"""
    name = os.path.basename(path)
    try:
        with zipfile.ZipFile(path) as zf:
            bad = zf.testzip()
            if bad is not None:
                raise ValueError("%s is damaged (its %s is corrupt)" % (name, bad))
            try:
                xml = zf.read("Document.xml")
            except KeyError:
                raise ValueError("%s is damaged (it has no Document.xml)" % name)
    except (ValueError, FileNotFoundError, PermissionError, IsADirectoryError):
        raise
    except Exception as exc:  # BadZipFile, zlib.error, EOFError, ... from a damaged archive
        raise ValueError("%s is damaged or not a FreeCAD file (%s)" % (name, exc or type(exc).__name__))
    m = re.search(rb'<Objects\s+Count="(\d+)"', xml)
    return int(m.group(1)) if m else 0


def clean_text(text: Any, limit: int) -> str:
    text = "" if text is None else str(text)
    text = "".join(ch for ch in text if ch in "\n\t" or unicodedata.category(ch)[0] != "C")
    return text.strip()[:limit]


def _unique_name(folder: str, name: str) -> str:
    if not os.path.exists(os.path.join(folder, name)):
        return name
    stem, ext = os.path.splitext(name)
    i = 2
    while os.path.exists(os.path.join(folder, "%s (%d)%s" % (stem, i, ext))):
        i += 1
    return "%s (%d)%s" % (stem, i, ext)


def _write_atomic(path: str, text: str) -> None:
    tmp = "%s.%s.tmp" % (path, uuid.uuid4().hex[:6])
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(text)
    os.replace(tmp, path)
