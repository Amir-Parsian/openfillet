"""Stress analysis of several parts: analyze_assembly_stress.

``analyze_stress`` takes one solid and one material. This tool takes several solids, each with its own
material, and joins them where their faces touch: *bonded* (glued or welded: no sliding, no
separation) by default, or in *contact* (free to separate and to slide, with optional friction) for
the pairs named. Each part is exported as BREP and meshed on its own by Gmsh, exactly as
``analyze_stress`` does it, so every part keeps FreeCAD's face numbers; the meshes are then joined in
one CalculiX model. Everything between the programs lives in :mod:`openfillet.tools.fem_assembly`
without FreeCAD; this module reads the parts, finds the touching faces with FreeCAD's geometry
(:func:`touching_faces`) and runs the programs.

The model is not changed and the result is not stored on an object (it belongs to no single one); the
run is kept as a simulation study, like the runs of the other analyses (studies.py).
See docs/fem-assembly.md.
"""

from __future__ import annotations

import os
import shutil
import tempfile
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from . import fem
from . import fem_assembly as fa
from . import fem_tools
from .fc import FreeCADContext, document_shape, is_link
from .registry import ToolError, ToolOutput, ToolRegistry, array, boolean, enum, num, object_schema, string, vec3

DEFAULT_TOLERANCE = 0.01  # mm: faces closer than this touch
MAX_TOLERANCE = 1.0
MAX_PARTS = 20
SAMPLES = 24  # touching faces: sample points per direction on the smaller face
FINE_SAMPLES = 96  # ... when the coarse grid finds nothing although the faces meet face to face
OPPOSED = -0.9999  # touching faces look at each other: their normals' dot product is below this (0.8 degrees)
MIN_OVERLAP = 1.0e-4  # touching area as a share of the smaller face below which the faces only meet at an edge
SEARCH_TIME_LIMIT = 120  # seconds for finding the touching faces
CONTACT_TIME_FACTOR = 3.0  # a contact step iterates: it may take this many times the linear solve's time limit


# ----------------------------------------------------------------------
# reading the parts
# ----------------------------------------------------------------------

@dataclass
class Item:
    """One solid to analyse: ``obj`` holds its material, ``shape`` is in document coordinates (with
    the object's own face numbers)."""

    name: str
    label: str
    obj: Any
    shape: Any
    aliases: List[str] = field(default_factory=list)


def _solid(label: str, shape: Any) -> Any:
    if shape is None or shape.isNull() or not shape.Solids:
        raise ToolError("%s is not a solid (check_geometry shows why); stress analysis needs closed solids" % label)
    if len(shape.Solids) > 1:
        raise ToolError("%s has %d separate solids. Give each solid as its own object (or fuse them into one "
                        "with a boolean union): the tool joins objects, not the solids inside one"
                        % (label, len(shape.Solids)))
    return shape


def read_parts(ctx: FreeCADContext, refs: Sequence[str]) -> Tuple[List[Item], List[str]]:
    """The solids named by ``refs`` (objects, or assemblies standing for all their solid parts), and the
    labels of assembly parts skipped because they are not solids."""
    from . import assembly_api as api
    from .assembly_tools import leaf_shape, target_of, walk

    items: List[Item] = []
    skipped: List[str] = []
    seen: Set[str] = set()

    def add(name: str, label: str, obj: Any, shape: Any) -> None:
        if name in seen:
            return
        seen.add(name)
        source = target_of(obj)
        aliases = sorted({source.Name, source.Label, obj.Name, obj.Label} - {name, label})
        items.append(Item(name, label, obj, shape, aliases))

    for ref in refs:
        obj = ctx.get(ref)
        container = obj if api.is_container(obj) or (is_link(obj) and api.is_container(target_of(obj))) else None
        if container is not None:
            for leaf, path, _quantity in walk(target_of(container)):
                try:
                    shape = leaf_shape(container, path)
                except Exception:
                    shape = None
                if shape is None or shape.isNull() or not shape.Solids:
                    skipped.append(leaf.Label)
                    continue
                name = leaf.Name if path.count(".") == 1 else path.rstrip(".")
                add(name, leaf.Label, leaf, _solid(leaf.Label, shape))
            continue
        if obj.TypeId.startswith("Mesh::"):
            raise ToolError("%s is a mesh; stress analysis needs solids. Convert it with mesh_to_solid first"
                            % obj.Label)
        try:
            shape = document_shape(obj)
        except Exception:
            shape = None
        add(obj.Name, obj.Label, obj, _solid(obj.Label, shape))
    return items, skipped


def find_part(items: Sequence[Item], ref: Any, where: str) -> int:
    """The index of the part ``ref`` names (its name, its label, or the object it is a link to)."""
    text = str(ref or "").strip()
    if not text:
        raise ToolError("%s: name the object (one of %s)" % (where, ", ".join(i.name for i in items)))
    for exact in (True, False):
        for key in ("name", "label", "aliases"):
            found = []
            for k, item in enumerate(items):
                names = item.aliases if key == "aliases" else [getattr(item, key)]
                if any(n == text if exact else n.lower() == text.lower() for n in names):
                    found.append(k)
            if len(found) == 1:
                return found[0]
            if len(found) > 1:
                raise ToolError("%s: %r stands for several of the analysed parts (%s); use the part's own name"
                                % (where, text, ", ".join(items[k].name for k in found)))
    raise ToolError("%s: %r is not one of the analysed objects (%s). Add it to objects, or use one of those"
                    % (where, text, ", ".join("%s (%s)" % (i.name, i.label) if i.label != i.name else i.name
                                              for i in items)))


# ----------------------------------------------------------------------
# touching faces
# ----------------------------------------------------------------------

def _gap(a: Any, b: Any) -> float:
    """Largest separation between two bounding boxes along any axis (<= 0 when they overlap)."""
    return max(a.XMin - b.XMax, b.XMin - a.XMax, a.YMin - b.YMax, b.YMin - a.YMax, a.ZMin - b.ZMax, b.ZMin - a.ZMax)


def _sampled_overlap(small: Any, large: Any, tolerance: float, samples: int, box: Any) -> float:
    """The area of face ``small`` that lies on face ``large``: a grid over ``small``'s parameter range,
    each point inside the face (and inside ``box``, where the two faces can meet) counted with its patch
    of area when it is within ``tolerance`` of ``large``'s surface, inside ``large``, and the two faces
    look at each other there."""
    u0, u1, v0, v1 = small.ParameterRange
    du, dv = (u1 - u0) / samples, (v1 - v0) / samples
    surface = large.Surface
    area = 0.0
    for i in range(samples):
        u = u0 + (i + 0.5) * du
        for j in range(samples):
            v = v0 + (j + 0.5) * dv
            try:
                p = small.valueAt(u, v)
                if not box.isInside(p) or not small.isPartOfDomain(u, v):
                    continue
                ub, vb = surface.parameter(p)
                if surface.value(ub, vb).distanceToPoint(p) > tolerance or not large.isPartOfDomain(ub, vb):
                    continue
                if small.normalAt(u, v).dot(large.normalAt(ub, vb)) > OPPOSED:
                    continue
                d1u, d1v = small.derivative1At(u, v)
                area += d1u.cross(d1v).Length * du * dv
            except Exception:
                continue  # no projection, or a singular point of the surface
    return area


def face_overlap(face_a: Any, face_b: Any, tolerance: float) -> float:
    """The area (mm^2) over which two faces of different solids touch: 0 when they are apart, meet only
    at an edge or a point, or do not look at each other."""
    box_a, box_b = face_a.BoundBox, face_b.BoundBox
    # where the two can meet: a region with no width is an edge or a point
    spans = sorted((min(box_a.XMax, box_b.XMax) - max(box_a.XMin, box_b.XMin),
                    min(box_a.YMax, box_b.YMax) - max(box_a.YMin, box_b.YMin),
                    min(box_a.ZMax, box_b.ZMax) - max(box_a.ZMin, box_b.ZMin)))
    if spans[1] <= tolerance:
        return 0.0
    try:
        distance, points, _info = face_a.distToShape(face_b)
    except Exception:
        return 0.0
    if distance > tolerance:
        return 0.0
    # where two faces touch over an area they look at each other, also at their closest points (the side of
    # one box and the top of the one below it share an edge, and do not)
    opposed = False
    for p, q in points[:4]:
        try:
            na = face_a.normalAt(*face_a.Surface.parameter(p))
            nb = face_b.normalAt(*face_b.Surface.parameter(q))
            opposed = opposed or na.dot(nb) <= OPPOSED
        except Exception:
            opposed = True  # no normal there (the tip of a cone): measure
    if not opposed:
        return 0.0
    small, large = (face_a, face_b) if face_a.Area <= face_b.Area else (face_b, face_a)
    least = MIN_OVERLAP * small.Area
    try:  # exact, where the faces lie in each other (the usual case) and the boolean operation works
        common = face_a.common(face_b)
        exact = float(common.Area) if common.Faces else 0.0
        if exact > least:
            return exact
    except Exception:
        pass
    box = box_a.intersected(box_b) if box_a.intersect(box_b) else box_a.united(box_b)
    box.enlarge(2.0 * tolerance)
    area = _sampled_overlap(small, large, tolerance, SAMPLES, box)
    if area <= 0:
        area = _sampled_overlap(small, large, tolerance, FINE_SAMPLES, box)  # a narrow strip between grid points
    return area if area > least else 0.0


def touching_faces(shape_a: Any, shape_b: Any, tolerance: float,
                   deadline: Optional[float] = None) -> List[Tuple[int, int, float]]:
    """The pairs of faces at which two solids touch: (face number of a, face number of b, area in mm^2).
    Bounding boxes sort out most pairs before any geometry is measured. Past ``deadline``
    (time.monotonic()) the search stops with an error."""
    out: List[Tuple[int, int, float]] = []
    box_a, box_b = shape_a.BoundBox, shape_b.BoundBox
    if _gap(box_a, box_b) > tolerance:
        return out
    near_b = [(j, f, f.BoundBox) for j, f in enumerate(shape_b.Faces, 1) if _gap(f.BoundBox, box_a) <= tolerance]
    for i, face in enumerate(shape_a.Faces, 1):
        box = face.BoundBox
        if _gap(box, box_b) > tolerance:
            continue
        for j, other, other_box in near_b:
            if _gap(box, other_box) > tolerance:
                continue
            if deadline is not None and time.monotonic() > deadline:
                raise ToolError("finding the faces at which the parts touch took longer than %d s (parts with very "
                                "many faces). Analyse fewer parts at a time, or simplify them" % SEARCH_TIME_LIMIT)
            area = face_overlap(face, other, tolerance)
            if area > 0:
                out.append((i, j, area))
    return out


def overlap_hint(items: Sequence[Item], loose: Sequence[int]) -> str:
    """Why a part that looks connected is not: it runs into another part instead of touching it."""
    for i in loose:
        for j, other in enumerate(items):
            if j == i or _gap(items[i].shape.BoundBox, other.shape.BoundBox) > 0:
                continue
            try:
                volume = float(items[i].shape.common(other.shape).Volume)
            except Exception:
                continue
            if volume > 1e-6 * min(abs(float(items[i].shape.Volume)), abs(float(other.shape.Volume))):
                return ("Note that %s and %s overlap (they share %.3g mm^3): parts have to touch without running "
                        "into each other. Move one of them, or cut one from the other (check_interference lists "
                        "overlaps)" % (items[i].label, other.label, volume))
    return ""


# ----------------------------------------------------------------------
# inputs
# ----------------------------------------------------------------------

def _named(exc: ToolError, label: str, old: str = "", new: str = "") -> ToolError:
    text = str(exc)
    if old:
        text = text.replace(old, new)
    return ToolError("%s: %s" % (label, text))


def parse_materials(ctx: FreeCADContext, items: Sequence[Item], a: Dict[str, Any]) -> List[Tuple[Any, Dict[str, Any]]]:
    """Each part's material (assigned, or overridden for this analysis) and how it was found."""
    given: Dict[int, Dict[str, Any]] = {}
    for k, entry in enumerate(a.get("materials") or [], 1):
        index = find_part(items, entry.get("object"), "materials[%d]" % k)
        if index in given:
            raise ToolError("materials: %s is listed twice" % items[index].label)
        given[index] = {key: value for key, value in entry.items() if key != "object"}
    out = []
    for index, item in enumerate(items):
        out.append(fem_tools.elastic_material(ctx, item.obj, given.get(index, {})))
    return out


def parse_supports(items: Sequence[Item], a: Dict[str, Any]) -> Dict[int, List[fem.Support]]:
    """fixed_faces and supports, per part (with the part's own face numbers)."""
    per: Dict[int, Dict[str, List[Any]]] = {}
    for k, entry in enumerate(a.get("fixed_faces") or [], 1):
        index = find_part(items, entry.get("object"), "fixed_faces[%d]" % k)
        per.setdefault(index, {}).setdefault("fixed_faces", []).extend(entry.get("faces") or [])
    for k, entry in enumerate(a.get("supports") or [], 1):
        index = find_part(items, entry.get("object"), "supports[%d]" % k)
        per.setdefault(index, {}).setdefault("supports", []).append(
            {"faces": entry.get("faces") or [], "fix": entry.get("fix") or []})
    out: Dict[int, List[fem.Support]] = {}
    for index, args in per.items():
        try:
            out[index] = fem_tools.parse_supports(args, len(items[index].shape.Faces))
        except ToolError as exc:
            raise _named(exc, items[index].label)
    if not out:
        raise ToolError("no supports: give fixed_faces (faces held completely) or supports (faces held in some "
                        "directions), each with the object they are on")
    return out


def parse_loads(items: Sequence[Item], a: Dict[str, Any],
                supports: Dict[int, List[fem.Support]]) -> Dict[int, List[fem.Load]]:
    """The loads per part (with the part's own face numbers)."""
    out: Dict[int, List[fem.Load]] = {}
    for k, entry in enumerate(a.get("loads") or [], 1):
        where = "loads[%d]" % k
        index = find_part(items, entry.get("object"), where)
        held = [f for sup in supports.get(index, []) for f in sup.faces]
        try:
            loads = fem_tools.parse_loads([{key: value for key, value in entry.items() if key != "object"}],
                                          len(items[index].shape.Faces), held)
        except ToolError as exc:
            raise _named(exc, items[index].label, "loads[1]", where)
        out.setdefault(index, []).extend(loads)
    return out


def _pair(items: Sequence[Item], entry: Dict[str, Any], where: str) -> Tuple[int, int]:
    between = entry.get("between") or []
    if len(between) != 2:
        raise ToolError("%s: between names the two parts, e.g. ['Shaft', 'Hub']" % where)
    i, j = find_part(items, between[0], where), find_part(items, between[1], where)
    if i == j:
        raise ToolError("%s: between names two different parts" % where)
    return i, j


def parse_connections(items: Sequence[Item], a: Dict[str, Any],
                      touching: Dict[Tuple[int, int], List[Tuple[int, int, float]]]) -> List[fa.Connection]:
    """Every pair of parts that is joined: bonded where faces touch, unless the pair is listed under
    contacts (in contact instead) or free (not connected). ``touching`` maps (i, j) with i < j to the
    touching face pairs found."""
    special: Dict[Tuple[int, int], fa.Connection] = {}
    for k, entry in enumerate(a.get("contacts") or [], 1):
        where = "contacts[%d]" % k
        i, j = _pair(items, entry, where)
        key = (min(i, j), max(i, j))
        if key in special:
            raise ToolError("%s: %s and %s are listed twice in contacts and free" % (where, items[i].label, items[j].label))
        faces_i, faces_j = entry.get("faces_a") or [], entry.get("faces_b") or []
        if bool(faces_i) != bool(faces_j):
            raise ToolError("%s: give faces_a and faces_b together (the faces of the first and of the second part "
                            "that may touch), or neither to use the faces that touch now" % where)
        found = [(fi, fj, area) if i < j else (fj, fi, area) for fi, fj, area in touching.get(key, [])]
        if faces_i:
            faces_i = fem_tools.face_numbers(faces_i, len(items[i].shape.Faces), "%s: faces_a" % where)
            faces_j = fem_tools.face_numbers(faces_j, len(items[j].shape.Faces), "%s: faces_b" % where)
            inside = [area for fi, fj, area in found if fi in faces_i and fj in faces_j]
            area: Optional[float] = sum(inside) if inside else None
        else:
            if not found:
                raise ToolError("%s: %s and %s do not touch (no faces within %g mm of each other with real "
                                "overlap). Move them together, raise the tolerance, or give faces_a and faces_b "
                                "for surfaces that come into contact under load"
                                % (where, items[i].label, items[j].label, float(a.get("tolerance") or DEFAULT_TOLERANCE)))
            faces_i = sorted({fi for fi, _fj, _area in found})
            faces_j = sorted({fj for _fi, fj, _area in found})
            area = sum(area for _fi, _fj, area in found)
        special[key] = fa.Connection(i, j, fa.CONTACT, list(faces_i), list(faces_j), area,
                                     float(entry.get("friction") or 0.0))
    for k, entry in enumerate(a.get("free") or [], 1):
        where = "free[%d]" % k
        i, j = _pair(items, entry, where)
        key = (min(i, j), max(i, j))
        if key in special:
            raise ToolError("%s: %s and %s are listed twice in contacts and free" % (where, items[i].label, items[j].label))
        found = touching.get(key, [])
        special[key] = fa.Connection(key[0], key[1], fa.FREE, sorted({f for f, _g, _area in found}),
                                     sorted({g for _f, g, _area in found}),
                                     sum(area for _f, _g, area in found) if found else None)
    out: List[fa.Connection] = []
    for key in sorted(set(touching) | set(special)):
        if key in special:
            out.append(special[key])
            continue
        found = touching[key]
        if found:
            out.append(fa.Connection(key[0], key[1], fa.BONDED, sorted({f for f, _g, _area in found}),
                                     sorted({g for _f, g, _area in found}), sum(area for _f, _g, area in found)))
    return out


def describe_support(label: str, support: fem.Support) -> str:
    return "%s: %s" % (label, support.describe())


# ----------------------------------------------------------------------
# the analysis
# ----------------------------------------------------------------------

def _solve(ccx: str, workdir: str, deck: str, timeout: float, threads: int, contact: bool) -> Tuple[str, float]:
    """Run CalculiX on ``deck``; (its output, seconds)."""
    for old in ("job.frd", "job.dat"):  # never read an earlier run's results
        if os.path.isfile(os.path.join(workdir, old)):
            os.remove(os.path.join(workdir, old))
    with open(os.path.join(workdir, "job.inp"), "w") as fh:
        fh.write(deck)
    try:
        out, took = fem.run_program([ccx, "-i", "job"], workdir, timeout, "CalculiX", env=fem.solver_env(threads))
    except fem.ProgramError as exc:
        if contact and "took longer" in str(exc):
            raise fem.ProgramError("%s. Contact is solved in several rounds, each as long as an analysis without "
                                   "it: mesh='coarse' is usually enough to see how the parts bear on each other"
                                   % str(exc).rstrip("."))
        raise
    if contact:
        fa.check_contact_output(out)
    try:
        fem.check_ccx_output(out)
    except fem.ProgramError as exc:
        if "singular" in str(exc):
            raise fem.ProgramError("the solver found a part free to move (singular stiffness matrix): the supports "
                                   "and connections do not hold every part in every direction. Fix a face of each "
                                   "group of parts that are not bonded to a fixed one")
        raise
    return out, took


def _mesh_parts(gmsh: str, workdir: str, items: Sequence[Item], fineness: fem.Fineness,
                deadline: float) -> Tuple[List[fem.Mesh], List[float], float]:
    """Mesh every part on its own; (meshes, element sizes, seconds). All parts are meshed coarser when
    together they exceed the node limit."""
    sizes = []
    for item in items:
        box = item.shape.BoundBox
        sizes.append(fem.element_size(fineness, float(box.DiagonalLength), abs(float(item.shape.Volume)),
                                      float(item.shape.Area)))
    took = 0.0
    for attempt in range(fem_tools.MAX_MESH_ATTEMPTS):
        meshes: List[fem.Mesh] = []
        for k, item in enumerate(items):
            brep = os.path.join(workdir, "part%d.brep" % (k + 1))
            if not os.path.isfile(brep):
                item.shape.exportBrep(brep)
            try:
                mesh, sizes[k], seconds = fem_tools._mesh(gmsh, workdir, brep, len(item.shape.Faces), sizes[k],
                                                          fineness, deadline)
            except ToolError as exc:
                raise _named(exc, item.label)
            took += seconds
            try:
                fem.check_face_numbers(mesh, [(float(f.Area), fem_tools._xyz(f.CenterOfMass))
                                              for f in item.shape.Faces], float(item.shape.BoundBox.DiagonalLength))
            except ToolError as exc:
                raise _named(exc, item.label)
            meshes.append(mesh)
        total = sum(len(m.used_nodes()) for m in meshes)
        if total <= fineness.max_nodes:
            return meshes, sizes, took
        if attempt < fem_tools.MAX_MESH_ATTEMPTS - 1:
            factor = (total / float(fineness.max_nodes)) ** (1.0 / 3.0) * 1.1
            sizes = [s * factor for s in sizes]
    raise ToolError("the parts need more than %d nodes together even with a coarser mesh. Use mesh='coarse', "
                    "analyse fewer parts, or simplify them (small fillets, holes and text make many elements)"
                    % fineness.max_nodes)


def _plot(asm: fa.Assembly, values: Dict[int, float], kind: str, view: str, peak: float, top: Dict[str, Any],
          connections: Sequence[fa.Connection]) -> Tuple[Optional[str], Optional[str]]:
    """(base64 PNG, note): all parts in one picture, coloured by stress or displacement."""
    title, unit = ("DISPLACEMENT", "mm") if kind == "displacement" else ("VON MISES STRESS", "MPa")
    labels = {p.name: p.label for p in asm.parts}
    lines = ["PARTS: %s" % " ".join(p.label for p in asm.parts)[:62],
             "BONDED %d  CONTACT %d" % (sum(1 for c in connections if c.kind == fa.BONDED),
                                        sum(1 for c in connections if c.kind == fa.CONTACT))]
    safety = top.get("safety") or {}
    if safety.get("safety_factor") is not None and kind != "displacement":
        lines.append(("LOWEST SAFETY FACTOR %s IN %s" % (fem_tools.fem_label(safety["safety_factor"]),
                                                         labels[safety["object"]]))[:70])
    return fem_tools._render(asm.mesh, values, view, title, unit,
                             "MAX %s %s" % (fem_tools.fem_label(peak), unit), lines)


def analyze(ctx: FreeCADContext, a: Dict[str, Any]) -> ToolOutput:
    started = time.monotonic()
    refs = list(a.get("objects") or [])
    if not refs:
        raise ToolError("objects: name the solids to analyse together (or an assembly)")
    items, skipped = read_parts(ctx, refs)
    if len(items) < 2:
        raise ToolError("analyze_assembly_stress joins two or more solids (found %d%s). Use analyze_stress for one "
                        "solid" % (len(items), "; not solids: " + ", ".join(skipped[:10]) if skipped else ""))
    if len(items) > MAX_PARTS:
        raise ToolError("%d solids are too many for one analysis (at most %d): name the parts that carry the load "
                        "in objects" % (len(items), MAX_PARTS))
    labels = [item.label for item in items]
    tolerance = float(a.get("tolerance") or DEFAULT_TOLERANCE)
    materials = parse_materials(ctx, items, a)
    supports = parse_supports(items, a)
    loads = parse_loads(items, a, supports)
    gravity = (0.0, 0.0, -fem.GRAVITY_MM_S2) if a.get("gravity") else None
    if not loads and gravity is None:
        raise ToolError("no loads: give loads (force in N, pressure in MPa, torque or moment in N*m on faces of "
                        "an object) or gravity=true")
    if gravity is not None:
        for item, (material, _info) in zip(items, materials):
            if not material.density_kg_m3:
                raise ToolError("gravity needs every part's density: %s has none. Assign a material with "
                                "set_material, or give one in materials" % item.label)
    fineness = fem.FINENESS[a.get("mesh") or fem.DEFAULT_FINENESS]

    t0 = time.monotonic()
    touching: Dict[Tuple[int, int], List[Tuple[int, int, float]]] = {}
    for i in range(len(items)):
        for j in range(i + 1, len(items)):
            found = touching_faces(items[i].shape, items[j].shape, tolerance, t0 + SEARCH_TIME_LIMIT)
            if found:
                touching[(i, j)] = found
    connections = parse_connections(items, a, touching)
    find_time = time.monotonic() - t0
    supported = set(supports)
    fixed = {i for i, sups in supports.items() if any(s.kind == "fixed" for s in sups)}
    try:
        soft = fa.check_held(labels, connections, supported, fixed)
    except ToolError as exc:
        hint = overlap_hint(items, [i for group in fa.loose_groups(len(items), connections, supported)
                                    for i in group])
        raise ToolError("%s. %s" % (str(exc), hint) if hint else str(exc))
    active = [c for c in connections if c.kind != fa.FREE]
    contact = any(c.kind == fa.CONTACT for c in active)

    gmsh, ccx = fem_tools.find_programs(ctx.App)  # after the checks of what was asked: those need no solver
    threads = fem.default_threads()
    solve_limit = fineness.solve_timeout * (CONTACT_TIME_FACTOR if contact else 1.0)
    deadline = started + fineness.mesh_timeout + solve_limit
    workdir = tempfile.mkdtemp(prefix="openfillet_fem_")
    keep = bool(os.environ.get("OPENFILLET_FEM_KEEP"))
    try:
        meshes, sizes, mesh_time = _mesh_parts(gmsh, workdir, items, fineness, deadline)
        asm = fa.combine([(item.name, item.label, mesh, material, size)
                          for item, mesh, (material, _info), size in zip(items, meshes, materials, sizes)])
        for part in asm.parts:  # every face used must have elements
            used = [f for sup in supports.get(part.index, []) for f in sup.faces] + \
                [f for ld in loads.get(part.index, []) for f in ld.faces] + \
                [f for c in active for f in (c.faces_of(part.index) if part.index in (c.a, c.b) else [])]
            missing = [f for f in used if f not in set(part.mesh.tri_face)]
            if missing:
                raise ToolError("the mesh of %s has no elements on Face%d (a face too small for the mesh?). Pick a "
                                "larger face, or use a finer mesh" % (part.label, missing[0]))
        held: Dict[int, Set[int]] = {}
        boundary: List[Tuple[str, int, float, List[int]]] = []
        for part in asm.parts:
            for name, dof, value, nodes in fem.support_sets(part.mesh, supports.get(part.index, []), held):
                boundary.append(("P%d%s" % (part.index + 1, name), dof, value, nodes))
        forces: Dict[int, List[float]] = {}
        applied = [0.0, 0.0, 0.0]
        for part in asm.parts:
            if loads.get(part.index):
                try:
                    own, total = fem.nodal_loads(part.mesh, loads[part.index])
                except ToolError as exc:
                    raise _named(exc, part.label)
                for n, f in own.items():
                    acc = forces.setdefault(n, [0.0, 0.0, 0.0])
                    for k in range(3):
                        acc[k] += f[k]
                applied = [applied[k] + total[k] for k in range(3)]
            if gravity is not None:
                forces, weight = fem.body_loads(part.mesh, part.material.density_kg_m3 or 0.0, gravity, forces)
                applied = [applied[k] + weight[k] for k in range(3)]
        scale = fem.load_scale(forces, applied)
        fa.prepare(asm, active, tolerance, held)
        solve_time = 0.0
        spring_share = fa.STABILISER_SHARE
        for attempt in range(2):
            stabilisers: List[fa.Stabiliser] = []
            next_node, next_element = max(asm.mesh.nodes) + 1, len(asm.mesh.tets) + 1
            for index in soft:
                st = fa.stabiliser(asm.parts[index], next_node, next_element,
                                   fa.stabiliser_stiffness(asm.parts[index], spring_share))
                stabilisers.append(st)
                next_node, next_element = max(st.ground) + 1, st.elements[-1][0] + 1
            deck = fa.ccx_deck(asm, active, boundary, forces, stabilisers)
            timeout = max(10.0, min(solve_limit, deadline - time.monotonic() + 30.0))
            _out, took = _solve(ccx, workdir, deck, timeout, threads, contact)
            solve_time += took
            frd = fem.read_frd(fem_tools._read(workdir, "job.frd"))
            if not frd.get("DISP") or not frd.get("STRESS") or not frd.get("FORC"):
                raise ToolError("CalculiX wrote no displacement, stress or force results")
            shares = fa.spring_share(stabilisers, frd, scale)
            if attempt or not fa.softer_springs_may_help(asm, shares, frd):
                break
            # the springs carry a little: a slender part that bends far, or a part that is not held. Softer
            # springs tell the two apart (what a bending part puts on them shrinks with their stiffness)
            spring_share *= fa.STABILISER_SOFTER
        fa.check_stabilisers(asm, active, shares)
        reaction, _springs = fa.equilibrium(asm, active, stabilisers, frd, forces, held)
        if not fem.balanced(reaction, applied, fa.EQUILIBRIUM_TOLERANCE, scale=scale):
            raise ToolError("the solver's result does not balance the loads (the supports take %s N for loads of "
                            "%s N), so it cannot be trusted. Try mesh='coarse' or 'fine' (another mesh), and check "
                            "that every part is one valid solid (check_geometry)"
                            % ([fem.sig(c) for c in reaction], [fem.sig(c) for c in applied]))
        contact_print = fa.read_contact_print(fem_tools._read(workdir, "job.dat")) if contact else {}
    finally:
        if not keep:
            shutil.rmtree(workdir, ignore_errors=True)

    at_connection = fa.connection_nodes(asm, active)
    part_results: List[Dict[str, Any]] = []
    values: Dict[int, float] = {}
    plot = a.get("plot") or "stress"
    kind = "displacement" if plot == "displacement" else "stress"
    warnings: List[str] = []
    rows: List[Dict[str, Any]] = []
    for part in asm.parts:
        sol = fa.part_solution(part, frd)
        clamp = [f for sup in supports.get(part.index, []) if sup.kind == "fixed" for f in sup.faces]
        part_results.append(fa.summarize_part(part, sol, clamp, at_connection[part.index]))
        values.update(fem_tools._plot_values(sol, kind)[0])
    fa.mark_unloaded(part_results)
    for part, summary, (_material, info) in zip(asm.parts, part_results, materials):
        for text in summary.pop("warnings", []):
            warnings.append("%s: %s%s" % (part.label, text[:1].lower(), text[1:]))
        row: Dict[str, Any] = {"object": part.name}
        if part.label != part.name:
            row["label"] = part.label
        row["material"] = info
        row.update(summary)
        rows.append(row)
    top = fa.overall(asm.parts, part_results)
    conn_rows = [fa.connection_result(asm, conn, frd, contact_print, forces, held) for conn in active]

    result: Dict[str, Any] = {"summary": fa.summary_line(asm.parts, part_results, top, conn_rows)}
    result["parts"] = rows
    result.update(top)
    result["connections"] = conn_rows
    free = [c for c in connections if c.kind == fa.FREE]
    if free:
        result["not_connected"] = [[asm.parts[c.a].name, asm.parts[c.b].name] for c in free]
    result["supports"] = [describe_support(asm.parts[i].label, sup) for i in sorted(supports)
                          for sup in supports[i]]
    result["loads"] = ["%s: %s" % (asm.parts[i].label, ld.describe()) for i in sorted(loads) for ld in loads[i]]
    if gravity is not None:
        result["loads"].append("gravity (self-weight of every part), -Z")
    result["reaction_force_n"] = [fem.sig(c) for c in reaction]
    result["applied_force_n"] = [fem.sig(c) for c in applied]
    if scale > 0:
        error = fem.norm([reaction[k] + applied[k] for k in range(3)]) / scale * 100.0
        result["equilibrium_error_percent"] = fem.sig(error, 2)
    notes: List[str] = []
    if stabilisers:
        result["stabilised"] = [{"object": asm.parts[st.part].name, "spring_stiffness_n_mm": fem.sig(st.stiffness, 3),
                                 "springs_carry_percent": fem.sig(100.0 * shares[st.part], 2)}
                                for st in stabilisers]
        notes.append("%s %s held by contact or sliding supports only, which may leave a direction free: soft springs "
                     "to ground (far softer than the part) keep the analysis solvable. They carry next to nothing "
                     "here (springs_carry_percent), so stresses and forces are those of the parts as held. A part "
                     "the contact leaves free to turn or slide (a pin in a hole without friction) can show a small "
                     "rigid movement in its displacement"
                     % (", ".join(asm.parts[st.part].label for st in stabilisers),
                        "is" if len(stabilisers) == 1 else "are"))
    biggest = top["displacement"]["max_displacement_mm"]
    whole = max(p.diagonal for p in asm.parts)
    if biggest > 0.05 * whole:
        warnings.append("The parts move a lot (%.3g mm): this small-deformation analysis is only approximate here."
                        % biggest)
    if any(c.kind == fa.BONDED for c in active):
        notes.append("bonded connections are ideal: the touching faces cannot slide or separate anywhere, as if "
                     "glued or welded over the whole touching area. Bolts, spot welds and press fits hold less; "
                     "use contacts (with friction) to see what the faces do on their own")
    if skipped:
        notes.append("left out (not solids): %s" % ", ".join(skipped[:10]))
    if warnings:
        result["warnings"] = warnings
    if notes:
        result["notes"] = notes
    result["mesh"] = {"fineness": fineness.name, "nodes": len(asm.mesh.nodes), "elements": len(asm.mesh.tets),
                      "element_type": "10-node tetrahedra (C3D10)",
                      "parts": [{"object": p.name, "element_size_mm": fem.sig(p.size, 3), "nodes": len(p.mesh.nodes),
                                 "elements": len(p.mesh.tets)} for p in asm.parts]}
    result["time_s"] = {"connections": round(find_time, 2), "mesh": round(mesh_time, 2), "solve": round(solve_time, 2)}

    images = []
    if plot != "none":
        t0 = time.monotonic()
        peak = biggest if kind == "displacement" else top["stress"]["max_von_mises_mpa"]
        data, note = _plot(asm, values, kind, a.get("view") or "iso", peak, top, active)
        result["time_s"]["plot"] = round(time.monotonic() - t0, 2)
        if data:
            from ..llm.types import ImageBlock

            images.append(ImageBlock(data, "image/png"))
            result["plot"] = "%s plot of all parts, %s view, in the attached image" % (kind, a.get("view") or "iso")
        elif note:
            result["plot"] = note
    result["time_s"]["total"] = round(time.monotonic() - started, 2)
    return ToolOutput(result, images)


def register(reg: ToolRegistry) -> None:
    faces_item = object_schema({
        "object": string("The object the faces are on."),
        "faces": array({"type": "string"}, "Its faces, e.g. ['Face1']."),
    }, required=["object", "faces"])
    support_item = object_schema({
        "object": string("The object the faces are on."),
        "faces": array({"type": "string"}, "Its faces, e.g. ['Face1']."),
        "fix": array(enum("Direction held.", ["x", "y", "z"]), "Directions held; the others are free to slide, "
                     "e.g. ['z'] for a face resting on a floor."),
    }, required=["object", "faces", "fix"])
    load_item = object_schema({
        "object": string("The object the load acts on."),
        "faces": array({"type": "string"}, "Its faces the load acts on, e.g. ['Face6']."),
        "force": num("Total force in N, spread evenly over the faces."),
        "direction": vec3("Direction of the force in global axes, e.g. [0, 0, -1] for down. Omit to push into "
                          "the faces (normal to them)"),
        "pressure": num("Pressure in MPa (N/mm^2) pushing into the faces; negative pulls. 1 bar = 0.1 MPa."),
        "torque": num("Or: a torque in N*m about 'axis' (right-hand rule), spread over the faces as a shaft "
                      "carries it."),
        "axis": vec3("Torque: its axis direction, e.g. [0, 0, 1]"),
        "point": vec3("Torque: a point on its axis (default: the faces' centre). With force and direction: the "
                      "force acts here, through a rigid bracket on the faces (a remote load)"),
        "moment": vec3("Or: a moment vector in N*m, carried by the faces as by a rigid bracket"),
        "bearing": boolean("With force and direction: spread like a pin bearing on a hole (cosine pressure on the "
                           "half pushed against) instead of evenly."),
    }, required=["object", "faces"])
    pair = array({"type": "string"}, "The two parts, e.g. ['Shaft', 'Hub'].", minItems=2, maxItems=2)
    contact_item = object_schema({
        "between": pair,
        "friction": num("Friction coefficient (default 0: frictionless; steel on steel dry about 0.15 to 0.3).",
                        default=0.0, minimum=0.0, maximum=2.0),
        "faces_a": array({"type": "string"}, "Optional: the first part's faces that may touch (default: its faces "
                         "that touch the second part now)."),
        "faces_b": array({"type": "string"}, "Optional: the second part's faces that may touch."),
    }, required=["between"])
    material_item = object_schema({
        "object": string("The object."),
        "material": string("A material for this analysis instead of the assigned one, e.g. 'S355'."),
        "youngs_modulus_gpa": num("Young's modulus in GPa.", minimum=0.0001),
        "poisson_ratio": num("Poisson's ratio.", minimum=-0.99, maximum=0.499),
        "yield_strength_mpa": num("Yield strength in MPa, for the safety factor.", minimum=0.001),
        "tensile_strength_mpa": num("Tensile strength in MPa: the safety factor of a brittle material (no yield "
                                    "strength).", minimum=0.001),
        "compressive_strength_mpa": num("Compressive strength of a brittle material in MPa.", minimum=0.001),
    }, required=["object"])

    @reg.tool(
        "analyze_assembly_stress",
        """
        Linear static stress analysis (FEA) of several solids together, each with its own material: a
        bracket on a plate, a shaft in a hub, a beam resting on supports, a clamp on a tube. Parts are
        joined where their faces touch: bonded by default (glued or welded: no sliding, no
        separation), or in contact for the pairs in contacts (free to separate and slide, with
        optional friction; solved in several rounds, slower), or not at all for pairs in free. The
        result lists every connection found with its touching area, so check what was assumed. Supports
        and loads go on faces of named objects (get_topology), as in analyze_stress: fixed_faces,
        supports held in some directions, force, pressure, torque, moment, remote and bearing loads,
        gravity. Returns per part the material, maximum von Mises stress and displacement with
        location and faces and the safety factor; the overall peaks; per connection the force it
        carries (and for a flat one its normal and shear part), and for contacts whether they are
        closed, open or partly open and the peak contact pressure; the support reaction against the
        applied loads; warnings; a colour plot of all parts. Every part needs a support or a connection
        to a held part: a part that nothing holds is refused by name, and a part held only by contact
        must be pressed on, not pulled off or pushed along a frictionless face. A stress peak where two
        parts meet depends on the mesh. Use analyze_stress for one solid (and for modal, buckling,
        fatigue, temperatures). Linear elastic, small deformation, ideal bonds: a design check, not a
        certification. The result is not stored on a part; the model is not changed.
        """,
        {
            "objects": array({"type": "string"}, "The solids to analyse together: object names or labels (Part "
                             "features, Bodies, parts of an assembly), or an assembly for all its solid parts."),
            "fixed_faces": array(faces_item, "Faces held fixed (no movement at all): bolted, clamped or welded to "
                                 "the surroundings."),
            "supports": array(support_item, "Faces held in some directions only, free to slide in the others."),
            "loads": array(load_item, "Loads on faces of an object: force (N, with an optional direction), "
                           "pressure (MPa), torque or moment (N*m)."),
            "gravity": boolean("Add every part's own weight (gravity along -Z; needs densities).", default=False),
            "contacts": array(contact_item, "Pairs of parts in contact instead of bonded: they can separate and "
                              "slide."),
            "free": array(object_schema({"between": pair}, required=["between"]),
                          "Pairs of parts that are not connected although they touch."),
            "materials": array(material_item, "Materials for this analysis instead of the assigned ones."),
            "tolerance": num("Faces closer than this count as touching (mm, default %g)." % DEFAULT_TOLERANCE,
                             minimum=1e-6, maximum=MAX_TOLERANCE),
            "mesh": enum("Mesh fineness: coarse (fast check), medium (default), fine.", list(fem.FINENESS),
                         default=fem.DEFAULT_FINENESS),
            "plot": enum("Picture to return: von Mises stress (default), displacement, or none.",
                         ["stress", "displacement", "none"], default="stress"),
            "view": enum("Camera direction of the plot.", fem_tools.VIEWS, default="iso"),
        },
        required=["objects"],
        category="inspect",
    )
    def analyze_assembly_stress(ctx: FreeCADContext, a: Dict[str, Any]):
        return analyze(ctx, a)
