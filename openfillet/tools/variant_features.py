"""Features switched on or off per design variant, for run_variants.

A variant table holds a feature as a column headed ``feature:<object name>`` whose cells are ``on`` or
``off``, next to the parameter columns. Switching uses FreeCAD's own suppression (the ``Suppressed``
property of PartDesign features, FreeCAD 1.0 and later), so an applied variant is an ordinary model.

FreeCAD reports a fillet whose edge went away with the suppressed feature, or a sketch whose face did. It
does not report a pattern of a suppressed feature: the pattern goes on making every copy, the first one
included, and the model looks as if nothing was switched off. ``problems`` finds that before the variant
is built.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Sequence, Tuple

from .feature_tools import DRESSUP_TYPES, check_suppressible, is_solid_feature, linked_objects
from .registry import ToolError

PREFIX = "feature:"
PART_DRESSUPS = ("Part::Fillet", "Part::Chamfer")  # these have no suppression
ON, OFF = "on", "off"
_STATES = {"on": ON, "yes": ON, "true": ON, "1": ON, "off": OFF, "no": OFF, "false": OFF, "0": OFF}
# FreeCAD's messages for an edge or face that is no longer there
_GONE = re.compile(r"invalid (edge|face) link|not found|missing|no edges|FindKey|failed to (get|find)|invalid reference", re.I)

Values = Dict[str, str]
Table = List[Tuple[str, Values]]


# ----------------------------------------------------------------------
# the table (no FreeCAD)
# ----------------------------------------------------------------------
def is_feature(column: str) -> bool:
    return column.startswith(PREFIX)


def state(text: str, where: str) -> str:
    """'off', 'No', '0' -> 'off'; 'on', 'yes', 'TRUE' -> 'on'."""
    value = _STATES.get(str(text).strip().lower())
    if value is None:
        raise ToolError("%s: a feature is 'on' or 'off', not %r" % (where, text))
    return value


def feature_columns(table: Sequence[Tuple[str, Values]]) -> List[str]:
    out: List[str] = []
    for _name, values in table:
        out.extend(c for c in values if is_feature(c) and c not in out)
    return out


def fill_states(table: Table, current: Values) -> Table:
    """Every variant says on or off for every feature the table switches: a variant that did not name one
    gets its ``current`` state. An empty cell would mean "as the model is now", which changes once a
    variant is applied: after applying the one without holes, all others would lose theirs."""
    columns = feature_columns(table)
    out = []
    for name, values in table:
        row = dict(values)
        for c in columns:
            if not row.get(c) and c in current:
                row[c] = current[c]
        out.append((name, row))
    return out


def parameters_only(values: Values) -> Values:
    return {k: v for k, v in values.items() if not is_feature(k)}


# ----------------------------------------------------------------------
# FreeCAD side
# ----------------------------------------------------------------------
def column_for(ctx, ref: str) -> str:
    """The table column of a feature given by name or label (with or without ``feature:``)."""
    obj = ctx.get(ref[len(PREFIX):].strip() if is_feature(ref) else ref.strip())
    check_suppressible(ctx, obj)
    return PREFIX + obj.Name


def switches(ctx, off: Sequence[str], on: Sequence[str], where: str) -> List[Tuple[str, str]]:
    """A variant's ``off`` and ``on`` lists as table values."""
    out: Dict[str, str] = {}
    for refs, value in ((off, OFF), (on, ON)):
        for ref in refs or []:
            column = column_for(ctx, ref)
            if out.get(column, value) != value:
                raise ToolError("%s has %s both on and off" % (where, ref))
            out[column] = value
    return list(out.items())


def feature_of(doc, column: str):
    """The feature a column switches; None when it is no longer in the document."""
    obj = doc.getObject(column[len(PREFIX):].strip()) or \
        (doc.getObjectsByLabel(column[len(PREFIX):].strip()) or [None])[0]
    return obj if obj is not None and "Suppressed" in obj.PropertiesList else None


def current_states(doc, columns: Sequence[str]) -> Values:
    found = {c: feature_of(doc, c) for c in columns}
    return {c: OFF if o.Suppressed else ON for c, o in found.items() if o is not None}


def set_states(doc, states: Values) -> None:
    for column, value in states.items():
        obj = feature_of(doc, column)
        if obj is not None and bool(obj.Suppressed) != (value == OFF):
            obj.Suppressed = value == OFF


def labels(doc, states: Values) -> Values:
    """The states by the features' labels, for results and reports."""
    out: Values = {}
    for column, value in states.items():
        obj = feature_of(doc, column)
        label = obj.Label if obj is not None else column[len(PREFIX):]
        out[label if label not in out else "%s (%s)" % (label, column[len(PREFIX):])] = value
    return out


def _bodies(doc) -> List[Any]:
    return [o for o in doc.Objects if o.TypeId == "PartDesign::Body"]


def problems(doc, states: Values) -> List[str]:
    """What is wrong with switching features to ``states``, as far as it shows without building: a pattern
    or mirror of a feature that is off, or a Body with nothing left."""
    target = {o.Name: value for o, value in ((feature_of(doc, c), v) for c, v in states.items()) if o is not None}
    off = {n for n, value in target.items() if value == OFF}
    if not off:
        return []

    def is_off(o) -> bool:
        return target[o.Name] == OFF if o.Name in target else bool(getattr(o, "Suppressed", False))

    out = []
    for body in _bodies(doc):
        solids = [o for o in body.Group if is_solid_feature(o)]
        if any(o.Name in off for o in solids) and all(is_off(o) for o in solids):
            out.append("%s would have no solid left: keep at least one of its features on" % body.Label)
            continue
        for o in solids:
            if is_off(o):
                continue
            gone = [t for t in linked_objects(getattr(o, "Originals", None)) if t.Name in off]
            if gone:
                out.append("%s repeats %s and would still make every copy of it: switch %s off too"
                           % (o.Label, " and ".join(t.Label for t in gone), o.Label))
    return out


def explain(doc, errors: Sequence[str], states: Values) -> List[str]:
    """Errors of a variant with features off, with what to do about a feature that lost its edge or face."""
    off = [label for label, value in labels(doc, states).items() if value == OFF]
    if not off:
        return list(errors)
    without = "without " + ", ".join(off)
    out = []
    for text in errors:
        name, sep, message = text.partition(": ")
        obj = doc.getObject(name) if sep else None
        if obj is None:
            out.append(text)
        elif not _GONE.search(message):
            out.append("%s fails %s: %s" % (obj.Label, without, message))
        elif obj.TypeId in DRESSUP_TYPES + PART_DRESSUPS:
            out.append("%s works on an edge or face that is gone %s: %s give it only edges that stay (FreeCAD: %s)"
                       % (obj.Label, without, "switch %s off too, or" % obj.Label if obj.TypeId in DRESSUP_TYPES else
                          "(Part features can't be switched off)", message))
        elif "MapMode" in obj.PropertiesList:
            out.append("%s is attached to (or uses) a face or edge that is gone %s: attach it to a face or plane that "
                       "stays, with reattach_sketch (FreeCAD: %s)" % (obj.Label, without, message))
        else:
            out.append("%s uses a face or edge that is gone %s: switch it off too, or base it on something that stays "
                       "(FreeCAD: %s)" % (obj.Label, without, message))
    return out
