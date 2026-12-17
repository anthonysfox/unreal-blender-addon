"""Fab / Project-native UE5 landscape surface & PCG scatter wirer (zero NAS or Blender dependency).

Wires textures and Static Meshes that already live inside the Unreal project (e.g. installed
directly via Unreal Engine 5.9 Fab MCP under ``/Game/Fab/...``, ``/Game/Megaplant_Library/...``,
or ``/Game/BiomeLibrary/...``) onto ``MI_AIBiome_Landscape_Active``, configures optimized
``v8`` PCG scatter (disabling Nanite on alpha-masked grass/fern cards), and applies scene
lighting/exposure via ``ue5_lighting.py``.

Everything above the "Unreal side" banner is plain Python (unit-tested without Unreal).
"""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path
from typing import Any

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


# ----------------------------------------------------------------------------
# Unreal side
# ----------------------------------------------------------------------------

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
    wirer = _load_sibling("ue5_catalog_wirer.py", "aibiome_wirer_fab")
    eal = unreal.EditorAssetLibrary

    defaults = mat_mod.ensure_default_textures(unreal)
    master, rebuilt = mat_mod.build_master_material(unreal, defaults)
    landscape, slug = wirer.find_landscape(unreal, landscape_slug or plan["slug"])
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
    pcg_res = wirer.wire_scatter(
        unreal, scatter, mat_mod, slots_payload, tree_meshes,
        landscape_slug or plan["slug"], plan["density_scale"], fern_meshes=fern_meshes,
        tree_proxy=plan.get("tree_proxy", True), slot_options=plan.get("slot_options"),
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
