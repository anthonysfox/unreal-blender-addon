"""Parallel background downloader for Poly Haven PBR textures, HDRIs, and 3D photogrammetry models."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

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


def download_biome_assets(
    spec: BiomeSpec,
    performance_tier: str = "BALANCED",
    use_hdri: bool = True,
    use_models: bool = True,
    progress_cb: Callable[[str], None] | None = None,
) -> DownloadedAssetBundle:
    """Download all Poly Haven assets referenced by spec concurrently into the local cache."""
    bundle = DownloadedAssetBundle()
    cache_root = get_cache_root()
    tex_res = "1k" if performance_tier == "FAST" else "2k"
    model_res = "1k" if performance_tier != "CINEMATIC" else "2k"

    tasks: list[tuple[str, str, Callable[[], object]]] = []

    tex_slots = {
        "lowland": spec.assets.lowland_texture_id,
        "cliff": spec.assets.cliff_texture_id,
        "peak": spec.assets.peak_texture_id,
        "bark": spec.assets.bark_texture_id,
        "ruin": spec.assets.ruin_texture_id,
    }
    for slot, asset_id in tex_slots.items():
        if asset_id:
            tasks.append(
                (
                    "pbr",
                    slot,
                    lambda aid=asset_id: download_pbr_texture(aid, resolution=tex_res, cache_root=cache_root),
                )
            )

    if use_hdri and spec.assets.hdri_id:
        hdri_id = spec.assets.hdri_id
        tasks.append(
            (
                "hdri",
                hdri_id,
                lambda aid=hdri_id: download_hdri(aid, resolution=tex_res, cache_root=cache_root),
            )
        )

    if use_models:
        seen_models: set[str] = set()
        for layer in spec.props:
            mid = (layer.polyhaven_model_id or "").strip()
            if mid and mid not in seen_models:
                seen_models.add(mid)
                tasks.append(
                    (
                        "model",
                        mid,
                        lambda aid=mid: download_model(aid, resolution=model_res, cache_root=cache_root),
                    )
                )
        # Auto-download up to 3 curated Poly Haven 3D groundcover/nature scans (ferns, rocks, mossy stumps/logs)
        for gc_mid in (spec.assets.groundcover_model_ids or [])[:3]:
            mid = (gc_mid or "").strip()
            if mid and mid not in seen_models:
                seen_models.add(mid)
                tasks.append(
                    (
                        "model",
                        mid,
                        lambda aid=mid: download_model(aid, resolution=model_res, cache_root=cache_root),
                    )
                )

    if not tasks:
        return bundle

    if progress_cb:
        progress_cb(f"Downloading {len(tasks)} Poly Haven CC0 assets...")

    with ThreadPoolExecutor(max_workers=min(6, len(tasks))) as pool:
        future_map = [(kind, key, pool.submit(fn)) for kind, key, fn in tasks]
        for kind, key, fut in future_map:
            try:
                res = fut.result()
                if kind == "pbr" and isinstance(res, dict) and res:
                    bundle.pbr[key] = res
                elif kind == "hdri" and isinstance(res, Path):
                    bundle.hdri_path = res
                elif kind == "model" and isinstance(res, tuple):
                    bundle.models[key] = res
            except Exception as exc:
                bundle.warnings.append(f"{kind}:{key} ({exc})")

    return bundle
