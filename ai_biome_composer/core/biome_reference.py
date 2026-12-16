"""Local calibrated Biome Reference DB: prompt matching + compact physical-baseline context for the AI designer.

Pure Python (zero bpy). Profiles live in ``biome_reference_db.json`` next to this module.
"""

from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Any

from .schema import GROUNDCOVER_STYLES, LANDFORM_TYPES, NOISE_TYPES, WATER_TYPES

BIOME_REFERENCE_DB_PATH = Path(__file__).with_name("biome_reference_db.json")

_WORD_RE = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
_STOPWORDS = frozenset(
    {
        "a", "an", "and", "at", "by", "for", "from", "in", "into", "of", "on", "or", "over",
        "the", "to", "under", "very", "with", "near", "that", "this", "its", "is", "are",
    }
)
_ALBEDO_BANDS = ("lowland", "midland", "cliff", "peak")
_ROUGHNESS_BANDS = ("lowland", "cliff", "peak")

# (key, min allowed, max allowed) — mirrors BiomeSpec clamp bounds in schema.py
_RANGE_LIMITS: tuple[tuple[str, float, float], ...] = (
    ("water_level_ratio_range", 0.0, 0.60),
    ("erosion_strength_range", 0.0, 1.0),
    ("talus_angle_deg_range", 22.0, 52.0),
    ("terrace_steps_range", 0, 24),
    ("terrace_strength_range", 0.0, 1.0),
    ("ground_tile_meters_range", 1.5, 40.0),
    ("cliff_tile_meters_range", 2.0, 60.0),
)
_REQUIRED_KEYS = (
    "id", "name", "tags", "landform_type", "noise_type", "groundcover_style", "water_type",
    *(key for key, _, _ in _RANGE_LIMITS),
    "albedo_guidance", "roughness_guidance", "prop_guidance",
)


def _singular(word: str) -> str:
    if len(word) > 4 and word.endswith("ies"):
        return word[:-3] + "y"
    if len(word) > 4 and word.endswith(("ches", "shes", "xes", "zes", "sses")):
        return word[:-2]
    if len(word) > 3 and word.endswith("s") and not word.endswith(("ss", "us", "is")):
        return word[:-1]
    return word


def _variants(word: str) -> set[str]:
    out = {word, _singular(word)}
    if "-" in word:
        out.add(word.replace("-", ""))
    return out


def tokenize_prompt(text: str) -> list[str]:
    """Lowercase alphanumeric (hyphen-joined) tokens with stopwords removed, in prompt order."""
    return [w for w in _WORD_RE.findall((text or "").lower()) if w not in _STOPWORDS]


def prompt_keywords(text: str) -> set[str]:
    """Prompt tokens plus singular / de-hyphenated variants, for vocabulary lookups (e.g. 'dunes' -> 'dune')."""
    out: set[str] = set()
    for tok in tokenize_prompt(text):
        out |= _variants(tok)
    return out


def reference_tag_vocabulary() -> frozenset[str]:
    """All single-word tags across the reference DB (geology, biome, and region names)."""
    vocab: set[str] = set()
    for prof in load_biome_reference_profiles():
        for raw in prof.get("tags") or []:
            tag = str(raw).lower().strip()
            if tag and " " not in tag:
                vocab |= _variants(tag)
    return frozenset(vocab)


@lru_cache(maxsize=4)
def _load_db_cached(path_str: str) -> tuple[dict[str, Any], ...]:
    data = json.loads(Path(path_str).read_text(encoding="utf-8"))
    profiles = data.get("profiles") if isinstance(data, dict) else None
    if not isinstance(profiles, list):
        raise ValueError(f"Biome reference DB at {path_str} has no 'profiles' list")
    return tuple(p for p in profiles if isinstance(p, dict))


def load_biome_reference_profiles(db_path: Path | None = None) -> list[dict[str, Any]]:
    """Return all reference profiles (cached after first read)."""
    return list(_load_db_cached(str(db_path or BIOME_REFERENCE_DB_PATH)))


def validate_biome_reference_db(profiles: list[dict[str, Any]] | None = None) -> list[str]:
    """Check every profile against schema enums and BiomeSpec clamp bounds; returns a list of problems."""
    profs = profiles if profiles is not None else load_biome_reference_profiles()
    errors: list[str] = []
    if not 16 <= len(profs) <= 20:
        errors.append(f"expected 16-20 profiles, found {len(profs)}")
    seen_ids: set[str] = set()
    enum_checks = (
        ("landform_type", LANDFORM_TYPES),
        ("noise_type", NOISE_TYPES),
        ("groundcover_style", GROUNDCOVER_STYLES),
        ("water_type", WATER_TYPES),
    )
    for prof in profs:
        pid = str(prof.get("id", "?"))
        missing = [k for k in _REQUIRED_KEYS if k not in prof]
        if missing:
            errors.append(f"{pid}: missing keys {missing}")
            continue
        if pid in seen_ids:
            errors.append(f"{pid}: duplicate id")
        seen_ids.add(pid)
        if not prof["tags"] or not all(isinstance(t, str) and t.strip() for t in prof["tags"]):
            errors.append(f"{pid}: tags must be non-empty strings")
        for key, allowed in enum_checks:
            if prof[key] not in allowed:
                errors.append(f"{pid}: {key}={prof[key]!r} not in schema enum")
        for key, lo, hi in _RANGE_LIMITS:
            rng = prof[key]
            if not (isinstance(rng, list) and len(rng) == 2 and all(isinstance(v, (int, float)) for v in rng)):
                errors.append(f"{pid}: {key} must be [min, max]")
                continue
            if not (lo <= rng[0] <= rng[1] <= hi):
                errors.append(f"{pid}: {key}={rng} outside schema bounds [{lo}, {hi}] or unordered")
        if prof["water_type"] == "NONE" and prof["water_level_ratio_range"][0] != 0.0:
            errors.append(f"{pid}: dry profile must allow water_level_ratio 0.0")
        if prof["water_type"] != "NONE" and prof["water_level_ratio_range"][1] <= 0.0:
            errors.append(f"{pid}: wet profile needs a positive water_level_ratio max")
        albedo = prof["albedo_guidance"]
        for band in _ALBEDO_BANDS:
            pair = albedo.get(band) if isinstance(albedo, dict) else None
            ok = (
                isinstance(pair, list)
                and len(pair) == 2
                and all(isinstance(c, list) and len(c) == 3 for c in pair)
                and all(0.0 <= v <= 0.95 for c in pair for v in c)
                and all(pair[0][i] <= pair[1][i] for i in range(3))
            )
            if not ok:
                errors.append(f"{pid}: albedo_guidance.{band} must be [[r,g,b] min, [r,g,b] max] within 0..0.95")
        rough = prof["roughness_guidance"]
        for band in _ROUGHNESS_BANDS:
            rng = rough.get(band) if isinstance(rough, dict) else None
            if not (isinstance(rng, list) and len(rng) == 2 and 0.05 <= rng[0] <= rng[1] <= 1.0):
                errors.append(f"{pid}: roughness_guidance.{band} must be [min, max] within 0.05..1.0")
        props = prof["prop_guidance"]
        if not (isinstance(props, dict) and isinstance(props.get("avoid"), list) and props.get("avoid")):
            errors.append(f"{pid}: prop_guidance needs a non-empty 'avoid' list")
    return errors


def _score_profile(profile: dict[str, Any], prompt_tokens: list[str], prompt_norm: str) -> float:
    tag_words: set[str] = set()
    phrases: list[str] = []
    for raw in profile.get("tags") or []:
        tag = " ".join(_WORD_RE.findall(str(raw).lower()))
        if not tag:
            continue
        if " " in tag:
            phrases.append(tag)
        else:
            tag_words |= _variants(tag)

    name_words: set[str] = set()
    for w in tokenize_prompt(str(profile.get("name", ""))):
        name_words |= _variants(w)

    score = 0.0
    counted: set[str] = set()
    for tok in prompt_tokens:
        if tok in counted:
            continue
        variants = _variants(tok)
        if variants & tag_words:
            score += 2.0
            counted.add(tok)
        if variants & name_words:
            score += 1.0
    for phrase in phrases:
        if f" {phrase} " in prompt_norm:
            score += 3.0
    return score


def match_biome_references(prompt: str, limit: int = 2, db_path: Path | None = None) -> list[dict[str, Any]]:
    """Rank reference profiles by tag/name overlap with the prompt.

    Returns up to ``limit`` profile copies (each with a ``match_score``). A secondary profile is only
    included when it scores at least half of the primary, so unrelated biomes never dilute the baseline.
    """
    tokens = tokenize_prompt(prompt)
    if not tokens or limit <= 0:
        return []
    # Phrase matching keeps stopwords so tags like "sea of sand" still match.
    prompt_norm = " " + " ".join(_WORD_RE.findall((prompt or "").lower())) + " "

    scored: list[tuple[float, int, dict[str, Any]]] = []
    for order, prof in enumerate(load_biome_reference_profiles(db_path)):
        s = _score_profile(prof, tokens, prompt_norm)
        if s > 0.0:
            scored.append((s, order, prof))
    if not scored:
        return []
    scored.sort(key=lambda item: (-item[0], item[1]))

    top_score = scored[0][0]
    results: list[dict[str, Any]] = []
    for s, _, prof in scored:
        if len(results) >= limit:
            break
        if results and (s < top_score * 0.5 or s < 2.0):
            break
        match = dict(prof)
        match["match_score"] = round(s, 2)
        results.append(match)
    return results


def _fmt_range(rng: list[float], decimals: int = 2) -> str:
    if decimals == 0:
        return f"{int(rng[0])}..{int(rng[1])}"
    return f"{rng[0]:.{decimals}f}..{rng[1]:.{decimals}f}"


def _fmt_rgb(rgb: list[float]) -> str:
    return "(" + ",".join(f"{v:.2f}" for v in rgb) + ")"


def format_biome_reference_context(matches: list[dict[str, Any]], stylized: bool = False) -> str:
    """Format matched profiles as a compact calibrated-baseline block for the biome user prompt."""
    if not matches:
        return ""
    palette_note = (
        "palette may be stylized, but keep relative value structure (dark vs. bright bands) plausible"
        if stylized
        else "keep albedo/roughness inside these linear-sRGB sanity bands"
    )
    lines = [
        "Calibrated Physical Baseline (local reference DB). Adapt creatively to the prompt, but respect physical scale, "
        f"groundcover, and water logic unless the prompt explicitly overrides them; {palette_note}:"
    ]
    for idx, prof in enumerate(matches):
        role = "primary match" if idx == 0 else "secondary influence"
        lines.append(f"[{idx + 1}] {prof.get('name', prof.get('id', 'profile'))} ({role})")
        lines.append(
            f"- landform_type={prof['landform_type']}, noise_type={prof['noise_type']}, "
            f"groundcover_style={prof['groundcover_style']}, water_type={prof['water_type']} "
            f"(water_level_ratio {_fmt_range(prof['water_level_ratio_range'])})"
        )
        lines.append(
            f"- erosion_strength {_fmt_range(prof['erosion_strength_range'])}, "
            f"talus_angle_deg {_fmt_range(prof['talus_angle_deg_range'], 0)}, "
            f"terrace_steps {_fmt_range(prof['terrace_steps_range'], 0)}, "
            f"terrace_strength {_fmt_range(prof['terrace_strength_range'])}"
        )
        lines.append(
            f"- ground_tile_meters {_fmt_range(prof['ground_tile_meters_range'], 1)}, "
            f"cliff_tile_meters {_fmt_range(prof['cliff_tile_meters_range'], 1)}"
        )
        albedo = prof.get("albedo_guidance") or {}
        bands = [
            f"{band} {_fmt_rgb(albedo[band][0])}..{_fmt_rgb(albedo[band][1])}"
            for band in _ALBEDO_BANDS
            if band in albedo
        ]
        if bands:
            lines.append(f"- albedo (linear sRGB): {'; '.join(bands)}")
        rough = prof.get("roughness_guidance") or {}
        r_bands = [f"{band} {_fmt_range(rough[band])}" for band in _ROUGHNESS_BANDS if band in rough]
        if r_bands:
            lines.append(f"- roughness: {', '.join(r_bands)}")
        pg = prof.get("prop_guidance") or {}
        prop_bits = []
        if pg.get("use"):
            prop_bits.append("use " + "; ".join(pg["use"]))
        if pg.get("avoid"):
            prop_bits.append("AVOID " + "; ".join(pg["avoid"]))
        if prop_bits:
            lines.append(f"- props: {' | '.join(prop_bits)}")
        if pg.get("notes"):
            lines.append(f"- note: {pg['notes']}")
    return "\n".join(lines)
