"""Make the reference files of the plate test (docs/plate-test.md).

Runs the benchmark's reference solution for the task ``plate-widen`` (hand-written FreeCAD Python, not a
model) and saves the plate at both widths, then makes a drawing of the wide plate with OpenFillet's own
drawing tools::

    docs/plate-test/plate-80.FCStd       the plate before the change
    docs/plate-test/plate-100.FCStd      after it: what a passing result looks like
    docs/plate-test/plate-100.pdf        the drawing (third request of the test page)
    docs/images/plate-test-drawing.png   the same drawing as an image for the page (needs pdftoppm)

Run it with a Python that can import FreeCAD, or with FREECAD_LIB set. Save with the oldest FreeCAD you
support: a newer FreeCAD opens the files, an older one may not::

    FREECAD_LIB=/path/to/freecad/lib python tools/plate_test/make_files.py
"""

import os
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
OUT = os.path.join(ROOT, "docs", "plate-test")
IMAGE = os.path.join(ROOT, "docs", "images", "plate-test-drawing.png")


def main() -> int:
    from openfillet.cli import find_freecad

    if not find_freecad():
        print("FreeCAD could not be imported: use FreeCAD's Python or set FREECAD_LIB.", file=sys.stderr)
        return 2
    import FreeCAD as App

    from openfillet.bench.runner import FreeCADBackend
    from openfillet.bench.solution_tools import tools
    from openfillet.bench.tasks import load_suite
    from openfillet.tools.fc import FreeCADContext, recompute_from_sheet

    suite = load_suite()
    task = suite.get("plate-widen")
    os.makedirs(OUT, exist_ok=True)
    doc = App.newDocument("MountingPlate")
    App.setActiveDocument(doc.Name)
    FreeCADBackend().run_solution(suite.solution_path(task), FreeCADContext(gui=False), OUT, None)
    sheet = doc.getObject("Params")
    for width in (80, 100):  # the wide one last: the drawing below is of it
        sheet.set("B1", "=%d mm" % width)
        recompute_from_sheet(doc, sheet)
        length = doc.getObject("Plate").Shape.BoundBox.XLength
        assert abs(length - width) < 1e-6, "the plate is %g mm wide, not %d" % (length, width)
        target = os.path.join(OUT, "plate-%d.FCStd" % width)
        scratch = os.path.join(OUT, "scratch.FCStd")  # saveAs keeps the name: save under one, then copy
        doc.saveAs(scratch)
        shutil.copyfile(scratch, target)
        os.remove(scratch)
        print("wrote", os.path.relpath(target, ROOT))

    run = tools()
    run("create_drawing", objects=["Plate"], sheet="A4", views=["top", "front"],
        title_block={"title": "Mounting plate", "drawing_number": "PLATE-TEST"})
    run("add_dimensions", mode="auto")
    pdf = os.path.join(OUT, "plate-100.pdf")
    run("export_drawing", path=pdf, overwrite=True)
    print("wrote", os.path.relpath(pdf, ROOT))
    App.closeDocument(doc.Name)
    if shutil.which("pdftoppm"):
        subprocess.check_call(["pdftoppm", "-r", "110", "-png", "-singlefile", pdf, IMAGE[:-len(".png")]])
        try:  # a small palette PNG, like the other images in docs/images
            from PIL import Image

            Image.open(IMAGE).convert("L").quantize(16).save(IMAGE, optimize=True)
        except ImportError:
            pass
        print("wrote", os.path.relpath(IMAGE, ROOT))
    else:
        print("pdftoppm not found: %s was not made" % os.path.relpath(IMAGE, ROOT), file=sys.stderr)
    return 0


if __name__ == "__main__":
    # Run as the imported module, not as the main program: when FreeCAD is imported, its start-up
    # scripts run in __main__, and FreeCAD 26 then deletes the modules imported there (shutil, subprocess).
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import make_files

    sys.exit(make_files.main())
