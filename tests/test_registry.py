import pytest

from openfillet.llm.types import ToolCall
from openfillet.tools import ToolContext, ToolError, ToolOutput, ToolRegistry, build_registry
from openfillet.tools.registry import SchemaError, array, boolean, enum, integer, num, object_schema, string, validate
from openfillet.llm.types import ImageBlock

SCHEMA = object_schema(
    {
        "kind": enum("k", ["box", "cylinder"]),
        "size": num("s", minimum=0),
        "count": integer("c", default=1),
        "flag": boolean("f"),
        "name": string("n"),
        "edges": array({"type": "string"}, "e"),
        "point": array({"type": "number"}, "p", minItems=3, maxItems=3),
        "items": array({"type": "object", "properties": {"a": num("a")}, "required": ["a"]}, "i"),
    },
    required=["kind"],
)


def test_coercions():
    out = validate(SCHEMA, {
        "kind": "Box", "size": "12.5", "flag": "true", "name": 7, "edges": "Edge1",
        "point": "[1, 2, 3]", "items": '[{"a": "2"}]',
    }, "")
    assert out == {"kind": "box", "size": 12.5, "count": 1, "flag": True, "name": "7", "edges": ["Edge1"],
                   "point": [1, 2, 3], "items": [{"a": 2.0}]}


@pytest.mark.parametrize("args,msg", [
    ({}, "missing required"),
    ({"kind": "sphere"}, "must be one of"),
    ({"kind": "box", "size": -1}, ">= 0"),
    ({"kind": "box", "count": 1.5}, "integer"),
    ({"kind": "box", "flag": "maybe"}, "true or false"),
    ({"kind": "box", "point": [1, 2]}, "at least 3"),
    ({"kind": "box", "bogus": 1}, "unknown parameter"),
    ({"kind": "box", "items": [{}]}, "missing required"),
])
def test_validation_errors(args, msg):
    with pytest.raises(SchemaError) as exc:
        validate(SCHEMA, args, "")
    assert msg in str(exc.value)


def test_execute_formats_results_and_errors():
    reg = ToolRegistry()

    @reg.tool("ok", "returns data", {"x": num("x")}, required=["x"])
    def ok(ctx, a):
        return {"double": a["x"] * 2}

    @reg.tool("img", "returns an image", {})
    def img(ctx, a):
        return ToolOutput("look", [ImageBlock("DATA")])

    @reg.tool("fail", "expected failure", {})
    def fail(ctx, a):
        raise ToolError("nope")

    @reg.tool("crash", "unexpected failure", {})
    def crash(ctx, a):
        raise RuntimeError("boom")

    ctx = ToolContext()
    r = reg.execute(ToolCall("1", "ok", {"x": "2"}), ctx)
    assert not r.is_error and r.text == '{"double": 4.0}'
    r = reg.execute(ToolCall("2", "img", {}), ctx)
    assert r.text == "look" and r.images[0].data == "DATA"
    r = reg.execute(ToolCall("3", "fail", {}), ctx)
    assert r.is_error and r.text == "Error: nope"
    r = reg.execute(ToolCall("4", "crash", {}), ctx)
    assert r.is_error and "RuntimeError: boom" in r.text and "Traceback" in r.text
    r = reg.execute(ToolCall("5", "missing", {}), ctx)
    assert r.is_error and "unknown tool" in r.text
    r = reg.execute(ToolCall("6", "ok", {}, raw_arguments='{"x":', parse_error="tool input is not valid JSON"), ctx)
    assert r.is_error and "valid JSON" in r.text


def test_portable_schema_guard():
    reg = ToolRegistry()
    with pytest.raises(ValueError):
        reg.tool("bad", "union type", {"x": {"type": ["string", "number"]}})(lambda c, a: None)
    with pytest.raises(ValueError):
        reg.tool("bad2", "free-form object", {"x": {"type": "object"}})(lambda c, a: None)


def test_builtin_registry_is_portable():
    reg = build_registry()
    names = reg.names()
    assert len(names) == len(set(names))
    for required in ("get_document_info", "create_sketch", "extrude", "boolean", "fillet", "measure", "run_python",
                     "capture_view", "export_file"):
        assert required in names
    assert reg.get("run_python").risky
    # capture_view renders on the server without a GUI; set_view needs a view the user looks at
    assert not reg.get("capture_view").requires_gui and reg.get("set_view").requires_gui
    names = [s.name for s in reg.specs(gui_available=False)]
    assert "capture_view" in names and "set_view" not in names
    reg2 = build_registry(disabled=["run_python"])
    assert "run_python" not in reg2


def test_wrong_constraint_arguments_are_refused_before_freecad_sees_them():
    from openfillet.tools.sketch_tools import CONSTRAINT_FORMS, CONSTRAINT_TYPES, check_constraint_args

    assert set(CONSTRAINT_FORMS) == set(CONSTRAINT_TYPES)
    check_constraint_args("DistanceX", [-1, 1, 0, 1, 20])
    check_constraint_args("Horizontal", [0])
    for kind, args in (("DistanceX", [-1, 1, 0, 20]), ("Coincident", [0, 1, 1]), ("Radius", []), ("Equal", [0])):
        with pytest.raises(ToolError, match=r"%s does not take .* use \[g" % kind):
            check_constraint_args(kind, args)
