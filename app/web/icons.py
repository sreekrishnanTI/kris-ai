"""App icons and the web app manifest, so KRIS can be added to a phone's home screen (standard library only).

The PNG icons are drawn here (ash-black tile, white-to-grey disc, dark "K") instead of being shipped as binary
files. They are drawn once, on first request.
"""

from __future__ import annotations

import functools
import json
import math
import struct
import zlib

BACKGROUND = "#121212"

ICON_SVG = (
    "<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 64 64'>"
    "<defs><linearGradient id='g' x1='0' y1='0' x2='1' y2='1'>"
    "<stop offset='0' stop-color='#fafafa'/><stop offset='1' stop-color='#8a8a8a'/></linearGradient></defs>"
    "<rect width='64' height='64' rx='14' fill='#121212'/>"
    "<circle cx='32' cy='32' r='22' fill='url(#g)'/>"
    "<path d='M26 20v24M28 32l11-12M29.5 30.5L39 44' stroke='#151515' stroke-width='4.6' "
    "stroke-linecap='round' fill='none'/></svg>"
)


def manifest() -> bytes:
    data = {
        "name": "KRIS",
        "short_name": "KRIS",
        "description": "Your private daily assistant",
        "start_url": "/",
        "scope": "/",
        "display": "standalone",
        "background_color": BACKGROUND,
        "theme_color": BACKGROUND,
        "icons": [
            {"src": "/icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any maskable"},
            {"src": "/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any maskable"},
            {"src": "/icon.svg", "sizes": "any", "type": "image/svg+xml"},
        ],
    }
    return json.dumps(data).encode("utf-8")


def _segment_distance(px: float, py: float, ax: float, ay: float, bx: float, by: float) -> float:
    dx, dy = bx - ax, by - ay
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / (dx * dx + dy * dy)))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


# The "K" in 0..1 coordinates (same shape as the SVG above)
_STROKES = ((0.406, 0.3125, 0.406, 0.6875), (0.4375, 0.5, 0.609, 0.3125), (0.461, 0.477, 0.609, 0.6875))
_STROKE_HALF = 0.036


def _shade(u: float, v: float) -> tuple[int, int, int]:
    if math.hypot(u - 0.5, v - 0.5) > 0.344:
        return (18, 18, 18)  # the tile (full bleed, so phones can crop it to any shape)
    if any(_segment_distance(u, v, *s) <= _STROKE_HALF for s in _STROKES):
        return (21, 21, 21)
    t = max(0.0, min(1.0, (u + v - 0.156) / 1.375))  # white at top-left to grey at bottom-right
    level = round(250 - (250 - 138) * t)
    return (level, level, level)


@functools.lru_cache(maxsize=4)
def png_icon(size: int) -> bytes:
    """A square PNG icon, 2x2 supersampled for smooth edges."""
    rows = bytearray()
    offsets = (0.25, 0.75)
    for y in range(size):
        rows.append(0)  # PNG filter type: none
        for x in range(size):
            r = g = b = 0
            for oy in offsets:
                for ox in offsets:
                    cr, cg, cb = _shade((x + ox) / size, (y + oy) / size)
                    r, g, b = r + cr, g + cg, b + cb
            rows += bytes((r // 4, g // 4, b // 4))

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)

    header = struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0)  # 8-bit RGB
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(bytes(rows), 9)) \
        + chunk(b"IEND", b"")
