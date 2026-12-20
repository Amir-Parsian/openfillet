"""Finding a font file for text: FreeCAD's own font by default, a path, or a family name.

Draft's ShapeString (and ``Part.makeWireString``) needs a TrueType or OpenType file. Users and models
name fonts by family ("DejaVu Sans Bold", "Arial", "Times New Roman"), so :func:`find_font` looks
the name up in the usual font folders of Linux, macOS and Windows. A file's names come from its
``name`` table (read here with the standard library), with the file name as a fallback, because
file names such as ``times.ttf`` or ``comic.ttf`` don't say the family.

The default is osifont, which FreeCAD ships for TechDraw (``Mod/TechDraw/Resources/fonts``): a
clean ISO 3098 lettering font that every FreeCAD install has. ``single-stroke`` (or ``hershey``)
selects the built-in single-stroke font of :mod:`hershey` instead of a file.

Pure Python apart from the folders it is given, so it is unit-tested without FreeCAD.
"""

from __future__ import annotations

import difflib
import os
import re
import struct
import sys
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

SINGLE_STROKE = "single-stroke"
SINGLE_STROKE_NAMES = ("single-stroke", "singlestroke", "single stroke", "single-line", "single line",
                       "hershey", "hershey simplex", "simplex", "stroke", "engraving")
DEFAULT_NAMES = ("", "default", "osifont", "iso", "iso 3098")
DEFAULT_FONT = "osifont-lgpl3fe.ttf"
FONT_EXTENSIONS = (".ttf", ".otf", ".ttc")
MAX_FONT_FILES = 20000  # stop scanning folders after this many files
_INDEX_CACHE: Dict[Tuple[str, ...], Dict[str, str]] = {}


class FontNotFound(ValueError):
    pass


def norm(name: str) -> str:
    """'DejaVu Sans-Bold.ttf' -> 'dejavusansbold' (case, spaces, dashes and the extension ignored)."""
    base = name
    if os.path.splitext(base)[1].lower() in FONT_EXTENSIONS:
        base = os.path.splitext(base)[0]
    return re.sub(r"[^0-9a-z]", "", base.lower())


def is_single_stroke(name: Optional[str]) -> bool:
    return (name or "").strip().lower() in SINGLE_STROKE_NAMES


def is_default(name: Optional[str]) -> bool:
    return (name or "").strip().lower() in DEFAULT_NAMES


def looks_like_path(name: str) -> bool:
    return ("/" in name or "\\" in name or os.path.splitext(name)[1].lower() in FONT_EXTENSIONS)


def freecad_font_dir(resource_dir: Optional[str]) -> Optional[str]:
    if not resource_dir:
        return None
    return os.path.join(resource_dir, "Mod", "TechDraw", "Resources", "fonts")


def default_font(resource_dir: Optional[str]) -> Optional[str]:
    """Path of FreeCAD's osifont, or None when this FreeCAD has none."""
    folder = freecad_font_dir(resource_dir)
    if folder:
        path = os.path.join(folder, DEFAULT_FONT)
        if os.path.isfile(path):
            return path
    return None


def system_font_dirs(env: Optional[Dict[str, str]] = None, home: Optional[str] = None) -> List[str]:
    """The font folders of Linux, macOS and Windows (only those that exist are scanned)."""
    env = dict(os.environ) if env is None else env
    home = home or os.path.expanduser("~")
    dirs = [
        "/usr/share/fonts", "/usr/local/share/fonts", os.path.join(home, ".fonts"),
        os.path.join(env.get("XDG_DATA_HOME") or os.path.join(home, ".local", "share"), "fonts"),
        "/System/Library/Fonts", "/System/Library/Fonts/Supplemental", "/Library/Fonts",
        os.path.join(home, "Library", "Fonts"),
        os.path.join(sys.prefix, "fonts"), os.path.join(sys.prefix, "share", "fonts"),
    ]
    windir = env.get("WINDIR") or env.get("SystemRoot")
    if windir:
        dirs.append(os.path.join(windir, "Fonts"))
    local = env.get("LOCALAPPDATA")
    if local:
        dirs.append(os.path.join(local, "Microsoft", "Windows", "Fonts"))
    out: List[str] = []
    for d in dirs:
        if d not in out:
            out.append(d)
    return out


# ----------------------------------------------------------------------
# the 'name' table of TrueType / OpenType files
# ----------------------------------------------------------------------

def font_names(path: str) -> List[str]:
    """The family, family + style and full names a font file declares (empty if it cannot be read)."""
    try:
        with open(path, "rb") as fh:
            return _names(fh)
    except (OSError, struct.error, ValueError, UnicodeDecodeError):
        return []


def _names(fh) -> List[str]:
    head = fh.read(12)
    if len(head) < 12:
        return []
    if head[:4] == b"ttcf":  # a collection: the first font's names
        fh.seek(12)
        (offset,) = struct.unpack(">I", fh.read(4))
        fh.seek(offset)
        head = fh.read(12)
    if head[:4] not in (b"\x00\x01\x00\x00", b"OTTO", b"true"):
        return []
    (count,) = struct.unpack(">H", head[4:6])
    table = None
    for _ in range(min(count, 200)):
        tag, _check, offset, length = struct.unpack(">4sIII", fh.read(16))
        if tag == b"name":
            table = (offset, length)
            break
    if table is None:
        return []
    fh.seek(table[0])
    data = fh.read(min(table[1], 1 << 20))
    _fmt, n, strings = struct.unpack(">HHH", data[:6])
    found: Dict[int, List[Tuple[int, str]]] = {}
    for i in range(min(n, 2000)):
        rec = data[6 + 12 * i:18 + 12 * i]
        if len(rec) < 12:
            break
        platform, encoding, language, name_id, length, offset = struct.unpack(">HHHHHH", rec)
        if name_id not in (1, 2, 4, 16, 17):
            continue
        raw = data[strings + offset:strings + offset + length]
        if platform == 3 or platform == 0:
            text = raw.decode("utf-16-be", "replace")
            rank = 0 if language == 0x409 or platform == 0 else 1
        elif platform == 1 and encoding == 0:
            text = raw.decode("latin-1")
            rank = 2
        else:
            continue
        text = text.strip("\x00 ")
        if text:
            found.setdefault(name_id, []).append((rank, text))

    def best(i: int) -> str:
        return sorted(found[i])[0][1] if i in found else ""

    family = best(16) or best(1)
    style = best(17) or best(2)
    out = [best(4)]
    if family:
        out.append(family + " " + style if style else family)
        if style.lower() in ("regular", "normal", "book", "roman", ""):
            out.append(family)
    return [s for s in out if s]


# ----------------------------------------------------------------------
# lookup
# ----------------------------------------------------------------------

def _font_files(dirs: Sequence[str]) -> Iterable[str]:
    n = 0
    for top in dirs:
        if not top or not os.path.isdir(top):
            continue
        for root, _subdirs, files in os.walk(top):
            for f in sorted(files):
                if os.path.splitext(f)[1].lower() in FONT_EXTENSIONS:
                    n += 1
                    if n > MAX_FONT_FILES:
                        return
                    yield os.path.join(root, f)


def font_index(dirs: Sequence[str]) -> Dict[str, str]:
    """Normalised name -> file, for every font file in ``dirs``; file names first, so an exact file
    name wins, then the names inside the files. Cached per list of folders."""
    key = tuple(dirs)
    if key in _INDEX_CACHE:
        return _INDEX_CACHE[key]
    index: Dict[str, str] = {}
    files = list(_font_files(dirs))
    for path in files:
        index.setdefault(norm(os.path.basename(path)), path)
    for path in files:
        for name in font_names(path):
            index.setdefault(norm(name), path)
    _INDEX_CACHE[key] = index
    return index


def clear_cache() -> None:
    _INDEX_CACHE.clear()


def find_font(name: str, dirs: Sequence[str]) -> str:
    """The font file for a family name such as 'DejaVu Sans Bold' or 'Arial'. Raises FontNotFound with
    the closest names when there is none."""
    index = font_index(dirs)
    key = norm(name)
    if key in index:
        return index[key]
    # 'DejaVu Sans' when only 'DejaVu Sans Book' exists, 'Arial' -> 'Arial Regular'
    for suffix in ("regular", "book", "normal", "roman", "medium"):
        if key + suffix in index:
            return index[key + suffix]
    close = difflib.get_close_matches(key, list(index), n=5, cutoff=0.6)
    if not close:
        starts = sorted(k for k in index if k.startswith(key[:4]))[:5] if len(key) >= 4 else []
        close = starts
    names = sorted({os.path.basename(index[k]) for k in close})
    raise FontNotFound("no font named %r was found%s" % (
        name, ("; similar fonts: %s" % ", ".join(names)) if names else
        " (%d font files searched)" % len(set(index.values()))))
