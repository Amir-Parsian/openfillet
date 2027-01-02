"""Feature history tools: suppress a feature, move it in its Body, set the Body's tip, re-attach a sketch.

These are the edits FreeCAD's tree offers on a feature, and the page's ribbon and design tree run
them too. Each runs in one undo transaction; a change that leaves features broken (a fillet whose
edges no longer exist after a move, a sketch attached to a face that disappeared) is rolled back
with FreeCAD's message.

Version notes: features have a ``Suppressed`` property from FreeCAD 1.0 (PartDesign features; Part
features have none in 1.0 to 26.x). Sketches are attached through ``AttachmentSupport`` from 1.0 and
``Support`` before.
"""

from __future__ import annotations

from typing import Any, Dict, List, Set

from .fc import FreeCADContext, global_placement, parse_subelements, version_tuple
from .registry import ToolError, ToolRegistry, array, boolean, enum, num, string, vec3

DRESSUP_TYPES = ("PartDesign::Fillet", "PartDesign::Chamfer", "PartDesign::Draft", "PartDesign::Thickness")
PROFILE_PROPERTIES = ("Profile", "Sections", "Spine", "AuxiliarySpine")  # what a PartDesign feature is made from
MAP_MODES = ["auto", "FlatFace", "ObjectXY", "ObjectXZ", "ObjectYZ", "Translate", "Deactivated"]
_ORIGIN_PLANES = {"xy": "XY_Plane", "xz": "XZ_Plane", "yz": "YZ_Plane", "xy_plane": "XY_Plane",
                  "xz_plane": "XZ_Plane", "yz_plane": "YZ_Plane"}


def _support_prop(obj) -> str:
    return "AttachmentSupport" if hasattr(obj, "AttachmentSupport") else "Support"


def is_solid_feature(obj) -> bool:
    """A PartDesign feature that takes part in the Body's solid (not a sketch, datum or binder)."""
    try:
        return obj.isDerivedFrom("PartDesign::Feature")
    except Exception:
        return obj.TypeId.startswith("PartDesign::") and hasattr(obj, "BaseFeature")


def can_suppress(obj) -> bool:
    return "Suppressed" in list(getattr(obj, "PropertiesList", []) or [])


def check_suppressible(ctx: FreeCADContext, o) -> None:
    """ToolError, with what to do instead, for an object that cannot be suppressed."""
    if can_suppress(o):
        return
    ver = version_tuple(ctx.App)
    if o.TypeId.startswith("PartDesign::") and (0, 0) < ver < (1, 0):
        raise ToolError("FreeCAD %d.%d cannot suppress features (that came with FreeCAD 1.0). Move the "
                        "Body's tip before %s with set_tip, or delete it." % (ver + (o.Label,)))
    if o.TypeId.startswith("Sketcher::"):
        raise ToolError("%s is a sketch; suppress the feature made from it instead" % o.Label)
    raise ToolError("%s (%s) cannot be suppressed: only PartDesign features can. Hide it, or "
                    "delete it." % (o.Label, o.TypeId))


def linked_objects(value: Any) -> List[Any]:
    """The objects held by a link property's value: Link, LinkSub ``(obj, subs)``, LinkList, LinkSubList."""
    if value is None or isinstance(value, (str, bytes)):
        return []
    if hasattr(value, "Name") and hasattr(value, "InList"):
        return [value]
    out: List[Any] = []
    if isinstance(value, (list, tuple)):
        for item in value:
            out.extend(linked_objects(item))
    return out


def _link_targets(obj, skip=("BaseFeature", "_Body")) -> List[Any]:
    """Objects this one refers to through its link properties (other than ``skip``)."""
    found: List[Any] = []
    for prop in obj.PropertiesList:
        if prop in skip:
            continue
        try:
            ptype = obj.getTypeIdOfProperty(prop)
        except Exception:
            continue
        if "Link" not in ptype or "ExpressionEngine" in ptype:
            continue
        try:
            found.extend(linked_objects(getattr(obj, prop)))
        except Exception:
            pass
    return found


def dependencies(obj, body_names: Set[str]) -> List[Any]:
    """The objects of the Body that ``obj`` needs before it (not the Body's own BaseFeature chain).

    A dress-up (Fillet, Chamfer, ...) refers to the feature before it through ``Base``; that link follows
    the BaseFeature chain when features move, so it is not a dependency of its own."""
    base_feature = getattr(obj, "BaseFeature", None)
    deps = []
    seen = set()
    for t in _link_targets(obj):
        if t.Name in seen or t.Name not in body_names:
            continue
        if obj.TypeId in DRESSUP_TYPES and base_feature is not None and t is base_feature:
            base = getattr(obj, "Base", None)
            if base and base[0] is t:
                continue
        seen.add(t.Name)
        deps.append(t)
    # expressions and links of kinds not listed above still show in OutList
    for t in getattr(obj, "OutList", []) or []:
        if t.Name in seen or t.Name not in body_names or t is base_feature:
            continue
        seen.add(t.Name)
        deps.append(t)
    return deps


def _inputs_moving_with(obj, body) -> List[Any]:
    """Sketches and other 2D inputs that only ``obj`` uses (a Pad's sketch), in Body order."""
    group = list(body.Group)
    names = {o.Name for o in group}
    inputs: List[Any] = []
    for prop in PROFILE_PROPERTIES:
        if prop in obj.PropertiesList:
            inputs.extend(linked_objects(getattr(obj, prop, None)))
    out = []
    for child in inputs:
        if child in out:
            continue
        if child.Name not in names or is_solid_feature(child):
            continue
        users = [u for u in child.InList if u is not obj and u is not body and u.Name in names]
        if not users:
            out.append(child)
    return sorted(out, key=group.index)


def check_order(order: List[Any]) -> None:
    """ToolError if an object would come before something it needs."""
    names = {o.Name for o in order}
    position = {o.Name: i for i, o in enumerate(order)}
    for i, o in enumerate(order):
        later = [d for d in dependencies(o, names) if position[d.Name] > i]
        if later:
            raise ToolError("%s uses %s, which would come after it. Move %s too, or choose another position."
                            % (o.Label, ", ".join(d.Label for d in later), "them" if len(later) > 1 else "it"))


def _element_key(shape, sub: str):
    """A geometric fingerprint of a sub-element (``Edge3``, ``Face1``, ``Vertex2``): what it is and where,
    rounded to 1e-6 mm, so the same edge of another feature's shape can be found again."""
    try:
        el = shape.getElement(sub)
    except Exception:
        return None
    pts = tuple(sorted((round(v.X, 6), round(v.Y, 6), round(v.Z, 6)) for v in el.Vertexes))
    kind = sub.rstrip("0123456789")
    if kind == "Edge":
        return kind, pts, round(el.Length, 6)
    if kind == "Face":
        c = el.CenterOfMass
        return kind, pts, round(el.Area, 6), (round(c.x, 6), round(c.y, 6), round(c.z, 6))
    return kind, pts


def _dressup_refs(body) -> Dict[str, Dict[str, Any]]:
    """For each dress-up of the Body: its base feature's name, and the geometry of each element it uses."""
    refs = {}
    for o in body.Group:
        base = getattr(o, "Base", None) if o.TypeId in DRESSUP_TYPES else None
        if not base or base[0] is None:
            continue
        shape = base[0].Shape
        subs = [str(sub).split(".")[-1].lstrip("?") for sub in base[1]]
        refs[o.Name] = {"base": base[0].Name, "subs": subs, "keys": [_element_key(shape, sub) for sub in subs]}
    return refs


def _relink_dressups(body, before: Dict[str, Dict[str, Any]]) -> List[str]:
    """Dress-ups whose ``Base`` was their previous feature follow it to their new previous feature. Each
    edge or face is found again on the new feature by its geometry: element numbers differ between
    features, and FreeCAD 1.0 keeps the old feature's element names when it relinks a dress-up itself."""
    doc = body.Document
    moved = []
    for o in body.Group:
        ref = before.get(o.Name)
        new_base = getattr(o, "BaseFeature", None)
        if ref is None or new_base is None or new_base.Name == ref["base"]:
            continue
        shape = new_base.Shape
        index = {}
        for kind, count in (("Vertex", len(shape.Vertexes)), ("Edge", len(shape.Edges)), ("Face", len(shape.Faces))):
            for i in range(count):
                name = "%s%d" % (kind, i + 1)
                index.setdefault(_element_key(shape, name), name)
        subs = [index.get(key, sub) if key is not None else sub for sub, key in zip(ref["subs"], ref["keys"])]
        o.Base = (new_base, subs)
        moved.append(o.Name)
    doc.recompute()
    return moved


def _body_and_feature(ctx: FreeCADContext, ref: str):
    obj = ctx.get(ref)
    body = ctx.body_of(obj)
    if body is None or body is obj:
        if obj.TypeId == "PartDesign::Body":
            raise ToolError("%s is a Body; name one of its features" % obj.Label)
        raise ToolError("%s is not in a PartDesign Body. Part objects have no feature order: they combine "
                        "the objects they refer to, whatever their order." % obj.Label)
    return body, obj


def _solid_order(body) -> List[Any]:
    return [o for o in body.Group if is_solid_feature(o)]


def _order_report(body) -> Dict[str, Any]:
    tip = getattr(body, "Tip", None)
    return {"body": body.Name, "order": [o.Name for o in body.Group], "tip": tip.Name if tip is not None else None}


def register(reg: ToolRegistry) -> None:
    # ------------------------------------------------------------------
    @reg.tool(
        "suppress_feature",
        """
        Suppress features (leave them out of the model without deleting them) or bring them back
        (suppress=false). Works for PartDesign features in FreeCAD 1.0 and later; the solid is rebuilt
        as if the feature were not there. Part workbench objects cannot be suppressed: hide them, or
        delete them. The result lists each feature's new state and the Body's volume.
        """,
        {
            "features": array({"type": "string"}, "Feature names or labels."),
            "suppress": boolean("True to suppress, false to unsuppress.", default=True),
        },
        required=["features"],
        mutates=True,
        category="modify",
    )
    def suppress_feature(ctx: FreeCADContext, a: Dict[str, Any]):
        objs = [ctx.get(n) for n in a["features"]]
        if not objs:
            raise ToolError("name at least one feature")
        changed = []
        for o in objs:
            check_suppressible(ctx, o)
            if bool(o.Suppressed) != a["suppress"]:
                o.Suppressed = a["suppress"]
                changed.append(o.Name)
        bodies = []
        for o in objs:
            body = ctx.body_of(o)
            if body is not None and body is not o and body not in bodies:
                bodies.append(body)
        for body in bodies:
            if a["suppress"] and not [f for f in _solid_order(body) if not getattr(f, "Suppressed", False)]:
                raise ToolError("suppressing %s would leave %s without a solid; keep at least one feature"
                                % (", ".join(o.Label for o in objs), body.Label))
        out = {
            "features": [{"name": o.Name, "label": o.Label, "suppressed": bool(o.Suppressed)} for o in objs],
            "changed": changed,
            "bodies": [ctx.later(b, False) for b in bodies],
        }
        if a["suppress"]:
            from .variant_features import OFF, PREFIX, problems

            warnings = problems(ctx.active_doc(), {PREFIX + o.Name: OFF for o in objs})
            if warnings:
                out["warnings"] = warnings
        return out

    # ------------------------------------------------------------------
    @reg.tool(
        "reorder_feature",
        """
        Move a feature of a PartDesign Body before or after another feature of the same Body (the
        history order). The sketch a feature alone uses moves with it unless with_inputs=false.
        Refused when something would come before what it uses (a sketch before the face it is attached
        to); rolled back when the moved features fail to rebuild. Dress-ups (fillet, chamfer) on the
        previous feature follow the new previous feature. make_tip=true also makes it the Body's tip.
        """,
        {
            "feature": string("Feature to move (name or label)."),
            "before": string("Put it just before this feature."),
            "after": string("Put it just after this feature."),
            "with_inputs": boolean("Move the sketches only this feature uses along with it.", default=True),
            "make_tip": boolean("Make the moved feature the Body's tip (the end of the model).", default=False),
        },
        required=["feature"],
        mutates=True,
        category="modify",
    )
    def reorder_feature(ctx: FreeCADContext, a: Dict[str, Any]):
        body, feat = _body_and_feature(ctx, a["feature"])
        if bool(a.get("before")) == bool(a.get("after")):
            raise ToolError("give either 'before' or 'after' (one feature of %s)" % body.Label)
        target_body, target = _body_and_feature(ctx, a.get("before") or a.get("after"))
        if target_body is not body:
            raise ToolError("%s is in %s, not in %s; features move within their Body" % (target.Label, target_body.Label, body.Label))
        after = bool(a.get("after"))
        moving = (_inputs_moving_with(feat, body) if a["with_inputs"] else []) + [feat]
        if target in moving:
            raise ToolError("%s cannot move %s itself" % (feat.Label, "before" if not after else "after"))
        group = list(body.Group)
        rest = [o for o in group if o not in moving]
        at = rest.index(target) + (1 if after else 0)
        new_order = rest[:at] + moving + rest[at:]
        if [o.Name for o in new_order] == [o.Name for o in group]:
            return dict(_order_report(body), moved=[], note="already in that position")
        check_order(new_order)

        solids = _solid_order(body)
        tip = getattr(body, "Tip", None)
        tip_was_last = tip is None or (solids and tip is solids[-1])
        old_base = {o.Name: (o.BaseFeature.Name if getattr(o, "BaseFeature", None) is not None else None)
                    for o in group if o.TypeId in DRESSUP_TYPES}
        refs = {name: ref for name, ref in _dressup_refs(body).items() if ref["base"] == old_base.get(name)}
        for o in moving:
            body.removeObject(o)
        anchor, place_after = target, after
        for o in moving:
            body.insertObject(o, anchor, place_after)
            anchor, place_after = o, True
        got = [o.Name for o in body.Group]
        if got != [o.Name for o in new_order]:
            raise ToolError("FreeCAD put the features in a different order (%s)" % ", ".join(got))
        solids = _solid_order(body)
        if a["make_tip"]:
            body.Tip = feat if is_solid_feature(feat) else body.Tip
        elif tip_was_last and solids:
            body.Tip = solids[-1]
        elif tip is not None and tip in body.Group:
            body.Tip = tip
        relinked = _relink_dressups(body, refs)
        report = dict(_order_report(body), moved=[o.Name for o in moving], result=ctx.later(body, False))
        if relinked:
            report["relinked_dressups"] = relinked
        return report

    # ------------------------------------------------------------------
    @reg.tool(
        "set_tip",
        """
        Make a feature the tip of its PartDesign Body: the Body's solid is the model up to and including
        that feature, and later features are rolled back (kept, but not applied) until the tip moves on.
        """,
        {"feature": string("Feature name or label.")},
        required=["feature"],
        mutates=True,
        category="modify",
    )
    def set_tip(ctx: FreeCADContext, a: Dict[str, Any]):
        body, feat = _body_and_feature(ctx, a["feature"])
        if not is_solid_feature(feat):
            raise ToolError("%s is not a solid feature (a sketch or datum cannot be the tip)" % feat.Label)
        body.Tip = feat
        try:
            feat.Visibility = True
        except Exception:
            pass
        solids = _solid_order(body)
        after = [o.Name for o in solids[solids.index(feat) + 1:]] if feat in solids else []
        return dict(_order_report(body), rolled_back=after, result=ctx.later(body, False))

    # ------------------------------------------------------------------
    @reg.tool(
        "reattach_sketch",
        """
        Attach a sketch (or another attachable object: datum plane, primitive) to a new support: a face
        of a solid (support="Pad", face="Face6"), a base plane of its Body ("XY", "XZ", "YZ"), or a datum
        plane; with an optional offset along the new plane's x, y and normal (z) and a rotation about the
        normal. map_mode "auto" is FlatFace for a face or plane, ObjectXY for a whole object;
        "Deactivated" detaches it where it is. The sketch's geometry keeps its sketch coordinates, so it
        moves with the new support. Refused when the support is after the sketch in its Body or is
        built from the sketch.
        """,
        {
            "sketch": string("Sketch (or attachable object) name or label."),
            "support": string("Object to attach to, or XY / XZ / YZ for the Body's base planes. Omit with map_mode Deactivated."),
            "face": string("Face of the support, e.g. Face6 (see get_topology)."),
            "map_mode": enum("How to attach.", MAP_MODES, default="auto"),
            "offset": vec3("Offset in the new plane's coordinates (mm): x, y and along the normal"),
            "rotation_deg": num("Rotation about the plane's normal (degrees).", default=0.0),
            "reversed": boolean("Flip to the other side of the support (MapReversed).", default=False),
        },
        required=["sketch"],
        mutates=True,
        category="sketch",
    )
    def reattach_sketch(ctx: FreeCADContext, a: Dict[str, Any]):
        App = ctx.App
        sk = ctx.get(a["sketch"])
        if "MapMode" not in sk.PropertiesList:
            raise ToolError("%s (%s) cannot be attached" % (sk.Label, sk.TypeId))
        sup_prop = _support_prop(sk)
        mode = a["map_mode"]
        offset = a.get("offset") or [0.0, 0.0, 0.0]
        off = App.Placement(App.Vector(*offset), App.Rotation(App.Vector(0, 0, 1), float(a.get("rotation_deg") or 0.0)))
        before = global_placement(sk)
        if mode == "Deactivated":
            setattr(sk, sup_prop, None)
            sk.MapMode = "Deactivated"
            sk.Placement = before
            return {"sketch": sk.Name, "map_mode": "Deactivated", "placement": ctx.describe_placement(sk.Placement)}
        if not a.get("support"):
            raise ToolError("name the support: an object (with a face), or XY, XZ or YZ")
        body = ctx.body_of(sk)
        if body is sk:
            body = None
        ref = a["support"].strip()
        target = None
        if ref.lower() in _ORIGIN_PLANES:
            role = _ORIGIN_PLANES[ref.lower()]
            if body is None:
                if mode not in ("auto", "FlatFace"):
                    raise ToolError("outside a Body, a sketch goes on a base plane with map_mode auto")
                from .sketch_tools import plane_placement

                setattr(sk, sup_prop, None)
                sk.MapMode = "Deactivated"
                sk.Placement = plane_placement(ctx, role[:2]).multiply(off)
                return {"sketch": sk.Name, "support": role[:2], "map_mode": "Deactivated",
                        "placement": ctx.describe_placement(sk.Placement)}
            target = ctx.origin_feature(body, role)
            subs = [""]
        else:
            target = ctx.get(ref)
            subs = [""]
            if a.get("face"):
                face = parse_subelements([a["face"]], "Face")[0]
                shape = getattr(target, "Shape", None)
                count = len(shape.Faces) if shape is not None else 0
                index = int(face[4:])
                if index < 1 or index > count:
                    raise ToolError("%s has no %s (it has %d face%s; see get_topology)"
                                    % (target.Label, face, count, "" if count == 1 else "s"))
                f = shape.Faces[index - 1]
                if mode in ("auto", "FlatFace") and type(f.Surface).__name__ != "Plane":
                    raise ToolError("%s of %s is not flat; a sketch needs a flat face (or choose another map_mode)"
                                    % (face, target.Label))
                subs = [face]
        if target is sk:
            raise ToolError("a sketch cannot be attached to itself")
        if sk in target.OutListRecursive or target in sk.InListRecursive:
            raise ToolError("%s is built from %s, so %s cannot be attached to it" % (target.Label, sk.Label, sk.Label))
        if body is not None:
            tbody = ctx.body_of(target)
            group = list(body.Group)
            if tbody is body and target in group and sk in group and group.index(target) > group.index(sk):
                raise ToolError("%s comes after %s in %s; move the sketch after it first (reorder_feature "
                                "with its feature, or with the sketch itself)" % (target.Label, sk.Label, body.Label))
        if mode == "auto":
            is_plane = target.TypeId in ("App::Plane", "PartDesign::Plane") or subs != [""]
            mode = "FlatFace" if is_plane else "ObjectXY"
        setattr(sk, sup_prop, (target, subs))
        sk.MapMode = mode
        sk.MapReversed = bool(a["reversed"])
        sk.AttachmentOffset = off
        ctx.active_doc().recompute()
        try:
            sk.recompute()
        except Exception:
            pass
        support = target.Name + ("." + subs[0] if subs[0] else "")
        pl = global_placement(sk)
        return {
            "sketch": sk.Name, "support": support, "map_mode": mode, "reversed": bool(a["reversed"]),
            "placement": ctx.describe_placement(pl),
            "normal": [round(c, 6) + 0.0 for c in pl.Rotation.multVec(App.Vector(0, 0, 1))],
        }
