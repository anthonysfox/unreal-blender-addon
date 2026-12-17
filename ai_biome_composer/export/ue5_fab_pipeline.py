"""Fab MCP Asset Gap Checker & Download/Resume Pipeline (Megascans-First).

Strictly aligned with verified ``FabToolset.FabToolset`` (v1.0) tool schemas in
``docs/research/fab_mcp_tools.json``:
  - ``SearchFabSellers`` (resolve Quixel Megascans ``sellerId``; never pass display names)
  - ``SearchFabMyLibrary`` (reuse already-owned UE packs first)
  - ``SearchFabListings`` (Priority 1: Quixel Megascans; Priority 2: Third-party UE photogrammetry)
  - ``GetFabListingDetails`` (verify ``licenses`` pricing/``limitedTimeFree`` and verbatim ``fabUrl``)
  - ``InstallFabListing`` (fire-and-forget auto-install for owned/free items)
  - ``FabSignIn`` (prompt sign-in when required)

For unclaimed/paid listings (or search-only mode), persists
``<Project>/Saved/AIBiome/pending_build_state.json`` with verbatim clickable ``fabUrl`` links,
pauses cleanly for manual download, and provides a single ``Re-index & Resume`` entry point.

Everything above the "Unreal side" banner is pure Python (unit-tested without Unreal).
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..core.biome_rules import (
    DEFAULT_BIOME_ID,
    biome_element_manifest,
    is_archetype_forbidden,
    match_biome_id,
    normalize_season,
)
from . import ue5_asset_catalog as catalog_mod

PENDING_STATE_FILENAME = "pending_build_state.json"
QUIXEL_SELLER_QUERY = "Quixel Megascans"
PREFERRED_INSTALL_FORMATS: tuple[str, ...] = (
    "unreal-engine",
    "glb",
    "gltf",
    "fbx",
    "converted-files",
)

SLOT_LABELS: dict[str, str] = {
    "trees": "Megaplants / Trees",
    "shrubs": "Shrubs & Bushes",
    "ground_cover": "Ground Cover & Flora",
    "debris_decals": "Debris, Litter & Decals",
    "rocks_cliffs": "Rocks, Boulders & Cliffs",
    "terrain_materials": "PBR Terrain Materials",
    "water_shoreline": "Water & Shoreline Elements",
}


def required_bom_slots(biome_spec: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Build the required 7-slot Bill of Materials (BOM) for a biome + season."""
    spec = dict(biome_spec or {})
    biome_id = str(spec.get("biome_id") or "").strip().lower() or match_biome_id(spec) or DEFAULT_BIOME_ID
    season = normalize_season(spec.get("season"))
    manifest = biome_element_manifest(biome_id)
    water_type = str((spec.get("atmosphere") or {}).get("water_type") or "NONE").upper()

    allowed_trees = [str(x).replace("_", " ") for x in (manifest.get("allowed_trees") or []) if x]
    allowed_shrubs = [str(x).replace("_", " ") for x in (manifest.get("allowed_shrubs_and_flora") or []) if x]
    allowed_debris = [str(x).replace("_", " ") for x in (manifest.get("allowed_debris") or []) if x]
    allowed_rocks = [str(x).replace("_", " ") for x in (manifest.get("allowed_rocks_and_materials") or []) if x]
    compatible_water = list(manifest.get("compatible_water") or [])

    season_hint = f" {season}" if season in {"autumn", "winter"} else ""
    bom: list[dict[str, Any]] = []

    if allowed_trees:
        bom.append({
            "slot": "trees",
            "label": SLOT_LABELS["trees"],
            "required": True,
            "query": f"{allowed_trees[0]} tree{season_hint}".strip(),
            "keywords": allowed_trees[:4],
        })
    if allowed_shrubs:
        bom.append({
            "slot": "shrubs",
            "label": SLOT_LABELS["shrubs"],
            "required": True,
            "query": f"{allowed_shrubs[0]} shrub".strip(),
            "keywords": allowed_shrubs[:4],
        })
        bom.append({
            "slot": "ground_cover",
            "label": SLOT_LABELS["ground_cover"],
            "required": True,
            "query": f"{allowed_shrubs[-1]} ground cover".strip(),
            "keywords": allowed_shrubs[:5],
        })
    if allowed_debris:
        bom.append({
            "slot": "debris_decals",
            "label": SLOT_LABELS["debris_decals"],
            "required": False,
            "query": f"{allowed_debris[0]} forest floor".strip(),
            "keywords": allowed_debris[:4],
        })
    if allowed_rocks:
        bom.append({
            "slot": "rocks_cliffs",
            "label": SLOT_LABELS["rocks_cliffs"],
            "required": True,
            "query": f"{allowed_rocks[0]} boulder cliff".strip(),
            "keywords": allowed_rocks[:4],
        })
        terrain_kw = [r for r in allowed_rocks if any(k in r for k in ("pbr", "soil", "loam", "sand", "clay", "ground", "snow", "mud", "moss", "gravel"))]
        bom.append({
            "slot": "terrain_materials",
            "label": SLOT_LABELS["terrain_materials"],
            "required": True,
            "query": f"{(terrain_kw[0] if terrain_kw else allowed_rocks[-1]).replace(' pbr', '')} surface".strip(),
            "keywords": terrain_kw or allowed_rocks[:3],
        })
    if water_type != "NONE" or compatible_water:
        shore_elems = []
        for cw in compatible_water:
            shore_elems.extend(str(e).replace("_", " ") for e in (cw.get("shoreline_elements") or []))
        if water_type != "NONE":
            bom.append({
                "slot": "water_shoreline",
                "label": SLOT_LABELS["water_shoreline"],
                "required": True,
                "query": f"{shore_elems[0] if shore_elems else 'river shoreline cobbles'}".strip(),
                "keywords": shore_elems[:4] or ["shoreline", "cobbles", "reeds"],
            })

    return bom


def check_bom_gaps(
    biome_spec: dict[str, Any] | None,
    catalog: dict[str, Any] | None,
) -> dict[str, Any]:
    """Compare required biome BOM slots against `asset_catalog.json` and return gap report."""
    spec = dict(biome_spec or {})
    biome_id = str(spec.get("biome_id") or "").strip().lower() or match_biome_id(spec) or DEFAULT_BIOME_ID
    season = normalize_season(spec.get("season"))
    cat = catalog or catalog_mod.empty_catalog()
    slots_map = cat.get("slots") or {}

    bom = required_bom_slots(spec)
    satisfied: list[dict[str, Any]] = []
    missing: list[dict[str, Any]] = []

    for req in bom:
        slot = req["slot"]
        candidates = [
            p for p in (slots_map.get(slot) or [])
            if not is_archetype_forbidden(str(p), biome_id)
        ]
        if candidates:
            satisfied.append({**req, "count": len(candidates), "sample_assets": candidates[:5]})
        else:
            missing.append({**req, "count": 0})

    return {
        "biome_id": biome_id,
        "season": season,
        "satisfied": satisfied,
        "missing": missing,
        "complete": len(missing) == 0,
    }


# --- Verified FabToolset MCP Request Builders (docs/research/fab_mcp_tools.json) ---

def parse_tool_json(raw_json: str) -> dict[str, Any]:
    """Unwrap FabToolset `{ "returnValue": "<JSON string>" }` responses safely."""
    if not raw_json or not str(raw_json).strip():
        return {}
    try:
        data = json.loads(raw_json)
        if isinstance(data, dict) and isinstance(data.get("returnValue"), str):
            data = json.loads(data["returnValue"])
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def build_search_sellers_request(seller_name: str = QUIXEL_SELLER_QUERY, *, count: int = 12) -> dict[str, Any]:
    return {
        "tool": "SearchFabSellers",
        "arguments": {
            "sellerName": str(seller_name or QUIXEL_SELLER_QUERY).strip(),
            "count": max(1, min(24, int(count))),
        },
    }


def extract_seller_id(sellers_response: dict[str, Any] | None, preferred_name: str = QUIXEL_SELLER_QUERY) -> str:
    """Extract exact `sellerId` from a `SearchFabSellers` response (never fabricate)."""
    items = list((sellers_response or {}).get("results") or (sellers_response or {}).get("sellers") or [])
    target = preferred_name.lower()
    for item in items:
        if not isinstance(item, dict):
            continue
        name = str(item.get("sellerName") or item.get("displayName") or item.get("name") or "").lower()
        sid = str(item.get("sellerId") or item.get("id") or "").strip()
        if sid and (target in name or "quixel" in name):
            return sid
    for item in items:
        if isinstance(item, dict) and item.get("sellerId"):
            return str(item["sellerId"]).strip()
    return ""


def build_my_library_request(keywords: str, *, count: int = 12, asset_formats: str = "unreal-engine") -> dict[str, Any]:
    args: dict[str, Any] = {
        "keywords": str(keywords or "").strip(),
        "count": max(1, min(24, int(count))),
    }
    if asset_formats:
        args["assetFormats"] = str(asset_formats)
    return {"tool": "SearchFabMyLibrary", "arguments": args}


def build_megascans_search_request(
    keywords: str,
    quixel_seller_id: str,
    *,
    free_only: bool = False,
    count: int = 12,
    listing_types: str = "",
) -> dict[str, Any]:
    """Priority 1: Quixel Megascans search using verified `sellerId`."""
    args: dict[str, Any] = {
        "keywords": str(keywords or "").strip(),
        "assetFormats": "unreal-engine,gltf,glb",
        "sortBy": "relevance",
        "count": max(1, min(24, int(count))),
    }
    if quixel_seller_id:
        args["sellers"] = str(quixel_seller_id)
    if free_only:
        args["bFreeOnly"] = True
    if listing_types:
        args["listingTypes"] = str(listing_types)
    return {"tool": "SearchFabListings", "arguments": args}


def build_third_party_fallback_request(
    keywords: str,
    quixel_seller_id: str = "",
    *,
    free_only: bool = False,
    min_rating: int = 4,
    count: int = 12,
    listing_types: str = "",
) -> dict[str, Any]:
    """Priority 2: UE-compatible third-party photogrammetry fallback."""
    args: dict[str, Any] = {
        "keywords": str(keywords or "").strip(),
        "assetFormats": "unreal-engine",
        "minAverageRating": max(0, min(5, int(min_rating))),
        "sortBy": "rating",
        "count": max(1, min(24, int(count))),
    }
    if quixel_seller_id:
        args["excludedSellers"] = str(quixel_seller_id)
    if free_only:
        args["bFreeOnly"] = True
    if listing_types:
        args["listingTypes"] = str(listing_types)
    return {"tool": "SearchFabListings", "arguments": args}


def build_listing_details_request(listing_id: str) -> dict[str, Any]:
    return {"tool": "GetFabListingDetails", "arguments": {"listingId": str(listing_id).strip()}}


def pick_best_install_option(listing: dict[str, Any]) -> dict[str, Any] | None:
    options = [
        o for o in (listing.get("installOptions") or [])
        if isinstance(o, dict) and o.get("assetFormat") and o.get("distributionMethod") not in {"complete_project", "engine"}
    ]
    if not options:
        return None
    rank = {fmt: idx for idx, fmt in enumerate(PREFERRED_INSTALL_FORMATS)}
    options.sort(key=lambda o: rank.get(str(o.get("assetFormat") or "").lower(), 99))
    return options[0]


def build_install_request(
    listing: dict[str, Any],
    *,
    file_id: str = "",
) -> dict[str, Any] | None:
    """Build a verified `InstallFabListing` request, or None if listing is not directly installable."""
    lid = str(listing.get("listingId") or listing.get("uid") or "").strip()
    opt = pick_best_install_option(listing)
    if not lid or opt is None:
        return None
    args: dict[str, Any] = {
        "listingId": lid,
        "assetFormat": str(opt.get("assetFormat") or "unreal-engine"),
        "title": str(listing.get("title") or ""),
    }
    if opt.get("engineVersion"):
        args["engineVersion"] = str(opt["engineVersion"])
    if opt.get("distributionMethod"):
        args["distributionMethod"] = str(opt["distributionMethod"])
    if file_id:
        args["fileId"] = str(file_id)
    return {"tool": "InstallFabListing", "arguments": args}


def classify_listing_acquisition(
    listing: dict[str, Any],
    details: dict[str, Any] | None = None,
    *,
    search_only: bool = False,
) -> dict[str, Any]:
    """Decide whether a listing can be auto-installed or requires a clean manual-download pause."""
    lid = str(listing.get("listingId") or listing.get("uid") or "").strip()
    title = str(listing.get("title") or (details or {}).get("title") or "Untitled").strip()
    seller = str(listing.get("seller") or (details or {}).get("seller") or "Unknown seller").strip()
    fab_url = str((details or {}).get("fabUrl") or listing.get("fabUrl") or "").strip()
    owned = bool(listing.get("owned"))

    # Inspect license pricing when GetFabListingDetails was called.
    is_free = bool(listing.get("free") or (details or {}).get("free"))
    limited_time_free = bool((details or {}).get("limitedTimeFree"))
    if limited_time_free:
        is_free = True
    price_display = "Limited-Time Free" if limited_time_free else ("Free" if is_free else "Paid / Check Fab")
    licenses = list((details or {}).get("licenses") or [])
    if licenses:
        prices = []
        for lic in licenses:
            if not isinstance(lic, dict):
                continue
            if lic.get("free"):
                is_free = True
            p = lic.get("discountedPrice") if lic.get("discountedPrice") is not None else lic.get("price")
            if p is not None:
                try:
                    pf = float(p)
                    prices.append(pf)
                    if pf <= 0.0:
                        is_free = True
                except (TypeError, ValueError):
                    pass
        if not is_free and prices:
            price_display = f"${min(prices):.2f}"
        elif is_free and price_display == "Paid / Check Fab":
            price_display = "Free"

    best_opt = pick_best_install_option(listing)
    can_auto = (not search_only) and (owned or is_free) and (best_opt is not None)
    return {
        "listingId": lid,
        "uid": lid,
        "title": title,
        "seller": seller,
        "fabUrl": fab_url,
        "owned": owned,
        "free": is_free,
        "price_display": "Owned (My Library)" if owned else price_display,
        "action": "auto_install" if can_auto else "manual_pause",
        "install_option": best_opt,
        "reason": "" if can_auto else (
            "Search-only mode" if search_only else (
                "Unclaimed paid listing" if not (owned or is_free) else "No direct UE install option"
            )
        ),
    }


def rank_slot_candidates(
    candidates: list[dict[str, Any]],
    biome_id: str,
    *,
    quixel_seller_id: str = "",
) -> list[dict[str, Any]]:
    """Filter forbidden archetypes and rank owned -> Quixel Megascans -> high-rated UE packs."""
    filtered: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in candidates:
        if not isinstance(item, dict):
            continue
        lid = str(item.get("listingId") or item.get("uid") or "").strip()
        if not lid or lid in seen:
            continue
        title = str(item.get("title") or "")
        if is_archetype_forbidden(title, biome_id):
            continue
        seen.add(lid)
        filtered.append(item)

    def _score(it: dict[str, Any]) -> tuple[int, int, int, float]:
        owned = 1 if it.get("owned") else 0
        seller = str(it.get("seller") or "").lower()
        sid = str(it.get("sellerId") or "")
        is_quixel = 1 if ("quixel" in seller or "megascans" in seller or (quixel_seller_id and sid == quixel_seller_id)) else 0
        has_ue = 1 if any(
            isinstance(o, dict) and str(o.get("assetFormat") or "").lower() == "unreal-engine"
            for o in (it.get("installOptions") or [])
        ) else 0
        raw_rating = it.get("rating")
        if isinstance(raw_rating, dict):
            rating = float(raw_rating.get("averageRating") or 0.0)
        elif isinstance(raw_rating, (int, float)):
            rating = float(raw_rating)
        else:
            rating = 0.0
        return (owned, is_quixel, has_ue, rating)

    filtered.sort(key=_score, reverse=True)
    return filtered


# --- Pending Scene-Build State (Pause & Re-index/Resume) ---

def pending_state_path(saved_dir: Path | str) -> Path:
    return Path(saved_dir) / "AIBiome" / PENDING_STATE_FILENAME


def build_pending_state(
    *,
    slug: str,
    biome_spec: dict[str, Any],
    pack_dir: str = "",
    resolved_slots: list[str] | None = None,
    pending_slots: list[dict[str, Any]] | None = None,
    resume_stage: str = "scatter_and_finish",
) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "paused_at": datetime.now(timezone.utc).isoformat(),
        "slug": str(slug),
        "biome_id": str(biome_spec.get("biome_id") or match_biome_id(biome_spec)),
        "season": normalize_season(biome_spec.get("season")),
        "pack_dir": str(pack_dir or ""),
        "biome_spec": biome_spec,
        "resolved_slots": list(resolved_slots or []),
        "pending_slots": list(pending_slots or []),
        "resume_stage": str(resume_stage or "scatter_and_finish"),
    }


def save_pending_build_state(saved_dir: Path | str, state: dict[str, Any]) -> Path:
    path = pending_state_path(saved_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
    return path


def load_pending_build_state(saved_dir: Path | str) -> dict[str, Any] | None:
    path = pending_state_path(saved_dir)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def clear_pending_build_state(saved_dir: Path | str) -> bool:
    path = pending_state_path(saved_dir)
    if path.is_file():
        path.unlink()
        return True
    return False


def format_pending_pause_markdown(state: dict[str, Any]) -> str:
    """Format a user-facing Markdown summary with verbatim clickable Fab links for manual download."""
    lines = [
        f"## Pending Fab Assets for `{state.get('slug', 'biome')}` ({state.get('biome_id', '')}, {state.get('season', 'summer')})",
        "",
        "Download the needed assets via the Fab links below, then click **Re-index & Resume** to finish building the scene automatically:",
        "",
    ]
    for entry in state.get("pending_slots") or []:
        lines.append(f"### {entry.get('label', entry.get('slot', 'Slot'))}")
        cands = entry.get("candidates") or []
        if not cands:
            lines.append(f"- No matching listing found automatically (search query: `{entry.get('query', '')}`).")
            continue
        for c in cands[:3]:
            title = c.get("title") or "Untitled"
            url = c.get("fabUrl") or ""
            seller = c.get("seller") or "Unknown seller"
            price = c.get("price_display") or ""
            link = f"[{title}]({url})" if url else title
            lines.append(f"- {link} — {seller} ({price})")
        lines.append("")
    return "\n".join(lines).strip() + "\n"


# ----------------------------------------------------------------------------
# Unreal side
# ----------------------------------------------------------------------------

def reindex_and_evaluate_pending(unreal: Any) -> dict[str, Any]:
    """Re-index AssetRegistry into asset_catalog.json and check pending_build_state.json."""
    saved = catalog_mod.project_saved_dir(unreal)
    catalog = catalog_mod.reindex_project_catalog(unreal, save=True)
    counts = catalog_mod.slot_counts(catalog)
    catalog_total = sum(counts.values())
    pending = load_pending_build_state(saved)
    if pending is None:
        return {
            "status": "no_pending_build",
            "has_pending": False,
            "catalog_total": catalog_total,
            "catalog_counts": counts,
            "remaining_gaps": [],
            "remaining_missing": [],
            "all_satisfied": True,
        }
    gap_report = check_bom_gaps(pending.get("biome_spec"), catalog)
    remaining_gaps = gap_report["missing"]
    remaining_missing = [str(g.get("label") or g.get("slot") or "") for g in remaining_gaps]
    if gap_report["complete"]:
        clear_pending_build_state(saved)
        status = "ready_to_resume"
    else:
        status = "still_missing"
    return {
        "status": status,
        "has_pending": True,
        "pending_state": pending,
        "catalog": catalog,
        "catalog_total": catalog_total,
        "catalog_counts": counts,
        "remaining_gaps": remaining_gaps,
        "remaining_missing": remaining_missing,
        "all_satisfied": gap_report["complete"],
    }
