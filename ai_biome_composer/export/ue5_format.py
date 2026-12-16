"""Pure-Python UE5 Landscape pack helpers: PNG codec, Landscape import math, coordinate conversion, grid resampling.

No bpy imports: everything here runs in plain CPython + numpy so it can be unit-tested outside Blender.

Coordinate conventions
----------------------
- Blender: right-handed, Z up, metres.
- Unreal Engine 5: left-handed, Z up, centimetres. A Blender point (x, y, z) maps to UE (x*100, -y*100, z*100).
- Heightmaps & masks use a top-left image origin: pixel (row 0, col 0) = Blender (x_min, y_max) = UE (min X, min Y),
  columns run toward Blender/UE +X and rows run toward Blender -Y = UE +Y, which is how UE lays out imported heightmaps.
"""

from __future__ import annotations

import math
import re
import struct
import zlib
from typing import Any, Iterable, Sequence

import numpy as np

UE5_RESOLUTIONS: tuple[int, ...] = (505, 1009, 2017)
UE5_DEFAULT_RESOLUTION = 1009
UE5_SECTION_SIZE_QUADS = 63
UE5_SECTIONS_PER_COMPONENT = 2
UE5_COMPONENT_QUADS = UE5_SECTION_SIZE_QUADS * UE5_SECTIONS_PER_COMPONENT  # 126
UE5_HEIGHT_RANGE_M_AT_SCALE_100 = 512.0  # 16-bit range spans 512 m at Z scale 100 (cm per 1/128 height unit)
UE5_MID_HEIGHT_VALUE = 32768

_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


# ---------------------------------------------------------------------------------------------------------------
# PNG (grayscale, colour type 0) — written byte-exact, so no colour management / view transform can touch it
# ---------------------------------------------------------------------------------------------------------------

def _png_chunk(tag: bytes, payload: bytes) -> bytes:
    return struct.pack(">I", len(payload)) + tag + payload + struct.pack(">I", zlib.crc32(tag + payload) & 0xFFFFFFFF)


def encode_png_gray(pixels: Any, bit_depth: int, compress_level: int = 6) -> bytes:
    """Encode a 2D array of unsigned integers as a grayscale PNG (colour type 0) at 8 or 16 bits per pixel."""
    if bit_depth not in (8, 16):
        raise ValueError(f"bit_depth must be 8 or 16, got {bit_depth}")
    arr = np.asarray(pixels)
    if arr.ndim != 2 or arr.shape[0] < 1 or arr.shape[1] < 1:
        raise ValueError(f"PNG pixels must be a non-empty 2D array, got shape {arr.shape}")
    max_val = 255 if bit_depth == 8 else 65535
    if arr.size and (int(arr.min()) < 0 or int(arr.max()) > max_val):
        raise ValueError(f"pixel values must lie in 0..{max_val} for a {bit_depth}-bit PNG")
    height, width = arr.shape
    if bit_depth == 8:
        rows = arr.astype(np.uint8)
    else:
        rows = arr.astype(">u2").view(np.uint8).reshape(height, width * 2)  # PNG stores 16-bit samples big-endian
    raw = np.empty((height, rows.shape[1] + 1), dtype=np.uint8)
    raw[:, 0] = 0  # filter type 0 (None) on every scanline
    raw[:, 1:] = rows
    ihdr = struct.pack(">IIBBBBB", width, height, bit_depth, 0, 0, 0, 0)
    return b"".join(
        (
            _PNG_SIGNATURE,
            _png_chunk(b"IHDR", ihdr),
            _png_chunk(b"IDAT", zlib.compress(raw.tobytes(), compress_level)),
            _png_chunk(b"IEND", b""),
        )
    )


def write_png_gray(path: Any, pixels: Any, bit_depth: int) -> None:
    """Write a grayscale PNG to ``path`` (see :func:`encode_png_gray`)."""
    data = encode_png_gray(pixels, bit_depth)
    with open(path, "wb") as fh:
        fh.write(data)


def read_png_header(data: bytes) -> dict[str, int]:
    """Parse the IHDR chunk of a PNG byte string."""
    if data[:8] != _PNG_SIGNATURE:
        raise ValueError("not a PNG file")
    length, tag = struct.unpack(">I4s", data[8:16])
    if tag != b"IHDR" or length != 13:
        raise ValueError("PNG does not start with an IHDR chunk")
    width, height, bit_depth, color_type, compression, filter_method, interlace = struct.unpack(">IIBBBBB", data[16:29])
    return {
        "width": width,
        "height": height,
        "bit_depth": bit_depth,
        "color_type": color_type,
        "compression": compression,
        "filter_method": filter_method,
        "interlace": interlace,
    }


def decode_png_gray(data: bytes) -> np.ndarray:
    """Decode a grayscale PNG written by :func:`encode_png_gray` (filter type 0 scanlines only)."""
    header = read_png_header(data)
    if header["color_type"] != 0 or header["interlace"] != 0:
        raise ValueError("only non-interlaced grayscale PNGs are supported")
    pos = 8
    idat = bytearray()
    while pos < len(data):
        length, tag = struct.unpack(">I4s", data[pos : pos + 8])
        if tag == b"IDAT":
            idat += data[pos + 8 : pos + 8 + length]
        pos += 12 + length
    width, height, depth = header["width"], header["height"], header["bit_depth"]
    bpp = 2 if depth == 16 else 1
    raw = np.frombuffer(zlib.decompress(bytes(idat)), dtype=np.uint8).reshape(height, width * bpp + 1)
    if np.any(raw[:, 0] != 0):
        raise ValueError("only filter type 0 scanlines are supported")
    body = np.ascontiguousarray(raw[:, 1:])
    if depth == 16:
        return body.view(">u2").reshape(height, width).astype(np.uint16)
    return body.reshape(height, width).copy()


# ---------------------------------------------------------------------------------------------------------------
# Value encoding
# ---------------------------------------------------------------------------------------------------------------

def encode_heightmap_uint16(z_grid: Any, z_min: float, z_max: float) -> np.ndarray:
    """Linearly map elevations [z_min, z_max] to 0..65535 (a flat terrain encodes as mid-grey 32768)."""
    z = np.asarray(z_grid, dtype=np.float64)
    span = float(z_max) - float(z_min)
    if span <= 1e-9:
        return np.full(z.shape, UE5_MID_HEIGHT_VALUE, dtype=np.uint16)
    norm = np.clip((z - float(z_min)) / span, 0.0, 1.0)
    return np.round(norm * 65535.0).astype(np.uint16)


def encode_mask_uint8(mask: Any, lo: float = 0.0, hi: float = 1.0) -> np.ndarray:
    """Linearly map a mask from [lo, hi] to 0..255, clamped."""
    m = np.asarray(mask, dtype=np.float64)
    span = max(1e-9, float(hi) - float(lo))
    return np.round(np.clip((m - float(lo)) / span, 0.0, 1.0) * 255.0).astype(np.uint8)


def slope_degrees_from_heightfield(z_grid: Any, cell_x_m: float, cell_y_m: float) -> np.ndarray:
    """Terrain slope in degrees for each heightfield sample (central differences, one-sided at the borders)."""
    z = np.asarray(z_grid, dtype=np.float64)
    if z.shape[0] < 2 or z.shape[1] < 2:
        return np.zeros_like(z)
    dz_drow, dz_dcol = np.gradient(z, max(1e-9, float(cell_y_m)), max(1e-9, float(cell_x_m)))
    return np.degrees(np.arctan(np.hypot(dz_dcol, dz_drow)))


def slugify_biome_name(name: str, fallback: str = "biome") -> str:
    """Filesystem-safe lowercase slug: 'Misty Fjord Coast!' -> 'misty_fjord_coast'."""
    slug = re.sub(r"[^a-z0-9]+", "_", (name or "").strip().lower()).strip("_")
    return slug[:64] or fallback


# ---------------------------------------------------------------------------------------------------------------
# UE5 Landscape import math
# ---------------------------------------------------------------------------------------------------------------

def validate_ue5_resolution(resolution: int) -> int:
    res = int(resolution)
    if res not in UE5_RESOLUTIONS:
        raise ValueError(f"UE5 Landscape resolution must be one of {UE5_RESOLUTIONS}, got {resolution}")
    return res


def compute_ue5_landscape_settings(
    resolution: int,
    x_min: float,
    x_max: float,
    y_min: float,
    y_max: float,
    z_min: float,
    z_max: float,
    water_level_z: float | None = None,
) -> dict[str, Any]:
    """Exact UE5 Landscape import settings for a ``resolution``^2 heightmap covering the given Blender bounds (metres).

    - Scale X/Y = world extent (cm) / (resolution - 1) so the outer vertices land exactly on the terrain edges.
    - Scale Z = height range (m) * 100 / 512, because 16-bit heights span 512 m at Z scale 100.
    - Location Z = mid elevation (cm): heightmap value 32768 sits at the actor's Z, so 0 -> z_min and 65535 -> z_max.
    """
    res = validate_ue5_resolution(resolution)
    quads = res - 1
    width_m = float(x_max) - float(x_min)
    depth_m = float(y_max) - float(y_min)
    height_range_m = max(1e-3, float(z_max) - float(z_min))
    components = quads // UE5_COMPONENT_QUADS
    location_z_cm = (float(z_min) + float(z_max)) * 0.5 * 100.0
    center_x = (float(x_min) + float(x_max)) * 0.5
    center_y = (float(y_min) + float(y_max)) * 0.5
    settings: dict[str, Any] = {
        "resolution": res,
        "overall_resolution": [res, res],
        "section_size": UE5_SECTION_SIZE_QUADS,
        "sections_per_component": UE5_SECTIONS_PER_COMPONENT,
        "quads_per_component": UE5_COMPONENT_QUADS,
        "components": components,
        "component_count": [components, components],
        "total_components": components * components,
        "world_width_m": width_m,
        "world_depth_m": depth_m,
        "height_range_m": height_range_m,
        "z_min_m": float(z_min),
        "z_max_m": float(z_max),
        "scale_x_cm": width_m * 100.0 / quads,
        "scale_y_cm": depth_m * 100.0 / quads,
        "scale_z_cm": height_range_m * 100.0 / UE5_HEIGHT_RANGE_M_AT_SCALE_100,
        "location_z_cm": location_z_cm,
        # Type into New Landscape > Import from File > Location: UE5 treats it as the landscape CENTRE (verified in UE5)
        "location_cm": [center_x * 100.0, -center_y * 100.0, location_z_cm],
        # What the Landscape actor's Details > Location then reads: its origin is the top-left (min UE X, min UE Y)
        # vertex = Blender (x_min, y_max). Use it to confirm the import, not as an input.
        "actor_location_cm": [float(x_min) * 100.0, -float(y_max) * 100.0, location_z_cm],
        "water_level_z_cm": None if water_level_z is None else float(water_level_z) * 100.0,
    }
    settings["scale_cm"] = [settings["scale_x_cm"], settings["scale_y_cm"], settings["scale_z_cm"]]
    return settings


def ue5_height_value_to_z_m(value: float, settings: dict[str, Any]) -> float:
    """World Z (m) UE5 reconstructs for a heightmap value: (v - 32768) / 128 * ScaleZ + LocationZ, in cm -> m."""
    z_cm = (float(value) - UE5_MID_HEIGHT_VALUE) / 128.0 * float(settings["scale_z_cm"]) + float(settings["location_z_cm"])
    return z_cm / 100.0


# ---------------------------------------------------------------------------------------------------------------
# Blender <-> UE5 coordinate conversion
# ---------------------------------------------------------------------------------------------------------------

def blender_to_ue5_location(co: Sequence[float]) -> list[float]:
    """Blender right-handed metres (x, y, z) -> UE5 left-handed centimetres (x*100, -y*100, z*100)."""
    return [float(co[0]) * 100.0, -float(co[1]) * 100.0, float(co[2]) * 100.0]


def ue5_to_blender_location(co: Sequence[float]) -> list[float]:
    """Inverse of :func:`blender_to_ue5_location`."""
    return [float(co[0]) / 100.0, -float(co[1]) / 100.0, float(co[2]) / 100.0]


def blender_to_ue5_direction(vec: Sequence[float]) -> list[float]:
    """Unitless direction: mirror Y only (no cm scaling)."""
    return [float(vec[0]), -float(vec[1]), float(vec[2])]


def _norm3(v: Sequence[float]) -> list[float]:
    mag = math.sqrt(sum(float(c) * float(c) for c in v))
    if mag < 1e-12:
        raise ValueError("cannot normalise a zero-length vector")
    return [float(c) / mag for c in v]


def _dot3(a: Sequence[float], b: Sequence[float]) -> float:
    return float(a[0]) * float(b[0]) + float(a[1]) * float(b[1]) + float(a[2]) * float(b[2])


def blender_camera_vectors_to_ue5_rotator(forward: Sequence[float], up: Sequence[float]) -> dict[str, float]:
    """Convert a Blender camera's world forward (-Z local) and up (+Y local) vectors to a UE5 FRotator in degrees.

    Uses UE's own FRotationMatrix axes: forward X = (cP cY, cP sY, sP); with zero roll Y0 = (-sY, cY, 0) and
    Z0 = (-sP cY, -sP sY, cP); a roll R gives Z = cR Z0 + sR Y0, so roll = atan2(up . Y0, up . Z0).
    """
    f = _norm3(blender_to_ue5_direction(forward))
    u = _norm3(blender_to_ue5_direction(up))
    yaw = math.atan2(f[1], f[0])
    pitch = math.atan2(f[2], math.hypot(f[0], f[1]))
    sy, cy = math.sin(yaw), math.cos(yaw)
    sp, cp = math.sin(pitch), math.cos(pitch)
    y0 = (-sy, cy, 0.0)
    z0 = (-sp * cy, -sp * sy, cp)
    roll = math.atan2(_dot3(u, y0), _dot3(u, z0))
    return {"pitch": math.degrees(pitch), "yaw": math.degrees(yaw), "roll": math.degrees(roll)}


def ue5_rotator_to_blender_camera_vectors(pitch: float, yaw: float, roll: float) -> tuple[list[float], list[float]]:
    """Inverse of :func:`blender_camera_vectors_to_ue5_rotator`: (forward, up) unit vectors in Blender world space."""
    p, y, r = math.radians(pitch), math.radians(yaw), math.radians(roll)
    sp, cp, sy, cy, sr, cr = math.sin(p), math.cos(p), math.sin(y), math.cos(y), math.sin(r), math.cos(r)
    f_ue = (cp * cy, cp * sy, sp)
    z_ue = (-(cr * sp * cy + sr * sy), cy * sr - cr * sp * sy, cr * cp)
    return blender_to_ue5_direction(f_ue), blender_to_ue5_direction(z_ue)  # Y mirror is its own inverse


def horizontal_fov_deg(focal_length_mm: float, sensor_width_mm: float) -> float:
    return math.degrees(2.0 * math.atan(float(sensor_width_mm) / (2.0 * max(1e-6, float(focal_length_mm)))))


# ---------------------------------------------------------------------------------------------------------------
# Scattered / lattice vertex data -> regular UE5 grid
# ---------------------------------------------------------------------------------------------------------------

def _cluster_axis(values: np.ndarray, tol: float) -> tuple[np.ndarray, np.ndarray]:
    """Group nearly-equal coordinates (float jitter) into ordered lattice lines. Returns (centres, index per value)."""
    order = np.argsort(values, kind="stable")
    sorted_vals = values[order]
    breaks = np.concatenate(([True], np.diff(sorted_vals) > tol))
    cluster_sorted = np.cumsum(breaks) - 1
    counts = np.bincount(cluster_sorted)
    centres = np.bincount(cluster_sorted, weights=sorted_vals) / counts
    idx = np.empty_like(cluster_sorted)
    idx[order] = cluster_sorted
    return centres, idx


def _fill_holes(grid: np.ndarray, valid: np.ndarray, max_iters: int = 4096) -> np.ndarray:
    """Fill invalid cells by repeatedly averaging their valid 4-neighbours (smooth nearest-style extrapolation)."""
    g = np.where(valid, grid, 0.0).astype(np.float64)
    v = valid.copy()
    if not v.any():
        return np.zeros_like(g)
    for _ in range(max_iters):
        if v.all():
            break
        acc = np.zeros_like(g)
        cnt = np.zeros_like(g)
        for axis, shift in ((0, 1), (0, -1), (1, 1), (1, -1)):
            acc += np.roll(np.where(v, g, 0.0), shift, axis=axis)
            cnt += np.roll(v.astype(np.float64), shift, axis=axis)
        # np.roll wraps around: cancel contributions that wrapped across the borders
        acc[0, :] -= np.where(v[-1, :], g[-1, :], 0.0); cnt[0, :] -= v[-1, :]
        acc[-1, :] -= np.where(v[0, :], g[0, :], 0.0); cnt[-1, :] -= v[0, :]
        acc[:, 0] -= np.where(v[:, -1], g[:, -1], 0.0); cnt[:, 0] -= v[:, -1]
        acc[:, -1] -= np.where(v[:, 0], g[:, 0], 0.0); cnt[:, -1] -= v[:, 0]
        newly = (~v) & (cnt > 0)
        g[newly] = acc[newly] / cnt[newly]
        v = v | newly
    return g


def build_source_lattice(
    xs: Any,
    ys: Any,
    fields: dict[str, Any],
    tol: float | None = None,
) -> dict[str, Any]:
    """Arrange per-vertex samples on their (rectilinear) XY lattice, or bin + hole-fill them if they are scattered.

    Returns {"x": ascending column coords, "y": ascending row coords, "grids": {name: 2D [len(y), len(x)]},
    "is_lattice": bool}.
    """
    x = np.asarray(xs, dtype=np.float64).ravel()
    y = np.asarray(ys, dtype=np.float64).ravel()
    n = x.size
    if n < 4 or y.size != n:
        raise ValueError("need at least 4 vertices with matching x/y arrays")
    span = max(float(np.ptp(x)), float(np.ptp(y)), 1e-6)
    eps = float(tol) if tol is not None else span * 1e-5
    cx, ix = _cluster_axis(x, eps)
    cy, iy = _cluster_axis(y, eps)
    flat_idx = iy * cx.size + ix
    is_lattice = (
        cx.size >= 2
        and cy.size >= 2
        and cx.size * cy.size == n
        and np.unique(flat_idx).size == n
    )
    grids: dict[str, np.ndarray] = {}
    if is_lattice:
        for name, vals in fields.items():
            g = np.empty(cx.size * cy.size, dtype=np.float64)
            g[flat_idx] = np.asarray(vals, dtype=np.float64).ravel()
            grids[name] = g.reshape(cy.size, cx.size)
        return {"x": cx, "y": cy, "grids": grids, "is_lattice": True}

    # Scattered vertices: bin-average onto a grid of comparable density, then fill empty bins
    side = int(max(8, min(4096, round(math.sqrt(n)))))
    gx = np.linspace(float(x.min()), float(x.max()), side)
    gy = np.linspace(float(y.min()), float(y.max()), side)
    bx = np.clip(np.round((x - gx[0]) / max(1e-12, gx[1] - gx[0])).astype(np.int64), 0, side - 1)
    by = np.clip(np.round((y - gy[0]) / max(1e-12, gy[1] - gy[0])).astype(np.int64), 0, side - 1)
    flat = by * side + bx
    counts = np.bincount(flat, minlength=side * side).astype(np.float64)
    valid = (counts > 0).reshape(side, side)
    for name, vals in fields.items():
        sums = np.bincount(flat, weights=np.asarray(vals, dtype=np.float64).ravel(), minlength=side * side)
        mean = np.divide(sums, counts, out=np.zeros_like(sums), where=counts > 0).reshape(side, side)
        grids[name] = _fill_holes(mean, valid)
    return {"x": gx, "y": gy, "grids": grids, "is_lattice": False}


def _bilinear_weights(axis: np.ndarray, targets: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    i1 = np.clip(np.searchsorted(axis, targets, side="right"), 1, axis.size - 1)
    i0 = i1 - 1
    t = np.clip((targets - axis[i0]) / np.maximum(axis[i1] - axis[i0], 1e-12), 0.0, 1.0)
    return i0, i1, t


def sample_lattice_bilinear(lattice: dict[str, Any], name: str, xs: Any, ys: Any) -> np.ndarray:
    """Bilinearly sample lattice field ``name`` at arbitrary world XY points (clamped to the lattice bounds)."""
    ax, ay = lattice["x"], lattice["y"]
    g = lattice["grids"][name]
    px = np.clip(np.asarray(xs, dtype=np.float64), ax[0], ax[-1])
    py = np.clip(np.asarray(ys, dtype=np.float64), ay[0], ay[-1])
    x0, x1, tx = _bilinear_weights(ax, px)
    y0, y1, ty = _bilinear_weights(ay, py)
    top = g[y0, x0] * (1.0 - tx) + g[y0, x1] * tx
    bot = g[y1, x0] * (1.0 - tx) + g[y1, x1] * tx
    return top * (1.0 - ty) + bot * ty


def ue5_grid_axes(resolution: int, x_min: float, x_max: float, y_min: float, y_max: float) -> tuple[np.ndarray, np.ndarray]:
    """World X per image column and world Y per image row (row 0 = y_max: top-left origin, UE +Y = Blender -Y)."""
    res = int(resolution)
    cols = np.linspace(float(x_min), float(x_max), res)
    rows = np.linspace(float(y_max), float(y_min), res)
    return cols, rows


def _axis_is_uniform(axis: np.ndarray) -> bool:
    if axis.size < 4:
        return False
    d = np.diff(axis)
    return bool(np.all(d > 0) and np.allclose(d, d.mean(), rtol=1e-3, atol=1e-9))


def lattice_is_uniform(lattice: dict[str, Any]) -> bool:
    """True when both lattice axes are evenly spaced (required for Catmull-Rom resampling)."""
    return _axis_is_uniform(lattice["x"]) and _axis_is_uniform(lattice["y"])


def _catmull_rom_taps(axis: np.ndarray, targets: np.ndarray) -> tuple[list[np.ndarray], list[np.ndarray]]:
    """Indices & weights of the 4 Catmull-Rom taps per target on a uniform axis.

    Indices address a grid padded by one linearly-extrapolated ghost sample on each side (see _pad_linear), so the
    filter stays exact for linear slopes right up to the borders.
    """
    u = (np.clip(targets, axis[0], axis[-1]) - axis[0]) / ((axis[-1] - axis[0]) / (axis.size - 1))
    i = np.clip(np.floor(u).astype(np.int64), 0, axis.size - 2)
    t = u - i
    t2, t3 = t * t, t * t * t
    weights = [
        0.5 * (-t3 + 2.0 * t2 - t),
        0.5 * (3.0 * t3 - 5.0 * t2 + 2.0),
        0.5 * (-3.0 * t3 + 4.0 * t2 + t),
        0.5 * (t3 - t2),
    ]
    idx = [i + k + 1 for k in (-1, 0, 1, 2)]  # +1: offset into the ghost-padded grid
    return idx, weights


def _pad_linear(g: np.ndarray) -> np.ndarray:
    """Pad a 2D grid by one ghost row/column per side, linearly extrapolated from the two nearest samples."""
    gp = np.pad(np.asarray(g, dtype=np.float64), 1, mode="edge")
    gp[0, :] = 2.0 * gp[1, :] - gp[2, :]
    gp[-1, :] = 2.0 * gp[-2, :] - gp[-3, :]
    gp[:, 0] = 2.0 * gp[:, 1] - gp[:, 2]
    gp[:, -1] = 2.0 * gp[:, -2] - gp[:, -3]
    return gp


def resample_lattice_to_ue5_grid(
    lattice: dict[str, Any],
    resolution: int,
    bounds: tuple[float, float, float, float],
    names: Iterable[str] | None = None,
    cubic_names: Iterable[str] = (),
) -> dict[str, np.ndarray]:
    """Resample lattice fields onto a ``resolution``^2 top-left-origin image grid over (x0, x1, y0, y1).

    Fields are bilinear by default; fields in ``cubic_names`` use separable Catmull-Rom (C1-smooth, interpolating)
    when the lattice is uniform, so heavily upsampled heightmaps don't show the source mesh's quad facets.
    """
    x_min, x_max, y_min, y_max = bounds
    cols, rows = ue5_grid_axes(resolution, x_min, x_max, y_min, y_max)
    ax, ay = lattice["x"], lattice["y"]
    x0, x1, tx = _bilinear_weights(ax, np.clip(cols, ax[0], ax[-1]))
    y0, y1, ty = _bilinear_weights(ay, np.clip(rows, ay[0], ay[-1]))
    tx2 = tx[None, :]
    ty2 = ty[:, None]
    cubic = set(cubic_names) if lattice_is_uniform(lattice) else set()
    if cubic:
        cx_idx, cx_w = _catmull_rom_taps(ax, cols)
        cy_idx, cy_w = _catmull_rom_taps(ay, rows)
    out: dict[str, np.ndarray] = {}
    for name in names if names is not None else lattice["grids"].keys():
        g = lattice["grids"][name]
        if name in cubic:
            gp = _pad_linear(g)
            along_x = sum(w[None, :] * gp[:, i] for i, w in zip(cx_idx, cx_w))
            out[name] = sum(w[:, None] * along_x[i, :] for i, w in zip(cy_idx, cy_w))
            continue
        top = g[np.ix_(y0, x0)] * (1.0 - tx2) + g[np.ix_(y0, x1)] * tx2
        bot = g[np.ix_(y1, x0)] * (1.0 - tx2) + g[np.ix_(y1, x1)] * tx2
        out[name] = top * (1.0 - ty2) + bot * ty2
    return out
