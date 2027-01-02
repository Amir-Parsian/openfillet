"""Reviews in the web app: comments and approvals of a project's versions, comparing two versions, and
the files that take a review to another person and back.

See "Design review" in docs/architecture.md for how the parts fit together:

- :mod:`.review_store`: the entries (comments, replies, approvals) and merging them
- :mod:`openfillet.scene.snapshot`, :mod:`.review_compare`: a version as plain data, and two compared
- :mod:`.review_package`: the file that is sent, the one that comes back, and reading both safely

:class:`ReviewService` ties them to the projects; :class:`ReviewRoutes` and :data:`ROUTES` are its HTTP
side, which ``server.py`` takes in. Reviews received from others are kept beside the projects, in
``<data>/reviews/<id>/``: ``package.json`` (what was read from the file) and a store for the entries.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import os
import re
import shutil
import threading
import time
from collections import OrderedDict
from typing import Any, Dict, List, Set, Tuple

from ..tools.registry import ToolError
from ..untrusted import clean
from . import review_package as packages
from .review_compare import compare
from .review_store import MAX_NAME, REVIEW_DIR, ReviewStore, new_id, people
from .store import NotFound, StoreError, _write_atomic, clean_text

RECEIVED_DIR = "reviews"
KEPT_SNAPSHOTS = 6
KEPT_PACKAGES = 4

_PID = r"(?P<pid>[0-9a-f]{12})"
_RID = r"(?P<rid>[0-9a-f]{32})"
_EID = r"(?P<eid>[0-9a-f]{16,40})"
ROUTES: List[Tuple[str, str, str]] = [
    ("GET", r"/api/projects/%s/review" % _PID, "review"),
    ("POST", r"/api/projects/%s/review/entries" % _PID, "review_add"),
    ("DELETE", r"/api/projects/%s/review/entries/%s" % (_PID, _EID), "review_delete"),
    ("GET", r"/api/projects/%s/review/versions/(?P<vid>[0-9]{1,9})" % _PID, "review_version"),
    ("GET", r"/api/projects/%s/review/compare/(?P<before>[0-9]{1,9})/(?P<after>[0-9]{1,9})" % _PID, "review_compare"),
    ("POST", r"/api/projects/%s/review/file" % _PID, "review_file"),
    ("POST", r"/api/projects/%s/review/package" % _PID, "review_package"),
    ("GET", r"/api/projects/%s/review/package/(?P<token>[0-9a-f]{32})" % _PID, "review_package_file"),
    ("GET", r"/api/reviews", "received"),
    ("POST", r"/api/reviews", "received_open"),
    ("GET", r"/api/reviews/%s" % _RID, "received_review"),
    ("DELETE", r"/api/reviews/%s" % _RID, "received_delete"),
    ("POST", r"/api/reviews/%s/entries" % _RID, "received_add"),
    ("DELETE", r"/api/reviews/%s/entries/%s" % (_RID, _EID), "received_remove"),
    ("POST", r"/api/reviews/%s/file" % _RID, "received_file"),
    ("GET", r"/api/reviews/%s/reply" % _RID, "received_reply"),
]


def _merged(result: Dict[str, Any], data: Dict[str, Any]) -> Dict[str, Any]:
    """What came of a file's entries, for the page to tell."""
    return {"added": len(result["added"]), "known": result["known"], "deleted": result["deleted"],
            "unreadable": data["unreadable"], "people": people(result["added"]), "title": data["title"]}


class ReviewService:
    """The reviews of a :class:`~openfillet.web.service.ProjectService`'s projects."""

    def __init__(self, projects: Any) -> None:
        self.projects = projects
        self.store = projects.store
        self.received_root = os.path.join(self.store.root, RECEIVED_DIR)
        self.lock = threading.RLock()
        self._stores: Dict[str, ReviewStore] = {}
        self._snapshots: "OrderedDict[str, Dict[str, Any]]" = OrderedDict()  # a version's hash -> its snapshot
        self._packages: "OrderedDict[str, Tuple[str, str, bytes]]" = OrderedDict()  # token -> project, name, bytes

    # ------------------------------------------------------------------
    # a project's review
    # ------------------------------------------------------------------
    def _entries(self, pid: str) -> ReviewStore:
        folder = os.path.join(self.store.project_dir(pid), REVIEW_DIR)
        with self.lock:
            return self._stores.setdefault(folder, ReviewStore(folder))

    def _versions(self, pid: str) -> List[Dict[str, Any]]:
        """The project's versions, newest first, with their hashes."""
        listing = self.projects.history(pid)
        hist = self.projects._hist(self.projects._rt(pid))
        out = []
        for v in listing["versions"]:
            try:
                digest = hist.get(v["id"])["hash"]
            except StoreError:  # pruned meanwhile
                continue
            out.append({"id": v["id"], "hash": digest, "time": v["time"], "label": v["label"],
                        "source": v["source"], "current": v["current"]})
        return out

    def _catch_up(self, pid: str) -> None:
        """A model that was changed outside the app (in FreeCAD) has no version yet: make one, so that
        what is reviewed is what the 3D view shows. Not while the copilot works."""
        service = self.projects
        rt = service._rt(pid)
        if not rt.lock.acquire(timeout=5):
            return
        try:
            if not rt.busy and not service._hist(rt).empty():
                current = service.in_project(rt, lambda: service._hist(rt).holds_current(service._signature(rt)))
                if not current:
                    service._history_ready(rt)
        finally:
            rt.lock.release()

    def overview(self, pid: str) -> Dict[str, Any]:
        """{"title", "versions": newest first, "entries"}"""
        project = self.store.get(pid)
        self._catch_up(pid)
        return {"title": project.name, "versions": self._versions(pid), "entries": self._entries(pid).entries()}

    def _version(self, pid: str, vid: Any) -> Dict[str, Any]:
        for v in self._versions(pid):
            if v["id"] == vid:
                return v
        raise NotFound("Version %s is not in the history any more." % vid)

    def add(self, pid: str, data: Dict[str, Any]) -> Dict[str, Any]:
        self.store.get(pid)
        if data.get("kind") in ("comment", "approval"):
            ref = data.get("version") if isinstance(data.get("version"), dict) else {}
            v = self._version(pid, ref.get("id"))
            data = dict(data, version={"id": v["id"], "hash": v["hash"]})
        return self._entries(pid).add(data)

    def delete(self, pid: str, eid: str) -> List[str]:
        self.store.get(pid)
        return self._entries(pid).delete(eid)

    def approvers(self, pid: str) -> Dict[Tuple[int, str], List[str]]:
        """Who approved which version (number, hash), without the approvals that were withdrawn."""
        entries = self._entries(pid).entries()
        withdrawn = {e["target"] for e in entries if e["kind"] == "withdrawal"}
        out: Dict[Tuple[int, str], List[str]] = {}
        for e in entries:
            if e["kind"] == "approval" and e["id"] not in withdrawn:
                names = out.setdefault((e["version"]["id"], e["version"]["hash"]), [])
                if e["author"] not in names:
                    names.append(e["author"])
        return out

    def approved(self, pid: str) -> Set[Tuple[int, str]]:
        """The versions somebody approved. The history keeps them."""
        return set(self.approvers(pid))

    # ------------------------------------------------------------------
    # versions as data
    # ------------------------------------------------------------------
    def snapshot(self, pid: str, vid: int) -> Dict[str, Any]:
        """A version's snapshot (openfillet/scene/snapshot.py), read from its file on the FreeCAD thread."""
        v = self._version(pid, vid)
        read = getattr(self.projects.backend, "snapshot", None)
        if read is None:
            raise StoreError("this engine cannot read a version for a review", 501)
        path, _name = self.projects.version_file(pid, vid)
        key = v["hash"]

        def job() -> Dict[str, Any]:
            with self.lock:
                found = self._snapshots.get(key)
                if found is not None:
                    self._snapshots.move_to_end(key)
                    return found
            found = read(path)
            with self.lock:
                self._snapshots[key] = found
                while len(self._snapshots) > KEPT_SNAPSHOTS:
                    self._snapshots.popitem(last=False)
            return found

        try:
            return self.projects.worker.call(job)
        except ToolError as exc:
            raise StoreError(str(exc), 409)
        except ValueError as exc:  # a damaged file
            raise StoreError("Version %d cannot be read: %s" % (vid, exc), 409)

    def version(self, pid: str, vid: int) -> Dict[str, Any]:
        """What the page shows of a version: {"id", "hash", "time", "totals", "scene"}."""
        v = self._version(pid, vid)
        snap = self.snapshot(pid, vid)
        return {"id": v["id"], "hash": v["hash"], "time": v["time"], "totals": snap["totals"], "scene": snap["scene"]}

    def compare(self, pid: str, before: int, after: int) -> Dict[str, Any]:
        return compare(self.snapshot(pid, before), self.snapshot(pid, after))

    # ------------------------------------------------------------------
    # sending
    # ------------------------------------------------------------------
    def package(self, pid: str, data: Dict[str, Any]) -> Dict[str, Any]:
        """Make a review package: {"version", "baseline"?, "title"?, "message"?, "sender"?,
        "comments"?: true}. Returns {"token", "name", "contents"}, where ``contents`` is read back
        from the very bytes that ``package_file`` will give for the token."""
        project = self.store.get(pid)
        version = self._version(pid, data.get("version"))
        snap = self.snapshot(pid, version["id"])
        if not snap["scene"]["objects"]:
            raise StoreError("This version has nothing to show, so there is nothing to review.", 409)
        baseline = baseline_snap = comparison = None
        if data.get("baseline"):
            baseline = self._version(pid, data["baseline"])
            if baseline["id"] == version["id"]:
                raise StoreError("Choose another version to compare with.")
            baseline_snap = self.snapshot(pid, baseline["id"])
            comparison = compare(baseline_snap, snap)
        entries = self._entries(pid)
        title = clean(data.get("title"), 120) or clean(project.name, 120)
        built = packages.write_package(packages.package_data(
            new_id(), entries.design(), title, clean_text(data.get("message"), packages.MAX_MESSAGE),
            clean(data.get("sender"), MAX_NAME), version, snap,
            entries.entries() if data.get("comments") is True else [], baseline, baseline_snap, comparison))
        if len(built) > packages.MAX_BYTES:
            raise StoreError("This model is too large for a review file (%d MB)." % (len(built) // 1048576), 413)
        _kind, read_back = packages.read(built)
        token, name = new_id(), packages.file_stem(title, version["id"]) + packages.PACKAGE_EXT
        with self.lock:
            self._packages[token] = (pid, name, built)
            while len(self._packages) > KEPT_PACKAGES:
                self._packages.popitem(last=False)
        return {"token": token, "name": name, "contents": packages.summary(read_back, len(built))}

    def package_file(self, pid: str, token: str) -> Tuple[str, bytes]:
        with self.lock:
            found = self._packages.get(token)
        if found is None or found[0] != pid:
            raise NotFound("This review file was not kept. Make it again.")
        return found[1], found[2]

    # ------------------------------------------------------------------
    # files that come in
    # ------------------------------------------------------------------
    def add_file(self, pid: str, raw: bytes) -> Dict[str, Any]:
        """Add the comments of a review file to a project."""
        self.store.get(pid)
        _kind, data = packages.read(raw)
        store = self._entries(pid)
        if data["design"] != store.design(create=False):
            raise StoreError("These comments are for another project (“%s”), so nothing was added." % data["title"], 409)
        return _merged(store.merge(data["entries"]), data)

    def open_file(self, raw: bytes) -> Dict[str, Any]:
        """A review file dropped on the app. A reply goes to the project (or the received review) it
        belongs to: {"project" | "review": id, "merged"}. A package opens as a received review:
        {"review": id}."""
        kind, data = packages.read(raw)
        if kind == "package":
            return {"review": self._receive(data)}
        found = [p for p in self.store.list() if self._entries(p.id).design(create=False) == data["design"]]
        if len(found) == 1:
            merged = self._entries(found[0].id).merge(data["entries"])
            return {"project": found[0].id, "merged": _merged(merged, data)}
        if found:
            raise StoreError("More than one project is a copy of “%s” (%s). Open the one the comments are for, then "
                             "Review, and add the file there." % (data["title"], ", ".join(p.name for p in found[:5])), 409)
        for item in self.received():
            package = self._package(item["id"])
            if data["package"] and package["id"] == data["package"]:
                merged = self._received_store(item["id"]).merge(data["entries"])
                return {"review": item["id"], "merged": _merged(merged, data)}
        raise StoreError("None of your projects is the one these comments are for (“%s”)." % data["title"], 404)

    # ------------------------------------------------------------------
    # reviews received from others
    # ------------------------------------------------------------------
    def _folder(self, rid: str) -> str:
        return os.path.join(self.received_root, rid)

    def _received_store(self, rid: str) -> ReviewStore:
        folder = self._folder(rid)
        with self.lock:
            return self._stores.setdefault(folder, ReviewStore(folder))

    def _receive(self, data: Dict[str, Any]) -> str:
        """Keep a package that was read. Its folder is named by its content, so that opening a file again
        finds the comments written since, and another file can never take a review's place."""
        text = json.dumps(data, ensure_ascii=False, sort_keys=True)
        rid = hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()[:32]
        path = os.path.join(self._folder(rid), "package.json")
        with self.lock:
            if not os.path.isfile(path):
                self._received_store(rid).merge(data["entries"])
                info = {"title": data["title"], "sender": data["sender"], "created": data["created"],
                        "version": data["version"]["id"], "received": time.time()}
                _write_atomic(os.path.join(self._folder(rid), "info.json"), json.dumps(info, ensure_ascii=False))
                _write_atomic(path, text)
        return rid

    def _package(self, rid: str) -> Dict[str, Any]:
        try:
            with open(os.path.join(self._folder(rid), "package.json"), "r", encoding="utf-8") as fh:
                return json.load(fh)
        except (OSError, ValueError):
            raise NotFound("This review is not here any more.")

    def received(self) -> List[Dict[str, Any]]:
        """[{"id", "title", "sender", "created", "version", "received"}], the newest first."""
        out = []
        try:
            names = os.listdir(self.received_root)
        except OSError:
            return []
        for rid in names:
            if not re.match(r"^[0-9a-f]{32}$", rid) or not os.path.isfile(os.path.join(self._folder(rid), "package.json")):
                continue
            try:
                with open(os.path.join(self._folder(rid), "info.json"), "r", encoding="utf-8") as fh:
                    out.append(dict(json.load(fh), id=rid))
            except (OSError, ValueError, TypeError):
                continue
        out.sort(key=lambda r: r.get("received") or 0, reverse=True)
        return out

    def received_review(self, rid: str) -> Dict[str, Any]:
        """The package with the entries it has here now; ``sent`` are the ids of those it came with."""
        data = self._package(rid)
        data["sent"] = [e["id"] for e in data["entries"]]
        data["entries"] = self._received_store(rid).entries()
        return data

    def received_add(self, rid: str, data: Dict[str, Any]) -> Dict[str, Any]:
        package = self._package(rid)
        if data.get("kind") in ("comment", "approval"):
            ref = data.get("version") if isinstance(data.get("version"), dict) else {}
            shown = [v for v in (package["version"], package["baseline"]) if v and v["id"] == ref.get("id")]
            if not shown:
                raise StoreError("this version is not part of the review")
            data = dict(data, version={"id": shown[0]["id"], "hash": shown[0]["hash"]})
        return self._received_store(rid).add(data)

    def received_remove(self, rid: str, eid: str) -> List[str]:
        self._package(rid)
        return self._received_store(rid).delete(eid)

    def received_file(self, rid: str, raw: bytes) -> Dict[str, Any]:
        package = self._package(rid)
        _kind, data = packages.read(raw)
        if data["design"] != package["design"]:
            raise StoreError("These comments are for another design (“%s”), so nothing was added." % data["title"], 409)
        return _merged(self._received_store(rid).merge(data["entries"]), data)

    def received_reply(self, rid: str) -> Tuple[str, bytes]:
        package = self._package(rid)
        data = packages.reply_data(package, self._received_store(rid).entries())
        if not data["entries"]:
            raise StoreError("There is nothing to send back yet: write a comment or approve the version first.", 409)
        names = ", ".join(people(data["entries"])[:3])
        name = clean("%s - %s" % (packages.file_stem(package["title"], package["version"]["id"]), names), 150)
        return name + packages.REPLY_EXT, json.dumps(data, ensure_ascii=False, indent=1).encode("utf-8")

    def received_delete(self, rid: str) -> None:
        self._package(rid)
        with self.lock:
            self._stores.pop(self._folder(rid), None)
            shutil.rmtree(self._folder(rid))


class ReviewRoutes:
    """The HTTP side: methods of ``server.Handler``, which brings ``_json``, ``_headers``, ``svc``..."""

    def _reviews(self) -> ReviewService:
        return self.svc.review  # type: ignore[attr-defined]

    def _review_file(self) -> bytes:
        from .server import HttpError

        if self.headers.get("Content-Length") is None:  # type: ignore[attr-defined]
            raise HttpError(411, "Content-Length is required")
        length = self._length()  # type: ignore[attr-defined]
        if length > packages.MAX_BYTES:
            raise HttpError(413, "this review file is larger than the %d MB OpenFillet takes"
                            % (packages.MAX_BYTES // 1048576))
        raw = self.rfile.read(length)  # type: ignore[attr-defined]
        if len(raw) != length:
            raise HttpError(400, "the upload was interrupted")
        return raw

    def _packed(self, data: Any) -> None:
        """JSON with a model in it: compressed when the browser takes that (the page does)."""
        body = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        headers = {"Cache-Control": "no-store", "Vary": "Accept-Encoding"}
        if "gzip" in (self.headers.get("Accept-Encoding") or "").lower():  # type: ignore[attr-defined]
            body = gzip.compress(body, 5)
            headers["Content-Encoding"] = "gzip"
        self._headers(200, "application/json; charset=utf-8", len(body), headers)  # type: ignore[attr-defined]
        self.wfile.write(body)  # type: ignore[attr-defined]

    def _download(self, name: str, body: bytes) -> None:
        """A review file, to save and never to show: as a page of this server it could use the app."""
        from .server import content_disposition

        self._headers(200, "application/octet-stream", len(body), {  # type: ignore[attr-defined]
            "Cache-Control": "no-store", "Content-Disposition": content_disposition(name),
            "Content-Security-Policy": "default-src 'none'; sandbox"})
        self.wfile.write(body)  # type: ignore[attr-defined]

    def h_review(self, pid: str) -> None:
        self._json(self._reviews().overview(pid))  # type: ignore[attr-defined]

    def h_review_add(self, pid: str) -> None:
        self._json(self._reviews().add(pid, self._body_json()), 201)  # type: ignore[attr-defined]

    def h_review_delete(self, pid: str, eid: str) -> None:
        self._json({"deleted": self._reviews().delete(pid, eid)})  # type: ignore[attr-defined]

    def h_review_version(self, pid: str, vid: str) -> None:
        self._packed(self._reviews().version(pid, int(vid)))

    def h_review_compare(self, pid: str, before: str, after: str) -> None:
        self._packed(self._reviews().compare(pid, int(before), int(after)))

    def h_review_file(self, pid: str) -> None:
        self._json(self._reviews().add_file(pid, self._review_file()))  # type: ignore[attr-defined]

    def h_review_package(self, pid: str) -> None:
        self._json(self._reviews().package(pid, self._body_json()), 201)  # type: ignore[attr-defined]

    def h_review_package_file(self, pid: str, token: str) -> None:
        self._download(*self._reviews().package_file(pid, token))

    def h_received(self) -> None:
        self._json({"reviews": self._reviews().received()})  # type: ignore[attr-defined]

    def h_received_open(self) -> None:
        self._json(self._reviews().open_file(self._review_file()), 201)  # type: ignore[attr-defined]

    def h_received_review(self, rid: str) -> None:
        self._packed(self._reviews().received_review(rid))

    def h_received_delete(self, rid: str) -> None:
        self._reviews().received_delete(rid)
        self._json({"deleted": rid})  # type: ignore[attr-defined]

    def h_received_add(self, rid: str) -> None:
        self._json(self._reviews().received_add(rid, self._body_json()), 201)  # type: ignore[attr-defined]

    def h_received_remove(self, rid: str, eid: str) -> None:
        self._json({"deleted": self._reviews().received_remove(rid, eid)})  # type: ignore[attr-defined]

    def h_received_file(self, rid: str) -> None:
        self._json(self._reviews().received_file(rid, self._review_file()))  # type: ignore[attr-defined]

    def h_received_reply(self, rid: str) -> None:
        self._download(*self._reviews().received_reply(rid))
