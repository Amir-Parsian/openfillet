"""Knowing a geometry again without looking at it.

Meshing, measuring or fingerprinting a shape takes milliseconds, and an assembly asks for hundreds after
every change although most of its parts are the same few geometries and none of them changed. FreeCAD's
``Shape.hashCode()`` does not tell them apart: a recomputed shape can get the address, and so the hash, of
the shape it replaced, and a link's shape has another hash each time it is read. ``Shape.isPartner`` does
(the same geometry, wherever it is placed), as long as the shape it is compared with is kept alive, so a
:class:`ShapeCache` holds on to the shapes it knows.
"""

from __future__ import annotations

from typing import Any, Callable, Dict, List, Tuple

from ..tools.fc import is_link


def shape_cache(ctx: Any, name: str, make: Callable[[Any], Any]) -> "ShapeCache":
    """The tool context's cache called ``name``."""
    cache = ctx.state.get(name)
    if cache is None:
        cache = ctx.state[name] = ShapeCache(make)
    return cache


def same_geometry(a: Any, b: Any) -> bool:
    """Whether two shapes show the same geometry, each at its own place. The compound of a container
    (App::Part, a link to one) is put together again each time it is read, from the same parts."""
    if a.isPartner(b):
        return True
    if a.ShapeType != "Compound" or b.ShapeType != "Compound":
        return False
    xs, ys = a.SubShapes, b.SubShapes
    if not xs or len(xs) != len(ys):
        return False
    to_a, to_b = a.Placement.inverse(), b.Placement.inverse()
    return all(x.isPartner(y) and to_a.multiply(x.Placement).isSame(to_b.multiply(y.Placement), 1e-9)
               for x, y in zip(xs, ys))


class ShapeCache:
    """What is known about each geometry of a document: one ``make(shape)`` per geometry, found again by
    the shape itself. It keeps the shape in its attribute ``shape``."""

    def __init__(self, make: Callable[[Any], Any]) -> None:
        self._make = make
        self._by_name: Dict[str, List[Any]] = {}
        self._by_size: Dict[Any, List[Any]] = {}  # to look through few of them
        self._used: Dict[Tuple[str, int], Any] = {}

    def start(self) -> None:
        self._used = {}

    def find(self, obj: Any, shape: Any) -> Any:
        name = _source_name(obj)
        for m in self._by_name.get(name, ()):
            if same_geometry(m.shape, shape):
                break
        else:  # another object with the same geometry (a copy keeps it), or a new one
            m = self.part(shape)
            self._by_name.setdefault(name, []).append(m)
        self._used[name, id(m)] = m
        return m

    def part(self, shape: Any) -> Any:
        """The same for a shape that no object is known for, such as a part inside a compound."""
        known = self._by_size.setdefault(_size(shape), [])
        for m in known:
            if m.shape.isPartner(shape):
                break
        else:
            m = self._make(shape)
            known.append(m)
        self._used["", id(m)] = m
        return m

    def finish(self) -> None:
        """Forget what the objects asked for since :meth:`start` do not show any more."""
        self._by_name, self._by_size = {}, {}
        seen = set()
        for (name, i), m in self._used.items():
            if name:
                self._by_name.setdefault(name, []).append(m)
            if i not in seen:
                seen.add(i)
                self._by_size.setdefault(_size(m.shape), []).append(m)
        self._used = {}


def _size(shape: Any) -> Any:
    return (shape.ShapeType,) + tuple(shape.countElement(kind) for kind in ("Face", "Edge", "Vertex"))


def _source_name(obj: Any) -> str:
    """Where a link's shape comes from: a good place to look for its geometry."""
    if is_link(obj):
        try:
            return obj.getLinkedObject(True).Name
        except Exception:
            pass
    return obj.Name
