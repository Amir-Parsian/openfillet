"""A picture of a G-code program: the toolpaths seen from above as SVG, cuts shaded by depth (light near
the stock's top, dark at the bottom), rapids as thin dashed lines, over the stock's outline. Made from
:func:`openfillet.cam.gcode.parse`, so it shows what the controller will do, in program coordinates."""

from typing import List, Optional, Sequence, Tuple

from .gcode import Segment, _num

SHADES = ("#c6dbef", "#9ecae1", "#6baed6", "#4292c6", "#2171b5", "#08519c", "#08306b")
RAPID = "#d94801"
PAD = 10.0  # mm around the stock
WIDTH = 800  # px


def _esc(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


def svg(segs: Sequence[Segment], stock: Tuple[float, float, float, float], depth: float, title: str = "",
        legend: Optional[str] = None) -> str:
    """``stock`` is (xmin, ymin, xmax, ymax) in program coordinates, ``depth`` how deep the stock goes
    below Z0 (for the shades)."""
    x0, y0, x1, y1 = stock
    lo_x, lo_y, hi_x, hi_y = x0 - PAD, y0 - PAD, x1 + PAD, y1 + PAD
    for s in segs:
        if s.kind == "dwell":
            continue
        for p in s.path(8):
            lo_x, lo_y, hi_x, hi_y = min(lo_x, p[0]), min(lo_y, p[1]), max(hi_x, p[0]), max(hi_y, p[1])
    w, h = hi_x - lo_x, hi_y - lo_y
    scale = WIDTH / w if w > 0 else 1.0
    stroke = max(w, h) / 600.0

    def pt(p: Sequence[float]) -> str:
        return "%s,%s" % (_num(p[0], 2), _num(-p[1], 2))  # SVG's y points down

    def shade(z: float) -> int:
        if depth <= 0:
            return len(SHADES) - 1
        return max(0, min(len(SHADES) - 1, int(-z / depth * len(SHADES))))

    # consecutive moves of one kind and shade make one polyline
    runs: List[Tuple[str, List[str]]] = []
    for s in segs:
        if s.kind == "dwell" or s.length <= 0:
            continue
        if s.kind == "rapid":
            key = "rapid"
        elif s.end[2] >= 0 and s.start[2] >= 0:
            key = "air"  # feeding above the stock (leads in, air cuts)
        else:
            key = "cut%d" % shade(min(s.start[2], s.end[2]))
        pts = [pt(p) for p in s.path()]
        if runs and runs[-1][0] == key and runs[-1][1][-1] == pts[0]:
            runs[-1][1].extend(pts[1:])
        else:
            runs.append((key, pts))
    cut_runs = [r for r in runs if r[0].startswith("cut")]
    cut_runs.sort(key=lambda r: int(r[0][3:]))  # deeper cuts drawn on top
    out = ['<svg xmlns="http://www.w3.org/2000/svg" width="%d" height="%d" viewBox="%s %s %s %s">'
           % (WIDTH, int(round(h * scale)) + 40, _num(lo_x, 2), _num(-hi_y - 40 / scale, 2), _num(w, 2),
              _num(h + 40 / scale, 2))]
    if title:
        out.append("<title>%s</title>" % _esc(title))
    out.append('<rect x="%s" y="%s" width="%s" height="%s" fill="#ffffff"/>'
               % (_num(lo_x, 2), _num(-hi_y - 40 / scale, 2), _num(w, 2), _num(h + 40 / scale, 2)))
    out.append('<rect x="%s" y="%s" width="%s" height="%s" fill="#f7f4ec" stroke="#8c6d31" stroke-width="%s"/>'
               % (_num(x0, 2), _num(-y1, 2), _num(x1 - x0, 2), _num(y1 - y0, 2), _num(stroke * 2, 3)))
    for key, pts in [r for r in runs if r[0] == "rapid"]:
        out.append('<polyline points="%s" fill="none" stroke="%s" stroke-width="%s" stroke-dasharray="%s %s" '
                   'opacity="0.6"/>' % (" ".join(pts), RAPID, _num(stroke, 3), _num(stroke * 4, 3), _num(stroke * 3, 3)))
    for key, pts in [r for r in runs if r[0] == "air"]:
        out.append('<polyline points="%s" fill="none" stroke="#969696" stroke-width="%s"/>'
                   % (" ".join(pts), _num(stroke, 3)))
    for key, pts in cut_runs:
        out.append('<polyline points="%s" fill="none" stroke="%s" stroke-width="%s" stroke-linejoin="round"/>'
                   % (" ".join(pts), SHADES[int(key[3:])], _num(stroke * 1.5, 3)))
    # the work zero
    out.append('<circle cx="0" cy="0" r="%s" fill="none" stroke="#000000" stroke-width="%s"/>'
               % (_num(stroke * 5, 3), _num(stroke, 3)))
    size = 12 / scale
    text = legend or ("%s. Cuts: light near the top, dark %s mm down. Dashed: rapids. Circle: X0 Y0."
                      % (title, _num(depth)))
    out.append('<text x="%s" y="%s" font-family="sans-serif" font-size="%s" fill="#252525">%s</text>'
               % (_num(lo_x + size, 2), _num(-hi_y - 15 / scale, 2), _num(size, 3), _esc(text)))
    out.append("</svg>")
    return "\n".join(out) + "\n"
