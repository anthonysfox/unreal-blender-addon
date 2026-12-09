"""Pure-Python 768x768 RGBA botanical foliage cutout & paired roughness/bump PNG generator."""

from __future__ import annotations

import math
import struct
import zlib
from pathlib import Path

from .polyhaven_client import get_cache_root


def _write_rgba_png(path: Path, width: int, height: int, rgba_bytes: bytearray) -> Path:
    """Write an RGBA bytearray into a valid zlib-compressed 8-bit PNG file."""
    path.parent.mkdir(parents=True, exist_ok=True)

    def _chunk(tag: bytes, payload: bytes) -> bytes:
        crc = zlib.crc32(tag + payload) & 0xFFFFFFFF
        return struct.pack(">I", len(payload)) + tag + payload + struct.pack(">I", crc)

    stride = width * 4
    raw = bytearray((stride + 1) * height)
    dst_pos = 0
    for y in range(height):
        raw[dst_pos] = 0  # filter type 0 (None)
        dst_pos += 1
        row_start = y * stride
        raw[dst_pos : dst_pos + stride] = rgba_bytes[row_start : row_start + stride]
        dst_pos += stride

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    png_data = (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", ihdr)
        + _chunk(b"IDAT", zlib.compress(bytes(raw), level=6))
        + _chunk(b"IEND", b"")
    )
    path.write_bytes(png_data)
    return path


def _write_gray_png(path: Path, width: int, height: int, gray_bytes: bytearray) -> Path:
    """Write an 8-bit grayscale bytearray into a valid PNG (for Non-Color roughness/bump maps)."""
    path.parent.mkdir(parents=True, exist_ok=True)

    def _chunk(tag: bytes, payload: bytes) -> bytes:
        crc = zlib.crc32(tag + payload) & 0xFFFFFFFF
        return struct.pack(">I", len(payload)) + tag + payload + struct.pack(">I", crc)

    raw = bytearray((width + 1) * height)
    dst_pos = 0
    for y in range(height):
        raw[dst_pos] = 0
        dst_pos += 1
        row_start = y * width
        raw[dst_pos : dst_pos + width] = gray_bytes[row_start : row_start + width]
        dst_pos += width

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0)
    png_data = (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", ihdr)
        + _chunk(b"IDAT", zlib.compress(bytes(raw), level=6))
        + _chunk(b"IEND", b"")
    )
    path.write_bytes(png_data)
    return path


def _draw_line(
    buf: bytearray,
    rough_buf: bytearray,
    w: int,
    h: int,
    x0: float,
    y0: float,
    x1: float,
    y1: float,
    thickness: float,
    color: tuple[int, int, int],
    rough_val: int = 215,
) -> None:
    dist = max(1, int(math.hypot(x1 - x0, y1 - y0) * 1.35))
    rad = max(1, int(math.ceil(thickness + 0.5)))
    r_col, g_col, b_col = color
    for i in range(dist + 1):
        t = i / dist
        ix = int(x0 + (x1 - x0) * t)
        iy = int(y0 + (y1 - y0) * t)
        for dy in range(-rad, rad + 1):
            py = iy + dy
            if py < 0 or py >= h:
                continue
            row_off = py * w
            for dx in range(-rad, rad + 1):
                px = ix + dx
                if px < 0 or px >= w:
                    continue
                d = math.hypot(dx, dy)
                if d <= thickness + 0.6:
                    a = int(255 * max(0.0, min(1.0, (thickness - d + 0.65))))
                    if a <= 0:
                        continue
                    g_idx = row_off + px
                    idx = g_idx * 4
                    dst_a = buf[idx + 3]
                    if a >= 245 or dst_a == 0:
                        buf[idx] = r_col
                        buf[idx + 1] = g_col
                        buf[idx + 2] = b_col
                        buf[idx + 3] = max(dst_a, a)
                        rough_buf[g_idx] = rough_val
                    else:
                        af = a / 255.0
                        inv = 1.0 - af
                        buf[idx] = int(r_col * af + buf[idx] * inv)
                        buf[idx + 1] = int(g_col * af + buf[idx + 1] * inv)
                        buf[idx + 2] = int(b_col * af + buf[idx + 2] * inv)
                        buf[idx + 3] = min(255, int(a + dst_a * inv))
                        rough_buf[g_idx] = int(rough_val * af + rough_buf[g_idx] * inv)


def _draw_serrated_leaf(
    buf: bytearray,
    rough_buf: bytearray,
    w: int,
    h: int,
    cx: float,
    cy: float,
    angle: float,
    length: float,
    width: float,
    tone: float,
    tint_shift: tuple[float, float, float] = (1.0, 1.0, 1.0),
    lobed: bool = True,
) -> None:
    """Draw a high-res serrated/lobed botanical leaf blade with crisp veins, base darkening, and roughness map."""
    ca = math.cos(angle)
    sa = math.sin(angle)
    pad = int(max(length, width) * 1.25) + 4
    x_min = max(0, int(cx - pad))
    x_max = min(w - 1, int(cx + pad))
    y_min = max(0, int(cy - pad))
    y_max = min(h - 1, int(cy + pad))

    inv_len = 1.0 / max(1.0, length)
    inv_wid = 1.0 / max(1.0, width)
    midrib_inv = 1.0 / max(1.5, width * 0.038)
    half_w_scale = width * 0.5
    tr, tg, tb = tint_shift
    pi = math.pi
    sin = math.sin

    for py in range(y_min, y_max + 1):
        dy = py - cy
        row_off = py * w
        dy_sa = dy * sa
        dy_ca = dy * ca
        for px in range(x_min, x_max + 1):
            dx = px - cx
            u = dx * ca + dy_sa
            if u <= 0.0 or u >= length:
                continue
            un = u * inv_len
            v = -dx * sa + dy_ca

            # Sharp serrated maple/deciduous contour
            base_profile = sin(pi * (un ** 0.76))
            if lobed:
                # 3 distinct maple/broadleaf lobes + crisp fine marginal teeth
                lobe = 0.94 + 0.28 * sin(un * pi * 3.0) + 0.095 * sin(un * pi * 18.0)
            else:
                lobe = 0.98 + 0.08 * sin(un * pi * 16.0)
            half_w = half_w_scale * base_profile * lobe
            if half_w < 0.6:
                continue

            av = v if v >= 0.0 else -v
            if av > half_w + 1.0:
                continue

            # Crisp anti-aliased silhouette edge (hard enough for clean Alpha > 0.35 cutout)
            edge_dist = half_w - av
            if edge_dist >= 0.8:
                alpha = 255
            elif edge_dist <= -0.8:
                continue
            else:
                alpha = int((edge_dist + 0.8) * 159.375)

            vn = av / (half_w + 0.5)
            # Strong central midrib + sharp chevron lateral veins
            midrib = max(0.0, 1.0 - av * midrib_inv)
            vein_phase = sin((un * 10.5 - av * inv_wid * 5.2) * pi)
            vein_abs = vein_phase if vein_phase >= 0.0 else -vein_phase
            vein = max(0.0, 1.0 - vein_abs * 7.5) * (1.0 - vn * 0.85) * 0.55

            # Subtle organic base shading near petiole + sunlit tip brightness with bright neutral luminance (~0.85-0.98 sRGB)
            base_darken = 0.88 + 0.14 * min(1.0, un * 2.2)
            blade_curve = 0.94 + 0.08 * un - 0.06 * vn
            shade = tone * base_darken * blade_curve * (1.0 - 0.16 * midrib - 0.12 * vein)

            base_c = shade * 252.0
            r = int(min(255.0, max(165.0, base_c * tr)))
            g = int(min(255.0, max(165.0, base_c * tg)))
            b = int(min(255.0, max(158.0, base_c * tb)))

            # Paired roughness/bump: waxy glossy blade (rough ~95-120), rougher matte veins (rough ~195-225)
            r_val = int(min(245.0, max(75.0, 108.0 + 95.0 * midrib + 70.0 * vein + 25.0 * vn)))

            g_idx = row_off + px
            idx = g_idx * 4
            dst_a = buf[idx + 3]
            if alpha >= 245 or dst_a == 0:
                buf[idx] = r
                buf[idx + 1] = g
                buf[idx + 2] = b
                buf[idx + 3] = max(dst_a, alpha)
                rough_buf[g_idx] = r_val
            else:
                af = alpha / 255.0
                inv = 1.0 - af
                buf[idx] = int(r * af + buf[idx] * inv)
                buf[idx + 1] = int(g * af + buf[idx + 1] * inv)
                buf[idx + 2] = int(b * af + buf[idx + 2] * inv)
                buf[idx + 3] = min(255, int(alpha + dst_a * inv))
                rough_buf[g_idx] = int(r_val * af + rough_buf[g_idx] * inv)


def _init_transparent_neutral_rgba(size: int) -> bytearray:
    """Pre-fill transparent pixels with bright neutral RGB (225, 225, 215, 0) to prevent black bilinear edge halos."""
    return bytearray(b"\xe1\xe1\xd7\x00" * (size * size))


def _generate_broadleaf_sprig(size: int = 768) -> tuple[bytearray, bytearray]:
    """Generate 768x768 serrated broadleaf twig (bright-RGB alpha=0 background + paired roughness/bump)."""
    buf = _init_transparent_neutral_rgba(size)
    rough_buf = bytearray([140] * (size * size))
    cx = size * 0.5

    # Neutral-warm woody central twig + short lateral petioles (avoids dark muddy patches at UV center)
    _draw_line(buf, rough_buf, size, size, cx, size * 0.96, cx, size * 0.16, thickness=size * 0.0075, color=(158, 140, 122), rough_val=225)

    # 11 overlapping serrated leaves with bright neutral luminance & subtle per-leaf warmth variation
    leaves = [
        # (x_frac, y_frac, angle_rad, len_frac, wid_frac, tone, tint_shift)
        (0.50, 0.87, -math.pi * 0.82, 0.28, 0.20, 0.92, (1.03, 0.99, 0.95)),
        (0.50, 0.85, -math.pi * 0.18, 0.29, 0.21, 0.95, (0.98, 1.02, 0.97)),
        (0.50, 0.72, -math.pi * 0.77, 0.35, 0.25, 0.98, (1.04, 1.00, 0.94)),
        (0.50, 0.70, -math.pi * 0.23, 0.35, 0.24, 0.95, (0.98, 1.01, 0.98)),
        (0.50, 0.56, -math.pi * 0.74, 0.36, 0.25, 1.00, (1.03, 1.00, 0.95)),
        (0.50, 0.54, -math.pi * 0.26, 0.35, 0.24, 0.96, (1.00, 1.02, 0.97)),
        (0.50, 0.40, -math.pi * 0.69, 0.32, 0.22, 1.02, (1.04, 0.99, 0.94)),
        (0.50, 0.39, -math.pi * 0.31, 0.31, 0.22, 0.99, (0.99, 1.02, 0.96)),
        (0.50, 0.28, -math.pi * 0.60, 0.26, 0.19, 1.03, (1.03, 1.01, 0.95)),
        (0.50, 0.27, -math.pi * 0.40, 0.26, 0.19, 1.01, (1.00, 1.02, 0.97)),
        (0.50, 0.22, -math.pi * 0.50, 0.24, 0.18, 1.05, (1.04, 1.00, 0.95)),
    ]
    for xf, yf, ang, lf, wf, tone, tint in leaves:
        _draw_serrated_leaf(
            buf,
            rough_buf,
            size,
            size,
            cx=size * xf,
            cy=size * yf,
            angle=ang,
            length=size * lf,
            width=size * wf,
            tone=tone,
            tint_shift=tint,
            lobed=True,
        )
    return buf, rough_buf


def _generate_conifer_sprig(size: int = 768) -> tuple[bytearray, bytearray]:
    """Generate 768x768 feathery pine/spruce needle branchlet with crisp needles & roughness."""
    buf = _init_transparent_neutral_rgba(size)
    rough_buf = bytearray([150] * (size * size))
    cx = size * 0.5

    shoots = [
        (cx, size * 0.96, cx, size * 0.06, 0.009),
        (cx, size * 0.78, size * 0.15, size * 0.32, 0.0065),
        (cx, size * 0.75, size * 0.85, size * 0.30, 0.0065),
        (cx, size * 0.54, size * 0.22, size * 0.18, 0.0055),
        (cx, size * 0.52, size * 0.78, size * 0.16, 0.0055),
        (cx, size * 0.34, size * 0.33, size * 0.12, 0.0045),
        (cx, size * 0.33, size * 0.67, size * 0.11, 0.0045),
    ]
    for x0, y0, x1, y1, th in shoots:
        _draw_line(buf, rough_buf, size, size, x0, y0, x1, y1, thickness=size * th, color=(150, 134, 116), rough_val=230)
        ang_shoot = math.atan2(y1 - y0, x1 - x0)
        steps = 34
        for i in range(2, steps):
            t = i / steps
            px = x0 + (x1 - x0) * t
            py = y0 + (y1 - y0) * t
            needle_len = size * (0.135 - 0.055 * t)
            for side in (-1.0, 1.0):
                n_ang = ang_shoot + side * (0.58 + 0.14 * math.sin(i * 1.9))
                nx = px + math.cos(n_ang) * needle_len
                ny = py + math.sin(n_ang) * needle_len
                shade = max(202, min(252, int(214 + 30 * t + 10 * math.sin(i * 2.7))))
                _draw_line(
                    buf,
                    rough_buf,
                    size,
                    size,
                    px,
                    py,
                    nx,
                    ny,
                    thickness=max(1.8, size * 0.0042),
                    color=(shade, min(255, int(shade * 1.02)), int(shade * 0.94)),
                    rough_val=120,
                )
    return buf, rough_buf


def _generate_fern_frond(size: int = 768) -> tuple[bytearray, bytearray]:
    """Generate 768x768 crisp forest fern frond with 17 pairs of pinnae & roughness map."""
    buf = _init_transparent_neutral_rgba(size)
    rough_buf = bytearray([145] * (size * size))
    cx = size * 0.5
    _draw_line(buf, rough_buf, size, size, cx, size * 0.96, cx, size * 0.07, thickness=size * 0.0065, color=(188, 198, 174), rough_val=200)
    pairs = 17
    for i in range(pairs):
        t = i / max(1, pairs - 1)
        y = size * (0.91 - t * 0.80)
        env = math.sin(math.pi * (0.10 + 0.86 * t))
        pinna_len = max(size * 0.055, size * 0.37 * env)
        pinna_w = max(size * 0.028, size * 0.082 * (1.0 - t * 0.35))
        tone = 0.94 + 0.10 * t
        _draw_serrated_leaf(buf, rough_buf, size, size, cx, y, -math.pi * 0.85 + 0.15 * t, pinna_len, pinna_w, tone, lobed=False)
        _draw_serrated_leaf(buf, rough_buf, size, size, cx, y, -math.pi * 0.15 - 0.15 * t, pinna_len, pinna_w, tone, lobed=False)
    return buf, rough_buf


def ensure_botanical_texture_pair(kind: str, cache_root: Path | None = None) -> tuple[Path, Path]:
    """Return cached (rgba_color_alpha_png, grayscale_roughness_bump_png) for broadleaf, conifer, or fern."""
    root = cache_root or get_cache_root()
    clean = (kind or "broadleaf").strip().lower()
    if clean not in {"broadleaf", "conifer", "fern"}:
        clean = "broadleaf"

    color_path = root / "botanical" / f"{clean}_sprig_v5.png"
    rough_path = root / "botanical" / f"{clean}_rough_v5.png"

    if (
        color_path.is_file()
        and color_path.stat().st_size > 0
        and rough_path.is_file()
        and rough_path.stat().st_size > 0
    ):
        return color_path, rough_path

    size = 768
    if clean == "conifer":
        buf, rough_buf = _generate_conifer_sprig(size=size)
    elif clean == "fern":
        buf, rough_buf = _generate_fern_frond(size=size)
    else:
        buf, rough_buf = _generate_broadleaf_sprig(size=size)

    _write_rgba_png(color_path, size, size, buf)
    _write_gray_png(rough_path, size, size, rough_buf)
    return color_path, rough_path


def ensure_botanical_texture(kind: str, cache_root: Path | None = None) -> Path:
    """Backward-compatible helper returning the primary RGBA botanical cutout PNG path."""
    color_path, _ = ensure_botanical_texture_pair(kind, cache_root=cache_root)
    return color_path
