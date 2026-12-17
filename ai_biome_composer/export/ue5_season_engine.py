"""Biome-gated Season Engine for UE5: Global Foliage Actor + Z-up Snow Material Parameter Collection.

Everything above the "Unreal side" banner is plain Python (unit-tested without Unreal).
"""

from __future__ import annotations

from typing import Any

from ..core.biome_rules import (
    DEFAULT_BIOME_ID,
    infer_season_from_text,
    match_biome_id,
    normalize_season,
    resolve_season_modifiers,
)

MPC_CONTENT_FOLDER = "/Game/AIBiome"
MPC_ASSET_NAME = "MPC_AIBiome_SeasonSnow"
MPC_ASSET_PATH = f"{MPC_CONTENT_FOLDER}/{MPC_ASSET_NAME}"

MPC_SCALAR_DEFAULTS: tuple[tuple[str, float], ...] = (
    ("SnowAmount", 0.0),
    ("SnowSlopeThreshold", 0.70),
    ("SnowFloorZ", -1000000.0),
    ("Wetness", 0.0),
    ("DustAmount", 0.0),
    ("FoliageDesaturation", 0.0),
)

MPC_VECTOR_DEFAULTS: tuple[tuple[str, tuple[float, float, float, float]], ...] = (
    ("SeasonFoliageTint", (1.0, 1.0, 1.0, 1.0)),
)


def build_season_plan(
    biome_spec: dict[str, Any] | None,
    *,
    season_override: str | None = None,
    water_z_cm: float | None = None,
) -> dict[str, Any]:
    """Compute deterministic UE5 runtime parameters for Global Foliage Actor, Z-up Snow MPC, and MIs."""
    spec = dict(biome_spec or {})
    biome_id = str(spec.get("biome_id") or "").strip().lower() or match_biome_id(spec) or DEFAULT_BIOME_ID
    raw_season = season_override or spec.get("season")
    if not raw_season:
        raw_season = infer_season_from_text(
            f"{spec.get('biome_name', '')} {spec.get('mood_summary', '')} {spec.get('groundcover_style', '')}"
        )
    season = normalize_season(raw_season)
    story = spec.get("surface_story") or {}
    base_wind = float(story.get("wind_strength", 0.25))
    snow_floor = float(water_z_cm) if water_z_cm is not None else -1000000.0

    mods = resolve_season_modifiers(
        biome_id,
        season,
        base_wind_strength=base_wind,
        snow_floor_z_cm=snow_floor,
    )
    snow_mpc = mods["snow_mpc"]
    return {
        "biome_id": mods["biome_id"],
        "season": mods["season"],
        "effective_season_mode": mods["effective_season_mode"],
        "supports_snow": mods["supports_snow"],
        "deciduous_leaf_drop": mods["deciduous_leaf_drop"],
        "mpc_path": MPC_ASSET_PATH,
        "global_foliage": dict(mods["global_foliage"]),
        "snow_mpc_scalars": {
            "SnowAmount": float(snow_mpc["SnowAmount"]),
            "SnowSlopeThreshold": float(snow_mpc["SnowSlopeThreshold"]),
            "SnowFloorZ": float(snow_mpc["SnowFloorZ"]),
            "Wetness": float(snow_mpc["Wetness"]),
            "DustAmount": float(snow_mpc["DustAmount"]),
            "FoliageDesaturation": float(snow_mpc["FoliageDesaturation"]),
        },
        "snow_mpc_vectors": {
            "SeasonFoliageTint": tuple(float(c) for c in snow_mpc["SeasonFoliageTint"][:4]),
        },
        "ground_mi_scalars": {
            "Snow": float(snow_mpc["SnowAmount"]),
            "Wetness": float(snow_mpc["Wetness"]),
            "Dust": float(snow_mpc["DustAmount"]),
            "SnowFloor": float(snow_mpc["SnowFloorZ"]),
        },
        "pve_modifiers": dict(mods["pve_modifiers"]),
    }


# ----------------------------------------------------------------------------
# Unreal side
# ----------------------------------------------------------------------------

def _log(message: str) -> None:
    line = f"[AI Biome Season] {message}"
    print(line)
    try:
        import unreal
        unreal.log(line)
    except Exception:
        pass


def ensure_season_mpc(unreal: Any) -> Any | None:
    """Load or create /Game/AIBiome/MPC_AIBiome_SeasonSnow with all required scalar & vector params."""
    eal = unreal.EditorAssetLibrary
    mpc = eal.load_asset(MPC_ASSET_PATH) if eal.does_asset_exist(MPC_ASSET_PATH) else None
    if mpc is None:
        factory_cls = getattr(unreal, "MaterialParameterCollectionFactoryNew", None)
        mpc_cls = getattr(unreal, "MaterialParameterCollection", None)
        if factory_cls is None or mpc_cls is None:
            _log("MaterialParameterCollection factory unavailable on this engine build; skipping MPC creation.")
            return None
        mpc = unreal.AssetToolsHelpers.get_asset_tools().create_asset(
            MPC_ASSET_NAME, MPC_CONTENT_FOLDER, mpc_cls, factory_cls()
        )
        if mpc is None:
            _log(f"Could not create {MPC_ASSET_PATH}.")
            return None

    changed = False
    try:
        scalars = list(mpc.get_editor_property("scalar_parameters") or [])
        existing_scalars = {str(p.get_editor_property("parameter_name")) for p in scalars}
        for name, default_val in MPC_SCALAR_DEFAULTS:
            if name not in existing_scalars:
                param = unreal.CollectionScalarParameter()
                param.set_editor_property("parameter_name", unreal.Name(name))
                param.set_editor_property("default_value", float(default_val))
                scalars.append(param)
                changed = True
        if changed:
            mpc.set_editor_property("scalar_parameters", scalars)

        vectors = list(mpc.get_editor_property("vector_parameters") or [])
        existing_vectors = {str(p.get_editor_property("parameter_name")) for p in vectors}
        vec_changed = False
        for name, rgba in MPC_VECTOR_DEFAULTS:
            if name not in existing_vectors:
                param = unreal.CollectionVectorParameter()
                param.set_editor_property("parameter_name", unreal.Name(name))
                param.set_editor_property("default_value", unreal.LinearColor(*rgba))
                vectors.append(param)
                vec_changed = True
        if vec_changed:
            mpc.set_editor_property("vector_parameters", vectors)
            changed = True
    except Exception as exc:
        _log(f"Could not inspect/populate MPC parameter definitions ({exc}).")

    if changed:
        eal.save_loaded_asset(mpc, False)
    return mpc


def apply_season_mpc(unreal: Any, season_plan: dict[str, Any], *, world: Any | None = None) -> dict[str, Any]:
    """Push scalar & vector values into MPC_AIBiome_SeasonSnow (both defaults and live world instance)."""
    mpc = ensure_season_mpc(unreal)
    if mpc is None:
        return {"mpc_updated": False, "mpc_path": MPC_ASSET_PATH}

    if world is None:
        try:
            world = unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem).get_editor_world()
        except Exception:
            world = None

    mat_lib = getattr(unreal, "MaterialLibrary", None)
    updated_scalars: list[str] = []
    updated_vectors: list[str] = []

    if mat_lib is not None and world is not None:
        for name, val in (season_plan.get("snow_mpc_scalars") or {}).items():
            try:
                mat_lib.set_scalar_parameter_value(world, mpc, unreal.Name(name), float(val))
                updated_scalars.append(name)
            except Exception:
                pass
        for name, rgba in (season_plan.get("snow_mpc_vectors") or {}).items():
            try:
                mat_lib.set_vector_parameter_value(world, mpc, unreal.Name(name), unreal.LinearColor(*rgba))
                updated_vectors.append(name)
            except Exception:
                pass

    try:
        scalars = list(mpc.get_editor_property("scalar_parameters") or [])
        for p in scalars:
            pname = str(p.get_editor_property("parameter_name"))
            if pname in (season_plan.get("snow_mpc_scalars") or {}):
                p.set_editor_property("default_value", float(season_plan["snow_mpc_scalars"][pname]))
        mpc.set_editor_property("scalar_parameters", scalars)

        vectors = list(mpc.get_editor_property("vector_parameters") or [])
        for p in vectors:
            pname = str(p.get_editor_property("parameter_name"))
            if pname in (season_plan.get("snow_mpc_vectors") or {}):
                rgba = season_plan["snow_mpc_vectors"][pname]
                p.set_editor_property("default_value", unreal.LinearColor(*rgba))
        mpc.set_editor_property("vector_parameters", vectors)
        unreal.EditorAssetLibrary.save_loaded_asset(mpc, False)
    except Exception as exc:
        _log(f"MPC default persistence warning: {exc}")

    return {
        "mpc_updated": True,
        "mpc_path": MPC_ASSET_PATH,
        "scalars": updated_scalars,
        "vectors": updated_vectors,
    }


def apply_global_foliage_season(unreal: Any, season_plan: dict[str, Any]) -> dict[str, Any]:
    """Update Global Foliage Actor wind & seasonal parameters when present in the active level."""
    gf = season_plan.get("global_foliage") or {}
    actor_sub = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
    updated_actors: list[str] = []

    for actor in actor_sub.get_all_level_actors():
        cls_name = actor.get_class().get_name()
        label = actor.get_actor_label()
        if "GlobalFoliage" not in cls_name and "GlobalFoliage" not in label:
            continue
        for prop_name, value in (
            ("wind_strength", gf.get("wind_strength")),
            ("wind_noise", gf.get("wind_noise")),
            ("wind_speed", gf.get("wind_speed")),
        ):
            if value is None:
                continue
            try:
                actor.set_editor_property(prop_name, float(value))
            except Exception:
                pass
        tint = gf.get("foliage_tint_rgb")
        if tint and len(tint) >= 3:
            for tint_prop in ("season_tint", "foliage_tint", "global_tint"):
                try:
                    actor.set_editor_property(
                        tint_prop,
                        unreal.LinearColor(float(tint[0]), float(tint[1]), float(tint[2]), 1.0),
                    )
                    break
                except Exception:
                    pass
        snow_val = (season_plan.get("snow_mpc_scalars") or {}).get("SnowAmount")
        if snow_val is not None:
            for snow_prop in ("snow_amount", "global_snow", "snow_intensity"):
                try:
                    actor.set_editor_property(snow_prop, float(snow_val))
                    break
                except Exception:
                    pass
        updated_actors.append(label)

    return {"global_foliage_actors": updated_actors}


def apply_season(
    unreal: Any,
    biome_spec: dict[str, Any] | None,
    *,
    season_override: str | None = None,
    water_z_cm: float | None = None,
    landscape_mi: Any | None = None,
) -> dict[str, Any]:
    """End-to-end UE5 season application: MPC_AIBiome_SeasonSnow + Global Foliage Actor + optional MI sync."""
    plan = build_season_plan(biome_spec, season_override=season_override, water_z_cm=water_z_cm)
    mpc_res = apply_season_mpc(unreal, plan)
    gf_res = apply_global_foliage_season(unreal, plan)

    mi_synced = False
    if landscape_mi is not None:
        try:
            mel = unreal.MaterialEditingLibrary
            for name, val in plan["ground_mi_scalars"].items():
                mel.set_material_instance_scalar_parameter_value(landscape_mi, name, float(val))
            mel.update_material_instance(landscape_mi)
            unreal.EditorAssetLibrary.save_loaded_asset(landscape_mi, False)
            mi_synced = True
        except Exception as exc:
            _log(f"Could not sync season weather params onto landscape MI: {exc}")

    return {
        "biome_id": plan["biome_id"],
        "season": plan["season"],
        "effective_season_mode": plan["effective_season_mode"],
        "mpc": mpc_res,
        "global_foliage": gf_res,
        "landscape_mi_synced": mi_synced,
        "pve_modifiers": plan["pve_modifiers"],
    }
