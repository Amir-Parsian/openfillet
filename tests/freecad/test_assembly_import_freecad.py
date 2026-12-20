"""Assemblies from multi-body STEP files (import_assembly) and fasteners joined into assemblies."""

import math

import pytest

from test_assembly_freecad import bb_list, close, has_solver
from test_standard_parts_freecad import CORNERS, _plate


def bolt_shape(App):
    """A hex head bolt: its in-plane moments of inertia are equal, so the hexagon's corners have to
    line the copies up."""
    import Part

    hexagon = Part.makePolygon([App.Vector(5 * math.cos(k * math.pi / 3), 5 * math.sin(k * math.pi / 3), 0)
                                for k in range(7)])
    head = Part.Face(hexagon).extrude(App.Vector(0, 0, 4))
    return head.fuse(Part.makeCylinder(2.5, 20, App.Vector(0, 0, -20))).removeSplitter()


def placed(shape, pl):
    s = shape.copy()
    s.Placement = pl.multiply(s.Placement)
    return s


def scene(App):
    """(label, shape) of a plate, three bolts turned every which way and a bracket, none touching."""
    import Part

    bolt = bolt_shape(App)
    return [
        ("Plate", Part.makeBox(60, 40, 5)),
        ("Bolt", placed(bolt, App.Placement(App.Vector(10, 10, 30), App.Rotation(App.Vector(0, 0, 1), 17)))),
        ("Bolt", placed(bolt, App.Placement(App.Vector(40, 10, 30), App.Rotation(App.Vector(1, 0, 0), 90)))),
        ("Bolt", placed(bolt, App.Placement(App.Vector(30, 80, 30), App.Rotation(App.Vector(1, 1, 1), 50)))),
        ("Bracket", Part.makeBox(10, 10, 30, App.Vector(100, 0, 0))),
    ]


def boxes(shapes):
    return sorted((bb_list(s.BoundBox) for s in shapes), key=lambda b: [round(x, 2) for x in b])


def assembly_boxes(doc, out):
    import Part

    asm = doc.getObject(out["assembly"])
    return boxes([Part.getShape(asm, lk + ".") for row in out["rows"] for lk in row["links"]])


def same_boxes(got, want):
    return len(got) == len(want) and all(close(g, w, 1e-3) for g, w in zip(got, want))


def test_compound_step_becomes_an_assembly_with_linked_bolts(App, run, doc, tmp_path):
    import Part

    items = scene(App)
    path = str(tmp_path / "fixture.step")
    Part.makeCompound([s for _, s in items]).exportStep(path)
    out = run("import_assembly", path=path)
    assert out["solids"] == 5 and out["parts"] == 3
    assert sorted(row["quantity"] for row in out["rows"]) == [1, 1, 3]
    assert same_boxes(assembly_boxes(doc, out), boxes([s for _, s in items]))
    asm = doc.getObject(out["assembly"])
    assert asm.Label == "fixture"
    # nothing of the import is left but the sources (hidden) and the assembly
    assert all(not o.Visibility for o in doc.Objects if o.TypeId == "Part::Feature")
    bom = run("bill_of_materials", assembly=asm.Name)
    assert sorted(row["quantity"] for row in bom["rows"]) == [1, 1, 3]
    clash = run("check_interference", objects=[asm.Name])
    assert clash["parts"] == 5 and clash["interferences"] == 0
    if has_solver(App):
        from openfillet.tools import assembly_api as api

        assert out["grounded"] and [o.Name for o in api.grounded(asm)] == [out["grounded"]]
        # the grounded part is the file's first solid, the plate
        assert close(bb_list(Part.getShape(asm, out["grounded"] + ".").BoundBox), [0, 0, 0, 60, 40, 5], 1e-3)


def test_structured_step_keeps_names_and_instances(App, run, doc, tmp_path):
    import Import

    src = App.newDocument("StepSource")
    try:
        objs = []
        bolt = src.addObject("Part::Feature", "Bolt")
        bolt.Shape = bolt_shape(App)
        for label, shape in scene(App):
            if label == "Bolt":
                link = src.addObject("App::Link", "BoltLink")
                link.LinkedObject = bolt
                link.Placement = shape.Placement
                objs.append(link)
            else:
                o = src.addObject("Part::Feature", label)
                o.Shape = shape
                objs.append(o)
        src.recompute()
        path = str(tmp_path / "structured.step")
        Import.export(objs, path)
    finally:
        App.closeDocument(src.Name)
        App.setActiveDocument(doc.Name)
    out = run("import_assembly", path=path, label="Fixture")
    rows = {row["label"].rstrip("0123456789"): row for row in out["rows"]}
    assert out["parts"] == 3 and rows["Bolt"]["quantity"] == 3, out["rows"]
    assert same_boxes(assembly_boxes(doc, out), boxes([s for _, s in scene(App)]))
    assert doc.getObject(out["assembly"]).Label == "Fixture"


def test_import_assembly_without_merging_and_errors(App, run, doc, tmp_path):
    import Part

    items = scene(App)
    path = str(tmp_path / "loose.step")
    Part.makeCompound([s for _, s in items]).exportStep(path)
    out = run("import_assembly", path=path, merge_identical=False)
    assert out["parts"] == 5 and all(row["quantity"] == 1 for row in out["rows"])
    assert same_boxes(assembly_boxes(doc, out), boxes([s for _, s in items]))
    res = run.raw("import_assembly", path=str(tmp_path / "missing.step"))
    assert res.is_error and "not found" in res.text
    res = run.raw("import_assembly", path=str(tmp_path / "part.stl"))
    assert res.is_error and "STEP, IGES and BREP" in res.text
    # a mirror image is not the same part: three arms of different lengths along x, y and z
    arms = Part.makeBox(10, 1, 1).fuse(Part.makeBox(1, 6, 1)).fuse(Part.makeBox(1, 1, 3)).removeSplitter()
    turned = placed(arms, App.Placement(App.Vector(30, 0, 0), App.Rotation(App.Vector(0, 0, 1), 90)))
    mirrored = placed(arms, App.Placement(App.Vector(60, 0, 0), App.Rotation())).mirror(
        App.Vector(60, 0, 0), App.Vector(1, 0, 0))
    path2 = str(tmp_path / "mirrored.step")
    Part.makeCompound([arms, turned, mirrored]).exportStep(path2)
    rows = run("import_assembly", path=path2)["rows"]
    assert sorted(row["quantity"] for row in rows) == [1, 2]


# ----------------------------------------------------------------------
# fasten in an assembly
# ----------------------------------------------------------------------

@pytest.fixture
def fixture_plate(App, run, doc):
    if not has_solver(App):
        pytest.skip("this FreeCAD has no Assembly workbench")
    obj, top = _plate(run, "Part")
    cut = run("hole", object=obj, face=top, positions=CORNERS, size="M5", head="counterbore", through_all=True)
    run("create_assembly", label="Fixture")
    return cut["created"]["name"]


def test_fasten_the_source_of_an_assembly_part_joins_the_screws(App, run, doc, fixture_plate):
    import Part

    from openfillet.tools import assembly_api as api

    part = run("add_part", source=fixture_plate, position=[100, 0, 0])["added"]["name"]
    out = run("fasten", object=fixture_plate, size="M5")  # the drilled source: fastened where it is used
    asm = doc.getObject(out["assembly"])
    assert out["object"] == part and out["fastened"] == 4 and out["joints"].startswith("4 Fixed joints")
    held = [j for j in api.joints(asm) if j.Label.startswith("Fastened")]
    assert len(held) == 4 and all(api.joint_type(j) == "Fixed" for j in held)
    plate = doc.getObject(part)
    before = {n: bb_list(Part.getShape(asm, n + ".").BoundBox) for n in out["created"]}
    assert all(b[0] > 100 - 1e-6 for b in before.values())  # where the link is, not the source
    # the joints hold the screws to the plate: one pushed away goes back when the assembly is solved
    name = out["created"][0]
    screw = doc.getObject(name)
    screw.Placement = App.Placement(screw.Placement.Base + App.Vector(0, 25, 0), screw.Placement.Rotation)
    assert bb_list(Part.getShape(asm, name + ".").BoundBox)[1] == pytest.approx(before[name][1] + 25, abs=1e-6)
    api.solve(asm)
    for n, b in before.items():
        assert close(bb_list(Part.getShape(asm, n + ".").BoundBox), b, 1e-4), n
    assert plate.Placement.Base.x == pytest.approx(100)
    bom = {row["label"]: row for row in run("bill_of_materials", assembly=asm.Name)["rows"]}
    assert bom["ISO 4762 M5x16"]["quantity"] == 4


def test_fasten_a_part_used_twice_asks_for_the_instance(App, run, doc, fixture_plate):
    run("add_part", source=fixture_plate)
    run("add_part", source=fixture_plate, position=[100, 0, 0])
    res = run.raw("fasten", object=fixture_plate, size="M5")
    assert res.is_error and "name the instance" in res.text
