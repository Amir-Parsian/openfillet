"""A model for the tests of reviews, without FreeCAD: boxes as openfillet/scene/snapshot.py describes them.

A box is "name:x:length": ``length`` × 10 × 10 mm, its corner at ``x``."""

import json
from array import array

from openfillet.scene.model import b64

# of a unit box: each face's corners, and each edge's ends
FACES = [[(0, 0, 0), (0, 0, 1), (0, 1, 1), (0, 1, 0)], [(1, 0, 0), (1, 1, 0), (1, 1, 1), (1, 0, 1)],
         [(0, 0, 0), (1, 0, 0), (1, 0, 1), (0, 0, 1)], [(0, 1, 0), (0, 1, 1), (1, 1, 1), (1, 1, 0)],
         [(0, 0, 0), (0, 1, 0), (1, 1, 0), (1, 0, 0)], [(0, 0, 1), (1, 0, 1), (1, 1, 1), (0, 1, 1)]]
EDGES = [(a, b) for a in [(x, y, z) for x in (0, 1) for y in (0, 1) for z in (0, 1)]
         for b in [(x, y, z) for x in (0, 1) for y in (0, 1) for z in (0, 1)]
         if a < b and sum(p != q for p, q in zip(a, b)) == 1]


def box(spec):
    name, x, length = (spec.split(":") + ["0", "20"])[:3] if ":" in spec else (spec, "0", "20")
    x, size = float(x), (float(length), 10.0, 10.0)

    def at(p):
        return [x + p[0] * size[0], p[1] * size[1], p[2] * size[2]]

    def mid(points):
        return [sum(at(p)[i] for p in points) / len(points) for i in range(3)]

    positions, indices, lines = array("f"), array("I"), array("f")
    face_marks, edge_marks = array("d"), array("d")
    for n, corners in enumerate(FACES):
        for p in corners:
            positions.extend(at(p))
        indices.extend([n * 4 + i for i in (0, 1, 2, 0, 2, 3)])
        flat = n // 2
        face_marks.extend([size[(flat + 1) % 3] * size[(flat + 2) % 3]] + mid(corners))
    for ends in EDGES:
        for p in ends:
            lines.extend(at(p))
        edge_marks.extend([sum(abs(a - b) for a, b in zip(at(ends[0]), at(ends[1])))] + mid(ends))
    volume = size[0] * 100
    part = {"name": name, "label": name.capitalize(), "volume": volume, "area": 2 * (100 + 20 * size[0]),
            "center": mid(FACES[0] + FACES[1]), "box": at((0, 0, 0)) + at((1, 1, 1)), "counts": [1, 6, 12],
            "shape": "shape %s" % length, "place": "place %s %s" % (x, length), "material": "Steel",
            "mass": volume * 0.00785, "color": "#8090a0"}
    shown = {"name": name, "label": name.capitalize(), "type": "Part::Box", "kind": "shape", "color": [.5, .6, .7],
             "opacity": 1.0, "closed": True, "faces": 6, "edges": 12, "triangles": 12, "positions": b64(positions),
             "indices": b64(indices), "face_tris": b64(array("I", range(0, 13, 2))),
             "face_verts": b64(array("I", range(0, 25, 4))), "edge_positions": b64(lines),
             "edge_verts": b64(array("I", range(0, 25, 2))), "face_marks": b64(face_marks),
             "edge_marks": b64(edge_marks)}
    rows = {"name": name, "label": name.capitalize(), "type": "Part::Box", "rows": [["Length", "%s mm" % length]]}
    return part, shown, rows


def snapshot(specs):
    made = [box(s) for s in specs]
    parts = [m[0] for m in made]
    bounds = [min(p["box"][i] for p in parts) for i in range(3)] + [max(p["box"][i] for p in parts)
                                                                     for i in range(3, 6)] if parts else None
    return {"scene": {"bounds": bounds, "objects": [m[1] for m in made], "coarsened": False, "skipped": []},
            "parts": parts, "objects": [m[2] for m in made],
            "totals": {"parts": len(parts), "size": "1 × 2 × 3 mm", "volume": sum(p["volume"] for p in parts),
                       "mass": sum(p["mass"] for p in parts), "no_material": 0}}


def snapshot_file(path):
    """For the FakeBackend of test_web, whose model file is a JSON list of names."""
    with open(path) as fh:
        return snapshot([name.replace("tool:", "", 1) for name in json.load(fh)])
