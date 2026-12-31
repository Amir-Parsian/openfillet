"""Materials table, name lookup, unit helpers, mass math and material storage (no FreeCAD needed)."""

import math

import pytest

from openfillet.tools import ToolError, build_registry
from openfillet.tools import material_library as library
from openfillet.tools import materials as mat
from openfillet.tools.material_tools import MassProps, eigen_sym3, inertia_report, shift_inertia, sig

# plausible density ranges per category (kg/m^3)
RANGES = {
    "aluminium": (2600, 2900),
    "steel": (7750, 7950),
    "stainless steel": (7650, 8100),  # ferritic and martensitic grades are lighter than austenitic ones
    "copper alloy": (7400, 9000),  # aluminium bronze is the light one
    "titanium": (4400, 4600),
    "cast iron": (6800, 7400),
    "nickel alloy": (8000, 8500),
    "magnesium": (1700, 1900),
    "zinc": (6500, 6800),
    "metal": (11000, 19000),  # lead, tungsten heavy alloy
    "plastic": (900, 2200),  # PTFE is the heavy one
    "elastomer": (1000, 1900),
    "composite": (1400, 2000),
    "ceramic": (2200, 4000),
    "concrete": (2200, 2500),
    "wood": (100, 1000),  # balsa is the light one
    "magnet": (7300, 7700),  # sintered NdFeB
}
METALS = ("aluminium", "steel", "stainless steel", "copper alloy", "titanium", "nickel alloy", "magnesium", "zinc")


# ----------------------------------------------------------------------
# table integrity
# ----------------------------------------------------------------------

def test_table_integrity():
    keys = [m.key for m in mat.MATERIALS]
    names = [m.name for m in mat.MATERIALS]
    assert len(keys) == len(set(keys)) and len(names) == len(set(names))
    uuids = [m.freecad_uuid for m in mat.MATERIALS if m.freecad_uuid]
    assert len(uuids) == len(set(uuids))
    assert set(RANGES) == {c for c, _what in library.CATEGORIES} == {m.category for m in mat.MATERIALS}
    for m in mat.MATERIALS:
        lo, hi = RANGES[m.category]
        assert lo <= m.density <= hi, m.name
        if m.youngs_modulus_gpa is not None:
            soft = m.category == "elastomer"  # MPa, not GPa
            assert (0.001 if soft else 0.5) <= m.youngs_modulus_gpa <= (0.05 if soft else 400), m.name
        if m.poisson_ratio is not None:
            assert 0.1 <= m.poisson_ratio < 0.5, m.name
        if m.yield_strength_mpa is not None:
            assert 10 <= m.yield_strength_mpa <= 1200, m.name
        if m.thermal_expansion_um_m_k is not None:
            assert 1 <= m.thermal_expansion_um_m_k <= 250, m.name
        if m.category in METALS:
            assert m.youngs_modulus_gpa and m.poisson_ratio and m.yield_strength_mpa, m.name
            assert m.tensile_strength_mpa and m.elongation_percent, m.name


def test_proposal_materials_are_present():
    wanted = ["6061", "6082", "7075", "S235", "S355", "1018", "C15", "304", "316", "brass", "copper", "Ti-6Al-4V",
              "cast iron", "ABS", "PLA", "PETG", "ASA", "PA12", "PC", "POM", "PEEK", "oak", "pine", "MDF", "NdFeB"]
    found = {mat.find_material(w, library=None).material.key for w in wanted}
    assert len(found) == len(wanted) - 1 and len(mat.MATERIALS) >= 100  # 1018 and C15 are one entry


def test_every_name_and_alias_resolves_to_its_material():
    for m in mat.MATERIALS:
        for text in (m.name,) + m.aliases:
            res = mat.find_material(text, library=None)
            assert res.material is m, (text, res.name)
            assert res.assumption is None and res.source == "built-in"


def test_generic_names_point_at_existing_materials():
    for key, (target, why) in mat._GENERIC.items():
        assert target in mat.BY_KEY and why
        assert key == mat.normalize(key)


# ----------------------------------------------------------------------
# name matching
# ----------------------------------------------------------------------

@pytest.mark.parametrize("text,key", [
    ("Aluminium 6061-T6", "al-6061-t6"),
    ("ALUMINUM 6061 T6", "al-6061-t6"),
    ("al6061", "al-6061-t6"),
    ("Al 6061", "al-6061-t6"),
    ("AA 6061-T6 alloy", "al-6061-t6"),
    ("EN AW-6082", "al-6082-t6"),
    ("aluminium 7075", "al-7075-t6"),
    ("s355j2", "steel-s355"),
    ("Structural steel S235", "steel-s235"),
    ("AISI 1018", "steel-1018"),
    ("c15", "steel-1018"),
    ("1.4301", "ss-304"),
    ("stainless steel 316L", "ss-316"),
    ("SS 316", "ss-316"),
    ("Ti6Al4V", "ti-6al-4v"),
    ("titanium grade 5", "ti-6al-4v"),
    ("CuZn39Pb3", "brass-c36000"),
    ("Cu-ETP", "copper-c11000"),
    ("grey cast iron EN-GJL-250", "cast-iron-gjl-250"),
    ("GG25", "cast-iron-gjl-250"),
    ("3D printed PLA", "pla"),
    ("pet-g", "petg"),
    ("Nylon 12", "pa12"),
    ("polycarbonate", "pc"),
    ("POM-C", "pom-c"),
    ("white oak", "oak-white"),
    ("Scots pine", "pine-scots"),
    ("medium density fiberboard", "mdf"),
    ("Delrin", "pom-h"),  # DuPont's acetal is the homopolymer
    ("aluminum 2024-T3", "al-2024-t3"),
    ("AlMg3", "al-5754-h22"),
    ("42CrMo4", "steel-4140"),
    ("AISI 4140", "steel-4140"),
    ("1.4542", "ss-17-4ph"),
    ("GGG40", "cast-iron-gjs-400-15"),
    ("aluminium bronze", "bronze-c95400"),
    ("titanium grade 2", "ti-grade-2"),
    ("Inconel 718", "ni-718"),
    ("AZ31", "mg-az31b"),
    ("nylon 6", "pa6"),
    ("PA66 GF30", "pa66-gf30"),
    ("Teflon", "ptfe"),
    ("plexiglass", "pmma"),
    ("Viton", "fkm-75"),
    ("FR4", "gfrp-g10"),
    ("carbon fiber", "cfrp-quasi-isotropic"),
    ("Borofloat 33", "glass-borosilicate"),
    ("C30/37", "concrete-c30"),
    ("Baltic birch plywood", "plywood-birch"),
])
def test_lookup_ignores_case_punctuation_and_aliases(text, key):
    res = mat.find_material(text, library=None)
    assert res.material.key == key and res.assumption is None


@pytest.mark.parametrize("text,key", [
    ("aluminium", "al-6061-t6"),
    ("Aluminum", "al-6061-t6"),
    ("aluminium alloy", "al-6061-t6"),
    ("steel", "steel-s235"),
    ("mild steel", "steel-s235"),
    ("carbon steel", "steel-1018"),
    ("stainless steel", "ss-304"),
    ("Stainless", "ss-304"),
    ("titanium", "ti-6al-4v"),
    ("brass", "brass-c36000"),
    ("copper", "copper-c11000"),
    ("cast iron", "cast-iron-gjl-250"),
    ("gray iron", "cast-iron-gjl-250"),
    ("nylon", "pa12"),
    ("oak", "oak-white"),
    ("pine", "pine-scots"),
    ("alloy steel", "steel-4140"),  # with its filler word: not plain 'steel'
    ("spring steel", "steel-51crv4"),
    ("free machining stainless steel", "ss-303"),
    ("ductile iron", "cast-iron-gjs-400-15"),
    ("bronze", "bronze-c93200"),
    ("Inconel", "ni-718"),
    ("magnesium", "mg-az31b"),
    ("zamak", "zn-zamak-3"),
    ("tungsten", "tungsten-heavy-alloy"),
    ("rubber", "nbr-70"),
    ("glass", "glass-soda-lime"),
    ("concrete", "concrete-c30"),
    ("plywood", "plywood-birch"),
    ("maple", "maple-hard"),
])
def test_generic_names_state_the_assumption(text, key):
    res = mat.find_material(text, library=None)
    assert res.material.key == key
    assert res.assumption and text in res.assumption and "assumed" in res.assumption
    assert res.describe()["assumption"] == res.assumption


def test_unknown_material_lists_closest_matches():
    with pytest.raises(ToolError) as exc:
        mat.find_material("alumnium 6016", library=None)
    msg = str(exc.value)
    assert "unknown material" in msg and "Aluminium 6061-T6 (2700 kg/m^3)" in msg and "density" in msg
    with pytest.raises(ToolError) as exc:
        mat.find_material("wood", library=None)
    assert all(n in str(exc.value) for n in ("Oak (white)", "Pine (Scots)", "MDF"))
    with pytest.raises(ToolError) as exc:
        mat.find_material("xyzzy", library=None)  # nothing close: what the library holds, in a line
    msg = str(exc.value)
    assert "Built-in materials:" in msg and "list_materials" in msg and "plastic (21: ABS, PLA, PETG, ...)" in msg
    assert len(msg) < 1500
    with pytest.raises(ToolError, match="ambiguous|unknown"):
        mat.find_material("free cutting", library=None)
    with pytest.raises(ToolError):
        mat.find_material("  -- ", library=None)


def test_custom_density():
    res = mat.resolve(None, 2000.0, library=None)
    assert res.source == "custom" and res.density == 2000 and "2000" in res.name
    res = mat.resolve("Aluminium foam", 300, library=None)
    assert res.name == "Aluminium foam" and res.density == 300
    assert mat.resolve(None, None) is None
    with pytest.raises(ToolError):
        mat.custom_material(0)


# ----------------------------------------------------------------------
# FreeCAD's library (faked)
# ----------------------------------------------------------------------

LIB = [
    mat.LibraryMaterial("68b152b2-fd5e-4f10-8db0-1a2df3fe0fda", "Aluminum-6061-T6", 2700.0, "System/Standard/Metal"),
    mat.LibraryMaterial("4a96627d-6518-458c-8ccf-846f69fd8a50", "Steel-S235JR", 7800.0, "System/Standard/Metal"),
    mat.LibraryMaterial("958b7a5c-4764-4a2f-a450-2153a41fb5ec", "Steel-1C45", 7800.0, "System/Standard/Metal"),
    mat.LibraryMaterial("0e669f57-de27-4915-9a02-124f36047972", "PP-Generic", 900.0, "System/Standard/Thermoplast"),
    mat.LibraryMaterial("1826c364-d26a-43fb-8f61-288281236836", "Iron-Generic", 7874.0, "System/Standard/Metal"),
    mat.LibraryMaterial("b588224e-e8d6-47ad-ba1f-a058333fd1c6", "Wood-Generic", 700.0, "System/Standard/Wood"),
]


def test_builtin_material_uses_freecad_counterpart_with_the_same_density():
    res = mat.find_material("6061", library=LIB)
    assert res.material.key == "al-6061-t6" and res.freecad_uuid == LIB[0].uuid
    assert res.freecad_name == "Aluminum-6061-T6" and res.density == 2700
    other = [mat.LibraryMaterial(LIB[0].uuid, "Aluminum-6061-T6", 2650.0)]
    assert mat.find_material("6061", library=other).freecad_uuid is None  # densities disagree: keep ours
    # FreeCAD's S235JR is 7800 kg/m^3; the table (EN 1993-1-1) says 7850 and is not replaced
    res = mat.find_material("S235", library=LIB)
    assert res.density == 7850 and res.freecad_uuid is None


def test_freecad_library_names():
    res = mat.find_material("Aluminum-6061-T6", library=LIB)  # FreeCAD's name for a built-in material
    assert res.material.key == "al-6061-t6" and res.source == "built-in"
    res = mat.find_material("Steel-S235JR", library=LIB)  # FreeCAD's material, named exactly
    assert res.source == "FreeCAD library" and res.density == 7800 and res.freecad_uuid == LIB[1].uuid
    res = mat.find_material("1C45", library=LIB)
    assert res.name == "Steel-1C45" and res.assumption is None
    res = mat.find_material("PP-Generic", library=LIB)  # FreeCAD's polypropylene, named exactly
    assert res.name == "PP-Generic" and res.density == 900
    assert mat.find_material("PP", library=LIB).material.key == "pp"  # the short name is the library's own
    res = mat.find_material("iron", library=LIB)
    assert res.name == "Iron-Generic" and res.density == 7874 and "not a specific material" in res.assumption
    res = mat.find_material("wood", library=LIB)
    assert res.name == "Wood-Generic" and "not a specific material" in res.assumption
    with pytest.raises(ToolError) as exc:
        mat.find_material("Steel-1C46", library=LIB)
    assert "Steel-1C45 (7800 kg/m^3)" in str(exc.value)


class FakeQuantity:
    def __init__(self, kg_mm3):
        self.kg_mm3 = kg_mm3

    def getValueAs(self, unit):
        assert unit == "kg/m^3"
        return self.kg_mm3 * 1e9


class FakeFCMaterial:
    def __init__(self, uuid, name, density_kg_m3=None, directory="Standard"):
        self.UUID, self.Name, self.LibraryName, self.Directory = uuid, name, "System", directory
        self.density = density_kg_m3

    def hasPhysicalProperty(self, name):
        return name == "Density" and self.density is not None

    def getPhysicalValue(self, name):
        return FakeQuantity(self.density * 1e-9)


class FakeManager:
    def __init__(self, materials):
        self.Materials = {m.UUID: m for m in materials}

    def getMaterial(self, uuid):
        return self.Materials[uuid]


def test_load_library_keeps_materials_with_a_density():
    manager = FakeManager([
        FakeFCMaterial("7f9fd73b-50c9-41d8-b7b2-575a030c1eeb", "Default", 1.0),
        FakeFCMaterial("u1", "Brass", None, "Appearance"),
        FakeFCMaterial("u2", "PLA-Generic", 1240.0),
    ])
    lib = mat.load_library(manager)
    assert [(lm.name, round(lm.density, 6)) for lm in lib] == [("PLA-Generic", 1240.0)]
    assert mat.material_density(manager.Materials["u2"]) == pytest.approx(1240)


# ----------------------------------------------------------------------
# units and mass math
# ----------------------------------------------------------------------

def test_unit_helpers():
    assert mat.mass_kg(50000, 2700) == pytest.approx(0.135)
    assert mat.mass_g(50000, 2700) == pytest.approx(135)
    assert mat.volume_cm3(50000) == 50
    assert mat.g_cm3_to_kg_m3(2.7) == pytest.approx(2700)
    # FreeCAD's unit-density MatrixOfInertia (mm^5) of a 100x50x10 box, Ixx = V (b^2 + c^2) / 12
    assert mat.inertia_kg_mm2(50000 * (50 ** 2 + 10 ** 2) / 12, 2700) == pytest.approx(29.25)


def test_sig():
    assert sig(0.123456789) == 0.123457 and sig(123456789) == 123457000 and sig(-0.0) == 0.0
    assert sig(135.00000000000003) == 135.0 and sig(0) == 0.0


def box_tensor(m, a, b, c):
    return [[m * (b * b + c * c) / 12, 0, 0], [0, m * (a * a + c * c) / 12, 0], [0, 0, m * (a * a + b * b) / 12]]


def test_parallel_axis_combines_two_boxes_into_one():
    # two 50x50x10 boxes side by side along x are one 100x50x10 box
    props = MassProps()
    m = 0.0675
    props.add(25000, m, [25, 25, 5], box_tensor(m, 50, 50, 10))
    props.add(25000, m, [75, 25, 5], box_tensor(m, 50, 50, 10))
    assert props.mass == pytest.approx(0.135) and props.volume == 50000
    assert props.center_of_mass == pytest.approx([50, 25, 5])
    expected = box_tensor(0.135, 100, 50, 10)
    got = props.inertia()
    for i in range(3):
        assert got[i] == pytest.approx(expected[i], abs=1e-9)
    rep = props.report()
    assert rep["mass_g"] == 135.0 and rep["volume_cm3"] == 50.0
    assert rep["principal_moments_kg_mm2"] == pytest.approx([29.25, 113.625, 140.625])
    assert rep["radii_of_gyration_mm"][0] == pytest.approx(math.sqrt(29.25 / 0.135), rel=1e-5)


def test_shift_inertia_point_mass():
    t = shift_inertia([[0.0] * 3 for _ in range(3)], 2.0, [3.0, 4.0, 0.0])
    assert t == [[32.0, -24.0, 0.0], [-24.0, 18.0, 0.0], [0.0, 0.0, 50.0]]


def test_eigen_decomposition_of_rotated_tensor():
    lam = [10.0, 40.0, 50.0]
    th = math.radians(30)
    c, s = math.cos(th), math.sin(th)
    rot = [[c, -s, 0], [s, c, 0], [0, 0, 1]]
    tensor = [[sum(rot[i][k] * lam[k] * rot[j][k] for k in range(3)) for j in range(3)] for i in range(3)]
    values, vectors = eigen_sym3(tensor)
    assert values == pytest.approx(lam)
    assert vectors[0] == pytest.approx([c, s, 0], abs=1e-9)  # the axis of the smallest moment
    for val, vec in zip(values, vectors):
        tv = [sum(tensor[i][j] * vec[j] for j in range(3)) for i in range(3)]
        assert tv == pytest.approx([val * x for x in vec], abs=1e-9)
        assert sum(x * x for x in vec) == pytest.approx(1)
    rep = inertia_report(tensor, 1.0)
    assert rep["inertia_tensor_kg_mm2"][0][1] == pytest.approx(sig(tensor[0][1]))


def test_eigen_of_diagonal_tensor_keeps_global_axes():
    values, vectors = eigen_sym3([[15.6, 0, 0], [0, 4.9, 0], [0, 0, 15.6]])
    assert values == [4.9, 15.6, 15.6] and vectors == [[0, 1, 0], [1, 0, 0], [0, 0, 1]]


# ----------------------------------------------------------------------
# materials on objects (fake FreeCAD objects)
# ----------------------------------------------------------------------

class Obj:
    def __init__(self, name, type_id="Part::Box", **props):
        self.Name = self.Label = name
        self.TypeId = type_id
        self.InList = []
        self.parent = None
        self.extensions = set()
        self.PropertiesList = list(props)
        for k, v in props.items():
            setattr(self, k, v)
        self.Shape = object()

    def addProperty(self, ptype, name, group, doc):
        self.PropertiesList.append(name)
        setattr(self, name, "" if ptype.endswith("String") else 0.0)

    def removeProperty(self, name):
        self.PropertiesList.remove(name)
        delattr(self, name)

    def getParentGeoFeatureGroup(self):
        return self.parent

    def hasExtension(self, name):
        return name in self.extensions


def test_custom_properties_roundtrip():
    box = Obj("Box")
    assert mat.object_material(box) is None
    res = mat.find_material("S355", library=None)
    assert mat.assign_material(box, res) == "CopilotMaterial"
    got = mat.object_material(box)
    assert (got.name, got.density, got.stored_in, got.owner) == ("Structural steel S355", 7850, "CopilotMaterial", "Box")
    assert mat.clear_material(box) and mat.object_material(box) is None
    assert "CopilotDensity" not in box.PropertiesList


def test_partdesign_features_use_their_body():
    body = Obj("Body", "PartDesign::Body")
    pad = Obj("Pad", "PartDesign::Pad")
    pad.parent = body
    target, note = mat.write_target(pad)
    assert target is body and "Body" in note
    mat.assign_material(body, mat.find_material("PLA", library=None))
    assert mat.object_material(pad).name == "PLA"


def test_derived_features_inherit_from_their_inputs():
    box, cyl = Obj("Box"), Obj("Cylinder", "Part::Cylinder")
    cut = Obj("Cut", "Part::Cut", Base=box, Tool=cyl)
    fuse = Obj("Fuse", "Part::MultiFuse", Shapes=[box, cyl])
    fillet = Obj("Fillet", "Part::Fillet", Base=cut)
    mat.assign_material(box, mat.find_material("7075", library=None))
    assert mat.object_material(fillet).name == "Aluminium 7075-T6"  # through the cut, tool ignored
    assert mat.object_material(fuse) is None  # the cylinder has no material
    mat.assign_material(cyl, mat.find_material("PEEK", library=None))
    assert mat.object_material(fuse) is None  # inputs disagree
    mat.assign_material(fillet, mat.custom_material(1000, "Resin"))
    assert mat.object_material(fillet).name == "Resin"  # its own material wins


def test_links_use_the_linked_object_unless_they_have_their_own():
    box = Obj("Box")
    link = Obj("Link", "App::Link", LinkedObject=box)
    link.extensions.add("App::LinkBaseExtension")
    link.Document = box.Document = "doc"
    mat.assign_material(box, mat.find_material("PC", library=None))
    assert mat.object_material(link).name == "Polycarbonate (PC)"
    target, note = mat.write_target(link)
    assert target is box and "link" in note
    mat.assign_material(link, mat.custom_material(1500))
    assert mat.object_material(link).density == 1500


# ----------------------------------------------------------------------
# registry
# ----------------------------------------------------------------------

def test_tools_are_registered():
    reg = build_registry()
    assert reg.get("set_material").mutates and not reg.get("set_material").risky
    assert not reg.get("mass_properties").mutates
    props = reg.get("mass_properties").parameters["properties"]
    assert set(props) == {"objects", "material", "density"}
    assert "Built-in materials" in reg.get("set_material").description
