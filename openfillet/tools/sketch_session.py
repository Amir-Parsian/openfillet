"""Editing a sketch by hand: the sessions behind the app's sketch editor.

The sketch is edited as a copy in a hidden scratch document, and FreeCAD's own sketch solver works out
every step there. So the model is not touched until :meth:`SketchSession.finish` writes the result to
the model's sketch in one transaction, and cancelling only closes the scratch document. What the copy
is made of:

* the geometry and constraints, as FreeCAD copies them (ids, names and construction flags included);
* the model's edges the sketch refers to (external geometry), as loose edges in the sketch's plane, in
  the same order, so that constraints on them keep their numbers;
* constraints that an expression drives get a temporary name when they have none, which finds them
  again after others were added or deleted. Their values are changed through the expression only.

Undo and redo inside the editor are snapshots of that. Everything runs on the FreeCAD thread.
"""

from __future__ import annotations

import math
import time
import uuid
from typing import Any, Callable, Dict, List, Optional, Tuple

from . import sketch_words as words
from .fc import FreeCADContext, center_of, document_placement, document_shape, feature_frame, geo_parent
from .registry import Tool, ToolError
from .sketch_tools import (_check_no_cycle, _face_owner, _support_prop, add_geometry, check_constraint_args,
                           place_on_plane, plane_placement)

MAX_UNDO = 200
MAX_ITEMS = 200  # geometry or constraints in one step
MAX_COORDINATE = 1e6  # mm
MAX_BACKDROP = 12000  # points of the model's edges shown behind the sketch
PROBE_SECONDS = 0.12  # how long a step may look for what is still free
MAX_FREE = 12  # of them told in words
TEMP_NAME = "of_expression_"
PLANES = ("XY", "XZ", "YZ")
GEOMETRY_KINDS = ("line", "circle", "arc", "rectangle", "slot", "point", "polygon")
SOLVER_WORDS = {
    -1: "the solver found no position that satisfies every constraint",
    -2: "a constraint says what others already say",
    -3: "constraints contradict each other",
    -4: "there are more constraints than the geometry has room for",
    -5: "a constraint does not fit its geometry",
}
_LINES, _ROUND = ("line",), ("circle", "arc")


def _num(x: Any, what: str = "a coordinate") -> float:
    if isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(x) or abs(x) > MAX_COORDINATE:
        raise ToolError("%s must be a number of at most %g" % (what, MAX_COORDINATE))
    return float(x)


def _int(x: Any, what: str) -> int:
    if isinstance(x, bool) or not isinstance(x, (int, float)) or x != int(x):
        raise ToolError("%s must be a whole number" % what)
    return int(x)


def _point(p: Any) -> Tuple[float, float]:
    if not isinstance(p, (list, tuple)) or len(p) != 2:
        raise ToolError("a point is [x, y]")
    return _num(p[0]), _num(p[1])


def _list(x: Any, what: str) -> List[Any]:
    if x is None:
        return []
    if not isinstance(x, list) or len(x) > MAX_ITEMS:
        raise ToolError("%s must be a list of at most %d" % (what, MAX_ITEMS))
    return x


def _r(x: float) -> float:
    return round(float(x), 6) + 0.0


def _sketch_hash(sk) -> str:
    """Whether the model's sketch is still the one that was opened (its geometry and constraints)."""
    rows = [repr(read_geometry(sk, i, g)) for i, g in enumerate(sk.Geometry)]
    rows += [repr(_constraint(c, i)) for i, c in enumerate(sk.Constraints)]
    return "\n".join(rows)


def _all_geometry(sk) -> Tuple[List[Any], List[int]]:
    """Every curve of the sketch for :func:`_put_geometry`, and which points are construction geometry."""
    geometry = sk.Geometry
    return geometry, [i for i, g in enumerate(geometry) if type(g).__name__ in ("Point", "GeomPoint") and sk.getConstruction(i)]


def _put_geometry(sk, all_geometry: Tuple[List[Any], List[int]]) -> None:
    sk.Geometry, points = all_geometry
    for i in points:  # FreeCAD 1.0 forgets it for points (curves carry it with them)
        if not sk.getConstruction(i):
            sk.toggleConstruction(i)


def read_geometry(sk, i: int, g: Any) -> Dict[str, Any]:
    """A sketch curve for the page: {i, kind, p, x?}; i < 0 for the model's edges."""
    name = type(g).__name__
    out: Dict[str, Any] = {"i": i}
    if name == "LineSegment":
        out.update(kind="line", p=[_r(v) for v in (g.StartPoint.x, g.StartPoint.y, g.EndPoint.x, g.EndPoint.y)])
    elif name == "Circle":
        c = center_of(g)
        out.update(kind="circle", p=[_r(c.x), _r(c.y), _r(g.Radius)])
    elif name == "ArcOfCircle":
        c = center_of(g)
        a, b = g.StartPoint, g.EndPoint
        if g.Circle.Axis.z < 0:  # a sketch counts every arc counter-clockwise
            a, b = b, a
        out.update(kind="arc", p=[_r(c.x), _r(c.y), _r(g.Radius), round(math.atan2(a.y - c.y, a.x - c.x), 9),
                                  round(math.atan2(b.y - c.y, b.x - c.x), 9)])
    elif name in ("Point", "GeomPoint"):
        out.update(kind="point", p=[_r(g.X), _r(g.Y)])
    else:
        try:
            pts = g.toShape().discretize(33)
        except Exception:
            pts = []
        out.update(kind="curve", p=[[_r(v.x), _r(v.y)] for v in pts] or [[0.0, 0.0], [0.0, 0.0]])
    if i >= 0 and sk.getConstruction(i):
        out["x"] = 1
    return out


def _constraint(c: Any, i: int) -> Dict[str, Any]:
    item: Dict[str, Any] = {"i": i, "type": c.Type, "g": [int(c.First), int(c.FirstPos), int(c.Second),
                                                         int(c.SecondPos), int(c.Third), int(c.ThirdPos)]}
    if c.Type in words.DIMENSIONS:
        item["value"] = _r(math.degrees(c.Value) if c.Type == "Angle" else c.Value)
        item["driving"] = bool(c.Driving)
    if c.Name and not c.Name.startswith(TEMP_NAME):
        item["name"] = c.Name
    return item


def _external(sk) -> List[Any]:
    """The model's edges in the sketch, without its two axes."""
    geo = getattr(sk, "ExternalGeo", None)
    return list(geo[2:]) if geo else []


def _polyline(edge: Any, to_sketch: Any) -> List[List[float]]:
    straight = type(edge.Curve).__name__ in ("Line", "LineSegment")
    pts = [v.Point for v in edge.Vertexes] if straight else edge.discretize(25)
    return [[_r(p.x), _r(p.y)] for p in (to_sketch.multVec(p) for p in pts)]


class SketchSession:
    """One sketch being edited. ``target``: {"sketch": name} to change a sketch of the model, or a new
    one: {"plane": "XY", "offset": mm, "body": name, "new" or "none"} or {"object": name, "face": "Face6"}."""

    def __init__(self, ctx: FreeCADContext, target: Dict[str, Any]) -> None:
        self.id = uuid.uuid4().hex[:12]
        self.App = ctx.App
        self.rev = 0
        self.undo_stack: List[Any] = []
        self.redo_stack: List[Any] = []
        self.dragging: Optional[Dict[str, Any]] = None
        self.expressions: Dict[str, Tuple[str, str]] = {}  # constraint name here -> (its name there, expression)
        self.exts: List[Dict[str, Any]] = []  # {shape, object?, edge?}: object and edge when added here
        self.opened = ""
        self.sketch: Optional[str] = None
        model = ctx.active_doc(create=True)
        source = self._target(ctx, target)
        self.scratch = self.App.newDocument("SketchEditor", hidden=True, temp=True)
        self.name = self.scratch.Name
        try:
            self.scratch.UndoMode = 0
            self.sk = self.scratch.addObject("Sketcher::SketchObject", "Sketch")
            if source is not None:
                self._copy_from(source)
            self.code = self.sk.solve()
            self.free: List[Dict[str, Any]] = []
            self._look_for_freedom()
        except BaseException:
            self.close()
            raise
        finally:
            self.App.setActiveDocument(model.Name)

    # ------------------------------------------------------------------
    # opening
    # ------------------------------------------------------------------
    def _target(self, ctx: FreeCADContext, target: Dict[str, Any]) -> Any:
        """Check where the sketch is, or will be; returns the model's sketch to copy (None: a new one)."""
        if target.get("sketch"):
            sk = ctx.get(str(target["sketch"]))
            if not sk.TypeId.startswith("Sketcher::SketchObject"):
                raise ToolError("%s is not a sketch" % sk.Label)
            self.sketch, self.label, self.opened = sk.Name, sk.Label, _sketch_hash(sk)
            self.target = {"sketch": sk.Name}
            self.local, self.world = sk.Placement, document_placement(sk)
            body = ctx.body_of(sk)
            support = self._support(sk)
            self._backdrop(ctx, self._before(body, sk) if body is not None else None, sk, support)
            self.where = "%s.%s" % support if support else body.Label if body is not None else ""
            return sk
        self.label = ctx.unique_label("Sketch") or "Sketch"
        if target.get("object"):
            owner = _face_owner(ctx.get_shape_obj(str(target["object"])))
            face = str(target.get("face") or "")
            try:
                shape = owner.Shape.getElement(face)
            except Exception:
                raise ToolError("%s has no %s any more; pick the face again" % (owner.Label, face or "face"))
            if not face.startswith("Face") or type(shape.Surface).__name__ != "Plane":
                raise ToolError("%s is not flat; a sketch needs a flat face" % face)
            self.target = {"object": owner.Name, "face": face}
            self.local = self._on_face(owner, face)
            parent = geo_parent(owner)
            self.world = document_placement(parent).multiply(self.local) if parent is not None else self.local
            self.where = "%s of %s" % (face, owner.Label)
            self._backdrop(ctx, owner, None, (owner.Name, face))
            return None
        plane = str(target.get("plane") or "XY")
        if plane not in PLANES:
            raise ToolError("the plane is XY, XZ or YZ")
        offset = _num(target.get("offset") or 0.0, "the offset")
        body = self._body(ctx, target.get("body"))
        self.target = {"plane": plane, "offset": offset, "body": body if isinstance(body, str) else body.Name}
        self.local = plane_placement(ctx, plane, offset)
        self.world = self.local if isinstance(body, str) else document_placement(body).multiply(self.local)
        self.where = "%s plane%s" % (plane, ", %s mm up" % words.fmt(offset) if offset else "")
        self._backdrop(ctx, None, None, None)
        return None

    @staticmethod
    def _body(ctx: FreeCADContext, ref: Any) -> Any:
        """The Body a new sketch goes into: an object, "new" or "none"."""
        ref = str(ref or "")
        if ref in ("new", "none"):
            return ref
        if ref:
            body = ctx.get(ref)
            if body.TypeId != "PartDesign::Body":
                raise ToolError("%s is not a Body" % body.Label)
            return body
        bodies = [o for o in ctx.active_doc().Objects if o.TypeId == "PartDesign::Body"]
        return bodies[0] if len(bodies) == 1 else "new"

    def _on_face(self, owner: Any, face: str) -> Any:
        """Where FreeCAD puts a sketch attached to this face (without attaching anything)."""
        import Part  # type: ignore

        engine = Part.AttachEngine("Attacher::AttachEnginePlane")
        engine.References = [(owner, face)]
        engine.Mode = "FlatFace"
        return engine.calculateAttachedPlacement(self.App.Placement())

    @staticmethod
    def _support(sk: Any) -> Optional[Tuple[str, str]]:
        """(object, face) a sketch is attached to, or None (an origin plane, or nowhere)."""
        for obj, subs in getattr(sk, _support_prop(sk), None) or []:
            for sub in ([subs] if isinstance(subs, str) else subs):
                if str(sub).split(".")[-1].startswith("Face"):
                    return obj.Name, str(sub).split(".")[-1]
        return None

    @staticmethod
    def _before(body: Any, sk: Any) -> Any:
        """The last feature with a solid that comes before ``sk`` in its Body (None: there is none)."""
        last = None
        for obj in body.Group:
            if obj == sk or obj in sk.InListRecursive:
                break
            if obj.TypeId.startswith("PartDesign::") and getattr(obj, "Shape", None) is not None and obj.Shape.Solids:
                last = obj
        return last

    def _backdrop(self, ctx: FreeCADContext, solid: Any, sk: Any, support: Optional[Tuple[str, str]]) -> None:
        """The model's edges behind the sketch, projected onto its plane: ``self.refs`` are those of the
        face it lies on, which can be used as references; ``self.lines`` are only to look at."""
        doc = ctx.active_doc()
        self.refs: List[Dict[str, Any]] = []
        self.lines: List[List[List[float]]] = []
        used = set()
        if support is not None:
            owner = doc.getObject(support[0])
            to_sketch = self.local.inverse()
            try:
                face = owner.Shape.getElement(support[1])
                for n, edge in enumerate(owner.Shape.Edges, 1):
                    if any(edge.isSame(e) for e in face.Edges):
                        self.refs.append({"object": owner.Name, "edge": "Edge%d" % n, "p": _polyline(edge, to_sketch)})
                        used.add(n)
            except Exception:
                self.refs = []
        budget = MAX_BACKDROP
        solids = [(solid, geo_parent(solid))] if solid is not None else []
        if not solids and sk is None:
            solids = [(o, None) for o in doc.Objects if self._shown_solid(o)]
        to_sketch = self.world.inverse()
        for obj, parent in solids:
            try:
                shape = document_shape(obj)
                for n, edge in enumerate(shape.Edges, 1):
                    if support is not None and obj.Name == support[0] and n in used:
                        continue
                    line = _polyline(edge, to_sketch)
                    budget -= len(line)
                    if budget < 0:
                        return
                    if max(abs(p[0] - line[0][0]) + abs(p[1] - line[0][1]) for p in line) > 1e-6:
                        self.lines.append(line)
            except Exception:
                continue

    @staticmethod
    def _shown_solid(obj: Any) -> bool:
        parent = geo_parent(obj)
        if parent is not None and parent.TypeId == "PartDesign::Body":
            return False  # its Body shows it
        shape = getattr(obj, "Shape", None)
        return bool(getattr(obj, "Visibility", True)) and shape is not None and not shape.isNull() and bool(shape.Solids)

    def _copy_from(self, source: Any) -> None:
        for g in _external(source):
            self._add_external({"shape": g.toShape()})
        constraints = source.Constraints
        self._write(_all_geometry(source), constraints)
        for path, expression in getattr(source, "ExpressionEngine", None) or []:
            i = self._expression_index(path, constraints)
            if i is None:
                continue
            name = self.sk.Constraints[i].Name
            there = name
            if not name:
                name, there = "%s%d" % (TEMP_NAME, i), ""
                self.sk.renameConstraint(i, name)
            self.expressions[name] = (there, expression)

    @staticmethod
    def _expression_index(path: str, constraints: List[Any]) -> Optional[int]:
        """The constraint an expression's path is about ("Constraints[3]", ".Constraints.width")."""
        path = path.lstrip(".")
        if path.startswith("Constraints["):
            try:
                i = int(path[len("Constraints["):].split("]")[0])
            except ValueError:
                return None
            return i if i < len(constraints) else None
        if path.startswith("Constraints."):
            name = path[len("Constraints."):]
            for i, c in enumerate(constraints):
                if c.Name == name:
                    return i
        return None

    # ------------------------------------------------------------------
    # the scratch sketch
    # ------------------------------------------------------------------
    def _write(self, geometry: Tuple[List[Any], List[int]], constraints: List[Any]) -> None:
        self.sk.Constraints = []  # first: none may point at geometry that is not there
        _put_geometry(self.sk, geometry)
        self.sk.Constraints = constraints

    def _add_external(self, ext: Dict[str, Any]) -> None:
        part = self.scratch.addObject("Part::Feature", "Reference")
        part.Shape = ext["shape"]
        self.sk.addExternal(part.Name, "Edge1" if part.Shape.Edges else "Vertex1")
        self.exts = self.exts + [ext]

    def _snapshot(self) -> Tuple[Any, Any, List[Dict[str, Any]], Dict[str, Tuple[str, str]]]:
        return _all_geometry(self.sk), self.sk.Constraints, self.exts, dict(self.expressions)

    def _restore(self, snap: Any) -> None:
        geometry, constraints, exts, self.expressions = snap[0], snap[1], snap[2], dict(snap[3])
        if exts is not self.exts:
            self.sk.Constraints = []
            keep = 0
            while keep < min(len(exts), len(self.exts)) and exts[keep] is self.exts[keep]:
                keep += 1
            for k in range(len(self.exts) - 1, keep - 1, -1):
                self.sk.delExternal(k)
            self.exts = self.exts[:keep]
            for ext in exts[keep:]:
                self._add_external(ext)
        self._write(geometry, constraints)
        self.code = self.sk.solve()

    def _kinds(self) -> List[str]:
        names = {"LineSegment": "line", "Circle": "circle", "ArcOfCircle": "arc", "Point": "point", "GeomPoint": "point"}
        return [names.get(type(g).__name__, "curve") for g in self.sk.Geometry]

    def _kind(self, g: int, kinds: List[str]) -> str:
        """The kind of any geometry a constraint may name; ToolError if there is none."""
        if g in (-1, -2):
            return "line"
        if g < -2:
            ext = _external(self.sk)
            if -g - 3 < len(ext):
                return read_geometry(self.sk, g, ext[-g - 3])["kind"]
        elif g < len(kinds):
            return kinds[g]
        raise ToolError("there is no such geometry in the sketch any more")

    def _check_pos(self, g: int, pos: int, kinds: List[str]) -> None:
        allowed = {"line": (1, 2), "arc": (1, 2, 3), "circle": (3,), "point": (1,), "curve": (1, 2)}[self._kind(g, kinds)]
        if g in (-1, -2):
            allowed = (1,) if g == -1 else ()
        if pos not in allowed:
            raise ToolError("%s has no such point" % words.geometry_name(g, kinds))

    def _check_constraint(self, kind: str, args: List[Any], kinds: List[str]) -> Tuple[List[int], Optional[float]]:
        """FreeCAD ends the process on some malformed constraints, so each one is checked first."""
        check_constraint_args(kind, args)
        value = None
        if kind in words.DIMENSIONS:
            value = _num(args[-1], "the value")
            args = args[:-1]
            if kind in ("Distance", "Radius", "Diameter") and value <= 0:
                raise ToolError("the value must be more than 0")
        ids = [_int(x, "a constraint's argument") for x in args]
        # which arguments are geometry and which are points
        n = len(ids)
        if kind in ("Horizontal", "Vertical", "Coincident") and n == 4 or kind in ("DistanceX", "DistanceY") and n == 4:
            pairs = [(ids[0], ids[1]), (ids[2], ids[3])]
        elif kind == "PointOnObject" or n == 3 and kind in ("Perpendicular", "Tangent", "Distance"):
            pairs = [(ids[0], ids[1]), (ids[2], 0)]
        elif kind == "Symmetric":
            pairs = [(ids[0], ids[1]), (ids[2], ids[3]), (ids[4], ids[5] if n == 6 else 0)]
        elif n == 4:
            pairs = [(ids[0], ids[1]), (ids[2], ids[3])]
        elif n == 2 and kind in ("DistanceX", "DistanceY"):
            pairs = [(ids[0], ids[1])]
        else:
            pairs = [(g, 0) for g in ids]
        for g, pos in pairs:
            if pos:
                self._check_pos(g, pos, kinds)
            elif (n in (3, 4, 5, 6) and kind in ("Coincident", "Symmetric")) and not (kind == "Symmetric" and (g, 0) == pairs[-1]):
                raise ToolError("%s needs points" % kind.lower())
        if len({(g, p) for g, p in pairs}) < len(pairs):
            raise ToolError("pick two different things")
        if all(g < 0 for g, _ in pairs):
            raise ToolError("the axes and the model's edges do not move; pick something of the sketch too")
        shapes = [self._kind(g, kinds) for g, _ in pairs]
        bare = [k for k, (_, p) in zip(shapes, pairs) if not p]
        need = {"Parallel": _LINES, "Horizontal": _LINES, "Vertical": _LINES, "Angle": _LINES, "DistanceX": _LINES,
                "DistanceY": _LINES, "Radius": _ROUND, "Diameter": _ROUND}.get(kind)
        if kind == "Distance":
            need = _LINES
        if kind == "Angle" and n == 4:
            bare = shapes
        if kind == "Symmetric" and n == 5:
            need = _LINES
        if need and any(k not in need for k in bare):
            raise ToolError("%s is for %s" % (kind.lower(), "straight lines" if need is _LINES else "circles and arcs"))
        if "point" in bare:
            raise ToolError("%s needs a curve" % kind.lower())
        if kind == "Equal" and len({k in _ROUND for k in shapes}) > 1:
            raise ToolError("equal needs two lines, or two circles or arcs")
        if kind == "Tangent" and n == 2 and set(shapes) == {"line"}:
            raise ToolError("tangent needs a circle or an arc")
        return ids, value

    def _add_constraint(self, item: Any, kinds: List[str]) -> Optional[int]:
        import Sketcher  # type: ignore

        if not isinstance(item, dict):
            raise ToolError("a constraint is {type, args}")
        kind = str(item.get("type") or "")
        ids, value = self._check_constraint(kind, _list(item.get("args"), "args"), kinds)
        if kind in ("Tangent", "Perpendicular"):
            ids = self._at_the_corner(ids)
        if value is not None:
            ids = ids + [math.radians(value) if kind == "Angle" else value]  # type: ignore[list-item]
        try:
            return self.sk.addConstraint(Sketcher.Constraint(kind, *ids))
        except Exception as exc:
            raise ToolError("FreeCAD did not take the constraint: %s" % exc)

    def _at_the_corner(self, ids: List[int]) -> List[int]:
        """Tangent and perpendicular curves that already share an end are joined by that one constraint,
        as in FreeCAD: it takes the place of the coincident one, which would say the same twice."""
        pair = (ids[0], ids[2]) if len(ids) == 4 else (ids[0], ids[1]) if len(ids) == 2 else None
        if pair is None:
            return ids
        for i, c in enumerate(self.sk.Constraints):
            if c.Type != "Coincident" or {c.First, c.Second} != set(pair) or 3 in (c.FirstPos, c.SecondPos):
                continue
            ends = {c.First: int(c.FirstPos), c.Second: int(c.SecondPos)}
            if len(ids) == 4 and (ends[ids[0]], ends[ids[2]]) != (ids[1], ids[3]):
                continue
            self.sk.delConstraint(i)
            return [pair[0], ends[pair[0]], pair[1], ends[pair[1]]]
        return ids

    # ------------------------------------------------------------------
    # steps
    # ------------------------------------------------------------------
    def _step(self, change: Callable[[], None]) -> None:
        """One undoable step; if ``change`` fails, or the solver finds no answer, nothing changes."""
        before, code = self._snapshot(), self.code
        self.dragging = None
        try:
            change()
            self.code = self.sk.solve()
            if self.code in (-1, -5) and code not in (-1, -5):
                raise ToolError("not done: %s" % SOLVER_WORDS[self.code])
        except BaseException as exc:
            self._restore(before)
            if isinstance(exc, (ToolError, KeyboardInterrupt, SystemExit)):
                raise
            raise ToolError("FreeCAD could not do that: %s" % (str(exc) or type(exc).__name__))
        self._done(before)

    def _done(self, before: Any) -> None:
        self.undo_stack.append(before)
        del self.undo_stack[:-MAX_UNDO]
        self.redo_stack = []
        self._look_for_freedom()
        self.rev += 1

    def _add_auto(self, items: List[Any]) -> None:
        """Constraints the page inferred while drawing: each is kept only if the sketch stays sound."""
        code = self.sk.solve() if items else 0
        for item in items:
            before = self.sk.Constraints
            try:
                self._add_constraint(item, self._kinds())
                now = self.sk.solve()
                if now in (0, code) and not self.sk.RedundantConstraints:
                    code = now
                    continue
            except ToolError:
                pass
            self.sk.Constraints = before
            self.sk.solve()

    def do(self, ctx: FreeCADContext, op: str, a: Dict[str, Any]) -> Dict[str, Any]:
        """Run one step of the editor and return the sketch as it is then."""
        handler = getattr(self, "op_" + op, None) if op.replace("_", "").isalpha() else None
        if handler is None:
            raise ToolError("the sketch editor has no %r step" % op[:40])
        handler(ctx, a)
        return self.state()

    def op_add(self, ctx: FreeCADContext, a: Dict[str, Any]) -> None:
        """geometry: items as the create_sketch tool takes them; auto: constraints the page inferred
        (dropped when they do not fit); constraints: ones the user gave (a typed length)."""
        items = []
        for g in _list(a.get("geometry"), "geometry"):
            if not isinstance(g, dict) or g.get("type") not in GEOMETRY_KINDS:
                raise ToolError("the sketch editor draws %s" % ", ".join(GEOMETRY_KINDS))
            items.append(self._checked(g))
        if not items:
            raise ToolError("there is nothing to draw")

        def change() -> None:
            add_geometry(ctx, self.sk, items)
            self._add_auto(_list(a.get("auto"), "auto"))
            for c in _list(a.get("constraints"), "constraints"):
                self._add_constraint(c, self._kinds())

        self._step(change)

    @staticmethod
    def _checked(g: Dict[str, Any]) -> Dict[str, Any]:
        out: Dict[str, Any] = {"type": g["type"], "construction": bool(g.get("construction"))}
        for key in ("start", "end", "center", "center2", "corner"):
            if g.get(key) is not None:
                out[key] = list(_point(g[key]))
        for key in ("radius", "width", "height", "start_angle", "end_angle"):
            if g.get(key) is not None:
                out[key] = _num(g[key], key)
        for key in ("radius", "width", "height"):
            if key in out and out[key] < 1e-6:
                raise ToolError("that is too small to draw")
        for p, q in (("start", "end"), ("center", "center2")):
            if p in out and q in out and math.dist(out[p], out[q]) < 1e-6:
                raise ToolError("that is too small to draw")
        if g.get("points") is not None:
            out["points"] = [list(_point(p)) for p in _list(g["points"], "points")]
            out["closed"] = bool(g.get("closed"))
        return out

    def op_constrain(self, ctx: FreeCADContext, a: Dict[str, Any]) -> None:
        items = _list(a.get("constraints"), "constraints")

        def change() -> None:
            for item in items:
                self._add_constraint(item, self._kinds())

        self._step(change)

    def _index(self, i: Any) -> int:
        i = _int(i, "the constraint")
        if not 0 <= i < len(self.sk.Constraints):
            raise ToolError("there is no such constraint any more")
        return i

    def op_value(self, ctx: FreeCADContext, a: Dict[str, Any]) -> None:
        i = self._index(a.get("constraint"))
        c = self.sk.Constraints[i]
        if c.Type not in words.DIMENSIONS:
            raise ToolError("this constraint has no value")
        if c.Name in self.expressions:
            raise ToolError("this value comes from the expression %s; change it there, or in the Properties panel"
                            % self.expressions[c.Name][1])
        if not c.Driving:
            raise ToolError("this is a reference dimension: it only measures. Make it driving first")
        value = _num(a.get("value"), "the value")
        if c.Type in ("Distance", "Radius", "Diameter") and value <= 0:
            raise ToolError("the value must be more than 0")

        def change() -> None:
            self.sk.setDatum(i, self.App.Units.Quantity("%r %s" % (value, "deg" if c.Type == "Angle" else "mm")))

        self._step(change)

    def op_driving(self, ctx: FreeCADContext, a: Dict[str, Any]) -> None:
        i = self._index(a.get("constraint"))
        c = self.sk.Constraints[i]
        if c.Type not in words.DIMENSIONS or c.Name in self.expressions:
            raise ToolError("only a dimension without an expression can be a reference")
        self._step(lambda: self.sk.setDriving(i, bool(a.get("driving"))))

    def op_delete(self, ctx: FreeCADContext, a: Dict[str, Any]) -> None:
        geometry = {_int(g, "geometry") for g in _list(a.get("geometry"), "geometry")}
        constraints = {self._index(c) for c in _list(a.get("constraints"), "constraints")}
        count = len(self.sk.Geometry)
        outside = sorted(g for g in geometry if g < 0)
        for g in outside:
            if g > -3 or -g - 3 >= len(self.exts):
                raise ToolError("the axes stay")
            if not self.exts[-g - 3].get("object"):
                raise ToolError("this reference was in the sketch before; only references added here can be deleted")
        if any(g >= count for g in geometry) or not geometry | constraints:
            raise ToolError("there is nothing to delete")

        def change() -> None:
            for i in sorted(constraints, reverse=True):
                self.sk.delConstraint(i)
            for g in sorted((g for g in geometry if g >= 0), reverse=True):
                if g < len(self.sk.Geometry):  # (a spline takes its own helper geometry with it)
                    self.sk.delGeometry(g)
            for g in outside:  # the last one first
                k = -g - 3
                self.sk.delExternal(k)
                self.exts = self.exts[:k] + self.exts[k + 1:]

        self._step(change)

    def op_construction(self, ctx: FreeCADContext, a: Dict[str, Any]) -> None:
        ids = [_int(g, "geometry") for g in _list(a.get("geometry"), "geometry")]
        if not ids or any(not 0 <= g < len(self.sk.Geometry) for g in ids):
            raise ToolError("pick curves of the sketch")
        on = bool(a.get("on"))

        def change() -> None:
            for g in ids:
                if bool(self.sk.getConstruction(g)) != on:
                    self.sk.toggleConstruction(g)

        self._step(change)

    def op_trim(self, ctx: FreeCADContext, a: Dict[str, Any]) -> None:
        g = _int(a.get("geometry"), "geometry")
        if not 0 <= g < len(self.sk.Geometry) or self._kinds()[g] == "point":
            raise ToolError("pick a curve of the sketch to trim")
        x, y = _point(a.get("point"))
        self._step(lambda: self.sk.trim(g, self.App.Vector(x, y, 0)))

    def op_reference(self, ctx: FreeCADContext, a: Dict[str, Any]) -> None:
        """Use an edge of the face the sketch lies on (one of ``refs``) in constraints."""
        for ref in self.refs:
            if (ref["object"], ref["edge"]) == (a.get("object"), a.get("edge")):
                break
        else:
            raise ToolError("only edges of the face the sketch lies on can be references here")
        if any(e.get("object") == ref["object"] and e.get("edge") == ref["edge"] for e in self.exts):
            raise ToolError("this edge is a reference already")
        edge = ctx.get(ref["object"]).Shape.getElement(ref["edge"]).copy()
        edge.transformShape(self.local.inverse().toMatrix(), True)
        self._step(lambda: self._add_external({"shape": edge, "object": ref["object"], "edge": ref["edge"]}))

    def op_undo(self, ctx: FreeCADContext, a: Dict[str, Any]) -> None:
        self._travel(self.undo_stack, self.redo_stack)

    def op_redo(self, ctx: FreeCADContext, a: Dict[str, Any]) -> None:
        self._travel(self.redo_stack, self.undo_stack)

    def _travel(self, source: List[Any], other: List[Any]) -> None:
        self._end_drag()
        if source:
            other.append(self._snapshot())
            self._restore(source.pop())
            self._look_for_freedom()
            self.rev += 1

    # ------------------------------------------------------------------
    # dragging
    # ------------------------------------------------------------------
    def _move(self, g: int, pos: int, x: float, y: float, relative: bool = False) -> None:
        move = getattr(self.sk, "moveGeometry", None) or self.sk.movePoint  # its name until FreeCAD 1.0
        move(g, pos, self.App.Vector(x, y, 0), relative)

    def drag(self, a: Dict[str, Any]) -> Dict[str, Any]:
        """Pull a point (``pos`` 1 to 3) or a curve (0) to ``to``: the solver moves it as far as the
        constraints let it. Returns only the geometry, to be quick; :meth:`op_drop` ends the drag."""
        g, pos = _int(a.get("geometry"), "geometry"), _int(a.get("pos") or 0, "pos")
        kinds = self._kinds()
        if not 0 <= g < len(kinds):
            raise ToolError("pick something of the sketch to drag")
        if pos:
            self._check_pos(g, pos, kinds)
        x, y = _point(a.get("to"))
        d = self.dragging
        if d is None or (d["g"], d["pos"]) != (g, pos):
            fx, fy = _point(a.get("from") or [x, y])
            d = self.dragging = {"g": g, "pos": pos, "before": d["before"] if d else self._snapshot(), "at": (fx, fy)}
        if self.code in (0, -2):  # with contradictions the solver has no answer to move to
            if pos or kinds[g] in ("circle", "arc", "point"):
                self._move(g, 1 if kinds[g] == "point" else pos, x, y)
            else:
                self._move(g, pos, x - d["at"][0], y - d["at"][1], True)
        d["at"] = (x, y)
        return {"session": self.id, "rev": self.rev, "geometry": self._geometry()}

    def _end_drag(self) -> Any:
        d, self.dragging = self.dragging, None
        return d["before"] if d else None

    def op_drop(self, ctx: FreeCADContext, a: Dict[str, Any]) -> None:
        """The end of a drag: one step. ``auto``: what the point was dropped on; ``cancel``: put it back."""
        before = self._end_drag()
        if before is None:
            return
        if a.get("cancel"):
            self._restore(before)
            return
        self._add_auto(_list(a.get("auto"), "auto"))
        self.code = self.sk.solve()
        self._done(before)

    # ------------------------------------------------------------------
    # what the page shows
    # ------------------------------------------------------------------
    def _geometry(self) -> List[Dict[str, Any]]:
        return [read_geometry(self.sk, i, g) for i, g in enumerate(self.sk.Geometry)]

    def _look_for_freedom(self) -> None:
        """Ask the solver what is still free: pull each point a little along x and y and see whether it
        follows. (FreeCAD 1.0 lists dependent geometry too, but not reliably.) ``self.free`` has what
        moved, ``self.looked`` says whether there was time for everything."""
        self.free, self.looked = [], True
        self.fully = False
        geometry = self._geometry()
        if self.code != 0 or not geometry:
            self.looked = self.code == 0
            return
        if self.sk.FullyConstrained:
            self.fully = True
            return
        saved = _all_geometry(self.sk)
        coordinates = [abs(v) for g in geometry if g["kind"] != "curve" for v in g["p"][:3]]
        eps = max(1e-3, 1e-3 * max(coordinates or [1.0]))
        end = time.perf_counter() + PROBE_SECONDS
        seen = set()
        points = {"line": (1, 2), "arc": (3, 1, 2), "circle": (3,), "point": (1,)}
        # where the points are before anything is pulled: joined ends are one point, told once
        places = {(g["i"], pos): tuple(round(v, 3) for v in self._at(g["i"], pos))
                  for g in geometry for pos in points.get(g["kind"], (1, 2))}

        def probe(g: int, pos: int) -> List[Tuple[float, float]]:
            moves = []
            for dx, dy in ((eps, 0.0), (0.0, eps)):
                was = self._at(g, pos)
                self._move(g, pos, was[0] + dx, was[1] + dy)
                now = self._at(g, pos)
                moves.append((now[0] - was[0], now[1] - was[1]))
            return moves

        for item in geometry:
            if time.perf_counter() > end:
                self.looked = False
                break
            g, kind, p = item["i"], item["kind"], item["p"]
            for pos in points.get(kind, (1, 2)):
                if places[(g, pos)] in seen:
                    continue
                seen.add(places[(g, pos)])
                how = words.direction_words(probe(g, pos), eps)
                if how:
                    self.free.append({"g": g, "pos": pos, "how": how})
            if kind in ("circle", "arc"):
                before = self.sk.Geometry[g]
                c = center_of(before)
                angle = 0.0 if kind == "circle" else p[3] + ((p[4] - p[3]) % (2 * math.pi)) / 2
                r = before.Radius + eps
                self._move(g, 0, c.x + r * math.cos(angle), c.y + r * math.sin(angle))
                if abs(self.sk.Geometry[g].Radius - before.Radius) > eps * 0.02:
                    self.free.append({"g": g, "pos": 0, "how": "size"})
        _put_geometry(self.sk, saved)
        self.sk.solve()
        if self.looked and not self.free:
            self.fully = True

    def _at(self, g: int, pos: int) -> Tuple[float, float]:
        v = self.sk.getPoint(g, pos)
        return float(v.x), float(v.y)

    def state(self) -> Dict[str, Any]:
        geometry = self._geometry()
        kinds = [g["kind"] for g in geometry]
        names = [c.Name for c in self.sk.Constraints]
        constraints = []
        for i, c in enumerate(self.sk.Constraints):
            item = _constraint(c, i)
            if c.Type == "InternalAlignment":
                item["hidden"] = True
            if names[i] in self.expressions:
                item["expression"] = self.expressions[names[i]][1]
            item["text"] = words.constraint_words(item, kinds)
            constraints.append(item)
        # FreeCAD counts the constraints of these lists from 1
        conflicting = [i - 1 for i in self.sk.ConflictingConstraints]
        redundant = [i - 1 for i in self.sk.RedundantConstraints]
        malformed = [i - 1 for i in self.sk.MalformedConstraints]
        status = {"ok": self.code == 0, "code": self.code, "problem": SOLVER_WORDS.get(self.code, ""),
                  "fully": self.fully, "free": self.free, "looked": self.looked,
                  "words": words.freedom_words(self.free[:MAX_FREE], kinds),
                  "more": max(0, len(self.free) - MAX_FREE),
                  "conflicting": conflicting, "redundant": redundant, "malformed": malformed}
        status.update(words.outlines(geometry))
        return {"session": self.id, "rev": self.rev, "sketch": self.sketch, "label": self.label, "where": self.where,
                "geometry": geometry, "constraints": constraints, "status": status,
                "external": [dict(read_geometry(self.sk, -3 - k, g), added=bool(self.exts[k].get("object")))
                             for k, g in enumerate(_external(self.sk))],
                "can_undo": bool(self.undo_stack), "can_redo": bool(self.redo_stack)}

    def scene(self) -> Dict[str, Any]:
        """What does not change while the sketch is edited: the model's edges behind it."""
        x, y = (self.world.Rotation.multVec(self.App.Vector(*v)) for v in ((1, 0, 0), (0, 1, 0)))
        return {"refs": self.refs, "lines": self.lines, "axes": [_axis_name(x), _axis_name(y)]}

    # ------------------------------------------------------------------
    # the end
    # ------------------------------------------------------------------
    def close(self) -> None:
        try:
            if self.name in self.App.listDocuments():
                active = self.App.ActiveDocument.Name if self.App.ActiveDocument is not None else ""
                self.App.closeDocument(self.name)
                if active in self.App.listDocuments():  # (closing makes another document the active one)
                    self.App.setActiveDocument(active)
        finally:
            self.scratch = self.sk = None

    def finish(self, ctx: FreeCADContext, replace: bool = False) -> Tuple[Dict[str, Any], str]:
        """Write the sketch to the model as one undo step (rolled back if it breaks a feature). Returns
        (what was made, a note for the copilot). ``replace``: also over changes made meanwhile."""
        self._end_drag()
        if self.code != 0:
            raise ToolError("the sketch is not finished: %s. Remove one of the marked constraints first"
                            % SOLVER_WORDS.get(self.code, "the solver cannot solve it"))
        if self.sketch is None and not self.sk.Geometry:
            raise ToolError("nothing is drawn yet")
        if self.sketch is not None:
            sk = ctx.active_doc().getObject(self.sketch)
            if sk is None:
                raise ToolError("%s is not in the model any more. Cancel, and draw it as a new sketch" % self.label)
            if not replace and _sketch_hash(sk) != self.opened:
                raise SketchChanged("%s was changed in the model while you were editing it. Finish again to replace "
                                    "that change with your sketch, or cancel to keep it" % self.label)
        made: Dict[str, Any] = {}

        def func(c: FreeCADContext, args: Dict[str, Any]) -> Dict[str, Any]:
            made.update(self._apply(c))
            return dict(made)

        ctx.run_command(Tool("sketch_editor", "", {}, func, mutates=True, category="sketch"), {})
        geometry = self._geometry()
        outline = words.outlines(geometry)
        note = "the user %s the sketch %s by hand in the sketch editor (%s; %s; %s)" % (
            "drew" if made["new"] else "edited", made["sketch"], words.summary(geometry),
            "fully constrained" if self.fully else "not fully constrained",
            "%d closed outline%s" % (outline["closed"], "" if outline["closed"] == 1 else "s")
            + (", %d open" % outline["open"] if outline["open"] else ""))
        made.update(closed=outline["closed"], open=outline["open"])
        return made, note

    def _apply(self, ctx: FreeCADContext) -> Dict[str, Any]:
        new = self.sketch is None
        sk = self._create(ctx) if new else ctx.get(self.sketch or "")
        for path, _ in list(getattr(sk, "ExpressionEngine", None) or []):
            if path.lstrip(".").startswith("Constraints"):
                sk.setExpression(path, None)
        sk.Constraints = []
        for ext in self.exts:
            if ext.get("object"):
                sk.addExternal(ext["object"], ext["edge"])
        _put_geometry(sk, _all_geometry(self.sk))
        sk.Constraints = self.sk.Constraints
        for i, c in enumerate(sk.Constraints):
            found = self.expressions.get(c.Name)
            if found is not None:
                if not found[0]:
                    sk.renameConstraint(i, "")
                sk.setExpression(".Constraints.%s" % found[0] if found[0] else "Constraints[%d]" % i, found[1])
        if len(_external(sk)) != len(self.exts):
            raise ToolError("the model's edges this sketch refers to have changed; cancel and open it again")
        ctx.active_doc().recompute()
        body = ctx.body_of(sk)
        return {"sketch": sk.Name, "label": sk.Label, "new": new, "body": body.Name if body is not None else None}

    def _create(self, ctx: FreeCADContext) -> Any:
        """The new, empty sketch in the model, on its plane or face."""
        doc = ctx.active_doc()
        if self.target.get("object"):
            owner = ctx.get(self.target["object"])
            body = ctx.body_of(owner)
            sk = (body or doc).newObject("Sketcher::SketchObject", "Sketch") if body is not None \
                else doc.addObject("Sketcher::SketchObject", "Sketch")
            frame = feature_frame(owner)
            if body is None and frame is not None:
                frame.addObject(sk)
            _check_no_cycle(sk, owner)
            setattr(sk, _support_prop(sk), (owner, [self.target["face"]]))
            sk.MapMode = "FlatFace"
            doc.recompute()
            if not sk.Placement.isSame(self.local, 1e-5):
                raise ToolError("%s is not where it was when you started; cancel and pick the face again"
                                % self.where)
            return sk
        ref = self.target["body"]
        body = None if ref == "none" else doc.addObject("PartDesign::Body", "Body") if ref == "new" else ctx.get(ref)
        sk = body.newObject("Sketcher::SketchObject", "Sketch") if body is not None \
            else doc.addObject("Sketcher::SketchObject", "Sketch")
        place_on_plane(ctx, sk, self.target["plane"], self.target["offset"], body)
        return sk


class SketchChanged(ToolError):
    """The model's sketch is not the one that was opened (finish with ``replace`` to overwrite it)."""


def _axis_name(v: Any) -> str:
    """"X", "-Y", or "" for a direction that is not along an axis of the model."""
    for name, x in (("X", v.x), ("Y", v.y), ("Z", v.z)):
        if abs(abs(x) - 1) < 1e-6:
            return name if x > 0 else "-" + name
    return ""
