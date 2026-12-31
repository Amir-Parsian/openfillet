"""A rigid-body simulation in plain Python: bodies, joints, springs, motors, stops and contact.

The world is advanced in small time steps. In each step every body first moves freely under the
forces on it (gravity, springs, motor torques), and then the joints and contacts move the bodies back
to where they allow them to be; the velocities follow from where the bodies ended up. What a joint
had to do to hold its parts together is the force in it, so joint loads and the torque of a motor
that drives a joint at a given speed come out of the same step.

The corrections act along directions taken at the start of each step (as in the SHAKE method), which
keeps a mechanism from losing energy to the time step: a pendulum keeps swinging to the same height.
Springs are integrated explicitly when the time step resolves their oscillation, and implicitly
(without the risk of blowing up, at the price of some damping) when they are too stiff for it.

Units are whatever the caller uses consistently; the FreeCAD side uses SI (m, kg, s, N, rad).
"""

from __future__ import annotations

import math
import time as _time
from operator import mul as _mul
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from . import collide
from .vec import (IDENTITY_M, IDENTITY_Q, ZERO, Mat, Quat, Vec, add, cross, dot, from_rows, m_add, m_inverse, m_vec,
                  mt_vec, norm, perpendicular, q_conj, q_from_rotvec, q_matrix, q_mul, q_normalize, q_rotvec,
                  rotate_inertia, scale, solve2, sub, unit)

ZERO_M: Mat = (0.0,) * 9  # type: ignore[assignment]
TWO_PI = 2.0 * math.pi

JOINT_KINDS = ("fixed", "revolute", "slider", "cylindrical", "ball")


class SimulationError(Exception):
    """The simulation cannot run, or went wrong (the message says what to change)."""


class Body:
    """A rigid body. Its coordinates have their origin at the centre of mass and are parallel to the
    world's at the start; ``inertia`` is the tensor about the centre of mass in those axes."""

    def __init__(self, name: str, mass: float = 0.0, inertia: Optional[Sequence[Sequence[float]]] = None,
                 position: Sequence[float] = ZERO, static: bool = False) -> None:
        self.name = name
        self.static = bool(static)
        self.mass = float(mass)
        self.x: Vec = (float(position[0]), float(position[1]), float(position[2]))
        self.q: Quat = IDENTITY_Q
        self.R: Mat = IDENTITY_M
        self.v: Vec = ZERO
        self.w: Vec = ZERO
        self.shapes: List[Any] = []
        if self.static:
            self.inv_m = 0.0
            self.I: Mat = ZERO_M
            self.inv_I: Mat = ZERO_M
        else:
            if not self.mass > 0.0:
                raise SimulationError("%s has no mass" % name)
            if inertia is None:
                raise SimulationError("%s has no inertia" % name)
            self.inv_m = 1.0 / self.mass
            self.I = from_rows(inertia)
            try:
                self.inv_I = m_inverse(self.I)
            except ValueError:
                raise SimulationError("the inertia of %s cannot be inverted (a part without volume?)" % name)
        self.Iw: Mat = self.inv_I
        self.xn, self.qn, self.Rn = self.x, self.q, self.R
        self.vp, self.wp = ZERO, ZERO
        self.force: Vec = ZERO
        self.torque: Vec = ZERO

    # -- state ---------------------------------------------------------------
    def world(self, local: Sequence[float]) -> Vec:
        return add(self.x, m_vec(self.R, local))

    def local(self, point: Sequence[float]) -> Vec:
        return mt_vec(self.R, sub(point, self.x))

    def velocity_at(self, r: Sequence[float]) -> Vec:
        """The velocity of the point of the body at ``r`` from its centre of mass (world axes)."""
        return add(self.v, cross(self.w, r))

    def turn(self, rotvec: Sequence[float]) -> None:
        self.q = q_normalize(q_mul(q_from_rotvec(rotvec), self.q))
        self.R = q_matrix(self.q)

    def push(self, lin: Sequence[float], ang: Sequence[float]) -> None:
        """Move by what the impulse-like ``lin`` (through the centre of mass) and ``ang`` (a moment) do."""
        if self.inv_m == 0.0:
            return
        m = self.inv_m
        self.x = (self.x[0] + lin[0] * m, self.x[1] + lin[1] * m, self.x[2] + lin[2] * m)
        self.turn(m_vec(self.Iw, ang))

    def kick(self, lin: Sequence[float], ang: Sequence[float]) -> None:
        """Change the velocities by an impulse through the centre of mass and an angular impulse."""
        if self.inv_m == 0.0:
            return
        m = self.inv_m
        self.v = (self.v[0] + lin[0] * m, self.v[1] + lin[1] * m, self.v[2] + lin[2] * m)
        self.w = add(self.w, m_vec(self.Iw, ang))

    def kinetic_energy(self) -> float:
        if self.inv_m == 0.0:
            return 0.0
        wb = mt_vec(self.R, self.w)
        return 0.5 * self.mass * dot(self.v, self.v) + 0.5 * dot(wb, m_vec(self.I, wb))

    def point_mobility(self, r: Sequence[float]) -> Mat:
        """How the point at ``r`` answers an impulse there: velocity change = K times impulse."""
        if self.inv_m == 0.0:
            return ZERO_M
        cols = []
        for e in ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0)):
            c = cross(m_vec(self.Iw, cross(r, e)), r)
            cols.append((c[0] + self.inv_m * e[0], c[1] + self.inv_m * e[1], c[2] + self.inv_m * e[2]))
        return (cols[0][0], cols[1][0], cols[2][0], cols[0][1], cols[1][1], cols[2][1],
                cols[0][2], cols[1][2], cols[2][2])

    def mobility(self, lin: Sequence[float], ang: Sequence[float]) -> float:
        """The same for one direction: a force along ``lin`` with the moment ``ang``."""
        if self.inv_m == 0.0:
            return 0.0
        return self.inv_m * dot(lin, lin) + dot(ang, m_vec(self.Iw, ang))


class Axis:
    """One coordinate of a joint: the angle of a revolute or cylindrical joint (radians), or the travel
    of a slider or cylindrical joint. It can have stops, a drive, a constant force or torque, a spring,
    a damper and friction; ``value`` and ``rate`` are read after each step."""

    def __init__(self, joint: "Joint", kind: str, start: float = 0.0) -> None:
        self.joint = joint
        self.kind = kind  # "angle" or "slide"
        self.row = 5 if kind == "angle" else 2
        self.value = float(start)  # the caller's scale: ``start`` now
        self.rate = 0.0
        self.lo: Optional[float] = None
        self.hi: Optional[float] = None
        self.drive: Optional[Callable[[float], float]] = None  # time -> the value the joint is held at
        self.effort = 0.0  # a constant torque or force
        self.stiffness = 0.0
        self.rest = float(start)
        self.damping = 0.0
        self.friction = 0.0  # the largest torque or force dry friction resists with
        self.initial_rate: Optional[float] = None
        self.stiff = False  # the spring is too stiff for the step and is integrated implicitly
        self._raw = 0.0
        self._base = 0.0
        self._vn = self.value
        self.w = 0.0
        self.lin: Vec = ZERO
        self.ang_a: Vec = ZERO
        self.ang_b: Vec = ZERO
        # what each part of the axis did in the last step (force or torque, + raises the value)
        self.drive_effort = 0.0
        self.stop_effort = 0.0
        self.friction_effort = 0.0
        self.spring_effort = 0.0
        self.damper_effort = 0.0
        self._acc = [0.0, 0.0, 0.0, 0.0]  # drive, stop, friction, spring
        self._side = 0  # the stop it is against in this step: -1 lower, 1 upper
        self._free = False  # in the last sweep the stop let go
        # with the joints swept until they agree (World.settling): whether the friction holds (0) or
        # slips, and which way it then acts (-1, 1). None: each sweep finds that out
        self._slip: Optional[int] = None
        self.hit: Optional[Tuple[str, float]] = None  # the stop touched in the last step and the speed into it

    def _measure_raw(self) -> float:
        j = self.joint
        a, b = j.a, j.b
        if self.kind == "angle":
            x2 = m_vec(b.R, j.xb)
            return math.atan2(dot(x2, m_vec(a.R, j.ya)), dot(x2, m_vec(a.R, j.xa)))
        return dot(sub(b.world(j.pb), a.world(j.pa)), m_vec(a.R, j.za))

    def reset(self) -> None:
        self._raw = self._measure_raw()
        self._base = self.value - self._raw if self.kind == "slide" else self.value
        self._vn = self.value

    def restore(self) -> None:
        """Back to the value at the start of the step, after the bodies were put back there."""
        self.value = self._vn
        self._raw = self._measure_raw()

    def measure(self) -> float:
        raw = self._measure_raw()
        if self.kind == "angle":
            d = (raw - self._raw + math.pi) % TWO_PI - math.pi
            self.value += d
        else:
            self.value = self._base + raw
        self._raw = raw
        return self.value

    def prepare(self, explicit: bool, h: float) -> None:
        """Directions and mobility at the start of a step, and the forces that act over it."""
        j = self.joint
        a, b = j.a, j.b
        z = j.z
        if self.kind == "angle":
            self.lin, self.ang_a, self.ang_b = ZERO, z, z
            self.w = dot(z, m_vec(a.Iw, z)) + dot(z, m_vec(b.Iw, z))
        else:
            self.lin, self.ang_a, self.ang_b = z, cross(j.ra_line, z), cross(j.rb, z)
            self.w = a.mobility(z, self.ang_a) + b.mobility(z, self.ang_b)
        self._vn = self.value
        self._acc = [0.0, 0.0, 0.0, 0.0]
        self._side = 0
        self._free = False
        self.hit = None
        self.damper_effort = 0.0
        if not explicit:
            return
        f = self.effort
        if self.stiffness > 0.0 and not self.stiff:
            spring = -self.stiffness * (self.value - self.rest)
            f += spring
            self._acc[3] = spring  # a force here, not an impulse (see finish)
        if self.damping > 0.0 and self.drive is None and self.w > 0.0:
            # explicit, so no stronger than what would stop the joint within the step
            self.damper_effort = -min(self.damping, 1.0 / (h * self.w)) * self.rate
            f += self.damper_effort
        if f != 0.0:
            b.force = add(b.force, scale(self.lin, f))
            b.torque = add(b.torque, scale(self.ang_b, f))
            a.force = sub(a.force, scale(self.lin, f))
            a.torque = sub(a.torque, scale(self.ang_a, f))

    def speed(self) -> float:
        j = self.joint
        a, b = j.a, j.b
        return (dot(self.lin, sub(b.v, a.v)) + dot(self.ang_b, b.w) - dot(self.ang_a, a.w))

    def rub(self, lam: float) -> None:
        """Add ``lam`` to what the friction does in this step, and push the two bodies as that does."""
        j = self.joint
        j.b.push(scale(self.lin, lam), scale(self.ang_b, lam))
        j.a.push(scale(self.lin, -lam), scale(self.ang_a, -lam))
        self._acc[FRICTION] += lam

    def finish(self, h: float, explicit: bool) -> None:
        before = self._vn
        self.measure()
        self.rate = (self.value - before) / h
        if not explicit:
            return
        h2 = h * h
        self.drive_effort = self._acc[0] / h2
        self.stop_effort = self._acc[1] / h2
        self.friction_effort = self._acc[2] / h2
        self.spring_effort = self._acc[3] / h2 if self.stiff else self._acc[3]
        if self.drive is not None:
            # a drive sets the speed, so the damper and the friction are loads it has to overcome
            self.friction_effort = -math.copysign(self.friction, self.rate) if self.friction > 0.0 and self.rate else 0.0
            self.damper_effort = -self.damping * self.rate
            self.drive_effort -= self.damper_effort + self.friction_effort


# which of a joint's six relative motions it locks: 0-2 along u, v and the axis, 3-5 about them
LOCKED = {"fixed": (0, 1, 2, 3, 4, 5), "revolute": (0, 1, 2, 3, 4), "slider": (0, 1, 3, 4, 5),
          "cylindrical": (0, 1, 3, 4), "ball": (0, 1, 2)}
DRIVE, STOP, FRICTION, SPRING = 0, 1, 2, 3


class Joint:
    """A joint between two bodies. ``point`` and the axes are in world coordinates as the bodies are
    now: the joint keeps the two bodies' points there together, and its ``axis`` (Z) is the axis a
    revolute or cylindrical joint turns about and a slider or cylindrical joint slides along. Angles
    are those of body ``b`` about the axis relative to body ``a``, travel is ``b``'s along it."""

    def __init__(self, name: str, kind: str, a: Body, b: Body, point: Sequence[float],
                 axis: Sequence[float] = (0.0, 0.0, 1.0), start: float = 0.0, start_slide: float = 0.0) -> None:
        if kind not in JOINT_KINDS:
            raise SimulationError("unknown joint kind %r" % kind)
        self.name, self.kind, self.a, self.b = name, kind, a, b
        z = unit(axis)
        if norm(z) == 0.0:
            raise SimulationError("the axis of %s has no direction" % name)
        x, y = perpendicular(z)
        self.pa, self.pb = a.local(point), b.local(point)
        self.za, self.xa, self.ya = mt_vec(a.R, z), mt_vec(a.R, x), mt_vec(a.R, y)
        self.zb, self.xb = mt_vec(b.R, z), mt_vec(b.R, x)
        self.qa: Quat = q_conj(a.q)  # frames that coincide now: Q = q_body * q_local = identity
        self.qb: Quat = q_conj(b.q)
        self.axes: Dict[str, Axis] = {}
        if kind in ("revolute", "cylindrical"):
            self.axes["angle"] = Axis(self, "angle", start)
        if kind == "slider":
            self.axes["slide"] = Axis(self, "slide", start)
        if kind == "cylindrical":
            self.axes["slide"] = Axis(self, "slide", start_slide)
        for ax in self.axes.values():
            ax.reset()
        self.locked = LOCKED[kind]
        self.z: Vec = z
        self.u: Vec = x
        self.vdir: Vec = y
        self.ra: Vec = ZERO
        self.rb: Vec = ZERO
        self.ra_line: Vec = ZERO
        self._kp: Any = None
        self._ka: Any = None
        self._rows: Any = None
        self._inverse: Dict[Any, Any] = {}
        self._lam_f: Vec = ZERO
        self._lam_t: Vec = ZERO
        self.force: Vec = ZERO  # what the joint did to body b in the last step: force
        self.moment: Vec = ZERO  # and moment (about the joint's point)

    def axis(self, kind: Optional[str] = None) -> Axis:
        if kind is None:
            kind = "angle" if "angle" in self.axes else "slide"
        if kind not in self.axes:
            raise SimulationError("%s (%s) has no %s to drive" % (self.name, self.kind, kind))
        return self.axes[kind]

    def prepare(self, explicit: bool, h: float = 0.0) -> None:
        a, b = self.a, self.b
        self.ra, self.rb = m_vec(a.R, self.pa), m_vec(b.R, self.pb)
        self.z, self.u, self.vdir = m_vec(a.R, self.za), m_vec(a.R, self.xa), m_vec(a.R, self.ya)
        self.ra_line = sub(add(b.x, self.rb), a.x)  # the point of a that is where b's point is now
        self._kp = self._ka = self._rows = None
        self._inverse = {}
        self._lam_f, self._lam_t = ZERO, ZERO
        for ax in self.axes.values():
            ax.prepare(explicit, h)

    # -- the joint alone: its point and its directions, each solved in closed form --------------------
    def _plain(self) -> None:
        a, b = self.a, self.b
        kind = self.kind
        u, v = self.u, self.vdir
        if self._kp is None:
            if kind in ("slider", "cylindrical"):
                k = m_add(a.point_mobility(self.ra_line), b.point_mobility(self.rb))
                ku, kv = m_vec(k, u), m_vec(k, v)
                self._kp = (dot(u, ku), dot(u, kv), dot(v, ku), dot(v, kv))
            else:
                try:
                    self._kp = m_inverse(m_add(a.point_mobility(self.ra_line), b.point_mobility(self.rb)))
                except ValueError:
                    self._kp = False
            k = m_add(a.Iw, b.Iw)
            if kind in ("fixed", "slider"):
                try:
                    self._ka = m_inverse(k)
                except ValueError:
                    self._ka = False
            elif kind in ("revolute", "cylindrical"):
                ku, kv = m_vec(k, u), m_vec(k, v)
                self._ka = (dot(u, ku), dot(u, kv), dot(v, ku), dot(v, kv))
        e = sub(b.world(self.pb), a.world(self.pa))
        lam: Optional[Vec] = None
        if kind in ("slider", "cylindrical"):
            l1, l2 = solve2(self._kp[0], self._kp[1], self._kp[2], self._kp[3], -dot(e, u), -dot(e, v))
            lam = add(scale(u, l1), scale(v, l2))
        elif self._kp:
            lam = scale(m_vec(self._kp, e), -1.0)
        if lam is not None:
            b.push(lam, cross(self.rb, lam))
            a.push(scale(lam, -1.0), cross(lam, self.ra_line))
            self._lam_f = add(self._lam_f, lam)
        lam = None
        if kind in ("fixed", "slider"):
            if self._ka:
                err = q_rotvec(q_mul(q_mul(b.q, self.qb), q_conj(q_mul(a.q, self.qa))))
                lam = scale(m_vec(self._ka, err), -1.0)
        elif kind in ("revolute", "cylindrical"):
            err = cross(m_vec(a.R, self.za), m_vec(b.R, self.zb))
            l1, l2 = solve2(self._ka[0], self._ka[1], self._ka[2], self._ka[3], -dot(err, u), -dot(err, v))
            lam = add(scale(u, l1), scale(v, l2))
        if lam is not None:
            b.push(ZERO, lam)
            a.push(ZERO, scale(lam, -1.0))
            self._lam_t = add(self._lam_t, lam)

    # -- the joint with a drive, a stop, friction or a stiff spring: everything at once ---------------
    def _build_rows(self) -> None:
        """The six relative motions of the joint as rows (a force along ``lin`` with moments on a and b),
        and how each pair of them is coupled through the two bodies' masses."""
        a, b = self.a, self.b
        dirs = (self.u, self.vdir, self.z)
        lin = [d for d in dirs] + [ZERO, ZERO, ZERO]
        ang_a = [cross(self.ra_line, d) for d in dirs] + list(dirs)
        ang_b = [cross(self.rb, d) for d in dirs] + list(dirs)
        ma = [m_vec(a.Iw, x) for x in ang_a]
        mb = [m_vec(b.Iw, x) for x in ang_b]
        m = a.inv_m + b.inv_m
        k = [[0.0] * 6 for _ in range(6)]
        for i in range(6):
            for j in range(i, 6):
                k[i][j] = k[j][i] = m * dot(lin[i], lin[j]) + dot(ang_a[i], ma[j]) + dot(ang_b[i], mb[j])
        self._rows = (lin, ang_a, ang_b, k)

    def _errors(self) -> List[float]:
        a, b = self.a, self.b
        e = sub(b.world(self.pb), a.world(self.pa))
        if self.kind in ("fixed", "slider"):
            rot = q_rotvec(q_mul(q_mul(b.q, self.qb), q_conj(q_mul(a.q, self.qa))))
        else:
            rot = cross(m_vec(a.R, self.za), m_vec(b.R, self.zb))
        return [dot(e, self.u), dot(e, self.vdir), dot(e, self.z), dot(rot, self.u), dot(rot, self.vdir),
                dot(rot, self.z)]

    def _inverse_of(self, ids: Tuple[int, ...], soft: float = 0.0) -> Any:
        key = (ids, soft)
        if key not in self._inverse:
            k = self._rows[3]
            m = [[k[i][j] for j in ids] for i in ids]
            if soft:
                m[-1][-1] += soft
            self._inverse[key] = _invert(m)
        return self._inverse[key]

    def _block(self, extra: List[Tuple[Axis, int, float]], h: float) -> bool:
        """Solve the locked motions together with the axes in ``extra``: (axis, what holds it, how far it
        is from where that wants it). False when the block cannot be solved."""
        if self._rows is None:
            self._build_rows()
        lin, ang_a, ang_b, k = self._rows
        ids = self.locked + tuple(ax.row for ax, _mode, _err in extra)
        n0 = len(self.locked)
        all_err = self._errors()
        err = [all_err[i] for i in self.locked] + [e for _ax, _mode, e in extra]
        soft = 0.0
        if extra and extra[-1][1] == SPRING:
            ax = extra[-1][0]
            soft = 1.0 / (ax.stiffness * h * h)
            err[-1] += soft * ax._acc[SPRING]
        inv = self._inverse_of(ids, soft)
        if inv is None:
            return False
        n = len(ids)
        lam = [-sum(inv[i][j] * err[j] for j in range(n)) for i in range(n)]
        held: Dict[int, float] = {}  # rows that give way: the friction that slips, the stop that lets go
        for p, (ax, mode, _e) in enumerate(extra):
            total = ax._acc[mode] + lam[n0 + p]
            if mode == FRICTION:
                limit = ax.friction * h * h
                if abs(total) > limit and ax._slip is None:
                    held[n0 + p] = math.copysign(limit, total) - ax._acc[mode]
            elif mode == STOP:
                ax._free = total * ax._side > 0.0
                if ax._free:
                    held[n0 + p] = -ax._acc[mode]
        if held:
            rest = [i for i in range(n) if i not in held]
            sub_inv = self._inverse_of(tuple(ids[i] for i in rest))
            if sub_inv is None:
                return False
            rhs = [err[i] + sum(k[ids[i]][ids[p]] * value for p, value in held.items()) for i in rest]
            solved = [-sum(sub_inv[i][j] * rhs[j] for j in range(len(rest))) for i in range(len(rest))]
            lam = [held[i] if i in held else solved[rest.index(i)] for i in range(n)]
        f = t_a = t_b = ZERO
        for i, row in enumerate(ids):
            f = add(f, scale(lin[row], lam[i]))
            t_a = add(t_a, scale(ang_a[row], lam[i]))
            t_b = add(t_b, scale(ang_b[row], lam[i]))
        self.b.push(f, t_b)
        self.a.push(scale(f, -1.0), scale(t_a, -1.0))
        for i, row in enumerate(self.locked):
            if row < 3:
                self._lam_f = add(self._lam_f, scale(lin[row], lam[i]))
            else:
                self._lam_t = add(self._lam_t, scale(ang_b[row], lam[i]))
        for p, (ax, mode, _e) in enumerate(extra):
            ax._acc[mode] += lam[n0 + p]
        return True

    def solve(self, t: float, h: float, targets: Optional[Dict[Axis, float]] = None, limits: bool = True) -> None:
        extra: List[Tuple[Axis, int, float]] = []
        springs: List[Axis] = []
        for ax in self.axes.values():
            if ax.w <= 0.0:
                continue
            if targets is not None:
                if ax in targets:
                    extra.append((ax, DRIVE, ax.measure() - targets[ax]))
                continue
            if ax.drive is not None:
                extra.append((ax, DRIVE, ax.measure() - ax.drive(t)))
                continue
            q = ax.measure()
            if limits and ax.hi is not None and (q > ax.hi or ax._side > 0):
                if ax._side == 0:
                    ax.hit = ("hi", abs(ax.speed()))
                ax._side = 1
                extra.append((ax, STOP, q - ax.hi))
            elif limits and ax.lo is not None and (q < ax.lo or ax._side < 0):
                if ax._side == 0:
                    ax.hit = ("lo", abs(ax.speed()))
                ax._side = -1
                extra.append((ax, STOP, q - ax.lo))
            elif ax.friction > 0.0 and not ax._slip:
                extra.append((ax, FRICTION, q - ax._vn))
            if ax.stiff and ax.stiffness > 0.0 and ax._side == 0:
                springs.append(ax)
        if not extra or not self._block(extra, h):
            self._plain()
        for ax in springs:
            self._block([(ax, SPRING, ax.measure() - ax.rest)], h)

    def finish(self, h: float, explicit: bool) -> None:
        self.force = scale(self._lam_f, 1.0 / (h * h))
        self.moment = scale(self._lam_t, 1.0 / (h * h))
        for ax in self.axes.values():
            ax.finish(h, explicit)


def _invert(m: List[List[float]]) -> Optional[List[List[float]]]:
    """The inverse of a small symmetric positive definite matrix (None if it is not one)."""
    n = len(m)
    a = [list(row) + [1.0 if i == j else 0.0 for j in range(n)] for i, row in enumerate(m)]
    for c in range(n):
        p = a[c][c]
        if not p > 1e-300:
            return None
        row = a[c]
        inv = 1.0 / p
        for j in range(2 * n):
            row[j] *= inv
        for i in range(n):
            if i != c:
                f = a[i][c]
                if f != 0.0:
                    other = a[i]
                    for j in range(2 * n):
                        other[j] -= f * row[j]
    return [row[n:] for row in a]


class Spring:
    """A spring, damper and constant push between a point on each of two bodies (points in world
    coordinates as the bodies are now). ``length`` is the spring's free length (default: as it is now)."""

    def __init__(self, name: str, a: Body, b: Body, point_a: Sequence[float], point_b: Sequence[float],
                 stiffness: float = 0.0, damping: float = 0.0, length: Optional[float] = None,
                 push: float = 0.0) -> None:
        self.name, self.a, self.b = name, a, b
        self.pa, self.pb = a.local(point_a), b.local(point_b)
        now = norm(sub(point_b, point_a))
        self.stiffness, self.damping, self.push = float(stiffness), float(damping), float(push)
        self.free = now if length is None else float(length)
        self.stiff = False
        self.length = now
        self.force = 0.0  # along the line, + pushes the points apart
        self.n: Vec = unit(sub(point_b, point_a)) if now > 1e-12 else (0.0, 0.0, 1.0)
        self.ra: Vec = ZERO
        self.rb: Vec = ZERO
        self.w = 0.0
        self._acc = 0.0

    def mobility(self) -> float:
        n = self.n
        return self.a.mobility(n, cross(self.ra, n)) + self.b.mobility(n, cross(self.rb, n))

    def prepare(self, explicit: bool, h: float = 0.0) -> None:
        a, b = self.a, self.b
        self.ra, self.rb = m_vec(a.R, self.pa), m_vec(b.R, self.pb)
        d = sub(add(b.x, self.rb), add(a.x, self.ra))
        self.length = norm(d)
        if self.length > 1e-12:
            self.n = scale(d, 1.0 / self.length)
        self.w = self.mobility()
        self._acc = 0.0
        self.force = 0.0
        if not explicit:
            return
        f = self.push
        if self.stiffness > 0.0 and not self.stiff:
            f -= self.stiffness * (self.length - self.free)
        if self.damping > 0.0 and self.w > 0.0:
            # explicit, so no stronger than what would stop the two points within the step
            rate = dot(sub(b.velocity_at(self.rb), a.velocity_at(self.ra)), self.n)
            f -= min(self.damping, 1.0 / (h * self.w)) * rate
        self.force = f
        if f != 0.0:
            fn = scale(self.n, f)
            b.force, b.torque = add(b.force, fn), add(b.torque, cross(self.rb, fn))
            a.force, a.torque = sub(a.force, fn), sub(a.torque, cross(self.ra, fn))

    def solve(self, h: float) -> None:
        if not (self.stiff and self.stiffness > 0.0) or self.w <= 0.0:
            return
        a, b = self.a, self.b
        c = norm(sub(b.world(self.pb), a.world(self.pa))) - self.free
        soft = 1.0 / (self.stiffness * h * h)
        lam = (-c - soft * self._acc) / (self.w + soft)
        fn = scale(self.n, lam)
        b.push(fn, cross(self.rb, fn))
        a.push(scale(fn, -1.0), cross(fn, self.ra))
        self._acc += lam

    def finish(self, h: float) -> None:
        if self.stiff:
            self.force += self._acc / (h * h)

    def energy(self) -> float:
        return 0.5 * self.stiffness * (self.length - self.free) ** 2


class Load:
    """A force (at ``point``, default the centre of mass) and a moment on a body, between two times.
    With ``follow`` both turn with the body; otherwise they keep their direction."""

    def __init__(self, body: Body, force: Sequence[float] = ZERO, moment: Sequence[float] = ZERO,
                 point: Optional[Sequence[float]] = None, start: float = 0.0, end: Optional[float] = None,
                 follow: bool = False) -> None:
        self.body = body
        self.follow = bool(follow)
        self.force = mt_vec(body.R, force) if follow else tuple(float(c) for c in force)
        self.moment = mt_vec(body.R, moment) if follow else tuple(float(c) for c in moment)
        self.point = None if point is None else body.local(point)
        self.start, self.end = float(start), end

    def apply(self, t: float) -> None:
        if t < self.start - 1e-12 or (self.end is not None and t >= self.end - 1e-12):
            return
        b = self.body
        f = m_vec(b.R, self.force) if self.follow else self.force
        m = m_vec(b.R, self.moment) if self.follow else self.moment
        b.force = add(b.force, f)
        b.torque = add(b.torque, m)
        if self.point is not None:
            b.torque = add(b.torque, cross(m_vec(b.R, self.point), f))


class _Contact:
    __slots__ = ("a", "b", "la", "lb", "n", "ra", "rb", "w", "acc", "fric", "slides", "pa0", "pb0", "pre")

    def __init__(self, a: Body, la: Vec, b: Body, lb: Vec, n: Vec, rolling: bool = False) -> None:
        self.a, self.la, self.b, self.lb, self.n = a, la, b, lb, n
        self.ra, self.rb = m_vec(a.Rn, la), m_vec(b.Rn, lb)
        self.pa0, self.pb0 = add(a.xn, self.ra), add(b.xn, self.rb)  # where the two points were before the step
        if rolling:
            # a round shape touches with a different point every step: the force acts where it touches now
            self.ra, self.rb = m_vec(a.R, la), m_vec(b.R, lb)
        self.w = a.mobility(n, cross(self.ra, n)) + b.mobility(n, cross(self.rb, n))
        self.acc = 0.0
        self.fric: Vec = ZERO
        self.slides = False  # in the last solve: the friction was not enough to hold it
        self.pre = dot(sub(add(a.vp, cross(a.wp, self.ra)), add(b.vp, cross(b.wp, self.rb))), n)


class World:
    """Bodies, what connects them, and the clock."""

    def __init__(self, gravity: Sequence[float] = (0.0, 0.0, -9.80665)) -> None:
        self.gravity: Vec = (float(gravity[0]), float(gravity[1]), float(gravity[2]))
        self.ground = Body("ground", static=True)
        self.bodies: List[Body] = []
        self.joints: List[Joint] = []
        self.springs: List[Spring] = []
        self.loads: List[Load] = []
        self.floor: Optional[Tuple[Vec, float]] = None  # the plane n.p = d that bodies rest on
        self.pairs: List[Tuple[Body, Body]] = []  # bodies that collide with each other
        self.friction = 0.5
        self.restitution = 0.0
        self.iterations = 2  # sweeps over the joints, springs and contacts in each step
        # whether the joints are swept until they agree in each step (see step); None: not yet known
        self.settling: Optional[bool] = None
        self.left = 0.0  # in the last such step: the part of what is wrong that ``iterations`` sweeps leave
        self.unsettled = 0  # the steps in which the joints did not come to agree
        self._tired = 0  # after such a step: how many steps to leave it at the usual sweeps the next time
        self._rest = 0  # ... and how many of those are still to come
        self.time = 0.0
        # what touched in the last step: (name a, name b) -> [normal force, speed of approach]
        self.touching: Dict[Tuple[str, str], List[float]] = {}

    # -- building ------------------------------------------------------------
    def add_body(self, body: Body) -> Body:
        self.bodies.append(body)
        return body

    def add_joint(self, joint: Joint) -> Joint:
        self.joints.append(joint)
        return joint

    def add_spring(self, spring: Spring) -> Spring:
        self.springs.append(spring)
        return spring

    def add_load(self, load: Load) -> Load:
        self.loads.append(load)
        return load

    def set_floor(self, normal: Sequence[float] = (0.0, 0.0, 1.0), offset: float = 0.0) -> None:
        self.floor = (unit(normal), float(offset))

    def moving(self) -> List[Body]:
        return [b for b in self.bodies if b.inv_m > 0.0]

    def axes(self) -> List[Axis]:
        return [ax for j in self.joints for ax in j.axes.values()]

    # -- energy --------------------------------------------------------------
    def kinetic_energy(self) -> float:
        return sum(b.kinetic_energy() for b in self.bodies)

    def potential_energy(self) -> float:
        e = -sum(b.mass * dot(self.gravity, b.x) for b in self.bodies if b.inv_m > 0.0)
        e += sum(s.energy() for s in self.springs)
        e += sum(0.5 * ax.stiffness * (ax.value - ax.rest) ** 2 for ax in self.axes())
        return e

    # -- choosing the step ---------------------------------------------------
    def stiffest(self) -> float:
        """The highest angular frequency (rad/s) of the springs, each taken with the bodies it joins."""
        for b in self.bodies:
            b.Iw = rotate_inertia(b.R, b.inv_I)
        top = 0.0
        for j in self.joints:
            j.prepare(False)
            for ax in j.axes.values():
                if ax.stiffness > 0.0:
                    top = max(top, math.sqrt(ax.stiffness * ax.w))
        for s in self.springs:
            s.prepare(False)
            if s.stiffness > 0.0:
                top = max(top, math.sqrt(s.stiffness * s.w))
        return top

    def mark_stiff(self, h: float, limit: float = 0.25) -> List[str]:
        """Integrate implicitly the springs whose oscillation the step ``h`` does not resolve; returns
        their names."""
        for b in self.bodies:
            b.Iw = rotate_inertia(b.R, b.inv_I)
        out = []
        for j in self.joints:
            j.prepare(False)
            for ax in j.axes.values():
                ax.stiff = ax.stiffness > 0.0 and math.sqrt(ax.stiffness * ax.w) * h > limit
                if ax.stiff:
                    out.append(j.name)
        for s in self.springs:
            s.prepare(False)
            s.stiff = s.stiffness > 0.0 and math.sqrt(s.stiffness * s.w) * h > limit
            if s.stiff:
                out.append(s.name)
        return out

    # -- stepping ------------------------------------------------------------
    def _begin(self, explicit: bool, h: float) -> None:
        for b in self.bodies:
            b.xn, b.qn, b.Rn = b.x, b.q, b.R
            if b.inv_m > 0.0:
                b.Iw = rotate_inertia(b.R, b.inv_I)
                b.force, b.torque = ZERO, ZERO
        for j in self.joints:
            j.prepare(explicit, h)
        for s in self.springs:
            s.prepare(explicit, h)

    def start_moving(self, h: float) -> bool:
        """Give the bodies the velocities that go with the joints' drives and initial speeds, so that
        a mechanism driven at a speed starts at that speed instead of being jerked to it. False when
        the velocities had not settled after ``START_SWEEPS`` sweeps over the joints."""
        targets: Dict[Axis, float] = {}
        for ax in self.axes():
            if ax.initial_rate is not None:
                targets[ax] = ax.value - ax.initial_rate * h
            elif ax.drive is not None:
                targets[ax] = ax.drive(self.time - h)
        if not targets:
            return True
        # one step back in time, held by the joints: where the bodies came from gives their velocities
        self._begin(False, h)
        moving = self.moving()
        for b in moving:
            b.x = sub(b.x, scale(b.v, h))
            b.turn(scale(b.w, -h))

        def sweep() -> None:
            for j in self.joints:
                j.solve(self.time, h, targets, limits=False)

        back = [(b.x, b.q, b.R) for b in moving]
        axes = [(ax, ax.value, ax._raw) for ax in self.axes()]
        try:
            settled = _settle(moving, sweep, START_SWEEPS, START_TOLERANCE) is not None
        except (ArithmeticError, ValueError):  # the numbers ran away
            settled = False
        if not settled:
            # usually there is nothing for the joints to agree on, as when a joint is driven into a dead
            # point of its mechanism, and the sweeps wander off to wild speeds. A few plain sweeps from
            # the beginning stay near where the bodies were: a start that is too slow, not one that flies
            for b, pose in zip(moving, back):
                b.x, b.q, b.R = pose
            for ax, value, raw in axes:
                ax.value, ax._raw = value, raw
            for _ in range(START_PLAIN):
                sweep()
        for b in moving:
            b.v = scale(sub(b.xn, b.x), 1.0 / h)
            b.w = scale(q_rotvec(q_mul(b.qn, q_conj(b.q))), 1.0 / h)
            b.x, b.q, b.R = b.xn, b.qn, b.Rn
        for ax in self.axes():
            ax.restore()
            ax.rate = (ax.value - targets[ax]) / h if ax in targets else ax.speed()
        return settled

    def step(self, h: float) -> None:
        """Advance the world by ``h``.

        The joints, springs and contacts are swept over ``iterations`` times, each solved on its own.
        What is still wrong after that is put right in the steps that follow, so a joint's force
        arrives a little late. That is soon enough where a sweep takes away a good part of what is
        wrong, as in most mechanisms. Where a light part moves a heavy one it takes away next to
        nothing: the force arrives a hundred steps late, the energy drifts and the forces come out
        wrong. With ``settling`` the sweeps therefore go on until the joints agree (see ``_settle``),
        which takes some ten sweeps a step. Whether a mechanism needs that is found out before its
        first step (see ``_slow``), unless ``settling`` is set."""
        if self.settling is None:
            self.settling = bool(self.joints) and self._slow(h)
        t1 = self.time + h
        self._begin(True, h)
        for load in self.loads:
            load.apply(self.time)
        g = self.gravity
        for b in self.bodies:
            if b.inv_m == 0.0:
                continue
            m = b.inv_m
            f = b.force
            v = (b.v[0] + h * (g[0] + f[0] * m), b.v[1] + h * (g[1] + f[1] * m), b.v[2] + h * (g[2] + f[2] * m))
            w = _spin(b, add(b.w, scale(m_vec(b.Iw, b.torque), h)), h)
            b.v, b.w, b.vp, b.wp = v, w, v, w
            b.x = (b.x[0] + h * v[0], b.x[1] + h * v[1], b.x[2] + h * v[2])
            b.turn(scale(w, h))
        contacts = self._contacts()
        mu = self.friction

        def sweep() -> None:
            for j in self.joints:
                j.solve(t1, h)
            for s in self.springs:
                s.solve(h)
            if contacts:
                _solve_contacts(contacts, mu)

        rubbing = self._rubbing(h) if self.settling else []
        sweeps = max(1, self.iterations)
        for _ in range(sweeps):
            sweep()
        if self.settling:
            self._agree(sweep, sweeps, h, contacts, rubbing)
        inv_h = 1.0 / h
        for b in self.bodies:
            if b.inv_m == 0.0:
                continue
            b.v = scale(sub(b.x, b.xn), inv_h)
            b.w = scale(q_rotvec(q_mul(b.q, q_conj(b.qn))), inv_h)
        for j in self.joints:
            j.finish(h, True)
        for s in self.springs:
            s.finish(h)
        self.touching = {}
        slow = 2.0 * norm(g) * h
        live = [c for c in contacts if c.acc > 0.0]
        for c in live:
            entry = self.touching.setdefault((c.a.name, c.b.name), [0.0, 0.0])
            entry[0] += c.acc * inv_h * inv_h
            entry[1] = max(entry[1], -c.pre)
        # after an impact the two points part at the speed they met at times the restitution (not at all
        # when they met slowly: resting contact); a few rounds, as one body's contacts affect each other
        for _ in range(4 if live else 0):
            for c in live:
                if c.w <= 0.0:
                    continue
                a, b = c.a, c.b
                now = dot(sub(a.velocity_at(c.ra), b.velocity_at(c.rb)), c.n)
                want = -self.restitution * c.pre if c.pre < -slow else 0.0
                fn = scale(c.n, (max(want, 0.0) - now) / c.w)
                a.kick(fn, cross(c.ra, fn))
                b.kick(scale(fn, -1.0), cross(fn, c.rb))
        self.time = t1

    def _slow(self, h: float) -> bool:
        """Whether the usual sweeps of a step leave too much undone in this mechanism. Its first
        ``WATCH`` steps are made with the joints swept until they agree, to see how much of what is
        wrong the usual sweeps leave each time (``left``), and are then taken back. A single step would
        not tell: a mechanism that starts from rest shows it only once it moves, after some
        milliseconds. (With a step so small that ``WATCH`` steps are less than that it is not found,
        and the mechanism is stepped as it was before there was any settling.)"""
        bodies = [(b.x, b.q, b.R, b.v, b.w) for b in self.bodies]
        axes = [(ax.value, ax.rate, ax._raw) for ax in self.axes()]
        time, touching = self.time, self.touching
        self.settling, slow = True, False
        try:
            for _ in range(WATCH):
                self.step(h)
                if self.left > SLOW:
                    slow = True
                    break
        except (ArithmeticError, ValueError):  # the numbers ran away: the run itself will say so
            pass
        for b, (b.x, b.q, b.R, b.v, b.w) in zip(self.bodies, bodies):
            pass
        for ax, (ax.value, ax.rate, ax._raw) in zip(self.axes(), axes):
            ax._slip = None
        self.time, self.touching, self.left = time, touching, 0.0
        self.unsettled = self._tired = self._rest = 0
        return slow

    def _rubbing(self, h: float) -> List[Axis]:
        """The axes with friction, each set to hold or to slip as it did at the end of the step before
        (see ``_agree``); those that slip push their bodies here, once."""
        out = []
        for ax in self.axes():
            if ax.friction <= 0.0 or ax.drive is not None or ax.w <= 0.0:
                ax._slip = None
                continue
            if ax._slip is None:
                ax._slip = 0 if ax.rate == 0.0 else -1 if ax.rate > 0.0 else 1
            if ax._slip:
                ax.rub(ax._slip * ax.friction * h * h)
            out.append(ax)
        return out

    def _agree(self, sweep: Callable[[], None], sweeps: int, h: float, contacts: List[_Contact],
               rubbing: List[Axis]) -> None:
        """Sweep on until the joints agree, after the ``sweeps`` usual sweeps of a step. Where they do
        not, the step stays as those left it, and the next steps are left so too: one after the second
        such step in a row, then three, seven, ... (a mechanism that is stuck would otherwise cost
        ``STEP_SWEEPS`` sweeps a step for nothing).

        Friction that holds in one sweep and slips in the next would lead the mixing of ``_settle``
        astray. So each axis in ``rubbing`` holds, or slips one way, through all the sweeps; then those
        that held with more than the friction can give are let slip, those that the friction pushed
        backwards are held, and the sweeps go on, for at most ``ROUNDS`` rounds."""
        self.left = 0.0
        if self._rest:
            self._rest -= 1
            self.unsettled += 1
            return
        moving = self.moving()
        kept = self._kept(moving, contacts)
        free = [(scale(b.vp, h), scale(b.wp, h)) for b in moving]
        axes = self.axes()

        def done() -> List[float]:
            return self._done(contacts)

        def holding() -> Any:
            return ([(ax._side, ax._free) for ax in axes], [(c.acc > 0.0, c.slides) for c in contacts])

        agreed = True
        try:
            for n in range(ROUNDS):
                left = _settle(moving, sweep, STEP_SWEEPS, STEP_TOLERANCE, free,
                               (done, lambda values: self._set_done(values, contacts), holding))
                if left is None:
                    agreed = False
                    break
                if n == 0:
                    self.left = left ** sweeps
                if n + 1 == ROUNDS or not self._rub_right(rubbing, h):
                    break
        except (ArithmeticError, ValueError):  # the numbers ran away
            agreed = False
        if agreed:
            self._tired = 0
            return
        self._put_back(moving, kept, contacts)
        self.unsettled += 1
        self.left = 0.0
        self._rest, self._tired = self._tired, min(2 * self._tired + 1, 63)

    @staticmethod
    def _rub_right(rubbing: List[Axis], h: float) -> bool:
        """Let slip the axes whose friction held with more than it can give, and hold those that it
        pushed backwards. Whether there were any."""
        wrong = False
        for ax in rubbing:
            limit = ax.friction * h * h
            if ax._slip:
                if (ax.measure() - ax._vn) * ax._slip > 0.0:
                    ax._slip = 0
                    wrong = True
            elif abs(ax._acc[FRICTION]) > limit * (1.0 + 1e-9):
                ax._slip = 1 if ax._acc[FRICTION] > 0.0 else -1
                ax.rub(ax._slip * limit - ax._acc[FRICTION])
                wrong = True
        return wrong

    # what the sweeps of a step add up as they go: the force and moment of each joint, what holds each
    # axis, the force of each stiff spring and of each contact. A mix of sweeps must mix these as it
    # mixes the positions of the bodies, or the forces reported would not be those that put the bodies
    # where they are
    def _done(self, contacts: List[_Contact]) -> List[float]:
        out: List[float] = []
        for j in self.joints:
            out += j._lam_f
            out += j._lam_t
            for ax in j.axes.values():
                out += ax._acc
        out += [s._acc for s in self.springs]
        for c in contacts:
            out.append(c.acc)
            out += c.fric
        return out

    def _set_done(self, values: List[float], contacts: List[_Contact]) -> None:
        at = 0
        for j in self.joints:
            j._lam_f = (values[at], values[at + 1], values[at + 2])
            j._lam_t = (values[at + 3], values[at + 4], values[at + 5])
            at += 6
            for ax in j.axes.values():
                ax._acc = values[at:at + 4]
                at += 4
        for s in self.springs:
            s._acc = values[at]
            at += 1
        for c in contacts:
            c.acc, c.fric = values[at], (values[at + 1], values[at + 2], values[at + 3])
            at += 4

    def _kept(self, moving: List[Body], contacts: List[_Contact]) -> Tuple[Any, ...]:
        """Everything the sweeps of a step change, to put back."""
        return ([(b.x, b.q, b.R) for b in moving], self._done(contacts),
                [(ax.value, ax._raw, ax._side, ax.hit, ax._slip) for ax in self.axes()])

    def _put_back(self, moving: List[Body], kept: Tuple[Any, ...], contacts: List[_Contact]) -> None:
        poses, done, axes = kept
        for b, pose in zip(moving, poses):
            b.x, b.q, b.R = pose
        self._set_done(done, contacts)
        for ax, (ax.value, ax._raw, ax._side, ax.hit, ax._slip) in zip(self.axes(), axes):
            pass

    def _contacts(self) -> List[_Contact]:
        out: List[_Contact] = []
        ground = self.ground
        if self.floor is not None:
            n, d = self.floor
            for b in self.bodies:
                if b.inv_m == 0.0:
                    continue
                pose = (b.x, b.R)
                for shape in b.shapes:
                    for p, height in collide.floor_points(shape, pose, n, d):
                        on_floor = sub(b.world(p), scale(n, height))
                        out.append(_Contact(b, p, ground, on_floor, n, shape.kind != "hull"))
        for a, b in self.pairs:
            pose_a, pose_b = (a.x, a.R), (b.x, b.R)
            for sa in a.shapes:
                for sb in b.shapes:
                    rolling = sa.kind != "hull" or sb.kind != "hull"
                    for pa, pb, n, _depth in collide.pair_contacts(sa, pose_a, sb, pose_b):
                        out.append(_Contact(a, pa, b, pb, n, rolling))
        return out


def _spin(b: Body, w: Vec, h: float) -> Vec:
    """The angular velocity after the gyroscopic moment acted for ``h`` (one implicit step, which cannot
    blow up as an explicit one does for a fast, slender body)."""
    if dot(w, w) * h * h < 1e-12:
        return w
    wb = mt_vec(b.R, w)
    iw = m_vec(b.I, wb)
    f = scale(cross(wb, iw), h)
    i = b.I
    x, y, z = wb
    lx, ly, lz = iw
    # J = I + h (skew(wb) I - skew(I wb))
    jac = (i[0] + h * (-z * i[3] + y * i[6]), i[1] + h * (-z * i[4] + y * i[7] + lz), i[2] + h * (-z * i[5] + y * i[8] - ly),
           i[3] + h * (z * i[0] - x * i[6] - lz), i[4] + h * (z * i[1] - x * i[7]), i[5] + h * (z * i[2] - x * i[8] + lx),
           i[6] + h * (-y * i[0] + x * i[3] + ly), i[7] + h * (-y * i[1] + x * i[4] - lx), i[8] + h * (-y * i[2] + x * i[5]))
    try:
        wb = sub(wb, m_vec(m_inverse(jac), f))
    except ValueError:
        return w
    return m_vec(b.R, wb)


START_SWEEPS = 400  # the most sweeps over the joints to find the starting velocities
START_PLAIN = 40  # the sweeps made instead when those do not settle
START_TOLERANCE = 1e-9  # settled: a sweep changes the bodies' movement by less than this part of it
STEP_SWEEPS = 100  # the most sweeps to make the joints agree in a step, after the usual ones
STEP_TOLERANCE = 1e-7  # agreed: a sweep changes less than this part of what the joints did in the step
MEMORY = 30  # how many earlier sweeps a new guess is mixed from
ROUNDS = 6  # how often the friction of the joints is put right in a step, and the joints swept again
WATCH = 32  # the steps made to find out whether a mechanism's joints must be swept until they agree
SLOW = 0.95  # they must when the usual sweeps of a step left more than this part of what was wrong


def _settle(bodies: List[Body], sweep: Callable[[], None], sweeps: int, tolerance: float,
            free: Optional[Sequence[Tuple[Vec, Vec]]] = None,
            done: Optional[Tuple[Callable[[], List[float]], Callable[[List[float]], None], Callable[[], Any]]] = None
            ) -> Optional[float]:
    """Repeat ``sweep`` (one pass over the joints, each solved on its own) until it no longer moves the
    bodies from where the last one left them; None when ``sweeps`` sweeps were not enough. Otherwise
    how much of what was still wrong after the first sweep the second one left: 0.5 when it halved
    it, nearly 1 when sweeping alone gets nowhere, 0 when two sweeps were enough. (The second and not
    the first, which also takes away what any sweep takes away at once and so looks better than the
    sweeps after it are.)

    Sweeping alone is slow: a correction travels along a chain or round a loop of joints a little per
    sweep, and hardly at all where a light part moves a heavy one, so a four-bar needs hundreds of
    sweeps and one with a heavy coupler tens of thousands. So each new guess is mixed from the sweeps
    before it, as the combination of them that a sweep would change least (Anderson acceleration). A
    four-bar then takes a dozen sweeps whatever its masses, and an open chain fewer.

    The movement of a body is its shift and its turn since the start of the step (``xn``, ``qn``), each
    component times the square root of the mass or of the moment of inertia about that axis, so that
    the square of a movement is about twice the kinetic energy of making it in one unit of time.
    ``tolerance`` is the part of the bodies' movement that a sweep may still change; with ``free``
    (per body the shift and the turn it would have made with nothing holding it) the part of what
    the joints did, which is the difference from that. ``done`` reads and sets the numbers that the
    sweeps add up as they go (the forces), which are mixed as the movements are, and tells what
    holds and what has let go (a stop, a contact): a sweep does something else once that changes, so
    the sweeps before it are then left out of the mix."""
    def root(x: float) -> float:
        return math.sqrt(x) if x > 0.0 else 1.0  # (an inertia that is none: any scale will do)

    scales = []
    for b in bodies:
        inertia = rotate_inertia(b.Rn, b.I)
        scales.append((root(b.mass), root(inertia[0]), root(inertia[4]), root(inertia[8])))

    def movement() -> List[float]:
        out: List[float] = []
        for b, (m, i, j, k) in zip(bodies, scales):
            x, turn = sub(b.x, b.xn), q_rotvec(q_mul(b.q, q_conj(b.qn)))
            out += (m * x[0], m * x[1], m * x[2], i * turn[0], j * turn[1], k * turn[2])
        return out

    def times(a: List[float], b: List[float]) -> float:
        return sum(map(_mul, a, b))

    # a change below this is rounding: 1e-14 of the bodies' distances from the origin, and of a radian
    noise = 1e-28 * sum(m * m * dot(b.xn, b.xn) + i * i + j * j + k * k for b, (m, i, j, k) in zip(bodies, scales))
    unheld: List[float] = []
    for (x, turn), (m, i, j, k) in zip(free or (), scales):
        unheld += (m * x[0], m * x[1], m * x[2], i * turn[0], j * turn[1], k * turn[2])
    guess = movement()
    first = second = swept_before = changed_before = guess  # (first, second: after those sweeps)
    count = len(guess)
    holds: Any = None  # what holds and what slips, as the last sweep found it
    least = float("inf")
    # from one sweep to the next: how what the sweep changed differed, how its result differed, and
    # the products of the first with each other
    d_changed: List[List[float]] = []
    d_swept: List[List[float]] = []
    products: List[List[float]] = []
    for n in range(sweeps):
        sweep()
        swept = movement()
        changed = [a - b for a, b in zip(swept, guess)]
        size = times(changed, changed)
        did = [a - b for a, b in zip(swept, unheld)] if unheld else swept
        if size <= tolerance ** 2 * times(did, did) + noise:
            if n < 2:
                return 0.0
            wrong, still = [a - b for a, b in zip(first, swept)], [a - b for a, b in zip(second, swept)]
            return min(1.0, math.sqrt(times(still, still) / times(wrong, wrong))) if times(wrong, wrong) > 0.0 else 0.0
        if n + 1 == sweeps:
            break
        if n == 0:
            first = swept
        elif n == 1:
            second = swept
        held = holds
        if done is not None:
            swept = swept + done[0]()
            holds = done[2]()
        if size > 1e4 * least or holds != held:
            # a hundred times further off than it has been: the mix misled. Or what holds and what
            # slips is no longer as it was, and with it what a sweep does. Forget the sweeps before
            del d_changed[:], d_swept[:], products[:]
        elif n:
            if len(d_changed) == MEMORY:
                del d_changed[0], d_swept[0], products[0]
                for row in products:
                    del row[0]
            d = [a - b for a, b in zip(changed, changed_before)]
            column = [times(e, d) for e in d_changed]
            for row, value in zip(products, column):
                row.append(value)
            products.append(column + [times(d, d)])
            d_changed.append(d)
            d_swept.append([a - b for a, b in zip(swept, swept_before)])
        swept_before, changed_before, least = swept, changed, min(least, size)
        guess = swept
        if not d_changed:
            continue
        # least squares: the mix of the differences that takes away most of what this sweep changed. A
        # little is added to the diagonal, as differences that say nearly the same would get huge shares
        inverse = _invert([[value * (1.0 + 1e-10 * (i == k)) for k, value in enumerate(row)]
                           for i, row in enumerate(products)])
        if inverse is None:
            del d_changed[:], d_swept[:], products[:]
            continue
        along = [times(e, changed) for e in d_changed]
        for row, d in zip(inverse, d_swept):
            share = times(row, along)
            guess = [a - share * b for a, b in zip(guess, d)]
        for b, (m, i, j, k), at in zip(bodies, scales, range(0, count, 6)):
            b.x = add(b.xn, (guess[at] / m, guess[at + 1] / m, guess[at + 2] / m))
            b.q = q_normalize(q_mul(q_from_rotvec((guess[at + 3] / i, guess[at + 4] / j, guess[at + 5] / k)), b.qn))
            b.R = q_matrix(b.q)
        if done is not None:
            done[1](guess[count:])
    return None


FRICTION_SWEEPS = 4


def _solve_contacts(contacts: List[_Contact], mu: float) -> None:
    """Push the touching points apart, then hold them against sliding. The pushes come first and go
    round several times, back and forth: one body's contacts affect each other, and friction must only
    see the sliding that is left when they agree (a box that lands flat must not be kicked sideways)."""
    for sweep in range(4 if len(contacts) > 1 else 1):
        for c in (contacts if sweep % 2 == 0 else reversed(contacts)):
            if c.w <= 0.0:
                continue
            a, b = c.a, c.b
            gap = dot(sub(a.world(c.la), b.world(c.lb)), c.n)
            total = max(0.0, c.acc - gap / c.w)
            lam = total - c.acc
            if lam != 0.0:
                fn = scale(c.n, lam)
                a.push(fn, cross(c.ra, fn))
                b.push(scale(fn, -1.0), cross(fn, c.rb))
                c.acc = total
    if mu <= 0.0:
        return
    for sweep in range(FRICTION_SWEEPS if len(contacts) > 1 else 1):
        for c in (contacts if sweep % 2 == 0 else reversed(contacts)):
            if c.acc <= 0.0:
                continue
            # friction: hold the two points where they were against each other, as far as mu times the
            # normal force can
            a, b, n = c.a, c.b, c.n
            slip = sub(sub(a.world(c.la), c.pa0), sub(b.world(c.lb), c.pb0))
            slip = sub(slip, scale(n, dot(slip, n)))
            dist = norm(slip)
            if dist < 1e-15:
                continue
            t = scale(slip, 1.0 / dist)
            wt = a.mobility(t, cross(c.ra, t)) + b.mobility(t, cross(c.rb, t))
            if wt <= 0.0:
                continue
            want = add(c.fric, scale(t, -dist / wt))
            size = norm(want)
            limit = mu * c.acc
            c.slides = size > limit
            if c.slides:
                want = scale(want, limit / size)
            d = sub(want, c.fric)
            a.push(d, cross(c.ra, d))
            b.push(scale(d, -1.0), cross(d, c.rb))
            c.fric = want


# ----------------------------------------------------------------------
# running and recording
# ----------------------------------------------------------------------

class Recording:
    """What a run produced, sampled at evenly spaced times. Forces and efforts are averages over the
    time since the previous sample (the first sample has none)."""

    def __init__(self, world: World) -> None:
        self.times: List[float] = []
        self.poses: Dict[str, List[Tuple[Vec, Quat]]] = {b.name: [] for b in world.bodies}
        self.velocities: Dict[str, List[Tuple[Vec, Vec]]] = {b.name: [] for b in world.bodies}
        self.axes: Dict[Tuple[str, str], Dict[str, List[float]]] = {
            (j.name, kind): {"value": [], "rate": [], "drive": [], "stop": [], "friction": [], "spring": [],
                                   "damper": []}
            for j in world.joints for kind in j.axes}
        self.joints: Dict[str, Dict[str, List[Vec]]] = {j.name: {"force": [], "moment": []} for j in world.joints}
        self.springs: Dict[str, Dict[str, List[float]]] = {s.name: {"length": [], "force": []} for s in world.springs}
        self.contacts: Dict[Tuple[str, str], List[float]] = {}
        self.kinetic: List[float] = []
        self.potential: List[float] = []
        self.events: List[Dict[str, Any]] = []
        self.stopped: Optional[str] = None  # why the run ended before its time
        self.start_settled = True  # the starting velocities agree with the joints (see World.start_moving)
        self.unsettled = 0  # the steps in which the joints did not come to agree (see World.step)
        self.step = 0.0  # the time step used
        self.substeps = 0


def step_count(duration: float, samples: int, h: float) -> Tuple[int, float]:
    """(steps between two samples, the step) for a step of at most ``h``."""
    per = max(1, int(math.ceil(duration / samples / h - 1e-9)))
    return per, duration / samples / per


def run(world: World, duration: float, samples: int, h: float,
        crossings: Sequence[Tuple[Axis, float, bool]] = (), rest: Optional[Tuple[float, float, float]] = None,
        stop_at_rest: bool = False, time_limit: Optional[float] = None, max_events: int = 40) -> Recording:
    """Advance the world by ``duration`` in steps of at most ``h``, sampling ``samples`` times.

    ``crossings`` lists (axis, value, stop): the time the axis first passes the value is recorded as an
    event, and with ``stop`` the run ends there. ``rest`` is (speed, angular speed, time): when every
    body stayed slower than that for that long, the event "rest" is recorded (and the run ends, with
    ``stop_at_rest``). ``time_limit`` is how many seconds of computing the run may take.
    """
    per, h = step_count(duration, samples, h)
    rec = Recording(world)
    rec.step = h
    began = _time.time()
    rec.start_settled = world.start_moving(h)
    start = world.time
    unsettled = world.unsettled
    at_stop: Dict[Axis, bool] = {}
    touching: Dict[Tuple[str, str], bool] = {}
    pending = [[ax, value, stop, ax.value - value] for ax, value, stop in crossings]
    calm = 0.0
    rested = False

    def event(kind: str, **data: Any) -> None:
        if len(rec.events) < max_events:
            rec.events.append(dict({"t": world.time - start, "event": kind}, **data))

    def sample(joint_sums, axis_sums, spring_sums, contact_sums, n: int) -> None:
        rec.times.append(world.time - start)
        for b in world.bodies:
            rec.poses[b.name].append((b.x, b.q))
            rec.velocities[b.name].append((b.v, b.w))
        k = 1.0 / n if n else 0.0
        for j in world.joints:
            f, m = joint_sums.get(j, (ZERO, ZERO))
            rec.joints[j.name]["force"].append(scale(f, k))
            rec.joints[j.name]["moment"].append(scale(m, k))
            for kind, ax in j.axes.items():
                row = rec.axes[(j.name, kind)]
                sums = axis_sums.get(ax, (0.0, 0.0, 0.0, 0.0, 0.0))
                row["value"].append(ax.value)
                row["rate"].append(ax.rate)
                for name, total in zip(("drive", "stop", "friction", "spring", "damper"), sums):
                    row[name].append(total * k)
        for s in world.springs:
            rec.springs[s.name]["length"].append(s.length)
            rec.springs[s.name]["force"].append(spring_sums.get(s, 0.0) * k if n else s.force)
        for key in set(rec.contacts) | set(contact_sums):
            series = rec.contacts.setdefault(key, [0.0] * (len(rec.times) - 1))
            series.append(contact_sums.get(key, 0.0) * k)
        rec.kinetic.append(world.kinetic_energy())
        rec.potential.append(world.potential_energy())

    for s in world.springs:
        s.prepare(False)
    sample({}, {}, {}, {}, 0)
    for _ in range(samples):
        joint_sums: Dict[Joint, Tuple[Vec, Vec]] = {}
        axis_sums: Dict[Axis, Tuple[float, float, float, float, float]] = {}
        spring_sums: Dict[Spring, float] = {}
        contact_sums: Dict[Tuple[str, str], float] = {}
        done = 0
        for _ in range(per):
            before = [(p[0].value, world.time) for p in pending]
            world.step(h)
            done += 1
            rec.substeps += 1
            for b in world.bodies:
                if b.x[0] != b.x[0] or b.q[3] != b.q[3] or abs(b.x[0]) + abs(b.x[1]) + abs(b.x[2]) > 1e12:
                    raise SimulationError("the simulation became unstable at t = %.4g s (%s); use a smaller "
                                          "time step" % (world.time - start, b.name))
            for j in world.joints:
                f, m = joint_sums.get(j, (ZERO, ZERO))
                joint_sums[j] = (add(f, j.force), add(m, j.moment))
                for ax in j.axes.values():
                    a0, a1, a2, a3, a4 = axis_sums.get(ax, (0.0, 0.0, 0.0, 0.0, 0.0))
                    axis_sums[ax] = (a0 + ax.drive_effort, a1 + ax.stop_effort, a2 + ax.friction_effort,
                                     a3 + ax.spring_effort, a4 + ax.damper_effort)
                    if ax.hit is not None and not at_stop.get(ax):
                        event("stop", joint=j.name, axis=ax.kind, side=ax.hit[0], speed=ax.hit[1])
                    at_stop[ax] = ax.hit is not None
            for s in world.springs:
                spring_sums[s] = spring_sums.get(s, 0.0) + s.force
            for key, (force, speed) in world.touching.items():
                contact_sums[key] = contact_sums.get(key, 0.0) + force
                if not touching.get(key):
                    event("contact", a=key[0], b=key[1], speed=speed)
            touching = {key: True for key in world.touching}
            ended = False
            for p, (old, t_old) in zip(list(pending), before):
                ax, value, stop = p[0], p[1], p[2]
                if (old - value) * (ax.value - value) <= 0.0 and (old != value or ax.value != value):
                    f = (value - old) / (ax.value - old) if ax.value != old else 0.0
                    rec.events.append({"t": t_old + f * h - start, "event": "reached", "joint": ax.joint.name,
                                       "axis": ax.kind, "value": value, "rate": ax.rate})
                    pending.remove(p)
                    ended = ended or stop
            if rest is not None:
                slow = all(norm(b.v) <= rest[0] and norm(b.w) <= rest[1] for b in world.bodies if b.inv_m > 0.0)
                calm = calm + h if slow else 0.0
                if calm >= rest[2] and not rested:
                    rested = True
                    event("rest", since=world.time - start - calm)
                    ended = ended or stop_at_rest
                elif not slow:
                    rested = False
            if ended:
                rec.stopped = "rest" if rested and stop_at_rest and not rec.events[-1]["event"] == "reached" else "reached"
                break
            if time_limit is not None and _time.time() - began > time_limit:
                rec.stopped = "time"
                break
        sample(joint_sums, axis_sums, spring_sums, contact_sums, done)
        if rec.stopped:
            break
    rec.unsettled = world.unsettled - unsettled
    return rec
