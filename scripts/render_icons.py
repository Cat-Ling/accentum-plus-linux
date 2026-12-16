#!/usr/bin/env python3
"""Generate clean scalable SVG and raster PNG icons for ACCENTUM Plus."""

from __future__ import annotations

import math
from pathlib import Path
from typing import Tuple
import xml.etree.ElementTree as ET

import cairo

ROOT = Path(__file__).resolve().parent.parent
ICONS_DIR = ROOT / "assets" / "icons" / "hicolor"
PNG_SIZES = (64, 128, 256)

# Shared acoustic split-wave geometry on a 256x256 grid.
# Inner emblem frame spans (46, 46) -> (210, 210), size 164, corner radius 26.
FRAME_X = 46.0
FRAME_Y = 46.0
FRAME_SIZE = 164.0
FRAME_R = 26.0

# Sculpted opposing split-wave chambers: inspired by Sennheiser's split-rectangle
# wave motif, remixed with a clean diagonal S-wave sweep and open corner pockets
# for the copper "+" mark (top-right) and acoustic dot (bottom-left).
UPPER_CHAMBER_PATH = (
    "M 46 72 "
    "A 26 26 0 0 1 72 46 "
    "L 160 46 "
    "C 155 72 141 91 120 105 "
    "C 97 120 79 132 69 158 "
    "C 64 170 56 177 46 181 "
    "Z"
)

LOWER_CHAMBER_PATH = (
    "M 210 184 "
    "A 26 26 0 0 1 184 210 "
    "L 96 210 "
    "C 101 184 115 165 136 151 "
    "C 159 136 177 124 187 98 "
    "C 192 86 200 79 210 75 "
    "Z"
)

# Subtle thin acoustic contour line cleanly centered inside the wave waist
RIBBON_PATH = (
    "M 86 159 "
    "C 97 139 111 130 128 119 "
    "C 145 108 159 99 170 79 "
    "L 175 83 "
    "C 163 105 148 115 131 126 "
    "C 114 137 101 146 91 164 "
    "Z"
)


def _rounded_rect_path(ctx: cairo.Context, x: float, y: float, w: float, h: float, r: float) -> None:
    ctx.new_sub_path()
    ctx.arc(x + w - r, y + r, r, -math.pi / 2.0, 0.0)
    ctx.arc(x + w - r, y + h - r, r, 0.0, math.pi / 2.0)
    ctx.arc(x + r, y + h - r, r, math.pi / 2.0, math.pi)
    ctx.arc(x + r, y + r, r, math.pi, 3.0 * math.pi / 2.0)
    ctx.close_path()


def _trace_upper_chamber(ctx: cairo.Context) -> None:
    ctx.new_path()
    ctx.move_to(46.0, 72.0)
    ctx.arc(72.0, 72.0, 26.0, math.pi, 3.0 * math.pi / 2.0)
    ctx.line_to(160.0, 46.0)
    ctx.curve_to(155.0, 72.0, 141.0, 91.0, 120.0, 105.0)
    ctx.curve_to(97.0, 120.0, 79.0, 132.0, 69.0, 158.0)
    ctx.curve_to(64.0, 170.0, 56.0, 177.0, 46.0, 181.0)
    ctx.close_path()


def _trace_lower_chamber(ctx: cairo.Context) -> None:
    ctx.new_path()
    ctx.move_to(210.0, 184.0)
    ctx.arc(184.0, 184.0, 26.0, 0.0, math.pi / 2.0)
    ctx.line_to(96.0, 210.0)
    ctx.curve_to(101.0, 184.0, 115.0, 165.0, 136.0, 151.0)
    ctx.curve_to(159.0, 136.0, 177.0, 124.0, 187.0, 98.0)
    ctx.curve_to(192.0, 86.0, 200.0, 79.0, 210.0, 75.0)
    ctx.close_path()


def _trace_ribbon(ctx: cairo.Context) -> None:
    ctx.new_path()
    ctx.move_to(86.0, 159.0)
    ctx.curve_to(97.0, 139.0, 111.0, 130.0, 128.0, 119.0)
    ctx.curve_to(145.0, 108.0, 159.0, 99.0, 170.0, 79.0)
    ctx.line_to(175.0, 83.0)
    ctx.curve_to(163.0, 105.0, 148.0, 115.0, 131.0, 126.0)
    ctx.curve_to(114.0, 137.0, 101.0, 146.0, 91.0, 164.0)
    ctx.close_path()


def _hex_rgb(code: str) -> Tuple[float, float, float]:
    h = code.lstrip("#")
    return tuple(int(h[i : i + 2], 16) / 255.0 for i in (0, 2, 4))  # type: ignore[return-value]


def render_app_png(out_path: Path, size: int) -> None:
    surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, size, size)
    ctx = cairo.Context(surface)
    scale = size / 256.0
    ctx.scale(scale, scale)

    # Matte charcoal hardware casing
    _rounded_rect_path(ctx, 16.0, 16.0, 224.0, 224.0, 52.0)
    bg_grad = cairo.LinearGradient(128.0, 16.0, 128.0, 240.0)
    bg_grad.add_color_stop_rgb(0.0, *_hex_rgb("#262B35"))
    bg_grad.add_color_stop_rgb(1.0, *_hex_rgb("#111419"))
    ctx.set_source(bg_grad)
    ctx.fill_preserve()

    # Crisp subtle hardware bezel
    ctx.set_source_rgb(*_hex_rgb("#353D4D"))
    ctx.set_line_width(2.0)
    ctx.stroke()

    # Recessed inner acoustic well
    _rounded_rect_path(ctx, FRAME_X - 4.0, FRAME_Y - 4.0, FRAME_SIZE + 8.0, FRAME_SIZE + 8.0, FRAME_R + 4.0)
    ctx.set_source_rgba(0.03, 0.04, 0.06, 0.45)
    ctx.fill()

    # Split-wave chambers clipped to inner rounded frame
    ctx.save()
    _rounded_rect_path(ctx, FRAME_X, FRAME_Y, FRAME_SIZE, FRAME_SIZE, FRAME_R)
    ctx.clip()

    wave_grad = cairo.LinearGradient(46.0, 46.0, 210.0, 210.0)
    wave_grad.add_color_stop_rgb(0.0, *_hex_rgb("#F7F8FA"))
    wave_grad.add_color_stop_rgb(1.0, *_hex_rgb("#DFE4EC"))

    _trace_upper_chamber(ctx)
    ctx.set_source(wave_grad)
    ctx.fill()

    _trace_lower_chamber(ctx)
    ctx.set_source(wave_grad)
    ctx.fill()

    # Subtle short resonator contour centered in the channel
    _trace_ribbon(ctx)
    ctx.set_source_rgba(*_hex_rgb("#8B96A8"), 0.28)
    ctx.fill()

    ctx.restore()

    # Crisp copper "+" mark cleanly framed in the upper-right corner pocket
    cx, cy, arm = 194.0, 61.0, 11.5
    ctx.set_source_rgb(*_hex_rgb("#E08A3C"))
    ctx.set_line_cap(cairo.LINE_CAP_ROUND)
    ctx.set_line_width(6.2)
    ctx.move_to(cx - arm, cy)
    ctx.line_to(cx + arm, cy)
    ctx.stroke()
    ctx.move_to(cx, cy - arm)
    ctx.line_to(cx, cy + arm)
    ctx.stroke()

    # Balanced copper acoustic dot in the lower-left pocket
    ctx.arc(62.0, 195.0, 5.8, 0.0, 2.0 * math.pi)
    ctx.set_source_rgb(*_hex_rgb("#E08A3C"))
    ctx.fill()

    out_path.parent.mkdir(parents=True, exist_ok=True)
    surface.write_to_png(str(out_path))


def build_app_svg() -> str:
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<svg xmlns="http://www.w3.org/2000/svg" width="256" height="256" viewBox="0 0 256 256">
  <defs>
    <linearGradient id="casingGrad" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0%" stop-color="#262B35"/>
      <stop offset="100%" stop-color="#111419"/>
    </linearGradient>
    <linearGradient id="waveGrad" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0%" stop-color="#F7F8FA"/>
      <stop offset="100%" stop-color="#DFE4EC"/>
    </linearGradient>
    <clipPath id="frameClip">
      <rect x="{int(FRAME_X)}" y="{int(FRAME_Y)}" width="{int(FRAME_SIZE)}" height="{int(FRAME_SIZE)}" rx="{int(FRAME_R)}"/>
    </clipPath>
  </defs>

  <rect x="16" y="16" width="224" height="224" rx="52" fill="url(#casingGrad)" stroke="#353D4D" stroke-width="2"/>
  <rect x="42" y="42" width="172" height="172" rx="30" fill="#080A0F" fill-opacity="0.45"/>

  <g clip-path="url(#frameClip)">
    <path d="{UPPER_CHAMBER_PATH}" fill="url(#waveGrad)"/>
    <path d="{LOWER_CHAMBER_PATH}" fill="url(#waveGrad)"/>
    <path d="{RIBBON_PATH}" fill="#8B96A8" fill-opacity="0.28"/>
  </g>

  <g stroke="#E08A3C" stroke-width="6.2" stroke-linecap="round">
    <line x1="182.5" y1="61" x2="205.5" y2="61"/>
    <line x1="194" y1="49.5" x2="194" y2="72.5"/>
  </g>
  <circle cx="62" cy="195" r="5.8" fill="#E08A3C"/>
</svg>
"""


def build_symbolic_svg() -> str:
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<svg xmlns="http://www.w3.org/2000/svg" width="16" height="16" viewBox="0 0 256 256">
  <defs>
    <clipPath id="symClip">
      <rect x="24" y="24" width="208" height="208" rx="36"/>
    </clipPath>
  </defs>
  <g transform="translate(-14, -14) scale(1.11)" clip-path="url(#symClip)" fill="#bebebe">
    <path d="{UPPER_CHAMBER_PATH}"/>
    <path d="{LOWER_CHAMBER_PATH}"/>
  </g>
  <g stroke="#bebebe" stroke-width="22" stroke-linecap="round">
    <line x1="184" y1="48" x2="224" y2="48"/>
    <line x1="204" y1="28" x2="204" y2="68"/>
  </g>
  <circle cx="48" cy="208" r="13" fill="#bebebe"/>
</svg>
"""


def main() -> int:
    app_svg_path = ICONS_DIR / "scalable" / "apps" / "accentum-plus.svg"
    sym_svg_path = ICONS_DIR / "scalable" / "apps" / "accentum-plus-symbolic.svg"
    app_svg_path.parent.mkdir(parents=True, exist_ok=True)

    app_svg = build_app_svg()
    sym_svg = build_symbolic_svg()
    ET.fromstring(app_svg)
    ET.fromstring(sym_svg)

    app_svg_path.write_text(app_svg, encoding="utf-8")
    sym_svg_path.write_text(sym_svg, encoding="utf-8")

    for size in PNG_SIZES:
        render_app_png(ICONS_DIR / f"{size}x{size}" / "apps" / "accentum-plus.png", size)

    print(f"Generated icons under {ICONS_DIR}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
