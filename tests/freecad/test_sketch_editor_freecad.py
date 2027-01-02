"""The sketch editor's sessions (openfillet/tools/sketch_session.py) on a real FreeCAD."""

import math

import pytest


from openfillet.tools.registry import ToolError
from openfillet.tools.sketch_session import SketchChanged, SketchSession


@pytest.fixture
def sketch(ctx):
    made = []

    def start(**target):
        s = SketchSession(ctx, target)
        made.append(s)
        return s

    yield start
    for s in made:
        if s.scratch is not None:
            s.close()


def rectangle(w=40, h=20, x=0, y=0):
    return {"type": "rectangle", "corner": [x, y], "width": w, "height": h}


def block(doc, name="Body"):
    body = doc.addObject("PartDesign::Body", name)
    box = body.newObject("PartDesign::AdditiveBox", "Box")
    box.Length, box.Width, box.Height = 60, 40, 10
    doc.recompute()
    return body, box


def top_face(obj):
    return next("Face%d" % n for n, f in enumerate(obj.Shape.Faces, 1)
                if f.normalAt(0, 0).z > 0.9 and abs(f.CenterOfMass.z - obj.Shape.BoundBox.ZMax) < 1e-6)


def test_draw_constrain_and_finish_as_one_undo_step(ctx, doc, sketch):
    objects = len(doc.Objects)
    s = sketch(plane="XY", body="new")
    st = s.do(ctx, "add", {"geometry": [rectangle()], "auto": [{"type": "Coincident", "args": [0, 1, -1, 1]}]})
    assert len(st["geometry"]) == 4 and st["status"]["closed"] == 1 and not st["status"]["fully"]
    assert any("start of Line 1 is on the origin" in c["text"] for c in st["constraints"])
    assert st["status"]["words"] == ["The end of Line 1 can move left and right", "The end of Line 2 can move any way",
                                     "The end of Line 3 can move up and down"]
    st = s.do(ctx, "constrain", {"constraints": [{"type": "Distance", "args": [0, 50]}, {"type": "Distance", "args": [1, 25]}]})
    assert st["status"]["fully"] and st["status"]["words"] == [] and st["status"]["ok"]
    assert st["geometry"][0]["p"] == [0, 0, 50, 0]
    assert len(doc.Objects) == objects, "the model is untouched until the end"

    made, note = s.finish(ctx)
    sk = doc.getObject(made["sketch"])
    assert sk.TypeId == "Sketcher::SketchObject" and made["new"] and made["body"] and sk.FullyConstrained
    assert sk.MapMode == "FlatFace" and sk.Shape.BoundBox.XLength == pytest.approx(50)
    assert "drew the sketch" in note and "4 lines" in note and "fully constrained" in note
    assert len(doc.UndoNames) == 1
    assert ctx.undo_turn() == 1 and len(doc.Objects) == objects


def test_every_shape_and_the_inferred_constraints(ctx, sketch):
    s = sketch(plane="XZ", body="none")
    st = s.do(ctx, "add", {"geometry": [{"type": "line", "start": [0, 0], "end": [30, 1]}],
                           "auto": [{"type": "Coincident", "args": [0, 1, -1, 1]}, {"type": "Horizontal", "args": [0]}]})
    assert st["geometry"][0]["p"][3] == pytest.approx(0, abs=1e-6)
    # an arc that leaves the line's end smoothly: tangent alone joins them
    st = s.do(ctx, "add", {"geometry": [{"type": "arc", "center": [30, 10], "radius": 10, "start_angle": -90, "end_angle": 90}],
                           "auto": [{"type": "Tangent", "args": [1, 1, 0, 2]}]})
    assert st["geometry"][1]["p"][:3] == pytest.approx([30, 10, 10], abs=0.5) and st["status"]["ok"]
    assert "Arc 2 is tangent to Line 1 at its start" in [c["text"] for c in st["constraints"]]
    st = s.do(ctx, "add", {"geometry": [{"type": "circle", "center": [60, 30], "radius": 5}]})
    st = s.do(ctx, "add", {"geometry": [{"type": "slot", "center": [0, 50], "center2": [30, 50], "radius": 4, "construction": True}]})
    assert [g["kind"] for g in st["geometry"][3:]] == ["arc", "arc", "line", "line"] and st["geometry"][3]["x"] == 1
    st = s.do(ctx, "construction", {"geometry": [3, 4, 5, 6], "on": False})
    assert "x" not in st["geometry"][3] and st["status"]["closed"] == 2 and st["status"]["open"] == 1
    assert len(st["status"]["open_ends"]) == 2
    # an inferred constraint that would say something twice is left out, and the drawing stays
    n = len(st["constraints"])
    st = s.do(ctx, "add", {"geometry": [{"type": "line", "start": [0, 0], "end": [20, 0]}],
                           "auto": [{"type": "Coincident", "args": [7, 1, 0, 1]}, {"type": "PointOnObject", "args": [7, 2, 0]},
                                    {"type": "Horizontal", "args": [7]}]})
    assert st["status"]["ok"] and len(st["constraints"]) == n + 2


def test_construction_points_stay_construction(ctx, doc, sketch):
    """FreeCAD 1.0 drops the flag of points (not of curves) when a sketch's geometry is assigned."""
    s = sketch(plane="XY", body="none")
    st = s.do(ctx, "add", {"geometry": [rectangle(), {"type": "point", "center": [20, 10], "construction": True}],
                           "auto": [{"type": "Symmetric", "args": [0, 1, 2, 1, 4, 1]}]})
    assert st["geometry"][4].get("x") == 1
    s.do(ctx, "add", {"geometry": [rectangle(5, 5, 50, 0)]})
    st = s.do(ctx, "undo", {})
    assert st["geometry"][4].get("x") == 1 and len(st["geometry"]) == 5
    made, _ = s.finish(ctx)
    sk = doc.getObject(made["sketch"])
    assert sk.getConstruction(4)
    assert sketch(sketch=sk.Name).state()["geometry"][4].get("x") == 1


def test_every_constraint_kind(ctx, sketch):
    s = sketch(plane="XY", body="none")
    s.do(ctx, "add", {"geometry": [{"type": "line", "start": [0, 0], "end": [30, 4]}, {"type": "line", "start": [2, 20], "end": [28, 25]},
                                   {"type": "circle", "center": [50, 0], "radius": 5}, {"type": "circle", "center": [50, 30], "radius": 8},
                                   {"type": "line", "start": [70, 0], "end": [74, 30]}]})

    def add(kind, *args):
        st = s.do(ctx, "constrain", {"constraints": [{"type": kind, "args": list(args)}]})
        assert st["status"]["ok"], (kind, st["status"])
        return st

    add("Parallel", 0, 1)
    add("Equal", 2, 3)
    add("Perpendicular", 0, 4)
    st = add("Radius", 2, 6)
    assert st["geometry"][3]["p"][2] == pytest.approx(6)
    add("Tangent", 4, 2)
    add("Vertical", 2, 3, 3, 3)
    add("Distance", 0, 1, 1, 20)
    st = add("Angle", 0, 10)
    line = st["geometry"][0]["p"]
    assert math.degrees(math.atan2(line[3] - line[1], line[2] - line[0])) == pytest.approx(10)
    texts = " | ".join(c["text"] for c in st["constraints"])
    for part in ("Line 1 is parallel to Line 2", "Circle 3 and Circle 4 are equal", "Radius of Circle 3 = 6 mm",
                 "Distance from the start of Line 1 to Line 2 = 20 mm", "Angle of Line 1 = 10°"):
        assert part in texts, part

    s = sketch(plane="XY", body="none")
    s.do(ctx, "add", {"geometry": [{"type": "line", "start": [-14, 3], "end": [15, 4]}, {"type": "line", "start": [0, 0], "end": [20, 20]},
                                   {"type": "circle", "center": [50, 0], "radius": 5}]})
    add("Symmetric", 0, 1, 0, 2, -2)
    st = add("DistanceX", 0, 1, 0, 2, 33)
    assert st["geometry"][0]["p"][::2] == pytest.approx([-16.5, 16.5])
    add("DistanceY", -1, 1, 0, 1, 7)
    add("PointOnObject", 1, 1, -1)
    st = add("Angle", 0, 1, 1, 1, 60)
    line = st["geometry"][1]["p"]
    assert math.degrees(math.atan2(line[3] - line[1], line[2] - line[0])) == pytest.approx(60)
    add("Diameter", 2, 12)
    st = add("Block", 2)
    texts = " | ".join(c["text"] for c in st["constraints"])
    for part in ("The start of Line 1 and the end of Line 1 are symmetric about the Y axis", "Diameter of Circle 3 = 12 mm",
                 "Vertical distance from the origin to the start of Line 1 = 7 mm", "Circle 3 is fixed in place"):
        assert part in texts, part


def test_conflicts_and_redundancy_are_told_and_block_finish(ctx, sketch):
    s = sketch(plane="XY", body="none")
    s.do(ctx, "add", {"geometry": [rectangle()]})
    s.do(ctx, "constrain", {"constraints": [{"type": "Distance", "args": [0, 40]}]})
    st = s.do(ctx, "constrain", {"constraints": [{"type": "DistanceX", "args": [2, 2, 2, 1, 55]}]})
    i = len(st["constraints"]) - 1
    assert not st["status"]["ok"] and i in st["status"]["conflicting"] and "contradict" in st["status"]["problem"]
    with pytest.raises(ToolError, match="contradict"):
        s.finish(ctx)
    st = s.do(ctx, "driving", {"constraint": i, "driving": False})  # as a reference it only measures
    assert st["status"]["ok"] and st["constraints"][i]["value"] == pytest.approx(40)
    with pytest.raises(ToolError, match="reference"):
        s.do(ctx, "value", {"constraint": i, "value": 3})
    st = s.do(ctx, "constrain", {"constraints": [{"type": "Parallel", "args": [0, 2]}]})
    assert st["status"]["code"] == -2 and st["status"]["redundant"]
    st = s.do(ctx, "delete", {"constraints": st["status"]["redundant"]})
    assert st["status"]["ok"]


def test_values_trim_delete_undo_redo(ctx, sketch):
    s = sketch(plane="XY", body="none")
    s.do(ctx, "add", {"geometry": [rectangle()]})
    first = s.do(ctx, "constrain", {"constraints": [{"type": "Distance", "args": [0, 40]}]})
    i = len(first["constraints"]) - 1
    st = s.do(ctx, "value", {"constraint": i, "value": 62.5})
    assert st["geometry"][0]["p"][2] - st["geometry"][0]["p"][0] == pytest.approx(62.5)
    with pytest.raises(ToolError, match="more than 0"):
        s.do(ctx, "value", {"constraint": i, "value": 0})
    x = st["geometry"][0]["p"][0]
    st = s.do(ctx, "add", {"geometry": [{"type": "line", "start": [x + 30, -10], "end": [x + 30, 40]}]})
    st = s.do(ctx, "trim", {"geometry": 4, "point": [x + 30, 38]})
    p = [g for g in st["geometry"] if abs(g["p"][0] - (x + 30)) < 1e-6 and g["kind"] == "line"][-1]["p"]
    assert max(p[1], p[3]) < 21
    st = s.do(ctx, "delete", {"geometry": [4]})
    assert len(st["geometry"]) == 4
    for _ in range(4):
        st = s.do(ctx, "undo", {})
    assert st["can_redo"] and st["geometry"] == first["geometry"] and st["constraints"] == first["constraints"]
    for _ in range(4):
        st = s.do(ctx, "redo", {})
    assert len(st["geometry"]) == 4 and not st["can_redo"]
    assert st["geometry"][0]["p"][2] - st["geometry"][0]["p"][0] == pytest.approx(62.5)


def test_dragging_keeps_the_constraints(ctx, sketch):
    s = sketch(plane="XY", body="none")
    s.do(ctx, "add", {"geometry": [rectangle(), {"type": "circle", "center": [20, 10], "radius": 3}]})
    rev = s.rev
    for k in range(1, 6):
        out = s.drag({"geometry": 1, "pos": 2, "from": [40, 20], "to": [40 + 2 * k, 20 + k]})
    g = out["geometry"]
    assert s.rev == rev and g[1]["p"][2:] == pytest.approx([50, 25], abs=1e-4)
    assert g[2]["p"][1] == pytest.approx(25) and g[0]["p"][1] == pytest.approx(g[0]["p"][3])
    st = s.do(ctx, "drop", {})
    assert s.rev == rev + 1
    s.drag({"geometry": 4, "pos": 0, "from": [23, 10], "to": [27, 10]})
    st = s.do(ctx, "drop", {})
    assert st["geometry"][4]["p"] == pytest.approx([20, 10, 7], abs=1e-4)
    before = st["geometry"][0]["p"]
    s.drag({"geometry": 0, "pos": 0, "from": [20, 0], "to": [20, -5]})
    s.drag({"geometry": 0, "pos": 0, "from": [20, 0], "to": [20, -8]})
    st = s.do(ctx, "drop", {})
    assert st["geometry"][0]["p"][1] == pytest.approx(before[1] - 8, abs=1e-4)
    s.drag({"geometry": 4, "pos": 3, "from": [20, 10], "to": [5, 5]})
    st = s.do(ctx, "drop", {"auto": [{"type": "Coincident", "args": [4, 3, -1, 1]}]})  # dropped on the origin
    assert st["geometry"][4]["p"][:2] == pytest.approx([0, 0], abs=1e-6)
    s.drag({"geometry": 4, "pos": 0, "from": [7, 0], "to": [30, 0]})
    st = s.do(ctx, "drop", {"cancel": True})
    assert st["geometry"][4]["p"][2] == pytest.approx(7, abs=1e-4)
    st = s.do(ctx, "undo", {})
    assert st["geometry"][4]["p"][:2] == pytest.approx([20, 10], abs=1e-4)


def test_sketch_on_a_face_with_its_edges_as_references(ctx, doc, sketch):
    body, box = block(doc)
    face = top_face(box)
    s = sketch(object="Body", face=face)
    scene = s.scene()
    assert len(scene["refs"]) == 4 and len(scene["lines"]) >= 4 and scene["axes"] == ["X", "Y"]
    ref = next(r for r in scene["refs"] if all(abs(p[1]) < 1e-6 for p in r["p"]))  # along y = 0
    st = s.do(ctx, "reference", {"object": ref["object"], "edge": ref["edge"]})
    assert st["external"][0]["i"] == -3 and st["external"][0]["added"]
    st = s.do(ctx, "add", {"geometry": [{"type": "circle", "center": [20, 11], "radius": 4}],
                           "constraints": [{"type": "Distance", "args": [0, 3, -3, 10]}]})
    assert st["geometry"][0]["p"][1] == pytest.approx(10)
    st = s.do(ctx, "undo", {})
    st = s.do(ctx, "undo", {})
    assert st["external"] == []
    s.do(ctx, "redo", {})
    st = s.do(ctx, "redo", {})
    assert st["status"]["ok"] and len(st["external"]) == 1 and st["geometry"][0]["p"][1] == pytest.approx(10)
    made, _ = s.finish(ctx)
    sk = doc.getObject(made["sketch"])
    assert made["body"] == "Body" and sk.Placement.Base.z == pytest.approx(10) and len(sk.ExternalGeometry) == 1
    from openfillet.tools import build_registry
    from openfillet.llm.types import ToolCall

    registry = build_registry()
    res = registry.execute(ToolCall("1", "pocket", {"profile": made["sketch"], "through_all": True}), ctx)
    assert not res.is_error, res.text
    assert body.Shape.Volume == pytest.approx(60 * 40 * 10 - math.pi * 16 * 10, rel=1e-4)
    # a reference can be deleted again in the editor
    again = sketch(sketch=made["sketch"])
    with pytest.raises(ToolError, match="before"):
        again.do(ctx, "delete", {"geometry": [-3]})


def test_reference_of_the_new_sketch_can_be_deleted(ctx, doc, sketch):
    _, box = block(doc)
    s = sketch(object="Box", face=top_face(box))
    refs = s.scene()["refs"]
    for r in refs[:3]:
        s.do(ctx, "reference", {"object": r["object"], "edge": r["edge"]})
    with pytest.raises(ToolError, match="already"):
        s.do(ctx, "reference", {"object": refs[0]["object"], "edge": refs[0]["edge"]})
    last = s.state()["external"][2]["p"]
    st = s.do(ctx, "delete", {"geometry": [-4]})
    assert len(st["external"]) == 2 and st["external"][1]["p"] == last


def test_edit_keeps_names_expressions_and_the_features_on_it(App, ctx, doc, sketch):
    import Part
    import Sketcher

    body = doc.addObject("PartDesign::Body", "Body")
    sk = body.newObject("Sketcher::SketchObject", "Sketch")
    sk.AttachmentSupport = (ctx.origin_feature(body, "XY_Plane"), [""])
    sk.MapMode = "FlatFace"
    from test_edit_freecad import _rectangle

    _rectangle(App, Part, Sketcher, sk, 20, 10)
    doc.recompute()
    sheet = doc.addObject("Spreadsheet::Sheet", "Params")
    sheet.set("A1", "24")
    sheet.setAlias("A1", "wide")
    doc.recompute()
    n = len(sk.Constraints)
    for i in range(n):
        sk.renameConstraint(i, "")
    dims = [i for i, c in enumerate(sk.Constraints) if c.Type.startswith("Distance")]
    assert dims, [c.Type for c in sk.Constraints]
    sk.setExpression("Constraints[%d]" % dims[0], "Params.wide")
    sk.renameConstraint(dims[1], "height")
    pad = body.newObject("PartDesign::Pad", "Pad")
    pad.Profile = sk
    pad.setExpression("Length", "Sketch.Constraints.height / 2")
    doc.recompute()
    ids = [sk.getGeometryId(i) for i in range(4)]

    s = sketch(sketch="Sketch")
    st = s.state()
    driven = next(c for c in st["constraints"] if c.get("expression"))
    assert driven["i"] == dims[0] and driven["expression"] == "Params.wide"
    with pytest.raises(ToolError, match="expression"):
        s.do(ctx, "value", {"constraint": dims[0], "value": 9})
    height = next(c for c in st["constraints"] if c.get("name") == "height")
    s.do(ctx, "value", {"constraint": height["i"], "value": 16})
    first = next(c["i"] for c in st["constraints"] if c["type"] in ("Horizontal", "Vertical"))
    s.do(ctx, "delete", {"constraints": [first]})  # the numbers of the later ones move
    s.do(ctx, "add", {"geometry": [{"type": "circle", "center": [10, 5], "radius": 2}]})
    made, note = s.finish(ctx)
    assert not made["new"] and "edited" in note and len(sk.Constraints) == n - 1
    assert [sk.getGeometryId(i) for i in range(4)] == ids
    assert pad.Length.Value == pytest.approx(8) and not [o.Name for o in doc.Objects if "Invalid" in o.State]
    engine = dict(sk.ExpressionEngine)
    assert list(engine.values()) == ["Params.wide"] and not [c for c in sk.Constraints if c.Name.startswith("of_")]
    sheet.set("A1", "30")
    doc.recompute()
    sk.touch()
    doc.recompute()
    assert sk.Shape.BoundBox.XLength == pytest.approx(30)
    ctx.undo_turn()
    assert len(sk.Constraints) == n and len(sk.Geometry) == 4


def test_finish_notices_a_change_made_meanwhile_and_a_broken_feature(App, ctx, doc, sketch):
    import Part

    body, box = block(doc)
    s = sketch(plane="XY", body="Body")
    s.do(ctx, "add", {"geometry": [{"type": "circle", "center": [0, 0], "radius": 5}]})
    made, _ = s.finish(ctx)
    sk = doc.getObject(made["sketch"])
    pad = body.newObject("PartDesign::Pad", "Pad")
    pad.Profile, pad.Length = sk, 30
    doc.recompute()
    s = sketch(sketch=sk.Name)
    sk.addGeometry(Part.Circle(App.Vector(30, 20, 0), App.Vector(0, 0, 1), 3))
    doc.recompute()
    s.do(ctx, "delete", {"geometry": [0]})
    with pytest.raises(SketchChanged):
        s.finish(ctx)
    with pytest.raises(ToolError, match="rolled back"):  # a pad needs an outline
        s.finish(ctx, replace=True)
    assert len(sk.Geometry) == 2 and "Invalid" not in pad.State
    s.do(ctx, "add", {"geometry": [{"type": "circle", "center": [0, 0], "radius": 6}]})
    s.finish(ctx, replace=True)
    assert len(sk.Geometry) == 1 and sk.Geometry[0].Radius == pytest.approx(6)


def test_cancel_leaves_no_trace(App, ctx, doc, sketch):
    block(doc)
    before = (len(doc.Objects), list(doc.UndoNames), set(App.listDocuments()))
    s = sketch(sketch=None, plane="YZ", offset=5, body="Body")
    assert App.ActiveDocument.Name == doc.Name
    s.do(ctx, "add", {"geometry": [rectangle()]})
    s.close()
    assert (len(doc.Objects), list(doc.UndoNames), set(App.listDocuments())) == before


def test_bad_requests_never_reach_the_solver(ctx, sketch):
    """FreeCAD ends the whole process on some malformed constraints."""
    s = sketch(plane="XY", body="none")
    s.do(ctx, "add", {"geometry": [rectangle(), {"type": "circle", "center": [0, 50], "radius": 5}]})
    for kind, args in (("Coincident", [0, 1, 99, 1]), ("Coincident", [0, 1, 4, 1]), ("Coincident", [0, 0, 1, 1]),
                       ("Radius", [0, 5]), ("Radius", [4, -5]), ("Horizontal", [4]), ("Tangent", [0, 1]), ("Equal", [0, 4]),
                       ("Parallel", [0, 0]), ("Horizontal", [-1]), ("Nonsense", [0]), ("Distance", [0, float("nan")]),
                       ("Coincident", [0, 1]), ("Symmetric", [0, 1, 0, 2, 4]), ("Equal", [-7, 0]), ("Equal", ["0", 1])):
        with pytest.raises(ToolError):
            s.do(ctx, "constrain", {"constraints": [{"type": kind, "args": args}]})
    for op, a in (("add", {"geometry": [{"type": "line", "start": [0, 0], "end": [0, 0]}]}), ("add", {"geometry": "x"}),
                  ("add", {"geometry": [{"type": "circle", "center": [0, 0], "radius": 1e9}]}), ("delete", {}),
                  ("delete", {"geometry": [-1]}), ("trim", {"geometry": 9, "point": [0, 0]}), ("_step", {}), ("value", {"constraint": 99})):
        with pytest.raises(ToolError):
            s.do(ctx, op, a)
    assert s.rev == 1 and len(s.state()["geometry"]) == 5


def test_large_sketch_stays_quick(ctx, sketch):
    import time

    s = sketch(plane="XY", body="none")
    for k in range(4):
        pts = [[100 * (1 + k) * math.cos(a * math.pi / 30), 100 * (1 + k) * math.sin(a * math.pi / 30)] for a in range(60)]
        s.do(ctx, "add", {"geometry": [{"type": "polygon", "points": pts, "closed": True}]})
    t = time.perf_counter()
    for k in range(10):
        s.drag({"geometry": 5, "pos": 1, "to": [120 + k, 60]})
    assert (time.perf_counter() - t) / 10 < 0.25
    s.do(ctx, "drop", {})


def test_web_session_is_one_version(App, tmp_path):
    from openfillet.config import Settings
    from openfillet.web.service import FreeCADBackend, FreeCADWorker, ProjectService
    from openfillet.web.store import ProjectStore, StoreError

    worker = FreeCADWorker()
    worker.bind()
    service = ProjectService(ProjectStore(str(tmp_path)), FreeCADBackend(), worker, settings_loader=Settings)
    pid = service.create_project("Sketching")["id"]
    call = lambda **d: service.sketches.handle(pid, d)  # noqa: E731
    versions = len(service.history(pid)["versions"])
    st = call(action="start", target={"plane": "XY"})
    sid = st["session"]
    st = call(action="do", session=sid, rev=st["rev"], op="add", args={"geometry": [rectangle()]})
    with pytest.raises(StoreError) as stale:
        call(action="do", session=sid, rev=0, op="undo")
    assert stale.value.status == 412
    call(action="drag", session=sid, rev=st["rev"], geometry=1, pos=2, to=[44, 22])
    st = call(action="do", session=sid, rev=st["rev"], op="drop")
    assert len(service.history(pid)["versions"]) == versions, "steps in the editor are no versions"
    made = call(action="finish", session=sid, rev=st["rev"])
    assert made["sketch"] and made["body"] and made["closed"] == 1
    history = service.history(pid)
    assert len(history["versions"]) == versions + 1 and history["versions"][0]["label"] == "Drew Sketch in the sketch editor"
    with pytest.raises(StoreError):
        call(action="state", session=sid)
    res = service.run_command(pid, "extrude", {"profile": made["sketch"], "length": 5})
    assert res["changed"]
    service.undo(pid)
    service.undo(pid)
    assert service.tree(pid)["count"] == 0
    # the edit of an existing sketch, cancelled: no version, no document left
    service.redo(pid)
    documents = set(App.listDocuments())
    st = call(action="start", target={"sketch": made["sketch"]})
    call(action="cancel", session=st["session"])
    assert set(App.listDocuments()) == documents and not service.history(pid)["versions"][0]["label"].startswith("Edited")
    service.sketches.handle(pid, {"action": "start", "target": {"plane": "XZ"}})
    service.delete_project(pid)
    assert not [d for d in App.listDocuments() if d.startswith("SketchEditor")]
