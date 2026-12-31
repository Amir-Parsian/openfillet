"""Design for manufacturing: geometry analysis, rules and reports, without FreeCAD.

``dfm_tools`` turns a FreeCAD shape (or mesh) into a :class:`Model`: triangles that remember the face
they came from, the shape's cylinders and edges with their adjacent faces, and a few facts about its
solids. Everything here works on that model with the standard library only, so the rules are unit
tested without FreeCAD:

* :class:`TriMesh` casts rays through the triangles (a bounding volume hierarchy keeps that fast in
  plain Python): wall thickness is the distance a ray travels inward from a surface point to the
  opposite wall, and a surface point can be reached from a direction when a ray from it in that
  direction leaves the part.
* :func:`check_printability` (FDM, SLA) and :func:`check_machinability` (CNC milling, sheet metal,
  injection moulding) apply the rules and return a :func:`report`: a verdict, the issues (severity,
  measured value against its limit, the faces and edges involved, a suggested fix) and the list of
  checks that ran.

These are heuristics on a tessellated model, meant to catch the usual design mistakes early; they are
not a slicer or a CAM system. ``docs/dfm.md`` describes each check, its method and its limits.
"""

from __future__ import annotations

import math
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

Vec = Tuple[float, float, float]

AXES: Dict[str, Vec] = {
    "+Z": (0.0, 0.0, 1.0), "-Z": (0.0, 0.0, -1.0),
    "+X": (1.0, 0.0, 0.0), "-X": (-1.0, 0.0, 0.0),
    "+Y": (0.0, 1.0, 0.0), "-Y": (0.0, -1.0, 0.0),
}
AXIS_NAMES: List[str] = list(AXES)

SEVERITIES = ("error", "warning", "info")
VERDICTS = {"error": "fail", "warning": "warn"}
MAX_ISSUES_PER_CHECK = 8

PRINT_DEFAULTS: Dict[str, Dict[str, Any]] = {
    "FDM": {"nozzle_diameter": 0.4, "max_overhang_angle": 45.0, "max_bridge": 10.0, "min_feature": 2.0,
            "build_volume": [220.0, 220.0, 250.0]},
    "SLA": {"max_overhang_angle": 60.0, "min_wall": 0.6, "min_feature": 0.5, "build_volume": [145.0, 145.0, 185.0]},
}

MACHINING_DEFAULTS: Dict[str, Dict[str, Any]] = {
    "cnc_milling": {"tool_diameter": 6.0, "min_wall": 1.0, "max_depth_ratio": 4.0},
    "injection_molding": {"pull_direction": "+Z", "min_draft": 1.0, "min_wall": 0.8},
    "sheet_metal": {"min_bend_radius_ratio": 1.0},
}

DISCLAIMER = ("Heuristic checks on a tessellated model: they catch common design mistakes, but are no "
              "substitute for a slicer or CAM simulation.")


# ----------------------------------------------------------------------------------------------
# vectors
# ----------------------------------------------------------------------------------------------


def add(a: Sequence[float], b: Sequence[float]) -> Vec:
    return (a[0] + b[0], a[1] + b[1], a[2] + b[2])


def sub(a: Sequence[float], b: Sequence[float]) -> Vec:
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def scale(a: Sequence[float], s: float) -> Vec:
    return (a[0] * s, a[1] * s, a[2] * s)


def dot(a: Sequence[float], b: Sequence[float]) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def cross(a: Sequence[float], b: Sequence[float]) -> Vec:
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def norm(a: Sequence[float]) -> float:
    return math.sqrt(dot(a, a))


def unit(a: Sequence[float]) -> Vec:
    n = norm(a)
    return (a[0] / n, a[1] / n, a[2] / n) if n > 0 else (0.0, 0.0, 0.0)


def rnd(x: float, nd: int = 3) -> float:
    v = round(float(x), nd)
    return 0.0 if v == 0 else v


def rvec(v: Sequence[float], nd: int = 3) -> List[float]:
    return [rnd(c, nd) for c in v]


def axis_name(v: Sequence[float], tol: float = 1e-6) -> Optional[str]:
    for name, a in AXES.items():
        if dot(v, a) > 1 - tol:
            return name
    return None


def direction_text(v: Sequence[float]) -> str:
    return axis_name(v) or "[%s]" % ", ".join("%g" % rnd(c, 3) for c in v)


def face_name(index: int) -> str:
    return "Face%d" % (index + 1)


def edge_name(index: int) -> str:
    return "Edge%d" % (index + 1)


def rotation_to_up(u: Sequence[float]) -> Dict[str, Any]:
    """The rotation that turns direction ``u`` to +Z (so the part prints with ``u`` up)."""
    z = (0.0, 0.0, 1.0)
    c = max(-1.0, min(1.0, dot(u, z)))
    angle = math.degrees(math.acos(c))
    if angle < 1e-6:
        return {"axis": [0.0, 0.0, 1.0], "angle": 0.0}
    ax = cross(u, z)
    if norm(ax) < 1e-9:  # u is -Z: any horizontal axis
        ax = (1.0, 0.0, 0.0)
    return {"axis": rvec(unit(ax), 4), "angle": rnd(angle, 2)}


def point_segment_distance(p: Sequence[float], a: Sequence[float], b: Sequence[float]) -> float:
    ab = sub(b, a)
    L2 = dot(ab, ab)
    t = 0.0 if L2 <= 0 else max(0.0, min(1.0, dot(sub(p, a), ab) / L2))
    return norm(sub(p, add(a, scale(ab, t))))


def polyline_distance(p: Sequence[float], pts: Sequence[Sequence[float]]) -> Tuple[float, Vec]:
    """Distance from ``p`` to a polyline, and the closest point on it."""
    best, at = math.inf, (0.0, 0.0, 0.0)
    if len(pts) == 1:
        return norm(sub(p, pts[0])), tuple(pts[0])  # type: ignore[return-value]
    for i in range(len(pts) - 1):
        a, b = pts[i], pts[i + 1]
        ab = sub(b, a)
        L2 = dot(ab, ab)
        t = 0.0 if L2 <= 0 else max(0.0, min(1.0, dot(sub(p, a), ab) / L2))
        q = add(a, scale(ab, t))
        d = norm(sub(p, q))
        if d < best:
            best, at = d, q
    return best, at


# ----------------------------------------------------------------------------------------------
# triangles and rays
# ----------------------------------------------------------------------------------------------

_LEAF = 6


class TriMesh:
    """Triangles with the face each one came from, and ray casting through them.

    ``points`` are (x, y, z) tuples, ``tris`` index triples whose winding gives the outward normal
    (counter-clockwise seen from outside), ``face_of`` the face index of each triangle.
    """

    def __init__(self, points: Sequence[Sequence[float]], tris: Sequence[Sequence[int]],
                 face_of: Optional[Sequence[int]] = None) -> None:
        self.points: List[Vec] = [(float(p[0]), float(p[1]), float(p[2])) for p in points]
        self.tris: List[Tuple[int, int, int]] = [(int(t[0]), int(t[1]), int(t[2])) for t in tris]
        self.face_of: List[int] = [int(f) for f in face_of] if face_of is not None else [0] * len(self.tris)
        self.v0: List[Vec] = []
        self.e1: List[Vec] = []
        self.e2: List[Vec] = []
        self.normal: List[Vec] = []
        self.area: List[float] = []
        self.centroid: List[Vec] = []
        for a, b, c in self.tris:
            pa, pb, pc = self.points[a], self.points[b], self.points[c]
            e1, e2 = sub(pb, pa), sub(pc, pa)
            n = cross(e1, e2)
            ln = norm(n)
            self.v0.append(pa)
            self.e1.append(e1)
            self.e2.append(e2)
            self.normal.append(scale(n, 1.0 / ln) if ln > 0 else (0.0, 0.0, 0.0))
            self.area.append(ln / 2.0)
            self.centroid.append(((pa[0] + pb[0] + pc[0]) / 3.0, (pa[1] + pb[1] + pc[1]) / 3.0,
                                  (pa[2] + pb[2] + pc[2]) / 3.0))
        self.face_count = (max(self.face_of) + 1) if self.face_of else 0
        self.faces: Dict[int, List[int]] = {}
        for i, f in enumerate(self.face_of):
            self.faces.setdefault(f, []).append(i)
        if self.points:
            xs, ys, zs = zip(*self.points)
            self.bbox = ((min(xs), min(ys), min(zs)), (max(xs), max(ys), max(zs)))
        else:
            self.bbox = ((0.0, 0.0, 0.0), (0.0, 0.0, 0.0))
        self.diagonal = norm(sub(self.bbox[1], self.bbox[0]))
        self._build()

    # -- bounding volume hierarchy -------------------------------------------------------------
    def _build(self) -> None:
        order = [i for i in range(len(self.tris)) if self.area[i] > 0]
        self.order = order
        self.nodes: List[List[Any]] = []
        if not order:
            return
        tmin: List[Vec] = []
        tmax: List[Vec] = []
        for a, b, c in self.tris:
            pa, pb, pc = self.points[a], self.points[b], self.points[c]
            tmin.append((min(pa[0], pb[0], pc[0]), min(pa[1], pb[1], pc[1]), min(pa[2], pb[2], pc[2])))
            tmax.append((max(pa[0], pb[0], pc[0]), max(pa[1], pb[1], pc[1]), max(pa[2], pb[2], pc[2])))
        cen = self.centroid

        def make(s: int, e: int) -> int:
            lo = [math.inf] * 3
            hi = [-math.inf] * 3
            for i in order[s:e]:
                a, b = tmin[i], tmax[i]
                for k in range(3):
                    if a[k] < lo[k]:
                        lo[k] = a[k]
                    if b[k] > hi[k]:
                        hi[k] = b[k]
            self.nodes.append([tuple(lo), tuple(hi), -1, -1, s, e])
            return len(self.nodes) - 1

        stack = [make(0, len(order))]
        while stack:
            ni = stack.pop()
            node = self.nodes[ni]
            s, e = node[4], node[5]
            if e - s <= _LEAF:
                continue
            clo = [math.inf] * 3
            chi = [-math.inf] * 3
            for i in order[s:e]:
                c = cen[i]
                for k in range(3):
                    if c[k] < clo[k]:
                        clo[k] = c[k]
                    if c[k] > chi[k]:
                        chi[k] = c[k]
            axis = max(range(3), key=lambda k: chi[k] - clo[k])
            part = sorted(order[s:e], key=lambda i: cen[i][axis])
            order[s:e] = part
            mid = (s + e) // 2
            left, right = make(s, mid), make(mid, e)
            node[2], node[3] = left, right
            stack.extend((left, right))

    def ray(self, o: Sequence[float], d: Sequence[float], t_min: float = 0.0,
            t_max: float = math.inf) -> Optional[Tuple[float, int]]:
        """The nearest triangle a ray from ``o`` along ``d`` (unit) crosses in (t_min, t_max):
        (distance, triangle index), or None."""
        if not self.nodes:
            return None
        ox, oy, oz = o
        dx, dy, dz = d
        inv = [1.0 / c if c != 0 else (math.inf if c >= 0 else -math.inf) for c in (dx, dy, dz)]
        best_t, best = t_max, -1
        nodes, order = self.nodes, self.order
        V0, E1, E2 = self.v0, self.e1, self.e2
        stack = [0]
        while stack:
            node = nodes[stack.pop()]
            lo, hi = node[0], node[1]
            t0, t1 = t_min, best_t
            hit = True
            for k, oc in ((0, ox), (1, oy), (2, oz)):
                ik = inv[k]
                if math.isinf(ik):
                    if oc < lo[k] or oc > hi[k]:
                        hit = False
                        break
                    continue
                a = (lo[k] - oc) * ik
                b = (hi[k] - oc) * ik
                if a > b:
                    a, b = b, a
                if a > t0:
                    t0 = a
                if b < t1:
                    t1 = b
                if t0 > t1:
                    hit = False
                    break
            if not hit:
                continue
            if node[2] >= 0:
                stack.append(node[2])
                stack.append(node[3])
                continue
            for ti in order[node[4]:node[5]]:
                e1 = E1[ti]
                e2 = E2[ti]
                # Moller-Trumbore, both sides
                px = dy * e2[2] - dz * e2[1]
                py = dz * e2[0] - dx * e2[2]
                pz = dx * e2[1] - dy * e2[0]
                det = e1[0] * px + e1[1] * py + e1[2] * pz
                if -1e-14 < det < 1e-14:
                    continue
                idet = 1.0 / det
                v0 = V0[ti]
                tx, ty, tz = ox - v0[0], oy - v0[1], oz - v0[2]
                u = (tx * px + ty * py + tz * pz) * idet
                if u < -1e-9 or u > 1 + 1e-9:
                    continue
                qx = ty * e1[2] - tz * e1[1]
                qy = tz * e1[0] - tx * e1[2]
                qz = tx * e1[1] - ty * e1[0]
                v = (dx * qx + dy * qy + dz * qz) * idet
                if v < -1e-9 or u + v > 1 + 1e-9:
                    continue
                t = (e2[0] * qx + e2[1] * qy + e2[2] * qz) * idet
                if t_min < t < best_t:
                    best_t, best = t, ti
        return (best_t, best) if best >= 0 else None

    # -- sampling -------------------------------------------------------------------------------
    def total_area(self, faces: Optional[Iterable[int]] = None) -> float:
        if faces is None:
            return sum(self.area)
        return sum(self.area[t] for f in faces for t in self.faces.get(f, ()))

    def samples(self, budget: int = 2000, min_spacing: float = 0.0) -> List[Tuple[Vec, Vec, int]]:
        """Points spread evenly over the surface: (point, outward normal, face index). Every
        triangle gets at least one; larger ones a lattice of points about ``spacing`` apart."""
        total = self.total_area()
        if total <= 0:
            return []
        spacing = max(min_spacing, math.sqrt(total / max(budget, 1)))
        out: List[Tuple[Vec, Vec, int]] = []
        for ti in range(len(self.tris)):
            area = self.area[ti]
            if area <= 0:
                continue
            k = max(1, int(math.ceil(math.sqrt(2.0 * area) / spacing)))
            k = min(k, 40)
            v0, e1, e2, n, f = self.v0[ti], self.e1[ti], self.e2[ti], self.normal[ti], self.face_of[ti]
            for i in range(k):
                for j in range(k - i):
                    for a, b in (((i + 1 / 3.0) / k, (j + 1 / 3.0) / k), ((i + 2 / 3.0) / k, (j + 2 / 3.0) / k)):
                        if a + b > 1 + 1e-9:
                            continue
                        out.append((add(v0, add(scale(e1, a), scale(e2, b))), n, f))
        if len(out) > budget * 1.5:
            out = _thin_out(out, budget)
        return out

    def heights(self, u: Sequence[float]) -> List[float]:
        return [dot(p, u) for p in self.points]


def _thin_out(samples: List[Tuple[Vec, Vec, int]], budget: int) -> List[Tuple[Vec, Vec, int]]:
    """Keep about ``budget`` samples, at least three per face."""
    by_face: Dict[int, List[Tuple[Vec, Vec, int]]] = {}
    for s in samples:
        by_face.setdefault(s[2], []).append(s)
    keep = float(budget) / len(samples)
    out: List[Tuple[Vec, Vec, int]] = []
    for lst in by_face.values():
        n = max(min(3, len(lst)), int(round(len(lst) * keep)))
        step = len(lst) / float(n)
        out.extend(lst[int(i * step)] for i in range(n))
    return out


# ----------------------------------------------------------------------------------------------
# the model the checks work on
# ----------------------------------------------------------------------------------------------


class Model:
    """What the checks know about a part.

    * ``mesh``: the triangles (:class:`TriMesh`), face indices as in the shape;
    * ``faces``: per face {index, type ('Plane', 'Cylinder', ...), area, normal (planar faces)};
    * ``cylinders``: per cylindrical face {face, radius, axis, center, span (degrees), concave,
      range [a0, a1] along the axis from ``center``};
    * ``edges``: per edge {index, line, direction, length, mid, points (polyline), faces [i, j],
      into [w_i, w_j] (unit vectors from the edge into each face, perpendicular to it), normals,
      concave (True / False / None for tangent or open edges)};
    * ``info``: {solids, shells, open_shells, valid, voids [{volume, faces}], mesh: {closed,
      non_manifold, self_intersecting, components, flipped}} (what is known).
    """

    def __init__(self, mesh: TriMesh, faces: Optional[List[Dict[str, Any]]] = None,
                 edges: Optional[List[Dict[str, Any]]] = None, cylinders: Optional[List[Dict[str, Any]]] = None,
                 info: Optional[Dict[str, Any]] = None, is_mesh: bool = False) -> None:
        self.mesh = mesh
        self.faces = faces or []
        self.edges = edges or []
        self.cylinders = cylinders or []
        self.info = info or {}
        self.is_mesh = is_mesh
        self._vertex_graph: Optional[Tuple[List[Vec], List[List[int]], List[set]]] = None
        self.vertex_tris: List[List[int]] = []
        self._samples: Dict[int, List[Tuple[Vec, Vec, int]]] = {}

    @property
    def size(self) -> float:
        return self.mesh.diagonal or 1.0

    @property
    def eps(self) -> float:
        return max(self.size * 2e-5, 1e-4)

    def face_type(self, f: int) -> str:
        if 0 <= f < len(self.faces):
            return self.faces[f].get("type", "")
        return ""

    def samples(self, budget: int = 2000) -> List[Tuple[Vec, Vec, int]]:
        if budget not in self._samples:
            self._samples[budget] = self.mesh.samples(budget)
        return self._samples[budget]

    def face_points(self, f: int) -> List[Vec]:
        m = self.mesh
        return [m.points[i] for t in m.faces.get(f, ()) for i in m.tris[t]]

    def vertex_graph(self) -> Tuple[List[Vec], List[List[int]], List[set]]:
        """Vertices merged across faces: (points, neighbours, faces of each vertex). The triangles
        around each vertex are in ``vertex_tris``."""
        if self._vertex_graph is None:
            m = self.mesh
            q = max(self.size * 1e-6, 1e-6)
            key_to: Dict[Tuple[int, int, int], int] = {}
            remap: List[int] = []
            pts: List[Vec] = []
            for p in m.points:
                key = (int(round(p[0] / q)), int(round(p[1] / q)), int(round(p[2] / q)))
                idx = key_to.get(key)
                if idx is None:
                    idx = key_to[key] = len(pts)
                    pts.append(p)
                remap.append(idx)
            nbr: List[set] = [set() for _ in pts]
            vfaces: List[set] = [set() for _ in pts]
            self.vertex_tris = [[] for _ in pts]
            for ti, (a, b, c) in enumerate(m.tris):
                a, b, c = remap[a], remap[b], remap[c]
                f = m.face_of[ti]
                for x in {a, b, c}:
                    self.vertex_tris[x].append(ti)
                for x, y in ((a, b), (b, c), (c, a)):
                    if x != y:
                        nbr[x].add(y)
                        nbr[y].add(x)
                vfaces[a].add(f)
                vfaces[b].add(f)
                vfaces[c].add(f)
            self._vertex_graph = (pts, [sorted(s) for s in nbr], vfaces)
        return self._vertex_graph

    def edges_of_face(self, f: int) -> List[Dict[str, Any]]:
        return [e for e in self.edges if f in e.get("faces", ())]

    def stock_faces(self) -> set:
        """Flat faces on the part's bounding box, facing out: the faces of a block of raw stock."""
        lo, hi = self.mesh.bbox
        tol = max(self.size * 1e-6, 1e-4)
        out = set()
        for f in self.faces:
            n = f.get("normal")
            name = axis_name(n, 1e-6) if n is not None and f.get("type") == "Plane" else None
            if name is None:
                continue
            k = "XYZ".index(name[1])
            bound = hi[k] if name[0] == "+" else lo[k]
            if all(abs(p[k] - bound) <= tol for p in self.face_points(f["index"])):
                out.add(f["index"])
        return out


# ----------------------------------------------------------------------------------------------
# reports
# ----------------------------------------------------------------------------------------------


def issue(check: str, severity: str, message: str, value: Optional[float] = None, limit: Optional[float] = None,
          unit: str = "mm", faces: Iterable[int] = (), edges: Iterable[int] = (),
          location: Optional[Sequence[float]] = None, fix: str = "", **extra: Any) -> Dict[str, Any]:
    """One finding. ``faces``/``edges`` are indices (named Face1, Edge1 in the result)."""
    if severity not in SEVERITIES:
        raise ValueError("unknown severity %r" % severity)
    out: Dict[str, Any] = {"check": check, "severity": severity, "message": message}
    if value is not None:
        out["value"] = rnd(value, 3)
    if limit is not None:
        out["limit"] = rnd(limit, 3)
    if value is not None or limit is not None:
        out["unit"] = unit
    out["faces"] = [face_name(f) for f in sorted(set(faces))]
    out["edges"] = [edge_name(e) for e in sorted(set(edges))]
    if location is not None:
        out["location"] = rvec(location)
    if fix:
        out["fix"] = fix
    for k, v in extra.items():
        if v is not None:
            out[k] = v
    return out


def check_status(check: str, title: str, issues: Sequence[Dict[str, Any]], detail: str = "",
                 skipped: str = "") -> Dict[str, Any]:
    """What a check found: status pass / warn / fail (or skipped, with the reason)."""
    if skipped:
        return {"check": check, "title": title, "status": "skipped", "detail": skipped}
    mine = [i for i in issues if i["check"] == check]
    status = "pass"
    if any(i["severity"] == "error" for i in mine):
        status = "fail"
    elif any(i["severity"] == "warning" for i in mine):
        status = "warn"
    return {"check": check, "title": title, "status": status, "detail": detail, "issues": len(mine)}


_SEVERITY_RANK = {"error": 0, "warning": 1, "info": 2}


def merge_alike(issues: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """One issue for alike findings (same ``group`` key, e.g. twenty identical deep holes): their faces
    and edges together, ``count`` and the ``plural`` message."""
    out: List[Dict[str, Any]] = []
    groups: Dict[Tuple[str, str, str], Dict[str, Any]] = {}
    for i in issues:
        key = i.pop("group", None)
        plural = i.pop("plural", None)
        if key is None:
            out.append(i)
            continue
        k = (i["check"], i["severity"], str(key))
        g = groups.get(k)
        if g is None:
            g = groups[k] = dict(i, count=1)
            g["_plural"] = plural
            out.append(g)
            continue
        g["count"] += 1
        g["faces"] = _merge_names(g["faces"], i["faces"])
        g["edges"] = _merge_names(g["edges"], i["edges"])
        if "area" in i and "area" in g:
            g["area"] = rnd(g["area"] + i["area"], 1)
    for g in groups.values():
        plural = g.pop("_plural")
        if g["count"] > 1 and plural:
            g["message"] = plural % g["count"]
        elif g["count"] == 1:
            del g["count"]
    return out


def _merge_names(a: List[str], b: List[str]) -> List[str]:
    out = list(a)
    for x in b:
        if x not in out:
            out.append(x)
    return sorted(out, key=lambda n: (n.rstrip("0123456789"), int(n[len(n.rstrip("0123456789")):] or 0)))


def limit_issues(issues: List[Dict[str, Any]], per_check: int = MAX_ISSUES_PER_CHECK) -> List[Dict[str, Any]]:
    """Alike issues merged, worst first, at most ``per_check`` per check (with a note of how many
    more there are)."""
    issues = merge_alike(issues)
    by_check: Dict[str, List[Dict[str, Any]]] = {}
    for i in issues:
        by_check.setdefault(i["check"], []).append(i)
    out: List[Dict[str, Any]] = []
    for check, lst in by_check.items():
        lst = sorted(lst, key=lambda i: (_SEVERITY_RANK[i["severity"]], i.get("rank", 0)))
        out.extend(lst[:per_check])
        if len(lst) > per_check:
            rest = lst[per_check:]
            out.append(issue(check, "info", "%d more like these (not listed)" % len(rest),
                             faces=[], more=len(rest)))
    for i in out:
        i.pop("rank", None)
    out.sort(key=lambda i: _SEVERITY_RANK[i["severity"]])
    for n, i in enumerate(out):
        i["id"] = n + 1
    return out


def report(kind: str, obj: str, label: str, process: str, params: Dict[str, Any],
           issues: List[Dict[str, Any]], checks: List[Dict[str, Any]], **extra: Any) -> Dict[str, Any]:
    """The tool result: verdict pass / warn / fail, a one-line summary, issues and checks."""
    issues = limit_issues(issues)
    counts = {s: sum(1 for i in issues if i["severity"] == s and not i.get("more")) for s in SEVERITIES}
    verdict = "pass"
    if counts["error"]:
        verdict = "fail"
    elif counts["warning"]:
        verdict = "warn"
    out: Dict[str, Any] = {
        "check": kind, "object": obj, "label": label, "process": process, "verdict": verdict,
        "summary": summary_line(kind, process, verdict, counts, checks),
        "counts": counts, "parameters": params, "issues": issues, "checks": checks,
    }
    for k, v in extra.items():
        if v is not None:
            out[k] = v
    out["note"] = DISCLAIMER
    return out


PROCESS_NAMES = {"FDM": "FDM printing", "SLA": "SLA printing", "cnc_milling": "3-axis CNC milling",
                 "sheet_metal": "sheet metal", "injection_molding": "injection moulding"}


def summary_line(kind: str, process: str, verdict: str, counts: Dict[str, int],
                 checks: Sequence[Dict[str, Any]]) -> str:
    what = PROCESS_NAMES.get(process, process)
    ran = sum(1 for c in checks if c["status"] != "skipped")
    parts = []
    if counts.get("error"):
        parts.append("%d problem%s" % (counts["error"], "" if counts["error"] == 1 else "s"))
    if counts.get("warning"):
        parts.append("%d warning%s" % (counts["warning"], "" if counts["warning"] == 1 else "s"))
    if verdict == "pass":
        return "Ready for %s: %d checks passed." % (what, ran)
    lead = "Not ready for %s" % what if verdict == "fail" else "Can be made by %s with care" % what
    return "%s: %s in %d checks." % (lead, " and ".join(parts), ran)


def format_report(rep: Dict[str, Any]) -> str:
    """The report as plain text (for the CLI and logs)."""
    lines = ["%s: %s" % (rep.get("label") or rep.get("object"), rep["summary"])]
    for i in rep.get("issues", []):
        val = ""
        if "value" in i:
            val = " [%s%s" % (_num(i["value"]), _unit(i.get("unit", "")))
            if "limit" in i:
                val += ", limit %s%s" % (_num(i["limit"]), _unit(i.get("unit", "")))
            val += "]"
        where = ", ".join(i.get("faces", []) + i.get("edges", []))
        lines.append("  %d. %s %s: %s%s%s" % (i["id"], i["severity"].upper(), i["check"], i["message"], val,
                                             " (%s)" % where if where else ""))
        if i.get("fix"):
            lines.append("     fix: %s" % i["fix"])
    for c in rep.get("checks", []):
        if c["status"] == "skipped":
            lines.append("  - %s: skipped (%s)" % (c["title"], c["detail"]))
    orient = rep.get("suggested_orientation")
    if orient and orient.get("text"):
        lines.append("  Orientation: %s" % orient["text"])
    return "\n".join(lines)


def _num(x: float) -> str:
    return ("%.3f" % x).rstrip("0").rstrip(".")


def _unit(u: str) -> str:
    return {"deg": "°", "mm": " mm", "mm2": " mm²", "mm3": " mm³", "ratio": "", "": ""}.get(u, " " + u)


# ----------------------------------------------------------------------------------------------
# shared geometry checks
# ----------------------------------------------------------------------------------------------


# the opposite wall must face within this angle of the ray (cos 20 degrees): a wall, not a wedge
WALL_ALIGNMENT = 0.94


def wall_thickness(model: Model, budget: int = 2500) -> List[Tuple[float, Vec, int, int, float]]:
    """Ray thickness at sample points: (thickness, point, face, opposite face, alignment). Alignment
    is the cosine between the ray and the opposite surface's normal: about 1 across a wall, less
    where the ray crosses into the other side of a wedge (a sharp edge)."""
    m = model.mesh
    eps = model.eps
    out: List[Tuple[float, Vec, int, int, float]] = []
    for p, n, f in model.samples(budget):
        inward = scale(n, -1.0)
        hit = m.ray(sub(p, scale(n, eps)), inward, 0.0)
        if hit is None:
            continue
        t, ti = hit
        align = dot(m.normal[ti], inward)
        if align <= 0:  # entered the part again: the start was outside
            continue
        out.append((t + eps, p, f, m.face_of[ti], align))
    return out


def walls_only(thickness: Sequence[Tuple[float, Vec, int, int, float]]) -> List[float]:
    return [x[0] for x in thickness if x[4] >= WALL_ALIGNMENT]


def thin_wall_issues(model: Model, thickness: List[Tuple[float, Vec, int, int, float]], warn_below: float,
                     error_below: float, check: str = "wall_thickness", fix: str = "") -> List[Dict[str, Any]]:
    worst: Dict[Tuple[int, int], Tuple[float, Vec]] = {}
    wedges: Dict[Tuple[int, int], Tuple[float, Vec, float]] = {}
    for t, p, f, g, align in thickness:
        if t >= warn_below:
            continue
        key = (min(f, g), max(f, g))
        if align < WALL_ALIGNMENT:
            if key not in wedges:
                wedges[key] = (t, p, align)
            continue
        if key not in worst or t < worst[key][0]:
            worst[key] = (t, p)
    out = []
    for (f, g), (t, p, align) in wedges.items():
        if (f, g) in worst:
            continue
        angle = math.degrees(math.acos(max(-1.0, min(1.0, align))))
        out.append(issue(check, "info", "Sharp %s° edge between %s and %s: it narrows below %s mm" % (
            _num(rnd(angle, 0)), face_name(f), face_name(g), _num(warn_below)), faces=[f, g], location=p,
            rank=1e9 - angle, fix="Fine if intended; round or blunt the edge if it must be strong."))
    for (f, g), (t, p) in sorted(worst.items(), key=lambda kv: kv[1][0]):
        sev = "error" if t < error_below else "warning"
        between = "%s" % face_name(f) if f == g else "%s and %s" % (face_name(f), face_name(g))
        out.append(issue(check, sev, "Wall %s mm thick between %s" % (_num(rnd(t, 2)), between)
                         if f != g else "Wall %s mm thick across %s" % (_num(rnd(t, 2)), between),
                         value=t, limit=warn_below, faces=[f, g], location=p, rank=t,
                         fix=fix or "Thicken the wall to at least %s mm." % _num(warn_below)))
    return out


def reachability(model: Model, directions: Sequence[str], budget: int = 1200) -> List[Tuple[Vec, int, List[str]]]:
    """For sample points: (point, face, the directions a straight tool or ray can reach it from)."""
    m = model.mesh
    eps = model.eps * 5
    out = []
    for p, n, f in model.samples(budget):
        dirs = []
        for name in directions:
            d = AXES[name]
            if dot(n, d) < -0.02:  # faces away from the tool
                continue
            start = add(p, scale(n, eps))
            if m.ray(start, d, eps) is None:
                dirs.append(name)
        out.append((p, f, dirs))
    return out


def greedy_cover(reach: List[Tuple[Vec, int, List[str]]], allowed: Sequence[str]) -> List[str]:
    """Few directions that together reach every reachable sample (greedy set cover)."""
    todo = [set(d for d in dirs if d in allowed) for _, _, dirs in reach]
    todo = [s for s in todo if s]
    chosen: List[str] = []
    while todo:
        best = max(allowed, key=lambda d: (sum(1 for s in todo if d in s), -allowed.index(d)))
        if not any(best in s for s in todo):
            break
        chosen.append(best)
        todo = [s for s in todo if best not in s]
    return chosen


def group_cylinders(cylinders: Sequence[Dict[str, Any]], tol: float = 1e-3) -> List[Dict[str, Any]]:
    """Merge cylindrical faces of one hole or pin (kernels split some into halves): same radius,
    same axis line, same side. Returns groups {faces, radius, axis, center, span, concave, range, length}."""
    groups: List[Dict[str, Any]] = []
    for c in cylinders:
        axis = unit(c["axis"])
        for g in groups:
            if g["concave"] != c["concave"] or abs(g["radius"] - c["radius"]) > tol * max(1.0, c["radius"]):
                continue
            if abs(abs(dot(g["axis"], axis)) - 1) > 1e-6:
                continue
            off = sub(c["center"], g["center"])
            perp = sub(off, scale(g["axis"], dot(off, g["axis"])))
            if norm(perp) > tol * max(1.0, c["radius"]):
                continue
            shift = dot(off, g["axis"])
            sgn = 1.0 if dot(g["axis"], axis) > 0 else -1.0
            a0, a1 = sorted((shift + sgn * c["range"][0], shift + sgn * c["range"][1]))
            g["range"] = [min(g["range"][0], a0), max(g["range"][1], a1)]
            g["faces"].append(c["face"])
            g["span"] = min(360.0, g["span"] + c["span"])
            break
        else:
            groups.append({"faces": [c["face"]], "radius": float(c["radius"]), "axis": axis,
                           "center": tuple(c["center"]), "span": float(c["span"]), "concave": bool(c["concave"]),
                           "range": [float(c["range"][0]), float(c["range"][1])]})
    for g in groups:
        g["length"] = g["range"][1] - g["range"][0]
        g["full"] = g["span"] >= 300.0
        mid = (g["range"][0] + g["range"][1]) / 2.0
        g["middle"] = add(g["center"], scale(g["axis"], mid))
    return groups


# ----------------------------------------------------------------------------------------------
# 3D printing
# ----------------------------------------------------------------------------------------------


ANGLE_TOLERANCE = 0.05  # degrees: a face modelled at the limit (a 45° chamfer) is within it


def overhang_angle(n: Sequence[float], u: Sequence[float]) -> float:
    """Degrees from vertical of a down-facing surface (0: a wall, 90: a ceiling); 0 if it faces up."""
    c = dot(n, u)
    if c >= 0:
        return 0.0
    return math.degrees(math.asin(min(1.0, -c)))


def bed_tolerance(model: Model) -> float:
    return max(model.size * 1e-5, 0.005)


def bridges(model: Model, u: Sequence[float], params: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Flat ceilings (horizontal, facing down, above the bed) and how they are held: a ceiling held
    from opposite sides is a bridge of ``span``; one held from one side is a cantilever."""
    m = model.mesh
    hts = m.heights(u)
    zmin = min(hts) if hts else 0.0
    tol = bed_tolerance(model)
    out = []
    for f, tris in m.faces.items():
        if model.face_type(f) not in ("Plane", ""):
            continue
        if not tris or any(dot(m.normal[t], u) > -0.9998 for t in tris):
            continue
        h = dot(m.centroid[tris[0]], u)
        if h <= zmin + tol:
            continue
        held = []
        for e in model.edges_of_face(f):
            faces = e.get("faces", [])
            if len(faces) != 2 or faces[0] == faces[1]:
                continue
            other = 1 if faces[0] == f else 0
            w = e["into"][other]
            if dot(w, u) < -0.1:  # the neighbouring face goes down from the ceiling: a wall under it
                held.append(e)
        if not held:
            out.append({"face": f, "kind": "island", "span": 0.0, "height": h - zmin, "held": []})
            continue
        pts = [p for p, _, g in model.samples() if g == f] or [m.centroid[t] for t in tris]
        far, far_d = pts[0], -1.0
        for p in pts:
            d = min(polyline_distance(p, e["points"])[0] for e in held)
            if d > far_d:
                far, far_d = p, d
        near = []
        for e in held:
            d, q = polyline_distance(far, e["points"])
            if d <= far_d * 1.6 + 1e-9 and d > 1e-9:
                near.append((unit(sub(q, far)), d))
        spans = [a[1] + b[1] for i, a in enumerate(near) for b in near[i + 1:] if dot(a[0], b[0]) < -0.5]
        kind = "bridge" if spans else "cantilever"
        span = min(spans) if spans else far_d
        out.append({"face": f, "kind": kind, "span": span, "height": h - zmin, "location": far,
                    "held": [e["index"] for e in held]})
    return out


def orientation_stats(model: Model, u: Sequence[float], params: Dict[str, Any],
                      ray_budget: int = 600) -> Dict[str, Any]:
    """Overhangs, support estimate, bed contact and size for printing with ``u`` up."""
    m = model.mesh
    hts = m.heights(u)
    zmin, zmax = (min(hts), max(hts)) if hts else (0.0, 0.0)
    tol = bed_tolerance(model)
    max_angle = float(params["max_overhang_angle"]) + ANGLE_TOLERANCE
    fdm = params.get("process") == "FDM"
    excluded: Dict[int, str] = {}
    bridge_info = bridges(model, u, params) if fdm else []
    if fdm:
        for b in bridge_info:
            if b["kind"] == "bridge" and b["span"] <= params["max_bridge"]:
                excluded[b["face"]] = "bridge"
        for g in group_cylinders(model.cylinders):
            if g["concave"] and g["full"] and abs(dot(g["axis"], u)) < 0.1 and 2 * g["radius"] <= params["max_bridge"]:
                for f in g["faces"]:
                    excluded[f] = "small horizontal hole"
    over: Dict[int, Dict[str, Any]] = {}
    bed_area = 0.0
    over_tris: List[int] = []
    for ti in range(len(m.tris)):
        a = m.area[ti]
        if a <= 0:
            continue
        n = m.normal[ti]
        ang = overhang_angle(n, u)
        if ang <= max_angle:
            continue
        a_, b_, c_ = m.tris[ti]
        if ang > 88 and max(hts[a_], hts[b_], hts[c_]) <= zmin + tol:
            bed_area += a
            continue
        f = m.face_of[ti]
        if f in excluded:
            continue
        rec = over.setdefault(f, {"face": f, "area": 0.0, "max_angle": 0.0, "low": math.inf, "at": m.centroid[ti]})
        rec["area"] += a
        if ang > rec["max_angle"]:
            rec["max_angle"] = ang
            rec["at"] = m.centroid[ti]
        rec["low"] = min(rec["low"], min(hts[a_], hts[b_], hts[c_]) - zmin)
        over_tris.append(ti)
    # support: columns down from overhanging triangles to the part below or the bed
    support = 0.0
    if over_tris:
        down = scale(u, -1.0)
        step = max(1, int(math.ceil(len(over_tris) / float(ray_budget))))
        eps = model.eps
        for k in range(0, len(over_tris), step):
            group = over_tris[k:k + step]
            proj = sum(m.area[t] * -dot(m.normal[t], u) for t in group)
            t = group[0]
            c = m.centroid[t]
            hit = m.ray(add(c, scale(down, eps)), down, eps)
            h = hit[0] if hit is not None else dot(c, u) - zmin
            support += proj * h
    islands = find_islands(model, u, hts, zmin, tol)
    return {"u": tuple(u), "height": zmax - zmin, "overhangs": over, "overhang_area": sum(r["area"] for r in over.values()),
            "support_volume": support, "bed_area": bed_area, "excluded": excluded, "bridges": bridge_info,
            "islands": islands, "zmin": zmin}


def find_islands(model: Model, u: Sequence[float], hts: Optional[List[float]] = None, zmin: Optional[float] = None,
                 tol: Optional[float] = None) -> List[Dict[str, Any]]:
    """Regions that start in mid-air: lowest points (or flat lowest areas) not on the bed and with
    nothing lower next to them."""
    pts, nbr, vfaces = model.vertex_graph()
    if not pts:
        return []
    h = [dot(p, u) for p in pts]
    zmin = min(h) if zmin is None else zmin
    tol = bed_tolerance(model) if tol is None else tol
    flat = max(tol, model.size * 1e-6)
    seen = [False] * len(pts)
    out = []
    for v in range(len(pts)):
        if seen[v] or h[v] <= zmin + tol:
            continue
        if any(h[w] < h[v] - flat for w in nbr[v]):
            continue
        # the flat region around v at the same height
        region, stack, lower = [], [v], False
        seen[v] = True
        while stack:
            x = stack.pop()
            region.append(x)
            for w in nbr[x]:
                if h[w] < h[v] - flat:
                    lower = True
                elif abs(h[w] - h[v]) <= flat and not seen[w]:
                    seen[w] = True
                    stack.append(w)
        if lower:
            continue
        # a lowest point of the material (it faces down), not the bottom of a cup (which faces up)
        m = model.mesh
        facing = sum(m.area[t] * dot(m.normal[t], u) for x in region for t in model.vertex_tris[x])
        if facing >= 0:
            continue
        faces = set()
        for x in region:
            faces |= vfaces[x]
        # faces of the region: those whose all vertices in the region (the flat ones), else all touching
        flat_faces = [f for f in faces if all(abs(dot(p, u) - h[v]) <= flat for p in model.face_points(f))]
        out.append({"faces": sorted(flat_faces or faces), "height": h[v] - zmin, "location": pts[region[0]],
                    "vertices": len(region)})
    return out


def _convex_hull(points: List[Tuple[float, float]]) -> List[Tuple[float, float]]:
    pts = sorted(set(points))
    if len(pts) <= 2:
        return pts

    def turn(o: Tuple[float, float], a: Tuple[float, float], b: Tuple[float, float]) -> float:
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])

    lower: List[Tuple[float, float]] = []
    for p in pts:
        while len(lower) >= 2 and turn(lower[-2], lower[-1], p) <= 0:
            lower.pop()
        lower.append(p)
    upper: List[Tuple[float, float]] = []
    for p in reversed(pts):
        while len(upper) >= 2 and turn(upper[-2], upper[-1], p) <= 0:
            upper.pop()
        upper.append(p)
    return lower[:-1] + upper[:-1]


def footprint(model: Model, u: Sequence[float]) -> Tuple[float, float, float]:
    """Smallest (width, depth) of the part's footprint seen along ``u`` over rotations about ``u``
    (5 degree steps), and the rotation angle."""
    a = cross(u, (0.0, 0.0, 1.0)) if abs(u[2]) < 0.9 else cross(u, (1.0, 0.0, 0.0))
    a = unit(a)
    b = cross(u, a)
    if axis_name(u):  # keep the model's own axes for the axis directions
        named = {"+Z": ((1, 0, 0), (0, 1, 0)), "-Z": ((1, 0, 0), (0, 1, 0)), "+X": ((0, 1, 0), (0, 0, 1)),
                 "-X": ((0, 1, 0), (0, 0, 1)), "+Y": ((1, 0, 0), (0, 0, 1)), "-Y": ((1, 0, 0), (0, 0, 1))}
        a, b = named[axis_name(u) or "+Z"]  # type: ignore[assignment]
    pts2 = [(dot(p, a), dot(p, b)) for p in model.vertex_graph()[0]]
    hull = _convex_hull(pts2)
    best = None
    for k in range(0, 90, 5):
        t = math.radians(k)
        c, s = math.cos(t), math.sin(t)
        xs = [x * c + y * s for x, y in hull]
        ys = [-x * s + y * c for x, y in hull]
        w, d = max(xs) - min(xs), max(ys) - min(ys)
        cand = (max(w, d), min(w, d), float(k))
        if k == 0:
            first = cand
        if best is None or w * d < best[0] * best[1] - 1e-9:
            best = cand
    return first if best is None else best  # type: ignore[return-value]


def fits(size: Tuple[float, float, float], volume: Sequence[float]) -> bool:
    """Whether a part of (long side, short side, height) fits a build volume [x, y, z]."""
    bx, by = sorted(volume[:2], reverse=True)
    return size[0] <= bx + 1e-6 and size[1] <= by + 1e-6 and size[2] <= volume[2] + 1e-6


def orientation_candidates(model: Model) -> List[Tuple[str, Vec, Optional[int]]]:
    """The six axis directions, and 'largest flat faces down' (up to three) when they differ."""
    out: List[Tuple[str, Vec, Optional[int]]] = [(n, AXES[n], None) for n in AXIS_NAMES]
    planar = [f for f in model.faces if f.get("type") == "Plane" and f.get("normal") is not None]
    planar.sort(key=lambda f: -f.get("area", 0.0))
    for f in planar[:3]:
        up = scale(unit(f["normal"]), -1.0)
        if any(dot(up, c[1]) > 0.9999 for c in out):
            continue
        out.append(("%s down" % face_name(f["index"]), up, f["index"]))
    return out


def rank_orientations(model: Model, params: Dict[str, Any]) -> List[Dict[str, Any]]:
    rows = []
    for name, u, face in orientation_candidates(model):
        st = orientation_stats(model, u, params, ray_budget=300)
        w, d, turn = footprint(model, u)
        size = (w, d, st["height"])
        rows.append({"build_direction": name, "up": rvec(u, 4), "face_down": face_name(face) if face is not None else None,
                     "overhang_area": rnd(st["overhang_area"], 1), "support_volume": rnd(st["support_volume"], 0),
                     "height": rnd(st["height"], 2), "bed_contact_area": rnd(st["bed_area"], 1),
                     "islands": len(st["islands"]), "fits": fits(size, params["build_volume"]),
                     "footprint": [rnd(w, 2), rnd(d, 2)], "rotate_about_up": turn,
                     "rotation": rotation_to_up(u)})
    small = max(model.size * 0.5, 1.0)
    rows.sort(key=lambda r: (not r["fits"], r["support_volume"] > 0 and r["bed_contact_area"] < 1e-6,
                             round(r["support_volume"] / (small ** 3) * 50) if r["support_volume"] else 0,
                             r["overhang_area"], r["islands"], -r["bed_contact_area"], r["height"]))
    return rows


def check_printability(model: Model, params: Dict[str, Any],
                       ranked: Optional[List[Dict[str, Any]]] = None) -> Tuple[List[Dict[str, Any]],
                                                                               List[Dict[str, Any]], Dict[str, Any]]:
    """Run the printing checks. Returns (issues, checks, extra report fields). ``build_direction`` is an
    axis name, 'auto' or the up direction as a vector; ``ranked`` are the orientations when the caller has
    ranked them already (:func:`rank_orientations`)."""
    process = params["process"]
    fdm = process == "FDM"
    issues: List[Dict[str, Any]] = []
    checks: List[Dict[str, Any]] = []
    extra: Dict[str, Any] = {}

    # -- solid / closed / manifold
    info = model.info
    if model.is_mesh:
        mi = info.get("mesh", {})
        if mi.get("closed") is False:
            issues.append(issue("closed", "error", "The mesh has holes: it does not enclose a volume",
                                fix="Repair the mesh (close holes) or rebuild the part as a solid."))
        if mi.get("non_manifold"):
            issues.append(issue("closed", "error", "The mesh has non-manifold edges",
                                fix="Repair the mesh: remove non-manifold edges and duplicate facets."))
        if mi.get("self_intersecting"):
            issues.append(issue("closed", "warning", "The mesh intersects itself",
                                fix="Repair the mesh, or union the overlapping parts."))
        if mi.get("flipped"):
            issues.append(issue("closed", "warning", "Some facets point inwards (inconsistent normals)",
                                fix="Harmonise the mesh normals."))
        if mi.get("components", 1) > 1:
            issues.append(issue("closed", "info", "The mesh has %d separate pieces" % mi["components"],
                                fix="Check they are meant to print as separate parts."))
        checks.append(check_status("closed", "Closed, manifold mesh", issues))
    else:
        if not info.get("solids"):
            issues.append(issue("closed", "error", "No solid: the shape does not enclose a volume",
                                fix="Make a closed solid (e.g. extrude a closed profile or thicken the surface)."))
        if info.get("open_shells"):
            issues.append(issue("closed", "error", "%d open shell(s)" % info["open_shells"],
                                fix="Close the shell; check_geometry shows the details."))
        if info.get("valid") is False:
            issues.append(issue("closed", "error", "The shape is not valid (B-rep errors)",
                                fix="Run check_geometry and rebuild the failing feature."))
        if info.get("solids", 0) > 1:
            issues.append(issue("closed", "info", "%d separate solids: they print as separate parts" % info["solids"],
                                fix="Fuse them if they are meant to be one part."))
        checks.append(check_status("closed", "Closed solid", issues))

    # -- orientation
    direction = params["build_direction"]
    if ranked is None:
        ranked = rank_orientations(model, params)
    if direction == "auto":
        best = ranked[0]
        u = tuple(best["up"])
        extra["auto_orientation"] = best["build_direction"]
    elif isinstance(direction, str):
        u = AXES[direction]
    else:
        u = unit(direction)
    st = orientation_stats(model, u, params)
    w, d, turn = footprint(model, u)
    cur_name = axis_name(u) or next((r["build_direction"] for r in ranked if tuple(r["up"]) == tuple(rvec(u, 4))),
                                    direction_text(u))
    extra["orientation"] = {"build_direction": cur_name, "up": rvec(u, 4), "height": rnd(st["height"], 2),
                            "footprint": [rnd(w, 2), rnd(d, 2)], "overhang_area": rnd(st["overhang_area"], 1),
                            "support_volume": rnd(st["support_volume"], 0), "bed_contact_area": rnd(st["bed_area"], 1)}
    best = ranked[0]
    current = next((r for r in ranked if r["build_direction"] == cur_name), None)
    reasons = []
    if current is not None and best["build_direction"] != cur_name:
        if best["fits"] and not current["fits"]:
            reasons.append("it fits the build volume")
        if best["support_volume"] < current["support_volume"] * 0.8 - 1:
            reasons.append("support about %s mm³ instead of %s mm³" % (_num(best["support_volume"]),
                                                                    _num(current["support_volume"])))
        if best["overhang_area"] < current["overhang_area"] * 0.8 - 1:
            reasons.append("overhangs %s mm² instead of %s mm²" % (_num(best["overhang_area"]),
                                                               _num(current["overhang_area"])))
        if best["islands"] < current["islands"]:
            reasons.append("nothing starts in mid-air")
    if reasons and direction != "auto":
        how = best["face_down"] and "with %s on the bed" % best["face_down"] or "with %s up" % best["build_direction"]
        text = "Print %s: %s." % (how, ", ".join(reasons))
        suggested = dict(best, text=text, better=True)
    else:
        text = "The %s orientation is as good as any of the %d tried." % (
            "chosen" if direction == "auto" else "current", len(ranked))
        suggested = dict(current or best, text=text, better=False)
    extra["suggested_orientation"] = suggested
    extra["orientations"] = ranked

    # -- build volume
    size = (w, d, st["height"])
    vol = params["build_volume"]
    if not fits(size, vol):
        pairs = [(size[0], max(vol[:2])), (size[1], min(vol[:2])), (size[2], vol[2])]
        worst = max(pairs, key=lambda p: p[0] / p[1] if p[1] > 0 else math.inf)
        issues.append(issue("build_volume", "error",
                            "The part (%s × %s × %s mm) does not fit the build volume %s × %s × %s mm" % (
                                _num(rnd(w, 1)), _num(rnd(d, 1)), _num(rnd(st["height"], 1)),
                                _num(vol[0]), _num(vol[1]), _num(vol[2])),
                            value=worst[0], limit=worst[1],
                            fix="Split the part, scale it, or print it in another orientation (see orientations)."))
    checks.append(check_status("build_volume", "Fits the build volume", issues,
                               "%s × %s × %s mm in %s × %s × %s mm" % (_num(rnd(w, 1)), _num(rnd(d, 1)),
                                                                     _num(rnd(st["height"], 1)), *[_num(x) for x in vol])))

    # -- overhangs
    max_angle = params["max_overhang_angle"]
    for f, rec in sorted(st["overhangs"].items(), key=lambda kv: -kv[1]["area"]):
        if rec["area"] < max(0.5, 1e-4 * model.mesh.total_area()):
            continue
        ceiling = rec["max_angle"] > 89
        issues.append(issue("overhang", "warning",
                            "%s overhangs %s° from vertical over %s mm²%s" % (
                                face_name(f), _num(rnd(rec["max_angle"], 1)), _num(rnd(rec["area"], 1)),
                                " (a flat ceiling)" if ceiling else ""),
                            value=rec["max_angle"], limit=max_angle, unit="deg", faces=[f], location=rec["at"],
                            area=rnd(rec["area"], 1), rank=-rec["area"],
                            fix="Add supports, chamfer the underside to %s° or less, or reorient the part." % _num(max_angle)))
    checks.append(check_status("overhang", "Overhangs (%s° from vertical)" % _num(max_angle), issues,
                               "%s mm² overhanging, about %s mm³ of support" % (_num(rnd(st["overhang_area"], 1)),
                                                                              _num(rnd(st["support_volume"], 0)))))

    # -- bridges (FDM)
    if fdm:
        n_ok = 0
        for b in st["bridges"]:
            if b["kind"] != "bridge":
                continue
            if b["span"] > params["max_bridge"]:
                issues.append(issue("bridge", "warning", "%s bridges %s mm, longer than %s mm" % (
                    face_name(b["face"]), _num(rnd(b["span"], 1)), _num(params["max_bridge"])),
                    value=b["span"], limit=params["max_bridge"], faces=[b["face"]], edges=b["held"],
                    location=b.get("location"), rank=-b["span"],
                    fix="Add a support under it, shorten the span, or add an arch or 45° chamfers."))
            else:
                n_ok += 1
        checks.append(check_status("bridge", "Bridges (up to %s mm)" % _num(params["max_bridge"]), issues,
                                   "%d short bridge(s) print without support" % n_ok if n_ok else ""))
    else:
        checks.append(check_status("bridge", "Bridges", issues, skipped="FDM only"))

    # -- islands
    for isl in st["islands"]:
        issues.append(issue("island", "warning", "Starts in mid-air %s mm above the bed%s" % (
            _num(rnd(isl["height"], 1)), " at %s" % ", ".join(face_name(f) for f in isl["faces"][:3]) if isl["faces"] else ""),
            value=isl["height"], unit="mm", faces=isl["faces"][:6], location=isl["location"], rank=-isl["height"],
            fix="Needs supports under this point; or reorient or add a chamfer so it grows from below."))
    checks.append(check_status("island", "Nothing starts in mid-air", issues))

    # -- wall thickness
    nozzle = params.get("nozzle_diameter") or 0.0
    min_wall = params["min_wall"]
    thick = wall_thickness(model)
    err_below = nozzle if fdm else min_wall / 2.0
    issues.extend(thin_wall_issues(model, thick, min_wall, err_below,
                                   fix="Thicken the wall to at least %s mm%s." % (
                                       _num(min_wall), " (two nozzle widths)" if fdm else "")))
    tmin = min(walls_only(thick), default=None)
    checks.append(check_status("wall_thickness", "Wall thickness (min %s mm)" % _num(min_wall), issues,
                               "thinnest %s mm" % _num(rnd(tmin, 2)) if tmin is not None else "",
                               skipped="" if thick else "no wall could be measured (open shape)"))

    # -- small holes and pins
    if model.is_mesh:
        checks.append(check_status("small_feature", "Small holes and pins", issues,
                                   skipped="meshes have no cylinder faces to measure"))
    else:
        mf = params["min_feature"]
        for g in group_cylinders(model.cylinders):
            if not g["full"]:
                continue
            dia = 2 * g["radius"]
            if dia >= mf:
                continue
            what = "Hole" if g["concave"] else "Pin"
            issues.append(issue("small_feature", "warning", "%s ⌀%s mm is smaller than %s mm" % (
                what, _num(rnd(dia, 2)), _num(mf)), value=dia, limit=mf, faces=g["faces"], location=g["middle"],
                group="%s %.3f" % (what, dia), plural="%%d %ss ⌀%s mm are smaller than %s mm" % (
                    what.lower(), _num(rnd(dia, 2)), _num(mf)),
                rank=dia, fix=("Make it at least ⌀%s mm, or print it undersize and drill it out." % _num(mf)
                               if g["concave"] else "Make it at least ⌀%s mm, or use a metal pin." % _num(mf))))
        checks.append(check_status("small_feature", "Small holes and pins (min ⌀%s mm)" % _num(mf), issues))

    # -- trapped volumes
    voids = info.get("voids") or []
    for v in voids:
        if process == "SLA":
            issues.append(issue("trapped_volume", "error",
                                "Enclosed cavity of %s mm³: resin is trapped inside" % _num(rnd(v["volume"], 1)),
                                value=v["volume"], unit="mm3", faces=v.get("faces", []),
                                fix="Add two drain holes (⌀3.5 mm or more) into the cavity, or make it solid."))
        else:
            issues.append(issue("trapped_volume", "info",
                                "Enclosed cavity of %s mm³ (prints as a closed void; its roof may need bridging)" %
                                _num(rnd(v["volume"], 1)), value=v["volume"], unit="mm3", faces=v.get("faces", [])))
    if model.is_mesh:
        checks.append(check_status("trapped_volume", "No trapped volumes", issues,
                                   skipped="not detected in meshes"))
    else:
        checks.append(check_status("trapped_volume", "No trapped volumes", issues))
    return issues, checks, extra


# ----------------------------------------------------------------------------------------------
# machining, sheet metal, moulding
# ----------------------------------------------------------------------------------------------


def _face_reach(reach: List[Tuple[Vec, int, List[str]]]) -> Dict[int, Dict[str, float]]:
    """Per face: the share of its samples each direction reaches."""
    count: Dict[int, int] = {}
    hits: Dict[int, Dict[str, int]] = {}
    for _, f, dirs in reach:
        count[f] = count.get(f, 0) + 1
        h = hits.setdefault(f, {})
        for d in dirs:
            h[d] = h.get(d, 0) + 1
    return {f: {d: n / float(count[f]) for d, n in hits.get(f, {}).items()} for f in count}


def _reachable(face_reach: Dict[int, Dict[str, float]], f: int, d: str) -> bool:
    return face_reach.get(f, {}).get(d, 0.0) >= 0.5


def undercut_issues(model: Model, reach: List[Tuple[Vec, int, List[str]]], allowed: Sequence[str],
                    process: str) -> Tuple[List[Dict[str, Any]], List[str]]:
    """Faces with points no allowed direction reaches. Returns (issues, setups needed). In milling the
    faces of the raw stock block (see Model.stock_faces) need no setup of their own."""
    if process == "cnc_milling":
        stock = model.stock_faces()
        reach = [r for r in reach if r[1] not in stock]
    issues = []
    per_face: Dict[int, Dict[str, Any]] = {}
    for p, f, dirs in reach:
        rec = per_face.setdefault(f, {"n": 0, "none": 0, "other": 0, "at": None, "other_dirs": set()})
        rec["n"] += 1
        ok = [d for d in dirs if d in allowed]
        if ok:
            continue
        if dirs:
            rec["other"] += 1
            rec["other_dirs"].update(dirs)
            rec["at"] = rec["at"] or p
        else:
            rec["none"] += 1
            rec["at"] = p
    m = model.mesh
    for f, rec in per_face.items():
        share = (rec["none"] + rec["other"]) / float(rec["n"])
        if share < 0.05:
            continue
        area = m.total_area([f])
        if rec["none"]:
            if process == "injection_molding":
                msg = "%s is an undercut: the mould cannot open along %s" % (face_name(f), "/".join(allowed))
                fix = "Remove the undercut, or plan a side action or a hand-loaded insert."
            else:
                msg = "%s cannot be reached by a straight tool from any side (undercut)" % face_name(f)
                fix = "Redesign so every face can be seen from one of the axis directions, or plan 5-axis or a T-slot/lollipop cutter."
            plural = ("%d faces are undercuts: the mould cannot open along " + "/".join(allowed)
                      if process == "injection_molding" else
                      "%d faces cannot be reached by a straight tool from any side (undercuts)")
            issues.append(issue("undercut", "error" if process != "injection_molding" else "warning", msg,
                                faces=[f], location=rec["at"], area=rnd(area * share, 1), rank=-area * share, fix=fix,
                                group="none", plural=plural))
        else:
            dirs = sorted(rec["other_dirs"], key=AXIS_NAMES.index)
            issues.append(issue("undercut", "warning", "%s can only be reached from %s, not from %s" % (
                face_name(f), " or ".join(dirs), ", ".join(allowed)), faces=[f], location=rec["at"],
                group=" ".join(dirs), plural="%%d faces can only be reached from %s, not from %s" % (
                    " or ".join(dirs), ", ".join(allowed)),
                rank=-area * share, fix="Add a setup from %s, or move the feature to a reachable side." % dirs[0]))
    needed = greedy_cover(reach, list(allowed) + [d for d in AXIS_NAMES if d not in allowed])
    return issues, needed


def check_milling(model: Model, params: Dict[str, Any]) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]],
                                                                  Dict[str, Any]]:
    from . import standards

    tool_d = float(params["tool_diameter"])
    tool_r = tool_d / 2.0
    allowed = list(params["setups"])
    issues: List[Dict[str, Any]] = []
    checks: List[Dict[str, Any]] = []
    extra: Dict[str, Any] = {}

    reach = reachability(model, AXIS_NAMES)
    fr = _face_reach(reach)
    found, needed = undercut_issues(model, reach, allowed, "cnc_milling")
    issues.extend(found)
    extra["setups_needed"] = needed
    checks.append(check_status("undercut", "Every face reachable from %s" % ", ".join(allowed), issues,
                               "needs %d setup(s): %s" % (len(needed), ", ".join(needed)) if needed else ""))

    groups = group_cylinders(model.cylinders)
    # -- internal corners: concave edges along a tool axis, and corner fillets smaller than the tool
    for e in model.edges:
        if not e.get("line") or e.get("concave") is not True or len(e.get("faces", [])) != 2:
            continue
        fa, fb = e["faces"]
        na, nb = e["normals"]
        cut_by = None
        floor_by = None
        for dname in allowed:
            dv = AXES[dname]
            both = _reachable(fr, fa, dname) and _reachable(fr, fb, dname)
            if not both:
                continue
            if abs(dot(e["direction"], dv)) > 0.999 and abs(dot(na, dv)) < 0.02 and abs(dot(nb, dv)) < 0.02:
                cut_by = cut_by or dname
            elif abs(dot(e["direction"], dv)) < 0.02 and (dot(na, dv) > 0.999 or dot(nb, dv) > 0.999):
                floor_by = floor_by or dname
        if cut_by is None:
            continue
        sev = "warning" if floor_by else "error"
        fix = "Round the corner with a radius of at least %s mm (a little more than the tool radius)." % _num(
            rnd(tool_r * 1.1, 2))
        if floor_by:
            fix += " Or machine it from %s in a separate setup." % floor_by
        issues.append(issue("internal_corner", sev, "Sharp internal corner along %s: an end mill from %s leaves a "
                            "radius of %s mm" % (edge_name(e["index"]), cut_by, _num(tool_r)),
                            group="sharp %s %s" % (cut_by, floor_by),
                            plural="%%d sharp internal corners: an end mill from %s leaves a radius of %s mm" % (
                                cut_by, _num(tool_r)),
                            value=0.0, limit=tool_r, faces=[fa, fb], edges=[e["index"]], location=e.get("mid"),
                            rank=-e.get("length", 0.0), fix=fix))
    for g in groups:
        if not g["concave"] or g["full"]:
            continue
        along = [dname for dname in allowed if abs(dot(g["axis"], AXES[dname])) > 0.999
                 and all(_reachable(fr, f, dname) for f in g["faces"])]
        if not along or g["radius"] >= tool_r - 1e-6:
            continue
        issues.append(issue("internal_corner", "error", "Internal corner radius %s mm is smaller than the tool "
                            "radius %s mm (needs a ⌀%s mm tool or smaller)" % (
                                _num(rnd(g["radius"], 3)), _num(tool_r), _num(rnd(2 * g["radius"], 2))),
                            group="%.4f" % g["radius"],
                            plural="%%d internal corners have a %s mm radius, smaller than the tool radius %s mm "
                                   "(needs a ⌀%s mm tool or smaller)" % (
                                       _num(rnd(g["radius"], 3)), _num(tool_r), _num(rnd(2 * g["radius"], 2))),
                            value=g["radius"], limit=tool_r, faces=g["faces"], location=g["middle"], rank=g["radius"],
                            fix="Increase the radius to at least %s mm, or allow a smaller tool." % _num(rnd(tool_r * 1.1, 2))))
    checks.append(check_status("internal_corner", "Internal corners fit a ⌀%s mm tool" % _num(tool_d), issues))

    # -- holes: depth / diameter, standard drill sizes
    ratio = float(params["max_depth_ratio"])
    n_holes = 0
    for g in groups:
        if not (g["concave"] and g["full"]):
            continue
        n_holes += 1
        dia = 2 * g["radius"]
        if g["length"] > ratio * dia + 1e-6:
            text = "⌀%s mm %%s %s mm deep (%s × the diameter)" % (
                _num(rnd(dia, 2)), _num(rnd(g["length"], 1)), _num(rnd(g["length"] / dia, 1)))
            issues.append(issue("deep_feature", "warning", "Hole " + text % "is",
                group="hole %.3f %.2f" % (dia, g["length"]), plural="%d holes " + (text % "are").replace("%", "%%"),
                value=g["length"] / dia, limit=ratio, unit="ratio", faces=g["faces"], location=g["middle"],
                rank=-g["length"] / dia, fix="Make it shallower or wider, or plan peck drilling / a gun drill."))
        match = standards.standard_hole(dia)
        if match is None and dia <= standards.MAX_DRILL:
            near = standards.nearest_drills(dia)
            issues.append(issue("hole_size", "warning", "Hole ⌀%s mm is not a standard drill size" % _num(rnd(dia, 3)),
                                group="%.3f" % dia, plural="%%d holes ⌀%s mm are not a standard drill size" % _num(rnd(dia, 3)),
                                value=dia, unit="mm", faces=g["faces"], location=g["middle"],
                                rank=-abs(dia - near[0]) if near else 0,
                                fix="Use a standard size: %s mm (or a screw size through the hole tool)." %
                                " or ".join(_num(x) for x in near)))
    checks.append(check_status("hole_size", "Standard drill sizes", issues, "%d hole(s)" % n_holes))

    # -- pockets: depth / width and width against the tool
    for p in pockets(model, fr, allowed):
        if p["width"] < tool_d - 1e-6:
            issues.append(issue("deep_feature", "error", "Pocket at %s is %s mm wide, narrower than the ⌀%s mm tool" % (
                face_name(p["floor"]), _num(rnd(p["width"], 2)), _num(tool_d)), value=p["width"], limit=tool_d,
                faces=[p["floor"]] + p["walls"], location=p["location"], rank=p["width"],
                fix="Widen the pocket to at least %s mm, or allow a smaller tool." % _num(tool_d)))
        elif p["depth"] > ratio * p["width"] + 1e-6:
            issues.append(issue("deep_feature", "warning", "Pocket at %s is %s mm deep and %s mm wide (%s ×)" % (
                face_name(p["floor"]), _num(rnd(p["depth"], 1)), _num(rnd(p["width"], 1)),
                _num(rnd(p["depth"] / p["width"], 1))), value=p["depth"] / p["width"], limit=ratio, unit="ratio",
                faces=[p["floor"]] + p["walls"], location=p["location"], rank=-p["depth"] / p["width"],
                fix="Make it shallower or wider; deep narrow pockets need long tools that chatter."))
    checks.append(check_status("deep_feature", "Pocket and hole depth (up to %s × width)" % _num(ratio), issues))

    # -- thin walls
    min_wall = float(params["min_wall"])
    thick = wall_thickness(model)
    issues.extend(thin_wall_issues(model, thick, min_wall, min_wall / 2.0,
                                   fix="Thicken the wall to at least %s mm; thin walls vibrate and bend under the cutter." %
                                   _num(min_wall)))
    tmin = min(walls_only(thick), default=None)
    checks.append(check_status("wall_thickness", "Wall thickness (min %s mm)" % _num(min_wall), issues,
                               "thinnest %s mm" % _num(rnd(tmin, 2)) if tmin is not None else ""))
    return issues, checks, extra


def pockets(model: Model, fr: Dict[int, Dict[str, float]], allowed: Sequence[str]) -> List[Dict[str, Any]]:
    """Floors (flat faces facing a tool direction) walled in on most of their boundary: depth to the
    top of the walls, width across the floor between opposite walls. The floors of drilled holes
    (walled only by a hole's cylinder) are left to the hole checks."""
    m = model.mesh
    holes = set(f for g in group_cylinders(model.cylinders) if g["concave"] and g["full"] for f in g["faces"])
    out = []
    for f in model.faces:
        if f.get("type") != "Plane" or f.get("normal") is None:
            continue
        fi = f["index"]
        n = unit(f["normal"])
        dname = axis_name(n, 1e-4)
        if dname is None or dname not in allowed or not _reachable(fr, fi, dname):
            continue
        edges = model.edges_of_face(fi)
        boundary = sum(e.get("length", 0.0) for e in edges)
        walls_e = []
        walls = set()
        for e in edges:
            if e.get("concave") is not True or len(e.get("faces", [])) != 2:
                continue
            other = 1 if e["faces"][0] == fi else 0
            if dot(e["into"][other], n) > 0.5:
                walls_e.append(e)
                walls.add(e["faces"][other])
        wall_len = sum(e.get("length", 0.0) for e in walls_e)
        if not walls_e or boundary <= 0 or wall_len < 0.5 * boundary or walls <= holes:
            continue
        floor_h = dot(m.centroid[m.faces[fi][0]], n) if m.faces.get(fi) else 0.0
        top = max((dot(p, n) for w in walls for p in model.face_points(w)), default=floor_h)
        depth = top - floor_h
        pts = [p for p, _, g in model.samples() if g == fi] or [m.centroid[t] for t in m.faces.get(fi, [])]
        far, far_d = None, -1.0
        for p in pts:
            d = min(polyline_distance(p, e["points"])[0] for e in walls_e)
            if d > far_d:
                far, far_d = p, d
        if far is None or depth <= 1e-6:
            continue
        # across the pocket: to the nearest wall, and on in the opposite direction to the next one
        q = min((polyline_distance(far, e["points"]) for e in walls_e), key=lambda x: x[0])[1]
        width = 2 * far_d
        away = unit(sub(far, q))
        if norm(away) > 0:
            lift = add(far, scale(n, min(depth / 2.0, model.eps * 50)))
            hit = m.ray(lift, away, model.eps)
            if hit is not None and hit[0] < 4 * far_d + model.eps:
                width = far_d + hit[0]
        out.append({"floor": fi, "walls": sorted(walls), "depth": depth, "width": width, "location": far,
                    "direction": dname})
    return out


def check_molding(model: Model, params: Dict[str, Any]) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]],
                                                                  Dict[str, Any]]:
    pull = params["pull_direction"]
    d = AXES[pull]
    opp = "-" + pull[1] if pull[0] == "+" else "+" + pull[1]
    min_draft = float(params["min_draft"])
    m = model.mesh
    issues: List[Dict[str, Any]] = []
    checks: List[Dict[str, Any]] = []
    s = math.sin(math.radians(min_draft))
    for f, tris in sorted(m.faces.items()):
        low = [t for t in tris if abs(dot(m.normal[t], d)) < s - 1e-9]
        area = sum(m.area[t] for t in low)
        total = sum(m.area[t] for t in tris)
        if not low or area < max(1.0, 0.02 * total):
            continue
        worst = min(math.degrees(math.asin(min(1.0, abs(dot(m.normal[t], d))))) for t in low)
        t0 = min(low, key=lambda t: abs(dot(m.normal[t], d)))
        issues.append(issue("draft", "warning", "%s has %s° draft against the pull direction %s (needs %s°)" % (
            face_name(f), _num(rnd(worst, 2)), pull, _num(min_draft)), value=worst, limit=min_draft, unit="deg",
            group="%.2f" % worst, plural="%%d faces have %s° draft against the pull direction %s (needs %s°)" % (
                _num(rnd(worst, 2)), pull, _num(min_draft)),
            faces=[f], location=m.centroid[t0], area=rnd(area, 1), rank=-area,
            fix="Taper the face by at least %s° so the part releases from the mould." % _num(min_draft)))
    checks.append(check_status("draft", "Draft at least %s° along %s" % (_num(min_draft), pull), issues))
    reach = reachability(model, [pull, opp])
    found, _ = undercut_issues(model, reach, [pull, opp], "injection_molding")
    issues.extend(found)
    checks.append(check_status("undercut", "No undercuts for a two-part mould", issues))
    min_wall = float(params["min_wall"])
    thick = wall_thickness(model)
    issues.extend(thin_wall_issues(model, thick, min_wall, min_wall / 2.0,
                                   fix="Thicken the wall to at least %s mm so the plastic fills it." % _num(min_wall)))
    values = sorted(walls_only(thick))
    detail = ""
    if values:
        typical = values[len(values) // 2]
        detail = "thinnest %s mm, typical %s mm" % (_num(rnd(values[0], 2)), _num(rnd(typical, 2)))
        thickest = values[int(len(values) * 0.95)]
        if typical > 0 and thickest > 2.5 * typical:
            issues.append(issue("wall_thickness", "warning", "Walls vary from about %s to %s mm: thick sections sink "
                                "and warp" % (_num(rnd(typical, 1)), _num(rnd(thickest, 1))), value=thickest / typical,
                                limit=2.5, unit="ratio",
                                fix="Core out thick sections to keep the wall thickness even."))
    checks.append(check_status("wall_thickness", "Wall thickness (min %s mm, even)" % _num(min_wall), issues, detail))
    return issues, checks, {}


def check_sheet_metal(model: Model, params: Dict[str, Any], distance=None) -> Tuple[List[Dict[str, Any]],
                                                                                    List[Dict[str, Any]],
                                                                                    Dict[str, Any]]:
    """``distance(face_a, face_b)`` gives the distance between two faces (from FreeCAD)."""
    issues: List[Dict[str, Any]] = []
    checks: List[Dict[str, Any]] = []
    thick = wall_thickness(model)
    t = params.get("sheet_thickness")
    if not t:
        t = sheet_thickness(thick)
    extra: Dict[str, Any] = {"sheet_thickness": rnd(t, 3) if t else None}
    if not t:
        checks.append(check_status("sheet", "Uniform sheet", issues, skipped="no thickness could be measured"))
        return issues, checks, extra
    walls = walls_only(thick)
    share = sum(1 for x in walls if abs(x - t) <= max(0.05 * t, 0.02)) / float(len(walls) or 1)
    if share < 0.6:
        issues.append(issue("sheet", "warning", "Only %d%% of the surface is %s mm from the opposite side: this does "
                            "not look like a sheet of one thickness" % (int(share * 100), _num(rnd(t, 2))),
                            value=share * 100, limit=60, unit="%",
                            fix="Model it with a uniform thickness (for example with the Sheet Metal workbench)."))
    checks.append(check_status("sheet", "Uniform sheet (%s mm)" % _num(rnd(t, 2)), issues))
    groups = group_cylinders(model.cylinders)
    ratio = float(params["min_bend_radius_ratio"])
    bends = []
    for g in groups:
        if g["full"] or not g["concave"]:
            continue
        outer = [h for h in groups if not h["concave"] and not h["full"] and abs(abs(dot(h["axis"], g["axis"])) - 1) < 1e-6
                 and abs(h["radius"] - g["radius"] - t) <= max(0.1 * t, 0.02)]
        if not outer:
            continue
        bends.append(g)
        if g["radius"] < ratio * t - 1e-6:
            issues.append(issue("bend_radius", "warning", "Bend inner radius %s mm is less than %s × the %s mm sheet" % (
                _num(rnd(g["radius"], 2)), _num(ratio), _num(rnd(t, 2))), value=g["radius"], limit=ratio * t,
                faces=g["faces"] + outer[0]["faces"], location=g["middle"], rank=g["radius"],
                fix="Use an inner bend radius of at least %s mm." % _num(rnd(ratio * t, 2))))
    checks.append(check_status("bend_radius", "Bend radius at least %s × thickness" % _num(ratio), issues,
                               "%d bend(s)" % len(bends)))
    bend_faces = set(f for g in bends for f in g["faces"])
    holes = [g for g in groups if g["concave"] and g["full"] and abs(g["length"] - t) <= max(0.1 * t, 0.05)]
    for h in holes:
        dia = 2 * h["radius"]
        if dia < t - 1e-6:
            issues.append(issue("hole_size", "warning", "Hole ⌀%s mm is smaller than the sheet thickness %s mm" % (
                _num(rnd(dia, 2)), _num(rnd(t, 2))), value=dia, limit=t, faces=h["faces"], location=h["middle"],
                fix="Make punched holes at least as large as the sheet is thick, or drill them."))
        if distance is None:
            continue
        own = set(h["faces"])
        near = set()
        for e in model.edges:
            fs = e.get("faces", [])
            if own & set(fs):
                near |= set(fs)
        best = None
        for f in model.faces:
            fi = f["index"]
            if fi in near:
                continue
            dist = distance(h["faces"], fi)
            if dist is None:
                continue
            if best is None or dist < best[0]:
                best = (dist, fi)
        if best is None:
            continue
        dist, fi = best
        if fi in bend_faces:
            g = next(g for g in bends if fi in g["faces"])
            lim = 2.5 * t + g["radius"]
            what = "bend"
        else:
            lim = 2.0 * t
            what = "edge" if not any(fi in o["faces"] for o in holes) else "next hole"
        if dist < lim - 1e-6:
            issues.append(issue("hole_edge_distance", "warning", "Hole ⌀%s mm is %s mm from the %s (%s)" % (
                _num(rnd(dia, 2)), _num(rnd(dist, 2)), what, face_name(fi)), value=dist, limit=lim,
                faces=h["faces"] + [fi], location=h["middle"], rank=dist,
                fix="Move the hole to at least %s mm from the %s, or it will tear or distort." % (_num(rnd(lim, 2)), what)))
    checks.append(check_status("hole_edge_distance", "Hole distances (2 × t from edges, 2.5 × t + R from bends)", issues,
                               "%d hole(s)" % len(holes)))
    return issues, checks, extra


def sheet_thickness(thick: Sequence[Tuple[float, Vec, int, int, float]]) -> Optional[float]:
    """The most common wall thickness (a sheet's thickness), from ray samples."""
    values = sorted(walls_only(thick))
    if not values:
        return None
    best, best_n = None, 0
    j = 0
    for i, v in enumerate(values):
        while values[j] < v - max(0.02 * v, 0.01):
            j += 1
        # samples within the window [v - tol, v]
        n = i - j + 1
        if n > best_n:
            best_n, best = n, v
    if best is None:
        return None
    near = [v for v in values if abs(v - best) <= max(0.02 * best, 0.01)]
    return sum(near) / len(near)
