"""Lead screw threads (Tr, ACME), thread chamfers and DIN 76 undercuts, spotfaces, hole patterns, toleranced holes
and the bolt_joint calculation (no FreeCAD needed)."""

import math

import pytest

from openfillet.tools import ToolError, build_registry
from openfillet.tools import bolt_calc as bc
from openfillet.tools import standards as st
from openfillet.tools import thread_geometry as tg
from openfillet.tools.hole_tools import pattern_positions, resolve_spec
from openfillet.tools.registry import validate
from openfillet.tools.thread_tools import ThreadSpec, chamfer_profile, din76_undercut, resolve_thread, undercut_profile


def _close(points, expected, tol=1e-6):
    assert len(points) == len(expected)
    for p, q in zip(points, expected):
        assert all(abs(a - b) < tol for a, b in zip(p, q)), (p, q)


# --------------------------------------------------------------------------------------------
# trapezoidal and ACME threads
# --------------------------------------------------------------------------------------------

def test_trapezoidal_sizes_and_profile():
    assert st.normalize_size("tr 16 x 4") == "Tr16x4" and st.thread_family("Tr16x4") == "Tr"
    assert st.pitch("Tr16x4") == 4 and st.nominal_diameter("Tr16x4") == 16 and not st.is_inch("Tr16x4")
    assert st.tap_drill("Tr16x4") == 12 and st.tap_drill_standard("Tr16x4") == "ISO 2904 minor diameter D1"
    prof = st.thread_profile("Tr16x4")
    assert prof == {"major": 16, "major_internal": 16.5, "pitch": 4, "pitch_diameter": 14, "minor_internal": 12,
                    "minor_external": 11.5, "angle": 30, "taper": 0}
    # 30 degree flanks: the crest flat of the screw is 0.366 P wide
    assert tg.tooth_width(prof, 8.0) == pytest.approx(4 * 0.5 * (1 - math.tan(math.radians(15))))
    assert st.trapezoidal_clearance(1.5) == 0.15 and st.trapezoidal_clearance(10) == 0.5
    for bad, msg in (("Tr16x5", "pitches 4, 2"), ("Tr15x4", "no Tr15"), ("Tr8x8(P2)", "starts=4")):
        with pytest.raises(ValueError, match=msg.replace("(", r"\(")):
            st.normalize_size(bad)
    assert st.is_lead_screw("Tr8x2") and not st.has_clearance("Tr8x2")
    with pytest.raises(ValueError, match="lead screw"):
        st.clearance("Tr8x2")


def test_trapezoidal_designations_and_multi_start():
    assert st.split_lead("Tr8x8(P2)") == ("Tr8x2", 4) and st.split_lead("M8") == ("M8", None)
    with pytest.raises(ValueError, match="whole number of pitches"):
        st.split_lead("Tr8x5(P2)")
    assert st.thread_designation("Tr40x7") == "Tr40x7-7H"
    assert st.thread_designation("Tr40x7", external=True, starts=2, left_hand=True) == "Tr40x14(P7)LH-7e"
    assert st.thread_label("Tr16x4") == "Tr16×4" and st.thread_label("Tr8x2", starts=4) == "Tr8×8(P2)"
    t = resolve_thread({"size": "Tr8x8(P2)", "modeled": True})
    assert (t.size, t.starts, t.lead) == ("Tr8x2", 4, 8)
    with pytest.raises(ToolError, match="4 starts, not 2"):
        resolve_thread({"size": "Tr8x8(P2)", "starts": 2})


def test_acme_threads():
    s = st.normalize_size("1-1/4-5 acme")
    assert s == "1 1/4-5 ACME" and st.thread_family(s) == "ACME" and st.is_inch(s)
    assert st.threads_per_inch(s) == 5 and st.nominal_diameter(s) == pytest.approx(31.75)
    assert st.thread_designation("1/2-10 ACME") == "1/2-10 ACME-2G"
    assert st.thread_designation("1/2-10 ACME", starts=2) == ".500-.100P-.200L (2 STARTS) ACME-2G"
    prof = st.thread_profile("1/2-10 ACME")
    assert prof["angle"] == 29 and prof["major_internal"] == pytest.approx(12.7 + 0.254)
    assert prof["minor_external"] == pytest.approx(12.7 - 2.54 - 0.254)
    with pytest.raises(ValueError, match="10 or 8 threads per inch"):
        st.normalize_size("1/2-12 ACME")


def test_lead_screw_nut_holes():
    spec = resolve_spec({"size": "Tr8x8(P2)", "depth": 10, "model_thread": True})
    assert spec.kind == "tapped" and spec.drill == 6 and spec.thread_starts == 4
    out = spec.summary()
    assert out["thread"]["designation"] == "Tr8x8(P2)-7H" and out["thread"]["lead"] == 8
    assert out["thread"]["major_diameter"] == 8.5 and out["callout"] == "Tr8×8(P2) ↧10"
    acme = resolve_spec({"size": "1/2-10 ACME", "through_all": True})
    assert acme.summary()["callout"] == "1/2-10 ACME-2G THRU" and acme.inch
    with pytest.raises(ToolError, match="lead screw thread; it has no clearance hole"):
        resolve_spec({"size": "Tr16x4", "kind": "clearance", "through_all": True})
    # the cutter sits just inside the bored core, so a bore at exactly D1 shares no face with it
    pts = tg.internal_cutter_profile(st.thread_profile("Tr16x4"))
    assert sorted({p[0] for p in pts})[1] == pytest.approx(6.0 - tg.CORE_INSET)


# --------------------------------------------------------------------------------------------
# chamfers and undercuts
# --------------------------------------------------------------------------------------------

def test_din76_undercut():
    u = din76_undercut("M10")
    assert u == {"standard": "DIN 76-1 form A", "groove_diameter": 7.7, "width": 5.2, "g1": 3.2, "radius": 0.8,
                 "interpolated": False}
    inch = din76_undercut("1/4-20 UNC")  # P = 1.27: between the 1.25 and 1.5 rows
    assert inch["interpolated"] and 4.4 < inch["width"] < 5.2
    for bad, msg in (("G1/2", "not G1/2"), ("Tr16x4", "not Tr16x4"), ("M2", "0.5 to 3 mm")):
        with pytest.raises(ToolError, match=msg):
            din76_undercut(bad)
    pts = undercut_profile(5.0, 7.7, 5.2, 25.0)
    assert pts[2] == (3.85, 25.0) and pts[3][1] == 25.0
    # the thread-side flank runs at 30 degrees from the radial plane
    (r0, z0), (r1, z1) = pts[0], pts[1]
    assert (z1 - z0) / (r0 - r1) == pytest.approx(math.tan(math.radians(30)))
    assert tg.area_and_moment(pts)[0] > 0 or tg.area_and_moment(pts)[0] < 0


def test_chamfer_profiles():
    spec = ThreadSpec("M10", "metric", 1.5, False, 0.0, None, "mm")
    pts, reach = chamfer_profile(spec, 5.0, internal=False)
    rc = (10 - 1.226869 * 1.5) / 2
    assert reach == pytest.approx(2 * rc)
    (a, b), (c, d) = pts[0], pts[2]
    assert (d - b) / (c - a) == pytest.approx(1.0)  # 45 degrees
    assert b + (rc - a) == pytest.approx(0.0, abs=1e-9)  # the hypotenuse passes through (rc, 0)
    inner, d_in = chamfer_profile(spec, 4.25, internal=True)
    assert d_in == 10
    with pytest.raises(ToolError, match="nothing to chamfer"):
        chamfer_profile(spec, 5.0, internal=True)


# --------------------------------------------------------------------------------------------
# spotfaces, tolerances and patterns
# --------------------------------------------------------------------------------------------

def test_spotface():
    spec = resolve_spec({"size": "M8", "head": "spotface", "through_all": True})
    out = spec.summary()
    assert out["head"] == {"type": "spotface", "diameter": 17, "depth": 0.5, "standard": "washer seat (ISO 7089 + 1 mm)"}
    assert out["callout"] == "Ø9 THRU ⌴SF Ø17 ↧0.5" and spec.head == "counterbore"
    deep = resolve_spec({"size": "M8", "head": "spotface", "head_depth": 1.5, "depth": 20})
    assert deep.summary()["head"]["depth"] == 1.5
    inch = resolve_spec({"size": "1/4-20", "head": "spotface", "head_diameter": 0.75, "units": "in", "through_all": True})
    assert inch.callout() == "Ø.281 THRU ⌴SF Ø.750 ↧.020"
    with pytest.raises(ToolError, match="no standard spotface for 1/4-20 UNC"):
        resolve_spec({"size": "1/4-20", "head": "spotface", "through_all": True})


def test_iso286_tolerance_on_plain_holes():
    spec = resolve_spec({"diameter": 6, "tolerance": "H7", "depth": 12})
    t = spec.summary()["tolerance"]
    assert t["class"] == "H7" and t["upper_deviation"] == 0.012 and t["lower_deviation"] == 0
    assert t["max_diameter"] == 6.012 and "ream" in t["process"] and spec.callout() == "Ø6 H7 ↧12"
    assert resolve_spec({"diameter": 20, "tolerance": "N7", "through_all": True}).summary()["tolerance"][
        "upper_deviation"] < 0
    assert resolve_spec({"diameter": 0.25, "units": "in", "tolerance": "H7", "through_all": True}).callout() == \
        "Ø.250 H7 THRU"
    for args, msg in (({"diameter": 6, "tolerance": "g6", "depth": 5}, "shaft class"),
                      ({"size": "M5", "tolerance": "H7", "through_all": True}, "applies to plain holes")):
        with pytest.raises(ToolError, match=msg):
            resolve_spec(args)


def test_bolt_circle_and_grid_patterns():
    circle = pattern_positions({"type": "bolt_circle", "center": [0, 0, 10], "radius": 40, "count": 4,
                                "start_angle": 45}, (0, 0, 1))
    c = 40 / math.sqrt(2)
    _close(circle, [[c, c, 10], [-c, c, 10], [-c, -c, 10], [c, -c, 10]])
    part = pattern_positions({"type": "bolt_circle", "center": [0, 0, 0], "diameter": 2, "count": 3, "angle": 90},
                             (0, 0, 1), "in")
    _close(part, [[25.4, 0, 0], [0, 25.4, 0], [-25.4, 0, 0]])
    # a face looking along +X: the reference direction is +Y, angles turn about +X
    _close(pattern_positions({"type": "bolt_circle", "center": [5, 0, 0], "radius": 10, "count": 2,
                              "start_angle": 90}, (1, 0, 0)), [[5, 0, 10], [5, 0, -10]])
    grid = pattern_positions({"type": "grid", "origin": [5, 5, 0], "count": [3, 2], "spacing": [10, 20]}, (0, 0, -1))
    _close(grid, [[5, 5, 0], [15, 5, 0], [25, 5, 0], [5, -15, 0], [15, -15, 0], [25, -15, 0]])
    _close(pattern_positions({"type": "grid", "origin": [0, 0, 0], "count": [2, 1], "spacing": 10, "angle": 90},
                             (0, 0, 1)), [[0, 0, 0], [0, 10, 0]])
    for bad, msg in (({"type": "spiral"}, "bolt_circle, grid"), ({"type": "bolt_circle", "center": [0, 0, 0],
                                                                 "count": 3}, "radius or diameter"),
                     ({"type": "grid", "origin": [0, 0, 0], "count": [2, 2]}, "spacing")):
        with pytest.raises(ToolError, match=msg):
            pattern_positions(bad, (0, 0, 1))
    reg = build_registry()
    args = validate(reg.get("hole").parameters, {"object": "B", "face": "Face6", "size": "M5", "through_all": True,
                                                 "pattern": {"type": "grid", "origin": [0, 0, 0], "count": [2, 2],
                                                             "spacing": 5}}, "")
    assert args["pattern"]["type"] == "grid"
    assert "spotface" in reg.get("hole").parameters["properties"]["head"]["enum"]
    assert {"chamfer", "undercut"} <= set(reg.get("thread").parameters["properties"])


# --------------------------------------------------------------------------------------------
# bolt_joint
# --------------------------------------------------------------------------------------------

@pytest.mark.parametrize("size,cls,fm,ma", [("M6", "8.8", 10.2, 10.1), ("M8", "8.8", 18.6, 24.6),
                                            ("M16", "8.8", 81.0, 206), ("M10", "10.9", 43.5, 71)])
def test_preload_and_torque_match_vdi_2230(size, cls, fm, ma):
    out = bc.preload(size, cls, head="hex")
    assert out["preload_kn"] == pytest.approx(fm, abs=0.15) and out["tightening_torque_nm"] == pytest.approx(ma, rel=0.01)
    assert out["stresses_mpa"]["equivalent"] == pytest.approx(0.9 * out["yield_strength_mpa"], rel=1e-3)
    assert sum(out["torque_split"].values()) == pytest.approx(1.0, abs=0.002)


def test_preload_options_and_errors():
    dry = bc.preload("M8", "8.8", friction=0.16)
    oiled = bc.preload("M8", "8.8")
    assert dry["preload_kn"] < oiled["preload_kn"] and dry["tightening_torque_nm"] > oiled["tightening_torque_nm"]
    assert bc.preload("M20", "8.8")["yield_strength_mpa"] == 660  # d > 16
    assert bc.preload("M10x1.25", "10.9")["preload_kn"] > bc.preload("M10", "10.9")["preload_kn"]
    for kw, msg in (({"property_class": "9.9"}, "unknown property class"), ({"friction": 0.5}, "friction must"),
                    ({"head": "pan"}, "head must")):
        with pytest.raises(ToolError, match=msg):
            bc.preload("M8", **kw)
    with pytest.raises(ToolError, match="metric screw threads"):
        bc.preload("1/4-20 UNC")


def test_thread_engagement():
    al = bc.engagement("M8", "8.8", 310, "aluminium", 10)
    assert al["minimum_engagement_mm"] == pytest.approx(8.2, abs=0.05) and al["bolt_breaks_first"]
    steel = bc.engagement("M8", "8.8", 470, "steel")
    assert steel["minimum_engagement_mm"] < al["minimum_engagement_mm"] and "0.8 d" in steel["note"]
    weak = bc.engagement("M8", "12.9", 250, "cast iron", 8)
    assert not weak["bolt_breaks_first"] and weak["strength_ratio"] < 1
    reg = build_registry()
    tool = reg.get("bolt_joint")
    assert not tool.mutates and tool.parameters["required"] == ["size"]
    out = tool.func(None, {"size": "M8", "property_class": "10.9", "tapped_material": "aluminium 6061",
                           "engagement": 12})
    assert out["engagement"]["tapped_material"].startswith("Aluminium 6061")
    assert out["engagement"]["tapped_tensile_strength_mpa"] == 310 and out["preload_kn"] > 25
    with pytest.raises(ToolError, match="give tapped_material"):
        tool.func(None, {"size": "M8", "engagement": 12})
