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
    ("#7", "unknown size"), ("1/4-24", "not a UNC, UNF, UNEF or 8-UN"), ("#0 UNC", "no #0 UNC"),
    ("3/16-24", "unknown"), ("1-14", "not a UNC"), ("1 1/8-9", "1 1/8 comes with 7 (UNC), 12 (UNF), 18 (UNEF), 8 (8-UN)"),
    ("2 1/4-8", "unknown size"), ("M8x0.5", "the fine pitches 0.75, 1 mm"), ("M2x0.25", "no fine pitch here"),
    ("M3xabc", "bad thread size"), ("", "unknown size"), ("G1/32", "no G1/32 thread in ISO 228-1"),
    ("Rp5/8", "no Rp5/8 thread in ISO 7-1"), ("3 NPT", "no 3 NPT thread"), ("1/4-20 NPT", "18 threads per inch"),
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
    assert len(st.INCH_SIZES) == 73 and st.ALL_SIZES[:len(st.SIZES)] == st.SIZES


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
        assert float(tpi) == st._inch_parts(d)[1] and tap == "%s (%s)" % (name, ("%.4f" % value).lstrip("0"))
    for size, (_s, clear, cbore, csink) in sizes.items():
        row = st.INCH_CLEARANCE.get(size)
        assert clear == (" / ".join("%s (%s)" % (n, ("%.3f" % v).lstrip("0")) for n, v in row) if row else "–")
        cb = st.INCH_COUNTERBORE.get(size)
        assert cbore == ("%s × %s" % tuple(("%.3f" % v).lstrip("0") for v in cb) if cb else "–")
        cs = st.INCH_COUNTERSINK.get(size)
        assert csink == (("%.3f" % cs).lstrip("0") if cs else "–")


# ----------------------------------------------------------------------
# ISO metric fine threads
# ----------------------------------------------------------------------

@pytest.mark.parametrize("text,size", [
    ("M8x1", "M8x1"), ("m8 x 1.0", "M8x1"), ("M10X1.25", "M10x1.25"), ("M12×1.5", "M12x1.5"), ("M6x0.75", "M6x0.75"),
    ("M8x1.25", "M8"), ("M24x3", "M24"),  # the coarse pitch names the coarse thread
])
def test_normalize_fine_sizes(text, size):
    assert st.normalize_size(text) == size and not st.is_inch(text)


def test_fine_lookups():
    assert st.thread_family("M8x1") == "metric_fine" and st.thread_series("M8x1") == "ISO metric fine"
    assert st.pitch("M10x1.25") == 1.25 and st.tap_drill("M10x1.25") == 8.8 and st.tap_drill("M8x1") == 7.0
    assert st.nominal_diameter("M12x1.5") == 12 and st.nominal_size("M12x1.5") == "M12"
    # clearance holes and heads follow the diameter, not the pitch
    assert st.clearance("M8x1", "close") == st.clearance("M8", "close") and st.counterbore("M8x1") == (15.0, 8.6)
    assert st.thread_designation("M8x1") == "M8x1-6H" and st.thread_designation("M8x1", external=True) == "M8x1-6g"
    assert st.thread_label("M8x1") == "M8×1" and st.thread_label("M8") == "M8"
    assert st.minor_diameter("M8x1") == (6.917, 7.153)
    assert st.freecad_thread_candidates("M8x1") == (["ISOMetricFineProfile"], ["M8x1", "M8x1.0", "M8x1.00"], False)
    assert st.threads_per_inch("M8x1") is None


def test_tables_cover_every_fine_size():
    assert list(st.FINE_TAP_DRILL) == st.FINE_SIZES
    for size, (d, p) in st.METRIC_FINE.items():
        assert size == "M%gx%g" % (d, p) and "M%g" % d in st.METRIC_COARSE
        assert p < st.METRIC_COARSE["M%g" % d][1]


@pytest.mark.parametrize("size", st.SIZES + st.FINE_SIZES)
def test_metric_tap_drills_lie_within_the_6h_minor_diameter(size):
    d, p = st.nominal_diameter(size), st.pitch(size)
    tap = st.tap_drill(size)
    assert abs(tap - (d - p)) <= 0.05 + 1e-9  # ISO 2306: about d - P, rounded to a stock drill
    lo, hi = st.minor_diameter(size)
    assert lo == pytest.approx(d - 1.082532 * p, abs=0.001)  # ISO 724 basic minor diameter
    assert lo <= tap <= hi, (size, lo, tap, hi)


def test_thread_profile_iso():
    prof = st.thread_profile("M10")
    assert prof["pitch_diameter"] == pytest.approx(9.026, abs=0.001)  # ISO 724: M10 d2 = 9.026
    assert prof["minor_internal"] == pytest.approx(8.376, abs=0.001) and prof["minor_external"] == pytest.approx(8.160,
                                                                                                                abs=0.001)
    assert prof["angle"] == 60 and prof["taper"] == 0
    g = st.thread_profile("G1/2")
    assert g["angle"] == 55 and g["minor_internal"] == 18.631 and g["pitch_diameter"] == pytest.approx(19.793, abs=0.001)


# ----------------------------------------------------------------------
# inch sizes over 1 in
# ----------------------------------------------------------------------

@pytest.mark.parametrize("text,size", [
    ("1 1/4-7", "1 1/4-7 UNC"), ("1-1/4-7 UNC-2B", "1 1/4-7 UNC"), ("1.25-12", "1 1/4-12 UNF"), ("1 1/4", "1 1/4-7 UNC"),
    ("1 1/4 UNF", "1 1/4-12 UNF"), ("1 1/4-8", "1 1/4-8 UN"), ("1 1/4-8 UN", "1 1/4-8 UN"), ("1 1/4 UN", "1 1/4-8 UN"),
    ("1 5/8", "1 5/8-8 UN"), ("1 5/8-18", "1 5/8-18 UNEF"), ("2-4.5", "2-4.5 UNC"), ("2-4.5 UNC", "2-4.5 UNC"),
    ("2 in", "2-4.5 UNC"), ('2"-8', "2-8 UN"), ("1 1/2-6", "1 1/2-6 UNC"), ("#2-56", "#2-56 UNC"), ("2-64", "#2-64 UNF"),
])
def test_normalize_large_inch_sizes(text, size):
    assert st.normalize_size(text) == size and st.is_inch(size)


def test_large_inch_lookups():
    assert st.threads_per_inch("2-4.5") == 4.5 and st.pitch("2-4.5") == pytest.approx(25.4 / 4.5)
    assert st.tap_drill_name("1 1/4-7") == "1-7/64" and st.tap_drill("1 1/4-7") == pytest.approx(1.1094 * IN)
    assert st.thread_designation("1 1/4-8 UN") == "1 1/4-8 UN-2B" and st.thread_series("1 1/4-8") == "UN"
    assert not st.has_clearance("1 1/4-7") and st.counterbore("1 1/4-7") is None
    assert st.freecad_thread("1 1/4-7") == ("UNC", "1 1/4")
    assert st.INCH_SIZES[-1] == "2-8 UN" and "2-4.5 UNC" in st.INCH_SIZES


# ----------------------------------------------------------------------
# pipe threads
# ----------------------------------------------------------------------

@pytest.mark.parametrize("text,size", [
    ("G1/4", "G1/4"), ("g 1/4", "G1/4"), ("G1/4A", "G1/4"), ("G1-1/4", "G1 1/4"), ("G 1 1/4", "G1 1/4"), ("G2", "G2"),
    ("1/4 BSPP", "G1/4"), ('1/4" BSP', "G1/4"), ("BSPP 3/8", "G3/8"), ("Rp1/2", "Rp1/2"), ("RC 1/2", "Rc1/2"),
    ("1/2 BSPT", "Rc1/2"), ("R1/2", "R1/2"), ("1/4 NPT", "1/4-18 NPT"), ("1/4-18 NPT", "1/4-18 NPT"),
    ("NPT 1/2", "1/2-14 NPT"), ("1 1/4 NPT", "1 1/4-11.5 NPT"), ("1-11.5 NPT", "1-11.5 NPT"), ("1 in NPT", "1-11.5 NPT"),
    ('1/8" NPT', "1/8-27 NPT"),
])
def test_normalize_pipe_sizes(text, size):
    assert st.normalize_size(text) == size and st.is_pipe(size)
    assert st.normalize_size(size) == size


def test_pipe_lookups():
    assert st.thread_family("G1/4") == "G" and not st.is_inch("G1/4") and st.is_inch("1/4 NPT")
    assert st.is_taper("Rc1/2") and st.is_taper("1/2 NPT") and not st.is_taper("Rp1/2") and not st.is_taper("G1/2")
    assert st.pitch("G1/4") == pytest.approx(25.4 / 19) and st.threads_per_inch("1 NPT") == 11.5
    assert st.tap_drill("G1/4") == 11.8 and st.tap_drill("Rp1/4") == 11.8 and st.tap_drill("Rc1/4") == 11.2
    assert st.tap_drill_name("1/4 NPT") == "7/16" and st.tap_drill("1/4 NPT") == pytest.approx(0.4375 * IN)
    assert st.tap_drill_standard("G1/4") == "ISO 228-1 tap drill" and st.tap_drill_name("G1/4") is None
    assert st.thread_designation("G1/2") == "G1/2" and st.thread_designation("G1/2", external=True) == "G1/2A"
    assert st.thread_designation("1/2 NPT") == "1/2-14 NPT" and st.thread_designation("Rc1/2") == "Rc1/2"
    assert st.minor_diameter("G1/4") == (11.445, 11.89)
    assert st.gauge_length("Rc1/2") == 8.2 and st.thread_length("Rc1/2") == 13.2
    assert st.gauge_length("1/4 NPT") == pytest.approx(0.2278 * IN, abs=1e-3)
    assert st.pipe_outside_diameter("1/2 NPT") == pytest.approx(0.840 * IN) and st.pipe_outside_diameter("M8") is None
    # the bore of a taper thread starts at the minor diameter at the gauge plane
    assert st.taper_bore_diameter("Rc1/2") == 18.631
    e1 = 0.75843 + 0.320 / 16
    assert st.taper_bore_diameter("1/2 NPT") == pytest.approx((e1 - 0.8 / 14) * IN, abs=1e-3)
    assert not st.has_clearance("G1/4") and st.counterbore("G1/4") is None and st.countersink("1/4 NPT") is None
    with pytest.raises(ValueError, match="no clearance hole"):
        st.clearance("G1/4")
    with pytest.raises(ValueError, match="external taper thread; a hole for it is Rc1/2"):
        st.tap_drill("R1/2")
    assert not st.can_tap("R1/2") and "R1/2" in st.PIPE_SIZES and "R1/2" not in st.PIPE_HOLE_SIZES
    assert st.freecad_thread_candidates("1/4 NPT")[0] == ["NPT"]
    # lead screw threads are not in FreeCAD's hole tables: no thread type, so the hole falls back to a bore
    assert st.freecad_thread_candidates("Tr16x4") == ([], ["Tr16x4"], False)
    assert st.freecad_thread_candidates("1/2-10 ACME") == ([], ["1/2-10 ACME"], False)


@pytest.mark.parametrize("key", list(st.BSP))
def test_bsp_tables_are_consistent(key):
    tpi, major, minor = st.BSP[key]
    p = 25.4 / tpi
    assert minor == pytest.approx(major - 1.280654 * p, abs=0.002)  # Whitworth form: h = 0.640327 P
    assert minor <= st.BSP_TAP_DRILL[key] <= minor + st.BSP_TD1[tpi]  # within the ISO 228-1 minor tolerance
    if key in st.BSP_TAPER:
        gauge, useful = st.BSP_TAPER[key]
        assert gauge < useful
        assert minor - useful / 16 < st.BSPT_TAP_DRILL[key] < minor  # between the face and the end of the thread


@pytest.mark.parametrize("key", list(st.NPT))
def test_npt_tables_are_consistent(key):
    n, D, e0, l1, l2 = st.NPT[key]
    assert e0 == pytest.approx(D - (0.05 * D + 1.1) / n, abs=2e-5)  # ASME B1.20.1
    assert l2 == pytest.approx((0.8 * D + 6.8) / n, abs=2e-4)
    face = e0 + l1 / 16 - 0.8 / n  # minor diameter at the gauge plane (the face of a tapped hole)
    _name, tap = st.NPT_TAP_DRILL[key]
    assert face - l2 / 16 < tap <= face


def test_user_docs_fine_and_pipe_tables_match_the_data():
    import os

    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "docs", "holes.md")
    fine, bsp, npt = {}, {}, {}
    for line in open(path, encoding="utf-8"):
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) == 4 and cells[0] in st.METRIC_FINE:
            fine[cells[0]] = cells
        elif len(cells) == 7 and cells[0] in st.BSP:
            bsp[cells[0]] = cells
        elif len(cells) == 6 and cells[0] in st.PIPE_SIZES and cells[0].endswith("NPT"):
            npt[cells[0]] = cells
    assert list(fine) == st.FINE_SIZES and list(bsp) == list(st.BSP)
    assert list(npt) == [s for s in st.PIPE_SIZES if s.endswith("NPT")]
    for size, (_s, p, tap, minor) in fine.items():
        assert float(p) == st.pitch(size) and float(tap) == st.tap_drill(size)
        assert minor == "%s / %s" % tuple("%.3f" % v for v in st.minor_diameter(size))
    for key, (_s, tpi, major, minor, tap, taper_tap, gauge) in bsp.items():
        row = st.BSP[key]
        assert (int(tpi), float(major), float(minor), float(tap)) == (row[0], row[1], row[2], st.BSP_TAP_DRILL[key])
        assert taper_tap == ("%g" % st.BSPT_TAP_DRILL[key] if key in st.BSPT_TAP_DRILL else "–")
        assert gauge == ("%g / %g" % st.BSP_TAPER[key] if key in st.BSP_TAPER else "–")
    for size, (_s, od, e1, l1, l2, tap) in npt.items():
        key = st._pipe_parts(size)[1]
        n, D, e0, L1, L2 = st.NPT[key]
        name, value = st.NPT_TAP_DRILL[key]
        assert (float(od), float(l1), float(l2)) == (D, L1, L2)
        assert float(e1) == pytest.approx(e0 + L1 / 16, abs=6e-5)
        assert tap == "%s (%s)" % (name, ("%.4f" % value).lstrip("0"))
