"""The forces on one part at one moment of a run, as the loads of a stress analysis of that part.

A :class:`Watch` looks at the world after every step of a run and keeps what acted on the part in one
of them: the step in which a joint of the part carried its largest force, or the step at a given
time. ``result`` then lists every force and moment on the part with the part's mass, acceleration
and spin, checks that they add up to the mass times the acceleration (and the moments to what turns
the part), and writes them as arguments for ``analyze_stress``.

Everything is given in the part's own coordinates: the document's, with the part where it is in the
document. That is where the run started and where ``analyze_stress`` takes the part's faces from, so
a force on a part that has turned by then is turned back with it.

What a step knows: the forces act over the step, along the directions the joints had when it began,
and the acceleration is the change of velocity over it. The sum of the forces is then the mass times
that acceleration exactly; the moments agree to the size of the step.
"""

from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .engine import SimulationError, World
from .scenario import DEG, MM, r
from .vec import Vec, add, cross, dot, from_rows, m_vec, mt_vec, norm, rotate_inertia, scale, sub, unit

ZERO: Vec = (0.0, 0.0, 0.0)
STANDARD_GRAVITY = 9.80665
BALANCED = 0.03  # loads that add up to within 3 % of the largest of them are in balance
TOGETHER = 12  # joints of one mechanism that are solved as one system while a part's loads are taken
FRAME = ("the part's own coordinates: the document's, with the part where it is in the document now (where the run "
         "started), not where it was at this moment. Forces, moments, points and gravity are turned back with the "
         "part, so they fit its faces as analyze_stress sees them")
AXIS_PARTS = (("motor", "drive_effort"), ("stop", "stop_effort"), ("friction", "friction_effort"),
              ("spring", "spring_effort"), ("damper", "damper_effort"), ("applied", "effort"))


def _axis_effort(ax: Any) -> float:
    """Everything that acts along a joint's axis on its second part: a torque (N m) or a force (N)."""
    return (ax.drive_effort + ax.stop_effort + ax.friction_effort + ax.spring_effort + ax.damper_effort
            + ax.effort)


def _round(v: Sequence[float], digits: int = 5) -> List[float]:
    return [r(c, digits) for c in v]


class Watch:
    """What acts on one part, kept for one step of the run."""

    def __init__(self, scenario: Any, ref: Any, at: Optional[float] = None) -> None:
        s = self.s = scenario
        self.part = s.part(ref)
        name = self.name = self.part["name"]
        self.body = s.body_of[name]
        if at is not None and not 0.0 <= float(at) <= s.duration:
            raise SimulationError("loads_at (%g s) is outside the run: 0 to %g s" % (float(at), s.duration))
        self.at = None if at is None else float(at)
        self.joints = [(d, j, 1.0 if d["b"] == name else -1.0) for d, j in s.joints.values()
                       if name in (d["a"], d["b"])]
        self.mates = [(d, m, 1.0 if m.b is self.body else -1.0) for d, m in s.mates.values()
                      if name in (d["a"], d["b"])]
        self.best = (-1.0, -1.0)
        self.shot: Optional[Dict[str, Any]] = None
        self._solve_together()

    def _solve_together(self) -> None:
        """Have the joints of the part's mechanism solved as one system, so that their forces agree
        within each step: solved one by one they only agree over a few steps, which leaves the forces of
        a single step after a sudden change (the start, a stop, a force switched on) well off."""
        world = self.s.world
        bodies = {self.body}
        joints: List[Any] = []
        grown = True
        while grown:
            grown = False
            for j in world.joints:
                if j not in joints and (j.a in bodies or j.b in bodies):
                    joints.append(j)
                    grown = True
                    bodies |= {b for b in (j.a, j.b) if b.inv_m > 0.0}
        self.loose = len(joints) > TOGETHER
        if self.loose:  # too many to solve as one: the part's own joints at least
            joints = [j for j in joints if self.body in (j.a, j.b)][:TOGETHER]
        if joints:
            world.together.append(joints)
        world.iterations = max(world.iterations, 4)

    # -- during the run ----------------------------------------------------------
    def step(self, world: World, h: float) -> None:
        if self.at is not None:
            if self.shot is None and world.time >= self.at - 1e-9:
                self.shot = self._take(world, h)
            return
        force = moment = 0.0
        for _d, j, _side in self.joints:
            f = j.force
            for ax in j.axes.values():
                if ax.kind == "slide":
                    f = add(f, scale(j.z, _axis_effort(ax)))
            force, moment = max(force, norm(f)), max(moment, norm(j.moment))
        for _d, mate, _side in self.mates:
            force, moment = max(force, norm(mate.force)), max(moment, norm(mate.moment))
        if not self.joints and not self.mates:
            # nothing holds the part: the moment of its hardest contact
            for c in world.contacts:
                if self._touches(c):
                    force += c.acc / (h * h) + c.kick / h
        size = (force if force > 1e-9 else 0.0, moment)
        if size > self.best:
            self.best = size
            self.shot = self._take(world, h)

    def _touches(self, c: Any) -> int:
        """1 if the part is the first body of a contact, -1 if the second, 0 if it is not in it."""
        if c.a is self.body and getattr(c.sa, "owner", self.name) == self.name:
            return 1
        if c.b is self.body and getattr(c.sb, "owner", self.name) == self.name:
            return -1
        return 0

    def _take(self, world: World, h: float) -> Dict[str, Any]:
        """Everything on the part in the step just done: (kind, who, force, moment, point) in world
        coordinates and SI units, the force acting at the point."""
        name, b, s = self.name, self.body, self.s
        items: List[Tuple[str, Any, Vec, Vec, Vec, Any]] = []
        hits: List[str] = []
        for data, j, side in self.joints:
            f, m = j.force, j.moment
            parts: List[Tuple[str, str, float]] = []
            for ax in j.axes.values():
                effort = _axis_effort(ax)
                if effort:
                    if ax.kind == "angle":
                        m = add(m, scale(j.z, effort))
                    else:
                        f = add(f, scale(j.z, effort))
                    parts += [(what, ax.kind, getattr(ax, key)) for what, key in AXIS_PARTS if getattr(ax, key)]
                if ax.hit is not None:
                    hits.append("%s reached its stop" % data["label"])
            items.append(("joint", data, scale(f, side), scale(m, side), add(j.b.xn, j.rb), parts))
        for data, mate, side in self.mates:
            items.append(("joint", data, scale(mate.force, side), scale(mate.moment, side),
                          add(mate.b.xn, mate.rb), []))
        for info in s.couplings.values():
            c = info["coupling"]
            if c.pair is not None:
                first, second = info["pair"]
                if name in (first, second):
                    items.append(("teeth", info, scale(c.direction, c.force if name == second else -c.force), ZERO,
                                  c.point, None))
                continue
            for (ax, coef), side_ in zip(c.terms, info["sides"]):
                if name not in (side_["part_a"], side_["part_b"]):
                    continue
                j = ax.joint
                effort = coef * c.effort * (1.0 if name == side_["part_b"] else -1.0)
                at = add(j.b.xn, j.rb)
                if ax.kind == "angle":
                    items.append(("coupling", info, ZERO, scale(j.z, effort), at, side_))
                else:
                    items.append(("coupling", info, scale(j.z, effort), ZERO, at, side_))
        for (first, second), spring in zip(s.spring_parts, world.springs):
            if second == name:
                items.append(("spring", spring.name, scale(spring.n, spring.force), ZERO,
                              add(spring.b.xn, spring.rb), None))
            if first == name:
                items.append(("spring", spring.name, scale(spring.n, -spring.force), ZERO,
                              add(spring.a.xn, spring.ra), None))
        began = world.before
        for n, (on, load) in enumerate(s.load_info):
            if on != name or began < load.start - 1e-12 or (load.end is not None and began >= load.end - 1e-12):
                continue
            f = m_vec(b.Rn, load.force) if load.follow else load.force
            m = m_vec(b.Rn, load.moment) if load.follow else load.moment
            at = b.xn if load.point is None else add(b.xn, m_vec(b.Rn, load.point))
            items.append(("applied", n, f, m, at, None))
        blow = False
        for c in world.contacts:
            side = self._touches(c)
            if not side or (c.acc <= 0.0 and c.kick == 0.0):
                continue
            f = add(scale(c.n, c.acc / (h * h) + c.kick / h), scale(c.fric, 1.0 / (h * h)))
            other = c.b if side > 0 else c.a
            items.append(("contact", other.name, scale(f, float(side)), ZERO,
                          add(b.xn, c.ra if side > 0 else c.rb), None))
            # an impact: the two met faster than a part at rest sinks in one step, or were knocked apart
            blow = blow or c.pre < -max(2.0 * norm(world.gravity) * h, 1e-4) or abs(c.kick) * h > 0.02 * c.acc
        if blow:
            hits.append("the part struck something")
        return {"t": world.time, "h": h, "x": b.xn, "R": b.Rn, "v0": b.v0, "v1": b.v, "w0": b.w0, "w1": b.w,
                "gravity": world.gravity, "items": items, "hits": hits}

    # -- afterwards --------------------------------------------------------------
    def _who(self, kind: str, who: Any, more: Any) -> Tuple[str, List[str], str]:
        """(what a load comes from, the faces it acts on, what to pick the faces by when none are known)."""
        s, name = self.s, self.name
        if kind == "joint":
            other = who["a"] if who["b"] == name else who["b"]
            faces = list(who.get("faces_b" if who["b"] == name else "faces_a") or [])
            what = "%s (%s joint to %s)" % (who["label"], who["type"].lower(), s.part(other)["label"])
            return what, faces, "the faces of the joint %s" % who["label"]
        if kind == "teeth":
            data = who["data"]
            other = data["a"] if data["b"] == name else data["b"]
            return ("%s (tooth force from %s where the pitch circles touch)" % (data["label"], s.part(other)["label"]),
                    [], "the flank of the tooth in mesh")
        if kind == "coupling":
            data = who["data"]
            if who["kind"] == "screw":
                faces = list(data.get("faces_b" if data["b"] == name else "faces_a") or [])
                return ("%s (the thread: %s)" % (data["label"], "its force along the screw" if more["what"] == "thread"
                                                 else "its torque about the screw"), faces, "the thread")
            joint = self.s._joint_label(more["joint"])
            return ("%s (what the %s into the joint %s)" % (
                data["label"], "belt puts" if who["kind"] == "belt" else who["kind"].replace("_", " and ") + " put",
                joint), [], "the teeth, or the rim the belt runs on")
        if kind == "spring":
            return "spring %s" % who, [], "where the spring is attached"
        if kind == "applied":
            return "forces[%d] (applied)" % who, [], "where the force is applied"
        if kind == "contact":
            return ("contact with %s" % ("the floor" if who == "ground" else s.label(who)), [],
                    "the faces that touch")
        return str(who), [], "where it acts"

    def result(self) -> Dict[str, Any]:
        """``part_loads`` and ``analyze_stress_arguments`` for the result of the run."""
        s, part, body = self.s, self.part, self.body
        shot = self.shot
        if shot is None:
            return {"part_loads": {"part": part["label"], "problem": "the run ended before loads_at (%g s)" % (
                self.at or 0.0)}}
        rot, x, h = shot["R"], shot["x"], shot["h"]
        x0 = s.start_x[body.name]

        def turn(v: Sequence[float]) -> Vec:
            return mt_vec(rot, v)

        def place(p: Sequence[float]) -> Vec:
            return scale(add(x0, mt_vec(rot, sub(p, x))), 1.0 / MM)

        moving = body.inv_m > 0.0
        alone = len(s.members[body.name]) == 1
        mass = float(part.get("mass") or 0.0)
        cog = add(x, m_vec(rot, sub(scale(part["cog"], MM), x0)))  # where the part's centre of mass is now
        acc = alpha = omega = turning = ZERO
        if moving:
            alpha = scale(sub(shot["w1"], shot["w0"]), 1.0 / h)
            omega = scale(add(shot["w0"], shot["w1"]), 0.5)
            lever = sub(cog, x)
            acc = add(scale(sub(shot["v1"], shot["v0"]), 1.0 / h),
                      add(cross(alpha, lever), cross(omega, cross(omega, lever))))
            inertia = rotate_inertia(rot, from_rows([[c * MM * MM for c in row] for row in part["inertia"]]))
            turning = add(m_vec(inertia, alpha), cross(omega, m_vec(inertia, omega)))
        weight = scale(shot["gravity"], mass)

        # contacts with one neighbour are one load, where their forces are centred
        items: List[Tuple[str, Any, Vec, Vec, Vec, Any]] = []
        touching: Dict[str, List[Tuple[Vec, Vec]]] = {}
        for item in shot["items"]:
            if item[0] == "contact":
                touching.setdefault(item[1], []).append((item[2], item[4]))
            else:
                items.append(item)
        for other, pushes in touching.items():
            total = sum(norm(f) for f, _p in pushes)
            if total <= 0.0:
                continue
            at: Vec = ZERO
            for f, p in pushes:
                at = add(at, scale(p, norm(f) / total))
            force: Vec = ZERO
            moment: Vec = ZERO
            for f, p in pushes:
                force, moment = add(force, f), add(moment, cross(sub(p, at), f))
            items.append(("contact", other, force, moment, at, None))

        total_f, total_m = weight, ZERO
        sizes_f, sizes_m = [norm(weight), mass * norm(acc)], [norm(turning)]
        for _kind, _who, f, m, at, _more in items:
            lever = sub(at, cog)
            total_f, total_m = add(total_f, f), add(total_m, add(m, cross(lever, f)))
            sizes_f.append(norm(f))
            # a moment is large or small beside what the forces could turn the part with (a force through the
            # centre of mass turns nothing, and still sets the scale)
            sizes_m.append(norm(m) + norm(lever) * norm(f))
        scale_f, scale_m = max(sizes_f), max(sizes_m)
        left_f, left_m = sub(total_f, scale(acc, mass)), sub(total_m, turning)

        notes: List[str] = []
        closing: Optional[Dict[str, Any]] = None
        fixed = [j for j in s.joint_data if j["type"] == "Fixed" and j.get("active", True)
                 and j["name"] not in s.ignored and self.name in (j.get("a"), j.get("b"))]
        if moving and not alone:
            # what is left is what the parts it is fixed to do to it
            force, moment = scale(left_f, -1.0), scale(left_m, -1.0)
            if len(fixed) == 1 and fixed[0].get("point") is not None:
                data = fixed[0]
                # a point of the body: where it is in the document is where it is in the part's coordinates
                at = add(x, m_vec(rot, sub(scale(data["point"], MM), x0)))
                moment = sub(moment, cross(sub(at, cog), force))
                closing = {"data": data, "force": force, "moment": moment, "at": at}
                items.append(("joint", data, force, moment, at, []))
                notes.append("%s moves as one with the parts it is fixed to. The load of the fixed joint %s is what the "
                             "other loads leave for it to carry (the part's mass times its acceleration, less them), "
                             "so the balance below checks nothing" % (part["label"], data["label"]))
            else:
                closing = {"force": force, "moment": moment, "at": cog}
                notes.append("%s moves as one with the parts it is fixed to, through %s. Together they put %s N and "
                             "%s N m (about its centre of mass) on it; how they share that is not known, so it is "
                             "not among the loads: fix those faces in analyze_stress instead of inertia_relief" % (
                                 part["label"], "%d fixed joints" % len(fixed) if fixed else "no fixed joint of its own",
                                 r(norm(force)), r(norm(moment))))
        elif not moving:
            closing = {"force": scale(left_f, -1.0), "moment": scale(left_m, -1.0), "at": cog}
            notes.append("%s is held in place (grounded, held, or fixed to a part that is): what holds it carries "
                         "%s N and %s N m (about its centre of mass)%s. Fix the faces that hold it in analyze_stress"
                         % (part["label"], r(norm(closing["force"])), r(norm(closing["moment"])),
                            "" if mass else ", without its own weight, which is not known (no material)"))

        # what is lost in the others (the last of a solver's rounding, friction that holds nothing) is left out
        small_f, small_m = max(1e-9, 1e-5 * scale_f), max(1e-12, 1e-3 * scale_m)
        loads: List[Dict[str, Any]] = []
        stress: List[Dict[str, Any]] = []
        to_choose: List[str] = []
        largest: Tuple[float, str] = (0.0, "")
        for kind, who, f, m, at, more in items:
            has_f, has_m = norm(f) > small_f, norm(m) > small_m
            if not has_f and not has_m:
                continue
            what, faces, where = self._who(kind, who, more)
            entry: Dict[str, Any] = {"from": what}
            if has_f:
                entry["force_N"] = _round(turn(f))
                entry["size_N"] = r(norm(f), 5)
                entry["at_mm"] = _round(place(at))
                stress.append({"faces": faces, "force": r(norm(f), 6), "direction": _round(unit(turn(f)), 6),
                               "point": _round(place(at), 6)})
            if has_m:
                entry["moment_Nm"] = _round(turn(m))
                if not has_f:
                    entry["about_mm"] = _round(place(at))
                stress.append({"faces": faces, "moment": _round(turn(m), 6)})
            if kind == "joint" and more:
                entry["includes"] = ", ".join("%s %s %s" % (label, r(value), "N m" if axis == "angle" else "N")
                                              for label, axis, value in more)
            entry["faces"] = faces
            if not faces:
                to_choose.append("%s: %s" % (what, where))
            if kind == "joint" and norm(f) > largest[0]:
                largest = (norm(f), who["label"])
            loads.append(entry)

        out: Dict[str, Any] = {"part": part["label"], "at_s": r(shot["t"])}
        if self.at is not None:
            out["moment"] = "the time asked for (the step that ends then)"
        elif largest[0] > 0.0:
            out["moment"] = "the largest joint force on the part: %s N in %s" % (r(largest[0]), largest[1])
        else:
            out["moment"] = "the largest load on the part"
        out["frame"] = FRAME
        if mass:
            out["mass_kg"] = r(mass, 5)
        out["centre_of_mass_mm"] = _round(part["cog"])
        out["acceleration_m_s2"] = _round(turn(acc))
        out["angular_velocity_deg_s"] = _round(scale(turn(omega), 1.0 / DEG))
        out["angular_acceleration_deg_s2"] = _round(scale(turn(alpha), 1.0 / DEG))
        out["gravity_m_s2"] = _round(turn(shot["gravity"]))
        out["loads"] = loads
        off_f = norm(left_f) / scale_f if scale_f > 1e-9 else 0.0
        off_m = norm(left_m) / scale_m if scale_m > 1e-9 else 0.0
        if moving and alone:
            balanced = off_f <= BALANCED and off_m <= BALANCED
            out["balance"] = {
                "forces_and_weight_N": _round(turn(total_f)), "mass_times_acceleration_N": _round(turn(scale(acc, mass))),
                "force_difference_N": r(norm(left_f)),
                "moments_about_centre_of_mass_Nm": _round(turn(total_m)), "to_turn_the_part_Nm": _round(turn(turning)),
                "moment_difference_Nm": r(norm(left_m)),
                "off_percent": r(100.0 * max(off_f, off_m), 3), "balanced": balanced}
            if not balanced:
                notes.append("the loads on %s do not add up to its mass times its acceleration (%.3g %% of the "
                             "largest is left over): do not use them as they are. A smaller time_step, or another "
                             "moment (loads_at), may help" % (part["label"], 100.0 * max(off_f, off_m)))
        if shot["hits"]:
            notes.append("at this moment %s. The force of a blow is spread over one time step (%.3g ms), so it "
                         "depends on the time step and is no load to size a part on: ask for another moment with "
                         "loads_at" % (" and ".join(sorted(set(shot["hits"]))), h * 1e3))
        if to_choose:
            out["faces_to_choose"] = to_choose[:20]
            notes.append("the loads listed in faces_to_choose have no faces in analyze_stress_arguments (\"faces\": "
                         "[]): fill them in from get_topology before running analyze_stress")

        args: Dict[str, Any] = {"object": part["name"], "loads": stress}
        g = shot["gravity"]
        if mass and norm(g) > 1e-9:
            if abs(norm(g) - STANDARD_GRAVITY) <= 0.005 * STANDARD_GRAVITY:
                down = unit(turn(g))
                args["gravity"] = True
                if norm(sub(down, (0.0, 0.0, -1.0))) > 1e-6:
                    args["gravity_direction"] = _round(down, 6)
                    if moving and alone:
                        notes.append("gravity_direction is gravity as the part sees it at this moment. With "
                                     "inertia_relief the stress is the same with and without gravity (the part's "
                                     "acceleration makes up for it), so gravity may also be left out")
            else:
                notes.append("gravity is %s m/s^2 here, which analyze_stress cannot apply (it takes 9.80665): it is "
                             "left out%s" % (r(norm(g)), ", which changes nothing with inertia_relief (the part's "
                                             "acceleration makes up for it)" if moving and alone else
                                             "; add the part's weight as a force"))
        if moving:
            rpm = norm(omega) * 60.0 / (2.0 * math.pi)
            # worth applying when what flings the part outward is not lost in the loads
            reach = math.sqrt(max(sum(part["inertia"][i][i] for i in range(3)), 0.0) / (2.0 * mass)) * MM if mass else 0.0
            if rpm >= 0.001 and mass * dot(omega, omega) * reach > 1e-4 * scale_f:
                args["rotation"] = {"rpm": r(rpm, 6), "axis": _round(unit(turn(omega)), 6),
                                    "point": _round(part["cog"], 6)}
            if alone or (closing is not None and "data" in closing):
                args["inertia_relief"] = True
        out["notes"] = notes
        if not notes:
            del out["notes"]
        return {"part_loads": out, "analyze_stress_arguments": args}


__all__ = ["Watch"]
