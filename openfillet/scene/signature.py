"""The shapes of a document as numbers, for the version history's fingerprint (``web/history.py``).

The numbers survive saving the model and opening it again, which the BREP files do not (they also hold
triangulations). Each geometry is measured once, in its own coordinates, and again only when it changes:
measuring every part of an assembly of 1,000 after each edit took 9 seconds.
"""

from __future__ import annotations

import hashlib
from typing import Any

from .shapes import shape_cache


def _r(x: float) -> float:
    x = float(x)
    if abs(x) >= 1e9:  # too large for six decimals to hide the last digit (a datum plane is 2e100 wide)
        return float("%.12g" % x)
    return round(x, 6) + 0.0  # (no -0.0)


def _describe(shape: Any, box: Any) -> Any:
    """What a shape looks like in numbers; ``box`` is its bounding box without a triangulation."""
    points = sorted((_r(v.X), _r(v.Y), _r(v.Z)) for v in shape.Vertexes)
    try:
        measures = (_r(shape.Volume), _r(shape.Area), _r(shape.Length))
    except Exception:
        measures = ()
    return (shape.ShapeType, len(shape.Solids), len(shape.Faces), len(shape.Edges), len(points), measures,
            tuple(_r(x) for x in (box.XMin, box.YMin, box.ZMin, box.XMax, box.YMax, box.ZMax)), points)


def _place(placement: Any) -> Any:
    return tuple(_r(x) for x in placement.toMatrix().A[:12])


class _Measured:
    def __init__(self, shape: Any, known: Any) -> None:
        self.shape = shape
        if shape.ShapeType == "Compound" and shape.SubShapes:
            # an assembly's: its parts and where they are, each measured once (and not again when another
            # part changes)
            back = shape.Placement.inverse()
            parts = [(known(s).digest, _place(back.multiply(s.Placement))) for s in shape.SubShapes]
            self.digest = hashlib.sha1(repr(parts).encode("utf-8")).hexdigest()
            return
        # a copy: FreeCAD takes the box of the shape's triangulation where it has one, which is smaller on
        # curved faces
        own = shape.copy()
        own.Placement = type(own.Placement)()
        self.digest = hashlib.sha1(repr(_describe(own, own.BoundBox)).encode("utf-8")).hexdigest()


def geometry_signature(ctx: Any, doc: Any) -> bytes:
    cache = shape_cache(ctx, "signature_shapes", lambda shape: _Measured(shape, cache.part))
    cache.start()
    lines = []
    for obj in doc.Objects:
        try:
            shape = getattr(obj, "Shape", None)
            if shape is None or shape.isNull():
                continue
            lines.append(repr((obj.Name, cache.find(obj, shape).digest, _place(shape.Placement))))
        except Exception as exc:
            lines.append(repr((obj.Name, type(exc).__name__)))
    cache.finish()
    return "\n".join(lines).encode("utf-8")


def first_signature(doc: Any) -> bytes:
    """The signature as it was up to version 0.6.0: every shape measured where it is placed. The history
    compares a project's model with it when it does not match the present one (see
    ``ProjectService._reloaded``)."""
    lines = []
    for obj in doc.Objects:
        try:
            shape = getattr(obj, "Shape", None)
            if shape is None or shape.isNull():
                continue
            try:
                box = shape.copy().BoundBox
            except Exception:
                box = shape.BoundBox
            lines.append(repr((obj.Name,) + _describe(shape, box)))
        except Exception as exc:
            lines.append(repr((obj.Name, type(exc).__name__)))
    return "\n".join(lines).encode("utf-8")
