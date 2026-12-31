"""Heat transfer analysis without FreeCAD: thermal conditions, solver input, results.

The ``analyze_heat`` tool (:mod:`openfillet.tools.heat_tools`) meshes the part exactly like
``analyze_stress`` (Gmsh, 10-node tetrahedra, every face numbered like FreeCAD's ``FaceN``; see
:mod:`openfillet.tools.fem`). Everything thermal happens here, in plain Python, so it can be tested
without FreeCAD:

1. **Conditions** (:class:`Conditions`): faces held at a temperature, faces cooled or heated by a fluid
   (convection), heat into faces (a power or a flux), faces radiating to their surroundings and heat
   generated evenly in the solid. Faces without a condition are insulated. :func:`check_conditions`
   refuses what has no answer (a steady state with nothing that fixes the temperature level).
2. **Solver input** (:func:`ccx_input`): a CalculiX ``*HEAT TRANSFER`` step, steady or transient, with
   ``*BOUNDARY`` (degree of freedom 11) for held temperatures and ``*FILM``, ``*RADIATE`` and ``*DFLUX``
   on element faces. :func:`element_faces` finds each boundary triangle's tetrahedron and its face
   number in CalculiX's numbering (S1: nodes 1-2-3, S2: 1-4-2, S3: 2-4-3, S4: 3-4-1).
3. **Results**: :func:`read_temperatures` reads the nodal temperatures of every reported time from the
   ``.frd`` file and :func:`read_heat_totals` the heat the held faces supply from the ``.dat`` file.
   :func:`heat_flows` integrates the convection and radiation of the computed field over the faces with
   the solver's own integration points, so heat in and heat out can be compared (:func:`balance`): a
   solution that does not balance is not reported. A transient analysis is solved twice, with time
   steps of one size and of half that size, and the two are extrapolated (:func:`extrapolate`), which
   makes the first-order time integration of CalculiX second-order and gives an error estimate.

Units. CalculiX has no units of its own; the deck is written in mm, s, tonne and K, the system that
goes with a mesh in mm (and with N and MPa in the stress analysis). Energy is then mJ and power mW:

==================  ===================  ==========================
quantity            the user's unit      in the deck
==================  ===================  ==========================
conductivity        1 W/(m K)            1 mW/(mm K)
film coefficient    1 W/(m^2 K)          1e-3 mW/(mm^2 K)
heat flux           1 W/m^2              1e-3 mW/mm^2
power               1 W                  1e3 mW
specific heat       1 J/(kg K)           1e6 mJ/(t K)
density             1 kg/m^3             1e-12 t/mm^3
Stefan-Boltzmann    5.670374e-8 SI       5.670374e-11 mW/(mm^2 K^4)
==================  ===================  ==========================

Temperatures are in degrees C, with absolute zero at -273.15 for radiation.
"""

from __future__ import annotations

import math
import re
from array import array
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from . import fem
from .registry import ToolError

Vec = Tuple[float, float, float]

W_TO_MW = 1000.0
W_M2K_TO_MW_MM2K = 1e-3  # film coefficient
W_M2_TO_MW_MM2 = 1e-3  # heat flux
J_KGK_TO_MJ_TK = 1e6  # specific heat
STEFAN_BOLTZMANN_W_M2_K4 = 5.670374419e-8
STEFAN_BOLTZMANN_MM = STEFAN_BOLTZMANN_W_M2_K4 * W_M2_TO_MW_MM2  # mW/(mm^2 K^4)
ABSOLUTE_ZERO_C = -273.15

DEFAULT_AMBIENT = 20.0  # degrees C
DEFAULT_INITIAL = 20.0
DEFAULT_STEPS = 20  # reported times of a transient analysis
MAX_STEPS = 100
MIN_INCREMENTS = 20  # the fewest time steps the solver takes (twice as many in the second run)
MAX_FIELD_VALUES = 2000000  # reported steps x nodes read back from one transient run
MAX_PROBES = 20
BALANCE_TOLERANCE = 0.01  # heat in and heat out of a steady state may differ by this share
FRD_DIGITS = 5e-6  # temperatures in the .frd file have six significant figures
STEADY_SHARE = 0.05  # "close to steady state": see steady_state()
TIME_STEP_SHARE = 0.03  # of the temperature change: where two time-step sizes differ more, a warning
OTHERS = "others"  # in a condition's faces: every face that has no condition of its own


# ----------------------------------------------------------------------
# material and conditions
# ----------------------------------------------------------------------

@dataclass(frozen=True)
class ThermalMaterial:
    name: str
    conductivity_w_m_k: float
    specific_heat_j_kg_k: Optional[float] = None
    density_kg_m3: Optional[float] = None

    def diffusivity_mm2_s(self) -> Optional[float]:
        if not self.specific_heat_j_kg_k or not self.density_kg_m3:
            return None
        return self.conductivity_w_m_k / (self.density_kg_m3 * self.specific_heat_j_kg_k) * 1e6


def face_names(faces: Sequence[int], limit: int = 6) -> str:
    names = ["Face%d" % f for f in faces]
    if len(names) <= limit:
        return ", ".join(names)
    return "%s and %d more" % (", ".join(names[:limit]), len(names) - limit)


@dataclass
class FixedTemperature:
    """Faces held at a temperature (degrees C)."""

    faces: List[int]
    temperature: float

    def describe(self) -> str:
        return "held at %g °C" % self.temperature


@dataclass
class Convection:
    """Faces that exchange heat with a fluid at ``ambient`` degrees C: ``coefficient`` W/(m^2 K)."""

    faces: List[int]
    coefficient: float
    ambient: float = DEFAULT_AMBIENT

    def describe(self) -> str:
        return "convection, %g W/(m²·K) to %g °C" % (self.coefficient, self.ambient)


@dataclass
class HeatFlux:
    """Heat into faces: ``power`` W in total, spread evenly, or ``flux`` W/m^2 (negative: out)."""

    faces: List[int]
    power: Optional[float] = None
    flux: Optional[float] = None

    def describe(self) -> str:
        if self.power is not None:
            return "heat flux, %g W in total" % self.power
        return "heat flux, %g W/m²" % (self.flux or 0.0)


@dataclass
class Radiation:
    """Faces radiating to surroundings at ``ambient`` degrees C with ``emissivity`` (0 to 1)."""

    faces: List[int]
    emissivity: float
    ambient: float = DEFAULT_AMBIENT

    def describe(self) -> str:
        return "radiation, emissivity %g to %g °C" % (self.emissivity, self.ambient)


@dataclass
class Conditions:
    temperatures: List[FixedTemperature] = field(default_factory=list)
    convection: List[Convection] = field(default_factory=list)
    heat_flux: List[HeatFlux] = field(default_factory=list)
    radiation: List[Radiation] = field(default_factory=list)
    heat_source_w: float = 0.0  # generated evenly in the whole solid

    def face_conditions(self) -> List[Any]:
        return list(self.temperatures) + list(self.convection) + list(self.heat_flux) + list(self.radiation)

    def faces(self) -> List[int]:
        """Every face with a condition (the others are insulated)."""
        return sorted({f for c in self.face_conditions() for f in c.faces})

    def describe(self) -> List[str]:
        out = ["%s: %s" % (face_names(c.faces), c.describe()) for c in self.face_conditions()]
        if self.heat_source_w:
            out.append("heat source, %g W generated evenly in the solid" % self.heat_source_w)
        return out


def check_conditions(cond: Conditions, transient: bool) -> None:
    """Refuse conditions that contradict each other or have no answer."""
    held = set()
    for k, ft in enumerate(cond.temperatures, 1):
        for f in ft.faces:
            if f in held:
                raise ToolError("temperatures[%d]: Face%d has two temperatures" % (k, f))
            held.add(f)
    for name, items in (("convection", cond.convection), ("heat_flux", cond.heat_flux),
                        ("radiation", cond.radiation)):
        seen = set()
        for k, item in enumerate(items, 1):
            for f in item.faces:
                if f in held:
                    raise ToolError("%s[%d]: Face%d is held at a temperature (temperatures), so %s on it would "
                                    "change nothing. Give a face either a temperature or %s"
                                    % (name, k, f, name.replace("_", " "), name.replace("_", " ")))
                if f in seen:
                    raise ToolError("%s[%d]: Face%d is in two %s entries; give each face one"
                                    % (name, k, f, name))
                seen.add(f)
    if not (cond.face_conditions() or cond.heat_source_w):
        raise ToolError("no thermal conditions: give temperatures (faces held at a temperature), convection "
                        "(faces cooled or heated by air or a liquid), heat_flux (heat into faces), radiation or "
                        "heat_source (heat generated in the part)")
    if not transient and not (cond.temperatures or cond.convection or cond.radiation):
        raise ToolError("nothing takes the heat away: a steady state needs something that sets the temperature "
                        "level, or the part warms (or cools) without end. Add convection on the faces in air or "
                        "liquid (coefficient about 5-10 W/(m²·K) for still air, 25-250 for forced air, 500-10000 "
                        "for water), radiation, or temperatures for faces held at a known temperature. Or run "
                        "analysis='transient' to see how fast it warms")


def expected_range(cond: Conditions, initial: Optional[float]) -> Tuple[Optional[float], Optional[float]]:
    """The lowest and highest temperature the part can have: without heat going in, nothing gets hotter
    than the hottest of the surroundings, held faces and (transient) starting temperature, and without
    heat taken out nothing gets colder than the coldest. None where there is no such bound."""
    levels = [ft.temperature for ft in cond.temperatures] + [c.ambient for c in cond.convection] \
        + [r.ambient for r in cond.radiation]
    if initial is not None:
        levels.append(initial)
    if not levels:
        return None, None
    fluxes = [(hf.power if hf.power is not None else hf.flux) or 0.0 for hf in cond.heat_flux] \
        + [cond.heat_source_w]
    heated = any(q > 0 for q in fluxes)
    cooled = any(q < 0 for q in fluxes)
    return (None if cooled else min(levels)), (None if heated else max(levels))


# ----------------------------------------------------------------------
# the mesh: element faces and integration points
# ----------------------------------------------------------------------

def element_faces(mesh: fem.Mesh) -> List[Tuple[int, int]]:
    """For every boundary triangle: (element number, CalculiX face number 1 to 4) of the tetrahedron it
    belongs to. Elements are numbered from 1 in the order of ``mesh.tets``, as the decks write them."""
    owner: Dict[Tuple[int, ...], Tuple[int, int]] = {}
    for ti, t in enumerate(mesh.tets):
        for fi, (a, b, c) in enumerate(fem._TET_FACES):
            owner[tuple(sorted((t[a], t[b], t[c])))] = (ti + 1, fi + 1)
    out: List[Tuple[int, int]] = []
    for tri in mesh.tris:
        hit = owner.get(tuple(sorted(tri[:3])))
        if hit is None:
            raise ToolError("the mesh has a surface triangle without a volume element behind it; mesh the part "
                            "again (another mesh setting), and check that it is one valid solid (check_geometry)")
        out.append(hit)
    return out


def _tri_shape(xi: float, et: float) -> Tuple[Tuple[float, ...], Tuple[float, ...], Tuple[float, ...]]:
    """Shape functions of a 6-node triangle (a, b, c, ab, bc, ca) and their derivatives along xi, eta."""
    l1, l2, l3 = 1.0 - xi - et, xi, et
    n = (l1 * (2 * l1 - 1), l2 * (2 * l2 - 1), l3 * (2 * l3 - 1), 4 * l1 * l2, 4 * l2 * l3, 4 * l3 * l1)
    dxi = (-(4 * l1 - 1), 4 * l2 - 1, 0.0, 4 * (l1 - l2), 4 * l3, -4 * l3)
    det = (-(4 * l1 - 1), 0.0, 4 * l3 - 1, -4 * l2, 4 * l2, 4 * (l1 - l3))
    return n, dxi, det


# CalculiX integrates face loads of a 10-node tetrahedron at these three points (weight 1/6 each)
_TRI_POINTS = [_tri_shape(xi, et) for xi, et in ((1 / 6.0, 1 / 6.0), (2 / 3.0, 1 / 6.0), (1 / 6.0, 2 / 3.0))]


def tri_points(mesh: fem.Mesh, tri: Sequence[int]) -> List[Tuple[float, Tuple[float, ...]]]:
    """The integration points of a boundary triangle: (weight in mm^2, the six shape function values).
    The triangle is curved through its mid-side nodes, as the solver sees it."""
    p = [mesh.nodes[n] for n in tri[:6]]
    out = []
    for n, dxi, det in _TRI_POINTS:
        a = [sum(dxi[i] * p[i][k] for i in range(6)) for k in range(3)]
        b = [sum(det[i] * p[i][k] for i in range(6)) for k in range(3)]
        out.append((fem.norm(fem._cross(a, b)) / 6.0, n))
    return out


@dataclass
class Surface:
    """The integration points of the boundary triangles on the faces that carry a condition."""

    mesh: fem.Mesh
    tris: Dict[int, List[int]] = field(default_factory=dict)  # face number -> indices into mesh.tris
    points: Dict[int, List[Tuple[float, Tuple[float, ...]]]] = field(default_factory=dict)  # by triangle index

    def area(self, faces: Iterable[int]) -> float:
        """Area in mm^2, as the solver integrates it."""
        return sum(w for f in faces for i in self.tris.get(f, ()) for w, _n in self.points[i])

    def triangles(self, faces: Iterable[int]) -> List[int]:
        return [i for f in faces for i in self.tris.get(f, ())]

    def mean(self, faces: Iterable[int], temps: Dict[int, float]) -> Tuple[float, float]:
        """(area in mm^2, area-weighted mean temperature) of faces."""
        area = total = 0.0
        tris = self.mesh.tris
        for i in self.triangles(faces):
            t = tris[i]
            for w, n in self.points[i]:
                area += w
                total += w * sum(n[k] * temps[t[k]] for k in range(6))
        return area, (total / area if area > 0 else 0.0)


def surface(mesh: fem.Mesh, faces: Iterable[int]) -> Surface:
    wanted = set(faces)
    out = Surface(mesh)
    for i, (tri, f) in enumerate(zip(mesh.tris, mesh.tri_face)):
        if f in wanted:
            out.tris.setdefault(f, []).append(i)
            out.points[i] = tri_points(mesh, tri)
    return out


_GA, _GB = 0.1381966011250105, 0.5854101966249685  # the four-point rule of a tetrahedron (weight 1/24 each)


def _tet_shape(xi: float, et: float, ze: float) -> Tuple[Tuple[float, ...], ...]:
    """Shape functions of a 10-node tetrahedron in CalculiX's node order, and their derivatives."""
    l1, l2, l3, l4 = 1.0 - xi - et - ze, xi, et, ze
    n = (l1 * (2 * l1 - 1), l2 * (2 * l2 - 1), l3 * (2 * l3 - 1), l4 * (2 * l4 - 1),
         4 * l1 * l2, 4 * l2 * l3, 4 * l3 * l1, 4 * l1 * l4, 4 * l2 * l4, 4 * l3 * l4)
    d1 = -(4 * l1 - 1)
    dxi = (d1, 4 * l2 - 1, 0.0, 0.0, 4 * (l1 - l2), 4 * l3, -4 * l3, -4 * l4, 4 * l4, 0.0)
    det = (d1, 0.0, 4 * l3 - 1, 0.0, -4 * l2, 4 * l2, 4 * (l1 - l3), -4 * l4, 0.0, 4 * l4)
    dze = (d1, 0.0, 0.0, 4 * l4 - 1, -4 * l2, 0.0, -4 * l3, 4 * (l1 - l4), 4 * l2, 4 * l3)
    return n, dxi, det, dze


_TET_POINTS = [_tet_shape(*p) for p in ((_GA, _GA, _GA), (_GB, _GA, _GA), (_GA, _GB, _GA), (_GA, _GA, _GB))]
_STRAIGHT_SHARES = (-0.05,) * 4 + (0.2,) * 6  # of a straight-sided tetrahedron's volume, per node


def _straight(nodes: Dict[int, Vec], tet: Sequence[int]) -> bool:
    """True when every mid-side node sits in the middle of its edge (most tetrahedra: all but those on
    curved faces)."""
    for k, (a, b) in enumerate(fem._TET_EDGES):
        pa, pb, pm = nodes[tet[a]], nodes[tet[b]], nodes[tet[4 + k]]
        for i in range(3):
            if abs(pa[i] + pb[i] - 2.0 * pm[i]) > 1e-9 * (abs(pa[i]) + abs(pb[i]) + 1.0):
                return False
    return True


def tet_shares(mesh: fem.Mesh, tet: Sequence[int]) -> Tuple[float, Tuple[float, ...]]:
    """(volume in mm^3, each node's share of it: the integral of its shape function), as the solver
    integrates a 10-node tetrahedron (four points, curved through its mid-side nodes)."""
    if _straight(mesh.nodes, tet):
        v = fem.tet_volume(mesh, tet)
        return v, tuple(v * s for s in _STRAIGHT_SHARES)
    p = [mesh.nodes[n] for n in tet[:10]]
    volume = 0.0
    shares = [0.0] * 10
    for n, dxi, det, dze in _TET_POINTS:
        a = [sum(dxi[i] * p[i][k] for i in range(10)) for k in range(3)]
        b = [sum(det[i] * p[i][k] for i in range(10)) for k in range(3)]
        c = [sum(dze[i] * p[i][k] for i in range(10)) for k in range(3)]
        w = abs(fem._dot(a, fem._cross(b, c))) / 24.0
        volume += w
        for i in range(10):
            shares[i] += w * n[i]
    return volume, tuple(shares)


@dataclass
class Body:
    """The solid as the solver integrates it: its volume and each node's share of it (for heat
    generated evenly in the solid)."""

    volume: float = 0.0  # mm^3
    shares: Dict[int, float] = field(default_factory=dict)


def body(mesh: fem.Mesh) -> Body:
    out = Body()
    for tet in mesh.tets:
        v, shares = tet_shares(mesh, tet)
        out.volume += v
        for n, s in zip(tet, shares):
            out.shares[n] = out.shares.get(n, 0.0) + s
    return out


# ----------------------------------------------------------------------
# solver input
# ----------------------------------------------------------------------

def time_plan(steps: int, nodes: int) -> Tuple[int, int, int, int]:
    """(reported steps, sampled times, solver increments, increments per sample) of a transient analysis.
    The solver takes at least MIN_INCREMENTS time steps; the temperatures are read back at ``samples``
    equally spaced times (a multiple of the reported steps, MIN_INCREMENTS or more where the memory budget
    of MAX_FIELD_VALUES allows), so that the time a temperature is reached is found between close samples
    even when few steps are reported."""
    limit = max(5, MAX_FIELD_VALUES // max(1, nodes))
    steps = max(2, min(int(steps), MAX_STEPS, limit))
    per = max(1, min(int(math.ceil(MIN_INCREMENTS / float(steps))), limit // steps))
    samples = steps * per
    every = int(math.ceil(MIN_INCREMENTS / float(samples)))
    return steps, samples, samples * every, every


def flux_mw_mm2(hf: HeatFlux, area_mm2: float) -> float:
    """A heat flux condition's flux in the deck's unit."""
    if hf.power is not None:
        if area_mm2 <= 0:
            raise ToolError("the faces of a heat flux have no area")
        return hf.power * W_TO_MW / area_mm2
    return (hf.flux or 0.0) * W_M2_TO_MW_MM2


def _fmt(x: float) -> str:
    return "%.9g" % x


def ccx_input(mesh: fem.Mesh, material: ThermalMaterial, cond: Conditions, surf: Surface,
              elements: Sequence[Tuple[int, int]], volume_mm3: float = 0.0, initial: float = DEFAULT_INITIAL,
              transient: Optional[Tuple[float, int, int]] = None, iterative: bool = False) -> str:
    """A CalculiX heat transfer deck (C3D10 elements): steady state, or with ``transient`` = (duration
    in s, increments, increments per output) a transient step with fixed time increments from a uniform
    ``initial`` temperature. ``elements`` is :func:`element_faces`; ``volume_mm3`` the volume the heat
    source is spread over (:func:`body`). ``iterative`` solves the equations with CalculiX's built-in
    iterative solver, which is much faster for the many small solves of a transient step."""
    if not material.conductivity_w_m_k or material.conductivity_w_m_k <= 0:
        raise ToolError("the material needs a thermal conductivity (conductivity_w_m_k)")
    out: List[str] = ["** written by OpenFillet (analyze_heat); units mm, s, t, K: power in mW, conductivity in "
                      "mW/(mm K), film coefficient in mW/(mm^2 K), specific heat in mJ/(t K)", "*NODE, NSET=Nall"]
    nodes = mesh.nodes
    for nid in mesh.used_nodes():
        p = nodes[nid]
        out.append("%d,%s,%s,%s" % (nid, _fmt(p[0]), _fmt(p[1]), _fmt(p[2])))
    out.append("*ELEMENT, TYPE=C3D10, ELSET=Eall")
    for i, t in enumerate(mesh.tets, 1):
        out.append("%d,%s" % (i, ",".join(str(n) for n in t)))
    tsets = temperature_sets(mesh, cond)
    for name, _t, ns in tsets:
        fem._nset(out, name, ns)
    out += ["*MATERIAL, NAME=MAT", "*CONDUCTIVITY", _fmt(material.conductivity_w_m_k)]
    if transient is not None:
        if not material.specific_heat_j_kg_k or not material.density_kg_m3:
            raise ToolError("a transient analysis needs the material's specific heat and density")
        out += ["*SPECIFIC HEAT", _fmt(material.specific_heat_j_kg_k * J_KGK_TO_MJ_TK),
                "*DENSITY", _fmt(material.density_kg_m3 * fem.KG_M3_TO_T_MM3)]
    out.append("*SOLID SECTION, ELSET=Eall, MATERIAL=MAT")
    if cond.radiation:
        out.append("*PHYSICAL CONSTANTS, ABSOLUTE ZERO=%s, STEFAN BOLTZMANN=%s"
                   % (_fmt(ABSOLUTE_ZERO_C), _fmt(STEFAN_BOLTZMANN_MM)))
    out += ["*INITIAL CONDITIONS, TYPE=TEMPERATURE", "Nall,%s" % _fmt(initial)]
    solver = ", SOLVER=ITERATIVE SCALING" if iterative else ""
    every = 1
    if transient is None:
        out += ["*STEP", "*HEAT TRANSFER, STEADY STATE" + solver]
    else:
        duration, increments, every = transient
        if not duration > 0 or increments < 1:
            raise ToolError("a transient analysis needs a duration in seconds")
        out += ["*STEP, INC=%d" % (increments + 10), "*HEAT TRANSFER, DIRECT" + solver,
                "%s,%s" % (_fmt(duration / increments), _fmt(duration))]
    if tsets:
        out.append("*BOUNDARY")
        for name, t, _ns in tsets:
            out.append("%s,11,11,%s" % (name, _fmt(t)))
    tri_of = surf.triangles
    if cond.convection:
        out.append("*FILM")
        for c in cond.convection:
            if not c.coefficient > 0:
                raise ToolError("a convection coefficient must be positive")
            h = _fmt(c.coefficient * W_M2K_TO_MW_MM2K)
            for i in tri_of(c.faces):
                out.append("%d,F%d,%s,%s" % (elements[i][0], elements[i][1], _fmt(c.ambient), h))
    if cond.radiation:
        out.append("*RADIATE")
        for r in cond.radiation:
            if not 0.0 < r.emissivity <= 1.0:
                raise ToolError("an emissivity must be above 0 and at most 1")
            for i in tri_of(r.faces):
                out.append("%d,R%d,%s,%s" % (elements[i][0], elements[i][1], _fmt(r.ambient), _fmt(r.emissivity)))
    flux_lines: List[str] = []
    for hf in cond.heat_flux:
        q = _fmt(flux_mw_mm2(hf, surf.area(hf.faces)))
        for i in tri_of(hf.faces):
            flux_lines.append("%d,S%d,%s" % (elements[i][0], elements[i][1], q))
    if cond.heat_source_w:
        if volume_mm3 <= 0:
            raise ToolError("the solid has no volume for the heat source")
        flux_lines.append("Eall,BF,%s" % _fmt(cond.heat_source_w * W_TO_MW / volume_mm3))
    if flux_lines:
        out += ["*DFLUX"] + flux_lines
    frequency = ", FREQUENCY=%d" % every if transient is not None else ""
    out += ["*NODE FILE" + frequency, "NT"]
    for name, _t, _ns in tsets:
        out += ["*NODE PRINT, NSET=%s, TOTALS=ONLY%s" % (name, frequency), "RFL"]
    out.append("*END STEP")
    return "\n".join(out) + "\n"


def temperature_sets(mesh: fem.Mesh, cond: Conditions) -> List[Tuple[str, float, List[int]]]:
    """(set name, temperature, nodes) per held temperature; a node on two keeps the first."""
    taken: set = set()
    out = []
    for i, ft in enumerate(cond.temperatures, 1):
        ns = [n for n in mesh.face_nodes(ft.faces) if n not in taken]
        taken.update(ns)
        out.append(("NT%d" % i, ft.temperature, ns))
    return out


def solver_error(message: str, transient: bool) -> str:
    """CalculiX's errors (worded for a stress analysis in :func:`fem.check_ccx_output`) as they read for
    a heat analysis."""
    if "free to move" in message:
        return ("the solver could not find the temperatures (singular conduction matrix): nothing sets the "
                "temperature level of the part, or of a piece of it. Add convection, radiation or a face held at "
                "a temperature, and if the part is made of separate solids, fuse them so heat can pass")
    if "did not converge" in message:
        return ("the heat solution did not converge (radiation makes it nonlinear). Check the emissivities and "
                "temperatures, add convection on the radiating faces if the real part has it%s"
                % (", or use more steps" if transient else ", or run analysis='transient' to see where it goes"))
    if "took longer than" in message and transient:
        return message + ", or ask for fewer steps"
    return message


# ----------------------------------------------------------------------
# reading results
# ----------------------------------------------------------------------

def read_temperatures(lines: Iterable[str]) -> Tuple[List[int], List[Tuple[float, array]]]:
    """The nodal temperatures of an ASCII ``.frd`` file, one block per reported time: (node numbers,
    [(time, temperatures in the same order)]). ``lines`` may be the open file: large transient results
    are read without holding the whole file in memory."""
    nodes: List[int] = []
    blocks: List[Tuple[float, array]] = []
    value = 0.0
    state = 0  # 0: outside, 1: in the header of a temperature block, 2: in its rows
    ids: Optional[List[int]] = None
    vals = array("d")
    for line in lines:
        if state == 2:
            if line.startswith(" -1"):
                body = line.rstrip()
                width = len(body) - 15
                if width <= 0:
                    parts = body.split()
                    nid, v = int(parts[1]), float(parts[2])
                else:
                    nid, v = int(body[3:3 + width]), float(body[3 + width:3 + width + 12])
                if ids is not None:
                    ids.append(nid)
                vals.append(v)
                continue
            if line.startswith(" -3"):
                if ids is not None:
                    nodes = ids
                elif len(vals) != len(nodes):
                    raise ToolError("CalculiX wrote temperature results of different sizes")
                blocks.append((value, vals))
                state = 0
            continue
        if line.startswith("  100C"):  # "  100CL  101 20.1600000  2051 ...": the time of the block that follows
            try:
                value = float(line[12:24])
            except ValueError:
                parts = line.split()
                value = float(parts[2]) if len(parts) > 2 else 0.0
        elif line.startswith(" -4"):
            parts = line.split()
            state = 1 if len(parts) > 1 and parts[1] == "NDTEMP" else 0
        elif state == 1 and line.startswith(" -5"):
            ids = [] if not nodes else None
            vals = array("d")
            state = 2
    return nodes, blocks


def at_times(blocks: Sequence[Tuple[float, Any]], duration: float, samples: int) -> List[Tuple[float, Any]]:
    """The entries of ``blocks`` ((time, anything) in time order) at the ``samples`` equally spaced times
    up to ``duration``; an error when CalculiX did not write one of them (it stopped early)."""
    out: List[Tuple[float, Any]] = []
    k = 0
    for j in range(1, samples + 1):
        want = duration * j / samples
        while k < len(blocks) and blocks[k][0] < want - 1e-6 * duration:
            k += 1
        if k >= len(blocks) or abs(blocks[k][0] - want) > 1e-6 * duration:
            raise ToolError("CalculiX wrote no result for %g s (it wrote %d of the %d time steps): the transient "
                            "solution stopped early. Try fewer steps, a shorter duration or another mesh setting"
                            % (want, len(out), samples))
        out.append((want, blocks[k][1]))
    return out


_TOTAL = re.compile(r"total heat generation for set (\S+) and time\s+(\S+)", re.I)


def read_heat_totals(text: str) -> Dict[str, List[Tuple[float, float]]]:
    """The totals of the nodal heat flow (RFL) a ``.dat`` file lists per node set: {set name in upper
    case: [(time, mW)]} in the order printed. For a set of held nodes this is the heat that flows from
    them into the elements."""
    out: Dict[str, List[Tuple[float, float]]] = {}
    lines = text.splitlines()
    for k, line in enumerate(lines):
        m = _TOTAL.search(line)
        if not m:
            continue
        try:
            when = float(m.group(2))
        except ValueError:
            when = 0.0
        for nxt in lines[k + 1:k + 4]:
            vals = nxt.split()
            if vals:
                try:
                    out.setdefault(m.group(1).upper(), []).append((when, float(vals[0])))
                except ValueError:
                    pass
                break
    return out


def extrapolate(coarse: List[Tuple[float, array]], fine: List[Tuple[float, array]],
                duration: float) -> Tuple[List[Tuple[float, array]], List[float]]:
    """Two transient solutions at the same reported times, the second with time steps half as long,
    combined into one that is closer than either: CalculiX steps in time with the backward Euler rule,
    whose error is proportional to the step, so 2 x fine - coarse cancels it (Richardson extrapolation).
    Returns (the blocks, per block the largest difference between the two solutions in K): the error of
    the finer solution, and more than that of the result where the temperatures change smoothly."""
    if len(coarse) != len(fine) or not fine:
        raise ToolError("CalculiX wrote %d and %d time steps for the two transient runs; they should be equal"
                        % (len(coarse), len(fine)))
    out: List[Tuple[float, array]] = []
    diffs: List[float] = []
    for (tc, c), (tf, f) in zip(coarse, fine):
        if abs(tc - tf) > 1e-6 * max(duration, 1e-30) or len(c) != len(f):
            raise ToolError("the two transient runs do not report the same times (%g s and %g s)" % (tc, tf))
        x = array("d", [2.0 * b - a for a, b in zip(c, f)])
        diffs.append(max(abs(b - a) for a, b in zip(c, f)))
        out.append((tf, x))
    return out, diffs


def time_step_check(blocks: Sequence[Tuple[float, array]], diffs: Sequence[float], initial: float,
                    increments: int, first_reported: float = 0.0) -> Tuple[Dict[str, Any], List[str]]:
    """What the two transient runs say about the time steps: ({"increments", "largest_difference_k",
    "method"}, warnings). The difference counts against the largest change of temperature since the
    start; where it is more than TIME_STEP_SHARE of that, the times up to there are named as less
    accurate: in a warning, or in a note when they all lie before the first reported time."""
    changed = max((abs(v - initial) for _t, vals in blocks for v in (min(vals), max(vals))), default=0.0)
    worst = max(diffs) if diffs else 0.0
    info: Dict[str, Any] = {
        "increments": [increments, 2 * increments], "largest_difference_k": fem.sig(worst, 3),
        "method": "solved with %d and with %d time steps (backward Euler) and extrapolated from the two"
                  % (increments, 2 * increments)}
    warnings: List[str] = []
    limit = TIME_STEP_SHARE * changed
    late = [k for k, d in enumerate(diffs) if d > limit and d > 0.01]
    if late:
        until = blocks[late[-1]][0]
        whole = late[-1] == len(diffs) - 1
        text = ("%s the two time-step sizes differ by up to %.2g K (of a change of %.3g K): the temperatures "
                "change faster there than the time steps follow, so the values %s are less accurate. %s"
                % ("Over the whole duration" if whole else "In the first %g s" % until, worst, changed,
                   "" if whole else "up to that time",
                   "Use more steps or a shorter duration." if whole else
                   "Later values are not affected; for the first moments run a shorter duration."))
        text = text.replace("values  are", "values are")
        if until < first_reported - 1e-9:
            info["note"] = text
        else:
            warnings.append(text)
    return info, warnings


# ----------------------------------------------------------------------
# heat flows and the energy balance
# ----------------------------------------------------------------------

def heat_flows(mesh: fem.Mesh, cond: Conditions, surf: Surface, temps: Dict[int, float],
               supplied_mw: Dict[str, float], solid: Optional[Body] = None) -> List[Dict[str, Any]]:
    """One row per condition: its faces, their area and mean temperature and the heat flow through them
    in W, positive into the part.

    Convection and radiation are integrated from the temperatures at the solver's own integration points
    (three per boundary triangle), a heat flux and the heat source are as given, and a held face's flow is
    what CalculiX reports for its nodes (``supplied_mw``: set name -> mW from :func:`read_heat_totals`)
    less what the other conditions put straight on those nodes: CalculiX leaves that out of its total,
    and with it the heat in and out balance to the solver's accuracy (:func:`balance`)."""
    tris = mesh.tris
    direct: Dict[int, float] = {}  # node -> mW put on it by the distributed conditions (into the part)
    held = {n for _name, _t, ns in temperature_sets(mesh, cond) for n in ns}
    rows: List[Dict[str, Any]] = []

    def spread(tri: Sequence[int], n: Sequence[float], q: float) -> None:
        for k in range(6):
            if tri[k] in held:
                direct[tri[k]] = direct.get(tri[k], 0.0) + q * n[k]

    def row(c: Any, kind: str, per_face: Dict[int, float]) -> Dict[str, Any]:
        area, mean = surf.mean(c.faces, temps)
        out: Dict[str, Any] = {"condition": c.describe(), "kind": kind, "faces": ["Face%d" % f for f in c.faces],
                               "area_mm2": fem.sig(area), "mean_temperature_c": round(mean, 3),
                               "heat_flow_w": fem.sig(sum(per_face.values()) / W_TO_MW),
                               "_flow_mw": sum(per_face.values())}
        if len(c.faces) > 1:
            out["per_face"] = [{"face": "Face%d" % f, "mean_temperature_c": round(surf.mean([f], temps)[1], 3),
                                "heat_flow_w": fem.sig(per_face.get(f, 0.0) / W_TO_MW)} for f in c.faces]
        return out

    for c in cond.convection:
        h = c.coefficient * W_M2K_TO_MW_MM2K
        per_face: Dict[int, float] = {}
        for f in c.faces:
            total = 0.0
            for i in surf.tris.get(f, ()):
                tri = tris[i]
                for w, n in surf.points[i]:
                    q = -h * w * (sum(n[k] * temps[tri[k]] for k in range(6)) - c.ambient)
                    total += q
                    spread(tri, n, q)
            per_face[f] = total
        rows.append(row(c, "convection", per_face))
    for r in cond.radiation:
        per_face = {}
        amb4 = (r.ambient - ABSOLUTE_ZERO_C) ** 4
        for f in r.faces:
            total = 0.0
            for i in surf.tris.get(f, ()):
                tri = tris[i]
                for w, n in surf.points[i]:
                    t_abs = sum(n[k] * temps[tri[k]] for k in range(6)) - ABSOLUTE_ZERO_C
                    q = -r.emissivity * STEFAN_BOLTZMANN_MM * w * (t_abs ** 4 - amb4)
                    total += q
                    spread(tri, n, q)
            per_face[f] = total
        rows.append(row(r, "radiation", per_face))
    for hf in cond.heat_flux:
        flux = flux_mw_mm2(hf, surf.area(hf.faces))
        per_face = {}
        for f in hf.faces:
            total = 0.0
            for i in surf.tris.get(f, ()):
                tri = tris[i]
                for w, n in surf.points[i]:
                    total += flux * w
                    spread(tri, n, flux * w)
            per_face[f] = total
        rows.append(row(hf, "heat_flux", per_face))
    if cond.heat_source_w and solid is not None and solid.volume > 0:
        q = cond.heat_source_w * W_TO_MW / solid.volume
        for n in held:
            if n in solid.shares:
                direct[n] = direct.get(n, 0.0) + q * solid.shares[n]
    held_rows = []
    for (name, _t, ns), ft in zip(temperature_sets(mesh, cond), cond.temperatures):
        flow = supplied_mw.get(name.upper(), 0.0) - sum(direct.get(n, 0.0) for n in ns)
        area, mean = surf.mean(ft.faces, temps)
        held_rows.append({"condition": ft.describe(), "kind": "temperature",
                          "faces": ["Face%d" % f for f in ft.faces], "area_mm2": fem.sig(area),
                          "mean_temperature_c": round(mean, 3), "heat_flow_w": fem.sig(flow / W_TO_MW),
                          "_flow_mw": flow})
    rows = held_rows + rows
    if cond.heat_source_w:
        rows.append({"condition": "heat source, generated evenly in the solid", "kind": "heat_source",
                     "heat_flow_w": fem.sig(cond.heat_source_w), "_flow_mw": cond.heat_source_w * W_TO_MW})
    return rows


def balance(rows: Sequence[Dict[str, Any]], cond: Conditions, surf: Surface,
            temps: Dict[int, float]) -> Dict[str, Any]:
    """Heat in, heat out and their difference: {"heat_in_w", "heat_out_w", "net_heat_w", "error_percent",
    "balanced"}. In a steady state the two must be equal; ``balanced`` allows 1 % of the heat that
    flows, plus what the six significant figures of the temperatures in the result file can hide."""
    flows = [r["_flow_mw"] for r in rows]
    heat_in = sum(q for q in flows if q > 0)
    heat_out = -sum(q for q in flows if q < 0)
    through = max(heat_in, heat_out)
    scale = max((abs(t) for t in temps.values()), default=0.0) + 1.0
    floor = 0.0  # mW the rounding of the temperatures can make of the convection and radiation
    for c in cond.convection:
        floor += c.coefficient * W_M2K_TO_MW_MM2K * surf.area(c.faces) * FRD_DIGITS * scale
    for r in cond.radiation:
        floor += 4.0 * r.emissivity * STEFAN_BOLTZMANN_MM * (scale - ABSOLUTE_ZERO_C) ** 3 * surf.area(r.faces) \
            * FRD_DIGITS * scale
    net = heat_in - heat_out
    out: Dict[str, Any] = {"heat_in_w": fem.sig(heat_in / W_TO_MW), "heat_out_w": fem.sig(heat_out / W_TO_MW),
                           "net_heat_w": fem.sig(net / W_TO_MW)}
    out["error_percent"] = fem.sig(abs(net) / through * 100.0, 2) if through > 0 else 0.0
    out["balanced"] = abs(net) <= BALANCE_TOLERANCE * through + floor
    return out


def public_rows(rows: Sequence[Dict[str, Any]], limit: int = 12) -> List[Dict[str, Any]]:
    """The rows as the result gives them: without the working values, and with long face lists cut."""
    out = []
    for r in rows:
        r = {k: v for k, v in r.items() if not k.startswith("_")}
        faces = r.get("faces")
        if faces and len(faces) > limit:
            r["faces"] = faces[:limit]
            r["more_faces"] = len(faces) - limit
            r.pop("per_face", None)
        out.append(r)
    return out


# ----------------------------------------------------------------------
# summaries
# ----------------------------------------------------------------------

def extremes(mesh: fem.Mesh, temps: Dict[int, float], size: float, diagonal: float) -> Dict[str, Any]:
    """The lowest and highest temperature with their location and faces."""
    if not temps:
        raise ToolError("CalculiX wrote no temperatures")
    faces_of = fem.node_faces(mesh)
    grid = fem.NodeGrid({nid: mesh.nodes[nid] for nid in faces_of}, max(size, diagonal / 200.0))
    lo = min(temps, key=lambda n: temps[n])
    hi = max(temps, key=lambda n: temps[n])
    return {"max_c": round(temps[hi], 3), "max_at": fem._where(mesh, hi, faces_of, grid),
            "min_c": round(temps[lo], 3), "min_at": fem._where(mesh, lo, faces_of, grid)}


def volume_mean(solid: Body, nodes: Sequence[int], values: Sequence[float]) -> float:
    """The mean temperature of the solid (volume-weighted)."""
    shares = solid.shares
    total = sum(shares.get(n, 0.0) * v for n, v in zip(nodes, values))
    return total / solid.volume if solid.volume > 0 else 0.0


def stored_heat_j(material: ThermalMaterial, solid: Body, mean_c: float, initial: float) -> Optional[float]:
    """The heat the part has taken up since the start (negative: given off), in J."""
    if not material.specific_heat_j_kg_k or not material.density_kg_m3:
        return None
    return material.density_kg_m3 * material.specific_heat_j_kg_k * solid.volume * 1e-9 * (mean_c - initial)


def _spot(where: Dict[str, Any]) -> str:
    faces = where.get("faces") or where.get("nearest_faces") or []
    if not faces:
        return ""
    return " (%s%s)" % ("inside, near " if "nearest_faces" in where else "at ", ", ".join(faces[:3]))


def summary_line(label: str, out: Dict[str, Any]) -> str:
    """The result in one sentence."""
    span = "%g to %g °C, coldest%s, hottest%s, mean %g °C" % (
        out["min_c"], out["max_c"], _spot(out["min_at"]), _spot(out["max_at"]), out["mean_c"])
    bal = out.get("balance") or {}
    if out.get("analysis") == "transient":
        text = "%s after %g s from %g °C: %s" % (label, out["duration_s"], out["initial_temperature_c"], span)
        if "heat_in_w" in bal:
            text += "; heat in %g W, out %g W at the end" % (bal["heat_in_w"], bal["heat_out_w"])
        steady = out.get("steady_state") or {}
        text += "; close to the steady state" if steady.get("close") else \
            "; not steady yet (still changing by up to %g K/s)" % steady.get("rate_k_per_s", 0.0)
        hit = out.get("until")
        if hit:
            where = "" if hit["at"].startswith("anywhere") else " at %s" % hit["at"]
            text += "; %g °C %s" % (hit["temperature_c"], (
                "first reached%s after %g s" % (where, hit["time_s"]) if hit.get("reached")
                else "not reached%s" % (where or " anywhere")))
        return text + "."
    text = "%s in the steady state: %s" % (label, span)
    if "heat_in_w" in bal:
        text += "; heat in %g W, out %g W (balance within %.2g %%)" % (
            bal["heat_in_w"], bal["heat_out_w"], bal.get("error_percent", 0.0))
    return text + "."


def coefficient_warnings(cond: Conditions) -> List[str]:
    """A warning for convection coefficients far outside what air and liquids give."""
    odd = [c.coefficient for c in cond.convection if c.coefficient < 1.0 or c.coefficient > 20000.0]
    if not odd:
        return []
    return ["A convection coefficient of %g W/(m²·K) is unusual: still air gives about 5-10, forced air 25-250, "
            "water 500-10000. Check the value and its unit." % odd[0]]


def range_warnings(lowest: float, highest: float, bounds: Tuple[Optional[float], Optional[float]],
                   transient: bool) -> List[str]:
    """Warnings for temperatures outside what the conditions allow (see :func:`expected_range`): the
    sign of a mesh too coarse for a sudden change of temperature."""
    lo, hi = bounds
    span = max((hi if hi is not None else highest) - (lo if lo is not None else lowest), 1e-9)
    under = lo - lowest if lo is not None else 0.0
    over = highest - hi if hi is not None else 0.0
    worst = max(under, over)
    if worst <= max(0.005 * span, 0.01):
        return []
    text = ("The temperatures go %.2g K %s what the conditions allow (%s %g °C): the mesh is too coarse for how "
            "sharply the temperature changes there" % (
                worst, "below" if under >= over else "above", "the coldest is" if under >= over else "the hottest is",
                lo if under >= over else hi))
    if transient:
        text += (" in the first moments after a face's temperature or flux jumps. Use a finer mesh, or a longer "
                 "duration; the later steps are not affected")
    else:
        text += ". Use a finer mesh"
    return [text + "."]


# ----------------------------------------------------------------------
# probes
# ----------------------------------------------------------------------

@dataclass
class Probe:
    point: Vec
    nodes: Tuple[int, ...]  # the nodes its temperature is interpolated from
    weights: Tuple[float, ...]
    note: Optional[str] = None

    def value(self, temps: Dict[int, float]) -> float:
        return sum(w * temps[n] for n, w in zip(self.nodes, self.weights))


def _barycentric(p: Sequence[float], a: Vec, b: Vec, c: Vec, d: Vec) -> Optional[Tuple[float, float, float, float]]:
    ab, ac, ad, ap = fem._sub(b, a), fem._sub(c, a), fem._sub(d, a), fem._sub(p, a)
    det = fem._dot(ab, fem._cross(ac, ad))
    if abs(det) < 1e-30:
        return None
    l2 = fem._dot(ap, fem._cross(ac, ad)) / det
    l3 = fem._dot(ab, fem._cross(ap, ad)) / det
    l4 = fem._dot(ab, fem._cross(ac, ap)) / det
    return 1.0 - l2 - l3 - l4, l2, l3, l4


def locate_probes(mesh: fem.Mesh, points: Sequence[Sequence[float]], size: float) -> List[Probe]:
    """Where each point lies in the mesh: the tetrahedron that holds it and the weights of its ten nodes
    (quadratic interpolation). A point just outside the mesh (on a curved face) takes the nearest node; one
    further than an element away is refused."""
    best: List[Tuple[float, Optional[int], Tuple[float, ...]]] = [(-math.inf, None, ()) for _ in points]
    nodes = mesh.nodes
    for ti, tet in enumerate(mesh.tets):
        a, b, c, d = nodes[tet[0]], nodes[tet[1]], nodes[tet[2]], nodes[tet[3]]
        lo = [min(a[k], b[k], c[k], d[k]) for k in range(3)]
        hi = [max(a[k], b[k], c[k], d[k]) for k in range(3)]
        for k, p in enumerate(points):
            if best[k][0] >= 0.0:
                continue
            if any(p[i] < lo[i] - 1e-9 or p[i] > hi[i] + 1e-9 for i in range(3)):
                continue
            bary = _barycentric(p, a, b, c, d)
            if bary is not None and min(bary) > best[k][0]:
                best[k] = (min(bary), ti, bary)
    out: List[Probe] = []
    grid: Optional[fem.NodeGrid] = None
    for k, p in enumerate(points):
        inside, ti, bary = best[k]
        point = (float(p[0]), float(p[1]), float(p[2]))
        if ti is not None and inside >= -1e-6:
            l1, l2, l3, l4 = bary
            weights = (l1 * (2 * l1 - 1), l2 * (2 * l2 - 1), l3 * (2 * l3 - 1), l4 * (2 * l4 - 1),
                       4 * l1 * l2, 4 * l2 * l3, 4 * l3 * l1, 4 * l1 * l4, 4 * l2 * l4, 4 * l3 * l4)
            out.append(Probe(point, tuple(mesh.tets[ti]), weights))
            continue
        if grid is None:
            grid = fem.NodeGrid({n: nodes[n] for n in mesh.used_nodes()}, max(size, 1e-6))
        near = grid.nearest(point)
        dist = math.sqrt(fem._dist2(nodes[near], point)) if near is not None else math.inf
        if near is None or dist > size:
            raise ToolError("probes[%d] at [%s] is outside the part (%.3g mm from it). Give points inside the "
                            "solid or on its surface, in the document's global coordinates (mm)"
                            % (k + 1, ", ".join("%g" % c for c in point), dist))
        out.append(Probe(point, (near,), (1.0,), "taken at the nearest mesh node, %.2g mm away" % dist))
    return out


# ----------------------------------------------------------------------
# transient results
# ----------------------------------------------------------------------

def series(nodes: Sequence[int], blocks: Sequence[Tuple[float, array]], initial: float,
           probes: Sequence[Probe]) -> List[Dict[str, Any]]:
    """The time series: the start (everything at ``initial``) and one row per reported time with the
    lowest and highest temperature and the probes' temperatures."""
    index = {n: i for i, n in enumerate(nodes)}
    slots = [[(index[n], w) for n, w in zip(p.nodes, p.weights)] for p in probes]
    rows: List[Dict[str, Any]] = [{"time_s": 0.0, "min_c": round(initial, 3), "max_c": round(initial, 3)}]
    if probes:
        rows[0]["probes_c"] = [round(initial, 3) for _ in probes]
    for when, vals in blocks:
        row: Dict[str, Any] = {"time_s": fem.sig(when, 6), "min_c": round(min(vals), 3), "max_c": round(max(vals), 3)}
        if probes:
            row["probes_c"] = [round(sum(w * vals[i] for i, w in slot), 3) for slot in slots]
        rows.append(row)
    return rows


def first_crossing(times: Sequence[float], values: Sequence[float], target: float) -> Optional[float]:
    """The first time ``values`` reaches ``target`` (from either side), interpolated linearly between the
    samples; None when it never does."""
    if not values:
        return None
    if values[0] == target:
        return times[0]
    for k in range(1, len(values)):
        a, b = values[k - 1] - target, values[k] - target
        if b == 0 or (a < 0) != (b < 0):
            return times[k - 1] + (times[k] - times[k - 1]) * (a / (a - b))
    return None


def until(rows: Sequence[Dict[str, Any]], target: float, probe: Optional[int], cond: Conditions) -> Dict[str, Any]:
    """When ``target`` degrees C is first reached: at probe number ``probe`` (from 1), or anywhere in the
    part (its hottest point when the target is above the starting temperature, its coldest when below)."""
    times = [r["time_s"] for r in rows]
    start = rows[0]["max_c"]
    out: Dict[str, Any] = {"temperature_c": target}
    if probe is not None:
        values = [r["probes_c"][probe - 1] for r in rows]
        out["at"] = "probe %d" % probe
    else:
        rising = target >= start
        values = [r["max_c" if rising else "min_c"] for r in rows]
        out["at"] = "anywhere (the %s point of the part)" % ("hottest" if rising else "coldest")
        jump = [ft.temperature for ft in cond.temperatures
                if (ft.temperature >= target if rising else ft.temperature <= target)]
        if jump and target != start:
            out.update({"reached": True, "time_s": 0.0,
                        "note": "a face held at %g °C is there from the start; give until_probe to follow a "
                                "point of the part instead" % jump[0]})
            return out
    when = first_crossing(times, values, target)
    out["reached"] = when is not None
    if when is not None:
        out["time_s"] = fem.sig(when, 4)
    else:
        out["note"] = "not reached within %g s: %g °C at the end" % (times[-1], values[-1])
    return out


def steady_state(blocks: Sequence[Tuple[float, array]], initial: float, duration: float) -> Dict[str, Any]:
    """Whether the end of a transient analysis is close to the steady state: the temperatures' rate of
    change at the end (the largest anywhere, over the last reported step), carried on for another
    ``duration``, must be less than STEADY_SHARE of the largest change since the start. For an
    exponential approach that means within about 1 % of the final temperatures."""
    when, last = blocks[-1]
    if len(blocks) > 1:
        before_t, before = blocks[-2]
        step = max(abs(last[i] - before[i]) for i in range(len(last)))
    else:
        before_t = 0.0
        step = max(abs(v - initial) for v in last)
    changed = max(abs(v - initial) for v in last)
    dt = when - before_t
    rate = step / dt if dt > 0 else 0.0
    close = rate * duration <= STEADY_SHARE * changed or changed < 1e-6
    out: Dict[str, Any] = {"close": bool(close), "rate_k_per_s": fem.sig(rate, 3),
                           "largest_change_since_start_k": fem.sig(changed, 3)}
    if close:
        out["note"] = "at the end the temperatures hardly change any more: this is close to the steady state"
    else:
        out["note"] = ("at the end the temperatures still change by up to %.3g K per second: not a steady state "
                       "yet. Run longer, or analysis='steady' for the final temperatures" % rate)
    return out
