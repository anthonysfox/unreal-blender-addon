"""Public material-builder facade re-exporting terrain, prop, PBR-sampling, and scan-calibration shaders."""

from __future__ import annotations

from ...core.ecology_rules import _VEGETATED_GROUNDCOVER_STYLES, get_biome_weathering_profile
from .pbr_sampling import _build_box_pbr_sample, _build_uv_pbr_sample, _load_image_cached
from .prop_shaders import (
    _make_prop_shader,
    build_dry_stone_material,
    build_grass_material,
    build_groundcover_materials,
    build_herb_material,
    build_prop_materials,
    build_shore_rock_material,
    build_twig_material,
)
from .scan_calibration import calibrate_imported_scan_materials
from .terrain_shader import (
    build_distant_horizon_material,
    build_surface_plane_material,
    build_terrain_material,
)

__all__ = [
    "_VEGETATED_GROUNDCOVER_STYLES",
    "_build_box_pbr_sample",
    "_build_uv_pbr_sample",
    "_load_image_cached",
    "_make_prop_shader",
    "build_distant_horizon_material",
    "build_dry_stone_material",
    "build_grass_material",
    "build_groundcover_materials",
    "build_herb_material",
    "build_prop_materials",
    "build_shore_rock_material",
    "build_surface_plane_material",
    "build_terrain_material",
    "build_twig_material",
    "calibrate_imported_scan_materials",
    "get_biome_weathering_profile",
]
