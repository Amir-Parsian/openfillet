"""Stress analysis of several parts: analyze_assembly_stress.

``analyze_stress`` takes one solid and one material. This tool takes several solids, each with its own
material, and joins them where their faces touch: *bonded* (glued or welded: no sliding, no
separation) by default, or in *contact* (free to separate and to slide, with optional friction) for
the pairs named. Each part is exported as BREP and meshed on its own by Gmsh, exactly as
``analyze_stress`` does it, so every part keeps FreeCAD's face numbers; the meshes are then joined in
one CalculiX model. Everything between the programs lives in :mod:`openfillet.tools.fem_assembly`
without FreeCAD; this module reads the parts, finds the touching faces with FreeCAD's geometry
(:func:`touching_faces`) and runs the programs.

Temperature, spinning and a check on a finer mesh belong to the static analysis; bonded parts can also be
analysed for natural frequencies, buckling and vibration (:mod:`openfillet.tools.fem_assembly_modes`).

The model is not changed and the result is not stored on an object (it belongs to no single one); the
run is kept with its result as a simulation study (studies.py), where stress_results finds it.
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
from . import fem_bolts as fb
from . import fem_bolts_tools
from . import fem_checks
from . import fem_fits as ff
from . import fem_tools
from . import vibration as vib
from .fc import FreeCADContext, document_shape, is_link
from .registry import (ToolError, ToolOutput, ToolRegistry, array, boolean, enum, integer, num, object_schema, string,
                       vec3)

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
                deadline: float, sizes: Optional[Sequence[float]] = None, bolts: Sequence[fb.Bolt] = (),
                fits: Sequence[ff.Fit] = ()
                ) -> Tuple[List[fem.Mesh], List[float], float]:
    """Mesh every part on its own; (meshes, element sizes, seconds). ``sizes`` are the element sizes to
    start from (default: those of ``fineness``). All parts are meshed coarser when together they exceed
    the node limit. ``bolts`` get elements of their own size, and so do the holes around them."""
    first = sizes is None
    sizes = list(sizes) if sizes is not None else [
        fem.element_size(fineness, float(item.shape.BoundBox.DiagonalLength), abs(float(item.shape.Volume)),
                         float(item.shape.Area)) for item in items]
    for bolt in bolts if first else ():
        sizes[bolt.part] = min(sizes[bolt.part], bolt.element_size(fineness.name))
    for fit in fits if first else ():
        for k in (fit.inner, fit.outer):
            sizes[k] = min(sizes[k], fit.element_size(fineness.name))
    took = 0.0
    for attempt in range(fem_tools.MAX_MESH_ATTEMPTS):
        meshes: List[fem.Mesh] = []
        for k, item in enumerate(items):
            brep = os.path.join(workdir, "part%d.brep" % (k + 1))
            if not os.path.isfile(brep):
                item.shape.exportBrep(brep)
            around = [(bolt.rims[k], sizes[bolt.part]) for bolt in bolts if bolt.rims.get(k) and sizes[bolt.part] < sizes[k]]
            fine: Dict[str, Any] = {}
            if around:
                fine = {"refine": ([], sizes[k] / min(size for _e, size in around)),
                        "refine_edges": sorted({e for edges, _size in around for e in edges})}
            try:
                mesh, sizes[k], seconds = fem_tools._mesh(gmsh, workdir, brep, len(item.shape.Faces), sizes[k],
                                                          fineness, deadline, **fine)
            except ToolError as exc:
                raise _named(exc, item.label)
            took += seconds
            try:
                fem.check_face_numbers(mesh, [(float(f.Area), fem_tools._xyz(f.CenterOfMass))
                                              for f in item.shape.Faces], float(item.shape.BoundBox.DiagonalLength),
                                       [i for i, f in enumerate(item.shape.Faces, 1)
                                        if type(f.Surface).__name__ == "Cone"])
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
          connections: Sequence[fa.Connection], when: str = "") -> Tuple[Optional[str], Optional[str]]:
    """(base64 PNG, note): all parts in one picture, coloured by stress or displacement; ``when`` ends the
    title."""
    title, unit = ("DISPLACEMENT", "mm") if kind == "displacement" else ("VON MISES STRESS", "MPa")
    labels = {p.name: p.label for p in asm.parts}
    lines = ["PARTS: %s" % " ".join(p.label for p in asm.parts)[:62].upper(),
             "BONDED %d  CONTACT %d" % (sum(1 for c in connections if c.kind == fa.BONDED),
                                        sum(1 for c in connections if c.kind == fa.CONTACT))]
    safety = top.get("safety") or {}
    if safety.get("safety_factor") is not None and kind != "displacement":
        lines.append(("LOWEST SAFETY FACTOR %s IN %s" % (fem_tools.fem_label(safety["safety_factor"]),
                                                         labels[safety["object"]].upper()))[:70])
    return fem_tools._render(asm.mesh, values, view, title + when, unit,
                             "MAX %s %s" % (fem_tools.fem_label(peak), unit), lines)


STATIC, MODAL, BUCKLING, HARMONIC = "static", "modal", "buckling", "harmonic"
ANALYSES = [STATIC, MODAL, BUCKLING, HARMONIC]
KIND_NAMES = {STATIC: "a static analysis", MODAL: "a modal analysis", BUCKLING: "a buckling analysis",
              HARMONIC: "a harmonic analysis"}
OPTIONS = {  # which analyses take an option that not all of them have
    "temperature_change": (STATIC,), "check_convergence": (STATIC,), "contacts": (STATIC,),
    "bolts": (STATIC,), "bonded": (STATIC,), "press_fits": (STATIC,),
    "gravity": (STATIC, BUCKLING, MODAL), "rotation": (STATIC, BUCKLING),
    "excitation_hz": (MODAL,), "frequency_range_hz": (HARMONIC,), "frequencies_hz": (HARMONIC,),
    "damping": (HARMONIC,), "base_acceleration": (HARMONIC,),
}
WHY_NOT = {
    "contacts": "contacts open, close and slide, which a linear analysis cannot follow. Leave them out (the parts are "
                "then bonded where they touch), or list the pair in free",
    "bolts": "the clamped parts are in contact, which a linear analysis cannot follow. Leave bolts out: the parts are "
             "then bonded where they touch, as a well tightened joint nearly is",
    "press_fits": "a press fit's own stress is steady. Leave it out: the parts are then bonded where they touch, as a "
                  "press fit that holds is",
    "gravity": "a steady load does not vibrate. Leave it out, and add its stress from a static analysis",
    "rotation": "a steady load does not vibrate, and the stiffening by spinning is not modelled. Leave it out",
}


def check_options(kind: str, a: Dict[str, Any]) -> None:
    for option, kinds in OPTIONS.items():
        if kind not in kinds and a.get(option):
            raise ToolError("%s does not go with %s: %s" % (
                option, KIND_NAMES[kind], WHY_NOT.get(option) or "it belongs to %s" % " or ".join(
                    KIND_NAMES[k] for k in kinds)))


@dataclass
class Model:
    """The parts meshed and joined, with what acts on them."""

    asm: fa.Assembly
    sizes: List[float]
    boundary: List[Tuple[str, int, float, List[int]]]
    held: Dict[int, Set[int]]
    forces: Dict[int, List[float]]
    applied: List[float]
    mesh_time: float


@dataclass
class StaticRun:
    """A model's static solution."""

    model: Model
    frd: Dict[str, Dict[int, List[float]]]
    reaction: List[float]
    scale: float
    stabilisers: List[fa.Stabiliser]
    shares: Dict[int, float]
    contact_print: Dict[Tuple[str, str], Dict[str, Any]]
    solve_time: float
    tightened: Optional[fb.State] = None  # with bolts or press fits: the fields after tightening ...
    shifts: List[float] = field(default_factory=list)  # ... and by how much each bolt was shortened (mm)


@dataclass
class Job:
    """What was asked of one analysis, and the programs that do it."""

    kind: str
    items: List[Item]
    skipped: List[str]
    materials: List[Tuple[fem.ElasticMaterial, Dict[str, Any]]]
    supports: Dict[int, List[fem.Support]]
    loads: Dict[int, List[fem.Load]]
    gravity: Optional[Tuple[float, float, float]]
    rotation: Optional[Tuple[float, Tuple[float, float, float], Tuple[float, float, float]]]
    temperature: Optional[Tuple[float, float]]
    connections: List[fa.Connection]
    soft: List[int]  # parts that contact or sliding supports hold: they get soft springs (static only)
    tolerance: float
    fineness: fem.Fineness
    find_time: float
    started: float
    gmsh: str = ""
    ccx: str = ""
    workdir: str = ""
    threads: int = 1
    deadline: float = 0.0
    bolts: List[fb.Bolt] = field(default_factory=list)
    fits: List[ff.Fit] = field(default_factory=list)

    @property
    def active(self) -> List[fa.Connection]:
        return [c for c in self.connections if c.kind != fa.FREE]

    @property
    def contact(self) -> bool:
        return any(c.kind == fa.CONTACT for c in self.connections)

    def clamps(self) -> Dict[int, List[int]]:
        """Each part's fixed faces."""
        return {i: [f for sup in sups if sup.kind == "fixed" for f in sup.faces] for i, sups in self.supports.items()}

    @property
    def loaded(self) -> bool:
        """Whether anything acts besides the bolts and press fits."""
        return bool(self.loads) or any(x is not None for x in (self.gravity, self.rotation, self.temperature))

    def load_texts(self) -> List[str]:
        out = ["%s: tightened to %g N" % (b.label, b.preload) for b in self.bolts]
        out += ["%s in %s: pressed with %g mm interference" % (self.items[f.inner].label, self.items[f.outer].label,
                                                               f.interference) for f in self.fits]
        out += ["%s: %s" % (self.items[i].label, ld.describe()) for i in sorted(self.loads) for ld in self.loads[i]]
        if self.gravity is not None:
            out.append("gravity (self-weight of every part), -Z")
        if self.rotation is not None:
            out.append("rotation of all parts at %g rpm about [%s] through [%s]" % (
                self.rotation[0], ", ".join("%g" % c for c in self.rotation[1]),
                ", ".join("%g" % c for c in self.rotation[2])))
        if self.temperature is not None:
            out.append("temperature change %+g K (all parts)" % (self.temperature[1] - self.temperature[0]))
        return out

    # -- the solver runs

    def mesh(self, sizes: Optional[Sequence[float]] = None, fineness: Optional[fem.Fineness] = None,
             deadline: Optional[float] = None) -> Model:
        """Mesh every part (``sizes``: element sizes other than the fineness's own) and join the meshes."""
        supports, loads, active = self.supports, self.loads, self.active
        meshes, sizes, mesh_time = _mesh_parts(self.gmsh, self.workdir, self.items, fineness or self.fineness,
                                               deadline or self.deadline, sizes, self.bolts, self.fits)
        asm = fa.combine([(item.name, item.label, mesh, material, size)
                          for item, mesh, (material, _info), size in zip(self.items, meshes, self.materials, sizes)])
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
            density = part.material.density_kg_m3 or 0.0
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
            if self.gravity is not None:
                forces, weight = fem.body_loads(part.mesh, density, self.gravity, forces)
                applied = [applied[k] + weight[k] for k in range(3)]
            if self.rotation is not None:
                rpm, axis, point = self.rotation
                forces, spin = fem.centrifugal_loads(part.mesh, density, rpm, axis, point, forces)
                applied = [applied[k] + spin[k] for k in range(3)]
        fa.prepare(asm, active, self.tolerance, held)
        ff.add_twins(asm, self.fits, fb.cut_bolts(asm, self.bolts, active, held), held)
        return Model(asm, list(sizes), boundary, held, forces, applied, mesh_time)

    def solve(self, deck: str, fineness: Optional[fem.Fineness] = None,
              deadline: Optional[float] = None) -> float:
        """Run CalculiX; its seconds."""
        limit = (fineness or self.fineness).solve_timeout * (CONTACT_TIME_FACTOR if self.contact else 1.0) \
            * (2.0 if self.bolts or self.fits else 1.0)
        timeout = max(10.0, min(limit, (deadline or self.deadline) - time.monotonic() + 30.0))
        return _solve(self.ccx, self.workdir, deck, timeout, self.threads, self.contact)[1]

    def read(self, name: str) -> str:
        return fem_tools._read(self.workdir, name)

    def static(self, model: Model, fineness: Optional[fem.Fineness] = None,
               deadline: Optional[float] = None) -> StaticRun:
        """The static solution, checked: the parts are held and the supports balance the loads."""
        asm, active, forces, applied = model.asm, self.active, model.forces, model.applied
        scale = fem.load_scale(forces, applied)
        if self.temperature is not None:
            scale = max(scale, fa.thermal_scale(asm, self.temperature[1] - self.temperature[0]))
        # what the springs may carry is measured against the working loads; without any, against the preload
        balance = max([scale] + [0.1 * b.preload for b in self.bolts] + [
            0.1 * asm.parts[f.outer].material.youngs_modulus_mpa * f.interference * f.length for f in self.fits])
        staged = bool(self.bolts or self.fits)
        scale = scale if self.loaded or not staged else balance
        solve_time = 0.0
        spring_share = fa.STABILISER_SHARE
        for attempt in range(2):
            stabilisers: List[fa.Stabiliser] = []
            next_node = max([max(asm.mesh.nodes)] + [max(b.cut.twin.values()) for b in self.bolts if b.cut]
                            + [max(f.twin.values()) for f in self.fits]) + 1
            next_element = len(asm.mesh.tets) + 1
            for index in self.soft:
                st = fa.stabiliser(asm.parts[index], next_node, next_element,
                                   fa.stabiliser_stiffness(asm.parts[index], spring_share))
                stabilisers.append(st)
                next_node, next_element = max(st.ground) + 1, st.elements[-1][0] + 1
            solve_time += self.solve(fa.ccx_deck(asm, active, model.boundary, forces, stabilisers, self.temperature,
                                                 bolts=self.bolts, fits=self.fits),
                                     fineness, deadline)
            blocks = fem.read_frd_blocks(self.read("job.frd"))
            tight, frd = fb.split_fields(blocks, self.loaded) if staged else \
                ({}, {name: data for name, _value, data in blocks})
            if not frd.get("DISP") or not frd.get("STRESS") or not frd.get("FORC"):
                raise ToolError("CalculiX wrote no displacement, stress or force results")
            shares = fa.spring_share(stabilisers, frd, scale)
            if attempt or not fa.softer_springs_may_help(asm, shares, frd):
                break
            # the springs carry a little: a slender part that bends far, or a part that is not held. Softer
            # springs tell the two apart (what a bending part puts on them shrinks with their stiffness)
            spring_share *= fa.STABILISER_SOFTER
        fa.check_stabilisers(asm, active, shares)
        reaction, _springs = fa.equilibrium(asm, active, stabilisers, fb.joined(frd, self.bolts), forces, model.held)
        if not fem.balanced(reaction, applied, fa.EQUILIBRIUM_TOLERANCE, scale=balance):
            raise ToolError("the solver's result does not balance the loads (the supports take %s N for loads of "
                            "%s N), so it cannot be trusted. Try mesh='coarse' or 'fine' (another mesh), and check "
                            "that every part is one valid solid (check_geometry)"
                            % ([fem.sig(c) for c in reaction], [fem.sig(c) for c in applied]))
        text = self.read("job.dat") if self.contact or self.bolts else ""
        if not staged:
            printed = fa.read_contact_print(text) if self.contact else {}
            return StaticRun(model, frd, reaction, scale, stabilisers, shares, printed, solve_time)
        before, after = fb.split_print(text)
        return StaticRun(model, frd, reaction, scale, stabilisers, shares, fa.read_contact_print(after), solve_time,
                         fb.State(tight, fa.read_contact_print(before), {}), fb.read_shifts(before))


def _peaks(job: Job, run: StaticRun, sizes: Sequence[float]) -> Dict[str, Any]:
    """What a convergence check compares, over all parts: ``near a support`` includes the joints. ``sizes``
    are the coarser mesh's elements, so the same regions are left out on both meshes."""
    asm = run.model.asm
    near = fa.near_edges(asm, job.clamps(), fa.connection_nodes(asm, job.active), sizes)
    stress = {n: fem.von_mises(s) for n, s in run.frd["STRESS"].items() if n in asm.mesh.nodes}
    moved = {n: u[:3] for n, u in run.frd["DISP"].items() if n in asm.mesh.nodes}
    return fem_checks.peaks(stress, moved, near.__contains__)


def check_convergence(job: Job, first: StaticRun) -> Tuple[StaticRun, Dict[str, Any]]:
    """Solve again with smaller elements; (the run to report, how much the numbers changed)."""
    limits = fem_tools.check_limits(job.fineness)
    factor = CONTACT_TIME_FACTOR if job.contact else 1.0
    deadline = time.monotonic() + limits.mesh_timeout + factor * limits.solve_timeout
    sizes = [p.edge for p in first.model.asm.parts]
    before = _peaks(job, first, sizes)
    try:
        model = job.mesh([s / fem_checks.CONVERGENCE_RATIO for s in first.model.sizes], limits, deadline)
        run = job.static(model, limits, deadline)
    except ToolError as exc:
        return first, {"verdict": "not checked: the finer mesh could not be solved (%s)" % str(exc).split(". ")[0]}
    run.model.mesh_time += first.model.mesh_time
    run.solve_time += first.solve_time
    ratio = min(a / b for a, b in zip(first.model.sizes, model.sizes))
    if ratio < 1.15:  # the node limit made the second mesh no finer than the first
        return run, {"verdict": "not checked: a finer mesh would need more than %d nodes for all parts together. "
                                "Analyse fewer parts at once" % limits.max_nodes}
    after = _peaks(job, run, sizes)
    away = bool((before["at_support"] or after["at_support"]) and before["stress_away"] is not None
                and after["stress_away"] is not None)
    key = "stress_away" if away else "stress"
    out = fem_checks.convergence(before[key], after[key], before["displacement"], after["displacement"],
                                 fem.sig(ratio, 2), away, "the supports and joints")
    if "verdict" in out:  # this tool has no refine_faces
        out["verdict"] = out["verdict"].replace(
            "Refine the mesh where the stress peaks (refine_faces)", "Use a finer mesh").replace(
            "refine the mesh there (refine_faces)", "use a finer mesh")
    out["compared_stress_mpa"] = fem.sig(after[key])
    out["coarser_mesh"] = {"nodes": len(first.model.asm.mesh.nodes), "compared_stress_mpa": fem.sig(before[key]),
                           "max_displacement_mm": fem.sig(before["displacement"])}
    return run, out


def read_job(ctx: FreeCADContext, a: Dict[str, Any]) -> Job:
    """Read and check everything that was asked for, before a program runs."""
    started = time.monotonic()
    kind = a.get("analysis") or STATIC
    check_options(kind, a)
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
    rotation = fem_tools.parse_rotation(a["rotation"]) if a.get("rotation") else None
    change = float(a.get("temperature_change") or 0.0)
    temperature = (fem.REFERENCE_TEMPERATURE, fem.REFERENCE_TEMPERATURE + change) if change else None
    if kind == HARMONIC:
        if bool(loads) == bool(a.get("base_acceleration")):
            raise ToolError("give what shakes the parts: either loads (forces, pressures or torques on faces) or "
                            "base_acceleration (the supports are shaken), not both")
    elif kind != MODAL and not any((a.get("bolts"), a.get("press_fits"), loads)) and gravity is None and rotation is None \
            and temperature is None:
        raise ToolError("no loads: give loads (force in N, pressure in MPa, torque or moment in N*m on faces of "
                        "an object), gravity=true, rotation%s"
                        % (" or temperature_change" if kind == STATIC else ""))
    needs_mass = "gravity" if gravity is not None and kind != MODAL else "rotation" if rotation is not None else \
        KIND_NAMES[kind] if kind in (MODAL, HARMONIC) else ""
    for item, (material, _info) in zip(items, materials):
        if needs_mass and not material.density_kg_m3:
            raise ToolError("%s needs every part's density: %s has none. Assign a material with "
                            "set_material, or give one in materials" % (needs_mass, item.label))
        if temperature is not None and not material.expansion_per_k:
            raise ToolError("a temperature change needs every part's thermal expansion: %s has none. Assign a material "
                            "that has one, or give expansion_um_m_k in materials (e.g. 23 for aluminium, 12 for "
                            "steel)" % item.label)

    tightened = fem_bolts_tools.parse_bolts(items, a, find_part)
    if a.get("bonded") and not tightened:
        raise ToolError("bonded lists pairs that stay bonded in a bolted joint: it goes with bolts. Without bolts all parts "
                        "that touch are bonded already")
    for index in tightened:
        if index in supports:
            raise ToolError("%s is a bolt to tighten and has a support: hold the parts it clamps instead" % labels[index])
    t0 = time.monotonic()
    touching: Dict[Tuple[int, int], List[Tuple[int, int, float]]] = {}
    for i in range(len(items)):
        for j in range(i + 1, len(items)):
            found = touching_faces(items[i].shape, items[j].shape, tolerance, t0 + SEARCH_TIME_LIMIT)
            if found:
                touching[(i, j)] = found
    connections = parse_connections(items, a, touching)
    fits = ff.join(items, a, touching, connections, _pair, set(tightened))
    bolts: List[fb.Bolt] = []
    if tightened:
        bolts, connections = fem_bolts_tools.join(items, a, tightened, touching, connections, tolerance, find_part, _pair)
    find_time = time.monotonic() - t0
    supported = set(supports)
    fixed = {i for i, sups in supports.items() if any(s.kind == "fixed" for s in sups)}
    try:
        soft = fa.check_held(labels, connections, supported, fixed)
    except ToolError as exc:
        hint = overlap_hint(items, [i for group in fa.loose_groups(len(items), connections, supported)
                                    for i in group])
        raise ToolError("%s. %s" % (str(exc), hint) if hint else str(exc))
    return Job(kind, items, skipped, materials, supports, loads, gravity, rotation, temperature, connections, soft,
               tolerance, fem.FINENESS[a.get("mesh") or fem.DEFAULT_FINENESS], find_time, started, bolts=bolts, fits=fits)


def analyze(ctx: FreeCADContext, a: Dict[str, Any]) -> ToolOutput:
    from . import fem_assembly_modes as modes

    job = read_job(ctx, a)
    if job.kind == HARMONIC:
        modes.check_harmonic(a)
    job.gmsh, job.ccx = fem_tools.find_programs(ctx.App)  # after the checks of what was asked: those need no solver
    job.threads = fem.default_threads()
    solves = CONTACT_TIME_FACTOR if job.contact else 2.0 if job.kind == HARMONIC else 1.0
    solves *= 2.0 if job.bolts or job.fits else 1.0
    job.deadline = job.started + job.fineness.mesh_timeout + solves * job.fineness.solve_timeout
    job.workdir = tempfile.mkdtemp(prefix="openfillet_fem_")
    try:
        run = {MODAL: modes.modal, BUCKLING: modes.buckling, HARMONIC: modes.harmonic}.get(job.kind, static_result)
        result, images = run(job, a)
    finally:
        if not os.environ.get("OPENFILLET_FEM_KEEP"):
            shutil.rmtree(job.workdir, ignore_errors=True)
    result["time_s"]["total"] = round(time.monotonic() - job.started, 2)
    return ToolOutput(result, images)


# ----------------------------------------------------------------------
# the result
# ----------------------------------------------------------------------

def part_rows(job: Job, asm: fa.Assembly, frd: Dict[str, Dict[int, List[float]]], reversing: bool = False
              ) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], List[str], Dict[int, fem.Solution]]:
    """(each part's summary, the rows of the result, the parts' warnings, each part's solution) of a
    displacement and stress field. ``reversing``: an instant of a sine, whose stresses change sign."""
    from .vibration_tools import _reversing

    at_connection = fa.connection_nodes(asm, job.active)
    clamps = job.clamps()
    summaries: List[Dict[str, Any]] = []
    solutions: Dict[int, fem.Solution] = {}
    for part in asm.parts:
        sol = solutions[part.index] = fa.part_solution(part, frd)

        def summarize(of: fem.Solution, part: fa.PartMesh = part) -> Dict[str, Any]:
            return fa.summarize_part(part, of, clamps.get(part.index) or [], at_connection[part.index])

        summary = summarize(sol)
        if reversing:
            _reversing(sol, summary, part.material, summarize)
        summaries.append(summary)
    fa.mark_unloaded(summaries)
    warnings: List[str] = []
    rows: List[Dict[str, Any]] = []
    for part, summary, row in zip(asm.parts, summaries, material_rows(job)):
        for text in summary.pop("warnings", []):
            warnings.append("%s: %s%s" % (part.label, text[:1].lower(), text[1:]))
        row.update(summary)
        rows.append(row)
    return summaries, rows, warnings, solutions


def material_rows(job: Job) -> List[Dict[str, Any]]:
    """One row a part: its name and material."""
    rows = []
    for item, (_material, info) in zip(job.items, job.materials):
        row: Dict[str, Any] = {"object": item.name}
        if item.label != item.name:
            row["label"] = item.label
        row["material"] = info
        rows.append(row)
    return rows


def add_setup(job: Job, result: Dict[str, Any], model: Model, loads: bool = True) -> None:
    """What was analysed, for every kind of analysis: pairs left free, supports, loads."""
    free = [c for c in job.connections if c.kind == fa.FREE]
    if free:
        result["not_connected"] = [[job.items[c.a].name, job.items[c.b].name] for c in free]
    result["supports"] = [describe_support(job.items[i].label, sup) for i in sorted(job.supports)
                          for sup in job.supports[i]]
    if loads:
        result["loads"] = job.load_texts()


def finish(job: Job, result: Dict[str, Any], model: Model, solve_time: float, warnings: List[str],
           notes: List[str]) -> None:
    """The end of every kind of result: warnings, notes, the mesh, the times."""
    if job.skipped:
        notes.append("left out (not solids): %s" % ", ".join(job.skipped[:10]))
    if warnings:
        result["warnings"] = warnings
    if notes:
        result["notes"] = notes
    asm = model.asm
    result["mesh"] = {"fineness": job.fineness.name, "nodes": len(asm.mesh.nodes), "elements": len(asm.mesh.tets),
                      "element_type": "10-node tetrahedra (C3D10)",
                      "parts": [{"object": p.name, "element_size_mm": fem.sig(p.size, 3), "nodes": len(p.mesh.nodes),
                                 "elements": len(p.mesh.tets)} for p in asm.parts]}
    result["time_s"] = {"connections": round(job.find_time, 2), "mesh": round(model.mesh_time, 2),
                        "solve": round(solve_time, 2)}


def add_picture(result: Dict[str, Any], images: List[Any], started: float, data: Optional[str], note: Optional[str],
                what: str) -> None:
    result["time_s"]["plot"] = round(time.monotonic() - started, 2)
    if data:
        from ..llm.types import ImageBlock

        images.append(ImageBlock(data, "image/png"))
        result["plot"] = what + ", in the attached image"
    elif note:
        result["plot"] = note


def moves_a_lot(asm: fa.Assembly, biggest: float, warnings: List[str]) -> None:
    if biggest > 0.05 * max(p.diagonal for p in asm.parts):
        warnings.append("The parts move a lot (%.3g mm): this small-deformation analysis is only approximate here."
                        % biggest)


IDEAL_BONDS = ("bonded connections are ideal: the touching faces cannot slide or separate anywhere, as if glued or "
               "welded over the whole touching area. Spot welds hold less, and bolts and press_fits represent those joints")


def static_result(job: Job, a: Dict[str, Any]) -> Tuple[Dict[str, Any], List[Any]]:
    run = job.static(job.mesh())
    convergence: Optional[Dict[str, Any]] = None
    if a.get("check_convergence"):
        run, convergence = check_convergence(job, run)
    model, asm, active, frd, scale = run.model, run.model.asm, job.active, run.frd, run.scale
    reaction, applied = run.reaction, model.applied
    summaries, rows, warnings, solutions = part_rows(job, asm, frd)
    bolt_rows: List[Dict[str, Any]] = []
    joint_rows: List[Dict[str, Any]] = []
    peaks: Optional[str] = None
    if job.bolts and run.tightened is not None:
        work = fb.State(frd, run.contact_print, model.forces if job.loaded else {})
        bolt_rows = fb.bolt_rows(asm, job.bolts, active, run.tightened, work, run.shifts, job.loaded)
        joint_rows = fb.joint_rows(asm, job.bolts, active, run.tightened, work)
        rated = fb.rate_parts(asm, job.bolts, summaries, bolt_rows)
        peaks = fb.peak_note(asm, summaries, rated)
        warnings = [w for w in warnings if not any(w.startswith(asm.parts[i].label + ": ") for i in rated)]
        for row, summary in zip(rows, summaries):
            row["safety"] = summary["safety"]
        warnings = fb.findings(asm, job.bolts, bolt_rows, joint_rows, job.loaded) + warnings
    press_rows: List[Dict[str, Any]] = []
    if job.fits and run.tightened is not None:
        press_rows = ff.fit_rows(asm, job.fits, run.tightened.frd, frd, model.forces, model.held, job.loaded)
        warnings = ff.findings(asm, job.fits, press_rows) + ff.explained(asm, job.fits, warnings)
    top = fa.overall(asm.parts, summaries)
    conn_rows = [fa.connection_result(asm, conn, frd, run.contact_print, model.forces, model.held) for conn in active]

    result: Dict[str, Any] = {"summary": fa.summary_line(asm.parts, summaries, top, conn_rows)}
    if convergence is not None:
        stress = top["stress"]
        corner = stress.get("at_sharp_corner") or (stress.get("away_from_supports") or {}).get("at_sharp_corner")
        if corner and "converged" in convergence:
            convergence = fem_checks.at_sharp_corner(convergence, corner)
        result["summary"] += " Mesh: %s." % convergence["verdict"].split(":")[0]
    if bolt_rows:
        result["summary"] += fb.summary_text(job.bolts, bolt_rows, joint_rows, job.loaded)
        result["bolts"] = bolt_rows
        result["joints"] = joint_rows
    if press_rows:
        result["summary"] += ff.summary_text(asm, job.fits, press_rows, job.loaded)
        result["press_fits"] = press_rows
    result["parts"] = rows
    result.update(top)
    if convergence is not None:
        result["convergence"] = convergence
    result["connections"] = conn_rows
    add_setup(job, result, model)
    result["reaction_force_n"] = [fem.sig(c) for c in reaction]
    result["applied_force_n"] = [fem.sig(c) for c in applied]
    if scale > 0:
        error = fem.norm([reaction[k] + applied[k] for k in range(3)]) / scale * 100.0
        result["equilibrium_error_percent"] = fem.sig(error, 2)
    notes: List[str] = [peaks] if peaks else []
    if run.stabilisers:
        result["stabilised"] = [{"object": asm.parts[st.part].name, "spring_stiffness_n_mm": fem.sig(st.stiffness, 3),
                                 "springs_carry_percent": fem.sig(100.0 * run.shares[st.part], 2)}
                                for st in run.stabilisers]
        notes.append("%s %s held by contact or sliding supports only, which may leave a direction free: soft springs "
                     "to ground (far softer than the part) keep the analysis solvable. They carry next to nothing "
                     "here (springs_carry_percent), so stresses and forces are those of the parts as held. A part "
                     "the contact leaves free to turn or slide (a pin in a hole without friction) can show a small "
                     "rigid movement in its displacement"
                     % (", ".join(asm.parts[st.part].label for st in run.stabilisers),
                        "is" if len(run.stabilisers) == 1 else "are"))
    if job.temperature is not None:
        notes.append("every part is stress-free at the starting temperature and warms (or cools) as a whole")
    biggest = top["displacement"]["max_displacement_mm"]
    moves_a_lot(asm, biggest, warnings)
    if job.bolts:
        notes.append(fb.IDEAL_BOLTS)
    if job.fits:
        notes.append(ff.IDEAL_FITS)
    if any(c.kind == fa.BONDED and c.role not in ("thread", "press") for c in active):
        notes.append(IDEAL_BONDS + "; use contacts (with friction) to see what the faces do on their own")
    finish(job, result, model, run.solve_time, warnings, notes)

    images: List[Any] = []
    plot = a.get("plot") or "stress"
    if plot != "none":
        t0 = time.monotonic()
        kind = "displacement" if plot == "displacement" else "stress"
        values: Dict[int, float] = {}
        for sol in solutions.values():
            values.update(fem_tools._plot_values(sol, kind)[0])
        peak = biggest if kind == "displacement" else top["stress"]["max_von_mises_mpa"]
        view = a.get("view") or "iso"
        data, note = _plot(asm, values, kind, view, peak, top, active)
        add_picture(result, images, t0, data, note, "%s plot of all parts, %s view" % (kind, view))
    return result, images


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
        "expansion_um_m_k": num("Thermal expansion in um/(m K).", minimum=0.001),
        "poisson_ratio": num("Poisson's ratio.", minimum=-0.99, maximum=0.499),
        "yield_strength_mpa": num("Yield strength in MPa, for the safety factor.", minimum=0.001),
        "tensile_strength_mpa": num("Tensile strength in MPa: the safety factor of a brittle material (no yield "
                                    "strength).", minimum=0.001),
        "compressive_strength_mpa": num("Compressive strength of a brittle material in MPa.", minimum=0.001),
    }, required=["object"])

    @reg.tool(
        "analyze_assembly_stress",
        """
        Stress analysis (FEA) of several solids together, each with its own material: a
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
        parts meet depends on the mesh: check_convergence solves again on a finer one.
        temperature_change heats all parts (a bimetal strip curls), rotation spins them.
        bolts tightens bolts before the loads (bolt force and clamping before and under load, whether
        the joint opens or slips; takes minutes, start with mesh='coarse'); press_fits presses shafts
        into hubs by an interference.
        For bonded parts also analysis='modal' (natural frequencies; no loads), 'buckling' (the factor
        on the loads at which they buckle) and 'harmonic' (loads that swing as sines, or shaken
        supports: the worst frequency of a sweep with each part's stress). Use analyze_stress for one
        solid (and for fatigue, plasticity). Linear elastic, small deformation, ideal bonds: a design
        check, not a certification. stress_results reads the last results again; the model is not
        changed.
        """,
        {
            "objects": array({"type": "string"}, "The solids to analyse together: object names or labels (Part "
                             "features, Bodies, parts of an assembly), or an assembly for all its solid parts."),
            "analysis": enum("static (default), modal, buckling or harmonic; the last three for bonded parts.",
                             ANALYSES, default=STATIC),
            "fixed_faces": array(faces_item, "Faces held fixed (no movement at all): bolted, clamped or welded to "
                                 "the surroundings."),
            "supports": array(support_item, "Faces held in some directions only, free to slide in the others."),
            "loads": array(load_item, "Loads on faces of an object: force (N, with an optional direction), "
                           "pressure (MPa), torque or moment (N*m)."),
            "gravity": boolean("Add every part's own weight (gravity along -Z; needs densities).", default=False),
            "rotation": object_schema({
                "rpm": num("Speed in rev/min.", minimum=0),
                "axis": vec3("Axis direction (default [0, 0, 1])"),
                "point": vec3("A point on the axis (default the origin)"),
            }, required=["rpm"]),
            "temperature_change": num("Static: all parts warm (or cool) by this many K from stress-free."),
            "check_convergence": boolean("Static: solve again with elements %g times smaller and report how much the "
                                         "peak stress changes." % fem_checks.CONVERGENCE_RATIO, default=False),
            "modes": integer("Modal, buckling: how many modes. Harmonic: modes in the response (default: enough).",
                             minimum=1, maximum=vib.MAX_MODES),
            "excitation_hz": num("Modal: a frequency to keep away from (motor speed: rpm / 60).", minimum=0.001),
            "base_acceleration": object_schema({
                "g": num("Harmonic: amplitude in g, instead of loads.", minimum=0),
                "m_s2": num("Or in m/s^2.", minimum=0),
                "direction": vec3("Direction the supports are shaken in"),
            }, required=["direction"]),
            "frequency_range_hz": array({"type": "number"}, "Harmonic: sweep [from, to] in Hz (default: over the "
                                        "resonances).", minItems=2, maxItems=2),
            "frequencies_hz": array({"type": "number"}, "Harmonic: frequencies to report on their own."),
            "damping": num("Harmonic: share of critical damping (default %g)." % vib.DEFAULT_DAMPING, minimum=0.001,
                           maximum=0.5),
            "contacts": array(contact_item, "Pairs of parts in contact instead of bonded: they can separate and "
                              "slide."),
            "free": array(object_schema({"between": pair}, required=["between"]),
                          "Pairs of parts that are not connected although they touch."),
            "bolts": fem_bolts_tools.schema(),
            "press_fits": ff.schema(pair),
            "bonded": array(object_schema({"between": pair}, required=["between"]),
                            "With bolts: clamped pairs that are also glued or welded, so stay bonded."),
            "materials": array(material_item, "Materials for this analysis instead of the assigned ones."),
            "tolerance": num("Faces closer than this count as touching (mm, default %g)." % DEFAULT_TOLERANCE,
                             minimum=1e-6, maximum=MAX_TOLERANCE),
            "mesh": enum("Mesh fineness: coarse (fast check), medium (default), fine.", list(fem.FINENESS),
                         default=fem.DEFAULT_FINENESS),
            "plot": enum("Picture to return: von Mises stress (default), displacement, or none (modal and "
                         "buckling show the mode's shape).",
                         ["stress", "displacement", "none"], default="stress"),
            "view": enum("Camera direction of the plot.", fem_tools.VIEWS, default="iso"),
        },
        required=["objects"],
        category="inspect",
    )
    def analyze_assembly_stress(ctx: FreeCADContext, a: Dict[str, Any]):
        return analyze(ctx, a)
