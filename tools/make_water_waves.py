"""Generate the tileable wave normal map used by the Unreal water material.

    python tools/make_water_waves.py   -> ai_biome_composer/export/water_waves_normal.png

A random sea built from a wind-wave spectrum on a periodic grid, so it repeats without a seam. Being a
texture (not shader noise) it has mip levels, which is what keeps distant water from turning into grain.
"""

from __future__ import annotations

import struct
import zlib
from pathlib import Path

import numpy as np

SIZE = 512
OUT = Path(__file__).resolve().parents[1] / "ai_biome_composer" / "export" / "water_waves_normal.png"


def wave_normals(size: int = SIZE, seed: int = 7, rms_slope: float = 0.22) -> np.ndarray:
    """(size, size, 3) unit normals of a seamless wind-ruffled surface."""
    rng = np.random.default_rng(seed)
    k = np.fft.fftfreq(size) * size  # cycles per tile
    kx, ky = np.meshgrid(k, k)
    mag = np.hypot(kx, ky)
    safe = np.maximum(mag, 1e-6)
    # Energy peaks at ~9 waves per tile, falls off steeply, and is cut before single-pixel ripples.
    amp = np.exp(-0.6 * (9.0 / safe) ** 2) * safe ** -2.5 * np.exp(-((mag / (size * 0.11)) ** 2))
    amp *= 0.35 + 0.65 * (kx * 0.92 + ky * 0.39) ** 2 / safe ** 2  # crests mostly line up across the wind
    amp[0, 0] = 0.0
    spectrum = amp * np.exp(2j * np.pi * rng.random((size, size)))
    dx = np.real(np.fft.ifft2(1j * kx * spectrum))
    dy = np.real(np.fft.ifft2(1j * ky * spectrum))
    scale = rms_slope / np.sqrt(np.mean(dx * dx + dy * dy))
    normal = np.dstack([-dx * scale, -dy * scale, np.ones_like(dx)])
    return normal / np.linalg.norm(normal, axis=2, keepdims=True)


def write_rgb_png(path: Path, rgb: np.ndarray) -> None:
    h, w, _ = rgb.shape
    raw = b"".join(b"\x00" + row.tobytes() for row in rgb)

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
                     + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


if __name__ == "__main__":
    write_rgb_png(OUT, np.round((wave_normals() * 0.5 + 0.5) * 255.0).astype(np.uint8))
    print(f"Wrote {OUT} ({OUT.stat().st_size // 1024} KB)")
