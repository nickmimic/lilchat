#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Draw lilchat's app icon and turn it into lilchat.icns.

No assets, no Pillow: the shapes are evaluated as signed distances and rendered
with 4x supersampling, which gives clean edges at every size. Run it after
changing the accent colour:

    .venv/bin/python make_icon.py

It writes lilchat.iconset/ (throwaway) and lilchat.icns next to this file, then
build_app.sh picks the .icns up.
"""
from __future__ import annotations

import math
import os
import shutil
import struct
import subprocess
import sys
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
ICNS = os.path.join(HERE, "lilchat.icns")
ICONSET = os.path.join(HERE, "lilchat.iconset")

ACCENT = (0x25, 0x63, 0xEB)          # the app's accent blue
ACCENT_DARK = (0x1D, 0x4E, 0xD8)     # a hint of depth along the bottom
WHITE = (0xFF, 0xFF, 0xFF)
SS = 2                                # supersampling factor


def sd_round_rect(x, y, cx, cy, hw, hh, r):
    dx = abs(x - cx) - (hw - r)
    dy = abs(y - cy) - (hh - r)
    ax, ay = max(dx, 0.0), max(dy, 0.0)
    return math.hypot(ax, ay) + min(max(dx, dy), 0.0) - r


def _in_triangle(px, py, a, b, c):
    d1 = (px - b[0]) * (a[1] - b[1]) - (a[0] - b[0]) * (py - b[1])
    d2 = (px - c[0]) * (b[1] - c[1]) - (b[0] - c[0]) * (py - c[1])
    d3 = (px - a[0]) * (c[1] - a[1]) - (c[0] - a[0]) * (py - a[1])
    neg = d1 < 0 or d2 < 0 or d3 < 0
    pos = d1 > 0 or d2 > 0 or d3 > 0
    return not (neg and pos)


def inside_bubble(x, y, cx, cy, hw, hh, r):
    """Rounded speech bubble with a small tail hanging off its lower left."""
    if sd_round_rect(x, y, cx, cy, hw, hh, r) <= 0:
        return True
    return _in_triangle(x, y,
                        (cx - hw * 0.70, cy + hh - 0.015),
                        (cx - hw * 0.10, cy + hh - 0.015),
                        (cx - hw * 0.52, cy + hh + 0.085))


def render(size: int) -> bytes:
    """RGBA bytes for one square icon at `size` pixels."""
    n = size * SS
    # geometry in a 0..1 space, so every size looks the same
    plate_hw = plate_hh = 0.44
    plate_r = 0.100
    bubble_cx, bubble_cy = 0.5, 0.505
    bubble_hw, bubble_hh = 0.255, 0.175
    bubble_r = 0.085

    rows = []
    inv = 1.0 / (SS * size)
    for py in range(n):
        row = bytearray()
        y = (py + 0.5) * inv
        for px in range(n):
            x = (px + 0.5) * inv
            # plate
            d_plate = sd_round_rect(x, y, 0.5, 0.5, plate_hw, plate_hh, plate_r)
            a_plate = min(max(0.5 - d_plate * n / SS, 0.0), 1.0)
            if a_plate <= 0:
                row.extend(b"\x00\x00\x00\x00")
                continue
            shade = (y - 0.06) / 0.88
            shade = min(max(shade, 0.0), 1.0)
            r = ACCENT[0] + (ACCENT_DARK[0] - ACCENT[0]) * shade
            g = ACCENT[1] + (ACCENT_DARK[1] - ACCENT[1]) * shade
            b = ACCENT[2] + (ACCENT_DARK[2] - ACCENT[2]) * shade
            if inside_bubble(x, y, bubble_cx, bubble_cy, bubble_hw, bubble_hh, bubble_r):
                r, g, b = WHITE
            row.extend(bytes((int(r), int(g), int(b), int(a_plate * 255))))
        rows.append(bytes(row))

    # box-downsample SS x SS -> 1
    out = bytearray()
    step = SS
    for py in range(size):
        for px in range(size):
            r = g = b = a = 0
            for dy in range(step):
                line = rows[py * step + dy]
                for dx in range(step):
                    o = (px * step + dx) * 4
                    r += line[o]
                    g += line[o + 1]
                    b += line[o + 2]
                    a += line[o + 3]
            k = step * step
            out.extend(bytes((r // k, g // k, b // k, a // k)))
    return bytes(out)


def write_png(path: str, size: int, rgba: bytes) -> None:
    def chunk(tag: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + tag + data
                + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))

    raw = bytearray()
    stride = size * 4
    for y in range(size):
        raw.append(0)                       # filter: none
        raw.extend(rgba[y * stride:(y + 1) * stride])

    png = (b"\x89PNG\r\n\x1a\n"
           + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0))
           + chunk(b"IDAT", zlib.compress(bytes(raw), 9))
           + chunk(b"IEND", b""))
    with open(path, "wb") as f:
        f.write(png)


def main() -> int:
    if shutil.which("iconutil") is None:
        print("iconutil not found (it ships with macOS)", file=sys.stderr)
        return 1

    shutil.rmtree(ICONSET, ignore_errors=True)
    os.makedirs(ICONSET, exist_ok=True)

    # (pixel size, iconset file name) — the set `iconutil` expects
    wanted = [
        (16, "icon_16x16.png"), (32, "icon_16x16@2x.png"),
        (32, "icon_32x32.png"), (64, "icon_32x32@2x.png"),
        (128, "icon_128x128.png"), (256, "icon_128x128@2x.png"),
        (256, "icon_256x256.png"), (512, "icon_256x256@2x.png"),
        (512, "icon_512x512.png"), (1024, "icon_512x512@2x.png"),
    ]
    cache: dict[int, bytes] = {}
    for size, name in wanted:
        if size not in cache:
            cache[size] = render(size)
        write_png(os.path.join(ICONSET, name), size, cache[size])

    subprocess.run(["iconutil", "-c", "icns", ICONSET, "-o", ICNS], check=True)
    size_kb = os.path.getsize(ICNS) / 1024
    print(f"wrote {ICNS} ({size_kb:.0f} KB) from {len(wanted)} renders")
    shutil.rmtree(ICONSET, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
