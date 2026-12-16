"""NAS asset auto-indexer: scans a Fab/Megascans library and writes ``asset_catalog.json``.

Standard library only and free of package-relative imports, so it runs anywhere:

    python ai_biome_composer/core/index_nas_assets.py --root Z:\\Megascans --dry-run
    (Unreal Editor Output Log, Cmd)  py "C:/.../index_nas_assets.py" --root Z:/Megascans

Library layout it understands::

    <root>/<domain>/<biome>/<category>/<asset folder | .glb | .gltf>
    <root>/shared/<category>/<asset folder | .glb | .gltf>        -> biomes ["any"]

Strictly read-only on the library: files are only ever opened for reading. The one
write is the catalog itself (``--out``), which is rewritten only when its content hash
changes, so re-running on an unchanged library leaves the file byte-for-byte identical.

Surfaces are recognised from the Quixel sidecar ``asset_type``, then the category
folder name. Texture maps are detected for both Fab naming styles
(``T_<id>_4K_B.png`` / ``_N`` / ``_ORM`` / ``_H`` and ``..._High_4K_albedo.jpeg`` /
``_normal`` / ``_orm``). The catalog records where displacement lives (a separate
height map vs the ORM blue channel), because the UE landscape material needs to know.

Model dimensions come from the POSITION accessor min/max of LOD0 meshes, transformed
through the full glTF node hierarchy (Fab sources are centimetres under 0.01 matrices,
Quixel plants are Z-up under rotations), reported in glTF's Y-up metres:
width = X, height = Y, depth = Z.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import struct
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1
GENERATOR = "index_nas_assets.py"
DEFAULT_ROOT = r"Z:\Megascans"
ROOT_ENV_VAR = "AIBIOME_NAS_ROOT"
SHARED_DOMAIN = "shared"
ANY_BIOME = "any"

SURFACE_CATEGORIES = {"surfaces", "surface", "materials", "decals", "atlases"}
SURFACE_SIDECAR_TYPES = {"surface", "decal", "atlas", "imperfection", "displacement"}
LANDSCAPE_LAYER_PREFIXES = {"ground": "Ground", "cliff": "Cliff", "path": "Path", "shoreline": "Shoreline"}
PLACEMENT_PREFIXES = ("debris", "cliff", "path", "ledge", "ground", "shoreline", "boulder", "rock", "log", "stump",
                      "grass", "fern", "shrub", "flower", "bush", "tree")
SMALL_SCATTER_MAX_M = 1.0      # < 1 m           -> small_scatter
MEDIUM_PROP_MAX_M = 4.0        # 1 m .. 4 m      -> medium_prop, > 4 m -> large_structure

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".tga", ".tif", ".tiff", ".exr", ".bmp", ".webp"}
MESH_EXTS = {".gltf", ".glb"}
SKIP_PREFIXES = (".", "#", "@", "$", "~")
SKIP_NAMES = {"thumbs.db", "desktop.ini", "asset_catalog.json"}
ALTERNATE_DIRS = {"standard"}          # Quixel "nonUE" duplicates live here
TAG_STOPWORDS = {"high", "medium", "low", "mid", "tier", "lod", "lod0", "sm", "t", "the", "and", "of", "a"}

# Last filename token (lower case) -> texture kind
TEXTURE_CODES = {
    "albedo": "base_color", "basecolor": "base_color", "bc": "base_color", "b": "base_color", "d": "base_color",
    "diffuse": "base_color", "color": "base_color", "col": "base_color",
    "b-o": "base_color_opacity",
    "normal": "normal", "n": "normal", "nrm": "normal", "nor": "normal", "normalgl": "normal", "normaldx": "normal",
    "n-t": "normal_translucency",
    "orm": "orm", "arm": "orm", "ordp": "ordp", "ort": "ort",
    "h": "height", "height": "height", "displacement": "height", "disp": "height", "dp": "height",
    "opacity": "opacity", "o": "opacity", "alpha": "opacity",
    "roughness": "roughness", "rough": "roughness", "r": "roughness",
    "ao": "ao", "occlusion": "ao", "ambientocclusion": "ao",
    "metallic": "metallic", "metalness": "metallic",
    "translucency": "translucency", "specular": "specular", "cavity": "cavity", "gloss": "gloss", "bump": "bump",
    "fuzz": "fuzz", "mask": "mask",
}
ORM_LAYOUTS = {"orm": "ao_roughness_metallic", "ordp": "ao_roughness_displacement", "ort": "ao_roughness_translucency"}
LOD_RE = re.compile(r"(?:^|_)lod(\d+)(?=_|$)", re.IGNORECASE)
RES_RE = re.compile(r"^(\d{1,2})k$", re.IGNORECASE)
FAB_ID_RE = re.compile(r"^[A-Za-z0-9]{4,12}$")

GLB_MAGIC = b"glTF"
GLB_JSON_CHUNK = 0x4E4F534A


class CatalogError(RuntimeError):
    """Fatal indexing problem (bad root, refusing to overwrite a foreign file...)."""


# ----------------------------------------------------------------------------
# Small helpers
# ----------------------------------------------------------------------------

def _posix(path: Path | str) -> str:
    return str(path).replace("\\", "/")


def _skip(name: str) -> bool:
    return name.startswith(SKIP_PREFIXES) or name.lower() in SKIP_NAMES


def _subdirs(path: Path) -> list[Path]:
    try:
        return sorted((p for p in path.iterdir() if p.is_dir() and not _skip(p.name)), key=lambda p: p.name.lower())
    except OSError:
        return []


def _walk_files(folder: Path) -> list[Path]:
    out: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(folder, followlinks=False):
        dirnames[:] = sorted(d for d in dirnames if not _skip(d))
        out.extend(Path(dirpath) / f for f in sorted(filenames) if not _skip(f))
    return out


def _tokens(name: str) -> list[str]:
    return [t for t in re.split(r"[_\-\s]+", name) if t]


def _res_value(res: str | None) -> int:
    m = RES_RE.match(res or "")
    return int(m.group(1)) if m else 0


def size_tier(max_dimension_m: float) -> str:
    if max_dimension_m < SMALL_SCATTER_MAX_M:
        return "small_scatter"
    if max_dimension_m <= MEDIUM_PROP_MAX_M:
        return "medium_prop"
    return "large_structure"


def suggested_tiling(physical_size_m: float | None) -> float | None:
    """Landscape <Layer>_Tiling (UVs per cm) so one texture repeat spans the scan's real size."""
    if not physical_size_m or physical_size_m <= 0:
        return None
    return round(1.0 / (physical_size_m * 100.0), 6)


# ----------------------------------------------------------------------------
# Textures
# ----------------------------------------------------------------------------

def classify_texture(filename: str) -> dict[str, Any] | None:
    """Kind, resolution and billboard flag for an image file name, or None if not an image."""
    stem, ext = os.path.splitext(filename)
    if ext.lower() not in IMAGE_EXTS:
        return None
    parts = [t for t in re.split(r"[_\s]+", stem) if t]
    low = [t.lower() for t in parts]
    res = next((t.upper() for t in low if RES_RE.match(t)), None)
    kind = TEXTURE_CODES.get(low[-1], "unknown") if low else "unknown"
    return {"kind": kind, "resolution": res, "billboard": "billboard" in low}


def _pick(cands: list[tuple[dict[str, Any], str]]) -> tuple[dict[str, Any], str] | None:
    usable = [c for c in cands if not c[0]["billboard"]]
    if not usable:
        return None
    return sorted(usable, key=lambda c: (-_res_value(c[0]["resolution"]), c[1].count("/"), c[1].lower()))[0]


def collect_maps(files: list[tuple[str, str]]) -> dict[str, Any]:
    """files: (file name, root-relative path). Returns maps + derived flags."""
    by_kind: dict[str, list[tuple[dict[str, Any], str]]] = {}
    for name, rel in files:
        info = classify_texture(name)
        if info is not None:
            by_kind.setdefault(info["kind"], []).append((info, rel))

    chosen: dict[str, tuple[dict[str, Any], str] | None] = {
        "base_color": _pick(by_kind.get("base_color", [])) or _pick(by_kind.get("base_color_opacity", [])),
        "normal": _pick(by_kind.get("normal", [])) or _pick(by_kind.get("normal_translucency", [])),
        "height": _pick(by_kind.get("height", [])),
        "opacity": _pick(by_kind.get("opacity", [])),
    }
    orm_kind = next((k for k in ("ordp", "orm", "ort") if _pick(by_kind.get(k, []))), None)
    chosen["orm"] = _pick(by_kind[orm_kind]) if orm_kind else None

    used = {c[1] for c in chosen.values() if c}
    other = sorted(
        ({"type": ("billboard_" if info["billboard"] else "") + kind, "file": rel}
         for kind, cands in by_kind.items() for info, rel in cands if rel not in used),
        key=lambda o: o["file"].lower(),
    )
    maps = {k: (chosen[k][1] if chosen[k] else None) for k in ("base_color", "normal", "orm", "height", "opacity")}
    maps["other"] = other
    resolutions = [c[0]["resolution"] for c in chosen.values() if c and c[0]["resolution"]]
    base = chosen["base_color"]
    resolution = base[0]["resolution"] if base and base[0]["resolution"] else (
        max(resolutions, key=_res_value) if resolutions else None)
    has_opacity = chosen["opacity"] is not None or (base is not None and base[0]["kind"] == "base_color_opacity")
    return {
        "maps": maps,
        "resolution": resolution,
        "orm_layout": ORM_LAYOUTS.get(orm_kind) if orm_kind else None,
        "has_opacity": has_opacity,
        "image_count": sum(len(v) for v in by_kind.values()),
    }


def displacement_source(maps: dict[str, Any], orm_layout: str | None) -> str | None:
    if maps.get("height"):
        return "height_map"
    if orm_layout == "ao_roughness_displacement":
        return "orm_b"
    return None


# ----------------------------------------------------------------------------
# glTF / GLB
# ----------------------------------------------------------------------------

def read_gltf_json(path: Path) -> dict[str, Any]:
    """The glTF JSON document of a .gltf file or the JSON chunk of a .glb (binary chunk not read)."""
    if path.suffix.lower() == ".glb":
        with path.open("rb") as fh:
            header = fh.read(12)
            if len(header) < 12:
                raise ValueError("GLB shorter than its 12-byte header")
            magic, version, _length = struct.unpack("<4sII", header)
            if magic != GLB_MAGIC:
                raise ValueError("not a GLB file (bad magic)")
            if version != 2:
                raise ValueError(f"unsupported GLB version {version}")
            chunk_header = fh.read(8)
            if len(chunk_header) < 8:
                raise ValueError("GLB has no JSON chunk")
            chunk_len, chunk_type = struct.unpack("<II", chunk_header)
            if chunk_type != GLB_JSON_CHUNK:
                raise ValueError("first GLB chunk is not JSON")
            data = fh.read(chunk_len)
            if len(data) < chunk_len:
                raise ValueError("GLB JSON chunk truncated")
        return json.loads(data.decode("utf-8").rstrip(" \x00"))
    with path.open("r", encoding="utf-8") as fh:
        return json.load(fh)


Mat = list[float]  # 4x4, column-major (glTF order)
IDENTITY: Mat = [1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0]


def _mat_mul(a: Mat, b: Mat) -> Mat:
    return [sum(a[k * 4 + r] * b[c * 4 + k] for k in range(4)) for c in range(4) for r in range(4)]


def _trs(node: dict[str, Any]) -> Mat:
    if "matrix" in node:
        return [float(v) for v in node["matrix"]]
    tx, ty, tz = (float(v) for v in node.get("translation", (0, 0, 0)))
    qx, qy, qz, qw = (float(v) for v in node.get("rotation", (0, 0, 0, 1)))
    sx, sy, sz = (float(v) for v in node.get("scale", (1, 1, 1)))
    r = [
        1 - 2 * (qy * qy + qz * qz), 2 * (qx * qy + qz * qw), 2 * (qx * qz - qy * qw),
        2 * (qx * qy - qz * qw), 1 - 2 * (qx * qx + qz * qz), 2 * (qy * qz + qx * qw),
        2 * (qx * qz + qy * qw), 2 * (qy * qz - qx * qw), 1 - 2 * (qx * qx + qy * qy),
    ]
    return [r[0] * sx, r[1] * sx, r[2] * sx, 0.0, r[3] * sy, r[4] * sy, r[5] * sy, 0.0,
            r[6] * sz, r[7] * sz, r[8] * sz, 0.0, tx, ty, tz, 1.0]


def _apply(m: Mat, p: tuple[float, float, float]) -> tuple[float, float, float]:
    x, y, z = p
    return (m[0] * x + m[4] * y + m[8] * z + m[12],
            m[1] * x + m[5] * y + m[9] * z + m[13],
            m[2] * x + m[6] * y + m[10] * z + m[14])


def _lod_of(names: list[str]) -> int:
    for name in names:  # nearest node first
        m = LOD_RE.search(name or "")
        if m:
            return int(m.group(1))
    return 0


def _primitive_triangles(doc: dict[str, Any], prim: dict[str, Any]) -> int:
    accessors = doc.get("accessors", [])
    idx = prim.get("indices")
    count = accessors[idx]["count"] if idx is not None else accessors[prim["attributes"]["POSITION"]]["count"]
    mode = prim.get("mode", 4)
    if mode == 4:
        return count // 3
    if mode in (5, 6):
        return max(0, count - 2)
    return 0


def _empty_box() -> list[list[float]]:
    return [[math.inf] * 3, [-math.inf] * 3]


def _grow(box: list[list[float]], p: tuple[float, float, float]) -> None:
    for i in range(3):
        box[0][i] = min(box[0][i], p[i])
        box[1][i] = max(box[1][i], p[i])


def _dims(box: list[list[float]]) -> dict[str, float]:
    return {"width": round(box[1][0] - box[0][0], 4), "depth": round(box[1][2] - box[0][2], 4),
            "height": round(box[1][1] - box[0][1], 4)}


def analyze_gltf(doc: dict[str, Any]) -> dict[str, Any]:
    """Node-transformed LOD0 bounds, triangle counts and variants of a glTF document."""
    nodes = doc.get("nodes", [])
    meshes = doc.get("meshes", [])
    accessors = doc.get("accessors", [])
    scenes = doc.get("scenes") or []
    if scenes:
        roots = list(scenes[doc.get("scene", 0) or 0].get("nodes", []))
    else:
        children = {c for n in nodes for c in n.get("children", [])}
        roots = [i for i in range(len(nodes)) if i not in children]

    overall = _empty_box()
    variants: dict[str, dict[str, Any]] = {}
    triangles = 0
    lods: set[int] = set()
    missing_minmax = 0

    stack = [(r, IDENTITY, [nodes[r].get("name", "")], nodes[r].get("name") or f"node{r}") for r in roots]
    visited = 0
    while stack:
        index, parent, lineage, root_name = stack.pop()
        visited += 1
        if visited > 100000:
            raise ValueError("node graph too large or cyclic")
        node = nodes[index]
        world = _mat_mul(parent, _trs(node))
        if "mesh" in node:
            lod = _lod_of(lineage[::-1])
            lods.add(lod)
            if lod == 0:
                key = re.sub(r"(?:^|_)lod\d+(?=_|$)", "", root_name, flags=re.IGNORECASE) or root_name
                var = variants.setdefault(key, {"box": _empty_box(), "triangles": 0})
                for prim in meshes[node["mesh"]].get("primitives", []):
                    acc = accessors[prim["attributes"]["POSITION"]]
                    if "min" not in acc or "max" not in acc:
                        missing_minmax += 1
                        continue
                    lo, hi = acc["min"], acc["max"]
                    for corner in ((x, y, z) for x in (lo[0], hi[0]) for y in (lo[1], hi[1]) for z in (lo[2], hi[2])):
                        p = _apply(world, corner)
                        _grow(var["box"], p)
                        _grow(overall, p)
                    tris = _primitive_triangles(doc, prim)
                    var["triangles"] += tris
                    triangles += tris
        for child in node.get("children", []):
            stack.append((child, world, lineage + [nodes[child].get("name", "")], root_name))

    if math.isinf(overall[0][0]):
        raise ValueError("no LOD0 mesh with POSITION min/max found" + (
            f" ({missing_minmax} primitives lack min/max)" if missing_minmax else ""))
    variant_list = []
    if len(variants) > 1:
        for name in sorted(variants):
            dims = _dims(variants[name]["box"])
            variant_list.append({"name": name, "dimensions_m": dims, "size_tier": size_tier(max(dims.values())),
                                 "triangle_count": variants[name]["triangles"]})
    dims = _dims(overall)
    images = doc.get("images", [])
    return {
        "dimensions_m": dims,
        "bounds_m": {"min": [round(v, 4) for v in overall[0]], "max": [round(v, 4) for v in overall[1]]},
        "size_tier": size_tier(max(dims.values())),
        "mesh_count": len(meshes),
        "lod_count": len(lods),
        "triangle_count": triangles,
        "variants": variant_list,
        "embedded_textures": sum(1 for im in images if "bufferView" in im or str(im.get("uri", "")).startswith("data:")),
        "missing_minmax": missing_minmax,
    }


# ----------------------------------------------------------------------------
# Sidecar / IDs / tags
# ----------------------------------------------------------------------------

def _category_chain(categories: Any) -> list[str]:
    chain: list[str] = []
    while isinstance(categories, dict) and categories:
        key = sorted(categories)[0]
        chain.append(str(key).lower())
        categories = categories[key]
    return chain


def read_sidecar(path: Path) -> dict[str, Any] | None:
    """Quixel/Fab asset JSON (has an id plus assetCategories or semanticTags), else None."""
    try:
        with path.open("r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or "id" not in data or not ({"assetCategories", "semanticTags"} & set(data)):
        return None
    semantic = data.get("semanticTags") if isinstance(data.get("semanticTags"), dict) else {}
    chain = _category_chain(data.get("assetCategories"))
    asset_type = str(semantic.get("asset_type") or (chain[0] if chain else "")).lower() or None
    size = None
    for candidate in (semantic.get("maxSize"), data.get("physicalSize")):
        if isinstance(candidate, (int, float)) and candidate > 0:
            size = float(candidate)
            break
        if isinstance(candidate, str):
            nums = [float(n) for n in re.findall(r"\d+(?:\.\d+)?", candidate)]
            if nums:
                size = max(nums)
                break
    env = data.get("environment") if isinstance(data.get("environment"), dict) else {}
    tags = sorted({str(t).strip().lower() for t in data.get("tags", []) if str(t).strip()})
    return {
        "id": str(data["id"]),
        "name": data.get("name"),
        "asset_type": asset_type,
        "categories": chain,
        "environment": {k: env[k] for k in ("biome", "region") if k in env},
        "tags": tags,
        "physical_size_m": size,
    }


def fab_id_from_filenames(names: list[str]) -> str | None:
    votes: Counter[str] = Counter()
    for name in names:
        stem = os.path.splitext(name)[0]
        parts = stem.split("_")
        low = [p.lower() for p in parts]
        if len(parts) >= 3 and low[0] in ("t", "sm") and FAB_ID_RE.match(parts[1]):
            votes[parts[1]] += 1
        if "tier" in low:
            i = low.index("tier")
            if i >= 1 and FAB_ID_RE.match(parts[i - 1]):
                votes[parts[i - 1]] += 1
        for marker in ("high", "medium", "low"):
            if marker in low:
                i = low.index(marker)
                if i >= 1 and FAB_ID_RE.match(parts[i - 1]) and not parts[i - 1].isdigit():
                    votes[parts[i - 1]] += 1
    if not votes:
        return None
    top = max(votes.values())
    return sorted(k for k, v in votes.items() if v == top)[0]


def semantic_tags(name: str, strip: set[str], drop_prefix: str | None) -> list[str]:
    out: list[str] = []
    toks = [t.lower() for t in _tokens(name)]
    if drop_prefix and toks and toks[0] == drop_prefix:
        toks = toks[1:]
    for t in toks:
        if t in strip or t in TAG_STOPWORDS or t.isdigit() or RES_RE.match(t) or t in out:
            continue
        out.append(t)
    return out


def _display_name(sidecar: dict[str, Any] | None, mesh_file: str | None, fab_id: str | None, fallback: str) -> str:
    if sidecar and sidecar.get("name"):
        return str(sidecar["name"])
    if mesh_file:
        parts = [p for p in os.path.splitext(os.path.basename(mesh_file))[0].split("_") if p]
        keep = [p for p in parts if p.lower() not in TAG_STOPWORDS and p != fab_id and not p.lower().startswith("tier")]
        if keep and not (len(keep) == 1 and keep[0] == fab_id):
            return " ".join(keep)
    return " ".join(w.capitalize() for w in _tokens(fallback))


# ----------------------------------------------------------------------------
# Asset indexing
# ----------------------------------------------------------------------------

def _issue(level: str, message: str) -> dict[str, str]:
    return {"level": level, "message": message}


def _main_mesh(meshes: list[str]) -> tuple[str | None, list[str]]:
    def rank(rel: str) -> tuple:
        parts = rel.lower().split("/")
        alt = any(p in ALTERNATE_DIRS for p in parts[:-1]) or "nonue" in parts[-1]
        tier = re.search(r"tier_(\d+)", parts[-1])
        return (alt, len(parts), int(tier.group(1)) if tier else 0, rel.lower())
    ordered = sorted(meshes, key=rank)
    return (ordered[0], ordered[1:]) if ordered else (None, [])


def index_asset(root: Path, location: dict[str, Any], entry: Path) -> dict[str, Any] | None:
    """Catalog entry for one asset folder or standalone mesh file (None for empty folders)."""
    rel_entry = _posix(entry.relative_to(root))
    is_file = entry.is_file()
    files = [entry] if is_file else _walk_files(entry)
    if not files:
        return None
    rel = [_posix(f.relative_to(root)) for f in files]
    names = [f.name for f in files]
    mesh_rel = [r for r, f in zip(rel, files) if f.suffix.lower() in MESH_EXTS]
    texture_files = [(f.name, r) for r, f in zip(rel, files) if f.suffix.lower() in IMAGE_EXTS]
    issues: list[dict[str, str]] = []

    sidecar = None
    if not is_file:
        for f in files:
            if f.suffix.lower() == ".json" and f.parent == entry:
                sidecar = read_sidecar(f)
                if sidecar:
                    sidecar["file"] = _posix(f.relative_to(root))
                    break

    category = location["category"]
    if sidecar and sidecar["asset_type"]:
        asset_type = "surface" if sidecar["asset_type"] in SURFACE_SIDECAR_TYPES else "model"
    elif category.lower() in SURFACE_CATEGORIES:
        asset_type = "surface"
    elif mesh_rel:
        asset_type = "model"
    elif texture_files:
        asset_type = "surface"
        issues.append(_issue("info", f"textures only, no mesh, in model category '{category}'"))
    else:
        return {"_skip_reason": f"no meshes or textures in {rel_entry}"}

    fab_id = sidecar["id"] if sidecar else fab_id_from_filenames(names)
    name = entry.stem if is_file else entry.name
    first = (_tokens(name)[0].lower() if _tokens(name) else "")
    strip = {fab_id.lower()} if fab_id else set()
    tex = collect_maps(texture_files)

    record: dict[str, Any] = {
        "asset_id": _posix(Path(rel_entry).with_suffix("")) if is_file else rel_entry,
        "asset_type": asset_type,
        "name": name,
        "display_name": None,
        "fab_id": fab_id,
        "domain": location["domain"],
        "biome": location["biome"],
        "biomes": [location["biome"]] if location["biome"] else [ANY_BIOME],
        "category": category,
        "rel_path": rel_entry,
    }

    if asset_type == "surface":
        layer = LANDSCAPE_LAYER_PREFIXES.get(first)
        record["tags"] = semantic_tags(name, strip, first if layer else None)
        record["source_tags"] = sidecar["tags"] if sidecar else []
        record["landscape_layer"] = layer
        if layer is None:
            issues.append(_issue("info", "no ground_/cliff_/path_/shoreline_ prefix: landscape_layer is null"))
        size = sidecar["physical_size_m"] if sidecar else None
        record.update({
            "resolution": tex["resolution"],
            "physical_size_m": size,
            "suggested_tiling": suggested_tiling(size),
            "maps": tex["maps"],
            "orm_layout": tex["orm_layout"],
            "has_nanite_displacement": displacement_source(tex["maps"], tex["orm_layout"]) is not None,
            "displacement_source": displacement_source(tex["maps"], tex["orm_layout"]),
            "is_potential_decal": tex["has_opacity"],
            "preview_mesh": _main_mesh(mesh_rel)[0],
        })
        if not tex["maps"]["base_color"]:
            issues.append(_issue("warning", "missing base color / albedo map"))
        if not tex["maps"]["normal"]:
            issues.append(_issue("warning", "missing normal map"))
        if record["displacement_source"] is None:
            issues.append(_issue("info", "no height map or ORDp: no Nanite displacement source"))
        if tex["orm_layout"] == "ao_roughness_metallic" and tex["maps"]["height"]:
            issues.append(_issue("info", "ORM blue channel is metallic; displacement is in the separate height map"))
        record["display_name"] = _display_name(sidecar, None, fab_id, name)
    else:
        hint = first if first in PLACEMENT_PREFIXES else None
        record["tags"] = semantic_tags(name, strip, hint)
        record["source_tags"] = sidecar["tags"] if sidecar else []
        record["placement_hint"] = hint
        main, alternates = _main_mesh(mesh_rel)
        record.update({
            "import_file": main,
            "format": main.rsplit(".", 1)[-1].lower() if main else None,
            "alternate_files": alternates,
            "dimensions_m": None, "bounds_m": None, "size_tier": None,
            "mesh_count": 0, "lod_count": 0, "triangle_count": 0, "variants": [], "embedded_textures": 0,
            "resolution": tex["resolution"],
            "maps": tex["maps"],
            "orm_layout": tex["orm_layout"],
        })
        if main is None:
            issues.append(_issue("warning", "no .gltf/.glb file found"))
        else:
            try:
                geo = analyze_gltf(read_gltf_json(root / main))
                missing = geo.pop("missing_minmax")
                record.update(geo)
                if missing:
                    issues.append(_issue("warning", f"{missing} LOD0 primitives lack POSITION min/max"))
            except (OSError, ValueError, KeyError, IndexError, TypeError, struct.error) as exc:
                issues.append(_issue("warning", f"unreadable {record['format']}: {exc}"))
        if not tex["maps"]["base_color"] and not record["embedded_textures"]:
            issues.append(_issue("warning", "missing base color / albedo map"))
        if not tex["maps"]["normal"] and not record["embedded_textures"]:
            issues.append(_issue("warning", "missing normal map"))
        record["display_name"] = _display_name(sidecar, main, fab_id, name)

    record["sidecar"] = None if not sidecar else {
        "file": sidecar["file"], "asset_type": sidecar["asset_type"],
        "categories": sidecar["categories"], "environment": sidecar["environment"],
    }
    record["complete"] = not any(i["level"] == "warning" for i in issues)
    record["issues"] = issues
    return record


def _asset_entries(category_dir: Path) -> list[Path]:
    try:
        items = sorted(category_dir.iterdir(), key=lambda p: p.name.lower())
    except OSError:
        return []
    return [p for p in items if not _skip(p.name) and (p.is_dir() or p.suffix.lower() in MESH_EXTS)]


def build_catalog(root: Path | str, now: datetime | None = None) -> dict[str, Any]:
    root = Path(os.path.abspath(str(root)))
    if not root.is_dir():
        raise CatalogError(f"library root not found: {root}")
    assets: list[dict[str, Any]] = []
    warnings: list[dict[str, str]] = []

    locations: list[tuple[dict[str, Any], Path]] = []
    for domain_dir in _subdirs(root):
        if domain_dir.name.lower() == SHARED_DOMAIN:
            for cat in _subdirs(domain_dir):
                locations.append(({"domain": SHARED_DOMAIN, "biome": None, "category": cat.name}, cat))
            continue
        for biome_dir in _subdirs(domain_dir):
            for cat in _subdirs(biome_dir):
                locations.append(({"domain": domain_dir.name, "biome": biome_dir.name, "category": cat.name}, cat))

    for location, cat_dir in locations:
        for entry in _asset_entries(cat_dir):
            record = index_asset(root, location, entry)
            if record is None:
                continue
            if "_skip_reason" in record:
                warnings.append({"asset_id": _posix(entry.relative_to(root)), "level": "warning",
                                 "message": record["_skip_reason"]})
                continue
            assets.append(record)

    assets.sort(key=lambda a: a["asset_id"].lower())
    for a in assets:
        for issue in a["issues"]:
            warnings.append({"asset_id": a["asset_id"], **issue})

    by_fab: dict[str, list[str]] = {}
    for a in assets:
        if a["fab_id"]:
            by_fab.setdefault(a["fab_id"], []).append(a["asset_id"])
    duplicates = {k: v for k, v in sorted(by_fab.items()) if len(v) > 1}
    for fab_id, ids in duplicates.items():
        warnings.append({"asset_id": ids[0], "level": "info", "message": f"fab_id {fab_id} also at {', '.join(ids[1:])}"})

    def count(key: Any) -> dict[str, int]:
        c = Counter(key(a) for a in assets)
        return {str(k): v for k, v in sorted(c.items(), key=lambda kv: str(kv[0]))}

    summary = {
        "total": len(assets),
        "by_type": count(lambda a: a["asset_type"]),
        "by_domain": count(lambda a: a["domain"]),
        "by_biome": count(lambda a: a["biome"] or ANY_BIOME),
        "by_category": count(lambda a: f"{a['domain']}/{a['biome'] or ANY_BIOME}/{a['category']}"),
        "by_landscape_layer": {
            k: v for k, v in sorted(Counter(str(a.get("landscape_layer")) for a in assets
                                            if a["asset_type"] == "surface").items())},
        "by_size_tier": {k: v for k, v in count(lambda a: a.get("size_tier")).items() if k != "None"},
        "incomplete": sum(1 for a in assets if not a["complete"]),
        "duplicate_fab_ids": duplicates,
    }

    catalog = {
        "schema_version": SCHEMA_VERSION,
        "generator": GENERATOR,
        "root_path": _posix(root),
        "generated_at": (now or datetime.now(timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "content_hash": "",
        "summary": summary,
        "warnings": warnings,
        "assets": assets,
    }
    catalog["content_hash"] = content_hash(catalog)
    return catalog


def content_hash(catalog: dict[str, Any]) -> str:
    body = {k: v for k, v in catalog.items() if k not in ("generated_at", "content_hash")}
    blob = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return "sha256:" + hashlib.sha256(blob).hexdigest()


def write_catalog(catalog: dict[str, Any], out: Path | str) -> bool:
    """Write the catalog; returns False (and leaves the file untouched) when nothing changed."""
    out = Path(out)
    if out.suffix.lower() != ".json":
        raise CatalogError(f"--out must be a .json file: {out}")
    if out.exists():
        try:
            existing = json.loads(out.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            existing = None
        if not isinstance(existing, dict) or existing.get("generator") != GENERATOR:
            raise CatalogError(f"refusing to overwrite {out}: it is not an asset catalog written by {GENERATOR}")
        if existing.get("content_hash") == catalog["content_hash"]:
            return False
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.name + ".tmp")
    tmp.write_text(json.dumps(catalog, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, out)
    return True


# ----------------------------------------------------------------------------
# CLI
# ----------------------------------------------------------------------------

def default_out_path() -> Path:
    repo = Path(__file__).resolve().parents[2]
    if (repo / ".git").exists() or (repo / "build_zip.py").exists():
        return repo / "catalog" / "asset_catalog.json"
    return Path.cwd() / "asset_catalog.json"


def format_report(catalog: dict[str, Any], out_note: str) -> str:
    s = catalog["summary"]
    lines = [
        "=" * 72,
        f"NAS asset catalog  |  root {catalog['root_path']}  |  schema v{catalog['schema_version']}",
        "=" * 72,
        f"Total assets indexed: {s['total']}   " + "  ".join(f"{k}: {v}" for k, v in s["by_type"].items()),
        f"Incomplete: {s['incomplete']}",
        "",
        "By category:",
    ]
    lines += [f"  {k:<48} {v:>4}" for k, v in s["by_category"].items()]
    if s["by_landscape_layer"]:
        lines += ["", "Surfaces by landscape layer:"] + [f"  {k:<48} {v:>4}" for k, v in s["by_landscape_layer"].items()]
    if s["by_size_tier"]:
        lines += ["", "Models by size tier:"] + [f"  {k:<48} {v:>4}" for k, v in s["by_size_tier"].items()]
    warn = [w for w in catalog["warnings"] if w["level"] == "warning"]
    info = [w for w in catalog["warnings"] if w["level"] != "warning"]
    lines += ["", f"Warnings ({len(warn)}):"] + ([f"  ! {w['asset_id']}: {w['message']}" for w in warn] or ["  none"])
    lines += ["", f"Notes ({len(info)}):"]
    grouped: dict[str, list[str]] = {}
    for w in info:
        grouped.setdefault(w["message"], []).append(w["asset_id"])
    for message, ids in sorted(grouped.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        if len(ids) > 3:
            lines.append(f"  - {message}  [{len(ids)} assets]")
        else:
            lines += [f"  - {i}: {message}" for i in ids]
    if not info:
        lines.append("  none")
    lines += ["", out_note, f"content_hash {catalog['content_hash']}"]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Index a Fab/Megascans NAS library into asset_catalog.json (read-only).")
    parser.add_argument("--root", default=os.environ.get(ROOT_ENV_VAR, DEFAULT_ROOT),
                        help=f"library root (default: ${ROOT_ENV_VAR} or {DEFAULT_ROOT})")
    parser.add_argument("--out", default=None, help="catalog path (default: <repo>/catalog/asset_catalog.json)")
    parser.add_argument("--dry-run", action="store_true", help="scan and report only; write nothing")
    parser.add_argument("--strict", action="store_true", help="exit code 1 when any warning is reported")
    parser.add_argument("--quiet", action="store_true", help="print only the final line")
    args = parser.parse_args(argv)

    try:
        catalog = build_catalog(args.root)
        out = Path(args.out) if args.out else default_out_path()
        if args.dry_run:
            note = f"Dry run: nothing written (would write {out})"
        else:
            changed = write_catalog(catalog, out)
            note = f"{'Wrote' if changed else 'Unchanged (content hash matches)'}: {out}"
    except CatalogError as exc:
        print(f"[index_nas_assets] ERROR: {exc}", file=sys.stderr)
        return 2
    if args.quiet:
        print(f"{catalog['summary']['total']} assets, {catalog['summary']['incomplete']} incomplete. {note}")
    else:
        print(format_report(catalog, note))
    has_warnings = any(w["level"] == "warning" for w in catalog["warnings"])
    return 1 if (args.strict and has_warnings) else 0


if __name__ == "__main__":
    code = main()
    if code:
        sys.exit(code)
