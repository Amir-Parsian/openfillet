"""Comparing versions and making review files with a real FreeCAD (openfillet/web/review.py)."""

import json

from openfillet.web import review_package

from test_web_freecad import web  # noqa: F401 - the fixture


def model(svc, pid, build, label):
    """Change the project's model as a command would, and return the new version's number."""
    rt = svc._rt(pid)

    def job():
        build(svc.backend.App.ActiveDocument)
        svc.backend.App.ActiveDocument.recompute()
        svc.backend.save()
        return svc._record_version(rt, "command", label)

    return svc.in_project(rt, job)["id"]


def project(svc):
    pid = svc.create_project("Bracket")["id"]

    def first(doc):
        plate = doc.addObject("Part::Box", "Plate")
        plate.Length, plate.Width, plate.Height = 60, 40, 8
        pin = doc.addObject("Part::Cylinder", "Pin")
        pin.Radius, pin.Height = 4, 30
        pin.Placement.Base.x = 80
        rib = doc.addObject("Part::Box", "Rib")
        rib.Length, rib.Width, rib.Height = 5, 40, 20
        rib.Placement.Base.z = 20

    def second(doc):
        doc.Plate.Length = 70
        doc.Pin.Placement.Base.x = 90
        doc.removeObject("Rib")
        ball = doc.addObject("Part::Sphere", "Ball")
        ball.Radius = 6
        ball.Placement.Base.x = -20

    return pid, model(svc, pid, first, "first"), model(svc, pid, second, "second")


def test_two_versions_compared(web):
    svc = web[0]
    pid, a, b = project(svc)
    active = svc.backend.App.ActiveDocument.Name
    documents = set(svc.backend.App.listDocuments())
    result = svc.review.compare(pid, a, b)
    # the project stays the open document, and nothing is left behind
    assert svc.backend.App.ActiveDocument.Name == active and set(svc.backend.App.listDocuments()) == documents

    parts = {p["name"]: p for p in result["parts"]}
    assert {n: p["status"] for n, p in parts.items()} == {
        "Ball": "added", "Rib": "removed", "Plate": "changed", "Pin": "moved"}
    plate = {row[0]: row[1:] for row in parts["Plate"]["details"]}
    assert plate["Size"] == ["60 × 40 × 8 mm", "70 × 40 × 8 mm"]
    assert plate["Volume"] == ["19200 mm³", "22400 mm³ (+16.7 %)"]
    # the face at x = 0 is the same one; the other five grew or moved
    assert len(parts["Plate"]["before_faces"]) == len(parts["Plate"]["after_faces"]) == 5
    rows = {(p["name"], r[0]): r[1:] for p in result["parameters"] for r in p["rows"]}
    assert rows[("Plate", "Length")] == ["60 mm", "70 mm"]
    assert ("Plate", "Width") not in rows
    assert svc.review.compare(pid, b, b)["parts"] == []


def test_a_version_opened_again_is_the_same(web):
    """Undo and a restart load the model from its file; what FreeCAD then saves must not look changed."""
    svc, _worker, _provider, restart = web
    pid, a, b = project(svc)
    svc.undo(pid)
    again = model(svc, pid, lambda doc: setattr(doc.Plate, "Height", 9), "thicker")
    result = svc.review.compare(pid, a, again)
    assert [(p["name"], p["status"]) for p in result["parts"]] == [("Plate", "changed")]
    assert result["unchanged"] == 2
    assert [(p["name"], r[0]) for p in result["parameters"] for r in p["rows"]] == [("Plate", "Height")]


def test_mass_sketches_and_moves_inside_an_assembly(web):
    svc = web[0]
    pid = svc.create_project("Sketched")["id"]

    def first(doc):
        import Part
        import Sketcher
        from FreeCAD import Vector

        body = doc.addObject("PartDesign::Body", "Body")
        sketch = body.newObject("Sketcher::SketchObject", "Sketch")
        sketch.addGeometry(Part.Circle(Vector(0, 0, 0), Vector(0, 0, 1), 10), False)
        sketch.addConstraint(Sketcher.Constraint("Radius", 0, 10))
        sketch.renameConstraint(0, "rim")
        doc.recompute()
        pad = body.newObject("PartDesign::Pad", "Pad")
        pad.Profile, pad.Length = sketch, 10
        group = doc.addObject("App::Part", "Unit")
        box = doc.addObject("Part::Box", "Block")
        group.addObject(box)

    def second(doc):
        doc.Sketch.setDatum("rim", 12)
        doc.Unit.Placement.Base.x = 50

    a = model(svc, pid, first, "first")
    svc.run_command(pid, "set_material", {"objects": ["Body"], "material": "steel"})
    b = model(svc, pid, second, "second")
    result = svc.review.compare(pid, a, b)
    parts = {p["name"]: p for p in result["parts"]}
    assert parts["Body"]["status"] == "changed" and parts["Block"]["status"] == "moved"
    assert {"Material", "Mass"} <= {r[0] for r in parts["Body"]["details"]}
    rows = {(p["name"], r[0]): r[1:] for p in result["parameters"] for r in p["rows"]}
    assert rows[("Sketch", "Dimension rim")] == ["10 mm", "12 mm"]


def test_a_package_of_a_real_model_reads_back(web):
    svc = web[0]
    pid, a, b = project(svc)
    anchor = {"object": "Plate", "label": "Plate", "element": "Face1"}
    svc.review.add(pid, {"kind": "comment", "author": "Ana", "text": "Thicker?", "version": {"id": b}, "anchor": anchor})
    made = svc.review.package(pid, {"version": b, "baseline": a, "comments": True, "sender": "Ben"})
    assert made["contents"]["people"] == ["Ana"] and sorted(made["contents"]["parts"]) == ["Ball", "Pin", "Plate"]
    name, raw = svc.review.package_file(pid, made["token"])
    assert name == "Bracket v%d review.html" % b
    kind, data = review_package.read(raw)
    assert kind == "package"
    assert data["version"]["scene"] == json.loads(json.dumps(svc.review.version(pid, b)["scene"]))
    assert data["comparison"] == svc.review.compare(pid, a, b)
