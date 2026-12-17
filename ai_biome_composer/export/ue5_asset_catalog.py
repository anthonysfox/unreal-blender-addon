"""Unified project asset_catalog.json manager (schema v2) for AI Biome Composer.

Stores indexed UE5 project assets across the 7 canonical biome BOM slots:
  - trees             (Megaplants tree kits, PVE exports, static/skeletal trees)
  - shrubs            (woody shrubs & bushes)
  - ground_cover      (grasses, ferns, moss, heather, desert scrub)
  - debris_decals     (fallen logs, twigs, leaf litter, pine needles, decals)
  - rocks_cliffs      (boulders, rock formations, cliff assemblies)
  - terrain_materials (PBR ground/cliff/path/shoreline surface materials/textures)
  - water_shoreline   (shoreline rocks, reeds, drift, water surfaces)

Persists to ``<Project>/Saved/AIBiome/asset_catalog.json`` (with read fallback to legacy
``project_asset_index.json``). Everything above the "Unreal side" banner is plain Python.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

CATALOG_SCHEMA_VERSION = 2
CATALOG_FILENAME = "asset_catalog.json"
LEGACY_INDEX_FILENAME = "project_asset_index.json"

BOM_SLOTS: tuple[str, ...] = (
    "trees",
    "shrubs",
    "ground_cover",
    "debris_decals",
    "rocks_cliffs",
    "terrain_materials",
    "water_shoreline",
)

# Keyword heuristics for classifying UE Content Browser asset paths into the 7 BOM slots.
_SLOT_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("trees", ("tree", "oak", "maple", "beech", "birch", "spruce", "pine", "fir", "cedar", "redwood", "hemlock", "palm", "acacia", "cypress", "olive", "baobab", "krummholz", "pvg_", "pve_")),
    ("shrubs", ("shrub", "bush", "bramble", "hazel", "salal", "rhododendron", "heather", "sagebrush", "manzanita", "rosemary", "gorse", "cactus", "saguaro", "agave", "yucca", "creosote")),
    ("ground_cover", ("grass", "fern", "moss", "clover", "lichen", "sedge", "tussock", "wildflower", "weed", "groundcover", "meadow", "turf", "monstera", "banana")),
    ("debris_decals", ("debris", "litter", "twig", "branch", "log", "stump", "pinecone", "needle", "bark_chip", "scree", "pebble", "gravel", "driftwood", "decal", "deadfall", "rubble")),
    ("rocks_cliffs", ("rock", "boulder", "cliff", "stone", "basalt", "granite", "limestone", "sandstone", "slate", "outcrop", "talus", "mesa", "butte", "kopje", "lava_rock", "scoria")),
    ("water_shoreline", ("water", "shore", "river", "stream", "reed", "cattail", "kelp", "shell", "cobble", "foam", "ripple", "wet_mud", "mangrove")),
    ("terrain_materials", ("surface", "ground", "soil", "loam", "sand", "clay", "snow", "mud", "ash", "terrain", "landscape", "mi_", "m_", "t_")),
)

_SKIP_PREFIXES = ("/Engine/", "/Game/AIBiome/Defaults/", "/Game/AIBiome/UI/")


def empty_catalog() -> dict[str, Any]:
    return {
        "schema_version": CATALOG_SCHEMA_VERSION,
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "slots": {slot: [] for slot in BOM_SLOTS},
        "entries": {},
    }


def normalize_asset_path(path: str) -> str:
    clean = str(path or "").strip()
    if "." in clean.rsplit("/", 1)[-1]:
        clean = clean.rsplit(".", 1)[0]
    return clean


def classify_asset_slot(asset_path: str, asset_class: str = "", tags: list[str] | tuple[str, ...] = ()) -> str | None:
    """Classify a UE asset path + class into one of the 7 BOM slots, or None if irrelevant."""
    path = normalize_asset_path(asset_path)
    if not path or any(path.startswith(p) for p in _SKIP_PREFIXES):
        return None
    cls_low = str(asset_class or "").lower()
    haystack = " ".join([path.lower(), cls_low, " ".join(str(t).lower() for t in tags)])
    tokens = set(re.findall(r"[a-z0-9]+", haystack))

    is_material = any(k in cls_low for k in ("material", "texture"))
    is_mesh = any(k in cls_low for k in ("staticmesh", "skeletalmesh", "mesh"))

    if is_material:
        if any(tok in haystack for tok in ("decal", "litter", "puddle")):
            return "debris_decals"
        if any(tok in haystack for tok in ("water", "ocean", "river", "lake")):
            return "water_shoreline"
        return "terrain_materials"

    for slot, keywords in _SLOT_KEYWORDS:
        if slot == "terrain_materials" and is_mesh:
            continue
        for kw in keywords:
            if "_" in kw:
                if kw in haystack:
                    return slot
            elif kw in tokens or kw in haystack:
                return slot
    return None


def upsert_catalog_entry(
    catalog: dict[str, Any],
    *,
    asset_path: str,
    slot: str,
    asset_class: str = "StaticMesh",
    source: str = "project",
    species: str = "",
    family: str = "",
    biome_ids: list[str] | tuple[str, ...] = (),
    season: str = "",
    seed: int | None = None,
    bounds_cm: list[float] | tuple[float, ...] | None = None,
    fab_uid: str = "",
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Insert or update a single asset entry inside `catalog` in-place."""
    if slot not in BOM_SLOTS:
        raise ValueError(f"Unknown BOM slot {slot!r}; expected one of {BOM_SLOTS}")
    norm_path = normalize_asset_path(asset_path)
    if not norm_path:
        raise ValueError("asset_path cannot be empty")

    entries = catalog.setdefault("entries", {})
    slots = catalog.setdefault("slots", {s: [] for s in BOM_SLOTS})
    for s in BOM_SLOTS:
        slots.setdefault(s, [])

    prev = entries.get(norm_path) or {}
    prev_slot = prev.get("slot")
    if prev_slot and prev_slot != slot and norm_path in slots.get(prev_slot, []):
        slots[prev_slot].remove(norm_path)

    record: dict[str, Any] = {
        "asset_path": norm_path,
        "slot": slot,
        "asset_class": str(asset_class or prev.get("asset_class") or "StaticMesh"),
        "source": str(source or prev.get("source") or "project"),
        "species": str(species or prev.get("species") or ""),
        "family": str(family or prev.get("family") or ""),
        "biome_ids": sorted({str(b).lower() for b in (list(prev.get("biome_ids") or []) + list(biome_ids)) if b}),
        "season": str(season or prev.get("season") or ""),
        "seed": seed if seed is not None else prev.get("seed"),
        "bounds_cm": [round(float(v), 2) for v in bounds_cm[:3]] if bounds_cm and len(bounds_cm) >= 3 else prev.get("bounds_cm"),
        "fab_uid": str(fab_uid or prev.get("fab_uid") or ""),
    }
    if extra:
        record.update(extra)

    entries[norm_path] = record
    if norm_path not in slots[slot]:
        slots[slot].append(norm_path)
    catalog["schema_version"] = CATALOG_SCHEMA_VERSION
    catalog["updated_at"] = datetime.now(timezone.utc).isoformat()
    return record


def register_pve_assets(
    catalog: dict[str, Any],
    created_assets: list[str] | tuple[str, ...],
    *,
    family: str,
    species: str,
    biome_id: str,
    season: str,
    seed: int | None = None,
    mesh_type: str = "STATIC_MESH",
    source_graph: str = "",
) -> list[dict[str, Any]]:
    """Register PVE-exported Static/Skeletal Meshes into `asset_catalog.json`."""
    slot = "shrubs" if "shrub" in str(family).lower() else "trees"
    asset_cls = "SkeletalMesh" if "SKELETAL" in str(mesh_type).upper() else "StaticMesh"
    added: list[dict[str, Any]] = []
    for raw_path in created_assets:
        norm = normalize_asset_path(str(raw_path))
        if not norm:
            continue
        rec = upsert_catalog_entry(
            catalog,
            asset_path=norm,
            slot=slot,
            asset_class=asset_cls,
            source="pve",
            species=species,
            family=family,
            biome_ids=[biome_id] if biome_id else [],
            season=season,
            seed=seed,
            extra={"source_graph": source_graph, "mesh_type": str(mesh_type)},
        )
        added.append(rec)
    return added


def migrate_legacy_index(legacy: dict[str, Any]) -> dict[str, Any]:
    """Convert legacy project_asset_index.json (schema v1) into asset_catalog.json (schema v2)."""
    cat = empty_catalog()
    legacy_slot_map = {
        "TreeMeshes": "trees",
        "ShrubMeshes": "shrubs",
        "GrassMeshes": "ground_cover",
        "DebrisMeshes": "debris_decals",
        "RockMeshes": "rocks_cliffs",
        "BoulderMeshes": "rocks_cliffs",
        "Ground": "terrain_materials",
        "Cliff": "terrain_materials",
    }
    bounds_map = legacy.get("bounds_cm") or {}
    for old_slot, paths in (legacy.get("slots") or {}).items():
        target = legacy_slot_map.get(old_slot)
        if not target or not isinstance(paths, list):
            continue
        for p in paths:
            if not p:
                continue
            upsert_catalog_entry(
                cat,
                asset_path=str(p),
                slot=target,
                source="legacy_index",
                bounds_cm=bounds_map.get(str(p)),
            )
    for surf in (legacy.get("surfaces") or []):
        if isinstance(surf, dict) and surf.get("path"):
            upsert_catalog_entry(
                cat,
                asset_path=str(surf["path"]),
                slot="terrain_materials",
                asset_class="MaterialInstanceConstant",
                source="legacy_index",
            )
    return cat


def catalog_file_path(saved_dir: Path | str) -> Path:
    return Path(saved_dir) / "AIBiome" / CATALOG_FILENAME


def load_catalog(saved_dir: Path | str) -> dict[str, Any]:
    """Load asset_catalog.json (falling back cleanly to legacy project_asset_index.json if present)."""
    base = Path(saved_dir) / "AIBiome"
    cat_path = base / CATALOG_FILENAME
    if cat_path.is_file():
        try:
            raw = json.loads(cat_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict) and isinstance(raw.get("slots"), dict):
                for s in BOM_SLOTS:
                    raw["slots"].setdefault(s, [])
                raw.setdefault("entries", {})
                raw.setdefault("schema_version", CATALOG_SCHEMA_VERSION)
                return raw
        except Exception:
            pass
    legacy_path = base / LEGACY_INDEX_FILENAME
    if legacy_path.is_file():
        try:
            raw_legacy = json.loads(legacy_path.read_text(encoding="utf-8"))
            if isinstance(raw_legacy, dict):
                return migrate_legacy_index(raw_legacy)
        except Exception:
            pass
    return empty_catalog()


def save_catalog(saved_dir: Path | str, catalog: dict[str, Any]) -> Path:
    path = catalog_file_path(saved_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    catalog["schema_version"] = CATALOG_SCHEMA_VERSION
    catalog["updated_at"] = datetime.now(timezone.utc).isoformat()
    path.write_text(json.dumps(catalog, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return path


def slot_counts(catalog: dict[str, Any]) -> dict[str, int]:
    slots = catalog.get("slots") or {}
    return {slot: len(slots.get(slot) or []) for slot in BOM_SLOTS}


# ----------------------------------------------------------------------------
# Unreal side
# ----------------------------------------------------------------------------

def project_saved_dir(unreal: Any) -> Path:
    return Path(unreal.Paths.convert_relative_path_to_full(unreal.Paths.project_saved_dir()))


def reindex_project_catalog(
    unreal: Any,
    *,
    roots: tuple[str, ...] = ("/Game/Megascans", "/Game/Fab", "/Game/AIBiome/PVE", "/Game"),
    save: bool = True,
) -> dict[str, Any]:
    """Scan UE AssetRegistry into asset_catalog.json, preserving existing PVE/Fab metadata."""
    saved = project_saved_dir(unreal)
    catalog = load_catalog(saved)
    registry = unreal.AssetRegistryHelpers.get_asset_registry()
    seen: set[str] = set()

    for root in roots:
        try:
            assets = registry.get_assets_by_path(root, recursive=True) or []
        except Exception:
            continue
        for asset_data in assets:
            try:
                pkg = str(asset_data.package_name)
                if not pkg or pkg in seen:
                    continue
                seen.add(pkg)
                cls_name = str(getattr(asset_data, "asset_class_path", "") or getattr(asset_data, "asset_class", ""))
                if "." in cls_name:
                    cls_name = cls_name.rsplit(".", 1)[-1]
                slot = classify_asset_slot(pkg, cls_name)
                if slot is None:
                    continue
                source = "megascans" if "/megascans/" in pkg.lower() else (
                    "fab" if "/fab/" in pkg.lower() else (
                        "pve" if "/aibiome/pve/" in pkg.lower() else "project"
                    )
                )
                upsert_catalog_entry(
                    catalog,
                    asset_path=pkg,
                    slot=slot,
                    asset_class=cls_name or "StaticMesh",
                    source=source,
                )
            except Exception:
                continue

    if save:
        save_catalog(saved, catalog)
    return catalog
