"""fatigue_check: endurance limit, notch factors, mean stress criteria, life and damage (no FreeCAD needed)."""

import json
import math

import pytest

from openfillet.llm.types import ToolCall
from openfillet.tools import ToolError, build_registry
from openfillet.tools import fatigue as fa

KPSI = 6.894757
LBF_IN = 0.1129848  # N·m


def test_endurance_limit_estimates():
    steel = fa.fatigue_material("S355")
    assert (steel["tensile"], steel["yield"], steel["specimen"]) == (470, 355, 235.0)
    assert steel["limit"] and steel["knee"] == 1e6
    # the steel rule stops at 700 MPa; the table's yield does not belong to a given tensile strength
    strong = fa.fatigue_material("steel", tensile=1600)
    assert strong["specimen"] == 700.0 and strong["yield"] is None and "1600 MPa" in strong["name"]
    assert any("yield_mpa" in n for n in strong["notes"])
    assert fa.fatigue_material("steel", tensile=1000, yield_=800)["yield"] == 800
    # aluminium has no endurance limit: measured strengths at 5e8 cycles, or 0.4 Rm up to 130 MPa
    al = fa.fatigue_material("6061")
    assert al["specimen"] == 96.5 and not al["limit"] and al["knee"] == 5e8 and "ASM" in al["basis"]
    assert fa.fatigue_material("aluminium", tensile=250)["specimen"] == pytest.approx(100.0)
    assert fa.fatigue_material("aluminium", tensile=500)["specimen"] == 130.0
    assert fa.fatigue_material("cast iron")["specimen"] == pytest.approx(100.0)
    assert fa.fatigue_material("brass")["specimen"] == 100.0
    assert fa.fatigue_material("Ti-6Al-4V")["specimen"] == 510.0
    assert fa.fatigue_material("S235", endurance=150)["basis"] == "given"
    for kw, msg in (({"name": "PLA"}, "plastics"), ({"name": "X153CrMoV12"}, "kind of metal"),
                    ({"name": "S235", "endurance": 400}, "below the tensile"),
                    ({"name": "S235", "tensile": -1}, "positive")):
        with pytest.raises(ToolError, match=msg):
            fa.fatigue_material(**kw)
    assert fa.fatigue_material("PLA", endurance=12)["specimen"] == 12


def test_marin_factors():
    # Shigley example 6-3: machined, Sut = 520 MPa -> ka = 4.51 * 520^-0.265 = 0.86
    assert fa.surface_factor("machined", 520) == pytest.approx(0.86, abs=0.005)
    assert fa.surface_factor("ground", 520) == pytest.approx(1.58 * 520 ** -0.085)
    assert fa.surface_factor("hot_rolled", 520) < fa.surface_factor("machined", 520) < 1
    assert fa.surface_factor("forged", 1400) == pytest.approx(0.20, abs=0.01)
    assert fa.surface_factor("polished", 520) == 1 and fa.surface_factor("forged", 250, "cast iron") == 1
    assert fa.surface_factor("ground", 100) == 1  # never above 1
    with pytest.raises(ToolError, match="surface is one of"):
        fa.surface_factor("rusty", 500)
    # Shigley example 6-4: 32 mm rotating shaft -> kb = 0.86
    assert fa.size_factor(32) == pytest.approx(0.86, abs=0.005)
    assert fa.size_factor(2) == 1 and fa.size_factor(None) == 1
    assert fa.size_factor(100) == pytest.approx(1.51 * 100 ** -0.157) and fa.size_factor(300) == 0.6
    assert fa.size_factor(51) == pytest.approx(fa.size_factor(51.001), abs=0.01)
    assert fa.life_fraction(400) == 0.9 and fa.life_fraction(100 * KPSI) == pytest.approx(0.849, abs=0.002)
    assert fa.life_fraction(200 * KPSI) == fa.life_fraction(2000) == pytest.approx(0.776, abs=0.002)
    assert fa.life_fraction(700, "aluminium") == 0.9


def test_shoulder_stress_concentration():
    # Shigley table 7-1 (first estimates for D/d about 1.2 to 1.5): sharp fillet r/d = 0.02 and well rounded 0.1
    for load, ratio, sharp, rounded in (("bending", 1.5, 2.7, 1.7), ("torsion", 1.33, 2.2, 1.5),
                                        ("axial", 1.5, 3.0, 1.9)):
        assert fa.shoulder_kt(load, 20, 20 * ratio, 0.4) == pytest.approx(sharp, rel=0.06)
        assert fa.shoulder_kt(load, 20, 20 * ratio, 2.0) == pytest.approx(rounded, rel=0.04)
    # Shigley example 7-2: D/d = 1.2, r/d = 0.1 -> Kt = 1.6 in bending, 1.35 in torsion
    assert fa.shoulder_kt("bending", 25, 30, 2.5) == pytest.approx(1.6, abs=0.02)
    assert fa.shoulder_kt("torsion", 25, 30, 2.5) == pytest.approx(1.35, abs=0.03)
    # between the charts' curves, and towards a plain bar
    mid = fa.shoulder_kt("bending", 20, 27, 2)
    assert fa.shoulder_kt("bending", 20, 24, 2) < mid < fa.shoulder_kt("bending", 20, 30, 2)
    assert 1 < fa.shoulder_kt("bending", 20, 20.1, 0.05) < fa.shoulder_kt("bending", 20, 20.2, 0.05)
    assert fa.shoulder_kt("bending", 20, 200, 2) == fa.shoulder_kt("bending", 20, 120, 2)
    # a larger fillet always helps
    for load in ("bending", "torsion", "axial"):
        kts = [fa.shoulder_kt(load, 20, 30, rad) for rad in (0.2, 0.5, 1, 2, 4)]
        assert kts == sorted(kts, reverse=True) and kts[-1] >= 1
    with pytest.raises(ToolError, match="does not fit"):
        fa.shoulder_kt("bending", 20, 22, 2)
    with pytest.raises(ToolError, match="larger than diameter"):
        fa.shoulder_kt("bending", 20, 20, 1)


def test_notch_sensitivity():
    # Shigley example 6-6: Sut = 690 MPa, r = 3 mm -> q = 0.84
    assert fa.notch_sensitivity(3, 690, "steel") == pytest.approx(0.84, abs=0.01)
    # torsion is as bending of a steel 20 kpsi stronger
    assert fa.notch_sensitivity(3, 690, "steel", torsion=True) == pytest.approx(
        fa.notch_sensitivity(3, 690 + 20 * KPSI, "steel"), abs=0.005)
    assert fa.notch_sensitivity(0.2, 400, "steel") < fa.notch_sensitivity(0.2, 1200, "steel") < 1
    assert fa.notch_sensitivity(None, 690, "steel") == 1 and fa.notch_sensitivity(1, 950, "titanium") == 1
    assert fa.notch_sensitivity(0.51, 310, "aluminium") == pytest.approx(0.5)
    assert fa.notch_sensitivity(5, 250, "cast iron") == 0.2

    keyway = fa.notch_factors("steel", 470, "keyway", diameter=30)
    assert keyway["kt"] == {"bending": 2.14, "torsion": 3.0, "axial": 2.14} and keyway["radius"] == pytest.approx(0.6)
    assert 1 < keyway["kf"]["bending"] < 2.14 and 1 < keyway["kf"]["torsion"] < 3
    groove = fa.notch_factors("steel", 470, "retaining_ring_groove", diameter=30)
    assert groove["kf"]["bending"] == 5.0 and "notch_radius" in groove["note"]
    given = fa.notch_factors("steel", 470, kt=2.0)
    assert given["kf"] == {"bending": 2.0, "axial": 2.0, "torsion": 2.0}
    assert fa.notch_factors("steel", 470, kt=2.0, kts=1.5)["kf"]["torsion"] == 1.5
    assert fa.notch_factors("steel", 470, "keyway", diameter=30, kt=1.8)["kt"]["torsion"] == 3.0
    assert fa.notch_factors("steel", 470)["kf"] == {"bending": 1.0, "axial": 1.0, "torsion": 1.0}
    far = fa.notch_factors("steel", 470, "shoulder", diameter=20, shoulder_diameter=40, radius=8)
    assert "charts cover" in far["note"]
    for kw, msg in (({"notch": "thread"}, "notch is one of"), ({"notch": "keyway"}, "give diameter"),
                    ({"notch": "shoulder", "diameter": 20}, "shoulder_diameter"), ({"kt": 0.5}, "1 or more")):
        with pytest.raises(ToolError, match=msg):
            fa.notch_factors("steel", 470, **kw)


# Shigley example 7-1: a machined shaft, 1.1 in at the shoulder, bending 1260 lbf·in (rotating) and a steady
# torque of 1100 lbf·in, Sut = 105 kpsi, Sy = 82 kpsi, Kf = 1.58, Kfs = 1.39; with 99 % reliability Se is 29.3 kpsi.
EX_7_1 = {"material": "steel", "tensile_strength_mpa": 105 * KPSI, "yield_mpa": 82 * KPSI, "diameter": 1.1 * 25.4,
          "bending_nm": 1260 * LBF_IN, "torque_nm": 1100 * LBF_IN, "kt": 1.58, "kts": 1.39, "reliability": "99"}


@pytest.mark.parametrize("criterion,book", [("goodman", 1.62), ("gerber", 1.87), ("asme_elliptic", 1.88),
                                            ("soderberg", 1.56)])
def test_rotating_shaft_matches_shigley(criterion, book):
    out = fa.fatigue_check(dict(EX_7_1, criterion=criterion))
    assert out["safety_factor"] == pytest.approx(book, abs=0.015)
    assert out["endurance_limit"]["part_mpa"] == pytest.approx(29.3 * KPSI, rel=0.005)
    assert out["endurance_limit"]["factors"] == {"surface": 0.788, "size": 0.868, "reliability": 0.814}
    # sigma_a' = Kf 32 M / (pi d^3), sigma_m' = sqrt(3) Kfs 16 T / (pi d^3)
    d3 = math.pi * (1.1 * 25.4) ** 3
    assert out["alternating_stress_mpa"] == pytest.approx(1.58 * 32000 * 1260 * LBF_IN / d3, rel=1e-3)
    assert out["mean_stress_mpa"] == pytest.approx(math.sqrt(3) * 1.39 * 16000 * 1100 * LBF_IN / d3, rel=1e-3)
    assert out["rotating"] is True and out["infinite_life"] and out["life_cycles"] is None and out["ok"]
    nominal = out["nominal_stress_mpa"]
    assert nominal["bending"]["mean"] == 0 and nominal["torsion"]["alternating"] == 0


def test_shaft_with_its_shoulder_and_the_diameter_it_needs():
    args = {k: v for k, v in EX_7_1.items() if k not in ("kt", "kts")}
    out = fa.fatigue_check(dict(args, notch="shoulder", shoulder_diameter=1.65 * 25.4, notch_radius=0.11 * 25.4))
    notch = out["notch"]
    # the book reads Kt = 1.68 and 1.42 from the charts, q = 0.85
    assert notch["kt"]["bending"] == pytest.approx(1.68, abs=0.03)
    assert notch["kt"]["torsion"] == pytest.approx(1.42, abs=0.05)
    assert notch["notch_sensitivity"] == pytest.approx(0.85, abs=0.01) and notch["kind"] == "shoulder"
    assert notch["notch_sensitivity"] < notch["notch_sensitivity_torsion"] < 1
    assert out["safety_factor"] == pytest.approx(1.62, abs=0.05)
    # the smallest diameter has just the required safety factor
    plain = fa.fatigue_check(dict(EX_7_1, required_safety=2.0))
    assert not plain["ok"] and plain["min_solid_diameter"] > 1.1 * 25.4
    at = fa.fatigue_check(dict(EX_7_1, required_safety=2.0, diameter=plain["min_solid_diameter"]))
    assert at["safety_factor"] == pytest.approx(2.0, abs=0.01) and at["ok"]
    assert "min_solid_diameter" not in fa.fatigue_check(dict(EX_7_1, bore=10))


def test_not_rotating_and_varying_loads():
    still = fa.fatigue_check({"material": "S355", "diameter": 30, "bending_nm": 200, "rotating": False})
    assert still["alternating_stress_mpa"] == 0 and "static load" in still["warnings"][0]
    turning = fa.fatigue_check({"material": "S355", "diameter": 30, "bending_nm": 200})
    assert turning["alternating_stress_mpa"] == pytest.approx(32000 * 200 / (math.pi * 30 ** 3), rel=1e-3)
    assert turning["mean_stress_mpa"] == 0
    assert turning["endurance_limit"]["factors"]["size"] == pytest.approx(0.862, abs=1e-3)
    # a bar that bends without rotating has the size effect of a 0.37 d bar
    swing = fa.fatigue_check({"material": "S355", "diameter": 30, "bending_alt_nm": 200, "rotating": False})
    assert swing["endurance_limit"]["factors"]["size"] == pytest.approx(1.24 * 11.1 ** -0.107, abs=1e-3)
    # a pulsating torque: half mean, half alternating, as von Mises stresses
    pulse = fa.fatigue_check({"material": "S355", "diameter": 30, "torque_nm": 100, "torque_alt_nm": 100})
    tau = 16000 * 100 / (math.pi * 30 ** 3)
    assert pulse["alternating_stress_mpa"] == pulse["mean_stress_mpa"] == pytest.approx(math.sqrt(3) * tau, rel=1e-3)


def test_axial_load_matches_shigley():
    # example 6-9 (9th ed.): 1.5 in bar, Sut 100 kpsi, Sy 84 kpsi, Kf = 1.85, axial load 0 to 16 kip -> n = 3.0
    load = 8000 * 4.44822
    out = fa.fatigue_check({"material": "steel", "tensile_strength_mpa": 100 * KPSI, "yield_mpa": 84 * KPSI,
                            "diameter": 1.5 * 25.4, "axial_n": load, "axial_alt_n": load, "kt": 1.85,
                            "reliability": "50", "rotating": False})
    factors = out["endurance_limit"]["factors"]
    assert factors["size"] == 1 and factors["axial_load"] == 0.85
    assert factors["surface"] == pytest.approx(0.797, abs=2e-3)
    assert out["safety_factor"] == pytest.approx(3.02, abs=0.02)
    # yield: Sy over the largest stress, without the 0.85
    assert out["yield_safety_factor"] == pytest.approx(84 / (2 * 1.85 * 8 / (math.pi * 1.5 ** 2 / 4)), abs=0.02)


def test_sn_line_and_life():
    # Shigley example 6-2: Sut = 90 kpsi, Se = 45 kpsi, f = 0.86: 64.6 kpsi at 1e4 cycles, 7.7e4 cycles at 55 kpsi
    line = fa.SNLine(90 * KPSI, 45 * KPSI, 1e6, True, fa.life_fraction(90 * KPSI))
    assert line.strength(1e4) == pytest.approx(64.6 * KPSI, rel=0.01)
    assert line.life(55 * KPSI) == pytest.approx(7.7e4, rel=0.06)
    assert line.strength(1e6) == pytest.approx(45 * KPSI) and line.strength(1e9) == pytest.approx(45 * KPSI)
    assert math.isinf(line.life(44 * KPSI)) and line.life(line.strength(2e5)) == pytest.approx(2e5)
    assert line.life(100 * KPSI) < 1e3 and line.life(math.inf) == 0
    # no endurance limit: the line goes on past the knee
    al = fa.SNLine(310, 80, 5e8, False)
    assert al.strength(5e9) < 80 and 5e8 < al.life(75) < math.inf
    with pytest.raises(ToolError, match="below the strength at 1000 cycles"):
        fa.SNLine(300, 280, 1e6, True)


def test_mean_stress_criteria():
    args = (100.0, 150.0, 200.0, 600.0, 400.0)
    assert fa.safety_factor(*args, "goodman") == pytest.approx(1 / (100 / 200 + 150 / 600))
    assert fa.safety_factor(*args, "soderberg") == pytest.approx(1 / (100 / 200 + 150 / 400))
    assert fa.safety_factor(*args, "asme_elliptic") == pytest.approx(1 / math.hypot(100 / 200, 150 / 400))
    n = fa.safety_factor(*args, "gerber")  # on the parabola: n sa / Se + (n sm / Sut)^2 = 1
    assert n * 100 / 200 + (n * 150 / 600) ** 2 == pytest.approx(1)
    assert fa.safety_factor(*args, "soderberg") < fa.safety_factor(*args, "goodman") < n
    for criterion in fa.CRITERIA:
        # no mean stress, or a compressive one: the alternating stress alone
        assert fa.safety_factor(100, 0, 200, 600, 400, criterion) == pytest.approx(2)
        assert fa.safety_factor(100, -150, 200, 600, 400, criterion) == pytest.approx(2)
        # the fully reversed stress that does the same damage has a safety factor of 1 against itself
        rev = fa.reversed_stress(100, 150, 600, 400, criterion)
        assert fa.safety_factor(100, 150, rev, 600, 400, criterion) == pytest.approx(1)
    assert math.isinf(fa.reversed_stress(10, 600, 600, 400, "goodman"))
    assert fa.safety_factor(0, 150, 200, 600, 400, "gerber") == pytest.approx(4)
    assert math.isinf(fa.safety_factor(0, 0, 200, 600, 400))
    with pytest.raises(ToolError, match="yield_mpa"):
        fa.safety_factor(100, 150, 200, 600, None, "soderberg")
    with pytest.raises(ToolError, match="criterion is one of"):
        fa.safety_factor(100, 150, 200, 600, 400, "morrow")


def test_stresses_given_directly():
    # a load applied and removed: half mean, half alternating
    out = fa.fatigue_check({"material": "S355", "stress_max_mpa": 200, "stress_ratio": 0})
    assert out["alternating_stress_mpa"] == out["mean_stress_mpa"] == 100 and out["stress_ratio"] == 0
    se = out["endurance_limit"]["part_mpa"]
    assert out["safety_factor"] == pytest.approx(1 / (100 / se + 100 / 470), abs=0.01)
    assert any("no size effect" in n for n in out["notes"])
    same = fa.fatigue_check({"material": "S355", "stress_alt_mpa": 100, "stress_mean_mpa": 100})
    assert same["safety_factor"] == out["safety_factor"]
    rev = fa.fatigue_check({"material": "S355", "stress_max_mpa": 200, "stress_ratio": -1, "diameter": 20})
    assert rev["alternating_stress_mpa"] == 200 and rev["mean_stress_mpa"] == 0 and not rev["ok"]
    assert rev["life_cycles"] and rev["safety_factor"] < 1 and not rev["infinite_life"]
    # compression on average does not count; an axial stress loses 15 %
    squeezed = fa.fatigue_check({"material": "S355", "stress_alt_mpa": 50, "stress_mean_mpa": -80,
                                 "load_type": "axial"})
    assert squeezed["alternating_stress_mpa"] == pytest.approx(50 / 0.85, abs=0.01)
    assert squeezed["safety_factor"] == pytest.approx(se * 0.85 / 50, abs=0.01)
    assert any("compressive" in n for n in squeezed["notes"])
    # shear alone: the von Mises stress, with the torsion's notch factor
    shear = fa.fatigue_check({"material": "S355", "shear_alt_mpa": 40, "kt": 2.0, "kts": 1.5})
    assert shear["alternating_stress_mpa"] == pytest.approx(math.sqrt(3) * 1.5 * 40, abs=0.01)
    assert shear["notch"]["kf"] == {"torsion": 1.5} and "notch_sensitivity" not in shear["notch"]
    # above yield on the first cycle
    hot = fa.fatigue_check({"material": "S355", "stress_max_mpa": 400, "stress_ratio": 0.8})
    assert hot["yield_safety_factor"] < 1 and not hot["ok"] and any("yield" in w for w in hot["warnings"])
    # far too much: under 1000 cycles
    low = fa.fatigue_check({"material": "S355", "stress_alt_mpa": 460})
    assert low["life_cycles"] < 1000 and any("1000 cycles" in w for w in low["warnings"])


def test_finite_life_and_aluminium():
    forever = fa.fatigue_check({"material": "S355", "stress_alt_mpa": 220, "diameter": 20})
    assert not forever["ok"] and forever["for_life"] == "infinite" and 1e3 < forever["life_cycles"] < 1e6
    short = fa.fatigue_check({"material": "S355", "stress_alt_mpa": 220, "diameter": 20, "cycles": 1e4,
                              "required_safety": 1.2})
    assert short["fatigue_strength_mpa"] > forever["fatigue_strength_mpa"] and short["for_life"] == "10000 cycles"
    assert short["safety_factor"] == pytest.approx(short["fatigue_strength_mpa"] / 220, abs=0.01)
    assert short["ok"] and short["life_ok"] and short["life_cycles"] == forever["life_cycles"]
    al = fa.fatigue_check({"material": "6061", "stress_alt_mpa": 60, "diameter": 20})
    assert al["endurance_limit"]["at_cycles"] == 5e8 and al["for_life"] == "5e+08 cycles"
    assert not al["infinite_life"] and al["life_cycles"] > 5e8 and any("no endurance limit" in n for n in al["notes"])


def test_miner_damage():
    base = {"material": "S355", "stress_alt_mpa": 200, "diameter": 20}
    one = fa.fatigue_check(base)
    life = one["life_cycles"]
    out = fa.fatigue_check(dict(base, blocks=[{"factor": 1, "cycles": life / 4}, {"factor": 0.5, "cycles": 1e9},
                                             {"factor": 1.1, "cycles": 1000}]))
    rows = out["damage"]["blocks"]
    assert rows[0]["damage"] == pytest.approx(0.25, rel=0.01) and rows[0]["life_cycles"] == life
    assert rows[1]["damage"] == 0 and rows[1]["life_cycles"] is None  # below the endurance limit
    assert 0 < rows[2]["damage"] < 0.1 and rows[2]["life_cycles"] < life
    total = out["damage"]["damage"]
    assert total == pytest.approx(0.25 + rows[2]["damage"], rel=0.01) and out["damage"]["ok"] and out["ok"]
    assert out["damage"]["repeats_to_failure"] == pytest.approx(1 / total, rel=0.01)
    assert "min_solid_diameter" not in out and any("Miner" in n for n in out["notes"])
    over = fa.fatigue_check(dict(base, blocks=[{"cycles": 2 * life}]))
    assert over["damage"]["damage"] == pytest.approx(2, rel=0.01) and not over["ok"]
    broken = fa.fatigue_check(dict(base, stress_mean_mpa=100, blocks=[{"factor": 5, "cycles": 1}]))
    assert broken["damage"]["damage"] == "fails" and not broken["ok"]
    with pytest.raises(ToolError, match="block 1"):
        fa.fatigue_check(dict(base, blocks=[{"factor": 1, "cycles": 0}]))


def test_what_must_be_given():
    for args, msg in (({}, "give the loads"), ({"bending_nm": 5}, "shaft's diameter"),
                      ({"diameter": 20, "bending_nm": 5, "stress_alt_mpa": 4}, "not several"),
                      ({"stress_max_mpa": 100}, "give stress_ratio with stress_max_mpa"),
                      ({"stress_max_mpa": 100, "stress_ratio": 2}, "between -1 and 1"),
                      ({"stress_max_mpa": 100, "stress_ratio": 0, "stress_alt_mpa": 5}, "stress_max_mpa with"),
                      ({"stress_alt_mpa": 50, "criterion": "morrow"}, "criterion is one of"),
                      ({"stress_alt_mpa": 50, "reliability": "80"}, "reliability is one of"),
                      ({"stress_alt_mpa": 50, "load_type": "torsion"}, "load_type is one of"),
                      ({"stress_alt_mpa": 50, "cycles": 0}, "cycles must be positive"),
                      ({"diameter": 20, "bore": 25, "torque_nm": 5}, "larger than the bore"),
                      ({"material": "cast iron", "stress_alt_mpa": 30, "criterion": "soderberg"}, "yield_mpa"),
                      ({"material": "PETG", "stress_alt_mpa": 5}, "plastics")):
        with pytest.raises(ToolError, match=msg):
            fa.fatigue_check(args)
    iron = fa.fatigue_check({"material": "cast iron", "stress_alt_mpa": 30, "kt": 3})
    assert iron["notch"]["kf"] == {"bending": 1.4} and "yield_safety_factor" not in iron
    assert iron["endurance_limit"]["factors"]["surface"] == 1 and any("brittle" in n for n in iron["notes"])


class StoredObj:
    """An object that analyze_stress has left its summary on."""

    Label = "Bracket"

    def __init__(self, result):
        self.PropertiesList = ["CopilotStress"]
        self.CopilotStress = json.dumps(result)


class Ctx:
    def __init__(self, obj):
        self.obj = obj

    def get(self, name):
        return self.obj


def run(reg, ctx=None, **args):
    return reg.get("fatigue_check").func(ctx, reg.prepare(ToolCall("1", "fatigue_check", args)))


def test_tool_and_its_defaults():
    reg = build_registry()
    tool = reg.get("fatigue_check")
    assert not tool.mutates and tool.category == "inspect" and not tool.parameters.get("required")
    out = run(reg, diameter=30, bending_nm=200, torque_nm=150, material="S355", notch="keyway")
    assert out["criterion"] == "goodman" and out["endurance_limit"]["reliability_percent"] == 90
    assert out["endurance_limit"]["surface"] == "machined" and out["required_safety"] == 1.5
    assert out["notch"]["kind"] == "keyway" and not out["ok"] and out["min_solid_diameter"] > 30
    again = run(reg, diameter=out["min_solid_diameter"], bending_nm=200, torque_nm=150, material="S355",
                kt=out["notch"]["kf"]["bending"], kts=out["notch"]["kf"]["torsion"])
    assert again["safety_factor"] == pytest.approx(1.5, abs=0.01)
    with pytest.raises(ToolError, match="give the loads"):
        run(reg, material="S355")


def test_stress_from_a_stored_analysis():
    reg = build_registry()
    result = {"analysis": "static", "material": {"name": "Aluminium 6061-T6", "yield_strength_mpa": 276},
              "stress": {"max_von_mises_mpa": 90.0, "faces": ["Face7"], "location_mm": [1, 2, 3], "mostly": "tension",
                         "at_support": True, "away_from_supports": {"max_von_mises_mpa": 61.0}},
              "safety": {"yield_strength_mpa": 276, "safety_factor": 3.07}}
    ctx = Ctx(StoredObj(result))
    out = run(reg, ctx, object="Bracket", stress_ratio=0)
    assert out["material"] == "Aluminium 6061-T6" and out["yield_strength_mpa"] == 276
    assert out["from_analysis"] == {"max_von_mises_mpa": 90.0, "faces": ["Face7"], "location_mm": [1, 2, 3]}
    assert out["alternating_stress_mpa"] == out["mean_stress_mpa"] == 45 and "notch" not in out
    assert any("61.0 MPa" in n for n in out["notes"]) and any("mesh" in n for n in out["notes"])
    # another material, the stress ratio, and what cannot be combined
    steel = run(reg, ctx, object="Bracket", stress_ratio=-1, material="S355", diameter=12)
    assert steel["material"] == "Structural steel S355" and steel["alternating_stress_mpa"] == 90
    with pytest.raises(ToolError, match="give stress_ratio with object"):
        run(reg, ctx, object="Bracket")
    # an analysis in which the part yielded has a stress capped near the yield strength: not a stress to check
    yielded = dict(result, plasticity={"yielded": True, "state": "spread", "linear": {"max_von_mises_mpa": 410.0}})
    with pytest.raises(ToolError, match="let the material yield"):
        run(reg, Ctx(StoredObj(yielded)), object="Bracket", stress_ratio=0)
    # one with plasticity on in which nothing yielded is the linear result
    elastic = dict(result, plasticity={"yielded": False, "state": "none"})
    assert run(reg, Ctx(StoredObj(elastic)), object="Bracket", stress_ratio=0)["alternating_stress_mpa"] == 45
    with pytest.raises(ToolError, match="not several"):
        run(reg, ctx, object="Bracket", stress_ratio=0, stress_alt_mpa=50)
    modal = Ctx(StoredObj({"analysis": "static", "material": {"name": "S235"}, "stress": {}}))
    with pytest.raises(ToolError, match="no static stress analysis"):
        run(reg, modal, object="Bracket", stress_ratio=0)
    custom = Ctx(StoredObj(dict(result, material={"name": "Custom"})))
    with pytest.raises(ToolError, match="kind of metal"):
        run(reg, custom, object="Bracket", stress_ratio=0)
