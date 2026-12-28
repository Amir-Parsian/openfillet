"""Helical and internal gears, timing pulleys, sprockets, collars, retaining rings and spline shafts with real
FreeCAD geometry."""

import math

import pytest

PI = math.pi


def approx(x, rel=1e-3, abs=None):
    return pytest.approx(x, rel=rel, abs=abs)


def _obj(doc, out):
    return doc.getObject(out["created"]["name"])


def _size(obj):
    bb = obj.Shape.optimalBoundingBox()
    return [bb.XLength, bb.YLength, bb.ZLength]


def _overlap(a, b):
    return a.Shape.common(b.Shape).Volume


def test_helical_pair_meshes(run, doc):
    import FreeCAD

    g1 = _obj(doc, run("add_standard_part", type="helical_gear", module=2, teeth=20, helix_angle=15, face_width=12,
                       bore=8, label="Pinion"))
    assert g1.Shape.isValid() and len(g1.Shape.Solids) == 1
    mt = 2 / math.cos(math.radians(15))
    size = _size(g1)
    assert size[0] == approx(20 * mt + 4, rel=3e-3) and size[2] == approx(12)
    # the teeth twist: a tooth tip on the bottom face sits at angle 0, on the top face it has turned
    twist = math.degrees(2 * 12 * math.tan(math.radians(15)) / (20 * mt))
    tip = 20 * mt / 2 + 2 - 0.05
    top = FreeCAD.Vector(tip * math.cos(math.radians(twist)), tip * math.sin(math.radians(twist)), 12 - 0.01)
    assert g1.Shape.isInside(FreeCAD.Vector(tip, 0, 0.01), 1e-6, True)
    assert g1.Shape.isInside(top, 1e-6, True)
    assert not g1.Shape.isInside(FreeCAD.Vector(tip, 0, 12 - 0.01), 1e-6, True)
    out = run("add_standard_part", type="helical_gear", module=2, teeth=31, helix_angle=15, hand="left",
              face_width=12, mesh_with="Pinion", mesh_angle=40)
    assert out["mesh"]["center_distance"] == approx(mt * 51 / 2)
    g2 = _obj(doc, out)
    assert run("check_interference", objects=[g1.Name, g2.Name])["interferences"] == 0
    turned = g2.Shape.copy()
    turned.rotate(g2.Placement.Base, FreeCAD.Vector(0, 0, 1), 180.0 / 31)
    assert g1.Shape.common(turned).Volume > 1.0
    res = run.raw("add_standard_part", type="helical_gear", module=2, teeth=31, helix_angle=15, mesh_with="Pinion")
    assert res.is_error and "opposite hands" in res.text


def test_pinion_inside_internal_gear(run, doc):
    import FreeCAD

    ring = _obj(doc, run("add_standard_part", type="internal_gear", module=1, teeth=60, face_width=8, label="Ring"))
    assert ring.Shape.isValid() and _size(ring)[0] == approx(68.5)
    assert not ring.Shape.isInside(FreeCAD.Vector(30.5, 0, 4), 1e-6, True)  # a tooth space on +X
    assert ring.Shape.isInside(FreeCAD.Vector(30.5 * math.cos(PI / 60), 30.5 * math.sin(PI / 60), 4), 1e-6, True)
    out = run("add_standard_part", type="spur_gear", module=1, teeth=20, face_width=8, mesh_with="Ring", mesh_angle=25)
    assert out["mesh"]["center_distance"] == approx(20)
    pinion = _obj(doc, out)
    c = pinion.Placement.Base
    assert (c.x, c.y) == (approx(20 * math.cos(math.radians(25))), approx(20 * math.sin(math.radians(25))))
    assert run("check_interference", objects=[ring.Name, pinion.Name])["interferences"] == 0
    turned = pinion.Shape.copy()
    turned.rotate(c, FreeCAD.Vector(0, 0, 1), 9.0)  # half a pinion pitch
    assert ring.Shape.common(turned).Volume > 0.5
    # and a ring placed around an existing pinion
    p2 = _obj(doc, run("add_standard_part", type="spur_gear", module=1, teeth=18, face_width=8,
                       position=[200, 0, 0], label="Sun"))
    r2 = _obj(doc, run("add_standard_part", type="internal_gear", module=1, teeth=48, face_width=8, mesh_with="Sun",
                       mesh_angle=-60))
    assert run("check_interference", objects=[p2.Name, r2.Name])["interferences"] == 0
    assert r2.Placement.Base.distanceToPoint(FreeCAD.Vector(200, 0, 0)) == approx(15)


def test_timing_pulley_and_sprocket(run, doc):
    import FreeCAD

    out = run("add_standard_part", type="timing_pulley", profile="GT2", teeth=20, bore=5, hub_diameter=16,
              hub_length=7, set_screw="M3")
    pulley = _obj(doc, out)
    assert pulley.Shape.isValid() and out["part"]["outer_diameter"] == approx(12.224)
    size = _size(pulley)
    assert size[0] == approx(16) and size[2] == approx(7 + 2 + 7)
    # a groove at angle 0 on the toothed band, a tooth half a pitch away
    z = 1 + 3.5
    assert not pulley.Shape.isInside(FreeCAD.Vector(6.0, 0, z), 1e-6, True)
    assert pulley.Shape.isInside(FreeCAD.Vector(6.0 * math.cos(PI / 20), 6.0 * math.sin(PI / 20), z), 1e-6, True)
    # the set screw hole on +X through the hub
    assert not pulley.Shape.isInside(FreeCAD.Vector(6.5, 0, 9 + 3.5), 1e-6, True)
    assert pulley.Shape.isInside(FreeCAD.Vector(0, 6.5, 9 + 3.5), 1e-6, True)

    out = run("add_standard_part", type="sprocket", size="08B", teeth=17, bore=12, position=[100, 0, 0])
    sp = _obj(doc, out)
    part = out["part"]
    assert sp.Shape.isValid() and _size(sp)[2] == approx(0.93 * 7.75)
    assert _size(sp)[0] == approx(part["tip_diameter"], rel=0.01)
    R = part["pitch_diameter"] / 2
    # a roller of the chain on the pitch circle sits in a tooth gap
    for k in range(3):
        a = 2 * PI * k / 17
        roller = FreeCAD.Vector(100 + R * math.cos(a), R * math.sin(a), 2)
        assert not sp.Shape.isInside(roller, 1e-6, True)
        rollers = __import__("Part").makeCylinder(8.51 / 2 - 0.05, 3, roller - FreeCAD.Vector(0, 0, 1))
        assert sp.Shape.common(rollers).Volume < 0.05
    assert sp.Shape.isInside(FreeCAD.Vector(100 + R * math.cos(PI / 17), R * math.sin(PI / 17), 2), 1e-6, True)


def test_collar_rings_and_spline(run, doc):
    import FreeCAD

    collar = _obj(doc, run("add_standard_part", type="shaft_collar", size="20"))
    assert collar.Shape.isValid() and _size(collar) == [approx(32), approx(32), approx(14)]
    assert collar.Label == "DIN 705 A 20x32x14"
    assert not collar.Shape.isInside(FreeCAD.Vector(13, 0, 7), 1e-6, True)  # M6 set screw hole on +X
    ring = _obj(doc, run("add_standard_part", type="external_retaining_ring", size="20", position=[50, 0, 0]))
    assert ring.Shape.isValid() and _size(ring)[2] == approx(1.2)
    assert not ring.Shape.isInside(FreeCAD.Vector(50 - 10.5, 0, 0.6), 1e-6, True)  # the opening on -X
    assert ring.Shape.isInside(FreeCAD.Vector(50 + 10.5, 0, 0.6), 1e-6, True)
    spline = _obj(doc, run("add_standard_part", type="spline_shaft", size="6x23x26", length=40, position=[0, 60, 0]))
    shape = spline.Shape
    assert shape.isValid() and _size(spline)[2] == approx(40)
    area = PI * 11.5 ** 2 + 6 * 6 * 1.5  # core plus six splines (about 1.5 mm high)
    assert shape.Volume / 40 == approx(area, rel=0.03)
    assert shape.isInside(FreeCAD.Vector(12.5, 60, 20), 1e-6, True)  # a spline on +X
    assert not shape.isInside(FreeCAD.Vector(12.5 * math.cos(PI / 6), 60 + 12.5 * math.sin(PI / 6), 20), 1e-6, True)
