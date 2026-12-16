"""Parallel background downloader for Poly Haven / ambientCG PBR textures, HDRIs, and 3D photogrammetry models."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from .ambientcg_client import download_ambientcg_pbr, is_ambientcg_id
from .polyhaven_client import (
    download_hdri,
    download_model,
    download_pbr_texture,
    get_cache_root,
)
from .schema import BiomeSpec


@dataclass
class DownloadedAssetBundle:
    pbr: dict[str, dict[str, Path]] = field(default_factory=dict)
    models: dict[str, tuple[str, Path]] = field(default_factory=dict)
    hdri_path: Path | None = None
    warnings: list[str] = field(default_factory=list)


def download_texture_set(asset_id: str, tex_res: str, cache_root: Path) -> dict[str, Path]:
    """Route 'acg:' IDs to ambientCG ('2K'/'1K' JPG ZIP) and every other ID to Poly Haven ('2k'/'1k')."""
    if is_ambientcg_id(asset_id):
        return download_ambientcg_pbr(asset_id, resolution=tex_res.upper(), cache_root=cache_root)
    return download_pbr_texture(asset_id, resolution=tex_res.lower(), cache_root=cache_root)


def download_biome_assets(
    spec: BiomeSpec,
    performance_tier: str = "BALANCED",
    use_hdri: bool = True,
    use_models: bool = True,
    progress_cb: Callable[[str], None] | None = None,
) -> DownloadedAssetBundle:
    """Download all Poly Haven / ambientCG assets referenced by spec concurrently into the local cache."""
    bundle = DownloadedAssetBundle()
    cache_root = get_cache_root()
    tex_res = "1k" if performance_tier == "FAST" else "2k"
    model_res = "1k" if performance_tier != "CINEMATIC" else "2k"

    # (kind, key, fn, slots): texture IDs shared by several slots (e.g. lowland + peak) download once.
    tasks: list[tuple[str, str, Callable[[], object], tuple[str, ...]]] = []

    tex_slots = {
        "lowland": spec.assets.lowland_texture_id,
        "cliff": spec.assets.cliff_texture_id,
        "rock": spec.assets.rock_texture_id,
        "peak": spec.assets.peak_texture_id,
        "bark": spec.assets.bark_texture_id,
        "ruin": spec.assets.ruin_texture_id,
    }
    slots_by_id: dict[str, list[str]] = {}
    for slot, asset_id in tex_slots.items():
        clean = (asset_id or "").strip()
        if clean:
            slots_by_id.setdefault(clean, []).append(slot)
    for asset_id, slots in slots_by_id.items():
        tasks.append(
            (
                "pbr",
                asset_id,
                lambda aid=asset_id: download_texture_set(aid, tex_res, cache_root),
                tuple(slots),
            )
        )

    if use_hdri and spec.assets.hdri_id:
        hdri_id = spec.assets.hdri_id
        tasks.append(
            (
                "hdri",
                hdri_id,
                lambda aid=hdri_id: download_hdri(aid, resolution=tex_res, cache_root=cache_root),
                (),
            )
        )

    if use_models:
        seen_models: set[str] = set()
        model_ids = [(layer.polyhaven_model_id or "").strip() for layer in spec.props]
        # Auto-download up to 3 curated Poly Haven 3D groundcover/nature scans (ferns, rocks, mossy stumps/logs)
        model_ids += [(gc_mid or "").strip() for gc_mid in (spec.assets.groundcover_model_ids or [])[:3]]
        for mid in model_ids:
            if mid and mid not in seen_models:
                seen_models.add(mid)
                tasks.append(
                    (
                        "model",
                        mid,
                        lambda aid=mid: download_model(aid, resolution=model_res, cache_root=cache_root),
                        (),
                    )
                )

    if not tasks:
        return bundle

    if progress_cb:
        acg_count = sum(1 for kind, key, _, _ in tasks if kind == "pbr" and is_ambientcg_id(key))
        sources = "Poly Haven + ambientCG" if acg_count else "Poly Haven"
        progress_cb(f"Downloading {len(tasks)} {sources} CC0 assets...")

    with ThreadPoolExecutor(max_workers=min(6, len(tasks))) as pool:
        future_map = [(kind, key, slots, pool.submit(fn)) for kind, key, fn, slots in tasks]
        for kind, key, slots, fut in future_map:
            try:
                res = fut.result()
                if kind == "pbr" and isinstance(res, dict) and res:
                    for slot in slots:
                        bundle.pbr[slot] = res
                elif kind == "hdri" and isinstance(res, Path):
                    bundle.hdri_path = res
                elif kind == "model" and isinstance(res, tuple):
                    bundle.models[key] = res
            except Exception as exc:
                bundle.warnings.append(f"{kind}:{key} ({exc})")

    return bundle
