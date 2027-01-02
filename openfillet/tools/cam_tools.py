"""CNC toolpaths (CAM) for milling and routing: ``generate_toolpaths``.

The part is milled from the top (+Z) out of a block of stock around it that sits on the machine bed
(a sheet on a router's spoilboard, a block in a vise); with ``flip`` the stock is then turned over and
the bottom is milled in a second setup, with its own program. The toolpaths come from
FreeCAD's CAM workbench, run without its GUI in a temporary document, so the user's model gets no CAM
objects:

- facing: the stock above the part's top (MillFace, or :func:`face_commands` for a face mill), out to the stock's
  corners;
- pockets: every upward flat face below the top, one operation per depth (PocketShape, or Adaptive
  clearing); a floor that is open at the side, such as a step, from outside the part
  (:func:`open_floors`), which FreeCAD would take for a wall. What lies under an overhang is left;
- rest milling: with ``smaller_tools``, what the larger end mills left of the pockets, the cut-outs and the
  outline (:class:`_Area`), again with PocketShape;
- drilling: the holes the ``hole`` tool recorded (``CopilotHoles``), drilled from the top with a drill
  of the recorded diameter; written here, not by FreeCAD, so it is the same on every release;
- profile: through cut-outs, then the outline, with holding tabs (Profile + the Tags dress-up). With
  ``flip`` the outline is cut last, in the bottom setup, so the part stays in the stock until then.
  Where the tabs go is decided here (:func:`tab_spots`) and FreeCAD cuts them there: its own generator
  takes the number of tabs as a hint, and makes more or fewer on some releases.

The bottom setup machines the part rotated 180 degrees about the X or Y axis through its centre: the
same operations, on the features only the bottom reaches (floors facing down, holes drilled upwards).

Two things are in modules of their own: slopes, fillets and freeform faces, roughed and finished with a ball or bull nose
mill (:mod:`openfillet.tools.cam_surface`), and setups on the part's sides, which come after these two
(:mod:`openfillet.tools.cam_sides`).

Depths are set on every operation: FreeCAD's defaults differ between releases (1.0 stops a pocket a
step above its floor). The G-code is written by :mod:`openfillet.cam.gcode` for the chosen controller, or
for one machine the project saved (:mod:`openfillet.cam.machine`, the ``cnc_machine`` tool), with X0 Y0 at the stock's front left corner and Z0 on its top. Nothing is run outside this process.
"""

from __future__ import annotations

import math
import os
import re
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from ..cam import feeds, gcode, machine
from . import cam_sides, cam_surface
from .cnc_machine_tools import pick_machine
from .fc import FreeCADContext, document_shape
from .io_tools import resolve_path
from .registry import ToolError, ToolRegistry, array, boolean, enum, integer, num, string

OPERATIONS = ["face", "pocket", "drill", "surface", "profile"]
STRATEGIES = ["offset", "adaptive"]
FLIPS = ["none", "x", "y"]
ZEROS = ["corner", "center"]
REST_SHARE = 0.25  # in the bottom setup, warn when the part rests on less of its footprint than this
EPS = 1e-4
CLEARANCE = 5.0  # mm above the stock for moves across it, unless the call or the machine says otherwise
SAFE = 3.0  # mm above the stock where FreeCAD's operations change from a rapid to the plunge feed
MISSED = 0.1  # share of an open floor the tool cannot reach that is more than its walls' inside corners
SPOT_CHAMFER = 1.05  # x the thread's diameter: the widest countersink DIN 76-1 gives a threaded hole
OVERSHOOT = 0.1  # x the tool's diameter: how far its centre goes past the open side of a floor
TAP_LEAD = 3.0  # threads of a tap's lead: DIN 2197 form C has 2 to 3
RETRACT = 2.0  # mm above the stock: the drilling retract plane
FACE_ROOM = 2.0  # mm between a face mill and the stock where it goes down and turns
LONG_REACH = 4.0  # x its diameter: a cut deeper than this needs an end mill with a long reach
DRILL_POINT = 0.3  # a 118 degree drill's tip is 0.3 x its diameter long
MAX_WARNINGS = 8
# when each kind of operation runs. The smaller tools, chamfers and taps come before the profiles, while the stock
# still holds the part and the cut-outs' waste
FACE, SPOT, DRILL, THREAD_MILL, POCKET, REST, SURFACE, CHAMFER, TAP, PROFILE = 0, 1, 2, 3, 4, 5, 80, 90, 91, 92
ACCELERATION = 300.0  # mm/s^2 for the time estimate: a modest hobby router or benchtop mill


# ----------------------------------------------------------------------
# what to machine
# ----------------------------------------------------------------------

def _horizontal(face, up: bool) -> bool:
    try:
        if face.Surface.__class__.__name__ != "Plane":
            return False
        u0, u1, v0, v1 = face.ParameterRange
        n = face.normalAt((u0 + u1) / 2.0, (v0 + v1) / 2.0)
    except Exception:
        return False
    return n.z > 1 - 1e-6 if up else n.z < -1 + 1e-6


def pocket_floors(shape, holes: Sequence[Dict[str, Any]]) -> Dict[float, List[str]]:
    """Upward flat faces strictly between the part's bottom and top, by height: what pocketing clears
    to. Floors of recorded holes (a disk where a hole is drilled) are left to the drill."""
    bb = shape.BoundBox
    out: Dict[float, List[str]] = {}
    for i, f in enumerate(shape.Faces):
        z = f.BoundBox.ZMax
        if abs(f.BoundBox.ZMin - z) > EPS or not (bb.ZMin + EPS < z < bb.ZMax - EPS) or not _horizontal(f, True):
            continue
        if _is_hole_floor(f, holes):
            continue
        out.setdefault(round(z, 4), []).append("Face%d" % (i + 1))
    return out


def _moved_outline(wire, by: float) -> List[Any]:
    """The faces within a flat closed wire moved out by ``by``, in if negative; none if nothing is left.

    OpenCascade 7.8, which FreeCAD 1.0 has, crashes and takes FreeCAD with it on some outlines, such as one where two
    arcs are of one circle: there the CAM workbench's own offset is used. On FreeCAD 26.3 that one is the less
    exact, and some of its arcs cross each other."""
    import Part  # type: ignore

    face = Part.Face(wire)
    if _opencascade() < (7, 9):
        import Path  # type: ignore

        flat = Path.Area(Fill=0, Coplanar=0, Accuracy=0.001)
        flat.add(face)
        flat.setPlane(Part.makeCircle(1.0, face.BoundBox.Center))
        try:
            found = sorted((Part.Face(w) for w in flat.makeOffset(offset=by).Wires), key=lambda f: -f.Area)
        except Exception:  # nothing is left
            return []
        out: List[Any] = []
        for f in found:  # an outline that closes on itself as it moves out has a hole
            round_it = next((n for n, g in enumerate(out) if g.common(f).Area > 0.5 * f.Area), None)
            if round_it is None:
                out.append(f)
            else:
                out[round_it:round_it + 1] = out[round_it].cut(f).Faces
        return out
    # it goes the other way for a wire that runs in reverse, so the area tells which way it went
    for d in (by, -by):
        try:
            faces = face.makeOffset2D(d, 0, False, False, False).Faces
        except Exception:  # nothing is left
            continue
        if faces and (sum(f.Area for f in faces) > face.Area) == (by > 0):
            return faces
    return []


def _opencascade() -> Tuple[int, int]:
    import Part  # type: ignore

    found = re.match(r"(\d+)\.(\d+)", str(getattr(Part, "OCC_VERSION", "")))
    return (int(found.group(1)), int(found.group(2))) if found else (0, 0)


def _straightened(face, tol: float):
    """A flat face without holes, its outline in straight pieces at most ``tol`` from it. FreeCAD 26.3 fails on some
    regions that end in small arcs, such as a corner's leftovers: outlines made here are given to it without."""
    import Part  # type: ignore

    points = face.OuterWire.discretize(Deflection=tol)
    if points[0].distanceToPoint(points[-1]) > 1e-7:
        points.append(points[0])
    return Part.Face(Part.makePolygon(points))


def _no_arcs(face, tol: float):
    """A flat face with all of its outlines in straight pieces (see :func:`_straightened`)."""
    import Part  # type: ignore

    out = _straightened(face, tol)
    for wire in face.Wires:
        if not wire.isSame(face.OuterWire):
            out = out.cut(_straightened(Part.Face(wire), tol)).Faces[0]
    return out


def _grown(face, by: float) -> List[Any]:
    """The face with its outline moved out by ``by`` and the holes in it made smaller (the other way round if
    negative), one wire at a time: OpenCascade cannot move them all at once."""
    out = _moved_outline(face.OuterWire, by)
    for wire in face.Wires:
        if not wire.isSame(face.OuterWire):
            for hole in _moved_outline(wire, -by):
                out = [g for f in out for g in f.cut(hole).Faces]
    return out


def _over(shape, z: float) -> Tuple[Any, List[Any]]:
    """What of the part is above height ``z``, and the room under its flat overhangs down to ``z``."""
    import FreeCAD  # type: ignore
    import Part  # type: ignore

    bb = shape.BoundBox
    above = shape.common(Part.makeBox(bb.XLength + 2, bb.YLength + 2, bb.ZMax - z + 1.0,
                                      FreeCAD.Vector(bb.XMin - 1, bb.YMin - 1, z)))
    return above, [f.extrude(FreeCAD.Vector(0, 0, z - f.BoundBox.ZMin)) for f in above.Faces
                   if f.BoundBox.ZMin > z + EPS and _horizontal(f, False)]


def _uncovered(floor, above, under: Sequence[Any]) -> Optional[List[Any]]:
    """The pieces of a floor that are open from above, where the part has material over it; None when it has none.
    No pieces either when a sloped or round overhang covers it: how far that reaches is not worked out."""
    import FreeCAD  # type: ignore

    up = FreeCAD.Vector(0, 0, above.BoundBox.ZMax - floor.BoundBox.ZMax + 1.0) if above.Faces else None
    if up is None or floor.extrude(up).common(above).Volume < 1e-3:
        return None
    left = floor.cut(list(under)) if under else floor
    pieces = [f for f in left.Faces if f.Area > EPS]
    return [] if any(f.extrude(up).common(above).Volume >= 1e-3 for f in pieces) else pieces


def reachable(shape, floors: Dict[float, List[str]]) -> int:
    """How many of the floors are open from above, at least in part."""
    count = 0
    for z, names in floors.items():
        above, under = _over(shape, z)
        count += sum(1 for n in names if _uncovered(shape.getElement(n), above, under) != [])
    return count


def _not_reached(floor, faces: Sequence[Any], radius: float):
    """What of a floor a tool cannot reach while it stays within the faces (at the floor's height)."""
    import Part  # type: ignore

    left = floor.common(Part.makeCompound(list(faces)))
    for f in faces:
        for centre in _grown(f, -radius - 1e-3):
            for reached in _grown(centre, radius + 2e-3):
                try:
                    left = left.cut(reached)
                except Exception:  # OpenCascade cannot: count it as left, which a smaller tool then goes over again
                    pass
    return left


class _Level:
    """The part above height ``z``: where a tool may go when it mills the floors there."""

    def __init__(self, shape, z: float):
        import FreeCAD  # type: ignore

        self.z = z
        self.up = FreeCAD.Vector(0, 0, shape.BoundBox.ZMax - z + 1.0)
        # only what stands above the floor: with the floor's own face in it the cut would split along its edge
        self.above, self.under = _over(shape, z)
        self.solid = self.above.fuse(self.under) if self.under else self.above  # where the tool may not go

    def pieces(self, floor) -> Optional[List[Any]]:
        return _uncovered(floor, self.above, self.under)

    def widened(self, floor, radius: float, by: float) -> List[Any]:
        """A floor moved out past its open sides, as far as a tool of ``radius`` covers with its centre ``by`` outside."""
        free = [f for outline in _moved_outline(floor.OuterWire, radius + by)
                for f in _straightened(outline, 0.01 * radius).extrude(self.up).cut(self.solid).Faces]
        found = [f for f in free if abs(f.BoundBox.ZMin - self.z) < EPS and abs(f.BoundBox.ZMax - self.z) < EPS
                 and f.common(floor).Area > EPS]
        # nothing of the part may be over it: under an overhang the tool would cut into the part
        return found if all(f.extrude(self.up).common(self.above).Volume < 1e-3 for f in found) else []

    def room(self, floor, tool_d: float, by: float) -> List[Any]:
        """Where a tool may cut round a floor: widened past its open sides, or the floor alone."""
        try:
            return self.widened(floor, tool_d / 2.0, by) or [floor]
        except Exception:  # OpenCascade cannot widen it
            return [floor]


class _Area:
    """Something flat to clear down to ``z``, and what the tools so far have left of it. ``room(i, diameter, by)``
    gives where a tool may cut round face ``i``, its centre up to ``by`` past an open side."""

    def __init__(self, what: str, name: str, z: float, faces: Sequence[Any], room: Callable[..., List[Any]]):
        self.what, self.name, self.z, self.faces, self.room = what, name, z, list(faces), room
        self.left: List[List[Any]] = [[f] for f in self.faces]
        self.size = sum(f.Area for f in self.faces)

    def cleared(self, tool_d: float, by: float = 0.0) -> None:
        """A tool has been everywhere it fits, with its centre up to ``by`` past a floor's open side."""
        self.left = [[p for f in left for p in _leftovers(_not_reached(f, self.room(i, tool_d, by), tool_d / 2.0))]
                     for i, left in enumerate(self.left)]

    def rest(self, tool_d: float) -> Tuple[List[Any], List[List[Any]]]:
        """The faces a smaller tool mills to clear what is left, and what is left after that. A leftover is milled
        with as much of what is round it as the tool needs to turn; one it does not fit, or hardly gets more of,
        is not."""
        out: List[Any] = []
        after: List[List[Any]] = []
        for i, left in enumerate(self.left):
            after.append([])
            room = self.room(i, tool_d, OVERSHOOT * tool_d) if left else []
            for piece in left:
                found = [f for g in _moved_outline(piece.OuterWire, 1.1 * tool_d) for a in room
                         for f in _straightened(g, 0.05 * tool_d).common(a).Faces if f.common(piece).Area > EPS]
                still = _not_reached(piece, found, tool_d / 2.0) if found else piece
                if piece.Area - still.Area > max(0.02, 0.05 * piece.Area):
                    out += found
                    after[-1] += _leftovers(still)
                else:
                    after[-1].append(piece)
        return out, after

    @property
    def left_over(self) -> float:
        return sum(f.Area for left in self.left for f in left)


def floor_area(level: _Level, shape, name: str) -> Optional[_Area]:
    """A flat floor as an :class:`_Area`; None when an overhang covers all of it."""
    import Part  # type: ignore

    whole = shape.getElement(name)
    pieces = level.pieces(whole)
    if pieces == []:
        return None
    # the holes in a floor are deeper floors and drilled holes: the tool may go over them
    over = pieces if pieces is not None else [Part.Face(whole.OuterWire)]
    return _Area("floor", name, level.z, pieces if pieces is not None else [whole],
                 lambda i, tool_d, by: level.room(over[i], tool_d, by))


def through_areas(shape, cutouts: Sequence[Any], outline: bool, tool_d: float, z: float) -> List[_Area]:
    """What smaller tools mill all the way through, down to ``z``: what the first tool leaves of the cut-outs and
    round the outline."""
    import FreeCAD  # type: ignore
    import Part  # type: ignore

    out = []
    for w in cutouts:
        face = Part.Face(w)
        face.translate(FreeCAD.Vector(0, 0, z - face.BoundBox.ZMin))
        area = _Area("cut-outs", "the cut-out at X%s Y%s" % (_n(face.BoundBox.Center.x), _n(face.BoundBox.Center.y)), z,
                     [face], lambda i, d, by, f=face: [f])
        area.cleared(tool_d)
        out.append(area)
    if outline:
        part = silhouette(shape)
        gaps = outline_gaps(part, tool_d)
        bb, far = shape.BoundBox, 3 * tool_d
        around = Part.Face(Part.makePolygon([FreeCAD.Vector(x, y, 0) for x, y in (
            (bb.XMin - far, bb.YMin - far), (bb.XMax + far, bb.YMin - far), (bb.XMax + far, bb.YMax + far),
            (bb.XMin - far, bb.YMax + far), (bb.XMin - far, bb.YMin - far))]))
        around = _plain(around).cut(part).Faces
        for f in gaps + around:
            f.translate(FreeCAD.Vector(0, 0, z))
        if gaps:
            out.append(_Area("outline", "the outline", z, gaps, lambda i, d, by: around))
    return out


def face_commands(box: Sequence[float], top: float, z: float, tool_d: float, stepover: float, step: float, clear: float,
                  feed: float, plunge: float) -> List[Tuple[str, Dict[str, float]]]:
    """Facing with a face mill, back and forth along the longer side of the stock ``box`` (x0, y0, x1, y1). It goes
    down and turns beside the stock, never in it: most face mills cannot cut with their middle."""
    x0, y0, x1, y1 = box
    along_x = x1 - x0 >= y1 - y0
    a0, a1, b0, b1 = (x0, x1, y0, y1) if along_x else (y0, y1, x0, x1)
    out = tool_d / 2.0 + FACE_ROOM
    passes = max(1, int(math.ceil((b1 - b0) / stepover - 1e-9)))
    wide = (b1 - b0) / passes  # each pass takes as much
    levels = max(1, int(math.ceil((top - z) / step - 1e-9)))

    def at(a: float, b: float) -> Dict[str, float]:
        return {"X": a, "Y": b} if along_x else {"X": b, "Y": a}

    cmds: List[Tuple[str, Dict[str, float]]] = []
    for k in range(levels):
        ends = [a0 - out, a1 + out]
        b = b0 + wide - tool_d / 2.0
        cmds += [("G0", {"Z": clear}), ("G0", at(ends[0], b)),
                 ("G1", {"Z": top - (top - z) * (k + 1) / levels, "F": plunge})]
        for n in range(passes):
            if n:
                cmds.append(("G1", dict(at(ends[0], b + n * wide), F=feed)))
            cmds.append(("G1", dict(at(ends[1], b + n * wide), F=feed)))
            ends.reverse()
    return cmds + [("G0", {"Z": clear})]


def _leftovers(shape) -> List[Any]:
    """The faces of a leftover worth cutting: not the slivers that moving outlines back and forth leaves."""
    return [f for f in shape.Faces if f.Area > 0.02 and f.Area > 0.01 * f.Length]


def _block(faces: Sequence[Any], down: float):
    """Flat faces as the top of one solid, ``down`` mm deep: what a pocket operation is given to clear."""
    import FreeCAD  # type: ignore

    solids = [f.extrude(FreeCAD.Vector(0, 0, -down)) for f in faces]
    return solids[0].multiFuse(solids[1:]).removeSplitter() if len(solids) > 1 else solids[0]


def silhouette(shape) -> List[Any]:
    """The part's outline from above, filled, at Z0: a face for each separate piece. FreeCAD's Profile finds it
    the same way."""
    import Part  # type: ignore
    import Path  # type: ignore

    area = Path.Area(Fill=2, Coplanar=0).add(shape)
    area.setPlane(Part.makeCircle(5))
    flat = area.makeSections(heights=[0.0], project=True)[0].getShape()
    out = []
    for f in flat.Faces:
        face = Part.Face(f.OuterWire)
        face.translate(type(face.BoundBox.Center)(0, 0, -face.BoundBox.ZMin))
        out.append(_plain(face))
    return out


def _plain(shape):
    """The shape without the names FreeCAD 1.0 and later keep for its faces and edges. Booleans with shapes the CAM
    workbench made fail now and then while they work those out ("No parent edge found")."""
    import Part  # type: ignore

    plain = Part.Shape()
    plain.importBrepFromString(shape.exportBrepToString())
    return plain.Faces[0] if shape.ShapeType == "Face" else plain


def outline_gaps(outline: Sequence[Any], tool_d: float) -> List[Any]:
    """What a tool that goes round the outline leaves between it and the part: inside corners, and notches it does
    not fit into."""
    grown = [g for f in outline for g in _moved_outline(f.OuterWire, tool_d / 2.0)]
    closed = grown[0].multiFuse(grown[1:]).removeSplitter() if len(grown) > 1 else grown[0]
    left = [b for f in closed.Faces for b in _grown(f, -tool_d / 2.0)]
    return [p for b in left for p in _leftovers(b.cut(list(outline)))]


def open_floors(shape, names: Sequence[str], z: float, tool_d: float, margin: float,
                went: Optional[Dict[str, float]] = None,
                last: bool = True) -> Tuple[Any, List[str], List[str], float, List[str]]:
    """Floors at height ``z`` that are open at the side (steps, slots that run out of the part), widened past
    their open sides so that the tool can come in from outside: (the widened floors as one shape or None, their
    names, the floors that are walled in, how far the tool's centre goes past the part, warnings).

    Where the part is above a floor, only the piece that is open from above is milled, if the tool fits it: the
    tool would cut through the overhang. Such a piece comes with the widened floors, and a floor without one is
    in neither list.

    A floor is widened all round and what has material of the part above it is taken off again, so its walls
    stay where they are. The tool's centre goes a little past the open side, which also clears the floor's
    outer corners; where the floor is too narrow for that, up to the tool's radius if the stock's margin
    has the room. ``went``, if given, gets how far that is for each floor. Unless this is the ``last`` tool,
    nothing is said about floors it does not fit: a smaller one follows."""
    import Part  # type: ignore

    radius = tool_d / 2.0
    level = _Level(shape, z)
    little = OVERSHOOT * tool_d
    went = {} if went is None else went

    def widen(floor, by: float) -> List[Any]:
        return level.widened(floor, radius, by)

    def missed(faces: Sequence[Any], floor) -> float:
        return _not_reached(floor, faces, radius).Area

    wide: List[Any] = []
    milled: List[str] = []
    walled: List[str] = []
    hidden: Dict[str, List[str]] = {}  # floors left because of an overhang, by what to add about them
    warnings: List[str] = []
    past = 0.0
    for name in names:
        whole = shape.getElement(name)
        pieces = level.pieces(whole)
        if pieces is not None:
            fits = 0.0
            for piece in pieces:
                faces = widen(piece, little) or [piece]
                if missed(faces, piece) <= 0.5 * piece.Area:
                    fits += piece.Area
                    wide += faces
                    past = max(past, little if sum(f.cut(piece).Area for f in faces) > 1e-3 * piece.Area else 0.0)
            if fits:
                milled.append(name)
                went[name] = little
                warnings.append("%s at Z%s is partly under an overhang: about %s of its %s mm2 is open from above and "
                                "milled, the rest needs another setup from the side" % (
                                    name, _n(z), _n(round(fits)), _n(round(whole.Area))))
            else:
                if pieces and not last:  # a smaller tool may fit what is open
                    continue
                hidden.setdefault(", and what is open from above is too narrow for the %s mm tool" % _n(tool_d)
                                  if pieces else "", []).append(name)
            continue
        try:
            floor = Part.Face(shape.getElement(name).OuterWire)
            faces = widen(floor, little)
            if sum(f.cut(floor).Area for f in faces) < 1e-3 * floor.Area:
                walled.append(name)
                continue
            by = little
            more = min(radius, margin)
            left = missed(faces, floor)
            if more > little and left > 1e-3 * floor.Area:
                further = widen(floor, more)
                if further and missed(further, floor) < 0.99 * left:
                    faces, by, left = further, more, missed(further, floor)
        except Exception:  # a floor OpenCascade cannot widen is milled as FreeCAD does
            walled.append(name)
            continue
        if left > 0.5 * floor.Area:  # a slot no wider than the tool: no use in cutting only its ends
            walled.append(name)
            continue
        if left > MISSED * floor.Area:
            if last:
                warnings.append(_too_big(tool_d, name, left))
        wide += faces
        milled.append(name)
        went[name] = by
        past = max(past, by)
    for more_about, left_out in hidden.items():
        warnings.append("%s at Z%s: under an overhang%s, so not milled; this needs another setup from the side"
                        % (" ".join(left_out), _n(z), more_about))
    if not wide:
        return None, [], walled, 0.0, warnings
    return _block(wide, z - shape.BoundBox.ZMin), milled, walled, past, warnings


def _too_big(tool_d: float, where: str, left: float) -> str:
    return "the %s mm tool does not fit everywhere on %s: about %s mm2 of it is left; use a smaller tool" % (
        _n(tool_d), where, _n(round(left)))


def _is_hole_floor(face, holes: Sequence[Dict[str, Any]]) -> bool:
    if len(face.Wires) != 1 or len(face.Edges) != 1:
        return False
    c = face.BoundBox.Center
    radius = (face.BoundBox.XMax - face.BoundBox.XMin) / 2.0
    for h in holes:
        if math.hypot(c.x - h["x"], c.y - h["y"]) < 0.05 and abs(radius - h["diameter"] / 2.0) < 0.05:
            return True
    return False


def top_faces(shape) -> List[str]:
    bb = shape.BoundBox
    return ["Face%d" % (i + 1) for i, f in enumerate(shape.Faces)
            if abs(f.BoundBox.ZMin - bb.ZMax) < EPS and _horizontal(f, True)]


def bottom_face(shape) -> Optional[str]:
    bb = shape.BoundBox
    best, area = None, 0.0
    for i, f in enumerate(shape.Faces):
        if abs(f.BoundBox.ZMax - bb.ZMin) < EPS and _horizontal(f, False) and f.Area > area:
            best, area = "Face%d" % (i + 1), f.Area
    return best


def through_openings(shape, through_xy: Sequence[Tuple[float, float]], tool_d: float) -> Tuple[List[Any], List[str]]:
    """Inner outlines of the bottom face that go through the part, that no recorded through hole
    explains (cut-outs, and round holes made some other way), and that the tool fits; and warnings for
    those too small. A bottom pocket's mouth is an inner outline too, but material covers it."""
    import FreeCAD  # type: ignore
    import Part  # type: ignore

    name = bottom_face(shape)
    if name is None:
        return [], []
    face = shape.getElement(name)
    bb = shape.BoundBox
    found, warnings = [], []
    outer = face.OuterWire
    for w in face.Wires:
        if w.isSame(outer):
            continue
        wb = w.BoundBox
        c = wb.Center
        size = min(wb.XLength, wb.YLength)
        if any(math.hypot(c.x - x, c.y - y) < 0.05 for x, y in through_xy):
            continue
        try:
            prism = Part.Face(w).extrude(FreeCAD.Vector(0, 0, bb.ZLength))
            if shape.common(prism).Volume > 1e-6 * max(prism.Volume, 1.0):
                continue  # covered: the mouth of a pocket from below, not a cut-out
        except Exception:
            continue
        if size < tool_d * 1.05:
            warnings.append("an opening of %s mm at X%s Y%s is too small for the %s mm tool; drill it with the hole "
                            "tool, or use a smaller tool" % (_n(size), _n(c.x), _n(c.y), _n(tool_d)))
            continue
        found.append(w)
    return found, warnings


def fits_in(wire, tool_d: float) -> bool:
    """Whether a tool fits somewhere inside a closed outline."""
    return bool(_moved_outline(wire, -tool_d / 2.0 - 1e-3))


def hole_records(ctx: FreeCADContext, obj) -> List[Dict[str, Any]]:
    """The holes the hole tool recorded on obj: {ref, position, axis (the drilling direction), record}."""
    from .standard_parts import recorded_holes

    try:
        return [{"ref": r["ref"], "position": tuple(r["position"]), "axis": tuple(r["axis"]), "record": r["record"]}
                for r in recorded_holes(ctx, obj)]
    except ToolError:
        return []


def flip_point(p: Sequence[float], center: Sequence[float], axis: str) -> Tuple[float, float, float]:
    """A point after turning the part 180 degrees about the X or Y axis through ``center``."""
    x, y, z = p
    cx, cy, cz = center
    return (x, 2 * cy - y, 2 * cz - z) if axis == "x" else (2 * cx - x, y, 2 * cz - z)


def flip_vector(v: Sequence[float], axis: str) -> Tuple[float, float, float]:
    return (v[0], -v[1], -v[2]) if axis == "x" else (-v[0], v[1], -v[2])


def flip_shape(App, shape, axis: str):
    out = shape.copy()
    out.rotate(shape.BoundBox.Center, App.Vector(1, 0, 0) if axis == "x" else App.Vector(0, 1, 0), 180)
    return out


def drillable(recs: Sequence[Dict[str, Any]], bottom: float) -> Tuple[List[Dict[str, Any]], List[str], List[str]]:
    """Recorded holes drilled straight down, as {ref, x, y, z_top, depth, diameter, through, thread}; the
    refs of the others (another side); and warnings about the drillable ones."""
    out, other, warnings = [], [], []
    for r in recs:
        rec, p, axis = r["record"], r["position"], r["axis"]
        if not (abs(axis[0]) < 1e-6 and abs(axis[1]) < 1e-6 and axis[2] < 0):
            other.append(r["ref"])
            continue
        d = float(rec.get("drill_diameter") or 0)
        if not d:
            continue
        through = rec.get("depth") == "through_all"
        z_top = float(p[2])
        if through:
            depth = z_top - bottom
        else:
            depth = float(rec.get("depth") or 0)
            if rec.get("drill_point", "angled") == "angled":
                depth += DRILL_POINT * d
            else:
                warnings.append("hole %s has a flat bottom: it is drilled to its depth, so its last %s mm narrow to "
                                "the drill's point; finish it with a flat-bottom drill or end mill if that matters"
                                % (r["ref"], _n(DRILL_POINT * d)))
        head = rec.get("head") or {}
        if head.get("type") == "countersink":
            warnings.append("hole %s has a countersink: the drilling makes the hole only; cut the countersink with "
                            "a countersink or chamfer tool" % r["ref"])
        hole = {"ref": r["ref"], "x": float(p[0]), "y": float(p[1]), "z_top": z_top, "depth": depth,
                "diameter": d, "through": through, "thread": bool(rec.get("thread")), "head": bool(head),
                "head_radius": float(head.get("diameter") or 0) / 2.0}
        spec = thread_spec(rec)
        if spec:
            spec["length"] = (z_top - bottom) if through else float(rec.get("thread_depth") or rec.get("depth") or 0)
            hole["thread_spec"] = spec
        out.append(hole)
    return out, other, warnings


def thread_spec(rec: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The thread of a tapped hole record, for thread milling and tapping: major diameter, pitch (``exact``:
    not rounded, as a tap's feed needs it), threads per inch, lead, hand, starts."""
    t = rec.get("thread")
    if not isinstance(t, dict) or not rec.get("size"):
        return None
    try:
        from . import standards

        major = float(standards.thread_profile(str(rec["size"]))["major"])
        exact = float(standards.pitch(str(rec["size"])))
        lead_screw = standards.is_lead_screw(str(rec["size"]))
    except Exception:
        return None
    pitch = float(t.get("pitch") or 0)
    if pitch <= 0:
        return None
    return {"designation": t.get("designation") or rec["size"], "major": major, "pitch": pitch,
            "exact": exact, "tpi": float(t["tpi"]) if t.get("tpi") else None,
            "lead": float(t.get("lead") or pitch), "starts": int(t.get("starts") or 1),
            "left_hand": bool(t.get("left_hand")), "taper": bool(t.get("taper")), "lead_screw": lead_screw}


def thread_mill_commands(holes: Sequence[Dict[str, Any]], tool_d: float, clear: float, feed: float,
                         plunge: float) -> List[Tuple[str, Dict[str, float]]]:
    """Helical thread milling, one pass per start: the tool goes down the drilled hole's centre to the
    thread's bottom, moves out to the thread, and climbs one lead per turn (G3 for right-hand threads, G2
    for left-hand: climb milling) until it is above the top, then back to the centre and up."""
    cmds: List[Tuple[str, Dict[str, float]]] = []
    for h in holes:
        t = h["thread_spec"]
        x, y = h["x"], h["y"]
        radius = (t["major"] - tool_d) / 2.0
        bottom = h["z_top"] - t["length"]
        turns = int(math.ceil(t["length"] / t["lead"])) + 1
        g = "G2" if t["left_hand"] else "G3"
        for k in range(t["starts"]):
            a = 2 * math.pi * k / t["starts"]
            sx, sy = x + radius * math.cos(a), y + radius * math.sin(a)
            cmds += [("G0", {"Z": clear}), ("G0", {"X": x, "Y": y}), ("G0", {"Z": h["z_top"] + 1.0}),
                     ("G1", {"Z": bottom, "F": plunge}), ("G1", {"X": sx, "Y": sy, "F": feed / 2.0})]
            z = bottom
            for _ in range(turns):
                z += t["lead"]
                cmds.append((g, {"X": sx, "Y": sy, "Z": z, "I": x - sx, "J": y - sy, "F": feed}))
            cmds += [("G1", {"X": x, "Y": y, "F": feed / 2.0}), ("G0", {"Z": clear})]
    return cmds


def plan_thread_milling(holes: Sequence[Dict[str, Any]], tool_d: float) -> Tuple[List[Dict[str, Any]], List[str]]:
    """The tapped holes a thread mill of ``tool_d`` can cut, and warnings about the others."""
    out, warnings = [], []
    for h in holes:
        t = h.get("thread_spec")
        if not t:
            continue
        if t["taper"]:
            warnings.append("hole %s: %s is a taper thread: not thread milled (tap it)" % (h["ref"], t["designation"]))
        elif t.get("lead_screw"):
            warnings.append("hole %s: %s is a lead screw nut thread (30 or 29 degree flanks): not thread milled; a "
                            "60 degree thread mill cannot cut it. Cut it with a tap or a single-point tool"
                            % (h["ref"], t["designation"]))
        elif tool_d >= 0.95 * h["diameter"]:
            warnings.append("hole %s: the %s mm thread mill does not fit its %s mm drilled hole: not thread milled; "
                            "use a smaller one (about %s mm) or tap it"
                            % (h["ref"], _n(tool_d), _n(h["diameter"]), _n(round(0.7 * h["diameter"], 1))))
        elif t["length"] <= 0:
            continue
        else:
            out.append(h)
    return out, warnings


def plan_tapping(holes: Sequence[Dict[str, Any]], lead_threads: float) -> Tuple[List[Dict[str, Any]], List[str]]:
    """The tapped holes a machine tap can cut, and warnings about the others. Sets on each hole ``tap_depth``,
    how far the tap's end goes below the hole's top, and on through holes ``below``, how far the drill's full
    diameter goes below the part.

    A tap's first ``lead_threads`` threads are ground to a taper and cut no full thread, so its end has to go
    that much deeper than the thread. In a through hole it comes out below the part. In a blind hole it stops one
    pitch above the end of the drilled cylinder, since a spindle overruns a little as it turns round."""
    out, warnings = [], []
    for h in holes:
        t = h.get("thread_spec")
        if not t or t["length"] <= 0:
            continue
        why = ("a taper thread" if t["taper"] else "a lead screw nut thread" if t.get("lead_screw") else
               "a multi-start thread" if t["starts"] > 1 else "")
        if why:
            warnings.append("hole %s: %s is %s: not tapped, only drilled" % (h["ref"], t["designation"], why))
            continue
        pitch = t["exact"]
        lead = lead_threads * pitch
        if h["through"]:
            out.append(h)
            h["tap_depth"] = t["length"] + lead
            h["below"] = lead + pitch
            continue
        room = h["depth"] - DRILL_POINT * h["diameter"] - pitch
        full = min(t["length"], room - lead)
        if full < pitch:
            warnings.append("hole %s: too shallow to tap %s: the tap's first %s threads are not full, and it must stop "
                            "above the hole's bottom. Only drilled; drill it at least %s mm deeper"
                            % (h["ref"], t["designation"], _n(lead_threads), _n(math.ceil((t["length"] - full) * 10) / 10)))
            continue
        out.append(h)
        h["tap_depth"] = full + lead
        if full < t["length"] - 0.01:
            warnings.append("hole %s: %s is tapped with full threads to %s mm, not %s: the tap's first %s threads are not "
                            "full and it must stop above the hole's bottom. Drill the hole %s mm deeper, or use a tap with "
                            "a shorter lead (tap_lead)" % (
                                h["ref"], t["designation"], _n(round(full, 2)), _n(t["length"]), _n(lead_threads),
                                _n(math.ceil((t["length"] - full) * 10) / 10)))
    return out, warnings


def tap_key(h: Dict[str, Any]) -> Tuple[float, float, bool]:
    """What tells one tap from another: major diameter, pitch and hand."""
    t = h["thread_spec"]
    return round(t["major"], 3), round(t["exact"], 4), t["left_hand"]


def tap_commands(holes: Sequence[Dict[str, Any]], surface: float, clearance: float) -> List[Tuple[str, Dict[str, float]]]:
    """Rigid tapping of holes that take the same tap. Every hole starts above the stock, whatever is milled round it
    by then, and far enough up for the spindle to reach its speed in step with Z: three threads."""
    t = holes[0]["thread_spec"]
    up = max(RETRACT, 3 * t["exact"])
    cmds: List[Tuple[str, Dict[str, float]]] = [
        ("G0", {"Z": surface + max(clearance, up)}), ("G0", {"X": holes[0]["x"], "Y": holes[0]["y"]}), ("G98", {})]
    for h in holes:
        cmds.append(("G74" if t["left_hand"] else "G84", {
            "X": h["x"], "Y": h["y"], "Z": h["z_top"] - h["tap_depth"], "R": surface + up, "K": t["exact"]}))
    return cmds


def spot_commands(holes: Sequence[Dict[str, Any]], tool_d: float, surface: float, clear: float, retract: float,
                  feed: float) -> Tuple[List[Tuple[str, Dict[str, float]]], int, List[str]]:
    """Spot drilling with a 90 degree spot drill, before the holes are drilled: (commands, how many holes get a
    chamfer, warnings). A threaded hole that starts at the surface gets a chamfer ``SPOT_CHAMFER`` x the thread's
    diameter wide; the others only a mark narrower than the hole, so nothing of the part is cut."""
    cmds: List[Tuple[str, Dict[str, float]]] = [("G0", {"Z": clear}), ("G98", {})]
    chamfered, warnings = 0, []
    for h in holes:
        wide = min(0.9 * h["diameter"], tool_d)
        t = h.get("thread_spec")
        if t and not t["taper"] and not h["head"] and abs(h["z_top"] - surface) < EPS:
            want = SPOT_CHAMFER * t["major"]
            if want <= tool_d + EPS:
                wide = want
                chamfered += 1
            else:
                warnings.append("hole %s: the %s mm spot drill is too small to chamfer %s (%s mm): it only marks the hole"
                                % (h["ref"], _n(tool_d), t["designation"], _n(round(want, 2))))
        cmds.append(("G81", {"X": h["x"], "Y": h["y"], "Z": surface - min(wide / 2.0, max(h["depth"], 0.1)),
                             "R": retract, "F": feed}))
    return cmds, chamfered, warnings


def chamfers(shape) -> List[Dict[str, Any]]:
    """The 45 degree chamfers that face up (planar, or conical round a hole or boss): their name, size
    (height) and lower edges as point lists. A 90 degree V-bit with its tip on the lower edge cuts the
    chamfer with its side."""
    out = []
    for i, f in enumerate(shape.Faces):
        kind = f.Surface.__class__.__name__
        if kind not in ("Plane", "Cone"):
            continue
        try:
            u0, u1, v0, v1 = f.ParameterRange
            n = f.normalAt((u0 + u1) / 2.0, (v0 + v1) / 2.0)
        except Exception:
            continue
        if abs(n.z - math.sqrt(0.5)) > 0.02:
            continue
        z_low, z_high = f.BoundBox.ZMin, f.BoundBox.ZMax
        lower = []
        for e in f.Edges:
            if abs(e.BoundBox.ZMin - z_low) < EPS and abs(e.BoundBox.ZMax - z_low) < EPS:
                try:
                    pts = e.discretize(Deflection=0.01)
                except Exception:
                    pts = [v.Point for v in e.Vertexes]
                lower.append([(p.x, p.y, p.z) for p in pts])
        if lower:
            out.append({"face": "Face%d" % (i + 1), "size": z_high - z_low, "z": z_low, "edges": lower})
    return out


def chamfer_commands(found: Sequence[Dict[str, Any]], clear: float, feed: float,
                     plunge: float) -> List[Tuple[str, Dict[str, float]]]:
    cmds: List[Tuple[str, Dict[str, float]]] = []
    for c in found:
        for pts in c["edges"]:
            x, y, z = pts[0]
            cmds += [("G0", {"Z": clear}), ("G0", {"X": x, "Y": y}), ("G0", {"Z": z + c["size"] + 1.0}),
                     ("G1", {"Z": z, "F": plunge})]
            first = True
            for p in pts[1:]:
                params = {"X": p[0], "Y": p[1], "Z": p[2]}
                if first:
                    params["F"] = feed
                    first = False
                cmds.append(("G1", params))
            cmds.append(("G0", {"Z": clear}))
    return cmds


def flat_area(shape, names: Sequence[str]) -> float:
    return sum(shape.getElement(n).Area for n in names)


def tab_spots(lengths: Sequence[float], count: int, room: float,
              breaks: Sequence[int] = ()) -> List[Tuple[int, float]]:
    """Where ``count`` holding tabs go on an outline that is cut as edges ``lengths`` long, one after
    another and back to where the cut starts: each tab's edge, and how far along that edge it is as a
    share of the edge's length. ``room`` is the length of outline one tab takes up.

    A tab stays within one edge, half its room or more from the edge's ends: off the corners, and not
    across the joint of two edges, where FreeCAD 26.3 loses the tab that follows. Consecutive edges
    shorter than a tab's room (a curve cut as many short arcs) count as one stretch, which starts anew
    at the start of the cut and at the edges in ``breaks``. The tabs are spaced evenly along the
    outline from the middle of its longest edge; each goes to the stretch it falls on or, when that
    has no room left (the arc round a corner has none), to the nearest that has; the tabs of a stretch
    are then spread evenly along it. An outline without room for them all gets as many as fit."""
    total = float(sum(lengths))
    if count < 1 or total < EPS:
        return []
    starts = [0.0]
    for n in lengths[:-1]:
        starts.append(starts[-1] + n)
    stretches: List[List[int]] = []
    for i, n in enumerate(lengths):
        if stretches and i not in breaks and n < room and lengths[i - 1] < room:
            stretches[-1].append(i)
        else:
            stretches.append([i])
    spans = [(starts[edges[0]], sum(lengths[i] for i in edges)) for edges in stretches]  # start, length
    fits = [int(length / room) for _, length in spans]
    tabs = [0] * len(stretches)

    def away(j: int, at: float) -> float:  # along the outline, from the point `at` mm along it to stretch j
        start, length = spans[j]
        if (at - start) % total < length:
            return 0.0
        return min((start - at) % total, (at - start - length) % total)

    longest = max(range(len(lengths)), key=lambda i: lengths[i])
    for k in range(min(count, sum(fits))):
        # a hair further on, so that a tab as near to the stretch behind it as to the one ahead goes to
        # the one ahead at every corner alike
        at = (starts[longest] + lengths[longest] / 2.0 + k * total / count + EPS) % total
        tabs[min((j for j in range(len(stretches)) if tabs[j] < fits[j]), key=lambda j: away(j, at))] += 1
    spots = []
    for (_, length), edges, n in zip(spans, stretches, tabs):
        for k in range(n):
            at = (k + 0.5) / n * length  # from the start of the stretch
            for i in edges:
                if at <= lengths[i] or i == edges[-1]:
                    spots.append((i, min(1.0, at / max(lengths[i], EPS))))
                    break
                at -= lengths[i]
    return spots


def tabs_cut(cmds: Sequence[Tuple[str, Dict[str, float]]], bottom: float, height: float) -> int:
    """The holding tabs a toolpath leaves: how often the tool, cutting at ``bottom``, climbs by no more
    than a tab's ``height`` and comes back down to the bottom. Read from the path, because FreeCAD
    also counts tabs that it did not cut."""
    count = 0
    z = top = None  # top: the highest the tool has been since it was last at the bottom
    for _, params in cmds:
        z = params.get("Z", z)
        if z is None:
            continue
        if z <= bottom + EPS:
            if top is not None and bottom + EPS < top <= bottom + height + EPS:
                count += 1
            top = bottom
        elif top is not None:
            top = max(top, z)
    return count


# ----------------------------------------------------------------------
# FreeCAD's CAM workbench
# ----------------------------------------------------------------------

def _set_depths(op, start: float, final: float, step: Optional[float] = None) -> None:
    props = [("StartDepth", start), ("FinalDepth", final)] + ([("StepDown", step)] if step else [])
    for prop, value in props:
        if hasattr(op, prop):
            try:
                op.setExpression(prop, None)
            except Exception:
                pass
            setattr(op, prop, value)


def _set(obj, prop: str, value) -> bool:
    if hasattr(obj, prop):
        try:
            setattr(obj, prop, value)
            return True
        except Exception:
            return False
    return False


def _commands(op) -> List[Tuple[str, Dict[str, float]]]:
    """An operation's toolpath as (G-word, parameters) with feeds in mm/min."""
    out = []
    path = getattr(op, "Path", None)
    for c in (path.Commands if path is not None else []):
        params = {k.upper(): float(v) for k, v in c.Parameters.items()}
        if "F" in params:
            params["F"] = params["F"] * 60.0  # FreeCAD keeps feeds in mm/s
            if params["F"] <= 0:
                del params["F"]
        out.append((c.Name, params))
    return _without_stubs(out)


def _without_stubs(cmds: Sequence[Tuple[str, Dict[str, float]]]) -> List[Tuple[str, Dict[str, float]]]:
    """The toolpath without the passes that only plunge and then go nowhere. FreeCAD 26.3 makes some where the outlines
    of a region nearly touch: a plunge, close to a wall, with an arc of 2e-7 mm."""
    out: List[Tuple[str, Dict[str, float]]] = []
    at: Dict[str, float] = {}
    n = 0
    while n < len(cmds):
        end, stub, here = n, False, dict(at)
        while end < len(cmds) and cmds[end][0] in ("G1", "G2", "G3"):
            name, params = cmds[end]
            if name != "G1" and gcode.no_length(name, (here.get("X"), here.get("Y")), params, 1e-3):
                stub = True
            elif name != "G1" or any(abs(params.get(k, here.get(k, 1e9)) - here.get(k, 1e9)) > 1e-3 for k in "XY"):
                stub = False
                break
            here.update(params)
            end += 1
        if stub and end > n and (end == len(cmds) or cmds[end][0] not in ("G1", "G2", "G3")):
            n = end
            continue
        while n < len(cmds):  # this pass, and the rapids after it
            out.append(cmds[n])
            at.update({k: v for k, v in cmds[n][1].items() if k in "XYZ"})
            n += 1
            if cmds[n - 1][0] not in ("G1", "G2", "G3") and n < len(cmds) and cmds[n][0] in ("G1", "G2", "G3"):
                break
    return out


def _moves(cmds: Sequence[Tuple[str, Dict[str, float]]]) -> int:
    return sum(1 for name, _ in cmds if name in ("G1", "G2", "G3", "G01", "G02", "G03"))


def _tab_points(data, count: int, room: float) -> List[List[Tuple[float, float]]]:
    """X and Y of the holding tabs for the path a Tags dress-up read (its ``PathData``), placed by
    :func:`tab_spots`: up to ``count`` for each loop the tool cuts at the path's lowest depth (a part in
    separate pieces has a loop for each)."""
    import Part  # type: ignore

    loops: List[List[Any]] = []
    last = None
    for n, edge in enumerate(data.edges):  # in the order they are cut
        if all(abs(v.Point.z - data.minZ) < EPS for v in edge.Vertexes):
            if last != n - 1:
                loops.append([])
            loops[-1].append(edge)
            last = n

    def length(edge, a: float, b: float) -> float:  # of an edge between two parameters: lines and arcs
        return edge.Length * abs((b - a) / (edge.LastParameter - edge.FirstParameter))

    # FreeCAD drops the first tab when it covers the point the path sets out from: the document's
    # origin, wherever the outline is. An edge that passes that point is cut in two there, and
    # tab_spots keeps the tabs off the ends of an edge (26.3 starts the cut next to it, which does the same)
    start = data.edges[0].valueAt(data.edges[0].FirstParameter)
    origin = Part.Vertex(start.x, start.y, data.minZ)
    points = []
    for loop in loops:
        pieces: List[Tuple[Any, float, float]] = []  # an edge, and the parameters between which the piece is
        breaks = []
        for edge in loop:
            a, b = edge.FirstParameter, edge.LastParameter
            if edge.Orientation == "Reversed":
                a, b = b, a
            near, _, where = edge.distToShape(origin)
            at = where[0][2] if near < room / 2.0 and where[0][0] == "Edge" else None
            if at is not None and min(length(edge, a, at), length(edge, at, b)) > EPS:
                pieces.append((edge, a, at))
                breaks.append(len(pieces))
                a = at
            pieces.append((edge, a, b))
        points.append([])
        for i, share in tab_spots([length(*piece) for piece in pieces], count, room, breaks):
            edge, a, b = pieces[i]
            p = edge.valueAt(a + share * (b - a))
            points[-1].append((p.x, p.y))
    return points


def _drill_commands(holes: Sequence[Dict[str, Any]], clear: float, retract: float, feed: float, peck: float,
                    breakthrough: float) -> List[Tuple[str, Dict[str, float]]]:
    # G98 goes from hole to hole at the height the cycle starts from: the clearance height
    cmds: List[Tuple[str, Dict[str, float]]] = [("G0", {"Z": clear}), ("G98", {})]
    for h in holes:
        bottom = h["z_top"] - h["depth"]
        if h["through"]:
            bottom -= max(breakthrough, h.get("below", 0.0)) + DRILL_POINT * h["diameter"]
        p = {"X": h["x"], "Y": h["y"], "Z": bottom, "R": retract, "F": feed}
        if peck and h["depth"] > 3 * h["diameter"]:
            p["Q"] = peck
            cmds.append(("G83", p))
        else:
            cmds.append(("G81", p))
    return cmds


class _Doc:
    """A hidden scratch document for the CAM job; the active document comes back afterwards."""

    def __init__(self, App):
        self.App = App
        self.before = App.ActiveDocument
        try:
            self.doc = App.newDocument("OpenFilletCAM", hidden=True)
        except TypeError:  # pragma: no cover - older signature
            self.doc = App.newDocument("OpenFilletCAM")
        App.setActiveDocument(self.doc.Name)

    def close(self) -> None:
        try:
            self.App.closeDocument(self.doc.Name)
        finally:
            if self.before is not None:
                try:
                    self.App.setActiveDocument(self.before.Name)
                except Exception:
                    pass


def _cancelled(ctx: FreeCADContext) -> bool:
    """Whether the user pressed Stop: the turn's CancelToken in ctx.state["cancel"] (see web/service.py)."""
    state = getattr(ctx, "state", None)
    token = state.get("cancel") if isinstance(state, dict) else None
    return bool(getattr(token, "cancelled", False))


def _job(PathJob, doc, name: str, models, plan: Dict[str, Any]):
    """A CAM job on models, with the stock and the end mill's tool controller set from the plan."""
    job = PathJob.Create(name, models, None)
    m = plan["margin"]
    for prop, v in (("ExtXneg", m), ("ExtXpos", m), ("ExtYneg", m), ("ExtYpos", m), ("ExtZneg", 0.0),
                    ("ExtZpos", plan["stock_top"])):
        _set(job.Stock, prop, v)
    _set(job.SetupSheet, "ClearanceHeightOffset", "%s mm" % plan["clearance"])
    _set(job.SetupSheet, "SafeHeightOffset", "%s mm" % min(SAFE, plan["clearance"]))
    tc = job.Tools.Group[0]
    tool, sp = plan["tool"], plan["speeds"]
    tc.Label = "T1: %s" % tool.describe()
    _set(tc.Tool, "Diameter", tool.diameter)
    _set(tc.Tool, "Flutes", tool.flutes)
    _set(tc, "ToolNumber", 1)
    tc.HorizFeed = "%s mm/min" % sp.feed
    tc.VertFeed = "%s mm/min" % sp.plunge
    tc.SpindleSpeed = float(sp.rpm)
    doc.recompute()
    return job


def build_operations(ctx: FreeCADContext, shape, plan: Dict[str, Any]) -> Tuple[List[gcode.Operation], List[str]]:
    """Make the job in a scratch document and return the operations' toolpaths, in machining order."""
    App = ctx.App
    scratch = _Doc(App)
    warnings: List[str] = []
    try:
        doc = scratch.doc
        part = doc.addObject("Part::Feature", "Part")
        part.Shape = shape.copy()
        doc.recompute()
        from Path.Main import Job as PathJob  # type: ignore

        job = _job(PathJob, doc, "Job", [part], plan)
        model = job.Model.Group[0]
        tool, sp = plan["tool"], plan["speeds"]

        top, bottom = plan["top"], plan["bottom"]
        stock_top = top + plan["stock_top"]
        step = sp.depth_per_pass
        # a whole number: FreeCAD refuses 40.0, and then keeps its own (1.0: the full width of the tool)
        stepover = int(round(max(5.0, min(90.0, sp.stepover / tool.diameter * 100.0))))
        made: List[Tuple[str, Any, str]] = []  # (label, op, kind)

        staged: List[Tuple[int, gcode.Operation]] = []  # the operations and when they run
        smaller = plan.get("smaller") or []  # (tool, speeds), the largest first
        facing = "face" in plan["operations"] and plan["stock_top"] > EPS and bool(plan["top_faces"])
        if facing and plan.get("face_tool"):
            ftool, fsp = plan["face_tool"]
            bb, m = shape.BoundBox, plan["margin"]
            staged.append((FACE, gcode.Operation("Facing to Z%s" % _n(top), ftool, fsp.rpm, face_commands(
                (bb.XMin - m, bb.YMin - m, bb.XMax + m, bb.YMax + m), stock_top, top, ftool.diameter, fsp.stepover,
                fsp.depth_per_pass, stock_top + plan["clearance"], fsp.feed, fsp.plunge))))
        elif facing:
            import Path.Op.MillFace as MillFace  # type: ignore

            # FreeCAD keeps the whole tool inside the stock, which leaves the stock's corners standing: in a
            # job of its own the stock is wider by the tool's radius, so the tool's centre goes to the edge
            face_job = _job(PathJob, doc, "FaceJob", [part], dict(plan, margin=plan["margin"] + tool.diameter / 2.0))
            op = MillFace.Create("Facing", parentJob=face_job)
            op.Label = "Facing to Z%s" % _n(top)
            op.Base = [(face_job.Model.Group[0], plan["top_faces"])]  # FreeCAD 1.0 faces nothing without them
            _set(op, "BoundaryShape", "Stock")
            _set(op, "StepOver", stepover)
            _set_depths(op, stock_top, top, min(step, plan["stock_top"]) if plan["stock_top"] > step else None)
            made.append((op.Label, op, "face"))

        def clear(block, z: float, with_tool: Dict[str, Any]) -> Tuple[Any, Any, List[str]]:
            """A job on a block whose top is what to clear down to z, with the same stock top: (job, model, faces).
            Its stock reaches well past it: Adaptive cuts outside a floor that ends where the stock does."""
            body = doc.addObject("Part::Feature", "OpenFloors")
            body.Shape = block
            doc.recompute()
            its_job = _job(PathJob, doc, "OpenFloorJob", [body],
                           dict(with_tool, stock_top=stock_top - z, margin=plan["margin"] + 2 * tool.diameter))
            its_model = its_job.Model.Group[0]
            return its_job, its_model, ["Face%d" % (i + 1) for i, f in enumerate(its_model.Shape.Faces)
                                        if abs(f.BoundBox.ZMin - z) < EPS and _horizontal(f, True)]

        def pocket_op(base_job, base_model, base_faces, label: str, z: float, depth: float):
            import Path.Op.PocketShape as PocketShape  # type: ignore

            op = PocketShape.Create("Pocket", parentJob=base_job)
            _set(op, "StepOver", stepover)
            # FreeCAD 1.0's own choice is a zigzag without a pass along the walls
            _set(op, "OffsetPattern", "Offset")
            op.Base = [(base_model, base_faces)]
            op.Label = label
            _set_depths(op, stock_top, z, depth)
            return op

        areas: List[_Area] = []  # what the smaller tools look for work in
        if "pocket" in plan["operations"]:
            for z in sorted(plan["floors"], reverse=True):
                if _cancelled(ctx):
                    raise ToolError("stopped")
                faces = plan["floors"][z]
                went: Dict[str, float] = {}
                wide, milled, walled, past, more = open_floors(shape, faces, z, tool.diameter, plan["margin"], went,
                                                               not smaller)
                warnings += more
                plan["past"] = max(plan.get("past", 0.0), past)
                bases = [(job, model, walled, walled)] if walled else []  # job, model, its faces, their names
                if wide is not None:
                    bases.append(clear(wide, z, plan) + (milled,))
                done: List[str] = []
                for base_job, base_model, base_faces, base_names in bases:
                    label = "Pocket to Z%s on %s" % (_n(z), " ".join(base_names))
                    for strategy in (["adaptive", "offset"] if plan["strategy"] == "adaptive" else ["offset"]):
                        if strategy == "adaptive":
                            import Path.Op.Adaptive as Adaptive  # type: ignore

                            op = Adaptive.Create("Adaptive", parentJob=base_job)
                            _set(op, "StepOver", min(stepover, 40))
                            op.Base = [(base_model, base_faces)]
                            op.Label = label
                            _set_depths(op, stock_top, z, step)
                        else:
                            op = pocket_op(base_job, base_model, base_faces, label, z, step)
                        doc.recompute()  # one pocket at a time, so Stop is seen between them
                        if _cancelled(ctx):
                            raise ToolError("stopped")
                        if _moves(_commands(op)):
                            if strategy != plan["strategy"]:
                                warnings.append("%s: too narrow for adaptive clearing, so it is cleared with offset "
                                                "passes at the full width of the tool" % label)
                            done += base_names
                            break
                    if not smaller or base_names[0] in done:  # else a smaller tool may fit
                        made.append((label, op, "pocket"))
                if smaller:
                    level = _Level(shape, z)
                    for name in faces:
                        area = floor_area(level, shape, name)
                        if area is None:
                            continue
                        if name in done:
                            by = went.get(name, OVERSHOOT * tool.diameter)
                            area.cleared(tool.diameter, by)
                        areas.append(area)

        profile_end = bottom - plan["breakthrough"]
        if _cancelled(ctx):
            raise ToolError("stopped")
        if "profile" in plan["operations"]:
            import Path.Op.Profile as Profile  # type: ignore

            if plan["cutouts"]:
                # each cut-out as a prism in a job of its own, profiled inside its top face: only the
                # openings found, not pocket mouths or drilled holes on the same face
                import Part  # type: ignore

                height = App.Vector(0, 0, top - bottom)
                template = doc.addObject("Part::Feature", "CutOuts")
                template.Shape = Part.makeCompound([Part.Face(w).extrude(height) for w in plan["cutouts"]])
                doc.recompute()
                cut_job = _job(PathJob, doc, "CutOutJob", [template], plan)
                cut_model = cut_job.Model.Group[0]
                faces = ["Face%d" % (i + 1) for i, f in enumerate(cut_model.Shape.Faces)
                         if abs(f.BoundBox.ZMin - top) < EPS and _horizontal(f, True)]
                op = Profile.Create("ProfileInside", parentJob=cut_job)
                op.Label = "Profile of the cut-outs"
                op.Base = [(cut_model, faces)]
                _set(op, "Side", "Inside")
                _set(op, "processPerimeter", True)
                _set(op, "processHoles", False)
                _set(op, "processCircles", False)
                _set_depths(op, stock_top, profile_end, step)
                made.append((op.Label, op, "profile"))
            if plan["outline"]:
                op = Profile.Create("Profile", parentJob=job)
                op.Label = "Profile of the outline"
                _set(op, "Side", "Outside")
                _set(op, "processPerimeter", True)
                _set(op, "processHoles", False)
                _set(op, "processCircles", False)
                _set_depths(op, stock_top, profile_end, step)
                made.append((op.Label, op, "outline"))
            if smaller:
                try:
                    areas += through_areas(shape, plan["openings"], plan["outline"], tool.diameter, profile_end)
                except Exception as e:  # OpenCascade
                    warnings.append("FreeCAD could not work out what the %s mm tool leaves of the cut-outs and round the "
                                    "outline (%s): the smaller tools leave that too" % (_n(tool.diameter), str(e)[:80]))
        doc.recompute()

        for n, (rtool, rsp) in enumerate(smaller):
            deepest = top
            for z, what in sorted({(area.z, area.what) for area in areas}, key=lambda k: (-k[0], k[1])):
                if _cancelled(ctx):
                    raise ToolError("stopped")
                work = [(area,) + area.rest(rtool.diameter) for area in areas if (area.z, area.what) == (z, what)]
                work = [w for w in work if w[1]]
                if not work:
                    continue
                label = ("Rest milling to Z%s on %s" % (_n(z), " ".join(w[0].name for w in work)) if what == "floor" else
                         "Rest milling of the %s" % what) + ", %s mm tool" % _n(rtool.diameter)
                mill = [f for w in work for f in w[1]]
                cmds: List[Tuple[str, Dict[str, float]]] = []
                for exact in (True, False):  # again without any arcs, if FreeCAD fails on them
                    block = _block(mill if exact else [_no_arcs(f, 0.005) for f in mill], 1.0)
                    rest_job, rest_model, rest_faces = clear(block, z, dict(plan, tool=rtool, speeds=rsp))
                    op = pocket_op(rest_job, rest_model, rest_faces, label, z, rsp.depth_per_pass)
                    doc.recompute()
                    cmds = _commands(op)
                    if _moves(cmds):
                        break
                if not _moves(cmds):
                    warnings.append("%s: FreeCAD made no toolpath" % label)
                    continue
                staged.append((REST + n, gcode.Operation(label, rtool, rsp.rpm, cmds)))
                deepest = min(deepest, z)
                for area, _, after in work:
                    area.left = after
            if stock_top - deepest > LONG_REACH * rtool.diameter:
                warnings.append("the %s mm end mill cuts %s mm deep, %s x its diameter: it needs that much reach, with a neck "
                                "no thicker than its edges; go easy on the feed" % (
                                    _n(rtool.diameter), _n(round(stock_top - deepest, 2)),
                                    _n(round((stock_top - deepest) / rtool.diameter, 1))))
        for area in areas:
            if area.what != "outline" and area.left_over > MISSED * area.size:
                warnings.append(_too_big(smaller[-1][0].diameter, area.name, area.left_over))

        if plan["tabs"] and any(kind == "outline" for _, _, kind in made):
            import Path.Dressup.Tags as Tags  # type: ignore

            label, base, _ = made[-1]
            tags = Tags.Create(base)
            data = tags.Proxy.setup(tags) if tags is not None else None  # the outline's path, as edges
            count, pieces, placed, cut = int(plan["tabs"]), 1, 0, 0
            if data is not None:
                tags.Height = plan["tab_height"]
                tags.Width = plan["tab_width"]
                # the tabs' places are set here: FreeCAD's generateTags makes about as many as asked for
                # (26.3: 5 for 4 round a rectangle, none for 1 round a disc). A tab takes up its width and
                # the tool's diameter, and 1 mm keeps it clear of the next
                loops = _tab_points(data, count, plan["tab_width"] + tool.diameter + 1.0)
                points = [p for loop in loops for p in loop]
                tags.Positions = [App.Vector(x, y, data.minZ) for x, y in points]
                tags.Disabled = []
                doc.recompute()
                pieces, placed = len(loops), len(points)
                cut = tabs_cut(_commands(tags), data.minZ, plan["tab_height"])  # FreeCAD lists tabs it left out
            asked = count * pieces
            each = "%d round each of its %d pieces" % (count, pieces) if pieces > 1 else ""
            if not cut:
                warnings.append("FreeCAD could not add holding tabs to the outline")
            else:  # no brackets in the name: it is a comment in the program
                made[-1] = ("%s, %d tabs %s mm high%s" % (label, cut, _n(plan["tab_height"]),
                                                          ", " + each if each and cut == asked else ""), tags, "outline")
            if 0 < cut < asked:
                why = ("it has no room for more that are %s mm wide" % _n(plan["tab_width"]) if cut == placed else
                       "FreeCAD left the others out, as it does with tabs that are too near each other (across a "
                       "sharp corner, for one)")
                warnings.append("the outline has %d of the %d holding tabs asked for%s: %s; ask for fewer, or for "
                                "narrower ones (tab_width)" % (cut, asked, " (%s)" % each if each else "", why))
        doc.recompute()

        if plan.get("chamfer_tool"):
            vtool, vsp = plan["chamfer_tool"]
            found = [c for c in chamfers(shape) if c["face"] not in plan.get("finished", ())]
            cut = [c for c in found if c["size"] <= 0.45 * vtool.diameter + EPS]
            for c in found:
                if c not in cut:
                    warnings.append("chamfer %s is %s mm: larger than the %s mm V-bit can cut; not machined"
                                    % (c["face"], _n(c["size"]), _n(vtool.diameter)))
            if cut:
                cmds = chamfer_commands(cut, stock_top + plan["clearance"], vsp.feed, vsp.plunge)
                staged.append((CHAMFER, gcode.Operation("Chamfer %d edge%s with the V-bit" % (
                    sum(len(c["edges"]) for c in cut), "" if sum(len(c["edges"]) for c in cut) == 1 else "s"),
                    vtool, vsp.rpm, cmds)))
        for label, op, kind in made:
            cmds = _commands(op)
            if not _moves(cmds):
                warnings.append("%s: FreeCAD made no toolpath (is the %s mm tool too big for it?)"
                                % (label, _n(tool.diameter)))
                continue
            staged.append(({"face": FACE, "pocket": POCKET}.get(kind, PROFILE), gcode.Operation(label, tool, sp.rpm, cmds)))
        if plan["holes"]:
            drills = plan["drills"]
            used = [d for d in sorted(drills) if any(abs(h["diameter"] - d) < 1e-6 for h in plan["holes"])]
            if plan.get("spot_drill"):
                stool, ssp = plan["spot_drill"]
                faced = any(stage == FACE for stage, _ in staged)
                surface = top if faced else stock_top  # drilling comes after facing
                cmds, chamfered, more = spot_commands(
                    plan["holes"], stool.diameter, surface, stock_top + plan["clearance"],
                    stock_top + min(RETRACT, plan["clearance"]), ssp.feed)
                warnings += more
                label = "Spot drill %d hole%s%s" % (len(plan["holes"]), "" if len(plan["holes"]) == 1 else "s",
                                                    ", %d chamfered" % chamfered if chamfered else "")
                staged.append((SPOT, gcode.Operation(label, stool, ssp.rpm, cmds)))
            for d in used:
                dtool, dspeeds = drills[d]
                holes = [h for h in plan["holes"] if abs(h["diameter"] - d) < 1e-6]
                cmds = _drill_commands(holes, stock_top + plan["clearance"], stock_top + min(RETRACT, plan["clearance"]),
                                       dspeeds.feed, dspeeds.depth_per_pass, plan["breakthrough"])
                label = "Drill %d hole%s, %s mm" % (len(holes), "" if len(holes) == 1 else "s", _n(d))
                staged.append((DRILL, gcode.Operation(label, dtool, dspeeds.rpm, cmds)))
            if plan.get("thread_mill"):
                ttool, tsp = plan["thread_mill"]
                threads, more = plan_thread_milling(plan["holes"], ttool.diameter)
                warnings += more
                if threads:
                    cmds = thread_mill_commands(threads, ttool.diameter, stock_top + plan["clearance"],
                                                tsp.feed, tsp.plunge)
                    names = sorted({h["thread_spec"]["designation"] for h in threads})
                    label = "Thread mill %d hole%s, %s" % (len(threads), "" if len(threads) == 1 else "s",
                                                          ", ".join(names))
                    staged.append((THREAD_MILL, gcode.Operation(label, ttool, tsp.rpm, cmds)))
            for key, (ttool, tsp) in sorted(plan["taps"].items()):
                holes = [h for h in plan["holes"] if "tap_depth" in h and tap_key(h) == key]
                if holes:
                    label = "Tap %d hole%s, %s" % (len(holes), "" if len(holes) == 1 else "s", ttool.thread)
                    staged.append((TAP, gcode.Operation(label, ttool, tsp.rpm,
                                                        tap_commands(holes, stock_top, plan["clearance"]))))
        if plan.get("finish_tool") and plan["surface"]:
            before = [op for stage, op in sorted(staged, key=lambda s: s[0]) if stage < SURFACE]
            try:
                surfaces, plan["surfaces"], more = cam_surface.operations(shape, plan, before, lambda: _cancelled(ctx))
            except InterruptedError:
                raise ToolError("stopped")
            warnings += more
            staged += [(SURFACE, op) for op in surfaces]
        return [op for _, op in sorted(staged, key=lambda s: s[0])], warnings  # a stable sort: as made within a stage
    finally:
        scratch.close()


# ----------------------------------------------------------------------
# the tool
# ----------------------------------------------------------------------

def _n(v: float) -> str:
    return ("%.3f" % v).rstrip("0").rstrip(".")


def _material(ctx: FreeCADContext, obj, given: Optional[str]) -> feeds.Cutting:
    if given:
        m = feeds.find(given)
        if m is None:
            raise ToolError("unknown stock material %r; use one of %s" % (given, ", ".join(feeds.names())))
        return m
    try:
        from .materials import BY_NAME, object_material

        assigned = object_material(obj)
    except Exception:
        assigned = None
    if assigned is not None:
        name = getattr(assigned, "name", "") or ""
        own = BY_NAME.get(name)
        m = feeds.for_material(own.category, own.name) if own is not None else feeds.find(name)
        if m is not None:
            return m
        if own is not None:
            raise ToolError("there are no feeds and speeds for %s (%s). Pass 'material' (%s) to use the values "
                            "of the nearest group" % (own.name, own.category, ", ".join(feeds.names())))
    raise ToolError("say what the stock is made of: 'material' (%s), or assign the part a material"
                    % ", ".join(feeds.names()))


def _dfm_warnings(ctx: FreeCADContext, obj, tool_d: float, setups: Sequence[str]) -> List[str]:
    """check_manufacturability's milling findings for these setups: corners the tool cannot reach,
    narrow or deep pockets, undercuts."""
    try:
        from . import dfm
        from .dfm_tools import build_model

        params = dict(dfm.MACHINING_DEFAULTS["cnc_milling"], tool_diameter=tool_d, setups=list(setups))
        issues, _, _ = dfm.check_milling(build_model(ctx, obj), params)
    except Exception:
        return []
    groups: Dict[str, List[Dict[str, Any]]] = {}
    for i in issues:
        if i.get("severity") in ("error", "warning") and i.get("check") != "hole_size":
            groups.setdefault(i.get("check", ""), []).append(i)
    out = []
    for found in groups.values():
        plural = found[0].get("plural")
        if len(found) > 1 and plural:
            try:
                out.append(plural % len(found))
                continue
            except (TypeError, ValueError):
                pass
        out.append(found[0].get("message", "") + ("" if len(found) == 1 else " (and %d more)" % (len(found) - 1)))
    return out


def _output(ctx: FreeCADContext, a: Dict[str, Any], stem: str, ext: str, suffix: str = "") -> str:
    if a.get("path"):
        path = resolve_path(ctx, a["path"])
        base, given = os.path.splitext(path)
        return base + suffix + (given or ext)
    safe = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in stem) or "part"
    return resolve_path(ctx, safe + suffix + ext)


def flip_note(axis: str, zero: str, size: Tuple[float, float]) -> str:
    """How to turn the stock over and set the work zero again for the bottom setup."""
    if axis == "y":
        turn = "Turn the stock over left to right, about the Y axis: the right edge is now on the left"
        mirrored, length = "X", size[0]
        corner = "the old front right corner"
    else:
        turn = "Turn the stock over front to back, about the X axis: the back edge is now at the front"
        mirrored, length = "Y", size[1]
        corner = "the old back left corner"
    if zero == "center":
        where = ("Zero X Y on the stock's centre again (probe both edges in X and in Y and take the middle); "
                 "this cancels any error in the stock's size")
    else:
        where = ("Zero X Y on the front left corner again (%s). The stock must be exactly %s mm in %s for the "
                 "two sides to line up; zero='center' does not need that"
                 % (corner, _n(length), mirrored))
    return ("%s. %s. Zero Z on the new top (the stock's old bottom). Rest the stock on the faced top and "
            "clamp it on the margin around the part." % (turn, where))


def _simulate(ctx: FreeCADContext, shape, text: str, rapid: float, origin: Tuple[float, float, float],
              size: Tuple[float, float], shift: Tuple[float, float], depth: float,
              tools: Dict[int, Tuple], leftover: bool, air_cut: float) -> Dict[str, Any]:
    """Run the program over the stock and compare with the part (see openfillet.cam.simulate)."""
    from ..cam import simulate

    box = (-shift[0], -shift[1], size[0] - shift[0], size[1] - shift[1])
    segs = gcode.parse(text, rapid)
    if air_cut:
        for s in segs:  # check the real program the air cut stands for
            s.start = (s.start[0], s.start[1], s.start[2] - air_cut)
            s.end = (s.end[0], s.end[1], s.end[2] - air_cut)
            if s.points:
                s.points = [(p[0], p[1], p[2] - air_cut) for p in s.points]
    points, facets = shape.tessellate(0.05)
    pts = [(p.x - origin[0], p.y - origin[1], p.z - origin[2]) for p in points]
    triangles = [(pts[f[0]], pts[f[1]], pts[f[2]]) for f in facets]
    try:
        out = simulate.simulate(segs, tools, box, depth, triangles, leftover=leftover, stopped=lambda: _cancelled(ctx))
    except InterruptedError:
        raise ToolError("stopped")
    out["note"] = ("a check from above on a %s mm grid: inside corners keep the tool's radius, so some material "
                   "is always left there; thread milling, tapping and spot drilling are not simulated" % _n(out["resolution_mm"]))
    return out


def _simulation_warnings(sim: Dict[str, Any], setup: str, faced: bool = False) -> List[str]:
    where = " (%s setup)" % setup if setup else ""
    out = []
    g = sim.get("gouges") or {}
    if g.get("area_mm2"):
        out.append("simulation%s: the tool cuts up to %s mm into the part, over %s mm2, worst at X%s Y%s"
                   % (where, _n(g["deepest_mm"]), _n(g["area_mm2"]), _n(g["at"][0]), _n(g["at"][1])))
    r = sim.get("rapids_into_stock")
    if r:
        out.append("simulation%s: %d rapid move%s through material, first at X%s Y%s Z%s" % (
            where, r["count"], "" if r["count"] == 1 else "s", _n(r["first_at"][0]), _n(r["first_at"][1]),
            _n(r["first_at"][2])))
    top = (sim.get("left_on_part") or {}).get("on_top")
    if faced and top:  # nothing is in the way on a flat top, so this is not an inside corner
        out.append("simulation%s: material is left on the part's top, over %s mm2 and up to %s mm high, worst at X%s Y%s"
                   % (where, _n(top["area_mm2"]), _n(top["highest_mm"]), _n(top["at"][0]), _n(top["at"][1])))
    return out


def _check_surfaces(ctx: FreeCADContext, shape, text: str, rapid: float, origin: Sequence[float], air_cut: float,
                    tools: Dict[int, Tuple], warnings: List[str], setup: str) -> Dict[str, Any]:
    """Hold a program's 3D operations against the part's exact faces (see cam_surface.verify). A program that cuts into
    the part is refused, and one that could not be checked says so, first of all warnings."""
    where = " (%s setup)" % setup if setup else ""
    try:
        found = cam_surface.verify(shape, gcode.parse(text, rapid), origin, air_cut, tools, lambda: _cancelled(ctx))
    except InterruptedError:
        raise ToolError("stopped")
    except Exception as e:  # OpenCascade
        found = {"failed": str(e)[:120]}
    if found.get("deepest_mm") is None:
        warnings.insert(0, "the 3D toolpaths%s could NOT be checked against the part's exact shape%s: only the simulation has "
                        "looked at them. Do not run this program before you have checked it in another simulator"
                        % (where, " (%s)" % found["failed"] if found.get("failed") else ""))
    elif found["deepest_mm"] > cam_surface.ALLOWED:
        raise ToolError("no program written%s: the 3D toolpath cuts up to %s mm into the part at X%s Y%s Z%s (%s). Try another "
                        "finish_tool_diameter, or leave 'surface' out of the operations" % (
                            (where, _n(found["deepest_mm"])) + tuple(_n(v) for v in found["at"]) + (found["operation"],)))
    elif found.get("stopped_early"):
        warnings.append("only %d positions of the 3D toolpaths%s were checked against the part's exact shape before the time for "
                        "it was up" % (found["positions"], where))
    return found


def _program(name: str, ops: List[gcode.Operation], post_name: str, origin: Tuple[float, float, float],
             notes: List[str], rapid: float, floor: float, size: Tuple[float, float],
             shift: Tuple[float, float], options: Optional[Dict[str, Any]] = None, clearance: float = CLEARANCE,
             past: float = 0.0, beside: str = "") -> Tuple[str, Dict[str, Any], List[str]]:
    """Post one setup's operations and read them back: (text, analysis, warnings). ``options``: the
    program's units, coolant, probe, air_cut, machine and overrides (see gcode.Program), and the
    acceleration to time it with. ``clearance``: the height between operations, above the stock.
    ``past``: how far the tool's centre may go outside the stock, for a floor that is open at the side.
    ``beside``: an operation that turns beside the stock on purpose (facing with a face mill)."""
    warnings: List[str] = []
    program = gcode.Program(name, post_name, ops, origin=origin, safe_z=origin[2] + clearance,
                            rapid_feed=rapid, notes=notes,
                            **{k: v for k, v in (options or {}).items() if k != "acceleration_mm_s2"})
    try:
        text, dropped = gcode.post(program)
    except ValueError as e:
        raise ToolError("could not write the G-code: %s" % e)
    if dropped:
        warnings.append("left out of the G-code: %s" % ", ".join("%s (x%d)" % kv for kv in sorted(dropped.items())))
    report = gcode.analyze(text, rapid, top=0.0, acceleration=(options or {}).get("acceleration_mm_s2"))
    capitals = {gcode.comment_text(op.label, True): gcode.comment_text(op.label) for op in ops}
    for o in report["operations"]:  # some controls take capitals only: report the names as they were
        o["operation"] = capitals.get(o["operation"], o["operation"])
    # the tool must stay over the stock (plus its radius around the outline) and above the bed
    box = report.get("cut_box")
    if box and beside:
        cuts = [p for s in gcode.parse(text, rapid) if s.kind == "feed"
                and capitals.get(s.op, s.op) != gcode.comment_text(beside) for p in [s.end] + list(s.points or [])]
        box = {"min": [min(p[i] for p in cuts) for i in range(3)],
               "max": [max(p[i] for p in cuts) for i in range(3)]} if cuts else None
    if box:
        lo = [box["min"][0] + shift[0], box["min"][1] + shift[1], box["min"][2]]
        hi = [box["max"][0] + shift[0], box["max"][1] + shift[1], box["max"][2]]
        room = past + 0.02 if past > 0 else 1e-3  # FreeCAD's arcs there are a few micrometres out
        if lo[0] < -room or lo[1] < -room or hi[0] > size[0] + room or hi[1] > size[1] + room:
            warnings.append("the tool leaves the stock (cuts between X%s..%s, Y%s..%s; the stock is %s x %s mm)"
                            % (_n(box["min"][0]), _n(box["max"][0]), _n(box["min"][1]), _n(box["max"][1]),
                               _n(size[0]), _n(size[1])))
        if lo[2] < floor - 1e-3:
            warnings.append("the tool goes %s mm below the stock's bottom" % _n(floor - lo[2]))
    return text, report, warnings


def generate_toolpaths(ctx: FreeCADContext, a: Dict[str, Any]) -> Dict[str, Any]:
    obj = ctx.get(a["object"])
    try:
        shape = document_shape(obj)
    except Exception:
        shape = getattr(obj, "Shape", None)
    if shape is None or not shape.Solids:
        raise ToolError("%s is not a solid; CNC toolpaths need a solid part" % obj.Name)
    bb = shape.BoundBox
    machine_name, own, warnings = pick_machine(ctx, a)
    if own:  # the call's own arguments win over the machine's
        a = dict(machine.defaults(own), **{k: v for k, v in a.items() if v is not None})
    post_name = a.get("post") or "grbl"
    overrides = machine.post_overrides(own) if own else {}
    dialect = gcode.dialect_for(post_name, overrides)
    ext = dialect["ext"]
    if a.get("tap"):
        if a.get("thread_mill_diameter"):
            raise ToolError("give tap or thread_mill_diameter, not both: each cuts all the tapped holes")
        if not gcode.DIALECTS[post_name].get("tapping"):
            raise ToolError("no rigid tapping on %s: %s. Use thread_mill_diameter to thread mill the holes, or leave tap "
                            "out and tap them by hand" % (gcode.DIALECTS[post_name]["name"], machine.UNSUPPORTED[post_name][
                                ("rigid_tapping", True)]))
        if not dialect.get("tapping"):
            raise ToolError("%s is saved without rigid tapping. Use thread_mill_diameter to thread mill the holes, or leave "
                            "tap out and tap them by hand" % machine_name)
    flip = a.get("flip") or "none"
    if flip not in FLIPS:
        raise ToolError("flip is none, x or y")
    zero = a.get("zero") or "corner"
    sides = [s for s in cam_sides.SIDES if s in (a.get("sides") or ())]
    unknown = [s for s in a.get("sides") or () if s not in cam_sides.SIDES]
    if unknown:
        raise ToolError("unknown side %s; use %s" % (unknown[0], ", ".join(cam_sides.SIDES)))
    several = flip != "none" or bool(sides)  # programs
    suffixes = (["-top"] + (["-bottom"] if flip != "none" else []) + ["-" + s for s in sides]) if several else [""]
    paths = [_output(ctx, a, obj.Label, ext, sfx) for sfx in suffixes]
    extra_paths = ([os.path.splitext(p)[0] + ".svg" for p in paths] if a.get("preview") else [])
    sheet_path = (_output(ctx, a, obj.Label, ".md", "-setup") if a.get("setup_sheet") else None)
    if sheet_path and a.get("path"):
        sheet_path = os.path.splitext(sheet_path)[0] + ".md"
    for path in paths + extra_paths + ([sheet_path] if sheet_path else []):
        if os.path.exists(path) and not a.get("overwrite"):
            raise ToolError("%s already exists; set overwrite=true to replace it, or give another path"
                            % (a.get("path") if len(paths) == 1 and a.get("path") else os.path.basename(path)))

    material = _material(ctx, obj, a.get("material"))
    d = float(a.get("tool_diameter") or 6.0)
    flutes = int(a.get("flutes") or 2)
    tool_mat = a.get("tool_material") or "carbide"
    max_rpm = float(a.get("max_rpm") or 24000)
    min_rpm = float(a.get("min_rpm") or 0)
    try:
        sp = feeds.end_mill(material.key, d, flutes, tool_mat, max_rpm, min_rpm)
    except ValueError as e:
        raise ToolError(str(e))
    if a.get("rpm"):
        sp.rpm = int(a["rpm"])
    if a.get("feed"):
        sp.feed = float(a["feed"])
        sp.plunge = sp.feed / 3.0
    if a.get("plunge_feed"):
        sp.plunge = float(a["plunge_feed"])
    if a.get("depth_per_pass"):
        sp.depth_per_pass = float(a["depth_per_pass"])
    numbers = machine.ToolNumbers(own.get("tools") or ())
    tool = gcode.Tool(numbers.take("end mill", d), d, "end mill", flutes, tool_mat)

    sizes = sorted((float(v) for v in a.get("smaller_tools") or []), reverse=True)
    for v, bigger in zip(sizes, [d] + sizes):
        if v >= bigger - 1e-3:
            raise ToolError("smaller_tools are end mills smaller than the %s mm one, each of another size; %s mm is not"
                            % (_n(d), _n(v)))

    def within(speeds: feeds.Speeds, max_feed: Optional[float], keep_rpm: bool = False) -> None:
        """Slow cutting data down to what the machine's axes can do, with a note."""
        note = machine.limit_feeds(speeds, max_feed, own.get("max_plunge"), min_rpm, keep_rpm)
        if note:
            speeds.notes.append(note)

    if a.get("rpm") and own.get("max_rpm") and sp.rpm > own["max_rpm"]:
        warnings.append("%d rpm is above %s's maximum of %d rpm" % (sp.rpm, machine_name, own["max_rpm"]))
    within(sp, own.get("max_feed"), bool(a.get("rpm")))

    smaller: List[Tuple[gcode.Tool, feeds.Speeds]] = []
    small_flutes = int(a.get("smaller_flutes") or flutes)
    for v in sizes:
        try:
            ssp = feeds.end_mill(material.key, v, small_flutes, tool_mat, max_rpm, min_rpm)
        except ValueError as e:
            raise ToolError(str(e))
        within(ssp, own.get("max_feed"))
        smaller.append((gcode.Tool(numbers.take("end mill", v), v, "end mill", small_flutes, tool_mat), ssp))

    operations = a.get("operations") or OPERATIONS
    unknown = [o for o in operations if o not in OPERATIONS]
    if unknown:
        raise ToolError("unknown operation %s; use %s" % (unknown[0], ", ".join(OPERATIONS)))
    thickness = bb.ZMax - bb.ZMin
    stock_top = float(a["stock_top"]) if a.get("stock_top") is not None else 0.0
    face_tool = None
    if a.get("face_tool_diameter"):
        if stock_top > EPS and "face" in operations:
            fd, face_flutes = float(a["face_tool_diameter"]), int(a.get("face_tool_flutes") or 4)
            fsp = feeds.face_mill(material.key, fd, face_flutes, max_rpm, min_rpm)
            within(fsp, own.get("max_feed"))
            # a large end mill in the magazine will do as well
            kind = "end mill" if numbers.has("end mill", fd) and not numbers.has("face mill", fd) else "face mill"
            face_tool = (gcode.Tool(numbers.take(kind, fd), fd, kind, face_flutes, "carbide"), fsp)
        else:
            warnings.append("face_tool_diameter: there is nothing to face; give stock_top, the extra stock above the part")
    if flip != "none" and stock_top > EPS and "face" not in operations:
        raise ToolError("with flip the stock rests on its faced top in the second setup: add 'face' to the "
                        "operations, or set stock_top to 0")
    margin = float(a["margin"]) if a.get("margin") is not None else max(d + 2.0, 5.0)
    if margin < d + 1.0 and "profile" in operations:
        raise ToolError("a %s mm margin is too small for the %s mm tool to cut around the part; use at least %s mm"
                        % (_n(margin), _n(d), _n(d + 1.0)))
    tabs = int(a["tabs"]) if a.get("tabs") is not None else 4
    tab_height = float(a.get("tab_height") or min(2.0, thickness / 3.0))
    breakthrough = float(a["breakthrough"]) if a.get("breakthrough") is not None else 0.2
    clearance = float(a["clearance"]) if a.get("clearance") is not None else CLEARANCE
    finish_tool = None
    if a.get("finish_tool_diameter"):
        fd = float(a["finish_tool_diameter"])
        corner = float(a["finish_corner_radius"]) if a.get("finish_corner_radius") is not None else fd / 2.0
        if not 0.1 <= corner <= fd / 2.0 + 1e-6:
            raise ToolError("finish_corner_radius is between 0.1 and half the finishing mill's diameter (a ball nose mill)")
        try:
            finish_speeds = feeds.end_mill(material.key, fd, int(a.get("finish_flutes") or 2), tool_mat, max_rpm, min_rpm)
        except ValueError as e:
            raise ToolError(str(e))
        within(finish_speeds, own.get("max_feed"))
        ball = corner >= fd / 2.0 - 1e-6
        finish_tool = (gcode.Tool(numbers.take("ball mill", fd) if ball else numbers.take("bull nose mill", fd, corner=corner), fd,
                                  "ball mill" if ball else "bull nose mill", int(a.get("finish_flutes") or 2), tool_mat,
                                  corner=corner), finish_speeds)
    sx, sy = bb.XLength + 2 * margin, bb.YLength + 2 * margin
    center = (bb.Center.x, bb.Center.y, bb.Center.z)

    # the two sides: the part as it is, and turned over (always looked at, to say what the top misses)
    recs = hole_records(ctx, obj) if "drill" in operations else []
    under = flip_shape(ctx.App, shape, flip if flip != "none" else "y")
    under_axis = flip if flip != "none" else "y"
    under_recs = [dict(r, position=flip_point(r["position"], center, under_axis), axis=flip_vector(r["axis"], under_axis))
                  for r in recs]
    top_holes, other, top_hole_warnings = drillable(recs, bb.ZMin)
    bottom_holes, _, bottom_hole_warnings = drillable(under_recs, bb.ZMin)
    bottom_refs = {h["ref"] for h in bottom_holes}
    under_floors = pocket_floors(under, bottom_holes)
    warnings += top_hole_warnings
    if flip != "none":
        warnings += bottom_hole_warnings
    side_setups = []
    for side in sides:
        turned_recs = [dict(r, position=cam_sides.turn_point(r["position"], center, side),
                            axis=cam_sides.turn_vector(r["axis"], side)) for r in recs]
        its_shape = cam_sides.turn_shape(ctx.App, shape, side)
        its_holes, _, more = drillable(turned_recs, its_shape.BoundBox.ZMin)
        warnings += more
        side_setups.append((side, its_shape, its_holes))
        other = [ref for ref in other if ref not in {h["ref"] for h in its_holes}]
    for r in recs:
        if r["ref"] in other and (flip == "none" or r["ref"] not in bottom_refs):
            from_below = r["ref"] in bottom_refs
            warnings.append("hole %s is drilled from %s: %s" % (
                r["ref"], "the bottom" if from_below else "the side, along %s" % [round(v, 3) for v in r["axis"]],
                "set flip to x or y to drill it in a second setup" if from_below else "it needs another setup" + next(
                    (": add %s to sides" % s for s in cam_sides.SIDES
                     if cam_sides.turn_vector(r["axis"], s)[2] < -1 + 1e-6), "")))
    n_under = reachable(under, under_floors) if flip == "none" else 0
    if flip == "none" and n_under:
        warnings.append("%s down (pockets from below): set flip to x or y to mill %s in a second setup" % (
            "1 flat floor faces" if n_under == 1 else "%d flat floors face" % n_under, "it" if n_under == 1 else "them"))

    drills: Dict[float, Tuple[gcode.Tool, feeds.Speeds]] = {}
    used = top_holes + (bottom_holes if flip != "none" else []) + [h for _, _, holes in side_setups for h in holes]
    taps: Dict[Tuple[float, float, bool], Tuple[gcode.Tool, feeds.Speeds]] = {}
    spot_drill = None
    for dia in sorted({h["diameter"] for h in used}):  # T2, T3 ... smallest first, or the magazine's numbers
        ds = feeds.drill(material.key, dia, "hss", max_rpm, min_rpm)
        within(ds, own.get("max_plunge"))
        drills[dia] = (gcode.Tool(numbers.take("drill", dia), dia, "drill", 2, "hss"), ds)
    if a.get("spot_drill_diameter") and used:
        sd = float(a["spot_drill_diameter"])
        ssp = feeds.drill(material.key, sd, "hss", max_rpm, min_rpm)
        ssp.feed = ssp.plunge = ssp.feed / 2.0
        within(ssp, own.get("max_plunge"))
        spot_drill = (gcode.Tool(numbers.take("spot drill", sd), sd, "spot drill", 2, "hss"), ssp)
    elif a.get("spot_drill_diameter"):
        warnings.append("spot_drill_diameter: there are no holes from the hole tool to drill")
    thread_mill = None
    if a.get("thread_mill_diameter"):
        td = float(a["thread_mill_diameter"])
        try:
            tsp = feeds.end_mill(material.key, td, int(a.get("thread_mill_flutes") or 3), "carbide", max_rpm, min_rpm)
        except ValueError as e:
            raise ToolError(str(e))
        threaded = [h for h in used if h.get("thread_spec")]
        if threaded:
            # the feed at the tool's centre is slower than at its edge on an inside arc; full-depth threads
            # take half the side-milling feed
            major = min(h["thread_spec"]["major"] for h in threaded)
            tsp.feed = tsp.feed * max(0.1, (major - td) / major) * 0.5
            tsp.plunge = tsp.feed
            within(tsp, min(own.get("max_feed") or math.inf, own.get("max_plunge") or math.inf))  # a helix
            thread_mill = (gcode.Tool(numbers.take("thread mill", td), td, "thread mill", int(a.get("thread_mill_flutes") or 3),
                                      "carbide"), tsp)
        else:
            warnings.append("thread_mill_diameter: there are no tapped holes from the hole tool to thread mill")
    elif a.get("tap"):
        lead_threads = float(a["tap_lead"]) if a.get("tap_lead") is not None else TAP_LEAD
        tapped, more = plan_tapping(used, lead_threads)
        warnings += more
        if not tapped and not more:
            warnings.append("tap: there are no tapped holes from the hole tool to tap")
        for h in sorted(tapped, key=tap_key):
            key, t = tap_key(h), h["thread_spec"]
            if key in taps:
                continue
            try:
                ps = feeds.tap(material.key, t["major"], t["exact"], t["tpi"], max_rpm, min_rpm, own.get("max_plunge"))
            except ValueError as e:
                raise ToolError(str(e))
            taps[key] = (gcode.Tool(numbers.take("tap", t["major"], t["exact"], t["left_hand"]), t["major"], "tap", 1,
                                    "hss", t["designation"], t["left_hand"]), ps)
        below = [h for h in tapped if h["through"]]
        if below:  # first: a drill or a tap that runs into the vise is the worst of these
            deep = max(max(h["below"], breakthrough) + DRILL_POINT * h["diameter"] for h in below)
            warnings.insert(0, "the drill goes up to %s mm below the part in %d through hole%s, so that the tap can come "
                            "out: leave that much room under the stock there, clear of parallels, clamps and the table"
                            % (_n(math.ceil(deep * 10) / 10), len(below), "" if len(below) == 1 else "s"))
        if tapped and not own.get("rigid_tapping"):
            warnings.insert(0, "rigid tapping needs %s on the machine. Make sure it has it before running this: without it "
                            "the taps break. Save it with cnc_machine (rigid_tapping)" % gcode.TAP_NEEDS[post_name])
    elif any(h.get("thread_spec") for h in used):
        warnings.append("tapped holes are drilled to the tap drill size only: tap them, or give thread_mill_diameter "
                        "to thread mill them%s" % (", or set tap for rigid tapping" if dialect.get("tapping") else ""))
    chamfer_tool = None
    if a.get("chamfer_tool_diameter"):
        vd = float(a["chamfer_tool_diameter"])
        try:
            vsp = feeds.end_mill(material.key, vd, 2, "carbide", max_rpm, min_rpm)
        except ValueError as e:
            raise ToolError(str(e))
        within(vsp, own.get("max_feed"))
        chamfer_tool = (gcode.Tool(numbers.take("v-bit", vd), vd, "v-bit", 2, "carbide"), vsp)
    through_xy = [(h["x"], h["y"]) for h in top_holes if h["through"]]
    through_xy += [flip_point((h["x"], h["y"], 0), center, under_axis)[:2] for h in bottom_holes
                   if h["through"] and flip != "none"]
    openings, opening_warnings = (through_openings(shape, through_xy, sizes[-1] if sizes else d)
                                  if "profile" in operations else ([], []))
    warnings += opening_warnings
    # the first tool goes round the cut-outs it fits into; the smaller ones clear the others
    cutouts = [w for w in openings if fits_in(w, d)] if sizes else openings

    common = {"operations": operations, "top": bb.ZMax, "bottom": bb.ZMin, "margin": margin, "tool": tool,
              "speeds": sp, "strategy": a.get("strategy") or "offset", "tabs": tabs, "tab_height": tab_height,
              "tab_width": float(a.get("tab_width") or max(6.0, 2 * d)), "breakthrough": breakthrough,
              "clearance": clearance, "drills": drills, "thread_mill": thread_mill, "chamfer_tool": chamfer_tool,
              "taps": taps, "spot_drill": spot_drill, "smaller": smaller, "face_tool": face_tool,
              "finish_tool": finish_tool, "surface": "surface" in operations,
              "scallop": float(a.get("scallop_height") or cam_surface.SCALLOP),
              "finish_stepover": float(a["finish_stepover"]) if a.get("finish_stepover") else None,
              "finish_stock": float(a["finish_stock"]) if a.get("finish_stock") is not None else min(
                  cam_surface.LEAVE, finish_tool[0].diameter / 20.0 if finish_tool else cam_surface.LEAVE)}
    setups = [dict(common, name="top", shape=shape, stock_top=stock_top, floors=pocket_floors(shape, top_holes),
                   top_faces=top_faces(shape), cutouts=cutouts, openings=openings, outline=flip == "none",
                   holes=top_holes)]
    if flip != "none":
        setups.append(dict(common, name="bottom", shape=under, stock_top=0.0, floors=under_floors, top_faces=[],
                           cutouts=[], openings=[], outline=True, holes=bottom_holes))
        # in the second setup the stock rests on the part's top: say when that is little or nothing
        rest = flat_area(shape, top_faces(shape))
        footprint = bb.XLength * bb.YLength
        if rest <= EPS:
            warnings.append("the part has no flat top to rest on in the bottom setup: only the stock around it holds "
                            "it; support it with a fixture or packing, and cut lightly")
        elif rest < REST_SHARE * footprint:
            warnings.append("in the bottom setup the part rests on its flat top, %d %% of its footprint: put packing "
                            "or a fixture under the rest so the bottom cuts do not push it down"
                            % round(100 * rest / footprint))
        if not bottom_face(shape):
            warnings.append("the part has no flat bottom: zero Z of the bottom setup on the stock around the part")
    if side_setups:  # the part is out of its stock, and what the setups before have finished stays as it is
        mesh, round_too = cam_surface.mesh_of(shape, 0.05), bool(finish_tool) and "surface" in operations
        ways = [mesh] + ([cam_sides.flipped_mesh(mesh)] if flip != "none" else [])
        done = cam_sides.finished(ways, round_too)
        for side, its_shape, its_holes in side_setups:
            names = {"Face%d" % f for f in done}
            floors = {z: [n for n in found if n not in names] for z, found in pocket_floors(its_shape, its_holes).items()}
            floors = {z: found for z, found in floors.items() if found}
            through = [(h["x"], h["y"]) for h in its_holes if h["through"]]
            own_openings, more = through_openings(its_shape, through, sizes[-1] if sizes else d) if "profile" in operations else ([], [])
            warnings += more
            setups.append(dict(common, name=side, shape=its_shape, top=its_shape.BoundBox.ZMax, bottom=its_shape.BoundBox.ZMin,
                               stock_top=0.0, margin=0.0, floors=floors, top_faces=[],
                               cutouts=[w for w in own_openings if fits_in(w, d)], openings=own_openings, outline=False,
                               holes=its_holes, finished=names))
            # what can be reached from several sides is finished from the first
            ways.append(cam_sides.turned_mesh(mesh, side))
            done |= cam_sides.finished(ways, round_too)
    for setup in setups:
        cones = [c["face"] for c in chamfers(setup["shape"]) if chamfer_tool and c["size"] <= 0.45 * chamfer_tool[0].diameter + EPS]
        setup["not_surfaces"] = cam_sides.numbers(list(setup.get("finished", ())) + cones)
        if not finish_tool and "surface" in operations:
            warnings += cam_surface.not_milled(setup["shape"], setup["holes"], setup["not_surfaces"],
                                               setup["name"] if several else "")

    rapid = float(a.get("rapid_rate") or 3000)
    options = {"units": a.get("units") or "mm", "coolant": a.get("coolant") or "none",
               "probe": float(a["probe_plate"]) if a.get("probe_plate") is not None else None,
               "air_cut": float(a.get("air_cut") or 0.0), "machine": machine_name}
    accel = float(a["acceleration"]) if a.get("acceleration") is not None else ACCELERATION
    options["acceleration_mm_s2"] = accel
    if options["probe"] is not None and post_name == "marlin":
        warnings.append("Marlin probes Z with G38.2 only when it was built with G38_PROBE_TARGET; check yours")
    if options["air_cut"]:
        warnings.append("AIR CUT: the program runs %s mm above the stock and cuts nothing; the depths reported are "
                        "%s mm higher too. Make the real program without air_cut" % (_n(options["air_cut"]),
                                                                                     _n(options["air_cut"])))
    if zero == "center":
        shift = (sx / 2.0, sy / 2.0)
        where = "top of the stock, at its centre"
    else:
        shift = (0.0, 0.0)
        where = "top of the stock, at its front left corner"
    tool_kinds = {tool.number: ("end mill", d)}
    for mill, _ in smaller + ([face_tool] if face_tool else []):
        tool_kinds[mill.number] = (mill.kind, mill.diameter)
    if finish_tool:
        tool_kinds[finish_tool[0].number] = (finish_tool[0].kind, finish_tool[0].diameter, finish_tool[0].corner)
    for dt, _ in drills.values():
        tool_kinds[dt.number] = ("drill", dt.diameter)
    for extra in [thread_mill, chamfer_tool, spot_drill] + list(taps.values()):
        if extra:
            tool_kinds[extra[0].number] = (extra[0].kind, extra[0].diameter)
    results = []
    loaded: List[int] = []  # the tools the programs use
    total_setups = len(setups)
    for i, setup in enumerate(setups):
        sbb = setup["shape"].BoundBox
        sided = setup["name"] in cam_sides.SIDES
        margin, thickness = setup["margin"], sbb.ZLength  # each setup has its own
        sx, sy = sbb.XLength + 2 * margin, sbb.YLength + 2 * margin
        shift = (sx / 2.0, sy / 2.0) if zero == "center" else (0.0, 0.0)
        setup["size"], setup["shift"] = (sx, sy, thickness + setup["stock_top"]), shift
        ops, cam_warnings = build_operations(ctx, setup["shape"], setup)
        warnings += cam_sides.still_open(cam_warnings, done) if side_setups else cam_warnings
        if not ops:
            if several:
                warnings.append("nothing to machine in the %s setup: no program for it" % setup["name"])
                continue
            raise ToolError("no toolpaths: %s" % ("; ".join(warnings) or "nothing to machine from the top"))
        origin = (sbb.XMin - margin + shift[0], sbb.YMin - margin + shift[1], sbb.ZMax + setup["stock_top"])
        notes = [where.replace("the stock", "the part") if sided else where]
        if several:
            if sided:
                setup["zero_note"] = cam_sides.note(setup["name"], zero, setup["size"])
                how, more = cam_sides.clamping(setup["shape"], setup["name"], *cam_sides.reached(
                    ops, setup["shape"], breakthrough, [h for h in setup["holes"] if h["through"]], bool(setup["openings"])))
                setup["clamping"] = how
                warnings += more
                deep = [p for op in ops if op.tool is tool for points in cam_surface.cuts(op, 1.0) for p in points]
                deep = sbb.ZMax - min(p[2] for p in deep) if deep else 0.0
                if deep > LONG_REACH * d:
                    warnings.append("%s setup: the %s mm end mill cuts %s mm deep, %s x its diameter: it needs that much reach, "
                                    "with a neck no thicker than its edges" % (setup["name"], _n(d), _n(round(deep, 1)), _n(round(deep / d, 1))))
            notes.append("Setup %d of %d, %s: %s" % (i + 1, total_setups, setup["name"], "the stock on its bottom" if i == 0 else
                                                     "%s. %s" % (setup["zero_note"], setup["clamping"]) if sided
                                                     else flip_note(flip, zero, (sx, sy))))
        notes += ["%s %s x %s x %s mm, %s" % ("The part as it stands," if sided else "Stock", _n(sx), _n(sy),
                                              _n(thickness + setup["stock_top"]), "on its side without stock round it" if sided
                                              else "the part sits on its bottom" if i == 0 else "turned over"),
                  "Material %s" % material.name]
        holes = setup["holes"]
        floor = -(thickness + setup["stock_top"]) - max(
            [max(breakthrough, h.get("below", 0.0)) + DRILL_POINT * h["diameter"] for h in holes] or [breakthrough])
        name = obj.Label if not several else "%s, %s setup" % (obj.Label, setup["name"])
        loaded = sorted(set(loaded) | {op.tool.number for op in ops})
        if dialect.get("number"):  # the second setup is a program of its own in the control's memory
            overrides = dict(overrides, program_number=dialect["program_number"] + i)
        text, report, more = _program(name, ops, post_name, origin, notes, rapid, floor, (sx, sy), shift,
                                      dict(options, overrides=overrides), clearance,
                                      max(0.0, setup.get("past", 0.0) - margin),
                                      ops[0].label if face_tool and ops[0].tool is face_tool[0] else "")
        warnings += more
        over = machine.check_travel(gcode.parse(text, rapid), own["travel"]) if own.get("travel") else None
        if over:  # first: the list of warnings is cut short when it is long
            warnings.insert(0, over if not several else "%s setup: %s" % (setup["name"], over))
        if setup.get("surfaces"):
            report["surfaces"] = dict(setup["surfaces"], check=_check_surfaces(
                ctx, setup["shape"], text, rapid, origin, options["air_cut"], tool_kinds, warnings, setup["name"] if several else ""))
        if a.get("simulate") or setup.get("surfaces") or sided:
            report["simulation"] = _simulate(ctx, setup["shape"], text, rapid, origin, (sx, sy), shift,
                                             thickness + setup["stock_top"], tool_kinds, not several,
                                             options["air_cut"])
            gouges = report["simulation"]["gouges"]
            if sided and gouges["area_mm2"]:
                raise ToolError("no program written: in the %s setup the tool would cut up to %s mm into the part, at X%s Y%s. Try "
                                "another tool_diameter, or leave %s out of sides" % (
                                    setup["name"], _n(gouges["deepest_mm"]), _n(gouges["at"][0]), _n(gouges["at"][1]), setup["name"]))
            warnings += _simulation_warnings(report["simulation"], setup["name"] if several else "",
                                             "face" in operations)
        results.append((setup, paths[i], text, report))

    if not results:
        raise ToolError("no toolpaths: %s" % "; ".join(warnings))
    setups_used = ["+Z"] + (["-Z"] if flip != "none" else []) + [cam_sides.AXES[s] for s in sides]
    margin, thickness = common["margin"], bb.ZLength  # the first setup's again
    sx, sy = bb.XLength + 2 * margin, bb.YLength + 2 * margin
    warnings += ["check_manufacturability: " + w for w in _dfm_warnings(ctx, obj, sizes[-1] if sizes else d, setups_used)]
    idle = [_n(t.diameter) for t, _ in smaller if t.number not in loaded]
    if idle:
        warnings.append("nothing for the %s mm end mill%s to do: the larger one%s everywhere %s would; not in the program"
                        % (" and ".join(idle), "" if len(idle) == 1 else "s", " gets" if len(idle) == len(sizes) == 1
                           else "s get", "it" if len(idle) == 1 else "they"))
    if face_tool and face_tool[0].number in loaded:
        warnings.append("the %s mm face mill goes %s mm past the stock on every side, down to the part's top: keep clamps "
                        "and jaws lower than that" % (_n(face_tool[0].diameter),
                                                      _n(face_tool[0].diameter + FACE_ROOM)))
    absent = ["T%d %s" % (n, numbers.missing[n]) for n in loaded if n in numbers.missing]
    if absent:
        warnings.insert(0, "not in %s's tool list: %s. Load %s under %s, or give cnc_machine the number it has"
                        % (machine_name, ", ".join(absent), "it" if len(absent) == 1 else "them",
                           "that number" if len(absent) == 1 else "those numbers"))
    if sp.notes:
        warnings += sp.notes
    for _, ps in taps.values():
        warnings += ps.notes
    for mill, ms in smaller + [t for t in (face_tool, finish_tool) if t]:
        if mill.number in loaded:
            warnings += [n for n in ms.notes if n not in warnings]
    for extra in (thread_mill, chamfer_tool, spot_drill):
        if extra and extra[0].number in loaded and own:
            warnings += [n for n in extra[1].notes if n not in warnings]
    for _, (_, ds) in sorted(drills.items()):
        warnings += [n for n in ds.notes if n not in warnings]

    root = getattr(ctx, "file_root", None)

    def rel(path: str) -> str:
        return os.path.relpath(path, os.path.realpath(root)).replace(os.sep, "/") if root else path

    def write(path: str, text: str) -> None:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)

    shown = []
    previews = []
    for setup, path, text, _ in results:
        write(path, text)
        shown.append(rel(path))
        if a.get("preview"):
            from ..cam import preview

            svg_path = os.path.splitext(path)[0] + ".svg"
            title = obj.Label if not several else "%s, %s setup" % (obj.Label, setup["name"])
            (wide, deep, high), (left, front) = setup["size"], setup["shift"]
            write(svg_path, preview.svg(gcode.parse(text, rapid), (-left, -front, wide - left, deep - front), high, title))
            previews.append(rel(svg_path))
    tools = [{"number": tool.number, "tool": tool.describe(), **sp.as_dict()}]
    for mill, ms in smaller + [t for t in (face_tool, finish_tool) if t]:
        if mill.number in loaded:
            tools.append({"number": mill.number, "tool": mill.describe(), **ms.as_dict()})
    for dia, (dt, ds) in sorted(drills.items()):
        tools.append({"number": dt.number, "tool": dt.describe(), "rpm": ds.rpm, "feed_mm_min": round(ds.feed),
                      "peck_mm": round(ds.depth_per_pass, 2) or None})
    for extra, prefix in ((spot_drill, "Spot drill"), (thread_mill, "Thread mill"), (chamfer_tool, "Chamfer")):
        if extra and any(o["operation"].startswith(prefix) for _, _, _, r in results for o in r["operations"]):
            tt, ts = extra
            tools.append({"number": tt.number, "tool": tt.describe(), "rpm": ts.rpm, "feed_mm_min": round(ts.feed)})
    for (_, pitch, _), (tt, ts) in sorted(taps.items()):
        tools.append({"number": tt.number, "tool": tt.describe(), "rpm": ts.rpm, "feed_mm_min": round(ts.feed, 3),
                      "pitch_mm": round(pitch, 4)})
    origin_text = "X0 Y0 at the stock's %s, Z0 on its top" % ("centre" if zero == "center" else "front left corner")
    out: Dict[str, Any] = {"post": post_name, "material": material.name}
    if machine_name:
        out["machine"] = machine_name
    to_do = gcode.at_the_machine(dialect, loaded, bool(taps))
    if to_do:
        out["at_the_machine"] = to_do
    if options["units"] != "mm":
        out["units"] = "inch (the results here are in mm)"
    total = sum(r["time_s"] for _, _, _, r in results)
    if not several:
        _, _, text, report = results[0]
        out.update({"file": shown[0], "time": report["time"], "time_s": report["time_s"],
                    "operations": report["operations"], "cut_box_mm": report.get("cut_box"),
                    "lines": text.count("\n")})
        if report.get("simulation"):
            out["simulation"] = report["simulation"]
        if report.get("surfaces"):
            out["surfaces"] = report["surfaces"]
    else:
        out.update({"files": shown, "time": gcode.format_duration(total), "time_s": round(total, 1),
                    "operations": [dict(o, setup=s["name"]) for s, _, _, r in results for o in r["operations"]],
                    "setups": [{"setup": s["name"], "file": f, "time": r["time"], "time_s": r["time_s"],
                                "operations": [o["operation"] for o in r["operations"]],
                                "zero": origin_text if s["name"] == "top" else s.get("zero_note") or flip_note(flip, zero, (sx, sy)),
                                **({"clamping": s["clamping"]} if s.get("clamping") else {}),
                                "cut_box_mm": r.get("cut_box"), "lines": t.count("\n"),
                                **{k: r[k] for k in ("simulation", "surfaces") if r.get(k)}}
                               for (s, _, t, r), f in zip(results, shown)]})
    out["tools"] = tools
    from .cost_tools import remember

    remember(ctx, obj, machining_time_min=total / 60.0)
    out["stock"] = {"size_mm": [round(sx, 3), round(sy, 3), round(thickness + stock_top, 3)], "origin": origin_text}
    out["warnings"] = warnings[:MAX_WARNINGS] + (["and %d more" % (len(warnings) - MAX_WARNINGS)]
                                                 if len(warnings) > MAX_WARNINGS else [])
    if not several and results[0][3].get("time_at_full_feed_s") is not None:
        out["time_at_full_feed_s"] = results[0][3]["time_at_full_feed_s"]
    if previews:
        out["previews"] = previews
    if sheet_path:
        write(sheet_path, setup_sheet(obj.Label, out, warnings))
        out["setup_sheet"] = rel(sheet_path)
    out["note"] = (("Time counts speeding up, slowing down and corners at %s mm/s^2 (set acceleration to your "
                    "machine's), rapids at %s mm/min. " % (_n(accel), _n(rapid)) if accel else
                    "Time counts feeds and rapids at %s mm/min without acceleration, so the machine takes longer. "
                    % _n(rapid)) +
                   "Feeds and speeds are starting values for light machines (%s); check them for your machine "
                   "and simulate the program before running it." % feeds.SOURCES.split(";")[0])
    return out


def _cell(v: Any) -> str:
    return str(v).replace("|", "/").replace("\n", " ")


def setup_sheet(label: str, out: Dict[str, Any], warnings: Sequence[str]) -> str:
    """A Markdown setup sheet for the machine operator: stock, zero, tools, operations and times, warnings."""
    size = out["stock"]["size_mm"]
    lines = ["# Setup sheet: %s" % label, "",
             "- %sController: %s%s" % ("Machine: %s. " % out["machine"] if out.get("machine") else "", out["post"],
                                       ", inch" if out.get("units") else ""),
             "- Material: %s" % out["material"],
             "- Stock: %s x %s x %s mm" % tuple(_n(v) for v in size),
             "- Zero: %s" % out["stock"]["origin"],
             "- Total time: %s (estimate)" % out["time"]]
    if out.get("at_the_machine"):
        lines.append("- At the machine: %s" % out["at_the_machine"])
    lines.append("")
    setups = out.get("setups") or [{"setup": "top", "file": out["file"], "time": out["time"],
                                    "zero": out["stock"]["origin"]}]
    for i, s in enumerate(setups):
        lines += ["## Setup %d of %d: %s" % (i + 1, len(setups), s["setup"]), "",
                  "- Program: `%s` (%s)" % (s["file"], s["time"]), "- Zero: %s" % s["zero"]]
        lines += (["- Clamping: %s" % s["clamping"]] if s.get("clamping") else []) + [""]
        lines += ["| Operation | Time | Deepest Z (mm) |", "| --- | --- | --- |"]
        for o in out["operations"]:
            if o.get("setup", "top") == s["setup"] or len(setups) == 1:
                lines.append("| %s | %s | %s |" % (_cell(o["operation"]), gcode.format_duration(o["time_s"]),
                                                    "" if o.get("min_z") is None else _n(o["min_z"])))
        lines.append("")
    lines += ["## Tools", "", "| Tool | Description | rpm | Feed (mm/min) |", "| --- | --- | --- | --- |"]
    for t in out["tools"]:
        lines.append("| T%d | %s | %s | %s |" % (t["number"], _cell(t["tool"]), t.get("rpm", ""),
                                                 t.get("feed_mm_min", "")))
    lines.append("")
    if warnings:
        lines += ["## Check before running", ""] + ["- %s" % w for w in warnings] + [""]
    lines += ["Simulate the program first (CAMotics, your controller's preview or an air cut), and check the "
              "feeds for your machine. Made by OpenFillet.", ""]
    return "\n".join(lines)


def register(reg: ToolRegistry) -> None:
    @reg.tool(
        "generate_toolpaths",
        """
        CNC toolpaths for milling or routing a solid part on three axes, with FreeCAD's CAM workbench; writes G-code for grbl, linuxcnc, mach3/mach4, marlin, fanuc or haas into the project
        folder, or for one machine saved with cnc_machine (its tool numbers, offsets, limits, start and end). With
        flip, a second setup and program mills the bottom after the stock is turned over; sides adds setups on the
        part's sides. finish_tool_diameter mills slopes, fillets and freeform faces in 3D.
        Operations: face (stock above the part), pocket (every flat floor below the top), drill (holes
        made by the hole tool; tap also taps them), profile (cut-outs, then the outline with holding tabs). Feeds and speeds
        come from the stock material and the end mill. Smaller end mills and a face mill can share the program.
        Returns machining time per operation, tools,
        and warnings (corners the tool cannot reach, holes it cannot cut, features only the bottom reaches).
        X0 Y0 is the stock's front left corner (or centre), Z0 its top. Run check_manufacturability with the
        same tool_diameter first.
        """,
        {
            "object": string("The part to machine."),
            "material": string("Stock material: aluminium, steel, stainless, brass, copper, plastic (acrylic, "
                               "POM, HDPE), hardwood, softwood, sheet_wood (MDF, plywood), cast_iron, titanium "
                               "(default: the part's assigned material)."),
            "tool_diameter": num("End mill diameter in mm (default 6).", minimum=0.1, maximum=50),
            "flutes": integer("End mill flutes (default 2).", minimum=1, maximum=8),
            "smaller_tools": array({"type": "number", "minimum": 0.1, "maximum": 50},
                                   "Diameters in mm of smaller end mills for the same program. Each mills only what the "
                                   "larger ones left: inside corners, narrow pockets and slots, small cut-outs."),
            "smaller_flutes": integer("Their flutes (default: as flutes).", minimum=1, maximum=8),
            "face_tool_diameter": num("Face the stock with a face mill or surfacing bit of this diameter in mm instead of "
                                      "the end mill (with stock_top).", minimum=6, maximum=200),
            "face_tool_flutes": integer("Its cutting edges (default 4).", minimum=1, maximum=16),
            "tool_material": enum("carbide (default) or hss.", list(feeds.TOOL_MATERIALS)),
            "operations": array({"type": "string", "enum": OPERATIONS},
                                "Which operations (default all); they run as face, drill, pocket, surface, profile."),
            "finish_tool_diameter": num("Mill slopes, fillets and freeform faces in 3D: rough them with the end mill, then "
                                        "finish them with a ball nose mill of this diameter in mm. An inside fillet needs "
                                        "a ball no larger than it. Takes a minute or so.", minimum=0.2, maximum=50),
            "finish_corner_radius": num("Its corner radius in mm, for a bull nose mill (default: half the diameter, a ball).",
                                        minimum=0.1, maximum=25),
            "finish_flutes": integer("Its flutes (default 2).", minimum=1, maximum=8),
            "scallop_height": num("Height of the ridges between finishing passes in mm (default 0.02).", minimum=0.001,
                                  maximum=1),
            "finish_stepover": num("Distance between finishing passes along the surface in mm, instead of scallop_height.",
                                   minimum=0.02, maximum=20),
            "finish_stock": num("Stock roughing leaves for it in mm (default 0.3, or a twentieth of a small mill).", minimum=0.05,
                                maximum=5),
            "sides": array({"type": "string", "enum": list(cam_sides.SIDES)},
                           "Sides of the part (front is -Y, back +Y, left -X, right +X) to mill what only they reach: a program "
                           "each, after the others, with the finished part clamped with that side up."),
            "strategy": enum("Pocket clearing: offset (default) or adaptive (constant tool load, slower to "
                             "compute).", STRATEGIES),
            "post": enum("Controller dialect (default: the machine's, else grbl).", list(gcode.POSTS)),
            "machine": string("A machine saved with cnc_machine (default: the project's default one; none: only the "
                              "post). Its limits, units and coolant apply where this call gives none."),
            "stock_top": num("Extra stock above the part's top in mm, removed by facing (default 0).", minimum=0),
            "margin": num("Stock around the part on each side in mm (default tool diameter + 2, at least 5).",
                          minimum=0),
            "clearance": num("Height above the stock for moves across it, in mm (default 5, or the machine's): more "
                             "than the clamps and vise jaws stand up.", minimum=1, maximum=500),
            "tabs": integer("Holding tabs on the outline (default 4; 0 for none); round each piece, for a part in "
                            "separate pieces.", minimum=0, maximum=20),
            "tab_height": num("Tab height in mm (default 2, at most a third of the thickness).", minimum=0.1),
            "tab_width": num("Tab width in mm (default 2 x tool diameter, at least 6).", minimum=0.5),
            "breakthrough": num("How far the outline cut and through holes go below the part, into the "
                                "spoilboard, in mm (default 0.2).", minimum=0, maximum=5),
            "max_rpm": num("Spindle's maximum speed (default 24000).", minimum=100),
            "min_rpm": num("Spindle's minimum speed (default 0).", minimum=0),
            "rpm": num("Override the spindle speed.", minimum=100),
            "feed": num("Override the cutting feed, mm/min.", minimum=1),
            "plunge_feed": num("Override the plunge feed, mm/min.", minimum=1),
            "depth_per_pass": num("Override the depth of cut per pass, mm.", minimum=0.01),
            "rapid_rate": num("Rapid speed for the time estimate, mm/min (default 3000).", minimum=100),
            "acceleration": num("Machine acceleration for the time estimate, mm/s^2 (default 300; 0 for none).",
                                minimum=0),
            "flip": enum("Second setup from the bottom: none (default), x (turn the stock over front to back) "
                         "or y (left to right). Mills floors facing down and holes drilled from below, and "
                         "cuts the outline last; writes <name>-top and <name>-bottom programs.", FLIPS),
            "zero": enum("Work zero in X Y: corner (default, front left) or center (best with flip: it "
                         "cancels an error in the stock's size).", ZEROS),
            "thread_mill_diameter": num("Thread mill the tapped holes the hole tool made, after drilling them, with a "
                                        "single-form thread mill of this diameter in mm (smaller than the tap "
                                        "drill; about 0.7 x it). Without it tapped holes are only drilled.",
                                        minimum=0.5, maximum=30),
            "thread_mill_flutes": integer("Thread mill flutes (default 3).", minimum=1, maximum=8),
            "tap": boolean("Tap the tapped holes the hole tool made with machine taps, one per thread, by rigid tapping "
                           "(fanuc, haas: G84; linuxcnc: G33.1). Only for a machine that has it: ask.", default=False),
            "tap_lead": num("How many of the tap's first threads are not full (default 3; bottoming tap about 2, "
                            "spiral point tap about 4): it goes that much deeper than the thread.", minimum=1, maximum=10),
            "spot_drill_diameter": num("Spot drill the holes first with a 90 degree spot drill of this diameter in mm; "
                                       "threaded holes at the surface get a chamfer as wide as the thread.",
                                       minimum=1, maximum=30),
            "chamfer_tool_diameter": num("Cut the part's 45 degree chamfers that face the cutter with a 90 degree "
                                         "V-bit of this diameter in mm, its tip on each chamfer's lower edge "
                                         "(chamfers up to 0.45 x the diameter).", minimum=1, maximum=50),
            "units": enum("Program units: mm (G21, the default unless the machine has another) or inch (G20).", list(gcode.UNITS)),
            "coolant": enum("Coolant: none (default), mist (M7) or flood (M8); off (M9) at tool changes and "
                            "the end.", list(gcode.COOLANTS)),
            "probe_plate": num("Touch plate thickness in mm: zero Z with a probing move (G38.2; G31 on Mach) after "
                               "each tool is loaded. The program pauses for the plate.", minimum=0, maximum=50),
            "air_cut": num("Dry run: run the whole program this many mm higher, above the stock (cuts nothing).",
                           minimum=0, maximum=200),
            "simulate": boolean("Check the programs by removing material on a height map from above: gouges "
                                "into the part and rapid moves through the stock become warnings; material left "
                                "on the part is reported. Takes a few seconds.", default=False),
            "preview": boolean("Also write an SVG picture of each program's toolpaths from above (cuts shaded by "
                               "depth, rapids dashed), next to it.", default=False),
            "setup_sheet": boolean("Also write <name>-setup.md for the operator: stock, zero, tools, operations "
                                   "with times, warnings.", default=False),
            "path": string("Output file (default: the part's name with the post's extension, in the project "
                           "folder); with flip, -top and -bottom are added to its name."),
            "overwrite": boolean("Replace an existing file.", default=False),
        },
        required=["object"],
        category="io",
    )
    def _generate(ctx: FreeCADContext, a: Dict[str, Any]):
        return generate_toolpaths(ctx, a)
