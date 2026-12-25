"""The turning axis of a part described face by face (turning.analyse) and the turning cost
(costing.turning, costing.bar_size), without FreeCAD."""

import math

import pytest

from openfillet.tools import costing, turning

Z = (0.0, 0.0, 1.0)
O = (0.0, 0.0, 0.0)


def cyl(r, h, axis=Z, center=O, edges=()):
    return {"kind": "cylinder", "area": 2 * math.pi * r * h, "axis": axis, "center": center, "edges": list(edges)}


def disc(r, z=0.0, circles=None, other=False, edges=()):
    return {"kind": "plane", "area": math.pi * r * r, "axis": Z,
            "circles": [((0.0, 0.0, z), Z)] if circles is None else circles, "other_edges": other,
            "edges": list(edges)}


def test_a_cylinder_is_turned_about_its_axis():
    out = turning.analyse([cyl(10, 50, edges="ab"), disc(10, 0, edges="a"), disc(10, 50, edges="b")])
    assert out["turned"] and out["share"] == pytest.approx(1.0)
    assert out["direction"] == pytest.approx(Z) and out["features"] == 0 and out["other_faces"] == []


def test_the_axis_turning_the_most_surface_wins_and_negative_axes_are_the_same_line():
    faces = [cyl(10, 50, axis=(0, 0, -1)), cyl(15, 10), disc(15), disc(10, 50),
             cyl(2, 20, axis=(1, 0, 0), center=(0, 0, 25), edges="x"),  # a cross hole
             {"kind": "plane", "area": 100.0, "axis": (0, 1, 0), "edges": "xy"}]  # a flat next to it
    out = turning.analyse(faces)
    assert out["direction"] == pytest.approx(Z) and out["turned_faces"] == [0, 1, 2, 3]
    assert out["other_faces"] == [4, 5] and out["features"] == 1  # they share an edge: one feature
    total = sum(f["area"] for f in faces)
    assert out["share"] == pytest.approx(out["turned_area"] / total) and out["other_area"] == pytest.approx(
        faces[4]["area"] + 100.0)


def test_plane_faces_count_only_when_their_outer_edge_is_round_about_the_axis():
    off = disc(10, circles=[((5.0, 0.0, 0.0), Z)])  # a boss off the axis
    lined = disc(10, other=True)  # a face with a straight edge (a flat cut into it)
    bare = disc(10, circles=[])
    tilted = dict(disc(10), axis=(1, 0, 0))
    out = turning.analyse([cyl(10, 1), off, lined, bare, tilted, disc(10)])
    assert out["turned_faces"] == [0, 5] and out["features"] == 4  # no shared edges: four features


def test_spheres_tori_and_cones_on_the_axis():
    faces = [{"kind": "sphere", "area": 50.0, "center": (0, 0, 5)},
             {"kind": "sphere", "area": 50.0, "center": (3, 0, 5)},
             {"kind": "torus", "area": 20.0, "axis": Z, "center": (0, 0, 2)},
             {"kind": "cone", "area": 30.0, "axis": (0, 0, -1), "center": (0, 0, 9)},
             {"kind": "revolution", "area": 10.0, "axis": Z, "center": (0, 0, -4)}]
    out = turning.analyse(faces)
    assert out["turned_faces"] == [0, 2, 3, 4] and out["share"] == pytest.approx(110.0 / 160.0)


def test_no_revolved_face_or_too_little_is_not_turned():
    box = [{"kind": "plane", "area": 100.0, "axis": a, "other_edges": True} for a in ((1, 0, 0), (0, 1, 0), Z)]
    assert turning.analyse(box) == {"share": 0.0, "turned": False}
    out = turning.analyse(box + [cyl(1, 10)])  # a small bore through a block
    assert not out["turned"] and out["share"] < turning.TURNED_SHARE and out["features"] == 3


def test_distance_to_line():
    assert turning.distance_to_line((3, 4, 7), O, Z) == pytest.approx(5.0)


def test_bar_size():
    assert costing.bar_size(31) == 32 and costing.bar_size(32) == 32 and costing.bar_size(2) == 3
    assert costing.bar_size(201) == 210 and costing.bar_size(250) == 250
    assert costing.BAR_SIZES == sorted(costing.BAR_SIZES)


def test_turning_cost():
    r = costing.rates()
    volume = math.pi * (100 * 50 + 225 * 10)
    out = costing.turning(volume, 60, 30, 5000.0, 0.0, 0, 7850.0, 1.6, "steel", r, [1, 10], turned_share=1.0)
    d = out["details"]
    assert out["process"] == "cnc_turning" and d["bar_diameter_mm"] == 32 and d["bar_length_mm"] == 63
    bar = math.pi / 4 * 32 ** 2 * 63
    minutes = (bar - volume) / 1000 / 20 + 5000 / 100 / 30
    assert d["turning_minutes"] == pytest.approx(minutes, abs=0.051) and d["turned_share"] == 1.0
    assert out["per_part_costs"] == {"material": pytest.approx(bar * 7850e-9 * 1.6, abs=0.01),
                                     "lathe_time": pytest.approx((minutes + 0.5) / 60 * 55, abs=0.01)}
    assert out["per_batch_costs"] == {"programming": 30.0, "lathe_setup": 35.0}
    assert set(out["rates"]) == {"lathe_rate", "turning_setup", "turning_programming", "bar_allowance",
                                 "part_off_mm", "bar_minutes"}
    assert out["notes"] == []


def test_turning_features_big_bars_and_waste():
    r = costing.rates({"feature_minutes": 2})
    out = costing.turning(1000.0, 20, 250, 9000.0, 600.0, 3, 2700.0, 7.0, "aluminium", r, [1])
    d = out["details"]
    assert d["bar_diameter_mm"] == 260 and d["features"] == 3
    mill = 600 / 100 / 30 + 3 * 2
    assert d["milling_minutes"] == pytest.approx(mill, abs=0.051)
    assert out["per_part_costs"]["milling"] == pytest.approx((mill + 2) / 60 * 60, abs=0.01)
    assert out["per_batch_costs"]["milling_setup"] == 40.0 and "feature_minutes" in out["rates"]
    text = " ".join(out["notes"])
    assert "live tooling" in text and "sawn blank" in text and "turned away" in text


def test_turning_rates_by_class():
    rates = [costing.TURNING[c][0] for c in ("aluminium", "steel", "stainless steel", "titanium")]
    assert rates == sorted(rates, reverse=True)
    assert all(costing.TURNING[c][0] >= costing.REMOVAL[c][0] for c in costing.REMOVAL)  # not slower
    assert set(costing.TURNING) == set(costing.REMOVAL)
