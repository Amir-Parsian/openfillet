"""Cut the demo film into short versions for social media and a website: about a minute, big captions.

The source is the recorded film, ``docs/demo/openfillet-demo.mp4`` (made by ``make_demo.py`` from the real
app with a real FreeCAD; only the model's replies are scripted). This script re-frames it: each scene is
cropped to where the action is (the 3D view, the ribbon, the drawing), the waiting plays faster, and the
captions are large enough to read on a phone. Nothing is added to the app's own picture.

It writes to ``docs/demo/``:

- ``openfillet-linkedin.mp4``: 1080 x 1350 (4:5, the tallest a feed shows), H.264 with a silent AAC track,
  for LinkedIn and other feeds;
- ``openfillet-square.mp4``: 1080 x 1080, the same cut for places that crop to a square;
- ``openfillet-web.mp4`` and ``openfillet-web.webm``: 1600 x 900, no sound track, for a muted, looping
  ``<video>`` on a website, and ``openfillet-web-poster.jpg``, its first frame.

The animated image at the top of the README is made by ``make_reel.py``.

Needs Pillow and ``ffmpeg`` with libx264 (and libvpx-vp9 for the WebM). Run from the repository root:

    python3 tools/demo/make_social.py                 # every version
    python3 tools/demo/make_social.py --only web      # one of: linkedin, square, web
    python3 tools/demo/make_social.py --stills DIR    # a frame from every scene, to check the crops

Run ``make_demo.py`` first when the app changed; then run this again and watch the results.
"""

import argparse
import os
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
SOURCE = os.path.join(ROOT, "docs", "demo", "openfillet-demo.mp4")
OUT = os.path.join(ROOT, "docs", "demo")
SRC_SIZE = (1920, 1080)
FPS = 30

# colours: a dark frame makes the light app stand out in a feed
BG_TOP, BG_BOTTOM = (15, 23, 42), (30, 41, 59)
WHITE, SOFT, DIM = (248, 250, 252), (203, 213, 225), (148, 163, 184)
ACCENT = (96, 165, 250)
URL = "github.com/Amir-Parsian/openfillet"
DISCLOSURE = "Recorded in the real app with a real FreeCAD. The model's replies are a scripted replay."

# Crop boxes in the source film's pixels, all 5:4 (the panel's shape). The app's window is at (100, 18),
# 1720 x 970; its 3D view spans x 808..1784.
VIEW = (806, 172, 1786, 956)         # the 3D view
PART = (850, 240, 1690, 912)         # closer on the part
SECTION = (900, 230, 1700, 870)      # the part cut open
WORK = (611, 30, 1786, 970)          # the ribbon, the selection bar and the 3D view
REPORT = (806, 204, 1786, 988)       # the 3D view down to the check's report under it
SHEET_A = (215, 90, 1215, 890)       # the drawing's preview, left half ...
SHEET_B = (705, 90, 1705, 890)       # ... and right half

WINDOW_BOX = (100, 18, 1820, 988)  # the app's window in the source film; the film's captions are below it

STEPS = ["Describe", "Change", "Check", "Fix", "Draw", "Export"]

# The cut: (source start, source end, speed, crop at start, crop at end, step 0..6, kicker, headline, kind).
# kind "quote" types the headline out like a message; "hook" is the opening, before step 1.
SCENES = [
    (89.56, 92.89, 1.35, SECTION, PART, 0, "OPENFILLET",
     "One sentence in. A real, machinable CAD part out.", "hook"),
    (8.75, 11.93, 1.0, VIEW, VIEW, 1, "1  ·  DESCRIBE THE PART",
     "\u201cMake a pillow block for a 6204 bearing: a 170 x 46 x 14 mm base with two M10 clearance holes 136 mm "
     "apart, the shaft 55 mm above the bottom\u2026 Grey cast iron.\u201d", "quote"),
    (12.96, 24.42, 1.5, VIEW, PART, 1, "1  ·  IT BUILDS IT IN FREECAD",
     "Real geometry, tool call by tool call. Every step is one undo step.", ""),
    (24.52, 32.41, 1.4, PART, VIEW, 2, "2  ·  CHANGE YOUR MIND",
     "\u201cThe shaft is 30 mm now.\u201d Changed in place: the model is parametric.", ""),
    (32.51, 39.11, 1.5, WORK, WORK, 3, "3  ·  CHECK IT FOR CNC MILLING",
     "One click on the ribbon. No model call, no tokens.", ""),
    (39.15, 42.1, 1.0, REPORT, REPORT, 3, "3  ·  CHECK IT FOR CNC MILLING",
     "Found: two sharp inside corners an end mill can't cut.", ""),
    (42.2, 61.15, 3.4, WORK, WORK, 4, "4  ·  FIX IT YOURSELF",
     "Pick the two edges in the 3D view and fillet them.", ""),
    (61.25, 67.52, 1.5, WORK, REPORT, 4, "4  ·  FIX IT YOURSELF",
     "Check again: ready to mill.", ""),
    (70.71, 77.42, 2.2, VIEW, VIEW, 5, "5  ·  ASK FOR THE DRAWING",
     "\u201cMake an A3 drawing with a section through the bore and export it as PDF.\u201d", "quote"),
    (79.34, 85.71, 1.1, SHEET_A, SHEET_B, 5, "5  ·  ASK FOR THE DRAWING",
     "Views, section A\u2013A, dimensions and hole callouts. PDF, SVG and DXF.", ""),
    (87.2, 96.42, 1.5, VIEW, SECTION, 6, "6  ·  IT IS REAL CAD",
     "Cut it open with a section plane, turn it around\u2026", ""),
    (96.52, 99.42, 1.0, WORK, WORK, 6, "6  ·  IT IS REAL CAD",
     "\u2026and download STEP for any other CAD program.", ""),
]
END_SECONDS, FADE_SECONDS = 4.5, 0.4

# layouts: canvas, panel box, text box, headline size, quote size, step bar position
LAYOUTS = {
    "linkedin": {"size": (1080, 1350), "panel": (40, 372, 1040, 1172), "text": (52, 56, 1028, 352),
                 "kicker": 27, "headline": 52, "quote": 37, "steps": 1218, "disclosure": 1296},
    "square": {"size": (1080, 1080), "panel": (165, 238, 915, 838), "text": (52, 40, 1028, 228),
               "kicker": 24, "headline": 42, "quote": 30, "steps": 878, "disclosure": 1034},
    "web": {"size": (1600, 900), "panel": (600, 66, 1560, 834), "text": (64, 230, 548, 650),
            "kicker": 22, "headline": 42, "quote": 30, "steps": 700, "disclosure": 846},
}


def log(text):
    print(text, flush=True)


def pil():
    try:
        from PIL import Image, ImageDraw, ImageFilter, ImageFont
    except ImportError:
        raise SystemExit("Pillow is needed: pip install pillow")
    return Image, ImageDraw, ImageFilter, ImageFont


_FONTS = {}


def font(weight, size):
    """Inter if it is installed, else Avenir Next (macOS), DejaVu (Linux) or Arial (Windows)."""
    key = (weight, size)
    if key in _FONTS:
        return _FONTS[key]
    ImageFont = pil()[3]
    avenir = {"bold": 0, "demi": 2, "medium": 5, "regular": 7}[weight]
    tries = [("Inter-%s.otf" % {"bold": "Bold", "demi": "SemiBold", "medium": "Medium", "regular": "Regular"}[weight], 0),
             ("Avenir Next.ttc", avenir),
             ("DejaVuSans-Bold.ttf" if weight in ("bold", "demi") else "DejaVuSans.ttf", 0),
             ("arialbd.ttf" if weight in ("bold", "demi") else "arial.ttf", 0)]
    folders = [os.path.expanduser("~/Library/Fonts"), "/Library/Fonts", "/System/Library/Fonts",
               "/usr/share/fonts/opentype/inter", "/usr/share/fonts/truetype/dejavu", "C:\\Windows\\Fonts"]
    for name, index in tries:
        for folder in folders:
            try:
                _FONTS[key] = ImageFont.truetype(os.path.join(folder, name), size, index=index)
                return _FONTS[key]
            except OSError:
                pass
    _FONTS[key] = ImageFont.load_default(size)
    return _FONTS[key]


def wrap(draw, text, fnt, width):
    lines, line = [], ""
    for word in text.split(" "):
        test = (line + " " + word).strip()
        if line and draw.textlength(test, font=fnt) > width:
            lines.append(line)
            line = word
        else:
            line = test
    if line:
        lines.append(line)
    return lines


def ease(u):
    u = min(max(u, 0.0), 1.0)
    return u * u * (3 - 2 * u)


def lerp_box(a, b, u):
    return tuple(a[i] + (b[i] - a[i]) * u for i in range(4))


def clamp_box(box):
    """Keep a crop inside the app's window (never the film's own captions), moving it rather than squashing it."""
    x0, y0, x1, y1 = box
    w, h = x1 - x0, y1 - y0
    left, top, right, bottom = WINDOW_BOX
    x0 = min(max(x0, left), right - w)
    y0 = min(max(y0, top), bottom - h)
    return (x0, y0, x0 + w, y0 + h)


class Layout:
    def __init__(self, name):
        Image, ImageDraw, ImageFilter, _f = pil()
        self.name = name
        self.spec = LAYOUTS[name]
        self.size = self.spec["size"]
        w, h = self.size
        column = Image.new("RGB", (1, h))
        column.putdata([tuple(round(BG_TOP[i] + (BG_BOTTOM[i] - BG_TOP[i]) * y / (h - 1)) for i in range(3))
                        for y in range(h)])
        self.plain = column.resize((w, h))
        px0, py0, px1, py1 = self.spec["panel"]
        self.panel_size = (px1 - px0, py1 - py0)
        radius = 22
        # the panel's glow and shadow, drawn once
        self.backdrop = self.plain.copy()
        glow = Image.new("L", (w, h), 0)
        ImageDraw.Draw(glow).rounded_rectangle((px0 - 4, py0 + 6, px1 + 4, py1 + 18), radius + 6, fill=150)
        self.backdrop.paste(Image.new("RGB", (w, h), (2, 6, 23)), (0, 0), glow.filter(ImageFilter.GaussianBlur(22)))
        mask = Image.new("L", (self.panel_size[0] * 3, self.panel_size[1] * 3), 0)
        ImageDraw.Draw(mask).rounded_rectangle((0, 0, mask.width - 1, mask.height - 1), radius * 3, fill=255)
        self.mask = mask.resize(self.panel_size, Image.LANCZOS)
        self.footer = self._footer()
        self._text_cache = {}

    def _footer(self):
        """The disclosure line, as an RGBA layer."""
        Image, ImageDraw, _filter, _f = pil()
        layer = Image.new("RGBA", self.size, (0, 0, 0, 0))
        d = ImageDraw.Draw(layer)
        s = self.spec
        if self.name == "web":
            x0, _y0, x1, _y1 = s["text"]
            f = font("regular", 17)
            lines = wrap(d, DISCLOSURE, f, x1 - x0)
            y = s["disclosure"] - len(lines) * 24
            for line in lines:
                d.text((x0, y), line, font=f, fill=DIM)
                y += 24
        else:
            f = font("regular", 22 if self.name == "linkedin" else 19)
            lines = wrap(d, DISCLOSURE, f, self.size[0] - 120)
            y = s["disclosure"]
            for line in lines:
                d.text((self.size[0] / 2, y), line, font=f, fill=DIM, anchor="ma")
                y += f.size * 1.35
        return layer

    def steps_bar(self, d, step):
        """Six labelled dots; the ones done are filled, the current one is bright."""
        s = self.spec
        f = font("demi", 18 if self.name != "linkedin" else 21)
        if self.name == "web":
            x0, _y, x1, _y1 = s["text"]
            gap = (x1 - x0) / len(STEPS)
            xs = [x0 + gap * (i + 0.5) for i in range(len(STEPS))]
        else:
            gap = min(160, (self.size[0] - 100) / len(STEPS))
            left = (self.size[0] - gap * len(STEPS)) / 2
            xs = [left + gap * (i + 0.5) for i in range(len(STEPS))]
        y = s["steps"]
        d.line((xs[0], y, xs[-1], y), fill=(51, 65, 85), width=3)
        if step > 1:
            d.line((xs[0], y, xs[step - 1], y), fill=ACCENT, width=3)
        for i, (x, label) in enumerate(zip(xs, STEPS)):
            n = i + 1
            r = 9 if n == step else 7
            colour = ACCENT if n <= step else (71, 85, 105)
            d.ellipse((x - r, y - r, x + r, y + r), fill=colour)
            d.text((x, y + 20), label, font=f, fill=WHITE if n == step else (SOFT if n < step else DIM), anchor="ma")

    def text_layer(self, scene, typed=None):
        """The kicker, the headline and the steps for a scene, as an RGBA layer. typed: characters shown."""
        key = (id(scene), typed)
        if key in self._text_cache:
            return self._text_cache[key]
        Image, ImageDraw, _filter, _f = pil()
        _a, _b, _speed, _c0, _c1, step, kicker, headline, kind = scene
        s = self.spec
        layer = Image.new("RGBA", self.size, (0, 0, 0, 0))
        d = ImageDraw.Draw(layer)
        x0, y0, x1, y1 = s["text"]
        quote = kind == "quote"
        hf = font("demi" if quote else "bold", s["quote"] if quote else s["headline"])
        kf = font("bold", s["kicker"])
        lines = wrap(d, headline, hf, x1 - x0)  # wrapped whole, so typing does not move words between lines
        line_h = hf.size * (1.3 if quote else 1.18)
        block = kf.size * 1.9 + line_h * len(lines)
        centred = self.name != "web"
        top = y0 + max(0, (y1 - y0 - block) / 2)
        cx = (x0 + x1) / 2
        d.text((cx if centred else x0, top), kicker, font=kf, fill=ACCENT, anchor="ma" if centred else "la")
        y = top + kf.size * 1.9
        left = typed if typed is not None else len(headline)
        for line in lines:
            shown = line[:max(0, left)]
            left -= len(line) + 1
            if shown:
                d.text((cx if centred else x0, y), shown, font=hf, fill=WHITE if not quote else (226, 232, 240),
                       anchor="ma" if centred else "la")
            y += line_h
        if kind != "hook":
            self.steps_bar(d, step)
        elif self.name == "web":
            pass
        self._text_cache[key] = layer
        if len(self._text_cache) > 400:
            self._text_cache.clear()
        return layer

    def end_card(self):
        Image, ImageDraw, _filter, _f = pil()
        img = self.plain.copy()
        d = ImageDraw.Draw(img)
        w, h = self.size
        big = {"linkedin": 104, "square": 92, "web": 88}[self.name]
        mid = {"linkedin": 40, "square": 36, "web": 34}[self.name]
        lines = [("bold", big, WHITE, "OpenFillet", 28),
                 ("medium", mid, SOFT, "Say what the part should be.", 8),
                 ("medium", mid, SOFT, "It builds real, editable CAD in FreeCAD.", 56),
                 ("regular", round(mid * 0.8), DIM, "Open source  \u00b7  Claude, GPT, Gemini or a local model", 30),
                 ("demi", round(mid * 0.85), ACCENT, URL, 0)]
        total = sum(size * 1.25 + gap for _w, size, _c, _t, gap in lines)
        y = (h - total) / 2
        for weight, size, colour, text, gap in lines:
            d.text((w / 2, y), text, font=font(weight, size), fill=colour, anchor="ma")
            y += size * 1.25 + gap
        return img


def source_frames(start, end, speed):
    """Yield the source film's frames from start to end (seconds), played at speed, as PIL images."""
    Image = pil()[0]
    ffmpeg = shutil.which("ffmpeg") or "ffmpeg"
    proc = subprocess.Popen(
        [ffmpeg, "-loglevel", "error", "-ss", "%.3f" % start, "-t", "%.3f" % (end - start), "-i", SOURCE,
         "-vf", "setpts=(PTS-STARTPTS)/%.4f,fps=%d" % (speed, FPS), "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
        stdout=subprocess.PIPE)
    n = SRC_SIZE[0] * SRC_SIZE[1] * 3
    try:
        while True:
            buf = proc.stdout.read(n)
            if len(buf) < n:
                break
            yield Image.frombytes("RGB", SRC_SIZE, buf)
    finally:
        proc.stdout.close()
        proc.wait()


def scene_length(scene):
    a, b, speed = scene[:3]
    return (b - a) / speed


def render(layout, only_scene=None):
    """Yield the frames of one version."""
    Image = pil()[0]
    px0, py0, _px1, _py1 = layout.spec["panel"]
    last = None
    for index, scene in enumerate(SCENES):
        if only_scene is not None and index != only_scene:
            continue
        a, b, speed, c0, c1, _step, _k, headline, kind = scene
        length = scene_length(scene)
        total = max(1, round(length * FPS))
        type_frames = round(min(length * 0.75, 0.035 * FPS * len(headline))) if kind == "quote" else 0
        for k, frame in enumerate(source_frames(a, b, speed)):
            u = ease(k / max(1, total - 1))
            box = clamp_box(lerp_box(c0, c1, u))
            view = frame.resize(layout.panel_size, Image.LANCZOS, box=box)
            img = layout.backdrop.copy()
            img.paste(view, (px0, py0), layout.mask)
            typed = None
            if type_frames and k < type_frames:
                typed = int(len(headline) * k / type_frames)
            text = layout.text_layer(scene, typed)
            if k < 6 and index > 0 and kind != "quote":  # the new caption fades in
                text = text.copy()
                text.putalpha(text.getchannel("A").point(lambda v, k=k: int(v * (k + 1) / 7)))
            img.paste(text, (0, 0), text)
            img.paste(layout.footer, (0, 0), layout.footer)
            last = img
            yield img
    if only_scene is not None:
        return
    end = layout.end_card()
    fade = round(FADE_SECONDS * FPS)
    for k in range(round(END_SECONDS * FPS)):
        yield Image.blend(last, end, (k + 1) / fade) if k < fade else end


def encode(layout, path, audio):
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise SystemExit("ffmpeg is needed to write the films")
    w, h = layout.size
    cmd = [ffmpeg, "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", "%dx%d" % (w, h),
           "-r", str(FPS), "-i", "-"]
    if audio:  # some feeds handle a file without a sound track badly: give it a silent one
        cmd += ["-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=48000", "-shortest",
                "-c:a", "aac", "-b:a", "64k"]
    else:
        cmd += ["-an"]
    cmd += ["-c:v", "libx264", "-preset", "slow", "-crf", "19", "-profile:v", "high", "-pix_fmt", "yuv420p",
            "-movflags", "+faststart", path]
    enc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    first = None
    for img in render(layout):
        if first is None:
            first = img.copy()
        enc.stdin.write(img.tobytes())
    enc.stdin.close()
    if enc.wait() != 0:
        raise SystemExit("ffmpeg could not write %s" % path)
    log("wrote %s (%d KB)" % (os.path.relpath(path, ROOT), os.path.getsize(path) // 1024))
    return first


def webm(mp4, path):
    ffmpeg = shutil.which("ffmpeg")
    r = subprocess.run([ffmpeg, "-y", "-loglevel", "error", "-i", mp4, "-c:v", "libvpx-vp9", "-b:v", "0",
                        "-crf", "36", "-row-mt", "1", "-deadline", "good", "-cpu-used", "2", "-an", path])
    if r.returncode != 0:
        log("could not write %s (no libvpx-vp9?); the MP4 is enough" % path)
        return
    log("wrote %s (%d KB)" % (os.path.relpath(path, ROOT), os.path.getsize(path) // 1024))


def stills(folder, names):
    os.makedirs(folder, exist_ok=True)
    for name in names:
        layout = Layout(name)
        for index, scene in enumerate(SCENES):
            frames = list(render(layout, only_scene=index))
            frames[len(frames) * 2 // 3].save(os.path.join(folder, "%s-%02d.png" % (name, index)))
        layout.end_card().save(os.path.join(folder, "%s-end.png" % name))
    log("wrote stills to %s" % folder)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--only", choices=sorted(LAYOUTS), help="make one version only")
    ap.add_argument("--out", default=OUT, help="where to write (default: docs/demo)")
    ap.add_argument("--stills", metavar="DIR", help="write a frame from every scene to DIR, no films")
    args = ap.parse_args(argv)
    web = os.path.join(args.out, "openfillet-web.mp4")
    if not os.path.exists(SOURCE):
        raise SystemExit("%s is missing: run tools/demo/make_demo.py first" % os.path.relpath(SOURCE, ROOT))
    if args.stills:
        stills(args.stills, [args.only] if args.only else sorted(LAYOUTS))
        return 0
    log("length: %.1f s" % (sum(scene_length(s) for s in SCENES) + END_SECONDS))
    os.makedirs(args.out, exist_ok=True)
    for name in [args.only] if args.only else ["linkedin", "square", "web"]:
        layout = Layout(name)
        if name == "web":
            first = encode(layout, web, audio=False)
            first.convert("RGB").save(os.path.join(args.out, "openfillet-web-poster.jpg"), quality=88)
            webm(web, os.path.join(args.out, "openfillet-web.webm"))
        else:
            encode(layout, os.path.join(args.out, "openfillet-%s.mp4" % name), audio=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
