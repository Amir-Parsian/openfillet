import math

import pytest

from openfillet.tools import standards as st


def test_lookups():
    assert st.SIZES[0] == "M1.6" and st.SIZES[-1] == "M24"
    assert [st.clearance("M3", f) for f in st.FITS] == [3.2, 3.4, 3.6]
    assert st.clearance("M3") == 3.4
    assert st.tap_drill("M5") == 4.2 and st.pitch("M5") == 0.8 and st.nominal_diameter("M5") == 5.0
    assert st.counterbore("M3") == (6.5, 3.3)
    assert st.countersink("M6") == (13.7, 90.0)
    assert st.countersink("M2") is None and st.counterbore("M3.5") is None
    assert st.thread_designation("m8") == "M8-6H"


@pytest.mark.parametrize("text,size", [
    ("M3", "M3"), ("m3", "M3"), (" M 3 ", "M3"), ("M3.0", "M3"), ("M3x0.5", "M3"), ("m2.5 x 0.45", "M2.5"),
    ("M1.6", "M1.6"), ("M24X3", "M24"),
])
def test_normalize_size(text, size):
    assert st.normalize_size(text) == size


@pytest.mark.parametrize("text,msg", [
    ("M7", "unknown size"), ("M30", "unknown size"), ("3", "ambiguous size"), ("#10-24 UNF", "has 32 threads"),
    ("#7", "unknown size"), ("1/4-24", "not a UNC, UNF or UNEF"), ("#0 UNC", "no #0 UNC"), ("3/16-24", "unknown"),
    ("1-14", "not a UNC"), ("1 1/8-7", "unknown size"),
    ("M8x0.9", "or a fine pitch"), ("M3xabc", "bad thread size"), ("", "unknown size"),
])
def test_normalize_size_errors(text, msg):
    with pytest.raises(ValueError) as exc:
        st.normalize_size(text)
    assert msg in str(exc.value)


def test_clearance_rejects_unknown_fit():
    with pytest.raises(ValueError) as exc:
        st.clearance("M3", "medium")
    assert "close, normal, loose" in str(exc.value)


def test_tables_cover_every_size():
    for table in (st.TAP_DRILL, st.CLEARANCE):
        assert list(table) == st.SIZES
    assert set(st.COUNTERBORE) == set(st.SOCKET_HEAD) <= set(st.SIZES)
    assert set(st.COUNTERSINK) == set(st.COUNTERSUNK_HEAD) <= set(st.SIZES)


@pytest.mark.parametrize("size", st.SIZES)
def test_tables_are_consistent(size):
    d, p = st.METRIC_COARSE[size]
    assert size == "M" + ("%g" % d)
    tap = st.TAP_DRILL[size]
    assert abs(tap - (d - p)) <= 0.05 + 1e-9  # ISO 2306: about d - P, rounded to a stock drill
    close, normal, loose = st.CLEARANCE[size]
    assert tap < d < close < normal < loose
    if size in st.COUNTERBORE:
        dk, k = st.SOCKET_HEAD[size]
        cb_d, cb_depth = st.COUNTERBORE[size]
        assert loose < dk < cb_d  # the head fits in the counterbore
        assert k == d and 0.25 <= cb_depth - k <= 0.85  # head sits just below the surface
    if size in st.COUNTERSINK:
        dk = st.COUNTERSUNK_HEAD[size]
        assert st.COUNTERSINK[size] == pytest.approx(math.ceil(round((dk + 0.2) * 10, 6)) / 10)


def test_sizes_are_sorted():
    assert [st.METRIC_COARSE[s][0] for s in st.SIZES] == sorted(st.METRIC_COARSE[s][0] for s in st.SIZES)


def test_user_docs_table_matches_the_data():
    import os

    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "docs", "holes.md")
    rows = {}
    for line in open(path, encoding="utf-8"):
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if cells and cells[0] in st.SIZES:
            rows[cells[0]] = cells
    assert list(rows) == st.SIZES

    def nums(text):
        return [float(x) for x in text.replace("×", "/").split("/")] if text != "–" else None

    for size, (_, p, tap, clear, cbore, csink) in rows.items():
        assert float(p) == st.pitch(size) and float(tap) == st.tap_drill(size)
        assert tuple(nums(clear)) == st.CLEARANCE[size]
        assert (tuple(nums(cbore)) if nums(cbore) else None) == st.counterbore(size)
        assert (float(csink) if csink != "–" else None) == st.COUNTERSINK.get(size)


# ----------------------------------------------------------------------
# fine metric threads
# ----------------------------------------------------------------------

@pytest.mark.parametrize("text,size", [
    ("M10x1.25", "M10x1.25"), ("m10 x 1.25", "M10x1.25"), ("M10×1.25", "M10x1.25"),
    ("M8x1", "M8x1"), ("M8X1.0", "M8x1"), ("M12x1.5", "M12x1.5"), ("M24x2", "M24x2"),
])
def test_normalize_fine_sizes(text, size):
    assert st.normalize_size(text) == size
    assert st.nominal_size(size) == size.split("x")[0]
    assert st.is_inch(size) is False


def test_a_plain_metric_size_stays_coarse():
    assert st.normalize_size("M10") == "M10"
    assert st.pitch("M10") == 1.5 and st.thread_series("M10") == "ISO metric coarse"
    assert st.pitch("M10x1.25") == 1.25 and st.thread_series("M10x1.25") == "ISO metric fine"


def test_fine_lookups():
    assert st.pitch("M10x1.25") == 1.25
    assert st.nominal_diameter("M10x1.25") == 10.0
    assert st.tap_drill("M10x1.25") == 8.8
    assert st.tap_drill("M8x1") == 7.0
    assert st.thread_designation("M10x1.25") == "M10x1.25-6H"


@pytest.mark.parametrize("size", st.FINE_SIZES)
def test_fine_tables_are_consistent(size):
    d, p = st.METRIC_FINE[size]
    assert size == "M%gx%g" % (d, p)
    nominal = st.nominal_size(size)
    assert nominal in st.SIZES
    assert st.METRIC_COARSE[nominal][1] > p  # a fine pitch is finer than the coarse one
    assert abs(st.tap_drill(size) - (d - p)) <= 0.05 + 1e-9  # ISO 2306: about d - P
    assert st.tap_drill(size) < d


@pytest.mark.parametrize("size", st.FINE_SIZES)
def test_fine_sizes_share_the_coarse_clearance_and_heads(size):
    nominal = st.nominal_size(size)
    assert st.clearance(size) == st.clearance(nominal)
    assert st.counterbore(size) == st.counterbore(nominal)
    assert st.countersink(size) == st.countersink(nominal)


def test_user_docs_fine_table_matches_the_data():
    import os

    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "docs", "holes.md")
    rows = {}
    for line in open(path, encoding="utf-8"):
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if cells and cells[0] in st.FINE_SIZES:
            rows[cells[0]] = cells
    assert list(rows) == st.FINE_SIZES
    for size, (_size, pitch, tap) in rows.items():
        assert float(pitch) == st.pitch(size)
        assert float(tap) == st.tap_drill(size)


# ----------------------------------------------------------------------
# inch (Unified) sizes
# ----------------------------------------------------------------------

IN = 25.4


@pytest.mark.parametrize("text,size", [
    ("1/4-20", "1/4-20 UNC"), ("1/4-20 UNC", "1/4-20 UNC"), ("1/4-20UNC-2B", "1/4-20 UNC"), ("1/4 unc", "1/4-20 UNC"),
    ("1/4", "1/4-20 UNC"), ("1/4 UNF", "1/4-28 UNF"), ("1/4-28", "1/4-28 UNF"), ("1/4-32", "1/4-32 UNEF"),
    ('1/4"-20 UNC', "1/4-20 UNC"), ("1/4 in", "1/4-20 UNC"), (".25-20", "1/4-20 UNC"), ("0.250-20", "1/4-20 UNC"),
    ("#10-32", "#10-32 UNF"), ("10-32", "#10-32 UNF"), ("No. 10-32", "#10-32 UNF"), ("#10", "#10-24 UNC"),
    ("10 UNC", "#10-24 UNC"), ("0.190-24", "#10-24 UNC"), ("#0", "#0-80 UNF"), ("#1-64", "#1-64 UNC"),
    ("1-64", "#1-64 UNC"), ("1-72", "#1-72 UNF"), ("1-8", "1-8 UNC"), ("1-8 UN", "1-8 UNC"), ("1-12 UNF", "1-12 UNF"),
    ("1 in", "1-8 UNC"), ("#12-32", "#12-32 UNEF"), ("1/2-13 UNC-2B", "1/2-13 UNC"),
])
def test_normalize_inch_sizes(text, size):
    assert st.normalize_size(text) == size
    assert st.is_inch(text) and st.normalize_size(size) == size


def test_inch_lookups_in_mm():
    assert st.tap_drill("1/4-20") == pytest.approx(0.201 * IN) and st.tap_drill_name("1/4-20") == "#7"
    assert st.tap_drill_name("5/16-18") == "F" and st.tap_drill_name("M5") is None
    assert st.pitch("1/4-20") == pytest.approx(IN / 20) and st.threads_per_inch("#10-32") == 32
    assert st.nominal_diameter("#10-32") == pytest.approx(0.19 * IN) and st.nominal_size("#10-32") == "#10"
    assert [st.clearance("1/4-20", f) / IN for f in st.FITS] == pytest.approx([0.266, 0.281, 0.297])
    assert st.clearance_drill_name("1/4-20", "close") == "17/64" and st.clearance_standard("1/4", "loose") == \
        "ASME B18.2.8 loose"
    assert [x / IN for x in st.counterbore("#10-32")] == pytest.approx([0.375, 0.200])
    d, angle = st.countersink("1/4-20")
    assert d / IN == pytest.approx(0.541) and angle == 82
    assert st.thread_designation("1/4-20") == "1/4-20 UNC-2B" and st.thread_designation("M5") == "M5-6H"
    assert st.freecad_thread("#10-32") == ("UNF", "#10") and st.freecad_thread("M5") == ("ISOMetricProfile", "M5")
    assert st.from_freecad_thread("UNC", "1/4") == "1/4-20 UNC" and st.from_freecad_thread("NPT", "1/4") is None
    assert not st.has_clearance("#12-24") and st.counterbore("#12-24") is None
    with pytest.raises(ValueError, match="no clearance hole for #12"):
        st.clearance("#12-24")
    assert len(st.INCH_SIZES) == 50 and st.ALL_SIZES[:len(st.SIZES)] == st.SIZES


@pytest.mark.parametrize("designation", st.INCH_SIZES)
def test_inch_tables_are_consistent(designation):
    size, tpi, series = st._inch_parts(designation)
    d = st.INCH_NOMINAL[size]
    name, tap = st.INCH_TAP_DRILL[designation]
    assert abs(tap - (d - 1.0 / tpi)) <= 0.013  # about 75 % thread: major diameter minus 1/TPI
    if size in st.INCH_CLEARANCE:
        close, normal, loose = (v for _n, v in st.INCH_CLEARANCE[size])
        assert tap < d < close < normal < loose
    if size in st.INCH_COUNTERBORE:
        head_d, head_h = st.INCH_SOCKET_HEAD[size]
        cb_d, cb_depth = st.INCH_COUNTERBORE[size]
        assert head_d < cb_d and st.INCH_CLEARANCE[size][2][1] < cb_d
        assert 0.009 <= round(cb_depth - head_h, 4) <= 0.032  # the head sits just below the surface
    if size in st.INCH_COUNTERSINK:
        assert st.INCH_COUNTERSINK[size] == pytest.approx(st.INCH_FLAT_HEAD[size] + 0.010)
        assert st.INCH_COUNTERSINK[size] > st.INCH_CLEARANCE[size][2][1]


def test_inch_drill_names_match_their_diameters():
    fractions = {}
    for name, value in [v for v in st.INCH_TAP_DRILL.values()] + [x for row in st.INCH_CLEARANCE.values() for x in row]:
        if "/" in name:
            whole, _, frac = name.rpartition("-")
            num, den = frac.split("/")
            assert value == pytest.approx(int(whole or 0) + int(num) / int(den), abs=0.0006), name
        fractions.setdefault(name, set()).add(value)
    # a drill has one diameter wherever it is used (ASME B18.2.8 rounds to 3 places, tap drill tables to 4)
    assert all(max(v) - min(v) <= 0.0006 for v in fractions.values()), fractions


def test_user_docs_inch_tables_match_the_data():
    import os

    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "docs", "holes.md")
    threads, sizes = {}, {}
    for line in open(path, encoding="utf-8"):
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) == 4 and cells[1] in st.INCH_SERIES:
            threads["%s %s" % (cells[0], cells[1])] = cells
        elif len(cells) == 4 and cells[0] in st.INCH_NOMINAL:
            sizes[cells[0]] = cells
    assert list(threads) == st.INCH_SIZES and list(sizes) == list(st.INCH_NOMINAL)
    for d, (_t, _s, tpi, tap) in threads.items():
        name, value = st.INCH_TAP_DRILL[d]
        assert int(tpi) == st._inch_parts(d)[1] and tap == "%s (%s)" % (name, ("%.4f" % value)[1:])
    for size, (_s, clear, cbore, csink) in sizes.items():
        row = st.INCH_CLEARANCE.get(size)
        assert clear == (" / ".join("%s (%s)" % (n, ("%.3f" % v).lstrip("0")) for n, v in row) if row else "–")
        cb = st.INCH_COUNTERBORE.get(size)
        assert cbore == ("%s × %s" % tuple(("%.3f" % v).lstrip("0") for v in cb) if cb else "–")
        cs = st.INCH_COUNTERSINK.get(size)
        assert csink == (("%.3f" % cs).lstrip("0") if cs else "–")
