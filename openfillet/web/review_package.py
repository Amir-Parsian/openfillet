"""The two files of a review: the package that goes out, and the reply that comes back.

The **package** is one HTML file. In a browser it is a page that shows the model and takes comments,
without a server, FreeCAD or a network. OpenFillet opens the same file, but never runs or shows the page:
it reads the data block in it (:func:`read`) and shows that in its own window.

The **reply** (``.ofreview``) is JSON: the entries the reviewer added, and which design they belong to.

A package holds what the recipient sees and nothing else: triangles instead of the FreeCAD model, the
differences to one earlier version when the sender chose one, and the comments when the sender left them
in. The labels of versions are left out, because they are the requests the user typed.

The page is sealed by a Content-Security-Policy: only the scripts written here run (by their hashes), and
it may not load or send anything. That protects the recipient from this program's mistakes, not from a
forged file: a file from a stranger is a web page by a stranger, as any HTML attachment is.

Everything :func:`read` returns is rebuilt from known fields and checked, so a hostile file can at worst
say untrue things. Nothing here imports FreeCAD.
"""

from __future__ import annotations

import base64
import hashlib
import html
import json
import math
import os
import re
import time
from array import array
from typing import Any, Dict, List, Optional, Tuple

from .. import __version__
from ..untrusted import clean
from .review_compare import unpack
from .review_store import (MAX_NAME, _number, _numbers, clean_entries, clean_version, is_id, people)
from .store import StoreError, clean_text

FORMAT = 1
APP = "openfillet-review"
PACKAGE_EXT = ".html"
REPLY_EXT = ".ofreview"
MAX_BYTES = 256 * 1024 * 1024
MAX_REPLY_BYTES = 32 * 1024 * 1024
MAX_PARTS = 20000
MAX_MESSAGE = 5000

STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
SCRIPTS = ("viewmath.js", "viewer.js", "reviewmath.js", "review-view.js", "review-page.js")
STYLES = ("app.css", "review.css")
_OPEN = b'<script type="application/json" id="openfillet-review">'
_CLOSE = b"</script>"
STATUSES = ("added", "removed", "changed", "moved", "edited")


class ReviewFileError(StoreError):
    """The file is not a review this version can read."""


# ----------------------------------------------------------------------
# writing
# ----------------------------------------------------------------------

def _static(name: str) -> str:
    with open(os.path.join(STATIC_DIR, name), "r", encoding="utf-8") as fh:  # (line ends become \n, as in a page)
        return fh.read()


def _sha(text: str) -> str:
    return "'sha256-%s'" % base64.b64encode(hashlib.sha256(text.encode("utf-8")).digest()).decode("ascii")


def _data_block(data: Dict[str, Any]) -> str:
    """JSON that cannot end the script element it is in."""
    text = json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    return (text.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
            .replace("\u2028", "\\u2028").replace("\u2029", "\\u2029"))


def write_package(data: Dict[str, Any]) -> bytes:
    """The package's page with ``data`` (see :func:`read`) in it."""
    scripts = [_static(name) for name in SCRIPTS]
    style = "\n".join(_static(name) for name in STYLES)
    policy = ("default-src 'none'; script-src %s; style-src %s; img-src data: blob:; base-uri 'none'; form-action 'none'"
              % (" ".join(_sha(s) for s in scripts), _sha(style)))
    title = html.escape("%s - review" % data["title"])
    parts = [
        "<!doctype html>\n<html lang=\"en\">\n<head>\n<meta charset=\"utf-8\">\n"
        "<meta http-equiv=\"Content-Security-Policy\" content=\"%s\">\n" % policy,
        "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">\n"
        "<meta name=\"referrer\" content=\"no-referrer\">\n"
        "<meta name=\"generator\" content=\"OpenFillet %s\">\n<title>%s</title>\n<style>" % (__version__, title),
        style, "</style>\n</head>\n<body class=\"review-page\">\n"
        "<noscript><p>This review needs JavaScript. Turn it on for this page, or open the file in OpenFillet.</p></noscript>\n"
        "<div id=\"review-root\"></div>\n",
        _OPEN.decode("ascii"), _data_block(data), _CLOSE.decode("ascii"), "\n"]
    for script in scripts:
        parts += ["<script>", script, "</script>\n"]
    parts.append("</body>\n</html>\n")
    return "".join(parts).encode("utf-8")


def package_data(package_id: str, design: str, title: str, message: str, sender: str, version: Dict[str, Any],
                 snapshot: Dict[str, Any], entries: List[Dict[str, Any]], baseline: Optional[Dict[str, Any]] = None,
                 baseline_snapshot: Optional[Dict[str, Any]] = None,
                 comparison: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """What a package holds. ``version`` and ``baseline`` are {"id", "hash", "time"}."""
    def one(v: Dict[str, Any], snap: Dict[str, Any]) -> Dict[str, Any]:
        return {"id": v["id"], "hash": v["hash"], "time": v["time"], "totals": snap["totals"], "scene": snap["scene"]}

    return {
        "app": APP, "kind": "package", "format": FORMAT, "made_with": __version__, "id": package_id, "design": design,
        "created": time.time(), "title": title, "message": message, "sender": sender,
        "version": one(version, snapshot),
        "baseline": one(baseline, baseline_snapshot) if baseline and baseline_snapshot else None,
        "comparison": comparison, "entries": entries,
    }


def reply_data(package: Dict[str, Any], entries: List[Dict[str, Any]]) -> Dict[str, Any]:
    """The reply to ``package``: the entries it did not have. (static/review-page.js writes the same.)"""
    sent = {e["id"] for e in package["entries"]}
    return {"app": APP, "kind": "reply", "format": FORMAT, "made_with": __version__, "package": package["id"],
            "design": package["design"], "title": package["title"], "created": time.time(),
            "entries": [e for e in entries if e["id"] not in sent]}


def summary(data: Dict[str, Any], size: int) -> Dict[str, Any]:
    """What a package that was read back holds, for the person about to send it."""
    comparison = data["comparison"]
    entries = data["entries"]
    return {
        "bytes": size, "title": data["title"], "message": data["message"], "sender": data["sender"],
        "version": data["version"]["id"], "baseline": data["baseline"]["id"] if data["baseline"] else None,
        "parts": [o["label"] for o in data["version"]["scene"]["objects"]],
        "triangles": sum(o["triangles"] for o in data["version"]["scene"]["objects"]),
        "changed_parts": [[p["label"], p["status"]] for p in comparison["parts"]] if comparison else [],
        "parameters": [[p["label"], row[0], row[1], row[2]] for p in comparison["parameters"] for row in p["rows"]]
        if comparison else [],
        "people": people(entries),
        "entries": [{"author": e["author"], "kind": e["kind"], "text": e.get("text", "")}
                    for e in entries if e["kind"] != "state"],
    }


def file_stem(title: str, version: int) -> str:
    stem = re.sub(r'[\x00-\x1f\x7f<>:"/\\|?*]', " ", title)
    stem = re.sub(r"\s+", " ", stem).strip(" .")[:80].strip()
    return "%s v%d review" % (stem or "Design", version)


# ----------------------------------------------------------------------
# reading
# ----------------------------------------------------------------------

def _bad(what: str) -> ReviewFileError:
    return ReviewFileError("This review file is damaged (%s)." % what)


def _array(raw: Any, typecode: str, what: str) -> array:
    if not isinstance(raw, str):
        raise _bad(what)
    try:
        base64.b64decode(raw, validate=True)
        values = unpack(raw, typecode)
    except ValueError:  # (binascii.Error is one; so is a length that is not a whole number of values)
        raise _bad(what)
    return values


def _offsets(values: array, count: int, last: int, what: str) -> None:
    if len(values) != count + 1 or values[0] != 0 or values[-1] != last or any(
            values[i] > values[i + 1] for i in range(count)):
        raise _bad(what)


_U32 = "I" if array("I").itemsize == 4 else "L"


def _scene_object(raw: Any) -> Dict[str, Any]:
    """One part's triangles, checked so that nothing refers outside its arrays."""
    if not isinstance(raw, dict) or not isinstance(raw.get("name"), str) or not raw["name"]:
        raise _bad("a part has no name")
    what = "the triangles of a part"
    kind = "mesh" if raw.get("kind") == "mesh" else "shape"
    positions, edge_positions = _array(raw.get("positions"), "f", what), _array(raw.get("edge_positions"), "f", what)
    indices = _array(raw.get("indices"), _U32, what)
    face_tris, face_verts = _array(raw.get("face_tris"), _U32, what), _array(raw.get("face_verts"), _U32, what)
    edge_verts = _array(raw.get("edge_verts"), _U32, what)
    face_marks, edge_marks = _array(raw.get("face_marks"), "d", what), _array(raw.get("edge_marks"), "d", what)
    if len(positions) % 3 or len(edge_positions) % 3 or len(indices) % 3:
        raise _bad(what)
    if not all(all(map(math.isfinite, a)) for a in (positions, edge_positions, face_marks, edge_marks)):
        raise _bad(what)
    if len(indices) and max(indices) >= len(positions) // 3:
        raise _bad(what)
    faces, edges = max(0, len(face_tris) - 1), max(0, len(edge_verts) - 1)
    if len(face_tris) or len(face_verts):
        _offsets(face_tris, faces, len(indices) // 3, what)
        _offsets(face_verts, faces, len(positions) // 3, what)
    if len(edge_verts):
        _offsets(edge_verts, edges, len(edge_positions) // 3, what)
    if len(face_marks) not in (0, faces * 4) or len(edge_marks) not in (0, edges * 4):
        raise _bad(what)
    color = _numbers(raw.get("color"), 3) or [0.8, 0.8, 0.8]
    opacity = _number(raw.get("opacity"))
    return {
        "name": clean(raw["name"], 200), "label": clean(raw.get("label") or raw["name"], 200),
        "type": clean(raw.get("type"), 80), "kind": kind, "color": [min(1.0, max(0.0, c)) for c in color],
        "opacity": 1.0 if opacity is None else min(1.0, max(0.05, opacity)), "closed": raw.get("closed") is True,
        "faces": faces, "edges": edges, "triangles": len(indices) // 3,
        "positions": raw["positions"], "indices": raw["indices"], "face_tris": raw["face_tris"],
        "face_verts": raw["face_verts"], "edge_positions": raw["edge_positions"], "edge_verts": raw["edge_verts"],
        "face_marks": raw["face_marks"], "edge_marks": raw["edge_marks"],
    }


def _list(raw: Any, limit: int = 100000) -> List[Any]:
    return raw[:limit] if isinstance(raw, list) else []


def _scene(raw: Any) -> Dict[str, Any]:
    if not isinstance(raw, dict) or not isinstance(raw.get("objects"), list) or len(raw["objects"]) > MAX_PARTS:
        raise _bad("it has no model")
    objects = [_scene_object(o) for o in raw["objects"]]
    if len({o["name"] for o in objects}) != len(objects):
        raise _bad("two parts have the same name")
    return {"bounds": _numbers(raw.get("bounds"), 6), "objects": objects, "coarsened": raw.get("coarsened") is True,
            "skipped": [{"label": clean(s.get("label")), "reason": clean(s.get("reason"))}
                        for s in _list(raw.get("skipped"), 1000) if isinstance(s, dict)]}


def _version(raw: Any) -> Dict[str, Any]:
    ref = clean_version(raw)
    if ref is None:
        raise _bad("it does not say which version it shows")
    totals = raw.get("totals") if isinstance(raw.get("totals"), dict) else {}
    return dict(ref, time=_number(raw.get("time")) or 0.0, scene=_scene(raw.get("scene")), totals={
        "parts": int(_number(totals.get("parts")) or 0), "size": clean(totals.get("size")),
        "volume": _number(totals.get("volume")) or 0.0, "mass": _number(totals.get("mass")),
        "no_material": int(_number(totals.get("no_material")) or 0)})


def _rows(raw: Any, width: int) -> List[List[str]]:
    return [[clean(c, 420) for c in row] for row in _list(raw) if isinstance(row, list) and len(row) == width]


def _comparison(raw: Any, before: Dict[str, Any], after: Dict[str, Any]) -> Dict[str, Any]:
    if not isinstance(raw, dict):
        raise _bad("its comparison is missing")
    faces = {"before_faces": {o["name"]: o["faces"] for o in before["scene"]["objects"]},
             "after_faces": {o["name"]: o["faces"] for o in after["scene"]["objects"]}}
    parts = []
    for p in _list(raw.get("parts"), MAX_PARTS * 2):
        if not isinstance(p, dict) or p.get("status") not in STATUSES or not isinstance(p.get("name"), str):
            continue
        item = {"name": clean(p["name"], 200), "label": clean(p.get("label"), 200), "status": p["status"],
                "details": _rows(p.get("details"), 3)}
        for key, counts in faces.items():
            if isinstance(p.get(key), list):
                n = counts.get(item["name"], 0)
                item[key] = sorted({i for i in p[key] if type(i) is int and 0 <= i < n})
        parts.append(item)
    parameters = [{"name": clean(p.get("name"), 200), "label": clean(p.get("label"), 200), "type": clean(p.get("type")),
                   "status": p["status"], "rows": _rows(p.get("rows"), 3)}
                  for p in _list(raw.get("parameters")) if isinstance(p, dict) and p.get("status") in STATUSES]
    return {"parts": parts, "unchanged": int(_number(raw.get("unchanged")) or 0), "parameters": parameters,
            "totals": _rows(raw.get("totals"), 3), "notes": [clean(n, 300) for n in _list(raw.get("notes"), 20)]}


def _json_of(raw: bytes) -> Any:
    if len(raw) > MAX_BYTES:
        raise ReviewFileError("This review file is larger than the %d MB OpenFillet takes." % (MAX_BYTES // 1048576), 413)
    text = raw.lstrip(b"\xef\xbb\xbf \t\r\n")
    if not text.startswith(b"{"):
        start = raw.find(_OPEN)
        end = raw.find(_CLOSE, start) if start >= 0 else -1
        if end < 0:
            raise ReviewFileError("This file is not an OpenFillet review.", 415)
        text = raw[start + len(_OPEN):end]
    elif len(raw) > MAX_REPLY_BYTES:
        raise ReviewFileError("This reply is larger than the %d MB OpenFillet takes."
                              % (MAX_REPLY_BYTES // 1048576), 413)
    try:
        return json.loads(text.decode("utf-8"))
    except (ValueError, RecursionError):
        raise _bad("its data cannot be read")


def read(raw: bytes) -> Tuple[str, Dict[str, Any]]:
    """("package" or "reply", its data) from a review file's bytes; :class:`ReviewFileError` if it is not
    one. Only known fields are kept, each of them checked, and ``unreadable`` counts the entries that
    were not entries."""
    data = _json_of(raw)
    if not isinstance(data, dict) or data.get("app") != APP or data.get("kind") not in ("package", "reply"):
        raise ReviewFileError("This file is not an OpenFillet review.", 415)
    if type(data.get("format")) is not int or data["format"] > FORMAT:
        raise ReviewFileError("This review was made by a newer OpenFillet (%s). Update OpenFillet to open it."
                              % (clean(data.get("made_with"), 40) or "a later format"))
    if not is_id(data.get("design")):
        raise _bad("it does not say which design it belongs to")
    entries = clean_entries(data.get("entries"))
    out: Dict[str, Any] = {
        "app": APP, "kind": data["kind"], "format": FORMAT, "design": data["design"],
        "title": clean(data.get("title"), 120) or "Review", "created": _number(data.get("created")) or 0.0,
        "entries": entries, "unreadable": max(0, len(_list(data.get("entries"), 10 ** 9)) - len(entries)),
    }
    if data["kind"] == "reply":
        out["package"] = data["package"] if is_id(data.get("package")) else ""
        return "reply", out
    if not is_id(data.get("id")):
        raise _bad("it has no id")
    out.update({"id": data["id"], "message": clean_text(data.get("message"), MAX_MESSAGE),
                "sender": clean(data.get("sender"), MAX_NAME), "version": _version(data.get("version")),
                "baseline": None, "comparison": None})
    if data.get("baseline") is not None:
        out["baseline"] = _version(data["baseline"])
        out["comparison"] = _comparison(data.get("comparison"), out["baseline"], out["version"])
    return "package", out
