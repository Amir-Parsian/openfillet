"""Assembly tools without FreeCAD: reference parsing, interference logic, BOM output, joint bookkeeping."""

import contextlib
import csv
import io
from types import SimpleNamespace

import pytest

from openfillet.agent.context import assembly_summary
from openfillet.llm.types import ToolCall
from openfillet.tools import ToolError, build_registry
from openfillet.tools import assembly_api as api
from openfillet.tools.assembly_tools import (
    bom_csv,
    bom_markdown,
    bom_totals,
    find_interferences,
    normalize_element,
    split_ref,
)
from openfillet.tools.fc import PREPARE_SUFFIX, FreeCADContext


# ----------------------------------------------------------------------
# fakes: axis-aligned boxes stand in for solids
# ----------------------------------------------------------------------

class Vec:
    def __init__(self, x, y, z):
        self.x, self.y, self.z = x, y, z

    def __mul__(self, k):
        return Vec(self.x * k, self.y * k, self.z * k)

    def __add__(self, o):
        return Vec(self.x + o.x, self.y + o.y, self.z + o.z)


class Box:
    """A solid box from (x0, y0, z0) to (x1, y1, z1)."""

    def __init__(self, x0, y0, z0, x1, y1, z1):
        self.lo, self.hi = (x0, y0, z0), (x1, y1, z1)
        self.BoundBox = SimpleNamespace(XMin=x0, YMin=y0, ZMin=z0, XMax=x1, YMax=y1, ZMax=z1, XLength=x1 - x0,
                                        YLength=y1 - y0, ZLength=z1 - z0)
        self.Volume = max(0.0, x1 - x0) * max(0.0, y1 - y0) * max(0.0, z1 - z0)
        self.Solids = [self] if self.Volume > 0 else []
        self.CenterOfMass = Vec((x0 + x1) / 2, (y0 + y1) / 2, (z0 + z1) / 2)

    def distToShape(self, other):
        gaps = [max(0.0, other.lo[i] - self.hi[i], self.lo[i] - other.hi[i]) for i in range(3)]
        p = [min(max(other.lo[i], self.lo[i]), self.hi[i]) for i in range(3)]  # closest point on self
        q = [min(max(p[i], other.lo[i]), other.hi[i]) for i in range(3)]
        return sum(g * g for g in gaps) ** 0.5, [(Vec(*p), Vec(*q))], None

    def common(self, other):
        lo = [max(self.lo[i], other.lo[i]) for i in range(3)]
        hi = [min(self.hi[i], other.hi[i]) for i in range(3)]
        return Box(*(lo + [max(lo[i], hi[i]) for i in range(3)]))


def test_find_interferences_classifies_pairs():
    items = [
        ("A", "Left", Box(0, 0, 0, 10, 10, 10)),
        ("B", "Right", Box(9, 0, 0, 19, 10, 10)),    # 1 mm overlap with A
        ("C", "Lid", Box(0, 0, 10, 10, 10, 12)),     # rests on A
        ("D", "Near", Box(19.5, 0, 0, 25, 10, 10)),  # 0.5 mm from B
        ("E", "Far", Box(100, 0, 0, 110, 10, 10)),
    ]
    pairs, measured = find_interferences(items)
    assert [(p["a"], p["b"], p["status"]) for p in pairs] == [("A", "B", "interference"), ("A", "C", "contact"),
                                                               ("B", "C", "contact")]
    hit = pairs[0]
    assert hit["overlap_volume"] == pytest.approx(100) and hit["overlap_size"] == [1, 10, 10]
    assert hit["overlap_location"] == [9.5, 5, 5] and hit["labels"] == ["Left", "Right"]
    assert measured == 3  # pairs with D and E are ruled out by their bounding boxes

    pairs, _ = find_interferences(items, clearance=1.0)
    near = [p for p in pairs if p["status"] == "clearance"]
    assert [(p["a"], p["b"], p["min_clearance"]) for p in near] == [("B", "D", 0.5)]
    assert pairs[0]["status"] == "interference" and pairs[-1]["status"] == "contact"


def test_find_interferences_ignores_numerical_slivers():
    # a boolean that leaves a sliver far below the parts' volume is a contact, not a collision
    a, b = Box(0, 0, 0, 10, 10, 10), Box(10 - 1e-9, 0, 0, 20, 10, 10)
    pairs, _ = find_interferences([("a", "a", a), ("b", "b", b)])
    assert [p["status"] for p in pairs] == ["contact"]


def test_split_ref_and_element_names():
    assert split_ref("Shaft:Face3") == ("Shaft", "Face3")
    assert split_ref("Bearing_1.edge12") == ("Bearing_1", "Edge12")
    assert split_ref(" Housing : VERTEX2 ") == ("Housing", "Vertex2")
    assert split_ref("Housing") == ("Housing", "")
    assert split_ref("v1.2 bracket") == ("v1.2 bracket", "")  # a dot in a label is not an element
    for bad in ("Face0", "Face", "Facet3", "Edge-1"):
        with pytest.raises(ToolError):
            normalize_element(bad)


ROWS = [
    {"item": 1, "quantity": 1, "label": "Plate", "name": "Plate", "size": [40.0, 20.0, 5.0], "instances": ["Plate_1"]},
    {"item": 2, "quantity": 4, "label": "Bolt | M4", "name": "Bolt", "material": "Steel", "mass_g": 0.987,
     "size": [4.0, 4.0, 10.0], "source_file": "bolt.step", "instances": ["Bolt_1", "Bolt_2", "Bolt_3", "Bolt_4"]},
]


def test_bom_outputs():
    table = list(csv.reader(io.StringIO(bom_csv(ROWS))))
    assert table[0] == ["Item", "Qty", "Part", "Object", "Material", "Mass (g)", "Size (mm)", "Source file"]
    assert table[2] == ["2", "4", "Bolt | M4", "Bolt", "Steel", "0.987", "4 x 4 x 10", "bolt.step"]
    md = bom_markdown(ROWS, "Bracket").splitlines()
    assert md[0] == "# Bill of materials: Bracket"
    assert md[-1] == "| 2 | 4 | Bolt \\| M4 | Bolt | Steel | 0.987 | 4 x 4 x 10 | bolt.step |"
    assert bom_totals(ROWS) == {"parts": 5, "distinct_parts": 2}
    with_mass = [dict(ROWS[0], mass_g=10.0), ROWS[1]]
    assert bom_totals(with_mass)["mass_g"] == pytest.approx(10 + 4 * 0.987)


# ----------------------------------------------------------------------
# assembly structure with fake document objects
# ----------------------------------------------------------------------

def obj(name, type_id, label=None, **kw):
    o = SimpleNamespace(Name=name, TypeId=type_id, Label=label or name, **kw)
    o.getLinkedObject = lambda recursive=True: kw.get("LinkedObject", o)
    return o


def fake_assembly():
    """A grounded housing and three links to one bolt. Returns (assembly, parts, joint group)."""
    housing, bolt = obj("Housing", "Part::Feature", Shape=1), obj("Bolt", "Part::Feature", Shape=1)
    parts = [obj("Housing_1", "App::Link", LinkedObject=housing, ElementCount=0)]
    parts += [obj("Bolt_%d" % i, "App::Link", LinkedObject=bolt, ElementCount=0) for i in (1, 2, 3)]
    asm = obj("Assembly", api.ASSEMBLY_TYPE, "Gearbox")
    ground = obj("GroundedJoint", "App::FeaturePython", ObjectToGround=parts[0])
    group = obj("Joints", api.JOINT_GROUP_TYPE, Group=[ground])
    asm.Group = [obj("Origin", "App::Origin"), group] + parts
    asm.Document = SimpleNamespace(getObject=lambda n: {p.Name: p for p in parts}.get(n))
    return asm, parts, group


def joint(name, jtype, ref1, ref2, active=True):
    return obj(name, "App::FeaturePython", JointType=jtype, Reference1=ref1, Reference2=ref2, Activated=active)


def test_components_grounding_and_dof():
    asm, parts, group = fake_assembly()
    assert [p.Name for p in api.components(asm)] == ["Housing_1", "Bolt_1", "Bolt_2", "Bolt_3"]
    assert api.grounded(asm) == [parts[0]]
    assert api.remaining_dof(asm) == 18  # three loose bolts
    # FreeCAD 1.0 roots references at the assembly; later versions at the part
    j1 = joint("Joint", "Revolute", [asm, ["Housing_1.Face3", "Housing_1.Face3"]], [parts[1], ["Edge2", "Edge2"]])
    j2 = joint("Joint001", "Fixed", [parts[0], ["Face1", "Face1"]], [asm, ["Bolt_2.Face4", "Bolt_2.Face4"]])
    j3 = joint("Joint002", "Fixed", [parts[0], [""]], [parts[3], [""]], active=False)
    group.Group += [j1, j2, j3]
    assert api.joints(asm) == [j1, j2, j3]
    assert api.joint_parts(asm, j1) == (parts[0], parts[1]) and api.joint_parts(asm, j2) == (parts[0], parts[2])
    assert api.side_of(asm, j2, parts[2]) == 2 and api.ref_element(j1.Reference1) == "Face3"
    assert api.remaining_dof(asm) == 18 - 5 - 6  # the suppressed joint does not count


def test_assembly_summary_groups_repeated_parts():
    asm, parts, group = fake_assembly()
    group.Group.append(joint("Joint", "Revolute", [parts[0], ["Face1", "Face1"]], [parts[1], ["Face2", "Face2"]]))
    assert assembly_summary(asm) == ('; parts: "Housing" (Housing_1, grounded), "Bolt" x3 (Bolt_1, Bolt_2, Bolt_3); '
                                     "joints: Joint Revolute(Housing_1, Bolt_1)")
    group.Group.pop()
    assert assembly_summary(asm).endswith("; no joints yet")


# ----------------------------------------------------------------------
# undo steps
# ----------------------------------------------------------------------

class FakeDoc:
    """Records transactions like FreeCAD: opening one commits the open one; empty ones are dropped."""

    Name = "Doc"

    def __init__(self):
        self.UndoNames, self.RedoNames = [], []
        self.open, self.changed = None, False

    def openTransaction(self, name):
        self.commitTransaction()
        self.open, self.changed = name, False

    def commitTransaction(self):
        if self.open and self.changed:
            self.UndoNames.insert(0, self.open)
            self.RedoNames = []
        self.open = None

    def abortTransaction(self):
        self.open = None

    def change(self):
        self.changed = True

    def undo(self):
        self.RedoNames.insert(0, self.UndoNames.pop(0))

    def redo(self):
        self.UndoNames.insert(0, self.RedoNames.pop(0))

    def recompute(self):
        pass


def fake_context(doc, split=True):
    ctx = FreeCADContext.__new__(FreeCADContext)  # without FreeCAD
    ctx.state, ctx.turn_transactions, ctx._prepared = {}, [], []
    ctx.split_link_steps = split
    ctx.active_doc = lambda create=False: doc
    return ctx


@contextlib.contextmanager
def tool_transaction(doc, ctx, name):
    """What FreeCADContext.invoke does around a mutating tool (minus recompute and validation)."""
    ctx._prepared = []
    doc.openTransaction("Copilot: " + name)
    try:
        yield
    except BaseException:
        doc.abortTransaction()
        ctx._undo_prepared(doc)
        raise
    doc.commitTransaction()
    ctx.turn_transactions.append((doc.Name, "Copilot: " + name))


def test_link_creation_step_and_undo_pairs():
    doc = FakeDoc()
    ctx = fake_context(doc)
    reg = build_registry()
    with tool_transaction(doc, ctx, "add_part"):
        with ctx.link_creation_step(doc, "add_part"):
            doc.change()  # the new link
        doc.change()  # its target and placement
    assert doc.UndoNames == ["Copilot: add_part", "Copilot: add_part" + PREPARE_SUFFIX]
    assert ctx.turn_transactions == [("Doc", "Copilot: add_part" + PREPARE_SUFFIX), ("Doc", "Copilot: add_part")]

    with pytest.raises(ToolError):  # a failing tool also drops its prepare step
        with tool_transaction(doc, ctx, "add_joint"):
            with ctx.link_creation_step(doc, "add_joint"):
                doc.change()
            doc.change()
            raise ToolError("solver failed")
    assert doc.UndoNames == ["Copilot: add_part", "Copilot: add_part" + PREPARE_SUFFIX]
    assert len(ctx.turn_transactions) == 2

    res = reg.execute(ToolCall("u", "undo", {}), ctx)
    assert '"undone": ["Copilot: add_part","Copilot: add_part (prepare)"]' in res.text and doc.UndoNames == []
    res = reg.execute(ToolCall("r", "undo", {"redo": True}), ctx)
    assert '"redone": ["Copilot: add_part (prepare)","Copilot: add_part"]' in res.text
    assert doc.UndoNames == ["Copilot: add_part", "Copilot: add_part" + PREPARE_SUFFIX]


def test_link_creation_step_is_one_step_when_undo_is_safe():
    doc = FakeDoc()
    ctx = fake_context(doc, split=False)
    with tool_transaction(doc, ctx, "add_part"):
        with ctx.link_creation_step(doc, "add_part"):
            doc.change()
        doc.change()
    assert doc.UndoNames == ["Copilot: add_part"]


def test_link_creation_step_drops_what_was_recorded_while_the_tool_looked():
    """FreeCAD 1.0 records the shape cache it adds to an assembly whose shape is read for the first time.
    A tool that reads one before it creates links (create_drawing with exploded) still takes two steps."""
    doc = FakeDoc()
    ctx = fake_context(doc)
    with tool_transaction(doc, ctx, "create_drawing"):
        doc.change()  # the shape cache
        with ctx.link_creation_step(doc, "create_drawing"):
            doc.change()  # the exploded copy and its links
        doc.change()  # what the links show, and the page
    main = "Copilot: create_drawing"
    assert doc.UndoNames == [main, main + PREPARE_SUFFIX]
    assert ctx.turn_transactions == [("Doc", main + PREPARE_SUFFIX), ("Doc", main)]

    doc = FakeDoc()
    ctx = fake_context(doc, split=False)  # one step holds everything: nothing is dropped
    with tool_transaction(doc, ctx, "create_drawing"):
        doc.change()
        with ctx.link_creation_step(doc, "create_drawing"):
            pass
    assert doc.UndoNames == [main]


class FakeLinked:
    """An object with one link property; setting it changes the document."""

    PropertiesList = ["Label", "LinkedObject"]

    def __init__(self, doc, kind="App::PropertyXLink"):
        self.__dict__.update(doc=doc, kind=kind, LinkedObject="Pin")

    def getTypeIdOfProperty(self, name):
        return self.kind if name == "LinkedObject" else "App::PropertyString"

    def __setattr__(self, name, value):
        self.__dict__[name] = value
        self.doc.change()


def test_link_removal_step_unlinks_in_a_step_of_its_own():
    doc = FakeDoc()
    ctx = fake_context(doc)
    link, plain = FakeLinked(doc), FakeLinked(doc, kind="App::PropertyLink")
    with tool_transaction(doc, ctx, "edit_part"):
        ctx.link_removal_step(doc, "edit_part", [link, plain])
        doc.change()  # the removal
    # only the kind of link that FreeCAD 1.0 cannot remove an object with is emptied
    assert link.LinkedObject is None and plain.LinkedObject == "Pin"
    assert doc.UndoNames == ["Copilot: edit_part", "Copilot: edit_part" + PREPARE_SUFFIX]
    assert ctx.turn_transactions == [("Doc", "Copilot: edit_part" + PREPARE_SUFFIX), ("Doc", "Copilot: edit_part")]

    with tool_transaction(doc, ctx, "delete_objects"):  # nothing is linked: one step
        ctx.link_removal_step(doc, "delete_objects", [link, plain])
        doc.change()
    assert doc.UndoNames[:2] == ["Copilot: delete_objects", "Copilot: edit_part"]

    link.LinkedObject = "Pin"
    with pytest.raises(ToolError):  # a failing tool links the objects again: its prepare step is undone
        with tool_transaction(doc, ctx, "edit_part"):
            ctx.link_removal_step(doc, "edit_part", [link])
            raise ToolError("solver failed")
    assert doc.UndoNames[0] == "Copilot: delete_objects" and doc.RedoNames == ["Copilot: edit_part" + PREPARE_SUFFIX]


def test_link_removal_step_does_nothing_when_redo_is_safe():
    doc = FakeDoc()
    ctx = fake_context(doc, split=False)
    link = FakeLinked(doc)
    with tool_transaction(doc, ctx, "edit_part"):
        ctx.link_removal_step(doc, "edit_part", [link])
        ctx.unlink([link])
        doc.change()
    assert link.LinkedObject == "Pin" and doc.UndoNames == ["Copilot: edit_part"]


def test_registry_has_the_assembly_tools():
    reg = build_registry()
    for name, mutates in (("create_assembly", True), ("add_part", True), ("add_joint", True),
                          ("check_interference", False), ("bill_of_materials", False)):
        tool = reg.get(name)
        assert tool is not None and tool.mutates is mutates and tool.category == "assembly" and not tool.risky
    joint_types = reg.get("add_joint").parameters["properties"]["type"]["enum"]
    assert set(api.JOINT_TYPES) | {"grounded"} == set(joint_types)
