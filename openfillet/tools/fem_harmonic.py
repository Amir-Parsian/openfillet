"""Forced vibration for analyze_stress (analysis='harmonic'), without FreeCAD: how far a part moves and how
high its stress gets when its loads swing back and forth at a frequency.

The steady response to loads that vary as a sine is put together from the part's mode shapes (modal
superposition). CalculiX scales every mode shape so that its modal mass is 1; the load then drives mode
i with the modal force f_i = shape_i . F, and the mode answers with

    q_i = f_i / (w_i^2 - w^2 + 2 j z w_i w)        w = 2 pi x frequency, z = damping ratio

Only the lowest modes are computed, so the rest is taken from a static analysis of the same loads (the
mode acceleration method): response = static + sum of shape_i x f_i x (H_i(w) - 1 / w_i^2). Far below the
first natural frequency this is the static result; at a natural frequency the damping alone limits it
(about 1 / (2 z) times the mode's static share).

The response is a swinging motion with a phase: the part at one instant and a quarter period later
together describe the whole cycle. Each node's displacement and von Mises stress are given as the largest
value over the cycle (the amplitude); the fields themselves, for the principal stresses and the plot, are
those at the instant of the largest response.
"""

from __future__ import annotations

import cmath
import math
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence, Tuple

from . import fem
from .registry import ToolError

DEFAULT_DAMPING = 0.02  # damping ratio: bolted metal structures are around 1 to 3 %
DEFAULT_MODES = 10

Field = Dict[int, List[float]]


def modal_forces(shapes: Sequence[Field], forces: Dict[int, List[float]]) -> List[float]:
    """Each mode's share of the load: shape . F."""
    out = []
    for shape in shapes:
        total = 0.0
        for node, f in forces.items():
            u = shape.get(node)
            if u:
                total += u[0] * f[0] + u[1] * f[1] + u[2] * f[2]
        out.append(total)
    return out


def transfer(frequency_hz: float, natural_hz: float, damping: float) -> complex:
    """A mode's answer per unit modal force (its modal mass is 1)."""
    w, wi = 2.0 * math.pi * frequency_hz, 2.0 * math.pi * natural_hz
    return 1.0 / complex(wi * wi - w * w, 2.0 * damping * wi * w)


def coefficients(frequency_hz: float, natural_hz: Sequence[float], forces: Sequence[float],
                 damping: float) -> List[complex]:
    """What each mode adds to the static result at this frequency: f_i (H_i - 1 / w_i^2)."""
    out = []
    for hz, f in zip(natural_hz, forces):
        wi = 2.0 * math.pi * hz
        out.append(f * (transfer(frequency_hz, hz, damping) - 1.0 / (wi * wi)))
    return out


def _dot(a: Field, b: Field) -> float:
    total = 0.0
    for node, u in a.items():
        v = b.get(node)
        if v:
            total += u[0] * v[0] + u[1] * v[1] + u[2] * v[2]
    return total


def phase_of_largest(static: Field, shapes: Sequence[Field], coeffs: Sequence[complex]) -> float:
    """The phase angle at which the swinging response is largest: half the angle of the sum of the squared
    complex displacements, static + sum of c_i shape_i (the modes are taken as at right angles to each
    other, as they are with the mass between them)."""
    total = complex(_dot(static, static), 0.0)
    for shape, c in zip(shapes, coeffs):
        total += 2.0 * c * _dot(static, shape) + c * c * _dot(shape, shape)
    return 0.5 * cmath.phase(total) if abs(total) > 0 else 0.0


def combine(static: Field, modal: Sequence[Field], share: float, weights: Sequence[float]) -> Field:
    """share x static + the sum of weight_i x modal_i, node by node."""
    out: Field = {}
    for node, values in static.items():
        out[node] = [share * v for v in values]
    for field, w in zip(modal, weights):
        if w == 0.0:
            continue
        for node, values in field.items():
            acc = out.get(node)
            if acc is None:
                continue
            for k in range(min(len(acc), len(values))):
                acc[k] += w * values[k]
    return out


def _mises_product(a: Sequence[float], b: Sequence[float]) -> float:
    """The von Mises stress as a product of two stress states: _mises_product(s, s) is von Mises squared."""
    return (a[0] * b[0] + a[1] * b[1] + a[2] * b[2]
            - 0.5 * (a[0] * b[1] + a[1] * b[0] + a[1] * b[2] + a[2] * b[1] + a[2] * b[0] + a[0] * b[2])
            + 3.0 * (a[3] * b[3] + a[4] * b[4] + a[5] * b[5]))


def _largest(a: float, b: float, c: float) -> float:
    """The largest value over a cycle of sqrt(a cos^2 + b sin^2 + 2 c sin cos): a and b are the squares
    at two instants a quarter period apart, c their product."""
    return math.sqrt(max(0.5 * (a + b) + math.hypot(0.5 * (a - b), c), 0.0))


def stress_amplitude(now: Field, later: Field) -> Dict[int, float]:
    """Each node's largest von Mises stress over the cycle, from the stresses at two instants a quarter
    period apart."""
    out = {}
    for node, s in now.items():
        q = later.get(node)
        out[node] = fem.von_mises(s) if q is None else _largest(
            _mises_product(s, s), _mises_product(q, q), _mises_product(s, q))
    return out


def displacement_amplitude(now: Field, later: Field) -> Dict[int, float]:
    """Each node's largest displacement over the cycle (the long half-axis of the ellipse it moves on)."""
    out = {}
    for node, u in now.items():
        q = later.get(node)
        if q is None:
            out[node] = fem.norm(u[:3])
        else:
            out[node] = _largest(sum(c * c for c in u[:3]), sum(c * c for c in q[:3]),
                                 sum(u[k] * q[k] for k in range(3)))
    return out


@dataclass
class Response:
    frequency_hz: float
    displacement: Field  # at the instant of the largest response
    stress: Field
    amplitude: Dict[int, float]  # each node's displacement amplitude over the whole cycle, mm
    von_mises: Dict[int, float]  # each node's von Mises stress amplitude over the whole cycle, MPa
    phase_deg: float  # how far the response lags the load

    def flipped(self) -> "Response":
        """Half a period later: everything the other way."""
        return Response(self.frequency_hz, {n: [-c for c in u] for n, u in self.displacement.items()},
                        {n: [-c for c in v] for n, v in self.stress.items()}, self.amplitude, self.von_mises,
                        self.phase_deg)


def respond(static_disp: Field, static_stress: Field, shapes: Sequence[Field], stresses: Sequence[Field],
            natural_hz: Sequence[float], forces: Dict[int, List[float]], frequency_hz: float,
            damping: float, whole_cycle: bool = True) -> Response:
    """The steady response at ``frequency_hz`` to loads swinging with the size of ``forces``. Without
    ``whole_cycle`` the amplitudes are those at the instant of the largest response only (quicker, and the
    same when the part swings in step, as it does at a resonance)."""
    if not shapes or len(shapes) != len(natural_hz):
        raise ToolError("CalculiX wrote no mode shapes for the forced vibration")
    if len(stresses) != len(shapes):
        raise ToolError("CalculiX wrote no modal stresses for the forced vibration")
    coeffs = coefficients(frequency_hz, natural_hz, modal_forces(shapes, forces), damping)
    theta = phase_of_largest(static_disp, shapes, coeffs)
    # the response is the real part of (field x e^jwt), with the load largest at wt = 0; a damped part lags
    # the load by 0 to 180 degrees, which says which of the two instants half a period apart it is
    lag = (-theta) % math.pi
    turn = cmath.exp(1j * lag)
    now = [(c * turn).real for c in coeffs]
    disp = combine(static_disp, shapes, turn.real, now)
    stress = combine(static_stress, stresses, turn.real, now)
    if whole_cycle:
        later = [(c * turn).imag for c in coeffs]
        amplitude = displacement_amplitude(disp, combine(static_disp, shapes, turn.imag, later))
        mises = stress_amplitude(stress, combine(static_stress, stresses, turn.imag, later))
    else:
        amplitude = {n: fem.norm(u[:3]) for n, u in disp.items()}
        mises = {n: fem.von_mises(v) for n, v in stress.items()}
    return Response(frequency_hz, disp, stress, amplitude, mises, math.degrees(lag))


def worse_half(resp: Response, parts: Sequence[Tuple[float, Optional[float], Optional[Sequence[int]]]]) -> Response:
    """For brittle materials the direction counts (they break in tension): of the two halves of the cycle,
    the one nearer to fracture. ``parts``: (tensile strength, compressive strength, nodes or None for
    all) for each brittle part."""
    from . import fem_checks

    def used(sign: float) -> float:
        top = 0.0
        for tensile, compressive, nodes in parts:
            for n in (resp.stress if nodes is None else nodes):
                v = resp.stress.get(n)
                if v is not None:
                    p = fem.principal_stresses([sign * c for c in v])
                    top = max(top, fem_checks.brittle_utilisation(p, tensile, compressive))
        return top

    return resp.flipped() if parts and used(-1.0) > used(1.0) else resp


def nearest_mode(natural_hz: Sequence[float], frequency_hz: float) -> int:
    """The index of the natural frequency closest to the excitation (as a ratio)."""
    return min(range(len(natural_hz)), key=lambda i: abs(math.log(max(natural_hz[i], 1e-9) / frequency_hz)))


def summary(resp: Response, static_disp: Field, static_stress: Field, natural_hz: Sequence[float],
            damping: float, peak_stress: float, resonance: Optional[Tuple[int, float, float]] = None) -> Dict[str, Any]:
    """The forced-vibration part of the result. ``resonance``: (mode index, the largest displacement and
    stress if the excitation sat exactly on that natural frequency)."""
    static_u = max((fem.norm(u[:3]) for u in static_disp.values()), default=0.0)
    static_s = max((fem.von_mises(s) for s in static_stress.values()), default=0.0)
    top = max(resp.amplitude.values(), default=0.0)
    out: Dict[str, Any] = {
        "excitation_hz": fem.sig(resp.frequency_hz), "damping_ratio": damping,
        "natural_frequencies_hz": [fem.sig(f) for f in natural_hz],
        "displacement_amplitude_mm": fem.sig(top),
        "stress_amplitude_mpa": fem.sig(peak_stress),
        "static": {"max_displacement_mm": fem.sig(static_u), "max_von_mises_mpa": fem.sig(static_s)},
        "amplification": fem.sig(top / static_u, 3) if static_u > 0 else None,
        "phase_lag_deg": round(resp.phase_deg, 1),
    }
    i = nearest_mode(natural_hz, resp.frequency_hz)
    ratio = resp.frequency_hz / natural_hz[i]
    out["nearest_mode"] = {"mode": i + 1, "frequency_hz": fem.sig(natural_hz[i]), "ratio": fem.sig(ratio, 3)}
    if resonance is not None:
        mode, disp, stress = resonance
        out["at_resonance"] = {"mode": mode + 1, "frequency_hz": fem.sig(natural_hz[mode]),
                               "displacement_amplitude_mm": fem.sig(disp), "stress_amplitude_mpa": fem.sig(stress),
                               "amplification": fem.sig(disp / static_u, 3) if static_u > 0 else None}
    notes = ["amplitudes of a steady sine vibration: the stress swings between plus and minus this value (a "
             "fully reversed cycle, stress ratio -1, on top of any steady load), so check fatigue with it",
             "the damping ratio decides the response near a natural frequency and is only known roughly (about "
             "0.01 to 0.03 for bolted metal parts, less for welded or one-piece parts, more for plastics and "
             "rubber mounts)"]
    if resp.frequency_hz > 0.8 * max(natural_hz):
        notes.append("the excitation is near or above the highest mode computed (%g Hz): ask for more modes"
                     % fem.sig(max(natural_hz)))
    out["notes"] = notes
    return out


def summary_line(label: str, out: Dict[str, Any]) -> str:
    h = out["harmonic"]
    s, sf = out["stress"], out["safety"]
    where = ", ".join(s.get("faces") or s.get("nearest_faces") or [])
    text = "%s shaken at %g Hz (damping ratio %g): stress amplitude %g MPa%s, displacement amplitude %g mm" % (
        label, h["excitation_hz"], h["damping_ratio"], s["max_von_mises_mpa"],
        " at %s" % where if where else "", h["displacement_amplitude_mm"])
    if h.get("amplification") is not None:
        text += ", %g times the static values" % h["amplification"]
    if sf.get("safety_factor") is not None:
        text += ", safety factor %g against %s" % (
            sf["safety_factor"], "yield" if "yield_strength_mpa" in sf else "fracture")
    near = h["nearest_mode"]
    text += ". Nearest natural frequency: mode %d at %g Hz (excitation at %g %% of it)" % (
        near["mode"], near["frequency_hz"], near["ratio"] * 100.0)
    res = h.get("at_resonance")
    if res:
        text += "; exactly at that resonance the stress amplitude would be %g MPa" % res["stress_amplitude_mpa"]
    return text + "."
