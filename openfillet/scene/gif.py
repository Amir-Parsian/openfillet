"""Animated GIF encoder and frame sheets for rendered images (standard library only).

Frames are packed RGB rows, as :func:`openfillet.scene.raster.render` returns them. All frames share one
palette of at most 256 colours: the exact colours when there are few enough (flat-shaded renders on a
white background usually are), otherwise the most frequent colours (5 bits per channel) with every
pixel mapped to the nearest of them.
"""

from __future__ import annotations

import struct
from typing import Dict, List, Sequence, Tuple

RGB = Tuple[int, int, int]


def _colors(frame: bytes) -> Dict[RGB, int]:
    counts: Dict[RGB, int] = {}
    view = memoryview(frame)
    for i in range(0, len(view), 3):
        c = (view[i], view[i + 1], view[i + 2])
        counts[c] = counts.get(c, 0) + 1
    return counts


def palette_for(frames: Sequence[bytes], size: int = 256) -> Tuple[List[RGB], Dict[RGB, int]]:
    """(palette, colour -> palette index) for all pixels of ``frames``."""
    counts: Dict[RGB, int] = {}
    for f in frames:
        for c, n in _colors(f).items():
            counts[c] = counts.get(c, 0) + n
    if len(counts) <= size:
        palette = sorted(counts)
        return palette, {c: i for i, c in enumerate(palette)}
    buckets: Dict[RGB, List[int]] = {}
    for (r, g, b), n in counts.items():
        key = (r >> 3, g >> 3, b >> 3)
        acc = buckets.setdefault(key, [0, 0, 0, 0])
        acc[0] += r * n
        acc[1] += g * n
        acc[2] += b * n
        acc[3] += n
    popular = sorted(buckets.values(), key=lambda a: -a[3])[:size]
    palette = [(int(a[0] / a[3] + 0.5), int(a[1] / a[3] + 0.5), int(a[2] / a[3] + 0.5)) for a in popular]
    index: Dict[RGB, int] = {}
    for c in counts:
        best, best_d = 0, None
        for i, p in enumerate(palette):
            d = (c[0] - p[0]) ** 2 + (c[1] - p[1]) ** 2 + (c[2] - p[2]) ** 2
            if best_d is None or d < best_d:
                best, best_d = i, d
                if d == 0:
                    break
        index[c] = best
    return palette, index


def _indices(frame: bytes, index: Dict[RGB, int]) -> bytes:
    view = memoryview(frame)
    return bytes(index[(view[i], view[i + 1], view[i + 2])] for i in range(0, len(view), 3))


def lzw_encode(data: bytes, min_code_size: int = 8) -> bytes:
    """GIF's variable-length LZW compression of palette indices (codes packed least significant bit first)."""
    clear = 1 << min_code_size
    end = clear + 1
    out = bytearray()
    acc = 0
    nbits = 0
    code_size = min_code_size + 1

    def emit(code: int) -> None:
        nonlocal acc, nbits
        acc |= code << nbits
        nbits += code_size
        while nbits >= 8:
            out.append(acc & 0xFF)
            acc >>= 8
            nbits -= 8

    table: Dict[Tuple[int, int], int] = {}
    next_code = end + 1
    emit(clear)
    if not data:
        emit(end)
        if nbits:
            out.append(acc & 0xFF)
        return bytes(out)
    prefix = data[0]
    for k in data[1:]:
        key = (prefix, k)
        code = table.get(key)
        if code is not None:
            prefix = code
            continue
        emit(prefix)
        if next_code < 4096:
            table[key] = next_code
            next_code += 1
            if next_code > (1 << code_size) and code_size < 12:
                code_size += 1
        else:  # the table is full: start again
            emit(clear)
            table = {}
            next_code = end + 1
            code_size = min_code_size + 1
        prefix = k
    emit(prefix)
    emit(end)
    if nbits:
        out.append(acc & 0xFF)
    return bytes(out)


def _sub_blocks(data: bytes) -> bytes:
    parts = [bytes((len(data[i:i + 255]),)) + data[i:i + 255] for i in range(0, len(data), 255)]
    return b"".join(parts) + b"\x00"


def encode_gif(frames: Sequence[bytes], width: int, height: int, delay_ms: int = 300, loop: bool = True) -> bytes:
    """An animated GIF of ``frames`` (packed RGB rows, all ``width`` x ``height``), ``delay_ms`` per frame."""
    if not frames:
        raise ValueError("no frames")
    for f in frames:
        if len(f) != width * height * 3:
            raise ValueError("expected %d bytes per frame, got %d" % (width * height * 3, len(f)))
    palette, index = palette_for(frames)
    palette = list(palette) + [(0, 0, 0)] * (256 - len(palette))
    out = bytearray(b"GIF89a")
    out += struct.pack("<HHBBB", width, height, 0xF7, 0, 0)  # global colour table of 256 entries
    out += b"".join(bytes(c) for c in palette)
    if loop and len(frames) > 1:
        out += b"\x21\xFF\x0BNETSCAPE2.0\x03\x01\x00\x00\x00"
    delay = max(2, int(round(delay_ms / 10.0)))
    for f in frames:
        out += b"\x21\xF9\x04\x04" + struct.pack("<H", delay) + b"\x00\x00"  # graphic control: keep the frame
        out += b"\x2C" + struct.pack("<HHHHB", 0, 0, width, height, 0)
        out += b"\x08" + _sub_blocks(lzw_encode(_indices(f, index), 8))
    out += b"\x3B"
    return bytes(out)


def frame_sheet(frames: Sequence[bytes], width: int, height: int, columns: int = 3, gap: int = 4,
                background: RGB = (255, 255, 255), border: RGB = (150, 156, 166)) -> Tuple[bytes, int, int]:
    """The frames side by side in rows of ``columns`` (left to right, top to bottom), each with a thin
    border. Returns (RGB rows, sheet width, sheet height)."""
    if not frames:
        raise ValueError("no frames")
    cols = max(1, min(columns, len(frames)))
    rows = (len(frames) + cols - 1) // cols
    W = cols * width + (cols + 1) * gap
    H = rows * height + (rows + 1) * gap
    bg = bytes(background) * W
    sheet = [bytearray(bg) for _ in range(H)]
    edge = bytes(border)
    stride = width * 3
    for n, f in enumerate(frames):
        x0 = gap + (n % cols) * (width + gap)
        y0 = gap + (n // cols) * (height + gap)
        for y in range(height):
            row = sheet[y0 + y]
            row[x0 * 3:(x0 + width) * 3] = f[y * stride:(y + 1) * stride]
        for x in range(x0 - 1, x0 + width + 1):  # border just outside the frame
            for y in (y0 - 1, y0 + height):
                if 0 <= y < H and 0 <= x < W:
                    sheet[y][x * 3:x * 3 + 3] = edge
        for y in range(y0 - 1, y0 + height + 1):
            for x in (x0 - 1, x0 + width):
                if 0 <= y < H and 0 <= x < W:
                    sheet[y][x * 3:x * 3 + 3] = edge
    return b"".join(bytes(r) for r in sheet), W, H
