"""Tightened bolts of ``analyze_assembly_stress``: what each bolt holds, read from the CAD model with FreeCAD.

The numbers are made in :mod:`openfillet.tools.fem_bolts`. Here the ``bolts`` argument is read
(:func:`parse_bolts`), and each bolt's geometry decides the connections around it (:func:`join`):

* the shank is the bolt's outer cylinder; the flat face under its head bears on a part: a contact;
* the thread is where the shank lies in a hole of its own diameter (a nut of the standard parts) or of the tap
  drill's (a tapped hole), at the end away from the head: bonded over that length. A rod has two such ends;
* a hole drawn at the bolt's diameter in a part between the two is a clearance hole: no connection;
* the parts in between are clamped: they are in contact with each other, not bonded, unless the pair is listed
  in ``bonded``, ``contacts`` or ``free``.

What this cannot represent is refused with the reason: no head and no second nut, a thread in two parts, a modelled
helix, a bolt glued along its whole shank, a bolt past its yield strength. See docs/fem-assembly.md.
"""

from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from . import bolt_calc
from . import fem
from . import fem_assembly as fa
from . import fem_bolts as fb
from .registry import ToolError, array, enum, num, object_schema, string

COAXIAL = math.cos(math.radians(0.5))
MINOR_SHARE = 0.75  # a tapped hole is drilled to at least this share of the bolt's diameter (M1.6: 0.78)
HEAD_SHARE = 1.05  # a head is at least this much wider than the shank
FULL_ROUND = 0.6  # the share of a hole's wall that must be there for a thread to hold
PLAIN_SHANK = 0.9  # ... and of the shank's: a modelled helix leaves only its crests
CLAMP_REACH = 0.8  # a part within this many bolt diameters of the axis is clamped (a wide clearance hole: 0.62)
NUT_REACH = 1.4  # a threaded part no wider than this many diameters about the axis is a nut


def schema() -> Any:
    return array(object_schema({
        "objects": array({"type": "string"}, "The bolts (screws, threaded rods) tightened like this."),
        "preload": num("Preload in N, e.g. from bolt_joint (preload_kn x 1000). Or leave it out and give "
                       "property_class, with torque or alone: the preload as bolt_joint works it out.", minimum=0),
        "size": string("Thread size, e.g. 'M8' (known for standard parts): stresses in the thread's section."),
        "property_class": enum("Property class: the bolt's yield strength.", list(bolt_calc.PROPERTY_CLASSES)),
        "torque": num("Tightening torque in N*m.", minimum=0),
        "friction": num("Thread friction (default %g)." % bolt_calc.FRICTION, minimum=0),
        "head_friction": num("Friction under the head (default: as friction).", minimum=0),
        "utilization": num("Share of the yield strength used by tightening without a torque (default %g)."
                           % bolt_calc.UTILIZATION, minimum=0),
        "threaded_in": string("The nut or tapped part that holds the thread, when it is not the one farthest from the "
                              "head."),
    }, required=["objects"]),
        "Static: bolts to tighten before the loads act. Their thread is bonded to the nut or tapped hole, and the "
        "parts they clamp are in contact with friction %g unless listed in contacts or bonded." % fb.JOINT_FRICTION)


# ----------------------------------------------------------------------
# the preload
# ----------------------------------------------------------------------

def preload_of(entry: Dict[str, Any], spec: Optional[Dict[str, Any]], where: str) -> Dict[str, Any]:
    """The preload (N) an entry asks for, how it was found, and what is known of the thread. ``spec`` is the
    standard part's data, whose size and head count when the entry gives none."""
    size = entry.get("size")
    if not size and spec and spec.get("size") and spec.get("pitch"):
        size = spec["size"]
    given, torque, grade = entry.get("preload"), entry.get("torque"), entry.get("property_class")
    out: Dict[str, Any] = {}
    calc: Optional[Dict[str, Any]] = None
    if size:
        try:
            geometry = bolt_calc.thread_geometry(size)
            out.update(stress_area=geometry["stress_area"], stress_diameter=geometry["d0"], diameter=geometry["d"])
            head = "hex" if str((spec or {}).get("type", "")).startswith("hex") else "socket"
            friction = float(entry.get("friction") or bolt_calc.FRICTION)
            calc = bolt_calc.preload(size, grade or "8.8", friction, entry.get("head_friction"),
                                     float(entry.get("utilization") or bolt_calc.UTILIZATION), head,
                                     float(torque) if torque is not None else None)
        except (ToolError, ValueError) as exc:
            if given is None or entry.get("size"):
                raise ToolError("%s: %s" % (where, exc))
    if given is not None:
        if torque is not None:
            raise ToolError("%s: give preload or torque, not both" % where)
        if float(given) <= 0:
            raise ToolError("%s: preload must be positive (N)" % where)
        out.update(preload=float(given), source={"preload_n": fem.sig(float(given)), "from": "given"})
    else:
        if not size:
            raise ToolError("%s: give preload (N), or size (e.g. 'M8') with property_class and torque" % where)
        if torque is None and not grade:
            raise ToolError("%s: give preload (N), torque (N*m) or property_class (e.g. '8.8'): how hard are the bolts "
                            "tightened?" % where)
        assert calc is not None
        n = calc["preload_kn"] * 1000.0
        out.update(preload=n, source={
            "preload_n": fem.sig(n), "from": "torque" if torque is not None else "%g of the yield strength"
            % calc["utilization"], "size": calc["size"], "tightening_torque_nm": calc["tightening_torque_nm"],
            "friction": calc["friction"], "standard": calc["standard"]})
    if calc is not None:
        out["torsion_ratio"] = calc["stresses_mpa"]["torsion"] / calc["stresses_mpa"]["tension"]
        if grade:
            out["yield_strength"] = float(calc["yield_strength_mpa"])
            out["source"]["property_class"] = grade
            out["source"]["yield_used_percent"] = fem.sig(
                out["preload"] / out["stress_area"] * math.sqrt(1.0 + 3.0 * out["torsion_ratio"] ** 2)
                / out["yield_strength"] * 100.0, 3)
            if out["preload"] / out["stress_area"] > out["yield_strength"]:
                raise ToolError("%s: a preload of %g N is %.0f MPa in the thread of %s, above the yield strength of class %s "
                                "(%g MPa). The bolt would stretch for good, which this linear analysis cannot show. Use a "
                                "larger bolt, a higher class or less preload" % (
                                    where, out["preload"], out["preload"] / out["stress_area"], calc["size"], grade,
                                    out["yield_strength"]))
    elif grade:
        raise ToolError("%s: property_class needs the thread size (e.g. 'M8')" % where)
    return out


def parse_bolts(items: Sequence[Any], a: Dict[str, Any], find: Any) -> Dict[int, Tuple[Dict[str, Any], Dict[str, Any], str]]:
    """Each bolt's part index with its entry, its preload and where it was given."""
    from .standard_parts import stored_spec

    out: Dict[int, Tuple[Dict[str, Any], Dict[str, Any], str]] = {}
    for k, entry in enumerate(a.get("bolts") or [], 1):
        where = "bolts[%d]" % k
        if not entry.get("objects"):
            raise ToolError("%s: objects names the bolts" % where)
        for ref in entry["objects"]:
            index = find(items, ref, where)
            if index in out:
                raise ToolError("%s: %s is listed twice" % (where, items[index].label))
            out[index] = (entry, preload_of(entry, stored_spec(items[index].obj), where), where)
    return out


# ----------------------------------------------------------------------
# the bolt's geometry
# ----------------------------------------------------------------------

def _tuple(v: Any) -> Tuple[float, float, float]:
    return (float(v.x), float(v.y), float(v.z))


def cylinders(shape: Any) -> List[Dict[str, Any]]:
    """The shape's cylindrical faces: number, a point on the axis, its direction, radius, area, whether the
    material is inside (a shank) or outside (a hole)."""
    out = []
    for number, face in enumerate(shape.Faces, 1):
        surface = face.Surface
        if type(surface).__name__ != "Cylinder":
            continue
        u0, u1, v0, v1 = face.ParameterRange
        u, v = (u0 + u1) / 2.0, (v0 + v1) / 2.0
        p, n = _tuple(face.valueAt(u, v)), _tuple(face.normalAt(u, v))
        centre, axis = _tuple(surface.Center), _tuple(surface.Axis)
        r = fem._sub(p, centre)
        s = fem._dot(r, axis)
        radial = [r[k] - s * axis[k] for k in range(3)]
        out.append({"face": number, "centre": centre, "axis": axis, "radius": float(surface.Radius),
                    "area": float(face.Area), "outer": fem._dot(n, radial) > 0, "shape": face})
    return out


def extent(face: Any, origin: Sequence[float], axis: Sequence[float]) -> Tuple[float, float]:
    """Where a face begins and ends along an axis (its edges' points: enough for cylinders and flats)."""
    values = [fem._dot(fem._sub(_tuple(p), origin), axis) for edge in face.Edges for p in edge.discretize(9)]
    return min(values), max(values)


def reach_about(shape: Any, origin: Sequence[float], axis: Sequence[float]) -> float:
    """How far the shape's corners and edges reach from an axis."""
    far = 0.0
    for edge in shape.Edges:
        for p in edge.discretize(9):
            r = fem._sub(_tuple(p), origin)
            s = fem._dot(r, axis)
            far = max(far, math.sqrt(max(0.0, fem._dot(r, r) - s * s)))
    return far


class Shank:
    """A bolt read from its shape."""

    def __init__(self, shape: Any, label: str) -> None:
        self.label = label
        found = [c for c in cylinders(shape) if c["outer"]]
        if not found:
            raise ToolError("%s has no cylindrical shank, so it cannot be tightened as a bolt. Bolts are modelled with a "
                            "plain shank (add_standard_part, fasten); a modelled helical thread cannot be used" % label)
        lengths: Dict[Tuple[int, ...], float] = {}

        def key(c: Dict[str, Any]) -> Tuple[int, ...]:
            return (int(round(c["radius"] * 1000)),)

        for c in found:
            lengths[key(c)] = lengths.get(key(c), 0.0) + c["area"] / (2.0 * math.pi * c["radius"])
        # the shank is the thinnest cylinder that is long enough to be one (a head may be longer than a short shank)
        long_enough = [k for k, length in lengths.items() if length >= 0.5 * k[0] / 1000.0]
        shank = min(long_enough) if long_enough else max(lengths, key=lambda k: lengths[k])
        self.faces = [c for c in found if key(c) == shank]
        first = self.faces[0]
        self.radius: float = first["radius"]
        self.origin, self.axis = first["centre"], first["axis"]
        if any(abs(fem._dot(c["axis"], self.axis)) < COAXIAL or self.off(c["centre"]) > 0.05 * self.radius
               for c in self.faces):
            raise ToolError("%s: its cylinders do not share one axis, so it is not a bolt" % label)
        low, high = self.length()
        if sum(c["area"] for c in self.faces) < PLAIN_SHANK * 2.0 * math.pi * self.radius * (high - low):
            raise ToolError("%s: its shank is not round all along (a modelled helical thread, or slots). Use a plain shank: the "
                            "thread is represented by a bond" % label)
        self.under: List[int] = []  # the faces under its head
        self.head_at = 0.0
        self.slope = 1.0  # how squarely they face along the bolt: 1 for a flat seat, less for a countersunk head
        self.orient(shape)

    def off(self, p: Sequence[float]) -> float:
        r = fem._sub(p, self.origin)
        s = fem._dot(r, self.axis)
        return math.sqrt(max(0.0, fem._dot(r, r) - s * s))

    def span(self, face: Any) -> Tuple[float, float]:
        return extent(face, self.origin, self.axis)

    def length(self) -> Tuple[float, float]:
        spans = [self.span(c["shape"]) for c in self.faces]
        return min(s for s, _e in spans), max(e for _s, e in spans)

    def orient(self, shape: Any) -> None:
        """Find the face under the head, and turn the axis to point from it along the shank."""
        low, high = self.length()
        middle = (low + high) / 2.0
        for number, face in enumerate(shape.Faces, 1):
            kind = type(face.Surface).__name__
            if kind not in ("Plane", "Cone"):
                continue
            wide = reach_about(face, self.origin, self.axis)
            if wide < HEAD_SHARE * self.radius:
                continue
            s0, s1 = self.span(face)
            u0, u1, v0, v1 = face.ParameterRange
            try:
                n = fem._dot(_tuple(face.normalAt((u0 + u1) / 2.0, (v0 + v1) / 2.0)), self.axis)
            except Exception:
                continue
            at = (s0 + s1) / 2.0
            towards = n * (middle - at)
            # it starts at the shank and looks along it
            beside = min(abs(s - end) for s in (s0, s1) for end in (low, high))
            if kind == "Plane" and abs(n) < COAXIAL or towards <= 0 or abs(n) < 0.3 or beside > 0.02 * self.radius + 0.01:
                continue
            self.under.append(number)
            self.slope = abs(n)
            self.head_at, turn = (at if kind == "Plane" else low if abs(at - low) < abs(at - high) else high), n < 0
        if self.under and turn:
            self.axis = (-self.axis[0], -self.axis[1], -self.axis[2])
            self.head_at = -self.head_at


def threads(shank: Shank, shape: Any, tolerance: float) -> List[Dict[str, Any]]:
    """The holes of a part that the shank sits in: of its own diameter or a tap drill's, one entry a stretch along
    the bolt: faces, from, to, gap (how much smaller the hole is, in radius), round (the share of it that is there)."""
    low, high = shank.length()
    pieces = []
    for c in cylinders(shape):
        if c["outer"] or not MINOR_SHARE * shank.radius <= c["radius"] <= shank.radius + tolerance:
            continue
        if abs(fem._dot(c["axis"], shank.axis)) < COAXIAL or shank.off(c["centre"]) > 0.05 * shank.radius + tolerance:
            continue
        s0, s1 = shank.span(c["shape"])
        start, end = max(s0, low), min(s1, high)
        if end - start > 0.05 * shank.radius:
            pieces.append((start, end, c, s1 - s0))
    out: List[Dict[str, Any]] = []
    for start, end, c, length in sorted(pieces, key=lambda item: item[0]):
        covered = c["area"] / (2.0 * math.pi * c["radius"] * length) * (end - start)
        if out and start <= out[-1]["to"] + 0.05 * shank.radius:
            last = out[-1]
            last["to"] = max(last["to"], end)
            last["faces"].append(c["face"])
            last["covered"] += covered
            last["gap"] = max(last["gap"], shank.radius - c["radius"])
        else:
            out.append({"from": start, "to": end, "faces": [c["face"]], "covered": covered,
                        "gap": shank.radius - c["radius"]})
    for entry in out:
        entry["round"] = entry["covered"] / (entry["to"] - entry["from"])
    return out


def read_bolt(items: Sequence[Any], index: int, wanted: Optional[int], preload: Dict[str, Any], bolts: Set[int],
              touching: Dict[Tuple[int, int], List[Tuple[int, int, float]]], tolerance: float
              ) -> Tuple[fb.Bolt, List[fa.Connection], Shank]:
    """A bolt with the connections of its head and thread."""
    item = items[index]
    label = item.label
    shank = Shank(item.shape, label)
    if preload.get("diameter") and abs(preload["diameter"] - 2.0 * shank.radius) > 0.15 * preload["diameter"]:
        raise ToolError("%s: its shank is %.3g mm thick, which is not a %s" % (label, 2.0 * shank.radius,
                                                                           preload["source"].get("size", "bolt of that size")))
    held = []
    for other, part in enumerate(items):
        if other == index or other in bolts:
            continue
        for piece in threads(shank, part.shape, tolerance):
            held.append(dict(piece, part=other))
    held.sort(key=lambda p: p["to"])
    connections: List[fa.Connection] = []
    if shank.under:
        area: Dict[int, float] = {}
        faces: Dict[int, Tuple[Set[int], Set[int]]] = {}
        for (i, j), found in touching.items():
            if index not in (i, j):
                continue
            other = j if i == index else i
            for fi, fj, overlap in found:
                mine, theirs = (fi, fj) if i == index else (fj, fi)
                if mine in shank.under:
                    area[other] = area.get(other, 0.0) + overlap
                    pair = faces.setdefault(other, (set(), set()))
                    pair[0].add(mine)
                    pair[1].add(theirs)
        if not area:
            raise ToolError("%s: the face under its head touches no other part, so it has nothing to clamp. Seat the head on "
                            "the part (fasten does), or raise the tolerance" % label)
        for other, (mine, theirs) in sorted(faces.items()):
            connections.append(fa.Connection(index, other, fa.CONTACT, sorted(mine), sorted(theirs), area[other],
                                             preload["head_friction"], role="head"))
        start = shank.head_at
    else:
        start = -math.inf
    candidates = [p for p in held if p["to"] > start]
    if wanted is not None:
        candidates = [p for p in candidates if p["part"] == wanted]
    if not candidates:
        raise ToolError("%s: nothing holds its thread%s: no hole around its shank of its own diameter (a nut) or of the tap "
                        "drill (a tapped hole). Add the nut, or move the bolt into the hole" % (
                            label, " in %s" % items[wanted].label if wanted is not None else ""))
    ends = [candidates[-1]]
    if not shank.under:  # a rod: held at both ends
        others = [p for p in held if p is not ends[0]]
        if not others:
            raise ToolError("%s has no head that bears on a part, and its thread is held at one end only, so it cannot be "
                            "tightened. Give it a second nut or a tapped hole at its other end" % label)
        first = others[0]
        if first["from"] > ends[0]["from"]:
            first, ends[0] = ends[0], first
        ends.insert(0, first)
        start = first["to"]
    for piece in held:
        if any(piece is e for e in ends) or piece["to"] <= start:
            continue
        if piece["gap"] > max(tolerance, 0.02 * shank.radius):
            raise ToolError("%s runs through a tap-drill hole in %s before its thread ends in %s: a bolt threaded into two parts "
                            "holds them apart and cannot clamp them. Give %s a clearance hole" % (
                                label, items[piece["part"]].label, items[ends[-1]["part"]].label,
                                items[piece["part"]].label))
    for piece in ends:
        if piece["round"] < FULL_ROUND:
            raise ToolError("%s: the hole in %s is not round over its length (a modelled helical thread, or cut open). Use a "
                            "plain hole: the thread is represented by a bond" % (label, items[piece["part"]].label))
    end = ends[-1]["from"]
    if end - start < 0.05 * shank.radius:
        raise ToolError("%s is held by its thread right up to the %s, so there is no free length to stretch. Give the part under "
                        "the head a clearance hole%s" % (label, "head" if shank.under else "other nut",
                                                         ", or say which part holds the thread (threaded_in)"
                                                         if wanted is None else ""))
    mine = [c["face"] for c in shank.faces]
    for piece in ends:
        other = piece["part"]
        connections.append(fa.Connection(index, other, fa.BONDED, mine, piece["faces"],
                                         2.0 * math.pi * shank.radius * (piece["to"] - piece["from"]),
                                         reach=max(0.0, piece["gap"]), role="thread"))
    at = [shank.origin[k] + start * shank.axis[k] for k in range(3)]
    bolt = fb.Bolt(index, label, (at[0], at[1], at[2]), shank.axis, 2.0 * shank.radius, (0.0, end - start),
                   preload["preload"], preload["source"], preload.get("stress_area"), preload.get("stress_diameter"),
                   preload.get("yield_strength"), preload.get("torsion_ratio", 0.0),
                   sorted({p["part"] for p in ends}), seat=shank.slope)
    for conn in connections:
        bolt.stack.add(conn.b)
        if conn.role == "thread" and reach_about(items[conn.b].shape, bolt.origin, bolt.axis) <= NUT_REACH * bolt.diameter:
            bolt.nuts.add(conn.b)
    ratio = (preload["stress_area"] / (math.pi * shank.radius ** 2)) if preload.get("stress_area") else 1.0
    if ratio < 0.95:
        bolt.notes.append("the shank is drawn at the full diameter: where the real one is threaded it is about %.0f %% "
                          "as stiff" % (100.0 * ratio))
    return bolt, connections, shank


def near_axis(shape: Any, bolt: fb.Bolt) -> bool:
    """Whether the part is around the bolt's free length."""
    import FreeCAD  # type: ignore
    import Part  # type: ignore

    a, b = ([bolt.origin[k] + s * bolt.axis[k] for k in range(3)] for s in bolt.free)
    line = Part.makeLine(FreeCAD.Vector(*a), FreeCAD.Vector(*b))
    return float(line.distToShape(shape)[0]) <= CLAMP_REACH * bolt.diameter


def rims(shape: Any, bolt: fb.Bolt) -> List[int]:
    """The round edges of a part about the bolt: its hole and its seats."""
    out = []
    for number, edge in enumerate(shape.Edges, 1):
        curve = getattr(edge, "Curve", None)
        if type(curve).__name__ == "Circle" and abs(fem._dot(_tuple(curve.Axis), bolt.axis)) > COAXIAL \
                and curve.Radius <= bolt.diameter and bolt.off_axis(_tuple(getattr(curve, "Location", None) or curve.Center)) < 0.1 * bolt.diameter:
            out.append(number)
    return out


def join(items: Sequence[Any], a: Dict[str, Any], entries: Dict[int, Tuple[Dict[str, Any], Dict[str, Any], str]],
         touching: Dict[Tuple[int, int], List[Tuple[int, int, float]]], connections: Sequence[fa.Connection],
         tolerance: float, find: Any, pair: Any) -> Tuple[List[fb.Bolt], List[fa.Connection]]:
    """(the bolts, every connection of the model): those around the bolts follow from their geometry, the clamped
    parts are in contact, all others stay as they were."""
    named: Dict[Tuple[int, int], str] = {}
    for option in ("contacts", "free", "bonded"):
        for k, entry in enumerate(a.get(option) or [], 1):
            i, j = pair(items, entry, "%s[%d]" % (option, k))
            key = (min(i, j), max(i, j))
            if key in named and option == "bonded":
                raise ToolError("bonded[%d]: %s and %s are also listed in %s" % (k, items[i].label, items[j].label, named[key]))
            named[key] = option
    bolts: List[fb.Bolt] = []
    out: List[fa.Connection] = []
    for index, (entry, preload, where) in sorted(entries.items()):
        friction = entry.get("head_friction") if entry.get("head_friction") is not None else entry.get("friction")
        preload = dict(preload, head_friction=float(friction) if friction is not None else fb.HEAD_FRICTION)
        wanted = find(items, entry["threaded_in"], where + ".threaded_in") if entry.get("threaded_in") else None
        bolt, own, shank = read_bolt(items, index, wanted, preload, set(entries), touching, tolerance)
        for conn in own:
            option = named.get((min(index, conn.b), max(index, conn.b)))
            if option == "free" or option == "bonded" and conn.role == "head" or option == "contacts" and \
                    conn.role == "thread":
                raise ToolError("%s: %s holds its %s, which is %s in a tightened bolt. Take the pair out of %s" % (
                    bolt.label, items[conn.b].label, conn.role,
                    "in contact" if conn.role == "head" else "bonded", option))
        for conn in connections:  # a fitted bolt: the shank bears in a hole where the pair is listed in contacts
            if conn.kind == fa.CONTACT and index in (conn.a, conn.b):
                other = conn.b if conn.a == index else conn.a
                faces = [c["face"] for c in shank.faces]
                theirs = sorted({(fj if i == index else fi) for (i, j), found in touching.items() if {i, j} == {index, other}
                                 for fi, fj, _area in found if (fi if i == index else fj) in faces})
                if theirs:
                    own.append(fa.Connection(index, other, fa.CONTACT, faces, theirs, None, conn.friction, role="shank"))
                for head in own:
                    if head.role == "head" and head.b == other:
                        head.friction = conn.friction
        tip = shank.length()[1]
        for (i, j), found in touching.items():  # the end of the bolt on the bottom of its hole
            if index in (i, j):
                other = j if i == index else i
                for fi, fj, _area in found:
                    face = items[index].shape.Faces[(fi if i == index else fj) - 1]
                    if type(face.Surface).__name__ == "Plane" and shank.span(face)[0] >= tip - 1e-6:
                        raise ToolError("%s stands on the bottom of its hole in %s: tightening would push it against the "
                                        "bottom instead of clamping. Use a shorter bolt or a deeper hole"
                                        % (bolt.label, items[other].label))
        for other, item in enumerate(items):
            if other not in entries and (other in bolt.stack or near_axis(item.shape, bolt)):
                bolt.stack.add(other)
                bolt.rims[other] = rims(item.shape, bolt)
        bolts.append(bolt)
        out += own
    for conn in connections:
        if conn.a in entries or conn.b in entries:
            continue
        key = (min(conn.a, conn.b), max(conn.a, conn.b))
        clamped = any(conn.a in b.stack and conn.b in b.stack for b in bolts)
        if conn.kind == fa.BONDED and clamped and named.get(key) != "bonded":
            conn.kind, conn.friction = fa.CONTACT, fb.JOINT_FRICTION
        out.append(conn)
    return bolts, out
