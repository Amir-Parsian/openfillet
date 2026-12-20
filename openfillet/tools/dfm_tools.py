"""Design for manufacturing tools: check_printability and check_manufacturability.

This module reads a FreeCAD part into a :class:`~openfillet.tools.dfm.Model` (triangles per face,
cylinders, edges with their neighbouring faces, solids and cavities); the rules themselves live in
:mod:`openfillet.tools.dfm`, without FreeCAD. See ``docs/dfm.md``.
"""

from __future__ import annotations

import math
from typing import Any, Dict, List, Optional

from . import dfm
from .fc import FreeCADContext, center_of, document_shape
from .registry import ToolError, ToolRegistry, array, enum, num, string, vec3

MAX_TRIANGLES = 60000
RELATIVE_DEFLECTION = 0.0005  # of the bounding-box diagonal
MIN_DEFLECTION, MAX_DEFLECTION = 0.002, 0.05  # mm
ANGULAR_DEFLECTION = 0.25  # radians
MAX_EDGE_POINTS = 200


def _is_mesh(obj: Any) -> bool:
    return obj.TypeId.startswith("Mesh::") or (getattr(obj, "Shape", None) is None and hasattr(obj, "Mesh"))


def _v(p: Any) -> dfm.Vec:
    return (float(p.x), float(p.y), float(p.z))


def _mesh_triangles(shape: Any) -> tuple:
    """Triangles per face, meshed as a whole first so that neighbouring faces share edge points."""
    diag = shape.BoundBox.DiagonalLength
    tol = min(MAX_DEFLECTION, max(MIN_DEFLECTION, diag * RELATIVE_DEFLECTION))
    for _attempt in range(5):
        try:
            import MeshPart  # type: ignore

            mesh = MeshPart.meshFromShape(Shape=shape, LinearDeflection=tol, AngularDeflection=ANGULAR_DEFLECTION,
                                          Relative=False)
            count = int(mesh.CountFacets)
        except ImportError:  # pragma: no cover - MeshPart ships with FreeCAD
            count = len(shape.tessellate(tol)[1])
        if count <= MAX_TRIANGLES:
            break
        tol *= 2.0
    points: List[dfm.Vec] = []
    tris: List[tuple] = []
    face_of: List[int] = []
    for i, face in enumerate(shape.Faces):
        try:
            pts, ftris = face.tessellate(tol)
        except Exception:
            pts, ftris = [], []
        base = len(points)
        points.extend(_v(p) for p in pts)
        tris.extend((a + base, b + base, c + base) for a, b, c in ftris)
        face_of.extend([i] * len(ftris))
    return points, tris, face_of, tol


def _face_index_map(shape: Any) -> Dict[int, int]:
    out: Dict[int, int] = {}
    for i, f in enumerate(shape.Faces):
        try:
            out.setdefault(f.hashCode(), i)
        except Exception:  # pragma: no cover
            pass
    return out


def _index_of(face: Any, faces: List[Any], by_hash: Dict[int, int]) -> Optional[int]:
    try:
        i = by_hash.get(face.hashCode())
        if i is not None and faces[i].isSame(face):
            return i
    except Exception:  # pragma: no cover
        pass
    for i, f in enumerate(faces):
        if f.isSame(face):
            return i
    return None


def _into_face(face: Any, mid: Any, tangent: Any, step: float):
    """(normal at ``mid``, unit vector from the edge into ``face``) or None."""
    try:
        u, v = face.Surface.parameter(mid)
        n = face.normalAt(u, v)
    except Exception:
        return None
    w = n.cross(tangent)
    if w.Length < 1e-12:
        return None
    w.normalize()
    for sign in (1.0, -1.0):
        q = mid + w * (sign * step)
        try:
            uq, vq = face.Surface.parameter(q)
            if face.isPartOfDomain(uq, vq) and (face.Surface.value(uq, vq) - q).Length < step:
                return _v(n), _v(w * sign)
        except Exception:
            continue
    return None


def build_model(ctx: FreeCADContext, obj: Any) -> dfm.Model:
    """The part as the checks see it, in document coordinates (as the 3D view shows it)."""
    if _is_mesh(obj):
        return _mesh_model(obj)
    import Part  # type: ignore

    shape = document_shape(obj)
    if shape.isNull() or not shape.Faces:
        raise ToolError("%s has no faces to check" % obj.Label)
    points, tris, face_of, tol = _mesh_triangles(shape)
    mesh = dfm.TriMesh(points, tris, face_of)
    faces_list = shape.Faces
    by_hash = _face_index_map(shape)

    faces: List[Dict[str, Any]] = []
    cylinders: List[Dict[str, Any]] = []
    for i, f in enumerate(faces_list):
        kind = type(f.Surface).__name__
        rec: Dict[str, Any] = {"index": i, "type": kind, "area": float(f.Area), "normal": None}
        try:
            u0, u1, v0, v1 = f.ParameterRange
            if kind == "Plane":
                u, v = f.Surface.parameter(f.CenterOfMass)
                rec["normal"] = _v(f.normalAt(u, v))
            elif kind == "Cylinder":
                um, vm = (u0 + u1) / 2.0, (v0 + v1) / 2.0
                n = f.normalAt(um, vm)
                p = f.valueAt(um, vm)
                axis = f.Surface.Axis
                c = center_of(f.Surface)
                rel = p - c
                radial = rel - axis * rel.dot(axis)
                cylinders.append({"face": i, "radius": float(f.Surface.Radius), "axis": _v(axis), "center": _v(c),
                                  "span": min(360.0, math.degrees(u1 - u0)), "concave": n.dot(radial) < 0,
                                  "range": [float(v0), float(v1)]})
        except Exception:
            pass
        faces.append(rec)

    step = max(shape.BoundBox.DiagonalLength * 2e-4, 1e-4)
    edges: List[Dict[str, Any]] = []
    for i, e in enumerate(shape.Edges):
        if getattr(e, "Degenerated", False):
            continue
        try:
            p0, p1 = e.ParameterRange
            mid_t = (p0 + p1) / 2.0
            mid = e.valueAt(mid_t)
            tangent = e.tangentAt(mid_t)
            pts = e.discretize(Deflection=tol)
            if len(pts) > MAX_EDGE_POINTS:
                pts = e.discretize(Number=MAX_EDGE_POINTS)
        except Exception:
            continue
        line = type(e.Curve).__name__ in ("Line", "LineSegment")
        rec = {"index": i, "line": line, "length": float(e.Length), "mid": _v(mid), "points": [_v(p) for p in pts],
               "direction": dfm.unit(dfm.sub(_v(pts[-1]), _v(pts[0]))) if line else _v(tangent),
               "faces": [], "into": [], "normals": [], "concave": None}
        adj = []
        for af in shape.ancestorsOfType(e, Part.Face):
            idx = _index_of(af, faces_list, by_hash)
            if idx is not None and idx not in adj:
                adj.append(idx)
        rec["faces"] = adj
        if len(adj) == 2:
            got = [_into_face(faces_list[k], mid, tangent, step) for k in adj]
            if all(g is not None for g in got):
                (na, wa), (nb, wb) = got  # type: ignore[misc]
                rec["normals"], rec["into"] = [na, nb], [wa, wb]
                c = (dfm.dot(wb, na) + dfm.dot(wa, nb)) / 2.0
                if c > 0.087:  # sin 5 degrees
                    rec["concave"] = True
                elif c < -0.087:
                    rec["concave"] = False
        edges.append(rec)

    info: Dict[str, Any] = {"solids": len(shape.Solids), "shells": len(shape.Shells),
                            "open_shells": sum(1 for s in shape.Shells if not s.isClosed())}
    try:
        info["valid"] = bool(shape.isValid())
    except Exception:  # pragma: no cover
        info["valid"] = None
    voids = []
    for solid in shape.Solids:
        try:
            outer = solid.OuterShell
        except Exception:  # pragma: no cover
            continue
        for sh in solid.Shells:
            if sh.isSame(outer):
                continue
            try:
                vol = abs(Part.Solid(sh).Volume)
            except Exception:
                vol = 0.0
            idx = [k for k in (_index_of(f, faces_list, by_hash) for f in sh.Faces) if k is not None]
            voids.append({"volume": vol, "faces": idx})
    info["voids"] = voids
    return dfm.Model(mesh, faces, edges, cylinders, info)


def _mesh_model(obj: Any) -> dfm.Model:
    m = obj.Mesh
    points, facets = m.Topology  # in document coordinates
    if not facets:
        raise ToolError("%s is an empty mesh" % obj.Label)
    mesh = dfm.TriMesh([_v(p) for p in points], facets, [0] * len(facets))
    mi: Dict[str, Any] = {}
    for key, fn in (("closed", "isSolid"), ("non_manifold", "hasNonManifolds"), ("components", "countComponents"),
                    ("flipped", "hasNonUniformOrientedFacets")):
        try:
            mi[key] = getattr(m, fn)()
        except Exception:
            pass
    if len(facets) <= 200000:
        try:
            mi["self_intersecting"] = bool(m.hasSelfIntersections())
        except Exception:
            pass
    try:
        if mi.get("closed") and m.Volume < 0:
            mi["flipped"] = True
    except Exception:
        pass
    return dfm.Model(mesh, [], [], [], {"mesh": mi}, is_mesh=True)


def _resolve(ctx: FreeCADContext, ref: str):
    obj = ctx.get(ref)
    if getattr(obj, "Shape", None) is None and not hasattr(obj, "Mesh"):
        raise ToolError("%s has no shape to check" % obj.Name)
    return obj


def _strip_mesh_names(rep: Dict[str, Any]) -> None:
    for i in rep["issues"]:
        i["faces"], i["edges"] = [], []


def _clean(args: Dict[str, Any], keys: List[str], defaults: Dict[str, Any]) -> Dict[str, Any]:
    out = {}
    for k in keys:
        v = args.get(k)
        out[k] = defaults.get(k) if v is None else v
    return out


def register(reg: ToolRegistry) -> None:
    axes = dfm.AXIS_NAMES

    @reg.tool(
        "check_printability",
        """
        Check a part for 3D printing (FDM or SLA) and suggest a print orientation. Reports overhangs
        steeper than the limit (faces that need support), long bridges (FDM), regions that start in
        mid-air, walls thinner than the minimum (measured, with the faces on both sides), holes and pins
        below the minimum size, whether the part fits the build volume, closed/manifold geometry, and
        enclosed cavities (trapped resin in SLA). It also ranks the six axis orientations and 'largest flat
        face down' by support needed and gives the best one with the rotation that applies it.
        Returns {verdict pass|warn|fail, summary, issues [{id, check, severity error|warning|info,
        message, value, limit, unit, faces, edges, location, fix}], checks, orientation,
        suggested_orientation}. Heuristics, not a slicer: fix errors first, then warnings, and run it again.
        """,
        {
            "object": string("Object name or label (a solid, or a mesh such as an imported STL)."),
            "process": enum("FDM (filament) or SLA (resin).", ["FDM", "SLA"], default="FDM"),
            "build_direction": enum("Which of the part's directions points up from the bed: '+Z' as modelled, "
                                    "or 'auto' to check in the best orientation found.", axes + ["auto"], default="+Z"),
            "nozzle_diameter": num("FDM nozzle diameter in mm (walls thinner than this cannot print).", minimum=0.05),
            "min_wall": num("Minimum wall thickness in mm (default: two nozzle widths for FDM, 0.6 for SLA).",
                            minimum=0.01),
            "max_overhang_angle": num("Steepest overhang that prints without support, in degrees from vertical "
                                      "(default 45 for FDM, 60 for SLA).", minimum=1, maximum=89),
            "max_bridge": num("Longest flat bridge FDM prints without support, mm (default 10).", minimum=0),
            "min_feature": num("Smallest hole or pin diameter, mm (default 2 for FDM, 0.5 for SLA).", minimum=0),
            "build_volume": vec3("Printer build volume in mm (default 220 x 220 x 250 FDM, 145 x 145 x 185 SLA)"),
            "printer": string("Printer whose build volume to use instead, e.g. 'Prusa MK4', 'Bambu Lab P1S', "
                              "'Elegoo Neptune 4 Plus', 'Creality K1', 'Voron 2.4 300'."),
        },
        required=["object"],
        category="inspect",
    )
    def check_printability(ctx: FreeCADContext, args: Dict[str, Any]):
        obj = _resolve(ctx, args["object"])
        process = args.get("process") or "FDM"
        defaults = dict(dfm.PRINT_DEFAULTS[process])
        if args.get("printer"):
            from ..slicing.printers import find_printer, printer_names

            entry = find_printer(args["printer"])
            if entry is None:
                raise ToolError("unknown printer %r; known printers: %s (or give build_volume)"
                                % (args["printer"], ", ".join(printer_names())))
            if args.get("build_volume") is None:
                defaults["build_volume"] = [float(v) for v in entry.volume]
            if process == "FDM" and args.get("nozzle_diameter") is None:
                defaults["nozzle_diameter"] = entry.nozzle
        if process == "FDM":
            nozzle = args.get("nozzle_diameter") or defaults["nozzle_diameter"]
            defaults["min_wall"] = 2 * nozzle
        params = _clean(args, ["nozzle_diameter", "min_wall", "max_overhang_angle", "max_bridge", "min_feature",
                               "build_volume"], defaults)
        if process != "FDM":
            params.pop("nozzle_diameter", None)
            params.pop("max_bridge", None)
        params["process"] = process
        params["build_direction"] = args.get("build_direction") or "+Z"
        if args.get("printer"):
            params["printer"] = entry.name
        model = build_model(ctx, obj)
        issues, checks, extra = dfm.check_printability(model, params)
        shown = {k: v for k, v in params.items() if k != "process"}
        rep = dfm.report("printability", obj.Name, obj.Label, process, shown, issues, checks, **extra)
        if model.is_mesh:
            _strip_mesh_names(rep)
        return rep

    @reg.tool(
        "check_manufacturability",
        """
        Check a solid part for a manufacturing process. cnc_milling (3-axis): internal vertical corners
        sharper than the tool radius, pockets narrower than the tool or deeper than max_depth_ratio x
        their width, deep holes, hole diameters that are not standard drill sizes, walls thinner than
        min_wall, and faces a straight tool cannot reach from the allowed setup directions (undercuts),
        with the setups needed. sheet_metal: uniform thickness, bend radius against thickness, holes
        smaller than the thickness or too close to edges and bends, and for sheet_metal parts flange
        lengths, bend reliefs and cutouts near bends. injection_molding: faces without enough draft along the pull direction, undercuts for a two-part
        mould, thin and uneven walls.
        Returns the same structure as check_printability (verdict, summary, issues with faces and edges,
        checks). Heuristics on the geometry, not a CAM simulation.
        """,
        {
            "object": string("Object name or label of the solid."),
            "process": enum("Manufacturing process.", ["cnc_milling", "sheet_metal", "injection_molding"],
                            default="cnc_milling"),
            "tool_diameter": num("Smallest end mill diameter to use, mm (cnc_milling, default 6).", minimum=0.1),
            "setups": array({"type": "string", "enum": axes},
                            "Directions the tool may come from, one per setup (cnc_milling; default all six).",
                            maxItems=6),
            "max_depth_ratio": num("Largest depth / width of pockets and depth / diameter of holes "
                                   "(cnc_milling, default 4).", minimum=0.5),
            "min_wall": num("Minimum wall thickness, mm (default 1.0 milling, 0.8 moulding).", minimum=0.01),
            "pull_direction": enum("Mould opening direction (injection_molding, default +Z).", axes),
            "min_draft": num("Minimum draft angle in degrees (injection_molding, default 1).", minimum=0, maximum=30),
            "sheet_thickness": num("Sheet thickness in mm (sheet_metal; measured when omitted).", minimum=0.01),
            "min_bend_radius_ratio": num("Smallest inner bend radius as a multiple of the thickness "
                                         "(sheet_metal, default 1).", minimum=0),
        },
        required=["object"],
        category="inspect",
    )
    def check_manufacturability(ctx: FreeCADContext, args: Dict[str, Any]):
        obj = _resolve(ctx, args["object"])
        if _is_mesh(obj):
            raise ToolError("%s is a mesh; manufacturability checks need a solid (convert it to a solid first)"
                            % obj.Label)
        process = args.get("process") or "cnc_milling"
        defaults = dfm.MACHINING_DEFAULTS[process]
        model = build_model(ctx, obj)
        if not model.info.get("solids"):
            raise ToolError("%s is not a solid; check_geometry shows why" % obj.Label)
        if process == "cnc_milling":
            params = _clean(args, ["tool_diameter", "min_wall", "max_depth_ratio"], defaults)
            params["setups"] = [s for s in dfm.AXIS_NAMES if s in (args.get("setups") or dfm.AXIS_NAMES)]
            issues, checks, extra = dfm.check_milling(model, params)
        elif process == "injection_molding":
            params = _clean(args, ["pull_direction", "min_draft", "min_wall"], defaults)
            issues, checks, extra = dfm.check_molding(model, params)
        else:
            params = _clean(args, ["sheet_thickness", "min_bend_radius_ratio"], defaults)
            from .sheet_metal_tools import dfm_context

            described = dfm_context(obj)  # a sheet_metal part: read its parameters too
            if described is not None and params.get("sheet_thickness") is None:
                params["sheet_thickness"] = described[1]["thickness"]
            shape = document_shape(obj)
            faces = shape.Faces

            def distance(group: List[int], other: int) -> Optional[float]:
                try:
                    return min(faces[g].distToShape(faces[other])[0] for g in group)
                except Exception:
                    return None

            issues, checks, extra = dfm.check_sheet_metal(model, params, distance)
            if params.get("sheet_thickness") is None:
                params.pop("sheet_thickness")
            if described is not None:
                from .sheet_metal import design_checks

                more_issues, more_checks = design_checks(described[0])
                issues, checks = issues + more_issues, checks + more_checks
                extra["sheet_metal"] = described[1]
        return dfm.report("manufacturability", obj.Name, obj.Label, process, params, issues, checks, **extra)
