"""FreeCAD tool context and shared helpers.

Everything that touches FreeCAD goes through :class:`FreeCADContext`, which

* runs every document-changing tool inside an undo transaction
  ("Copilot: <tool>") so each AI step can be undone with Ctrl+Z,
* recomputes afterwards and rolls the transaction back if the step left
  features in an error state - the model gets the error and the user's
  document is unchanged,
* records the transactions of each turn so the GUI can offer "undo the
  whole AI turn", several turns back, and "redo turn".

FreeCAD is imported lazily so the rest of the package works without it.
"""

from __future__ import annotations

import contextlib
import math
import warnings
from typing import Any, Callable, Dict, Iterable, Iterator, List, Optional, Sequence, Tuple

from ..untrusted import quote
from .materials import object_material
from .recompute import Activity, Stopped, note_from, recompute, roll_back, touched_names
from .registry import Tool, ToolContext, ToolError

TRANSACTION_PREFIX = "Copilot: "
MAX_UNDO_TURNS = 50  # earlier turns undo_turn can go back through (FreeCAD keeps its own limit too)
# FreeCAD 1.0 corrupts a document when an undo or redo step removes an object whose link properties
# are set (App::Link, assembly joints), which is what undoing its creation and redoing its removal do:
# the step stops half way ("invalid container"), the freed object stays in the document's object list
# and the next recompute or close crashes. A step that changes a link is safe, and so is one that
# creates or removes an object that links to nothing. So on those versions a tool that creates or
# removes such objects takes two undo steps. "Copilot: <tool> (prepare)" creates them unlinked, or
# unlinks the ones to remove; the tool's main step links them, or removes them (see
# link_creation_step and link_removal_step).
PREPARE_SUFFIX = " (prepare)"
# The property types this is about: one link that may point into another document. Lists of them
# (App::PropertyXLinkSubList, ...) and the plain links (App::PropertyLink, ...) are safe.
XLINK_TYPES = ("App::PropertyXLink", "App::PropertyXLinkSub", "App::PropertyXLinkSubHidden")


def _freecad():
    try:
        import FreeCAD  # type: ignore
    except ImportError:  # pragma: no cover - depends on environment
        raise ToolError("FreeCAD is not available in this Python interpreter")
    return FreeCAD


def r(x: float, nd: int = 4) -> float:
    """Round for display, avoiding -0.0."""
    v = round(float(x), nd)
    return 0.0 if v == 0 else v


def rv(v: Any, nd: int = 4) -> List[float]:
    return [r(v.x, nd), r(v.y, nd), r(v.z, nd)]


def version_tuple(App) -> Tuple[int, int]:
    """(major, minor) of the running FreeCAD, or (0, 0) if unknown."""
    try:
        v = App.Version()
        return int(v[0]), int(v[1])
    except Exception:
        return 0, 0


def global_placement(obj):
    """Global placement of an object (quietly using the API available in this FreeCAD)."""
    fn = getattr(obj, "getGlobalPlacement", None)
    if fn is None:
        return obj.Placement
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        return fn()


def geo_parent(obj):
    """The App::Part, assembly or Body that ``obj`` is placed in (None at the top level)."""
    try:
        return obj.getParentGeoFeatureGroup()
    except Exception:
        return None


def root_path(obj) -> Tuple[Any, str]:
    """(top-level container, subname down to ``obj`` such as "Part.Body."), or (obj, "") at the top level."""
    names: List[str] = []
    node = obj
    while True:
        parent = geo_parent(node)
        if parent is None:
            break
        names.insert(0, node.Name)
        node = parent
    return node, "".join(n + "." for n in names)


def global_shape(obj):
    """``obj``'s shape in document coordinates, including the placements of the containers above it."""
    import Part  # type: ignore

    root, sub = root_path(obj)
    return Part.getShape(root, sub) if sub else Part.getShape(obj)


def document_placement(obj):
    """``obj``'s placement in document coordinates, through the App::Part / assembly containers above it."""
    root, sub = root_path(obj)
    if sub:
        try:
            import FreeCAD  # type: ignore

            return FreeCAD.GeoFeature.getGlobalPlacementOf(obj, root, sub)
        except Exception:
            pass
    return global_placement(obj)


def document_shape(obj):
    """A copy of ``obj``'s shape in document coordinates (links and parts in containers included)."""
    if is_link(obj) or in_container(obj):
        try:
            shape = global_shape(obj)
            if not shape.isNull():
                return shape
        except Exception:
            pass
    shape = obj.Shape.copy()
    try:
        shape.Placement = global_placement(obj)
    except Exception:
        pass
    return shape


def placed_shape(obj) -> Tuple[Any, Any]:
    """``obj``'s shape and its placement in document coordinates, without copying the geometry: shapes
    of links to one object are partners (``isPartner``). The shape belongs to the object: don't change or
    mesh it (meshing changes the bounding box FreeCAD reports for it); see :func:`document_shape`."""
    if is_link(obj) or in_container(obj):
        try:
            shape = global_shape(obj)
            if not shape.isNull():
                return shape, shape.Placement
        except Exception:
            pass
    shape = obj.Shape
    try:
        return shape, global_placement(obj)
    except Exception:
        return shape, shape.Placement


def in_container(obj) -> bool:
    """True if ``obj`` sits (directly or through a Body) inside an App::Part or an assembly."""
    node = geo_parent(obj)
    while node is not None:
        if node.TypeId != "PartDesign::Body":
            return True
        node = geo_parent(node)
    return False


def recompute_from_sheet(doc, sheet) -> None:
    """Recompute the document after cells of ``sheet`` changed.

    FreeCAD 26 does not always recompute the objects whose expressions read a spreadsheet when one of its
    cells changes: in a document opened from a file it never does, so a parameter change left the model as
    it was. Marking the sheet's dependents first makes every version recompute them."""
    for obj in getattr(sheet, "InListRecursive", None) or []:
        try:
            obj.touch()
        except Exception:  # pragma: no cover
            pass
    doc.recompute()


def is_link(obj) -> bool:
    return obj.TypeId in ("App::Link", "App::LinkElement")


def linked_properties(obj) -> List[str]:
    """The names of ``obj``'s properties of XLINK_TYPES that point at an object."""
    names = []
    for name in getattr(obj, "PropertiesList", None) or []:
        try:
            if obj.getTypeIdOfProperty(name) in XLINK_TYPES and getattr(obj, name) is not None:
                names.append(name)
        except Exception:  # pragma: no cover - a property that cannot be read
            pass
    return names


def clear_links(objs: Iterable[Any]) -> None:
    """Empty the properties :func:`linked_properties` finds on ``objs``. One that cannot be set is
    left as it is: the elements of a link array are read-only and follow their link."""
    for obj in objs:
        for name in linked_properties(obj):
            try:
                setattr(obj, name, None)
            except Exception:
                pass


def frame_placement(frame):
    """Placement from the local coordinates of a container (App::Part, assembly, Body) to document
    coordinates; the identity for None (the document itself)."""
    if frame is None:
        return _freecad().Placement()
    return document_placement(frame)


def feature_frame(obj):
    """The container a new Part feature made from ``obj`` goes into, so that it sits where ``obj`` is:
    ``obj``'s App::Part or assembly (the one above a Body, which holds only PartDesign features), or
    None at the top level."""
    node = geo_parent(obj)
    while node is not None and node.TypeId == "PartDesign::Body":
        node = geo_parent(node)
    return node


def to_frame(obj, frame):
    """Placement taking ``obj.Shape`` into the local coordinates of ``frame`` (None: the document)."""
    return frame_placement(frame).inverse().multiply(frame_placement(geo_parent(obj)))


def add_to_frame(obj, frame) -> None:
    """Put a new top-level object into ``frame`` (an App::Part or assembly); nothing for None."""
    if frame is not None and geo_parent(obj) is None:
        frame.addObject(obj)


def is_identity(pl, tol: float = 1e-9) -> bool:
    try:
        return pl.isIdentity(tol)
    except Exception:  # pragma: no cover - older FreeCAD
        return pl.Base.Length <= tol and abs(pl.Rotation.Angle) <= tol


def center_of(geom):
    """Center of a conic curve/surface: 'Location' in new FreeCAD, 'Center' in older versions."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        loc = getattr(geom, "Location", None)
        return loc if loc is not None else geom.Center


# Part features that build their solid from another object's solid and take its place in the model,
# with the properties that hold the object they replace. A cut's Tool is not listed: it adds no material
# to the result, so it may be used again.
REPLACING_LINKS = {
    "Part::Fillet": ("Base",),
    "Part::Chamfer": ("Base",),
    "Part::Cut": ("Base",),
    "Part::Fuse": ("Base", "Tool"),
    "Part::Common": ("Base", "Tool"),
    "Part::MultiFuse": ("Shapes",),
    "Part::MultiCommon": ("Shapes",),
    "Part::Thickness": ("Faces",),
    "Part::Refine": ("Source",),
    "Part::Offset": ("Source",),
}


def _linked(value) -> List[Any]:
    """The objects in a link property value: obj, [obj, ...], (obj, [subs]) or [(obj, [subs]), ...]."""
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        if len(value) == 2 and hasattr(value[0], "TypeId") and isinstance(value[1], (list, tuple, str)):
            return [value[0]]  # (obj, [subs])
        out: List[Any] = []
        for v in value:
            out.extend(_linked(v))
        return out
    return [value] if hasattr(value, "TypeId") else []


def _is_cutter(obj) -> bool:
    """True if ``obj`` is the Tool of a Part cut (e.g. the fused tools of a multi-tool cut)."""
    return any(o.TypeId == "Part::Cut" and getattr(o, "Tool", None) is obj for o in getattr(obj, "InList", None) or [])


def replaced_by(obj) -> List[Any]:
    """The Part features that took ``obj``'s place (e.g. the Fillet whose Base is ``obj``)."""
    out = []
    for o in getattr(obj, "InList", None) or []:
        props = REPLACING_LINKS.get(o.TypeId, ())
        if not props or o in out or _is_cutter(o):
            continue
        for prop in props:
            try:
                if any(t is obj for t in _linked(getattr(o, prop, None))):
                    out.append(o)
                    break
            except Exception:
                continue
    return out


def replacement_chain(obj) -> List[Any]:
    """Every feature downstream of ``obj`` in its chain of replacements (Box -> Fillet -> Holes gives
    [Fillet, Holes]); empty if nothing replaced ``obj``."""
    chain: List[Any] = []
    seen = {obj.Name}
    todo = replaced_by(obj)
    while todo:
        o = todo.pop(0)
        if o.Name in seen:
            continue
        seen.add(o.Name)
        chain.append(o)
        todo.extend(replaced_by(o))
    return chain


def final_results(obj) -> List[Any]:
    """The ends of the chain of features that replaced ``obj``: the current results to use instead."""
    return [o for o in replacement_chain(obj) if not replaced_by(o)]


def _ref(obj) -> str:
    return obj.Name if obj.Label == obj.Name else "%s (label %r)" % (obj.Name, obj.Label)


class _Previewed(Exception):
    """Ends a previewed tool call after its recompute, so that it is rolled back like a failed one."""

    def __init__(self, value: Any) -> None:
        super().__init__("previewed")
        self.value = value


class Later:
    """Placeholder for an object description that is computed after the recompute."""

    __slots__ = ("obj", "detail")

    def __init__(self, obj, detail: bool = True) -> None:
        self.obj, self.detail = obj, detail


class FreeCADContext(ToolContext):
    def __init__(self, gui: Optional[bool] = None) -> None:
        super().__init__()
        self.App = _freecad()
        if gui is None:
            gui = bool(getattr(self.App, "GuiUp", False))
        self.gui_available = gui
        self.Gui = None
        if gui:
            try:
                import FreeCADGui  # type: ignore

                self.Gui = FreeCADGui
            except ImportError:  # pragma: no cover
                self.gui_available = False
        # (document name, transaction name) committed during the current turn
        self.turn_transactions: List[Tuple[str, str]] = []
        # the transactions of earlier turns (oldest first) and of turns undone (last undone last)
        self.undo_turns: List[List[Tuple[str, str]]] = []
        self.redo_turns: List[List[Tuple[str, str]]] = []
        self.python_namespace: Optional[Dict[str, Any]] = None
        self.activity: Optional[Activity] = None  # the web app's: what runs, and whether the user stopped it
        # When set, file tools only read and write inside this folder (the web app's project files).
        self.file_root: Optional[str] = None
        # Create and remove linked objects in two undo steps (FreeCAD < 1.1; see PREPARE_SUFFIX).
        self.split_link_steps = version_tuple(self.App) < (1, 1)
        self._prepared: List[Tuple[str, str]] = []

    # ------------------------------------------------------------------
    # documents & objects
    # ------------------------------------------------------------------
    def active_doc(self, create: bool = False):
        doc = self.App.ActiveDocument
        if doc is None and create:
            doc = self.App.newDocument("Copilot")
            self.ensure_undo(doc)
        if doc is None:
            raise ToolError("no document is open. Create one with new_document.")
        return doc

    @staticmethod
    def ensure_undo(doc) -> None:
        try:
            if getattr(doc, "UndoMode", 1) == 0:
                doc.UndoMode = 1
        except Exception:  # pragma: no cover
            pass

    def get(self, ref: str, doc=None):
        """Find an object by internal Name, then by Label (exact, then case-insensitive)."""
        if not ref:
            raise ToolError("an object name is required")
        doc = doc or self.active_doc()
        obj = doc.getObject(ref)
        if obj is not None:
            return obj
        matches = doc.getObjectsByLabel(ref)
        if matches:
            return matches[0]
        lowered = ref.lower()
        for o in doc.Objects:
            if o.Label.lower() == lowered or o.Name.lower() == lowered:
                return o
        names = ["%s (%s)" % (o.Name, quote(o.Label)) if o.Label != o.Name else o.Name for o in doc.Objects]
        hint = ", ".join(names[:40]) or "the document is empty"
        raise ToolError("no object named %r. Objects: %s" % (ref, hint))

    def get_shape_obj(self, ref: str):
        obj = self.get(ref)
        shape = getattr(obj, "Shape", None)
        if shape is None:
            raise ToolError("%s has no shape" % obj.Name)
        return obj

    def check_not_replaced(self, obj) -> None:
        """Refuse to build a new Part feature on ``obj`` when a later feature already replaced it.

        Such an object is the hidden base of e.g. a Part fillet or a hole cut; a second feature on it
        would add another, overlapping solid next to the existing result instead of changing that
        result. The error names the object to use instead.
        """
        results = final_results(obj)
        if not results:
            return
        direct = replaced_by(obj)
        names = " / ".join(_ref(o) for o in results)
        by = ", ".join(_ref(o) for o in direct)
        if direct != results:
            by += " (whose current result is %s)" % names
        raise ToolError(
            "%s was already replaced by %s: it is the hidden base of a later feature, so a new feature on it "
            "would add a second, overlapping solid. Use %s instead (its edge and face names differ from "
            "%s's; look them up with get_topology)." % (_ref(obj), by, names, obj.Name)
        )

    def shape_of(self, obj):
        """The shape to measure: in document coordinates for links and for objects inside App::Part
        containers, assemblies or Bodies (so moved parts measure where they are); otherwise
        ``obj.Shape`` as it is."""
        if is_link(obj) or geo_parent(obj) is not None:
            try:
                shape = global_shape(obj)
                if not shape.isNull():
                    return shape
            except Exception:
                pass
        return obj.Shape

    def body_of(self, obj):
        """The PartDesign Body containing ``obj`` (or ``obj`` itself if it is a Body)."""
        if obj is None:
            return None
        if obj.TypeId == "PartDesign::Body":
            return obj
        try:
            parent = obj.getParentGeoFeatureGroup()
        except Exception:
            parent = None
        if parent is not None and parent.TypeId == "PartDesign::Body":
            return parent
        for o in getattr(obj, "InList", []):
            if o.TypeId == "PartDesign::Body":
                return o
        return None

    def active_body(self, create: bool = False):
        doc = self.active_doc(create=create)
        body = None
        if self.Gui is not None:
            try:
                view = self.Gui.ActiveDocument.ActiveView
                body = view.getActiveObject("pdbody")
            except Exception:
                body = None
        if body is None:
            bodies = [o for o in doc.Objects if o.TypeId == "PartDesign::Body"]
            if len(bodies) == 1:
                body = bodies[0]
        if body is None and create:
            body = doc.addObject("PartDesign::Body", "Body")
        return body

    @staticmethod
    def origin_feature(body, role: str):
        """Return an origin axis/plane of a Body: X_Axis, Y_Axis, Z_Axis, XY_Plane, XZ_Plane, YZ_Plane."""
        origin = getattr(body, "Origin", None)
        if origin is None:
            raise ToolError("%s has no Origin" % body.Name)
        feats = getattr(origin, "OriginFeatures", None) or getattr(origin, "Group", [])
        for f in feats:
            frole = getattr(f, "Role", "") or ""
            if frole == role or f.Label.startswith(role) or f.Name.startswith(role):
                return f
        raise ToolError("origin feature %s not found in %s" % (role, body.Name))

    # ------------------------------------------------------------------
    # geometry helpers
    # ------------------------------------------------------------------
    def vec(self, v: Optional[Sequence[float]], default=(0.0, 0.0, 0.0)):
        v = v if v is not None else default
        return self.App.Vector(float(v[0]), float(v[1]), float(v[2]) if len(v) > 2 else 0.0)

    def placement(self, position=None, axis=None, angle=None, base=None):
        """Placement from position [x,y,z] and rotation axis/angle in degrees."""
        p = base.copy() if base is not None else self.App.Placement()
        if position is not None:
            p.Base = self.vec(position)
        if angle is not None:
            p.Rotation = self.App.Rotation(self.vec(axis or (0, 0, 1)), float(angle))
        return p

    def describe_placement(self, pl) -> Dict[str, Any]:
        axis, angle = pl.Rotation.Axis, math.degrees(pl.Rotation.Angle)
        if angle > 180.0:  # the same turn the short way round: 270 about +Z is 90 about -Z
            axis, angle = axis * -1.0, 360.0 - angle
        return {
            "position": rv(pl.Base),
            "rotation_axis": rv(axis),
            "rotation_angle_deg": r(angle),
        }

    def shape_summary(self, shape) -> Dict[str, Any]:
        info: Dict[str, Any] = {}
        try:
            if shape.isNull():
                return {"null_shape": True}
            bb = shape.BoundBox
            info["bbox_min"] = [r(bb.XMin), r(bb.YMin), r(bb.ZMin)]
            info["bbox_max"] = [r(bb.XMax), r(bb.YMax), r(bb.ZMax)]
            info["size"] = [r(bb.XLength), r(bb.YLength), r(bb.ZLength)]
            info["solids"] = len(shape.Solids)
            info["faces"] = len(shape.Faces)
            info["edges"] = len(shape.Edges)
            if shape.Solids:
                info["volume"] = r(shape.Volume, 3)
            info["area"] = r(shape.Area, 3)
            info["valid"] = bool(shape.isValid())
        except Exception as exc:  # pragma: no cover
            info["error"] = str(exc)
        return info

    def describe(self, obj, detail: bool = False) -> Dict[str, Any]:
        d: Dict[str, Any] = {"name": obj.Name, "label": obj.Label, "type": obj.TypeId}
        body = self.body_of(obj)
        if body is not None and body is not obj:
            d["body"] = body.Name
        if is_link(obj):
            try:
                target = obj.getLinkedObject(True)
            except Exception:
                target = None
            if target is not None and target is not obj:
                d["linked_object"] = target.Name
        state = [s for s in (getattr(obj, "State", []) or []) if s in ("Invalid", "Error", "Touched")]
        if state:
            d["state"] = state
            msg = self.status_message(obj)
            if msg:
                d["error"] = msg
        if not getattr(obj, "Visibility", True):
            d["visible"] = False
        results = final_results(obj)
        if results:
            d["replaced_by"] = ", ".join(o.Name for o in results)
        shape = getattr(obj, "Shape", None)
        if shape is not None and obj.TypeId not in ("App::Origin", "App::Line", "App::Plane"):
            if obj.TypeId.startswith("Sketcher::"):
                d["closed_wires"] = sum(1 for w in shape.Wires if w.isClosed())
                d["open_wires"] = sum(1 for w in shape.Wires if not w.isClosed())
                if detail:
                    d.update(self.shape_summary(shape))
            else:
                d.update(self.shape_summary(self.shape_of(obj)))
                if d.get("solids"):
                    assigned = object_material(obj)
                    if assigned is not None:
                        d["material"] = assigned.name
        elif str(obj.TypeId).startswith("Mesh::") and getattr(obj, "Mesh", None) is not None:
            try:
                from .mesh_tools import mesh_summary

                d["mesh"] = mesh_summary(obj)
            except Exception:  # pragma: no cover - a description never fails on a mesh
                pass
        if detail and hasattr(obj, "Placement"):
            d["placement"] = self.describe_placement(obj.Placement)
            parent = geo_parent(obj)
            if parent is not None and not is_identity(frame_placement(parent)):
                d["global_placement"] = self.describe_placement(document_placement(obj))
        return d

    @staticmethod
    def status_message(obj) -> str:
        for attr in ("getStatusString",):
            fn = getattr(obj, attr, None)
            if fn:
                try:
                    msg = fn()
                    if msg and msg not in ("Valid", "Touched"):
                        return msg
                except Exception:
                    pass
        return ""

    def invalid_objects(self, doc) -> Dict[str, str]:
        bad = {}
        for o in doc.Objects:
            st = getattr(o, "State", []) or []
            if "Invalid" in st or "Error" in st:
                bad[o.Name] = self.status_message(o) or "invalid"
        return bad

    # ------------------------------------------------------------------
    # execution: transactions + recompute + validation
    # ------------------------------------------------------------------
    def later(self, obj, detail: bool = True) -> Later:
        """Describe ``obj`` in the tool result once the document has been recomputed."""
        return Later(obj, detail)

    def resolve(self, value: Any) -> Any:
        if isinstance(value, Later):
            return self.describe(value.obj, value.detail)
        if isinstance(value, dict):
            return {k: self.resolve(v) for k, v in value.items()}
        if isinstance(value, list):
            return [self.resolve(v) for v in value]
        return value

    def preview(self, tool: Tool, args: Dict[str, Any], look: Callable[[Any], Any]) -> Any:
        """What ``tool`` would do, without doing it: runs it, gives its result to ``look`` while the
        changed model is there, and rolls everything back the way a failed tool is. Returns what
        ``look`` returned. The steps undo_turn and redo_turn know stay as they were."""
        if not tool.mutates:
            raise ToolError("%s changes nothing, so it has no preview" % tool.name)
        redo = list(self.redo_turns)
        try:
            self.invoke(tool, args, look)
        except _Previewed as done:
            return done.value
        finally:
            self.redo_turns = redo
        raise AssertionError("unreachable")  # pragma: no cover

    def invoke(self, tool: Tool, args: Dict[str, Any], look: Optional[Callable[[Any], Any]] = None) -> Any:
        if not tool.mutates:
            return self._ran(tool, args, self.resolve(tool.func(self, args)))

        doc = self.active_doc(create=True)
        self.ensure_undo(doc)
        before_bad = self.invalid_objects(doc)
        visibility = {o.Name: getattr(o, "Visibility", True) for o in doc.Objects}
        name = TRANSACTION_PREFIX + tool.name
        undo_before = _undo_names(doc)
        self._prepared = []
        touched, target = touched_names(doc), doc
        note_from(self.activity)
        doc.openTransaction(name)
        try:
            result = tool.func(self, args)
            target = self.App.ActiveDocument or doc
            recompute(target, self.activity)
            after_bad = self.invalid_objects(target)
            new_bad = {k: v for k, v in after_bad.items() if k not in before_bad}
            if new_bad and self._drawings_follow(target, new_bad):
                after_bad = self.invalid_objects(target)
                new_bad = {k: v for k, v in after_bad.items() if k not in before_bad}
            if new_bad:
                details = "; ".join("%s: %s" % kv for kv in new_bad.items())
                raise ToolError(
                    "the operation produced invalid features (%s). The change was rolled back; "
                    "adjust the parameters and try again." % details
                )
            result = self.resolve(result)
            if look is not None:
                raise _Previewed(look(result))
        except BaseException as exc:
            # (after Stop only what was computed is computed again)
            if self.activity is not None:
                self.activity.stage("Taking the change back", can_stop=False)
            partly = isinstance(exc, Stopped) and not self._prepared and target.Name == doc.Name
            try:
                doc.abortTransaction()
                self._undo_prepared(doc)
                for obj_name, visible in visibility.items():
                    obj = doc.getObject(obj_name)
                    if obj is not None and getattr(obj, "Visibility", visible) != visible:
                        obj.Visibility = visible
                if partly:
                    roll_back(doc, touched)
                else:
                    doc.recompute()
            except Exception:  # pragma: no cover
                pass
            raise
        doc.commitTransaction()
        # FreeCAD drops transactions that changed nothing (e.g. run_python that only measured).
        # Record only those that reached the undo stack, or undo_turn would stop at the gap.
        undo_after = _undo_names(doc)
        if undo_after is None or (undo_after and undo_after[0] == name and undo_after != undo_before):
            self.turn_transactions.append((doc.Name, name))
            self.redo_turns = []  # FreeCAD drops its redo steps when a new one is committed
        return self._ran(tool, args, result)

    def _ran(self, tool: Tool, args: Dict[str, Any], result: Any) -> Any:
        """After a tool has run successfully: the runs of analysis tools are kept in the document as
        simulation studies (see studies.py). Returns the result."""
        from .studies import record_run

        record_run(self, tool, args, result)
        return result

    def _drawings_follow(self, doc, bad: Dict[str, str]) -> bool:
        """A change of the model can renumber the view edge a drawing dimension measures, and TechDraw
        then calls the dimension invalid (a diameter of what is now a line). That says nothing against
        the change: point the drawings' dimensions at the changed model before it is judged. True if a
        drawing was changed."""
        if not any(getattr(doc.getObject(name), "TypeId", "") == "TechDraw::DrawViewDimension" for name in bad):
            return False
        try:
            from .drawing_pages import follow_model

            return follow_model(self, doc)
        except Exception:
            return False

    @contextlib.contextmanager
    def link_creation_step(self, doc, tool: str) -> Iterator[None]:
        """Create objects with link properties inside this block, and set their links after it.

        On FreeCAD versions that cannot safely undo the creation of linked objects (see
        PREPARE_SUFFIX), the block becomes an undo step of its own, "Copilot: <tool> (prepare)",
        and the tool continues in its main transaction. Undo, undo_turn, redo_turn and a failing tool
        treat the two steps as one.

        ``tool`` is the name of the running tool, also when a helper of another tool is used. Call
        it before the tool changes anything: what its transaction holds so far is rolled back.
        """
        if not self.split_link_steps:
            yield
            return
        prepare = TRANSACTION_PREFIX + tool + PREPARE_SUFFIX
        # The tool has only looked so far, but its transaction may not be empty: FreeCAD 1.0 adds a
        # shape cache (the hidden property _Part_ShapeCache) to a container whose shape is read for
        # the first time, and records that. Committed, it would be a third undo step, named like the
        # main one, that nothing takes back. So it is dropped; FreeCAD adds the cache again.
        doc.abortTransaction()
        doc.openTransaction(prepare)
        yield
        doc.openTransaction(TRANSACTION_PREFIX + tool)  # commits the prepare step
        names = _undo_names(doc)
        if names is None or (names and names[0] == prepare):
            self.turn_transactions.append((doc.Name, prepare))
            self._prepared.append((doc.Name, prepare))
            self.redo_turns = []

    def link_removal_step(self, doc, tool: str, objs: Iterable[Any]) -> None:
        """Call before the tool removes ``objs``, and before it changes anything else.

        On FreeCAD versions that cannot safely redo the removal of linked objects (see
        PREPARE_SUFFIX), this empties their link properties in an undo step of its own, "Copilot:
        <tool> (prepare)", and the tool removes them in its main transaction; undoing both steps
        brings the objects back with their links. Undo, undo_turn, redo_turn and a failing tool
        treat the two steps as one. On other versions, and when none of the objects links to
        anything, it does nothing.
        """
        objs = list(objs)
        if not self.split_link_steps or not any(linked_properties(o) for o in objs):
            return
        with self.link_creation_step(doc, tool):  # the "(prepare)" step
            clear_links(objs)

    def unlink(self, objs: Iterable[Any]) -> None:
        """Inside a link_creation_step block: empty the links of objects that the tool's main step
        removes, for a tool that both creates and removes linked objects (see link_removal_step)."""
        if self.split_link_steps:
            clear_links(objs)

    def _undo_prepared(self, doc) -> None:
        """After a failed tool: undo the prepare steps it committed."""
        for doc_name, prepare in reversed(self._prepared):
            names = _undo_names(doc)
            if doc_name == doc.Name and names and names[0] == prepare:
                doc.undo()
                for i in range(len(self.turn_transactions) - 1, -1, -1):
                    if self.turn_transactions[i] == (doc_name, prepare):
                        del self.turn_transactions[i]
                        break
        self._prepared = []

    def begin_turn(self) -> None:
        self._close_turn()

    def _close_turn(self) -> None:
        """The current turn's transactions become the newest of the earlier turns."""
        if self.turn_transactions:
            self.undo_turns.append(self.turn_transactions)
            del self.undo_turns[:-MAX_UNDO_TURNS]
        self.turn_transactions = []

    def document_fingerprint(self, max_objects: int = 300) -> Any:
        """A cheap summary of the open documents' state, for the agent's loop guard: equal fingerprints
        mean nothing visible changed (objects, labels, sizes, topology, areas, errors)."""
        items: List[Any] = []
        for name in sorted(self.App.listDocuments()):
            doc = self.App.getDocument(name)
            if getattr(doc, "Temporary", False):  # a sketch being edited by hand, not the model
                continue
            items.append(name)
            for o in list(doc.Objects)[:max_objects]:
                entry: List[Any] = [o.Name, o.Label, o.TypeId, tuple(getattr(o, "State", []) or [])]
                shape = getattr(o, "Shape", None)
                try:
                    if shape is not None and not shape.isNull():
                        bb = shape.BoundBox
                        entry += [round(v, 4) for v in (bb.XMin, bb.YMin, bb.ZMin, bb.XMax, bb.YMax, bb.ZMax)]
                        entry += [len(shape.Faces), len(shape.Edges), round(shape.Area, 3)]
                except Exception:
                    pass
                items.append(tuple(entry))
        return hash(tuple(items))

    def run_command(self, tool: Tool, args: Dict[str, Any]) -> Any:
        """Run a tool the user started directly (a toolbar command). A change it makes becomes the step
        that undo_turn reverts, as if it were a turn of its own; if it fails, the last turn stays undoable."""
        before = len(self.turn_transactions)
        result = self.invoke(tool, args)
        if tool.mutates and len(self.turn_transactions) > before:
            added = self.turn_transactions[before:]
            self.turn_transactions = self.turn_transactions[:before]
            self._close_turn()
            self.turn_transactions = added
        return result

    def undo_turn(self) -> int:
        """Undo every Copilot transaction of the last turn not undone yet (called again, the turn before
        it, and so on). Returns the number of steps undone; redo_turn redoes them."""
        if not self.turn_transactions and self.undo_turns:
            self.turn_transactions = self.undo_turns.pop()
        steps, count = self.turn_transactions, 0
        for doc_name, tname in reversed(steps):
            doc = self.App.getDocument(doc_name) if doc_name in self.App.listDocuments() else None
            if doc is None:
                continue
            names = list(getattr(doc, "UndoNames", []) or [])
            if names and names[0] != tname:
                break  # the user did something after the AI; stop to be safe
            doc.undo()
            count += 1
        self._recompute(steps if count else [])
        if steps and count == len(steps):
            self.redo_turns.append(steps)
        elif count:
            self.redo_turns = []  # only part of the turn could be undone: do not redo half of it
        self.turn_transactions = []
        return count

    def redo_turn(self) -> int:
        """Redo the turn undo_turn undid last. Returns the number of steps redone."""
        if not self.redo_turns:
            return 0
        steps, count = self.redo_turns.pop(), 0
        for doc_name, tname in steps:
            doc = self.App.getDocument(doc_name) if doc_name in self.App.listDocuments() else None
            if doc is None:
                continue
            names = list(getattr(doc, "RedoNames", []) or [])
            if not names or names[0] != tname:
                break  # FreeCAD's redo stack changed (the user undid or did something else)
            doc.redo()
            count += 1
        self._recompute(steps if count else [])
        if count == len(steps):
            self._close_turn()
            self.turn_transactions = steps
        else:
            self.redo_turns = []
        return count

    def _recompute(self, steps: List[Tuple[str, str]]) -> None:
        for doc_name in {d for d, _ in steps}:
            if doc_name in self.App.listDocuments():
                self.App.getDocument(doc_name).recompute()

    # ------------------------------------------------------------------
    def hide(self, *objs: Any) -> None:
        for o in objs:
            try:
                o.Visibility = False
            except Exception:
                pass

    def unique_label(self, label: Optional[str]) -> Optional[str]:
        return label or None


def _undo_names(doc) -> Optional[List[str]]:
    """The document's undo stack (newest first), or None if this FreeCAD does not expose it."""
    names = getattr(doc, "UndoNames", None)
    return None if names is None else list(names)


def parse_subelements(names: Iterable[str], prefix: str) -> List[str]:
    """Normalise ["Edge1", 2, "edge3"] -> ["Edge1", "Edge2", "Edge3"]."""
    out = []
    for n in names:
        s = str(n).strip()
        if s.isdigit():
            s = prefix + s
        elif s.lower().startswith(prefix.lower()):
            s = prefix + s[len(prefix):]
        else:
            raise ToolError("expected %s names like %s1, got %r" % (prefix.lower(), prefix, n))
        out.append(s)
    return out


def element_index(name: str) -> int:
    digits = "".join(ch for ch in name if ch.isdigit())
    if not digits:
        raise ToolError("bad sub-element name %r" % name)
    return int(digits)
