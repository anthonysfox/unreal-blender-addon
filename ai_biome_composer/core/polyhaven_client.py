"""Zero-dependency Poly Haven CC0 REST API client (PBR textures, HDRIs, 3D models) with local caching."""

from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

POLYHAVEN_API_BASE = "https://api.polyhaven.com"
POLYHAVEN_THUMB_BASE = "https://cdn.polyhaven.com/asset_img/thumbs"
POLYHAVEN_USER_AGENT = "Blender-AIBiomeComposer/0.5 (https://github.com/ai-biome-composer)"
CATALOG_TTL_SECONDS = 24 * 3600


class PolyHavenError(RuntimeError):
    """Raised when a Poly Haven API or download operation fails."""


def get_cache_root() -> Path:
    """Return persistent local cache directory (respects AI_BIOME_CACHE_DIR env var, Blender extension path, or temp fallback)."""
    env_dir = (os.environ.get("AI_BIOME_CACHE_DIR") or "").strip()
    if env_dir:
        p = Path(env_dir)
        p.mkdir(parents=True, exist_ok=True)
        return p
    try:
        import bpy

        if hasattr(bpy.utils, "extension_path_user") and __package__:
            root_pkg = __package__.rsplit(".core", 1)[0] if __package__.endswith(".core") else __package__
            return Path(bpy.utils.extension_path_user(root_pkg, path="cache", create=True))
    except Exception:
        pass
    try:
        fallback = Path.home() / ".ai_biome_composer_cache"
        fallback.mkdir(parents=True, exist_ok=True)
        return fallback
    except OSError:
        import tempfile

        tmp = Path(tempfile.gettempdir()) / "ai_biome_composer_cache"
        tmp.mkdir(parents=True, exist_ok=True)
        return tmp


def _http_get_json(url: str, timeout_sec: float = 20.0) -> Any:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": POLYHAVEN_USER_AGENT,
            "Accept": "application/json",
        },
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
            return json.loads(resp.read().decode("utf-8", errors="replace"))
    except urllib.error.HTTPError as exc:
        raise PolyHavenError(f"Poly Haven HTTP {exc.code} for {url}") from exc
    except urllib.error.URLError as exc:
        raise PolyHavenError(f"Poly Haven network error: {exc.reason}") from exc
    except TimeoutError as exc:
        raise PolyHavenError(f"Timed out fetching {url}") from exc


def _download_file(url: str, dest_path: Path, timeout_sec: float = 45.0) -> Path:
    if dest_path.is_file() and dest_path.stat().st_size > 0:
        return dest_path
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = dest_path.with_suffix(dest_path.suffix + ".part")
    req = urllib.request.Request(
        url,
        headers={"User-Agent": POLYHAVEN_USER_AGENT},
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout_sec) as resp, open(tmp_path, "wb") as out_fh:
            while True:
                chunk = resp.read(65536)
                if not chunk:
                    break
                out_fh.write(chunk)
        os.replace(tmp_path, dest_path)
        return dest_path
    except Exception as exc:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise PolyHavenError(f"Failed downloading {url}: {exc}") from exc


def fetch_catalog(asset_type: str, cache_root: Path | None = None, force_refresh: bool = False) -> dict[str, Any]:
    """Fetch & locally cache Poly Haven's asset catalog for 'textures', 'hdris', or 'models'."""
    root = cache_root or get_cache_root()
    catalog_file = root / "polyhaven" / f"catalog_{asset_type}.json"

    if not force_refresh and catalog_file.is_file():
        age = time.time() - catalog_file.stat().st_mtime
        if age < CATALOG_TTL_SECONDS:
            try:
                return json.loads(catalog_file.read_text(encoding="utf-8"))
            except Exception:
                pass

    url = f"{POLYHAVEN_API_BASE}/assets?t={urllib.parse.quote(asset_type)}"
    data = _http_get_json(url, timeout_sec=25.0)
    if not isinstance(data, dict):
        raise PolyHavenError(f"Unexpected Poly Haven catalog response for {asset_type}")

    catalog_file.parent.mkdir(parents=True, exist_ok=True)
    try:
        catalog_file.write_text(json.dumps(data), encoding="utf-8")
    except OSError:
        pass
    return data


def _tokenize(text: str) -> set[str]:
    words = re.findall(r"[a-z0-9]+", (text or "").lower())
    stop = {"the", "and", "with", "from", "into", "that", "this", "very", "near", "over", "under", "for"}
    return {w for w in words if len(w) >= 3 and w not in stop}


def search_catalog(
    catalog: dict[str, Any],
    query_terms: str,
    required_categories: tuple[str, ...] = (),
    exclude_categories: tuple[str, ...] = (),
    limit: int = 12,
) -> list[dict[str, Any]]:
    """Rank Poly Haven catalog assets by tag/category/name relevance."""
    tokens = _tokenize(query_terms)
    req_set = {c.lower() for c in required_categories}
    exc_set = {c.lower() for c in exclude_categories}

    scored: list[tuple[float, str, dict[str, Any]]] = []
    for asset_id, meta in catalog.items():
        if not isinstance(meta, dict):
            continue
        cats = [str(c).lower() for c in (meta.get("categories") or [])]
        tags = [str(t).lower() for t in (meta.get("tags") or [])]
        name = str(meta.get("name") or asset_id).lower()

        if exc_set and any(any(ex in tok for ex in exc_set) for tok in (cats + tags)):
            continue
        if req_set and not any(any(rc in c for rc in req_set) for c in cats):
            continue

        haystack_words = _tokenize(f"{asset_id.replace('_', ' ')} {name} {' '.join(cats)} {' '.join(tags)}")
        overlap = tokens & haystack_words
        score = float(len(overlap)) * 3.0
        for tok in tokens:
            if tok in asset_id.lower():
                score += 2.2
            if any(tok in t for t in tags):
                score += 1.5
            if any(tok in c for c in cats):
                score += 1.2

        if "pure skies" in req_set:
            if any("pure skies" in c for c in cats):
                score += 6.0
            elif any("skies" in c for c in cats):
                score += 3.0

        # Slight popularity tiebreaker (download_count)
        downloads = float(meta.get("download_count") or 0)
        score += min(1.5, downloads / 150000.0)
        scored.append((score, asset_id, meta))

    scored.sort(key=lambda item: item[0], reverse=True)
    results: list[dict[str, Any]] = []
    for _, asset_id, meta in scored[:limit]:
        raw_cats = [str(c).strip() for c in (meta.get("categories") or []) if str(c).strip()][:5]
        raw_tags = [str(t).strip() for t in (meta.get("tags") or []) if str(t).strip()][:10]
        cat_low = {c.lower() for c in raw_cats}
        distinct_tags = [t for t in raw_tags if t.lower() not in cat_low][:6]
        summary_parts = [p for p in (", ".join(raw_cats[:3]), "/".join(distinct_tags[:5])) if p]
        results.append(
            {
                "id": asset_id,
                "name": str(meta.get("name") or asset_id),
                "categories": raw_cats,
                "tags": raw_tags,
                "summary": " | ".join(summary_parts) or str(meta.get("name") or asset_id),
            }
        )
    return results


def build_candidate_shortlist(prompt: str, cache_root: Path | None = None) -> dict[str, list[dict[str, Any]]]:
    """Fetch Poly Haven catalogs and build compact, high-relevance candidate menus for the AI curator."""
    tex_cat = fetch_catalog("textures", cache_root=cache_root)
    hdri_cat = fetch_catalog("hdris", cache_root=cache_root)
    model_cat = fetch_catalog("models", cache_root=cache_root)

    prompt_l = (prompt or "").lower()
    wants_night = any(w in prompt_l for w in ("night", "moon", "moonlit", "starry", "aurora", "midnight", "nocturnal"))
    wants_overcast = any(
        w in prompt_l
        for w in ("overcast", "storm", "rain", "gloomy", "thunder", "blizzard", "dense fog", "heavy fog")
    )
    wants_twilight = any(w in prompt_l for w in ("sunset", "dusk", "twilight", "golden hour", "sundown", "sunrise", "dawn"))
    wants_vegetation = bool(
        re.search(
            r"\b(forest|forests|woods|woodland|jungle|rainforest|meadow|meadows|tree|trees|pine|pines|oak|oaks|maple|maples|birch|redwood|grove|taiga|swamp|bayou|park)\b",
            prompt_l,
        )
    )
    wants_urban = bool(re.search(r"\b(city|urban|street|town|village)\b", prompt_l))

    # Prioritize clean pure-sky domes across all biomes so HDRI ground clutter never fights 3D horizon geometry
    if wants_night:
        hdri_query = f"{prompt} pure skies skies night sky stars moon outdoor"
        base_hdri_exclude: tuple[str, ...] = ("indoor", "studio", "midday", "noon")
    elif wants_overcast:
        hdri_query = f"{prompt} pure skies skies sky outdoor overcast cloudy"
        base_hdri_exclude = ("indoor", "studio")
    else:
        # Strip mist/fog/cloud words from HDRI query so clear/sunlit/twilight skies win over overcast domes
        cleaned_hdri_prompt = re.sub(
            r"\b(mist|misty|fog|foggy|cloud|clouds|cloudy|overcast|haze|hazy|shadow|shadows)\b",
            " ",
            prompt_l,
        )
        mood_terms = (
            "pure skies skies sky outdoor sunrise sunset twilight"
            if wants_twilight
            else "pure skies skies sky outdoor clear sunlit"
        )
        hdri_query = f"{cleaned_hdri_prompt} {mood_terms}"
        base_hdri_exclude = ("indoor", "studio", "overcast", "cloudy", "fog", "mist")

    extra_hdri_exclude: list[str] = []
    if not wants_urban:
        extra_hdri_exclude.extend(("urban", "city"))
    if not wants_vegetation:
        extra_hdri_exclude.extend(("forest", "trees", "woods", "meadow", "park"))
    hdri_exclude = base_hdri_exclude + tuple(extra_hdri_exclude)
    fallback_hdri_exclude = ("indoor", "studio") + tuple(extra_hdri_exclude)

    # Rely on the user prompt's own tokens + broad neutral category terms with strict outdoor filtering
    outdoor_tex_exclude = ("indoor", "interior", "studio", "fabric", "carpet", "wallpaper", "metal", "wood planks", "tiles", "ceramic", "kitchen")
    outdoor_model_exclude = ("indoor", "interior", "studio", "furniture", "food", "electronics", "tools", "kitchen", "decor", "appliances")
    return {
        "ground_textures": search_catalog(
            tex_cat,
            f"{prompt} ground terrain surface",
            required_categories=("ground", "terrain", "nature", "sand", "snow", "mud", "soil", "gravel", "rock"),
            exclude_categories=outdoor_tex_exclude + ("bricks",),
            limit=14,
        ) or search_catalog(tex_cat, f"{prompt} ground terrain", exclude_categories=outdoor_tex_exclude, limit=14),
        "cliff_textures": search_catalog(
            tex_cat,
            f"{prompt} rock cliff stone",
            required_categories=("rock", "stone", "cliff", "terrain", "ground"),
            exclude_categories=outdoor_tex_exclude,
            limit=12,
        ) or search_catalog(tex_cat, f"{prompt} rock stone", exclude_categories=outdoor_tex_exclude, limit=12),
        "bark_textures": search_catalog(
            tex_cat,
            f"{prompt} bark wood trunk",
            required_categories=("bark", "wood", "nature"),
            exclude_categories=("indoor", "interior", "fabric", "tiles", "parquet", "flooring"),
            limit=8,
        ) or search_catalog(tex_cat, "tree bark wood", exclude_categories=("indoor", "parquet", "flooring"), limit=8),
        "ruin_textures": search_catalog(
            tex_cat,
            f"{prompt} stone wall weathered",
            required_categories=("stone", "wall", "brick", "concrete", "rock"),
            exclude_categories=("indoor", "interior", "fabric", "tiles", "wallpaper"),
            limit=8,
        ) or search_catalog(tex_cat, f"{prompt} stone wall", exclude_categories=("indoor", "tiles"), limit=8),
        "hdris": search_catalog(
            hdri_cat,
            hdri_query,
            required_categories=("pure skies", "skies", "outdoor", "nature", "sunrise-sunset", "morning-afternoon", "midday", "night"),
            exclude_categories=hdri_exclude,
            limit=12,
        ) or search_catalog(hdri_cat, f"{prompt} pure skies skies outdoor sky clear", exclude_categories=fallback_hdri_exclude, limit=12),
        "models": search_catalog(
            model_cat,
            f"{prompt} nature rock stone outdoor",
            required_categories=("nature", "rock", "plants", "foliage", "outdoor", "rocks"),
            exclude_categories=outdoor_model_exclude,
            limit=14,
        ) or search_catalog(model_cat, f"{prompt} nature rock outdoor", exclude_categories=outdoor_model_exclude, limit=14),
    }


def fetch_asset_files(asset_id: str, cache_root: Path | None = None) -> dict[str, Any]:
    """Fetch & cache /files/{asset_id} metadata from Poly Haven."""
    root = cache_root or get_cache_root()
    meta_file = root / "polyhaven" / "files_meta" / f"{asset_id}.json"
    if meta_file.is_file():
        try:
            return json.loads(meta_file.read_text(encoding="utf-8"))
        except Exception:
            pass

    url = f"{POLYHAVEN_API_BASE}/files/{urllib.parse.quote(asset_id, safe='')}"
    data = _http_get_json(url, timeout_sec=20.0)
    if not isinstance(data, dict):
        raise PolyHavenError(f"Unexpected file metadata for {asset_id}")

    meta_file.parent.mkdir(parents=True, exist_ok=True)
    try:
        meta_file.write_text(json.dumps(data), encoding="utf-8")
    except OSError:
        pass
    return data


def _pick_resolution_entry(res_dict: dict[str, Any], preferred_res: tuple[str, ...]) -> tuple[str, dict[str, Any]] | None:
    if not isinstance(res_dict, dict):
        return None
    for res in preferred_res:
        if res in res_dict and isinstance(res_dict[res], dict):
            return res, res_dict[res]
    for res, val in res_dict.items():
        if isinstance(val, dict):
            return str(res), val
    return None


def _pick_format_url(fmt_dict: dict[str, Any], preferred_exts: tuple[str, ...]) -> tuple[str, str] | None:
    if not isinstance(fmt_dict, dict):
        return None
    for ext in preferred_exts:
        entry = fmt_dict.get(ext)
        if isinstance(entry, dict) and entry.get("url"):
            return ext, str(entry["url"])
    for ext, entry in fmt_dict.items():
        if isinstance(entry, dict) and entry.get("url"):
            return str(ext), str(entry["url"])
    return None


def download_pbr_texture(
    asset_id: str,
    resolution: str = "2k",
    cache_root: Path | None = None,
) -> dict[str, Path]:
    """Download Diffuse, Roughness/ARM, Normal (GL), and Displacement maps for a Poly Haven texture."""
    clean_id = (asset_id or "").strip()
    if not clean_id:
        return {}

    root = cache_root or get_cache_root()
    files_meta = fetch_asset_files(clean_id, cache_root=root)

    # Poly Haven places map keys at top-level (Diffuse, Rough, nor_gl, Displacement, arm)
    # or nested under 'textures' in some schema variants; support both cleanly.
    res_order = (resolution, "2k", "1k", "4k")
    map_candidates: dict[str, tuple[str, ...]] = {
        "diffuse": ("Diffuse", "diff", "col", "albedo"),
        "roughness": ("Rough", "rough", "arm"),
        "normal": ("nor_gl", "Normal", "nor_dx"),
        "displacement": ("Displacement", "disp", "bump"),
        "ao": ("AO", "ao"),
    }

    tex_dir = root / "polyhaven" / "textures" / clean_id / resolution
    downloaded: dict[str, Path] = {}

    nested_textures = files_meta.get("textures") if isinstance(files_meta.get("textures"), dict) else None

    for slot, keys in map_candidates.items():
        map_block = None
        matched_key = None
        for key in keys:
            if key in files_meta and isinstance(files_meta[key], dict):
                map_block = files_meta[key]
                matched_key = key
                break

        url = None
        ext = "jpg"
        if map_block is not None:
            picked_res = _pick_resolution_entry(map_block, res_order)
            if picked_res:
                picked_fmt = _pick_format_url(picked_res[1], ("jpg", "png", "exr"))
                if picked_fmt:
                    ext, url = picked_fmt
        elif nested_textures is not None:
            picked_res = _pick_resolution_entry(nested_textures, res_order)
            if picked_res:
                for key in keys:
                    if key in picked_res[1] and isinstance(picked_res[1][key], dict):
                        matched_key = key
                        picked_fmt = _pick_format_url(picked_res[1][key], ("jpg", "png", "exr"))
                        if picked_fmt:
                            ext, url = picked_fmt
                            break

        if url:
            fname = f"{clean_id}_{slot}.{ext}"
            dest = tex_dir / fname
            try:
                downloaded[slot] = _download_file(url, dest)
                if matched_key == "arm" and slot == "roughness":
                    downloaded["is_arm_packed"] = dest  # marker so shader reads Green channel
            except PolyHavenError:
                pass

    return downloaded


def download_hdri(
    asset_id: str,
    resolution: str = "2k",
    cache_root: Path | None = None,
) -> Path | None:
    """Download a Poly Haven HDRI (.hdr or .exr) into the local cache."""
    clean_id = (asset_id or "").strip()
    if not clean_id:
        return None

    root = cache_root or get_cache_root()
    files_meta = fetch_asset_files(clean_id, cache_root=root)
    hdri_block = files_meta.get("hdri")
    if not isinstance(hdri_block, dict):
        return None

    picked_res = _pick_resolution_entry(hdri_block, (resolution, "2k", "1k", "4k"))
    if not picked_res:
        return None

    picked_fmt = _pick_format_url(picked_res[1], ("hdr", "exr"))
    if not picked_fmt:
        return None

    ext, url = picked_fmt
    dest = root / "polyhaven" / "hdris" / f"{clean_id}_{picked_res[0]}.{ext}"
    return _download_file(url, dest, timeout_sec=90.0)


def download_model(
    asset_id: str,
    resolution: str = "1k",
    cache_root: Path | None = None,
) -> tuple[str, Path] | None:
    """Download a Poly Haven 3D model (.blend preferred, .gltf fallback) with all include dependencies."""
    clean_id = (asset_id or "").strip()
    if not clean_id:
        return None

    root = cache_root or get_cache_root()
    files_meta = fetch_asset_files(clean_id, cache_root=root)
    res_order = (resolution, "1k", "2k", "latest", "default")

    for fmt_key in ("blend", "gltf"):
        fmt_block = files_meta.get(fmt_key)
        if not isinstance(fmt_block, dict):
            continue
        picked_res = _pick_resolution_entry(fmt_block, res_order)
        if not picked_res:
            continue

        res_name, res_data = picked_res
        # Poly Haven nests format entry either directly (res_data["url"]) or under res_data[fmt_key]["url"]
        main_entry = res_data.get(fmt_key) if isinstance(res_data.get(fmt_key), dict) else res_data
        main_url = main_entry.get("url") if isinstance(main_entry, dict) else None
        if not main_url:
            continue

        model_dir = root / "polyhaven" / "models" / clean_id / f"{fmt_key}_{res_name}"
        main_fname = os.path.basename(urllib.parse.urlparse(str(main_url)).path) or f"{clean_id}.{fmt_key}"
        main_path = _download_file(str(main_url), model_dir / main_fname, timeout_sec=60.0)

        # Download any companion 'bin' (glTF) or 'include' texture dependencies preserving relative paths
        if isinstance(res_data.get("bin"), dict) and res_data["bin"].get("url"):
            bin_url = str(res_data["bin"]["url"])
            bin_name = os.path.basename(urllib.parse.urlparse(bin_url).path) or f"{clean_id}.bin"
            _download_file(bin_url, model_dir / bin_name, timeout_sec=60.0)

        include_map = main_entry.get("include") or res_data.get("include")
        if isinstance(include_map, dict):
            for rel_path, dep_info in include_map.items():
                if not isinstance(dep_info, dict) or not dep_info.get("url"):
                    continue
                # Sanitize relative path against traversal
                safe_rel = Path(*[p for p in Path(rel_path).parts if p not in ("", ".", "..", "/", "\\")])
                try:
                    _download_file(str(dep_info["url"]), model_dir / safe_rel, timeout_sec=45.0)
                except PolyHavenError:
                    pass

        return fmt_key, main_path

    return None
