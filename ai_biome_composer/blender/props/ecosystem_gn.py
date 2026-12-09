"""Ecological prop orchestration and 4-tier cascading Geometry Nodes scatter graph for Blender 5.0-5.3+."""

from __future__ import annotations

import math
import random
from pathlib import Path
from typing import Any

import bpy
from mathutils import Matrix

from ...core.ecology_rules import (
    VEGETATED_GROUNDCOVER_STYLES,
    _VEGETATED_GROUNDCOVER_STYLES,
    compute_layer_effective_spacing,
    get_trunk_collar_asset_kinds,
    select_groundcover_scan_bucket,
)
from ..materials import (
    build_dry_stone_material,
    build_grass_material,
    build_groundcover_materials,
    build_herb_material,
    build_prop_materials,
    build_shore_rock_material,
    build_twig_material,
)
from ..node_graph import (
    NodeGraph,
    add_interface_socket,
    get_or_create_collection,
    get_socket,
    link_object_exclusively,
    set_enum_safe,
    set_modifier_input,
)
from .meshes import (
    _MESH_BUILDERS,
    _add_arching_frond,
    _add_base_rubble_skirt,
    _build_boulder_mesh,
    _build_fallen_log_mesh,
    _build_fallen_twig_mesh,
    _build_fern_rosette_mesh,
    _build_grass_tuft_mesh,
    _build_herb_cluster_mesh,
    _build_ice_crystal_mesh,
    _build_leaf_litter_mesh,
    _build_rock_spire_mesh,
    _build_ruin_pillar_mesh,
    _build_shore_rock_mesh,
    _build_shrub_mesh,
    _finalize_prop_mesh,
)
from .scan_importer import (
    import_polyhaven_model_into_collection as _import_polyhaven_model_into_collection,
    measure_collection_footprint_radius as _measure_collection_footprint_radius,
)
from ...core.schema import AtmosphereSpec, PropLayerSpec, TerrainMaterialSpec, get_performance_budget
from .tree_skin_gn import build_hybrid_tree_prototype


def build_prop_collection(
    layer: PropLayerSpec,
    parent_collection: bpy.types.Collection,
    style_mode: str = "PHOTOREAL",
    performance_tier: str = "BALANCED",
    downloaded_pbr: dict[str, dict[str, Path]] | None = None,
    downloaded_models: dict[str, tuple[str, Path]] | None = None,
    groundcover_style: str = "FOREST_MOSS_FERNS",
    terrain_mat_spec: TerrainMaterialSpec | None = None,
    prefix: str = "AI_Biome",
) -> bpy.types.Collection:
    """Populate prop collection using real Poly Haven 3D scans when available, or hero procedural props."""
    is_stylized = (style_mode or "PHOTOREAL").upper() == "STYLIZED"
    budget = get_performance_budget(performance_tier)
    variants = int(budget["prop_variants"])

    col_name = f"{prefix}_Props_{layer.name}"
    prop_col = get_or_create_collection(col_name, parent=parent_collection)
    prop_col.hide_viewport = True
    prop_col.hide_render = True

    if (
        not is_stylized
        and layer.polyhaven_model_id
        and downloaded_models
        and layer.polyhaven_model_id in downloaded_models
    ):
        target_h = 2.6 if layer.scatter_order == 1 else (1.35 if layer.archetype == "SHRUB" else (5.5 if layer.scatter_order == 2 else 1.25))
        if _import_polyhaven_model_into_collection(
            downloaded_models[layer.polyhaven_model_id],
            prop_col,
            target_height=target_h,
            terrain_mat_spec=terrain_mat_spec,
            is_wet_shore=(layer.placement_rule == "SHORELINE"),
        ):
            return prop_col

    mat_primary, mat_secondary = build_prop_materials(
        layer,
        prefix=prefix,
        style_mode=style_mode,
        downloaded_pbr=downloaded_pbr,
        groundcover_style=groundcover_style,
        terrain_mat_spec=terrain_mat_spec,
    )

    # Hybrid Space Colonization + Geometry Nodes tree generator for all tree archetypes!
    if layer.archetype in {"BROADLEAF_TREE", "CONIFER_TREE", "DEAD_TREE"}:
        sprig_col = get_or_create_collection(f"{prefix}_TreeSprigs", parent=parent_collection)
        sprig_col.hide_viewport = True
        sprig_col.hide_render = True
        foliage_kind = "conifer" if layer.archetype == "CONIFER_TREE" else "broadleaf"
        crown_shape = (layer.crown_shape or "").strip().upper()
        if not crown_shape:
            crown_shape = (
                "DEAD_SNAG"
                if layer.archetype == "DEAD_TREE"
                else ("CONIFER_SPIRE" if layer.archetype == "CONIFER_TREE" else "BROADLEAF_DOME")
            )

        for v_idx in range(variants):
            proto_seed = layer.seed * 31 + v_idx * 97 + 7
            proto_name = f"{col_name}_Var{v_idx + 1}"
            build_hybrid_tree_prototype(
                name=proto_name,
                crown_shape=crown_shape,
                seed=proto_seed,
                bark_mat=mat_primary,
                foliage_mat=mat_secondary,
                collection=prop_col,
                sprig_collection=sprig_col,
                foliage_kind=foliage_kind,
                is_stylized=is_stylized,
            )
        return prop_col

    builder = _MESH_BUILDERS.get(layer.archetype, _build_boulder_mesh)

    for v_idx in range(variants):
        rng = random.Random(layer.seed * 31 + v_idx * 97 + 7)
        mesh_name = f"{col_name}_Var{v_idx + 1}"
        # Pass materials directly so mesh.materials slots exist BEFORE bm.to_mesh() and polygon material_index assignment!
        mesh = builder(mesh_name, rng, is_stylized=is_stylized, materials=(mat_primary, mat_secondary))

        obj = bpy.data.objects.new(mesh_name, mesh)
        link_object_exclusively(obj, prop_col)

    return prop_col


def _build_aux_ecology_collections(
    terrain_mat_spec: TerrainMaterialSpec,
    parent_collection: bpy.types.Collection,
    groundcover_style: str = "FOREST_MOSS_FERNS",
    prop_layers: list[PropLayerSpec] | None = None,
    style_mode: str = "PHOTOREAL",
    downloaded_pbr: dict[str, dict[str, Path]] | None = None,
    downloaded_models: dict[str, tuple[str, Path]] | None = None,
    groundcover_model_ids: list[str] | None = None,
    has_liquid_water: bool = True,
    prefix: str = "AI_Biome",
) -> dict[str, bpy.types.Collection | None]:
    """Create multi-species shoreline, collar, and 3-patch ecological groundcover collections + Poly Haven 3D scans."""
    is_stylized = (style_mode or "PHOTOREAL").upper() == "STYLIZED"
    style_key = (groundcover_style or "FOREST_MOSS_FERNS").strip().upper()

    shore_rock_mat = build_shore_rock_material(
        terrain_mat_spec,
        style_mode=style_mode,
        downloaded_pbr=downloaded_pbr,
        prefix=f"{prefix}_Shore",
    )
    twig_mat = build_twig_material(
        terrain_mat_spec,
        style_mode=style_mode,
        downloaded_pbr=downloaded_pbr,
        groundcover_style=style_key,
        prefix=f"{prefix}_GC",
    )
    dry_stone_mat = build_dry_stone_material(
        terrain_mat_spec,
        style_mode=style_mode,
        downloaded_pbr=downloaded_pbr,
        groundcover_style=style_key,
        prefix=f"{prefix}_GC",
    )
    grass_mat = build_grass_material(
        terrain_mat_spec,
        style_mode=style_mode,
        prefix=f"{prefix}_GC",
    )
    herb_mat = build_herb_material(
        terrain_mat_spec,
        style_mode=style_mode,
        prefix=f"{prefix}_GC",
    )
    primary_gc_mat, secondary_gc_mat = build_groundcover_materials(
        terrain_mat_spec,
        groundcover_style=style_key,
        prop_layers=prop_layers,
        style_mode=style_mode,
        downloaded_pbr=downloaded_pbr,
        prefix=f"{prefix}_GC",
    )

    # 1. Angular craggy wet shoreline rocks + waterline gravel (only built when liquid water is active)
    shore_col: bpy.types.Collection | None = None
    shore_gravel_col: bpy.types.Collection | None = None
    if has_liquid_water:
        shore_col = get_or_create_collection(f"{prefix}_Shoreline_Rocks", parent=parent_collection)
        shore_col.hide_viewport = True
        shore_col.hide_render = True
        for v_idx in range(3):
            rng = random.Random(8100 + v_idx * 47)
            mesh = _build_shore_rock_mesh(
                f"{prefix}_ShoreRock_{v_idx + 1}",
                rng,
                is_stylized=is_stylized,
                variant=v_idx,
                materials=(shore_rock_mat,),
            )
            link_object_exclusively(bpy.data.objects.new(mesh.name, mesh), shore_col)

        shore_gravel_col = get_or_create_collection(f"{prefix}_Shoreline_Gravel", parent=parent_collection)
        shore_gravel_col.hide_viewport = True
        shore_gravel_col.hide_render = True
        for v_idx in range(2):
            rng_g = random.Random(8250 + v_idx * 53)
            gr_mesh = _build_shore_rock_mesh(
                f"{prefix}_ShoreGravel_{v_idx + 1}",
                rng_g,
                is_stylized=is_stylized,
                variant=2,
                materials=(shore_rock_mat,),
            )
            gr_mesh.transform(Matrix.Diagonal((0.48, 0.48, 0.40, 1.0)))
            link_object_exclusively(bpy.data.objects.new(gr_mesh.name, gr_mesh), shore_gravel_col)

    # 2. Biome-matched anchor rubble (clusters around order-1 landmarks; skipped when groundcover_style == 'NONE')
    rubble_col: bpy.types.Collection | None = None
    if style_key != "NONE":
        rubble_col = get_or_create_collection(f"{prefix}_Anchor_Rubble", parent=parent_collection)
        rubble_col.hide_viewport = True
        rubble_col.hide_render = True
        rubble_mat = (
            primary_gc_mat
            if style_key in {"ARID_SCRUB_PEBBLES", "VOLCANIC_RUBBLE"}
            else (secondary_gc_mat if style_key == "SNOW_ICE_SHARDS" else dry_stone_mat)
        )
        for v_idx in range(2):
            rng_r = random.Random(8400 + v_idx * 59)
            r_mesh = _build_shore_rock_mesh(
                f"{prefix}_AnchorRubble_{v_idx + 1}",
                rng_r,
                is_stylized=is_stylized,
                variant=1 + (v_idx % 2),
                materials=(rubble_mat,),
            )
            r_mesh.transform(Matrix.Diagonal((0.68, 0.68, 0.68, 1.0)))
            link_object_exclusively(bpy.data.objects.new(r_mesh.name, r_mesh), rubble_col)

    # 3. Optional Shoreline Bank Reeds/Sedges (wispy grass blades + arching ferns on moist vegetated banks)
    bank_reeds_col: bpy.types.Collection | None = None
    if style_key in {"FOREST_MOSS_FERNS", "MEADOW_GRASS", "AUTUMN_LEAF_LITTER"}:
        bank_reeds_col = get_or_create_collection(f"{prefix}_Shoreline_Reeds", parent=parent_collection)
        bank_reeds_col.hide_viewport = True
        bank_reeds_col.hide_render = True
        fern_mat = secondary_gc_mat if style_key == "AUTUMN_LEAF_LITTER" else primary_gc_mat
        for v_idx in range(2):
            rng_b = random.Random(8650 + v_idx * 37)
            reed_mesh = _build_grass_tuft_mesh(
                f"{prefix}_BankSedge_{v_idx + 1}",
                rng_b,
                is_stylized=is_stylized,
                materials=(grass_mat,),
            )
            reed_mesh.transform(Matrix.Diagonal((1.05, 1.05, 1.55, 1.0)))  # 0.55-0.95m riparian bank sedges/reeds
            link_object_exclusively(bpy.data.objects.new(reed_mesh.name, reed_mesh), bank_reeds_col)
        rng_bf = random.Random(8711)
        bf_mesh = _build_fern_rosette_mesh(
            f"{prefix}_BankFern",
            rng_bf,
            is_stylized=is_stylized,
            materials=(fern_mat,),
        )
        bf_mesh.transform(Matrix.Diagonal((1.15, 1.15, 1.25, 1.0)))
        link_object_exclusively(bpy.data.objects.new(bf_mesh.name, bf_mesh), bank_reeds_col)

    # 3b. Biome-gated Trunk-Base Collar Dressing:
    #     - Vegetated styles (FOREST_MOSS_FERNS, MEADOW_GRASS, AUTUMN_LEAF_LITTER): ferns, brush, herbs, stones, twigs
    #     - Arid / Snow / Volcanic styles: biome-matched stones & weathered twigs ONLY (no green forest ferns/herbs!)
    trunk_collar_col: bpy.types.Collection | None = None
    collar_kinds = get_trunk_collar_asset_kinds(style_key)
    if collar_kinds:
        trunk_collar_col = get_or_create_collection(f"{prefix}_Trunk_Collar", parent=parent_collection)
        trunk_collar_col.hide_viewport = True
        trunk_collar_col.hide_render = True
        if "fern" in collar_kinds:
            fern_mat = secondary_gc_mat if style_key == "AUTUMN_LEAF_LITTER" else primary_gc_mat
            rng_tc1 = random.Random(8801)
            tc_fern = _build_fern_rosette_mesh(f"{prefix}_CollarFern", rng_tc1, is_stylized=is_stylized, materials=(fern_mat,))
            tc_fern.transform(Matrix.Diagonal((1.28, 1.28, 1.38, 1.0)))
            link_object_exclusively(bpy.data.objects.new(tc_fern.name, tc_fern), trunk_collar_col)
        if "brush" in collar_kinds:
            fern_mat = secondary_gc_mat if style_key == "AUTUMN_LEAF_LITTER" else primary_gc_mat
            rng_tc_br = random.Random(8829)
            tc_brush = _build_shrub_mesh(f"{prefix}_CollarBrush", rng_tc_br, is_stylized=is_stylized, materials=(twig_mat, fern_mat))
            tc_brush.transform(Matrix.Diagonal((0.46, 0.46, 0.44, 1.0)))
            link_object_exclusively(bpy.data.objects.new(tc_brush.name, tc_brush), trunk_collar_col)
        if "herb" in collar_kinds:
            rng_tc2 = random.Random(8843)
            tc_herb = _build_herb_cluster_mesh(f"{prefix}_CollarHerb", rng_tc2, materials=(herb_mat,))
            link_object_exclusively(bpy.data.objects.new(tc_herb.name, tc_herb), trunk_collar_col)
        if "twig" in collar_kinds:
            rng_tw = random.Random(8911)
            tw_mesh = _build_fallen_twig_mesh(f"{prefix}_CollarTwig", rng_tw, materials=(twig_mat,))
            link_object_exclusively(bpy.data.objects.new(tw_mesh.name, tw_mesh), trunk_collar_col)
        if "stone" in collar_kinds:
            collar_stone_mat = (
                primary_gc_mat
                if style_key in {"ARID_SCRUB_PEBBLES", "VOLCANIC_RUBBLE"}
                else (secondary_gc_mat if style_key == "SNOW_ICE_SHARDS" else dry_stone_mat)
            )
            rng_st = random.Random(8953)
            st_mesh = _build_shore_rock_mesh(
                f"{prefix}_CollarStone",
                rng_st,
                is_stylized=is_stylized,
                variant=2,
                materials=(collar_stone_mat,),
            )
            st_mesh.transform(Matrix.Diagonal((0.55, 0.55, 0.50, 1.0)))
            link_object_exclusively(bpy.data.objects.new(st_mesh.name, st_mesh), trunk_collar_col)
        if "leaf_litter" in collar_kinds:
            rng_al = random.Random(8977)
            al_mesh = _build_leaf_litter_mesh(f"{prefix}_CollarLeaves", rng_al, materials=(primary_gc_mat,))
            link_object_exclusively(bpy.data.objects.new(al_mesh.name, al_mesh), trunk_collar_col)

    result: dict[str, bpy.types.Collection | None] = {
        "shore": shore_col,
        "shore_gravel": shore_gravel_col,
        "bank_reeds": bank_reeds_col,
        "rubble": rubble_col,
        "trunk_collar": trunk_collar_col,
        "gc_shade": None,
        "gc_grass": None,
        "gc_debris": None,
        "gc_logs": None,
    }

    if style_key == "NONE":
        return result

    # 4. Biome-Adaptive Multi-Patch Ecological Groundcover Communities (strictly ankle/knee height 0.10-0.46m!)
    if style_key in {"FOREST_MOSS_FERNS", "AUTUMN_LEAF_LITTER", "MEADOW_GRASS"}:
        fern_mat = secondary_gc_mat if style_key == "AUTUMN_LEAF_LITTER" else primary_gc_mat

        # Community A: Shade & Moist-Gully Arching Woodland Ferns + Low Broadleaf Forest Herbs
        gc_shade_col = get_or_create_collection(f"{prefix}_GC_ShadeFernsHerbs", parent=parent_collection)
        gc_shade_col.hide_viewport = True
        gc_shade_col.hide_render = True
        for v_idx in range(2):
            f_mesh = _build_fern_rosette_mesh(
                f"{prefix}_ArchFern_{v_idx + 1}",
                random.Random(9100 + v_idx * 41),
                is_stylized=is_stylized,
                materials=(fern_mat,),
            )
            link_object_exclusively(bpy.data.objects.new(f_mesh.name, f_mesh), gc_shade_col)
        for v_idx in range(2):
            h_mesh = _build_herb_cluster_mesh(
                f"{prefix}_WoodHerb_{v_idx + 1}",
                random.Random(9180 + v_idx * 37),
                materials=(herb_mat,),
            )
            link_object_exclusively(bpy.data.objects.new(h_mesh.name, h_mesh), gc_shade_col)
        result["gc_shade"] = gc_shade_col

        # Community B: Sunlit Clearings Fine Wispy Grass / Sedge Drifts (0.18-0.38m)
        gc_grass_col = get_or_create_collection(f"{prefix}_GC_GrassDrifts", parent=parent_collection)
        gc_grass_col.hide_viewport = True
        gc_grass_col.hide_render = True
        for v_idx in range(3):
            g_mesh = _build_grass_tuft_mesh(
                f"{prefix}_GrassClump_{v_idx + 1}",
                random.Random(9260 + v_idx * 53),
                is_stylized=is_stylized,
                materials=(grass_mat,),
            )
            if style_key == "MEADOW_GRASS":
                g_mesh.transform(Matrix.Diagonal((1.05, 1.05, 1.15, 1.0)))
            link_object_exclusively(bpy.data.objects.new(g_mesh.name, g_mesh), gc_grass_col)
        result["gc_grass"] = gc_grass_col

        # Community C: Under-Canopy Leaf Litter, Fallen Twigs & Woodland Pebbles
        gc_debris_col = get_or_create_collection(f"{prefix}_GC_FloorDebris", parent=parent_collection)
        gc_debris_col.hide_viewport = True
        gc_debris_col.hide_render = True
        if style_key == "AUTUMN_LEAF_LITTER":
            for v_idx in range(2):
                l_mesh = _build_leaf_litter_mesh(
                    f"{prefix}_LeafLitter_{v_idx + 1}",
                    random.Random(9340 + v_idx * 61),
                    materials=(primary_gc_mat,),
                )
                link_object_exclusively(bpy.data.objects.new(l_mesh.name, l_mesh), gc_debris_col)
        tw_mesh = _build_fallen_twig_mesh(f"{prefix}_FloorTwig", random.Random(9411), materials=(twig_mat,))
        link_object_exclusively(bpy.data.objects.new(tw_mesh.name, tw_mesh), gc_debris_col)
        p_mesh = _build_shore_rock_mesh(
            f"{prefix}_FloorStone",
            random.Random(9451),
            is_stylized=is_stylized,
            variant=2,
            materials=(dry_stone_mat,),
        )
        p_mesh.transform(Matrix.Diagonal((0.48, 0.48, 0.44, 1.0)))
        link_object_exclusively(bpy.data.objects.new(p_mesh.name, p_mesh), gc_debris_col)
        result["gc_debris"] = gc_debris_col

        # Community D: Sparse Weathered Fallen Mossy Logs (1.2-2.8m) on forest floors
        if style_key in {"FOREST_MOSS_FERNS", "AUTUMN_LEAF_LITTER"}:
            gc_logs_col = get_or_create_collection(f"{prefix}_GC_FallenLogs", parent=parent_collection)
            gc_logs_col.hide_viewport = True
            gc_logs_col.hide_render = True
            for v_idx in range(2):
                log_mesh = _build_fallen_log_mesh(
                    f"{prefix}_FallenLog_{v_idx + 1}",
                    random.Random(9510 + v_idx * 71),
                    materials=(twig_mat,),
                )
                link_object_exclusively(bpy.data.objects.new(log_mesh.name, log_mesh), gc_logs_col)
            result["gc_logs"] = gc_logs_col

    else:
        # Non-forest groundcover (ARID_SCRUB_PEBBLES, SNOW_ICE_SHARDS, VOLCANIC_RUBBLE)
        gc_debris_col = get_or_create_collection(f"{prefix}_Groundcover", parent=parent_collection)
        gc_debris_col.hide_viewport = True
        gc_debris_col.hide_render = True
        if style_key == "ARID_SCRUB_PEBBLES":
            for v_idx in range(2):
                s_mesh = _build_shore_rock_mesh(
                    f"{prefix}_AridPebble_{v_idx + 1}",
                    random.Random(9200 + v_idx * 61),
                    is_stylized=is_stylized,
                    variant=2,
                    materials=(primary_gc_mat,),
                )
                s_mesh.transform(Matrix.Diagonal((0.55, 0.55, 0.48, 1.0)))
                link_object_exclusively(bpy.data.objects.new(s_mesh.name, s_mesh), gc_debris_col)
            sc_mesh = _build_grass_tuft_mesh(
                f"{prefix}_DesertScrub",
                random.Random(9321),
                is_stylized=is_stylized,
                materials=(secondary_gc_mat,),
            )
            link_object_exclusively(bpy.data.objects.new(sc_mesh.name, sc_mesh), gc_debris_col)
        elif style_key == "SNOW_ICE_SHARDS":
            for v_idx in range(2):
                ic_mesh = _build_ice_crystal_mesh(
                    f"{prefix}_IceShardGC_{v_idx + 1}",
                    random.Random(9200 + v_idx * 61),
                    is_stylized=is_stylized,
                    materials=(primary_gc_mat,),
                )
                ic_mesh.transform(Matrix.Diagonal((0.20, 0.20, 0.20, 1.0)))
                link_object_exclusively(bpy.data.objects.new(ic_mesh.name, ic_mesh), gc_debris_col)
            fr_mesh = _build_shore_rock_mesh(
                f"{prefix}_FrostScree",
                random.Random(9331),
                is_stylized=is_stylized,
                variant=2,
                materials=(secondary_gc_mat,),
            )
            fr_mesh.transform(Matrix.Diagonal((0.54, 0.54, 0.48, 1.0)))
            link_object_exclusively(bpy.data.objects.new(fr_mesh.name, fr_mesh), gc_debris_col)
        else:
            for v_idx in range(3):
                v_mesh = _build_shore_rock_mesh(
                    f"{prefix}_VolcRubble_{v_idx + 1}",
                    random.Random(9200 + v_idx * 61),
                    is_stylized=is_stylized,
                    variant=1 + (v_idx % 2),
                    materials=(primary_gc_mat if v_idx < 2 else secondary_gc_mat,),
                )
                v_mesh.transform(Matrix.Diagonal((0.60, 0.60, 0.56, 1.0)))
                link_object_exclusively(bpy.data.objects.new(v_mesh.name, v_mesh), gc_debris_col)
        result["gc_debris"] = gc_debris_col

    # 5. Blend up to 3 curated Poly Haven 3D photogrammetry scans directly into groundcover / shoreline collections!
    if not is_stylized and downloaded_models and groundcover_model_ids:
        for mid in groundcover_model_ids[:3]:
            model_info = downloaded_models.get(mid)
            if not model_info:
                continue
            bucket, target_h = select_groundcover_scan_bucket(mid, has_liquid_water=has_liquid_water)
            target_col = result.get(bucket) or result.get("gc_debris") or shore_col
            if target_col is not None:
                _import_polyhaven_model_into_collection(
                    model_info,
                    target_col,
                    target_height=target_h,
                    terrain_mat_spec=terrain_mat_spec,
                    is_wet_shore=(target_col is shore_col),
                )

    return result


def create_ecosystem_node_group(
    layers_with_cols: list[tuple[PropLayerSpec, bpy.types.Collection]],
    shore_col: bpy.types.Collection | None,
    groundcover_col: bpy.types.Collection | None,
    atmosphere: AtmosphereSpec,
    shore_gravel_col: bpy.types.Collection | None = None,
    bank_reeds_col: bpy.types.Collection | None = None,
    rubble_col: bpy.types.Collection | None = None,
    trunk_collar_col: bpy.types.Collection | None = None,
    gc_shade_col: bpy.types.Collection | None = None,
    gc_grass_col: bpy.types.Collection | None = None,
    gc_logs_col: bpy.types.Collection | None = None,
    performance_tier: str = "BALANCED",
    groundcover_style: str = "FOREST_MOSS_FERNS",
    base_seed: int = 42,
    group_name: str = "AI_Biome_Ecosystem_GN",
) -> bpy.types.NodeTree:
    """Build a unified 4-tier cascading ecological Geometry Nodes scatter graph with anti-overlap & positive clustering."""
    existing = bpy.data.node_groups.get(group_name)
    if existing is not None:
        bpy.data.node_groups.remove(existing)

    budget = get_performance_budget(performance_tier)
    vp_density_factor = float(budget["viewport_density_factor"])

    ng = bpy.data.node_groups.new(name=group_name, type="GeometryNodeTree")
    if hasattr(ng, "is_modifier"):
        ng.is_modifier = True

    add_interface_socket(ng, "Geometry", "INPUT", "NodeSocketGeometry")
    add_interface_socket(ng, "Geometry", "OUTPUT", "NodeSocketGeometry")
    add_interface_socket(ng, "Viewport Density Factor", "INPUT", "NodeSocketFloat", default_value=vp_density_factor, min_value=0.05, max_value=1.0)
    add_interface_socket(ng, "Density Multiplier", "INPUT", "NodeSocketFloat", default_value=1.0, min_value=0.1, max_value=3.0)
    add_interface_socket(ng, "Scale Multiplier", "INPUT", "NodeSocketFloat", default_value=1.0, min_value=0.2, max_value=2.5)
    add_interface_socket(ng, "Seed", "INPUT", "NodeSocketInt", default_value=int(base_seed), min_value=0, max_value=100000)
    add_interface_socket(ng, "Camera Position", "INPUT", "NodeSocketVector", default_value=(0.0, -40.0, 4.0))
    add_interface_socket(ng, "Camera Keepout Radius", "INPUT", "NodeSocketFloat", default_value=4.5, min_value=0.0, max_value=20.0)

    nodes = ng.nodes
    links = ng.links

    group_in = nodes.new("NodeGroupInput")
    group_in.location = (-1800, 0)

    group_out = nodes.new("NodeGroupOutput")
    group_out.location = (2200, 0)

    # Shared Viewport vs Render Density LOD multiplier
    is_vp = nodes.new("GeometryNodeIsViewport")
    is_vp.location = (-1560, 420)

    vp_dens_sw = nodes.new("GeometryNodeSwitch")
    vp_dens_sw.input_type = "FLOAT"
    vp_dens_sw.location = (-1340, 420)
    links.new(is_vp.outputs["Is Viewport"], vp_dens_sw.inputs["Switch"])
    get_socket(vp_dens_sw.inputs, "False", socket_type="VALUE").default_value = 1.0
    links.new(group_in.outputs["Viewport Density Factor"], get_socket(vp_dens_sw.inputs, "True", socket_type="VALUE"))

    global_dens_mult = nodes.new("ShaderNodeMath")
    global_dens_mult.operation = "MULTIPLY"
    global_dens_mult.location = (-1120, 420)
    links.new(get_socket(vp_dens_sw.outputs, "Output", socket_type="VALUE"), global_dens_mult.inputs[0])
    links.new(group_in.outputs["Density Multiplier"], global_dens_mult.inputs[1])
    dens_mult_sock = global_dens_mult.outputs["Value"]

    # Shared Ecological Terrain Attributes
    def _named_attr(attr_name: str, data_type: str, y_loc: float):
        nd = nodes.new("GeometryNodeInputNamedAttribute")
        nd.data_type = data_type
        nd.location = (-1560, y_loc)
        nd.inputs["Name"].default_value = attr_name
        sock_type = "BOOLEAN" if data_type == "BOOLEAN" else "VALUE"
        return get_socket(nd.outputs, "Attribute", socket_type=sock_type)

    h_attr = _named_attr("biome_height_norm", "FLOAT", -120)
    slope_attr = _named_attr("biome_slope_deg", "FLOAT", -260)
    flat_attr = _named_attr("biome_flatness", "FLOAT", -400)
    water_dist_attr = _named_attr("biome_water_signed_dist", "FLOAT", -480)
    submerged_attr = _named_attr("biome_is_submerged", "BOOLEAN", -560)
    shore_attr = _named_attr("biome_shoreline_mask", "FLOAT", -680)
    moisture_attr = _named_attr("biome_moisture", "FLOAT", -820)
    corridor_attr = _named_attr("biome_view_corridor", "FLOAT", -960)
    flow_attr = _named_attr("biome_erosion_flow", "FLOAT", -1100)
    talus_attr = _named_attr("biome_talus", "FLOAT", -1240)
    wear_attr = _named_attr("biome_wear", "FLOAT", -1380)

    # Combined hydraulic drainage flow + local concavity moisture for gully/arroyo vegetation affinity
    flow_moist = nodes.new("ShaderNodeMath")
    flow_moist.operation = "MULTIPLY"
    flow_moist.use_clamp = True
    flow_moist.location = (-1320, -1040)
    flow_moist.inputs[1].default_value = 0.92
    links.new(flow_attr, flow_moist.inputs[0])

    wet_gully_ms = nodes.new("ShaderNodeMath")
    wet_gully_ms.operation = "MAXIMUM"
    wet_gully_ms.use_clamp = True
    wet_gully_ms.location = (-1140, -900)
    links.new(moisture_attr, wet_gully_ms.inputs[0])
    links.new(flow_moist.outputs["Value"], wet_gully_ms.inputs[1])
    wet_gully_attr = wet_gully_ms.outputs["Value"]

    not_scoured_rock = nodes.new("FunctionNodeCompare")
    not_scoured_rock.data_type = "FLOAT"
    not_scoured_rock.operation = "LESS_EQUAL"
    not_scoured_rock.location = (-1320, -1380)
    links.new(wear_attr, get_socket(not_scoured_rock.inputs, "A", socket_type="VALUE"))
    get_socket(not_scoured_rock.inputs, "B", socket_type="VALUE").default_value = 0.72

    not_submerged = nodes.new("FunctionNodeBooleanMath")
    not_submerged.operation = "NOT"
    not_submerged.location = (-1320, -540)
    links.new(submerged_attr, not_submerged.inputs[0])

    def _join_points(point_socks: list[Any], x_loc: float, y_loc: float):
        if not point_socks:
            return None
        if len(point_socks) == 1:
            return point_socks[0]
        jg = nodes.new("GeometryNodeJoinGeometry")
        jg.location = (x_loc, y_loc)
        for ps in point_socks:
            links.new(ps, jg.inputs["Geometry"])
        return jg.outputs["Geometry"]

    def _proximity_distance_if_nonempty(
        pts_geom,
        target_pts_geom,
        x_loc: float,
        y_loc: float,
    ) -> tuple[Any, Any]:
        """Return (distance_sock, has_targets_bool_sock) using DomainSize guard against empty point clouds."""
        dom = nodes.new("GeometryNodeAttributeDomainSize")
        set_enum_safe(dom, "component", ("POINTCLOUD",))
        dom.location = (x_loc - 180, y_loc + 120)
        links.new(target_pts_geom, dom.inputs["Geometry"])

        has_pts = nodes.new("FunctionNodeCompare")
        has_pts.data_type = "INT"
        has_pts.operation = "GREATER_THAN"
        has_pts.location = (x_loc, y_loc + 120)
        links.new(get_socket(dom.outputs, "Point Count", socket_type="INT"), get_socket(has_pts.inputs, "A", socket_type="INT"))
        get_socket(has_pts.inputs, "B", socket_type="INT").default_value = 0

        prox = nodes.new("GeometryNodeProximity")
        set_enum_safe(prox, "target_element", ("POINTS",))
        prox.location = (x_loc, y_loc - 60)
        links.new(target_pts_geom, prox.inputs["Target"])
        _ = pts_geom
        return prox.outputs["Distance"], has_pts.outputs["Result"]

    def _build_scatter_branch(
        *,
        prop_col: bpy.types.Collection,
        density: float,
        min_dist: float,
        min_scale: float,
        max_scale: float,
        min_h: float,
        max_h: float,
        max_slope: float,
        align_to_normal: float,
        seed_offset: int,
        y_row: float,
        exclude_submerged: bool = True,
        min_water_clearance: float | None = None,
        shoreline_only: bool = False,
        thin_view_corridor: bool = False,
        env_scale_mod: bool = False,
        avoid_points: Any | None = None,
        avoid_radius: float = 2.0,
        attract_points: Any | None = None,
        attract_min_dist: float = 0.8,
        attract_max_dist: float = 3.5,
        moisture_or_canopy_affinity: Any | None = None,
        moisture_only: bool = False,
        clump_noise_scale: float | None = None,
        clump_from_min: float = 0.38,
        clump_from_max: float = 0.62,
        clump_to_min: float = 0.02,
        clump_offset: tuple[float, float, float] = (0.0, 0.0, 0.0),
        talus_affinity: float = 0.0,
        avoid_high_wear: bool = False,
        apply_camera_keepout: bool = False,
    ) -> tuple[Any, Any]:
        """Build one complete ecologically-aware scatter branch returning (instances_geo, placed_points_geo)."""
        # 1. Selection mask
        cmp_min = nodes.new("FunctionNodeCompare")
        cmp_min.data_type = "FLOAT"
        cmp_min.operation = "GREATER_EQUAL"
        cmp_min.location = (-900, y_row + 140)
        links.new(h_attr, get_socket(cmp_min.inputs, "A", socket_type="VALUE"))
        get_socket(cmp_min.inputs, "B", socket_type="VALUE").default_value = min_h

        cmp_max = nodes.new("FunctionNodeCompare")
        cmp_max.data_type = "FLOAT"
        cmp_max.operation = "LESS_EQUAL"
        cmp_max.location = (-900, y_row)
        links.new(h_attr, get_socket(cmp_max.inputs, "A", socket_type="VALUE"))
        get_socket(cmp_max.inputs, "B", socket_type="VALUE").default_value = max_h

        sel_h = nodes.new("FunctionNodeBooleanMath")
        sel_h.operation = "AND"
        sel_h.location = (-700, y_row + 70)
        links.new(cmp_min.outputs["Result"], sel_h.inputs[0])
        links.new(cmp_max.outputs["Result"], sel_h.inputs[1])

        cmp_slope = nodes.new("FunctionNodeCompare")
        cmp_slope.data_type = "FLOAT"
        cmp_slope.operation = "LESS_EQUAL"
        cmp_slope.location = (-900, y_row - 140)
        links.new(slope_attr, get_socket(cmp_slope.inputs, "A", socket_type="VALUE"))
        get_socket(cmp_slope.inputs, "B", socket_type="VALUE").default_value = max_slope

        sel_cur = nodes.new("FunctionNodeBooleanMath")
        sel_cur.operation = "AND"
        sel_cur.location = (-520, y_row)
        links.new(sel_h.outputs["Boolean"], sel_cur.inputs[0])
        links.new(cmp_slope.outputs["Result"], sel_cur.inputs[1])
        sel_sock = sel_cur.outputs["Boolean"]

        if avoid_high_wear:
            sel_wear = nodes.new("FunctionNodeBooleanMath")
            sel_wear.operation = "AND"
            sel_wear.location = (-440, y_row + 90)
            links.new(sel_sock, sel_wear.inputs[0])
            links.new(not_scoured_rock.outputs["Result"], sel_wear.inputs[1])
            sel_sock = sel_wear.outputs["Boolean"]

        if shoreline_only:
            cmp_shore = nodes.new("FunctionNodeCompare")
            cmp_shore.data_type = "FLOAT"
            cmp_shore.operation = "GREATER_THAN"
            cmp_shore.location = (-520, y_row - 160)
            links.new(shore_attr, get_socket(cmp_shore.inputs, "A", socket_type="VALUE"))
            get_socket(cmp_shore.inputs, "B", socket_type="VALUE").default_value = 0.25
            sel_shore = nodes.new("FunctionNodeBooleanMath")
            sel_shore.operation = "AND"
            sel_shore.location = (-360, y_row)
            links.new(sel_sock, sel_shore.inputs[0])
            links.new(cmp_shore.outputs["Result"], sel_shore.inputs[1])
            sel_sock = sel_shore.outputs["Boolean"]

        if min_water_clearance is not None:
            cmp_wclear = nodes.new("FunctionNodeCompare")
            cmp_wclear.data_type = "FLOAT"
            cmp_wclear.operation = "GREATER_THAN"
            cmp_wclear.location = (-520, y_row - 300)
            links.new(water_dist_attr, get_socket(cmp_wclear.inputs, "A", socket_type="VALUE"))
            get_socket(cmp_wclear.inputs, "B", socket_type="VALUE").default_value = float(min_water_clearance)
            sel_wclear = nodes.new("FunctionNodeBooleanMath")
            sel_wclear.operation = "AND"
            sel_wclear.location = (-320, y_row - 120)
            links.new(sel_sock, sel_wclear.inputs[0])
            links.new(cmp_wclear.outputs["Result"], sel_wclear.inputs[1])
            sel_sock = sel_wclear.outputs["Boolean"]
        elif exclude_submerged and not shoreline_only:
            sel_dry = nodes.new("FunctionNodeBooleanMath")
            sel_dry.operation = "AND"
            sel_dry.location = (-360, y_row)
            links.new(sel_sock, sel_dry.inputs[0])
            links.new(not_submerged.outputs["Boolean"], sel_dry.inputs[1])
            sel_sock = sel_dry.outputs["Boolean"]

        # 2. Seed + LOD Density
        seed_add = nodes.new("ShaderNodeMath")
        seed_add.operation = "ADD"
        seed_add.location = (-520, y_row + 220)
        seed_add.inputs[1].default_value = float(seed_offset)
        links.new(group_in.outputs["Seed"], seed_add.inputs[0])

        eff_dens = nodes.new("ShaderNodeMath")
        eff_dens.operation = "MULTIPLY"
        eff_dens.location = (-360, y_row + 220)
        eff_dens.inputs[0].default_value = density
        links.new(dens_mult_sock, eff_dens.inputs[1])

        # 3. Poisson Disk point distribution on terrain mesh (optional 3D noise clumping into organic drifts!)
        dist = nodes.new("GeometryNodeDistributePointsOnFaces")
        dist.location = (-160, y_row)
        set_enum_safe(dist, "distribute_method", ("POISSON", "RANDOM"))
        links.new(group_in.outputs["Geometry"], get_socket(dist.inputs, "Mesh", "Geometry"))
        links.new(sel_sock, dist.inputs["Selection"])
        if "Distance Min" in dist.inputs:
            dist.inputs["Distance Min"].default_value = min_dist
        if "Density Max" in dist.inputs:
            links.new(eff_dens.outputs["Value"], dist.inputs["Density Max"])
        elif "Density" in dist.inputs:
            links.new(eff_dens.outputs["Value"], dist.inputs["Density"])
        if clump_noise_scale is not None and "Density Factor" in dist.inputs:
            clump_pos = nodes.new("GeometryNodeInputPosition")
            clump_pos.location = (-840, y_row + 380)
            clump_vec_sock = clump_pos.outputs["Position"]
            if any(abs(c) > 1e-4 for c in clump_offset):
                clump_shift = nodes.new("ShaderNodeVectorMath")
                clump_shift.operation = "ADD"
                clump_shift.location = (-660, y_row + 380)
                clump_shift.inputs[1].default_value = clump_offset
                links.new(clump_vec_sock, clump_shift.inputs[0])
                clump_vec_sock = clump_shift.outputs["Vector"]

            clump_noise = nodes.new("ShaderNodeTexNoise")
            clump_noise.noise_dimensions = "3D"
            clump_noise.location = (-480, y_row + 380)
            clump_noise.inputs["Scale"].default_value = float(clump_noise_scale)
            clump_noise.inputs["Detail"].default_value = 4.5
            clump_noise.inputs["Roughness"].default_value = 0.58
            links.new(clump_vec_sock, clump_noise.inputs["Vector"])

            clump_map = nodes.new("ShaderNodeMapRange")
            clump_map.location = (-280, y_row + 380)
            clump_map.clamp = True
            clump_map.interpolation_type = "SMOOTHSTEP"
            clump_map.inputs["From Min"].default_value = float(clump_from_min)
            clump_map.inputs["From Max"].default_value = float(clump_from_max)
            clump_map.inputs["To Min"].default_value = float(clump_to_min)
            clump_map.inputs["To Max"].default_value = 1.0
            links.new(clump_noise.outputs["Fac"], clump_map.inputs["Value"])
            dens_fac_sock = clump_map.outputs["Result"]
            if talus_affinity > 0.01:
                talus_boost = nodes.new("ShaderNodeMath")
                talus_boost.operation = "MULTIPLY"
                talus_boost.use_clamp = True
                talus_boost.location = (-280, y_row + 540)
                talus_boost.inputs[1].default_value = float(talus_affinity)
                links.new(talus_attr, talus_boost.inputs[0])

                talus_max = nodes.new("ShaderNodeMath")
                talus_max.operation = "MAXIMUM"
                talus_max.use_clamp = True
                talus_max.location = (-140, y_row + 460)
                links.new(dens_fac_sock, talus_max.inputs[0])
                links.new(talus_boost.outputs["Value"], talus_max.inputs[1])
                dens_fac_sock = talus_max.outputs["Value"]
            links.new(dens_fac_sock, dist.inputs["Density Factor"])
        elif talus_affinity > 0.01 and "Density Factor" in dist.inputs:
            talus_only = nodes.new("ShaderNodeMapRange")
            talus_only.location = (-280, y_row + 380)
            talus_only.clamp = True
            talus_only.inputs["From Min"].default_value = 0.0
            talus_only.inputs["From Max"].default_value = 1.0
            talus_only.inputs["To Min"].default_value = max(0.15, 1.0 - float(talus_affinity) * 0.75)
            talus_only.inputs["To Max"].default_value = 1.0
            links.new(talus_attr, talus_only.inputs["Value"])
            links.new(talus_only.outputs["Result"], dist.inputs["Density Factor"])
        links.new(seed_add.outputs["Value"], dist.inputs["Seed"])

        # Capture terrain normal onto distributed points so filtering via DeleteGeometry preserves normals cleanly
        store_norm = nodes.new("GeometryNodeStoreNamedAttribute")
        store_norm.data_type = "FLOAT_VECTOR"
        store_norm.domain = "POINT"
        store_norm.location = (60, y_row)
        store_norm.inputs["Name"].default_value = "_eco_normal"
        links.new(dist.outputs["Points"], store_norm.inputs["Geometry"])
        links.new(dist.outputs["Normal"], get_socket(store_norm.inputs, "Value", socket_type="VECTOR"))
        pts_geo = store_norm.outputs["Geometry"]

        # 3b. Camera Keepout Bubble (deletes tall/mid props within Camera Keepout Radius of Camera Position)
        if apply_camera_keepout:
            cam_pt_pos = nodes.new("GeometryNodeInputPosition")
            cam_pt_pos.location = (60, y_row - 360)

            cam_dist = nodes.new("ShaderNodeVectorMath")
            cam_dist.operation = "DISTANCE"
            cam_dist.location = (240, y_row - 360)
            links.new(cam_pt_pos.outputs["Position"], cam_dist.inputs[0])
            links.new(group_in.outputs["Camera Position"], cam_dist.inputs[1])

            cam_too_close = nodes.new("FunctionNodeCompare")
            cam_too_close.data_type = "FLOAT"
            cam_too_close.operation = "LESS_THAN"
            cam_too_close.location = (440, y_row - 360)
            links.new(cam_dist.outputs["Value"], get_socket(cam_too_close.inputs, "A", socket_type="VALUE"))
            links.new(group_in.outputs["Camera Keepout Radius"], get_socket(cam_too_close.inputs, "B", socket_type="VALUE"))

            cam_rad_active = nodes.new("FunctionNodeCompare")
            cam_rad_active.data_type = "FLOAT"
            cam_rad_active.operation = "GREATER_THAN"
            cam_rad_active.location = (440, y_row - 520)
            links.new(group_in.outputs["Camera Keepout Radius"], get_socket(cam_rad_active.inputs, "A", socket_type="VALUE"))
            get_socket(cam_rad_active.inputs, "B", socket_type="VALUE").default_value = 0.01

            cam_del_cond = nodes.new("FunctionNodeBooleanMath")
            cam_del_cond.operation = "AND"
            cam_del_cond.location = (620, y_row - 420)
            links.new(cam_too_close.outputs["Result"], cam_del_cond.inputs[0])
            links.new(cam_rad_active.outputs["Result"], cam_del_cond.inputs[1])

            del_cam_keepout = nodes.new("GeometryNodeDeleteGeometry")
            del_cam_keepout.domain = "POINT"
            del_cam_keepout.location = (760, y_row - 360)
            links.new(pts_geo, del_cam_keepout.inputs["Geometry"])
            links.new(cam_del_cond.outputs["Boolean"], del_cam_keepout.inputs["Selection"])
            pts_geo = del_cam_keepout.outputs["Geometry"]

        # 4. Anti-overlap deletion against upstream obstacle points
        if avoid_points is not None:
            prox_dist, has_obs = _proximity_distance_if_nonempty(pts_geo, avoid_points, 280, y_row - 160)
            too_close = nodes.new("FunctionNodeCompare")
            too_close.data_type = "FLOAT"
            too_close.operation = "LESS_THAN"
            too_close.location = (460, y_row - 120)
            links.new(prox_dist, get_socket(too_close.inputs, "A", socket_type="VALUE"))
            get_socket(too_close.inputs, "B", socket_type="VALUE").default_value = avoid_radius

            del_cond = nodes.new("FunctionNodeBooleanMath")
            del_cond.operation = "AND"
            del_cond.location = (620, y_row - 80)
            links.new(too_close.outputs["Result"], del_cond.inputs[0])
            links.new(has_obs, del_cond.inputs[1])

            del_overlap = nodes.new("GeometryNodeDeleteGeometry")
            del_overlap.domain = "POINT"
            del_overlap.mode = "ALL"
            del_overlap.location = (760, y_row)
            links.new(pts_geo, del_overlap.inputs["Geometry"])
            links.new(del_cond.outputs["Boolean"], del_overlap.inputs["Selection"])
            pts_geo = del_overlap.outputs["Geometry"]

        # 5. Sightline corridor thinning for Canopy trees (prevents flat wall of trunks blocking the camera!)
        if thin_view_corridor:
            rv_corr = nodes.new("FunctionNodeRandomValue")
            rv_corr.data_type = "FLOAT"
            rv_corr.location = (560, y_row + 220)
            get_socket(rv_corr.inputs, "Min", socket_type="VALUE").default_value = 0.0
            get_socket(rv_corr.inputs, "Max", socket_type="VALUE").default_value = 1.0
            links.new(seed_add.outputs["Value"], rv_corr.inputs["Seed"])

            corr_prob = nodes.new("ShaderNodeMath")
            corr_prob.operation = "MULTIPLY"
            corr_prob.location = (720, y_row + 220)
            corr_prob.inputs[1].default_value = 0.72
            links.new(corridor_attr, corr_prob.inputs[0])

            in_corridor_del = nodes.new("FunctionNodeCompare")
            in_corridor_del.data_type = "FLOAT"
            in_corridor_del.operation = "LESS_THAN"
            in_corridor_del.location = (880, y_row + 200)
            links.new(get_socket(rv_corr.outputs, "Value", socket_type="VALUE"), get_socket(in_corridor_del.inputs, "A", socket_type="VALUE"))
            links.new(corr_prob.outputs["Value"], get_socket(in_corridor_del.inputs, "B", socket_type="VALUE"))

            del_corr = nodes.new("GeometryNodeDeleteGeometry")
            del_corr.domain = "POINT"
            del_corr.mode = "ALL"
            del_corr.location = (940, y_row)
            links.new(pts_geo, del_corr.inputs["Geometry"])
            links.new(in_corridor_del.outputs["Result"], del_corr.inputs["Selection"])
            pts_geo = del_corr.outputs["Geometry"]

        # 6. Positive ecological clustering (tight ring around Anchor ruins/boulders)
        if attract_points is not None:
            att_dist, has_att = _proximity_distance_if_nonempty(pts_geo, attract_points, 760, y_row - 260)
            too_near = nodes.new("FunctionNodeCompare")
            too_near.data_type = "FLOAT"
            too_near.operation = "LESS_THAN"
            too_near.location = (940, y_row - 200)
            links.new(att_dist, get_socket(too_near.inputs, "A", socket_type="VALUE"))
            get_socket(too_near.inputs, "B", socket_type="VALUE").default_value = attract_min_dist

            too_far = nodes.new("FunctionNodeCompare")
            too_far.data_type = "FLOAT"
            too_far.operation = "GREATER_THAN"
            too_far.location = (940, y_row - 340)
            links.new(att_dist, get_socket(too_far.inputs, "A", socket_type="VALUE"))
            get_socket(too_far.inputs, "B", socket_type="VALUE").default_value = attract_max_dist

            outside_ring = nodes.new("FunctionNodeBooleanMath")
            outside_ring.operation = "OR"
            outside_ring.location = (1080, y_row - 260)
            links.new(too_near.outputs["Result"], outside_ring.inputs[0])
            links.new(too_far.outputs["Result"], outside_ring.inputs[1])

            no_att = nodes.new("FunctionNodeBooleanMath")
            no_att.operation = "NOT"
            no_att.location = (1080, y_row - 140)
            links.new(has_att, no_att.inputs[0])

            del_ring_cond = nodes.new("FunctionNodeBooleanMath")
            del_ring_cond.operation = "OR"
            del_ring_cond.location = (1200, y_row - 200)
            links.new(outside_ring.outputs["Boolean"], del_ring_cond.inputs[0])
            links.new(no_att.outputs["Boolean"], del_ring_cond.inputs[1])

            del_ring = nodes.new("GeometryNodeDeleteGeometry")
            del_ring.domain = "POINT"
            del_ring.mode = "ALL"
            del_ring.location = (1120, y_row)
            links.new(pts_geo, del_ring.inputs["Geometry"])
            links.new(del_ring_cond.outputs["Boolean"], del_ring.inputs["Selection"])
            pts_geo = del_ring.outputs["Geometry"]

        # 7. Understory moisture + canopy drip-line affinity (keeps shrubs in fertile moist gullies or shade rings)
        if moisture_or_canopy_affinity is not None:
            can_dist, has_can = _proximity_distance_if_nonempty(pts_geo, moisture_or_canopy_affinity, 840, y_row - 280)
            in_shade = nodes.new("FunctionNodeCompare")
            in_shade.data_type = "FLOAT"
            in_shade.operation = "LESS_THAN"
            in_shade.location = (1020, y_row - 240)
            links.new(can_dist, get_socket(in_shade.inputs, "A", socket_type="VALUE"))
            get_socket(in_shade.inputs, "B", socket_type="VALUE").default_value = 5.5

            shade_ok = nodes.new("FunctionNodeBooleanMath")
            shade_ok.operation = "AND"
            shade_ok.location = (1140, y_row - 240)
            links.new(in_shade.outputs["Result"], shade_ok.inputs[0])
            links.new(has_can, shade_ok.inputs[1])

            moist_ok = nodes.new("FunctionNodeCompare")
            moist_ok.data_type = "FLOAT"
            moist_ok.operation = "GREATER_THAN"
            moist_ok.location = (1020, y_row - 380)
            links.new(wet_gully_attr, get_socket(moist_ok.inputs, "A", socket_type="VALUE"))
            get_socket(moist_ok.inputs, "B", socket_type="VALUE").default_value = 0.36

            good_spot = nodes.new("FunctionNodeBooleanMath")
            good_spot.operation = "OR"
            good_spot.location = (1260, y_row - 280)
            links.new(shade_ok.outputs["Boolean"], good_spot.inputs[0])
            links.new(moist_ok.outputs["Result"], good_spot.inputs[1])

            # Delete 65% of points in dry exposed spots, keep 100% in moist gullies or canopy shade!
            rv_moist = nodes.new("FunctionNodeRandomValue")
            rv_moist.data_type = "FLOAT"
            rv_moist.location = (1020, y_row - 520)
            get_socket(rv_moist.inputs, "Min", socket_type="VALUE").default_value = 0.0
            get_socket(rv_moist.inputs, "Max", socket_type="VALUE").default_value = 1.0
            links.new(seed_add.outputs["Value"], rv_moist.inputs["Seed"])

            thin_dry = nodes.new("FunctionNodeCompare")
            thin_dry.data_type = "FLOAT"
            thin_dry.operation = "LESS_THAN"
            thin_dry.location = (1260, y_row - 460)
            links.new(get_socket(rv_moist.outputs, "Value", socket_type="VALUE"), get_socket(thin_dry.inputs, "A", socket_type="VALUE"))
            get_socket(thin_dry.inputs, "B", socket_type="VALUE").default_value = 0.65

            not_good = nodes.new("FunctionNodeBooleanMath")
            not_good.operation = "NOT"
            not_good.location = (1380, y_row - 280)
            links.new(good_spot.outputs["Boolean"], not_good.inputs[0])

            del_dry_cond = nodes.new("FunctionNodeBooleanMath")
            del_dry_cond.operation = "AND"
            del_dry_cond.location = (1480, y_row - 340)
            links.new(not_good.outputs["Boolean"], del_dry_cond.inputs[0])
            links.new(thin_dry.outputs["Result"], del_dry_cond.inputs[1])

            del_dry = nodes.new("GeometryNodeDeleteGeometry")
            del_dry.domain = "POINT"
            del_dry.mode = "ALL"
            del_dry.location = (1260, y_row)
            links.new(pts_geo, del_dry.inputs["Geometry"])
            links.new(del_dry_cond.outputs["Boolean"], del_dry.inputs["Selection"])
            pts_geo = del_dry.outputs["Geometry"]

        # 7b. Moisture & hydraulic drainage gully bias (MOIST_HOLLOWS placement rule)
        if moisture_only:
            moist_req = nodes.new("FunctionNodeCompare")
            moist_req.data_type = "FLOAT"
            moist_req.operation = "LESS_THAN"
            moist_req.location = (1020, y_row - 380)
            links.new(wet_gully_attr, get_socket(moist_req.inputs, "A", socket_type="VALUE"))
            get_socket(moist_req.inputs, "B", socket_type="VALUE").default_value = 0.36

            del_moist = nodes.new("GeometryNodeDeleteGeometry")
            del_moist.domain = "POINT"
            del_moist.mode = "ALL"
            del_moist.location = (1260, y_row)
            links.new(pts_geo, del_moist.inputs["Geometry"])
            links.new(moist_req.outputs["Result"], del_moist.inputs["Selection"])
            pts_geo = del_moist.outputs["Geometry"]

        # 8. Collection Info + Rotation + Environmental Scaling + Unrealized InstanceOnPoints
        col_info = nodes.new("GeometryNodeCollectionInfo")
        col_info.location = (1340, y_row - 200)
        col_info.transform_space = "RELATIVE"
        col_info.inputs["Collection"].default_value = prop_col
        col_info.inputs["Separate Children"].default_value = True
        col_info.inputs["Reset Children"].default_value = True

        rand_yaw = nodes.new("FunctionNodeRandomValue")
        rand_yaw.data_type = "FLOAT"
        rand_yaw.location = (1260, y_row + 220)
        get_socket(rand_yaw.inputs, "Min", socket_type="VALUE").default_value = 0.0
        get_socket(rand_yaw.inputs, "Max", socket_type="VALUE").default_value = math.tau
        links.new(seed_add.outputs["Value"], rand_yaw.inputs["Seed"])

        yaw_vec = nodes.new("ShaderNodeCombineXYZ")
        yaw_vec.location = (1420, y_row + 220)
        links.new(get_socket(rand_yaw.outputs, "Value", socket_type="VALUE"), yaw_vec.inputs["Z"])

        euler_to_rot = nodes.new("FunctionNodeEulerToRotation")
        euler_to_rot.location = (1560, y_row + 220)
        links.new(yaw_vec.outputs["Vector"], euler_to_rot.inputs[0])

        read_norm = nodes.new("GeometryNodeInputNamedAttribute")
        read_norm.data_type = "FLOAT_VECTOR"
        read_norm.location = (1420, y_row + 380)
        read_norm.inputs["Name"].default_value = "_eco_normal"

        align_rot = nodes.new("FunctionNodeAlignRotationToVector")
        align_rot.location = (1700, y_row + 220)
        set_enum_safe(align_rot, "axis", ("Z",))
        set_enum_safe(align_rot, "pivot_axis", ("AUTO",))
        align_rot.inputs["Factor"].default_value = align_to_normal
        links.new(euler_to_rot.outputs["Rotation"], align_rot.inputs["Rotation"])
        links.new(get_socket(read_norm.outputs, "Attribute", socket_type="VECTOR"), align_rot.inputs["Vector"])

        seed_scale = nodes.new("ShaderNodeMath")
        seed_scale.operation = "ADD"
        seed_scale.location = (1260, y_row + 40)
        seed_scale.inputs[1].default_value = 29.0
        links.new(seed_add.outputs["Value"], seed_scale.inputs[0])

        rand_scale = nodes.new("FunctionNodeRandomValue")
        rand_scale.data_type = "FLOAT"
        rand_scale.location = (1420, y_row + 40)
        get_socket(rand_scale.inputs, "Min", socket_type="VALUE").default_value = min_scale
        get_socket(rand_scale.inputs, "Max", socket_type="VALUE").default_value = max_scale
        links.new(seed_scale.outputs["Value"], rand_scale.inputs["Seed"])

        scale_scalar = get_socket(rand_scale.outputs, "Value", socket_type="VALUE")
        if env_scale_mod:
            # Sturdier/taller in fertile flat lowlands, stunted/windswept on steep high slopes!
            alt_mod = nodes.new("ShaderNodeMapRange")
            alt_mod.location = (1420, y_row - 100)
            alt_mod.clamp = True
            alt_mod.inputs["From Min"].default_value = 0.15
            alt_mod.inputs["From Max"].default_value = 0.90
            alt_mod.inputs["To Min"].default_value = 1.15
            alt_mod.inputs["To Max"].default_value = 0.62
            links.new(h_attr, alt_mod.inputs["Value"])

            flat_mod = nodes.new("ShaderNodeMapRange")
            flat_mod.location = (1420, y_row - 260)
            flat_mod.clamp = True
            flat_mod.inputs["From Min"].default_value = 0.50
            flat_mod.inputs["From Max"].default_value = 0.98
            flat_mod.inputs["To Min"].default_value = 0.72
            flat_mod.inputs["To Max"].default_value = 1.08
            links.new(flat_attr, flat_mod.inputs["Value"])

            env_m1 = nodes.new("ShaderNodeMath")
            env_m1.operation = "MULTIPLY"
            env_m1.location = (1580, y_row - 100)
            links.new(scale_scalar, env_m1.inputs[0])
            links.new(alt_mod.outputs["Result"], env_m1.inputs[1])

            env_m2 = nodes.new("ShaderNodeMath")
            env_m2.operation = "MULTIPLY"
            env_m2.location = (1720, y_row - 100)
            links.new(env_m1.outputs["Value"], env_m2.inputs[0])
            links.new(flat_mod.outputs["Result"], env_m2.inputs[1])
            scale_scalar = env_m2.outputs["Value"]

        # Apply global Scale Multiplier (live Vision Critique control!)
        final_s = nodes.new("ShaderNodeMath")
        final_s.operation = "MULTIPLY"
        final_s.location = (1580, y_row + 40)
        links.new(scale_scalar, final_s.inputs[0])
        links.new(group_in.outputs["Scale Multiplier"], final_s.inputs[1])

        scale_vec = nodes.new("ShaderNodeCombineXYZ")
        scale_vec.location = (1720, y_row + 40)
        links.new(final_s.outputs["Value"], scale_vec.inputs["X"])
        links.new(final_s.outputs["Value"], scale_vec.inputs["Y"])
        links.new(final_s.outputs["Value"], scale_vec.inputs["Z"])

        inst = nodes.new("GeometryNodeInstanceOnPoints")
        inst.location = (1880, y_row)
        inst.inputs["Pick Instance"].default_value = True
        links.new(pts_geo, inst.inputs["Points"])
        links.new(col_info.outputs["Instances"], inst.inputs["Instance"])
        links.new(align_rot.outputs["Rotation"], inst.inputs["Rotation"])
        links.new(scale_vec.outputs["Vector"], inst.inputs["Scale"])

        return inst.outputs["Instances"], pts_geo

    # Data-driven ecological sorting by (scatter_order, -measured_footprint_radius) — ZERO hardcoded archetype lists!
    measured_layers: list[tuple[PropLayerSpec, bpy.types.Collection, float]] = [
        (layer, col, _measure_collection_footprint_radius(col))
        for layer, col in layers_with_cols
    ]
    measured_layers.sort(key=lambda item: (item[0].scatter_order, -item[2]))

    all_instances: list[Any] = []
    primary_pts: list[Any] = []
    canopy_pts: list[Any] = []
    understory_pts: list[Any] = []
    obstacle_pts: list[Any] = []
    row_y = 600.0
    seed_step = 11

    for layer, col, measured_r in measured_layers:
        avg_scale = 0.5 * (layer.min_scale + layer.max_scale)
        footprint_clearance = max(0.45, measured_r * avg_scale * layer.collision_padding)
        rule = (layer.placement_rule or "OPEN").strip().upper()

        upstream_obstacles = _join_points(obstacle_pts, 200, row_y - 220) if obstacle_pts else None
        primary_ref = _join_points(primary_pts, 100, row_y - 260) if primary_pts else None
        canopy_ref = _join_points(canopy_pts, 100, row_y - 300) if canopy_pts else None

        is_shore_rule = rule == "SHORELINE"
        w_clear = None if is_shore_rule else (layer.min_water_clearance if layer.min_water_clearance > 0.0 else None)
        eff_min_dist = compute_layer_effective_spacing(layer, measured_r)
        eff_max_slope = layer.max_slope_deg
        base_dens = max(layer.density, 0.0015) if layer.scatter_order == 1 else layer.density
        # Organic 3D noise clumping for geological outcrops, scrub shrubs & crystals (replaces uniform pepper-speck crumbs!)
        use_outcrop_clump = layer.archetype in {"BOULDER", "ROCK_SPIRE", "SHRUB", "ICE_CRYSTAL"} and rule != "NEAR_PRIMARY"
        outcrop_clump_scale = (0.065 + 0.01 * ((seed_step // 53) % 4)) if use_outcrop_clump else None
        eff_density = min(0.35, base_dens * 1.75) if use_outcrop_clump else base_dens
        style_key_upper = (groundcover_style or "FOREST_MOSS_FERNS").strip().upper()
        is_vegetated_biome = style_key_upper in VEGETATED_GROUNDCOVER_STYLES
        layer_talus_affinity = 0.88 if layer.archetype == "BOULDER" else 0.0
        is_soil_vegetation = layer.archetype in {"BROADLEAF_TREE", "CONIFER_TREE"} or (
            layer.archetype == "SHRUB" and is_vegetated_biome
        )
        # Support UNDER_CANOPY cleanly on both order-2 and order-3 mid-story shrubs (falling back to flow+moisture if no canopies exist)
        use_moisture_fallback = (
            (rule == "MOIST_HOLLOWS")
            or (rule == "UNDER_CANOPY" and canopy_ref is None)
            or (layer.archetype == "SHRUB" and is_vegetated_biome and rule == "OPEN" and canopy_ref is None)
        )

        inst_out, pts_out = _build_scatter_branch(
            prop_col=col,
            density=eff_density,
            min_dist=eff_min_dist,
            min_scale=layer.min_scale,
            max_scale=layer.max_scale,
            min_h=layer.min_height_ratio,
            max_h=layer.max_height_ratio,
            max_slope=eff_max_slope,
            align_to_normal=layer.align_to_normal,
            seed_offset=seed_step,
            y_row=row_y,
            exclude_submerged=not is_shore_rule,
            min_water_clearance=w_clear,
            shoreline_only=is_shore_rule,
            thin_view_corridor=layer.thin_view_corridor,
            env_scale_mod=layer.scale_with_terrain,
            avoid_points=upstream_obstacles,
            avoid_radius=footprint_clearance,
            attract_points=primary_ref if rule == "NEAR_PRIMARY" else None,
            attract_min_dist=max(0.8, footprint_clearance),
            attract_max_dist=max(3.8, footprint_clearance * 2.6),
            moisture_or_canopy_affinity=canopy_ref if rule == "UNDER_CANOPY" else None,
            moisture_only=use_moisture_fallback,
            clump_noise_scale=outcrop_clump_scale,
            clump_from_min=0.38,
            clump_from_max=0.62,
            clump_to_min=0.04,
            clump_offset=(seed_step * 3.1, -seed_step * 2.3, seed_step * 1.3),
            talus_affinity=layer_talus_affinity,
            avoid_high_wear=is_soil_vegetation,
            apply_camera_keepout=(layer.scatter_order in {1, 2, 3}),
        )
        all_instances.append(inst_out)
        if layer.scatter_order == 1:
            primary_pts.append(pts_out)
            obstacle_pts.append(pts_out)
        elif layer.scatter_order == 2:
            canopy_pts.append(pts_out)
            obstacle_pts.append(pts_out)
        else:
            understory_pts.append(pts_out)
        row_y -= 720.0
        seed_step += 53

    t1_combined = _join_points(primary_pts, 100, row_y + 200)
    t2_combined = _join_points(canopy_pts, 100, row_y + 150)
    t1_t2_obstacles = _join_points(obstacle_pts, 100, row_y + 100)
    # Include order-3 mid-story shrubs/props in groundcover obstacle clearance so ankle-height plants never clash inside shrub stems
    gc_obstacles = _join_points(obstacle_pts + understory_pts, 100, row_y + 50)

    # --- Positive-Affinity Anchor Dressing (clusters fallen dry rubble/stones 0.8m-3.5m around order-1 landmarks) ---
    dress_col = rubble_col or groundcover_col
    if t1_combined is not None and dress_col is not None:
        dress_inst, _ = _build_scatter_branch(
            prop_col=dress_col,
            density=0.35,
            min_dist=0.45,
            min_scale=0.75,
            max_scale=1.50,
            min_h=0.0,
            max_h=0.95,
            max_slope=48.0,
            align_to_normal=0.55,
            seed_offset=seed_step,
            y_row=row_y,
            exclude_submerged=True,
            attract_points=t1_combined,
            attract_min_dist=0.80,
            attract_max_dist=3.50,
        )
        all_instances.append(dress_inst)
        row_y -= 720.0
        seed_step += 53

    # --- Shoreline Ecology (biome-scaled shoreline rocks/gravel + vegetated bank reeds when liquid water is active) ---
    style_key = (groundcover_style or "FOREST_MOSS_FERNS").strip().upper()
    shore_rock_dens = 0.26 if style_key in {"ARID_SCRUB_PEBBLES", "NONE"} else 0.68
    shore_pts_out = None
    if atmosphere.water_type == "WATER" and shore_col is not None:
        shore_inst, shore_pts_out = _build_scatter_branch(
            prop_col=shore_col,
            density=shore_rock_dens,
            min_dist=0.52,
            min_scale=0.45,
            max_scale=2.35,
            min_h=0.0,
            max_h=0.85,
            max_slope=55.0,
            align_to_normal=0.65,
            seed_offset=seed_step,
            y_row=row_y,
            exclude_submerged=False,
            shoreline_only=True,
            clump_noise_scale=0.10,
            clump_from_min=0.32,
            clump_from_max=0.60,
            clump_to_min=0.05,
            avoid_points=t1_t2_obstacles,
            avoid_radius=1.1,
        )
        all_instances.append(shore_inst)
        row_y -= 720.0
        seed_step += 53

    if atmosphere.water_type == "WATER" and shore_gravel_col is not None:
        gravel_inst, _ = _build_scatter_branch(
            prop_col=shore_gravel_col,
            density=1.6,
            min_dist=0.22,
            min_scale=0.36,
            max_scale=0.98,
            min_h=0.0,
            max_h=0.85,
            max_slope=58.0,
            align_to_normal=0.75,
            seed_offset=seed_step,
            y_row=row_y,
            exclude_submerged=False,
            shoreline_only=True,
            attract_points=shore_pts_out,
            attract_min_dist=0.20,
            attract_max_dist=2.8,
            clump_noise_scale=0.12,
            clump_from_min=0.30,
            clump_from_max=0.62,
            clump_to_min=0.05,
            avoid_points=t1_t2_obstacles,
            avoid_radius=0.80,
        )
        all_instances.append(gravel_inst)
        row_y -= 720.0
        seed_step += 53

    if atmosphere.water_type == "WATER" and bank_reeds_col is not None:
        reeds_inst, _ = _build_scatter_branch(
            prop_col=bank_reeds_col,
            density=1.6,
            min_dist=0.22,
            min_scale=0.95,
            max_scale=1.65,
            min_h=0.0,
            max_h=0.85,
            max_slope=44.0,
            align_to_normal=0.22,
            seed_offset=seed_step,
            y_row=row_y,
            exclude_submerged=False,
            min_water_clearance=0.02,
            shoreline_only=True,
            clump_noise_scale=0.12,
            clump_from_min=0.38,
            clump_from_max=0.64,
            clump_to_min=0.0,
            clump_offset=(-37.0, 29.0, 5.0),
            avoid_points=t1_t2_obstacles,
            avoid_radius=0.85,
        )
        all_instances.append(reeds_inst)
        row_y -= 720.0
        seed_step += 53

    # --- Fuller Trunk-Base Collar Dressing (0.45-0.75m ferns, woody brush, herbs, stones & twigs 0.25-2.4m around trunks!) ---
    if t2_combined is not None and trunk_collar_col is not None:
        collar_inst, _ = _build_scatter_branch(
            prop_col=trunk_collar_col,
            density=3.6,
            min_dist=0.20,
            min_scale=0.78,
            max_scale=1.42,
            min_h=0.0,
            max_h=0.94,
            max_slope=48.0,
            align_to_normal=0.48,
            seed_offset=seed_step,
            y_row=row_y,
            exclude_submerged=True,
            attract_points=t2_combined,
            attract_min_dist=0.25,
            attract_max_dist=2.4,
        )
        all_instances.append(collar_inst)
        row_y -= 720.0
        seed_step += 53

    # --- High-Contrast Multi-Patch Ecological Groundcover (lush overlapping drifts alternating with clearings!) ---
    # Community A: Shade & Moist-Gully Arching Ferns + Broadleaf Forest Herbs
    if gc_shade_col is not None:
        shade_inst, _ = _build_scatter_branch(
            prop_col=gc_shade_col,
            density=4.8,
            min_dist=0.16,
            min_scale=0.72,
            max_scale=1.22,
            min_h=0.01,
            max_h=0.82,
            max_slope=42.0,
            align_to_normal=0.45,
            seed_offset=seed_step,
            y_row=row_y,
            exclude_submerged=True,
            clump_noise_scale=0.072,
            clump_from_min=0.46,
            clump_from_max=0.62,
            clump_to_min=0.0,
            clump_offset=(11.0, 17.0, 3.0),
            moisture_or_canopy_affinity=t2_combined,
            moisture_only=(t2_combined is None),
            avoid_high_wear=True,
            avoid_points=gc_obstacles,
            avoid_radius=0.75,
        )
        all_instances.append(shade_inst)
        row_y -= 720.0
        seed_step += 53

    # Community B: Sunlit Clearings Fine Wispy Grass / Sedge Drifts (thinned off freshly scoured bare bedrock ribs!)
    if gc_grass_col is not None:
        grass_inst, _ = _build_scatter_branch(
            prop_col=gc_grass_col,
            density=5.4,
            min_dist=0.15,
            min_scale=0.75,
            max_scale=1.24,
            min_h=0.01,
            max_h=0.84,
            max_slope=44.0,
            align_to_normal=0.48,
            seed_offset=seed_step,
            y_row=row_y,
            exclude_submerged=True,
            clump_noise_scale=0.080,
            clump_from_min=0.46,
            clump_from_max=0.62,
            clump_to_min=0.0,
            clump_offset=(47.0, -31.0, 13.0),
            avoid_high_wear=True,
            avoid_points=gc_obstacles,
            avoid_radius=0.70,
        )
        all_instances.append(grass_inst)
        row_y -= 720.0
        seed_step += 53

    # Community C: Under-Canopy Leaf Litter / Arid-Volcanic-Alpine Scree Debris (boosted along talus aprons in rocky biomes!)
    if groundcover_col is not None:
        debris_talus = 0.85 if style_key not in VEGETATED_GROUNDCOVER_STYLES else 0.0
        gc_inst, _ = _build_scatter_branch(
            prop_col=groundcover_col,
            density=1.4,
            min_dist=0.40,
            min_scale=0.72,
            max_scale=1.22,
            min_h=0.01,
            max_h=0.78,
            max_slope=44.0,
            align_to_normal=0.55,
            seed_offset=seed_step,
            y_row=row_y,
            exclude_submerged=True,
            clump_noise_scale=0.14,
            clump_from_min=0.42,
            clump_from_max=0.68,
            clump_to_min=0.0,
            clump_offset=(-63.0, 52.0, -19.0),
            talus_affinity=debris_talus,
            avoid_points=gc_obstacles,
            avoid_radius=0.75,
        )
        all_instances.append(gc_inst)
        row_y -= 720.0
        seed_step += 53

    # Community D: Sparse Weathered Fallen Mossy Logs resting flush on the forest floor
    if gc_logs_col is not None:
        logs_inst, _ = _build_scatter_branch(
            prop_col=gc_logs_col,
            density=0.014,
            min_dist=5.5,
            min_scale=0.78,
            max_scale=1.22,
            min_h=0.02,
            max_h=0.68,
            max_slope=28.0,
            align_to_normal=0.75,
            seed_offset=seed_step,
            y_row=row_y,
            exclude_submerged=True,
            avoid_points=gc_obstacles,
            avoid_radius=1.6,
        )
        all_instances.append(logs_inst)

    # Join Terrain Mesh + all ecological tier instances
    final_join = nodes.new("GeometryNodeJoinGeometry")
    final_join.location = (2040, 0)
    links.new(group_in.outputs["Geometry"], final_join.inputs["Geometry"])
    for inst_sock in all_instances:
        links.new(inst_sock, final_join.inputs["Geometry"])

    links.new(final_join.outputs["Geometry"], group_out.inputs["Geometry"])
    return ng


def attach_prop_layers(
    terrain_obj: bpy.types.Object,
    layers: list[PropLayerSpec],
    parent_collection: bpy.types.Collection,
    terrain_mat_spec: TerrainMaterialSpec | None = None,
    atmosphere: AtmosphereSpec | None = None,
    groundcover_style: str = "FOREST_MOSS_FERNS",
    style_mode: str = "PHOTOREAL",
    performance_tier: str = "BALANCED",
    downloaded_pbr: dict[str, dict[str, Path]] | None = None,
    downloaded_models: dict[str, tuple[str, Path]] | None = None,
    groundcover_model_ids: list[str] | None = None,
    base_seed: int = 42,
    prefix: str = "AI_Biome",
) -> list[bpy.types.Modifier]:
    """Build procedural/hybrid/scanned prop collections and attach the unified 4-tier AI_Biome_Ecosystem modifier."""
    atmo = atmosphere or AtmosphereSpec()
    mat_spec = terrain_mat_spec or TerrainMaterialSpec()
    budget = get_performance_budget(performance_tier)
    vp_density_factor = float(budget["viewport_density_factor"])

    layers_with_cols: list[tuple[PropLayerSpec, bpy.types.Collection]] = []
    for layer in layers:
        prop_col = build_prop_collection(
            layer,
            parent_collection=parent_collection,
            style_mode=style_mode,
            performance_tier=performance_tier,
            downloaded_pbr=downloaded_pbr,
            downloaded_models=downloaded_models,
            groundcover_style=groundcover_style,
            terrain_mat_spec=mat_spec,
            prefix=prefix,
        )
        layers_with_cols.append((layer, prop_col))

    aux = _build_aux_ecology_collections(
        mat_spec,
        parent_collection=parent_collection,
        groundcover_style=groundcover_style,
        prop_layers=layers,
        style_mode=style_mode,
        downloaded_pbr=downloaded_pbr,
        downloaded_models=downloaded_models,
        groundcover_model_ids=groundcover_model_ids,
        has_liquid_water=(atmo.water_type == "WATER"),
        prefix=prefix,
    )

    ng = create_ecosystem_node_group(
        layers_with_cols=layers_with_cols,
        shore_col=aux["shore"] if atmo.water_type == "WATER" else None,
        groundcover_col=aux["gc_debris"],
        atmosphere=atmo,
        shore_gravel_col=aux["shore_gravel"] if atmo.water_type == "WATER" else None,
        bank_reeds_col=aux["bank_reeds"] if atmo.water_type == "WATER" else None,
        rubble_col=aux["rubble"],
        trunk_collar_col=aux["trunk_collar"],
        gc_shade_col=aux["gc_shade"],
        gc_grass_col=aux["gc_grass"],
        gc_logs_col=aux["gc_logs"],
        performance_tier=performance_tier,
        groundcover_style=groundcover_style,
        base_seed=base_seed,
        group_name=f"{prefix}_Ecosystem_GN",
    )

    mod = terrain_obj.modifiers.new(name="AI_Biome_Ecosystem", type="NODES")
    mod.node_group = ng
    set_modifier_input(mod, "Viewport Density Factor", vp_density_factor)
    set_modifier_input(mod, "Density Multiplier", 1.0)
    set_modifier_input(mod, "Scale Multiplier", 1.0)
    set_modifier_input(mod, "Seed", int(base_seed))
    set_modifier_input(mod, "Camera Position", (0.0, -40.0, 4.0))
    set_modifier_input(mod, "Camera Keepout Radius", 4.5)
    return [mod]
