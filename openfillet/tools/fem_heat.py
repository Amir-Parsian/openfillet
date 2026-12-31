"""Heat transfer for analyze_heat, without FreeCAD: how hot does a part get, and how fast.

The part conducts heat between what heats it and what cools it:

* **heat sources**: a power in watts spread evenly over faces (a chip, a heater, friction), or
  generated evenly inside the part (a current, absorbed radiation);
* **convection**: faces cooled (or heated) by air or a liquid at a temperature, with a film
  coefficient in W/(m^2 K);
* **radiation**: faces exchanging heat with surroundings at a temperature, with an emissivity;
* **faces held at a temperature**: a cooled base plate, a boiling liquid.

A **steady** analysis gives the temperatures once nothing changes any more; a **transient** one follows
them over ``duration`` seconds from the starting temperature, in four runs of time steps that double
in length (short steps while the temperatures change fast, long ones later). With supports the steady
analysis also gives the **thermal stress** of the uneven expansion, in the same CalculiX step.

CalculiX solves it on the mesh of analyze_stress (the same 10-node tetrahedra). It spreads fluxes,
films and radiation over the element faces itself, so they are given per boundary triangle as
(element, face) pairs (:attr:`fem.Mesh.tri_elem`).

Units for CalculiX with mm, N, s and tonnes: power in mW (N mm / s), so a conductivity in W/(m K) keeps
its number, a film coefficient in W/(m^2 K) is divided by 1000, a specific heat in J/(kg K) is
multiplied by 1e6, and the Stefan-Boltzmann constant is 5.67e-11 mW/(mm^2 K^4).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence, Tuple

from . import fem
from .registry import ToolError

STEFAN_BOLTZMANN = 5.670374419e-8  # W/(m^2 K^4)
ABSOLUTE_ZERO = -273.15  # degrees C
W_TO_MW = 1000.0
M2_TO_MM2 = 1.0e6
J_KG_K_TO_MM2_S2_K = 1.0e6
DEFAULT_TEMPERATURE = 20.0  # degrees C: the starting temperature and the surroundings, when none is given

TRANSIENT_STAGES = 4  # runs of time steps, each twice as long as the one before
STAGE_INCREMENTS = 12  # time steps per run
MAX_STORED_VALUES = 3.0e6  # nodal temperatures to write and read back for a transient (nodes x times)
HISTORY_ROWS = 16  # at most this many times in the result's history
STEADY_SHARE = 0.01  # a transient has settled when what is still to come is below this share of the change so far


@dataclass
class HeatSource:
    """``power`` W spread evenly over ``faces``."""

    faces: List[int]
    power: float

    def describe(self) -> str:
        return "%g W into %s" % (self.power, _names(self.faces))


@dataclass
class Convection:
    """Faces cooled by a fluid at ``ambient`` degrees C with a film coefficient in W/(m^2 K)."""

    faces: List[int]
    coefficient: float
    ambient: float

    def describe(self) -> str:
        return "convection %g W/(m^2 K) to %g °C on %s" % (self.coefficient, self.ambient, _names(self.faces))


@dataclass
class Radiation:
    """Faces radiating to surroundings at ``ambient`` degrees C with an emissivity (0 to 1)."""

    faces: List[int]
    emissivity: float
    ambient: float

    def describe(self) -> str:
        return "radiation (emissivity %g) to %g °C on %s" % (self.emissivity, self.ambient, _names(self.faces))


@dataclass
class HeldTemperature:
    faces: List[int]
    temperature: float

    def describe(self) -> str:
        return "%s held at %g °C" % (_names(self.faces), self.temperature)


def _names(faces: Sequence[int], limit: int = 8) -> str:
    names = ["Face%d" % f for f in faces]
    if len(names) > limit:
        return ", ".join(names[:limit]) + " and %d more" % (len(names) - limit)
    return ", ".join(names)


@dataclass(frozen=True)
class ThermalMaterial:
    name: str
    conductivity: float  # W/(m K)
    density_kg_m3: Optional[float] = None
    specific_heat: Optional[float] = None  # J/(kg K)


@dataclass
class HeatCase:
    """Everything that heats and cools the part."""

    sources: List[HeatSource]
    convections: List[Convection]
    radiations: List[Radiation]
    held: List[HeldTemperature]
    body_power: float = 0.0  # W generated evenly inside the part
    initial: float = DEFAULT_TEMPERATURE  # degrees C at the start (and the stress-free temperature)
    duration: Optional[float] = None  # seconds; None: steady state

    @property
    def transient(self) -> bool:
        return self.duration is not None

    def check(self, stress: bool = False) -> None:
        """Refuse cases that have no answer, with what to give instead. ``stress``: the thermal stress is
        wanted too, so a part at one temperature all over is still an answer."""
        heated = bool(self.sources) or self.body_power != 0
        anchored = bool(self.convections or self.radiations or self.held)
        if not heated and not anchored:
            raise ToolError("nothing heats or cools the part: give heat (W on faces), heat_generation_w, "
                            "convection, radiation or temperatures (faces held at a temperature)")
        if not self.transient and not anchored:
            raise ToolError("the heat has nowhere to go, so the part would get hotter without end: give "
                            "convection (faces cooled by air or a liquid), radiation or temperatures (faces held "
                            "at a temperature), or duration_s to follow the warming over time")
        if not self.transient and not heated and not stress and len({h.temperature for h in self.held}
                                                     | {c.ambient for c in self.convections}
                                                     | {r.ambient for r in self.radiations}) < 2:
            raise ToolError("everything is at one temperature and nothing heats the part: it stays at that "
                            "temperature. Give a heat source, or two different temperatures")
        if self.transient and not self.duration > 0:  # type: ignore[operator]
            raise ToolError("duration_s must be positive")

    def describe(self) -> List[str]:
        out = [s.describe() for s in self.sources]
        if self.body_power:
            out.append("%g W generated inside the part" % self.body_power)
        return out + [x.describe() for x in list(self.held) + list(self.convections) + list(self.radiations)]


# ----------------------------------------------------------------------
# the solver input
# ----------------------------------------------------------------------

def stage_times(duration: float) -> List[float]:
    """The lengths of a transient's runs of time steps: each twice the one before, ``duration`` in all."""
    unit = duration / float(2 ** TRANSIENT_STAGES - 1)
    return [unit * 2 ** k for k in range(TRANSIENT_STAGES)]


def output_frequency(nodes: int) -> int:
    """Write every n-th time step of a transient, so that the result file stays readable in a few
    seconds for large meshes. n divides the steps of a run, so the written times stay evenly spaced."""
    steps = TRANSIENT_STAGES * STAGE_INCREMENTS
    need = nodes * steps / MAX_STORED_VALUES
    for n in range(1, STAGE_INCREMENTS + 1):
        if STAGE_INCREMENTS % n == 0 and n >= need:
            return n
    return STAGE_INCREMENTS


def _face_lines(mesh: fem.Mesh, faces: Sequence[int], label: str, values: str) -> List[str]:
    """One line per boundary triangle of the faces: element, face label (S, F or R and the face
    number), values."""
    out = []
    for i in mesh.face_tris(faces):
        elem, side = mesh.tri_elem[i]
        if elem:
            out.append("%d,%s%d,%s" % (elem, label, side, values))
    if not out:
        raise ToolError("the mesh has no elements on %s" % _names(faces))
    return out


def volume(mesh: fem.Mesh) -> float:
    return sum(fem.tet_volume(mesh, t) for t in mesh.tets)


def heat_deck(mesh: fem.Mesh, material: ThermalMaterial, case: HeatCase,
              elastic: Optional[fem.ElasticMaterial] = None,
              supports: Optional[Sequence[fem.Support]] = None) -> str:
    """The CalculiX input for a heat transfer analysis: steady, transient (``case.duration``), or steady
    with the thermal stress (``elastic`` and ``supports``)."""
    from . import fem_more

    stress = elastic is not None and bool(supports)
    if stress and case.transient:
        raise ToolError("thermal stress is given for the steady state; leave out the supports or duration_s")
    f = fem._fmt
    out: List[str] = ["** written by OpenFillet (analyze_heat); units mm, N, s, t, K; power in mW",
                      "*NODE, NSET=Nall"]
    for nid in mesh.used_nodes():
        p = mesh.nodes[nid]
        out.append("%d,%s,%s,%s" % (nid, f(p[0]), f(p[1]), f(p[2])))
    out.append("*ELEMENT, TYPE=C3D10, ELSET=Eall")
    for i, t in enumerate(mesh.tets, 1):
        out.append("%d,%s" % (i, ",".join(str(n) for n in t)))
    held_sets: List[Tuple[str, float, List[int]]] = []
    taken: set = set()
    for i, h in enumerate(case.held, 1):
        ns = [n for n in mesh.face_nodes(h.faces) if n not in taken]
        taken.update(ns)
        if ns:
            held_sets.append(("NT%d" % i, h.temperature, ns))
            fem._nset(out, "NT%d" % i, ns)
    sets: List[Tuple[str, int, float, List[int]]] = []
    equations: List[Any] = []
    if stress:
        held_dofs: Dict[int, set] = {}
        plain = [s for s in supports or [] if s.normal is None]
        sets = fem.support_sets(mesh, plain, held_dofs)
        for name, _dof, _value, ns in sets:
            fem._nset(out, name, ns)
        fem._nset(out, "Nfixed", sorted({n for _nm, _d, _v, ns in sets for n in ns}))
        for sup in supports or []:
            if sup.normal is not None:
                equations += fem_more.plane_equations(mesh.face_nodes(sup.faces), sup.normal, held_dofs)
        out += fem_more.equation_lines(equations)
    out += ["*MATERIAL, NAME=MAT", "*CONDUCTIVITY", f(material.conductivity)]
    if case.transient:
        if not material.density_kg_m3 or not material.specific_heat:
            raise ToolError("a transient heat analysis needs the material's density and specific heat")
        out += ["*DENSITY", f(material.density_kg_m3 * fem.KG_M3_TO_T_MM3),
                "*SPECIFIC HEAT", f(material.specific_heat * J_KG_K_TO_MM2_S2_K)]
    if stress:
        if not elastic.expansion_per_k:  # type: ignore[union-attr]
            raise ToolError("thermal stress needs the material's thermal expansion")
        out += ["*ELASTIC", "%s,%s" % (f(elastic.youngs_modulus_mpa), f(elastic.poisson_ratio)),  # type: ignore
                "*EXPANSION, ZERO=%s" % f(case.initial), f(elastic.expansion_per_k)]  # type: ignore[union-attr]
    out += ["*SOLID SECTION, ELSET=Eall, MATERIAL=MAT",
            "*PHYSICAL CONSTANTS, ABSOLUTE ZERO=%s, STEFAN BOLTZMANN=%s" % (
                f(ABSOLUTE_ZERO), f(STEFAN_BOLTZMANN * W_TO_MW / M2_TO_MM2)),
            "*INITIAL CONDITIONS, TYPE=TEMPERATURE", "Nall,%s" % f(case.initial)]

    loads: List[str] = ["*BOUNDARY"]
    for name, t, _ns in held_sets:
        loads.append("%s,11,11,%s" % (name, f(t)))
    for name, dof, value, _ns in sets:
        loads.append("%s,%d,%d,%s" % (name, dof, dof, "0." if value == 0 else f(value)))
    if len(loads) == 1:
        loads = []
    flux: List[str] = []
    for src in case.sources:
        area = fem.face_area(mesh, src.faces)
        if area <= 0:
            raise ToolError("the heated faces have no area")
        flux += _face_lines(mesh, src.faces, "S", f(src.power * W_TO_MW / area))
    if case.body_power:
        flux.append("Eall,BF,%s" % f(case.body_power * W_TO_MW / volume(mesh)))
    if flux:
        loads += ["*DFLUX"] + flux
    film: List[str] = []
    for c in case.convections:
        film += _face_lines(mesh, c.faces, "F", "%s,%s" % (f(c.ambient), f(c.coefficient * W_TO_MW / M2_TO_MM2)))
    if film:
        loads += ["*FILM"] + film
    radiate: List[str] = []
    for r in case.radiations:
        radiate += _face_lines(mesh, r.faces, "R", "%s,%s" % (f(r.ambient), f(r.emissivity)))
    if radiate:
        loads += ["*RADIATE"] + radiate

    every = output_frequency(len(mesh.used_nodes())) if case.transient else 1
    results = ["*NODE FILE%s" % (", FREQUENCY=%d" % every if case.transient else ""),
               "NT,U" if stress else "NT"]
    if stress:
        results += ["*EL FILE", "S"]
    for name, _t, _ns in held_sets:
        results += ["*NODE PRINT, NSET=%s, TOTALS=ONLY%s" % (name, ", FREQUENCY=%d" % every if case.transient else ""),
                    "RFL"]
    if stress:
        results += ["*NODE PRINT, NSET=Nfixed, TOTALS=ONLY", "RF"]

    if not case.transient:
        kind = "*COUPLED TEMPERATURE-DISPLACEMENT, STEADY STATE" if stress else "*HEAT TRANSFER, STEADY STATE"
        out += ["*STEP, INC=1000", kind, "1.,1."] + loads + results + ["*END STEP"]
        return "\n".join(out) + "\n"
    for k, length in enumerate(stage_times(case.duration or 0.0)):
        # the loads stay from one step to the next; fixed steps (DIRECT), each solved to convergence
        out += ["*STEP, INC=%d" % (STAGE_INCREMENTS * 20), "*HEAT TRANSFER, DIRECT",
                "%s,%s" % (f(length / STAGE_INCREMENTS), f(length))]
        out += (loads if k == 0 else []) + results + ["*END STEP"]
    return "\n".join(out) + "\n"


# ----------------------------------------------------------------------
# results
# ----------------------------------------------------------------------

def read_heat_totals(text: str) -> Dict[str, List[Tuple[float, float]]]:
    """The total heat flows printed in a ``.dat`` file (``*NODE PRINT`` with RFL and TOTALS=ONLY), by node
    set (upper case): [(time, mW)] in the order written. Positive flows into the part."""
    lines = text.splitlines()
    out: Dict[str, List[Tuple[float, float]]] = {}
    for k, line in enumerate(lines):
        low = line.lower().split()
        if low[:3] != ["total", "heat", "generation"] or "set" not in low or "time" not in low:
            continue
        try:
            name = low[low.index("set") + 1].upper()
            time = float(low[low.index("time") + 1])
        except (ValueError, IndexError):
            continue
        for nxt in lines[k + 1:k + 4]:
            vals = nxt.split()
            if vals:
                try:
                    out.setdefault(name, []).append((time, float(vals[0])))
                except ValueError:
                    pass
                break
    return out


def held_names(case: "HeatCase") -> List[str]:
    """The node set of each face group held at a temperature, as heat_deck names them."""
    return ["NT%d" % i for i in range(1, len(case.held) + 1)]


def face_weights(mesh: fem.Mesh, faces: Sequence[int]) -> Tuple[Dict[int, float], float]:
    """(each node's weight in the integral of a nodal value over the faces, their area in mm^2): on a
    6-node triangle the integral of a quadratic field is a third of the area times the sum of its
    mid-side values."""
    weights: Dict[int, float] = {}
    area = 0.0
    for i in mesh.face_tris(faces):
        t = mesh.tris[i]
        a, _n = fem.tri_area_normal(mesh, t)
        area += a
        for n in t[3:]:
            weights[n] = weights.get(n, 0.0) + a / 3.0
    return weights, area


def face_integral(mesh: fem.Mesh, faces: Sequence[int], values: Dict[int, float]) -> Tuple[float, float]:
    """(the integral of a nodal value over the faces, their area in mm^2)."""
    weights, area = face_weights(mesh, faces)
    return weighted(weights, values), area


def volume_weights(mesh: fem.Mesh) -> Dict[int, float]:
    """Each node's weight in the part's mean of a nodal value: over a 10-node tetrahedron a quadratic field
    integrates to its volume times (a fifth of each mid-side value less a twentieth of each corner value)."""
    weights: Dict[int, float] = {}
    total = 0.0
    for t in mesh.tets:
        v = fem.tet_volume(mesh, t)
        total += v
        for n in t[:4]:
            weights[n] = weights.get(n, 0.0) - 0.05 * v
        for n in t[4:]:
            weights[n] = weights.get(n, 0.0) + 0.2 * v
    return {n: w / total for n, w in weights.items()} if total > 0 else {}


def weighted(weights: Dict[int, float], values: Dict[int, float]) -> float:
    return sum(w * values.get(n, 0.0) for n, w in weights.items())


def volume_mean(mesh: fem.Mesh, temps: Dict[int, float]) -> float:
    """The part's mean temperature."""
    return weighted(volume_weights(mesh), temps)


def flows(mesh: fem.Mesh, case: HeatCase, temps: Dict[int, float],
          held_mw: Sequence[Optional[float]] = ()) -> Dict[str, Any]:
    """The heat flowing in and out, in W: the sources, each convection and radiation (from the surface
    temperatures) and each group of faces held at a temperature (``held_mw``: the heat the solver says
    they feed into the part, in mW, in the order of ``case.held``)."""
    sources = sum(s.power for s in case.sources) + case.body_power
    rows: List[Dict[str, Any]] = []
    out_total = max(0.0, -sources)
    in_total = max(0.0, sources)
    for what, watts_out in boundary_flows(mesh, case, temps, held_mw):
        rows.append({"through": what, "out_w": fem.sig(watts_out)})
        if watts_out >= 0:
            out_total += watts_out
        else:
            in_total -= watts_out
    out: Dict[str, Any] = {"sources_w": fem.sig(sources), "in_w": fem.sig(in_total), "out_w": fem.sig(out_total)}
    if rows:
        out["by_boundary"] = rows
    return out


def boundary_flows(mesh: fem.Mesh, case: HeatCase, temps: Dict[int, float],
                   held_mw: Sequence[Optional[float]] = ()) -> List[Tuple[str, float]]:
    """(what, W leaving the part through it) for each convection, radiation and held group of faces."""
    rows: List[Tuple[str, float]] = []
    for c in case.convections:
        integral, area = face_integral(mesh, c.faces, temps)
        rows.append((c.describe(), c.coefficient * (integral - c.ambient * area) / M2_TO_MM2))
    fourth: Dict[int, float] = {}
    if case.radiations:
        fourth = {n: (t - ABSOLUTE_ZERO) ** 4 for n, t in temps.items()}
    for r in case.radiations:
        integral, area = face_integral(mesh, r.faces, fourth)
        rows.append((r.describe(), r.emissivity * STEFAN_BOLTZMANN
                     * (integral - (r.ambient - ABSOLUTE_ZERO) ** 4 * area) / M2_TO_MM2))
    for h, mw in zip(case.held, held_mw):
        if mw is not None:
            rows.append((h.describe(), -mw / W_TO_MW))  # the solver gives the heat a held face feeds in
    return rows


BALANCE_TOLERANCE = 0.02  # heat in and out of a steady result agree this closely, or the result says so


def balanced(flow: Dict[str, Any]) -> bool:
    """Whether a steady result's heat in and out agree."""
    top = max(abs(flow.get("in_w") or 0.0), abs(flow.get("out_w") or 0.0))
    return top <= 0 or abs((flow.get("in_w") or 0.0) - (flow.get("out_w") or 0.0)) <= BALANCE_TOLERANCE * top


def extremes(mesh: fem.Mesh, temps: Dict[int, float], size: float, diagonal: float) -> Dict[str, Any]:
    """The hottest and coldest places and the mean temperature."""
    faces_of = fem.node_faces(mesh)
    grid = fem.NodeGrid({nid: mesh.nodes[nid] for nid in faces_of}, max(size, diagonal / 200.0))
    used = [n for n in mesh.used_nodes() if n in temps]
    if not used:
        raise ToolError("CalculiX wrote no temperatures")
    hot = max(used, key=lambda n: temps[n])
    cold = min(used, key=lambda n: temps[n])
    return {"max_c": _deg(temps[hot]), "max_at": fem._where(mesh, hot, faces_of, grid),
            "min_c": _deg(temps[cold]), "min_at": fem._where(mesh, cold, faces_of, grid),
            "mean_c": _deg(volume_mean(mesh, temps))}


def _deg(t: float) -> float:
    return round(float(t), 2)


def face_rows(mesh: fem.Mesh, temps: Dict[int, float], faces: Sequence[int]) -> List[Dict[str, Any]]:
    """The mean, lowest and highest temperature on each of the given faces."""
    rows = []
    for face in faces:
        nodes = [n for n in mesh.face_nodes([face]) if n in temps]
        if not nodes:
            rows.append({"face": "Face%d" % face, "note": "no mesh nodes on this face"})
            continue
        integral, area = face_integral(mesh, [face], temps)
        rows.append({"face": "Face%d" % face, "mean_c": _deg(integral / area) if area > 0 else None,
                     "min_c": _deg(min(temps[n] for n in nodes)), "max_c": _deg(max(temps[n] for n in nodes))})
    return rows


def history(mesh: fem.Mesh, case: HeatCase, blocks: Sequence[Tuple[str, float, Dict[int, List[float]]]],
            faces: Sequence[int] = ()) -> List[Dict[str, Any]]:
    """A transient's temperatures at every time written: the lowest, highest and mean of the part (and the
    mean of each report face), the start included."""
    used = mesh.used_nodes()
    start: Dict[str, Any] = {"time_s": 0.0, "min_c": _deg(case.initial), "max_c": _deg(case.initial),
                             "mean_c": _deg(case.initial)}
    for face in faces:
        start["Face%d_mean_c" % face] = _deg(case.initial)
    rows = [start]
    mean = volume_weights(mesh)
    per_face = [(face,) + face_weights(mesh, [face]) for face in faces]
    for name, time, data in blocks:
        if name != "NDTEMP":
            continue
        temps = {n: data[n][0] for n in used if n in data and data[n]}
        if not temps:
            continue
        row: Dict[str, Any] = {"time_s": fem.sig(time), "min_c": _deg(min(temps.values())),
                               "max_c": _deg(max(temps.values())), "mean_c": _deg(weighted(mean, temps))}
        for face, weights, area in per_face:
            if area > 0:
                row["Face%d_mean_c" % face] = _deg(weighted(weights, temps) / area)
        rows.append(row)
    return rows


def thin(rows: Sequence[Dict[str, Any]], limit: int = HISTORY_ROWS) -> List[Dict[str, Any]]:
    """At most ``limit`` of a history's rows, evenly picked, with the first and the last."""
    if len(rows) <= limit:
        return list(rows)
    keep = sorted({int(round(k * (len(rows) - 1) / float(limit - 1))) for k in range(limit)})
    return [rows[i] for i in keep]


def settling(rows: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """How far a transient is from its steady state, from its last three times (evenly spaced): the rate
    of change of the mean temperature, and - where the change dies out steadily, as heat flow does - how
    much is still to come and the temperature it is heading for."""
    if len(rows) < 4:
        return {}
    a, b, c = rows[-3], rows[-2], rows[-1]
    dt1, dt2 = b["time_s"] - a["time_s"], c["time_s"] - b["time_s"]
    if dt2 <= 0 or dt1 <= 0:
        return {}
    d1, d2 = b["mean_c"] - a["mean_c"], c["mean_c"] - b["mean_c"]
    span = max(abs(c[k] - rows[0][k]) for k in ("min_c", "max_c", "mean_c"))
    out: Dict[str, Any] = {"rate_c_per_s": fem.sig(d2 / dt2, 3)}
    if span <= 0 or abs(d2) <= STEADY_SHARE * span * 0.01:
        out["steady"] = True  # no longer changing (to the precision of the temperatures)
        return out
    out["steady"] = False
    even = abs(dt1 - dt2) <= 0.01 * dt2
    ratio = d2 / d1 if d1 else 0.0
    if even and 0.0 < ratio < 0.98:
        left = d2 * ratio / (1.0 - ratio)
        out["still_to_come_c"] = fem.sig(left, 2)
        out["heading_for_mean_c"] = _deg(c["mean_c"] + left)
        out["steady"] = bool(abs(left) <= STEADY_SHARE * span)
    return out


def time_to_reach(rows: Sequence[Dict[str, Any]], target: float, key: str = "max_c") -> Optional[float]:
    """When ``key`` first reaches ``target`` degrees C (interpolated between the history's times), or None."""
    for a, b in zip(rows, rows[1:]):
        lo, hi = a.get(key), b.get(key)
        if lo is None or hi is None:
            continue
        if lo == target:
            return float(a["time_s"])
        if (lo - target) * (hi - target) <= 0 and lo != hi:
            return float(a["time_s"] + (b["time_s"] - a["time_s"]) * (target - lo) / (hi - lo))
    return None


def target_report(rows: Sequence[Dict[str, Any]], target: float) -> Dict[str, Any]:
    """When the part passes ``target`` degrees C: its hottest point, its mean and its coldest point."""
    out: Dict[str, Any] = {"temperature_c": target}
    end = rows[-1]
    for key, name in (("max_c", "hottest_point_s"), ("mean_c", "mean_s"), ("min_c", "coldest_point_s")):
        t = time_to_reach(rows, target, key)
        if t is not None:
            out[name] = fem.sig(t, 3)
    warming = end["mean_c"] >= rows[0]["mean_c"]
    first, last = ("hottest_point_s", "coldest_point_s") if warming else ("coldest_point_s", "hottest_point_s")
    if last in out:
        out["verdict"] = "the whole part has %s %g °C after %g s" % (
            "reached" if warming else "cooled to", target, out[last])
    elif first in out:
        out["verdict"] = "the %s point passes %g °C after %g s; the rest has not within %g s" % (
            "hottest" if warming else "coldest", target, out[first], end["time_s"])
    else:
        out["verdict"] = "%g °C is not reached within %g s (the part is at %g to %g °C then)" % (
            target, end["time_s"], end["min_c"], end["max_c"])
    return out


def summary_line(label: str, out: Dict[str, Any]) -> str:
    t = out["temperature"]
    where = ", ".join(t["max_at"].get("faces") or t["max_at"].get("nearest_faces") or [])
    if out.get("duration_s"):
        text = "%s after %g s: %g to %g °C (mean %g °C), hottest%s" % (
            label, out["duration_s"], t["min_c"], t["max_c"], t["mean_c"], " at %s" % where if where else "")
        state = out.get("settling") or {}
        if state.get("steady"):
            text += "; it has reached its steady state"
        elif "heading_for_mean_c" in state:
            text += "; still changing (mean heading for about %g °C)" % state["heading_for_mean_c"]
        elif "rate_c_per_s" in state:
            text += "; still changing by %g °C/s" % state["rate_c_per_s"]
        reach = out.get("target")
        if reach:
            text += "; %s" % reach["verdict"]
    else:
        text = "%s in steady state: %g to %g °C (mean %g °C), hottest%s" % (
            label, t["min_c"], t["max_c"], t["mean_c"], " at %s" % where if where else "")
        flow = out.get("heat_flow") or {}
        if flow.get("in_w"):
            text += "; %g W in, %g W out" % (flow["in_w"], flow["out_w"])
    stress = out.get("stress")
    if stress:
        text += ". Thermal stress up to %g MPa" % stress["max_von_mises_mpa"]
        sf = (out.get("safety") or {}).get("safety_factor")
        if sf is not None:
            text += " (safety factor %g)" % sf
    return text + "."
