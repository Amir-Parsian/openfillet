"""What the page needs to build things by hand in the 3D view: previews, handles and joints.

The changes themselves are ribbon commands (``scene/ribbon.py``): the copilot's own tools, run directly.
This module only looks:

* :func:`preview` runs a command in a transaction that is rolled back and says what it would show: new
  and changed objects as triangles, parts that only moved as matrices, and what would disappear. The
  preview is therefore what the command makes, solver and all, not an imitation in the browser.
* :func:`placement_info` says whether an object can be dragged, which object then moves (a Body for its
  features), or what else decides where it is and what to do about that.
* :func:`joint_list` lists the assemblies' joints with their values, for the markers in the view and the
  form that edits them.
"""

from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional, Tuple

from ..tools import assembly_api as api
from ..tools.fc import document_shape, final_results, frame_placement, geo_parent, in_container, is_identity, placed_shape
from ..tools.registry import ToolError, ToolOutput
from .shapes import same_geometry

# The commands that have a preview: each changes the document only, within its transaction (no files, no
# programs), and is quick enough to run while the user types.
PREVIEW_TOOLS = ("create_primitive", "boolean", "pattern", "pattern_part", "transform_object", "create_assembly",
                 "add_part", "add_joint", "edit_joint", "edit_part")
# The joint types the page's form offers; the couplings (gears, belt, screw, rack) are made by asking.
MATE_TYPES = ("fixed", "revolute", "slider", "cylindrical", "ball", "distance")
MAX_TRIANGLES = 400000  # a preview is drawn coarser rather than late


# ----------------------------------------------------------------------
# previews
# ----------------------------------------------------------------------

def _matrix(pl: Any) -> List[float]:
    """A placement as a column-major 4 x 4 matrix, as the viewer's poses are."""
    rows = pl.toMatrix().A
    return [round(float(rows[r * 4 + c]), 9) for c in range(4) for r in range(4)]


def _look_at(obj: Any) -> Tuple[Any, Any]:
    """An object before the command: its shape and where that is, or a key for a mesh. The shape is kept, so
    that it is known again afterwards (see scene/shapes.py)."""
    from .tessellate import _is_mesh, geometry_key

    if _is_mesh(obj):
        return None, geometry_key(obj)
    try:
        shape, placement = placed_shape(obj)
        return (None, "") if shape.isNull() else (shape, placement)
    except Exception:
        return None, ""


def _motion(before: Tuple[Any, Any], after: Tuple[Any, Any]) -> Optional[Any]:
    """The motion that took an object from where it was to where it is now (the identity: it did not change
    at all), if its geometry is still the same; else None."""
    (was, old), (shape, new) = before, after
    if was is None or shape is None:
        return None
    try:
        motion = new.multiply(old.inverse())
        return motion if same_geometry(shape, was) or _same_after(was, motion, shape) else None
    except Exception:
        return None


def _same_after(was: Any, motion: Any, shape: Any) -> bool:
    """Whether ``motion`` takes the shape ``was`` to ``shape``: a Part primitive is built anew when it moves."""
    def close(a: float, b: float) -> bool:
        return abs(a - b) <= 1e-6 * max(1.0, abs(a), abs(b))

    if [len(x) for x in (was.Faces, was.Edges, was.Vertexes)] != [len(x) for x in (shape.Faces, shape.Edges, shape.Vertexes)]:
        return False
    if not close(was.Area, shape.Area) or not close(was.Length, shape.Length):
        return False
    pairs = [(a.Point, b.Point) for a, b in zip(was.Vertexes, shape.Vertexes)]
    pairs += [(a.CenterOfMass, b.CenterOfMass) for a, b in zip(was.Faces, shape.Faces)]
    return all((motion.multVec(a) - b).Length <= 1e-5 for a, b in pairs)


def preview(ctx: Any, tool: Any, args: Dict[str, Any]) -> Dict[str, Any]:
    """What a prepared command would do: {result, scene, moved, hidden}. ``scene`` holds the objects that
    would be new or have another shape (a mesh payload), ``moved`` the parts that would only be somewhere
    else ([{name, matrix}], from where they are shown now) and ``hidden`` the names of the objects that
    would go or be replaced. The document is as it was afterwards. Runs on the FreeCAD thread."""
    from .tessellate import build_scene, scene_objects

    before = {o.Name: _look_at(o) for o in scene_objects(ctx)}

    def look(result: Any) -> Dict[str, Any]:
        objs = scene_objects(ctx)
        changed, moved = [], []
        for obj in objs:
            old, now = before.get(obj.Name), _look_at(obj)
            if old is not None and old[0] is None and now == old:  # the same mesh
                continue
            motion = _motion(old, now) if old is not None else None
            if motion is None:
                changed.append(obj)
            elif not is_identity(motion, 1e-9):
                moved.append({"name": obj.Name, "matrix": _matrix(motion)})
        scene = build_scene(changed, MAX_TRIANGLES)
        shown = {o.Name for o in objs}
        hidden = [n for n in before if n not in shown] + [o.Name for o in changed if o.Name in before]
        if isinstance(result, ToolOutput):
            result = result.data
        return {"result": json.loads(json.dumps(result, default=str)), "scene": scene.payload(), "moved": moved,
                "hidden": hidden}

    return ctx.preview(tool, args, look)


# ----------------------------------------------------------------------
# what can be dragged
# ----------------------------------------------------------------------

def _blocked(why: str, todo: str, **more: Any) -> Dict[str, Any]:
    return dict({"movable": False, "why": why, "todo": todo}, **more)


def _joint_row(joint: Any) -> Dict[str, str]:
    return {"name": joint.Name, "label": joint.Label}


def _bound_to(obj: Any) -> List[str]:
    """The formulas that set (parts of) the object's placement: ['Placement.Base.x = Sheet.width']."""
    out = []
    for path, expression in getattr(obj, "ExpressionEngine", None) or []:
        if re.match(r"\.?(Placement|AttachmentOffset)\b", str(path)):
            out.append("%s = %s" % (str(path).lstrip("."), expression))
    return out


def _supports(obj: Any) -> str:
    """What an attached object is attached to, by label."""
    support = getattr(obj, "AttachmentSupport", None) or getattr(obj, "Support", None) or []
    names = []
    for item in support if isinstance(support, (list, tuple)) else [support]:
        target = item[0] if isinstance(item, (list, tuple)) else item
        subs = item[1] if isinstance(item, (list, tuple)) and len(item) > 1 else ()
        subs = [subs] if isinstance(subs, str) else subs
        sub = next((s for s in subs if s), "")
        names.append("%s%s" % (getattr(target, "Label", target), " (%s)" % sub if sub else ""))
    return ", ".join(names)


def placement_info(ctx: Any, name: str) -> Dict[str, Any]:
    """Whether the object can be moved by hand: {object, label, movable, shown, center, size, note} or, when
    something else decides where it is, {movable: False, why, todo, joints?}. ``object`` is what moves: the
    Body for one of its features. ``shown`` names the objects of the 3D view that move with it; ``center``
    (the middle of its box) is where the handles go."""
    from .tessellate import scene_objects

    doc = ctx.active_doc()
    obj = doc.getObject(name)
    if obj is None:
        raise ToolError("%s is not in the model any more" % name)
    notes: List[str] = []
    if obj.TypeId.startswith("PartDesign::") and obj.TypeId != "PartDesign::Body":
        body = ctx.body_of(obj)
        if body is not None:
            notes.append("%s is a feature of %s: the whole Body moves." % (obj.Label, body.Label))
            obj = body
    out: Dict[str, Any] = {"object": obj.Name, "label": obj.Label}
    out.update(_why_fixed(ctx, obj) or {"movable": True})
    if not out["movable"]:
        return out
    parent = geo_parent(obj)
    if api.has_solver(parent) and any(o is obj for o in api.grounded(parent)):
        notes.append("It is grounded: the parts joined to it follow.")
    results = [o for o in final_results(obj) if o is not obj]
    if results:
        notes.append("It is an input of %s, which changes with it." % ", ".join(o.Label for o in results[:3]))
    shown = [o for o in scene_objects(ctx) if o is obj or _inside(o, obj)]
    box = None
    for o in shown or [obj]:
        try:
            b = o.Mesh.BoundBox if o.TypeId.startswith("Mesh::") else document_shape(o).BoundBox
        except Exception:
            continue
        if box is None:
            box = b
        else:
            box.add(b)
    if box is None or not box.isValid():
        return dict(out, **_blocked("%s has no shape to take hold of" % obj.Label, "Move the part it belongs to."))
    out.update(shown=[o.Name for o in shown], center=[round(v, 6) for v in box.Center],
               size=round(box.DiagonalLength, 6), note=" ".join(notes))
    return out


def _inside(obj: Any, container: Any) -> bool:
    node = geo_parent(obj)
    while node is not None:
        if node is container:
            return True
        node = geo_parent(node)
    return False


def _why_fixed(ctx: Any, obj: Any) -> Optional[Dict[str, Any]]:
    """What decides where ``obj`` is, when that is not its own placement."""
    label = obj.Label
    node = obj
    while node is not None:  # the copies explode_assembly makes: placed by it, and made anew each time
        if getattr(node, "ExplodedFrom", "") or getattr(node, "BoardFor", ""):
            return _blocked("%s belongs to an exploded view or a board layout, which is laid out automatically" % label,
                            "Click Assemble in the ribbon, then move the part itself.")
        node = geo_parent(node)
    if api.is_joint(obj) or api.is_ground(obj) or not hasattr(obj, "Placement"):
        return _blocked("%s has no place of its own in the model" % label, "Select a part.")
    formulas = _bound_to(obj)
    if formulas:
        return _blocked("A formula places %s: %s" % (label, "; ".join(formulas[:3])),
                        "Change the formula, or clear it, in the Properties panel.")
    if str(getattr(obj, "MapMode", "Deactivated")) != "Deactivated":
        on = _supports(obj)
        sketch = obj.TypeId.startswith("Sketcher::")
        return _blocked("%s is attached%s and follows it" % (label, " to %s" % on if on else ""),
                        "Use Re-attach in the ribbon to move it over its support or to detach it." if sketch else
                        "Change its Attachment Offset in the Properties panel, or set Map Mode to Deactivated there "
                        "to detach it.")
    if obj.TypeId.startswith("PartDesign::") and obj.TypeId != "PartDesign::Body":
        return _blocked("%s is a PartDesign feature without a Body" % label, "Put it into a Body first.")
    parent = geo_parent(obj)
    if api.has_solver(parent):
        if any(o is obj for o in api.grounded(parent)):
            return None  # free to move, though newer FreeCAD locks its Placement in the property editor
        mine = [j for j in api.joints(parent) if api.is_active(j) and any(p is obj for p in api.joint_parts(parent, j))]
        if mine:
            names = ", ".join(j.Label for j in mine[:3]) + (" and %d more" % (len(mine) - 3) if len(mine) > 3 else "")
            return _blocked("%s is held by %s: the joint%s decide%s where it sits" % (
                label, names, "s" if len(mine) > 1 else "", "" if len(mine) > 1 else "s"),
                "Edit the joint (its offset, angle or faces), suppress it to move the part freely, or try the motion it "
                "allows with Hands-on.", joints=[_joint_row(j) for j in mine[:6]])
    try:
        locked = "ReadOnly" in (obj.getEditorMode("Placement") or []) or "ReadOnly" in (obj.getPropertyStatus("Placement") or [])
    except Exception:
        locked = False
    if locked:
        return _blocked("The placement of %s is read-only in this model" % label,
                        "Move the objects it is made from, or ask the copilot.")
    return None


# ----------------------------------------------------------------------
# joints
# ----------------------------------------------------------------------

def joint_list(ctx: Any) -> Dict[str, Any]:
    """The assemblies of the document with their parts and joints: {assemblies: [{name, label, shown, solver,
    parts: [names], grounded: [names], joints: [{name, label, type, a, b, a_label, b_label, point, axis,
    offset, angle, orientation, position, limits, suppressed, editable}]}]}. ``offset`` and ``angle`` mean
    what they mean for add_joint and edit_joint; points and axes are in document coordinates."""
    doc = ctx.active_doc()
    out = []
    for asm in doc.Objects:
        if not api.is_container(asm) or getattr(asm, "ExplodedFrom", ""):
            continue
        solver = api.has_solver(asm)
        if not solver:
            continue
        out.append({
            "name": asm.Name, "label": asm.Label, "solver": solver, "shown": _visible(asm),
            "parts": [p.Name for p in api.components(asm)], "grounded": [p.Name for p in api.grounded(asm)],
            "joints": [_describe_joint(ctx, asm, j) for j in api.joints(asm)],
        })
    return {"assemblies": out}


def _visible(obj: Any) -> bool:
    node = obj
    while node is not None:
        if not getattr(node, "Visibility", True):
            return False
        node = geo_parent(node)
    return True


def _describe_joint(ctx: Any, asm: Any, joint: Any) -> Dict[str, Any]:
    from ..tools import assembly_tools as tools

    jtype = tools._tool_type(api.joint_type(joint))
    out: Dict[str, Any] = {"name": joint.Name, "label": joint.Label, "type": jtype,
                           "suppressed": not api.is_active(joint), "editable": False}
    part_a, part_b = api.joint_parts(asm, joint)
    if part_a is None or part_b is None:
        out["error"] = "one of its parts is missing"
        return out
    try:
        el_a, el_b = api.ref_element(joint.Reference1), api.ref_element(joint.Reference2)
        sign = tools._axis_sign(ctx, asm, joint, 1, part_a, el_a)
        frame = api.jcs_global(asm, joint, 1)
        if in_container(asm):  # a sub-assembly: its own placement is relative to what holds it
            frame = frame_placement(geo_parent(asm)).multiply(frame)
        axis = frame.Rotation.multVec(ctx.App.Vector(0, 0, sign))
        offset, angle = api.get_offset(joint, 1)
        out.update(
            a=tools._ref_text(part_a, el_a), b=tools._ref_text(part_b, el_b), a_label=part_a.Label, b_label=part_b.Label,
            point=[round(v, 6) for v in frame.Base], axis=[round(v, 6) for v in axis],
            offset=round(sign * offset, 6) + 0.0, angle=round(sign * angle, 6) + 0.0,
            position={k: round(v, 4) + 0.0 for k, v in api.joint_position(asm, joint).items()},
            limits={k: round(v, 4) + 0.0 for k, v in api.get_limits(joint).items()}, editable=jtype in MATE_TYPES)
        if jtype == "distance":
            out["offset"] = round(api._number(joint.Distance), 6)
        if api.joint_type(joint) in api.ORIENTED_JOINTS:
            out["orientation"] = tools._orientation(asm, part_a, el_a, part_b, el_b)
    except Exception as exc:  # a reference that points nowhere any more: listed, so that it can be fixed or deleted
        out["error"] = str(exc) or type(exc).__name__
    return out
