"""What the sky should look like: a small plain dictionary that words, sliders, recipes and the AI all edit.

Standard library only, because the Unreal tab loads this file directly. ``export/ue5_sky.py`` turns the
dictionary into Ultra Dynamic Sky settings.
"""

from __future__ import annotations

import json
import math
import re
import sys
from typing import Any

# key: (low, high, default, what it means). hour is 0-24 with sunrise at 6 and sunset at 18.
SKY_FIELDS: dict[str, tuple[float, float, float, str]] = {
    "hour": (0.0, 24.0, 9.5, "Time of day in hours. Sunrise is 6, sunset is 18, so golden hour is about 6.8 or 17.2."),
    "clouds": (0.0, 10.0, 3.0, "Cloud cover: 0 clear, 3 scattered, 6 mostly cloudy, 9-10 overcast."),
    "fog": (0.0, 10.0, 1.0, "Haze and fog: 0 crystal clear, 1 normal air, 4 misty, 8 thick fog."),
    "dust": (0.0, 10.0, 0.0, "Airborne dust or sand: 0 none, 3 dusty air, 8 sandstorm."),
    "rain": (0.0, 10.0, 0.0, "Rain: 0 none, 3 light, 6 steady, 9 downpour. Needs clouds of 7 or more."),
    "snow": (0.0, 10.0, 0.0, "Snowfall: 0 none, 3 light, 6 steady, 9 blizzard. Needs clouds of 6 or more."),
    "lightning": (0.0, 10.0, 0.0, "Thunder and lightning: 0 none, 5 regular, 9 violent."),
    "wind": (0.0, 10.0, 2.0, "Wind: 0 still, 2 breeze, 6 strong, 9 gale."),
    "sun_yaw": (0.0, 360.0, 300.0, "Compass direction sunlight travels toward, in degrees."),
    "brightness": (0.2, 3.0, 1.0, "Overall light level, 1 is natural."),
    "saturation": (0.0, 2.0, 1.0, "Color strength of sky and light, 1 is natural."),
    "stars": (0.0, 3.0, 0.75, "Star brightness at night."),
    "moon": (0.0, 30.0, 0.0, "Moon phase in days: 0 and 30 full, 15 new."),
    "aurora": (0.0, 1.0, 0.0, "Northern lights at night: 0 none, 0.3 visible, 1 intense."),
}
MAX_ELEVATION = 60.0  # how high Ultra Dynamic Sky's sun gets at noon with its standard 30 degree tilt

LOOKS: dict[str, dict[str, float]] = {
    "Clear morning": {"hour": 8.3, "clouds": 1.5, "fog": 0.8},
    "Golden hour": {"hour": 17.25, "clouds": 3.5, "fog": 1.6},
    "Fiery sunset": {"hour": 17.75, "clouds": 5.2, "fog": 1.8, "saturation": 1.2},
    "Misty dawn": {"hour": 6.45, "clouds": 3.0, "fog": 4.5, "wind": 0.6},
    "Overcast": {"hour": 11.0, "clouds": 8.8, "fog": 2.2},
    "Thunderstorm": {"hour": 15.0, "clouds": 9.6, "fog": 3.4, "rain": 7.5, "lightning": 6.5, "wind": 6.5},
    "Snowfall": {"hour": 8.2, "clouds": 6.0, "fog": 3.0, "snow": 5.0, "wind": 2.5, "brightness": 1.7},
    "Sandstorm": {"hour": 16.0, "clouds": 4.0, "fog": 3.0, "dust": 7.0, "wind": 8.0},
    "Starry night": {"hour": 23.5, "clouds": 0.6, "fog": 0.5, "stars": 1.6},
    "Northern lights": {"hour": 23.0, "clouds": 0.8, "fog": 0.5, "aurora": 0.55, "stars": 1.3, "moon": 12.0},
}
WEATHER_KEYS = ("rain", "snow", "lightning", "dust", "aurora")


def clean_sky(data: dict[str, Any] | None, base: dict[str, float] | None = None) -> dict[str, float]:
    """A complete sky: ``data`` over ``base`` (or the defaults), with every value inside its range."""
    out = {key: default for key, (_lo, _hi, default, _why) in SKY_FIELDS.items()}
    for source in (base, data):
        for key, value in (source or {}).items():
            if key not in SKY_FIELDS or isinstance(value, bool):
                continue
            try:
                number = float(value)
            except (TypeError, ValueError):
                continue
            if not math.isfinite(number):
                continue
            low, high = SKY_FIELDS[key][:2]
            out[key] = number % 360.0 if key == "sun_yaw" else max(low, min(high, number))
    return {key: round(value, 3) for key, value in out.items()}


def look(name: str, current: dict[str, float] | None = None) -> dict[str, float]:
    """A ready-made sky. The sun keeps coming from where it does now."""
    keep = {"sun_yaw": current["sun_yaw"]} if current and "sun_yaw" in current else {}
    return clean_sky(LOOKS[name], keep)


# -- sun geometry, as measured from Ultra Dynamic Sky in the editor --

def hour_for_elevation(elevation_deg: float, evening: bool) -> float:
    """The hour at which the sun stands this high."""
    if elevation_deg <= 0.0:
        return 18.0 - max(-6.0, elevation_deg) / 12.0 if evening else 6.0 + max(-6.0, elevation_deg) / 12.0
    ratio = math.sin(math.radians(min(elevation_deg, MAX_ELEVATION - 0.01))) / math.cos(math.radians(90.0 - MAX_ELEVATION))
    after_dawn = math.degrees(math.asin(min(1.0, ratio))) / 15.0
    return 18.0 - after_dawn if evening else 6.0 + after_dawn


def light_yaw_offset(hour: float) -> float:
    """Yaw of the sunlight at this hour while Ultra Dynamic Sky's own Sun Yaw is 0."""
    turn = math.radians((hour - 6.0) * 15.0)
    return -math.degrees(math.atan2(math.cos(turn), math.sin(turn) * math.sin(math.radians(90.0 - MAX_ELEVATION))))


# -- from a biome --

def sky_for_biome(spec: dict[str, Any] | None) -> dict[str, float]:
    """The recipe's own sky when it has one, otherwise one that fits its light, air and name."""
    spec = spec or {}
    air = spec.get("atmosphere") or {}
    words = f"{spec.get('biome_name', '')} {spec.get('mood_summary', '')}".lower()
    evening = bool(re.search(r"sunset|dusk|evening|twilight|golden|afternoon", words))
    arid = spec.get("groundcover_style") == "ARID_SCRUB_PEBBLES"
    derived = {
        # The built-in lighting never goes below 12 degrees either: lower suns leave most of a landscape black.
        "hour": hour_for_elevation(max(12.0, float(air.get("sun_elevation_deg", 20.0))), evening),
        "sun_yaw": float(air.get("sun_rotation_deg", 300.0)),
        "clouds": 1.0 + 7.0 * float(air.get("cloud_gobo_coverage", 0.35)) * (0.5 if arid else 1.0),
        "fog": max(0.3, min(6.0, float(air.get("fog_density", 0.005)) * 180.0)) if air.get("fog_enabled", True) else 0.3,
        "dust": 0.6 if arid else 0.0,
    }
    if re.search(r"mist|fog|haz", words):
        derived["fog"] = max(derived["fog"], 2.6)
    return clean_sky(spec.get("sky"), derived)


# -- from words, without an AI --

_TIMES = (
    (r"golden hour", 17.25), (r"before (?:sunrise|dawn)|first light", 5.8), (r"sunrise|daybreak", 6.35), (r"\bdawn\b", 6.5),
    (r"early morning", 7.4), (r"late morning", 10.5), (r"\bmorning\b", 8.5), (r"\bnoon\b|midday|high sun", 12.0),
    (r"late afternoon", 16.6), (r"\bafternoon\b", 15.0), (r"sunset|sundown", 17.7), (r"dusk|twilight|blue hour", 18.15),
    (r"\bevening\b", 17.3), (r"midnight", 0.0), (r"\bnight|moonli|starry|\bstars\b|stargaz", 23.3), (r"\bdaytime\b|\bday\b", 10.5),
)
# words: (what it sets). Later rows win, so stronger weather comes last.
_WEATHER = (
    (r"clear (?:sky|skies)|cloudless|blue sky|\bclear\b|\bsunny\b", {"clouds": 0.7, "fog": 0.7, **dict.fromkeys(WEATHER_KEYS[:4], 0.0)}),
    (r"few clouds|scattered|partly cloudy|puffy|some clouds", {"clouds": 3.5}),
    (r"(?<!partly )\bcloudy\b|(?<!few )(?<!some )(?<!scattered )(?<!puffy )\bclouds\b", {"clouds": 6.0}), (r"dramatic (?:clouds|sky)|broken cloud", {"clouds": 5.5, "saturation": 1.15}),
    (r"overcast|gr[ea]y sky|gloomy|moody", {"clouds": 9.0, "fog": 2.4}),
    (r"\bhaz[ey]+\b", {"fog": 2.8}), (r"\bmist(?:y)?\b|low fog|light fog", {"fog": 4.0}), (r"\bfog(?:gy)?\b", {"fog": 6.0}),
    (r"(?:thick|dense|heavy) fog", {"fog": 8.5}), (r"\bdust(?:y)?\b", {"dust": 3.0, "wind": 4.0}),
    (r"sand ?storm|dust ?storm", {"dust": 7.5, "wind": 8.0, "fog": 3.0}),
    (r"drizzl|light rain|shower", {"rain": 3.0, "clouds": 8.0}), (r"\brain(?:y|ing)?\b(?!bow)", {"rain": 5.5, "clouds": 8.8, "fog": 2.8}),
    (r"downpour|heavy rain|pouring", {"rain": 8.5, "clouds": 9.6, "fog": 3.6}),
    (r"light snow|flurr", {"snow": 2.5, "clouds": 7.0}), (r"\bsnow(?:y|ing|fall)?\b", {"snow": 5.0, "clouds": 8.4, "fog": 3.0}),
    (r"blizzard|snow ?storm", {"snow": 9.0, "clouds": 9.6, "fog": 5.5, "wind": 8.5}),
    (r"lightning|thunder", {"lightning": 6.0, "clouds": 9.4}),
    (r"(?<!sand)(?<!sand )(?<!dust)(?<!dust )(?<!snow)(?<!snow )\bstorm(?:y)?\b|thunderstorm|tempest",
     {"clouds": 9.6, "rain": 7.0, "lightning": 6.0, "wind": 6.5, "fog": 3.2}),
    (r"\bbreez[ey]+\b", {"wind": 3.0}), (r"\bwindy\b|strong wind", {"wind": 6.0}), (r"\bgale\b|howling", {"wind": 9.0}),
    (r"\bcalm\b|\bstill air\b|windless", {"wind": 0.3}), (r"aurora|northern lights", {"aurora": 0.55, "stars": 1.3}),
    (r"starry|stargaz|lots of stars", {"stars": 1.7}), (r"full moon|moonlit", {"moon": 0.0}), (r"new moon|moonless", {"moon": 15.0}),
    (r"crescent", {"moon": 12.0}), (r"vivid|vibrant|fiery|blazing", {"saturation": 1.25}), (r"muted|desaturated|washed", {"saturation": 0.7}),
)
_AMOUNTS = {"cloud": "clouds", "fog": "fog", "mist": "fog", "haze": "fog", "dust": "dust", "sand": "dust", "rain": "rain",
            "snow": "snow", "lightning": "lightning", "thunder": "lightning", "wind": "wind", "stars": "stars", "aurora": "aurora"}
_COMPASS = {"north": 0.0, "northeast": 45.0, "east": 90.0, "southeast": 135.0, "south": 180.0, "southwest": 225.0,
            "west": 270.0, "northwest": 315.0}


def _clock(text: str) -> float | None:
    found = re.search(r"\b(\d{1,2})(?::(\d{2}))?\s*(am|pm)\b", text) or re.search(r"\b([01]?\d|2[0-3]):([0-5]\d)()\b", text)
    if not found:
        return None
    hour, minute, half = int(found[1]), int(found[2] or 0), found[3]
    if half:
        if not 1 <= hour <= 12:
            return None
        hour = hour % 12 + (12 if half == "pm" else 0)
    return hour + minute / 60.0


def sky_from_words(text: str, current: dict[str, float] | None = None) -> tuple[dict[str, float], bool]:
    """(new sky, whether anything was understood). Only changes what the words talk about."""
    sky, low = clean_sky(current), " ".join(str(text).lower().split())
    change: dict[str, float] = {}
    # "no fog", "more clouds", "less wind" first, and out of the way of the plain words.
    things = "|".join(sorted(_AMOUNTS, key=len, reverse=True))

    def amount(match: re.Match[str]) -> str:
        key, how = _AMOUNTS[match[2]], match[1]
        low_end, high_end = SKY_FIELDS[key][:2]
        step = 0.2 * (high_end - low_end)
        if how in ("no", "without", "remove", "stop", "zero"):
            change[key] = low_end
        else:
            much = 2.0 if "much" in how or "lot" in how else 1.0
            change[key] = sky[key] + step * much * (-1.0 if re.search(r"less|fewer|reduce", how) else 1.0)
        return " "

    rest = re.sub(rf"\b(no|without(?: any)?|remove|stop|zero|much more|much less|a lot more|a lot less|more|less|fewer|extra|add|reduce)"
                  rf" (?:the )?({things})[a-z]*", amount, low)
    asked = set(change)
    hour = _clock(rest)
    if hour is None:
        hour = next((h for pattern, h in _TIMES if re.search(pattern, rest)), None)
    for pattern, values in _WEATHER:
        if re.search(pattern, rest):
            for key, value in values.items():
                if key in asked or (value == 0.0 and key in change):
                    continue  # "no fog" beats what a storm usually brings
                change[key] = max(value, change.get(key, 0.0)) if key == "fog" else value
    if hour is not None:
        change["hour"] = hour
    elif change.get("aurora") and 5.5 < sky["hour"] < 18.5:
        change["hour"] = 23.0  # it only shows at night
    side = re.search(r"(?:sun|light)(?:light)?(?: \w+){0,3} from (?:the )?(north ?east|north ?west|south ?east|south ?west|north|south|east|west)", rest)
    if side:
        change["sun_yaw"] = (_COMPASS[side[1].replace(" ", "")] + 180.0) % 360.0
    if re.search(r"\bbrighter\b|lighten", rest):
        change["brightness"] = sky["brightness"] * 1.3
    elif re.search(r"\bdarker\b|\bdimmer\b|darken", rest):
        change["brightness"] = sky["brightness"] / 1.3
    if re.search(r"\blater\b", rest) and hour is None:
        change["hour"] = (sky["hour"] + 1.5) % 24.0
    elif re.search(r"\bearlier\b", rest) and hour is None:
        change["hour"] = (sky["hour"] - 1.5) % 24.0
    out = clean_sky(change, sky)
    if out["clouds"] > 8.0 and not asked & {"clouds"} and "hour" in change and min(abs(out["hour"] - 6.0), abs(out["hour"] - 18.0)) < 1.2:
        # Full overcast hides a low sun completely: leave it a gap and a little height, and keep the air clear enough.
        out.update(clouds=7.6, fog=min(out["fog"], 3.2), hour=max(6.9, out["hour"]) if out["hour"] < 12.0 else min(17.1, out["hour"]))
    return out, bool(change)


# -- from words, with an AI --

def sky_response_schema() -> dict[str, Any]:
    return {"type": "OBJECT",
            "description": "Sky, light and weather over the scene.",
            "properties": {key: {"type": "NUMBER", "description": f"{why} Range {low:g} to {high:g}."}
                           for key, (low, high, _default, why) in SKY_FIELDS.items()},
            "required": ["hour", "clouds", "fog"]}


def ask_ai(text: str, current: dict[str, float], api_key: str) -> dict[str, float]:
    from .ai_client import DEFAULT_VERCEL_MODEL, _call_structured_json

    sky = clean_sky(current)
    parsed = _call_structured_json(
        prompt=(f"Here is the current sky as JSON:\n{json.dumps(sky)}\n\nChange it like this: {text.strip()}\n"
                "Return the complete sky. Alter only what the request needs and copy every other value exactly."),
        system_instruction=("You light outdoor scenes for film and games. Turn a short request into sky settings. Keep weather "
                            "believable: rain, snow and lightning need heavy clouds, and an aurora needs night and few clouds."),
        response_schema=sky_response_schema(), schema_name="scene_sky", api_key=api_key, model=DEFAULT_VERCEL_MODEL,
        temperature=0.3, timeout_sec=60.0)
    return clean_sky(parsed, sky)


def main(argv: list[str] | None = None) -> int:
    """``sky.py <json: {"text", "current"}>``; the key comes from AI_BIOME_API_KEY. Prints the new sky."""
    import os

    request = json.loads((argv or sys.argv[1:])[0])
    print("SKY " + json.dumps(ask_ai(request["text"], request["current"], os.environ.get("AI_BIOME_API_KEY", ""))))
    return 0
