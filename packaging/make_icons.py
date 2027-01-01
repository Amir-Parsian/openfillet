"""Draw the app icon (openfillet/resources/icons/copilot.svg) as the bitmaps the installers need.

    python packaging/make_icons.py

Writes packaging/icons/openfillet.png (512 px, the Linux AppImage), openfillet.ico (Windows: the
setup program, shortcuts, Settings > Apps) and openfillet.icns (macOS), and a copy of the .ico into the
package for install.ps1's Settings > Apps entry. Needs Pillow; run it again when the SVG changes and
commit the results (the release workflow does not draw them).

The SVG is four polygons and a star, so they are drawn here from the same coordinates (64 x 64), four
times larger and scaled down for smooth edges; no SVG renderer is needed.
"""

import os
import sys

from PIL import Image, ImageDraw

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)

# (points, fill, outline, line width) in the SVG's 64 x 64 units
SHAPES = [
    ([(30, 6), (54, 18), (54, 44), (30, 56), (6, 44), (6, 18)], "#3d7bd9", "#1f3f73", 2.5),
    ([(6, 18), (30, 30), (54, 18), (30, 6)], "#7fb0ff", "#1f3f73", 2.5),
    ([(6, 18), (30, 30), (30, 56), (6, 44)], "#2f63b3", "#1f3f73", 2.5),
    ([(50, 34), (53, 43), (62, 46), (53, 49), (50, 58), (47, 49), (38, 46), (47, 43)], "#ffc83d", "#8a5a00", 1.5),
]


def draw(size: int) -> Image.Image:
    big = size * 4
    scale = big / 64.0
    img = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    for points, fill, outline, width in SHAPES:
        pts = [(x * scale, y * scale) for x, y in points]
        d.polygon(pts, fill=fill)
        w = max(1, int(round(width * scale)))
        d.line(pts + [pts[0]], fill=outline, width=w, joint="curve")
    # the cube's middle edge
    d.line([(30 * scale, 30 * scale), (30 * scale, 56 * scale)], fill="#1f3f73", width=max(1, int(round(2.5 * scale))))
    return img.resize((size, size), Image.LANCZOS)


def main() -> int:
    out = os.path.join(HERE, "icons")
    os.makedirs(out, exist_ok=True)
    draw(512).save(os.path.join(out, "openfillet.png"))
    ico_sizes = [16, 24, 32, 48, 64, 128, 256]
    draw(256).save(os.path.join(out, "openfillet.ico"), sizes=[(s, s) for s in ico_sizes])
    draw(1024).save(os.path.join(out, "openfillet.icns"))
    package_ico = os.path.join(ROOT, "openfillet", "resources", "icons", "openfillet.ico")
    draw(256).save(package_ico, sizes=[(s, s) for s in (16, 32, 48, 256)])
    for name in ("openfillet.png", "openfillet.ico", "openfillet.icns"):
        print(os.path.join(out, name), os.path.getsize(os.path.join(out, name)))
    print(package_ico, os.path.getsize(package_ico))
    return 0


if __name__ == "__main__":
    sys.exit(main())
