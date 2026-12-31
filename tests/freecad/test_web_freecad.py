"""Web app service with a real FreeCAD: upload CAD files, change them through the copilot, download them.

FreeCAD runs on the test's main thread (as it does in ``openfillet serve``); chat turns run in their
own threads and the test pumps the FreeCAD job queue until a turn is done.
"""

import json
import math
import os
import zipfile

import pytest

from openfillet.config import Profile, Settings
from openfillet.llm import ChatResponse, Message, ProviderConfig
from openfillet.llm.base import Provider
from openfillet.llm.types import STOP_END, STOP_TOOL_USE, TextBlock, ToolCall
from openfillet.web.service import COMMANDS_PREFIX, FreeCADBackend, FreeCADWorker, ProjectService
from openfillet.web.store import ProjectStore, StoreError

BOX_VOLUME = 40 * 30 * 10
HOLE_VOLUME = math.pi * 5 ** 2 * 10


class Scripted(Provider):
    kind = "fake"

    def __init__(self):
        super().__init__(ProviderConfig(kind="fake", model="fake"))
        self.script = []
        self.requests = []

    def generate(self, request, on_event=None, cancel=None):
        self.requests.append(list(request.messages))
        step = self.script.pop(0)
        if isinstance(step, str):
            return ChatResponse(Message("assistant", [TextBlock(step)]), STOP_END)
        return ChatResponse(Message("assistant", list(step)), STOP_TOOL_USE)


@pytest.fixture
def web(tmp_path, App):
    worker = FreeCADWorker()
    worker.bind()
    settings = Settings(profiles=[Profile.from_preset("ollama")])
    settings.active_profile = settings.profiles[0].id
    provider = Scripted()
    store = ProjectStore(str(tmp_path / "projects"))
    services = []

    def new_service():
        services.append(ProjectService(store, FreeCADBackend(), worker, settings_loader=lambda: settings,
                                       provider_factory=lambda profile: provider))
        return services[-1]

    yield new_service(), worker, provider, new_service
    for svc in services:
        for rt in svc._runtimes.values():
            if rt.doc_name in App.listDocuments():
                App.closeDocument(rt.doc_name)


def chat(svc, worker, pid, text):
    turn = svc.turn(pid, svc.start_turn(pid, text))
    worker.run(until=lambda: turn.done)
    return turn.events


def upload(svc, pid, path, name=None):
    with open(path, "rb") as fh:
        return svc.upload(pid, name or os.path.basename(path), fh, os.path.getsize(path))


def volume_of(path):
    import Part

    shape = Part.Shape()
    shape.read(path)
    return shape.Volume


@pytest.fixture
def plate_step(tmp_path):
    import Part

    path = str(tmp_path / "plate.step")
    Part.makeBox(40, 30, 10).exportStep(path)
    return path


def test_upload_change_and_download(web, plate_step, tmp_path):
    svc, worker, provider, new_service = web
    pid = svc.create_project("Plate")["id"]
    res = upload(svc, pid, plate_step)
    assert res["import_error"] is None and res["imported"]["count"] >= 1, res
    base = res["imported"]["objects"][0]
    assert base == "plate"  # not FreeCAD's generic "Open CASCADE STEP translator ..." label
    assert svc.project(pid)["default_format"] == "step"

    outside = str(tmp_path / "escape.stl")
    provider.script = [
        [ToolCall("a", "create_primitive",
                  {"kind": "cylinder", "radius": 5, "height": 10, "position": [20, 15, 0], "label": "Hole"})],
        [ToolCall("b", "boolean", {"operation": "cut", "base": base, "tools": ["Hole"], "label": "Plate with hole"})],
        [ToolCall("c", "export_file", {"path": "exports/plate.stl"}),
         ToolCall("d", "export_file", {"path": outside})],
        "Cut a 10 mm hole through the plate.",
    ]
    events = chat(svc, worker, pid, "Drill a 10 mm hole through the middle")
    ends = [e for e in events if e["kind"] == "tool_end"]
    assert [e["state"] for e in ends] == ["ok", "ok", "ok", "error"], [e["result"] for e in ends]
    assert "project folder" in ends[3]["result"] and not os.path.exists(outside)
    assert events[-1]["kind"] == "done" and events[-1]["status"] == "done"
    files = {f["name"]: f for f in events[-1]["files"]}
    assert files["exports/plate.stl"]["source"] == "copilot" and files["exports/plate.stl"]["size"] > 0

    # the changed model downloads under the uploaded file's name, in any format
    path, name, omitted = svc.export_model(pid, "step")
    assert name == "plate.step" and omitted == []
    assert abs(volume_of(path) - (BOX_VOLUME - HOLE_VOLUME)) < 1
    for fmt, ext in (("stl", ".stl"), ("obj", ".obj"), ("3mf", ".3mf"), ("iges", ".iges"), ("brep", ".brep")):
        path, name, _ = svc.export_model(pid, fmt)
        assert name == "plate" + ext and os.path.getsize(path) > 100, fmt
    path, name, _ = svc.export_model(pid, "fcstd")
    assert name == "plate.FCStd" and "Document.xml" in zipfile.ZipFile(path).namelist()

    # the model on disk is saved, and a restarted server reopens it
    assert os.path.getsize(svc.store.model_path(pid)) > 0
    svc.worker.call(svc.backend.close_document, svc._runtimes[pid].doc_name)
    fresh = new_service()
    path = fresh.export_model(pid, "step")[0]
    assert abs(volume_of(path) - (BOX_VOLUME - HOLE_VOLUME)) < 1
    assert [e["kind"] for e in fresh.project(pid)["transcript"]].count("tool") == 4


def test_undo_turn_restores_the_upload(web, plate_step):
    svc, worker, provider, _ = web
    pid = svc.create_project("Plate")["id"]
    base = upload(svc, pid, plate_step)["imported"]["objects"][0]
    provider.script = [
        [ToolCall("a", "fillet", {"object": base, "radius": 2, "edges": ["Edge1", "Edge3"]})],
        "Rounded two edges.",
    ]
    events = chat(svc, worker, pid, "round two edges")
    assert [e["state"] for e in events if e["kind"] == "tool_end"] == ["ok"]
    changed = volume_of(svc.export_model(pid, "brep")[0])
    assert changed < BOX_VOLUME - 1
    assert svc.undo_turn(pid) == 1
    assert abs(volume_of(svc.export_model(pid, "brep")[0]) - BOX_VOLUME) < 1e-6


def test_projects_have_separate_models(web, plate_step):
    svc, worker, provider, _ = web
    a = svc.create_project("A")["id"]
    b = svc.create_project("B")["id"]
    upload(svc, a, plate_step)
    provider.script = [[ToolCall("x", "create_primitive", {"kind": "sphere", "radius": 10})], "A sphere."]
    chat(svc, worker, b, "make a 20 mm ball")
    assert abs(volume_of(svc.export_model(a, "step")[0]) - BOX_VOLUME) < 1
    assert abs(volume_of(svc.export_model(b, "step")[0]) - 4 / 3 * math.pi * 1000) < 1
    assert svc.export_model(b, "step")[1] == "B.step"  # no upload: named after the project


def test_mesh_and_freecad_uploads(web, tmp_path, App):
    import Mesh
    import Part

    svc, worker, provider, _ = web
    stl = str(tmp_path / "bunny.stl")
    Mesh.Mesh(Part.makeBox(10, 10, 10).tessellate(0.1)).write(stl)
    pid = svc.create_project("Mesh")["id"]
    res = upload(svc, pid, stl)
    assert res["imported"]["count"] == 1
    path, name, _ = svc.export_model(pid, "stl")
    assert name == "bunny.stl" and os.path.getsize(path) > 0
    with pytest.raises(StoreError) as exc:
        svc.export_model(pid, "step")
    assert exc.value.status == 409 and "mesh" in str(exc.value)
    # with a solid next to the mesh, CAD downloads hold the solid and say which mesh was left out
    provider.script = [[ToolCall("x", "create_primitive", {"kind": "box", "length": 5, "width": 5, "height": 5})],
                       "A box."]
    chat(svc, worker, pid, "add a 5 mm cube")
    path, name, omitted = svc.export_model(pid, "step")
    assert omitted == ["bunny"] and abs(volume_of(path) - 125) < 1e-6
    assert svc.export_model(pid, "stl")[2] == []

    src = App.newDocument("Source")
    src.addObject("Part::Cylinder", "Shaft")
    src.recompute()
    fcstd = str(tmp_path / "shaft.FCStd")
    src.saveAs(fcstd)
    App.closeDocument(src.Name)
    pid = svc.create_project("FreeCAD file")["id"]
    res = upload(svc, pid, fcstd)
    assert res["import_error"] is None and "Shaft" in res["imported"]["objects"]
    assert svc.project(pid)["default_format"] == "fcstd"
    path, name, _ = svc.export_model(pid, "fcstd")
    assert name == "shaft.FCStd" and os.path.getsize(path) > 0

    bad = str(tmp_path / "broken.step")
    with open(bad, "w") as fh:
        fh.write("this is not STEP")
    res = upload(svc, pid, bad)
    assert res["file"] == "broken.step" and (res["import_error"] or res["imported"]["count"] == 0)


def test_materials_survive_a_server_restart(web, plate_step):
    svc, worker, provider, new_service = web
    pid = svc.create_project("Plate")["id"]
    base = upload(svc, pid, plate_step)["imported"]["objects"][0]
    plate_g = BOX_VOLUME * 2700e-6  # 6061 at 2700 kg/m^3
    provider.script = [
        [ToolCall("a", "set_material", {"objects": [base], "material": "aluminium"})],
        [ToolCall("b", "mass_properties", {"objects": [base]})],
        "The plate is aluminium 6061-T6 and weighs 32.4 g.",
    ]
    events = chat(svc, worker, pid, "make it aluminium and weigh it")
    ends = [e for e in events if e["kind"] == "tool_end"]
    assert [e["state"] for e in ends] == ["ok", "ok"], [e["result"] for e in ends]
    assert abs(json.loads(ends[1]["result"])["mass_g"] - plate_g) < 1e-6

    svc.worker.call(svc.backend.close_document, svc._runtimes[pid].doc_name)
    fresh = new_service()
    provider.script = [[ToolCall("c", "mass_properties", {"objects": [base]})], "Still 32.4 g."]
    events = chat(fresh, worker, pid, "weigh it again")
    result = json.loads([e for e in events if e["kind"] == "tool_end"][0]["result"])
    assert result["material"] == "Aluminium 6061-T6" and result["density_source"] == "assigned"
    assert abs(result["mass_g"] - plate_g) < 1e-6
    rt = fresh._runtimes[pid]
    assert '["Aluminium 6061-T6"]' in fresh.in_project(rt, lambda: fresh.backend.describe(rt.ctx))


def test_mesh_selection_and_fillet_of_picked_edges(web, plate_step):
    svc, worker, provider, _ = web
    pid = svc.create_project("Plate")["id"]
    empty = svc.mesh(pid)
    assert json.loads(empty.body)["objects"] == []
    base = upload(svc, pid, plate_step)["imported"]["objects"][0]
    mesh = svc.mesh(pid)
    data = json.loads(mesh.body)
    (obj,) = data["objects"]
    assert obj["label"] == "plate" and obj["faces"] == 6 and obj["edges"] == 12 and obj["kind"] == "shape"
    assert svc.mesh(pid) is mesh and mesh.gzipped()  # cached until the model changes
    name = obj["name"]

    # picked elements are checked against the model
    for bad in ([{"object": name, "elements": ["Edge13"]}], [{"object": "Nope", "elements": []}]):
        try:
            svc.start_turn(pid, "fillet", bad)
            raise AssertionError("accepted %r" % bad)
        except StoreError as exc:
            assert exc.status == 409

    provider.script = [[ToolCall("f", "get_selection", {}),
                        ToolCall("g", "fillet", {"object": name, "radius": 1, "edges": ["Edge1", "Edge3"]})], "Done."]
    turn = svc.turn(pid, svc.start_turn(pid, "fillet these edges by 1 mm",
                                         [{"object": name, "elements": ["Edge1", "Edge3"]}],
                                         {"direction": [1, -1, 1], "up": [0, 0, 1]}))
    worker.run(until=lambda: turn.done)
    context = provider.requests[0][-1].content[0].text
    assert 'User selection: %s "plate": Edge1, Edge3' % name in context
    ends = [e for e in turn.events if e["kind"] == "tool_end"]
    assert [e["state"] for e in ends] == ["ok", "ok"], ends
    assert json.loads(ends[0]["result"])["selection"][0]["elements"] == ["Edge1", "Edge3"]
    changed = svc.mesh(pid)
    assert changed.etag != mesh.etag
    names = [o["name"] for o in json.loads(changed.body)["objects"]]
    assert name not in names and len(names) == 1  # the fillet replaced the plate in the view
    assert volume_of(svc.export_model(pid, "brep")[0]) < BOX_VOLUME - 1
    assert svc.undo_turn(pid) == 1
    assert svc.mesh(pid).etag != changed.etag


def test_design_tree_follows_the_model(web, plate_step):
    svc, worker, provider, _ = web
    pid = svc.create_project("Plate")["id"]
    assert svc.tree(pid)["objects"] == []
    base = upload(svc, pid, plate_step)["imported"]["objects"][0]
    first = svc.tree(pid)
    assert [(n["label"], n["icon"], n["type"]) for n in first["objects"]] == [(base, "solid", "Part::Feature")]

    provider.script = [
        [ToolCall("a", "create_primitive",
                  {"kind": "cylinder", "radius": 5, "height": 10, "position": [20, 15, 0], "label": "Hole"})],
        [ToolCall("b", "boolean", {"operation": "cut", "base": base, "tools": ["Hole"], "label": "Plate with hole"})],
        [ToolCall("c", "fillet", {"object": "Plate with hole", "radius": 1, "edges": ["Edge1"], "label": "Rounded"})],
        "Done.",
    ]
    events = chat(svc, worker, pid, "Drill a hole and round an edge")
    assert [e["state"] for e in events if e["kind"] == "tool_end"] == ["ok", "ok", "ok"]
    tree = svc.tree(pid)
    assert tree["key"] != first["key"] and tree["count"] == 4

    def outline(nodes, depth=0):
        out = []
        for n in nodes:
            out.append("%s%s [%s]%s" % ("  " * depth, n["label"], n["icon"], "" if n["visible"] else " hidden"))
            out.extend(outline(n.get("children", []), depth + 1))
        return out

    # as in FreeCAD's model tree: each feature holds the shapes it was made from, which are hidden
    assert outline(tree["objects"]) == [
        "Rounded [dressup]",
        "  Plate with hole [cut] hidden",
        "    plate [solid] hidden",
        "    Hole [primitive] hidden",
    ]
    assert svc.tree(pid)["key"] == tree["key"]

    # a node picked in the tree reaches the copilot as a whole object, even one the 3D view does not show
    hole = tree["objects"][0]["children"][0]["children"][1]["name"]
    assert hole not in [o["name"] for o in json.loads(svc.mesh(pid).body)["objects"]]
    provider.script = ["It is the 10 mm cylinder that was cut out."]
    turn = svc.turn(pid, svc.start_turn(pid, "what is this?", [{"object": hole, "elements": []}]))
    worker.run(until=lambda: turn.done)
    assert 'User selection: %s "Hole"' % hole in provider.requests[-1][-1].content[0].text

    assert svc.history(pid)["versions"][0]["label"] == "Drill a hole and round an edge"  # the question made no version
    provider.script = [[ToolCall("d", "delete_objects", {"objects": ["Rounded"]})], "Deleted."]
    chat(svc, worker, pid, "remove the fillet")
    assert [n["label"] for n in svc.tree(pid)["objects"]] == ["Plate with hole"]


def test_properties_of_what_the_user_clicks(web, plate_step):
    from openfillet.scene.properties import num

    svc, worker, provider, _ = web
    pid = svc.create_project("Plate")["id"]
    upload(svc, pid, plate_step)
    plate = svc.tree(pid)["objects"][0]

    def rows(name, element="", section=None):
        data = svc.properties(pid, name, element)
        section = section or ("element" if element else "overview")
        found = [s for s in data["sections"] if s["id"] == section]
        assert found, "no %s section; got %s" % (section, [(s["id"], [r["name"] for r in s["rows"]])
                                                           for s in data["sections"]])
        return {r["name"]: r["value"] for r in found[0]["rows"]}

    def elements(name, kind):
        out, n = [], 1
        while True:
            try:
                out.append(rows(name, "%s%d" % (kind, n)))
            except StoreError as exc:
                assert exc.status == 404 and "there is no %s%d" % (kind, n) in str(exc)
                return out
            n += 1

    data = svc.properties(pid, plate["name"])
    assert (data["label"], data["type"], data["icon"], data["element"], data["error"]) == \
        (plate["label"], "Part::Feature", "solid", None, "")
    overview = rows(plate["name"])
    assert {k: overview[k] for k in ("Size", "Volume", "Surface area", "Center of mass", "Topology")} == {
        "Size": "40 × 30 × 10 mm", "Volume": "12000 mm³", "Surface area": "3800 mm²",
        "Center of mass": "(20, 15, 5) mm", "Topology": "1 solid, 6 faces, 12 edges"}
    assert rows(plate["name"], section="group:Base")["Placement"] == "(0, 0, 0) mm"

    # the faces and edges the 3D view names: the top face is 40 x 30 at z = 10, facing up
    faces = elements(plate["name"], "Face")
    assert len(faces) == 6
    assert [f for f in faces if f["Normal"] == "+Z"] == [
        {"Surface": "Plane", "Area": "1200 mm²", "Center": "(20, 15, 10) mm", "Normal": "+Z"}]
    edges = elements(plate["name"], "Edge")
    assert len(edges) == 12 and {e["Curve"] for e in edges} == {"Line"}
    assert sorted(e["Length"] for e in edges) == ["10 mm"] * 4 + ["30 mm"] * 4 + ["40 mm"] * 4

    # a primitive shows its parameters (with the expressions that drive them); a hole its diameter
    provider.script = [
        [ToolCall("a", "create_primitive",
                  {"kind": "cylinder", "radius": 5, "height": 10, "position": [20, 15, 0], "label": "Hole"})],
        [ToolCall("b", "set_expression", {"object": "Hole", "property": "Height", "expression": "Radius * 2"})],
        [ToolCall("c", "boolean", {"operation": "cut", "base": plate["label"], "tools": ["Hole"],
                                   "label": "Plate with hole"})],
        "Done.",
    ]
    events = chat(svc, worker, pid, "Drill a 10 mm hole")
    assert [e["state"] for e in events if e["kind"] == "tool_end"] == ["ok", "ok", "ok"]
    cut = svc.tree(pid)["objects"][0]
    hole = [n for n in cut["children"] if n["label"] == "Hole"][0]
    data = svc.properties(pid, hole["name"])
    ids = [sec["id"] for sec in data["sections"]]
    assert data["icon"] == "primitive" and ids[0] == "overview" and ids[-1] == "group:Base"
    assert ids.index("group:Cylinder") < ids.index("group:Base")  # its own settings before FreeCAD's common ones
    cylinder = {r["name"]: r for sec in data["sections"] if sec["id"] == "group:Cylinder" for r in sec["rows"]}
    assert cylinder["Radius"]["value"] == "5 mm" and cylinder["Height"]["value"] == "10 mm"
    assert cylinder["Height"]["expression"] == "= Radius * 2" and cylinder["Angle"]["value"] == "360°"
    assert rows(hole["name"], section="group:Base")["Placement"] == "(20, 15, 0) mm"

    walls = [f for f in elements(cut["name"], "Face") if f["Surface"] == "Cylinder"]
    assert len(walls) == 1 and walls[0]["Diameter"] == "10 mm" and walls[0]["Axis"] in ("+Z", "-Z")
    assert walls[0]["Axis through"].startswith("(20, 15, ")
    rims = [e for e in elements(cut["name"], "Edge") if e["Curve"] == "Circle"]
    assert len(rims) == 2 and {e["Diameter"] for e in rims} == {"10 mm"}
    assert rows(cut["name"])["Volume"] == "%s mm³" % num(BOX_VOLUME - HOLE_VOLUME)


def test_assembly_download_keeps_every_part_in_place(web, plate_step, tmp_path, App):
    import Import
    import Mesh
    import Part

    from openfillet.tools.fc import global_shape

    svc, worker, provider, _ = web
    pin_step = str(tmp_path / "pin.step")
    Part.makeCylinder(3, 20).exportStep(pin_step)
    pid = svc.create_project("Fixture")["id"]
    plate = upload(svc, pid, plate_step)["imported"]["objects"][0]
    pin = upload(svc, pid, pin_step)["imported"]["objects"][0]
    provider.script = [
        [ToolCall("a", "create_assembly", {"label": "Fixture"})],
        [ToolCall("b", "add_part", {"source": plate}),
         ToolCall("c", "add_part", {"source": pin, "position": [10, 15, 10]}),
         ToolCall("d", "add_part", {"source": pin, "position": [30, 15, 10]})],
        [ToolCall("e", "check_interference", {}), ToolCall("f", "bill_of_materials", {"path": "bom.csv"})],
        "Two pins on the plate.",
    ]
    events = chat(svc, worker, pid, "Put two pins on the plate")
    ends = [e for e in events if e["kind"] == "tool_end"]
    assert [e["state"] for e in ends] == ["ok"] * 6, [e["result"] for e in ends]
    assert json.loads(ends[4]["result"])["interferences"] == 0
    files = {f["name"]: f for f in events[-1]["files"]}
    assert files["bom.csv"]["source"] == "copilot"
    with open(svc.file_path(pid, "bom.csv")) as fh:
        assert "pin" in fh.read()

    expected = sorted([[0, 0, 0, 40, 30, 10], [7, 12, 10, 13, 18, 30], [27, 12, 10, 33, 18, 30]])
    # the viewer shows the assembly part by part, so a pick names the part ("pin_2: Face1")
    rt = svc._runtimes[pid]
    scene = svc.in_project(rt, lambda: svc.backend.scene(rt.ctx))
    assert sorted(o.name for o in scene.objects) == ["pin_1", "pin_2", "plate_1"]
    shown = sorted(o.bounds() for o in scene.objects)  # tessellated: round cylinders are polygons
    assert all(abs(a - b) < 0.05 for got, want in zip(shown, expected) for a, b in zip(got, want)), shown
    assert [o["name"] for o in json.loads(svc.mesh(pid).body)["objects"]] == [o.name for o in scene.objects]
    assert svc.in_project(rt, lambda: svc.backend.check_selection(rt.ctx, [{"object": "pin_2", "elements": ["Face1"]}]))

    path, name, omitted = svc.export_model(pid, "step")
    assert name == "plate.step" and omitted == []
    other = App.newDocument("Download")
    try:
        Import.insert(path, other.Name)
        other.recompute()
        boxes = []
        for o in other.Objects:
            if o.TypeId == "Part::Feature":
                bb = global_shape(o).BoundBox  # placed by its container(s)
                boxes.append([round(v, 6) for v in (bb.XMin, bb.YMin, bb.ZMin, bb.XMax, bb.YMax, bb.ZMax)])
        assert sorted(boxes) == expected
        assert any(o.TypeId == "App::Part" for o in other.Objects)  # the assembly's structure
    finally:
        App.closeDocument(other.Name)
    path = svc.export_model(pid, "stl")[0]
    bb = Mesh.Mesh(path).BoundBox
    assert [round(v, 3) for v in (bb.XMin, bb.YMin, bb.ZMin, bb.XMax, bb.YMax, bb.ZMax)] == [0, 0, 0, 40, 30, 30]


def test_dxf_upload_becomes_a_sketch_to_pad_and_cut(web):
    from test_2d_freecad import PLATE_AREA, fixture

    svc, worker, provider, _ = web
    pid = svc.create_project("Laser plate")["id"]
    res = upload(svc, pid, fixture("plate.dxf"))
    assert res["import_error"] is None and res["imported"]["objects"] == ["plate"]
    p = svc.project(pid)
    assert p["primary_file"] == "" and p["default_format"] == "step"  # a drawing is not the model's file
    assert {f["name"]: f["kind"] for f in p["files"]} == {"plate.dxf": "2d"}
    with pytest.raises(StoreError) as exc:
        svc.export_model(pid, "step")
    assert exc.value.status == 409 and "only 2D geometry" in str(exc.value)

    provider.script = [
        [ToolCall("a", "extrude", {"profile": "plate", "length": 3, "label": "Plate"})],
        [ToolCall("b", "export_2d", {"path": "cut/plate.dxf", "source": "Plate"})],
        "Padded the outline 3 mm and wrote cut/plate.dxf for the laser.",
    ]
    events = chat(svc, worker, pid, "Pad it 3 mm and give me a DXF for laser cutting")
    ends = [e for e in events if e["kind"] == "tool_end"]
    assert [e["state"] for e in ends] == ["ok", "ok"], [e["result"] for e in ends]
    assert '"CIRCLE": 4' in ends[1]["result"]
    files = {f["name"]: f for f in events[-1]["files"]}
    assert files["cut/plate.dxf"]["kind"] == "2d" and files["cut/plate.dxf"]["source"] == "copilot"
    path, name, _ = svc.export_model(pid, "step")
    assert name == "Laser-plate.step" and abs(volume_of(path) - 3 * PLATE_AREA) < 1e-3


def test_drawings_are_exported_into_the_project(web, plate_step):
    import xml.etree.ElementTree as ET

    svc, worker, provider, _ = web
    pid = svc.create_project("Plate")["id"]
    base = upload(svc, pid, plate_step)["imported"]["objects"][0]
    provider.script = [
        [ToolCall("a", "create_primitive",
                  {"kind": "cylinder", "radius": 4, "height": 10, "position": [20, 15, 0], "label": "Hole"})],
        [ToolCall("b", "boolean", {"operation": "cut", "base": base, "tools": ["Hole"], "label": "Plate"})],
        [ToolCall("c", "create_drawing", {"sheet": "A4", "views": ["front", "top", "iso"],
                                          "title_block": {"title": "Plate", "material": "S235"}})],
        [ToolCall("d", "add_dimensions", {})],
        [ToolCall("e", "export_drawing", {"path": "drawings/plate.svg"}),
         ToolCall("f", "export_drawing", {"path": "drawings/plate.dxf"}),
         ToolCall("g", "export_drawing", {"path": "drawings/plate.pdf"}),
         ToolCall("h", "export_drawing", {"path": "/tmp/escape.pdf"})],
        "Here is the drawing.",
    ]
    events = chat(svc, worker, pid, "Make an A4 drawing of the plate as SVG, DXF and PDF")
    ends = {e["id"]: e for e in events if e["kind"] == "tool_end"}
    assert [ends[k]["state"] for k in "abcdefg"] == ["ok"] * 7, [ends[k]["result"][:300] for k in "abcdefg"]
    assert ends["h"]["state"] == "error" and "project folder" in ends["h"]["result"]
    assert "Ø8 THRU" in ends["d"]["result"]
    files = {f["name"]: f for f in events[-1]["files"]}
    kinds = {"drawings/plate.svg": "2d", "drawings/plate.dxf": "2d", "drawings/plate.pdf": "drawing"}
    for name, kind in kinds.items():
        assert files[name]["kind"] == kind and files[name]["size"] > 1000, name
    root = ET.parse(svc.file_path(pid, "drawings/plate.svg")).getroot()
    texts = " ".join(t.text or "" for t in root.iter("{http://www.w3.org/2000/svg}text"))
    assert "Plate" in texts and "S235" in texts and "Ø8 THRU" in texts
    # the drawing is saved with the project and the model still downloads as STEP
    assert svc.export_model(pid, "step")[1] == "plate.step"


def test_assembly_buttons_explode_board_and_assemble(web, plate_step, tmp_path, App):
    """The ribbon's Explode, Board and Assemble: what the page learns from the design tree, what the 3D
    view shows, and that a download holds the parts without the board's plate."""
    import Import
    import Part

    from openfillet.tools.fc import global_shape

    svc, worker, provider, _ = web
    pin_step = str(tmp_path / "pin.step")
    Part.makeCylinder(3, 20).exportStep(pin_step)
    pid = svc.create_project("Fixture")["id"]
    plate = upload(svc, pid, plate_step)["imported"]["objects"][0]
    pin = upload(svc, pid, pin_step)["imported"]["objects"][0]
    provider.script = [
        [ToolCall("a", "create_assembly", {"label": "Fixture"})],
        [ToolCall("b", "add_part", {"source": plate}),
         ToolCall("c", "add_part", {"source": pin, "position": [10, 15, 10]}),
         ToolCall("d", "add_part", {"source": pin, "position": [30, 15, 10]})],
        "Two pins on the plate.",
    ]
    chat(svc, worker, pid, "Put two pins on the plate")
    rt = svc._runtimes[pid]

    def nodes():
        out = {}
        stack = list(svc.tree(pid)["objects"])
        while stack:
            n = stack.pop()
            out[n["name"]] = n
            stack.extend(n.get("children", []))
        return out

    def shown():
        return sorted(o.name for o in svc.in_project(rt, lambda: svc.backend.scene(rt.ctx)).objects)

    def view_of(name):  # how the page finds what is shown: a visible copy that shows the assembly
        return sorted(n["layout"] for n in nodes().values() if n.get("shows") == name and n["visible"])

    tree = nodes()
    asm = [n["name"] for n in tree.values() if n.get("assembly")]
    assert len(asm) == 1 and tree[asm[0]]["label"] == "Fixture" and view_of(asm[0]) == []
    assert "explode_assembly" in svc.info()["commands"]["tools"]
    parts = shown()
    assert len(parts) == 3

    # Board: every part on its own, lying on the plate; the plate is drawn but not downloaded
    res = svc.run_command(pid, "explode_assembly", {"assembly": asm[0], "layout": "board"})
    assert res["changed"] is True and res["result"]["count"] == 3, res
    board = res["result"]["board"]
    tree = nodes()
    assert tree[board]["shows"] == asm[0] and tree[board]["layout"] == "board" and not tree[asm[0]]["visible"]
    assert view_of(asm[0]) == ["board"]
    plate_name = res["result"]["plate"]["name"]
    assert tree[plate_name]["board_for"] == board
    assert shown() == sorted([p["link"] for p in res["result"]["parts"]] + [plate_name])
    other = App.newDocument("Download")
    try:
        Import.insert(svc.export_model(pid, "step")[0], other.Name)
        other.recompute()
        boxes = [global_shape(o).BoundBox for o in other.Objects if o.TypeId == "Part::Feature"]
        assert len(boxes) == 3 and len({round(b.ZMin, 6) for b in boxes}) == 1  # side by side, no plate
        assert sorted(round(b.ZLength, 3) for b in boxes) == [6, 6, 10]  # the pins lie on their sides
    finally:
        App.closeDocument(other.Name)

    # Explode replaces the board in the view; Assemble removes both
    res = svc.run_command(pid, "explode_assembly", {"assembly": asm[0], "layout": "exploded"})
    assert res["changed"] is True and view_of(asm[0]) == ["exploded"]
    exploded = res["result"]["exploded"]
    assert plate_name not in shown() and len(shown()) == 3
    res = svc.run_command(pid, "explode_assembly", {"assembly": asm[0], "collapse": True})
    assert sorted(res["result"]["removed"]) == sorted([board, exploded])
    assert shown() == parts and view_of(asm[0]) == []
    assert not [n for n in nodes().values() if n.get("shows") or n.get("board_for")]
    # Undo brings the exploded view back
    assert svc.undo_turn(pid) >= 1 and view_of(asm[0]) == ["exploded"]


def test_toolbar_commands(web, plate_step):
    """The command ribbon's commands run on the real model: each change is a version of its own and the
    copilot hears of it in its next turn."""
    svc, worker, provider, _ = web
    pid = svc.create_project("Plate")["id"]
    base = upload(svc, pid, plate_step)["imported"]["objects"][0]

    # inspecting changes nothing
    res = svc.run_command(pid, "measure", {"a": "%s:Face6" % base})
    assert res["changed"] is False and abs(res["result"]["area"] - 40 * 30) < 1e-6, res

    # an M5 clearance hole where the user clicked the top face (numbers may come as text from a form)
    res = svc.run_command(pid, "hole", {"object": base, "face": "Face6", "positions": [["20", 15, 10]], "size": "M5",
                                        "kind": "clearance", "through_all": True})
    assert res["changed"] is True and res["result"]["count"] == 1, res
    drilled = volume_of(svc.export_model(pid, "brep")[0])
    assert BOX_VOLUME - 300 < drilled < BOX_VOLUME - 200  # a 5.5 mm hole, 10 mm deep: 237.6 mm³

    # a command FreeCAD cannot do fails with its message and leaves the model as it was
    with pytest.raises(StoreError) as exc:
        svc.run_command(pid, "fillet", {"object": res["result"]["created"]["name"], "radius": 50, "all_edges": True})
    assert exc.value.status == 422
    assert abs(volume_of(svc.export_model(pid, "brep")[0]) - drilled) < 1e-6

    # Undo turn takes back the last command only
    cut = res["result"]["created"]["name"]
    assert svc.run_command(pid, "set_material", {"objects": [cut], "material": "Aluminium 6061-T6"})["changed"]
    assert "Aluminium" in json.dumps(svc.run_command(pid, "mass_properties", {"objects": [cut]})["result"])
    assert svc.undo_turn(pid) == 1
    with pytest.raises(StoreError) as exc:
        svc.run_command(pid, "mass_properties", {"objects": [cut]})
    assert exc.value.status == 422 and "no material" in str(exc.value)
    assert abs(volume_of(svc.export_model(pid, "brep")[0]) - drilled) < 1e-6  # the hole stays
    assert svc.undo_turn(pid) == 1  # one more: the hole goes, and Redo brings it back
    assert abs(volume_of(svc.export_model(pid, "brep")[0]) - BOX_VOLUME) < 1e-6
    assert svc.redo(pid)["redone"] == 1
    assert abs(volume_of(svc.export_model(pid, "brep")[0]) - drilled) < 1e-6

    # a colour is kept and shown, without an undo step of its own
    before = svc.mesh(pid).etag
    assert svc.run_command(pid, "set_appearance", {"objects": [cut], "color": [0.9, 0.2, 0.2]})["changed"]
    assert svc.mesh(pid).etag != before

    # the copilot is told what changed since its last turn, once
    provider.script = ["Noted.", "Still noted."]
    chat(svc, worker, pid, "what did I change?")
    chat(svc, worker, pid, "and now?")
    first, second = (r[-1].content[0].text for r in provider.requests)
    assert ("Changes the user made with the toolbar since your last turn: hole(object=%s, face=Face6, "
            "positions=[[20.0, 15, 10]], size=M5, kind=clearance" % base) in first
    assert "set_material" not in first  # undone before the copilot heard of it
    assert 'set_appearance(objects=["%s"], color=[0.9, 0.2, 0.2])' % cut in first
    assert COMMANDS_PREFIX not in second  # (the word "toolbar" is in the test's folder name, in the context)


def test_version_history_undo_redo_and_restore(web, plate_step, App):
    """Every turn and ribbon command is a version of the model: undo and redo step through them, any
    version can be restored (as a new version) or downloaded, and each has a thumbnail."""
    svc, worker, provider, new_service = web
    pid = svc.create_project("Plate")["id"]
    base = upload(svc, pid, plate_step)["imported"]["objects"][0]
    provider.script = [[ToolCall("a", "fillet", {"object": base, "radius": 2, "edges": ["Edge1", "Edge3"],
                                                 "label": "Rounded"})], "Rounded two edges."]
    chat(svc, worker, pid, "round two edges")
    rounded = volume_of(svc.export_model(pid, "brep")[0])
    provider.script = [
        [ToolCall("b", "create_primitive",
                  {"kind": "cylinder", "radius": 5, "height": 10, "position": [20, 15, 0], "label": "Hole"})],
        [ToolCall("c", "boolean", {"operation": "cut", "base": "Rounded", "tools": ["Hole"], "label": "Drilled"})],
        "Drilled a hole.",
    ]
    chat(svc, worker, pid, "drill a hole")
    drilled = volume_of(svc.export_model(pid, "brep")[0])
    assert drilled < rounded - 700 < BOX_VOLUME
    res = svc.run_command(pid, "set_appearance", {"objects": ["Drilled"], "color": [0.9, 0.2, 0.2]})
    assert res["changed"]

    h = svc.history(pid)
    assert [(v["id"], v["source"], v["label"]) for v in h["versions"]] == [
        (5, "command", 'set_appearance(objects=["Drilled"], color=[0.9, 0.2, 0.2])'),
        (4, "turn", "drill a hole"), (3, "turn", "round two edges"), (2, "import", "Added plate.step to the model"),
        (1, "initial", "New project")]
    # thumbnails of the model (the empty first one has none)
    assert [v["thumbnail"] for v in h["versions"]] == [True, True, True, True, False]
    with open(svc.version_thumbnail(pid, 4), "rb") as fh:
        assert fh.read(8) == b"\x89PNG\r\n\x1a\n"

    def state():
        return round(volume_of(svc.export_model(pid, "brep")[0]), 3), [n["label"] for n in svc.tree(pid)["objects"]]

    # undo four times, back to the empty model, then redo twice
    assert svc.undo(pid)["version"]["id"] == 4  # the colour goes; the geometry stays
    assert state() == (round(drilled, 3), ["Drilled"])
    assert svc.undo(pid)["version"]["id"] == 3
    assert state() == (round(rounded, 3), ["Rounded"])
    assert svc.undo(pid)["version"]["id"] == 2
    assert state() == (BOX_VOLUME, [base])
    assert svc.undo(pid)["version"]["id"] == 1
    assert svc.tree(pid)["objects"] == [] and svc.undo(pid)["undone"] == 0
    assert svc.redo(pid)["version"]["id"] == 2 and svc.redo(pid)["version"]["id"] == 3
    assert state() == (round(rounded, 3), ["Rounded"])
    # the copilot keeps working on the model as it is now
    provider.script = [[ToolCall("d", "measure", {"a": "Rounded"})], "Measured."]
    events = chat(svc, worker, pid, "how big is it?")
    assert [e["state"] for e in events if e["kind"] == "tool_end"] == ["ok"]
    assert "the user undid" in provider.requests[-2][-1].content[0].text

    # restore the drilled, red version: a new version, with the colour back
    res = svc.restore_version(pid, 5)
    assert res["restored"] and res["version"]["id"] == 6 and res["version"]["parent"] == 3
    assert state() == (round(drilled, 3), ["Drilled"])
    mesh = json.loads(svc.mesh(pid).body)
    assert [round(c, 2) for c in mesh["objects"][0]["color"][:3]] == [0.9, 0.2, 0.2]
    # restoring shares the version's file
    folder = os.path.join(svc.store.project_dir(pid), "history")
    assert len([n for n in os.listdir(folder) if n.endswith(".FCStd")]) == 5

    # a version downloads as a FreeCAD file that FreeCAD opens
    path, name = svc.version_file(pid, 3)
    assert name == "plate-v3.FCStd"
    doc = App.openDocument(path)
    try:
        assert [o.Label for o in doc.Objects if o.Label == "Rounded"] == ["Rounded"]
    finally:
        App.closeDocument(doc.Name)

    # the model before a turn, for retrying it
    assert svc.version_before_turn(pid, 1)["id"] == 3
    svc.restore_before_turn(pid, 1)
    assert state() == (round(rounded, 3), ["Rounded"])

    # a restarted server continues where the history is
    svc.worker.call(svc.backend.close_document, svc._runtimes[pid].doc_name)
    fresh = new_service()
    assert fresh.history(pid)["current"] == 7
    assert fresh.undo(pid)["version"]["id"] == 6
    assert round(volume_of(fresh.export_model(pid, "brep")[0]), 3) == round(drilled, 3)


def tools(svc, worker, provider, pid, text, *calls):
    """One copilot request that makes these tool calls, one after the other; each must succeed."""
    provider.script = [[ToolCall("t%d" % i, name, args)] for i, (name, args) in enumerate(calls)] + ["Done."]
    ends = [e for e in chat(svc, worker, pid, text) if e["kind"] == "tool_end"]
    assert [e["state"] for e in ends] == ["ok"] * len(calls), [e["result"] for e in ends]


def versions(svc, pid):
    return [(v["id"], v["label"]) for v in svc.history(pid)["versions"]]


def test_redo_after_undo_in_an_assembly(web, App):
    """FreeCAD does not write an assembly back as it read it (the rotation of its origin's XZ plane gets
    another last digit), and the viewer leaves a triangulation on the parts that links show. Neither is a
    change by the user: after Undo has loaded a version from its file, Redo still has its step."""
    from openfillet.tools import assembly_api

    svc, worker, provider, new_service = web
    pid = svc.create_project("Stand")["id"]
    rt = svc._rt(pid)
    if not svc.in_project(rt, lambda: assembly_api.solver_available(App.ActiveDocument)):
        pytest.skip("this FreeCAD has no Assembly workbench")
    tools(svc, worker, provider, pid, "stand a pin on a block",
          ("create_primitive", {"kind": "box", "length": 10, "width": 10, "height": 10, "label": "Block"}),
          ("create_primitive", {"kind": "cylinder", "radius": 4, "height": 10, "position": [30, 0, 0], "label": "Pin"}),
          ("create_assembly", {}),
          ("add_part", {"source": "Block"}),
          ("add_part", {"source": "Pin"}),
          ("add_joint", {"type": "fixed", "a": "Block_1:Face6", "b": "Pin_1:Face2", "orientation": "opposed",
                         "offset": 2, "label": "Seat"}))
    tools(svc, worker, provider, pid, "raise the pin", ("edit_joint", {"joint": "Seat", "offset": 5}))
    history = [(3, "raise the pin"), (2, "stand a pin on a block"), (1, "New project")]

    def pin(service=svc):
        """How high the pin stands above the block, and that the history has no version more."""
        assert versions(service, pid) == history
        z = service.in_project(service._rt(pid), lambda: App.ActiveDocument.getObject("Pin_1").Placement.Base.z)
        return round(z - 10, 6)

    assert pin() == 5
    res = svc.undo(pid)
    assert res["undone"] == 1 and res["version"]["id"] == 2 and pin() == 2
    svc.tree(pid)
    svc.mesh(pid)  # the page draws the model it got
    res = svc.redo(pid)
    assert res["redone"] == 1 and res["version"]["id"] == 3 and not res["history"]["can_redo"] and pin() == 5
    # as often as the user likes, and a request that changes nothing keeps the redo step
    assert svc.undo(pid)["version"]["id"] == 2 and svc.undo(pid)["version"]["id"] == 1
    assert svc.redo(pid)["version"]["id"] == 2 and pin() == 2
    tools(svc, worker, provider, pid, "do the parts collide?", ("check_interference", {}))
    assert svc.history(pid)["can_redo"] and svc.redo(pid)["version"]["id"] == 3 and pin() == 5
    # a restarted server loads the model from its file as well: its first Undo steps back
    svc.worker.call(svc.backend.close_document, rt.doc_name)
    fresh = new_service()
    assert fresh.undo(pid)["version"]["id"] == 2 and pin(fresh) == 2
    assert fresh.redo(pid)["redone"] == 1 and pin(fresh) == 5


def test_undo_and_redo_of_what_freecad_writes_differently(web, App):
    """The same without an assembly: a part turned to an odd angle (the last digit of its rotation) and a
    body (its origin, its sketch's attacher, the numbers in its element map) are saved differently once
    FreeCAD has loaded them. Here the server restarts first, so the model is loaded from the file that the
    document which made it has saved."""
    svc, worker, provider, new_service = web
    pid = svc.create_project("Pad")["id"]
    tools(svc, worker, provider, pid, "a pad and a turned cylinder",
          ("create_body", {"label": "Pad"}),
          ("create_sketch", {"body": "Pad", "plane": "XY", "geometry": [
              {"type": "rectangle", "center": [0, 0], "centered": True, "width": 20, "height": 10}]}),
          ("extrude", {"profile": "Sketch", "length": 5}),
          ("create_primitive", {"kind": "cylinder", "radius": 3, "height": 10, "position": [40, 0, 0], "label": "Peg"}),
          ("transform_object", {"object": "Peg", "rotation_axis": [1, 2, 3], "rotation_angle": 37.3}))
    tools(svc, worker, provider, pid, "a box",
          ("create_primitive", {"kind": "box", "length": 5, "width": 5, "height": 5, "position": [60, 0, 0],
                                "label": "Box"}))
    history = [(3, "a box"), (2, "a pad and a turned cylinder"), (1, "New project")]
    svc.worker.call(svc.backend.close_document, svc._rt(pid).doc_name)
    fresh = new_service()
    with open(svc.store.model_path(pid), "rb") as fh:
        saved = fh.read()

    def labels():
        assert versions(fresh, pid) == history
        return [n["label"] for n in fresh.tree(pid)["objects"]]

    assert labels() == ["Pad", "Peg", "Box"]
    with open(svc.store.model_path(pid), "rb") as fh:
        assert fh.read() == saved  # looking at a project does not write its model
    assert fresh.undo(pid)["version"]["id"] == 2 and labels() == ["Pad", "Peg"]
    fresh.mesh(pid)
    assert fresh.redo(pid)["redone"] == 1 and labels() == ["Pad", "Peg", "Box"]
    assert fresh.undo(pid)["version"]["id"] == 2 and fresh.undo(pid)["version"]["id"] == 1 and labels() == []
    assert fresh.redo(pid)["version"]["id"] == 2 and fresh.redo(pid)["version"]["id"] == 3
    # a restored version is the same model as the one it came from: they share its file
    res = fresh.restore_version(pid, 2)
    assert res["restored"] and res["version"]["id"] == 4 and res["version"]["parent"] == 3
    folder = os.path.join(fresh.store.project_dir(pid), "history")
    assert len([n for n in os.listdir(folder) if n.endswith(".FCStd")]) == 3
    assert fresh.undo(pid)["version"]["id"] == 3 and fresh.redo(pid)["version"]["id"] == 4


def test_mesh_ribbon_commands_measure_repair_and_convert(web, tmp_path, App):
    """An uploaded STL: the ribbon measures it, repairs it and converts it to a solid that STEP can hold."""
    import Mesh
    import Part

    svc, worker, provider, _ = web
    stl = str(tmp_path / "block.stl")
    Mesh.Mesh(Part.makeBox(40, 30, 10).tessellate(0.1)).write(stl)
    pid = svc.create_project("Mesh commands")["id"]
    name = upload(svc, pid, stl)["imported"]["objects"][0]
    assert "hole_sizes_inch" in svc.info()["commands"] and "1/4-20 UNC" in svc.info()["commands"]["hole_sizes_inch"]
    res = svc.run_command(pid, "measure", {"a": name})
    assert res["changed"] is False and res["result"]["kind"] == "mesh" and res["result"]["watertight"]
    with pytest.raises(StoreError) as exc:
        svc.export_model(pid, "step")
    assert "Convert to solid" in str(exc.value)
    res = svc.run_command(pid, "repair_mesh", {"object": name, "steps": ["remove_duplicates", "fix_normals"]})
    assert res["changed"] is True and res["result"]["ok"]
    res = svc.run_command(pid, "mesh_to_solid", {"object": name, "refine": True})
    assert res["changed"] is True and res["result"]["faces"] == 6
    path, _name, omitted = svc.export_model(pid, "step")
    assert omitted == [] and abs(volume_of(path) - BOX_VOLUME) < 1e-6
    # an inch hole from the ribbon's form (lengths in inches)
    solid = res["result"]["created"]["name"]
    shape = App.getDocument(svc._runtimes[pid].doc_name).getObject(solid).Shape
    top = next("Face%d" % (i + 1) for i, f in enumerate(shape.Faces) if abs(f.CenterOfMass.z - 10) < 1e-6)
    res = svc.run_command(pid, "hole", {"object": solid, "face": top, "positions": [[20, 15, 10]],
                                        "size": "#10-32 UNF", "kind": "tapped", "through_all": False, "depth": 0.25,
                                        "thread_depth": 0.2, "units": "in"})
    assert res["result"]["callout"] == "Ø.159 ↧.25, #10-32 UNF-2B ↧.20"


def test_damaged_model_falls_back_to_backup(web, plate_step, App):
    """A truncated model.FCStd (FreeCAD would open it with shapes missing) is set aside and FreeCAD's
    newest backup of it is opened instead; with no usable backup the project starts empty. The damaged
    files are never deleted, and the user is told."""
    svc, worker, provider, new_service = web
    pid = svc.create_project("Plate")["id"]
    base = upload(svc, pid, plate_step)["imported"]["objects"][0]
    # a second save: FreeCAD keeps the version with the plate as its backup (by its default preferences)
    assert svc.run_command(pid, "set_material", {"objects": [base], "material": "Aluminium 6061-T6"})["changed"]
    folder, model = svc.store.project_dir(pid), svc.store.model_path(pid)
    if not svc.store.model_backups(pid):  # backups turned off in this FreeCAD's preferences
        svc.in_project(svc._runtimes[pid], lambda: App.ActiveDocument.saveCopy(
            os.path.join(folder, "model.20260101-000000.FCBak")))
    backup = svc.store.model_backups(pid)[0]
    svc.worker.call(svc.backend.close_document, svc._runtimes[pid].doc_name)

    with open(model, "rb") as fh:
        data = fh.read()
    with open(model, "wb") as fh:
        fh.write(data[: len(data) // 2])  # e.g. the disk filled up or the computer crashed mid-save
    fresh = new_service()
    tree = fresh.tree(pid)
    assert [n["label"] for n in tree["objects"]] == [base]
    notice, = tree["notices"]
    assert os.path.basename(backup) in notice and "could not be opened" in notice
    assert fresh.project(pid)["notices"] == [notice]
    damaged = [n for n in os.listdir(folder) if n.startswith("model.damaged-")]
    assert len(damaged) == 1 and damaged[0] in notice
    assert os.path.getsize(os.path.join(folder, damaged[0])) == len(data) // 2
    assert abs(volume_of(fresh.export_model(pid, "brep")[0]) - BOX_VOLUME) < 1e-6
    fresh.worker.call(fresh.backend.close_document, fresh._runtimes[pid].doc_name)

    # nothing usable left: the project starts with an empty model, the damaged files stay
    for path in [model] + fresh.store.model_backups(pid):
        with open(path, "r+b") as fh:
            fh.truncate(100)
    before = set(App.listDocuments())
    third = new_service()
    tree = third.tree(pid)
    assert tree["objects"] == [] and "empty model" in tree["notices"][0]
    assert set(App.listDocuments()) - before == {third._runtimes[pid].doc_name}  # no half-open documents
    names = os.listdir(folder)
    assert len([n for n in names if n.startswith("model.damaged-")]) == 2
    assert any(n.endswith(".FCBak.damaged") for n in names)
    assert os.path.getsize(model) > 100  # a new, valid model
