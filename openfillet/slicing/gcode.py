"""Reading and changing sliced G-code: the layers, a pause or a filament change at a height, and what a
G-code file will do (size on the bed, layers, temperatures, filament, pauses).

Plain text G-code from PrusaSlicer, OrcaSlicer, Bambu Studio, ElegooSlicer and CuraEngine. The layers are
found from the slicers' layer comments (``;LAYER_CHANGE`` / ``;Z:``, ``; CHANGE_LAYER`` / ``; Z_HEIGHT:``,
``;LAYER:``) or, without them, from the heights the extruding moves are at.
"""

from __future__ import annotations

import hashlib
import io
import re
import zipfile
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

PAUSE_WORDS = ("M0", "M1", "M25", "M226", "M601", "M600", "PAUSE", "M400 U1")
DEFAULT_COMMANDS = {
    # firmware flavour -> (pause, filament change)
    "klipper": ("PAUSE", "M600"),
    "reprapfirmware": ("M226", "M600"),
    "reprap": ("M226", "M600"),
    "bambu": ("M400 U1", "M400 U1"),
    "marlin": ("M0", "M600"),
}
_MARKER = re.compile(r"^;\s*(LAYER_CHANGE|CHANGE_LAYER|LAYER:-?\d+)\s*$")
_Z_COMMENT = re.compile(r"^;\s*(?:Z|Z_HEIGHT):\s*([-\d.]+)")
_WORD = re.compile(r"([A-Z])\s*([-+]?(?:\d+\.?\d*|\.\d+))")


def commands_for(flavor: str, pause: str = "", color_change: str = "") -> Dict[str, str]:
    """The pause and filament change commands: the printer profile's own, else the firmware's usual ones."""
    key = (flavor or "marlin").strip().lower()
    known = next((v for k, v in DEFAULT_COMMANDS.items() if key.startswith(k)), DEFAULT_COMMANDS["marlin"])

    def usable(text: str) -> str:
        text = (text or "").strip().strip('"')
        return "" if "{" in text or "[" in text else text  # a template the slicer fills in

    return {"pause": usable(pause) or known[0], "color_change": usable(color_change) or known[1]}


def _words(line: str) -> Tuple[str, Dict[str, float]]:
    code = line.split(";", 1)[0].strip().upper()
    if not code:
        return "", {}
    head = code.split(None, 1)[0]
    rest = code[len(head):]
    return head, {k: float(v) for k, v in _WORD.findall(rest)}


def layers(lines: Sequence[str]) -> List[Tuple[int, float]]:
    """(index of the line a layer starts at, the layer's height) for every layer, lowest first."""
    marked: List[Tuple[int, Optional[float]]] = []
    for i, line in enumerate(lines):
        if line.startswith(";") and _MARKER.match(line.strip()):
            marked.append((i, None))
    out: List[Tuple[int, float]] = []
    if marked:
        for n, (start, _z) in enumerate(marked):
            end = marked[n + 1][0] if n + 1 < len(marked) else len(lines)
            z = None
            for line in lines[start + 1:end]:
                m = _Z_COMMENT.match(line.strip())
                if m:
                    z = float(m.group(1))
                    break
                head, w = _words(line)
                if head in ("G0", "G1") and "Z" in w:
                    z = w["Z"]
                    break
            if z is not None:
                out.append((start, z))
        return out
    # no layer comments: a layer starts where the head first goes up to a height it then extrudes at
    z, e, rel_e, top = 0.0, 0.0, False, -1e9
    pending: Optional[Tuple[int, float]] = None
    for i, line in enumerate(lines):
        head, w = _words(line)
        if head == "M83":
            rel_e = True
        elif head == "M82":
            rel_e = False
        elif head == "G92" and "E" in w:
            e = w["E"]
        elif head in ("G0", "G1", "G2", "G3"):
            if "Z" in w and w["Z"] > top + 1e-6 and w["Z"] != z:
                pending = (i, w["Z"])
            if "Z" in w:
                z = w["Z"]
            if "E" in w:
                de = w["E"] if rel_e else w["E"] - e
                if not rel_e:
                    e = w["E"]
                if de > 0 and ("X" in w or "Y" in w) and pending is not None and abs(pending[1] - z) < 1e-6:
                    out.append(pending)
                    top = z
                    pending = None
    return out


def insert_at_heights(lines: List[str], events: Sequence[Tuple[float, str, str]]) -> Tuple[List[str], List[Dict[str, Any]]]:
    """Put each event's command (``(height, kind, command)``) before the first layer that prints above the
    height, so everything up to it is printed when the printer stops. Returns the new lines and, per event,
    where it went (or why it did not)."""
    found = layers(lines)
    placed: List[Dict[str, Any]] = []
    inserts: Dict[int, List[str]] = {}
    for height, kind, command in events:
        row: Dict[str, Any] = {"at": round(height, 3), "kind": kind, "command": command}
        target = next(((i, z) for i, z in found if z > height + 1e-6), None)
        if target is None:
            row["skipped"] = "above the last layer (%.2f mm)" % (found[-1][1] if found else 0.0)
        elif target == found[0]:
            row["skipped"] = "below the first layer"
        else:
            prev = found[found.index(target) - 1][1]
            row["after_layer_z"] = round(prev, 3)
            row["layer"] = found.index(target)
            text = "; %s at %.2f mm (OpenFillet)" % ("pause" if kind == "pause" else "filament change", height)
            inserts.setdefault(target[0], []).extend([text] + command.split("\\n"))
        placed.append(row)
    if not inserts:
        return lines, placed
    out: List[str] = []
    for i, line in enumerate(lines):
        if i in inserts:
            out.extend(inserts[i])
        out.append(line)
    return out, placed


def insert_in_file(path: str, events: Sequence[Tuple[float, str, str]]) -> List[Dict[str, Any]]:
    """insert_at_heights on a text G-code file, in place."""
    with open(path, encoding="utf-8", errors="surrogateescape", newline="") as fh:
        text = fh.read()
    nl = "\r\n" if "\r\n" in text[:4096] else "\n"
    new, placed = insert_at_heights(text.split(nl), events)
    if any("layer" in p for p in placed):
        with open(path, "w", encoding="utf-8", errors="surrogateescape", newline="") as fh:
            fh.write(nl.join(new))
    return placed


def insert_in_3mf(path: str, events: Sequence[Tuple[float, str, str]]) -> List[Dict[str, Any]]:
    """insert_at_heights on every plate G-code inside a Bambu/Orca ``.gcode.3mf``, updating its MD5 files."""
    with zipfile.ZipFile(path) as zf:
        entries = [(info, zf.read(info.filename)) for info in zf.infolist()]
    names = {info.filename for info, _ in entries}
    changed: Dict[str, bytes] = {}
    placed: List[Dict[str, Any]] = []
    for info, data in entries:
        name = info.filename
        if name.lower().startswith("metadata/plate_") and name.lower().endswith(".gcode"):
            text = data.decode("utf-8", "surrogateescape")
            nl = "\r\n" if "\r\n" in text[:4096] else "\n"
            new, rows = insert_at_heights(text.split(nl), events)
            placed = placed or rows
            if any("layer" in p for p in rows):
                blob = nl.join(new).encode("utf-8", "surrogateescape")
                changed[name] = blob
                if name + ".md5" in names:
                    changed[name + ".md5"] = hashlib.md5(blob).hexdigest().upper().encode("ascii")
    if changed:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            for info, data in entries:
                zf.writestr(info, changed.get(info.filename, data))
        with open(path, "wb") as fh:
            fh.write(buf.getvalue())
    return placed


# ----------------------------------------------------------------------
# what a G-code file does
# ----------------------------------------------------------------------

def analyze(lines: Iterable[str]) -> Dict[str, Any]:
    """Read the moves: where it extrudes (x, y extents and heights), filament pushed, temperatures, tools,
    pauses and fan; and the slicer's comments in the first lines. With layer comments, the size counts from
    the first layer on, so a purge line in the start G-code is left out."""
    x = y = z = e = 0.0
    abs_xyz, rel_e = True, False
    # extents and heights before the first layer comment [0] and after it [1]
    box = [[[1e18, 1e18], [-1e18, -1e18]], [[1e18, 1e18], [-1e18, -1e18]]]
    seen: List[Dict[float, int]] = [{}, {}]
    part = 0
    filament = 0.0
    temps: Dict[str, List[float]] = {"nozzle": [], "bed": []}
    tools: List[int] = []
    pauses: List[Dict[str, Any]] = []
    fan = 0.0
    lines_read = moves = 0
    header: List[str] = []
    for raw in lines:
        lines_read += 1
        line = raw.strip()
        if not line:
            continue
        if line.startswith(";"):
            if len(header) < 400:
                header.append(line)
            if not part and _MARKER.match(line):
                part = 1
            continue
        code = line.split(";", 1)[0].strip()
        upper = code.upper()
        if upper == "PAUSE" or upper.startswith("PAUSE ") or upper.startswith("M400 U1"):
            pauses.append({"command": code, "z": round(z, 3)})
            continue
        head, w = _words(code)
        if not head:
            continue
        if head in ("G0", "G1", "G2", "G3"):
            moves += 1
            nx = (w["X"] if abs_xyz else x + w["X"]) if "X" in w else x
            ny = (w["Y"] if abs_xyz else y + w["Y"]) if "Y" in w else y
            nz = (w["Z"] if abs_xyz else z + w["Z"]) if "Z" in w else z
            if "E" in w:
                de = w["E"] if rel_e else w["E"] - e
                if not rel_e:
                    e = w["E"]
                filament += de
                if de > 0 and (nx != x or ny != y):
                    lo, hi = box[part]
                    for px, py in ((x, y), (nx, ny)):
                        lo[0], lo[1] = min(lo[0], px), min(lo[1], py)
                        hi[0], hi[1] = max(hi[0], px), max(hi[1], py)
                    key = round(nz, 3)
                    seen[part][key] = seen[part].get(key, 0) + 1
            x, y, z = nx, ny, nz
        elif head == "G90":
            abs_xyz = True
        elif head == "G91":
            abs_xyz = False
        elif head == "M82":
            rel_e = False
        elif head == "M83":
            rel_e = True
        elif head == "G92":
            if "E" in w:
                e = w["E"]
            x, y, z = w.get("X", x), w.get("Y", y), w.get("Z", z)
        elif head in ("M104", "M109") and "S" in w:
            temps["nozzle"].append(w["S"])
        elif head in ("M140", "M190") and "S" in w:
            temps["bed"].append(w["S"])
        elif head == "M106":
            fan = max(fan, w.get("S", 255.0))
        elif re.match(r"^T\d+$", head):
            t = int(head[1:])
            if t not in tools:
                tools.append(t)
        elif head in ("M0", "M1", "M25", "M226", "M601", "M600"):
            pauses.append({"command": head, "z": round(z, 3)})
    lo, hi = box[part]
    heights = seen[part]
    # heights with only a little extrusion (a wipe, a purge on a lifted nozzle) are not layers
    printed = sorted(h for h, n in heights.items() if n >= 2 and h > 0)
    steps = [round(b - a, 3) for a, b in zip(printed, printed[1:]) if b - a > 1e-4]
    common = max(set(steps), key=steps.count) if steps else None
    out: Dict[str, Any] = {"lines": lines_read, "moves": moves, "header": header}
    if printed:
        out.update(layers=len(printed), first_layer_mm=printed[0], height_mm=printed[-1],
                   layer_height_mm=common, extents_mm={"x": [round(lo[0], 2), round(hi[0], 2)],
                                                       "y": [round(lo[1], 2), round(hi[1], 2)]},
                   size_mm=[round(hi[0] - lo[0], 2), round(hi[1] - lo[1], 2), printed[-1]])
    out["filament_mm"] = round(filament, 1)
    if temps["nozzle"]:
        out["nozzle_c"] = {"first": temps["nozzle"][0], "max": max(temps["nozzle"])}
    if temps["bed"]:
        out["bed_c"] = {"first": temps["bed"][0], "max": max(temps["bed"])}
    if tools:
        out["tools"] = tools
    if pauses:
        out["pauses"] = pauses
    out["fan_max_percent"] = round(fan / 255.0 * 100.0)
    return out


def bed_problems(info: Dict[str, Any], volume: Sequence[float], origin_center: bool = False) -> List[str]:
    """What of the extrusion lies outside a build volume ``[x, y, z]`` (bed corner at 0, 0, or centred)."""
    if "extents_mm" not in info:
        return ["no extruding moves found"]
    out = []
    for i, axis in enumerate("xy"):
        a, b = info["extents_mm"][axis]
        lo, hi = (-volume[i] / 2.0, volume[i] / 2.0) if origin_center else (0.0, volume[i])
        if a < lo - 1.0 or b > hi + 1.0:
            out.append("%s from %.1f to %.1f mm is outside the bed (%.0f to %.0f mm)" % (axis.upper(), a, b, lo, hi))
    if info["height_mm"] > volume[2] + 0.01:
        out.append("%.1f mm tall, the printer takes %.0f mm" % (info["height_mm"], volume[2]))
    return out
