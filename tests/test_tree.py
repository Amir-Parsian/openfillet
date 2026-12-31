"""The design tree's nesting rules, with stand-in document objects (no FreeCAD needed)."""

from openfillet.scene.tree import MAX_DEPTH, design_tree, linked_objects, tree_icon

_LINKS = ("Group", "Base", "Tool", "Shapes", "Source", "Profile", "Sections", "Spine", "Views", "Template",
          "References2D", "Faces", "BaseFeature", "Originals", "AttachmentSupport", "Links", "OriginFeatures")


class Obj:
    def __init__(self, doc, name, type_id, **props):
        self.Name, self.Label, self.TypeId = name, props.pop("Label", name), type_id
        self.Visibility, self.State, self.InList = props.pop("Visibility", True), props.pop("State", ["Up-to-date"]), []
        for k, v in props.items():
            setattr(self, k, v)
        doc.Objects.append(self)

    def isDerivedFrom(self, type_id):
        return type_id == "Part::Part2DObject" and self.TypeId.startswith("Sketcher::")


class Doc:
    def __init__(self):
        self.Objects = []

    def add(self, name, type_id, **props):
        return Obj(self, name, type_id, **props)

    def link(self):
        """Fill every object's InList from the others' link properties, as FreeCAD does."""
        for o in self.Objects:
            o.InList = []
        for o in self.Objects:
            for prop in _LINKS:
                for target in linked_objects(getattr(o, prop, None)):
                    if o not in target.InList:
                        target.InList.append(o)
        return self


def outline(nodes, depth=0):
    """The tree as indented 'Name' lines, for readable assertions."""
    out = []
    for n in nodes:
        out.append("  " * depth + n["name"])
        out.extend(outline(n.get("children", []), depth + 1))
    return out


def body_doc():
    doc = Doc()
    body = doc.add("Body", "PartDesign::Body", Group=[], BaseFeature=None)
    origin = doc.add("Origin", "App::Origin", Group=[])
    # origin features are left out by type, or (types FreeCAD may add) for being in an Origin
    axes = [doc.add(n, t) for n, t in (("X_Axis", "App::Line"), ("XY_Plane", "App::Plane"), ("Origin001", "App::Point"),
                                        ("Datum", "App::DatumThing"))]
    origin.OriginFeatures = axes
    sketch = doc.add("Sketch", "Sketcher::SketchObject", AttachmentSupport=[(axes[1], "")])
    pad = doc.add("Pad", "PartDesign::Pad", Profile=(sketch, []), Visibility=False)
    sketch2 = doc.add("Sketch001", "Sketcher::SketchObject", Label="Hole sketch", AttachmentSupport=[(pad, "Face6")])
    pocket = doc.add("Pocket", "PartDesign::Pocket", Profile=(sketch2, []), BaseFeature=pad, Visibility=False)
    fillet = doc.add("Fillet", "PartDesign::Fillet", Base=(pocket, ["Edge1", "Edge3"]), BaseFeature=pocket)
    pad2 = doc.add("Pad001", "PartDesign::Pad", Profile=(fillet, ["Face2"]), BaseFeature=fillet)  # from a face
    body.Group = [origin, sketch, pad, sketch2, pocket, fillet, pad2]
    return doc.link()


def test_a_body_holds_its_features_and_each_feature_its_sketch():
    tree = design_tree(body_doc())
    assert outline(tree["objects"]) == [
        "Body",
        "  Pad",
        "    Sketch",
        "  Pocket",
        "    Sketch001",
        "  Fillet",  # its Base is the previous feature, which it does not hold
        "  Pad001",  # made from a face of Fillet: it holds no sketch
    ]
    body = tree["objects"][0]
    assert body["group"] is True and body["icon"] == "body" and body["type"] == "PartDesign::Body"
    pad, pocket = body["children"][0], body["children"][1]
    assert (pad["icon"], pad["visible"], pad["error"]) == ("add", False, False)
    assert pocket["icon"] == "cut" and pocket["children"][0]["label"] == "Hole sketch"
    assert pocket["children"][0]["icon"] == "sketch" and body["children"][2]["icon"] == "dressup"
    assert tree["count"] == 7  # the origin and its planes, axes and point are left out


def test_part_features_hold_the_shapes_they_consume():
    doc = Doc()
    box = doc.add("Box", "Part::Box", Visibility=False)
    cyl = doc.add("Cylinder", "Part::Cylinder", Visibility=False)
    cut = doc.add("Cut", "Part::Cut", Base=box, Tool=cyl, Visibility=False)
    fillet = doc.add("Fillet", "Part::Fillet", Base=cut, State=["Invalid"])
    profile = doc.add("Profile", "Sketcher::SketchObject")
    doc.add("Extrude", "Part::Extrusion", Base=profile)
    s1, s2 = doc.add("S1", "Part::Sphere"), doc.add("S2", "Part::Sphere")
    doc.add("Fusion", "Part::MultiFuse", Shapes=[s1, s2])
    folder = doc.add("Group", "App::DocumentObjectGroup", Group=[])
    folder.Group = [doc.add("Cone", "Part::Cone")]
    doc.add("Params", "Spreadsheet::Sheet")
    doc.add("Scan", "Mesh::Feature")
    doc.add("Shell", "Part::Thickness", Faces=(fillet, ["Face1"]))
    tree = design_tree(doc.link())
    assert outline(tree["objects"]) == [
        "Extrude", "  Profile",
        "Fusion", "  S1", "  S2",
        "Group", "  Cone",
        "Params",
        "Scan",
        "Shell", "  Fillet", "    Cut", "      Box", "      Cylinder",
    ]
    icons = {}

    def collect(nodes):
        for n in nodes:
            icons[n["name"]] = (n["icon"], n["visible"], n["error"])
            collect(n.get("children", []))

    collect(tree["objects"])
    assert icons["Fillet"] == ("dressup", True, True)
    assert icons["Cut"] == ("cut", False, False) and icons["Box"] == ("primitive", False, False)
    assert icons["Extrude"][0] == "add" and icons["Fusion"][0] == "boolean" and icons["Group"][0] == "folder"
    assert icons["Params"][0] == "sheet" and icons["Scan"][0] == "mesh" and icons["Shell"][0] == "dressup"


def test_drawing_pages_hold_views_and_views_their_dimensions():
    doc = Doc()
    body = doc.add("Body", "PartDesign::Body", Group=[], BaseFeature=None)
    page = doc.add("Page", "TechDraw::DrawPage", Views=[])
    template = doc.add("Template", "TechDraw::DrawSVGTemplate")
    group = doc.add("ProjGroup", "TechDraw::DrawProjGroup", Views=[], Source=[body])
    front = doc.add("Front", "TechDraw::DrawProjGroupItem", Source=[body])
    view = doc.add("View", "TechDraw::DrawViewPart", Source=[body])
    d1 = doc.add("Dimension", "TechDraw::DrawViewDimension", References2D=[(front, "Edge0")])
    d2 = doc.add("Dimension001", "TechDraw::DrawViewDimension", References2D=[(view, "Edge1")])
    page.Template, page.Views, group.Views = template, [group, view, d1, d2], [front]
    tree = design_tree(doc.link())
    assert outline(tree["objects"]) == [
        "Body",  # the views' Source is not something they hold
        "Page",
        "  Template",
        "  ProjGroup",
        "    Front",
        "      Dimension",
        "  View",
        "    Dimension001",
    ]


def test_assemblies_links_and_joints():
    class JointObject:  # the Assembly workbench's joint proxy
        pass

    doc = Doc()
    part = doc.add("Housing", "PartDesign::Body", Group=[], BaseFeature=None)
    asm = doc.add("Assembly", "Assembly::AssemblyObject", Group=[])
    link = doc.add("Housing001", "App::Link", LinkedObject=part)
    joints = doc.add("Joints", "Assembly::JointGroup", Group=[])
    joint = doc.add("Fixed", "App::FeaturePython", Proxy=JointObject(), Reference1=(link, ["Face1"]))
    asm.Group, joints.Group = [link, joints], [joint]
    tree = design_tree(doc.link())
    assert outline(tree["objects"]) == ["Housing", "Assembly", "  Housing001", "  Joints", "    Fixed"]
    a = tree["objects"][1]
    assert [a["icon"], a["children"][0]["icon"], a["children"][1]["icon"]] == ["part", "link", "folder"]
    assert a["children"][1]["children"][0]["icon"] == "joint"


def test_assemblies_and_the_copies_that_show_them_are_marked():
    """What the page's Explode, Board and Assemble buttons read: which nodes are assemblies, and which
    copy shows one exploded or on a board (explode_assembly), with the plate under a board."""
    doc = Doc()
    part = doc.add("Housing", "Part::Feature", Shape=object(), Visibility=False)
    link = doc.add("Link", "App::Link", LinkedObject=part)
    asm = doc.add("Assembly", "Assembly::AssemblyObject", Group=[link], Visibility=False)
    shown = doc.add("Exploded_Link", "App::Link", LinkedObject=part, ExplodedPart="Link")
    doc.add("Exploded", "App::Part", Group=[shown], ExplodedFrom="Assembly", Visibility=False)
    laid = doc.add("Board_Link", "App::Link", LinkedObject=part, ExplodedPart="Link")
    doc.add("Board", "App::Part", Group=[laid], ExplodedFrom="Assembly", ExplodedLayout="board")
    doc.add("BoardPlate", "Part::Feature", Shape=object(), BoardFor="Board")
    loose = doc.add("Rack", "App::Part", Group=[doc.add("L2", "App::Link", LinkedObject=part)])  # no workbench
    doc.add("Folder", "App::Part", Group=[doc.add("Box", "Part::Box", Shape=object())])  # a container of solids
    doc.add("Empty", "App::Part", Group=[])
    nodes = {n["name"]: n for n in design_tree(doc.link())["objects"]}
    assert [n for n, x in nodes.items() if x.get("assembly")] == [asm.Name, loose.Name]
    assert (nodes["Exploded"]["shows"], nodes["Exploded"]["layout"], nodes["Exploded"]["visible"]) == (
        "Assembly", "exploded", False)
    assert (nodes["Board"]["shows"], nodes["Board"]["layout"], nodes["Board"]["visible"]) == ("Assembly", "board", True)
    assert nodes["BoardPlate"]["board_for"] == "Board"
    assert [c["name"] for c in nodes["Board"]["children"]] == ["Board_Link"]
    for name in ("Housing", "Folder", "Empty"):
        assert not {"assembly", "shows", "layout", "board_for"} & set(nodes[name]), name


def test_every_object_appears_once_even_in_loops_and_long_chains():
    doc = Doc()
    shared = doc.add("Sketch", "Sketcher::SketchObject")
    doc.add("ExtrudeA", "Part::Extrusion", Base=shared)
    doc.add("ExtrudeB", "Part::Extrusion", Base=shared)  # the first claimer keeps it
    a = doc.add("A", "Part::Feature")
    b = doc.add("B", "Part::Feature", Base=a)
    a.Base = b  # a broken document: a loop
    prev = doc.add("Cut0", "Part::Box")
    for i in range(1, 300):
        prev = doc.add("Cut%d" % i, "Part::Cut", Base=prev, Tool=doc.add("Tool%d" % i, "Part::Cylinder"))
    tree = design_tree(doc.link())
    names = []

    def walk(nodes, depth):
        for n in nodes:
            assert depth < MAX_DEPTH
            names.append(n["name"])
            walk(n.get("children", []), depth + 1)

    walk(tree["objects"], 0)
    assert sorted(names) == sorted(o.Name for o in doc.Objects) and tree["count"] == len(doc.Objects)
    assert outline(tree["objects"])[:3] == ["ExtrudeA", "  Sketch", "ExtrudeB"]
    assert {"A", "B"} <= set(names)


def test_key_follows_what_the_tree_shows():
    doc = Doc()
    box = doc.add("Box", "Part::Box")
    key = design_tree(doc)["key"]
    assert design_tree(doc)["key"] == key
    box.Label = "Lid"
    renamed = design_tree(doc)["key"]
    assert renamed != key
    box.Visibility = False
    assert design_tree(doc)["key"] != renamed
    assert design_tree(None) == {"key": design_tree(Doc())["key"], "count": 0, "objects": []}


def test_linked_objects_reads_every_link_property_shape():
    doc = Doc()
    a, b = doc.add("A", "Part::Box"), doc.add("B", "Part::Box")
    assert linked_objects(None) == [] and linked_objects(a) == [a]
    assert linked_objects((a, ["Edge1"])) == [a] and linked_objects((a, "Face2")) == [a]
    assert linked_objects([a, b]) == [a, b] and linked_objects([(a, ["Face1"]), (b, [])]) == [a, b]
    assert linked_objects("A") == [] and linked_objects(3.5) == [] and linked_objects((1.0, 2.0)) == []
    assert tree_icon(doc.add("Thing", "App::FeaturePython")) == "object"
