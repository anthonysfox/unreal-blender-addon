"""Headless UE5 bridge worker: generate (or re-bake) a biome in Blender and write a UE5 Landscape pack.

Usage (exactly one of --prompt / --spec / --preset):

    blender --background --python export/ue5_bridge_worker.py -- --prompt "misty fjord coast" --out "/path/to/pack" --res 1009
    blender --background --python export/ue5_bridge_worker.py -- --spec "/path/to/biome_spec.json" --out "/path/to/pack"
    blender --background --python export/ue5_bridge_worker.py -- --preset ALPINE_LAKE --out "/path/to/pack" --res 505

--prompt calls the LLM, so it needs an API key: the AI_BIOME_API_KEY environment variable, or the key saved in the
add-on preferences when the extension is enabled in this Blender profile. --spec / --preset never call the LLM, so a
UE5 tool can tweak biome_spec.json from a previous pack and re-bake it. Asset downloads (Poly Haven / ambientCG) only
affect Blender materials, not the heightmap or masks; skip them with --no-assets for a fast terrain-only bake.

The last stdout line starting with "[UE5 BRIDGE] RESULT " is a JSON summary; the process exits 0 on success, 1 on error.
"""

from __future__ import annotations

import argparse
import importlib
import json
import os
import random
import sys
import traceback
from pathlib import Path
from typing import Any

import bpy

RESULT_PREFIX = "[UE5 BRIDGE] RESULT "
LOG_PREFIX = "[UE5 BRIDGE]"
API_KEY_ENV_VARS = ("AI_BIOME_API_KEY", "AI_GATEWAY_API_KEY")


def _log(msg: str) -> None:
    print(f"{LOG_PREFIX} {msg}", flush=True)


def parse_args(argv: list[str]) -> argparse.Namespace:
    """Parse the arguments after Blender's '--' separator."""
    script_args = argv[argv.index("--") + 1 :] if "--" in argv else []
    parser = argparse.ArgumentParser(prog="ue5_bridge_worker", description="Bake an AI Biome Composer UE5 Landscape pack.")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--prompt", help="Natural-language biome prompt (calls the LLM).")
    source.add_argument("--spec", help="Path to a BiomeSpec JSON (e.g. biome_spec.json from an earlier pack); no LLM call.")
    source.add_argument("--preset", help="Built-in preset id (see schema.BUILTIN_PRESETS, e.g. BASALT_CANYON, ALPINE_LAKE, AUTUMN_RIVER_VALLEY).")
    parser.add_argument("--out", required=True, help="Output folder for heightmap.png, mask_*.png and layout.json.")
    parser.add_argument("--res", type=int, default=1009, choices=(505, 1009, 2017), help="UE5 Landscape resolution.")
    parser.add_argument("--style", choices=("PHOTOREAL", "STYLIZED"), default=None, help="Override the spec's style mode.")
    parser.add_argument("--tier", choices=("FAST", "BALANCED", "CINEMATIC"), default="BALANCED", help="Build quality tier.")
    parser.add_argument("--seed", type=int, default=None, help="Seed hint for --prompt (random when omitted).")
    parser.add_argument("--no-assets", action="store_true", help="Skip Poly Haven / ambientCG downloads (terrain-only bake).")
    parser.add_argument("--model", default=None, help="LLM model id for --prompt (defaults to the add-on preference).")
    parser.add_argument("--base-url", default=None, help="AI gateway base URL for --prompt.")
    parser.add_argument("--timeout", type=float, default=120.0, help="LLM request timeout in seconds.")
    return parser.parse_args(script_args)


def load_addon_package() -> tuple[Any, bool]:
    """Return (package module, registered_here). Reuses an already-enabled extension to avoid double registration."""
    for module_name in list(bpy.context.preferences.addons.keys()):
        if module_name.split(".")[-1] == "ai_biome_composer":
            return importlib.import_module(module_name), False
    pkg_dir = Path(__file__).resolve().parent.parent
    if str(pkg_dir.parent) not in sys.path:
        sys.path.insert(0, str(pkg_dir.parent))
    pkg = importlib.import_module(pkg_dir.name)
    pkg.register()
    return pkg, True


def _addon_prefs(pkg: Any) -> Any:
    addon = bpy.context.preferences.addons.get(pkg.__name__)
    return addon.preferences if addon is not None else None


def _resolve_api_key(prefs: Any) -> str:
    for var in API_KEY_ENV_VARS:
        val = (os.environ.get(var) or "").strip()
        if val:
            return val
    return (getattr(prefs, "api_key", "") or "").strip() if prefs is not None else ""


def run(args: argparse.Namespace) -> dict[str, Any]:
    pkg, registered_here = load_addon_package()
    pkg_name = pkg.__name__
    try:
        schema = importlib.import_module(f"{pkg_name}.core.schema")
        spec_validator = importlib.import_module(f"{pkg_name}.core.spec_validator")
        asset_loader = importlib.import_module(f"{pkg_name}.core.asset_loader")
        assembler = importlib.import_module(f"{pkg_name}.blender.assembler")
        ue5_exporter = importlib.import_module(f"{pkg_name}.export.ue5_exporter")

        if args.spec:
            spec_path = Path(args.spec).expanduser().resolve()
            _log(f"Loading BiomeSpec from {spec_path}")
            data = json.loads(spec_path.read_text(encoding="utf-8"))
            # Accept either a bare BiomeSpec or a full layout.json that embeds one under 'biome_spec'
            if isinstance(data, dict) and isinstance(data.get("biome_spec"), dict):
                data = data["biome_spec"]
            spec = schema.BiomeSpec.from_dict(data)
            for note in spec_validator.validate_and_repair_spec(spec):
                _log(f"spec repair: {note}")
        elif args.preset:
            _log(f"Using built-in preset {args.preset}")
            spec = schema.get_builtin_preset(args.preset.strip().upper())
        else:
            ai_client = importlib.import_module(f"{pkg_name}.core.ai_client")
            prefs = _addon_prefs(pkg)
            api_key = _resolve_api_key(prefs)
            if not api_key:
                raise RuntimeError(
                    "No API key: set AI_BIOME_API_KEY (or save one in the add-on preferences), "
                    "or use --spec / --preset to bake without calling the LLM."
                )
            model = args.model or (getattr(prefs, "custom_model", "") or "").strip() or getattr(prefs, "model", "") or ai_client.DEFAULT_VERCEL_MODEL
            base_url = args.base_url or (getattr(prefs, "base_url", "") or "").strip() or ai_client.DEFAULT_VERCEL_BASE_URL
            _log(f"Generating BiomeSpec with {model}...")
            spec = ai_client.generate_biome_spec(
                prompt=args.prompt,
                api_key=api_key,
                model=model,
                base_url=base_url,
                style_mode=args.style or "PHOTOREAL",
                seed_hint=args.seed if args.seed is not None else random.randint(1, 99999),
                timeout_sec=float(args.timeout),
            )

        style_mode = (args.style or spec.style_mode or "PHOTOREAL").upper()
        bundle = asset_loader.DownloadedAssetBundle()
        if not args.no_assets and style_mode == "PHOTOREAL":
            _log("Downloading CC0 PBR / HDRI / 3D assets...")
            try:
                bundle = asset_loader.download_biome_assets(spec, performance_tier=args.tier, progress_cb=_log)
            except Exception as exc:  # assets only affect Blender shading, never the exported landscape
                _log(f"Asset download failed, continuing procedurally: {exc}")

        _log(f"Building '{spec.biome_name}' ({style_mode}, {args.tier})...")
        assembler.build_biome_in_scene(
            scene=bpy.context.scene,
            spec=spec,
            style_mode=style_mode,
            performance_tier=args.tier,
            optimize_render=False,
            create_camera=True,
            replace_existing=True,
            asset_bundle=bundle,
            use_hdri=not args.no_assets,
        )

        out_dir = Path(args.out).expanduser().resolve()
        _log(f"Exporting UE5 pack ({args.res}x{args.res}) to {out_dir}")
        summary = ue5_exporter.export_ue5_pack(str(out_dir), resolution=args.res, spec=spec)
        _log(ue5_exporter.format_landscape_report(summary))
        return {"ok": True, "biome_name": spec.biome_name, **summary}
    finally:
        if registered_here:
            try:
                pkg.unregister()
            except Exception:
                pass


def main() -> int:
    try:
        args = parse_args(sys.argv)
    except SystemExit as exc:  # argparse already printed usage
        return int(exc.code or 2)
    try:
        result = run(args)
    except Exception as exc:
        traceback.print_exc()
        print(RESULT_PREFIX + json.dumps({"ok": False, "error": str(exc)}), flush=True)
        return 1
    print(RESULT_PREFIX + json.dumps(result), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
