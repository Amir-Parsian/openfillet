"""import_assembly's matching of identical bodies, exploded drawings and fastening in assemblies,
without FreeCAD."""

import math
import random
from types import SimpleNamespace

import pytest

from openfillet.agent.toolsets import GROUPS
from openfillet.tools import ToolError, build_registry
from openfillet.tools import body_match as bm
from openfillet.tools.drawing_tools import exploded_rows


def inertia(pts):
    """Centre and inertia tensor of unit point masses: enough for the matcher, which only needs the
    same numbers for the same geometry."""
    c = [sum(p[k] for p in pts) / len(pts) for k in range(3)]
    m = [[0.0] * 3 for _ in range(3)]
    for p in pts:
        d = [p[k] - c[k] for k in range(3)]
        r2 = sum(x * x for x in d)
        for i in range(3):
            for j in range(3):
                m[i][j] += (r2 if i == j else 0.0) - d[i] * d[j]
    return c, m


def body(pts, volume=10.0, area=20.0):
    c, m = inertia(pts)
    return bm.Body(volume, area, c, m, pts)


def rotation(axis, deg):
    x, y, z = bm.unit(axis)
    a = math.radians(deg)
    c, s, t = math.cos(a), math.sin(a), 1 - math.cos(a)
    return ((c + x * x * t, x * y * t - z * s, x * z * t + y * s),
            (y * x * t + z * s, c + y * y * t, y * z * t - x * s),
            (z * x * t - y * s, z * y * t + x * s, c + z * z * t))


def moved(pts, rot, shift):
    return [bm.add(bm.mat_vec(rot, p), shift) for p in pts]


HEX_BOLT = ([(5 * math.cos(k * math.pi / 3), 5 * math.sin(k * math.pi / 3), z) for k in range(6) for z in (0.0, 4.0)]
            + [(2.5, 0.0, -20.0), (2.5, 0.0, 0.0)])
BOX = [(x, y, z) for x in (0.0, 10.0) for y in (0.0, 4.0) for z in (0.0, 2.0)]
random.seed(7)
LUMP = [(random.uniform(-5, 5), random.uniform(-3, 3), random.uniform(-1, 1)) for _ in range(9)]


def test_import_assembly_is_registered_and_grouped():
    reg = build_registry(())
    names = {s.name for s in reg.specs(gui_available=False)}
    assert "import_assembly" in names and "import_assembly" in GROUPS["assemblies"][1]
    props = next(s for s in reg.specs(gui_available=False) if s.name == "create_drawing").parameters["properties"]
    assert "exploded" in props and "trails" in props


def test_eigen_decomposition_of_a_symmetric_matrix():
    rot = rotation((1, 2, 3), 40)
    diag = ((1.0, 0, 0), (0, 2.0, 0), (0, 0, 5.0))
    m = bm.mat_mul(bm.mat_mul(rot, diag), bm.transpose(rot))
    values, vectors = bm.eigen_symmetric(m)
    assert values == pytest.approx([1.0, 2.0, 5.0])
    for v, lam in zip(vectors, values):
        assert bm.mat_vec(m, v) == pytest.approx(bm.scale(v, lam), abs=1e-9)


@pytest.mark.parametrize("pts", [HEX_BOLT, BOX, LUMP], ids=["hex bolt", "box", "lump"])
def test_a_turned_copy_is_found_with_its_motion(pts):
    rot, shift = rotation((1, -2, 0.5), 73), (12.0, -3.0, 40.0)
    a, b = body(pts), body(moved(pts, rot, shift))
    found = bm.find_motion(a, b)
    assert found is not None
    for p in pts:  # the motion found puts each vertex where it is in b (for symmetric parts, maybe
        q = bm.add(bm.mat_vec(found[0], p), found[1])  # another one: only the set has to match)
        assert any(bm.norm(bm.sub(q, v)) < 1e-6 for v in b.vertices)


def test_a_mirror_image_or_another_shape_is_not_the_same_part():
    assert bm.find_motion(body(LUMP), body([(-x, y, z) for x, y, z in LUMP])) is None
    assert bm.find_motion(body(BOX), body(BOX, volume=11.0)) is None
    assert bm.find_motion(body(BOX), body(moved(BOX[:-1] + [(10.0, 4.0, 2.5)], bm.IDENTITY, (0, 0, 0)))) is None


def test_hints_are_tried_first_and_checked():
    rot, shift = rotation((0, 0, 1), 30), (5.0, 0.0, 0.0)
    a, b = body(LUMP), body(moved(LUMP, rot, shift))
    found = bm.find_motion(a, b, [(rot, shift)])
    assert found == (rot, shift)
    wrong = (rotation((0, 0, 1), 31), shift)
    assert bm.find_motion(a, b, [wrong]) is not None  # a wrong hint is not taken, the motion is found anyway


def test_group_bodies_keeps_file_order_and_motions():
    rot = rotation((1, 0, 0), 90)
    bodies = [body(BOX), body(HEX_BOLT), body(moved(HEX_BOLT, rot, (0, 50, 0))), body(moved(BOX, bm.IDENTITY, (30, 0, 0))),
              body(LUMP)]
    groups = bm.group_bodies(bodies)
    assert [[m[0] for m in g] for g in groups] == [[0, 3], [1, 2], [4]]
    assert groups[0][1][2] == pytest.approx((30.0, 0.0, 0.0))
    calls = []

    def hint(base, i):
        calls.append((base, i))
        return None

    bm.group_bodies(bodies, hint)
    assert (0, 3) in calls


def test_exploded_rows_point_into_the_copy():
    copy = SimpleNamespace(Group=[SimpleNamespace(Name="Exploded_Link", ExplodedPart="Link"),
                                  SimpleNamespace(Name="Exploded_Sub", ExplodedPart="Sub")])
    rows = [{"item": 1, "instances": ["Link"]}, {"item": 2, "instances": ["Sub.Link002", "Sub.Link003"]},
            {"item": 3, "instances": ["Gone"]}]
    out = exploded_rows(copy, rows)
    assert [r["instances"] for r in out] == [["Exploded_Link"], ["Exploded_Sub.Link002", "Exploded_Sub.Link003"], []]
    assert rows[0]["instances"] == ["Link"]  # the parts list itself is unchanged


def test_fasten_finds_the_assembly_instance_of_a_part(monkeypatch):
    from openfillet.tools import standard_parts as sp

    plate = SimpleNamespace(Name="Plate")
    asm = SimpleNamespace(Name="Asm")
    links = [SimpleNamespace(Name="Plate_1", target=plate, parent=asm),
             SimpleNamespace(Name="Loose", target=plate, parent=None)]
    for lk in links:
        lk.getLinkedObject = (lambda t: lambda _deep=True: t)(lk.target)
    doc = SimpleNamespace(Objects=[plate, asm] + links)
    ctx = SimpleNamespace(active_doc=lambda: doc, body_of=lambda o: None)
    monkeypatch.setattr(sp, "is_link", lambda o: hasattr(o, "target"))
    monkeypatch.setattr(sp, "geo_parent", lambda o: getattr(o, "parent", None))
    monkeypatch.setattr(sp.api, "is_container", lambda o: o is asm)
    assert sp._assembly_instance(ctx, plate) is links[0]
    other = SimpleNamespace(Name="Other")
    assert sp._assembly_instance(ctx, other) is other
    links[1].parent = asm
    with pytest.raises(ToolError, match="name the instance"):
        sp._assembly_instance(ctx, plate)
