"""More from feature recognition (``recognize_features``): what kind of part a solid is and the stock it
is made from, the profile of a turned part with its grooves, sheet metal thickness and bends, draft and
undercuts for a pull direction, the wall around each hole, which holes line up with a mating part's,
hole positions from a datum, which feature a face belongs to, and a report file.

The rules are plain functions of numbers (unit-tested without FreeCAD); the ``*_of`` functions read
them off a solid. See docs/feature-recognition.md.
"""

from __future__ import annotations

import csv
import io
import math
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .registry import ToolError

KINDS = ("holes", "fillets", "chamfers", "pockets", "cutouts", "bosses", "thin_walls", "part")
PART_KINDS = ("sheet_metal", "turned", "plate", "prismatic", "freeform")
PLATE_RATIO = 0.25  # thickness / next size for a plate
SHEET_TOL = 0.2  # volume = area x thickness / 2 within this for a sheet
PLANAR_SHARE = 0.5  # share of flat surface for a prismatic part
STOCK_ALLOWANCE = 3.0  # mm per side on a block or a plate's outline (as cost estimates use)
BAR_ALLOWANCE = 1.0  # mm on the diameter before rounding up to a bar
PART_OFF = 3.0  # mm of bar per part for facing and parting off
# common plate and sheet thicknesses, mm
PLATE_THICKNESSES = [0.5, 0.8, 1.0, 1.2, 1.5, 2.0, 2.5, 3.0, 4.0, 5.0, 6.0, 8.0, 10.0, 12.0, 15.0, 16.0, 20.0, 25.0,
                     30.0, 35.0, 40.0, 45.0, 50.0, 60.0, 70.0, 80.0, 90.0, 100.0]
GROOVE_RATIO = 0.3  # a narrow step: width at most this x the smaller neighbour's diameter
CHAMFER_LENGTH = 3.0  # a cone this short (mm) at an end or shoulder is a chamfer, longer a taper
ALIGN_TOL = 0.05  # mm: hole axes this close line up
NEAR_FACTOR = 0.5  # an axis within this x the smaller diameter is a misaligned hole, further a different one
THIN_HOLE_WALL = 0.5  # x diameter: less material than this around a hole is noted
MAX_WALL_HOLES = 200
MAX_DRAFT_FACES = 600

Vec = Tuple[float, float, float]


def _fmt(x: float) -> str:
    return ("%.3f" % x).rstrip("0").rstrip(".") if abs(x - round(x)) > 1e-9 else "%d" % int(round(x))


def _r(x: float, nd: int = 4) -> float:
    v = round(float(x), nd)
    return 0.0 if v == 0 else v


def _sub(a: Sequence[float], b: Sequence[float]) -> Vec:
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _dot(a: Sequence[float], b: Sequence[float]) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _unit(a: Sequence[float]) -> Vec:
    n = math.sqrt(_dot(a, a))
    if n < 1e-12:
        raise ToolError("the direction has no length")
    return (a[0] / n, a[1] / n, a[2] / n)


# ----------------------------------------------------------------------------------------------
# choosing what to report, faces, datums
# ----------------------------------------------------------------------------------------------

def check_only(only: Optional[Sequence[str]]) -> Optional[set]:
    if not only:
        return None
    out = set()
    for k in only:
        k = str(k).strip().lower().replace(" ", "_")
        k = {"hole": "holes", "fillet": "fillets", "chamfer": "chamfers", "pocket": "pockets", "slots": "pockets",
             "cut-outs": "cutouts", "cutout": "cutouts", "boss": "bosses", "walls": "thin_walls"}.get(k, k)
        if k not in KINDS:
            raise ToolError("only: %r is not a feature kind; use %s" % (k, ", ".join(KINDS)))
        out.add(k)
    return out


def _face_lists(value: Any) -> List[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, (list, tuple)):
        out: List[str] = []
        for v in value:
            out.extend(_face_lists(v))
        return out
    return []


def features_with_face(out: Dict[str, Any], face: str) -> List[Dict[str, Any]]:
    """The features of a recognize_features result whose faces include ``face`` ('Face12')."""
    face = face.strip()
    if not face.lower().startswith("face") or not face[4:].isdigit():
        raise ToolError("face: give a face name such as 'Face12'")
    face = "Face" + face[4:]
    found = []
    for kind in ("holes", "fillets", "chamfers", "pockets", "cutouts", "bosses", "thin_walls"):
        for n, row in enumerate(out.get(kind) or []):
            names: List[str] = []
            for key in ("faces", "floor", "walls", "in", "on", "face"):
                names.extend(_face_lists(row.get(key)))
            if face in names:
                hit = {"feature": kind[:-1] if kind != "thin_walls" else "thin wall"}
                hit["id"] = row.get("id") or "%s %d" % (hit["feature"], n + 1)
                for key in ("standard", "kind", "radius", "size", "diameter", "depth", "thickness"):
                    if key in row:
                        hit[key] = row[key]
                found.append(hit)
    return found


def datum_point(choice: str, bbox: Tuple[Sequence[float], Sequence[float]]) -> Vec:
    lo, hi = bbox
    if choice == "corner":
        return (lo[0], lo[1], lo[2])
    if choice == "center":
        return tuple(0.5 * (lo[i] + hi[i]) for i in range(3))  # type: ignore[return-value]
    raise ToolError("datum: corner or center")


def from_datum(points: Sequence[Sequence[float]], origin: Sequence[float]) -> List[List[float]]:
    return [[_r(c, 4) for c in _sub(p, origin)] for p in points]


# ----------------------------------------------------------------------------------------------
# what kind of part, and its stock
# ----------------------------------------------------------------------------------------------

def is_sheet(volume: float, area: float, thickness: Optional[float]) -> bool:
    """A sheet's volume is close to half its area times its thickness (the edges are small)."""
    if not thickness or volume <= 0:
        return False
    return abs(area * thickness / 2.0 - volume) <= SHEET_TOL * volume


def classify(dims: Sequence[float], turned_share: float, turned_min: float, planar_share: float,
             thickness: Optional[float], bends: int, sheet: bool) -> str:
    """sheet_metal, turned, plate, prismatic or freeform; ``dims`` the bounding box sizes."""
    small, middle = sorted(dims)[:2]
    if bends and sheet:
        return "sheet_metal"
    if turned_share >= turned_min:
        return "turned"
    if thickness and abs(thickness - small) <= 1e-3 * max(1.0, small) and small <= PLATE_RATIO * middle:
        return "plate"
    if planar_share >= PLANAR_SHARE:
        return "prismatic"
    return "freeform"


def plate_thickness(t: float) -> float:
    for s in PLATE_THICKNESSES:
        if s >= t - 1e-6:
            return s
    return float(10 * math.ceil(t / 10.0 - 1e-9))


def stock(kind: str, dims: Sequence[float], diameter: float = 0.0, length: float = 0.0,
          thickness: Optional[float] = None, bar_size=None) -> Dict[str, Any]:
    """The stock a part of this kind is made from: a bar, a plate or sheet, or a block (rough sizes)."""
    if kind == "turned":
        d = bar_size(diameter + BAR_ALLOWANCE) if bar_size else math.ceil(diameter + BAR_ALLOWANCE)
        return {"form": "round bar", "diameter": _r(d, 2), "length": _r(math.ceil(length + PART_OFF), 2),
                "text": "round bar %s x %s" % (_fmt(d), _fmt(math.ceil(length + PART_OFF)))}
    if kind in ("plate", "sheet_metal") and thickness:
        t = plate_thickness(thickness)
        if kind == "sheet_metal":
            return {"form": "sheet", "thickness": _r(t, 3),
                    "text": "sheet %s thick (blank: the flat pattern, unfold_sheet_metal)" % _fmt(t)}
        big = sorted(dims)[1:]
        size = [math.ceil(x + 2 * STOCK_ALLOWANCE) for x in reversed(big)]
        return {"form": "plate", "thickness": _r(t, 3), "size": size,
                "text": "plate %s thick, %s x %s" % (_fmt(t), _fmt(size[0]), _fmt(size[1]))}
    size = [math.ceil(x + 2 * STOCK_ALLOWANCE) for x in dims]
    return {"form": "block", "size": size, "text": "block %s x %s x %s" % tuple(_fmt(x) for x in size)}


# ----------------------------------------------------------------------------------------------
# turned profile
# ----------------------------------------------------------------------------------------------

def profile(segments: Sequence[Tuple[str, float, float, float, float]], tol: float = 1e-3) -> Dict[str, Any]:
    """The outside of a turned part along its axis from (kind, z0, z1, d0, d1) segments (cylinders and
    cones; d0 and d1 the diameters at z0 and z1): the diameters with their lengths, grooves, chamfers and
    tapers."""
    segs = sorted(((k, min(z0, z1), max(z0, z1), d0 if z0 <= z1 else d1, d1 if z0 <= z1 else d0)
                   for k, z0, z1, d0, d1 in segments), key=lambda s: (s[1], s[2]))
    if not segs:
        return {}
    start = min(s[1] for s in segs)
    end = max(s[2] for s in segs)
    cyl: List[Dict[str, Any]] = []
    for k, z0, z1, d0, _d1 in segs:
        if k != "cylinder":
            continue
        if cyl and abs(cyl[-1]["diameter"] - d0) <= tol and z0 <= cyl[-1]["_z1"] + tol:
            cyl[-1]["_z1"] = max(cyl[-1]["_z1"], z1)  # the same diameter split in two faces
            continue
        cyl.append({"diameter": _r(d0, 4), "_z0": z0, "_z1": z1})
    steps = []
    for c in cyl:
        steps.append({"diameter": c["diameter"], "from": _r(c["_z0"] - start, 4), "to": _r(c["_z1"] - start, 4),
                      "length": _r(c["_z1"] - c["_z0"], 4)})
    grooves = []
    for i in range(1, len(steps) - 1):
        s, a, b = steps[i], steps[i - 1], steps[i + 1]
        near = min(a["diameter"], b["diameter"])
        if s["diameter"] < near - tol and s["length"] <= GROOVE_RATIO * near \
                and abs(a["to"] - s["from"]) <= max(tol, 0.5 * s["length"]) \
                and abs(s["to"] - b["from"]) <= max(tol, 0.5 * s["length"]):
            grooves.append({"diameter": s["diameter"], "width": s["length"], "depth": _r((near - s["diameter"]) / 2, 4),
                            "at": s["from"]})
    groove_at = {g["at"] for g in grooves}
    chamfers, tapers = [], []
    for k, z0, z1, d0, d1 in segs:
        if k != "cone":
            continue
        row = {"from": _r(z0 - start, 4), "to": _r(z1 - start, 4), "diameters": [_r(d0, 4), _r(d1, 4)]}
        if z1 - z0 <= CHAMFER_LENGTH + tol:
            row["size"] = _r(z1 - z0, 4)
            chamfers.append(row)
        else:
            row["length"] = _r(z1 - z0, 4)
            tapers.append(row)
    out: Dict[str, Any] = {"length": _r(end - start, 4),
                           "diameters": [s for s in steps if s["from"] not in groove_at]}
    if grooves:
        out["grooves"] = grooves
    if chamfers:
        out["chamfers"] = chamfers
    if tapers:
        out["tapers"] = tapers
    return out


def describe_profile(p: Dict[str, Any]) -> str:
    if not p:
        return ""
    ds = ", ".join("D%s x %s" % (_fmt(s["diameter"]), _fmt(s["length"])) for s in p["diameters"])
    text = "turned %s long: %s" % (_fmt(p["length"]), ds)
    if p.get("grooves"):
        text += "; %d groove(s) %s" % (len(p["grooves"]), ", ".join(
            "%s wide to D%s" % (_fmt(g["width"]), _fmt(g["diameter"])) for g in p["grooves"]))
    return text


# ----------------------------------------------------------------------------------------------
# sheet metal
# ----------------------------------------------------------------------------------------------

def bend_groups(pairs: Sequence[Tuple[float, float]]) -> List[Dict[str, Any]]:
    """(inner radius, angle degrees) per bend -> groups with a count."""
    out: Dict[Tuple[float, float], int] = {}
    for radius, angle in pairs:
        key = (_r(radius, 3), _r(angle, 1))
        out[key] = out.get(key, 0) + 1
    return [{"radius": k[0], "angle": k[1], "count": n} for k, n in sorted(out.items())]


# ----------------------------------------------------------------------------------------------
# draft
# ----------------------------------------------------------------------------------------------

def draft_angle(normal: Sequence[float], pull: Sequence[float]) -> float:
    """Degrees between a face and the pull direction: 0 for a wall along it, 90 for a face across it."""
    c = max(-1.0, min(1.0, _dot(_unit(normal), _unit(pull))))
    return math.degrees(math.asin(abs(c)))


def draft_summary(rows: Sequence[Dict[str, Any]], min_draft: float, pull: Sequence[float]) -> Dict[str, Any]:
    """rows: {face, angle (smallest on the face), undercut (bool)}."""
    none = [r["face"] for r in rows if r["angle"] < 0.01]
    low = [{"face": r["face"], "angle": _r(r["angle"], 2)} for r in rows if 0.01 <= r["angle"] < min_draft - 1e-9]
    under = [r["face"] for r in rows if r.get("undercut")]
    out: Dict[str, Any] = {"pull": [_r(c, 4) for c in _unit(pull)], "min_draft": min_draft,
                           "no_draft": none, "low_draft": low, "undercuts": under}
    bits = []
    if none:
        bits.append("%d face(s) without draft" % len(none))
    if low:
        bits.append("%d with less than %s°" % (len(low), _fmt(min_draft)))
    if under:
        bits.append("%d undercut" % len(under))
    out["ok"] = not bits
    out["text"] = ("draft: " + ", ".join(bits)) if bits else "draft: every face has at least %s°" % _fmt(min_draft)
    return out


# ----------------------------------------------------------------------------------------------
# walls around holes
# ----------------------------------------------------------------------------------------------

def box_gap(a: Sequence[float], b: Sequence[float]) -> float:
    """Distance between two boxes (xmin, ymin, zmin, xmax, ymax, zmax); 0 when they overlap."""
    s = 0.0
    for i in range(3):
        d = max(a[i] - b[i + 3], b[i] - a[i + 3], 0.0)
        s += d * d
    return math.sqrt(s)


def hole_wall_note(row: Dict[str, Any]) -> Optional[str]:
    wall = row.get("wall")
    if wall and wall["min"] < THIN_HOLE_WALL * row["diameter"]:
        return "%s: only %s mm of material next to the hole (%s); less than half its diameter" % (
            row["id"], _fmt(wall["min"]), wall["to"])
    return None


# ----------------------------------------------------------------------------------------------
# mating parts
# ----------------------------------------------------------------------------------------------

def line_offset(p: Sequence[float], q: Sequence[float], d: Sequence[float]) -> float:
    """Distance from point p to the line through q along unit d."""
    v = _sub(p, q)
    t = _dot(v, d)
    w = (v[0] - d[0] * t, v[1] - d[1] * t, v[2] - d[2] * t)
    return math.sqrt(_dot(w, w))


def _size(row: Dict[str, Any]) -> Optional[str]:
    m = row.get("_match") or {}
    return m.get("size")


def fit_text(a: Dict[str, Any], b: Dict[str, Any]) -> Tuple[bool, str]:
    """Whether a hole of this part and one of the mating part make a fastening, and how."""
    ka, kb = a.get("kind"), b.get("kind")
    sa, sb = _size(a), _size(b)
    la = a.get("standard") or "%s mm" % _fmt(a["diameter"])
    lb = b.get("standard") or "%s mm" % _fmt(b["diameter"])
    if ka == "clearance" and kb == "tapped" or ka == "tapped" and kb == "clearance":
        if sa == sb:
            return True, "%s screw through the clearance hole into the tapped one" % sa
        return False, "sizes differ: %s and %s" % (la, lb)
    if ka == "clearance" and kb == "clearance":
        if sa == sb:
            return True, "%s bolt and nut through both" % sa
        return True, "a bolt for the smaller: %s and %s" % (la, lb)
    if ka == "tapped" and kb == "tapped":
        return False, "both are tapped (%s, %s): a stud, or one should be a clearance hole" % (la, lb)
    if abs(a["diameter"] - b["diameter"]) <= 0.01:
        return True, "same diameter, %s mm (a dowel or pin)" % _fmt(a["diameter"])
    return True, "%s and %s" % (la, lb)


def match_holes(mine: Sequence[Dict[str, Any]], theirs: Sequence[Dict[str, Any]],
                tol: float = ALIGN_TOL) -> Dict[str, Any]:
    """Pair each hole of ``mine`` with a hole of ``theirs`` on a common axis. Rows have id, positions,
    axis, diameter, kind, standard, _match. Returns pairs (by group), misaligned and unmatched holes."""
    others = []
    for row in theirs:
        d = _unit(row["axis"])
        for p in row["positions"]:
            others.append((row, tuple(p), d))
    pairs: Dict[Tuple[str, str], Dict[str, Any]] = {}
    misaligned, unmatched = [], []
    used = set()
    for row in mine:
        d = _unit(row["axis"])
        for p in row["positions"]:
            best = None
            for j, (orow, q, e) in enumerate(others):
                if j in used or abs(abs(_dot(d, e)) - 1.0) > 1e-4:
                    continue
                off = line_offset(q, p, d)
                if best is None or off < best[0]:
                    best = (off, j)
            if best is None:
                unmatched.append({"id": row["id"], "position": list(p)})
                continue
            off, j = best
            orow, q, _e = others[j]
            limit = NEAR_FACTOR * min(row["diameter"], orow["diameter"])
            if off <= tol:
                used.add(j)
                key = (row["id"], orow["id"])
                if key not in pairs:
                    ok, text = fit_text(row, orow)
                    pairs[key] = {"hole": row["id"], "mate": orow["id"], "count": 0, "fits": ok, "fit": text}
                pairs[key]["count"] += 1
            elif off <= limit:
                used.add(j)
                misaligned.append({"hole": row["id"], "mate": orow["id"], "position": [_r(c, 4) for c in p],
                                   "off_by": _r(off, 4)})
            else:
                unmatched.append({"id": row["id"], "position": [_r(c, 4) for c in p]})
    left = [{"id": others[j][0]["id"], "position": [_r(c, 4) for c in others[j][1]]}
            for j in range(len(others)) if j not in used]
    out = {"pairs": list(pairs.values()), "misaligned": misaligned, "unmatched": unmatched, "mate_unmatched": left}
    bits = ["%d x %s on %s: %s" % (p["count"], p["hole"], p["mate"], p["fit"]) for p in out["pairs"]]
    if misaligned:
        bits.append("%d misaligned (up to %s mm)" % (len(misaligned), _fmt(max(m["off_by"] for m in misaligned))))
    if unmatched:
        bits.append("%d with no hole opposite" % len(unmatched))
    if left:
        bits.append("%d of the mate's holes with none opposite" % len(left))
    if any(not p["fits"] for p in out["pairs"]):
        bits.append("check the sizes")
    out["text"] = "; ".join(bits) or "no holes"
    return out


# ----------------------------------------------------------------------------------------------
# report
# ----------------------------------------------------------------------------------------------

def _pattern_text(row: Dict[str, Any]) -> str:
    from .recognition import describe_pattern

    return describe_pattern(row.get("pattern"))


def report_rows(out: Dict[str, Any]) -> List[List[str]]:
    """Feature, Id, Count, Size, Details, Faces."""
    rows: List[List[str]] = []
    for h in out.get("holes") or []:
        size = h.get("standard") or "%s mm" % _fmt(h["diameter"])
        bits = [h["type"], "through" if h["through"] else "%s deep" % _fmt(h.get("depth") or 0)]
        if h.get("head"):
            bits.append("%s D%s" % (h["head"]["type"], _fmt(h["head"]["diameter"])))
        if h.get("wall"):
            bits.append("wall %s" % _fmt(h["wall"]["min"]))
        pat = _pattern_text(h)
        if pat:
            bits.append(pat)
        bits.append("at " + " ".join("(%s)" % ", ".join(_fmt(c) for c in p) for p in h["positions"]))
        rows.append(["hole", h["id"], str(h["count"]), size, "; ".join(bits), " ".join(_face_lists(h.get("faces")))])
    for f in out.get("fillets") or []:
        rows.append(["fillet", "", str(f["count"]), "R%s" % _fmt(f["radius"]), "%s %s" % (f["kind"], f["shape"]),
                     " ".join(f["faces"])])
    for c in out.get("chamfers") or []:
        size = c["size"] if not isinstance(c["size"], list) else "x".join(_fmt(s) for s in c["size"])
        rows.append(["chamfer", "", str(c["count"]), str(size) if isinstance(size, str) else _fmt(size),
                     "", " ".join(_face_lists(c.get("faces")))])
    for p in out.get("pockets") or []:
        rows.append([p["kind"], "", "1", "%s x %s" % (_fmt(p["size"][0]), _fmt(p["size"][1])),
                     "%s%s deep" % ("open, " if p.get("open") else "", _fmt(p["depth"])),
                     " ".join(_face_lists(p.get("floor")))])
    for c in out.get("cutouts") or []:
        rows.append(["cut-out", c["kind"], "1", "%s x %s" % (_fmt(c["size"][0]), _fmt(c["size"][1])), "through",
                     " ".join(_face_lists(c.get("in")))])
    for b in out.get("bosses") or []:
        size = "D%s" % _fmt(b["diameter"]) if b.get("diameter") else "%s x %s" % (_fmt(b["size"][0]),
                                                                                 _fmt(b["size"][1]))
        rows.append(["boss", b["kind"], "1", size, "%s high" % _fmt(b["height"]) if b.get("height") else "",
                     " ".join(_face_lists(b.get("on")))])
    for w in out.get("thin_walls") or []:
        rows.append(["thin wall", "", "1", _fmt(w["thickness"]), "", " ".join(w["faces"])])
    part = out.get("part")
    if part:
        rows.append(["part", part["kind"], "1", " x ".join(_fmt(x) for x in part["size"]),
                     part["stock"]["text"], ""])
    return rows


HEADER = ["Feature", "Id", "Count", "Size", "Details", "Faces"]


def report_csv(out: Dict[str, Any]) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(HEADER)
    w.writerows(report_rows(out))
    return buf.getvalue()


def report_markdown(out: Dict[str, Any], title: str = "") -> str:
    lines = ["# Features of %s" % title if title else "# Features", ""]
    for s in out.get("summary") or []:
        lines.append("- " + s)
    lines += ["", "| " + " | ".join(HEADER) + " |", "|" + "|".join("---" for _ in HEADER) + "|"]
    for row in report_rows(out):
        lines.append("| " + " | ".join(c.replace("|", "\\|") for c in row) + " |")
    return "\n".join(lines) + "\n"


# ----------------------------------------------------------------------------------------------
# reading them off a solid (FreeCAD)
# ----------------------------------------------------------------------------------------------

def _v(p) -> Vec:
    return (float(p.x), float(p.y), float(p.z))


def _bb(shape) -> Tuple[float, ...]:
    b = shape.BoundBox
    return (b.XMin, b.YMin, b.ZMin, b.XMax, b.YMax, b.ZMax)


def part_of(App, topo) -> Dict[str, Any]:
    """The part's kind, size and stock, with the turned profile or the sheet thickness and bends."""
    from . import turning
    from .cost_tools import _face_info
    from .costing import bar_size
    from .sheet_metal_unfold import _base_face, _thickness

    solid, faces = topo.solid, topo.faces
    bb = solid.BoundBox
    dims = [bb.XLength, bb.YLength, bb.ZLength]
    tol = max(1e-4, 1e-5 * bb.DiagonalLength)
    infos = [_face_info(f) for f in faces]
    turned = turning.analyse(infos, tol)
    area = sum(f.Area for f in faces) or 1.0
    planar = sum(f.Area for f in faces if type(f.Surface).__name__ == "Plane") / area
    try:
        thickness: Optional[float] = _thickness(faces, _base_face(faces))
    except ToolError:
        thickness = None
    bends = bends_of(App, topo, thickness) if thickness else []
    sheet = is_sheet(solid.Volume, solid.Area, thickness)
    kind = classify(dims, turned.get("share", 0.0), turning.TURNED_SHARE, planar, thickness, len(bends), sheet)
    out: Dict[str, Any] = {"kind": kind, "size": [_r(x, 3) for x in dims], "volume": _r(solid.Volume, 2),
                           "flat_share": _r(planar, 3), "turned_share": _r(turned.get("share", 0.0), 3)}
    diameter = length = 0.0
    if kind == "turned":
        prof, diameter, length = profile_of(App, topo, turned)
        out["axis"] = [_r(c, 6) for c in turned["direction"]]
        out["turned"] = prof
    if kind in ("plate", "sheet_metal") and thickness:
        out["thickness"] = _r(thickness, 4)
    if kind == "sheet_metal":
        out["bends"] = bend_groups(bends)
    out["stock"] = stock(kind, dims, diameter, length, thickness, bar_size)
    return out


def profile_of(App, topo, turned: Dict[str, Any]) -> Tuple[Dict[str, Any], float, float]:
    """The outside profile along the turning axis; with the largest diameter and the length."""
    from .recognition_tools import _axial_extent

    d = App.Vector(*turned["direction"])
    o = App.Vector(*turned["point"])
    segs = []
    for i in turned["turned_faces"]:
        f = topo.faces[i]
        k = type(f.Surface).__name__
        if k not in ("Cylinder", "Cone") or topo.concave_surface(i):
            continue
        z0, z1, samples = _axial_extent(f, o, d)
        span = max(1e-6, z1 - z0)
        r0 = [rad for z, rad in samples if abs(z - z0) <= 1e-3 * span + 1e-6]
        r1 = [rad for z, rad in samples if abs(z - z1) <= 1e-3 * span + 1e-6]
        if k == "Cylinder":
            r0 = r1 = [f.Surface.Radius]
        segs.append(("cylinder" if k == "Cylinder" else "cone", z0, z1, 2 * max(r0 or [0.0]), 2 * max(r1 or [0.0])))
    zs = []
    for v in topo.solid.Vertexes:
        zs.append((v.Point - o).dot(d))
    length = (max(zs) - min(zs)) if zs else 0.0
    prof = profile(segs)
    if prof:
        # measured from the end of the part, not of the first turned face
        shift = min(s[1] for s in segs) - min(zs)
        if abs(shift) > 1e-9:
            for key in ("diameters", "grooves", "chamfers", "tapers"):
                for row in prof.get(key, []):
                    for k2 in ("from", "to", "at"):
                        if k2 in row:
                            row[k2] = _r(row[k2] + shift, 4)
        prof["length"] = _r(length, 4)
    diameter = max([s[3] for s in segs] + [s[4] for s in segs] + [0.0])
    return prof, diameter, length


def bends_of(App, topo, t: float) -> List[Tuple[float, float]]:
    """(inner radius, angle) of each bend: two partial cylinders on one axis, ``t`` apart in radius."""
    cyl = []
    for i, f in enumerate(topo.faces):
        if type(f.Surface).__name__ != "Cylinder":
            continue
        u0, u1, _v0, _v1 = f.ParameterRange
        if u1 - u0 >= 2 * math.pi - 1e-3:
            continue
        s = f.Surface
        cyl.append((i, s.Radius, s.Axis, s.Center, u1 - u0))
    out = []
    used = set()
    for a, ra, axa, ca, span in cyl:
        if a in used:
            continue
        for b, rb, axb, cb, _sb in cyl:
            if b == a or b in used or abs(rb - ra - t) > 1e-4 * max(1.0, t):
                continue
            if abs(abs(axa.dot(axb)) - 1.0) > 1e-6:
                continue
            off = cb - ca
            if (off - axa * off.dot(axa)).Length > 1e-4:
                continue
            used.update((a, b))
            out.append((ra, math.degrees(span)))
            break
    return out


def draft_of(App, topo, pull: Sequence[float], min_draft: float) -> Dict[str, Any]:
    """The smallest draft on each face for ``pull``, and the faces that a two-part mould cannot release
    (something of the part is in the way along the pull)."""
    import Part

    p = App.Vector(*_unit(pull))
    solid = topo.solid
    reach = 2.0 * solid.BoundBox.DiagonalLength
    rows = []
    if len(topo.faces) > MAX_DRAFT_FACES:
        raise ToolError("draft: the solid has %d faces; up to %d" % (len(topo.faces), MAX_DRAFT_FACES))
    for i, f in enumerate(topo.faces):
        if f.Area < 1e-6:
            continue
        u0, u1, v0, v1 = f.ParameterRange
        best, side, mid = 90.0, 0.0, None
        for fu in (0.1, 0.5, 0.9):
            for fv in (0.1, 0.5, 0.9):
                u, v = u0 + fu * (u1 - u0), v0 + fv * (v1 - v0)
                try:
                    if not f.isPartOfDomain(u, v):
                        continue
                    n = f.normalAt(u, v)
                except Exception:
                    continue
                c = n.dot(p)
                ang = math.degrees(math.asin(max(-1.0, min(1.0, abs(c)))))
                if ang < best:
                    best = ang
                if abs(c) > abs(side):
                    side, mid = c, (f.Surface.value(u, v), n)
        if best >= 90.0 and mid is None:
            continue
        row = {"face": "Face%d" % (i + 1), "angle": best}
        if mid is not None and abs(side) > 1e-6:
            q, n = mid
            start = q + n * 1e-3
            ray = Part.LineSegment(start, start + p * (reach if side > 0 else -reach)).toShape()
            try:
                blocked = solid.common(ray).Length > 1e-3
            except Exception:
                blocked = False
            row["undercut"] = blocked
        rows.append(row)
    return draft_summary(rows, min_draft, _v(p))


def walls_of(topo, rows: List[Dict[str, Any]]) -> None:
    """Adds ``wall`` to each hole group: the least material between a hole and any other face of the
    part that does not meet it (an outside wall, another hole, a pocket)."""
    count = sum(len(r.get("_holes") or []) for r in rows)
    if count > MAX_WALL_HOLES:
        return
    faces = topo.faces
    boxes = [_bb(f) for f in faces]
    for row in rows:
        best: Optional[Tuple[float, int]] = None
        for h in row.get("_holes") or []:
            own = set(h.faces)
            near = set(own)
            for i in own:
                near.update(j for j, _e in topo.neighbors[i])
            bores = [faces[i] for i in own if type(faces[i].Surface).__name__ in ("Cylinder", "Cone")]
            if not bores:
                continue
            hb = [min(boxes[i][k] for i in own) for k in range(3)] + [max(boxes[i][k] for i in own) for k in range(3, 6)]
            cand = sorted((box_gap(hb, boxes[j]), j) for j in range(len(faces)) if j not in near)
            for gap, j in cand:
                if best is not None and gap >= best[0]:
                    break
                for bf in bores:
                    try:
                        dist = bf.distToShape(faces[j])[0]
                    except Exception:
                        continue
                    if best is None or dist < best[0]:
                        best = (dist, j)
        if best is not None:
            row["wall"] = {"min": _r(best[0], 4), "to": "Face%d" % (best[1] + 1)}
