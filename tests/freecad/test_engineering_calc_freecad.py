"""key_check cutting keyways into real shafts and hub bores."""

import pytest


def _shape(doc, name):
    import Part

    return Part.getShape(doc.getObject(name))


def _shaft(run, workflow, d=25, length=60):
    if workflow == "PartDesign":
        obj = run("create_body", label="Shaft")["created"]["name"]
        sk = run("create_sketch", body=obj, plane="XY",
                 geometry=[{"type": "circle", "center": [0, 0], "radius": d / 2.0}])
        run("extrude", profile=sk["created"], length=length)
    else:
        obj = run("create_primitive", kind="cylinder", radius=d / 2.0, height=length, label="Shaft")["created"]["name"]
    faces = run("get_topology", object=obj, kind="faces")["elements"]
    side = [f["name"] for f in faces if f.get("type") == "Cylinder"]
    return obj, side[0]


@pytest.mark.parametrize("workflow", ["PartDesign", "Part"])
def test_keyway_in_shaft(run, doc, workflow):
    obj, face = _shaft(run, workflow)
    before = _shape(doc, obj).Volume
    out = run("key_check", torque_nm=60, object=obj, face=face)
    assert out["key"] == "DIN 6885 A 8x7x38"  # 25 mm read from the face
    kw = out["keyway"]
    assert kw["workflow"] == workflow and kw["in"] == "shaft" and kw["depth"] == 4.0
    # form A slot 8 wide, 38 long, 4 deep at the surface (less the circular segment it misses)
    flat = 8 * 30 * 4 + 3.14159265 * 16 * 4
    shape = doc.getObject(kw["created"]["name"]).Shape
    assert shape.isValid()
    removed = before - shape.Volume
    assert removed == pytest.approx(kw["removed_volume"], abs=1e-3)
    assert flat * 0.9 < removed < flat * 1.05
    bb = shape.BoundBox
    assert bb.XMax == pytest.approx(12.5, abs=1e-3)  # angle 0 is +X: the groove is on +X, z centred
    import FreeCAD as App

    hits = [p for p in ([12.0, 0, 30], [12.0, 0, 9], [12.0, 0, 51], [-12.0, 0, 30])
            if shape.isInside(App.Vector(*p), 1e-6, True)]
    assert hits == [[12.0, 0, 9], [12.0, 0, 51], [-12.0, 0, 30]]  # material outside the keyway only


def test_keyway_angle_offset_and_hub(run, doc):
    import FreeCAD as App

    obj, face = _shaft(run, "Part")
    out = run("key_check", torque_nm=30, length=20, object=obj, face=face, offset=5, angle=90, form="B")
    shape = doc.getObject(out["keyway"]["created"]["name"]).Shape
    assert not shape.isInside(App.Vector(0, 12, 6), 1e-6, True)  # in the groove, on +Y
    assert shape.isInside(App.Vector(0, 12, 26), 1e-6, True)  # past its 25 mm end
    assert shape.isInside(App.Vector(12, 0, 10), 1e-6, True)
    # hub: a 50 mm disc with a 25 mm bore, keyway t2 = 3.3 deep running the whole bore
    hub = run("create_primitive", kind="cylinder", radius=25, height=30, label="Hub")["created"]["name"]
    hole = run("create_primitive", kind="cylinder", radius=12.5, height=30, label="Bore")["created"]["name"]
    hubcut = run("boolean", operation="cut", base=hub, tools=[hole], label="HubCut")["created"]["name"]
    faces = run("get_topology", object=hubcut, kind="faces")["elements"]
    bore = [f["name"] for f in faces if f.get("type") == "Cylinder" and abs(f.get("radius", 0) - 12.5) < 1e-6]
    assert bore, faces
    out = run("key_check", torque_nm=60, object=hubcut, face=bore[0])
    kw = out["keyway"]
    assert kw["in"] == "hub bore" and kw["depth"] == 3.3 and kw["length"] == 30
    shape = doc.getObject(kw["created"]["name"]).Shape
    assert shape.isValid()
    assert not shape.isInside(App.Vector(14, 0, 15), 1e-6, True)  # groove at +X, 12.5 + 3.3
    assert shape.isInside(App.Vector(16.5, 0, 15), 1e-6, True)
    assert kw["removed_volume"] == pytest.approx(8 * 30 * 3.3, rel=0.08)


def test_keyway_errors(run, doc):
    obj, face = _shaft(run, "Part")
    top = run("get_topology", object=obj, kind="faces", aligned="+z", at="max_z")["elements"][0]["name"]
    for args, msg in (({"face": top}, "not cylindrical"), ({"face": face, "length": 80}, "longer than"),
                      ({"face": face, "length": 40, "offset": 30}, "runs off")):
        res = run.raw("key_check", torque_nm=60, object=obj, **args)
        assert res.is_error and msg in res.text, res.text
