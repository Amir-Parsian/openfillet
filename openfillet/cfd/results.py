"""Reading what OpenFOAM wrote, and the numbers of a flow analysis.

The solver's own recorders (function objects) are not used: their file formats changed between
releases and they do not run at all in some distributions' builds. The mesh (``constant/polyMesh``)
and the fields of a time folder (``p``, ``U``, ``phi``, ``nut``) are read as text instead, and the
force on the walls, the pressure and flow at the openings, y+ and the cut through the flow for the
plot are worked out here, the same way OpenFOAM's ``forces`` function does: pressure times face area,
plus the wall shear stress from the velocity in the cell at the wall.

Pressures in the files are divided by the density (m^2/s^2); everything returned is in SI units.
"""

from __future__ import annotations

import math
import os
import re
from array import array
from dataclasses import dataclass
from typing import Any, Dict, Iterable, Iterator, List, Optional, Sequence, Tuple

from .geometry import Vec, cross, dot, sub

Polygon = List[Tuple[float, float]]


class ResultError(Exception):
    """A file of the case is missing or not what the solver should have written."""


# ----------------------------------------------------------------------
# OpenFOAM's text files
# ----------------------------------------------------------------------

def _body(text: str) -> str:
    """The file without its FoamFile header and comments."""
    i = text.find("FoamFile")
    if i >= 0:
        j = text.find("}", i)
        text = text[j + 1:] if j >= 0 else text[i:]
    if "//" in text:
        text = re.sub(r"//[^\n]*", "", text)
    return text


# A list whose entries are all equal is written short, as ``N{value}``, without the usual count.
_SHORT = re.compile(r"^\s*(\d+)\s*\{(.*)\}\s*$", re.S)


CHUNK = 4000000  # characters of a file turned into numbers at a time, to keep the memory in bounds


def _chunks(text: str) -> Iterable[List[str]]:
    """The file's numbers as text, a few million characters at a time (a mesh of a million cells
    would otherwise sit in memory several times over). Brackets only group, so they are dropped."""
    start, size = 0, len(text)
    while start < size:
        end = min(size, start + CHUNK)
        if end < size:
            cut = text.find("\n", end)
            end = size if cut < 0 else cut + 1
        piece = text[start:end]
        start = end
        tokens = piece.replace("(", " ").replace(")", " ").split()
        if tokens:
            yield tokens


def _floats(text: str) -> "array[float]":
    out = array("d")
    try:
        for tokens in _chunks(text):
            out.extend(map(float, tokens))
    except ValueError:
        raise ResultError("a file of the case holds something that is not a number")
    return out


def _labels(text: str) -> "array[int]":
    out = array("i")
    try:
        for tokens in _chunks(text):
            out.extend(map(int, tokens))
    except ValueError:
        raise ResultError("a mesh file of the case holds something that is not a whole number")
    return out


def read_points(text: str) -> "array[float]":
    """x, y, z of every point, flat."""
    values = _floats(_body(text))
    if not values:
        raise ResultError("the mesh has no points")
    n = int(values[0])
    if len(values) < 1 + 3 * n:
        raise ResultError("the mesh's points file is cut short")
    return values[1:1 + 3 * n]


class Faces:
    """The point numbers of every face, kept in one flat array: ``faces[f]`` is face f's points."""

    def __init__(self, labels: Sequence[int], starts: Sequence[int]):
        self.labels = labels
        self.starts = starts  # face f's points are labels[starts[f]:starts[f + 1]]

    def __len__(self) -> int:
        return len(self.starts) - 1

    def __getitem__(self, f: int) -> Sequence[int]:
        return self.labels[self.starts[f]:self.starts[f + 1]]

    def __iter__(self) -> Iterator[Sequence[int]]:
        labels, starts = self.labels, self.starts
        for f in range(len(starts) - 1):
            yield labels[starts[f]:starts[f + 1]]


def read_faces(text: str) -> Faces:
    raw = _labels(_body(text))
    if not raw:
        raise ResultError("the mesh has no faces")
    n = raw[0]
    labels = array("i")
    starts = array("i", [0])
    i, size = 1, len(raw)
    for _ in range(n):
        if i >= size:
            raise ResultError("the mesh's faces file is cut short")
        k = raw[i]
        labels.extend(raw[i + 1:i + 1 + k])
        starts.append(len(labels))
        i += k + 1
    return Faces(labels, starts)


def read_labels(text: str) -> "array[int]":
    body = _body(text)
    short = _SHORT.match(body)
    if short:
        return array("i", [int(short.group(2))]) * int(short.group(1))
    raw = _labels(body)
    if not raw:
        return array("i")
    return raw[1:1 + raw[0]]


@dataclass(frozen=True)
class Patch:
    name: str
    kind: str
    start: int
    size: int


def read_boundary(text: str) -> List[Patch]:
    out: List[Patch] = []
    for m in re.finditer(r"(\S+)\s*\{([^{}]*)\}", _body(text)):
        block = m.group(2)
        size = re.search(r"\bnFaces\s+(\d+)", block)
        start = re.search(r"\bstartFace\s+(\d+)", block)
        kind = re.search(r"\btype\s+(\w+)", block)
        if size and start:
            out.append(Patch(m.group(1), kind.group(1) if kind else "patch", int(start.group(1)), int(size.group(1))))
    return out


@dataclass
class Mesh:
    points: Sequence[float]  # flat x, y, z
    faces: Sequence[Sequence[int]]  # the point numbers of each face
    owner: Sequence[int]  # the cell each face belongs to
    neighbour: Sequence[int]  # the cell on the other side of each inner face
    patches: Dict[str, Patch]

    @property
    def cells(self) -> int:
        return (max(self.owner) + 1) if self.owner else 0

    def point(self, i: int) -> Vec:
        p = self.points
        return (p[3 * i], p[3 * i + 1], p[3 * i + 2])

    def patch_faces(self, names: Iterable[str]) -> List[int]:
        out: List[int] = []
        for n in names:
            patch = self.patches.get(n)
            if patch is not None:
                out.extend(range(patch.start, patch.start + patch.size))
        return out


def _read(path: str) -> str:
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            return fh.read()
    except OSError:
        raise ResultError("OpenFOAM did not write %s" % os.path.basename(path))


def read_mesh(case: str) -> Mesh:
    folder = os.path.join(case, "constant", "polyMesh")
    patches = {p.name: p for p in read_boundary(_read(os.path.join(folder, "boundary")))}
    return Mesh(read_points(_read(os.path.join(folder, "points"))), read_faces(_read(os.path.join(folder, "faces"))),
                read_labels(_read(os.path.join(folder, "owner"))), read_labels(_read(os.path.join(folder, "neighbour"))),
                patches)


@dataclass
class Field:
    """A field of a time folder: values in the cells (or on the inner faces, for a flux), and on
    each patch a list, one value for all faces, or nothing when the file gives none (a zero-gradient
    patch has the value of the cell beside it)."""

    width: int  # 1 scalar, 3 vector
    internal: Sequence[float]  # flat
    uniform: Optional[Tuple[float, ...]]  # the cells' value when the file has one for all
    boundary: Dict[str, Any]  # patch -> flat list | tuple (one value) | None

    def cell(self, i: int) -> Any:
        if self.uniform is not None:
            return self.uniform[0] if self.width == 1 else self.uniform
        if self.width == 1:
            return self.internal[i]
        return (self.internal[3 * i], self.internal[3 * i + 1], self.internal[3 * i + 2])

    def on_patch(self, patch: Patch, k: int) -> Any:
        """The value on face ``k`` of the patch, or None when the file gives none."""
        values = self.boundary.get(patch.name)
        if values is None:
            return None
        if isinstance(values, tuple):
            return values[0] if self.width == 1 else values
        if self.width == 1:
            return values[k]
        return (values[3 * k], values[3 * k + 1], values[3 * k + 2])


def _entry(text: str, start: int) -> Tuple[Any, bool]:
    """The value after a keyword at ``start``: (flat list or tuple, is uniform)."""
    end = text.find(";", start)
    if end < 0:
        raise ResultError("a field file is cut short")
    value = text[start:end].strip()
    if value.startswith("uniform"):
        return tuple(_floats(value[len("uniform"):])), True
    m = re.match(r"nonuniform\s+List<\w+>\s*", value)
    if not m:
        raise ResultError("unexpected field value: %s" % value[:60])
    short = _SHORT.match(value[m.end():])
    if short:  # every entry the same
        return tuple(_floats(short.group(2))), True
    numbers = _floats(value[m.end():])
    return numbers[1:], False  # the first number is the count


def read_field(text: str) -> Field:
    text = _body(text)
    vector = bool(re.search(r"List<vector>|uniform\s*\(", text))
    i = text.find("internalField")
    if i < 0:
        raise ResultError("a field file has no internalField")
    internal, uniform = _entry(text, i + len("internalField"))
    boundary: Dict[str, Any] = {}
    b = text.find("boundaryField", i)
    if b >= 0:
        # a patch is a name on a line of its own, then a block that ends at a line with only "}"
        for m in re.finditer(r"\n[ \t]*([^\s{};]+)[ \t]*\n[ \t]*\{(.*?)\n[ \t]*\}", text[b:], re.S):
            block = m.group(2)
            v = re.search(r"(?:^|\n)\s*value\s+", block)
            if not v:
                boundary[m.group(1)] = None
                continue
            values, same = _entry(block + ";", v.end())
            boundary[m.group(1)] = values
    width = 3 if vector else 1
    if uniform:
        return Field(width, array("d"), tuple(internal), boundary)
    return Field(width, internal, None, boundary)


def time_folders(case: str) -> List[Tuple[float, str]]:
    """(time, folder name) of the case's time folders, in order."""
    out: List[Tuple[float, str]] = []
    for name in os.listdir(case):
        if os.path.isdir(os.path.join(case, name)):
            try:
                out.append((float(name), name))
            except ValueError:
                pass
    return sorted(out)


def read_time(case: str, time_name: str, names: Sequence[str]) -> Dict[str, Field]:
    out: Dict[str, Field] = {}
    for n in names:
        path = os.path.join(case, time_name, n)
        if os.path.exists(path):
            out[n] = read_field(_read(path))
    return out


# ----------------------------------------------------------------------
# geometry of the mesh
# ----------------------------------------------------------------------

def face_geometry(mesh: Mesh, f: int) -> Tuple[Vec, Vec]:
    """(centre, area vector) of a face; the vector points out of the face's owner cell."""
    pts = [mesh.point(i) for i in mesh.faces[f]]
    n = len(pts)
    if n == 3:
        a = cross(sub(pts[1], pts[0]), sub(pts[2], pts[0]))
        return ((pts[0][0] + pts[1][0] + pts[2][0]) / 3.0, (pts[0][1] + pts[1][1] + pts[2][1]) / 3.0,
                (pts[0][2] + pts[1][2] + pts[2][2]) / 3.0), (0.5 * a[0], 0.5 * a[1], 0.5 * a[2])
    cx = sum(p[0] for p in pts) / n
    cy = sum(p[1] for p in pts) / n
    cz = sum(p[2] for p in pts) / n
    sx = sy = sz = 0.0
    mx = my = mz = weight = 0.0
    for i in range(n):
        p, q = pts[i], pts[(i + 1) % n]
        a = cross((q[0] - p[0], q[1] - p[1], q[2] - p[2]), (cx - p[0], cy - p[1], cz - p[2]))
        sx += a[0]
        sy += a[1]
        sz += a[2]
        w = math.sqrt(a[0] * a[0] + a[1] * a[1] + a[2] * a[2])
        weight += w
        mx += w * (p[0] + q[0] + cx)
        my += w * (p[1] + q[1] + cy)
        mz += w * (p[2] + q[2] + cz)
    if weight > 0.0:
        centre = (mx / (3.0 * weight), my / (3.0 * weight), mz / (3.0 * weight))
    else:
        centre = (cx, cy, cz)
    return centre, (0.5 * sx, 0.5 * sy, 0.5 * sz)


def cell_centres(mesh: Mesh, cells: Iterable[int]) -> Dict[int, Vec]:
    """Centres of the given cells (the volume-weighted mean of the pyramids on their faces)."""
    wanted = set(cells)
    faces_of: Dict[int, List[Tuple[int, float]]] = {c: [] for c in wanted}
    for f, c in enumerate(mesh.owner):
        if c in wanted:
            faces_of[c].append((f, 1.0))
    for f, c in enumerate(mesh.neighbour):
        if c in wanted:
            faces_of[c].append((f, -1.0))
    geometry: Dict[int, Tuple[Vec, Vec]] = {}
    out: Dict[int, Vec] = {}
    for c, faces in faces_of.items():
        parts = []
        for f, sign in faces:
            g = geometry.get(f)
            if g is None:
                g = geometry[f] = face_geometry(mesh, f)
            parts.append((g[0], g[1], sign))
        if not parts:
            continue
        ex = sum(p[0][0] for p in parts) / len(parts)
        ey = sum(p[0][1] for p in parts) / len(parts)
        ez = sum(p[0][2] for p in parts) / len(parts)
        total = sx = sy = sz = 0.0
        for centre, area, sign in parts:
            v = sign * (area[0] * (centre[0] - ex) + area[1] * (centre[1] - ey) + area[2] * (centre[2] - ez))
            v = max(v, 1e-300)
            total += v
            sx += v * (0.75 * centre[0] + 0.25 * ex)
            sy += v * (0.75 * centre[1] + 0.25 * ey)
            sz += v * (0.75 * centre[2] + 0.25 * ez)
        out[c] = (sx / total, sy / total, sz / total)
    return out


# ----------------------------------------------------------------------
# the force on the walls
# ----------------------------------------------------------------------

@dataclass
class WallLoads:
    pressure: Vec  # N, force of the fluid's pressure on the walls
    viscous: Vec  # N, of its friction
    moment: Vec  # N m about the reference point
    area: float  # m^2
    y_plus_mean: float
    y_plus_max: float
    faces: List[int]  # the wall faces, and for each:
    centres: List[Vec]
    pressures: List[float]  # Pa (gauge)
    shear: List[float]  # Pa, the size of the wall shear stress

    @property
    def total(self) -> Vec:
        return (self.pressure[0] + self.viscous[0], self.pressure[1] + self.viscous[1],
                self.pressure[2] + self.viscous[2])


def wall_loads(mesh: Mesh, fields: Dict[str, Field], patches: Sequence[str], density: float, viscosity: float,
               about: Sequence[float] = (0.0, 0.0, 0.0), centres: Optional[Dict[int, Vec]] = None) -> WallLoads:
    """The force the fluid puts on the walls of ``patches``.

    Per wall face: the pressure of the cell at the wall times the face's area vector, plus the shear
    stress ``mu_eff x (velocity along the wall in that cell) / (the cell centre's distance from the
    wall)``, with the eddy viscosity the wall function put on the face. ``viscosity`` is the
    fluid's dynamic one (Pa s). ``centres`` are the centres of the cells at the walls, when the
    caller has them already (:func:`cell_centres` takes a while on a large mesh)."""
    p, u, nut = fields["p"], fields["U"], fields.get("nut")
    nu = viscosity / density
    faces = mesh.patch_faces(patches)
    if centres is None:
        centres = cell_centres(mesh, {mesh.owner[f] for f in faces})
    fp = [0.0, 0.0, 0.0]
    fv = [0.0, 0.0, 0.0]
    mo = [0.0, 0.0, 0.0]
    area = yp_sum = yp_max = 0.0
    out_centres: List[Vec] = []
    out_p: List[float] = []
    out_tau: List[float] = []
    for name in patches:
        patch = mesh.patches.get(name)
        if patch is None:
            continue
        for k in range(patch.size):
            f = patch.start + k
            c = mesh.owner[f]
            centre, s = face_geometry(mesh, f)
            a = math.sqrt(s[0] * s[0] + s[1] * s[1] + s[2] * s[2])
            if a <= 0.0:
                out_centres.append(centre)
                out_p.append(0.0)
                out_tau.append(0.0)
                continue
            n = (s[0] / a, s[1] / a, s[2] / a)
            pf = p.on_patch(patch, k)
            if pf is None:
                pf = p.cell(c)
            pressure = density * pf
            uc = u.cell(c)
            uw = u.on_patch(patch, k) or (0.0, 0.0, 0.0)
            rel = (uc[0] - uw[0], uc[1] - uw[1], uc[2] - uw[2])
            along = rel[0] * n[0] + rel[1] * n[1] + rel[2] * n[2]
            tangent = (rel[0] - along * n[0], rel[1] - along * n[1], rel[2] - along * n[2])
            cc = centres[c]
            d = (centre[0] - cc[0]) * n[0] + (centre[1] - cc[1]) * n[1] + (centre[2] - cc[2]) * n[2]
            d = max(d, 1e-12)
            eddy = nut.on_patch(patch, k) if nut is not None else 0.0
            mu_eff = density * (nu + (eddy or 0.0))
            tau = (mu_eff * tangent[0] / d, mu_eff * tangent[1] / d, mu_eff * tangent[2] / d)
            size = math.sqrt(tau[0] * tau[0] + tau[1] * tau[1] + tau[2] * tau[2])
            force = (pressure * s[0] + tau[0] * a, pressure * s[1] + tau[1] * a, pressure * s[2] + tau[2] * a)
            for i in range(3):
                fp[i] += pressure * s[i]
                fv[i] += tau[i] * a
            arm = (centre[0] - about[0], centre[1] - about[1], centre[2] - about[2])
            m = cross(arm, force)
            mo[0] += m[0]
            mo[1] += m[1]
            mo[2] += m[2]
            y_plus = d * math.sqrt(size / density) / nu
            yp_sum += y_plus * a
            yp_max = max(yp_max, y_plus)
            area += a
            out_centres.append(centre)
            out_p.append(pressure)
            out_tau.append(size)
    return WallLoads((fp[0], fp[1], fp[2]), (fv[0], fv[1], fv[2]), (mo[0], mo[1], mo[2]), area,
                     yp_sum / area if area > 0 else 0.0, yp_max, faces, out_centres, out_p, out_tau)


# ----------------------------------------------------------------------
# openings
# ----------------------------------------------------------------------

@dataclass
class OpeningFlow:
    name: str
    area: float  # m^2 of the mesh's patch
    flow: float  # m^3/s out of the fluid volume (negative: in)
    pressure: float  # Pa (gauge), mean static pressure over the area
    faces: int
    backflow: float = 0.0  # m^3/s crossing the opening against its net flow

    @property
    def speed(self) -> float:
        """Mean speed through the opening, m/s."""
        return abs(self.flow) / self.area if self.area > 0 else 0.0

    def total_pressure(self, density: float) -> float:
        """Static pressure plus the dynamic pressure of the mean speed."""
        return self.pressure + 0.5 * density * self.speed ** 2


def opening_flow(mesh: Mesh, fields: Dict[str, Field], name: str, density: float) -> OpeningFlow:
    patch = mesh.patches.get(name)
    if patch is None or patch.size == 0:
        return OpeningFlow(name, 0.0, 0.0, 0.0, 0)
    p, phi = fields["p"], fields["phi"]
    area = weighted = out = back = 0.0
    for k in range(patch.size):
        f = patch.start + k
        _centre, s = face_geometry(mesh, f)
        a = math.sqrt(s[0] * s[0] + s[1] * s[1] + s[2] * s[2])
        pf = p.on_patch(patch, k)
        if pf is None:
            pf = p.cell(mesh.owner[f])
        area += a
        weighted += pf * a
        q = phi.on_patch(patch, k) or 0.0
        if q >= 0.0:
            out += q
        else:
            back -= q
    return OpeningFlow(name, area, out - back, density * weighted / area if area > 0 else 0.0, patch.size,
                       min(out, back))


def speed_range(u: Field) -> Tuple[float, int]:
    """(the highest speed in any cell, that cell)."""
    if u.uniform is not None:
        return math.sqrt(sum(x * x for x in u.uniform)), 0
    best, where = -1.0, 0
    v = u.internal
    for i in range(0, len(v) - 2, 3):
        s = v[i] * v[i] + v[i + 1] * v[i + 1] + v[i + 2] * v[i + 2]
        if s > best:
            best, where = s, i // 3
    return math.sqrt(max(best, 0.0)), where


# ----------------------------------------------------------------------
# has the solution settled?
# ----------------------------------------------------------------------

STEADY_TOLERANCE = 0.01
STEADY_WINDOW = 3


def steadiness(values: Sequence[float], scale: float, tolerance: float = STEADY_TOLERANCE,
               window: int = STEADY_WINDOW) -> Dict[str, Any]:
    """Whether a monitored number has stopped changing: its last ``window`` samples (one per batch
    of iterations) lie within ``tolerance`` of each other, relative to their mean or, for a number
    near zero, to ``scale``. Returns the mean of those samples and their spread as a share."""
    last = list(values[-window:])
    if not last:
        return {"mean": 0.0, "spread": 1.0, "steady": False, "samples": 0}
    mean = sum(last) / len(last)
    reference = max(abs(mean), abs(scale), 1e-300)
    spread = (max(last) - min(last)) / reference
    return {"mean": mean, "spread": spread, "steady": len(last) >= window and spread <= tolerance,
            "samples": len(values)}


def residuals(log: str) -> Dict[str, float]:
    """The initial residuals of the last iteration in a simpleFoam log."""
    out: Dict[str, float] = {}
    tail = log[-20000:]
    start = tail.rfind("\nTime = ")
    for m in re.finditer(r"Solving for (\w+), Initial residual = ([-+\deE.na]+)", tail[max(start, 0):]):
        try:
            out[m.group(1)] = float(m.group(2))
        except ValueError:
            out[m.group(1)] = float("nan")
    return out


def mesh_check(log: str) -> Dict[str, Any]:
    """What checkMesh said: cells, the worst non-orthogonality and skewness, failed checks."""
    out: Dict[str, Any] = {}
    m = re.search(r"\bcells:\s+(\d+)", log)
    if m:
        out["cells"] = int(m.group(1))
    m = re.search(r"non-orthogonality Max:\s*([\d.eE+-]+)", log)
    if m:
        out["max_non_orthogonality_deg"] = round(float(m.group(1)), 1)
    m = re.search(r"Max skewness = ([\d.eE+-]+)", log)
    if m:
        out["max_skewness"] = round(float(m.group(1)), 2)
    m = re.search(r"Failed (\d+) mesh checks", log)
    out["failed_checks"] = int(m.group(1)) if m else 0
    return out


# ----------------------------------------------------------------------
# a cut through the flow
# ----------------------------------------------------------------------

def plane_axes(normal: Sequence[float], right: Optional[Sequence[float]] = None) -> Tuple[Vec, Vec, Vec]:
    """(u, v, n): the picture's right and up directions on the plane, and its unit normal. ``right``
    is the direction to put to the right as far as the plane allows."""
    size = math.sqrt(dot(normal, normal))
    if size < 1e-12:
        raise ValueError("the cut plane's normal has no length")
    n = (normal[0] / size, normal[1] / size, normal[2] / size)
    candidates = [right] if right is not None else []
    candidates += [(1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0)]
    for cand in candidates:
        if cand is None:
            continue
        along = dot(cand, n)
        u = (cand[0] - along * n[0], cand[1] - along * n[1], cand[2] - along * n[2])
        size = math.sqrt(dot(u, u))
        if size > 0.3:
            u = (u[0] / size, u[1] / size, u[2] / size)
            return u, cross(n, u), n
    raise ValueError("no direction on the cut plane")  # pragma: no cover - one of the axes always works


def slice_cells(mesh: Mesh, origin: Sequence[float], normal: Sequence[float],
                right: Optional[Sequence[float]] = None) -> List[Tuple[int, Polygon]]:
    """Where a plane cuts the mesh: (cell, its cut polygon in the plane's own 2D coordinates) for
    every cell the plane crosses. The cells are convex enough for the polygon to be the hull of the
    points where the plane crosses the cell's edges."""
    u, v, n = plane_axes(normal, right)
    pts = mesh.points
    ox, oy, oz = origin[0], origin[1], origin[2]
    dist: List[float] = []
    for i in range(0, len(pts), 3):
        d = (pts[i] - ox) * n[0] + (pts[i + 1] - oy) * n[1] + (pts[i + 2] - oz) * n[2]
        dist.append(d if d != 0.0 else 1e-300)
    crossings: Dict[int, List[Tuple[float, float]]] = {}
    owner, neighbour = mesh.owner, mesh.neighbour
    inner = len(neighbour)
    for f, face in enumerate(mesh.faces):
        first = dist[face[0]] > 0.0
        for k in face:
            if (dist[k] > 0.0) != first:
                break
        else:
            continue
        found: List[Tuple[float, float]] = []
        count = len(face)
        for i in range(count):
            a, b = face[i], face[(i + 1) % count]
            da, db = dist[a], dist[b]
            if (da > 0.0) != (db > 0.0):
                t = da / (da - db)
                x = pts[3 * a] + t * (pts[3 * b] - pts[3 * a]) - ox
                y = pts[3 * a + 1] + t * (pts[3 * b + 1] - pts[3 * a + 1]) - oy
                z = pts[3 * a + 2] + t * (pts[3 * b + 2] - pts[3 * a + 2]) - oz
                found.append((x * u[0] + y * u[1] + z * u[2], x * v[0] + y * v[1] + z * v[2]))
        crossings.setdefault(owner[f], []).extend(found)
        if f < inner:
            crossings.setdefault(neighbour[f], []).extend(found)
    out: List[Tuple[int, Polygon]] = []
    for c, found in crossings.items():
        if len(found) < 3:
            continue
        cx = sum(q[0] for q in found) / len(found)
        cy = sum(q[1] for q in found) / len(found)
        ring = sorted(set(found), key=lambda q: math.atan2(q[1] - cy, q[0] - cx))
        if len(ring) >= 3:
            out.append((c, ring))
    return out
