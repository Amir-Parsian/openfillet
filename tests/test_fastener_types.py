"""More standard parts: lock, thin and flange nuts, spring washers, set screws, threaded rod, fine
metric threads, inch hex cap and button head screws, NdFeB magnets and their prices (no FreeCAD)."""

import pytest

from openfillet.tools import ToolError, build_registry, costing
from openfillet.tools import materials as mat
from openfillet.tools import part_tables as pt
from openfillet.tools.standard_parts import part_spec, summary

INCH = 25.4
PLAIN_M8 = {"kind": "clearance", "size": "M8", "drill_diameter": 9.0, "depth": "through_all",
            "head": {"type": "none"}}


def test_nuts():
    lock = part_spec({"type": "lock_nut", "size": "M8"})
    assert lock["designation"] == "ISO 10511 M8" and lock["across_flats"] == 13 and lock["height"] == 8
    assert lock["across_corners"] == pytest.approx(13 / (3 ** 0.5 / 2)) and "2 pitches" in lock["note"]
    thin = part_spec({"type": "thin_nut", "size": "M10"})
    assert thin["designation"] == "ISO 4035 M10" and (thin["across_flats"], thin["height"]) == (16, 5)
    flange = part_spec({"type": "flange_nut", "size": "M6"})
    assert flange["designation"] == "DIN 6923 M6" and flange["flange_diameter"] == 14.2
    assert summary(flange)["flange_thickness"] == 1.1
    with pytest.raises(ToolError, match="sizes: M5"):
        part_spec({"type": "flange_nut", "size": "M3"})
    with pytest.raises(ToolError, match="metric sizes only"):
        part_spec({"type": "lock_nut", "size": "1/4-20"})
    with pytest.raises(ValueError, match="unknown nut type"):
        pt.any_nut_spec("wing_nut", "M5")


def test_spring_washer_and_set_screws():
    sw = part_spec({"type": "spring_washer", "size": "M6"})
    assert sw["designation"] == "DIN 127 B M6" and (sw["inner_diameter"], sw["outer_diameter"], sw["thickness"]) == \
        (6.1, 11.8, 1.6)
    assert sw["free_height"] == 3.2 and "twice" in sw["note"]
    flat = part_spec({"type": "set_screw", "size": "M5", "length": 8})
    assert flat["designation"] == "ISO 4026 M5x8-45H" and flat["point"] == "flat" and flat["point_diameter"] == 3.5
    assert flat["socket"] == 2.5 and flat["socket_depth"] == 2.0 and flat["thread_length"] == 8
    cup = part_spec({"type": "cup_point_set_screw", "size": "M8", "length": 10})
    assert cup["standard"] == "ISO 4029" and cup["point"] == "cup" and cup["point_diameter"] == 5.0
    short = part_spec({"type": "set_screw", "size": "M6", "length": 6})
    assert short["socket_depth"] == pytest.approx(2.0)  # min(t, 0.6 L)
    with pytest.raises(ToolError, match="lengths 3, 4, 5, 6, 8, 10, 12, 14, 16 mm"):
        part_spec({"type": "set_screw", "size": "M3", "length": 20})
    with pytest.raises(ToolError, match="give the set screw's length"):
        part_spec({"type": "set_screw", "size": "M3"})
    with pytest.raises(ToolError, match="coarse threads only"):
        part_spec({"type": "set_screw", "size": "M8x1", "length": 10})


def test_threaded_rod():
    rod = part_spec({"type": "threaded_rod", "size": "M8", "length": 250})
    assert rod["designation"] == "DIN 976-1 M8x250" and rod["pitch"] == 1.25 and rod["thread_length"] == 250
    fine = part_spec({"type": "threaded_rod", "size": "M10x1.25", "length": 1000})
    assert fine["pitch"] == 1.25 and fine["diameter"] == 10 and fine["thread"] == "M10x1.25-6g"
    for bad, msg in (({"length": 2}, "between 3 and 3000"), ({}, "give the threaded rod's length"),
                     ({"size": "M2", "length": 20}, "sizes: M3")):
        with pytest.raises(ToolError, match=msg):
            part_spec(dict({"type": "threaded_rod", "size": "M8"}, **bad))


def test_fine_threads():
    screw = part_spec({"type": "hex_head_screw", "size": "M8x1", "length": 30})
    assert screw["designation"] == "ISO 8676 M8x1x30" and screw["pitch"] == 1.0 and screw["diameter"] == 8
    assert screw["head"]["across_flats"] == 13 and screw["thread"] == "M8x1-6g"
    bolt = part_spec({"type": "hex_head_bolt", "size": "M12x1.5", "length": 80})
    assert bolt["standard"] == "ISO 8765" and bolt["thread_length"] == pytest.approx(2 * 12 + 6)
    shcs = part_spec({"type": "socket_head_cap_screw", "size": "M10x1.25", "length": 25})
    assert shcs["standard"] == "DIN 912" and shcs["head"]["diameter"] == 16
    nut = part_spec({"type": "hex_nut", "size": "M16x1.5"})
    assert nut["designation"] == "ISO 8673 M16x1.5" and nut["height"] == 14.8 and nut["thread"] == "M16x1.5-6H"
    assert part_spec({"type": "lock_nut", "size": "M8x1"})["standard"] == "ISO 10512"
    assert part_spec({"type": "thin_nut", "size": "M8x1"})["standard"] == "ISO 8675"
    assert part_spec({"type": "washer", "size": "M8x1"})["designation"] == "ISO 7089 M8"
    with pytest.raises(ToolError, match="coarse threads only"):
        part_spec({"type": "countersunk_screw", "size": "M8x1", "length": 20})
    with pytest.raises(ToolError, match="start at M8"):
        part_spec({"type": "hex_head_screw", "size": "M5x0.5", "length": 10})
    assert part_spec({"type": "washer", "size": "M5x0.5"})["designation"] == "ISO 7089 M5"
    # fasten with a fine thread and a lock nut
    plan = pt.fastener_stack(dict(PLAIN_M8, size="M8x1"), "hex_head_screw", "M8x1", exit_depth=10.0, nut=True,
                             nut_type="lock_nut")
    assert plan["nut_type"] == "lock_nut" and plan["nut"] == 10.0
    assert plan["needed"] == pytest.approx(10 + 8 + 2 * 1.0)  # grip + lock nut + 2 fine pitches


def test_fasten_nut_types():
    plain = pt.fastener_stack(PLAIN_M8, "hex_head_screw", "M8", exit_depth=10.0, nut=True, washer=True)
    thin = pt.fastener_stack(PLAIN_M8, "hex_head_screw", "M8", exit_depth=10.0, nut=True, washer=True,
                             nut_type="thin_nut")
    assert thin["needed"] == pytest.approx(plain["needed"] - (6.8 - 4.0))
    flange = pt.fastener_stack(PLAIN_M8, "hex_head_screw", "M8", exit_depth=10.0, nut=True, washer=True,
                               nut_type="flange_nut")
    assert "nut_washer" not in flange and flange["nut"] == 10.0
    assert any("flange is the washer face" in n for n in flange["notes"])
    reg = build_registry()
    assert reg.get("fasten").parameters["properties"]["nut_type"]["enum"] == pt.NUTS


def test_inch_hex_cap_and_button_head():
    cap = part_spec({"type": "hex_head_bolt", "size": "3/8-16", "length": 1.5})
    assert cap["standard"] == "ASME B18.2.1" and cap["designation"] == "ASME B18.2.1 hex cap screw 3/8-16 UNC x 1-1/2"
    assert cap["head"]["across_flats"] == pytest.approx(9 / 16.0 * INCH) and cap["head"]["kind"] == "hex"
    assert cap["thread_length"] == pytest.approx(2 * 0.375 * INCH + 0.25 * INCH)
    tap = part_spec({"type": "hex_head_screw", "size": "1/4-20", "length": 1})
    assert tap["thread_length"] == pytest.approx(INCH) and tap["head"]["height"] == pytest.approx(5 / 32.0 * INCH)
    # threaded to the head, which a plain hex cap screw is not past 2D + 1/4 in: the designation says so
    assert tap["designation"] == "ASME B18.2.1 hex cap screw 1/4-20 UNC x 1, fully threaded"
    assert "fully threaded" not in cap["designation"]
    with pytest.raises(ToolError, match="inch sizes: 1/4"):
        part_spec({"type": "hex_head_screw", "size": "#10-24", "length": 1})
    button = part_spec({"type": "button_head_screw", "size": "#10-32", "length": 0.5})
    assert button["standard"] == "ASME B18.3" and button["head"]["kind"] == "button"
    assert button["head"]["diameter"] == pytest.approx(0.373 * INCH) and button["head"]["socket"] == pytest.approx(
        INCH / 8.0)
    assert pt.screw_lengths("button_head_screw", "#4-40 UNC")[-1] == pytest.approx(INCH)
    with pytest.raises(ToolError, match="lengths"):
        part_spec({"type": "button_head_screw", "size": "#4-40", "length": 1.5})


def test_ndfeb_magnets_get_a_material_and_prices():
    found = mat.find_material("N42", library=None)
    assert found.material.key == "ndfeb" and found.density == 7500
    assert pt.default_material("magnet") == "NdFeB"
    assert costing.price_per_kg("ndfeb", "magnet") == 60.0
    price = costing.bought_price
    assert price({"type": "lock_nut", "diameter": 8}) == pytest.approx(0.03 + 0.0025 * 64, abs=0.01)
    assert price({"type": "thin_nut", "diameter": 8}) == price({"type": "hex_nut", "diameter": 8})
    assert price({"type": "flange_nut", "diameter": 10}) == pytest.approx(0.23, abs=0.01)
    assert price({"type": "spring_washer", "inner_diameter": 8.1}) == pytest.approx(0.01 + 0.0008 * 8.1 ** 2, abs=0.01)
    assert price({"type": "set_screw", "diameter": 5, "length": 8}) == pytest.approx(0.088, abs=0.01)
    assert price({"type": "threaded_rod", "diameter": 8, "length": 1000}) == pytest.approx(1.58, abs=0.01)
    assert price({"type": "lock_nut", "diameter": 8}, "stainless A2") == pytest.approx(0.19 * 2.5, abs=0.02)


def test_fine_threads_only_in_the_sizes_the_standards_list():
    # ISO 261 has M8x0.75 or M12x1, but ISO 8676 and its siblings do not: no catalogue part by that name
    for kind in ("hex_head_screw", "hex_head_bolt", "socket_head_cap_screw"):
        for size in ("M8x0.75", "M10x0.75", "M12x1", "M20x1", "M24x1.5"):
            with pytest.raises(ToolError, match="the standard does not"):
                part_spec({"type": kind, "size": size, "length": 60})
    with pytest.raises(ToolError, match="fine sizes of M12: M12x1.25, M12x1.5"):
        part_spec({"type": "hex_head_screw", "size": "M12x1", "length": 40})
    for kind in ("hex_nut", "lock_nut", "thin_nut"):
        with pytest.raises(ToolError, match="the standard does not"):
            part_spec({"type": kind, "size": "M16x1"})
        assert part_spec({"type": kind, "size": "M12x1.25"})["size"] == "M12x1.25"
    assert part_spec({"type": "hex_nut", "size": "M22x2"})["designation"] == "ISO 8673 M22x2"
    with pytest.raises(ToolError, match="the standard does not"):
        part_spec({"type": "threaded_rod", "size": "M10x0.75", "length": 100})
    assert part_spec({"type": "threaded_rod", "size": "M10x1.25", "length": 100})["pitch"] == 1.25
    assert part_spec({"type": "hex_head_screw", "size": "M20x2", "length": 60})["designation"] == "ISO 8676 M20x2x60"
    # a washer for any fine size is the washer of its diameter
    assert part_spec({"type": "washer", "size": "M12x1"})["size"] == "M12"
