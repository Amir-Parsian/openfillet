"""Parts used several times in an assembly: one set of triangles in the scene, in what the page is sent and in
the browser's 3D view, and only what changed is sent after an edit."""

import json
import math
import subprocess
from urllib.request import urlopen

import pytest

from openfillet.scene import appearance_library
from openfillet.scene.model import Geometry, PlacedObject, Scene, SceneObject, moved

from test_web_viewer import (JS, NODE, ShapesBackend, box_object, cylinder_object, have_playwright, new_project,  # noqa: F401
                             node_env, shapes)


def geometry(obj):
    return Geometry("", "shape", obj.closed, obj.positions, obj.indices, obj.face_tris, obj.face_verts,
                    obj.edge_positions, obj.edge_verts).seal()


def turned(x, y, z, angle=90.0):
    """About the y axis, then shifted: 3 x 4, row by row."""
    c, s = math.cos(math.radians(angle)), math.sin(math.radians(angle))
    return (c, 0.0, s, x, 0.0, 1.0, 0.0, y, -s, 0.0, c, z)


BOLT = geometry(cylinder_object("b", "b", (0.0, 0.0, 0.0), 4.0, 25.0))
BLOCK = geometry(box_object("p", "p", (40.0, 30.0, 10.0)))
PLACES = {"bolt1": turned(0, 0, 0, 0), "bolt2": turned(50, 10, 8), "bolt3": turned(20, 15, 10, 30)}


def oak(obj):
    obj.surface = appearance_library.resolve({"name": "Oak"}, appearance_library.find_appearance("Oak").color)
    obj.color = obj.surface.color
    return obj


def assembly(block=BLOCK, places=PLACES):
    scene = Scene(key="k", max_triangles=100000)
    scene.objects.append(oak(PlacedObject("plate", "plate", "Part::Feature", block, None, key="p" + block.key)))
    for name, m in places.items():
        scene.objects.append(oak(PlacedObject(name, name, "App::Link", BOLT, m, key="%s%s" % (name, m))))
    return scene


def on_its_own(obj):
    """The object with its triangles in the model's coordinates."""
    o = SceneObject(obj.name, obj.label, obj.type, obj.kind, obj.color, 1.0, obj.closed, key=obj.key)
    o.positions, o.edge_positions = obj.positions, obj.edge_positions
    o.indices, o.face_tris, o.face_verts, o.edge_verts = obj.indices, obj.face_tris, obj.face_verts, obj.edge_verts
    o.surface = obj.surface
    return o


def test_a_repeated_part_is_sent_once():
    scene = assembly()
    payload = scene.payload()
    assert set(payload["geometries"]) == {BOLT.key, BLOCK.key}
    assert [o["geometry"] for o in payload["objects"]] == [BLOCK.key] + [BOLT.key] * 3
    assert payload["objects"][0]["matrix"] is None and payload["objects"][2]["matrix"] == list(PLACES["bolt2"])
    assert set(scene.payload({BOLT.key})["geometries"]) == {BLOCK.key}


def test_placed_objects_are_in_global_coordinates():
    for o in assembly().objects[1:]:
        box = o.bounds()
        assert o._positions is None  # worked out without keeping the moved points
        pts = o.positions
        assert pts == moved(BOLT.positions, o.matrix)
        for k in range(3):
            assert box[k] == pytest.approx(min(pts[k::3]), abs=1e-4) and box[k + 3] == pytest.approx(max(pts[k::3]), abs=1e-4)
    x0, _, z0, x1, _, z1 = assembly().object("bolt2").bounds()
    assert (x0, x1) == pytest.approx((50, 75)) and (z0, z1) == pytest.approx((4, 12), abs=1e-4)  # along x now


class AssemblyBackend(ShapesBackend):
    current = assembly()

    def scene(self, ctx):
        self.record()
        return self.current


@pytest.mark.parametrize("shapes", [AssemblyBackend], indirect=True)
def test_only_what_changed_is_sent(shapes, monkeypatch):
    base, c = shapes
    pid = new_project(c, "Assembly")

    def get(key, scene, since=""):
        scene.key = key
        monkeypatch.setattr(AssemblyBackend, "current", scene)
        url = "%s/api/projects/%s/mesh%s" % (base, pid, "?base=%s" % since.replace('"', "%22") if since else "")
        with urlopen(url) as res:
            return json.loads(res.read()), res.headers["ETag"]

    first, tag = get("one", assembly())
    assert len(first["geometries"]) == 2
    other = geometry(box_object("p", "p", (40.0, 30.0, 12.0)))
    second, tag2 = get("two", assembly(other), tag)
    assert set(second["geometries"]) == {other.key} and len(second["objects"]) == 4
    third, _ = get("three", assembly(other, dict(PLACES, bolt1=turned(1, 2, 3))), tag2)
    assert third["geometries"] == {} and third["objects"][1]["matrix"][3] == 1
    # back again (undo): what the page with state "two" lacks; a page that says nothing gets all of it
    again, _ = get("one", assembly(), tag2)
    assert set(again["geometries"]) == {BLOCK.key}
    assert len(get("one", assembly())[0]["geometries"]) == 2
    assert len(get("one", assembly(), '"unknown"')[0]["geometries"]) == 2


@pytest.mark.skipif(not have_playwright(), reason="Playwright for node is not installed")
@pytest.mark.parametrize("shapes", [AssemblyBackend], indirect=True)
def test_shared_parts_look_and_pick_like_separate_ones(shapes, tmp_path):
    base, c = shapes
    pid = new_project(c, "Assembly")
    shared = assembly()
    own = Scene(key="own", max_triangles=100000)
    own.objects = [on_its_own(o) for o in shared.objects]
    other = geometry(box_object("p", "p", (40.0, 30.0, 12.0)))
    data = tmp_path / "data.json"
    data.write_text(json.dumps({"own": own.payload(), "shared": shared.payload(),
                                "moved": assembly(other).payload({BOLT.key, BLOCK.key})}))
    proc = subprocess.run([NODE, "%s/viewer_shared.js" % JS, base, pid, str(data)], env=node_env(),
                          capture_output=True, text=True, timeout=300)
    lines = [ln for ln in proc.stdout.splitlines() if ln.startswith("{")]
    assert lines, proc.stdout[-2000:] + proc.stderr[-3000:]
    r = json.loads(lines[-1])
    if "skip" in r:
        pytest.skip(r["skip"])
    assert not r["errors"] and r["glError"] == 0, r
    for name, view in r["views"].items():
        assert view["hits"] > 30 and view["objects"] >= 3, (name, view)  # the comparison saw the parts
        assert view["off"] < 0.002 and view["picks"] <= 0.02 * view["hits"] and view["camera"], (name, view)
    assert r["geometries"] == 2 and r["buffers"] == 2
    assert r["face"]["normal"] == pytest.approx([1, 0, 0], abs=1e-4) and r["face"]["center"] == pytest.approx([75, 10, 8], abs=0.1)
    assert r["sent"] == 1 and r["same"] and r["after"] == {"geometries": 2, "objects": 4}
    assert r["restored"]["off"] < 0.002 and r["restored"]["hits"] > 30
    assert "missing" in r["missing"]
