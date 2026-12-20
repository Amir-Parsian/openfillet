"""The thread tool's argument rules and the thread profiles (no FreeCAD needed)."""

import math

import pytest

from openfillet.tools import ToolError, build_registry
from openfillet.tools import standards as st
from openfillet.tools import thread_geometry as tg
from openfillet.tools.hole_tools import analytic_volume, resolve_spec
from openfillet.tools.thread_tools import callout, check_diameter, diameter_window, resolve_thread, sizes_for


def test_registered():
    tool = build_registry().get("thread")
    assert tool.mutates and not tool.risky and tool.category == "modify"
    assert tool.parameters["required"] == ["object", "face", "size"]
    props = tool.parameters["properties"]
    assert {"length", "start_face", "modeled", "clearance", "units", "label"} <= set(props)


def test_in_the_threads_group_of_the_lean_tool_set():
    from openfillet.agent.toolsets import group_of

    assert group_of("thread") == "threads" and group_of("hole") == ""


def test_resolve_thread():
    s = resolve_thread({"size": "m8"})
    assert (s.size, s.family, s.pitch, s.modeled, s.clearance, s.length) == ("M8", "metric", 1.25, False, 0.0, None)
    s = resolve_thread({"size": "1/4-20", "length": 0.5, "units": "in", "modeled": True, "clearance": 0.004})
    assert s.length == pytest.approx(12.7) and s.clearance == pytest.approx(0.1016) and s.inch
    for args, msg in [
        ({"size": "M7"}, "unknown size"),
        ({"size": "M8", "clearance": 0.2}, "only applies with modeled=true"),
        ({"size": "M3", "modeled": True, "clearance": 0.3}, "between 0 and 0.2 mm"),
        ({"size": "1/2 NPT", "modeled": True}, "taper pipe thread"),
        ({"size": "M8", "length": 0}, "length must be positive"),
        ({"size": "M8", "units": "cm"}, "unknown units"),
    ]:
        with pytest.raises(ToolError) as exc:
            resolve_thread(args)
        assert msg in str(exc.value), (args, str(exc.value))


def test_diameter_windows_and_suggestions():
    m8 = resolve_thread({"size": "M8"})
    lo, hi = diameter_window(m8, internal=False)
    assert lo == pytest.approx(7.75) and hi == pytest.approx(8.02)
    lo, hi = diameter_window(m8, internal=True)
    assert lo < st.tap_drill("M8") < hi < 8
    check_diameter(m8, 8.0, internal=False)
    check_diameter(m8, 6.8, internal=True)
    with pytest.raises(ToolError) as exc:
        check_diameter(m8, 10.0, internal=False, face="Face1 of Shaft")
    text = str(exc.value)
    assert "Face1 of Shaft is a dia 10 cylinder" in text and "M10" in text and "M10x1.25" in text
    with pytest.raises(ToolError) as exc:
        check_diameter(m8, 8.0, internal=True)
    assert "the tap drill is 6.8" in str(exc.value)
    assert "M10" in sizes_for(8.5, internal=True) and "M6" in sizes_for(6.0, internal=False)
    npt = resolve_thread({"size": "1/2 NPT"})
    check_diameter(npt, 0.840 * 25.4, internal=False)  # the pipe's outside diameter
    assert "G1/2" in sizes_for(20.955, internal=False)


def test_callouts():
    assert callout(resolve_thread({"size": "M8"}), False, 20, False) == "M8-6g × 20"
    assert callout(resolve_thread({"size": "M8x1"}), False, 12.5, False) == "M8×1-6g × 12.5"
    assert callout(resolve_thread({"size": "1/4-20"}), False, 19.05, False) == "1/4-20 UNC-2A × .75"
    assert callout(resolve_thread({"size": "G1/2"}), False, 15, False) == "G1/2A × 15"
    assert callout(resolve_thread({"size": "M8"}), True, 20, True) == "M8-6H THRU"


# ----------------------------------------------------------------------
# thread profiles
# ----------------------------------------------------------------------

def test_iso_cutter_profiles():
    prof = st.thread_profile("M10")
    P = 1.5
    assert tg.tooth_width(prof, 5.0) == pytest.approx(P / 8)  # crest flat of the bolt at the major diameter
    assert tg.tooth_width(prof, prof["minor_internal"] / 2) == pytest.approx(3 * P / 4)
    inner = tg.internal_cutter_profile(prof)
    assert max(r for r, _ in inner) == pytest.approx(5.0) and tg.profile_width(inner) == pytest.approx(0.75 * P)
    outer = tg.external_cutter_profile(prof, outer_radius=5.0)
    assert min(r for r, _ in outer) == pytest.approx(prof["minor_external"] / 2)
    assert tg.profile_width(outer) == pytest.approx(7 * P / 8)  # < P: consecutive turns never touch
    # a clearance moves the internal thread out and the external thread in
    loose = tg.internal_cutter_profile(prof, 0.2)
    assert max(r for r, _ in loose) == pytest.approx(5.2)
    assert min(r for r, _ in tg.external_cutter_profile(prof, 0.2)) == pytest.approx(prof["minor_external"] / 2 - 0.2)


def test_whitworth_profile():
    prof = st.thread_profile("G1/2")
    P = prof["pitch"]
    assert tg.tooth_width(prof, prof["major"] / 2) == pytest.approx(P / 6, rel=1e-3)
    assert tg.profile_width(tg.internal_cutter_profile(prof)) < P


def test_sweep_volume_is_pappus():
    square = [(1.0, -0.5), (2.0, -0.5), (2.0, 0.5), (1.0, 0.5)]
    assert tg.area_and_moment(square) == pytest.approx((1.0, 1.5))
    # one turn of a screw motion sweeps the same volume as one revolution
    assert tg.sweep_volume(square, 2.0, 2.0) == pytest.approx(2 * math.pi * 1.5)
    z0, height = tg.plan_sweep(square, 2.0, 0.0, 10.0)
    assert z0 == -2.0 and height == pytest.approx(11.5)
    lo, hi = tg.sweep_span(square, height)
    assert z0 + hi == pytest.approx(10.0)


# ----------------------------------------------------------------------
# the hole tool's rules for the new sizes
# ----------------------------------------------------------------------

def test_fine_and_large_inch_holes():
    s = resolve_spec({"size": "M8x1", "kind": "tapped", "depth": 12})
    assert s.drill == 7.0 and s.summary()["thread"] == {"designation": "M8x1-6H", "pitch": 1, "modeled": False,
                                                        "series": "ISO metric fine"}
    assert s.callout() == "M8×1 ↧12"
    s = resolve_spec({"size": "M8x1", "depth": 12})
    assert s.kind == "clearance" and s.drill == 9.0 and s.drill_standard == "ISO 273 normal"
    s = resolve_spec({"size": "1 1/4-7", "kind": "tapped", "depth": 40})
    assert s.drill_name == "1-7/64" and s.inch and s.summary()["thread"]["designation"] == "1 1/4-7 UNC-2B"
    with pytest.raises(ToolError, match="no clearance hole for 1 1/4-7 UNC"):
        resolve_spec({"size": "1 1/4-7", "depth": 40})


def test_pipe_thread_holes():
    s = resolve_spec({"size": "G1/4", "depth": 12})
    assert s.kind == "tapped" and s.drill == 11.8 and not s.taper and s.drill_standard == "ISO 228-1 tap drill"
    assert s.summary()["thread"] == {"designation": "G1/4", "pitch": round(25.4 / 19, 4), "modeled": False, "tpi": 19,
                                     "series": "G"}
    assert s.callout() == "G1/4 ↧12"
    s = resolve_spec({"size": "Rc1/2", "depth": 13.2})
    assert s.taper and s.top_diameter == 18.631 and s.bore_diameter_at(16) == pytest.approx(17.631)
    summary = s.summary()
    assert summary["thread"]["taper"] == "1:16" and summary["thread"]["gauge_length"] == 8.2
    assert summary["bore"] == {"diameter_at_face": 18.631, "diameter_at_depth": round(18.631 - 13.2 / 16, 4)}
    # the removed volume of a taper bore is a frustum
    R1, R2 = 18.631 / 2, (18.631 - 13.2 / 16) / 2
    assert analytic_volume(s) == pytest.approx(math.pi * 13.2 / 3 * (R1 * R1 + R1 * R2 + R2 * R2))
    s = resolve_spec({"size": "1/4 NPT", "depth": 0.4, "units": "in"})
    assert s.inch and s.drill_name == "7/16" and s.callout() == "Ø.438 ↧.40, 1/4-18 NPT ↧.40"
    for args, msg in [
        ({"size": "G1/4", "kind": "clearance", "depth": 5}, "no clearance hole"),
        ({"size": "R1/2", "depth": 5}, "a tapped hole for it is Rc1/2 (taper) or Rp1/2"),
        ({"size": "Rc1/2", "depth": 10, "model_thread": True}, "modeled threads are parallel threads only"),
        ({"size": "Rc1/2", "depth": 10, "drill_point": "angled"}, "flat bottom"),
        ({"size": "Rc1/2", "depth": 10, "head": "counterbore", "head_diameter": 18, "head_depth": 2},
         "larger than the bore at the face"),
    ]:
        with pytest.raises(ToolError) as exc:
            resolve_spec(args)
        assert msg in str(exc.value), (args, str(exc.value))


def test_modeled_thread_clearance():
    s = resolve_spec({"size": "M6", "kind": "tapped", "depth": 10, "model_thread": True, "thread_clearance": 0.15})
    t = s.summary()["thread"]
    assert t["modeled"] and t["clearance"] == 0.15 and t["major_diameter"] == 6.3 and t["minor_diameter"] == 5.3
    with pytest.raises(ToolError, match="only applies with model_thread"):
        resolve_spec({"size": "M6", "kind": "tapped", "depth": 10, "thread_clearance": 0.1})
    with pytest.raises(ToolError, match="between 0 and 0.4 mm"):
        resolve_spec({"size": "M6", "kind": "tapped", "depth": 10, "model_thread": True, "thread_clearance": 0.5})
    # thread_clearance follows units
    s = resolve_spec({"size": "1/4-20", "kind": "tapped", "depth": 0.5, "units": "in", "model_thread": True,
                      "thread_clearance": 0.005})
    assert s.thread_clearance == pytest.approx(0.127)


def test_core_band_opens_bores_and_turns_shafts_down():
    from openfillet.tools.thread_tools import _core_band

    plain = resolve_thread({"size": "M8", "modeled": True})
    loose = resolve_thread({"size": "M8", "modeled": True, "clearance": 0.1})
    # a bore narrower than the tap drill is opened up to it (plus the clearance)
    assert _core_band(plain, 3.0, True) == (2.9, pytest.approx(3.4))
    assert _core_band(loose, 3.0, True) == (2.9, pytest.approx(3.5))
    assert _core_band(plain, 3.4, True) is None
    # a shaft at the major diameter keeps its crests unless there is a clearance; a wider one is turned down
    assert _core_band(plain, 4.0, False) is None
    assert _core_band(loose, 4.0, False) == (pytest.approx(3.9), pytest.approx(4.1))
    assert _core_band(plain, 4.05, False) == (pytest.approx(4.0), pytest.approx(4.15))


# ----------------------------------------------------------------------
# left-hand and multi-start threads
# ----------------------------------------------------------------------

@pytest.mark.parametrize("size,external,lh,starts,want,label", [
    ("M8", False, True, 1, "M8-6H-LH", "M8-LH"),
    ("M8x1", True, True, 1, "M8x1-6g-LH", "M8×1-LH"),
    ("M16", False, False, 2, "M16xPh4P2-6H", "M16×Ph4P2"),
    ("M16x1.5", True, True, 2, "M16xPh3P1.5-6g-LH", "M16×Ph3P1.5-LH"),
    ("1/4-20", False, True, 1, "1/4-20 UNC-2B-LH", "1/4-20 UNC-LH"),
    ("1/4-20", True, False, 2, ".250-.050P-.100L (2 STARTS) UNC-2A", ".250-.050P-.100L (2 STARTS) UNC"),
    ("G1/2", True, True, 1, "G1/2A-LH", "G1/2-LH"),
    ("1/4 NPT", False, True, 1, "1/4-18 NPT-LH", "1/4-18 NPT-LH"),
])
def test_left_hand_and_multi_start_designations(size, external, lh, starts, want, label):
    assert st.thread_designation(size, external=external, left_hand=lh, starts=starts) == want
    assert st.thread_label(size, left_hand=lh, starts=starts) == label


def test_thread_options_are_validated():
    for size, starts, msg in [("G1/2", 2, "metric or Unified only"), ("M8", 5, "from 1 to 4"),
                              ("M8", 0, "from 1 to 4"), ("M8", 1.5, "whole number")]:
        with pytest.raises(ValueError) as exc:
            st.check_thread_options(size, False, starts)
        assert msg in str(exc.value)
    assert st.thread_lead("M16x1.5", 2) == 3.0
    with pytest.raises(ToolError) as exc:
        resolve_thread({"size": "G1/2", "starts": 2})
    assert "metric or Unified only" in str(exc.value)
    s = resolve_thread({"size": "M16x1.5", "starts": 2, "left_hand": True, "modeled": True})
    assert (s.lead, s.left_hand, s.starts) == (3.0, True, 2)
    assert callout(s, False, 30, False) == "M16×Ph3P1.5-6g-LH × 30"


def test_hole_left_hand_and_starts():
    spec = resolve_spec({"size": "M10", "kind": "tapped", "depth": 20, "left_hand": True, "starts": 2})
    t = spec.summary()["thread"]
    assert t["designation"] == "M10xPh3P1.5-6H-LH" and t["starts"] == 2 and t["lead"] == 3 and t["left_hand"]
    assert spec.callout() == "M10×Ph3P1.5-LH ↧20"
    plain = resolve_spec({"size": "M10", "kind": "tapped", "depth": 20}).summary()["thread"]
    assert "left_hand" not in plain and "starts" not in plain  # records of ordinary threads are unchanged
    inch = resolve_spec({"size": "1/4-20", "kind": "tapped", "depth": 0.5, "units": "in", "left_hand": True})
    assert "1/4-20 UNC-2B-LH" in inch.callout()
    for args, msg in [({"size": "M5", "depth": 5, "left_hand": True}, "kind='tapped'"),
                      ({"size": "G1/4", "kind": "tapped", "depth": 5, "starts": 3}, "metric or Unified only")]:
        with pytest.raises(ToolError) as exc:
            resolve_spec(args)
        assert msg in str(exc.value)


def test_handedness_probe_points():
    prof = st.thread_profile("M8")
    pts = tg.external_cutter_profile(prof, 0.0, outer_radius=4.0)
    r, zc = tg.handedness_probe(pts)
    assert min(p[0] for p in pts) < r < max(p[0] for p in pts) and abs(zc) < 1e-9
    probes = tg.handedness_points(pts, 1.25, -1.25, 20)
    (r1, z1), (r2, z2) = probes["right"], probes["left"]
    assert r1 == r2 and abs(abs(z1 - z2) % 1.25 - 0.625) < 1e-9  # half a pitch apart
    assert abs(z1 - (-1.25 + 10)) <= 0.625 + 1e-9  # near the middle of the sweep
    assert tg.start_phases(3) == [0.0, 120.0, 240.0]
