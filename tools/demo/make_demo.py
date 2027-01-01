"""Record the showcase demo: a film of the real app, from one sentence to a part, a check and a drawing.

Everything shown is the real app with a real FreeCAD; only the model is scripted. The script

1. starts the scripted demo model (``showcase_model.py``: fixed tool calls over the OpenAI-compatible
   protocol, served on localhost; no API key, no network),
2. starts the app's engine exactly as the desktop app does (FreeCAD running ``openfillet serve
   --managed``, found by the desktop app's own FreeCAD discovery) with a fresh projects folder,
3. drives the app's page in Chromium with Playwright (``record.js``) the way a person would: a new
   project, a request typed into the chat, a second one that changes the part, the ribbon's
   Machinability check, two edges picked in the 3D view and filleted, a request for the drawing, the
   drawing's preview, the section plane, an orbit and the STEP download; the browser's screencast is kept,
4. checks what the page said along the way (the check found the corners, the fillet fixed them, the
   drawing and the STEP file exist), so a film of something that went wrong is not written,
5. composes the film: the window on a plain background, the mouse pointer and its clicks drawn from the
   recorded positions, a caption for each step, a title card and an end card; waiting and long typing
   play faster,
6. writes ``docs/demo/openfillet-demo.mp4`` (1920 x 1080, H.264, about 7 MB) and ``docs/demo/poster.png``.

Needs: FreeCAD (0.21+), Node.js with Playwright's Chromium (``npm i playwright && npx playwright install
chromium``), Pillow (``pip install pillow``) and ``ffmpeg`` with libx264. Run from the repository root:

    python3 tools/demo/make_demo.py [--freecad PATH] [--keep DIR]
    python3 tools/demo/make_demo.py --compose DIR      # compose again from a kept recording
    python3 tools/demo/make_demo.py --rehearse         # every step once, without pauses, no film

Watch the film before committing it. Run it again after UI changes so the demo stays true.
"""

import argparse
import bisect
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

import showcase_model as demo  # noqa: E402

VIDEO_DEFAULT = os.path.join(ROOT, "docs", "demo")
PROFILE_NAME = "Scripted demo"

# The film: a 1920 x 1080 canvas with the app's window (1376 x 776 CSS pixels at 1.25) above the captions.
FPS = 30
CANVAS = (1920, 1080)
WINDOW = {"width": 1376, "height": 776, "scale": 1.25}
WINDOW_AT = (100, 18)
RADIUS = 14
CAPTION_Y = 1034
INK, MUTED, ACCENT = (17, 24, 39), (82, 94, 112), (37, 99, 235)
INTRO_SECONDS, OUTRO_SECONDS, FADE = 3.0, 4.5, 0.45
TITLE = "OpenFillet"
TAGLINE = "Say what the part should be. It builds real, editable CAD in FreeCAD."
DISCLOSURE = "Recorded in the real app with FreeCAD. The model's replies are a scripted replay."
OUTRO = ["Open source  ·  your choice of model: Claude, GPT, Gemini or a local one",
         "github.com/Amir-Parsian/openfillet"]
CRF = 24  # H.264 quality: the film stays a few megabytes and the text stays sharp


def log(text):
    print(text, flush=True)


# ---------------------------------------------------------------------- record


def record(freecad, work, node, quick=False):
    """Run the demo in the app and keep the screencast in work/raw. Returns the timeline."""
    import make_screenshots  # the engine start is the same as for the README screenshots

    raw, data = os.path.join(work, "raw"), os.path.join(work, "projects")
    for d in (raw, data):
        shutil.rmtree(d, ignore_errors=True)
        os.makedirs(d)
    config = os.path.join(work, "config.json")
    script = os.path.join(work, "script.json")
    with open(script, "w", encoding="utf-8") as fh:
        json.dump({"window": WINDOW, "quick": quick, "project": demo.PROJECT, "description": demo.DESCRIPTION,
                   "prompts": demo.PROMPTS, "corner_radius": demo.CORNER_RADIUS}, fh)
    demo.install()
    if not quick:
        demo.paced_streaming()
    with demo.ScriptedModelServer() as model:
        model.write_config(config, name=PROFILE_NAME)
        engine, url = make_screenshots.start_engine(freecad, config, data, os.path.join(work, "engine.log"))
        try:
            subprocess.run([node, os.path.join(HERE, "record.js"), url, raw, script], check=True, timeout=1500)
        finally:
            engine.stop(timeout=15)
    with open(os.path.join(raw, "timeline.json"), encoding="utf-8") as fh:
        timeline = json.load(fh)
    check(timeline, data)
    return timeline


def check(timeline, data=None):
    """The page said what the film claims. Raises SystemExit with what is wrong."""
    seen = timeline.get("seen") or {}
    wrong = []

    def expect(key, *needles):
        text = str(seen.get(key, ""))
        for n in needles:
            if n not in text:
                wrong.append("%s: %r is missing from %r" % (key, n, text[-300:]))

    expect("built", "6204", "kg")
    expect("resized", "6206", "still valid")
    expect("check", "Check warnings", "2 sharp internal corners")
    expect("picked", "Edge")
    expect("recheck", "Ready", "No issues found.")
    expect("files", "pillow-block.pdf", "pillow-block.svg")
    expect("download", ".step")
    if seen.get("section") is not True:
        wrong.append("the section plane was not on")
    if data is not None:
        pdfs = [f for _dp, _dn, fs in os.walk(data) for f in fs if f == "pillow-block.pdf"]
        if not pdfs:
            wrong.append("no drawing PDF in the project")
    if wrong:
        raise SystemExit("The demo did not go as the film says:\n  " + "\n  ".join(wrong))
    log("checked: %s" % ", ".join(sorted(seen)))


# ---------------------------------------------------------------------- compose


def _pil():
    try:
        from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont
    except ImportError:
        raise SystemExit("Pillow is needed to compose the film: pip install pillow")
    return Image, ImageChops, ImageDraw, ImageFilter, ImageFont


def font(weight, size):
    ImageFont = _pil()[4]
    names = {"bold": ["Inter-Bold.otf", "DejaVuSans-Bold.ttf", "Arial Bold.ttf", "arialbd.ttf"],
             "medium": ["Inter-Medium.otf", "DejaVuSans.ttf", "Arial.ttf", "arial.ttf"],
             "regular": ["Inter-Regular.otf", "DejaVuSans.ttf", "Arial.ttf", "arial.ttf"],
             "mono": ["DejaVuSansMono.ttf", "Menlo.ttc", "consola.ttf"]}[weight]
    for n in names:
        for folder in ("/usr/share/fonts/opentype/inter", "/usr/share/fonts/truetype/dejavu", "/Library/Fonts",
                       "/System/Library/Fonts", "C:\\Windows\\Fonts"):
            try:
                return ImageFont.truetype(os.path.join(folder, n), size)
            except OSError:
                pass
    return ImageFont.load_default(size)


class Clock:
    """Film time from recording time: the stretches marked 'faster' play at their factor."""

    def __init__(self, timeline):
        self.t0 = timeline["frames"][0]["t"]
        self.t1 = timeline.get("end") or timeline["frames"][-1]["t"]
        cuts = sorted((max(s["t0"], self.t0), min(s["t1"], self.t1), s["factor"]) for s in timeline["speeds"])
        self.knots = [(self.t0, 0.0)]  # (recording time, film time)
        t, film = self.t0, 0.0
        for a, b, factor in cuts:
            if b <= a or a < t:
                continue
            film += a - t
            self.knots.append((a, film))
            film += (b - a) / factor
            self.knots.append((b, film))
            t = b
        film += self.t1 - t
        self.knots.append((self.t1, film))
        self.length = film

    def film(self, t):
        ts = [k[0] for k in self.knots]
        i = min(max(bisect.bisect_right(ts, t) - 1, 0), len(self.knots) - 2)
        (a, fa), (b, fb) = self.knots[i], self.knots[i + 1]
        return fa if b <= a else fa + (min(max(t, a), b) - a) * (fb - fa) / (b - a)

    def recording(self, film):
        fs = [k[1] for k in self.knots]
        i = min(max(bisect.bisect_right(fs, film) - 1, 0), len(self.knots) - 2)
        (a, fa), (b, fb) = self.knots[i], self.knots[i + 1]
        return a if fb <= fa else a + (min(max(film, fa), fb) - fa) * (b - a) / (fb - fa)


def backdrop():
    """The canvas: a quiet vertical gradient (for the cards), the same with the window's shadow, and the
    window's rounded-corner mask."""
    Image, _chops, ImageDraw, ImageFilter, _font = _pil()
    w, h = CANVAS
    top, bottom = (238, 242, 248), (221, 228, 239)
    column = Image.new("RGB", (1, h))
    column.putdata([tuple(round(top[i] + (bottom[i] - top[i]) * y / (h - 1)) for i in range(3)) for y in range(h)])
    plain = column.resize((w, h))
    canvas = plain.copy()
    x, y = WINDOW_AT
    ww, wh = round(WINDOW["width"] * WINDOW["scale"]), round(WINDOW["height"] * WINDOW["scale"])
    shadow = Image.new("L", (w, h), 0)
    ImageDraw.Draw(shadow).rounded_rectangle((x - 2, y + 8, x + ww + 2, y + wh + 16), RADIUS + 4, fill=110)
    shadow = shadow.filter(ImageFilter.GaussianBlur(18))
    canvas.paste(Image.new("RGB", (w, h), (30, 41, 59)), (0, 0), shadow)
    mask = Image.new("L", (ww * 2, wh * 2), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, ww * 2 - 1, wh * 2 - 1), RADIUS * 2, fill=255)
    return plain, canvas, mask.resize((ww, wh), Image.LANCZOS)


def pointer():
    """The mouse pointer: an arrow, white with a dark outline, drawn large and scaled down. Its tip is at (2, 2)."""
    Image, _chops, ImageDraw, ImageFilter, _font = _pil()
    k = 8
    shape = [(0, 0), (0, 17), (4.6, 13.1), (7.6, 20), (10.4, 18.8), (7.5, 12.1), (13.2, 12.1)]
    size = 30
    big = Image.new("RGBA", (size * k, size * k), (0, 0, 0, 0))
    pts = [((px + 2) * k * 1.25, (py + 2) * k * 1.25) for px, py in shape]
    shadow = Image.new("RGBA", big.size, (0, 0, 0, 0))
    ImageDraw.Draw(shadow).polygon([(px + k, py + 2 * k) for px, py in pts], fill=(15, 23, 42, 90))
    big.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(k * 1.2)))
    d = ImageDraw.Draw(big)
    d.polygon(pts, fill=(255, 255, 255, 255))
    d.line(pts + [pts[0]], fill=(17, 24, 39, 255), width=round(k * 1.5), joint="curve")
    return big.resize((size, size), Image.LANCZOS)


def ripple(age):
    """A click: a ring that grows and fades over 0.45 s. age in 0..1."""
    Image, _chops, ImageDraw, _filter, _font = _pil()
    k, size = 4, 84
    img = Image.new("RGBA", (size * k, size * k), (0, 0, 0, 0))
    r = (9 + 27 * age) * k
    c = size * k / 2
    alpha = round(200 * (1 - age) ** 1.5)
    ImageDraw.Draw(img).ellipse((c - r, c - r, c + r, c + r), outline=ACCENT + (alpha,), width=round(3.2 * k),
                                fill=ACCENT + (round(alpha * 0.18),))
    return img.resize((size, size), Image.LANCZOS)


def caption_strip(step, text):
    """One caption as an RGBA strip the width of the canvas: the step's number in a disc, then the text."""
    Image, _chops, ImageDraw, _filter, _font = _pil()
    w, h = CANVAS[0], 76
    strip = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(strip)
    body = font("medium", 31)
    disc = 44 if step else 0
    gap = 16 if step else 0
    tw = d.textlength(text, font=body)
    x = (w - (disc + gap + tw)) / 2
    cy = h / 2
    if step:
        d.ellipse((x, cy - disc / 2, x + disc, cy + disc / 2), fill=ACCENT)
        num = font("bold", 24)
        d.text((x + disc / 2, cy), str(step), font=num, fill=(255, 255, 255), anchor="mm")
    d.text((x + disc + gap, cy), text, font=body, fill=INK, anchor="lm")
    return strip


def card(lines, canvas):
    """A title or end card on the backdrop. lines: [(weight, size, colour, text, gap after)]."""
    Image, _chops, ImageDraw, _filter, _font = _pil()
    img = canvas.copy()
    d = ImageDraw.Draw(img)
    total = sum(size * 1.25 + gap for _w, size, _c, _t, gap in lines) - lines[-1][4]
    y = (CANVAS[1] - total) / 2
    for weight, size, colour, text, gap in lines:
        d.text((CANVAS[0] / 2, y), text, font=font(weight, size), fill=colour, anchor="ma")
        y += size * 1.25 + gap
    return img


def mouse_at(track, times, t):
    i = bisect.bisect_right(times, t)
    if i <= 0:
        return track[0]["x"], track[0]["y"]
    if i >= len(track):
        return track[-1]["x"], track[-1]["y"]
    a, b = track[i - 1], track[i]
    u = 0 if b["t"] <= a["t"] else (t - a["t"]) / (b["t"] - a["t"])
    return a["x"] + (b["x"] - a["x"]) * u, a["y"] + (b["y"] - a["y"]) * u


def frames(raw, timeline, intro_lines=None, outro_lines=None):
    """Yield (film time, image) for every frame of the film, title and end cards included. intro_lines and
    outro_lines replace the cards' text: [(weight, size, colour, text, gap after)], as card() takes."""
    Image = _pil()[0]
    clock = Clock(timeline)
    plain, canvas, mask = backdrop()
    scale = WINDOW["scale"]
    wx, wy = WINDOW_AT
    arrow = pointer()
    rings = [ripple(i / 13.0) for i in range(14)]
    shots = timeline["frames"]
    shot_times = [f["t"] for f in shots]
    track = timeline["mouse"]
    track_times = [m["t"] for m in track]
    clicks = [(clock.film(c["t"]), c["x"], c["y"]) for c in timeline["clicks"]]
    captions = [(clock.film(c["t"]), caption_strip(c["step"], c["text"])) for c in timeline["captions"]]
    caption_times = [c[0] for c in captions]

    intro = card(intro_lines or [("bold", 104, INK, TITLE, 26), ("medium", 40, MUTED, TAGLINE, 70),
                                 ("regular", 26, MUTED, DISCLOSURE, 0)], plain)
    outro = card(outro_lines or [("bold", 92, INK, TITLE, 24), ("medium", 38, MUTED, TAGLINE, 54),
                                 ("regular", 30, MUTED, OUTRO[0], 18), ("mono", 30, ACCENT, OUTRO[1], 0)], plain)

    def app_frame(film):
        t = clock.recording(film)
        i = max(bisect.bisect_right(shot_times, t) - 1, 0)
        if app_frame.loaded != i:
            app_frame.window = Image.open(os.path.join(raw, "frames", shots[i]["file"])).convert("RGB")
            if app_frame.window.size != mask.size:
                app_frame.window = app_frame.window.resize(mask.size, Image.LANCZOS)
            app_frame.loaded = i
        img = canvas.copy()
        img.paste(app_frame.window, (wx, wy), mask)
        for when, x, y in clicks:
            age = (film - when) / 0.45
            if 0 <= age < 1:
                ring = rings[min(13, int(age * 14))]
                img.paste(ring, (round(wx + x * scale - ring.width / 2), round(wy + y * scale - ring.height / 2)), ring)
        mx, my = mouse_at(track, track_times, t)
        img.paste(arrow, (round(wx + mx * scale) - 3, round(wy + my * scale) - 3), arrow)
        c = bisect.bisect_right(caption_times, film) - 1
        if c >= 0:
            since = film - caption_times[c]
            strip = captions[c][1]
            if since < 0.25:  # the new caption fades in
                strip = strip.copy()
                strip.putalpha(strip.getchannel("A").point(lambda a: int(a * since / 0.25)))
            img.paste(strip, (0, CAPTION_Y - strip.height // 2), strip)
        return img

    app_frame.loaded = None
    n_intro, n_app, n_outro = round(INTRO_SECONDS * FPS), int(clock.length * FPS), round(OUTRO_SECONDS * FPS)
    fade = round(FADE * FPS)
    first = app_frame(0.0)
    for k in range(n_intro):
        left = n_intro - k
        yield k / FPS, (Image.blend(intro, first, 1 - left / fade) if left <= fade else intro)
    last = None
    for k in range(n_app):
        last = app_frame(k / FPS)
        yield (n_intro + k) / FPS, last
    for k in range(n_outro):
        yield (n_intro + n_app + k) / FPS, (Image.blend(last, outro, (k + 1) / fade) if k < fade else outro)


def compose(raw, video_dir):
    Image = _pil()[0]
    with open(os.path.join(raw, "timeline.json"), encoding="utf-8") as fh:
        timeline = json.load(fh)
    check(timeline)
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise SystemExit("ffmpeg is needed to write the film")
    os.makedirs(video_dir, exist_ok=True)
    mp4 = os.path.join(video_dir, "openfillet-demo.mp4")
    clock = Clock(timeline)
    scenes = {s["name"]: INTRO_SECONDS + clock.film(s["t"]) for s in timeline["scenes"]}
    log("film: %.1f s (recorded in %.1f s); scenes at %s" % (
        INTRO_SECONDS + clock.length + OUTRO_SECONDS, clock.t1 - clock.t0,
        ", ".join("%s %.1f" % (n, t) for n, t in scenes.items())))
    enc = subprocess.Popen(
        [ffmpeg, "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", "%dx%d" % CANVAS,
         "-r", str(FPS), "-i", "-", "-c:v", "libx264", "-preset", "slow", "-crf", str(CRF), "-pix_fmt", "yuv420p",
         "-movflags", "+faststart", "-an", mp4], stdin=subprocess.PIPE)
    poster_at = scenes.get("section", 0) + 1.6  # the part cut open, the cut hatched
    poster = None
    for when, img in frames(raw, timeline):
        enc.stdin.write(img.tobytes())
        if poster is None and when >= poster_at:
            poster = img.copy()
    enc.stdin.close()
    if enc.wait() != 0:
        raise SystemExit("ffmpeg could not write the film")
    log("wrote %s (%d KB)" % (os.path.relpath(mp4, ROOT), os.path.getsize(mp4) // 1024))
    if poster is not None:
        path = os.path.join(video_dir, "poster.png")
        poster.resize((1280, 720), Image.LANCZOS).quantize(colors=256, method=Image.Quantize.MEDIANCUT,
                                                           dither=Image.Dither.NONE).save(path, optimize=True)
        log("wrote %s (%d KB)" % (os.path.relpath(path, ROOT), os.path.getsize(path) // 1024))
    return mp4


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--freecad", help="FreeCAD program, installation folder or lib folder (default: as the app finds it)")
    ap.add_argument("--out", default=VIDEO_DEFAULT, help="where to write the film and its poster (default: docs/demo)")
    ap.add_argument("--keep", metavar="DIR", help="keep the recording, the project and the logs here")
    ap.add_argument("--compose", metavar="DIR", help="compose again from the recording kept in DIR (no FreeCAD needed)")
    ap.add_argument("--rehearse", action="store_true", help="run every step once without pauses and check it; no film")
    ap.add_argument("--node", default=shutil.which("node") or "node", help="Node.js (default: node on PATH)")
    args = ap.parse_args(argv)

    if args.compose:
        compose(os.path.join(args.compose, "raw"), args.out)
        return 0
    work = args.keep or tempfile.mkdtemp(prefix="openfillet-demo-")
    record(args.freecad, work, args.node, quick=args.rehearse)
    if not args.rehearse:
        compose(os.path.join(work, "raw"), args.out)
    if not args.keep:
        shutil.rmtree(work, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
