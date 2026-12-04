"""Generate crisp, anti-aliased 64x64 Coppr for KiCad PNG icons using pure stdlib."""
from __future__ import annotations

import math
import struct
import zlib
from pathlib import Path


def _png_chunk(chunk_type: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(chunk_type + data) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + chunk_type + data + struct.pack(">I", crc)


def _encode_rgba_png(width: int, height: int, rgba: bytearray) -> bytes:
    raw = bytearray()
    stride = width * 4
    for y in range(height):
        raw.append(0)  # filter type 0 (None)
        start = y * stride
        raw.extend(rgba[start : start + stride])
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    idat = zlib.compress(bytes(raw), level=9)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", idat)
        + _png_chunk(b"IEND", b"")
    )


def _sd_rounded_box(px: float, py: float, bx: float, by: float, r: float) -> float:
    qx = abs(px) - bx + r
    qy = abs(py) - by + r
    return math.hypot(max(qx, 0.0), max(qy, 0.0)) + min(max(qx, qy), 0.0) - r


def _sd_segment(px: float, py: float, ax: float, ay: float, bx: float, by: float) -> float:
    pax, pay = px - ax, py - ay
    bax, bay = bx - ax, by - ay
    denom = bax * bax + bay * bay
    h = 0.0 if denom == 0.0 else max(0.0, min(1.0, (pax * bax + pay * bay) / denom))
    return math.hypot(pax - bax * h, pay - bay * h)


def _blend(dst: tuple[float, float, float, float], src: tuple[float, float, float, float]) -> tuple[float, float, float, float]:
    sr, sg, sb, sa = src
    dr, dg, db, da = dst
    out_a = sa + da * (1.0 - sa)
    if out_a <= 1e-6:
        return (0.0, 0.0, 0.0, 0.0)
    r = (sr * sa + dr * da * (1.0 - sa)) / out_a
    g = (sg * sa + dg * da * (1.0 - sa)) / out_a
    b = (sb * sa + db * da * (1.0 - sa)) / out_a
    return (r, g, b, out_a)


def render_icon(size: int = 64) -> bytes:
    """Render a 64x64 copper-plated PCB & verification badge icon."""
    rgba = bytearray(size * size * 4)
    half = size / 2.0
    scale = size / 64.0

    for y in range(size):
        for x in range(size):
            # 2x2 supersampling for crisp edges
            ar = ag = ab = aa = 0.0
            for sy in (0.25, 0.75):
                for sx in (0.25, 0.75):
                    px = (x + sx - half) / scale
                    py = (y + sy - half) / scale

                    col = (0.0, 0.0, 0.0, 0.0)

                    # Rounded dark slate PCB badge background
                    d_bg = _sd_rounded_box(px, py, 29.0, 29.0, 12.0)
                    if d_bg < 0.75:
                        alpha = max(0.0, min(1.0, 0.5 - d_bg))
                        # Subtle vertical gradient
                        t = (py + 29.0) / 58.0
                        bg_r = 22.0 + 10.0 * (1.0 - t)
                        bg_g = 27.0 + 10.0 * (1.0 - t)
                        bg_b = 35.0 + 12.0 * (1.0 - t)
                        col = _blend(col, (bg_r, bg_g, bg_b, alpha))

                    # Subtle copper border ring
                    d_border = abs(d_bg + 1.4) - 0.9
                    if d_border < 0.75:
                        alpha = max(0.0, min(1.0, 0.5 - d_border)) * 0.85
                        col = _blend(col, (206.0, 114.0, 62.0, alpha))

                    # PCB copper traces radiating left/right from chip body
                    trace_d = 999.0
                    for ty in (-11.0, 0.0, 11.0):
                        trace_d = min(trace_d, _sd_segment(px, py, -23.0, ty, -14.5, ty))
                        trace_d = min(trace_d, _sd_segment(px, py, 14.5, ty, 23.0, ty))
                    if trace_d < 2.2:
                        alpha = max(0.0, min(1.0, 1.8 - trace_d))
                        col = _blend(col, (220.0, 132.0, 78.0, alpha))

                    # Copper-plated open "C" ring / IC frame
                    d_outer = _sd_rounded_box(px, py, 14.5, 16.5, 4.5)
                    d_inner = _sd_rounded_box(px, py, 10.0, 12.0, 2.5)
                    d_frame = max(d_outer, -d_inner)
                    if d_frame < 0.75:
                        alpha = max(0.0, min(1.0, 0.5 - d_frame))
                        t = (px + py + 30.0) / 60.0
                        cu_r = 238.0 - 42.0 * t
                        cu_g = 158.0 - 46.0 * t
                        cu_b = 98.0 - 38.0 * t
                        col = _blend(col, (cu_r, cu_g, cu_b, alpha))

                    # Crisp verification checkmark inside chip center
                    d_chk = min(
                        _sd_segment(px, py, -6.2, 0.5, -1.5, 5.4),
                        _sd_segment(px, py, -1.5, 5.4, 7.2, -5.2),
                    )
                    if d_chk < 2.6:
                        alpha = max(0.0, min(1.0, 2.1 - d_chk))
                        col = _blend(col, (108.0, 224.0, 160.0, alpha))

                    ar += col[0]
                    ag += col[1]
                    ab += col[2]
                    aa += col[3]

            idx = (y * size + x) * 4
            rgba[idx] = max(0, min(255, int(round(ar / 4.0))))
            rgba[idx + 1] = max(0, min(255, int(round(ag / 4.0))))
            rgba[idx + 2] = max(0, min(255, int(round(ab / 4.0))))
            rgba[idx + 3] = max(0, min(255, int(round(aa / 4.0 * 255.0))))

    return _encode_rgba_png(size, size, rgba)


def main() -> None:
    root = Path(__file__).resolve().parent.parent
    png = render_icon(64)
    for target in (root / "plugins" / "icon.png", root / "resources" / "icon.png"):
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(png)
        print(f"Wrote {target} ({len(png)} bytes)")


if __name__ == "__main__":
    main()
