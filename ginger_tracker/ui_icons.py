"""High-DPI anti-aliased vector UI icon renderer for Tkinter.

Why this exists
---------------
Win32 GDI ``tk.Canvas`` primitives (``create_oval``, ``create_line``,
``create_polygon``) have zero anti-aliasing and render with jagged 1-bit pixel
stair-stepping, while raw Unicode symbols (``↺``, ``❚❚``, ``▶``) fall back to
uneven symbol fonts.

This module renders clean, human-friendly vector icons via analytical Signed
Distance Fields (SDF) with Hermite ``smoothstep`` edge coverage and rounded
stroke caps/joins, composited directly onto the active Dark or Light surface
color as cached 24-bit PNG ``tk.PhotoImage`` objects scaled to live monitor DPI.
"""

from __future__ import annotations

import math
import struct
import tkinter as tk
import zlib
from typing import Callable

SDF_Fn = Callable[[float, float], float]


def _parse_hex(hex_color: str) -> tuple[float, float, float]:
    h = hex_color.lstrip("#")
    return float(int(h[0:2], 16)), float(int(h[2:4], 16)), float(int(h[4:6], 16))


def _png_chunk(tag: bytes, payload: bytes) -> bytes:
    crc = zlib.crc32(tag + payload) & 0xFFFFFFFF
    return struct.pack(">I", len(payload)) + tag + payload + struct.pack(">I", crc)


def _encode_rgb_png(width: int, height: int, raw_rows: bytes) -> bytes:
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)  # color_type=2 (RGB)
    idat = zlib.compress(raw_rows, level=6)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", idat)
        + _png_chunk(b"IEND", b"")
    )


def _smooth_coverage(sdf: float, aa_width: float) -> float:
    """Analytical pixel coverage (0..1) from signed distance ``sdf``."""
    half = 0.55 * aa_width
    if sdf >= half:
        return 0.0
    if sdf <= -half:
        return 1.0
    t = (half - sdf) / (2.0 * half)
    return t * t * (3.0 - 2.0 * t)


# ----------------------------------------------------------------------
# Vector Signed Distance Field (SDF) primitives in normalized [0..1] space
# ----------------------------------------------------------------------
def _sd_segment(px: float, py: float, ax: float, ay: float, bx: float, by: float) -> float:
    pax, pay = px - ax, py - ay
    bax, bay = bx - ax, by - ay
    denom = bax * bax + bay * bay
    h = 0.0 if denom <= 1e-9 else max(0.0, min(1.0, (pax * bax + pay * bay) / denom))
    return math.hypot(pax - bax * h, pay - bay * h)


def _sd_polyline(px: float, py: float, pts: tuple[tuple[float, float], ...], radius: float) -> float:
    d = 1e9
    for i in range(len(pts) - 1):
        ax, ay = pts[i]
        bx, by = pts[i + 1]
        seg_d = _sd_segment(px, py, ax, ay, bx, by)
        if seg_d < d:
            d = seg_d
    return d - radius


def _sd_rounded_box(
    px: float, py: float, cx: float, cy: float, hx: float, hy: float, r: float
) -> float:
    qx = abs(px - cx) - (hx - r)
    qy = abs(py - cy) - (hy - r)
    return math.hypot(max(qx, 0.0), max(qy, 0.0)) + min(max(qx, qy), 0.0) - r


def _sd_arc(
    px: float,
    py: float,
    cx: float,
    cy: float,
    radius: float,
    start_deg: float,
    end_deg: float,
    thickness_r: float,
) -> float:
    """Circular arc SDF from ``start_deg`` to ``end_deg`` (0 deg = 3 o'clock,
    counter-clockwise in standard screen-up / math coords, here screen-y down:
    0 deg = right, 90 deg = down, 180 deg = left, 270 deg = up) with smooth
    rounded end-caps."""
    dx, dy = px - cx, py - cy
    ang = (math.degrees(math.atan2(dy, dx)) + 360.0) % 360.0
    span = (end_deg - start_deg) % 360.0
    rel = (ang - start_deg) % 360.0
    if rel <= span:
        return abs(math.hypot(dx, dy) - radius) - thickness_r
    a_rad = math.radians(start_deg)
    b_rad = math.radians(end_deg)
    d1 = math.hypot(dx - radius * math.cos(a_rad), dy - radius * math.sin(a_rad))
    d2 = math.hypot(dx - radius * math.cos(b_rad), dy - radius * math.sin(b_rad))
    return min(d1, d2) - thickness_r


def _sd_triangle(
    px: float,
    py: float,
    p0: tuple[float, float],
    p1: tuple[float, float],
    p2: tuple[float, float],
) -> float:
    e0 = (p1[0] - p0[0], p1[1] - p0[1])
    e1 = (p2[0] - p1[0], p2[1] - p1[1])
    e2 = (p0[0] - p2[0], p0[1] - p2[1])
    v0 = (px - p0[0], py - p0[1])
    v1 = (px - p1[0], py - p1[1])
    v2 = (px - p2[0], py - p2[1])

    d0 = _sd_segment(px, py, p0[0], p0[1], p1[0], p1[1])
    d1 = _sd_segment(px, py, p1[0], p1[1], p2[0], p2[1])
    d2 = _sd_segment(px, py, p2[0], p2[1], p0[0], p0[1])
    dist = min(d0, d1, d2)

    s = e0[0] * e2[1] - e0[1] * e2[0]
    s_sign = 1.0 if s >= 0.0 else -1.0
    c0 = s_sign * (v0[0] * e0[1] - v0[1] * e0[0])
    c1 = s_sign * (v1[0] * e1[1] - v1[1] * e1[0])
    c2 = s_sign * (v2[0] * e2[1] - v2[1] * e2[0])
    inside = (c0 <= 0.0 and c1 <= 0.0 and c2 <= 0.0) or (c0 >= 0.0 and c1 >= 0.0 and c2 >= 0.0)
    return -dist if inside else dist


# ----------------------------------------------------------------------
# Icon definitions (clean, human-friendly Fluent / Linear proportions)
# ----------------------------------------------------------------------
def _make_icon_sdf(kind: str, stroke_r: float) -> SDF_Fn:
    if kind == "dot_solid":
        return lambda u, v: math.hypot(u - 0.5, v - 0.5) - 0.34

    if kind == "dot_hollow":
        return lambda u, v: abs(math.hypot(u - 0.5, v - 0.5) - 0.29) - (stroke_r * 1.05)

    if kind == "chevron_down":
        pts = ((0.24, 0.38), (0.50, 0.64), (0.76, 0.38))
        return lambda u, v: _sd_polyline(u, v, pts, stroke_r)

    if kind == "chevron_up":
        pts = ((0.24, 0.62), (0.50, 0.36), (0.76, 0.62))
        return lambda u, v: _sd_polyline(u, v, pts, stroke_r)

    if kind.startswith("chevron_deg_"):
        deg = float(kind.split("_")[-1])
        rad = math.radians(deg)
        cos_a, sin_a = math.cos(rad), math.sin(rad)
        base_pts = ((-0.26, -0.12), (0.0, 0.14), (0.26, -0.12))
        rot_pts = tuple(
            (0.50 + dx * cos_a - dy * sin_a, 0.50 + dx * sin_a + dy * cos_a)
            for dx, dy in base_pts
        )
        return lambda u, v: _sd_polyline(u, v, rot_pts, stroke_r)

    if kind == "pause":
        return lambda u, v: min(
            _sd_rounded_box(u, v, 0.35, 0.50, 0.085, 0.28, 0.045),
            _sd_rounded_box(u, v, 0.65, 0.50, 0.085, 0.28, 0.045),
        )

    if kind == "play":
        # Rounded-corner play triangle shifted slightly right for optical balance
        p0, p1, p2 = (0.31, 0.24), (0.31, 0.76), (0.76, 0.50)
        return lambda u, v: _sd_triangle(u, v, p0, p1, p2) - 0.045

    if kind == "undo":
        # Smooth counter-clockwise curved return arrow with rounded arrowhead
        head = ((0.22, 0.23), (0.22, 0.46), (0.45, 0.46))
        return lambda u, v: min(
            _sd_arc(u, v, 0.52, 0.55, 0.27, 215.0, 140.0, stroke_r),
            _sd_polyline(u, v, head, stroke_r),
        )

    if kind == "check":
        pts = ((0.22, 0.53), (0.42, 0.72), (0.79, 0.30))
        return lambda u, v: _sd_polyline(u, v, pts, stroke_r * 1.1)

    if kind == "rework":
        # Rounded return-loop icon for Flag Last as Rework
        head = ((0.35, 0.22), (0.19, 0.37), (0.35, 0.52))
        loop = ((0.21, 0.37), (0.62, 0.37))
        bottom = ((0.42, 0.73), (0.62, 0.73))
        return lambda u, v: min(
            _sd_polyline(u, v, head, stroke_r),
            _sd_polyline(u, v, loop, stroke_r),
            _sd_arc(u, v, 0.62, 0.55, 0.18, 270.0, 90.0, stroke_r),
            _sd_polyline(u, v, bottom, stroke_r),
        )

    if kind == "copy":
        return lambda u, v: min(
            abs(_sd_rounded_box(u, v, 0.57, 0.57, 0.23, 0.25, 0.06)) - stroke_r * 0.85,
            max(
                abs(_sd_rounded_box(u, v, 0.41, 0.41, 0.22, 0.24, 0.06)) - stroke_r * 0.85,
                -_sd_rounded_box(u, v, 0.57, 0.57, 0.26, 0.28, 0.06),
            ),
        )

    if kind == "export":
        shaft = ((0.50, 0.20), (0.50, 0.60))
        arrow = ((0.33, 0.45), (0.50, 0.62), (0.67, 0.45))
        tray = ((0.23, 0.66), (0.23, 0.78), (0.77, 0.78), (0.77, 0.66))
        return lambda u, v: min(
            _sd_polyline(u, v, shaft, stroke_r),
            _sd_polyline(u, v, arrow, stroke_r),
            _sd_polyline(u, v, tray, stroke_r),
        )

    if kind == "settings":
        # Smooth analytical 6-tooth gear ring with crisp center aperture
        def _gear_sdf(u: float, v: float) -> float:
            dx, dy = u - 0.50, v - 0.50
            r = math.hypot(dx, dy)
            ang = math.atan2(dy, dx)
            outer = r - (0.315 + 0.052 * math.cos(6.0 * ang))
            inner = 0.135 - r
            return max(outer, inner)

        return _gear_sdf

    if kind == "shape":
        # Crisp layout / aspect-ratio frame icon
        h_div = ((0.22, 0.43), (0.78, 0.43))
        v_div = ((0.48, 0.43), (0.48, 0.75))
        return lambda u, v: min(
            abs(_sd_rounded_box(u, v, 0.50, 0.50, 0.30, 0.26, 0.07)) - stroke_r * 0.9,
            _sd_polyline(u, v, h_div, stroke_r * 0.82),
            _sd_polyline(u, v, v_div, stroke_r * 0.82),
        )

    raise ValueError(f"Unknown icon kind: {kind}")


def render_icon_png_bytes(
    kind: str,
    size_px: int,
    fg_hex: str,
    bg_hex: str,
    *,
    fill_hex: str | None = None,
) -> bytes:
    """Render an anti-aliased RGB PNG icon of ``size_px x size_px`` pixels."""
    px = max(10, int(size_px))
    aa = 1.0 / px
    stroke_r = max(0.052, 0.78 / px)

    bg_r, bg_g, bg_b = _parse_hex(bg_hex)
    fg_r, fg_g, fg_b = _parse_hex(fg_hex)

    rows = bytearray()

    if kind in ("checkbox_off", "checkbox_on"):
        checked = kind == "checkbox_on"
        box_fill_r, box_fill_g, box_fill_b = _parse_hex(
            fg_hex if checked else (fill_hex or bg_hex)
        )
        mark_r, mark_g, mark_b = _parse_hex("#FFFFFF")
        check_pts = ((0.27, 0.52), (0.44, 0.69), (0.74, 0.34))
        for y in range(px):
            rows.append(0)
            v = (y + 0.5) / px
            for x in range(px):
                u = (x + 0.5) / px
                d_outer = _sd_rounded_box(u, v, 0.50, 0.50, 0.41, 0.41, 0.16)
                cov_outer = _smooth_coverage(d_outer, aa)
                if cov_outer <= 0.0:
                    rows.extend((int(bg_r), int(bg_g), int(bg_b)))
                    continue
                if checked:
                    # Smooth accent-filled rounded box + crisp white checkmark
                    r = bg_r * (1.0 - cov_outer) + box_fill_r * cov_outer
                    g = bg_g * (1.0 - cov_outer) + box_fill_g * cov_outer
                    b = bg_b * (1.0 - cov_outer) + box_fill_b * cov_outer
                    d_mark = _sd_polyline(u, v, check_pts, stroke_r * 1.08)
                    cov_mark = _smooth_coverage(d_mark, aa)
                    if cov_mark > 0.0:
                        r = r * (1.0 - cov_mark) + mark_r * cov_mark
                        g = g * (1.0 - cov_mark) + mark_g * cov_mark
                        b = b * (1.0 - cov_mark) + mark_b * cov_mark
                else:
                    # Smooth 1.2 px stroked rounded box with subtle interior fill
                    d_inner = d_outer + max(0.075, 1.15 / px)
                    cov_inner = _smooth_coverage(d_inner, aa)
                    # Blend bg -> border (fg) -> interior (box_fill)
                    r = bg_r * (1.0 - cov_outer) + fg_r * cov_outer
                    g = bg_g * (1.0 - cov_outer) + fg_g * cov_outer
                    b = bg_b * (1.0 - cov_outer) + fg_b * cov_outer
                    if cov_inner > 0.0:
                        r = r * (1.0 - cov_inner) + box_fill_r * cov_inner
                        g = g * (1.0 - cov_inner) + box_fill_g * cov_inner
                        b = b * (1.0 - cov_inner) + box_fill_b * cov_inner
                rows.extend((int(round(r)), int(round(g)), int(round(b))))
        return _encode_rgb_png(px, px, bytes(rows))

    sdf_fn = _make_icon_sdf(kind, stroke_r)
    for y in range(px):
        rows.append(0)
        v = (y + 0.5) / px
        for x in range(px):
            u = (x + 0.5) / px
            cov = _smooth_coverage(sdf_fn(u, v), aa)
            if cov <= 0.0:
                rows.extend((int(bg_r), int(bg_g), int(bg_b)))
            elif cov >= 1.0:
                rows.extend((int(fg_r), int(fg_g), int(fg_b)))
            else:
                rows.extend((
                    int(round(bg_r * (1.0 - cov) + fg_r * cov)),
                    int(round(bg_g * (1.0 - cov) + fg_g * cov)),
                    int(round(bg_b * (1.0 - cov) + fg_b * cov)),
                ))
    return _encode_rgb_png(px, px, bytes(rows))


class IconCache:
    """DPI-aware bounded cache of anti-aliased ``tk.PhotoImage`` icons."""

    def __init__(self, dpi_scale: float = 1.0, max_entries: int = 256) -> None:
        self.dpi_scale = max(1.0, float(dpi_scale))
        self.max_entries = max(32, int(max_entries))
        self._cache: dict[tuple[str, int, str, str, str], tk.PhotoImage] = {}

    def px(self, logical_px: int) -> int:
        return max(10, int(round(logical_px * self.dpi_scale)))

    def get(
        self,
        kind: str,
        logical_px: int,
        fg_hex: str,
        bg_hex: str,
        *,
        fill_hex: str = "",
    ) -> tk.PhotoImage:
        size_px = self.px(logical_px)
        key = (kind, size_px, fg_hex.lower(), bg_hex.lower(), fill_hex.lower())
        img = self._cache.get(key)
        if img is None:
            if len(self._cache) >= self.max_entries:
                # Evict oldest quarter while keeping active references alive on widgets
                for old_k in list(self._cache.keys())[: self.max_entries // 4]:
                    self._cache.pop(old_k, None)
            png = render_icon_png_bytes(
                kind, size_px, fg_hex, bg_hex, fill_hex=fill_hex or None
            )
            img = tk.PhotoImage(data=png)
            self._cache[key] = img
        return img

    def clear(self) -> None:
        self._cache.clear()
