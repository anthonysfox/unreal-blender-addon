"""Fab / Project-native UE5 landscape surface & PCG scatter wirer (zero NAS or Blender dependency).

Wires textures and Static Meshes that already live inside the Unreal project (e.g. installed
directly via Unreal Engine 5.9 Fab MCP under ``/Game/Fab/...``, ``/Game/Megaplant_Library/...``,
or ``/Game/BiomeLibrary/...``) onto ``MI_<slug>_Landscape``, configures optimized
PCG scatter (disabling Nanite on alpha-masked grass/fern cards), seats rocks, and applies
scene lighting/exposure via ``ue5_lighting.py``.

Everything above the "Unreal side" banner is plain Python (unit-tested without Unreal).
"""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path
from typing import Any, Callable

class WirerError(RuntimeError):
    """A problem with the target level, landscape, or scatter assets."""


LAYERS = ("Ground", "Cliff", "Path", "Shoreline")
LOD_OR_HELPER_RE = re.compile(
    r"(_lod\d+$|billboard|^branch_|^twig_|^decoration_|^ucx_|_collision$|patch|ground_rock|ground_root)",
    re.IGNORECASE,
)
SURFACE_TEXTURE_SPEC = {
    "base_color": (True, "TC_DEFAULT"),
    "normal": (False, "TC_NORMALMAP"),
    "orm": (False, "TC_MASKS"),
    "height": (False, "TC_GRAYSCALE"),
}


def _asset_stem(asset_path: str) -> str:
    return str(asset_path).rsplit("/", 1)[-1].split(".", 1)[0]


def classify_surface_textures(texture_paths: list[str]) -> dict[str, str]:
    """Identify base_color, normal, orm, and height maps from Fab/Megascans Texture2D asset paths."""
    out: dict[str, str] = {}
    for path in sorted(str(p) for p in texture_paths if p):
        stem = _asset_stem(path).lower()
        clean = re.sub(r"^(t_|tex_)", "", stem)
        if re.search(r"(_n$|_normal$|_nor_gl$|_norm$)", clean) or clean.endswith("_n"):
            out.setdefault("normal", path)
        elif re.search(r"(_orm$|_ordp$|_ort$|_arm$|_roughness$|_rough$)", clean):
            out.setdefault("orm", path)
        elif re.search(r"(_h$|_height$|_disp$|_displacement$)", clean):
            out.setdefault("height", path)
        elif re.search(r"(_b$|_basecolor$|_albedo$|_diff$|_diffuse$|_d$|_c$|_col$)", clean):
            out.setdefault("base_color", path)
    return out


def filter_scatter_meshes(mesh_paths: list[str], *, exclude_patterns: tuple[str, ...] = ()) -> list[str]:
    """Filter out LODs, billboards, assembly twigs/branches, and flat ground-patch discs."""
    out: list[str] = []
    extra = tuple(str(p).lower() for p in exclude_patterns if p)
    for path in sorted(str(p) for p in mesh_paths if p):
        stem = _asset_stem(path)
        low = stem.lower()
        if LOD_OR_HELPER_RE.search(low):
            continue
        if any(pat in low for pat in extra):
            continue
        out.append(path.split(".", 1)[0])
    return out


def build_fab_wire_plan(
    slug: str,
    *,
    layers: dict[str, dict[str, Any]] | None = None,
    slots: dict[str, list[str]] | None = None,
    density_scale: float = 1.0,
    disable_foliage_nanite: bool = True,
    tree_proxy: bool = True,
    slot_options: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Pure plan dict describing UE Content Browser surfaces and PCG scatter slots."""
    clean_layers: dict[str, dict[str, Any]] = {}
    for layer, info in (layers or {}).items():
        if layer not in LAYERS or not info:
            continue
        textures = dict(info.get("textures") or {})
        disp = info.get("displacement_source")
        if disp is None:
            disp = "height_map" if textures.get("height") else ("orm_b" if textures.get("orm") else None)
        clean_layers[layer] = {
            "textures": textures,
            "tiling": float(info.get("tiling") or 0.0025),
            "displacement_source": disp,
        }

    clean_slots: dict[str, list[str]] = {}
    for slot, paths in (slots or {}).items():
        clean_slots[slot] = [str(p).split(".", 1)[0] for p in paths if p]

    return {
        "slug": str(slug or "biome"),
        "layers": clean_layers,
        "slots": clean_slots,
        "density_scale": max(0.0, float(density_scale)),
        "disable_foliage_nanite": bool(disable_foliage_nanite),
        "tree_proxy": bool(tree_proxy),
        "slot_options": {slot: dict(options) for slot, options in (slot_options or {}).items()},
    }


def rock_piles_to_boulders(slots: dict[str, dict[str, Any]], size_cm: Any) -> dict[str, dict[str, Any]]:
    """Move metre-wide rocks out of the loose-stone slot: they need seating like any boulder."""
    debris = slots.get("DebrisMeshes")
    if not debris or debris.get("proxy"):
        return slots
    big = [e for e in debris["entries"] if re.search(r"rock|boulder|stone", e[0].rsplit("/", 1)[-1], re.I)
           and size_cm(e[0])[0] > 150.0 and size_cm(e[0])[1] > 15.0]
    if not big:
        return slots
    boulders = slots.get("BoulderMeshes") or {"entries": [], "proxy": False}
    have = [] if boulders.get("proxy") else list(boulders["entries"])
    weight = max(1, round(sum(w for _, w in have) / len(have))) if have else big[0][1]
    out = {**slots, "BoulderMeshes": {**boulders, "proxy": False, "entries":
                                      have + [(m, weight) for m, _ in big if m not in {h[0] for h in have}]}}
    rest = [e for e in debris["entries"] if e not in big]
    if rest:
        out["DebrisMeshes"] = {**debris, "entries": rest}
    else:
        out.pop("DebrisMeshes")
    return out


# ----------------------------------------------------------------------------
# Unreal side
# ----------------------------------------------------------------------------


def find_landscape(unreal: Any, slug: str | None) -> tuple[Any, str]:
    actor_sub = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
    found: dict[str, Any] = {}
    for actor in actor_sub.get_all_level_actors():
        if not isinstance(actor, unreal.Landscape):
            continue
        for tag in actor.tags:
            tag = str(tag)
            if tag.startswith("AIBiome:"):
                found[tag.split(":", 1)[1]] = actor
    if slug:
        if slug not in found:
            raise WirerError(f"No landscape tagged AIBiome:{slug} in this level (found: {sorted(found) or 'none'}).")
        return found[slug], slug
    if len(found) != 1:
        raise WirerError("Run import_to_unreal.py first." if not found else
                         f"Several AI Biome landscapes in this level: {sorted(found)}; pass --landscape SLUG.")
    slug = next(iter(found))
    return found[slug], slug


def _water_z(unreal: Any, scatter: Any, tag: str) -> float | None:
    for actor in scatter.find_tagged(unreal, tag, unreal.StaticMeshActor):
        if actor.get_actor_label().endswith("_Water"):
            return float(actor.get_actor_location().z)
    return None


def _landscape_world_bounds(unreal: Any, landscape: Any) -> tuple[Any, Any]:
    """Return (origin, half_extent) covering loaded World Partition LandscapeStreamingProxy actors."""
    origin, half = landscape.get_actor_bounds(False)
    if half.x > 1.0 and half.y > 1.0:
        return origin, half

    actor_sub = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
    proxies = [a for a in actor_sub.get_all_level_actors() if isinstance(a, unreal.LandscapeStreamingProxy)]
    matched = [
        p for p in proxies
        if callable(getattr(p, "get_landscape_actor", None)) and p.get_landscape_actor() == landscape
    ]
    candidates = matched or proxies
    aabbs: list[tuple[Any, Any]] = []
    for p in candidates:
        po, pe = p.get_actor_bounds(False)
        if pe.x > 1.0 and pe.y > 1.0:
            aabbs.append((po, pe))
    if not aabbs:
        return origin, half

    min_x = min(po.x - pe.x for po, pe in aabbs)
    min_y = min(po.y - pe.y for po, pe in aabbs)
    min_z = min(po.z - pe.z for po, pe in aabbs)
    max_x = max(po.x + pe.x for po, pe in aabbs)
    max_y = max(po.y + pe.y for po, pe in aabbs)
    max_z = max(po.z + pe.z for po, pe in aabbs)
    return (
        unreal.Vector((min_x + max_x) * 0.5, (min_y + max_y) * 0.5, (min_z + max_z) * 0.5),
        unreal.Vector((max_x - min_x) * 0.5, (max_y - min_y) * 0.5, (max_z - min_z) * 0.5),
    )


def _has_land_around(unreal: Any, slug: str) -> bool:
    label = f"AI_Biome_{slug}_Surroundings"
    return any(a.get_actor_label() == label for a in unreal.get_editor_subsystem(unreal.EditorActorSubsystem).get_all_level_actors())


def _mesh_size(unreal: Any, path: str) -> tuple[float, float]:
    mesh = unreal.EditorAssetLibrary.load_asset(path)
    if not isinstance(mesh, unreal.StaticMesh):
        return 0.0, 0.0
    box = mesh.get_bounding_box()
    return max(box.max.x - box.min.x, box.max.y - box.min.y), box.max.z - box.min.z


def _seat_rocks(unreal: Any, scatter: Any, mat_mod: Any, landscape: Any, slug: str, plan: dict[str, Any]) -> None:
    """Fit the plan's boulders and cliffs to the terrain and blend their bases into it."""
    placement = _load_sibling("ue5_rock_placement.py", "aibiome_rock_placement")
    if not any(b["slot"] in placement.RULES for b in plan["branches"]):
        return
    heights = placement.read_heights(unreal, landscape)
    seated, shapes = placement.bake(unreal, heights, plan["branches"], plan["water_z_cm"])
    rock_mat = _load_sibling("ue5_rock_material.py", "aibiome_rock_material")
    saved = Path(unreal.Paths.convert_relative_path_to_full(unreal.Paths.project_saved_dir()))
    ground = mat_mod.landscape_instance(unreal, landscape)
    planted = any(b["slot"] in ("GrassMeshes", "FernMeshes") for b in plan["branches"])
    plan["seated"] = seated
    tall = {m: s["tall"] for m, s in shapes.items()}
    for branch in plan["branches"]:
        for path, _ in branch["entries"] if branch["slot"] in ("DebrisMeshes", "LitterMeshes") else ():
            tall[path] = _mesh_size(unreal, path)[1]
    # The placement plane also covers lava and ice. Elevation alone cannot
    # localize wet rocks to a lake shore. Streams use their own shoreline mask.
    plan["materials"] = rock_mat.ground_rocks(unreal, mat_mod, slug, heights, tall, ground, saved / "AIBiome" / "work",
                                              dust=0.08 if planted else 0.3, match=0.2 if planted else 0.6)
    small = [b for b in plan["branches"] if b["slot"] == "PebbleMeshes"]
    if small:
        sizes = {path: 0.2 * _mesh_size(unreal, path)[1] for path, _ in small[0]["entries"]}
        looks = rock_mat.ground_rocks(unreal, mat_mod, slug, heights, sizes, ground, saved / "AIBiome" / "work",
                                      dust=0.0, match=0.3 if planted else 0.6, suffix="_Pebble")
        for branch in small:
            branch["looks"] = looks
    plan["signature"] = scatter.plan_signature(plan)


def _offline_meadow(unreal: Any, slots: dict[str, Any], scatter: Any) -> None:
    sample = "/ProceduralVegetationEditor/SampleAssets/StarterContent/Plant_01/Instances/"
    micro = scatter.split_macro_micro_slots(slots)[1]
    existing = micro.get("PlantMeshes", {}).get("entries", [])
    baked = "/Game/AIBiome/BakedPlants"
    if any(name != "PlantMeshes" for name in micro) or any(
        not path.startswith((sample, baked + "/")) for path, _ in existing
    ):
        return
    assets = unreal.EditorAssetLibrary
    candidates = sorted(assets.list_assets(baked)) if assets.does_directory_exist(baked) else []
    for path in [*candidates, sample + "Tip_Cluster", sample + "Leaf_01"]:
        if not assets.does_asset_exist(path):
            continue
        mesh = assets.load_asset(path)
        if not isinstance(mesh, unreal.StaticMesh):
            continue
        box = mesh.get_bounding_box()
        width = max(box.max.x - box.min.x, box.max.y - box.min.y)
        if width <= 0 or box.max.z <= box.min.z:
            continue
        # Use a fixed scale so the correction for a raised or centred pivot is exact.
        size = min(3.0, max(0.35, 36.0 / width))
        depth = -size * box.min.z - min(2.0, size * (box.max.z - box.min.z) * 0.10)
        slots["PlantMeshes"] = {"entries": [(path, 1)], "density": 1.8,
                                "scale": (size, size), "plant_depth": depth}
        return


def wire_scatter(unreal: Any, scatter: Any, mat_mod: Any, slot_groups: dict[str, list[list[str]]],
                 tree_meshes: list[str], slug_hint: str | None, density_scale: float,
                 fern_meshes: list[str] | None = None,
                 slots_override: dict[str, dict[str, Any]] | None = None, tree_proxy: bool = True,
                 slot_options: dict[str, dict[str, Any]] | None = None,
                 biome_id: str | None = None, groundcover: str | None = None,
                 exclusions: list[tuple[float, float, float]] | None = None,
                 configure_tile: Callable[[dict[str, Any]], None] | None = None) -> dict[str, Any]:
    """Build and generate the PCG scatter. ``slots_override`` replaces the mesh arguments."""
    landscape, slug = find_landscape(unreal, slug_hint)
    tag = f"AIBiome:{slug}"
    origin, half = _landscape_world_bounds(unreal, landscape)
    loc, scale = landscape.get_actor_location(), landscape.get_actor_scale3d()
    min_xy = (loc.x, loc.y)
    max_xy = (origin.x + half.x, origin.y + half.y)
    projection = scatter.projection_from_bounds(min_xy, max_xy, (scale.x, scale.y))
    eal = unreal.EditorAssetLibrary
    mask_path = f"{mat_mod.CONTENT_ROOT}/{slug}/{mat_mod.mask_asset_name(slug, 'path')}"
    if not eal.does_asset_exist(mask_path):
        mask_path = None
    flow_mask = f"{mat_mod.CONTENT_ROOT}/{slug}/{mat_mod.mask_asset_name(slug, 'flow')}"
    if not eal.does_asset_exist(flow_mask):
        flow_mask = None
    talus_mask = f"{mat_mod.CONTENT_ROOT}/{slug}/{mat_mod.mask_asset_name(slug, 'talus')}"
    if not eal.does_asset_exist(talus_mask):
        talus_mask = None
    slots: dict[str, Any] = {s: {"entries": scatter.weighted_entries(g)} for s, g in slot_groups.items()}
    proxy = not tree_meshes and tree_proxy
    slots["TreeMeshes"] = {"entries": [] if not tree_meshes and not tree_proxy else scatter.weighted_entries([[m] for m in tree_meshes] if tree_meshes
                                                               else [[scatter.TREE_PROXY_MESH]]), "proxy": proxy}
    if fern_meshes:
        slots["FernMeshes"] = {"entries": scatter.weighted_entries([[m] for m in fern_meshes])}
    if slots_override is not None:
        slots = dict(slots_override)
        proxy = bool(slots.get("TreeMeshes", {}).get("proxy"))
    for slot, options in (slot_options or {}).items():
        if slots.get(slot):
            slots[slot] = {**slots[slot], **options}
    slots = rock_piles_to_boulders(slots, lambda path: _mesh_size(unreal, path))
    # Broad PVE crowns need more room than the generic sapling sampler.
    trees = slots.get("TreeMeshes") or {}
    widths = [_mesh_size(unreal, mesh)[0] for mesh, _ in trees.get("entries", [])
              if mesh.startswith("/Game/AIBiome/BakedTrees/")]
    if widths:
        slots["TreeMeshes"] = {**trees, "min_extent": min(400.0, 0.30 * max(widths))}
    if groundcover == "MEADOW_GRASS" and widths:
        _offline_meadow(unreal, slots, scatter)
    plan_kwargs: dict[str, Any] = {}
    if biome_id:
        plan_kwargs["biome_id"] = biome_id
    if exclusions:
        plan_kwargs["exclusions"] = exclusions
    if flow_mask:
        plan_kwargs["flow_mask"] = flow_mask
    if talus_mask:
        plan_kwargs["talus_mask"] = talus_mask
    plan = scatter.scatter_plan(slug, slots, water_z_cm=_water_z(unreal, scatter, tag), path_mask=mask_path,
                                projection=projection, z_range_cm=(origin.z - half.z, origin.z + half.z),
                                density_scale=density_scale, area=(*min_xy, *max_xy) if _has_land_around(unreal, slug) else None,
                                **plan_kwargs)
    bounds = ((origin.x, origin.y, origin.z), (half.x, half.y, half.z))
    if not scatter.is_partitioned_extent(half.x, half.y):
        _seat_rocks(unreal, scatter, mat_mod, landscape, slug, plan)
        if configure_tile is not None:
            configure_tile(plan)
            plan["signature"] = scatter.plan_signature(plan)
        graph, rebuilt = scatter.ensure_scatter_graph(unreal, plan)
        volume = scatter.ensure_volume(unreal, plan, graph, bounds)
        result = scatter.generate(unreal, volume)
        return {"landscape": slug, "graph": plan["graph"], "graph_rebuilt": rebuilt, "volume": volume.get_actor_label(),
                "water_z_cm": plan["water_z_cm"], "path_mask": mask_path, "tree_proxy": proxy,
                "slots": {b["slot"]: len(b["entries"]) for b in plan["branches"]}, **result}

    macro_slots, micro_slots = scatter.split_macro_micro_slots(slots)
    macro_plan = scatter.scatter_plan(
        slug, macro_slots, water_z_cm=_water_z(unreal, scatter, tag), path_mask=mask_path,
        projection=projection, z_range_cm=(origin.z - half.z, origin.z + half.z),
        density_scale=density_scale, area=None, partitioned=True, **plan_kwargs,
    )
    _seat_rocks(unreal, scatter, mat_mod, landscape, slug, macro_plan)
    macro_graph, macro_rebuilt = scatter.ensure_scatter_graph(unreal, macro_plan)
    macro_volume = scatter.ensure_volume(unreal, macro_plan, macro_graph, bounds)
    macro_result = scatter.generate(unreal, macro_volume)

    ground_detail: dict[str, Any] = {"skipped": True, "instances": 0}
    if micro_slots:
        ground_plan = scatter.scatter_plan(
            slug, micro_slots, water_z_cm=_water_z(unreal, scatter, tag), path_mask=mask_path,
            projection=projection, z_range_cm=(origin.z - half.z, origin.z + half.z),
            density_scale=density_scale, area=None,
            graph_name_override=scatter.ground_detail_graph_name(slug),
            micro_only=True, **plan_kwargs,
        )
        ground_graph, ground_rebuilt = scatter.ensure_scatter_graph(unreal, ground_plan)
        ground_volume = scatter.ensure_ground_detail_volume(
            unreal, ground_plan, ground_graph, bounds, radius_cm=scatter.GROUND_DETAIL_DEFAULT_RADIUS_CM
        )
        if ground_rebuilt:
            ground_volume.get_editor_property("pcg_component").refresh_pcg_runtime_component(False)
        # Runtime PCG owns cell generation and eviction around streaming sources.
        ground_result = {"runtime": True}
        ground_detail = {
            "graph": ground_plan["graph"],
            "graph_rebuilt": ground_rebuilt,
            "volume": ground_volume.get_actor_label(),
            "slots": {b["slot"]: len(b["entries"]) for b in ground_plan["branches"]},
            **ground_result,
        }

    combined_slots = {b["slot"]: len(b["entries"]) for b in macro_plan["branches"]}
    for s_name, s_cnt in (ground_detail.get("slots") or {}).items():
        combined_slots[s_name] = s_cnt
    return {
        "landscape": slug,
        "graph": macro_plan["graph"],
        "graph_rebuilt": macro_rebuilt,
        "volume": macro_volume.get_actor_label(),
        "water_z_cm": macro_plan["water_z_cm"],
        "path_mask": mask_path,
        "tree_proxy": proxy,
        "partitioned_split": True,
        "slots": combined_slots,
        "ground_detail": ground_detail,
        **macro_result,
    }

def _load_sibling(file_name: str, mod_name: str) -> Any:
    path = Path(__file__).resolve().parent / file_name
    spec = importlib.util.spec_from_file_location(mod_name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def wire_surfaces(unreal: Any, plan: dict[str, Any], mi: Any) -> dict[str, Any]:
    """Put the plan's surface textures on a landscape instance."""
    mat_mod = _load_sibling("ue5_landscape_material.py", "aibiome_mat_fab")
    eal = unreal.EditorAssetLibrary
    defaults = mat_mod.ensure_default_textures(unreal)
    wired_layers: dict[str, Any] = {}
    for layer, info in plan["layers"].items():
        for kind, tex_path in info["textures"].items():
            if kind in SURFACE_TEXTURE_SPEC:
                tex = eal.load_asset(tex_path)
                if tex is not None:
                    srgb, comp = SURFACE_TEXTURE_SPEC[kind]
                    if mat_mod._configure_texture(unreal, tex, srgb=srgb, compression=comp):
                        eal.save_loaded_asset(tex, False)
        wiring = mat_mod.layer_wiring_updates(layer, info["textures"], info["tiling"], info["displacement_source"])
        mat_mod.apply_layer_wiring(unreal, mi, wiring, defaults)
        wired_layers[layer] = {"tiling": info["tiling"], **wiring["switches"]}

    if wired_layers:
        unreal.MaterialEditingLibrary.set_material_instance_static_switch_parameter_value(
            mi, mat_mod.USE_TEXTURES_PARAM, True
        )
        unreal.MaterialEditingLibrary.update_material_instance(mi)
        eal.save_loaded_asset(mi, False)
    return wired_layers


def apply_fab_scene(
    unreal: Any,
    plan: dict[str, Any],
    *,
    landscape_slug: str | None = None,
    biome_spec: dict[str, Any] | None = None,
    lighting: bool = True,
) -> dict[str, Any]:
    """Wire project/Fab surfaces, disable masked foliage Nanite, rebuild PCG scatter, and tune lighting."""
    mat_mod = _load_sibling("ue5_landscape_material.py", "aibiome_mat_fab")
    scatter = _load_sibling("ue5_pcg_scatter.py", "aibiome_scatter_fab")
    eal = unreal.EditorAssetLibrary

    defaults = mat_mod.ensure_default_textures(unreal)
    master, rebuilt = mat_mod.build_master_material(unreal, defaults)
    landscape, slug = find_landscape(unreal, landscape_slug or plan["slug"])
    mi = mat_mod.landscape_instance(unreal, landscape)
    if mi is None or mi.get_path_name().split(".", 1)[0] == mat_mod.biome_instance_path(slug):
        mi = mat_mod.ensure_biome_instance(unreal, master, slug)  # also moves older biomes to the current material

    wired_layers = wire_surfaces(unreal, plan, mi)

    # Disable Nanite on non-copied masked grass/fern cards unless the asset lives under NaniteFoliage/Baked*
    foliage_nanite_disabled: list[str] = []
    if plan["disable_foliage_nanite"]:
        for slot in ("GrassMeshes", "FernMeshes"):
            for mesh_path in plan["slots"].get(slot, []):
                if str(mesh_path).startswith((
                    "/Game/AIBiome/NaniteFoliage/",
                    "/Game/AIBiome/BakedPlants/",
                    "/Game/AIBiome/BakedTrees/",
                    "/Game/Fab/",
                )):
                    continue
                mesh = eal.load_asset(mesh_path)
                if mesh is None:
                    continue
                ns = mesh.get_editor_property("nanite_settings")
                if ns.get_editor_property("enabled"):
                    ns.set_editor_property("enabled", False)
                    mesh.set_editor_property("nanite_settings", ns)
                    eal.save_loaded_asset(mesh, False)
                    foliage_nanite_disabled.append(mesh_path)

    slots_payload: dict[str, list[list[str]]] = {
        s: [meshes] for s, meshes in plan["slots"].items() if s not in ("TreeMeshes", "FernMeshes") and meshes
    }
    tree_meshes = list(plan["slots"].get("TreeMeshes") or [])
    fern_meshes = list(plan["slots"].get("FernMeshes") or [])
    biome_id = str((biome_spec or {}).get("biome_id") or "").strip() or None
    pcg_res = wire_scatter(
        unreal, scatter, mat_mod, slots_payload, tree_meshes,
        landscape_slug or plan["slug"], plan["density_scale"], fern_meshes=fern_meshes,
        tree_proxy=plan.get("tree_proxy", True), slot_options=plan.get("slot_options"),
        biome_id=biome_id, groundcover=(biome_spec or {}).get("groundcover_style"),
    )

    light_res = None
    if lighting:
        light_mod = _load_sibling("ue5_lighting.py", "aibiome_light_fab")
        slug = landscape_slug or plan["slug"]
        light_res = light_mod.apply_scene_lighting(
            unreal,
            light_mod.lighting_plan(biome_spec, biome_name=slug),
            tag=f"AIBiome:{slug}",
            folder=f"AI_Biome/{slug}",
            label_prefix=f"AI_Biome_{slug}",
        )

    return {
        "material_rebuilt": rebuilt,
        "layers": wired_layers,
        "foliage_nanite_disabled": foliage_nanite_disabled,
        "pcg": pcg_res,
        "lighting": light_res,
    }
