"""From an assembly and what was asked for to a simulation and its report.

The FreeCAD side (``tools/dynamics_tools.py``) describes the assembly in plain data, in FreeCAD's
units (mm, kg, kg mm^2, degrees): its parts with their mass properties and the points of their
shapes, and its joints with where they are and which way their axes point. :class:`Scenario` turns
that and the tool's arguments (motors, springs, forces, a floor) into a world in SI units, runs it,
and reports in the user's units again: joint positions and speeds, the forces in the joints, what
a motor has to deliver, what hit what and when.

Parts joined by fixed joints move as one body; grounded parts, and parts the user holds, stay put.
Gears, belts, racks and screws become couplings between joint positions, and distance, parallel,
perpendicular and angle joints become mates (see ``engine``). ``loads.py`` turns the forces on one part
at one moment into loads for a stress analysis.
"""

from __future__ import annotations

import math
import time
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from . import collide, concave
from .engine import (Axis, Body, Coupling, Joint, Load, Mate, Recording, SimulationError, Spring, World, run,
                     step_count)
from .vec import Vec, add, cross, dot, m_vec, mt_vec, norm, q_rotvec, scale, sub, unit

MM = 1e-3
DEG = math.pi / 180.0
KINDS = {"Revolute": "revolute", "Slider": "slider", "Cylindrical": "cylindrical", "Ball": "ball"}
COUPLINGS = {"Gears": "gears", "Belt": "belt", "RackPinion": "rack_pinion", "Screw": "screw"}
MATES = {"Distance": "distance", "Parallel": "parallel", "Perpendicular": "perpendicular", "Angle": "angle"}
MESH_FIT = 0.02  # pitch radii within 2 % of the distance between the axes: the teeth mesh where the circles touch
DEFAULT_STEP = 1e-3
SMALLEST_STEP = 2e-5
MAX_STEPS = 400000
MAX_SAMPLES = 2000
REST = (1e-3, 1e-2, 0.1)  # at rest: slower than 1 mm/s and 0.01 rad/s for 0.1 s
OVERLAP = 1e-5  # parts that overlap by more than this at the start do not collide with each other (m)
CONTACT_SHAPES = ("auto", "hull", "real")
REAL_FROM = 0.02  # auto: a part whose convex hull is emptier than this collides with its real shape
CELL_BUDGET = 400000  # grid nodes of all real shapes of a run together
BUILD_LIMIT = 20.0  # seconds a run may spend on building real shapes


def r(x: float, digits: int = 4) -> float:
    """Rounded to ``digits`` significant digits."""
    if abs(x) < 1e-9:  # numerical noise
        return 0.0
    if x != x or x in (float("inf"), float("-inf")):
        return x
    return round(x, digits - 1 - int(math.floor(math.log10(abs(x)))))


def _vec(v: Any, what: str) -> Vec:
    try:
        x, y, z = (float(c) for c in v)
    except (TypeError, ValueError):
        raise SimulationError("%s must be [x, y, z]" % what)
    return (x, y, z)


def _find(items: Sequence[Dict[str, Any]], ref: Any, what: str) -> Dict[str, Any]:
    """The item named ``ref`` (by name, else by label; case does not matter when that is unambiguous)."""
    text = str(ref).strip()
    for key in ("name", "label"):
        hits = [it for it in items if it[key] == text]
        if len(hits) == 1:
            return hits[0]
        if len(hits) > 1:
            raise SimulationError("%d %ss are labelled %r; use the name (%s)"
                                  % (len(hits), what, text, ", ".join(h["name"] for h in hits)))
    hits = [it for it in items if text.lower() in (it["name"].lower(), it["label"].lower())]
    if len(hits) == 1:
        return hits[0]
    hits = [it for it in items if text in (it.get("aliases") or ())]  # the object a link stands for
    if len(hits) == 1:
        return hits[0]
    listed = ", ".join("%s (%s)" % (it["name"], it["label"]) if it["label"] != it["name"] else it["name"]
                       for it in items[:40]) or "none"
    raise SimulationError("no %s named %r. The %ss: %s" % (what, text, what, listed))


def _combine(parts: Sequence[Dict[str, Any]]) -> Tuple[float, Vec, List[List[float]]]:
    """Mass (kg), centre of mass (m) and inertia about it (kg m^2) of parts that move as one body."""
    total = sum(p["mass"] for p in parts)
    c = tuple(sum(p["mass"] * p["cog"][k] for p in parts) / total * MM for k in range(3))
    inertia = [[0.0] * 3 for _ in range(3)]
    for p in parts:
        d = tuple(p["cog"][k] * MM - c[k] for k in range(3))
        dd = dot(d, d)
        for i in range(3):
            for j in range(3):
                inertia[i][j] += p["inertia"][i][j] * MM * MM + p["mass"] * ((dd if i == j else 0.0) - d[i] * d[j])
    return total, c, inertia  # type: ignore[return-value]


def speed_profile(start: float, speed: float, ramp: float) -> Callable[[float], float]:
    """A joint position that moves at ``speed``, after rising to it smoothly over ``ramp`` seconds."""
    def at(t: float) -> float:
        if ramp <= 0.0:
            return start + speed * t
        if t <= 0.0:
            return start
        if t < ramp:
            tau = t / ramp
            return start + speed * ramp * (tau ** 3 - 0.5 * tau ** 4)
        return start + speed * (t - 0.5 * ramp)
    return at


def move_profile(start: float, end: float, duration: float) -> Callable[[float], float]:
    """A joint position that goes from ``start`` to ``end`` in ``duration`` seconds, starting and
    stopping gently (no jump in speed or acceleration), and stays there."""
    def at(t: float) -> float:
        tau = min(1.0, max(0.0, t / duration))
        return start + (end - start) * tau ** 3 * (10.0 - 15.0 * tau + 6.0 * tau * tau)
    return at


class Scenario:
    """A simulation of an assembly: built from the description and the arguments, then ``run`` and
    ``report``."""

    def __init__(self, model: Dict[str, Any], args: Dict[str, Any]) -> None:
        self.model = model
        self.args = args
        self.notes: List[str] = []
        self.parts: List[Dict[str, Any]] = list(model.get("parts") or [])
        self.joint_data: List[Dict[str, Any]] = list(model.get("joints") or [])
        if not self.parts:
            raise SimulationError("the assembly has no parts")
        self.duration = float(args.get("duration") or 2.0)
        if not self.duration > 0.0:
            raise SimulationError("duration must be positive")
        self.samples = int(args.get("steps") or 100)
        if not 1 <= self.samples <= MAX_SAMPLES:
            raise SimulationError("steps must be 1 to %d" % MAX_SAMPLES)
        gravity = _vec(args["gravity"], "gravity") if args.get("gravity") is not None else (0.0, 0.0, -9.80665)
        self.world = World(gravity)
        self.body_of: Dict[str, Body] = {}  # part name -> its body
        self.members: Dict[str, List[Dict[str, Any]]] = {}  # body name -> its parts
        self.start_x: Dict[str, Vec] = {}
        self.joints: Dict[str, Tuple[Dict[str, Any], Joint]] = {}  # joint name -> (its data, the joint)
        self.axis_info: Dict[Axis, Dict[str, Any]] = {}
        self.crossings: List[Tuple[Axis, float, bool]] = []
        self.skipped: List[str] = []
        self.no_contact: List[List[str]] = []
        self.mates: Dict[str, Tuple[Dict[str, Any], Mate]] = {}  # joint name -> (its data, the mate)
        self.couplings: Dict[str, Dict[str, Any]] = {}  # joint name -> its data, the coupling and its sides
        self.load_info: List[Tuple[str, Load]] = []  # (part name, the force on it)
        self.watched: Optional[Any] = None  # loads.Watch: the forces on one part at one moment
        self.outlines: List[Tuple[Body, Any, Dict[str, Any], Dict[str, Any]]] = []  # body, shape, part, its data
        self.shape_report: List[Dict[str, Any]] = []
        self.real_overlap = False
        self._bodies()
        self._joints()
        self._mates()
        self._couplings()
        if len(self.world.joints) + len(self.world.mates) > len(self.world.moving()):
            self.world.iterations = 4  # joints in a closed loop (a four-bar, a slider-crank) pull on each other
        self._joint_settings()
        self._check_drives()
        self._springs()
        self._loads()
        self._velocities()
        self._contact()
        self._until()
        self.step = self._choose_step()

    # -- bodies --------------------------------------------------------------
    def part(self, ref: Any) -> Dict[str, Any]:
        return _find(self.parts, ref, "part")

    def _bodies(self) -> None:
        args = self.args
        held = {p["name"] for p in self.parts if p.get("static")}
        for ref in args.get("hold") or []:
            held.add(self.part(ref)["name"])
        self.ignored = {_find(self.joint_data, ref, "joint")["name"] for ref in args.get("ignore_joints") or []}
        up = {p["name"]: p["name"] for p in self.parts}

        def root(n: str) -> str:
            while up[n] != n:
                up[n] = up[up[n]]
                n = up[n]
            return n

        live = []
        self.coupling_data: List[Dict[str, Any]] = []
        self.mate_data: List[Dict[str, Any]] = []
        for j in self.joint_data:
            if not j.get("active", True) or j["name"] in self.ignored:
                continue
            if j.get("a") not in up or j.get("b") not in up:
                self.skipped.append("%s (not between two parts of the assembly)" % j["label"])
                continue
            if j["type"] == "Fixed":
                up[root(j["a"])] = root(j["b"])
                continue
            if j["type"] in COUPLINGS:
                self.coupling_data.append(j)
                continue
            if j["type"] in MATES:
                if not j.get("mate"):
                    raise SimulationError(
                        "%s is a %s joint %s, which the simulation cannot follow (it follows distance joints "
                        "between vertices, straight edges and flat faces). Replace it, or pass ignore_joints=[%r] "
                        "to run without it (then hold a part with 'hold' if it would fall away)"
                        % (j["label"], MATES[j["type"]], j.get("problem") or "of a kind it does not know",
                           j["name"]))
                self.mate_data.append(j)
                continue
            if j["type"] not in KINDS:
                raise SimulationError(
                    "%s is a %s joint, which the simulation cannot follow (it follows fixed, revolute, slider, "
                    "cylindrical, ball, distance, parallel, perpendicular and angle joints, and gears, belt, "
                    "rack-and-pinion and screw couplings). Replace it with one of those, or pass "
                    "ignore_joints=[%r] to run without it (then hold a part with 'hold' if it would fall away)"
                    % (j["label"], j["type"].lower(), j["name"]))
            live.append(j)
        self.live = live
        groups: Dict[str, List[Dict[str, Any]]] = {}
        for p in self.parts:
            groups.setdefault(root(p["name"]), []).append(p)
        for members in groups.values():
            if any(p["name"] in held for p in members):
                for p in members:
                    body = Body(p["name"], static=True)
                    self._shapes(body, [p])
                    self._add(body, [p])
                continue
            missing = [p["label"] for p in members if not p.get("mass")]
            if missing:
                raise SimulationError(
                    "%s %s no mass: assign a material with set_material, or pass 'density' (kg/m^3) for parts "
                    "without one%s" % (", ".join(missing[:12]), "has" if len(missing) == 1 else "have",
                                       "; or keep it in place with 'hold'" if len(missing) == 1 else ""))
            mass, cog, inertia = _combine(members)
            body = Body(members[0]["name"], mass, inertia, cog)
            self._shapes(body, members)
            self._add(body, members)
        if not self.world.moving():
            raise SimulationError("nothing can move: every part is grounded, held, or fixed to one that is")

    def _add(self, body: Body, members: List[Dict[str, Any]]) -> None:
        self.world.add_body(body)
        self.members[body.name] = members
        self.start_x[body.name] = body.x
        for p in members:
            self.body_of[p["name"]] = body

    def _shapes(self, body: Body, members: List[Dict[str, Any]]) -> None:
        """What the body collides with: per solid of its parts a ball, or its convex hull and its round
        edges."""
        for p in members:
            for shape in p.get("shapes") or [p]:
                first = len(body.shapes)
                if shape.get("sphere"):
                    centre, radius = shape["sphere"]
                    body.shapes.append(collide.Sphere(sub(scale(centre, MM), body.x), radius * MM))
                    body.shapes[-1].owner = p["name"]
                    self.outlines.append((body, body.shapes[-1], p, shape))
                    continue
                points = shape.get("points") or []
                if len(points) < 4:
                    continue
                hull = collide.Hull([sub(scale(q, MM), body.x) for q in points])
                if hull.boxed:
                    self.notes.append("%s collides as its bounding box (its hull could not be built)" % p["label"])
                rims = []
                for centre, axis, radius in shape.get("rims") or []:
                    rim = collide.Rim(sub(scale(centre, MM), body.x), axis, radius * MM)
                    # only circles on the outside of the part can touch anything
                    if all(hull.depth(q)[0] < 1e-3 * hull.radius for q in rim.flat):
                        rims.append(rim)
                tol = 1e-4 * hull.radius
                hull.floor = [q for q in hull.points if not any(rim.holds(q, tol) for rim in rims)]
                body.shapes.append(hull)
                body.shapes += rims
                for made in body.shapes[first:]:
                    made.owner = p["name"]  # which part of the body it is, for the loads on one part
                self.outlines.append((body, hull, p, shape))

    def label(self, body_name: str) -> str:
        members = self.members.get(body_name)
        return members[0]["label"] if members else "the floor"

    # -- joints --------------------------------------------------------------
    def _joints(self) -> None:
        for j in self.live:
            a, b = self.body_of[j["a"]], self.body_of[j["b"]]
            if a is b or (a.static and b.static):
                self.skipped.append("%s (both its parts are held, or move as one)" % j["label"])
                continue
            kind = KINDS[j["type"]]
            angle = float(j.get("angle") or 0.0) * DEG
            length = float(j.get("length") or 0.0) * MM
            joint = Joint(j["name"], kind, a, b, scale(_vec(j["point"], "joint point"), MM),
                          _vec(j["axis"], "joint axis"), start=length if kind == "slider" else angle,
                          start_slide=length)
            limits = j.get("limits") or {}
            for ax in joint.axes.values():
                key = "angle" if ax.kind == "angle" else "length"
                k = DEG if ax.kind == "angle" else MM
                lo, hi = limits.get("min_" + key), limits.get("max_" + key)
                ax.lo = None if lo is None else float(lo) * k
                ax.hi = None if hi is None else float(hi) * k
                tol = 1e-6
                if (ax.lo is not None and ax.value < ax.lo - tol) or (ax.hi is not None and ax.value > ax.hi + tol):
                    # outside its limits at the start: the nearer limit opens up to where the joint is
                    self.notes.append("%s starts outside its limits (%s); the limit is taken from where it is"
                                      % (j["label"], self._show(ax, ax.value, unit=True)))
                    if ax.lo is not None and ax.value < ax.lo:
                        ax.lo = ax.value
                    if ax.hi is not None and ax.value > ax.hi:
                        ax.hi = ax.value
                self.axis_info[ax] = {"joint": j, "unit": "deg" if ax.kind == "angle" else "mm", "k": k,
                                      "start": ax.value, "driven": None}
            self.world.add_joint(joint)
            self.joints[j["name"]] = (j, joint)

    # -- mates: distance, parallel, perpendicular and angle joints ------------------
    def _mates(self) -> None:
        for j in self.mate_data:
            a, b = self.body_of[j["a"]], self.body_of[j["b"]]
            if a is b or (a.static and b.static):
                self.skipped.append("%s (both its parts are held, or move as one)" % j["label"])
                continue
            pa, pb = scale(_vec(j["point"], "joint point"), MM), scale(_vec(j["point_b"], "joint point"), MM)
            za, zb = _vec(j["axis"], "joint axis"), _vec(j["axis_b"], "joint axis")
            if j.get("swap"):  # the second reference is the line or the face the first keeps its distance from
                a, b, pa, pb, za, zb = b, a, pb, pa, zb, za
            try:
                mate = Mate(j["name"], j["mate"], a, b, pa, pb, za, zb)
            except SimulationError as exc:
                raise SimulationError("%s; change the joint, or pass ignore_joints=[%r] to run without it"
                                      % (str(exc).replace(j["name"], j["label"]), j["name"]))
            self.world.add_mate(mate)
            self.mates[j["name"]] = (j, mate)

    @staticmethod
    def _holds(mate: Mate) -> str:
        return {"distance": "the distance between two points (%.4g mm)" % (mate.gap / MM),
                "point_line": "the distance of a point from a line (%.4g mm)" % (mate.off / MM),
                "point_plane": "the height of a point over a face (%.4g mm)" % (mate.height / MM),
                "line_plane": "a line at its height over a face (%.4g mm) and at its angle to it" % (mate.height / MM),
                "lines": "two lines parallel and %.4g mm apart" % (mate.off / MM),
                "plane": "two faces parallel and %.4g mm apart" % (mate.height / MM),
                "parallel": "two axes parallel",
                "angle": "the angle between two axes (%.4g deg)" % (mate.turn / DEG)}[mate.kind]

    # -- couplings: gears, belts, racks and screws ----------------------------------
    def _couplings(self) -> None:
        for c in self.coupling_data:
            kind = COUPLINGS[c["type"]]
            a, b = self.body_of[c["a"]], self.body_of[c["b"]]
            if a is b or (a.static and b.static):
                self.skipped.append("%s (both its parts are held, or move as one)" % c["label"])
                continue
            info: Dict[str, Any] = {"data": c, "kind": kind, "sides": [], "acts": "joints"}
            terms: List[Tuple[Axis, float]] = []
            if kind == "screw":
                lead = float(c.get("pitch") or 0.0) * MM
                if not lead:
                    raise SimulationError("%s has no pitch (the lead of its thread, mm per turn); set it with "
                                          "edit_joint, or pass ignore_joints=[%r]" % (c["label"], c["name"]))
                # the second part's travel along the first one's axis is the lead times its turn about it
                gauge = self.world.add_gauge(Joint(c["name"] + " thread", "free", a, b,
                                                   scale(_vec(c["point"], "joint point"), MM),
                                                   _vec(c["axis"], "joint axis")))
                terms = [(gauge.axes["slide"], 1.0), (gauge.axes["angle"], -lead / (2.0 * math.pi))]
                info["sides"] = [{"what": "thread", "part_a": c["a"], "part_b": c["b"]},
                                 {"what": "turn", "part_a": c["a"], "part_b": c["b"]}]
                info["lead"] = lead
            else:
                if c.get("problem") or not c.get("terms"):
                    raise SimulationError(
                        "%s is a %s joint, which the simulation cannot follow here: %s. Change that, or pass "
                        "ignore_joints=[%r] to run without it" % (
                            c["label"], kind.replace("_", "-and-"),
                            c.get("problem") or "nothing says which joints it couples", c["name"]))
                for term in c["terms"]:
                    motion = "slide" if term["motion"] == "slide" else "angle"
                    if not float(term["coef"]):
                        continue
                    if term["joint"] in self.joints:
                        data, joint = self.joints[term["joint"]]
                        if motion not in joint.axes:
                            raise SimulationError("%s moves %s, which does not %s" % (
                                c["label"], data["label"], "slide" if motion == "slide" else "turn"))
                        terms.append((joint.axes[motion], float(term["coef"]) / (MM if motion == "slide" else DEG)))
                        info["sides"].append({"what": motion, "joint": term["joint"], "part_a": data["a"],
                                              "part_b": data["b"], "part": term.get("part")})
                        continue
                    data = next((j for j in self.joint_data if j["name"] == term["joint"]), None)
                    if data is None or not data.get("active", True) or data["name"] in self.ignored:
                        raise SimulationError(
                            "%s couples %s, which is %s: keep that joint, or pass ignore_joints=[%r] to run "
                            "without the coupling as well" % (
                                c["label"], data["label"] if data else term["joint"],
                                "in ignore_joints" if data is not None and data["name"] in self.ignored
                                else "suppressed" if data is not None else "not a joint of the assembly", c["name"]))
                    # a joint between parts that are held or move as one does not move: its term is constant
                if not terms:
                    self.skipped.append("%s (nothing it couples can move)" % c["label"])
                    continue
            coupling = Coupling(c["name"], terms)
            info["coupling"] = coupling
            if kind != "screw":
                self._mesh(info, a, b)
            self.world.add_coupling(coupling)
            self.couplings[c["name"]] = info

    def _own(self, info: Dict[str, Any], body: Body, motion: str) -> Optional[int]:
        """Which term of a coupling is the joint the gear (or rack) ``body`` itself turns (slides) on."""
        hits = [n for n, side in enumerate(info["sides"]) if side["what"] == motion and side.get("part") in self.body_of
                and self.body_of[side["part"]] is body]
        return hits[0] if len(hits) == 1 else None

    def _mesh(self, info: Dict[str, Any], a: Body, b: Body) -> None:
        """Let a coupling act where the teeth mesh, if its radii say where that is: spur and helical gears
        on parallel axes whose pitch radii add up to the distance between the axes, a ring gear around
        its planet (a belt joint whose radii differ by that distance), and a rack on its pinion. The
        bearings then carry the tooth force. Otherwise it acts as torques in the joints."""
        c, kind, coupling = info["data"], info["kind"], info["coupling"]
        ra, rb = float(c.get("radius") or 0.0) * MM, float(c.get("radius_b") or 0.0) * MM
        if kind == "rack_pinion":
            # the rack is the first part and the pinion the second; the radius is the pinion's
            turn = next((n for n, side in enumerate(info["sides"]) if side["what"] == "angle"), None)
            run_ = next((n for n, side in enumerate(info["sides"]) if side["what"] == "slide"), None)
            info["radius"] = ra
            if turn is None or run_ is None or len(info["sides"]) != 2 or not ra:
                return
            info["own"] = (run_, turn)
            pin, rail = coupling.terms[turn][0].joint, coupling.terms[run_][0].joint
            if pin.a is not b and pin.b is not b:
                return
            centre = pin.pb if pin.b is b else pin.pa
            lean = sub(scale(_vec(c["point"], "joint point"), MM), b.world(centre))
            side = dot(lean, unit(cross(m_vec(pin.a.R, pin.za), m_vec(rail.a.R, rail.za))))
            if abs(side) < 1e-9:
                return
            sign = 1.0 if side > 0.0 else -1.0

            def at_rack(pin: Joint = pin, rail: Joint = rail, body: Body = b, centre: Vec = centre,
                        reach: float = sign * ra) -> Tuple[Vec, Vec]:
                along = m_vec(rail.a.R, rail.za)
                out = unit(cross(m_vec(pin.a.R, pin.za), along))
                return add(body.world(centre), scale(out, reach)), along

            if coupling.mesh(b, a, at_rack):
                info["acts"], info["pair"] = "teeth", (c["b"], c["a"])
            return
        na, nb = self._own(info, a, "angle"), self._own(info, b, "angle")
        if (na is None and nb is None) or not ra or not rb:
            return
        info["own"], info["radii"] = (na, nb), (ra, rb)

        def shaft(n: Optional[int], body: Body, point: Any, axis: Any) -> Tuple[Vec, Vec]:
            """A gear's axis, as a point and a direction in its body: of the joint it turns on, or (a gear
            that is held, like a ring gear) of the coupling's own reference on it."""
            if n is None:
                return body.local(scale(_vec(point, "joint point"), MM)), mt_vec(body.R, unit(_vec(axis, "joint axis")))
            j = coupling.terms[n][0].joint
            return (j.pb if j.b is body else j.pa), mt_vec(body.R, m_vec(j.a.R, j.za))

        (pa_, za_), (pb_, zb_) = shaft(na, a, c["point"], c["axis"]), shaft(nb, b, c["point_b"], c["axis_b"])
        za, zb = m_vec(a.R, za_), m_vec(b.R, zb_)
        info["parallel"] = abs(abs(dot(za, zb)) - 1.0) < 1e-6
        if not info["parallel"]:
            # bevel gears mesh at their pitch radii too; the radii of crossed helical gears, worms and hypoid
            # gears only give the ratio of the teeth
            w = sub(a.world(pa_), b.world(pb_))
            den = 1.0 - dot(za, zb) ** 2
            t = (dot(za, zb) * dot(zb, w) - dot(za, w)) / den
            u = (dot(zb, w) - dot(za, zb) * dot(za, w)) / den
            gap = norm(sub(add(a.world(pa_), scale(za, t)), add(b.world(pb_), scale(zb, u))))
            info["meet"] = gap <= 1e-6 and not c.get("hypoid")
            return
        between = sub(b.world(pb_), a.world(pa_))
        apart = norm(sub(between, scale(za, dot(between, za))))
        inside = kind == "belt"  # a planet in its ring gear turns the way a belt would turn it
        want = abs(ra - rb) if inside else ra + rb
        if apart < 1e-9 or abs(apart - want) > MESH_FIT * apart:
            if kind == "gears":
                self.notes.append("the pitch radii of %s (%.4g and %.4g mm) do not add up to the distance between "
                                  "its axes (%.4g mm), so it acts as torques in the joints and the bearing forces "
                                  "leave out its tooth force" % (c["label"], ra / MM, rb / MM, apart / MM))
            return
        if inside:
            share = -ra / (rb - ra) if ra < rb else ra / (ra - rb)
        else:
            share = ra / (ra + rb)

        def at_teeth(a: Body = a, pa_: Vec = pa_, za_: Vec = za_, b: Body = b, pb_: Vec = pb_,
                     share: float = share) -> Tuple[Vec, Vec]:
            axis = m_vec(a.R, za_)
            centre = a.world(pa_)
            across = sub(b.world(pb_), centre)
            across = sub(across, scale(axis, dot(across, axis)))
            return add(centre, scale(across, share)), cross(axis, unit(across))

        if coupling.mesh(a, b, at_teeth):
            info["acts"], info["pair"] = "teeth", (c["a"], c["b"])
            info["inside"] = inside

    def _check_drives(self) -> None:
        """A coupling ties joint positions together, so a joint it turns cannot also be driven or held
        by a second motor: who delivers what would be anybody's guess, and at different speeds it
        cannot be done at all."""
        if not self.couplings:
            return
        tied, repeated = self.world.conflicts()
        names = ", ".join(info["data"]["label"] for info in self.couplings.values())
        for axes in tied:
            labels = [self.axis_info[ax]["joint"]["label"] for ax in axes if ax in self.axis_info]
            if len(labels) > 1:
                raise SimulationError(
                    "%s are both driven or given a starting speed, but the joints and couplings between them (%s) "
                    "leave them one motion: drive one of them and the couplings move the rest"
                    % (" and ".join(labels), names))
            raise SimulationError("%s is driven or given a starting speed, but its joints and the couplings (%s) "
                                  "leave it no way to move: check the couplings, or leave it undriven"
                                  % (labels[0] if labels else "a joint", names))
        stuck = [self.axis_info[ax]["joint"]["label"] for ax in self.world.stuck if ax in self.axis_info]
        if stuck:
            self.notes.append("%s cannot move: the joints and the couplings (%s) hold %s still (a gear in mesh with one "
                              "that is held, or meshes that ask for different turns)"
                              % (", ".join(stuck), names, "it" if len(stuck) == 1 else "them"))
        if repeated:
            self.notes.append("%s only %s what the joints and the other couplings say already (a second planet on "
                              "one sun, a train that closes on itself): how the load is shared between them cannot "
                              "be known, so trust the sum of their forces, not each one's"
                              % (", ".join(self.couplings[c.name]["data"]["label"] for c in repeated),
                                 "repeats" if len(repeated) == 1 else "repeat"))

    def _show(self, ax: Axis, value: float, unit: bool = False) -> Any:
        k = DEG if ax.kind == "angle" else MM
        if unit:
            return "%.4g %s" % (value / k, "deg" if ax.kind == "angle" else "mm")
        return r(value / k)

    def joint(self, ref: Any) -> Tuple[Dict[str, Any], Joint]:
        data = _find(self.joint_data, ref, "joint")
        if data["name"] in self.mates or data["name"] in self.couplings:
            raise SimulationError("%s is a %s joint: it has no position of its own to drive or measure%s" % (
                data["label"], (MATES.get(data["type"]) or COUPLINGS[data["type"]]).replace("_", " and "),
                "; drive one of the joints it couples" if data["name"] in self.couplings else ""))
        if data["name"] not in self.joints:
            why = ("it is suppressed" if not data.get("active", True) else
                   "it is in ignore_joints" if data["name"] in self.ignored else
                   "it is a fixed joint (its parts move as one)" if data["type"] == "Fixed" else
                   "both its parts are held, or move as one")
            raise SimulationError("%s is not simulated: %s" % (data["label"], why))
        return self.joints[data["name"]]

    def _axis(self, item: Dict[str, Any], where: str) -> Tuple[Dict[str, Any], Axis]:
        data, joint = self.joint(item.get("joint"))
        if not joint.axes:
            raise SimulationError("%s: %s is a ball joint, which has no single angle to drive or measure"
                                  % (where, data["label"]))
        kind = None
        if joint.kind == "cylindrical":
            kind = "slide" if item.get("motion") == "slide" else "angle"
        return data, joint.axis(kind)

    def _joint_settings(self) -> None:
        seen = set()
        for n, item in enumerate(self.args.get("joints") or []):
            where = "joints[%d]" % n
            data, ax = self._axis(item, where)
            if ax in seen:
                raise SimulationError("%s: %s is listed twice" % (where, data["label"]))
            seen.add(ax)
            turning = ax.kind == "angle"
            k = DEG if turning else MM
            info = self.axis_info[ax]

            def number(key: str) -> Optional[float]:
                return None if item.get(key) is None else float(item[key])

            speed, target = number("speed"), number("move_to")
            effort = number("torque" if turning else "force")
            if number("force" if turning else "torque") is not None:
                raise SimulationError("%s: %s %s, so it takes '%s', not '%s'" % (
                    where, data["label"], "turns" if turning else "slides", "torque" if turning else "force",
                    "force" if turning else "torque"))
            if sum(x is not None for x in (speed, target, effort)) > 1:
                raise SimulationError("%s: give one of speed, move_to and %s"
                                      % (where, "torque" if turning else "force"))
            if speed is not None:
                ramp = max(0.0, number("ramp") or 0.0)
                ax.drive = speed_profile(ax.value, speed * k, ramp)
                info["driven"] = "at %g %s/s" % (speed, info["unit"])
                info["peak_rate"] = abs(speed * k)
                end = ax.drive(self.duration)
            elif target is not None:
                time = number("move_time") or self.duration
                if not time > 0.0:
                    raise SimulationError("%s: move_time must be positive" % where)
                goal = target * k
                if turning:  # the short way round is not assumed: the value is on the joint's own scale
                    goal = ax.value + (goal - ax.value)
                ax.drive = move_profile(ax.value, goal, time)
                info["driven"] = "to %g %s in %g s" % (target, info["unit"], time)
                info["peak_rate"] = 1.875 * abs(goal - ax.value) / time
                end = goal
            else:
                end = None
            if end is not None and ((ax.lo is not None and end < ax.lo - 1e-9) or (ax.hi is not None and end > ax.hi + 1e-9)):
                self.notes.append("%s is driven to %s, beyond its limits; a driven joint ignores them"
                                  % (data["label"], self._show(ax, end, unit=True)))
            if effort is not None:
                ax.effort = effort
                info["effort"] = effort
            stiffness, damping, friction = number("stiffness"), number("damping"), number("friction")
            for key, value in (("stiffness", stiffness), ("damping", damping), ("friction", friction)):
                if value is not None and value < 0.0:
                    raise SimulationError("%s: %s must not be negative" % (where, key))
            # per degree or per mm in, per radian or per metre inside
            if stiffness:
                ax.stiffness = stiffness / k
                ax.rest = number("rest") * k if number("rest") is not None else ax.value
                info["spring"] = True
            elif number("rest") is not None:
                raise SimulationError("%s: 'rest' needs 'stiffness'" % where)
            if damping:
                ax.damping = damping / k
            if friction:
                ax.friction = friction
            initial = number("initial_speed")
            if initial is not None:
                if ax.drive is not None:
                    raise SimulationError("%s: a driven joint takes its speed from the drive, not initial_speed" % where)
                ax.initial_rate = initial * k
                info["peak_rate"] = abs(initial * k)
            if not (ax.drive or effort is not None or stiffness or damping or friction or initial is not None):
                raise SimulationError("%s: nothing is set for %s (speed, move_to, torque or force, stiffness, "
                                      "damping, friction, initial_speed)" % (where, data["label"]))

    # -- springs, forces, velocities ---------------------------------------
    def _end(self, item: Dict[str, Any], side: str, where: str) -> Tuple[Body, Vec, str]:
        ref, point = item.get(side), item.get("point_" + side)
        if ref is None:
            if point is None:
                raise SimulationError("%s: give '%s' (a part) or 'point_%s' (a fixed point in space)" % (where, side, side))
            return self.world.ground, scale(_vec(point, "point_" + side), MM), "a fixed point"
        part = self.part(ref)
        body = self.body_of[part["name"]]
        at = scale(_vec(point, "point_" + side), MM) if point is not None else (
            scale(part["cog"], MM) if part.get("cog") is not None else body.x)
        return body, at, part["label"]

    def _springs(self) -> None:
        self.spring_info: List[Dict[str, Any]] = []
        self.spring_parts: List[Tuple[Optional[str], Optional[str]]] = []
        for n, item in enumerate(self.args.get("springs") or []):
            where = "springs[%d]" % n
            a, pa, la = self._end(item, "a", where)
            b, pb, lb = self._end(item, "b", where)
            if a is b or (a.inv_m == 0.0 and b.inv_m == 0.0):
                raise SimulationError("%s: both ends are on parts that do not move against each other" % where)
            stiffness = float(item.get("stiffness") or 0.0)
            damping = float(item.get("damping") or 0.0)
            push = float(item.get("force") or 0.0)
            if stiffness < 0.0 or damping < 0.0:
                raise SimulationError("%s: stiffness and damping must not be negative" % where)
            if not (stiffness or damping or push):
                raise SimulationError("%s: give stiffness (N/mm), damping (N s/mm) or force (N)" % where)
            free = item.get("free_length")
            if free is not None and float(free) < 0.0:
                raise SimulationError("%s: free_length must not be negative" % where)
            name = str(item.get("name") or "spring %d" % (n + 1))
            spring = Spring(name, a, b, pa, pb, stiffness / MM, damping / MM,
                            None if free is None else float(free) * MM, push)
            self.world.add_spring(spring)
            self.spring_info.append({"spring": name, "between": [la, lb]})
            self.spring_parts.append((None if item.get("a") is None else self.part(item["a"])["name"],
                                      None if item.get("b") is None else self.part(item["b"])["name"]))

    def _loads(self) -> None:
        for n, item in enumerate(self.args.get("forces") or []):
            where = "forces[%d]" % n
            part = self.part(item.get("part"))
            body = self.body_of[part["name"]]
            if body.inv_m == 0.0:
                raise SimulationError("%s: %s does not move (it is grounded or held)" % (where, part["label"]))
            force = _vec(item["force"], "force") if item.get("force") is not None else (0.0, 0.0, 0.0)
            moment = _vec(item["torque"], "torque") if item.get("torque") is not None else (0.0, 0.0, 0.0)
            if norm(force) == 0.0 and norm(moment) == 0.0:
                raise SimulationError("%s: give force (N) or torque (N m)" % where)
            point = None
            if item.get("at") is not None:
                point = scale(_vec(item["at"], "at"), MM)
            elif part.get("cog") is not None:
                point = scale(part["cog"], MM)
            start = float(item.get("from") or 0.0)
            end = None if item.get("to") is None else float(item["to"])
            if end is not None and end <= start:
                raise SimulationError("%s: 'to' must be later than 'from'" % where)
            load = self.world.add_load(Load(body, force, moment, point, start, end, bool(item.get("follow"))))
            self.load_info.append((part["name"], load))

    def _velocities(self) -> None:
        for n, item in enumerate(self.args.get("velocities") or []):
            where = "velocities[%d]" % n
            part = self.part(item.get("part"))
            body = self.body_of[part["name"]]
            if body.inv_m == 0.0:
                raise SimulationError("%s: %s does not move (it is grounded or held)" % (where, part["label"]))
            if item.get("linear") is not None:
                body.v = scale(_vec(item["linear"], "linear"), MM)
            if item.get("angular") is not None:
                body.w = scale(_vec(item["angular"], "angular"), DEG)
                # about the part's own centre: the body's centre of mass moves with it
                if part.get("cog") is not None and len(self.members[body.name]) > 1:
                    arm = sub(body.x, scale(part["cog"], MM))
                    body.v = add(body.v, (body.w[1] * arm[2] - body.w[2] * arm[1], body.w[2] * arm[0] - body.w[0] * arm[2],
                                          body.w[0] * arm[1] - body.w[1] * arm[0]))

    # -- contact ---------------------------------------------------------------
    def _contact(self) -> None:
        args, world = self.args, self.world
        friction = args.get("friction")
        world.friction = 0.5 if friction is None else float(friction)
        world.restitution = float(args.get("restitution") or 0.0)
        if world.friction < 0.0 or not 0.0 <= world.restitution <= 1.0:
            raise SimulationError("friction must not be negative, and restitution is between 0 and 1")
        self.lifted: List[str] = []
        if args.get("floor") is not None:
            level = float(args["floor"]) * MM
            world.set_floor((0.0, 0.0, 1.0), level)
            for body in world.moving():
                if not body.shapes:
                    self.notes.append("%s has no shape to rest on the floor with" % self.label(body.name))
                deep = min([h for s in body.shapes for _p, h in collide.floor_points(s, (body.x, body.R), (0.0, 0.0, 1.0), level)],
                           default=0.0)
                if deep < -1e-5:
                    self.notes.append("%s starts %.3g mm below the floor and is pushed up onto it"
                                      % (self.label(body.name), -deep / MM))
        wanted = self._shape_options()
        if not args.get("contacts"):
            return
        jointed = {frozenset((j.a.name, j.b.name)) for j in list(world.joints) + list(world.mates)}
        jointed |= {frozenset((self.body_of[info["data"]["a"]].name, self.body_of[info["data"]["b"]].name))
                    for info in self.couplings.values()}  # gears mesh: their outlines overlap
        bodies = [b for b in world.bodies if b.shapes]
        pairs = []
        for i, a in enumerate(bodies):
            for b in bodies[i + 1:]:
                if a.inv_m == 0.0 and b.inv_m == 0.0:
                    continue
                if frozenset((a.name, b.name)) in jointed:
                    continue  # their shapes meet at the joint
                pairs.append((a, b))
        overlaps = self._real_shapes(pairs, wanted)
        for (a, b), (deepest, allowed) in zip(pairs, overlaps):
            if deepest > allowed:
                self.no_contact.append([self.label(a.name), self.label(b.name)])
                if any(s.kind == "solid" for s in a.shapes + b.shapes):
                    self.real_overlap = True
                continue
            world.pairs.append((a, b) if a.inv_m > 0.0 else (b, a))

    def _shape_options(self) -> Tuple[str, set, set]:
        """What was asked for: ('auto', 'hull' or 'real', the parts to collide with their real shape
        whatever that says, the parts to collide as their convex hull whatever it says)."""
        args = self.args
        mode = str(args.get("contact_shape") or "auto").strip().lower()
        if mode not in CONTACT_SHAPES:
            raise SimulationError("contact_shape must be 'auto', 'hull' or 'real', not %r" % args.get("contact_shape"))
        real = {self.part(ref)["name"] for ref in args.get("real_shapes") or []}
        hull = {self.part(ref)["name"] for ref in args.get("hull_shapes") or []}
        both = sorted(real & hull)
        if both:
            raise SimulationError("%s is in both real_shapes and hull_shapes: name it in one"
                                  % ", ".join(self.part(n)["label"] for n in both))
        if (mode != "auto" or real or hull) and not args.get("contacts"):
            self.notes.append("contact_shape, real_shapes and hull_shapes are about parts colliding with each "
                              "other: they have no effect without contacts=true (the floor always meets a part's "
                              "outermost points)")
        return mode, real, hull

    def _deepest(self, a: Body, b: Body) -> Tuple[float, float]:
        """How deep two bodies are in each other where they are now, and how deep they may be and still
        count as touching (real shapes are only as true as their triangles and their grid)."""
        deepest = max([c[3] for sa in a.shapes for sb in b.shapes
                       for c in collide.pair_contacts(sa, (a.x, a.R), sb, (b.x, b.R))], default=0.0)
        allowed = OVERLAP + max([getattr(s, "slack", 0.0) for s in a.shapes] + [0.0]) \
            + max([getattr(s, "slack", 0.0) for s in b.shapes] + [0.0])
        return deepest, allowed

    def _real_shapes(self, pairs: List[Tuple[Body, Body]], wanted: Tuple[str, set, set]) -> List[Tuple[float, float]]:
        """Give the parts that are to collide with their real shape (holes, hollows and inside corners
        included) that shape in place of their convex hull, and say for every part which it got and
        why. Returns, per pair, how deep the two are in each other at the start and how deep they may
        be."""
        mode, forced, kept = wanted
        colliding = {id(body) for pair in pairs for body in pair}
        why: Dict[int, str] = {}  # outline -> why it collides as it does
        chosen: Dict[int, bool] = {}
        dented: Dict[int, bool] = {}
        for n, (body, shape, part, data) in enumerate(self.outlines):
            mesh = data.get("mesh")
            chosen[n] = False
            if shape.kind == "sphere":
                why[n] = "a ball collides as an exact sphere"
            elif part["name"] in kept:
                why[n] = "named in hull_shapes"
            elif id(body) not in colliding:
                why[n] = "there is no part it could collide with (the floor meets a part's outermost points anyway)"
            elif not mesh or not mesh.get("triangles"):
                why[n] = "no closed surface of it was available"
                if part["name"] in forced or mode == "real":
                    self.notes.append("%s collides as its convex hull: no closed surface of it was available"
                                      % part["label"])
            elif mode == "hull" and part["name"] not in forced:
                why[n] = "contact_shape is 'hull'"
            else:
                try:
                    share, dented[n] = concave.hollow(mesh["points"], mesh["triangles"])
                except concave.MeshError as exc:
                    why[n] = "its surface is not closed (%s)" % exc
                    if part["name"] in forced or mode == "real":
                        self.notes.append("%s collides as its convex hull: %s" % (part["label"], why[n]))
                    continue
                if part["name"] in forced:
                    chosen[n], why[n] = True, "named in real_shapes"
                elif mode == "real":
                    chosen[n], why[n] = True, "contact_shape is 'real'"
                elif share > REAL_FROM:
                    chosen[n] = True
                    why[n] = ("%.3g %% of its convex hull is empty (holes, hollows, inside corners): auto takes the "
                              "real shape above %g %%" % (share * 100.0, REAL_FROM * 100.0))
                else:
                    why[n] = ("it is convex" if not dented[n] else "%.2g %% of its convex hull is empty: auto keeps "
                              "the hull up to %g %%, name the part in real_shapes to use its real shape"
                              % (share * 100.0, REAL_FROM * 100.0))
        first = [self._deepest(a, b) for a, b in pairs]
        of_body: Dict[int, List[int]] = {}
        for n, (body, _shape, _part, _data) in enumerate(self.outlines):
            of_body.setdefault(id(body), []).append(n)
        if mode == "auto":
            # parts whose hulls are in each other at the start (a pin in its hole, a part in its nest)
            for (a, b), (deepest, allowed) in zip(pairs, first):
                if deepest <= allowed:
                    continue
                for body, other in ((a, b), (b, a)):
                    for n in of_body.get(id(body), []):
                        if dented.get(n) and not chosen[n]:
                            chosen[n] = True
                            why[n] = "its convex hull is in %s at the start, its real shape may not be" % self.label(other.name)
        todo = [n for n in sorted(chosen) if chosen[n]]
        cells = max(concave.FEWEST_CELLS, min(concave.CELLS, CELL_BUDGET // max(1, len(todo))))
        started = time.time()
        built: Dict[int, Any] = {}
        changed = set()
        for n in todo:
            body, hull, part, data = self.outlines[n]
            if time.time() - started > BUILD_LIMIT:
                chosen[n] = False
                why[n] = "building the real shapes took too long, so this one stayed a convex hull"
                self.notes.append("%s collides as its convex hull: building the real shapes of %d parts took more than "
                                  "%g s (name fewer in real_shapes, or the others in hull_shapes)"
                                  % (part["label"], len(todo), BUILD_LIMIT))
                continue
            mesh = data["mesh"]
            try:
                solid = concave.Solid([sub(scale(q, MM), body.x) for q in mesh["points"]], mesh["triangles"], cells,
                                      hull, float(mesh.get("tolerance") or 0.0) * MM)
            except concave.MeshError as exc:
                chosen[n] = False
                why[n] = "its surface is not closed (%s)" % exc
                self.notes.append("%s collides as its convex hull: %s" % (part["label"], why[n]))
                continue
            if hasattr(hull, "owner"):
                solid.owner = hull.owner  # still that part's shape, for the loads on one part
            body.shapes[body.shapes.index(hull)] = solid
            built[n] = solid
            changed.add(id(body))
        report: Dict[str, Dict[str, Any]] = {}
        for n, (body, shape, part, data) in enumerate(self.outlines):
            kind = "ball" if shape.kind == "sphere" else "real shape" if n in built else "convex hull"
            item = report.setdefault(part["name"], {"part": part["label"], "collides_as": kind, "why": why[n]})
            if n in built:
                solid = built[n]
                if item["collides_as"] != "real shape":  # another solid of the part stayed a hull
                    item.update(collides_as="real shape", why=why[n])
                item["cell_mm"] = r(max(item.get("cell_mm", 0.0), solid.cell / MM), 3)
                item["triangles"] = item.get("triangles", 0) + len(solid.triangles)
        if built or forced or kept or mode != "auto" or any(d.get("mesh") for _b, _s, _p, d in self.outlines):
            self.shape_report = list(report.values())
        if built:
            sizes = sorted(s.cell / MM for s in built.values())
            slack = max(s.slack for s in built.values()) / MM
            self.notes.append(
                "real shapes are felt through a grid of %s mm cells: a hole, slot or step smaller than a cell is not "
                "felt, a wall thinner than a cell can be passed in one time step, and parts that are less than "
                "%.2g mm in each other at the start count as touching" % ("%.3g" % sizes[0] if sizes[-1] - sizes[0] < 0.05 * sizes[0]
                                       else "%.3g to %.3g" % (sizes[0], sizes[-1]), slack + OVERLAP / MM))
        return [self._deepest(a, b) if id(a) in changed or id(b) in changed else found
                for (a, b), found in zip(pairs, first)]

    def _until(self) -> None:
        item = self.args.get("until")
        if not item:
            return
        data, ax = self._axis(item, "until")
        if item.get("value") is None:
            raise SimulationError("until: give the 'value' the joint is to reach")
        self.crossings.append((ax, float(item["value"]) * (DEG if ax.kind == "angle" else MM), True))

    # -- time step ---------------------------------------------------------------
    def _choose_step(self) -> float:
        world = self.world
        given = self.args.get("time_step")
        if given is not None:
            h = float(given) * 1e-3
            if not h > 0.0:
                raise SimulationError("time_step must be positive (milliseconds)")
        else:
            h = DEFAULT_STEP
            turn = max([info.get("peak_rate", 0.0) for ax, info in self.axis_info.items() if ax.kind == "angle"]
                       + [norm(b.w) for b in world.moving()] + [0.0])
            if turn > 0.0:
                h = min(h, 0.02 / turn)  # about a degree per step
            stiffest = world.stiffest()
            if stiffest > 0.0:
                h = min(h, 0.2 / stiffest)  # thirty steps per oscillation of the stiffest spring
            h = max(h, SMALLEST_STEP, self.duration / MAX_STEPS)
        per, h = step_count(self.duration, self.samples, h)
        if per * self.samples > MAX_STEPS:
            raise SimulationError("%g s in steps of %.3g ms is %d steps, more than %d: shorten the duration or "
                                  "use a larger time_step" % (self.duration, h * 1e3, per * self.samples, MAX_STEPS))
        stiff = world.mark_stiff(h)
        if stiff:
            self.notes.append("too stiff for the time step, so integrated implicitly (stable, but it damps their "
                              "oscillation): %s" % ", ".join(sorted(set(self._joint_label(n) for n in stiff))))
        return h

    def _joint_label(self, name: str) -> str:
        return self.joints[name][0]["label"] if name in self.joints else name

    # -- running -----------------------------------------------------------------
    def run(self, time_limit: Optional[float] = None) -> Recording:
        return run(self.world, self.duration, self.samples, self.step, self.crossings, REST,
                   bool(self.args.get("stop_at_rest")), time_limit,
                   watch=self.watched.step if self.watched is not None else None)

    def watch(self, ref: Any, at: Optional[float] = None) -> Any:
        """Keep the forces on one part at one moment of the run (see ``loads``): the moment of the largest
        joint force on it, or the time ``at`` (s). Call before ``run``; the result is read from what this
        returns."""
        from .loads import Watch

        self.watched = Watch(self, ref, at)
        return self.watched

    def placement(self, rec: Recording, part_name: str, index: int) -> Tuple[Tuple[float, float, float, float], Vec]:
        """How a part has moved at a sample: the rotation (a quaternion x, y, z, w) and then the shift (mm)
        to apply to where it was at the start, in the document's coordinates."""
        body = self.body_of[part_name]
        x, q = rec.poses[body.name][index]
        from .vec import q_matrix

        moved = sub(x, m_vec(q_matrix(q), self.start_x[body.name]))
        return q, scale(moved, 1.0 / MM)

    def moving_parts(self) -> List[str]:
        return [p["name"] for p in self.parts if self.body_of[p["name"]].inv_m > 0.0]

    # -- reporting ---------------------------------------------------------------
    def report(self, rec: Recording, rows: int = 10) -> Dict[str, Any]:
        world = self.world
        n = len(rec.times)
        out: Dict[str, Any] = {"simulated_s": r(rec.times[-1]), "time_step_ms": r(rec.step * 1e3), "samples": n - 1}
        if rec.stopped == "time":
            out["stopped"] = ("ran out of computing time at %.4g s of %g s: shorten the duration, or use a larger "
                              "time_step" % (rec.times[-1], self.duration))
        elif rec.stopped == "rest":
            out["stopped"] = "everything came to rest"
        elif rec.stopped == "reached":
            out["stopped"] = "the joint reached the value in 'until'"
        out["gravity_m_s2"] = [r(c) for c in world.gravity]

        bodies = []
        for b in world.moving():
            poses, vels = rec.poses[b.name], rec.velocities[b.name]
            members = self.members[b.name]
            item: Dict[str, Any] = {"part": members[0]["label"]}
            if len(members) > 1:
                item["with"] = [p["label"] for p in members[1:]]
            item["mass_kg"] = r(b.mass)
            item["moved_mm"] = r(norm(sub(poses[-1][0], poses[0][0])) / MM)
            item["turned_deg"] = r(norm(q_rotvec(poses[-1][1])) / DEG)
            item["position_mm"] = [r(c / MM) for c in poses[-1][0]]
            speeds = [norm(v) for v, _w in vels]
            item["max_speed_mm_s"] = r(max(speeds) / MM)
            item["end_speed_mm_s"] = r(speeds[-1] / MM)
            spin = max(norm(w) for _v, w in vels)
            if spin > 1e-9:
                item["max_spin_deg_s"] = r(spin / DEG)
            bodies.append(item)
        out["moving"] = bodies[:40]
        if len(bodies) > 40:
            out["moving_truncated"] = "%d more" % (len(bodies) - 40)
        held = [p["label"] for p in self.parts if self.body_of[p["name"]].inv_m == 0.0]
        if held:
            out["held"] = held[:40]

        joints = []
        for name, (data, joint) in self.joints.items():
            item = {"joint": data["label"], "type": joint.kind}
            for kind, ax in joint.axes.items():
                info = self.axis_info[ax]
                k, row = info["k"], rec.axes[(name, kind)]
                values = row["value"]
                entry: Dict[str, Any] = {"unit": info["unit"], "start": r(values[0] / k), "end": r(values[-1] / k),
                                         "min": r(min(values) / k), "max": r(max(values) / k),
                                         "max_speed": r(max(abs(x) for x in row["rate"]) / k),
                                         "end_speed": r(row["rate"][-1] / k)}
                effort = "torque_Nm" if kind == "angle" else "force_N"
                if info.get("driven"):
                    # efforts are means over the time since the previous sample, so the work done in it is
                    # the effort times how far the joint moved, and the power that over the time it took
                    drive = row["drive"][1:] or [0.0]
                    work = [row["drive"][i] * (values[i] - values[i - 1]) for i in range(1, n)]
                    power = [w / (rec.times[i + 1] - rec.times[i]) for i, w in enumerate(work)] or [0.0]
                    peak = max(drive, key=abs)
                    entry["driven"] = info["driven"]
                    entry["drive_" + effort] = {"peak": r(peak), "at_s": r(rec.times[1 + drive.index(peak)]),
                                                "rms": r(math.sqrt(sum(d * d for d in drive) / len(drive))),
                                                "end": r(drive[-1])}
                    entry["drive_power_W"] = {"peak": r(max(power, key=abs)), "end": r(power[-1])}
                    entry["drive_work_J"] = r(sum(work))
                if info.get("effort") is not None:
                    entry["applied_" + effort] = info["effort"]
                stops = [x for x in row["stop"][1:] if x != 0.0]
                if stops:
                    entry["stop_" + effort] = {"peak": r(max(stops, key=abs)), "end": r(row["stop"][-1])}
                if ax.stiffness > 0.0:
                    entry["spring_" + effort] = {"peak": r(max(row["spring"][1:] or [0.0], key=abs)),
                                                 "end": r(row["spring"][-1])}
                if ax.friction > 0.0:
                    entry["friction_" + effort] = {"peak": r(max(row["friction"][1:] or [0.0], key=abs)),
                                                   "end": r(row["friction"][-1])}
                if ax.lo is not None or ax.hi is not None:
                    entry["limits"] = [None if ax.lo is None else r(ax.lo / k), None if ax.hi is None else r(ax.hi / k)]
                item["angle" if kind == "angle" else "travel"] = entry
            forces = [norm(f) for f in rec.joints[name]["force"][1:]] or [0.0]
            peak = max(forces)
            item["force_N"] = {"peak": r(peak), "at_s": r(rec.times[1 + forces.index(peak)]) if n > 1 else 0.0,
                               "end": r(forces[-1])}
            moments = [norm(m) for m in rec.joints[name]["moment"][1:]] or [0.0]
            if max(moments) > 1e-9:
                item["moment_Nm"] = {"peak": r(max(moments)), "end": r(moments[-1])}
            joints.append(item)
        for name, (data, mate) in self.mates.items():
            item = {"joint": data["label"], "type": MATES[data["type"]], "holds": self._holds(mate)}
            forces = [norm(f) for f in rec.mates[name]["force"][1:]] or [0.0]
            peak = max(forces)
            item["force_N"] = {"peak": r(peak), "at_s": r(rec.times[1 + forces.index(peak)]) if n > 1 else 0.0,
                               "end": r(forces[-1])}
            moments = [norm(m) for m in rec.mates[name]["moment"][1:]] or [0.0]
            if max(moments) > 1e-9:
                peak = max(moments)
                item["moment_Nm"] = {"peak": r(peak), "at_s": r(rec.times[1 + moments.index(peak)]) if n > 1 else 0.0,
                                     "end": r(moments[-1])}
            joints.append(item)
        if joints:
            out["joints"] = joints[:40]
        couplings = [self._coupling_report(rec, info) for info in self.couplings.values()]
        if couplings:
            out["couplings"] = couplings[:30]
        if self.skipped:
            out["joints_without_effect"] = self.skipped[:20]
        if self.ignored:
            out["joints_ignored"] = sorted(self._label_of_joint(nm) for nm in self.ignored)

        springs = []
        for info, s in zip(self.spring_info, world.springs):
            row = rec.springs[s.name]
            entry = dict(info, length_mm={"start": r(row["length"][0] / MM), "end": r(row["length"][-1] / MM),
                                          "min": r(min(row["length"]) / MM), "max": r(max(row["length"]) / MM)})
            forces = row["force"][1:] or [0.0]
            entry["force_N"] = {"peak": r(max(forces, key=abs)), "end": r(forces[-1]), "sign": "+ pushes apart"}
            springs.append(entry)
        if springs:
            out["springs"] = springs

        contacts = []
        for (a, b), series in sorted(rec.contacts.items()):
            first = next((i for i, f in enumerate(series) if f > 0.0), None)
            if first is None:
                continue
            contacts.append({"between": [self.label(a), "the floor" if b == "ground" else self.label(b)],
                             "first_at_s": r(rec.times[max(first - 1, 0)]), "peak_force_N": r(max(series)),
                             "end_force_N": r(series[-1])})
        if contacts:
            out["contacts"] = contacts[:30]
        if self.no_contact:
            out["not_colliding"] = {"pairs": self.no_contact[:20],
                                    "why": "their shapes (convex hulls) overlap at the start, so they pass through "
                                           "each other"}
            if self.real_overlap:
                out["not_colliding"]["why"] = (
                    "their shapes overlap at the start, so they pass through each other (the real shape where a "
                    "part collides with it, see contact_shapes; its convex hull otherwise)")
        if self.shape_report:
            out["contact_shapes"] = self.shape_report[:40]

        events = []
        rested = None
        for e in rec.events:
            kind = e["event"]
            if kind == "stop":
                data, joint = self.joints[e["joint"]]
                ax = joint.axes[e["axis"]]
                k = self.axis_info[ax]["k"]
                limit = ax.hi if e["side"] == "hi" else ax.lo
                events.append({"t_s": r(e["t"]), "event": "%s reached its %s limit (%s) at %.4g %s/s" % (
                    data["label"], "upper" if e["side"] == "hi" else "lower", self._show(ax, limit or 0.0, unit=True),
                    e["speed"] / k, self.axis_info[ax]["unit"])})
            elif kind == "contact":
                events.append({"t_s": r(e["t"]), "event": "%s touched %s at %.4g mm/s" % (
                    self.label(e["a"]), "the floor" if e["b"] == "ground" else self.label(e["b"]), e["speed"] / MM)})
            elif kind == "reached":
                data, joint = self.joints[e["joint"]]
                ax = joint.axes[e["axis"]]
                k = self.axis_info[ax]["k"]
                out["reached"] = {"joint": data["label"], "value": r(e["value"] / k), "unit": self.axis_info[ax]["unit"],
                                  "at_s": r(e["t"]), "speed": r(e["rate"] / k)}
            elif kind == "rest":
                rested = e["since"]
                events.append({"t_s": r(e["t"]), "event": "everything at rest (since %.4g s)" % e["since"]})
        if self.crossings and "reached" not in out:
            ax, value, _stop = self.crossings[0]
            out["reached"] = False
            out["note_until"] = "%s did not reach %s in %.4g s" % (
                self.axis_info[ax]["joint"]["label"], self._show(ax, value, unit=True), rec.times[-1])
        if events:
            out["events"] = events[:30]
        still = all(norm(rec.velocities[b.name][-1][0]) <= REST[0] and norm(rec.velocities[b.name][-1][1]) <= REST[1]
                    for b in world.moving())
        out["at_rest_at_end"] = bool(still)
        if still and rested is not None:
            out["at_rest_since_s"] = r(rested)

        total = [k + p for k, p in zip(rec.kinetic, rec.potential)]
        out["energy_J"] = {"kinetic": {"start": r(rec.kinetic[0]), "peak": r(max(rec.kinetic)), "end": r(rec.kinetic[-1])},
                           "potential_change": r(rec.potential[-1] - rec.potential[0]),
                           "total_change": r(total[-1] - total[0])}
        out["series"] = self.series(rec, rows)
        notes = list(self.notes)
        if not rec.start_settled:
            notes.append("no starting speeds of the parts were found that agree with the driven joints and starting "
                         "speeds, so the speeds at the start are an estimate and the mechanism may be jerked in the "
                         "first steps. The usual cause is a joint driven from a position where it cannot move the "
                         "mechanism (a dead point): start a little away from it, or drive another joint")
        if rec.unsettled:
            notes.append("in %d of the %d steps the joints did not come to agree, so the forces, torques and energy "
                         "there are an estimate. The usual cause is a mechanism that cannot move the way it is driven "
                         "(it locks, or a driven joint pushes it against a stop)" % (rec.unsettled, rec.substeps))
        if notes:
            out["notes"] = notes[:12]
        return out

    def _label_of_joint(self, name: str) -> str:
        return next((j["label"] for j in self.joint_data if j["name"] == name), name)

    # -- couplings ---------------------------------------------------------------
    @staticmethod
    def _stats(rec: Recording, series: Sequence[float]) -> Dict[str, Any]:
        """Peak (the largest either way, with its sign and time), RMS and end of a series of sample means."""
        values = list(series[1:]) or [0.0]
        peak = max(values, key=abs)
        return {"peak": r(peak), "at_s": r(rec.times[1 + values.index(peak)]) if len(rec.times) > 1 else 0.0,
                "rms": r(math.sqrt(sum(v * v for v in values) / len(values))), "end": r(values[-1])}

    def _transmitted(self, rec: Recording, info: Dict[str, Any]) -> List[Tuple[str, str, List[float]]]:
        """What a coupling puts into each joint over the run: (what, unit, series)."""
        coupling = info["coupling"]
        series = rec.couplings[coupling.name]
        out = []
        for (ax, coef), side in zip(coupling.terms, info["sides"]):
            unit_ = "Nm" if ax.kind == "angle" else "N"
            if info["kind"] == "screw":
                what = "thread_force" if side["what"] == "thread" else "torque"
            else:
                what = "%s_on_%s" % ("torque" if ax.kind == "angle" else "force", self._joint_label(side["joint"]))
            out.append((what, unit_, [coef * e for e in series]))
        return out

    def _tooth_force(self, rec: Recording, info: Dict[str, Any]) -> Optional[Tuple[str, List[float]]]:
        """The force between the two parts of a coupling along their common tangent, where the radii
        say where they touch: (what it is, its series). None where they only give a ratio."""
        coupling = info["coupling"]
        series = rec.couplings[coupling.name]
        if coupling.pair is not None:
            return ("rack_force" if info["kind"] == "rack_pinion" else "tooth_force",
                    [abs(e / coupling.slip) for e in series])
        if info["kind"] == "rack_pinion" and info.get("own"):
            return "rack_force", [abs(coupling.terms[info["own"][0]][1] * e) for e in series]
        if info["kind"] in ("gears", "belt") and info.get("own") and (info.get("parallel") or info.get("meet")):
            side = 0 if info["own"][0] is not None else 1  # the torque on either gear's own joint, at its radius
            n, radius = info["own"][side], info["radii"][side]
            return ("belt_pull" if info["kind"] == "belt" else "tooth_force",
                    [abs(coupling.terms[n][1] * e) / radius for e in series])
        return None

    def _coupling_report(self, rec: Recording, info: Dict[str, Any]) -> Dict[str, Any]:
        data, kind = info["data"], info["kind"]
        item: Dict[str, Any] = {"coupling": data["label"], "type": kind.replace("_", " and "),
                                "between": [self.part(data["a"])["label"], self.part(data["b"])["label"]]}
        if kind == "screw":
            item["lead_mm"] = r(info["lead"] / MM)
        elif data.get("ratio") is not None:
            item["ratio"] = r(float(data["ratio"]), 6)
            if data.get("relative_to"):
                item["relative_to"] = data["relative_to"]
        for what, unit_, series in self._transmitted(rec, info):
            item["%s_%s" % (what, unit_)] = self._stats(rec, series)
        tooth = self._tooth_force(rec, info)
        if tooth is not None:
            item["%s_N" % tooth[0]] = self._stats(rec, tooth[1])
        if kind == "screw":
            item["acts"] = ("as a force along the screw and a torque about it between the two parts (+ on the "
                            "second); the bearings and guides of the two carry them")
        elif info["acts"] == "teeth":
            item["acts"] = ("as a force between the two parts where their pitch circles touch, along the common "
                            "tangent (no pressure-angle or helix component): the joint forces of the two include it")
        else:
            item["acts"] = ("as torques and forces in the joints it couples: the forces of those joints leave out "
                            "what the %s on their bearings" % ("belt's tension puts" if kind == "belt" else "teeth put"))
            if tooth is not None and kind != "rack_pinion":
                item["acts"] += ("; belt_pull_N is the pull of the tight side over the slack one, the torque over the "
                                 "pulley's radius" if kind == "belt" else
                                 "; tooth_force_N is the torque over the pitch radius given for the gear")
        return item

    def columns(self, rec: Recording, limit: Optional[int] = None) -> List[Tuple[str, List[float]]]:
        """The recorded series as named columns, in the user's units."""
        cols: List[Tuple[str, List[float]]] = [("t_s", list(rec.times))]
        short: List[Tuple[str, List[float]]] = []
        for name, (data, joint) in self.joints.items():
            for kind, ax in joint.axes.items():
                info = self.axis_info[ax]
                k, row, unit_ = info["k"], rec.axes[(name, kind)], info["unit"]
                label = data["label"] if len(joint.axes) == 1 else "%s %s" % (data["label"], kind)
                effort = "Nm" if kind == "angle" else "N"
                short.append(("%s_%s" % (label, unit_), [x / k for x in row["value"]]))
                cols.append(short[-1])
                cols.append(("%s_%s_s" % (label, unit_), [x / k for x in row["rate"]]))
                if info.get("driven"):
                    short.append(("%s_drive_%s" % (label, effort), row["drive"]))
                    cols.append(short[-1])
                for what in ("stop", "spring", "friction", "damper"):
                    if any(x != 0.0 for x in row[what]):
                        cols.append(("%s_%s_%s" % (label, what, effort), row[what]))
            cols.append(("%s_force_N" % data["label"], [norm(f) for f in rec.joints[name]["force"]]))
        for name, (data, _mate) in self.mates.items():
            cols.append(("%s_force_N" % data["label"], [norm(f) for f in rec.mates[name]["force"]]))
            if any(norm(m) > 1e-9 for m in rec.mates[name]["moment"]):
                cols.append(("%s_moment_Nm" % data["label"], [norm(m) for m in rec.mates[name]["moment"]]))
        for info in self.couplings.values():
            label = info["data"]["label"]
            tooth = self._tooth_force(rec, info)
            through = [("%s_%s_%s" % (label, what, unit_), series) for what, unit_, series in self._transmitted(rec, info)]
            if tooth is not None:
                cols.append(("%s_%s_N" % (label, tooth[0]), tooth[1]))
                short.append(cols[-1])
            elif through:
                short.append(through[0])
            cols += through
        for s in self.world.springs:
            cols.append(("%s_length_mm" % s.name, [x / MM for x in rec.springs[s.name]["length"]]))
            cols.append(("%s_force_N" % s.name, rec.springs[s.name]["force"]))
        for b in self.world.moving():
            label = self.label(b.name)
            for i, axis_name in enumerate("xyz"):
                column = ("%s_%s_mm" % (label, axis_name), [p[0][i] / MM for p in rec.poses[b.name]])
                cols.append(column)
                if not self.joints:
                    short.append(column)
            cols.append(("%s_speed_mm_s" % label, [norm(v) / MM for v, _w in rec.velocities[b.name]]))
        for (a, b), series in sorted(rec.contacts.items()):
            cols.append(("%s_on_%s_N" % (self.label(a), "floor" if b == "ground" else self.label(b)),
                         series + [0.0] * (len(rec.times) - len(series))))
        cols.append(("kinetic_J", rec.kinetic))
        cols.append(("potential_J", rec.potential))
        if limit is not None:
            return [cols[0]] + short[:limit]
        return cols

    def series(self, rec: Recording, rows: int) -> Dict[str, Any]:
        """A few evenly spaced rows of the most telling columns, for the result."""
        cols = self.columns(rec, limit=7)
        n = len(rec.times)
        count = max(2, min(int(rows) + 1, n))
        picked = sorted({int(round(i * (n - 1) / float(count - 1))) for i in range(count)})
        return {"columns": [c[0] for c in cols], "rows": [[r(c[1][i]) for c in cols] for i in picked]}

    def csv(self, rec: Recording) -> str:
        cols = self.columns(rec)
        lines = [",".join('"%s"' % c[0].replace('"', "'") for c in cols)]
        for i in range(len(rec.times)):
            lines.append(",".join("%.6g" % c[1][i] for c in cols))
        return "\n".join(lines) + "\n"


__all__ = ["Scenario", "SimulationError", "move_profile", "speed_profile", "unit"]
