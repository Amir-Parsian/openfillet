"""Object colours for the viewer and the software renderer, with or without the FreeCAD GUI.

Without the GUI, objects have no ``ViewObject`` to hold a colour. ``set_appearance``
then stores it in two custom properties of the object (``CopilotColor`` and
``CopilotTransparency``), which are saved with the document. Colours of FreeCAD
files saved by the desktop app live in ``GuiDocument.xml`` inside the FCStd zip;
:func:`apply_fcstd_appearance` copies them into those properties when such a file
is imported headless. Objects without a colour get one from a palette.

An object can also have an appearance from the library (``appearance_library.py``): a look such as
Oak or Brushed aluminium. Its name and what was changed about it are kept as JSON in a third
property, ``CopilotAppearance``, with or without the GUI; the colour stays where it was, so
whatever knows only colours still shows the right one.
"""

from __future__ import annotations

import json
import struct
import zipfile
from typing import Any, Dict, Iterable, List, Optional, Tuple
from xml.etree import ElementTree

from .appearance_library import APPEARANCE_PROPERTY, Surface, parse_spec, resolve

RGB = Tuple[float, float, float]

COLOR_PROPERTY = "CopilotColor"
TRANSPARENCY_PROPERTY = "CopilotTransparency"
PROPERTY_GROUP = "Copilot"

# Muted colours that read well on a light background; the first is FreeCAD-like steel grey.
PALETTE: List[RGB] = [
    (0.72, 0.76, 0.82),
    (0.86, 0.62, 0.40),
    (0.52, 0.72, 0.58),
    (0.64, 0.62, 0.84),
    (0.86, 0.75, 0.44),
    (0.50, 0.70, 0.82),
    (0.82, 0.54, 0.58),
    (0.62, 0.74, 0.72),
]

_MAX_XML_BYTES = 50 * 1024 * 1024


def palette_color(index: int) -> RGB:
    return PALETTE[index % len(PALETTE)]


def _clamp01(v: Any) -> float:
    return max(0.0, min(1.0, float(v)))


def _props(obj: Any) -> List[str]:
    try:
        return list(obj.PropertiesList)
    except Exception:
        return []


def stored_appearance(obj: Any) -> Tuple[Optional[RGB], Optional[int]]:
    """The colour and transparency (0-100) kept in the object's Copilot properties, if any."""
    props = _props(obj)
    color = transparency = None
    if COLOR_PROPERTY in props:
        try:
            c = getattr(obj, COLOR_PROPERTY)
            color = (_clamp01(c[0]), _clamp01(c[1]), _clamp01(c[2]))
        except Exception:
            color = None
    if TRANSPARENCY_PROPERTY in props:
        try:
            transparency = max(0, min(100, int(getattr(obj, TRANSPARENCY_PROPERTY))))
        except Exception:
            transparency = None
    return color, transparency


def store_appearance(obj: Any, color: Optional[Iterable[float]] = None, transparency: Optional[int] = None) -> None:
    """Keep a colour (RGB 0-1) and/or transparency (0-100) on the object itself."""
    props = _props(obj)
    if color is not None:
        rgb = tuple(_clamp01(c) for c in list(color)[:3])
        if COLOR_PROPERTY not in props:
            obj.addProperty("App::PropertyColor", COLOR_PROPERTY, PROPERTY_GROUP,
                            "Colour shown in the OpenFillet web viewer")
        setattr(obj, COLOR_PROPERTY, rgb)
    if transparency is not None:
        if TRANSPARENCY_PROPERTY not in props:
            obj.addProperty("App::PropertyPercent", TRANSPARENCY_PROPERTY, PROPERTY_GROUP,
                            "Transparency (0-100) in the OpenFillet web viewer")
        setattr(obj, TRANSPARENCY_PROPERTY, max(0, min(100, int(transparency))))


def stored_look(obj: Any) -> Optional[Dict[str, Any]]:
    """The appearance kept on the object itself: {"name": ..., changes}, or None."""
    if APPEARANCE_PROPERTY not in _props(obj):
        return None
    try:
        return parse_spec(getattr(obj, APPEARANCE_PROPERTY))
    except Exception:
        return None


def store_look(obj: Any, spec: Optional[Dict[str, Any]]) -> None:
    """Keep an appearance (:func:`appearance_library.make_spec`) on the object; None removes it."""
    if APPEARANCE_PROPERTY not in _props(obj):
        if not spec:
            return
        obj.addProperty("App::PropertyString", APPEARANCE_PROPERTY, PROPERTY_GROUP,
                        "Surface appearance from OpenFillet's library, for the 3D view and rendered pictures")
    setattr(obj, APPEARANCE_PROPERTY, json.dumps(spec, sort_keys=True) if spec else "")


def object_look(obj: Any) -> Optional[Dict[str, Any]]:
    """The appearance to draw ``obj`` with: its own, else that of a container it is in."""
    spec = stored_look(obj)
    if spec is None:
        for parent in _parents(obj):
            spec = stored_look(parent)
            if spec is not None:
                break
    return spec


def object_surface(obj: Any, color: RGB) -> Surface:
    """What the renderers shade ``obj`` with, given its colour (:func:`object_appearance`)."""
    return resolve(object_look(obj), color)


def _view_appearance(obj: Any) -> Tuple[Optional[RGB], Optional[int]]:
    vo = getattr(obj, "ViewObject", None)
    if vo is None:
        return None, None
    color = transparency = None
    try:
        app = getattr(vo, "ShapeAppearance", None)
        c = app[0].DiffuseColor if app else vo.ShapeColor
        color = (_clamp01(c[0]), _clamp01(c[1]), _clamp01(c[2]))
    except Exception:
        color = None
    try:
        transparency = int(vo.Transparency)
    except Exception:
        transparency = None
    return color, transparency


def _parents(obj: Any) -> List[Any]:
    out = []
    seen = set()
    current = obj
    while True:
        try:
            parent = current.getParentGeoFeatureGroup()
        except Exception:
            parent = None
        if parent is None or parent.Name in seen:
            return out
        seen.add(parent.Name)
        out.append(parent)
        current = parent


def object_appearance(obj: Any, index: int = 0) -> Tuple[RGB, float]:
    """(RGB colour, opacity) to draw ``obj`` with; ``index`` picks the palette colour."""
    color, transparency = stored_appearance(obj)
    if color is None or transparency is None:
        vcolor, vtrans = _view_appearance(obj)
        color = color if color is not None else vcolor
        transparency = transparency if transparency is not None else vtrans
    if color is None or transparency is None:
        for parent in _parents(obj):  # e.g. the App::Part of an imported assembly
            pcolor, ptrans = stored_appearance(parent)
            color = color if color is not None else pcolor
            transparency = transparency if transparency is not None else ptrans
    if color is None:
        color = palette_color(index)
    opacity = 1.0 - (transparency or 0) / 100.0
    return color, max(0.05, min(1.0, opacity))


# ----------------------------------------------------------------------
# colours saved by the desktop app
# ----------------------------------------------------------------------

def _parse_xml(data: bytes) -> Optional[ElementTree.Element]:
    if len(data) > _MAX_XML_BYTES or b"<!DOCTYPE" in data or b"<!ENTITY" in data:
        return None
    try:
        return ElementTree.fromstring(data)
    except ElementTree.ParseError:
        return None


def _unpack_rgb(packed: int) -> RGB:
    return (((packed >> 24) & 255) / 255.0, ((packed >> 16) & 255) / 255.0, ((packed >> 8) & 255) / 255.0)


def _material_list(data: bytes) -> Tuple[Optional[RGB], Optional[float]]:
    """Diffuse colour and transparency (0-1) of the first material in a MaterialList file."""
    # count, then per material: ambient, diffuse, specular, emissive (packed RGBA), shininess, transparency
    if len(data) < 4 + 24:
        return None, None
    count = struct.unpack_from("<I", data, 0)[0]
    if count < 1:
        return None, None
    diffuse = struct.unpack_from("<I", data, 8)[0]
    transparency = struct.unpack_from("<f", data, 24)[0]
    if not 0.0 <= transparency <= 1.0:
        transparency = None
    return _unpack_rgb(diffuse), transparency


def read_fcstd_appearance(path: str) -> Tuple[Dict[str, Tuple[Optional[RGB], Optional[int]]], Dict[str, str], Dict[str, str]]:
    """Colours of a FreeCAD file saved by the desktop app.

    Returns ({object name: (colour, transparency 0-100)}, {object name: label},
    {body name: tip feature name}); empty when the file holds no GUI data.
    """
    colors: Dict[str, Tuple[Optional[RGB], Optional[int]]] = {}
    labels: Dict[str, str] = {}
    tips: Dict[str, str] = {}
    try:
        zf = zipfile.ZipFile(path)
    except (OSError, zipfile.BadZipFile):
        return colors, labels, tips
    with zf:
        names = set(zf.namelist())
        if "GuiDocument.xml" not in names:
            return colors, labels, tips

        def read(name: str) -> bytes:
            info = zf.getinfo(name)
            return zf.read(name) if info.file_size <= _MAX_XML_BYTES else b""

        gui = _parse_xml(read("GuiDocument.xml"))
        if gui is None:
            return colors, labels, tips
        for vp in gui.iter("ViewProvider"):
            name = vp.get("name")
            if not name:
                continue
            color: Optional[RGB] = None
            transparency: Optional[int] = None
            for prop in vp.iter("Property"):
                pname = prop.get("name")
                try:
                    if pname == "ShapeAppearance":
                        ml = prop.find("MaterialList")
                        fname = ml.get("file") if ml is not None else None
                        if fname and fname in names:
                            c, t = _material_list(read(fname))
                            color = c or color
                            if transparency is None and t is not None:
                                transparency = int(round(t * 100))
                    elif pname == "ShapeColor" and color is None:
                        pc = prop.find("PropertyColor")
                        if pc is not None and pc.get("value"):
                            color = _unpack_rgb(int(pc.get("value")))
                    elif pname == "Transparency":
                        iv = prop.find("Integer")
                        if iv is not None and iv.get("value") is not None:
                            transparency = int(iv.get("value"))
                except (ValueError, TypeError, struct.error, KeyError):
                    continue
            if color is not None or transparency is not None:
                colors[name] = (color, transparency)

        if "Document.xml" in names:
            doc = _parse_xml(read("Document.xml"))
            if doc is not None:
                data = doc.find("ObjectData")
                for obj in (data if data is not None else []):
                    name = obj.get("name")
                    for prop in obj.iter("Property"):
                        if prop.get("name") == "Label":
                            s = prop.find("String")
                            if name and s is not None and s.get("value") is not None:
                                labels[name] = s.get("value")
                        elif prop.get("name") == "Tip":
                            link = prop.find("Link")
                            if name and link is not None and link.get("value"):
                                tips[name] = link.get("value")
    return colors, labels, tips


def apply_fcstd_appearance(path: str, new_objects: List[Any]) -> int:
    """Copy the desktop app's colours from ``path`` onto objects just merged from it.

    Merged objects keep their names unless the document already had one; then the
    label decides. A Body is drawn with its tip feature's colour, as in FreeCAD.
    Returns the number of objects that got a colour.
    """
    colors, labels, tips = read_fcstd_appearance(path)
    if not colors:
        return 0
    by_label: Dict[str, str] = {}
    for name, label in labels.items():
        by_label.setdefault(label, name)
    count = 0
    for obj in new_objects:
        if getattr(obj, "Shape", None) is None or obj.TypeId.startswith(("App::Origin", "App::Line", "App::Plane",
                                                                          "App::Point")):
            continue
        source = obj.Name if obj.Name in labels and labels[obj.Name] == obj.Label else by_label.get(obj.Label, obj.Name)
        color, transparency = colors.get(source, (None, None))
        tip = tips.get(source)
        if tip and colors.get(tip, (None, None))[0] is not None:
            color, tip_transparency = colors[tip]
            transparency = tip_transparency if tip_transparency is not None else transparency
        if color is None and not transparency:
            continue
        try:
            store_appearance(obj, color, transparency or None)
            count += 1
        except Exception:
            continue
    return count
