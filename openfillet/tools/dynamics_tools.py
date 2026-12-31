"""Dynamic simulation of an assembly: what its parts do over time under gravity, motors, springs,
forces and contact.

``simulate_dynamics`` reads the assembly (each part's mass, centre of gravity and inertia from its
material, the joints with their axes, positions and limits, and the outline of each solid for
contact), hands that to :mod:`openfillet.dynamics` and reports what happened: where the joints went
and how fast, the forces in them, what a motor has to deliver, what touched what. The simulation runs
on numbers only, so the document is not changed; for the frames and the animation the parts are put
where the simulation had them and then back.

``motion_study`` (assembly_motion.py) is the kinematic counterpart: it moves a joint through a range
and checks for collisions, without time, mass or forces.
"""

from __future__ import annotations

import math
import os
import time
from typing import Any, Dict, List, Optional, Tuple

from . import assembly_api as api
from .assembly_tools import find_assembly, leaf_shape, target_of, walk
from .fc import FreeCADContext, document_shape, global_placement, root_path
from .io_tools import resolve_path
from .registry import ToolError, ToolOutput, ToolRegistry, array, boolean, enum, integer, num, object_schema, string, vec3

MAX_FRAMES = 24
MAX_SHAPES = 16  # solids of one part that collide each with their own outline; more share one
MAX_RIMS = 16  # round edges of one solid that roll on the floor
TIME_LIMIT = 60.0  # seconds of computing
MESH_TRIANGLES = 4000  # of one solid's real shape, at most if it can be done (see solid_mesh)
MESH_FINE = 0.0002  # how close to the surface its triangles stay at best, as a share of the solid's size
PLACED_PARTS = 12
CONTACT_SHAPES = ("auto", "hull", "real")  # as dynamics.scenario.CONTACT_SHAPES (not imported: it loads on use)


# ----------------------------------------------------------------------
# reading the assembly
# ----------------------------------------------------------------------

def _xyz(v) -> List[float]:
    return [float(v.x), float(v.y), float(v.z)]


def solid_mesh(solid) -> Optional[Dict[str, Any]]:
    """The surface of a solid as triangles, for contact with its real shape: {"points", "triangles",
    "tolerance"} (mm), or None when it cannot be meshed. The triangles stay within ``tolerance`` of the
    surface: MESH_FINE of the solid's size if that takes no more than MESH_TRIANGLES of them, coarser
    otherwise (a ball rolls over the triangles of a round face, so finer is smoother)."""
    size = solid.BoundBox.DiagonalLength
    if not size > 0.0:
        return None
    try:
        import MeshPart  # type: ignore
    except ImportError:
        MeshPart = None
    best = None
    tolerance = MESH_FINE * size
    for _attempt in range(6):
        try:
            if MeshPart is not None:
                mesh = MeshPart.meshFromShape(Shape=solid, LinearDeflection=tolerance, AngularDeflection=0.5,
                                              Relative=False)
                points, triangles = mesh.Topology
            else:
                points, triangles = solid.tessellate(tolerance)
        except Exception:
            break
        if not triangles:
            break
        best = (points, triangles, tolerance)
        if len(triangles) <= MESH_TRIANGLES:
            break
        tolerance *= 2.5
    if best is None:
        return None
    points, triangles, tolerance = best
    return {"points": [_xyz(p) for p in points], "triangles": [[int(i) for i in t] for t in triangles],
            "tolerance": float(tolerance)}


def solid_outline(solid, mesh: bool = False) -> Dict[str, Any]:
    """What a solid collides with: a ball as its centre and radius, anything else as the points of its
    surface (the simulation takes their convex hull) and its full circular edges (which roll). With
    ``mesh`` also the triangles of its surface (see solid_mesh), for contact with its real shape."""
    import Part  # type: ignore

    faces = solid.Faces
    if len(faces) == 1 and isinstance(faces[0].Surface, Part.Sphere):
        surface = faces[0].Surface
        if abs(faces[0].Area - 4.0 * math.pi * surface.Radius ** 2) <= 1e-6 * faces[0].Area:
            return {"sphere": [_xyz(surface.Center), float(surface.Radius)]}
    box = solid.BoundBox
    points, _triangles = solid.tessellate(max(1e-3, 0.005 * box.DiagonalLength))
    rims: List[Tuple[List[float], List[float], float]] = []
    seen = set()
    for edge in solid.Edges:
        try:
            curve = edge.Curve
            if not isinstance(curve, Part.Circle):
                continue
            if abs(abs(edge.LastParameter - edge.FirstParameter) - 2.0 * math.pi) > 1e-6:
                continue
            centre = _xyz(curve.Location if hasattr(curve, "Location") else curve.Center)
            key = tuple(round(c, 4) for c in centre) + (round(float(curve.Radius), 4),)
        except Exception:
            continue
        if key in seen:
            continue
        seen.add(key)
        rims.append((centre, _xyz(curve.Axis), float(curve.Radius)))
    rims.sort(key=lambda rim: -rim[2])
    out: Dict[str, Any] = {"points": [_xyz(p) for p in points], "rims": rims[:MAX_RIMS]}
    if mesh:
        triangles = solid_mesh(solid)
        if triangles is not None:
            out["mesh"] = triangles
    return out


def part_data(name: str, label: str, items: List[Tuple[Any, Any]], density: Optional[float] = None,
              static: bool = False, aliases: Optional[List[str]] = None, meshes: bool = False) -> Dict[str, Any]:
    """One part as the simulation takes it: its mass, centre of gravity and inertia, and the outline of
    each of its solids. ``items`` are its (object, shape in document coordinates) pairs; an object's
    material gives its density, and ``density`` (kg/m^3) that of objects without one, which the part
    then says in ``density_assumed``. With ``meshes`` each solid also comes with the triangles of its
    surface, so that it can collide with its real shape."""
    from . import materials as mat
    from .assembly_more import _matrix, _vec, combine

    bodies, shapes, weighed, assumed = [], [], True, False
    for obj, shape in items:
        try:
            assigned = mat.object_material(obj)
        except Exception:
            assigned = None
        own = assigned.density if assigned is not None and assigned.density else None
        rho = own or density
        for solid in shape.Solids:
            if rho:
                inertia = [[mat.inertia_kg_mm2(x, rho) for x in row] for row in _matrix(solid.MatrixOfInertia)]
                bodies.append((mat.mass_kg(solid.Volume, rho), _vec(solid.CenterOfMass), inertia))
                assumed = assumed or not own
            else:
                weighed = False
            shapes.append(solid_outline(solid, meshes))
    if len(shapes) > MAX_SHAPES:  # too many to test one by one: one outline around all of them
        shapes = [{"points": [p for s in shapes for p in s.get("points", [])]}]
    part: Dict[str, Any] = {"name": name, "label": label, "static": bool(static), "aliases": aliases or [],
                            "shapes": shapes, "mass": None, "cog": None, "inertia": None}
    if assumed:
        part["density_assumed"] = True
    if weighed and bodies and sum(b[0] for b in bodies) > 0.0:
        mass, cog, inertia = combine(bodies)
        part.update(mass=mass, cog=list(cog), inertia=inertia)
    else:
        box = None
        for _obj, shape in items:
            box = shape.BoundBox if box is None else box.united(shape.BoundBox)
        part["cog"] = _xyz(box.Center)  # held parts need no mass; this is where forces on them act
    return part


def read_assembly(ctx: FreeCADContext, asm, density: Optional[float] = None, meshes: bool = False) -> Dict[str, Any]:
    """The assembly as the simulation takes it (see ``dynamics.scenario``): parts and joints in
    document coordinates, mm, kg, kg mm^2 and degrees. With ``meshes`` each solid also comes with the
    triangles of its surface, so that it can collide with its real shape."""
    leaves: Dict[str, List[Tuple[Any, Any]]] = {}
    for obj, path, _qty in walk(asm):
        try:
            shape = leaf_shape(asm, path)
        except Exception:
            continue
        if shape is None or shape.isNull() or not shape.Solids:
            continue
        leaves.setdefault(path.split(".", 1)[0], []).append((obj, shape))
    grounded = {p.Name for p in api.grounded(asm)}
    parts: List[Dict[str, Any]] = []
    without_solid: List[str] = []
    for comp in api.components(asm):
        if comp.Name not in leaves:
            without_solid.append(comp.Label)
            continue
        source = target_of(comp)
        parts.append(part_data(comp.Name, comp.Label, leaves[comp.Name], density, comp.Name in grounded,
                               sorted({source.Name, source.Label} - {comp.Name, comp.Label}), meshes))

    App = ctx.App
    joints: List[Dict[str, Any]] = []
    equations: Optional[Dict[str, Dict[str, Any]]] = None
    for joint in api.joints(asm):
        kind = api.joint_type(joint)
        a, b = api.joint_parts(asm, joint)
        item: Dict[str, Any] = {"name": joint.Name, "label": joint.Label, "type": kind,
                                "a": a.Name if a is not None else None, "b": b.Name if b is not None else None,
                                "active": api.is_active(joint)}
        try:
            frame = api.jcs_global(asm, joint, 1)
            item["point"] = _xyz(frame.Base)
            item["axis"] = _xyz(frame.Rotation.multVec(App.Vector(0, 0, 1)))
            if kind in api.ANGLE_LIMIT_JOINTS:
                item["angle"] = api.joint_angle(asm, joint)
            if kind in api.LENGTH_LIMIT_JOINTS:
                item["length"] = api.joint_length(asm, joint)
            item["limits"] = api.get_limits(joint)
            if kind in COUPLED or kind in MATED:
                frame = api.jcs_global(asm, joint, 2)
                item["point_b"] = _xyz(frame.Base)
                item["axis_b"] = _xyz(frame.Rotation.multVec(App.Vector(0, 0, 1)))
            if kind in MATED:
                item.update(_mate(asm, joint, kind))
            elif kind == "Screw":
                item["pitch"] = api._number(joint.Distance)
            elif kind in COUPLED:
                item["radius"] = abs(api._number(joint.Distance))
                item["radius_b"] = abs(api._number(getattr(joint, "Distance2", 0.0)))
                item["hypoid"] = api.is_hypoid(joint)
                if item["active"]:
                    if equations is None:
                        equations = _coupling_equations(asm)
                    item.update(equations.get(joint.Name) or {"problem": "nothing it couples can move"})
        except Exception:
            item["active"] = False  # a joint whose references are broken holds nothing
        joints.append(item)
    return {"parts": parts, "joints": joints, "without_solid": without_solid}


COUPLED = ("Gears", "Belt", "RackPinion", "Screw")
MATED = ("Distance", "Parallel", "Perpendicular", "Angle")
# a distance joint by what its two references are: what the simulation holds, and whether the second
# reference is the line or the face the first one keeps its distance from
DISTANCES = {("point", "point"): ("distance", False), ("line", "line"): ("lines", False),
             ("plane", "plane"): ("plane", False), ("plane", "point"): ("point_plane", False),
             ("point", "plane"): ("point_plane", True), ("plane", "line"): ("line_plane", False),
             ("line", "plane"): ("line_plane", True), ("line", "point"): ("point_line", False),
             ("point", "line"): ("point_line", True)}


def _coupling_equations(asm) -> Dict[str, Dict[str, Any]]:
    """What each gears, belt and rack-and-pinion joint says about the joints it couples (see
    assembly_motion.coupling_equations), by joint name."""
    from .assembly_motion import coupling_equations

    out: Dict[str, Dict[str, Any]] = {}
    try:
        found = coupling_equations(asm)
    except ToolError as exc:
        return {j.Name: {"problem": str(exc)} for j in api.joints(asm) if api.joint_type(j) in COUPLED}
    for item in found:
        entry: Dict[str, Any] = {"terms": [{"joint": j, "coef": c, "motion": motion, "part": part}
                                           for j, c, motion, part in item["terms"]]}
        for key in ("problem", "ratio", "relative_to"):
            if item.get(key) is not None:
                entry[key] = item[key]
        out[item["name"]] = entry
    return out


def element_shape(asm, ref):
    """The vertex, edge or face a joint reference names, in document coordinates (None: a whole part,
    an origin axis or plane, or a reference that no longer resolves)."""
    import Part  # type: ignore

    if not ref or len(ref) != 2 or ref[0] is None or not ref[1] or not api.ref_element(ref):
        return None
    root, sub = root_path(asm)
    path = str(ref[1][0])
    part = api.ref_part(asm, ref)
    tries = []
    if ref[0] is not asm and ref[0].Name != asm.Name:
        tries.append(sub + ref[0].Name + "." + path)
    else:
        tries.append(sub + path)
    if part is not None:
        tries.append(sub + part.Name + "." + api.ref_element(ref))
    for name in tries:
        try:
            el = Part.getShape(root, name, needSubElement=True)
        except Exception:
            continue
        if el is not None and not el.isNull() and el.ShapeType in ("Vertex", "Edge", "Face"):
            return el
    return None


def element_kind(el) -> str:
    """"point", "line" or "plane" for a vertex, a straight edge and a flat face; otherwise what it is, in
    words."""
    if el is None:
        return "a whole part or an origin element"
    if el.ShapeType == "Vertex":
        return "point"
    if el.ShapeType == "Edge":
        name = type(el.Edges[0].Curve).__name__
        return "line" if name in ("Line", "LineSegment") else {
            "Circle": "a circle", "ArcOfCircle": "a circle", "Ellipse": "an ellipse",
            "BSplineCurve": "a curved edge"}.get(name, "a curved edge")
    name = type(el.Faces[0].Surface).__name__
    return "plane" if name == "Plane" else {
        "Cylinder": "a cylinder", "Cone": "a cone", "Sphere": "a sphere", "Toroid": "a torus"}.get(name, "a curved face")


def _mate(asm, joint, kind: str) -> Dict[str, Any]:
    """What the simulation holds for a distance, parallel, perpendicular or angle joint ("mate"), or why
    it cannot ("problem")."""
    if kind != "Distance":
        # the Z axes of the joint's two coordinate systems: parallel, at 90 degrees, or at the joint's angle
        return {"mate": "parallel" if kind == "Parallel" else "angle"}
    kinds = [element_kind(element_shape(asm, getattr(joint, "Reference%d" % side, None))) for side in (1, 2)]
    found = DISTANCES.get((kinds[0], kinds[1]))
    if found is None:
        words = {"point": "a vertex", "line": "a straight edge", "plane": "a flat face"}
        return {"problem": "between %s and %s" % (words.get(kinds[0], kinds[0]), words.get(kinds[1], kinds[1]))}
    return {"mate": found[0], "swap": found[1]}


def joint_faces(asm, joint, part) -> List[str]:
    """The faces of ``part`` a joint acts on, as names in the part's own shape (the one analyze_stress
    analyses): the face the joint references, or for a round edge (the rim of a hole or of a shaft) the
    round faces that end in it. Empty when the reference is a vertex, a straight edge or nothing that
    can be found on the part."""
    side = 1 if api.ref_part(asm, getattr(joint, "Reference1", None)) is part else 2
    if api.ref_part(asm, getattr(joint, "Reference%d" % side, None)) is not part:
        return []
    try:
        el = element_shape(asm, getattr(joint, "Reference%d" % side))
        shape = document_shape(part)
        if el is None or shape is None or shape.isNull():
            return []
        tol = 1e-6 * max(1.0, shape.BoundBox.DiagonalLength)
        if el.ShapeType == "Face":
            return ["Face%d" % (n + 1) for n, f in enumerate(shape.Faces)
                    if abs(f.Area - el.Area) <= tol * max(1.0, el.Area)
                    and f.CenterOfMass.distanceToPoint(el.CenterOfMass) <= tol][:1]
        if el.ShapeType != "Edge" or type(el.Edges[0].Curve).__name__ not in ("Circle", "ArcOfCircle"):
            return []
        out = []
        for n, f in enumerate(shape.Faces):
            if type(f.Surface).__name__ == "Plane":
                continue
            if any(abs(e.Length - el.Length) <= tol and e.CenterOfMass.distanceToPoint(el.CenterOfMass) <= tol
                   for e in f.Edges):
                out.append("Face%d" % (n + 1))
        return out
    except Exception:
        return []


def fill_faces(asm, model: Dict[str, Any], part_name: str) -> None:
    """Give each joint of the part its faces on that part ("faces_a" or "faces_b", see joint_faces)."""
    part = asm.Document.getObject(part_name)
    if part is None:
        return
    for item in model["joints"]:
        for side in ("a", "b"):
            if item.get(side) == part_name:
                joint = asm.Document.getObject(item["name"])
                item["faces_" + side] = joint_faces(asm, joint, part) if joint is not None else []


def moved_placement(App, base, start, rotation, shift):
    """Where a part is after the simulation turned it by ``rotation`` (a quaternion) and moved it by
    ``shift`` (mm) in document coordinates; ``base`` is the assembly's placement, ``start`` the part's
    own."""
    move = App.Placement(App.Vector(*shift), App.Rotation(*rotation))
    return base.inverse().multiply(move).multiply(base).multiply(start)


def _target(ctx: FreeCADContext, path: Optional[str], extension: str, what: str, overwrite: bool) -> Optional[str]:
    if not path:
        return None
    full = resolve_path(ctx, path)
    if os.path.splitext(full)[1].lower() != extension:
        raise ToolError("%s is written as a %s file" % (what, extension))
    if os.path.exists(full) and not overwrite:
        raise ToolError("%s already exists; set overwrite=true to replace it" % full)
    return full


def _write(path: str, data: bytes) -> None:
    folder = os.path.dirname(path)
    if folder and not os.path.isdir(folder):
        os.makedirs(folder, exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(data)


# ----------------------------------------------------------------------
# the tool
# ----------------------------------------------------------------------

def register(reg: ToolRegistry) -> None:
    joint_schema = object_schema({
        "joint": string("The joint (name or label)."),
        "motion": enum("Cylindrical joints: which of its two motions this entry is about.", ["turn", "slide"]),
        "speed": num("Motor: hold this speed (deg/s, or mm/s for a sliding joint)."),
        "ramp": num("Seconds over which the motor reaches 'speed' (default 0: it starts at that speed).", minimum=0),
        "move_to": num("Motor: move to this position (deg or mm, the joint's 'position'), starting and stopping "
                       "gently."),
        "move_time": num("Seconds the move takes (default: the duration)."),
        "torque": num("Constant torque about the joint axis on its second part (N m). Turning joints."),
        "force": num("Constant force along the joint axis on its second part (N). Sliding joints."),
        "stiffness": num("Spring in the joint: N m/deg (turning) or N/mm (sliding).", minimum=0),
        "rest": num("Position at which that spring is relaxed (deg or mm; default: where the joint is now)."),
        "damping": num("Damper in the joint: N m s/deg or N s/mm.", minimum=0),
        "friction": num("Dry friction in the joint: N m or N.", minimum=0),
        "initial_speed": num("Speed at the start (deg/s or mm/s)."),
    }, required=["joint"])
    force_schema = object_schema({
        "part": string("The part the force acts on."),
        "force": vec3("Force (N, document coordinates)"),
        "torque": vec3("Torque (N m)"),
        "at": vec3("Point of the force (mm; default: the part's centre of gravity)"),
        "from": num("Acts from this time (s, default 0).", minimum=0),
        "to": num("Until this time (s; default: to the end)."),
        "follow": boolean("The force turns with the part (a thruster) instead of keeping its direction."),
    }, required=["part"])
    spring_schema = object_schema({
        "name": string("A name for the report."),
        "a": string("Part at one end (omit for a fixed point in space)."),
        "point_a": vec3("That end (mm; default: the part's centre of gravity)"),
        "b": string("Part at the other end."),
        "point_b": vec3("The other end (mm)"),
        "stiffness": num("N/mm.", minimum=0),
        "damping": num("N s/mm.", minimum=0),
        "free_length": num("Length at which the spring is relaxed (mm; default: its length now).", minimum=0),
        "force": num("A constant force pushing the ends apart (N; negative pulls): a gas strut, an actuator."),
    })
    velocity_schema = object_schema({
        "part": string("The part."),
        "linear": vec3("Velocity of its centre of gravity (mm/s)"),
        "angular": vec3("Angular velocity (deg/s)"),
    }, required=["part"])

    @reg.tool(
        "simulate_dynamics",
        """
        Simulate an assembly over time as rigid bodies: gravity, motors, springs, dampers, forces, joint
        limits and friction, a floor and contact between parts ("does the arm reach 90 degrees in 0.5 s
        with a 2 N m motor?", "what torque holds the lid?", "where does it land?", "does the pin drop
        into the hole?"). Masses come from the parts' materials (set_material) or 'density'; grounded
        parts stay put, parts joined by fixed joints move as one, and revolute, slider, cylindrical and
        ball joints move with their limits as stops. Gears, belts, racks and screws couple their joints
        (torque goes both ways, no losses); distance, parallel, perpendicular and angle joints hold
        what they hold now. With contacts, parts with holes, pockets, hollows or inside corners collide
        with their real shape and convex parts as their hull (contact_shape; the result's
        contact_shapes says which part collided as what and why). Returns each joint's travel and
        speed, the force in it, what a motor delivers (torque or force, power, work), what each
        coupling transmits (tooth force where the radii give it), contacts, events with their times,
        and a time series; csv writes every sample, frames an image, path a GIF. loads_on returns the
        forces on one part at its worst moment, ready for analyze_stress. The document is left as it
        was. motion_study is the kinematic check (collisions over a joint's range, no time or forces).
        """,
        {
            "assembly": string("Assembly name (default: the document's only assembly)."),
            "duration": num("Seconds to simulate (default 2).", default=2.0, minimum=0.001, maximum=600),
            "steps": integer("Samples reported over the duration (default 100).", default=100, minimum=1, maximum=2000),
            "joints": array(joint_schema, "Motors, loads, springs, dampers, friction and starting speeds of joints. "
                                          "Joints not listed move freely."),
            "forces": array(force_schema, "Forces and torques on parts."),
            "springs": array(spring_schema, "Springs, dampers and struts between two points."),
            "velocities": array(velocity_schema, "Starting velocities of parts."),
            "gravity": vec3("Gravity (m/s^2; default [0, 0, -9.80665]; [0, 0, 0] for none)"),
            "floor": num("Height (Z, mm) of a floor the parts land on and rest on."),
            "contacts": boolean("Parts collide with each other, not only with the floor (as what: see "
                                "contact_shape).", default=False),
            "contact_shape": enum("What parts collide as. auto (default): the real shape, holes and hollows "
                                  "included, for a part whose convex hull is more than 2 % empty or lies in "
                                  "another part at the start, the convex hull for the rest. hull: every part "
                                  "as its convex hull (fastest; a hole is filled in). real: every part as "
                                  "its real shape. Balls are exact balls in each.", list(CONTACT_SHAPES),
                                  default="auto"),
            "real_shapes": array({"type": "string"}, "Parts that collide with their real shape whatever "
                                                     "contact_shape says (a plate with a small hole that auto "
                                                     "leaves as a hull)."),
            "hull_shapes": array({"type": "string"}, "Parts that collide as their convex hull whatever "
                                                     "contact_shape says."),
            "friction": num("Friction coefficient of floor and contacts (default 0.5).", default=0.5, minimum=0),
            "restitution": num("Bounce: 0 none (default) to 1 fully elastic.", default=0.0, minimum=0, maximum=1),
            "hold": array({"type": "string"}, "Parts to keep in place, besides the grounded ones."),
            "ignore_joints": array({"type": "string"}, "Joints to leave out (one the simulation refuses: a "
                                                       "distance joint on a round face, a coupling it cannot "
                                                       "follow)."),
            "until": object_schema({"joint": string("The joint."), "value": num("Position (deg or mm)."),
                                    "motion": enum("Cylindrical joints.", ["turn", "slide"])},
                                   required=["joint", "value"]),
            "stop_at_rest": boolean("End the run when everything has come to rest.", default=False),
            "loads_on": string("A part (name or label): also return every force and moment on it at one moment "
                               "(part_loads, in the part's own coordinates, with a balance check) and the same as "
                               "analyze_stress_arguments."),
            "loads_at": num("With loads_on: the time (s) to take the loads at. Default: the moment of the largest "
                            "joint force on the part.", minimum=0),
            "density": num("Density (kg/m^3) for parts without a material, e.g. 7850 for steel.", minimum=0),
            "time_step": num("Integration step (ms). Default: 1 ms or less, chosen from the speeds and springs.",
                             minimum=0.001, maximum=50),
            "report": integer("Rows of the time series in the result (default 10).", default=10, minimum=2, maximum=50),
            "csv": string("Write every sample (joints, forces, part positions, energy) to this .csv file."),
            "frames": integer("Moments to render as one image (0-%d)." % MAX_FRAMES, default=0, minimum=0,
                              maximum=MAX_FRAMES),
            "view": enum("Camera for the frames.", ["iso", "front", "back", "top", "bottom", "left", "right"],
                         default="iso"),
            "path": string("Write an animated .gif here (12 frames unless 'frames' is set)."),
            "overwrite": boolean("Replace existing files.", default=False),
        },
        category="assembly",
    )
    def simulate_dynamics(ctx: FreeCADContext, a: Dict[str, Any]):
        from ..dynamics.engine import SimulationError
        from ..dynamics.scenario import Scenario

        started = time.time()
        asm = find_assembly(ctx, a.get("assembly"))
        gif_path = _target(ctx, a.get("path"), ".gif", "the animation", bool(a["overwrite"]))
        csv_path = _target(ctx, a.get("csv"), ".csv", "the table", bool(a["overwrite"]))
        frames = int(a["frames"]) or (12 if gif_path else 0)
        # the triangles of the parts' surfaces are only needed when parts may collide with their real shape
        meshes = bool(a.get("contacts")) and (a.get("contact_shape") != "hull" or bool(a.get("real_shapes")))
        model = read_assembly(ctx, asm, a.get("density"), meshes)
        if not model["parts"]:
            raise ToolError("%s has no solid parts to simulate" % asm.Name)
        watch = None
        if a.get("loads_at") is not None and not a.get("loads_on"):
            raise ToolError("loads_at needs loads_on: the part to take the loads on")
        try:
            scenario = Scenario(model, a)
            if a.get("loads_on"):
                watch = scenario.watch(a["loads_on"], a.get("loads_at"))
                fill_faces(asm, model, watch.name)
            rec = scenario.run(TIME_LIMIT)
        except SimulationError as exc:
            raise ToolError(str(exc))
        out: Dict[str, Any] = {"assembly": asm.Name}
        out.update(scenario.report(rec, int(a["report"])))
        if watch is not None:
            out.update(watch.result())
        if model["without_solid"]:
            out["left_out"] = {"parts": model["without_solid"][:20], "why": "no solid"}

        App = ctx.App
        parts = {p.Name: p for p in api.components(asm)}
        original = {name: p.Placement for name, p in parts.items()}
        base = global_placement(asm)
        moving = [name for name in scenario.moving_parts() if name in parts]

        def placements(index: int) -> Dict[str, Any]:
            placed = dict(original)
            for name in moving:
                rotation, shift = scenario.placement(rec, name, index)
                placed[name] = moved_placement(App, base, original[name], rotation, shift)
            return placed

        last = len(rec.times) - 1
        end = placements(last)
        out["end_placements"] = [dict({"part": name}, **ctx.describe_placement(base.multiply(end[name])))
                                 for name in moving[:PLACED_PARTS]]
        if csv_path:
            _write(csv_path, scenario.csv(rec).encode("utf-8"))
            out["csv"] = csv_path
        images: List[Any] = []
        if frames and last > 0:
            from .assembly_motion import _place, _render_frames, _sheet_image, frame_steps

            picked = frame_steps(last, frames)
            size = (480, 360) if len(picked) <= 4 else (320, 240)
            try:
                rgb = _render_frames(ctx, asm, [placements(i) for i in picked], list(range(len(picked))),
                                     a["view"], size)
            finally:
                _place(parts, original)
            images = [_sheet_image(rgb, size)]
            out["frames"] = {"count": len(picked), "at_s": [round(rec.times[i], 4) for i in picked]}
            if gif_path:
                from ..scene.gif import encode_gif

                # played at the speed it happened, as far as a GIF's frame times allow
                delay = int(min(1000.0, max(40.0, 1000.0 * rec.times[-1] / max(1, len(picked) - 1))))
                _write(gif_path, encode_gif(rgb, size[0], size[1], delay_ms=delay))
                out["frames"]["gif"] = gif_path
        out["restored"] = all(p.Placement.isSame(original[name], 1e-9) for name, p in parts.items())
        out["seconds"] = round(time.time() - started, 2)
        if ctx.state.get("browser_view"):  # the web app plays the run in its 3D view
            from .simulation_view import keep_for_view

            keep_for_view(ctx, asm, scenario, rec, out)
        if images:
            return ToolOutput(out, images)
        return out
