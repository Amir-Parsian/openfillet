"""A check that an OpenFOAM installation's flow solver computes correctly, before its numbers are used.

OpenFOAM comes in many builds, and a build can mesh and run like any other and still be wrong. The
openfoam 2412 package of conda-forge was, with the solver settings this tool had at first: it put
about a quarter too much viscous drag on a flow and returned a lopsided solution in a symmetric duct,
while the same release as openfoam.com builds it was right. Every pressure drop and friction force
came out wrong, and nothing said so. The settings now avoid that build's fault (see
:func:`case.fv_solution`) and it passes; the check is what tells when another build has one.

So the solver is first given a flow whose answer is known exactly: a liquid moving slowly along a
square duct of box cells. Where the flow no longer changes along the duct, every cell is in balance
between the pressure gradient and the viscous pull of its four neighbours across the stream (a wall
is a neighbour at rest, half a cell away), and the speeds are the same seen from either pair of
walls. A correct build meets both to a fraction of a percent, whatever its release. The check takes
a second or two and is made once per installation and session."""

import math
import os
from typing import Callable, Dict, List, Optional, Tuple

from . import openfoam, results
from .case import Raw, control_dict, foam_file, fv_schemes, fv_solution

SIDE = 0.02  # m: the duct's width and height
LENGTH = 0.12  # m
CELLS = (24, 8, 8)  # along the duct, across, across
SPEED = 0.001  # m/s at the inlet: a Reynolds number of 20, so the flow is developed well before the end
NU = 1e-6  # m^2/s
ITERATIONS = 400
TIMEOUT = 120.0  # seconds, for each of the two programs
TOLERANCE = 0.05  # of the pressure gradient, in a cell's balance; a correct build is within 0.001
LOPSIDED = 0.02  # of the highest speed, between the two directions across the duct

Grid = List[List[List[float]]]  # a value per cell: [along][across y][across z]

_checked: Dict[openfoam.Install, Optional[str]] = {}  # installation -> what is wrong with it, or None


def case_files() -> Dict[str, str]:
    """The duct as an OpenFOAM case (path in the case folder -> text)."""
    nx, ny, nz = CELLS
    corners = [(x, y, z) for z in (0.0, SIDE) for y, x in ((0.0, 0.0), (0.0, LENGTH), (SIDE, LENGTH), (SIDE, 0.0))]
    mesh = foam_file("dictionary", "blockMeshDict", {
        "scale": 1,
        "vertices": [list(c) for c in corners],
        "blocks": Raw("( hex (0 1 2 3 4 5 6 7) (%d %d %d) simpleGrading (1 1 1) )" % (nx, ny, nz)),
        "edges": Raw("()"),
        "boundary": Raw("(\n"
                        "    inlet { type patch; faces ( (0 4 7 3) ); }\n"
                        "    outlet { type patch; faces ( (1 2 6 5) ); }\n"
                        "    wall { type wall; faces ( (0 1 5 4) (3 7 6 2) (0 3 2 1) (4 5 6 7) ); }\n"
                        ")"),
    }, "system")
    stream = Raw("uniform (%g 0 0)" % SPEED)
    return {
        "system/blockMeshDict": mesh,
        "system/controlDict": control_dict(ITERATIONS),
        "system/fvSchemes": fv_schemes(False),
        "system/fvSolution": fv_solution(),
        "constant/transportProperties": foam_file("dictionary", "transportProperties", {
            "transportModel": "Newtonian", "nu": NU}, "constant"),
        "constant/turbulenceProperties": foam_file("dictionary", "turbulenceProperties", {
            "simulationType": "laminar"}, "constant"),
        "0/U": foam_file("volVectorField", "U", {
            "dimensions": Raw("[0 1 -1 0 0 0 0]"), "internalField": stream,
            "boundaryField": {"inlet": {"type": "fixedValue", "value": stream},
                              "outlet": {"type": "zeroGradient"},
                              "wall": {"type": "noSlip"}}}, "0"),
        "0/p": foam_file("volScalarField", "p", {
            "dimensions": Raw("[0 2 -2 0 0 0 0]"), "internalField": Raw("uniform 0"),
            "boundaryField": {"inlet": {"type": "zeroGradient"},
                              "outlet": {"type": "fixedValue", "value": Raw("uniform 0")},
                              "wall": {"type": "zeroGradient"}}}, "0"),
    }


def read_duct(case: str) -> Tuple[Grid, Grid]:
    """(speed along the duct, pressure) of the newest time folder, per cell of the duct's grid."""
    nx, ny, nz = CELLS
    mesh = results.read_mesh(case)
    if mesh.cells != nx * ny * nz:
        raise results.ResultError("the check's mesh has %d cells, not %d" % (mesh.cells, nx * ny * nz))
    times = results.time_folders(case)
    if not times or times[-1][0] <= 0:
        raise results.ResultError("the solver wrote no result for the check")
    fields = results.read_time(case, times[-1][1], ("p", "U"))
    centres = results.cell_centres(mesh, range(mesh.cells))
    u: Grid = [[[0.0] * nz for _ in range(ny)] for _ in range(nx)]
    p: Grid = [[[0.0] * nz for _ in range(ny)] for _ in range(nx)]
    for c in range(mesh.cells):
        x, y, z = centres[c]
        i = min(nx - 1, max(0, int(x / LENGTH * nx)))
        j = min(ny - 1, max(0, int(y / SIDE * ny)))
        k = min(nz - 1, max(0, int(z / SIDE * nz)))
        u[i][j][k] = fields["U"].cell(c)[0]
        p[i][j][k] = fields["p"].cell(c)
    return u, p


def judge(u: Grid, p: Grid) -> Optional[str]:
    """What is wrong with a solved duct, or None when it is in balance."""
    nx, ny, nz = CELLS
    i = (3 * nx) // 4  # the flow is developed here
    h = SIDE / ny

    def mean(layer: List[List[float]]) -> float:
        return sum(sum(row) for row in layer) / (ny * nz)

    gradient = (mean(p[i + 2]) - mean(p[i - 2])) / (4.0 * LENGTH / nx)  # of p / density, negative along the flow
    section = u[i]
    top = max(max(row) for row in section)
    if not gradient < 0.0 or not top > 0.0 or any(math.isnan(v) for row in section for v in row):
        return "it found no flow along a duct with a given inflow"
    worst = lopsided = 0.0
    for j in range(ny):
        for k in range(nz):
            here = section[j][k]
            pull = 0.0
            for dj, dk in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                jj, kk = j + dj, k + dk
                inside = 0 <= jj < ny and 0 <= kk < nz
                pull += (section[jj][kk] - here) if inside else -2.0 * here
            worst = max(worst, abs(NU * pull / (h * h) / gradient - 1.0))
            if ny == nz:
                lopsided = max(lopsided, abs(here - section[k][j]) / top)
    if worst <= TOLERANCE and lopsided <= LOPSIDED:
        return None
    found = "the viscous forces it computes are off by up to %.0f %% of the pressure gradient" % (100.0 * worst)
    if lopsided > LOPSIDED:
        found += " and the flow comes out lopsided (by %.0f %% of its speed) in a symmetric duct" % (100.0 * lopsided)
    return found


FAILED = ("this OpenFOAM build (%s, %s) fails a check of its flow solver: in slow flow along a square duct, where "
          "the answer is known exactly, %s. Its pressure drops and forces cannot be trusted, so the analysis was "
          "not run. Install another build (the distribution's own package, or one from openfoam.com), or point "
          "%s at another installation")


def verify(install: openfoam.Install, folder: str, cancelled: Optional[Callable[[], bool]] = None,
           runner: Callable[..., Tuple[str, float]] = openfoam.run) -> None:
    """FoamError when the installation's solver gets the duct wrong. ``folder`` is a new folder to
    solve it in. An installation is checked once; later calls answer from that."""
    if install not in _checked:
        _checked[install] = _solve(install, folder, cancelled, runner)
    wrong = _checked[install]
    if wrong:
        raise openfoam.FoamError(wrong)


def _solve(install: openfoam.Install, folder: str, cancelled: Optional[Callable[[], bool]],
           runner: Callable[..., Tuple[str, float]]) -> Optional[str]:
    for name, text in case_files().items():
        path = os.path.join(folder, *name.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
    env = openfoam.environment(install)
    try:
        out = runner(openfoam.command(install, "blockMesh", [], folder), folder, "blockMesh", TIMEOUT, cancelled,
                     env=env)[0]
    except openfoam.Stopped:
        raise
    except openfoam.FoamError:
        openfoam.check_release(openfoam.head(folder, "blockMesh"))  # the wrong OpenFOAM is the likelier reason
        raise
    version = openfoam.check_release(openfoam.head(folder, "blockMesh") or out)
    runner(openfoam.command(install, openfoam.SOLVER, [], folder), folder, openfoam.SOLVER, TIMEOUT, cancelled,
           env=env)
    wrong = judge(*read_duct(folder))
    if wrong is None:
        return None
    return FAILED % (version or "release unknown", install.describe(), wrong, openfoam.ENV_VAR)
