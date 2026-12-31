"""The model as rigid bodies for the 3D view's hands-on mode.

In hands-on mode the page simulates the model itself, in real time (``web/static/physics.js``), so that
the user can pick parts up, push them over and work the joints with the mouse. This module prepares
what that simulation needs, from the same plain description ``simulate_dynamics`` reads (see
``scenario.py``): which parts move as one body, each body's mass, centre of gravity and inertia, the
convex outlines it collides with, the joints between the bodies, and the floor.

``Scenario`` refuses what it cannot simulate exactly, because its numbers are the result. Here the
result is something to handle, so :func:`build` always answers and says in ``notes`` what it did
instead:

* a part without a material is weighed with a default density;
* gears, belts, screws and rack-and-pinion couplings are left out (their parts keep their own joints);
* a part held only by a distance, parallel, perpendicular or angle joint is fixed to its partner;
* a part with no joint whose outline overlaps another's (a screw in its hole, a bearing in its seat)
  moves with it, since outlines that overlap cannot collide.

Lengths are millimetres, masses kilograms, inertia kg mm^2 and angles degrees, in document coordinates,
as in the description. Nothing here imports FreeCAD.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from . import collide
from .vec import IDENTITY_M, ZERO, Vec, dot, m_inverse, sub

VERSION = 1
DEFAULT_DENSITY = 1000.0  # kg/m^3 (1 g/cm^3) for parts without a material
GRAVITY = 9.80665  # m/s^2, along -Z
KINDS = {"Revolute": "revolute", "Slider": "slider", "Cylindrical": "cylindrical", "Ball": "ball"}
COUPLINGS = ("RackPinion", "Screw", "Gears", "Belt")  # tie two joints together: left out
POSITIONING = ("Distance", "Parallel", "Perpendicular", "Angle")  # hold a part in some directions only
OVERLAP = 0.01  # mm: outlines that overlap by more than this at the start cannot collide
MAX_OVERLAP_TESTS = 4000  # outline pairs compared to find loose parts that sit inside others
MAX_LISTED = 8  # names in a note
_POSE = (ZERO, IDENTITY_M)


def _r(x: float, digits: int = 5) -> float:
    return round(float(x), digits)


def _rv(v: Sequence[float], digits: int = 5) -> List[float]:
    return [round(float(c), digits) for c in v]


def _listed(names: Sequence[str]) -> str:
    names = list(names)
    if len(names) <= MAX_LISTED:
        return ", ".join(names)
    return "%s and %d more" % (", ".join(names[:MAX_LISTED]), len(names) - MAX_LISTED)


def _shapes(part: Dict[str, Any]) -> List[Any]:
    """The part's outlines as collision shapes, in document coordinates (mm)."""
    out: List[Any] = []
    for shape in part.get("shapes") or []:
        if shape.get("sphere"):
            centre, radius = shape["sphere"]
            out.append(collide.Sphere(centre, radius))
            continue
        points = shape.get("points") or []
        if len(points) < 4:
            continue
        hull = collide.Hull(points)
        rims = []
        for centre, axis, radius in shape.get("rims") or []:
            rim = collide.Rim(centre, axis, radius)
            # only circles on the outside of the part can touch the floor
            if all(hull.depth(q)[0] < 1e-3 * hull.radius for q in rim.flat):
                rims.append(rim)
        tol = 1e-4 * hull.radius
        hull.floor = [q for q in hull.points if not any(rim.holds(q, tol) for rim in rims)]
        out.append(hull)
        out += rims
    return out


def _shape_json(shape: Any) -> Dict[str, Any]:
    if shape.kind == "sphere":
        return {"sphere": [_rv(shape.center), _r(shape.radius)]}
    if shape.kind == "rim":
        return {"rim": [_rv(shape.center), _rv(shape.axis, 7), _r(shape.radius)]}
    index = {p: i for i, p in enumerate(shape.points)}
    return {"points": [_rv(p) for p in shape.points],
            "planes": [[_r(n[0], 7), _r(n[1], 7), _r(n[2], 7), _r(n[3])] for n in shape.planes],
            "edges": [[a, b] for a, b in shape.edges],
            "floor": [index[p] for p in shape.floor]}


def _lowest(shape: Any) -> Optional[float]:
    if shape.kind == "sphere":
        return shape.center[2] - shape.radius
    if shape.kind == "hull":
        return min(p[2] for p in shape.points)
    return None


def _overlap(a: Sequence[Any], b: Sequence[Any], budget: List[int]) -> float:
    """How far (mm) the outlines of two parts are inside each other: 0 when they are apart or only touch."""
    deepest = 0.0
    for sa in a:
        if sa.kind == "rim":
            continue
        for sb in b:
            if sb.kind == "rim":
                continue
            gap = sub(sa.center, sb.center)
            reach = sa.radius + sb.radius
            if dot(gap, gap) > reach * reach:
                continue
            if budget[0] <= 0:
                return deepest
            budget[0] -= 1
            for contact in collide.pair_contacts(sa, _POSE, sb, _POSE):
                deepest = max(deepest, contact[3])
    return deepest


def _combine(members: Sequence[Dict[str, Any]]) -> Optional[Tuple[float, Vec, List[List[float]]]]:
    """Mass (kg), centre of gravity (mm) and inertia about it (kg mm^2) of parts that move as one."""
    weighed = [p for p in members if p.get("mass") and p.get("cog") is not None and p.get("inertia")]
    total = sum(p["mass"] for p in weighed)
    if not total > 0.0:
        return None
    c = tuple(sum(p["mass"] * p["cog"][k] for p in weighed) / total for k in range(3))
    inertia = [[0.0] * 3 for _ in range(3)]
    for p in weighed:
        d = tuple(p["cog"][k] - c[k] for k in range(3))
        dd = dot(d, d)
        for i in range(3):
            for j in range(3):
                inertia[i][j] += p["inertia"][i][j] + p["mass"] * ((dd if i == j else 0.0) - d[i] * d[j])
    return total, c, inertia  # type: ignore[return-value]


def _usable(inertia: List[List[float]]) -> bool:
    try:
        m_inverse([x for row in inertia for x in row])
    except ValueError:
        return False
    return all(inertia[i][i] > 0.0 for i in range(3))


def build(model: Dict[str, Any], default_density: float = DEFAULT_DENSITY) -> Dict[str, Any]:
    """The hands-on description of ``model`` ({"parts", "joints", ...} as ``read_assembly`` gives them; a
    part may name the 3D view's objects that show it in ``objects``): what GET .../physics answers.

    ``bodies`` hold {name, label, parts, objects, held, mass, cog, inertia, shapes}; ``held`` bodies are
    the grounded ones, which stay in place until the user lets go of the base, and a body without ``mass``
    never moves. ``joints`` refer to bodies by index (``a``, ``b``) and give their ``kind``, ``point``,
    ``axis``, where they are now (``angle`` in degrees, ``length`` in mm) and their limits. ``floor`` is
    the height the model stands on: its lowest point.
    """
    parts: List[Dict[str, Any]] = list(model.get("parts") or [])
    notes: List[str] = []
    order = {p["name"]: i for i, p in enumerate(parts)}
    by_name = {p["name"]: p for p in parts}
    up = {p["name"]: p["name"] for p in parts}

    def root(n: str) -> str:
        while up[n] != n:
            up[n] = up[up[n]]
            n = up[n]
        return n

    def join(a: str, b: str) -> None:
        a, b = root(a), root(b)
        if a != b:  # the part that comes first in the model names the body
            first, second = (a, b) if order[a] < order[b] else (b, a)
            up[second] = first

    live: List[Dict[str, Any]] = []
    positioning: List[Dict[str, Any]] = []
    couplings: List[str] = []
    for j in model.get("joints") or []:
        if not j.get("active", True) or j.get("a") not in up or j.get("b") not in up or j["a"] == j["b"]:
            continue
        if j["type"] == "Fixed":
            join(j["a"], j["b"])
        elif j["type"] in KINDS and j.get("point") is not None and j.get("axis") is not None:
            live.append(j)
        elif j["type"] in POSITIONING:
            positioning.append(j)
        else:
            couplings.append(j["label"])

    def held(n: str) -> bool:
        r = root(n)
        return any(p.get("static") for p in parts if root(p["name"]) == r)

    def jointed() -> Set[str]:
        return {root(j[side]) for j in live for side in ("a", "b")}

    # a part that only a joint we cannot follow holds would fall off: it is fixed to its partner instead
    fixed_instead: List[str] = []
    not_followed: List[str] = []
    for j in positioning:
        if root(j["a"]) == root(j["b"]):
            continue
        with_joints = jointed()
        loose = [n for n in (j["a"], j["b"]) if root(n) not in with_joints and not held(n)]
        if loose:
            fixed_instead.append("%s (%s)" % (by_name[loose[0]]["label"], j["label"]))
            join(j["a"], j["b"])
        else:
            not_followed.append(j["label"])

    # loose parts whose outline is inside another's move with it
    shapes = {p["name"]: _shapes(p) for p in parts}
    budget = [MAX_OVERLAP_TESTS]

    def groups() -> Dict[str, List[Dict[str, Any]]]:
        out: Dict[str, List[Dict[str, Any]]] = {}
        for p in parts:
            out.setdefault(root(p["name"]), []).append(p)
        return out

    def group_shapes(members: Sequence[Dict[str, Any]]) -> List[Any]:
        return [s for p in members for s in shapes[p["name"]]]

    with_joints = jointed()
    start = groups()
    loose_roots = [r for r in start if r not in with_joints and not held(r)]
    seated = 0
    if loose_roots and len(start) > 1:
        outline = {r: group_shapes(members) for r, members in start.items()}
        # loose parts inside each other first (a washer on its screw), then each such cluster on at most
        # one body of the mechanism: joining it to two would lock them together
        for i, a in enumerate(loose_roots):
            for b in loose_roots[i + 1:]:
                if root(a) != root(b) and _overlap(outline[a], outline[b], budget) > OVERLAP:
                    join(a, b)
                    seated += 1
        anchors = [r for r in start if r not in loose_roots]
        clusters: Dict[str, List[str]] = {}
        for r in loose_roots:
            clusters.setdefault(root(r), []).append(r)
        for members in clusters.values():
            best, best_depth = None, OVERLAP
            for anchor in anchors:
                depth = max(_overlap(outline[r], outline[anchor], budget) for r in members)
                if depth > best_depth:
                    best, best_depth = anchor, depth
            if best is not None:
                join(members[0], best)
                seated += len(members)
        if budget[0] <= 0:
            notes.append("There are too many parts to check which of them sit inside others, so some loose "
                         "parts may fall through the parts they sit in.")

    # the bodies
    final = groups()
    names = sorted(final, key=lambda r: order[r])
    index = {r: i for i, r in enumerate(names)}
    bodies: List[Dict[str, Any]] = []
    assumed: List[str] = []
    weightless: List[str] = []
    floor: Optional[float] = None
    for r in names:
        members = final[r]
        heaviest = max(members, key=lambda p: p.get("mass") or 0.0)
        body: Dict[str, Any] = {
            "name": r, "label": heaviest["label"], "parts": [p["label"] for p in members],
            "objects": [o for p in members for o in (p.get("objects") if p.get("objects") is not None else [p["name"]])],
            "held": any(p.get("static") for p in members), "mass": None, "cog": None, "inertia": None,
            "shapes": [_shape_json(s) for s in group_shapes(members)],
        }
        combined = _combine(members)
        if combined is not None and _usable(combined[2]):
            mass, cog, inertia = combined
            body.update(mass=_r(mass, 9), cog=_rv(cog), inertia=[[_r(x, 6) for x in row] for row in inertia])
        else:
            cogs = [p["cog"] for p in members if p.get("cog") is not None]
            body["cog"] = _rv(cogs[0]) if cogs else [0.0, 0.0, 0.0]
            weightless.append(heaviest["label"])
        assumed += [p["label"] for p in members if p.get("density_assumed")]
        for s in group_shapes(members):
            low = _lowest(s)
            if low is not None and (floor is None or low < floor):
                floor = low
        bodies.append(body)

    joints: List[Dict[str, Any]] = []
    for j in live:
        a, b = index[root(j["a"])], index[root(j["b"])]
        if a == b:
            continue  # both its parts move as one
        kind = KINDS[j["type"]]
        item: Dict[str, Any] = {"name": j["name"], "label": j["label"], "kind": kind, "a": a, "b": b,
                                "point": _rv(j["point"]), "axis": _rv(j["axis"], 7)}
        limits = j.get("limits") or {}
        opened = False
        for key, used in (("angle", kind in ("revolute", "cylindrical")), ("length", kind in ("slider", "cylindrical"))):
            if not used:
                continue
            value = float(j.get(key) or 0.0)
            lo, hi = limits.get("min_" + key), limits.get("max_" + key)
            # outside its limits at the start: the nearer limit opens up to where the joint is
            if lo is not None and value < lo - 1e-6:
                lo, opened = value, True
            if hi is not None and value > hi + 1e-6:
                hi, opened = value, True
            item[key] = _r(value)
            item["min_" + key] = None if lo is None else _r(lo)
            item["max_" + key] = None if hi is None else _r(hi)
        if opened:
            notes.append("%s starts outside its limits; the limit is taken from where it is." % j["label"])
        joints.append(item)

    if assumed:
        notes.append("No material, so weighed at %g g/cm³: %s. Set a material for the real weight."
                     % (default_density / 1000.0, _listed(assumed)))
    if weightless:
        notes.append("Cannot be weighed, so it stays where it is: %s." % _listed(weightless))
    if fixed_instead:
        notes.append("Fixed to its partner, because distance, parallel, perpendicular and angle joints are not "
                     "followed: %s." % _listed(fixed_instead))
    if not_followed:
        notes.append("Not followed (distance, parallel, perpendicular and angle joints): %s." % _listed(not_followed))
    if couplings:
        notes.append("Not followed (gears, belts, screws and rack-and-pinion couple two joints): %s. Their parts "
                     "turn or slide on their own joints." % _listed(couplings))
    if seated:
        notes.append("Parts that sit inside another part's outline and have no joint (a screw in its hole) move "
                     "with that part.")
    left_out = list(model.get("without_solid") or []) + list(model.get("left_out") or [])
    if left_out:
        notes.append("Not a solid, so it stays where it is and nothing touches it: %s." % _listed(left_out))
    return {"version": VERSION, "floor": _r(floor if floor is not None else 0.0), "gravity": [0.0, 0.0, -GRAVITY],
            "default_density": default_density, "bodies": bodies, "joints": joints, "notes": notes}
