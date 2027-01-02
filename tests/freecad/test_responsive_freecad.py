"""Large and slow models in the web app: parts used several times are meshed and sent once, what did not change
is not done again, and while FreeCAD recomputes the app answers, says what it computes and can be stopped."""

import json
import threading
import time

import pytest

from openfillet.llm.http import CancelToken
from openfillet.scene.signature import first_signature, geometry_signature
from openfillet.scene.tessellate import get_scene
from openfillet.tools import recompute as rc
from openfillet.tools.recompute import Activity
from openfillet.web.service import StoreError

from test_web_freecad import plate_step, web  # noqa: F401


def chain(doc, n):
    """A block with ``n`` holes, each a feature on the one before."""
    block = doc.addObject("Part::Box", "Block")
    block.Length, block.Width, block.Height = 100, 100, 10
    at = block
    for i in range(n):
        drill = doc.addObject("Part::Cylinder", "Drill%d" % i)
        drill.Radius, drill.Height = 2, 60
        drill.Placement.Base = (10 + i % 8 * 10, 10 + i // 8 * 10, -10)
        cut = doc.addObject("Part::Cut", "Cut%d" % i)
        cut.Base, cut.Tool = at, drill
        at = cut
    doc.recompute()
    return at


def links(App, doc, n=6):
    """A cylinder shown by ``n`` links and a box shown by one."""
    pin, plate = doc.addObject("Part::Cylinder", "Pin"), doc.addObject("Part::Box", "Plate")
    out = []
    for i in range(n + 1):
        link = doc.addObject("App::Link", "Link%d" % i)
        link.LinkedObject = plate if i == 0 else pin
        link.Placement = App.Placement(App.Vector(20 * i, 5, 0), App.Rotation(App.Vector(1, 0, 0), 30 * i))
        out.append(link)
    pin.Visibility = plate.Visibility = False
    doc.recompute()
    return pin, plate, out


def volumes(doc):
    return {o.Name: round(o.Shape.Volume, 6) for o in doc.Objects if hasattr(o, "Shape") and not o.Shape.isNull()}


def untouched(doc):
    return not [o.Name for o in doc.Objects if "Touched" in o.State or o.MustExecute]


class StopAfter(CancelToken):
    """Stop, pressed while the ``n``-th feature is computed."""

    def __init__(self, activity, n):
        super().__init__()
        self.activity, self.n = activity, n

    @property
    def cancelled(self):
        return self.activity._done >= self.n


def build(svc, pid, make):
    """A project's model, made with FreeCAD directly and saved as a version."""
    rt = svc._rt(pid)

    def job():
        doc = rt.ctx.active_doc()
        make(doc)
        doc.recompute()
        svc.backend.save()
        svc._record_version(rt, "command", "Built")

    svc.in_project(rt, job)


# ---------------------------------------------------------------------- what is meshed, sent and measured

def test_links_share_their_geometry_and_only_the_changed_part_is_sent(App, doc, ctx):
    pin, plate, objs = links(App, doc)
    scene = get_scene(ctx)
    payload = scene.payload()
    assert len(payload["objects"]) == 7 and len(payload["geometries"]) == 2
    for link in objs:  # each where FreeCAD has it
        box, real = scene.object(link.Name).bounds(), link.Shape.copy()
        real.tessellate(0.01)
        b = real.BoundBox
        assert box == pytest.approx((b.XMin, b.YMin, b.ZMin, b.XMax, b.YMax, b.ZMax), abs=0.05), link.Name
    assert get_scene(ctx) is scene  # nothing changed: nothing is meshed
    known = {o.mesh_key() for o in scene.objects}

    plate.Height = 25
    doc.recompute()
    changed = get_scene(ctx)
    assert changed.key != scene.key and len(changed.payload(known)["geometries"]) == 1
    assert changed.object("Link3").geometry is scene.object("Link3").geometry
    known.update(o.mesh_key() for o in changed.objects)
    objs[2].Placement.Base = (1, 2, 3)  # moved only
    moved = get_scene(ctx)
    assert moved.key != changed.key and moved.payload(known)["geometries"] == {}
    assert moved.object("Link2").matrix[3] == 1


def test_signature_sees_every_change(App, doc, ctx):
    pin, plate, objs = links(App, doc)
    seen = [geometry_signature(ctx, doc)]
    assert geometry_signature(ctx, doc) == seen[0]
    for change in (lambda: setattr(pin, "Radius", 3), lambda: setattr(plate, "Width", 12),
                   lambda: setattr(objs[1].Placement, "Base", App.Vector(0, 0, 9)), lambda: doc.removeObject("Link6")):
        change()
        doc.recompute()
        seen.append(geometry_signature(ctx, doc))
    assert len(set(seen)) == 5
    get_scene(ctx)  # a mesh on the shapes changes nothing
    assert geometry_signature(ctx, doc) == seen[-1]


def test_a_history_made_by_0_6_goes_on(web, plate_step, monkeypatch, App):  # noqa: F811
    svc, worker, provider, new_service = web
    monkeypatch.setattr(type(svc.backend), "geometry_signature", lambda self, ctx: first_signature(ctx.active_doc()))
    pid = svc.create_project("Old")["id"]
    build(svc, pid, lambda doc: doc.addObject("Part::Box", "Box"))
    for length in ("20 mm", "30 mm"):
        svc.run_command(pid, "set_property", {"object": "Box", "property": "Length", "value": length})
    svc.undo(pid)
    before = svc.history(pid)
    assert before["can_undo"] and before["can_redo"]
    App.closeDocument(svc._runtimes[pid].doc_name)
    svc.shutdown()
    monkeypatch.undo()

    again = new_service()
    again.mesh(pid)  # opens the model
    after = again.history(pid)
    assert after["can_redo"] and len(after["versions"]) == len(before["versions"]), after
    assert again.redo(pid)["redone"] == 1
    assert again._rt(pid).ctx.active_doc().Objects[0].Length.Value == 30


# ---------------------------------------------------------------------- recomputing

def test_one_feature_at_a_time_gives_the_same_model(App, doc, ctx):
    rc.watch(App)
    last = chain(doc, 8)
    block = doc.getObject("Block")
    block.Height = 12
    doc.recompute()
    want = volumes(doc)
    block.Height = 10
    doc.recompute()
    activity = Activity()
    with activity.doing("x", CancelToken()):
        rc.note_from(activity)
        block.Height = 12
        rc.recompute(doc, activity)
        seen = activity.snapshot()
        assert seen["total"] == seen["done"] == 9 and seen["feature"] == last.Label and seen["can_stop"]
    assert volumes(doc) == want and untouched(doc) and doc.recompute() == 0
    assert activity.snapshot() == {"running": False}


def test_a_failing_feature_is_reported_as_by_a_plain_recompute(App, doc, ctx, run):
    chain(doc, 4)
    fillet = doc.addObject("Part::Fillet", "Fillet")
    fillet.Base, fillet.Edges = doc.getObject("Cut3"), [(1, 1.0, 1.0)]
    after = doc.addObject("Part::Cut", "After")
    after.Base, after.Tool = fillet, doc.getObject("Drill0")
    doc.recompute()
    before = volumes(doc)
    plain = run.raw("set_property", object="Fillet", property="Edges", value=[[1, 900.0, 900.0]])
    ctx.activity = Activity()
    with ctx.activity.doing("x", CancelToken()):
        stepwise = run.raw("set_property", object="Fillet", property="Edges", value=[[1, 900.0, 900.0]])
    assert plain.is_error and stepwise.text == plain.text
    assert volumes(doc) == before


@pytest.mark.parametrize("reached", [0, 1, 5])
def test_stop_brings_the_model_back_without_computing_all_of_it(App, doc, ctx, run, reached):
    rc.watch(App)
    chain(doc, 12)
    before, undo = volumes(doc), list(doc.UndoNames)
    ctx.activity = Activity()
    with ctx.activity.doing("x", StopAfter(ctx.activity, reached)):
        res = run.raw("set_property", object="Block", property="Height", value="15 mm")
    assert res.is_error and "stopped" in res.text
    assert doc.getObject("Block").Height.Value == 10 and volumes(doc) == before
    assert list(doc.UndoNames) == undo and untouched(doc) and doc.recompute() == 0
    assert len(rc._watcher.names) <= reached + 2 < 13  # (what was computed, and once more the same)
    run("set_property", object="Block", property="Height", value="15 mm")  # and it goes on as usual
    assert doc.getObject("Cut11").Shape.Volume == pytest.approx(before["Cut11"] * 1.5, rel=1e-6)


def test_stop_leaves_links_and_what_was_touched_before_alone(App, doc, ctx, run):
    rc.watch(App)
    last = chain(doc, 6)
    link = doc.addObject("App::Link", "Shown")
    link.LinkedObject = last
    doc.recompute()
    before = volumes(doc)
    waiting = doc.addObject("Part::Sphere", "Waiting")  # not computed yet
    ctx.activity = Activity()
    with ctx.activity.doing("x", StopAfter(ctx.activity, 3)):
        assert run.raw("set_property", object="Block", property="Height", value="15 mm").is_error
    doc.recompute()
    assert {k: v for k, v in volumes(doc).items() if k != "Waiting"} == before and waiting.Shape.Volume > 0


# ---------------------------------------------------------------------- the web app

def slow_project(svc, n):
    pid = svc.create_project("Slow")["id"]
    build(svc, pid, lambda doc: chain(doc, n))
    return pid, svc._rt(pid)


def test_the_app_answers_during_a_change_and_stop_takes_it_back(web):  # noqa: F811
    svc, worker, provider, new_service = web
    pid, rt = slow_project(svc, 24)
    doc = rt.ctx.active_doc()
    before, versions = volumes(doc), len(svc.history(pid)["versions"])
    seen, longest, over = [], [0.0], threading.Event()

    def page():  # asks as progress.js does, and presses Stop once a few features are done
        pressed, last = False, time.time()
        while not over.is_set():
            p = svc.progress(pid)
            longest[0], last = max(longest[0], time.time() - last), time.time()
            if p["running"]:
                seen.append(p)
                if p["done"] >= 3 and not pressed:
                    pressed = svc.stop(pid)
            time.sleep(0.005)

    thread = threading.Thread(target=page)
    thread.start()
    with pytest.raises(StoreError, match="stopped") as err:
        svc.run_command(pid, "set_property", {"object": "Block", "property": "Height", "value": "12 mm"})
    over.set()
    thread.join()
    assert err.value.status == 422
    names = {p["feature"] for p in seen}
    assert len(names) >= 2 and 25 in {p["total"] for p in seen}, seen
    assert seen[-1]["what"] == "Taking the change back" and not seen[-1]["can_stop"], seen[-1]
    assert volumes(doc) == before and len(svc.history(pid)["versions"]) == versions
    assert svc.progress(pid) == {"running": False} and not svc.stop(pid)
    # the same change, not stopped, is one version; undo takes it back
    assert svc.run_command(pid, "set_property", {"object": "Block", "property": "Height", "value": "12 mm"})["changed"]
    assert len(svc.history(pid)["versions"]) == versions + 1
    assert svc.undo(pid)["undone"] == 1
    assert volumes(svc._rt(pid).ctx.active_doc()) == before


def test_mesh_requests_get_what_they_lack(web):  # noqa: F811
    svc, worker, provider, new_service = web
    pid = svc.create_project("Pins")["id"]
    build(svc, pid, lambda doc: [doc.addObject("Part::" + kind, kind) for kind in ("Cylinder", "Box")])
    first = svc.mesh(pid)
    assert svc.mesh(pid) is first and len(json.loads(first.body)["geometries"]) == 2
    svc.run_command(pid, "set_property", {"object": "Box", "property": "Height", "value": "12 mm"})
    second = svc.mesh(pid, first.etag)
    assert second.etag != first.etag and len(json.loads(second.body)["geometries"]) == 1
