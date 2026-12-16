"""Noise without a visible grid. Pure NumPy."""

from __future__ import annotations

import math

import numpy as np


def gradient_noise(x: np.ndarray, y: np.ndarray, seed: int) -> np.ndarray:
    ix, iy = np.floor(x).astype(np.int64), np.floor(y).astype(np.int64)
    fx, fy = x - ix, y - iy
    u, v = (t * t * t * (t * (t * 6.0 - 15.0) + 10.0) for t in (fx, fy))

    def corner(dx: int, dy: int) -> np.ndarray:
        h = ((ix + dx) * 374761393 + (iy + dy) * 668265263 + int(seed) * 1442695041) & 0xFFFFFFFF
        h = (h ^ (h >> 13)) * 1274126177 & 0xFFFFFFFF
        turn = ((h ^ (h >> 16)) & 1023) * (2.0 * math.pi / 1024.0)
        return np.cos(turn) * (fx - dx) + np.sin(turn) * (fy - dy)

    low = corner(0, 0) * (1 - u) + corner(1, 0) * u
    return low * (1 - v) + (corner(0, 1) * (1 - u) + corner(1, 1) * u) * v


def turned_fbm(x: np.ndarray, y: np.ndarray, *, octaves: int = 5, gain: float = 0.5, seed: int = 42,
               ridged: bool = False, lacunarity: float = 2.05) -> np.ndarray:
    """Layered noise in about 0..1. Each layer is turned, so no grid shows through from above."""
    total, amp, norm = np.zeros_like(x, dtype=np.float64), 1.0, 0.0
    for i in range(octaves):
        n = gradient_noise(x + i * 17.3, y - i * 11.7, seed + i * 97)
        total += amp * ((1.0 - np.minimum(np.abs(n) * 1.9, 1.0)) ** 2 if ridged else 0.5 + 0.85 * n)
        norm += amp
        amp *= gain
        x, y = lacunarity * (0.8 * x - 0.6 * y), lacunarity * (0.6 * x + 0.8 * y)
    return np.clip(total / norm, 0.0, 1.0)
