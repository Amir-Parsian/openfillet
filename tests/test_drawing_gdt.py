"""GD&T and surface texture symbols without FreeCAD: specifications, drawing, placement and the writers."""

import re
import xml.etree.ElementTree as ET
import zlib

import pytest

from openfillet.tools import build_registry
from openfillet.tools import drawing_gdt as g
from openfillet.tools import drawing_sheet as ds
from openfillet.tools.drawing_dxf import to_dxf
from openfillet.tools.drawing_geometry import dxf_entity_counts


# ----------------------------------------------------------------------
# specifications
# ----------------------------------------------------------------------

@pytest.mark.parametrize("text,name", [
    ("position", "position"), ("True Position", "position"), ("⌖", "position"), ("flatness", "flatness"),
    ("roundness", "circularity"), ("perpendicular", "perpendicularity"), ("⊥", "perpendicularity"),
    ("profile of a surface", "profile_surface"), ("line-profile", "profile_line"), ("runout", "circular_runout"),
    ("total runout", "total_runout"), ("coaxiality", "concentricity"), ("//", "parallelism"),
    ("Cylindricity", "cylindricity"), ("angularity", "angularity"), ("symmetry", "symmetry"),
])
def test_characteristics_by_name_and_symbol(text, name):
    assert g.characteristic_name(text) == name


def test_unknown_characteristic_lists_the_names():
    with pytest.raises(ValueError, match="flatness"):
        g.characteristic_name("wobbliness")


@pytest.mark.parametrize("text,out", [
    ("A", {"letters": "A", "modifier": ""}), ("B(M)", {"letters": "B", "modifier": "M"}),
    ("BM", {"letters": "B", "modifier": "M"}), ("c (l)", {"letters": "C", "modifier": "L"}),
    ("A-B", {"letters": "A-B", "modifier": ""}), ("BⓂ", {"letters": "B", "modifier": "M"}),
])
def test_datum_references(text, out):
    assert g.parse_datum_ref(text) == out


@pytest.mark.parametrize("bad", ["I", "AB C", "1", ""])
def test_bad_datum_references(bad):
    with pytest.raises(ValueError):
        g.parse_datum_ref(bad)


@pytest.mark.parametrize("value,out", [
    (["A", "B"], ["A", "B"]), ("A B C", ["A", "B", "C"]), ("A|B(M)|C", ["A", "B(M)", "C"]),
    ("A, B (M)", ["A", "B (M)"]), ("A B (M)", ["A", "B(M)"]), ("A - B", ["A-B"]), (None, []), (["A|B"], ["A", "B"]),
])
def test_split_datums(value, out):
    assert g.split_datums(value) == out


def test_position_on_a_hole_callout_gets_a_diameter_zone():
    spec = g.normalize_frame({"characteristic": "true position", "tolerance": 0.1, "modifier": "MMC",
                              "datums": "A B C"}, feature_of_size=True)
    assert spec["characteristic"] == "position" and spec["diameter"] and spec["modifier"] == "M"
    assert [d["letters"] for d in spec["datums"]] == ["A", "B", "C"]
    assert g.describe(spec) == "|⌖|Ø0.1 Ⓜ|A|B|C|"


@pytest.mark.parametrize("spec,fos,match", [
    ({"characteristic": "flatness", "tolerance": 0.05, "datums": ["A"]}, False, "no datum"),
    ({"characteristic": "perpendicularity", "tolerance": 0.05}, False, "at least one datum"),
    ({"characteristic": "position", "tolerance": 0.1, "modifier": "M", "datums": ["A"]}, False, "features of size"),
    ({"characteristic": "flatness", "tolerance": 0.1, "diameter": True}, True, "no cylindrical"),
    ({"characteristic": "position", "tolerance": 0.1, "diameter": True, "datums": ["A"]}, False, "needs an axis"),
    ({"characteristic": "flatness", "tolerance": 0}, False, "positive"),
    ({"characteristic": "flatness"}, False, "tolerance"),
    ({"characteristic": "position", "tolerance": 0.1, "datums": ["A", "A"]}, True, "twice"),
    ({"characteristic": "position", "tolerance": 0.1, "datums": "A B C D"}, True, "three"),
    ({"characteristic": "circular runout", "tolerance": 0.1, "modifier": "M", "datums": ["A"]}, True, "cannot"),
])
def test_frames_that_the_standards_do_not_allow(spec, fos, match):
    with pytest.raises(ValueError, match=match):
        g.normalize_frame(spec, feature_of_size=fos)


def test_frame_on_a_surface_has_no_diameter_by_default():
    spec = g.normalize_frame({"characteristic": "perpendicularity", "tolerance": 0.02, "datums": ["A"]}, False)
    assert not spec["diameter"] and g.describe(spec) == "|⊥|0.02|A|"
    axis = g.normalize_frame({"characteristic": "perpendicularity", "tolerance": 0.02, "datums": ["A"]}, True)
    assert axis["diameter"]


def test_surface_specifications():
    s = g.normalize_surface({"ra": 3.2})
    assert s == {"type": "surface", "process": "removal_required", "value": "Ra 3.2", "lay": "", "method": ""}
    s = g.normalize_surface({"value": "rz 6.3", "process": "as cast", "lay": "perpendicular", "method": "cast"})
    assert (s["value"], s["process"], s["lay"], s["method"]) == ("Rz 6.3", "removal_prohibited", "⊥", "cast")
    assert g.describe(s) == "√ no material removal, cast, Rz 6.3, lay ⊥"
    for bad, match in (({"value": "smooth"}, "Ra 3.2"), ({"value": "-1"}, "positive"), ({"lay": "Q"}, "lay"),
                       ({"process": "polished"}, "process"), ({"process": "any"}, "says nothing")):
        with pytest.raises(ValueError, match=match):
            g.normalize_surface(bad)


def test_datum_letters():
    assert g.normalize_datum("b") == {"type": "datum", "letter": "B"}
    for bad in ("O", "AB", "", "1"):
        with pytest.raises(ValueError):
            g.normalize_datum(bad)


# ----------------------------------------------------------------------
# proportions (ISO 7083 / ISO 1302, relative to the lettering height h)
# ----------------------------------------------------------------------

def test_frame_proportions():
    h = g.H
    assert h == pytest.approx(ds.TEXT * 0.716)  # the capital height of the dimension text
    spec = g.normalize_frame({"characteristic": "position", "tolerance": 0.1, "modifier": "M", "datums": "A B"}, True)
    cells = g.frame_cells(spec)
    assert cells[0]["w"] == pytest.approx(2 * h)  # the symbol in a square
    assert all(c["w"] >= 2 * h - 1e-9 for c in cells) and len(cells) == 4
    w, height = g.frame_size(spec)
    assert height == pytest.approx(2 * h) and w == pytest.approx(sum(c["w"] for c in cells))
    c = ds.Canvas(100, 100)
    g.draw_frame(c, g.local((10, 10)), 0.0, 0.0, 0.0, spec)
    box = g.items_box(c.items)
    assert box.x0 == pytest.approx(10) and box.y0 == pytest.approx(10)
    assert box.w == pytest.approx(w, abs=0.01) and box.h == pytest.approx(2 * h, abs=0.01)
    texts = [it["text"] for it in c.items if it["kind"] == "text"]
    assert texts == ["Ø0.1", "M", "A", "B"]
    circles = [it for it in c.items if it.get("arc")]
    assert len(circles) == 2  # the position symbol's circle and the Ⓜ


@pytest.mark.parametrize("name", list(g.CHARACTERISTICS))
def test_every_symbol_fits_its_square(name):
    c = ds.Canvas(50, 50)
    g.draw_characteristic(c, g.local((0, 0)), name, 25.0, 25.0)
    box = g.items_box(c.items)
    h = g.H
    assert box is not None and box.inside(ds.Rect(25 - h, 25 - h, 25 + h, 25 + h))
    assert box.w > 0.5 * h or box.h > 0.5 * h


def test_datum_symbol():
    h = g.H
    c = ds.Canvas(100, 100)
    g.draw_datum(c, (50, 50), (0, -1), "A")
    tri = next(it for it in c.items if it["kind"] == "path" and it["fill"])
    pts = [(s[1], s[2]) for s in tri["segs"] if s[0] in ("M", "L")]
    assert sorted(round(p[1], 6) for p in pts) == [round(50 - g.TRIANGLE_SIDE * h * 3 ** 0.5 / 2, 6), 50, 50]
    assert max(p[0] for p in pts) - min(p[0] for p in pts) == pytest.approx(g.TRIANGLE_SIDE * h)
    square = [it for it in c.items if it["kind"] == "path" and not it["fill"] and len(it["segs"]) == 5]
    sq = g.items_box(square)
    assert sq.w == pytest.approx(2 * h) and sq.h == pytest.approx(2 * h) and sq.y1 < 50 - h
    letter = next(it for it in c.items if it["kind"] == "text")
    assert letter["text"] == "A" and letter["angle"] == 0.0


def test_surface_symbol_proportions():
    h = g.H
    spec = g.normalize_surface({"value": "Ra 1.6", "lay": "=", "method": "ground"})
    c = ds.Canvas(100, 100)
    g.draw_surface(c, (20, 20), spec)
    legs = c.items[0]
    pts = [(s[1], s[2]) for s in legs["segs"]]
    assert pts[1] == (20, 20)  # the tip
    assert pts[0][1] - 20 == pytest.approx(g.SURFACE_SHORT * h) and pts[2][1] - 20 == pytest.approx(g.SURFACE_LONG * h)
    assert (pts[2][0] - 20) / (pts[2][1] - 20) == pytest.approx(1 / g.TAN60)  # legs at 60°
    texts = {it["text"]: it for it in c.items if it["kind"] == "text"}
    assert texts["Ra 1.6"]["y"] < pts[2][1] < texts["ground"]["y"]  # requirement under the line, method above
    bar = c.items[1]
    assert bar["segs"][0][2] == pytest.approx(20 + g.SURFACE_SHORT * h)  # removal required: the bar
    prohibited = ds.Canvas(100, 100)
    g.draw_surface(prohibited, (20, 20), g.normalize_surface({"value": 6.3, "process": "removal_prohibited"}))
    assert any(it.get("arc") for it in prohibited.items)


def test_surface_symbols_stand_only_where_they_read_from_the_bottom_or_right():
    assert g.surface_direct((0, 1)) and g.surface_direct((-1, 0)) and g.surface_direct((-0.7, 0.7))
    assert not g.surface_direct((0, -1)) and not g.surface_direct((1, 0)) and not g.surface_direct((0.7, 0.7))


# ----------------------------------------------------------------------
# placement beside a view
# ----------------------------------------------------------------------

BOUNDS = (-40.0, 40.0, -15.0, 15.0)


def entry(i, spec, p1, p2, n):
    return {"id": i, "spec": spec, "p1": p1, "p2": p2, "normal": n}


def test_symbols_go_outside_the_view_without_overlapping():
    flat = g.normalize_frame({"characteristic": "flatness", "tolerance": 0.05}, False)
    perp = g.normalize_frame({"characteristic": "perpendicularity", "tolerance": 0.02, "datums": ["A"]}, False)
    entries = [
        entry("datum:A", g.normalize_datum("A"), [-40, -15], [40, -15], [0, -1]),
        entry("datum:B", g.normalize_datum("B"), [-40, -15], [-40, 15], [-1, 0]),
        entry("frame:1", flat, [-40, 15], [40, 15], [0, 1]),
        entry("frame:2", perp, [40, -15], [40, 15], [1, 0]),
        entry("surface:1", g.normalize_surface({"ra": 1.6}), [-40, 15], [40, 15], [0, 1]),
        entry("surface:2", g.normalize_surface({"ra": 0.8}), [-40, -15], [40, -15], [0, -1]),
    ]
    res = g.place_face_items(entries, BOUNDS)
    assert set(res["placed"]) == {e["id"] for e in entries}
    view = ds.Rect(-40, -15, 40, 15)
    boxes = res["boxes"]
    ids = sorted(boxes)
    for i, a in enumerate(ids):
        for b in ids[i + 1:]:
            assert not boxes[a].overlaps(boxes[b]), (a, b)
    for key, place in res["placed"].items():
        c = ds.Canvas(1, 1)
        g.draw_face_item(c, next(e["spec"] for e in entries if e["id"] == key), place, body_only=True)
        assert not g.items_box(c.items).overlaps(view.expanded(-0.05)), key
    assert res["placed"]["surface:1"]["mode"] == "direct"  # stands on the top face
    assert res["placed"]["surface:2"]["mode"] == "leader"  # would be upside down on the bottom face
    ext = res["extent"]
    assert ext["bottom"] >= g.BAND_GAP + 2 * g.H - 0.01 and ext["left"] >= g.BAND_GAP + 2 * g.H - 0.01
    assert ext["right"] >= g.BAND_GAP + g.frame_size(perp)[0] - 0.01


def test_datum_triangle_sits_on_the_surface():
    res = g.place_face_items([entry("datum:A", g.normalize_datum("A"), [-40, -15], [40, -15], [0, -1])], BOUNDS)
    place = res["placed"]["datum:A"]
    assert place["side"] == "bottom" and place["anchor"][1] == -15 and -40 < place["anchor"][0] < 40
    c = ds.Canvas(1, 1)
    g.draw_face_item(c, g.normalize_datum("A"), place, origin=(100, 100))
    tri = next(it for it in c.items if it.get("fill"))
    assert max(s[2] for s in tri["segs"] if s[0] in ("M", "L")) == pytest.approx(85)  # base on the outline


def test_keepouts_move_symbols_off_extension_lines():
    spec = g.normalize_datum("A")
    free = g.place_face_items([entry("d", spec, [-40, -15], [40, -15], [0, -1])], BOUNDS)
    x = free["placed"]["d"]["anchor"][0]
    keep = [ds.Rect(x - 0.6, -1e4, x + 0.6, -15)]
    moved = g.place_face_items([entry("d", spec, [-40, -15], [40, -15], [0, -1])], BOUNDS, keep)
    body = ds.Canvas(1, 1)
    g.draw_face_item(body, spec, moved["placed"]["d"], body_only=True)
    assert not g.items_box(body.items).overlaps(keep[0])


def test_frames_point_at_the_surface_with_an_arrow():
    spec = g.normalize_frame({"characteristic": "flatness", "tolerance": 0.05}, False)
    res = g.place_face_items([entry("f", spec, [-40, 15], [40, 15], [0, 1])], BOUNDS)
    c = ds.Canvas(1, 1)
    g.draw_face_item(c, spec, res["placed"]["f"])
    arrow = next(it for it in c.items if it.get("fill"))
    tip = arrow["segs"][0][1:3]
    assert tip[1] == pytest.approx(15) and tuple(tip) == tuple(res["placed"]["f"]["anchor"])
    box = res["boxes"]["f"]
    assert box.y1 == pytest.approx(15 + g.BAND_GAP + 2 * g.H, abs=0.05)


def test_stacks_under_dimensions():
    h = g.H
    pos = g.normalize_frame({"characteristic": "position", "tolerance": 0.1, "modifier": "M", "datums": "A B"}, True)
    datum = g.normalize_datum("C")
    assert g.stack_extent([pos]) == pytest.approx(g.STACK_GAP + 2 * h)
    assert g.stack_extent([pos, datum]) > g.stack_extent([pos]) + 2 * h
    frame = g.dimension_frame("radial", (50, 50), 20.0, (40, 40))
    assert frame["align"] == "left" and frame["origin"][0] == pytest.approx(39)
    box = g.stack_box([pos, datum], frame)
    assert box.x0 == pytest.approx(39, abs=0.01)
    assert frame["origin"][1] - box.y0 == pytest.approx(g.stack_extent([pos, datum]), abs=0.05)
    left = g.dimension_frame("radial", (30, 50), 20.0, (40, 40))
    assert left["align"] == "right" and g.stack_box([pos], left).x1 == pytest.approx(41, abs=0.01)
    vertical = g.dimension_frame("y", (20, 50), 10.0)
    vbox = g.stack_box([pos], vertical)
    assert vertical["angle"] == 90.0 and vbox.x0 > vertical["origin"][0]  # beside the line, towards the view


# ----------------------------------------------------------------------
# the writers: PDF, SVG and layered DXF
# ----------------------------------------------------------------------

def sample_canvas():
    c = ds.Canvas(297, 210)
    with c.on(g.LAYER_GDT):
        g.draw_frame(c, g.local((30, 100)), 0.0, 0, 0, g.normalize_frame(
            {"characteristic": "position", "tolerance": 0.1, "modifier": "M", "datums": "A B"}, True))
        g.draw_datum(c, (100, 100), (0, 1), "A")
    with c.on(g.LAYER_SURFACE):
        g.draw_surface(c, (150, 100), g.normalize_surface({"ra": 3.2, "lay": "="}))
    return c


def test_symbols_in_svg_pdf_and_dxf():
    c = sample_canvas()
    root = ET.fromstring(ds.to_svg(c))
    texts = [t.text for t in root.iter("{http://www.w3.org/2000/svg}text")]
    assert {"Ø0.1", "M", "A", "B", "Ra 3.2"} <= set(texts)
    pdf = ds.to_pdf(c)
    stream = zlib.decompress(re.search(rb"stream\n(.*?)\nendstream", pdf, re.S).group(1)).decode("latin-1")
    assert "(\xd80.1) Tj" in stream and "(Ra 3.2) Tj" in stream
    data, counts = to_dxf(c)
    text = data.decode("cp1252")
    assert counts["CIRCLE"] >= 2 and counts["SOLID"] >= 1 and counts["TEXT"] >= 6
    assert dxf_entity_counts(text)["TEXT"] == counts["TEXT"]
    layers = re.findall(r"\n  8\n([A-Z_0-9]+)\n", text)
    assert "GDT" in layers and "SURFACE" in layers
    assert "%%c0.1" in text and "Ra 3.2" in text
    start = text.index("  2\nLAYER\n")
    tables = text[start:text.index("ENDTAB", start)]
    assert "\nGDT\n" in tables and "\nSURFACE\n" in tables


def test_shifted_items_keep_their_shape():
    c = sample_canvas()
    box = g.items_box(c.items)
    moved = g.shifted(c.items, -box.x0, -box.y0)
    mbox = g.items_box(moved)
    assert (mbox.x0, mbox.y0) == pytest.approx((0, 0)) and mbox.w == pytest.approx(box.w)
    circles = [it["arc"] for it in moved if it.get("arc")]
    assert all(a[0] < box.w and a[1] < box.h for a in circles)


def test_add_gdt_is_registered():
    reg = build_registry()
    tool = reg.get("add_gdt")
    assert tool.mutates and not tool.requires_gui and tool.category == "drawing"
    props = tool.parameters["properties"]
    assert set(props) == {"page", "datums", "frames", "surfaces", "targets", "remove"}
    assert {"characteristic", "tolerance", "modifier", "datums", "face", "dimension"} <= \
        set(props["frames"]["items"]["properties"])
    assert "dimension" not in props["surfaces"]["items"]["properties"]


class _P:
    def __init__(self, x, y):
        self.x, self.y, self.z = x, y, 0.0


class _V:
    def __init__(self, x, y):
        self.Point = _P(x, y)


class BSplineCurve:  # the curve type TechDraw gives a circle seen edge-on
    pass


class _Edge:
    def __init__(self, pts):
        self.Curve = BSplineCurve()
        self._pts = pts
        self.Vertexes = [_V(*pts[0]), _V(*pts[-1])]
        self.Length = abs(pts[-1][0] - pts[0][0])

    def discretize(self, Deflection=0.01):
        return [_P(x, y) for x, y in self._pts]


class _Geom:
    def __init__(self, edges, n_visible):
        self.edges, self.n_visible = edges, n_visible
        self.size = (80.0, 25.0)

    def visible(self, i):
        return i < self.n_visible


def test_visible_stretch_accepts_curves_seen_edge_on():
    from openfillet.tools.drawing_gdt_tools import _visible_stretch

    # the top of a boss: a circle seen edge-on, sampled as a flat B-spline; a hidden edge on the same line
    top = _Edge([(-10.0, 12.5), (0.0, 12.5 + 1e-6), (10.0, 12.5)])
    hidden = _Edge([(-40.0, 12.5), (40.0, 12.5)])
    bulge = _Edge([(-10.0, 12.5), (0.0, 14.0), (10.0, 12.5)])  # not on the line
    geom = _Geom([top, bulge, hidden], 2)
    lo, hi = _visible_stretch(geom, (0.0, 1.0), 12.5, -10.0, 10.0)
    # s runs along t2 = (-1, 0), so x = -s
    assert (round(lo, 6), round(hi, 6)) == (-10.0, 10.0)
    assert _visible_stretch(_Geom([bulge, hidden], 1), (0.0, 1.0), 12.5, -10.0, 10.0) is None


# ----------------------------------------------------------------------
# projected zones, composite frames, all around and between
# ----------------------------------------------------------------------

def test_projected_tolerance_zone_with_its_height():
    spec = g.normalize_frame({"characteristic": "position", "tolerance": 0.2, "projected_height": 12,
                              "datums": "A B"}, True)
    assert spec["modifier"] == "P" and spec["projected_height"] == 12
    assert g.describe(spec) == "|⌖|Ø0.2 Ⓟ 12|A|B|"
    c = ds.Canvas(100, 100)
    g.draw_frame(c, g.local((0, 0)), 0.0, 0.0, 0.0, spec)
    assert [it["text"] for it in c.items if it["kind"] == "text"] == ["Ø0.2", "P", "12", "A", "B"]
    plain = g.normalize_frame({"characteristic": "position", "tolerance": 0.2, "datums": "A B"}, True)
    assert g.frame_size(spec)[0] > g.frame_size(plain)[0]


@pytest.mark.parametrize("spec,match", [
    ({"characteristic": "position", "tolerance": 0.2, "projected_height": 12, "modifier": "M", "datums": "A"},
     "modifier"),
    ({"characteristic": "flatness", "tolerance": 0.2, "projected_height": 12}, "location and orientation"),
    ({"characteristic": "position", "tolerance": 0.2, "projected_height": -1, "datums": "A"}, "positive"),
])
def test_projected_zones_that_are_refused(spec, match):
    with pytest.raises(ValueError, match=match):
        g.normalize_frame(spec, True)


def test_composite_position_frame_has_two_rows_and_one_symbol():
    h = g.H
    spec = g.normalize_frame({"characteristic": "position", "tolerance": 0.5, "modifier": "M", "datums": "A B C",
                              "composite": {"tolerance": 0.1, "datums": ["A"]}}, True)
    assert spec["composite"] == {"tolerance": 0.1, "modifier": "M",
                                 "datums": [{"letters": "A", "modifier": ""}]}
    assert g.describe(spec) == "|⌖|Ø0.5 Ⓜ|A|B|C| over |Ø0.1 Ⓜ|A|"
    w, height = g.frame_size(spec)
    assert height == pytest.approx(4 * h)
    c = ds.Canvas(100, 100)
    g.draw_frame(c, g.local((0, 0)), 0.0, 0.0, 0.0, spec)
    box = g.items_box(c.items)
    assert box.h == pytest.approx(4 * h, abs=0.01) and box.w == pytest.approx(w, abs=0.01)
    texts = [it["text"] for it in c.items if it["kind"] == "text"]
    assert texts == ["Ø0.5", "M", "A", "B", "C", "Ø0.1", "M", "A"]
    position_circles = [it for it in c.items if it.get("arc") and abs(it["arc"][2] - 0.42 * h) < 1e-6]
    assert len(position_circles) == 1 and position_circles[0]["arc"][1] == pytest.approx(2 * h)  # centred
    # stacked under a callout, the composite frame takes both rows
    assert g.stack_extent([spec]) == pytest.approx(g.STACK_GAP + 4 * h)


@pytest.mark.parametrize("composite,match", [
    ({"tolerance": 0.6, "datums": ["A"]}, "smaller"),
    ({"tolerance": 0.1, "datums": ["B"]}, "repeats"),
    ({"tolerance": 0.1, "datums": ["A", "C"]}, "repeats"),
])
def test_composite_rows_that_are_refused(composite, match):
    with pytest.raises(ValueError, match=match):
        g.normalize_frame({"characteristic": "position", "tolerance": 0.5, "datums": "A B C",
                           "composite": composite}, True)
    with pytest.raises(ValueError, match="composite"):
        g.normalize_frame({"characteristic": "flatness", "tolerance": 0.5, "composite": {"tolerance": 0.1}}, False)


def test_all_around_profile_draws_a_circle_at_the_bend():
    spec = g.normalize_frame({"characteristic": "profile_surface", "tolerance": 0.3, "datums": "A",
                              "all_around": True}, False)
    assert g.describe(spec) == "|⌓|0.3|A|, all around"
    res = g.place_face_items([entry("f", spec, [-40, 15], [40, 15], [0, 1])], BOUNDS)
    c = ds.Canvas(1, 1)
    g.draw_face_item(c, spec, res["placed"]["f"])
    rings = [it for it in c.items if it.get("arc") and abs(it["arc"][2] - g.ALL_AROUND * g.H) < 1e-6]
    assert len(rings) == 1 and rings[0]["arc"][1] == pytest.approx(15 + g.BAND_GAP + g.H)
    for bad, fos, match in (({"characteristic": "flatness", "tolerance": 0.1, "all_around": True}, False, "profile"),
                            ({"characteristic": "profile_line", "tolerance": 0.1, "all_around": True}, True, "face")):
        with pytest.raises(ValueError, match=match):
            g.normalize_frame(bad, fos)


def test_between_indication_beside_the_frame():
    spec = g.normalize_frame({"characteristic": "profile_line", "tolerance": 0.2, "between": "J K"}, False)
    assert spec["between"] == ["J", "K"] and g.describe(spec) == "|⌒|0.2| J ↔ K"
    plain = g.normalize_frame({"characteristic": "profile_line", "tolerance": 0.2}, False)
    c = ds.Canvas(100, 100)
    w = g.draw_frame(c, g.local((0, 0)), 0.0, 0.0, 0.0, spec)
    assert w == pytest.approx(g.frame_size(spec)[0]) and w > g.frame_size(plain)[0] + 3 * g.H
    assert [it["text"] for it in c.items if it["kind"] == "text"][-2:] == ["J", "K"]
    assert len([it for it in c.items if it.get("fill")]) == 2  # the double arrow
    assert g.items_box(c.items).w == pytest.approx(w, abs=0.2)
    for bad in ("J", "J J", ["J", "K", "L"]):
        with pytest.raises(ValueError, match="two different letters"):
            g.normalize_frame({"characteristic": "profile_line", "tolerance": 0.2, "between": bad}, False)
    with pytest.raises(ValueError, match="profile"):
        g.normalize_frame({"characteristic": "flatness", "tolerance": 0.2, "between": "J K"}, False)


def test_two_row_frames_on_a_surface_clear_the_view():
    spec = g.normalize_frame({"characteristic": "profile_surface", "tolerance": 0.5, "datums": "A B",
                              "composite": {"tolerance": 0.1, "datums": "A"}}, False)
    for normal, a, b in (([0, 1], [-40, 15], [40, 15]), ([0, -1], [-40, -15], [40, -15])):
        res = g.place_face_items([entry("f", spec, a, b, normal)], BOUNDS)
        box = g.items_box(g._drawn(spec, res["placed"]["f"], g.H, body_only=True))
        assert box.h == pytest.approx(4 * g.H, abs=0.01)
        if normal[1] > 0:
            assert box.y0 == pytest.approx(15 + g.BAND_GAP, abs=0.01)
        else:
            assert box.y1 == pytest.approx(-15 - g.BAND_GAP, abs=0.01)


# ----------------------------------------------------------------------
# surface texture: second requirement, machining allowance, all around
# ----------------------------------------------------------------------

def test_surface_symbol_with_a_second_requirement_and_an_allowance():
    h = g.H
    spec = g.normalize_surface({"value": "Ra 0.8", "second": "rz 4", "allowance": 0.5, "method": "ground"})
    assert (spec["second"], spec["allowance"]) == ("Rz 4", 0.5)
    assert g.describe(spec) == "√ machined, ground, Ra 0.8, Rz 4, allowance 0.5 mm"
    one = g.normalize_surface({"value": "Ra 0.8", "method": "ground"})
    assert g.surface_size(spec)[2] == pytest.approx(g.surface_size(one)[2] + g.LINE_PITCH * h)  # a longer leg
    assert g.surface_size(spec)[0] > g.surface_size(one)[0]  # room for the allowance on the left
    c = ds.Canvas(100, 100)
    g.draw_surface(c, (50, 50), spec)
    texts = {it["text"]: it for it in c.items if it["kind"] == "text"}
    assert set(texts) == {"Ra 0.8", "Rz 4", "0.5", "ground"}
    assert texts["Rz 4"]["y"] == pytest.approx(texts["Ra 0.8"]["y"] - g.LINE_PITCH * h)
    assert texts["Rz 4"]["x"] == pytest.approx(texts["Ra 0.8"]["x"])
    assert texts["Rz 4"]["y"] > 50 + 0.5 * h  # above the tip, inside the V's opening
    allowance = texts["0.5"]
    assert allowance["x"] + allowance["length"] < 50 - 1.2 * h / g.TAN60  # clear of the V's left leg
    box = g.items_box(c.items)
    left, right, top = g.surface_size(spec)
    assert box.x0 == pytest.approx(50 - left, abs=0.3) and box.y1 == pytest.approx(50 + top, abs=0.3)


def test_surface_symbol_all_around():
    h = g.H
    spec = g.normalize_surface({"value": "Ra 3.2", "all_around": True})
    assert g.describe(spec) == "√ machined, Ra 3.2, all around"
    c = ds.Canvas(100, 100)
    g.draw_surface(c, (0, 0), spec)
    ring = [it["arc"] for it in c.items if it.get("arc")]
    assert len(ring) == 1
    cx, cy, r = ring[0][:3]
    assert (cx, cy) == pytest.approx((3 * h / g.TAN60, 3 * h)) and r == pytest.approx(g.ALL_AROUND * h)


@pytest.mark.parametrize("spec,match", [
    ({"second": "Rz 4"}, "under the first"),
    ({"value": "Ra 1.6", "second": "shiny"}, "second"),
    ({"value": "Ra 1.6", "allowance": 0}, "positive"),
    ({"value": "Ra 1.6", "allowance": 1, "process": "removal_prohibited"}, "material removal"),
])
def test_surface_extras_that_are_refused(spec, match):
    with pytest.raises(ValueError, match=match):
        g.normalize_surface(spec)


# ----------------------------------------------------------------------
# datum targets
# ----------------------------------------------------------------------

def test_datum_target_specifications():
    t = g.normalize_target({"label": "a 1"})
    assert t == {"type": "target", "label": "A1", "datum": "A", "kind": "point", "size": ""}
    assert g.describe(t) == "datum target A1 (point)"
    area = g.normalize_target({"label": "B2", "kind": "area", "size": 6, "at": 0.25})
    assert (area["size"], area["at"]) == ("Ø6", 0.25) and g.describe(area) == "datum target B2 (area Ø6)"
    assert g.normalize_target({"label": "C1", "kind": "area", "size": "10x20"})["size"] == "10×20"
    for bad, match in (({"label": "A"}, "number"), ({"label": "O1"}, "number"), ({"label": "A1", "kind": "blob"},
                       "kind"), ({"label": "A1", "kind": "area"}, "needs its size"),
                       ({"label": "A1", "size": 6}, "only an area"), ({"label": "A1", "kind": "area", "size": -2},
                       "positive"), ({"label": "A1", "kind": "area", "size": "big"}, "size"),
                       ({"label": "A1", "at": 1.5}, "from 0")):
        with pytest.raises(ValueError, match=match):
            g.normalize_target(bad)


def test_datum_target_is_drawn_outside_the_view_with_an_x_on_the_surface():
    h = g.H
    t1 = g.normalize_target({"label": "A1", "at": 0.25})
    t2 = g.normalize_target({"label": "A2", "kind": "area", "size": 6, "at": 0.75})
    res = g.place_face_items([entry("t1", t1, [-40, -15], [40, -15], [0, -1]),
                              entry("t2", t2, [-40, -15], [40, -15], [0, -1])], BOUNDS)
    assert res["placed"]["t1"]["anchor"] == pytest.approx([-20, -15])  # where it was put
    assert res["placed"]["t2"]["anchor"] == pytest.approx([20, -15])
    assert not res["boxes"]["t1"].overlaps(res["boxes"]["t2"])
    for key, spec in (("t1", t1), ("t2", t2)):
        c = ds.Canvas(1, 1)
        g.draw_face_item(c, spec, res["placed"][key])
        circle = [it["arc"] for it in c.items if it.get("arc")]
        assert len(circle) == 1 and circle[0][2] == pytest.approx(g.TARGET_RADIUS * h)
        assert circle[0][1] == pytest.approx(-15 - g.BAND_GAP - g.TARGET_RADIUS * h)
        body = g.items_box(g._drawn(spec, res["placed"][key], h, body_only=True))
        assert body.y1 <= -15 - g.BAND_GAP + 1e-6  # the circle stays clear of the view
        texts = [it["text"] for it in c.items if it["kind"] == "text"]
        assert texts == ([spec["label"], "Ø6"] if spec["size"] else [spec["label"]])
        assert not any(it.get("fill") for it in c.items)  # no arrowhead: the leader ends at the X


def test_unequally_disposed_profile_and_common_zone():
    spec = g.normalize_frame({"characteristic": "profile_surface", "tolerance": 0.3, "unequal": 0.1,
                              "datums": "A"}, False)
    assert spec["unequal"] == 0.1 and g.describe(spec) == "|⌓|0.3 Ⓤ 0.1|A|"
    c = ds.Canvas(100, 100)
    g.draw_frame(c, g.local((0, 0)), 0.0, 0.0, 0.0, spec)
    assert [it["text"] for it in c.items if it["kind"] == "text"] == ["0.3", "U", "0.1", "A"]
    zero = g.normalize_frame({"characteristic": "profile_line", "tolerance": 0.3, "unequal": 0}, False)
    assert g.describe(zero) == "|⌒|0.3 Ⓤ 0|"
    cz = g.normalize_frame({"characteristic": "flatness", "tolerance": 0.05, "common_zone": True}, False)
    assert g.describe(cz) == "|⏥|0.05 CZ|"
    c = ds.Canvas(100, 100)
    w = g.draw_frame(c, g.local((0, 0)), 0.0, 0.0, 0.0, cz)
    assert [it["text"] for it in c.items if it["kind"] == "text"] == ["0.05", "CZ"]
    plain = g.normalize_frame({"characteristic": "flatness", "tolerance": 0.05}, False)
    assert w > g.frame_size(plain)[0]
    for bad, match in (({"characteristic": "flatness", "tolerance": 0.3, "unequal": 0.1}, "profile"),
                       ({"characteristic": "profile_line", "tolerance": 0.3, "unequal": 0.4}, "between 0"),
                       ({"characteristic": "profile_line", "tolerance": 0.3, "unequal": 0.15}, "half"),
                       ({"characteristic": "profile_line", "tolerance": 0.3, "unequal": "x"}, "outside")):
        with pytest.raises(ValueError, match=match):
            g.normalize_frame(bad, False)
