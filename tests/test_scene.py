"""Scene data, the software renderer, the PNG encoder and object colours (no FreeCAD needed)."""

import base64
import json
import os
import struct
import zipfile
from array import array
from types import SimpleNamespace

import pytest

from openfillet.scene.appearance import (
    COLOR_PROPERTY,
    PALETTE,
    TRANSPARENCY_PROPERTY,
    apply_fcstd_appearance,
    object_appearance,
    read_fcstd_appearance,
    store_appearance,
)
from openfillet.scene.model import U32, Scene, SceneObject
from openfillet.scene.png import decode_png, encode_png
from openfillet.scene.raster import VIEWS, Camera, RenderTimeout, render, render_png

DATA = os.path.join(os.path.dirname(__file__), "data")

_CUBE_POINTS = [(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0), (0, 0, 1), (1, 0, 1), (1, 1, 1), (0, 1, 1)]
_CUBE_FACES = [(0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7)]  # outward, CCW
_CUBE_EDGES = [(0, 1), (1, 2), (2, 3), (3, 0), (4, 5), (5, 6), (6, 7), (7, 4), (0, 4), (1, 5), (2, 6), (3, 7)]


def cube(name="Box", size=1.0, offset=(0.0, 0.0, 0.0), color=(0.8, 0.8, 0.8), closed=True):
    """A cube the way the tessellator stores one: one quad (two triangles) per named face."""
    o = SceneObject(name, name, "Part::Box", color=color, closed=closed)
    pts = [tuple(c * size + d for c, d in zip(p, offset)) for p in _CUBE_POINTS]
    o.face_tris.append(0)
    o.face_verts.append(0)
    for quad in _CUBE_FACES:
        base = len(o.positions) // 3
        for v in quad:
            o.positions.extend(pts[v])
        o.indices.extend([base, base + 1, base + 2, base, base + 2, base + 3])
        o.face_tris.append(len(o.indices) // 3)
        o.face_verts.append(len(o.positions) // 3)
    o.edge_verts.append(0)
    for a, b in _CUBE_EDGES:
        o.edge_positions.extend(pts[a] + pts[b])
        o.edge_verts.append(len(o.edge_positions) // 3)
    return o


def pixel(rgb, width, x, y):
    i = (y * width + x) * 3
    return tuple(rgb[i:i + 3])


def is_background(px):
    return min(px) > 215 and max(px) - min(px) < 40  # the light grey-blue gradient


# ----------------------------------------------------------------------
# PNG
# ----------------------------------------------------------------------

def test_png_round_trip():
    rgb = (bytes(range(256)) * 36)[:64 * 48 * 3]  # 64 x 48 pixels
    png = encode_png(64, 48, rgb)
    assert png.startswith(b"\x89PNG\r\n\x1a\n")
    length, tag = struct.unpack(">I4s", png[8:16])
    assert (length, tag) == (13, b"IHDR") and struct.unpack(">II", png[16:24]) == (64, 48)
    assert decode_png(png) == (64, 48, rgb)
    with pytest.raises(ValueError):
        encode_png(64, 48, rgb[:-1])
    broken = bytearray(png)
    broken[30] ^= 0xFF  # inside IDAT
    with pytest.raises(ValueError):
        decode_png(bytes(broken))


# ----------------------------------------------------------------------
# rendering
# ----------------------------------------------------------------------

def test_cube_from_the_top_is_a_filled_square_with_edges():
    w = h = 64
    rgb = render(Scene([cube()]), Camera.standard("top"), w, h)
    center = pixel(rgb, w, 32, 32)
    assert not is_background(center) and center[0] == center[1] == center[2]  # grey object, lit
    for corner in ((0, 0), (63, 0), (0, 63), (63, 63)):
        assert is_background(pixel(rgb, w, *corner)), corner
    # the square fills the fitted view (8% margin) and its outline is drawn as dark edges
    row = [pixel(rgb, w, x, 32) for x in range(w)]
    filled = [x for x, px in enumerate(row) if not is_background(px)]
    assert 52 <= len(filled) <= 62
    assert max(row[filled[0]]) < 80 and max(row[filled[-1]]) < 80  # edge pixels at both ends
    no_edges = render(Scene([cube()]), Camera.standard("top"), w, h, edges=False)
    assert max(pixel(no_edges, w, filled[0], 32)) > 80


def test_triangles_sharing_an_edge_leave_no_gaps():
    # A square split along its diagonal, with the vertices ordered so that the shared diagonal is
    # the long edge of one triangle and a short edge of the other (as FreeCAD's tessellation often
    # does). Both must compute the same crossing, or pixel centres on the diagonal stay empty.
    o = SceneObject("Q", "Q", "Part::Feature")
    for p in ((1, 1, 0), (0, 1, 0), (1, 0, 0), (0, 0, 0)):  # top right, top left, bottom right, bottom left
        o.positions.extend(p)
    o.indices.extend([0, 1, 2, 1, 3, 2])
    for size in range(17, 120, 2):
        rgb = render(Scene([o]), Camera.standard("top"), size, size, edges=False)
        inner = [(x, y) for y in range(size // 5, size - size // 5) for x in range(size // 5, size - size // 5)]
        assert not [p for p in inner if pixel(rgb, size, *p) == pixel(rgb, size, 0, p[1])], size


def test_iso_view_shades_three_faces_and_culling_matches_two_sided():
    w, h = 80, 60
    closed = render(Scene([cube()]), Camera.standard("iso"), w, h, edges=False)
    shades = {pixel(closed, w, x, y) for x in range(w) for y in range(h)} - {
        pixel(closed, w, 0, y) for y in range(h)}
    object_shades = {px for px in shades if not is_background(px)}
    assert len(object_shades) == 3  # top, front and right faces, each flat-shaded
    # an open object (no culling, two-sided lighting) looks the same from outside
    assert render(Scene([cube(closed=False)]), Camera.standard("iso"), w, h, edges=False) == closed


@pytest.mark.parametrize("view, red_side, blue_side", [
    # where a cube at +X (red) and one at +Y (blue) appear, as FreeCAD shows its standard views
    ("front", "right", None), ("back", "left", None), ("top", "right", "up"), ("bottom", "left", "up"),
    ("right", None, "right"), ("left", None, "left"),
])
def test_standard_view_orientation(view, red_side, blue_side):
    w = h = 90
    # symmetric around the origin, so the fitted view is centred on it
    scene = Scene([cube("PlusX", 1, (2.5, -0.5, -0.5), color=(0.9, 0.1, 0.1)),
                   cube("MinusX", 1, (-3.5, -0.5, -0.5)),
                   cube("PlusY", 1, (-0.5, 2.5, -0.5), color=(0.1, 0.1, 0.9)),
                   cube("MinusY", 1, (-0.5, -3.5, -0.5))])
    rgb = render(scene, Camera.standard(view), w, h, edges=False)

    def centroid(test):
        pts = [(x + 0.5, y + 0.5) for y in range(h) for x in range(w) if test(pixel(rgb, w, x, y))]
        return (sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts)) if pts else None

    red = centroid(lambda px: px[0] > px[2] + 40)
    blue = centroid(lambda px: px[2] > px[0] + 40)

    def side(c):
        if c is None:
            return None  # hidden behind the opposite cube
        dx, dy = c[0] - w / 2, c[1] - h / 2
        if abs(dx) < 3 and abs(dy) < 3:
            return None  # seen end-on, in front of the opposite cube
        if abs(dx) > abs(dy):
            return "right" if dx > 0 else "left"
        return "up" if dy < 0 else "down"

    assert side(red) == red_side and side(blue) == blue_side


def test_camera_basis_and_explicit_view():
    for name, (direction, up) in VIEWS.items():
        r, u, f = Camera.standard(name).basis()
        assert abs(sum(a * b for a, b in zip(r, u))) < 1e-9 and abs(sum(a * b for a, b in zip(u, f))) < 1e-9, name
    # up parallel to the view direction still gives a usable basis
    r, u, f = Camera((0, 0, 1), (0, 0, 1)).basis()
    assert abs(sum(a * a for a in r) - 1) < 1e-9
    # an explicit centre and height (zoomed in on a corner) instead of fitting
    w = h = 40
    rgb = render(Scene([cube()]), Camera((0, 0, 1), (0, 1, 0), center=(1.0, 1.0, 0.5), height=1.0), w, h, edges=False)
    assert not is_background(pixel(rgb, w, 5, 35)) and is_background(pixel(rgb, w, 35, 5))


def test_render_png_and_time_limit():
    png = render_png(Scene([cube()]), Camera.standard("iso"), 120, 90, background="white")
    width, height, rgb = decode_png(png)
    assert (width, height) == (120, 90) and pixel(rgb, width, 0, 0) == (255, 255, 255)
    empty = render(Scene(), Camera.standard("iso"), 10, 10)
    assert all(is_background(pixel(empty, 10, x, 5)) for x in range(10))
    many = Scene([cube("c%d" % i, 1, (i * 1.5, 0, 0)) for i in range(400)])
    with pytest.raises(RenderTimeout):
        render(many, Camera.standard("iso"), 400, 300, time_limit=1e-9)


# ----------------------------------------------------------------------
# scene data for the browser
# ----------------------------------------------------------------------

def test_payload_round_trip():
    scene = Scene([cube("Box", 2, (1, 2, 3)), cube("Other", 1, (-5, 0, 0), color=(0.1, 0.2, 0.3))], key="k1",
                  max_triangles=100)
    data = json.loads(json.dumps(scene.payload()))
    assert data["version"] == 2 and data["key"] == "k1" and data["triangles"] == 24 and not data["coarsened"]
    assert data["bounds"] == [-5.0, 0.0, 0.0, 3.0, 4.0, 5.0]
    box = data["objects"][0]
    assert (box["name"], box["faces"], box["edges"], box["triangles"]) == ("Box", 6, 12, 12)
    positions = array("f")
    assert box["matrix"] is None  # its points are where the document has them
    mesh = data["geometries"][box["geometry"]]
    positions.frombytes(base64.b64decode(mesh["positions"]))
    assert list(positions[:3]) == [1.0, 2.0, 3.0]
    face_tris = array(U32)
    face_tris.frombytes(base64.b64decode(mesh["face_tris"]))
    assert list(face_tris) == [0, 2, 4, 6, 8, 10, 12]
    assert data["objects"][1]["color"] == [0.1, 0.2, 0.3]
    # a closed solid: the 3D view caps its section cut (and hides faces turned away)
    assert data["objects"][0]["closed"] is True
    assert Scene().payload()["bounds"] is None and Scene().bounds() is None


# ----------------------------------------------------------------------
# colours
# ----------------------------------------------------------------------

class FakeObj:
    """Enough of a FreeCAD document object for the appearance helpers."""

    def __init__(self, name, label=None, type_id="Part::Feature", parent=None):
        self.Name, self.Label, self.TypeId = name, label or name, type_id
        self.Shape = object()
        self.props = {}
        self.parent = parent

    @property
    def PropertiesList(self):
        return list(self.props)

    def addProperty(self, kind, name, group, doc):
        self.props[name] = kind

    def __setattr__(self, name, value):
        if name in ("CopilotColor", "CopilotTransparency"):
            value = tuple(value) + (1.0,) if name == "CopilotColor" else value  # FreeCAD adds alpha
        object.__setattr__(self, name, value)

    def getParentGeoFeatureGroup(self):
        return self.parent


def test_object_appearance_and_stored_colours():
    plain = FakeObj("A")
    assert object_appearance(plain, 1) == (PALETTE[1], 1.0)
    store_appearance(plain, [0.9, 0.1, 2.0], 40)
    assert plain.props == {COLOR_PROPERTY: "App::PropertyColor", TRANSPARENCY_PROPERTY: "App::PropertyPercent"}
    color, opacity = object_appearance(plain, 1)
    assert color == (0.9, 0.1, 1.0) and abs(opacity - 0.6) < 1e-9
    # children of an assembly container take its colour
    assembly = FakeObj("Part", type_id="App::Part")
    store_appearance(assembly, (0.2, 0.4, 0.6))
    child = FakeObj("Child", parent=assembly)
    assert object_appearance(child, 0)[0] == (0.2, 0.4, 0.6)
    # a GUI view object is used when there is no stored colour
    gui = FakeObj("G")
    object.__setattr__(gui, "ViewObject", SimpleNamespace(ShapeAppearance=[SimpleNamespace(DiffuseColor=(0.1, 0.5, 0.1, 1))],
                                                          Transparency=0))
    assert object_appearance(gui, 0) == ((0.1, 0.5, 0.1), 1.0)


def test_colours_saved_by_the_desktop_app():
    path = os.path.join(DATA, "colored.FCStd")  # saved by the FreeCAD 26.3 GUI
    colors, labels, tips = read_fcstd_appearance(path)
    assert colors["Box"] == ((0.8, 0.2, 26 / 255), 30)
    assert colors["Cyl"][0] == (26 / 255, 0.6, 0.2)
    assert colors["Body"][0] == (0.2, 77 / 255, 230 / 255) and tips == {"Body": "PBox"}
    assert labels["Box"] == "Box"
    # merged objects: same name, or renamed with the label kept; a Body takes its tip's colour
    objs = [FakeObj("Box"), FakeObj("Cyl001", label="Cyl"), FakeObj("Body", type_id="PartDesign::Body"),
            FakeObj("X_Axis", type_id="App::Line")]
    assert apply_fcstd_appearance(path, objs) == 3
    assert objs[0].CopilotColor[:3] == (0.8, 0.2, 26 / 255) and objs[0].CopilotTransparency == 30
    assert objs[1].CopilotColor[:3] == (26 / 255, 0.6, 0.2) and TRANSPARENCY_PROPERTY not in objs[1].props
    assert objs[2].CopilotColor[:3] == colors["PBox"][0]
    assert not objs[3].props


def test_fcstd_without_gui_data_or_with_hostile_xml(tmp_path):
    plain = tmp_path / "plain.FCStd"
    with zipfile.ZipFile(str(plain), "w") as zf:
        zf.writestr("Document.xml", "<Document/>")
    assert read_fcstd_appearance(str(plain)) == ({}, {}, {})
    hostile = tmp_path / "hostile.FCStd"
    with zipfile.ZipFile(str(hostile), "w") as zf:
        zf.writestr("GuiDocument.xml", '<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa">]><Document>&a;</Document>')
    assert read_fcstd_appearance(str(hostile)) == ({}, {}, {})
    assert read_fcstd_appearance(str(tmp_path / "missing.FCStd")) == ({}, {}, {})
    bad = tmp_path / "bad.FCStd"
    bad.write_bytes(b"not a zip")
    assert apply_fcstd_appearance(str(bad), [FakeObj("Box")]) == 0
    # an older file: ShapeColor as a packed integer, no material list
    old = tmp_path / "old.FCStd"
    with zipfile.ZipFile(str(old), "w") as zf:
        zf.writestr("GuiDocument.xml", '<Document><ViewProviderData><ViewProvider name="Box"><Properties>'
                    '<Property name="ShapeColor" type="App::PropertyColor"><PropertyColor value="%d"/></Property>'
                    '</Properties></ViewProvider></ViewProviderData></Document>' % 0xFF000000)
    assert read_fcstd_appearance(str(old))[0] == {"Box": ((1.0, 0.0, 0.0), None)}
