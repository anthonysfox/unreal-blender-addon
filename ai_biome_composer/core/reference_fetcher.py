"""Optional real-world reference photos from Wikimedia Commons for biome generation and Vision Critique.

Pure Python (zero bpy). Every public entry point fails soft (returns []) so generation never breaks.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from .biome_reference import reference_tag_vocabulary
from .polyhaven_client import get_cache_root

logger = logging.getLogger(__name__)

WIKIMEDIA_API_URL = "https://commons.wikimedia.org/w/api.php"
# Wikimedia requires a descriptive User-Agent identifying the client (no personal contact details sent).
WIKIMEDIA_USER_AGENT = "Blender-AIBiomeComposer/1.4 (https://github.com/ai-biome-composer; reference-photo fetcher)"
MAX_REFERENCE_BYTES = 8 * 1024 * 1024
ALLOWED_MIMES = frozenset({"image/jpeg", "image/png", "image/webp"})
MIN_WIDTH = 800
MIN_ASPECT = 1.15

# Whole-word title rejects (word match, so 'Maple' is not rejected by 'map').
_REJECT_TITLE_WORDS = frozenset(
    {
        "map", "maps", "diagram", "diagrams", "chart", "charts", "flag", "flags", "logo", "logos",
        "portrait", "portraits", "sign", "signs", "signage", "painting", "paintings", "drawing",
        "illustration", "engraving", "poster", "stamp", "satellite", "infographic", "plan",
    }
)
# Scanned old book plates like "Central Europe (1903)" are not photographs of the landscape.
_OLD_SCAN_RE = re.compile(r"\((1[6-8]\d\d|19[0-4]\d)\)")

# Render / lighting / mood fluff stripped from the search query.
_FLUFF_WORDS = frozenset(
    {
        "photoreal", "photorealistic", "realistic", "hyperrealistic", "hyperreal", "8k", "4k", "16k", "hd", "uhd", "hdr",
        "cinematic", "render", "rendered", "rendering", "octane", "unreal", "engine", "blender", "cycles", "eevee",
        "detailed", "detail", "details", "ultra", "highly", "masterpiece", "epic", "dramatic", "stunning", "beautiful",
        "gorgeous", "sharp", "crisp", "volumetric", "lighting", "light", "lights", "lit", "sunlit", "shot", "camera",
        "lens", "wide", "angle", "composition", "trending", "artstation", "style", "stylized", "quality", "raytraced",
        "atmospheric", "atmosphere", "depth", "field", "bokeh", "golden", "hour", "sunrise", "sunset", "dawn", "dusk",
        "twilight", "night", "midnight", "noon", "morning", "evening", "afternoon", "overcast", "fog", "foggy", "mist",
        "misty", "haze", "hazy", "cloud", "clouds", "cloudy", "sky", "skies", "moody", "mood", "glow", "glowing",
        "layered", "weathered", "sparse", "dense", "towering", "majestic", "serene", "tranquil", "vast", "scene",
        "environment", "landscape", "view", "vista", "background",
    }
)
_STOPWORDS = frozenset(
    {"a", "an", "and", "at", "by", "for", "from", "in", "into", "of", "on", "or", "over", "the", "to", "with", "under", "near"}
)
# Landscape nouns beyond the reference-DB tag vocabulary.
_CORE_GEO_WORDS = frozenset(
    {
        "canyon", "plateau", "mountain", "mountains", "ridge", "ridges", "cliff", "cliffs", "rock", "rocks", "boulder",
        "boulders", "valley", "river", "lake", "pond", "forest", "desert", "dune", "dunes", "glacier", "volcano",
        "caldera", "crater", "coast", "island", "beach", "meadow", "hill", "hills", "plain", "plains", "waterfall",
        "gorge", "marsh", "swamp", "tundra", "jungle", "savanna", "mesa", "butte", "peak", "peaks", "fjord", "karst",
        "scrub", "steppe", "prairie", "grassland", "wetland", "taiga", "snowfield", "lava", "basalt", "sandstone",
        "limestone", "granite", "pine", "maple", "oak", "redwood", "birch", "spruce", "cedar", "ruins", "temple",
    }
)
# Broad terms that dilute Commons results when stacked (e.g. "canyon plateau mountain" surfaces green hills).
_GENERIC_GEO_WORDS = frozenset(
    {
        "plateau", "mountain", "ridge", "rock", "hill", "valley", "plain", "cliff", "boulder", "scrub", "river",
        "lake", "pond", "forest", "peak", "stone", "ground", "tree", "grass", "water", "sand", "pass", "wood",
    }
)


def _singular(word: str) -> str:
    if len(word) > 4 and word.endswith("ies"):
        return word[:-3] + "y"
    if len(word) > 3 and word.endswith("s") and not word.endswith(("ss", "us", "is")):
        return word[:-1]
    return word


def build_reference_query_terms(prompt: str, max_terms: int = 3) -> list[str]:
    """Extract the prompt's core geology/environment nouns (and mid-sentence proper nouns), fluff removed.

    Distinctive terms (canyon, dunes, Sahara...) come first in prompt order; at most one generic term
    (plateau, mountain, rock...) is kept when a distinctive term exists.
    """
    try:
        vocab = _CORE_GEO_WORDS | reference_tag_vocabulary()
    except (OSError, ValueError):
        vocab = _CORE_GEO_WORDS
    distinctive: list[str] = []
    generic: list[str] = []
    seen: set[str] = set()
    for idx, raw in enumerate(re.findall(r"[A-Za-z][A-Za-z\-]*", prompt or "")):
        word = raw.lower().strip("-")
        if len(word) < 3 or word in _STOPWORDS or word in _FLUFF_WORDS:
            continue
        sing = _singular(word)
        is_geo = word in vocab or sing in vocab
        is_proper_noun = idx > 0 and raw[0].isupper()
        if (is_geo or is_proper_noun) and sing not in seen:
            seen.add(sing)
            (generic if sing in _GENERIC_GEO_WORDS and not is_proper_noun else distinctive).append(word)
    terms = distinctive + generic[: (1 if distinctive else max_terms)]
    return terms[: max(1, max_terms)]


def build_reference_queries(prompt: str) -> list[str]:
    """Progressively narrower Commons queries (Commons ANDs search words, so long queries return nothing)."""
    terms = build_reference_query_terms(prompt, max_terms=3)
    if not terms:
        return []
    queries: list[str] = []
    for n in (3, 2, 1):
        if n <= len(terms):
            q = f"{' '.join(terms[:n])} landscape filetype:bitmap"
            if q not in queries:
                queries.append(q)
    return queries


def build_wikimedia_search_url(query: str, limit: int = 10) -> str:
    params = {
        "action": "query",
        "format": "json",
        "generator": "search",
        "gsrnamespace": "6",
        "gsrsearch": query,
        "gsrlimit": str(limit),
        "prop": "imageinfo",
        "iiprop": "url|size|mime",
        "iiurlwidth": "1024",
    }
    return f"{WIKIMEDIA_API_URL}?{urllib.parse.urlencode(params)}"


def _request(url: str, timeout_sec: float) -> bytes:
    req = urllib.request.Request(
        url,
        headers={"User-Agent": WIKIMEDIA_USER_AGENT, "Api-User-Agent": WIKIMEDIA_USER_AGENT},
        method="GET",
    )
    with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
        data = resp.read(MAX_REFERENCE_BYTES + 1)
    if len(data) > MAX_REFERENCE_BYTES:
        raise ValueError(f"Response from {url} exceeds {MAX_REFERENCE_BYTES} bytes")
    return data


def _title_is_rejected(title: str) -> bool:
    if _OLD_SCAN_RE.search(title or ""):
        return True
    words = set(re.findall(r"[a-z]+", (title or "").lower()))
    return bool(words & _REJECT_TITLE_WORDS)


def select_landscape_pages(api_response: dict[str, Any], max_images: int = 1) -> list[dict[str, Any]]:
    """Sort Commons search pages by 'index' and keep horizontal landscape bitmaps only."""
    pages = (api_response or {}).get("query", {}).get("pages", {})
    page_list = list(pages.values()) if isinstance(pages, dict) else list(pages or [])
    page_list = [p for p in page_list if isinstance(p, dict)]
    page_list.sort(key=lambda p: int(p.get("index", 10**6)))

    picked: list[dict[str, Any]] = []
    for page in page_list:
        title = str(page.get("title") or "")
        info_list = page.get("imageinfo") or []
        info = info_list[0] if info_list and isinstance(info_list[0], dict) else None
        if info is None or _title_is_rejected(title):
            continue
        mime = str(info.get("mime") or "").lower()
        width = int(info.get("width") or 0)
        height = int(info.get("height") or 0)
        thumb = str(info.get("thumburl") or "")
        if mime not in ALLOWED_MIMES or width < MIN_WIDTH or height <= 0 or width <= height * MIN_ASPECT or not thumb:
            continue
        picked.append({"title": title, "thumburl": thumb, "mime": mime, "width": width, "height": height})
        if len(picked) >= max(1, max_images):
            break
    return picked


def _sniff_image_ext(data: bytes) -> str | None:
    if data[:3] == b"\xff\xd8\xff":
        return ".jpg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return ".png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    return None


def _is_wikimedia_url(url: str) -> bool:
    parsed = urllib.parse.urlparse(url)
    host = (parsed.hostname or "").lower()
    return parsed.scheme == "https" and (host == "wikimedia.org" or host.endswith(".wikimedia.org"))


def download_reference_thumbnail(thumb_url: str, cache_root: Path, timeout_sec: float = 20.0) -> Path | None:
    """Download a Commons thumbnail into <cache>/references/<hash>.<ext> (reused if already cached)."""
    if not _is_wikimedia_url(thumb_url):
        return None
    ref_dir = cache_root / "references"
    digest = hashlib.sha1(thumb_url.encode("utf-8")).hexdigest()[:16]
    for ext in (".jpg", ".png", ".webp"):
        cached = ref_dir / f"{digest}{ext}"
        if cached.is_file() and cached.stat().st_size > 0:
            return cached
    data = _request(thumb_url, timeout_sec)
    ext = _sniff_image_ext(data)
    if ext is None:
        return None  # HTML error page or unsupported format
    ref_dir.mkdir(parents=True, exist_ok=True)
    dest = ref_dir / f"{digest}{ext}"
    tmp = dest.with_suffix(ext + ".part")
    tmp.write_bytes(data)
    tmp.replace(dest)
    return dest


def fetch_wikimedia_reference_photos(
    prompt: str,
    max_images: int = 1,
    cache_root: Path | None = None,
    timeout_sec: float = 15.0,
) -> list[Path]:
    """Fetch 1-2 real-world landscape photos matching the prompt from Wikimedia Commons.

    Returns local thumbnail paths (~1024-1280 px wide, light enough for vision APIs), or [] on any failure.
    """
    want = max(1, min(2, int(max_images)))
    try:
        root = cache_root or get_cache_root()
        results: list[Path] = []
        for query in build_reference_queries(prompt):
            raw = _request(build_wikimedia_search_url(query), timeout_sec)
            pages = select_landscape_pages(json.loads(raw.decode("utf-8", errors="replace")), max_images=want * 3)
            for page in pages:
                try:
                    path = download_reference_thumbnail(page["thumburl"], root, timeout_sec=timeout_sec)
                except Exception as exc:  # one bad thumbnail should not discard the rest
                    logger.debug("Skipping Wikimedia thumbnail %s: %s", page.get("title"), exc)
                    continue
                if path is not None and path not in results:
                    results.append(path)
                if len(results) >= want:
                    return results
            if results:
                return results
        return results
    except Exception as exc:
        logger.warning("Wikimedia reference photo fetch failed (continuing without it): %s", exc)
        return []
