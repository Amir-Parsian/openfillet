"""Cut the top of the README from the films: a half-minute showreel and a picture for each capability film.

GitHub plays an animated image in a README, but not a video file from the repository. So the README opens
with ``docs/demo/preview.webp``: six results moving at once, then one scene per capability with its number
in large type. Under it, a picture per capability film links to the film.

The sources are the recorded films in ``docs/demo/`` (``make_demo.py``, ``make_capabilities.py``): the real app
with a real FreeCAD and real solvers, and scripted model replies, which a line in the reel says. The picture
is only cropped and played faster. The numbers in ``SCENES`` are the ones the films show: after recording
a film again, check them against it.

Needs Pillow with WebP and ``ffmpeg``. Run from the repository root:

    python3 tools/demo/make_reel.py                # preview.webp and the pictures (about a minute)
    python3 tools/demo/make_reel.py --stills DIR   # the last frame of every scene, to check the crops
"""

import argparse
import os
import subprocess
import sys

from make_social import ACCENT, DIM, ROOT, SOFT, WHITE, ease, font, lerp_box, pil, wrap

DEMO = os.path.join(ROOT, "docs", "demo")
FPS = 10
SIZE = (1200, 630)
BG = (15, 23, 42)  # one flat colour: a gradient costs bytes in every frame
RED, GREEN = (248, 113, 113), (74, 222, 128)
PANEL = (380, 28, 1172, 600)
TEXT_X, TEXT_W = 32, 322
DISCLOSURE = "Real app, real solvers. The model's replies are a scripted replay."

# Crops in the films' pixels (1920 x 1080). The app's 3D view spans about 812..1776 x 232..928.
VIEW = (812, 232, 1776, 928)
RENDER = (390, 134, 1524, 953)      # the rendered picture, opened from the chat
FLAT = (400, 145, 1515, 950)        # the flat pattern's preview
SHEET_A = (215, 120, 1215, 842)     # the drawing's preview, left part ...
SHEET_B = (600, 120, 1600, 842)     # ... and right part

# The opening: film, start (s), crop, label. Each tile also becomes the film's picture in the README.
TILES = [
    ("strength", 31.65, (1090, 232, 1776, 636), "Stress"),
    ("motion", 31.3, (1090, 232, 1715, 600), "Motion"),
    ("wind", 26.9, (1085, 240, 1765, 640), "Wind"),
    ("sheet-metal", 25.9, (812, 300, 1776, 867), "Sheet metal"),
    ("printing", 34.2, (812, 290, 1776, 857), "3D printing"),
    ("assembly-render", 33.0, (390, 190, 1524, 857), "Assemblies"),
]
# the moment of each film its picture shows
PICTURES = {"strength": 30.0, "motion": 35.0, "wind": 24.0, "sheet-metal": 28.5, "printing": 36.3,
            "assembly-render": 34.0}
TILE_SECONDS = 2.4
TITLE = "Describe a part. Get it designed, tested and ready to make."

# The scenes: kicker, large text, its colour, a line under it, clips of (film, start, end, speed, crop, crop
# at the end). A large text in quotation marks is a request, typed out.
SCENES = [
    ("You ask", "\u201cA 120 kg motor hangs on the end of a wall bracket\u2026 Check it with FEA for a safety factor "
     "of 2 and strengthen it until it passes.\u201d", WHITE, "",
     [("strength", 15.4, 19.4, 1.2, VIEW, VIEW)]),
    ("Safety factor, by CalculiX", "1.08", RED, "Too weak for the motor, so it adds a gusset and checks again.",
     [("strength", 20.7, 21.2, 0.3, VIEW, VIEW), ("strength", 21.9, 22.9, 0.9, VIEW, VIEW)]),
    ("Safety factor, redesigned", "2.89", GREEN, "The stronger bracket holds. You asked for 2.",
     [("strength", 29.9, 30.9, 1.4, VIEW, VIEW), ("strength", 31.65, 34.0, 1.2, VIEW, VIEW)]),
    ("Motion", "20 N\u00b7m", WHITE, "peak motor torque to swing this arm up in 0.3\u00a0s, simulated.",
     [("motion", 31.2, 34.8, 1.1, VIEW, VIEW)]),
    ("Wind, by OpenFOAM", "450 N", WHITE, "of drag on the sign at 30\u00a0m/s. The pole holds.",
     [("wind", 18.9, 19.6, 1.0, VIEW, VIEW), ("wind", 26.4, 29.6, 1.4, VIEW, VIEW)]),
    ("Sheet metal", "\u20ac16.75", WHITE, "estimated per piece for 20, with the flat pattern for the laser.",
     [("sheet-metal", 25.6, 28.2, 1.6, VIEW, VIEW), ("sheet-metal", 33.0, 34.8, 1.0, FLAT, FLAT)]),
    ("3D printing", "1 h 13 min", WHITE, "and 14 g of PETG, sliced by PrusaSlicer. Inserts and screws in place.",
     [("printing", 13.7, 24.5, 6.0, VIEW, VIEW), ("printing", 34.3, 36.6, 1.5, VIEW, VIEW)]),
    ("Assemblies", "Gear stage", WHITE, "Catalogue gears and bearings, assembled, exploded and rendered.",
     [("assembly-render", 15.6, 21.8, 4.0, VIEW, VIEW), ("assembly-render", 33.0, 35.0, 1.0, RENDER, RENDER)]),
    ("Drawings", "A3 drawing", WHITE, "Views, a section, dimensions and hole callouts, as PDF, SVG and DXF.",
     [("demo", 80.0, 83.2, 1.2, SHEET_A, SHEET_B)]),
]


def film(name):
    return os.path.join(DEMO, "openfillet-demo.mp4" if name == "demo" else "capabilities/%s.mp4" % name)


def clip(name, start, end, speed, crop0, crop1, size):
    """A stretch of a film as images of the given size; the crop moves from crop0 to crop1."""
    Image = pil()[0]
    raw = subprocess.run(
        ["ffmpeg", "-v", "error", "-ss", "%.3f" % start, "-t", "%.3f" % (end - start), "-i", film(name), "-vf",
         "setpts=(PTS-STARTPTS)/%.4f,fps=%d" % (speed, FPS), "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
        check=True, stdout=subprocess.PIPE).stdout
    step = 1920 * 1080 * 3
    count = len(raw) // step
    if not count:
        raise SystemExit("no frames in %s at %.1f s" % (film(name), start))
    for i in range(count):
        frame = Image.frombytes("RGB", (1920, 1080), raw[i * step:(i + 1) * step])
        box = lerp_box(crop0, crop1, ease(i / max(1, count - 1)))
        yield frame.resize(size, Image.LANCZOS, box=box)


def rounded(size, radius=16):
    Image, ImageDraw = pil()[:2]
    mask = Image.new("L", (size[0] * 3, size[1] * 3), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, mask.width - 1, mask.height - 1), radius * 3, fill=255)
    return mask.resize(size, Image.LANCZOS)


def opening():
    """Six films at once under the title."""
    Image, ImageDraw = pil()[:2]
    base = Image.new("RGB", SIZE, BG)
    d = ImageDraw.Draw(base)
    d.text((SIZE[0] / 2, 54), TITLE, font=font("bold", 38), fill=WHITE, anchor="mm")
    w, h, gap, left, top = 370, 218, 17, 28, 102
    streams = [clip(name, t, t + TILE_SECONDS, 1.0, crop, crop, (w, h)) for name, t, crop, _label in TILES]
    mask = rounded((w, h))
    for views in zip(*streams):
        img = base.copy()
        d = ImageDraw.Draw(img)
        for i, view in enumerate(views):
            x, y = left + (i % 3) * (w + gap), top + (i // 3) * (h + gap)
            img.paste(view, (x, y), mask)
            f, label = font("bold", 20), TILES[i][3]
            d.rounded_rectangle((x + 12, y + h - 44, x + 36 + d.textlength(label, font=f), y + h - 12), 16, fill=BG)
            d.text((x + 24, y + h - 28), label, font=f, fill=WHITE, anchor="lm")
        d.text((SIZE[0] / 2, 594), DISCLOSURE, font=font("medium", 18), fill=DIM, anchor="mm")
        yield img


def column(index, typed=None):
    """A scene's frame without its picture: the text on the left and the bar that counts the scenes."""
    Image, ImageDraw = pil()[:2]
    kicker, large, colour, line, _clips = SCENES[index]
    img = Image.new("RGB", SIZE, BG)
    d = ImageDraw.Draw(img)
    request = large.startswith("\u201c")
    size = 30 if request else 76
    while not request and d.textlength(large, font=font("bold", size)) > TEXT_W:
        size -= 1
    big, small = font("demi" if request else "bold", size), font("medium", 27)
    rows = wrap(d, large, big, TEXT_W) if request else [large]
    under = wrap(d, line, small, TEXT_W) if line else []
    y = (SIZE[1] - 50 - 44 - len(rows) * size * 1.32 - len(under) * 36) / 2
    d.text((TEXT_X, y), kicker, font=font("bold", 24), fill=ACCENT)
    y += 44
    left = len(large) if typed is None else typed
    for row in rows:
        d.text((TEXT_X, y), row[:max(0, left)], font=big, fill=colour)
        left -= len(row) + 1
        y += size * 1.32
    for row in under:
        d.text((TEXT_X, y), row, font=small, fill=SOFT)
        y += 36
    each = TEXT_W / len(SCENES)
    for i in range(len(SCENES)):
        x = TEXT_X + i * each
        d.rounded_rectangle((x, 536, x + each - 6, 540), 2, fill=ACCENT if i <= index else (51, 65, 85))
    for i, row in enumerate(wrap(d, DISCLOSURE, font("medium", 17), TEXT_W)):
        d.text((TEXT_X, 554 + i * 22), row, font=font("medium", 17), fill=DIM)
    return img


def scene(index):
    size = (PANEL[2] - PANEL[0], PANEL[3] - PANEL[1])
    mask, whole = rounded(size), column(index)
    large = SCENES[index][1]
    n = 0
    for part in SCENES[index][4]:
        for view in clip(*part, size=size):
            typing = large.startswith("\u201c") and (n + 1) * 7 < len(large)
            img = column(index, (n + 1) * 7) if typing else whole.copy()
            img.paste(view, PANEL[:2], mask)
            n += 1
            yield img


def reel():
    """Every frame, with hard cuts: a fade leaves blocks of the scene before it in an animated WebP."""
    yield from opening()
    for i in range(len(SCENES)):
        yield from scene(i)


def pictures():
    for name, _start, crop, _label in TILES:
        t = PICTURES[name]
        image = next(clip(name, t, t + 0.2, 1.0, crop, crop, (640, 376)))
        path = os.path.join(DEMO, "capabilities", name + ".webp")
        image.save(path, quality=82, method=6)
        print("wrote %s (%d KB)" % (os.path.relpath(path, ROOT), os.path.getsize(path) // 1024))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--stills", metavar="DIR", help="write the last frame of every scene to DIR, nothing else")
    args = ap.parse_args(argv)
    if args.stills:
        os.makedirs(args.stills, exist_ok=True)
        for i, frames in enumerate([opening()] + [scene(i) for i in range(len(SCENES))]):
            list(frames)[-1].save(os.path.join(args.stills, "%02d.png" % i))
        return 0
    pictures()
    frames = list(reel())
    path = os.path.join(DEMO, "preview.webp")
    # below a quality of about 75, blocks of a faded highlight stay on the part and the grid
    frames[0].save(path, save_all=True, append_images=frames[1:], duration=1000 // FPS, loop=0, quality=75,
                   method=4, minimize_size=True)
    print("wrote %s: %.1f s, %.1f MB" % (os.path.relpath(path, ROOT), len(frames) / FPS,
                                         os.path.getsize(path) / 1e6))
    return 0


if __name__ == "__main__":
    sys.exit(main())
