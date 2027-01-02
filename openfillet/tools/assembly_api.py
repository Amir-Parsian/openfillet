"""Adapter for FreeCAD's Assembly workbench.

The Assembly workbench (FreeCAD 1.0+) has no stable public Python API: its joints are
Python feature objects defined in ``Mod/Assembly/JointObject.py``, and their reference
format changed after 1.0 (1.0 roots a reference at the assembly, with paths such as
``"Link001.Face3"``; later releases root it at the part, with ``"Face3"``). Everything
that touches that API lives here, so the tools in ``assembly_tools.py`` stay
version-independent.

Without the workbench (FreeCAD 0.21), an ``App::Part`` container stands in for an
assembly: parts can be added and checked, but there is no solver, so no joints.

FreeCAD and the workbench modules are imported lazily.
"""

from __future__ import annotations

import importlib
import math
from typing import Any, List, Optional, Tuple

ASSEMBLY_TYPE = "Assembly::AssemblyObject"
JOINT_GROUP_TYPE = "Assembly::JointGroup"
CONTAINER_TYPES = (ASSEMBLY_TYPE, "App::Part")

# tool name -> FreeCAD JointType
JOINT_TYPES = {
    "fixed": "Fixed",
    "revolute": "Revolute",
    "cylindrical": "Cylindrical",
    "slider": "Slider",
    "ball": "Ball",
    "distance": "Distance",
    "parallel": "Parallel",
    "perpendicular": "Perpendicular",
    "angle": "Angle",
    "rack_pinion": "RackPinion",
    "screw": "Screw",
    "gears": "Gears",
    "belt": "Belt",
}

# Joints that limits apply to (JointObject.JointUsingLimitLength / JointUsingLimitAngle, FreeCAD 1.0+).
LENGTH_LIMIT_JOINTS = ("Cylindrical", "Slider")
ANGLE_LIMIT_JOINTS = ("Revolute", "Cylindrical")
# limit name -> (enable property, value property)
LIMIT_PROPS = {
    "min_length": ("EnableLengthMin", "LengthMin"),
    "max_length": ("EnableLengthMax", "LengthMax"),
    "min_angle": ("EnableAngleMin", "AngleMin"),
    "max_angle": ("EnableAngleMax", "AngleMax"),
}

# Degrees of freedom each joint type removes (for the Gruebler estimate of what is left).
CONSTRAINED_DOF = {
    "Fixed": 6, "Revolute": 5, "Cylindrical": 4, "Slider": 5, "Ball": 3, "Distance": 1, "Parallel": 2,
    "Perpendicular": 1, "Angle": 1, "RackPinion": 1, "Screw": 1, "Gears": 1, "Belt": 1,
}

# Joints whose two coordinate systems end up parallel, so that 'aligned' / 'opposed' means something,
# and that FreeCAD's "Reverse" flips.
ORIENTED_JOINTS = ("Fixed", "Revolute", "Cylindrical", "Slider")

# Solver return codes (AssemblyObject.solve docstring).
SOLVE_ERRORS = {
    -1: "solver error",
    -2: "redundant constraints",
    -3: "conflicting constraints",
    -4: "over-constrained",
    -5: "malformed constraints",
    -6: "no part is grounded",
}


# Objects in an assembly that are not parts: origins, datums, sketches, spreadsheets.
_NOT_PARTS = ("App::Origin", "App::Line", "App::Plane", "App::Point", "App::LocalCoordinateSystem", "Sketcher::",
              "Spreadsheet::", "Part::Datum", "PartDesign::Plane", "PartDesign::Line", "PartDesign::Point",
              "PartDesign::CoordinateSystem")


def _modules():
    import JointObject  # type: ignore
    import UtilsAssembly  # type: ignore

    return JointObject, UtilsAssembly


def solver_available(doc) -> bool:
    """True if this FreeCAD has the Assembly workbench (an assembly type and its joint module)."""
    try:
        importlib.import_module("AssemblyApp")  # registers the assembly types
        _modules()
        return ASSEMBLY_TYPE in doc.supportedTypes()
    except Exception:
        return False


def supported_joint_types() -> List[str]:
    try:
        return list(_modules()[0].JointTypes)
    except Exception:
        return []


def is_container(obj) -> bool:
    return obj is not None and obj.TypeId in CONTAINER_TYPES


def has_solver(obj) -> bool:
    return obj is not None and obj.TypeId == ASSEMBLY_TYPE


# ----------------------------------------------------------------------
# structure
# ----------------------------------------------------------------------

def create(doc, label: str, gui: bool = False):
    """A new assembly (or, without the workbench, an App::Part container)."""
    if solver_available(doc):
        asm = doc.addObject(ASSEMBLY_TYPE, "Assembly")
        asm.Type = "Assembly"
        asm.newObject(JOINT_GROUP_TYPE, "Joints")
    else:
        asm = doc.addObject("App::Part", "Assembly")
    if label:
        asm.Label = label
    return asm


def joint_group(asm, create: bool = False):
    for o in getattr(asm, "Group", []) or []:
        if o.TypeId == JOINT_GROUP_TYPE:
            return o
    if create and has_solver(asm):
        return asm.newObject(JOINT_GROUP_TYPE, "Joints")
    return None


def is_joint(obj) -> bool:
    return hasattr(obj, "JointType") and hasattr(obj, "Reference1")


def is_ground(obj) -> bool:
    return hasattr(obj, "ObjectToGround")


def components(asm) -> List[Any]:
    """The assembly's direct parts: links, sub-assemblies and shapes (no joints, origins or groups)."""
    out = []
    for o in getattr(asm, "Group", []) or []:
        t = o.TypeId
        if t.startswith("Assembly::") and t.endswith("Group"):
            continue  # joint, view and BOM groups
        if t.startswith(_NOT_PARTS):
            continue
        if is_joint(o) or is_ground(o):
            continue
        if t in CONTAINER_TYPES or t in ("App::Link", "App::LinkGroup") or hasattr(o, "Shape") or t.startswith("Mesh::"):
            out.append(o)
    return out


def grounded(asm) -> List[Any]:
    group = joint_group(asm)
    if group is None:
        return []
    return [o.ObjectToGround for o in group.Group if is_ground(o) and o.ObjectToGround is not None]


def joints(asm) -> List[Any]:
    group = joint_group(asm)
    return [o for o in group.Group if is_joint(o)] if group is not None else []


def joint_type(joint) -> str:
    return str(joint.JointType)


def is_active(joint) -> bool:
    if hasattr(joint, "Suppressed"):
        return not joint.Suppressed
    return bool(getattr(joint, "Activated", True))


# ----------------------------------------------------------------------
# references
# ----------------------------------------------------------------------

def make_ref(asm, part, element: str):
    """A joint reference to ``element`` ("Face3", or "" for the part's origin) of a part of ``asm``."""
    path = "%s.%s" % (part.Name, element)
    _, utils = _modules()
    convert = getattr(utils, "getComponentReference", None)
    if convert is None:  # FreeCAD 1.0: rooted at the assembly, full path
        return [asm, [path, path]]
    comp, sub = convert(asm, asm, path)
    if comp is None:
        raise ValueError("%s is not a part of %s" % (part.Name, asm.Name))
    return [comp, [sub, sub]]


def ref_part(asm, ref) -> Optional[Any]:
    """The part of ``asm`` that a joint reference points into."""
    if not ref or len(ref) != 2 or ref[0] is None:
        return None
    root, subs = ref[0], ref[1]
    if root is not asm and root.Name != asm.Name:
        return root
    sub = subs[0] if subs else ""
    names = {o.Name for o in getattr(asm, "Group", []) or []}
    for name in sub.split("."):
        if name in names:
            return asm.Document.getObject(name)
    return None


def ref_element(ref) -> str:
    if not ref or len(ref) != 2 or not ref[1]:
        return ""
    return str(ref[1][0]).split(".")[-1]


def joint_parts(asm, joint) -> Tuple[Optional[Any], Optional[Any]]:
    return ref_part(asm, joint.Reference1), ref_part(asm, joint.Reference2)


def side_of(asm, joint, part) -> int:
    """1 or 2: which of the joint's references is on ``part`` (FreeCAD may swap them)."""
    a, b = joint_parts(asm, joint)
    if a is part:
        return 1
    if b is part:
        return 2
    return 1


# ----------------------------------------------------------------------
# joints
# ----------------------------------------------------------------------

def ground(asm, part, gui: bool = False):
    JointObject, _ = _modules()
    group = joint_group(asm, create=True)
    g = group.newObject("App::FeaturePython", "GroundedJoint")
    JointObject.GroundedJoint(g, part)
    if gui and getattr(g, "ViewObject", None) is not None:
        try:
            JointObject.ViewProviderGroundedJoint(g.ViewObject)
        except Exception:  # pragma: no cover - cosmetic
            pass
    return g


def new_joint(asm, ftype: str, label: str = "", gui: bool = False):
    JointObject, _ = _modules()
    types = list(JointObject.JointTypes)
    if ftype not in types:
        raise ValueError("this FreeCAD has no %s joint (available: %s)" % (ftype, ", ".join(types)))
    group = joint_group(asm, create=True)
    joint = group.newObject("App::FeaturePython", "Joint")
    # A joint without references undoes the assembly's last solve (JointObject.setJointConnectors), with pointers
    # to the parts solved then. A part that a rolled back step or an undo has removed since would crash FreeCAD.
    if hasattr(asm, "clearUndo"):
        asm.clearUndo()
    JointObject.Joint(joint, types.index(ftype))
    joint.Label = label or ftype
    if gui and getattr(joint, "ViewObject", None) is not None:
        try:
            JointObject.ViewProviderJoint(joint.ViewObject)
        except Exception:  # pragma: no cover - cosmetic
            pass
    return joint


def fix_in_place(asm, part_a, part_b, label: str = "", gui: bool = False, joint=None):
    """A Fixed joint (``joint``, else a new one) that holds ``part_b`` where it is now relative to
    ``part_a``: both references are the parts' origins, and b's coordinate system is detached and
    placed where a's is."""
    if joint is None:
        joint = new_joint(asm, "Fixed", label, gui)
    keep = {p.Name: p.Placement for p in (part_a, part_b)}
    connect(joint, make_ref(asm, part_a, ""), make_ref(asm, part_b, ""))
    for p in (part_a, part_b):  # connecting may have pre-positioned a part
        p.Placement = keep[p.Name]
    side_a = side_of(asm, joint, part_a)
    side_b = 3 - side_a
    setattr(joint, "Detach%d" % side_b, True)
    there = global_placement_of(asm, part_a).multiply(getattr(joint, "Placement%d" % side_a))
    setattr(joint, "Placement%d" % side_b, global_placement_of(asm, part_b).inverse().multiply(there))
    return joint


WORM_HAND_PROP = "WormHand"


def worm_hand(joint) -> str:
    """'right' or 'left': the hand of the teeth when a gears joint's axes cross without meeting (crossed
    helical gears, or a worm drive: the worm's thread hand); right if not set."""
    return "left" if str(getattr(joint, WORM_HAND_PROP, "") or "").lower() == "left" else "right"


def set_worm_hand(joint, hand: str) -> None:
    if not hasattr(joint, WORM_HAND_PROP):
        joint.addProperty("App::PropertyString", WORM_HAND_PROP, "Copilot",
                          "Hand of the teeth when this gears joint is between crossed axes (crossed helical gears, a "
                          "worm drive): right or left")
    setattr(joint, WORM_HAND_PROP, hand)


HYPOID_PROP = "Hypoid"


def is_hypoid(joint) -> bool:
    """Whether a gears joint between crossed axes is marked as hypoid gears (offset bevel gears)."""
    return bool(getattr(joint, HYPOID_PROP, False))


def set_hypoid(joint, hypoid: bool) -> None:
    if not hasattr(joint, HYPOID_PROP):
        joint.addProperty("App::PropertyBool", HYPOID_PROP, "Copilot",
                          "This gears joint is between hypoid gears (offset bevel gears), not crossed helical gears")
    setattr(joint, HYPOID_PROP, bool(hypoid))


def set_values(joint, distance: Optional[float] = None, angle: Optional[float] = None,
               distance2: Optional[float] = None) -> None:
    """The joint's own parameters: Distance (distance, pitch radius), Distance2, and Angle (degrees)."""
    if distance is not None:
        joint.Distance = float(distance)
    if distance2 is not None:
        joint.Distance2 = float(distance2)
    if angle is not None:
        if hasattr(joint, "Angle"):
            joint.Angle = float(angle)
        else:  # FreeCAD 1.0 keeps the angle joint's value (degrees) in Distance
            joint.Distance = float(angle)


def connect(joint, ref_a, ref_b) -> None:
    """Attach both references; FreeCAD pre-positions the free part and solves."""
    joint.Proxy.setJointConnectors(joint, [ref_a, ref_b])


def set_offset(joint, side: int, offset: float = 0.0, angle: float = 0.0) -> None:
    """Offset (along) and rotate (about) the Z axis of one joint coordinate system."""
    App = _app()
    setattr(joint, "Offset%d" % side, App.Placement(App.Vector(0, 0, float(offset)), App.Rotation(float(angle), 0, 0)))


def flip(joint) -> None:
    """FreeCAD's "Reverse": turn the free part over so the joint axes point the other way."""
    joint.Proxy.flipOnePart(joint)


def get_offset(joint, side: int) -> Tuple[float, float]:
    """(offset along, angle in degrees about) the Z axis of one joint coordinate system's attachment offset."""
    pl = getattr(joint, "Offset%d" % side)
    return float(pl.Base.z), float(pl.Rotation.toEuler()[0])  # (yaw, pitch, roll) in degrees


def set_type(joint, ftype: str) -> None:
    """Change a joint's type in place (FreeCAD renames a label that holds the old type's name)."""
    JointObject, _ = _modules()
    if ftype not in list(JointObject.JointTypes):
        raise ValueError("this FreeCAD has no %s joint" % ftype)
    joint.JointType = ftype


def suppress(joint, suppressed: bool) -> None:
    if hasattr(joint, "Suppressed"):
        joint.Suppressed = bool(suppressed)
    else:  # FreeCAD 1.0
        joint.Activated = not suppressed


# ----------------------------------------------------------------------
# limits
# ----------------------------------------------------------------------

def limit_kinds(ftype: str) -> List[str]:
    """The limits a joint type supports: min/max_length and/or min/max_angle."""
    out = []
    if ftype in LENGTH_LIMIT_JOINTS:
        out += ["min_length", "max_length"]
    if ftype in ANGLE_LIMIT_JOINTS:
        out += ["min_angle", "max_angle"]
    return out


def has_limits(joint) -> bool:
    return all(hasattr(joint, p) for pair in LIMIT_PROPS.values() for p in pair)


def get_limits(joint) -> dict:
    """The enabled limits of a joint: {"min_angle": -10.0, ...} (mm and degrees)."""
    out = {}
    if not has_limits(joint):
        return out
    for name in limit_kinds(joint_type(joint)):
        enable, value = LIMIT_PROPS[name]
        if getattr(joint, enable):
            out[name] = _number(getattr(joint, value))
    return out


def set_limit(joint, name: str, value: Optional[float]) -> None:
    """Enable the limit ``name`` at ``value`` (mm or degrees), or disable it with None."""
    enable, prop = LIMIT_PROPS[name]
    if value is None:
        setattr(joint, enable, False)
        return
    setattr(joint, prop, float(value))
    setattr(joint, enable, True)


def _number(value) -> float:
    """A float from a float or a FreeCAD Quantity (mm or degrees)."""
    return float(getattr(value, "Value", value))


# ----------------------------------------------------------------------
# joint position: FreeCAD's own measure (AssemblyUtils getJointCurrentValue), used by limits and motions
# ----------------------------------------------------------------------

def relative_jcs(asm, joint):
    """Placement of the second joint coordinate system in the first one's frame."""
    return jcs_global(asm, joint, 1).inverse().multiply(jcs_global(asm, joint, 2))


def joint_angle(asm, joint) -> float:
    """The angle (degrees, -180..180) of the second coordinate system's X axis about the first one's Z
    axis: the value FreeCAD's angle limits apply to."""
    App = _app()
    x = relative_jcs(asm, joint).Rotation.multVec(App.Vector(1, 0, 0))
    return math.degrees(math.atan2(x.y, x.x))


def joint_length(asm, joint) -> float:
    """The distance (mm) between the joint's two origins, negative when the second lies below the first
    along its Z axis: the value FreeCAD's length limits apply to."""
    rel = relative_jcs(asm, joint)
    p1, p2 = jcs_global(asm, joint, 1), jcs_global(asm, joint, 2)
    d = p1.Base.sub(p2.Base).Length
    return -d if rel.Base.z < 0 else d


def joint_position(asm, joint) -> dict:
    """The current angle and/or length of a revolute, cylindrical or slider joint."""
    jt = joint_type(joint)
    out = {}
    if jt in ANGLE_LIMIT_JOINTS:
        out["angle"] = joint_angle(asm, joint)
    if jt in LENGTH_LIMIT_JOINTS:
        out["length"] = joint_length(asm, joint)
    return out


class JointDriver:
    """Drives one revolute, cylindrical or slider joint to given angles or lengths, solving the assembly
    at each one, and puts everything back afterwards.

    While driving, the joint is a Fixed joint whose first coordinate system is detached (``Detach1``) and
    placed at its original placement times a transform that holds the second one at the wanted value.
    At the start that transform is the joints' current relative placement, so the Fixed joint holds the
    parts exactly where they are; each step turns it about (or moves it along) the joint's Z axis. Only
    the joint's own type, label, Detach1 and Placement1 change, and the parts' placements; ``restore()``
    puts back all of them.
    """

    def __init__(self, asm, joint, quantity: str) -> None:
        self.asm, self.joint, self.quantity = asm, joint, quantity
        self.parts = {p.Name: p.Placement for p in components(asm)}
        self.saved = (joint_type(joint), joint.Label, bool(joint.Detach1), joint.Placement1)
        self.base = joint.Placement1
        self.rel = relative_jcs(asm, joint)
        self.start = joint_angle(asm, joint) if quantity == "angle" else joint_length(asm, joint)
        self.active = False

    def drive(self, value: float) -> int:
        """Solve with the joint at ``value`` (degrees or mm, unwrapped: 270 is three quarters of a turn
        from 0). Returns the solver's code."""
        self.hold(value)
        return solve(self.asm)

    def hold(self, value: float) -> None:
        """Set the joint to hold ``value`` at the next solve (several drivers can hold their joints
        before one solve)."""
        App = _app()
        delta = float(value) - self.start
        if self.quantity == "angle":
            move = App.Placement(App.Vector(), App.Rotation(App.Vector(0, 0, 1), delta))
        else:
            move = App.Placement(App.Vector(0, 0, delta), App.Rotation())
        if not self.active:
            self.joint.Detach1 = True
            set_type(self.joint, "Fixed")
            self.active = True
        self.joint.Placement1 = self.base.multiply(move.multiply(self.rel))

    def measure(self) -> float:
        """The joint's current value, measured with its own first coordinate system (not the driven one)."""
        App = _app()
        part = ref_part(self.asm, self.joint.Reference1)
        jcs1 = global_placement_of(self.asm, part).multiply(self.base) if part is not None else self.base
        rel = jcs1.inverse().multiply(jcs_global(self.asm, self.joint, 2))
        if self.quantity == "angle":
            x = rel.Rotation.multVec(App.Vector(1, 0, 0))
            return math.degrees(math.atan2(x.y, x.x))
        d = jcs1.Base.sub(jcs_global(self.asm, self.joint, 2).Base).Length
        return -d if rel.Base.z < 0 else d

    def restore(self) -> None:
        ftype, label, detach, placement = self.saved
        if self.active:
            set_type(self.joint, ftype)
            self.joint.Label = label
            self.joint.Placement1 = placement
            self.joint.Detach1 = detach
            self.active = False
        for p in components(self.asm):
            old = self.parts.get(p.Name)
            if old is not None and not p.Placement.isSame(old, 0.0):
                p.Placement = old


def solve(asm) -> int:
    return int(asm.solve())


def is_connected(asm, part) -> bool:
    try:
        return bool(asm.isPartConnected(part))
    except Exception:
        return False


def global_placement_of(asm, part):
    """Global placement of a direct part of ``asm``."""
    App = _app()
    try:
        return App.GeoFeature.getGlobalPlacementOf(part, asm, part.Name + ".")
    except Exception:
        base = asm.getGlobalPlacement() if hasattr(asm, "getGlobalPlacement") else asm.Placement
        return base.multiply(part.Placement)


def jcs_global(asm, joint, side: int):
    """Global placement of one joint coordinate system (its Z axis is the joint axis)."""
    part = ref_part(asm, getattr(joint, "Reference%d" % side))
    local = getattr(joint, "Placement%d" % side)
    if part is None:
        return local
    return global_placement_of(asm, part).multiply(local)


def remaining_dof(asm) -> int:
    """Gruebler estimate: 6 per ungrounded part minus what each active joint removes (redundancy ignored)."""
    parts = components(asm)
    fixed = {o.Name for o in grounded(asm)}
    free = [p for p in parts if p.Name not in fixed]
    removed = sum(CONSTRAINED_DOF.get(joint_type(j), 0) for j in joints(asm) if is_active(j))
    return max(0, 6 * len(free) - removed)


def check_joint(asm, joint, tol: float = 1e-3) -> List[str]:
    """Problems with a solved joint: what its coordinate systems should satisfy but don't."""
    jt = joint_type(joint)
    p1, p2 = jcs_global(asm, joint, 1), jcs_global(asm, joint, 2)
    App = _app()
    z1, z2 = p1.Rotation.multVec(App.Vector(0, 0, 1)), p2.Rotation.multVec(App.Vector(0, 0, 1))
    x1, x2 = p1.Rotation.multVec(App.Vector(1, 0, 0)), p2.Rotation.multVec(App.Vector(1, 0, 0))
    problems = []
    if jt in ("Fixed", "Revolute", "Ball"):
        gap = p1.Base.sub(p2.Base).Length
        if gap > tol:
            problems.append("the joint points are %.4g mm apart" % gap)
    if jt in ("Fixed", "Revolute", "Cylindrical", "Slider", "Parallel"):
        if z1.cross(z2).Length > 1e-6:
            problems.append("the joint axes are %.4g deg out of line" % _angle(z1, z2, line=True))
    if jt in ("Cylindrical", "Slider"):
        d = p2.Base.sub(p1.Base)
        off = d.sub(z1 * d.dot(z1)).Length
        if off > tol:
            problems.append("the axes are %.4g mm apart" % off)
    if jt in ("Fixed", "Slider") and abs(abs(x1.dot(x2)) - 1.0) > 1e-6:
        problems.append("the parts are turned %.4g deg about the joint axis" % _angle(x1, x2, line=True))
    if jt == "Perpendicular" and abs(z1.dot(z2)) > 1e-6:
        problems.append("the axes are at %.4g deg instead of 90" % _angle(z1, z2))
    return problems


def _angle(u, v, line: bool = False) -> float:
    c = max(-1.0, min(1.0, u.dot(v) / (u.Length * v.Length or 1.0)))
    a = math.degrees(math.acos(c))
    return min(a, 180.0 - a) if line else a


def _app():
    import FreeCAD  # type: ignore

    return FreeCAD
