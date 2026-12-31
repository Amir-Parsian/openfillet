"""Vibration response of one solid by modal superposition, without FreeCAD.

``analyze_vibration`` (:mod:`openfillet.tools.vibration_tools`) meshes the part as ``analyze_stress``
does and runs CalculiX twice: a static step with the loads at their full size, and a frequency step
that writes each mode's shape **and its stresses** (:func:`frequency_deck`, read by
:func:`read_modes`). The rest happens here, in plain Python, so it can be tested without a solver:

* **Shapes.** A linear part's response is a mix of fixed shapes: its natural modes, each with a
  displacement and a stress field. CalculiX scales the modes to a generalized mass of one, so mode i
  answers the load like a damped one-mass oscillator, q'' + 2 z w q' + w^2 q = f(t), with the modal
  force f = shape . nodal forces. A base acceleration (the supports are shaken) is a uniform body
  force -density x acceleration in the frame that moves with the supports; displacements are then
  relative to the supports.
* **Static correction.** Only the lowest modes are computed. Left at that, the stress near a load
  would be too low, however slowly the load changes. So the static solution is one more shape, taken
  with the load's size at each instant, and every mode adds only what it does beyond its own static
  share (the mode acceleration method). Below the first natural frequency the result is then the
  static analysis exactly; the modes that were not computed are assumed to follow the load without
  delay, which holds while they lie well above the excitation (:data:`MODE_MARGIN`).
* **Harmonic** (:func:`harmonic_sample`): a sine load gives each mode a complex amplitude. Stresses
  of several modes are not in phase with each other, so the peak of the von Mises stress over one
  cycle is found from the in-phase and the quadrature part (:func:`amplitude`).
* **Transient** (:func:`modal_history`): a pulse or an initial velocity. Each mode is integrated
  exactly for a load that is linear between the samples (the recurrence of Nigam and Jennings), so the
  time step only decides which instants are looked at.
* **Peaks** (:class:`Shapes`): the von Mises stress of a mix is at most the mix of the shapes' von
  Mises stresses (it is a norm), which bounds what any node can reach. Nodes are visited in the order
  of that bound and the search stops when no node left can beat the best found, so the peak over all
  nodes and all instants is found without evaluating them all.

:func:`amplification` and :func:`shock_factor` are the one-mass reference solutions the results are
checked against. Units: mm, N, MPa, tonnes, seconds, rad/s; frequencies given to people are in Hz.
"""

from __future__ import annotations

import heapq
import math
import time
from array import array
from dataclasses import dataclass, field
from operator import mul
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from . import fem
from .registry import ToolError

DEFAULT_DAMPING = 0.02  # share of critical damping
DEFAULT_MODES = 10
MAX_MODES = 50
# the modes computed should reach this many times the highest frequency of interest: the ones left out
# are taken to follow the load without delay
MODE_MARGIN = 1.5
SWEEP_BELOW = 0.2  # a sweep without a range starts at this share of the first natural frequency
SWEEP_ABOVE = 1.25  # ... and ends this far above the last resonance it covers
BASE_POINTS = 48  # evenly spread frequencies of a sweep, before the ones around each resonance
# frequencies around each natural frequency f, as multiples of its half-power half-width (damping x f)
RESONANCE_OFFSETS = (-8.0, -5.0, -3.0, -2.0, -1.4, -1.0, -0.7, -0.4, -0.2, 0.0, 0.2, 0.4, 0.7, 1.0, 1.4, 2.0, 3.0,
                     5.0, 8.0)
SHAPES = ("half_sine", "rectangular", "sawtooth", "step")
# a pulse's frequency content, as a multiple of 1 / duration: modes above it follow the pulse without delay.
# Pulses that jump (rectangular, the end of a sawtooth, a step) shake every mode: no such frequency.
PULSE_BAND = {"half_sine": 2.0}
SAMPLES_PER_PERIOD = 20  # instants looked at in one period of the fastest mode that matters
PULSE_STEPS = 40  # at least this many steps over a pulse
AFTER_PERIODS = 1.5  # periods of the slowest mode that matters followed after the pulse
MAX_STEPS = 6000
ACTIVE_SHARE = 1e-3  # a mode matters when it can add this share of the largest mode's stress
SLOW_SHARE = 0.02  # ... and sets how long the event is followed from this share
MASS_SHARE = 0.9  # a drop needs this share of the mass in the computed modes
SMALL_STEP = 0.02  # omega x step below which the recurrence's coefficients are integrated numerically
STRESS, MOTION = "stress", "displacement"


# ----------------------------------------------------------------------
# one mass on a spring: the reference solutions
# ----------------------------------------------------------------------

def amplification(ratio: float, damping: float) -> float:
    """How many times its static deflection a one-mass oscillator moves under a sine force at ``ratio`` x
    its natural frequency: 1 / sqrt((1 - r^2)^2 + (2 z r)^2); 1 / (2 z) at resonance."""
    return 1.0 / math.sqrt((1.0 - ratio * ratio) ** 2 + (2.0 * damping * ratio) ** 2)


def transfer(omega: float, natural: float, damping: float) -> complex:
    """Complex amplitude of q'' + 2 z w q' + w^2 q = e^(i omega t) (rad/s)."""
    return 1.0 / complex(natural * natural - omega * omega, 2.0 * damping * natural * omega)


# Gauss-Legendre points and weights on [0, 1]
_GAUSS = ((0.033765242898423975, 0.08566224618958517), (0.16939530676686776, 0.1803807865240693),
          (0.3806904069584015, 0.23395696728634552), (0.6193095930415985, 0.23395696728634552),
          (0.8306046932331322, 0.1803807865240693), (0.9662347571015761, 0.08566224618958517))


def step_coefficients(omega: float, damping: float, dt: float) -> Tuple[float, ...]:
    """(A, B, C, D, A', B', C', D') of the exact step of q'' + 2 z w q' + w^2 q = p(t) for a p that is
    linear over the step (from p0 to p1):

        q1 = A q0 + B v0 + C p0 + D p1        v1 = A' q0 + B' v0 + C' p0 + D' p1

    (Nigam and Jennings 1969; Chopra, Dynamics of Structures, table 5.2.1). For a step that is short
    against the period the closed forms of C and D subtract nearly equal numbers, so they are integrated
    numerically there (Duhamel's integral with six Gauss points, exact to rounding for such steps)."""
    if not 0.0 <= damping < 1.0:
        raise ToolError("damping must be from 0 to below 1 (a share of critical damping)")
    root = math.sqrt(1.0 - damping * damping)
    wd = omega * root
    e = math.exp(-damping * omega * dt)
    s, c = math.sin(wd * dt), math.cos(wd * dt)
    a = e * (damping / root * s + c)
    b = e * s / wd
    a1 = -e * omega / root * s
    b1 = e * (c - damping / root * s)
    if omega * dt < SMALL_STEP:
        cc = dd = c1 = d1 = 0.0
        for x, weight in _GAUSS:
            rest = dt * (1.0 - x)  # time from this instant to the end of the step
            decay = math.exp(-damping * omega * rest)
            h = decay * math.sin(wd * rest) / wd
            dh = decay * (math.cos(wd * rest) - damping / root * math.sin(wd * rest))
            cc += weight * h * (1.0 - x)
            dd += weight * h * x
            c1 += weight * dh * (1.0 - x)
            d1 += weight * dh * x
        return a, b, cc * dt, dd * dt, a1, b1, c1 * dt, d1 * dt
    k = omega * omega
    t = 2.0 * damping / (omega * dt)
    cc = (t + e * (((1.0 - 2.0 * damping * damping) / (wd * dt) - damping / root) * s - (1.0 + t) * c)) / k
    dd = (1.0 - t + e * ((2.0 * damping * damping - 1.0) / (wd * dt) * s + t * c)) / k
    c1 = (-1.0 / dt + e * ((omega / root + damping / (dt * root)) * s + c / dt)) / k
    d1 = (1.0 - e * (damping / root * s + c)) / (k * dt)
    return a, b, cc, dd, a1, b1, c1, d1


def modal_history(omega: float, damping: float, segments: Sequence[Tuple[float, int]], left: Sequence[float],
                  right: Sequence[float], force: float = 1.0, q0: float = 0.0,
                  v0: float = 0.0) -> Tuple[List[float], List[float]]:
    """A mode's coordinate and its rate at every instant of the grid, from rest or from (``q0``, ``v0``).

    ``segments`` are the grid's stretches of equal steps (step, count); the load at instant k is
    ``force`` x ``left[k]`` just before it and ``force`` x ``right[k]`` just after (they differ where the
    pulse jumps), and linear in between."""
    q, v = [q0], [v0]
    k = 0
    for dt, count in segments:
        a, b, c, d, a1, b1, c1, d1 = step_coefficients(omega, damping, dt)
        for _ in range(count):
            p0, p1 = force * right[k], force * left[k + 1]
            q0, v0 = a * q0 + b * v0 + c * p0 + d * p1, a1 * q0 + b1 * v0 + c1 * p0 + d1 * p1
            q.append(q0)
            v.append(v0)
            k += 1
    return q, v


def pulse_value(shape: str, x: float) -> float:
    """A pulse of unit height at the share ``x`` (0 to 1) of its duration: a half sine, a rectangle or a
    sawtooth that rises to its peak at the end (the terminal-peak sawtooth of shock tests)."""
    if shape == "half_sine":
        return math.sin(math.pi * x)
    if shape == "sawtooth":
        return x
    return 1.0


def time_grid(duration: Optional[float], fastest: float, slowest: float,
              max_steps: int = MAX_STEPS) -> List[Tuple[float, int]]:
    """The instants of a transient as stretches of equal steps (step, count): over the pulse (none for a
    step load or an impact), then :data:`AFTER_PERIODS` periods of the slowest mode that matters.
    ``fastest`` and ``slowest`` are the periods (s) of the fastest and slowest such modes."""
    fine = fastest / SAMPLES_PER_PERIOD
    after = AFTER_PERIODS * slowest
    n1 = max(PULSE_STEPS, int(math.ceil(duration / fine))) if duration else 0
    n2 = max(1, int(math.ceil(after / fine)))
    if n1 + n2 > max_steps:
        if n1:
            n1 = max(PULSE_STEPS, int(n1 * float(max_steps) / (n1 + n2)))
        n2 = max(1, max_steps - n1)
    out = [(duration / n1, n1)] if n1 else []
    out.append((after / n2, n2))
    return out


def grid_times(segments: Sequence[Tuple[float, int]]) -> List[float]:
    times, start = [0.0], 0.0
    for dt, count in segments:
        times += [start + dt * (k + 1) for k in range(count)]
        start += dt * count
    return times


def pulse_samples(shape: str, segments: Sequence[Tuple[float, int]]) -> Tuple[List[float], List[float]]:
    """The load factor just before and just after every instant of the grid (see :func:`modal_history`).
    A step is 0 before the start and 1 from then on; the other shapes last over the grid's first stretch."""
    total = sum(count for _dt, count in segments) + 1
    if shape == "step":
        return [0.0] + [1.0] * (total - 1), [1.0] * total
    n1 = segments[0][1]
    values = [pulse_value(shape, k / float(n1)) for k in range(n1 + 1)] + [0.0] * (total - n1 - 1)
    left, right = list(values), list(values)
    left[0] = 0.0
    right[n1] = 0.0
    if shape == "half_sine":
        right[0] = left[n1] = 0.0  # sin(pi) to rounding
    return left, right


def shock_factor(shape: str, duration: float, frequency_hz: float, damping: float = 0.0) -> float:
    """The largest deflection of a one-mass oscillator of ``frequency_hz`` under a pulse of ``duration``
    seconds (or a suddenly applied, held load: ``shape`` 'step'), as a multiple of its deflection under
    the pulse's peak applied slowly: the shock response spectrum's ordinate. Undamped, a step gives 2, a
    long half sine 1, and a half sine of 0.8 natural periods the most it can, 1.77."""
    omega = 2.0 * math.pi * frequency_hz
    period = 1.0 / frequency_hz
    segments = time_grid(None if shape == "step" else duration, period / 10.0, period)
    left, right = pulse_samples(shape, segments)
    q, _v = modal_history(omega, damping, segments, left, right, omega * omega)
    return max(abs(x) for x in q)


# ----------------------------------------------------------------------
# the solver's input and results
# ----------------------------------------------------------------------

_MODAL_OUTPUT = "*NODE FILE\nU\n*END STEP\n"


def frequency_deck(mesh: fem.Mesh, material: fem.ElasticMaterial, fixed_nodes: Sequence[int], modes: int,
                   supports: Optional[Sequence[fem.Support]] = None) -> str:
    """The CalculiX input for the lowest ``modes`` natural modes: ``analyze_stress``'s frequency step
    (:func:`fem.ccx_input`) that also writes each mode's stresses (``*EL FILE`` S)."""
    deck = fem.ccx_input(mesh, material, fixed_nodes, {}, modes, supports=supports)
    if not deck.endswith(_MODAL_OUTPUT):  # pragma: no cover - fem.ccx_input changed
        raise ToolError("the frequency step is not written as expected; report this")
    return deck[:-len(_MODAL_OUTPUT)] + "*NODE FILE\nU\n*EL FILE\nS\n*END STEP\n"


@dataclass
class Modes:
    """The modes of a frequency step: ``nodes`` in the file's order, each mode's frequency (Hz), its
    displacements (3 numbers a node, one array a mode) and its stresses (6 a node)."""

    nodes: List[int] = field(default_factory=list)
    frequencies: List[float] = field(default_factory=list)
    disp: List[array] = field(default_factory=list)
    stress: List[array] = field(default_factory=list)


def _number(text: str) -> float:
    try:
        return float(text)
    except ValueError:  # Fortran drops the E of a three-digit exponent: 1.23456-101
        body = text.strip()
        cut = max(body.rfind("-"), body.rfind("+"))
        if cut > 0:
            return float(body[:cut] + "E" + body[cut:])
        raise


def read_modes(lines: Iterable[str]) -> Modes:
    """Every mode's DISP and STRESS block of a frequency step's ASCII ``.frd`` file, read line by line
    into flat arrays: a result of a few hundred megabytes of text stays a few dozen in memory, which
    :func:`fem.read_frd_blocks` (a dictionary of lists per block) would not."""
    out = Modes()
    value = 0.0
    it = iter(lines)
    for line in it:
        if line.startswith("  100C"):  # "  100CL  101 833.357  6602  2  1MODAL  1": the mode's frequency
            try:
                value = float(line[12:24])
            except ValueError:
                parts = line.split()
                value = float(parts[2]) if len(parts) > 2 else 0.0
            continue
        if not line.startswith(" -4"):
            continue
        name = line.split()[1]
        ncols = 0
        row: Optional[str] = None
        for row in it:
            if not row.startswith(" -5"):
                break
            if row.split()[1] != "ALL":  # a vector's length is listed as a component but has no column
                ncols += 1
        if name not in ("DISP", "STRESS") or row is None or not row.startswith(" -1"):
            while row is not None and not row.startswith(" -3"):
                row = next(it, None)
            continue
        width = len(row.rstrip()) - 3 - 12 * ncols
        if width <= 0:
            raise ToolError("CalculiX wrote its results in a form this reader does not understand")
        cuts = [(3 + width + 12 * k, 15 + width + 12 * k) for k in range(ncols)]
        values = array("d")
        first = last = row
        ids: Optional[List[int]] = [] if not out.nodes else None
        while row is not None and row.startswith(" -1"):
            try:
                values.extend([float(row[a:b]) for a, b in cuts])
            except ValueError:
                values.extend([_number(row[a:b]) for a, b in cuts])
            if ids is not None:
                ids.append(int(row[3:3 + width]))
            last = row
            row = next(it, None)
        if ids is not None:
            out.nodes = ids
        elif (len(values) != ncols * len(out.nodes) or int(first[3:3 + width]) != out.nodes[0]
              or int(last[3:3 + width]) != out.nodes[-1]):
            raise ToolError("CalculiX wrote the modes' results for different nodes; report this")
        if name == "DISP":
            out.disp.append(values)
            out.frequencies.append(value)
        else:
            out.stress.append(values)
    if not out.disp or len(out.stress) != len(out.disp):
        raise ToolError("CalculiX wrote no mode shapes or no modal stresses")
    return out


def read_total_effective_mass(text: str) -> Optional[List[float]]:
    """The mass that can move along x, y and z (tonnes) from a frequency step's ``.dat`` file: what the
    effective masses of all modes add up to. A little less than the part's mass, because the material at
    the supports is held."""
    lines = text.splitlines()
    for k, line in enumerate(lines):
        if line.replace(" ", "").upper() == "TOTALEFFECTIVEMASS":
            rows = fem._table_rows(lines, k + 1, 3)
            return rows[0][:3] if rows else None
    return None


def nodal_field(nodes: Sequence[int], data: Dict[int, Sequence[float]], width: int) -> array:
    """A static result ({node: values}) as a flat array in the order of ``nodes``."""
    out = array("d")
    zero = [0.0] * width
    for n in nodes:
        out.extend((data.get(n) or zero)[:width])
    return out


# ----------------------------------------------------------------------
# a response as a mix of shapes
# ----------------------------------------------------------------------

def von_mises_form(x: Sequence[float], y: Sequence[float]) -> float:
    """The bilinear form whose square root on (s, s) is the von Mises stress of s = [sxx, syy, szz, sxy,
    syz, szx]."""
    return (0.5 * ((x[0] - x[1]) * (y[0] - y[1]) + (x[1] - x[2]) * (y[1] - y[2]) + (x[2] - x[0]) * (y[2] - y[0]))
            + 3.0 * (x[3] * y[3] + x[4] * y[4] + x[5] * y[5]))


def _dot(x: Sequence[float], y: Sequence[float]) -> float:
    return sum(map(mul, x, y))


def amplitude(kind: str, a: Sequence[float], b: Optional[Sequence[float]] = None) -> Tuple[float, float]:
    """The size of a stress (its von Mises stress) or a displacement (its length), and for a harmonic
    one, a cos(wt) - b sin(wt), its largest size over the cycle with the angle wt at which it is reached.

    The square of the size is a quadratic form Q of the components, so over a cycle it is
    (Q(a) + Q(b)) / 2 + (Q(a) - Q(b)) / 2 cos(2wt) - Q(a, b) sin(2wt): a constant plus a sine."""
    form = von_mises_form if kind == STRESS else _dot
    qa = form(a, a)
    if b is None:
        return math.sqrt(max(qa, 0.0)), 0.0
    qb, qab = form(b, b), form(a, b)
    half = 0.5 * (qa - qb)
    return math.sqrt(max(0.5 * (qa + qb) + math.hypot(half, qab), 0.0)), 0.5 * math.atan2(-qab, half)


@dataclass
class Sample:
    """The share of every shape at one instant (``b`` is None) or at one frequency, where the response
    is a cos(wt) - b sin(wt). ``at`` is the time (s) or the frequency (Hz), ``size`` each share's size."""

    at: float
    a: List[float]
    b: Optional[List[float]] = None
    size: List[float] = field(default_factory=list)
    load: float = 1.0  # the load factor (transient)

    def __post_init__(self) -> None:
        if not self.size:
            self.size = [abs(x) for x in self.a] if self.b is None else [math.hypot(x, y)
                                                                          for x, y in zip(self.a, self.b)]

    def frozen(self, angle: float) -> List[float]:
        """Each shape's share at the angle wt of the cycle."""
        if self.b is None:
            return list(self.a)
        c, s = math.cos(angle), math.sin(angle)
        return [x * c - y * s for x, y in zip(self.a, self.b)]


@dataclass
class Peak:
    value: float = 0.0
    node: Optional[int] = None  # position in Shapes.nodes
    sample: Optional[int] = None
    angle: float = 0.0
    complete: bool = True  # False: the search was stopped before every node that could be higher was visited
    visited: int = 0


class Shapes:
    """The shapes a response is mixed from (the static response, when there is one, then the modes):
    for every node 3 displacements and 6 stresses a shape, kept as flat arrays."""

    def __init__(self, nodes: Sequence[int], disp: Sequence[array], stress: Sequence[array]) -> None:
        self.nodes = list(nodes)
        self.count = len(self.nodes)
        self.data = {MOTION: list(disp), STRESS: list(stress)}
        self.width = {MOTION: 3, STRESS: 6}
        self.norms: Dict[str, List[array]] = {
            MOTION: [array("d", [math.sqrt(x * x + y * y + z * z) for x, y, z in zip(d[0::3], d[1::3], d[2::3])])
                     for d in disp],
            STRESS: [array("d", [math.sqrt(max(0.0, 0.5 * ((a - b) ** 2 + (b - c) ** 2 + (c - a) ** 2)
                                               + 3.0 * (d * d + e * e + f * f)))
                                 for a, b, c, d, e, f in zip(s[0::6], s[1::6], s[2::6], s[3::6], s[4::6], s[5::6])])
                     for s in stress]}
        self.top = {kind: [max(n) if len(n) else 0.0 for n in self.norms[kind]] for kind in (MOTION, STRESS)}
        self._rows: Dict[Tuple[str, int], Tuple[List[List[float]], List[float]]] = {}

    def rows(self, kind: str, node: int) -> Tuple[List[List[float]], List[float]]:
        """A node's components (each a list over the shapes) and its size in each shape."""
        found = self._rows.get((kind, node))
        if found is None:
            w = self.width[kind]
            base = w * node
            found = ([[d[base + k] for d in self.data[kind]] for k in range(w)],
                     [n[node] for n in self.norms[kind]])
            if len(self._rows) < 20000:
                self._rows[(kind, node)] = found
        return found

    def value(self, kind: str, node: int, sample: Sample) -> Tuple[float, float]:
        """The size of the response at a node (see :func:`amplitude`)."""
        comps = self.rows(kind, node)[0]
        a = [sum(map(mul, sample.a, row)) for row in comps]
        if sample.b is None:
            return amplitude(kind, a)
        return amplitude(kind, a, [sum(map(mul, sample.b, row)) for row in comps])

    def bounds(self, kind: str, size: Sequence[float]) -> List[float]:
        """For every node, the most the response can be there when each shape's share is at most ``size``."""
        out = [0.0] * self.count
        for c, norm in zip(size, self.norms[kind]):
            if c > 0.0:
                out = [x + c * y for x, y in zip(out, norm)]
        return out

    def _order(self, bound: Sequence[float]) -> Iterable[int]:
        """Nodes from the highest bound down, sorting them all only when the first few are not enough."""
        first = heapq.nlargest(min(64, self.count), range(self.count), key=bound.__getitem__)
        for i in first:
            yield i
        if len(first) < self.count:
            for i in sorted(range(self.count), key=bound.__getitem__, reverse=True)[len(first):]:
                yield i

    def peak_at(self, kind: str, sample: Sample, among: Optional[Sequence[int]] = None,
                limit: int = 5000) -> Peak:
        """The largest response at one instant or frequency, over all nodes or ``among`` some."""
        best = Peak(sample=None)
        if among is None:
            bound: Any = self.bounds(kind, sample.size)
            order: Iterable[int] = self._order(bound)
        else:
            bound = {i: sum(map(mul, sample.size, self.rows(kind, i)[1])) for i in among}
            order = sorted(among, key=bound.__getitem__, reverse=True)
        for i in order:
            if bound[i] <= best.value:
                break
            if best.visited >= limit:
                best.complete = False
                break
            best.visited += 1
            value, angle = self.value(kind, i, sample)
            if value > best.value:
                best.value, best.node, best.angle = value, i, angle
        return best

    def peak_over(self, kind: str, samples: Sequence[Sample], limit: Optional[int] = None,
                  deadline: Optional[float] = None) -> Peak:
        """The largest response over all nodes and all ``samples``.

        Each node's bound uses every shape's largest share over the samples; a node is evaluated only at
        the samples where its own bound, and the bound of the whole part at that sample, can still beat the
        best found. ``limit`` nodes at most, and none after ``deadline`` (time.monotonic())."""
        best = Peak()
        if not samples:
            return best
        shapes = len(samples[0].size)
        largest = [max(s.size[j] for s in samples) for j in range(shapes)]
        bound = self.bounds(kind, largest)
        tops = self.top[kind]
        cap = [sum(map(mul, s.size, tops)) for s in samples]
        alive = sorted(range(len(samples)), key=cap.__getitem__, reverse=True)
        for i in self._order(bound):
            if bound[i] <= best.value:
                break
            if (limit is not None and best.visited >= limit) or (
                    deadline is not None and time.monotonic() > deadline):
                best.complete = False
                break
            best.visited += 1
            comps, norms = self.rows(kind, i)
            improved = False
            for k in alive:
                s = samples[k]
                if cap[k] <= best.value or sum(map(mul, s.size, norms)) <= best.value:
                    continue
                a = [sum(map(mul, s.a, row)) for row in comps]
                value, angle = amplitude(kind, a) if s.b is None else amplitude(
                    kind, a, [sum(map(mul, s.b, row)) for row in comps])
                if value > best.value:
                    best.value, best.node, best.sample, best.angle = value, i, k, angle
                    improved = True
            if improved:
                alive = [k for k in alive if cap[k] > best.value]
        return best

    def history(self, kind: str, node: int, samples: Sequence[Sample]) -> List[float]:
        return [self.value(kind, node, s)[0] for s in samples]

    def leaders(self, kind: str, each: int) -> List[int]:
        """The ``each`` nodes where every shape is largest: where a response led by that shape peaks."""
        out: List[int] = []
        seen = set()
        for norm in self.norms[kind]:
            for i in heapq.nlargest(each, range(self.count), key=norm.__getitem__):
                if i not in seen:
                    seen.add(i)
                    out.append(i)
        return out

    def mixed(self, kind: str, shares: Sequence[float]) -> Dict[int, Tuple[float, ...]]:
        """The whole field of a mix: {node id: components}."""
        w = self.width[kind]
        cols = []
        for k in range(w):
            acc = [0.0] * self.count
            for c, d in zip(shares, self.data[kind]):
                if c != 0.0:
                    acc = [x + c * y for x, y in zip(acc, d[k::w])]
            cols.append(acc)
        return dict(zip(self.nodes, zip(*cols)))


# ----------------------------------------------------------------------
# the modes' answers to the excitation
# ----------------------------------------------------------------------

@dataclass
class Excitation:
    """What drives the modes. ``omegas`` (rad/s) of the modes, ``forces`` the modal forces of the load at
    full size, ``static`` whether the first shape is the static response to that load, ``velocities`` the
    modes' rates at the start (an impact) and ``reach`` (x, y, z a mode) the modes' participation
    factors: mode shape . the forces of a unit acceleration along each axis."""

    omegas: List[float]
    forces: List[float]
    damping: float = DEFAULT_DAMPING
    static: bool = True
    velocities: Optional[List[float]] = None
    reach: List[List[float]] = field(default_factory=list)
    applied: Sequence[float] = (0.0, 0.0, 0.0)  # the resultant of the load at full size (N)

    def static_shares(self) -> List[float]:
        return [f / (w * w) for f, w in zip(self.forces, self.omegas)]


def modal_forces(modes: Modes, forces: Dict[int, Sequence[float]]) -> List[float]:
    """Each mode's force: its shape times the nodal forces (N; the modes have a generalized mass of 1)."""
    index = {n: i for i, n in enumerate(modes.nodes)}
    picked = [(3 * index[n], f) for n, f in forces.items() if n in index]
    return [sum(d[i] * f[0] + d[i + 1] * f[1] + d[i + 2] * f[2] for i, f in picked) for d in modes.disp]


def participation(modes: Modes, unit: Dict[int, Sequence[float]]) -> List[List[float]]:
    """Each mode's participation factors along x, y and z: its shape times the nodal forces of a unit
    acceleration (``unit``: {node: [w, w, w]} from :func:`fem.body_loads` with the acceleration [1, 1, 1],
    in tonnes). Their squares are the effective modal masses."""
    index = {n: i for i, n in enumerate(modes.nodes)}
    picked = [(3 * index[n], f[0]) for n, f in unit.items() if n in index]
    return [[sum(d[i + k] * w for i, w in picked) for k in range(3)] for d in modes.disp]


def harmonic_sample(frequency_hz: float, ex: Excitation) -> Sample:
    """Every shape's complex share for a sine load of ``frequency_hz``. With the static shape first (share
    1), a mode adds what it does beyond its static share: f (H(w) - 1 / w_i^2)."""
    omega = 2.0 * math.pi * frequency_hz
    a, b = ([1.0], [0.0]) if ex.static else ([], [])
    for w, f in zip(ex.omegas, ex.forces):
        z = f * (transfer(omega, w, ex.damping) - (1.0 / (w * w) if ex.static else 0.0))
        a.append(z.real)
        b.append(z.imag)
    return Sample(frequency_hz, a, b)


def harmonic_reaction(frequency_hz: float, ex: Excitation) -> float:
    """The amplitude (N) of the force the supports take under a sine load: the load itself plus the inertia
    of what the modes move, sum of reach x modal acceleration. The modes left out are taken as not
    accelerating, so with a base acceleration the mass they would move rides along rigidly."""
    omega = 2.0 * math.pi * frequency_hz
    a = [-c for c in ex.applied]
    b = [0.0, 0.0, 0.0]
    for w, f, reach in zip(ex.omegas, ex.forces, ex.reach):
        z = -omega * omega * f * transfer(omega, w, ex.damping)
        for k in range(3):
            a[k] += reach[k] * z.real
            b[k] += reach[k] * z.imag
    return amplitude(MOTION, a, b)[0]


def sweep_frequencies(low: float, high: float, natural: Sequence[float], damping: float,
                      special: Sequence[float] = ()) -> List[float]:
    """The frequencies of a sweep from ``low`` to ``high`` Hz: evenly spread (in ratio when the range is
    wide), densely around each natural frequency in the range (:data:`RESONANCE_OFFSETS`, and the
    frequency just below it where a damped mode moves most), and the ``special`` ones."""
    if not 0.0 < low < high:
        raise ToolError("the frequency range must run from a frequency above 0 Hz to a higher one")
    n = BASE_POINTS
    if high / low > 5.0:
        out = [low * (high / low) ** (k / float(n - 1)) for k in range(n)]
    else:
        out = [low + (high - low) * k / float(n - 1) for k in range(n)]
    out[-1] = high
    for f in natural:
        if low <= f <= high:
            out += [f * (1.0 + damping * k) for k in RESONANCE_OFFSETS]
            if damping < 0.7:
                out.append(f * math.sqrt(1.0 - 2.0 * damping * damping))
    out += list(special)
    kept: List[float] = []
    for f in sorted(x for x in out if low <= x <= high):
        if not kept or f - kept[-1] > 1e-9 * high:
            kept.append(f)
    return kept


@dataclass
class Transient:
    """A transient's instants and what the modes do at them."""

    times: List[float]
    samples: List[Sample]
    sample_time: List[int]  # the instant of each sample (two samples where the load jumps)
    step: float  # the largest step between instants (s)
    reaction: List[float] = field(default_factory=list)  # the force on the supports at each sample (N)


def transient(ex: Excitation, shape: Optional[str], duration: Optional[float], shapes: Shapes,
              max_steps: int = MAX_STEPS, with_reaction: bool = False) -> Transient:
    """Integrate every mode over a pulse (``shape`` and ``duration``), a suddenly applied load (``shape``
    'step') or from the start rates of an impact (``ex.velocities``; ``shape`` None when no load acts),
    and give every shape's share at every instant.

    The time grid follows the fastest and the slowest mode that matter: those that can add at least
    :data:`ACTIVE_SHARE` (and :data:`SLOW_SHARE`) of the largest mode's stress."""
    offset = 1 if ex.static else 0
    tops = shapes.top[STRESS][offset:]
    start = ex.velocities or [0.0] * len(ex.omegas)
    swing = [(abs(f) / (w * w) if shape else 0.0) + abs(v) / w for f, v, w in zip(ex.forces, start, ex.omegas)]
    weight = [r * t for r, t in zip(swing, tops)]
    most = max(weight) if weight else 0.0
    if most <= 0.0:
        raise ToolError("the load does not move any of the computed modes: check its direction and the "
                        "supports, or ask for more modes")
    active = [w for w, x in zip(ex.omegas, weight) if x >= ACTIVE_SHARE * most]
    slow = [w for w, x in zip(ex.omegas, weight) if x >= SLOW_SHARE * most]
    pulsed = shape is not None and shape != "step"
    segments = time_grid(duration if pulsed else None, 2.0 * math.pi / max(active), 2.0 * math.pi / min(slow),
                         max_steps)
    times = grid_times(segments)
    if shape is None:
        left = right = [0.0] * len(times)
    else:
        left, right = pulse_samples(shape, segments)
    histories = [modal_history(w, ex.damping, segments, left, right, f, 0.0, v)
                 for w, f, v in zip(ex.omegas, ex.forces, start)]
    statics = ex.static_shares() if ex.static else []
    out = Transient(times, [], [], max(dt for dt, _n in segments))
    for k, t in enumerate(times):
        for p in ([left[k]] if left[k] == right[k] else [left[k], right[k]]):
            if ex.static:
                shares = [p] + [h[0][k] - p * s for h, s in zip(histories, statics)]
            else:
                shares = [h[0][k] for h in histories]
            out.samples.append(Sample(t, shares, load=p))
            out.sample_time.append(k)
            if with_reaction:
                force = [-p * c for c in ex.applied]
                for (q, v), w, f, r in zip(histories, ex.omegas, ex.forces, ex.reach):
                    acc = f * p - 2.0 * ex.damping * w * v[k] - w * w * q[k]
                    for i in range(3):
                        force[i] += r[i] * acc
                out.reaction.append(math.sqrt(_dot(force, force)))
    return out


# ----------------------------------------------------------------------
# what is reported
# ----------------------------------------------------------------------

def thin(rows: Sequence[Dict[str, Any]], keep: Sequence[int], limit: int) -> List[Dict[str, Any]]:
    """At most ``limit`` of ``rows``, evenly spread, always with the rows ``keep`` (the peaks)."""
    if len(rows) <= limit:
        return list(rows)
    picked = set(k for k in keep if 0 <= k < len(rows))
    spread = max(2, limit - len(picked))
    picked.update(int(round(k * (len(rows) - 1) / float(spread - 1))) for k in range(spread))
    return [rows[k] for k in sorted(picked)]


def csv_text(columns: Sequence[str], rows: Sequence[Dict[str, Any]]) -> str:
    lines = [",".join(columns)]
    for row in rows:
        lines.append(",".join("%.9g" % row[c] if isinstance(row.get(c), float) else str(row.get(c, ""))
                              for c in columns))
    return "\n".join(lines) + "\n"


def modes_cover(top_hz: float, interest_hz: Optional[float]) -> bool:
    """True when the highest computed mode lies :data:`MODE_MARGIN` times above the frequency of interest."""
    return interest_hz is None or top_hz >= MODE_MARGIN * interest_hz


def coverage_warning(top_hz: float, interest_hz: float, modes: int, what: str) -> str:
    return ("The highest computed mode (%g Hz, mode %d) is below %g times %s (%g Hz): modes that were not "
            "computed would respond there, so the result may be too low. Ask for more modes%s."
            % (fem.sig(top_hz), modes, MODE_MARGIN, what, fem.sig(interest_hz),
               " (modes up to %d)" % MAX_MODES if modes < MAX_MODES else ", or a coarser mesh"))


def default_range(natural: Sequence[float]) -> Tuple[float, float]:
    """The range of a sweep when none is given: from :data:`SWEEP_BELOW` x the first natural frequency to
    :data:`SWEEP_ABOVE` x the highest one that the computed modes still cover with :data:`MODE_MARGIN`."""
    top = natural[-1] / MODE_MARGIN
    inside = [f for f in natural if f * SWEEP_ABOVE <= top]
    high = (inside[-1] if inside else natural[0]) * SWEEP_ABOVE
    return SWEEP_BELOW * natural[0], high
