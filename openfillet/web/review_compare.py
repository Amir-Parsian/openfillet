"""What changed between two versions of a model: two snapshots (:mod:`openfillet.scene.snapshot`) compared.

Parts are paired by their FreeCAD name, which stays with an object through every version of a project. A
part that was deleted and made (or imported) again is a new part, so it shows as removed and added.

:func:`compare` returns what a person reads, as text, and for the 3D view the faces that only one of the
versions has::

    {"parts":      [{"name", "label", "status", "details": [[what, before, after], ...],
                     "before_faces"?: [3, ...], "after_faces"?: [...]}],     changed ones only
     "unchanged":  how many parts are the same,
     "parameters": [{"name", "label", "type", "status", "rows": [[name, before, after], ...]}],
     "totals":     [[what, before, after], ...],
     "notes":      [...]}

``status`` is ``added``, ``removed``, ``changed`` (its shape), ``moved`` (the same shape elsewhere) or
``edited`` (the same shape in the same place, with another name, material or colour).

Nothing here imports FreeCAD.
"""

from __future__ import annotations

import base64
import math
import sys
from array import array
from typing import Any, Dict, List, Tuple

from ..scene.properties import area, mass, point, size, volume

MAX_ROWS = 2000
ABSENT = "—"


def unpack(text: str, typecode: str) -> array:
    """A typed array from the little-endian base64 of ``scene.model.b64``."""
    values = array(typecode)
    values.frombytes(base64.b64decode(text or ""))
    if sys.byteorder == "big":  # pragma: no cover
        values.byteswap()
    return values


class _Box:
    def __init__(self, box: List[float]) -> None:
        self.XLength, self.YLength, self.ZLength = (box[i + 3] - box[i] for i in range(3))


def _close(a: float, b: float) -> bool:
    return math.isclose(a, b, rel_tol=1e-6, abs_tol=1e-6)


def _delta(before: float, after: float) -> str:
    if not before or _close(before, after):
        return ""
    change = 100.0 * (after - before) / before
    return " (%+.3g %%)" % change if abs(change) < 1000 else ""


def only_in_one(before: array, after: array, tol: float) -> Tuple[List[int], List[int]]:
    """The faces (from 0) that only the first and only the second set of marks has. A face is the same
    when its area and centre are, within ``tol`` mm."""
    cell = max(tol * 4, 1e-9)
    grid: Dict[Tuple[int, int, int], List[int]] = {}
    for i in range(len(before) // 4):
        key = tuple(int(math.floor(before[i * 4 + k] / cell)) for k in (1, 2, 3))
        grid.setdefault(key, []).append(i)  # type: ignore[arg-type]
    matched = set()
    new = []
    for j in range(len(after) // 4):
        size_, x, y, z = after[j * 4:j * 4 + 4]
        home = [int(math.floor(v / cell)) for v in (x, y, z)]
        found = None
        for dx in (0, -1, 1):
            for dy in (0, -1, 1):
                for dz in (0, -1, 1):
                    for i in grid.get((home[0] + dx, home[1] + dy, home[2] + dz), ()):
                        if i in matched or not math.isclose(before[i * 4], size_, rel_tol=1e-5, abs_tol=1e-6):
                            continue
                        if max(abs(before[i * 4 + 1] - x), abs(before[i * 4 + 2] - y),
                               abs(before[i * 4 + 3] - z)) <= tol:
                            found = i
                            break
                    if found is not None:
                        break
                if found is not None:
                    break
            if found is not None:
                break
        if found is None:
            new.append(j)
        else:
            matched.add(found)
    return [i for i in range(len(before) // 4) if i not in matched], new


def _part_details(a: Dict[str, Any], b: Dict[str, Any]) -> List[List[str]]:
    rows = []
    if a["label"] != b["label"]:
        rows.append(["Name", a["label"], b["label"]])
    size_a, size_b = size(_Box(a["box"])), size(_Box(b["box"]))
    if size_a != size_b:
        rows.append(["Size", size_a, size_b])
    if not _close(a["volume"], b["volume"]):
        rows.append(["Volume", volume(a["volume"]), volume(b["volume"]) + _delta(a["volume"], b["volume"])])
    if not _close(a["area"], b["area"]):
        rows.append(["Surface area", area(a["area"]), area(b["area"]) + _delta(a["area"], b["area"])])
    if (a["material"] or b["material"]) and a["material"] != b["material"]:
        rows.append(["Material", a["material"] or "none", b["material"] or "none"])
    if a["mass"] is not None or b["mass"] is not None:
        if a["mass"] is None or b["mass"] is None or not _close(a["mass"], b["mass"]):
            rows.append(["Mass", ABSENT if a["mass"] is None else mass(a["mass"]),
                         ABSENT if b["mass"] is None else mass(b["mass"]) + _delta(a["mass"] or 0.0, b["mass"])])
    if point(a["center"]) != point(b["center"]):
        rows.append(["Centre of mass", point(a["center"]), point(b["center"])])
    if a["counts"] != b["counts"]:
        rows.append(["Faces, edges"] + ["%d, %d" % (p["counts"][1], p["counts"][2]) for p in (a, b)])
    if a["color"] != b["color"]:
        rows.append(["Colour", a["color"], b["color"]])
    return rows


def _whole_part(p: Dict[str, Any], added: bool) -> List[List[str]]:
    rows = [["Size", size(_Box(p["box"]))], ["Volume", volume(p["volume"])]]
    if p["mass"] is not None:
        rows.append(["Mass", mass(p["mass"])])
    return [[name, ABSENT, value] if added else [name, value, ABSENT] for name, value in rows]


def _parts(before: Dict[str, Any], after: Dict[str, Any]) -> Tuple[List[Dict[str, Any]], int]:
    a = {p["name"]: p for p in before["parts"]}
    b = {p["name"]: p for p in after["parts"]}
    shown_a = {o["name"]: o for o in before["scene"]["objects"]}
    shown_b = {o["name"]: o for o in after["scene"]["objects"]}
    out, same = [], 0
    for name, p in b.items():
        old = a.get(name)
        if old is None:
            out.append({"name": name, "label": p["label"], "status": "added", "details": _whole_part(p, True)})
            continue
        item: Dict[str, Any] = {"name": name, "label": p["label"], "details": _part_details(old, p)}
        if old["shape"] != p["shape"]:
            # (a mesh has no faces to pair: it is shown whole, before and after)
            diagonal = math.sqrt(sum((p["box"][i + 3] - p["box"][i]) ** 2 for i in range(3)))
            tol = 1e-4 + 1e-6 * diagonal
            item["status"] = "changed"
            if shown_a[name]["kind"] == shown_b[name]["kind"] == "shape":
                item["before_faces"], item["after_faces"] = only_in_one(
                    unpack(shown_a[name]["face_marks"], "d"), unpack(shown_b[name]["face_marks"], "d"), tol)
        elif old["place"] != p["place"]:
            item["status"] = "moved"
        elif item["details"]:
            item["status"] = "edited"
        else:
            same += 1
            continue
        out.append(item)
    for name, p in a.items():
        if name not in b:
            out.append({"name": name, "label": p["label"], "status": "removed", "details": _whole_part(p, False)})
    order = {"added": 0, "removed": 1, "changed": 2, "moved": 3, "edited": 4}
    out.sort(key=lambda item: order[item["status"]])
    return out, same


def _pairs(rows: List[List[str]]) -> Dict[str, str]:
    """Rows by name; a name an object has twice (in two groups) gets a number."""
    out: Dict[str, str] = {}
    for name, value in rows:
        key, n = name, 2
        while key in out:
            key, n = "%s (%d)" % (name, n), n + 1
        out[key] = value
    return out


def _parameters(before: Dict[str, Any], after: Dict[str, Any]) -> Tuple[List[Dict[str, Any]], bool]:
    a = {o["name"]: o for o in before["objects"]}
    b = {o["name"]: o for o in after["objects"]}
    out: List[Dict[str, Any]] = []
    left = MAX_ROWS
    for name, o in b.items():
        old = a.get(name)
        if old is None:
            out.append({"name": name, "label": o["label"], "type": o["type"], "status": "added", "rows": []})
            continue
        was, now = _pairs(old["rows"]), _pairs(o["rows"])
        rows = [[key, was.get(key, ABSENT), now.get(key, ABSENT)]
                for key in list(now) + [k for k in was if k not in now] if was.get(key) != now.get(key)]
        if old["label"] != o["label"]:
            rows.insert(0, ["Name", old["label"], o["label"]])
        if rows and left > 0:
            out.append({"name": name, "label": o["label"], "type": o["type"], "status": "changed", "rows": rows[:left]})
        left -= len(rows)
    for name, o in a.items():
        if name not in b:
            out.append({"name": name, "label": o["label"], "type": o["type"], "status": "removed", "rows": []})
    return out, left < 0


def _totals(before: Dict[str, Any], after: Dict[str, Any]) -> List[List[str]]:
    a, b = before["totals"], after["totals"]

    def mass_text(t: Dict[str, Any], delta: str = "") -> str:
        if t["mass"] is None:
            return ABSENT
        some = " (%d without a material left out)" % t["no_material"] if t["no_material"] else ""
        return mass(t["mass"]) + delta + some

    comparable = a["mass"] and b["mass"] and not a["no_material"] and not b["no_material"]
    return [
        ["Parts", str(a["parts"]), str(b["parts"])],
        ["Size", a["size"] or ABSENT, b["size"] or ABSENT],
        ["Volume", volume(a["volume"]), volume(b["volume"]) + _delta(a["volume"], b["volume"])],
        ["Mass", mass_text(a), mass_text(b, _delta(a["mass"], b["mass"]) if comparable else "")],
    ]


def compare(before: Dict[str, Any], after: Dict[str, Any]) -> Dict[str, Any]:
    """What changed from the snapshot ``before`` to the snapshot ``after`` (see the module's docstring)."""
    parts, same = _parts(before, after)
    parameters, cut = _parameters(before, after)
    notes = []
    if before["totals"]["mass"] is None or after["totals"]["mass"] is None:
        notes.append("Mass needs a material: assign one to the parts to compare it.")
    if cut:
        notes.append("Only the first %d parameter changes are listed." % MAX_ROWS)
    if before["scene"]["coarsened"] or after["scene"]["coarsened"]:
        notes.append("The 3D view is simplified; the numbers are exact.")
    return {"parts": parts, "unchanged": same, "parameters": parameters, "totals": _totals(before, after),
            "notes": notes}
