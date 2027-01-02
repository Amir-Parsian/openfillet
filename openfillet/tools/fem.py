"""Linear static stress analysis (FEA) without FreeCAD: meshing input, solver input, results.

The ``analyze_stress`` tool (:mod:`openfillet.tools.fem_tools`) exports the part as BREP and
everything else happens here, in plain Python, so it can be tested without FreeCAD:

1. **Mesh** with the Gmsh executable: :func:`gmsh_script` writes a ``.geo`` file that merges the
   BREP, puts every face in a physical surface whose number is the FreeCAD face number (Gmsh and
   FreeCAD both number faces in Open CASCADE's map order, which is how FreeCAD's own FEM workbench
   names faces for Gmsh) and asks for second-order tetrahedra. :func:`read_msh` reads the ASCII
   ``.msh`` (format 2.2) file into a :class:`Mesh`: nodes, 10-node tetrahedra in CalculiX order,
   and 6-node boundary triangles with their face number and outward normal.
2. **Loads** become nodal forces (:func:`nodal_loads`): a uniform traction on a 6-node triangle is
   carried by its mid-side nodes only, a third each (the consistent load vector), so a force spread
   over faces is statically exact. Supports fix every node of the chosen faces.
3. **Solve** with CalculiX (``ccx``): :func:`ccx_input` writes the ``.inp`` file (C3D10 elements,
   linear elastic material, optional gravity, nodal stress and displacement output, reaction totals).
4. **Results**: :func:`read_frd` reads displacements and nodal stresses from the ``.frd`` file,
   :func:`read_reaction_totals` the support reaction from the ``.dat`` file, and :func:`summarize`
   turns them into what the model reports: peak von Mises stress and displacement with their
   location and nearest face, the safety factor against yield, and an equilibrium check.

Units throughout: mm, N, MPa (N/mm^2), tonne/mm^3 for density (what CalculiX expects with mm and N).
"""

from __future__ import annotations

import math
import os
import re
import shutil
import subprocess
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

from .registry import ToolError

Vec = Tuple[float, float, float]

GRAVITY_MM_S2 = 9810.0
KG_M3_TO_T_MM3 = 1e-12  # 1 kg/m^3 = 1e-12 tonne/mm^3

# Mesh fineness: target element size as a fraction of the bounding-box diagonal, a cap relative to
# the part's typical wall thickness (2 * volume / area), the most nodes allowed, and time limits.
@dataclass(frozen=True)
class Fineness:
    name: str
    diagonal_divisions: float  # element size <= diagonal / this
    per_thickness: float  # element size <= typical wall thickness / this (elements through a wall)
    max_nodes: int
    mesh_timeout: float  # seconds
    solve_timeout: float  # seconds


FINENESS: Dict[str, Fineness] = {
    "coarse": Fineness("coarse", 12.0, 1.0, 20000, 60.0, 120.0),
    "medium": Fineness("medium", 25.0, 1.5, 80000, 180.0, 300.0),
    "fine": Fineness("fine", 50.0, 2.5, 200000, 420.0, 900.0),
}
DEFAULT_FINENESS = "medium"
CURVATURE_ELEMENTS = 12  # elements per full circle on curved faces


# ----------------------------------------------------------------------
# finding the programs
# ----------------------------------------------------------------------

INSTALL_HELP = {
    "ccx": (
        "CalculiX (ccx), the solver FreeCAD's FEM workbench uses, was not found. Install it, then run the "
        "analysis again: with conda (FreeCAD from conda-forge) 'conda install -c conda-forge calculix' in "
        "FreeCAD's environment; the FreeCAD AppImage and the Windows and macOS FreeCAD downloads include it; "
        "on Debian/Ubuntu 'sudo apt install calculix-ccx', Fedora 'sudo dnf install calculix-ccx', Arch "
        "'calculix' (AUR), Homebrew 'brew install calculix-ccx'. If it is installed somewhere else, set its "
        "path in FreeCAD (Preferences > FEM > CalculiX) or in the OPENFILLET_CCX environment variable."),
    "gmsh": (
        "Gmsh, the mesher FreeCAD's FEM workbench uses, was not found. Install it, then run the analysis "
        "again: with conda 'conda install -c conda-forge gmsh' in FreeCAD's environment; the FreeCAD "
        "AppImage and the Windows and macOS FreeCAD downloads include it; on Debian/Ubuntu "
        "'sudo apt install gmsh', Fedora 'sudo dnf install gmsh', Homebrew 'brew install gmsh'. If it is "
        "installed somewhere else, set its path in FreeCAD (Preferences > FEM > Gmsh) or in the "
        "OPENFILLET_GMSH environment variable."),
}
ENV_VARS = {"ccx": "OPENFILLET_CCX", "gmsh": "OPENFILLET_GMSH"}


def executable_names(program: str, windows: Optional[bool] = None) -> List[str]:
    windows = (os.name == "nt") if windows is None else windows
    names = [program + ".exe", program] if windows else [program]
    if program == "ccx":
        # some packages install only a versioned name (ccx_2.21) or the static build
        names += [n.replace("ccx", "ccx_static") for n in names]
    return names


def _usable(path: str) -> bool:
    return bool(path) and os.path.isfile(path) and os.access(path, os.X_OK)


def find_program(program: str, preferred: Optional[str] = None, search_dirs: Sequence[str] = (),
                 environ: Optional[Dict[str, str]] = None, which: Callable[[str], Optional[str]] = shutil.which,
                 windows: Optional[bool] = None) -> Optional[str]:
    """Where ``program`` ("ccx" or "gmsh") is, like FreeCAD looks for it, or None.

    Order: the OPENFILLET_CCX / OPENFILLET_GMSH environment variable, ``preferred`` (FreeCAD's FEM
    preference, when the user set a path there), next to FreeCAD (``search_dirs``: its ``bin``
    folder, the folder of its Python; the AppImage and the Windows and conda builds keep ccx and
    gmsh there), then PATH. In each folder versioned names such as ``ccx_2.21`` are accepted too."""
    environ = os.environ if environ is None else environ
    names = executable_names(program, windows)
    candidates: List[str] = []
    env_path = (environ.get(ENV_VARS[program]) or "").strip()
    if env_path:
        candidates.append(env_path)
    if preferred:
        candidates.append(preferred)
    for path in candidates:
        if _usable(path):
            return path
    for d in search_dirs:
        if not d or not os.path.isdir(d):
            continue
        for n in names:
            p = os.path.join(d, n)
            if _usable(p):
                return p
        versioned = sorted(f for f in os.listdir(d) if re.match(r"^%s_\d+(\.\d+)*(\.exe)?$" % program, f))
        for f in reversed(versioned):
            p = os.path.join(d, f)
            if _usable(p):
                return p
    for n in names:
        p = which(n)
        if p:
            return p
    return None


def require_program(program: str, **kw: Any) -> str:
    path = find_program(program, **kw)
    if not path:
        raise ToolError(INSTALL_HELP[program])
    return path


# ----------------------------------------------------------------------
# meshing
# ----------------------------------------------------------------------

def element_size(fineness: Fineness, diagonal: float, volume: float, area: float) -> float:
    """Target element size in mm for a part with this bounding-box diagonal, volume and surface area."""
    size = diagonal / fineness.diagonal_divisions
    if volume > 0 and area > 0:
        thickness = 2.0 * volume / area  # a plate's thickness, a third of a cube's side
        size = min(size, thickness / fineness.per_thickness)
    return max(size, diagonal * 1e-4, 1e-6)


def gmsh_script(brep_path: str, faces: int, size: float, size_min: Optional[float] = None,
                threads: int = 1, refine: Optional[Tuple[Sequence[int], float]] = None,
                refine_edges: Sequence[int] = (), refine_points: Sequence[Sequence[float]] = ()) -> str:
    """A Gmsh ``.geo`` script that meshes the BREP in second-order tetrahedra.

    Every face is its own physical surface numbered like FreeCAD's ``FaceN``; the healing options are
    off so that Gmsh keeps Open CASCADE's face order (as FreeCAD's FEM workbench does)."""
    size_min = size / 20.0 if size_min is None else size_min
    lines = [
        "// written by OpenFillet (analyze_stress)",
        "Geometry.OCCFixDegenerated = 0;",
        "Geometry.OCCFixSmallEdges = 0;",
        "Geometry.OCCFixSmallFaces = 0;",
        "Geometry.OCCSewFaces = 0;",
        "Geometry.OCCMakeSolids = 0;",
        "Merge \"%s\";" % brep_path.replace("\\", "/").replace('"', '\\"'),
        "Mesh.CharacteristicLengthMax = %.6g;" % size,
        "Mesh.CharacteristicLengthMin = %.6g;" % size_min,
        "Mesh.MeshSizeFromCurvature = %d;" % CURVATURE_ELEMENTS,
        "Mesh.CharacteristicLengthExtendFromBoundary = 1;",
        "Mesh.ElementOrder = 2;",
        "Mesh.SecondOrderLinear = 0;",
        "Mesh.HighOrderOptimize = 0;",
        "Mesh.Algorithm = 6;",
        "Mesh.Algorithm3D = 1;",
        "Mesh.Optimize = 1;",
        "Mesh.OptimizeNetgen = 0;",
        "Mesh.MaxNumThreads3D = %d;" % max(1, int(threads)),
        "Mesh.MshFileVersion = 2.2;",
        "Mesh.Binary = 0;",
        "Mesh.SaveAll = 0;",
        "Physical Volume(1) = Volume{:};",
    ]
    for i in range(1, faces + 1):
        lines.append("Physical Surface(%d) = {%d};" % (i, i))
    if refine and (refine[0] or refine_edges or refine_points):
        # smaller elements on the chosen faces, edges and points, growing back to the general size over a
        # few elements: a Distance and a Threshold field for each kind, and the smallest of them
        fine = min(size, max(float(refine[1]), size_min))
        groups = []
        if refine[0]:
            groups.append("Field[%d].SurfacesList = {%s};" % (1, ", ".join(str(int(f)) for f in refine[0])))
        if refine_edges:
            groups.append("Field[%d].CurvesList = {%s};" % (1, ", ".join(str(int(e)) for e in refine_edges)))
        if refine_points:
            tags = []
            for k, pt in enumerate(refine_points):
                tag = REFINE_POINT_TAG + k
                lines.append("Point(%d) = {%.9g, %.9g, %.9g};" % (tag, pt[0], pt[1], pt[2]))
                tags.append(str(tag))
            groups.append("Field[%d].PointsList = {%s};" % (1, ", ".join(tags)))
        thresholds = []
        for k, group in enumerate(groups):
            d, th = 2 * k + 1, 2 * k + 2
            lines += [
                "Field[%d] = Distance;" % d,
                group.replace("Field[1]", "Field[%d]" % d),
                "Field[%d].Sampling = 20;" % d,
                "Field[%d] = Threshold;" % th,
                "Field[%d].InField = %d;" % (th, d),
                "Field[%d].SizeMin = %.6g;" % (th, fine),
                "Field[%d].SizeMax = %.6g;" % (th, size),
                "Field[%d].DistMin = %.6g;" % (th, fine),
                "Field[%d].DistMax = %.6g;" % (th, fine + REFINE_GROWTH * (size - fine) + size),
            ]
            thresholds.append(th)
        if len(thresholds) == 1:
            lines.append("Background Field = %d;" % thresholds[0])
        else:
            top = 2 * len(groups) + 1
            lines += ["Field[%d] = Min;" % top, "Field[%d].FieldsList = {%s};" % (top, ", ".join(
                str(t) for t in thresholds)), "Background Field = %d;" % top]
    return "\n".join(lines) + "\n"


REFINE_GROWTH = 3.0  # refined elements grow back to the general size over this many elements
REFINE_FACTOR = 3.0  # default: elements this many times smaller on refined faces
REFINE_POINT_TAG = 900001  # Gmsh tags of the free points that refine_points measures from


@dataclass
class Mesh:
    """A second-order tetrahedral mesh and its boundary.

    ``tets`` hold 10 node ids in CalculiX (Abaqus C3D10) order: 4 corners, then the mid-side nodes of
    edges 1-2, 2-3, 3-1, 1-4, 2-4, 3-4. ``tris`` hold 6 node ids (3 corners, then mid-sides of 1-2,
    2-3, 3-1), oriented with an outward normal, and ``tri_face`` the FreeCAD face number (1-based)
    each boundary triangle lies on."""

    nodes: Dict[int, Vec] = field(default_factory=dict)
    tets: List[Tuple[int, ...]] = field(default_factory=list)
    tris: List[Tuple[int, ...]] = field(default_factory=list)
    tri_face: List[int] = field(default_factory=list)
    volumes: int = 0

    def face_nodes(self, faces: Iterable[int]) -> List[int]:
        wanted = set(faces)
        out = set()
        for t, f in zip(self.tris, self.tri_face):
            if f in wanted:
                out.update(t)
        return sorted(out)

    def used_nodes(self) -> List[int]:
        used = set()
        for t in self.tets:
            used.update(t)
        return sorted(used)

    def faces(self) -> List[int]:
        return sorted(set(self.tri_face))


# Gmsh element types
_GMSH_TRI6, _GMSH_TET10 = 9, 11
_TET_EDGES = ((0, 1), (1, 2), (2, 0), (0, 3), (1, 3), (2, 3))  # CalculiX mid-side order
_TET_FACES = ((0, 1, 2), (0, 1, 3), (1, 2, 3), (0, 2, 3))


def _sub(a: Sequence[float], b: Sequence[float]) -> Vec:
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _cross(a: Sequence[float], b: Sequence[float]) -> Vec:
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def _dot(a: Sequence[float], b: Sequence[float]) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def norm(a: Sequence[float]) -> float:
    return math.sqrt(_dot(a, a))


def _dist2(a: Sequence[float], b: Sequence[float]) -> float:
    d = _sub(a, b)
    return _dot(d, d)


def _midside_order(nodes: Dict[int, Vec], elem: Sequence[int]) -> Tuple[int, ...]:
    """Positions in ``elem`` of the mid-side nodes of the CalculiX edges, matched by position."""
    order = []
    mids = list(range(4, 10))
    for a, b in _TET_EDGES:
        pa, pb = nodes[elem[a]], nodes[elem[b]]
        m = ((pa[0] + pb[0]) / 2.0, (pa[1] + pb[1]) / 2.0, (pa[2] + pb[2]) / 2.0)
        best = min(mids, key=lambda k: _dist2(nodes[elem[k]], m))
        mids.remove(best)
        order.append(best)
    return tuple(order)


def read_msh(text: str) -> Mesh:
    """Parse a Gmsh ASCII mesh (format 2.2) with 10-node tetrahedra and 6-node surface triangles."""
    lines = text.splitlines()
    mesh = Mesh()
    raw_tets: List[List[int]] = []
    raw_tris: List[Tuple[List[int], int]] = []
    volumes = set()
    i = 0
    n = len(lines)
    while i < n:
        line = lines[i].strip()
        if line == "$MeshFormat":
            version = lines[i + 1].split()
            if not version or not version[0].startswith("2") or (len(version) > 1 and version[1] != "0"):
                raise ToolError("Gmsh wrote a mesh format this reader does not understand (%s); "
                                "an ASCII format 2.2 file was expected" % lines[i + 1].strip())
            i += 2
        elif line == "$Nodes":
            count = int(lines[i + 1])
            for k in range(count):
                parts = lines[i + 2 + k].split()
                mesh.nodes[int(parts[0])] = (float(parts[1]), float(parts[2]), float(parts[3]))
            i += 2 + count
        elif line == "$Elements":
            count = int(lines[i + 1])
            for k in range(count):
                parts = [int(p) for p in lines[i + 2 + k].split()]
                etype, ntags = parts[1], parts[2]
                tags = parts[3:3 + ntags]
                conn = parts[3 + ntags:]
                if etype == _GMSH_TET10:
                    raw_tets.append(conn)
                    if len(tags) > 1:
                        volumes.add(tags[1])
                elif etype == _GMSH_TRI6:
                    raw_tris.append((conn, tags[0] if tags else 0))
            i += 2 + count
        else:
            i += 1
    if not raw_tets:
        raise ToolError("the mesher produced no volume elements: the shape is probably not a closed solid "
                        "(check_geometry shows why)")
    order = _midside_order(mesh.nodes, raw_tets[0])
    for k in (len(raw_tets) // 2, len(raw_tets) - 1):  # the same convention for every element
        if _midside_order(mesh.nodes, raw_tets[k]) != order:
            order = ()
            break
    for conn in raw_tets:
        o = order or _midside_order(mesh.nodes, conn)
        mesh.tets.append(tuple(conn[:4]) + tuple(conn[j] for j in o))
    mesh.volumes = len(volumes) or 1
    _boundary(mesh, raw_tris)
    return mesh


def _boundary(mesh: Mesh, raw_tris: List[Tuple[List[int], int]]) -> None:
    """Orient the boundary triangles outwards (away from their tetrahedron) and keep their face numbers."""
    owner: Dict[Tuple[int, int, int], Tuple[int, int]] = {}
    for ti, t in enumerate(mesh.tets):
        for fi, (a, b, c) in enumerate(_TET_FACES):
            key = tuple(sorted((t[a], t[b], t[c])))
            owner[key] = (ti, fi)  # type: ignore[index]
    nodes = mesh.nodes
    for conn, face in raw_tris:
        a, b, c = conn[0], conn[1], conn[2]
        ab, bc, ca = conn[3], conn[4], conn[5]
        hit = owner.get(tuple(sorted((a, b, c))))  # type: ignore[arg-type]
        if hit is not None:
            t = mesh.tets[hit[0]]
            other = [x for x in t[:4] if x not in (a, b, c)][0]
            n = _cross(_sub(nodes[b], nodes[a]), _sub(nodes[c], nodes[a]))
            if _dot(n, _sub(nodes[other], nodes[a])) > 0:  # points into the solid: flip
                a, b, c, ab, bc, ca = a, c, b, ca, bc, ab
        mesh.tris.append((a, b, c, ab, bc, ca))
        mesh.tri_face.append(face)


def face_stats(mesh: Mesh) -> Dict[int, Tuple[float, Vec]]:
    """Area and centroid of every face's boundary triangles."""
    acc: Dict[int, List[float]] = {}
    p = mesh.nodes
    for t, f in zip(mesh.tris, mesh.tri_face):
        a, _ = tri_area_normal(mesh, t)
        c = [(p[t[0]][k] + p[t[1]][k] + p[t[2]][k]) / 3.0 for k in range(3)]
        s = acc.setdefault(f, [0.0, 0.0, 0.0, 0.0])
        s[0] += a
        for k in range(3):
            s[k + 1] += a * c[k]
    return {f: (s[0], (s[1] / s[0], s[2] / s[0], s[3] / s[0]) if s[0] > 0 else (0.0, 0.0, 0.0))
            for f, s in acc.items()}


def check_face_numbers(mesh: Mesh, faces: Sequence[Tuple[float, Sequence[float]]], diagonal: float,
                       ragged: Sequence[int] = ()) -> None:
    """Make sure the mesh's face numbers are the CAD part's (``faces``: (area, centre of mass) of
    Face1, Face2, ...): the mesh and the CAD face must have about the same area and centre. A
    mismatch would put loads and supports on the wrong faces, so it stops the analysis. ``ragged`` faces may
    differ by more: a few elements cannot follow the chamfer on a hexagon head, whose area is then 10 to 20 % off."""
    stats = face_stats(mesh)
    for i, (area, center) in enumerate(faces, 1):
        got = stats.get(i)
        if got is None:
            continue  # checked by the caller for the faces it uses
        marea, mcenter = got
        tol_area = (0.25 if i in ragged else 0.05) * max(area, marea) + 1e-9
        tol_center = 0.02 * diagonal + math.sqrt(max(area, 0.0)) * 0.1
        if abs(marea - area) > tol_area or math.sqrt(_dist2(mcenter, center)) > tol_center:
            raise ToolError("the mesher numbered the faces differently from FreeCAD (Face%d: area %.4g mm^2 in the "
                            "mesh, %.4g mm^2 in the part), so loads could land on the wrong faces. This is not "
                            "expected: recompute the part and try again, and report it if it persists" % (i, marea, area))


def tri_area_normal(mesh: Mesh, tri: Sequence[int]) -> Tuple[float, Vec]:
    """Area and outward unit normal of a boundary triangle (from its corners)."""
    p = mesh.nodes
    n = _cross(_sub(p[tri[1]], p[tri[0]]), _sub(p[tri[2]], p[tri[0]]))
    length = norm(n)
    if length <= 0:
        return 0.0, (0.0, 0.0, 0.0)
    return length / 2.0, (n[0] / length, n[1] / length, n[2] / length)


# ----------------------------------------------------------------------
# loads and supports
# ----------------------------------------------------------------------

@dataclass
class Load:
    """A load on faces: ``force`` N in total (along ``direction``, or pushing into the faces when
    ``direction`` is None) or ``pressure`` MPa pushing into the faces."""

    faces: List[int]
    force: Optional[float] = None
    direction: Optional[Vec] = None
    pressure: Optional[float] = None
    torque: Optional[float] = None  # N*mm about ``direction`` through ``point`` (default: the faces' centroid)
    point: Optional[Vec] = None
    bearing: bool = False  # force spread like a pin in a hole: cosine pressure on the half facing the load
    moment: Optional[Vec] = None  # N*mm, carried by the faces as by a rigid bracket
    remote: bool = False  # the force acts at ``point`` through a rigid bracket on the faces

    def describe(self) -> str:
        names = ", ".join("Face%d" % f for f in self.faces)
        if self.moment is not None:
            return "%s N*m moment on %s" % (str([round(c / 1000.0, 6) for c in self.moment]), names)
        if self.remote:
            return "%g N along [%s] at [%s], through a rigid bracket on %s" % (
                self.force or 0.0, ", ".join("%g" % c for c in self.direction or (0.0, 0.0, 0.0)),
                ", ".join("%g" % c for c in self.point or (0.0, 0.0, 0.0)), names)
        if self.torque is not None:
            return "%g N*m torque about [%s] on %s" % (self.torque / 1000.0, ", ".join(
                "%g" % c for c in self.direction or (0.0, 0.0, 1.0)), names)
        if self.bearing:
            return "%g N bearing load along [%s] on %s" % (self.force or 0.0, ", ".join(
                "%g" % c for c in self.direction or (0.0, 0.0, 0.0)), names)
        if self.pressure is not None:
            return "%g MPa pressure on %s" % (self.pressure, names)
        if self.direction is None:
            return "%g N pushing into %s" % (self.force or 0.0, names)
        return "%g N along [%s] on %s" % (self.force or 0.0, ", ".join("%g" % c for c in self.direction), names)


def face_area(mesh: Mesh, faces: Iterable[int]) -> float:
    wanted = set(faces)
    return sum(tri_area_normal(mesh, t)[0] for t, f in zip(mesh.tris, mesh.tri_face) if f in wanted)


def nodal_loads(mesh: Mesh, loads: Sequence[Load]) -> Tuple[Dict[int, List[float]], List[float]]:
    """Consistent nodal forces for the loads, and their resultant [Fx, Fy, Fz] in N.

    A uniform traction t on a 6-node triangle of area A gives its mid-side nodes A*t/3 each and its
    corners nothing. A force is spread uniformly over the total area of its faces; without a
    direction it pushes into each face along the local normal (a pressure of force / area)."""
    forces: Dict[int, List[float]] = {}
    total = [0.0, 0.0, 0.0]
    for load in loads:
        wanted = set(load.faces)
        tris = [t for t, f in zip(mesh.tris, mesh.tri_face) if f in wanted]
        if not tris:
            raise ToolError("the mesh has no elements on %s" % ", ".join("Face%d" % f for f in load.faces))
        if load.torque is not None or load.bearing or load.moment is not None or load.remote:
            if load.moment is not None or load.remote:
                per_tri = _rigid_tractions(mesh, tris, load)
            else:
                per_tri = _torque_tractions(mesh, tris, load) if load.torque is not None else \
                    _bearing_tractions(mesh, tris, load)
            for t, tv in zip(tris, per_tri):
                a, _n = tri_area_normal(mesh, t)
                for node in t[3:]:
                    f = forces.setdefault(node, [0.0, 0.0, 0.0])
                    for k in range(3):
                        f[k] += tv[k] * a / 3.0
                for k in range(3):
                    total[k] += tv[k] * a
            continue
        if load.pressure is not None:
            pressure: Optional[float] = load.pressure
            traction: Optional[Vec] = None
        else:
            area = sum(tri_area_normal(mesh, t)[0] for t in tris)
            if area <= 0:
                raise ToolError("the loaded faces have no area")
            if load.direction is None:
                pressure, traction = (load.force or 0.0) / area, None
            else:
                d = load.direction
                length = norm(d)
                if length <= 0:
                    raise ToolError("a load direction must not be [0, 0, 0]")
                s = (load.force or 0.0) / area / length
                pressure, traction = None, (d[0] * s, d[1] * s, d[2] * s)
        for t in tris:
            a, n = tri_area_normal(mesh, t)
            if traction is not None:
                tv = traction
            else:
                tv = (-n[0] * pressure, -n[1] * pressure, -n[2] * pressure)  # type: ignore[operator]
            share = a / 3.0
            for node in t[3:]:
                f = forces.setdefault(node, [0.0, 0.0, 0.0])
                for k in range(3):
                    f[k] += tv[k] * share
            for k in range(3):
                total[k] += tv[k] * a
    return forces, total


def _unit(v: Sequence[float], what: str) -> Vec:
    n = norm(v)
    if n <= 0:
        raise ToolError("%s must not be [0, 0, 0]" % what)
    return (v[0] / n, v[1] / n, v[2] / n)


def _centroid(mesh: Mesh, tri: Sequence[int]) -> Vec:
    p = mesh.nodes
    return tuple((p[tri[0]][k] + p[tri[1]][k] + p[tri[2]][k]) / 3.0 for k in range(3))  # type: ignore[return-value]


def _torque_tractions(mesh: Mesh, tris: Sequence[Sequence[int]], load: Load) -> List[Vec]:
    """A torque as tangential tractions growing with the distance from the axis (t = T r / J, as in a
    shaft), so the faces turn as a whole: the moment is exact and the net force is zero."""
    axis = _unit(load.direction or (0.0, 0.0, 1.0), "a torque axis")
    cents = [_centroid(mesh, t) for t in tris]
    areas = [tri_area_normal(mesh, t)[0] for t in tris]
    total = sum(areas)
    if total <= 0:
        raise ToolError("the faces carrying the torque have no area")
    if load.point is not None:
        origin = load.point
    else:
        origin = tuple(sum(a * c[k] for a, c in zip(areas, cents)) / total for k in range(3))  # type: ignore
    radials = []
    for c in cents:
        r = _sub(c, origin)
        along = _dot(r, axis)
        radials.append((r[0] - axis[0] * along, r[1] - axis[1] * along, r[2] - axis[2] * along))
    polar = sum(a * _dot(r, r) for a, r in zip(areas, radials))
    if polar <= 1e-12 * total * total:
        raise ToolError("the torque's faces lie on its axis, so they cannot carry a torque: give faces around "
                        "the axis (a shaft end, a hub's bore, a bolt circle's faces) or check the axis")
    s = (load.torque or 0.0) / polar
    return [tuple(s * c for c in _cross(axis, r)) for r in radials]  # type: ignore[misc]


def _rigid_tractions(mesh: Mesh, tris: Sequence[Sequence[int]], load: Load) -> List[Vec]:
    """A moment, or a force at a remote point, carried by the faces as by a rigid bracket (see fem_more)."""
    from .fem_more import rigid_tractions

    force = (0.0, 0.0, 0.0)
    if load.remote:
        d = _unit(load.direction or (0.0, 0.0, 0.0), "a remote load's direction")
        force = (d[0] * (load.force or 0.0), d[1] * (load.force or 0.0), d[2] * (load.force or 0.0))
    out, _c = rigid_tractions([_centroid(mesh, t) for t in tris], [tri_area_normal(mesh, t)[0] for t in tris],
                              force, load.moment or (0.0, 0.0, 0.0), load.point if load.remote else None)
    return out


def _bearing_tractions(mesh: Mesh, tris: Sequence[Sequence[int]], load: Load) -> List[Vec]:
    """A bearing (pin) load: pressure p0 cos(theta) on the half of the faces the force pushes against,
    p0 set so that the resultant is the force along its direction (the usual model of a pin, bolt or
    shaft bearing on a hole or journal)."""
    d = _unit(load.direction or (0.0, 0.0, 0.0), "a bearing load's direction")
    weights = []
    along = 0.0
    for t in tris:
        a, n = tri_area_normal(mesh, t)
        c = max(0.0, -_dot(n, d))  # loaded where the surface faces against the force
        weights.append((c, n))
        along += a * c * c  # the resultant along d of a pressure c on a triangle: a * c * (-n . d)
    if along <= 0:
        raise ToolError("no part of the bearing load's faces faces against its direction: for a pin in a hole, "
                        "give the direction the pin pushes the part; the faces should be the hole's (or the "
                        "shaft's) cylinder")
    p0 = (load.force or 0.0) / along
    return [(-n[0] * p0 * c, -n[1] * p0 * c, -n[2] * p0 * c) for c, n in weights]


def tet_volume(mesh: Mesh, tet: Sequence[int]) -> float:
    p = mesh.nodes
    a = p[tet[0]]
    return abs(_dot(_sub(p[tet[1]], a), _cross(_sub(p[tet[2]], a), _sub(p[tet[3]], a)))) / 6.0


def body_loads(mesh: Mesh, density_kg_m3: float, acceleration: Sequence[float],
               forces: Optional[Dict[int, List[float]]] = None) -> Tuple[Dict[int, List[float]], List[float]]:
    """Consistent nodal forces of a uniform body force (gravity: density x acceleration, mm/s^2), added
    to ``forces``. A 10-node tetrahedron's corners carry -1/20 of its weight each and its mid-side
    nodes 1/5 each. Returns (forces, resultant in N)."""
    forces = {} if forces is None else forces
    rho = density_kg_m3 * KG_M3_TO_T_MM3
    total = [0.0, 0.0, 0.0]
    for t in mesh.tets:
        w = [rho * tet_volume(mesh, t) * a for a in acceleration]  # N
        for k, node in enumerate(t):
            share = -0.05 if k < 4 else 0.2
            f = forces.setdefault(node, [0.0, 0.0, 0.0])
            for i in range(3):
                f[i] += w[i] * share
        for i in range(3):
            total[i] += w[i]
    return forces, total


def centrifugal_loads(mesh: Mesh, density_kg_m3: float, rpm: float, axis: Sequence[float], point: Sequence[float],
                      forces: Optional[Dict[int, List[float]]] = None) -> Tuple[Dict[int, List[float]], List[float]]:
    """Consistent nodal forces of the centrifugal load of a part spinning at ``rpm`` about the axis through
    ``point``: density x omega^2 x the distance from the axis, outwards, taken at each element's centroid.
    Returns (forces, resultant in N), which is zero for a part balanced about the axis."""
    forces = {} if forces is None else forces
    ax = _unit(axis, "the rotation axis")
    omega2 = (rpm * 2.0 * math.pi / 60.0) ** 2
    rho = density_kg_m3 * KG_M3_TO_T_MM3
    total = [0.0, 0.0, 0.0]
    p = mesh.nodes
    for t in mesh.tets:
        c = [sum(p[n][k] for n in t[:4]) / 4.0 - point[k] for k in range(3)]
        along = _dot(c, ax)
        r = [c[k] - ax[k] * along for k in range(3)]
        m = rho * tet_volume(mesh, t)
        w = [m * omega2 * r[k] for k in range(3)]  # N
        for k, node in enumerate(t):
            share = -0.05 if k < 4 else 0.2
            f = forces.setdefault(node, [0.0, 0.0, 0.0])
            for i in range(3):
                f[i] += w[i] * share
        for i in range(3):
            total[i] += w[i]
    return forces, total


def load_scale(forces: Dict[int, List[float]], applied: Sequence[float]) -> float:
    """How big the loads are, for the equilibrium check: the resultant, or half the sum of the nodal forces'
    sizes when they cancel out (a torque, a spinning part)."""
    return max(norm(applied), 0.5 * sum(norm(f) for f in forces.values()))


# ----------------------------------------------------------------------
# supports
# ----------------------------------------------------------------------

DOFS = {"x": 1, "y": 2, "z": 3}
SUPPORT_ORDER = ("fixed", "symmetry", "sliding", "displacement")  # who wins on a node two supports share


@dataclass
class Support:
    """A support on faces: ``values`` maps the held directions (1 = x, 2 = y, 3 = z) to their prescribed
    displacement in mm (0: held in place)."""

    faces: List[int]
    values: Dict[int, float]
    kind: str = "fixed"
    normal: Optional[Vec] = None  # a symmetry plane that does not face x, y or z: held along this normal

    def describe(self) -> str:
        names = ", ".join("Face%d" % f for f in self.faces)
        axes = "xyz"
        if self.kind == "fixed":
            return "%s (fixed)" % names
        if self.kind == "symmetry" and self.normal is not None:
            return "%s (symmetry plane, held along its normal [%s])" % (
                names, ", ".join("%.4g" % c for c in self.normal))
        if self.kind == "symmetry":
            return "%s (symmetry plane, %s held)" % (names, "".join(axes[d - 1] for d in sorted(self.values)))
        if self.kind == "sliding":
            return "%s (held along %s, free to slide otherwise)" % (
                names, ", ".join(axes[d - 1] for d in sorted(self.values)))
        return "%s (moved %s)" % (names, ", ".join("%s %g mm" % (axes[d - 1], v)
                                                    for d, v in sorted(self.values.items())))


def symmetry_dof(mesh: Mesh, faces: Sequence[int]) -> int:
    """The direction a symmetry plane holds: its normal, if that is a global axis (x, y or z); 0 for a
    flat face at another angle (see :func:`symmetry_normal`)."""
    wanted = set(faces)
    n_sum = [0.0, 0.0, 0.0]
    normals = []
    for t, f in zip(mesh.tris, mesh.tri_face):
        if f in wanted:
            a, n = tri_area_normal(mesh, t)
            normals.append(n)
            for k in range(3):
                n_sum[k] += a * n[k]
    if not normals:
        raise ToolError("the mesh has no elements on %s" % ", ".join("Face%d" % f for f in faces))
    n = _unit(n_sum, "a symmetry plane's normal")
    if any(_dot(m, n) < 1.0 - 1e-3 for m in normals):
        raise ToolError("a symmetry face must be flat (%s is not); cut the part on a plane, or hold it with "
                        "supports instead" % ", ".join("Face%d" % f for f in faces))
    k = max(range(3), key=lambda i: abs(n[i]))
    if abs(abs(n[k]) - 1.0) > 1e-3:
        return 0
    return k + 1


def symmetry_normal(mesh: Mesh, faces: Sequence[int]) -> Vec:
    """The unit normal of a flat symmetry face."""
    wanted = set(faces)
    n_sum = [0.0, 0.0, 0.0]
    for t, f in zip(mesh.tris, mesh.tri_face):
        if f in wanted:
            a, n = tri_area_normal(mesh, t)
            for k in range(3):
                n_sum[k] += a * n[k]
    return _unit(n_sum, "a symmetry plane's normal")


def support_sets(mesh: Mesh, supports: Sequence[Support],
                 taken: Optional[Dict[int, set]] = None) -> List[Tuple[str, int, float, List[int]]]:
    """The supports as CalculiX boundary sets: (name, direction, value, nodes). A node two supports share
    keeps the condition of the first in SUPPORT_ORDER (fixed, symmetry, sliding, displacement), so the
    conditions never contradict each other. ``taken`` (node -> held directions) is filled in."""
    return [("NS%d_%d" % (i + 1, dof), dof, value, free)
            for i, dof, value, free in _held_sets(mesh, supports, {} if taken is None else taken)]


def _held_sets(mesh: Mesh, supports: Sequence[Support],
               taken: Dict[int, set]) -> List[Tuple[int, int, float, List[int]]]:
    """(support index, direction, value, nodes) for :func:`support_sets`."""
    out: List[Tuple[int, int, float, List[int]]] = []
    ordered = sorted(enumerate(supports), key=lambda kv: (SUPPORT_ORDER.index(kv[1].kind), kv[0]))
    for i, sup in ordered:
        nodes = mesh.face_nodes(sup.faces)
        for dof, value in sorted(sup.values.items()):
            free = [n for n in nodes if dof not in taken.get(n, ())]
            for n in free:
                taken.setdefault(n, set()).add(dof)
            if free:
                out.append((i, dof, float(value), free))
    return out


def support_nodes(mesh: Mesh, supports: Sequence[Support]) -> List[int]:
    return mesh.face_nodes([f for s in supports for f in s.faces])


ReactionLayout = List[List[Tuple[int, List[int]]]]


def reaction_sets(mesh: Mesh, supports: Sequence[Support], fixed_nodes: Optional[Sequence[int]] = None,
                  spring_nodes: Sequence[Sequence[int]] = ()) -> ReactionLayout:
    """The node sets whose reactions make up each holder's force (each support, then each spring), as
    (direction, nodes): only that component of the set's reaction counts, or all of it for direction 0.
    A node on an edge two supports share is held in each direction by one of them (see
    :func:`support_sets`), and its reaction in that direction counts for that support alone, so the
    supports' forces add up to the total. An inclined symmetry plane (held by equations, whose force is
    not in the reactions) and the caller's ``fixed_nodes`` take their faces' or those nodes' whole reaction."""
    if fixed_nodes is not None:
        out: ReactionLayout = [[(0, list(fixed_nodes))] for _ in supports]
    else:
        plain = [i for i, sup in enumerate(supports) if sup.normal is None]
        out = [[] if sup.normal is None else [(0, mesh.face_nodes(sup.faces))] for sup in supports]
        for k, dof, _value, nodes in _held_sets(mesh, [supports[i] for i in plain], {}):
            out[plain[k]].append((dof, list(nodes)))
        for entries in out:
            entries.sort(key=lambda e: e[0])
    return out + [[(0, list(ns))] for ns in spring_nodes]


def reaction_set_names(layout: ReactionLayout) -> List[str]:
    """The deck's node set name of each entry of a :func:`reaction_sets` layout, in order."""
    return ["NR%d_%d" % (h + 1, j + 1) for h, entries in enumerate(layout) for j in range(len(entries))]


def holder_reactions(blocks: Sequence[Sequence[float]], layout: ReactionLayout,
                     forces: Dict[int, List[float]]) -> List[List[float]]:
    """Each holder's force from the reactions printed for its sets (``blocks``, in layout order). Like
    :func:`support_reaction` for the total, the loads applied to a set's nodes go straight into it."""
    it = iter(blocks)
    out = []
    for entries in layout:
        total = [0.0, 0.0, 0.0]
        for dof, nodes in entries:
            rf = list(next(it))
            for k in (range(3) if dof == 0 else (dof - 1,)):
                total[k] += rf[k] - sum((forces.get(n) or (0.0, 0.0, 0.0))[k] for n in nodes)
        out.append(total)
    return out


# ----------------------------------------------------------------------
# solver input
# ----------------------------------------------------------------------

@dataclass(frozen=True)
class ElasticMaterial:
    name: str
    youngs_modulus_mpa: float
    poisson_ratio: float
    density_kg_m3: Optional[float] = None
    yield_strength_mpa: Optional[float] = None
    expansion_per_k: Optional[float] = None  # linear thermal expansion, 1/K
    tensile_strength_mpa: Optional[float] = None  # ultimate; brittle materials (no yield) are checked against it
    compressive_strength_mpa: Optional[float] = None
    category: str = ""  # the material family in OpenFillet's table ("steel", "aluminium", ...), for fatigue
    key: str = ""  # the material table's key, when the strengths are the table's (for measured fatigue data)
    elongation_percent: Optional[float] = None  # elongation at break, for the plastic analysis


def _nset(out: List[str], name: str, nodes: Sequence[int]) -> None:
    out.append("*NSET, NSET=%s" % name)
    for k in range(0, len(nodes), 12):
        out.append(",".join(str(n) for n in nodes[k:k + 12]) + ",")


def _fmt(x: float) -> str:
    return "%.9g" % x


def ccx_input(mesh: Mesh, material: ElasticMaterial, fixed_nodes: Sequence[int],
              forces: Dict[int, List[float]], modes: int = 0, supports: Optional[Sequence[Support]] = None,
              temperature: Optional[Tuple[float, float]] = None, buckling: int = 0,
              springs: Any = None, face_temperatures: Sequence[Any] = (), nonlinear: bool = False,
              plastic: Sequence[Tuple[float, float]] = (), unload: bool = False,
              restraint: Sequence[Tuple[int, int]] = (), thermal: Any = None) -> str:
    """A CalculiX input deck (C3D10 elements): a linear static step with the loads as nodal forces, or
    with ``modes`` > 0 a frequency step for the lowest natural frequencies and their mode shapes, or with
    ``buckling`` > 0 a linear buckling step for the lowest buckling factors of the loads.
    ``nonlinear`` solves the static step with large deflections (geometric nonlinearity, CalculiX's
    NLGEOM): the load is applied in increments and equilibrium is found on the deformed shape.

    ``supports`` replaces ``fixed_nodes`` (all held in place) with fixed, sliding, symmetry and moved faces;
    ``temperature`` (from, to) in degrees C heats or cools the whole part (needs the expansion).
    ``springs`` (a :class:`fem_more.SpringDeck`) adds elastic supports; ``face_temperatures`` holds faces at
    temperatures, solved with the stress in one coupled step (see :mod:`fem_more`). ``thermal`` (a
    :class:`heat.Coupled`) solves a whole heat case (held temperatures, heat loads, convection,
    radiation) in that step instead, for the thermal stress of an analyze_heat result.

    ``plastic`` (points of flow stress in MPa against equivalent plastic strain, see :mod:`fem_plastic`)
    lets the material yield: the static step is solved in increments and also writes the equivalent
    plastic strain; ``unload`` adds a second step that takes the loads away again. Results are then
    written once, at the end of each step. ``restraint`` ((node, direction 1 to 3) pairs, see
    :mod:`fem_relief`) holds single nodes in single directions instead of ``fixed_nodes``, for a free part
    whose loads are in balance, and prints the force at each of them."""
    if supports or springs is not None or face_temperatures or thermal is not None:
        return _ccx_general(mesh, material, forces, modes, list(supports or []), temperature, buckling,
                            springs=springs, face_temperatures=face_temperatures, nonlinear=nonlinear,
                            plastic=plastic, unload=unload, thermal=thermal)
    if temperature is not None or buckling:
        fixed_faces = sorted({f for t, f in zip(mesh.tris, mesh.tri_face) if set(t) <= set(fixed_nodes)})
        return _ccx_general(mesh, material, forces, modes, [Support(fixed_faces, {1: 0.0, 2: 0.0, 3: 0.0})],
                            temperature, buckling, fixed_nodes=list(fixed_nodes), nonlinear=nonlinear,
                            plastic=plastic, unload=unload)
    out: List[str] = ["** written by OpenFillet (analyze_stress); units mm, N, MPa, t/mm^3", "*NODE, NSET=Nall"]
    nodes = mesh.nodes
    for nid in mesh.used_nodes():
        p = nodes[nid]
        out.append("%d,%s,%s,%s" % (nid, _fmt(p[0]), _fmt(p[1]), _fmt(p[2])))
    out.append("*ELEMENT, TYPE=C3D10, ELSET=Eall")
    for i, t in enumerate(mesh.tets, 1):
        out.append("%d,%s" % (i, ",".join(str(n) for n in t)))
    out.append("*NSET, NSET=Nfixed")
    fixed = sorted({n for n, _dof in restraint}) if restraint else list(fixed_nodes)
    for k in range(0, len(fixed), 12):
        out.append(",".join(str(n) for n in fixed[k:k + 12]) + ",")
    out += ["*MATERIAL, NAME=MAT", "*ELASTIC", "%s,%s" % (_fmt(material.youngs_modulus_mpa),
                                                          _fmt(material.poisson_ratio))]
    if modes > 0:
        if not material.density_kg_m3:
            raise ToolError("a modal analysis needs the material's density")
        out += ["*DENSITY", _fmt(material.density_kg_m3 * KG_M3_TO_T_MM3)]
        out += ["*SOLID SECTION, ELSET=Eall, MATERIAL=MAT", "*BOUNDARY", "Nfixed,1,3,0.", "*STEP", "*FREQUENCY",
                "%d" % modes, "*NODE FILE", "U", "*END STEP"]
        return "\n".join(out) + "\n"
    out += plastic_lines(plastic)
    held = ["%d,%d,%d,0." % (n, dof, dof) for n, dof in restraint] if restraint else ["Nfixed,1,3,0."]
    out += ["*SOLID SECTION, ELSET=Eall, MATERIAL=MAT"] + static_step(nonlinear, bool(plastic)) + ["*BOUNDARY"] + held
    loaded = [(n, f) for n, f in sorted(forces.items()) if any(abs(c) > 0 for c in f)]
    if loaded:
        out.append("*CLOAD")
        for n, f in loaded:
            for k in range(3):
                if f[k] != 0:
                    out.append("%d,%d,%s" % (n, k + 1, _fmt(f[k])))
    requests = step_output("U", ["Nfixed"], bool(plastic), "YES" if restraint else "ONLY")
    out += requests + ["*END STEP"]
    if plastic and unload:
        out += unload_step(nonlinear, None, requests)
    return "\n".join(out) + "\n"


NONLINEAR_INCREMENTS = 400  # at most this many load increments in a large-deflection step
NONLINEAR_FIRST = 0.1  # the first increment's share of the load; CalculiX enlarges or cuts the next ones
PLASTIC_LARGE_STEP = 0.05  # the largest increment of a plastic step with large deflections (see fem_plastic)
END_OF_STEP = 100000  # an output frequency no step reaches: results once, at the end of the step


def static_step(nonlinear: bool, plastic: bool = False) -> List[str]:
    """The opening lines of a static step: linear, or with large deflections (NLGEOM) and/or a material
    that yields, where the load goes on in increments (results are read from the last one)."""
    if not nonlinear and not plastic:
        return ["*STEP", "*STATIC"]
    if not plastic:
        return ["*STEP, NLGEOM, INC=%d" % NONLINEAR_INCREMENTS, "*STATIC", "%s,1.,1e-5,1." % _fmt(NONLINEAR_FIRST)]
    if not nonlinear:
        return ["*STEP, INC=%d" % NONLINEAR_INCREMENTS, "*STATIC", "%s,1.,1e-5,1." % _fmt(NONLINEAR_FIRST)]
    return ["*STEP, NLGEOM, INC=%d" % NONLINEAR_INCREMENTS, "*STATIC",
            "%s,1.,1e-5,%s" % (_fmt(PLASTIC_LARGE_STEP), _fmt(PLASTIC_LARGE_STEP))]


def plastic_lines(points: Sequence[Tuple[float, float]]) -> List[str]:
    """``*PLASTIC`` (isotropic hardening) for a material: flow stress, equivalent plastic strain per line."""
    if not points:
        return []
    return ["*PLASTIC"] + ["%s,%s" % (_fmt(stress), _fmt(strain)) for stress, strain in points]


def step_output(node_vars: str, print_sets: Sequence[str], plastic: bool = False, totals: str = "ONLY") -> List[str]:
    """The result requests of a static step: displacements and stresses to the ``.frd`` file and the
    reaction of each node set in ``print_sets`` to the ``.dat`` file. A plastic step adds the equivalent
    plastic strain (nodes and integration points) and writes once, at the end of the step."""
    freq = ", FREQUENCY=%d" % END_OF_STEP if plastic else ""
    out = ["*NODE FILE" + freq, node_vars, "*EL FILE" + freq, "S,PEEQ" if plastic else "S"]
    for name in print_sets:
        out += ["*NODE PRINT, NSET=%s, TOTALS=%s%s" % (name, totals if name == "Nfixed" else "ONLY", freq), "RF"]
    if plastic:
        out += ["*EL PRINT, ELSET=Eall" + freq, "PEEQ"]
    return out


def unload_step(nonlinear: bool, temperature: Optional[float], requests: Sequence[str]) -> List[str]:
    """A second step that takes the forces away again (and brings the part back to ``temperature``), after
    a plastic step: what is left is the permanent deformation and the residual stress."""
    out = static_step(nonlinear, True) + ["*CLOAD, OP=NEW"]
    if temperature is not None:
        out += ["*TEMPERATURE", "Nall,%s" % _fmt(temperature)]
    return out + list(requests) + ["*END STEP"]


def _ccx_general(mesh: Mesh, material: ElasticMaterial, forces: Dict[int, List[float]], modes: int,
                 supports: Sequence[Support], temperature: Optional[Tuple[float, float]], buckling: int,
                 fixed_nodes: Optional[List[int]] = None, springs: Any = None,
                 face_temperatures: Sequence[Any] = (), nonlinear: bool = False,
                 plastic: Sequence[Tuple[float, float]] = (), unload: bool = False, thermal: Any = None) -> str:
    from . import fem_more
    from . import heat

    out: List[str] = ["** written by OpenFillet (analyze_stress); units mm, N, MPa, t/mm^3", "*NODE, NSET=Nall"]
    nodes = mesh.nodes
    for nid in mesh.used_nodes():
        p = nodes[nid]
        out.append("%d,%s,%s,%s" % (nid, _fmt(p[0]), _fmt(p[1]), _fmt(p[2])))
    ground = springs.ground if springs is not None else {}
    if ground:
        out.append("*NODE, NSET=Nground")
        for nid, p in sorted(ground.items()):
            out.append("%d,%s,%s,%s" % (nid, _fmt(p[0]), _fmt(p[1]), _fmt(p[2])))
    out.append("*ELEMENT, TYPE=C3D10, ELSET=Eall")
    for i, t in enumerate(mesh.tets, 1):
        out.append("%d,%s" % (i, ",".join(str(n) for n in t)))
    if springs is not None:
        for eid, node, gnode, k in springs.elements:  # one set each: every spring has its own stiffness
            out += ["*ELEMENT, TYPE=SPRINGA, ELSET=ES%d" % eid, "%d,%d,%d" % (eid, node, gnode),
                    "*SPRING, ELSET=ES%d" % eid, "", _fmt(k)]
    taken: Dict[int, set] = {}
    plain = [sup for sup in supports if sup.normal is None]
    sets = support_sets(mesh, plain, taken)
    if fixed_nodes is not None:  # the caller's own node list, all held
        sets = [("NS1_%d" % d, d, 0.0, list(fixed_nodes)) for d in (1, 2, 3)]
    for name, _dof, _value, ns in sets:
        _nset(out, name, ns)
    held = sorted({n for _nm, _d, _v, ns in sets for n in ns} | set(ground))
    _nset(out, "Nfixed", held)
    layout = reaction_sets(mesh, supports, fixed_nodes, springs.per_spring if springs is not None else ())
    reaction_names = reaction_set_names(layout)
    for name, (_dof, ns) in zip(reaction_names, [e for entries in layout for e in entries]):
        _nset(out, name, ns)  # each support's and spring's own reaction
    equations = []
    for sup in supports:
        if sup.normal is not None:
            equations += fem_more.plane_equations(mesh.face_nodes(sup.faces), sup.normal, taken)
    out += fem_more.equation_lines(equations)
    if thermal is not None:
        out += heat.constants_lines(thermal.case)
        face_temperatures = thermal.case.temperatures
    out += ["*MATERIAL, NAME=MAT", "*ELASTIC", "%s,%s" % (_fmt(material.youngs_modulus_mpa),
                                                          _fmt(material.poisson_ratio))]
    plastic = () if modes > 0 or buckling else plastic
    out += plastic_lines(plastic)
    tsets = fem_more.temperature_sets(mesh.face_nodes, face_temperatures) if face_temperatures else []
    heated = bool(tsets) or thermal is not None  # the temperatures are solved with the stress
    if heated:
        if not material.expansion_per_k:
            raise ToolError("face temperatures need the material's thermal expansion")
        out += ["*EXPANSION, ZERO=%s" % _fmt(REFERENCE_TEMPERATURE), _fmt(material.expansion_per_k),
                "*CONDUCTIVITY", _fmt(thermal.conductivity_w_m_k if thermal is not None else fem_more.CONDUCTIVITY)]
        for name, _t, ns in tsets:
            _nset(out, name, ns)
    if temperature is not None:
        if not material.expansion_per_k:
            raise ToolError("a temperature change needs the material's thermal expansion")
        out += ["*EXPANSION, ZERO=%s" % _fmt(temperature[0]), _fmt(material.expansion_per_k)]
    if modes > 0:
        if not material.density_kg_m3:
            raise ToolError("a modal analysis needs the material's density")
        out += ["*DENSITY", _fmt(material.density_kg_m3 * KG_M3_TO_T_MM3)]
    out.append("*SOLID SECTION, ELSET=Eall, MATERIAL=MAT")
    if temperature is not None:
        out += ["*INITIAL CONDITIONS, TYPE=TEMPERATURE", "Nall,%s" % _fmt(temperature[0])]
    elif heated:
        out += ["*INITIAL CONDITIONS, TYPE=TEMPERATURE", "Nall,%s" % _fmt(REFERENCE_TEMPERATURE)]
    boundary = ["*BOUNDARY"]
    for name, dof, value, _ns in sets:
        boundary.append("%s,%d,%d,%s" % (name, dof, dof, "0." if modes > 0 or value == 0 else _fmt(value)))
    if ground:
        boundary.append("Nground,1,3,0.")
    for name, t, _ns in tsets:
        boundary.append("%s,11,11,%s" % (name, _fmt(t)))
    if modes > 0:
        out += boundary + ["*STEP", "*FREQUENCY", "%d" % modes, "*NODE FILE", "U", "*END STEP"]
        return "\n".join(out) + "\n"
    if heated:
        step = ["*STEP", "*COUPLED TEMPERATURE-DISPLACEMENT, STEADY STATE", "1.,1."]
    else:
        step = ["*STEP", "*BUCKLE", "%d" % buckling] if buckling else static_step(nonlinear, bool(plastic))
    out += step + boundary
    loaded = [(n, f) for n, f in sorted(forces.items()) if any(abs(c) > 0 for c in f)]
    if loaded:
        out.append("*CLOAD")
        for n, f in loaded:
            for k in range(3):
                if f[k] != 0:
                    out.append("%d,%d,%s" % (n, k + 1, _fmt(f[k])))
    if temperature is not None:
        out += ["*TEMPERATURE", "Nall,%s" % _fmt(temperature[1])]
    if thermal is not None:
        out += heat.load_lines(thermal.boundary, thermal.case)
    if buckling:
        out += ["*NODE FILE", "U", "*END STEP"]
        return "\n".join(out) + "\n"
    requests = step_output("U" + (",NT" if heated else ""), reaction_names + ["Nfixed"],
                           bool(plastic))
    out += requests + ["*END STEP"]
    if plastic and unload:
        out += unload_step(nonlinear, temperature[0] if temperature is not None else None, requests)
    return "\n".join(out) + "\n"


# ----------------------------------------------------------------------
# running the programs
# ----------------------------------------------------------------------

class ProgramError(ToolError):
    pass


def run_program(args: List[str], cwd: str, timeout: float, what: str,
                env: Optional[Dict[str, str]] = None) -> Tuple[str, float]:
    """Run a program; (its output, seconds taken). ToolError on timeouts and failures to start."""
    started = time.monotonic()
    kw: Dict[str, Any] = {}
    if os.name == "nt":  # no console window from the Windows app
        kw["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        proc = subprocess.run(args, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              stdin=subprocess.DEVNULL, timeout=timeout, env=env, **kw)
    except subprocess.TimeoutExpired:
        raise ProgramError("%s took longer than %d seconds and was stopped. Use a coarser mesh (mesh='coarse'), "
                           "or simplify the part (small fillets, holes and text make many elements)"
                           % (what, int(timeout)))
    except OSError as exc:
        raise ProgramError("could not start %s (%s): %s" % (what, args[0], exc))
    output = proc.stdout.decode("utf-8", "replace") if proc.stdout else ""
    if proc.returncode != 0 and what != "CalculiX":  # ccx's exit code is not reliable; its output is checked
        tail = "\n".join(output.strip().splitlines()[-6:])
        raise ProgramError("%s failed (exit code %d): %s" % (what, proc.returncode, tail[-800:]))
    return output, time.monotonic() - started


def solver_env(threads: int, base: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    """The environment for ccx. Its SPOOLES equation solver runs on one thread: with several it now and
    then returns a wrong solution (seen with CalculiX 2.21), which the equilibrium check would catch
    only after the fact. Stresses are computed from the solution on ``threads`` threads."""
    env = dict(os.environ if base is None else base)
    env.setdefault("OMP_NUM_THREADS", "1")
    env.setdefault("CCX_NPROC_EQUATION_SOLVER", "1")
    env.setdefault("CCX_NPROC_RESULTS", str(max(1, int(threads))))
    return env


def default_threads() -> int:
    try:
        return max(1, min(8, os.cpu_count() or 1))
    except Exception:  # pragma: no cover
        return 1


def check_gmsh_output(output: str) -> None:
    errors = [ln.strip() for ln in output.splitlines() if ln.strip().startswith("Error")]
    if errors:
        raise ProgramError("Gmsh could not mesh the part: %s. Check the part with check_geometry; very small "
                           "edges or faces, and self-intersections, stop the mesher" % "; ".join(errors[:3])[:600])


def check_ccx_output(output: str) -> None:
    """Raise a ToolError the model can act on when CalculiX reports an error."""
    low = output.lower()
    if "singular" in low or "zero pivot" in low or "numerically singular" in low or "too small pivot" in low:
        raise ProgramError("the solver found the part free to move (singular stiffness matrix): the supports "
                           "do not hold it in every direction. Fix at least one face that stops all movement, "
                           "and if the part is made of separate solids, fuse them so they act as one")
    errors = [ln.strip() for ln in output.splitlines() if "*ERROR" in ln.upper()]
    if "increment size smaller than minimum" in low or "too many cutbacks" in low \
            or "best solution and residuals are in the frd file" in low:
        raise ProgramError("the large-deflection solution did not converge: the part gives way before the full "
                           "load is on it (it buckles, snaps through or collapses). Run analysis='buckling' to "
                           "see whether it buckles, reduce the load, or strengthen the part")
    if errors:
        raise ProgramError("CalculiX reported: %s" % "; ".join(errors[:3])[:600])
    if "job finished" not in low:
        tail = "\n".join(output.strip().splitlines()[-6:])
        raise ProgramError("CalculiX did not finish: %s" % tail[-800:])


# ----------------------------------------------------------------------
# results
# ----------------------------------------------------------------------

def read_frd_blocks(text: str) -> List[Tuple[str, float, Dict[int, List[float]]]]:
    """Every nodal result block of an ASCII ``.frd`` file, in order: (name, value, {node: components}).
    ``value`` is the block's step value: the time of a static step, the frequency (Hz) of a mode."""
    out: List[Tuple[str, float, Dict[int, List[float]]]] = []
    lines = text.splitlines()
    i, n = 0, len(lines)
    value = 0.0
    while i < n:
        line = lines[i]
        if line.startswith("  100C"):  # "  100CL  101 833.357  6602  2  1MODAL  1": the step value
            try:
                value = float(line[12:24])
            except ValueError:
                parts = line.split()
                value = float(parts[2]) if len(parts) > 2 else 0.0
        elif line.startswith(" -4"):
            name = line.split()[1]
            i += 1
            ncols = 0
            while i < n and lines[i].startswith(" -5"):
                # 'ALL' (a vector's length) is listed as a component but has no column
                if lines[i].split()[1] != "ALL":
                    ncols += 1
                i += 1
            data: Dict[int, List[float]] = {}
            while i < n and not lines[i].startswith(" -3"):
                row = lines[i]
                if row.startswith(" -1"):
                    body = row.rstrip()
                    width = len(body) - 3 - 12 * ncols
                    if width <= 0:  # fall back to whitespace splitting
                        parts = body.split()
                        data[int(parts[1])] = [float(x) for x in parts[2:2 + ncols]]
                    else:
                        nid = int(body[3:3 + width])
                        vals = body[3 + width:]
                        data[nid] = [float(vals[12 * k:12 * k + 12]) for k in range(ncols)]
                i += 1
            out.append((name, value, data))
        i += 1
    return out


def read_frd(text: str) -> Dict[str, Dict[int, List[float]]]:
    """Nodal result blocks of an ASCII ``.frd`` file: {"DISP": {node: [ux, uy, uz]}, "STRESS": {node:
    [sxx, syy, szz, sxy, syz, szx]}}. The last block of each name wins (one step)."""
    return {name: data for name, _value, data in read_frd_blocks(text)}


def read_reaction_totals(text: str) -> Optional[List[float]]:
    """The total reaction force [Fx, Fy, Fz] (N) of the support node set from a ``.dat`` file (the last
    total printed: all supports together)."""
    found = read_reaction_list(text)
    return found[-1] if found else None


def read_reaction_list(text: str) -> List[List[float]]:
    """Every total reaction force in a ``.dat`` file, in the order printed."""
    lines = text.splitlines()
    out: List[List[float]] = []
    for k, line in enumerate(lines):
        if "total force" in line.lower():
            for nxt in lines[k + 1:k + 4]:
                vals = nxt.split()
                if len(vals) >= 3:
                    try:
                        out.append([float(v) for v in vals[:3]])
                        break
                    except ValueError:
                        continue
    return out


def read_buckling(text: str) -> List[float]:
    """The buckling factors (load multipliers) from a ``.dat`` file, lowest mode first."""
    lines = text.splitlines()
    out: List[float] = []
    for k, line in enumerate(lines):
        if "BUCKLINGFACTOROUTPUT" in line.upper().replace(" ", ""):
            for nxt in lines[k + 1:]:
                vals = nxt.split()
                if len(vals) == 2:
                    try:
                        mode, factor = int(vals[0]), float(vals[1])
                    except ValueError:
                        continue
                    if mode == len(out) + 1:
                        out.append(factor)
                        continue
                if out and (not vals or vals[0].isalpha()):
                    break
            break
    return out
    for k, line in enumerate(lines):
        if "total force" in line.lower():
            for nxt in lines[k + 1:k + 4]:
                vals = nxt.split()
                if len(vals) >= 3:
                    try:
                        found = [float(v) for v in vals[:3]]
                        break
                    except ValueError:
                        continue
    return found


def von_mises(s: Sequence[float]) -> float:
    sxx, syy, szz, sxy, syz, szx = s[:6]
    return math.sqrt(max(0.0, 0.5 * ((sxx - syy) ** 2 + (syy - szz) ** 2 + (szz - sxx) ** 2)
                         + 3.0 * (sxy * sxy + syz * syz + szx * szx)))


def principal_stresses(s: Sequence[float]) -> List[float]:
    """Principal stresses (descending) of a symmetric stress tensor."""
    sxx, syy, szz, sxy, syz, szx = s[:6]
    i1 = sxx + syy + szz
    i2 = sxx * syy + syy * szz + szz * sxx - sxy * sxy - syz * syz - szx * szx
    i3 = sxx * syy * szz + 2 * sxy * syz * szx - sxx * syz * syz - syy * szx * szx - szz * sxy * sxy
    p = i1 / 3.0
    q = (i1 * i1 - 3.0 * i2) / 9.0
    if q <= 1e-30:
        return [p, p, p]
    rr = (2 * i1 ** 3 - 9 * i1 * i2 + 27 * i3) / 54.0
    c = max(-1.0, min(1.0, rr / (q ** 1.5)))
    th = math.acos(c)
    sq = 2.0 * math.sqrt(q)
    vals = [p + sq * math.cos(th / 3.0), p + sq * math.cos((th + 2 * math.pi) / 3.0),
            p + sq * math.cos((th - 2 * math.pi) / 3.0)]
    return sorted(vals, reverse=True)


class NodeGrid:
    """Points hashed into cubes, for nearest-point and within-distance queries."""

    def __init__(self, points: Dict[int, Vec], cell: float) -> None:
        self.cell = max(cell, 1e-9)
        self.points = points
        self.cells: Dict[Tuple[int, int, int], List[int]] = {}
        for nid, p in points.items():
            self.cells.setdefault(self._key(p), []).append(nid)

    def _key(self, p: Sequence[float]) -> Tuple[int, int, int]:
        c = self.cell
        return (int(math.floor(p[0] / c)), int(math.floor(p[1] / c)), int(math.floor(p[2] / c)))

    def within(self, p: Sequence[float], radius: float) -> bool:
        r = int(math.ceil(radius / self.cell))
        k = self._key(p)
        r2 = radius * radius
        for i in range(k[0] - r, k[0] + r + 1):
            for j in range(k[1] - r, k[1] + r + 1):
                for m in range(k[2] - r, k[2] + r + 1):
                    for nid in self.cells.get((i, j, m), ()):
                        if _dist2(self.points[nid], p) <= r2:
                            return True
        return False

    def nearest(self, p: Sequence[float], max_rings: int = 64) -> Optional[int]:
        if not self.points:
            return None
        k = self._key(p)
        best, best_d = None, math.inf
        for ring in range(max_rings + 1):
            for i in range(k[0] - ring, k[0] + ring + 1):
                for j in range(k[1] - ring, k[1] + ring + 1):
                    for m in range(k[2] - ring, k[2] + ring + 1):
                        if max(abs(i - k[0]), abs(j - k[1]), abs(m - k[2])) != ring:
                            continue
                        for nid in self.cells.get((i, j, m), ()):
                            d = _dist2(self.points[nid], p)
                            if d < best_d:
                                best, best_d = nid, d
            if best is not None and math.sqrt(best_d) <= ring * self.cell:
                return best
        if best is None:  # very far from every cell: brute force
            best = min(self.points, key=lambda nid: _dist2(self.points[nid], p))
        return best


def node_faces(mesh: Mesh) -> Dict[int, List[int]]:
    """Boundary node -> the faces it lies on."""
    out: Dict[int, List[int]] = {}
    for t, f in zip(mesh.tris, mesh.tri_face):
        for nid in t:
            fl = out.setdefault(nid, [])
            if f not in fl:
                fl.append(f)
    return out


def sig(x: float, digits: int = 4) -> float:
    """Round to significant figures (and avoid -0.0)."""
    x = float(x)
    if x == 0 or not math.isfinite(x):
        return 0.0 if x == 0 else x
    v = round(x, digits - 1 - int(math.floor(math.log10(abs(x)))))
    return 0.0 if v == 0 else v


def _where(mesh: Mesh, nid: int, faces_of: Dict[int, List[int]], grid: Optional[NodeGrid]) -> Dict[str, Any]:
    p = mesh.nodes[nid]
    out: Dict[str, Any] = {"location_mm": [round(c, 3) for c in p]}
    faces = faces_of.get(nid)
    if faces:
        out["faces"] = ["Face%d" % f for f in sorted(faces)]
    elif grid is not None:
        near = grid.nearest(p)
        if near is not None:
            out["inside"] = True
            out["nearest_faces"] = ["Face%d" % f for f in sorted(faces_of.get(near, []))]
            out["depth_mm"] = sig(math.sqrt(_dist2(mesh.nodes[near], p)), 3)
    return out


@dataclass
class Solution:
    mesh: Mesh
    displacement: Dict[int, List[float]]
    stress: Dict[int, List[float]]
    von_mises: Dict[int, float]
    reaction: Optional[List[float]]
    temperature: Dict[int, float] = field(default_factory=dict)


def support_reaction(rf_total: Optional[List[float]], forces: Dict[int, List[float]],
                     fixed_nodes: Iterable[int]) -> Optional[List[float]]:
    """The total force the supports take: CalculiX's reaction (RF, from the elements) plus the loads
    applied to the fixed nodes themselves, which go straight into the support."""
    if rf_total is None:
        return None
    out = list(rf_total)
    for n in fixed_nodes:
        f = forces.get(n)
        if f:
            for k in range(3):
                out[k] -= f[k]
    return out


def balanced(reaction: Optional[List[float]], applied: Sequence[float], tolerance: float = 0.01,
             scale: Optional[float] = None) -> bool:
    """True when the support reaction balances the applied loads (or there is nothing to compare).
    ``scale`` is the size of the loads when they cancel out (see :func:`load_scale`)."""
    total = max(norm(applied), scale or 0.0)
    if reaction is None or total <= 0:
        return True
    return norm([reaction[k] + applied[k] for k in range(3)]) <= tolerance * total


def solution(mesh: Mesh, frd: Dict[str, Dict[int, List[float]]], reaction: Optional[List[float]]) -> Solution:
    disp = frd.get("DISP") or {}
    stress = frd.get("STRESS") or {}
    if not disp or not stress:
        raise ToolError("CalculiX wrote no displacement or stress results")
    vm = {nid: von_mises(s) for nid, s in stress.items()}
    return Solution(mesh, disp, stress, vm, reaction)


SHARP_ANGLE = 30.0  # degrees between two faces' normals from which their shared edge counts as sharp


def sharp_inside_edges(mesh: Mesh, min_angle: float = SHARP_ANGLE) -> Dict[int, Tuple[int, int]]:
    """Boundary nodes on sharp inside (re-entrant) edges, each with the two faces that meet there.

    The stress at a perfectly sharp inside corner is unlimited in theory (a singularity), so a peak
    there grows or jumps with every mesh: it says nothing about the part. Two boundary triangles on
    different faces share such an edge when their normals differ by ``min_angle`` or more and each lies
    on the outward side of the other's plane. Faces that meet smoothly (a fillet) and outside edges do not
    count."""
    by_edge: Dict[Tuple[int, int], List[int]] = {}
    for i, t in enumerate(mesh.tris):
        for a, b in ((t[0], t[1]), (t[1], t[2]), (t[2], t[0])):
            by_edge.setdefault((a, b) if a < b else (b, a), []).append(i)
    limit = math.cos(math.radians(min_angle))
    out: Dict[int, Tuple[int, int]] = {}
    nodes = mesh.nodes
    for (a, b), tris in by_edge.items():
        if len(tris) != 2:
            continue
        i, j = tris
        f1, f2 = mesh.tri_face[i], mesh.tri_face[j]
        if f1 == f2:
            continue
        _a1, n1 = tri_area_normal(mesh, mesh.tris[i])
        _a2, n2 = tri_area_normal(mesh, mesh.tris[j])
        if _dot(n1, n2) > limit:
            continue  # the faces meet smoothly
        # the far corner of the second triangle is above the first one's plane at an inside edge
        far = [n for n in mesh.tris[j][:3] if n != a and n != b]
        if not far:
            continue
        d = _sub(nodes[far[0]], nodes[a])
        if _dot(d, n1) <= 1e-9 * max(norm(d), 1e-30):
            continue  # an outside edge
        pair = (min(f1, f2), max(f1, f2))
        t = mesh.tris[i]
        mid = {frozenset((t[0], t[1])): t[3], frozenset((t[1], t[2])): t[4], frozenset((t[2], t[0])): t[5]}
        for n in (a, b, mid[frozenset((a, b))]):
            out.setdefault(n, pair)
    return out


def near_supports(mesh: Mesh, fixed_faces: Sequence[int], size: float, diagonal: float) -> Callable[[int], bool]:
    """A test for "this node is on or next to a fixed face" (within one and a half elements of ``size``):
    an ideal clamp makes stress peaks there that are not the real part's."""
    fixed_nodes = set(mesh.face_nodes(fixed_faces))
    grid = NodeGrid({n: mesh.nodes[n] for n in fixed_nodes}, max(size, diagonal / 200.0))
    near = 1.5 * size
    return lambda n: n in fixed_nodes or grid.within(mesh.nodes[n], near)


def summarize(sol: Solution, material: ElasticMaterial, fixed_faces: Sequence[int], applied: Sequence[float],
              size: float, diagonal: float, min_dimension: float, scale: Optional[float] = None,
              report_faces: Sequence[int] = (), nonlinear: bool = False, plastic: bool = False,
              moved: bool = False) -> Dict[str, Any]:
    """What the model needs: peaks with locations, safety factor, equilibrium and warnings.
    ``moved`` says supports move faces (or hold them on inclined planes): the reaction then also holds the
    forces those supports need, so it is not checked against the applied loads.
    ``nonlinear`` says the result comes from a large-deflection analysis (no warning about one);
    ``plastic`` that the material has yielded in it: the stress then stays at the yield strength, so there
    is no safety factor against yield (see :mod:`fem_plastic` for what is reported instead)."""
    mesh = sol.mesh
    faces_of = node_faces(mesh)
    surface = {nid: mesh.nodes[nid] for nid in faces_of}
    grid = NodeGrid(surface, max(size, diagonal / 200.0))
    near_support = near_supports(mesh, fixed_faces, size, diagonal)

    vm = sol.von_mises
    peak = max(vm, key=lambda n: vm[n])
    peak_vm = vm[peak]
    stress: Dict[str, Any] = {"max_von_mises_mpa": sig(peak_vm)}
    stress.update(_where(mesh, peak, faces_of, grid))
    principal = principal_stresses(sol.stress[peak])
    stress["principal_at_max_mpa"] = [sig(x) for x in principal]
    stress["mostly"] = "tension" if principal[0] >= -principal[2] else "compression"
    warnings: List[str] = []

    # Peaks at a fixed face are often an artefact of the ideal clamp (it stops the Poisson contraction
    # and makes a sharp corner): give the peak away from the supports too.
    at_support = near_support(peak)
    away = [n for n in vm if not near_support(n)]
    peak_away = max(away, key=lambda n: vm[n]) if away else None
    if at_support:
        stress["at_support"] = True
        if peak_away is not None:
            away_rep = {"max_von_mises_mpa": sig(vm[peak_away])}
            away_rep.update(_where(mesh, peak_away, faces_of, grid))
            stress["away_from_supports"] = away_rep
        warnings.append("The highest stress is at a fixed face. An ideal clamp is stiffer than any real support "
                        "and makes stress peaks at its edges that grow as the mesh gets finer; the peak away "
                        "from the supports (away_from_supports) is usually the better estimate there, unless "
                        "the real part has a sharp corner at that place.")

    # A peak at a sharp inside corner is a singularity: say so, for the peak that counts (the one away
    # from the supports when the highest is at a clamp).
    corners = sharp_inside_edges(mesh)
    governing = peak_away if at_support and peak_away is not None else peak
    if corners:
        corner_grid = NodeGrid({n: mesh.nodes[n] for n in corners}, max(size, diagonal / 200.0))
        hit = corner_grid.nearest(mesh.nodes[governing])
        if hit is not None and _dist2(mesh.nodes[hit], mesh.nodes[governing]) <= (1.5 * size) ** 2:
            pair = ["Face%d" % f for f in corners[hit]]
            (stress["away_from_supports"] if governing != peak else stress)["at_sharp_corner"] = pair
            warnings.append("The highest stress%s is at the sharp inside corner between %s and %s. At a perfectly "
                            "sharp inside corner the stress is unlimited in theory, so this value depends on the "
                            "mesh and not on the part: model the fillet the real part has there (even a small "
                            "radius) and run again, or judge the stress a little away from the corner."
                            % (" away from the supports" if governing != peak else "", pair[0], pair[1]))

    dmag = {nid: norm(u[:3]) for nid, u in sol.displacement.items()}
    dpeak = max(dmag, key=lambda n: dmag[n])
    disp: Dict[str, Any] = {"max_displacement_mm": sig(dmag[dpeak])}
    disp.update(_where(mesh, dpeak, faces_of, grid))
    disp["vector_mm"] = [sig(c) for c in sol.displacement[dpeak][:3]]

    out: Dict[str, Any] = {"stress": stress, "displacement": disp}

    sf: Dict[str, Any] = {}
    if plastic and material.yield_strength_mpa:
        sf["yield_strength_mpa"] = sig(material.yield_strength_mpa)
        sf["safety_factor"] = None
        sf["note"] = ("the part yields: a safety factor against yield does not apply. See plasticity for how "
                      "far the yielding goes (first_yield_load_factor is the share of the loads at which it starts)")
    elif material.yield_strength_mpa:
        sf["yield_strength_mpa"] = sig(material.yield_strength_mpa)
        sf["safety_factor"] = sig(material.yield_strength_mpa / peak_vm, 3) if peak_vm > 0 else None
        if at_support and peak_away is not None and vm[peak_away] > 0:
            sf["safety_factor_away_from_supports"] = sig(material.yield_strength_mpa / vm[peak_away], 3)
        if peak_vm > material.yield_strength_mpa:
            warnings.append("The stress exceeds the yield strength: the part would deform permanently there. "
                            "Linear results above yield are not accurate; strengthen the part and run again, or "
                            "run with plasticity=true to see how far the yielding goes.")
    elif material.tensile_strength_mpa:
        sf = brittle_safety(sol, material, away if at_support else None, faces_of, grid)
        if sf.get("safety_factor") is not None and sf["safety_factor"] < 1:
            warnings.append("The stress exceeds the strength of this brittle material: it would crack there, "
                            "without warning. Strengthen the part and run again.")
    else:
        sf["safety_factor"] = None
        sf["note"] = ("the material has no yield strength (brittle or unknown), so no safety factor; pass "
                      "yield_strength_mpa, or tensile_strength_mpa for a brittle material")
    out["safety"] = sf

    if report_faces:
        out["faces"] = face_report(sol, material, report_faces, faces_of, grid)

    if sol.reaction is not None:
        total_applied = max(norm(applied), scale or 0.0)
        residual = [sol.reaction[k] + applied[k] for k in range(3)]
        out["reaction_force_n"] = [sig(c) for c in sol.reaction]
        out["applied_force_n"] = [sig(c) for c in applied]
        if total_applied > 0 and not moved:
            err = norm(residual) / total_applied * 100.0
            out["equilibrium_error_percent"] = sig(err, 2)
            if err > 1.0:
                warnings.append("The support reaction does not balance the applied loads (%.1f %% off)." % err)

    if not nonlinear and (dmag[dpeak] > 0.05 * diagonal or (min_dimension > 0 and dmag[dpeak] > 0.5 * min_dimension)):
        warnings.append("The part deflects a lot (%.3g mm): a linear small-deformation analysis is only "
                        "approximate here (thin walls stiffen or buckle as they bend). Run it again with "
                        "large_deflection=true." % dmag[dpeak])
    if warnings:
        out["warnings"] = warnings
    return out


def brittle_safety(sol: Solution, material: ElasticMaterial, away: Optional[Sequence[int]],
                   faces_of: Dict[int, List[int]], grid: Optional[NodeGrid]) -> Dict[str, Any]:
    """The safety factor of a brittle material (a tensile strength but no yield point) against fracture,
    from the principal stresses (see :mod:`fem_checks`). ``away``: the nodes away from the supports,
    when the stress peak is at one."""
    from . import fem_checks

    sut, suc = material.tensile_strength_mpa or 0.0, material.compressive_strength_mpa
    principal = {n: principal_stresses(s) for n, s in sol.stress.items()}
    sf: Dict[str, Any] = {"tensile_strength_mpa": sig(sut)}
    if suc:
        sf["compressive_strength_mpa"] = sig(suc)
    sf["criterion"] = fem_checks.brittle_criterion(suc)
    tiny = 1e-6  # less than this share of the strength is rounding in the principal stresses, not a stress
    worst, used = fem_checks.brittle_check(principal, sut, suc)
    sf["safety_factor"] = sig(1.0 / used, 3) if worst is not None and used > tiny else None
    if worst is not None and used > tiny:
        sf["governed_by"] = dict(_where(sol.mesh, worst, faces_of, grid),
                                 principal_mpa=[sig(x) for x in principal[worst]])
    if away is not None:
        far, used_far = fem_checks.brittle_check(principal, sut, suc, away)
        if far is not None and used_far > tiny:
            sf["safety_factor_away_from_supports"] = sig(1.0 / used_far, 3)
    if sf["safety_factor"] is None:
        sf["note"] = "nothing is in tension, and no compressive strength is known for this material"
    else:
        sf["note"] = ("a brittle material does not yield, so stress peaks at corners and notches count in full "
                      "and it breaks without warning: aim for a safety factor of %g or more"
                      % fem_checks.BRITTLE_MARGIN)
    return sf


def signed_stress(sol: Solution, brittle: bool) -> Dict[int, float]:
    """Each node's stress for a fatigue check, tension positive: the von Mises stress with the sign of the
    principal stress of largest size, or for a brittle material that principal stress itself."""
    out: Dict[int, float] = {}
    for n, s in sol.stress.items():
        p = principal_stresses(s)
        big = p[0] if p[0] >= -p[2] else p[2]
        out[n] = big if brittle else math.copysign(sol.von_mises[n], big)
    return out


def fatigue_summary(sol: Solution, material: ElasticMaterial, spec: Dict[str, Any],
                    near_support: Callable[[int], bool], size: float, diagonal: float) -> Dict[str, Any]:
    """The fatigue check of a static result (see :mod:`fem_checks`): where the part fails first under the
    repeated load, its safety factor for the wanted life and how long it lasts.

    ``spec``: ``stress_ratio`` and optionally ``cycles``, ``surface``, ``reliability``,
    ``endurance_limit_mpa``, ``factor``."""
    from . import fem_checks

    mesh = sol.mesh
    line = fem_checks.fatigue_strength(material.category, material.tensile_strength_mpa,
                                       material.yield_strength_mpa, spec.get("endurance_limit_mpa"),
                                       spec.get("surface"), float(spec.get("factor") or 1.0),
                                       spec.get("reliability"), material.key)
    ratio, cycles = float(spec["stress_ratio"]), spec.get("cycles")
    brittle = not material.yield_strength_mpa
    signed = signed_stress(sol, brittle)
    faces_of = node_faces(mesh)
    grid = NodeGrid({nid: mesh.nodes[nid] for nid in faces_of}, max(size, diagonal / 200.0))

    def report(node: int, point: Dict[str, Any]) -> Dict[str, Any]:
        row: Dict[str, Any] = {}
        for key in ("stress_amplitude_mpa", "mean_stress_mpa"):
            row[key] = sig(point[key])
        row["safety_factor"] = sig(point["safety_factor"], 3) if point.get("safety_factor") else None
        for key in ("life_cycles", "life_cycles_more_than"):
            if key in point:
                row[key] = int(sig(point[key], 2))
        if point.get("unlimited_life"):
            row["unlimited_life"] = True
        row.update(_where(mesh, node, faces_of, grid))
        row["verdict"] = fem_checks.fatigue_verdict(point, line, cycles)
        return row

    out: Dict[str, Any] = {"load": fem_checks.load_text(ratio), "method": line.method,
                           "endurance_limit_mpa": sig(line.endurance_mpa), "endurance_limit_from": line.basis}
    if cycles:
        out["cycles"] = int(cycles) if float(cycles).is_integer() else cycles
        out["fatigue_strength_mpa"] = sig(line.at(cycles))
    worst, point = fem_checks.fatigue_check(signed, ratio, line, cycles)
    if worst is None:
        raise ToolError("no stress results for the fatigue check")
    out.update(report(worst, point))
    if near_support(worst):
        out["at_support"] = True
        far, far_point = fem_checks.fatigue_check(signed, ratio, line, cycles,
                                                  [n for n in signed if not near_support(n)])
        if far is not None:
            out["away_from_supports"] = report(far, far_point)
    notes = list(fem_checks.FATIGUE_NOTES)
    if brittle:
        notes.append("brittle material: the largest principal stress is used instead of the von Mises stress")
    out["notes"] = notes
    return out


def face_report(sol: Solution, material: ElasticMaterial, faces: Sequence[int], faces_of: Dict[int, List[int]],
                grid: Optional[NodeGrid]) -> List[Dict[str, Any]]:
    """The highest von Mises stress on each of the given faces, with its place and safety factor."""
    mesh = sol.mesh
    rows = []
    for f in faces:
        nodes = [n for n in mesh.face_nodes([f]) if n in sol.von_mises]
        if not nodes:
            rows.append({"face": "Face%d" % f, "note": "no mesh nodes on this face"})
            continue
        peak = max(nodes, key=lambda n: sol.von_mises[n])
        vm = sol.von_mises[peak]
        row: Dict[str, Any] = {"face": "Face%d" % f, "max_von_mises_mpa": sig(vm),
                               "location_mm": [sig(c) for c in mesh.nodes[peak][:3]]}
        if material.yield_strength_mpa and vm > 0:
            row["safety_factor"] = sig(material.yield_strength_mpa / vm, 3)
        disp = max(norm(sol.displacement.get(n, [0.0, 0.0, 0.0])[:3]) for n in nodes)
        row["max_displacement_mm"] = sig(disp)
        rows.append(row)
    return rows


DEFAULT_BUCKLING_MODES = 4
REFERENCE_TEMPERATURE = 20.0  # degrees C: the part is stress-free here before a temperature change
BUCKLING_MARGIN = 3.0  # recommended buckling factor: real parts buckle below the ideal linear value


def buckling_summary(factors: Sequence[float]) -> Dict[str, Any]:
    """What the model needs from a linear buckling analysis: the factors, the lowest one and a verdict."""
    if not factors:
        raise ToolError("CalculiX wrote no buckling factors: the loads may not compress any part of the "
                        "solid. A buckling analysis needs compressive loads (or check the supports)")
    positive = [f for f in factors if f > 0]
    out: Dict[str, Any] = {"buckling_factors": [sig(f) for f in factors]}
    warnings: List[str] = []
    if not positive:
        out["lowest_buckling_factor"] = None
        warnings.append("Every buckling factor is negative: the part would only buckle with the loads "
                        "reversed (the lowest reversed factor is %s)." % sig(-max(factors)))
    else:
        low = min(positive)
        out["lowest_buckling_factor"] = sig(low)
        if low < 1.0:
            verdict = "buckles under these loads: it carries only %.0f %% of them" % (low * 100.0)
        elif low < BUCKLING_MARGIN:
            verdict = "holds in theory, but with less than the recommended margin of %g against buckling" \
                % BUCKLING_MARGIN
        else:
            verdict = "is safe against buckling with a margin of %s" % sig(low, 3)
        out["verdict"] = verdict
        if any(f < 0 for f in factors):
            warnings.append("Some factors are negative: those modes need the loads reversed.")
    warnings.append("A linear buckling factor is an upper bound: imperfections, eccentric loads and yielding "
                    "make real parts buckle earlier, so aim for at least %g." % BUCKLING_MARGIN)
    out["warnings"] = warnings
    return out


def material_check(e_mpa: Optional[float], nu: Optional[float]) -> None:
    if not e_mpa or e_mpa <= 0:
        raise ToolError("the material has no Young's modulus. Pass youngs_modulus_gpa (and poisson_ratio), or "
                        "assign a material that has one with set_material")
    if nu is None or not (-1.0 < nu < 0.5):
        raise ToolError("Poisson's ratio must be between -1 and 0.5 (typical: 0.3 for metals, 0.35-0.4 for "
                        "plastics)")


# ----------------------------------------------------------------------
# modal analysis
# ----------------------------------------------------------------------

MAX_MODES = 20
DEFAULT_MODES = 6
# a natural frequency within 20 % of an excitation frequency (or its first harmonic) is a resonance risk
RESONANCE_BAND = 0.2
RIGID_HZ = 0.5  # a "mode" below this is the part moving as a whole: the supports do not hold it


def _table_rows(lines: List[str], start: int, columns: int) -> List[List[float]]:
    """Numeric rows under a table heading in a CalculiX ``.dat`` file (blank lines and text skipped)."""
    rows: List[List[float]] = []
    for line in lines[start:]:
        parts = line.split()
        if not parts:
            if rows:
                break
            continue
        try:
            vals = [float(x) for x in parts]
        except ValueError:
            if rows:
                break
            continue
        if len(vals) >= columns:
            rows.append(vals)
    return rows


def read_eigen(text: str) -> Tuple[List[Tuple[int, float]], Dict[int, List[float]]]:
    """From a frequency step's ``.dat`` file: [(mode, frequency in Hz)] and the effective modal mass
    {mode: [mx, my, mz]} (tonnes, when it was written)."""
    lines = text.splitlines()
    freqs: List[Tuple[int, float]] = []
    masses: Dict[int, List[float]] = {}
    for k, line in enumerate(lines):
        flat = line.replace(" ", "").upper()
        if flat == "EIGENVALUEOUTPUT" and not freqs:
            # MODE NO, EIGENVALUE, OMEGA (rad/time), FREQUENCY (cycles/time), imaginary part
            freqs = [(int(r[0]), r[3]) for r in _table_rows(lines, k + 1, 4)]
        elif flat == "EFFECTIVEMODALMASS" and not masses:
            masses = {int(r[0]): r[1:4] for r in _table_rows(lines, k + 1, 4)}
    return freqs, masses


def mode_shapes(blocks: List[Tuple[str, float, Dict[int, List[float]]]]) -> List[Dict[int, List[float]]]:
    """The DISP blocks of a frequency step, one per mode in order."""
    return [data for name, _value, data in blocks if name == "DISP"]


def total_mass_t(mesh: Mesh, density_kg_m3: float) -> float:
    return sum(tet_volume(mesh, t) for t in mesh.tets) * density_kg_m3 * KG_M3_TO_T_MM3


def resonance(freqs: Sequence[float], excitation_hz: float) -> Dict[str, Any]:
    """How the natural frequencies sit against an excitation (and its first harmonic, 2x)."""
    out: Dict[str, Any] = {"frequency_hz": sig(excitation_hz)}
    if not freqs:
        return out
    k = min(range(len(freqs)), key=lambda i: abs(freqs[i] - excitation_hz))
    out["nearest_mode"] = k + 1
    out["nearest_frequency_hz"] = sig(freqs[k])
    out["ratio"] = sig(freqs[k] / excitation_hz, 3)
    risky = []
    for i, f in enumerate(freqs):
        for mult in (1, 2):
            fe = excitation_hz * mult
            if abs(f / fe - 1.0) < RESONANCE_BAND:
                risky.append("mode %d (%g Hz) is within %d %% of %s%g Hz" % (
                    i + 1, sig(f), int(RESONANCE_BAND * 100), "2 x " if mult == 2 else "", sig(excitation_hz, 3)))
    if risky:
        out["verdict"] = "resonance risk"
        out["close_modes"] = risky
    elif freqs[0] > excitation_hz * 2 * (1 + RESONANCE_BAND):
        out["verdict"] = "clear: the first natural frequency is well above the excitation and its first harmonic"
    else:
        out["verdict"] = ("clear of the computed modes, but the part runs above its first natural frequency: it "
                          "passes through resonance when the excitation speeds up or slows down")
    return out


def modal_summary(mesh: Mesh, freqs: List[Tuple[int, float]], shapes: List[Dict[int, List[float]]],
                  masses: Dict[int, List[float]], total_mass: float, size: float, diagonal: float,
                  excitation_hz: Optional[float] = None) -> Dict[str, Any]:
    """Natural frequencies with where and in which direction each mode moves most, the share of the
    mass each moves in x, y and z, and the resonance check against ``excitation_hz``."""
    if not freqs or not shapes:
        raise ToolError("CalculiX wrote no natural frequencies")
    faces_of = node_faces(mesh)
    grid = NodeGrid({nid: mesh.nodes[nid] for nid in faces_of}, max(size, diagonal / 200.0))
    modes: List[Dict[str, Any]] = []
    cumulative = [0.0, 0.0, 0.0]
    warnings: List[str] = []
    for (mode, f), shape in zip(freqs, shapes):
        mag = {nid: norm(u[:3]) for nid, u in shape.items()}
        peak = max(mag, key=lambda n: mag[n])
        u = shape[peak]
        axis = max(range(3), key=lambda k: abs(u[k]))
        m: Dict[str, Any] = {"mode": mode, "frequency_hz": sig(f)}
        m["moves_most_along"] = "XYZ"[axis]
        where = _where(mesh, peak, faces_of, grid)
        m["moves_most_at"] = where.get("faces") or where.get("nearest_faces") or []
        if mode in masses and total_mass > 0:
            share = [100.0 * abs(x) / total_mass for x in masses[mode]]
            cumulative = [cumulative[k] + share[k] for k in range(3)]
            m["mass_percent_xyz"] = [round(x, 1) for x in share]
        modes.append(m)
    out: Dict[str, Any] = {"frequencies_hz": [m["frequency_hz"] for m in modes], "modes": modes}
    if masses and total_mass > 0:
        out["mass_captured_percent_xyz"] = [round(min(x, 100.0), 1) for x in cumulative]
    notes = ["Modes %d and %d have the same frequency (a symmetric part): any mix of the two is a mode too, so "
             "their directions are one choice among many." % (a["mode"], b["mode"])
             for a, b in zip(modes, modes[1:]) if b["frequency_hz"] <= a["frequency_hz"] * 1.01]
    if notes:
        out["notes"] = notes
    rigid = [m["mode"] for m in modes if m["frequency_hz"] < RIGID_HZ]
    if rigid:
        warnings.append("Mode %s is at about 0 Hz: the part (or a piece of it) can move without bending, so the "
                        "supports do not hold it. Fix more faces." % ", ".join(str(r) for r in rigid))
    if excitation_hz:
        out["excitation"] = resonance([m["frequency_hz"] for m in modes], excitation_hz)
        top = modes[-1]["frequency_hz"]
        if excitation_hz * 2 > top * (1 - RESONANCE_BAND):
            warnings.append("The excitation (or its first harmonic) reaches above the highest computed mode "
                            "(%s Hz): ask for more modes to check what lies above." % sig(top, 3))
    if warnings:
        out["warnings"] = warnings
    return out
