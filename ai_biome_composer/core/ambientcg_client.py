"""Zero-dependency ambientCG (API v3) CC0 PBR material client with local caching.

ambientCG IDs are exposed to the rest of the add-on with an ``acg:`` prefix (e.g. ``acg:Rock035``) so they coexist
with Poly Haven IDs in ``BiomeSpec.assets`` without schema changes. Pure Python (zero bpy).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from .biome_reference import prompt_keywords
from .polyhaven_client import get_cache_root

AMBIENTCG_API_V3 = "https://ambientCG.com/api/v3/assets"
AMBIENTCG_USER_AGENT = "Blender-AIBiomeComposer/1.4 (https://github.com/ai-biome-composer)"
ACG_PREFIX = "acg:"
SEARCH_TTL_SECONDS = 24 * 3600
MAX_MAP_BYTES = 256 * 1024 * 1024  # zip-bomb guard per extracted map

# Indoor / architectural noise never wanted on outdoor terrain (matched against tags and the ID family).
INDOOR_EXCLUDE_TERMS = ("tiles", "planks", "fabric", "brick", "parquet", "carpet", "metal", "wallpaper")
# Natural material families allowed per slot (ID family = leading letters of the ID, e.g. 'Rock' in 'Rock035').
# An allowlist is needed because e.g. 'sandstone' / 'granite' searches return Tiles, Bricks, and polished slabs.
TERRAIN_FAMILIES = frozenset(
    {"ground", "rock", "rocks", "gravel", "sand", "snow", "ice", "moss", "grass", "lava", "mud", "soil", "dirt", "cliff", "stone", "pebbles", "clay"}
)
BARK_FAMILIES = frozenset({"bark"})

# 'acg:' + ID must fit PolyHavenAssetsSpec's 64-char ID truncation.
_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_\-]{0,59}$")
_FAMILY_RE = re.compile(r"^[A-Za-z]+")
_RESOLUTIONS = ("1K", "2K", "4K", "8K")

# Prompt keyword -> ambientCG tag query (ambientCG ANDs query words, so queries stay 1-2 words).
_GROUND_QUERY_RULES: tuple[tuple[frozenset[str], str], ...] = (
    (frozenset({"sand", "sandy", "dune", "erg", "sahara", "beach", "oasis", "namib", "gobi"}), "sand"),
    (frozenset({"desert", "arid", "badland", "badlands", "mesa", "canyon", "wadi", "mojave", "atacama", "butte"}), "desert"),
    (
        frozenset({"snow", "snowy", "snowfield", "arctic", "tundra", "polar", "antarctic", "blizzard", "winter", "alpine", "glacier", "glacial", "glaciated", "snowcapped"}),
        "snow",
    ),
    (frozenset({"ice", "icy", "frozen", "iceberg", "glacier", "glacial"}), "ice"),
    (frozenset({"lava", "magma", "molten"}), "lava"),
    (frozenset({"moss", "mossy", "rainforest", "fern", "gorge", "damp", "lush"}), "moss"),
    (frozenset({"autumn", "fall", "leaf", "leaves", "maple", "momiji", "foliage"}), "leaves"),
    (frozenset({"forest", "wood", "woods", "woodland", "taiga", "boreal", "jungle", "pine", "conifer", "spruce", "redwood"}), "forest"),
    (
        frozenset({"grass", "grassy", "meadow", "savanna", "savannah", "prairie", "plain", "plains", "steppe", "grassland", "pasture", "highland", "moor", "moorland", "glen"}),
        "grass",
    ),
    (frozenset({"marsh", "swamp", "wetland", "bog", "bayou", "mud", "muddy", "fen", "mangrove", "delta"}), "mud"),
    (
        frozenset({"gravel", "pebble", "rocky", "stony", "scree", "riverbed", "river", "creek", "stream", "volcanic", "volcano", "caldera", "crater", "basalt", "obsidian", "cinder", "scoria", "ash", "moraine"}),
        "gravel",
    ),
    (frozenset({"soil", "dirt", "field", "farmland", "earth", "playa", "salt", "lakebed"}), "dirt"),
)
_MOSSY_CLIFF_WORDS = frozenset({"moss", "mossy", "rainforest", "fern", "gorge", "damp", "lush", "jungle", "forest"})
_RED_CLIFF_WORDS = frozenset({"red", "redrock", "sandstone", "mesa", "butte", "canyon", "sedona", "utah", "arizona", "zion"})
_VEGETATION_WORDS = frozenset(
    {"forest", "woods", "woodland", "jungle", "rainforest", "tree", "trees", "pine", "oak", "maple", "birch", "redwood", "grove", "taiga", "boreal", "conifer", "spruce", "swamp", "bayou"}
)

# (slot key, filename suffixes) — maps extracted files to the dict shape material_builder expects.
_MAP_SUFFIXES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("diffuse", ("_color", "_basecolor", "_albedo", "_diffuse")),
    ("roughness", ("_roughness",)),
    ("normal", ("_normalgl",)),  # OpenGL normals only; DirectX maps would need a green flip
    ("displacement", ("_displacement", "_height")),
    ("ao", ("_ambientocclusion", "_ao")),
)
_IMAGE_EXTS = (".jpg", ".jpeg", ".png")

_LOCKS_GUARD = threading.Lock()
_ASSET_LOCKS: dict[str, threading.Lock] = {}


class AmbientCGError(RuntimeError):
    """Raised when an ambientCG API or download operation fails."""


def is_ambientcg_id(asset_id: str) -> bool:
    return str(asset_id or "").strip().lower().startswith(ACG_PREFIX)


def strip_acg_prefix(asset_id: str) -> str:
    """Return the bare ambientCG ID ('acg:Rock035' -> 'Rock035'), or '' if it is not a safe ID."""
    clean = str(asset_id or "").strip()
    if clean.lower().startswith(ACG_PREFIX):
        clean = clean[len(ACG_PREFIX):].strip()
    return clean if _ID_RE.match(clean) else ""


def _asset_family(raw_id: str) -> str:
    m = _FAMILY_RE.match(raw_id or "")
    return m.group(0).lower() if m else ""


def _asset_lock(key: str) -> threading.Lock:
    with _LOCKS_GUARD:
        lock = _ASSET_LOCKS.get(key)
        if lock is None:
            lock = _ASSET_LOCKS[key] = threading.Lock()
        return lock


def _http_get_json(url: str, timeout_sec: float = 20.0) -> Any:
    req = urllib.request.Request(
        url,
        headers={"User-Agent": AMBIENTCG_USER_AGENT, "Accept": "application/json"},
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
            return json.loads(resp.read().decode("utf-8", errors="replace"))
    except urllib.error.HTTPError as exc:
        raise AmbientCGError(f"ambientCG HTTP {exc.code} for {url}") from exc
    except urllib.error.URLError as exc:
        raise AmbientCGError(f"ambientCG network error: {exc.reason}") from exc
    except (TimeoutError, json.JSONDecodeError) as exc:
        raise AmbientCGError(f"ambientCG request failed for {url}: {exc}") from exc


def _require_ambientcg_url(url: str) -> str:
    parsed = urllib.parse.urlparse(str(url or ""))
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https" or not (host == "ambientcg.com" or host.endswith(".ambientcg.com")):
        raise AmbientCGError(f"Refusing non-ambientCG download URL: {url}")
    return str(url)


def _download_file(url: str, dest_path: Path, timeout_sec: float = 120.0) -> Path:
    if dest_path.is_file() and dest_path.stat().st_size > 0:
        return dest_path
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = dest_path.with_suffix(dest_path.suffix + ".part")
    req = urllib.request.Request(url, headers={"User-Agent": AMBIENTCG_USER_AGENT}, method="GET")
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
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise AmbientCGError(f"Failed downloading {url}: {exc}") from exc


def build_search_url(query: str, limit: int = 12) -> str:
    params = {
        "type": "material",
        "q": (query or "").strip(),
        "sort": "popular",
        "limit": str(max(1, min(100, int(limit)))),
        "include": "tags,title,downloads,maps",
    }
    return f"{AMBIENTCG_API_V3}?{urllib.parse.urlencode(params)}"


def _cache_asset_meta(root: Path, asset: dict[str, Any]) -> None:
    raw_id = strip_acg_prefix(str(asset.get("id") or ""))
    if not raw_id or not isinstance(asset.get("downloads"), list):
        return
    meta_file = root / "ambientcg" / "assets" / f"{raw_id}.json"
    try:
        meta_file.parent.mkdir(parents=True, exist_ok=True)
        meta_file.write_text(json.dumps(asset), encoding="utf-8")
    except OSError:
        pass


def search_ambientcg_raw(
    query: str,
    limit: int = 12,
    cache_root: Path | None = None,
    force_refresh: bool = False,
    timeout_sec: float = 20.0,
) -> list[dict[str, Any]]:
    """Return raw ambientCG v3 asset dicts for a material query (24-hour local JSON cache, stale cache on outage)."""
    root = cache_root or get_cache_root()
    url = build_search_url(query, limit=limit)
    cache_file = root / "ambientcg" / "search" / f"{hashlib.sha1(url.encode('utf-8')).hexdigest()[:20]}.json"

    def _read_cache() -> list[dict[str, Any]] | None:
        try:
            cached = json.loads(cache_file.read_text(encoding="utf-8"))
            assets = cached.get("assets") if isinstance(cached, dict) else None
            return [a for a in assets if isinstance(a, dict)] if isinstance(assets, list) else None
        except (OSError, ValueError):
            return None

    if not force_refresh and cache_file.is_file() and time.time() - cache_file.stat().st_mtime < SEARCH_TTL_SECONDS:
        cached = _read_cache()
        if cached is not None:
            return cached

    try:
        data = _http_get_json(url, timeout_sec=timeout_sec)
    except AmbientCGError:
        stale = _read_cache() if cache_file.is_file() else None
        if stale is not None:
            return stale
        raise
    if not isinstance(data, dict) or not isinstance(data.get("assets"), list):
        raise AmbientCGError(f"Unexpected ambientCG search response for '{query}'")

    try:
        cache_file.parent.mkdir(parents=True, exist_ok=True)
        cache_file.write_text(json.dumps(data), encoding="utf-8")
    except OSError:
        pass
    assets = [a for a in data["assets"] if isinstance(a, dict)]
    for asset in assets:
        _cache_asset_meta(root, asset)  # lets download_ambientcg_pbr skip a second metadata request
    return assets


def _term_hits(term: str, words: list[str]) -> bool:
    return any(w == term or w == term + "s" or w.rstrip("s") == term for w in words)


def parse_ambientcg_assets(
    assets: list[dict[str, Any]],
    allowed_families: frozenset[str] = TERRAIN_FAMILIES,
    exclude_terms: tuple[str, ...] = INDOOR_EXCLUDE_TERMS,
    limit: int = 12,
) -> list[dict[str, Any]]:
    """Convert raw v3 assets into 'acg:'-prefixed candidate dicts (same shape as Poly Haven search results)."""
    results: list[dict[str, Any]] = []
    seen: set[str] = set()
    for asset in assets or []:
        if not isinstance(asset, dict):
            continue
        raw_id = strip_acg_prefix(str(asset.get("id") or ""))
        if not raw_id or raw_id.lower() in seen:
            continue
        family = _asset_family(raw_id)
        tags = [str(t).strip().lower() for t in (asset.get("tags") or []) if str(t).strip()]
        if allowed_families and family not in allowed_families:
            continue
        if any(_term_hits(term, tags + [family]) for term in exclude_terms):
            continue
        maps = [str(m).lower() for m in (asset.get("maps") or [])]
        if "opacity" in maps:
            continue  # alpha-cutout decals (e.g. ScatteredLeaves) look wrong as opaque terrain
        seen.add(raw_id.lower())
        word_tags = [t for t in tags if not t.isdigit()][:10]
        title = str(asset.get("title") or raw_id)
        results.append(
            {
                "id": f"{ACG_PREFIX}{raw_id}",
                "name": title,
                "categories": ["ambientcg", family] if family else ["ambientcg"],
                "tags": word_tags,
                "summary": f"ambientCG {family or 'material'} | {'/'.join(word_tags[:5])}".rstrip(" |"),
                "source": "ambientcg",
            }
        )
        if len(results) >= limit:
            break
    return results


def search_ambientcg_materials(
    query: str,
    allowed_families: frozenset[str] = TERRAIN_FAMILIES,
    exclude_terms: tuple[str, ...] = INDOOR_EXCLUDE_TERMS,
    limit: int = 12,
    cache_root: Path | None = None,
) -> list[dict[str, Any]]:
    """Search ambientCG v3 and return filtered 'acg:'-prefixed outdoor material candidates."""
    raw = search_ambientcg_raw(query, limit=limit, cache_root=cache_root)
    return parse_ambientcg_assets(raw, allowed_families=allowed_families, exclude_terms=exclude_terms, limit=limit)


def build_ambientcg_queries(prompt: str) -> dict[str, list[str]]:
    """Map prompt vocabulary to short ambientCG tag queries per texture slot."""
    words = prompt_keywords(prompt)
    ground = [query for triggers, query in _GROUND_QUERY_RULES if words & triggers]
    ground = list(dict.fromkeys(ground))[:3] or ["ground"]
    cliff: list[str] = []
    if words & _MOSSY_CLIFF_WORDS:
        cliff.append("rock moss")
    if words & _RED_CLIFF_WORDS:
        cliff.append("red rock")
    cliff.extend(("cliff", "rock"))
    queries = {"ground_textures": ground, "cliff_textures": cliff[:3]}
    if words & _VEGETATION_WORDS:
        queries["bark_textures"] = ["bark"]
    return queries


def build_ambientcg_candidates(
    prompt: str,
    cache_root: Path | None = None,
    per_group_limit: int = 6,
) -> dict[str, list[dict[str, Any]]]:
    """Build ambientCG candidate menus (ground / cliff / optional bark) for the AI curator.

    Individual query failures are skipped so a partial outage still yields whatever succeeded.
    """
    root = cache_root or get_cache_root()
    queries = build_ambientcg_queries(prompt)
    jobs = [(group, q) for group, qs in queries.items() for q in qs]

    def _run(group: str, query: str) -> list[dict[str, Any]]:
        families = BARK_FAMILIES if group == "bark_textures" else TERRAIN_FAMILIES
        try:
            return search_ambientcg_materials(query, allowed_families=families, limit=12, cache_root=root)
        except AmbientCGError:
            return []

    with ThreadPoolExecutor(max_workers=min(4, max(1, len(jobs)))) as pool:
        futures = [(group, pool.submit(_run, group, q)) for group, q in jobs]
        per_group: dict[str, list[dict[str, Any]]] = {group: [] for group in queries}
        for group, fut in futures:
            per_group[group].append(fut.result())

    out: dict[str, list[dict[str, Any]]] = {}
    for group, result_lists in per_group.items():
        merged: list[dict[str, Any]] = []
        seen: set[str] = set()
        # Round-robin across queries so each prompt keyword contributes its best materials first.
        for rank in range(max((len(r) for r in result_lists), default=0)):
            for res in result_lists:
                if rank < len(res) and res[rank]["id"] not in seen:
                    seen.add(res[rank]["id"])
                    merged.append(res[rank])
        out[group] = merged[:per_group_limit]
    return out


def merge_ambientcg_candidates(
    base: dict[str, list[dict[str, Any]]] | None,
    extra: dict[str, list[dict[str, Any]]] | None,
    caps: dict[str, int] | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """Interleave top ambientCG candidates into a Poly Haven shortlist (Poly Haven keeps rank #1 per group).

    Interleaving keeps ambientCG picks inside the first 12 entries the prompt formatter shows.
    """
    caps = caps or {"ground_textures": 4, "cliff_textures": 4, "bark_textures": 2}
    merged = {k: list(v) for k, v in (base or {}).items()}
    for group, cap in caps.items():
        acg_items = list((extra or {}).get(group) or [])[: max(0, cap)]
        if not acg_items:
            continue
        ph_items = merged.get(group, [])
        out: list[dict[str, Any]] = []
        seen: set[str] = set()
        for i in range(max(len(ph_items), len(acg_items))):
            for pool in (ph_items, acg_items):
                if i < len(pool) and pool[i].get("id") and pool[i]["id"] not in seen:
                    seen.add(pool[i]["id"])
                    out.append(pool[i])
        merged[group] = out
    return merged


def fetch_ambientcg_asset(raw_id: str, cache_root: Path | None = None, timeout_sec: float = 20.0) -> dict[str, Any]:
    """Fetch & cache v3 metadata (downloads + maps) for one ambientCG asset ID (no 'acg:' prefix)."""
    clean_id = strip_acg_prefix(raw_id)
    if not clean_id:
        raise AmbientCGError(f"Invalid ambientCG asset ID: {raw_id!r}")
    root = cache_root or get_cache_root()
    meta_file = root / "ambientcg" / "assets" / f"{clean_id}.json"
    if meta_file.is_file():
        try:
            cached = json.loads(meta_file.read_text(encoding="utf-8"))
            if isinstance(cached, dict) and isinstance(cached.get("downloads"), list):
                return cached
        except (OSError, ValueError):
            pass

    url = f"{AMBIENTCG_API_V3}?{urllib.parse.urlencode({'id': clean_id, 'include': 'tags,title,downloads,maps'})}"
    data = _http_get_json(url, timeout_sec=timeout_sec)
    assets = data.get("assets") if isinstance(data, dict) else None
    match = next(
        (a for a in (assets or []) if isinstance(a, dict) and str(a.get("id", "")).lower() == clean_id.lower()),
        None,
    )
    if match is None:
        raise AmbientCGError(f"ambientCG asset '{clean_id}' not found")
    _cache_asset_meta(root, match)
    return match


def _normalize_resolution(resolution: str) -> str:
    res = str(resolution or "2K").strip().upper()
    return res if res in _RESOLUTIONS else "2K"


def pick_jpg_zip_download(downloads: Any, resolution: str = "2K") -> dict[str, Any] | None:
    """Pick the '<res>-JPG' ZIP entry (falling back to 2K, 1K, then the smallest JPG ZIP)."""
    by_attr: dict[str, dict[str, Any]] = {}
    for entry in downloads or []:
        if not isinstance(entry, dict) or not entry.get("url"):
            continue
        if str(entry.get("extension") or "zip").lower() != "zip":
            continue
        by_attr[str(entry.get("attributes") or "").upper()] = entry
    for attr in dict.fromkeys((f"{_normalize_resolution(resolution)}-JPG", "2K-JPG", "1K-JPG")):
        if attr in by_attr:
            return by_attr[attr]
    jpgs = [e for a, e in by_attr.items() if a.endswith("-JPG")]
    return min(jpgs, key=lambda e: int(e.get("size") or 0)) if jpgs else None


def _slot_for_filename(filename: str) -> str | None:
    stem, ext = os.path.splitext(filename.lower())
    if ext not in _IMAGE_EXTS:
        return None
    for slot, suffixes in _MAP_SUFFIXES:
        if stem.endswith(suffixes):
            return slot
    return None


def _own_files_first(names: list[str], asset_id: str) -> list[str]:
    """Order names so files carrying the asset's own ID prefix ('Rock035_...') win each slot."""
    prefix = f"{asset_id.lower()}_" if asset_id else ""
    return sorted(names, key=lambda n: (not (prefix and n.lower().startswith(prefix)), n.lower()))


def map_extracted_pbr_files(tex_dir: Path, asset_id: str = "") -> dict[str, Path]:
    """Map already-extracted ambientCG files to {diffuse, roughness, normal, displacement, ao} paths."""
    found: dict[str, Path] = {}
    if not tex_dir.is_dir():
        return found
    names = [p.name for p in tex_dir.iterdir() if p.is_file() and p.stat().st_size > 0]
    for name in _own_files_first(names, asset_id):
        slot = _slot_for_filename(name)
        if slot and slot not in found:
            found[slot] = tex_dir / name
    return found


def extract_pbr_maps_from_zip(zip_path: Path, tex_dir: Path, asset_id: str = "") -> dict[str, Path]:
    """Extract recognised PBR map images (flattened, zip-slip safe) and return the slot mapping.

    When any member carries the asset's own ID prefix, only those members are extracted, so stray files in
    an archive can never claim a slot.
    """
    tex_dir.mkdir(parents=True, exist_ok=True)
    try:
        with zipfile.ZipFile(zip_path, "r") as zf:
            candidates = []
            for info in zf.infolist():
                name = os.path.basename(info.filename.replace("\\", "/"))
                if not info.is_dir() and name and _slot_for_filename(name) is not None:
                    candidates.append((name, info))
            prefix = f"{asset_id.lower()}_" if asset_id else ""
            own = [(n, i) for n, i in candidates if prefix and n.lower().startswith(prefix)]
            for name, info in own or candidates:
                if info.file_size > MAX_MAP_BYTES:
                    raise AmbientCGError(f"Refusing oversized map {name} ({info.file_size} bytes)")
                dest = tex_dir / name
                tmp = dest.with_suffix(dest.suffix + ".part")
                with zf.open(info) as src, open(tmp, "wb") as out_fh:
                    while True:
                        chunk = src.read(65536)
                        if not chunk:
                            break
                        out_fh.write(chunk)
                os.replace(tmp, dest)
    except zipfile.BadZipFile as exc:
        raise AmbientCGError(f"Corrupt ambientCG ZIP {zip_path.name}: {exc}") from exc
    return map_extracted_pbr_files(tex_dir, asset_id)


def download_ambientcg_pbr(
    asset_id: str,
    resolution: str = "2K",
    cache_root: Path | None = None,
) -> dict[str, Path]:
    """Download & extract an ambientCG JPG material ZIP once and return the material_builder map dict.

    Keys: 'diffuse' (*Color), 'roughness' (*Roughness), 'normal' (*NormalGL), 'displacement' (*Displacement),
    and 'ao' (*AmbientOcclusion) when present. Cached under ``<cache>/ambientcg/textures/<id>/<res>``.
    """
    clean_id = strip_acg_prefix(asset_id)
    if not clean_id:
        return {}
    res = _normalize_resolution(resolution)
    root = cache_root or get_cache_root()
    tex_dir = root / "ambientcg" / "textures" / clean_id / res

    with _asset_lock(f"{clean_id}/{res}"):
        existing = map_extracted_pbr_files(tex_dir, clean_id)
        if existing.get("diffuse"):
            return existing  # fully offline once extracted

        meta = fetch_ambientcg_asset(clean_id, cache_root=root)
        entry = pick_jpg_zip_download(meta.get("downloads"), res)
        if entry is None:
            raise AmbientCGError(f"No JPG ZIP download available for ambientCG '{clean_id}'")
        url = _require_ambientcg_url(str(entry["url"]))
        attr = re.sub(r"[^A-Za-z0-9\-]", "", str(entry.get("attributes") or res)) or res
        zip_path = root / "ambientcg" / "zips" / f"{clean_id}_{attr}.zip"
        _download_file(url, zip_path)
        try:
            maps = extract_pbr_maps_from_zip(zip_path, tex_dir, clean_id)
        finally:
            try:
                zip_path.unlink(missing_ok=True)  # 2K ZIPs are ~30 MB; keep only the extracted maps
            except OSError:
                pass
        if not maps.get("diffuse"):
            raise AmbientCGError(f"ambientCG ZIP for '{clean_id}' contained no Color map")
        return maps
