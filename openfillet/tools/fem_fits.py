"""Press fits (interference fits) in the stress analysis of several parts, without FreeCAD.

``analyze_assembly_stress`` takes ``press_fits``: pairs of a shaft and a hub with an interference. The parts are
drawn at one diameter; the interference is given, not measured from the drawing (a few hundredths of a millimetre
are less than what the meshes of two round faces differ by, which is why it is not left to contact either).

Every node tied across the fit gets a twin. The twin is bonded to the other part's surface, and the node moves as
its twin plus half the interference along the radius: ``node = twin + q x n``, with ``q`` the displacement of a
*fitting node* (:func:`equations`). So the hub is pushed out and the shaft in until their stresses balance, as in
Lame's thick cylinders, in a step of its own before the working loads. The surfaces stay bonded: whether friction
would have held them (:func:`fit_rows`) is worked out from the forces through the fit.

Units: mm, N, MPa.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from . import fem
from . import fem_assembly as fa
from .fem import Vec
from .registry import ToolError, array, num, object_schema

FRICTION = 0.12  # steel on steel, as the press_fit calculation
MAX_INTERFERENCE = 0.01  # of the diameter: more is a slip of the unit (the largest ISO fits have 0.004)
ELEMENTS_ACROSS = {"coarse": 4.0, "medium": 6.0, "fine": 10.0}  # elements are at most the fit's diameter over this
SECTORS = 8  # the fit's surface is looked at in this many sectors ...
HALVES = 2  # ... and this many lengths, to find where the pressure is lowest
INNER = 0.25  # stresses at the fit are read this share of its length away from its ends, where they have no limit
COAXIAL = math.cos(math.radians(0.5))


@dataclass
class Fit:
    """One press fit; ``inner`` and ``outer`` are parts. ``span`` is where the fit begins and ends along ``axis``
    from ``origin``."""

    inner: int
    outer: int
    origin: Vec
    axis: Vec
    diameter: float
    span: Tuple[float, float]
    interference: float  # on the diameter
    friction: float
    connection: fa.Connection
    notes: List[str] = field(default_factory=list)
    node: int = 0
    twin: Dict[int, int] = field(default_factory=dict)
    held: Dict[int, Set[int]] = field(default_factory=dict)  # directions in which a support holds a tied node

    @property
    def length(self) -> float:
        return self.span[1] - self.span[0]

    def along(self, p: Sequence[float]) -> float:
        return fem._dot(fem._sub(p, self.origin), self.axis)

    def radial(self, p: Sequence[float]) -> List[float]:
        """The unit vector from the axis to a point."""
        s = self.along(p)
        r = [p[k] - self.origin[k] - s * self.axis[k] for k in range(3)]
        size = fem.norm(r)
        return [c / size for c in r]

    def element_size(self, fineness: str) -> float:
        return self.diameter / ELEMENTS_ACROSS[fineness]


# ----------------------------------------------------------------------
# reading the argument
# ----------------------------------------------------------------------

def schema(pair: Dict[str, Any]) -> Any:
    return array(object_schema({
        "between": pair,
        "interference": num("Interference on the diameter in mm, e.g. 0.03 (shaft minus bore), whatever is drawn.",
                            minimum=0),
        "friction": num("Friction in the fit (default %g)." % FRICTION, minimum=0),
    }, required=["between", "interference"]),
        "Static: round press or shrink fits. Gives their pressure and whether friction holds the loads.")


def join(items: Sequence[Any], a: Dict[str, Any], touching: Dict[Tuple[int, int], List[Tuple[int, int, float]]],
         connections: Sequence[fa.Connection], pair: Any, bolts: Set[int]) -> List[Fit]:
    """The press fits. Their connections, bonded so far, are narrowed to the round faces they press together."""
    from .fem_bolts_tools import cylinders, extent

    out: List[Fit] = []
    for k, entry in enumerate(a.get("press_fits") or [], 1):
        where = "press_fits[%d]" % k
        i, j = pair(items, entry, where)
        names = "%s and %s" % (items[i].label, items[j].label)
        key = (min(i, j), max(i, j))
        if i in bolts or j in bolts:
            raise ToolError("%s: one of %s is a bolt to tighten" % (where, names))
        for option in ("contacts", "free", "bonded"):
            if any(set(pair(items, e, option)) == {i, j} for e in a.get(option) or []):
                raise ToolError("%s: %s are also listed in %s" % (where, names, option))
        if any({f.inner, f.outer} == {i, j} for f in out):
            raise ToolError("%s: %s are listed twice" % (where, names))
        conn = next((c for c in connections if {c.a, c.b} == {i, j}), None)
        if conn is None:
            raise ToolError("%s: %s do not touch. Draw shaft and bore at the same diameter (the interference is given, not "
                            "drawn) and put them together" % (where, names))
        round_a = {c["face"]: c for c in cylinders(items[conn.a].shape)}
        round_b = {c["face"]: c for c in cylinders(items[conn.b].shape)}
        pressed = [(fi, fj, area) for fi, fj, area in touching.get(key, []) if fi in round_a and fj in round_b
                   and round_a[fi]["outer"] != round_b[fj]["outer"]]
        if not pressed:
            raise ToolError("%s: %s have no cylindrical shaft and bore in common. Only round press fits are represented "
                            "(no tapers, no flat or splined fits)" % (where, names))
        first = round_a[pressed[0][0]]
        origin, axis, radius = first["centre"], first["axis"], first["radius"]
        for fi, _fj, _area in pressed:
            c = round_a[fi]
            r = fem._sub(c["centre"], origin)
            s = fem._dot(r, axis)
            off = fem.norm([r[m] - s * axis[m] for m in range(3)])
            if abs(c["radius"] - radius) > 1e-3 * radius + 1e-6 or abs(fem._dot(c["axis"], axis)) < COAXIAL \
                    or off > 1e-3 * radius + 1e-6:
                raise ToolError("%s: %s touch on several cylinders of different size or axis; a press fit has one"
                                % (where, names))
        inner, outer = (conn.a, conn.b) if first["outer"] else (conn.b, conn.a)
        interference = float(entry["interference"])
        if not 0 < interference <= MAX_INTERFERENCE * 2.0 * radius:
            raise ToolError("%s: an interference of %g mm on a diameter of %g mm is not a press fit (more than 0, and at most "
                            "%g mm). It is in mm, on the diameter" % (where, interference, 2.0 * radius,
                                                                      MAX_INTERFERENCE * 2.0 * radius))
        spans = [[extent(faces[f]["shape"], origin, axis) for f in {p[side] for p in pressed}]
                 for side, faces in ((0, round_a), (1, round_b))]
        span = (max(min(s for s, _e in one) for one in spans), min(max(e for _s, e in one) for one in spans))
        fit = Fit(inner, outer, origin, axis, 2.0 * radius, span, interference,
                  FRICTION if entry.get("friction") is None else float(entry["friction"]), conn)
        others = {(fi, fj) for fi, fj, _area in touching.get(key, [])} - {(fi, fj) for fi, fj, _area in pressed}
        if others:
            fit.notes.append("the parts also touch outside the fit (a shoulder or a key): nothing is carried there in the "
                             "analysis, the fit takes it all")
        conn.faces_a, conn.faces_b = sorted({p[0] for p in pressed}), sorted({p[1] for p in pressed})
        conn.area = sum(p[2] for p in pressed)
        conn.role = "press"
        out.append(fit)
    return out


# ----------------------------------------------------------------------
# the deck
# ----------------------------------------------------------------------

def add_twins(asm: fa.Assembly, fits: Sequence[Fit], following: int, held: Dict[int, Set[int]]) -> int:
    """Give every tied node of the fits its twin, numbered from ``following``; returns the next free number."""
    for fit in fits:
        if not fit.connection.nodes:
            raise ToolError("the press fit of %s and %s is held by a support all over: leave its faces free"
                            % (asm.parts[fit.inner].label, asm.parts[fit.outer].label))
        fit.node = following
        fit.twin = {n: following + 1 + k for k, n in enumerate(sorted(fit.connection.nodes))}
        fit.held = {n: held[n] for n in fit.twin if n in held}
        following += 1 + len(fit.twin)
    return following


def tied_nodes(conn: fa.Connection, fits: Sequence[Fit]) -> List[int]:
    """The nodes that a bonded connection ties to its master: the twins in a press fit."""
    for fit in fits:
        if fit.connection is conn:
            return [fit.twin[n] for n in conn.nodes]
    return conn.nodes


def deck_nodes(asm: fa.Assembly, fits: Sequence[Fit]) -> List[str]:
    out: List[str] = []
    for k, fit in enumerate(fits, 1):
        nodes = asm.parts[fit.connection.slave].mesh.nodes
        out.append("*NODE, NSET=Nfittwin%d" % k)
        out += ["%d,%s,%s,%s" % ((twin,) + tuple(fem._fmt(c) for c in nodes[n])) for n, twin in fit.twin.items()]
        out += ["*NODE, NSET=Nfit%d" % k, "%d,%s,%s,%s" % ((fit.node,) + tuple(fem._fmt(c) for c in fit.origin))]
    return out


def node_sets(fits: Sequence[Fit]) -> List[str]:
    return [name % k for k in range(1, len(fits) + 1) for name in ("Nfittwin%d", "Nfit%d")]


def equations(asm: fa.Assembly, fits: Sequence[Fit]) -> List[str]:
    """node = twin + q x n for a node of the hub, twin - q x n for one of the shaft."""
    out: List[str] = []
    for fit in fits:
        slave = fit.connection.slave
        nodes = asm.parts[slave].mesh.nodes
        side = 1.0 if slave == fit.outer else -1.0
        for n, twin in fit.twin.items():
            radial = fit.radial(nodes[n])
            for k in range(3):
                if k + 1 in fit.held.get(n, ()):  # the support decides, as for any bonded node
                    continue
                terms = "%d,%d,1.,%d,%d,-1." % (n, k + 1, twin, k + 1)
                if abs(radial[k]) > 1e-9:
                    out += ["3", "%s,%d,1,%s" % (terms, fit.node, fem._fmt(-side * radial[k]))]
                else:
                    out += ["2", terms]
    return ["*EQUATION"] + out if out else out


def pushes(fits: Sequence[Fit]) -> List[str]:
    """The lines under ``*BOUNDARY`` that press the fits together."""
    return ["Nfit%d,1,1,%s" % (k, fem._fmt(fit.interference / 2.0)) for k, fit in enumerate(fits, 1)]


# ----------------------------------------------------------------------
# results
# ----------------------------------------------------------------------

def through(asm: fa.Assembly, fit: Fit, frd: Dict[str, Dict[int, List[float]]], forces: Dict[int, List[float]],
            held: Dict[int, Set[int]]) -> Dict[str, float]:
    """What passes through the fit: the mean and the lowest pressure (MPa), the force pressing on it all round, the
    axial and the sideways force (N) and the torque (N mm) from the elements' internal forces at its nodes."""
    conn = fit.connection
    mesh = asm.parts[conn.slave].mesh
    internal = frd.get("FORC") or {}
    share: Dict[int, float] = {}  # the surface that goes with each node: a constant pressure loads only the mid-side ones
    wanted = set(conn.faces_of(conn.slave))
    for t, f in zip(mesh.tris, mesh.tri_face):
        if f in wanted:
            for n in t[3:6]:
                share[n] = share.get(n, 0.0) + fem.tri_area_normal(mesh, t)[0] / 3.0
    side = 1.0 if conn.slave == fit.outer else -1.0  # pressure pushes the hub's nodes out and the shaft's in
    some = fit.radial(mesh.nodes[conn.nodes[0]])
    other = fem._cross(fit.axis, some)
    middle = (fit.span[0] + fit.span[1]) / 2.0
    patches: Dict[Tuple[int, int], List[float]] = {}
    press, torque, total = 0.0, 0.0, [0.0, 0.0, 0.0]
    for n in conn.nodes:
        p = mesh.nodes[n]
        f = fa.constraint_force([n], internal, forces, held)
        radial = fit.radial(p)
        normal = side * fem._dot(f, radial)
        press += normal
        torque += fem._dot(fem._cross([c * fit.diameter / 2.0 for c in radial], f), fit.axis)
        total = [total[k] + f[k] for k in range(3)]
        angle = math.atan2(fem._dot(radial, other), fem._dot(radial, some)) % (2.0 * math.pi)
        patch = patches.setdefault((int(angle / (2.0 * math.pi) * SECTORS) % SECTORS, int(fit.along(p) > middle)),
                                   [0.0, 0.0])
        patch[0] += normal
        patch[1] += share.get(n, 0.0)
    axial = fem._dot(total, fit.axis)
    usual = conn.area / (SECTORS * HALVES) if conn.area else 0.0
    local = [f / area for f, area in patches.values() if area > 0.3 * usual]
    mean = press / conn.area if conn.area else 0.0
    return {"press": press, "mean": mean, "lowest": min(local) if local else mean, "axial": axial,
            "torque": torque, "sideways": fem.norm([total[k] - axial * fit.axis[k] for k in range(3)])}


def stress_at(asm: fa.Assembly, fit: Fit, part: int, frd: Dict[str, Dict[int, List[float]]]) -> Optional[float]:
    """The highest von Mises stress of a part on the fit's surface, away from the fit's ends."""
    mesh = asm.parts[part].mesh
    stress = frd.get("STRESS") or {}
    low, high = fit.span[0] + INNER * fit.length, fit.span[1] - INNER * fit.length
    values = [fem.von_mises(stress[n]) for n in mesh.face_nodes(fit.connection.faces_of(part))
              if n in stress and low <= fit.along(mesh.nodes[n]) <= high]
    return max(values) if values else None


def fit_rows(asm: fa.Assembly, fits: Sequence[Fit], before: Dict[str, Dict[int, List[float]]],
             after: Dict[str, Dict[int, List[float]]], forces: Dict[int, List[float]], held: Dict[int, Set[int]],
             loaded: bool) -> List[Dict[str, Any]]:
    """What an engineer asks of a press fit: its pressure before and after the working loads, what it carries, and
    whether friction holds that."""
    out: List[Dict[str, Any]] = []
    for fit in fits:
        one = through(asm, fit, before, {}, held)
        two = dict(through(asm, fit, after, forces, held)) if loaded else one
        if loaded:  # what the loads add: pressing alone leaves some shear behind (the parts' ends are not alike)
            two.update(axial=two["axial"] - one["axial"], torque=two["torque"] - one["torque"])
        row: Dict[str, Any] = {
            "between": [asm.parts[fit.inner].name, asm.parts[fit.outer].name], "interference_mm": fit.interference,
            "diameter_mm": fem.sig(fit.diameter), "length_mm": fem.sig(fit.length), "friction": fit.friction,
            "pressure_mpa": {"after_fitting": fem.sig(one["mean"])}}
        if loaded:
            row["pressure_mpa"].update(under_load=fem.sig(two["mean"]), lowest_under_load=fem.sig(two["lowest"]))
            row["pressure_left_percent"] = fem.sig(100.0 * two["mean"] / one["mean"], 3) if one["mean"] > 0 else None
            row["axial_force_n"] = fem.sig(abs(two["axial"]))
            row["torque_n_m"] = fem.sig(abs(two["torque"]) / 1000.0)
            row["sideways_force_n"] = fem.sig(two["sideways"])
        capacity = fit.friction * max(0.0, two["press"])
        row["friction_holds"] = {"axial_force_n": fem.sig(capacity),
                                 "torque_n_m": fem.sig(capacity * fit.diameter / 2000.0)}
        if loaded:
            carried = math.hypot(two["axial"], 2.0 * two["torque"] / fit.diameter)
            row["friction_used_percent"] = fem.sig(100.0 * carried / capacity, 3) if capacity > 0 else None
            row["slips"] = carried > capacity
            row["opens"] = two["lowest"] < 0.0
        row["von_mises_at_fit_mpa"] = {
            asm.parts[i].name: fem.sig(max(v for v in (stress_at(asm, fit, i, before), stress_at(asm, fit, i, after))
                                           if v is not None))
            for i in (fit.inner, fit.outer) if stress_at(asm, fit, i, before) is not None}
        if fit.notes:
            row["notes"] = list(fit.notes)
        out.append(row)
    return out


def findings(asm: fa.Assembly, fits: Sequence[Fit], rows: Sequence[Dict[str, Any]]) -> List[str]:
    out: List[str] = []
    for fit, row in zip(fits, rows):
        pair = "%s and %s" % (asm.parts[fit.inner].label, asm.parts[fit.outer].label)
        if row.get("slips"):
            out.append("The press fit of %s SLIPS: it has to carry %g N along the shaft and %g N*m of torque, and friction %g "
                       "holds %g N or %g N*m. More interference, a longer fit or a key" % (
                           pair, row["axial_force_n"], row["torque_n_m"], fit.friction,
                           row["friction_holds"]["axial_force_n"], row["friction_holds"]["torque_n_m"]))
        if row.get("opens"):
            out.append("The press fit of %s OPENS on one side: the bond pulls there (%g MPa) where the real parts would part, so "
                       "the stresses are only approximate. More interference or a longer fit"
                       % (pair, row["pressure_mpa"]["lowest_under_load"]))
    return out


def summary_text(asm: fa.Assembly, fits: Sequence[Fit], rows: Sequence[Dict[str, Any]], loaded: bool) -> str:
    parts = []
    for fit, row in zip(fits, rows):
        text = "%s in %s %g MPa" % (asm.parts[fit.inner].label, asm.parts[fit.outer].label, row["pressure_mpa"]["after_fitting"])
        if loaded:
            text += ", %g MPa under load, %s" % (
                row["pressure_mpa"]["under_load"], "SLIPS" if row["slips"] else "%g %% of its friction used"
                % row["friction_used_percent"])
        parts.append(text)
    return " Press fit pressure: %s." % "; ".join(parts)


def explained(asm: fa.Assembly, fits: Sequence[Fit], warnings: Sequence[str]) -> List[str]:
    """The warnings without those that call a peak at the fit a matter of the mesh: a hub is stressed most there."""
    pairs = [(asm.parts[a].label, asm.parts[b].label) for f in fits for a, b in ((f.inner, f.outer), (f.outer, f.inner))]
    return [w for w in warnings if not any(w.startswith("%s: the highest stress is where it meets %s." % p) for p in pairs)]


IDEAL_FITS = (
    "press fits are idealised: round faces bonded after pressing, so they neither slide nor part (slips and opens say when "
    "they would) and the pressure comes out a little high (up to 10 % in steel: sliding would even out the lengths), elastic "
    "parts, and the whole interference effective (roughness takes up to 0.8 x the sum of both Rz of it: "
    "press_fit works that out). The highest stress of a hub is at its bore and is real; only at the ends of the fit does "
    "it depend on the mesh, which von_mises_at_fit_mpa leaves out")
