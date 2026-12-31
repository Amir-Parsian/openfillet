"""Flow analysis (CFD) tools: analyze_flow and flow_results.

``analyze_flow`` solves the steady flow of air, water or another fluid around a part (a part in a
stream: drag, lift, the pressure on it) or through one (the fluid's volume with inlets and outlets:
pressure drop, how the flow divides). The part is triangulated, OpenFOAM's ``blockMesh`` and
``snappyHexMesh`` cut a hex mesh around the surface and ``simpleFoam`` solves it; the programs are
run directly, so no analysis objects are added to the document. Everything between the programs
(the case's dictionaries, reading the mesh and the fields, the forces and pressures, when the flow
has settled) lives in :mod:`openfillet.cfd` without FreeCAD; the plots in
:mod:`openfillet.scene.flow_plot`.

The result summary is stored on the analysed object (``CopilotFlow``, a hidden JSON string) so
``flow_results`` can report it later, and says when the part has changed since. In the web app the
pressure on the walls is also kept for the 3D view. See docs/cfd.md.
"""

from __future__ import annotations

import base64
import datetime
import json
import os
import shutil
import tempfile
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

from ..cfd import analysis, fluids, openfoam, results, selfcheck
from ..cfd import geometry as geo
from ..cfd.case import (
    AROUND, DEFAULT_FINENESS, FINENESS, GROUNDS, PART, THROUGH, WALL, Fineness, Opening, Setup, plan_passage,
    plan_tunnel, turbulent_flow,
)
from . import materials as mat
from .fc import FreeCADContext, document_shape
from .fem_tools import VIEW_STATE, VIEWS, _vec, face_numbers, fingerprint
from .io_tools import resolve_path
from .registry import ToolError, ToolOutput, ToolRegistry, array, enum, num, string, vec3

PROP_RESULT = "CopilotFlow"
PLOT_SIZE = (960, 640)
PLOT_TIME_LIMIT = 90.0
PLOTS = ["speed", "pressure", "surface_pressure", "none"]
TURBULENCE = ["auto", "laminar", "k-omega-sst"]
MM = 0.001  # the document's millimetres in the solver's metres
MACH_WARN, MACH_STOP = 0.3, 0.7
TRANSITION = (0.6, 2.0)  # around the laminar limit by these factors the flow could be either
Y_PLUS_COARSE = 300.0
SMOOTH_SHARE = 0.5  # of a part's surface smoothly curved: nothing fixes where the flow separates
SMOOTH_REYNOLDS = 4e5  # above it the layer of fluid at a rounded body's wall is turbulent, as the model assumes

SMOOTH_BODY = ("most of this shape is smoothly curved, so its drag depends on where the flow separates from the "
               "surface. The turbulence model takes the layer of fluid at the wall as turbulent, as it is at very "
               "high Reynolds numbers (above about 400000 for a sphere or a cylinder); at this Reynolds number "
               "the real flow separates earlier and the drag is higher, up to several times. Take this drag as "
               "a lower bound, and use it to compare similar shapes")

ACCURACY = {
    AROUND: "steady flow on a mesh without wall layers: good for comparing designs and for sharp-edged shapes "
            "(drag typically within 10 to 20 %). The drag of smooth rounded shapes (spheres, cylinders, streamlined "
            "bodies) depends on where the flow separates, which this model places only roughly, and can be off by "
            "much more",
    THROUGH: "steady flow on a mesh without wall layers: pressure drop typically within 10 to 20 %; good for "
             "comparing designs. Give the inlet and the outlet a straight run (a few diameters) when the real "
             "part has one",
}


def _cancelled(ctx: FreeCADContext) -> bool:
    """Whether the user pressed Stop: the turn's CancelToken in ctx.state["cancel"] (see web/service.py)."""
    state = getattr(ctx, "state", None)
    token = state.get("cancel") if isinstance(state, dict) else None
    return bool(getattr(token, "cancelled", False))


def _is_mesh(obj: Any) -> bool:
    return obj.TypeId.startswith("Mesh::") or (getattr(obj, "Shape", None) is None and hasattr(obj, "Mesh"))


def _positive(a: Dict[str, Any], key: str, what: str) -> float:
    try:
        value = float(a[key])
    except (KeyError, TypeError, ValueError):
        raise ToolError("%s needs '%s' (%s)" % (a.get("_where", "analyze_flow"), key, what))
    if not value > 0.0:
        raise ToolError("'%s' must be positive (%s), got %g" % (key, what, value))
    return value


@dataclass
class Prepared:
    """A part made ready for the solver."""

    setup: Setup
    surface: Dict[str, List[geo.Tri]]  # region -> triangles, metres, in the solver's axes
    frame: geo.Frame  # the solver's axes in the document
    lo: geo.Vec  # the surface's bounding box in the solver's axes
    hi: geo.Vec
    fingerprint: List[float]
    info: Dict[str, Any] = field(default_factory=dict)  # for the result
    warnings: List[str] = field(default_factory=list)
    frontal_area: float = 0.0  # m^2
    reference_area: Optional[float] = None
    plane: Tuple[geo.Vec, geo.Vec] = ((0.0, 0.0, 0.0), (0.0, -1.0, 0.0))  # default cut: a point and the normal


# ----------------------------------------------------------------------
# the part as triangles
# ----------------------------------------------------------------------

def face_triangles(shape: Any, tolerance: float) -> List[List[geo.Tri]]:
    """Each face's triangles, in metres. The shape is triangulated as a whole first, so the faces'
    triangles meet along their shared edges."""
    shape.tessellate(tolerance)
    out: List[List[geo.Tri]] = []
    for face in shape.Faces:
        try:
            points, triangles = face.tessellate(tolerance)
        except Exception:
            points, triangles = [], []
        p = [(v.x * MM, v.y * MM, v.z * MM) for v in points]
        out.append([(p[i], p[j], p[k]) for i, j, k in triangles])
    return out


def body_triangles(obj: Any) -> Tuple[List[geo.Tri], float, float, List[float]]:
    """A part for the flow around it: (triangles in metres, area in m^2, volume in m^3, fingerprint).
    Solids and closed meshes (an imported STL) both do."""
    if _is_mesh(obj):
        mesh = obj.Mesh
        if not mesh.CountFacets:
            raise ToolError("%s is an empty mesh" % obj.Label)
        if not mesh.isSolid():
            raise ToolError("%s is a mesh with open edges; the flow needs a closed surface. Close it with "
                            "repair_mesh first" % obj.Label)
        points, facets = mesh.Topology
        p = [(v.x * MM, v.y * MM, v.z * MM) for v in points]
        box = mesh.BoundBox
        mark = [int(mesh.CountFacets), round(float(mesh.Volume), 3), round(float(mesh.Area), 3),
                round(box.XLength, 3), round(box.YLength, 3), round(box.ZLength, 3)]
        return [(p[i], p[j], p[k]) for i, j, k in facets], mesh.Area * 1e-6, abs(mesh.Volume) * 1e-9, mark
    if getattr(obj, "Shape", None) is None:
        raise ToolError("%s has no shape to analyse" % obj.Label)
    shape = document_shape(obj)
    if shape.isNull() or not shape.Solids:
        raise ToolError("%s is not a solid; the flow around a part needs a closed solid (thicken a surface "
                        "first; check_geometry shows what it is)" % obj.Label)
    mark = fingerprint(shape)  # before triangulating: a triangulated shape's bounding box is another
    tolerance = max(shape.BoundBox.DiagonalLength * 0.0005, 1e-5)
    triangles = [t for face in face_triangles(shape, tolerance) for t in face]
    if not triangles:
        raise ToolError("%s could not be triangulated" % obj.Label)
    return triangles, shape.Area * 1e-6, shape.Volume * 1e-9, mark


def interior_point(shape: Any) -> geo.Vec:
    """A point well inside a solid (mm): of a grid of points over its bounding box, the one farthest
    from its faces."""
    import FreeCAD  # type: ignore
    import Part  # type: ignore

    box = shape.BoundBox
    skin = Part.Compound(shape.Shells) if len(shape.Shells) != 1 else shape.Shells[0]
    for n in (7, 15):
        best: Optional[Tuple[float, Any]] = None
        for i in range(n):
            for j in range(n):
                for k in range(n):
                    p = FreeCAD.Vector(box.XMin + (i + 0.47) / n * box.XLength, box.YMin + (j + 0.53) / n * box.YLength,
                                       box.ZMin + (k + 0.49) / n * box.ZLength)
                    if not shape.isInside(p, 1e-7, False):
                        continue
                    d = Part.Vertex(p).distToShape(skin)[0]
                    if best is None or d > best[0]:
                        best = (d, p)
        if best is not None and best[0] > 1e-6:
            return (best[1].x, best[1].y, best[1].z)
    raise ToolError("no point inside the fluid volume was found; is the solid very thin, or not closed?")


# ----------------------------------------------------------------------
# flow around a part
# ----------------------------------------------------------------------

def prepare_around(obj: Any, a: Dict[str, Any], fluid: fluids.Fluid, fineness: Fineness) -> Prepared:
    for key in ("inlets", "outlets"):
        if a.get(key):
            raise ToolError("'%s' belongs to flow='through' (a fluid volume with openings); the flow around a "
                            "part takes 'speed' and 'direction'" % key)
    speed = _positive(a, "speed", "the stream's speed in m/s")
    direction = _vec(a.get("direction") or [1.0, 0.0, 0.0], "direction")
    up = _vec(a["up"], "up") if a.get("up") else None
    try:
        frame = geo.flow_frame(direction, up)
    except ValueError as exc:
        raise ToolError(str(exc))
    ground = a.get("ground") or "none"
    if ground not in GROUNDS:
        raise ToolError("ground is one of %s" % ", ".join(GROUNDS))
    clearance = float(a.get("ground_clearance") or 0.0) * MM
    if clearance < 0:
        raise ToolError("ground_clearance cannot be negative")
    if clearance and ground == "none":
        raise ToolError("ground_clearance needs a ground: ground='fixed' or 'moving'")

    document, area, volume, mark = body_triangles(obj)
    triangles = [(geo.into(frame, t[0]), geo.into(frame, t[1]), geo.into(frame, t[2])) for t in document]
    lo, hi = geo.bounds(triangles)
    size = max(hi[k] - lo[k] for k in range(3))
    if size <= 0:
        raise ToolError("%s has no size" % obj.Label)
    frontal = geo.projected_area(triangles, 0)
    reference = None
    if a.get("reference_area") is not None:
        reference = _positive(a, "reference_area", "mm^2") * 1e-6
    plan = plan_tunnel(lo, hi, area, volume, fineness, ground, clearance)
    reynolds = speed * size / fluid.kinematic
    choice = a.get("turbulence") or "auto"
    turbulent = turbulent_flow(reynolds, AROUND) if choice == "auto" else choice == "k-omega-sst"
    centre = (0.5 * (lo[0] + hi[0]), 0.5 * (lo[1] + hi[1]), 0.5 * (lo[2] + hi[2]))
    about = centre
    if a.get("moment_about") is not None:
        about = geo.into(frame, geo.scale(_vec(a["moment_about"], "moment_about"), MM))
    setup = Setup(AROUND, fluid, turbulent, plan, speed, size, ground, [], about)
    warnings: List[str] = []
    if turbulent and setup.reynolds < SMOOTH_REYNOLDS and geo.curved_share(triangles) > SMOOTH_SHARE:
        warnings.append(SMOOTH_BODY)
    info: Dict[str, Any] = {
        "speed_m_s": speed,
        "flow_direction": [round(c, 4) for c in frame[0]],
        "lift_direction": [round(c, 4) for c in frame[2]],
        "frontal_area_mm2": analysis.sig(frontal * 1e6),
        "moment_about_mm": [round(c / MM, 3) for c in geo.out_of(frame, about)],
    }
    if reference is not None:
        info["reference_area_mm2"] = analysis.sig(reference * 1e6)
    if ground != "none":
        info["ground"] = "%s, %s" % (ground, "%g mm under the part" % (clearance / MM) if clearance
                                     else "the part stands on it")
    return Prepared(setup, {PART: triangles}, frame, lo, hi, mark, info, warnings, frontal, reference,
                    (centre, (0.0, -1.0, 0.0)))


# ----------------------------------------------------------------------
# flow through a part
# ----------------------------------------------------------------------

def parse_openings(a: Dict[str, Any], faces: int) -> List[Dict[str, Any]]:
    """The inlets and outlets as {kind, name, faces (numbers), velocity, flow_rate (m^3/s), pressure}."""
    inlets, outlets = a.get("inlets") or [], a.get("outlets") or []
    if not inlets or not outlets:
        raise ToolError("the flow through a part needs 'inlets' (faces with a velocity in m/s or a flow_rate in "
                        "L/min) and 'outlets' (faces, at a gauge pressure in Pa, 0 by default), e.g. "
                        "inlets=[{faces: ['Face3'], velocity: 2}], outlets=[{faces: ['Face5']}]")
    out: List[Dict[str, Any]] = []
    used: Dict[int, str] = {}
    for kind, items in (("inlet", inlets), ("outlet", outlets)):
        for number, item in enumerate(items, 1):
            name = "%s_%d" % (kind, number)
            where = "%ss[%d]" % (kind, number)
            if not isinstance(item, dict):
                raise ToolError("%s must be an object with 'faces'" % where)
            numbers = face_numbers(item.get("faces") or [], faces, where)
            for f in numbers:
                if f in used:
                    raise ToolError("Face%d is in both %s and %s; a face is one opening" % (f, used[f], where))
                used[f] = where
            entry: Dict[str, Any] = {"kind": kind, "name": name, "faces": numbers, "velocity": None,
                                     "flow_rate": None, "pressure": 0.0}
            if kind == "inlet":
                if item.get("pressure") is not None:
                    raise ToolError("%s: inlets take a velocity or a flow_rate, not a pressure. For a known "
                                    "pressure difference, run at an estimated flow rate and scale it: the "
                                    "pressure drop grows with about the square of the flow rate (in proportion "
                                    "to it in laminar flow)" % where)
                given = [k for k in ("velocity", "flow_rate") if item.get(k) is not None]
                if len(given) != 1:
                    raise ToolError("%s needs either 'velocity' (m/s, the mean speed over the faces) or "
                                    "'flow_rate' (L/min)" % where)
                value = _positive(dict(item, _where=where), given[0], "m/s" if given[0] == "velocity" else "L/min")
                entry[given[0]] = value if given[0] == "velocity" else value / 60000.0
            else:
                for key in ("velocity", "flow_rate"):
                    if item.get(key) is not None:
                        raise ToolError("%s: outlets take a 'pressure' (Pa, gauge), not a %s; the flow leaves "
                                        "where the pressures let it" % (where, key))
                if item.get("pressure") is not None:
                    try:
                        entry["pressure"] = float(item["pressure"])
                    except (TypeError, ValueError):
                        raise ToolError("%s: pressure must be a number (Pa, gauge)" % where)
            out.append(entry)
    return out


def default_plane(openings: Sequence[Opening]) -> Tuple[geo.Vec, geo.Vec]:
    """The cut that shows a passage best: through the main inlet's centre, containing its axis and
    the way to the largest outlet; for a straight passage, the side view."""
    inlets = [o for o in openings if o.kind == "inlet"]
    outlets = [o for o in openings if o.kind == "outlet"]
    main = max(inlets, key=lambda o: o.flow_rate or 0.0)
    leave = max(outlets, key=lambda o: o.area)
    axis = main.normal
    for other in (geo.sub(leave.centre, main.centre), leave.normal):
        size = geo.length(other)
        normal = geo.cross(axis, other)
        if size > 0 and geo.length(normal) > 0.05 * size:
            return main.centre, geo.unit(normal)
    for candidate in ((0.0, -1.0, 0.0), (1.0, 0.0, 0.0), (0.0, 0.0, 1.0)):
        if abs(geo.dot(candidate, axis)) < 0.3:
            return main.centre, candidate
    return main.centre, (0.0, -1.0, 0.0)  # pragma: no cover - one of the three is across any axis


def prepare_through(obj: Any, a: Dict[str, Any], fluid: fluids.Fluid, fineness: Fineness) -> Prepared:
    for key in ("speed", "direction", "up", "ground", "ground_clearance", "reference_area", "moment_about"):
        if a.get(key) is not None and a.get(key) != "none":
            raise ToolError("'%s' belongs to flow='around' (a part in a stream); the flow through a part is "
                            "set by its inlets and outlets" % key)
    if _is_mesh(obj):
        raise ToolError("%s is a mesh; the flow through a part needs a solid whose faces can be named as inlets "
                        "and outlets. Convert it with mesh_to_solid first" % obj.Label)
    if getattr(obj, "Shape", None) is None:
        raise ToolError("%s has no shape to analyse" % obj.Label)
    shape = document_shape(obj)
    if shape.isNull() or not shape.Solids:
        raise ToolError("%s is not a solid. The flow through a part is solved in a solid that is the fluid's "
                        "volume: the inside of the pipe or housing, not its walls" % obj.Label)
    if len(shape.Solids) > 1:
        raise ToolError("%s has %d separate solids; the fluid's volume must be one solid (fuse them with "
                        "boolean union)" % (obj.Label, len(shape.Solids)))
    specs = parse_openings(a, len(shape.Faces))
    mark = fingerprint(shape)  # before triangulating: a triangulated shape's bounding box is another
    volume, area = shape.Volume * 1e-9, shape.Area * 1e-6
    hydraulic_mm = 4.0 * shape.Volume / shape.Area
    tolerance = max(min(shape.BoundBox.DiagonalLength * 0.0005, hydraulic_mm * 0.001), 1e-5)
    per_face = face_triangles(shape, tolerance)
    for number, triangles in enumerate(per_face, 1):
        if not triangles:
            raise ToolError("Face%d of %s could not be triangulated, which would leave the fluid volume open"
                            % (number, obj.Label))

    warnings: List[str] = []
    surface: Dict[str, List[geo.Tri]] = {WALL: []}
    openings: List[Opening] = []
    taken = set()
    for spec in specs:
        triangles: List[geo.Tri] = []
        size = 0.0
        centre = [0.0, 0.0, 0.0]
        normal = [0.0, 0.0, 0.0]
        for f in spec["faces"]:
            face = shape.Faces[f - 1]
            taken.add(f)
            triangles.extend(per_face[f - 1])
            size += face.Area
            mass = face.CenterOfMass
            for k, c in enumerate((mass.x, mass.y, mass.z)):
                centre[k] += c * face.Area
            if len(face.Wires) > 1:
                warnings.append("Face%d (%s) is a ring: it looks like the end of a pipe's wall, not an opening "
                                "of the fluid. The object must be the fluid's volume, not the part around it"
                                % (f, spec["name"]))
        for t in triangles:
            n, s = geo.tri_normal_area(t)
            for k in range(3):
                normal[k] += n[k] * s
        if size <= 0:
            raise ToolError("%s has no area" % spec["name"])
        if geo.length(normal) < 1e-12:
            normal = [1.0, 0.0, 0.0]
        opening = Opening(spec["name"], spec["kind"], size * 1e-6,
                          (centre[0] / size * MM, centre[1] / size * MM, centre[2] / size * MM),
                          geo.unit(normal), None, spec["pressure"], tuple(spec["faces"]))
        if spec["kind"] == "inlet":
            opening.flow_rate = spec["flow_rate"] if spec["flow_rate"] is not None else spec["velocity"] * opening.area
            opening.pressure = None
        openings.append(opening)
        surface[opening.name] = triangles
    for number, triangles in enumerate(per_face, 1):
        if number not in taken:
            surface[WALL].extend(triangles)
    if not surface[WALL]:
        raise ToolError("every face of %s is an inlet or an outlet; the fluid needs walls" % obj.Label)

    location = geo.scale(interior_point(shape), MM)
    everything = [t for triangles in surface.values() for t in triangles]
    lo, hi = geo.bounds(everything)
    try:
        plan = plan_passage(lo, hi, area, volume, openings, fineness, location)
    except ValueError as exc:
        raise ToolError(str(exc))
    main = max((o for o in openings if o.kind == "inlet"), key=lambda o: o.flow_rate or 0.0)
    speed = (main.flow_rate or 0.0) / main.area
    reynolds = speed * main.diameter / fluid.kinematic
    choice = a.get("turbulence") or "auto"
    turbulent = turbulent_flow(reynolds, THROUGH) if choice == "auto" else choice == "k-omega-sst"
    setup = Setup(THROUGH, fluid, turbulent, plan, speed, main.diameter, "none", openings)
    return Prepared(setup, surface, geo.IDENTITY, lo, hi, mark, {}, warnings, plane=default_plane(openings))


# ----------------------------------------------------------------------
# plots
# ----------------------------------------------------------------------

def _upright(normal: Sequence[float], right: Optional[Sequence[float]]) -> geo.Vec:
    """The plane's normal turned so that the picture's up direction points up (+Z, else +Y)."""
    _u, v, n = results.plane_axes(normal, right)
    if v[2] < -1e-9 or (abs(v[2]) <= 1e-9 and v[1] < -1e-9):
        return (-n[0], -n[1], -n[2])
    return n


def slice_plot(prepared: Prepared, outcome: analysis.Outcome, origin: Sequence[float], normal: Sequence[float],
               kind: str, notes: Sequence[str]) -> Optional[bytes]:
    """PNG of a cut through the flow coloured by speed or pressure, or None when the plane misses it."""
    from ..scene.flow_plot import render_slice

    setup = prepared.setup
    around = setup.mode == AROUND
    right = (1.0, 0.0, 0.0) if around else None
    normal = _upright(normal, right)
    cells, arrows = analysis.cut_values(outcome.mesh, outcome.fields, origin, normal, right, kind,
                                        setup.fluid.density)
    if not cells:
        return None
    u_axis, v_axis, _n = results.plane_axes(normal, right)
    if around:  # the part and its wake, not the whole tunnel
        lo, hi = prepared.lo, prepared.hi
        corners = [(x, y, z) for x in (lo[0], hi[0]) for y in (lo[1], hi[1]) for z in (lo[2], hi[2])]
        us = [geo.dot(geo.sub(c, origin), u_axis) for c in corners]
        vs = [geo.dot(geo.sub(c, origin), v_axis) for c in corners]
        size = max(max(us) - min(us), max(vs) - min(vs))
        window = [min(us) - size, min(vs) - size, max(us) + size, max(vs) + size]
        for k, along in ((0, u_axis[0]), (1, v_axis[0])):  # more room downstream
            if along > 0.5:
                window[k + 2] += 2.0 * size
            elif along < -0.5:
                window[k] -= 2.0 * size
    else:
        us = [p[0] for polygon, _value in cells for p in polygon]
        vs = [p[1] for polygon, _value in cells for p in polygon]
        pad = 0.03 * max(max(us) - min(us), max(vs) - min(vs))
        window = [min(us) - pad, min(vs) - pad, max(us) + pad, max(vs) + pad]
    shown = [(value, arrow) for (polygon, value), arrow in zip(cells, arrows)
             if window[0] <= polygon[0][0] <= window[2] and window[1] <= polygon[0][1] <= window[3]]
    if not shown:
        return None
    fastest = max((arrow[0] ** 2 + arrow[1] ** 2) ** 0.5 for _value, arrow in shown)
    if kind == "pressure":
        low, high = analysis.value_range([value for value, _arrow in shown], 0.003)
        title, unit = "PRESSURE", "Pa"
    else:
        low, high = 0.0, max(max(value for value, _arrow in shown), 1e-12)
        title, unit = "SPEED", "M/S"
    return render_slice(cells, (window[0], window[1], window[2], window[3]), PLOT_SIZE[0], PLOT_SIZE[1], title,
                        unit, low, high, notes, arrows, fastest)


def wall_polygons(prepared: Prepared, outcome: analysis.Outcome) -> Tuple[List[List[geo.Vec]], List[float]]:
    """The mesh's wall faces in document millimetres, and the pressure (Pa) on each."""
    mesh, frame = outcome.mesh, prepared.frame
    polygons = [[geo.scale(geo.out_of(frame, mesh.point(i)), 1.0 / MM) for i in mesh.faces[f]]
                for f in outcome.loads.faces]
    return polygons, list(outcome.loads.pressures)


def surface_plot(prepared: Prepared, outcome: analysis.Outcome, view: str,
                 notes: Sequence[str]) -> Tuple[Optional[bytes], Optional[str]]:
    """(PNG of the walls coloured by the pressure on them, a note when it could not be drawn)."""
    from ..scene.fem_plot import render_plot
    from ..scene.flow_plot import surface_scene
    from ..scene.raster import Camera, RenderTimeout

    polygons, values = wall_polygons(prepared, outcome)
    if not polygons:
        return None, "no wall faces to plot"
    low, high = analysis.value_range(values, 0.002)
    triangles = [t for region in prepared.surface.values() for t in region]
    points, edges = geo.feature_edges(triangles)
    to_document = [geo.scale(geo.out_of(prepared.frame, p), 1.0 / MM) for p in points]
    scene = surface_scene(polygons, values, low, high, [(to_document[i], to_document[j]) for i, j in edges])
    top = max(range(len(values)), key=values.__getitem__)
    peak = geo.scale(geo.out_of(prepared.frame, outcome.loads.centres[top]), 1.0 / MM)
    try:
        return render_plot(scene, Camera.standard(view), PLOT_SIZE[0], PLOT_SIZE[1], "PRESSURE", "Pa", low, high,
                           peak, "MAX", notes, time_limit=PLOT_TIME_LIMIT), None
    except RenderTimeout:
        return None, "the plot took too long to draw and was left out"


def keep_for_view(ctx: FreeCADContext, obj: Any, prepared: Prepared, outcome: analysis.Outcome) -> None:
    """Keep the pressure on the walls for the browser's 3D view, the way a stress result is kept
    (:func:`openfillet.tools.fem_tools.view_result` hands it out)."""
    from ..scene.flow_plot import view_payload
    from ..scene.tessellate import geometry_key

    polygons, values = wall_polygons(prepared, outcome)
    if not polygons:
        return
    low, high = analysis.value_range(values, 0.002)
    payload = view_payload(polygons, values, low, high)
    if payload is None:
        return
    top = max(range(len(values)), key=values.__getitem__)
    peak = geo.scale(geo.out_of(prepared.frame, outcome.loads.centres[top]), 1.0 / MM)
    previous = ctx.state.get(VIEW_STATE) or {}
    rid = max(int(time.time() * 1000), int(previous.get("payload", {}).get("id", 0)) + 1)
    payload.update({"id": rid, "object": obj.Name, "label": obj.Label, "title": "Pressure", "unit": "Pa",
                    "peak_label": "max %s Pa" % analysis.sig(values[top], 3), "peak": [round(c, 4) for c in peak]})
    ctx.state[VIEW_STATE] = {"object": obj.Name, "geometry_key": geometry_key(obj, exact=False), "payload": payload}


# ----------------------------------------------------------------------
# the analysis
# ----------------------------------------------------------------------

def keep_path(ctx: FreeCADContext, value: Any) -> Optional[str]:
    """Where to keep the OpenFOAM case: a folder that does not exist yet, so nothing is replaced."""
    if not value:
        return None
    path = resolve_path(ctx, str(value))
    if os.path.exists(path):
        raise ToolError("keep_case: %s exists already; name a new folder (nothing is overwritten)" % path)
    if not os.path.isdir(os.path.dirname(path) or "."):
        raise ToolError("keep_case: the folder %s does not exist" % os.path.dirname(path))
    return path


def _mach(fluid: fluids.Fluid, speed: float) -> float:
    return speed / fluid.sound_speed if fluid.gas and fluid.sound_speed else 0.0


def _model(setup: Setup) -> str:
    return "turbulent (k-omega SST, wall functions)" if setup.turbulent else "laminar"


def _notes(prepared: Prepared, numbers: Dict[str, Any]) -> List[str]:
    """The line under the plot."""
    setup = prepared.setup
    name = setup.fluid.name.upper()
    if setup.mode == AROUND:
        line = "%s %g M/S   DRAG %g N" % (name, setup.speed, numbers.get("drag_n", 0.0))
        if "drag_coefficient" in numbers:
            line += "   CD %g" % numbers["drag_coefficient"]
        return [line]
    flow = sum(i["flow_l_min"] for i in numbers.get("inlets", []))
    line = "%s %g L/MIN" % (name, analysis.sig(flow, 3))
    if "pressure_drop_pa" in numbers:
        line += "   PRESSURE DROP %g Pa" % numbers["pressure_drop_pa"]
    return [line]


def analyze(ctx: FreeCADContext, a: Dict[str, Any]) -> ToolOutput:
    started = time.monotonic()
    obj = ctx.get(a["object"])
    mode = a.get("flow") or (THROUGH if a.get("inlets") or a.get("outlets") else AROUND)
    if mode not in (AROUND, THROUGH):
        raise ToolError("flow is 'around' (a part in a stream) or 'through' (a fluid volume with openings)")
    fineness = FINENESS.get(a.get("mesh") or DEFAULT_FINENESS)
    if fineness is None:
        raise ToolError("mesh is one of %s" % ", ".join(FINENESS))
    plot = a.get("plot") or "speed"
    if plot not in PLOTS:
        raise ToolError("plot is one of %s" % ", ".join(PLOTS))
    view = a.get("view") or "iso"
    if view not in VIEWS:
        raise ToolError("view is one of %s" % ", ".join(VIEWS))
    if (a.get("turbulence") or "auto") not in TURBULENCE:
        raise ToolError("turbulence is one of %s" % ", ".join(TURBULENCE))
    try:
        fluid = fluids.lookup(a.get("fluid"), a.get("temperature"), a.get("density"), a.get("viscosity"))
    except fluids.FluidError as exc:
        raise ToolError(str(exc))
    keep = keep_path(ctx, a.get("keep_case"))
    prepared = (prepare_around if mode == AROUND else prepare_through)(obj, a, fluid, fineness)
    setup = prepared.setup
    mach = _mach(fluid, setup.speed)
    if mach >= MACH_STOP:
        raise ToolError("%s at %g m/s is Mach %.2f. This analysis treats the fluid as incompressible, which holds "
                        "to about Mach %g; it cannot solve this flow" % (fluid.name, setup.speed, mach, MACH_WARN))
    origin, normal = prepared.plane  # of the picture's cut, in the solver's frame
    if a.get("section_normal") is not None:
        normal = geo.into(prepared.frame, _vec(a["section_normal"], "section_normal"))
        if geo.length(normal) < 1e-9:
            raise ToolError("section_normal has no length")
    if a.get("section_point") is not None:
        origin = geo.into(prepared.frame, geo.scale(_vec(a["section_point"], "section_point"), MM))
    install = openfoam.find()
    if install is None:
        raise ToolError(openfoam.INSTALL_HELP)

    def cancelled() -> bool:
        return _cancelled(ctx)

    workdir = tempfile.mkdtemp(prefix="openfillet_cfd_")
    folder = os.path.join(workdir, "case")
    kept: Optional[str] = None
    failed: Optional[str] = None
    try:
        try:
            selfcheck.verify(install, os.path.join(workdir, "check"), cancelled)  # once per installation
            analysis.write_case(folder, setup, prepared.surface)
            t0 = time.monotonic()
            check, version = analysis.build_mesh(install, folder, setup, fineness.mesh_timeout, cancelled)
            mesh_time = time.monotonic() - t0
            watch = analysis.monitors(setup, prepared.frontal_area)
            outcome = analysis.solve(install, folder, setup, fineness, time.monotonic() + fineness.solve_timeout,
                                     watch, cancelled)
        except openfoam.Stopped:
            failed = "the flow analysis was stopped"
        except (openfoam.FoamError, analysis.AnalysisError, results.ResultError) as exc:
            failed = "analyze_flow: %s" % exc
        if keep and os.path.isdir(folder):  # also of a run that failed: its logs say why
            try:
                shutil.move(folder, keep)
                kept = keep
            except OSError:
                kept = None
    finally:
        shutil.rmtree(workdir, ignore_errors=True)
    if failed:
        raise ToolError(failed + (". The case, with the programs' logs, is kept in %s" % kept if kept else ""))

    reynolds = setup.reynolds
    result: Dict[str, Any] = {"object": obj.Label, "flow": mode, "fluid": fluid.describe()}
    result.update(prepared.info)
    result["reynolds"] = analysis.sig(reynolds, 3)
    result["reynolds_length_mm"] = analysis.sig(setup.length / MM)
    result["flow_model"] = _model(setup)
    if mode == AROUND:
        numbers = analysis.around_numbers(setup, outcome, prepared.frame, prepared.frontal_area,
                                          prepared.reference_area)
        pressures = outcome.loads.pressures
        if pressures:
            numbers["surface_pressure_pa"] = {"min": analysis.sig(min(pressures), 3),
                                              "max": analysis.sig(max(pressures), 3)}
    else:
        numbers = analysis.through_numbers(setup, outcome, prepared.frame)
    result.update(numbers)
    result["max_speed_m_s"] = analysis.sig(outcome.max_speed, 3)
    result["settled"] = outcome.settled
    result["iterations"] = outcome.iterations
    if not outcome.settled:
        result["variation_percent"] = round(100.0 * outcome.spread, 1)
        result["averaged_over_iterations"] = outcome.averaged * analysis.BATCH
    plan = setup.mesh
    result["mesh"] = {"fineness": fineness.name, "cells": int(check.get("cells") or outcome.mesh.cells),
                      "cell_size_at_walls_mm": analysis.sig(plan.surface_cell / MM, 3)}
    for key in ("max_non_orthogonality_deg", "max_skewness"):
        if key in check:
            result["mesh"][key] = check[key]
    if setup.turbulent:
        result["mesh"]["y_plus_mean"] = round(outcome.mean["y_plus_mean"], 1)
        result["mesh"]["y_plus_max"] = round(outcome.mean["y_plus_max"], 1)
    result["solver"] = "OpenFOAM %s simpleFoam: steady, incompressible, %s" % (version or "", _model(setup))
    result["accuracy"] = ACCURACY[mode]

    warnings = list(prepared.warnings)
    if fluid.note:
        warnings.append(fluid.note)
    top_mach = _mach(fluid, max(outcome.max_speed, setup.speed))
    if top_mach > MACH_WARN:
        warnings.append("the %s reaches Mach %.2f; above about Mach %g its compression matters and this analysis "
                        "leaves it out" % (fluid.name, top_mach, MACH_WARN))
    if not outcome.settled:
        what = "drag" if mode == AROUND else "inlet pressure"
        if outcome.stopped == "time":
            warnings.append("the time allowed for this mesh setting ran out after %d iterations, before the %s had "
                            "settled; the numbers are averages over the last %d iterations and varied by %.1f %%"
                            % (outcome.iterations, what, outcome.averaged * analysis.BATCH, 100.0 * outcome.spread))
        else:
            warnings.append("the flow did not settle to a steady state in %d iterations: the %s still varied by "
                            "%.1f %%. The real flow is probably unsteady (it sheds vortices); the numbers are "
                            "averages over the last %d iterations"
                            % (outcome.iterations, what, 100.0 * outcome.spread, outcome.averaged * analysis.BATCH))
    if plan.coarsened:
        warnings.append("the mesh is coarser than mesh='%s' asks, to stay under its limit of %d cells; "
                        "a finer setting allows more" % (fineness.name, fineness.max_cells))
    if int(check.get("failed_checks") or 0):
        warnings.append("OpenFOAM's mesh check failed %d of its tests; results near the bad cells may be off"
                        % check["failed_checks"])
    limit = 1000.0 if mode == AROUND else 2300.0
    if (a.get("turbulence") or "auto") == "auto" and TRANSITION[0] * limit < reynolds < TRANSITION[1] * limit:
        warnings.append("at Reynolds number %g the flow is near the change between laminar and turbulent; it was "
                        "solved as %s. turbulence='laminar' or 'k-omega-sst' solves the other case"
                        % (analysis.sig(reynolds, 3), "turbulent" if setup.turbulent else "laminar"))
    if setup.turbulent and outcome.mean["y_plus_mean"] > Y_PLUS_COARSE:
        warnings.append("the cells at the walls are large for this speed (y+ about %d): wall friction is rough; "
                        "a finer mesh helps" % round(outcome.mean["y_plus_mean"]))
    if mode == THROUGH:
        if abs(numbers.get("flow_imbalance_percent", 0.0)) > 1.0:
            warnings.append("inflow and outflow differ by %.1f %%: the solution has not converged"
                            % numbers["flow_imbalance_percent"])
        for entry in numbers["outlets"]:
            if "backflow_share" in entry:
                warnings.append("fluid flows back in through part of %s (a recirculation reaches the opening), "
                                "which makes its pressure unreliable; extend the outlet by a few diameters of "
                                "straight run" % entry["name"])
        for o in setup.openings:
            meshed = outcome.openings[o.name].area
            if o.area > 0 and abs(meshed - o.area) > 0.05 * o.area:
                warnings.append("%s is %.0f %% %s in the mesh than in the model; use a finer mesh"
                                % (o.name, 100.0 * abs(meshed - o.area) / o.area,
                                   "smaller" if meshed < o.area else "larger"))
    if warnings:
        result["warnings"] = warnings
    if kept:
        result["case"] = kept
    elif keep:
        result["case"] = "could not be kept in %s" % keep
    result["time_s"] = {"mesh": round(mesh_time, 1), "solve": round(outcome.seconds, 1)}

    images = []
    if plot != "none":
        t0 = time.monotonic()
        notes = _notes(prepared, numbers)
        note: Optional[str] = None
        if plot == "surface_pressure":
            png, note = surface_plot(prepared, outcome, view, notes)
            what = "pressure on the walls, %s view" % view
        else:
            png = slice_plot(prepared, outcome, origin, normal, plot, notes)
            shown = geo.out_of(prepared.frame, _upright(normal, (1.0, 0.0, 0.0) if mode == AROUND else None))
            what = "%s on a cut through the flow (plane through [%s] mm, normal [%s]), arrows show the direction" % (
                plot, ", ".join("%g" % round(c / MM, 2) for c in geo.out_of(prepared.frame, origin)),
                ", ".join("%g" % round(c, 3) for c in shown))
            if png is None:
                note = "the cut plane does not pass through the flow; give section_point and section_normal"
        result["time_s"]["plot"] = round(time.monotonic() - t0, 1)
        if png:
            from ..llm.types import ImageBlock

            images.append(ImageBlock(base64.b64encode(png).decode("ascii"), "image/png"))
            result["plot"] = "%s, in the attached image" % what
        elif note:
            result["plot"] = note
    if ctx.state.get("browser_view"):
        keep_for_view(ctx, obj, prepared, outcome)
    result["time_s"]["total"] = round(time.monotonic() - started, 1)
    store_result(obj, prepared.fingerprint, result)
    return ToolOutput(result, images)


# ----------------------------------------------------------------------
# the stored result
# ----------------------------------------------------------------------

def store_result(obj: Any, mark: List[float], result: Dict[str, Any]) -> None:
    """Keep the summary on the object (a hidden property, saved in the file) for flow_results."""
    stored = dict(result)
    stored.pop("time_s", None)
    stored.pop("plot", None)
    stored["analysed_at"] = datetime.datetime.now().replace(microsecond=0).isoformat()
    stored["fingerprint"] = mark
    if PROP_RESULT not in obj.PropertiesList:
        obj.addProperty("App::PropertyString", PROP_RESULT, mat.PROP_GROUP, "Last flow analysis (JSON, set by OpenFillet)")
        try:
            obj.setPropertyStatus(PROP_RESULT, ["Hidden"])
        except Exception:  # pragma: no cover - older FreeCAD
            pass
    setattr(obj, PROP_RESULT, json.dumps(stored, sort_keys=True))


def _mark(obj: Any) -> Optional[List[float]]:
    try:
        if _is_mesh(obj):
            return body_triangles(obj)[3]
        return fingerprint(document_shape(obj))
    except Exception:
        return None


def stored_result(ctx: FreeCADContext, obj: Any) -> Dict[str, Any]:
    if PROP_RESULT not in obj.PropertiesList or not getattr(obj, PROP_RESULT):
        raise ToolError("%s has no flow analysis yet; run analyze_flow" % obj.Label)
    try:
        data = json.loads(getattr(obj, PROP_RESULT))
    except ValueError:
        raise ToolError("the stored flow analysis of %s cannot be read; run analyze_flow again" % obj.Label)
    old, now = data.pop("fingerprint", None), _mark(obj)
    data["stale"] = bool(old is not None and now is not None and old != now)
    if data["stale"]:
        data["note"] = ("the part has changed since this analysis (%s); run analyze_flow again for current results"
                        % data.get("analysed_at", "earlier"))
    return data


def register(reg: ToolRegistry) -> None:
    inlet_item = {
        "type": "object",
        "properties": {
            "faces": array({"type": "string"}, "Faces of the fluid volume the fluid enters through, e.g. ['Face3']."),
            "velocity": num("Mean speed of the fluid entering, in m/s.", exclusiveMinimum=0),
            "flow_rate": num("Or: the volume flow entering, in L/min (1 m^3/h = 16.67 L/min).", exclusiveMinimum=0),
        },
        "required": ["faces"],
    }
    outlet_item = {
        "type": "object",
        "properties": {
            "faces": array({"type": "string"}, "Faces the fluid leaves through, e.g. ['Face5']."),
            "pressure": num("Gauge pressure there in Pa (default 0: open to the surroundings). 1 bar = 100000 Pa."),
        },
        "required": ["faces"],
    }

    @reg.tool(
        "analyze_flow",
        """
        Flow analysis (CFD) of a part: the steady flow of air, water or another fluid, solved by OpenFOAM
        (a separate free program; the error says how to install it when it is missing).

        flow='around': the part stands in a stream, as in a wind or water tunnel. Give speed (m/s) and
        direction (the way the fluid moves past the part: [-1, 0, 0] for a car that drives along +X).
        Returns drag, lift and side force in N, the force and moment vectors, drag and lift
        coefficients on the frontal area, and the power the drag takes. ground='moving' puts a road
        under a vehicle, 'fixed' a floor at rest. Solids and closed meshes (an imported STL) both do.

        flow='through': the object is the FLUID's volume as one solid (the inside of the pipe, manifold,
        nozzle or housing, not its walls: model the bore, or cut the part from a block and keep the
        inside), with inlets (faces with a velocity in m/s or a flow_rate in L/min) and outlets (faces
        at a gauge pressure, 0 by default). Returns each opening's flow, speed and pressure, the pressure
        drop, the loss coefficient, how the flow divides between outlets, and the force on the walls.

        The fluid is air at 20 C unless 'fluid' names another (water, oil, a gas) or density and
        viscosity are given; laminar or turbulent flow is chosen from the Reynolds number. Returns a
        picture: a cut through the flow coloured by speed with arrows for its direction
        (plot='pressure', or 'surface_pressure' for the pressure on the walls). Takes about a minute at
        mesh='coarse', several at 'medium', far longer at 'fine'. It does not cover compressible flow
        (gases above about Mach 0.3), heat, free surfaces or moving parts; read the result's warnings
        and accuracy note before quoting numbers. The result is stored on the object (flow_results).
        """,
        {
            "object": string("Object name or label: the part in the stream, or the fluid's volume."),
            "flow": enum("around (a part in a stream) or through (a fluid volume with inlets and outlets). "
                         "Default: through when inlets are given, else around.", [AROUND, THROUGH]),
            "speed": num("Around: the stream's speed in m/s (1 km/h = 0.278 m/s).", exclusiveMinimum=0),
            "direction": vec3("Around: the way the fluid moves, in document axes (default [1, 0, 0]). Drag is "
                              "measured along it"),
            "up": vec3("Around: the lift direction (default +Z, or +Y for a stream along Z); the ground is "
                       "across it"),
            "ground": enum("Around: none (free stream, default), moving (a road passing under a vehicle at the "
                           "stream's speed) or fixed (a floor at rest, as under a building).", list(GROUNDS),
                           default="none"),
            "ground_clearance": num("Around, with a ground: the gap under the part's lowest point in mm "
                                    "(default 0: it stands on the ground).", minimum=0),
            "reference_area": num("Around: area in mm^2 for the coefficients (default: the frontal area, the "
                                  "part's shadow along the stream). A wing uses its planform area.",
                                  exclusiveMinimum=0),
            "moment_about": vec3("Around: the point in mm the moment is taken about (default: the centre of the "
                                 "part's bounding box); a hinge or an axle, for example"),
            "inlets": array(inlet_item, "Through: where the fluid enters."),
            "outlets": array(outlet_item, "Through: where it leaves."),
            "fluid": string("Fluid name (default air): %s." % ", ".join(fluids.names())),
            "temperature": num("Fluid temperature in degrees C (default 20); sets the density and viscosity of "
                               "air, water and the gases."),
            "density": num("Fluid density in kg/m^3, instead of the table's.", exclusiveMinimum=0),
            "viscosity": num("Dynamic viscosity in Pa s (water is 0.001), instead of the table's.",
                             exclusiveMinimum=0),
            "turbulence": enum("auto (default: by the Reynolds number), laminar, or k-omega-sst (turbulent).",
                               TURBULENCE, default="auto"),
            "mesh": enum("Mesh fineness: coarse (a first look, about a minute), medium (default, several "
                         "minutes), fine (closer values, can take an hour).", list(FINENESS),
                         default=DEFAULT_FINENESS),
            "plot": enum("Picture to return: speed (default) or pressure on a cut through the flow, "
                         "surface_pressure on the walls, or none.", PLOTS, default="speed"),
            "section_point": vec3("A point in mm the cut passes through (default: the part's centre, or the "
                                  "main inlet's)"),
            "section_normal": vec3("The cut plane's normal (default: a side view along the stream, or the plane "
                                   "of the inlet and outlet)"),
            "view": enum("Camera direction of a surface_pressure plot.", VIEWS, default="iso"),
            "keep_case": string("Keep the OpenFOAM case (mesh, settings, last fields, logs) in this new folder, "
                                "for ParaView or to run it further. It can be hundreds of MB."),
        },
        required=["object"],
        mutates=True,
        category="inspect",
    )
    def analyze_flow(ctx: FreeCADContext, a: Dict[str, Any]):
        return analyze(ctx, a)

    @reg.tool(
        "flow_results",
        """
        The last analyze_flow result stored on an object (saved in the document): forces and
        coefficients, or the openings' flows and pressures and the pressure drop, with the fluid, mesh,
        warnings and accuracy note, and stale=true when the part has changed since. Use it to answer
        follow-up questions without solving again.
        """,
        {"object": string("Object name or label.")},
        required=["object"],
        category="inspect",
    )
    def flow_results(ctx: FreeCADContext, a: Dict[str, Any]):
        return stored_result(ctx, ctx.get(a["object"]))
