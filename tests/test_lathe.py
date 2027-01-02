"""Lathe programs: planning the cuts of a profile (openfillet.cam.turning), writing them for a control, reading them
back and turning the stock with them on a grid (openfillet.cam.lathe)."""

import math
import re

import pytest

from openfillet.cam import lathe, machine, turning
from openfillet.cam.turning import Contour, Elem, Options, Part, Thread, Turret


def contour(text):
    """'0/20 -2/24 H5:-37/40': z/diameter points; H and C a hollow or round arc of that radius to the point."""
    c = None
    for word in text.split():
        kind, radius, z, d = re.match(r"(?:([HC])([\d.]+):)?(-?[\d.]+)/([\d.]+)", word).groups()
        z, r = float(z), float(d) / 2
        if c is None:
            c = Contour((z, r))
        elif kind:
            (z0, r0), q = c.end, float(radius)
            dz, dr = z - z0, r - r0
            n = math.hypot(dz, dr)
            h = math.sqrt(max(0.0, q * q - n * n / 4)) / n * (1 if kind == "C" else -1)
            c.elems.append(Elem(z, r, (z0 + dz / 2 - h * dr, r0 + dr / 2 + h * dz), kind == "H"))
        else:
            c.elems.append(Elem(z, r))
    return c


def make(outer, bore=None, through=True, threads=(), stock=None, tube=0.0, material="steel", post="fanuc", tools=(), back="auto",
         options=None, **program):
    """(plan, texts, moves, check) of a part given by its contours."""
    o = contour(outer)
    part = Part(-o.end[0], o, contour(bore) if bore else None, bool(bore) and through, None, list(threads))
    stock = (stock or 2 * max(e.u for e in o.elems) + 2) / 2.0
    opts = Options(material, stock, tube / 2.0, back=back, **(options or {}))
    plan = turning.plan(part, opts, Turret(tools))
    texts = [lathe.post(lathe.Program("Part", post, s.operations, stock, **program)) for s in plan.setups]
    moves = [lathe.parse(t) for t in texts]
    return plan, texts, moves, lathe.verify(plan.setups, moves, part, stock, tube / 2.0, opts.back_allowance)


def labels(plan, i=0):
    return [o.label for o in plan.setups[i].operations]


SHAFT = "0/18 -1.5/21 -12/21 -20/26 -26/26 H4:-30/34 -30/40 -31/42 -48/42"


def test_contours():
    c = contour(SHAFT)
    assert [e.cw for e in c.elems if e.centre] == [True]
    r, _, sweep = turning.arc_angles((-26, 13), c.elems[4])
    assert r == pytest.approx(4) and sweep == pytest.approx(-math.pi / 2)
    there = turning.from_other_end(turning.from_other_end(c, 48), 48)
    assert there.start == pytest.approx(c.start) and [(e.z, e.u) for e in there.elems] == [
        pytest.approx((e.z, e.u)) for e in c.elems]
    ball = turning.quartered(contour("-5/0 C5:-5.001/0.1"))  # short: one piece
    assert len(ball.elems) == 1


def test_hull_and_valleys():
    h, valleys = turning.hull(contour("0/20 -10/20 -10/14 -14/14 -14/30 -20/30 -25/24 -40/24"))
    assert [(e.z, 2 * e.u) for e in h.elems] == [(-10, 20), (-14, 20), (-14, 30), (-20, 30), (-40, 30)]
    groove, side = valleys
    assert (groove.front, groove.back, groove.level, groove.floor, groove.open) == (-10, -14, 10, 7, False)
    assert side.open and (side.front, side.back, side.floor) == (-20, -40, 12)


def test_a_recess_in_a_face_is_left_out_and_said():
    plan, _, _, check = make("0/20 -10/20 -12/24 -8/30 -8/40 -30/40", stock=42)
    assert any("recess in the face" in w and "face grooving" in w for w in plan.warnings)
    assert not check.gouges and not check.crashes


@pytest.mark.parametrize("post", lathe.POSTS)
@pytest.mark.parametrize("units", ["mm", "inch"])
def test_a_shaft_comes_out_right_on_every_control(post, units):
    plan, texts, moves, check = make(SHAFT, post=post, units=units)
    assert plan.warnings == [] and check.texts() == [] and check.parted
    assert labels(plan) == ["Face", "Rough the outside", "Finish the outside", "Part off at Z-48"]
    assert ("G71 P10 Q20" in texts[0]) is (post == "fanuc")
    finish = [m for m in moves[0] if m.comp == 42 and m.kind == "feed"]
    assert any(m.centre and m.length == pytest.approx(2 * math.pi, abs=0.01) for m in finish)
    # the programmed contour is the part's, whatever the control and units
    assert any(m.r1 == pytest.approx(21, abs=0.002) and m.z1 == pytest.approx(-31, abs=0.002) for m in finish)


def test_fanuc_form():
    _, texts, _, _ = make(SHAFT, number=1234)
    lines = texts[0].splitlines()
    assert lines[:2] == ["%", "O1234 (PART)"] and lines[-2:] == ["M30", "%"]
    assert "G50 S3000" in lines and "G96 S200 M3" in lines and "T0101" in lines
    i = lines.index("G71 P10 Q20 U0.4 W0.1 F0.25")
    assert lines[i - 1].startswith("G71 U") and lines[i + 1] == "N10 G0 G42 X18."  # the first block moves X only
    assert lines[i + 2] == "G1 Z0. F0.1" and "G2 X34. Z-30. R4." in lines and "G70 P10 Q20" in lines
    words = [w for line in lines if not line.startswith(("(", "O", "%")) for w in re.findall(r"[XZUWRF]-?[\d.]+", line)]
    assert words and all("." in w for w in words)  # a number without a point is microns to some controls


def test_linuxcnc_form():
    _, texts, _, _ = make(SHAFT, post="linuxcnc", change_at=(120.0, 80.0))
    assert "G18 G7 G90 G40 G80 G97 G95" in texts[0] and "T1 M6 G43" in texts[0] and "G96 D3000 S200 M3" in texts[0]
    assert texts[0].count("G0 X120 Z80") == 4 and "G28" not in texts[0] and texts[0].endswith("M2\n")
    with pytest.raises(ValueError, match="fanuc only"):
        make(SHAFT, post="linuxcnc", canned=True)
    with pytest.raises(ValueError, match="written for fanuc"):
        make(SHAFT, post="grbl")


def test_cycles_and_moves_cut_the_same():
    a = make(SHAFT)
    b = make(SHAFT, canned=False)
    assert "G71" not in b[1][0] and b[3].texts() == []
    ta, tb = lathe.times(a[2][0])[0], lathe.times(b[2][0])[0]
    assert ta == pytest.approx(tb, rel=0.05)


def test_bushing_from_bar_and_from_tube():
    plan, texts, _, check = make("0/36 -2/40 -30/40 -31/38", "0/26 -1/24 -31/24")
    assert plan.warnings == [] and check.texts() == [] and check.parted
    assert labels(plan) == ["Face", "Rough the outside", "Drill D23 to Z-40.909", "Rough the bore", "Finish the bore",
                            "Finish the outside", "Part off at Z-31"]
    assert "G41" in texts[0] and re.search(r"G71 P30 Q40 U-0\.4|G71 P\d+ Q\d+ U-0\.4", texts[0])
    plan, _, _, check = make("0/36 -2/40 -30/40 -31/38", "0/24 -31/24", stock=42, tube=24)
    assert check.texts() == [] and not [x for x in labels(plan) if "bore" in x or "Drill" in x]


def test_grooves_outside_and_inside():
    plan, _, moves, check = make("0/30 -10/30 -10/25 -14/25 -14/30 -24/30 -24/26 -27/26 -27/30 -40/30",
                                 "0/20 -12/20 -12/24 -15/24 -15/20 -40/20", stock=32)
    assert check.texts() == [] and len([x for x in labels(plan) if "groove" in x]) == 3
    assert [w for w in plan.warnings if "R0.2" in w]
    cuts = [m for m in moves[0] if "GROOVE AT Z-10 TO Z-14" in m.label and m.kind == "feed"]
    assert min(m.r1 for m in cuts) == pytest.approx(12.5) and min(m.z1 for m in cuts) == pytest.approx(-14)
    assert max(m.z1 for m in cuts) == pytest.approx(-12)  # the chuck-side corner of a 2 mm tool
    plan, _, _, check = make("0/30 -10/30 -10/5 -11/5 -11/30 -40/30", stock=32)
    assert any("not cut: no tool 1 mm wide or less reaches 12.5 mm" in w for w in plan.warnings) and check.left


@pytest.mark.parametrize("outer, bore", [
    ("0/44 -24/44 -24/36 -27/36 -27/50 -50/50", None),  # a groove as wide as the tool, against a shoulder
    ("0/32 -3/48 -23/48 -23/44 -35/44 -35/46 -47/46 -47/52 -60/52", None),  # a step in the floor
    ("0/60 -20/60 -20/38 -23/38 -23/48 -32/48 -32/60 -50/60", None),  # a groove in a groove
    ("0/50 -40/50", "0/12 -13/12 -13/14 -15/14 -15/12 -40/12"),  # the tool's shank just fits the bore
])
def test_grooves_beside_steps_and_in_tight_bores(outer, bore):
    plan, _, _, check = make(outer, bore)
    assert check.texts() == [] and [x for x in labels(plan) if "groove" in x]
    assert not [w for w in plan.warnings if "not cut" in w or "cannot follow" in w]


def test_a_shape_no_flat_tool_follows_is_said():
    plan, _, _, check = make("0/40 -10/40 -15/30 -20/40 -50/40", stock=42)
    assert any("cannot follow its shape and leaves up to" in w for w in plan.warnings)
    assert check.left and not check.gouges and not check.crashes
    plan, _, _, _ = make("0/40 -20/40 -20/24 -40/24", back="part_off")
    assert any("leaves steps in it" in w for w in plan.warnings)


def test_thread_with_and_without_a_groove():
    relief = "0/21 -1.5/24 -30/24 -30/20.5 -35/20.5 -35/32 -50/32"
    t = Thread("M24x2", -1.5, -30, 12.0, 10.773, 2.0)
    plan, texts, moves, check = make(relief, threads=[t])
    assert check.texts() == []
    assert "G76 P020060 Q100 R0.05" in texts[0] and re.search(r"G76 X21\.546 Z-32\.5 P1227 Q\d+ F2\.", texts[0])
    passes = [m for m in moves[0] if m.kind == "thread"]
    depths = [12.0 - m.r0 for m in passes]
    assert depths == sorted(depths) and depths[-1] == pytest.approx(1.227, abs=1e-3) and len(depths) >= 8
    assert all(m.f == 2.0 and m.z0 > 4.0 for m in passes)  # far enough in front to be up to speed
    for post, word in (("haas", r"G92 X21\.546 Z-32\.5 F2\."), ("linuxcnc", r"G33 Z-32\.5 K2")):
        _, texts, _, check = make(relief, threads=[t], post=post)
        assert re.search(word, texts[0]) and check.texts() == []
    plan, texts, _, check = make("0/21 -1.5/24 -30/24 -30/32 -50/32", threads=[t])
    assert check.texts() == [] and "G76 P021060" in texts[0] and "Z-28.5 P1227" in texts[0]
    assert any("no groove to run out in: full thread ends at Z-26.5" in w for w in plan.warnings)


def test_threads_that_are_not_cut_are_said():
    shoulder = "0/36 -10/36 -10/24 -40/24 -40/36 -60/36"
    plan, _, _, _ = make(shoulder, threads=[Thread("M24x2", -10, -40, 12.0, 10.773, 2.0)])
    assert any("thread M24x2: not cut: the tool needs" in w for w in plan.warnings)
    plan, _, _, _ = make("0/24 -40/24", threads=[Thread("M24x2", 0, -40, 12.0, 10.773, 2.0, left_hand=True)])
    assert any("left-hand: not cut" in w for w in plan.warnings) and "Thread M24x2" not in labels(plan)


def test_internal_thread():
    t = Thread("M30x2", -1.5, -22, 27.835 / 2, 15.0, 2.0, internal=True)
    plan, texts, _, check = make("0/46 -40/46", "0/30.8 -1.5/27.835 -22/27.835 -22/31 -27/31 -27/25 -40/25", threads=[t])
    assert check.texts() == [] and re.search(r"G76 X30\. Z-24\.5 P1082", texts[0])


def test_second_setup():
    plan, texts, moves, check = make("0/20 -25/20 -25/36 -40/36 -41/34 -41/24 -60/24 -61/22")
    assert plan.back == "second_setup" and len(texts) == 2 and check.texts() == []
    assert plan.setups[0].hold.startswith("the bar D38, sticking out at least 47 mm")
    assert "soft jaws on the finished D" in plan.setups[1].hold
    assert labels(plan, 1) == ["Face", "Rough the outside", "Finish the outside"]
    # a small chamfer is left to the parting tool
    plan, _, _, check = make("0/20 -25/20 -25/36 -40/36 -41/34")
    assert plan.back == "part_off" and check.texts() == [] and check.parted


def test_stock_surfaces_stay_as_supplied():
    plan, _, moves, check = make("0/30 -20/30 -20/38 -21/40 -80/40", stock=40, back="as_supplied")
    assert check.texts() == [] and "Part off" not in " ".join(labels(plan))
    assert min(m.z1 for m in moves[0]) > -23
    with pytest.raises(turning.PlanError, match="nothing of it is left to hold"):
        make("0/30 -20/30", stock=40, back="as_supplied")


def test_what_cannot_be_planned():
    for kw, why in (({"stock": 30}, "larger than the D30 stock"), ({"tube": 10}, "the part is solid"),
                    ({"material": "hardwood"}, "no turning speeds"), ({"back": "x"}, "back is one of")):
        with pytest.raises(turning.PlanError, match=why):
            make(SHAFT, **kw)
    with pytest.raises(turning.PlanError, match="no parting tool reaches"):
        make("0/100 -20/100", back="part_off")
    plan, _, _, _ = make("0/100 -20/100")
    assert plan.back == "second_setup" and any("left behind the tools for the chuck" in w for w in plan.warnings)


def test_tools_of_the_lathe():
    own = [{"number": 2, "kind": "rough turning", "nose_radius": 1.2}, {"number": 4, "kind": "finish turning", "nose_radius": 0.8},
           {"number": 6, "kind": "parting", "width": 2, "reach": 25}]
    turret = Turret(own)
    part = Part(40.0, contour("0/18 -2/22 -20/22 H0.5:-20.5/23 -20.5/30 -30/30 -30/26 -33/26 -33/30 -40/30"))
    plan = turning.plan(part, Options("steel", 16.0), turret)
    assert [o.tool.number for o in plan.setups[0].operations] == [2, 2, 4, 1, 6]
    assert list(turret.missing) == [1] and "grooving tool 3 mm wide" in turret.missing[1]
    assert any("R0.5 comes out with the finishing tool's nose radius R0.8" in w for w in plan.warnings)


def test_surface_roughness_sets_the_finishing_feed():
    _, rough, _, _ = make(SHAFT, options={"ra": 3.2})
    _, fine, _, _ = make(SHAFT, options={"ra": 0.4})
    assert "G1 Z0. F0.202" in rough[0] and "G1 Z0. F0.071" in fine[0]  # sqrt(32 x 0.4 x Ra)


def edited(change, **kw):
    """The check of a shaft's program after ``change`` of its text."""
    o = contour(SHAFT)
    part = Part(48.0, o)
    plan = turning.plan(part, Options("steel", 22.0), Turret())
    text = lathe.post(lathe.Program("Part", "fanuc", plan.setups[0].operations, 22.0))
    new = change(text)
    assert new != text
    return lathe.verify(plan.setups, [lathe.parse(new)], part, 22.0, 0.0, 1.0)


def test_the_check_finds_a_wrong_program():
    deep = edited(lambda t: t.replace("G1 X21. Z-1.5", "G1 X20.6 Z-1.5"))
    assert deep.gouges and "0.2 mm too deep into the outside" in deep.gouges[0]
    left = edited(lambda t: t.replace("G70 P10 Q20\n", ""))
    assert left.left and "leaves up to" in left.left[0] and not left.gouges
    # without compensation the nose leaves the slopes too high
    bare = edited(lambda t: t.replace("G0 G42", "G0"))
    assert bare.left and not bare.gouges
    crash = edited(lambda t: t.replace("(PART OFF AT Z-48)", "(PART OFF AT Z-48)\nT0202\nG0 X30. Z-40."))
    assert any("at rapid speed" in c for c in crash.crashes)
    short = edited(lambda t: t.replace("G1 X-0.4 F0.03\n", ""))
    assert not short.parted and "not parted off" in " ".join(short.left)


def test_times():
    moves = [lathe.Move("feed", 0, 10, -100, 10, 1, f=0.2, rpm=1000), lathe.Move("dwell", 0, 0, 0, 0, 1, seconds=1.5)]
    assert lathe.times(moves)[0] == pytest.approx(30 + 1.5 + lathe.TOOL_CHANGE_TIME)
    face = lathe.Move("feed", 0, 50, 0, 0, 1, f=0.2, css=200, cap=3000)
    fixed = lathe.Move("feed", 0, 50, 0, 0, 1, f=0.2, rpm=200000 / (math.pi * 100))
    assert 0 < face.time() < fixed.time()  # it speeds up towards the middle, to its cap


def test_program_text_is_safe():
    plan, _, _, _ = make(SHAFT)
    text = lathe.post(lathe.Program("Wéird (name) ;G0 X0", "fanuc", plan.setups[0].operations, 22.0))
    assert text.splitlines()[1] == "O1001 (WEIRD NAME G0 X0)" and text.isascii()


def test_preview():
    plan, _, moves, _ = make("0/36 -2/40 -30/40 -31/38", "0/26 -1/24 -31/24")
    part = Part(31.0, contour("0/36 -2/40 -30/40 -31/38"), contour("0/26 -1/24 -31/24"), True)
    s = plan.setups[0]
    svg = lathe.svg(moves[0], {o.tool.number: o.tool for o in s.operations}, part, s, 21.0, title="A & B")
    assert svg.startswith("<svg") and svg.count("<polygon") == 2 and "A &amp; B" in svg and "T1 rough turning" in svg


def lathe_entry(**kw):
    return dict({"type": "lathe", "controller": "fanuc"}, **kw)


def test_a_saved_lathe_is_checked():
    m = machine.check_machine("L", lathe_entry(max_rpm=2500, tools=[{"number": 3, "kind": "parting", "width": 3, "reach": 20},
                                                                  {"number": 1, "kind": "rough turning"}],
                                               start_lines=["M10"], catcher_out=73, catcher_in=74))
    assert [t["number"] for t in m["tools"]] == [1, 3]
    text = machine.sample(m, "L")
    assert "G50 S2500" in text and "\nM10\n" in text and "M73" in text and "T0303" in text
    for bad, why in (({"travel": [1, 1, 1]}, "a lathe has no travel"), ({"controller": "grbl"}, "controller is one of fanuc"),
                     ({"tools": [{"number": 1, "kind": "end mill"}]}, "a lathe's tool is one of"),
                     ({"tools": [{"number": 1, "kind": "grooving"}]}, "give the grooving tool's width"),
                     ({"tools": [{"number": 1, "kind": "drill", "diameter": 5, "width": 2}]}, "a drill tool has no width"),
                     ({"tools": [{"number": 101, "kind": "threading"}]}, "between 1 and 99"),
                     ({"catcher_out": 73}, "two M codes"), ({"catcher_out": 30, "catcher_in": 31}, "another meaning"),
                     ({"controller": "haas", "canned_cycles": True}, "written out as moves"),
                     ({"controller": "linuxcnc", "program_number": 5}, "no program numbers"),
                     ({"start_lines": ["G1 X5"]}, "not allowed")):
        with pytest.raises(ValueError, match=why):
            machine.check_machine("L", lathe_entry(**bad))


def test_default_lathe_beside_the_default_mill():
    data = {"default": "M", "default_lathe": "L", "machines": {"M": {"controller": "grbl"}, "L": lathe_entry()}}
    assert machine.check(data) == data
    with pytest.raises(ValueError, match="under default_lathe"):
        machine.check(dict(data, default="L"))
    with pytest.raises(ValueError, match="not a lathe in the file"):
        machine.check(dict(data, default_lathe="M"))
