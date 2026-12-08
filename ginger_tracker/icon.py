"""Pure-Python analytical SDF generator for assets/ginger_tracker.ico.

Renders a smooth, anti-aliased Windows 11 chronometer app icon with rounded
arc caps and soft squircle borders matching the Enterprise Design System
(#191919 tile, #2E2E2E rim, #3B82F6 progress arc, #F3F3F3 precision hand).
Uses only the Python standard library (math, struct, zlib).
"""

from __future__ import annotations

import math
import struct
import zlib
from pathlib import Path

DEFAULT_SIZES = (16, 32, 48, 64, 256)


def _png_chunk(tag: bytes, payload: bytes) -> bytes:
    crc = zlib.crc32(tag + payload) & 0xFFFFFFFF
    return struct.pack(">I", len(payload)) + tag + payload + struct.pack(">I", crc)


def _smoothstep_cov(sdf: float, aa: float) -> float:
    half = 0.55 * aa
    if sdf >= half:
        return 0.0
    if sdf <= -half:
        return 1.0
    t = (half - sdf) / (2.0 * half)
    return t * t * (3.0 - 2.0 * t)


def _sd_segment(px: float, py: float, ax: float, ay: float, bx: float, by: float) -> float:
    pax, pay = px - ax, py - ay
    bax, bay = bx - ax, by - ay
    h = max(0.0, min(1.0, (pax * bax + pay * bay) / (bax * bax + bay * bay)))
    return math.hypot(pax - bax * h, pay - bay * h)


def _render_icon_png(size: int) -> bytes:
    """Render smooth analytical-SDF RGBA PNG at ``size x size``."""
    aa = 1.0 / size
    half = 0.455
    corner_r = 0.215
    ring_r = 0.275
    ring_w = max(0.042, 0.85 / size)
    hand_w = max(0.030, 0.72 / size)
    pivot_r = max(0.052, 0.95 / size)

    # Arc from 12 o'clock (-90 deg) clockwise 255 deg to 165 deg
    start_rad = math.radians(-90.0)
    end_rad = math.radians(165.0)
    cap1 = (ring_r * math.cos(start_rad), ring_r * math.sin(start_rad))
    cap2 = (ring_r * math.cos(end_rad), ring_r * math.sin(end_rad))

    rows = bytearray()
    for y in range(size):
        rows.append(0)
        ny = ((y + 0.5) / size) - 0.5
        for x in range(size):
            nx = ((x + 0.5) / size) - 0.5
            qx = abs(nx) - (half - corner_r)
            qy = abs(ny) - (half - corner_r)
            sdf_tile = math.hypot(max(qx, 0.0), max(qy, 0.0)) + min(max(qx, qy), 0.0) - corner_r
            alpha = _smoothstep_cov(sdf_tile, aa)
            if alpha <= 0.0:
                rows.extend((0, 0, 0, 0))
                continue

            # Tile fill (#191919) blended smoothly inside 1 px rim (#2E2E2E)
            rim_t = _smoothstep_cov(sdf_tile + max(0.026, 1.05 / size), aa)
            r = 46.0 * (1.0 - rim_t) + 25.0 * rim_t
            g = 46.0 * (1.0 - rim_t) + 25.0 * rim_t
            b = 46.0 * (1.0 - rim_t) + 25.0 * rim_t

            dist = math.hypot(nx, ny)
            # Subtle background dial track (#2A2A2A)
            cov_track = _smoothstep_cov(abs(dist - ring_r) - ring_w, aa)
            if cov_track > 0.0:
                r = r * (1.0 - cov_track) + 42.0 * cov_track
                g = g * (1.0 - cov_track) + 42.0 * cov_track
                b = b * (1.0 - cov_track) + 42.0 * cov_track

            # Active 255-degree progress arc with rounded end-caps (#3B82F6)
            ang = (math.degrees(math.atan2(ny, nx)) + 360.0) % 360.0
            rel = (ang - 270.0) % 360.0
            if rel <= 255.0:
                d_arc = abs(dist - ring_r) - ring_w
            else:
                d_arc = min(
                    math.hypot(nx - cap1[0], ny - cap1[1]),
                    math.hypot(nx - cap2[0], ny - cap2[1]),
                ) - ring_w
            cov_arc = _smoothstep_cov(d_arc, aa)
            if cov_arc > 0.0:
                r = r * (1.0 - cov_arc) + 59.0 * cov_arc
                g = g * (1.0 - cov_arc) + 130.0 * cov_arc
                b = b * (1.0 - cov_arc) + 246.0 * cov_arc

            # Smooth rounded-cap chronometer hand + center pivot (#F3F3F3)
            d_hand = min(
                _sd_segment(nx, ny, 0.0, 0.0, 0.145, -0.105) - hand_w,
                dist - pivot_r,
            )
            cov_hand = _smoothstep_cov(d_hand, aa)
            if cov_hand > 0.0:
                r = r * (1.0 - cov_hand) + 243.0 * cov_hand
                g = g * (1.0 - cov_hand) + 243.0 * cov_hand
                b = b * (1.0 - cov_hand) + 243.0 * cov_hand

            rows.extend((
                int(round(r)),
                int(round(g)),
                int(round(b)),
                int(round(alpha * 255.0)),
            ))

    ihdr = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
    idat = zlib.compress(bytes(rows), level=9)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", idat)
        + _png_chunk(b"IEND", b"")
    )


def build_ico_bytes(sizes: tuple[int, ...] = DEFAULT_SIZES) -> bytes:
    frames = [(s, _render_icon_png(s)) for s in sizes]
    header = struct.pack("<HHH", 0, 1, len(frames))
    offset = 6 + 16 * len(frames)
    entries = bytearray()
    payloads = bytearray()
    for s, png in frames:
        dim = 0 if s >= 256 else s
        entries.extend(struct.pack("<BBBBHHII", dim, dim, 0, 0, 1, 32, len(png), offset))
        payloads.extend(png)
        offset += len(png)
    return header + bytes(entries) + bytes(payloads)


def ensure_icon(dest: Path | str | None = None) -> Path:
    root = Path(__file__).resolve().parent.parent
    target = Path(dest) if dest is not None else (root / "assets" / "ginger_tracker.ico")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(build_ico_bytes())
    return target


if __name__ == "__main__":
    out = ensure_icon()
    print(f"Generated {out} ({out.stat().st_size} bytes)")
