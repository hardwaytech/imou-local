#!/usr/bin/env python3
"""Draws the integration's icon, after the look of Imou's own app icon: an orange tile with the
white smiling mark (two eyes over a wide smile) and a white wave along the bottom. Where Imou's
icon has its name on the wave, this one has a small house: the cameras are used at home, with
no cloud. Home Assistant (2026.3 or newer) shows brand/icon.png and brand/icon@2x.png of a
custom integration on Settings > Devices & services.

    python3 draw.py            writes icon.png (256 px) and icon@2x.png (512 px) next to it
    python3 draw.py 48 x.png   one size, to another file (to see how it reads when small)

Nothing of Imou's artwork is copied: every shape here is drawn from the numbers below.
Standard library only: shapes are tested point by point, 16 points per pixel.
"""

import math
import os
import struct
import sys
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
WHITE = (255, 255, 255)
ORANGE = (247, 147, 30)            # the tile
DEEP = (250, 122, 16)              # a darker round patch, top right
WARM = (251, 170, 28)              # a lighter one, bottom left
HOUSE = (243, 134, 8)
SAMPLES = 4                        # per pixel, each way

EYE_INNER, EYE_OUTER = 0.100, 0.185      # how far the eyes and the smile's arms are from the middle
EYES = (0.250, 0.380)                    # top and bottom of the eyes
SMILE = 0.450                            # the height of the smile's centre
ARMS = 0.415                             # where the smile's arms start, above its centre


def box(x, y, left, top, right, bottom, radius=0.0):
    """Whether (x, y) is in the rectangle with rounded corners."""
    cx, cy = (left + right) / 2, (top + bottom) / 2
    dx = abs(x - cx) - ((right - left) / 2 - radius)
    dy = abs(y - cy) - ((bottom - top) / 2 - radius)
    return math.hypot(max(dx, 0.0), max(dy, 0.0)) + min(max(dx, dy), 0.0) <= radius


def mix(below, above, share):
    return tuple(round(a + (b - a) * share) for a, b in zip(below, above, strict=True))


def wave(x, height, swing, shift):
    """The top edge of a wave at x: highest near the middle, lower towards the sides."""
    return height - swing * math.sin(math.pi * x + shift)


def colour(x, y):
    """The colour at a point of the unit square, or None outside the tile. Later shapes
    cover earlier ones."""
    if not box(x, y, 0, 0, 1, 1, 0.22):
        return None
    paint = ORANGE
    if math.hypot(x - 0.80, y - 0.18) <= 0.46:
        paint = DEEP
    if math.hypot(x - 0.30, y - 0.80) <= 0.30:
        paint = WARM
    # the mark: two eyes, and a smile as wide as the eyes are apart
    side = abs(x - 0.5)
    if EYE_INNER <= side <= EYE_OUTER and box(side, y, EYE_INNER, EYES[0], EYE_OUTER, EYES[1], 0.014):
        paint = WHITE
    if EYE_INNER <= side <= EYE_OUTER and ARMS <= y <= SMILE:
        paint = WHITE
    if y >= SMILE and EYE_INNER <= math.hypot(x - 0.5, y - SMILE) <= EYE_OUTER:
        paint = WHITE
    # the wave along the bottom: a faint one behind, a white one in front
    if y >= wave(x, 0.745, 0.040, 0.45):
        paint = mix(paint, WHITE, 0.45)
    if y >= wave(x, 0.775, 0.040, -0.10):
        paint = WHITE
        # the house on it: a roof, walls and a door
        roof = 0.800 + (0.865 - 0.800) * abs(x - 0.5) / 0.105
        if roof <= y <= 0.865 or box(x, y, 0.425, 0.860, 0.575, 0.935, 0.008):
            paint = HOUSE
        if box(x, y, 0.478, 0.885, 0.522, 0.94, 0.006):
            paint = WHITE
    return paint


def draw(size):
    """The picture as rows of RGBA bytes."""
    rows = []
    step = 1 / (size * SAMPLES)
    for py in range(size):
        row = bytearray()
        for px in range(size):
            r = g = b = hits = 0
            for sy in range(SAMPLES):
                y = (py * SAMPLES + sy + 0.5) * step
                for sx in range(SAMPLES):
                    paint = colour((px * SAMPLES + sx + 0.5) * step, y)
                    if paint:
                        r, g, b, hits = r + paint[0], g + paint[1], b + paint[2], hits + 1
            if hits:
                row += bytes((round(r / hits), round(g / hits), round(b / hits),
                              round(255 * hits / SAMPLES ** 2)))
            else:
                row += b"\0\0\0\0"
        rows.append(bytes(row))
    return rows


def png(rows):
    size = len(rows)

    def chunk(kind, data):
        return (struct.pack(">I", len(data)) + kind + data
                + struct.pack(">I", zlib.crc32(kind + data)))

    raw = b"".join(b"\0" + row for row in rows)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


def main(argv):
    wanted = [(int(argv[0]), argv[1])] if len(argv) == 2 else [
        (256, os.path.join(HERE, "icon.png")), (512, os.path.join(HERE, "icon@2x.png"))]
    for size, path in wanted:
        with open(path, "wb") as f:
            f.write(png(draw(size)))
        print(f"{path}: {size} x {size}")


if __name__ == "__main__":
    main(sys.argv[1:])
