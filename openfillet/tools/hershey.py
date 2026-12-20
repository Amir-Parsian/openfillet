"""A single-stroke font: Hershey Roman Simplex, for engraving with a V-bit or a small end mill.

Each glyph is a set of strokes (polylines) rather than an outline, so a tool can follow it once and
cut a groove of its own width. The add_text tool uses it with ``font="single-stroke"`` and whenever
no font file is available: it needs nothing outside this module.

The glyph data is the Roman Simplex font ("futural") in James Hurt's .jhf format, ASCII 32 to 126,
one string per character. Each string starts with the glyph's left and right bounds, then the stroke
points as pairs of characters, coordinates being the character code minus ord("R"); " R" lifts the
pen. Hershey's y axis points down; the capitals run from y = -12 (top) to the baseline at y = 9.

Acknowledgements (required by the distribution terms of the Hershey font data):

- The Hershey Fonts were originally created by Dr. A. V. Hershey while working at the U. S.
  National Bureau of Standards.
- The format of the Font data in this distribution was originally created by James Hurt,
  Cognition, Inc., 900 Technology Park Drive, Billerica, MA 01821.

Everything here is plain Python, so the layout is unit-tested without FreeCAD.
"""

from __future__ import annotations

from typing import List, Tuple

Point = Tuple[float, float]
Stroke = List[Point]

CAP_TOP = -12  # Hershey units: top of the capitals
BASELINE = 9  # Hershey units: the baseline (y points down)
CAP_UNITS = BASELINE - CAP_TOP  # 21 units of cap height
FIRST, LAST = 32, 126

_GLYPHS = (
    'JZ',  # space
    'MWRFRT RRYQZR[SZRY',  # '!'
    'JZNFNM RVFVM',  # '"'
    'H]SBLb RYBRb RLOZO RKUYU',  # '#'
    'H\\PBP_ RTBT_ RYIWGTFPFMGKIKKLMMNOOUQWRXSYUYXWZT[P[MZKX',  # '$'
    'F^[FI[ RNFPHPJOLMMKMIKIIJGLFNFPGSHVHYG[F RWTUUTWTYV[X[ZZ[X[VYTWT',  # '%'
    'E_\\O\\N[MZMYNXPVUTXRZP[L[JZIYHWHUISJRQNRMSKSIRGPFNGMIMKNNPQUXWZY[[[\\Z\\Y',  # '&'
    'MWRHQGRFSGSIRKQL',  # "'"
    'KYVBTDRGPKOPOTPYR]T`Vb',  # '('
    'KYNBPDRGTKUPUTTYR]P`Nb',  # ')'
    'JZRLRX RMOWU RWOMU',  # '*'
    'E_RIR[ RIR[R',  # '+'
    'NVSWRXQWRVSWSYQ[',  # ','
    'E_IR[R',  # '-'
    'NVRVQWRXSWRV',  # '.'
    'G][BIb',  # '/'
    'H\\QFNGLJKOKRLWNZQ[S[VZXWYRYOXJVGSFQF',  # '0'
    'H\\NJPISFS[',  # '1'
    'H\\LKLJMHNGPFTFVGWHXJXLWNUQK[Y[',  # '2'
    'H\\MFXFRNUNWOXPYSYUXXVZS[P[MZLYKW',  # '3'
    'H\\UFKTZT RUFU[',  # '4'
    'H\\WFMFLOMNPMSMVNXPYSYUXXVZS[P[MZLYKW',  # '5'
    'H\\XIWGTFRFOGMJLOLTMXOZR[S[VZXXYUYTXQVOSNRNOOMQLT',  # '6'
    'H\\YFO[ RKFYF',  # '7'
    'H\\PFMGLILKMMONSOVPXRYTYWXYWZT[P[MZLYKWKTLRNPQOUNWMXKXIWGTFPF',  # '8'
    'H\\XMWPURRSQSNRLPKMKLLINGQFRFUGWIXMXRWWUZR[P[MZLX',  # '9'
    'NVROQPRQSPRO RRVQWRXSWRV',  # ':'
    'NVROQPRQSPRO RSWRXQWRVSWSYQ[',  # ';'
    'F^ZIJRZ[',  # '<'
    'E_IO[O RIU[U',  # '='
    'F^JIZRJ[',  # '>'
    'I[LKLJMHNGPFTFVGWHXJXLWNVORQRT RRYQZR[SZRY',  # '?'
    'E`WNVLTKQKOLNMMPMSNUPVSVUUVS RQKOMNPNSOUPV RWKVSVUXVZV\\T]Q]O\\L[JYHWGTFQFNGLHJJILHOHRIUJWLYNZQ[T[WZYYZX RXKWSWUXV',  # '@'
    'I[RFJ[ RRFZ[ RMTWT',  # 'A'
    'G\\KFK[ RKFTFWGXHYJYLXNWOTP RKPTPWQXRYTYWXYWZT[K[',  # 'B'
    'H]ZKYIWGUFQFOGMILKKNKSLVMXOZQ[U[WZYXZV',  # 'C'
    'G\\KFK[ RKFRFUGWIXKYNYSXVWXUZR[K[',  # 'D'
    'H[LFL[ RLFYF RLPTP RL[Y[',  # 'E'
    'HZLFL[ RLFYF RLPTP',  # 'F'
    'H]ZKYIWGUFQFOGMILKKNKSLVMXOZQ[U[WZYXZVZS RUSZS',  # 'G'
    'G]KFK[ RYFY[ RKPYP',  # 'H'
    'NVRFR[',  # 'I'
    'JZVFVVUYTZR[P[NZMYLVLT',  # 'J'
    'G\\KFK[ RYFKT RPOY[',  # 'K'
    'HYLFL[ RL[X[',  # 'L'
    'F^JFJ[ RJFR[ RZFR[ RZFZ[',  # 'M'
    'G]KFK[ RKFY[ RYFY[',  # 'N'
    'G]PFNGLIKKJNJSKVLXNZP[T[VZXXYVZSZNYKXIVGTFPF',  # 'O'
    'G\\KFK[ RKFTFWGXHYJYMXOWPTQKQ',  # 'P'
    'G]PFNGLIKKJNJSKVLXNZP[T[VZXXYVZSZNYKXIVGTFPF RSWY]',  # 'Q'
    'G\\KFK[ RKFTFWGXHYJYLXNWOTPKP RRPY[',  # 'R'
    'H\\YIWGTFPFMGKIKKLMMNOOUQWRXSYUYXWZT[P[MZKX',  # 'S'
    'JZRFR[ RKFYF',  # 'T'
    'G]KFKULXNZQ[S[VZXXYUYF',  # 'U'
    'I[JFR[ RZFR[',  # 'V'
    'F^HFM[ RRFM[ RRFW[ R\\FW[',  # 'W'
    'H\\KFY[ RYFK[',  # 'X'
    'I[JFRPR[ RZFRP',  # 'Y'
    'H\\YFK[ RKFYF RK[Y[',  # 'Z'
    'KYOBOb RPBPb ROBVB RObVb',  # '['
    'KYKFY^',  # '\\'
    'KYTBTb RUBUb RNBUB RNbUb',  # ']'
    'JZRDJR RRDZR',  # '^'
    'I[Ib[b',  # '_'
    'NVSKQMQORPSORNQO',  # '`'
    'I\\XMX[ RXPVNTMQMONMPLSLUMXOZQ[T[VZXX',  # 'a'
    'H[LFL[ RLPNNPMSMUNWPXSXUWXUZS[P[NZLX',  # 'b'
    'I[XPVNTMQMONMPLSLUMXOZQ[T[VZXX',  # 'c'
    'I\\XFX[ RXPVNTMQMONMPLSLUMXOZQ[T[VZXX',  # 'd'
    'I[LSXSXQWOVNTMQMONMPLSLUMXOZQ[T[VZXX',  # 'e'
    'MYWFUFSGRJR[ ROMVM',  # 'f'
    'I\\XMX]W`VaTbQbOa RXPVNTMQMONMPLSLUMXOZQ[T[VZXX',  # 'g'
    'I\\MFM[ RMQPNRMUMWNXQX[',  # 'h'
    'NVQFRGSFREQF RRMR[',  # 'i'
    'MWRFSGTFSERF RSMS^RaPbNb',  # 'j'
    'IZMFM[ RWMMW RQSX[',  # 'k'
    'NVRFR[',  # 'l'
    'CaGMG[ RGQJNLMOMQNRQR[ RRQUNWMZM\\N]Q][',  # 'm'
    'I\\MMM[ RMQPNRMUMWNXQX[',  # 'n'
    'I\\QMONMPLSLUMXOZQ[T[VZXXYUYSXPVNTMQM',  # 'o'
    'H[LMLb RLPNNPMSMUNWPXSXUWXUZS[P[NZLX',  # 'p'
    'I\\XMXb RXPVNTMQMONMPLSLUMXOZQ[T[VZXX',  # 'q'
    'KXOMO[ ROSPPRNTMWM',  # 'r'
    'J[XPWNTMQMNNMPNRPSUTWUXWXXWZT[Q[NZMX',  # 's'
    'MYRFRWSZU[W[ ROMVM',  # 't'
    'I\\MMMWNZP[S[UZXW RXMX[',  # 'u'
    'JZLMR[ RXMR[',  # 'v'
    'G]JMN[ RRMN[ RRMV[ RZMV[',  # 'w'
    'J[MMX[ RXMM[',  # 'x'
    'JZLMR[ RXMR[P_NaLbKb',  # 'y'
    'J[XMM[ RMMXM RM[X[',  # 'z'
    'KYTBRCQDPFPHQJRKSMSOQQ RRCQEQGRISJTLTNSPORSTTVTXSZR[Q]Q_Ra RQSSUSWRYQZP\\P^Q`RaTb',  # '{'
    'NVRBRb',  # '|'
    'KYPBRCSDTFTHSJRKQMQOSQ RRCSESGRIQJPLPNQPURQTPVPXQZR[S]S_Ra RSSQUQWRYSZT\\T^S`RaPb',  # '}'
    'F^IUISJPLONOPPTSVTXTZS[Q RISJQLPNPPQTTVUXUZT[Q[O',  # '~'
)


def supported(ch: str) -> bool:
    return len(ch) == 1 and FIRST <= ord(ch) <= LAST


def glyph(ch: str) -> Tuple[int, int, List[List[Tuple[int, int]]]]:
    """(left, right, strokes) of a character in Hershey units (y down). Unsupported characters are
    drawn as '?'."""
    if not supported(ch):
        ch = "?"
    data = _GLYPHS[ord(ch) - FIRST]
    left, right = ord(data[0]) - 82, ord(data[1]) - 82
    strokes: List[List[Tuple[int, int]]] = []
    current: List[Tuple[int, int]] = []
    for i in range(2, len(data) - 1, 2):
        pair = data[i:i + 2]
        if pair == " R":
            if current:
                strokes.append(current)
            current = []
            continue
        current.append((ord(pair[0]) - 82, ord(pair[1]) - 82))
    if current:
        strokes.append(current)
    return left, right, strokes


def unsupported(text: str) -> List[str]:
    """The characters of ``text`` the font has no glyph for (each once, in order)."""
    out: List[str] = []
    for ch in text:
        if not supported(ch) and ch not in out:
            out.append(ch)
    return out


def layout(text: str, cap_height: float, tracking: float = 0.0) -> Tuple[List[List[Stroke]], float]:
    """Strokes of a line of text in mm, per character: x from 0 at the start of the line, y up from the
    baseline, capitals ``cap_height`` tall. ``tracking`` adds space between characters (mm). Returns
    (glyphs, advance width of the line); a glyph is a list of strokes, empty for a space."""
    s = float(cap_height) / CAP_UNITS
    x = 0.0
    out: List[List[Stroke]] = []
    for i, ch in enumerate(text):
        left, right, strokes = glyph(ch)
        out.append([[(x + (px - left) * s, (BASELINE - py) * s) for px, py in st] for st in strokes])
        x += (right - left) * s
        if i < len(text) - 1:
            x += tracking
    return out, x


def ink_bounds(glyphs: List[List[Stroke]]) -> Tuple[float, float, float, float]:
    """(xmin, ymin, xmax, ymax) of the stroke centre lines; zeros for text without strokes."""
    pts = [p for g in glyphs for st in g for p in st]
    if not pts:
        return (0.0, 0.0, 0.0, 0.0)
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    return (min(xs), min(ys), max(xs), max(ys))
