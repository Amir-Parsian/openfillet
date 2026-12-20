"""Write 3MF files for printing: objects with names, colours and materials, in millimetres.

A 3MF (3D Manufacturing Format, 3MF Core Specification 1.3 with the Materials extension's base materials)
is a zip with ``3D/3dmodel.model``: ``<resources>`` holding the meshes and ``<build>`` placing them on the
plate. Slicers (PrusaSlicer, OrcaSlicer, Bambu Studio, Cura) read:

* each **object** as one object to print, under its name;
* an object made of **components** (an assembly, ``App::Part``) as one multi-part object: its parts keep
  their places relative to each other and can get their own filament (PrusaSlicer's "parts",
  OrcaSlicer's "parts" of an object);
* a **base material** per object (a name such as ``PLA`` and a display colour ``#RRGGBB``), which the
  slicers show as the object's colour;
* each **build item** as an instance on the plate (copies of one object share its mesh).

Nothing here needs FreeCAD: the meshes come in as points and triangles.
"""

from __future__ import annotations

import math
import os
import struct
import zipfile
from typing import Dict, List, Optional, Sequence, Tuple
from xml.sax.saxutils import quoteattr

Vec = Tuple[float, float, float]
Matrix = Tuple[float, ...]  # 12 numbers: m00 m01 m02 m10 m11 m12 m20 m21 m22 m30 m31 m32 (3MF order)

IDENTITY: Matrix = (1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0)
CORE_NS = "http://schemas.microsoft.com/3dmanufacturing/core/2015/02"
MATERIAL_NS = "http://schemas.microsoft.com/3dmanufacturing/material/2015/02"

_CONTENT_TYPES = (
    '<?xml version="1.0" encoding="UTF-8"?>\n'
    '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
    '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
    '<Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/>'
    '</Types>')
_RELS = (
    '<?xml version="1.0" encoding="UTF-8"?>\n'
    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    '<Relationship Target="/3D/3dmodel.model" Id="rel0" '
    'Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/>'
    '</Relationships>')


class Mesh:
    """One closed triangle mesh (a part), in millimetres, with its colour (RGB 0-1) and material name."""

    def __init__(self, name: str, points: Sequence[Sequence[float]], triangles: Sequence[Sequence[int]],
                 color: Optional[Sequence[float]] = None, material: Optional[str] = None) -> None:
        self.name = name
        self.points = [(float(p[0]), float(p[1]), float(p[2])) for p in points]
        self.triangles = [(int(t[0]), int(t[1]), int(t[2])) for t in triangles]
        self.color = tuple(float(c) for c in color[:3]) if color is not None else None
        self.material = material

    def bounds(self) -> Tuple[Vec, Vec]:
        xs, ys, zs = zip(*self.points) if self.points else ((0.0,), (0.0,), (0.0,))
        return (min(xs), min(ys), min(zs)), (max(xs), max(ys), max(zs))


class Object3MF:
    """An object to print: one mesh, or several parts (an assembly) printed as one multi-part object.
    ``items`` places it on the plate, once per transform (copies)."""

    def __init__(self, name: str, parts: Sequence[Mesh], items: Optional[Sequence[Matrix]] = None) -> None:
        if not parts:
            raise ValueError("an object needs at least one mesh")
        self.name = name
        self.parts = list(parts)
        self.items = list(items) if items else [IDENTITY]


def translation(x: float, y: float, z: float) -> Matrix:
    return (1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, float(x), float(y), float(z))


def hex_color(rgb: Sequence[float]) -> str:
    return "#%02X%02X%02X" % tuple(int(round(max(0.0, min(1.0, c)) * 255)) for c in rgb[:3])


def _num(v: float) -> str:
    text = "%.6f" % v
    text = text.rstrip("0").rstrip(".")
    return "0" if text in ("-0", "") else text


def _matrix(m: Matrix) -> str:
    return " ".join(_num(v) for v in m)


def _ids(objects: Sequence[Object3MF]) -> List[int]:
    """The resource id of each object's mesh (id 1 is the material group)."""
    return [i + 2 for i in range(len(objects))]


def model_xml(objects: Sequence[Object3MF], title: str = "", application: str = "OpenFillet") -> str:
    """The ``3D/3dmodel.model`` document. A multi-part object is one mesh whose triangles are the parts'
    in order (the parts are named in :func:`parts_config`); each part's triangles carry its material."""
    materials: List[Tuple[str, str]] = []  # (name, colour)
    index: Dict[Tuple[str, str], int] = {}

    def material_of(mesh: Mesh) -> Optional[int]:
        if mesh.color is None and not mesh.material:
            return None
        key = (mesh.material or "Default", hex_color(mesh.color) if mesh.color is not None else "#C0C0C0")
        if key not in index:
            index[key] = len(materials)
            materials.append(key)
        return index[key]

    out: List[str] = []
    out.append('<?xml version="1.0" encoding="UTF-8"?>\n')
    out.append('<model unit="millimeter" xml:lang="en-US" xmlns=%s xmlns:m=%s>\n'
               % (quoteattr(CORE_NS), quoteattr(MATERIAL_NS)))
    if title:
        out.append(' <metadata name="Title">%s</metadata>\n' % _text(title))
    out.append(' <metadata name="Application">%s</metadata>\n' % _text(application))
    body: List[str] = []
    build: List[str] = []
    for obj, oid in zip(objects, _ids(objects)):
        mids = [material_of(mesh) for mesh in obj.parts]
        attrs = 'id="%d" type="model" name=%s' % (oid, quoteattr(obj.name))
        if mids[0] is not None:
            attrs += ' pid="1" pindex="%d"' % mids[0]
        body.append(' <object %s>\n  <mesh>\n   <vertices>\n' % attrs)
        for mesh in obj.parts:
            body.append("".join('    <vertex x="%s" y="%s" z="%s"/>\n' % (_num(x), _num(y), _num(z))
                                for x, y, z in mesh.points))
        body.append('   </vertices>\n   <triangles>\n')
        base = 0
        for mesh, mid in zip(obj.parts, mids):
            extra = ' pid="1" p1="%d"' % mid if mid is not None and mid != mids[0] else ""
            body.append("".join('    <triangle v1="%d" v2="%d" v3="%d"%s/>\n' % (a + base, b + base, c + base, extra)
                                for a, b, c in mesh.triangles))
            base += len(mesh.points)
        body.append('   </triangles>\n  </mesh>\n </object>\n')
        for m in obj.items:
            if tuple(m) == IDENTITY:
                build.append('  <item objectid="%d"/>\n' % oid)
            else:
                build.append('  <item objectid="%d" transform="%s"/>\n' % (oid, _matrix(m)))
    out.append(' <resources>\n')
    if materials:
        out.append('  <basematerials id="1">\n')
        out.extend('   <base name=%s displaycolor="%s"/>\n' % (quoteattr(n), c) for n, c in materials)
        out.append('  </basematerials>\n')
    out.extend(body)
    out.append(' </resources>\n <build>\n')
    out.extend(build)
    out.append(' </build>\n</model>\n')
    return "".join(out)


def parts_config(objects: Sequence[Object3MF]) -> str:
    """The slicers' own description of objects and their parts: names, and which triangles of the object's
    mesh make each part. PrusaSlicer reads it as ``Metadata/Slic3r_PE_model.config``, Bambu Studio and
    OrcaSlicer as ``Metadata/model_settings.config``; without it they read the object as one part."""
    out = ['<?xml version="1.0" encoding="UTF-8"?>\n<config>\n']
    for obj, oid in zip(objects, _ids(objects)):
        out.append(' <object id="%d" instances_count="%d">\n' % (oid, len(obj.items)))
        out.append('  <metadata type="object" key="name" value=%s/>\n' % quoteattr(obj.name))
        first = 0
        for mesh in obj.parts:
            last = first + len(mesh.triangles) - 1
            out.append('  <volume firstid="%d" lastid="%d">\n' % (first, last))
            out.append('   <metadata type="volume" key="name" value=%s/>\n' % quoteattr(mesh.name))
            out.append('   <metadata type="volume" key="volume_type" value="ModelPart"/>\n')
            if mesh.material:
                out.append('   <metadata type="volume" key="material" value=%s/>\n' % quoteattr(mesh.material))
            out.append('  </volume>\n')
            first = last + 1
        out.append(' </object>\n')
    out.append('</config>\n')
    return "".join(out)


def _text(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def write_3mf(path: str, objects: Sequence[Object3MF], title: str = "") -> int:
    """Write the objects to ``path``; returns the file size."""
    if not objects:
        raise ValueError("nothing to write")
    data = model_xml(objects, title)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", _CONTENT_TYPES)
        zf.writestr("_rels/.rels", _RELS)
        zf.writestr("3D/3dmodel.model", data)
        if any(len(o.parts) > 1 for o in objects):
            config = parts_config(objects)
            zf.writestr("Metadata/Slic3r_PE_model.config", config)
            zf.writestr("Metadata/model_settings.config", config)
    return os.path.getsize(path)


def write_stl(path: str, objects: Sequence[Object3MF]) -> None:
    """A binary STL of the objects' parts, each placed by its object's build items (for CuraEngine, which
    reads STL: names, colours and parts are lost)."""
    tris = []
    for obj in objects:
        for m in obj.items:
            for mesh in obj.parts:
                pts = [_apply(m, p) for p in mesh.points]
                tris.extend((pts[a], pts[b], pts[c]) for a, b, c in mesh.triangles)
    with open(path, "wb") as fh:
        fh.write(b"OpenFillet binary STL".ljust(80, b" "))
        fh.write(struct.pack("<I", len(tris)))
        for a, b, c in tris:
            u = (b[0] - a[0], b[1] - a[1], b[2] - a[2])
            v = (c[0] - a[0], c[1] - a[1], c[2] - a[2])
            n = (u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0])
            ln = (n[0] ** 2 + n[1] ** 2 + n[2] ** 2) ** 0.5 or 1.0
            fh.write(struct.pack("<12fH", n[0] / ln, n[1] / ln, n[2] / ln, *(a + b + c), 0))


def _apply(m: Matrix, p: Vec) -> Vec:
    x, y, z = p
    return (x * m[0] + y * m[3] + z * m[6] + m[9], x * m[1] + y * m[4] + z * m[7] + m[10],
            x * m[2] + y * m[5] + z * m[8] + m[11])


def grid(count: int, size: Tuple[float, float], center: Tuple[float, float], gap: float = 5.0) -> List[Matrix]:
    """Translations that place ``count`` copies of a part of footprint ``size`` (whose own footprint is
    centred on the origin) in a near-square grid around ``center``."""
    cols = int(math.ceil(math.sqrt(count)))
    rows = int(math.ceil(count / float(cols)))
    sx, sy = size[0] + gap, size[1] + gap
    x0 = center[0] - (cols - 1) * sx / 2.0
    y0 = center[1] - (rows - 1) * sy / 2.0
    return [translation(x0 + (i % cols) * sx, y0 + (i // cols) * sy, 0.0) for i in range(count)]


def read_3mf_objects(path: str) -> List[Dict[str, object]]:
    """The build of a 3MF: per build item its object's name, part names (from the parts config, or the
    components), triangles and the unit. For tests and for checking what a file holds."""
    import re
    from xml.etree import ElementTree

    with zipfile.ZipFile(path) as zf:
        root = ElementTree.fromstring(zf.read("3D/3dmodel.model"))
        names = zf.namelist()
        config = zf.read("Metadata/Slic3r_PE_model.config").decode("utf-8") \
            if "Metadata/Slic3r_PE_model.config" in names else ""
    ns = {"c": CORE_NS}
    objs = {o.get("id"): o for o in root.iter("{%s}object" % CORE_NS)}
    parts_of: Dict[str, List[str]] = {}
    for oid, body in re.findall(r'<object id="(\d+)"[^>]*>(.*?)</object>', config, re.S):
        parts_of[oid] = re.findall(r'key="name" value="([^"]*)"/>\s*<metadata type="volume" key="volume_type"', body)
    out = []
    build = root.find("c:build", ns)
    for item in (build if build is not None else []):
        o = objs[item.get("objectid")]
        comps = o.findall("c:components/c:component", ns)
        parts = [objs[c.get("objectid")] for c in comps] if comps else [o]
        out.append({"name": o.get("name"),
                    "parts": parts_of.get(o.get("id") or "") or [p.get("name") for p in parts],
                    "triangles": sum(len(p.findall("c:mesh/c:triangles/c:triangle", ns)) for p in parts),
                    "unit": root.get("unit"), "transform": item.get("transform")})
    return out
