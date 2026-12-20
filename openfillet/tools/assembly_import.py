"""An assembly from a multi-body CAD file (STEP from another CAD system, IGES, BREP).

``import_assembly`` imports the file, takes every solid in it with its position (through the file's
own part structure, links and placements), and builds an assembly with one part per solid, grounded
at the first one, so joints, ``check_interference`` and ``bill_of_materials`` work on it. Identical
solids (same geometry at another position, see ``body_match``) become links to one source part, so
the bill of materials counts them. The imported objects themselves are replaced by the sources.
"""

from __future__ import annotations

import os
from typing import Any, Dict, List, Optional, Tuple

from . import assembly_api as api
from . import body_match as bm
from .assembly_tools import _instance_label, _object_name
from .fc import FreeCADContext, is_link
from .io_tools import CAD_FORMATS, GENERIC_STEP_LABEL, _remove_new, insert_cad, resolve_path
from .registry import ToolError, ToolRegistry, boolean, string

MAX_BODIES = 2000
_GROUPS = ("App::Part", "App::LinkGroup", "App::DocumentObjectGroup", "Assembly::AssemblyObject")


def _children(o) -> List[Any]:
    if o.TypeId == "App::LinkGroup":
        return list(getattr(o, "ElementList", []) or [])
    return list(getattr(o, "Group", []) or [])


def collect_solids(App, roots: List[Any], stem: str) -> List[Dict[str, Any]]:
    """Every solid under ``roots``: {label, solid (shape without the object's placement), placement
    (global placement of that shape), source (object it came from)}. Containers and links pass their
    placement down; a link's placement replaces its target's."""
    out: List[Dict[str, Any]] = []
    seen = set()

    generic: Dict[str, str] = {}

    def label_of(o) -> str:
        """The object's label; files written by OpenCascade-based tools name every part after the
        translator, so those parts are numbered after the file instead ('fixture_1', 'fixture_2')."""
        text = o.Label or o.Name
        if not text.startswith(GENERIC_STEP_LABEL):
            return text
        if o.Name not in generic:
            generic[o.Name] = "%s_%d" % (stem, len(generic) + 1)
        return generic[o.Name]

    def leaf(o, pl, label: str) -> None:
        shape = getattr(o, "Shape", None)
        if shape is None or shape.isNull():
            return
        local = shape.copy()
        local.Placement = App.Placement()  # the geometry without the object's own placement
        solids = local.Solids
        for i, s in enumerate(solids):
            out.append({"label": label if len(solids) == 1 else "%s_%d" % (label, i + 1), "solid": s,
                        "placement": pl, "source": o})
            if len(out) > MAX_BODIES:
                raise ToolError("the file has more than %d solids; import_file it instead" % MAX_BODIES)

    def walk(o, acc) -> None:
        key = (o.Name, tuple(round(x, 9) for x in acc.toMatrix().A))
        if key in seen:
            return
        seen.add(key)
        if is_link(o):
            t = o.getLinkedObject(True)
            if t is None or t is o:
                return
            pl = acc.multiply(o.Placement)
            if t.TypeId in _GROUPS:
                for c in _children(t):
                    walk(c, pl)
            else:
                leaf(t, pl, label_of(t))
        elif o.TypeId == "App::DocumentObjectGroup":
            for c in _children(o):
                walk(c, acc)
        elif o.TypeId in _GROUPS:
            pl = acc.multiply(o.Placement)
            for c in _children(o):
                walk(c, pl)
        elif hasattr(o, "Shape"):
            leaf(o, acc.multiply(o.Placement), label_of(o))

    for r in roots:
        walk(r, App.Placement())
    return out


def _global(App, item: Dict[str, Any]):
    s = item["solid"].copy()
    s.Placement = item["placement"].multiply(s.Placement)
    return s


def _body(g) -> bm.Body:
    m = g.MatrixOfInertia
    inertia = [[m.A[4 * i + j] for j in range(3)] for i in range(3)]
    c = g.CenterOfMass
    return bm.Body(g.Volume, g.Area, (c.x, c.y, c.z), inertia, [(v.Point.x, v.Point.y, v.Point.z) for v in g.Vertexes])


def _motion(App, rot, shift):
    m = App.Matrix(rot[0][0], rot[0][1], rot[0][2], shift[0],
                   rot[1][0], rot[1][1], rot[1][2], shift[1],
                   rot[2][0], rot[2][1], rot[2][2], shift[2],
                   0.0, 0.0, 0.0, 1.0)
    return App.Placement(m)


def _as_motion(pl) -> Tuple[bm.Mat, bm.Vec]:
    a = pl.toMatrix().A
    return ((a[0], a[1], a[2]), (a[4], a[5], a[6]), (a[8], a[9], a[10])), (a[3], a[7], a[11])


def plan_parts(App, items: List[Dict[str, Any]], merge: bool) -> List[Dict[str, Any]]:
    """One entry per distinct part: {label, solid (local, with its own placement), instances: [(item
    index, link placement)]}. The link placement puts the source's geometry where that solid is."""
    globals_ = [_global(App, it) for it in items]
    if merge:
        bodies = [_body(g) for g in globals_]

        def hint(base: int, i: int):
            # the same part of the file at another place: the motion between the two placements
            if items[base]["source"] is not items[i]["source"]:
                return None
            pb = items[base]["placement"].multiply(items[base]["solid"].Placement)
            pi = items[i]["placement"].multiply(items[i]["solid"].Placement)
            return _as_motion(pi.multiply(pb.inverse()))

        groups = bm.group_bodies(bodies, hint)
    else:
        groups = [[(i, bm.IDENTITY, (0.0, 0.0, 0.0))] for i in range(len(items))]
    parts = []
    for g in groups:
        base = items[g[0][0]]
        base_pl = base["placement"].multiply(base["solid"].Placement)
        instances = []
        for i, rot, shift in g:
            instances.append((i, _motion(App, rot, shift).multiply(base_pl)))
        parts.append({"label": base["label"], "solid": base["solid"], "instances": instances,
                      "labels": sorted({items[i]["label"] for i, _r, _s in g} - {base["label"]})})
    return parts


def register(reg: ToolRegistry) -> None:
    @reg.tool(
        "import_assembly",
        """
        Import a multi-body CAD file (STEP, IGES, BREP) as an assembly: one part per solid where the
        file puts it, grounded at the first, so add_joint, check_interference and bill_of_materials
        work on it. Identical solids become links to one part and are counted together.
        """,
        {
            "path": string("File path."),
            "label": string("Assembly label (default: the file name)."),
            "merge_identical": boolean("Identical solids become links to one part (default true).", default=True),
        },
        required=["path"],
        mutates=True,
        category="assembly",
    )
    def import_assembly(ctx: FreeCADContext, a: Dict[str, Any]):
        App = ctx.App
        path = resolve_path(ctx, a["path"])
        ext = os.path.splitext(path)[1].lower()
        if ext not in CAD_FORMATS:
            raise ToolError("import_assembly reads STEP, IGES and BREP files; use import_file or add_part for %s"
                            % (ext or "this file"))
        if not os.path.exists(path):
            raise ToolError("file not found: %s" % path)
        stem = os.path.splitext(os.path.basename(path))[0]
        doc = ctx.active_doc(create=True)
        if not api.solver_available(doc):
            note: Optional[str] = "this FreeCAD has no Assembly workbench, so the assembly has no joints"
        else:
            note = None
        with ctx.link_creation_step(doc, "import_assembly"):
            before = {o.Name for o in doc.Objects}
            insert_cad(doc, path, before)
            doc.recompute()
            new = [o for o in doc.Objects if o.Name not in before]
            new_names = {o.Name for o in new}
            roots = [o for o in new if not any(p.Name in new_names for p in o.InList)]
            items = collect_solids(App, roots, stem)
            if not items:
                _remove_new(doc, before)
                raise ToolError("%s holds no solids (surfaces only?); import_file shows what it holds"
                                % os.path.basename(path))
            parts = plan_parts(App, items, bool(a["merge_identical"]))
            _remove_new(doc, before)  # the imported objects: replaced by the sources below
            asm = api.create(doc, a.get("label") or stem, ctx.gui_available)  # first: it gets the plain label
            sources = []
            for p in parts:
                src = doc.addObject("Part::Feature", _object_name(p["label"]))
                src.Shape = p["solid"]
                src.Placement = App.Placement()  # links carry the whole placement
                src.Label = p["label"]
                src.Visibility = False
                sources.append(src)
            order = sorted((i, k, pl) for k, p in enumerate(parts) for i, pl in p["instances"])
            links = []
            for i, k, pl in order:
                label = parts[k]["label"] if len(parts[k]["instances"]) == 1 else _instance_label(doc, parts[k]["label"])
                link = asm.newObject("App::Link", _object_name(label))
                link.Label = label
                links.append((link, k, pl))
        for link, k, pl in links:
            link.LinkedObject = sources[k]
            link.Placement = pl  # the assembly starts at the origin, so its coordinates are global
        out: Dict[str, Any] = {"assembly": asm.Name, "label": asm.Label, "file": os.path.basename(path),
                               "solids": len(items), "parts": len(parts)}
        if api.has_solver(asm) and links:
            api.ground(asm, links[0][0], ctx.gui_available)
            out["grounded"] = links[0][0].Name
        doc.recompute()
        rows = []
        for k, p in enumerate(parts):
            row: Dict[str, Any] = {"part": sources[k].Name, "label": p["label"], "quantity": len(p["instances"]),
                                   "links": [lk.Name for lk, kk, _pl in links if kk == k][:12]}
            if p["labels"]:
                row["also_named"] = p["labels"][:6]
            rows.append(row)
        out["rows"] = rows[:60]
        if len(rows) > 60:
            out["more_rows"] = len(rows) - 60
        if note:
            out["note"] = note
        out["next"] = "add_joint to mate the parts, check_interference, bill_of_materials"
        return out
