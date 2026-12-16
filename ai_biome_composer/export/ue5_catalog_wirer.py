"""Catalog importer + biome scene wirer for Unreal Engine 5 (AI Biome Composer).

Run inside the Unreal Editor after ``import_to_unreal.py`` has created a landscape:

    py "C:/path/to/blender-addon/ai_biome_composer/export/ue5_catalog_wirer.py" --biome woodland

It reads ``catalog/asset_catalog.json`` (written by ``core/index_nas_assets.py``) and:
  1. selects complete assets for the biome plus shared ("any") ones: one surface per
     landscape layer and every cliff/boulder/debris/grass model (or an explicit manifest),
  2. imports them from the NAS into ``/Game/BiomeLibrary/<domain>/<biome>/...``, skipping
     assets already imported from the same source file (``--force-reimport`` to redo),
  3. wires the surfaces into ``MI_AIBiome_Landscape_Active`` (BaseColor/Normal/ORM/Height,
     tiling, ``<Layer>_HeightFromORM``), keeps layers without a surface procedural,
  4. builds a PCG scatter graph for the landscape (TreeMeshes, CliffMeshes, BoulderMeshes,
     DebrisMeshes, GrassMeshes) and generates it in a PCG Volume over the landscape.

Trees never come from the catalog: Static Meshes baked from Megaplants go in
``/Game/BiomeLibrary/<domain>/<biome>/Trees/``; while that folder is empty an engine cone
stands in, and re-running this script swaps the real meshes in.

The NAS is only ever read. Options:
    --biome NAME  --catalog FILE  --manifest FILE  --landscape SLUG  --force-reimport
    --no-pcg  --density-scale X  --dry-run (print the plan; works in plain Python too)

Everything above the "Unreal side" banner is plain Python (unit-tested without Unreal).
"""

from __future__ import annotations

import importlib.util
import json
import re
import sys
from pathlib import Path
from typing import Any

CATALOG_SCHEMA_VERSION = 1
CATALOG_GENERATOR = "index_nas_assets.py"
LIBRARY_ROOT = "/Game/BiomeLibrary"
LAYERS = ("Ground", "Cliff", "Path", "Shoreline")
SCATTER_HINT_SLOTS = {"cliff": "CliffMeshes", "boulder": "BoulderMeshes", "debris": "DebrisMeshes",
                      "grass": "GrassMeshes"}
NANITE_HINTS = {"cliff", "boulder", "debris", "rock", "ledge", "log", "stump"}
SURFACE_TEXTURES = {   # catalog map kind -> (asset suffix, sRGB, compression)
    "base_color": ("BaseColor", True, "TC_DEFAULT"),
    "normal": ("Normal", False, "TC_NORMALMAP"),
    "orm": ("ORM", False, "TC_MASKS"),
    "height": ("Height", False, "TC_GRAYSCALE"),
}
RESOLUTION_RANK = {"8K": 8, "4K": 4, "2K": 2, "1K": 1}
LOD_SUFFIX = re.compile(r"_LOD\d+$", re.IGNORECASE)
SOURCE_TAG = "AIBiome.Source"
STAMP_TAG = "AIBiome.SourceStamp"
MATERIAL_MODULE_FILE = "ue5_landscape_material.py"
SCATTER_MODULE_FILE = "ue5_pcg_scatter.py"
LIGHTING_MODULE_FILE = "ue5_lighting.py"


class WirerError(RuntimeError):
    """A problem the user has to fix (bad catalog, unknown manifest id, ...)."""


def default_catalog_path() -> Path:
    """<repo>/catalog/asset_catalog.json, found from this file (<repo>/ai_biome_composer/export/)."""
    return Path(__file__).resolve().parents[2] / "catalog" / "asset_catalog.json"


def load_catalog(path: Path | str) -> dict[str, Any]:
    p = Path(path)
    if not p.is_file():
        raise WirerError(f"Catalog not found: {p}. Run core/index_nas_assets.py first.")
    try:
        catalog = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise WirerError(f"Catalog {p} is not readable JSON: {exc}") from exc
    if catalog.get("generator") != CATALOG_GENERATOR or catalog.get("schema_version") != CATALOG_SCHEMA_VERSION:
        raise WirerError(f"{p} is not a schema {CATALOG_SCHEMA_VERSION} catalog from {CATALOG_GENERATOR}.")
    return catalog


def ue_name(name: str) -> str:
    """Asset/folder name safe for Unreal: letters, digits and underscores."""
    out = re.sub(r"[^A-Za-z0-9_]+", "_", str(name)).strip("_")
    return out or "asset"


def candidate_assets(catalog: dict[str, Any], biome: str) -> list[dict[str, Any]]:
    """Complete assets of this biome plus shared ones (biomes ["any"])."""
    want = biome.lower()
    return [a for a in catalog.get("assets", [])
            if a.get("complete") and ({b.lower() for b in a.get("biomes") or []} & {want, "any"})]


def biome_domain(catalog: dict[str, Any], biome: str) -> str:
    domains = sorted({a["domain"] for a in catalog.get("assets", [])
                      if (a.get("biome") or "").lower() == biome.lower() and a.get("domain")})
    if len(domains) != 1:
        raise WirerError(f"Biome {biome!r} is in domains {domains or 'none'}; expected exactly one.")
    return domains[0]


def library_folder(asset: dict[str, Any]) -> str:
    """/Game/BiomeLibrary/<domain>/<biome>/<Category>/<name> (shared: /Game/BiomeLibrary/shared/<category>/<name>)."""
    category = "Surfaces" if asset.get("asset_type") == "surface" else ue_name(asset.get("category") or "misc")
    parts = [LIBRARY_ROOT, ue_name(asset["domain"])]
    if asset.get("biome"):
        parts.append(ue_name(asset["biome"]))
    parts += [category, ue_name(asset["name"])]
    return "/".join(parts)


def trees_folder(domain: str, biome: str) -> str:
    return f"{LIBRARY_ROOT}/{ue_name(domain)}/{ue_name(biome)}/Trees"


def ferns_folder(domain: str, biome: str) -> str:
    return f"{LIBRARY_ROOT}/{ue_name(domain)}/{ue_name(biome)}/Ferns"


def _asset_tokens(asset: dict[str, Any]) -> set[str]:
    tokens = set(re.findall(r"[a-z0-9]+", str(asset.get("name") or "").lower()))
    for tag in asset.get("tags") or ():
        tokens.update(re.findall(r"[a-z0-9]+", str(tag).lower()))
    return tokens


def is_flat_ground_patch(asset: dict[str, Any]) -> bool:
    """True for wide, thin, flat-bottomed ground-patch cutouts that hover like discs on sloped terrain."""
    tokens = _asset_tokens(asset)
    if asset.get("orm_layout") == "ao_roughness_translucency" or (tokens & {"leaves", "leaf", "foliage"}):
        return False
    if "patch" in tokens:
        return True
    dims = asset.get("dimensions_m") or {}
    try:
        width = float(dims.get("width") or 0.0)
        depth = float(dims.get("depth") or 0.0)
        height = float(dims.get("height") or 0.0)
    except (TypeError, ValueError):
        return False
    span = max(width, depth)
    if span >= 1.4 and height > 0.0 and (height / span) <= 0.14:
        bounds_min = (asset.get("bounds_m") or {}).get("min")
        if not bounds_min or len(bounds_min) < 2:
            return True
        try:
            # glTF scans are Y-up: bounds_min[1] >= -0.02 means no embed skirt beneath the ground plane.
            return float(bounds_min[1]) > -0.02
        except (TypeError, ValueError):
            return True
    return False


def _surface_rank(asset: dict[str, Any], layer: str = "") -> tuple:
    is_wet_ground = layer == "Ground" and bool(_asset_tokens(asset) & {"damp", "wet", "mud", "puddle"})
    return (asset.get("displacement_source") != "height_map", -RESOLUTION_RANK.get(asset.get("resolution") or "", 0),
            is_wet_ground, asset["asset_id"].lower())


def auto_select(candidates: list[dict[str, Any]]) -> dict[str, Any]:
    """One surface per layer (height map first, then resolution, then dry Ground, then name) + scatter models."""
    layers: dict[str, dict[str, Any] | None] = {}
    for layer in LAYERS:
        options = sorted((a for a in candidates if a.get("asset_type") == "surface" and a.get("landscape_layer") == layer),
                         key=lambda a: _surface_rank(a, layer))
        layers[layer] = options[0] if options else None
    scatter: dict[str, list[dict[str, Any]]] = {}
    skipped_patches: list[str] = []
    for hint in SCATTER_HINT_SLOTS:
        opts = sorted((a for a in candidates if a.get("asset_type") == "model" and a.get("placement_hint") == hint),
                      key=lambda a: a["asset_id"].lower())
        if hint == "debris":
            non_patch = [a for a in opts if not is_flat_ground_patch(a)]
            if non_patch:
                skipped_patches.extend(a["name"] for a in opts if is_flat_ground_patch(a))
                opts = non_patch
        scatter[hint] = opts
    return {"layers": layers, "scatter": scatter, "skipped_patches": skipped_patches}


def manifest_select(candidates: list[dict[str, Any]], manifest: dict[str, Any]) -> dict[str, Any]:
    """Explicit selection: {"layers": {Layer: asset_id|null}, "scatter": {hint: [asset_id, ...]}}.

    Layers left out are not touched; scatter hints left out are empty.
    """
    by_id = {a["asset_id"]: a for a in candidates}

    def get(asset_id: str, kind: str) -> dict[str, Any]:
        asset = by_id.get(asset_id)
        if asset is None:
            raise WirerError(f"Manifest asset {asset_id!r} is not a complete asset of this biome in the catalog.")
        if asset.get("asset_type") != kind:
            raise WirerError(f"Manifest asset {asset_id!r} is a {asset.get('asset_type')}, expected a {kind}.")
        return asset

    layers: dict[str, dict[str, Any] | None] = {}
    for layer, asset_id in (manifest.get("layers") or {}).items():
        if layer not in LAYERS:
            raise WirerError(f"Manifest layer {layer!r} is not one of {', '.join(LAYERS)}.")
        layers[layer] = get(asset_id, "surface") if asset_id else None
    scatter: dict[str, list[dict[str, Any]]] = {hint: [] for hint in SCATTER_HINT_SLOTS}
    for hint, ids in (manifest.get("scatter") or {}).items():
        if hint not in SCATTER_HINT_SLOTS:
            raise WirerError(f"Manifest scatter hint {hint!r} is not one of {', '.join(SCATTER_HINT_SLOTS)}.")
        scatter[hint] = [get(i, "model") for i in ([ids] if isinstance(ids, str) else ids)]
    return {"layers": layers, "scatter": scatter}


def surface_import_plan(asset: dict[str, Any], root: Path | str) -> list[dict[str, Any]]:
    folder = library_folder(asset)
    stem = ue_name(asset["name"])
    out = []
    for kind, (suffix, srgb, compression) in SURFACE_TEXTURES.items():
        rel = (asset.get("maps") or {}).get(kind)
        if not rel:
            continue
        out.append({"kind": kind, "source": str(Path(root) / rel), "rel": rel, "folder": folder,
                    "name": f"T_{stem}_{suffix}", "asset": f"{folder}/T_{stem}_{suffix}", "srgb": srgb,
                    "compression": compression})
    return out


def model_import_plan(asset: dict[str, Any], root: Path | str) -> dict[str, Any]:
    return {"source": str(Path(root) / asset["import_file"]), "rel": asset["import_file"],
            "folder": library_folder(asset), "variants": [v["name"] for v in asset.get("variants") or []],
            "hint": asset.get("placement_hint"), "nanite": asset.get("placement_hint") in NANITE_HINTS}


def select_variant_meshes(mesh_paths: list[str], variants: list[str]) -> list[str]:
    """Static Meshes to scatter from one import: the catalog variants, never the _LODn/billboard meshes."""
    def name(path: str) -> str:
        return path.rsplit("/", 1)[-1].split(".", 1)[0]

    if variants:
        wanted = {v.lower() for v in variants}
        picked = [p for p in mesh_paths if name(p).lower() in wanted]
        if picked:
            return sorted(picked, key=lambda p: name(p).lower())
    return sorted((p for p in mesh_paths if not LOD_SUFFIX.search(name(p))), key=lambda p: name(p).lower())


def build_plan(catalog: dict[str, Any], biome: str, manifest: dict[str, Any] | None = None) -> dict[str, Any]:
    """Pure plan: which assets, where they import to, how layers and slots are wired."""
    biome = (manifest or {}).get("biome") or biome
    if not biome:
        raise WirerError("No biome given (--biome, or \"biome\" in the manifest).")
    root = catalog.get("root_path") or ""
    domain = biome_domain(catalog, biome)
    candidates = candidate_assets(catalog, biome)
    selection = manifest_select(candidates, manifest) if manifest else auto_select(candidates)
    warnings: list[str] = []
    layers: dict[str, Any] = {}
    for layer in LAYERS:
        if layer not in selection["layers"]:
            continue  # manifest left it out: untouched
        asset = selection["layers"][layer]
        if asset is None:
            warnings.append(f"No complete {layer} surface for {biome}: {layer} keeps its current look "
                            f"(add a {layer.lower()}_* surface to the NAS and re-index).")
            layers[layer] = None
            continue
        layers[layer] = {"asset_id": asset["asset_id"], "name": asset["name"],
                         "tiling": asset.get("suggested_tiling"),
                         "displacement_source": asset.get("displacement_source"),
                         "textures": surface_import_plan(asset, root)}
        if asset.get("displacement_source") is None:
            warnings.append(f"{layer} surface {asset['name']} has no height map: its displacement stays flat.")
    models = []
    for hint, assets in selection["scatter"].items():
        if not assets:
            warnings.append(f"No complete {hint} models for {biome}: {SCATTER_HINT_SLOTS[hint]} stays empty.")
        for asset in assets:
            models.append({"asset_id": asset["asset_id"], "name": asset["name"], "slot": SCATTER_HINT_SLOTS[hint],
                           **model_import_plan(asset, root)})
    for patch_name in selection.get("skipped_patches") or ():
        warnings.append(f"Skipped flat ground-patch cutout {patch_name!r} from DebrisMeshes to avoid sloped-ground floating discs.")
    return {"biome": biome, "domain": domain, "root_path": root, "catalog_hash": catalog.get("content_hash"),
            "layers": layers, "models": models, "trees_folder": trees_folder(domain, biome),
            "ferns_folder": ferns_folder(domain, biome), "warnings": warnings}


def source_stamp(path: Path | str) -> str | None:
    """size:mtime of a NAS file (stat only; the file is never opened for writing)."""
    try:
        st = Path(path).stat()
    except OSError:
        return None
    return f"{st.st_size}:{int(st.st_mtime)}"


def parse_args(argv: list[str]) -> dict[str, Any]:
    opts: dict[str, Any] = {"biome": None, "catalog": None, "manifest": None, "landscape": None,
                            "force_reimport": False, "pcg": True, "lighting": True,
                            "density_scale": 1.0, "dry_run": False}
    it = iter(argv)
    for arg in it:
        if arg in ("--biome", "--catalog", "--manifest", "--landscape"):
            opts[arg[2:]] = next(it, None)
        elif arg == "--density-scale":
            opts["density_scale"] = float(next(it, "1"))
        elif arg == "--force-reimport":
            opts["force_reimport"] = True
        elif arg == "--no-pcg":
            opts["pcg"] = False
        elif arg == "--no-lighting":
            opts["lighting"] = False
        elif arg == "--dry-run":
            opts["dry_run"] = True
    return opts


def load_manifest(path: Path | str | None) -> dict[str, Any] | None:
    if not path:
        return None
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise WirerError(f"Manifest {path} is not readable JSON: {exc}") from exc


def format_plan(plan: dict[str, Any]) -> str:
    lines = [f"Biome {plan['biome']} ({plan['domain']}) from {plan['root_path']}", "Landscape layers:"]
    for layer in LAYERS:
        if layer not in plan["layers"]:
            lines.append(f"  {layer:<10} (not in manifest: untouched)")
        elif plan["layers"][layer] is None:
            lines.append(f"  {layer:<10} - none (stays procedural)")
        else:
            info = plan["layers"][layer]
            kinds = ", ".join(t["kind"] for t in info["textures"])
            lines.append(f"  {layer:<10} {info['name']}  tiling {info['tiling']}  height {info['displacement_source']}  [{kinds}]")
    lines.append("Scatter models:")
    for m in plan["models"]:
        lines.append(f"  {m['slot']:<14} {m['name']}  ({len(m['variants']) or 1} mesh{'es' if len(m['variants']) > 1 else ''})"
                     f" -> {m['folder']}")
    lines.append(f"Trees: {plan['trees_folder']}")
    for w in plan["warnings"]:
        lines.append(f"WARNING: {w}")
    return "\n".join(lines)


# ----------------------------------------------------------------------------
# Unreal side
# ----------------------------------------------------------------------------

def _log(message: str) -> None:
    line = f"[AI Biome] {message}"
    print(line)
    try:
        import unreal
        unreal.log(line)
    except Exception:
        pass


def _here() -> Path:
    return Path(__file__).resolve().parent


def _load_sibling(file_name: str, module_name: str) -> Any:
    path = _here() / file_name
    if not path.is_file():
        raise WirerError(f"{file_name} is missing next to {Path(__file__).name}.")
    spec = importlib.util.spec_from_file_location(module_name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _stamp_matches(unreal: Any, asset: Any, stamp: str | None) -> bool:
    return bool(stamp) and unreal.EditorAssetLibrary.get_metadata_tag(asset, STAMP_TAG) == stamp


def _tag_source(unreal: Any, asset: Any, rel: str, stamp: str | None) -> None:
    eal = unreal.EditorAssetLibrary
    eal.set_metadata_tag(asset, SOURCE_TAG, rel)
    eal.set_metadata_tag(asset, STAMP_TAG, stamp or "")
    eal.save_loaded_asset(asset, False)


def import_surface(unreal: Any, mat_mod: Any, textures: list[dict[str, Any]], force: bool,
                   report: dict[str, Any]) -> dict[str, str]:
    eal = unreal.EditorAssetLibrary
    out: dict[str, str] = {}
    for t in textures:
        stamp = source_stamp(t["source"])
        settings = {"srgb": t["srgb"], "compression": t["compression"]}
        if eal.does_asset_exist(t["asset"]) and not force:
            tex = eal.load_asset(t["asset"])
            if not _stamp_matches(unreal, tex, stamp):
                report["stale"].append(t["asset"])
            if mat_mod._configure_texture(unreal, tex, **settings):
                eal.save_loaded_asset(tex, False)
            report["reused"] += 1
        else:
            if stamp is None:
                raise WirerError(f"NAS file missing: {t['source']}")
            tex = mat_mod._import_texture(unreal, Path(t["source"]), t["folder"], t["name"], **settings)
            _tag_source(unreal, tex, t["rel"], stamp)
            report["imported"] += 1
        out[t["kind"]] = t["asset"]
    return out


def _static_meshes_in(unreal: Any, folder: str) -> list[str]:
    eal = unreal.EditorAssetLibrary
    if not eal.does_directory_exist(folder):
        return []
    out = []
    for path in eal.list_assets(folder, recursive=True, include_folder=False):
        data = eal.find_asset_data(path)
        if str(data.asset_class_path.asset_name) == "StaticMesh":
            out.append(path.split(".", 1)[0])
    return out


def import_model(unreal: Any, m: dict[str, Any], force: bool, report: dict[str, Any]) -> list[str]:
    eal = unreal.EditorAssetLibrary
    stamp = source_stamp(m["source"])
    meshes = select_variant_meshes(_static_meshes_in(unreal, m["folder"]), m["variants"])
    if meshes and not force:
        if not _stamp_matches(unreal, eal.load_asset(meshes[0]), stamp):
            report["stale"].append(m["folder"])
        report["reused"] += 1
    else:
        if stamp is None:
            raise WirerError(f"NAS file missing: {m['source']}")
        if eal.does_directory_exist(m["folder"]):
            eal.delete_directory(m["folder"])
        task = unreal.AssetImportTask()
        task.set_editor_property("filename", m["source"])
        task.set_editor_property("destination_path", m["folder"])
        task.set_editor_property("automated", True)
        task.set_editor_property("replace_existing", True)
        task.set_editor_property("save", True)
        unreal.AssetToolsHelpers.get_asset_tools().import_asset_tasks([task])
        meshes = select_variant_meshes(_static_meshes_in(unreal, m["folder"]), m["variants"])
        if not meshes:
            raise WirerError(f"Import produced no Static Meshes: {m['source']} -> {m['folder']}")
        for path in meshes:
            _tag_source(unreal, eal.load_asset(path), m["rel"], stamp)
        report["imported"] += 1
    if m["nanite"]:
        for path in meshes:
            mesh = eal.load_asset(path)
            ns = mesh.get_editor_property("nanite_settings")
            if not ns.get_editor_property("enabled"):
                ns.set_editor_property("enabled", True)
                mesh.set_editor_property("nanite_settings", ns)
                eal.save_loaded_asset(mesh, False)
                report["nanite_enabled"].append(path)
    return meshes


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
    # Moss and grass already soften temperate rocks; bare sand and ash drift onto them more.
    planted = any(b["slot"] in ("GrassMeshes", "FernMeshes") for b in plan["branches"])
    plan["seated"] = seated
    tall = {m: s["tall"] for m, s in shapes.items()}
    for branch in plan["branches"]:  # loose stones are scattered by PCG, but should match the rocks they came from
        for path, _ in branch["entries"] if branch["slot"] in ("DebrisMeshes", "LitterMeshes") else ():
            tall[path] = _mesh_size(unreal, path)[1]
    plan["materials"] = rock_mat.ground_rocks(unreal, mat_mod, slug, heights, tall, ground, saved / "AIBiome" / "work",
                                              dust=0.08 if planted else 0.3, match=0.2 if planted else 0.6)
    # Pebbles are boulders made small, so the ground may only creep up a pebble's height.
    small = [b for b in plan["branches"] if b["slot"] == "PebbleMeshes"]
    if small:
        sizes = {path: 0.2 * _mesh_size(unreal, path)[1] for path, _ in small[0]["entries"]}
        looks = rock_mat.ground_rocks(unreal, mat_mod, slug, heights, sizes, ground, saved / "AIBiome" / "work",
                                      dust=0.0, match=0.3 if planted else 0.6, suffix="_Pebble")
        for branch in small:
            branch["looks"] = looks
    plan["signature"] = scatter.plan_signature(plan)


def wire_scatter(unreal: Any, scatter: Any, mat_mod: Any, slot_groups: dict[str, list[list[str]]],
                 tree_meshes: list[str], slug_hint: str | None, density_scale: float,
                 fern_meshes: list[str] | None = None,
                 slots_override: dict[str, dict[str, Any]] | None = None, tree_proxy: bool = True,
                 slot_options: dict[str, dict[str, Any]] | None = None) -> dict[str, Any]:
    """Build and generate the PCG scatter. ``slots_override`` (scatter_plan slots) replaces the mesh arguments.

    ``slot_options`` adds "density" (a multiplier) and "looks" ({mesh: [materials]}) to slots.
    """
    landscape, slug = find_landscape(unreal, slug_hint)
    tag = f"AIBiome:{slug}"
    origin, half = _landscape_world_bounds(unreal, landscape)
    loc, scale = landscape.get_actor_location(), landscape.get_actor_scale3d()
    # Vertices span actor .. actor + (res-1)*scale; bounds XY match that (Z is the height range).
    min_xy = (loc.x, loc.y)
    max_xy = (origin.x + half.x, origin.y + half.y)
    projection = scatter.projection_from_bounds(min_xy, max_xy, (scale.x, scale.y))
    mask_path = f"{mat_mod.CONTENT_ROOT}/{slug}/{mat_mod.mask_asset_name(slug, 'path')}"
    if not unreal.EditorAssetLibrary.does_asset_exist(mask_path):
        mask_path = None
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
    plan = scatter.scatter_plan(slug, slots, water_z_cm=_water_z(unreal, scatter, tag), path_mask=mask_path,
                                projection=projection, z_range_cm=(origin.z - half.z, origin.z + half.z),
                                density_scale=density_scale, area=(*min_xy, *max_xy) if _has_land_around(unreal, slug) else None)
    _seat_rocks(unreal, scatter, mat_mod, landscape, slug, plan)
    graph, rebuilt = scatter.ensure_scatter_graph(unreal, plan)
    volume = scatter.ensure_volume(unreal, plan, graph, ((origin.x, origin.y, origin.z), (half.x, half.y, half.z)))
    result = scatter.generate(unreal, volume)
    return {"landscape": slug, "graph": plan["graph"], "graph_rebuilt": rebuilt, "volume": volume.get_actor_label(),
            "water_z_cm": plan["water_z_cm"], "path_mask": mask_path, "tree_proxy": proxy,
            "slots": {b["slot"]: len(b["entries"]) for b in plan["branches"]}, **result}


def run(biome: str | None = None, *, catalog: str | None = None, manifest: str | dict | None = None,
        landscape: str | None = None, force_reimport: bool = False, pcg: bool = True,
        lighting: bool = True, density_scale: float = 1.0) -> dict[str, Any]:
    import unreal

    cat = load_catalog(catalog or default_catalog_path())
    plan = build_plan(cat, biome or "", manifest if isinstance(manifest, dict) else load_manifest(manifest))
    for w in plan["warnings"]:
        _log(f"WARNING: {w}")
    mat_mod = _load_sibling(MATERIAL_MODULE_FILE, "aibiome_landscape_material_wirer")
    report: dict[str, Any] = {"biome": plan["biome"], "imported": 0, "reused": 0, "stale": [], "nanite_enabled": [],
                              "warnings": plan["warnings"]}

    # 1. Landscape material: make sure the master is v4, then wire the selected surfaces.
    defaults = mat_mod.ensure_default_textures(unreal)
    master, rebuilt = mat_mod.build_master_material(unreal, defaults)
    try:
        target, target_slug = find_landscape(unreal, landscape)
        mi = mat_mod.landscape_instance(unreal, target) or mat_mod.ensure_biome_instance(unreal, master, target_slug)
    except WirerError:
        mi = mat_mod.ensure_active_instance(unreal, master)
    mel = unreal.MaterialEditingLibrary
    user_slots = mat_mod.layer_texture_overrides(mi)
    layers_report: dict[str, Any] = {}
    for layer in LAYERS:
        if layer not in plan["layers"]:
            continue
        info = plan["layers"][layer]
        if info is None:
            if any(name.startswith(f"{layer}_") for name in user_slots):
                layers_report[layer] = "kept your textures"
                continue
            mat_mod.apply_layer_wiring(unreal, mi, mat_mod.layer_unwired_updates(layer), defaults)
            layers_report[layer] = "procedural (no surface)"
            continue
        textures = import_surface(unreal, mat_mod, info["textures"], force_reimport, report)
        wiring = mat_mod.layer_wiring_updates(layer, textures, info["tiling"], info["displacement_source"])
        mat_mod.apply_layer_wiring(unreal, mi, wiring, defaults)
        layers_report[layer] = {"surface": info["name"], **wiring["switches"], "tiling": info["tiling"],
                                "height": wiring["textures"].get(f"{layer}_Height", "neutral" if wiring["reset_height"] else "ORM.B")}
    mel.set_material_instance_static_switch_parameter_value(mi, mat_mod.USE_TEXTURES_PARAM, True)
    mel.update_material_instance(mi)
    unreal.EditorAssetLibrary.save_loaded_asset(mi, False)
    report["material"] = {"master": master.get_path_name(), "rebuilt": rebuilt, "instance": mi.get_path_name(),
                          "compile_errors": list(mat_mod.LAST_COMPILE_ERRORS) if rebuilt else None,
                          "layers": layers_report}

    # 2. Scatter models.
    slot_groups: dict[str, list[list[str]]] = {}
    for m in plan["models"]:
        slot_groups.setdefault(m["slot"], []).append(import_model(unreal, m, force_reimport, report))

    # 3. Trees & Ferns: baked Megaplants meshes, or the engine proxy for trees.
    tree_meshes = select_variant_meshes(_static_meshes_in(unreal, plan["trees_folder"]), [])
    fern_meshes = select_variant_meshes(_static_meshes_in(unreal, plan["ferns_folder"]), [])
    if not tree_meshes:
        _log(f"TREES: no Static Meshes in {plan['trees_folder']} yet, so TreeMeshes uses the engine cone proxy. "
             f"Bake Megaplants trees to Static Meshes in that folder and re-run this script to swap them in.")
    report["trees"] = {"folder": plan["trees_folder"], "meshes": tree_meshes, "proxy": not tree_meshes}
    report["ferns"] = {"folder": plan["ferns_folder"], "meshes": fern_meshes}
    report["slots"] = {slot: sum(len(g) for g in groups) for slot, groups in slot_groups.items()}

    # 4. PCG scatter over the landscape.
    if pcg:
        scatter = _load_sibling(SCATTER_MODULE_FILE, "aibiome_pcg_scatter_wirer")
        try:
            report["pcg"] = wire_scatter(unreal, scatter, mat_mod, slot_groups, tree_meshes, landscape, density_scale,
                                         fern_meshes=fern_meshes)
        except WirerError as exc:
            report["pcg"] = {"skipped": str(exc)}
            _log(f"PCG skipped: {exc}")

    # 5. Cinematic sunlight, height fog, and bounded exposure.
    if lighting:
        light_mod = _load_sibling(LIGHTING_MODULE_FILE, "aibiome_lighting_wirer")
        slug = ue_name(plan["biome"]).lower()
        try:
            _, slug = find_landscape(unreal, landscape)
        except WirerError:
            pass
        report["lighting"] = light_mod.apply_scene_lighting(
            unreal,
            light_mod.lighting_plan(biome_name=plan["biome"]),
            tag=f"AIBiome:{slug}",
            folder=f"AI_Biome/{slug}",
            label_prefix=f"AI_Biome_{slug}",
        )
    if report["stale"]:
        _log(f"{len(report['stale'])} imported assets differ from their NAS source; re-run with --force-reimport "
             f"to refresh them.")
    _log(f"Wired {plan['biome']}: {report['imported']} imported, {report['reused']} reused.")
    _log("RESULT " + json.dumps(report, default=str))
    return report


def main(argv: list[str] | None = None) -> dict[str, Any] | None:
    opts = parse_args(list(sys.argv[1:] if argv is None else argv))
    try:
        if opts["dry_run"]:
            cat = load_catalog(opts["catalog"] or default_catalog_path())
            plan = build_plan(cat, opts["biome"] or "", load_manifest(opts["manifest"]))
            print(format_plan(plan))
            return plan
        return run(opts["biome"], catalog=opts["catalog"], manifest=opts["manifest"], landscape=opts["landscape"],
                   force_reimport=opts["force_reimport"], pcg=opts["pcg"],
                   lighting=opts["lighting"], density_scale=opts["density_scale"])
    except WirerError as exc:
        _log(f"ERROR: {exc}")
        return None


if __name__ == "__main__":
    main()
