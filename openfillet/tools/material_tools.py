"""Materials, mass and inertia: the set_material and mass_properties tools.

Mass properties are combined per solid in plain Python: each solid contributes its volume, centre of
mass and unit-density inertia tensor (FreeCAD's ``MatrixOfInertia``, mm^5, about the solid's own
centre of mass along the global axes), scaled by its density. The parallel-axis theorem moves every
tensor to the combined centre of mass, and a Jacobi eigen-solver gives the principal moments and axes.
"""

from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Sequence, Tuple

from . import materials as mat
from .fc import FreeCADContext, global_placement, r
from .mesh_tools import is_mesh, mesh_mass_properties
from .registry import ToolError, ToolRegistry, array, enum, integer, num, string

Matrix3 = List[List[float]]

# Per-object inertia is left out of results with more objects than this (the total always has it).
MAX_DETAILED_OBJECTS = 10
MAX_COMPONENTS = 30


# ----------------------------------------------------------------------
# numbers
# ----------------------------------------------------------------------

def sig(x: float, digits: int = 6) -> float:
    """Round to ``digits`` significant figures (and avoid -0.0)."""
    x = float(x)
    if x == 0 or not math.isfinite(x):
        return 0.0 if x == 0 else x
    v = round(x, digits - 1 - int(math.floor(math.log10(abs(x)))))
    return 0.0 if v == 0 else v


def zeros3() -> Matrix3:
    return [[0.0, 0.0, 0.0] for _ in range(3)]


def shift_inertia(inertia: Matrix3, mass: float, d: Sequence[float]) -> Matrix3:
    """Parallel-axis theorem: a tensor about a body's centre of mass, moved to a point at -d from it
    (``d`` = body centre of mass minus the new reference point)."""
    dd = d[0] * d[0] + d[1] * d[1] + d[2] * d[2]
    return [[inertia[i][j] + mass * ((dd if i == j else 0.0) - d[i] * d[j]) for j in range(3)] for i in range(3)]


def eigen_sym3(m: Matrix3, sweeps: int = 50) -> Tuple[List[float], List[List[float]]]:
    """Eigenvalues (ascending) and unit eigenvectors of a symmetric 3x3 matrix (Jacobi rotations)."""
    a = [list(map(float, row)) for row in m]
    v = [[1.0 if i == j else 0.0 for j in range(3)] for i in range(3)]
    scale = max(abs(a[i][j]) for i in range(3) for j in range(3)) or 1.0
    if abs(a[0][1]) + abs(a[0][2]) + abs(a[1][2]) <= 1e-12 * scale:
        # already diagonal: keep the global axes (equal moments would otherwise get arbitrary axes)
        order = sorted(range(3), key=lambda i: a[i][i])
        return [a[i][i] for i in order], [[1.0 if k == i else 0.0 for k in range(3)] for i in order]
    for _ in range(sweeps):
        off = abs(a[0][1]) + abs(a[0][2]) + abs(a[1][2])
        if off <= 1e-15 * scale:
            break
        for p, q in ((0, 1), (0, 2), (1, 2)):
            if abs(a[p][q]) <= 1e-300:
                continue
            theta = (a[q][q] - a[p][p]) / (2.0 * a[p][q])
            t = (1.0 if theta >= 0 else -1.0) / (abs(theta) + math.sqrt(theta * theta + 1.0))
            c = 1.0 / math.sqrt(t * t + 1.0)
            s = t * c
            for k in range(3):  # A <- A J
                akp, akq = a[k][p], a[k][q]
                a[k][p], a[k][q] = c * akp - s * akq, s * akp + c * akq
            for k in range(3):  # A <- J^T A
                apk, aqk = a[p][k], a[q][k]
                a[p][k], a[q][k] = c * apk - s * aqk, s * apk + c * aqk
            for k in range(3):
                vkp, vkq = v[k][p], v[k][q]
                v[k][p], v[k][q] = c * vkp - s * vkq, s * vkp + c * vkq
    pairs = []
    for i in range(3):
        vec = [v[0][i], v[1][i], v[2][i]]
        big = max(range(3), key=lambda k: abs(vec[k]))
        if vec[big] < 0:  # deterministic sign: largest component positive
            vec = [-x for x in vec]
        pairs.append((a[i][i], vec))
    pairs.sort(key=lambda p: p[0])
    return [p[0] for p in pairs], [p[1] for p in pairs]


class MassProps:
    """Accumulates solids (volume, mass, centre of mass, inertia about their own centre of mass)."""

    def __init__(self) -> None:
        self.items: List[Tuple[float, float, List[float], Matrix3]] = []

    def add(self, volume_mm3: float, mass_kg: float, com_mm: Sequence[float], inertia_kg_mm2: Matrix3) -> None:
        self.items.append((float(volume_mm3), float(mass_kg), [float(c) for c in com_mm],
                           [[float(x) for x in row] for row in inertia_kg_mm2]))

    def extend(self, other: "MassProps") -> None:
        self.items.extend(other.items)

    @property
    def volume(self) -> float:
        return sum(i[0] for i in self.items)

    @property
    def mass(self) -> float:
        return sum(i[1] for i in self.items)

    @property
    def center_of_mass(self) -> List[float]:
        m = self.mass
        if m <= 0:
            return [0.0, 0.0, 0.0]
        return [sum(i[1] * i[2][k] for i in self.items) / m for k in range(3)]

    def inertia(self) -> Matrix3:
        """Inertia tensor (kg*mm^2) about the combined centre of mass, along the global axes."""
        c = self.center_of_mass
        total = zeros3()
        for _v, m, com, tensor in self.items:
            shifted = shift_inertia(tensor, m, [com[k] - c[k] for k in range(3)])
            for i in range(3):
                for j in range(3):
                    total[i][j] += shifted[i][j]
        return total

    def report(self, include_inertia: bool = True) -> Dict[str, Any]:
        vol, mass = self.volume, self.mass
        out: Dict[str, Any] = {
            "volume_mm3": sig(vol),
            "volume_cm3": sig(mat.volume_cm3(vol)),
            "mass_g": sig(mass * 1000.0),
            "mass_kg": sig(mass),
            "center_of_mass_mm": [r(x) for x in self.center_of_mass],
        }
        if include_inertia and mass > 0:
            out.update(inertia_report(self.inertia(), mass))
        return out


def inertia_report(tensor: Matrix3, mass_kg: float) -> Dict[str, Any]:
    scale = max(abs(tensor[i][j]) for i in range(3) for j in range(3)) or 1.0

    def clean(x: float) -> float:
        return 0.0 if abs(x) < 1e-9 * scale else sig(x)

    moments, axes = eigen_sym3(tensor)
    return {
        "inertia_tensor_kg_mm2": [[clean(tensor[i][j]) for j in range(3)] for i in range(3)],
        "principal_moments_kg_mm2": [clean(x) for x in moments],
        "principal_axes": [[r(x, 6) for x in a] for a in axes],
        "radii_of_gyration_mm": [sig(math.sqrt(max(x, 0.0) / mass_kg)) if mass_kg > 0 else 0.0 for x in moments],
    }


def solid_props(solid: Any, density_kg_m3: float) -> Tuple[float, float, List[float], Matrix3]:
    """(volume mm^3, mass kg, centre of mass mm, inertia kg*mm^2) of one FreeCAD solid."""
    volume = float(solid.Volume)
    m = solid.MatrixOfInertia
    unit = [[m.A11, m.A12, m.A13], [m.A21, m.A22, m.A23], [m.A31, m.A32, m.A33]]
    sign = -1.0 if volume < 0 else 1.0  # a reversed solid reports negative volume and inertia
    c = solid.CenterOfMass
    tensor = [[sign * mat.inertia_kg_mm2(x, density_kg_m3) for x in row] for row in unit]
    volume = abs(volume)
    return volume, mat.mass_kg(volume, density_kg_m3), [c.x, c.y, c.z], tensor


def mesh_props(obj: Any, density_kg_m3: float) -> Tuple[float, float, List[float], Matrix3]:
    """(volume mm^3, mass kg, centre of mass mm, inertia kg*mm^2) of the solid a closed mesh encloses."""
    m = obj.Mesh
    if not m.isSolid():
        raise ToolError("%s is a mesh that is not closed, so it has no volume. Repair it with repair_mesh, then "
                        "measure again" % obj.Name)
    points, facets = m.Topology
    return mesh_mass_properties(points, facets, density_kg_m3)


class _MeshWalk:
    """A mesh object counted like a solid (one instance, global coordinates)."""

    def __init__(self, obj: Any) -> None:
        self.root = obj
        self.instances = [Instance(obj, "", obj, [])]
        self.reached = [obj]
        self.hidden: List[str] = []


# ----------------------------------------------------------------------
# what to count: objects, containers, links
# ----------------------------------------------------------------------

class Instance:
    """One counted occurrence of a solid object: ``leaf`` reached from ``root`` through ``subname``."""

    __slots__ = ("root", "subname", "leaf", "links")

    def __init__(self, root: Any, subname: str, leaf: Any, links: List[Any]) -> None:
        self.root, self.subname, self.leaf, self.links = root, subname, leaf, links

    def shape(self) -> Any:
        """The instance's shape in global coordinates."""
        import Part  # type: ignore

        shape = Part.getShape(self.root, self.subname, needSubElement=False, transform=True)
        root_pl = getattr(self.root, "Placement", None)
        if root_pl is not None and hasattr(self.root, "getParentGeoFeatureGroup"):
            parent = global_placement(self.root).multiply(root_pl.inverse())  # frame of the root's parents
            if not parent.isIdentity():
                shape = shape.copy()
                shape.Placement = parent.multiply(shape.Placement)
        return shape

    def material(self) -> Optional[mat.Assigned]:
        for link in self.links:  # a link may carry its own material (outermost first)
            own = mat.own_material(link)
            if own is not None:
                return own
        return mat.object_material(self.leaf)

    def write_target(self, doc: Any) -> Tuple[Any, Optional[str]]:
        if getattr(self.leaf, "Document", doc) is not doc:
            local = [ln for ln in self.links if getattr(ln, "Document", None) is doc]
            if local:
                return local[0], "%s is in another document; set on the link %s" % (self.leaf.Name, local[0].Name)
        return mat.write_target(self.leaf)


def is_container(obj: Any) -> bool:
    """App::Part, assemblies, groups and link groups (not Bodies or other shape features)."""
    try:
        if obj.isDerivedFrom("Part::Feature"):
            return False
        return bool(obj.hasExtension("App::GroupExtension")) or obj.TypeId == "App::LinkGroup"
    except Exception:
        return False


def _has_solids(obj: Any) -> bool:
    try:
        shape = obj.Shape
        return not shape.isNull() and bool(shape.Solids)
    except Exception:
        return False


def _child_visible(parent: Any, child: Any) -> bool:
    try:
        vis = parent.isElementVisible(child.Name)
        if vis in (0, 1):
            return bool(vis)
    except Exception:
        pass
    return bool(getattr(child, "Visibility", True))


class Walk:
    """Collects the instances an object stands for. Containers count their visible children; a
    link counts as one more instance of what it links to (each element of a link array too)."""

    def __init__(self, root: Any) -> None:
        self.root = root
        self.instances: List[Instance] = []
        self.reached: List[Any] = []  # objects reached directly (not through a link)
        self.hidden: List[str] = []  # hidden solids in containers, not counted
        self._visit(root, "", [], 0)

    def _visit(self, node: Any, sub: str, links: List[Any], depth: int) -> None:
        if depth > 40:
            raise ToolError("%s nests too deeply (links that loop?)" % self.root.Name)
        if not links and node not in self.reached:
            self.reached.append(node)
        if mat.is_link(node):
            target = mat.linked_object(node, recursive=True)
            if target is None:
                return
            count = int(getattr(node, "ElementCount", 0) or 0)
            if count > 0:  # link array: one instance per visible element
                vis = list(getattr(node, "VisibilityList", []) or [])
                for i in range(count):
                    if i < len(vis) and not vis[i]:
                        continue
                    self._visit(target, "%s%d." % (sub, i), links + [node], depth + 1)
                return
            self._visit(target, sub, links + [node], depth + 1)
            return
        if is_container(node):
            doc = node.Document
            try:
                children = list(node.getSubObjects())
            except Exception:
                children = ["%s." % o.Name for o in getattr(node, "Group", [])]
            for cs in children:
                child = doc.getObject(cs.rstrip("."))
                if child is None:
                    continue
                if not _child_visible(node, child):
                    if not links and (_has_solids(child) or is_container(child)) and child.Name not in self.hidden:
                        self.hidden.append(child.Name)
                    continue
                self._visit(child, sub + cs, links, depth + 1)
            return
        if _has_solids(node):
            self.instances.append(Instance(self.root, sub, node, links))


def collect(ctx: FreeCADContext, names: Sequence[str]) -> Tuple[List[Walk], List[str]]:
    """Walk every requested object once; skip ones already counted inside another (with a note)."""
    objs: List[Any] = []
    notes: List[str] = []
    for n in names:
        obj = ctx.get(n)
        if obj in objs:
            continue
        objs.append(obj)
    walks = [Walk(o) for o in objs]
    keep: List[Walk] = []
    for w in walks:
        obj = w.root
        inside = [o for o in walks if o is not w and obj in o.reached and o.root is not obj]
        body = mat.body_of(obj) if mat.is_partdesign_feature(obj) else None
        if body is not None and any(body in o.reached for o in walks if o is not w):
            notes.append("%s is a feature of %s, which is already counted" % (obj.Name, body.Name))
            continue
        if inside:
            notes.append("%s is part of %s and is counted there" % (obj.Name, inside[0].root.Name))
            continue
        if not w.instances:
            if getattr(obj, "TypeId", "").startswith("Mesh::"):
                raise ToolError("%s is a mesh. Convert it to a solid first (Part shape from mesh, then a solid)."
                                % obj.Name)
            if is_container(obj):
                raise ToolError("%s contains no visible solids" % obj.Name)
            raise ToolError("%s has no solid volume (mass needs a closed solid). Check it with check_geometry."
                            % obj.Name)
        keep.append(w)
    return keep, notes


# ----------------------------------------------------------------------
# tools
# ----------------------------------------------------------------------

_MATERIAL_HELP = (
    "Built-in materials (list_materials shows all of them with their properties): aluminium 6061-T6, 6082-T6, "
    "7075-T6, 2024, 5052, 5083 and cast alloys; steel S235, S355, 1018, C45, 42CrMo4; stainless 304, 316, "
    "17-4PH; cast irons; brass, bronze, copper; titanium; Inconel, Invar; magnesium; zinc; ABS, PLA, PETG, "
    "ASA, nylons, PC, POM, PEEK, PP, PE, PVC, PMMA, PTFE; rubbers; G-10, carbon fibre; glass, alumina, "
    "concrete; woods, plywood, MDF. Common aliases work ('aluminum', 'Al 6061', '1.4301'); generic names "
    "('aluminium', 'stainless steel') pick a typical grade and say so. On FreeCAD 1.0+ any material in "
    "FreeCAD's library can be named too (e.g. 'Steel-1C45')."
)


def register(reg: ToolRegistry) -> None:
    @reg.tool(
        "set_material",
        """
        Assign a material to objects (saved in the document) so mass_properties, measure and later
        questions use it. Give a material name, or density in kg/m^3 for a custom material
        (optionally named by material). material="none" removes the assignment. Containers
        (App::Part, assemblies, groups) assign every visible part inside; PartDesign features
        assign their Body. Returns the material, its density and any assumption made.
        """ + _MATERIAL_HELP,
        {
            "objects": array({"type": "string"}, "Object names or labels."),
            "material": string("Material name, e.g. 'aluminium 6061-T6', 'S355', 'PLA', or 'none' to remove."),
            "density": num("Custom density in kg/m^3 (e.g. 7850), instead of a named material.", minimum=0.001),
        },
        required=["objects"],
        mutates=True,
        category="edit",
    )
    def set_material(ctx: FreeCADContext, a: Dict[str, Any]):
        doc = ctx.active_doc()
        clear = a.get("density") is None and (a.get("material") or "").strip().lower() in ("none", "clear", "remove")
        res = None if clear else mat.resolve(a.get("material"), a.get("density"))
        if res is None and not clear:
            raise ToolError("pass material (a name) or density (kg/m^3)")
        targets: List[Tuple[Any, Optional[str], str]] = []  # (object, note, requested name)
        for name in a["objects"]:
            obj = ctx.get(name)
            if is_container(obj) or (mat.is_link(obj) and is_container(mat.linked_object(obj, True))):
                walk = Walk(obj)
                if not walk.instances:
                    raise ToolError("%s contains no visible solids" % obj.Name)
                for inst in walk.instances:
                    target, note = inst.write_target(doc)
                    targets.append((target, note, obj.Name))
            else:
                if is_mesh(obj) and not obj.Mesh.isSolid():
                    raise ToolError("%s is a mesh that is not closed, so it has no volume; repair it with repair_mesh "
                                    "first" % obj.Name)
                if not _has_solids(obj) and not mat.is_partdesign_feature(obj) and obj.TypeId != "PartDesign::Body" \
                        and not is_mesh(obj):
                    raise ToolError("%s has no solid volume; materials apply to solids" % obj.Name)
                target, note = mat.write_target(obj)
                targets.append((target, note, obj.Name))
        done: List[Any] = []
        rows: List[Dict[str, Any]] = []
        for target, note, requested in targets:
            if target in done:
                continue
            done.append(target)
            row: Dict[str, Any] = {"object": target.Name}
            if requested != target.Name:
                row["from"] = requested
            if note:
                row["note"] = note
            if clear:
                row["removed"] = mat.clear_material(target)
                inherited = mat.object_material(target)
                if inherited is not None:
                    row["still_inherits"] = "%s (from %s)" % (inherited.name, inherited.owner)
            else:
                stored = mat.assign_material(target, res)
                row["stored_in"] = ("ShapeMaterial (%s)" % res.freecad_name) if stored == "ShapeMaterial" \
                    else "CopilotMaterial / CopilotDensity properties"
                back = mat.object_material(target)
                if back is None or abs(back.density - res.density) > 1e-6 * res.density:
                    raise ToolError("could not store the material on %s" % target.Name)
                try:
                    if is_mesh(target):
                        volume = abs(float(target.Mesh.Volume))
                    else:
                        volume = sum(abs(s.Volume) for s in target.Shape.Solids)
                    if volume > 0:
                        row["mass_g"] = sig(mat.mass_g(volume, res.density))
                except Exception:
                    pass
            rows.append(row)
        if clear:
            return {"cleared": rows}
        out = res.describe()
        out["density_kg_m3"] = sig(res.density)
        out["objects"] = rows
        return out

    @reg.tool(
        "list_materials",
        """
        Look up the material library instead of recalling properties: density, Young's modulus, Poisson's
        ratio, shear modulus, yield, tensile and compressive strength, elongation, measured fatigue strength,
        thermal expansion, conductivity and specific heat, with the condition they are for and their
        sources. No arguments: the categories and the materials in each. category: that family's materials,
        one row each. material: one material's full sheet (any name set_material accepts). sort_by ranks
        the rows, best first, to choose a material (the lightest, stiffest, strongest for its weight).
        """,
        {
            "material": string("One material, e.g. '7075', 'PA6', 'bronze'."),
            "category": enum("One family of materials.", [c for c, _what in mat.CATEGORIES]),
            "sort_by": enum("Rank by this property: density and thermal_expansion from the lowest, the others "
                            "from the highest.", list(mat.SORT_KEYS)),
            "limit": integer("The most rows to return.", minimum=1),
        },
        category="inspect",
    )
    def list_materials(ctx: FreeCADContext, a: Dict[str, Any]):
        return mat.library_report(a.get("material"), a.get("category"), a.get("sort_by"), a.get("limit"))

    @reg.tool(
        "mass_properties",
        """
        Mass, centre of mass and inertia of one or more objects, from their assigned materials (see
        set_material) or a material/density override for all of them. Reports per object and in
        total: volume (mm^3, cm^3), mass (g, kg), the density used and its source (assigned,
        override, or assumed when a generic name was resolved to a typical grade), centre of mass
        (mm, global coordinates), the inertia tensor in kg*mm^2 about the centre of mass along the
        global axes (off-diagonal terms are -products of inertia, e.g. Ixy = -sum(m*x*y)), the
        principal moments and axes, and the radii of gyration about the principal axes. Containers
        and assemblies count their visible parts, and every link instance counts once. Closed meshes
        (STL, OBJ, 3MF imports) count the volume they enclose. Use this instead of computing mass
        yourself.
        """,
        {
            "objects": array({"type": "string"}, "Object names or labels (parts, bodies, App::Part, assemblies)."),
            "material": string("Optional material for all objects, overriding assigned ones, e.g. 'aluminium'."),
            "density": num("Optional density in kg/m^3 for all objects, overriding assigned materials.",
                           minimum=0.001),
        },
        required=["objects"],
        category="inspect",
    )
    def mass_properties(ctx: FreeCADContext, a: Dict[str, Any]):
        override = mat.resolve(a.get("material"), a.get("density"))
        names = [n for n in a["objects"] if not is_mesh(ctx.get(n))]
        meshes = [_MeshWalk(ctx.get(n)) for n in a["objects"] if is_mesh(ctx.get(n))]
        walks, notes = collect(ctx, names) if names else ([], [])
        walks = walks + [m for i, m in enumerate(meshes) if m.root not in [x.root for x in meshes[:i]]]
        missing: List[str] = []
        per_object: List[Tuple[Walk, MassProps, Dict[Tuple[str, str, float], Dict[str, Any]]]] = []
        total = MassProps()
        for w in walks:
            props = MassProps()
            groups: Dict[Tuple[str, str, float], Dict[str, Any]] = {}
            for inst in w.instances:
                if override is not None:
                    # "assumed": the override was a generic name resolved to a typical grade
                    name, density = override.name, override.density
                    source = "assumed" if override.assumption else "override"
                else:
                    assigned = inst.material()
                    if assigned is None:
                        label = inst.leaf.Name if inst.leaf is w.root else "%s (in %s)" % (inst.leaf.Name, w.root.Name)
                        if label not in missing:
                            missing.append(label)
                        continue
                    name, density, source = assigned.name, assigned.density, "assigned"
                part = MassProps()
                if is_mesh(inst.leaf):
                    part.add(*mesh_props(inst.leaf, density))
                for solid in ([] if is_mesh(inst.leaf) else inst.shape().Solids):
                    part.add(*solid_props(solid, density))
                props.extend(part)
                key = (inst.leaf.Name, name, density)
                g = groups.setdefault(key, {"object": inst.leaf.Name, "label": inst.leaf.Label, "material": name,
                                            "density_kg_m3": sig(density), "density_source": source,
                                            "instances": 0, "_mass": 0.0})
                g["instances"] += 1
                g["_mass"] += part.mass
            per_object.append((w, props, groups))
            total.extend(props)
        if missing:
            shown = ", ".join(missing[:12]) + (" and %d more" % (len(missing) - 12) if len(missing) > 12 else "")
            raise ToolError("no material assigned to %s. Assign one with set_material, or pass material or "
                            "density here to use it for all objects." % shown)

        detailed = len(per_object) <= MAX_DETAILED_OBJECTS
        reports: List[Dict[str, Any]] = []
        for w, props, groups in per_object:
            rep: Dict[str, Any] = {"object": w.root.Name}
            if w.root.Label != w.root.Name:
                rep["label"] = w.root.Label
            comps = list(groups.values())
            materials = {(c["material"], c["density_kg_m3"]) for c in comps}
            if len(materials) == 1:
                c = comps[0]
                rep["material"], rep["density_kg_m3"], rep["density_source"] = (
                    c["material"], c["density_kg_m3"], c["density_source"])
            else:
                rep["material"] = "mixed (see components)"
            rep.update(props.report(include_inertia=detailed))
            if len(w.instances) > 1:
                rep["instances"] = len(w.instances)
            if len(comps) > 1 or (comps and comps[0]["object"] != w.root.Name):
                listed = sorted(comps, key=lambda c: -c["_mass"])
                rep["components"] = [dict({k: v for k, v in c.items() if k != "_mass"},
                                          mass_g_total=sig(c["_mass"] * 1000.0)) for c in listed[:MAX_COMPONENTS]]
                if len(listed) > MAX_COMPONENTS:
                    rep["components_not_listed"] = len(listed) - MAX_COMPONENTS
            if w.hidden:
                rep["hidden_not_counted"] = w.hidden[:20]
            reports.append(rep)

        if override is not None and override.assumption:
            notes.insert(0, override.assumption)
        if len(reports) == 1:
            out = reports[0]
        else:
            out = {"objects": reports, "total": total.report()}
            if not detailed:
                notes.append("per-object inertia omitted for more than %d objects" % MAX_DETAILED_OBJECTS)
        for _w, _props, groups in per_object:
            for g in groups.values():
                note = mat.density_note_for(g["material"])
                text = "%s: %s" % (g["material"], note)
                if note and text not in notes:
                    notes.append(text)
        if notes:
            out["notes"] = notes
        return out
