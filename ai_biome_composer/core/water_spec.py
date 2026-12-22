"""Biome-agnostic hydrology & water data model (pure Python stdlib, zero external dependencies)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

VALID_WATER_KINDS = ("none", "stream", "pond")


def _clamp(value: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, float(value)))


def _clamp_rgb(values: Any, default: tuple[float, float, float]) -> tuple[float, float, float]:
    try:
        seq = tuple(float(v) for v in values)
        if len(seq) >= 3:
            return (_clamp(seq[0], 0.0, 1.0), _clamp(seq[1], 0.0, 1.0), _clamp(seq[2], 0.0, 1.0))
    except (TypeError, ValueError):
        pass
    return default


def _clamp_pair(values: Any, default: tuple[float, float], lo: float, hi: float) -> tuple[float, float]:
    try:
        seq = tuple(float(v) for v in values)
        if len(seq) >= 2:
            return (_clamp(seq[0], lo, hi), _clamp(seq[1], lo, hi))
    except (TypeError, ValueError):
        pass
    return default


@dataclass
class WaterSpec:
    """Reusable specification for streams, creeks, or ponds across any biome."""

    kind: str = "none"
    width_m: float = 4.2
    depth_m: float = 0.55
    meander_amplitude_m: float = 7.0
    meander_wavelength_m: float = 105.0
    seed: int = 50501
    bank_slope: float = 0.42
    water_tint: tuple[float, float, float] = (0.008, 0.028, 0.024)
    turbidity: float = 0.68
    flow_speed_cm_s: float = 28.0
    water_surface_offset_m: float = 0.16
    wet_band_m: float = 0.85
    bank_margin_m: tuple[float, float] = (1.0, 3.5)
    offset_xy_m: tuple[float, float] = (0.0, -24.0)
    angle_deg: float = 6.0
    max_cut_m: float = 3.0   # deepest excavation before the export and validation warn

    def __post_init__(self) -> None:
        kind = str(self.kind or "none").strip().lower()
        if kind not in VALID_WATER_KINDS:
            raise ValueError(f"WaterSpec.kind must be one of {VALID_WATER_KINDS}, got {self.kind!r}")
        self.kind = kind
        self.width_m = _clamp(self.width_m, 0.5, 120.0)
        self.depth_m = _clamp(self.depth_m, 0.1, 20.0)
        self.meander_amplitude_m = _clamp(self.meander_amplitude_m, 0.0, 80.0)
        self.meander_wavelength_m = _clamp(self.meander_wavelength_m, 10.0, 500.0)
        self.seed = int(self.seed)
        self.bank_slope = _clamp(self.bank_slope, 0.1, 3.0)
        self.water_tint = _clamp_rgb(self.water_tint, (0.008, 0.028, 0.024))
        self.turbidity = _clamp(self.turbidity, 0.05, 1.0)
        self.flow_speed_cm_s = _clamp(self.flow_speed_cm_s, 0.0, 250.0)
        self.water_surface_offset_m = _clamp(self.water_surface_offset_m, 0.02, max(0.05, self.depth_m * 0.65))
        self.wet_band_m = _clamp(self.wet_band_m, 0.2, 3.0)
        lo, hi = _clamp_pair(self.bank_margin_m, (1.0, 3.5), 0.2, 20.0)
        self.bank_margin_m = (min(lo, hi), max(lo, hi))
        self.offset_xy_m = _clamp_pair(self.offset_xy_m, (0.0, -24.0), -1000.0, 1000.0)
        self.angle_deg = float(self.angle_deg)
        self.max_cut_m = _clamp(self.max_cut_m, 0.2, 40.0)

    @property
    def is_active(self) -> bool:
        return self.kind != "none"

    @property
    def half_width_m(self) -> float:
        return self.width_m * 0.5

    @property
    def bank_shoulder_m(self) -> float:
        """Horizontal transition width from wet channel edge to undisturbed bank."""
        return max(0.8, self.depth_m / max(self.bank_slope, 0.1))

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "width_m": round(self.width_m, 4),
            "depth_m": round(self.depth_m, 4),
            "meander_amplitude_m": round(self.meander_amplitude_m, 4),
            "meander_wavelength_m": round(self.meander_wavelength_m, 4),
            "seed": self.seed,
            "bank_slope": round(self.bank_slope, 4),
            "water_tint": [round(c, 5) for c in self.water_tint],
            "turbidity": round(self.turbidity, 4),
            "flow_speed_cm_s": round(self.flow_speed_cm_s, 4),
            "water_surface_offset_m": round(self.water_surface_offset_m, 4),
            "wet_band_m": round(self.wet_band_m, 4),
            "bank_margin_m": [round(v, 4) for v in self.bank_margin_m],
            "offset_xy_m": [round(v, 4) for v in self.offset_xy_m],
            "angle_deg": round(self.angle_deg, 4),
            "max_cut_m": round(self.max_cut_m, 4),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any] | Any | None) -> WaterSpec:
        if not data:
            return cls(kind="none")
        if isinstance(data, cls):
            return cls(**data.to_dict())
        if hasattr(data, "to_dict") and callable(data.to_dict):
            data = data.to_dict()
        return cls(
            kind=data.get("kind", "none"),
            width_m=data.get("width_m", 4.2),
            depth_m=data.get("depth_m", 0.55),
            meander_amplitude_m=data.get("meander_amplitude_m", 7.0),
            meander_wavelength_m=data.get("meander_wavelength_m", 105.0),
            seed=data.get("seed", 50501),
            bank_slope=data.get("bank_slope", 0.42),
            water_tint=tuple(data.get("water_tint", (0.008, 0.028, 0.024))),
            turbidity=data.get("turbidity", 0.68),
            flow_speed_cm_s=data.get("flow_speed_cm_s", 28.0),
            water_surface_offset_m=data.get("water_surface_offset_m", 0.16),
            wet_band_m=data.get("wet_band_m", 0.85),
            bank_margin_m=tuple(data.get("bank_margin_m", (1.0, 3.5))),
            offset_xy_m=tuple(data.get("offset_xy_m", (0.0, -24.0))),
            angle_deg=data.get("angle_deg", 6.0),
            max_cut_m=data.get("max_cut_m", 3.0),
        )


# Default Phase 4E woodland creek meandering gently along the southern edge of the reference clearing.
REFERENCE_WOODLAND_STREAM = WaterSpec(
    # Route chosen on the seed 50501 terrain for the least digging while passing the clearing edge.
    kind="stream",
    width_m=4.2,
    depth_m=0.68,
    meander_amplitude_m=6.5,
    meander_wavelength_m=105.0,
    seed=50501,
    bank_slope=0.3,
    water_tint=(0.018, 0.019, 0.008),
    max_cut_m=3.5,
    turbidity=0.78,
    flow_speed_cm_s=28.0,
    water_surface_offset_m=0.12,
    wet_band_m=0.85,
    bank_margin_m=(1.0, 3.5),
    offset_xy_m=(-20.0, -42.0),
    angle_deg=30.0,
)
