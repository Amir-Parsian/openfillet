"""The material library: its data, the list_materials tool and what the analyses read from it."""

import os
import re

import pytest

from openfillet.cam import feeds
from openfillet.llm.types import ToolCall
from openfillet.tools import bolt_calc, costing, fatigue, fem_checks, fem_tools
from openfillet.tools import material_library as library
from openfillet.tools import materials as mat
from openfillet.tools import build_registry
from openfillet.tools.registry import ToolError

from test_fem import FakeObj

DOCS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "docs", "materials.md")
BRITTLE = ("ceramic", "concrete", "magnet")


def by(key):
    return library.BY_KEY[key]


# ----------------------------------------------------------------------------------------------
# the data
# ----------------------------------------------------------------------------------------------


def test_every_row_is_complete_and_consistent():
    keys = [m.key for m in library.MATERIALS]
    names = [m.name for m in library.MATERIALS]
    assert len(set(keys)) == len(keys) and len(set(names)) == len(names)
    assert all(re.match(r"^[a-z0-9]+(-[a-z0-9]+)*$", k) for k in keys)
    for m in library.MATERIALS:
        assert m.density > 0 and m.aliases and m.source, m.name
        for tag in m.source.split(","):
            assert tag.strip() in library.SOURCES, "%s names the unknown source %r" % (m.name, tag)
        assert m.sources() and all(m.sources()), m.name
        if m.yield_strength_mpa and m.tensile_strength_mpa:
            assert m.tensile_strength_mpa >= m.yield_strength_mpa, m.name
        if m.elongation_percent is not None:
            assert 0 < m.elongation_percent <= 700, m.name
        if m.thermal_conductivity_w_m_k is not None:
            assert 0.03 <= m.thermal_conductivity_w_m_k <= 400, m.name
        if m.specific_heat_j_kg_k is not None:
            assert 120 <= m.specific_heat_j_kg_k <= 2500, m.name
        if m.compressive_strength_mpa is not None and m.category in BRITTLE and m.tensile_strength_mpa:
            assert m.compressive_strength_mpa > m.tensile_strength_mpa, m.name  # what makes it brittle
        if m.category in BRITTLE or m.category == "elastomer":
            assert m.yield_strength_mpa is None, m.name
    assert {t for m in library.MATERIALS for t in (s.strip() for s in m.source.split(","))} == set(library.SOURCES)


def test_measured_fatigue_strengths_say_what_they_are():
    with_fatigue = [m for m in library.MATERIALS if m.fatigue_strength_mpa]
    assert len(with_fatigue) >= 12
    for m in library.MATERIALS:
        if not m.fatigue_strength_mpa:
            assert not m.fatigue_basis and not m.fatigue_cycles, m.name
            continue
        assert m.fatigue_basis and m.tensile_strength_mpa, m.name
        assert 0.15 * m.tensile_strength_mpa <= m.fatigue_strength_mpa <= 0.6 * m.tensile_strength_mpa, m.name
        if m.fatigue_cycles is not None:  # a strength at a number of cycles, not a limit
            assert 1e6 <= m.fatigue_cycles <= 1e9, m.name
    # aluminium has no fatigue limit: its strengths are at 5e8 cycles; a ductile iron's is a limit
    assert by("al-6061-t6").fatigue_cycles == 5e8 and by("cast-iron-gjs-400-15").fatigue_cycles is None


def test_shear_modulus_is_derived_for_isotropic_materials_only():
    al = by("al-6061-t6")
    assert al.shear_modulus_gpa == pytest.approx(68.9 / (2 * 1.33)) and al.isotropic
    assert al.properties()["shear_modulus_gpa"] == 25.9
    assert by("steel-s355").shear_modulus_gpa == pytest.approx(80.8, abs=0.05)  # EN 1993-1-1: 81 GPa
    assert by("oak-white").shear_modulus_gpa is None and not by("oak-white").isotropic  # along the grain only
    assert by("gfrp-g10").shear_modulus_gpa is None
    assert by("petg").shear_modulus_gpa is None  # no Poisson's ratio: not guessed
    assert "shear_modulus_gpa" not in by("petg").properties()


@pytest.mark.parametrize("key,expected", [
    # values a reader can check against the standard or data sheet the row names
    ("steel-s235", dict(density=7850, youngs_modulus_gpa=210, poisson_ratio=0.3, yield_strength_mpa=235,
                        tensile_strength_mpa=360, thermal_expansion_um_m_k=12)),  # EN 1993-1-1, EN 10025-2
    ("steel-s355", dict(yield_strength_mpa=355, tensile_strength_mpa=470)),
    ("steel-a36", dict(youngs_modulus_gpa=200, yield_strength_mpa=250, tensile_strength_mpa=400)),  # ASTM A36
    ("al-6061-t6", dict(density=2700, youngs_modulus_gpa=68.9, yield_strength_mpa=276, tensile_strength_mpa=310,
                        fatigue_strength_mpa=96.5, thermal_conductivity_w_m_k=167)),
    ("al-7075-t6", dict(density=2810, yield_strength_mpa=503, tensile_strength_mpa=572, fatigue_strength_mpa=159)),
    ("al-2024-t3", dict(yield_strength_mpa=345, tensile_strength_mpa=483, fatigue_strength_mpa=138)),
    ("ss-304", dict(density=8000, youngs_modulus_gpa=193, yield_strength_mpa=215, tensile_strength_mpa=505)),
    ("ss-316", dict(density=8000, youngs_modulus_gpa=193, thermal_expansion_um_m_k=15.9)),
    ("ti-6al-4v", dict(density=4430, youngs_modulus_gpa=113.8, yield_strength_mpa=880, tensile_strength_mpa=950)),
    ("cast-iron-gjl-250", dict(tensile_strength_mpa=250, compressive_strength_mpa=840, yield_strength_mpa=None)),
    ("cast-iron-gjs-400-15", dict(yield_strength_mpa=250, tensile_strength_mpa=400, elongation_percent=15)),
    ("copper-c11000", dict(density=8890, youngs_modulus_gpa=115, thermal_conductivity_w_m_k=388)),
    ("ni-718", dict(density=8190, yield_strength_mpa=1034, tensile_strength_mpa=1276)),  # AMS 5662/5663 minimum
    ("ni-invar-36", dict(density=8050, thermal_expansion_um_m_k=1.3)),
    ("ptfe", dict(density=2160)),
    ("glass-borosilicate", dict(density=2230, youngs_modulus_gpa=64, thermal_expansion_um_m_k=3.3)),
    ("concrete-c30", dict(youngs_modulus_gpa=33, compressive_strength_mpa=30, tensile_strength_mpa=2.9)),  # EC2
])
def test_values_match_their_sources(key, expected):
    m = by(key)
    for prop, value in expected.items():
        assert getattr(m, prop) == value, "%s %s" % (m.name, prop)


def test_every_name_and_alias_finds_its_own_material():
    for m in library.MATERIALS:
        for text in (m.name,) + tuple(m.aliases):
            res = mat.find_material(text, library=None)
            assert res.material is m and not res.assumption, "%r -> %s" % (text, res.name)
    # a generic name finds a typical material of every category, and says which it assumed
    for generic, (key, _what) in mat._GENERIC.items():
        assert key in library.BY_KEY, generic
    too_broad = {"metal", "magnet", "plastic", "composite", "wood"}  # no typical grade: the closest are listed
    for category, _what in library.CATEGORIES:
        if category in too_broad:
            with pytest.raises(ToolError, match="Closest matches"):
                mat.find_material(category, library=None)
            continue
        res = mat.find_material(category, library=None)
        assert res.material.category == category and "assumed" in res.assumption, category


def test_library_summary_names_every_category():
    text = mat.library_summary()
    for category, _what in library.CATEGORIES:
        assert "%s (%d" % (category, len(library.in_category(category))) in text
    assert len(text) < 1500


# ----------------------------------------------------------------------------------------------
# list_materials
# ----------------------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def run():
    reg = build_registry()

    def call(**args):
        return reg.get("list_materials").func(None, reg.prepare(ToolCall("1", "list_materials", args)))
    call.tool = reg.get("list_materials")
    return call


def test_list_materials_overview(run):
    assert not run.tool.mutates and run.tool.category == "inspect" and not run.tool.requires_gui
    out = run()
    assert out["count"] == len(library.MATERIALS)
    assert [c["category"] for c in out["categories"]] == [c for c, _what in library.CATEGORIES]
    assert sum(len(c["materials"]) for c in out["categories"]) == out["count"]
    assert "Aluminium 7075-T6" in out["categories"][0]["materials"] and "not certified" in out["note"]


def test_list_materials_one_material(run):
    out = run(material="1.4301")
    assert out["material"] == "Stainless steel 304" and out["category"] == "stainless steel"
    assert out["youngs_modulus_gpa"] == 193 and out["yield_strength_mpa"] == 215 and out["shear_modulus_gpa"] > 70
    assert "304" in out["also_called"] and out["sources"] and "note" in out
    assert out["specific_strength_knm_kg"] == pytest.approx(215e3 / 8000, rel=0.01)
    al = run(material="aluminium")  # a generic name: the grade it stands for, said
    assert al["material"] == "Aluminium 6061-T6" and "assumed" in al["assumption"]
    assert al["fatigue_cycles"] == 5e8 and "rotating" in al["fatigue_strength_from"]
    with pytest.raises(ToolError, match="unknown material 'unobtanium'"):
        run(material="unobtanium")


def test_list_materials_category_and_ranking(run):
    out = run(category="titanium")
    assert out["count"] == 2 and out["holds"] and [m["material"] for m in out["materials"]] == [
        "Titanium Ti-6Al-4V (Grade 5)", "Titanium Grade 2 (commercially pure)"]
    assert "note" not in out["materials"][0] and "category" not in out["materials"][0]
    plastics = run(category="plastic", sort_by="youngs_modulus", limit=3)
    stiffness = [m["youngs_modulus_gpa"] for m in plastics["materials"]]
    assert len(stiffness) == 3 and stiffness == sorted(stiffness, reverse=True)
    assert plastics["materials"][0]["material"].startswith("Nylon PA66-GF30") and plastics["count"] == 21
    light = run(sort_by="density", limit=2)  # the lowest first
    assert [m["material"] for m in light["materials"]] == ["Balsa", "Spruce (Norway)"]
    assert light["materials"][0]["category"] == "wood" and "limit" in light["note"]
    strong = run(sort_by="specific_strength")
    assert len(strong["materials"]) == mat.RANKING_LIMIT
    assert strong["materials"][0]["material"].startswith("Titanium Ti-6Al-4V")
    with pytest.raises(ToolError):
        run(category="unobtainium")
    with pytest.raises(ToolError):
        run(sort_by="colour")


def test_ranking_leaves_out_materials_without_the_property():
    ranked = library.sort_materials(library.MATERIALS, "yield_strength")
    assert all(m.yield_strength_mpa for m in ranked) and len(ranked) < len(library.MATERIALS)
    assert ranked[0].yield_strength_mpa == max(m.yield_strength_mpa or 0 for m in library.MATERIALS)
    assert library.sort_materials(library.MATERIALS, "thermal_expansion")[0].key == "ni-invar-36"


# ----------------------------------------------------------------------------------------------
# the documentation holds the same numbers
# ----------------------------------------------------------------------------------------------


def test_docs_table_is_the_library():
    with open(DOCS, encoding="utf-8") as f:
        text = f.read()
    start, end = "<!-- library:start -->\n", "<!-- library:end -->"
    assert start in text and end in text
    shown = text.split(start, 1)[1].split(end, 1)[0]
    assert shown.strip() == library.markdown_tables().strip(), (
        "docs/materials.md is out of date: paste the output of "
        "`python -m openfillet.tools.material_library` between its library markers")
    for m in library.MATERIALS:
        assert "| %s |" % m.name in shown, m.name


# ----------------------------------------------------------------------------------------------
# the analyses read the library
# ----------------------------------------------------------------------------------------------


def test_stress_analysis_material_by_kind():
    # a ductile metal: a yield check
    m, info = fem_tools.elastic_material(None, FakeObj(), {"material": "42CrMo4"})
    assert (m.youngs_modulus_mpa, m.yield_strength_mpa, m.category) == (210000.0, 750, "steel")
    # a brittle one: tensile and compressive strength, no yield
    m, info = fem_tools.elastic_material(None, FakeObj(), {"material": "alumina"})
    assert (m.yield_strength_mpa, m.tensile_strength_mpa, m.compressive_strength_mpa) == (None, 262, 2600)
    m, info = fem_tools.elastic_material(None, FakeObj(), {"material": "N42"})
    assert m.tensile_strength_mpa == 80 and any("structural part" in n for n in info["notes"])
    # rubber: nearly incompressible, and no strength check from a linear analysis
    m, info = fem_tools.elastic_material(None, FakeObj(), {"material": "NBR"})
    assert m.youngs_modulus_mpa == 5.5 and m.poisson_ratio == 0.49
    assert (m.yield_strength_mpa, m.tensile_strength_mpa) == (None, None)
    assert any("no safety factor" in n for n in info["notes"])
    # a laminate: stiffness only, unless a strength is given
    m, info = fem_tools.elastic_material(None, FakeObj(), {"material": "FR4"})
    assert m.youngs_modulus_mpa == 24000 and m.tensile_strength_mpa is None
    assert any("laminate" in n and "no safety factor" in n for n in info["notes"])
    m, _ = fem_tools.elastic_material(None, FakeObj(), {"material": "FR4", "tensile_strength_mpa": 250})
    assert m.tensile_strength_mpa == 250
    # a casting with little elongation: a warning with its yield check
    m, info = fem_tools.elastic_material(None, FakeObj(), {"material": "A380"})
    assert m.yield_strength_mpa == 159 and any("3.5 % elongation" in n for n in info["notes"])
    _, info = fem_tools.elastic_material(None, FakeObj(), {"material": "6061"})
    assert not any("elongation" in n for n in info.get("notes", []))
    # a plastic that yields: its tensile strength is not handed to the fatigue check, whose S-N line is the
    # metals' (the mean stress is then bounded by the yield strength, and no finite life is estimated)
    m, info = fem_tools.elastic_material(None, FakeObj(), {"material": "PLA", "fatigue": {"stress_ratio": 0}})
    assert (m.yield_strength_mpa, m.tensile_strength_mpa) == (60, None) and "tensile_strength_mpa" not in info
    m, _ = fem_tools.elastic_material(None, FakeObj(), {"material": "PLA", "tensile_strength_mpa": 62})
    assert m.tensile_strength_mpa == 62  # unless it is given
    m, _ = fem_tools.elastic_material(None, FakeObj(), {"material": "PA66 GF30"})  # breaks without yielding
    assert (m.yield_strength_mpa, m.tensile_strength_mpa) == (None, 130)
    # wood: along the grain, and no strength to check a 3D stress state against
    m, info = fem_tools.elastic_material(None, FakeObj(), {"material": "beech"})
    assert m.youngs_modulus_mpa == 14300 and m.yield_strength_mpa is None and m.tensile_strength_mpa is None
    assert m.poisson_ratio == 0.35 and any("across the grain" in n for n in info["notes"])


def test_every_material_with_a_modulus_can_be_analysed():
    analysed = 0
    for m in library.MATERIALS:
        if m.youngs_modulus_gpa is None:
            with pytest.raises(ToolError, match="no Young's modulus"):
                fem_tools.elastic_material(None, FakeObj(), {"material": m.name})
            continue
        em, info = fem_tools.elastic_material(None, FakeObj(), {"material": m.name})
        assert em.youngs_modulus_mpa == pytest.approx(m.youngs_modulus_gpa * 1000.0) and 0 < em.poisson_ratio < 0.5
        assert em.density_kg_m3 == m.density, m.name
        if m.poisson_ratio is None:
            assert any("assumed" in n for n in info["notes"]), m.name
        analysed += 1
    assert analysed >= 100


def test_fatigue_reads_measured_strengths_from_the_library():
    assert set(fatigue.PUBLISHED) == {m.key for m in library.MATERIALS if m.fatigue_strength_mpa}
    for key, (strength, basis, cycles) in fatigue.PUBLISHED.items():
        assert (strength, basis, cycles) == (by(key).fatigue_strength_mpa, by(key).fatigue_basis,
                                             by(key).fatigue_cycles)
    steel = fatigue.fatigue_material("42CrMo4")  # a steel of the library: the rule, from its tensile strength
    assert steel["tensile"] == 1000 and steel["limit"] and steel["specimen"] == 500 and "0.5 Rm" in steel["basis"]
    iron = fatigue.fatigue_material("GGG40")  # a measured fatigue limit
    assert iron["specimen"] == 195 and iron["limit"] and iron["knee"] == 1e6 and "EN 1563" in iron["basis"]
    mg = fatigue.fatigue_material("AZ91D")  # measured, of a family without a rule: a strength at its cycles
    assert mg["specimen"] == 70 and mg["knee"] == 5e8 and not mg["limit"]
    with pytest.raises(ToolError, match="no endurance limit estimate for Inconel 718.*endurance_limit_mpa"):
        fatigue.fatigue_material("Inconel 718")
    with pytest.raises(ToolError, match="plastics"):
        fatigue.fatigue_material("PA6")
    # the FEM fatigue check takes the same values
    line = fem_checks.fatigue_strength("magnesium", 230.0, 160.0, key="mg-az91d")
    assert line.knee == 5e8 and not line.limit and "70 MPa from rotating-bending tests" in line.basis
    assert line.endurance_mpa == pytest.approx(70 * 0.897, abs=0.01)
    with pytest.raises(ToolError):
        fem_checks.fatigue_strength("nickel alloy", 1276.0, 1034.0, key="ni-718")


def test_ductile_iron_is_notch_sensitive_and_grey_iron_is_not():
    ductile = fatigue.fatigue_check({"material": "EN-GJS-400-15", "stress_max_mpa": 100, "stress_ratio": -1,
                                     "kt": 2.0})
    assert ductile["notch"]["kf"]["bending"] == 2.0 and ductile["yield_safety_factor"] == 1.25
    assert not any("brittle" in n for n in ductile["notes"])
    grey = fatigue.fatigue_check({"material": "EN-GJL-250", "stress_max_mpa": 60, "stress_ratio": -1, "kt": 2.0})
    assert grey["notch"]["kf"]["bending"] == pytest.approx(1.2) and any("brittle" in n for n in grey["notes"])


def test_bolt_threads_read_the_library():
    assert set(bolt_calc.TENSILE) == {m.key for m in library.MATERIALS if m.tensile_strength_mpa}
    assert bolt_calc.tensile_of("Inconel 718") == ("Inconel 718 (aged)", "nickel alloy", 1276.0)
    assert bolt_calc.tensile_of("AZ91D")[2] == 230
    for name, why in (("NBR", "rubber"), ("alumina", "not tapped"), ("oak", "wood screws"),
                      ("concrete", "anchors"), ("carbon fibre", "insert")):
        with pytest.raises(ToolError, match=why):
            bolt_calc.tensile_of(name)
    for m in library.MATERIALS:  # every category either has a shear ratio for its threads or a reason
        if m.tensile_strength_mpa and m.category not in bolt_calc.NO_THREAD:
            assert bolt_calc.tensile_of(m.name)[2] == m.tensile_strength_mpa, m.name


def test_cost_and_cam_do_not_invent_numbers_for_new_categories():
    assert costing.price_per_kg("al-2024-t3", "aluminium") == costing.PRICE_BY_CATEGORY["aluminium"]
    assert costing.price_per_kg("ni-718", "nickel alloy") is None  # no typical price: the estimate asks
    assert set(costing.NOT_MACHINED) == {"ceramic", "concrete", "elastomer"}
    assert feeds.for_material("nickel alloy", "Inconel 718 (aged)") is None
    assert feeds.for_material("magnesium", "Magnesium AZ31B-H24") is None  # not aluminium's: it burns
    assert feeds.for_material("aluminium", "Aluminium 2024-T3").key == "aluminium"
    assert feeds.for_material("steel", "Alloy steel 42CrMo4 / 4140 (quenched and tempered)").key == "steel"
