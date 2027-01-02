"""Extension and torsion springs: the numbers, against the formulas worked by hand (no FreeCAD needed).

The two inch examples are after Shigley's 10-6 and 10-8; their values have not been compared with the book."""

import math

import pytest

from openfillet.agent.toolsets import ON_REQUEST, group_of
from openfillet.tools import ToolError, build_registry
from openfillet.tools import springs as sp

INCH, LBF = 25.4, 4.44822


def test_extension_spring_rate_lengths_and_initial_tension():
    """After Shigley example 10-6: 0.035 in hard-drawn wire, 0.248 in outside, 12.17 body turns, 1.19 lbf initial
    tension, 5.25 lbf load. Na = 12.57 turns, k = 17.91 lbf/in, L0 = 0.817 in, y = 0.227 in (with moduli
    0.3 % from the table's here)."""
    out = sp.extension_design(0.035 * INCH, 0.213 * INCH, 12.17, "hard_drawn", 1.19 * LBF, load=5.25 * LBF)
    assert out["active_coils"] == pytest.approx(12.57, abs=0.01)
    assert out["rate_n_per_mm"] == pytest.approx(17.91 * LBF / INCH, rel=0.01)
    assert out["free_length"] == pytest.approx(0.817 * INCH, rel=0.002)
    assert out["working"]["deflection"] == pytest.approx(0.227 * INCH, rel=0.01)
    low, high = out["initial_tension_range_n"]
    assert low < 1.19 * LBF < high and "warnings" not in out
    # the hook is the weak point, in bending
    assert out["working"]["weakest"] == "hook_bending" and 1 < out["working"]["safety_factor"] < 1.5


def test_extension_spring_stresses_by_hand():
    out = sp.extension_design(1, 8, 20, initial_tension=5, load=30)
    k = 81000 / (8 * 8 ** 3 * (20 + 81.0 / 196.5))
    assert out["rate_n_per_mm"] == pytest.approx(k, rel=1e-4)
    assert out["working"]["length"] == pytest.approx(out["free_length"] + 25 / k, rel=1e-4)
    assert out["free_length"] == 35 and out["body_length"] == 21
    s = out["working"]["stress_mpa"]
    assert s["coils"] == pytest.approx((4 * 8 + 2) / (4 * 8 - 3) * 8 * 30 * 8 / math.pi, rel=1e-3)
    c2 = 2 * out["hook"]["bend_radius"]
    assert s["hook_torsion"] == pytest.approx((4 * c2 - 1) / (4 * c2 - 4) * 8 * 30 * 8 / math.pi, rel=1e-3)
    loop = out["hook"]["loop_radius"]
    c1 = 2 * loop
    bending = 30 * ((4 * c1 * c1 - c1 - 1) / (4 * c1 * (c1 - 1)) * 32 * loop / math.pi + 4 / math.pi)
    assert s["hook_bending"] == pytest.approx(bending, rel=1e-3)
    at_most = sp.extension_design(1, 8, 20, initial_tension=5, load=out["max_load_n"])
    assert at_most["working"]["safety_factor"] == pytest.approx(1, abs=1e-3)
    same = sp.extension_design(1, 8, 20, initial_tension=5, deflection=25 / k)
    assert same["working"]["force_n"] == pytest.approx(30, rel=1e-4)


def test_torsion_spring():
    """After Shigley example 10-8: 0.072 in music wire, 0.521 in mean diameter, 4.25 turns, two 1 in legs:
    Na = 4.657, k' = 29.2 lbf in per turn."""
    out = sp.torsion_design(0.072 * INCH, 0.521 * INCH, 4.25, INCH, INCH)
    assert out["active_turns"] == pytest.approx(4.657, abs=0.002)
    assert out["rate_nmm_per_turn"] == pytest.approx(29.2 * LBF * INCH, rel=0.005)
    d = 0.072 * INCH
    C = 0.521 / 0.072
    ki = (4 * C * C - C - 1) / (4 * C * (C - 1))
    work = sp.torsion_design(d, 0.521 * INCH, 4.25, INCH, INCH, moment=1000, pin_diameter=10)
    assert work["working"]["stress_mpa"] == pytest.approx(ki * 32 * 1000 / (math.pi * d ** 3), rel=1e-3)
    assert work["working"]["angle_deg"] == pytest.approx(1000 / out["rate_nmm_per_deg"], rel=1e-3)
    assert work["working"]["inner_diameter"] < work["inner_diameter"]  # it winds up
    assert work["working"]["body_length"] > work["body_length"]
    turned = sp.torsion_design(d, 0.521 * INCH, 4.25, INCH, INCH, angle=work["working"]["angle_deg"])
    assert turned["working"]["moment_nmm"] == pytest.approx(1000, rel=1e-3)
    limit = sp.torsion_design(d, 0.521 * INCH, 4.25, INCH, INCH, moment=out["max_moment_nmm"])
    assert limit["working"]["safety_factor"] == pytest.approx(1, abs=1e-3)


def test_warnings():
    def says(out, text):
        return any(text in w for w in out.get("warnings", []))

    assert says(sp.extension_design(1, 8, 20, initial_tension=100), "outside what is wound in")
    assert says(sp.extension_design(1, 8, 20, load=500), "above the allowable")
    assert says(sp.extension_design(1, 8, 20, initial_tension=8, load=2), "stay closed")
    assert says(sp.extension_design(1, 3, 20), "hard to coil")
    assert says(sp.torsion_design(1, 8, 5, 20, 20, moment=5000), "takes a set")
    assert says(sp.torsion_design(1, 8, 5, 20, 20, moment=100, pin_diameter=7), "grip the 7.0 mm pin")
    assert says(sp.torsion_design(1, 8, 5, 20, 20, moment=10, pin_diameter=6.8), "less than 10 %")
    assert says(sp.torsion_design(8, 50, 5, 20, 20), "tensile strength formula")


@pytest.mark.parametrize("call, message", [
    (lambda: sp.extension_design(1, 1.5, 10), "more than twice"),
    (lambda: sp.extension_design(1, 8, 0.5), "at least 1"),
    (lambda: sp.extension_design(1, 8, 10, load=1, deflection=1), "not both"),
    (lambda: sp.extension_design(1, 8, 10, material="lead"), "material is one of"),
    (lambda: sp.torsion_design(1, 8, 10, 0, 0), "leg lengths"),
    (lambda: sp.torsion_design(1, 8, 10, 5, 5, moment=-3), "wind tighter"),
])
def test_errors(call, message):
    with pytest.raises(ToolError, match=message):
        call()


def test_centre_line_and_hooks():
    pts = sp.helix_points(1, 8, 3.25)
    assert pts[0][2] == pytest.approx(-1.625) and pts[-1][2] == pytest.approx(1.625)
    assert all(math.hypot(x, y) == pytest.approx(4) for x, y, _ in pts)
    assert pts[0] == pytest.approx((pts[-1][0], -pts[-1][1], -pts[-1][2]))
    for index in (3, 4, 6, 8, 12, 20):
        bend, loop, straight = sp.hook_shape(sp.Wire(1, index, 0, 0, 0, 0, "", []))
        assert bend >= 1 and straight > 0 and loop >= index / 2


def test_tools_wait_for_load_tools():
    reg = build_registry()
    for name in ("extension_spring", "torsion_spring"):
        assert reg.get(name).mutates and group_of(name) == "engineering" and "engineering" in ON_REQUEST
