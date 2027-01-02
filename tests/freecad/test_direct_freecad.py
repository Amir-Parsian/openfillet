"""Building by hand in the web app (shapes, combine, copies, move, mates) against a real FreeCAD: the
commands behind the ribbon and the handles, and the previews that must leave the model as it was."""

import math

import pytest

from openfillet.scene.direct import PREVIEW_TOOLS, joint_list, placement_info, preview
from openfillet.scene.ribbon import COMMAND_TOOLS, execute_command, prepare_command
from openfillet.tools.registry import ToolError

V = pytest.approx


@pytest.fixture
def look(ctx, reg):
    """Preview a tool and check that the document is as it was."""

    def call(tool, **args):
        doc = ctx.active_doc()

        def form(o):  # (not the bounding box: it is that of the triangles once a shape has been drawn)
            s = getattr(o, "Shape", None)
            if s is None or s.isNull():
                return None
            return (len(s.Faces), round(s.Volume, 4), [tuple(round(x, 5) for x in v.Point) for v in s.Vertexes],
                    [round(x, 5) for x in o.Placement.toMatrix().A])

        def state():
            return [(o.Name, o.Label, form(o), getattr(o, "Visibility", None)) for o in doc.Objects]

        before, undo = state(), list(doc.UndoNames)
        try:
            return preview(ctx, *prepare_command(reg, tool, args))
        finally:
            assert state() == before
            assert list(doc.UndoNames) == undo

    return call


@pytest.fixture
def do(ctx, reg, run):
    """Run a tool the way the ribbon does (create_body and create_sketch as the copilot does)."""

    def call(tool, **args):
        if tool not in COMMAND_TOOLS:
            return run(tool, **args)
        return execute_command(ctx, *prepare_command(reg, tool, args))[1]

    return call


def solver(ctx):
    from openfillet.tools import assembly_api

    if not assembly_api.solver_available(ctx.active_doc()):
        pytest.skip("this FreeCAD has no Assembly workbench")


def box_of(obj):
    from openfillet.tools.fc import global_shape

    b = global_shape(obj).BoundBox
    return [b.XMin, b.YMin, b.ZMin, b.XMax, b.YMax, b.ZMax]


def test_every_preview_tool_is_a_ribbon_command_that_changes_the_model(reg):
    for name in PREVIEW_TOOLS:
        assert name in COMMAND_TOOLS and reg.get(name).mutates


# ---------------------------------------------------------------------- shapes

def test_a_tube_at_the_origin(doc, do, look):
    shown = look("create_primitive", kind="tube", radius=10, inner_radius=6, height=20)
    assert len(shown["scene"]["objects"]) == 1 and not shown["hidden"] and not shown["moved"]
    assert shown["scene"]["bounds"] == V([-10, -10, 0, 10, 10, 20], abs=0.2)
    assert not doc.Objects
    do("create_primitive", kind="tube", radius=10, inner_radius=6, height=20)
    tube = doc.Objects[0]
    assert tube.Shape.Volume == V(math.pi * (100 - 36) * 20) and tube.Label == "Tube"
    tube.OuterRadius = 12  # an ordinary parametric FreeCAD object
    doc.recompute()
    assert tube.Shape.Volume == V(math.pi * (144 - 36) * 20)


def test_a_tube_needs_a_wall(doc, look):
    with pytest.raises(ToolError, match="smaller than its radius"):
        look("create_primitive", kind="tube", radius=5, inner_radius=5, height=20)


@pytest.mark.parametrize("kind, sizes, box", [
    ("box", {"length": 10, "width": 6, "height": 4}, [45, 2, 10, 55, 8, 14]),
    ("cylinder", {"radius": 3, "height": 4}, [47, 2, 10, 53, 8, 14]),
    ("cone", {"radius1": 3, "radius2": 0, "height": 4}, [47, 2, 10, 53, 8, 14]),
    ("tube", {"radius": 3, "inner_radius": 2, "height": 4}, [47, 2, 10, 53, 8, 14]),
])
def test_a_shape_on_a_picked_face_stands_at_the_click(doc, ctx, do, kind, sizes, box):
    do("create_primitive", kind="box", length=100, width=60, height=10)
    do("create_primitive", kind=kind, on_face="Box:Face6", position=[50, 5, 99], **sizes)
    shape = doc.Objects[-1].Shape
    b = shape.optimalBoundingBox()
    assert [b.XMin, b.YMin, b.ZMin, b.XMax, b.YMax, b.ZMax] == V(box, abs=1e-3)


def test_a_shape_into_the_part_and_on_the_underside(doc, do):
    do("create_primitive", kind="box", length=100, width=60, height=10)
    do("create_primitive", kind="box", length=10, width=10, height=4, on_face="Box:Face6", inward=True)
    assert box_of(doc.Objects[-1]) == V([45, 25, 6, 55, 35, 10])
    do("create_primitive", kind="cylinder", radius=5, height=4, on_face="Box:Face5")  # the face that looks down
    assert box_of(doc.Objects[-1])[2::3] == V([-4, 0])
    with pytest.raises(ToolError):
        do("create_primitive", kind="cylinder", radius=5, height=4, on_face="Box:Edge1")


def test_a_shape_added_to_and_cut_from_a_turned_body(App, doc, do):
    do("create_body", label="Plate")
    body = doc.Objects[0]
    do("create_primitive", kind="box", length=40, width=40, height=10, body=body.Name)
    body.Placement = App.Placement(App.Vector(100, 0, 0), App.Rotation(App.Vector(0, 1, 0), 90))
    doc.recompute()
    flat = [i for i, f in enumerate(body.Shape.Faces, 1) if f.normalAt(0, 0).x > 0.99][0]
    do("create_primitive", kind="cylinder", radius=5, height=6, body=body.Name, on_face="%s:Face%d" % (body.Name, flat))
    assert body.Shape.Volume == V(16000 + math.pi * 25 * 6)
    flat = [i for i, f in enumerate(body.Shape.Faces, 1) if f.normalAt(0, 0).x < -0.99][0]
    do("create_primitive", kind="cylinder", radius=3, height=4, body=body.Name, on_face="%s:Face%d" % (body.Name, flat),
       subtractive=True)
    assert body.Shape.Volume == V(16000 + math.pi * 25 * 6 - math.pi * 9 * 4)


# ---------------------------------------------------------------------- combine, copies

def test_a_cut_shows_the_result_in_place_of_its_inputs(doc, do, look):
    do("create_primitive", kind="box", length=20, width=20, height=20)
    do("create_primitive", kind="cylinder", radius=5, height=20, position=[10, 10, 0])
    shown = look("boolean", operation="cut", base="Box", tools=["Cylinder"])
    assert len(shown["scene"]["objects"]) == 1 and sorted(shown["hidden"]) == ["Box", "Cylinder"]


def test_a_mirror_joined_with_its_original_is_one_solid(doc, do):
    do("create_primitive", kind="box", length=10, width=10, height=10)
    do("pattern", object="Box", kind="mirror", mirror_face="Face2", join=True)
    whole = doc.Objects[-1]
    assert whole.TypeId == "Part::Fuse" and whole.Shape.Volume == V(2000) and len(whole.Shape.Solids) == 1
    assert box_of(whole)[0::3] == V([0, 20])


# ---------------------------------------------------------------------- moving

def test_a_moved_part_is_previewed_as_a_motion(doc, do, look):
    do("create_primitive", kind="box", length=10, width=10, height=10)
    shown = look("transform_object", object="Box", translate=[5, 0, 0], rotation_axis=[0, 0, 1], rotation_angle=90,
                 rotation_center=[10, 5, 5])
    assert shown["scene"]["objects"] == [] and shown["hidden"] == []
    (moved,) = shown["moved"]
    m = moved["matrix"]
    assert moved["name"] == "Box"
    # the corner (0, 0, 0) goes to (5, 0, 0) and turns about (10, 5, 5) by 90 degrees: (15, 0, 0)
    assert m[12:15] == V([15, 0, 0]) and m[0:3] == V([0, 1, 0], abs=1e-9)


def test_what_can_be_dragged(App, doc, ctx, do):
    do("create_primitive", kind="box", length=10, width=20, height=30)
    info = placement_info(ctx, "Box")
    assert info["movable"] and info["center"] == [5, 10, 15] and info["shown"] == ["Box"]
    box = doc.getObject("Box")
    box.setExpression("Placement.Base.x", "5 mm + 1 mm")
    doc.recompute()
    info = placement_info(ctx, "Box")
    assert not info["movable"] and "Placement.Base.x" in info["why"] and info["todo"]
    box.setExpression("Placement.Base.x", None)
    box.setExpression("Length", "12 mm")  # a size, not the place
    assert placement_info(ctx, "Box")["movable"]
    with pytest.raises(ToolError):
        placement_info(ctx, "Nothing")


def test_an_attached_sketch_and_a_feature_of_a_body(doc, ctx, do):
    do("create_body", label="Plate")
    body = doc.Objects[0]
    do("create_primitive", kind="box", length=40, width=40, height=10, body=body.Name)
    feature = [o for o in doc.Objects if o.TypeId == "PartDesign::AdditiveBox"][0]
    info = placement_info(ctx, feature.Name)
    assert info["movable"] and info["object"] == body.Name and "whole Body" in info["note"]
    do("create_sketch", attach_object=feature.Name, attach_face="Face6")
    sketch = [o for o in doc.Objects if o.TypeId == "Sketcher::SketchObject"][0]
    info = placement_info(ctx, sketch.Name)
    assert not info["movable"] and "is attached to" in info["why"] and "Re-attach" in info["todo"]


# ---------------------------------------------------------------------- mates

@pytest.fixture
def pair(doc, ctx, do):
    """An assembly of a plate with a bore and a pin, apart from each other."""
    solver(ctx)
    do("create_primitive", kind="box", length=40, width=40, height=10)
    do("create_primitive", kind="cylinder", radius=5, height=10, position=[20, 20, 0], label="Bore")
    do("boolean", operation="cut", base="Box", tools=["Cylinder"], label="Plate")
    do("create_primitive", kind="cylinder", radius=5, height=30, position=[100, 0, 0], label="Pin")
    plate, pin = doc.getObjectsByLabel("Plate")[0].Name, doc.getObjectsByLabel("Pin")[0].Name
    out = do("create_assembly", label="Pair", parts=[plate, pin])
    asm = doc.getObject(out["created"])
    a, b = (doc.getObject(n) for n in out["parts"])

    def face(part, kind, z=None):
        for i, f in enumerate(part.Shape.Faces, 1):
            if type(f.Surface).__name__ == kind and (z is None or f.normalAt(0, 0).z * z > 0.99):
                return "%s:Face%d" % (part.Name, i)
        raise AssertionError(kind)

    return asm, a, b, face


def test_an_assembly_from_loose_parts(doc, ctx, pair):
    asm, a, b, _face = pair
    assert box_of(a) == V([0, 0, 0, 40, 40, 10]) and box_of(b)[0::3] == V([95, 105])
    (row,) = joint_list(ctx)["assemblies"]
    assert row["name"] == asm.Name and row["grounded"] == [a.Name] and sorted(row["parts"]) == sorted([a.Name, b.Name])
    assert row["joints"] == []


def test_mate_previews_leave_nothing_behind(doc, ctx, do, look, pair):
    asm, a, b, face = pair
    args = {"type": "revolute", "a": face(a, "Cylinder"), "b": face(b, "Cylinder")}
    count = len(doc.Objects)
    for i in range(12):  # what typing in the form causes
        shown = look("add_joint", orientation=("aligned", "opposed")[i % 2], offset=i, **args)
        assert [m["name"] for m in shown["moved"]] == [b.Name] and not shown["hidden"]
        assert shown["result"]["orientation"] == ("aligned", "opposed")[i % 2]
    with pytest.raises(ToolError):
        look("add_joint", type="revolute", a=args["a"], b=a.Name + ":Face1")
    assert len(doc.Objects) == count
    do("add_joint", **args)
    (row,) = joint_list(ctx)["assemblies"]
    (joint,) = row["joints"]
    assert joint["type"] == "revolute" and joint["editable"] and joint["a"] == args["a"]
    assert joint["point"][:2] == V([20, 20]) and abs(joint["axis"][2]) == V(1) and joint["offset"] == 0
    look("edit_joint", joint=joint["name"], offset=4)


def test_a_mated_part_says_what_holds_it(doc, ctx, do, pair):
    asm, a, b, face = pair
    out = do("add_joint", type="cylindrical", a=face(a, "Cylinder"), b=face(b, "Cylinder"), label="Pin in bore",
             min_length=0, max_length=12)
    info = placement_info(ctx, b.Name)
    assert not info["movable"] and "Pin in bore" in info["why"] and [j["name"] for j in info["joints"]] == [out["joint"]]
    info = placement_info(ctx, a.Name)
    assert info["movable"] and "grounded" in info["note"], info
    row = joint_list(ctx)["assemblies"][0]["joints"][0]
    assert row["limits"]["max_length"] == V(12) and "length" in row["position"]
    do("edit_joint", joint=out["joint"], suppressed=True)
    info = placement_info(ctx, b.Name)
    assert info["movable"], info
    assert joint_list(ctx)["assemblies"][0]["joints"][0]["suppressed"]


def test_the_part_joined_to_a_moved_grounded_part_follows(doc, ctx, do, look, pair):
    asm, a, b, face = pair
    do("add_joint", type="revolute", a=face(a, "Cylinder"), b=face(b, "Cylinder"))
    before = box_of(b)
    shown = look("transform_object", object=a.Name, translate=[0, 0, 7])
    do("transform_object", object=a.Name, translate=[0, 0, 7])
    assert box_of(a)[2] == V(7)
    assert box_of(b)[2] - before[2] == V(7), "the joint holds after the move"
    assert sorted(m["name"] for m in shown["moved"]) == sorted([a.Name, b.Name])


def test_a_part_is_not_taken_twice(doc, do, pair):
    asm, a, b, _face = pair
    with pytest.raises(ToolError, match="already a part"):
        do("create_assembly", label="Again", parts=[a.Name])
    do("create_primitive", kind="sphere", radius=3)
    with pytest.raises(ToolError, match="twice"):
        do("create_assembly", label="Again", parts=["Sphere", "Sphere"])


def test_deleting_a_joint_or_a_part_keeps_the_assembly(doc, ctx, do, pair):
    asm, a, b, face = pair
    joint = do("add_joint", type="revolute", a=face(a, "Cylinder"), b=face(b, "Cylinder"))["joint"]
    ctx.begin_turn()
    assert do("delete_objects", objects=[joint])["deleted"] == [joint]
    assert doc.getObject(asm.Name) is not None and len(joint_list(ctx)["assemblies"][0]["parts"]) == 2
    ctx.undo_turn()
    row = joint_list(ctx)["assemblies"][0]["joints"][0]
    assert row["name"] == joint and "error" not in row  # back, with its references
    pin = b.Name
    with pytest.raises(ToolError, match="%s is used by .*%s" % (pin, joint)):
        do("delete_objects", objects=[b.Name])
    assert do("delete_objects", objects=[b.Name], with_dependents=True)["deleted"] == sorted([pin, joint])
    (row,) = joint_list(ctx)["assemblies"]
    assert row["parts"] == [a.Name] and row["grounded"] == [a.Name] and not row["joints"]


def test_a_preview_leaves_nothing_for_the_next_joint_to_crash_on(ctx, do, look, pair):
    """FreeCAD's assembly remembers the parts it last solved by pointer, also those of a step rolled back since."""
    asm, a, b, face = pair
    do("edit_part", part=b.Name, grounded=True)
    args = dict(part=b.Name, count=3, spacing=30, direction=[1, 0, 0])
    for _ in range(3):
        look("pattern_part", **args)
    assert len(do("pattern_part", **args)["copies"]) == 2
    assert len(joint_list(ctx)["assemblies"][0]["parts"]) == 4
