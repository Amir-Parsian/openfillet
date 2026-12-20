"""Inch fasteners and 3D printing pockets (heat-set inserts, nut traps, magnets): the tables and rules
in part_tables, no FreeCAD."""

import math

import pytest

from openfillet.agent import toolsets
from openfillet.tools import part_tables as pt
from openfillet.tools import standards

INCH = 25.4


# --------------------------------------------------------------------------------------------
# inch fasteners
# --------------------------------------------------------------------------------------------

def test_frac():
    assert [pt.frac(x) for x in (0.25, 0.3125, 0.75, 1.0, 1.25, 2.75, 4)] == ["1/4", "5/16", "3/4", "1", "1-1/4",
                                                                               "2-3/4", "4"]


def test_inch_tables_cover_4_to_half_inch():
    sizes = ["#4", "#5", "#6", "#8", "#10", "1/4", "5/16", "3/8", "7/16", "1/2"]
    for table in (pt.INCH_SHCS, pt.INCH_FLAT, pt.INCH_HEX_NUT, pt.INCH_LENGTH_RANGE):
        assert list(table) == sizes
    assert set(pt.SAE_WASHER) <= set(sizes) and list(pt.USS_WASHER) == sizes[5:]
    for n in sizes:
        d = standards.INCH_NOMINAL[n]
        A, H = standards.INCH_SOCKET_HEAD[n]
        J, T, LT = pt.INCH_SHCS[n]
        assert A > d and J < d and 0 < T < H and LT >= 2 * d  # socket smaller than the thread, inside the head
        F, Hn, _std = pt.INCH_HEX_NUT[n]
        assert F > d * 1.4 and Hn < d * 1.0
        if n in pt.SAE_WASHER:
            i, o, t = pt.SAE_WASHER[n]
            assert d < i < o and t > 0
        if n in pt.USS_WASHER:
            assert pt.USS_WASHER[n][1] > pt.SAE_WASHER[n][1]  # wide series is wider


def test_inch_socket_head_cap_screw():
    s = pt.screw_spec("socket_head_cap_screw", "1/4-20", 0.75)
    assert s["designation"] == "ASME B18.3 SHCS 1/4-20 UNC x 3/4" and s["standard"] == "ASME B18.3"
    assert s["length"] == pytest.approx(19.05) and s["length_in"] == "3/4" and s["thread"] == "1/4-20 UNC-2A"
    assert s["diameter"] == pytest.approx(6.35) and s["pitch"] == pytest.approx(INCH / 20)
    assert s["head"]["diameter"] == pytest.approx(0.375 * INCH) and s["head"]["height"] == pytest.approx(0.25 * INCH)
    assert s["head"]["socket"] == pytest.approx(INCH * 3 / 16)
    assert s["thread_length"] == pytest.approx(19.05)  # shorter than LT = 1 in: threaded to the head
    long = pt.screw_spec("socket_head_cap_screw", "1/4", 2.0)
    assert long["thread_length"] == pytest.approx(INCH)
    # mm works too, and the same screw comes out
    assert pt.screw_spec("socket_head_cap_screw", "1/4-20 UNC", 19.05)["designation"] == s["designation"]
    unf = pt.screw_spec("socket_head_cap_screw", "#10-32", 0.5)
    assert unf["designation"] == "ASME B18.3 SHCS #10-32 UNF x 1/2"


def test_inch_flat_head_is_82_degrees():
    s = pt.screw_spec("countersunk_screw", "#8-32", 0.625)
    h = s["head"]
    assert h["angle"] == 82 and h["diameter"] == pytest.approx(standards.INCH_FLAT_HEAD["#8"] * INCH)
    d = standards.INCH_NOMINAL["#8"] * INCH
    assert math.degrees(2 * math.atan((h["diameter"] - d) / 2 / h["height"])) == pytest.approx(82)
    assert s["thread_length"] == pytest.approx(s["length"] - h["height"])


def test_inch_lengths_and_errors():
    assert pt.screw_lengths("socket_head_cap_screw", "#4-40 UNC")[0] == pytest.approx(6.35)
    assert pt.screw_lengths("socket_head_cap_screw", "1/2-13 UNC")[0] == pytest.approx(0.75 * INCH)
    with pytest.raises(ValueError) as e:
        pt.screw_spec("socket_head_cap_screw", "1/4-20", 0.7)
    assert "3/8, 1/2, 5/8, 3/4" in str(e.value) and " in" in str(e.value)
    with pytest.raises(ValueError) as e:
        pt.screw_spec("button_head_screw", "1/4-20", 0.5)
    assert "metric sizes only" in str(e.value)
    with pytest.raises(ValueError) as e:
        pt.screw_spec("socket_head_cap_screw", "5/8-11", 1)
    assert "inch sizes: #4" in str(e.value)
    with pytest.raises(ValueError):
        pt.washer_spec("1/4", chamfered=True)
    with pytest.raises(ValueError) as e:
        pt.washer_spec("M5", wide=True)
    assert "inch only" in str(e.value)
    assert pt.pick_length("socket_head_cap_screw", "#6-32 UNC", 10) == pytest.approx(0.5 * INCH)


def test_inch_nuts_and_washers():
    small = pt.nut_spec("#6")
    assert small["standard"] == "ASME B18.6.3" and small["designation"] == "ASME B18.6.3 hex nut #6-32 UNC"
    big = pt.nut_spec("3/8-24")
    assert big["standard"] == "ASME B18.2.2" and big["thread"] == "3/8-24 UNF-2B"
    assert big["across_flats"] == pytest.approx(9 / 16 * INCH) and big["height"] == pytest.approx(21 / 64 * INCH)
    sae = pt.washer_spec("1/4")
    uss = pt.washer_spec("1/4", wide=True)
    assert sae["designation"] == "ASME B18.22.1 SAE 1/4" and uss["designation"] == "ASME B18.22.1 USS 1/4"
    assert sae["outer_diameter"] == pytest.approx(0.625 * INCH) and uss["thickness"] == pytest.approx(0.065 * INCH)


def test_fastener_stack_inch_counterbore_and_tapped():
    hole = {"kind": "clearance", "size": "1/4-20 UNC", "drill_diameter": 7.14,
            "head": {"type": "counterbore", "diameter": 11.13, "depth": 6.76}, "depth": "through_all"}
    plan = pt.fastener_stack(hole, "socket_head_cap_screw", "1/4-20 UNC", 12.7, nut=True, washer=True)
    # grip 5.94, SAE washer 1.65, nut 5.56, 2 pitches 2.54 -> 15.69 -> 5/8 in
    assert plan["length"] == pytest.approx(0.625 * INCH) and plan["nut"] == pytest.approx(12.7 + 0.065 * INCH)
    assert any("plain washer does not fit" in n for n in plan["notes"])
    tapped = {"kind": "tapped", "size": "#10-32 UNF", "drill_diameter": 4.04, "depth": 12}
    plan = pt.fastener_stack(tapped, "socket_head_cap_screw", "#10-32 UNF", None, grip=6)
    assert plan["length"] == pytest.approx(0.625 * INCH)
    with pytest.raises(ValueError):  # a #10-24 screw does not go into a #10-32 thread
        pt.fastener_stack(tapped, "socket_head_cap_screw", "#10-24 UNC", None, grip=6)


def test_inch_countersink_seat():
    csk = {"kind": "clearance", "size": "#8-32 UNC", "drill_diameter": 4.98, "depth": "through_all",
           "head": {"type": "countersink", "diameter": standards.INCH_COUNTERSINK["#8"] * INCH, "angle": 82}}
    probe = pt.screw_spec("countersunk_screw", "#8-32", 1)
    seat = pt.seat_depth(csk, probe)
    assert seat == pytest.approx(0.005 * INCH / math.tan(math.radians(41)))
    metric_head = dict(csk, head=dict(csk["head"], angle=90))
    with pytest.raises(ValueError):
        pt.seat_depth(metric_head, probe)


# --------------------------------------------------------------------------------------------
# pockets
# --------------------------------------------------------------------------------------------

def test_insert_table():
    assert list(pt.HEAT_SET_INSERT) == ["M2", "M2.5", "M3", "M4", "M5", "M6", "M8"]
    for size, rows in pt.HEAT_SET_INSERT.items():
        d = standards.nominal_diameter(size)
        for L, od, hole, wall in rows:
            assert d < hole < od and L >= d and wall > 0  # the knurl melts into a hole smaller than itself
    assert pt.insert_spec("M3")["designation"] == "Heat-set insert M3x5.7"
    assert pt.insert_spec("m4", 4)["length"] == 4.0
    with pytest.raises(ValueError):
        pt.insert_spec("M3", 6)
    with pytest.raises(ValueError):
        pt.insert_spec("M10")
    with pytest.raises(ValueError):
        pt.insert_spec("#8-32")


def test_magnet_spec():
    m = pt.magnet_spec("6 x 3 mm")
    assert m["designation"] == "Disc magnet 6x3" and (m["diameter"], m["height"]) == (6, 3)
    assert pt.magnet_spec("d10x2.5")["size"] == "10x2.5"
    for bad in ("6", "x3", "0x3", "6x3x2", "six"):
        with pytest.raises(ValueError):
            pt.magnet_spec(bad)


def test_pocket_spec_insert_and_magnet():
    p = pt.pocket_spec("heat_set_insert", "M3", chamfer=0.5)
    assert p["drill_diameter"] == 4.0 and p["depth"] == pytest.approx(6.7) and p["chamfer"] == 0.5
    assert p["min_wall"] == 1.6 and not p["notes"]
    shallow = pt.pocket_spec("heat_set_insert", "M3", depth=6)
    assert shallow["notes"]
    with pytest.raises(ValueError):
        pt.pocket_spec("heat_set_insert", "M3", depth=5)
    m = pt.pocket_spec("magnet", "6x3")
    assert m["drill_diameter"] == pytest.approx(6.2) and m["depth"] == pytest.approx(3.2)
    assert pt.pocket_spec("magnet", "6x3", clearance=0.05, depth=3)["drill_diameter"] == pytest.approx(6.1)


def test_pocket_spec_nut_traps():
    face = pt.pocket_spec("nut_trap", "M3")
    assert face["across_flats"] == pytest.approx(5.7) and face["pocket_start"] == 0
    assert face["pocket_end"] == pytest.approx(2.6) and face["screw_from"] == "back"
    assert face["drill_diameter"] == standards.clearance("M3") and face["depth"] == "through_all"
    buried = pt.pocket_spec("nut_trap", "M4", nut_depth=5, slot=True)
    assert buried["screw_from"] == "face" and buried["pocket_end"] == pytest.approx(5 + 3.2 + 0.2)
    assert not buried["notes"]
    paused = pt.pocket_spec("nut_trap", "M4", nut_depth=5)
    assert "pause the print" in paused["notes"][0]
    inch = pt.pocket_spec("nut_trap", "1/4-20")
    assert inch["nut"] == "ASME B18.2.2 hex nut 1/4-20 UNC" and inch["across_flats"] == pytest.approx(0.4375 * INCH + 0.2)
    for kwargs in ({"screw_from": "face"}, {"nut_depth": 3, "depth": 4}, {"depth": 1},
                   {"nut_depth": 3, "screw_from": "back", "hole_depth": 10}, {"nut_depth": 3, "hole_depth": 4}):
        with pytest.raises(ValueError):
            pt.pocket_spec("nut_trap", "M3", **kwargs)
    with pytest.raises(ValueError):
        pt.pocket_spec("dovetail", "M3")


def _by_type(plan):
    return {p["spec"]["type"]: p for p in plan["pieces"]}


def test_pocket_stack_insert():
    rec = pt.pocket_spec("heat_set_insert", "M4")
    plan = pt.pocket_stack(rec, "socket_head_cap_screw", None, grip=5)
    parts = _by_type(plan)
    assert parts["heat_set_insert"]["depth"] == 0 and parts["heat_set_insert"]["allowance"] > 0
    # 5 mm clamped + 8.1 through the insert = 13.1 -> 14, and at most 5 + 9.1 deep
    assert plan["length"] == 14 and plan["tip"] == pytest.approx(9) and plan["bearing"] == -5
    # with a washer the head is further up: 5 + 0.8 + 8.1 = 13.9 -> 14 still fits (at most 14.9)
    plan = pt.pocket_stack(rec, "socket_head_cap_screw", None, grip=5, washer=True)
    assert plan["length"] == 14 and _by_type(plan)["washer"]["depth"] == pytest.approx(-5.8)
    # no stocked length through the insert: the longest that fits, with a note
    plan = pt.pocket_stack(pt.pocket_spec("heat_set_insert", "M3"), "socket_head_cap_screw", None, grip=3)
    assert plan["length"] == 8 and any("engages 5 mm" in n for n in plan["notes"])
    with pytest.raises(ValueError):
        pt.pocket_stack(rec, "socket_head_cap_screw", None, grip=5, length=20)
    with pytest.raises(ValueError):
        pt.pocket_stack(rec, "countersunk_screw", None, grip=5)
    assert any("grip 0" in n for n in pt.pocket_stack(rec, "socket_head_cap_screw", None)["notes"])


def test_pocket_stack_nut_traps():
    back = pt.pocket_spec("nut_trap", "M3")
    plan = pt.pocket_stack(back, "socket_head_cap_screw", 10.0, grip=2)
    nut = _by_type(plan)["hex_nut"]
    assert nut["reverse"] and nut["hex"] and nut["depth"] == pytest.approx(2.6)
    screw = plan["pieces"][0]
    assert screw["screw"] and screw["reverse"] and screw["depth"] == pytest.approx(12)  # head under 2 mm below
    # needed: 2 + 7.4 to the nut + 2.4 nut + 1 = 12.8 -> 14
    assert plan["length"] == 14 and plan["tip"] == pytest.approx(-2)
    assert any("out of the face" in n for n in plan["notes"])
    with pytest.raises(ValueError):
        pt.pocket_stack(back, "socket_head_cap_screw", None)  # a blind hole cannot take a screw from the back
    face = pt.pocket_spec("nut_trap", "M4", nut_depth=4, slot=True)
    plan = pt.pocket_stack(face, "socket_head_cap_screw", 12.0, grip=3)
    nut = _by_type(plan)["hex_nut"]
    assert not nut["reverse"] and nut["depth"] == 4
    assert plan["length"] == 12 and plan["tip"] == pytest.approx(9)  # 3 + 4 + 3.2 + 1.4 = 11.6
    blind = pt.pocket_spec("nut_trap", "M4", nut_depth=4, hole_depth=8.4)
    with pytest.raises(ValueError):  # 11.6 mm needed, but the hole ends 3 + 8.4 = 11.4 mm from the head
        pt.pocket_stack(blind, "socket_head_cap_screw", None, grip=3)


def test_pocket_stack_magnet():
    plan = pt.pocket_stack(pt.pocket_spec("magnet", "8x2"), "socket_head_cap_screw", None)
    assert [p["spec"]["designation"] for p in plan["pieces"]] == ["Disc magnet 8x2"]
    assert plan["pieces"][0]["depth"] == pytest.approx(0.2)


def test_registered_and_grouped():
    from openfillet.tools import build_registry

    reg = build_registry()
    assert "hardware_pocket" in reg.names()
    assert toolsets.group_of("hardware_pocket") == "standard_parts"
    assert "heat_set_insert" in pt.PART_TYPES and "magnet" in pt.PART_TYPES and "uss_washer" in pt.PART_TYPES
