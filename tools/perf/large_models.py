"""Time the web app on large generated models, with a real FreeCAD behind it.

    python tools/perf/large_models.py [--sizes 50,200,1000] [--slow 25] [--joints] [--no-browser] [--json FILE]

Run it with a Python that can import FreeCAD (see CONTRIBUTING.md). For every size it makes an assembly of that
many parts, about a fifth of them different from each other and the rest screws, nuts, washers and pins that are
used again and again; ``--slow N`` adds one part with N features in a row. Each model runs in a process of its
own, one after the other, through the same service and HTTP server as the app. The browser figures need
Playwright for node; without a graphics card Chromium draws in software, so they compare versions of the
viewer and say little about the speed on a real computer.

It is a tool for measuring, not a test: nothing runs it automatically. docs/performance.md has the results.
"""

from __future__ import annotations

import argparse
import json
import os
import resource
import subprocess
import sys
import tempfile
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)


def import_freecad():
    for folder in (os.environ.get("FREECAD_LIB", ""), os.path.join(sys.prefix, "lib")):
        if folder and os.path.isdir(folder) and folder not in sys.path:
            sys.path.append(folder)
    import FreeCAD

    return FreeCAD


# ---------------------------------------------------------------------- the models

def bracket(Part, V, i):
    """A plate with a boss, holes and rounded corners; every ``i`` gives another one."""
    w, d, h = 30 + i % 7 * 2, 24 + i % 5 * 2, 6 + i % 3
    s = Part.makeBox(w, d, h)
    s = s.makeFillet(3, [e for e in s.Edges if abs(e.tangentAt(e.FirstParameter).z) > 0.99])
    s = s.fuse(Part.makeCylinder(7, h + 8 + i * 0.01, V(w / 2, d / 2, 0)))
    for x, y in ((5, 5), (w - 5, 5), (5, d - 5), (w - 5, d - 5)):
        s = s.cut(Part.makeCylinder(1.7, h, V(x, y, 0)))
    return s.cut(Part.makeCylinder(4, h + 20, V(w / 2, d / 2, -1)))


def hexagon(Part, V, across, height, z=0.0):
    import math

    pts = [V(across / math.sqrt(3) * math.cos(k * math.pi / 3), across / math.sqrt(3) * math.sin(k * math.pi / 3), z)
           for k in range(7)]
    return Part.Face(Part.makePolygon(pts)).extrude(V(0, 0, height))


def hardware(Part, V):
    head = Part.makeCylinder(2.75, 3, V(0, 0, 0))
    head = head.makeFillet(0.3, [e for e in head.Edges if len(e.Vertexes) == 1 and e.Vertexes[0].Z > 2])
    screw = head.fuse(Part.makeCylinder(1.5, 16, V(0, 0, -16))).cut(hexagon(Part, V, 2.5, 2, 1.5)).removeSplitter()
    nut = hexagon(Part, V, 5.5, 2.4).cut(Part.makeCylinder(1.5, 2.4))
    washer = Part.makeCylinder(3.5, 0.5).cut(Part.makeCylinder(1.6, 0.5))
    pin = Part.makeCylinder(2, 12)
    pin = pin.makeChamfer(0.3, [e for e in pin.Edges if len(e.Vertexes) == 1])
    return [("Screw", screw), ("Nut", nut), ("Washer", washer), ("Pin", pin)]


def build_assembly(App, doc, n, joints):
    """``n`` parts in an assembly, as add_part makes them: hidden sources and links to them."""
    import Part

    from openfillet.tools import assembly_api as api

    V = App.Vector
    asm = api.create(doc, "Machine")
    plate = doc.addObject("Part::Box", "Plate")  # the parameter that is changed
    plate.Length, plate.Width, plate.Height = 400, 400, 8
    different = max(4, n // 5)
    sources = [plate]
    for i in range(different - 1):
        o = doc.addObject("Part::Feature", "Bracket%d" % i)
        o.Shape = bracket(Part, V, i)
        sources.append(o)
    small = []
    for name, shape in hardware(Part, V):
        o = doc.addObject("Part::Feature", name)
        o.Shape = shape
        small.append(o)
    links = []
    per_row = max(1, int(round(n ** 0.5)))
    for i in range(n):
        src = sources[i] if i < different else small[i % 4]
        link = asm.newObject("App::Link", src.Name + "_%d" % i)
        link.LinkedObject = src
        if i:
            link.Placement = App.Placement(V(i % per_row * 48, i // per_row * 42, 20), App.Rotation(V(0, 0, 1), i * 15 % 360))
        links.append(link)
    for o in sources + small:
        o.Visibility = False
    if api.has_solver(asm):
        api.ground(asm, links[0])
        if joints:  # every part fixed to the plate, as add_joint leaves them
            doc.recompute()
            for link in links[1:]:
                api.fix_in_place(asm, links[0], link)
    doc.recompute()
    return "Plate", "Height", ["8.5 mm", "9 mm"]


def build_slow(App, doc, n):
    V = App.Vector
    base = doc.addObject("Part::Box", "Block")
    base.Length, base.Width, base.Height = 300, 300, 20
    at = base
    for i in range(n):
        tool = doc.addObject("Part::Cylinder", "Drill%d" % i)
        tool.Radius, tool.Height = 4, 60
        tool.Placement.Base = V(20 + i % 20 * 13, 20 + i // 20 * 13, -10)
        cut = doc.addObject("Part::Cut", "Cut%d" % i)
        cut.Base, cut.Tool = at, tool
        at = cut
    doc.recompute()
    return "Block", "Height", ["21 mm", "22 mm"]


# ---------------------------------------------------------------------- measuring

class Heartbeat:
    """How long the other threads of the process (the web server's) get no turn."""

    def __init__(self):
        self.beats = []
        threading.Thread(target=self.run, daemon=True).start()

    def run(self):
        while True:
            self.beats.append(time.perf_counter())
            time.sleep(0.005)

    def longest(self, a, b):
        x = [a] + [t for t in list(self.beats) if a < t < b] + [b]
        return max(q - p for p, q in zip(x, x[1:]))


def rss_mb():
    with open("/proc/self/statm") as fh:
        return int(fh.read().split()[1]) * resource.getpagesize() / 1e6


def measure(kind, n, joints, browser):
    App = import_freecad()
    from openfillet.config import Profile, Settings
    from openfillet.web.server import make_server
    from openfillet.web.service import FreeCADBackend, FreeCADWorker, ProjectService
    from openfillet.web.store import ProjectStore

    root = tempfile.mkdtemp(prefix="openfillet-perf-")
    store = ProjectStore(root)
    project = store.create("%s %d" % (kind, n), "", "")
    doc = App.newDocument("Build")
    t = time.perf_counter()
    target, prop, values = build_slow(App, doc, n) if kind == "slow" else build_assembly(App, doc, n, joints)
    r = {"model": kind, "n": n, "joints": joints, "freecad": ".".join(App.Version()[:3]),
         "build_s": time.perf_counter() - t}
    doc.saveAs(store.model_path(project.id))
    App.closeDocument(doc.Name)
    r["file_mb"] = os.path.getsize(store.model_path(project.id)) / 1e6

    worker = FreeCADWorker()
    worker.bind()
    settings = Settings(profiles=[Profile.from_preset("ollama")])
    settings.active_profile = settings.profiles[0].id
    svc = ProjectService(store, FreeCADBackend(), worker, settings_loader=lambda: settings)
    beat = Heartbeat()
    pid = project.id

    def timed(name, fn):
        t0 = time.perf_counter()
        out = fn()
        t1 = time.perf_counter()
        r[name + "_s"] = t1 - t0
        r[name + "_stall_s"] = beat.longest(t0, t1)
        return out

    memory = rss_mb()
    timed("open", lambda: svc.tree(pid))  # opens the document, makes the history's first version, reads the tree
    view = timed("view", lambda: svc.mesh(pid))
    r["view_mb"] = len(view.body) / 1e6
    timed("gzip", view.gzipped)
    r["view_gzip_mb"] = len(view.gzipped()) / 1e6
    r["triangles"] = json.loads(view.body)["triangles"]
    timed("view_again", lambda: svc.mesh(pid))
    timed("open_again", lambda: (svc.worker.call(svc.backend.close_document, svc._rt(pid).doc_name), svc.tree(pid)))
    svc.mesh(pid)
    timed("context", lambda: svc.in_project(svc._rt(pid), lambda: svc.backend.describe(svc._rt(pid).ctx)))

    parts = {}
    for name in ("save", "thumbnail", "geometry_signature"):  # where an edit's time goes
        fn = getattr(svc.backend, name)

        def wrapped(*a, _fn=fn, _name=name, **k):
            t0 = time.perf_counter()
            try:
                return _fn(*a, **k)
            finally:
                parts[_name] = parts.get(_name, 0.0) + time.perf_counter() - t0
        setattr(svc.backend, name, wrapped)
    timed("edit", lambda: svc.run_command(pid, "set_property", {"object": target, "property": prop, "value": values[0]}))
    r["edit_parts_s"] = dict(parts)
    timed("edit_view", lambda: svc.mesh(pid))
    timed("edit_tree", lambda: svc.tree(pid))
    timed("undo", lambda: svc.undo(pid))
    timed("undo_view", lambda: svc.mesh(pid))
    r["memory_mb"] = rss_mb() - memory

    if browser:
        httpd = make_server(svc, "127.0.0.1", 0)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        base = "http://127.0.0.1:%d" % httpd.server_address[1]
        sys.path.insert(0, os.path.join(ROOT, "tests"))
        from test_web_viewer import NODE, node_env

        proc = subprocess.Popen([NODE, os.path.join(ROOT, "tools", "perf", "large_models.js"), base, pid,
                                 json.dumps({"object": target, "property": prop, "value": values[1]})],
                                env=node_env(), stdout=subprocess.PIPE, text=True)
        try:
            worker.run(until=lambda: proc.poll() is not None, poll=0.02)
            r["browser"] = json.loads(proc.communicate(timeout=60)[0].strip().splitlines()[-1])
        finally:
            if proc.poll() is None:
                proc.kill()
        httpd.shutdown()
    return r


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--sizes", default="50,200,1000")
    p.add_argument("--slow", type=int, default=25, help="features of the slow part (0: leave it out)")
    p.add_argument("--joints", action="store_true", help="fix every part with a joint")
    p.add_argument("--no-browser", action="store_true")
    p.add_argument("--json", help="also write the figures to this file")
    p.add_argument("--one", help=argparse.SUPPRESS)
    a = p.parse_args()
    if a.one:
        kind, n = a.one.split(":")
        print("RESULT " + json.dumps(measure(kind, int(n), a.joints, not a.no_browser)))
        return
    jobs = ["assembly:%d" % int(s) for s in a.sizes.split(",") if s.strip()] + (["slow:%d" % a.slow] if a.slow else [])
    results = []
    for job in jobs:
        # as a module: FreeCAD's start-up removes names such as ``time`` from the main module
        start = "import sys; sys.path.insert(0, %r); import large_models; large_models.main()" % os.path.dirname(
            os.path.abspath(__file__))
        cmd = [sys.executable, "-c", start, "--one", job] + ["--joints"] * a.joints + ["--no-browser"] * a.no_browser
        out = subprocess.run(cmd, stdout=subprocess.PIPE, text=True).stdout
        line = next((x for x in out.splitlines() if x.startswith("RESULT ")), None)
        if line is None:
            print("%s failed:\n%s" % (job, out[-3000:]))
            continue
        results.append(json.loads(line[7:]))
        print(json.dumps(results[-1], indent=1, default=str), flush=True)
    if a.json:
        with open(a.json, "w") as fh:
            json.dump(results, fh, indent=1)


if __name__ == "__main__":
    main()
