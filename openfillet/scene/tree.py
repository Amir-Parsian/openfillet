"""The design tree: a document's objects nested the way FreeCAD's model tree shows them.

FreeCAD's tree is built by the view providers (``claimChildren``), which do not exist
without the GUI. This module follows the same rules from the document alone:

- groups hold their members: a Body its features and sketches, App::Part and assemblies
  their parts, folders their contents;
- a feature holds the inputs it consumes: a Pad its sketch, a Cut its base and tool,
  a Fillet (Part) its base shape, a Loft its sections, a drawing page its views,
  a drawing view its dimensions;
- what a child claims is not also shown under its parent, so a Body lists Pad with its
  sketch inside it rather than both side by side;
- every object appears once; the origin planes and axes of Bodies and Parts are left out.

Objects are duck-typed (``Name``, ``Label``, ``TypeId``, ``Visibility``, ``State``, ``Group``,
``InList`` and the link properties named below), so the rules can be tested without FreeCAD.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Dict, List, Optional, Set

# The origin of a Body or Part and its planes, axes and point (FreeCAD folds them away in its tree).
HELPER_TYPES = {"App::Origin", "App::Line", "App::Plane", "App::Point"}

# Link properties whose objects a feature consumes (Part, Draft and other non-PartDesign features).
CLAIM_PROPERTIES = ("Base", "Tool", "Shapes", "Source", "Sections", "Spine", "Links", "Objects", "Curve1", "Curve2",
                    "ElementList")
# PartDesign features: their profile, sections and spines, when those are sketches or other 2D objects
# (a Pad made from a face of another feature does not hold that feature).
PARTDESIGN_PROFILES = ("Profile", "Sections", "Spine", "AuxiliarySpine")
# Drawing objects that belong to the view they annotate.
DRAWING_ANNOTATIONS = {
    "TechDraw::DrawViewDimension", "TechDraw::DrawViewBalloon", "TechDraw::DrawLeaderLine",
    "TechDraw::DrawRichAnno", "TechDraw::DrawHatch", "TechDraw::DrawGeomHatch", "TechDraw::DrawViewDimExtent",
    "TechDraw::LandmarkDimension", "TechDraw::DrawWeldSymbol",
}
MAX_DEPTH = 64  # deeper chains (hundreds of booleans) continue at the top level

# icon names the browser knows (see openfillet/web/static/app.js)
_PD_ADDITIVE = {"Pad", "Revolution", "AdditiveLoft", "AdditivePipe", "AdditiveHelix"}
_PD_SUBTRACTIVE = {"Pocket", "Groove", "Hole", "SubtractiveLoft", "SubtractivePipe", "SubtractiveHelix"}
_DRESSUP = {"Fillet", "Chamfer", "Draft", "Thickness", "Offset", "Offset2D"}
_PATTERNS = {"LinearPattern", "PolarPattern", "Mirrored", "MultiTransform", "Scaled", "Mirroring"}
_BOOLEANS = {"Fuse", "MultiFuse", "Common", "MultiCommon", "Section", "Boolean", "BooleanFragments", "Compound"}
_PART_ADDITIVE = {"Extrusion", "Revolution", "Loft", "Sweep"}
_PRIMITIVES = {"Box", "Cylinder", "Sphere", "Cone", "Torus", "Prism", "Wedge", "Ellipsoid", "Helix", "Spiral",
               "Plane", "RegularPolygon", "Circle", "Ellipse", "Line", "Point"}
_DATUMS = {"Plane", "Line", "Point", "CoordinateSystem", "LocalCoordinateSystem", "ShapeBinder", "SubShapeBinder"}


def _is_object(value: Any) -> bool:
    """A document object (shapes, vectors and strings have no Name and InList)."""
    return not isinstance(value, (str, bytes)) and hasattr(value, "Name") and hasattr(value, "InList")


def linked_objects(value: Any) -> List[Any]:
    """The objects held by a link property's value: Link, LinkSub ``(obj, subs)``, LinkList, LinkSubList."""
    if value is None:
        return []
    if _is_object(value):
        return [value]
    if isinstance(value, (list, tuple)):
        if len(value) == 2 and _is_object(value[0]) and not _is_object(value[1]) \
                and isinstance(value[1], (str, list, tuple)):
            return [value[0]]  # LinkSub: (object, "Face1") or (object, ["Edge1", ...])
        out: List[Any] = []
        for item in value:
            out.extend(linked_objects(item))
        return out
    return []


def _prop(obj: Any, name: str) -> Any:
    try:
        return getattr(obj, name, None)
    except Exception:  # a property that fails to read (broken link): treat as unset
        return None


def _type(obj: Any) -> str:
    return str(getattr(obj, "TypeId", "") or "")


def _is_2d(obj: Any) -> bool:
    try:
        return bool(obj.isDerivedFrom("Part::Part2DObject"))
    except Exception:
        return _type(obj).startswith("Sketcher::")


def is_group(obj: Any) -> bool:
    """A container whose members FreeCAD lists under it (Body, App::Part, assembly, folder, ...)."""
    group = _prop(obj, "Group")
    return isinstance(group, (list, tuple))


def is_helper(obj: Any) -> bool:
    """Origins and their planes, axes and point: left out of the tree."""
    if _type(obj) in HELPER_TYPES:
        return True
    try:
        return any(_type(o) == "App::Origin" for o in getattr(obj, "InList", None) or [])
    except Exception:
        return False


def is_assembly(obj: Any) -> bool:
    """An assembly: FreeCAD's own, or an App::Part that holds only links (one made without the Assembly
    workbench). The copies that show an assembly exploded or on a board (explode_assembly) are not."""
    t = _type(obj)
    if _prop(obj, "ExplodedFrom"):
        return False
    if t == "Assembly::AssemblyObject":
        return True
    if t != "App::Part":
        return False
    parts = [o for o in (_prop(obj, "Group") or []) if _is_object(o) and not is_helper(o)]
    return bool(parts) and all(_type(o).startswith("App::Link") for o in parts)


def claimed_children(obj: Any) -> List[Any]:
    """The objects ``obj`` holds in the tree, before nesting (see the module docstring)."""
    t = _type(obj)
    out: List[Any] = []
    if t == "PartDesign::Body":
        out.extend(linked_objects(_prop(obj, "BaseFeature")))
    if is_group(obj):
        out.extend(o for o in _prop(obj, "Group") if _is_object(o))
    if t.startswith("PartDesign::"):
        for name in PARTDESIGN_PROFILES:
            out.extend(o for o in linked_objects(_prop(obj, name)) if _is_2d(o))
        out.extend(linked_objects(_prop(obj, "Transformations")))  # MultiTransform
    elif t.startswith("TechDraw::"):
        if t == "TechDraw::DrawPage":
            out.extend(linked_objects(_prop(obj, "Template")))
        out.extend(linked_objects(_prop(obj, "Views")))  # pages and projection groups
        if t not in DRAWING_ANNOTATIONS and t != "TechDraw::DrawPage":
            out.extend(o for o in (getattr(obj, "InList", None) or []) if _type(o) in DRAWING_ANNOTATIONS)
    else:
        for name in CLAIM_PROPERTIES:
            out.extend(linked_objects(_prop(obj, name)))
        if t == "Part::Thickness":
            out.extend(linked_objects(_prop(obj, "Faces")))
    seen: Set[str] = set()
    unique = []
    for o in out:
        if o.Name != obj.Name and o.Name not in seen:
            seen.add(o.Name)
            unique.append(o)
    return unique


def tree_icon(obj: Any) -> str:
    """A small set of icon names for the browser: what kind of object this is."""
    t = _type(obj)
    ns, _, short = t.partition("::")
    proxy = type(_prop(obj, "Proxy")).__name__ if _prop(obj, "Proxy") is not None else ""
    if t == "PartDesign::Body":
        return "body"
    if ns == "Sketcher":
        return "sketch"
    if ns == "TechDraw":
        return "drawing"
    if ns == "Spreadsheet":
        return "sheet"
    if ns == "Mesh":
        return "mesh"
    if t.startswith("App::Link"):
        return "link"
    if t == "App::Part" or (ns == "Assembly" and short.startswith("Assembly")):
        return "part"
    if is_group(obj) and ns in ("App", "Assembly"):
        return "folder"  # folders, and the Joints group of an assembly
    if "Joint" in proxy or "Joint" in short:
        return "joint"
    if ns in ("App", "PartDesign") and short in _DATUMS:
        return "datum"
    if ns == "PartDesign":
        if short in _PD_ADDITIVE or short.startswith("Additive"):
            return "add"
        if short in _PD_SUBTRACTIVE or short.startswith("Subtractive"):
            return "cut"
    if short == "Cut":
        return "cut"
    if short in _BOOLEANS:
        return "boolean"
    if short in _DRESSUP:
        return "dressup"
    if short in _PATTERNS or "Array" in proxy:
        return "pattern"
    if ns == "Part" and short in _PART_ADDITIVE:
        return "add"
    if ns == "Part" and short in _PRIMITIVES:
        return "primitive"
    if _is_2d(obj):
        return "sketch"
    return "solid" if _prop(obj, "Shape") is not None else "object"


def _has_error(obj: Any) -> bool:
    try:
        state = getattr(obj, "State", None) or []
        return "Invalid" in state or "Error" in state
    except Exception:
        return False


def _reachable(claims: Dict[str, List[str]]) -> Dict[str, Set[str]]:
    """For each object, everything below it through claims (iterative: chains can be long)."""
    memo: Dict[str, Set[str]] = {}
    for start in claims:
        if start in memo:
            continue
        acc: Dict[str, Set[str]] = {start: set()}
        stack = [(start, iter(claims[start]))]
        while stack:
            name, it = stack[-1]
            k = next(it, None)
            if k is None:
                stack.pop()
                memo[name] = acc.pop(name)
                if stack:
                    acc[stack[-1][0]].update(memo[name], (name,))
            elif k in memo:
                acc[name].update(memo[k], (k,))
            elif k in acc:  # a loop: k is on the current path
                acc[name].add(k)
            else:
                acc[k] = set()
                stack.append((k, iter(claims[k])))
    return memo


def design_tree(doc: Optional[Any]) -> Dict[str, Any]:
    """The document as nested nodes ``{name, label, type, icon, visible, error, group?, suppressed?,
    children?}`` (Bodies also with ``features``, their history in order, and ``tip``; assemblies with
    ``assembly``; a copy that shows one exploded or on a board with ``shows``, the assembly's name, and
    ``layout``; the plate under a board with ``board_for``)
    in document order, with a ``key`` that changes whenever anything in the tree changes."""
    objs = [o for o in (getattr(doc, "Objects", None) or []) if not is_helper(o)] if doc is not None else []
    by_name = {o.Name: o for o in objs}
    claims = {o.Name: [c.Name for c in claimed_children(o) if c.Name in by_name] for o in objs}

    # What a descendant holds goes under that descendant, not also under this object
    # (FreeCAD does this for Bodies: Pad holds its sketch, so the Body does not list it).
    below = _reachable(claims)
    for name, kids in claims.items():
        nested: Set[str] = set()
        for k in kids:
            nested.update(below.get(k, ()))
        claims[name] = [k for k in kids if k not in nested]

    # One parent each: the first claimer in document order, and never one of its own descendants.
    parent: Dict[str, str] = {}
    for o in objs:
        for k in claims[o.Name]:
            if k in parent:
                continue
            up: Optional[str] = o.Name
            while up is not None and up != k:
                up = parent.get(up)
            if up is None:
                parent[k] = o.Name

    def make(name: str) -> Dict[str, Any]:
        o = by_name[name]
        visible = _prop(o, "Visibility")
        n: Dict[str, Any] = {
            "name": name,
            "label": str(getattr(o, "Label", name) or name),
            "type": _type(o),
            "icon": tree_icon(o),
            "visible": True if visible is None else bool(visible),
            "error": _has_error(o),
        }
        if is_group(o):
            n["group"] = True
        if _prop(o, "Suppressed") is True:
            n["suppressed"] = True
        if is_assembly(o):
            n["assembly"] = True
        shows, plate = _prop(o, "ExplodedFrom"), _prop(o, "BoardFor")
        if shows and isinstance(shows, str):  # explode_assembly's copy of that assembly
            n["shows"] = shows
            n["layout"] = "board" if _prop(o, "ExplodedLayout") == "board" else "exploded"
        if plate and isinstance(plate, str):
            n["board_for"] = plate
        if n["type"] == "PartDesign::Body":  # the feature history, for moving features up and down
            n["features"] = [f.Name for f in (_prop(o, "Group") or []) if f.Name in by_name]
            tip = _prop(o, "Tip")
            n["tip"] = tip.Name if tip is not None and _is_object(tip) else None
        return n

    roots: List[Dict[str, Any]] = []
    placed: Set[str] = set()

    def grow(name: str) -> None:
        root = make(name)
        placed.add(name)
        roots.append(root)
        stack = [(root, name, 1)]
        while stack:
            n, at, depth = stack.pop()
            if depth >= MAX_DEPTH:
                continue  # deeper objects become top-level nodes below
            kids = [k for k in claims[at] if parent.get(k) == at and k not in placed]
            if kids:
                n["children"] = []
                for k in kids:
                    placed.add(k)
                    child = make(k)
                    n["children"].append(child)
                    stack.append((child, k, depth + 1))

    for o in objs:
        if o.Name not in parent and o.Name not in placed:
            grow(o.Name)
    for o in objs:  # left over: caught in a claim loop (a broken document), or too deep
        if o.Name not in placed:
            grow(o.Name)
    body = json.dumps(roots, sort_keys=True, separators=(",", ":"))
    return {"key": hashlib.sha1(body.encode("utf-8")).hexdigest()[:16], "count": len(objs), "objects": roots}
