"""Heat transfer analysis (FEA) without FreeCAD: boundary conditions, solver input, results.

``analyze_heat`` (:mod:`openfillet.tools.heat_tools`) meshes the part exactly as ``analyze_stress``
does (:mod:`openfillet.tools.fem`: Gmsh, 10-node tetrahedra, one physical surface per CAD face) and
solves the temperature field with CalculiX. What is specific to heat is here, in plain Python:

1. **Boundary conditions** (:class:`HeatCase`): faces held at a temperature, heat entering or leaving
   through faces (a total power in W or a flux in W/m^2), convection to a fluid (film coefficient and
   fluid temperature), radiation to the surroundings (emissivity and their temperature) and heat
   generated inside the part. Faces with none of these are insulated.
2. **Solver input** (:func:`heat_deck`): a CalculiX ``*HEAT TRANSFER`` step, steady state or transient
   (implicit, with automatic time increments and results at evenly spaced times). Surface loads are
   element-face loads (``*DFLUX``, ``*FILM``, ``*RADIATE``), which CalculiX integrates over the curved
   faces; :class:`Boundary` finds each boundary triangle's element face and integrates the same way
   (3 Gauss points on the 6-node triangle), so a power given in W is applied exactly.
3. **Results**: nodal temperatures per time (:func:`temperature_blocks`), the heat through every
   boundary condition with an energy balance (:func:`heat_flows`), and what the model reports
   (:func:`field_summary`, :func:`history`, :func:`crossings`).

Units in the solver input: mm, s, tonne and temperatures in degrees C, so power is in mW. A
conductivity in W/(m K) is the same number in mW/(mm K); a flux of 1 W/m^2 is 1e-3 mW/mm^2, a film
coefficient of 1 W/(m^2 K) is 1e-3 mW/(mm^2 K) and a specific heat of 1 J/(kg K) is 1e6 mJ/(t K).
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

from . import fem
from .fem_more import FaceTemperature, temperature_sets
from .registry import ToolError

ABSOLUTE_ZERO = -273.15  # degrees C
STEFAN_BOLTZMANN = 5.670374419e-11  # mW/(mm^2 K^4): 5.670374419e-8 W/(m^2 K^4)
W_M2 = 1e-3  # 1 W/m^2 (and 1 W/(m^2 K)) in mW/mm^2 (and mW/(mm^2 K))
J_KG_K = 1e6  # 1 J/(kg K) in mJ/(t K)

# A transient step: CalculiX chooses the time increments between these bounds. Starting at a 2000th of
# the duration and growing by at most 10 % per increment follows the fast change right after the start
# and takes about 75 increments in all, within about 1 % of the exact cooling of a lumped body.
TIME_POINTS = 20  # results are kept at this many evenly spaced times
FIRST_INCREMENT = 2000.0  # duration / this
LARGEST_INCREMENT = 40.0  # duration / this
INCREMENT_GROWTH = 1.1
MAX_INCREMENTS = 100000
BALANCE_TOLERANCE = 0.01  # heat in and out of a steady result may differ by this share

Flux = Callable[[float], float]


# ----------------------------------------------------------------------
# what is asked
# ----------------------------------------------------------------------

def faces_text(faces: Sequence[int], others: bool = False) -> str:
    """'Face1, Face2', shortened for long lists; 'the other 12 faces' for the 'others' shorthand."""
    if others:
        return "the other %d faces" % len(faces) if len(faces) != 1 else "the other face (Face%d)" % faces[0]
    names = ["Face%d" % f for f in faces]
    if len(names) > 8:
        return "%d faces (%s and %d more)" % (len(names), ", ".join(names[:6]), len(names) - 6)
    return ", ".join(names)


@dataclass(frozen=True)
class ThermalMaterial:
    name: str
    conductivity_w_m_k: float
    density_kg_m3: Optional[float] = None
    specific_heat_j_kg_k: Optional[float] = None

    def diffusivity_mm2_s(self) -> Optional[float]:
        if not self.density_kg_m3 or not self.specific_heat_j_kg_k:
            return None
        return self.conductivity_w_m_k / (self.density_kg_m3 * self.specific_heat_j_kg_k) * 1e6


@dataclass
class HeatLoad:
    """Heat through faces: a total ``power_w`` shared evenly over them, or a ``flux_w_m2``. Positive
    enters the part."""

    faces: List[int]
    power_w: Optional[float] = None
    flux_w_m2: Optional[float] = None
    others: bool = False

    def describe(self) -> str:
        where = faces_text(self.faces, self.others)
        if self.power_w is not None:
            return "%g W %s %s" % (abs(self.power_w), "into" if self.power_w >= 0 else "out of", where)
        return "%g W/m² %s %s" % (abs(self.flux_w_m2 or 0.0), "into" if (self.flux_w_m2 or 0.0) >= 0 else "out of", where)


@dataclass
class Convection:
    faces: List[int]
    coefficient_w_m2_k: float
    ambient_c: float
    others: bool = False

    def describe(self) -> str:
        return "convection %g W/(m²·K) to %g °C on %s" % (self.coefficient_w_m2_k, self.ambient_c,
                                                         faces_text(self.faces, self.others))


@dataclass
class Radiation:
    faces: List[int]
    emissivity: float
    ambient_c: float
    others: bool = False

    def describe(self) -> str:
        return "radiation (emissivity %g) to %g °C on %s" % (self.emissivity, self.ambient_c,
                                                            faces_text(self.faces, self.others))


@dataclass
class HeatCase:
    """Everything that heats or cools the part."""

    temperatures: List[FaceTemperature] = field(default_factory=list)
    loads: List[HeatLoad] = field(default_factory=list)
    convection: List[Convection] = field(default_factory=list)
    radiation: List[Radiation] = field(default_factory=list)
    internal_heat_w: float = 0.0

    def faces(self) -> List[int]:
        out: List[int] = []
        for item in list(self.temperatures) + list(self.loads) + list(self.convection) + list(self.radiation):
            out += [f for f in item.faces if f not in out]
        return out

    def sink_temperatures(self) -> List[float]:
        """The temperatures heat can leave to (or come from): fixed faces and the surroundings."""
        return ([t.temperature for t in self.temperatures] + [c.ambient_c for c in self.convection]
                + [r.ambient_c for r in self.radiation])

    def heat_input_w(self) -> float:
        """The power given outright (heat loads and internal heat), W; fluxes need the mesh."""
        return sum(ld.power_w or 0.0 for ld in self.loads) + self.internal_heat_w

    def describe(self) -> List[str]:
        out = ["temperature: " + t.describe() for t in self.temperatures]
        out += [ld.describe() for ld in self.loads]
        if self.internal_heat_w:
            out.append("%g W generated inside the part" % self.internal_heat_w)
        return out + [c.describe() for c in self.convection] + [r.describe() for r in self.radiation]

    def to_json(self) -> Dict[str, Any]:
        """A plain form that :func:`case_from_json` reads back (kept with the stored result, so
        analyze_stress can solve the same temperatures for the thermal stress)."""
        return {
            "temperatures": [{"faces": t.faces, "temperature": t.temperature} for t in self.temperatures],
            "loads": [{"faces": ld.faces, "power_w": ld.power_w, "flux_w_m2": ld.flux_w_m2, "others": ld.others}
                      for ld in self.loads],
            "convection": [{"faces": c.faces, "coefficient_w_m2_k": c.coefficient_w_m2_k, "ambient_c": c.ambient_c,
                            "others": c.others} for c in self.convection],
            "radiation": [{"faces": r.faces, "emissivity": r.emissivity, "ambient_c": r.ambient_c,
                           "others": r.others} for r in self.radiation],
            "internal_heat_w": self.internal_heat_w,
        }


def case_from_json(data: Dict[str, Any]) -> HeatCase:
    try:
        return HeatCase(
            [FaceTemperature([int(f) for f in t["faces"]], float(t["temperature"]))
             for t in data.get("temperatures") or []],
            [HeatLoad([int(f) for f in ld["faces"]], ld.get("power_w"), ld.get("flux_w_m2"), bool(ld.get("others")))
             for ld in data.get("loads") or []],
            [Convection([int(f) for f in c["faces"]], float(c["coefficient_w_m2_k"]), float(c["ambient_c"]),
                        bool(c.get("others"))) for c in data.get("convection") or []],
            [Radiation([int(f) for f in r["faces"]], float(r["emissivity"]), float(r["ambient_c"]),
                       bool(r.get("others"))) for r in data.get("radiation") or []],
            float(data.get("internal_heat_w") or 0.0))
    except (KeyError, TypeError, ValueError):
        raise ToolError("the stored heat analysis cannot be read; run analyze_heat again")


def check_case(case: HeatCase, transient: bool, initial_c: Optional[float] = None) -> None:
    """Refuse cases that cannot be solved or that ask for nothing, with what to give instead."""
    fixed = {f for t in case.temperatures for f in t.faces}
    for what, items in (("a heat load", case.loads), ("convection", case.convection),
                        ("radiation", case.radiation)):
        seen: set = set()
        for item in items:
            both = sorted(fixed & set(item.faces))
            if both:
                raise ToolError("Face%d is held at a temperature and also has %s: a face held at a temperature "
                                "takes whatever heat that needs, so give one or the other" % (both[0], what))
            twice = sorted(seen & set(item.faces))
            if twice:
                raise ToolError("Face%d has %s twice; give each face once" % (twice[0], what))
            seen.update(item.faces)
    sinks = case.sink_temperatures()
    driven = bool(case.internal_heat_w) or any((ld.power_w or ld.flux_w_m2) for ld in case.loads)
    if not transient:
        if not sinks:
            raise ToolError("a steady state needs somewhere for the heat to go: hold a face at a temperature "
                            "(temperatures), or give convection or radiation to the surroundings. Without one "
                            "the part heats up for ever: analysis='transient' with a duration shows how fast")
        if not driven and max(sinks) - min(sinks) < 1e-9:
            raise ToolError("nothing heats or cools the part: everything is at %g °C. Give a heat load (heat, "
                            "internal_heat) or a second temperature" % sinks[0])
        return
    start = fem.REFERENCE_TEMPERATURE if initial_c is None else initial_c
    if not driven and all(abs(t - start) < 1e-9 for t in sinks):
        raise ToolError("nothing heats or cools the part: it starts at %g °C and so are its surroundings. Give "
                        "initial_temperature (a hot part cooling down), a heat load, or another temperature"
                        % start)


@dataclass
class Coupled:
    """A heat case solved in the same step as the stress (``thermal`` of :func:`fem.ccx_input`), for the
    thermal stress of its temperatures."""

    boundary: "Boundary"
    case: HeatCase
    conductivity_w_m_k: float


@dataclass(frozen=True)
class Transient:
    duration_s: float
    initial_c: float
    points: int = TIME_POINTS

    def times(self) -> List[float]:
        return [self.duration_s * (k + 1) / self.points for k in range(self.points)]


# ----------------------------------------------------------------------
# the boundary: element faces and integration
# ----------------------------------------------------------------------

def _shape(xi: float, eta: float) -> Tuple[Tuple[float, ...], Tuple[float, ...], Tuple[float, ...]]:
    """Shape functions of the 6-node triangle (corners, then the mid-sides of 1-2, 2-3, 3-1) and their
    derivatives along the two natural coordinates."""
    l1, l2, l3 = 1.0 - xi - eta, xi, eta
    n = (l1 * (2 * l1 - 1), l2 * (2 * l2 - 1), l3 * (2 * l3 - 1), 4 * l1 * l2, 4 * l2 * l3, 4 * l3 * l1)
    dxi = (1 - 4 * l1, 4 * l2 - 1, 0.0, 4 * (l1 - l2), 4 * l3, -4 * l3)
    deta = (1 - 4 * l1, 0.0, 4 * l3 - 1, -4 * l2, 4 * l2, 4 * (l1 - l3))
    return n, dxi, deta


# The 3-point rule CalculiX uses on the faces of 10-node tetrahedra (weight 1/6 each).
_GAUSS = tuple(_shape(xi, eta) for xi, eta in ((1 / 6.0, 1 / 6.0), (2 / 3.0, 1 / 6.0), (1 / 6.0, 2 / 3.0)))
GAUSS_N = tuple(g[0] for g in _GAUSS)


def tri_weights(nodes: Dict[int, fem.Vec], tri: Sequence[int]) -> Tuple[float, ...]:
    """The area each of the three Gauss points of a (curved) 6-node triangle stands for, mm^2."""
    p = [nodes[n] for n in tri]
    out = []
    for _n, dxi, deta in _GAUSS:
        ax = ay = az = bx = by = bz = 0.0
        for i in range(6):
            x, y, z = p[i]
            d, e = dxi[i], deta[i]
            ax += d * x
            ay += d * y
            az += d * z
            bx += e * x
            by += e * y
            bz += e * z
        cx, cy, cz = ay * bz - az * by, az * bx - ax * bz, ax * by - ay * bx
        out.append(math.sqrt(cx * cx + cy * cy + cz * cz) / 6.0)
    return tuple(out)


class Boundary:
    """The mesh boundary prepared for heat loads: the triangles of each CAD face, the element face
    each one is (for CalculiX's face loads) and its Gauss weights (for areas and heat totals)."""

    def __init__(self, mesh: fem.Mesh) -> None:
        self.mesh = mesh
        self.by_face: Dict[int, List[int]] = {}
        for i, f in enumerate(mesh.tri_face):
            self.by_face.setdefault(f, []).append(i)
        self._weights: Dict[int, Tuple[float, ...]] = {}
        self._owner: Optional[Dict[Tuple[int, ...], Tuple[int, int]]] = None

    def tris(self, faces: Iterable[int]) -> List[int]:
        out: List[int] = []
        for f in faces:
            out += self.by_face.get(f, [])
        return out

    def weights(self, ti: int) -> Tuple[float, ...]:
        w = self._weights.get(ti)
        if w is None:
            w = self._weights[ti] = tri_weights(self.mesh.nodes, self.mesh.tris[ti])
        return w

    def element_face(self, ti: int) -> Tuple[int, int]:
        """(element number, face number 1-4 of that element) of a boundary triangle, as CalculiX counts."""
        if self._owner is None:
            wanted = {tuple(sorted(t[:3])) for t in self.mesh.tris}
            owner: Dict[Tuple[int, ...], Tuple[int, int]] = {}
            for ei, t in enumerate(self.mesh.tets, 1):
                for fi, (a, b, c) in enumerate(fem._TET_FACES, 1):
                    key = tuple(sorted((t[a], t[b], t[c])))
                    if key in wanted:
                        owner[key] = (ei, fi)
            self._owner = owner
        hit = self._owner.get(tuple(sorted(self.mesh.tris[ti][:3])))
        if hit is None:
            raise ToolError("the mesh has a surface triangle without a volume element behind it; mesh again "
                            "(another mesh fineness), and check the part with check_geometry")
        return hit

    def area(self, faces: Iterable[int]) -> float:
        """Area of the faces as the solver integrates it (curved faces included), mm^2."""
        return sum(sum(self.weights(ti)) for ti in self.tris(faces))

    def nodal_heat(self, faces: Iterable[int], temps: Optional[Dict[int, float]], flux: Flux) -> Dict[int, float]:
        """The heat each node of the faces receives (mW) from a flux (mW/mm^2 into the part) that may
        depend on the surface temperature: the consistent load vector, integrated like the solver."""
        out: Dict[int, float] = {}
        tris = self.mesh.tris
        for ti in self.tris(faces):
            tri = tris[ti]
            w = self.weights(ti)
            tn = [temps[n] for n in tri] if temps is not None else None
            for g in range(3):
                shape = GAUSS_N[g]
                tg = sum(shape[i] * tn[i] for i in range(6)) if tn is not None else 0.0
                q = flux(tg) * w[g]
                for i in range(6):
                    out[tri[i]] = out.get(tri[i], 0.0) + q * shape[i]
        return out

    def nodal_area(self, faces: Iterable[int]) -> Dict[int, float]:
        """Each node's share of the faces' area: sum(share x T) / area is the mean temperature."""
        return self.nodal_heat(faces, None, lambda _t: 1.0)


def nodal_volume(mesh: fem.Mesh) -> Dict[int, float]:
    """Each node's share of the volume (a 10-node tetrahedron's corners carry -1/20 of it each, its
    mid-side nodes 1/5): sum(share x T) / volume is the mean temperature of the part."""
    out: Dict[int, float] = {}
    for t in mesh.tets:
        v = fem.tet_volume(mesh, t)
        for k, node in enumerate(t):
            out[node] = out.get(node, 0.0) + v * (-0.05 if k < 4 else 0.2)
    return out


def load_flux(boundary: Boundary, load: HeatLoad) -> float:
    """A heat load's flux in mW/mm^2 (a power is shared evenly over its faces)."""
    if load.power_w is not None:
        area = boundary.area(load.faces)
        if area <= 0:
            raise ToolError("the mesh has no area on %s" % faces_text(load.faces))
        return load.power_w * 1000.0 / area
    return (load.flux_w_m2 or 0.0) * W_M2


def radiation_flux(emissivity: float, ambient_c: float) -> Flux:
    t4 = (ambient_c - ABSOLUTE_ZERO) ** 4
    return lambda t: emissivity * STEFAN_BOLTZMANN * (t4 - (t - ABSOLUTE_ZERO) ** 4)


# ----------------------------------------------------------------------
# solver input
# ----------------------------------------------------------------------

def constants_lines(case: HeatCase) -> List[str]:
    if not case.radiation:
        return []
    return ["*PHYSICAL CONSTANTS, ABSOLUTE ZERO=%s, STEFAN BOLTZMANN=%s" % (fem._fmt(ABSOLUTE_ZERO),
                                                                          fem._fmt(STEFAN_BOLTZMANN))]


def load_lines(boundary: Boundary, case: HeatCase) -> List[str]:
    """The heat loads of a step: fluxes, internal heat, convection and radiation (not the fixed
    temperatures, which go with the step's *BOUNDARY)."""
    fmt = fem._fmt
    out: List[str] = []
    rows = []
    for load in case.loads:
        q = load_flux(boundary, load)
        if q:
            rows += ["%d,S%d,%s" % (boundary.element_face(ti) + (fmt(q),)) for ti in boundary.tris(load.faces)]
    if rows:
        out += ["*DFLUX"] + rows
    if case.internal_heat_w:
        out.append("*CFLUX")
        for node, q in sorted(internal_heat(boundary.mesh, case.internal_heat_w).items()):
            if q:
                out.append("%d,11,%s" % (node, fmt(q)))
    rows = []
    for conv in case.convection:
        tail = "%s,%s" % (fmt(conv.ambient_c), fmt(conv.coefficient_w_m2_k * W_M2))
        rows += ["%d,F%d,%s" % (boundary.element_face(ti) + (tail,)) for ti in boundary.tris(conv.faces)]
    if rows:
        out += ["*FILM"] + rows
    rows = []
    for rad in case.radiation:
        tail = "%s,%s" % (fmt(rad.ambient_c), fmt(rad.emissivity))
        rows += ["%d,R%d,%s" % (boundary.element_face(ti) + (tail,)) for ti in boundary.tris(rad.faces)]
    if rows:
        out += ["*RADIATE"] + rows
    return out


def internal_heat(mesh: fem.Mesh, power_w: float) -> Dict[int, float]:
    """Nodal heat (mW) of a power generated evenly in the volume."""
    shares = nodal_volume(mesh)
    volume = sum(shares.values())
    if volume <= 0:
        raise ToolError("the mesh has no volume")
    scale = power_w * 1000.0 / volume
    return {n: s * scale for n, s in shares.items()}


def heat_deck(mesh: fem.Mesh, boundary: Boundary, material: ThermalMaterial, case: HeatCase,
              transient: Optional[Transient] = None, start_c: float = fem.REFERENCE_TEMPERATURE,
              direct: bool = False) -> str:
    """A CalculiX input deck for the temperature field: steady state, or with ``transient`` the
    temperatures over time from a uniform initial temperature. ``start_c`` is where a steady solution
    starts iterating (it matters only with radiation). ``direct`` uses CalculiX's direct equation
    solver instead of its iterative one (slower on large meshes; the fallback)."""
    fmt = fem._fmt
    out: List[str] = ["** written by OpenFillet (analyze_heat); units mm, s, t, mW, degrees C", "*NODE, NSET=Nall"]
    nodes = mesh.nodes
    for nid in mesh.used_nodes():
        p = nodes[nid]
        out.append("%d,%s,%s,%s" % (nid, fmt(p[0]), fmt(p[1]), fmt(p[2])))
    out.append("*ELEMENT, TYPE=C3D10, ELSET=Eall")
    for i, t in enumerate(mesh.tets, 1):
        out.append("%d,%s" % (i, ",".join(str(n) for n in t)))
    sets = temperature_sets(mesh.face_nodes, case.temperatures)
    for name, _t, ns in sets:
        fem._nset(out, name, ns)
    out += constants_lines(case)
    out += ["*MATERIAL, NAME=MAT", "*CONDUCTIVITY", fmt(material.conductivity_w_m_k)]
    if transient is not None:
        if not material.density_kg_m3 or not material.specific_heat_j_kg_k:
            raise ToolError("a transient heat analysis needs the material's density and specific heat")
        out += ["*DENSITY", fmt(material.density_kg_m3 * fem.KG_M3_TO_T_MM3),
                "*SPECIFIC HEAT", fmt(material.specific_heat_j_kg_k * J_KG_K)]
    out += ["*SOLID SECTION, ELSET=Eall, MATERIAL=MAT", "*INITIAL CONDITIONS, TYPE=TEMPERATURE",
            "Nall,%s" % fmt(transient.initial_c if transient is not None else start_c)]
    solver = "" if direct else ", SOLVER=ITERATIVE CHOLESKY"
    if transient is not None:
        times = transient.times()
        out.append("*TIME POINTS, NAME=TP")
        for k in range(0, len(times), 8):
            out.append(",".join(fmt(t) for t in times[k:k + 8]))
        first = transient.duration_s / FIRST_INCREMENT
        out += ["*STEP, INC=%d" % MAX_INCREMENTS,
                "*CONTROLS, PARAMETERS=TIME INCREMENTATION", ",,,,,,,,,", ",,,,,,%s," % fmt(INCREMENT_GROWTH),
                "*HEAT TRANSFER" + solver,
                "%s,%s,%s,%s" % (fmt(first), fmt(transient.duration_s), fmt(first / 1000.0),
                                 fmt(transient.duration_s / LARGEST_INCREMENT))]
    else:
        out += ["*STEP, INC=1000", "*HEAT TRANSFER, STEADY STATE" + solver]
    if sets:
        out.append("*BOUNDARY")
        for name, t, _ns in sets:
            out.append("%s,11,11,%s" % (name, fmt(t)))
    out += load_lines(boundary, case)
    if transient is not None:
        out += ["*NODE FILE, TIME POINTS=TP", "NT"]
    else:
        out += ["*NODE FILE", "NT", "*EL FILE", "HFL"]
    for name, _t, _ns in sets:
        out += ["*NODE PRINT, NSET=%s, TOTALS=ONLY" % name, "RFL"]
    out.append("*END STEP")
    return "\n".join(out) + "\n"


def check_output(output: str) -> None:
    """Raise a ToolError the model can act on when CalculiX reports an error in a heat analysis."""
    low = output.lower()
    if "singular" in low or "zero pivot" in low or "too small pivot" in low:
        raise fem.ProgramError("the solver found no unique temperature (singular matrix): the heat has "
                               "nowhere to go. Hold a face at a temperature, or give convection or radiation")
    if "increment size smaller than minimum" in low or "too many cutbacks" in low \
            or "best solution and residuals are in the frd file" in low:
        raise fem.ProgramError("the heat solution did not converge. Check the inputs for values far out of "
                               "range (a flux in W/m², a coefficient in W/(m²·K), temperatures in °C); with "
                               "radiation and a large heat load the part may have no steady temperature within "
                               "reach, so try analysis='transient'")
    errors = [ln.strip() for ln in output.splitlines() if "*ERROR" in ln.upper()]
    if errors:
        raise fem.ProgramError("CalculiX reported: %s" % "; ".join(errors[:3])[:600])
    if "job finished" not in low:
        tail = "\n".join(output.strip().splitlines()[-6:])
        raise fem.ProgramError("CalculiX did not finish: %s" % tail[-800:])


# ----------------------------------------------------------------------
# results
# ----------------------------------------------------------------------

def temperature_blocks(blocks: Sequence[Tuple[str, float, Dict[int, List[float]]]]) -> List[Tuple[float, Dict[int, float]]]:
    """(time, {node: temperature in degrees C}) of every temperature block of a ``.frd`` file."""
    return [(value, {n: v[0] for n, v in data.items() if v}) for name, value, data in blocks if name == "NDTEMP"]


def flux_magnitudes(blocks: Sequence[Tuple[str, float, Dict[int, List[float]]]]) -> Dict[int, float]:
    """The size of the heat flux at each node, W/m^2 (the last flux block)."""
    for name, _value, data in reversed(list(blocks)):
        if name == "FLUX":
            return {n: fem.norm(v[:3]) / W_M2 for n, v in data.items() if len(v) >= 3}
    return {}


_TOTAL = re.compile(r"total heat generation for set (\S+) and time\s+(\S+)")


def read_heat_totals(text: str) -> Dict[str, float]:
    """The heat CalculiX reports entering through each fixed-temperature node set (mW), from the
    ``.dat`` file; the last value of each set (the end of the step)."""
    out: Dict[str, float] = {}
    lines = text.splitlines()
    for i, line in enumerate(lines):
        m = _TOTAL.search(line)
        if not m:
            continue
        for nxt in lines[i + 1:i + 4]:
            parts = nxt.split()
            if parts:
                try:
                    out[m.group(1).upper()] = float(parts[0])
                except ValueError:
                    pass
                break
    return out


def _surface(boundary: Boundary, faces: Sequence[int], temps: Dict[int, float]) -> Dict[str, float]:
    """Mean (by area), highest and lowest temperature of faces."""
    shares = boundary.nodal_area(faces)
    area = sum(shares.values())
    vals = [temps[n] for n in shares if n in temps]
    if area <= 0 or not vals:
        return {}
    return {"mean_c": round(sum(s * temps[n] for n, s in shares.items() if n in temps) / area, 2),
            "max_c": round(max(vals), 2), "min_c": round(min(vals), 2)}


def heat_flows(boundary: Boundary, case: HeatCase, temps: Dict[int, float],
               totals: Optional[Dict[str, float]]) -> Tuple[List[Dict[str, Any]], Optional[Dict[str, Any]]]:
    """The heat through every boundary condition (W, positive into the part) with the temperature of
    its faces, and the balance of heat in and out.

    Fluxes, convection and radiation are integrated here from the temperatures. The heat through faces
    held at a temperature is the solver's reaction (``totals``, from :func:`read_heat_totals`), which
    leaves out what other loads put directly on the same nodes (the edge a held face shares with a
    heated one), so that is added. Without ``totals`` (a transient step) those rows have no heat and
    there is no balance."""
    mesh = boundary.mesh
    sets = temperature_sets(mesh.face_nodes, case.temperatures)
    held: Dict[int, int] = {n: i for i, (_name, _t, ns) in enumerate(sets) for n in ns}
    direct = [0.0] * len(sets)  # heat other loads put on each fixed set's own nodes
    free = 0.0  # and on all other nodes
    rows: List[Dict[str, Any]] = []
    later: List[Dict[str, Any]] = []

    def account(nodal: Dict[int, float]) -> float:
        nonlocal free
        total = 0.0
        for n, q in nodal.items():
            total += q
            i = held.get(n)
            if i is None:
                free += q
            else:
                direct[i] += q
        return total

    for load in case.loads:
        q = load_flux(boundary, load)
        row = {"boundary": load.describe(), "heat_w": fem.sig(account(boundary.nodal_heat(load.faces, None, lambda _t: q)) / 1000.0)}
        row.update(_surface(boundary, load.faces, temps))
        later.append(row)
    if case.internal_heat_w:
        later.append({"boundary": "generated inside the part",
                      "heat_w": fem.sig(account(internal_heat(mesh, case.internal_heat_w)) / 1000.0)})
    for conv in case.convection:
        h, ambient = conv.coefficient_w_m2_k * W_M2, conv.ambient_c
        row = {"boundary": conv.describe(),
               "heat_w": fem.sig(account(boundary.nodal_heat(conv.faces, temps, lambda t: h * (ambient - t))) / 1000.0)}
        row.update(_surface(boundary, conv.faces, temps))
        later.append(row)
    for rad in case.radiation:
        row = {"boundary": rad.describe(),
               "heat_w": fem.sig(account(boundary.nodal_heat(rad.faces, temps,
                                                             radiation_flux(rad.emissivity, rad.ambient_c))) / 1000.0)}
        row.update(_surface(boundary, rad.faces, temps))
        later.append(row)
    reaction = 0.0
    known = totals is not None
    for i, (name, _t, _ns) in enumerate(sets):
        ft = case.temperatures[int(name[2:]) - 1]
        row: Dict[str, Any] = {"boundary": "held: " + ft.describe()}
        value = (totals or {}).get(name.upper())
        if value is None:
            known = False
        else:
            reaction += value
            row["heat_w"] = fem.sig((value - direct[i]) / 1000.0)
        rows.append(row)
    rows += later
    if not known:
        return rows, None
    residual = reaction + free  # zero when the solver's temperatures balance the loads
    flows = [r["heat_w"] for r in rows if "heat_w" in r]
    heat_in = sum(q for q in flows if q > 0)
    heat_out = -sum(q for q in flows if q < 0)
    scale = max(heat_in, heat_out) * 1000.0
    balance = {"heat_in_w": fem.sig(heat_in), "heat_out_w": fem.sig(heat_out),
               "ok": bool(scale <= 0 or abs(residual) <= BALANCE_TOLERANCE * scale)}
    return rows, balance


def field_summary(mesh: fem.Mesh, temps: Dict[int, float], shares: Dict[int, float], size: float) -> Dict[str, Any]:
    """Highest and lowest temperature with where they are, and the mean over the volume."""
    used = [n for n in mesh.used_nodes() if n in temps]
    if not used:
        raise ToolError("CalculiX wrote no temperatures")
    hot = max(used, key=lambda n: temps[n])
    cold = min(used, key=lambda n: temps[n])
    faces_of = fem.node_faces(mesh)
    grid: Optional[fem.NodeGrid] = None
    if hot not in faces_of or cold not in faces_of:
        grid = fem.NodeGrid({n: mesh.nodes[n] for n in faces_of}, size)
    out: Dict[str, Any] = {"max_c": round(temps[hot], 2), "min_c": round(temps[cold], 2),
                           "mean_c": round(mean_temperature(temps, shares), 2)}
    out["max_at"] = fem._where(mesh, hot, faces_of, grid)
    out["min_at"] = fem._where(mesh, cold, faces_of, grid)
    return out


def mean_temperature(temps: Dict[int, float], shares: Dict[int, float]) -> float:
    volume = sum(shares.values())
    return sum(s * temps[n] for n, s in shares.items() if n in temps) / volume if volume > 0 else 0.0


def resistance(case: HeatCase, rows: Sequence[Dict[str, Any]], max_c: float) -> Optional[Dict[str, Any]]:
    """The thermal resistance from the hottest point to the surroundings, K/W, when that is one
    number: heat is only put in, and everything it can leave to is at one temperature."""
    sinks = case.sink_temperatures()
    flows = [r["heat_w"] for r in rows if "heat_w" in r]
    power = sum(q for q in flows if q > 0)
    if not sinks or max(sinks) - min(sinks) > 1e-9 or power <= 0 or max_c <= sinks[0]:
        return None
    if case.internal_heat_w < 0 or any((ld.power_w or ld.flux_w_m2 or 0.0) < 0 for ld in case.loads):
        return None
    return {"k_per_w": fem.sig((max_c - sinks[0]) / power), "rise_k": round(max_c - sinks[0], 2),
            "power_w": fem.sig(power), "to_c": sinks[0]}


def history(steps: Sequence[Tuple[float, Dict[int, float]]], shares: Dict[int, float], initial_c: float,
            face_shares: Optional[Dict[int, float]] = None) -> List[Dict[str, float]]:
    """One row per kept time, from the start: highest, lowest and mean temperature of the part, and
    the mean of the reported faces."""
    rows: List[Dict[str, float]] = [{"time_s": 0.0, "max_c": round(initial_c, 2), "min_c": round(initial_c, 2),
                                     "mean_c": round(initial_c, 2)}]
    area = sum(face_shares.values()) if face_shares else 0.0
    if area > 0:
        rows[0]["faces_mean_c"] = round(initial_c, 2)
    for time, temps in steps:
        vals = [temps[n] for n in shares if n in temps]
        if not vals:
            continue
        row = {"time_s": fem.sig(time, 5), "max_c": round(max(vals), 2), "min_c": round(min(vals), 2),
               "mean_c": round(mean_temperature(temps, shares), 2)}
        if area > 0 and face_shares:
            row["faces_mean_c"] = round(sum(s * temps[n] for n, s in face_shares.items() if n in temps) / area, 2)
        rows.append(row)
    return rows


def crossings(rows: Sequence[Dict[str, float]], target_c: float) -> Dict[str, Any]:
    """When the highest, the mean and the lowest temperature of the part first reach ``target_c``
    (seconds, between the kept times by a straight line; None when they do not within the duration)."""
    out: Dict[str, Any] = {"temperature_c": target_c}
    keys = [("max_c", "hottest_point_s"), ("mean_c", "mean_s"), ("min_c", "coldest_point_s")]
    if rows and "faces_mean_c" in rows[0]:
        keys.append(("faces_mean_c", "faces_mean_s"))
    for key, name in keys:
        out[name] = None
        for a, b in zip(rows, rows[1:]):
            va, vb = a[key] - target_c, b[key] - target_c
            if va == 0:
                out[name] = a["time_s"]
                break
            if va * vb < 0 or vb == 0:
                out[name] = fem.sig(a["time_s"] + (b["time_s"] - a["time_s"]) * va / (va - vb), 4)
                break
    return out


def stored_energy_j(material: ThermalMaterial, volume_mm3: float, mean_c: float, initial_c: float) -> float:
    """Heat the part has taken up since the start (negative: given off), J. ``volume_mm3`` is the
    part's own volume: a coarse mesh's straight-sided elements hold a little less on curved parts."""
    return ((material.density_kg_m3 or 0.0) * volume_mm3 * 1e-9 * (material.specific_heat_j_kg_k or 0.0)
            * (mean_c - initial_c))
