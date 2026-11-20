r"""Draw the WhereIsMyGB app icon and write it as a multi-size ``.ico`` (ADR-0012).

Usage::

    python packaging/make_icon.py                       # (re)write the committed icon
    python packaging/make_icon.py --check               # exit 1 if the committed icon is stale
    python packaging/make_icon.py --preview build/icon-preview   # PNGs to look at

The icon is the "fleeing ghost": a white ghost with a wavy hem and two dark eyes on a
blue rounded tile, with light-blue speed lines on its left as if it is flying away (where
did my GB go?). The shapes come from :mod:`whereismygb.gui.mark`, the same code that paints
the mark in the window's nav rail, and are drawn here with ``QPainter`` / ``QPainterPath``
(antialiased, raster engine, no QtSvg) into ``QImage`` frames. Small frames use the
mark's pixel layouts (two speed lines, edges on whole pixels, eyes of at least 2 px).

Frames: 16, 20, 24, 32, 40, 48, 64 and 128 px as 32-bit BGRA DIBs (with an AND mask,
which every Windows component reads), 256 px as PNG (the usual Vista+ layout).

The output, ``src/whereismygb/gui/whereismygb.ico``, is committed. It is used for
``WhereIsMyGB-App.exe`` (PyInstaller ``icon=``), the installer (``SetupIconFile``; the
uninstall entry shows the exe's icon) and the window icon (``whereismygb.gui.app.app_icon``,
which also ships it in the wheel). ``--check`` compares decoded pixels, not bytes (the PNG
frame's zlib stream depends on the zlib build), and allows a difference of
:data:`CHECK_TOLERANCE` per channel: Qt's raster blending may round differently on other
CPUs. On one machine and Qt build the drawing is byte for byte the same every time.
"""

from __future__ import annotations

import argparse
import struct
import sys
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ICON_PATH = ROOT / "src" / "whereismygb" / "gui" / "whereismygb.ico"
SIZES = (16, 20, 24, 32, 40, 48, 64, 128, 256)
PNG_MIN_SIZE = 256
"""Frames of at least this size are stored as PNG, smaller ones as DIB."""
CHECK_TOLERANCE = 3
"""Largest per-channel difference ``--check`` accepts between the file and a fresh drawing."""
PREVIEW_ZOOM = 16
"""``--preview`` also writes each small frame enlarged this much (nearest neighbour)."""


def _src_on_path() -> None:
    src = str(ROOT / "src")
    if src not in sys.path:  # a plain checkout without ``uv sync``
        sys.path.insert(0, src)


def render(size: int) -> bytes:
    """``size`` x ``size`` straight-alpha RGBA pixels, rows top to bottom."""
    _src_on_path()
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QImage, QPainter

    from whereismygb.gui.mark import paint_mark

    image = QImage(size, size, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    paint_mark(painter, 0, 0, size)
    painter.end()
    rgba = image.convertToFormat(QImage.Format.Format_RGBA8888)
    stride = rgba.bytesPerLine()
    bits = bytes(rgba.constBits())
    return b"".join(bits[row * stride : row * stride + size * 4] for row in range(size))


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


def max_difference(a: dict[int, tuple[str, bytes]], b: dict[int, tuple[str, bytes]]) -> int:
    """The largest per-channel pixel difference between two decoded icons (``-1``: their
    frame sizes or formats differ)."""
    if {s: f for s, (f, _) in a.items()} != {s: f for s, (f, _) in b.items()}:
        return -1
    return max(max(abs(x - y) for x, y in zip(a[s][1], b[s][1], strict=True)) for s in a)


def write_preview(folder: Path, sizes: tuple[int, ...] = SIZES) -> list[Path]:
    """Every frame as ``ghost-<size>.png``, and frames up to 48 px also enlarged
    :data:`PREVIEW_ZOOM` times (``ghost-<size>-x16.png``, nearest neighbour)."""
    folder.mkdir(parents=True, exist_ok=True)
    written = []
    for size in sizes:
        rgba = render(size)
        path = folder / f"ghost-{size}.png"
        path.write_bytes(_png(size, rgba))
        written.append(path)
        if size <= 48:
            zoom = PREVIEW_ZOOM
            stride = size * 4
            rows = []
            for row in range(size):
                line = rgba[row * stride : (row + 1) * stride]
                wide = b"".join(line[i : i + 4] * zoom for i in range(0, stride, 4))
                rows += [wide] * zoom
            big = folder / f"ghost-{size}-x{zoom}.png"
            big.write_bytes(_png(size * zoom, b"".join(rows)))
            written.append(big)
    return written


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, default=ICON_PATH)
    parser.add_argument("--check", action="store_true", help="compare, do not write")
    parser.add_argument("--preview", type=Path, metavar="DIR", help="also write PNG previews")
    args = parser.parse_args(argv)
    if args.preview is not None:
        for path in write_preview(args.preview):
            print(f"preview {path}")
    if args.check:
        current = read_ico(args.out.read_bytes())
        fresh = read_ico(build_ico())
        diff = max_difference(current, fresh)
        if diff < 0 or diff > CHECK_TOLERANCE:
            print(f"FAIL: {args.out} is stale; run packaging/make_icon.py", file=sys.stderr)
            return 1
        print(f"OK: {args.out} matches the drawing ({len(fresh)} frames, max difference {diff})")
        return 0
    data = build_ico()
    args.out.write_bytes(data)
    print(f"wrote {args.out} ({len(data):,} bytes, sizes {', '.join(map(str, SIZES))})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
