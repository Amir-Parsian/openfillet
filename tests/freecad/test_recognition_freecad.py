"""Feature recognition on solids without history (``recognize_features``, ``record_recognized_holes``): parts
built with the copilot's tools are written to STEP and read back as plain solids, and the features found
must be the ones that were made."""

import math

import pytest


def roundtrip(doc, tmp_path, name):
    """``name``'s shape written to STEP and read back as a plain Part::Feature."""
    import Part

    path = str(tmp_path / (name + ".step"))
    doc.getObject(name).Shape.exportStep(path)
    obj = doc.addObject("Part::Feature", name + "_step")
    obj.Shape = Part.read(path)
    doc.recompute()
    return obj.Name


def top_face(run, obj, z):
    """The upward flat face of ``obj`` at height z with the largest area."""
    shape = run.ctx.shape_of(run.ctx.get_shape_obj(obj))
    faces = [(f.Area, i) for i, f in enumerate(shape.Faces) if type(f.Surface).__name__ == "Plane"
             and f.normalAt(0, 0).z > 1 - 1e-9 and abs(f.Vertexes[0].Point.z - z) < 1e-9]
    return "Face%d" % (max(faces)[1] + 1)


def refused(run, name, **args):
    res = run.raw(name, **args)
    assert res.is_error, res.text
    return res.text


def by_standard(res):
    return {h.get("standard") or "%g mm" % h["diameter"]: h for h in res["holes"]}


@pytest.fixture
def plate(App, doc, run):
    """120 x 80 x 15 plate: four counterbored M6, six tapped M8 on a PCD, a countersunk M5, a 4 mm blind hole
    with a drill point, rounded corners, a chamfer, a pocket with corner radii, a through slot, a through
    rectangular cut-out and a round boss."""
    import Part

    s = Part.makeBox(120, 80, 15)
    s = s.fuse(Part.makeCylinder(8, 10, App.Vector(100, 60, 15))).removeSplitter()
    pocket = Part.makeBox(30, 20, 6, App.Vector(10, 50, 9))
    pocket = pocket.makeFillet(3, [e for e in pocket.Edges if abs(e.Length - 6) < 1e-6])
    s = s.cut(pocket)
    slot = Part.makeCylinder(4, 15, App.Vector(60, 10, 0)).fuse(
        [Part.makeCylinder(4, 15, App.Vector(80, 10, 0)), Part.makeBox(20, 8, 15, App.Vector(60, 6, 0))]).removeSplitter()
    s = s.cut(slot).cut(Part.makeBox(14, 10, 15, App.Vector(95, 20, 0)))
    s = s.makeFillet(5, [e for e in s.Edges if abs(e.Length - 15) < 1e-6 and e.Vertexes[0].Point.x in (0, 120)
                         and e.Vertexes[0].Point.y in (0, 80)])
    s = s.makeChamfer(1, [e for e in s.Edges if type(e.Curve).__name__ == "Line" and e.Length > 50
                          and max(abs(v.Point.z) for v in e.Vertexes) < 1e-9 and max(abs(v.Point.y) for v in e.Vertexes) < 1e-9])
    o = doc.addObject("Part::Feature", "Plate")
    o.Shape = s
    doc.recompute()
    cur = run("hole", object="Plate", face=top_face(run, "Plate", 15), size="M6", head="counterbore", through_all=True,
              positions=[[15, 15, 15], [45, 15, 15], [15, 35, 15], [45, 35, 15]])["created"]["name"]
    pcd = [[70 + 12 * math.cos(k * math.pi / 3), 45 + 12 * math.sin(k * math.pi / 3), 15] for k in range(6)]
    cur = run("hole", object=cur, face=top_face(run, cur, 15), size="M8", kind="tapped", depth=12,
              positions=pcd)["created"]["name"]
    cur = run("hole", object=cur, face=top_face(run, cur, 15), size="M5", head="countersink", through_all=True,
              positions=[[110, 10, 15]])["created"]["name"]
    cur = run("hole", object=cur, face=top_face(run, cur, 15), kind="plain", diameter=4, depth=8,
              drill_point="angled", positions=[[55, 70, 15]])["created"]["name"]
    return cur


def test_holes_of_a_step_part_with_sizes_and_patterns(App, doc, run, tmp_path, plate):
    obj = roundtrip(doc, tmp_path, plate)
    res = run("recognize_features", object=obj, min_wall=4)
    holes = by_standard(res)
    assert sorted(holes) == ["4 mm", "M5 clearance (normal)", "M6 clearance (normal)", "M8 tap drill"]
    cb = holes["M6 clearance (normal)"]
    assert cb["count"] == 4 and cb["type"] == "counterbored" and cb["through"] and cb["kind"] == "clearance"
    assert cb["head"] == {"type": "counterbore", "diameter": 11.0, "depth": 6.4, "standard": "ISO 4762"}
    assert cb["pattern"]["type"] == "grid" and sorted(cb["pattern"]["pitch"]) == [20, 30]
    assert cb["axis"] == [0, 0, -1]
    assert sorted(map(tuple, cb["positions"])) == [(15, 15, 15), (15, 35, 15), (45, 15, 15), (45, 35, 15)]
    tap = holes["M8 tap drill"]
    assert tap["count"] == 6 and tap["diameter"] == 6.8 and not tap["through"] and tap["depth"] == 12
    assert tap["kind"] == "tapped" and tap["pattern"]["type"] == "circular" and tap["pattern"]["pcd"] == 24
    assert tap["pattern"]["center"] == [70, 45, 15] and tap["pattern"]["angle_step"] == 60
    cs = holes["M5 clearance (normal)"]
    assert cs["type"] == "countersunk" and cs["head"]["angle"] == 90 and cs["head"]["standard"] == "ISO 10642"
    plain = holes["4 mm"]
    assert plain["depth"] == 8 and plain["drill_point"] == 118 and plain["kind"] == "plain" and "standard" not in plain
    # the other features
    fillets = {(f["radius"], f["kind"]): f for f in res["fillets"]}
    assert fillets[(5, "outside")]["count"] == 4 and fillets[(3, "inside")]["count"] == 4
    assert res["chamfers"][0]["size"] == 1 and res["chamfers"][0]["angle"] == 45
    (pocket,) = res["pockets"]
    assert pocket["kind"] == "pocket" and not pocket["open"] and pocket["depth"] == 6
    assert pocket["size"] == [30, 20] and pocket["corner_radii"] == [3]
    cut = {c["kind"]: c for c in res["cutouts"]}
    assert cut["slot"]["width"] == 8 and cut["slot"]["length"] == 28 and cut["slot"]["depth"] == 15
    assert cut["rectangular"]["size"] == [14, 10]
    (boss,) = res["bosses"]
    assert boss["kind"] == "cylindrical" and boss["diameter"] == 16 and boss["height"] == 10
    # 3 mm of material under the tapped holes is thinner than 4 mm
    assert res["thin_walls"] and {w["thickness"] for w in res["thin_walls"]} == {3}
    assert res["summary"][0].startswith("6 x M8 tap drill, 12 deep, evenly on a 24 PCD")


def test_recorded_holes_work_with_fasten_and_drawings(App, doc, run, tmp_path, plate):
    obj = roundtrip(doc, tmp_path, plate)
    assert "no holes made by the hole tool" in refused(run, "fasten", object=obj)
    out = run("record_recognized_holes", object=obj)
    kinds = {r["size"]: r for r in out["recorded"]}
    assert kinds["M8"]["kind"] == "tapped" and kinds["M8"]["count"] == 6
    assert kinds["M6"]["kind"] == "clearance" and kinds["custom"]["kind"] == "plain"
    # geometry unchanged
    assert doc.getObject(obj).Shape.Volume == pytest.approx(doc.getObject(plate).Shape.Volume, rel=1e-9)
    refs, start = {}, 1  # fasten numbers the recorded holes in order, across the groups
    for row in out["recorded"]:
        refs[row["size"]] = ["%s:%d" % (obj, i) for i in range(start, start + row["count"])]
        start += row["count"]
    screws = run("fasten", object=obj, holes=refs["M6"])
    assert screws["fastened"] == 4 and all(h["screw"].startswith("ISO 4762 M6x") for h in screws["holes"])
    tapped = run("fasten", object=obj, holes=refs["M8"], grip=4)
    assert tapped["fastened"] == 6 and all(" M8x" in h["screw"] for h in tapped["holes"])
    # recording again replaces the records; only some groups
    again = run("record_recognized_holes", object=obj, holes=["H1"], tapped=False)
    assert [r["kind"] for r in again["recorded"]] == ["plain"]
    assert "no hole group H9" in refused(run, "record_recognized_holes", object=obj, holes=["H9"])
    # a part drilled with the hole tool has its records already
    assert "already has hole records" in refused(run, "record_recognized_holes", object=plate)


def test_drawing_callouts_for_recognised_tapped_holes(App, doc, run, tmp_path):
    box = run("create_primitive", kind="box", length=60, width=40, height=20, label="Block")["created"]["name"]
    cur = run("hole", object=box, face=top_face(run, box, 20), positions=[[20, 20, 20], [40, 20, 20]], size="M5",
              kind="tapped", depth=10)["created"]["name"]
    obj = roundtrip(doc, tmp_path, cur)
    for o in doc.Objects:
        if o.Name != obj:
            o.Visibility = False
    run("record_recognized_holes", object=obj)
    run("create_drawing", objects=[obj], views=["front", "top"])
    dims = run("add_dimensions")
    assert [g["callout"] for g in dims["hole_groups"]] == ["2× M5 ↧10"]


def test_inch_holes_cross_holes_bores_and_chamfered_entries(App, doc, run, tmp_path):
    import Part

    box = run("create_primitive", kind="box", length=60, width=40, height=20, label="Inch")["created"]["name"]
    cur = run("hole", object=box, face=top_face(run, box, 20), size="1/4-20 UNC", kind="tapped", depth=15,
              positions=[[10, 10, 20], [30, 10, 20], [50, 10, 20]])["created"]["name"]
    cur = run("hole", object=cur, face=top_face(run, cur, 20), size="#10-32", fit="close", through_all=True,
              positions=[[15, 30, 20], [45, 30, 20]])["created"]["name"]
    s = doc.getObject(cur).Shape.cut(Part.makeCylinder(3, 20, App.Vector(30, 28, 0))).cut(
        Part.makeCone(3, 4, 1, App.Vector(30, 28, 19)))
    o = doc.addObject("Part::Feature", "Chamfered")
    o.Shape = s
    doc.recompute()
    res = run("recognize_features", object=roundtrip(doc, tmp_path, "Chamfered"))
    holes = by_standard(res)
    unc = holes["1/4-20 UNC tap drill"]
    assert unc["count"] == 3 and unc["depth"] == 15 and unc["pattern"] == {
        "type": "linear", "count": 3, "pitch": 20, "direction": [1, 0, 0], "start": [10, 10, 20]}
    assert holes["#10 clearance (close)"]["count"] == 2 and holes["#10 clearance (close)"]["pattern"]["spacing"] == 30
    chamfered = holes["M5 tap drill"] if "M5 tap drill" in holes else holes["6 mm"]
    assert chamfered["entry_chamfer"] == {"size": 1, "angle": 90} and chamfered["type"] == "simple"
    # a tube with a radial hole: the bore and the cross hole
    tube = doc.addObject("Part::Feature", "Tube")
    tube.Shape = Part.makeCylinder(10, 60).cut(Part.makeCylinder(4, 60))
    doc.recompute()
    outside = [i + 1 for i, f in enumerate(tube.Shape.Faces)
               if type(f.Surface).__name__ == "Cylinder" and abs(f.Surface.Radius - 10) < 1e-9][0]
    cur = run("hole", object="Tube", face="Face%d" % outside, size="M5", depth=4,
              radial_positions=[[30, 0]])["created"]["name"]
    res = run("recognize_features", object=roundtrip(doc, tmp_path, cur))
    holes = by_standard(res)
    assert holes["8 mm"]["through"] and holes["8 mm"]["axis"] in ([0, 0, -1], [0, 0, 1])
    radial = holes["M5 clearance (normal)"]
    assert radial["depth"] == 4 and radial["axis"] == [-1, 0, 0] and radial["positions"] == [[10, 0, 30]]


def test_partdesign_body_and_refusals(App, doc, run, tmp_path):
    import Part

    body = run("create_body", label="Plate")["created"]["name"]
    sk = run("create_sketch", body=body, plane="XY",
             geometry=[{"type": "rectangle", "corner": [0, 0], "width": 50, "height": 50}])
    run("extrude", profile=sk["created"], length=10)
    run("hole", object=body, face=top_face(run, body, 10), size="M4", head="countersink", through_all=True,
        positions=[[10, 10, 10], [40, 10, 10], [40, 40, 10], [10, 40, 10]])
    run("hole", object=body, face=top_face(run, body, 10), size="M10", kind="tapped", depth=6, drill_point="angled",
        positions=[[25, 25, 10]])
    res = run("recognize_features", object=body)  # works on the Body itself too
    holes = by_standard(res)
    assert holes["M4 clearance (normal)"]["count"] == 4 and holes["M4 clearance (normal)"]["type"] == "countersunk"
    assert holes["M4 clearance (normal)"]["pattern"]["type"] == "grid"
    m10 = holes["M10 tap drill"]
    assert m10["depth"] == 6 and m10["drill_point"] == 118
    assert holes["M4 clearance (normal)"]["pattern"]["pcd"] == pytest.approx(30 * math.sqrt(2), abs=1e-3)
    two = doc.addObject("Part::Feature", "Two")
    two.Shape = Part.makeCompound([Part.makeBox(1, 1, 1), Part.makeBox(1, 1, 1, App.Vector(5, 0, 0))])
    doc.recompute()
    assert "2 solids" in refused(run, "recognize_features", object="Two")
    plain = doc.addObject("Part::Feature", "Plain")
    plain.Shape = Part.makeBox(10, 10, 10)
    doc.recompute()
    res = run("recognize_features", object="Plain")
    assert res["holes"] == [] and "pockets" not in res and "fillets" not in res
    assert "no holes to record" in refused(run, "record_recognized_holes", object="Plain")
