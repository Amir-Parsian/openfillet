"""Inertia relief for analyze_stress: the stress in a part that is free to move.

A part of a machine in motion (a connecting rod, a robot link, a thrown or flying part) is not held
anywhere: the forces on it do not cancel, and what balances them is the part's own inertia. With
``inertia_relief`` the analysis needs no supports. It finds the acceleration the loads give the part as
a rigid body,

    a_c = F / m                      (centre of mass; F: the sum of all loads)
    alpha = I^-1 M                   (M: their moment about the centre of mass, I: the inertia tensor)

and adds the inertial body force ``-rho (a_c + alpha x (r - c))`` to the loads, after which they are in
balance. With a ``rotation`` the part also spins at ``omega`` about its centre of mass: the centrifugal
forces ``-rho omega x (omega x (r - c))`` are among the loads (:func:`spin_loads`), and their moment
``-omega x (I omega)`` is in ``M``, so ``alpha`` follows Euler's equation ``I alpha = M - omega x (I omega)``.
The six rigid-body movements that remain are stopped at three nodes in six directions (a
"3-2-1" restraint, statically determinate), which adds no stress: the forces at those nodes come out
as zero, and that is checked.

The mass, the centre of mass and the inertia come from the mesh, through the consistent mass matrix of
the 10-node tetrahedron (straight edges): with ``N`` the shape functions and ``V`` the volume,
``M_ij = rho * integral(N_i N_j) = rho V / 420 * m_ij`` where ``m`` (:func:`tet_mass_matrix`) is

    corner, the same corner 6        corner, another corner 1
    corner, a mid-side node next to it -4, one across from it -6
    mid-side, the same 32            mid-sides that share a corner 16, opposite ones 8

Each row adds up to -21 (corners) or 84 (mid-side nodes): the -1/20 and 1/5 of the element's weight
that :func:`fem.body_loads` gives its nodes. The nodal loads of a body force that is linear in position
(``alpha x r``) are exact with this matrix, so the balanced load set has no resultant force and no
resultant moment to rounding.

Units as in :mod:`fem`: mm, N, tonne (so mm/s^2 and rad/s^2). Nothing here imports FreeCAD.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence, Tuple

from . import fem
from .fem_more import solve3
from .registry import ToolError

Vec = Tuple[float, float, float]

OPPOSITE_EDGE = (5, 3, 4, 1, 2, 0)  # of fem._TET_EDGES: the edge that shares no corner with it
REACTION_TOLERANCE = 1e-3  # restraint force over the size of the loads above which the result is refused


def tet_mass_matrix() -> List[List[int]]:
    """The consistent mass matrix of a straight-edged 10-node tetrahedron, times 420 / (density x volume).
    Rows and columns in CalculiX node order (4 corners, then the mid-side nodes of fem._TET_EDGES)."""
    m = [[0] * 10 for _ in range(10)]
    for i in range(4):
        for j in range(4):
            m[i][j] = 6 if i == j else 1
    for e, (a, b) in enumerate(fem._TET_EDGES):
        for c in range(4):
            m[c][4 + e] = m[4 + e][c] = -4 if c in (a, b) else -6
        for f in range(6):
            m[4 + e][4 + f] = 32 if e == f else (8 if OPPOSITE_EDGE[e] == f else 16)
    return m


@dataclass
class RigidBody:
    """A meshed part as a rigid body. ``weight`` is each node's share of the mass (the row sums of the
    mass matrix, t) and ``moment`` its share of the first moment about the centre of mass
    (``sum_j M_ij (x_j - c)``, t mm): the nodal loads of a unit acceleration and of a unit rotation."""

    mass_t: float
    centre: Vec
    weight: Dict[int, float]
    moment: Dict[int, Vec]
    inertia: List[List[float]]  # about the centre of mass, t mm^2


def rigid_body(mesh: fem.Mesh, density_kg_m3: float) -> RigidBody:
    """Mass, centre of mass and inertia tensor of the mesh, with the nodal shares the loads are made from."""
    rho = density_kg_m3 * fem.KG_M3_TO_T_MM3
    if not rho > 0:
        raise ToolError("inertia relief needs the material's density: assign a material with set_material or "
                        "pass material")
    weight: Dict[int, float] = {}
    first: Dict[int, List[float]] = {}
    p = mesh.nodes
    edges = fem._TET_EDGES
    for t in mesh.tets:
        k = rho * fem.tet_volume(mesh, t) / 420.0
        x = [p[n] for n in t]
        corners = [x[0][i] + x[1][i] + x[2][i] + x[3][i] for i in range(3)]
        mids = [x[4][i] + x[5][i] + x[6][i] + x[7][i] + x[8][i] + x[9][i] for i in range(3)]
        beside = [[0.0, 0.0, 0.0] for _ in range(4)]  # the sum of the mid-side nodes next to each corner
        for e, (a, b) in enumerate(edges):
            xm = x[4 + e]
            for i in range(3):
                beside[a][i] += xm[i]
                beside[b][i] += xm[i]
        for c in range(4):  # row c of the mass matrix times the positions
            acc = first.setdefault(t[c], [0.0, 0.0, 0.0])
            for i in range(3):
                acc[i] += k * (5.0 * x[c][i] + corners[i] + 2.0 * beside[c][i] - 6.0 * mids[i])
            weight[t[c]] = weight.get(t[c], 0.0) - 21.0 * k
        for e, (a, b) in enumerate(edges):
            n = t[4 + e]
            xm, xo = x[4 + e], x[4 + OPPOSITE_EDGE[e]]
            acc = first.setdefault(n, [0.0, 0.0, 0.0])
            for i in range(3):
                acc[i] += k * (2.0 * (x[a][i] + x[b][i]) - 6.0 * corners[i] + 16.0 * xm[i] + 16.0 * mids[i]
                               - 8.0 * xo[i])
            weight[n] = weight.get(n, 0.0) + 84.0 * k
    mass = sum(weight.values())
    if not mass > 0:
        raise ToolError("the mesh has no volume, so no mass for inertia relief")
    centre = (sum(s[0] for s in first.values()) / mass, sum(s[1] for s in first.values()) / mass,
              sum(s[2] for s in first.values()) / mass)
    moment = {n: (s[0] - weight[n] * centre[0], s[1] - weight[n] * centre[1], s[2] - weight[n] * centre[2])
              for n, s in first.items()}
    inertia = [[0.0, 0.0, 0.0] for _ in range(3)]
    for n, s in moment.items():
        r = fem._sub(p[n], centre)
        rs = fem._dot(r, s)
        for i in range(3):
            for j in range(3):
                inertia[i][j] += (rs if i == j else 0.0) - s[i] * r[j]
    return RigidBody(mass, centre, weight, moment, inertia)


def resultant(mesh: fem.Mesh, forces: Dict[int, List[float]],
              about: Sequence[float]) -> Tuple[List[float], List[float]]:
    """The sum of nodal forces (N) and their moment about a point (N mm)."""
    total, moment = [0.0, 0.0, 0.0], [0.0, 0.0, 0.0]
    for n, f in forces.items():
        m = fem._cross(fem._sub(mesh.nodes[n], about), f)
        for i in range(3):
            total[i] += f[i]
            moment[i] += m[i]
    return total, moment


def spin_loads(body: RigidBody, rpm: float, axis: Sequence[float],
               forces: Optional[Dict[int, List[float]]] = None) -> Dict[int, List[float]]:
    """The centrifugal load of the part spinning at ``rpm`` about the axis through its centre of mass, added
    to ``forces``: density x omega^2 x the distance from the axis, outwards. The field is linear in position,
    so its nodal loads are exact with the mass matrix: they have no resultant force, and their moment is
    zero unless the part is out of balance about the axis (``-omega x I omega``)."""
    forces = {} if forces is None else forces
    ax = fem._unit(axis, "the rotation axis")
    omega2 = (rpm * 2.0 * math.pi / 60.0) ** 2
    for n, s in body.moment.items():
        along = fem._dot(s, ax)
        f = forces.setdefault(n, [0.0, 0.0, 0.0])
        for i in range(3):
            f[i] += omega2 * (s[i] - along * ax[i])
    return forces


def _rotation(body: RigidBody, moment: Sequence[float]) -> Vec:
    try:
        return solve3(body.inertia, moment)
    except ToolError:
        raise ToolError("the part has no moment of inertia about some axis (a degenerate mesh); inertia relief "
                        "needs a solid part")


def balance(mesh: fem.Mesh, body: RigidBody,
            forces: Dict[int, List[float]]) -> Tuple[Dict[int, List[float]], Dict[str, List[float]]]:
    """The loads with the inertia forces of the acceleration they cause added: a set in balance.

    Returns (nodal forces, {"force": the loads' sum in N, "moment": their moment about the centre of mass
    in N mm, "acceleration": of the centre of mass in mm/s^2, "angular": in rad/s^2, "residual_force",
    "residual_moment": what is left of force and moment after balancing})."""
    total, moment = resultant(mesh, forces, body.centre)
    acc = [c / body.mass_t for c in total]
    alpha = _rotation(body, moment)
    out = {n: list(f[:3]) for n, f in forces.items()}
    for n, w in body.weight.items():
        spin = fem._cross(alpha, body.moment[n])
        f = out.setdefault(n, [0.0, 0.0, 0.0])
        for i in range(3):
            f[i] -= w * acc[i] + spin[i]
    left, left_moment = resultant(mesh, out, body.centre)
    return out, {"force": total, "moment": moment, "acceleration": acc, "angular": list(alpha),
                 "residual_force": left, "residual_moment": left_moment}


def restraint(mesh: fem.Mesh, body: RigidBody) -> List[Tuple[int, int]]:
    """Six (node, direction 1 to 3) pairs that stop every rigid-body movement and nothing else: a node far
    from the centre of mass held in x, y and z, the node farthest from it held in the two directions most
    across the line between them, and the node farthest from that line held in the direction most across
    the plane of the three."""
    p = mesh.nodes
    used = mesh.used_nodes()
    if len(used) < 3:
        raise ToolError("the mesh is too small for inertia relief")
    a = max(used, key=lambda n: fem._dist2(p[n], body.centre))
    b = max(used, key=lambda n: fem._dist2(p[n], p[a]))
    d = fem._sub(p[b], p[a])
    along = max(range(3), key=lambda i: abs(d[i]))

    def off_line(n: int) -> float:
        c = fem._cross(d, fem._sub(p[n], p[a]))
        return fem._dot(c, c)

    c = max(used, key=off_line)
    normal = fem._cross(d, fem._sub(p[c], p[a]))
    if not fem._dot(normal, normal) > 0:
        raise ToolError("the mesh's nodes lie on one line; inertia relief needs a solid part")
    across = max(range(3), key=lambda i: abs(normal[i]))
    return ([(a, 1), (a, 2), (a, 3)] + [(b, i + 1) for i in range(3) if i != along] + [(c, across + 1)])


def read_node_forces(text: str) -> Dict[int, List[float]]:
    """The forces CalculiX prints node by node for a node set (``*NODE PRINT`` of RF) in a ``.dat`` file:
    {node: [fx, fy, fz]} of the last such table."""
    out: Dict[int, List[float]] = {}
    lines = text.splitlines()
    for k, line in enumerate(lines):
        if line.strip().lower().startswith("forces (fx,fy,fz) for set"):
            out = {}
            for nxt in lines[k + 1:]:
                vals = nxt.split()
                if not vals:
                    if out:
                        break
                    continue
                try:
                    out[int(vals[0])] = [float(v) for v in vals[1:4]]
                except (ValueError, IndexError):
                    break
    return out


def restraint_reactions(node_forces: Dict[int, List[float]], forces: Dict[int, List[float]],
                        pairs: Sequence[Tuple[int, int]]) -> Optional[List[float]]:
    """The force each restraint takes (N), in the order of ``pairs``: CalculiX's nodal force there less the
    load put on the node itself, which goes straight into the restraint. None when the table is missing."""
    out: List[float] = []
    for node, dof in pairs:
        rf = node_forces.get(node)
        if rf is None or len(rf) < 3:
            return None
        out.append(rf[dof - 1] - (forces.get(node) or [0.0, 0.0, 0.0])[dof - 1])
    return out


def mean_axes(mesh: fem.Mesh, body: RigidBody,
              displacement: Dict[int, List[float]]) -> Tuple[Dict[int, List[float]], Vec, Vec]:
    """The displacements without the part's rigid-body share: (displacements, the translation and the small
    rotation taken out). What is left has no mass-weighted mean displacement and no mean rotation about the
    centre of mass (the "mean axes" of a free body), so it does not depend on which nodes were restrained."""
    shift, turn = [0.0, 0.0, 0.0], [0.0, 0.0, 0.0]
    for n, u in displacement.items():
        w = body.weight.get(n)
        if w is None:
            continue
        h = fem._cross(body.moment[n], u[:3])
        for i in range(3):
            shift[i] += w * u[i]
            turn[i] += h[i]
    shift = [c / body.mass_t for c in shift]
    theta = _rotation(body, turn)
    out: Dict[int, List[float]] = {}
    for n, u in displacement.items():
        rot = fem._cross(theta, fem._sub(mesh.nodes[n], body.centre))
        out[n] = [u[i] - shift[i] - rot[i] for i in range(3)] + list(u[3:])
    return out, (shift[0], shift[1], shift[2]), theta


def summary(body: RigidBody, info: Dict[str, List[float]], reactions: Optional[Sequence[float]],
            scale: float) -> Dict[str, Any]:
    """The inertia-relief part of the result: the rigid-body acceleration that balances the loads, the mass
    used and the force left at the restraints (the check)."""
    sig = fem.sig
    out: Dict[str, Any] = {
        "mass_kg": sig(body.mass_t * 1000.0),
        "centre_of_mass_mm": [round(c, 3) for c in body.centre],
        "net_force_n": [_clean(c, scale) for c in info["force"]],
        "net_moment_n_m": [_clean(c / 1000.0, scale * _size(body) / 1000.0) for c in info["moment"]],
        "acceleration_m_s2": [_clean(c / 1000.0, scale / body.mass_t / 1000.0) for c in info["acceleration"]],
        "angular_acceleration_rad_s2": [_clean(c, scale / (body.mass_t * _size(body))) for c in info["angular"]],
        "about": "the centre of mass; the net force and moment are those of all the loads given, with the "
                 "centrifugal forces of a rotation",
        "displacement_reference": "displacements are those of the part's deformation alone: its movement as a "
                                  "rigid body (mass-weighted mean displacement and rotation) is taken out",
    }
    if reactions is not None:
        worst = max((abs(c) for c in reactions), default=0.0)
        out["restraint_reaction_n"] = sig(worst, 2)
        out["restraint_reaction_percent"] = sig(100.0 * worst / scale, 2) if scale > 0 else 0.0
    return out


def _size(body: RigidBody) -> float:
    """A length of the part: its radius of gyration (mm)."""
    trace = body.inertia[0][0] + body.inertia[1][1] + body.inertia[2][2]
    return max((0.5 * trace / body.mass_t) ** 0.5, 1e-30)


def _clean(value: float, scale: float) -> float:
    """Rounded to four figures, with what is rounding noise next to ``scale`` shown as zero."""
    return 0.0 if abs(value) <= 1e-9 * abs(scale) else fem.sig(value)
