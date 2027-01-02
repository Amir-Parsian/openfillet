"""Press fits in the stress analysis of several parts: the deck, and what is read from the forces through the fit.

No FreeCAD, no Gmsh, no CalculiX. tests/freecad/test_fem_bolts_freecad.py runs the real programs against Lame.
"""

from __future__ import annotations

import math

import pytest
from pytest import approx

from openfillet.tools import ToolError
from openfillet.tools import fem_assembly as fa
from openfillet.tools import fem_assembly_tools as tools
from openfillet.tools import fem_fits as ff

from test_fem_assembly import STEEL, box_mesh


def rig(slave_is_hub=True):
    """Two blocks that share the plane x = 10, said to be a fit about an axis along z through the origin (which makes
    the radius point nearly along x there)."""
    asm = fa.combine([("Shaft", "Shaft", box_mesh((5.0, -1.0, 0.0), (5.0, 2.0, 8.0), (1, 2, 4)), STEEL, 2.0),
                      ("Hub", "Hub", box_mesh((10.0, -1.0, 0.0), (5.0, 2.0, 8.0), (1, 2, 4)), STEEL, 2.0)])

    def side(mesh):
        return [f for f in sorted(set(mesh.tri_face)) if all(abs(mesh.nodes[n][0] - 10.0) < 1e-9 for n in mesh.face_nodes([f]))]

    conn = fa.Connection(0, 1, fa.BONDED, side(asm.parts[0].mesh), side(asm.parts[1].mesh), 16.0, role="press")
    fa.prepare(asm, [conn], 0.01)
    if (conn.slave == 1) != slave_is_hub:
        conn.slave, conn.master = conn.master, conn.slave
        conn.nodes = sorted(asm.parts[conn.slave].mesh.face_nodes(conn.faces_of(conn.slave)))
    fit = ff.Fit(0, 1, (0.0, 0.0, 0.0), (0.0, 0.0, 1.0), 20.0, (0.0, 8.0), 0.03, 0.1, conn)
    return asm, conn, fit


@pytest.mark.parametrize("hub, sign", [(True, -1.0), (False, 1.0)])
def test_each_tied_node_moves_as_its_twin_plus_half_the_interference(hub, sign):
    asm, conn, fit = rig(hub)
    top = max(asm.mesh.nodes)
    held_node = conn.nodes[0]
    after = ff.add_twins(asm, [fit], top + 1, {held_node: {3}})
    assert fit.node == top + 1 and after == top + 2 + len(conn.nodes)
    lines = ff.equations(asm, [fit])
    node = next(n for n in conn.nodes if abs(asm.mesh.nodes[n][1]) < 1e-9)  # the radius is along x there
    assert "%d,1,1.,%d,1,-1.,%d,1,%g" % (node, fit.twin[node], fit.node, sign) in lines
    assert "%d,2,1.,%d,2,-1." % (node, fit.twin[node]) in lines
    assert not any(line.startswith("%d,3," % held_node) for line in lines)  # its support decides there


def test_the_deck_presses_first_and_ties_the_twins():
    asm, conn, fit = rig()
    ff.add_twins(asm, [fit], max(asm.mesh.nodes) + 1, {})
    base = [n for n, p in asm.parts[0].mesh.nodes.items() if p[0] == 5.0]
    lines = fa.ccx_deck(asm, [conn], [("FIX", 1, 0.0, base)], {base[0]: [0.0, 0.0, 5.0]}, temperature=None, fits=[fit]).splitlines()
    steps = [i for i, line in enumerate(lines) if line.startswith("*STEP")]
    assert len(steps) == 2
    first, second = lines[steps[0]:steps[1]], lines[steps[1]:]
    assert "Nfit1,1,1,0.015" in first and "*CLOAD" not in first  # half of it, on the radius
    assert "*CLOAD" in second and not any("FIXED" in line for line in second)
    at = lines.index("*SURFACE, NAME=ST1, TYPE=NODE")
    assert int(lines[at + 1].strip(",")) in fit.twin.values()


@pytest.mark.parametrize("hub", [True, False])
def test_pressure_torque_and_slip_come_from_the_forces_through_the_fit(hub):
    asm, conn, fit = rig(hub)
    mesh = asm.parts[conn.slave].mesh
    # 800 N of pressing in the radius' direction, and 60 N round about the axis
    n = len(conn.nodes)
    out = 1.0 if hub else -1.0

    def field(press, round_about):
        res = {}
        for node in conn.nodes:
            r = fit.radial(mesh.nodes[node])
            res[node] = [out * press / n * r[0] - round_about / n * r[1], out * press / n * r[1] + round_about / n * r[0], 0.0]
        return {"FORC": res, "STRESS": {k: [1.0, 0.0, 0.0, 0.0, 0.0, 0.0] for k in asm.mesh.nodes}}

    row, = ff.fit_rows(asm, [fit], field(800.0, 0.0), field(400.0, 60.0), {}, {}, True)
    assert row["pressure_mpa"]["after_fitting"] == approx(50.0) and row["pressure_mpa"]["under_load"] == approx(25.0)
    assert row["pressure_left_percent"] == 50.0
    assert row["torque_n_m"] == approx(60.0 * 10.0 / 1000.0)
    assert row["friction_holds"] == {"axial_force_n": approx(40.0), "torque_n_m": approx(0.4)}
    assert row["friction_used_percent"] == approx(150.0) and row["slips"] is True and row["opens"] is False
    assert "The press fit of Shaft and Hub SLIPS" in ff.findings(asm, [fit], [row])[0]
    assert "SLIPS" in ff.summary_text(asm, [fit], [row], True)
    row, = ff.fit_rows(asm, [fit], field(800.0, 0.0), field(-10.0, 0.0), {}, {}, True)
    assert row["opens"] is True and "OPENS" in " ".join(ff.findings(asm, [fit], [row]))
    row, = ff.fit_rows(asm, [fit], field(800.0, 0.0), {}, {}, {}, False)
    assert row["pressure_mpa"] == {"after_fitting": approx(50.0)} and "slips" not in row
    assert ff.summary_text(asm, [fit], [row], False).startswith(" Press fit pressure: Shaft in Hub 50 MPa.")


def test_a_fit_held_all_over_by_a_support_is_refused():
    asm, conn, fit = rig()
    conn.nodes = []
    with pytest.raises(ToolError, match="held by a support all over"):
        ff.add_twins(asm, [fit], 1000, {})


def test_peaks_at_the_bore_are_not_explained_away():
    asm, _conn, fit = rig()
    warnings = ["Hub: the highest stress is where it meets Shaft. Mesh.", "Hub: the highest stress is where it meets Base. Mesh."]
    assert ff.explained(asm, [fit], warnings) == warnings[1:]


def test_press_fits_belong_to_the_static_analysis():
    assert tools.OPTIONS["press_fits"] == (tools.STATIC,) and "press_fits" in tools.WHY_NOT
    assert math.isclose(ff.MAX_INTERFERENCE, 0.01)
