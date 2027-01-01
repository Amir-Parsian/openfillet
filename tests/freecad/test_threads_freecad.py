"""Threads and holes against a real FreeCAD: fine metric, large inch and pipe threads, taper bores, radial holes
into cylinders, modeled (helical) threads and the thread tool."""

import json
import math

import pytest

PI = math.pi
WORKFLOWS = ["PartDesign", "Part"]


def approx(x, rel=1e-3):
    return pytest.approx(x, rel=rel)


def _block(run, workflow, length=60, width=40, height=20):
    """A block; returns (object to drill, name of its top face)."""
    if workflow == "PartDesign":
        obj = run("create_body", label="Block")["created"]["name"]
        sk = run("create_sketch", body=obj, plane="XY",
                 geometry=[{"type": "rectangle", "corner": [0, 0], "width": length, "height": width}])
        run("extrude", profile=sk["created"], length=height)
    else:
        obj = run("create_primitive", kind="box", length=length, width=width, height=height,
                  label="Block")["created"]["name"]
    top = run("get_topology", object=obj, kind="faces", aligned="+z", at="max_z")["elements"][0]["name"]
    return obj, top


def _shaft(run, workflow, radius=10.0, height=60.0):
    """A shaft along +Z from z=0; returns (object, its cylindrical face)."""
    if workflow == "PartDesign":
        obj = run("create_body", label="Shaft")["created"]["name"]
        sk = run("create_sketch", body=obj, plane="XY", geometry=[{"type": "circle", "center": [0, 0], "radius": radius}])
        run("extrude", profile=sk["created"], length=height)
    else:
        obj = run("create_primitive", kind="cylinder", radius=radius, height=height, label="Shaft")["created"]["name"]
    faces = run("get_topology", object=obj, kind="faces", type_filter="Cylinder")["elements"]
    assert len(faces) == 1
    return obj, faces[0]["name"]


def _shape(doc, out):
    return doc.getObject(out["created"]["name"]).Shape


def _intent(doc, name, prop="CopilotHoles"):
    return json.loads(getattr(doc.getObject(name), prop))


def _radial_extent(App, shape, origin, axis, t_range, r_max):
    """(min, max) distance from the axis of the section edges of ``shape`` in a plane through the axis, for points
    between t_range (along the axis from origin) and within r_max of the axis."""
    axis = App.Vector(*axis)
    origin = App.Vector(*origin)
    ref = App.Vector(1, 0, 0) if abs(axis.x) < 0.9 else App.Vector(0, 1, 0)
    normal = axis.cross(ref)
    normal.normalize()
    radii = []
    for wire in shape.slice(normal, normal.dot(origin)):
        for e in wire.Edges:
            for p in e.discretize(200):
                rel = p - origin
                t = rel.dot(axis)
                d = (rel - axis * t).Length
                if t_range[0] <= t <= t_range[1] and d <= r_max:
                    radii.append(d)
    assert radii, "no section points in range"
    return min(radii), max(radii)


# --------------------------------------------------------------------------
# fine metric, large inch, pipe threads
# --------------------------------------------------------------------------


@pytest.mark.parametrize("workflow", WORKFLOWS)
def test_fine_metric_tapped_hole(run, doc, workflow):
    obj, top = _block(run, workflow)
    out = run("hole", object=obj, face=top, positions=[[30, 20, 20]], size="M8x1", kind="tapped", depth=12)
    assert out["drill_diameter"] == 7.0 and out["thread"]["designation"] == "M8x1-6H"
    assert out["callout"] == "M8×1 ↧12"
    assert out["removed_volume"] == approx(PI * 3.5 ** 2 * 12)
    assert out["new_cylindrical_faces"] >= 1
    feat = doc.getObject(out["created"]["name"])
    assert _intent(doc, feat.Name)["size"] == "M8x1"
    if workflow == "PartDesign":
        assert feat.Diameter.Value == approx(7.0)
        if feat.ThreadType == "ISOMetricFineProfile":
            assert feat.ThreadSize.startswith("M8x1") and feat.Threaded
    from openfillet.tools.drawing_geometry import hole_metadata
    from openfillet.tools.fc import FreeCADContext

    meta = hole_metadata(FreeCADContext(gui=False), [feat])
    assert meta and meta[0]["thread"] == "M8×1"


@pytest.mark.parametrize("workflow", WORKFLOWS)
def test_large_inch_tapped_hole(run, doc, workflow):
    obj, top = _block(run, workflow, length=100, width=100, height=60)
    out = run("hole", object=obj, face=top, positions=[[50, 50, 60]], size="1 1/4-7", kind="tapped", depth=1.5,
              units="in")
    d = 1.1094 * 25.4
    assert out["drill"] == "1-7/64" and out["drill_diameter"] == approx(d)
    assert out["thread"]["designation"] == "1 1/4-7 UNC-2B" and out["thread"]["tpi"] == 7
    assert out["removed_volume"] == approx(PI * (d / 2) ** 2 * 1.5 * 25.4)
    out = run("hole", object=out["created"]["name"] if workflow == "Part" else obj,
              face=run("get_topology", object=out["created"]["name"] if workflow == "Part" else obj, kind="faces",
                       aligned="+z", at="max_z")["elements"][0]["name"],
              positions=[[20, 20, 60]], size="2-4.5", kind="tapped", depth=40)
    assert out["thread"]["tpi"] == 4.5 and out["drill_diameter"] == approx(1.7812 * 25.4)


@pytest.mark.parametrize("workflow", WORKFLOWS)
def test_parallel_pipe_thread_port(run, doc, workflow):
    obj, top = _block(run, workflow)
    out = run("hole", object=obj, face=top, positions=[[30, 20, 20]], size="G1/4", depth=12)
    assert out["kind"] == "tapped" and out["drill_diameter"] == 11.8 and out["thread"]["designation"] == "G1/4"
    assert out["removed_volume"] == approx(PI * 5.9 ** 2 * 12)
    assert out["callout"] == "G1/4 ↧12" and not out.get("bore")


@pytest.mark.parametrize("workflow", WORKFLOWS)
@pytest.mark.parametrize("size,depth", [("Rc1/2", 13.2), ("1/4 NPT", 10.2)])
def test_taper_pipe_thread_bore(run, doc, workflow, size, depth):
    obj, top = _block(run, workflow, height=25)
    out = run("hole", object=obj, face=top, positions=[[30, 20, 25]], size=size, depth=depth)
    from openfillet.tools import standards as st

    d0 = st.taper_bore_diameter(size)
    d1 = d0 - depth / 16
    assert out["bore"] == {"diameter_at_face": approx(d0), "diameter_at_depth": approx(d1)}
    assert out["thread"]["taper"] == "1:16"
    R0, R1 = d0 / 2, d1 / 2
    assert out["removed_volume"] == approx(PI * depth / 3 * (R0 * R0 + R0 * R1 + R1 * R1), rel=2e-3)
    assert out["new_taper_faces"] >= 1 and "warnings" not in out
    cones = [f for f in _shape(doc, out).Faces if type(f.Surface).__name__ == "Cone"]
    assert any(abs(math.degrees(abs(f.Surface.SemiAngle)) - math.degrees(math.atan(1 / 32))) < 0.01 for f in cones)


def test_pipe_and_size_errors(run, doc):
    obj, top = _block(run, "Part")
    cases = [
        (dict(size="R1/2", depth=10), "Rc1/2 (taper) or Rp1/2"),
        (dict(size="Rc1/2", through_all=True), "need a depth"),
        (dict(size="G1/4", kind="clearance", depth=5), "no clearance hole"),
        (dict(size="M8x0.5", kind="tapped", depth=5), "fine pitches 0.75, 1 mm"),
    ]
    for args, msg in cases:
        res = run.raw("hole", object=obj, face=top, positions=[[30, 20, 20]], **args)
        assert res.is_error and msg in res.text, res.text


def test_8un_falls_back_to_a_plain_hole_in_a_body_without_it(run, doc):
    obj, top = _block(run, "PartDesign", length=100, width=100, height=60)
    out = run("hole", object=obj, face=top, positions=[[50, 50, 60]], size="1 1/2-8", kind="tapped", depth=30)
    assert out["thread"]["designation"] == "1 1/2-8 UN-2B" and out["drill_diameter"] == approx(1.375 * 25.4)
    assert out["removed_volume"] == approx(PI * (1.375 * 25.4 / 2) ** 2 * 30)


# --------------------------------------------------------------------------
# radial holes into cylinders
# --------------------------------------------------------------------------


def _cross_volume(R, r, depth=None, n=400):
    """Volume of a radial hole of radius r into a shaft of radius R: through (depth None) or blind, depth measured
    from the tangent point."""
    total = 0.0
    h = 2.0 * r / n
    for i in range(n):
        y = -r + (i + 0.5) * h  # around the shaft
        chord = 2.0 * math.sqrt(r * r - y * y)  # along the shaft
        if depth is None:
            inside = 2.0 * math.sqrt(R * R - y * y)
        else:
            inside = depth - (R - math.sqrt(R * R - y * y))
        total += chord * inside * h
    return total


@pytest.mark.parametrize("workflow", WORKFLOWS)
def test_cross_hole_through_a_shaft(run, doc, workflow):
    obj, face = _shaft(run, workflow)
    out = run("hole", object=obj, face=face, radial_positions=[[30, 0]], size="M5", through_all=True)
    assert out["axis"] == [-1, 0, 0] and out["positions"] == [[10, 0, 30]]
    assert out["radial_positions"] == [[30, 0]] and out["cylinder"]["diameter"] == 20
    assert out["removed_volume"] == approx(_cross_volume(10, 2.75), rel=2e-3)
    assert out["new_cylindrical_faces"] >= 1 and "warnings" not in out
    shape = _shape(doc, out)
    assert shape.isValid() and len(shape.Solids) == 1
    intent = _intent(doc, out["created"]["name"])
    assert intent["surface"] == "cylinder" and intent["axis"] == [-1, 0, 0]


@pytest.mark.parametrize("workflow", WORKFLOWS)
def test_blind_radial_holes_in_two_directions(run, doc, workflow):
    obj, face = _shaft(run, workflow)
    out = run("hole", object=obj, face=face, radial_positions=[[15, 90], [45, 90], [30, 180]], kind="plain",
              diameter=4, depth=6)
    assert out["count"] == 3 and out["axes"] == [[0, -1, 0], [1, 0, 0]] and len(out["features"]) == 2
    assert out["positions"] == [[0, 10, 15], [0, 10, 45], [-10, 0, 30]]
    assert out["removed_volume"] == approx(3 * _cross_volume(10, 2, depth=6), rel=2e-3)
    for name in out["features"]:
        intent = _intent(doc, name)
        assert intent["kind"] == "plain" and len(intent["positions"]) in (1, 2)


def test_radial_hole_errors(run, doc):
    obj, face = _shaft(run, "Part")
    top = run("get_topology", object=obj, kind="faces", at="max_z")["elements"][0]["name"]
    for args, msg in [
        (dict(face=face, radial_positions=[[70, 0]], kind="plain", diameter=3, depth=4), "is off the cylinder"),
        (dict(face=face, positions=[[12, 0, 30]], kind="plain", diameter=3, depth=4), "2 mm from the surface"),
        (dict(face=face, radial_positions=[[30, 0]], kind="plain", diameter=25, depth=4), "does not fit across"),
        (dict(face=top, radial_positions=[[30, 0]], kind="plain", diameter=3, depth=4), "radial_positions are for"),
        (dict(face=face, kind="plain", diameter=3, depth=4), "give radial_positions"),
    ]:
        res = run.raw("hole", object=obj, **args)
        assert res.is_error and msg in res.text, res.text
    # the inside of a bore is refused
    tube = run("create_primitive", kind="cylinder", radius=4, height=60, label="Bore")["created"]["name"]
    cut = run("boolean", operation="cut", base=obj, tools=[tube], label="Tube")["created"]["name"]
    inner = [f for f in run("get_topology", object=cut, kind="faces", type_filter="Cylinder")["elements"]
             if f["radius"] == 4][0]["name"]
    res = run.raw("hole", object=cut, face=inner, radial_positions=[[30, 0]], kind="plain", diameter=3, depth=4)
    assert res.is_error and "inside of a bore" in res.text


# --------------------------------------------------------------------------
# modeled threads
# --------------------------------------------------------------------------


@pytest.mark.parametrize("workflow", WORKFLOWS)
def test_modeled_internal_thread(run, doc, App, workflow):
    obj, top = _block(run, workflow)
    out = run("hole", object=obj, face=top, positions=[[30, 20, 20]], size="M6", kind="tapped", depth=14,
              thread_depth=12, model_thread=True, thread_clearance=0.2)
    t = out["thread"]
    assert t["modeled"] and t["major_diameter"] == 6.4 and t["minor_diameter"] == 5.4 and t["clearance"] == 0.2
    shape = _shape(doc, out)
    assert shape.isValid() and len(shape.Solids) == 1
    lo, hi = _radial_extent(App, shape, (30, 20, 20), (0, 0, -1), (2, 10), 4.0)
    assert lo == pytest.approx(2.7, abs=0.01)  # minor: tap drill + clearance
    assert hi == pytest.approx(3.2, abs=0.01)  # major: nominal + clearance
    core = PI * 2.7 ** 2 * 14
    assert core < out["removed_volume"] < core + PI * (3.2 ** 2 - 2.7 ** 2) * 12
    if workflow == "PartDesign":
        assert doc.getObject(out["thread_features"][0]).TypeId == "PartDesign::SubtractiveHelix"
        assert doc.getObject(out["hole_feature"]).TypeId == "PartDesign::Hole"


def test_modeled_through_thread_part(run, doc, App):
    obj, top = _block(run, "Part", height=10)
    out = run("hole", object=obj, face=top, positions=[[15, 20, 10], [45, 20, 10]], size="M4", kind="tapped",
              through_all=True, model_thread=True)
    shape = _shape(doc, out)
    assert shape.isValid() and len(shape.Solids) == 1
    lo, hi = _radial_extent(App, shape, (15, 20, 10), (0, 0, -1), (1, 9), 3.0)
    assert lo == pytest.approx(1.65, abs=0.01) and hi == pytest.approx(2.0, abs=0.01)


# --------------------------------------------------------------------------
# the thread tool
# --------------------------------------------------------------------------


def test_cosmetic_external_thread_is_recorded(run, doc):
    obj, face = _shaft(run, "Part", radius=4, height=30)
    before = doc.getObject(obj).Shape.Volume
    out = run("thread", object=obj, face=face, size="M8", length=15, start_face=run(
        "get_topology", object=obj, kind="faces", at="max_z")["elements"][0]["name"])
    assert out["workflow"] == "cosmetic" and out["kind"] == "external" and out["designation"] == "M8-6g"
    assert out["callout"] == "M8-6g × 15" and out["start"] == [0, 0, 30] and out["axis"] == [0, 0, -1]
    assert doc.getObject(obj).Shape.Volume == approx(before)
    record = _intent(doc, obj, "CopilotThreads")
    assert len(record) == 1 and record[0]["size"] == "M8" and record[0]["end"] == [0, 0, 15]


def test_thread_needs_a_start_on_a_pin_and_a_matching_diameter(run, doc):
    obj, face = _shaft(run, "Part", radius=4, height=30)
    res = run.raw("thread", object=obj, face=face, size="M8", length=10)
    assert res.is_error and "start_face" in res.text
    res = run.raw("thread", object=obj, face=face, size="M10")
    assert res.is_error and "dia 8 cylinder" in res.text and "M8" in res.text
    res = run.raw("thread", object=obj, face=face, size="Rp1/4")
    assert res.is_error and "internal pipe thread" in res.text


@pytest.mark.parametrize("workflow", WORKFLOWS)
def test_modeled_external_thread_on_a_shaft_end(run, doc, App, workflow):
    # a shaft standing on a block: the thread starts at its free (top) end without start_face
    if workflow == "PartDesign":
        obj, top = _block(run, "PartDesign", length=30, width=30, height=10)
        sk = run("create_sketch", body=obj, plane="XY", offset=10,
                 geometry=[{"type": "circle", "center": [15, 15], "radius": 4}])
        run("extrude", profile=sk["created"], length=30)
    else:
        base = run("create_primitive", kind="box", length=30, width=30, height=10, label="Base")["created"]["name"]
        pin = run("create_primitive", kind="cylinder", radius=4, height=30, position=[15, 15, 10],
                  label="Pin")["created"]["name"]
        obj = run("boolean", operation="union", base=base, tools=[pin], label="Stud")["created"]["name"]
    face = [f for f in run("get_topology", object=obj, kind="faces", type_filter="Cylinder")["elements"]
            if f["radius"] == 4][0]["name"]
    out = run("thread", object=obj, face=face, size="M8", length=20, modeled=True, clearance=0.1)
    assert out["workflow"] == workflow and out["start"] == [15, 15, 40] and out["axis"] == [0, 0, -1]
    assert out["major_diameter"] == 7.8 and out["minor_diameter"] == approx(8 - 1.226869 * 1.25 - 0.2)
    shape = _shape(doc, out)
    assert shape.isValid() and len(shape.Solids) == 1 and out["removed_volume"] > 0
    lo, hi = _radial_extent(App, shape, (15, 15, 40), (0, 0, -1), (3, 17), 5.0)
    assert hi == pytest.approx(3.9, abs=0.01) and lo == pytest.approx((8 - 1.226869 * 1.25) / 2 - 0.1, abs=0.01)
    # below the thread the shaft is untouched
    lo2, hi2 = _radial_extent(App, shape, (15, 15, 40), (0, 0, -1), (22, 29), 5.0)
    assert lo2 == pytest.approx(4.0, abs=1e-3)


def test_thread_an_existing_bore(run, doc, App):
    obj, top = _block(run, "Part")
    drilled = run("hole", object=obj, face=top, positions=[[20, 20, 20]], kind="plain", diameter=6.8, through_all=True)
    target = drilled["created"]["name"]
    bore = [f for f in run("get_topology", object=target, kind="faces", type_filter="Cylinder")["elements"]
            if f["radius"] == 3.4][0]["name"]
    out = run("thread", object=target, face=bore, size="M8")
    assert out["kind"] == "tapped" and out["designation"] == "M8-6H" and out["depth"] == "through_all"
    from openfillet.tools.drawing_geometry import hole_metadata
    from openfillet.tools.fc import FreeCADContext

    meta = hole_metadata(FreeCADContext(gui=False), [doc.getObject(target)])
    assert any(m["thread"] == "M8" for m in meta)
    res = run.raw("thread", object=target, face=bore, size="M10")
    assert res.is_error and "bore between" in res.text and "M8" in res.text
    # modeled: the bore is opened to the tap drill and threaded
    out = run("thread", object=target, face=bore, size="M8", modeled=True)
    shape = _shape(doc, out)
    assert shape.isValid() and len(shape.Solids) == 1
    lo, hi = _radial_extent(App, shape, (20, 20, 20), (0, 0, -1), (2, 18), 5.0)
    assert lo == pytest.approx(3.4, abs=0.01) and hi == pytest.approx(4.0, abs=0.01)


# --------------------------------------------------------------------------
# left-hand and multi-start threads
# --------------------------------------------------------------------------


def _pattern_phase(App, shape, origin, r, angle, period, z_range):
    """Complex amplitude, at the spatial frequency 1/``period``, of the material along the segment at radius ``r``
    and ``angle`` (deg, about +Z from +X) parallel to Z through ``origin``: the segment is intersected with the
    solid once, and exp(2 pi i z / period) integrated over the pieces inside."""
    import cmath

    import Part

    ox, oy, oz = origin
    a = math.radians(angle)
    x, y = ox + r * math.cos(a), oy + r * math.sin(a)
    line = Part.makeLine(App.Vector(x, y, oz + z_range[0]), App.Vector(x, y, oz + z_range[1]))
    k = 2j * math.pi / period
    total = 0j
    for e in shape.common(line).Edges:
        z0, z1 = sorted((e.Vertexes[0].Point.z - oz, e.Vertexes[-1].Point.z - oz))
        total += (cmath.exp(k * z1) - cmath.exp(k * z0)) / k
    return total


def _handedness(App, shape, origin, r, pitch, starts, z_range):
    """'right' or 'left': which way the pattern moves along +Z when turning about +Z by a quarter of the
    angle between starts (a right-hand thread advances +pitch/4)."""
    import cmath

    s0 = _pattern_phase(App, shape, origin, r, 0.0, pitch, z_range)
    s1 = _pattern_phase(App, shape, origin, r, 90.0 / starts, pitch, z_range)
    d = cmath.phase(s1 / s0)  # +pi/2: the pattern moved +pitch/4
    assert abs(abs(d) - math.pi / 2) < 0.3, d
    return "right" if d > 0 else "left"


@pytest.mark.parametrize("workflow", WORKFLOWS)
def test_left_hand_modeled_external_thread(run, doc, App, workflow):
    obj, face = _shaft(run, workflow, radius=4, height=30)
    top = run("get_topology", object=obj, kind="faces", at="max_z")["elements"][0]["name"]
    out = run("thread", object=obj, face=face, size="M8", length=20, start_face=top, modeled=True, left_hand=True)
    assert out["designation"] == "M8-6g-LH" and out["callout"] == "M8-6g-LH × 20" and out["left_hand"] is True
    shape = _shape(doc, out)
    assert shape.isValid() and len(shape.Solids) == 1
    assert _handedness(App, shape, (0, 0, 0), 3.75, 1.25, 1, (14, 26)) == "left"


@pytest.mark.parametrize("workflow", WORKFLOWS)
def test_right_hand_is_right(run, doc, App, workflow):
    obj, top = _block(run, workflow)
    out = run("hole", object=obj, face=top, positions=[[30, 20, 20]], size="M8", kind="tapped", depth=15,
              model_thread=True)
    shape = _shape(doc, out)
    # inside the nut thread the material is the ridge between the grooves: same handedness as the cut
    assert _handedness(App, shape, (30, 20, 0), 3.8, 1.25, 1, (8, 18)) == "right"


@pytest.mark.parametrize("workflow", WORKFLOWS)
def test_two_start_left_hand_tapped_hole(run, doc, App, workflow):
    obj, top = _block(run, workflow, height=25)
    out = run("hole", object=obj, face=top, positions=[[30, 20, 25]], size="M10", kind="tapped", depth=20,
              model_thread=True, left_hand=True, starts=2)
    t = out["thread"]
    assert t["designation"] == "M10xPh3P1.5-6H-LH" and t["starts"] == 2 and t["lead"] == 3 and t["left_hand"]
    assert out["callout"] == "M10×Ph3P1.5-LH ↧20"
    shape = _shape(doc, out)
    assert shape.isValid() and len(shape.Solids) == 1
    assert _handedness(App, shape, (30, 20, 0), 4.7, 1.5, 2, (8, 20)) == "left"
    # two starts: the pattern repeats every pitch, not only every lead (a window of whole leads: no leakage)
    by_pitch = abs(_pattern_phase(App, shape, (30, 20, 0), 4.7, 0.0, 1.5, (8, 20)))
    by_lead = abs(_pattern_phase(App, shape, (30, 20, 0), 4.7, 0.0, 3.0, (8, 20)))
    assert by_lead < 0.1 * by_pitch
    intent = _intent(doc, out["hole_feature"] if workflow == "PartDesign" else out["created"]["name"])
    assert intent["thread"]["starts"] == 2 and intent["thread"]["left_hand"] is True
    if workflow == "PartDesign":
        assert len(out["thread_features"]) == 2
        hole = doc.getObject(out["hole_feature"])
        if hasattr(hole, "ThreadDirection"):
            assert hole.ThreadDirection == "Left"


def test_three_start_external_thread_part(run, doc, App):
    obj, face = _shaft(run, "Part", radius=6, height=40)
    top = run("get_topology", object=obj, kind="faces", at="max_z")["elements"][0]["name"]
    out = run("thread", object=obj, face=face, size="M12", length=25, start_face=top, modeled=True, starts=3)
    assert out["designation"] == "M12xPh5.25P1.75-6g" and out["lead"] == 5.25
    shape = _shape(doc, out)
    assert shape.isValid() and len(shape.Solids) == 1
    assert _handedness(App, shape, (0, 0, 0), 5.3, 1.75, 3, (18, 36)) == "right"


def test_thread_option_errors(run, doc):
    obj, face = _shaft(run, "Part", radius=4, height=30)
    top = run("get_topology", object=obj, kind="faces", at="max_z")["elements"][0]["name"]
    res = run.raw("thread", object=obj, face=face, size="M8", start_face=top, starts=5)
    assert res.is_error
    pipe, pface = _shaft(run, "Part", radius=10.4, height=30)
    ptop = run("get_topology", object=pipe, kind="faces", at="max_z")["elements"][0]["name"]
    res = run.raw("thread", object=pipe, face=pface, size="G1/2", start_face=ptop, starts=2)
    assert res.is_error and "metric or Unified only" in res.text
    block, btop = _block(run, "Part")
    res = run.raw("hole", object=block, face=btop, positions=[[30, 20, 20]], size="M5", depth=5, left_hand=True)
    assert res.is_error and "kind='tapped'" in res.text


# --------------------------------------------------------------------------------------------
# lead screw threads, start chamfers and DIN 76 undercuts
# --------------------------------------------------------------------------------------------

@pytest.mark.parametrize("workflow", ["Part", "PartDesign"])
def test_modeled_trapezoidal_lead_screw(run, doc, App, workflow):
    obj, face = _shaft(run, workflow, radius=4.0, height=40.0)
    top = run("get_topology", object=obj, kind="faces", aligned="+z", at="max_z")["elements"][0]["name"]
    out = run("thread", object=obj, face=face, size="Tr8x8(P2)", length=20, modeled=True, start_face=top)
    assert out["designation"] == "Tr8x8(P2)-7e" and out["starts"] == 4 and out["lead"] == 8
    assert out["minor_diameter"] == approx(8 - 2 - 0.5)  # d3 = d - P - 2 ac
    shape = _shape(doc, out)
    assert shape.isValid() and len(shape.Solids) == 1
    lo, hi = _radial_extent(App, shape, out["start"], out["axis"], (3, 17), 5.0)
    assert lo == pytest.approx(2.75, abs=0.01) and hi == pytest.approx(4.0, abs=0.01)


def test_trapezoidal_nut_and_acme_hole(run, doc, App):
    obj, top = _block(run, "Part", height=20)
    out = run("hole", object=obj, face=top, positions=[[20, 20, 20]], size="Tr16x4", through_all=True,
              model_thread=True)
    assert out["thread"]["designation"] == "Tr16x4-7H" and out["drill_diameter"] == 12
    shape = _shape(doc, out)
    lo, hi = _radial_extent(App, shape, (20, 20, 20), (0, 0, -1), (4, 16), 9.0)
    assert lo == pytest.approx(6.0, abs=0.01) and hi == pytest.approx(8.25, abs=0.01)  # D1 / 2 and D4 / 2
    obj2, top2 = _block(run, "Part", height=20)
    acme = run("hole", object=obj2, face=top2, positions=[[45, 20, 20]], size="1/2-10 ACME",
               depth=15)
    assert acme["thread"]["designation"] == "1/2-10 ACME-2G" and acme["drill_diameter"] == approx(10.16)
    assert acme["inch"]["drill_diameter"] == 0.4


@pytest.mark.parametrize("workflow", ["Part", "PartDesign"])
def test_start_chamfer_and_undercut_on_a_stud(run, doc, App, workflow):
    if workflow == "PartDesign":
        obj, _top = _block(run, "PartDesign", length=30, width=30, height=10)
        sk = run("create_sketch", body=obj, plane="XY", offset=10,
                 geometry=[{"type": "circle", "center": [15, 15], "radius": 5}])
        run("extrude", profile=sk["created"], length=25)
    else:
        base = run("create_primitive", kind="box", length=30, width=30, height=10, label="Base")["created"]["name"]
        pin = run("create_primitive", kind="cylinder", radius=5, height=25, position=[15, 15, 10],
                  label="Pin")["created"]["name"]
        obj = run("boolean", operation="union", base=base, tools=[pin], label="Stud")["created"]["name"]
    face = [f for f in run("get_topology", object=obj, kind="faces", type_filter="Cylinder")["elements"]
            if f["radius"] == 5][0]["name"]
    before = doc.getObject(obj).Shape.Volume
    out = run("thread", object=obj, face=face, size="M10", chamfer=True, undercut=True)
    u = out["undercut"]
    assert u["groove_diameter"] == 7.7 and u["width"] == 5.2 and out["usable_length"] == approx(25 - 5.2)
    assert out["chamfer"] == {"angle": 45, "diameter": approx(10 - 1.226869 * 1.5)}
    assert u["end"] == [15, 15, 10] and u["start"] == [15, 15, approx(15.2)]
    shape = _shape(doc, out)
    assert shape.isValid() and len(shape.Solids) == 1
    # the groove: radius 3.85 over its flat bottom, the full shaft again above it
    lo, _hi = _radial_extent(App, shape, (15, 15, 35), (0, 0, -1), (21.5, 24.5), 6.0)
    assert lo == pytest.approx(3.85, abs=0.01)
    lo2, _ = _radial_extent(App, shape, (15, 15, 35), (0, 0, -1), (3, 15), 6.0)
    assert lo2 == pytest.approx(5.0, abs=0.01)
    # removed: the 45 degree chamfer ring and the groove
    rc = (10 - 1.226869 * 1.5) / 2
    h = 5 - rc
    chamfer = PI * h * h * (5 - h / 3) * 1.0  # ring of triangular section h x h about the axis
    groove_flat = PI * (25 - 3.85 ** 2) * (5.2 - 1.15 * math.tan(math.radians(30)))
    groove_flank = PI * 1.15 * 1.15 * math.tan(math.radians(30)) * (5 - 1.15 / 3)
    removed = before - shape.Volume
    assert removed == pytest.approx(chamfer + groove_flat + groove_flank, rel=0.02)
    assert out["relief_removed_volume"] == pytest.approx(removed, rel=1e-3)


def test_countersunk_bore_mouth_and_undercut_errors(run, doc, App):
    obj, top = _block(run, "Part", height=20)
    bore = run("hole", object=obj, face=top, positions=[[20, 20, 20]], kind="plain", diameter=8.5, depth=16)
    cyl = [f for f in run("get_topology", object=bore["created"]["name"], kind="faces",
                          type_filter="Cylinder")["elements"] if f["radius"] == 4.25][0]["name"]
    res = run.raw("thread", object=bore["created"]["name"], face=cyl, size="M10", undercut=True)
    assert res.is_error and "external threads" in res.text
    out = run("thread", object=bore["created"]["name"], face=cyl, size="M10", chamfer=True)
    assert out["chamfer"] == {"angle": 90, "diameter": 10}
    shape = _shape(doc, out)
    # 90 degree countersink at the mouth: out to radius 5 at the face
    assert out["relief_removed_volume"] == pytest.approx(PI / 3 * 0.75 * (25 + 5 * 4.25 + 4.25 ** 2) - PI * 4.25 ** 2 * 0.75,
                                                            rel=0.02)
    assert shape.isValid()


# --------------------------------------------------------------------------------------------
# spotfaces, hole patterns, toleranced holes, fasten in a spotface
# --------------------------------------------------------------------------------------------

def test_lead_screw_nut_in_a_body(run, doc):
    # PartDesign::Hole has no lead screw threads: the nut is bored to D1 and the thread is recorded
    from openfillet.tools import standards

    for size, drill in (("Tr16x4", 12.0), ("1/2-10 ACME", 10.16)):
        obj, top = _block(run, "PartDesign", height=20)
        out = run("hole", object=obj, face=top, positions=[[20, 20, 20]], size=size, through_all=True)
        assert out["drill_diameter"] == approx(drill) and out["kind"] == "tapped"
        rec = _intent(doc, out["created"]["name"])
        assert rec["size"] == size and rec["thread"]["pitch"] == approx(standards.pitch(size))
        assert _shape(doc, out).isValid()


def test_fasten_in_a_deep_spotface(run, doc):
    obj, top = _block(run, "Part", length=60, width=40, height=15)
    out = run("hole", object=obj, face=top, size="M8", head="spotface", head_depth=2.0, through_all=True,
              positions=[[30, 20, 15]])
    fastened = run("fasten", object=out["created"]["name"], screw="hex_head_bolt", washer=True, nut=True)
    assert fastened["holes"][0]["seat_depth"] == approx(2.0)
    assert fastened["interference_check"]["ok"], fastened["interference_check"]


@pytest.mark.parametrize("workflow", ["Part", "PartDesign"])
def test_spotfaced_bolt_circle(run, doc, workflow):
    obj, top = _block(run, workflow, length=100, width=100, height=15)
    before = doc.getObject(obj).Shape.Volume
    out = run("hole", object=obj, face=top, size="M8", head="spotface", through_all=True,
              pattern={"type": "bolt_circle", "center": [50, 50, 15], "diameter": 70, "count": 6})
    assert out["head"]["type"] == "spotface" and out["callout"] == "Ø9 THRU ⌴SF Ø17 ↧0.5"
    assert len(out["positions"]) == 6 and out["positions"][0] == [85, 50, 15]
    assert out["positions"][1] == [approx(67.5), approx(50 + 35 * math.sin(math.pi / 3)), 15]
    shape = _shape(doc, out)
    hole = PI * 4.5 ** 2 * 15 + PI * (8.5 ** 2 - 4.5 ** 2) * 0.5
    assert before - shape.Volume == pytest.approx(6 * hole, rel=1e-3)
    rec = _intent(doc, out["created"]["name"])
    assert rec["head"]["type"] == "spotface"
    # fasten seats a hex bolt with a washer on the spotface floor
    fastened = run("fasten", object=out["created"]["name"] if workflow == "Part" else obj, screw="hex_head_bolt",
                   washer=True, nut=True)
    row = fastened["holes"][0]
    assert row["seat_depth"] == approx(0.5) and "ISO 7089 M8" in [p["designation"] for p in fastened["parts"]]
    assert fastened["interference_check"]["ok"], fastened["interference_check"]


def test_grid_of_reamed_dowel_holes(run, doc):
    obj, top = _block(run, "Part", length=60, width=40, height=20)
    out = run("hole", object=obj, face=top, kind="plain", diameter=6, tolerance="H7", depth=12,
              pattern={"type": "grid", "origin": [10, 10, 20], "count": [3, 2], "spacing": [20, 20]})
    assert out["callout"] == "Ø6 H7 ↧12" and out["tolerance"]["max_diameter"] == 6.012
    assert sorted(map(tuple, out["positions"])) == sorted((x, y, 20) for x in (10, 30, 50) for y in (10, 30))
    res = run.raw("hole", object=out["created"]["name"], face=top, size="M5", through_all=True,
                  positions=[[5, 5, 20]], pattern={"type": "grid", "origin": [0, 0, 20], "count": [1, 1],
                                                   "spacing": 1})
    assert res.is_error and "not both" in res.text
