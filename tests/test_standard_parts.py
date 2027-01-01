"""Standard parts: the tables, the sizing rules of fasten and the gear geometry (no FreeCAD needed)."""

import math

import pytest

from openfillet.tools import ToolError, build_registry
from openfillet.tools import part_tables as pt
from openfillet.tools import standards
from openfillet.tools.registry import validate
from openfillet.tools.standard_parts import part_spec, summary

CBORE_M5 = {"kind": "clearance", "size": "M5", "drill_diameter": 5.5, "depth": "through_all",
            "head": {"type": "counterbore", "diameter": 10.0, "depth": 5.4, "standard": "ISO 4762"}}


def test_registered():
    reg = build_registry()
    add, fasten = reg.get("add_standard_part"), reg.get("fasten")
    assert add.mutates and fasten.mutates and not add.risky and not fasten.risky
    assert add.parameters["required"] == ["type"] and fasten.parameters["required"] == ["object"]
    assert add.parameters["properties"]["type"]["enum"] == pt.PART_TYPES
    assert fasten.parameters["properties"]["screw"]["enum"][0] == "auto"
    args = validate(add.parameters, {"type": "Socket_Head_Cap_Screw", "size": "m5", "length": "20"}, "")
    assert part_spec(args)["designation"] == "ISO 4762 M5x20"


@pytest.mark.parametrize("kind,size,length,head", [
    ("socket_head_cap_screw", "M3", 10, {"kind": "cylinder", "diameter": 5.5, "height": 3.0, "socket": 2.5}),
    ("socket_head_cap_screw", "M8", 30, {"kind": "cylinder", "diameter": 13.0, "height": 8.0, "socket": 6.0}),
    ("socket_head_cap_screw", "M24", 100, {"kind": "cylinder", "diameter": 36.0, "height": 24.0, "socket": 19.0}),
    ("hex_head_screw", "M10", 40, {"kind": "hex", "across_flats": 16.0, "height": 6.4}),
    ("hex_head_bolt", "M12", 60, {"kind": "hex", "across_flats": 18.0, "height": 7.5}),
    ("countersunk_screw", "M6", 20, {"kind": "countersunk", "diameter": 13.44, "height": 3.72, "socket": 4.0}),
    ("button_head_screw", "M4", 10, {"kind": "button", "diameter": 7.6, "height": 2.2, "socket": 2.5}),
])
def test_screw_dimensions_from_the_tables(kind, size, length, head):
    spec = pt.screw_spec(kind, size, length)
    assert spec["designation"] == "%s %sx%d" % (pt.STANDARD[kind], size, length)
    assert spec["diameter"] == standards.METRIC_COARSE[size][0] and spec["pitch"] == standards.METRIC_COARSE[size][1]
    for key, value in head.items():
        assert spec["head"][key] == pytest.approx(value) if isinstance(value, float) else spec["head"][key] == value


def test_socket_head_matches_the_hole_tables():
    # the counterbore the hole tool cuts takes the screw's head, with the allowance on top
    for size, (dk, k) in standards.SOCKET_HEAD.items():
        if size not in pt.SOCKET_HEAD_CAP:
            continue
        assert pt.SOCKET_HEAD_CAP[size][:2] == (dk, k)
        cb_d, cb_depth = standards.COUNTERBORE[size]
        assert cb_d > dk and 0.25 <= cb_depth - k <= 0.85
    # ISO 10642: k = (dk - d) / 2 for the 90 degree head, and the countersink is dk + 0.2 (rounded up)
    for size, (k, _s, _t, _lo, _hi) in pt.COUNTERSUNK.items():
        d, dk = standards.METRIC_COARSE[size][0], standards.COUNTERSUNK_HEAD[size]
        assert k == pytest.approx((dk - d) / 2.0, abs=0.01)
        assert 0.2 - 1e-9 <= standards.COUNTERSINK[size] - dk < 0.31


def test_sizes_cover_m2_to_m24():
    for kind in ("socket_head_cap_screw", "hex_head_screw"):
        sizes = pt.sizes_for(kind)
        assert sizes[0] == "M2" and sizes[-1] == "M24" and "M3.5" not in sizes
    assert pt.sizes_for("chamfered_washer")[0] == "M5"
    with pytest.raises(ValueError) as exc:
        pt.check_size("countersunk_screw", "M2")
    assert "ISO 10642 has no M2" in str(exc.value) and "M3, M4" in str(exc.value)
    with pytest.raises(ValueError) as exc:
        pt.metric_size("1/4-20")
    assert "metric only" in str(exc.value)


def test_lengths_follow_the_preferred_series():
    assert pt.screw_lengths("socket_head_cap_screw", "M5") == [8, 10, 12, 14, 16, 20, 25, 30, 35, 40, 45, 50]
    assert pt.screw_lengths("socket_head_cap_screw", "M2")[0] == 3
    with pytest.raises(ValueError) as exc:
        pt.screw_spec("socket_head_cap_screw", "M5", 22)
    assert "not 22 mm" in str(exc.value) and "20, 25" in str(exc.value)
    with pytest.raises(ValueError):
        pt.screw_spec("socket_head_cap_screw", "M5", None)
    assert pt.pick_length("socket_head_cap_screw", "M5", 14.1) == 16
    assert pt.pick_length("socket_head_cap_screw", "M5", 16) == 16
    with pytest.raises(ValueError):
        pt.pick_length("socket_head_cap_screw", "M5", 51)
    with pytest.raises(ValueError):
        pt.pick_length("socket_head_cap_screw", "M5", 13, at_most=12)


def test_thread_lengths():
    assert pt.thread_length("socket_head_cap_screw", "M5", 50) == 22
    assert pt.thread_length("socket_head_cap_screw", "M5", 16) == 16
    assert pt.thread_length("hex_head_bolt", "M10", 80) == 26  # 2d + 6
    assert pt.thread_length("hex_head_bolt", "M10", 150) == 32  # 2d + 12
    assert pt.thread_length("hex_head_screw", "M10", 80) == 80


def test_nuts_washers_pins_bearings_profiles():
    nut = pt.nut_spec("m8")
    assert (nut["across_flats"], nut["height"], nut["designation"]) == (13.0, 6.8, "ISO 4032 M8")
    assert nut["across_corners"] == pytest.approx(13 / math.cos(math.radians(30)))
    w = pt.washer_spec("M6")
    assert (w["inner_diameter"], w["outer_diameter"], w["thickness"], w["designation"]) == (6.4, 12.0, 1.6,
                                                                                          "ISO 7089 M6")
    assert pt.washer_spec("M10", chamfered=True)["designation"] == "ISO 7090 M10"
    with pytest.raises(ValueError):
        pt.washer_spec("M3", chamfered=True)
    pin = pt.dowel_spec("6", 20)
    assert pin["designation"] == "ISO 8734 6x20" and pin["diameter"] == 6
    with pytest.raises(ValueError) as exc:
        pt.dowel_spec(6, 100)
    assert "14, 16" in str(exc.value)
    with pytest.raises(ValueError):
        pt.dowel_spec(7, 20)
    b = pt.bearing_spec("608 2rs")
    assert (b["bore"], b["outer_diameter"], b["width"], b["designation"]) == (8, 22, 7, "608-2RS")
    assert pt.bearing_spec("6204")["outer_diameter"] == 47 and pt.bearing_spec("6305zz")["designation"] == "6305-ZZ"
    assert pt.bearing_spec("625")["bore"] == 5 and pt.bearing_spec("6300")["width"] == 11
    with pytest.raises(ValueError):
        pt.bearing_spec("6211")
    prof = pt.tslot_spec("2020", 300)
    assert prof["size"] == "20x20" and prof["slot_width"] == 6.2 and prof["designation"].endswith("L=300")


def _area(points):
    return 0.5 * sum(x1 * y2 - x2 * y1 for (x1, y1), (x2, y2) in zip(points, points[1:] + points[:1]))


def test_tslot_outline():
    for key, (a, w, t, W, D, bore) in pt.TSLOT.items():
        pts = pt.tslot_outline(a, w, t, W, D)
        assert len(pts) == 4 * 11
        xs, ys = [p[0] for p in pts], [p[1] for p in pts]
        assert (min(xs), max(xs), min(ys), max(ys)) == (-a / 2, a / 2, -a / 2, a / 2)
        area = _area(pts)
        assert 0 < area < a * a  # counter-clockwise, with the slots taken out
        # the slot opening on the +X face is w wide
        opening = sorted(p[1] for p in pts if p[0] == a / 2 and abs(p[1]) < a / 2)
        assert opening[-1] - opening[0] == pytest.approx(w)
    # 20 x 20: about 0.56 kg/m of aluminium (real B-type profiles are hollower: about 0.5 kg/m)
    area = _area(pt.tslot_outline(*pt.TSLOT["20x20"][:5])) - math.pi * 2.1 ** 2
    assert 180 < area < 230


# --------------------------------------------------------------------------------------------
# fasten: which screw, where, how long
# --------------------------------------------------------------------------------------------

def test_counterbored_through_hole_into_the_part_below():
    plan = pt.fastener_stack(CBORE_M5, "socket_head_cap_screw", "M5", exit_depth=12.0)
    assert plan["seat"] == 5.4 and plan["bearing"] == 5.4 and plan["grip"] == pytest.approx(6.6)
    # 6.6 mm clamped + 7.5 mm (1.5 d) engagement: 14.1 -> 16
    assert plan["needed"] == pytest.approx(14.1) and plan["length"] == 16 and plan["tip"] == pytest.approx(21.4)
    assert "head_washer" not in plan


def test_counterbore_with_nut_and_washers():
    plan = pt.fastener_stack(CBORE_M5, "socket_head_cap_screw", "M5", exit_depth=12.0, nut=True, washer=True)
    assert plan["nut_washer"] == 12.0 and plan["nut"] == 13.0  # ISO 7089 M5 is 1 mm thick
    # 13 + 4.7 nut + 2 x 0.8 pitch - 5.4 seat = 13.9
    assert plan["needed"] == pytest.approx(13.9) and plan["length"] == 14
    assert any("does not fit the counterbore" in n for n in plan["notes"])  # no washer in the counterbore


def test_plain_face_washer_under_the_head():
    hole = {"kind": "clearance", "size": "M6", "drill_diameter": 6.6, "depth": "through_all"}
    plan = pt.fastener_stack(hole, "hex_head_screw", "M6", exit_depth=10.0, washer=True, nut=True)
    assert plan["head_washer"] == pytest.approx(-1.6) and plan["bearing"] == pytest.approx(-1.6)
    assert plan["length"] == pt.pick_length("hex_head_screw", "M6", plan["needed"])
    assert plan["needed"] == pytest.approx(10 + 1.6 + 5.2 + 2 * 1.0 + 1.6)


def test_countersunk_seat_and_length():
    hole = {"kind": "clearance", "size": "M4", "drill_diameter": 4.5, "depth": "through_all",
            "head": {"type": "countersink", "diameter": 9.2, "angle": 90}}
    plan = pt.fastener_stack(hole, "countersunk_screw", "M4", exit_depth=8.0, engagement=4.0)
    assert plan["seat"] == pytest.approx(0.12) and plan["countersunk"]  # (9.2 - 8.96) / 2 below the face
    assert plan["length"] == 12 and plan["needed"] == pytest.approx(8 + 4 - 0.12)
    with pytest.raises(ValueError) as exc:
        pt.fastener_stack(hole, "socket_head_cap_screw", "M4", exit_depth=8.0)
    assert "countersunk screw" in str(exc.value)
    with pytest.raises(ValueError) as exc:
        pt.fastener_stack(CBORE_M5, "countersunk_screw", "M5", exit_depth=12.0)
    assert "needs a countersunk hole" in str(exc.value)
    odd = dict(hole, head={"type": "countersink", "diameter": 9.2, "angle": 82})
    with pytest.raises(ValueError):
        pt.fastener_stack(odd, "countersunk_screw", "M4", exit_depth=8.0)


def test_tapped_holes():
    hole = {"kind": "tapped", "size": "M5", "drill_diameter": 4.2, "depth": 12.0, "thread_depth": 10.0}
    plan = pt.fastener_stack(hole, "socket_head_cap_screw", "M5", None, grip=6.0)
    assert plan["bearing"] == -6.0 and plan["engagement"] == 7.5 and plan["length"] == 14
    short = dict(hole, depth=6.0, thread_depth=5.0)
    plan = pt.fastener_stack(short, "socket_head_cap_screw", "M5", None, grip=5.0)
    assert plan["engagement"] == 5.0 and plan["length"] == 10 and plan["tip"] <= 5.0 + 1e-9
    with pytest.raises(ValueError) as exc:
        pt.fastener_stack(short, "socket_head_cap_screw", "M5", None, grip=5.0, length=12)
    assert "too long" in str(exc.value)
    with pytest.raises(ValueError):
        pt.fastener_stack(hole, "socket_head_cap_screw", "M4", None, grip=5.0)  # tapped M5, not M4
    plan = pt.fastener_stack(hole, "socket_head_cap_screw", "M5", None)
    assert any("grip" in n for n in plan["notes"])


def test_holes_a_screw_cannot_use():
    blind = {"kind": "clearance", "size": "M5", "drill_diameter": 5.5, "depth": 8.0}
    with pytest.raises(ValueError) as exc:
        pt.fastener_stack(blind, "socket_head_cap_screw", "M5", None)
    assert "blind" in str(exc.value)
    small = dict(CBORE_M5, drill_diameter=4.8)
    with pytest.raises(ValueError):
        pt.fastener_stack(small, "socket_head_cap_screw", "M5", 12.0)
    hexhole = {"kind": "clearance", "size": "M5", "drill_diameter": 5.5, "depth": "through_all",
               "head": {"type": "counterbore", "diameter": 8.5, "depth": 4.0}}
    with pytest.raises(ValueError) as exc:
        pt.fastener_stack(hexhole, "hex_head_screw", "M5", 12.0)
    assert "does not fit" in str(exc.value)


# --------------------------------------------------------------------------------------------
# gears
# --------------------------------------------------------------------------------------------

def test_gear_dimensions():
    g = pt.gear_spec(2, 20)
    assert g["pitch_diameter"] == 40 and g["tip_diameter"] == 44 and g["root_diameter"] == 35
    assert g["base_diameter"] == pytest.approx(40 * math.cos(math.radians(20)))
    assert g["tooth_thickness"] == pytest.approx(math.pi)  # half the circular pitch
    assert g["face_width"] == 20 and "undercut_warning" not in g
    assert "undercut_warning" in pt.gear_spec(1, 12)
    assert "not an ISO 54" in pt.gear_spec(1.1, 30)["note"]
    for bad in (dict(module=0, teeth=20), dict(module=1, teeth=4), dict(module=1, teeth=20, pressure_angle=45),
                dict(module=1, teeth=20, bore=19), dict(module=1, teeth=20, hub_diameter=10)):
        with pytest.raises(ValueError):
            pt.gear_spec(**bad)


def test_involute_flank_has_the_tooth_thickness_at_the_pitch_circle():
    for z, alpha in ((12, 20), (20, 20), (57, 20), (30, 14.5), (25, 25)):
        g = pt.gear_spec(1.5, z, alpha)
        tooth = pt.gear_tooth(g, samples=400)
        r = g["pitch_diameter"] / 2
        # angle of the lower flank where it crosses the pitch circle
        pts = tooth["flank"]
        for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
            r0, r1 = math.hypot(x0, y0), math.hypot(x1, y1)
            if r0 <= r <= r1:
                f = (r - r0) / (r1 - r0)
                ang = -math.atan2(y0 + f * (y1 - y0), x0 + f * (x1 - x0))
                break
        assert 2 * r * ang == pytest.approx(math.pi * 1.5 / 2, rel=1e-4)
        rs = [math.hypot(x, y) for x, y in pts]
        assert rs[-1] == pytest.approx(g["tip_diameter"] / 2) and rs == sorted(rs)
        assert tooth["radial"] == (g["root_diameter"] < g["base_diameter"])


def _gear_polygon(g, center=(0.0, 0.0), rotation=0.0, samples=40):
    """The gear outline as a dense polygon (flanks, tip and root arcs)."""
    tooth = pt.gear_tooth(g, samples)
    z, rf, ra, psi = g["teeth"], tooth["rf"], tooth["ra"], tooth["psi_base"]
    lower = tooth["flank"]
    one = []
    if tooth["radial"]:
        one.append((rf * math.cos(psi), -rf * math.sin(psi)))
    one += lower
    tip_lo, tip_hi = math.atan2(lower[-1][1], lower[-1][0]), -math.atan2(lower[-1][1], lower[-1][0])
    one += [(ra * math.cos(tip_lo + (tip_hi - tip_lo) * i / 8.0), ra * math.sin(tip_lo + (tip_hi - tip_lo) * i / 8.0))
            for i in range(1, 8)]
    one += [(x, -y) for x, y in reversed(lower)]
    if tooth["radial"]:
        one.append((rf * math.cos(psi), rf * math.sin(psi)))
    start = math.atan2(one[-1][1], one[-1][0])
    end = 2 * math.pi / z + math.atan2(one[0][1], one[0][0])
    one += [(rf * math.cos(start + (end - start) * i / 8.0), rf * math.sin(start + (end - start) * i / 8.0))
            for i in range(1, 8)]
    out = []
    for k in range(z):
        a = rotation + 2 * math.pi * k / z
        c, s = math.cos(a), math.sin(a)
        out += [(center[0] + x * c - y * s, center[1] + x * s + y * c) for x, y in one]
    return out


def _inside(point, poly):
    x, y = point
    inside = False
    for (x1, y1), (x2, y2) in zip(poly, poly[1:] + poly[:1]):
        if (y1 > y) != (y2 > y) and x < x1 + (y - y1) * (x2 - x1) / (y2 - y1):
            inside = not inside
    return inside


def _depth_inside(points, poly, center, rf):
    """How far the deepest point of ``points`` inside ``poly`` lies inside (distance to the polygon)."""
    worst = 0.0
    for p in points:
        if math.hypot(p[0] - center[0], p[1] - center[1]) < rf or not _inside(p, poly):
            continue
        d = min(_seg_dist(p, a, b) for a, b in zip(poly, poly[1:] + poly[:1]))
        worst = max(worst, d)
    return worst


def _seg_dist(p, a, b):
    ax, ay, bx, by = a[0], a[1], b[0], b[1]
    dx, dy = bx - ax, by - ay
    t = max(0.0, min(1.0, ((p[0] - ax) * dx + (p[1] - ay) * dy) / (dx * dx + dy * dy or 1.0)))
    return math.hypot(p[0] - ax - t * dx, p[1] - ay - t * dy)


@pytest.mark.parametrize("z1,z2,direction,turn", [(20, 31, 0, 0), (17, 40, 37, 0), (24, 24, 90, 3.0), (31, 18, 200, 7.0)])
def test_meshing_gears_do_not_overlap(z1, z2, direction, turn):
    m = 2.0
    g1, g2 = pt.gear_spec(m, z1), pt.gear_spec(m, z2)
    dist, theta = pt.mesh_placement(g1, g2, direction)
    assert dist == pytest.approx(m * (z1 + z2) / 2)
    c2 = (dist * math.cos(math.radians(direction)), dist * math.sin(math.radians(direction)))
    # turn the pair through part of a tooth: the gears roll on each other without overlapping
    rot1 = math.radians(turn)
    rot2 = math.radians(theta) - rot1 * z1 / z2
    p1 = _gear_polygon(g1, rotation=rot1)
    p2 = _gear_polygon(g2, c2, rotation=rot2)
    assert _depth_inside(p2, p1, (0, 0), g1["root_diameter"] / 2) < 0.002 * m
    assert _depth_inside(p1, p2, c2, g2["root_diameter"] / 2) < 0.002 * m
    # out of phase by half a tooth they would collide deeply
    bad = _gear_polygon(g2, c2, rotation=rot2 + math.pi / z2)
    assert _depth_inside(bad, p1, (0, 0), g1["root_diameter"] / 2) > 0.2 * m


def test_mesh_needs_the_same_module_and_pressure_angle():
    with pytest.raises(ValueError):
        pt.mesh_placement(pt.gear_spec(2, 20), pt.gear_spec(1.5, 20), 0)
    with pytest.raises(ValueError):
        pt.mesh_placement(pt.gear_spec(2, 20), pt.gear_spec(2, 20, 25), 0)


def test_rack_outline_and_mesh_offset():
    rack = pt.rack_spec(2, 10)
    assert rack["length"] == pytest.approx(20 * math.pi) and rack["height"] == pytest.approx(6.5)
    pts = pt.rack_outline(rack)
    assert _area(pts) > 0 and len(pts) == 4 + 4 * 10
    ys = sorted({p[1] for p in pts})
    assert ys == [-6.5, -2.5, 2.0]
    # tooth flanks at the pressure angle, tooth thickness p/2 on the pitch line (y = 0)
    root, tip = pts[3], pts[4]
    assert (root[1], tip[1]) == (-2.5, 2.0)
    assert abs(root[0] - tip[0]) == pytest.approx(4.5 * math.tan(math.radians(20)))
    dist, x = pt.rack_mesh_offset(pt.gear_spec(2, 20), rack, 0)
    assert dist == 20 and x == pytest.approx(5 * rack["pitch"])  # a rack space at the contact point
    with pytest.raises(ValueError):
        pt.rack_spec(2, 0)


# --------------------------------------------------------------------------------------------
# the tool's argument handling
# --------------------------------------------------------------------------------------------

def test_part_spec_errors_name_what_to_give():
    with pytest.raises(ToolError) as exc:
        part_spec({"type": "hex_nut"})
    assert "needs size" in str(exc.value)
    with pytest.raises(ToolError) as exc:
        part_spec({"type": "socket_head_cap_screw", "size": "M5"})
    assert "8, 10, 12" in str(exc.value)
    with pytest.raises(ToolError) as exc:
        part_spec({"type": "spur_gear", "module": 1})
    assert "module and teeth" in str(exc.value)
    with pytest.raises(ToolError):
        part_spec({"type": "sprocket"})
    s = summary(part_spec({"type": "ball_bearing", "size": "6204-2RS"}))
    assert s == {"designation": "6204-2RS", "standard": "ISO 15", "size": "6204-2RS", "bore": 20.0,
                 "outer_diameter": 47.0, "width": 14.0}


def test_default_materials():
    assert pt.default_material("socket_head_cap_screw") == "steel"
    assert pt.default_material("tslot_profile") == "aluminium"


def test_material_starts_under_a_spotface():
    from openfillet.tools.standard_parts import _material_start

    spot = {"head": {"type": "spotface", "diameter": 17.0, "depth": 2.0}}
    assert _material_start(spot, 5.0) == 2.0  # inside the spotface: under its floor
    assert _material_start(spot, 9.0) == 0.0  # outside it: on the face
    cbore = {"head": {"type": "counterbore", "diameter": 11.0, "depth": 6.4}}
    assert _material_start(cbore, 3.0) == 6.4
