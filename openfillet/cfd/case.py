"""What a flow analysis solves, as plain data, and the OpenFOAM case for it.

Two kinds of analysis share everything but the mesh and the boundaries:

* **around**: a part in a stream. The part is turned into the stream's frame (x downstream, z up),
  a wind tunnel is built around it (:func:`plan_tunnel`) and the solver reports the forces on it.
* **through**: fluid inside a closed volume with inlets and outlets (:func:`plan_passage`); the
  solver reports pressures and flow rates at the openings.

Both are steady, incompressible and isothermal: ``simpleFoam`` on a hex-dominant mesh that
``blockMesh`` and ``snappyHexMesh`` cut around the surface, laminar or with the k-omega SST model
and wall functions. :func:`case_files` writes every dictionary; nothing here runs a program or
imports FreeCAD.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .fluids import Fluid
from .geometry import Vec

AROUND, THROUGH = "around", "through"
PART = "part"  # the surface's name in the mesher, and the part's patch in a flow around it
WALL, OUTSIDE = "wall", "outside"
GROUNDS = ("none", "fixed", "moving")

INTENSITY_STREAM = 0.01  # turbulence of an open stream or a good wind tunnel, as a share of the speed
VISCOSITY_RATIO = 10.0  # eddy viscosity of that stream over the fluid's own
INTENSITY_INLET = 0.05  # turbulence of the flow entering a passage
MIXING_LENGTH = 0.07  # its length scale as a share of the opening's diameter
C_MU = 0.09
LAMINAR_PIPE = 2300.0  # Reynolds number (on the hydraulic diameter) below which a passage's flow stays laminar
LAMINAR_BODY = 1000.0  # and for the flow around a body, on its size


@dataclass(frozen=True)
class Fineness:
    name: str
    surface_cells: int  # around: cells along the part's size at its surface
    passage_cells: int  # through: cells across the passage
    max_cells: int
    iterations: int  # at most this many solver iterations
    mesh_timeout: float  # seconds
    solve_timeout: float  # seconds


FINENESS: Dict[str, Fineness] = {
    "coarse": Fineness("coarse", 32, 10, 150000, 400, 300.0, 600.0),
    "medium": Fineness("medium", 64, 16, 600000, 600, 900.0, 2400.0),
    "fine": Fineness("fine", 128, 24, 2000000, 800, 2400.0, 7200.0),
}
DEFAULT_FINENESS = "medium"
SURFACE_CELLS_THIN = 3.0  # cells across a thin part's thickness, at least
OPENING_CELLS = 8.0  # cells across an opening, at least
MAX_OPENING_LEVEL = 3
CELLS_BETWEEN_LEVELS = 3


@dataclass
class Opening:
    """An inlet or outlet of a passage: one or more faces of the fluid volume."""

    name: str  # patch name: inlet_1, outlet_2
    kind: str  # "inlet" or "outlet"
    area: float  # m^2
    centre: Vec  # m
    normal: Vec  # out of the fluid
    flow_rate: Optional[float] = None  # m^3/s into the fluid (inlets)
    pressure: Optional[float] = None  # Pa, gauge static pressure (outlets)
    faces: Tuple[int, ...] = ()
    level: int = 0

    @property
    def diameter(self) -> float:
        """Diameter of the circle with the opening's area."""
        return math.sqrt(4.0 * self.area / math.pi)


@dataclass
class MeshPlan:
    lo: Vec
    hi: Vec
    divisions: Tuple[int, int, int]
    cell: float  # background cell size, m
    surface_cell: float  # cell size at the walls, m
    location: Vec  # a point in the fluid
    boxes: List[Tuple[Vec, Vec, int]] = field(default_factory=list)  # refinement regions: lo, hi, level
    levels: Dict[str, Tuple[int, int]] = field(default_factory=dict)  # surface region -> (min, max) level
    feature_level: int = 0
    estimated_cells: int = 0
    coarsened: bool = False  # the mesh is coarser than the fineness asks, to stay under its cell limit


@dataclass
class Setup:
    mode: str  # AROUND or THROUGH
    fluid: Fluid
    turbulent: bool
    mesh: MeshPlan
    speed: float = 0.0  # around: the stream's speed; through: the speed in the main inlet, m/s
    length: float = 0.0  # the length the Reynolds number is on, m
    ground: str = "none"
    openings: List[Opening] = field(default_factory=list)
    moment_point: Vec = (0.0, 0.0, 0.0)

    @property
    def reynolds(self) -> float:
        return self.speed * self.length / self.fluid.kinematic

    @property
    def walls(self) -> List[str]:
        """Patches the fluid pushes on."""
        return [PART] if self.mode == AROUND else [WALL]

    def patches(self) -> Dict[str, str]:
        """Patch name -> what it is: inlet, outlet, wall, slip, moving (a wall moving with the
        stream) or unused (the background mesh's own boundary, left without faces)."""
        if self.mode == AROUND:
            out = {"inlet": "inlet", "outlet": "outlet", "sides": "slip", PART: "wall"}
            if self.ground != "none":
                out["ground"] = "moving" if self.ground == "moving" else "wall"
            return out
        out = {OUTSIDE: "unused", WALL: "wall"}
        for o in self.openings:
            out[o.name] = o.kind
        return out


def turbulent_flow(reynolds: float, mode: str) -> bool:
    return reynolds >= (LAMINAR_BODY if mode == AROUND else LAMINAR_PIPE)


# ----------------------------------------------------------------------
# mesh plans
# ----------------------------------------------------------------------

def _grid(lo: Sequence[float], hi: Sequence[float], cell: float) -> Tuple[Vec, Vec, Tuple[int, int, int]]:
    """A box of whole cells around lo..hi, shifted by a fraction of a cell so that flat faces of the
    part on round coordinates do not fall on cell faces (which the mesher cuts badly)."""
    start = [lo[k] - (0.37 + 0.11 * k) * cell for k in range(3)]
    n = [max(2, int(math.ceil((hi[k] - start[k]) / cell + 0.21))) for k in range(3)]
    end = [start[k] + n[k] * cell for k in range(3)]
    return (start[0], start[1], start[2]), (end[0], end[1], end[2]), (n[0], n[1], n[2])


def _volume(lo: Sequence[float], hi: Sequence[float]) -> float:
    return max(0.0, hi[0] - lo[0]) * max(0.0, hi[1] - lo[1]) * max(0.0, hi[2] - lo[2])


def plan_tunnel(lo: Sequence[float], hi: Sequence[float], area: float, volume: float, fineness: Fineness,
                ground: str = "none", clearance: float = 0.0) -> MeshPlan:
    """The wind tunnel around a part whose bounding box, in the stream's frame, is ``lo``..``hi``
    (m), with surface ``area`` and ``volume``.

    The tunnel reaches 5 part sizes upstream and to the sides and 12 downstream, so the part blocks
    under 1 % of it. Cells are half a part size there and halve towards the part: in a box around the
    wake, a closer one, and at the surface, where ``fineness.surface_cells`` of them span the part.
    A thin part gets smaller surface cells; a mesh over the fineness's cell limit gets larger ones.
    With a ground, the tunnel's floor is ``clearance`` below the part's lowest point (or cuts just
    into it when the part stands on the ground)."""
    size = max(hi[k] - lo[k] for k in range(3))
    if size <= 0.0:
        raise ValueError("the part has no size")
    cell = size / 2.0
    level = max(3, int(round(math.log(fineness.surface_cells / 2.0, 2))))
    asked = level
    thickness = 2.0 * volume / area if area > 0 and volume > 0 else size
    thin = int(math.ceil(math.log(cell * SURFACE_CELLS_THIN / thickness, 2) - 1e-9))
    level = min(max(level, thin), asked + 2)

    floor: Optional[float] = None
    if ground != "none":
        floor = lo[2] - clearance if clearance > 0.0 else lo[2] + 0.3 * cell / 2 ** level
    tlo = [lo[0] - 5.0 * size, lo[1] - 5.0 * size, lo[2] - 5.0 * size if floor is None else floor]
    thi = [hi[0] + 12.0 * size, hi[1] + 5.0 * size, hi[2] + 5.0 * size]
    glo, ghi, n = _grid(tlo, thi, cell)
    if floor is not None:  # the floor is where it is asked, not shifted
        nz = max(2, int(math.ceil((thi[2] - floor) / cell)))
        glo, ghi, n = (glo[0], glo[1], floor), (ghi[0], ghi[1], floor + nz * cell), (n[0], n[1], nz)

    def around(front: float, back: float, side: float, lvl: int) -> Tuple[Vec, Vec, int]:
        blo = (lo[0] - front * size, lo[1] - side * size, max(glo[2], lo[2] - side * size))
        bhi = (hi[0] + back * size, hi[1] + side * size, hi[2] + side * size)
        return blo, bhi, lvl

    boxes = [around(1.5, 6.0, 1.5, 1), around(0.75, 3.0, 0.75, 2)]
    if level >= 5:
        boxes.append(around(0.3, 1.2, 0.3, 3))

    def estimate(lvl: int) -> int:
        cells = _volume(glo, ghi) / cell ** 3
        for blo, bhi, k in boxes:
            cells += _volume(blo, bhi) / cell ** 3 * (8 ** k - 8 ** (k - 1))
        for k in range(boxes[-1][2] + 1, lvl + 1):  # the shells of ever smaller cells around the surface
            cells += (CELLS_BETWEEN_LEVELS + 0.5) * area / (cell / 2 ** k) ** 2
        return int(cells)

    coarsened = False
    while estimate(level) > fineness.max_cells and level > boxes[-1][2] + 1:
        level -= 1
        coarsened = level < asked
    location = (lo[0] - 3.0 * size + 0.0137 * size, 0.5 * (lo[1] + hi[1]) + 0.0171 * size,
                hi[2] + 2.0 * size + 0.0193 * size)
    return MeshPlan(glo, ghi, n, cell, cell / 2 ** level, location, boxes, {PART: (level, level)}, level,
                    estimate(level), coarsened)


def plan_passage(lo: Sequence[float], hi: Sequence[float], area: float, volume: float,
                 openings: Sequence[Opening], fineness: Fineness, location: Sequence[float]) -> MeshPlan:
    """The mesh inside a closed fluid volume with bounding box ``lo``..``hi`` (m), surface ``area``
    and ``volume``; ``location`` is a point inside it.

    Cells are the same size throughout: the passage's hydraulic diameter (4 x volume / area)
    over ``fineness.passage_cells``, or larger to stay under the cell limit. Walls refine once more
    where they curve within a cell, and an opening too small for 8 cells across is refined until it
    has them (``Opening.level`` is set)."""
    if volume <= 0.0 or area <= 0.0:
        raise ValueError("the fluid volume has no size")
    hydraulic = 4.0 * volume / area
    cell = hydraulic / fineness.passage_cells
    limit = (volume / (0.8 * fineness.max_cells)) ** (1.0 / 3.0)
    coarsened = cell < limit
    cell = max(cell, limit)
    levels: Dict[str, Tuple[int, int]] = {WALL: (0, 1)}
    extra = 0.0
    for o in openings:
        need = int(math.ceil(math.log(max(1.0, OPENING_CELLS * cell / o.diameter), 2) - 1e-9))
        o.level = min(MAX_OPENING_LEVEL, max(0, need))
        levels[o.name] = (o.level, o.level)
        if o.level:
            extra += (CELLS_BETWEEN_LEVELS + 0.5) * 4.0 * o.area / (cell / 2 ** o.level) ** 2
    glo, ghi, n = _grid([lo[k] - cell for k in range(3)], [hi[k] + cell for k in range(3)], cell)
    feature_level = max([0] + [o.level for o in openings])
    loc = (location[0], location[1], location[2])
    return MeshPlan(glo, ghi, n, cell, cell, loc, [], levels, feature_level,
                    int(volume / cell ** 3 + extra), coarsened)


# ----------------------------------------------------------------------
# OpenFOAM dictionaries
# ----------------------------------------------------------------------

class Raw(str):
    """Text written into a dictionary as it is."""


def _value(v: Any) -> str:
    if isinstance(v, Raw):
        return str(v)
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        return "%.9g" % v
    if isinstance(v, str):
        return v
    if isinstance(v, (list, tuple)):
        return "(" + " ".join(_value(x) for x in v) + ")"
    raise TypeError("cannot write %r into an OpenFOAM dictionary" % (v,))


def render(entries: Dict[str, Any], depth: int = 0) -> str:
    """A dictionary's entries as OpenFOAM text. Nested dicts become sub-dictionaries, lists and
    tuples become ``(a b c)``, a list of dicts a list of dictionaries."""
    pad = "    " * depth
    out: List[str] = []
    for key, v in entries.items():
        if isinstance(v, dict):
            out.append("%s%s\n%s{\n%s%s}" % (pad, key, pad, render(v, depth + 1), pad))
        elif isinstance(v, list) and v and all(isinstance(x, dict) for x in v):
            items = "".join("%s    {\n%s%s    }\n" % (pad, render(x, depth + 2), pad) for x in v)
            out.append("%s%s\n%s(\n%s%s);" % (pad, key, pad, items, pad))
        else:
            out.append("%s%s %s;" % (pad, key, _value(v)))
    return "\n".join(out) + "\n"


def foam_file(cls: str, name: str, entries: Dict[str, Any], location: str = "") -> str:
    head: Dict[str, Any] = {"version": Raw("2.0"), "format": "ascii", "class": cls}
    if location:
        head["location"] = '"%s"' % location
    head["object"] = name
    return render({"FoamFile": head}) + "\n" + render(entries)


def block_mesh_dict(plan: MeshPlan, mode: str, ground: str = "none") -> str:
    lo, hi = plan.lo, plan.hi
    corners = [(lo[0], lo[1], lo[2]), (hi[0], lo[1], lo[2]), (hi[0], hi[1], lo[2]), (lo[0], hi[1], lo[2]),
               (lo[0], lo[1], hi[2]), (hi[0], lo[1], hi[2]), (hi[0], hi[1], hi[2]), (lo[0], hi[1], hi[2])]
    faces = {"xmin": "(0 4 7 3)", "xmax": "(1 2 6 5)", "ymin": "(0 1 5 4)", "ymax": "(3 7 6 2)",
             "zmin": "(0 3 2 1)", "zmax": "(4 5 6 7)"}
    if mode == AROUND:
        groups: Dict[str, Tuple[str, List[str]]] = {"inlet": ("patch", ["xmin"]), "outlet": ("patch", ["xmax"]),
                                                    "sides": ("patch", ["ymin", "ymax", "zmax"])}
        if ground == "none":
            groups["sides"][1].append("zmin")
        else:
            groups["ground"] = ("wall", ["zmin"])
    else:
        groups = {OUTSIDE: ("patch", list(faces))}
    boundary = [Raw("%s { type %s; faces (%s); }" % (name, kind, " ".join(faces[s] for s in sides)))
                for name, (kind, sides) in groups.items()]
    return foam_file("dictionary", "blockMeshDict", {
        "scale": 1,
        "vertices": Raw("(" + " ".join(_value(c) for c in corners) + ")"),
        "blocks": Raw("(hex (0 1 2 3 4 5 6 7) (%d %d %d) simpleGrading (1 1 1))" % plan.divisions),
        "edges": Raw("()"),
        "boundary": Raw("(" + " ".join(boundary) + ")"),
    })


QUALITY = {
    "maxNonOrtho": 65, "maxBoundarySkewness": 20, "maxInternalSkewness": 4, "maxConcave": 80, "minVol": 1e-30,
    "minTetQuality": 1e-15, "minArea": -1, "minTwist": 0.02, "minDeterminant": 0.001, "minFaceWeight": 0.05,
    "minVolRatio": 0.01, "minTriangleTwist": -1, "nSmoothScale": 4, "errorReduction": 0.75,
    "relaxed": {"maxNonOrtho": 75},
}
LAYERS_OFF = {  # no wall layers are added, but the mesher wants the dictionary
    "relativeSizes": True, "layers": {}, "expansionRatio": 1.2, "finalLayerThickness": 0.3, "minThickness": 0.1,
    "nGrow": 0, "featureAngle": 60, "nRelaxIter": 3, "nSmoothSurfaceNormals": 1, "nSmoothNormals": 3,
    "nSmoothThickness": 10, "maxFaceThicknessRatio": 0.5, "maxThicknessToMedialRatio": 0.3,
    "minMedialAxisAngle": 90, "nBufferCellsNoExtrude": 0, "nLayerIter": 50,
}


def snappy_dict(setup: Setup) -> str:
    plan = setup.mesh
    geometry: Dict[str, Any] = {}
    surface: Dict[str, Any] = {"type": "triSurfaceMesh", "name": PART}
    refinement: Dict[str, Any]
    if setup.mode == AROUND:
        refinement = {"level": plan.levels[PART], "patchInfo": {"type": "wall"}}
    else:
        names = [WALL] + [o.name for o in setup.openings]
        surface["regions"] = {n: {"name": n} for n in names}
        refinement = {"level": plan.levels[WALL], "patchInfo": {"type": "wall"}, "regions": {
            n: {"level": plan.levels[n], "patchInfo": {"type": "wall" if n == WALL else "patch"}} for n in names}}
    geometry[PART + ".stl"] = surface
    regions: Dict[str, Any] = {}
    for i, (lo, hi, level) in enumerate(plan.boxes):
        geometry["box%d" % (i + 1)] = {"type": "searchableBox", "min": lo, "max": hi}
        regions["box%d" % (i + 1)] = {"mode": "inside", "levels": Raw("((1e15 %d))" % level)}
    return foam_file("dictionary", "snappyHexMeshDict", {
        "castellatedMesh": True, "snap": True, "addLayers": False,
        "geometry": geometry,
        "castellatedMeshControls": {
            "maxLocalCells": 4 * max(plan.estimated_cells, 100000),
            "maxGlobalCells": 4 * max(plan.estimated_cells, 100000),
            "minRefinementCells": 10, "maxLoadUnbalance": 0.1, "nCellsBetweenLevels": CELLS_BETWEEN_LEVELS,
            "features": [{"file": '"%s.eMesh"' % PART, "level": plan.feature_level}],
            "refinementSurfaces": {PART: refinement},
            "resolveFeatureAngle": 30,
            "refinementRegions": regions,
            "locationInMesh": plan.location,
            "allowFreeStandingZoneFaces": True,
        },
        "snapControls": {"nSmoothPatch": 3, "tolerance": 2.0, "nSolveIter": 30, "nRelaxIter": 5,
                         "nFeatureSnapIter": 10, "implicitFeatureSnap": False, "explicitFeatureSnap": True,
                         "multiRegionFeatureSnap": setup.mode == THROUGH},
        "addLayersControls": LAYERS_OFF,
        "meshQualityControls": QUALITY,
        "mergeTolerance": 1e-6,
    })


def stream_turbulence(setup: Setup) -> Tuple[float, float]:
    """(k, omega) of the flow that enters: m^2/s^2 and 1/s."""
    nu = setup.fluid.kinematic
    if setup.mode == AROUND:
        k = 1.5 * (INTENSITY_STREAM * setup.speed) ** 2
        return k, k / (VISCOSITY_RATIO * nu)
    k = 1.5 * (INTENSITY_INLET * max(setup.speed, 1e-6)) ** 2
    return k, math.sqrt(k) / (C_MU ** 0.25 * MIXING_LENGTH * max(setup.length, 1e-9))


def _field(name: str, cls: str, dimensions: str, internal: Any, boundary: Dict[str, Any]) -> str:
    uniform = Raw("uniform %s" % _value(internal))
    return foam_file(cls, name, {"dimensions": Raw(dimensions), "internalField": uniform, "boundaryField": boundary},
                     "0")


def _uniform(v: Any) -> Raw:
    return Raw("uniform %s" % _value(v))


def fields(setup: Setup) -> Dict[str, str]:
    """The files of the ``0`` folder: starting values and boundary conditions. Pressures are divided
    by the density (m^2/s^2), as the incompressible solver takes them.

    A passage's inlets are given by their flow rate and its outlets by their pressure: the pair the
    solver is stable with. The flow starts from the uniform stream (a potential-flow start gives the
    turbulence model velocities it takes hundreds of iterations to recover from)."""
    rho = setup.fluid.density
    k0, w0 = stream_turbulence(setup)
    stream = (setup.speed, 0.0, 0.0) if setup.mode == AROUND else (0.0, 0.0, 0.0)
    zero = (0.0, 0.0, 0.0)
    by_name = {o.name: o for o in setup.openings}
    u: Dict[str, Any] = {}
    p: Dict[str, Any] = {}
    k: Dict[str, Any] = {}
    w: Dict[str, Any] = {}
    nut: Dict[str, Any] = {}
    for name, kind in setup.patches().items():
        o = by_name.get(name)
        nut[name] = {"type": "calculated", "value": _uniform(0.0)}
        if kind == "inlet":
            if o is None:  # the tunnel's inlet
                u[name] = {"type": "fixedValue", "value": _uniform(stream)}
                p[name] = {"type": "zeroGradient"}
                k[name] = {"type": "fixedValue", "value": _uniform(k0)}
                w[name] = {"type": "fixedValue", "value": _uniform(w0)}
                continue
            if o.flow_rate is None:
                raise ValueError("%s needs a flow rate" % name)
            u[name] = {"type": "flowRateInletVelocity", "volumetricFlowRate": float(o.flow_rate),
                       "value": _uniform(zero)}
            p[name] = {"type": "zeroGradient"}
            k[name] = {"type": "turbulentIntensityKineticEnergyInlet", "intensity": INTENSITY_INLET,
                       "value": _uniform(k0)}
            w[name] = {"type": "turbulentMixingLengthFrequencyInlet", "mixingLength": MIXING_LENGTH * o.diameter,
                       "value": _uniform(w0)}
        elif kind == "outlet":
            static = float(o.pressure or 0.0) / rho if o is not None else 0.0
            u[name] = {"type": "inletOutlet", "inletValue": _uniform(zero), "value": _uniform(stream)}
            p[name] = {"type": "fixedValue", "value": _uniform(static)}
            k[name] = {"type": "inletOutlet", "inletValue": _uniform(k0), "value": _uniform(k0)}
            w[name] = {"type": "inletOutlet", "inletValue": _uniform(w0), "value": _uniform(w0)}
        elif kind == "slip":
            u[name] = {"type": "slip"}
            p[name] = k[name] = w[name] = {"type": "zeroGradient"}
        elif kind in ("wall", "moving"):
            u[name] = {"type": "fixedValue", "value": _uniform(stream)} if kind == "moving" else {"type": "noSlip"}
            p[name] = {"type": "zeroGradient"}
            k[name] = {"type": "kqRWallFunction", "value": _uniform(k0)}
            w[name] = {"type": "omegaWallFunction", "value": _uniform(w0)}
            nut[name] = {"type": "nutUSpaldingWallFunction", "value": _uniform(0.0)}
        else:  # unused
            u[name] = {"type": "noSlip"}
            p[name] = k[name] = w[name] = {"type": "zeroGradient"}
    out = {"0/U": _field("U", "volVectorField", "[0 1 -1 0 0 0 0]", stream, u),
           "0/p": _field("p", "volScalarField", "[0 2 -2 0 0 0 0]", 0.0, p)}
    if setup.turbulent:
        out["0/k"] = _field("k", "volScalarField", "[0 2 -2 0 0 0 0]", k0, k)
        out["0/omega"] = _field("omega", "volScalarField", "[0 0 -1 0 0 0 0]", w0, w)
        out["0/nut"] = _field("nut", "volScalarField", "[0 2 -1 0 0 0 0]", 0.0, nut)
    return out


def control_dict(end: int) -> str:
    """Run from the newest time folder to iteration ``end`` and write the fields there. The solver
    is run in batches (the tool reads each batch's fields to see whether the flow has settled), so
    it has no function objects: see :mod:`results`."""
    return foam_file("dictionary", "controlDict", {
        "application": "simpleFoam", "startFrom": "latestTime", "startTime": 0, "stopAt": "endTime",
        "endTime": int(end), "deltaT": 1, "writeControl": "timeStep", "writeInterval": int(end),
        "purgeWrite": 0, "writeFormat": "ascii", "writePrecision": 8, "writeCompression": "off",
        "timeFormat": "general", "timePrecision": 8, "runTimeModifiable": False,
    }, "system")


def fv_schemes(turbulent: bool) -> str:
    div: Dict[str, Any] = {"default": "none",
                           "div(phi,U)": Raw("bounded Gauss linearUpwind grad(U)"),
                           "div((nuEff*dev2(T(grad(U)))))": Raw("Gauss linear")}
    if turbulent:
        div["div(phi,k)"] = Raw("bounded Gauss upwind")
        div["div(phi,omega)"] = Raw("bounded Gauss upwind")
    entries: Dict[str, Any] = {
        "ddtSchemes": {"default": "steadyState"},
        "gradSchemes": {"default": Raw("Gauss linear"), "grad(U)": Raw("cellLimited Gauss linear 1")},
        "divSchemes": div,
        "laplacianSchemes": {"default": Raw("Gauss linear limited corrected 0.5")},
        "interpolationSchemes": {"default": "linear"},
        "snGradSchemes": {"default": Raw("limited corrected 0.5")},
        "wallDist": {"method": "meshWave"},
    }
    return foam_file("dictionary", "fvSchemes", entries, "system")


def fv_solution() -> str:
    """SIMPLE with consistent pressure-velocity coupling (SIMPLEC), which needs little relaxation.
    The residual limits are far below what the tool's own check of the forces and pressures stops
    at, so the solver does not stop early by itself.

    ``cache { grad(U); }`` makes the solver keep the velocity gradient until the velocity changes,
    instead of working it out again for each term that uses it. It is here for one build, the
    openfoam 2412 package of conda-forge, which computes wrongly without it: the viscous term of
    the momentum equation transposes the gradient, OpenFOAM transposes a temporary field in place,
    and that build's code for doing so leaves one component of every other cell as it was (a quarter
    too much viscous drag in a duct, a pipe's pressure drop 17 to 24 % too high). A kept gradient
    is not a temporary, so its transpose goes into a new field, which the build gets right: its
    results are then those of openfoam.com's own v2412 to the last digit. Builds that were right
    without the entry (Ubuntu's v1912, openfoam.com's v2412) give the same numbers with it, digit
    for digit; only in a turbulent passage does the first iteration differ, and the pressures and
    flows end within 0.001 % of each other. The solver also takes about 15 % less time.
    :mod:`selfcheck` tries every installation with these settings, so a build that they do not
    put right is still refused."""
    smooth = {"solver": "smoothSolver", "smoother": "symGaussSeidel", "tolerance": 1e-9, "relTol": 0.1}
    multigrid = {"solver": "GAMG", "smoother": "GaussSeidel", "tolerance": 1e-8, "relTol": 0.05}
    return foam_file("dictionary", "fvSolution", {
        "solvers": {"p": multigrid, '"(U|k|omega)"': smooth},
        "SIMPLE": {"nNonOrthogonalCorrectors": 1, "consistent": True,
                   "residualControl": {"p": 1e-7, "U": 1e-8, '"(k|omega)"': 1e-8}},
        "relaxationFactors": {"equations": {"U": 0.9, '"(k|omega)"': 0.7}},
        "cache": {"grad(U)": Raw("")},  # needed by conda-forge's openfoam 2412: see above
    }, "system")


def case_files(setup: Setup, end: int) -> Dict[str, str]:
    """Every dictionary of the case (path in the case folder -> text). The surface
    (``constant/triSurface/part.stl`` and ``part.eMesh``) comes from :mod:`geometry`."""
    files = {
        "system/blockMeshDict": block_mesh_dict(setup.mesh, setup.mode, setup.ground),
        "system/snappyHexMeshDict": snappy_dict(setup),
        "system/controlDict": control_dict(end),
        "system/fvSchemes": fv_schemes(setup.turbulent),
        "system/fvSolution": fv_solution(),
        "constant/transportProperties": foam_file("dictionary", "transportProperties", {
            "transportModel": "Newtonian", "nu": float(setup.fluid.kinematic)}, "constant"),
        "constant/turbulenceProperties": foam_file("dictionary", "turbulenceProperties", (
            {"simulationType": "RAS", "RAS": {"RASModel": "kOmegaSST", "turbulence": True, "printCoeffs": False}}
            if setup.turbulent else {"simulationType": "laminar"}), "constant"),
    }
    files.update(fields(setup))
    return files
