"""Record the capability films: short films of the real app, each showing one thing OpenFillet does.

Like ``make_demo.py``, everything shown is the real app with a real FreeCAD and the real analysis programs
(CalculiX and Gmsh, OpenFOAM, the ``dynamics`` solver, PrusaSlicer); only the model is scripted. The
conversations are in ``capabilities_model.py``: fixed sequences of real tool calls, some of which read the
previous results the way a model would. Each film

1. starts the scripted model and the app's engine (FreeCAD running ``openfillet serve --managed``) with a
   fresh projects folder,
2. drives the page in Chromium with Playwright (``capabilities.js``): a new project, the film's requests
   typed into the chat, and what a person would look at (the result on the part, the timeline of a
   motion, a file's preview, the Simulations list),
3. checks what the page said (the numbers the captions claim came from the engines), so a film of
   something that went wrong is not written,
4. composes the film with ``make_demo.py``'s compositor: the window, the pointer and its clicks, a
   caption per step, a title card and an end card; waiting and typing play faster.

It writes ``docs/demo/capabilities/<film>.mp4`` (1920 x 1080, H.264) and ``<film>.png`` (a poster).

Needs what ``make_demo.py`` needs, plus for the films that use them: CalculiX (``ccx``) and Gmsh on the
PATH, OpenFOAM (``--openfoam PREFIX`` or ``OPENFILLET_OPENFOAM``) and PrusaSlicer. Run from the repository
root:

    python3 tools/demo/make_capabilities.py --list
    python3 tools/demo/make_capabilities.py [--only FILM ...] [--freecad PATH] [--keep DIR]
    python3 tools/demo/make_capabilities.py --rehearse --only FILM   # every step once, fast, no film
    python3 tools/demo/make_capabilities.py --compose DIR            # compose again from a kept recording

Watch every film before committing it.
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(ROOT, "tools", "screenshots"))

import capabilities_model as films  # noqa: E402
import make_demo  # noqa: E402

OUT_DEFAULT = os.path.join(ROOT, "docs", "demo", "capabilities")
PROFILE_NAME = "Replay, no AI model"  # shown in the header's model picker as "Default: ..."
INK, MUTED, ACCENT = make_demo.INK, make_demo.MUTED, make_demo.ACCENT
DISCLOSURE = ("Recorded in the real app with FreeCAD and the real solvers.",
              "No AI model is used: the replies are a scripted replay, and every number in them comes from the solvers.")


def log(text):
    print(text, flush=True)


def record(film, freecad, work, node, quick=False):
    """Run one film in the app and keep the screencast in work/raw. Returns the timeline."""
    import make_screenshots

    raw, data = os.path.join(work, "raw"), os.path.join(work, "projects")
    for d in (raw, data):
        shutil.rmtree(d, ignore_errors=True)
        os.makedirs(d)
    config = os.path.join(work, "config.json")
    spec = os.path.join(work, "film.json")
    with open(spec, "w", encoding="utf-8") as fh:
        json.dump({"window": make_demo.WINDOW, "quick": quick, "actions": film["actions"]}, fh)
    films.install()
    if not quick:
        films.paced_streaming()
    with films.ScriptedModelServer() as model:
        model.write_config(config, name=PROFILE_NAME)
        engine, url = make_screenshots.start_engine(freecad, config, data, os.path.join(work, "engine.log"))
        try:
            subprocess.run([node, os.path.join(HERE, "capabilities.js"), url, raw, spec], check=True, timeout=3600)
        finally:
            engine.stop(timeout=15)
    with open(os.path.join(raw, "timeline.json"), encoding="utf-8") as fh:
        timeline = json.load(fh)
    check(film, timeline)
    return timeline


def check(film, timeline):
    """The page said what the film claims. Raises SystemExit with what is wrong."""
    seen = timeline.get("seen") or {}
    wrong = []
    for key, needles in film.get("expect", {}).items():
        text = str(seen.get(key, ""))
        for n in needles:
            if n not in text:
                wrong.append("%s: %r is missing from %r" % (key, n, text[-400:]))
    if wrong:
        raise SystemExit("The film %s did not go as it says:\n  %s" % (film["id"], "\n  ".join(wrong)))
    log("%s checked: %s" % (film["id"], ", ".join(sorted(seen))))


def compose(film, raw, out):
    Image = make_demo._pil()[0]
    with open(os.path.join(raw, "timeline.json"), encoding="utf-8") as fh:
        timeline = json.load(fh)
    check(film, timeline)
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise SystemExit("ffmpeg is needed to write the film")
    os.makedirs(out, exist_ok=True)
    mp4 = os.path.join(out, film["id"] + ".mp4")
    clock = make_demo.Clock(timeline)
    scenes = {s["name"]: make_demo.INTRO_SECONDS + clock.film(s["t"]) for s in timeline["scenes"]}
    log("%s: %.1f s (recorded in %.1f s)" % (film["id"], make_demo.INTRO_SECONDS + clock.length
                                             + make_demo.OUTRO_SECONDS, clock.t1 - clock.t0))
    intro = [("bold", 36, ACCENT, "OpenFillet", 22), ("bold", 84, INK, film["title"], 26),
             ("medium", 38, MUTED, film["tagline"], 70),
             ("regular", 26, MUTED, DISCLOSURE[0], 8), ("regular", 26, MUTED, DISCLOSURE[1], 0)]
    outro = [("bold", 84, INK, "OpenFillet", 24), ("medium", 38, MUTED, film["outro"], 54),
             ("regular", 30, MUTED, make_demo.OUTRO[0], 18), ("mono", 30, ACCENT, make_demo.OUTRO[1], 0)]
    enc = subprocess.Popen(
        [ffmpeg, "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", "%dx%d" % make_demo.CANVAS,
         "-r", str(make_demo.FPS), "-i", "-", "-c:v", "libx264", "-preset", "slow", "-crf", str(make_demo.CRF),
         "-pix_fmt", "yuv420p", "-movflags", "+faststart", "-an", mp4], stdin=subprocess.PIPE)
    poster_at = scenes.get(film.get("poster_scene", ""), None)
    poster_at = (poster_at + film.get("poster_after", 1.5)) if poster_at is not None else None
    poster = None
    for when, img in make_demo.frames(raw, timeline, intro, outro):
        enc.stdin.write(img.tobytes())
        if poster is None and poster_at is not None and when >= poster_at:
            poster = img.copy()
    enc.stdin.close()
    if enc.wait() != 0:
        raise SystemExit("ffmpeg could not write the film")
    log("wrote %s (%d KB)" % (os.path.relpath(mp4, ROOT), os.path.getsize(mp4) // 1024))
    if poster is not None:
        path = os.path.join(out, film["id"] + ".png")
        poster.resize((1280, 720), Image.LANCZOS).quantize(colors=256, method=Image.Quantize.MEDIANCUT,
                                                           dither=Image.Dither.NONE).save(path, optimize=True)
        log("wrote %s (%d KB)" % (os.path.relpath(path, ROOT), os.path.getsize(path) // 1024))
    return mp4


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--list", action="store_true", help="list the films and stop")
    ap.add_argument("--only", action="append", metavar="FILM", help="record only this film (repeatable)")
    ap.add_argument("--freecad", help="FreeCAD program, installation folder or lib folder (default: as the app finds it)")
    ap.add_argument("--openfoam", help="OpenFOAM installation prefix for the flow film (default: OPENFILLET_OPENFOAM)")
    ap.add_argument("--out", default=OUT_DEFAULT, help="where to write the films (default: docs/demo/capabilities)")
    ap.add_argument("--keep", metavar="DIR", help="keep each film's recording, project and logs in DIR/<film>")
    ap.add_argument("--compose", metavar="DIR", help="compose again from recordings kept in DIR/<film> (no FreeCAD)")
    ap.add_argument("--rehearse", action="store_true", help="run every step once without pauses and check it; no film")
    ap.add_argument("--node", default=shutil.which("node") or "node", help="Node.js (default: node on PATH)")
    args = ap.parse_args(argv)

    chosen = [f for f in films.FILMS if not args.only or f["id"] in args.only]
    if args.list or not chosen:
        for f in films.FILMS:
            log("%-14s %s: %s" % (f["id"], f["title"], f["tagline"]))
        return 0 if args.list else 2
    if args.openfoam:
        os.environ["OPENFILLET_OPENFOAM"] = args.openfoam
    for film in chosen:
        if args.compose:
            compose(film, os.path.join(args.compose, film["id"], "raw"), args.out)
            continue
        work = os.path.join(args.keep, film["id"]) if args.keep else tempfile.mkdtemp(prefix="openfillet-film-")
        os.makedirs(work, exist_ok=True)
        log("recording %s" % film["id"])
        record(film, args.freecad, work, args.node, quick=args.rehearse)
        if not args.rehearse:
            compose(film, os.path.join(work, "raw"), args.out)
        if not args.keep:
            shutil.rmtree(work, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
