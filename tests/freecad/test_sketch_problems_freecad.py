"""Conflicting and redundant constraints of a sketch are reported, with a real FreeCAD: in the object
details the model reads, in the properties panel, and when trimming or offsetting the sketch fails."""

import pytest

CASES = [
    # the second Distance, what the solver finds, its index for the tools, its number in the panel
    pytest.param(20.0, "conflicting", [1, 2], "Conflicting constraints: 2, 3", id="conflicting"),
    pytest.param(10.0, "redundant", [2], "Redundant constraints: 3", id="redundant"),
]


def _sketch(doc, App, second):
    """A horizontal line 0 crossed by line 1, and a line 2 with two Distance constraints (1 and 2)."""
    import Part
    import Sketcher

    sk = doc.addObject("Sketcher::SketchObject", "Sketch")
    for a, b in (((0, 0), (20, 0)), ((10, -5), (10, 5)), ((0, 20), (10, 20))):
        sk.addGeometry(Part.LineSegment(App.Vector(a[0], a[1], 0), App.Vector(b[0], b[1], 0)))
    sk.addConstraint(Sketcher.Constraint("Horizontal", 0))
    sk.addConstraint(Sketcher.Constraint("Distance", 2, 10.0))
    sk.addConstraint(Sketcher.Constraint("Distance", 2, second))
    doc.recompute()
    return sk


@pytest.mark.parametrize("second, kind, indices, status", CASES)
def test_details_give_the_indices_edit_sketch_takes(doc, run, App, second, kind, indices, status):
    sk = _sketch(doc, App, second)
    details = run("get_object_details", object="Sketch")["sketch"]
    assert {k: details[k] for k in ("conflicting", "redundant", "malformed") if k in details} == {kind: indices}
    assert all(details["constraints"][i]["type"] == "Distance" for i in indices)
    fixed = run("edit_sketch", sketch="Sketch", delete_constraints=[indices[-1]])
    assert kind not in fixed and sk.solve() == 0
    assert [c.Type for c in sk.Constraints] == ["Horizontal", "Distance"]


@pytest.mark.parametrize("second, kind, indices, status", CASES)
def test_properties_panel_numbers_them_as_freecad_does(doc, App, second, kind, indices, status):
    from openfillet.scene.properties import object_properties

    sections = object_properties(_sketch(doc, App, second))["sections"]
    assert [r["value"] for s in sections for r in s["rows"] if r["name"] == "Status"] == [status]


@pytest.mark.parametrize("tool, args", [
    ("trim_sketch", {"point": [15, 0], "geometry": 0}),
    ("trim_sketch", {"point": [5, 0], "geometry": 0, "mode": "split"}),
    ("offset_sketch", {"distance": 1, "direction": "left", "geometry": [0]}),
])
@pytest.mark.parametrize("second, kind, indices, status", CASES)
def test_edits_of_a_sketch_with_problems(doc, run, App, second, kind, indices, status, tool, args):
    sk = _sketch(doc, App, second)
    bad = run.raw(tool, sketch="Sketch", **args)
    assert bad.is_error and "could not be solved before" in bad.text, bad.text
    assert "%s constraints %s" % (kind, indices) in bad.text
    # the edit is undone, so the indices in the message fit the sketch
    assert [c.Type for c in sk.Constraints] == ["Horizontal", "Distance", "Distance"] and len(sk.Geometry) == 3
    run("edit_sketch", sketch="Sketch", delete_constraints=[indices[-1]])
    run(tool, sketch="Sketch", **args)


@pytest.mark.parametrize("second, kind, words", [
    (20.0, "conflicting", "Distance 10, Distance 20"), (10.0, "redundant", "Distance 10")])
def test_an_edit_that_causes_the_problem_names_the_constraints(doc, App, second, kind, words):
    from openfillet.tools.registry import ToolError
    from openfillet.tools.sketch_edit_tools import _check_solved

    with pytest.raises(ToolError) as err:
        _check_solved(_sketch(doc, App, second), "trimming", {})
    assert str(err.value) == "after trimming the sketch cannot be solved (%s constraints: %s)" % (kind, words)
