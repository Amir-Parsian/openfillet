"""Bolt preload in the stress analysis of several parts: the cut, the deck's steps, the forces read back.

No FreeCAD, no Gmsh, no CalculiX: meshes built here, solver output written by hand. tests/freecad/
test_fem_bolts_freecad.py runs the real programs against the VDI 2230 spring model.
"""

from __future__ import annotations

import math

import pytest
from pytest import approx

from openfillet.tools import ToolError, bolt_calc, build_registry
from openfillet.tools import fem_assembly as fa
from openfillet.tools import fem_assembly_tools as tools
from openfillet.tools import fem_bolts as fb
from openfillet.tools import fem_bolts_tools as bt

from test_fem_assembly import ALU, STEEL, box_mesh


def rig():
    """A square "bolt" 2 x 2 x 12 mm (6 layers along z) in the middle of two stacked blocks it is said to clamp
    (drawn without a hole: nothing here minds)."""
    asm = fa.combine([("Bolt", "Bolt", box_mesh((4.0, 4.0, 0.0), (2.0, 2.0, 12.0), (1, 1, 6)), STEEL, 2.0),
                      ("Low", "Low", box_mesh((0.0, 0.0, 0.0), (10.0, 10.0, 5.0), (4, 4, 1)), STEEL, 5.0),
                      ("Top", "Top plate", box_mesh((0.0, 0.0, 5.0), (10.0, 10.0, 5.0), (4, 4, 1)), ALU, 5.0)])
    bolt = fb.Bolt(0, "Bolt", (5.0, 5.0, 12.0), (0.0, 0.0, -1.0), 2.0, (1.0, 9.0), 1000.0, stack={1, 2})
    joint = fa.Connection(1, 2, fa.CONTACT, [6], [5], 100.0, 0.2)
    fa.prepare(asm, [joint], 0.01)
    return asm, bolt, joint


def test_the_cut_parts_the_bolt_between_head_and_thread():
    asm, bolt, joint = rig()
    following = fb.cut_bolts(asm, [bolt], [joint], {})
    cut = bolt.cut
    assert cut is not None and cut.at == 5.0  # the middle of the free shank
    top = max(asm.mesh.nodes)
    assert cut.node == top + 1 and sorted(cut.twin.values()) == list(range(top + 2, top + 2 + len(cut.twin)))
    assert following == max(cut.twin.values()) + 1
    nodes = asm.parts[0].mesh.nodes
    assert all(1.0 < bolt.along(nodes[n]) < 9.0 for n in cut.twin)
    # no element reaches over the cut: with the second nodes the bolt falls into two pieces
    tets = fb.deck_tets(asm.parts[0], [bolt])
    near = {n for i, t in enumerate(tets) if i not in cut.beyond for n in t}
    far = {n for i in cut.beyond for n in tets[i]}
    assert near and far and not near & far
    assert set(cut.twin) <= near and set(cut.twin.values()) <= far
    assert fb.deck_tets(asm.parts[1], [bolt]) == asm.parts[1].mesh.tets  # the other parts stay as they are


def test_a_bolt_without_free_length_is_refused():
    asm, bolt, joint = rig()
    bolt.free = (5.0, 5.5)
    with pytest.raises(ToolError, match="Bolt: its free shank .* is too short"):
        fb.cut_bolts(asm, [bolt], [joint], {})


def deck(loads):
    asm, bolt, joint = rig()
    fb.cut_bolts(asm, [bolt], [joint], {})
    base = sorted(asm.parts[1].mesh.face_nodes([5]))
    forces = {base[0]: [0.0, 0.0, 5.0]} if loads else {}
    return bolt, fa.ccx_deck(asm, [joint], [("FIX3", 3, 0.0, base)], forces, bolts=[bolt]).splitlines()


def test_the_deck_tightens_first_and_then_holds_the_length():
    bolt, lines = deck(loads=True)
    steps = [i for i, line in enumerate(lines) if line.startswith("*STEP")]
    assert len(steps) == 2 and lines.count("*END STEP") == 2
    first, second = lines[steps[0]:steps[1]], lines[steps[1]:]
    node = bolt.cut.node
    assert first[first.index("*CLOAD") + 1] == "%d,1,1000" % node and not any("FIXED" in line for line in first)
    assert second[second.index("*BOUNDARY, FIXED") + 1] == "%d,1,1" % node
    # the tightening force is taken away: the held length carries on
    at = second.index("*CLOAD, OP=NEW")
    assert second[at + 1].endswith(",3,5") and not any(line.startswith("%d,1,1000" % node) for line in second)
    assert "*CLOAD" not in second
    for step in (first, second):  # both are written out, and judged by the size of the preload
        assert "*NODE FILE" in step and "*NODE PRINT, NSET=Nbolt1" in step and "*CONTROLS, PARAMETERS=FIELD" in step
    # without working loads there is one step
    assert sum(line.startswith("*STEP") for line in deck(loads=False)[1]) == 1


def test_the_equations_shift_one_side_along_the_bolt():
    bolt = fb.Bolt(0, "B", (0.0, 0.0, 0.0), (0.6, 0.0, 0.8), 8.0, (0.0, 10.0), 1.0, cut=fb.Cut(99, {5: 7}, set(), 5.0))
    assert fb.equations([bolt]) == ["*EQUATION", "3", "7,1,1.,5,1,-1.,99,1,0.6", "2", "7,2,1.,5,2,-1.",
                                    "3", "7,3,1.,5,3,-1.,99,1,0.8"]
    assert fb.equations([]) == []


def test_decks_without_bolts_have_no_trace_of_them():
    asm, _bolt, joint = rig()
    text = fa.ccx_deck(asm, [joint], [], {1: [1.0, 0.0, 0.0]})
    assert text == fa.ccx_deck(asm, [joint], [], {1: [1.0, 0.0, 0.0]}, bolts=[])
    assert "FIELD" not in text and "FIXED" not in text and "Nbolt" not in text and text.count("*STEP") == 1


def test_the_two_steps_are_told_apart():
    blocks = [("DISP", 0.5, {1: [1.0]}), ("DISP", 1.0, {1: [2.0]}), ("DISP", 1.5, {1: [3.0]}), ("DISP", 2.0, {1: [4.0]})]
    first, last = fb.split_fields(blocks, True)
    assert first["DISP"][1] == [2.0] and last["DISP"][1] == [4.0]
    assert fb.split_fields(blocks[:2], False)[1]["DISP"][1] == [2.0]
    with pytest.raises(ToolError, match="no results for the working loads"):
        fb.split_fields(blocks[:2], True)
    text = ("      S T E P       1\n displacements (vx,vy,vz) for set NBOLT1 and time  0.1E+01\n\n   99  2.5E-02  0.  0.\n"
            " displacements (vx,vy,vz) for set NBOLT2 and time  0.1E+01\n\n   98  3.0E-02  0.  0.\n"
            "      S T E P       2\nrest\n")
    before, after = fb.split_print(text)
    assert fb.read_shifts(before) == [0.025, 0.03] and "rest" in after and "rest" not in before


def state(asm, bolt, joint, tension, shear, clamp, slide, reach):
    """Fields with ``tension`` and ``shear`` at the cut and a contact pressed with ``clamp`` within ``reach`` mm of
    the bolt's axis."""
    n = len(bolt.cut.twin)
    forces = {node: [shear / n, 0.0, -tension / n] for node in bolt.cut.twin}
    slave = asm.parts[joint.slave]
    sign = 1.0 if joint.slave == joint.b else -1.0
    frd = {"FORC": forces, "CONTACT": {
        k: [0.0, 0.0, 0.0, clamp / 100.0 if bolt.off_axis(slave.mesh.nodes[k]) < reach else 0.0, 0.0, 0.0]
        for k in slave.mesh.face_nodes(joint.faces_of(joint.slave))}}
    printed = {("S" + joint.name, "M" + joint.name): {"force": [slide, 0.0, sign * clamp], "area": 100.0}}
    return fb.State(frd, printed, {})


def rows(after):
    asm, bolt, joint = rig()
    fb.cut_bolts(asm, [bolt], [joint], {})
    tight = state(asm, bolt, joint, 1000.0, 0.0, 1000.0, 0.0, 9.0)
    work = state(asm, bolt, joint, *after)
    bolt.yield_strength = 640.0
    row, = fb.bolt_rows(asm, [bolt], [joint], tight, work, [0.01], True)
    jrow, = fb.joint_rows(asm, [bolt], [joint], tight, work)
    return bolt, row, jrow, fb.findings(asm, [bolt], [row], [jrow], True)


def test_a_bolts_row_has_its_force_its_share_of_the_load_and_the_clamping_left():
    # 400 N pull the plates apart: the bolt takes 100 N of them, the plates are pressed 300 N less
    _bolt, row, joint, found = rows((1100.0, 20.0, 700.0, 20.0, 4.0))
    assert row["bolt_force_n"] == {"after_tightening": 1000.0, "under_load": 1100.0}
    assert row["clamping_force_n"]["left_percent"] == 70.0 and row["clamping_force_n"]["between"] == ["Low", "Top"]
    assert row["working_load_n"] == 400.0 and row["bolt_takes_percent"] == 25.0
    assert row["shear_force_n"] == 20.0
    assert row["stress_mpa"]["under_load"]["axial"] == approx(1100.0 / math.pi, rel=1e-3)
    assert row["preload_lost_per_um_n"] == 100.0  # 1000 N over 10 um
    # the edge of the plates has parted, which it does around every bolt: what counts is the area around the bolt
    assert joint["opens"] == "no" and joint["slips"] is False and joint["closed_around_bolts_percent"] == 100.0
    assert joint["pressed_area_mm2"]["under_load"] < joint["pressed_area_mm2"]["after_tightening"]
    assert joint["friction_used_percent"] == approx(100.0 * 20.0 / (0.2 * 700.0), rel=1e-2)
    assert found == []


def test_a_joint_that_separates_opens_or_slips_is_pointed_out():
    _b, row, joint, found = rows((1500.0, 0.0, 0.0, 0.0, 0.0))
    assert joint["opens"] == "separated" and "SEPARATES" in found[0]
    assert row["clamping_force_n"]["left_percent"] == 0.0 and row["working_load_n"] == 1500.0
    _b, _row, joint, found = rows((1200.0, 0.0, 400.0, 0.0, 1.5))
    assert joint["opens"] == "partly" and "OPENS IN PART" in found[0]
    _b, _row, joint, found = rows((1000.0, 200.0, 1000.0, 200.0, 4.0))
    assert joint["slips"] is True and "SLIPS" in found[0]


def test_bolts_are_rated_by_their_nominal_stress_and_clamped_parts_away_from_the_joint():
    asm, bolt, _joint = rig()
    summaries = [{"stress": {"max_von_mises_mpa": 900.0}, "safety": {"yield_strength_mpa": 235.0, "safety_factor": 0.26}},
                 {"stress": {"max_von_mises_mpa": 400.0, "at_connection": "Top",
                             "away_from_connections": {"max_von_mises_mpa": 47.0}},
                  "safety": {"yield_strength_mpa": 235.0, "safety_factor": 0.59}},
                 {"stress": {"max_von_mises_mpa": 20.0}, "safety": {"yield_strength_mpa": 240.0, "safety_factor": 12.0}}]
    row = {"stress_mpa": {"yield_strength_mpa": 640.0, "safety_factor": 1.6}}
    assert fb.rate_parts(asm, [bolt], summaries, [row]) == [0, 1]
    assert summaries[0]["safety"]["safety_factor"] == 1.6 and summaries[1]["safety"]["safety_factor"] == 5.0
    assert summaries[2]["safety"]["safety_factor"] == 12.0


def test_a_bolts_stress_adds_tension_bending_and_torsion():
    bolt = fb.Bolt(0, "B", (0, 0, 0), (0, 0, 1), 8.0, (0, 10), 18000.0, stress_area=36.6, stress_diameter=6.83,
                   torsion_ratio=0.5)
    s = fb.bolt_stress(bolt, 18300.0, 10000.0, 0.5)
    assert s["axial"] == approx(500.0) and s["bending"] == approx(32.0 * 10000.0 / (math.pi * 6.83 ** 3))
    assert s["torsion"] == approx(0.25 * 18000.0 / 36.6)
    assert s["equivalent"] == approx(math.sqrt((s["axial"] + s["bending"]) ** 2 + 3 * s["torsion"] ** 2))


# ----------------------------------------------------------------------
# the preload
# ----------------------------------------------------------------------

def test_the_preload_is_bolt_joints():
    joint = bolt_calc.preload("M8", "8.8", head="hex")
    spec = {"type": "hex_head_screw", "size": "M8", "pitch": 1.25}
    got = bt.preload_of({"property_class": "8.8"}, spec, "bolts[1]")
    assert got["preload"] == approx(joint["preload_kn"] * 1000.0) and got["yield_strength"] == 640.0
    # the torque of that result gives the same preload back (it is rounded to 0.1 N m)
    back = bt.preload_of({"property_class": "8.8", "torque": joint["tightening_torque_nm"]}, spec, "bolts[1]")
    assert back["preload"] == approx(got["preload"], rel=0.003)
    assert bolt_calc.preload("M8", "8.8", head="hex", torque=joint["tightening_torque_nm"])["utilization"] == approx(
        0.9, rel=0.003)
    force = bt.preload_of({"preload": 12000, "size": "M8"}, None, "bolts[1]")
    assert force["preload"] == 12000.0 and "yield_strength" not in force and force["stress_area"] == approx(36.6, rel=1e-3)
    assert "stress_area" not in bt.preload_of({"preload": 500}, None, "bolts[1]")


@pytest.mark.parametrize("entry, message", [
    ({}, "give preload"), ({"size": "M8"}, "how hard are the bolts"), ({"property_class": "8.8"}, "or size"),
    ({"preload": 100, "torque": 5, "size": "M8"}, "not both"), ({"preload": -5}, "must be positive"),
    ({"preload": 40000, "size": "M8", "property_class": "8.8"}, "above the yield strength of class 8.8"),
    ({"preload": 100, "property_class": "8.8"}, "needs the thread size"),
    ({"torque": 10, "size": "banana"}, "bolts\\[1\\]"),
])
def test_preloads_that_say_too_little_or_too_much(entry, message):
    with pytest.raises(ToolError, match=message):
        bt.preload_of(entry, None, "bolts[1]")


def test_bolts_belong_to_the_static_analysis():
    with pytest.raises(ToolError, match="bolts does not go with a modal analysis"):
        tools.check_options("modal", {"bolts": [{"objects": ["B"]}]})
    properties = build_registry().get("analyze_assembly_stress").parameters["properties"]
    assert {"bolts", "bonded", "contacts", "free"} <= set(properties)
