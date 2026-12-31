"""Joint limits, edit_joint, motion studies and exploded views without FreeCAD: argument checks, the step
and frame bookkeeping, clearance, and the GIF encoder."""

import math
import struct
from types import SimpleNamespace

import pytest

from openfillet.agent.context import _limits_text
from openfillet.agent.toolsets import GROUPS
from openfillet.scene.gif import encode_gif, frame_sheet, lzw_encode, palette_for
from openfillet.tools import ToolError, build_registry
from openfillet.tools import assembly_api as api
from openfillet.tools.assembly_motion import (
    _ranges,
    angle_diff,
    board_gap,
    board_plan,
    flat_turn,
    frame_steps,
    increments,
    min_clearance,
    study_values,
)
from openfillet.tools.assembly_tools import (
    _check_coupling,
    _joint_values,
    _limit_args,
    _outside_limits,
    find_interferences,
)

from test_assembly import Box

# ----------------------------------------------------------------------
# registry and wiring
# ----------------------------------------------------------------------


def test_new_tools_are_registered_and_grouped():
    reg = build_registry()
    for name, mutates in (("edit_joint", True), ("motion_study", False), ("explode_assembly", True)):
        tool = reg.get(name)
        assert tool is not None and tool.mutates is mutates and tool.category == "assembly" and not tool.risky
        assert name in GROUPS["assemblies"][1]  # deferred with the other assembly tools in the lean set
    joint_types = reg.get("add_joint").parameters["properties"]["type"]["enum"]
    assert {"screw", "belt", "gears", "rack_pinion"} <= set(joint_types)
    assert api.JOINT_TYPES["screw"] == "Screw" and api.JOINT_TYPES["belt"] == "Belt"
    props = reg.get("add_joint").parameters["properties"]
    assert {"min_angle", "max_angle", "min_length", "max_length", "pitch"} <= set(props)
    # edit_joint takes the same values; their descriptions are add_joint's, not repeated
    edit = reg.get("edit_joint").parameters["properties"]
    assert {"offset", "angle", "pitch", "min_angle", "clear_limits", "suppressed", "a", "b"} <= set(edit)
    assert "description" not in edit["offset"] and edit["min_angle"]["minimum"] == -180


# ----------------------------------------------------------------------
# the parts on a board
# ----------------------------------------------------------------------

def test_explode_assembly_offers_the_board_layout():
    props = build_registry().get("explode_assembly").parameters["properties"]
    assert props["layout"]["enum"] == ["exploded", "board"] and props["layout"]["default"] == "exploded"
    assert props["board"]["type"] == "boolean" and props["collapse"]["default"] is False
    assert props["spacing"]["minimum"] == 0
    # no defaults for these two: left out, a view that is shown again keeps its own
    assert "default" not in props["spacing"] and "default" not in props["board"]


def test_parts_lie_flat_with_the_long_side_along_x():
    assert flat_turn(60, 40, 5) == ("z", False)  # a plate stays on its face
    assert flat_turn(40, 60, 5) == ("z", True)  # ... turned so that its long side runs along X
    assert flat_turn(10, 10, 50) == ("y", True)  # a shaft modelled upright lies on its side, along X
    assert flat_turn(50, 4, 20) == ("y", False)  # a rib standing on its edge falls on its side
    assert flat_turn(4, 50, 20) == ("x", True)
    assert flat_turn(4, 20, 50) == ("x", False)
    assert flat_turn(20, 20, 20) == ("z", False)  # nothing to gain: as modelled
    assert flat_turn(20, 20, 20.5) == ("z", False)  # nearly the smallest size counts too
    assert flat_turn(0, 0, 0) == ("z", False)


def overlap(a, b):
    return a[0] < b[0] + b[2] - 1e-9 and b[0] < a[0] + a[2] - 1e-9 and a[1] < b[1] + b[3] - 1e-9 \
        and b[1] < a[1] + a[3] - 1e-9


def test_board_plan_rows():
    sizes = [(60, 60), (22, 22), (50, 10)]
    gap = board_gap(sizes)
    assert gap == pytest.approx(0.2 * (60 + 22 + math.sqrt(500)) / 3)
    places, width, depth = board_plan(sizes, gap)
    # two rows: the plate and the ring at the back, the bar in front; a gap between and around them
    assert width == pytest.approx(60 + 22 + 3 * gap) and depth == pytest.approx(60 + 10 + 3 * gap)
    assert places[0] == pytest.approx((gap, depth - gap - 60))
    assert places[1] == pytest.approx((2 * gap + 60, depth - gap - 60 + (60 - 22) / 2))  # centred in its row
    assert places[2] == pytest.approx(((width - 50) / 2, gap))  # a short row is centred on the board
    assert board_gap(sizes, 3) == pytest.approx(3 * gap) and board_gap([]) == 0
    assert board_plan([], 5) == ([], 0.0, 0.0)
    # one part: the board is the part and its margin
    assert board_plan([(30, 20)], 4) == ([(4.0, 4.0)], 38.0, 28.0)


@pytest.mark.parametrize("count, gap", [(1, 2.0), (7, 0.0), (40, 3.0), (200, 1.5)])
def test_board_plan_keeps_parts_apart_and_on_the_board(count, gap):
    sizes = sorted(((10 + (i * 37) % 60, 5 + (i * 53) % 45) for i in range(count)), key=lambda s: -s[1])
    places, width, depth = board_plan(sizes, gap)
    boxes = [(x, y, w, d) for (x, y), (w, d) in zip(places, sizes)]
    for i, a in enumerate(boxes):
        assert a[0] >= gap - 1e-9 and a[1] >= gap - 1e-9
        assert a[0] + a[2] <= width - gap + 1e-9 and a[1] + a[3] <= depth - gap + 1e-9
        for b in boxes[i + 1:]:
            assert not overlap(a, b)
            if abs((a[1] + a[3] / 2) - (b[1] + b[3] / 2)) < 1e-9:  # neighbours in a row keep the gap
                assert abs(a[0] - b[0]) >= min(a[2], b[2]) + gap - 1e-9
    if count >= 40:  # a landscape board, not one long row or column
        assert 1.0 < width / depth < 2.6


def test_limit_arguments_are_checked_against_the_joint_type():
    assert _limit_args("revolute", {"min_angle": -10, "max_angle": 110}) == {"min_angle": -10.0, "max_angle": 110.0}
    assert _limit_args("cylindrical", {"max_length": 5, "max_angle": 90}) == {"max_length": 5.0, "max_angle": 90.0}
    assert _limit_args("fixed", {}) == {}
    with pytest.raises(ToolError, match="slider joint has limits min_length, max_length; min_angle does not"):
        _limit_args("slider", {"min_angle": 0})
    with pytest.raises(ToolError, match="fixed joint has no limits"):
        _limit_args("fixed", {"max_length": 3})
    with pytest.raises(ToolError, match="min_angle .110. is larger than max_angle .10."):
        _limit_args("revolute", {"min_angle": 110, "max_angle": 10})


def test_coupling_values():
    assert _joint_values("screw", {"pitch": 1.5}) == {"distance": 1.5}
    assert _joint_values("belt", {"radius": 10, "radius_b": 20}) == {"distance": 10.0, "distance2": 20.0}
    with pytest.raises(ToolError, match="screw joint needs 'pitch'"):
        _joint_values("screw", {})
    with pytest.raises(ToolError, match="pitch radii of both pulleys"):
        _joint_values("belt", {"radius": 10})
    # edit_joint: values not passed keep the joint's current ones
    joint = SimpleNamespace(Distance=SimpleNamespace(Value=12.0), Distance2=30.0)
    assert _joint_values("gears", {"radius_b": 40}, current=joint) == {"distance": 12.0, "distance2": 40.0}
    assert _joint_values("angle", {}, current=joint) == {}


def test_gears_and_belt_are_refused_on_freecad_1_0(monkeypatch):
    import sys

    for version, refused in ((["1", "0", "0"], True), (["1", "1", "0"], False), (["26", "3"], False)):
        monkeypatch.setitem(sys.modules, "FreeCAD", SimpleNamespace(Version=lambda v=version: v))
        for jtype in ("gears", "belt"):
            if refused:
                with pytest.raises(ToolError, match="need FreeCAD 1.1"):
                    _check_coupling(None, jtype, None, None)
            else:
                _check_coupling(None, jtype, None, None)


def test_gear_couplings_are_found_for_the_motion_study_refusal(monkeypatch):
    from openfillet.tools import assembly_motion

    driven = SimpleNamespace(t="Revolute", on=True)
    belt = SimpleNamespace(t="Belt", on=True)
    off = SimpleNamespace(t="Gears", on=False)
    screw = SimpleNamespace(t="Screw", on=True)
    monkeypatch.setattr(api, "joints", lambda asm: [driven, belt, off, screw])
    monkeypatch.setattr(api, "joint_type", lambda j: j.t)
    monkeypatch.setattr(api, "is_active", lambda j: j.on)
    assert assembly_motion._gear_couplings(None, driven) == [belt]


def test_position_outside_limits():
    assert _outside_limits({"angle": 45.0}, {"min_angle": 0.0, "max_angle": 90.0}) == ""
    assert "outside its limits (0 to 90)" in _outside_limits({"angle": 120.0}, {"min_angle": 0.0, "max_angle": 90.0})
    assert "length (-3 mm)" in _outside_limits({"length": -3.0}, {"min_length": 0.0})
    assert _limits_text({"min_angle": -10.0, "max_angle": 110.0, "max_length": 50.0}) == \
        "angle -10..110 deg, length ..50 mm"


def test_limit_kinds_and_reading_them():
    assert api.limit_kinds("Revolute") == ["min_angle", "max_angle"]
    assert api.limit_kinds("Slider") == ["min_length", "max_length"]
    assert api.limit_kinds("Cylindrical") == ["min_length", "max_length", "min_angle", "max_angle"]
    assert api.limit_kinds("Fixed") == []
    joint = SimpleNamespace(JointType="Revolute", EnableLengthMin=True, EnableLengthMax=False, EnableAngleMin=True,
                            EnableAngleMax=False, LengthMin=1.0, LengthMax=2.0, AngleMin=SimpleNamespace(Value=-5.0),
                            AngleMax=90.0)
    assert api.get_limits(joint) == {"min_angle": -5.0}  # a revolute joint's length limits don't count
    api.set_limit(joint, "max_angle", 100)
    api.set_limit(joint, "min_angle", None)
    assert api.get_limits(joint) == {"max_angle": 100.0}
    assert api.get_limits(SimpleNamespace(JointType="Revolute")) == {}  # FreeCAD without limits


# ----------------------------------------------------------------------
# motion study bookkeeping
# ----------------------------------------------------------------------


def test_study_values_and_increments():
    assert study_values(0, 110, 11)[::5] == [0, 50, 100]
    assert len(study_values(-10, 10, 4)) == 5
    assert increments(0, 40, 15) == pytest.approx([40 / 3.0, 80 / 3.0, 40])
    assert increments(10, 10, 15) == [10]
    assert increments(0, -30, 15) == [-15, -30]


def test_angle_diff_wraps():
    assert angle_diff(10, 350) == pytest.approx(20)
    assert angle_diff(-170, 170) == pytest.approx(20)
    assert angle_diff(90, 0) == pytest.approx(90)
    assert angle_diff(0, 90) == pytest.approx(-90)


def test_frame_steps_spread_and_keep_the_first_collision():
    assert frame_steps(12, 0) == []
    assert frame_steps(12, 4) == [0, 4, 8, 12]
    assert frame_steps(12, 4, extra=[5]) == [0, 5, 8, 12]  # the collision replaces the nearest inner frame
    assert frame_steps(3, 10) == [0, 1, 2, 3]
    assert frame_steps(12, 1) == [12]


def test_step_ranges_text():
    assert _ranges([0, 1, 2, 5, 7, 8]) == "0-2, 5, 7-8"
    assert _ranges([4]) == "4"


def test_min_clearance_skips_touching_and_moving_pairs():
    lid = ("Lid", "Lid", Box(0, 0, 10, 10, 10, 12))
    knob = ("Knob", "Knob", Box(4, 4, 12.5, 6, 6, 14))  # moves with the lid: not measured against it
    base = ("Base", "Base", Box(0, 0, 0, 10, 10, 10))  # touches the lid
    wall = ("Wall", "Wall", Box(11.5, 0, 0, 14, 10, 20))  # 1.5 mm from the lid (the knob is 2.5 from the base)
    near = min_clearance([lid, knob], [base, wall])
    assert near == {"value": pytest.approx(1.5), "between": ["Lid", "Wall"]}
    assert min_clearance([lid], [base]) is None


def test_find_interferences_only_pairs_with_given_ids():
    items = [("A", "A", Box(0, 0, 0, 10, 10, 10)), ("B", "B", Box(5, 0, 0, 15, 10, 10)),
             ("C", "C", Box(12, 0, 0, 20, 10, 10))]
    pairs, measured = find_interferences(items, only={"C"})
    assert [(p["a"], p["b"]) for p in pairs] == [("B", "C")] and measured == 1


# ----------------------------------------------------------------------
# GIF
# ----------------------------------------------------------------------


def _lzw_decode(data, min_code_size):
    """Plain GIF LZW decoder, to check the encoder."""
    clear, end = 1 << min_code_size, (1 << min_code_size) + 1
    pos, acc, nbits, size = 0, 0, 0, min_code_size + 1
    table = None
    out = bytearray()
    prev = None
    while True:
        while nbits < size:
            acc |= data[pos] << nbits
            pos += 1
            nbits += 8
        code = acc & ((1 << size) - 1)
        acc >>= size
        nbits -= size
        if code == clear:
            table = [bytes((i,)) for i in range(clear)] + [b"", b""]
            size, prev = min_code_size + 1, None
            continue
        if code == end:
            return bytes(out)
        if prev is None:
            entry = table[code]
        elif code < len(table):
            entry = table[code]
            table.append(table[prev] + entry[:1])
        else:
            entry = table[prev] + table[prev][:1]
            table.append(entry)
        out += entry
        prev = code
        if len(table) == (1 << size) and size < 12:
            size += 1


def _gif_frames(gif):
    """(palette, [index data per frame]) of a GIF written by encode_gif."""
    assert gif[:6] == b"GIF89a" and gif[-1:] == b"\x3b"
    width, height, flags = struct.unpack("<HHB", gif[6:11])
    assert flags & 0x80
    n = 2 << (flags & 7)
    palette = [tuple(gif[13 + 3 * i:16 + 3 * i]) for i in range(n)]
    pos = 13 + 3 * n
    frames = []
    while gif[pos] != 0x3B:
        if gif[pos] == 0x21:  # extension: skip its sub-blocks
            pos += 2
            while gif[pos]:
                pos += gif[pos] + 1
            pos += 1
            continue
        assert gif[pos] == 0x2C
        pos += 10
        mcs = gif[pos]
        pos += 1
        data = bytearray()
        while gif[pos]:
            data += gif[pos + 1:pos + 1 + gif[pos]]
            pos += gif[pos] + 1
        pos += 1
        frames.append(_lzw_decode(bytes(data), mcs))
    return (width, height), palette, frames


def test_lzw_round_trip_with_table_resets():
    import random

    rnd = random.Random(3)
    for data in (b"", b"\x00", bytes(rnd.randrange(256) for _ in range(20000)), b"\x01\x02" * 5000):
        assert _lzw_decode(lzw_encode(data), 8) == data


def test_gif_frames_and_palette():
    w, h = 7, 5
    red, white, blue = (200, 30, 30), (255, 255, 255), (20, 40, 200)
    f1 = bytes(red) * (w * h)
    f2 = (bytes(white) * w + bytes(blue) * w) * 2 + bytes(red) * w
    gif = encode_gif([f1, f2], w, h, delay_ms=250)
    assert b"NETSCAPE2.0" in gif and struct.pack("<H", 25) in gif  # loops, 25 hundredths per frame
    size, palette, frames = _gif_frames(gif)
    assert size == (w, h) and len(frames) == 2
    for raw, idx in ((f1, frames[0]), (f2, frames[1])):
        assert b"".join(bytes(palette[i]) for i in idx) == raw  # few colours: exact
    with pytest.raises(ValueError):
        encode_gif([f1[:-3]], w, h)


def test_palette_reduces_many_colours_to_the_nearest():
    frame = b"".join(bytes((x, y, (x * y) % 256)) for x in range(64) for y in range(0, 256, 4))
    palette, index = palette_for([frame])
    assert len(palette) == 256
    worst = 0
    for i in range(0, len(frame), 3):
        c = tuple(frame[i:i + 3])
        p = palette[index[c]]
        worst = max(worst, max(abs(a - b) for a, b in zip(c, p)))
    assert worst < 64


def test_frame_sheet_layout():
    w, h = 4, 3
    frames = [bytes((k * 40, 0, 0)) * (w * h) for k in range(5)]
    rgb, W, H = frame_sheet(frames, w, h, columns=3, gap=2)
    assert (W, H) == (3 * w + 4 * 2, 2 * h + 3 * 2) and len(rgb) == W * H * 3
    # the second frame's first pixel, at (gap + w + gap, gap)
    x, y = 2 + w + 2, 2
    assert tuple(rgb[(y * W + x) * 3:(y * W + x) * 3 + 3]) == (40, 0, 0)
    corner = tuple(rgb[0:3])
    assert corner == (255, 255, 255)


# ----------------------------------------------------------------------
# JointDriver's transforms, with a small stand-in for FreeCAD's Placement and a "solver" that
# satisfies one Fixed joint by moving the second part
# ----------------------------------------------------------------------

class V:
    def __init__(self, x=0.0, y=0.0, z=0.0):
        self.x, self.y, self.z = float(x), float(y), float(z)

    def __add__(self, o):
        return V(self.x + o.x, self.y + o.y, self.z + o.z)

    def sub(self, o):
        return V(self.x - o.x, self.y - o.y, self.z - o.z)

    def __mul__(self, k):
        return V(self.x * k, self.y * k, self.z * k)

    def dot(self, o):
        return self.x * o.x + self.y * o.y + self.z * o.z

    @property
    def Length(self):
        return (self.x ** 2 + self.y ** 2 + self.z ** 2) ** 0.5


class R:
    def __init__(self, axis=None, angle=0.0, m=None):
        import math

        if m is not None:
            self.m = m
            return
        if axis is None:
            self.m = [[1.0, 0, 0], [0, 1.0, 0], [0, 0, 1.0]]
            return
        n = axis.Length
        x, y, z = axis.x / n, axis.y / n, axis.z / n
        c, s = math.cos(math.radians(angle)), math.sin(math.radians(angle))
        t = 1 - c
        self.m = [[t * x * x + c, t * x * y - s * z, t * x * z + s * y],
                  [t * x * y + s * z, t * y * y + c, t * y * z - s * x],
                  [t * x * z - s * y, t * y * z + s * x, t * z * z + c]]

    def multVec(self, v):
        m = self.m
        return V(m[0][0] * v.x + m[0][1] * v.y + m[0][2] * v.z, m[1][0] * v.x + m[1][1] * v.y + m[1][2] * v.z,
                 m[2][0] * v.x + m[2][1] * v.y + m[2][2] * v.z)

    def multiply(self, o):
        return R(m=[[sum(self.m[i][k] * o.m[k][j] for k in range(3)) for j in range(3)] for i in range(3)])

    def inverted(self):
        return R(m=[[self.m[j][i] for j in range(3)] for i in range(3)])


class P:
    def __init__(self, base=None, rot=None):
        self.Base, self.Rotation = base or V(), rot or R()

    def multiply(self, o):
        return P(self.Base + self.Rotation.multVec(o.Base), self.Rotation.multiply(o.Rotation))

    def inverse(self):
        ri = self.Rotation.inverted()
        return P(ri.multVec(self.Base) * -1.0, ri)

    def isSame(self, o, tol):
        d = max(abs(a - b) for ra, rb in zip(self.Rotation.m, o.Rotation.m) for a, b in zip(ra, rb))
        return self.Base.sub(o.Base).Length <= tol and d <= tol + 1e-12


def _fake_mechanism(monkeypatch):
    """A grounded base and a lid on a joint whose coordinate systems sit at (0, 0, 10) on the base and,
    on the lid, at its local (5, 0, 0) turned 180 degrees about X (opposed axes)."""
    import sys

    monkeypatch.setitem(sys.modules, "FreeCAD", SimpleNamespace(Vector=V, Placement=P, Rotation=R))
    base = SimpleNamespace(Name="Base", Placement=P())
    lid = SimpleNamespace(Name="Lid", Placement=P(V(-5, 0, 10), R(V(1, 0, 0), 180)))
    joint = SimpleNamespace(JointType="Revolute", Label="Hinge", Detach1=False, Reference1="base", Reference2="lid",
                            Placement1=P(V(0, 0, 10), R(V(0, 0, 1), 30)), Placement2=P(V(5, 0, 0), R()))
    asm = SimpleNamespace(parts=[base, lid])
    monkeypatch.setattr(api, "components", lambda a: a.parts)
    monkeypatch.setattr(api, "ref_part", lambda a, ref: base if ref == "base" else lid)
    monkeypatch.setattr(api, "global_placement_of", lambda a, p: p.Placement)
    monkeypatch.setattr(api, "set_type", lambda j, t: setattr(j, "JointType", t))

    def solve(a):
        assert joint.JointType == "Fixed"  # the lid follows the (detached) first coordinate system
        lid.Placement = base.Placement.multiply(joint.Placement1).multiply(joint.Placement2.inverse())
        return 0

    monkeypatch.setattr(api, "solve", solve)
    return asm, joint, base, lid


def test_joint_driver_turns_about_the_joint_axis_and_restores(monkeypatch):
    asm, joint, base, lid = _fake_mechanism(monkeypatch)
    start = api.joint_angle(asm, joint)
    driver = api.JointDriver(asm, joint, "angle")
    assert driver.start == pytest.approx(start) and driver.measure() == pytest.approx(start)
    before = lid.Placement
    driver.drive(start)  # holding the current value moves nothing
    assert lid.Placement.isSame(before, 1e-9) and joint.JointType == "Fixed" and joint.Detach1 is True
    for target in (start + 25, start + 100, start - 60):
        driver.drive(target)
        assert angle_diff(driver.measure(), target) == pytest.approx(0, abs=1e-9)
        # the lid turned about the joint axis: the base's coordinate system's Z through (0, 0, 10)
        jcs2 = lid.Placement.multiply(joint.Placement2)
        assert jcs2.Base.sub(V(0, 0, 10)).Length == pytest.approx(0, abs=1e-9)
    driver.restore()
    assert joint.JointType == "Revolute" and joint.Label == "Hinge" and joint.Detach1 is False
    assert joint.Placement1.isSame(P(V(0, 0, 10), R(V(0, 0, 1), 30)), 1e-12) and lid.Placement.isSame(before, 0.0)


def test_joint_driver_holds_without_solving(monkeypatch):
    """Several joints are held first and solved once: hold() sets the target, the next solve moves."""
    asm, joint, base, lid = _fake_mechanism(monkeypatch)
    driver = api.JointDriver(asm, joint, "angle")
    before = lid.Placement
    driver.hold(driver.start + 40)
    assert lid.Placement.isSame(before, 0.0) and joint.JointType == "Fixed"
    api.solve(asm)
    assert angle_diff(driver.measure(), driver.start + 40) == pytest.approx(0, abs=1e-9)
    driver.restore()
    assert joint.JointType == "Revolute" and lid.Placement.isSame(before, 0.0)


def test_motion_study_takes_more_joints():
    from openfillet.tools import build_registry

    spec = next(s for s in build_registry(()).specs(gui_available=False) if s.name == "motion_study")
    also = spec.parameters["properties"]["also"]["items"]
    assert also["required"] == ["joint", "end"] and set(also["properties"]) == {"joint", "start", "end", "relative"}


def test_joint_driver_slides_along_the_joint_axis(monkeypatch):
    asm, joint, base, lid = _fake_mechanism(monkeypatch)
    joint.JointType = "Slider"
    driver = api.JointDriver(asm, joint, "length")
    assert driver.start == pytest.approx(0, abs=1e-9)
    driver.drive(7.5)
    assert driver.measure() == pytest.approx(7.5)
    assert lid.Placement.multiply(joint.Placement2).Base.z == pytest.approx(17.5)  # along the base's +Z
    driver.drive(-4)
    assert driver.measure() == pytest.approx(-4) and lid.Placement.multiply(joint.Placement2).Base.z == \
        pytest.approx(6)
    driver.restore()
    assert joint.JointType == "Slider"


class BB:
    def __init__(self, x0, y0, z0, x1, y1, z1):
        self.XMin, self.YMin, self.ZMin, self.XMax, self.YMax, self.ZMax = x0, y0, z0, x1, y1, z1
        self.XLength, self.YLength, self.ZLength = x1 - x0, y1 - y0, z1 - z0
        self.Center = V((x0 + x1) / 2.0, (y0 + y1) / 2.0, (z0 + z1) / 2.0)
        self.DiagonalLength = V(x1 - x0, y1 - y0, z1 - z0).Length

    def united(self, o):
        return BB(min(self.XMin, o.XMin), min(self.YMin, o.YMin), min(self.ZMin, o.ZMin), max(self.XMax, o.XMax),
                  max(self.YMax, o.YMax), max(self.ZMax, o.ZMax))


def test_auto_explode_follows_the_joint_axes(monkeypatch):
    """Housing (grounded) with a bearing fixed in its bore and a shaft through the bearing, plus two
    washers on the bearing's top and a loose label: the bearing goes up out of the housing, the shaft
    down out of the bearing, the washers up in a stack, and the label away from the centre."""
    import sys

    from openfillet.tools.assembly_motion import auto_explode

    monkeypatch.setitem(sys.modules, "FreeCAD", SimpleNamespace(Vector=V, Placement=P, Rotation=R, BoundBox=BB))
    boxes = {"Housing": BB(-30, -30, 0, 30, 30, 20), "Bearing": BB(-11, -11, 12, 11, 11, 20),
             "Shaft": BB(-5, -5, -30, 5, 5, 20), "WasherA": BB(-11, -11, 20, 11, 11, 22),
             "WasherB": BB(-11, -11, 20, 11, 11, 22), "Label": BB(40, -5, 0, 50, 5, 1)}
    parts = {n: SimpleNamespace(Name=n) for n in boxes}
    shapes = {n: SimpleNamespace(BoundBox=b) for n, b in boxes.items()}
    up, down = P(V(), R()), P(V(), R(V(1, 0, 0), 180))
    joints = [("Housing", "Bearing", up), ("Bearing", "Shaft", down), ("Bearing", "WasherA", up),
              ("Bearing", "WasherB", up), ("Shaft", "WasherB", up)]
    js = [SimpleNamespace(Name="J%d" % i, a=a, b=b, pl=pl) for i, (a, b, pl) in enumerate(joints)]
    monkeypatch.setattr(api, "components", lambda a: list(parts.values()))
    monkeypatch.setattr(api, "joints", lambda a: js)
    monkeypatch.setattr(api, "is_active", lambda j: True)
    monkeypatch.setattr(api, "joint_type", lambda j: "Fixed")
    monkeypatch.setattr(api, "joint_parts", lambda a, j: (parts[j.a], parts[j.b]))
    monkeypatch.setattr(api, "jcs_global", lambda a, j, side: j.pl)
    monkeypatch.setattr(api, "grounded", lambda a: [parts["Housing"]])
    disp, how = auto_explode(None, shapes)
    z = {n: round(d.z, 6) for n, d in disp.items()}
    assert z["Housing"] == 0 and how["Housing"] == "stays (grounded)"
    assert z["Bearing"] > 8 and how["Bearing"] == "joint J0"  # out of the bore: 8 mm plus a gap
    assert disp["Bearing"].x == 0 and disp["Bearing"].y == 0
    # the shaft goes down (its centre is below the bearing's) until its top (z 20) is below the bearing (z 12)
    assert 20 + z["Shaft"] - z["Bearing"] < 12 - 1
    # the washers both go up from the bearing, one above the other, clear of each other
    a, b = sorted((z["WasherA"] - z["Bearing"], z["WasherB"] - z["Bearing"]))
    assert a > 0 and b - a >= 2
    assert how["Label"] == "radial" and disp["Label"].x > abs(disp["Label"].z) and abs(disp["Label"].y) < 1e-9


def _fake_drive(monkeypatch, joints, fixed=("Plate",)):
    """Joints as SimpleNamespace(Name, Label, t, r1, r2 (part names), z1 (z axis of side 1), z2, angle,
    Distance, Distance2) for follow_couplings."""
    import sys

    monkeypatch.setitem(sys.modules, "FreeCAD", SimpleNamespace(Vector=V, Placement=P, Rotation=R))
    parts = {}

    def part(name):
        return parts.setdefault(name, SimpleNamespace(Name=name, Label=name))

    for j in joints:
        j.Reference1, j.Reference2 = j.r1, j.r2
    monkeypatch.setattr(api, "joints", lambda asm: joints)
    monkeypatch.setattr(api, "is_active", lambda j: getattr(j, "on", True))
    monkeypatch.setattr(api, "joint_type", lambda j: j.t)
    monkeypatch.setattr(api, "grounded", lambda asm: [part(n) for n in fixed])
    monkeypatch.setattr(api, "ref_part", lambda asm, ref: part(ref))
    monkeypatch.setattr(api, "joint_parts", lambda asm, j: (part(j.r1), part(j.r2)))
    monkeypatch.setattr(api, "side_of", lambda asm, j, p: 1 if p.Name == j.r1 else 2)
    monkeypatch.setattr(api, "joint_angle", lambda asm, j: j.angle)
    monkeypatch.setattr(api, "joint_length", lambda asm, j: getattr(j, "length", 0.0))

    def jcs(asm, j, side):
        z = getattr(j, "z%d" % side)
        if isinstance(z, tuple):  # a direction: turn +Z onto it
            import math

            v = V(*z)
            cross = V(-v.y, v.x, 0.0)  # Z x v
            if cross.Length < 1e-12:
                rot = R() if v.z > 0 else R(V(1, 0, 0), 180)
            else:
                rot = R(cross, math.degrees(math.acos(max(-1.0, min(1.0, v.z / v.Length)))))
        else:
            rot = R() if z == 1 else R(V(1, 0, 0), 180)  # +Z, or turned over: -Z
        at = getattr(j, "at%d" % side, None) or getattr(j, "at", (0, 0, 0))
        return P(V(*at), rot)  # 'at' (or 'at1', 'at2' for one side): where the joint's axis is

    monkeypatch.setattr(api, "jcs_global", jcs)
    return part


def joint(name, t, r1, r2, z1=1, z2=1, angle=0.0, d1=0.0, d2=0.0, at=(0, 0, 0)):
    return SimpleNamespace(Name=name, Label=name, t=t, r1=r1, r2=r2, z1=z1, z2=z2, angle=angle, Distance=d1,
                           Distance2=d2, at=at)


def test_a_belt_turns_the_other_pulley_the_same_way(monkeypatch):
    from openfillet.tools.assembly_motion import follow_couplings

    motor = joint("Motor", "Revolute", "Plate", "Small")
    out = joint("Output", "Revolute", "Plate", "Large", angle=5.0)
    belt = joint("Belt", "Belt", "Small", "Large", d1=10, d2=20)
    _fake_drive(monkeypatch, [motor, out, belt])
    extra, info, rest = follow_couplings(None, [(motor, [0.0, 30.0, 90.0], 0.0)])
    assert [(j.Name, vals) for j, vals, _c in extra] == [("Output", [5.0, 20.0, 50.0])]
    assert info == [{"coupling": "Belt", "type": "belt", "turns": "Large", "on": "Output", "ratio": 0.5}]
    assert rest == []


def test_gears_turn_opposite_ways_whichever_way_the_joints_point(monkeypatch):
    from openfillet.tools.assembly_motion import follow_couplings

    motor = joint("Motor", "Revolute", "Plate", "Pinion")
    # the output joint has the gear on side 1 and its axis turned over; the gear marker points down too
    out = joint("Output", "Revolute", "Wheel", "Plate", z1=-1, z2=-1)
    gears = joint("Mesh", "Gears", "Pinion", "Wheel", z2=-1, d1=10, d2=30)
    _fake_drive(monkeypatch, [motor, out, gears])
    extra, info, _rest = follow_couplings(None, [(motor, [0.0, 90.0], 0.0)])
    # the wheel turns -30 degrees about +Z: about the output's -Z axis that is +30, and the wheel is
    # side 1 of the output joint, whose angle is side 2's turn: -30
    assert extra[0][1] == [pytest.approx(0.0), pytest.approx(-30.0)]
    assert info[0]["ratio"] == pytest.approx(-1 / 3.0, abs=1e-4)


def test_a_gear_train_is_followed_and_problems_are_named(monkeypatch):
    from openfillet.tools.assembly_motion import follow_couplings

    motor = joint("Motor", "Revolute", "Plate", "A")
    shafts = [joint("ShaftB", "Revolute", "Plate", "B"), joint("ShaftC", "Revolute", "Plate", "C")]
    meshes = [joint("AB", "Gears", "A", "B", d1=10, d2=20), joint("BC", "Gears", "C", "B", d1=5, d2=20)]
    idle = joint("Idle", "Belt", "X", "Y", d1=1, d2=1)
    _fake_drive(monkeypatch, [motor] + shafts + meshes + [idle])
    extra, _info, rest = follow_couplings(None, [(motor, [0.0, 80.0], 0.0)])
    turns = {j.Name: vals[-1] for j, vals, _c in extra}
    assert turns == {"ShaftB": pytest.approx(-40.0), "ShaftC": pytest.approx(160.0)}  # -40 x -(20/5)
    assert rest == [idle]
    # a coupled part with no joint to turn on, and a carrier that the study drives itself
    _fake_drive(monkeypatch, [motor, meshes[0]])
    with pytest.raises(ToolError, match="no revolute or cylindrical joint"):
        follow_couplings(None, [(motor, [0.0, 10.0], 0.0)])
    _fake_drive(monkeypatch, [motor, shafts[0], meshes[0]])
    with pytest.raises(ToolError, match="drive only one"):
        follow_couplings(None, [(motor, [0.0, 10.0], 0.0), (shafts[0], [0.0, 5.0], 0.0)])


def _planetary():
    """Sun r10 on the plate, a planet r5 on an arm (carrier) turning about the sun's axis, a ring r20
    (grounded: the belt stands in for the internal mesh, which turns the same way)."""
    return [joint("Input", "Revolute", "Plate", "Sun"), joint("ArmShaft", "Revolute", "Plate", "Arm"),
            joint("PlanetPin", "Revolute", "Arm", "Planet", angle=10.0),
            joint("SunMesh", "Gears", "Sun", "Planet", d1=10, d2=5),
            joint("RingMesh", "Belt", "Planet", "Ring", d1=5, d2=20)]


def test_a_planetary_train_turns_the_carrier_and_planet(monkeypatch):
    from openfillet.tools.assembly_motion import follow_couplings

    js = _planetary()
    _fake_drive(monkeypatch, js, fixed=("Plate", "Ring"))
    extra, info, rest = follow_couplings(None, [(js[0], [0.0, 90.0], 0.0)])
    turns = {j.Name: vals for j, vals, _c in extra}
    # ring held: the carrier turns sun x 10/(10+20); the planet turns -90 absolute, -120 on its pin
    assert turns["ArmShaft"] == [pytest.approx(0.0), pytest.approx(30.0)]
    assert turns["PlanetPin"] == [pytest.approx(10.0), pytest.approx(-110.0)]
    assert {i["coupling"]: (i["turns"], i["on"], i.get("relative_to")) for i in info} == {
        "SunMesh": ("Planet", "PlanetPin", "Arm"), "RingMesh": ("Planet", "PlanetPin", "Arm")}
    assert info[0]["ratio"] == pytest.approx(-2.0)
    assert rest == []


def test_a_planetary_train_driven_by_its_carrier_turns_the_sun(monkeypatch):
    from openfillet.tools.assembly_motion import follow_couplings

    js = _planetary() + [joint("RingFix", "Fixed", "Plate", "Ring")]  # held by a fixed joint, not grounded
    _fake_drive(monkeypatch, js)
    extra, _info, _rest = follow_couplings(None, [(js[1], [0.0, 30.0], 0.0)])
    turns = {j.Name: vals[-1] for j, vals, _c in extra}
    assert turns == {"Input": pytest.approx(90.0), "PlanetPin": pytest.approx(-110.0)}


def test_a_planetary_train_needs_something_held(monkeypatch):
    from openfillet.tools.assembly_motion import follow_couplings

    js = _planetary()
    _fake_drive(monkeypatch, js)  # the ring is free: the sun turns it, the carrier, or both
    with pytest.raises(ToolError, match="nothing holds"):
        follow_couplings(None, [(js[0], [0.0, 90.0], 0.0)])
    _fake_drive(monkeypatch, js, fixed=("Plate", "Ring", "Arm"))  # all held: the sun is locked
    with pytest.raises(ToolError, match="lock"):
        follow_couplings(None, [(js[0], [0.0, 90.0], 0.0)])
    # two inputs to a two-degree-of-freedom train (ring free) are fine: a differential
    _fake_drive(monkeypatch, js + [joint("RingBearing", "Revolute", "Plate", "Ring")])
    extra, _info, _rest = follow_couplings(None, [(js[0], [0.0, 90.0], 0.0), (js[1], [0.0, 90.0], 0.0)])
    turns = {j.Name: vals[-1] for j, vals, _c in extra}
    assert turns == {"RingBearing": pytest.approx(90.0), "PlanetPin": pytest.approx(10.0)}  # all turn as one


def test_a_stepped_planet_of_two_gears_fixed_together(monkeypatch):
    from openfillet.tools.assembly_motion import follow_couplings

    # sun r10 meshes the big step (r20) of the planet; its small step (r10, a separate part fixed to it)
    # meshes the held ring (r40): the carrier turns 1/(1 + 40/10 x 20/10) = 1/9 of the sun
    js = [joint("Input", "Revolute", "Plate", "Sun"), joint("ArmShaft", "Revolute", "Plate", "Arm"),
          joint("PlanetPin", "Revolute", "Arm", "Planet"), joint("Step", "Fixed", "Planet", "Planet2"),
          joint("SunMesh", "Gears", "Sun", "Planet", d1=10, d2=20),
          joint("RingMesh", "Belt", "Planet2", "Ring", d1=10, d2=40)]
    _fake_drive(monkeypatch, js, fixed=("Plate", "Ring"))
    extra, info, _rest = follow_couplings(None, [(js[0], [0.0, 90.0], 0.0)])
    turns = {j.Name: vals[-1] for j, vals, _c in extra}
    assert turns == {"ArmShaft": pytest.approx(10.0), "PlanetPin": pytest.approx(-40.0)}
    assert {i["coupling"]: (i["turns"], i["on"]) for i in info} == {
        "SunMesh": ("Planet", "PlanetPin"), "RingMesh": ("Planet2", "PlanetPin")}


def _stage(n, sun_joint):
    """A planetary stage: sun r10, planet r5 on carrier n's pin at (15, 0), ring r20 held."""
    return [sun_joint, joint("Carrier%dShaft" % n, "Revolute", "Plate", "Carrier%d" % n),
            joint("Pin%d" % n, "Revolute", "Carrier%d" % n, "Planet%d" % n, at=(15, 0, 0)),
            joint("SunMesh%d" % n, "Gears", "Sun%d" % n, "Planet%d" % n, d1=10, d2=5),
            joint("RingMesh%d" % n, "Belt", "Planet%d" % n, "Ring%d" % n, d1=5, d2=20)]


def test_two_planetary_stages_in_series(monkeypatch):
    from openfillet.tools.assembly_motion import follow_couplings

    # the first carrier turns the second sun, fixed to it: 1/3 x 1/3
    js = _stage(1, joint("Input", "Revolute", "Plate", "Sun1")) + _stage(2, joint("Link", "Fixed", "Carrier1",
                                                                                   "Sun2"))
    _fake_drive(monkeypatch, js, fixed=("Plate", "Ring1", "Ring2"))
    extra, _info, rest = follow_couplings(None, [(js[0], [0.0, 90.0], 0.0)])
    turns = {j.Name: vals[-1] for j, vals, _c in extra}
    assert turns == {"Carrier1Shaft": pytest.approx(30.0), "Pin1": pytest.approx(-120.0),
                     "Carrier2Shaft": pytest.approx(10.0), "Pin2": pytest.approx(-40.0)}
    assert rest == []


def test_a_sun_turning_on_another_carrier(monkeypatch):
    from openfillet.tools.assembly_motion import follow_couplings

    # the second stage's sun turns on a bearing in the first carrier, about the common axis: its mesh
    # with the second planet is relative to the second carrier
    bearing = joint("SunBearing", "Revolute", "Carrier1", "Sun2")
    js = _stage(2, bearing) + [joint("Carrier1Shaft", "Revolute", "Plate", "Carrier1")]
    _fake_drive(monkeypatch, js, fixed=("Plate", "Ring2"))
    extra, info, _rest = follow_couplings(None, [(js[-1], [0.0, 30.0], 0.0), (bearing, [0.0, 0.0], 0.0)])
    turns = {j.Name: vals[-1] for j, vals, _c in extra}
    assert turns == {"Carrier2Shaft": pytest.approx(10.0), "Pin2": pytest.approx(-40.0)}
    assert info[0]["relative_to"] == "Carrier2"
    # off the common axis the gears could not stay in mesh
    bearing.at = (15, 0, 0)
    with pytest.raises(ToolError, match="would not stay in mesh"):
        follow_couplings(None, [(js[-1], [0.0, 30.0], 0.0), (bearing, [0.0, 0.0], 0.0)])


X, Z = (1.0, 0.0, 0.0), (0.0, 0.0, 1.0)


def bevel(name, r1, r2, z1, z2, at1, at2, d1, d2):
    j = joint(name, "Gears", r1, r2, z1=z1, z2=z2, d1=d1, d2=d2)
    j.at1, j.at2 = at1, at2
    return j


@pytest.mark.parametrize("wheel_at, turn", [((0, 0, 20), -45.0), ((0, 0, -20), 45.0)])
def test_bevel_gears_at_right_angles(monkeypatch, wheel_at, turn):
    """The reported ratio is the wheel's turn per the pinion's, so its sign matches how they turn."""
    from openfillet.tools.assembly_motion import follow_couplings

    # a pinion (r 10) about X on the +X side of where the axes meet, a wheel (r 20) about Z above or below
    motor = joint("Motor", "Revolute", "Plate", "Pinion", z1=X)
    out = joint("Output", "Revolute", "Plate", "Wheel")
    mesh = bevel("Mesh", "Pinion", "Wheel", X, Z, (30, 0, 0), wheel_at, 10, 20)
    _fake_drive(monkeypatch, [motor, out, mesh])
    extra, info, _rest = follow_couplings(None, [(motor, [0.0, 90.0], 0.0)])
    assert [(j.Name, vals[-1]) for j, vals, _c in extra] == [("Output", pytest.approx(turn))]
    assert info == [{"coupling": "Mesh", "type": "gears", "turns": "Wheel", "on": "Output", "ratio": turn / 90.0}]


def test_a_bevel_differential(monkeypatch):
    from openfillet.tools.assembly_motion import follow_couplings

    # side gears on the X axis left and right, a spider gear on a pin in the carrier, above
    left = joint("LeftAxle", "Revolute", "Housing", "Left", z1=X)
    right = joint("RightAxle", "Revolute", "Housing", "Right", z1=X)
    carrier = joint("CarrierShaft", "Revolute", "Housing", "Carrier", z1=X)
    pin = joint("SpiderPin", "Revolute", "Carrier", "Spider")
    js = [left, right, carrier, pin, bevel("LeftMesh", "Left", "Spider", X, Z, (-20, 0, 0), (0, 0, 20), 10, 10),
          bevel("RightMesh", "Right", "Spider", X, Z, (20, 0, 0), (0, 0, 20), 10, 10)]
    _fake_drive(monkeypatch, js, fixed=("Housing",))
    # one wheel held, the carrier turned: the other wheel turns twice as far, the spider on its pin
    extra, info, _rest = follow_couplings(None, [(carrier, [0.0, 90.0], 0.0), (left, [0.0, 0.0], 0.0)])
    turns = {j.Name: vals[-1] for j, vals, _c in extra}
    assert turns == {"RightAxle": pytest.approx(180.0), "SpiderPin": pytest.approx(-90.0)}
    assert all(i["relative_to"] == "Carrier" for i in info)
    # going straight: both wheels with the carrier, the spider still
    extra, _info, _rest = follow_couplings(None, [(carrier, [0.0, 90.0], 0.0), (left, [0.0, 90.0], 0.0)])
    assert {j.Name: vals[-1] for j, vals, _c in extra} == {"RightAxle": pytest.approx(90.0),
                                                           "SpiderPin": pytest.approx(0.0)}
    # with nothing held the carrier alone can't say how the wheels share its turn
    with pytest.raises(ToolError, match="nothing holds"):
        follow_couplings(None, [(carrier, [0.0, 90.0], 0.0)])


def _crossed_helical(hand=None, side=5):
    """Helical gears whose axes pass ``side`` mm apart at 45 degrees: a pinion (radius 10) about X + Z
    through the origin and a wheel (radius 20) about Z on the line x = 0, y = side."""
    motor = joint("Motor", "Revolute", "Plate", "Pinion", z1=(1.0, 0.0, 1.0))
    out = joint("Output", "Revolute", "Plate", "Wheel")
    mesh = bevel("Mesh", "Pinion", "Wheel", (1.0, 0.0, 1.0), Z, (30, 0, 30), (0, side, 20), 10, 20)
    if hand:
        mesh.WormHand = hand
    return [motor, out, mesh]


@pytest.mark.parametrize("hand, side, turn", [
    (None, 5, -45.0),  # right-hand teeth: the wheel turns half the pinion's turn, backwards about +Z
    ("left", 5, 45.0),
    (None, -5, 45.0),  # the wheel on the other side of the pinion
])
def test_crossed_helical_gears(monkeypatch, hand, side, turn):
    from openfillet.tools.assembly_motion import follow_couplings

    js = _crossed_helical(hand, side)
    _fake_drive(monkeypatch, js)
    extra, info, _rest = follow_couplings(None, [(js[0], [0.0, 90.0], 0.0)])
    assert [(j.Name, vals[-1]) for j, vals, _c in extra] == [("Output", pytest.approx(turn))]
    assert info[0]["turns"] == "Wheel" and info[0]["ratio"] == pytest.approx(turn / 90.0)
    # and back: driving the wheel turns the pinion by the inverse ratio
    extra, _info, _rest = follow_couplings(None, [(js[1], [0.0, turn], 0.0)])
    assert [(j.Name, vals[-1]) for j, vals, _c in extra] == [("Motor", pytest.approx(90.0))]


def test_crossed_helical_gears_with_equal_teeth(monkeypatch):
    from openfillet.tools.assembly_motion import follow_couplings

    js = _worm_drive()  # axes crossing at right angles
    js[2].Distance = js[2].Distance2 = 10
    _fake_drive(monkeypatch, js)
    extra, _info, _rest = follow_couplings(None, [(js[0], [0.0, 90.0], 0.0)])
    assert [(j.Name, vals[-1]) for j, vals, _c in extra] == [("Output", pytest.approx(90.0))]


@pytest.mark.parametrize("wheel_at, turn", [((0, 0, 20), -45.0), ((0, 0, -20), 45.0)])
def test_hypoid_gears_turn_like_bevel_gears(monkeypatch, wheel_at, turn):
    from openfillet.tools.assembly_motion import follow_couplings

    # the right-angle bevel drive with the pinion's axis moved 5 mm off the wheel's (a hypoid drive)
    motor = joint("Motor", "Revolute", "Plate", "Pinion", z1=X)
    out = joint("Output", "Revolute", "Plate", "Wheel")
    mesh = bevel("Mesh", "Pinion", "Wheel", X, Z, (30, 5, 0), wheel_at, 10, 20)
    mesh.Hypoid = True
    _fake_drive(monkeypatch, [motor, out, mesh])
    extra, info, _rest = follow_couplings(None, [(motor, [0.0, 90.0], 0.0)])
    assert [(j.Name, vals[-1]) for j, vals, _c in extra] == [("Output", pytest.approx(turn))]
    assert info[0]["turns"] == "Wheel" and abs(info[0]["ratio"]) == pytest.approx(0.5)
    # whichever hand the teeth have
    mesh.WormHand = "left"
    extra, _info, _rest = follow_couplings(None, [(motor, [0.0, 90.0], 0.0)])
    assert [(j.Name, vals[-1]) for j, vals, _c in extra] == [("Output", pytest.approx(turn))]


def test_hypoid_gears_need_references_off_the_crossing(monkeypatch):
    from openfillet.tools.assembly_motion import follow_couplings

    motor = joint("Motor", "Revolute", "Plate", "Pinion", z1=X)
    out = joint("Output", "Revolute", "Plate", "Wheel")
    mesh = bevel("Mesh", "Pinion", "Wheel", X, Z, (0, 5, 0), (0, 0, 20), 10, 20)
    mesh.Hypoid = True
    _fake_drive(monkeypatch, [motor, out, mesh])
    with pytest.raises(ToolError, match="pass closest to each other"):
        follow_couplings(None, [(motor, [0.0, 90.0], 0.0)])


def test_belts_between_axes_at_an_angle_are_refused(monkeypatch):
    from openfillet.tools.assembly_motion import follow_couplings

    js = _crossed_helical()
    js[2].t = "Belt"
    _fake_drive(monkeypatch, js)
    with pytest.raises(ToolError, match="belts on parallel axes"):
        follow_couplings(None, [(js[0], [0.0, 90.0], 0.0)])
    js[2].at2 = (0, 0, 20)  # axes that meet
    with pytest.raises(ToolError, match="belts on parallel axes"):
        follow_couplings(None, [(js[0], [0.0, 90.0], 0.0)])


def _worm_drive(hand=None, swap=False, side=25):
    """A worm (1 start) about X on the line y = side, z = 12, and a wheel (30 teeth) about Z."""
    motor = joint("Motor", "Revolute", "Plate", "Worm", z1=X)
    out = joint("Output", "Revolute", "Plate", "Wheel")
    refs = [("Worm", X, (-15, side, 12), 1), ("Wheel", Z, (0, 0, 24), 30)]
    if swap:
        refs.reverse()
    (p1, z1, at1, d1), (p2, z2, at2, d2) = refs
    mesh = bevel("Mesh", p1, p2, z1, z2, at1, at2, d1, d2)
    if hand:
        mesh.WormHand = hand
    return [motor, out, mesh]


@pytest.mark.parametrize("hand, swap, side, turn", [
    (None, False, 25, 3.0),  # a right-hand worm on the +Y side: the wheel turns +1/30 of the worm about +Z
    ("right", True, 25, 3.0),  # the references the other way round
    ("left", False, 25, -3.0),
    (None, False, -25, -3.0),  # the worm on the other side of the wheel
])
def test_a_worm_drive(monkeypatch, hand, swap, side, turn):
    from openfillet.tools.assembly_motion import follow_couplings

    js = _worm_drive(hand, swap, side)
    _fake_drive(monkeypatch, js)
    extra, info, _rest = follow_couplings(None, [(js[0], [0.0, 90.0], 0.0)])
    assert [(j.Name, vals[-1]) for j, vals, _c in extra] == [("Output", pytest.approx(turn))]
    assert info[0]["turns"] == "Wheel" and abs(info[0]["ratio"]) == pytest.approx(round(1 / 30.0, 4))


def test_hand_is_only_for_gears():
    from openfillet.tools.assembly_tools import _check_hand

    _check_hand("gears", {"hand": "left"})
    _check_hand("belt", {})
    with pytest.raises(ToolError, match="hand of the teeth"):
        _check_hand("belt", {"hand": "left"})
    _check_hand("gears", {"hypoid": True})
    with pytest.raises(ToolError, match="hypoid gears"):
        _check_hand("belt", {"hypoid": True})


def test_placements_report_the_short_way_round():
    import math

    from openfillet.tools.fc import FreeCADContext

    def described(axis, deg):
        pl = SimpleNamespace(Base=V(1, 2, 3), Rotation=SimpleNamespace(Axis=V(*axis), Angle=math.radians(deg)))
        return FreeCADContext.describe_placement(None, pl)

    assert described((0, 0, 1), 270) == {"position": [1, 2, 3], "rotation_axis": [0, 0, -1], "rotation_angle_deg": 90}
    assert described((0, 0, 1), 120)["rotation_axis"] == [0, 0, 1]


QUARTER = 10 * math.pi / 2  # mm: a quarter turn of a pinion of pitch radius 10


def _rack_drive(fixed_rack=False):
    """A pinion (r 10) about Z at the origin and a rack along X on its +Y side (y = 12). The rack slides on
    a slider to the plate, or (fixed_rack) is grounded and the pinion rides a carriage sliding along X."""
    mesh = joint("Mesh", "RackPinion", "Rack", "Pinion", d1=10)
    mesh.at1, mesh.at2 = (0, 12, 0), (0, 0, 0)
    if fixed_rack:
        return [joint("Ways", "Slider", "Plate", "Carriage", z1=X),
                joint("Motor", "Revolute", "Carriage", "Pinion"), mesh]
    guide = joint("Guide", "Slider", "Plate", "Rack", z1=X)
    guide.length = 5.0
    return [joint("Motor", "Revolute", "Plate", "Pinion"), guide, mesh]


def test_a_pinion_moves_its_rack(monkeypatch):
    from openfillet.tools.assembly_motion import follow_couplings

    js = _rack_drive()
    _fake_drive(monkeypatch, js)
    extra, info, _rest = follow_couplings(None, [(js[0], [0.0, 90.0], 0.0)])
    # turning +90 about Z, the pinion's teeth on its +Y side move toward -X: so does the rack
    assert [(j.Name, vals[-1]) for j, vals, _c in extra] == [("Guide", pytest.approx(5.0 - QUARTER))]
    assert info == [{"coupling": "Mesh", "type": "rack_pinion", "turns": "Rack", "on": "Guide",
                     "mm_per_turn": pytest.approx(-62.8319, abs=1e-3)}]


def test_a_rack_turns_its_pinion(monkeypatch):
    from openfillet.tools.assembly_motion import follow_couplings

    js = _rack_drive()
    _fake_drive(monkeypatch, js)
    extra, info, _rest = follow_couplings(None, [(js[1], [5.0, 5.0 + 2 * QUARTER], 5.0)])
    assert [(j.Name, vals[-1]) for j, vals, _c in extra] == [("Motor", pytest.approx(-180.0))]
    assert info[0]["turns"] == "Pinion" and info[0]["on"] == "Motor"


def test_a_pinion_drives_its_carriage_along_a_fixed_rack(monkeypatch):
    from openfillet.tools.assembly_motion import follow_couplings

    js = _rack_drive(fixed_rack=True)
    _fake_drive(monkeypatch, js, fixed=("Plate", "Rack"))
    extra, _info, _rest = follow_couplings(None, [(js[1], [0.0, 90.0], 0.0)])
    # the pinion rolls along the rack: turning +90 about Z with the rack on its +Y side carries it toward +X
    assert [(j.Name, vals[-1]) for j, vals, _c in extra] == [("Ways", pytest.approx(QUARTER))]


def test_rack_problems_are_named(monkeypatch):
    from openfillet.tools.assembly_motion import follow_couplings

    js = _rack_drive()
    _fake_drive(monkeypatch, [js[0], js[2]])  # the rack has no slider
    with pytest.raises(ToolError, match="no slider joint to slide on"):
        follow_couplings(None, [(js[0], [0.0, 90.0], 0.0)])
    js[2].at1 = (20, 0, 0)  # the rack's reference level with the pinion's axis
    _fake_drive(monkeypatch, js)
    with pytest.raises(ToolError, match="which side of the pinion"):
        follow_couplings(None, [(js[0], [0.0, 90.0], 0.0)])
    js[2].at1, js[1].z1 = (0, 12, 0), Z  # the rack sliding along the pinion's axis
    _fake_drive(monkeypatch, js)
    with pytest.raises(ToolError, match="along the pinion's axis"):
        follow_couplings(None, [(js[0], [0.0, 90.0], 0.0)])


@pytest.mark.parametrize("kind", ["belt", "apex", "pitch"])
def test_a_coupling_the_study_cannot_follow_only_stops_it_when_turned(monkeypatch, kind):
    from openfillet.tools.assembly_motion import follow_couplings

    # a lid on a hinge, and elsewhere a pair the study can't follow: a belt between axes at an angle,
    # bevel gears referenced where their axes meet, or gears with no pitch radius
    hinge = joint("Hinge", "Revolute", "Plate", "Lid")
    motor = joint("Motor", "Revolute", "Plate", "Pinion", z1=X)
    out = joint("Output", "Revolute", "Plate", "Wheel")
    mesh = bevel("Mesh", "Pinion", "Wheel", X, Z, (30, 0, 0), (0, 0, 20), 10, 20)
    if kind == "belt":
        mesh.t = "Belt"
    elif kind == "apex":
        mesh.at1 = (0, 0, 0)
    else:
        mesh.Distance2 = 0.0
    _fake_drive(monkeypatch, [hinge, motor, out, mesh])
    extra, info, rest = follow_couplings(None, [(hinge, [0.0, 90.0], 0.0)])
    assert (extra, info, rest) == ([], [], [mesh])  # not turned: listed as not followed
    with pytest.raises(ToolError, match={"belt": "belts on parallel axes", "apex": "where the gears' axes meet",
                                         "pitch": "no pitch radius"}[kind]):
        follow_couplings(None, [(motor, [0.0, 90.0], 0.0)])


def test_a_driven_hinge_on_a_carrier_is_not_the_carrier_s_axis(monkeypatch):
    from openfillet.tools.assembly_motion import follow_couplings

    # a planetary train (ring held) with a cover hinged to the carrier about X, both driven at once
    sun = joint("SunShaft", "Revolute", "Plate", "Sun")
    carrier = joint("CarrierShaft", "Revolute", "Plate", "Carrier")
    pin = joint("PlanetPin", "Revolute", "Carrier", "Planet", at=(15, 0, 0))
    ring = joint("RingShaft", "Revolute", "Plate", "Ring")
    cover = joint("CoverHinge", "Revolute", "Carrier", "Cover", z1=X)
    js = [sun, carrier, pin, ring, cover, joint("SunPlanet", "Gears", "Sun", "Planet", d1=5, d2=10),
          joint("PlanetRing", "Belt", "Planet", "Ring", d1=10, d2=25)]
    _fake_drive(monkeypatch, js)
    held = [(sun, [0.0, 90.0], 0.0), (ring, [0.0, 0.0], 0.0)]
    alone = {j.Name: vals[-1] for j, vals, _c in follow_couplings(None, held)[0]}
    assert alone == {"CarrierShaft": pytest.approx(15.0), "PlanetPin": pytest.approx(-37.5)}
    both = {j.Name: vals[-1] for j, vals, _c in follow_couplings(None, held + [(cover, [0.0, 30.0], 0.0)])[0]}
    assert both == alone
