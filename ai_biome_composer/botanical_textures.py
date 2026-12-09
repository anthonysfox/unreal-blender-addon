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
    """Generate 768x768 multi-forked woody twiglet with 36 realistically small serrated leaves (v6)."""
    buf = _init_transparent_neutral_rgba(size)
    rough_buf = bytearray([140] * (size * size))
    cx = size * 0.5

    # Delicate central stem + 5 staggered fine lateral shoots (neutral warm wood tone)
    stem_col = (162, 144, 124)
    _draw_line(buf, rough_buf, size, size, cx, size * 0.96, cx - size * 0.02, size * 0.52, thickness=size * 0.0055, color=stem_col, rough_val=225)
    _draw_line(buf, rough_buf, size, size, cx - size * 0.02, size * 0.52, cx + size * 0.01, size * 0.13, thickness=size * 0.0040, color=stem_col, rough_val=225)

    shoots = [
        # (x0, y0, x1, y1, thickness_frac)
        (0.495, 0.82, 0.19, 0.66, 0.0038),
        (0.495, 0.78, 0.81, 0.61, 0.0038),
        (0.485, 0.60, 0.16, 0.41, 0.0034),
        (0.490, 0.54, 0.84, 0.37, 0.0034),
        (0.495, 0.36, 0.25, 0.20, 0.0028),
        (0.502, 0.33, 0.74, 0.18, 0.0028),
    ]
    for x0f, y0f, x1f, y1f, th in shoots:
        _draw_line(buf, rough_buf, size, size, size * x0f, size * y0f, size * x1f, size * y1f, thickness=size * th, color=stem_col, rough_val=225)

    # 36 realistically small serrated/maple leaves (len_frac 0.10..0.148, wid_frac 0.072..0.105)
    # clustered organically along all 6 lateral shoots + upper central twig
    leaves: list[tuple[float, float, float, float, float, float, tuple[float, float, float]]] = []
    tints = (
        (1.04, 0.99, 0.94),
        (0.98, 1.02, 0.96),
        (1.03, 1.01, 0.95),
        (0.99, 1.01, 0.98),
        (1.05, 0.98, 0.93),
    )

    for s_idx, (x0f, y0f, x1f, y1f, _) in enumerate(shoots):
        s_ang = math.atan2(y1f - y0f, x1f - x0f)
        # 2 staggered pairs + 1 terminal leaf per lateral shoot = 5 leaves * 6 shoots = 30 leaves
        for k, frac in enumerate((0.36, 0.68)):
            bx = x0f + (x1f - x0f) * frac
            by = y0f + (y1f - y0f) * frac
            for side in (-1.0, 1.0):
                ang = s_ang + side * (0.62 + 0.12 * math.sin((s_idx + 1) * (k + 2)))
                lf = 0.115 + 0.025 * (1.0 - frac * 0.4) + 0.008 * math.cos(s_idx * 2.1 + k)
                wf = lf * (0.72 + 0.06 * math.sin(s_idx + k + side))
                tone = 0.90 + 0.10 * frac + 0.03 * side
                tint = tints[(s_idx * 3 + k + (0 if side < 0 else 1)) % len(tints)]
                leaves.append((bx, by, ang, lf, wf, tone, tint))
        # Terminal leaf at shoot tip
        tip_lf = 0.118 + 0.015 * math.sin(s_idx * 1.7)
        leaves.append((x1f, y1f, s_ang, tip_lf, tip_lf * 0.74, 1.02, tints[s_idx % len(tints)]))

    # 6 small leaves crowning the upper central leader twig (total = 36 leaves!)
    crown_leaves = [
        (0.49, 0.46, -math.pi * 0.72, 0.125, 0.090, 0.94, tints[0]),
        (0.50, 0.43, -math.pi * 0.28, 0.128, 0.092, 0.96, tints[1]),
        (0.50, 0.27, -math.pi * 0.68, 0.120, 0.086, 0.99, tints[2]),
        (0.51, 0.24, -math.pi * 0.32, 0.118, 0.085, 1.00, tints[3]),
        (0.505, 0.17, -math.pi * 0.58, 0.108, 0.078, 1.03, tints[4]),
        (0.51, 0.14, -math.pi * 0.46, 0.112, 0.082, 1.04, tints[0]),
    ]
    leaves.extend(crown_leaves)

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

    color_path = root / "botanical" / f"{clean}_sprig_v6.png"
    rough_path = root / "botanical" / f"{clean}_rough_v6.png"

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
