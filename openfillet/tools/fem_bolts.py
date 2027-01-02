"""Bolt preload in the stress analysis of several parts, without FreeCAD.

``analyze_assembly_stress`` takes ``bolts``: parts that are tightened before the working loads act. What a
bolt is made of (head, shank, thread) and which faces do what is read from the CAD model in
:mod:`openfillet.tools.fem_bolts_tools`; this module does the rest in plain Python:

1. **The cut** (:func:`cut_bolts`): the bolt's mesh is parted across the free shank, between two layers of
   elements. The nodes of the cut get a second set for the elements on the thread's side.
2. **The constraint** (:func:`equations`): each second node moves as the first one, shifted along the bolt by
   one common amount, the displacement of a *tightening node*. A force on that node is the bolt's force, a
   held displacement keeps the bolt at the length it was tightened to.
   This is what CalculiX's ``*PRE-TENSION SECTION`` generates, written out here because CalculiX 2.24 gets it
   wrong on tetrahedra: of a 1000 N preload in a bar of tetrahedra 136 N arrives, without an error message
   (1000 N in the same bar of bricks; tests/freecad/test_fem_bolts_freecad.py compares them).
   The cut may be ragged: shifting one side of a body by the same amount everywhere gives the same stresses
   whatever surface the body was parted at (Volterra), so the mesh needs no flat section.
3. **Two steps** (:func:`steps`): tighten (the preload alone), then hold the lengths and apply the working loads.
4. **The results** (:func:`bolt_rows`, :func:`joint_rows`): the forces from the elements' internal forces at the
   cut, the clamping from the contact forces.

Units: mm, N, MPa.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from . import fem
from . import fem_assembly as fa
from .fem import Vec
from .registry import ToolError

JOINT_FRICTION = 0.15  # between clamped parts, unless contacts gives another
HEAD_FRICTION = 0.12  # under the head, unless the bolt's head_friction gives another
CUT_PLACES = (0.5, 0.4, 0.6, 0.3, 0.7, 0.2, 0.8)  # where along the free shank the cut is tried
ELEMENTS_ACROSS = {"coarse": 3.0, "medium": 4.0, "fine": 6.0}  # a bolt's elements are at most its diameter over this
ELEMENTS_FREE = 4.0  # ... and its free length over this
RESIDUAL_SHARE = 2.0e-4  # the largest force out of balance at a node, as a share of the smallest preload ...
RESIDUAL_LOAD_SHARE = 2.0e-3  # ... and of the working loads
CCX_RESIDUAL = 0.005  # CalculiX compares it with this share of an average force
SEPARATED_SHARE = 0.01  # clamping force left, as a share of that after tightening: below this it is separated
OPENED_SHARE = 0.9  # the area still pressed together around the bolts, likewise: below this the joint opens in part
AROUND = 1.0  # around a bolt: within this many of its diameters from its axis (a head reaches 0.8)
PRESSED_SHARE = 0.02  # a face counts as pressed above this share of the preload spread over a bolt diameter squared
SLIP_SHARE = 0.98  # shear over friction x normal force: above this the joint slips
THROUGH_SHARE = 0.5  # a contact that takes this share of a bolt's preload is clamped by it


@dataclass
class Cut:
    """Where a bolt's mesh is parted: ``twin`` maps each node of the cut (kept by the elements on the head's
    side) to its second node, ``beyond`` are the elements (indices into the part's tetrahedra) on the thread's
    side that use those, ``node`` is the tightening node and ``at`` the place along the bolt."""

    node: int
    twin: Dict[int, int]
    beyond: Set[int]
    at: float


@dataclass
class Bolt:
    """A bolt that is tightened. ``axis`` points from the head to the thread; positions along it are measured
    from ``origin``. ``free`` is the free shank, from the face the head bears with to where the thread holds."""

    part: int
    label: str
    origin: Vec
    axis: Vec
    diameter: float  # of the plain shank
    free: Tuple[float, float]
    preload: float
    source: Dict[str, Any] = field(default_factory=dict)  # how the preload was given
    stress_area: Optional[float] = None  # of the thread; None: size not known, the shank's own area is used
    stress_diameter: Optional[float] = None
    yield_strength: Optional[float] = None  # of the property class; None: that of the bolt's material
    torsion_ratio: float = 0.0  # torsion over tension while tightening (bolt_joint); 0: not known
    threaded_in: List[int] = field(default_factory=list)  # parts
    stack: Set[int] = field(default_factory=set)  # the parts it clamps, nut included
    nuts: Set[int] = field(default_factory=set)
    seat: float = 1.0  # the head's bearing area seen along the bolt, over the area itself (a countersunk head: less)
    rims: Dict[int, List[int]] = field(default_factory=dict)  # part: its edges around the bolt, meshed finely
    notes: List[str] = field(default_factory=list)
    cut: Optional[Cut] = None

    def along(self, p: Sequence[float]) -> float:
        return fem._dot(fem._sub(p, self.origin), self.axis)

    def off_axis(self, p: Sequence[float]) -> float:
        r = fem._sub(p, self.origin)
        s = fem._dot(r, self.axis)
        return math.sqrt(max(0.0, fem._dot(r, r) - s * s))

    def element_size(self, fineness: str) -> float:
        """The element size for the bolt and around its hole: small enough for its shank, and for a cut between
        head and thread."""
        size = self.diameter / ELEMENTS_ACROSS[fineness]
        return max(min(size, (self.free[1] - self.free[0]) / ELEMENTS_FREE), size / 3.0)


# ----------------------------------------------------------------------
# the cut
# ----------------------------------------------------------------------

def find_cut(part: fa.PartMesh, bolt: Bolt, at: float) -> Tuple[Set[int], Set[int]]:
    """(the elements beyond ``at``, the nodes they share with the rest): an element is beyond when its middle is."""
    mesh = part.mesh
    s = {n: bolt.along(p) for n, p in mesh.nodes.items()}
    beyond = {i for i, t in enumerate(mesh.tets) if sum(s[n] for n in t[:4]) / 4.0 > at}
    far = {n for i in beyond for n in mesh.tets[i]}
    near = {n for i, t in enumerate(mesh.tets) if i not in beyond for n in t}
    return beyond, far & near


def cut_bolts(asm: fa.Assembly, bolts: Sequence[Bolt], connections: Sequence[fa.Connection],
              held: Dict[int, Set[int]]) -> int:
    """Part every bolt's mesh across its free shank; returns the next free node number. A cut keeps clear of the
    nodes that the head's contact, the thread's bond or a support use."""
    following = max(asm.mesh.nodes) + 1
    for bolt in bolts:
        part = asm.parts[bolt.part]
        nodes = part.mesh.nodes
        taken: Set[int] = {n for n in nodes if n in held}
        for conn in connections:
            if bolt.part not in (conn.a, conn.b):
                continue
            if conn.kind == fa.BONDED:
                taken.update(n for n in conn.nodes if n in nodes)
        start, end = bolt.free
        for t in part.mesh.tris:  # triangles on the head's face and those the thread's bond may reach
            if max(bolt.along(nodes[n]) for n in t) >= end - 1e-6 or min(bolt.along(nodes[n]) for n in t) <= start + 1e-6:
                taken.update(t)
        for share in CUT_PLACES:
            at = start + share * (end - start)
            beyond, shared = find_cut(part, bolt, at)
            if shared and not shared & taken:
                twin = {n: following + 1 + k for k, n in enumerate(sorted(shared))}
                bolt.cut = Cut(following, twin, beyond, at)
                following += 1 + len(twin)
                break
        else:
            raise ToolError("%s: its free shank between the head and the thread (%.3g mm) is too short for the mesh to be "
                            "tightened. Use a finer mesh, or check where the thread begins" % (bolt.label, end - start))
    return following


def deck_nodes(asm: fa.Assembly, bolts: Sequence[Bolt]) -> List[str]:
    out: List[str] = []
    for k, bolt in enumerate(bolts, 1):
        assert bolt.cut is not None
        nodes = asm.parts[bolt.part].mesh.nodes
        out.append("*NODE, NSET=Ntwin%d" % k)
        out += ["%d,%s,%s,%s" % ((twin,) + tuple(fem._fmt(c) for c in nodes[n])) for n, twin in bolt.cut.twin.items()]
        out += ["*NODE, NSET=Nbolt%d" % k, "%d,%s,%s,%s" % ((bolt.cut.node,) + tuple(fem._fmt(c) for c in bolt.origin))]
    return out


def node_sets(bolts: Sequence[Bolt]) -> List[str]:
    """The names of :func:`deck_nodes`'s sets (a temperature change needs a temperature for every node)."""
    return [name % k for k in range(1, len(bolts) + 1) for name in ("Ntwin%d", "Nbolt%d")]


def deck_tets(part: fa.PartMesh, bolts: Sequence[Bolt]) -> List[Tuple[int, ...]]:
    """The part's tetrahedra with the cut's second nodes."""
    for bolt in bolts:
        if bolt.part == part.index and bolt.cut is not None:
            twin, beyond = bolt.cut.twin, bolt.cut.beyond
            return [tuple(twin.get(n, n) for n in t) if i in beyond else t for i, t in enumerate(part.mesh.tets)]
    return list(part.mesh.tets)


def equations(bolts: Sequence[Bolt]) -> List[str]:
    """second node = first node - shift x axis: a positive shift of the tightening node shortens the bolt."""
    out: List[str] = []
    for bolt in bolts:
        assert bolt.cut is not None
        for n, twin in bolt.cut.twin.items():
            for k in range(3):
                terms = "%d,%d,1.,%d,%d,-1." % (twin, k + 1, n, k + 1)
                if abs(bolt.axis[k]) > 1e-12:
                    out += ["3", "%s,%d,1,%s" % (terms, bolt.cut.node, fem._fmt(bolt.axis[k]))]
                else:
                    out += ["2", terms]
    return ["*EQUATION"] + out if out else out


def controls(bolts: Sequence[Bolt], forces: Dict[int, List[float]], temperature: bool) -> List[str]:
    """When a round of the contact solution is accepted. CalculiX measures the forces out of balance against the
    average nodal force, which is a few newtons in a model held together by tens of kilonewtons: it then goes on for
    many rounds about the last newton where two plates just part around a bolt. So they are measured against the
    preload and the working loads."""
    allowed = RESIDUAL_SHARE * min(b.preload for b in bolts)
    load = fem.load_scale(forces, [0.0, 0.0, 0.0]) if forces else 0.0
    if load > 0 and not temperature:
        allowed = min(allowed, RESIDUAL_LOAD_SHARE * load)
    average = fem._fmt(allowed / CCX_RESIDUAL)
    return ["*CONTROLS, PARAMETERS=FIELD", "%s,0.01,%s,%s" % (fem._fmt(CCX_RESIDUAL), average, average)]


def steps(bolts: Sequence[Bolt], start: List[str], supports: List[str], loads: List[str],
          output: List[str]) -> List[str]:
    """The deck's steps: tighten (and press the fits together), then the working loads with every bolt's length held (left out without
    loads). ``start`` opens a step, ``supports`` and ``loads`` are the lines under ``*BOUNDARY`` and the load
    keywords of the second step."""
    out = list(start) + (["*BOUNDARY"] + supports if supports else []) + (["*CLOAD"] if bolts else [])
    out += ["%d,1,%s" % (b.cut.node, fem._fmt(b.preload)) for b in bolts if b.cut is not None]
    prints = ["*NODE PRINT, NSET=Nbolt%d" % k for k in range(1, len(bolts) + 1)]
    printed = [line for head in prints for line in (head, "U")]
    out += output + printed + ["*END STEP"]
    if not loads:
        return out
    out += list(start)
    if not bolts:
        return out + loads + output + ["*END STEP"]
    out += ["*BOUNDARY, FIXED"] + ["%d,1,1" % b.cut.node for b in bolts if b.cut is not None]
    # OP=NEW takes the tightening forces away: the held lengths carry on in their place
    out += ["*CLOAD, OP=NEW"] + (loads[1:] if loads[0] == "*CLOAD" else loads)
    return out + output + printed + ["*END STEP"]


# ----------------------------------------------------------------------
# reading the two steps
# ----------------------------------------------------------------------

Fields = Dict[str, Dict[int, List[float]]]


def split_fields(blocks: Sequence[Tuple[str, float, Dict[int, List[float]]]], loaded: bool) -> Tuple[Fields, Fields]:
    """(the fields after tightening, those at the end): the steps end at time 1 and 2."""
    first: Fields = {}
    last: Fields = {}
    for name, time, data in blocks:
        if time <= 1.0 + 1e-6:
            first[name] = data
        last[name] = data
    if not loaded:
        return first, first
    if not first.get("DISP") or not any(time > 1.0 + 1e-6 for _n, time, _d in blocks):
        raise ToolError("CalculiX wrote no results for %s" % ("the tightening" if not first.get("DISP") else
                                                             "the working loads after tightening"))
    return first, last


def split_print(text: str) -> Tuple[str, str]:
    """The ``.dat`` file's two steps (the same text twice when there is one)."""
    found = re.search(r"S T E P\s+2\b", text)
    return (text[:found.start()], text[found.start():]) if found else (text, text)


def read_shifts(text: str) -> List[float]:
    """The tightening nodes' displacements, in the order of the bolts (the last increment printed)."""
    out: Dict[int, float] = {}
    lines = text.splitlines()
    for k, line in enumerate(lines):
        found = re.search(r"displacements .* set NBOLT(\d+)\b", line, re.IGNORECASE)
        if found:
            for nxt in lines[k + 1:k + 4]:
                vals = nxt.split()
                if len(vals) >= 2:
                    out[int(found.group(1))] = float(vals[1])
                    break
    return [out[k] for k in sorted(out)]


def joined(frd: Fields, bolts: Sequence[Bolt]) -> Fields:
    """The fields with the internal forces of a cut's two sides added up, as at any other node of the part: for the
    balance of the whole model, where a cut's nodes may lie on a face that is bonded further along."""
    if not bolts:
        return frd
    internal = dict(frd.get("FORC") or {})
    for bolt in bolts:
        for n, twin in (bolt.cut.twin if bolt.cut else {}).items():
            if n in internal and twin in internal:
                internal[n] = [a + b for a, b in zip(internal[n], internal[twin])]
    return dict(frd, FORC=internal)


def section(asm: fa.Assembly, bolt: Bolt, frd: Fields, forces: Dict[int, List[float]]) -> Dict[str, float]:
    """The bolt's force, shear (N) and bending moment (N mm) at the cut: the sum of what the thread's side puts on
    the head's side there, from the elements' internal forces."""
    assert bolt.cut is not None
    internal = frd.get("FORC") or {}
    nodes = asm.parts[bolt.part].mesh.nodes
    total = fa.constraint_force(bolt.cut.twin, internal, forces)
    centre = [bolt.origin[k] + bolt.cut.at * bolt.axis[k] for k in range(3)]
    moment = [0.0, 0.0, 0.0]
    for n in bolt.cut.twin:
        m = fem._cross(fem._sub(nodes[n], centre), fa.constraint_force([n], internal, forces))
        moment = [moment[k] + m[k] for k in range(3)]
    tension = fem._dot(total, bolt.axis)
    twist = fem._dot(moment, bolt.axis)
    return {"force": tension, "shear": fem.norm([total[k] - tension * bolt.axis[k] for k in range(3)]),
            "bending": fem.norm([moment[k] - twist * bolt.axis[k] for k in range(3)])}


def clamp_by_bolt(asm: fa.Assembly, conn: fa.Connection, frd: Fields, stats: Optional[Dict[str, Any]],
                  bolts: Sequence[Bolt]) -> Dict[int, float]:
    """How much of a contact's pressing force sits around each of ``bolts`` (by part index): the contact pressure
    integrated over the faces nearer to this bolt than to the others, scaled to the force CalculiX printed."""
    slave = asm.parts[conn.slave]
    total = pressing(asm, conn, stats)
    if len(bolts) == 1:
        return {bolts[0].part: total}
    values = frd.get("CONTACT") or {}
    wanted = set(conn.faces_of(conn.slave))
    shares = {b.part: 0.0 for b in bolts}
    nodes = slave.mesh.nodes
    for t, f in zip(slave.mesh.tris, slave.mesh.tri_face):
        if f not in wanted:
            continue
        pressure = sum(values[n][3] for n in t[3:6] if n in values and len(values[n]) > 3) / 3.0
        if pressure <= 0:
            continue
        area, _normal = fem.tri_area_normal(slave.mesh, t)
        middle = [sum(nodes[n][k] for n in t[:3]) / 3.0 for k in range(3)]
        shares[min(bolts, key=lambda b: b.off_axis(middle)).part] += pressure * area
    whole = sum(shares.values())
    return {i: total * v / whole if whole > 0 else 0.0 for i, v in shares.items()}


def pressed_area(asm: fa.Assembly, conn: fa.Connection, frd: Fields, bolts: Sequence[Bolt]) -> Tuple[float, float]:
    """(the area of a contact that is pressed together, that around the bolts): where the pressure is more than next
    to nothing. Plates part outside a bolt's pressure cone as soon as it is tightened, and the solver's own area
    counts the places there that barely touch, so what matters is what happens around the bolts."""
    slave = asm.parts[conn.slave]
    values = frd.get("CONTACT") or {}
    wanted = set(conn.faces_of(conn.slave))
    least = PRESSED_SHARE * min(b.preload / b.diameter ** 2 for b in bolts)
    nodes = slave.mesh.nodes
    everywhere = near = 0.0
    for t, f in zip(slave.mesh.tris, slave.mesh.tri_face):
        if f not in wanted:
            continue
        area, _normal = fem.tri_area_normal(slave.mesh, t)
        corners = [nodes[n] for n in t[:3]]
        for n in t[3:6]:  # a third of the triangle goes with the middle of each side
            if n in values and len(values[n]) > 3 and values[n][3] > least:
                everywhere += area / 3.0
                middle = [(nodes[n][k] + sum(c[k] for c in corners) / 3.0) / 2.0 for k in range(3)]
                if any(b.off_axis(middle) <= AROUND * b.diameter for b in bolts):
                    near += area / 3.0
    return everywhere, near


def pressing(asm: fa.Assembly, conn: fa.Connection, stats: Optional[Dict[str, Any]]) -> float:
    """The force that presses a contact's two sides together (N): along its normal where it is flat, else its size."""
    if not stats:
        return 0.0
    slave = asm.parts[conn.slave]
    normal = fa.flat_normal(slave.mesh, conn.faces_of(conn.slave))
    if normal is None:
        return fem.norm(stats["force"])
    return max(0.0, -fem._dot(stats["force"], normal))


def shearing(asm: fa.Assembly, conn: fa.Connection, stats: Optional[Dict[str, Any]]) -> float:
    normal = fa.flat_normal(asm.parts[conn.slave].mesh, conn.faces_of(conn.slave))
    if not stats or normal is None:
        return 0.0
    along = fem._dot(stats["force"], normal)
    return fem.norm([stats["force"][k] - along * normal[k] for k in range(3)])


# ----------------------------------------------------------------------
# results
# ----------------------------------------------------------------------

@dataclass
class State:
    """The model after one step."""

    frd: Fields
    printed: Dict[Tuple[str, str], Dict[str, Any]]
    forces: Dict[int, List[float]]  # the applied nodal loads

    def stats(self, conn: fa.Connection) -> Optional[Dict[str, Any]]:
        return self.printed.get(("S" + conn.name, "M" + conn.name))


def joint_rows(asm: fa.Assembly, bolts: Sequence[Bolt], connections: Sequence[fa.Connection], tight: State,
               work: State) -> List[Dict[str, Any]]:
    """Every contact between clamped parts: how hard it is pressed together before and after the working loads,
    whether it opens and whether it slips."""
    out: List[Dict[str, Any]] = []
    for conn in connections:
        if conn.kind != fa.CONTACT or any(b.part in (conn.a, conn.b) for b in bolts):
            continue
        around = [b for b in bolts if conn.a in b.stack and conn.b in b.stack]
        if not around or any(i in b.nuts for b in around for i in (conn.a, conn.b)):
            continue  # what happens under a nut is in the bolt's row
        before, after = pressing(asm, conn, tight.stats(conn)), pressing(asm, conn, work.stats(conn))
        area0, near0 = pressed_area(asm, conn, tight.frd, around)
        area1, near1 = pressed_area(asm, conn, work.frd, around)
        row: Dict[str, Any] = {"between": [asm.parts[conn.a].name, asm.parts[conn.b].name],
                               "bolts": [asm.parts[b.part].name for b in around], "friction": conn.friction,
                               "clamping_force_n": {"after_tightening": fem.sig(before), "under_load": fem.sig(after)},
                               "pressed_area_mm2": {"after_tightening": fem.sig(area0), "under_load": fem.sig(area1)}}
        if near0 > 0:
            row["closed_around_bolts_percent"] = fem.sig(100.0 * near1 / near0, 3)
        if before > 0:
            row["clamping_left_percent"] = fem.sig(100.0 * after / before, 3)
        row["opens"] = opening(before, after, near0, near1)
        shear = shearing(asm, conn, work.stats(conn))
        row["shear_force_n"] = fem.sig(shear)
        capacity = conn.friction * after
        if capacity > 0 and row["opens"] != "separated":
            row["friction_used_percent"] = fem.sig(100.0 * shear / capacity, 3)
            row["slips"] = shear >= SLIP_SHARE * capacity
        else:
            row["slips"] = None if row["opens"] != "separated" else True
        out.append(row)
    return out


def opening(before: float, after: float, area0: float, area1: float) -> str:
    """``no``, ``partly`` or ``separated``, from the clamping force and the area pressed around the bolts."""
    if after <= SEPARATED_SHARE * before:
        return "separated"
    return "partly" if area1 < OPENED_SHARE * area0 else "no"


def bolt_stress(bolt: Bolt, force: float, bending: float, torsion_share: float) -> Dict[str, float]:
    """Nominal stresses in the thread's stress section (the shank's when the size is not known)."""
    d = bolt.stress_diameter or bolt.diameter
    area = bolt.stress_area or math.pi / 4.0 * d * d
    axial = force / area
    bend = 32.0 * bending / (math.pi * d ** 3)
    twist = torsion_share * bolt.torsion_ratio * bolt.preload / area
    return {"axial": axial, "bending": bend, "torsion": twist,
            "equivalent": math.sqrt((abs(axial) + bend) ** 2 + 3.0 * twist * twist)}


def bolt_rows(asm: fa.Assembly, bolts: Sequence[Bolt], connections: Sequence[fa.Connection], tight: State, work: State,
              shifts: Sequence[float], loaded: bool) -> List[Dict[str, Any]]:
    """What an engineer asks of each bolt: its force and stress, its share of the working load, the clamping left
    and the pressure under its head."""
    names = [p.name for p in asm.parts]
    clamps: List[Tuple[fa.Connection, Dict[int, float], Dict[int, float]]] = []
    for conn in connections:
        around = [b for b in bolts if conn.a in b.stack and conn.b in b.stack]
        if conn.kind == fa.CONTACT and around and not any(b.part in (conn.a, conn.b) for b in bolts):
            clamps.append((conn, clamp_by_bolt(asm, conn, tight.frd, tight.stats(conn), around),
                           clamp_by_bolt(asm, conn, work.frd, work.stats(conn), around)))
    out: List[Dict[str, Any]] = []
    for k, bolt in enumerate(bolts):
        before, after = section(asm, bolt, tight.frd, tight.forces), section(asm, bolt, work.frd, work.forces)
        row: Dict[str, Any] = {"object": names[bolt.part]}
        if bolt.label != names[bolt.part]:
            row["label"] = bolt.label
        row["preload"] = bolt.source
        row["threaded_in"] = [names[i] for i in bolt.threaded_in]
        row["clamps"] = [names[i] for i in sorted(bolt.stack)]
        row["free_length_mm"] = fem.sig(bolt.free[1] - bolt.free[0])
        row["bolt_force_n"] = {"after_tightening": fem.sig(before["force"]), "under_load": fem.sig(after["force"])}
        rise = after["force"] - before["force"]
        through = [(c, one, two) for c, one, two in clamps if one.get(bolt.part, 0.0) >= THROUGH_SHARE * bolt.preload]
        through = [item for item in through if not {item[0].a, item[0].b} & bolt.nuts] or through
        if through:
            conn, one, two = min(through, key=lambda item: item[2][bolt.part] - item[1][bolt.part])
            had, left = one[bolt.part], two[bolt.part]
            row["clamping_force_n"] = {"between": [names[conn.a], names[conn.b]], "after_tightening": fem.sig(had),
                                       "under_load": fem.sig(left), "left_percent": fem.sig(100.0 * left / had, 3)}
            load = rise + had - left  # what pulls the parts apart at this bolt: the bolt takes some, the joint eases
            if loaded and abs(load) > 1e-3 * bolt.preload:
                row["working_load_n"] = fem.sig(load)
                row["bolt_takes_percent"] = fem.sig(100.0 * rise / load, 3)
        if loaded:
            row["shear_force_n"] = fem.sig(after["shear"])
            row["bending_moment_n_m"] = fem.sig(after["bending"] / 1000.0)
        s0 = bolt_stress(bolt, before["force"], before["bending"], 1.0)
        s1 = bolt_stress(bolt, after["force"], after["bending"], 0.5)
        stress: Dict[str, Any] = {"section_area_mm2": fem.sig(bolt.stress_area or math.pi / 4.0 * bolt.diameter ** 2),
                                  "after_tightening": {n: fem.sig(v) for n, v in s0.items() if v or n != "torsion"}}
        if loaded:
            stress["under_load"] = {n: fem.sig(v) for n, v in s1.items() if v or n != "torsion"}
        worst = max(s0["equivalent"], s1["equivalent"] if loaded else 0.0)
        limit = bolt.yield_strength or asm.parts[bolt.part].material.yield_strength_mpa
        if limit:
            stress["yield_strength_mpa"] = limit
            stress["safety_factor"] = fem.sig(limit / worst, 3) if worst > 0 else None
        row["stress_mpa"] = stress
        row["pressure"] = pressures(asm, bolt, connections, tight, work, clamps)
        if k < len(shifts) and shifts[k] > 0:
            row["preload_lost_per_um_n"] = fem.sig(bolt.preload / shifts[k] / 1000.0, 3)
        if bolt.notes:
            row["notes"] = list(bolt.notes)
        out.append(row)
    return out


def pressures(asm: fa.Assembly, bolt: Bolt, connections: Sequence[fa.Connection], tight: State, work: State,
              clamps: Sequence[Tuple[fa.Connection, Dict[int, float], Dict[int, float]]]) -> List[Dict[str, Any]]:
    """The pressure under the head and under the nut: the force over the touching area, and the highest value."""
    out: List[Dict[str, Any]] = []

    def add(conn: fa.Connection, under: int, before: float, after: float) -> None:
        other = conn.b if conn.a == under else conn.a
        if not conn.area or before <= 0.0:
            return
        nodes = set(asm.parts[conn.slave].mesh.face_nodes(conn.faces_of(conn.slave)))
        peak = max((v[3] for state in (tight, work) for n, v in (state.frd.get("CONTACT") or {}).items()
                    if n in nodes and len(v) > 3), default=0.0)
        area = conn.area * (bolt.seat if under == bolt.part else 1.0)
        top = max(before, after) / area
        row: Dict[str, Any] = {"under": "head" if under == bolt.part else asm.parts[under].name,
                               "on": asm.parts[other].name, "area_mm2": fem.sig(area),
                               "mean_mpa": {"after_tightening": fem.sig(before / area),
                                            "under_load": fem.sig(after / area)},
                               "peak_mpa": fem.sig(peak)}
        limit = asm.parts[other].material.yield_strength_mpa
        if limit:
            row["yield_strength_mpa"] = limit
            row["above_yield"] = top > limit
        out.append(row)

    for conn in connections:
        if conn.kind == fa.CONTACT and bolt.part in (conn.a, conn.b) and conn.role == "head":
            add(conn, bolt.part, pressing(asm, conn, tight.stats(conn)), pressing(asm, conn, work.stats(conn)))
    for conn, one, two in clamps:
        nut = conn.a if conn.a in bolt.nuts else conn.b if conn.b in bolt.nuts else None
        if nut is not None and one.get(bolt.part):
            add(conn, nut, one[bolt.part], two[bolt.part])
    return out


def rate_parts(asm: fa.Assembly, bolts: Sequence[Bolt], summaries: Sequence[Dict[str, Any]],
               rows: Sequence[Dict[str, Any]]) -> List[int]:
    """Safety factors that mean something in a bolted joint. A tightened bolt presses its head's sharp edge into the
    part, and its bonded thread pulls at one edge: the peaks there have no limit in theory and are above yield in
    sound joints. So a bolt is rated by its nominal stress, as VDI 2230 does, and a clamped part by its stress
    away from the joints; the pressure under the head is rated on its own. Returns the parts rated so."""
    done: List[int] = []
    own = {b.part: row for b, row in zip(bolts, rows)}
    stacked = {i for b in bolts for i in b.stack}
    for i, summary in enumerate(summaries):
        safety = summary.get("safety") or {}
        if i in own:
            stress = own[i]["stress_mpa"]
            if stress.get("safety_factor") is not None:
                summary["safety"] = {"yield_strength_mpa": stress["yield_strength_mpa"],
                                     "safety_factor": stress["safety_factor"],
                                     "rated_on": "the nominal stress in the bolt's section (bolts)"}
                done.append(i)
        elif i in stacked and safety.get("yield_strength_mpa") and summary["stress"].get("at_connection"):
            away = (summary["stress"].get("away_from_connections") or {}).get("max_von_mises_mpa")
            if away:
                summary["safety"] = {"yield_strength_mpa": safety["yield_strength_mpa"],
                                     "safety_factor": fem.sig(safety["yield_strength_mpa"] / away, 3),
                                     "rated_on": "the stress away from the joints (away_from_connections)"}
                done.append(i)
    return done


def peak_note(asm: fa.Assembly, summaries: Sequence[Dict[str, Any]], rated: Sequence[int]) -> Optional[str]:
    """In place of each such part's warnings about the peak itself."""
    above = ["%s %g MPa" % (asm.parts[i].label, summaries[i]["stress"]["max_von_mises_mpa"]) for i in rated
             if summaries[i]["stress"]["max_von_mises_mpa"] > summaries[i]["safety"]["yield_strength_mpa"]]
    if not above:
        return None
    return ("local peaks above yield where a head, a nut or a bonded thread bears with a sharp edge (%s): they have no limit "
            "in theory and depend on the mesh, so these parts are rated as rated_on says; a real joint settles there a little"
            % ", ".join(above))


def findings(asm: fa.Assembly, bolts: Sequence[Bolt], rows: Sequence[Dict[str, Any]], joints: Sequence[Dict[str, Any]],
             loaded: bool) -> List[str]:
    """What is wrong with the joint, in sentences."""
    labels = {p.name: p.label for p in asm.parts}
    out: List[str] = []
    for j in joints:
        pair = " and ".join(labels[n] for n in j["between"])
        if j["opens"] == "separated":
            out.append("The joint between %s SEPARATES under the working load: no clamping force is left, and the bolts "
                       "carry all of it. More preload, more or larger bolts, or a load nearer the bolts" % pair)
        elif j["opens"] == "partly":
            out.append("The joint between %s OPENS IN PART: a gap reaches the bolts, and only %g %% of the area pressed "
                       "together around them stays closed (%g %% of the clamping force is left)" % (
                           pair, j["closed_around_bolts_percent"], j.get("clamping_left_percent", 0.0)))
        if j["slips"] and j["opens"] != "separated":
            out.append("The joint between %s SLIPS: it has to carry %g N sideways, and friction %g on %g N of clamping "
                       "holds no more. The bolts now carry shear and bend. More preload, more friction or dowel pins"
                       % (pair, j["shear_force_n"], j["friction"], j["clamping_force_n"]["under_load"]))
    for bolt, row in zip(bolts, rows):
        stress = row["stress_mpa"]
        factor = stress.get("safety_factor")
        if factor is not None and factor < 1.0:
            out.append("%s: its stress (%g MPa with bending) is above its yield strength, %g MPa" % (
                bolt.label, max(stress[s]["equivalent"] for s in ("after_tightening", "under_load") if s in stress),
                stress["yield_strength_mpa"]))
        for p in row["pressure"]:
            if p.get("above_yield"):
                out.append("%s: the mean pressure under the %s (%g MPa) is above the yield strength of %s (%g MPa): it may "
                           "press in and lose preload. Compare the limiting surface pressure of its material (VDI 2230 table "
                           "A9, usually above yield), or use a washer" % (
                               bolt.label, "head" if p["under"] == "head" else "nut (%s)" % labels[p["under"]],
                               max(p["mean_mpa"].values()), labels[p["on"]], p["yield_strength_mpa"]))
    return out


def summary_text(bolts: Sequence[Bolt], rows: Sequence[Dict[str, Any]], joints: Sequence[Dict[str, Any]],
                 loaded: bool) -> str:
    """The bolts in a sentence or two."""
    top = max(range(len(rows)), key=lambda k: rows[k]["bolt_force_n"]["under_load"])
    f = rows[top]["bolt_force_n"]
    if not loaded:
        text = " %d bolt%s tightened (to %g N at most), no working loads." % (
            len(rows), "" if len(rows) == 1 else "s", f["after_tightening"])
    else:
        text = " Bolts: the highest force is in %s, %g N tightened and %g N under load" % (
            bolts[top].label, f["after_tightening"], f["under_load"])
        left = [(r["clamping_force_n"]["left_percent"], k) for k, r in enumerate(rows) if "clamping_force_n" in r]
        if left:
            text += "; at least %g %% of the clamping force is left (%s)" % (min(left)[0], bolts[min(left)[1]].label)
        bad = [word for word, hit in (("SEPARATES", any(j["opens"] == "separated" for j in joints)),
                                      ("OPENS IN PART", any(j["opens"] == "partly" for j in joints)),
                                      ("SLIPS", any(j["slips"] and j["opens"] != "separated" for j in joints))) if hit]
        text += "; the joint %s." % (" and ".join(bad) if bad else "stays closed and does not slip"
                                     if joints and all(j["slips"] is not None for j in joints) else "stays closed")
    return text


IDEAL_BOLTS = (
    "bolts are idealised: a plain shank as drawn (stiffer than a threaded one, so the bolt's share of the load comes "
    "out high), a thread bonded over its length, no torsion from tightening in the model (the nominal stress adds it "
    "where the size and friction are known), all bolts tightened at once, no settling (preload_lost_per_um_n says what a "
    "micrometre of it costs) and no bearing of the shank in its hole when the joint slips")
