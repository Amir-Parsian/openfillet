"""run_variants grids, value lists, CSV tables, removal, limits, best, reports and goal_seek on a real box."""

import csv

from pytest import approx

from test_variants_freecad import _box


def test_grid_limits_best_changes_and_report(run, doc, tmp_path):
    box = _box(run, doc)
    report = tmp_path / "out" / "variants.csv"
    out = run("run_variants", sweep={"parameter": "width", "values": [10, 30], "parameter2": "height",
                                     "values2": [4, 8]},
              limits=["volume_mm3<=5000", "size_z>=4"], best="-volume_mm3", report=str(report))
    rows = {row["variant"]: row for row in out["variants"]}
    assert list(rows) == ["width=10, height=4", "width=10, height=8", "width=30, height=4", "width=30, height=8"]
    assert rows["width=30, height=8"]["within_limits"] is False
    assert rows["width=30, height=8"]["limit_failures"] == ["volume_mm3 9600 > 5000"]
    assert rows["width=30, height=4"]["volume_mm3"] == approx(4800)
    assert out["best"]["variant"] == "width=30, height=4"  # the largest within the limits
    assert out["original"]["volume_mm3"] == approx(40 * 20 * 5)
    assert rows["width=10, height=4"]["change_percent"]["volume_mm3"] == approx(-60)
    assert rows["width=10, height=4"]["area_mm2"] == approx(2 * (40 * 10 + 40 * 4 + 10 * 4))
    assert rows["width=10, height=4"]["center_of_volume"] == approx([20, 5, 2])
    assert "1 outside the limits" in out["limits"]
    with open(str(report), newline="") as fh:
        table = list(csv.reader(fh))
    assert table[0][:3] == ["Variant", "width", "height"] and table[4][-1].startswith("outside limits")
    assert box.Width.Value == approx(20)


def test_csv_table_and_remove(run, doc, tmp_path):
    _box(run, doc)
    path = tmp_path / "sizes.csv"
    path.write_text("name,width,height\nthin,12,3\nthick,12,9\n", encoding="utf-8")
    out = run("run_variants", table_file=str(path))
    assert [row["size"] for row in out["variants"]] == [approx([40, 12, 3]), approx([40, 12, 9])]
    gone = run("run_variants", remove=["THIN"])
    assert gone["removed"] == ["THIN"] and gone["stored"] == ["thick"]
    bad = run.raw("run_variants", remove=["nope"])
    assert bad.is_error and "unknown variant" in bad.text


def test_goal_seek_finds_the_width_for_a_volume(run, doc):
    box = _box(run, doc)
    out = run("goal_seek", parameter="width", start=5, stop=50, quantity="volume_mm3", target=6000)
    assert out["goal"]["reached"] and float(out["goal"]["value"].split()[0]) == approx(30, rel=1e-3)
    assert out["goal"]["value"].endswith("mm") and out["restored"]
    assert box.Width.Value == approx(20)
    far = run.raw("goal_seek", parameter="width", start=5, stop=10, quantity="volume_mm3", target=6000)
    assert far.is_error and "widen the range" in far.text
