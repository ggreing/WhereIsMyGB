r"""Draw the Storage Advisor app icon and write it as a multi-size ``.ico`` (ADR-0010).

Usage::

    python packaging/icon/make_icon.py            # (re)write the committed icon
    python packaging/icon/make_icon.py --check    # exit 1 if the committed icon is stale

The icon is a rounded blue tile with a white disk platter and a green check badge: "your
disk, checked". It is drawn here in pure Python (signed distance functions with one-pixel
anti-aliasing, no Qt, no Pillow), so the pixels are the same on every machine and Python
version. Frames: 16, 20, 24, 32, 40, 48, 64 and 128 px as 32-bit BGRA DIBs (with an AND
mask, which every Windows component reads), 256 px as PNG (the usual Vista+ layout).

The output, ``src/storage_advisor/gui/storage-advisor.ico``, is committed. It is used for
``StorageAdvisor.exe`` (PyInstaller ``icon=``), the installer (``SetupIconFile``) and the
window icon (``storage_advisor.gui.app.app_icon``, which also ships it in the wheel).
``--check`` compares decoded pixels, not bytes, because the PNG frame's zlib stream
depends on the zlib build.
"""

from __future__ import annotations

import argparse
import math
import struct
import sys
import zlib
from collections.abc import Callable
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ICON_PATH = ROOT / "src" / "storage_advisor" / "gui" / "storage-advisor.ico"
SIZES = (16, 20, 24, 32, 40, 48, 64, 128, 256)
PNG_MIN_SIZE = 256
"""Frames of at least this size are stored as PNG, smaller ones as DIB."""

RGB = tuple[float, float, float]
Sdf = Callable[[float, float], float]

TILE_TOP: RGB = (0x3B / 255, 0x8C / 255, 0xFF / 255)
TILE_BOTTOM: RGB = (0x15 / 255, 0x57 / 255, 0xC8 / 255)
WHITE: RGB = (1.0, 1.0, 1.0)
GREEN: RGB = (0x2E / 255, 0xA0 / 255, 0x43 / 255)

# Geometry in unit coordinates (0..1, y down).
TILE_MARGIN = 0.04
TILE_RADIUS = 0.2
DISK_C, DISK_R = (0.45, 0.45), 0.31
HUB_R = 0.075
BADGE_C, BADGE_R = (0.715, 0.715), 0.2
BADGE_GAP = 0.05
CHECK = ((0.62, 0.715), (0.69, 0.785), (0.81, 0.655))
CHECK_HALF_WIDTH = 0.032


def _length(x: float, y: float) -> float:
    # sqrt of a sum (correctly rounded everywhere), not math.hypot (its rounding changed
    # between CPython versions): the pixels must not depend on the interpreter.
    return math.sqrt(x * x + y * y)


def _circle(cx: float, cy: float, r: float) -> Sdf:
    return lambda x, y: _length(x - cx, y - cy) - r


def _rounded_box(x0: float, y0: float, x1: float, y1: float, r: float) -> Sdf:
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    hx, hy = (x1 - x0) / 2 - r, (y1 - y0) / 2 - r

    def sdf(x: float, y: float) -> float:
        qx, qy = abs(x - cx) - hx, abs(y - cy) - hy
        outside = _length(max(qx, 0.0), max(qy, 0.0))
        return outside + min(max(qx, qy), 0.0) - r

    return sdf


def _segment(a: tuple[float, float], b: tuple[float, float], half_width: float) -> Sdf:
    ax, ay = a
    bx, by = b
    dx, dy = bx - ax, by - ay
    dd = dx * dx + dy * dy

    def sdf(x: float, y: float) -> float:
        px, py = x - ax, y - ay
        t = min(max((px * dx + py * dy) / dd, 0.0), 1.0)
        return _length(px - dx * t, py - dy * t) - half_width

    return sdf


def _layers() -> list[tuple[Sdf, Callable[[float], RGB]]]:
    """``(shape, colour at y)`` from back to front."""
    m = TILE_MARGIN
    tile = _rounded_box(m, m, 1 - m, 1 - m, TILE_RADIUS)
    disk = _circle(*DISK_C, DISK_R)
    hub = _circle(*DISK_C, HUB_R)
    badge_cut = _circle(*BADGE_C, BADGE_R + BADGE_GAP)
    badge = _circle(*BADGE_C, BADGE_R)
    strokes = [_segment(CHECK[0], CHECK[1], CHECK_HALF_WIDTH)]
    strokes.append(_segment(CHECK[1], CHECK[2], CHECK_HALF_WIDTH))

    def platter(x: float, y: float) -> float:
        # the disk minus its hub and minus a ring around the badge (the tile shows through)
        return max(disk(x, y), -hub(x, y), -badge_cut(x, y))

    def check(x: float, y: float) -> float:
        return min(s(x, y) for s in strokes)

    def gradient(y: float) -> RGB:
        t = min(max((y - m) / (1 - 2 * m), 0.0), 1.0)
        return (
            TILE_TOP[0] + (TILE_BOTTOM[0] - TILE_TOP[0]) * t,
            TILE_TOP[1] + (TILE_BOTTOM[1] - TILE_TOP[1]) * t,
            TILE_TOP[2] + (TILE_BOTTOM[2] - TILE_TOP[2]) * t,
        )

    return [
        (tile, gradient),
        (platter, lambda _y: WHITE),
        (badge, lambda _y: GREEN),
        (check, lambda _y: WHITE),
    ]


def render(size: int) -> bytes:
    """``size`` x ``size`` straight-alpha RGBA pixels, rows top to bottom."""
    layers = _layers()
    out = bytearray()
    for py in range(size):
        y = (py + 0.5) / size
        for px in range(size):
            x = (px + 0.5) / size
            r = g = b = a = 0.0  # premultiplied accumulator
            for sdf, colour in layers:
                cover = min(max(0.5 - sdf(x, y) * size, 0.0), 1.0)
                if cover <= 0.0:
                    continue
                cr, cg, cb = colour(y)
                keep = 1.0 - cover
                r = cr * cover + r * keep
                g = cg * cover + g * keep
                b = cb * cover + b * keep
                a = cover + a * keep
            if a > 0.0:
                out += bytes(
                    (
                        round(r / a * 255),
                        round(g / a * 255),
                        round(b / a * 255),
                        round(a * 255),
                    )
                )
            else:
                out += b"\0\0\0\0"
    return bytes(out)


# --- ICO / PNG / DIB encoding -----------------------------------------------------------------


def _png(size: int, rgba: bytes) -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    stride = size * 4
    raw = b"".join(b"\0" + rgba[i * stride : (i + 1) * stride] for i in range(size))
    ihdr = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(raw, 9))
        + chunk(b"IEND", b"")
    )


def _dib(size: int, rgba: bytes) -> bytes:
    header = struct.pack("<IiiHHIIiiII", 40, size, size * 2, 1, 32, 0, 0, 0, 0, 0, 0)
    stride = size * 4
    xor = bytearray()
    mask = bytearray()
    mask_stride = (size + 31) // 32 * 4
    for row in range(size - 1, -1, -1):  # bottom-up
        line = rgba[row * stride : (row + 1) * stride]
        bits = bytearray(mask_stride)
        for col in range(size):
            r, g, b, a = line[col * 4 : col * 4 + 4]
            xor += bytes((b, g, r, a))
            if a == 0:
                bits[col // 8] |= 0x80 >> (col % 8)
        mask += bits
    return header + bytes(xor) + bytes(mask)


def build_ico(sizes: tuple[int, ...] = SIZES) -> bytes:
    """The complete ``.ico`` file for ``sizes``."""
    images = [(s, _png(s, render(s)) if s >= PNG_MIN_SIZE else _dib(s, render(s))) for s in sizes]
    head = struct.pack("<HHH", 0, 1, len(images))
    offset = 6 + 16 * len(images)
    directory = b""
    for s, data in images:
        dim = 0 if s >= 256 else s
        directory += struct.pack("<BBBBHHII", dim, dim, 0, 0, 1, 32, len(data), offset)
        offset += len(data)
    return head + directory + b"".join(data for _, data in images)


# --- reading (tests and --check) --------------------------------------------------------------


def _read_png(data: bytes) -> tuple[int, bytes]:
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("not a PNG")
    pos, idat, size = 8, b"", 0
    while pos < len(data):
        (length,) = struct.unpack(">I", data[pos : pos + 4])
        kind = data[pos + 4 : pos + 8]
        body = data[pos + 8 : pos + 8 + length]
        if kind == b"IHDR":
            w, h, depth, colour = struct.unpack(">IIBB", body[:10])
            if (w, depth, colour) != (h, 8, 6):
                raise ValueError("unexpected PNG format")
            size = w
        elif kind == b"IDAT":
            idat += body
        pos += 12 + length
    raw = zlib.decompress(idat)
    stride = size * 4
    rows = []
    for i in range(size):
        line = raw[i * (stride + 1) : (i + 1) * (stride + 1)]
        if line[0] != 0:
            raise ValueError("only PNG filter type 0 is expected")
        rows.append(line[1:])
    return size, b"".join(rows)


def _read_dib(data: bytes) -> tuple[int, bytes]:
    hsize, w, h2, _planes, bpp = struct.unpack("<IiiHH", data[:16])
    if hsize != 40 or bpp != 32 or h2 != 2 * w:
        raise ValueError("unexpected DIB format")
    stride = w * 4
    pixels = data[40 : 40 + stride * w]
    rows = []
    for row in range(w - 1, -1, -1):
        line = pixels[row * stride : (row + 1) * stride]
        out = bytearray()
        for col in range(w):
            b, g, r, a = line[col * 4 : col * 4 + 4]
            out += bytes((r, g, b, a))
        rows.append(bytes(out))
    return w, b"".join(rows)


def read_ico(data: bytes) -> dict[int, tuple[str, bytes]]:
    """``size -> ("png" | "dib", RGBA pixels)`` of every frame of an ``.ico`` file."""
    reserved, kind, count = struct.unpack("<HHH", data[:6])
    if reserved != 0 or kind != 1 or count == 0:
        raise ValueError("not an icon file")
    frames: dict[int, tuple[str, bytes]] = {}
    for i in range(count):
        w, h, _c, _r, _planes, _bpp, length, offset = struct.unpack(
            "<BBBBHHII", data[6 + 16 * i : 22 + 16 * i]
        )
        blob = data[offset : offset + length]
        fmt = "png" if blob[:4] == b"\x89PNG" else "dib"
        size, rgba = _read_png(blob) if fmt == "png" else _read_dib(blob)
        if size != (w or 256) or w != h:
            raise ValueError(f"frame {i}: directory says {w}x{h}, image is {size}")
        frames[size] = (fmt, rgba)
    return frames


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, default=ICON_PATH)
    parser.add_argument("--check", action="store_true", help="compare, do not write")
    args = parser.parse_args(argv)
    if args.check:
        current = read_ico(args.out.read_bytes())
        fresh = read_ico(build_ico())
        if current != fresh:
            print(f"FAIL: {args.out} is stale; run packaging/icon/make_icon.py", file=sys.stderr)
            return 1
        print(f"OK: {args.out} matches the drawing ({len(fresh)} frames)")
        return 0
    data = build_ico()
    args.out.write_bytes(data)
    print(f"wrote {args.out} ({len(data):,} bytes, sizes {', '.join(map(str, SIZES))})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
