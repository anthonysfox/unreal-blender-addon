"""Blender-free UE5 Landscape & Mask Pack generator (pure Python + NumPy, zero bpy imports)."""

from __future__ import annotations

import argparse
import json
import math
import os
import shutil
import sys
from pathlib import Path
from typing import Any

import numpy as np

from ..core.ai_client import generate_biome_spec, revise_biome_spec
from ..core.biome_rules import match_biome_id
from ..core.presets import BUILTIN_PRESETS, get_builtin_preset
from ..core.schema import BiomeSpec
from ..core.surroundings import (
    build_surroundings,
    carve_creek_into_surroundings,
    encode_surroundings,
    sample_near_height_ue,
    tree_spots,
)
from ..core.terrain_heightfield import generate_biome_heightfield
from ..core.water_spec import WaterSpec
from . import ue5_environment as env
from .ue5_water import carve_creek_into_heightfield, extend_creek_path, generate_creek_path, point_to_creek_distance
from .ue5_format import (
    UE5_DEFAULT_RESOLUTION,
    blender_camera_vectors_to_ue5_rotator,
    blender_to_ue5_location,
    build_source_lattice,
    compute_ue5_landscape_settings,
    encode_heightmap_uint16,
    encode_mask_uint8,
    horizontal_fov_deg,
    resample_lattice_to_ue5_grid,
    slope_degrees_from_heightfield,
    slugify_biome_name,
    validate_ue5_resolution,
    write_png_gray,
)

PACK_FORMAT = "ai_biome_composer.ue5_landscape_pack"
PACK_VERSION = 1
SLOPE_MASK_MAX_DEG = 90.0

_EXPORT_DIR = Path(__file__).resolve().parent
UE_SCRIPTS: tuple[tuple[str, str, str], ...] = (
    ("ue5_import.py", "import_to_unreal.py", "unreal_import_script"),
    ("ue5_landscape_material.py", "ue5_landscape_material.py", "unreal_material_script"),
    ("ue5_lighting.py", "ue5_lighting.py", "unreal_lighting_script"),
    ("ue5_water.py", "ue5_water.py", "unreal_water_script"),
    ("water_waves_normal.png", "water_waves_normal.png", "unreal_water_waves"),
    ("ue5_surroundings.py", "ue5_surroundings.py", "unreal_surroundings_script"),
)


def _sample_z_bilinear(hf: dict[str, Any], x: float, y: float) -> float:
    xs = hf["xs"]
    ys = hf["ys"]
    z = hf["z"]
    cx = float(np.clip(x, xs[0], xs[-1]))
    cy = float(np.clip(y, ys[-1], ys[0]))
    ix1 = int(np.clip(np.searchsorted(xs, cx, side="right"), 1, len(xs) - 1))
    ix0 = ix1 - 1
    tx = (cx - xs[ix0]) / max(xs[ix1] - xs[ix0], 1e-9)
    # ys is descending (row 0 = y_max)
    ys_asc = ys[::-1]
    iy1_asc = int(np.clip(np.searchsorted(ys_asc, cy, side="right"), 1, len(ys) - 1))
    iy0_asc = iy1_asc - 1
    ty = (cy - ys_asc[iy0_asc]) / max(ys_asc[iy1_asc] - ys_asc[iy0_asc], 1e-9)
    r0 = len(ys) - 1 - iy0_asc
    r1 = len(ys) - 1 - iy1_asc
    z0 = z[r0, ix0] * (1.0 - tx) + z[r0, ix1] * tx
    z1 = z[r1, ix0] * (1.0 - tx) + z[r1, ix1] * tx
    return float(z0 * (1.0 - ty) + z1 * ty)


def _derive_camera(spec: BiomeSpec, hf: dict[str, Any]) -> dict[str, Any]:
    half = float(spec.terrain.size) * 0.5
    comp = spec.composition
    ex = float(comp.camera_approach_xy[0]) * half
    ey = float(comp.camera_approach_xy[1]) * half
    tx = float(comp.focal_point_xy[0]) * half
    ty = float(comp.focal_point_xy[1]) * half
    if abs(ex - tx) < 6.0 and abs(ey - ty) < 6.0:
        ex, ey = -half * 0.38, -half * 0.38

    ez = _sample_z_bilinear(hf, ex, ey) + (7.5 if comp.camera_style == "OVERLOOK" else 2.2)
    water_z = hf.get("water_level_z")
    if water_z is not None:
        ez = max(ez, float(water_z) + 1.8)
    tz = _sample_z_bilinear(hf, tx, ty) + 1.6

    dx, dy, dz = tx - ex, ty - ey, tz - ez
    mag = max(1e-6, math.sqrt(dx * dx + dy * dy + dz * dz))
    fwd = (dx / mag, dy / mag, dz / mag)
    # Orthogonal world-up projected onto camera plane
    up = (0.0, 0.0, 1.0)
    if abs(fwd[2]) > 0.98:
        up = (0.0, 1.0, 0.0)
    lens = float(spec.camera_focal_length or 36.0)
    return {
        "name": "AI_Biome_Hero_Cam",
        "location_blender_m": [ex, ey, ez],
        "location_ue_cm": blender_to_ue5_location((ex, ey, ez)),
        "rotation_ue_deg": blender_camera_vectors_to_ue5_rotator(fwd, up),
        "focal_length_mm": lens,
        "sensor_width_mm": 36.0,
        "sensor_height_mm": 24.0,
        "horizontal_fov_deg": horizontal_fov_deg(lens, 36.0),
        "dof": {"enabled": False, "focus_distance_cm": mag * 100.0, "aperture_fstop": 5.6},
    }


def _build_splines_payload(spec: BiomeSpec, hf: dict[str, Any]) -> list[dict[str, Any]]:
    half = float(spec.terrain.size) * 0.5
    out: list[dict[str, Any]] = []
    for idx, sp in enumerate(spec.splines):
        pts_bl = []
        for px, py in sp.points_xy:
            wx, wy = float(px) * half, float(py) * half
            pts_bl.append([wx, wy, _sample_z_bilinear(hf, wx, wy)])
        if not pts_bl:
            continue
        out.append({
            "name": f"AI_Biome_Spline_{sp.role.title()}_{idx}",
            "role": sp.role,
            "closed": False,
            "width_m": float(sp.width_m),
            "carve_depth_m": float(sp.carve_depth),
            "control_points_blender_m": pts_bl,
            "control_points_ue_cm": [blender_to_ue5_location(p) for p in pts_bl],
            "samples_on_terrain_blender_m": pts_bl,
            "samples_on_terrain_ue_cm": [blender_to_ue5_location(p) for p in pts_bl],
        })
    return out


def _build_clearing_payload(spec: BiomeSpec, hf: dict[str, Any]) -> dict[str, Any] | None:
    half = float(spec.terrain.size) * 0.5
    for z in spec.zones:
        if z.role == "HERO_CLEARING":
            cx, cy = float(z.center_xy[0]) * half, float(z.center_xy[1]) * half
            centre = [cx, cy, _sample_z_bilinear(hf, cx, cy)]
            return {
                "center_blender_m": centre,
                "center_ue_cm": blender_to_ue5_location(centre),
                "radius_m": float(z.radius_m),
                "radius_cm": float(z.radius_m) * 100.0,
            }
    return None


def export_native_ue5_pack(
    spec: BiomeSpec,
    output_dir: str | Path,
    *,
    resolution: int = UE5_DEFAULT_RESOLUTION,
    performance_tier: str = "BALANCED",
    water_spec: WaterSpec | dict[str, Any] | None = None,
    avoid_points_m: tuple[tuple[float, float, float], ...] | list[tuple[float, float, float]] = (),
    surroundings: bool = True,
    environment_mode: str | None = None,
    natural_reaches: bool = False,
) -> dict[str, Any]:
    """Generate and write a complete UE5 Landscape & Mask pack directly in Python/NumPy without Blender."""
    if environment_mode is not None:
        surroundings = env.environment_mode({"environment_mode": environment_mode}) == env.FULL
    res = validate_ue5_resolution(resolution)
    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    hf = generate_biome_heightfield(spec, performance_tier=performance_tier)
    stream_meta: dict[str, Any] | None = None
    ws = WaterSpec.from_dict(water_spec) if water_spec is not None else WaterSpec(kind="none")
    if ws.is_active:
        creek_path = generate_creek_path(ws, float(spec.terrain.size), avoid_points_m=avoid_points_m)
        carved = carve_creek_into_heightfield(hf["xs"], hf["ys"], hf["z"], ws, creek_path, ys_is_blender=True)
        hf["z"] = carved["z"]
        hf["masks"]["water_proximity"] = carved["water_proximity"]
        hf["masks"]["shoreline"] = np.maximum(hf["masks"]["shoreline"], carved["water_proximity"])
        stream_meta = {
            "spec": ws.to_dict(),
            "creek_path": carved["creek_path"],   # oriented downstream, with bank widths
            "max_cut_m": carved["max_cut_m"],
            "cut_exceeded": carved["cut_exceeded"],
            "water_z_samples_m": carved["water_z_samples_m"],
            "mean_water_z_m": carved["mean_water_z_m"],
        }
    gx, gy = np.meshgrid(hf["xs"], hf["ys"])
    fields = {"z": hf["z"], **hf["masks"]}
    lattice = build_source_lattice(gx.ravel(), gy.ravel(), {k: v.ravel() for k, v in fields.items()})

    x_min, x_max, y_min, y_max = hf["x_min"], hf["x_max"], hf["y_min"], hf["y_max"]
    grids = resample_lattice_to_ue5_grid(lattice, res, (x_min, x_max, y_min, y_max), cubic_names=("z",))
    z_grid = grids["z"]
    z_min, z_max = float(z_grid.min()), float(z_grid.max())
    water_z = hf["water_level_z"]
    settings = compute_ue5_landscape_settings(res, x_min, x_max, y_min, y_max, z_min, z_max, water_level_z=water_z)

    files: dict[str, str] = {}
    heightmap_path = out_dir / "heightmap.png"
    write_png_gray(heightmap_path, encode_heightmap_uint16(z_grid, z_min, z_max), 16)
    files["heightmap"] = heightmap_path.name

    cell_x = (x_max - x_min) / (res - 1)
    cell_y = (y_max - y_min) / (res - 1)
    masks_meta: dict[str, Any] = {}
    mask_stems = ["path", "shoreline", "clearing", "slope", "moisture", "flow", "talus", "wear", "curvature"]
    if "water_proximity" in grids:
        mask_stems.append("water_proximity")
    for stem in mask_stems:
        if stem == "slope":
            mask = np.clip(slope_degrees_from_heightfield(z_grid, cell_x, cell_y) / SLOPE_MASK_MAX_DEG, 0.0, 1.0)
        else:
            mask = grids.get(stem, np.zeros_like(z_grid))
        mask_path = out_dir / f"mask_{stem}.png"
        write_png_gray(mask_path, encode_mask_uint8(mask), 8)
        files[f"mask_{stem}"] = mask_path.name
        masks_meta[stem] = {"file": mask_path.name, "bit_depth": 8, "source_present": True}

    hills = build_surroundings(spec, z_grid, water_z) if surroundings else None
    if surroundings and environment_mode == env.FULL and hills is None:
        raise ValueError("full_environment requires surrounding terrain")
    if hills is not None and stream_meta is not None:
        ext = extend_creek_path(
            stream_meta["creek_path"],
            ws,
            stream_meta["water_z_samples_m"],
            lambda x_ue, y_ue: sample_near_height_ue(hills["near"], x_ue, y_ue),
            natural_reaches=natural_reaches and environment_mode == env.FULL,
        )
        hills = carve_creek_into_surroundings(
            hills,
            ext["creek_path"],
            ext["water_z_samples_m"],
            ws.depth_m,
            ws.water_surface_offset_m,
            float(spec.terrain.size) * 0.5,
            z_grid,
        )
        stream_meta["extended_creek_path"] = ext["creek_path"]
        stream_meta["extended_water_z_samples_m"] = ext["water_z_samples_m"]
    if hills is not None:
        trees = tree_spots(spec, hills, water_z)
        if environment_mode == env.FULL:
            # Square exclusion also protects corners and the creek mouths. Leave a canopy buffer.
            trees = trees[np.max(np.abs(trees[:, :2]), axis=1) > spec.terrain.size / 2 + 10.0]
            if stream_meta is not None and stream_meta.get("extended_creek_path") and len(trees):
                ext_pts = stream_meta["extended_creek_path"]["points_m"]
                ext_hws = stream_meta["extended_creek_path"]["half_widths_m"]
                ext_sh = stream_meta["extended_creek_path"].get("shoulders_m") or [ws.bank_shoulder_m] * len(ext_pts)
                keep = []
                for row in trees:
                    # trees[:, 1] is Blender Y; creek_path is Unreal Y (-Blender Y).
                    d_m, seg_i, _ = point_to_creek_distance(float(row[0]), -float(row[1]), ext_pts)
                    keep.append(d_m > ext_hws[seg_i] + ext_sh[seg_i] + 3.5)
                trees = trees[np.asarray(keep, dtype=bool)]
            if not len(trees):
                raise ValueError("full_environment requires surrounding woodland")
        hills_path = out_dir / "surroundings.bin"
        hills_path.write_bytes(encode_surroundings(hills, trees))
        files["surroundings"] = hills_path.name

    spec_dict = spec.to_dict()
    spec_path = out_dir / "biome_spec.json"
    spec_path.write_text(json.dumps(spec_dict, indent=2), encoding="utf-8")
    files["biome_spec"] = spec_path.name

    layout = {
        "format": PACK_FORMAT,
        "version": PACK_VERSION,
        "biome_name": spec.biome_name,
        "biome_id": spec.biome_id or match_biome_id(spec),
        "generator": "ue5_native_pack",
        "landscape": settings,
        "heightmap": {"file": heightmap_path.name, "bit_depth": 16, "color_type": "grayscale"},
        "masks": masks_meta,
        "water": None if water_z is None else {
            "type": spec.atmosphere.water_type,
            "level_z_m": float(water_z),
            "level_z_cm": float(water_z) * 100.0,
        },
        "stream": stream_meta,
        "height_samples": _height_samples(z_grid, x_min, x_max, y_min, y_max),
        "surroundings": None if hills is None else {"file": "surroundings.bin"},
        "splines": _build_splines_payload(spec, hf),
        "hero_clearing": _build_clearing_payload(spec, hf),
        "camera": _derive_camera(spec, hf),
        "biome_spec": spec_dict,
    }
    if environment_mode is not None:
        layout["environment_mode"] = environment_mode
    layout_path = out_dir / "layout.json"
    layout_path.write_text(json.dumps(layout, indent=2), encoding="utf-8")
    files["layout"] = layout_path.name

    for src_name, dst_name, key in UE_SCRIPTS:
        dst = out_dir / dst_name
        shutil.copyfile(_EXPORT_DIR / src_name, dst)
        files[key] = dst.name

    return {"output_dir": str(out_dir), "files": files, "landscape": settings, "layout_path": str(layout_path)}


def _height_samples(z_grid: Any, x_min: float, x_max: float, y_min: float, y_max: float,
                    count: int = 9) -> list[list[float]]:
    """``[x_m, y_m (Unreal, +Y south), z_m]`` at evenly spread heightmap vertices, to check the built terrain."""
    res = z_grid.shape[0]
    xs, rows = np.linspace(x_min, x_max, res), np.linspace(y_max, y_min, res)
    picks = [int(round(i)) for i in np.linspace(0, res - 1, count)]
    return [[round(float(xs[c]), 4), round(float(-rows[r]), 4), round(float(z_grid[r, c]), 4)]
            for r in picks for c in picks]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Generate a UE5 Landscape & Mask pack without Blender.")
    src = parser.add_mutually_exclusive_group(required=True)
    src.add_argument("--preset", choices=sorted(BUILTIN_PRESETS.keys()), help="Built-in biome preset key")
    src.add_argument("--spec", help="Path to a BiomeSpec JSON file")
    src.add_argument("--prompt", help="Natural-language biome prompt (requires AI_BIOME_API_KEY / --api-key)")
    parser.add_argument("--out", required=True, help="Output root directory for the UE5 pack")
    parser.add_argument("--res", type=int, default=UE5_DEFAULT_RESOLUTION, choices=(505, 1009, 2017))
    parser.add_argument("--tier", default="BALANCED", choices=("FAST", "BALANCED", "CINEMATIC"))
    parser.add_argument("--api-key", default=os.environ.get("AI_BIOME_API_KEY", ""))
    parser.add_argument("--seed", type=int, help="Use this terrain seed instead of the spec's own")
    parser.add_argument("--change", help="With --spec: ask the AI to change the biome this way first")
    parser.add_argument("--size", type=float, help="Override terrain size in meters (e.g. 1000 for 1 km)")
    parser.add_argument("--pack-options", default="", help="JSON: water_spec, avoid_points_m, surroundings")
    args = parser.parse_args(argv)
    if args.change and not args.spec:
        parser.error("--change needs --spec")

    if args.preset:
        spec = get_builtin_preset(args.preset)
    elif args.spec:
        spec = BiomeSpec.from_dict(json.loads(Path(args.spec).read_text(encoding="utf-8")))
    else:
        spec = generate_biome_spec(args.prompt, api_key=args.api_key)

    if args.change:
        spec = revise_biome_spec(spec, args.change, api_key=args.api_key)
    if args.seed is not None:
        spec.terrain.seed = max(0, min(99999, args.seed))
    if args.size is not None and args.size > 0:
        old_size = float(spec.terrain.size) or 160.0
        new_size = max(80.0, min(8000.0, float(args.size)))
        spec.terrain.size = new_size
        # Scale vertical relief gently (sqrt ratio) so 1 km valleys keep natural ridges
        if new_size > old_size:
            relief_scale = (new_size / old_size) ** 0.5
            for attr in ("max_height", "height_scale", "elevation_range", "max_elevation", "relief", "amplitude"):
                val = getattr(spec.terrain, attr, None)
                if isinstance(val, (int, float)) and val > 0:
                    setattr(spec.terrain, attr, float(val) * relief_scale)
                    break

    pack_dir = Path(args.out) / slugify_biome_name(spec.biome_name)
    options = json.loads(args.pack_options) if args.pack_options else {}
    summary = export_native_ue5_pack(spec, pack_dir, resolution=args.res, performance_tier=args.tier, **options)
    print(f"Exported native UE5 pack -> {summary['output_dir']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
