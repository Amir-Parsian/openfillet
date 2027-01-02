"""Record the live demo: a real model, unscripted, in the real app.

The other films replay scripted tool calls. Here the requests in ``live_film.py`` are typed into the app and a real
model answers them: a bracket, a stress analysis that fails, a redesign until it passes, then the drawing, the
price and the G-code. What the model does is not known beforehand, so this script

1. starts the app's engine with your model profile, a fresh projects folder and a spending limit,
2. types the requests (``capabilities.js``) and keeps the browser's screencast, as one **take** in
   ``<keep>/take-<n>/``; nothing is cut out or retaken within it,
3. reads what happened from the tools' results in the project's saved conversation (:func:`facts`), never from
   the model's words: the safety factors CalculiX found, the files, the price, the cost of the model,
4. composes the film only if the whole story happened in that take, with captions made from those facts. The
   title card names the model, says which take it is and how much faster the waiting plays. An incomplete take is
   kept, and reported, but not filmed.

A rehearsal uses a scripted stand-in and calls no model. Its film says so on both cards and in every
caption: which one it is comes from the recording (``take.json``), not from an option of ``--compose``.

**A live take sends the requests to the model's service and costs money** (see ``docs/live-demo.md``), so it needs
``--allow-remote``. Needs what ``make_demo.py`` needs, plus Gmsh and CalculiX. From the repository root:

    python3 tools/demo/make_live.py --rehearse                                  # free: no model
    python3 tools/demo/make_live.py --profile anthropic --allow-remote --budget 5
    python3 tools/demo/make_live.py --compose live-demo/take-2                  # the film again, free

Watch the film before publishing it.
"""

import argparse
import glob
import json
import os
import shutil
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(ROOT, "tools", "screenshots"))

import live_film as film  # noqa: E402
import make_demo  # noqa: E402

KEY_ENV = "OPENFILLET_LIVE_DEMO_KEY"  # the engine reads the key from here: it is never written to a file
INK, MUTED, ACCENT = make_demo.INK, make_demo.MUTED, make_demo.ACCENT
SCRIPTED_MARK = "Scripted rehearsal: "
# how long each request's wait plays at most, in seconds of film
PLAY_IN = (45, 25, 20)
# tools that only look: a pass after nothing but these is not a redesign
LOOKING = ("get_", "analyze_", "stress_", "measure", "mass_", "check_", "load_", "list_", "capture_", "set_material",
           "calculate", "engineering_")


def log(text):
    print(text, flush=True)


# ---------------------------------------------------------------------- what the page does


def actions():
    """What a person does on the page. The captions claim nothing yet: what happened is captioned afterwards."""
    def ask(i, limit):
        return {"do": "prompt", "text": film.PROMPTS[i], "key": "turn%d" % (i + 1), "typeFactor": 5, "waitFactor": 1,
                "playIn": PLAY_IN[i], "limit": limit}

    return [
        {"do": "scene", "name": "project"},
        {"do": "project", "name": film.PROJECT[0], "description": film.PROJECT[1]},
        {"do": "scene", "name": "ask1"}, ask(0, 2400),
        {"do": "scene", "name": "done1"}, {"do": "toend", "ms": 2500},
        {"do": "orbit", "dx": 110, "dy": -12, "ms": 2200},
        {"do": "studies", "ms": 2600, "optional": True},
        {"do": "scene", "name": "ask2"}, ask(1, 1500),
        {"do": "scene", "name": "done2"}, {"do": "toend", "ms": 2500},
        {"do": "preview", "file": ".svg", "key": "files2", "ms": 3200, "optional": True},
        {"do": "scene", "name": "ask3"}, ask(2, 1500),
        {"do": "scene", "name": "done3"}, {"do": "toend", "ms": 2500},
        {"do": "files", "key": "files", "ms": 2600, "optional": True},
    ]


# ---------------------------------------------------------------------- what happened


def tool_results(conversation):
    """(tool, arguments, result) in order, for the calls that worked, from a saved conversation."""
    calls, out = {}, []
    for message in conversation.get("messages") or []:
        for block in message.get("content") or []:
            if block.get("type") == "tool_call":
                calls[block.get("id")] = (block.get("name"), block.get("arguments") or {})
            elif block.get("type") == "tool_result" and not block.get("is_error"):
                name, args = calls.get(block.get("tool_call_id") or block.get("call_id") or block.get("id"), (None, {}))
                text = "".join(c.get("text", "") for c in block.get("content") or [] if isinstance(c, dict))
                try:
                    data = json.loads(text)
                except ValueError:
                    data = None
                if name and isinstance(data, dict):
                    out.append((name, args, data))
    return out


def facts(project):
    """What happened in a take, from the project folder: the tools' results and the files on disk."""
    with open(os.path.join(project, "conversation.json"), encoding="utf-8") as fh:
        results = tool_results(json.load(fh))
    runs = []  # (position, safety factor, total load in N, material)
    for i, (name, _args, data) in enumerate(results):
        factor = (data.get("safety") or {}).get("safety_factor") if name == "analyze_stress" else None
        if isinstance(factor, (int, float)):
            load = sum(float(c) ** 2 for c in data.get("applied_force_n") or []) ** 0.5
            runs.append((i, float(factor), round(load, 1), (data.get("material") or {}).get("name") or ""))
    changes = sum(1 for name, _args, _data in results[runs[0][0]:runs[-1][0]] if not name.startswith(LOOKING)) if runs else 0
    prices, currency = [], ""
    for name, _args, data in results:
        if name == "estimate_cost" and data.get("batches"):
            prices = [(b["quantity"], b["per_part"]) for b in data["batches"]]
            currency = data.get("currency") or ""
    files = [os.path.relpath(f, project) for f in glob.glob(os.path.join(project, "**", "*"), recursive=True)
             if os.path.isfile(f) and os.path.getsize(f) > 0]
    programs = [(data.get("time") or "") for name, _args, data in results if name == "generate_toolpaths"]
    usage = {}
    try:
        with open(os.path.join(project, "usage.json"), encoding="utf-8") as fh:
            usage = json.load(fh).get("total") or {}
    except (OSError, ValueError):
        pass
    return {"safety_factors": [r[1] for r in runs], "loads_n": [r[2] for r in runs],
            "materials": sorted({r[3] for r in runs}), "design_changes": changes, "prices": prices, "currency": currency,
            "drawings": sorted(f for f in files if f.lower().endswith(".pdf")),
            "gcode": sorted(f for f in files if f.lower().endswith((".nc", ".ngc", ".gcode", ".tap"))),
            "milling_time": programs[-1] if programs else "",
            "tool_calls": len(results), "model_calls": usage.get("calls"), "model_cost": usage.get("cost")}


def missing(f):
    """What the story says and the take does not show (empty when the whole story happened)."""
    out, factors = [], f["safety_factors"]
    if not factors:
        out.append("no stress analysis ran")
    else:
        if factors[0] >= film.TARGET:
            out.append("the first analysis passed (safety factor %.2f), so nothing was redesigned" % factors[0])
        if factors[-1] < film.TARGET:
            out.append("the last analysis still fails (safety factor %.2f, target %g)" % (factors[-1], film.TARGET))
        if not f["design_changes"]:
            out.append("the part was not changed between the first and the last analysis")
        if max(f["loads_n"]) - min(f["loads_n"]) > 0.01 * max(f["loads_n"]) or len(f["materials"]) > 1:
            out.append("the analyses used different loads or materials (%s N; %s), so they can't be compared"
                       % (f["loads_n"], ", ".join(f["materials"])))
    if not f["drawings"]:
        out.append("no drawing PDF")
    if not f["prices"]:
        out.append("no price")
    if not f["gcode"]:
        out.append("no G-code")
    return out


def captions(f, take, timeline):
    """(time, step, text) for the film, from the facts; a scripted take says so in every one."""
    scenes = {s["name"]: s["t"] for s in timeline["scenes"]}
    factors = f["safety_factors"]
    runs = "after %d analyses" % len(factors) if len(factors) > 2 else "after a redesign"
    price = ", ".join("%.0f %s for %d" % (p, f["currency"], n) for n, p in f["prices"][:3])
    milling = " It mills in about %s." % f["milling_time"] if f["milling_time"] else ""
    lines = [
        ("project", 0, "A new project. FreeCAD and CalculiX do the computing, on this computer."),
        ("ask1", 1, "One request: a bracket, checked with FEA and changed until it passes."),
        ("done1", 1, "First analysis: safety factor %.2f, it fails. Passed with %.2f %s." % (factors[0], factors[-1], runs)),
        ("ask2", 2, "Then the shop drawing, and what it costs to mill."),
        ("done2", 2, "The drawing is done. Estimated price each: %s." % price),
        ("ask3", 3, "And the G-code for a Grbl router."),
        ("done3", 3, "The G-code is in the project.%s" % milling),
    ]
    mark = SCRIPTED_MARK if take["scripted"] else ""
    return [{"t": scenes[name], "step": step, "text": mark + text} for name, step, text in lines if name in scenes]


def cards(take, f, fastest):
    """The title and end cards: what the film is, by the recording's own record."""
    faster = "Waiting and typing play faster (up to %d times); nothing is cut out." % max(1, round(fastest))
    if take["scripted"]:
        title, tagline = "Scripted rehearsal", "Not a live demo: no AI model is used"
        notes = ("The replies and tool calls are a fixed script; FreeCAD and CalculiX are real.", faster)
        end = "A scripted rehearsal of the live demo"
    else:
        title, tagline = "From a request to G-code", "Unscripted, with %s" % take["model"]
        notes = ("Take %d, recorded %s. The model's replies and tool calls are its own." % (take["take"], take["started"][:10]),
                 faster)
        cost = f.get("model_cost")
        end = "Unscripted: %s, %s tool calls%s" % (take["model"], f["tool_calls"],
                                                   ", about $%.2f for the model" % cost if cost else "")
    intro = [("bold", 36, ACCENT, "OpenFillet", 22), ("bold", 84, INK, title, 26), ("medium", 38, MUTED, tagline, 70),
             ("regular", 26, MUTED, notes[0], 8), ("regular", 26, MUTED, notes[1], 0)]
    outro = [("bold", 84, INK, "OpenFillet", 24), ("medium", 38, MUTED, end, 54),
             ("regular", 30, MUTED, make_demo.OUTRO[0], 18), ("mono", 30, ACCENT, make_demo.OUTRO[1], 0)]
    return intro, outro


# ---------------------------------------------------------------------- record


def live_settings(args):
    """The chosen profile as the take's only one, and its key (None when the service needs none)."""
    from dataclasses import replace

    from openfillet.bench.launch import prepare
    from openfillet.cli import _settings
    from openfillet.config import Settings
    from openfillet.llm.pricing import price_for

    args.profile, args.replay = [args.profile] if args.profile else None, None
    refs = prepare(args, "live")  # the same checks as the benchmark: consent, key, limit
    if isinstance(refs, int):
        raise SystemExit(refs)
    ref = refs[0]
    profile = _settings(args).get_profile(ref.ref)
    model = ref.model or profile.model
    options = dict(profile.options)
    if profile.kind == "anthropic":  # the film names the model: another one must not answer for it
        options["fallbacks"] = ""
    if price_for(model, options, profile.service_url) is None:
        raise SystemExit("The price of %s is unknown, so the spending limit can't work: give its profile "
                         "price_in_per_mtok and price_out_per_mtok (docs/cost.md)." % model)
    key = profile.api_key or (os.environ.get(profile.api_key_env) if profile.api_key_env else None)
    used = replace(profile, model=model, options=options, api_key="", api_key_env=KEY_ENV if key else "")
    settings = Settings(profiles=[used], active_profile=used.id, auto_approve_python=True,
                        budget_project_usd=args.budget)
    return settings, used, key


def past_takes(keep):
    """The takes recorded into ``keep`` so far, and the file that lists them. Failed ones count too, so the film's
    take number is true."""
    log_file = os.path.join(keep, "takes.json")
    try:
        with open(log_file, encoding="utf-8") as fh:
            takes = json.load(fh)
    except (OSError, ValueError):
        takes = []
    return takes, log_file


def record(args):
    """Record one take. Returns its folder."""
    import make_screenshots

    scripted = args.rehearse
    keep = os.path.abspath(args.keep)
    takes, log_file = past_takes(keep)
    number = 1 + sum(1 for t in takes if t["scripted"] == scripted)
    settings = profile = key = None
    if not scripted:
        settings, profile, key = live_settings(args)
    folder = os.path.join(keep, "%s-%d" % ("rehearsal" if scripted else "take", number))
    if os.path.exists(folder):
        raise SystemExit("%s exists already; choose another --keep folder." % folder)
    raw, data = os.path.join(folder, "raw"), os.path.join(folder, "projects")
    for d in (raw, data):
        os.makedirs(d)
    take = {"scripted": scripted, "take": number, "started": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "model": "scripted-model" if scripted else profile.model,
            "service": "" if scripted else profile.service_url, "budget": None if scripted else args.budget,
            "prompts": film.PROMPTS}

    def save():
        with open(os.path.join(folder, "take.json"), "w", encoding="utf-8") as fh:
            json.dump(take, fh, indent=1)

    save()
    takes.append({k: take[k] for k in ("scripted", "take", "started", "model")})
    with open(log_file, "w", encoding="utf-8") as fh:  # written before it starts: a failed take counts too
        json.dump(takes, fh, indent=1)
    spec, config = os.path.join(folder, "film.json"), os.path.join(folder, "config.json")
    with open(spec, "w", encoding="utf-8") as fh:
        json.dump({"window": make_demo.WINDOW, "quick": args.quick, "actions": actions()}, fh)

    def drive():
        engine, url = make_screenshots.start_engine(args.freecad, config, data, os.path.join(folder, "engine.log"))
        take["freecad"] = engine.info.get("freecad")
        try:
            subprocess.run([args.node, os.path.join(HERE, "capabilities.js"), url, raw, spec], check=True, timeout=7200)
        finally:
            engine.stop(timeout=15)

    if scripted:
        film.install()
        with film.scripted_model.ScriptedModelServer() as server:
            server.write_config(config, name="Scripted rehearsal")
            drive()
    else:
        from openfillet.config import save_settings
        from openfillet.llm import consent

        save_settings(settings, config)
        if consent.is_remote(profile.service_url):  # --allow-remote was given: for this take's folder only
            consent.ConsentStore(consent.path_for_config(config)).grant(profile.service_url, profile.name)
        if key:
            os.environ[KEY_ENV] = key
        try:
            drive()
        finally:
            os.environ.pop(KEY_ENV, None)
    take["finished"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    save()
    return folder


# ---------------------------------------------------------------------- judge and compose


def project_of(folder):
    found = glob.glob(os.path.join(folder, "projects", "**", "conversation.json"), recursive=True)
    if len(found) != 1:
        raise SystemExit("%s does not hold one recorded conversation" % folder)
    return os.path.dirname(found[0])


def judge(folder):
    """The take's record and facts. Prints what happened and what is missing."""
    with open(os.path.join(folder, "take.json"), encoding="utf-8") as fh:
        take = json.load(fh)
    f = facts(project_of(folder))
    with open(os.path.join(folder, "facts.json"), "w", encoding="utf-8") as fh:
        json.dump(f, fh, indent=1)
    log("%s %d with %s: safety factors %s; drawings %s; prices %s; G-code %s; model cost %s" % (
        "rehearsal" if take["scripted"] else "take", take["take"], take["model"], f["safety_factors"], f["drawings"],
        f["prices"], f["gcode"], "$%.2f" % f["model_cost"] if f["model_cost"] else "-"))
    gaps = missing(f)
    for gap in gaps:
        log("  not shown: %s" % gap)
    return take, f, gaps


def compose(folder, out):
    take, f, gaps = judge(folder)
    if gaps:
        log("No film: this take does not show the whole story. It is kept in %s." % folder)
        return None
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise SystemExit("ffmpeg is needed to write the film")
    raw = os.path.join(folder, "raw")
    with open(os.path.join(raw, "timeline.json"), encoding="utf-8") as fh:
        timeline = json.load(fh)
    timeline["captions"] = captions(f, take, timeline)
    intro, outro = cards(take, f, max([s["factor"] for s in timeline["speeds"]] or [1]))
    os.makedirs(out, exist_ok=True)
    mp4 = os.path.join(out, "live-rehearsal.mp4" if take["scripted"] else "live-demo.mp4")
    enc = subprocess.Popen(
        [ffmpeg, "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", "%dx%d" % make_demo.CANVAS,
         "-r", str(make_demo.FPS), "-i", "-", "-c:v", "libx264", "-preset", "medium", "-crf", str(make_demo.CRF),
         "-pix_fmt", "yuv420p", "-movflags", "+faststart", "-an", mp4], stdin=subprocess.PIPE)
    for _when, img in make_demo.frames(raw, timeline, intro, outro):
        enc.stdin.write(img.tobytes())
    enc.stdin.close()
    if enc.wait() != 0:
        raise SystemExit("ffmpeg could not write the film")
    log("wrote %s (%d KB)" % (mp4, os.path.getsize(mp4) // 1024))
    return mp4


def parser():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--rehearse", action="store_true", help="use the scripted stand-in: no model, no cost; the film "
                                                              "is labelled as a scripted rehearsal")
    mode.add_argument("--compose", metavar="TAKE", help="make the film of a kept take again (no model, no FreeCAD)")
    ap.add_argument("--profile", metavar="NAME[=MODEL]", help="model profile (default: the active one)")
    ap.add_argument("--config", help="settings file with the profile (default: the app's)")
    ap.add_argument("--allow-remote", action="store_true", help="send the requests to the profile's model service")
    ap.add_argument("--budget", type=float, default=5.0, metavar="USD",
                    help="stop the model at this cost, estimated from its prices (default: 5)")
    ap.add_argument("--keep", default="live-demo", metavar="DIR", help="folder for the takes (default: live-demo)")
    ap.add_argument("--out", help="folder for the film (default: the take's own)")
    ap.add_argument("--freecad", help="FreeCAD program, installation folder or lib folder (default: as the app finds it)")
    ap.add_argument("--node", default=shutil.which("node") or "node", help="Node.js (default: node on PATH)")
    ap.add_argument("--quick", action="store_true", help="without pauses, and no film (to check the recorder)")
    return ap


def main(argv=None):
    args = parser().parse_args(argv)
    folder = os.path.abspath(args.compose) if args.compose else record(args)
    if args.quick and not args.compose:
        return 1 if judge(folder)[2] else 0
    return 0 if compose(folder, args.out or folder) else 1


if __name__ == "__main__":
    sys.exit(main())
